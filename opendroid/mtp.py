"""MTP support through libmtp (ctypes bindings).

MTP is the USB mode Android offers without USB debugging ("File Transfer").
libmtp + libusb are open-source libraries; OpenDroid bundles them so MTP works
without installing anything else.  MTP devices expose one or more storages
(internal storage, SD card), each of which becomes an MtpBackend.
"""

import ctypes
import os
import posixpath
import shutil
import subprocess
import tempfile
import threading
import time
from ctypes import (
    CFUNCTYPE,
    POINTER,
    Structure,
    byref,
    c_char_p,
    c_int,
    c_long,
    c_uint8,
    c_uint16,
    c_uint32,
    c_uint64,
    c_void_p,
)

from . import paths
from .filesystem import (
    AlreadyExists,
    Backend,
    BackendError,
    Entry,
    NotADirectory,
    NotFound,
    base_name,
    join_rel,
    norm_rel,
    parent_rel,
)

# libmtp 1.1.23 file types (sequential enum): FOLDER is first, UNKNOWN last.
FT_FOLDER = 0
FT_UNKNOWN = 44

_LOCK = threading.RLock()  # libmtp is not thread-safe: one call at a time


class MtpError(BackendError):
    pass


class _DeviceEntry(Structure):
    _fields_ = [
        ("vendor", c_char_p),
        ("vendor_id", c_uint16),
        ("product", c_char_p),
        ("product_id", c_uint16),
        ("device_flags", c_uint32),
    ]


class RawDeviceStruct(Structure):
    _fields_ = [("device_entry", _DeviceEntry), ("bus_location", c_uint32), ("devnum", c_uint8)]


class FileStruct(Structure):
    pass


FileStruct._fields_ = [
    ("item_id", c_uint32),
    ("parent_id", c_uint32),
    ("storage_id", c_uint32),
    ("filename", c_char_p),
    ("filesize", c_uint64),
    ("modificationdate", c_long),
    ("filetype", c_int),
    ("next", POINTER(FileStruct)),
]


class DeviceStorageStruct(Structure):
    pass


DeviceStorageStruct._fields_ = [
    ("id", c_uint32),
    ("StorageType", c_uint16),
    ("FilesystemType", c_uint16),
    ("AccessCapability", c_uint16),
    ("MaxCapacity", c_uint64),
    ("FreeSpaceInBytes", c_uint64),
    ("FreeSpaceInObjects", c_uint64),
    ("StorageDescription", c_char_p),
    ("VolumeIdentifier", c_char_p),
    ("next", POINTER(DeviceStorageStruct)),
    ("prev", POINTER(DeviceStorageStruct)),
]


class MtpDeviceHead(Structure):
    """The first fields of LIBMTP_mtpdevice_t; only 'storage' is read."""

    _fields_ = [
        ("object_bitsize", c_uint8),
        ("params", c_void_p),
        ("usbinfo", c_void_p),
        ("storage", POINTER(DeviceStorageStruct)),
    ]


PROGRESS_CB = CFUNCTYPE(c_int, c_uint64, c_uint64, c_void_p)


def _dec(value):
    if value is None:
        return ""
    if isinstance(value, bytes):
        return value.decode("utf-8", "replace")
    return str(value)


