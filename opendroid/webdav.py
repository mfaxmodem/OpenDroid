"""A small WebDAV server that exposes a Backend to macOS's built-in WebDAV client.

macOS can mount a WebDAV address as a normal volume with ``mount_webdav``
(no kernel extension, no macFUSE, no reboot).  This module implements the
subset of WebDAV that Finder / WebDAVFS uses: OPTIONS, PROPFIND, GET/HEAD
(with byte ranges), PUT, MKCOL, DELETE, MOVE, COPY, LOCK, UNLOCK and
PROPPATCH.  Everything is served under ``/<volume name>/`` so that Finder
shows the volume with the right name.
"""

import datetime
import http.server
import mimetypes
import os
import re
import socketserver
import sys
import tempfile
import time
import urllib.parse
import uuid
from email.utils import formatdate
from xml.sax.saxutils import escape as xml_escape

from . import __version__
from . import paths
from .filesystem import (
    AlreadyExists,
    BackendError,
    Entry,
    NoSpace,
    NotADirectory,
    NotFound,
    base_name,
    join_rel,
    norm_rel,
    parent_rel,
)
from .util import local_host_ok

ALLOW = "OPTIONS, GET, HEAD, PROPFIND, PUT, DELETE, MKCOL, COPY, MOVE, LOCK, UNLOCK, PROPPATCH"

# Finder metadata that must never be written to the phone.
IGNORED_UPLOAD_NAMES = {
    ".DS_Store",
    ".TemporaryItems",
    ".apdisk",
    ".Spotlight-V100",
    ".fseventsd",
    ".Trashes",
    ".com.apple.timemachine.donotpresent",
    ".localized",
}

for _ext, _type in (
    (".heic", "image/heic"),
    (".heif", "image/heif"),
    (".webp", "image/webp"),
    (".mkv", "video/x-matroska"),
    (".m4a", "audio/mp4"),
    (".opus", "audio/opus"),
    (".apk", "application/vnd.android.package-archive"),
):
    mimetypes.add_type(_type, _ext, strict=False)


def is_ignored_upload(rel):
    name = base_name(rel)
    return name in IGNORED_UPLOAD_NAMES or name.startswith("._")


class _IncompleteBody(Exception):
    """The client stopped before it sent the whole request body."""


class WebDavApp:
    """State shared by all requests: the backend, volume name and options."""

    def __init__(self, backend, volume_name, read_only=True, thumbnails=False, log=None):
        self.backend = backend
        self.volume = (volume_name or "Android").strip("/").strip() or "Android"
        self.read_only = read_only
        self.thumbnails = thumbnails
        self.log = log or (lambda *a, **k: None)
        self.debug = bool(os.environ.get("OPENDROID_DEBUG"))
        self.prefix = "/" + urllib.parse.quote(self.volume, safe="")
        self.started = time.time()
        self._special = {
            ".metadata_never_index": 0,
            ".metadata_never_index_unless_rootfs": 0,
            ".ql_disablecache": 0,
        }
        if not thumbnails:
            self._special[".ql_disablethumbnails"] = 0

    def special_files(self):
        return self._special

    def special_stat(self, rel):
        if rel and "/" not in rel and rel in self._special:
            return Entry(rel, False, self._special[rel], self.started)
        return None

    def rel_from_url(self, raw):
        """Map a request URL (or a Destination header) to a backend path.

        Returns "" for the volume root, or None when the URL is outside the volume.
        """
        if not raw:
            return None
        if raw.startswith("http://") or raw.startswith("https://"):
            raw = urllib.parse.urlsplit(raw).path
        path = urllib.parse.urlsplit(raw).path
        try:
            decoded = urllib.parse.unquote(path, errors="strict")
        except UnicodeDecodeError:
            return None
        if "\x00" in decoded:
            return None
        if decoded in ("", "/"):
            return ""
        vol = "/" + self.volume
        stripped = decoded.rstrip("/") or "/"
        if stripped == vol:
            return ""
        if not stripped.startswith(vol + "/"):
            return None
        rel = stripped[len(vol) + 1:]
        try:
            return norm_rel(rel)
        except BackendError:
            return None

    def href(self, rel, is_dir):
        if not rel:
            return self.prefix + "/"
        quoted = "/".join(urllib.parse.quote(seg, safe="") for seg in rel.split("/"))
        return self.prefix + "/" + quoted + ("/" if is_dir else "")


