"""Bounded system-tool conversion of a verified Mach-O's filesystem representation."""

from ioscoverage.memory.events import observed

import ctypes
import hashlib
import os
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

from ioscoverage.integrations.xcode_artifacts import MACHO_MAGICS
from ioscoverage.lifecycle.runtime_lock import inherited_runtime_lock_descriptors


COMPRESSED = 0x20  # Darwin UF_COMPRESSED; logical bytes remain ordinary Mach-O bytes.
BUFFER_BYTES = 1024 * 1024
MAX_METADATA_BYTES = 64 * 1024


class MachOCompressionError(ValueError):
    """Reports a failed conversion without changing the original file's bytes."""

    def __init__(self, code, message):
        super().__init__(message)
        self.code, self.message = code, message


class MachOCompression:
    """Converts one file at a time under the caller's storage/runtime ownership."""

    def __init__(self, lease_descriptors=()):
        """Retain the caller's runtime lease on controlled conversion children."""

        self.lease_descriptors = tuple(lease_descriptors)

    @observed("macho_compression")
    def convert(self, path: Path, size: int, sha256: str, work_root: Path, *, restore=False):
        """Verify a private candidate, then atomically replace only its representation."""

        before = self.verify(path, size, sha256)
        result = dict(status="skipped", reason="already_plain" if restore else "already_compressed",
                      logical_bytes=size, allocated_before=before.st_blocks * 512,
                      allocated_after=before.st_blocks * 512)
        if bool(getattr(before, "st_flags", 0) & COMPRESSED) != restore:
            return result
        if sys.platform != "darwin" or not Path('/usr/bin/bsdtar').is_file():
            return dict(result, reason="tool_unavailable")
        metadata = self._metadata(path)
        work_root.mkdir(parents=True, exist_ok=True)
        if work_root.is_symlink() or work_root.stat().st_dev != before.st_dev:
            raise MachOCompressionError("compression_workspace_invalid", "workspace must be on the input volume")
        with tempfile.TemporaryDirectory(prefix='.macho-compression-', dir=work_root) as name:
            work = Path(name)
            output = work / 'output'
            output.mkdir(mode=0o700)
            archive = work / 'input.tar'
            self._run(['/usr/bin/bsdtar', '--mac-metadata', '-cf', str(archive),
                       '-C', str(path.parent), '--', path.name])
            self._run(['/usr/bin/bsdtar', '--mac-metadata',
                       '--nopreserveHFSCompression' if restore else '--hfsCompression',
                       '-xpf', str(archive), '-C', str(output)])
            candidate = output / path.name
            try:
                after = self.verify(candidate, size, sha256)
            except MachOCompressionError as error:
                raise MachOCompressionError(
                    'compression_candidate_invalid', 'conversion output differs from declared bytes; original retained'
                ) from error
            skip_reason = None
            if bool(after.st_flags & COMPRESSED) == restore:
                skip_reason = "restore_not_effective" if restore else "compression_not_effective"
            elif self._metadata(candidate) != metadata:
                raise MachOCompressionError("compression_metadata_mismatch", "conversion did not preserve input metadata")
            elif not restore and after.st_blocks >= before.st_blocks:
                skip_reason = "no_space_saving"
            # Recheck before every post-tool return, including a retained-source skip.
            current = self.verify(path, size, sha256)
            if self._version(current) != self._version(before) or self._metadata(path) != metadata:
                raise MachOCompressionError("compression_source_changed", "input changed during conversion")
            if skip_reason is not None:
                return dict(result, reason=skip_reason)
            self._sync(candidate)
            os.replace(candidate, path)
            self._sync(path.parent)
            return dict(result, status="restored" if restore else "compressed", reason=None,
                        allocated_after=after.st_blocks * 512)

    @staticmethod
    def _version(value):
        """Detect replacement and metadata writes in addition to content drift."""

        return (value.st_dev, value.st_ino, value.st_size, value.st_mtime_ns,
                value.st_ctime_ns, getattr(value, 'st_flags', 0))

    @staticmethod
    def verify(path, size, digest):
        """Hash normal reads with a bounded buffer, rejecting links and non-Mach-O input."""

        try:
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            with os.fdopen(fd, 'rb') as source:
                before = os.fstat(source.fileno())
                if not stat.S_ISREG(before.st_mode) or before.st_nlink != 1 or before.st_size != size:
                    raise MachOCompressionError('compression_input_invalid', 'input is not one regular immutable file')
                h = hashlib.sha256()
                first = source.read(BUFFER_BYTES)
                if first[:4] not in MACHO_MAGICS:
                    raise MachOCompressionError('compression_input_invalid', 'input is not a Mach-O')
                h.update(first)
                for chunk in iter(lambda: source.read(BUFFER_BYTES), b''):
                    h.update(chunk)
                after = os.fstat(source.fileno())
                if h.hexdigest() != digest or MachOCompression._version(before) != MachOCompression._version(after):
                    raise MachOCompressionError('compression_identity_mismatch', 'input differs from declared bytes')
                return after
        except OSError as error:
            raise MachOCompressionError('compression_input_invalid', 'input is missing or unsafe') from error

    @staticmethod
    def _metadata(path):
        """Compare permissions, timestamps, flags, ACLs and bounded visible xattr content."""

        value = path.lstat()
        attributes = MachOCompression._attributes(path)
        try:
            # Only ACL text is needed here. Spool it and bound the read independently
            # of the native xattr budget; never capture expanded xattr values from a CLI.
            with tempfile.TemporaryFile() as output:
                subprocess.run(['/bin/ls', '-le', str(path)], check=True, stdout=output,
                               stderr=subprocess.DEVNULL, timeout=30)
                output.seek(0)
                text = output.read(MAX_METADATA_BYTES + 1)
            if len(text) > MAX_METADATA_BYTES:
                raise MachOCompressionError('compression_metadata_unsupported', 'ACL listing exceeds metadata budget')
            listing = os.fsdecode(text).splitlines()[1:]
        except (OSError, subprocess.SubprocessError) as error:
            raise MachOCompressionError('compression_metadata_unavailable', 'could not verify input metadata') from error
        return (stat.S_IMODE(value.st_mode), value.st_uid, value.st_gid, value.st_mtime_ns,
                value.st_flags & ~COMPRESSED, tuple(listing), attributes)

    @staticmethod
    def _attributes(path):
        """Read Darwin's NUL-delimited attribute names and values within one fixed budget."""

        descriptor = None
        try:
            library = ctypes.CDLL(None, use_errno=True)
            names = library.flistxattr
            names.argtypes = [ctypes.c_int, ctypes.c_void_p, ctypes.c_size_t, ctypes.c_int]
            names.restype = ctypes.c_ssize_t
            value = library.fgetxattr
            value.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_void_p, ctypes.c_size_t,
                             ctypes.c_uint32, ctypes.c_int]
            value.restype = ctypes.c_ssize_t
            descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            remaining = MAX_METADATA_BYTES
            length = names(descriptor, None, 0, 0)
            if length < 0:
                raise OSError(ctypes.get_errno(), 'attribute enumeration failed')
            if length > remaining:
                raise MachOCompressionError('compression_metadata_unsupported', 'attribute names exceed metadata budget')
            if length == 0:
                return ()
            buffer = ctypes.create_string_buffer(length)
            if names(descriptor, buffer, length, 0) != length or buffer.raw[-1:] != b'\0':
                raise OSError('attribute names changed during enumeration')
            remaining -= length
            result = []
            for name in sorted(buffer.raw[:-1].split(b'\0')):
                if not name:
                    raise OSError('invalid attribute name')
                length = value(descriptor, name, None, 0, 0, 0)
                if length < 0:
                    raise OSError(ctypes.get_errno(), 'attribute size query failed')
                if length > remaining:
                    raise MachOCompressionError('compression_metadata_unsupported', 'attributes exceed metadata budget')
                # A concurrent increase fails with ERANGE; never retry with a larger buffer.
                contents = ctypes.create_string_buffer(max(1, length))
                if value(descriptor, name, contents, max(1, length), 0, 0) != length:
                    raise OSError('attribute changed during read')
                result.append((name, contents.raw[:length]))
                remaining -= length
            return tuple(result)
        except (OSError, AttributeError) as error:
            raise MachOCompressionError('compression_metadata_unavailable', 'could not verify input attributes') from error
        finally:
            if descriptor is not None:
                os.close(descriptor)

    @staticmethod
    def _sync(path):
        """Make candidate bytes and the replacement directory entry durable."""

        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)

    def _run(self, arguments):
        """Run a fixed system command with no captured file payload or unbounded output."""

        try:
            subprocess.run(arguments, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL, check=True, timeout=300,
                           pass_fds=self.lease_descriptors or inherited_runtime_lock_descriptors())
        except (OSError, subprocess.SubprocessError) as error:
            raise MachOCompressionError('compression_tool_failed', 'system compression tool failed; original retained') from error
