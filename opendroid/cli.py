"""Command line interface for OpenDroid.

Run ``python3 -m opendroid`` for the app (local control panel in the browser),
or one of the commands below.
"""

import argparse
import json
import os
import posixpath
import signal
import subprocess
import sys
import threading
import time

from . import __version__, mtp, paths
from .adb import Adb, AdbError
from .filesystem import AdbBackend, BackendError, LocalBackend, NotFound
from .mounter import DISKUTIL, UMOUNT, MountError, MountSession, is_mounted_at
from .util import format_time, human_size
from .webdav import DavServer, WebDavApp


def _session_log(source, message):
    print("[%s] %s" % (source, message), flush=True)


def _pick_adb_serial(adb, wanted):
    devices = [d for d in adb.devices() if d.online]
    if wanted:
        return wanted
    if not devices:
        raise SystemExit("No Android device is connected (or USB debugging is not authorised).")
    if len(devices) > 1:
        raise SystemExit("Several devices are connected (%s). Pick one with --serial." % ", ".join(d.serial for d in devices))
    return devices[0].serial


def _wait_until_stopped(message):
    stop = threading.Event()

    def _handler(_signum, _frame):
        stop.set()

    old_int = signal.signal(signal.SIGINT, _handler)
    old_term = signal.signal(signal.SIGTERM, _handler)
    print(message, flush=True)
    try:
        while not stop.wait(0.5):
            pass
    except KeyboardInterrupt:
        pass
    finally:
        signal.signal(signal.SIGINT, old_int)
        signal.signal(signal.SIGTERM, old_term)


def _build_backend_for_mount(args):
    """Return (backend, volume_name, owner_to_close)."""
    if args.demo:
        backend = LocalBackend(args.demo, label="Demo folder", read_only=not args.rw)
        return backend, args.name or os.path.basename(os.path.abspath(args.demo)) or "Demo", None
    if args.mtp is not None:
        raw_devices = mtp.detect_raw()
        if not raw_devices:
            raise SystemExit("No MTP device found. Connect the phone in File Transfer mode.")
        if args.mtp < 0 or args.mtp >= len(raw_devices):
            raise SystemExit("MTP device index out of range (found %d)." % len(raw_devices))
        raw = raw_devices[args.mtp]
        device = raw.open()
        storages = device.storages()
        if not storages:
            device.close()
            raise SystemExit("The MTP device reports no storage.")
        index = args.storage if args.storage is not None else 0
        if index < 0 or index >= len(storages):
            device.close()
            raise SystemExit("Storage index out of range (device has %d)." % len(storages))
        storage = storages[index]
        backend = mtp.MtpBackend(device, storage)
        name = args.name or raw.display_name
        return backend, name, device
    adb = Adb()
    serial = _pick_adb_serial(adb, args.serial)
    try:
        props = adb.get_props(serial)
    except AdbError:
        props = {}
    backend = AdbBackend(adb, serial, root=args.root, label="Internal storage")
    name = args.name or props.get("model") or serial
    return backend, name, None


def cmd_devices(args):
    adb = Adb()
    rows = []
    adb_error = None
    try:
        for dev in adb.devices():
            rows.append(
                {
                    "kind": "adb",
                    "name": dev.display_name,
                    "serial": dev.serial,
                    "state": dev.state,
                    "connection": "Wi-Fi" if dev.is_wifi else "USB",
                }
            )
    except AdbError as exc:
        adb_error = str(exc)
    mtp_ok, mtp_error = mtp._Lib.status()
    if mtp_ok:
        for raw in mtp.detect_raw():
            rows.append({"kind": "mtp", "name": raw.display_name, "serial": raw.key, "state": "available", "connection": "USB (MTP)"})
    if args.json:
        print(json.dumps(rows, indent=2, ensure_ascii=False))
        return 0
    if adb_error:
        print("adb: %s" % adb_error)
    if not rows:
        print("No devices found.")
        print("ADB: connect the phone and accept the USB debugging prompt.")
        print("MTP: set the phone's USB mode to File Transfer.")
        if not mtp_ok:
            print("MTP support is not available: %s" % mtp_error)
        return 1
    for row in rows:
        print("%-4s %-28s %-24s %-14s %s" % (row["kind"].upper(), row["name"], row["serial"], row["state"], row["connection"]))
    return 0


def cmd_mtp(args):
    ok, message = mtp._Lib.status()
    if not ok:
        print("MTP support is not available: %s" % message)
        return 1
    raw_devices = mtp.detect_raw()
    if not raw_devices:
        print("No MTP devices found. Set the phone to File Transfer mode.")
        return 1
    for index, raw in enumerate(raw_devices):
        print("[%d] %s  (%s)" % (index, raw.display_name, raw.key))
        try:
            device = raw.open()
            try:
                for s_index, storage in enumerate(device.storages()):
                    print(
                        "      storage %d: %s  %s free of %s"
                        % (s_index, storage.label, human_size(storage.free), human_size(storage.total))
                    )
            finally:
                device.close()
        except BackendError as exc:
            print("      could not open: %s" % exc)
    return 0


