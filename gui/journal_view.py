"""Filter the existing anonymous journal without modifying retained events."""
import threading

from PySide6.QtCore import Signal
from PySide6.QtWidgets import (QComboBox, QFileDialog, QHBoxLayout, QLabel, QPlainTextEdit,
                               QPushButton, QVBoxLayout, QWidget)

from journal_export import CATEGORIES, export_json, matches


class JournalView(QWidget):
    finished = Signal(bool)

    def __init__(self, snapshot, translate, allow_storage=True, header=None):
        """Bind a bounded, anonymous snapshot to the journal display."""
        super().__init__()
        self.snapshot, self.translate, self.allow_storage = snapshot, translate, allow_storage
        self.sequence = -1
        self.header = header
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        row = QHBoxLayout()
        self.filter = QComboBox()
        self.filter.setProperty('translateOptions', True)
        for key, title in CATEGORIES:
            self.filter.addItem(translate(title), key)
        self.filter.currentIndexChanged.connect(self._filter)
        self.json_button = QPushButton(translate('Export JSON'))
        self.json_button.setEnabled(allow_storage)
        self.json_button.clicked.connect(self._export)
        row.addWidget(self.filter, 1)
        row.addWidget(self.json_button)
        layout.addLayout(row)
        self.text = QPlainTextEdit(readOnly=True)
        self.text.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        layout.addWidget(self.text, 1)
        self.result = QLabel()
        layout.addWidget(self.result)
        self.finished.connect(self._finished)

    def _filter(self):
        """Refresh the same retained events using the selected category."""
        self.sequence = -1
        self.refresh()

    def refresh(self):
        """Render a changed snapshot and preserve the reader scroll position."""
        if self.sequence >= 0 and not self.isVisible():
            return
        sequence, records, dropped = self.snapshot()
        if sequence == self.sequence:
            return
        self.sequence = sequence
        selected = self.filter.currentData()
        bar = self.text.verticalScrollBar()
        at_bottom, position = bar.value() == bar.maximum(), bar.value()
        lines = '\n'.join(line for entry, line in records if matches(entry, selected))
        if self.header:
            lines = self.header(len(records), dropped) + '\n' + lines + '\n'
        self.text.setPlainText(lines)
        bar.setValue(bar.maximum() if at_bottom else position)

    def _export(self):
        """Choose an export path and capture the exact category and snapshot."""
        if not self.allow_storage or not self.json_button.isEnabled():
            return
        tr = self.translate
        path, _ = QFileDialog.getSaveFileName(self, tr('Export JSON'), 'bridge-journal.json', 'JSON (*.json)')
        if not path:
            return
        _, records, dropped = self.snapshot()
        selected = self.filter.currentData()
        self.result.clear()
        self.json_button.setEnabled(False)
        threading.Thread(target=self._write, args=(path, selected, records, dropped),
                         name='Journal export', daemon=True).start()

    def _write(self, path, selected, records, dropped):
        """Write a sanitized JSON snapshot outside the Qt thread."""
        try:
            export_json(path, selected, records, dropped)
        except (OSError, ValueError):
            success = False
        else:
            success = True
        try:
            self.finished.emit(success)
        except RuntimeError:
            pass  # The view was already closed or replaced on a language change.

    def _finished(self, success):
        """Restore the export button and report the save result."""
        self.json_button.setEnabled(self.allow_storage)
        self.result.setText(self.translate('JSON exported' if success else 'Unable to export diagnostics.'))

