"""Protected, bounded public-route journal with conservative crash handoff recovery."""
from collections import OrderedDict, deque
import re
import secure_config

MAX_BYTES = 512 * 1024
TOKEN = re.compile(r'[0-9a-f]{24}(?::[0-9]{1,3})?')


def load(path, profile, network, seal, retain):
    """Accept legacy opaque IDs and validate bounded text before restoring exact scopes."""
    values, protected = secure_config.read(path, profile=profile)
    seen = values.get('seen')
    if (not protected or values.get('version') not in (1, 2) or not isinstance(seen, list)
            or len(seen) > 4096 or any(not isinstance(key, str) or not TOKEN.fullmatch(key) for key in seen)):
        raise ValueError('Invalid protected public duplicate state')
    queues = {}
    if values['version'] == 2:
        saved = values.get('queues')
        if values.get('network') != network or not isinstance(saved, list) or len(saved) > 16:
            raise ValueError('Invalid protected public queue state')
        count = size = 0
        for entry in saved:
            if not isinstance(entry, dict):
                raise ValueError('Invalid public queue scope')
            scope, rows = entry.get('scope'), entry.get('rows')
            if (not isinstance(scope, list) or len(scope) != 4 or not isinstance(scope[0], str)
                    or not scope[0] or len(scope[0]) > 256 or type(scope[1]) is not int
                    or not 0 < scope[1] < 0xffffffff or type(scope[2]) is not int or not 0 <= scope[2] <= 7
                    or not isinstance(scope[3], str) or not re.fullmatch(r'[0-9a-f]{64}', scope[3])
                    or not isinstance(rows, list) or tuple(scope) in queues):
                raise ValueError('Invalid public queue scope')
            restored = deque()
            for row in rows:
                if (not isinstance(row, dict) or not isinstance(row.get('id'), str) or not TOKEN.fullmatch(row['id'])
                        or row.get('direction') not in ('chat', 'radio')
                        or row.get('state', 'queued') not in ('queued', 'uncertain')
                        or type(row.get('revoked', False)) is not bool
                        or not isinstance(row.get('author'), str) or len(row['author']) > 256
                        or not isinstance(row.get('text'), str) or not row['text'] or len(row['text'].encode()) > 33024):
                    raise ValueError('Invalid retained public item')
                count += 1
                size += len(row['text'].encode())
                if count > 200 or size > MAX_BYTES:
                    raise ValueError('Public queue exceeds retained capacity')
                restored.append(dict(row, text=seal(row['text'])))
            queues[tuple(scope)] = restored
    return OrderedDict.fromkeys(seen), queues if retain else {}


def save(path, profile, network, seen, queues, unseal, retain):
    """Atomically encrypt text and route identities; never persist PSKs or plaintext files."""
    values = dict(version=2 if retain else 1, seen=list(seen))
    if retain:
        scopes = []
        count = size = 0
        for scope, queue in queues.items():
            if not queue:
                continue
            rows = []
            for row in queue:
                text = unseal(row['text'])
                size += len(text.encode())
                count += 1
                if count > 200 or size > MAX_BYTES:
                    raise ValueError('Public queue exceeds retained capacity')
                rows.append(dict(id=row['id'], direction=row['direction'], text=text,
                    author=row['author'], state=row.get('state', 'queued'), revoked=row.get('revoked', False)))
            scopes.append(dict(scope=list(scope), rows=rows))
        values.update(network=network, queues=scopes)
    secure_config.write(path, values, profile=profile)
