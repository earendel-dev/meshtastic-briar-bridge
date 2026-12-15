"""Bridge-first desktop controls for native Briar messaging and explicit radio routing."""
from __future__ import annotations

from app_updates import display_version

import json
import html
from pathlib import Path
from urllib.parse import quote

from PySide6.QtCore import QSignalBlocker, Qt, QTimer
from PySide6.QtGui import QCloseEvent
from PySide6.QtWidgets import (QSizePolicy, QApplication, QCheckBox, QComboBox, QFileDialog, QFormLayout,
    QGroupBox, QHBoxLayout, QInputDialog, QLabel, QLineEdit, QListWidget, QListWidgetItem,
    QMainWindow, QMessageBox, QPlainTextEdit, QPushButton, QScrollArea, QSpinBox,
    QSplitter, QTabWidget, QVBoxLayout, QWidget, QDialog, QDialogButtonBox)

from gui.widgets.common import style_sheet, OK, ERROR
from gui.list_hints import list_hint
from gui.themes import apply_theme, normalize_theme, set_tone, THEME_CHOICES
from gui.widgets.tabs import EqualTabBar
from gui.worker import EngineWorker
from gui.meshtastic_chat import ChatController, MeshtasticChatPage
from gui.contact_book import ContactBook, radio_contact_rows
from gui.public_queue import PublicQueueDialog
from gui.choice_dialog import ChoiceDialog
from gui.remote_contact_dialog import RemoteContactDialog
from shiboken6 import isValid
from gui.radio_adapter import discover as discover_admin_radios
from gui.qr import contact_qr
from gui.desktop import DesktopController
from gui.app_updates import AppUpdates, UpdatesPanel
from gui.journal_view import JournalView
from desktop_notices import NOTICES
from message_attribution import own_message
from public_bridge import radio_text
from gui.language import LANGUAGES, Localizer

from remote_contacts import CONTACT_NOTE, CONTACT_UNAVAILABLE, DUPLICATE_WARNING, contact_author
from app_version import APP_NAME, VERSION
from chat_scroll import update_transcript
from gui.widgets.input_controls import ExplicitComboBox as QComboBox, ExplicitSpinBox as QSpinBox


def label(text=''):
    """Create a plain-text label so untrusted peer names never become markup."""
    widget = QLabel(text)
    widget.setTextFormat(Qt.TextFormat.PlainText)
    widget.setWordWrap(True)
    return widget


def button(text, action):
    """Construct a compact button with one explicit action handler."""
    widget = QPushButton(text)
    widget.clicked.connect(action)
    return widget



def filter_items(widget, text):
    """Filter displayed choices by their full stored identity without changing selection."""
    widget._filter_query = text
    query = text.strip().casefold()
    for index in range(widget.count()):
        item = widget.item(index)
        searchable = item.text() + ' ' + json.dumps(item.data(Qt.ItemDataRole.UserRole), ensure_ascii=False)
        item.setHidden(query not in searchable.casefold())


class ChatPanel(QWidget):
    """Keep list and transcript aligned, with a full-width counted composer below."""

    TEXT_LIMIT = 4096

    def __init__(self, send, selection, *, search=True, compose_text=own_message,
                 available, recipient_key=None):
        """Build an independent administrator view that has no forwarding controls."""
        super().__init__()
        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 14, 14, 14)
        layout.setSpacing(10)
        self.filter = QLineEdit()
        self.filter.setPlaceholderText('Name or ID')
        self.filter.setClearButtonEnabled(True)
        self.filter.textChanged.connect(self._filter)
        if search:
            layout.addWidget(self.filter)
        split = QSplitter()
        split.setChildrenCollapsible(False)
        split.setHandleWidth(8)
        self.list = QListWidget()
        self.list.setMinimumWidth(200)
        self.list.currentItemChanged.connect(lambda current, previous: selection(current))
        self.transcript = QPlainTextEdit()
        self.transcript.setReadOnly(True)
        self.transcript.document().setMaximumBlockCount(2000)
        split.addWidget(self.list)
        split.addWidget(self.transcript)
        split.setStretchFactor(1, 3)
        layout.addWidget(split, 1)
        self.compose = QPlainTextEdit()
        self.compose.setMinimumHeight(72)
        self.compose.setMaximumHeight(110)
        self.compose.setPlaceholderText('Message')
        layout.addWidget(self.compose)
        row = QHBoxLayout()
        self.count = label('')
        self.count.setWordWrap(True)
        self.count.setProperty('translationDisabled', True)
        self.limit = self.TEXT_LIMIT
        self.compose_text = compose_text
        self.available = available
        self.recipient_key = recipient_key
        self._sending = {}
        self._draft_revision = 0
        self._draft_target = None
        self.compose.textChanged.connect(self._text_changed)
        row.addWidget(self.count, 1)
        self.send = button('Send', send)
        self.send.setEnabled(False)
        self.list.currentItemChanged.connect(self._count)
        row.addWidget(self.send)
        layout.addLayout(row)

    def _text_changed(self):
        """Distinguish a newly edited draft even if its text equals an earlier one."""
        self._draft_revision += 1
        self._count()

    def _count(self, *_):
        """Show the UTF-8 budget for the text and its attribution."""
        target = self._send_target()
        if target != self._draft_target:
            previous, self._draft_target = self._draft_target, target
            if previous is not None:
                self.compose.clear()
        draft = self.compose_text(self.compose.toPlainText())
        localizer = getattr(self.window(), 'localizer', None)
        self.count.setText(draft.counter(self.limit, localizer.text if localizer else str))
        self.send.setEnabled(self.available() and target is not None
                             and target not in self._sending and draft.fits(self.limit))

    def _send_target(self):
        """Resolve the current native recipient identity, or this account's blog."""
        if self.recipient_key is None:
            return True
        item = self.list.currentItem()
        return self.recipient_key(item.data(Qt.ItemDataRole.UserRole)) if item else None

    def submit_text(self, submit):
        """Own one submission per target and clear only the draft it submitted."""
        self._count()
        target = self._send_target()
        if target is None or target in self._sending or not self.available():
            return
        draft = self.compose_text(self.compose.toPlainText())
        if not draft.fits(self.limit):
            return
        operation = object()
        revision = self._draft_revision
        self._sending[target] = operation
        self._count()

        def finished(_result, error):
            """Release the send gate while retaining newer edits and other targets."""
            if self._sending.get(target) is not operation:
                return
            self._sending.pop(target)
            if (not error and self._send_target() == target
                    and self._draft_revision == revision):
                self.compose.clear()
            self._count()

        if submit(draft.text, finished) is None:
            finished(None, 'operation_busy')

    def _filter(self, text):
        """Filter existing rows without changing contact identities or subscriptions."""
        filter_items(self.list, text)


