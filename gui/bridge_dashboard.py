"""Bridge cards composed around the application's existing protocol controls."""
from copy import deepcopy
from datetime import datetime
import secrets
import time
from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (QCheckBox, QComboBox, QFormLayout, QFrame, QGridLayout, QGroupBox,
    QHBoxLayout, QInputDialog, QLabel, QMessageBox, QPushButton, QSizePolicy,
    QVBoxLayout, QWidget)
from bridge_supervision import INTERVALS, settings
from gui.public_controls import ModeSwitch
from gui.bluetooth_recovery import BluetoothRecovery
from radio_ownership import endpoint, merge_selections, named_selection


def label(text='', muted=False):
    """Create wrapping plain text, keeping device-supplied strings out of rich markup."""
    value = QLabel(text)
    value.setTextFormat(Qt.TextFormat.PlainText)
    value.setWordWrap(True)
    if muted:
        value.setObjectName('Muted')
    return value


def actions(*widgets):
    """Keep short action buttons at their content width and leave free space at the end."""
    layout = QHBoxLayout()
    for widget in widgets:
        widget.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        layout.addWidget(widget)
    layout.addStretch(1)
    return layout


class NodeCard(QGroupBox):
    """One configured endpoint owns its own channel, recipient and mutation evidence."""
    request = Signal(str, object, str, object)
    changed = Signal()
    activate = Signal(str, object)

    def __init__(self, role, translate, saved=None, parent=None):
        """Display saved intent without labeling it as a connected or verified device."""
        self.tr, self.role = translate, role
        super().__init__(translate('Primary node' if role == 'primary' else 'Reserve node'), parent)
        self.saved = deepcopy(saved or {})
        self.state = {}
        self.busy = self.running = False
        layout = QVBoxLayout(self)
        layout.setSpacing(9)
        self.endpoint, self.channel, self.peer = QComboBox(), QComboBox(), QComboBox()
        for control in (self.endpoint, self.channel, self.peer):
            control.setMinimumContentsLength(12)
            control.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
            control.setMaxVisibleItems(10)
        self.endpoint.setPlaceholderText(self.tr('Select a radio'))
        self.channel.setPlaceholderText(self.tr('Select a Meshtastic channel'))
        self.peer.setPlaceholderText(self.tr('Select recipient'))
        form = QFormLayout()
        form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapAllRows)
        form.addRow(self.tr('Meshtastic connection'), self.endpoint)
        layout.addLayout(form)
        self.bt, self.usb, self.wifi = QPushButton('BT'), QPushButton('COM'), QPushButton('Wi-Fi')
        layout.addLayout(actions(self.bt, self.usb, self.wifi))
        form = QFormLayout()
        form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapAllRows)
        form.addRow(self.tr('Public channel'), self.channel)
        layout.addLayout(form)
        self.refresh = QPushButton(self.tr('Refresh'))
        self.create = QPushButton(self.tr('Create'))
        self.delete = QPushButton(self.tr('Delete…'))
        self.refresh.setToolTip(self.tr('Refresh channels'))
        self.create.setToolTip(self.tr('Create secondary channel'))
        self.delete.setObjectName('Danger')
        # The channel actions immediately follow their Meshtastic endpoint/channel.
        layout.addLayout(actions(self.refresh, self.create, self.delete))
        form = QFormLayout()
        form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapAllRows)
        form.addRow(self.tr('Private recipient'), self.peer)
        layout.addLayout(form)
        self.use = QPushButton(self.tr('Use for bridge'))
        layout.addLayout(actions(self.use))
        self.status = label(self.tr('Not checked'), True)
        layout.addWidget(self.status)
        self.refresh.clicked.connect(lambda: self.query('refresh'))
        self.create.clicked.connect(self._create)
        self.delete.clicked.connect(self._delete)
        self.use.clicked.connect(self._use)
        self.endpoint.activated.connect(self._endpoint_changed)
        self.peer.activated.connect(lambda unused: self._selection_changed())
        self.channel.activated.connect(lambda unused: self._selection_changed())
        if self.saved.get('selection'):
            self.add_devices([self.saved['selection']])
        self._render()

    def add_devices(self, rows):
        """Merge discovery results without automatically selecting a newly found endpoint."""
        selected = self.endpoint.currentData() or self.saved.get('selection')
        existing = [self.endpoint.itemData(index) for index in range(self.endpoint.count())]
        for index, row in enumerate(merge_selections(existing, rows)):
            address = row.get('target') or row.get('address')
            text = row.get('label') or f"{row.get('kind', '')} · {address}"
            if index >= self.endpoint.count():
                self.endpoint.addItem(text, row)
            elif row != self.endpoint.itemData(index):
                self.endpoint.setItemData(index, row)
                self.endpoint.setItemText(index, text)
        self.endpoint.setCurrentIndex(self.endpoint_index(selected))

    def endpoint_index(self, selection):
        """Find the saved or explicit choice even if discovery changed its label."""
        if not selection:
            return -1
        try:
            key = endpoint(selection)
        except (TypeError, ValueError):
            return -1
        return next((index for index in range(self.endpoint.count())
                     if endpoint(self.endpoint.itemData(index)) == key), -1)

    def _endpoint_changed(self, unused):
        """Invalidate old endpoint evidence before any channel action can be requested."""
        self.state = {}
        self.saved = dict(selection=self.endpoint.currentData(), peer=0, channel=-1)
        self.channel.clear()
        self.peer.clear()
        self.status.setText(self.tr('Not checked'))
        self._render()
        self.changed.emit()

    def profile(self):
        """Return this node's explicit draft, never another node's recipient or channel."""
        selection = self.endpoint.currentData()
        if not selection:
            return {}
        channel = self.channel.currentData()
        peer = self.peer.currentData()
        result = dict(selection=dict(selection), channel=channel if channel is not None else (-1 if self.state else self.saved.get('channel', -1)),
            peer=peer or (0 if self.state else self.saved.get('peer', 0)))
        if self.state:
            node = next((row for row in self.state.get('nodes', ()) if row['id'] == result['peer']), {})
            selected = next((row for row in self.state.get('channels', ()) if row['index'] == result['channel']), {})
            result.update(radio_id=self.state.get('radio_id'), peer_key=node.get('key', ''),
                channel_fingerprint=selected.get('fingerprint', ''))
        else:
            for key in ('radio_id', 'peer_key', 'channel_fingerprint'):
                if key in self.saved:
                    result[key] = self.saved[key]
        return result

    def _selection_changed(self):
        """Recompute the selected slot's action permissions before publishing its draft."""
        self._render()
        self.changed.emit()

    def query(self, action, args=None):
        """Dispatch a bounded worker operation with immutable endpoint/readback identity."""
        selection = self.endpoint.currentData()
        if not selection or self.busy:
            return
        self.busy = True
        self.status.setText(self.tr('Reading channels…'))
        self._render()
        self.request.emit(self.role, dict(selection), action, args or {})

    def _create(self):
        """Suggest four fresh digits within the existing eleven-byte name limit."""
        name, okay = QInputDialog.getText(self, self.tr('Create secondary channel'),
            self.tr('Channel name (1–11 UTF-8 bytes)'), text=f'Mesh{secrets.randbelow(10000):04d}')
        if okay:
            self.query('create', dict(radio_id=self.state['radio_id'], name=name))

    def _delete(self):
        """Confirm one secondary slot on one named node before sending its fingerprint."""
        current = next((r for r in self.state.get('channels', ()) if r['index'] == self.channel.currentData()), None)
        if not current or current['index'] <= 0:
            return
        title = self.tr('Delete channel…')
        question = self.endpoint.currentText() + '\n' + self.channel.currentText() + '\n\n' + self.tr('Deactivate this secondary channel on this device?')
        box = QMessageBox(QMessageBox.Icon.Question, title, question,
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, self)
        box.setTextFormat(Qt.TextFormat.PlainText)
        box.setDefaultButton(QMessageBox.StandardButton.No)
        if box.exec() == QMessageBox.StandardButton.Yes:
            self.query('delete', dict(radio_id=self.state['radio_id'], index=current['index'], fingerprint=current['fingerprint']))

    def result(self, state, error='', selection=None):
        """Apply readback only to the endpoint for which the operation was requested."""
        self.busy = False
        if selection is not None:
            index = self.endpoint_index(selection)
            if index < 0 or index != self.endpoint.currentIndex():
                self._render()
                return
        if error:
            self.state = {}
            self.status.setText(self.tr('Operation failed; refresh before retrying'))
        else:
            old_channel = self.channel.currentData()
            old_peer = self.peer.currentData()
            self.state = state
            selection = self.endpoint.currentData()
            if selection and state.get('connected') and state.get('radio_name'):
                self.add_devices([named_selection(selection, state['radio_name'], state.get('radio_id'))])
            self.channel.clear()
            for row in state.get('channels', ()):
                warning = ' · ' + self.tr('Open or preset key') if row.get('shared_secret') is False else ''
                self.channel.addItem(f"{row['name']} · {row['index']}{warning}", row['index'])
            self.channel.setCurrentIndex(self.channel.findData(old_channel if old_channel is not None else self.saved.get('channel', -1)))
            self.peer.clear()
            for row in state.get('nodes', ()):
                self.peer.addItem(f"{row['name']} · !{row['id']:08x}" + (' · PKI' if row.get('key') else ''), row['id'])
            self.peer.setCurrentIndex(self.peer.findData(old_peer or self.saved.get('peer', 0)))
            self.status.setText((self.tr('Connection checked') + ' · ' + datetime.now().strftime('%H:%M:%S')) if state.get('connected') else self.tr('Disconnected'))
        self._render()
        self.changed.emit()

    def _use(self):
        """Activate only a checked configuration; the caller keeps forwarding stopped."""
        if self.state.get('connected') and not self.running:
            self.activate.emit(self.role, self.profile())

    def _render(self):
        """Prevent route changes and hardware mutations while this endpoint is active."""
        available = bool(self.endpoint.currentData()) and not self.busy
        self.refresh.setEnabled(available)
        self.create.setEnabled(available and bool(self.state.get('connected')) and not self.running)
        self.delete.setEnabled(self.create.isEnabled() and (self.channel.currentData() or 0) > 0)
        self.use.setEnabled(available and bool(self.state.get('connected')) and not self.running)
        for control in (self.endpoint, self.channel, self.peer, self.bt, self.usb, self.wifi):
            control.setEnabled(not self.running and not self.busy)


