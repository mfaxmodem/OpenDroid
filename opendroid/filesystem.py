"""File system backends: ADB, MTP and a local folder (demo / tests).

All backends speak the same small interface and use paths relative to the
exposed root ("" is the root, "DCIM/Camera" is a nested folder).
"""

import os
import posixpath
import secrets
import shutil
import tempfile
import threading
import time
from dataclasses import dataclass

from .adb import AdbError
from .util import sh_quote as q


class BackendError(Exception):
    """Generic backend failure."""


class NotFound(BackendError):
    pass


class AlreadyExists(BackendError):
    pass


class NotADirectory(BackendError):
    pass


class BackendReadOnly(BackendError):
    pass


class NoSpace(BackendError):
    pass


@dataclass
class Entry:
    name: str
    is_dir: bool = False
    size: int = 0
    mtime: float = 0.0


def norm_rel(path):
    """Normalise a relative path; reject anything trying to climb out."""
    parts = []
    for seg in (path or "").replace("\\", "/").split("/"):
        if seg in ("", "."):
            continue
        if seg == "..":
            raise BackendError("Invalid path")
        parts.append(seg)
    return "/".join(parts)


def join_rel(*parts):
    clean = [norm_rel(p) for p in parts if p not in (None, "", ".")]
    clean = [c for c in clean if c]
    return "/".join(clean)


def parent_rel(rel):
    rel = norm_rel(rel)
    if not rel:
        return ""
    return posixpath.dirname(rel)


def base_name(rel):
    rel = norm_rel(rel)
    return posixpath.basename(rel) if rel else ""


def _load_all_lines(text):
    return [line.rstrip("\r") for line in text.replace("\r\n", "\n").replace("\r", "\n").split("\n")]


def _parse_ftype(ftype):
    low = (ftype or "").strip().lower()
    return low.startswith("dir")


def _safe_float(text):
    try:
        return float(text)
    except (TypeError, ValueError):
        return 0.0


def _safe_int(text):
    try:
        return int(text)
    except (TypeError, ValueError):
        return 0


class Backend:
    """Interface implemented by every backend."""

    label = "Device"
    supports_copy = True

    def list(self, rel):
        raise NotImplementedError

    def stat(self, rel):
        raise NotImplementedError

    def free(self):
        """Return (total_bytes, free_bytes) or None when unknown."""
        return None

    def stream(self, rel, start=0, length=None):
        raise NotImplementedError

    def download(self, rel, local_path, progress=None, cancel=None):
        info = self.stat(rel)
        if info.is_dir:
            raise BackendError("Cannot download a folder")
        total = info.size
        done = 0
        try:
            with open(local_path, "wb") as fh:
                for chunk in self.stream(rel, 0, None):
                    if not chunk:
                        continue
                    fh.write(chunk)
                    done += len(chunk)
                    if progress:
                        progress(done, total)
                    if cancel and cancel():
                        raise BackendError("Transfer cancelled")
        except Exception:
            try:
                os.unlink(local_path)
            except OSError:
                pass
            raise
        if total and done != total:
            try:
                os.unlink(local_path)
            except OSError:
                pass
            raise BackendError("Transfer was incomplete (%d of %d bytes)" % (done, total))
        return local_path

    def upload(self, local_path, rel, progress=None, cancel=None):
        raise NotImplementedError

    def mkdir(self, rel):
        raise NotImplementedError

    def delete(self, rel):
        raise NotImplementedError

    def copy(self, src, dst):
        src, dst = norm_rel(src), norm_rel(dst)
        info = self.stat(src)
        if info.is_dir:
            self.mkdir(dst)
            for child in self.list(src):
                self.copy(join_rel(src, child.name), join_rel(dst, child.name))
            return
        fd, tmp = tempfile.mkstemp(prefix="opendroid-copy-", dir=tempfile.gettempdir())
        os.close(fd)
        try:
            self.download(src, tmp)
            self.upload(tmp, dst)
        finally:
            try:
                os.unlink(tmp)
            except OSError:
                pass

    def move(self, src, dst):
        self.copy(src, dst)
        self.delete(src)

    def close(self):
        pass


