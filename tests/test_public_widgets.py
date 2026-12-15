"""Actual Briar Bridge-page mode controls preserve private defaults and public selection."""
import unittest
from unittest.mock import patch
import test_gui_chaos as fixture


class PublicModeWidgetTests(unittest.TestCase):
    setUp = fixture.GuiChaosTests.setUp
    tearDown = fixture.GuiChaosTests.tearDown
    pump = fixture.GuiChaosTests.pump
    apply_radio_card = fixture.GuiChaosTests.apply_radio_card
    setUpClass = classmethod(fixture.GuiChaosTests.setUpClass.__func__)

    def test_public_open_channel_dialog_cancels_and_confirms_exact_selection(self):
        """Cancel grants no permission and a different channel key prompts again."""
        from unittest.mock import patch
        from PySide6.QtWidgets import QMessageBox
        from gui.public_controls import PublicControls
        public = PublicControls('Bitchat')
        self.addCleanup(public.deleteLater)
        radio = dict(radio_id=10, channels=[dict(index=0, name='Open', shared_secret=False,
                                                 fingerprint='fixture')])
        public.update_choices(radio['channels'])
        public.restore(dict(enabled=True, source='public', channel=0))
        with patch.object(QMessageBox, 'exec', return_value=QMessageBox.StandardButton.Cancel) as choose:
            self.assertFalse(public.approve_channel(radio))
            choose.assert_called_once()
        self.assertEqual(public.settings()['channel_consent'], '')
        with patch.object(QMessageBox, 'exec', return_value=QMessageBox.StandardButton.Yes):
            self.assertTrue(public.approve_channel(radio))
        with patch.object(QMessageBox, 'exec') as choose:
            self.assertTrue(public.approve_channel(radio))
            choose.assert_not_called()
        radio['channels'][0]['fingerprint'] = 'another-key'
        with patch.object(QMessageBox, 'exec', return_value=QMessageBox.StandardButton.Cancel):
            self.assertFalse(public.approve_channel(radio))

    def test_public_queue_dialog_requests_selected_actions(self):
        """Exercise on-demand review, duplicate confirmation and stale item error feedback."""
        from unittest.mock import patch
        from PySide6.QtWidgets import QMessageBox
        from gui.public_queue import PublicQueueDialog
        called = []

        def request(command, *args, done):
            """Return a deterministic worker reply and record the selected reference."""
            called.append((command, args))
            row = dict(reference='one', state='uncertain', direction='radio', size=8, preview='<plain>',
                       retry=True, discard=True)
            done([row], False) if command == 'public_queue_review' else done(None, True)

        dialog = PublicQueueDialog(None, str, request)
        dialog.open()
        self.addCleanup(dialog.close)
        dialog.load()
        dialog.roster.setCurrentRow(0)
        self.assertEqual(dialog.preview.toPlainText(), '<plain>')
        with patch.object(QMessageBox, 'question', return_value=QMessageBox.StandardButton.Cancel):
            dialog.retry.click()
        self.assertEqual(len(called), 1)
        with patch.object(QMessageBox, 'question', return_value=QMessageBox.StandardButton.Yes):
            dialog.retry.click()
        self.assertEqual(called[-1], ('public_queue_action', ('one', 'retry')))
        self.assertIn('Refresh', dialog.status.text())

    def test_public_only_readiness_and_live_mode_command(self):
        """A selected real forum/channel enables Start independently of a private contact."""
        window = self.window
        public = window.public_controls
        window.state = window.worker.state
        window.state['sources'] = dict(forum=[dict(id='forum-A', name='Forum')])
        window.state['radio']['channels'] = [dict(index=1, name='MeshChat', fingerprint='key')]
        public.update_choices(window.state['radio']['channels'], window.state['sources']['forum'])
        window.private_switch.setChecked(False)
        self.assertFalse(public.enabled.isEnabled())
        self.assertFalse(window.private_switch.isEnabled())
        public.enabled.set_requested(True)
        public.source.setCurrentIndex(0); public.channel.setCurrentIndex(0)
        window._update_readiness()
        self.assertFalse(window.start_button.isEnabled())
        card = self.apply_radio_card(channel=1)
        self.assertTrue(window.start_button.isEnabled())
        self.assertIn(card.channel.currentText(), window.dashboard.selection_summary.text())
        self.assertFalse(window.nodes.isEnabled())
        window.private_switch.setChecked(True)
        self.assertTrue(window.start_button.isEnabled())
        self.assertEqual(window.route_readiness()[1:], (False, True))
        window.start_button.click()
        self.pump()
        commands = [args for command, args in window.worker.commands if command == 'configure_modes' and args[3] is True]
        self.assertEqual(len(commands), 1)
        self.assertEqual(commands[0][5], (False, True))
        self.assertEqual(commands[0][1]['source'], 'forum-A')
        self.assertEqual(commands[0][1]['channel'], 1)
        self.assertEqual(window.bridge_identity.text(), self.profile.values['nickname'])

    def test_preview_uses_the_presentation_command(self):
        """A change to forwarded prefixes does not submit a settings or route Apply."""
        public = self.window.public_controls
        self.window.worker.commands.clear()
        public.show_tag.setChecked(True)
        public.show_nickname.setChecked(False)
        self.pump()
        commands = [(name, args) for name, args in self.window.worker.commands
                    if name in ('apply_presentation', 'configure_modes', 'apply')]
        self.assertEqual(commands, [('apply_presentation', (True, True)),
                                    ('apply_presentation', (True, False))])
        self.assertIn('[briar] Message', public.preview.text())

    def test_offline_attribution_edits_save_latest_choice_when_ready(self):
        """Clicks during Core startup or recovery survive without replaying obsolete choices."""
        window = self.window
        public = window.public_controls
        window.worker.commands.clear()
        window._ready = False
        public.show_tag.setChecked(True)
        public.show_nickname.setChecked(False)
        self.assertFalse(window.worker.commands)
        self.assertIn('[briar] Message', public.preview.text())
        window._event(dict(kind='ready', nickname='Fixture', authorId='local-author'))
        self.pump()
        commands = [args for name, args in window.worker.commands if name == 'apply_presentation']
        self.assertEqual(commands, [(True, False)])
        self.assertIsNone(window._presentation_pending)

    def test_failed_current_attribution_save_restores_preview_without_retry_loop(self):
        """A failed latest save rolls back presentation and stale completions stay harmless."""
        window = self.window
        public = window.public_controls
        with patch.object(window, 'call', return_value=1) as call:
            public.show_tag.setChecked(True)
            public.show_nickname.setChecked(False)
            earlier, latest = [item.kwargs['done'] for item in call.call_args_list]
            earlier(None, 'operation_failed')
            self.assertTrue(public.show_tag.isChecked())
            self.assertFalse(public.show_nickname.isChecked())
            latest(None, 'operation_failed')
            self.assertEqual(call.call_count, 2)
        self.assertFalse(public.show_tag.isChecked())
        self.assertTrue(public.show_nickname.isChecked())
        self.assertNotIn('[briar]', public.preview.text())

    def test_private_confirmation_applies_when_public_route_is_ready_or_active(self):
        """Starting both routes and hot-enabling private each verify changed keys and consent."""
        from PySide6.QtCore import Qt
        from PySide6.QtWidgets import QMessageBox
        window = self.window
        public = window.public_controls
        window.worker.state['sources'] = dict(forum=[dict(id='forum-A', name='Forum')])
        window.worker.state['radio']['channels'] = [dict(index=0, name='Primary', fingerprint='key')]
        window.state = window.worker.state
        window._render()
        public.update_choices(window.state['radio']['channels'], window.state['sources']['forum'])
        public.channel.setCurrentIndex(0)
        public.source.setCurrentIndex(0)
        public.enabled.set_requested(True)
        self.apply_radio_card(peer=20, channel=0)
        window.bridge_contacts.item(0).setCheckState(Qt.CheckState.Checked)
        self.profile.values['route'] = dict(peer_id=20, peer_key='previous-key')
        yes, no = QMessageBox.StandardButton.Yes, QMessageBox.StandardButton.No
        with patch.object(window, 'call') as call, patch.object(QMessageBox, 'question', side_effect=[yes, no]) as confirm:
            window.start_button.click()
        self.assertEqual([prompt.args[1] for prompt in confirm.call_args_list], ['Bidirectional bridge', 'Radio key changed'])
        self.assertFalse(any(request.args[0] == 'configure_modes' for request in call.call_args_list))

        window.private_switch.set_requested(False)
        window.state['bridge'].update(active=True, public_active=True, private_active=False)
        with patch.object(window, 'call') as call, patch.object(QMessageBox, 'question', side_effect=[yes, no]) as confirm:
            window.private_switch.click()
        self.assertEqual([prompt.args[1] for prompt in confirm.call_args_list], ['Bidirectional bridge', 'Radio key changed'])
        self.assertFalse(window.private_switch.isChecked())
        configs = [request.args for request in call.call_args_list if request.args[0] == 'configure_modes']
        self.assertEqual(len(configs), 1)
        self.assertFalse(configs[0][1])
        self.assertEqual(configs[0][6], (False, True))

    def test_node_card_primary_zero_activation_reconciles_cached_route_choices(self):
        """Visible PRIMARY 0 and a created forum remain the actual startup arguments."""
        from bridge_supervision import radio_snapshot
        from test_bridge_supervision import Radio
        window = self.window
        public = window.public_controls
        state = radio_snapshot(Radio())
        window.worker.state['radio'] = state
        window.worker.state['sources'] = dict(forum=[dict(id='created-forum', name='Created forum')])
        window.state = window.worker.state
        window.private_switch.setChecked(False)
        public.enabled.set_requested(True)
        window._render()
        public.source.setCurrentIndex(public.source.findData('created-forum'))
        self.assertEqual(public.channel.currentIndex(), -1)
        selection = dict(kind='serial', address='INERT-COM', label='Inert radio')
        node = window.dashboard.nodes['primary']
        node.add_devices([selection])
        node.endpoint.setCurrentIndex(node.endpoint.findData(selection))
        node.result(state)
        node.channel.setCurrentIndex(node.channel.findData(0))
        node.peer.setCurrentIndex(node.peer.findData(20))
        commands = []

        def complete(command, *args, done=None):
            """Return an inert owned-radio snapshot through the actual activation callback."""
            commands.append((command, args))
            if command == 'activate_profile':
                done(state, '')
            return 1

        with patch.object(window, 'call', side_effect=complete):
            node.use.click()
            self.assertEqual(node.channel.currentData(), 0)
            self.assertEqual(public.channel.currentData(), 0)
            self.assertEqual(public.source.currentData(), 'created-forum')
            self.assertTrue(window.start_button.isEnabled())
            window.start_button.click()
        starts = [args for command, args in commands if command == 'configure_modes' and args[3]]
        self.assertEqual(len(starts), 1)
        self.assertEqual(starts[0][1]['channel'], 0)
        self.assertEqual(starts[0][1]['source'], 'created-forum')

    def test_all_modes_off_prevents_start_and_preserves_settings(self):
        """Both switches off is a valid stopped state with no route start."""
        window = self.window
        window.public_controls.interval.setValue(123)
        window.private_switch.setChecked(False)
        window.public_controls.enabled.setChecked(False)
        window._update_readiness()
        self.assertFalse(window.start_button.isEnabled())
        self.assertEqual(window.public_controls.settings()['interval'], 123)

    def test_auto_start_checkbox_dispatches_the_saved_setting(self):
        """The Bridge tab exposes an actual checkbox connected to protected supervision settings."""
        window = self.window
        checkbox = window.dashboard.resume
        self.assertEqual(checkbox.text(), 'Auto-start saved bridge')
        window.worker.commands.clear()
        checkbox.click()
        commands = [args[0] for command, args in window.worker.commands if command == 'supervision']
        self.assertFalse(checkbox.isChecked())
        self.assertFalse(commands[-1]['resume'])

    def test_saved_public_channel_requires_a_visible_applied_card(self):
        """A saved channel and forum alone cannot enable Start, and clearing the card revokes readiness."""
        window = self.window
        window.worker.state['radio']['channels'] = [dict(index=0, name='PRIMARY', fingerprint='key')]
        window.worker.state['sources'] = dict(forum=[dict(id='forum-A', name='Forum A')])
        window.state = window.worker.state
        window.public_controls.restore(dict(enabled=True, source='forum-A', channel=0))
        window._render()
        self.assertEqual(window.public_controls.channel.currentData(), 0)
        self.assertFalse(window.start_button.isEnabled())
        with patch.object(window, 'call') as call:
            window._start_bridge()
        self.assertFalse(any(item.args[0] in ('configure_modes', 'start_bridge') for item in call.call_args_list))
        card = self.apply_radio_card(channel=0)
        self.assertTrue(window.start_button.isEnabled())
        card.channel.setCurrentIndex(-1)
        card.channel.activated.emit(-1)
        self.assertFalse(window.start_button.isEnabled())
        self.assertNotIn('Forum A', window.dashboard.selection_summary.text())

    def test_verified_resume_renders_both_routes_and_checked_contact(self):
        """Mirror a native resume into the visible radio card, forum and confirmed contact."""
        from bridge_supervision import radio_snapshot
        from test_bridge_supervision import Radio
        window = self.window
        value = window.worker.state
        value['radio'] = state = dict(radio_snapshot(Radio()), statistics={})
        value['sources'] = dict(forum=[dict(id='forum-A', name='Forum A')])
        proof = dict(selection=dict(kind='serial', address='RESTORED', label='Verified radio'),
            radio_id=state['radio_id'], peer=20, peer_key=state['nodes'][0]['key'], channel=0,
            channel_fingerprint=state['channels'][0]['fingerprint'])
        value['bridge'].update(active=True, private_active=True, public_active=True, active_profile=proof,
            route=dict(author_id='author-A', peer_id=20),
            public_settings=dict(enabled=True, source='forum-A', channel=0))
        window.state = value
        window._render()
        self.assertEqual(window.route_readiness()[1:], (True, True))
        self.assertFalse(window.start_button.isEnabled())
        self.assertEqual(window._checked_bridge_contact()['author']['id'], 'author-A')
        details = window.dashboard.selection_summary.text()
        for text in ('Verified radio', 'Private Bridge', 'Public Bridge', 'Forum A'):
            self.assertIn(text, details)

    def test_private_timing_restores_independently_of_public_timing(self):
        """A saved private policy survives reopening while public defaults stay separate."""
        self.window._force_close = True
        self.window.close(); self.pump()
        self.profile.values['bridge_modes'] = dict(private_enabled=False,
            private=dict(direction='radio', mode='interval', interval=123), public={})
        self.profile.save()
        self.window = fixture.MainWindow(self.window.root, self.profile)
        self.pump()
        self.assertEqual(self.window.direction.currentData(), 'radio')
        self.assertEqual(self.window.mode.currentData(), 'interval')
        self.assertEqual(self.window.interval.value(), 123)
        self.assertEqual(self.window.public_controls.interval.value(), 60)
        self.assertFalse(self.window.private_switch.isChecked())
