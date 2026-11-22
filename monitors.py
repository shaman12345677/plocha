"""Načtení monitoru a přepnutí vstupu přes DDC/CI (VCP 0x60)."""

from __future__ import annotations

import platform
import sys
import time
from dataclasses import dataclass


@dataclass(frozen=True)
class InputSource:
    code: int
    name: str
    active: bool


@dataclass(frozen=True)
class MonitorInfo:
    key: str
    name: str
    builtin: bool
    inputs: tuple[InputSource, ...]
    note: str = ""
    listed: bool = False


_INPUT_NAMES = {
    0x01: "VGA",
    0x02: "VGA 2",
    0x03: "DVI 1",
    0x04: "DVI 2",
    0x0F: "DP 1",
    0x10: "DP 2",
    0x11: "HDMI 1",
    0x12: "HDMI 2",
    0x13: "HDMI 3",
    0x14: "USB-C",
    0x15: "USB-C 2",
    0x16: "DP 3",
    0x17: "HDMI 4",
}

_VCP_INPUT = 0x60


def input_name(code: int) -> str:
    return _INPUT_NAMES.get(code, f"Vstup {code:02X}")


def is_input_code(code: int) -> bool:
    return code in _INPUT_NAMES


def input_codes(capabilities: str) -> list[int]:
    """Z řetězce schopností vytáhne hodnoty VCP 0x60, tedy podporované vstupy."""
    text = capabilities.lower()
    token = f"{_VCP_INPUT:02x}("
    start = 0
    while True:
        pos = text.find(token, start)
        if pos < 0:
            return []
        if pos > 0 and text[pos - 1] in "0123456789abcdef":
            start = pos + 1
            continue
        depth = 0
        body: list[str] = []
        for char in text[pos + len(token) - 1 :]:
            if char == "(":
                depth += 1
            elif char == ")":
                depth -= 1
                if depth == 0:
                    break
            elif depth == 1:
                body.append(char)
        codes: list[int] = []
        for part in "".join(body).replace("(", " ").replace(")", " ").split():
            try:
                code = int(part, 16)
            except ValueError:
                continue
            if is_input_code(code) and code not in codes:
                codes.append(code)
        return codes


def load() -> list[MonitorInfo]:
    if sys.platform == "win32":
        return _load_windows()
    if sys.platform == "darwin":
        return _load_mac()
    return []


def set_input(key: str, code: int) -> bool:
    """Přepne VCP 0x60. AOC často potřebuje opakovaný zápis + chvíli na usazení."""
    try:
        ok = False
        if sys.platform == "win32":
            ok = _set_windows(key, code)
        elif sys.platform == "darwin":
            ok = _set_mac(key, code)
        if not ok:
            return False
        # Některé monitory první zápis „spolkne“ — pošli ještě 2×.
        for _ in range(2):
            time.sleep(0.18)
            if sys.platform == "win32":
                _set_windows(key, code)
            elif sys.platform == "darwin":
                _set_mac(key, code)
        # HDMI přepnutí u ultrawide trvá i 1–2 s.
        time.sleep(0.35)
        return True
    except Exception:
        return False


def _checksum(seed: int, data: bytes) -> int:
    value = seed & 0xFF
    for byte in data:
        value ^= byte
    return value


def _sources(codes: list[int], current: int | None) -> tuple[InputSource, ...]:
    ordered: list[int] = []
    for code in codes:
        if code not in ordered and is_input_code(code):
            ordered.append(code)
    if not ordered and current is not None and is_input_code(current):
        ordered.append(current)
    return tuple(
        InputSource(code, input_name(code), code == current) for code in ordered
    )


# --- macOS -----------------------------------------------------------------

class _Display:
    def __init__(self, display_id: int, builtin: bool, vendor: int, model: int, serial: int, name: str):
        self.display_id = display_id
        self.builtin = builtin
        self.vendor = vendor
        self.model = model
        self.serial = serial
        self.name = name

    @property
    def key(self) -> str:
        return f"mac:{self.vendor:08x}:{self.model:08x}:{self.serial:08x}:{self.display_id:08x}"


def _framework(path: str):
    import ctypes

    return ctypes.cdll.LoadLibrary(path)


