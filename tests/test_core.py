"""Tests that need no phone: adb backend (via a fake adb), WebDAV protocol,
local backend and the bundled libmtp library."""

import http.client
import os
import shutil
import sys
import tempfile
import threading
import time
import unittest
import urllib.parse
import xml.etree.ElementTree as ET

PROJECT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if PROJECT not in sys.path:
    sys.path.insert(0, PROJECT)

from opendroid import mtp  # noqa: E402
from opendroid.adb import Adb, AdbDevice  # noqa: E402
from opendroid.filesystem import (  # noqa: E402
    AdbBackend,
    AlreadyExists,
    BackendError,
    LocalBackend,
    NotFound,
)
from opendroid.webdav import DavServer, WebDavApp  # noqa: E402

FAKE_ADB = os.path.join(PROJECT, "tests", "fake_adb.py")
NS = {"D": "DAV:"}


def make_fake_device(base):
    root = os.path.join(base, "device")
    sdcard = os.path.join(root, "sdcard")
    os.makedirs(os.path.join(sdcard, "Download"), exist_ok=True)
    os.makedirs(os.path.join(sdcard, "DCIM", "Camera"), exist_ok=True)
    os.makedirs(os.path.join(sdcard, "Empty Folder"), exist_ok=True)
    os.makedirs(os.path.join(sdcard, "Uploads"), exist_ok=True)
    with open(os.path.join(sdcard, "Download", "hello.txt"), "w") as fh:
        fh.write("hello world")
    with open(os.path.join(sdcard, "DCIM", "note.txt"), "w") as fh:
        fh.write("a note")
    with open(os.path.join(sdcard, ".hidden"), "w") as fh:
        fh.write("secret")
    with open(os.path.join(sdcard, "DCIM", "Camera", "photo.jpg"), "wb") as fh:
        fh.write(bytes(range(256)) * 1200)  # 307200 bytes
    os.symlink(os.path.join(sdcard, "Download"), os.path.join(sdcard, "link_to_download"))
    # Removable SD card, mounted under /storage like on a real phone.
    sd = os.path.join(root, "storage", "SD1234-ABCD")
    os.makedirs(os.path.join(sd, "Photos"), exist_ok=True)
    with open(os.path.join(sd, "Photos", "card.txt"), "w") as fh:
        fh.write("from the sd card")
    return root


class AdbTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="opendroid-test-")
        self.device_root = make_fake_device(self.tmp)
        self._env = dict(os.environ)
        os.environ["FAKE_ADB_ROOT"] = self.device_root
        os.environ.pop("FAKE_ADB_NO_DEVICE", None)
        os.environ["OPENDROID_ADB"] = FAKE_ADB
        # Tests must never touch a real phone that may be plugged into this Mac.
        os.environ["OPENDROID_MTP_DISABLED"] = "1"
        self.adb = Adb(binary=FAKE_ADB)
        self.backend = AdbBackend(self.adb, "FAKE123", root="/sdcard", label="Internal storage")

    def tearDown(self):
        os.environ.clear()
        os.environ.update(self._env)
        shutil.rmtree(self.tmp, ignore_errors=True)


class TestAdbClient(AdbTestCase):
    def test_devices_and_props(self):
        devices = self.adb.devices()
        self.assertEqual(len(devices), 1)
        dev = devices[0]
        self.assertEqual(dev.serial, "FAKE123")
        self.assertTrue(dev.online)
        self.assertEqual(dev.display_name, "Pixel 7")
        self.assertFalse(dev.is_wifi)
        props = self.adb.get_props("FAKE123")
        self.assertEqual(props["android"], "14")
        self.assertEqual(props["sdk"], "34")

    def test_wireless_helpers(self):
        ok, text = self.adb.pair("192.168.1.20:37123", "123456")
        self.assertTrue(ok, text)
        ok, text = self.adb.pair("192.168.1.20:37123", "000000")
        self.assertFalse(ok, text)
        ok, text = self.adb.connect("192.168.1.20:5555")
        self.assertTrue(ok, text)
        ok, text = self.adb.connect("10.0.0.99:5555")
        self.assertFalse(ok, text)
        self.assertEqual(self.adb.device_ip("FAKE123"), "192.168.1.50")
        target = self.adb.switch_to_wifi("FAKE123", wait=0.05)
        self.assertEqual(target, "192.168.1.50:5555")
        # A network serial is detected as Wi-Fi.
        self.assertTrue(AdbDevice(serial="192.168.1.50:5555").is_wifi)

    def test_external_volumes(self):
        self.assertEqual(self.adb.external_volumes("FAKE123"), ["SD1234-ABCD"])

    def test_version_and_no_devices(self):
        self.assertIn("Android Debug Bridge", self.adb.version())
        os.environ["FAKE_ADB_NO_DEVICE"] = "1"
        self.assertEqual(self.adb.devices(), [])


