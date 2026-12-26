"""Mount a Backend as a Finder volume with the WebDAV client built into macOS."""

import os
import shlex
import subprocess
import tempfile
import threading
import time
import urllib.parse

from . import paths
from .util import slugify
from .webdav import DavServer, WebDavApp

MOUNT_WEBDAV = "/sbin/mount_webdav"
UMOUNT = "/sbin/umount"
DISKUTIL = "/usr/sbin/diskutil"


class MountError(Exception):
    """Raised when the volume cannot be mounted or unmounted."""


def shlex_join(parts):
    return " ".join(shlex.quote(str(p)) for p in parts)


def is_mounted_at(mountpoint):
    """True when mount(8) lists a webdav volume at mountpoint."""
    try:
        cp = subprocess.run(["/sbin/mount"], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=10)
    except Exception:
        return False
    text = cp.stdout.decode("utf-8", "replace")
    target = os.path.realpath(os.path.expanduser(mountpoint))
    for line in text.splitlines():
        # "http://127.0.0.1:1234/Android/ on /Users/me/OpenDroid/Volumes/Pixel-7 (webdav, ...)"
        if " on %s (webdav" % target in line:
            return True
    return False


def open_in_finder(path):
    if not os.path.exists(path):
        raise MountError("Path does not exist: %s" % path)
    subprocess.Popen(["open", path], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


class MountSession:
    """One mounted volume: a private WebDAV server plus a mount_webdav mount."""

    def __init__(self, backend, volume_name, read_only=True, thumbnails=False, log=None, mount_base=None):
        self.backend = backend
        self.volume_name = (volume_name or "Android").strip() or "Android"
        self.read_only = read_only
        self.thumbnails = thumbnails
        self._log = log or (lambda *a, **k: None)
        self.mount_base = mount_base or paths.mount_base()
        self.app = WebDavApp(
            backend, self.volume_name, read_only=read_only, thumbnails=thumbnails, log=self._dav_log
        )
        self.server = None
        self.thread = None
        self.port = None
        self.url = None
        self.mountpoint = None
        self.mounted = False
        self.started_at = None

    def _dav_log(self, source, message):
        self._log(source, message)

    def start(self):
        os.makedirs(self.mount_base, exist_ok=True)
        slug = slugify(self.volume_name, "Android")
        self.mountpoint = os.path.join(self.mount_base, slug)
        if is_mounted_at(self.mountpoint):
            raise MountError("A volume is already mounted at %s" % self.mountpoint)
        os.makedirs(self.mountpoint, exist_ok=True)
        try:
            self.server = DavServer(("127.0.0.1", 0), self.app)
        except OSError as exc:
            raise MountError("Could not start the local file server: %s" % exc)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(
            target=self.server.serve_forever, kwargs={"poll_interval": 0.2}, name="opendroid-webdav", daemon=True
        )
        self.thread.start()
        self.url = "http://127.0.0.1:%d/%s" % (self.port, urllib.parse.quote(self.volume_name, safe=""))
        # -S suppresses every dialog (authentication, non-responsive server) and
        # lets mount_webdav return as soon as the volume is attached.
        cmd = [MOUNT_WEBDAV, "-S"]
        if self.read_only:
            cmd += ["-o", "ro"]
        cmd += ["-v", self.volume_name, self.url, self.mountpoint]
        self._log("mount", shlex_join(cmd))
        # Redirect to a regular file, never a pipe: webdavfs_agent inherits the
        # descriptors and would keep a pipe open until the volume is unmounted.
        try:
            with tempfile.TemporaryFile() as output_file:
                cp = subprocess.run(
                    cmd, stdin=subprocess.DEVNULL, stdout=output_file, stderr=output_file, timeout=45
                )
                output_file.seek(0)
                output = output_file.read().decode("utf-8", "replace").strip()
            returncode = cp.returncode
        except Exception as exc:
            self._shutdown_server()
            raise MountError("mount_webdav could not run: %s" % exc)
        if returncode != 0 or not is_mounted_at(self.mountpoint):
            self._shutdown_server()
            try:
                os.rmdir(self.mountpoint)
            except OSError:
                pass
            raise MountError("macOS could not mount the volume: %s" % (output or "mount_webdav failed"))
        self.mounted = True
        self.started_at = time.time()
        self._log("mount", 'Mounted "%s" at %s' % (self.volume_name, self.mountpoint))
        return self

    def stop(self):
        """Unmount the volume and stop the local server. Safe to call twice."""
        if self.mounted and self.mountpoint:
            try:
                subprocess.run(
                    [UMOUNT, self.mountpoint], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=30
                )
            except Exception:
                pass
            if is_mounted_at(self.mountpoint):
                try:
                    subprocess.run(
                        [DISKUTIL, "unmount", "force", self.mountpoint],
                        stdin=subprocess.DEVNULL,
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        timeout=30,
                    )
                except Exception:
                    pass
            still = is_mounted_at(self.mountpoint)
            self.mounted = still
            if still:
                self._log("mount", "Could not unmount %s" % self.mountpoint)
            else:
                self._log("mount", "Unmounted %s" % self.mountpoint)
        self._shutdown_server()
        if self.mountpoint and not is_mounted_at(self.mountpoint):
            try:
                os.rmdir(self.mountpoint)
            except OSError:
                pass

    def _shutdown_server(self):
        server, thread = self.server, self.thread
        self.server = None
        self.thread = None
        if server is not None:
            try:
                server.shutdown()
            except Exception:
                pass
            try:
                server.server_close()
            except Exception:
                pass
        if thread is not None and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout=3)

    def reveal(self):
        if self.mounted and self.mountpoint:
            open_in_finder(self.mountpoint)