def _iokit():
    import ctypes

    lib = _framework("/System/Library/Frameworks/IOKit.framework/IOKit")
    lib.IOServiceMatching.argtypes = [ctypes.c_char_p]
    lib.IOServiceMatching.restype = ctypes.c_void_p
    lib.IOServiceGetMatchingServices.argtypes = [ctypes.c_uint32, ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32)]
    lib.IOServiceGetMatchingServices.restype = ctypes.c_int
    lib.IOIteratorNext.argtypes = [ctypes.c_uint32]
    lib.IOIteratorNext.restype = ctypes.c_uint32
    lib.IOObjectRelease.argtypes = [ctypes.c_uint32]
    lib.IOObjectRelease.restype = ctypes.c_int
    lib.IORegistryEntryCreateCFProperty.argtypes = [
        ctypes.c_uint32,
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_uint32,
    ]
    lib.IORegistryEntryCreateCFProperty.restype = ctypes.c_void_p
    lib.IORegistryEntryGetParentEntry.argtypes = [ctypes.c_uint32, ctypes.c_char_p, ctypes.POINTER(ctypes.c_uint32)]
    lib.IORegistryEntryGetParentEntry.restype = ctypes.c_int
    lib.IODisplayCreateInfoDictionary.argtypes = [ctypes.c_uint32, ctypes.c_uint32]
    lib.IODisplayCreateInfoDictionary.restype = ctypes.c_void_p
    lib.IOAVServiceCreateWithService.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
    lib.IOAVServiceCreateWithService.restype = ctypes.c_void_p
    lib.IOAVServiceWriteI2C.argtypes = [
        ctypes.c_void_p,
        ctypes.c_uint32,
        ctypes.c_uint32,
        ctypes.c_void_p,
        ctypes.c_uint32,
    ]
    lib.IOAVServiceWriteI2C.restype = ctypes.c_int
    lib.IOAVServiceReadI2C.argtypes = [
        ctypes.c_void_p,
        ctypes.c_uint32,
        ctypes.c_uint32,
        ctypes.c_void_p,
        ctypes.c_uint32,
    ]
    lib.IOAVServiceReadI2C.restype = ctypes.c_int
    return lib


def _cf():
    import ctypes

    lib = _framework("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")
    lib.CFRelease.argtypes = [ctypes.c_void_p]
    lib.CFRelease.restype = None
    lib.CFStringCreateWithCString.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_uint32]
    lib.CFStringCreateWithCString.restype = ctypes.c_void_p
    lib.CFStringGetCString.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_long, ctypes.c_uint32]
    lib.CFStringGetCString.restype = ctypes.c_bool
    lib.CFGetTypeID.argtypes = [ctypes.c_void_p]
    lib.CFGetTypeID.restype = ctypes.c_ulong
    lib.CFStringGetTypeID.argtypes = []
    lib.CFStringGetTypeID.restype = ctypes.c_ulong
    lib.CFDataGetTypeID.argtypes = []
    lib.CFDataGetTypeID.restype = ctypes.c_ulong
    lib.CFDictionaryGetTypeID.argtypes = []
    lib.CFDictionaryGetTypeID.restype = ctypes.c_ulong
    lib.CFDataGetLength.argtypes = [ctypes.c_void_p]
    lib.CFDataGetLength.restype = ctypes.c_long
    lib.CFDataGetBytePtr.argtypes = [ctypes.c_void_p]
    lib.CFDataGetBytePtr.restype = ctypes.c_void_p
    lib.CFDictionaryGetCount.argtypes = [ctypes.c_void_p]
    lib.CFDictionaryGetCount.restype = ctypes.c_long
    lib.CFDictionaryGetKeysAndValues.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p]
    lib.CFDictionaryGetKeysAndValues.restype = None
    lib.CFDictionaryGetValue.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    lib.CFDictionaryGetValue.restype = ctypes.c_void_p
    return lib


def _cg():
    import ctypes

    lib = _framework("/System/Library/Frameworks/CoreGraphics.framework/CoreGraphics")
    lib.CGGetOnlineDisplayList.argtypes = [ctypes.c_uint32, ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32)]
    lib.CGGetOnlineDisplayList.restype = ctypes.c_int32
    lib.CGDisplayIsBuiltin.argtypes = [ctypes.c_uint32]
    lib.CGDisplayIsBuiltin.restype = ctypes.c_int
    lib.CGDisplayVendorNumber.argtypes = [ctypes.c_uint32]
    lib.CGDisplayVendorNumber.restype = ctypes.c_uint32
    lib.CGDisplayModelNumber.argtypes = [ctypes.c_uint32]
    lib.CGDisplayModelNumber.restype = ctypes.c_uint32
    lib.CGDisplaySerialNumber.argtypes = [ctypes.c_uint32]
    lib.CGDisplaySerialNumber.restype = ctypes.c_uint32
    return lib


