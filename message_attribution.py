"""Format display attribution without changing the authenticated route."""

from dataclasses import dataclass
import re


_BRIDGE_ENVELOPE = re.compile(
    r'\[MB1?:[0-9a-f]{24}:[0-9]{1,3}/[0-9]{0,3}\] ?'
    r'(?:( +)(?=\[(?:Bitchat|Briar|Mesh)\] )|\[(?:Bitchat|Briar|Mesh)\] )?'
)


def radio_text(text):
    """Remove bridge framing from a message without changing its visible attribution."""
    return _BRIDGE_ENVELOPE.sub(lambda marker: marker[1][1:] if marker[1] else '', text)


def forwarded_message(text, source, nickname, settings, *, limit=None):
    """Keep a nonblank body and add the requested source and sender labels."""
    from unicodedata import category

    if not isinstance(text, str):
        return ''
    text = radio_text(text)
    if not text.strip():
        return ''
    nickname = ' '.join(''.join(c for c in str(nickname or '')
        if c.isspace() or category(c) not in ('Cc', 'Cf')).split())[:24]
    tag = f'[{source.lower()}] ' if settings.show_tag else ''
    name = f'{nickname}: ' if settings.show_nickname and nickname else ''
    formatted = tag + name + text
    if limit is None or len(formatted.encode('utf-8')) <= limit:
        return formatted
    return tag + text if len((tag + text).encode('utf-8')) <= limit else text


def mesh_text(packet):
    """Read text from the SDK's display field or its decoded UTF-8 payload."""
    decoded = packet.get('decoded')
    if not isinstance(decoded, dict) or decoded.get('portnum') not in (1, 'TEXT_MESSAGE_APP'):
        return ''
    text = decoded.get('text')
    if isinstance(text, str) and text.strip():
        return text
    payload = decoded.get('payload')
    if isinstance(payload, bytes):
        try:
            text = payload.decode('utf-8')
        except UnicodeDecodeError:
            return ''
        if text.strip():
            return text
    return ''


@dataclass(frozen=True)
class DraftMessage:
    text: str
    body_bytes: int
    prefix_bytes: int

    def fits(self, limit):
        """Require nonblank text and room for every UTF-8 byte."""
        return bool(self.text.strip()) and self.body_bytes + self.prefix_bytes <= limit

    def counter(self, limit, translate=str):
        """Report the editable text budget and any overflow."""
        def render(template, **fields):
            """Use the English template if an override has invalid fields."""
            try:
                return translate(template).format(**fields)
            except (KeyError, IndexError, ValueError):
                return template.format(**fields)

        caption = render('Text {used}/{limit} UTF-8 bytes · tag and nickname {prefix} bytes',
                         used=self.body_bytes, limit=max(0, limit - self.prefix_bytes),
                         prefix=self.prefix_bytes)
        excess = self.body_bytes + self.prefix_bytes - limit
        if excess > 0:
            caption += '\n' + render('Shorten text by {excess} B', excess=excess)
        return caption


def own_message(text, nickname='', enabled=False, *, show_tag=False):
    """Build a desktop draft and account for its automatically inserted prefixes."""
    tag = '[bridge] '
    left = text.lstrip()
    manual_tag = ''
    body = text
    if left[:len(tag)].lower() == tag:
        end = len(text) - len(left) + len(tag)
        manual_tag, body = text[:end], text[end:]
    nickname = nickname.strip()
    name = ''
    if (enabled and nickname and (not manual_tag or body.strip())
            and not body.lstrip().startswith(nickname + ':')):
        name = f'{nickname}: '
    automatic_tag = tag if show_tag and not manual_tag else ''
    formatted = (manual_tag or automatic_tag) + name + body if left else text
    return DraftMessage(formatted, len(text.encode('utf-8')),
                        len((automatic_tag + name).encode('utf-8')))
