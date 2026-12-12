"""Check that frozen Java uses one stable verified path and never launches altered files."""
import hashlib
from pathlib import Path
import tempfile
import unittest

from runtime_cache import runtime_directory


class RuntimeCacheTests(unittest.TestCase):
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