def _cfstring(value) -> str | None:
    import ctypes

    if not value:
        return None
    cf = _cf()
    if cf.CFGetTypeID(value) != cf.CFStringGetTypeID():
        return None
    buf = ctypes.create_string_buffer(512)
    if not cf.CFStringGetCString(value, buf, len(buf), 0x08000100):
        return None
    text = buf.value.decode("utf-8", "ignore").strip()
    return text or None


def _cfdata(value) -> bytes | None:
    import ctypes

    if not value:
        return None
    cf = _cf()
    if cf.CFGetTypeID(value) != cf.CFDataGetTypeID():
        return None
    length = cf.CFDataGetLength(value)
    if length <= 0 or length > 2048:
        return None
    pointer = cf.CFDataGetBytePtr(value)
    if not pointer:
        return None
    return ctypes.string_at(pointer, length)


def _make_cfstring(text: str):
    return _cf().CFStringCreateWithCString(None, text.encode(), 0x08000100)


def _property(entry: int, key: str):
    cfkey = _make_cfstring(key)
    if not cfkey:
        return None
    try:
        return _iokit().IORegistryEntryCreateCFProperty(entry, cfkey, None, 0)
    finally:
        _cf().CFRelease(cfkey)


def _edid_name(data: bytes) -> str:
    if len(data) < 128 or data[:8] != bytes([0x00, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0x00]):
        return ""
    for offset in (54, 72, 90, 108):
        if data[offset] == 0 and data[offset + 1] == 0 and data[offset + 3] == 0xFC:
            raw = data[offset + 5 : offset + 18]
            text = raw.split(b"\n", 1)[0].split(b"\x00", 1)[0]
            name = text.decode("ascii", "ignore").strip()
            if name:
                return name
    return ""


def _edid_ids(data: bytes) -> tuple[int, int] | None:
    if len(data) < 12:
        return None
    vendor = (data[8] << 8) | data[9]
    model = data[10] | (data[11] << 8)
    return vendor, model


def _dictionary_name(service: int) -> str:
    import ctypes

    key = _make_cfstring("DisplayProductName")
    if not key:
        return ""
    info = _iokit().IODisplayCreateInfoDictionary(service, 0x00000200)
    if not info:
        _cf().CFRelease(key)
        return ""
    cf = _cf()
    try:
        product = cf.CFDictionaryGetValue(info, key)
        if not product or cf.CFGetTypeID(product) != cf.CFDictionaryGetTypeID():
            return ""
        count = cf.CFDictionaryGetCount(product)
        if count <= 0:
            return ""
        values = (ctypes.c_void_p * count)()
        cf.CFDictionaryGetKeysAndValues(product, None, values)
        for value in values:
            text = _cfstring(value)
            if text:
                return text
        return ""
    finally:
        cf.CFRelease(key)
        cf.CFRelease(info)


def _names_by_id() -> dict[tuple[int, int], str]:
    import ctypes

    names: dict[tuple[int, int], str] = {}
    matching = _iokit().IOServiceMatching(b"IODisplayConnect")
    iterator = ctypes.c_uint32()
    if _iokit().IOServiceGetMatchingServices(0, matching, ctypes.byref(iterator)) != 0:
        return names
    try:
        while True:
            entry = _iokit().IOIteratorNext(iterator)
            if not entry:
                break
            try:
                data_ref = _property(entry, "IODisplayEDID")
                data = _cfdata(data_ref) if data_ref else None
                if data_ref:
                    _cf().CFRelease(data_ref)
                name = _edid_name(data) if data else ""
                if not name:
                    name = _dictionary_name(entry)
                ids = _edid_ids(data) if data else None
                if name and ids:
                    names[ids] = name
            finally:
                _iokit().IOObjectRelease(entry)
    finally:
        _iokit().IOObjectRelease(iterator)
    return names


