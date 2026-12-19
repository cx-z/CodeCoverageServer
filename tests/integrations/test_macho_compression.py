"""Filesystem correctness and failure preservation of the bounded converter."""

import ctypes
import hashlib
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from ioscoverage.integrations.macho_compression import COMPRESSED, MAX_METADATA_BYTES, MachOCompression, MachOCompressionError


@unittest.skipUnless(sys.platform == 'darwin', 'APFS compression requires macOS')
class MachOCompressionTests(unittest.TestCase):
    """Use isolated copies only; assert effective compression, not a tool exit code."""

    def setUp(self):
        """Create a compressible byte fixture with Mach-O framing and fixed metadata."""

        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.path = self.root / 'main_executable.bin'
        with self.path.open('wb') as output:
            output.write(b'\xcf\xfa\xed\xfe')
            for _ in range(32):
                output.write(b'coverage-fixture' * 4096)
        self.digest = hashlib.sha256(self.path.read_bytes()).hexdigest()
        self.size = self.path.stat().st_size
        self.path.chmod(0o640)
        os.utime(self.path, ns=(1700000000123456789, 1700000000123456789))
        subprocess.run(['/usr/bin/xattr', '-w', 'org.example.coverage', 'metadata', str(self.path)], check=True)
        self.converter = MachOCompression()

    def convert(self, **kwargs):
        """Call the production converter on just this test's file."""

        return self.converter.convert(self.path, self.size, self.digest, self.root / 'work', **kwargs)

    def test_effective_compression_idempotence_and_restore_preserve_bytes_metadata(self):
        """Both representations must have identical normal reads and required metadata."""

        before = self.converter._metadata(self.path)
        allocation = self.path.stat().st_blocks * 512
        result = self.convert()
        self.assertEqual(result['status'], 'compressed', result)
        self.assertTrue(self.path.stat().st_flags & COMPRESSED)
        self.assertLess(self.path.stat().st_blocks * 512, allocation)
        self.assertEqual(self.converter._metadata(self.path), before)
        self.assertEqual(self.convert()['reason'], 'already_compressed')
        result = self.convert(restore=True)
        self.assertEqual(result['status'], 'restored', result)
        self.assertFalse(self.path.stat().st_flags & COMPRESSED)
        self.assertEqual(self.converter._metadata(self.path), before)
        self.assertEqual(hashlib.sha256(self.path.read_bytes()).hexdigest(), self.digest)
        self.assertEqual(self.convert(restore=True)['reason'], 'already_plain')
        self.assertEqual(list((self.root / 'work').iterdir()), [])

    def test_tool_failure_never_replaces_original_and_removes_workspace(self):
        """Timeout/failure may discard a candidate, never the known ordinary input."""

        inode = self.path.stat().st_ino
        with patch.object(self.converter, '_run', side_effect=MachOCompressionError('compression_tool_failed', 'test')):
            with self.assertRaises(MachOCompressionError):
                self.convert()
        self.assertEqual(self.path.stat().st_ino, inode)
        self.assertEqual(hashlib.sha256(self.path.read_bytes()).hexdigest(), self.digest)
        self.assertEqual(list((self.root / 'work').iterdir()), [])

    def test_corrupt_candidate_never_replaces_original(self):
        """A successful command that returns bad normal bytes must fail validation."""

        inode = self.path.stat().st_ino
        real = self.converter._run
        def corrupt(args):
            real(args)
            if '-xpf' in args:
                candidate = Path(args[-1]) / self.path.name
                candidate.write_bytes(b'\xcf\xfa\xed\xfe' + b'x' * (self.size-4))
        with patch.object(self.converter, '_run', side_effect=corrupt):
            with self.assertRaisesRegex(MachOCompressionError, 'declared bytes'):
                self.convert()
        self.assertEqual(self.path.stat().st_ino, inode)
        self.assertEqual(hashlib.sha256(self.path.read_bytes()).hexdigest(), self.digest)

    def test_unavailable_tool_retains_plain_file(self):
        """Unsupported hosts get a visible skip rather than an alternative compressor."""

        with patch('ioscoverage.integrations.macho_compression.sys.platform', 'linux'):
            result = self.convert()
        self.assertEqual(result['reason'], 'tool_unavailable')
        self.assertFalse(self.path.stat().st_flags & COMPRESSED)

    def test_successful_copy_without_effective_flag_is_not_published(self):
        """A zero exit code cannot replace the required APFS compression proof."""

        inode = self.path.stat().st_ino
        real = self.converter._run
        def ordinary(args):
            real(['--nopreserveHFSCompression' if a=='--hfsCompression' else a for a in args])
        with patch.object(self.converter, '_run', side_effect=ordinary):
            result = self.convert()
        self.assertEqual(result['reason'], 'compression_not_effective')
        self.assertEqual(self.path.stat().st_ino, inode)

    def test_metadata_drift_is_rejected_and_original_retained(self):
        """Matching file bytes do not authorize losing permissions or extended attributes."""

        inode = self.path.stat().st_ino
        real = self.converter._run
        def change_metadata(args):
            real(args)
            if '-xpf' in args:
                subprocess.run(['/usr/bin/xattr', '-w', 'org.example.coverage', 'changed!',
                                str(Path(args[-1])/self.path.name)],check=True)
        with patch.object(self.converter, '_run', side_effect=change_metadata):
            with self.assertRaisesRegex(MachOCompressionError, 'metadata'):
                self.convert()
        self.assertEqual(self.path.stat().st_ino, inode)

    def test_post_tool_skips_reject_source_drift(self):
        """Ineffective conversion, ineffective restore and no savings all reprove the source."""

        original = self.path.read_bytes()
        real_run, real_verify = self.converter._run, self.converter.verify
        for reason in ('compression_not_effective', 'restore_not_effective', 'no_space_saving'):
            with self.subTest(reason=reason):
                self.path.write_bytes(original)
                if reason == 'restore_not_effective':
                    self.assertEqual(self.convert()['status'], 'compressed')
                inode = self.path.stat().st_ino
                def run(args):
                    if reason == 'compression_not_effective':
                        args = ['--nopreserveHFSCompression' if a=='--hfsCompression' else a for a in args]
                    elif reason == 'restore_not_effective':
                        args = ['--hfsCompression' if a=='--nopreserveHFSCompression' else a for a in args]
                    real_run(args)
                    if '-xpf' in args:
                        with self.path.open('r+b') as source:
                            source.seek(-1, os.SEEK_END)
                            source.write(b'!')
                def verify(path, size, digest):
                    info = real_verify(path, size, digest)
                    if reason == 'no_space_saving' and path.parent.name == 'output':
                        fields = {name:getattr(info,name) for name in dir(info) if name.startswith('st_')}
                        fields['st_blocks'] = self.path.stat().st_blocks
                        return SimpleNamespace(**fields)
                    return info
                with patch.object(self.converter, '_run', side_effect=run), \
                     patch.object(self.converter, 'verify', side_effect=verify):
                    with self.assertRaises(MachOCompressionError) as caught:
                        self.convert(restore=reason=='restore_not_effective')
                self.assertEqual(caught.exception.code, 'compression_identity_mismatch')
                self.assertEqual(self.path.stat().st_ino, inode)
                self.assertEqual(list((self.root/'work').iterdir()), [])

    def test_attribute_budget_handles_whitespace_names_and_combined_values(self):
        """Names are NUL-delimited; spaces/newlines cannot bypass the preallocation limit."""

        for name in ('org.example.large', 'org.example.large attribute', 'org.example.large\nattribute'):
            with self.subTest(name=name):
                subprocess.run(['/usr/bin/xattr','-w',name,'x'*(MAX_METADATA_BYTES+1),str(self.path)],check=True)
                try:
                    with self.assertRaises(MachOCompressionError) as caught:
                        self.converter._metadata(self.path)
                    self.assertEqual(caught.exception.code, 'compression_metadata_unsupported')
                finally:
                    subprocess.run(['/usr/bin/xattr','-d',name,str(self.path)],check=True)
        for name in ('org.example.first', 'org.example.second'):
            subprocess.run(['/usr/bin/xattr','-w',name,'x'*(MAX_METADATA_BYTES//2),str(self.path)],check=True)
        with self.assertRaises(MachOCompressionError) as caught:
            self.converter._metadata(self.path)
        self.assertEqual(caught.exception.code, 'compression_metadata_unsupported')

    def test_bounded_attributes_preserve_whitespace_names_and_values(self):
        """Valid small attributes keep their exact names and bytes across both representations."""

        for name in ('org.example.small attribute', 'org.example.small\nattribute'):
            subprocess.run(['/usr/bin/xattr','-w',name,'value with spaces',str(self.path)],check=True)
        before = self.converter._attributes(self.path)
        self.assertIn((b'org.example.small\nattribute',b'value with spaces'),before)
        self.assertEqual(self.convert()['status'],'compressed')
        self.assertEqual(self.converter._attributes(self.path),before)
        self.assertEqual(self.convert(restore=True)['status'],'restored')
        self.assertEqual(self.converter._attributes(self.path),before)

    def test_acl_capture_has_its_own_limit(self):
        """An oversized ACL listing is rejected without an unbounded PIPE capture."""

        def oversized(_args, **kwargs):
            self.assertNotEqual(kwargs['stdout'],subprocess.PIPE)
            kwargs['stdout'].write(b'x'*(MAX_METADATA_BYTES+1))
        with patch('ioscoverage.integrations.macho_compression.subprocess.run',side_effect=oversized):
            with self.assertRaises(MachOCompressionError) as caught:
                self.converter._metadata(self.path)
        self.assertEqual(caught.exception.code,'compression_metadata_unsupported')

    def test_attribute_growth_never_retries_with_a_larger_buffer(self):
        """A changed native value must fail within the originally admitted allocation."""

        name = b'org.example.growing\0'
        calls = []
        def names(fd,buffer,length,options):
            if buffer is not None:
                ctypes.memmove(buffer,name,len(name))
            return len(name)
        def value(fd,key,buffer,length,position,options):
            calls.append(length)
            return 4 if buffer is None else -1
        library = SimpleNamespace(flistxattr=names,fgetxattr=value)
        allocate = ctypes.create_string_buffer
        with patch('ioscoverage.integrations.macho_compression.ctypes.CDLL',return_value=library), \
             patch('ioscoverage.integrations.macho_compression.ctypes.create_string_buffer',wraps=allocate) as allocation:
            with self.assertRaises(MachOCompressionError) as caught:
                self.converter._attributes(self.path)
        self.assertEqual(caught.exception.code,'compression_metadata_unavailable')
        self.assertEqual(calls,[0,4])
        self.assertEqual([call.args[0] for call in allocation.call_args_list],[len(name),4])

    def test_oversized_attribute_name_list_is_rejected_before_allocation(self):
        """The native name-list size query is subject to the same admission budget."""

        def names(*args):
            return MAX_METADATA_BYTES+1
        def value(*args):
            self.fail('values must not be queried after name-list budget rejection')
        library = SimpleNamespace(flistxattr=names,fgetxattr=value)
        with patch('ioscoverage.integrations.macho_compression.ctypes.CDLL',return_value=library), \
             patch('ioscoverage.integrations.macho_compression.ctypes.create_string_buffer') as allocation:
            with self.assertRaises(MachOCompressionError) as caught:
                self.converter._attributes(self.path)
        self.assertEqual(caught.exception.code,'compression_metadata_unsupported')
        allocation.assert_not_called()

    def test_rejects_symlinks_hardlinks_and_wrong_identity(self):
        """Filesystem representation work cannot weaken immutable-input proof."""

        with self.assertRaises(MachOCompressionError):
            self.converter.convert(self.path, self.size, '0'*64, self.root/'work')
        link = self.root/'link'
        link.symlink_to(self.path)
        with self.assertRaises(MachOCompressionError):
            self.converter.convert(link, self.size, self.digest, self.root/'work')
        link.unlink()
        os.link(self.path, link)
        with self.assertRaises(MachOCompressionError):
            self.convert()
