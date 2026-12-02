"""Three local desktop themes; switching appearance never restarts a client.

Bitchat uses the same bundled Geist Mono family as official Bitchat Android.
The font's SIL Open Font License and pinned provenance ship with the assets.
"""
from pathlib import Path
import hashlib
import json
from PySide6.QtGui import QColor, QFont, QFontDatabase, QPalette
from PySide6.QtWidgets import QApplication, QWidget

THEME_CHOICES = (('Dark', 'dark'), ('Light', 'light'), ('Bitchat', 'bitchat'))
THEMES = {'dark': {'BG': '#101620',
          'PANEL': '#172130',
          'PANEL_ALT': '#1d2a3b',
          'BORDER': '#304156',
          'TEXT': '#edf3fc',
          'MUTED': '#a2b1c4',
          'ACCENT': '#69adff',
          'OK': '#59cf8b',
          'WARN': '#edbb66',
          'ERROR': '#ff858d',
          'IDLE_GREY': '#64748b',
          'SECTION': '#c9dfff',
          'CONTROL_BORDER': '#41546c',
          'HOVER': '#293d56',
          'PRESSED': '#142338',
          'DISABLED': '#222e3e',
          'DISABLED_TEXT': '#8997aa',
          'DISABLED_BORDER': '#344154',
          'PRIMARY_TEXT': '#0c1a2c',
          'PRIMARY_HOVER': '#8ac0ff',
          'FOCUS': '#e5f2ff',
          'PRIMARY_PRESSED': '#4a94ed',
          'DISABLED_PRIMARY': '#2b394c',
          'DISABLED_PRIMARY_TEXT': '#98a8bc',
          'DANGER_BORDER': '#714452',
          'DANGER_HOVER': '#422737',
          'INPUT': '#111c2b',
          'SELECTION': '#315f98',
          'CHECK_BORDER': '#8ea3bd',
          'TAB': '#131d2a',
          'READONLY': '#121d2b',
          'ROW_HOVER': '#24364d',
          'ROW_SELECTED': '#2b507e',
          'ROW_INACTIVE': '#283e59',
          'SPLITTER': '#304b6d',
          'SCROLL': '#4b617d',
          'SCROLL_HOVER': '#6c87a9',
          'TOOLTIP': '#23354c',
          'TOOLTIP_BORDER': '#587293',
          'FONT': 'Segoe UI'},
 'light': {'BG': '#f2f5fa',
           'PANEL': '#ffffff',
           'PANEL_ALT': '#e9eff7',
           'BORDER': '#b9c8db',
           'TEXT': '#18283e',
           'MUTED': '#52647e',
           'ACCENT': '#2065bf',
           'OK': '#16713e',
           'WARN': '#865600',
           'ERROR': '#b4233b',
           'IDLE_GREY': '#687a91',
           'SECTION': '#244c80',
           'CONTROL_BORDER': '#9bafc8',
           'HOVER': '#dae7f8',
           'PRESSED': '#cadcf4',
           'DISABLED': '#e8edf4',
           'DISABLED_TEXT': '#64748b',
           'DISABLED_BORDER': '#c4d0df',
           'PRIMARY_TEXT': '#ffffff',
           'PRIMARY_HOVER': '#1857aa',
           'FOCUS': '#123c70',
           'PRIMARY_PRESSED': '#124d99',
           'DISABLED_PRIMARY': '#dfe7f2',
           'DISABLED_PRIMARY_TEXT': '#5c6e85',
           'DANGER_BORDER': '#ce8f9e',
           'DANGER_HOVER': '#fce8ed',
           'INPUT': '#ffffff',
           'SELECTION': '#d5e6ff',
           'CHECK_BORDER': '#627b9d',
           'TAB': '#e7edf6',
           'READONLY': '#f9fbfe',
           'ROW_HOVER': '#e8f0fc',
           'ROW_SELECTED': '#cfe2ff',
           'ROW_INACTIVE': '#e1eaf6',
           'SPLITTER': '#bad0ef',
           'SCROLL': '#99abc2',
           'SCROLL_HOVER': '#6b87aa',
           'TOOLTIP': '#ffffff',
           'TOOLTIP_BORDER': '#7892b5',
           'FONT': 'Segoe UI'},
 'bitchat': {'BG': '#000000',
             'PANEL': '#0e150e',
             'PANEL_ALT': '#182118',
             'BORDER': '#2a3a2a',
             'TEXT': '#b8f5c1',
             'MUTED': '#9aa69a',
             'ACCENT': '#32d74b',
             'OK': '#32d74b',
             'WARN': '#ffb340',
             'ERROR': '#ff7067',
             'IDLE_GREY': '#7d947d',
             'SECTION': '#32d74b',
             'CONTROL_BORDER': '#466046',
             'HOVER': '#223522',
             'PRESSED': '#0c220e',
             'DISABLED': '#192019',
             'DISABLED_TEXT': '#8a9b8a',
             'DISABLED_BORDER': '#354535',
             'PRIMARY_TEXT': '#000000',
             'PRIMARY_HOVER': '#59eb70',
             'FOCUS': '#c1f7c8',
             'PRIMARY_PRESSED': '#26b83b',
             'DISABLED_PRIMARY': '#253525',
             'DISABLED_PRIMARY_TEXT': '#96aa96',
             'DANGER_BORDER': '#79423e',
             'DANGER_HOVER': '#3d201e',
             'INPUT': '#071007',
             'SELECTION': '#1d5425',
             'CHECK_BORDER': '#80ac85',
             'TAB': '#070d07',
             'READONLY': '#081008',
             'ROW_HOVER': '#1a2b1a',
             'ROW_SELECTED': '#1c4624',
             'ROW_INACTIVE': '#1c3521',
             'SPLITTER': '#345c38',
             'SCROLL': '#446b49',
             'SCROLL_HOVER': '#6c9c73',
             'TOOLTIP': '#142014',
             'TOOLTIP_BORDER': '#638868',
             'FONT': 'Geist Mono'}}