def _profiler_names() -> dict[tuple[int, int], str]:
    import json
    import subprocess

    try:
        raw = subprocess.check_output(
            ["system_profiler", "SPDisplaysDataType", "-json"],
            timeout=8,
        )
        data = json.loads(raw)
    except (OSError, subprocess.SubprocessError, json.JSONDecodeError, ValueError):
        return {}
    names: dict[tuple[int, int], str] = {}
    for gpu in data.get("SPDisplaysDataType") or []:
        for screen in gpu.get("spdisplays_ndrvs") or []:
            vendor = screen.get("_spdisplays_display-vendor-id")
            model = screen.get("_spdisplays_display-product-id")
            name = (screen.get("_name") or "").strip()
            if not vendor or not model or not name:
                continue
            try:
                names[(int(str(vendor), 16), int(str(model), 16))] = name
            except ValueError:
                continue
    return names


def _cg_displays() -> list[_Display]:
    import ctypes

    cg = _cg()
    count = ctypes.c_uint32(0)
    cg.CGGetOnlineDisplayList(0, None, ctypes.byref(count))
    if count.value == 0:
        return []
    ids = (ctypes.c_uint32 * count.value)()
    total = ctypes.c_uint32(0)
    if cg.CGGetOnlineDisplayList(count.value, ids, ctypes.byref(total)) != 0:
        return []
    names = _names_by_id()
    names.update(_profiler_names())
    displays: list[_Display] = []
    for index in range(total.value):
        display_id = int(ids[index])
        vendor = int(cg.CGDisplayVendorNumber(display_id))
        model = int(cg.CGDisplayModelNumber(display_id))
        builtin = bool(cg.CGDisplayIsBuiltin(display_id))
        name = names.get((vendor, model)) or names.get((vendor & 0xFFFF, model & 0xFFFF))
        if not name:
            name = "Vestavěný displej" if builtin else "Monitor"
        displays.append(
            _Display(
                display_id,
                builtin,
                vendor,
                model,
                int(cg.CGDisplaySerialNumber(display_id)),
                name,
            )
        )
    return displays


def _arm_services() -> list:
    """Externí DDC kanály. Interní panel Apple Silicon vstupy nemá."""
    import ctypes

    try:
        iokit = _iokit()
        iokit.IOAVServiceCreateWithService
    except AttributeError:
        return []
    matching = iokit.IOServiceMatching(b"DCPAVServiceProxy")
    iterator = ctypes.c_uint32()
    if iokit.IOServiceGetMatchingServices(0, matching, ctypes.byref(iterator)) != 0:
        return []
    services = []
    try:
        while True:
            entry = iokit.IOIteratorNext(iterator)
            if not entry:
                break
            try:
                location_ref = _property(entry, "Location")
                location = _cfstring(location_ref) if location_ref else None
                if location_ref:
                    _cf().CFRelease(location_ref)
                if location not in (None, "External"):
                    continue
                service = iokit.IOAVServiceCreateWithService(None, entry)
                if service:
                    services.append(service)
            finally:
                iokit.IOObjectRelease(entry)
    finally:
        iokit.IOObjectRelease(iterator)
    return services


def _release_services(services: list):
    for service in services:
        _cf().CFRelease(service)


def _arm_write(service, packet: bytes) -> bool:
    import ctypes

    buf = ctypes.create_string_buffer(packet)
    return _iokit().IOAVServiceWriteI2C(service, 0x37, 0x51, buf, len(packet)) == 0


def _arm_read(service, size: int, address: int) -> bytes | None:
    import ctypes

    buf = ctypes.create_string_buffer(size)
    if _iokit().IOAVServiceReadI2C(service, 0x37, address, buf, size) != 0:
        return None
    return buf.raw


def _arm_command(service, payload: bytes, reply_size: int = 0) -> bytes | None:
    packet = payload + bytes([_checksum(0x6E ^ 0x51, payload)])
    for _attempt in range(3):
        if not _arm_write(service, packet):
            time.sleep(0.04)
            continue
        if reply_size <= 0:
            return b""
        time.sleep(0.05)
        for address in (0x51, 0):
            reply = _arm_read(service, reply_size, address)
            if reply:
                return reply
        time.sleep(0.04)
    return None


def _parse_vcp_reply(reply: bytes, code: int) -> tuple[int, int] | None:
    if len(reply) < 11:
        return None
    if reply[0] != 0x6E or reply[2] != 0x02 or reply[3] != 0x00 or reply[4] != code:
        return None
    if _checksum(0x50, reply[:10]) != reply[10]:
        return None
    maximum = (reply[6] << 8) | reply[7]
    current = (reply[8] << 8) | reply[9]
    if maximum <= 0:
        return None
    return current, maximum


