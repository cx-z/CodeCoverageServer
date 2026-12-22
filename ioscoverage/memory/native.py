"""Darwin libproc/Mach adapter, loaded only by the enabled collector.

Layouts are from Xcode 26.3 SDK sys/{resource,proc_info,sysctl}.h and
mach/vm_statistics.h. proc_pid_rusage uses the version-4 caller-sized ABI;
proc_pidinfo and host_statistics64 additionally verify returned lengths.
"""

import ctypes as C
import errno
import os
import platform


class BSDInfo(C.Structure):
    _fields_ = [(n, C.c_uint32) for n in (
        'flags', 'status', 'xstatus', 'pid', 'ppid', 'uid', 'gid', 'ruid', 'rgid', 'svuid', 'svgid', 'reserved'
    )] + [('comm', C.c_char * 16), ('name', C.c_char * 32)] + [
        (n, C.c_uint32) for n in ('nfiles', 'pgid', 'pjobc', 'tdev', 'tpgid')
    ] + [('nice', C.c_int32), ('start_sec', C.c_uint64), ('start_usec', C.c_uint64)]


class RUsageV4(C.Structure):
    _fields_ = [('uuid', C.c_uint8 * 16)] + [(n, C.c_uint64) for n in (
        'user_time', 'system_time', 'pkg_idle_wkups', 'interrupt_wkups', 'pageins',
        'wired_size', 'resident_size', 'phys_footprint', 'proc_start_abstime', 'proc_exit_abstime',
        'child_user_time', 'child_system_time', 'child_pkg_idle_wkups', 'child_interrupt_wkups',
        'child_pageins', 'child_elapsed_abstime', 'diskio_bytesread', 'diskio_byteswritten',
        'cpu_time_qos_default', 'cpu_time_qos_maintenance', 'cpu_time_qos_background',
        'cpu_time_qos_utility', 'cpu_time_qos_legacy', 'cpu_time_qos_user_initiated',
        'cpu_time_qos_user_interactive', 'billed_system_time', 'serviced_system_time',
        'logical_writes', 'lifetime_max_phys_footprint', 'instructions', 'cycles',
        'billed_energy', 'serviced_energy', 'interval_max_phys_footprint', 'runnable_time')]


class VMStatistics64(C.Structure):
    _fields_ = [(n, C.c_uint32) for n in ('free_count', 'active_count', 'inactive_count', 'wire_count')] + [
        (n, C.c_uint64) for n in ('zero_fill_count', 'reactivations', 'pageins', 'pageouts', 'faults',
                                'cow_faults', 'lookups', 'hits', 'purges')
    ] + [(n, C.c_uint32) for n in ('purgeable_count', 'speculative_count')] + [
        (n, C.c_uint64) for n in ('decompressions', 'compressions', 'swapins', 'swapouts')
    ] + [(n, C.c_uint32) for n in ('compressor_page_count', 'throttled_count', 'external_page_count', 'internal_page_count')] + [
        ('total_uncompressed_pages_in_compressor', C.c_uint64), ('swapped_count', C.c_uint64)]


class SwapUsage(C.Structure):
    _fields_ = [('total', C.c_uint64), ('avail', C.c_uint64), ('used', C.c_uint64),
                ('pagesize', C.c_uint32), ('encrypted', C.c_int32)]


class MachTimebase(C.Structure):
    _fields_ = [('numer', C.c_uint32), ('denom', C.c_uint32)]


