"""Regression tests for alpha desktop updates, anonymous export and attribution."""
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from PySide6.QtCore import QSettings
from PySide6.QtNetwork import QNetworkReply
from PySide6.QtWidgets import QApplication, QWidget

from app_updates import Release, compatible_release, display_version, verify_download
from desktop_notices import NoticeThrottle
from gui.app_updates import AppUpdates, UpdatesPanel
from journal_export import export_json, record
from message_attribution import own_message


APP = 'meshtastic-briar-bridge' if (Path(__file__).resolve().parents[1] / 'app_version.py').exists() else 'meshtastic-bitchat-bridge'


def release(tag, *, preview=True, digest='sha256:' + 'a' * 64, draft=False, size=120):
    """Create controlled GitHub metadata for a Windows release."""
    return dict(tag_name=tag, prerelease=preview, draft=draft, body='Release notes', assets=[
        dict(name=APP + '.exe', digest=digest, state='uploaded', size=size,
             browser_download_url=f'https://github.com/earendel-dev/{APP}/releases/download/{tag}/{APP}.exe')
    ])


class MetadataReply(QNetworkReply):
    """Exercise Qt header access while delivering controlled metadata locally."""

    def __init__(self, status, payload=b''):
        """Set an HTTP status and fixture response without opening a socket."""
        super().__init__()
        self.status, self.payload = status, payload

    def abort(self):
        """Provide the Qt abstract cancellation boundary for this fixture."""

    def attribute(self, _attribute):
        """Expose the fixture HTTP status to the update checker."""
        return self.status

    def readAll(self):
        """Deliver the controlled metadata payload once."""
        payload, self.payload = self.payload, b''
        return payload