def _arm_read_vcp(service, code: int) -> int | None:
    reply = _arm_command(service, bytes([0x82, 0x01, code]), 16)
    if not reply:
        return None
    parsed = _parse_vcp_reply(reply, code)
    if parsed is None:
        return None
    return parsed[0]


def _arm_write_vcp(service, code: int, value: int) -> bool:
    payload = bytes([0x84, 0x03, code, (value >> 8) & 0xFF, value & 0xFF])
    for _attempt in range(5):
        if _arm_command(service, payload) is not None:
            return True
        time.sleep(0.08)
    return False


def _caps_piece(reply: bytes) -> tuple[int, bytes] | None:
    """Z odpovědi DDC vytáhne offset a text schopností.

    Monitor často hlásí delší balík, než se vejde do krátkého čtení.
    Dřív se takový balík celý zahodil a zůstal jen právě aktivní vstup.
    """
    starts: list[int] = []
    if len(reply) >= 6 and reply[0] == 0x6E and reply[2] == 0xE3:
        starts.append(1)
    if len(reply) >= 5 and reply[0] & 0x80 and reply[1] == 0xE3:
        starts.append(0)
    for index in range(len(reply) - 4):
        if reply[index] == 0x6E and reply[index + 2] == 0xE3 and index + 1 not in starts:
            starts.append(index + 1)
            break
    for length_at in starts:
        if length_at + 4 > len(reply) or reply[length_at + 1] != 0xE3:
            continue
        declared = (reply[length_at] & 0x7F) - 3
        if declared <= 0:
            return (reply[length_at + 2] << 8) | reply[length_at + 3], b""
        start = length_at + 4
        available = max(0, len(reply) - start)
        if declared < available:
            available = declared
        data = reply[start : start + min(declared, available, 32)]
        if data.endswith(b"\x00"):
            data = data.split(b"\x00", 1)[0]
        elif b"\x00" in data:
            data = data.split(b"\x00", 1)[0]
        return (reply[length_at + 2] << 8) | reply[length_at + 3], data
    return None


def _collect_capabilities(read_reply) -> str:
    parts: list[bytes] = []
    offset = 0
    for _chunk in range(48):
        piece = None
        for _attempt in range(3):
            reply = read_reply(offset)
            if not reply:
                time.sleep(0.05)
                continue
            piece = _caps_piece(reply)
            if piece is not None:
                break
            time.sleep(0.05)
        if piece is None:
            break
        reply_offset, data = piece
        if not data:
            break
        if parts and reply_offset < offset:
            break
        if reply_offset > offset:
            offset = reply_offset
        parts.append(data)
        nxt = offset + len(data)
        if nxt <= offset or nxt > 4000:
            break
        offset = nxt
    return b"".join(parts).decode("ascii", "ignore")


def _arm_capabilities(service) -> str:
    def read_reply(offset: int) -> bytes | None:
        payload = bytes([0x83, 0xF3, (offset >> 8) & 0xFF, offset & 0xFF])
        packet = payload + bytes([_checksum(0x6E ^ 0x51, payload)])
        if not _arm_write(service, packet):
            return None
        time.sleep(0.06)
        for address in (0x51, 0):
            reply = _arm_read(service, 64, address)
            if reply and _caps_piece(reply) is not None:
                return reply
        return None

    return _collect_capabilities(read_reply)


def _intel_framebuffer(display_id: int) -> int:
    import ctypes

    iokit = _iokit()
    cg = _cg()
    try:
        cg.CGDisplayIOServicePort.argtypes = [ctypes.c_uint32]
        cg.CGDisplayIOServicePort.restype = ctypes.c_uint32
        port = cg.CGDisplayIOServicePort(display_id)
    except AttributeError:
        port = 0
    if port:
        parent = ctypes.c_uint32()
        if iokit.IORegistryEntryGetParentEntry(port, b"IOService", ctypes.byref(parent)) == 0 and parent.value:
            return int(parent.value)
    return 0


