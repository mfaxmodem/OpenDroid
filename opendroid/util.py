"""Small helpers shared by the modules."""

import re
import shlex
import time
import unicodedata

sh_quote = shlex.quote


def human_size(num):
    """Format a byte count in a short, human-readable form."""
    try:
        num = float(num)
    except (TypeError, ValueError):
        return "-"
    if num < 0:
        return "-"
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if num < 1000 or unit == "TB":
            if unit == "B":
                return "%d B" % int(num)
            return "%.1f %s" % (num, unit)
        num /= 1000.0


def format_time(ts):
    if not ts:
        return "-"
    try:
        return time.strftime("%Y-%m-%d %H:%M", time.localtime(ts))
    except (ValueError, OSError, OverflowError):
        return "-"


def slugify(name, fallback="Android"):
    """A safe folder / volume name: letters, digits, dash and underscore."""
    text = unicodedata.normalize("NFKD", name or "")
    text = text.encode("ascii", "ignore").decode("ascii")
    text = re.sub(r"[^A-Za-z0-9._-]+", "-", text).strip("-._")
    text = re.sub(r"-{2,}", "-", text)
    return text[:48] or fallback


def now_text():
    return time.strftime("%H:%M:%S")


def short(text, limit=120):
    text = " ".join(str(text).split())
    return text if len(text) <= limit else text[: limit - 1] + "..."


def local_host_ok(host_header, port):
    """True when a Host header names this Mac's loopback address and our port."""
    host = (host_header or "").strip().lower()
    return host in ("127.0.0.1:%d" % port, "localhost:%d" % port, "[::1]:%d" % port)


def local_origin_ok(origin_header, port):
    """True when there is no Origin header, or it is this local control panel."""
    origin = (origin_header or "").strip().lower().rstrip("/")
    if not origin:
        return True
    return origin in (
        "http://127.0.0.1:%d" % port,
        "http://localhost:%d" % port,
        "http://[::1]:%d" % port,
    )