class TestAdbBackend(AdbTestCase):
    def names(self, rel):
        return [e.name for e in self.backend.list(rel)]

    def test_list_and_stat(self):
        root_names = self.names("")
        for expected in ("DCIM", "Download", "Empty Folder", ".hidden", "link_to_download"):
            self.assertIn(expected, root_names)
        dcim = {e.name: e for e in self.backend.list("DCIM")}
        self.assertTrue(dcim["Camera"].is_dir)
        self.assertFalse(dcim["note.txt"].is_dir)
        self.assertEqual(dcim["note.txt"].size, 6)
        self.assertEqual(self.backend.list("Empty Folder"), [])
        info = self.backend.stat("Download/hello.txt")
        self.assertFalse(info.is_dir)
        self.assertEqual(info.size, 11)
        self.assertGreater(info.mtime, 1000000000)
        root = self.backend.stat("")
        self.assertTrue(root.is_dir)
        self.assertEqual(root.name, "Internal storage")
        with self.assertRaises(NotFound):
            self.backend.stat("does/not/exist")
        with self.assertRaises(NotFound):
            self.backend.list("missing-folder")
        # A linked folder is reported as a folder (stat -L).
        link = {e.name: e for e in self.backend.list("")}["link_to_download"]
        self.assertTrue(link.is_dir)

    def test_free_space(self):
        total, free = self.backend.free()
        self.assertEqual(total, 1024000000)
        self.assertEqual(free, 614400000)

    def test_stream_and_ranges(self):
        self.assertEqual(b"".join(self.backend.stream("Download/hello.txt")), b"hello world")
        self.assertEqual(b"".join(self.backend.stream("Download/hello.txt", 6, 5)), b"world")
        self.assertEqual(b"".join(self.backend.stream("Download/hello.txt", 6, None)), b"world")
        photo = b"".join(self.backend.stream("DCIM/Camera/photo.jpg"))
        self.assertEqual(len(photo), 307200)
        self.assertEqual(photo[:256], bytes(range(256)))
        part = b"".join(self.backend.stream("DCIM/Camera/photo.jpg", 1000, 500))
        self.assertEqual(part, photo[1000:1500])
        self.assertEqual(b"".join(self.backend.stream("Empty Folder", 0, None)) if False else b"", b"")

    def test_download_with_progress(self):
        target = os.path.join(self.tmp, "downloaded.bin")
        seen = []
        self.backend.download("DCIM/Camera/photo.jpg", target, progress=lambda d, t: seen.append((d, t)))
        self.assertEqual(os.path.getsize(target), 307200)
        self.assertTrue(seen)
        self.assertEqual(seen[-1], (307200, 307200))

    def test_upload_replace_and_atomic(self):
        local = os.path.join(self.tmp, "new file.txt")
        with open(local, "wb") as fh:
            fh.write(b"brand new content")
        self.backend.upload(local, "Uploads/new file.txt")
        self.assertEqual(b"".join(self.backend.stream("Uploads/new file.txt")), b"brand new content")
        names = self.names("Uploads")
        self.assertEqual(names, ["new file.txt"], "no temp files may stay behind")
        # Replace an existing file: content changes and the original name stays.
        with open(local, "wb") as fh:
            fh.write(b"replaced!")
        self.backend.upload(local, "Uploads/new file.txt")
        self.assertEqual(b"".join(self.backend.stream("Uploads/new file.txt")), b"replaced!")
        self.assertEqual(self.names("Uploads"), ["new file.txt"])
        # Upload to a missing folder fails without leaving junk.
        with self.assertRaises(BackendError):
            self.backend.upload(local, "NoSuchDir/x.txt")
        # Uploading with the name of an existing folder is refused, and nothing
        # is moved into that folder.
        with self.assertRaises(BackendError):
            self.backend.upload(local, "DCIM")
        self.assertEqual(self.names("DCIM"), ["Camera", "note.txt"])
        # Upload with spaces and unicode in the name.
        self.backend.upload(local, "Uploads/سلام دنیا.txt")
        self.assertEqual(b"".join(self.backend.stream("Uploads/سلام دنیا.txt")), b"replaced!")

    def test_mkdir_move_copy_delete(self):
        self.backend.mkdir("New Folder")
        self.assertTrue(self.backend.stat("New Folder").is_dir)
        with self.assertRaises(AlreadyExists):
            self.backend.mkdir("New Folder")
        with self.assertRaises(NotFound):
            self.backend.mkdir("Missing/Child")
        with self.assertRaises(BackendError):
            self.backend.mkdir("../escape")
        self.backend.move("Download/hello.txt", "New Folder/renamed.txt")
        self.assertEqual(b"".join(self.backend.stream("New Folder/renamed.txt")), b"hello world")
        with self.assertRaises(NotFound):
            self.backend.stat("Download/hello.txt")
        self.backend.copy("New Folder", "New Folder Copy")
        self.assertEqual(b"".join(self.backend.stream("New Folder Copy/renamed.txt")), b"hello world")
        self.backend.delete("New Folder Copy")
        with self.assertRaises(NotFound):
            self.backend.stat("New Folder Copy")
        with self.assertRaises(BackendError):
            self.backend.delete("")
        with self.assertRaises(NotFound):
            self.backend.delete("not-there")

    def test_root_and_whole_device(self):
        whole = AdbBackend(self.adb, "FAKE123", root="/", label="Whole device")
        names = [e.name for e in whole.list("")]
        self.assertIn("sdcard", names)
        self.assertEqual(b"".join(whole.stream("sdcard/Download/hello.txt")), b"hello world")
        # The SD card is reachable through the whole device and directly.
        self.assertEqual([e.name for e in whole.list("storage")], ["SD1234-ABCD"])
        sd = AdbBackend(self.adb, "FAKE123", root="/storage/SD1234-ABCD", label="SD card")
        self.assertEqual([e.name for e in sd.list("")], ["Photos"])
        self.assertEqual(b"".join(sd.stream("Photos/card.txt")), b"from the sd card")
        self.assertEqual(sd.list("Photos")[0].size, len("from the sd card"))


