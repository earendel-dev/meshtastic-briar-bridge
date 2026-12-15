"""Keep ordinary page scrolling from silently changing a closed selector or numeric setting."""
from PySide6.QtWidgets import QComboBox, QSpinBox


class ExplicitComboBox(QComboBox):
    """Change selection through explicit popup/keyboard actions rather than incidental wheel input."""

    def wheelEvent(self, event):
        """Pass closed-selector scrolling to the page and retain normal open-popup scrolling."""
        if self.view().isVisible():
            super().wheelEvent(event)
        else:
            event.ignore()


class ExplicitSpinBox(QSpinBox):
    """Use typed values and arrow buttons for numeric changes."""

    def wheelEvent(self, event):
        """Leave page scrolling independent from the current numeric value."""
        event.ignore()
