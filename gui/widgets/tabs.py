"""Content-sized navigation tabs that keep short labels compact and long labels readable."""
from PySide6.QtCore import QSize
from PySide6.QtGui import QFont, QFontMetrics
from PySide6.QtWidgets import QTabBar


class EqualTabBar(QTabBar):
    """Retain the existing widget API while sizing each translated title independently."""

    def tabSizeHint(self, index):
        """Reserve the selected font width and keep a comfortable clickable height."""
        font = QFont(self.font())
        font.setWeight(QFont.Weight.DemiBold)
        metrics = QFontMetrics(font)
        return QSize(max(80, metrics.horizontalAdvance(self.tabText(index)) + 28),
                     max(42, metrics.height() + 20))

    def minimumTabSizeHint(self, index):
        """Scroll at small widths instead of truncating a navigation title."""
        return self.tabSizeHint(index)