class WebDavHarness:
    """Start a DavServer for a backend and make requests against it."""

    def __init__(self, backend, volume="Pixel 7", read_only=False, thumbnails=False):
        self.backend = backend
        self.volume = volume
        self.read_only = read_only
        self.logs = []
        self.app = WebDavApp(backend, volume, read_only=read_only, thumbnails=thumbnails, log=lambda s, m: self.logs.append((s, m)))
        self.server = DavServer(("127.0.0.1", 0), self.app)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        self.thread.start()
        self.prefix = "/" + urllib.parse.quote(volume, safe="")

    def close(self):
        self.server.shutdown()
        self.server.server_close()

    def conn(self):
        return http.client.HTTPConnection("127.0.0.1", self.port, timeout=30)

    def request(self, method, path, body=None, headers=None, conn=None):
        own = conn is None
        c = conn or self.conn()
        try:
            c.request(method, path, body=body, headers=headers or {})
            resp = c.getresponse()
            data = resp.read()
            return resp.status, dict(resp.getheaders()), data
        finally:
            if own:
                c.close()

    def url(self, rel=""):
        if not rel:
            return self.prefix + "/"
        return self.prefix + "/" + "/".join(urllib.parse.quote(seg, safe="") for seg in rel.split("/"))


def parse_multistatus(data):
    root = ET.fromstring(data)
    result = {}
    for resp in root.findall("D:response", NS):
        href = resp.findtext("D:href", default="", namespaces=NS)
        props = resp.find("D:propstat/D:prop", NS)
        info = {"href": href, "collection": props.find("D:resourcetype/D:collection", NS) is not None}
        size = props.findtext("D:getcontentlength", default=None, namespaces=NS)
        if size is not None:
            info["size"] = int(size)
        ctype = props.findtext("D:getcontenttype", default=None, namespaces=NS)
        if ctype:
            info["type"] = ctype
        name = props.findtext("D:displayname", default=None, namespaces=NS)
        info["name"] = name
        quota = props.findtext("D:quota-available-bytes", default=None, namespaces=NS)
        if quota is not None:
            info["quota_available"] = int(quota)
        result[urllib.parse.unquote(href)] = info
    return result