class AlphaDesktopTests(unittest.TestCase):
    def test_selects_higher_compatible_version_only_with_complete_release_metadata(self):
        """Reject incompatible releases and incomplete assets."""
        rows = [release('v0.0.0-preview.9'), release('v0.0.0-preview.10'),
                release('v0.0.0-preview.30', digest=None), release('v0.0.0-preview.31', draft=True),
                release('v0.0.0-preview.32', size=0), release('v0.0.0-preview.33')]
        rows[-1]['assets'][0]['browser_download_url'] = 'https://example.invalid/fake.exe'
        self.assertEqual(compatible_release(json.dumps(rows), '0.0.0-preview.8', APP).tag, 'v0.0.0-preview.10')
        self.assertIsNone(compatible_release(json.dumps(rows), '0.0.0', APP))
        rows.append(release('v0.0.1', preview=False))
        self.assertEqual(compatible_release(json.dumps(rows), '0.0.0-preview.8', APP).tag, 'v0.0.1')
        self.assertIsNone(compatible_release(json.dumps(rows), '0.0.1', APP))

    def test_alpha_display_and_upgrade_from_published_preview(self):
        """The published preview detects Alpha 0.001 with the old metadata contract."""
        self.assertEqual(display_version('0.0.1-alpha.1'), 'Alpha 0.001')
        self.assertEqual(display_version('v0.0.1-alpha.1'), 'Alpha 0.001')
        rows = json.dumps([release('v0.0.1-alpha.1')])
        for previous in ('0.0.0-preview.23', '0.0.0-preview.27'):
            self.assertEqual(compatible_release(rows, previous, APP).tag, 'v0.0.1-alpha.1')
        self.assertIsNone(compatible_release(rows, '0.0.1-alpha.1', APP))

    def test_current_release_can_be_verified_without_an_update_prompt(self):
        """Keep the published checksum usable when a release keeps its version."""
        app = QApplication.instance() or QApplication([])
        window = QWidget()
        self.addCleanup(app.processEvents)
        self.addCleanup(window.deleteLater)
        current = '0.0.0-alpha.0'
        rows = [release('v' + current), release('v0.0.0-preview.0')]
        payload = json.dumps(rows).encode()
        self.assertIsNone(compatible_release(payload, current, APP))
        self.assertIsNone(compatible_release(json.dumps(rows[1:]), current, APP, include_current=True))
        controller = AppUpdates(window, APP, current, str, Mock(), Mock(), network_route=lambda: None)
        panel = UpdatesPanel(controller, str)
        panel.setParent(window)
        controller._net = Mock()
        controller._net.get.return_value = reply = MetadataReply(200, payload)
        panel.check.click()
        reply.finished.emit()
        self.assertEqual(controller.release.tag, 'v' + current)
        self.assertFalse(controller.update_available)
        self.assertTrue(panel.verify.isEnabled())
        controller.notify.assert_not_called()
        with patch.object(controller, 'offer') as offer, patch.object(window, 'close') as close:
            controller._finish_close()
            offer.assert_not_called()
            close.assert_called_once()

    def test_deeply_nested_release_response_finishes_deferred_shutdown(self):
        """An invalid JSON reply cannot leave the exit action waiting indefinitely."""
        app = QApplication.instance() or QApplication([])
        window = QWidget()
        self.addCleanup(app.processEvents)
        self.addCleanup(window.deleteLater)
        controller = AppUpdates(window, APP, '0.0.0-alpha.0', str, Mock(), Mock(), network_route=lambda: None)
        controller._net = Mock()
        controller._net.get.return_value = reply = MetadataReply(200, b'[]')
        controller.closing = True
        controller.check()
        with (patch('gui.app_updates.compatible_release', side_effect=RecursionError),
              patch.object(window, 'close') as close):
            reply.finished.emit()
            close.assert_called_once()
        self.assertEqual(controller.status, 'Unable to check GitHub Releases')
        self.assertTrue(controller.exit_ready)

    def test_hash_requires_exact_content_and_size(self):
        """Detect tampering, truncation and appended bytes."""
        content = b'candidate executable'
        metadata = Release('v1.0.1', '', hashlib.sha256(content).hexdigest(), len(content))
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'candidate.exe'
            for payload, expected in ((content, True), (content + b'x', False), (content[:-1], False),
                                      (b'x' + content[1:], False)):
                path.write_bytes(payload)
                self.assertEqual(verify_download(path, metadata), expected)

    def test_json_filters_without_exporting_raw_rendered_lines(self):
        """Exercise versioned export and keep raw display lines private."""
        timestamp = '2026-11-29T12:00:00.000+00:00'
        records = tuple((record(timestamp, event_type, level), 'sensitive-fixture')
                        for event_type, level in [('updates_checked', 'INFO'), ('radio_rejected', 'WARNING')])
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'export.json'
            export_json(path, 'problems', records, 2)
            data = path.read_text(encoding='utf-8')
            exported = json.loads(data)
            self.assertEqual(exported['schema_version'], 1)
            self.assertEqual(exported['overwritten'], 2)
            self.assertEqual([entry['type'] for entry in exported['events']], ['radio_rejected'])
            self.assertIsNotNone(datetime.fromisoformat(exported['events'][0]['timestamp']).tzinfo)
            self.assertNotIn('sensitive-fixture', data)
            export_json(path, 'all', records, 2)
            self.assertEqual(len(json.loads(path.read_text(encoding='utf-8'))['events']), 2)

    def test_attribution_and_notification_throttling(self):
        """Verify nickname toggles, duplicate detection and cooldown."""
        self.assertEqual(own_message('hello', 'Bridge', True).text, 'Bridge: hello')
        self.assertEqual(own_message('Bridge: hello', 'Bridge', True).text, 'Bridge: hello')
        self.assertEqual(own_message('hello', 'Bridge', False).text, 'hello')
        self.assertEqual(own_message('   ', 'Bridge', True).text, '   ')
        throttle = NoticeThrottle()
        key = 'notify_radio_lost'
        self.assertFalse(throttle.allow(key, {}))
        with patch('desktop_notices.time.monotonic', side_effect=[100, 101, 161]):
            self.assertTrue(throttle.allow(key, {key: True}))
            self.assertFalse(throttle.allow(key, {key: True}))
            self.assertTrue(throttle.allow(key, {key: True}))

    def test_bridge_tag_is_independent_and_uses_the_utf8_budget(self):
        """Count each prefix once and reject overflow without altering the text."""
        body = '\u30c6\U0001f642'
        expected = '[bridge] \u041c\u043e\u0441\u0442: ' + body
        limit = len(expected.encode('utf-8'))
        draft = own_message(body, '\u041c\u043e\u0441\u0442', True, show_tag=True)
        self.assertEqual(draft.text, expected)
        self.assertEqual((draft.body_bytes, draft.prefix_bytes), (7, 19))
        self.assertTrue(draft.fits(limit))
        self.assertFalse(draft.fits(limit - 1))
        self.assertEqual(own_message(body, '\u041c\u043e\u0441\u0442', False, show_tag=True).text, '[bridge] ' + body)
        self.assertEqual(own_message(body, '\u041c\u043e\u0441\u0442', False).text, body)
        manual = own_message(expected, '\u041c\u043e\u0441\u0442', True, show_tag=True)
        self.assertEqual((manual.text, manual.prefix_bytes), (expected, 0))
        manual_tag = own_message('[BRIDGE] ' + body, '\u041c\u043e\u0441\u0442', True, show_tag=True)
        self.assertEqual((manual_tag.text, manual_tag.prefix_bytes), ('[BRIDGE] \u041c\u043e\u0441\u0442: ' + body, 10))
        empty = own_message('', '\u041c\u043e\u0441\u0442', True, show_tag=True)
        self.assertFalse(empty.fits(200))
        self.assertEqual(empty.counter(200), 'Text 0/181 UTF-8 bytes · tag and nickname 19 bytes')

    def test_etag_is_read_by_qt_and_reused_after_a_not_modified_response(self):
        """Drive a successful result and a conditional hit through real Qt header access."""
        app = QApplication.instance() or QApplication([])
        window = QWidget()
        controller = AppUpdates(window, APP, '0.0.0-preview.1', str, Mock(), Mock(), network_route=lambda: None)
        controller._net = Mock()
        initial = MetadataReply(200, json.dumps([release('v0.0.0-preview.2')]).encode())
        initial.setRawHeader(b'ETag', b'W/"fixture"')
        controller._net.get.return_value = initial
        controller.check()
        sent = controller._net.get.call_args.args[0]
        self.assertFalse(sent.hasRawHeader('Authorization'))
        self.assertFalse(sent.hasRawHeader('If-None-Match'))
        initial.finished.emit()
        self.assertEqual(controller.release.tag, 'v0.0.0-preview.2')
        unchanged = MetadataReply(304)
        controller._net.get.return_value = unchanged
        controller.check()
        sent = controller._net.get.call_args.args[0]
        self.assertEqual(bytes(sent.rawHeader('If-None-Match')), b'W/"fixture"')
        unchanged.finished.emit()
        self.assertEqual(controller.release.tag, 'v0.0.0-preview.2')
        window.deleteLater()
        app.processEvents()

    def test_disabled_automatic_check_persists_and_manual_check_remains_available(self):
        """Reopen the stored preference and prove exit sends no automatic request."""
        app = QApplication.instance() or QApplication([])
        window = QWidget()
        with tempfile.TemporaryDirectory() as directory:
            path = str(Path(directory) / 'updates.ini')
            settings = QSettings(path, QSettings.Format.IniFormat)
            controller = AppUpdates(window, APP, '0.0.0-preview.8', str, Mock(), Mock(), settings)
            controller.set_automatic_checks(False)
            reopened = AppUpdates(window, APP, '0.0.0-preview.8', str, Mock(), Mock(),
                                  QSettings(path, QSettings.Format.IniFormat), network_route=lambda: None)
            reopened._net = Mock()
            self.assertFalse(reopened.defer_close())
            self.assertFalse(reopened._close_delay.isActive())
            reopened._net.get.assert_not_called()
            reopened._net.get.return_value = MetadataReply(200, b'[]')
            reopened.check()
            reopened._net.get.assert_called_once()
            reopened._reply.finished.emit()
            reopened.set_automatic_checks(True)
            self.assertTrue(reopened.defer_close())
            reopened.bypass_close_check()
        window.deleteLater()
        app.processEvents()

    def test_clean_close_delays_the_request_and_system_shutdown_cancels_it(self):
        """Check the timer and terminal shutdown bypass without touching the network."""
        app = QApplication.instance() or QApplication([])
        window = QWidget()
        controller = AppUpdates(window, APP, '0.0.0-preview.8', str, Mock(), Mock(), network_route=lambda: None)
        controller.automatic_checks = True
        with patch.object(controller, 'check') as check:
            self.assertTrue(controller.defer_close())
            self.assertEqual(controller._close_delay.interval(), 5000)
            self.assertTrue(controller._close_delay.isActive())
            check.assert_not_called()
            controller.bypass_close_check()
            self.assertFalse(controller._close_delay.isActive())
            self.assertFalse(controller.defer_close())
            check.assert_not_called()
        window.deleteLater()
        app.processEvents()

