"""Validate remote-contact form values without replacing native Briar key validation."""
import re
import base64

ERRORS = frozenset(('remote_invalid_link', 'remote_invalid_alias', 'remote_own_link',
                    'remote_already_contact', 'remote_already_pending', 'remote_request_failed'))
NATIVE_ERRORS = frozenset(('INVALID_LINK', 'INVALID_PUBLIC_KEY', 'CONTACT_EXISTS', 'PENDING_EXISTS'))


class RemoteContactError(ValueError):
    """Carry only an allowlisted reason across the worker/UI boundary."""

    def __init__(self, code, *, author_id=''):
        """Discard unexpected details rather than exposing a native response or contact link."""
        self.code = code if code in ERRORS else 'remote_request_failed'
        self.author_id = contact_author(author_id) if self.code == 'remote_already_contact' else ''
        super().__init__(self.code)


def contact_author(value):
    """Accept only one native 32-byte public author ID, never a display name or arbitrary error text."""
    if not isinstance(value, str) or len(value) != 44:
        return ''
    try:
        raw = base64.b64decode(value, validate=True)
    except ValueError:
        return ''
    return value if len(raw) == 32 and any(raw) else ''

def validate_contact(link, alias):
    """Require one complete current-format link and a bounded local name before native IPC."""
    if not isinstance(link, str) or len(link) > 128:
        raise RemoteContactError('remote_invalid_link')
    link = link.strip().lower()
    if re.fullmatch(r'briar://[a-z2-7]{53}', link) is None:
        raise RemoteContactError('remote_invalid_link')
    if not isinstance(alias, str):
        raise RemoteContactError('remote_invalid_alias')
    alias = alias.strip()
    if not alias or len(alias.encode('utf-8')) > 50 or any(ord(char) < 32 or ord(char) == 127 for char in alias):
        raise RemoteContactError('remote_invalid_alias')
    return link, alias


DUPLICATE_WARNING = ('This contact already exists in meshtastic-briar-bridge.\n\n'
    'If you removed the bridge contact from Briar on your phone, remove the existing contact from the bridge application before adding it again.')
CONTACT_NOTE = ('Important: If you remove the bridge contact from Briar on your phone, remove the corresponding contact from meshtastic-briar-bridge before adding it again.')
CONTACT_UNAVAILABLE = ('Unable to connect to the selected Briar contact.\n\n'
    'If you previously removed the bridge contact from Briar on your phone, remove the corresponding contact from meshtastic-briar-bridge and add it again.')