class AdbBackend(Backend):
    """Android device over ADB. root is the device folder exposed as '/'."""

    def __init__(self, adb, serial, root="/sdcard", label="Android", log=None, cache_ttl=4.0):
        self.adb = adb
        self.serial = serial
        root = (root or "/sdcard").strip()
        if root in ("", "/"):
            self.root = "/"
        else:
            self.root = "/" + root.strip("/")
        self.label = label
        self._log = log or (lambda *a, **k: None)
        self.cache_ttl = cache_ttl
        self._lock = threading.Lock()
        self._list_cache = {}
        self._free_cache = None

    # -- helpers ---------------------------------------------------------
    def _abs(self, rel):
        rel = norm_rel(rel)
        if not rel:
            return self.root
        if self.root == "/":
            return "/" + rel
        return self.root + "/" + rel

    def _invalidate(self, rel=None):
        with self._lock:
            if rel is None:
                self._list_cache.clear()
            else:
                self._list_cache.pop(norm_rel(rel), None)
                self._list_cache.pop("", None)

    def _shell(self, cmd, timeout=60):
        rc, out, err = self.adb.shell(self.serial, cmd, timeout=timeout)
        text = out.decode("utf-8", "replace") if out else ""
        err_text = err.decode("utf-8", "replace") if err else ""
        return rc, text, err_text

    # -- operations ------------------------------------------------------
    def list(self, rel):
        rel = norm_rel(rel)
        now = time.time()
        with self._lock:
            cached = self._list_cache.get(rel)
            if cached and now - cached[0] < self.cache_ttl:
                return [Entry(e.name, e.is_dir, e.size, e.mtime) for e in cached[1]]
        abs_path = self._abs(rel)
        a = q(abs_path)
        # One stat call for all entries: fast even for huge folders such as the
        # root of an SD card, where one call per file can take minutes.
        # "|| true" keeps the shell quiet when the folder is empty (the glob
        # patterns then match nothing and stat only prints errors).
        cmd = "stat -L -c '%%F|%%s|%%Y|%%n' %s/* %s/.[!.]* %s/..?* 2>&1 || true" % (a, a, a)
        rc, out, err = self._shell(cmd)
        if "argument list too long" in (out + err).lower():
            # Extremely large folder: all names do not fit in one shell command.
            cmd = (
                "for f in %s/* %s/.[!.]* %s/..?*; do "
                '[ -e "$f" ] || [ -L "$f" ] || continue; '
                "stat -L -c '%%F|%%s|%%Y|%%n' \"$f\" 2>/dev/null || echo \"other|0|0|$f\"; "
                "done"
            ) % (a, a, a)
            rc, out, err = self._shell(cmd, timeout=180)
        if rc != 0 and not out.strip():
            raise BackendError((err or out).strip() or "Could not list %s" % (rel or "/"))
        entries = []
        prefix = abs_path.rstrip("/") + "/"
        for line in _load_all_lines(out):
            if not line.strip():
                continue
            parts = line.split("|", 3)
            if len(parts) < 4:
                continue
            ftype, size, mtime, full = parts
            if not full.startswith(prefix):
                continue
            name = full[len(prefix):]
            if not name or "/" in name:
                continue
            entries.append(Entry(name, _parse_ftype(ftype), _safe_int(size), _safe_float(mtime)))
        if not entries:
            # Empty folder or a path that does not exist: ask stat().
            info = self.stat(rel)
            if not info.is_dir:
                raise NotADirectory("Not a folder: %s" % (rel or "/"))
            entries = []
        entries.sort(key=lambda e: (not e.is_dir, e.name.lower()))
        with self._lock:
            self._list_cache[rel] = (now, [Entry(e.name, e.is_dir, e.size, e.mtime) for e in entries])
        return entries

    def stat(self, rel):
        rel = norm_rel(rel)
        abs_path = self._abs(rel)
        rc, out, err = self._shell("stat -L -c '%%F|%%s|%%Y' %s" % q(abs_path), timeout=30)
        if rc != 0:
            raise NotFound("Not found: %s" % (rel or "/"))
        line = ""
        for candidate in _load_all_lines(out):
            if "|" in candidate:
                line = candidate
                break
        if not line:
            raise NotFound("Not found: %s" % (rel or "/"))
        parts = line.split("|")
        if len(parts) < 3:
            raise NotFound("Not found: %s" % (rel or "/"))
        name = base_name(rel) or self.label
        return Entry(name, _parse_ftype(parts[0]), _safe_int(parts[1]), _safe_float(parts[2]))

    def free(self):
        now = time.time()
        with self._lock:
            if self._free_cache and now - self._free_cache[0] < 10:
                return self._free_cache[1]
        try:
            rc, out, err = self._shell("df -k %s" % q(self.root), timeout=20)
        except AdbError:
            return None
        if rc != 0:
            return None
        lines = [ln for ln in _load_all_lines(out) if ln.strip()]
        result = None
        for line in reversed(lines):
            cols = line.split()
            if len(cols) >= 4 and cols[1].isdigit() and cols[3].isdigit():
                # toybox: Filesystem 1K-blocks Used Available Use% Mounted on
                total = int(cols[1]) * 1024
                free = int(cols[3]) * 1024
                if cols[1].isdigit() and len(cols) >= 6 and cols[2].isdigit():
                    total = int(cols[1]) * 1024
                    free = int(cols[3]) * 1024
                result = (total, free)
                break
        with self._lock:
            self._free_cache = (now, result)
        return result

    def _stream_command(self, rel, start, length):
        abs_path = q(self._abs(rel))
        if length is not None:
            return "tail -c +%d %s | head -c %d" % (int(start) + 1, abs_path, int(length))
        if start and int(start) > 0:
            return "tail -c +%d %s" % (int(start) + 1, abs_path)
        return "cat %s" % abs_path

    def stream(self, rel, start=0, length=None, cancel=None):
        rel = norm_rel(rel)
        start = int(start or 0)
        if length is not None:
            length = int(length)
            if length <= 0:
                return
        proc = self.adb.exec_out(self.serial, self._stream_command(rel, start, length))
        received = 0
        try:
            while True:
                chunk = proc.stdout.read(128 * 1024)
                if not chunk:
                    break
                received += len(chunk)
                yield chunk
                if cancel and cancel():
                    break
        finally:
            try:
                if proc.poll() is None:
                    proc.terminate()
            except OSError:
                pass
            try:
                proc.stdout.close()
            except OSError:
                pass
            try:
                proc.wait(timeout=5)
            except Exception:
                pass
        if length is not None and received < length and not (cancel and cancel()):
            raise BackendError("Short read from device (%d of %d bytes)" % (received, length))

    def upload(self, local_path, rel, progress=None, cancel=None):
        rel = norm_rel(rel)
        if not rel:
            raise BackendError("Cannot upload to the volume root")
        try:
            existing = self.stat(rel)
        except NotFound:
            existing = None
        if existing is not None and existing.is_dir:
            raise BackendError("A folder with that name exists")
        total = os.path.getsize(local_path)
        parent = parent_rel(rel)
        parent_abs = self._abs(parent)
        token = secrets.token_hex(6)
        tmp_name = ".opendroid-tmp-%s" % token
        tmp_abs = parent_abs.rstrip("/") + "/" + tmp_name
        tmp_rel = join_rel(parent, tmp_name)
        final_abs = self._abs(rel)
        try:
            self.adb.push(self.serial, local_path, tmp_abs, timeout=max(120, int(total / 1024 / 1024 * 6) + 60))
            info = self.stat(tmp_rel)
            if info.size != total:
                raise BackendError("Upload check failed: device has %d of %d bytes" % (info.size, total))
            rc, out, err = self._shell("mv -f %s %s" % (q(tmp_abs), q(final_abs)), timeout=60)
            if rc != 0:
                raise BackendError((err or out).strip() or "Could not move the uploaded file into place")
        except AdbError as exc:
            try:
                self._shell("rm -f %s" % q(tmp_abs), timeout=20)
            except Exception:
                pass
            raise BackendError(str(exc))
        except Exception:
            try:
                self._shell("rm -f %s" % q(tmp_abs), timeout=20)
            except Exception:
                pass
            raise
        self._invalidate(parent)
        if progress:
            progress(total, total)

    def mkdir(self, rel):
        rel = norm_rel(rel)
        if not rel:
            raise AlreadyExists("Folder exists")
        try:
            self.stat(rel)
            raise AlreadyExists("Already exists: %s" % rel)
        except NotFound:
            pass
        abs_path = self._abs(rel)
        rc, out, err = self._shell("mkdir %s" % q(abs_path), timeout=30)
        if rc != 0:
            msg = (err or out).strip()
            if "No such file" in msg or "not found" in msg.lower():
                raise NotFound("Parent folder does not exist")
            if "exists" in msg.lower():
                raise AlreadyExists(msg)
            raise BackendError(msg or "Could not create folder")
        self._invalidate(parent_rel(rel))

    def delete(self, rel):
        rel = norm_rel(rel)
        if not rel:
            raise BackendError("Refusing to delete the volume root")
        self.stat(rel)  # raises NotFound when missing
        abs_path = self._abs(rel)
        rc, out, err = self._shell("rm -rf %s" % q(abs_path), timeout=120)
        if rc != 0:
            raise BackendError((err or out).strip() or "Could not delete %s" % rel)
        self._invalidate(parent_rel(rel))
        self._invalidate(rel)

    def move(self, src, dst):
        src, dst = norm_rel(src), norm_rel(dst)
        if not src or not dst:
            raise BackendError("Invalid move")
        self.stat(src)
        rc, out, err = self._shell("mv -f %s %s" % (q(self._abs(src)), q(self._abs(dst))), timeout=120)
        if rc != 0:
            msg = (err or out).strip()
            if "No such file" in msg or "not found" in msg.lower():
                raise NotFound("Destination folder does not exist")
            raise BackendError(msg or "Could not move %s" % src)
        self._invalidate(parent_rel(src))
        self._invalidate(parent_rel(dst))
        self._invalidate(dst)

    def copy(self, src, dst):
        src, dst = norm_rel(src), norm_rel(dst)
        if not src or not dst:
            raise BackendError("Invalid copy")
        self.stat(src)
        rc, out, err = self._shell("cp -R %s %s" % (q(self._abs(src)), q(self._abs(dst))), timeout=600)
        if rc != 0:
            msg = (err or out).strip()
            if "No such file" in msg or "not found" in msg.lower():
                raise NotFound("Destination folder does not exist")
            raise BackendError(msg or "Could not copy %s" % src)
        self._invalidate(parent_rel(dst))
        self._invalidate(dst)