class MainWindow(QMainWindow):
    """Present route settings separately from independent administrator conversations."""

    def __init__(self, root: Path, profile):
        """Construct the entire UI before starting its asynchronous protocol owner."""
        super().__init__()
        self.root, self.profile = root, profile
        self.localizer = Localizer(self, profile.values.get('language', 'en'))
        self._language_pending = None
        self._presentation_pending = None
        self._presentation_saving = None
        self.worker = EngineWorker(root, profile)
        self.worker.event.connect(self._event)
        self.worker.completed.connect(self._completed)
        self.app_updates = AppUpdates(self, APP_NAME, VERSION, self.localizer.text,
                                      getattr(self.worker, 'journal', lambda _: None), self._update_notice,
                                      network_route=self._application_update_route)
        self.callbacks = {}
        self.state = {}
        self.confirmed = set()
        self._allow_close = False
        self._closing = False
        self._force_close = False
        self._ready = False
        self._last_start_error = ''
        self._bridge_starting = None
        self._bridge_stopping = None
        self._chat_poll = False
        self._forum_poll = False
        self._forum_list_poll = False
        self._blog_poll = False
        self._contacts_poll = False
        self._contacts_epoch = 0
        self._saved_contact_rows = []
        self._displayed_private = None
        self._displayed_forum = None
        self._radio_choice = None
        self._bridge_choice = None
        self._discovered = {}
        self._searching = False
        self._search_kind = None
        self._settings_saved = None
        self.setWindowTitle(APP_NAME)
        self.setMinimumSize(960, 620)
        self._theme = normalize_theme(profile.values.get('ui_theme', 'bitchat'))
        self._theme_saving = False
        apply_theme(self, self._theme)
        base = QWidget()
        layout = QVBoxLayout(base)
        layout.setContentsMargins(18, 16, 18, 14)
        layout.setSpacing(12)
        top = QHBoxLayout()
        self.headline = label(self.localizer.text('Starting client…'))
        self.headline.setProperty('translationDisabled', True)
        titles = QVBoxLayout()
        titles.setSpacing(3)
        brand = label(APP_NAME)
        brand.setObjectName('Brand')
        titles.addWidget(brand)
        self.bridge_identity = label(self.profile.values.get('nickname', ''))
        self.bridge_identity.setObjectName('Muted')
        self.bridge_identity.setProperty('translationDisabled', True)
        titles.addWidget(self.bridge_identity)
        titles.addWidget(self.headline)
        top.addLayout(titles, 1)
        self.language = QComboBox()
        for title, code in LANGUAGES:
            self.language.addItem(title, code)
        self.language.setCurrentIndex(max(0, self.language.findData(self.localizer.language)))
        self.language.currentIndexChanged.connect(self._language_changed)
        top.addWidget(label(display_version(VERSION)))
        layout.addLayout(top)
        actions = QHBoxLayout()
        self.start_button = button('Start bridge', self._start_bridge)
        self.start_button.setObjectName('Primary')
        self.stop_button = button('Stop bridge', self._stop_bridge)
        self.stop_button.setObjectName('Primary')
        self.wipe_button = button('Wipe', self._wipe)
        self.wipe_button.setObjectName('Danger')
        for widget in (self.start_button, self.stop_button, self.wipe_button):
            actions.addWidget(widget, 1)
        layout.addLayout(actions)
        self.tabs = QTabWidget()
        self.tabs.setTabBar(EqualTabBar())
        self.tabs.setUsesScrollButtons(True)
        self.tabs.setElideMode(Qt.TextElideMode.ElideNone)
        self.tabs.currentChanged.connect(self._tab_changed)
        layout.addWidget(self.tabs, 1)
        self.setCentralWidget(base)
        self._build_bridge()
        self._radio_chat = ChatController(discover_admin_radios,
            lambda: dict(self.profile.values['radio']) if self._radio_choice and self.profile.values.get('radio') else None, self,
            journal=getattr(self.worker, 'journal', None))
        self.meshtastic_chat = MeshtasticChatPage(self._radio_chat, self.localizer.text,
            compose_text=self._own_text)
        self.tabs.addTab(self.meshtastic_chat, 'Meshtastic chat')
        self.forums = ChatPanel(self._send_forum, lambda item: self._load_forum(),
            compose_text=self._own_text, available=self._chat_available, recipient_key=lambda row: row['id'])
        forum_actions = QHBoxLayout()
        for title, action in (('New forum', self._new_forum), ('Invite contact', self._invite_forum),
                              ('Invitations', self._forum_invitations), ('Leave', self._leave_forum)):
            forum_actions.addWidget(button(title, action), 1)
        self.forums.layout().insertLayout(1, forum_actions)
        self.tabs.addTab(self.forums, 'Forums')
        self.private = ChatPanel(self._send_private, lambda item: self._load_private(),
            compose_text=self._own_text, available=self._chat_available, recipient_key=lambda row: row['author']['id'])
        self.private.layout().addWidget(button('Clear conversation', self._clear_private))
        self.tabs.addTab(self.private, 'Private')
        self.contact_book = ContactBook(self.localizer.text, briar=True)
        self.contact_book.refreshRequested.connect(self._load_contacts)
        self.contact_book.deleteRequested.connect(self._delete_contact)
        self.contact_book.bulkDeleteRequested.connect(self._delete_older_contacts)
        self.contact_book.blockRequested.connect(self._block_contact)
        self.contact_book.saveNoteRequested.connect(self._save_contact_note)
        self.meshtastic_chat.controller.result.connect(self._contact_radio_result)
        self.blogs = ChatPanel(self._send_blog, lambda item: None,
            compose_text=self._own_text, available=self._chat_available)
        self.blogs.filter.setPlaceholderText('Name or text')
        self._blog_posts = []
        self.blogs.filter.textChanged.connect(self._render_blog_feed)
        self.blogs.list.hide()
        self.tabs.addTab(self.blogs, 'Blogs')
        self.tabs.addTab(self.contact_book, 'Contacts')
        self._build_blocklist()
        self.status_view = QPlainTextEdit()
        self.status_view.setReadOnly(True)
        self.tabs.addTab(self.status_view, 'Status')
        self._build_journal()
        self._build_settings()
        self.nodes.currentIndexChanged.connect(self._update_readiness)
        self._update_readiness()
        self.identity.setProperty('translationDisabled', True)
        self.localizer.apply(self)
        self._refresh_compose_limits()
        from gui.bridge_dashboard import compact_actions
        compact_actions(self)
        screen = self.screen() or QApplication.primaryScreen()
        available = screen.availableGeometry() if screen else None
        width = max(960, self.tabs.tabBar().sizeHint().width() + 40)
        self.resize(min(width, available.width() - 24) if available else width,
                    min(820, available.height() - 60) if available else 820)
        self.desktop = DesktopController(self)
        self.desktop.apply(self.profile.values.get('preferences', {}))
        self.chat_timer = QTimer(self)
        self.chat_timer.setInterval(3000)
        self.chat_timer.timeout.connect(self._refresh_chat)
        self.chat_timer.start()
        self.worker.start()

    def _language_changed(self):
        """Switch chrome immediately while saving its preference on the protocol owner thread."""
        code = self.language.currentData()
        self._language_pending = code
        self.localizer.set_language(code)
        self.updates_panel.refresh()
        self.contact_book._selected()
        self._update_readiness()
        self._refresh_compose_limits()
        if self._ready:
            self.call('language', code)
        if self.state:
            self._render()

    def _page(self, name):
        """Wrap long settings in a scroll area without increasing the minimum window size."""
        page, content = QScrollArea(), QWidget()
        page.setWidgetResizable(True)
        page.setWidget(content)
        layout = QVBoxLayout(content)
        layout.setContentsMargins(16, 14, 16, 16)
        layout.setSpacing(10)
        self.tabs.addTab(page, name)
        return layout

    def _build_bridge(self):
        """Present one explicit Briar source and one PKI radio recipient."""
        layout = self._page('Bridge')
        heading = label('1. Radio')
        heading.setObjectName('SectionTitle')
        layout.addWidget(heading)
        row = QHBoxLayout()
        self.search_buttons = []
        for text, kind in (('BT', 'ble'), ('COM', 'serial'), ('Wi-Fi', 'wifi')):
            control = button(text, lambda checked=False, mode=kind: self._search(mode))
            self.search_buttons.append(control)
            row.addWidget(control, 1)
        layout.addLayout(row)
        from wifi_security import wifi_warning
        layout.addWidget(wifi_warning())
        self.radio_list = QListWidget()
        self.radio_hint = list_hint(self.radio_list, 'Choose BT, COM or Wi-Fi to find a radio', compact=True)
        self.radio_list.itemChanged.connect(self._select_radio)
        layout.addWidget(self.radio_list)
        outer_layout = layout
        self.private_group = QGroupBox('Private Bridge')
        private_group_layout = QVBoxLayout(self.private_group)
        self.private_fields = QWidget()
        layout = QVBoxLayout(self.private_fields)
        layout.setContentsMargins(0, 0, 0, 0)
        private_group_layout.addWidget(self.private_fields)
        heading = label('2. Meshtastic recipient')
        heading.setObjectName('SectionTitle')
        layout.addWidget(heading)
        self.node_search = QLineEdit()
        self.node_search.setPlaceholderText('Name or ID')
        self.node_search.setClearButtonEnabled(True)
        self.node_search.textChanged.connect(self._filter_nodes)
        layout.addWidget(self.node_search)
        self.nodes = QComboBox()
        self.nodes.setPlaceholderText('Select recipient')
        self.nodes.setMaxVisibleItems(10)
        self.nodes.setMinimumContentsLength(12)
        self.nodes.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        layout.addWidget(self.nodes)
        heading = label('3. Briar contact')
        heading.setObjectName('SectionTitle')
        layout.addWidget(heading)
        self.contact_search = QLineEdit()
        self.contact_search.setPlaceholderText('Name or ID')
        self.contact_search.setClearButtonEnabled(True)
        self.contact_search.textChanged.connect(lambda text: filter_items(self.bridge_contacts, text))
        layout.addWidget(self.contact_search)
        self.bridge_contacts = QListWidget()
        self.contacts_hint = list_hint(self.bridge_contacts, 'Add a Briar contact in Settings', compact=True)
        self.bridge_contacts.itemChanged.connect(self._confirm_contact)
        layout.addWidget(self.bridge_contacts)
        heading = label('4. Bridge settings')
        heading.setObjectName('SectionTitle')
        layout.addWidget(heading)
        form = QFormLayout()
        self.direction = QComboBox()
        self.direction.setProperty('translateOptions', True)
        for text, value in (('Both directions', 'both'), ('To Briar', 'briar'), ('To Meshtastic', 'radio')):
            self.direction.addItem(text, value)
        self.mode = QComboBox()
        self.mode.setProperty('translateOptions', True)
        for text, value in (('Automatic', 'automatic'), ('Interval', 'interval'), ('Once', 'once')):
            self.mode.addItem(text, value)
        self.interval = QSpinBox()
        self.interval.setRange(5, 3600)
        self.interval.setValue(60)
        self.interval.setSuffix(' s')
        saved_private = self.profile.values.get('bridge_modes', {}).get('private') or self.profile.values.get('route') or {}
        for control, key in ((self.direction, 'direction'), (self.mode, 'mode')):
            selected = control.findData(saved_private.get(key))
            if selected >= 0:
                control.setCurrentIndex(selected)
        if type(saved_private.get('interval')) is int:
            self.interval.setValue(saved_private['interval'])
        form.addRow('Direction', self.direction)
        form.addRow('Mode', self.mode)
        form.addRow('Interval', self.interval)
        layout.addLayout(form)
        self.sync_once = button('Synchronize once', lambda: self.call('sync_once'))
        layout.addWidget(self.sync_once)
        from gui.public_controls import PublicControls, ModeSwitch
        modes = self.profile.values.get('bridge_modes', {})
        self.private_switch = ModeSwitch('Private Bridge — On / Off')
        self.private_switch.setChecked(modes.get('private_enabled', True))
        private_group_layout.insertWidget(0, self.private_switch)
        layout = outer_layout
        layout.addWidget(self.private_group)
        self.public_controls = PublicControls('Briar')
        self.public_controls.restore(modes.get('public', {}))
        layout.addWidget(self.public_controls)
        self.private_switch.toggled.connect(self._modes_changed)
        self.public_controls.changed.connect(self._modes_changed)
        self.public_controls.refreshRequested.connect(self._public_channels)
        self.public_controls.createRequested.connect(self._public_channels)
        self.public_controls.syncRequested.connect(lambda: self.call('public_sync'))
        self.direction.currentIndexChanged.connect(self._modes_changed)
        self.mode.currentIndexChanged.connect(self._modes_changed)
        self.interval.valueChanged.connect(self._modes_changed)
        heading = label('5. Readiness')
        heading.setObjectName('SectionTitle')
        layout.addWidget(heading)
        self.readiness = label('Radio: not selected\nContact: not selected\nBridge: stopped')
        layout.addWidget(self.readiness)
        layout.addStretch()
        self._build_dashboard(layout)

    def _build_dashboard(self, outer):
        """Recompose bridge presentation without replacing the native or radio owner."""
        from gui.bridge_dashboard import BridgeDashboard, park_contents, detach_public_channel
        self.private_fields.setObjectName('CardContent')
        self._legacy = QWidget(self)
        self._legacy.hide()
        park_contents(outer, self._legacy)
        park_contents(self.private_fields.layout(), self._legacy)
        form = QFormLayout()
        form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapAllRows)
        form.addRow('Briar contact', self.contact_search)
        form.addRow(self.bridge_contacts)
        self.contact_state = label()
        form.addRow(self.contact_state)
        self.bridge_contacts.setMinimumHeight(110)
        self.bridge_contacts.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        for title, widget in (('Direction', self.direction), ('Mode', self.mode), ('Interval', self.interval)):
            form.addRow(title, widget)
        for widget in (self.contact_search, self.bridge_contacts, self.direction, self.mode, self.interval):
            widget.show()
        self.private_fields.layout().addLayout(form)
        self.private_fields.layout().addWidget(self.sync_once)
        self.sync_once.show()
        self.private_group.show()
        self.private_fields.show()
        self.public_controls.show()
        self.private_switch.setAccessibleName(self.private_switch.text())
        self.private_switch.setText('')
        detach_public_channel(self.public_controls, self._legacy)
        self.dashboard = BridgeDashboard('Briar', self.private_group, self.public_controls,
            self.profile.values.get('autonomy'), self.localizer.text)
        outer.addWidget(self.dashboard)
        self.dashboard.queryRequested.connect(self._dashboard_query)
        self.dashboard.activateRequested.connect(self._dashboard_activate)
        self.dashboard.changed.connect(self._dashboard_changed)
        self.dashboard.review_public_queue.clicked.connect(self._open_public_queue)
        for node in self.dashboard.nodes.values():
            for control, kind in ((node.bt, 'ble'), (node.usb, 'serial'), (node.wifi, 'wifi')):
                control.clicked.connect(lambda checked=False, mode=kind: self._search(mode))

    def _dashboard_changed(self, value):
        """Recheck visible route choices as soon as the radio card draft changes."""
        self._update_readiness()
        self.call('supervision', value)

    def _dashboard_query(self, role, selection, action, args):
        """Apply SDK readback only to its originating node card on the Qt thread."""
        self._update_readiness()
        self.call('radio_setup', selection, action, args.get('radio_id', 0), args.get('index', -1),
            args.get('fingerprint', ''), args.get('name', ''),
            done=lambda value, error: self.dashboard.result(role, value or {}, error, selection))

    def _dashboard_activate(self, role, profile):
        """Use a validated manual configuration without copying any old route work."""
        bridge = self.state.get('bridge', {})
        if bridge.get('active') or bridge.get('resume_pending') or self._bridge_starting or self._bridge_stopping:
            return
        def selected(value, error):
            """Apply endpoint-specific recipient and channel only after connection completes."""
            if error:
                return
            self._radio_choice = profile['selection'].get('address') or profile['selection'].get('target')
            self.dashboard.apply_profile(role, profile)
            self.state['radio'] = value
            self._render()
            self.nodes.setCurrentIndex(self.nodes.findData(profile.get('peer')))
            self.public_controls._channel = profile.get('channel', -1)
            self.public_controls.update_choices(value.get('channels', []), self.state.get('sources', {}).get('forum', []))
            self.dashboard.value['active'] = role
            from copy import deepcopy
            self.call('supervision', deepcopy(self.dashboard.value))
            self._modes_changed()
            self._update_readiness()
        self.call('activate_profile', profile, self.private_switch.requested() and bool(profile.get('peer')),
            self.public_controls.enabled.requested() and profile.get('channel', -1) >= 0, done=selected)

    def _build_blocklist(self):
        """Keep chat availability independent of forwarding-only identity blocks."""
        layout = self.contact_book.layout()
        layout.addWidget(label('Selected contacts are excluded from bridge forwarding. Administrator chats remain available.'))
        self.blocks = QListWidget()
        self.blocks.itemChanged.connect(self._block)
        layout.addWidget(self.blocks)
        self.blocks.hide()

    def _build_journal(self):
        """Show a bounded anonymous session log with an explicit local text export."""
        page = QWidget()
        layout = QVBoxLayout(page)
        snapshot = getattr(self.worker, 'journal_snapshot', lambda: (0, (), 0))
        self.journal_view = JournalView(snapshot, self.localizer.text)
        self.journal = self.journal_view.text
        layout.addWidget(self.journal_view, 1)
        self.tabs.currentChanged.connect(lambda _: self.journal_view.refresh())
        layout.addWidget(button('Export TXT', self._export))
        self.tabs.addTab(page, 'Journal')

    def _bridge_sources(self):
        """Offer only authenticated contacts currently connected to the local client."""
        return [row for row in self.state.get('contacts', ()) if row.get('connected')]

    def _build_settings(self):
        """Present native identity, mutual contact links and applied transport settings."""
        layout = self._page('Settings')
        identity = QGroupBox('Identity and contacts')
        group = QVBoxLayout(identity)
        self.identity = label(self.profile.values['nickname'])
        group.addWidget(self.identity)
        self.link = QLineEdit()
        self.link.setReadOnly(True)
        group.addWidget(self.link)
        group.addWidget(button('Copy contact link', lambda: QApplication.clipboard().setText(self.link.text())))
        group.addWidget(button('Add nearby (QR)', self._nearby))
        group.addWidget(button('Show remote contact link QR', self._show_qr))
        group.addWidget(button('Add remotely (Tor link)', self._add_contact))
        self.pending = label()
        group.addWidget(self.pending)
        group.addWidget(label('Exchange Briar links with the other person. Both sides must add each other.'))
        group.addWidget(label(CONTACT_NOTE))
        layout.addWidget(identity)
        transport = QGroupBox('Briar connection channels')
        form = QFormLayout(transport)
        self.lan = QCheckBox('Wi-Fi / LAN')
        self.lan.setChecked(self.profile.values.get('lan', True))
        form.addRow(self.lan)
        self.bluetooth = QCheckBox('Bluetooth')
        self.bluetooth.setChecked(self.profile.values.get('bluetooth', True))
        form.addRow(self.bluetooth)
        self.bluetooth_state = label('Bluetooth: checking availability')
        form.addRow(self.bluetooth_state)
        self.internet = QCheckBox('Internet (Tor)')
        self.internet.setChecked(self.profile.values.get('internet', True))
        form.addRow(self.internet)
        form.addRow(label('Allowed channels. Apply changes; connect Tor separately.'))
        self.transport = QComboBox()
        self.transport.setProperty('translateOptions', True)
        for name, value in (('Smart connection', 'auto'), ('Direct', 'direct'), ('obfs4', 'obfs4'), ('Snowflake', 'snowflake'), ('WebTunnel', 'webtunnel')):
            self.transport.addItem(name, value)
        self.transport.setCurrentIndex(max(0, self.transport.findData(self.profile.values.get('tor_transport', 'auto'))))
        form.addRow('Tor transport', self.transport)
        self.bridges = QPlainTextEdit('\n'.join(self.profile.values.get('tor_bridges', [])))
        self.bridges.setMaximumHeight(90)
        self.bridges.setPlaceholderText('Custom bridge lines, one per line')
        form.addRow(self.bridges)
        self.auto_update = QCheckBox('Automatically update Tor when connected')
        self.auto_update.setChecked(self.profile.values.get('tor_auto_update', True))
        form.addRow(self.auto_update)
        self.apply = button('Apply', self._apply)
        form.addRow(self.apply)
        self.settings_state = label()
        form.addRow(self.settings_state)
        self.tor_state = label('Tor: disconnected')
        form.addRow(self.tor_state)
        row = QHBoxLayout()
        self.connect_tor_button = button('Connect Tor', self._connect_tor)
        self.connect_tor_button.setEnabled(self.internet.isChecked())
        row.addWidget(self.connect_tor_button)
        row.addWidget(button('Disconnect', lambda: self.call('tor_disconnect')))
        row.addWidget(button('New circuit', lambda: self.call('new_circuit')))
        form.addRow(row)
        form.addRow(button('Check Tor updates', lambda: self.call('check_updates', self._tor_proxy(), done=self._update_result)))
        self.tor_update_state = label()
        form.addRow(self.tor_update_state)
        form.addRow(button('Check HTTPS via Tor', lambda: self._check_network(True)))
        form.addRow(button('Check HTTPS directly', lambda: self._check_network(False)))
        self._network_request = 0
        self.network_state = label()
        form.addRow(self.network_state)
        layout.addWidget(transport)
        privacy = QGroupBox('Local data')
        group = QVBoxLayout(privacy)
        group.addWidget(label('Briar requires an encrypted account database. Memory-only operation is not available in this implementation. Wipe stops the client, removes its owned profile and closes the application.'))
        group.addWidget(button('Set or change password', self._password))
        group.addWidget(button('Read privacy and storage details', self._readme))
        layout.addWidget(privacy)
        desktop = QGroupBox('Desktop')
        form = QVBoxLayout(desktop)
        notifications = QGroupBox('Notifications')
        notice_layout = QVBoxLayout(notifications)
        self.preference_boxes = {}
        saved = self.profile.values.get('preferences', {})
        for name, title in (('close_to_tray', 'Keep running when the window closes'),
                            ('start_at_login', 'Start at Windows sign-in'), ('stay_awake', 'Stay awake while relaying on AC power'),
                            ('notifications', 'Private message notifications'), *NOTICES):
            box = QCheckBox(title)
            box.setChecked(saved.get(name) is True)
            self.preference_boxes[name] = box
            (notice_layout if name == 'notifications' or name.startswith('notify_') else form).addWidget(box)
        form.addWidget(button('Save desktop preferences', self._apply))
        appearance = QGroupBox('Appearance')
        appearance_form = QFormLayout(appearance)
        self.theme = QComboBox()
        self.theme.setProperty('translateOptions', True)
        for title, value in THEME_CHOICES:
            self.theme.addItem(title, value)
        self.theme.setCurrentIndex(self.theme.findData(self._theme))
        self.theme.currentIndexChanged.connect(self._theme_changed)
        appearance_form.addRow('Interface language', self.language)
        appearance_form.addRow('Theme', self.theme)
        self.theme_status = label()
        appearance_form.addRow(self.theme_status)
        layout.insertWidget(0, appearance)
        layout.insertWidget(1, desktop)
        layout.insertWidget(2, notifications)
        self.updates_panel = UpdatesPanel(self.app_updates, self.localizer.text)
        layout.insertWidget(3, self.updates_panel)
        layout.insertWidget(4, self.public_controls.attribution)
        self.public_controls.attribution.show()
        self.public_controls.presentationChanged.connect(self._apply_presentation)
        self.public_controls.presentationChanged.connect(self._refresh_compose_limits)
        layout.addStretch()
        self._settings_saved = self._settings()
        self.lan.toggled.connect(self._dirty)
        self.bluetooth.toggled.connect(self._dirty)
        self.internet.toggled.connect(self._dirty)
        self.transport.currentIndexChanged.connect(self._dirty)
        self.bridges.textChanged.connect(self._dirty)
        self.auto_update.toggled.connect(self._dirty)
        for box in self.preference_boxes.values():
            box.toggled.connect(self._dirty)
        self._dirty()

    def call(self, command, *args, done=None):
        """Associate one UI completion with a queued protocol command."""
        if self._closing or (not self._ready and command != 'stop_bridge'):
            return None
        token = self.worker.submit(command, *args)
        if token is not None:
            self.callbacks[token] = done
        elif done:
            QTimer.singleShot(0, lambda: done(None, 'operation_busy'))
        return token

    def _completed(self, token, result, error):
        """Handle queued results on the Qt thread and display fixed failure text."""
        callback = self.callbacks.pop(token, None)
        if error:
            self.statusBar().showMessage('Operation failed. See the journal.', 8000)
        if callback:
            callback(result, error)

    def _event(self, event):
        """Render typed worker snapshots without reading mutable worker-owned objects."""
        kind = event['kind']
        if kind == 'journal':
            self.journal_view.refresh()
            key = {
                'radio_connection_lost': 'notify_radio_lost',
                'radio_reconnected': 'notify_radio_restored',
                'radio_rejected': 'notify_send_errors',
                'radio_message_too_large': 'notify_send_errors',
                'public_message_too_large': 'notify_send_errors',
                'public_radio_uncertain': 'notify_send_errors',
                'public_queue_full': 'notify_bridge_errors',
                'public_route_changed': 'notify_bridge_errors',
                'admin_radio_send_failed': 'notify_send_errors',
                'native_events_reconnecting': 'notify_client_errors',
                'native_client_reconnect_failed': 'notify_client_errors',
                'bridge_start_failed': 'notify_bridge_errors',
                'engine_cycle_failed': 'notify_bridge_errors',
                'forwarding_queue_full': 'notify_bridge_errors',
            }.get(event.get('code'))
            if key:
                self._update_notice(key)
        elif kind == 'radio_discovered':
            if not self._searching or event['device'].get('kind') != self._search_kind:
                return
            row = event['device']
            self.dashboard.add_devices([row])
            existing = self._discovered.setdefault(self._search_kind, [])
            existing[:] = [item for item in existing if item['address'] != row['address']]
            existing.append(row)
            rows = [dict(item, selected=item['address'] == self._radio_choice)
                    for group in self._discovered.values() for item in group]
            self._rows(self.radio_list, rows, 'address', lambda item: item['label'], True)
        elif kind == 'ready':
            self._ready = True
            self._dirty()
            self._refresh_compose_limits()
            if self._language_pending:
                self.call('language', self._language_pending)
            self._flush_presentation()
            self.identity.setText(event['nickname'] + '\n' + event['authorId'])
            self.call('request', 'GET', 'contacts/add/link', done=lambda value, error: self.link.setText(value['link']) if not error else None)
        elif kind == 'health':
            if self.state:
                self.state['radio'] = event['radio']
                self.state['supervision'] = event['supervision']
                self.state['bridge']['resume_pending'] = event.get('resume_pending', False)
                self.state['bridge'].update(event.get('queue_state', {}))
                changed = self._ready != event['native_available']
                self._ready = event['native_available']
                if changed:
                    self._dirty()
                    self._refresh_compose_limits()
                self._flush_presentation()
                self._render()
        elif kind == 'state':
            self.state = event
            self._render()
        elif kind == 'startup_failed':
            self._ready = False
            self._dirty()
            self._refresh_compose_limits()
            self.headline.setText(self.localizer.text('Client unavailable'))
            self._update_readiness()
        elif kind == 'update':
            self.tor_update_state.setText(self.localizer.diagnostics('Tor update: ' + event['status']))
        elif kind == 'closed':
            if not self._radio_chat.shutdown():
                QTimer.singleShot(50, lambda: self._event(event))
                return
            self.desktop.close()
            self._allow_close = True
            self.close()
            QApplication.quit()
        elif kind == 'close_failed':
            self._closing = False
            self.setEnabled(True)
            self._ready = False
            self._refresh_compose_limits()
            self.tabs.setEnabled(False)
            self.start_button.setEnabled(False)
            self.stop_button.setEnabled(False)
            self.headline.setText(self.localizer.text('Cleanup failed'))
            QMessageBox.warning(self, 'Cleanup failed', 'The application could not remove all owned files. Close other programs using the profile and retry Wipe.')
        elif kind == 'private_arrival':
            self.desktop.notify()

    @staticmethod
    def _rows(widget, rows, key, display, checked=False):
        """Reconcile list data only on changes, preserving selection and scroll position."""
        identity = key if callable(key) else lambda row: row.get(key)
        old = identity(widget.currentItem().data(Qt.ItemDataRole.UserRole)) if widget.currentItem() else None
        signature = [(identity(r), r.get('contactId'), display(r), r.get('connected'),
                      r.get('blocked'), r.get('selected')) for r in rows]
        if getattr(widget, '_signature', None) == signature:
            return False
        widget._signature = signature
        scroll = widget.verticalScrollBar().value()
        widget.blockSignals(True)
        widget.clear()
        for row in rows:
            item = QListWidgetItem(display(row))
            item.setData(Qt.ItemDataRole.UserRole, row)
            item.setToolTip('<pre>' + html.escape(json.dumps({k: v for k, v in row.items() if k in ('author', 'id', 'contactId', 'verified')}, ensure_ascii=False)) + '</pre>')
            if checked:
                item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                item.setCheckState(Qt.CheckState.Checked if row.get('selected', row.get('blocked')) else Qt.CheckState.Unchecked)
            widget.addItem(item)
            if identity(row) == old:
                widget.setCurrentItem(item)
        widget.verticalScrollBar().setValue(scroll)
        widget.blockSignals(False)
        filter_items(widget, getattr(widget, '_filter_query', ''))
        return True

    def _filter_nodes(self):
        """Filter popup rows by name or numeric/hex ID without changing the selected recipient."""
        query = self.node_search.text().strip().casefold()
        for index in range(self.nodes.count()):
            identity = self.nodes.itemData(index)
            searchable = f'{self.nodes.itemText(index)} {identity}'.casefold()
            self.nodes.view().setRowHidden(index, bool(query and query not in searchable))

    def route_readiness(self):
        """Normalize current visible selections for the single startup predicate."""
        from bridge_readiness import evaluate
        state = self.state
        radio = state.get('radio', {})
        contact = self._checked_bridge_contact()
        applied, peer, channel = self.dashboard.route_targets(radio)
        public = self.public_controls
        card = self.dashboard.nodes[self.dashboard.value['active']]
        return evaluate('Briar', client=self._ready and not self._closing,
            radio=bool(card.endpoint.currentData()), configured=applied,
            private=self.private_switch.requested(), public=public.enabled.requested(),
            source=contact is not None, confirmed=self._bridge_choice in self.confirmed,
            blocked=self._bridge_choice in self.profile.values.get('blocked', []),
            recipient=peer, local=radio.get('radio_id'),
            public_source=public.source.currentData(),
            available_sources=[row['id'] for row in state.get('sources', {}).get('forum', [])],
            channel=channel if channel == public.channel.currentData() else None,
            available_channels=[row['index'] for row in radio.get('channels', [])],
            busy=self._searching)

    def _checked_bridge_contact(self):
        """Require the selected contact to be checked in the actual bridge roster."""
        for index in range(self.bridge_contacts.count()):
            item = self.bridge_contacts.item(index)
            row = item.data(Qt.ItemDataRole.UserRole)
            if item.checkState() == Qt.CheckState.Checked and row['author']['id'] == self._bridge_choice:
                return row
        return None

    def readiness_requirements(self):
        """Explain why none of the selected routes can start."""
        return self.route_readiness().missing

    def _update_readiness(self, *_args):
        """Use identical requirements for the headline, Start state and startup guard."""
        from bridge_readiness import stopped_title
        bridge = self.state.get('bridge', {})
        active = bridge.get('active', False)
        restoring = bridge.get('resume_pending', False)
        transitioning = self._bridge_starting is not None or self._bridge_stopping is not None
        self.bridge_identity.setText(self.profile.values.get('nickname', ''))
        applied, peer, channel = self.dashboard.route_targets(self.state.get('radio', {}))
        self.private_switch.set_available(applied and peer is not None)
        self.public_controls.set_target_available(applied and channel is not None
                                                 and channel == self.public_controls.channel.currentData())
        self.private_fields.setEnabled(self.private_switch.isChecked())
        readiness = self.route_readiness()
        missing = readiness.missing
        contact = self._checked_bridge_contact()
        self.dashboard.show_routes(readiness.private, readiness.public,
            (contact.get('alias') or contact['author']['name']) if contact else '',
            self.public_controls.source.currentText(), self.state.get('radio', {}))
        self._readiness_reasons = missing
        self.start_button.setEnabled(not missing and not active and not restoring and not transitioning)
        self.stop_button.setEnabled((active or restoring or self._bridge_starting is not None)
                                    and not self._closing and not self._bridge_stopping)
        self.private_switch.setEnabled(self.private_switch.isEnabled() and not transitioning)
        self.public_controls.setEnabled(not transitioning)
        self.radio_list.setEnabled(not active and not transitioning)
        private_active = bridge.get('private_active', active)
        for control in (self.direction, self.mode, self.interval, self.node_search, self.nodes,
                        self.contact_search, self.bridge_contacts):
            control.setEnabled(self.private_switch.isChecked() and not private_active and not transitioning)
        details = '\n'.join('• ' + self.localizer.text(reason) for reason in missing)
        self.start_button.setToolTip(details)
        title = 'Restoring saved bridge' if restoring else 'Bridge running.' if active else stopped_title(missing)
        if self._bridge_starting:
            title = 'Starting bridge…'
        if self._bridge_stopping:
            title = 'Stopping bridge…'
        failure = self._last_start_error if not active and not restoring and not transitioning else ''
        if failure:
            title = 'Failed to start the bridge.'
            details = self.localizer.text(failure) + ('\n' + details if details else '')
        self.headline.setText(self.localizer.text(title) + ('\n' + details if details and not restoring
                                                          and not transitioning else ''))
        set_tone(self.headline, ERROR if missing and not active else OK)
        selected = next((row for row in self.state.get('contacts', [])
            if row['author']['id'] == self._bridge_choice), None)
        offline = bool(self.private_switch.isChecked() and selected and not selected.get('connected'))
        self.headline.setToolTip(self.localizer.text(CONTACT_UNAVAILABLE) if offline else '')
        self.contact_state.setText(self.localizer.text(CONTACT_UNAVAILABLE) if offline else '')
        self.contact_state.setVisible(offline)
        from bridge_diagnostics import context
        public = self.public_controls
        diagnostic = context(private=self.private_switch.isChecked(), public=public.enabled.isChecked(),
            channel=public.channel.currentData(), channel_name=public.channel.currentText(),
            source=public.source.currentData() if public.enabled.isChecked() else self._bridge_choice,
            recipient=self.nodes.currentData(), radio=self.state.get('radio',{}).get('radio_id'),missing=missing)
        signature = json.dumps(diagnostic,sort_keys=True)
        if signature != getattr(self,'_readiness_logged',None):
            self._readiness_logged = signature
            self.call('bridge_diagnostics',diagnostic)



    def _render(self):
        """Keep statuses concise and show route details only while forwarding is active."""
        state = self.state
        active = state['bridge']['active']
        route = state['bridge'].get('route')
        restored = self.dashboard.sync_active_profile(state['bridge'].get('active_profile'), state['radio'], active)
        if restored:
            bridge = state['bridge']
            with QSignalBlocker(self.private_switch), QSignalBlocker(self.nodes):
                self.private_switch.set_requested(bridge.get('private_active', False))
                self.public_controls.restore(bridge.get('public_settings', {}))
                if bridge.get('private_active') and route:
                    self._bridge_choice = route['author_id']
                    self.confirmed.add(self._bridge_choice)
        self.dashboard.update_state(state['radio'], state.get('supervision'),
            queued=state['bridge'].get('queued', 0), public_queued=state['bridge'].get('public_queued', 0),
            phone=self._ready and any(row.get('connected') for row in state.get('contacts', [])), running=active,
            queue_state=state['bridge'], restoring=state['bridge'].get('resume_pending', False))
        self.public_controls.set_running(state['bridge'].get('public_active', False))
        self.sync_once.setEnabled(bool(state['bridge'].get('private_active')) and self.mode.currentData() == 'once')
        self.public_controls.update_choices(state['radio'].get('channels', []), state.get('sources', {}).get('forum', []))
        self.headline.setText(self.localizer.text('Bridge running' if active else 'Bridge stopped'))
        contacts = state['contacts']
        display = lambda r: ('● ' if r['connected'] else '○ ') + (r.get('alias') or r['author']['name'])
        if self._rows(self.private.list, contacts, self.private.recipient_key, display):
            self.private._count()
            if self.private._send_target() != self._displayed_private:
                self.private.transcript.clear()
                self._displayed_private = None
        sources = self._bridge_sources()
        blocked = set(self.profile.values.get('blocked', []))
        bridge_display = lambda row: display(row) + (' · ' + self.localizer.text('Forwarding blocked') if row['author']['id'] in blocked else '')
        self._rows(self.bridge_contacts, [dict(row, selected=row['author']['id'] == self._bridge_choice) for row in sources], 'contactId', bridge_display, True)
        self._rows(self.blocks, [dict(r, blocked=r['author']['id'] in blocked) for r in contacts], 'contactId', display, True)
        nodes = state['radio']['nodes']
        chosen_contact = next((row for row in sources if row['author']['id'] == self._bridge_choice), None)
        signature = [(r['id'], r['name'], r['key']) for r in nodes]
        if restored or getattr(self.nodes, '_signature', None) != signature:
            with QSignalBlocker(self.nodes):
                old = self.nodes.currentData()
                self.nodes.clear()
                for node in nodes:
                    self.nodes.addItem(node['name'] + f' · !{node["id"]:08x}' + (' · PKI' if node['key'] else ''), node['id'])
                selected_id = route.get('peer_id') if restored and state['bridge'].get('private_active') and route else old
                self.nodes.setCurrentIndex(self.nodes.findData(selected_id))
            self.nodes._signature = signature
            self._filter_nodes()
        chosen_node = next((row for row in nodes if row['id'] == self.nodes.currentData()), None)
        self._update_readiness()
        tor = state['tor']
        self.tor_state.setText(f'Tor: {tor["status"]} · {tor["transport"]} · {tor["progress"]}%')
        self.pending.setText(f'Pending contacts: {len(state["pending"])}')
        self.readiness.setText('Radio: ' + ('connected' if state['radio']['connected'] else 'not selected') + '\nSource: ' + ('selected' if chosen_contact else 'not selected') + '\nBridge: ' + ('running' if active else 'stopped'))
        sections = ['Private conversations', f'Contacts: {len(contacts)}', f'Connected: {sum(bool(r["connected"]) for r in contacts)}', '', 'Forums and blogs', 'Native Briar synchronization', '', 'Tor', f'{tor["status"]} · {tor["transport"]} · {tor["progress"]}%', '', 'Bridge', 'Running' if active else 'Stopped']
        channels = state['client'].get('channels', {})
        rows = []
        for key, title in (('lan', 'Wi-Fi / LAN'), ('bluetooth', 'Bluetooth'), ('internet', 'Internet (Tor)')):
            channel = channels.get(key)
            count = channel.get('connectedContacts', 0) if channel else 0
            if channel is None:
                description = 'checking availability'
            elif not channel['allowed']:
                description = 'disabled in settings'
            elif not channel['available']:
                description = 'unavailable in this Windows backend'
            else:
                description = channel['state'].lower().replace('_', ' ')
                if key == 'bluetooth' and channel.get('hardware') not in (None, 'READY', 'NOT_APPLICABLE'):
                    description += ' · ' + channel['hardware'].lower().replace('_', ' ')
                if channel.get('lastFailure') and count == 0:
                    description += ' · ' + channel['lastFailure'].replace('_', ' ')
            rows.append(f'{title}: {description} · connected contacts: {count}')
            if key == 'bluetooth':
                self.bluetooth_state.setText(rows[-1])
        sections[0:0] = ['Briar connection channels', *rows, '']
        if active:
            sections += [f'Direction: {state["bridge"]["direction"]}', f'Mode: {state["bridge"]["mode"]}', f'Queued: {state["bridge"]["queued"]}']
            route = state['bridge'].get('route') or {}
            sections += [f'Source: {route.get("kind", "private")}', f'Interval: {state["bridge"].get("interval", 60)} s',
                         f'Meshtastic recipient: {route.get("peer_id", "")}',
                         f'Conversation ID: {route.get("conversation_id") or route.get("author_id", "")}']
            sections += [f'{key}: {value}' for key, value in state['radio']['statistics'].items() if value is not None]
        self.status_view.setPlainText(self.localizer.diagnostics('\n'.join(sections)))
        self.localizer.apply(self)

    def _search(self, kind):
        """Show discovery progress without replacing or auto-selecting a device."""
        if self._searching or not self._ready or self._bridge_starting or self._bridge_stopping:
            return
        self._search_kind = kind
        self._radio_choice = None
        self.dashboard.applied = None
        self._discovered.clear()
        self._rows(self.radio_list, [], 'address', lambda row: row['label'], True)
        if self.state:
            self.state['radio'] = dict(self.state['radio'], connected=False, nodes=[])
            self.state['bridge']['active'] = False
            self._render()
        self._searching = True
        for control in self.search_buttons:
            control.setEnabled(False)
        self.statusBar().showMessage('…')
        self.call('search', kind, done=lambda result, error: self._search_result(kind, result, error))

    def _search_result(self, kind, result, error):
        """Replace discovery rows after completion while leaving the route unchanged."""
        self.statusBar().clearMessage()
        self._searching = False
        for control in self.search_buttons:
            control.setEnabled(True)
        if not error:
            self._discovered = {kind: result}
            # Serial discovery returns a completed list without per-device events.
            self.dashboard.add_devices(result)
            rows = [dict(row, selected=row['address'] == self._radio_choice) for group in self._discovered.values() for row in group]
            self._rows(self.radio_list, rows, 'address', lambda r: r['label'], True)

    def _select_radio(self, item):
        """Select only a deliberately clicked radio candidate."""
        selected = item.data(Qt.ItemDataRole.UserRole)
        if item.checkState() != Qt.CheckState.Checked:
            if self._radio_choice == selected['address']:
                self._radio_choice = None
                self.dashboard.applied = None
                if self.state:
                    self.state['radio']['connected'] = False
                self._update_readiness()
                self.call('clear_radio')
            return
        self._radio_choice = selected['address']
        self.dashboard.applied = None
        self.radio_list.blockSignals(True)
        for index in range(self.radio_list.count()):
            other = self.radio_list.item(index)
            if other is not item:
                other.setCheckState(Qt.CheckState.Unchecked)
        self.radio_list.blockSignals(False)
        if self.state:
            self.state['radio']['connected'] = False
        self._update_readiness()
        self.call('select_radio', selected)

    def _confirm_contact(self, item):
        """Confirm each full contact identity once per application session."""
        row = item.data(Qt.ItemDataRole.UserRole)
        author = row['author']['id']
        confirmation = author
        if item.checkState() != Qt.CheckState.Checked:
            if self._bridge_choice == author:
                self._bridge_choice = None
                self._update_readiness()
                self.call('stop_bridge')
            return
        if confirmation not in self.confirmed:
            dialog = QMessageBox(self)
            dialog.setWindowTitle('Confirm contact')
            dialog.setIcon(QMessageBox.Icon.Question)
            dialog.setTextFormat(Qt.TextFormat.PlainText)
            dialog.setText(row['author']['name'] + '\n' + author)
            dialog.setStandardButtons(QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
            dialog.setDefaultButton(QMessageBox.StandardButton.No)
            answer = dialog.exec()
            dialog.deleteLater()
            if answer != QMessageBox.StandardButton.Yes:
                self.bridge_contacts.blockSignals(True)
                for index in range(self.bridge_contacts.count()):
                    current = self.bridge_contacts.item(index)
                    if current.data(Qt.ItemDataRole.UserRole)['author']['id'] == author:
                        current.setCheckState(Qt.CheckState.Unchecked)
                self.bridge_contacts.blockSignals(False)
                return
            self.confirmed.add(confirmation)
        self._bridge_choice = author
        self.bridge_contacts.blockSignals(True)
        for index in range(self.bridge_contacts.count()):
            other = self.bridge_contacts.item(index)
            checked = other.data(Qt.ItemDataRole.UserRole)['author']['id'] == author
            other.setCheckState(Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked)
        self.bridge_contacts.blockSignals(False)
        self._update_readiness()

    def _start_private_bridge(self):
        """Start only the private route after confirming its current endpoint and policy."""
        self._update_readiness()
        if self.readiness_requirements():
            return
        args = self._private_arguments()
        if self._confirm_private_start(args):
            self._submit_bridge_start('start_bridge', *args)

    def _confirm_private_start(self, args):
        """Require consent for each path that activates private forwarding."""
        if args is None or getattr(self, '_confirming_private_start', False):
            return False
        _, peer_id, direction, _, _, peer_key = args
        previous = self.profile.values.get('route') or {}
        no = QMessageBox.StandardButton.No
        yes = QMessageBox.StandardButton.Yes
        self._confirming_private_start = True
        try:
            if direction == 'both':
                warning = 'Forward new messages in both directions between this source and the selected Meshtastic recipient?'
                if QMessageBox.question(self, 'Bidirectional bridge', warning, yes | no, no) != yes:
                    return False
            if previous.get('peer_id') == peer_id and previous.get('peer_key') != peer_key:
                warning = 'The selected Meshtastic public key changed. Verify this key with the recipient before continuing:\n' + peer_key
                if QMessageBox.question(self, 'Radio key changed', warning, yes | no, no) != yes:
                    return False
            readiness = self.route_readiness()
            return readiness.private and not readiness.missing and args == self._private_arguments()
        finally:
            self._confirming_private_start = False

    def _selected(self, panel):
        """Read the immutable identity data attached to a selected GUI row."""
        item = panel.list.currentItem()
        return item.data(Qt.ItemDataRole.UserRole) if item else None

    def _load_private(self):
        """Read only the selected administrator conversation without entering forwarding queues."""
        contact = self._selected(self.private)
        selected = contact['author']['id'] if contact else None
        if selected != self._displayed_private:
            self.private.transcript.clear()
            self._displayed_private = selected
        if contact and self._ready and not self._closing and not self._chat_poll:
            self._chat_poll = True
            identity = contact['author']['id']

            def loaded(rows, error):
                """Discard stale history when a different author was selected during the request."""
                self._chat_poll = False
                current = self._selected(self.private)
                if not error and current and current['author']['id'] == identity:
                    lines = []
                    for row in rows[-1000:]:
                        text = radio_text(row.get('text') or '')
                        if text:
                            author = 'You' if row.get('local') else contact['author']['name']
                            lines.append(f'{author}: {text}')
                    update_transcript(self.private.transcript, '\n\n'.join(lines), identity)

            self.call('read_private', contact, done=loaded)

    def _update_notice(self, key):
        """Forward a fixed diagnostic category to the desktop controller."""
        notify = getattr(getattr(self, 'desktop', None), 'notify_diagnostic', None)
        if notify is not None:
            notify(key)

    def _refresh_compose_limits(self):
        """Recount the actual outgoing text when attribution changes."""
        self.meshtastic_chat._controls()
        for panel in (self.private, self.forums, self.blogs):
            panel._count()

    def _own_text(self, text):
        """Compose desktop chat text with the active attribution."""
        controls = self.public_controls
        return own_message(text, self.profile.values['nickname'], controls.show_nickname.isChecked(),
                           show_tag=controls.show_tag.isChecked())

    def _chat_available(self):
        """Allow native chat submissions only while the client can accept work."""
        return self._ready and not self._closing

    def _send_private(self):
        """Send administrator text through the core's author-bound idempotent endpoint."""
        contact = self._selected(self.private)
        self.private.submit_text(lambda text, done: self.call('send_private', contact, text, done=done))

    def _load_forum(self):
        """Read native forum posts without creating a radio route."""
        forum = self._selected(self.forums)
        selected = forum['id'] if forum else None
        if selected != self._displayed_forum:
            self.forums.transcript.clear()
            self._displayed_forum = selected
        if forum and self._ready and not self._closing and not self._forum_poll:
            self._forum_poll = True

            def loaded(rows, error):
                """Reject a late response for a forum that is no longer selected."""
                self._forum_poll = False
                current = self._selected(self.forums)
                if not error and current and current['id'] == selected:
                    update_transcript(self.forums.transcript,
                                      '\n\n'.join(r['author'] + ': ' + radio_text(r['text']) for r in rows), selected)

            self.call('request', 'GET', 'bridge/forum/posts?group=' + quote(selected, safe=''), done=loaded)

    def _send_forum(self):
        """Create a signed native post in the selected subscribed forum."""
        forum = self._selected(self.forums)
        self.forums.submit_text(lambda text, done: self.call('request', 'POST', 'bridge/forum/posts',
            dict(groupId=forum['id'], text=text), done=done))

    def _send_blog(self):
        """Publish an administrator blog post through the native Briar API."""
        self.blogs.submit_text(lambda text, done: self.call('request', 'POST', 'blogs/posts',
            dict(text=text), done=done))

    def _new_forum(self):
        """Create an independent signed native forum, with no automatic radio forwarding."""
        name, okay = QInputDialog.getText(self, 'New forum', 'Name')
        if okay and name.strip():
            self.call('request', 'POST', 'forums', dict(name=name.strip()), done=lambda result, error: self._refresh_chat())

    def _invite_forum(self):
        """Invite one actual contact to the selected forum using native Briar authorization."""
        forum = self._selected(self.forums)
        contacts = self.state.get('contacts', [])
        if not forum or not contacts:
            return
        dialog = ChoiceDialog(self, 'Invite contact',
            [(row['author']['name'] + ' · ' + row['author']['id'][:12], row) for row in contacts])
        self.localizer.apply(dialog)
        try:
            if dialog.exec() == QDialog.DialogCode.Accepted and dialog.selected() is not None:
                self.call('request', 'POST', 'bridge/forum/invite',
                          dict(groupId=forum['id'], contactId=dialog.selected()['contactId']))
        finally:
            dialog.deleteLater()

    def _forum_invitations(self):
        """Read invitations before asking for one explicit native accept or decline action."""
        self.call('request', 'GET', 'bridge/forum/invitations', done=self._choose_invitation)

    def _choose_invitation(self, rows, error):
        """Bind the response to an actual inviting contact rather than a forum name alone."""
        if error:
            return
        choices = [(row, contact) for row in rows if not row['subscribed'] for contact in row['contacts']]
        if not choices:
            self.statusBar().showMessage('No invitations', 5000)
            return
        dialog = ChoiceDialog(self, 'Invitations',
            [(row['name'] + ' · ' + contact['name'] + f' · {index + 1}', dict(group=row, contact=contact))
             for index, (row, contact) in enumerate(choices)])
        self.localizer.apply(dialog)
        try:
            if dialog.exec() == QDialog.DialogCode.Accepted and dialog.selected() is not None:
                selected = dialog.selected()
                row, contact = selected['group'], selected['contact']
                answer = QMessageBox.question(self, 'Forum invitation', 'Accept this invitation?',
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No | QMessageBox.StandardButton.Cancel)
                if answer != QMessageBox.StandardButton.Cancel:
                    self.call('request', 'POST', 'bridge/forum/respond', dict(groupId=row['id'], contactId=contact['contactId'], accept=answer == QMessageBox.StandardButton.Yes))
        finally:
            dialog.deleteLater()

    def _leave_forum(self):
        """Leave a native forum only after explicit confirmation."""
        forum = self._selected(self.forums)
        if forum and QMessageBox.question(self, 'Leave forum', 'Leave the selected forum?') == QMessageBox.StandardButton.Yes:
            self.call('request', 'POST', 'bridge/forum/leave', dict(groupId=forum['id']), done=lambda result, error: self._refresh_chat())

    def _clear_private(self):
        """Request native conversation deletion while retaining unrelated contacts and chats."""
        contact = self._selected(self.private)
        if contact and QMessageBox.question(self, 'Clear conversation', 'Delete the selected conversation history?') == QMessageBox.StandardButton.Yes:
            self.call('request', 'DELETE', f'messages/{contact["contactId"]}/all', done=lambda result, error: self._load_private())

    def _show_qr(self):
        """Label remote link QR explicitly so it cannot be mistaken for nearby BQP setup."""
        if self.link.text():
            dialog = QMessageBox(self)
            dialog.setWindowTitle('Briar contact link')
            dialog.setText('Remote contact link. Use Add contact at a distance and exchange both links. For the phone nearby scanner use Add nearby (QR).')
            dialog.setIconPixmap(contact_qr(self.link.text()))
            dialog.exec()
            dialog.deleteLater()

    def _nearby(self):
        """Open one native BQP setup independently of the active forwarding route."""
        if self._ready and not self._closing:
            from gui.nearby import NearbyDialog
            dialog = NearbyDialog(self)
            dialog.exec()
            dialog.deleteLater()

    def _open_public_queue(self):
        """Read the public queue in its own dialog without affecting the private queue."""
        if self._ready and not self._closing:
            dialog = PublicQueueDialog(self, self.localizer.text, self._request_public_queue)
            dialog.open()
            dialog.load()

    def _request_public_queue(self, command, *args, done):
        """Report an unavailable native client to an already-open queue dialog."""
        if not self._ready or self._closing:
            done(None, 'client_unavailable')
        else:
            self.call(command, *args, done=done)

    def _review_queue(self, rows, error):
        """Review retained messages for the configured route without exposing other conversations."""
        if error:
            return
        dialog = QDialog(self)
        dialog.setWindowTitle('Forwarding queue')
        dialog.resize(720, 440)
        layout = QVBoxLayout(dialog)
        roster = QListWidget()
        preview = QPlainTextEdit()
        preview.setReadOnly(True)
        layout.addWidget(roster, 1)
        layout.addWidget(preview, 1)
        actions = QHBoxLayout()
        retry = QPushButton('Retry selected')
        discard = QPushButton('Discard selected')
        actions.addWidget(retry)
        actions.addWidget(discard)
        layout.addLayout(actions)

        def render(items):
            """Refresh immutable queue rows after the worker confirms a mutation."""
            roster.clear()
            preview.clear()
            for row in items:
                item = QListWidgetItem(f'{row["direction"]} · {row["state"]} · {len(row["text"].encode())} bytes')
                item.setData(Qt.ItemDataRole.UserRole, row)
                roster.addItem(item)
            retry.setEnabled(False)
            discard.setEnabled(False)

        def select(current, previous):
            """Display selected text literally and enable only valid, explicit review actions."""
            row = current.data(Qt.ItemDataRole.UserRole) if current else None
            preview.setPlainText(row['text'] if row else '')
            discard.setEnabled(row is not None)
            retry.setEnabled(bool(row and row['direction'] == 'radio' and row['state'] in ('uncertain', 'failed')
                                  and len(row['text'].encode()) <= 220))

        def act(action):
            """Confirm duplicate/loss consequences before changing an encrypted queue entry."""
            item = roster.currentItem()
            if item is None:
                return
            row = item.data(Qt.ItemDataRole.UserRole)
            text = 'Retrying an uncertain radio handoff can create a duplicate. Continue?' if action == 'retry' else 'Discard this retained item without retrying it?'
            if QMessageBox.question(dialog, 'Forwarding queue', text) != QMessageBox.StandardButton.Yes:
                return
            self.call('queue_action', row['operation'], action,
                      done=lambda items, failure: render(items) if not failure and isValid(dialog) and dialog.isVisible() else None)

        roster.currentItemChanged.connect(select)
        retry.clicked.connect(lambda: act('retry'))
        discard.clicked.connect(lambda: act('discard'))
        render(rows)
        dialog.exec()
        dialog.deleteLater()

    def _tab_changed(self, index):
        """Refresh the visible administrator view when its card becomes active."""
        if hasattr(self, 'private'):
            if self.tabs.currentWidget() is self.contact_book:
                self._refresh_contact_targets()
            self._refresh_chat()

    def _refresh_chat(self):
        """Poll only the visible administrator view, leaving bridge collection independent."""
        if not self._ready:
            return
        current = self.tabs.currentWidget()
        if current is self.contact_book:
            self._load_contacts()
        elif current is self.private:
            self._load_private()
        elif current is self.forums:
            if not self._forum_list_poll:
                self._forum_list_poll = True

                def listed(rows, error):
                    """Release the single roster request before reconciling visible forum choices."""
                    self._forum_list_poll = False
                    if not error and self._rows(self.forums.list, rows, 'id', lambda r: r['name']):
                        self.forums._count()
                        self._load_forum()

                self.call('request', 'GET', 'forums', done=listed)
            self._load_forum()
        elif current is self.blogs and not self._blog_poll:
            self._blog_poll = True

            def loaded_blogs(rows, error):
                """Keep one bounded blog request outstanding for the administrator view."""
                self._blog_poll = False
                if not error:
                    self._blog_posts = rows[-500:]
                    self._render_blog_feed()

            self.call('request', 'GET', 'blogs/posts', done=loaded_blogs)

    def _contact_radio_result(self, _record):
        """Reconcile nodes when the administrator radio snapshot changes."""
        if self.tabs.currentWidget() is self.contact_book:
            self._refresh_contact_targets()

    def _refresh_contact_targets(self):
        """List cached radio and forum identities alongside independently saved contacts."""
        if self.contact_book.pending:
            return
        blocked = set(self.profile.values.get('blocked', []))
        saved = [dict(row, blocked=row['key'] in blocked) for row in self._saved_contact_rows]
        current = {row['key'] for row in saved}
        author_names = dict(self.state.get('public_authors', {}))
        for key in blocked:
            if isinstance(key, str) and not key.startswith('!'):
                author_names.setdefault(key, key)
        authors = [dict(key=key, name=name, saved=False, blocked=key in blocked)
                   for key, name in author_names.items() if key not in current]
        nodes = list(self.meshtastic_chat.state.get('nodes', ()))
        for card in self.dashboard.nodes.values():
            nodes.extend(card.state.get('nodes', ()))
        nodes.extend(self.state.get('radio', {}).get('nodes', ()))
        self.contact_book.set_rows(saved + authors + radio_contact_rows(nodes, blocked))

    def _load_contacts(self):
        """Read native contact metadata only while needed and retain selection across refreshes."""
        self._refresh_contact_targets()
        if not self._ready or self._closing or self._contacts_poll or self.contact_book.pending:
            return
        self._contacts_poll = True
        epoch = self._contacts_epoch

        def loaded(rows, error):
            """Release one in-flight read without updating a closing window."""
            self._contacts_poll = False
            if self._closing:
                return
            if error:
                self.contact_book.note.setText(self.localizer.text('Unable to load contacts'))
            elif not self.contact_book.pending and epoch == self._contacts_epoch:
                self._saved_contact_rows = rows
                self._refresh_contact_targets()

        self.call('request', 'GET', 'bridge/contacts', done=loaded)

    def _block_contact(self, contact):
        """Use the existing forwarding-only author block without altering native chat availability."""
        if not self._ready or self._closing:
            self.contact_book.note.setText(self.localizer.text('Unable to save contact settings'))
            return
        self._contacts_epoch += 1
        self.contact_book.set_pending(True)

        def completed(result, error):
            """Show only the committed block policy and preserve an unfinished contact note."""
            if self._closing:
                return
            self.contact_book.set_pending(False)
            if error:
                self.contact_book.note.setText(self.localizer.text('Unable to save contact settings'))
            self._load_contacts()

        self.call('block', contact['key'], not contact.get('blocked', False), done=completed)

    def _save_contact_note(self, contact, note):
        """Save personal notes only to this account's encrypted native database."""
        if not self._ready or self._closing:
            self.contact_book.note.setText(self.localizer.text('Unable to save notes'))
            return
        if len(note.encode('utf-8')) > 4096 or self.contact_book.pending:
            return
        self._contacts_epoch += 1
        self.contact_book.set_pending(True)

        def saved(result, error):
            """Keep failed note drafts editable and acknowledge only the saved author."""
            if self._closing:
                return
            self.contact_book.set_pending(False)
            if error:
                self.contact_book.note.setText(self.localizer.text('Unable to save notes'))
            else:
                self.contact_book.note_saved(contact['key'], note)
                self.contact_book.note.setText(self.localizer.text('Notes saved'))
                self._load_contacts()

        self.call('request', 'POST', 'bridge/contacts/note',
            dict(contactId=contact['contactId'], key=contact['key'], note=note), done=saved)

    def _delete_contact(self, contact):
        """Confirm the displayed identity, then delegate contact/history removal to native Core."""
        if self.contact_book.pending or self._closing:
            return
        text = self.localizer.text('Delete this contact and its Briar conversation?')
        box = QMessageBox(self)
        box.setWindowTitle(self.localizer.text('Delete contact'))
        box.setTextFormat(Qt.TextFormat.PlainText)
        box.setText(text + '\n\n' + contact['name'] + '\n' + contact['key'])
        box.setStandardButtons(QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
        box.setDefaultButton(QMessageBox.StandardButton.No)
        answer = box.exec()
        box.deleteLater()
        if answer != QMessageBox.StandardButton.Yes:
            return
        self._remove_confirmed_contact(contact)

    def _forget_removed_contacts(self, keys):
        """Remove stale cached identities from the roster and its remembered selection."""
        keys = set(keys)
        self.confirmed.difference_update(keys)
        self._saved_contact_rows = [row for row in self._saved_contact_rows if row['key'] not in keys]
        if self._bridge_choice in keys:
            self._bridge_choice = None
        self._load_contacts()

    def _delete_older_contacts(self, contacts, cutoff):
        """Apply one confirmed bulk operation without opening a modal for each contact."""
        if self.contact_book.pending or self._closing or not self._ready:
            return
        self._contacts_epoch += 1
        self.contact_book.set_pending(True)

        def completed(result, error):
            """Refresh committed removals and report any partial failure."""
            if self._closing:
                return
            self.contact_book.set_pending(False)
            if error:
                self.contact_book.note.setText(self.localizer.text('Unable to delete contact'))
                return
            self._forget_removed_contacts(result['deleted'])
            self.contact_book.note.setText(self.localizer.text('Contacts deleted · {deleted}. Skipped or failed · {failed}.')
                .format(deleted=len(result['deleted']), failed=result['failed']))

        self.call('delete_older_contacts', contacts, cutoff, done=completed)

    def _remove_confirmed_contact(self, contact, complete=None):
        """Run one already-confirmed author-bound deletion and share its GUI cleanup."""
        self._contacts_epoch += 1
        self.contact_book.set_pending(True)

        def deleted(result, error):
            """Complete only this deletion, clear author-bound GUI intent and refresh actual Core state."""
            if self._closing:
                return
            self.contact_book.set_pending(False)
            if error or not isinstance(result, dict) or result.get('deleted') is not True:
                error = error or 'contact_delete_unconfirmed'
                self.contact_book.note.setText(self.localizer.text('Unable to delete contact'))
                if complete:
                    complete(False, error)
                return
            self._forget_removed_contacts([contact['key']])
            self.contact_book.note.setText(self.localizer.text('Contact deleted'))
            if complete:
                complete(True, '')

        if self.call('delete_contact', dict(contact), done=deleted) is None:
            deleted(None, 'client_unavailable')

    def replace_existing_contact(self, author, complete, parent=None):
        """Resolve the native-proven author, confirm exact identity, then remove only that contact."""
        author = contact_author(author)
        if not author or self._closing or self.contact_book.pending:
            complete(False, 'contact_unavailable')
            return

        def listed(rows, error):
            """Never substitute a display-name match or a reused numeric contact identifier."""
            if parent is not None and (not isValid(parent) or not parent.isVisible()):
                complete(False, 'cancelled')
                return
            contact = next((row for row in (rows or []) if row.get('key') == author), None) if not error else None
            if contact is None:
                complete(False, 'contact_unavailable')
                return
            box = QMessageBox(parent or self)
            box.setWindowTitle(self.localizer.text('Existing Briar contact'))
            box.setTextFormat(Qt.TextFormat.PlainText)
            box.setText(self.localizer.text(DUPLICATE_WARNING) + '\n\n'
                + self.localizer.text('Removing this contact also deletes its local Briar conversation.')
                + '\n\n' + contact['name'] + '\n' + author)
            remove = box.addButton(self.localizer.text('Remove and Add Again'), QMessageBox.ButtonRole.DestructiveRole)
            cancel = box.addButton(QMessageBox.StandardButton.Cancel)
            box.setDefaultButton(cancel)
            box.exec()
            confirmed = box.clickedButton() is remove
            box.deleteLater()
            if not confirmed:
                self.call('contact_recovery_notice','contact_recovery_cancelled')
                complete(False, 'cancelled')
                return
            self.call('contact_recovery_notice','contact_recovery_confirmed')
            self._remove_confirmed_contact(contact, complete)

        if self.call('request', 'GET', 'bridge/contacts', done=listed) is None:
            complete(False, 'client_unavailable')

    def _render_blog_feed(self, _text=None):
        """Search visible blog posts by author, identity or text without changing publication."""
        query = self.blogs.filter.text().strip().casefold()
        rows = [row for row in self._blog_posts if query in
                (json.dumps(row.get('author', {}), ensure_ascii=False) + ' ' + row.get('text', '')).casefold()]
        update_transcript(self.blogs.transcript, '\n\n'.join(row['author']['name'] + ': ' + row['text'] for row in rows), query)

    def _add_contact(self):
        """Keep one remote-contact draft visible until native creation succeeds."""
        current = getattr(self, '_remote_contact_dialog', None)
        if current is not None and isValid(current) and current.isVisible():
            current.raise_()
            current.activateWindow()
            return
        dialog = RemoteContactDialog(self, self.link.text(), self.localizer.text)
        self._remote_contact_dialog = dialog

        def completed(result, error):
            """Ignore late results for a closed dialog instead of touching deleted Qt objects."""
            if isValid(dialog):
                dialog.complete(result, error)

        def submit(link, alias):
            """Dispatch the validated draft once and report an unavailable worker in place."""
            token = self.call('add_remote_contact', link, alias, done=completed)
            if token is None:
                completed(None, 'operation_busy')

        dialog.submitted.connect(submit)
        dialog.replaceRequested.connect(lambda author: self.replace_existing_contact(author,
            lambda removed, error: dialog.recovery_complete(removed, error) if isValid(dialog) else None, dialog))
        dialog.open()

    def _block(self, item):
        """Block forwarding by the full authenticated author ID, keeping chats available."""
        self.call('block', item.data(Qt.ItemDataRole.UserRole)['author']['id'], item.checkState() == Qt.CheckState.Checked)

    def _theme_changed(self):
        """Save one appearance choice without changing networking or rebuilding views."""
        if self._theme_saving:
            return
        selected = normalize_theme(self.theme.currentData())
        previous = self._theme
        if selected == previous:
            return
        self._theme_saving = True
        self.theme.setEnabled(False)
        apply_theme(self, selected)

        def saved(result, error):
            """Revert an unsaved theme while leaving all protocol state intact."""
            self._theme_saving = False
            self.theme.setEnabled(True)
            self._theme = previous if error else selected
            if error:
                self.theme.blockSignals(True)
                self.theme.setCurrentIndex(self.theme.findData(previous))
                self.theme.blockSignals(False)
                apply_theme(self, previous)
            self.theme_status.setText('Unable to save theme' if error else '')
            self.localizer.apply(self.theme_status)
            self._update_readiness()

        if self.call('theme', selected, done=saved) is None:
            saved(None, 'unavailable')

    def _settings(self):
        """Snapshot settings requiring explicit Apply; transport connection remains separate."""
        return dict(lan=self.lan.isChecked(), bluetooth=self.bluetooth.isChecked(), internet=self.internet.isChecked(), tor_transport=self.transport.currentData(), tor_bridges=[line.strip() for line in self.bridges.toPlainText().splitlines() if line.strip()], tor_auto_update=self.auto_update.isChecked(),
                    preferences={name: box.isChecked() for name, box in self.preference_boxes.items()})

    def _dirty(self):
        """Enable Apply exactly when visible settings differ from their committed values."""
        dirty = self._settings() != self._settings_saved
        applying = getattr(self, '_applying_settings', False)
        self.apply.setEnabled(dirty and not applying)
        if applying:
            self.settings_state.setText(self.localizer.text('Applying…'))
            self.connect_tor_button.setEnabled(False)
            return
        self.settings_state.setText('Unapplied changes' if dirty else '')
        self.connect_tor_button.setEnabled(self._ready and not self._closing and not dirty and self.internet.isChecked())
        self.connect_tor_button.setToolTip('' if self._ready else self.localizer.text('Briar client is not ready'))

    def _apply(self):
        """Commit settings through the protocol worker before clearing the pending marker."""
        values = self._settings()
        if getattr(self, '_applying_settings', False):
            return
        self._applying_settings = True
        self._dirty()

        def applied(result, error):
            """Keep Apply pending if validation or native policy application failed."""
            if not self._applying_settings:
                return
            self._applying_settings = False
            if not error:
                self._settings_saved = values
                self.desktop.apply(values['preferences'])
            self._dirty()
            if error:
                self.settings_state.setText(self.localizer.text('Unable to apply application settings.'))
            elif self._settings() == values:
                self.settings_state.setText(self.localizer.text('Applied'))

        if self.call('apply', values, done=applied) is None:
            applied(None, 'unavailable')

    def _apply_presentation(self):
        """Save attribution without applying transport permissions or touching a route."""
        public = self.public_controls
        self._presentation_pending = (public.show_tag.isChecked(), public.show_nickname.isChecked())
        self._flush_presentation()

    def _flush_presentation(self):
        """Replay the newest unsaved choice after startup or a transient worker outage."""
        pending = self._presentation_pending
        if not self._ready or self._closing or pending is None or pending is self._presentation_saving:
            return

        def saved(result, error):
            """Ignore stale results and roll back a rejected save to the protected profile."""
            if self._presentation_saving is pending:
                self._presentation_saving = None
            if self._closing or self._presentation_pending is not pending or error == 'operation_busy':
                return
            self._presentation_pending = None
            if error:
                from public_bridge import PublicSettings
                value = PublicSettings.read(self.profile.values.get('bridge_modes', {}).get('public'))
                public = self.public_controls
                with QSignalBlocker(public.show_tag), QSignalBlocker(public.show_nickname):
                    public.show_tag.setChecked(value.show_tag)
                    public.show_nickname.setChecked(value.show_nickname)
                public._render_preview()
                self._refresh_compose_limits()

        self._presentation_saving = pending
        self.call('apply_presentation', *pending, done=saved)

    def _connect_tor(self):
        """Use committed transport settings and never silently apply pending edits."""
        if self.apply.isEnabled():
            self.settings_state.setText('Apply changes before connecting')
            return
        if not self._settings_saved['internet']:
            self.settings_state.setText('Internet disabled in settings')
            return
        if not self._ready or self._closing:
            self.settings_state.setText(self.localizer.text('Briar client is not ready'))
            return

        def started(_result, error):
            """Show a rejected start request without waiting for a nonexistent bootstrap event."""
            if error and not self._closing:
                self.settings_state.setText(self.localizer.text('Tor operation failed. Check connection settings.'))

        self.call('tor_connect', self._settings_saved['tor_transport'], self._settings_saved['tor_bridges'],
                  done=started)

    def _application_update_route(self):
        """Check application releases only through the connected owned Tor listener."""
        state = getattr(self, 'state', {})
        port = state.get('update_socks_port', 0)
        if (self.profile.values.get('internet') is True
                and state.get('tor', {}).get('status') == 'connected' and 1024 <= port <= 65535):
            return '127.0.0.1', port
        return False

    def _tor_proxy(self):
        """Require an established owned Tor route for component downloads."""
        if self.state.get('tor', {}).get('status') != 'connected':
            return '127.0.0.1:1'
        # Port discovery stays on the worker; this argument is resolved there.
        return 'owned-tor'

    def _update_result(self, result, error):
        """Report staged component changes without claiming that a running binary changed."""
        text = 'Update failed' if error else 'Tor update: ' + result['status'] + ' · applies on next launch'
        self.tor_update_state.setText(self.localizer.diagnostics(text))

    def _check_network(self, use_tor):
        """Keep the most recent explicit connectivity check in the settings panel."""
        self._network_request += 1
        request = self._network_request
        route = 'HTTPS via Tor' if use_tor else 'HTTPS directly'
        self.network_state.setText(self.localizer.diagnostics(route + ': Checking connection…'))
        if self._closing or not self._ready:
            self._network_result(route, None, 'not_ready')
            return

        def complete(result, error):
            """Ignore a superseded probe if a slower route completes later."""
            if request == self._network_request:
                self._network_result(route, result, error)

        self.call('reachability', use_tor, done=complete)

    def _network_result(self, route, result, error):
        """Show actual TLS/HTTP response timing, separate from Tor bootstrap state."""
        if error or not result:
            reason = {
                'tor_not_connected': 'Tor is not connected.',
                'operation_busy': 'The application is busy. Try again.',
                'not_ready': 'The application is not ready.',
            }.get(error, 'The network check could not be completed.')
            text = route + ': ' + reason
        else:
            lines = [route]
            for name, row in result.items():
                status = f'HTTP {row["status"]} · {row["milliseconds"]:.0f} ms' if row['ok'] else 'Unavailable'
                lines.append(name + ': ' + status)
            text = '\n'.join(lines)
        self.network_state.setText(self.localizer.diagnostics(text))

    def _password(self):
        """Protect the local application secret without changing the native Briar identity."""
        dialog = QDialog(self)
        dialog.setWindowTitle('Set or change password')
        form = QFormLayout(dialog)
        current = None
        if __import__('secure_config').password_protected(self.profile.path):
            current = QLineEdit()
            current.setEchoMode(QLineEdit.EchoMode.Password)
            form.addRow('Current password', current)
        password = QLineEdit()
        password.setEchoMode(QLineEdit.EchoMode.Password)
        form.addRow('New password', password)
        form.addRow(label('Use at least 12 characters.'))
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        save = buttons.button(QDialogButtonBox.StandardButton.Save)
        save.setText(self.localizer.text('Save'))
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText(self.localizer.text('Cancel'))
        save.setEnabled(False)
        save.setDefault(True)
        password.textChanged.connect(lambda value: save.setEnabled(len(value) >= 12))
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        form.addRow(buttons)
        (current if current is not None else password).setFocus()
        if dialog.exec() == QDialog.DialogCode.Accepted and len(password.text()) >= 12:
            self.call('password', password.text(), current.text() if current is not None else None)
        if current is not None:
            current.clear()
        password.clear()
        dialog.deleteLater()

    def _readme(self):
        """Open the bundled neutral storage documentation without external navigation."""
        dialog = QMessageBox(self)
        dialog.setWindowTitle('Privacy and storage')
        dialog.setText('Briar account data is encrypted by the official core. Application settings and queues are protected by Windows DPAPI and an optional password. Wipe removes the owned profile after services stop. Windows records, backups and storage remanence are outside this guarantee.')
        dialog.exec()
        dialog.deleteLater()

    def _export(self):
        """Write anonymous session diagnostics only after the user selects an export destination."""
        path, _ = QFileDialog.getSaveFileName(self, 'Export journal', 'meshbriar-journal.txt', 'Text (*.txt)')
        if path:
            Path(path).write_text(self.worker.export_log(), encoding='utf-8')

    def _wipe(self):
        """Require one explicit terminal cleanup action rather than rotating a live identity."""
        if QMessageBox.question(self, 'Wipe', 'Stop all connections, remove the owned profile, keys, contacts and queues, and close?') == QMessageBox.StandardButton.Yes:
            self.app_updates.bypass_close_check()
            self._closing = True
            self._radio_chat.shutdown()
            self.meshtastic_chat.transcript.clear()
            self.meshtastic_chat.compose.clear()
            self.setEnabled(False)
            self.worker.shutdown(wipe=True)

    def closeEvent(self, event: QCloseEvent):
        """Keep Qt alive until the worker has drained its native process tree."""
        if self._allow_close:
            event.accept()
        else:
            event.ignore()
            if (not self._closing and not self._force_close and not QApplication.instance().isSavingSession()
                    and self.desktop.preferences.get('close_to_tray')
                    and self.desktop.tray.isVisible()):
                self.hide()
                return
            if not self._closing:
                updates = getattr(self, 'app_updates', None)
                if updates is not None and updates.defer_close():
                    return
                self._closing = True
                self._radio_chat.shutdown()
                self.setEnabled(False)
                self.worker.shutdown()


    def _private_arguments(self):
        """Resolve only explicitly confirmed private endpoints from the current UI state."""
        row = self._checked_bridge_contact()
        radio = self.state.get('radio', {})
        _, peer, _ = self.dashboard.route_targets(radio)
        node = next((node for node in radio.get('nodes', []) if node['id'] == peer), None)
        if row and node and row['author']['id'] in self.confirmed:
            return [row['author']['id'], node['id'], self.direction.currentData(), self.mode.currentData(), self.interval.value(), node['key']]
        return None

    def _approve_public_start(self, *, new_start=False):
        """Keep a declined public route off while allowing a ready private route to proceed."""
        self._confirming_public_start = True
        try:
            if not self.public_controls.approve_channel(self.state.get('radio', {}), new_start=new_start):
                with QSignalBlocker(self.public_controls.enabled):
                    self.public_controls.enabled.set_requested(False)
                self._update_readiness()
                return False
            return True
        finally:
            self._confirming_public_start = False

    def _start_bridge(self):
        """Start the selected independently validated private and public handlers."""
        if not self.start_button.isEnabled() or self._confirming_bridge_start():
            return
        self._last_start_error = ''
        self._update_readiness()
        readiness = self.route_readiness()
        if readiness.missing or self.state.get('bridge', {}).get('resume_pending'):
            return
        if readiness.public and not self._approve_public_start(new_start=True):
            readiness = self.route_readiness()
            if not readiness.private:
                return
        private = readiness.private
        if private and not readiness.public:
            return self._start_private_bridge()
        args = self._private_arguments() if private else None
        if private and not self._confirm_private_start(args):
            return
        self._submit_bridge_start('configure_modes', self.private_switch.requested(),
            self.public_controls.settings(), args, True, self._private_policy(), (readiness.private, readiness.public))

    def _confirming_bridge_start(self):
        """Distinguish modal confirmation from a submitted bridge operation."""
        return getattr(self, '_confirming_private_start', False) or getattr(self, '_confirming_public_start', False)

    def _submit_bridge_start(self, command, *args):
        """Enter the pending state before handing a confirmed Start to the worker."""
        operation = object()
        self._bridge_starting = operation
        self._update_readiness()

        def started(result, error):
            """Leave cancellation to Stop and display only the current Start result."""
            if self._bridge_starting is not operation:
                return
            self._bridge_starting = None
            if not error and isinstance(result, dict):
                self.state.setdefault('bridge', {}).update(result)
            if not self._bridge_stopping:
                self._mode_result(result, error, True)

        if self.call(command, *args, done=started) is None:
            started(None, 'operation_busy')

    def _stop_bridge(self):
        """Allow Stop before the startup operation has reached its native handoff."""
        if not self.stop_button.isEnabled():
            return
        operation = object()
        self._bridge_stopping = operation
        self._update_readiness()

        def stopped(result, error):
            """Ignore a delayed startup completion after a successful Stop."""
            if self._bridge_stopping is not operation:
                return
            self._bridge_stopping = None
            if not error:
                self._bridge_starting = None
                self._last_start_error = ''
                if isinstance(result, dict):
                    self.state.setdefault('bridge', {}).update(result)
            self._update_readiness()

        if self.call('stop_bridge', done=stopped) is None:
            stopped(None, 'operation_busy')

    def _modes_changed(self, *_args):
        """Persist a live mode change and revoke disabled forwarding independently."""
        if self._confirming_bridge_start() or self._bridge_starting or self._bridge_stopping:
            return
        self._update_readiness()
        bridge = self.state.get('bridge', {})
        readiness = self.route_readiness()
        if bridge.get('active') and readiness.public:
            self._approve_public_start()
            readiness = self.route_readiness()
        args = self._private_arguments()
        if bridge.get('active') and not bridge.get('private_active') and readiness.private and not readiness.missing:
            if not self._confirm_private_start(args):
                with QSignalBlocker(self.private_switch):
                    self.private_switch.set_requested(False)
                self._update_readiness()
            readiness = self.route_readiness()
        self.call('configure_modes', self.private_switch.requested(), self.public_controls.settings(),
            args, False, self._private_policy(),
            (readiness.private and (bridge.get('private_active', False) or not readiness.missing), readiness.public),
            done=self._mode_result)

    def _private_policy(self):
        """Persist private timing independently even when endpoints or that mode are disabled."""
        return dict(direction=self.direction.currentData(), mode=self.mode.currentData(), interval=self.interval.value())

    def _mode_result(self, result, error, starting=False):
        """Keep actual startup failure feedback distinct from an incomplete settings draft."""
        self.public_controls.status.setText(self.localizer.text('Unable to apply bridge mode') if error else '')
        if starting:
            self._last_start_error = error or ''
            self._update_readiness()

    def _public_channels(self, create=None):
        """Read or explicitly create channels through the existing shared radio owner."""
        self.call('public_channels', create if isinstance(create, str) else None,
            done=lambda channels, error: self.public_controls.status.setText(self.localizer.text('Unable to read or create channels'))
            if error else self.public_controls.update_choices(channels, self.state.get('sources', {}).get('forum', [])))
