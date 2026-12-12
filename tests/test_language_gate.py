"""Verify that language checks reject source/history drift and permit separate UI resources."""
import importlib.util
from pathlib import Path
import subprocess
import tempfile
import unittest

FILE=Path(__file__).resolve().parents[1]/'tools/check_language.py'
spec=importlib.util.spec_from_file_location('language_gate',FILE)
gate=importlib.util.module_from_spec(spec)
spec.loader.exec_module(gate)


class LanguageGateTests(unittest.TestCase):
    """Use actual temporary Git files and metadata objects, with no external service mutations."""
    def setUp(self):
        """Create an isolated repository with explicitly named test author settings."""
        self.temp=tempfile.TemporaryDirectory()
        self.root=Path(self.temp.name)
        subprocess.run(['git','init','-q',str(self.root)],check=True,timeout=20)
        self.run_git('config','user.name','Language check')
        self.run_git('config','user.email','language@example.invalid')
        self.run_git('config','commit.gpgsign','false')
        self.run_git('config','core.hooksPath',str(self.root/'no-hooks'))

    def tearDown(self):
        """Remove only this test-owned temporary repository."""
        self.temp.cleanup()

    def run_git(self,*args):
        """Execute a bounded Git operation inside the test-owned tree."""
        return subprocess.run(['git',*args],cwd=self.root,check=True,capture_output=True,timeout=20)

    def test_resources_are_allowed_but_source_and_documentation_are_rejected(self):
        """A Cyrillic UI translation does not permit the same text in ordinary source or docs."""
        text=chr(0x0416)
        (self.root/'bridge_readiness_text.py').write_text('TEXT = '+repr(text),encoding='utf-8')
        self.assertEqual(gate.check_sources(self.root),[])
        (self.root/'README.md').write_text(text,encoding='utf-8')
        self.assertTrue(any('README.md:1' in issue for issue in gate.check_sources(self.root)))
        (self.root/'README.md').write_text('English documentation',encoding='utf-8')
        (self.root/'core.py').write_text('value = '+repr(text),encoding='utf-8')
        self.assertTrue(any('core.py:1' in issue for issue in gate.check_sources(self.root)))

    def test_cyrillic_filename_and_history_message_are_rejected(self):
        """The gate includes paths and reachable messages, beyond text inside source files."""
        name=chr(0x0416)+'.txt'
        (self.root/name).write_text('English contents',encoding='utf-8')
        self.assertTrue(any('Cyrillic path' in issue for issue in gate.check_sources(self.root)))
        self.run_git('add','--all')
        self.run_git('commit','-q','-m',chr(0x0416))
        self.assertTrue(gate.check_history(self.root))

    def test_remote_project_fields_are_checked_without_inspecting_account_names(self):
        """Only project-owned metadata is in scope; no account identity is renamed or invented."""
        repo=dict(name='bridge',description='English',owner=dict(name=chr(0x0416)))
        self.assertEqual(gate.check_metadata(repo,[],[],[]),[])
        releases=[dict(name='Preview',body=chr(0x0416),tag_name='v1.0.0',assets=[])]
        self.assertTrue(gate.check_metadata(repo,releases,[],[]))
