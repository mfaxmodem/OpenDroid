"""ADB (Android Debug Bridge) client for USB and Wi-Fi devices."""

import os
import re
import subprocess
import time
from dataclasses import dataclass, field

from .paths import find_adb


class AdbError(Exception):
    """Raised when an adb command fails or adb is not usable."""


@dataclass
class AdbDevice:
    serial: str
    state: str = "device"
    model: str = ""
    product: str = ""
    device: str = ""
    transport_id: str = ""
    usb: str = ""
    props: dict = field(default_factory=dict)

    @property
    def is_wifi(self):
        return ":" in self.serial

    @property
    def online(self):
        return self.state == "device"

    @property
    def display_name(self):
        name = self.model or self.device or ""
        name = name.replace("_", " ").strip()
        if not name:
            name = "Android device"
        return name


def _decode(data):
    if isinstance(data, bytes):
        return data.decode("utf-8", "replace")
    return data or ""


class Adb:
    """Thin wrapper around the adb command line tool."""

    def __init__(self, binary=None, log=None):
        self.binary = binary or find_adb()
        self._log = log or (lambda *a, **k: None)

    # -- low level -------------------------------------------------------
    def _run(self, args, timeout=25):
        cmd = [self.binary] + list(args)
        self._log("adb", " ".join(shlex_join(cmd)))
        env = os.environ.copy()
        env.setdefault("ADB_MDNS_AUTO_CONNECT", "1")
        try:
            cp = subprocess.run(
                cmd,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=timeout,
                env=env,
            )
        except FileNotFoundError:
            raise AdbError(
                "adb was not found. Install Android platform-tools or set OPENDROID_ADB."
            )
        except subprocess.TimeoutExpired:
            raise AdbError("adb command timed out: %s" % " ".join(args[:4]))
        except OSError as exc:
            raise AdbError("could not run adb: %s" % exc)
        return cp

    def version(self):
        cp = self._run(["version"], timeout=15)
        if cp.returncode != 0:
            raise AdbError(_decode(cp.stderr).strip() or "adb is not working")
        first = _decode(cp.stdout).splitlines()
        return first[0] if first else "adb"

    def start_server(self):
        cp = self._run(["start-server"], timeout=30)
        if cp.returncode != 0:
            msg = (_decode(cp.stderr) or _decode(cp.stdout)).strip()
            raise AdbError(msg or "Could not start the adb server")

    # -- devices ---------------------------------------------------------
    def devices(self):
        cp = self._run(["devices", "-l"], timeout=25)
        out = _decode(cp.stdout)
        if cp.returncode != 0 and "List of devices" not in out:
            raise AdbError((_decode(cp.stderr) or out).strip() or "adb devices failed")
        devices = []
        for raw in out.splitlines():
            line = raw.strip()
            if not line or line.startswith("List of devices") or line.startswith("*"):
                continue
            parts = line.split()
            if len(parts) < 2:
                continue
            serial, state, rest = parts[0], parts[1], parts[2:]
            if state == "no" and rest and rest[0] == "permissions":
                state = "no permissions"
                rest = rest[1:]
            dev = AdbDevice(serial=serial, state=state)
            for item in rest:
                if ":" not in item:
                    continue
                key, value = item.split(":", 1)
                if key == "model":
                    dev.model = value.replace("_", " ")
                elif key == "product":
                    dev.product = value
                elif key == "device":
                    dev.device = value
                elif key == "transport_id":
                    dev.transport_id = value
                elif key == "usb":
                    dev.usb = value
            devices.append(dev)
        return devices

    def get_props(self, serial):
        """Read a few device properties in one shell call."""
        cmd = (
            "getprop ro.product.model; "
            "getprop ro.product.manufacturer; "
            "getprop ro.build.version.release; "
            "getprop ro.build.version.sdk; "
            "getprop ro.product.device"
        )
        rc, out, _err = self.shell(serial, cmd, timeout=20)
        if rc != 0:
            raise AdbError("could not read device properties")
        lines = _decode(out).replace("\r\n", "\n").replace("\r", "\n").split("\n")
        while len(lines) < 5:
            lines.append("")
        return {
            "model": lines[0].strip(),
            "manufacturer": lines[1].strip(),
            "android": lines[2].strip(),
            "sdk": lines[3].strip(),
            "device": lines[4].strip(),
        }

    # -- shell -----------------------------------------------------------
    def shell(self, serial, command, timeout=45):
        """Run a command on the device. Returns (rc, stdout_bytes, stderr_bytes)."""
        cp = self._run(["-s", serial, "shell", command], timeout=timeout)
        return cp.returncode, cp.stdout, cp.stderr

    def shell_text(self, serial, command, timeout=45, check=True):
        rc, out, err = self.shell(serial, command, timeout=timeout)
        if check and rc != 0:
            msg = (_decode(err) or _decode(out)).strip()
            raise AdbError(msg or "device command failed: %s" % command[:60])
        return _decode(out).replace("\r\n", "\n").replace("\r", "\n")

    def exec_out(self, serial, remote_command, stderr=subprocess.DEVNULL):
        """Start a raw binary output command on the device. Caller must handle Popen."""
        cmd = [self.binary, "-s", serial, "exec-out", remote_command]
        self._log("adb", " ".join(shlex_join(cmd)))
        try:
            return subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=stderr, bufsize=0)
        except OSError as exc:
            raise AdbError("could not run adb: %s" % exc)

    def push(self, serial, local_path, remote_path, timeout=600):
        cp = self._run(["-s", serial, "push", local_path, remote_path], timeout=timeout)
        if cp.returncode != 0:
            msg = (_decode(cp.stderr) or _decode(cp.stdout)).strip()
            raise AdbError(msg or "adb push failed")
        return cp

    # -- wireless --------------------------------------------------------
    def pair(self, host_port, code, timeout=90):
        cp = self._run(["pair", host_port, code], timeout=timeout)
        text = (_decode(cp.stdout) + "\n" + _decode(cp.stderr)).strip()
        ok = cp.returncode == 0 and "successfully" in text.lower()
        return ok, text

    def connect(self, host_port, timeout=40):
        cp = self._run(["connect", host_port], timeout=timeout)
        text = (_decode(cp.stdout) + "\n" + _decode(cp.stderr)).strip()
        low = text.lower()
        ok = cp.returncode == 0 and ("connected to" in low or "already connected" in low) and "failed" not in low and "cannot" not in low
        return ok, text

    def disconnect(self, host_port=None, timeout=20):
        args = ["disconnect"] + ([host_port] if host_port else [])
        cp = self._run(args, timeout=timeout)
        return cp.returncode == 0, (_decode(cp.stdout) + _decode(cp.stderr)).strip()

    def tcpip(self, serial, port=5555, timeout=30):
        cp = self._run(["-s", serial, "tcpip", str(port)], timeout=timeout)
        text = (_decode(cp.stdout) + "\n" + _decode(cp.stderr)).strip()
        return cp.returncode == 0 and "restarting in tcp" in text.lower(), text

    def usb(self, serial, timeout=25):
        cp = self._run(["-s", serial, "usb"], timeout=timeout)
        text = (_decode(cp.stdout) + "\n" + _decode(cp.stderr)).strip()
        return cp.returncode == 0, text

    def device_ip(self, serial):
        """Best-effort Wi-Fi IP address of the device."""
        rc, out, _ = self.shell(serial, "ip route", timeout=15)
        text = _decode(out)
        match = re.search(r"\bsrc\s+(\d+\.\d+\.\d+\.\d+)", text)
        if match:
            ip = match.group(1)
            if not ip.startswith("127."):
                return ip
        rc, out, _ = self.shell(serial, "ip -4 addr show wlan0", timeout=15)
        match = re.search(r"inet\s+(\d+\.\d+\.\d+\.\d+)", _decode(out))
        if match:
            return match.group(1)
        rc, out, _ = self.shell(serial, "getprop dhcp.wlan0.ipaddress", timeout=15)
        ip = _decode(out).strip()
        if re.fullmatch(r"\d+\.\d+\.\d+\.\d+", ip):
            return ip
        return None

    def external_volumes(self, serial):
        """Mount names of removable storages (SD cards) under /storage."""
        cmd = (
            "sm list-volumes public 2>/dev/null; echo '===OD==='; "
            'for d in /storage/*; do [ -d "$d" ] && [ ! -L "$d" ] && basename "$d"; done 2>/dev/null'
        )
        rc, out, _ = self.shell(serial, cmd, timeout=15)
        text = _decode(out).replace("\r\n", "\n").replace("\r", "\n")
        before, _sep, after = text.partition("===OD===")
        names = []
        for line in before.splitlines():
            parts = line.split()
            # Android 6+: "public:179,1 mounted C2F2-B81C"
            if len(parts) >= 3 and parts[0].startswith("public:") and parts[1] == "mounted":
                name = parts[2]
                if name and name != "null" and "/" not in name:
                    names.append(name)
        for line in after.splitlines():
            name = line.strip()
            if not name or name in ("emulated", "self") or name.startswith("sdcard"):
                continue
            if name not in names:
                names.append(name)
        result = []
        for name in names:
            if name in ("emulated", "self") or name in result:
                continue
            if re.fullmatch(r"[A-Za-z0-9._-]+", name):
                result.append(name)
        return result

    def switch_to_wifi(self, serial, port=5555, wait=2.0):
        """Enable TCP/IP mode on a USB device and connect to it over the LAN."""
        ip = self.device_ip(serial)
        if not ip:
            raise AdbError("Could not find the device's Wi-Fi IP address. Connect the phone to Wi-Fi first.")
        ok, text = self.tcpip(serial, port)
        if not ok:
            raise AdbError(text or "adb tcpip failed")
        time.sleep(wait)
        ok, text = self.connect("%s:%d" % (ip, port))
        if not ok:
            raise AdbError(text or "adb connect failed")
        return "%s:%d" % (ip, port)


def shlex_join(parts):
    import shlex

    return " ".join(shlex.quote(str(p)) for p in parts)
