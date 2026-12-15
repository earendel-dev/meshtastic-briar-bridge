"""Check that frozen Java uses one stable verified path and never launches altered files."""
import hashlib
from pathlib import Path
import stat
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from runtime_cache import runtime_directory


class RuntimeCacheTests(unittest.TestCase):
    def test_reparse_cache_root_and_entries_are_rejected(self):
        """Reject unsupported filesystem metadata before staging or using Java."""
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            cache = root / 'cache'
            fixture = b'reviewed binary'
            java = root / 'vendor/runtime/bin/java.exe'
            java.parent.mkdir(parents=True)
            java.write_bytes(fixture)
            manifest = {'files': {'vendor/runtime/bin/java.exe': hashlib.sha256(fixture).hexdigest()}}
            reparse = SimpleNamespace(st_mode=stat.S_IFDIR, st_file_attributes=stat.FILE_ATTRIBUTE_REPARSE_POINT)
            lstat = Path.lstat

            def observed(path):
                """Record which cache paths are checked for Windows reparse points."""
                return reparse if path == checked else lstat(path)

            checked = cache
            with patch.object(Path, 'lstat', autospec=True, side_effect=observed), \
                    patch('runtime_cache._private_acl') as acl:
                with self.assertRaisesRegex(ValueError, 'linked paths'):
                    runtime_directory(root, manifest, cache)
                acl.assert_not_called()
            self.assertFalse(cache.exists())
            installed = runtime_directory(root, manifest, cache)
            for checked in (installed, installed / 'bin'):
                with patch.object(Path, 'lstat', autospec=True, side_effect=observed):
                    with self.assertRaisesRegex(ValueError, 'linked paths'):
                        runtime_directory(root, manifest, cache)

    def test_repeated_extractions_share_runtime_and_tampering_is_rejected(self):
        """Identical packages retain the firewall path; a changed DLL fails closed."""
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            manifest = {'files': {}}
            for name, data in (('bin/java.exe', b'fixture-java'), ('bin/server/jvm.dll', b'fixture-jvm')):
                for extraction in ('first', 'second'):
                    path = root / extraction / 'vendor/runtime' / name
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_bytes(data)
                manifest['files']['vendor/runtime/' + name] = hashlib.sha256(data).hexdigest()
            first = runtime_directory(root / 'first', manifest, root / 'cache')
            self.assertEqual(first, runtime_directory(root / 'second', manifest, root / 'cache'))
            (first / 'bin/server/jvm.dll').write_bytes(b'altered')
            with self.assertRaisesRegex(ValueError, 'integrity'):
                runtime_directory(root / 'second', manifest, root / 'cache')

    def test_incomplete_runtime_and_manifest_traversal_are_rejected(self):
        """Missing executables and resource traversal cannot produce a launch path."""
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            with self.assertRaises(ValueError):
                runtime_directory(root, {'files': {}}, root / 'cache')
            with self.assertRaisesRegex(ValueError, 'path'):
                runtime_directory(root, {'files': {'vendor/runtime/bin/java.exe': 'x',
                    'vendor/runtime/../outside': 'x'}}, root / 'cache')
