"""Explain the separate confidentiality boundary of the local Meshtastic API."""
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QLabel

WIFI_WARNING = 'Wi-Fi radio API is not encrypted. Use USB/COM or a trusted local network. Radio PKI does not protect this connection.'


def wifi_warning(translate=str):
    """Create a wrapping, plain-text warning without changing connection policy."""
    label = QLabel(translate(WIFI_WARNING))
    label.setObjectName('wifiSecurityWarning')
    label.setTextFormat(Qt.TextFormat.PlainText)
    label.setWordWrap(True)
    return label
