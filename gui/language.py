"""Localize interface chrome while preserving contact identifiers and conversation content."""
from gui.locale_resources import LANGUAGES, TEXT
from PySide6.QtCore import QObject, QEvent
from PySide6.QtWidgets import (QWidget, QLabel, QPushButton, QCheckBox, QGroupBox,
                               QLineEdit, QPlainTextEdit, QComboBox, QTabWidget, QRadioButton)



class Localizer(QObject):
    """Translate known chrome only; never translate list items, message bodies or editable values."""

    def __init__(self, root, language):
        """Watch only this window and its owned dialogs for newly visible fixed labels."""
        super().__init__(root)
        self.root = root
        self.language = language if language in ('en', 'ru', 'zh', 'fa') else 'en'
        self.reverse = {value: key for key, values in TEXT.items() for value in values}
        from PySide6.QtWidgets import QApplication
        QApplication.instance().installEventFilter(self)

    def text(self, source):
        """Translate a fixed key or diagnostic/count template without touching arbitrary text."""
        key = source if source in TEXT else self.reverse.get(source, source)
        if self.language == 'en':
            return key
        index = ('ru', 'zh', 'fa').index(self.language)
        if key in TEXT:
            return TEXT[key][index]
        return source

    def diagnostics(self, source):
        """Translate application-generated status sections, preserving numbers and machine codes."""
        if source in TEXT or source in self.reverse:
            return self.text(source)
        lines = []
        for line in source.split('\n'):
            segments = []
            for segment in line.split(' · '):
                if ': ' in segment:
                    key, value = segment.split(': ', 1)
                    segments.append(self.text(key) + ': ' + self.text(value))
                else:
                    segments.append(self.text(segment))
            lines.append(' · '.join(segments))
        return '\n'.join(lines)

    def set_language(self, language):
        """Change interface language without resetting the native account, chat or selected route."""
        if language not in ('en', 'ru', 'zh', 'fa'):
            raise ValueError('Unsupported interface language')
        self.language = language
        self.apply(self.root)

    def _property(self, widget, name, value, diagnostic=False):
        """Retain canonical source text per property even when two translations are identical."""
        previous = widget.property('translationValue_' + name)
        source = widget.property('translationSource_' + name) if previous == value else value
        if source is None:
            source = value
        translated = self.diagnostics(source) if diagnostic else self.text(source)
        widget.setProperty('translationSource_' + name, source)
        widget.setProperty('translationValue_' + name, translated)
        return translated

    def apply(self, root):
        """Update known static properties while leaving all content-bearing text fields intact."""
        for widget in [root, *root.findChildren(QWidget)]:
            if widget.property('translationDisabled'):
                continue
            if isinstance(widget, QLabel):
                pixmap = widget.pixmap()
                if pixmap is not None and not pixmap.isNull():
                    continue
            if isinstance(widget, (QLabel, QPushButton, QCheckBox, QRadioButton)):
                widget.setText(self._property(widget, 'text', widget.text(), isinstance(widget, QLabel)))
            if isinstance(widget, QGroupBox):
                widget.setTitle(self._property(widget, 'title', widget.title()))
            if isinstance(widget, (QLineEdit, QPlainTextEdit)):
                widget.setPlaceholderText(self._property(widget, 'placeholder', widget.placeholderText()))
            if isinstance(widget, QTabWidget):
                for index in range(widget.count()):
                    widget.setTabText(index, self._property(widget, 'tab' + str(index), widget.tabText(index)))
            if isinstance(widget, QComboBox):
                widget.setPlaceholderText(self._property(widget, 'placeholder', widget.placeholderText()))
            if isinstance(widget, QComboBox) and widget.property('translateOptions'):
                blocked = widget.blockSignals(True)
                for index in range(widget.count()):
                    widget.setItemText(index, self._property(widget, 'item' + str(index), widget.itemText(index)))
                widget.blockSignals(blocked)
            if widget.isWindow():
                widget.setWindowTitle(self._property(widget, 'window', widget.windowTitle()))

    def eventFilter(self, watched, event):
        """Localize new owned dialogs when shown, without observing other applications."""
        if event.type() == QEvent.Type.Show and isinstance(watched, QWidget):
            if watched is self.root or self.root.isAncestorOf(watched):
                self.apply(watched)
        return False

# Administrator radio labels share the same independent translation contract.
from radio_chat_text import TEXT as RADIO_TEXT
TEXT.update(RADIO_TEXT)

# Presentation-only guidance uses the same four-language catalogue.

from public_bridge_text import TEXT as PUBLIC_BRIDGE_TEXT
TEXT.update(PUBLIC_BRIDGE_TEXT)

from bridge_dashboard_text import TEXT as DASHBOARD_TEXT
TEXT.update(DASHBOARD_TEXT)

from bridge_readiness_text import TEXT as READINESS_TEXT
TEXT.update(READINESS_TEXT)
from contact_recovery_text import TEXT as CONTACT_RECOVERY_TEXT
TEXT.update(CONTACT_RECOVERY_TEXT)