class DavHandler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "OpenDroid-WebDAV/%s" % __version__
    sys_version = ""
    timeout = 180

    def parse_request(self):
        if not super().parse_request():
            return False
        port = self.server.server_address[1]
        # This server is only for macOS's own WebDAV client on this Mac.
        if not local_host_ok(self.headers.get("Host"), port):
            self.close_connection = True
            self._error(403, "Forbidden")
            return False
        return True

    # -- plumbing --------------------------------------------------------
    @property
    def app(self):
        return self.server.app

    def log_message(self, fmt, *args):
        # Requests are logged by the methods that matter (writes and errors).
        return

    def log_request(self, code="-", size="-"):
        if self.app.debug:
            self.app.log("dav", "%s %s -> %s" % (self.command, self.path, code))

    def log_error(self, fmt, *args):
        self.app.log("dav", "connection error: " + (fmt % args))

    def _read_exact(self, count):
        buf = bytearray()
        while len(buf) < count:
            chunk = self.rfile.read(count - len(buf))
            if not chunk:
                break
            buf += chunk
        return bytes(buf)

    def _content_length(self):
        try:
            value = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            value = 0
        return max(0, value)

    def _is_chunked(self):
        return "chunked" in (self.headers.get("Transfer-Encoding") or "").lower()

    def _read_body(self):
        """Read and return a (small) request body; always drain it for keep-alive."""
        if self._is_chunked():
            data = bytearray()
            while True:
                line = self.rfile.readline()
                if not line:
                    break
                try:
                    size = int(line.split(b";")[0].strip() or b"0", 16)
                except ValueError:
                    break
                if size == 0:
                    while True:
                        trailer = self.rfile.readline()
                        if not trailer or trailer in (b"\r\n", b"\n"):
                            break
                    break
                data += self._read_exact(size)
                self.rfile.read(2)
            return bytes(data)
        length = self._content_length()
        return self._read_exact(length) if length else b""

    def _discard_body(self):
        self._read_body()

    def _stream_body_to(self, fh):
        """Copy the request body into a file object.

        Raises _IncompleteBody when the client stops before sending all the
        bytes it promised, so a dropped upload is never written to the phone.
        """
        if self._is_chunked():
            written = 0
            while True:
                line = self.rfile.readline()
                if not line:
                    raise _IncompleteBody()
                try:
                    size = int(line.split(b";")[0].strip() or b"0", 16)
                except ValueError:
                    raise _IncompleteBody()
                if size == 0:
                    while True:
                        trailer = self.rfile.readline()
                        if not trailer or trailer in (b"\r\n", b"\n"):
                            break
                    return written
                remaining = size
                while remaining > 0:
                    chunk = self.rfile.read(min(256 * 1024, remaining))
                    if not chunk:
                        raise _IncompleteBody()
                    fh.write(chunk)
                    written += len(chunk)
                    remaining -= len(chunk)
                if len(self.rfile.read(2)) < 2:
                    raise _IncompleteBody()
        remaining = self._content_length()
        written = 0
        while remaining > 0:
            chunk = self.rfile.read(min(256 * 1024, remaining))
            if not chunk:
                raise _IncompleteBody()
            fh.write(chunk)
            written += len(chunk)
            remaining -= len(chunk)
        return written

    def _send(self, status, body=b"", ctype=None, extra=None, close=False):
        if isinstance(body, str):
            body = body.encode("utf-8")
        self.send_response(status)
        if ctype:
            self.send_header("Content-Type", ctype)
        for key, value in (extra or {}).items():
            self.send_header(key, value)
        self.send_header("Content-Length", str(len(body) if status not in (204, 304) else 0))
        if close:
            self.send_header("Connection", "close")
            self.close_connection = True
        self.end_headers()
        if body and self.command != "HEAD":
            try:
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError, OSError):
                self.close_connection = True

    def _error(self, status, message, close=False):
        if status >= 400:
            self.app.log("dav", "%s %s -> %d (%s)" % (self.command, self.path, status, message))
        self._send(status, message + "\n", "text/plain; charset=utf-8", close=close)

    def _stat(self, rel):
        info = self.app.special_stat(rel)
        if info is not None:
            return info
        return self.app.backend.stat(rel)

    # -- XML helpers -----------------------------------------------------
    def _response_xml(self, rel, entry, quota=None):
        href = self.app.href(rel, entry.is_dir)
        name = self.app.volume if not rel else entry.name
        mtime = entry.mtime or self.app.started
        try:
            lastmod = formatdate(mtime, usegmt=True)
            created = datetime.datetime.fromtimestamp(mtime, datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        except (OverflowError, OSError, ValueError):
            lastmod = formatdate(time.time(), usegmt=True)
            created = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        props = ["<D:displayname>%s</D:displayname>" % xml_escape(name)]
        if entry.is_dir:
            props.append("<D:resourcetype><D:collection/></D:resourcetype>")
            if quota:
                total, free = quota
                used = max(0, total - free)
                props.append("<D:quota-available-bytes>%d</D:quota-available-bytes>" % free)
                props.append("<D:quota-used-bytes>%d</D:quota-used-bytes>" % used)
        else:
            ctype = mimetypes.guess_type(entry.name)[0] or "application/octet-stream"
            props.append("<D:resourcetype/>")
            props.append("<D:getcontentlength>%d</D:getcontentlength>" % entry.size)
            props.append("<D:getcontenttype>%s</D:getcontenttype>" % xml_escape(ctype))
        props.append("<D:getlastmodified>%s</D:getlastmodified>" % lastmod)
        props.append("<D:creationdate>%s</D:creationdate>" % created)
        props.append('<D:getetag>"%d-%d"</D:getetag>' % (entry.size, int(mtime)))
        props.append(
            "<D:supportedlock><D:lockentry><D:lockscope><D:exclusive/></D:lockscope>"
            "<D:locktype><D:write/></D:locktype></D:lockentry></D:supportedlock>"
            "<D:lockdiscovery/>"
        )
        return (
            "<D:response><D:href>%s</D:href><D:propstat><D:prop>%s</D:prop>"
            "<D:status>HTTP/1.1 200 OK</D:status></D:propstat></D:response>"
            % (xml_escape(href), "".join(props))
        )

    # -- WebDAV methods --------------------------------------------------
    def do_OPTIONS(self):
        self._discard_body()
        self._send(
            200,
            b"",
            None,
            {
                "DAV": "1, 2",
                "MS-Author-Via": "DAV",
                "Allow": ALLOW,
                "Accept-Ranges": "bytes",
            },
        )

    def do_PROPFIND(self):
        self._discard_body()
        app = self.app
        rel = app.rel_from_url(self.path)
        if rel is None:
            return self._error(404, "Not found")
        try:
            root = self._stat(rel)
        except NotFound:
            return self._error(404, "Not found")
        except Exception as exc:
            return self._error(500, str(exc))
        depth = (self.headers.get("Depth") or "1").strip().lower()
        children = []
        if depth != "0" and root.is_dir and app.special_stat(rel) is None:
            try:
                for child in app.backend.list(rel):
                    child_rel = join_rel(rel, child.name)
                    if not rel and child.name in app.special_files():
                        continue
                    children.append((child_rel, child))
            except (NotFound, NotADirectory):
                children = []
            except Exception as exc:
                app.log("dav", "could not list %s: %s" % (rel or "/", exc))
                return self._error(500, str(exc))
        quota = None
        if root.is_dir:
            try:
                quota = app.backend.free()
            except Exception:
                quota = None
        parts = [self._response_xml(rel, root, quota=quota)]
        for child_rel, child in children:
            parts.append(self._response_xml(child_rel, child))
        body = (
            '<?xml version="1.0" encoding="utf-8"?>'
            '<D:multistatus xmlns:D="DAV:">' + "".join(parts) + "</D:multistatus>"
        ).encode("utf-8")
        self._send(207, body, "application/xml; charset=utf-8", {"DAV": "1, 2"})

    def _do_get(self, head_only):
        app = self.app
        rel = app.rel_from_url(self.path)
        if rel is None:
            return self._error(404, "Not found")
        special = app.special_stat(rel)
        if special is not None:
            headers = {"Last-Modified": formatdate(app.started, usegmt=True), "ETag": '"special"', "Cache-Control": "no-cache"}
            if head_only:
                self.send_response(200)
                self.send_header("Content-Type", "application/octet-stream")
                self.send_header("Content-Length", "0")
                for key, value in headers.items():
                    self.send_header(key, value)
                self.end_headers()
                return
            return self._send(200, b"", "application/octet-stream", headers)
        try:
            info = app.backend.stat(rel)
        except NotFound:
            return self._error(404, "Not found")
        except Exception as exc:
            return self._error(500, str(exc))
        if info.is_dir:
            return self._error(405, "This is a folder")
        total = max(0, int(info.size or 0))
        start, end = 0, total - 1
        partial = False
        range_header = self.headers.get("Range")
        if range_header and range_header.strip().lower().startswith("bytes="):
            spec = range_header.strip()[6:].split(",")[0].strip()
            match = re.match(r"^(\d*)-(\d*)$", spec)
            if match and (match.group(1) or match.group(2)) and total > 0:
                if match.group(1) == "":
                    suffix = int(match.group(2) or "0")
                    start = max(0, total - suffix)
                    end = total - 1
                else:
                    start = int(match.group(1))
                    end = int(match.group(2)) if match.group(2) else total - 1
                    end = min(end, total - 1)
                if start >= total or start > end:
                    return self._send(416, b"", None, {"Content-Range": "bytes */%d" % total})
                partial = not (start == 0 and end == total - 1)
        length = (end - start + 1) if total > 0 else 0
        ctype = mimetypes.guess_type(info.name)[0] or "application/octet-stream"
        mtime = info.mtime or app.started
        self.send_response(206 if partial else 200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(length))
        self.send_header("Accept-Ranges", "bytes")
        try:
            self.send_header("Last-Modified", formatdate(mtime, usegmt=True))
        except (OverflowError, OSError, ValueError):
            pass
        self.send_header("ETag", '"%d-%d"' % (total, int(mtime)))
        if partial:
            self.send_header("Content-Range", "bytes %d-%d/%d" % (start, end, total))
        self.end_headers()
        if head_only or length <= 0:
            return
        try:
            for chunk in app.backend.stream(rel, start, length):
                if chunk:
                    self.wfile.write(chunk)
        except (BrokenPipeError, ConnectionResetError, OSError):
            self.close_connection = True
        except Exception as exc:
            app.log("dav", "read failed for %s: %s" % (rel, exc))
            self.close_connection = True

    def do_GET(self):
        self._do_get(False)

    def do_HEAD(self):
        self._do_get(True)

    def do_PUT(self):
        app = self.app
        rel = app.rel_from_url(self.path)
        if rel is None:
            self.close_connection = True
            return self._error(400, "Bad path", close=True)
        if app.read_only:
            self.close_connection = True
            return self._error(403, "This volume is mounted read-only", close=True)
        if not rel:
            self.close_connection = True
            return self._error(405, "Cannot replace the volume root", close=True)
        if not self._is_chunked() and not self.headers.get("Content-Length"):
            self.close_connection = True
            return self._error(411, "Length required", close=True)
        # Finder metadata: accept and throw away so Finder shows no error sheet.
        if is_ignored_upload(rel) or app.special_stat(rel) is not None:
            try:
                self._discard_body()
                app.log("dav", "ignored metadata upload: %s" % base_name(rel))
                return self._send(201, b"", None)
            except Exception:
                self.close_connection = True
                return self._error(400, "Bad upload", close=True)
        existed = True
        try:
            info = app.backend.stat(rel)
            if info.is_dir:
                self.close_connection = True
                return self._error(405, "A folder with that name exists", close=True)
        except NotFound:
            existed = False
        except Exception as exc:
            self.close_connection = True
            return self._error(500, str(exc), close=True)
        parent = parent_rel(rel)
        try:
            pinfo = app.backend.stat(parent)
            if not pinfo.is_dir:
                raise NotADirectory("Parent is not a folder")
        except (NotFound, NotADirectory):
            self.close_connection = True
            return self._error(409, "Parent folder does not exist", close=True)
        except Exception as exc:
            self.close_connection = True
            return self._error(500, str(exc), close=True)
        # Refuse writes that clearly do not fit (keep a safety margin).
        if not self._is_chunked():
            try:
                free = app.backend.free()
                size = self._content_length()
                if free and size and size > free[1] - 16 * 1024 * 1024:
                    self.close_connection = True
                    return self._error(507, "Not enough free space on the device", close=True)
            except Exception:
                pass
        fd, tmp_path = tempfile.mkstemp(prefix="put-", dir=paths.tmp_dir())
        try:
            try:
                with os.fdopen(fd, "wb") as fh:
                    self._stream_body_to(fh)
            except _IncompleteBody:
                self.close_connection = True
                return self._error(400, "The upload was interrupted", close=True)
            app.backend.upload(tmp_path, rel)
        except NoSpace as exc:
            return self._error(507, str(exc), close=True)
        except (NotFound, NotADirectory) as exc:
            return self._error(409, str(exc), close=True)
        except (BackendError, OSError) as exc:
            self.close_connection = True
            return self._error(500, str(exc), close=True)
        except Exception as exc:
            self.close_connection = True
            return self._error(500, str(exc), close=True)
        finally:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
        app.log("dav", "%s %s" % ("Replaced" if existed else "Added", rel))
        self._send(204 if existed else 201, b"", None)

    def do_MKCOL(self):
        self._discard_body()
        app = self.app
        rel = app.rel_from_url(self.path)
        if rel is None:
            return self._error(400, "Bad path")
        if app.read_only:
            return self._error(403, "This volume is mounted read-only")
        if not rel:
            return self._error(405, "Folder already exists")
        try:
            self._stat(rel)
            return self._error(405, "Already exists")
        except NotFound:
            pass
        except Exception as exc:
            return self._error(500, str(exc))
        try:
            app.backend.mkdir(rel)
        except AlreadyExists:
            return self._error(405, "Already exists")
        except NotFound:
            return self._error(409, "Parent folder does not exist")
        except BackendError as exc:
            return self._error(500, str(exc))
        app.log("dav", "Created folder %s" % rel)
        self._send(201, b"", None)

    def do_DELETE(self):
        self._discard_body()
        app = self.app
        rel = app.rel_from_url(self.path)
        if rel is None:
            return self._error(400, "Bad path")
        if app.read_only:
            return self._error(403, "This volume is mounted read-only")
        if not rel:
            return self._error(403, "Refusing to delete the volume root")
        if is_ignored_upload(rel) or app.special_stat(rel) is not None:
            return self._send(204, b"", None)
        try:
            self._stat(rel)
        except NotFound:
            return self._error(404, "Not found")
        except Exception as exc:
            return self._error(500, str(exc))
        try:
            app.backend.delete(rel)
        except NotFound:
            return self._error(404, "Not found")
        except BackendError as exc:
            return self._error(500, str(exc))
        app.log("dav", "Deleted %s" % rel)
        self._send(204, b"", None)

    def _do_move_or_copy(self, move):
        self._discard_body()
        app = self.app
        if app.read_only:
            return self._error(403, "This volume is mounted read-only")
        rel = app.rel_from_url(self.path)
        if rel is None:
            return self._error(404, "Not found")
        if not rel:
            return self._error(403, "Cannot move or copy the volume root")
        destination = self.headers.get("Destination")
        if not destination:
            return self._error(400, "Destination header is missing")
        dst = app.rel_from_url(destination)
        if dst is None:
            return self._error(403, "Destination is outside this volume")
        if not dst:
            return self._error(403, "Cannot replace the volume root")
        if dst == rel:
            return self._error(403, "Source and destination are the same")
        try:
            src_info = self._stat(rel)
        except NotFound:
            return self._error(404, "Not found")
        except Exception as exc:
            return self._error(500, str(exc))
        if src_info.is_dir and dst.startswith(rel + "/"):
            return self._error(403, "Cannot move or copy a folder into itself")
        existed = True
        try:
            self._stat(dst)
        except NotFound:
            existed = False
        except Exception:
            existed = True
        if existed:
            if (self.headers.get("Overwrite") or "T").strip().upper() == "F":
                return self._error(412, "Destination exists")
            if is_ignored_upload(dst) or app.special_stat(dst) is not None:
                return self._error(403, "Invalid destination")
            try:
                app.backend.delete(dst)
            except NotFound:
                existed = False
            except BackendError as exc:
                return self._error(500, str(exc))
        try:
            if move:
                app.backend.move(rel, dst)
            else:
                app.backend.copy(rel, dst)
        except (NotFound, NotADirectory) as exc:
            return self._error(409, str(exc))
        except BackendError as exc:
            return self._error(500, str(exc))
        app.log("dav", "%s %s -> %s" % ("Moved" if move else "Copied", rel, dst))
        self._send(204 if existed else 201, b"", None)

    def do_MOVE(self):
        self._do_move_or_copy(True)

    def do_COPY(self):
        self._do_move_or_copy(False)

    def do_LOCK(self):
        self._discard_body()
        app = self.app
        if app.read_only:
            return self._error(403, "This volume is mounted read-only")
        rel = app.rel_from_url(self.path)
        if rel is None:
            return self._error(404, "Not found")
        token = "opaquelocktoken:" + uuid.uuid4().hex
        body = (
            '<?xml version="1.0" encoding="utf-8"?>'
            '<D:prop xmlns:D="DAV:"><D:lockdiscovery><D:activelock>'
            "<D:locktype><D:write/></D:locktype><D:lockscope><D:exclusive/></D:lockscope>"
            "<D:depth>0</D:depth><D:owner/>"
            "<D:timeout>Second-3600</D:timeout>"
            "<D:locktoken><D:href>%s</D:href></D:locktoken>"
            "</D:activelock></D:lockdiscovery></D:prop>" % token
        ).encode("utf-8")
        self._send(
            200,
            body,
            "application/xml; charset=utf-8",
            {"Lock-Token": "<%s>" % token, "Timeout": "Second-3600"},
        )

    def do_UNLOCK(self):
        self._discard_body()
        if self.app.read_only:
            return self._error(403, "This volume is mounted read-only")
        self._send(204, b"", None)

    def do_PROPPATCH(self):
        self._discard_body()
        app = self.app
        if app.read_only:
            return self._error(403, "This volume is mounted read-only")
        rel = app.rel_from_url(self.path)
        if rel is None:
            return self._error(404, "Not found")
        body = (
            '<?xml version="1.0" encoding="utf-8"?>'
            '<D:multistatus xmlns:D="DAV:"><D:response><D:href>%s</D:href>'
            "<D:propstat><D:prop/><D:status>HTTP/1.1 200 OK</D:status></D:propstat>"
            "</D:response></D:multistatus>" % xml_escape(app.href(rel, True))
        ).encode("utf-8")
        self._send(207, body, "application/xml; charset=utf-8")

    def do_POST(self):
        self._discard_body()
        self._error(405, "Method not allowed")


class DavServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = True
    request_queue_size = 64

    def __init__(self, addr, app):
        self.app = app
        super().__init__(addr, DavHandler)

    def handle_error(self, request, client_address):
        exc = sys.exc_info()[1]
        if isinstance(exc, (BrokenPipeError, ConnectionResetError)):
            return
        self.app.log("dav", "server error: %s" % exc)