def _backend_for_path(serial, root="/"):
    adb = Adb()
    return AdbBackend(adb, serial, root=root, label="Device")


def cmd_ls(args):
    backend = _backend_for_path(args.serial)
    rel = args.path.strip("/")
    try:
        entries = backend.list(rel)
    except BackendError as exc:
        print("error: %s" % exc, file=sys.stderr)
        return 1
    for entry in entries:
        if entry.is_dir:
            print("%-12s %-16s %s/" % ("<DIR>", format_time(entry.mtime), entry.name))
        else:
            print("%-12s %-16s %s" % (human_size(entry.size), format_time(entry.mtime), entry.name))
    return 0


def cmd_pull(args):
    backend = _backend_for_path(args.serial)
    try:
        backend.download(args.remote.strip("/"), args.local, progress=_print_progress)
        print("")
        print("Saved %s" % args.local)
        return 0
    except BackendError as exc:
        print("error: %s" % exc, file=sys.stderr)
        return 1


def cmd_push(args):
    backend = _backend_for_path(args.serial)
    try:
        backend.upload(args.local, args.remote.strip("/"), progress=_print_progress)
        print("")
        print("Uploaded %s to %s" % (args.local, args.remote))
        return 0
    except BackendError as exc:
        print("error: %s" % exc, file=sys.stderr)
        return 1


def _print_progress(done, total):
    if total:
        sys.stdout.write("\r  %s / %s (%d%%)" % (human_size(done), human_size(total), int(done * 100 / total)))
    else:
        sys.stdout.write("\r  %s" % human_size(done))
    sys.stdout.flush()


def cmd_mount(args):
    try:
        backend, name, owner = _build_backend_for_mount(args)
    except BackendError as exc:
        print("error: %s" % exc, file=sys.stderr)
        return 1
    session = MountSession(
        backend,
        name,
        read_only=not args.rw,
        thumbnails=args.thumbnails,
        log=_session_log,
        mount_base=args.mount_base or None,
    )
    try:
        session.start()
    except MountError as exc:
        print("error: %s" % exc, file=sys.stderr)
        if owner is not None:
            owner.close()
        return 1
    print("Volume : %s" % name)
    print("Mounted: %s" % session.mountpoint)
    print("Server : %s" % session.url)
    print("Access : %s" % ("read & write" if not session.read_only else "read-only"))
    try:
        _wait_until_stopped("Press Ctrl-C to unmount.")
    finally:
        session.stop()
        if owner is not None:
            owner.close()
    print("Unmounted.")
    return 0


def cmd_serve(args):
    if args.demo:
        backend = LocalBackend(args.demo, label="Demo folder", read_only=not args.rw)
        name = args.name or os.path.basename(os.path.abspath(args.demo)) or "Demo"
    else:
        adb = Adb()
        serial = _pick_adb_serial(adb, args.serial)
        backend = AdbBackend(adb, serial, root=args.root, label="Android")
        name = args.name or "Android"
    app = WebDavApp(backend, name, read_only=not args.rw, thumbnails=args.thumbnails, log=_session_log)
    server = DavServer(("127.0.0.1", args.port), app)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.2}, daemon=True)
    thread.start()
    print("Serving %s at http://127.0.0.1:%d/%s" % (name, port, app.prefix.lstrip("/")), flush=True)
    try:
        _wait_until_stopped("Press Ctrl-C to stop.")
    finally:
        server.shutdown()
        server.server_close()
    return 0


def cmd_web(args):
    from .webserver import serve_web

    return serve_web(port=getattr(args, "port", 0) or 0, open_browser=not getattr(args, "no_open", False))


