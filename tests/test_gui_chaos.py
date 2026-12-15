"""Exercise chaotic Qt actions and stale history responses without touching radios or login settings."""
import os
os.environ['QT_QPA_PLATFORM'] = 'offscreen'

import copy
from pathlib import Path
import random
import tempfile
import unittest
from unittest.mock import patch

from PySide6.QtCore import QObject, Qt, QTimer, Signal
from PySide6.QtGui import QFontDatabase, QPalette
from PySide6.QtWidgets import QApplication, QMessageBox

from app_profile import AppProfile
from gui.window import MainWindow


class DesktopFixture:
    """Prevent GUI tests from changing tray/power/login behavior on the developer machine."""

    def __init__(self, window):
        """Retain only the committed desktop preference snapshot."""
        self.preferences = {}

    def apply(self, values):
        """Apply an inert preference snapshot for widget assertions."""
        self.preferences = dict(values)

    def close(self):
        """Provide the normal desktop cleanup boundary without native calls."""

    def notify(self):
        """Suppress operating-system notifications during automated tests."""


class WorkerFixture(QObject):
    """Return deterministic queued results while preserving the actual GUI signal boundary."""
    event = Signal(dict)
    completed = Signal(int, object, str)

    def __init__(self, root, profile):
        """Provide same-name contacts with different identities and one explicit PKI peer."""
        super().__init__()
        self.profile = profile
        self.commands = []
        self.sequence = 0
        self.state = dict(kind='state', client=dict(nickname='Fixture', authorId='local-author'),
            contacts=[dict(contactId=index + 1, author=dict(id='author-' + name, name='same-name'),
                           connected=True, verified=False) for index, name in enumerate(('A', 'B'))],
            pending=[], tor=dict(status='disconnected', transport='direct', progress=0),
            radio=dict(connected=True, radio_id=10, nodes=[dict(id=20, name='Radio peer', key='fixture-key')],
                       statistics=dict(attempts=0, submitted=0, confirmed=0, failed=0, pending=0)),
            bridge=dict(active=False, route=None, direction='both', mode='automatic', interval=60, queued=0))

    def start(self):
        """Emit native-ready and state records after all widgets have been constructed."""
        self.event.emit(dict(kind='ready', nickname='Fixture', authorId='local-author'))
        self.event.emit(copy.deepcopy(self.state))

    def submit(self, command, *args):
        """Queue a finite fake result without executing an SDK or a real native mutation."""
        self.sequence += 1
        token = self.sequence
        self.commands.append((command, copy.deepcopy(args)))
        result = {}
        if command == 'read_private':
            author = args[0]['author']['id']
            result = [dict(local=False, text='history-' + author)]
        elif command == 'add_remote_contact':
            result = dict(added=True)
        elif command == 'request':
            method, path = args[:2]
            if path == 'contacts/add/link':
                result = dict(link='briar://' + 'a' * 80)
            elif path == 'forums':
                result = [dict(id='forum-A', name='Forum A'), dict(id='forum-B', name='Forum B')]
            elif path.startswith('bridge/forum/posts?'):
                result = [dict(author='Fixture', text=path.split('=', 1)[1])]
            elif path == 'blogs/posts':
                result = [dict(author=dict(name='Fixture'), text='blog')]
        elif command == 'search':
            self.state['radio']['connected'] = False
            result = [dict(kind=args[0], address='fixture-' + args[0], label='Fixture radio')]
        elif command == 'clear_radio':
            self.state['radio']['connected'] = False
        elif command == 'select_radio':
            self.state['radio']['connected'] = True
        elif command == 'activate_profile':
            result = copy.deepcopy(self.state['radio'])
        elif command == 'start_bridge':
            self.state['bridge']['active'] = True
        elif command == 'stop_bridge':
            self.state['bridge']['active'] = False
        elif command == 'apply':
            self.profile.values.update(copy.deepcopy(args[0]))
            result = copy.deepcopy(args[0])
        elif command == 'delete_contact':
            result = dict(deleted=True)
        elif command == 'language':
            self.profile.values['language'] = args[0]
            result = True

        def deliver():
            """Preserve asynchronous completion ordering, including stale-selection results."""
            self.completed.emit(token, result, '')
            self.event.emit(copy.deepcopy(self.state))

        QTimer.singleShot(0, deliver)
        return token

    def export_log(self):
        """Return only an anonymous fixture event for export-view tests."""
        return 'fixture_event\n'

    def shutdown(self, wipe=False):
        """Complete the normal GUI terminal-close path without native resources."""
        self.event.emit(dict(kind='closed', wiped=wipe))


