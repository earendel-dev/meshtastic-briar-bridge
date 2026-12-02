"""Keep a remote contact draft visible until Briar Core accepts its creation."""
from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QDialog, QFormLayout, QHBoxLayout, QLabel, QLineEdit, QPushButton, QVBoxLayout
from remote_contacts import RemoteContactError, validate_contact, contact_author, DUPLICATE_WARNING, CONTACT_NOTE

MESSAGES = {
    'remote_invalid_link': 'Enter a complete Briar contact link.',
    'remote_invalid_alias': 'Enter a contact name using at most 50 UTF-8 bytes.',
    'remote_own_link': 'This is your own contact link.',
    'remote_already_contact': 'This contact has already been added.',
    'remote_already_pending': 'This contact is already waiting for a connection.',
    'remote_request_failed': 'Could not add the contact. Your input has been kept. Try again.',
}


class RemoteContactDialog(QDialog):
    """Validate both fields together and distinguish submission from Tor connectivity."""
    submitted = Signal(str, str)
    replaceRequested = Signal(str)

    def __init__(self, parent=None, own_link='', translate=lambda text: text):
        """Construct one explicit form with a usable default alias and retained error state."""
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.setWindowTitle(translate('Add remotely (Tor link)'))
        self.setWindowModality(Qt.WindowModality.WindowModal)
        self.resize(620, 240)
        self._translate, self._own_link, self._busy = translate, own_link.strip().lower(), False
        self._duplicate_author = ''
        self._duplicate_link = ''
        layout = QVBoxLayout(self)
        form = QFormLayout()
        self.link = QLineEdit()
        self.link.setMaxLength(128)
        self.link.setPlaceholderText('briar://…')
        self.alias = QLineEdit(translate('Remote contact'))
        self.alias.setMaxLength(50)
        form.addRow(translate('Briar link'), self.link)
        form.addRow(translate('Contact name'), self.alias)
        layout.addLayout(form)
        self.message = QLabel()
        self.message.setTextFormat(Qt.TextFormat.PlainText)
        self.message.setWordWrap(True)
        layout.addWidget(self.message)
        hint = QLabel(translate('Both sides must add each other. Connect Tor to establish contact.'))
        hint.setWordWrap(True)
        hint.setTextFormat(Qt.TextFormat.PlainText)
        layout.addWidget(hint)
        note = QLabel(translate(CONTACT_NOTE))
        note.setWordWrap(True)
        note.setTextFormat(Qt.TextFormat.PlainText)
        layout.addWidget(note)
        row = QHBoxLayout()
        row.addStretch()
        self.cancel = QPushButton(translate('Cancel'))
        self.add = QPushButton(translate('Add contact'))
        self.add.setDefault(True)
        self.recover = QPushButton(translate('Remove and Add Again'))
        self.recover.hide()
        self.recover.clicked.connect(self._recover)
        row.addWidget(self.recover)
        row.addWidget(self.cancel)
        row.addWidget(self.add)
        layout.addLayout(row)
        self.cancel.clicked.connect(self.reject)
        self.add.clicked.connect(self._submit)
        self.link.textChanged.connect(self._validate)
        self.alias.textChanged.connect(self._validate)
        self._validate()

    def _values(self):
        """Keep syntax/alias validation local while leaving public-key parsing to Core."""
        link, alias = validate_contact(self.link.text(), self.alias.text())
        if link == self._own_link:
            raise RemoteContactError('remote_own_link')
        return link, alias

    def _validate(self, _text=None):
        """Enable Add only for a complete draft and preserve all user-entered values."""
        if self.sender() is self.link:
            self._duplicate_author = ''
            self._duplicate_link = ''
            self.recover.hide()
        try:
            self._values()
            message = ''
        except RemoteContactError as error:
            message = MESSAGES[error.code]
        self.add.setEnabled(not self._busy and not message)
        self.message.setText(self._translate(message))

    def _submit(self):
        """Allow one pending native request and retain the form until its completion."""
        if self._busy:
            return
        try:
            link, alias = self._values()
        except RemoteContactError:
            self._validate()
            return
        self._busy = True
        self.add.setEnabled(False)
        self.link.setEnabled(False)
        self.alias.setEnabled(False)
        self.message.setText('…')
        self.submitted.emit(link, alias)

    def complete(self, result, error=''):
        """Close only after native acceptance; keep rejected or failed drafts editable."""
        if not self.isVisible():
            return
        if not error and isinstance(result, dict) and result.get('added') is True:
            self.accept()
            return
        self._busy = False
        self.link.setEnabled(True)
        self.alias.setEnabled(True)
        self._validate()
        code = result.get('error') if isinstance(result, dict) else ''
        self._duplicate_author = contact_author(result.get('author_id')) if isinstance(result, dict) and code == 'remote_already_contact' else ''
        self._duplicate_link = self.link.text().strip().lower() if self._duplicate_author else ''
        self.recover.setVisible(bool(self._duplicate_author))
        self.recover.setEnabled(bool(self._duplicate_author))
        self.message.setText(self._translate(DUPLICATE_WARNING if code == 'remote_already_contact'
            else MESSAGES.get(code, MESSAGES['remote_request_failed'])))

    def _recover(self):
        """Request confirmation for one native-proven author before any deletion occurs."""
        if not self._duplicate_author or self._busy or self.link.text().strip().lower() != self._duplicate_link:
            return
        self._busy = True
        self.recover.setEnabled(False)
        self.add.setEnabled(False)
        self.replaceRequested.emit(self._duplicate_author)

    def recovery_complete(self, removed, error=''):
        """Retry the retained link only after the user-confirmed deletion succeeds."""
        if not self.isVisible():
            return
        self._busy = False
        self.recover.setEnabled(bool(self._duplicate_author))
        self._validate()
        if removed:
            self._duplicate_author = ''
            self.recover.hide()
            self._submit()
        else:
            self.message.setText(self._translate(DUPLICATE_WARNING if error == 'cancelled'
                else 'Unable to remove the existing contact. Nothing was added.'))
