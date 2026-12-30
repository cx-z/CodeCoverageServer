"""Minimal bounded class identity reader; analysis and probe counting remain in T10."""
import struct

from . import MaterialError


def class_identity(raw, details=False, debug=False):
    """Reads this_class and SourceFile from actual bytes, never from index assertions."""
    position = 0
    def read(size):
        nonlocal position
        value = raw[position:position + size]
        if len(value) != size:
            raise ValueError()
        position += size
        return value
    def u2():
        return struct.unpack(">H", read(2))[0]
    def u4():
        return struct.unpack(">I", read(4))[0]
    def attributes():
        values = {}
        for _ in range(u2()):
            name, size = pool[u2()], u4()
            if name in values and name in ('SourceFile','SourceDebugExtension','Code'):
                raise ValueError()
            values[name] = read(size)
        return values
    try:
        if read(4) != b"\xca\xfe\xba\xbe":
            raise ValueError()
        read(4)
        count = u2(); pool = [None] * count; i = 1
        sizes = {3:4, 4:4, 5:8, 6:8, 8:2, 9:4, 10:4, 11:4, 12:4, 15:3, 16:2, 17:4, 18:4, 19:2, 20:2}
        while i < count:
            tag = read(1)[0]
            if tag == 1:
                # ASCII class/source identifiers need no modified-UTF8 decoding.
                pool[i] = read(u2()).decode("utf-8", errors="replace")
            elif tag == 7:
                pool[i] = u2()
            else:
                read(sizes[tag])
            i += 2 if tag in (5, 6) else 1
        flags = u2(); name = pool[pool[u2()]]; read(2)
        read(u2() * 2)
        has_code = False
        for kind in range(2):
            for _ in range(u2()):
                read(6)
                member = attributes()
                if kind == 1 and "Code" in member:
                    has_code = True
        values = attributes()
        source = pool[struct.unpack(">H", values["SourceFile"])[0]] if "SourceFile" in values else None
        if position != len(raw) or not isinstance(name, str):
            raise ValueError()
        if debug:
            return name,source,values.get('SourceDebugExtension',b'').decode('utf-8')
        return (name, source, has_code, flags) if details else (name, source)
    except (ValueError, KeyError, IndexError, TypeError, struct.error):
        raise MaterialError("invalid_android_class", "class bytes have an invalid identity")


def _crc64_table():
    """Build the immutable polynomial table once for concurrent archive validators."""
    table = []
    for value in range(256):
        for _ in range(8):
            value = (value >> 1) ^ (0xd800000000000000 if value & 1 else 0)
        table.append(value)
    return tuple(table)


CRC64_TABLE = _crc64_table()


def jacoco_class_id(raw):
    """Matches locked JaCoCo 0.8.16 CRC64, including its Java 9 class-version rule."""
    if len(raw) > 7 and raw[6:8] == b"\0\x35":
        raw = raw[:7] + b"\x34" + raw[8:]
    result = 0
    for value in raw:
        result = (result >> 8) ^ CRC64_TABLE[(result ^ value) & 255]
    return result