BASE_TONES = {value: key for key,value in THEMES['dark'].items()
              if key in ('OK', 'ERROR', 'WARN', 'MUTED', 'ACCENT', 'TEXT', 'IDLE_GREY')}
_FONT_APPLICATION = None


def normalize_theme(value):
    """Preserve a valid saved theme; missing or invalid choices use the Bitchat default."""
    return value if isinstance(value, str) and value in THEMES else 'bitchat'


def load_fonts():
    """Register the bundled, offline Geist Mono faces once per Qt application."""
    global _FONT_APPLICATION
    app = QApplication.instance()
    if app is None or _FONT_APPLICATION is app:
        return
    directory = Path(__file__).resolve().parents[1] / 'data/fonts'
    manifest = json.loads((directory / 'font_manifest.json').read_text(encoding='utf-8'))
    for name in ('regular', 'medium', 'semibold', 'bold'):
        filename = 'geist_mono_' + name + '.ttf'
        if hashlib.sha256((directory / filename).read_bytes()).hexdigest() != manifest['files'][filename]:
            raise RuntimeError('Bundled interface font failed integrity validation')
        if QFontDatabase.addApplicationFont(str(directory / ('geist_mono_' + name + '.ttf'))) < 0:
            raise RuntimeError('Bundled interface font is unavailable')
    _FONT_APPLICATION = app


def theme_color(widget, value):
    """Resolve an existing semantic color against this window's actual theme."""
    root = widget.window() if widget is not None else None
    while root is not None and root.property('uiTheme') is None:
        root = root.parentWidget()
    theme = normalize_theme(root.property('uiTheme') if root else None)
    return THEMES[theme].get(BASE_TONES.get(value, value), value)


def set_tone(widget, value):
    """Keep state colors semantic so a live theme switch needs no protocol event."""
    key = BASE_TONES.get(value, value)
    if key not in ('OK', 'ERROR', 'WARN', 'MUTED', 'ACCENT', 'TEXT'):
        key = 'MUTED'
    widget.setProperty('semanticTone', key)
    widget.style().unpolish(widget)
    widget.style().polish(widget)
    widget.update()


def apply_theme(window, value):
    """Restyle existing owned widgets; keep every connection, selection and draft."""
    theme = normalize_theme(value)
    load_fonts()
    colors = THEMES[theme]
    window.setProperty('uiTheme', theme)
    window.setFont(QFont(colors['FONT'], 10))
    palette = QPalette(window.palette())
    for role, key in ((QPalette.ColorRole.Window, 'BG'), (QPalette.ColorRole.Base, 'INPUT'),
                      (QPalette.ColorRole.WindowText, 'TEXT'), (QPalette.ColorRole.Text, 'TEXT'),
                      (QPalette.ColorRole.Button, 'PANEL_ALT'), (QPalette.ColorRole.ButtonText, 'TEXT'),
                      (QPalette.ColorRole.PlaceholderText, 'MUTED'), (QPalette.ColorRole.Highlight, 'SELECTION'),
                      (QPalette.ColorRole.HighlightedText, 'TEXT'), (QPalette.ColorRole.Link, 'ACCENT')):
        palette.setColor(role, QColor(colors[key]))
    QApplication.instance().setPalette(palette)
    window.setPalette(palette)
    window.setStyleSheet(style_sheet(theme))
    for child in window.findChildren(QWidget):
        QWidget.update(child)
    return theme


