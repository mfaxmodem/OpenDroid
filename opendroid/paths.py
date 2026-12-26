"""Locations of bundled tools, libraries and user folders."""

import os
from shutil import which


def package_dir():
    return os.path.dirname(os.path.abspath(__file__))


def project_dir():
    return os.path.dirname(package_dir())


def vendor_dir():
    env = os.environ.get("OPENDROID_HOME")
    if env and os.path.isdir(os.path.join(env, "vendor")):
        return os.path.join(env, "vendor")
    return os.path.join(project_dir(), "vendor")


def resource(*parts):
    return os.path.join(vendor_dir(), *parts)


def find_adb():
    """Return the adb binary: env override, bundled copy, then PATH."""
    env = os.environ.get("OPENDROID_ADB")
    if env and os.path.exists(env):
        return env
    for candidate in (
        resource("platform-tools", "adb"),
        resource("bin", "adb"),
    ):
        if os.path.exists(candidate):
            return candidate
    return which("adb") or "adb"


def find_mtp_lib():
    """Return the libmtp dylib: env override, bundled copy, then common paths."""
    env = os.environ.get("OPENDROID_LIBTMP")
    candidates = [env] if env else []
    candidates += [
        resource("mtplibs", "libmtp.9.dylib"),
        "/opt/homebrew/lib/libmtp.9.dylib",
        "/usr/local/lib/libmtp.9.dylib",
        "/opt/homebrew/opt/libmtp/lib/libmtp.9.dylib",
    ]
    for candidate in candidates:
        if candidate and os.path.exists(candidate):
            return candidate
    return None


def home_dir():
    return os.path.expanduser("~")


def mount_base():
    env = os.environ.get("OPENDROID_MOUNT_BASE")
    if env:
        return os.path.expanduser(env)
    return os.path.join(home_dir(), "OpenDroid", "Volumes")


def cache_dir():
    path = os.path.join(home_dir(), "Library", "Caches", "OpenDroid")
    os.makedirs(path, exist_ok=True)
    return path


def tmp_dir():
    path = os.path.join(cache_dir(), "tmp")
    os.makedirs(path, exist_ok=True)
    return path


def log_dir():
    path = os.path.join(home_dir(), "Library", "Logs", "OpenDroid")
    os.makedirs(path, exist_ok=True)
    return path
