"""Appearance operations preserve live contacts, drafts and protocol ownership."""
import asyncio
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import test_gui_chaos as harness
from gui.themes import THEMES
from gui.worker import EngineWorker
from app_profile import AppProfile


class AppearanceTests(unittest.TestCase):
    """Use real widgets with inert transports and the real protected theme command."""

    @classmethod
    def setUpClass(cls):
        """Initialize the existing isolated Qt harness."""
        harness.GuiChaosTests.setUpClass()

    def setUp(self):
        """Keep the test's native and desktop boundaries inert."""
        self.fixture=harness.GuiChaosTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.tearDown)
        self.window=self.fixture.window

    def test_live_themes_preserve_owner_selection_and_draft(self):
        """Switching appearance must reuse the same protocol owner and chat widgets."""
        w=self.window
        owner=w.worker
        composer=w.private.compose
        composer.setPlainText('unfinished private message')
        w.bridge_contacts.setCurrentRow(1)
        identity=w.bridge_contacts.currentItem().data(256)
        self.assertEqual(w.tabs.indexOf(w.contact_book)+1,w.tabs.indexOf(w.status_view))
        for theme in ('light','bitchat','dark'):
            w.theme.setCurrentIndex(w.theme.findData(theme))
            self.fixture.pump()
            self.assertEqual(w.property('uiTheme'),theme)
            self.assertIs(w.worker,owner)
            self.assertIs(w.private.compose,composer)
            self.assertEqual(composer.toPlainText(),'unfinished private message')
            self.assertEqual(w.bridge_contacts.currentItem().data(256),identity)
        commands=[name for name,args in owner.commands]
        self.assertNotIn('apply',commands)
        self.assertNotIn('start_bridge',commands)

    def test_busy_theme_save_restores_previous_appearance(self):
        """A command rejected before dispatch must not leave an unsaved selection active."""
        with patch.object(self.window,'call',return_value=None):
            self.window.theme.setCurrentIndex(self.window.theme.findData('light'))
        self.assertEqual(self.window.property('uiTheme'),'dark')
        self.assertEqual(self.window.theme.currentData(),'dark')
        self.assertTrue(self.window.theme.isEnabled())

    def test_real_theme_command_persists_and_rolls_back_failure(self):
        """Protected theme writes are independent from native transport Apply."""
        with tempfile.TemporaryDirectory() as directory:
            profile=AppProfile(Path(directory))
            profile.load()
            worker=EngineWorker(Path(__file__).resolve().parents[1],profile)
            asyncio.run(worker._dispatch('theme',('bitchat',)))
            profile.close()
            reopened=AppProfile(Path(directory))
            reopened.load()
            self.assertEqual(reopened.values['ui_theme'],'bitchat')
            worker.profile=reopened
            with patch.object(reopened,'save',side_effect=OSError('fixture')):
                with self.assertRaises(OSError):
                    asyncio.run(worker._dispatch('theme',('light',)))
            self.assertEqual(reopened.values['ui_theme'],'bitchat')
            with self.assertRaises(ValueError):
                asyncio.run(worker._dispatch('theme',('unknown',)))
            reopened.close()

    def test_appearance_waits_for_an_inflight_settings_transaction(self):
        """An Apply rollback cannot overwrite an appearance command queued after it."""
        async def exercise():
            """Hold the Apply lock and let the real metadata command wait for ownership."""
            worker=EngineWorker(Path(__file__).resolve().parents[1],self.window.profile)
            worker._settings_lock=asyncio.Lock()
            await worker._settings_lock.acquire()
            pending=asyncio.create_task(worker._dispatch('theme',('light',)))
            await asyncio.sleep(0)
            self.assertFalse(pending.done())
            self.assertNotEqual(self.window.profile.values.get('ui_theme'),'light')
            worker._settings_lock.release()
            await pending
            self.assertEqual(self.window.profile.values['ui_theme'],'light')
        asyncio.run(exercise())

    def test_palettes_keep_readable_text_and_state_contrast(self):
        """Light and dark foregrounds must stay readable, including readiness colors."""
        def luminance(hex_color):
            """Compute relative sRGB luminance for a readable status foreground."""
            values=[int(hex_color[i:i+2],16)/255 for i in (1,3,5)]
            values=[v/12.92 if v<=0.04045 else ((v+0.055)/1.055)**2.4 for v in values]
            return sum(a*b for a,b in zip(values,(0.2126,0.7152,0.0722)))
        for name,colors in THEMES.items():
            for foreground in ('TEXT','MUTED','OK','ERROR','WARN'):
                a,b=sorted((luminance(colors[foreground]),luminance(colors['BG'])))
                self.assertGreaterEqual((b+0.05)/(a+0.05),4.5,(name,foreground))

    def test_binary_source_inputs_are_not_newline_normalized(self):
        """A source archive must preserve font bytes containing CRLF sequences."""
        import importlib.util
        root=Path(__file__).resolve().parents[1]
        spec=importlib.util.spec_from_file_location('appearance_source_manifest',root/'tools/source_manifest.py')
        module=importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory)/'font.ttf'
            payload=b'\x00\x01font\r\ndata'
            path.write_bytes(payload)
            self.assertEqual(module.source_bytes(path),payload)
            text=Path(directory)/'source.py'
            text.write_bytes(b'pass\r\n')
            self.assertEqual(module.source_bytes(text),b'pass\n')
