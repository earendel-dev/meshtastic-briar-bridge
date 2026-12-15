"""Present independent radio conversations with one bounded background command owner."""
from __future__ import annotations

from concurrent.futures import Future, ThreadPoolExecutor
import copy

from PySide6.QtCore import QObject, Qt, QTimer, Signal
from PySide6.QtWidgets import (QComboBox, QDialog, QHBoxLayout, QLabel, QLineEdit, QListWidget,
    QListWidgetItem, QPlainTextEdit, QPushButton, QVBoxLayout, QWidget)

from meshtastic_admin import RadioChat
from message_attribution import own_message
from public_bridge import radio_text
from radio_chat_text import delivery_status
from radio_ownership import endpoint
from wifi_security import WIFI_WARNING, wifi_warning


class ExplicitCombo(QComboBox):
    """Require an explicit popup action instead of incidental wheel selection."""

    def wheelEvent(self, event):
        """Leave page scrolling independent of a closed recipient selector."""
        if self.view().isVisible():
            super().wheelEvent(event)
        else:
            event.ignore()


class ChatController(QObject):
    """Serialize chat I/O outside Qt and retain ownership through terminal shutdown."""
    result = Signal(dict)
    discovered = Signal(dict)

    def __init__(self, search, bridge_selection, parent=None, journal=None):
        """Bind discovery adapters without starting radio discovery or native connections."""
        super().__init__(parent)
        self.core = RadioChat()
        self.search = search
        self.bridge_selection = bridge_selection
        self.journal = journal or (lambda code: None)
        self.executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix='meshtastic-admin')
        self.busy = False
        self.closed = False
        self._shutdown = None
        self.target = None
        self.last_state = dict(connected=False, radio_id=None, nodes=[], channels=[])
        self.timer = QTimer(self)
        self.timer.setInterval(3000)
        self.timer.timeout.connect(self.refresh)
        self.timer.start()

    def refresh(self):
        """Refresh connection health and only the currently selected transcript."""
        if self.core.selection is not None:
            self.submit('poll')

    def submit(self, command, *args):
        """Accept at most one command and capture its immutable endpoint arguments."""
        if self.closed or self.busy:
            return False
        if command not in ('search', 'connect', 'disconnect', 'send', 'clear', 'poll', 'view'):
            return False
        self.busy = True
        target = copy.deepcopy(self.target)
        args = copy.deepcopy(args)
        future = self.executor.submit(self._execute, command, args, target)

        def finished(completed):
            """Marshal fixed error codes while excluding message text from diagnostics."""
            try:
                record = completed.result()
            except Exception as error:
                self.journal('admin_radio_' + command + '_failed')
                safe = str(error) if isinstance(error, ValueError) else ''
                allowed = {'Wait 10 seconds between radio sends', 'Radio busy', 'Radio changed',
                           'Private recipient key changed or unavailable', 'Channel unavailable',
                           'Pair radio in Windows Bluetooth settings'}
                try:
                    state = self.core.snapshot()
                except Exception:
                    state = dict(connected=False, radio_id=None, nodes=[], channels=[])
                record = dict(command=command, error=True, reason=safe if safe in allowed else 'Operation failed',
                              state=state)
            self.busy = False
            if not self.closed:
                self.last_state = copy.deepcopy(record['state'])
                try:
                    self.result.emit(record)
                except RuntimeError:
                    pass

        future.add_done_callback(finished)
        return True

    def _execute(self, command, args, target):
        """Dispatch an allowlisted operation and return an isolated display snapshot."""
        self.journal('admin_radio_' + command + '_started')
        extra = {}
        if command == 'search':
            self.core.disconnect()
            if args[0] == 'ble':
                def found(row):
                    """Marshal partial discovery independently of command completion."""
                    if not self.closed:
                        self.discovered.emit(dict(device=copy.deepcopy(row), search_kind=args[0]))
                extra['devices'] = self.search(*args, on_found=found)
            else:
                extra['devices'] = self.search(*args)
            extra['search_kind'] = args[0]
        elif command == 'connect':
            self.core.connect(*args)
        elif command == 'disconnect':
            self.core.disconnect()
        elif command == 'send':
            self.core.send(*args)
        elif command == 'clear':
            if len(args) != 3 or not args[0] or args[1] is None:
                raise ValueError('Radio changed')
            self.core.clear(*args)
        elif command == 'poll':
            self.core.poll()
        elif command != 'view':
            raise ValueError('Unsupported chat command')
        record = dict(command=command, state=self.core.snapshot(), target=target,
                      history=self.core.history(target) if target else [], error=False, **extra)
        self.journal('admin_radio_' + command + '_completed')
        return record

    def shutdown(self):
        """Refuse new work and wait for the last owned operation before releasing its lease."""
        if not self.closed:
            self.closed = True
            self.core.request_stop()
            self.timer.stop()
            self.target = None
            self.last_state = dict(connected=False, radio_id=None, nodes=[], channels=[])
            if not self.busy and self.core.interface is None:
                self.core.close()
                self._shutdown = Future()
                self._shutdown.set_result(None)
            else:
                self._shutdown = self.executor.submit(self.core.close)
            self.executor.shutdown(wait=False)
        return self._shutdown.done()


