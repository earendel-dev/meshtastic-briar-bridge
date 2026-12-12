"""Check that source provenance detects edits while tolerating checkout newline differences."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from tools.source_manifest import source_digest


class SourceProvenanceTests(unittest.TestCase):
    """Keep generated fingerprint data outside its own normalized digest."""

    def test_source_edit_changes_fingerprint_but_newlines_and_generated_info_do_not(self):
        """Protect exact source correspondence without coupling it to a checkout's CRLF policy."""
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / 'module.py'
            source.write_bytes(b'value = 1\n')
            generated = root / 'build_info.py'
            generated.write_bytes(b'SOURCE_DIGEST = 0\n')
            with patch('tools.source_manifest.subprocess.check_output', return_value=b'module.py\0build_info.py\0'):
                initial = source_digest(root)
                source.write_bytes(b'value = 1\r\n')
                generated.write_bytes(b'SOURCE_DIGEST = 99\n')
                self.assertEqual(source_digest(root), initial)
                source.write_bytes(b'value = 2\n')
                self.assertNotEqual(source_digest(root), initial)
