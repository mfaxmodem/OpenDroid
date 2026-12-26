"""Local web control panel and JSON API for OpenDroid.

The desktop app runs this server on 127.0.0.1 and opens the bundled web UI in
the default browser (or inside a native web view).  Everything stays on this
Mac: the server only listens on the loopback interface.
"""

import http.server
import json
import mimetypes
import os
import signal
import socketserver
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
import webbrowser

from . import __version__, mtp, paths
from .adb import Adb, AdbError
from .filesystem import (
    AdbBackend,
    BackendError,
    NotFound,
    base_name,
    join_rel,
    norm_rel,
    parent_rel,
)
from .mounter import MountSession, MountError, open_in_finder
from .util import format_time, human_size, local_host_ok, local_origin_ok, now_text, short

WEBUI_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "webui", "index.html")

ADB_ROOTS = {"/sdcard": "Internal storage (/sdcard)", "/": "Whole device (/)"}


def adb_root_label(root):
    if root == "/":
        return "Whole device"
    if root == "/sdcard":
        return "Internal storage"
    return "SD card"


class StateError(Exception):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.message = str(message)
        self.status = status


class Device:
    def __init__(self, kind, key, title, state, adb=None, raw=None):
        self.kind = kind
        self.key = key
        self.title = title
        self.state = state
        self.adb = adb
        self.raw = raw

    @property
    def ready(self):
        return self.state in ("device", "ready")

    def public(self):
        if self.kind == "adb":
            connection = "Wi-Fi" if (self.adb and self.adb.is_wifi) else "USB"
            label = "ADB · %s" % connection
            tag = "adb"
        else:
            connection = "USB"
            label = "MTP"
            tag = "mtp"
        return {
            "key": self.key,
            "kind": self.kind,
            "title": self.title,
            "state": self.state,
            "ready": self.ready,
            "label": label,
            "tag": tag,
            "connection": connection,
            "serial": self.adb.serial if self.adb is not None else self.key,
        }


def offline_hint(dev):
    if dev is None:
        return "Select a device."
    if dev.kind == "mtp":
        return "This MTP device is not available right now."
    state = (dev.state or "").lower()
    if state == "unauthorized":
        return "Unlock the phone and tap \"Allow\" in the USB debugging prompt. Then press Refresh devices."
    if state == "offline":
        return "The phone is offline. Reconnect the USB cable or reconnect over Wi-Fi, then press Refresh devices."
    if state.startswith("no permission"):
        return "macOS did not grant access to the USB device. Reconnect the phone and try again."
    return "Connect the phone over USB with USB debugging on, or switch its USB mode to File Transfer (MTP)."