class MeshtasticChatPage(QWidget):
    """Keep radio discovery, recipient selection and administrator text on one card."""

    TEXT_LIMIT = 200

    def __init__(self, controller, translate=str, parent=None, *, compose_text=own_message):
        """Build explicit radio and conversation choices without changing bridge settings."""
        super().__init__(parent)
        self.controller, self.tr_text = controller, translate
        self.state = copy.deepcopy(controller.last_state)
        self.target = copy.deepcopy(controller.target)
        self._devices = {}
        self._search_kind = None
        self._pending = None
        self._text_widgets = []
        layout = QVBoxLayout(self)
        layout.setContentsMargins(9, 4, 9, 8)
        row = QHBoxLayout()
        self.radio_panel = QDialog(self)
        self.radio_panel.setWindowTitle(translate('Radio connection'))
        self.radio_panel.setWindowModality(Qt.WindowModality.WindowModal)
        self.radio_panel.setMinimumWidth(380)
        self.radio_controls = self._button('Radio connection', self.radio_panel.open)
        self.read = self._button('Read channels and nodes', lambda: self._submit('poll'))
        row.addWidget(self.radio_controls, 1)
        row.addWidget(self.read, 1)
        layout.addLayout(row)
        radio_layout = QVBoxLayout(self.radio_panel)
        connection = QHBoxLayout()
        self.use_bridge = self._button('Use bridge radio', self._use_bridge)
        self.disconnect = self._button('Disconnect', lambda: self._submit('disconnect'))
        connection.addWidget(self.use_bridge, 1)
        connection.addWidget(self.disconnect, 1)
        radio_layout.addLayout(connection)
        row = QHBoxLayout()
        self.search_buttons = []
        for title, kind in (('BT', 'ble'), ('COM', 'serial'), ('Wi-Fi', 'wifi')):
            widget = self._button(title, lambda checked=False, value=kind: self._submit('search', value))
            self.search_buttons.append(widget)
            row.addWidget(widget, 1)
        radio_layout.addLayout(row)
        self.wifi_notice = wifi_warning(translate)
        self._text_widgets.append((self.wifi_notice, WIFI_WARNING))
        radio_layout.addWidget(self.wifi_notice)
        self.device_filter = QLineEdit()
        self.device_filter.setClearButtonEnabled(True)
        self.device_filter.setPlaceholderText(translate('Name or ID'))
        self.device_filter.textChanged.connect(self._filter)
        radio_layout.addWidget(self.device_filter)
        self.devices = QListWidget()
        self.devices.setMinimumHeight(42)
        self.devices.setMaximumHeight(85)
        self.devices.itemChanged.connect(self._device_checked)
        radio_layout.addWidget(self.devices)
        self.status = QLabel(translate('Not connected'))
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        layout.addWidget(self.status)
        self.radio_status = QLabel(self.status.text())
        self.radio_status.setTextFormat(Qt.TextFormat.PlainText)
        self.radio_status.setWordWrap(True)
        radio_layout.addWidget(self.radio_status)
        radio_layout.addWidget(self._button('Close', self.radio_panel.reject), 0, Qt.AlignmentFlag.AlignRight)
        row = QHBoxLayout()
        self.kind, self.recipient = ExplicitCombo(), ExplicitCombo()
        self.kind.setProperty('translateOptions', True)
        self.kind.addItem(translate('Channel'), 'channel')
        self.kind.addItem(translate('Direct message'), 'dm')
        if self.target:
            self.kind.setCurrentIndex(self.kind.findData(self.target['kind']))
        self.kind.currentIndexChanged.connect(self._targets)
        self.recipient.setMaxVisibleItems(10)
        self.recipient.setMinimumContentsLength(12)
        self.recipient.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.recipient.setPlaceholderText(translate('Recipient'))
        self.recipient.setAccessibleName(translate('Select recipient'))
        self.recipient.currentIndexChanged.connect(self._target_changed)
        row.addWidget(self.kind)
        row.addWidget(self.recipient, 1)
        self.recipient_filter = QLineEdit()
        self.recipient_filter.setClearButtonEnabled(True)
        self.recipient_filter.setPlaceholderText(translate('Filter'))
        self.recipient_filter.setAccessibleName(translate('Recipient name or ID'))
        self.recipient_filter.setToolTip(translate('Recipient name or ID'))
        self.recipient_filter.textChanged.connect(self._filter_recipients)
        row.addWidget(self.recipient_filter, 1)
        layout.addLayout(row)
        self.transcript = QPlainTextEdit()
        self.transcript.setReadOnly(True)
        self.transcript.setMinimumHeight(104)
        self.transcript.document().setMaximumBlockCount(2000)
        layout.addWidget(self.transcript, 1)
        self.fixed_footer = QWidget()
        footer = QVBoxLayout(self.fixed_footer)
        footer.setContentsMargins(0, 0, 0, 0)
        self.compose_text = compose_text
        self.compose = QPlainTextEdit()
        self.compose.setFixedHeight(66)
        self.compose.setPlaceholderText(translate('Message'))
        self.compose.textChanged.connect(self._controls)
        footer.addWidget(self.compose)
        row = QHBoxLayout()
        self.count = QLabel()
        self.count.setWordWrap(True)
        self.count.setProperty('translationDisabled', True)
        row.addWidget(self.count, 1)
        self.clear = self._button('Clear conversation', self._clear)
        row.addWidget(self.clear)
        self.send = self._button('Send', self._send)
        row.addWidget(self.send)
        footer.addLayout(row)
        layout.addWidget(self.fixed_footer)
        self.controller.result.connect(self._result)
        self.controller.discovered.connect(self._discovered)
        self._controls()
        if self.controller.core.selection is not None:
            self._submit('view')

    def _button(self, title, action):
        """Create translated action chrome while leaving peer-controlled text untouched."""
        widget = QPushButton(self.tr_text(title))
        widget.clicked.connect(action)
        self._text_widgets.append((widget, title))
        return widget

    def _submit(self, command, *args):
        """Keep widgets responsive and reject duplicate clicks while one SDK action runs."""
        if not self.controller.closed and not self.controller.busy:
            if command == 'search':
                self._search_kind = args[0]
                self._devices.clear()
                self.devices.blockSignals(True)
                self.devices.clear()
                self.devices.blockSignals(False)
                self.target = self.controller.target = None
                self.state = dict(connected=False, radio_id=None, nodes=[], channels=[])
                self.controller.last_state = copy.deepcopy(self.state)
                self.transcript.clear()
                self.compose.clear()
                self._targets(refresh=False)
            self._set_status('…')
            self.controller.submit(command, *args)
        self._controls()

    def _use_bridge(self):
        """Attach an administrator lease to the Bridge card's explicitly chosen endpoint."""
        selection = self.controller.bridge_selection()
        if selection:
            self._submit('connect', selection)

    def _connect(self, item):
        """Connect only after an explicit device-row click, never after discovery."""
        self._submit('connect', item.data(Qt.ItemDataRole.UserRole))

    def _device_checked(self, item):
        """Keep one explicit radio checkbox and release its lease when unchecked."""
        if item.checkState() == Qt.CheckState.Checked:
            self.devices.blockSignals(True)
            for index in range(self.devices.count()):
                other = self.devices.item(index)
                if other is not item:
                    other.setCheckState(Qt.CheckState.Unchecked)
            self.devices.blockSignals(False)
            self._connect(item)
        elif self.controller.core.selection and endpoint(item.data(Qt.ItemDataRole.UserRole)) == endpoint(self.controller.core.selection):
            self._submit('disconnect')

    def _sync_device_checks(self):
        """Reflect shortcut connects and disconnects in the explicit device checkboxes."""
        selection = self.controller.core.selection
        self.devices.blockSignals(True)
        for index in range(self.devices.count()):
            item = self.devices.item(index)
            chosen = selection and endpoint(item.data(Qt.ItemDataRole.UserRole)) == endpoint(selection)
            item.setCheckState(Qt.CheckState.Checked if chosen else Qt.CheckState.Unchecked)
        self.devices.blockSignals(False)

    def _filter(self, text):
        """Search existing radio choices without changing either selected endpoint."""
        for index in range(self.devices.count()):
            item = self.devices.item(index)
            item.setHidden(text.casefold() not in (item.text() + item.toolTip()).casefold())

    def _targets(self, _index=None, *, refresh=True):
        """Refresh cached conversation choices while preserving an explicit identity."""
        old = self.target
        self.recipient.blockSignals(True)
        self.recipient.clear()
        if self.kind.currentData() == 'channel':
            for channel in self.state['channels']:
                target = dict(kind='channel', index=channel['index'])
                if 'fingerprint' in channel:
                    target['fingerprint'] = channel['fingerprint']
                self.recipient.addItem(channel['name'], target)
        else:
            for node in self.state['nodes']:
                self.recipient.addItem(node['name'] + f' · !{node["id"]:08x}' + (' · PKI' if node['key'] else ''),
                                       dict(kind='dm', node=node['id']))
        self.recipient.setCurrentIndex(next((i for i in range(self.recipient.count())
            if self.recipient.itemData(i) == old), -1))
        self.recipient.blockSignals(False)
        self._filter_recipients(self.recipient_filter.text())
        self._target_changed(refresh=refresh)

    def _filter_recipients(self, text):
        """Filter cached names and numeric identities without selecting a hidden recipient."""
        query = text.casefold().strip()
        for index in range(self.recipient.count()):
            target = self.recipient.itemData(index)
            value = self.recipient.itemText(index) + ' ' + str(target.get('node', target.get('index', '')))
            self.recipient.view().setRowHidden(index, query not in value.casefold())

    def _target_changed(self, _index=None, *, refresh=True):
        """Bind the transcript to one selected local radio and channel or peer."""
        target = self.recipient.currentData()
        if target != self.target:
            self.transcript.clear()
            self.compose.clear()
        self.target = copy.deepcopy(target)
        self.controller.target = copy.deepcopy(target)
        self._controls()
        if refresh and not self.controller.busy:
            self._submit('view')

    def _send(self):
        """Capture recipient, radio identity, key and text before scheduling the send."""
        text = self.compose.toPlainText()
        draft = self.compose_text(text)
        if not self.send.isEnabled() or not draft.fits(self.TEXT_LIMIT):
            return
        node = next((node for node in self.state['nodes'] if node['id'] == self.target.get('node')), {})
        self._pending = (self.state['radio_id'], copy.deepcopy(self.target), self.compose.document().revision())
        self._submit('send', self.target, draft.text, self.state['radio_id'], node.get('key', ''))

    def _clear(self):
        """Keep a queued erase bound to the displayed radio and cryptographic audience."""
        if not self.clear.isEnabled() or not self.target:
            return
        node = next((row for row in self.state['nodes'] if row['id'] == self.target.get('node')), {})
        self._submit('clear', self.target, self.state['radio_id'], node.get('key', ''))

    def _discovered(self, record):
        """Show early BLE advertisements without ending discovery or choosing a radio."""
        if self.controller.closed or self._search_kind != record['search_kind']:
            return
        selection = record['device']
        self._devices[endpoint(selection)] = copy.deepcopy(selection)
        self._render_devices()
        self._controls()

    def _render_devices(self):
        """Render deduplicated candidates while preserving explicit check state."""
        self.devices.clear()
        self.devices.blockSignals(True)
        for selection in self._devices.values():
            item = QListWidgetItem(str(selection.get('label') or selection.get('target') or selection.get('address')))
            item.setData(Qt.ItemDataRole.UserRole, selection)
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            selected = self.controller.core.selection
            item.setCheckState(Qt.CheckState.Checked if selected and endpoint(selection) == endpoint(selected)
                               else Qt.CheckState.Unchecked)
            self.devices.addItem(item)
        self.devices.blockSignals(False)
        self._filter(self.device_filter.text())

    def _result(self, record):
        """Display immutable results without reusing stale history for a different target."""
        old_radio = self.state['radio_id']
        old_key = next((node['key'] for node in self.state['nodes']
                        if node['id'] == (self.target or {}).get('node')), None)
        self.state = record['state']
        new_key = next((node['key'] for node in self.state['nodes']
                        if node['id'] == (self.target or {}).get('node')), None)
        if old_radio != self.state['radio_id'] or old_key != new_key:
            self.target = self.controller.target = None
            self.transcript.clear()
            self.compose.clear()
        if record['error']:
            if record['command'] == 'send':
                self._pending = None
            self._targets(refresh=False)
            self._sync_device_checks()
            self._set_status(self.tr_text(record.get('reason', 'Operation failed')))
            self._controls()
            return
        if record['command'] == 'search':
            self._devices = {}
            for selection in record['devices']:
                key = endpoint(selection)
                self._devices[key] = copy.deepcopy(selection)
            self._search_kind = None
            self._render_devices()
        self._targets(refresh=False)
        if record['command'] == 'send':
            if (self.state['radio_id'], self.target, self.compose.document().revision()) == self._pending:
                self.compose.clear()
            self._pending = None
        if self.target == record.get('target') and old_radio == self.state['radio_id']:
            rows = record.get('history', [])
            from chat_scroll import update_transcript
            kind = (self.target or {}).get('kind')
            lines = []
            for row in rows[-500:]:
                sender = self.tr_text('You') if row['outgoing'] else row['sender']
                body = radio_text(row['text'])
                if not body:
                    continue
                status = self.tr_text(delivery_status(row, kind == 'dm'))
                lines.append(f'{sender}: {body}\n[{status}]')
            update_transcript(self.transcript, '\n\n'.join(lines),
                              (old_radio, tuple(sorted((self.target or {}).items()))))
        self._set_status((self.tr_text('Connected') + f' · !{self.state["radio_id"]:08x}')
                         if self.state['connected'] else self.tr_text('Not connected'))
        self._sync_device_checks()
        self._controls()

    def _set_status(self, text):
        """Show the same connection feedback in the chat and the radio dialog."""
        self.status.setText(text)
        self.radio_status.setText(text)

    def _controls(self):
        """Gate explicit sends by readiness and show the UTF-8 budget for the draft."""
        if not hasattr(self, 'send'):
            return
        busy = self.controller.busy or self.controller.closed
        for widget in (*self.search_buttons, self.use_bridge, self.devices, self.read, self.disconnect,
                       self.kind, self.recipient, self.clear):
            widget.setEnabled(not busy)
        draft = self.compose_text(self.compose.toPlainText())
        self.count.setText(draft.counter(self.TEXT_LIMIT, self.tr_text))
        node = next((row for row in self.state['nodes'] if row['id'] == (self.target or {}).get('node')), {})
        private_ready = (self.target or {}).get('kind') != 'dm' or bool(node.get('key'))
        self.clear.setEnabled(bool(not busy and self.state['connected'] and self.target and private_ready))
        self.send.setEnabled(bool(not busy and self.state['connected'] and self.target and private_ready
                                  and draft.fits(self.TEXT_LIMIT)))

    def set_session(self, session):
        """Keep the common card compatible with Bitchat's independent page lifecycle."""

    def on_core_state(self, name):
        """Leave administrator controls independent of the forwarding switch."""

    def on_state(self, state):
        """Keep bridge state out of administrator conversation ownership."""

    def on_event(self, event):
        """Ignore unrelated bridge and Bitchat events in the radio chat card."""