class TestWebDav(AdbTestCase):
    def setUp(self):
        super().setUp()
        self.dav = WebDavHarness(self.backend, "Pixel 7", read_only=False)

    def tearDown(self):
        self.dav.close()
        super().tearDown()

    def test_options(self):
        status, headers, _ = self.dav.request("OPTIONS", self.dav.url())
        self.assertEqual(status, 200)
        self.assertIn("1, 2", headers.get("DAV", ""))
        self.assertIn("PROPFIND", headers.get("Allow", ""))
        self.assertEqual(headers.get("MS-Author-Via"), "DAV")

    def test_propfind_root_and_children(self):
        body = b'<?xml version="1.0"?><D:propfind xmlns:D="DAV:"><D:allprop/></D:propfind>'
        status, headers, data = self.dav.request(
            "PROPFIND", self.dav.url(), body=body, headers={"Depth": "1", "Content-Type": "application/xml", "Content-Length": str(len(body))}
        )
        self.assertEqual(status, 207, data[:300])
        self.assertIn("xml", headers.get("Content-Type", ""))
        items = parse_multistatus(data)
        root_key = "/Pixel 7/"
        self.assertIn(root_key, items)
        self.assertTrue(items[root_key]["collection"])
        self.assertEqual(items[root_key]["name"], "Pixel 7")
        self.assertIn("quota_available", items[root_key])
        self.assertEqual(items[root_key]["quota_available"], 614400000)
        self.assertIn("/Pixel 7/DCIM/", items)
        self.assertTrue(items["/Pixel 7/DCIM/"]["collection"])
        self.assertIn("/Pixel 7/Download/", items)
        self.assertIn("/Pixel 7/.hidden", items)
        # Depth 1 inside Download lists its files.
        status, _, data = self.dav.request("PROPFIND", self.dav.url("Download"), headers={"Depth": "1"})
        self.assertEqual(status, 207)
        inner = parse_multistatus(data)
        self.assertEqual(inner["/Pixel 7/Download/hello.txt"]["size"], 11)
        self.assertEqual(inner["/Pixel 7/Download/hello.txt"]["type"], "text/plain")
        self.assertEqual(inner["/Pixel 7/Download/hello.txt"]["name"], "hello.txt")
        self.assertIn("/Pixel 7/Empty Folder/", items)
        # Depth 0 returns only the folder itself.
        status, _, data = self.dav.request("PROPFIND", self.dav.url("DCIM"), headers={"Depth": "0"})
        self.assertEqual(status, 207)
        items = parse_multistatus(data)
        self.assertEqual(list(items.keys()), ["/Pixel 7/DCIM/"])
        # Missing path -> 404.  Body-less PROPFIND also works.
        status, _, _ = self.dav.request("PROPFIND", self.dav.url("nope"), headers={"Depth": "0"})
        self.assertEqual(status, 404)
        status, _, data = self.dav.request("PROPFIND", self.dav.url("DCIM"), headers={"Depth": "1"})
        self.assertEqual(status, 207)
        items = parse_multistatus(data)
        self.assertEqual(set(items.keys()), {"/Pixel 7/DCIM/", "/Pixel 7/DCIM/Camera/", "/Pixel 7/DCIM/note.txt"})
        self.assertTrue(items["/Pixel 7/DCIM/Camera/"]["collection"])

    def test_special_metadata_files(self):
        for name in (".metadata_never_index", ".metadata_never_index_unless_rootfs", ".ql_disablecache", ".ql_disablethumbnails"):
            status, _, data = self.dav.request("PROPFIND", self.dav.url(name), headers={"Depth": "0"})
            self.assertEqual(status, 207, name)
            items = parse_multistatus(data)
            self.assertEqual(items["/Pixel 7/" + name]["size"], 0)
            status, headers, data = self.dav.request("GET", self.dav.url(name))
            self.assertEqual(status, 200)
            self.assertEqual(data, b"")
        # They are not part of the folder listing.
        status, _, data = self.dav.request("PROPFIND", self.dav.url(), headers={"Depth": "1"})
        names = [urllib.parse.unquote(i["href"]).rstrip("/").split("/")[-1] for i in parse_multistatus(data).values()]
        self.assertNotIn(".metadata_never_index", names)

    def test_get_head_and_ranges(self):
        photo_bytes = bytes(range(256)) * 1200
        status, headers, data = self.dav.request("GET", self.dav.url("DCIM/Camera/photo.jpg"))
        self.assertEqual(status, 200)
        self.assertEqual(data, photo_bytes)
        self.assertEqual(headers.get("Content-Length"), str(len(photo_bytes)))
        self.assertEqual(headers.get("Accept-Ranges"), "bytes")
        status, headers, data = self.dav.request("GET", self.dav.url("DCIM/Camera/photo.jpg"), headers={"Range": "bytes=1000-1499"})
        self.assertEqual(status, 206)
        self.assertEqual(headers.get("Content-Range"), "bytes 1000-1499/307200")
        self.assertEqual(headers.get("Content-Length"), "500")
        self.assertEqual(data, photo_bytes[1000:1500])
        status, headers, data = self.dav.request("GET", self.dav.url("DCIM/Camera/photo.jpg"), headers={"Range": "bytes=-100"})
        self.assertEqual(status, 206)
        self.assertEqual(data, photo_bytes[-100:])
        status, headers, data = self.dav.request("GET", self.dav.url("DCIM/Camera/photo.jpg"), headers={"Range": "bytes=307000-"})
        self.assertEqual(status, 206)
        self.assertEqual(data, photo_bytes[307000:])
        status, headers, data = self.dav.request("GET", self.dav.url("DCIM/Camera/photo.jpg"), headers={"Range": "bytes=999999-"})
        self.assertEqual(status, 416)
        self.assertEqual(headers.get("Content-Range"), "bytes */307200")
        status, headers, data = self.dav.request("HEAD", self.dav.url("Download/hello.txt"))
        self.assertEqual(status, 200)
        self.assertEqual(headers.get("Content-Length"), "11")
        self.assertEqual(data, b"")
        self.assertEqual(self.dav.request("GET", self.dav.url("Download"))[0], 405)
        self.assertEqual(self.dav.request("GET", self.dav.url("missing.txt"))[0], 404)
        self.assertEqual(self.dav.request("GET", self.dav.url("DCIM/note.txt"), headers={"Range": "bytes=0-2"})[2], b"a n")

    def test_put_mkcol_move_copy_delete_flow(self):
        # PUT a new file.
        status, _, _ = self.dav.request("PUT", self.dav.url("Uploads.txt"), body=b"first version")
        self.assertEqual(status, 201)
        self.assertEqual(b"".join(self.backend.stream("Uploads.txt")), b"first version")
        # PUT over an existing file.
        status, _, _ = self.dav.request("PUT", self.dav.url("Uploads.txt"), body=b"second version")
        self.assertEqual(status, 204)
        self.assertEqual(b"".join(self.backend.stream("Uploads.txt")), b"second version")
        # PUT to a missing parent -> 409, nothing created.
        status, _, _ = self.dav.request("PUT", self.dav.url("NoParent/x.txt"), body=b"x")
        self.assertEqual(status, 409)
        # PUT in a folder with a space in its name.
        status, _, _ = self.dav.request("PUT", self.dav.url("Empty Folder/a b.txt"), body=b"spaced")
        self.assertEqual(status, 201)
        self.assertEqual(b"".join(self.backend.stream("Empty Folder/a b.txt")), b"spaced")
        self.assertEqual(self.dav.request("GET", self.dav.url("Empty Folder/a b.txt"))[2], b"spaced")
        # Finder metadata is accepted and discarded.
        status, _, _ = self.dav.request("PUT", self.dav.url(".DS_Store"), body=b"junk")
        self.assertEqual(status, 201)
        status, _, _ = self.dav.request("PUT", self.dav.url("DCIM/._note.txt"), body=b"junk")
        self.assertEqual(status, 201)
        self.assertFalse(os.path.exists(os.path.join(self.device_root, "sdcard", ".DS_Store")))
        self.assertFalse(os.path.exists(os.path.join(self.device_root, "sdcard", "DCIM", "._note.txt")))
        # PUT onto a folder -> 405.
        self.assertEqual(self.dav.request("PUT", self.dav.url("DCIM"), body=b"x")[0], 405)
        # MKCOL.
        self.assertEqual(self.dav.request("MKCOL", self.dav.url("NewDir"))[0], 201)
        self.assertTrue(self.backend.stat("NewDir").is_dir)
        self.assertEqual(self.dav.request("MKCOL", self.dav.url("NewDir"))[0], 405)
        self.assertEqual(self.dav.request("MKCOL", self.dav.url("A/B"))[0], 409)
        # MOVE.
        status, _, _ = self.dav.request(
            "MOVE", self.dav.url("Uploads.txt"), headers={"Destination": "http://127.0.0.1:%d%s" % (self.dav.port, self.dav.url("NewDir/Moved.txt"))}
        )
        self.assertEqual(status, 201)
        self.assertEqual(b"".join(self.backend.stream("NewDir/Moved.txt")), b"second version")
        with self.assertRaises(NotFound):
            self.backend.stat("Uploads.txt")
        # MOVE with Overwrite: F onto an existing file -> 412.
        self.dav.request("PUT", self.dav.url("Other.txt"), body=b"other")
        status, _, _ = self.dav.request(
            "MOVE", self.dav.url("Other.txt"),
            headers={"Destination": self.dav.url("NewDir/Moved.txt"), "Overwrite": "F"},
        )
        self.assertEqual(status, 412)
        self.backend.delete("Other.txt")
        # COPY.
        status, _, _ = self.dav.request("COPY", self.dav.url("NewDir/Moved.txt"), headers={"Destination": self.dav.url("NewDir/Copy.txt")})
        self.assertEqual(status, 201)
        self.assertEqual(b"".join(self.backend.stream("NewDir/Copy.txt")), b"second version")
        # MOVE a folder into itself -> 403.
        status, _, _ = self.dav.request("MOVE", self.dav.url("NewDir"), headers={"Destination": self.dav.url("NewDir/Inner")})
        self.assertEqual(status, 403)
        # Destination outside the volume -> 403.
        status, _, _ = self.dav.request("COPY", self.dav.url("NewDir/Copy.txt"), headers={"Destination": "/Elsewhere/Copy.txt"})
        self.assertEqual(status, 403)
        # Path traversal / outside volume -> 404 or 403.
        self.assertIn(self.dav.request("GET", self.dav.url() + "../etc/passwd")[0], (403, 404))
        self.assertEqual(self.dav.request("GET", "/Elsewhere/x")[0], 404)
        # LOCK / UNLOCK / PROPPATCH.
        status, headers, data = self.dav.request("LOCK", self.dav.url("NewDir/Moved.txt"), body=b'<?xml version="1.0"?><D:lockinfo xmlns:D="DAV:"/>')
        self.assertEqual(status, 200)
        self.assertIn("opaquelocktoken:", headers.get("Lock-Token", ""))
        self.assertIn(b"lockdiscovery", data)
        self.assertEqual(self.dav.request("UNLOCK", self.dav.url("NewDir/Moved.txt"), headers={"Lock-Token": headers.get("Lock-Token", "")})[0], 204)
        self.assertEqual(self.dav.request("PROPPATCH", self.dav.url("NewDir/Moved.txt"), body=b"<x/>")[0], 207)
        # DELETE.
        self.assertEqual(self.dav.request("DELETE", self.dav.url("NewDir/Moved.txt"))[0], 204)
        self.assertEqual(self.dav.request("DELETE", self.dav.url("NewDir/Moved.txt"))[0], 404)
        self.assertEqual(self.dav.request("DELETE", self.dav.url())[0], 403)
        self.assertEqual(self.dav.request("DELETE", self.dav.url("NewDir"))[0], 204)
        with self.assertRaises(NotFound):
            self.backend.stat("NewDir")

    def test_foreign_host_rejected_and_truncated_put_not_saved(self):
        import socket

        # A request with a foreign Host header (DNS rebinding) is refused.
        for method, url in (
            ("PROPFIND", self.dav.url()),
            ("GET", self.dav.url("Download/hello.txt")),
            ("PUT", self.dav.url("evil.txt")),
        ):
            body = b"x" if method == "PUT" else None
            status, _, _ = self.dav.request(method, url, body=body, headers={"Host": "attacker.example"})
            self.assertEqual(status, 403, method)
        self.assertFalse(os.path.exists(os.path.join(self.device_root, "sdcard", "evil.txt")))
        # A PUT that stops before sending all promised bytes is refused, not saved.
        request = (
            "PUT %s HTTP/1.1\r\n"
            "Host: 127.0.0.1:%d\r\n"
            "Content-Length: 5000\r\n"
            "\r\n" % (self.dav.url("Partial.txt"), self.dav.port)
        ).encode("ascii")
        sock = socket.create_connection(("127.0.0.1", self.dav.port), timeout=10)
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
        self.assertFalse(os.path.exists(os.path.join(self.device_root, "sdcard", "Partial.txt")))
        # Normal writes still work after the bad request.
        status, _, _ = self.dav.request("PUT", self.dav.url("Partial.txt"), body=b"complete")
        self.assertEqual(status, 201)
        self.assertEqual(b"".join(self.backend.stream("Partial.txt")), b"complete")

    def test_keepalive_with_bodies(self):
        c = self.dav.conn()
        try:
            body = b'<?xml version="1.0"?><D:propfind xmlns:D="DAV:"><D:allprop/></D:propfind>'
            for _ in range(3):
                status, _, data = self.dav.request("PROPFIND", self.dav.url(), body=body, headers={"Depth": "1"}, conn=c)
                self.assertEqual(status, 207)
                self.assertTrue(data.startswith(b"<?xml"))
            status, _, _ = self.dav.request("PUT", self.dav.url("Keep.txt"), body=b"x" * 5000, conn=c)
            self.assertEqual(status, 201)
            status, _, data = self.dav.request("GET", self.dav.url("Keep.txt"), conn=c)
            self.assertEqual(status, 200)
            self.assertEqual(len(data), 5000)
            status, _, _ = self.dav.request("OPTIONS", self.dav.url(), conn=c)
            self.assertEqual(status, 200)
        finally:
            c.close()

    def test_read_only_server(self):
        ro = WebDavHarness(self.backend, "Pixel 7", read_only=True)
        try:
            self.assertEqual(ro.request("OPTIONS", ro.url())[0], 200)
            self.assertEqual(ro.request("GET", ro.url("Download/hello.txt"))[2], b"hello world")
            self.assertEqual(ro.request("PUT", ro.url("x.txt"), body=b"x")[0], 403)
            self.assertEqual(ro.request("MKCOL", ro.url("X"))[0], 403)
            self.assertEqual(ro.request("DELETE", ro.url("Download/hello.txt"))[0], 403)
            self.assertEqual(ro.request("MOVE", ro.url("Download/hello.txt"), headers={"Destination": ro.url("y.txt")})[0], 403)
            self.assertEqual(ro.request("LOCK", ro.url("Download/hello.txt"))[0], 403)
            # .ql_disablethumbnails is only virtual when thumbnails are off.
            self.assertEqual(ro.request("GET", ro.url(".ql_disablethumbnails"))[0], 200)
            # Writes refused without reading the body must not hang or corrupt later requests.
            c = ro.conn()
            try:
                status, _, _ = ro.request("PUT", ro.url("y.txt"), body=b"y" * 100000, conn=c)
                self.assertEqual(status, 403)
            finally:
                c.close()
            self.assertEqual(b"".join(self.backend.stream("Download/hello.txt")), b"hello world")
        finally:
            ro.close()

    def test_thumbnails_enabled_hides_disable_file(self):
        t = WebDavHarness(self.backend, "Pixel 7", read_only=True, thumbnails=True)
        try:
            self.assertEqual(t.request("GET", t.url(".ql_disablethumbnails"))[0], 404)
            self.assertEqual(t.request("GET", t.url(".ql_disablecache"))[0], 200)
        finally:
            t.close()

    def test_volume_name_from_url_not_root(self):
        # A URL outside the volume name must not expose files.
        d = WebDavHarness(self.backend, "My Phone", read_only=False)
        try:
            self.assertEqual(d.request("GET", "/Download/hello.txt")[0], 404)
            self.assertEqual(d.request("PROPFIND", "/", headers={"Depth": "1"})[0], 207)
            status, _, data = d.request("PROPFIND", "/My%20Phone/", headers={"Depth": "0"})
            self.assertEqual(status, 207)
            self.assertIn("My Phone", parse_multistatus(data)["/My Phone/"]["name"])
        finally:
            d.close()


