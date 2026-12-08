"""Read infrastructure APs and their measured RSSI from Windows Native Wi-Fi."""

import ctypes as c
from ctypes import wintypes as w
from dataclasses import dataclass
import threading
import time
import uuid


@dataclass(frozen=True)
class AccessPoint:
    ssid: str
    bssid: str
    rssi_dbm: int | None


class Ssid(c.Structure):
    _fields_ = [("length", w.ULONG), ("data", c.c_ubyte * 32)]


class ConnectionAttributes(c.Structure):
    # Prefix through the BSSID in WLAN_CONNECTION_ATTRIBUTES.
    _fields_ = [("state", c.c_int), ("mode", c.c_int), ("profile", w.WCHAR * 256),
                ("ssid", Ssid), ("bss_type", c.c_int), ("mac", c.c_ubyte * 6)]


class RateSet(c.Structure):
    _fields_ = [("length", w.ULONG), ("rates", w.USHORT * 126)]


class BssEntry(c.Structure):
    _fields_ = [
        ("ssid", Ssid), ("phy_id", w.ULONG), ("mac", c.c_ubyte * 6),
        ("bss_type", c.c_int), ("phy_type", c.c_int), ("rssi", w.LONG),
        ("link_quality", w.ULONG), ("in_reg_domain", c.c_ubyte),
        ("beacon_period", w.USHORT), ("timestamp", c.c_uint64),
        ("host_timestamp", c.c_uint64), ("capabilities", w.USHORT),
        ("center_frequency", w.ULONG), ("rate_set", RateSet),
        ("ie_offset", w.ULONG), ("ie_size", w.ULONG),
    ]


class BssList(c.Structure):
    _fields_ = [("size", w.DWORD), ("count", w.DWORD), ("entries", BssEntry * 1)]


class InterfaceInfo(c.Structure):
    _fields_ = [("guid", c.c_ubyte * 16), ("description", w.WCHAR * 256),
                ("state", c.c_int)]


class InterfaceList(c.Structure):
    _fields_ = [("count", w.DWORD), ("index", w.DWORD), ("interfaces", InterfaceInfo * 1)]


class Notification(c.Structure):
    _fields_ = [("source", w.DWORD), ("code", w.DWORD), ("guid", c.c_ubyte * 16),
                ("size", w.DWORD), ("data", c.c_void_p)]


ACM = 8
SCAN_COMPLETE = 7
SCAN_FAILED = 8
INFRASTRUCTURE = 1
FILETIME_EPOCH = 116444736000000000
CURRENT_CONNECTION = 7
CONNECTED_RSSI = 0x10000102
CONNECTED = 1
MAX_SAMPLE_AGE_SECONDS = 30


def checked(code, operation):
    if code == 5:
        raise OSError(f"{operation}: access denied. In Windows Location settings, "
                      "enable Location services and desktop app access, then allow the prompt.")
    if code:
        raise OSError(f"{operation}: {c.FormatError(code).strip()} (Windows code {code})")


def bind_api():
    api = c.WinDLL("wlanapi")
    callback_type = c.WINFUNCTYPE(None, c.POINTER(Notification), c.c_void_p)
    signatures = {
        "WlanOpenHandle": (w.DWORD, [w.DWORD, c.c_void_p, c.POINTER(w.DWORD), c.POINTER(w.HANDLE)]),
        "WlanCloseHandle": (w.DWORD, [w.HANDLE, c.c_void_p]),
        "WlanEnumInterfaces": (w.DWORD, [w.HANDLE, c.c_void_p, c.POINTER(c.c_void_p)]),
        "WlanRegisterNotification": (w.DWORD, [w.HANDLE, w.DWORD, w.BOOL, callback_type,
                                                c.c_void_p, c.c_void_p, c.POINTER(w.DWORD)]),
        "WlanScan": (w.DWORD, [w.HANDLE, c.c_void_p, c.c_void_p, c.c_void_p, c.c_void_p]),
        "WlanGetNetworkBssList": (w.DWORD, [w.HANDLE, c.c_void_p, c.c_void_p, c.c_int, w.BOOL,
                                            c.c_void_p, c.POINTER(c.c_void_p)]),
        "WlanQueryInterface": (w.DWORD, [w.HANDLE, c.c_void_p, c.c_int, c.c_void_p,
                                        c.POINTER(w.DWORD), c.POINTER(c.c_void_p), c.c_void_p]),
        "WlanFreeMemory": (None, [c.c_void_p]),
    }
    for name, (result, args) in signatures.items():
        function = getattr(api, name)
        function.restype, function.argtypes = result, args
    return api, callback_type


def interfaces(api, handle):
    pointer = c.c_void_p()
    checked(api.WlanEnumInterfaces(handle, None, c.byref(pointer)), "Listing Wi-Fi interfaces")
    try:
        header = InterfaceList.from_address(pointer.value)
        entries = (InterfaceInfo * header.count).from_address(
            pointer.value + InterfaceList.interfaces.offset)
        return [(bytes(entry.guid), entry.description) for entry in entries]
    finally:
        api.WlanFreeMemory(pointer)


