"""One mode-aware requirements predicate for status, Start controls and startup guards."""


from typing import NamedTuple


class Readiness(NamedTuple):
    missing: tuple
    private: bool
    public: bool


def evaluate(network, *, client=True, radio=False, connected=None, configured=True,
                         private=False, public=False, source=False, confirmed=True,
                         blocked=False, recipient=None, local=None, key=None,
                         public_source='', available_sources=(), channel=None,
                         available_channels=(), busy=False):
    """Find complete routes and report route errors only when neither can start."""
    missing = []
    if not private and not public:
        missing.append('Enable a bridge mode')
    if not client:
        missing.append(network + ' client is not ready')
    if not radio:
        missing.append('Select a Meshtastic radio')
    elif connected is False:
        missing.append('Radio is not connected')
    elif not configured:
        missing.append('Use for bridge')
    if busy:
        missing.append('Wait for device discovery to finish')
    private_missing = []
    public_missing = []
    if private:
        if not source or not confirmed:
            private_missing.append('Select and confirm a Briar contact' if network == 'Briar' else 'Select a Bitchat participant')
        elif blocked:
            private_missing.append('Briar contact is blocked from forwarding' if network == 'Briar' else 'Bitchat participant is blocked from forwarding')
        if type(recipient) is not int or not 0 < recipient < 0xffffffff:
            private_missing.append('Select a Meshtastic recipient')
        elif local is not None and recipient == local:
            private_missing.append('Select a remote Meshtastic recipient')
        elif key is False:
            private_missing.append('Selected recipient has no PKI key')
    if public:
        if not public_source or public_source not in available_sources:
            public_missing.append('Select a Briar forum' if network == 'Briar' else 'Select the Bitchat public chat')
        if type(channel) is not int or channel not in available_channels or not 0 <= channel <= 7:
            public_missing.append('Select a Meshtastic channel')
    private_ready, public_ready = private and not private_missing, public and not public_missing
    if not (private_ready or public_ready):
        missing.extend(private_missing + public_missing)
    return Readiness(tuple(missing), private_ready, public_ready)


def missing_requirements(network, **settings):
    """Return the reasons why the bridge cannot start."""
    return evaluate(network, **settings).missing


def stopped_title(missing):
    """Use the same headline vocabulary in both applications, independent of localization."""
    return 'Bridge stopped. Not ready.' if missing else 'Bridge stopped. Ready to start.'