def cmd_unmount(args):
    point = os.path.expanduser(args.mountpoint)
    if not is_mounted_at(point):
        print("Nothing is mounted at %s" % point)
        return 1
    subprocess.run([UMOUNT, point], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    if is_mounted_at(point):
        subprocess.run([DISKUTIL, "unmount", "force", point], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    if is_mounted_at(point):
        print("Could not unmount %s" % point, file=sys.stderr)
        return 1
    try:
        os.rmdir(point)
    except OSError:
        pass
    print("Unmounted %s" % point)
    return 0


def cmd_pair(args):
    ok, text = Adb().pair(args.address, args.code)
    print(text)
    return 0 if ok else 1


def cmd_connect(args):
    ok, text = Adb().connect(args.address)
    print(text)
    if ok:
        print("The phone should now appear in 'opendroid devices'.")
    return 0 if ok else 1


def cmd_wifi(args):
    adb = Adb()
    serial = _pick_adb_serial(adb, args.serial)
    try:
        target = adb.switch_to_wifi(serial, port=args.port, wait=args.wait)
    except AdbError as exc:
        print("error: %s" % exc, file=sys.stderr)
        return 1
    print("Switched %s to Wi-Fi. Connect to it as %s" % (serial, target))
    return 0


def build_parser():
    parser = argparse.ArgumentParser(
        prog="opendroid",
        description="OpenDroid %s - free and open-source Android file transfer and Finder mounting for macOS." % __version__,
    )
    sub = parser.add_subparsers(dest="command")

    p = sub.add_parser("gui", help="open the OpenDroid control panel (default)")
    p.add_argument("--port", type=int, default=0, help="port for the local server (default: pick a free port)")
    p.add_argument("--no-open", action="store_true", help="do not open the browser automatically")
    p.set_defaults(func=cmd_web)

    p = sub.add_parser("web", aliases=["ui"], help="same as 'gui': local control panel in the browser")
    p.add_argument("--port", type=int, default=0, help="port for the local server (default: pick a free port)")
    p.add_argument("--no-open", action="store_true", help="do not open the browser automatically")
    p.set_defaults(func=cmd_web)

    p = sub.add_parser("devices", help="list connected Android devices (ADB and MTP)")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_devices)

    p = sub.add_parser("mtp", help="list MTP devices and their storages")
    p.set_defaults(func=cmd_mtp)

    p = sub.add_parser("ls", help="list a folder on the device over ADB (path like /sdcard/DCIM)")
    p.add_argument("serial")
    p.add_argument("path", nargs="?", default="/sdcard")
    p.set_defaults(func=cmd_ls)

    p = sub.add_parser("pull", help="copy a file from the device to this Mac over ADB")
    p.add_argument("serial")
    p.add_argument("remote")
    p.add_argument("local")
    p.set_defaults(func=cmd_pull)

    p = sub.add_parser("push", help="copy a file from this Mac to the device over ADB")
    p.add_argument("serial")
    p.add_argument("local")
    p.add_argument("remote")
    p.set_defaults(func=cmd_push)

    p = sub.add_parser("mount", help="mount a device as a Finder volume (runs until Ctrl-C)")
    p.add_argument("--serial", help="ADB serial (default: the only device)")
    p.add_argument("--mtp", type=int, help="use MTP device with this index (see 'opendroid mtp')")
    p.add_argument("--storage", type=int, default=None, help="MTP storage index (default 0)")
    p.add_argument("--demo", metavar="DIR", help="mount a local folder instead of a phone")
    p.add_argument("--root", default="/sdcard", help="ADB folder to expose (use / for the whole device)")
    p.add_argument("--name", help="volume name shown in Finder")
    p.add_argument("--rw", action="store_true", help="allow changes from Finder (default: read-only)")
    p.add_argument("--thumbnails", action="store_true", help="let Quick Look build previews")
    p.add_argument("--mount-base", help="folder for mount points (default ~/OpenDroid/Volumes)")
    p.set_defaults(func=cmd_mount)

    p = sub.add_parser("serve", help="serve a device or folder over WebDAV without mounting")
    p.add_argument("--serial")
    p.add_argument("--demo", metavar="DIR")
    p.add_argument("--root", default="/sdcard")
    p.add_argument("--name")
    p.add_argument("--port", type=int, default=0)
    p.add_argument("--rw", action="store_true")
    p.add_argument("--thumbnails", action="store_true")
    p.set_defaults(func=cmd_serve)

    p = sub.add_parser("unmount", help="unmount a volume mounted by OpenDroid")
    p.add_argument("mountpoint")
    p.set_defaults(func=cmd_unmount)

    p = sub.add_parser("pair", help="pair with Android 11+ wireless debugging (address:port + 6 digit code)")
    p.add_argument("address")
    p.add_argument("code")
    p.set_defaults(func=cmd_pair)

    p = sub.add_parser("connect", help="connect to a phone over Wi-Fi (address:port)")
    p.add_argument("address")
    p.set_defaults(func=cmd_connect)

    p = sub.add_parser("wifi", help="switch a USB-connected ADB device to Wi-Fi")
    p.add_argument("serial", nargs="?")
    p.add_argument("--port", type=int, default=5555)
    p.add_argument("--wait", type=float, default=2.0)
    p.set_defaults(func=cmd_wifi)

    p = sub.add_parser("version", help="print the version")
    p.set_defaults(func=lambda _args: (print("OpenDroid %s" % __version__), 0)[1])

    return parser


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    parser = build_parser()
    if not argv:
        from .webserver import serve_web

        return serve_web(port=0, open_browser=True)
    args = parser.parse_args(argv)
    func = getattr(args, "func", None)
    if func is None:
        parser.print_help()
        return 0
    try:
        rc = func(args)
    except AdbError as exc:
        print("adb error: %s" % exc, file=sys.stderr)
        return 1
    except BackendError as exc:
        print("error: %s" % exc, file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        rc = 130
    return rc or 0