def access_point(ssid, mac, rssi):
    raw_name = bytes(ssid.data[:ssid.length])
    name = raw_name.decode("utf-8", errors="replace")
    name = "".join(char if char.isprintable() else "\ufffd" for char in name)
    if not raw_name.strip(b"\x00"):
        name = "Hidden SSID"
    return AccessPoint(name, bytes(mac).hex(":"), rssi if rssi is not None and -127 <= rssi < 0 else None)


def query_interface(api, handle, guid, opcode, result_type):
    size, pointer = w.DWORD(), c.c_void_p()
    if api.WlanQueryInterface(handle, guid, opcode, None, c.byref(size), c.byref(pointer), None):
        return None
    try:
        if pointer.value and size.value >= c.sizeof(result_type):
            return result_type.from_buffer_copy(c.string_at(pointer, c.sizeof(result_type)))
        return None
    finally:
        api.WlanFreeMemory(pointer)


def connected_ap(api, handle, guid):
    connection = query_interface(api, handle, guid, CURRENT_CONNECTION, ConnectionAttributes)
    if connection is None or connection.state != CONNECTED or connection.bss_type != INFRASTRUCTURE:
        return None
    signal = query_interface(api, handle, guid, CONNECTED_RSSI, w.LONG)
    if signal is not None:
        # The adapter could roam to another BSSID while we query its RSSI.
        confirmed = query_interface(api, handle, guid, CURRENT_CONNECTION, ConnectionAttributes)
        if confirmed is None or confirmed.state != CONNECTED or bytes(confirmed.mac) != bytes(connection.mac):
            return None
    return access_point(connection.ssid, connection.mac, signal.value if signal is not None else None)


def read_bss(api, handle, guid):
    pointer = c.c_void_p()
    checked(api.WlanGetNetworkBssList(handle, guid, None, INFRASTRUCTURE, False, None,
                                     c.byref(pointer)), "Reading AP measurements")
    try:
        header = BssList.from_address(pointer.value)
        offset = BssList.entries.offset
        if offset + header.count * c.sizeof(BssEntry) > header.size:
            raise OSError("Windows returned an incomplete AP measurement list.")
        entries = (BssEntry * header.count).from_address(pointer.value + offset)
        cutoff = FILETIME_EPOCH + time.time_ns() // 100 - MAX_SAMPLE_AGE_SECONDS * 10_000_000
        points = []
        for entry in entries:
            if entry.bss_type != INFRASTRUCTURE:
                continue
            stale = 0 < entry.host_timestamp < cutoff
            points.append(access_point(entry.ssid, entry.mac, None if stale else entry.rssi))
        return points
    finally:
        api.WlanFreeMemory(pointer)


def scan():
    api, callback_type = bind_api()
    handle, version = w.HANDLE(), w.DWORD()
    finished = threading.Event()
    active_guid = None
    scan_code = None

    @callback_type
    def notify(pointer, _context):
        nonlocal scan_code
        data = pointer.contents
        if (data.source == ACM and data.code in (SCAN_COMPLETE, SCAN_FAILED)
                and bytes(data.guid) == active_guid):
            scan_code = data.code
            finished.set()

    checked(api.WlanOpenHandle(2, None, c.byref(version), c.byref(handle)), "Opening Windows Wi-Fi")
    try:
        adapters = interfaces(api, handle)
        if not adapters:
            raise OSError("No Wi-Fi interface found. Enable a Windows Wi-Fi adapter.")
        checked(api.WlanRegisterNotification(handle, ACM, False, notify, None, None, None),
                "Registering for Wi-Fi scan completion")
        points = {}
        connections = []
        errors = []
        for adapter, description in adapters:
            guid = (c.c_ubyte * 16).from_buffer_copy(adapter)
            active_guid, scan_code = adapter, None
            finished.clear()
            try:
                checked(api.WlanScan(handle, guid, None, None, None), "Starting Wi-Fi scan")
                finished.wait(4)
                if scan_code == SCAN_FAILED:
                    raise OSError("Wi-Fi scan failed. Check that Wi-Fi and the adapter radio are on.")
                observed = read_bss(api, handle, guid)
            except OSError as error:
                errors.append(f"{description or uuid.UUID(bytes_le=adapter)}: {error}")
                observed = []
            connected = connected_ap(api, handle, guid)
            if connected is not None:
                connections.append(connected)
            for point in observed:
                existing = points.get(point.bssid)
                if existing is None or (point.rssi_dbm is not None and
                        (existing.rssi_dbm is None or point.rssi_dbm > existing.rssi_dbm)):
                    points[point.bssid] = point
        for point in connections:
            if point.rssi_dbm is not None or point.bssid not in points:
                points[point.bssid] = point
        if not points and len(errors) == len(adapters):
            raise OSError("; ".join(errors))
        return list(points.values())
    finally:
        api.WlanCloseHandle(handle, None)
