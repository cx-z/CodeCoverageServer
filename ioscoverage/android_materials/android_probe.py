"""Decode the locked JaCoCo/D8 probe initializer, without executing APK code."""
import struct


def probe_binding(code, string, method, prefix=False):
    """Requires a real Offline.getProbes call with proven ID/name/count arguments."""
    registers = {}
    binding = None
    offset = 0
    def unit(index):
        return struct.unpack_from('<H', code, index * 2)[0]
    size = len(code) // 2
    while offset < size:
        word = unit(offset); opcode = word & 255; register = word >> 8
        width = 1
        if opcode == 0x12:  # const/4
            value = (word >> 12); value = value - 16 if value & 8 else value
            registers[(word >> 8) & 15] = ('int', value)
        elif opcode in (0x13, 0x14, 0x15):
            width = 3 if opcode == 0x14 else 2
            value = struct.unpack_from('<i' if width == 3 else '<h', code, (offset + 1) * 2)[0]
            registers[register] = ('int', value << 16 if opcode == 0x15 else value)
        elif opcode in (0x16, 0x17, 0x18, 0x19):
            width = {0x16:2, 0x17:3, 0x18:5, 0x19:2}[opcode]
            value = struct.unpack_from({2:'<h',3:'<i',5:'<q'}[width], code, (offset + 1) * 2)[0]
            if opcode == 0x19:
                value <<= 48
            registers[register] = ('long', value & ((1 << 64) - 1))
            registers[register + 1] = ('wide_tail', None)
        elif opcode in (0x1a, 0x1b):
            width = 2 if opcode == 0x1a else 3
            index = unit(offset + 1) if width == 2 else struct.unpack_from('<I', code, (offset + 1) * 2)[0]
            registers[register] = ('string', string(index))
        elif opcode == 0x62:  # sget-object cached probe array
            width = 2; registers.pop(register, None)
        elif opcode == 0x69:  # sput-object cache
            width = 2
        elif opcode in (0x38, 0x39):  # initial cache null check
            width = 2
            target = offset + struct.unpack_from('<h', code, (offset + 1) * 2)[0]
            if target < 0 or target >= size or unit(target) & 255 != 0x11:
                raise ValueError()
        elif opcode in (0x71, 0x77):  # invoke-static [/range]
            width = 3
            owner, name, signature = method(unit(offset + 1))
            if (owner, name, signature) != ('Lorg/jacoco/agent/rt/internal_0d33b58/Offline;', 'getProbes', '(JLjava/lang/String;I)[Z'):
                raise ValueError()
            count = word >> 12 if opcode == 0x71 else register
            if count != 4 or binding is not None:
                raise ValueError()
            packed = unit(offset + 2)
            args = [(packed >> (i * 4)) & 15 for i in range(4)] if opcode == 0x71 else list(range(packed, packed + 4))
            values = [registers.get(i) for i in args]
            if any(v is None for v in values) or [v[0] for v in values] != ['long', 'wide_tail', 'string', 'int'] or args[1] != args[0] + 1 or values[3][1] < 0:
                raise ValueError()
            binding = (values[0][1], values[2][1], values[3][1])
            if prefix:
                return binding
        elif opcode == 0x0c:  # move-result-object
            registers.pop(register, None)
        elif opcode == 0x11:  # return-object
            if offset != size - 1:
                raise ValueError()
        else:
            raise ValueError()
        if offset + width > size:
            raise ValueError()
        offset += width
    if binding is None:
        raise ValueError()
    return binding