def _intel_transact(framebuffer: int, send: bytes, reply_size: int) -> bytes | None:
    import ctypes

    class IOI2CRequest(ctypes.Structure):
        _pack_ = 4
        _fields_ = [
            ("sendTransactionType", ctypes.c_uint32),
            ("replyTransactionType", ctypes.c_uint32),
            ("sendAddress", ctypes.c_uint32),
            ("replyAddress", ctypes.c_uint32),
            ("sendSubAddress", ctypes.c_uint8),
            ("replySubAddress", ctypes.c_uint8),
            ("reservedA", ctypes.c_uint8 * 2),
            ("minReplyDelay", ctypes.c_uint64),
            ("result", ctypes.c_uint32),
            ("commFlags", ctypes.c_uint32),
            ("padA", ctypes.c_uint32),
            ("sendBytes", ctypes.c_uint32),
            ("reservedB", ctypes.c_uint32 * 2),
            ("padB", ctypes.c_uint32),
            ("replyBytes", ctypes.c_uint32),
            ("completion", ctypes.c_void_p),
            ("sendBuffer", ctypes.c_void_p),
            ("replyBuffer", ctypes.c_void_p),
            ("reservedC", ctypes.c_uint32 * 10),
        ]

    iokit = _iokit()
    iokit.IOFBCopyI2CInterfaceForBus.argtypes = [ctypes.c_uint32, ctypes.c_uint32, ctypes.POINTER(ctypes.c_uint32)]
    iokit.IOFBCopyI2CInterfaceForBus.restype = ctypes.c_int
    iokit.IOI2CInterfaceOpen.argtypes = [ctypes.c_uint32, ctypes.c_uint32, ctypes.POINTER(ctypes.c_void_p)]
    iokit.IOI2CInterfaceOpen.restype = ctypes.c_int
    iokit.IOI2CInterfaceClose.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
    iokit.IOI2CInterfaceClose.restype = ctypes.c_int
    iokit.IOI2CSendRequest.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.POINTER(IOI2CRequest)]
    iokit.IOI2CSendRequest.restype = ctypes.c_int

    send_buf = ctypes.create_string_buffer(send)
    reply_buf = ctypes.create_string_buffer(reply_size) if reply_size else None
    for bus in range(8):
        interface = ctypes.c_uint32()
        if iokit.IOFBCopyI2CInterfaceForBus(framebuffer, bus, ctypes.byref(interface)) != 0:
            continue
        connect = ctypes.c_void_p()
        try:
            if iokit.IOI2CInterfaceOpen(interface, 0, ctypes.byref(connect)) != 0 or not connect:
                continue
            request = IOI2CRequest()
            request.sendTransactionType = 1
            request.sendAddress = 0x6E
            request.sendBuffer = ctypes.cast(send_buf, ctypes.c_void_p)
            request.sendBytes = len(send)
            request.minReplyDelay = 50_000_000 if reply_size else 10_000_000
            if reply_buf is not None:
                request.replyAddress = 0x6F
                request.replyTransactionType = 2
                request.replyBuffer = ctypes.cast(reply_buf, ctypes.c_void_p)
                request.replyBytes = reply_size
            if iokit.IOI2CSendRequest(connect, 0, ctypes.byref(request)) == 0 and request.result == 0:
                if reply_buf is None:
                    return b""
                return reply_buf.raw[: request.replyBytes or reply_size]
        finally:
            if connect:
                iokit.IOI2CInterfaceClose(connect, 0)
            iokit.IOObjectRelease(interface)
    return None


def _read_channel(service, kind: str) -> tuple[int | None, list[int]]:
    if kind == "arm":
        current = _arm_read_vcp(service, _VCP_INPUT)
        caps = _arm_capabilities(service)
        return current, input_codes(caps)
    framebuffer = service
    send = bytes([0x51, 0x82, 0x01, _VCP_INPUT])
    send += bytes([_checksum(0x6E, send)])
    reply = _intel_transact(framebuffer, send, 16)
    current = None
    if reply:
        parsed = _parse_vcp_reply(reply, _VCP_INPUT)
        if parsed is not None:
            current = parsed[0]
    def read_reply(offset: int) -> bytes | None:
        payload = bytes([0x51, 0x83, 0xF3, (offset >> 8) & 0xFF, offset & 0xFF])
        packet = payload + bytes([_checksum(0x6E, payload)])
        return _intel_transact(framebuffer, packet, 64)

    return current, input_codes(_collect_capabilities(read_reply))


