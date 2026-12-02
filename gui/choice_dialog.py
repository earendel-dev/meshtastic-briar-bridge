"""Choose one identity-bound item through a searchable, explicitly opened popup."""
import json
from PySide6.QtWidgets import QDialog, QDialogButtonBox, QLineEdit, QVBoxLayout
from gui.widgets.input_controls import ExplicitComboBox


class ChoiceDialog(QDialog):
    """Keep duplicate labels distinct and require an explicit visible selection."""

    def __init__(self, parent, title, choices):
        """Populate immutable display/data pairs without selecting the first result."""
        super().__init__(parent)
        self.setWindowTitle(title)
        self.resize(560, 150)
        layout = QVBoxLayout(self)
        self.search = QLineEdit()
        self.search.setPlaceholderText('Name or ID')
        self.search.setClearButtonEnabled(True)
        layout.addWidget(self.search)
        self.choices = ExplicitComboBox()
        self.choices.setPlaceholderText('Select recipient')
        self.choices.setMaxVisibleItems(10)
        self.choices.setMinimumContentsLength(24)
        self.choices.setSizeAdjustPolicy(ExplicitComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        for label, value in choices:
            self.choices.addItem(label, value)
        self.choices.setCurrentIndex(-1)
        layout.addWidget(self.choices)
        self.buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)
        layout.addWidget(self.buttons)
        self.search.textChanged.connect(self._filter)
        self.choices.currentIndexChanged.connect(self._filter)
        self._filter()

    def _filter(self, _value=None):
        """Narrow popup rows without resolving a display name back into an identity."""
        query = self.search.text().strip().casefold()
        for index in range(self.choices.count()):
            value = self.choices.itemText(index) + ' ' + json.dumps(self.choices.itemData(index), ensure_ascii=False)
            self.choices.view().setRowHidden(index, query not in value.casefold())
        self.buttons.button(QDialogButtonBox.StandardButton.Ok).setEnabled(self.selected() is not None)

    def selected(self):
        """Return only the explicitly selected, currently visible payload."""
        index = self.choices.currentIndex()
        return self.choices.itemData(index) if index >= 0 and not self.choices.view().isRowHidden(index) else None
