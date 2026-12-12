"""Presentation-only empty hints for existing identity-owning Qt lists."""
from shiboken6 import isValid
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QLabel, QSizePolicy, QVBoxLayout


def list_hint(view, text, *, compact=False):
    """Explain an empty list without inserting a selectable fake result."""
    hint = QLabel(text, view.viewport())
    hint.setObjectName('Muted')
    hint.setWordWrap(True)
    hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
    hint.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
    hint.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
    layout = QVBoxLayout(view.viewport())
    layout.setContentsMargins(10, 2, 10, 2)
    layout.addWidget(hint)

    def refresh(*_args):
        """Resize presentation only; an empty hint never becomes a selectable item."""
        if not isValid(view) or not isValid(hint):
            return
        hint.setVisible(view.count() == 0)
        if compact:
            row_height = max(32, view.fontMetrics().height() + 15, view.sizeHintForRow(0))
            view.setFixedHeight(min(4, max(1, view.count())) * row_height + 12)

    view.model().rowsInserted.connect(refresh)
    view.model().rowsRemoved.connect(refresh)
    view.model().modelReset.connect(refresh)
    refresh()
    return hint
