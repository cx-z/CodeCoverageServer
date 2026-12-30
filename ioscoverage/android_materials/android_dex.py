"""Bounded DEX class inventory reader used to reject mismatched APK archives."""
import hashlib
import struct
import zlib
from . import MaterialError
from .android_probe import probe_binding


def defined_classes(raw, details=False):
    """Checks the DEX envelope and resolves class_def descriptors without Java analysis."""
    def u32(offset):
        return struct.unpack_from("<I", raw, offset)[0]
    def table(count, offset, width):
        if count > 1000000 or offset < 0 or offset + count * width > len(raw):
            raise ValueError()
    try:
        if raw[:8] not in (b"dex\n035\0", b"dex\n037\0", b"dex\n038\0", b"dex\n039\0", b"dex\n040\0") or u32(32) != len(raw) or u32(36) != 112 or u32(40) != 0x12345678:
            raise ValueError()
        if raw[12:32] != hashlib.sha1(raw[32:]).digest() or u32(8) != zlib.adler32(raw[12:]) & 0xffffffff:
            raise ValueError()
        sc, so, tc, to = u32(56), u32(60), u32(64), u32(68)
        cc, co = u32(96), u32(100)
        table(sc, so, 4); table(tc, to, 4); table(cc, co, 32)
        def uleb(pos):
            value = 0
            for shift in range(0, 35, 7):
                b = raw[pos]; pos += 1; value |= (b & 127) << shift
                if b < 128:
                    return value, pos
            raise ValueError()
        def string(index):
            if index >= sc:
                raise ValueError()
            pos = u32(so + index * 4)
            _, pos = uleb(pos)
            return raw[pos:raw.index(b"\0", pos)].decode("utf-8", errors="replace")
        mc, mo = u32(88), u32(92)
        table(mc, mo, 8)
        pc, po = u32(72), u32(76)
        table(pc, po, 12)
        def type_name(index):
            if index >= tc:
                raise ValueError()
            return string(u32(to + index * 4))
        def method(index):
            if index >= mc:
                raise ValueError()
            owner, proto = struct.unpack_from('<HH', raw, mo + index * 8)
            if proto >= pc:
                raise ValueError()
            base = po + proto * 12
            args_offset = u32(base + 8)
            args = []
            if args_offset:
                count = u32(args_offset); table(count, args_offset + 4, 2)
                args = [type_name(struct.unpack_from('<H', raw, args_offset + 4 + j * 2)[0]) for j in range(count)]
            return type_name(owner), string(u32(mo + index * 8 + 4)), '(' + ''.join(args) + ')' + type_name(u32(base + 4))
        names = {}

        for i in range(cc):
            type_index = u32(co + i * 32)
            if type_index >= tc:
                raise ValueError()
            string_index = u32(to + type_index * 4)
            if string_index >= sc:
                raise ValueError()
            pos = u32(so + string_index * 4)
            for _ in range(5):
                b = raw[pos]; pos += 1
                if b < 128:
                    break
            else:
                raise ValueError()
            end = raw.index(b"\0", pos)
            descriptor = raw[pos:end].decode("utf-8")
            if not descriptor.startswith("L") or not descriptor.endswith(";") or descriptor[1:-1] in names:
                raise ValueError()
            code = None
            accessor_signature = None
            interface_code = None
            data_offset = u32(co + i * 32 + 24)
            if data_offset:
                counts = []; pos = data_offset
                for _ in range(4):
                    count, pos = uleb(pos); counts.append(count)
                if sum(counts) > 1000000:
                    raise ValueError()
                for _ in range(counts[0] + counts[1]):
                    _, pos = uleb(pos); _, pos = uleb(pos)
                for method_count in counts[2:]:
                    method_index = 0
                    for _ in range(method_count):
                        diff, pos = uleb(pos); method_index += diff
                        access, pos = uleb(pos); code_offset, pos = uleb(pos)
                        if method_index >= mc:
                            raise ValueError()
                        if string(u32(mo + method_index * 8 + 4)) == "$jacocoInit":
                            owner, _, signature = method(method_index)
                            # D8 lowers the locked Java 11 ConstantDynamic bootstrap
                            # Lookup parameter to Object on Android API 21. Its body
                            # must still prove the exact Offline.getProbes arguments.
                            if owner != descriptor or signature not in ("()[Z", "(Ljava/lang/Object;Ljava/lang/String;Ljava/lang/Class;)[Z") or not access & 8 or code is not None or not code_offset:
                                raise ValueError()
                            accessor_signature = signature
                            length = u32(code_offset + 12) * 2
                            if code_offset + 16 + length > len(raw):
                                raise ValueError()
                            code = raw[code_offset + 16:code_offset + 16 + length]
                        elif string(u32(mo + method_index * 8 + 4)) == "<clinit>" and u32(co + i * 32 + 4) & 0x200:
                            if not code_offset or method(method_index) != (descriptor, "<clinit>", "()V"):
                                raise ValueError()
                            length = u32(code_offset + 12) * 2
                            if code_offset + 16 + length > len(raw):
                                raise ValueError()
                            interface_code = raw[code_offset + 16:code_offset + 16 + length]
            binding = probe_binding(code, string, method) if code is not None else None
            if binding is None and interface_code is not None:
                try:
                    binding = probe_binding(interface_code, string, method, prefix=True)
                    code = interface_code
                except ValueError:
                    pass
            names[descriptor[1:-1]] = {"flags": u32(co + i * 32 + 4), "probe_code": code, "probe_binding": binding,
                                      "accessor_signature": accessor_signature}
        return names if details else set(names)
    except (ValueError, IndexError, UnicodeError, struct.error):
        raise MaterialError("invalid_android_dex", "APK DEX class inventory is invalid")