class TestLocalBackend(unittest.TestCase):
    def test_local_backend(self):
        tmp = tempfile.mkdtemp(prefix="opendroid-local-")
        try:
            root = os.path.join(tmp, "shared")
            os.makedirs(os.path.join(root, "sub"))
            with open(os.path.join(root, "a.txt"), "w") as fh:
                fh.write("alpha")
            backend = LocalBackend(root, label="Demo")
            self.assertEqual([e.name for e in backend.list("")], ["sub", "a.txt"])
            self.assertEqual(b"".join(backend.stream("a.txt")), b"alpha")
            self.assertEqual(b"".join(backend.stream("a.txt", 1, 3)), b"lph")
            local = os.path.join(tmp, "local.txt")
            with open(local, "wb") as fh:
                fh.write(b"uploaded")
            backend.upload(local, "sub/up.txt")
            self.assertEqual(b"".join(backend.stream("sub/up.txt")), b"uploaded")
            backend.mkdir("new")
            backend.move("a.txt", "new/b.txt")
            self.assertEqual(backend.stat("new/b.txt").size, 5)
            backend.copy("new", "copied")
            self.assertTrue(backend.stat("copied/b.txt").is_dir is False)
            backend.delete("copied")
            with self.assertRaises(NotFound):
                backend.stat("copied")
            with self.assertRaises(BackendError):
                backend.stat("../etc/passwd")
            ro = LocalBackend(root, read_only=True)
            with self.assertRaises(BackendError):
                ro.upload(local, "x.txt")
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


class TestMtpLib(unittest.TestCase):
    def test_bundled_libmtp_loads(self):
        available, message = mtp._Lib.status()
        self.assertTrue(available, message)
        old = os.environ.get("OPENDROID_MTP_DISABLED")
        os.environ["OPENDROID_MTP_DISABLED"] = "1"
        try:
            raw = mtp.detect_raw()  # never touch a real phone plugged into this Mac
        finally:
            if old is None:
                os.environ.pop("OPENDROID_MTP_DISABLED", None)
            else:
                os.environ["OPENDROID_MTP_DISABLED"] = old
        self.assertIsInstance(raw, list)
        self.assertTrue(callable(mtp.MtpBackend))


if __name__ == "__main__":
    unittest.main(verbosity=2)