def style_sheet(value='dark'):
    """Build one shared geometry definition with the selected palette and font."""
    colors = THEMES[normalize_theme(value)]
    return TEMPLATE.format(**colors)


TEMPLATE = """
    QWidget {{ background: {BG}; color: {TEXT};
        font-family: '{FONT}'; font-size: 14px; }}
    QMainWindow, QScrollArea, QScrollArea > QWidget > QWidget {{ background: {BG}; }}
    QLabel {{ background: transparent; }}
    QLabel:disabled, QGroupBox:disabled {{ color: {DISABLED_TEXT}; }}
    QGroupBox::title:disabled {{ color: {DISABLED_TEXT}; }}
    QWidget#CardContent {{ background: transparent; }}
    QLabel#Brand {{ font-size: 21px; font-weight: 600; color: {TEXT}; }}
    QLabel#Title {{ font-size: 17px; font-weight: 600; }}
    QLabel#SectionTitle {{ font-size: 14px; font-weight: 600; color: {SECTION};
        padding-top: 7px; padding-bottom: 2px; }}
    QLabel#Muted {{ color: {MUTED}; }}
    QLabel#Value {{ font-size: 22px; font-weight: 600; }}
    QFrame#Panel {{ background: {PANEL}; border: 1px solid {BORDER}; border-radius: 10px; }}
    QFrame#Counter {{ background: {PANEL_ALT}; border: 1px solid {BORDER}; border-radius: 8px; }}
    QPushButton {{ background: {PANEL_ALT}; border: 1px solid {CONTROL_BORDER};
        border-radius: 7px; padding: 7px 14px; min-height: 20px; }}
    QPushButton:hover {{ background: {HOVER}; border-color: {ACCENT}; }}
    QPushButton:focus {{ border-color: {ACCENT}; }}
    QPushButton:pressed {{ background: {PRESSED}; }}
    QPushButton:disabled {{ background: {DISABLED}; color: {DISABLED_TEXT}; border-color: {DISABLED_BORDER}; }}
    QPushButton#Primary {{ background: {ACCENT}; color: {PRIMARY_TEXT}; font-weight: 600; border-color: {ACCENT}; }}
    QPushButton#Primary:hover {{ background: {PRIMARY_HOVER}; }}
    QPushButton#Primary:focus {{ border-color: {FOCUS}; }}
    QPushButton#Primary:pressed {{ background: {PRIMARY_PRESSED}; }}
    QPushButton#Primary:disabled {{ background: {DISABLED_PRIMARY}; color: {DISABLED_PRIMARY_TEXT}; border-color: {DISABLED_BORDER}; }}
    QPushButton#Danger {{ color: {ERROR}; border-color: {DANGER_BORDER}; }}
    QPushButton#Danger:hover {{ background: {DANGER_HOVER}; border-color: {ERROR}; }}
    QPushButton#Danger:disabled {{ color: {DISABLED_TEXT}; border-color: {DISABLED_BORDER}; }}
    QLineEdit, QComboBox, QSpinBox {{ background: {INPUT}; border: 1px solid {CONTROL_BORDER};
        border-radius: 6px; padding: 6px 9px; min-height: 20px;
        selection-background-color: {SELECTION}; selection-color: {TEXT}; }}
    QLineEdit:focus, QComboBox:focus, QSpinBox:focus {{ border-color: {ACCENT}; }}
    QLineEdit:disabled, QComboBox:disabled, QSpinBox:disabled {{ color: {DISABLED_TEXT}; border-color: {DISABLED_BORDER}; }}
    QComboBox {{ min-width: 6em; padding-right: 24px; }}
    QComboBox QAbstractItemView {{ background: {PANEL_ALT}; color: {TEXT};
        border: 1px solid {CONTROL_BORDER}; selection-background-color: {SELECTION}; selection-color: {TEXT}; padding: 4px; }}
    QCheckBox, QRadioButton {{ spacing: 9px; }}
    QCheckBox:disabled, QRadioButton:disabled {{ color: {DISABLED_TEXT}; }}
    QCheckBox::indicator, QAbstractItemView::indicator {{ width: 18px; height: 18px; }}
    QCheckBox::indicator:unchecked, QAbstractItemView::indicator:unchecked {{
        background: {INPUT}; border: 1px solid {CHECK_BORDER}; border-radius: 4px; }}
    QRadioButton::indicator {{ width: 17px; height: 17px;
        border: 2px solid {MUTED}; border-radius: 10px; background: {BG}; }}
    QRadioButton::indicator:checked {{ border-color: {ACCENT}; background: {ACCENT}; }}
    QTabWidget::pane {{ background: {PANEL}; border: 1px solid {BORDER}; border-radius: 8px; top: -1px; }}
    QTabWidget QScrollArea, QTabWidget QScrollArea > QWidget > QWidget {{ background: transparent; }}
    QTabWidget QFrame#Panel {{ background: transparent; border: none; border-radius: 0; }}
    QTabBar::tab {{ background: {TAB}; color: {MUTED}; padding: 9px 12px;
        margin-right: 3px; border: 1px solid {BORDER}; border-top-left-radius: 7px; border-top-right-radius: 7px; }}
    QTabBar::tab:selected {{ background: {PANEL}; color: {TEXT}; font-weight: 600;
        border-top: 2px solid transparent; border-bottom: 2px solid {ACCENT}; }}
    QTabBar::tab:hover:!selected {{ color: {TEXT}; background: {PANEL_ALT}; }}
    QPlainTextEdit {{ background: {INPUT}; border: 1px solid {CONTROL_BORDER}; border-radius: 7px;
        padding: 8px; color: {TEXT}; selection-background-color: {SELECTION}; selection-color: {TEXT}; }}
    QPlainTextEdit:focus {{ border-color: {ACCENT}; }}
    QPlainTextEdit:read-only {{ background: {READONLY}; border-color: {BORDER}; }}
    QListWidget {{ background: {READONLY}; border: 1px solid {CONTROL_BORDER}; border-radius: 7px; padding: 4px; outline: none; }}
    QListWidget::item {{ padding: 7px 8px; border-radius: 4px; }}
    QListWidget::item:hover {{ background: {ROW_HOVER}; }}
    QListWidget::item:selected {{ background: {ROW_SELECTED}; color: {TEXT}; }}
    QListWidget::item:selected:!active {{ background: {ROW_INACTIVE}; color: {TEXT}; }}
    QGroupBox {{ background: {PANEL}; border: 1px solid {BORDER}; border-radius: 10px;
        margin-top: 6px; padding: 24px 16px 16px; }}
    QGroupBox::title {{ subcontrol-origin: margin; left: 13px; padding: 0 6px; font-weight: 600; color: {SECTION}; }}
    QSplitter::handle {{ background: transparent; }}
    QSplitter::handle:hover {{ background: {SPLITTER}; border-radius: 3px; }}
    QScrollBar:vertical {{ background: transparent; width: 12px; margin: 0; }}
    QScrollBar::handle:vertical {{ background: {SCROLL}; border-radius: 5px; min-height: 32px; margin: 2px; }}
    QScrollBar::handle:vertical:hover {{ background: {SCROLL_HOVER}; }}
    QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height: 0; }}
    QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{ background: transparent; }}
    QScrollBar:horizontal {{ background: transparent; height: 12px; margin: 0; }}
    QScrollBar::handle:horizontal {{ background: {SCROLL}; border-radius: 5px; min-width: 32px; margin: 2px; }}
    QScrollBar::handle:horizontal:hover {{ background: {SCROLL_HOVER}; }}
    QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal {{ width: 0; }}
    QScrollBar::add-page:horizontal, QScrollBar::sub-page:horizontal {{ background: transparent; }}
    QToolTip {{ background: {TOOLTIP}; color: {TEXT}; border: 1px solid {TOOLTIP_BORDER}; padding: 6px; }}
    
    QWidget[semanticTone="OK"] {{ color: {OK}; }}
    QWidget[semanticTone="ERROR"] {{ color: {ERROR}; }}
    QWidget[semanticTone="WARN"] {{ color: {WARN}; }}
    QWidget[semanticTone="MUTED"] {{ color: {MUTED}; }}
    QWidget[semanticTone="ACCENT"] {{ color: {ACCENT}; }}
    QWidget[semanticTone="TEXT"] {{ color: {TEXT}; }}
    QToolButton {{ color: {TEXT}; }}
    QToolButton:hover {{ color: {ACCENT}; }}
    QToolButton:disabled {{ color: {MUTED}; }}
    QFrame#Choice {{ border: 1px solid {BORDER}; border-radius: 8px; }}
    QFrame#Choice[on="yes"] {{ background: {PANEL_ALT}; border-color: {ACCENT}; }}
    QLabel#wifiSecurityWarning {{ color: {MUTED}; font-size: 13px; }}
"""