class AppState:
    """All device state, mounts and logs. Methods are thread-safe."""

    def __init__(self):
        self.lock = threading.RLock()
        self.adb = Adb()
        self.mtp_available, self.mtp_message = mtp._Lib.status()
        self.devices = []
        self._props = {}
        self._volumes = {}          # ADB serial -> SD card mount names
        self.adb_error = None
        self.mtp_raw = []
        self._refresh_count = 0

        self.current_key = None
        self.backend = None
        self.backend_key = None
        self.backend_kind = None
        self.backend_error = None
        self.root_choice = "/sdcard"
        self.mtp_storages = []
        self.mtp_storage_index = 0
        self.cwd = ""

        self.sessions = {}          # device key -> MountSession
        self.all_backends = []
        # Logs have their own lock: WebDAV request threads log while a state
        # operation (mount, upload, ...) may be holding self.lock.
        self._log_lock = threading.Lock()
        self.logs = []
        self.log_seq = 0
        self.quit_event = threading.Event()
        self._stop = threading.Event()
        self._monitor = None

    # ------------------------------------------------------------- logging
    def log(self, source, message):
        with self._log_lock:
            self.log_seq += 1
            self.logs.append(
                {"seq": self.log_seq, "time": now_text(), "source": str(source or "app"), "message": str(message or "")}
            )
            if len(self.logs) > 600:
                self.logs = self.logs[-500:]

    def get_logs(self, since=0):
        with self._log_lock:
            lines = [entry for entry in self.logs if entry["seq"] > since]
            return {"lines": lines, "seq": self.log_seq}

    # ------------------------------------------------------- device monitor
    def start(self):
        self.refresh_devices(force_mtp=True)
        self._monitor = threading.Thread(target=self._monitor_loop, name="opendroid-monitor", daemon=True)
        self._monitor.start()

    def _monitor_loop(self):
        while not self._stop.wait(2.0):
            try:
                self.refresh_devices()
            except Exception as exc:
                self.log("error", "Device monitor: %s" % short(exc, 140))

    def refresh_devices(self, force_mtp=False):
        with self.lock:
            previous_error = self.adb_error
            try:
                adb_devices = self.adb.devices()
                self.adb_error = None
            except Exception as exc:
                adb_devices = []
                self.adb_error = short(str(exc), 180)
            if self.adb_error and self.adb_error != previous_error:
                self.log("adb", "ADB is not available: %s" % self.adb_error)
            devices = []
            refresh_volumes = force_mtp or (self._refresh_count % 15 == 0)
            for dev in adb_devices:
                if dev.online and dev.serial not in self._props:
                    try:
                        self._props[dev.serial] = self.adb.get_props(dev.serial)
                    except Exception:
                        pass
                if dev.online and (refresh_volumes or dev.serial not in self._volumes):
                    try:
                        self._volumes[dev.serial] = self.adb.external_volumes(dev.serial)
                    except Exception:
                        self._volumes.setdefault(dev.serial, [])
                props = self._props.get(dev.serial, {})
                title = dev.display_name
                if title == "Android device" and props.get("model"):
                    title = props["model"]
                devices.append(Device("adb", "adb:" + dev.serial, title, dev.state, adb=dev))
            self._refresh_count += 1
            if self.mtp_available and (force_mtp or self._refresh_count % 3 == 0 or not self.mtp_raw):
                try:
                    self.mtp_raw = mtp.detect_raw()
                except Exception:
                    self.mtp_raw = []
            for raw in self.mtp_raw:
                devices.append(Device("mtp", raw.key, raw.display_name, "ready", raw=raw))
            self.devices = devices

            # If the shown device was unplugged, clean up after it.
            if self.current_key and not any(d.key == self.current_key for d in self.devices):
                title = self._current_title_locked()
                self.log("device", "Disconnected: %s" % title)
                self._clear_current_locked()
            elif self.current_key:
                # Keep the selected device's state fresh (authorised / offline).
                dev = self._current_dev_locked()
                if dev is not None and dev.ready and self.backend is None and not self.backend_error:
                    try:
                        self._open_backend_locked(dev)
                    except StateError as exc:
                        self.backend_error = exc.message
            return self.snapshot()

    def _current_dev_locked(self):
        for dev in self.devices:
            if dev.key == self.current_key:
                return dev
        return None

    def _current_title_locked(self):
        dev = self._current_dev_locked()
        return dev.title if dev is not None else "device"

    def _clear_current_locked(self):
        key = self.current_key
        old_backend = self.backend
        self.current_key = None
        self.backend = None
        self.backend_key = None
        self.backend_kind = None
        self.backend_error = None
        self.cwd = ""
        self.mtp_storages = []
        self.mtp_storage_index = 0
        if key and key in self.sessions:
            session = self.sessions.pop(key)
            try:
                session.stop()
            except Exception:
                pass
        if old_backend is not None and not any(s.backend is old_backend for s in self.sessions.values()):
            try:
                old_backend.close()
            except Exception:
                pass

    # --------------------------------------------------------- device state
    def _subtitle_locked(self, dev):
        parts = []
        if dev.kind == "adb":
            props = self._props.get(dev.adb.serial, {})
            maker = props.get("manufacturer") or ""
            if maker and maker.lower() not in dev.title.lower():
                parts.append(maker)
            android = props.get("android") or ""
            if android:
                parts.append("Android %s" % android)
            parts.append("ADB over Wi-Fi" if dev.adb.is_wifi else "ADB over USB")
            parts.append(dev.adb.serial)
        else:
            parts.append("MTP (no USB debugging needed)")
            parts.append(dev.key.replace("mtp:", "").replace(":", "-"))
        return "  ·  ".join(parts)

    def snapshot(self):
        with self.lock:
            current = None
            if self.current_key:
                dev = self._current_dev_locked()
                if dev is not None and dev.ready:
                    backend_ready = self.backend is not None and self.backend_key == dev.key
                    if dev.kind == "adb":
                        adb_options = self._adb_options_locked(dev.adb.serial)
                        options = list(adb_options.keys())
                        option_label = "Show:"
                        option_selected = next(
                            (label for label, root in adb_options.items() if root == self.root_choice),
                            ADB_ROOTS["/sdcard"],
                        )
                    else:
                        options = ["%s  (%s free)" % (st.label, human_size(st.free)) for st in self.mtp_storages]
                        option_label = "Storage:"
                        if options:
                            option_selected = options[min(self.mtp_storage_index, len(options) - 1)]
                        else:
                            option_selected = ""
                    label = None
                    free = None
                    if backend_ready:
                        label = self.backend.label
                        try:
                            fr = self.backend.free()
                            if fr:
                                free = [int(fr[0]), int(fr[1])]
                        except Exception:
                            free = None
                    session = self.sessions.get(dev.key)
                    mounted = None
                    if session is not None and session.mounted:
                        mounted = {
                            "volume_name": session.volume_name,
                            "mountpoint": session.mountpoint,
                            "url": session.url,
                            "read_only": bool(session.read_only),
                            "started_at": session.started_at,
                        }
                    current = {
                        "key": dev.key,
                        "kind": dev.kind,
                        "title": dev.title,
                        "state": dev.state,
                        "ready": True,
                        "subtitle": self._subtitle_locked(dev),
                        "backend_ready": backend_ready,
                        "backend_error": self.backend_error,
                        "options": options,
                        "option_label": option_label,
                        "option_selected": option_selected,
                        "label": label,
                        "free": free,
                        "mounted": mounted,
                        "cwd": self.cwd,
                        "hint": None,
                    }
                else:
                    hint = offline_hint(dev) if dev is not None else "The phone was disconnected."
                    current = {
                        "key": self.current_key,
                        "kind": dev.kind if dev is not None else self.backend_kind,
                        "title": dev.title if dev is not None else "Android device",
                        "state": dev.state if dev is not None else "disconnected",
                        "ready": False,
                        "subtitle": self._subtitle_locked(dev) if dev is not None else "",
                        "backend_ready": False,
                        "backend_error": None,
                        "options": [],
                        "option_label": "Show:",
                        "option_selected": "",
                        "label": None,
                        "free": None,
                        "mounted": None,
                        "cwd": "",
                        "hint": hint,
                    }
            return {
                "version": __version__,
                "devices": [d.public() for d in self.devices],
                "current": current,
                "mtp_available": self.mtp_available,
                "mtp_message": "" if self.mtp_available else self.mtp_message,
                "adb_error": self.adb_error,
                "log_seq": self.get_logs(0)["seq"],
            }

    # ------------------------------------------------------- opening devices
    def _adb_options_locked(self, serial):
        """Ordered {label: root} map for the Show: menu of an ADB device."""
        options = {ADB_ROOTS["/sdcard"]: "/sdcard"}
        for name in self._volumes.get(serial, []):
            root = "/storage/%s" % name
            options["SD card (%s)" % root] = root
        options[ADB_ROOTS["/"]] = "/"
        return options

    def _open_adb_locked(self, dev):
        if self.root_choice not in self._adb_options_locked(dev.adb.serial).values():
            self.root_choice = "/sdcard"
        backend = AdbBackend(self.adb, dev.adb.serial, root=self.root_choice, label=adb_root_label(self.root_choice))
        self.all_backends.append(backend)
        self.backend = backend
        self.backend_key = dev.key
        self.backend_kind = "adb"
        self.backend_error = None

    def _open_mtp_locked(self, dev, storage_index):
        try:
            device = dev.raw.open()
        except Exception as exc:
            raise StateError(str(exc), 502)
        try:
            storages = device.storages()
            if not storages:
                raise BackendError("The device reports no storage.")
            index = max(0, min(int(storage_index or 0), len(storages) - 1))
            backend = mtp.MtpBackend(device, storages[index])
        except Exception as exc:
            try:
                device.close()
            except Exception:
                pass
            raise StateError(str(exc) or "Could not read the device storage.", 502)
        self.mtp_storages = storages
        self.mtp_storage_index = index
        self.all_backends.append(backend)
        self.backend = backend
        self.backend_key = dev.key
        self.backend_kind = "mtp"
        self.backend_error = None

    def _open_backend_locked(self, dev):
        if dev.kind == "adb":
            self._open_adb_locked(dev)
        else:
            self._open_mtp_locked(dev, 0)

    def select(self, key):
        with self.lock:
            dev = next((d for d in self.devices if d.key == key), None)
            if dev is None:
                raise StateError("That device is no longer connected.", 404)
            if key == self.current_key and self.backend is not None and self.backend_key == key:
                return self._result_locked("")
            # Release the previous browsing backend unless a mount still needs it.
            old_backend = self.backend
            if old_backend is not None and not any(s.backend is old_backend for s in self.sessions.values()):
                try:
                    old_backend.close()
                except Exception:
                    pass
            self.current_key = key
            self.backend = None
            self.backend_key = None
            self.backend_kind = dev.kind
            self.backend_error = None
            self.cwd = ""
            self.mtp_storages = []
            self.mtp_storage_index = 0
            self.log("device", "Selected %s" % dev.title)
            if not dev.ready:
                return {"state": self.snapshot(), "listing": self._empty_listing_locked()}
            try:
                self._open_backend_locked(dev)
            except StateError as exc:
                self.backend_error = exc.message
                self.log("error", exc.message)
                return {"state": self.snapshot(), "listing": self._empty_listing_locked()}
            return self._result_locked("")

    def refresh(self):
        self.refresh_devices(force_mtp=True)
        with self.lock:
            return {"state": self.snapshot()}

    # ------------------------------------------------------------- listings
    def _empty_listing_locked(self):
        return {"cwd": "", "label": None, "path": "", "entries": [], "free": None}

    def _display_path_locked(self, rel):
        label = self.backend.label if self.backend is not None else "Device"
        rel = rel or ""
        return label + (" / " + " / ".join(rel.split("/")) if rel else "")

    def _listing_locked(self, path):
        if self.backend is None:
            return self._empty_listing_locked()
        try:
            path = norm_rel(path)
            entries = self.backend.list(path)
        except BackendError as exc:
            raise StateError(str(exc) or "Could not read this folder.", 400)
        self.cwd = path
        free = None
        try:
            fr = self.backend.free()
            if fr:
                free = [int(fr[0]), int(fr[1])]
        except Exception:
            free = None
        items = []
        for entry in entries:
            items.append(
                {
                    "name": entry.name,
                    "is_dir": bool(entry.is_dir),
                    "size": int(entry.size or 0),
                    "mtime": float(entry.mtime or 0),
                    "size_text": "" if entry.is_dir else human_size(entry.size),
                    "mtime_text": format_time(entry.mtime),
                }
            )
        return {
            "cwd": path,
            "label": self.backend.label,
            "path": self._display_path_locked(path),
            "entries": items,
            "free": free,
        }

    def _result_locked(self, path):
        try:
            listing = self._listing_locked(path)
        except StateError as exc:
            self.backend_error = exc.message
            self.log("error", "Could not read folder: %s" % exc.message)
            listing = self._empty_listing_locked()
            listing["error"] = exc.message
            listing["label"] = self.backend.label if self.backend is not None else None
        return {"state": self.snapshot(), "listing": listing}

    def list_dir(self, path):
        with self.lock:
            if self.backend is None:
                return self._empty_listing_locked()
            return self._listing_locked(path)

    def set_option(self, value):
        with self.lock:
            dev = self._current_dev_locked()
            if dev is None or not dev.ready:
                raise StateError("Select a ready device first.")
            if dev.kind == "adb":
                adb_options = self._adb_options_locked(dev.adb.serial)
                if value not in adb_options:
                    raise StateError("Unknown option.")
                new_root = adb_options[value]
                if new_root == self.root_choice and self.backend is not None:
                    return self._result_locked("")
                self.root_choice = new_root
                self._stop_session_locked(dev.key)
                old_backend = self.backend
                if old_backend is not None and not any(s.backend is old_backend for s in self.sessions.values()):
                    try:
                        old_backend.close()
                    except Exception:
                        pass
                self.backend = None
                self.backend_key = None
                self._open_adb_locked(dev)
                self.cwd = ""
                self.log("device", "Showing %s" % value)
                return self._result_locked("")
            # MTP storage switch
            options = ["%s  (%s free)" % (st.label, human_size(st.free)) for st in self.mtp_storages]
            if value not in options:
                raise StateError("Unknown storage.")
            index = options.index(value)
            if index == self.mtp_storage_index and self.backend is not None:
                return self._result_locked("")
            had_session = self._stop_session_locked(dev.key)
            old_backend = self.backend
            self.backend = None
            self.backend_key = None
            if old_backend is not None:
                try:
                    old_backend.close()
                except Exception:
                    pass
            try:
                self._open_mtp_locked(dev, index)
            except StateError as exc:
                self.backend_error = exc.message
                self.log("error", exc.message)
                return {"state": self.snapshot(), "listing": self._empty_listing_locked()}
            self.cwd = ""
            self.log("device", "Storage: %s" % self.mtp_storages[index].label)
            if had_session:
                self.log("mount", "Unmounted the previous volume because the storage changed.")
            return self._result_locked("")

    # ------------------------------------------------------------ mounting
    def _volume_name_locked(self, dev):
        base = (dev.title or "Android").replace("/", "-").replace(":", "-").strip() or "Android"
        if dev.kind == "adb" and self.root_choice not in ("/sdcard", "/"):
            base = "%s SD" % base
        names = {s.volume_name for k, s in self.sessions.items() if k != dev.key}
        if base in names:
            suffix = (dev.adb.serial if dev.kind == "adb" else dev.key).replace(":", "").replace("mtp", "")[-4:]
            base = "%s (%s)" % (base, suffix)
        return base[:60]

    def _stop_session_locked(self, key):
        session = self.sessions.pop(key, None)
        if session is None:
            return False
        try:
            session.stop()
        except Exception:
            pass
        if session.mounted:
            self.sessions[key] = session
            return False
        return True

    def mount(self, read_only=True, remount=False):
        with self.lock:
            dev = self._current_dev_locked()
            if dev is None or not dev.ready or self.backend is None or self.backend_key != dev.key:
                raise StateError("Select a ready device first.")
            existing = self.sessions.get(dev.key)
            if existing is not None:
                if not remount:
                    raise StateError("This device is already mounted. Unmount it first.", 409)
                self.sessions.pop(dev.key, None)
                existing.stop()
                if existing.mounted:
                    self.sessions[dev.key] = existing
                    raise StateError("Could not unmount the previous volume. Close files opened from it and try again.", 409)
            name = self._volume_name_locked(dev)
            session = MountSession(self.backend, name, read_only=bool(read_only), thumbnails=False, log=self.log)
            try:
                session.start()
            except MountError as exc:
                raise StateError(str(exc), 500)
            self.sessions[dev.key] = session
            return {"state": self.snapshot()}

    def unmount(self):
        with self.lock:
            key = self.current_key
            session = self.sessions.pop(key, None)
            if session is None:
                return {"state": self.snapshot()}
            session.stop()
            if session.mounted:
                self.sessions[key] = session
                raise StateError("The volume is busy. Close files opened from it and try again.", 409)
            self.log("mount", 'Unmounted "%s"' % session.volume_name)
            return {"state": self.snapshot()}

    def open_finder(self):
        with self.lock:
            session = self.sessions.get(self.current_key)
            if session is None or not session.mounted:
                raise StateError("Nothing is mounted for this device.")
            mountpoint = session.mountpoint
        try:
            open_in_finder(mountpoint)
        except Exception as exc:
            raise StateError(str(exc), 500)
        return {"ok": True}

    # -------------------------------------------------------- file changes
    def _require_backend_locked(self):
        if self.backend is None or self.backend_key != self.current_key:
            raise StateError("Select a ready device first.")
        return self.backend

    @staticmethod
    def _check_name(name):
        name = (name or "").strip()
        if not name or "/" in name or name in (".", "..") or "\x00" in name:
            raise StateError("Enter a name without slashes.")
        return name

    def mkdir(self, name):
        with self.lock:
            backend = self._require_backend_locked()
            name = self._check_name(name)
            rel = join_rel(self.cwd, name)
            try:
                backend.mkdir(rel)
            except BackendError as exc:
                raise StateError(str(exc) or "Could not create the folder.")
            self.log("files", "Created folder %s" % self._display_path_locked(rel))
            return self._result_locked(self.cwd)

    def rename(self, path, new_name):
        with self.lock:
            backend = self._require_backend_locked()
            new_name = self._check_name(new_name)
            try:
                rel = norm_rel(path)
            except BackendError as exc:
                raise StateError(str(exc))
            if not rel:
                raise StateError("Cannot rename this item.")
            src_name = base_name(rel)
            if new_name == src_name:
                return self._result_locked(self.cwd)
            dst = join_rel(parent_rel(rel), new_name)
            try:
                backend.stat(dst)
            except NotFound:
                pass
            except BackendError as exc:
                raise StateError(str(exc) or "Could not rename the item.")
            else:
                raise StateError('An item named "%s" already exists in this folder.' % new_name)
            try:
                backend.move(rel, dst)
            except BackendError as exc:
                raise StateError(str(exc) or "Could not rename the item.")
            self.log("files", "Renamed %s to %s" % (src_name, new_name))
            return self._result_locked(self.cwd)

    def delete(self, path):
        with self.lock:
            backend = self._require_backend_locked()
            try:
                rel = norm_rel(path)
            except BackendError as exc:
                raise StateError(str(exc))
            if not rel:
                raise StateError("Cannot delete the top folder.")
            try:
                backend.delete(rel)
            except BackendError as exc:
                raise StateError(str(exc) or "Could not delete the item.")
            self.log("files", "Deleted %s" % self._display_path_locked(rel))
            return self._result_locked(self.cwd)

    def upload_file(self, dir_rel, name, local_path):
        with self.lock:
            backend = self._require_backend_locked()
            name = self._check_name(name)
            try:
                dir_rel = norm_rel(dir_rel or "")
            except BackendError as exc:
                raise StateError(str(exc))
            rel = join_rel(dir_rel, name)
            try:
                backend.upload(local_path, rel)
            except BackendError as exc:
                raise StateError(str(exc) or "Could not upload the file.")
            self.log("files", "Uploaded %s to %s" % (name, self._display_path_locked(rel)))
            return self._result_locked(self.cwd)

    def open_download(self, path):
        """Return (name, size, generator) for a file; the caller streams it."""
        with self.lock:
            backend = self._require_backend_locked()
            try:
                rel = norm_rel(path)
                info = backend.stat(rel)
            except BackendError as exc:
                raise StateError(str(exc) or "File not found.", 404)
            if info.is_dir:
                raise StateError("Folders cannot be downloaded here. Mount the phone and copy the folder in Finder.", 400)
            generator = backend.stream(rel, 0, None)
            self.log("files", "Downloading %s" % self._display_path_locked(rel))
            return info.name, int(info.size or 0), generator

    # ------------------------------------------------------------------ wifi
    def wifi_pair(self, address, code):
        address = (address or "").strip()
        code = (code or "").strip()
        if not address or not code:
            raise StateError("Enter the address:port and the pairing code first.")
        ok, text = self.adb.pair(address, code)
        self.log("wifi", text or ("Paired with %s" % address if ok else "Pairing failed"))
        return {"ok": bool(ok), "message": text or ("Paired." if ok else "Pairing failed.")}

    def wifi_connect(self, address):
        address = (address or "").strip()
        if not address or ":" not in address:
            raise StateError("Enter an address like 192.168.1.50:37099.")
        ok, text = self.adb.connect(address)
        self.log("wifi", text or ("Connected to %s" % address if ok else "Connection failed"))
        if ok:
            self.refresh_devices(force_mtp=False)
        return {"ok": bool(ok), "message": text or ("Connected." if ok else "Connection failed."), "state": self.snapshot()}

    def wifi_switch(self, serial):
        serial = (serial or "").strip()
        if not serial:
            raise StateError("Connect the phone by USB first.")
        try:
            target = self.adb.switch_to_wifi(serial, wait=2.0)
        except AdbError as exc:
            self.log("wifi", "Wi-Fi switch failed: %s" % exc)
            return {"ok": False, "message": str(exc)}
        self.log("wifi", "Switched %s to Wi-Fi at %s" % (serial, target))
        time.sleep(0.8)
        self.refresh_devices(force_mtp=False)
        return {"ok": True, "message": "Done. The phone is now reachable at %s over Wi-Fi; you can unplug the cable." % target, "target": target, "state": self.snapshot()}

    # ------------------------------------------------------------------ quit
    def shutdown(self):
        self._stop.set()
        with self.lock:
            for key in list(self.sessions.keys()):
                session = self.sessions.pop(key)
                try:
                    session.stop()
                except Exception:
                    pass
            seen = set()
            for backend in self.all_backends:
                if id(backend) in seen:
                    continue
                seen.add(id(backend))
                try:
                    backend.close()
                except Exception:
                    pass
            self.all_backends = []

    def request_quit(self):
        self.shutdown()
        self.quit_event.set()
        return {"ok": True}


class AppServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = True
    request_queue_size = 64

    def __init__(self, addr, state):
        self.state = state
        super().__init__(addr, ApiHandler)

    def handle_error(self, request, client_address):
        exc = sys.exc_info()[1]
        if isinstance(exc, (BrokenPipeError, ConnectionResetError)):
            return
        try:
            self.state.log("error", "Web server: %s" % exc)
        except Exception:
            pass


class ApiHandler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "OpenDroid/%s" % __version__
    sys_version = ""
    timeout = 180

    @property
    def state(self):
        return self.server.state

    def log_message(self, fmt, *args):
        return

    def parse_request(self):
        if not super().parse_request():
            return False
        port = self.server.server_address[1]
        # Only the control panel page itself may use this API.  This blocks
        # other web pages and DNS-rebinding tricks from driving the local server.
        if not local_host_ok(self.headers.get("Host"), port) or not local_origin_ok(self.headers.get("Origin"), port):
            self.close_connection = True
            self._json({"ok": False, "error": "Forbidden"}, 403)
            return False
        return True

    # -- helpers ---------------------------------------------------------
    def _json(self, obj, status=200):
        data = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        try:
            self.wfile.write(data)
        except (BrokenPipeError, ConnectionResetError, OSError):
            self.close_connection = True

    def _read_json(self):
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = 0
        if length > 2 * 1024 * 1024:
            self.close_connection = True
            raise StateError("Request is too large.", 413)
        raw = self.rfile.read(length) if length > 0 else b""
        if not raw:
            return {}
        try:
            data = json.loads(raw.decode("utf-8"))
        except Exception:
            raise StateError("Invalid request.")
        if not isinstance(data, dict):
            raise StateError("Invalid request.")
        return data

    def _index_bytes(self):
        try:
            with open(WEBUI_FILE, "rb") as fh:
                return fh.read()
        except OSError:
            return (
                b"<!doctype html><meta charset='utf-8'><title>OpenDroid</title>"
                b"<body style='font-family:-apple-system;padding:40px'><h1>OpenDroid</h1>"
                b"<p>The web interface file is missing (opendroid/webui/index.html).</p></body>"
            )

    # -- GET -------------------------------------------------------------
    def do_GET(self):
        parsed = urllib.parse.urlsplit(self.path)
        path = parsed.path
        qs = urllib.parse.parse_qs(parsed.query)
        try:
            if path in ("/", "/index.html"):
                data = self._index_bytes()
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Cache-Control", "no-cache")
                self.end_headers()
                self.wfile.write(data)
                return
            if path == "/favicon.ico":
                self.send_response(204)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            if path == "/api/state":
                return self._json(self.state.snapshot())
            if path == "/api/log":
                try:
                    since = int(qs.get("since", ["0"])[0] or 0)
                except ValueError:
                    since = 0
                return self._json(self.state.get_logs(since))
            if path == "/api/list":
                return self._json({"listing": self.state.list_dir(qs.get("path", [""])[0])})
            if path == "/api/download":
                return self._download(qs.get("path", [""])[0])
            return self._json({"ok": False, "error": "Not found"}, 404)
        except StateError as exc:
            return self._json({"ok": False, "error": exc.message}, exc.status)
        except (BrokenPipeError, ConnectionResetError):
            self.close_connection = True
        except Exception as exc:
            self.state.log("error", "Server error: %s" % exc)
            return self._json({"ok": False, "error": str(exc)}, 500)

    def _download(self, rel):
        name, size, generator = self.state.open_download(rel)
        ctype = mimetypes.guess_type(name)[0] or "application/octet-stream"
        ascii_name = name.encode("ascii", "replace").decode("ascii").replace('"', "_").replace("\\", "_")
        ascii_name = "".join(ch if 32 <= ord(ch) < 127 else "_" for ch in ascii_name) or "file"
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(size))
        self.send_header(
            "Content-Disposition",
            "attachment; filename=\"%s\"; filename*=UTF-8''%s" % (ascii_name, urllib.parse.quote(name, safe="")),
        )
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        try:
            for chunk in generator:
                if chunk:
                    self.wfile.write(chunk)
        except (BrokenPipeError, ConnectionResetError, OSError):
            self.close_connection = True
        except Exception as exc:
            self.state.log("error", "Download failed: %s" % exc)
            self.close_connection = True

    # -- POST ------------------------------------------------------------
    def do_POST(self):
        parsed = urllib.parse.urlsplit(self.path)
        path = parsed.path
        qs = urllib.parse.parse_qs(parsed.query)
        try:
            if path == "/api/upload":
                return self._upload(qs)
            data = self._read_json()
            if path == "/api/select":
                return self._json(self.state.select(str(data.get("key") or "")))
            if path == "/api/refresh":
                return self._json(self.state.refresh())
            if path == "/api/option":
                return self._json(self.state.set_option(str(data.get("value") or "")))
            if path == "/api/mount":
                return self._json(self.state.mount(read_only=bool(data.get("read_only", True)), remount=bool(data.get("remount", False))))
            if path == "/api/unmount":
                return self._json(self.state.unmount())
            if path == "/api/open":
                return self._json(self.state.open_finder())
            if path == "/api/mkdir":
                return self._json(self.state.mkdir(str(data.get("name") or "")))
            if path == "/api/rename":
                return self._json(self.state.rename(str(data.get("path") or ""), str(data.get("new_name") or "")))
            if path == "/api/delete":
                return self._json(self.state.delete(str(data.get("path") or "")))
            if path == "/api/wifi/pair":
                return self._json(self.state.wifi_pair(str(data.get("address") or ""), str(data.get("code") or "")))
            if path == "/api/wifi/connect":
                return self._json(self.state.wifi_connect(str(data.get("address") or "")))
            if path == "/api/wifi/switch":
                return self._json(self.state.wifi_switch(str(data.get("serial") or "")))
            if path == "/api/quit":
                result = self.state.request_quit()
                threading.Thread(target=self.server.shutdown, daemon=True).start()
                return self._json(result)
            return self._json({"ok": False, "error": "Not found"}, 404)
        except StateError as exc:
            return self._json({"ok": False, "error": exc.message}, exc.status)
        except (BrokenPipeError, ConnectionResetError):
            self.close_connection = True
        except Exception as exc:
            self.state.log("error", "Server error: %s" % exc)
            return self._json({"ok": False, "error": str(exc)}, 500)

    def _upload(self, qs):
        dir_rel = qs.get("dir", [""])[0]
        name = qs.get("name", [""])[0]
        if not name or "/" in name or name in (".", ".."):
            raise StateError("Invalid file name.")
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            raise StateError("Missing file size.")
        fd, tmp = tempfile.mkstemp(prefix="upload-", dir=paths.tmp_dir())
        try:
            remaining = length
            with os.fdopen(fd, "wb") as fh:
                while remaining > 0:
                    chunk = self.rfile.read(min(256 * 1024, remaining))
                    if not chunk:
                        break
                    fh.write(chunk)
                    remaining -= len(chunk)
            if remaining > 0:
                self.close_connection = True
                raise StateError("The upload was interrupted.", 400)
            result = self.state.upload_file(dir_rel, name, tmp)
        finally:
            try:
                os.unlink(tmp)
            except OSError:
                pass
        return self._json(result)


