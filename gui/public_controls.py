"""Public bridge controls embedded in the existing Bridge page."""
from dataclasses import asdict
import secrets
from PySide6.QtCore import Qt, Signal, QSize, QRect, QSignalBlocker
from PySide6.QtGui import QPainter, QColor, QPalette
from PySide6.QtWidgets import (QCheckBox, QComboBox, QFormLayout, QGroupBox, QHBoxLayout,
    QInputDialog, QLabel, QMessageBox, QPushButton, QSizePolicy, QSpinBox, QVBoxLayout, QWidget)
from public_bridge import PublicSettings, public_channel_consent


class ModeSwitch(QCheckBox):
    """An accessible checkable slider with the native checkbox keyboard contract."""
    def __init__(self, title, parent=None):
        """Initialize the owned public-mode or IPC state without starting device discovery."""
        super().__init__(title, parent)
        self.setMinimumHeight(28)
        policy = self.sizePolicy()
        policy.setHeightForWidth(True)
        self.setSizePolicy(policy)
        self._available = True
        self._requested = False

    def requested(self):
        """Retain the checked preference while its target is temporarily unavailable."""
        return self.isChecked() if self._available else self._requested

    def set_requested(self, checked):
        """Restore a saved preference without turning on an unavailable route."""
        self._requested = bool(checked)
        self.setChecked(self._available and self._requested)

    def set_available(self, available):
        """Show an idle, disabled switch until its route has a target."""
        if self._available != available:
            requested = self.requested()
            self._available = available
            with QSignalBlocker(self):
                self.set_requested(requested)
        self.setEnabled(available)

    def sizeHint(self):
        """Reserve native text width beside the slider at the current DPI/font size."""
        return QSize(self.fontMetrics().horizontalAdvance(self.text()) + 52, 30)

    def minimumSizeHint(self):
        """Allow translated labels to wrap instead of forcing horizontal window overflow."""
        return QSize(140 if self.text() else 46, 30)

    def heightForWidth(self, width):
        """Keep both the keyboard checkbox and its complete label visible at high DPI."""
        bounds = self.fontMetrics().boundingRect(QRect(0, 0, max(40, width - 46), 2000),
            Qt.TextFlag.TextWordWrap, self.text())
        return max(30, bounds.height() + 8)

    def hitButton(self, point):
        """Retain an accessible full-row mouse target as well as keyboard toggling."""
        return self.rect().contains(point)

    def paintEvent(self, event):
        """Draw the independent On/Off slider using the current theme's text palette."""
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        if not self.isEnabled():
            painter.setOpacity(.45)
        rtl = self.layoutDirection() == Qt.LayoutDirection.RightToLeft
        x, y = (self.width() - 38 if rtl else 2), (self.height() - 18) // 2
        painter.setPen(Qt.PenStyle.NoPen)
        from gui.themes import theme_color
        painter.setBrush(QColor(theme_color(self, 'ACCENT')) if self.isChecked() else self.palette().mid().color())
        painter.drawRoundedRect(x, y, 34, 18, 9, 9)
        painter.setBrush(QColor('white'))
        painter.drawEllipse(x + (18 if self.isChecked() else 2), y + 2, 14, 14)
        group = QPalette.ColorGroup.Active if self.isEnabled() else QPalette.ColorGroup.Disabled
        painter.setPen(self.palette().color(group, QPalette.ColorRole.WindowText))
        area = QRect(0 if rtl else 46, 0, self.width() - 46, self.height())
        painter.drawText(area, Qt.TextFlag.TextWordWrap | Qt.AlignmentFlag.AlignVCenter | (Qt.AlignmentFlag.AlignRight if rtl else Qt.AlignmentFlag.AlignLeft), self.text())
        if self.hasFocus():
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRect(self.rect().adjusted(0, 0, -1, -1))