def _write_channel(service, kind: str, code: int) -> bool:
    if kind == "arm":
        return _arm_write_vcp(service, _VCP_INPUT, code)
    payload = bytes([0x51, 0x84, 0x03, _VCP_INPUT, (code >> 8) & 0xFF, code & 0xFF])
    packet = payload + bytes([_checksum(0x6E, payload)])
    for _attempt in range(3):
        if _intel_transact(service, packet, 0) is not None:
            return True
        time.sleep(0.05)
    return False


def _mac_channels() -> tuple[list[_Display], list[tuple[str, object]]]:
    displays = _cg_displays()
    external = [display for display in displays if not display.builtin]
    channels: list[tuple[str, object]] = []
    if platform.machine() in {"arm64", "aarch64"}:
        services = _arm_services()
        for display, service in zip(external, services):
            channels.append((display.key, ("arm", service)))
        leftover = services[len(external) :]
        _release_services(leftover)
    else:
        for display in external:
            framebuffer = _intel_framebuffer(display.display_id)
            if framebuffer:
                channels.append((display.key, ("intel", framebuffer)))
    return displays, channels


def _close_channel(kind: str, service):
    if kind == "arm":
        _cf().CFRelease(service)
    elif service:
        _iokit().IOObjectRelease(service)


def _load_mac() -> list[MonitorInfo]:
    displays, channels = _mac_channels()
    by_key = {key: service for key, service in channels}
    try:
        monitors: list[MonitorInfo] = []
        for display in displays:
            channel = by_key.get(display.key)
            inputs: tuple[InputSource, ...] = ()
            note = ""
            listed = False
            if display.builtin:
                note = "Bez vstupů"
            elif channel is None:
                note = "Nelze načíst"
            else:
                kind, service = channel
                current, codes = _read_channel(service, kind)
                inputs = _sources(codes, current)
                listed = bool(codes)
                if not inputs:
                    note = "Nelze načíst"
            monitors.append(
                MonitorInfo(display.key, display.name, display.builtin, inputs, note, listed)
            )
        monitors.sort(key=lambda item: (item.builtin or not item.inputs, item.name))
        return monitors
    finally:
        for _key, (kind, service) in channels:
            _close_channel(kind, service)


def _set_mac(key: str, code: int) -> bool:
    _displays, channels = _mac_channels()
    try:
        for channel_key, (kind, service) in channels:
            if channel_key == key:
                return _write_channel(service, kind, code)
        return False
    finally:
        for _key, (kind, service) in channels:
            _close_channel(kind, service)


# --- Windows ---------------------------------------------------------------

def _load_windows() -> list[MonitorInfo]:
    import ctypes

    class PhysicalMonitor(ctypes.Structure):
        _fields_ = [
            ("handle", ctypes.c_void_p),
            ("description", ctypes.c_wchar * 128),
        ]

    user32 = ctypes.WinDLL("user32")
    dxva2 = ctypes.WinDLL("dxva2")
    callback_type = ctypes.WINFUNCTYPE(
        ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_ssize_t
    )
    user32.EnumDisplayMonitors.argtypes = [ctypes.c_void_p, ctypes.c_void_p, callback_type, ctypes.c_ssize_t]
    user32.EnumDisplayMonitors.restype = ctypes.c_int
    dxva2.GetNumberOfPhysicalMonitorsFromHMONITOR.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32)]
    dxva2.GetNumberOfPhysicalMonitorsFromHMONITOR.restype = ctypes.c_int
    dxva2.GetPhysicalMonitorsFromHMONITOR.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_void_p]
    dxva2.GetPhysicalMonitorsFromHMONITOR.restype = ctypes.c_int
    dxva2.CapabilitiesRequestAndCapabilitiesReply.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_uint32]
    dxva2.CapabilitiesRequestAndCapabilitiesReply.restype = ctypes.c_int
    dxva2.GetVCPFeatureAndVCPFeatureReply.argtypes = [
        ctypes.c_void_p,
        ctypes.c_uint8,
        ctypes.POINTER(ctypes.c_uint32),
        ctypes.POINTER(ctypes.c_uint32),
        ctypes.POINTER(ctypes.c_uint32),
    ]
    dxva2.GetVCPFeatureAndVCPFeatureReply.restype = ctypes.c_int
    dxva2.DestroyPhysicalMonitors.argtypes = [ctypes.c_uint32, ctypes.c_void_p]
    dxva2.DestroyPhysicalMonitors.restype = ctypes.c_int

    found: list[tuple[str, str, tuple[InputSource, ...], str]] = []

    def collect(hmon, _hdc, _rect, _data):
        count = ctypes.c_uint32()
        if not dxva2.GetNumberOfPhysicalMonitorsFromHMONITOR(hmon, ctypes.byref(count)) or not count.value:
            return 1
        array = (PhysicalMonitor * count.value)()
        if not dxva2.GetPhysicalMonitorsFromHMONITOR(hmon, count.value, ctypes.cast(array, ctypes.c_void_p)):
            return 1
        try:
            for index, monitor in enumerate(array):
                name = monitor.description.strip() or "Monitor"
                caps = ""
                buffer = ctypes.create_string_buffer(2048)
                if dxva2.CapabilitiesRequestAndCapabilitiesReply(monitor.handle, buffer, len(buffer)):
                    caps = buffer.value.decode("ascii", "ignore")
                current = None
                vcp_type = ctypes.c_uint32()
                value = ctypes.c_uint32()
                maximum = ctypes.c_uint32()
                if dxva2.GetVCPFeatureAndVCPFeatureReply(
                    monitor.handle, _VCP_INPUT, ctypes.byref(vcp_type), ctypes.byref(value), ctypes.byref(maximum)
                ):
                    current = int(value.value)
                codes = input_codes(caps)
                inputs = _sources(codes, current)
                note = "" if inputs else "Bez vstupů"
                key = f"win:{len(found)}:{name}"
                found.append((key, name, inputs, note, bool(codes)))
        finally:
            dxva2.DestroyPhysicalMonitors(count.value, ctypes.cast(array, ctypes.c_void_p))
        return 1

    callback = callback_type(collect)
    user32.EnumDisplayMonitors(None, None, callback, 0)
    return [
        MonitorInfo(key, name, not inputs, inputs, note, listed)
        for key, name, inputs, note, listed in found
    ]


