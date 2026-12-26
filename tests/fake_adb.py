#!/usr/bin/env python3
"""A fake `adb` used by the tests. It emulates one Android device whose
filesystem root is the folder in $FAKE_ADB_ROOT (so /sdcard is $FAKE_ADB_ROOT/sdcard).

It understands only the commands OpenDroid sends, which is enough to test the
ADB backend, the WebDAV server and the real mount_webdav mount without a phone.
"""

import glob
import os
import re
import shlex
import shutil
import sys

ROOT = os.path.abspath(os.environ.get("FAKE_ADB_ROOT") or os.path.join(os.path.dirname(__file__), "fake_device"))
SERIAL = "FAKE123"
MODEL = os.environ.get("FAKE_ADB_MODEL", "Pixel_7")
DF_AVAIL_KB = os.environ.get("FAKE_ADB_DF_AVAIL_KB", "600000")


def out(text):
    sys.stdout.write(text)


def err(text):
    sys.stderr.write(text)


def dev_path(path):
    """Map a device path like /sdcard/DCIM onto the fake root folder."""
    if not path.startswith("/"):
        raise ValueError("device paths must be absolute")
    parts = [p for p in path.split("/") if p and p != "."]
    if ".." in parts:
        raise ValueError("bad path")
    return os.path.join(ROOT, *parts) if parts else ROOT


def stat_line(devpath, with_name=False):
    host = dev_path(devpath)
    st = os.lstat(host)
    if os.path.islink(host):
        ftype = "symbolic link"
        try:
            target_st = os.stat(host)
            if os.path.isdir(host):
                ftype = "directory"
            st = target_st
        except OSError:
            pass
    elif os.path.isdir(host):
        ftype = "directory"
    else:
        ftype = "regular file"
    parts = [ftype, str(st.st_size), str(int(st.st_mtime))]
    if with_name:
        parts.append(devpath)
    return "|".join(parts)


