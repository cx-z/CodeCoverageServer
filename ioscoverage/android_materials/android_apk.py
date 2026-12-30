"""Reads fixed package/version fields from Android binary XML without SDK tools."""
import struct
from . import MaterialError


def package_identity(raw):
    """Decodes bounded string and start-element chunks from AndroidManifest.xml."""
    def u16(offset):
        return struct.unpack_from("<H", raw, offset)[0]
    def u32(offset):
        return struct.unpack_from("<I", raw, offset)[0]
    try:
        if u16(0) != 3 or u32(4) != len(raw):
            raise ValueError()
        strings = []; offset = u16(2); result = {}; manifests = 0
        if offset != 8:
            raise ValueError()
        while offset < len(raw):
            kind, header, size = u16(offset), u16(offset + 2), u32(offset + 4)
            if header < 8 or size < header or offset + size > len(raw):
                raise ValueError()
            if kind == 1:
                count, flags, start = u32(offset + 8), u32(offset + 16), u32(offset + 20)
                if count > 100000 or header + count * 4 > size:
                    raise ValueError()
                def length(pos, utf8):
                    if utf8:
                        value = raw[pos]; pos += 1
                        if value & 128:
                            value = ((value & 127) << 8) | raw[pos]; pos += 1
                    else:
                        value = u16(pos); pos += 2
                        if value & 32768:
                            value = ((value & 32767) << 16) | u16(pos); pos += 2
                    return value, pos
                for i in range(count):
                    pos = offset + start + u32(offset + header + i * 4)
                    length1, pos = length(pos, bool(flags & 256))
                    if flags & 256:
                        count_bytes, pos = length(pos, True)
                    else:
                        count_bytes = length1 * 2
                    if pos + count_bytes > offset + size:
                        raise ValueError()
                    strings.append(raw[pos:pos + count_bytes].decode("utf-8" if flags & 256 else "utf-16le"))
            elif kind == 0x102:
                name = strings[u32(offset + 20)]
                attribute_start, attribute_size, count = u16(offset + 24), u16(offset + 26), u16(offset + 28)
                if attribute_size < 20:
                    raise ValueError()
                if name == "manifest":
                    manifests += 1
                    if manifests != 1:
                        raise ValueError()
                    for i in range(count):
                        pos = offset + 16 + attribute_start + i * attribute_size
                        if pos + attribute_size > offset + size:
                            raise ValueError()
                        attr = strings[u32(pos + 4)]
                        value_type, value = raw[pos + 15], u32(pos + 16)
                        if attr in ("package", "versionName", "versionCode"):
                            namespace_index = u32(pos)
                            namespace = None if namespace_index == 0xffffffff else strings[namespace_index]
                            expected_namespace = None if attr == "package" else "http://schemas.android.com/apk/res/android"
                            if attr in result or namespace != expected_namespace or (attr in ("package", "versionName") and value_type != 3) or (attr == "versionCode" and value_type not in (16,17)):
                                raise ValueError()
                            result[attr] = strings[value] if value_type == 3 else value
            offset += size
        if set(result) != {"package", "versionName", "versionCode"}:
            raise ValueError()
        return result
    except (ValueError, IndexError, struct.error, UnicodeError):
        raise MaterialError("invalid_android_apk", "APK package metadata is invalid")