def serve_web(port=0, open_browser=True, host="127.0.0.1", ready_callback=None):
    """Start the control panel and block until it is stopped (Ctrl-C, Quit, SIGTERM)."""
    state = AppState()
    state.start()
    server = AppServer((host, port), state)
    actual_port = server.server_address[1]
    url = "http://%s:%d/" % (host, actual_port)
    print("OpenDroid web UI: %s" % url, flush=True)
    url_file = os.environ.get("OPENDROID_URL_FILE")
    if url_file:
        try:
            with open(url_file, "w") as fh:
                fh.write(url)
        except OSError:
            pass
    if ready_callback:
        ready_callback(url)

    def _stop(*_args):
        threading.Thread(target=server.shutdown, daemon=True).start()

    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            signal.signal(sig, _stop)
        except (ValueError, OSError):
            pass
    if open_browser and not os.environ.get("OPENDROID_NO_BROWSER"):
        threading.Thread(target=_open_browser, args=(url,), daemon=True).start()
    try:
        server.serve_forever(poll_interval=0.2)
    finally:
        state.shutdown()
        try:
            server.server_close()
        except Exception:
            pass
        pid_file = os.environ.get("OPENDROID_PID_FILE")
        for stale in (url_file, pid_file):
            if stale:
                try:
                    os.unlink(stale)
                except OSError:
                    pass
    return 0


def _open_browser(url):
    time.sleep(0.25)
    try:
        if sys.platform == "darwin":
            subprocess.Popen(["open", url], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        else:
            webbrowser.open(url)
    except Exception:
        pass