def _set_windows(key: str, code: int) -> bool:
    import ctypes

    class PhysicalMonitor(ctypes.Structure):
        _fields_ = [
            ("handle", ctypes.c_void_p),
            ("description", ctypes.c_wchar * 128),
        ]

    user32 = ctypes.WinDLL("user32")
    dxva2 = ctypes.WinDLL("dxva2")
    callback_type = ctypes.WINFUNCTYPE(
        ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_ssize_t
    )
    user32.EnumDisplayMonitors.argtypes = [ctypes.c_void_p, ctypes.c_void_p, callback_type, ctypes.c_ssize_t]
    user32.EnumDisplayMonitors.restype = ctypes.c_int
    dxva2.GetNumberOfPhysicalMonitorsFromHMONITOR.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32)]
    dxva2.GetNumberOfPhysicalMonitorsFromHMONITOR.restype = ctypes.c_int
    dxva2.GetPhysicalMonitorsFromHMONITOR.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_void_p]
    dxva2.GetPhysicalMonitorsFromHMONITOR.restype = ctypes.c_int
    dxva2.SetVCPFeature.argtypes = [ctypes.c_void_p, ctypes.c_uint8, ctypes.c_uint32]
    dxva2.SetVCPFeature.restype = ctypes.c_int
    dxva2.DestroyPhysicalMonitors.argtypes = [ctypes.c_uint32, ctypes.c_void_p]
    dxva2.DestroyPhysicalMonitors.restype = ctypes.c_int

    switched = False

    def collect(hmon, _hdc, _rect, _data):
        nonlocal switched
        count = ctypes.c_uint32()
        if not dxva2.GetNumberOfPhysicalMonitorsFromHMONITOR(hmon, ctypes.byref(count)) or not count.value:
            return 1
        array = (PhysicalMonitor * count.value)()
        if not dxva2.GetPhysicalMonitorsFromHMONITOR(hmon, count.value, ctypes.cast(array, ctypes.c_void_p)):
            return 1
        try:
            for monitor in array:
                name = monitor.description.strip() or "Monitor"
                candidate = f"win:{_seen[0]}:{name}"
                _seen[0] += 1
                if candidate == key and not switched:
                    switched = bool(dxva2.SetVCPFeature(monitor.handle, _VCP_INPUT, code))
        finally:
            dxva2.DestroyPhysicalMonitors(count.value, ctypes.cast(array, ctypes.c_void_p))
        return 1

    _seen = [0]
    callback = callback_type(collect)
    user32.EnumDisplayMonitors(None, None, callback, 0)
    return switched
