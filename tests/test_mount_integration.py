"""Real Finder-volume integration test (macOS only, no phone needed).

Uses the fake adb device, starts MountSession, mounts through macOS's own
mount_webdav, and checks reads, writes, moves, deletes and unmount.
"""

import http.client
import os
import shutil
import socket
import sys
import tempfile
import time
import unittest

PROJECT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for _p in (PROJECT, os.path.join(PROJECT, "tests")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from opendroid.adb import Adb  # noqa: E402
from opendroid.filesystem import AdbBackend, NotFound  # noqa: E402
from opendroid.mounter import MountError, MountSession, is_mounted_at  # noqa: E402

FAKE_ADB = os.path.join(PROJECT, "tests", "fake_adb.py")
from test_core import make_fake_device  # noqa: E402


def wait_for(predicate, timeout=15.0, interval=0.15, message="condition"):
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            if predicate():
                return True
        except Exception:
            pass
        time.sleep(interval)
    raise AssertionError("Timed out waiting for " + message)


class TestMountSession(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="opendroid-mount-")
        self.device_root = make_fake_device(self.tmp)
        self.sdcard = os.path.join(self.device_root, "sdcard")
        self._env = dict(os.environ)
        os.environ["FAKE_ADB_ROOT"] = self.device_root
        os.environ.pop("FAKE_ADB_NO_DEVICE", None)
        os.environ["OPENDROID_ADB"] = FAKE_ADB
        self.logs = []
        self.mount_base = os.path.join(self.tmp, "volumes")
        self.backend = AdbBackend(
            Adb(binary=FAKE_ADB, log=lambda s, m: self.logs.append((s, m))),
            "FAKE123",
            root="/sdcard",
            label="Internal storage",
            cache_ttl=0.2,
        )
        self.sessions = []

    def tearDown(self):
        for session in self.sessions:
            try:
                session.stop()
            except Exception:
                pass
        os.environ.clear()
        os.environ.update(self._env)
        shutil.rmtree(self.tmp, ignore_errors=True)

    def start(self, read_only, name="Pixel 7"):
        session = MountSession(
            self.backend,
            name,
            read_only=read_only,
            log=lambda s, m: self.logs.append((s, m)),
            mount_base=self.mount_base,
        )
        session.start()
        self.sessions.append(session)
        return session

    def test_read_only_volume(self):
        session = self.start(True)
        mp = session.mountpoint
        self.assertEqual(os.path.basename(mp), "Pixel-7")
        self.assertTrue(is_mounted_at(mp), "volume should be mounted")
        self.assertIn("/Pixel%207", session.url)
        names = os.listdir(mp)
        for expected in ("DCIM", "Download", "Empty Folder", ".hidden", "link_to_download"):
            self.assertIn(expected, names)
        with open(os.path.join(mp, "Download", "hello.txt"), "r") as fh:
            self.assertEqual(fh.read(), "hello world")
        photo = bytes(range(256)) * 1200
        with open(os.path.join(mp, "DCIM", "Camera", "photo.jpg"), "rb") as fh:
            self.assertEqual(fh.read(), photo)
        with open(os.path.join(mp, "DCIM", "Camera", "photo.jpg"), "rb") as fh:
            fh.seek(1000)
            self.assertEqual(fh.read(500), photo[1000:1500])
        self.assertEqual(sorted(os.listdir(os.path.join(mp, "DCIM"))), ["Camera", "note.txt"])
        self.assertEqual(os.listdir(os.path.join(mp, "Empty Folder")), [])
        # Special metadata file is served (Mac sees a zero-byte file, never the phone's flash).
        with open(os.path.join(mp, ".metadata_never_index"), "rb") as fh:
            self.assertEqual(fh.read(), b"")
        # A read-only mount refuses new files (Finder greys out editing).
        with self.assertRaises(OSError):
            with open(os.path.join(mp, "blocked.txt"), "w") as fh:
                fh.write("nope")
        self.assertFalse(os.path.exists(os.path.join(self.sdcard, "blocked.txt")))
        session.stop()
        self.assertFalse(is_mounted_at(mp), "volume should be unmounted after stop")
        self.assertFalse(os.path.exists(mp))

    def test_read_write_volume(self):
        session = self.start(False)
        mp = session.mountpoint
        self.assertTrue(is_mounted_at(mp))
        # 1. Create a file through the Finder mount.
        with open(os.path.join(mp, "FromFinder.txt"), "w") as fh:
            fh.write("written through the mounted volume\n")
        wait_for(lambda: os.path.exists(os.path.join(self.sdcard, "FromFinder.txt")), message="upload of FromFinder.txt")
        self.assertEqual(open(os.path.join(self.sdcard, "FromFinder.txt")).read(), "written through the mounted volume\n")
        # 2. Create a folder through the mount.
        os.mkdir(os.path.join(mp, "NewFolderFromFinder"))
        wait_for(lambda: os.path.isdir(os.path.join(self.sdcard, "NewFolderFromFinder")), message="folder creation")
        # 3. Rename / move through the mount.
        os.rename(
            os.path.join(mp, "FromFinder.txt"),
            os.path.join(mp, "NewFolderFromFinder", "Moved.txt"),
        )
        wait_for(lambda: os.path.exists(os.path.join(self.sdcard, "NewFolderFromFinder", "Moved.txt")), message="move")
        self.assertFalse(os.path.exists(os.path.join(self.sdcard, "FromFinder.txt")))
        # 4. Overwrite an existing file through the mount.
        with open(os.path.join(mp, "NewFolderFromFinder", "Moved.txt"), "w") as fh:
            fh.write("second version")
        wait_for(
            lambda: open(os.path.join(self.sdcard, "NewFolderFromFinder", "Moved.txt")).read() == "second version",
            message="overwrite",
        )
        # 5. A file that appears on the phone is readable from the mount.
        with open(os.path.join(self.sdcard, "DCIM", "from_phone.txt"), "w") as fh:
            fh.write("hello from the phone")
        wait_for(
            lambda: open(os.path.join(mp, "DCIM", "from_phone.txt")).read() == "hello from the phone",
            message="reading a new file from the phone",
        )
        # 6. Delete through the mount.
        os.unlink(os.path.join(mp, "NewFolderFromFinder", "Moved.txt"))
        wait_for(lambda: not os.path.exists(os.path.join(self.sdcard, "NewFolderFromFinder", "Moved.txt")), message="delete")
        session.stop()
        self.assertFalse(is_mounted_at(mp))

    def test_request_guard_and_truncated_put(self):
        session = self.start(False)
        port = session.port
        # A request with a foreign Host header is rejected (DNS-rebinding guard).
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
        try:
            conn.request("PROPFIND", "/Pixel%207/", headers={"Host": "evil.example", "Depth": "0"})
            res = conn.getresponse()
            res.read()
            self.assertEqual(res.status, 403)
        finally:
            conn.close()
        # A PUT that stops before sending all promised bytes is refused, not saved.
        request = (
            "PUT /Pixel%%207/partial.txt HTTP/1.1\r\n"
            "Host: 127.0.0.1:%d\r\n"
            "Content-Length: 5000\r\n"
            "\r\n" % port
        ).encode("ascii")
        sock = socket.create_connection(("127.0.0.1", port), timeout=10)
        try:
            sock.sendall(request + b"x" * 100)
            sock.shutdown(socket.SHUT_WR)
            data = b""
            while True:
                chunk = sock.recv(65536)
                if not chunk:
                    break
                data += chunk
        finally:
            sock.close()
        self.assertIn(b" 400 ", data.split(b"\r\n", 1)[0])
        self.assertFalse(os.path.exists(os.path.join(self.sdcard, "partial.txt")))
        # The mounted volume still accepts a normal write afterwards.
        with open(os.path.join(session.mountpoint, "after.txt"), "w") as fh:
            fh.write("ok")
        wait_for(lambda: os.path.exists(os.path.join(self.sdcard, "after.txt")), message="write after truncated PUT")
        session.stop()
        self.assertFalse(is_mounted_at(session.mountpoint))

    def test_volume_name_with_space_and_second_session_conflict(self):
        session = self.start(True, name="My Phone")
        self.assertTrue(is_mounted_at(session.mountpoint))
        self.assertEqual(os.path.basename(session.mountpoint), "My-Phone")
        self.assertIn("/My%20Phone", session.url)
        self.assertIn("Download", os.listdir(session.mountpoint))
        other = MountSession(self.backend, "My Phone", read_only=True, mount_base=self.mount_base)
        with self.assertRaises(MountError):
            other.start()
        session.stop()
        self.assertFalse(is_mounted_at(session.mountpoint))


if __name__ == "__main__":
    unittest.main(verbosity=2)