class BridgeDashboard(QWidget):
    """Compose existing route widgets and independent node profiles in responsive cards."""
    queryRequested = Signal(str, object, str, object)
    activateRequested = Signal(str, object)
    changed = Signal(dict)

    def __init__(self, network, private, public, value=None, translate=lambda x: x, parent=None):
        """Keep protocol widgets alive while replacing their surrounding presentation."""
        super().__init__(parent)
        self.tr, self.network = translate, network
        self.value = settings(value)
        self.applied = None
        self.restoring = True
        self.nodes = {}
        self.grid = QGridLayout(self)
        self.grid.setContentsMargins(0, 0, 0, 0)
        self.grid.setSpacing(14)
        self._positions = None
        for role in ('primary', 'reserve'):
            node = NodeCard(role, translate, self.value[role])
            self.nodes[role] = node
            node.request.connect(self.queryRequested)
            node.activate.connect(self.activateRequested)
            node.changed.connect(self._changed)
        self.reserve_box = QWidget()
        reserve_layout = QVBoxLayout(self.reserve_box)
        reserve_layout.setContentsMargins(0, 0, 0, 0)
        self.reserve_switch = ModeSwitch(self.tr('Use reserve node'))
        self.reserve_switch.setChecked(self.value['reserve_enabled'])
        reserve_layout.addWidget(self.reserve_switch)
        reserve_layout.addWidget(self.nodes['reserve'])
        self.nodes['reserve'].setEnabled(self.reserve_switch.isChecked())
        self.reserve_switch.toggled.connect(self._changed)
        self.private, self.public = private, public
        self.sidebar = QWidget()
        side = QVBoxLayout(self.sidebar)
        side.setContentsMargins(0, 0, 0, 0)
        side.setSpacing(14)
        watch = QGroupBox('Watchdog')
        wl = QVBoxLayout(watch)
        self.watchdog = ModeSwitch(self.tr('Automatic connection recovery'))
        self.watchdog.setChecked(self.value['watchdog'])
        wl.addWidget(self.watchdog)
        self.resume = QCheckBox(self.tr('Auto-start saved bridge'))
        self.resume.setChecked(self.value['resume'])
        wl.addWidget(self.resume)
        wl.addWidget(label(self.tr('Only if previously running; Stop cancels recovery'), True))
        self.resume.toggled.connect(self._changed)
        self.links = label(self.tr('Waiting for connection'), True)
        wl.addWidget(self.links)
        self.selection_summary = label()
        self.selection_summary.hide()
        wl.addWidget(self.selection_summary)
        self.watchdog.toggled.connect(self._changed)
        side.addWidget(watch)
        heart = QGroupBox('Heartbeat')
        hl = QVBoxLayout(heart)
        self.heartbeat = ModeSwitch(self.tr('Check remote bridge'))
        self.heartbeat.setChecked(self.value['heartbeat'])
        hl.addWidget(self.heartbeat)
        self.remote = QComboBox()
        self.remote.setPlaceholderText(self.tr('Select recipient'))
        hl.addWidget(self.remote)
        self.period = QComboBox()
        for seconds in INTERVALS:
            self.period.addItem('30 ' + self.tr('min') if seconds == 1800 else str(seconds // 3600) + ' ' + self.tr('h'), seconds)
        self.period.setCurrentIndex(self.period.findData(self.value['interval']))
        hl.addWidget(self.period)
        self.pong = label(self.tr('Check disabled'), True)
        hl.addWidget(self.pong)
        hl.addWidget(label(self.tr('Minimum interval: 30 minutes'), True))
        for control in (self.remote, self.period):
            control.activated.connect(self._changed)
        self.heartbeat.toggled.connect(self._changed)
        side.addWidget(heart)
        diagnostics = QGroupBox(self.tr('Diagnostics'))
        dl = QVBoxLayout(diagnostics)
        self.metrics = label(self.tr('No telemetry'), True)
        dl.addWidget(self.metrics)
        self.bluetooth_recovery = BluetoothRecovery(self.tr, diagnostics)
        dl.addWidget(self.bluetooth_recovery)
        side.addWidget(diagnostics)
        queues = QGroupBox(self.tr('Queues and acknowledgements'))
        ql = QVBoxLayout(queues)
        self.queues = label('—', True)
        ql.addWidget(self.queues)
        self.review_public_queue = QPushButton(self.tr('Review public queue'))
        ql.addWidget(self.review_public_queue)
        side.addWidget(queues)
        side.addStretch(1)
        self.restoring = False
        self._changed(emit=False)
        self._arrange()

    def resizeEvent(self, event):
        """Stack cards on small windows instead of clipping translated controls."""
        super().resizeEvent(event)
        self._arrange()

    def _arrange(self):
        """Use two configuration columns and a status column only when they fit."""
        wide = self.width() >= 1250
        middle = self.width() >= 850
        positions = ((0, 0), (0, 1), (1, 0), (1, 1), (0, 2, 2, 1)) if wide else (
            ((0, 0), (0, 1), (1, 0), (1, 1), (2, 0, 1, 2)) if middle else
            ((0, 0), (1, 0), (2, 0), (3, 0), (4, 0)))
        if positions == self._positions:
            return
        self._positions = positions
        for widget in (self.nodes['primary'], self.reserve_box, self.private, self.public, self.sidebar):
            self.grid.removeWidget(widget)
        for widget, position in zip((self.nodes['primary'], self.reserve_box, self.private, self.public, self.sidebar), positions):
            self.grid.addWidget(widget, *position, alignment=Qt.AlignmentFlag.AlignTop)
        self.grid.setColumnStretch(0, 1)
        self.grid.setColumnStretch(1, 1 if middle else 0)
        self.grid.setColumnStretch(2, 1 if wide else 0)

    def _changed(self, unused=None, emit=True):
        """Persist independent drafts without sending or implicitly starting a route."""
        if self.restoring:
            return
        self.nodes['reserve'].setEnabled(self.reserve_switch.isChecked())
        if not self.reserve_switch.isChecked():
            self.nodes['reserve'].status.setText(self.tr('Reserve disabled'))
        elif self.nodes['reserve'].status.text() == self.tr('Reserve disabled'):
            self.nodes['reserve'].status.setText(self.tr('Connection checked') if self.nodes['reserve'].state.get('connected') else self.tr('Not checked'))
        self.remote.setEnabled(self.heartbeat.isChecked())
        self.period.setEnabled(self.heartbeat.isChecked())
        self.value.update(watchdog=self.watchdog.isChecked(), heartbeat=self.heartbeat.isChecked(),
            resume=self.resume.isChecked(),
            target=self.remote.currentData() or self.value['target'], interval=self.period.currentData(),
            reserve_enabled=self.reserve_switch.isChecked())
        for role, node in self.nodes.items():
            profile = node.profile()
            if profile:
                self.value[role] = profile
        if emit:
            self.changed.emit(deepcopy(self.value))

    def add_devices(self, rows):
        """Publish one shared discovery result set to independent endpoint choices."""
        for node in self.nodes.values():
            node.add_devices(rows)

    def result(self, role, value, error='', selection=None):
        """Route an asynchronous result exclusively to its originating configuration card."""
        self.nodes[role].result(value, error, selection)

    def apply_profile(self, role, proof, state=None):
        """Remember an acknowledged Use action and optionally display a restored profile."""
        self.value['active'] = role
        self.applied = deepcopy(proof)
        if state is None:
            return
        node = self.nodes[role]
        self.restoring = True
        try:
            node.saved = deepcopy(proof)
            node.add_devices([proof['selection']])
            node.endpoint.setCurrentIndex(node.endpoint_index(proof['selection']))
            node.channel.setCurrentIndex(-1)
            node.peer.setCurrentIndex(-1)
            node.result(state)
        finally:
            self.restoring = False

    def route_targets(self, state=None):
        """Return only visible choices that still match the acknowledged radio, key and channel."""
        node = self.nodes[self.value['active']]
        proof = self.applied or {}
        live = node.state if state is None else state
        endpoint_index = node.endpoint_index(proof.get('selection'))
        if (endpoint_index < 0 or endpoint_index != node.endpoint.currentIndex() or node.busy
                or not node.state.get('connected') or not live.get('connected')
                or not proof.get('radio_id') or live.get('radio_id') != proof['radio_id']):
            return False, None, None
        peer = node.peer.currentData()
        if (not proof.get('peer_key') or peer != proof.get('peer') or not any(
                row['id'] == peer and row.get('key') == proof['peer_key'] for row in live.get('nodes', ()))):
            peer = None
        channel = node.channel.currentData()
        if (not proof.get('channel_fingerprint') or channel != proof.get('channel') or not any(
                row['index'] == channel and row.get('fingerprint') == proof['channel_fingerprint']
                for row in live.get('channels', ()))):
            channel = None
        return True, peer, channel

    def show_routes(self, private, public, private_source='', public_source='', state=None):
        """Show checked routing selections independently of link and running status."""
        node = self.nodes[self.value['active']]
        applied, _, _ = self.route_targets(state)
        rows = []
        if applied:
            rows.append('✓ Meshtastic · ' + node.endpoint.currentText())
        if private:
            rows.append('✓ ' + self.tr('Private Bridge') + ' · ' + private_source + ' ↔ ' + node.peer.currentText())
        if public:
            rows.append('✓ ' + self.tr('Public Bridge') + ' · ' + public_source + ' ↔ ' + node.channel.currentText())
        self.selection_summary.setText('\n'.join(rows))
        self.selection_summary.setVisible(bool(rows))

    def sync_active_profile(self, proof, state, running):
        """Display an exact restored route only after the engine verified its identities."""
        if not running or not isinstance(proof, dict) or not proof.get('radio_id') or self.applied == proof:
            return False
        try:
            from bridge_supervision import validate_profile
            validate_profile(state, proof, bool(proof.get('peer_key')), bool(proof.get('channel_fingerprint')))
        except ValueError:
            return False
        role = self.value['active']
        if self.nodes[role].endpoint_index(proof['selection']) < 0:
            role = next((candidate for candidate, node in self.nodes.items()
                         if node.endpoint_index(proof['selection']) >= 0), role)
        self.apply_profile(role, proof, state)
        return True

    def update_state(self, state, supervision=None, queued=0, public_queued=0, phone=False, running=False,
                     queue_state=None, restoring=False):
        """Render real cache values with timestamps and keep service proof separate from ACKs."""
        active = self.value['active']
        for role, node in self.nodes.items():
            node.running = running or restoring
            node._render()
            checked = active == role and self.route_targets()[0]
            node.setTitle(self.tr('Primary node' if role == 'primary' else 'Reserve node')
                          + (' · ✓ ' + self.tr('Active') if checked else ''))
        self.reserve_switch.setEnabled(not (running or restoring) and active != 'reserve')
        self.links.setText('Meshtastic: ' + self.tr('Connected' if state.get('connected') else 'Disconnected')
            + '\n' + self.network + ': ' + self.tr('Connected' if phone else 'Waiting for connection'))
        rows = [row for row in state.get('nodes', ()) if row.get('key')]
        signature = [(r['id'], r['name'], r['key']) for r in rows]
        if getattr(self.remote, '_signature', None) != signature:
            self.remote.blockSignals(True)
            self.remote.clear()
            for row in rows:
                self.remote.addItem(row['name'] + f" · !{row['id']:08x}", row['id'])
            self.remote.setCurrentIndex(self.remote.findData(self.value['target']))
            self.remote.blockSignals(False)
            self.remote._signature = signature
        heartbeat = supervision or {}
        stamp = heartbeat.get('last_pong')
        reasons = dict(disconnected='Radio is not connected', firmware='PKI requires firmware 2.5+', target='Select a PKI recipient')
        message = (self.tr('Last PONG') + ': ' + datetime.fromtimestamp(stamp).strftime('%Y-%m-%d %H:%M:%S')) if stamp else self.tr('Link unconfirmed' if self.heartbeat.isChecked() else 'Check disabled')
        if stamp and (heartbeat.get('last_pong_age') or 0) > 2 * self.value['interval']:
            message += ' · ' + self.tr('Stale')
        if self.heartbeat.isChecked() and heartbeat.get('reason') in reasons:
            message += '\n' + self.tr(reasons[heartbeat['reason']])
        self.pong.setText(message)
        metrics = state.get('metrics', {})
        lines = [self.tr('Active') + ': ' + self.tr('Primary node' if active == 'primary' else 'Reserve node')]
        for key, title, unit in (('batteryLevel', 'Battery', '%'), ('voltage', 'Voltage', 'V'),
                ('channelUtilization', 'Channel utilization', '%'), ('airUtilTx', 'TX airtime', '%')):
            value = metrics.get(key)
            rendered = (f'{value:g} {unit}' if isinstance(value, (int, float)) else '—')
            if key == 'batteryLevel' and isinstance(value, (int, float)) and value > 100:
                rendered = self.tr('External power')
            lines.append(self.tr(title) + ': ' + rendered)
        stamp = metrics.get('updated_at')
        lines.append((self.tr('Last telemetry') + ': ' + datetime.fromtimestamp(stamp).strftime('%H:%M:%S') + (' · ' + self.tr('Stale') if time.time() - stamp > 300 else '')) if stamp else self.tr('Telemetry age unknown'))
        statistics = state.get('statistics', {})
        rssi, snr = statistics.get('last_rssi'), statistics.get('last_snr')
        if rssi is not None or snr is not None:
            lines.append(self.tr('Last packet RSSI / SNR') + f': {rssi if rssi is not None else "—"} dBm / {snr if snr is not None else "—"} dB')
            stamp = statistics.get('last_rx_at')
            if stamp:
                lines.append(datetime.fromtimestamp(stamp).strftime('%H:%M:%S') + (' · ' + self.tr('Stale') if time.time() - stamp > 300 else ''))
        self.metrics.setText('\n'.join(lines))
        detail = queue_state or {}
        public = detail.get('public_state', {})
        lines = [self.tr('Private Bridge') + ': ' + str(queued), self.tr('Public Bridge') + ': ' + str(public_queued),
            self.tr('Radio ACK / errors') + ': ' + str(statistics.get('confirmed', 0)) + ' / ' + str(statistics.get('failed', 0)),
            self.tr('Waiting / missing ACK') + ': ' + str(statistics.get('pending', 0)) + ' / ' + str(statistics.get('unconfirmed', 0)),
            self.tr('Uncertain private / public') + ': ' + str(detail.get('private_uncertain', 0)) + ' / ' + str(public.get('uncertain', 0)),
            self.tr('Capacity rejections') + ': ' + str(public.get('overflows', 0) + detail.get('input_dropped', 0))]
        if public.get('waiting_once'):
            lines.append(self.tr('Waiting for one-shot sync'))
        self.queues.setText('\n'.join(lines))


def compact_actions(window):
    """Apply one consistent action geometry across administrator and settings tabs."""
    for control in window.findChildren(QPushButton):
        control.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
    for layout in window.findChildren(QHBoxLayout):
        if layout.count() and all(isinstance(layout.itemAt(i).widget(), QPushButton) for i in range(layout.count())):
            layout.addStretch(1)


def park_contents(layout, parking):
    """Reparent legacy presentation widgets without deleting their signals or state owners."""
    while layout.count():
        item = layout.takeAt(0)
        if item.widget():
            item.widget().setParent(parking)
        elif item.layout():
            park_contents(item.layout(), parking)


def detach_public_channel(public, parking):
    """Let the node cards own channel presentation while retaining the original policy model."""
    form = public.fields.layout()
    caption = form.labelForField(public.channel)
    if caption:
        form.removeWidget(caption)
        caption.setParent(parking)
    for control in (public.channel, public.refresh, public.create):
        form.removeWidget(control)
        control.setParent(parking)
    form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapAllRows)
    public.enabled.setAccessibleName(public.enabled.text())
    public.enabled.setText('')
    public.fields.setObjectName('CardContent')
