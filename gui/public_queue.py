"""Review only explicitly requested previews of pending public forwarding items."""
from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QDialog, QHBoxLayout, QLabel, QListWidget, QListWidgetItem,
                               QMessageBox, QPlainTextEdit, QPushButton, QVBoxLayout)
from shiboken6 import isValid


class PublicQueueDialog(QDialog):
    """Drive identity-bound queue actions without blocking the GUI thread."""

    def __init__(self, parent, translate, request):
        """Open a bounded queue view with deliberate retry and discard actions."""
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.translate, self.request = translate, request
        self.pending = False
        self.setWindowTitle(translate('Public forwarding queue'))
        self.resize(660, 400)
        layout = QVBoxLayout(self)
        self.roster = QListWidget()
        self.roster.currentItemChanged.connect(self._select)
        layout.addWidget(self.roster, 1)
        self.preview = QPlainTextEdit()
        self.preview.setReadOnly(True)
        self.preview.setMaximumHeight(115)
        layout.addWidget(self.preview)
        self.status = QLabel()
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        actions = QHBoxLayout()
        self.refresh = QPushButton(translate('Refresh'))
        self.refresh.clicked.connect(self.load)
        self.retry = QPushButton(translate('Retry selected'))
        self.retry.clicked.connect(lambda: self._act('retry'))
        self.discard = QPushButton(translate('Discard selected'))
        self.discard.clicked.connect(lambda: self._act('discard'))
        for button in (self.refresh, self.retry, self.discard):
            actions.addWidget(button)
        actions.addStretch(1)
        layout.addLayout(actions)
        self._select()

    def _select(self, *_args):
        """Expose only actions that remain valid for the selected item."""
        item = self.roster.currentItem()
        row = item.data(Qt.ItemDataRole.UserRole) if item else {}
        self.preview.setPlainText(row.get('preview', ''))
        self.retry.setEnabled(bool(row.get('retry')) and not self.pending)
        self.discard.setEnabled(bool(row.get('discard')) and not self.pending)
        self.refresh.setEnabled(not self.pending)

    def load(self):
        """Fetch the current worker-owned queue view."""
        self._request('public_queue_review')

    def _act(self, action):
        """Confirm the consequence before changing a retained message."""
        item = self.roster.currentItem()
        row = item.data(Qt.ItemDataRole.UserRole) if item else {}
        if self.pending or not row.get(action):
            return
        key = ('Retrying can deliver another copy if the first handoff succeeded. Queue this item again?'
               if action == 'retry' else 'Discard this public queue item?')
        if QMessageBox.question(self, self.windowTitle(), self.translate(key),
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
                QMessageBox.StandardButton.Cancel) == QMessageBox.StandardButton.Yes:
            self._request('public_queue_action', row['reference'], action)

    def _request(self, command, *args):
        """Allow one worker request and ignore late responses to a closed dialog."""
        if self.pending:
            return
        self.pending = True
        self._select()

        def completed(rows, error):
            """Refresh the exact selection or show a short failure message."""
            if not isValid(self) or not self.isVisible():
                return
            self.pending = False
            if error:
                self.status.setText(self.translate('Public queue changed or could not be saved. Refresh to try again.'))
                self._select()
                return
            self._render(rows)

        self.request(command, *args, done=completed)

    def _render(self, rows):
        """Render bounded plain-text fields without source names, tokens or radio keys."""
        states = dict(queued='Waiting', sending='Submitting', uncertain='Handoff uncertain',
                      oversize='Rejected due to size', blocked='Removed by block',
                      blocked_uncertain='Removed by block after handoff began')
        tr = self.translate
        selected = self.roster.currentItem()
        reference = selected.data(Qt.ItemDataRole.UserRole).get('reference') if selected else None
        self.roster.clear()
        for row in rows:
            direction = 'To Meshtastic' if row['direction'] == 'radio' else 'From Meshtastic'
            text = f'{tr(direction)} · {tr(states[row["state"]])} · {row["size"]} B'
            if row.get('current') is False:
                text += ' · ' + tr('Saved route')
            item = QListWidgetItem(text)
            item.setData(Qt.ItemDataRole.UserRole, row)
            self.roster.addItem(item)
            if reference and row.get('reference') == reference:
                self.roster.setCurrentItem(item)
        self.status.setText('' if rows else tr('Public queue is empty'))
        self._select()