class GuiChaosTests(unittest.TestCase):
    """Check identity selection, pending settings and seeded random interaction against actual widgets."""

    @classmethod
    def setUpClass(cls):
        """Create one offscreen application for the complete Qt test group."""
        cls.app = QApplication.instance() or QApplication([])
        QFontDatabase.addApplicationFont('C:/Windows/Fonts/consola.ttf')

    def setUp(self):
        """Construct a protected temporary profile with no native protocol side effects."""
        self.temp = tempfile.TemporaryDirectory()
        self.profile = AppProfile(Path(self.temp.name) / 'profile')
        self.profile.load()
        self.profile.values['ui_theme'] = 'dark'  # Explicit fixture palette; product default is independent.
        self.patches = [patch('gui.window.EngineWorker', WorkerFixture),
                        patch('gui.window.DesktopController', DesktopFixture),
                        patch.object(QMessageBox, 'question', return_value=QMessageBox.StandardButton.Yes),
                        patch.object(QMessageBox, 'exec', return_value=QMessageBox.StandardButton.Yes)]
        self.dialog = None
        for replacement in self.patches:
            result = replacement.start()
            if replacement is self.patches[-1]:
                self.dialog = result
        self.window = MainWindow(Path(__file__).resolve().parents[1], self.profile)
        self.pump()

    def pump(self):
        """Drain queued Qt callbacks without sleeps or external application interaction."""
        for _ in range(4):
            self.app.processEvents()

    def apply_radio_card(self, peer=None, channel=None):
        """Apply an explicitly selected radio card using the inert native worker."""
        card = self.window.dashboard.nodes['primary']
        selection = dict(kind='serial', address='INERT-COM', label='Inert radio')
        card.add_devices([selection])
        card.endpoint.setCurrentIndex(card.endpoint_index(selection))
        card.result(self.window.state['radio'])
        card.peer.setCurrentIndex(card.peer.findData(peer))
        card.channel.setCurrentIndex(card.channel.findData(channel))
        card.use.click()
        self.pump()
        return card

    def test_remote_contact_form_submits_both_fields_and_closes_only_after_success(self):
        """Dispatch one retained draft through the actual window command path, without a second prompt."""
        import base64
        from shiboken6 import isValid
        link = 'briar://' + base64.b32encode(b'\x00' + bytes(range(1, 33))).decode().lower().rstrip('=')
        self.window._add_contact()
        dialog = self.window._remote_contact_dialog
        self.window._add_contact()
        self.assertIs(self.window._remote_contact_dialog, dialog)
        dialog.link.setText(link)
        self.assertTrue(dialog.add.isEnabled())
        dialog.alias.setText('')
        self.assertFalse(dialog.add.isEnabled())
        dialog.alias.setText('Test contact')
        dialog.add.click()
        self.assertFalse(dialog.link.isEnabled())
        commands = [row for row in self.window.worker.commands if row[0] == 'add_remote_contact']
        self.assertEqual(commands, [('add_remote_contact', (link, 'Test contact'))])
        self.pump()
        self.assertTrue(not isValid(dialog) or not dialog.isVisible())

    def tearDown(self):
        """Close widgets before removing the owned profile and restoring patched boundaries."""
        self.window._force_close = True
        self.window.close()
        self.pump()
        self.window.deleteLater()
        self.pump()
        self.profile.wipe()
        for replacement in reversed(self.patches):
            replacement.stop()
        self.temp.cleanup()

    def test_same_name_contacts_require_separate_once_per_key_confirmation(self):
        """Equal nicknames cannot merge checkbox choice or session confirmation ownership."""
        roster = self.window.bridge_contacts
        roster.item(0).setCheckState(Qt.CheckState.Checked)
        roster.item(1).setCheckState(Qt.CheckState.Checked)
        roster.item(0).setCheckState(Qt.CheckState.Checked)
        self.assertEqual(self.dialog.call_count, 2)
        self.assertEqual(self.window._bridge_choice, 'author-A')
        self.assertEqual(roster.item(1).checkState(), Qt.CheckState.Unchecked)

    def test_recipient_search_preserves_identity_and_survives_node_refresh(self):
        """Searching equal-name nodes must not select a result or change the chosen radio identity."""
        self.window.state['radio']['nodes'] = [dict(id=0xa1b2, name='Same name', key='first-key'),
                                               dict(id=0xb2c3, name='Same name', key='second-key')]
        self.window._render()
        self.assertIsNone(self.window.nodes.currentData())
        self.window.nodes.setCurrentIndex(self.window.nodes.findData(0xa1b2))
        self.window.node_search.setText('B2C3')
        self.assertTrue(self.window.nodes.view().isRowHidden(0))
        self.assertFalse(self.window.nodes.view().isRowHidden(1))
        self.assertEqual(self.window.nodes.currentData(), 0xa1b2)
        self.window.state['radio']['nodes'].append(dict(id=0x1234, name='New node', key='third-key'))
        self.window._render()
        self.assertEqual(self.window.node_search.text(), 'B2C3')
        self.assertTrue(self.window.nodes.view().isRowHidden(2))
        self.assertEqual(self.window.nodes.currentData(), 0xa1b2)
        self.window.node_search.setText(str(0xa1b2))
        self.assertFalse(self.window.nodes.view().isRowHidden(0))
        self.assertTrue(self.window.nodes.view().isRowHidden(1))
        self.window.node_search.setText('same NAME')
        self.assertFalse(self.window.nodes.view().isRowHidden(0))
        self.assertFalse(self.window.nodes.view().isRowHidden(1))
        self.window.node_search.clear()
        self.assertEqual(self.window.nodes.currentData(), 0xa1b2)

    def test_late_private_history_cannot_populate_another_contact(self):
        """A response for A is discarded when the user selects B before it completes."""
        self.window.private.list.setCurrentRow(0)
        self.window.private.list.setCurrentRow(1)
        self.pump()
        self.assertNotIn('history-author-A', self.window.private.transcript.toPlainText())
        self.window._load_private()
        self.pump()
        self.assertIn('history-author-B', self.window.private.transcript.toPlainText())

    def test_edits_during_apply_remain_pending(self):
        """An earlier successful submission cannot mark newer form edits as already committed."""
        self.window.lan.setChecked(False)
        self.window._apply()
        self.window.lan.setChecked(True)
        self.pump()
        self.assertTrue(self.window.apply.isEnabled())
        self.window.lan.setChecked(False)
        self.assertFalse(self.window.apply.isEnabled())

    def test_channel_choices_require_apply_and_do_not_start_tor(self):
        """Keep channel permission controls in Settings and preserve explicit Tor connection."""
        self.assertTrue(self.window.lan.isChecked())
        self.assertTrue(self.window.bluetooth.isChecked())
        self.assertTrue(self.window.internet.isChecked())
        self.assertFalse(self.window.apply.isEnabled())
        self.window.internet.setChecked(False)
        self.assertTrue(self.window.apply.isEnabled())
        self.assertFalse(self.window.connect_tor_button.isEnabled())
        self.window._apply()
        self.pump()
        self.assertFalse(self.window.apply.isEnabled())
        self.assertFalse(self.profile.values['internet'])
        self.window._connect_tor()
        self.assertNotIn('tor_connect', [row[0] for row in self.window.worker.commands])
        self.window.internet.setChecked(True)
        self.window._apply()
        self.pump()
        self.assertTrue(self.window.connect_tor_button.isEnabled())
        self.assertNotIn('tor_connect', [row[0] for row in self.window.worker.commands])


    def test_connect_tor_button_waits_for_core_and_submits_committed_transport(self):
        """Click the real control before and after native readiness without starting Tor."""
        window = self.window
        window._ready = False
        window._dirty()
        before = len(window.worker.commands)
        self.assertFalse(window.connect_tor_button.isEnabled())
        window.connect_tor_button.click()
        self.assertEqual(len(window.worker.commands), before)
        window._event(dict(kind='ready', nickname='Fixture', authorId='Fixture author'))
        self.assertTrue(window.connect_tor_button.isEnabled())
        window.connect_tor_button.click()
        self.assertIn(('tor_connect', (window._settings_saved['tor_transport'],
                                      window._settings_saved['tor_bridges'])), window.worker.commands)

    def test_language_changes_preserve_identity_content_and_route_values(self):
        """Translate chrome without altering message text, contact names or transport enum values."""
        original_tabs = [self.window.tabs.tabText(index) for index in range(self.window.tabs.count())]
        self.window.private.compose.setPlainText('Send \u041f\u0440\u0438\u0432\u0435\u0442 🛰')
        self.window.private.transcript.setPlainText('Message: original participant content')
        choices = (self.window.direction.currentData(), self.window.mode.currentData(), self.window.transport.currentData())
        identity = self.window.identity.text()
        for code in ('ru', 'zh', 'fa', 'en'):
            self.window.language.setCurrentIndex(self.window.language.findData(code))
            self.pump()
            self.assertEqual(self.window.private.compose.toPlainText(), 'Send \u041f\u0440\u0438\u0432\u0435\u0442 🛰')
            self.assertEqual(self.window.private.transcript.toPlainText(), 'Message: original participant content')
            self.assertEqual(choices, (self.window.direction.currentData(), self.window.mode.currentData(), self.window.transport.currentData()))
            self.assertEqual(self.window.identity.text(), identity)
            self.assertFalse(self.window.apply.isEnabled())
        self.assertEqual(original_tabs, [self.window.tabs.tabText(index) for index in range(self.window.tabs.count())])

    def test_connected_bluetooth_does_not_display_losing_attempt_as_channel_failure(self):
        """A parallel outbound setup failure must not label an authenticated incoming channel failed."""
        self.window.state['client']['channels'] = dict(bluetooth=dict(allowed=True, available=True,
            state='ACTIVE', hardware='READY', lastFailure='connect_failed', connectedContacts=1))
        self.window._render()
        self.assertNotIn('connect failed', self.window.bluetooth_state.text())
        self.assertIn('connected contacts: 1', self.window.bluetooth_state.text())
        self.assertNotIn('connect failed', self.window.status_view.toPlainText())
        self.window.state['client']['channels']['bluetooth']['connectedContacts'] = 0
        self.window._render()
        self.assertIn('connect failed', self.window.bluetooth_state.text())
        self.assertIn('connected contacts: 0', self.window.bluetooth_state.text())

    def test_channel_status_does_not_claim_unsupported_bluetooth(self):
        """Render native availability separately from checked permissions and peer counts."""
        self.window.state['client']['channels'] = dict(
            lan=dict(allowed=True, available=True, state='ACTIVE', connectedContacts=2),
            bluetooth=dict(allowed=True, available=False, state='UNAVAILABLE', connectedContacts=0),
            internet=dict(allowed=False, available=True, state='DISABLED', connectedContacts=0))
        self.window._render()
        text = self.window.status_view.toPlainText()
        self.assertIn('Wi-Fi / LAN: active · connected contacts: 2', text)
        self.assertIn('Bluetooth: unavailable in this Windows backend', text)
        self.assertIn('Internet (Tor): disabled in settings', text)


    def test_forum_transcript_hides_the_bridge_origin_and_keeps_attribution(self):
        """Display the selected forum without changing the native message or its origin."""
        window = self.window
        window._rows(window.forums.list, [dict(id='forum-fixture', name='Forum fixture')],
                     'id', lambda row: row['name'])
        wrapped = '[MB1:' + 'a' * 24 + ':1/1] [meshtastic] Remote: 👍'
        posts = [dict(author='Gateway', text=wrapped)]
        with patch.object(window, 'call', side_effect=lambda *args, done=None: done(posts, None)):
            window.forums.list.setCurrentRow(0)
            window._load_forum()
        self.assertIn('Gateway: [meshtastic] Remote: 👍', window.forums.transcript.toPlainText())
        self.assertNotIn('[MB1:', window.forums.transcript.toPlainText())
        self.assertEqual(posts[0]['text'], wrapped)

    def test_contacts_include_unsaved_forum_authors_and_radio_nodes(self):
        """Show forwarding-eligible observed identities with only their block action enabled."""
        window = self.window
        window.state['public_authors'] = {'forum-author': 'Forum Writer'}
        window.meshtastic_chat.state['nodes'] = [dict(id=0xb2c3, name='Radio')]
        window._refresh_contact_targets()
        for key in ('forum-author', '!0000b2c3'):
            window.contact_book.search.setText(key)
            item = next(window.contact_book.list.item(index) for index in range(window.contact_book.list.count())
                        if not window.contact_book.list.item(index).isHidden())
            window.contact_book.list.setCurrentItem(item)
            self.assertTrue(window.contact_book.block.isEnabled())
            self.assertFalse(window.contact_book.delete.isEnabled())
        window.contact_book.block.click()
        self.assertIn(('block', ('!0000b2c3', True)), window.worker.commands)

    def test_bridge_origin_tag_updates_every_composer_and_radio_limit(self):
        """Exercise public, private, blog and radio composers from the actual Settings toggle."""
        window = self.window
        controls = window.public_controls
        controls.show_nickname.setChecked(False)
        panels = (window.private, window.forums, window.blogs)
        for panel in panels:
            panel.compose.setPlainText('\U0001f642')
        radio = window.meshtastic_chat
        radio.compose.setPlainText('\U0001f642')
        controls.show_tag.click()
        for panel in panels:
            self.assertEqual(panel.count.text(), 'Text 4/4087 UTF-8 bytes · tag and nickname 9 bytes')
        self.assertEqual(radio.count.text(), 'Text 4/191 UTF-8 bytes · tag and nickname 9 bytes')
        window.private.list.setCurrentRow(0)
        window.private.send.click()
        sends = [args for command, args in window.worker.commands if command == 'send_private']
        self.assertEqual(sends[-1][1], '[bridge] \U0001f642')
        body = '\u00e9' * 95 + 'a'
        radio.state = dict(connected=True, radio_id='fixture', nodes=[dict(id='!fixture', key='key')])
        with patch.object(radio, '_submit') as submit:
            for target, key in ((dict(kind='channel', index=0), ''),
                                (dict(kind='dm', node='!fixture'), 'key')):
                radio.target = target
                radio.compose.setPlainText(body + 'a')
                self.assertFalse(radio.send.isEnabled())
                self.assertEqual(radio.count.text(),
                                 'Text 192/191 UTF-8 bytes · tag and nickname 9 bytes\nShorten text by 1 B')
                radio._send()
                submit.assert_not_called()
                self.assertEqual(radio.compose.toPlainText(), body + 'a')
                radio.compose.setPlainText(body)
                self.assertTrue(radio.send.isEnabled())
                radio.send.click()
                submit.assert_called_once_with('send', target, '[bridge] ' + body, 'fixture', key)
                submit.reset_mock()
        controls.show_tag.click()
        self.assertEqual(window.blogs.count.text(), 'Text 4/4096 UTF-8 bytes · tag and nickname 0 bytes')

    def test_seeded_chaotic_interaction(self):
        """Run 1,000 mixed widget operations and keep identity selections and callbacks bounded."""
        rng = random.Random(207021)
        errors = []
        original_hook = __import__('sys').excepthook
        __import__('sys').excepthook = lambda kind, error, trace: errors.append(kind.__name__)
        try:
            for _ in range(1000):
                action = rng.randrange(10)
                if action == 0:
                    self.window.tabs.setCurrentIndex(rng.randrange(self.window.tabs.count()))
                elif action == 1:
                    self.window.resize(rng.randrange(960, 1450), rng.randrange(620, 920))
                elif action == 2:
                    self.window.private.list.setCurrentRow(rng.randrange(2))
                elif action == 3:
                    self.window.private.compose.setPlainText(rng.choice(('', 'A🙂\u0411', '<script>alert(1)</script>', 'line\nline')))
                elif action == 4:
                    self.window.direction.setCurrentIndex(rng.randrange(3))
                    self.window.mode.setCurrentIndex(rng.randrange(3))
                elif action == 5:
                    self.window.lan.toggle()
                elif action == 6:
                    self.window._search(rng.choice(('wifi', 'serial', 'ble')))
                elif action == 7:
                    self.window.bridge_contacts.item(rng.randrange(2)).setCheckState(Qt.CheckState.Checked)
                elif action == 8:
                    self.window.call('stop_bridge')
                else:
                    self.window._refresh_chat()
                self.pump()
                self.assertLessEqual(len(self.window.callbacks), 8)
                self.assertLessEqual(sum(self.window.bridge_contacts.item(index).checkState() == Qt.CheckState.Checked for index in range(2)), 1)
            self.window.private.compose.setPlainText('A🙂\u0411')
            payload = self.window._own_text(self.window.private.compose.toPlainText())
            self.assertEqual(self.window.private.count.text(),
                             payload.counter(4096))
            self.window.public_controls.show_nickname.setChecked(False)
            self.assertEqual(self.window.private.count.text(), 'Text 7/4096 UTF-8 bytes · tag and nickname 0 bytes')
            self.assertEqual(errors, [])
        finally:
            __import__('sys').excepthook = original_hook

    def test_bridge_readiness_header_tracks_choices_keys_blocks_and_running(self):
        """Actual selection signals and native changes must agree with button state and header color."""
        from gui.widgets.common import OK, ERROR
        self.assertEqual(self.window.start_button.objectName(), 'Primary')
        self.assertEqual(self.window.stop_button.objectName(), 'Primary')
        self.assertFalse(self.window.start_button.isEnabled())
        self.assertFalse(self.window.stop_button.isEnabled())
        self.assertEqual(ERROR, self.window.headline.palette().color(QPalette.ColorRole.WindowText).name())
        self.window.bridge_contacts.item(0).setCheckState(Qt.CheckState.Checked)
        self.assertFalse(self.window.start_button.isEnabled())
        self.assertIn('Select a Meshtastic recipient', self.window.headline.text())
        card = self.apply_radio_card(peer=20)
        self.assertTrue(self.window.start_button.isEnabled())
        self.assertIn(card.peer.currentText(), self.window.dashboard.selection_summary.text())
        self.assertEqual(OK, self.window.headline.palette().color(QPalette.ColorRole.WindowText).name())
        self.window.state['radio']['nodes'][0]['key'] = ''
        self.window._render()
        self.assertFalse(self.window.start_button.isEnabled())
        self.assertIn('Select a Meshtastic recipient', self.window.headline.text())
        self.window.state['radio']['nodes'][0]['key'] = 'fixture-key'
        self.profile.values['blocked'] = ['author-A']
        self.window._render()
        self.assertFalse(self.window.start_button.isEnabled())
        self.assertIn('blocked from forwarding', self.window.headline.text())
        self.profile.values['blocked'] = []
        self.window._render()
        self.window.start_button.click()
        self.pump()
        self.assertFalse(self.window.start_button.isEnabled())
        self.assertTrue(self.window.stop_button.isEnabled())
        self.assertEqual(OK, self.window.headline.palette().color(QPalette.ColorRole.WindowText).name())
        self.window.stop_button.click()
        self.pump()
        self.assertTrue(self.window.start_button.isEnabled())
        self.assertFalse(self.window.stop_button.isEnabled())
        self.window.state['radio']['connected'] = False
        self.window._render()
        self.assertFalse(self.window.start_button.isEnabled())
        self.assertEqual(ERROR, self.window.headline.palette().color(QPalette.ColorRole.WindowText).name())
        self.assertIn('Use for bridge', self.window.headline.text())

    def test_start_stop_buttons_cover_every_supported_policy(self):
        """Exercise real action buttons and locked controls for all nine private policies."""
        self.window.bridge_contacts.item(0).setCheckState(Qt.CheckState.Checked)
        self.apply_radio_card(peer=20)
        for direction in ('radio', 'briar', 'both'):
            for mode in ('automatic', 'interval', 'once'):
                with self.subTest(direction=direction, mode=mode):
                    self.window.direction.setCurrentIndex(self.window.direction.findData(direction))
                    self.window.mode.setCurrentIndex(self.window.mode.findData(mode))
                    self.window._render()
                    self.assertTrue(self.window.start_button.isEnabled())
                    count = sum(command == 'start_bridge' for command, _ in self.window.worker.commands)
                    self.window.start_button.click()
                    self.pump()
                    starts = [args for command, args in self.window.worker.commands if command == 'start_bridge']
                    self.assertEqual(len(starts), count + 1)
                    self.assertEqual(starts[-1][1:4], (20, direction, mode))
                    self.assertEqual(len(starts[-1]), 6)
                    self.assertFalse(self.window.start_button.isEnabled())
                    self.assertTrue(self.window.stop_button.isEnabled())
                    for widget in (self.window.nodes, self.window.node_search, self.window.mode,
                                   self.window.direction, self.window.bridge_contacts):
                        self.assertFalse(widget.isEnabled())
                    self.assertTrue(self.window.private.compose.isEnabled())
                    self.assertTrue(self.window.forums.compose.isEnabled())
                    self.assertTrue(self.window.blogs.compose.isEnabled())
                    self.window.start_button.click()
                    self.window.stop_button.click()
                    self.pump()
                    self.assertFalse(self.window.stop_button.isEnabled())
                    self.assertTrue(self.window.start_button.isEnabled())
                    self.assertTrue(self.window.nodes.isEnabled())

    def test_pending_start_rejects_another_start_and_can_be_stopped(self):
        """Keep Stop available during activation and ignore a previous completion after stopping."""
        window = self.window
        window.bridge_contacts.item(0).setCheckState(Qt.CheckState.Checked)
        self.apply_radio_card(peer=20)
        with patch.object(window, 'call', return_value=1) as call:
            window.start_button.click()
            first = next(item.kwargs['done'] for item in call.call_args_list if item.args[0] == 'start_bridge')
            self.assertFalse(window.start_button.isEnabled())
            self.assertTrue(window.stop_button.isEnabled())
            window.start_button.click()
            self.assertEqual(sum(item.args[0] == 'start_bridge' for item in call.call_args_list), 1)
            self.assertFalse(window.nodes.isEnabled())
            window.stop_button.click()
            stop = next(item.kwargs['done'] for item in call.call_args_list if item.args[0] == 'stop_bridge')
            self.assertFalse(window.start_button.isEnabled())
            self.assertFalse(window.stop_button.isEnabled())
            stop(dict(active=False, private_active=False, public_active=False, resume_pending=False), '')
            self.assertTrue(window.start_button.isEnabled())
            window.start_button.click()
            first(dict(active=True, private_active=True), '')
            self.assertFalse(window.state['bridge']['active'])
            self.assertTrue(window.stop_button.isEnabled())

    def test_native_send_clears_only_the_unedited_draft_for_its_target(self):
        """Each editor rejects repeated clicks and keeps edits made before native completion."""
        window = self.window
        window.tabs.setCurrentWidget(window.forums)
        self.pump()
        cases = (('private', 'send_private'), ('forums', 'request'), ('blogs', 'request'))
        for name, command in cases:
            with self.subTest(panel=name):
                panel = getattr(window, name)
                if panel is not window.blogs:
                    panel.list.clearSelection()
                    panel.list.setCurrentRow(-1)
                panel.compose.setPlainText('Old draft')
                if panel is not window.blogs:
                    self.assertFalse(panel.send.isEnabled())
                    panel.list.setCurrentRow(0)
                self.assertTrue(panel.send.isEnabled())
                with patch.object(window, 'call', return_value=1) as call:
                    panel.send.click()
                    panel.send.click()
                    self.assertEqual(call.call_count, 1)
                    self.assertEqual(call.call_args.args[0], command)
                    first = call.call_args.kwargs['done']
                    panel.compose.setPlainText('New draft')
                    self.assertFalse(panel.send.isEnabled())
                    first({}, '')
                    self.assertEqual(panel.compose.toPlainText(), 'New draft')
                    panel.send.click()
                    call.call_args.kwargs['done'](None, 'operation_failed')
                    self.assertEqual(panel.compose.toPlainText(), 'New draft')
                    panel.send.click()
                    call.call_args.kwargs['done']({}, '')
                    self.assertFalse(panel.compose.toPlainText())

    def test_native_send_keeps_draft_when_the_recipient_changes(self):
        """An old contact's completion cannot clear the draft while viewing another contact."""
        window, panel = self.window, self.window.private
        panel.list.setCurrentRow(0)
        panel.compose.setPlainText('Entered draft')
        with patch.object(window, 'call', return_value=1) as call:
            panel.send.click()
            finish = call.call_args.kwargs['done']
            panel.list.setCurrentRow(1)
            self.assertFalse(panel.compose.toPlainText())
            self.assertFalse(panel.send.isEnabled())
            panel.compose.setPlainText('Draft for second contact')
            self.assertTrue(panel.send.isEnabled())
            finish({}, '')
            self.assertEqual(panel.compose.toPlainText(), 'Draft for second contact')
        window._event(dict(kind='startup_failed'))
        self.assertFalse(panel.send.isEnabled())

    def test_native_chat_drafts_do_not_cross_a_replaced_or_changed_recipient(self):
        """A reissued numeric contact ID or a new forum selection must clear a prior draft."""
        window = self.window
        panel = window.private
        panel.list.setCurrentRow(0)
        panel.compose.setPlainText('Original contact draft')
        replacement = copy.deepcopy(window.state)
        replacement['contacts'][0]['author']['id'] = 'author-replacement'
        window._event(replacement)
        self.assertFalse(panel.compose.toPlainText())
        self.assertFalse(panel.send.isEnabled())
        window.tabs.setCurrentWidget(window.forums)
        self.pump()
        panel = window.forums
        panel.list.setCurrentRow(0)
        panel.compose.setPlainText('Original forum draft')
        panel.list.setCurrentRow(1)
        self.assertFalse(panel.compose.toPlainText())
        self.assertFalse(panel.send.isEnabled())

    def test_contact_and_forum_search_survive_roster_refresh_without_changing_selection(self):
        """Search full identities across equal nicknames and keep filters after live updates."""
        self.window.state['contacts'][1]['connected'] = True
        self.window._render()
        self.window.contact_search.setText('author-B')
        self.window.private.filter.setText('author-B')
        for roster in (self.window.bridge_contacts, self.window.private.list):
            self.assertTrue(roster.item(0).isHidden())
            self.assertFalse(roster.item(1).isHidden())
        self.window.state['contacts'][0]['connected'] = False
        self.window._render()
        self.assertEqual(self.window.bridge_contacts.count(), 1)
        self.assertFalse(self.window.bridge_contacts.item(0).isHidden())
        self.assertTrue(self.window.private.list.item(0).isHidden())
        self.assertFalse(self.window.private.list.item(1).isHidden())
        self.assertIsNone(self.window._bridge_choice)
        self.window.forums.filter.setText('forum-B')
        self.window._rows(self.window.forums.list, [dict(id='forum-A', name='Same'), dict(id='forum-B', name='Same')], 'id', lambda row: row['name'])
        self.assertTrue(self.window.forums.list.item(0).isHidden())
        self.assertFalse(self.window.forums.list.item(1).isHidden())

    def test_blog_feed_search_filters_author_or_text_without_sending(self):
        """The administrator can find authors or post text without creating a bridge source."""
        self.window.tabs.setCurrentWidget(self.window.blogs)
        self.pump()
        before = len(self.window.worker.commands)
        self.window._blog_posts = [dict(author=dict(name='Same', id='author-A'), text='first'),
                                   dict(author=dict(name='Same', id='author-B'), text='second')]
        self.window.blogs.filter.setText('author-B')
        self.assertEqual(self.window.blogs.transcript.toPlainText(), 'Same: second')
        self.window.blogs.filter.setText('first')
        self.assertEqual(self.window.blogs.transcript.toPlainText(), 'Same: first')
        self.assertEqual(len(self.window.worker.commands), before)
        self.assertIsNone(self.window._bridge_choice)

    def test_bridge_recipient_popup_opens_from_the_field_center(self):
        """The visible node card lets operators select a recipient before enabling the route."""
        from PySide6.QtTest import QTest
        card = self.window.dashboard.nodes['primary']
        selection = dict(kind='serial', address='INERT-COM', label='Inert radio')
        card.add_devices([selection])
        card.endpoint.setCurrentIndex(card.endpoint.findData(selection))
        card.result(self.window.state['radio'])
        self.window.show()
        self.window.tabs.setCurrentIndex(0)
        self.pump()
        self.assertFalse(self.window.private_switch.isEnabled())
        QTest.mouseClick(card.peer, Qt.MouseButton.LeftButton, pos=card.peer.rect().center())
        self.pump()
        self.assertTrue(card.peer.view().isVisible())
        card.peer.hidePopup()
        self.assertIsNone(card.peer.currentData())

    def test_closed_queue_reviews_release_retained_dialog_data(self):
        """Repeated queue reviews drop the dialog and its plaintext view after dismissal."""
        from PySide6.QtCore import QCoreApplication, QEvent
        from PySide6.QtWidgets import QDialog
        row = dict(direction='radio', state='queued', text='fixture', operation='operation-A')
        initial = len(self.window.findChildren(QDialog))
        with patch.object(QDialog, 'exec', return_value=QDialog.DialogCode.Rejected):
            for _ in range(10):
                self.window._review_queue([row], '')
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.assertEqual(len(self.window.findChildren(QDialog)), initial)

    def test_offline_user_actions_do_not_lock_contact_edits_or_chat_polling(self):
        """A temporarily unavailable client leaves controls usable after it recovers."""
        window = self.window
        book = window.contact_book
        book.set_rows([dict(key='author-A', name='Test author', contactId=1, note='')])
        book.list.setCurrentRow(0)
        book.notes.setPlainText('Unsent note')
        window._rows(window.forums.list, [dict(id='forum-1', name='Test forum')], 'id', lambda row: row['name'])
        window._ready = False
        with patch.object(window, 'call') as call:
            book.save_note.click()
            book.block.click()
            window.private.list.setCurrentRow(0)
            window.forums.list.setCurrentRow(0)
            call.assert_not_called()
            self.assertFalse(book.pending or window._chat_poll or window._forum_poll)
            self.assertEqual(book.notes.toPlainText(), 'Unsent note')
            window._ready = True
            window._load_private()
            window._load_forum()
            book.save_note.click()
            self.assertEqual([item.args[0] for item in call.call_args_list], ['read_private', 'request', 'request'])

    def test_bridge_offers_only_contacts_while_admin_forums_and_blogs_remain_available(self):
        """Group metadata cannot create a forwarding choice in the private-only Bridge card."""
        self.window.state['sources'] = dict(
            forum=[dict(id='forum-A', name='Same name')],
            blog=[dict(id='blog-A', name='Same name', authorId='author-A')])
        self.window._render()
        self.assertFalse(hasattr(self.window, 'source_buttons'))
        identities = [self.window.bridge_contacts.item(index).data(Qt.ItemDataRole.UserRole)['author']['id']
                      for index in range(self.window.bridge_contacts.count())]
        self.assertEqual(identities, ['author-A', 'author-B'])
        self.assertTrue(self.window.forums.compose.isEnabled())
        self.assertTrue(self.window.blogs.compose.isEnabled())

    def test_peer_markup_is_displayed_as_plain_conversation_text(self):
        """HTML, command-like strings and identical names remain inert administrator content."""
        self.window.private.list.setCurrentRow(0)
        self.pump()
        text = '<script>alert(1)</script> /wipe /bridge !ffffffff'
        self.window.private.compose.setPlainText(text)
        self.window.private.transcript.setPlainText(text)
        self.pump()
        self.assertEqual(self.window.private.compose.toPlainText(), text)
        self.assertEqual(self.window.private.transcript.toPlainText(), text)
        self.assertFalse(any(command == 'start_bridge' for command, _ in self.window.worker.commands))
        self.assertEqual(self.window._bridge_choice, None)


if __name__ == '__main__':
    unittest.main()