class DarwinMetrics:
    """No subprocesses or memory scans; all returned sizes are kernel byte counters."""

    def __init__(self):
        if platform.system() != 'Darwin':
            raise OSError('unsupported_os')
        self.proc = C.CDLL('/usr/lib/libproc.dylib', use_errno=True)
        self.lib = C.CDLL('/usr/lib/libSystem.B.dylib', use_errno=True)
        self.proc.proc_pidinfo.argtypes = [C.c_int, C.c_int, C.c_uint64, C.c_void_p, C.c_int]
        self.proc.proc_pidinfo.restype = C.c_int
        self.proc.proc_pid_rusage.argtypes = [C.c_int, C.c_int, C.c_void_p]
        self.proc.proc_pid_rusage.restype = C.c_int
        self.proc.proc_listpids.argtypes = [C.c_uint32, C.c_uint32, C.c_void_p, C.c_int]
        self.proc.proc_listpids.restype = C.c_int
        self.lib.mach_host_self.restype = C.c_uint32
        self.lib.host_statistics64.argtypes = [C.c_uint32, C.c_int, C.c_void_p, C.POINTER(C.c_uint32)]
        self.lib.sysctlbyname.argtypes = [C.c_char_p, C.c_void_p, C.POINTER(C.c_size_t), C.c_void_p, C.c_size_t]
        self.lib.mach_timebase_info.argtypes = [C.POINTER(MachTimebase)]
        timebase = MachTimebase()
        if self.lib.mach_timebase_info(C.byref(timebase)) != 0 or not timebase.denom:
            raise OSError('mach_timebase_unreadable')
        self.tick_seconds = timebase.numer / timebase.denom / 1e9
        self.host_port = self.lib.mach_host_self()
        self.page_size = os.sysconf('SC_PAGE_SIZE')
        self.previous_swap = None

    def identity(self, pid):
        b = BSDInfo()
        if self.proc.proc_pidinfo(pid, 3, 0, C.byref(b), C.sizeof(b)) != C.sizeof(b):
            raise OSError(C.get_errno(), 'proc_identity_unreadable')
        return {'pid': b.pid, 'ppid': b.ppid, 'pgid': b.pgid,
                'start': [b.start_sec, b.start_usec], 'status': b.status,
                'label': self._label(bytes(b.comm).decode(errors='replace'))}

    @staticmethod
    def _label(name):
        name = name.lower()
        for key in ('python', 'java', 'llvm', 'git', 'xcode', 'gradle'):
            if key in name:
                return key
        return 'other'

    def process(self, pid, expected=None):
        try:
            before = self.identity(pid)
            if expected is not None and before['start'] != expected:
                raise OSError('pid_reused')
            r = RUsageV4()
            if self.proc.proc_pid_rusage(pid, 4, C.byref(r)) != 0:
                raise OSError(C.get_errno(), 'rusage_unreadable')
            after = self.identity(pid)
            if before['start'] != after['start'] or before['pgid'] != after['pgid']:
                raise OSError('identity_changed')
            return dict(after, rss=r.resident_size, footprint=r.phys_footprint,
                        lifetime_max_footprint=r.lifetime_max_phys_footprint, disk_read_bytes=r.diskio_bytesread,
                        disk_write_bytes=r.diskio_byteswritten,
                        cpu_seconds=(r.user_time + r.system_time) * self.tick_seconds, complete=True)
        except OSError as error:
            return {'pid': pid, 'rss': None, 'footprint': None, 'complete': False, 'errno': error.errno,
                    'reason': 'permission_denied' if error.errno in (errno.EACCES, errno.EPERM) else str(error.args[-1])}

    def pids(self, kind=1, value=0):
        size = self.proc.proc_listpids(kind, value, None, 0)
        if size < 0 or size > 4 * 1024 * 1024:
            raise OSError('pid_enumeration_failed')
        array = (C.c_int * (size // 4 + 128))()
        count = self.proc.proc_listpids(kind, value, array, C.sizeof(array))
        if count < 0 or count >= C.sizeof(array):
            raise OSError('pid_enumeration_truncated')
        return {int(p) for p in array[:count // 4] if p > 0}

    def sysctl(self, key, value):
        size = C.c_size_t(C.sizeof(value))
        if self.lib.sysctlbyname(key.encode(), C.byref(value), C.byref(size), None, 0) != 0 or size.value != C.sizeof(value):
            raise OSError('sysctl_unreadable')
        return value

    def host(self):
        result = {'page_size': self.page_size, 'complete': True, 'reasons': []}
        try:
            result['physical_memory'] = self.sysctl('hw.memsize', C.c_uint64()).value
        except OSError:
            result['physical_memory'] = None
            result['reasons'].append('physical_memory_unreadable')
        v = VMStatistics64()
        count = C.c_uint32(C.sizeof(v) // 4)
        if self.lib.host_statistics64(self.host_port, 4, C.byref(v), C.byref(count)) == 0 and count.value >= VMStatistics64.total_uncompressed_pages_in_compressor.offset // 4 + 2:
            result['vm'] = {name: getattr(v, name) for name, _ in v._fields_ if name != 'swapped_count' or count.value == C.sizeof(v) // 4}
            pair = (v.swapins, v.swapouts)
            result['swap_delta_pages'] = None if self.previous_swap is None else [max(0, a-b) for a,b in zip(pair, self.previous_swap)]
            self.previous_swap = pair
        else:
            result['vm'] = None
            result['reasons'].append('vm_unreadable')
        try:
            swap = self.sysctl('vm.swapusage', SwapUsage())
            result['swap'] = {'total': swap.total, 'used': swap.used}
        except OSError:
            result['swap'] = None
            result['reasons'].append('swap_unreadable')
        try:
            result['pressure_level'] = self.sysctl('kern.memorystatus_vm_pressure_level', C.c_int()).value
        except OSError:
            result['pressure_level'] = None
            result['reasons'].append('pressure_unavailable')
        result['complete'] = not result['reasons']
        return result
