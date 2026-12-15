"""Display identity-bound contact details without changing protocol or routing decisions."""
from gui.list_hints import list_hint
from contact_retention import age_cutoff, older_contact
from public_bridge import mesh_author
from datetime import datetime
import json

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (QCheckBox, QHBoxLayout, QLabel, QLineEdit, QListWidget, QListWidgetItem,
                               QMessageBox, QPlainTextEdit, QPushButton, QSlider, QSplitter, QVBoxLayout, QWidget)


def radio_contact_rows(nodes, blocked):
    """Expose cached mesh participants and previously blocked IDs without saving their presence."""
    rows = {}
    for node in nodes:
        key = mesh_author(node.get('id'))
        if key:
            rows[key] = dict(key=key, name=f'Meshtastic · {node.get("name") or key}',
                             saved=False, blocked=key in blocked, connected=bool(node.get('connected')))
    for key in blocked:
        if isinstance(key, str) and len(key) == 9 and key.startswith('!') and key not in rows:
            rows[key] = dict(key=key, name=f'Meshtastic · {key}', saved=False, blocked=True)
    return list(rows.values())


class ContactBook(QWidget):
    """Keep refresh, explicit selection and delete requests bound to a complete contact identity."""
    deleteRequested = Signal(dict)
    bulkDeleteRequested = Signal(list, float)
    refreshRequested = Signal()
    blockRequested = Signal(dict)
    saveNoteRequested = Signal(dict, str)

    def __init__(self, translate, parent=None, *, briar=False):
        """Build a searchable contact list with selectable plain-text details."""
        super().__init__(parent)
        self.tr_text = translate
        self._briar = briar
        self.rows = {}
        self.pending = False
        self._note_key = None
        self._notes_base = ''
        self._note_drafts = {}
        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 14, 14, 14)
        layout.setSpacing(10)
        self.search = QLineEdit()
        self.search.setPlaceholderText(translate('Name or ID'))
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(self._filter)
        layout.addWidget(self.search)
        split = QSplitter()
        split.setChildrenCollapsible(False)
        split.setHandleWidth(8)
        self.list = QListWidget()
        self.list.setMinimumWidth(190)
        self.empty_hint = list_hint(self.list, translate('No contacts or nearby participants'))
        self.list.currentItemChanged.connect(self._selected)
        self.details = QPlainTextEdit()
        self.details.setReadOnly(True)
        self.details.setPlaceholderText(translate('Select a contact to view details'))
        self.details.setProperty('translationDisabled', True)
        split.addWidget(self.list)
        split.addWidget(self.details)
        split.setStretchFactor(1, 2)
        layout.addWidget(split, 1)
        layout.addWidget(QLabel(translate('My notes')))
        self.notes = QPlainTextEdit()
        self.notes.setProperty('translationDisabled', True)
        self.notes.setPlaceholderText(translate('Private notes about this contact (up to 4096 UTF-8 bytes)'))
        self.notes.setMinimumHeight(88)
        self.notes.setMaximumHeight(125)
        self.notes.textChanged.connect(self._note_changed)
        layout.addWidget(self.notes)
        self.note = QLabel()
        self.note.setTextFormat(Qt.TextFormat.PlainText)
        self.note.setWordWrap(True)
        layout.addWidget(self.note)
        actions = QHBoxLayout()
        self.refresh = QPushButton(translate('Refresh'))
        self.refresh.clicked.connect(self.refreshRequested.emit)
        actions.addWidget(self.refresh)
        self.block = QPushButton(translate('Block forwarding'))
        self.block.clicked.connect(self._block)
        actions.addWidget(self.block)
        self.save_note = QPushButton(translate('Save notes'))
        self.save_note.setObjectName('Primary')
        self.save_note.clicked.connect(self._save_note)
        self.save_note.setEnabled(False)
        actions.addWidget(self.save_note)
        actions.addStretch(1)
        self.delete = QPushButton(translate('Delete contact'))
        self.delete.setObjectName('Danger')
        self.delete.setEnabled(False)
        self.delete.clicked.connect(self._delete)
        actions.addWidget(self.delete)
        layout.addLayout(actions)
        bulk = QHBoxLayout()
        self.by_age = QCheckBox(translate('Delete contacts by age'))
        self.by_age.toggled.connect(self._refresh_age)
        bulk.addWidget(self.by_age)
        self.days = QSlider(Qt.Orientation.Horizontal)
        self.days.setRange(1, 30)
        self.days.setValue(30)
        self.days.setAccessibleName(translate('Delete contacts by age'))
        self.days.valueChanged.connect(self._refresh_age)
        bulk.addWidget(self.days, 1)
        self.age_summary = QLabel()
        self.age_summary.setWordWrap(True)
        self.age_summary.setProperty('translationDisabled', True)
        bulk.addWidget(self.age_summary, 1)
        self.delete_older = QPushButton(translate('Delete eligible contacts'))
        self.delete_older.setObjectName('Danger')
        self.delete_older.clicked.connect(self._delete_older)
        bulk.addWidget(self.delete_older)
        layout.addLayout(bulk)
        self._refresh_age()

    def _eligible(self, cutoff):
        """Consider the full saved book, regardless of the current search filter."""
        return [dict(row) for row in self.rows.values()
                if row.get('saved', True) and older_contact(row.get('added_at'), cutoff)]

    def _refresh_age(self, *_args):
        """Show the age and exact candidate count without enabling automatic deletion."""
        days = self.days.value()
        active = self.by_age.isChecked() and not self.pending
        count = len(self._eligible(age_cutoff(days)))
        self.age_summary.setText(self.tr_text('Older than {days} days · {count} eligible')
                                 .format(days=days, count=count))
        self.by_age.setEnabled(not self.pending)
        self.days.setEnabled(active)
        self.delete_older.setEnabled(active and count > 0)

    def _delete_older(self):
        """Ask before deleting the specific set captured from the current contact book."""
        if self.pending or not self.by_age.isChecked():
            return
        days = self.days.value()
        cutoff = age_cutoff(days)
        rows = self._eligible(cutoff)
        if not rows:
            self._refresh_age()
            return
        tr = self.tr_text
        text = tr('Delete {count} saved contacts added more than {days} days ago? The app skips contacts with an unknown added date.').format(count=len(rows), days=days)
        if self._briar:
            text += '\n\n' + tr('Briar also deletes their local conversations.')
        text += '\n\n' + tr('Deletion may stop a route that uses one of these contacts.')
        if QMessageBox.question(self, tr('Delete eligible contacts'), text,
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
                QMessageBox.StandardButton.Cancel) == QMessageBox.StandardButton.Yes:
            self.bulkDeleteRequested.emit(rows, cutoff)

    def selected(self):
        """Resolve the displayed selection by identity; filtering never selects another contact."""
        item = self.list.currentItem()
        return self.rows.get(item.data(Qt.ItemDataRole.UserRole)) if item and not item.isHidden() else None

    def set_rows(self, rows):
        """Reconcile changing details while preserving explicit identity and search text."""
        selected = self.selected()
        key = selected['key'] if selected else None
        current = {row['key']: dict(row) for row in rows}
        if current == self.rows:
            self._refresh_age()
            return
        self.rows = current
        self._note_drafts = {key: value for key, value in self._note_drafts.items() if key in self.rows}
        self.list.blockSignals(True)
        self.list.clear()
        for row in sorted(self.rows.values(), key=lambda value: (value.get('name', '').casefold(), value['key'])):
            item = QListWidgetItem(row.get('name') or row['key'])
            item.setData(Qt.ItemDataRole.UserRole, row['key'])
            self.list.addItem(item)
            if row['key'] == key:
                self.list.setCurrentItem(item)
        self.list.blockSignals(False)
        self._filter()
        self._refresh_age()

    def _filter(self, _text=None):
        """Search names, identifiers and provided addresses without assigning trust by display name."""
        query = self.search.text().strip().casefold()
        for index in range(self.list.count()):
            item = self.list.item(index)
            row = self.rows[item.data(Qt.ItemDataRole.UserRole)]
            item.setHidden(query not in json.dumps(row, ensure_ascii=False).casefold())
        self._selected()

    def _selected(self, *_args):
        """Render actual data; absent historical dates and device models remain explicitly unknown."""
        row = self.selected()
        self.details.setPlaceholderText(self.tr_text('Select a contact to view details'))
        self.notes.setPlaceholderText(self.tr_text('Private notes about this contact (up to 4096 UTF-8 bytes)'))
        self.empty_hint.setText(self.tr_text('No contacts or nearby participants'))
        saved = bool(row and row.get('saved', True))
        self.delete.setEnabled(bool(row and row.get('deletable', saved)) and not self.pending)
        self.block.setEnabled(row is not None and row.get('blockable', True) and not self.pending)
        self.block.setText(self.tr_text('Unblock forwarding' if row and row.get('blocked') else 'Block forwarding'))
        new_key = row['key'] if row else None
        if new_key != self._note_key:
            if self._note_key in self.rows and self.notes.toPlainText() != self._notes_base:
                self._note_drafts[self._note_key] = self.notes.toPlainText()
            self._note_key = new_key
            self._notes_base = (row.get('note') or '') if row else ''
            self.notes.setPlainText(self._note_drafts.get(new_key, self._notes_base) if row else '')
        elif row and self.notes.toPlainText() == self._notes_base:
            self._notes_base = row.get('note') or ''
            if self.notes.toPlainText() != self._notes_base:
                self.notes.setPlainText(self._notes_base)
        self.notes.setEnabled(saved and not self.pending)
        self._note_changed()
        if row is None:
            self.details.clear()
            return
        tr = self.tr_text
        unknown = tr('Unknown / not provided')
        timestamp = row.get('added_at')
        try:
            date = datetime.fromtimestamp(timestamp).astimezone().strftime('%Y-%m-%d %H:%M:%S %Z') if timestamp else unknown
        except (ValueError, OverflowError, OSError, TypeError):
            date = unknown
        values = [('Name', row.get('name')), ('Contact ID', row['key']),
                  ('Added', date), ('Device', row.get('device') or unknown),
                  ('Bluetooth address', row.get('address') or unknown),
                  ('Saved contact', tr('Yes') if saved else tr('No')),
                  ('Verified', tr('Yes') if row.get('verified') else tr('No')),
                  ('Connection', tr('Connected') if row.get('connected') else tr('Offline'))]
        values.append(('Forwarding blocked', tr('Yes') if row.get('blocked') else tr('No')))
        if row.get('fingerprint'):
            values.append(('Key fingerprint', row['fingerprint']))
        self.details.setPlainText('\n'.join(tr(title) + ': ' + str(value or unknown) for title, value in values))

    def set_pending(self, pending):
        """Permit one deletion at a time while leaving the identity/details visible."""
        self.pending = pending
        self.refresh.setEnabled(not pending)
        self._selected()
        self._refresh_age()

    def _delete(self):
        """Emit a copied immutable intent; the owning application confirms and executes it."""
        row = self.selected()
        if row and row.get('deletable', row.get('saved', True)) and not self.pending:
            self.deleteRequested.emit(dict(row))

    def _block(self):
        """Request a forwarding-policy change for exactly the selected identity."""
        row = self.selected()
        if row and row.get('blockable', True) and not self.pending:
            self.blockRequested.emit(dict(row))

    def _note_changed(self):
        """Bound notes by encoded size while preserving an unfinished draft across refreshes."""
        if not hasattr(self, 'save_note'):
            return
        text = self.notes.toPlainText()
        row = self.selected()
        self.save_note.setEnabled(bool(row and row.get('saved', True)) and not self.pending
                                  and len(text.encode('utf-8')) <= 4096 and text != self._notes_base)

    def _save_note(self):
        """Send an explicit bounded note mutation without including it in diagnostics."""
        row = self.selected()
        text = self.notes.toPlainText()
        if row and row.get('saved', True) and not self.pending and len(text.encode('utf-8')) <= 4096:
            self.saveNoteRequested.emit(dict(row), text)

    def note_saved(self, key, text):
        """Acknowledge only the saved identity, preserving an unrelated selected contact's draft."""
        if key in self.rows:
            self.rows[key]['note'] = text
        self._note_drafts.pop(key, None)
        if self._note_key == key:
            self._notes_base = text
        self._note_changed()