class _Lib:
    _instance = None
    _instance_lock = threading.Lock()
    _error = None

    @classmethod
    def get(cls):
        if cls._instance is None:
            with cls._instance_lock:
                if cls._instance is None:
                    try:
                        cls._instance = cls()
                        cls._error = None
                    except MtpError as exc:
                        cls._error = str(exc)
                        raise
        return cls._instance

    @classmethod
    def status(cls):
        try:
            cls.get()
            return True, ""
        except MtpError as exc:
            return False, str(exc)

    def __init__(self):
        path = paths.find_mtp_lib()
        if not path:
            raise MtpError(
                "libmtp was not found. MTP mode needs libmtp and libusb (bundled with the app)."
            )
        try:
            lib = ctypes.CDLL(path)
        except OSError as exc:
            raise MtpError("libmtp could not be loaded: %s" % exc)
        self.lib = lib
        lib.LIBMTP_Init.argtypes = []
        lib.LIBMTP_Init.restype = None
        lib.LIBMTP_Detect_Raw_Devices.argtypes = [POINTER(POINTER(RawDeviceStruct)), POINTER(c_int)]
        lib.LIBMTP_Detect_Raw_Devices.restype = c_int
        lib.LIBMTP_Open_Raw_Device_Uncached.argtypes = [POINTER(RawDeviceStruct)]
        lib.LIBMTP_Open_Raw_Device_Uncached.restype = c_void_p
        lib.LIBMTP_Release_Device.argtypes = [c_void_p]
        lib.LIBMTP_Release_Device.restype = None
        lib.LIBMTP_Get_Storage.argtypes = [c_void_p, c_int]
        lib.LIBMTP_Get_Storage.restype = c_int
        lib.LIBMTP_Get_Files_And_Folders.argtypes = [c_void_p, c_uint32, c_uint32]
        lib.LIBMTP_Get_Files_And_Folders.restype = POINTER(FileStruct)
        lib.LIBMTP_new_file_t.argtypes = []
        lib.LIBMTP_new_file_t.restype = POINTER(FileStruct)
        lib.LIBMTP_destroy_file_t.argtypes = [POINTER(FileStruct)]
        lib.LIBMTP_destroy_file_t.restype = None
        lib.LIBMTP_Get_Filemetadata.argtypes = [c_void_p, c_uint32]
        lib.LIBMTP_Get_Filemetadata.restype = POINTER(FileStruct)
        lib.LIBMTP_Get_File_To_File_Descriptor.argtypes = [c_void_p, c_uint32, c_int, PROGRESS_CB, c_void_p]
        lib.LIBMTP_Get_File_To_File_Descriptor.restype = c_int
        lib.LIBMTP_Send_File_From_File_Descriptor.argtypes = [c_void_p, c_int, POINTER(FileStruct), PROGRESS_CB, c_void_p]
        lib.LIBMTP_Send_File_From_File_Descriptor.restype = c_int
        lib.LIBMTP_Delete_Object.argtypes = [c_void_p, c_uint32]
        lib.LIBMTP_Delete_Object.restype = c_int
        lib.LIBMTP_Create_Folder.argtypes = [c_void_p, c_char_p, c_uint32, c_uint32]
        lib.LIBMTP_Create_Folder.restype = c_uint32
        lib.LIBMTP_Set_File_Name.argtypes = [c_void_p, POINTER(FileStruct), c_char_p]
        lib.LIBMTP_Set_File_Name.restype = c_int
        lib.LIBMTP_Init()


class RawDevice:
    """A raw MTP device found on USB. Keeps a copy of the C struct for opening."""

    def __init__(self, raw):
        self._raw = RawDeviceStruct()
        ctypes.memmove(byref(self._raw), byref(raw), ctypes.sizeof(RawDeviceStruct))
        entry = raw.device_entry
        self.vendor = _dec(entry.vendor).strip()
        self.product = _dec(entry.product).strip()
        self.vendor_id = int(entry.vendor_id)
        self.product_id = int(entry.product_id)
        self.bus_location = int(raw.bus_location)
        self.devnum = int(raw.devnum)

    @property
    def key(self):
        return "mtp:%d:%d:%d:%d" % (self.vendor_id, self.product_id, self.bus_location, self.devnum)

    @property
    def display_name(self):
        name = self.product or self.vendor or "MTP device"
        return name.strip() or "MTP device"

    def open(self):
        return MtpDevice(self)


class Storage:
    def __init__(self, storage_id, description, volume, total, free):
        self.id = storage_id
        self.description = description
        self.volume = volume
        self.total = total
        self.free = free

    @property
    def label(self):
        return self.description or self.volume or ("Storage %d" % self.id)


class MtpEntry:
    def __init__(self, item_id, parent_id, storage_id, name, size, mtime, is_dir):
        self.item_id = item_id
        self.parent_id = parent_id
        self.storage_id = storage_id
        self.name = name
        self.size = size
        self.mtime = mtime
        self.is_dir = is_dir


