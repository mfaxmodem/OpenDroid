"""End-to-end tests for the local web control panel (HTTP API + real WebDAV mount)."""

import http.client
import json
import os
import shutil
import sys
import tempfile
import threading
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from opendroid import webserver  # noqa: E402
from opendroid.mounter import is_mounted_at  # noqa: E402

FAKE_ADB = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fake_adb.py")


class WebServerTest(unittest.TestCase):
    def setUp(self):
        self.device_root = tempfile.mkdtemp(prefix="od_fake_")
        self.mount_base = tempfile.mkdtemp(prefix="od_mounts_")
        self.addCleanup(lambda: shutil.rmtree(self.device_root, ignore_errors=True))
        self.addCleanup(lambda: shutil.rmtree(self.mount_base, ignore_errors=True))
        os.makedirs(os.path.join(self.device_root, "sdcard", "DCIM", "Camera"))
        os.makedirs(os.path.join(self.device_root, "sdcard", "Download"))
        os.makedirs(os.path.join(self.device_root, "sdcard", "Empty Folder"))
        os.makedirs(os.path.join(self.device_root, "internal"))
        os.makedirs(os.path.join(self.device_root, "storage", "SD1234-ABCD", "CardFolder"))
        with open(os.path.join(self.device_root, "storage", "SD1234-ABCD", "CardFolder", "oncard.txt"), "w") as fh:
            fh.write("on the card")
        with open(os.path.join(self.device_root, "sdcard", "Download", "hello.txt"), "w") as fh:
            fh.write("hello world")
        with open(os.path.join(self.device_root, "sdcard", "DCIM", "note.txt"), "w") as fh:
            fh.write("a note")
        self._env = {
            "OPENDROID_ADB": FAKE_ADB,
            "FAKE_ADB_ROOT": self.device_root,
            "OPENDROID_MTP_DISABLED": "1",
            "OPENDROID_MOUNT_BASE": self.mount_base,
            "FAKE_ADB_DF_AVAIL_KB": "600000",
        }
        self._old = {k: os.environ.get(k) for k in self._env}
        os.environ.update(self._env)
        self.state = webserver.AppState()
        self.state.start()
        self.server = webserver.AppServer(("127.0.0.1", 0), self.state)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        self.thread.start()
        self.addCleanup(self._teardown)

    def _teardown(self):
        try:
            self.state.shutdown()
        finally:
            self.server.shutdown()
            self.server.server_close()
            self.thread.join(timeout=3)
            for key, value in self._old.items():
                if value is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = value

    # -- helpers ---------------------------------------------------------
    def request(self, method, path, body=None, raw=None, headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=60)
        try:
            hdrs = dict(headers or {})
            if raw is not None:
                payload = raw
                hdrs.setdefault("Content-Type", "application/octet-stream")
            elif body is not None:
                payload = json.dumps(body).encode("utf-8")
                hdrs.setdefault("Content-Type", "application/json")
            else:
                payload = None
            conn.request(method, path, body=payload, headers=hdrs)
            res = conn.getresponse()
            data = res.read()
            return res.status, dict(res.getheaders()), data
        finally:
            conn.close()

    def get_json(self, path):
        status, _headers, data = self.request("GET", path)
        return status, json.loads(data.decode("utf-8"))

    def post_json(self, path, body=None, raw=None):
        if raw is not None:
            status, _headers, data = self.request("POST", path, raw=raw)
        else:
            status, _headers, data = self.request("POST", path, body=body if body is not None else {})
        return status, json.loads(data.decode("utf-8"))

    def wait_for(self, predicate, timeout=8.0):
        deadline = time.time() + timeout
        while time.time() < deadline:
            value = predicate()
            if value:
                return value
            time.sleep(0.1)
        return None

    # -- tests -----------------------------------------------------------
    def test_index_page(self):
        status, headers, data = self.request("GET", "/")
        self.assertEqual(status, 200)
        self.assertIn("text/html", headers.get("Content-Type", ""))
        self.assertIn(b"OpenDroid", data)

    def test_local_request_guard(self):
        # A request whose Host is not this Mac's loopback address is refused.
        status, _headers, data = self.request("GET", "/api/state", headers={"Host": "attacker.example"})
        self.assertEqual(status, 403)
        self.assertFalse(json.loads(data.decode("utf-8"))["ok"])
        # A page on another web site cannot drive the API.
        status, _headers, _data = self.request(
            "POST", "/api/select", body={"key": "adb:FAKE123"}, headers={"Origin": "http://attacker.example"}
        )
        self.assertEqual(status, 403)
        self.assertIsNone(self.get_json("/api/state")[1]["current"])
        # The panel's own origin is allowed.
        status, _headers, _data = self.request(
            "POST",
            "/api/select",
            body={"key": "adb:FAKE123"},
            headers={"Origin": "http://127.0.0.1:%d" % self.port},
        )
        self.assertEqual(status, 200)
        status, st = self.get_json("/api/state")
        self.assertEqual(status, 200)
        self.assertEqual(st["current"]["key"], "adb:FAKE123")
        # localhost is this Mac too.
        status, _headers, _data = self.request("GET", "/api/state", headers={"Host": "localhost:%d" % self.port})
        self.assertEqual(status, 200)

    def test_state_and_select_device(self):
        status, st = self.get_json("/api/state")
        self.assertEqual(status, 200)
        keys = [d["key"] for d in st["devices"]]
        self.assertIn("adb:FAKE123", keys)
        self.assertIsNone(st["current"])
        dev = next(d for d in st["devices"] if d["key"] == "adb:FAKE123")
        self.assertEqual(dev["title"], "Pixel 7")
        self.assertEqual(dev["connection"], "USB")

        status, r = self.post_json("/api/select", {"key": "adb:FAKE123"})
        self.assertEqual(status, 200)
        cur = r["state"]["current"]
        self.assertTrue(cur["backend_ready"])
        self.assertEqual(cur["title"], "Pixel 7")
        self.assertEqual(cur["free"], [1024000000, 614400000])
        self.assertEqual(cur["option_selected"], "Internal storage (/sdcard)")
        names = [e["name"] for e in r["listing"]["entries"]]
        self.assertEqual(names, ["DCIM", "Download", "Empty Folder"])
        self.assertEqual(r["listing"]["cwd"], "")
        self.assertTrue(r["listing"]["entries"][0]["is_dir"])
        self.assertTrue(r["listing"]["entries"][1]["is_dir"])

        status, r = self.get_json("/api/list?path=DCIM")
        self.assertEqual(status, 200)
        self.assertEqual([e["name"] for e in r["listing"]["entries"]], ["Camera", "note.txt"])
        self.assertEqual(r["listing"]["path"], "Internal storage / DCIM")

        status, r = self.get_json("/api/list?path=..")
        self.assertEqual(status, 400)
        self.assertIn("error", r)

    def test_file_operations(self):
        self.post_json("/api/select", {"key": "adb:FAKE123"})
        status, _r = self.get_json("/api/list?path=")
        self.assertEqual(status, 200)

        status, r = self.post_json("/api/mkdir", {"name": "New Folder"})
        self.assertEqual(status, 200)
        self.assertIn("New Folder", [e["name"] for e in r["listing"]["entries"]])
        self.assertTrue(os.path.isdir(os.path.join(self.device_root, "sdcard", "New Folder")))

        status, r = self.post_json("/api/mkdir", {"name": "New Folder"})
        self.assertEqual(status, 400)
        self.assertIn("already exists", r["error"].lower())

        status, r = self.post_json("/api/mkdir", {"name": "bad/name"})
        self.assertEqual(status, 400)

        # Renaming onto an existing name is refused and nothing is moved.
        status, r = self.post_json("/api/rename", {"path": "DCIM/note.txt", "new_name": "Camera"})
        self.assertEqual(status, 400)
        self.assertIn("already exists", r["error"].lower())
        self.assertTrue(os.path.isfile(os.path.join(self.device_root, "sdcard", "DCIM", "note.txt")))
        self.assertEqual(os.listdir(os.path.join(self.device_root, "sdcard", "DCIM", "Camera")), [])

        # Uploading with the name of an existing folder is refused, without junk.
        status, r = self.post_json("/api/upload?dir=DCIM&name=Camera", raw=b"data")
        self.assertEqual(status, 400)
        self.assertIn("folder", r["error"].lower())
        self.assertEqual(os.listdir(os.path.join(self.device_root, "sdcard", "DCIM", "Camera")), [])
        self.assertEqual(sorted(os.listdir(os.path.join(self.device_root, "sdcard", "DCIM"))), ["Camera", "note.txt"])

        status, r = self.post_json("/api/rename", {"path": "New Folder", "new_name": "Renamed"})
        self.assertEqual(status, 200)
        names = [e["name"] for e in r["listing"]["entries"]]
        self.assertIn("Renamed", names)
        self.assertNotIn("New Folder", names)

        status, r = self.post_json("/api/delete", {"path": "Renamed"})
        self.assertEqual(status, 200)
        self.assertNotIn("Renamed", [e["name"] for e in r["listing"]["entries"]])

        status, r = self.post_json("/api/delete", {"path": ""})
        self.assertEqual(status, 400)

        # non-empty folder delete works recursively
        status, r = self.post_json("/api/mkdir", {"name": "DelMe"})
        self.post_json("/api/upload?dir=DelMe&name=inside.txt", raw=b"abc")
        status, r = self.post_json("/api/delete", {"path": "DelMe"})
        self.assertEqual(status, 200)
        self.assertNotIn("DelMe", [e["name"] for e in r["listing"]["entries"]])

    def test_upload_and_download(self):
        self.post_json("/api/select", {"key": "adb:FAKE123"})
        status, r = self.get_json("/api/list?path=DCIM")
        self.assertEqual(status, 200)

        status, r = self.post_json("/api/upload?dir=DCIM&name=up.txt", raw=b"uploaded content")
        self.assertEqual(status, 200)
        self.assertIn("up.txt", [e["name"] for e in r["listing"]["entries"]])
        with open(os.path.join(self.device_root, "sdcard", "DCIM", "up.txt"), "rb") as fh:
            self.assertEqual(fh.read(), b"uploaded content")

        status, r = self.post_json("/api/upload?dir=Missing&name=up.txt", raw=b"x")
        self.assertEqual(status, 400)
        self.assertIn("error", r)

        status, headers, data = self.request("GET", "/api/download?path=Download/hello.txt")
        self.assertEqual(status, 200)
        self.assertEqual(data, b"hello world")
        self.assertIn("attachment", headers.get("Content-Disposition", ""))
        self.assertIn("hello.txt", headers.get("Content-Disposition", ""))

        status, r = self.get_json("/api/download?path=DCIM")
        self.assertEqual(status, 400)
        status, r = self.get_json("/api/download?path=nope.txt")
        self.assertEqual(status, 404)

    def test_sd_card_option_browse_and_mount(self):
        self.post_json("/api/select", {"key": "adb:FAKE123"})
        status, st = self.get_json("/api/state")
        cur = st["current"]
        self.assertEqual(
            cur["options"],
            ["Internal storage (/sdcard)", "SD card (/storage/SD1234-ABCD)", "Whole device (/)"],
        )
        self.assertEqual(cur["option_selected"], "Internal storage (/sdcard)")

        status, r = self.post_json("/api/option", {"value": "SD card (/storage/SD1234-ABCD)"})
        self.assertEqual(status, 200)
        cur = r["state"]["current"]
        self.assertEqual(cur["option_selected"], "SD card (/storage/SD1234-ABCD)")
        self.assertEqual(cur["label"], "SD card")
        self.assertEqual([e["name"] for e in r["listing"]["entries"]], ["CardFolder"])
        self.assertEqual(r["listing"]["path"], "SD card")

        status, r = self.get_json("/api/list?path=CardFolder")
        self.assertEqual([e["name"] for e in r["listing"]["entries"]], ["oncard.txt"])
        self.assertEqual(r["listing"]["path"], "SD card / CardFolder")

        # Upload to the SD card works.
        status, r = self.post_json("/api/upload?dir=CardFolder&name=up.txt", raw=b"on card upload")
        self.assertEqual(status, 200)
        with open(os.path.join(self.device_root, "storage", "SD1234-ABCD", "CardFolder", "up.txt"), "rb") as fh:
            self.assertEqual(fh.read(), b"on card upload")

        # Mount uses the selected SD card, under its own volume name.
        status, r = self.post_json("/api/mount", {"read_only": True})
        self.assertEqual(status, 200)
        mounted = r["state"]["current"]["mounted"]
        self.assertEqual(mounted["volume_name"], "Pixel 7 SD")
        self.assertEqual(mounted["mountpoint"], os.path.join(self.mount_base, "Pixel-7-SD"))
        with open(os.path.join(mounted["mountpoint"], "CardFolder", "oncard.txt")) as fh:
            self.assertEqual(fh.read(), "on the card")
        status, r = self.post_json("/api/unmount")
        self.assertEqual(status, 200)
        self.assertFalse(is_mounted_at(mounted["mountpoint"]))

        # Unknown options are refused; switching back to internal storage works.
        status, r = self.post_json("/api/option", {"value": "SD card (/storage/NOPE)"})
        self.assertEqual(status, 400)
        status, r = self.post_json("/api/option", {"value": "Internal storage (/sdcard)"})
        self.assertEqual(status, 200)
        self.assertEqual([e["name"] for e in r["listing"]["entries"]], ["DCIM", "Download", "Empty Folder"])

    def test_switch_root_to_whole_device_and_back(self):
        self.post_json("/api/select", {"key": "adb:FAKE123"})
        status, r = self.post_json("/api/option", {"value": "Whole device (/)"})
        self.assertEqual(status, 200)
        names = [e["name"] for e in r["listing"]["entries"]]
        self.assertIn("sdcard", names)
        self.assertEqual(r["state"]["current"]["option_selected"], "Whole device (/)")
        status, r = self.get_json("/api/list?path=sdcard/DCIM")
        self.assertEqual([e["name"] for e in r["listing"]["entries"]], ["Camera", "note.txt"])
        status, r = self.post_json("/api/option", {"value": "Internal storage (/sdcard)"})
        self.assertEqual(status, 200)
        self.assertIn("DCIM", [e["name"] for e in r["listing"]["entries"]])

    def test_wifi_endpoints(self):
        status, r = self.post_json("/api/wifi/pair", {"address": "192.168.1.50:37123", "code": "123456"})
        self.assertEqual(status, 200)
        self.assertTrue(r["ok"])
        self.assertIn("Successfully paired", r["message"])

        status, r = self.post_json("/api/wifi/pair", {"address": "192.168.1.50:37123", "code": "000000"})
        self.assertEqual(status, 200)
        self.assertFalse(r["ok"])

        status, r = self.post_json("/api/wifi/connect", {"address": "192.168.1.50:37099"})
        self.assertEqual(status, 200)
        self.assertTrue(r["ok"])
        self.assertIn("connected", r["message"].lower())

        status, r = self.post_json("/api/wifi/switch", {"serial": "FAKE123"})
        self.assertEqual(status, 200)
        self.assertTrue(r["ok"])
        self.assertEqual(r["target"], "192.168.1.50:5555")

        status, r = self.post_json("/api/wifi/connect", {"address": "nonsense"})
        self.assertEqual(status, 400)

    def test_mount_remount_unmount_and_logs(self):
        self.post_json("/api/select", {"key": "adb:FAKE123"})
        status, r = self.post_json("/api/mount", {"read_only": True})
        self.assertEqual(status, 200)
        mounted = r["state"]["current"]["mounted"]
        self.assertIsNotNone(mounted)
        self.assertTrue(mounted["read_only"])
        self.assertEqual(mounted["volume_name"], "Pixel 7")
        self.assertEqual(mounted["mountpoint"], os.path.join(self.mount_base, "Pixel-7"))
        point = mounted["mountpoint"]
        self.assertTrue(is_mounted_at(point))
        self.assertEqual(open(os.path.join(point, "Download", "hello.txt")).read(), "hello world")
        # read-only volume must reject writes
        with self.assertRaises(OSError):
            open(os.path.join(point, "Download", "nope.txt"), "w").close()

        # mounting again without remount is refused
        status, r = self.post_json("/api/mount", {"read_only": False})
        self.assertEqual(status, 409)

        # remount read & write
        status, r = self.post_json("/api/mount", {"read_only": False, "remount": True})
        self.assertEqual(status, 200)
        self.assertFalse(r["state"]["current"]["mounted"]["read_only"])
        with open(os.path.join(point, "Download", "from_finder.txt"), "w") as fh:
            fh.write("written through the mounted volume")
        self.assertEqual(
            open(os.path.join(self.device_root, "sdcard", "Download", "from_finder.txt")).read(),
            "written through the mounted volume",
        )
        # a file dropped in by the phone shows up through the mount
        with open(os.path.join(self.device_root, "sdcard", "Download", "from_phone.txt"), "w") as fh:
            fh.write("hello from the phone")
        with open(os.path.join(point, "Download", "from_phone.txt")) as fh:
            self.assertEqual(fh.read(), "hello from the phone")

        status, r = self.post_json("/api/unmount")
        self.assertEqual(status, 200)
        self.assertIsNone(r["state"]["current"]["mounted"])
        self.assertFalse(is_mounted_at(point))

        # logs collected while polling
        status, r = self.get_json("/api/log?since=0")
        self.assertEqual(status, 200)
        sources = {line["source"] for line in r["lines"]}
        self.assertIn("mount", sources)
        self.assertIn("device", sources)
        seq = r["seq"]
        status, r = self.get_json("/api/log?since=%d" % seq)
        self.assertEqual(r["lines"], [])


if __name__ == "__main__":
    unittest.main()