def handle_shell(command):
    cmd = command.strip()
    if "getprop ro.product.model" in cmd:
        out("\n".join([MODEL, "Google", "14", "34", "panther"]) + "\n")
        return 0
    if cmd == "ip route":
        out("192.168.1.0/24 dev wlan0 proto kernel scope link src 192.168.1.50\n")
        return 0
    if cmd.startswith("ip -4 addr show wlan0"):
        out("    inet 192.168.1.50/24 brd 192.168.1.255 scope global wlan0\n")
        return 0
    if "getprop dhcp.wlan0.ipaddress" in cmd:
        out("192.168.1.50\n")
        return 0
    if cmd.startswith("for f in "):
        m = re.match(r"for f in '([^']*)'/\*", cmd) or re.match(r"for f in ([^\s]+)/\*", cmd)
        if not m:
            err("fake adb: cannot parse list command\n")
            return 1
        abs_path = m.group(1)
        try:
            host = dev_path(abs_path)
            names = sorted(os.listdir(host)) if os.path.isdir(host) else []
        except OSError:
            names = []
        base = abs_path.rstrip("/")
        for name in names:
            full = base + "/" + name
            try:
                out(stat_line(full, with_name=True) + "\n")
            except OSError:
                out("other|0|0|%s\n" % full)
        return 0
    if "sm list-volumes public" in cmd:
        out("public:179,1 mounted SD1234-ABCD\n")
        out("emulated;0 mounted null\n")
        out("===OD===\n")
        out("SD1234-ABCD\n")
        out("emulated\n")
        return 0
    m = re.match(r"^stat -L -c '([^']*)' (.+?) 2>&1 \|\| true$", cmd)
    if m:
        fmt, rest = m.group(1), m.group(2)
        try:
            patterns = shlex.split(rest)
        except ValueError:
            patterns = rest.split()
        for pattern in patterns:
            if any(ch in pattern for ch in "*?["):
                host_pattern = os.path.join(ROOT, *[part for part in pattern.split("/") if part])
                paths = ["/" + os.path.relpath(h, ROOT).replace(os.sep, "/") for h in glob.glob(host_pattern)]
            else:
                paths = [pattern]
            for path in paths:
                try:
                    if not os.path.lexists(dev_path(path)):
                        continue
                    out(stat_line(path, with_name="%n" in fmt) + "\n")
                except (OSError, ValueError):
                    continue
        return 0
    m = re.match(r"^stat -L -c '([^']*)' (.+)$", cmd)
    if m:
        fmt, rest = m.group(1), m.group(2)
        try:
            path = shlex.split(rest)[0]
            line = stat_line(path, with_name="%n" in fmt)
            for key, value in (("%F", None),):
                pass
            if fmt == "%F|%s|%Y":
                out(line + "\n")
            else:
                out(line + "\n")
            return 0
        except (OSError, ValueError) as exc:
            err("stat: %s: No such file or directory\n" % rest)
            return 1
    if cmd.startswith("df -k "):
        total, used, avail = 1000000, 1000000 - int(DF_AVAIL_KB), int(DF_AVAIL_KB)
        out("Filesystem     1K-blocks    Used Available Use%% Mounted on\n")
        out("/dev/block/fake %d %d %d %d%% /sdcard\n" % (total, used, avail, int(used * 100 / total)))
        return 0
    m = re.match(r"^mkdir (.+)$", cmd)
    if m:
        try:
            path = shlex.split(m.group(1))[0]
            host = dev_path(path)
            if os.path.exists(host):
                err("mkdir: '%s': File exists\n" % path)
                return 1
            os.mkdir(host)
            return 0
        except OSError as exc:
            err("mkdir: '%s': No such file or directory\n" % cmd)
            return 1
    m = re.match(r"^mv -f (.+)$", cmd)
    if m:
        try:
            args = shlex.split(m.group(1))
            src, dst = dev_path(args[0]), dev_path(args[1])
            if not os.path.lexists(src):
                err("mv: %s: No such file or directory\n" % args[0])
                return 1
            if not os.path.isdir(os.path.dirname(dst)):
                err("mv: %s: No such file or directory\n" % args[1])
                return 1
            if os.path.isdir(dst) and not os.path.isdir(src):
                shutil.move(src, os.path.join(dst, os.path.basename(src)))
            else:
                os.replace(src, dst)
            return 0
        except (OSError, ValueError, IndexError) as exc:
            err("mv: failed: %s\n" % exc)
            return 1
    m = re.match(r"^rm -rf (.+)$", cmd)
    if m:
        try:
            args = shlex.split(m.group(1))
            host = dev_path(args[0])
            if os.path.isdir(host) and not os.path.islink(host):
                shutil.rmtree(host)
            elif os.path.lexists(host):
                os.unlink(host)
            return 0
        except (OSError, ValueError, IndexError) as exc:
            err("rm: failed: %s\n" % exc)
            return 1
    m = re.match(r"^cp -R (.+)$", cmd)
    if m:
        try:
            args = shlex.split(m.group(1))
            src, dst = dev_path(args[0]), dev_path(args[1])
            if not os.path.lexists(src):
                err("cp: %s: No such file or directory\n" % args[0])
                return 1
            if not os.path.isdir(os.path.dirname(dst)):
                err("cp: %s: No such file or directory\n" % args[1])
                return 1
            if os.path.isdir(src):
                shutil.copytree(src, dst)
            else:
                shutil.copy2(src, dst)
            return 0
        except (OSError, ValueError, IndexError) as exc:
            err("cp: failed: %s\n" % exc)
            return 1
    err("fake adb: unsupported shell command: %s\n" % cmd[:80])
    return 127