def _release_ptpcamerad():
    """macOS's photo daemon claims MTP devices; release it so libmtp can open them."""
    for binary in ("/usr/bin/killall", "killall"):
        try:
            subprocess.run([binary, "-x", "ptpcamerad"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=5)
            return
        except FileNotFoundError:
            continue
        except Exception:
            return


def detect_raw():
    """Return a list of RawDevice found on USB. Empty when none or no libmtp."""
    if os.environ.get("OPENDROID_MTP_DISABLED") == "1":
        return []
    try:
        mtp = _Lib.get()
    except MtpError:
        return []
    ptr = POINTER(RawDeviceStruct)()
    count = c_int(0)
    with _LOCK:
        try:
            mtp.lib.LIBMTP_Detect_Raw_Devices(byref(ptr), byref(count))
        except Exception:
            return []
    if not ptr or count.value <= 0:
        return []
    devices = []
    try:
        for index in range(count.value):
            devices.append(RawDevice(ptr[index]))
        return devices
    finally:
        # The array is allocated by libmtp; the copied RawDevice structs do not need it.
        try:
            libc = ctypes.CDLL(None)
            libc.free.argtypes = [c_void_p]
            libc.free.restype = None
            libc.free(ctypes.cast(ptr, c_void_p))
        except Exception:
            pass


class MtpDevice:
    """An opened MTP device. All calls are serialised through a global lock."""

    def __init__(self, raw):
        self.raw = raw
        self.lib = _Lib.get().lib
        self._dev = None
        self._closed = False
        _release_ptpcamerad()
        with _LOCK:
            self._dev = self.lib.LIBMTP_Open_Raw_Device_Uncached(byref(raw._raw))
        if not self._dev:
            raise MtpError(
                "Could not open the MTP device. Unlock the phone, choose \"File Transfer\" on the phone, "
                "reconnect the cable, and try again."
            )

    # -- storages --------------------------------------------------------
    def storages(self):
        if self._closed:
            raise MtpError("Device is closed")
        with _LOCK:
            rc = self.lib.LIBMTP_Get_Storage(self._dev, 0)
            if rc != 0:
                raise MtpError("Could not read the device's storage list")
            head = MtpDeviceHead.from_address(self._dev)
            node = head.storage
            result = []
            seen = set()
            while node:
                st = node.contents
                sid = int(st.id)
                if sid not in seen:
                    seen.add(sid)
                    result.append(
                        Storage(
                            sid,
                            _dec(st.StorageDescription).strip(),
                            _dec(st.VolumeIdentifier).strip(),
                            int(st.MaxCapacity),
                            int(st.FreeSpaceInBytes),
                        )
                    )
                node = st.next
            return result

    # -- listing ---------------------------------------------------------
    def _fetch_files(self, storage_id, folder_id):
        with _LOCK:
            head = self.lib.LIBMTP_Get_Files_And_Folders(self._dev, storage_id, folder_id)
            if not head:
                return []
            out = []
            node = head
            while node:
                f = node.contents
                out.append(
                    MtpEntry(
                        int(f.item_id),
                        int(f.parent_id),
                        int(f.storage_id),
                        _dec(f.filename),
                        int(f.filesize),
                        float(f.modificationdate or 0),
                        int(f.filetype) == FT_FOLDER,
                    )
                )
                node = f.next
            node = head
            while node:
                nxt = node.contents.next
                self.lib.LIBMTP_destroy_file_t(node)
                node = nxt
            return out

    # -- transfers -------------------------------------------------------
    def download_to(self, item_id, local_path, progress=None, cancel=None):
        cb = None
        if progress or cancel:
            def _cb(sent, total, _data):
                if cancel and cancel():
                    return 1
                if progress:
                    progress(int(sent), int(total))
                return 0

            cb = PROGRESS_CB(_cb)
        fd = os.open(local_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            with _LOCK:
                rc = self.lib.LIBMTP_Get_File_To_File_Descriptor(self._dev, item_id, fd, cb, None)
        finally:
            os.close(fd)
        if cancel and cancel():
            raise BackendError("Transfer cancelled")
        if rc != 0:
            raise MtpError("Could not copy the file from the device")

    def upload_from(self, local_path, filename, parent_id, storage_id, progress=None, cancel=None):
        size = os.path.getsize(local_path)
        cb = None
        if progress or cancel:
            def _cb(sent, total, _data):
                if cancel and cancel():
                    return 1
                if progress:
                    progress(int(sent), int(total))
                return 0

            cb = PROGRESS_CB(_cb)
        meta = self.lib.LIBMTP_new_file_t()
        if not meta:
            raise MtpError("Out of memory")
        try:
            meta.contents.filename = filename.encode("utf-8")
            meta.contents.parent_id = parent_id
            meta.contents.storage_id = storage_id
            meta.contents.filesize = size
            meta.contents.modificationdate = int(time.time())
            meta.contents.filetype = FT_UNKNOWN
            fd = os.open(local_path, os.O_RDONLY)
            try:
                with _LOCK:
                    rc = self.lib.LIBMTP_Send_File_From_File_Descriptor(self._dev, fd, meta, cb, None)
            finally:
                os.close(fd)
        finally:
            self.lib.LIBMTP_destroy_file_t(meta)
        if cancel and cancel():
            raise BackendError("Transfer cancelled")
        if rc != 0:
            raise MtpError("Could not copy the file to the device")

    # -- changes ---------------------------------------------------------
    def create_folder(self, name, parent_id, storage_id):
        with _LOCK:
            new_id = self.lib.LIBMTP_Create_Folder(self._dev, name.encode("utf-8"), parent_id, storage_id)
        if not new_id:
            raise MtpError("Could not create the folder on the device")
        return int(new_id)

    def delete_object(self, object_id):
        with _LOCK:
            rc = self.lib.LIBMTP_Delete_Object(self._dev, object_id)
        if rc != 0:
            raise MtpError("Could not delete the item on the device")

    def rename_object(self, object_id, new_name):
        with _LOCK:
            meta = self.lib.LIBMTP_Get_Filemetadata(self._dev, object_id)
            if not meta:
                raise MtpError("Could not read the item's details")
            try:
                rc = self.lib.LIBMTP_Set_File_Name(self._dev, meta, new_name.encode("utf-8"))
            finally:
                self.lib.LIBMTP_destroy_file_t(meta)
        if rc != 0:
            raise MtpError("Could not rename the item")

    def close(self):
        if self._closed:
            return
        self._closed = True
        with _LOCK:
            try:
                self.lib.LIBMTP_Release_Device(self._dev)
            except Exception:
                pass
        self._dev = None


class MtpBackend(Backend):
    """A Backend over one storage of an MTP device."""

    def __init__(self, device, storage, label=None, cache_ttl=4.0):
        self.device = device
        self.storage = storage
        self.storage_id = storage.id
        self.label = label or storage.label
        self.cache_ttl = cache_ttl
        self._lock = threading.Lock()
        self._cache = {}
        self._cache_dir = tempfile.mkdtemp(prefix="mtp-", dir=paths.tmp_dir())

    # -- helpers ---------------------------------------------------------
    def _list_folder(self, folder_id):
        now = time.time()
        with self._lock:
            cached = self._cache.get(folder_id)
            if cached and now - cached[0] < self.cache_ttl:
                return list(cached[1])
        entries = self.device._fetch_files(self.storage_id, folder_id)
        entries.sort(key=lambda e: (not e.is_dir, e.name.lower()))
        with self._lock:
            self._cache[folder_id] = (now, list(entries))
        return entries

    def _invalidate(self):
        with self._lock:
            self._cache.clear()

    def _resolve(self, rel):
        """Return (folder_id, MtpEntry or None) for a relative path."""
        rel = norm_rel(rel)
        entry = None
        folder_id = 0
        if not rel:
            return 0, None
        for seg in rel.split("/"):
            found = None
            for candidate in self._list_folder(folder_id):
                if candidate.name == seg:
                    found = candidate
                    break
            if found is None:
                raise NotFound("Not found: %s" % rel)
            if not found.is_dir:
                raise NotADirectory("Not a folder: %s" % rel)
            folder_id = found.item_id
            entry = found
        return folder_id, entry

    def _resolve_parent(self, rel):
        rel = norm_rel(rel)
        if not rel:
            raise BackendError("Invalid path")
        parent = parent_rel(rel)
        name = base_name(rel)
        folder_id, _entry = self._resolve(parent)
        return folder_id, name

    def _ensure_cached(self, rel, entry):
        key = "%d-%d-%d" % (entry.item_id, entry.size, int(entry.mtime))
        path = os.path.join(self._cache_dir, key)
        if os.path.exists(path):
            return path
        tmp = path + ".part-%d" % threading.get_ident()
        try:
            self.device.download_to(entry.item_id, tmp)
            os.replace(tmp, path)
        finally:
            if os.path.exists(tmp):
                try:
                    os.unlink(tmp)
                except OSError:
                    pass
        # Keep only the most recently read file in the MTP cache.
        with self._lock:
            for name in os.listdir(self._cache_dir):
                full = os.path.join(self._cache_dir, name)
                if full != path and not name.startswith(os.path.basename(path) + ".part-"):
                    try:
                        os.unlink(full)
                    except OSError:
                        pass
        return path

    # -- Backend interface ----------------------------------------------
    def list(self, rel):
        rel = norm_rel(rel)
        folder_id, entry = self._resolve(rel)
        if entry is not None and not entry.is_dir:
            raise NotADirectory("Not a folder: %s" % rel)
        return [Entry(e.name, e.is_dir, e.size, e.mtime) for e in self._list_folder(folder_id)]

    def stat(self, rel):
        rel = norm_rel(rel)
        folder_id, entry = self._resolve(rel)
        if entry is None:
            return Entry(self.label, True, 0, 0)
        return Entry(entry.name, entry.is_dir, entry.size, entry.mtime)

    def free(self):
        return (self.storage.total, self.storage.free)

    def stream(self, rel, start=0, length=None, cancel=None):
        rel = norm_rel(rel)
        folder_id, entry = self._resolve(rel)
        if entry is None or entry.is_dir:
            raise BackendError("Cannot read a folder")
        path = self._ensure_cached(rel, entry)
        start = int(start or 0)
        remaining = None if length is None else int(length)
        with open(path, "rb") as fh:
            if start:
                fh.seek(start)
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

    def download(self, rel, local_path, progress=None, cancel=None):
        rel = norm_rel(rel)
        _folder_id, entry = self._resolve(rel)
        if entry is None or entry.is_dir:
            raise BackendError("Cannot download a folder")
        self.device.download_to(entry.item_id, local_path, progress, cancel)
        return local_path

    def upload(self, local_path, rel, progress=None, cancel=None):
        rel = norm_rel(rel)
        folder_id, name = self._resolve_parent(rel)
        # Replace an existing item with the same name.
        for existing in self._list_folder(folder_id):
            if existing.name == name:
                if existing.is_dir:
                    raise BackendError("A folder with that name exists")
                self.device.delete_object(existing.item_id)
                break
        self.device.upload_from(local_path, name, folder_id, self.storage_id, progress, cancel)
        self._invalidate()

    def mkdir(self, rel):
        rel = norm_rel(rel)
        if not rel:
            raise AlreadyExists("Folder exists")
        folder_id, name = self._resolve_parent(rel)
        for existing in self._list_folder(folder_id):
            if existing.name == name:
                raise AlreadyExists("Already exists: %s" % rel)
        self.device.create_folder(name, folder_id, self.storage_id)
        self._invalidate()

    def _delete_entry(self, entry):
        if entry.is_dir:
            for child in self._list_folder(entry.item_id):
                self._delete_entry(child)
        self.device.delete_object(entry.item_id)

    def delete(self, rel):
        rel = norm_rel(rel)
        if not rel:
            raise BackendError("Refusing to delete the volume root")
        folder_id, entry = self._resolve(rel)
        if entry is None:
            raise NotFound("Not found: %s" % rel)
        self._delete_entry(entry)
        self._invalidate()

    def move(self, src, dst):
        src, dst = norm_rel(src), norm_rel(dst)
        if not src or not dst:
            raise BackendError("Invalid move")
        src_folder, src_entry = self._resolve(src)
        dst_folder, dst_name = self._resolve_parent(dst)
        if src_folder == dst_folder:
            self.device.rename_object(src_entry.item_id, dst_name)
            self._invalidate()
            return
        super().move(src, dst)

    def close(self):
        try:
            self.device.close()
        finally:
            shutil.rmtree(self._cache_dir, ignore_errors=True)