class PublicControls(QGroupBox):
    changed = Signal()
    presentationChanged = Signal()
    refreshRequested = Signal()
    createRequested = Signal(str)
    syncRequested = Signal()

    def __init__(self, network, translate=lambda text: text, parent=None):
        """Initialize the owned public-mode or IPC state without starting device discovery."""
        self.translate = translate
        super().__init__(translate('Public Bridge'), parent)
        self.network = network
        self._restoring = False
        self._running = False
        self._source = ''
        self._channel = -1
        self._channel_consent = ''
        self.attribution = QGroupBox(translate('Forwarded messages in Meshtastic'), self)
        attribution_layout = QVBoxLayout(self.attribution)
        self.show_tag = QCheckBox(translate('Show source tag'))
        self.show_nickname = QCheckBox(translate('Show sender nickname'))
        for control in (self.show_tag, self.show_nickname):
            control.setChecked(control is self.show_nickname)
            attribution_layout.addWidget(control)
            control.toggled.connect(self._presentation_changed)
        detail = QLabel(translate('Changes apply to newly forwarded messages. Settings are saved automatically.'))
        detail.setWordWrap(True)
        attribution_layout.addWidget(detail)
        self.preview = QLabel()
        self.preview.setTextFormat(Qt.TextFormat.PlainText)
        self.preview.setWordWrap(True)
        attribution_layout.addWidget(self.preview)
        self._render_preview()
        layout = QVBoxLayout(self)
        self.enabled = ModeSwitch(translate('Public Bridge — On / Off'))
        layout.addWidget(self.enabled)
        self.fields = QWidget()
        form = QFormLayout(self.fields)
        self.source = QComboBox()
        self.source.setPlaceholderText(translate('Select a forum' if network == 'Briar' else 'Select the Bitchat public chat'))
        if network == 'Bitchat':
            self.source.addItem(translate('Public Chat'), 'public')
            self.source.setCurrentIndex(-1)
        form.addRow(translate('Forum' if network == 'Briar' else 'Public Chat'), self.source)
        self.channel = QComboBox()
        self.channel.setPlaceholderText(translate('Select a Meshtastic channel'))
        form.addRow(translate('Channel'), self.channel)
        row = QHBoxLayout()
        self.refresh = QPushButton(translate('Refresh channels'))
        self.create = QPushButton(translate('Create secondary channel'))
        for button in (self.refresh, self.create):
            button.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        row.addWidget(self.refresh); row.addWidget(self.create)
        row.addStretch(1)
        form.addRow('', row)
        self.direction, self.mode = QComboBox(), QComboBox()
        self.direction.setProperty('translateOptions', True)
        self.mode.setProperty('translateOptions', True)
        if network == 'Bitchat':
            self.source.setProperty('translateOptions', True)
        for value, title in (('both', 'Both directions'), ('radio', 'To Meshtastic'), ('chat', 'To ' + network)):
            self.direction.addItem(translate(title), value)
        for value, title in (('automatic', 'Automatic'), ('interval', 'Interval'), ('once', 'Once')):
            self.mode.addItem(translate(title), value)
        self.interval = QSpinBox()
        self.interval.setRange(5, 86400); self.interval.setValue(60)
        self.interval.setSuffix(translate(' sec'))
        form.addRow(translate('Direction'), self.direction)
        form.addRow(translate('Mode'), self.mode)
        form.addRow(translate('Transfer interval'), self.interval)
        self.sync = QPushButton(translate('Synchronize once'))
        form.addRow(self.sync)
        layout.addWidget(self.fields)
        self.notice = QLabel(translate('Forwarded text and enabled nicknames are shared with the destination audience. '
            'Open channels and factory preset keys offer no confidentiality. '
            'Gateway labels do not verify the original author.'))
        self.notice.setWordWrap(True)
        self.notice.setTextFormat(Qt.TextFormat.PlainText)
        layout.addWidget(self.notice)
        self.status = QLabel()
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self.enabled.toggled.connect(self._changed)
        for control in (self.source, self.channel, self.direction, self.mode):
            control.currentIndexChanged.connect(self._changed)
        self.interval.valueChanged.connect(self._changed)
        self.refresh.clicked.connect(self.refreshRequested)
        self.create.clicked.connect(self._create)
        self.sync.clicked.connect(self.syncRequested)
        self._render()

    def _create(self):
        """Ask for a secondary channel name only after the user presses Create."""
        name, okay = QInputDialog.getText(self, self.translate('Create secondary channel'),
            self.translate('Channel name (1–11 UTF-8 bytes)'), text=f'Mesh{secrets.randbelow(10000):04d}')
        if okay:
            self.createRequested.emit(name)

    def _render_preview(self):
        """Preview the two independent prefixes on a newly forwarded message."""
        tag = f'[{self.network.lower()}] ' if self.show_tag.isChecked() else ''
        nickname = self.translate('Sender') + ': ' if self.show_nickname.isChecked() else ''
        self.preview.setText(self.translate('Preview') + ' · ' + tag + nickname + self.translate('Message'))

    def _presentation_changed(self):
        """Publish attribution edits without changing route selections."""
        self._render_preview()
        if not self._restoring:
            self.presentationChanged.emit()

    def _changed(self, *_args):
        """Publish a mode-setting change while retaining both modes values."""
        if self._restoring:
            return
        if self.sender() is self.enabled and not self.enabled.requested():
            self._channel_consent = ''
        if self.sender() is self.source or self.source.currentData() is not None:
            self._source = self.source.currentData() or ''
        if self.sender() is self.channel or self.channel.currentData() is not None:
            channel = self.channel.currentData()
            self._channel = channel if channel is not None else -1
        self._render()
        self.changed.emit()

    def _render(self):
        """Enable only this mode settings according to its switch and scheduling policy."""
        self.fields.setEnabled(self.enabled.isChecked())
        self.interval.setEnabled(self.mode.currentData() == 'interval')
        self.sync.setEnabled(self._running and self.enabled.isChecked() and self.mode.currentData() == 'once')

    def set_running(self, running):
        """Enable the one-shot action only while its own forwarding route is running."""
        self._running = bool(running)
        self._render()

    def set_target_available(self, available):
        """Gate public source controls on a selected Meshtastic channel."""
        self.enabled.set_available(available)
        self._render()

    def settings(self):
        """Return independently versioned mode preferences for protected persistence."""
        return asdict(PublicSettings(self.enabled.requested(), self._source, self._channel,
            self.direction.currentData(), self.mode.currentData(), self.interval.value(),
            self.show_tag.isChecked(), self.show_nickname.isChecked(), self._channel_consent))

    def approve_channel(self, state, *, new_start=False):
        """Confirm the exact open channel on an explicit activation, keeping Cancel safe."""
        settings = self.settings()
        required = public_channel_consent(settings, state)
        if not required or (not new_start and required == settings['channel_consent']):
            return True
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Warning)
        box.setWindowTitle(self.translate('Public channel confirmation'))
        box.setTextFormat(Qt.TextFormat.PlainText)
        box.setText(self.translate('This channel is open or uses a public preset key. Anyone with access to the channel can read the forwarded messages. Start public forwarding on this channel?'))
        box.setInformativeText(self.translate('Channel') + ' ' + str(settings['channel']))
        box.setStandardButtons(QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel)
        box.setDefaultButton(QMessageBox.StandardButton.Cancel)
        accepted = box.exec() == QMessageBox.StandardButton.Yes
        box.deleteLater()
        current = self.settings()
        if accepted and public_channel_consent(current, state) == required:
            self._channel_consent = required
            return True
        self._channel_consent = ''
        return False

    def restore(self, value):
        """Restore saved public preferences without selecting an unavailable source or channel."""
        settings = PublicSettings.read(value)
        self._restoring = True
        try:
            self.enabled.set_requested(settings.enabled)
            self._source, self._channel = settings.source, settings.channel
            self._channel_consent = settings.channel_consent
            self.source.setCurrentIndex(self.source.findData(self._source))
            self.channel.setCurrentIndex(self.channel.findData(self._channel))
            self.direction.setCurrentIndex(self.direction.findData(settings.direction))
            self.mode.setCurrentIndex(self.mode.findData(settings.mode))
            self.interval.setValue(settings.interval)
            self.show_tag.setChecked(settings.show_tag)
            self.show_nickname.setChecked(settings.show_nickname)
        finally:
            self._restoring = False
        self._render()
        self._render_preview()

    def update_choices(self, channels, forums=None):
        """Reconcile node-provided channels and native forums by stable identifiers."""
        self._restoring = True
        try:
            signature = [(row['index'], row['name'], row.get('shared_secret')) for row in channels]
            if getattr(self.channel, '_signature', None) != signature:
                self.channel.clear()
                for index, name, shared_secret in signature:
                    warning = ' · ' + self.translate('Open or preset key') if shared_secret is False else ''
                    self.channel.addItem(f'{name} · {index}{warning}', index)
                self.channel._signature = signature
            self.channel.setCurrentIndex(self.channel.findData(self._channel))
            if forums is not None:
                signature = [(row['id'], row['name']) for row in forums]
                if getattr(self.source, '_signature', None) != signature:
                    self.source.clear()
                    for identity, name in signature:
                        self.source.addItem(name, identity)
                    self.source._signature = signature
                self.source.setCurrentIndex(self.source.findData(self._source))
        finally:
            self._restoring = False

    def valid(self):
        """Require an explicitly selected available source and channel."""
        return bool(self.source.currentData() == self._source and self._source
            and self.channel.currentData() == self._channel and self._channel >= 0)