def handle_exec_out(command):
    cmd = command.strip()
    m = re.match(r"^tail -c \+(\d+) (.+) \| head -c (\d+)$", cmd)
    if m:
        start, path, length = int(m.group(1)) - 1, shlex.split(m.group(2))[0], int(m.group(3))
        try:
            with open(dev_path(path), "rb") as fh:
                fh.seek(start)
                sys.stdout.buffer.write(fh.read(length))
        except OSError:
            pass
        return 0
    m = re.match(r"^tail -c \+(\d+) (.+)$", cmd)
    if m:
        start, path = int(m.group(1)) - 1, shlex.split(m.group(2))[0]
        try:
            with open(dev_path(path), "rb") as fh:
                fh.seek(start)
                sys.stdout.buffer.write(fh.read())
        except OSError:
            pass
        return 0
    m = re.match(r"^cat (.+)$", cmd)
    if m:
        path = shlex.split(m.group(1))[0]
        try:
            with open(dev_path(path), "rb") as fh:
                sys.stdout.buffer.write(fh.read())
        except OSError:
            pass
        return 0
    err("fake adb: unsupported exec-out command: %s\n" % cmd[:80])
    return 1


def handle_push(args):
    try:
        local, remote = args[0], args[1]
        dst = dev_path(remote)
        if os.path.isdir(dst):
            dst = os.path.join(dst, os.path.basename(local))
        if not os.path.isdir(os.path.dirname(dst)):
            err("adb: error: failed to copy '%s' to '%s': remote couldn't create file: No such file or directory\n" % (local, remote))
            return 1
        shutil.copyfile(local, dst)
        out("%s: 1 file pushed.\n" % local)
        return 0
    except Exception as exc:
        err("adb: error: push failed: %s\n" % exc)
        return 1


def handle_pull(args):
    try:
        remote, local = args[0], args[1]
        shutil.copyfile(dev_path(remote), local)
        out("%s: 1 file pulled.\n" % remote)
        return 0
    except Exception as exc:
        err("adb: error: pull failed: %s\n" % exc)
        return 1


def main(argv):
    if not argv:
        err("fake adb: no command\n")
        return 1
    if argv[0] == "version":
        out("Android Debug Bridge version 1.0.41\nVersion 37.0.3-fake\n")
        return 0
    if argv[0] in ("start-server", "kill-server"):
        return 0
    if argv[0] == "devices":
        out("List of devices attached\n")
        if os.environ.get("FAKE_ADB_NO_DEVICE") != "1":
            out("%s\tdevice product:panther model:%s device:panther transport_id:1 usb:1-1\n" % (SERIAL, MODEL))
        return 0
    serial = None
    while argv and argv[0] == "-s":
        serial = argv[1]
        argv = argv[2:]
    if not argv:
        err("fake adb: missing command\n")
        return 1
    cmd, rest = argv[0], argv[1:]
    if cmd == "shell":
        return handle_shell(" ".join(rest))
    if cmd == "exec-out":
        return handle_exec_out(" ".join(rest))
    if cmd == "push":
        return handle_push(rest)
    if cmd == "pull":
        return handle_pull(rest)
    if cmd == "pair":
        if len(rest) >= 2 and rest[1] == "000000":
            out("Failed: Wrong password or connection was dropped.\n")
            return 1
        out("Successfully paired to %s [guid=adb-fake]\n" % (rest[0] if rest else "?"))
        return 0
    if cmd == "connect":
        target = rest[0] if rest else ""
        if target.startswith("10.0.0.99"):
            out("failed to connect to '%s'\n" % target)
            return 1
        out("connected to %s\n" % target)
        return 0
    if cmd == "disconnect":
        out("disconnected %s\n" % (rest[0] if rest else "everything"))
        return 0
    if cmd == "tcpip":
        out("restarting in TCP mode port: %s\n" % (rest[0] if rest else "5555"))
        return 0
    if cmd == "usb":
        out("restarting in USB mode\n")
        return 0
    err("fake adb: unsupported command: %s\n" % cmd)
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