class LocalBackend(Backend):
    """A folder on this Mac, used for demos and for tests without a phone."""

    label = "Local folder"

    def __init__(self, root, label="Local folder", read_only=False, cache_ttl=1.0):
        self.root = os.path.abspath(os.path.expanduser(root))
        self.label = label
        self.read_only = read_only
        self._lock = threading.Lock()

    def _abs(self, rel):
        rel = norm_rel(rel)
        path = os.path.abspath(os.path.join(self.root, *rel.split("/"))) if rel else self.root
        if path != self.root and not path.startswith(self.root + os.sep):
            raise BackendError("Invalid path")
        return path

    def _check_writable(self):
        if self.read_only:
            raise BackendReadOnly("This folder is opened read-only")

    def list(self, rel):
        path = self._abs(rel)
        if not os.path.isdir(path):
            raise NotFound("Not a folder: %s" % (rel or "/"))
        entries = []
        try:
            with os.scandir(path) as it:
                for item in it:
                    try:
                        st = item.stat()
                        entries.append(Entry(item.name, item.is_dir(), st.st_size, st.st_mtime))
                    except OSError:
                        pass
        except PermissionError:
            raise BackendError("Permission denied: %s" % path)
        entries.sort(key=lambda e: (not e.is_dir, e.name.lower()))
        return entries

    def stat(self, rel):
        path = self._abs(rel)
        try:
            st = os.stat(path)
        except FileNotFoundError:
            raise NotFound("Not found: %s" % (rel or "/"))
        name = base_name(rel) or self.label
        return Entry(name, os.path.isdir(path), st.st_size, st.st_mtime)

    def free(self):
        try:
            usage = shutil.disk_usage(self.root)
            return (usage.total, usage.free)
        except OSError:
            return None

    def stream(self, rel, start=0, length=None, cancel=None):
        path = self._abs(rel)
        start = int(start or 0)
        try:
            with open(path, "rb") as fh:
                if start:
                    fh.seek(start)
                remaining = None if length is None else int(length)
                while True:
                    want = 128 * 1024 if remaining is None else min(128 * 1024, remaining)
                    if want <= 0:
                        break
                    chunk = fh.read(want)
                    if not chunk:
                        break
                    yield chunk
                    if remaining is not None:
                        remaining -= len(chunk)
                    if cancel and cancel():
                        break
        except FileNotFoundError:
            raise NotFound("Not found: %s" % rel)
        except IsADirectoryError:
            raise BackendError("Cannot read a folder")

    def download(self, rel, local_path, progress=None, cancel=None):
        self.stat(rel)
        return super().download(rel, local_path, progress, cancel)

    def upload(self, local_path, rel, progress=None, cancel=None):
        self._check_writable()
        rel = norm_rel(rel)
        if not rel:
            raise BackendError("Cannot upload to the volume root")
        path = self._abs(rel)
        parent = os.path.dirname(path)
        if not os.path.isdir(parent):
            raise NotFound("Parent folder does not exist")
        if os.path.isdir(path):
            raise BackendError("A folder with that name exists")
        total = os.path.getsize(local_path)
        tmp = os.path.join(parent, ".opendroid-tmp-%s" % secrets.token_hex(6))
        try:
            done = 0
            with open(local_path, "rb") as src, open(tmp, "wb") as dst:
                while True:
                    if cancel and cancel():
                        raise BackendError("Transfer cancelled")
                    chunk = src.read(256 * 1024)
                    if not chunk:
                        break
                    dst.write(chunk)
                    done += len(chunk)
                    if progress:
                        progress(done, total)
            os.replace(tmp, path)
        finally:
            if os.path.exists(tmp):
                try:
                    os.unlink(tmp)
                except OSError:
                    pass
        return path

    def mkdir(self, rel):
        self._check_writable()
        rel = norm_rel(rel)
        if not rel:
            raise AlreadyExists("Folder exists")
        path = self._abs(rel)
        if os.path.exists(path):
            raise AlreadyExists("Already exists: %s" % rel)
        if not os.path.isdir(os.path.dirname(path)):
            raise NotFound("Parent folder does not exist")
        try:
            os.mkdir(path)
        except FileExistsError:
            raise AlreadyExists("Already exists: %s" % rel)

    def delete(self, rel):
        self._check_writable()
        rel = norm_rel(rel)
        if not rel:
            raise BackendError("Refusing to delete the volume root")
        path = self._abs(rel)
        if not os.path.lexists(path):
            raise NotFound("Not found: %s" % rel)
        if os.path.isdir(path) and not os.path.islink(path):
            shutil.rmtree(path)
        else:
            os.unlink(path)

    def move(self, src, dst):
        self._check_writable()
        src, dst = norm_rel(src), norm_rel(dst)
        if not src or not dst:
            raise BackendError("Invalid move")
        spath, dpath = self._abs(src), self._abs(dst)
        if not os.path.lexists(spath):
            raise NotFound("Not found: %s" % src)
        if not os.path.isdir(os.path.dirname(dpath)):
            raise NotFound("Destination folder does not exist")
        shutil.move(spath, dpath)

    def copy(self, src, dst):
        self._check_writable()
        src, dst = norm_rel(src), norm_rel(dst)
        if not src or not dst:
            raise BackendError("Invalid copy")
        spath, dpath = self._abs(src), self._abs(dst)
        if not os.path.lexists(spath):
            raise NotFound("Not found: %s" % src)
        if not os.path.isdir(os.path.dirname(dpath)):
            raise NotFound("Destination folder does not exist")
        if os.path.isdir(spath):
            shutil.copytree(spath, dpath)
        else:
            shutil.copy2(spath, dpath)
