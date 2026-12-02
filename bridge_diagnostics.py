"""English diagnostic fields contain bounded state codes and masked identities only."""
import hashlib
import re

REASONS=frozenset(('Enable a bridge mode','Briar client is not ready','Bitchat client is not ready',
    'Select a Meshtastic radio','Radio is not connected','Wait for device discovery to finish',
    'Select and confirm a Briar contact','Select a Bitchat participant',
    'Briar contact is blocked from forwarding','Bitchat participant is blocked from forwarding',
    'Select a Meshtastic recipient','Select a remote Meshtastic recipient','Selected recipient has no PKI key',
    'Select a Briar forum','Select the Bitchat public chat','Select a Meshtastic channel','Use for bridge'))


def masked(value):
    """Return a diagnostic correlation hash, never a contact name, endpoint or key."""
    return hashlib.sha256(str(value).encode('utf-8')).hexdigest()[:12] if value not in (None,'') else ''


def context(*,private,public,channel,source='',recipient=None,radio=None,channel_name='',missing=()):
    """Construct the only dynamic selection schema accepted by either journal."""
    return dict(private_on=bool(private),public_on=bool(public),channel=channel if type(channel) is int else -1,
        source=masked(source),recipient=masked(recipient),radio=masked(radio),
        channel_name=masked(channel_name),missing=list(missing))


def safe_context(value):
    """Reject unknown fields and raw identity/message strings at the journal boundary."""
    if not isinstance(value,dict):
        return {}
    result={}
    for name in ('private_on','public_on'):
        if type(value.get(name)) is bool:
            result[name]=value[name]
    channel=value.get('channel')
    if type(channel) is int and -1<=channel<=7:
        result['channel']=channel
    for name in ('source','recipient','radio','channel_name'):
        item=value.get(name)
        if isinstance(item,str) and re.fullmatch(r'[0-9a-f]{12}',item):
            result[name]=item
    missing=value.get('missing')
    if isinstance(missing,(list,tuple)) and len(missing)<=len(REASONS) and all(isinstance(item,str) and item in REASONS for item in missing):
        result['missing']=list(missing)
    return result


def startup_failure(error):
    """Classify an actual failure without exposing arbitrary native exception text."""
    if isinstance(error,PermissionError):
        return 'Unable to save bridge settings.'
    if isinstance(error,TimeoutError):
        return 'The operation timed out. Check the connection and try again.'
    if isinstance(error,(ConnectionError,OSError)):
        return 'Radio is not connected'
    known={
        'Choose one Bitchat participant and one private Meshtastic node.':'Choose one Bitchat participant and one private Meshtastic node.',
        'Private routing requires firmware 2.5+ and the selected node public key.':'Private routing requires firmware 2.5+ and the selected node public key.',
        'Confirm forwarding on this open or factory-key channel.':'Confirm forwarding on this open or factory-key channel.',
        'backend_unavailable':'Briar client is not ready',
        'local_api_request_failed':'Briar client is not ready',
        'backend_integrity_failed':'Native components failed integrity verification.',
        'Radio identity changed':'Radio identity changed; refresh and select the radio again.',
        'Select and confirm the private endpoints':'Select and confirm the private endpoints'}
    return known.get(str(error),'Unable to start the bridge. Check the connection and try again.')
