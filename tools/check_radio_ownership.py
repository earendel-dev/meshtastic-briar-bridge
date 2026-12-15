"""Check explicit hardware connection ownership without sending mesh text or changing radio settings."""
import argparse
import faulthandler
import asyncio
import json
from pathlib import Path
import sys
import threading
import time
import traceback

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from meshtastic_admin import RadioChat
from radio_ownership import active_selections, endpoint


def validate(radios):
    """Require explicit endpoints and a physical-device label before touching hardware."""
    if not isinstance(radios, list) or not 1 <= len(radios) <= 8:
        raise ValueError('Provide between one and eight explicit radios')
    names = set()
    for radio in radios:
        if not isinstance(radio, dict) or not all(radio.get(key) for key in ('name', 'physical', 'selection')):
            raise ValueError('A radio requires name, physical and selection fields')
        if radio['name'] in names:
            raise ValueError('Radio labels must be distinct')
        names.add(radio['name'])
        selection = radio['selection']
        if selection.get('kind') not in ('wifi', 'tcp', 'ble', 'serial') or not (selection.get('target') or selection.get('address')):
            raise ValueError('Provide a supported explicit transport and address')
        if not (radio.get('expected_id') or radio.get('expected_short_name')):
            raise ValueError('Provide expected_id or expected_short_name for device validation')


def verify_identity(interface, radio):
    """Check protocol MyInfo against the supplied identity rather than an advertisement."""
    number = int(interface.myInfo.my_node_num)
    if radio.get('expected_id') is not None and number != int(radio['expected_id']):
        raise AssertionError('Unexpected local radio identity')
    if radio.get('expected_short_name'):
        user = interface.nodesByNum.get(number, {}).get('user', {})
        if str(user.get('shortName', '')).casefold() != radio['expected_short_name'].casefold():
            raise AssertionError('Unexpected local radio short name')
    return number


def check_case(first, second):
    """Exercise shared or independent leases and both release orders without forwarding."""
    if first['physical'] == second['physical'] and endpoint(first['selection']) != endpoint(second['selection']):
        return dict(bridge=first['name'], chat=second['name'], skipped='same radio through different transports')
    loop = asyncio.new_event_loop()
    chat = RadioChat()
    bitchat = (ROOT / 'bridge.py').is_file()
    if bitchat:
        from bridge import MeshtasticHandler
        selection = first['selection']
        radio = MeshtasticHandler(loop, dict(selection, kind='tcp' if selection['kind'] == 'wifi' else selection['kind'],
                                               target=selection.get('target') or selection.get('address')))
        radio.private_required = True
    else:
        from radio_client import RadioClient
        radio = RadioClient(lambda packet: None)
    started = time.monotonic()
    try:
        if bitchat:
            if not radio._try_connect():
                raise ConnectionError('Bridge adapter unavailable')
        else:
            selection = first['selection']
            radio.connect(dict(selection, kind='wifi' if selection['kind'] == 'tcp' else selection['kind'],
                               address=selection.get('address') or selection.get('target')))
        raw = radio.interface
        local = verify_identity(raw, first)
        state = chat.connect(second['selection'])
        remote = verify_identity(chat.interface, second)
        shared = endpoint(first['selection']) == endpoint(second['selection'])
        assert (raw is chat.interface) == shared, 'Incorrect connection ownership'
        assert shared or local != remote, 'Different endpoints reached the same physical radio'
        raw.sendHeartbeat()
        assert chat.poll()['connected']
        chat.disconnect()
        assert raw.isConnected.is_set() and not raw._wantExit, 'Chat release closed bridge connection'
        chat.connect(second['selection'])
        if bitchat:
            radio.stop()
        else:
            radio.close_transport()
        assert chat.poll()['connected'], 'Bridge release closed retained chat connection'
        return dict(bridge=first['name'], chat=second['name'], passed=True, shared=shared,
                    seconds=round(time.monotonic() - started, 2), mesh_text_sent=False)
    finally:
        if bitchat:
            radio.stop()
        else:
            radio.close()
        chat.close()
        loop.close()
        assert not active_selections(), 'A connection lease remained open'
        assert not any(worker.name in ('BLEClient', 'BLEReceive') for worker in threading.enumerate()), 'A BLE worker remained open'


def main():
    """Test every supported pair from an operator-supplied private hardware inventory."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('inventory', type=Path, help='JSON list; keep actual endpoints outside source control')
    args = parser.parse_args()
    radios = json.loads(args.inventory.read_text(encoding='utf-8-sig'))
    validate(radios)
    faulthandler.dump_traceback_later(180, exit=True)
    failures = 0
    for first in radios:
        for second in radios:
            try:
                record = check_case(first, second)
            except Exception as error:
                failures += 1
                record = dict(bridge=first['name'], chat=second['name'], passed=False, error=type(error).__name__,
                              frames=[f'{Path(frame.filename).name}:{frame.lineno}:{frame.name}'
                                      for frame in traceback.extract_tb(error.__traceback__)[-8:]])
            print(json.dumps(record), flush=True)
            faulthandler.cancel_dump_traceback_later()
            faulthandler.dump_traceback_later(180, exit=True)
    faulthandler.cancel_dump_traceback_later()
    return 1 if failures else 0


if __name__ == '__main__':
    raise SystemExit(main())
