"""Exercise PRIMARY 0, a bridge-created forum, two verified peers and contact recovery without RF."""
import asyncio
import hashlib
import json
from pathlib import Path
import secrets
import sys

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from app_profile import AppProfile
from briar_backend import BriarBackend
from bridge_engine import BridgeEngine
from remote_contacts import RemoteContactError
from check_native_nearby import until
from check_native_routes import pair, RadioSink


class PrimarySink(RadioSink):
    """Retain the actual engine handoff while replacing physical radio transmission."""
    def snapshot(self):
        """Expose both primary zero and a secondary channel as real available choices."""
        return dict(connected=True,radio_id=10,nodes=[dict(id=20,key='fixture-key')],
            channels=[dict(index=index,name=name,fingerprint=hashlib.sha256(name.encode()).hexdigest())
                for index,name in ((0,'Primary'),(1,'Secondary'))])

    def send_public(self,scope,text,guard):
        """Reject any accidental loss or replacement of the selected zero index."""
        assert guard() and scope[1:3]==(10,0)
        self.public_sent.append(text)


async def stop_pair(first,second,left,right):
    """Retire exactly the two diagnostic sessions before another mutual scan."""
    await asyncio.gather(first.request('POST','bridge/nearby/stop',dict(session=left['session'])),
        second.request('POST','bridge/nearby/stop',dict(session=right['session'])))


async def main():
    """Keep all accounts disposable, Tor/Bluetooth off, and radio handoffs inert."""
    scope=ROOT/'work'/('stabilization-'+secrets.token_hex(5))
    backends=[BriarBackend(ROOT,scope/name) for name in ('bridge','peer-a','peer-b')]
    first,second,third=backends
    profile=AppProfile(scope/'profile');profile.load()
    engine=None
    try:
        states=await asyncio.gather(*(backend.start('Isolated '+str(i),secrets.token_urlsafe(40),
            lan=True,bluetooth=False,internet=False) for i,backend in enumerate(backends)))
        await asyncio.gather(*(until(lambda backend=backend:backend.request('GET','bridge/status'),
            lambda row:row['lan']=='ACTIVE') for backend in backends))
        await pair(first,second)
        await pair(first,third)
        contacts=await first.request('GET','contacts')
        assert len(contacts)==2 and all(row['verified'] for row in contacts)
        contact_a=next(row for row in contacts if row['author']['id']==states[1]['authorId'])
        contact_b=next(row for row in contacts if row['author']['id']==states[2]['authorId'])
        reverse_a=(await second.request('GET','contacts'))[0]
        reverse_b=(await third.request('GET','contacts'))[0]
        for backend,contact,text in ((second,reverse_a,'First native peer ready'),(third,reverse_b,'Second native peer ready')):
            await backend.send_private(contact,text)
        await until(lambda:first.read_private(contact_a),lambda rows:any(row['text']=='First native peer ready' for row in rows))
        await until(lambda:first.read_private(contact_b),lambda rows:any(row['text']=='Second native peer ready' for row in rows))
        forum=await first.request('POST','forums',dict(name='Bridge-created stabilization forum'))
        for backend,contact,reverse in ((second,contact_a,reverse_a),(third,contact_b,reverse_b)):
            await first.request('POST','bridge/forum/invite',dict(groupId=forum['id'],contactId=contact['contactId']))
            invitations=await until(lambda backend=backend:backend.request('GET','bridge/forum/invitations'),bool)
            invitation=next(row for row in invitations if row['id']==forum['id'])
            await backend.request('POST','bridge/forum/respond',dict(groupId=invitation['id'],contactId=reverse['contactId'],accept=True))
            await until(lambda backend=backend:backend.request('GET','forums'),lambda rows:any(row['id']==forum['id'] for row in rows))
        print(json.dumps(dict(phase='three_native_accounts_and_shared_forum_ready')),flush=True)
        engine=BridgeEngine(ROOT,profile,lambda event:None,lambda *event:None)
        engine.backend=first;engine.status=states[0];engine.contacts=contacts
        engine.radio=PrimarySink()
        engine.sources=dict(forum=await first.request('GET','forums'))
        public=dict(enabled=True,source=forum['id'],channel=0,direction='both',mode='automatic',interval=60)
        args=[contact_a['author']['id'],20,'both','automatic',60,'fixture-key']
        await engine.configure_modes(True,public,args,True)
        await engine._collect_public()
        assert not engine.radio.public_sent
        for backend,text in ((second,'First verified forum participant'),(third,'Second verified forum participant')):
            post=await backend.request('POST','bridge/forum/posts',dict(groupId=forum['id'],text=text))
            await until(lambda:first.read_channel('forum',forum['id']),lambda rows:any(row['id']==post['id'] for row in rows))
            await engine._collect_public()
            await engine.public_bridge.tick()
        async def public_count():
            """Wait for the production fifteen-second public pacing boundary."""
            await engine.public_bridge.tick()
            return len(engine.radio.public_sent)
        await until(public_count, lambda count:count==2, seconds=30)
        assert engine.public_bridge.scope[2]==0 and engine.active
        engine._radio_packet(dict(id=17,to=0xffffffff,channel=0,decoded=dict(portnum=1,text='Primary channel native reply'),**{'from':20}))
        await engine.public_bridge.tick()
        for backend in (second,third):
            await until(lambda backend=backend:backend.read_channel('forum',forum['id']),
                lambda rows:any('Primary channel native reply' in row['text'] for row in rows))
        await engine._collect()
        await second.send_private(reverse_a,'Selected private route participant')
        await until(lambda:first.read_private(contact_a),lambda rows:any(row['text']=='Selected private route participant' for row in rows))
        await engine._collect();await engine._drain()
        assert any('Selected private route participant' in row[-1] for row in engine.radio.sent)
        book=await first.request('GET','bridge/contacts')
        preserved=next(row for row in book if row['key']==contact_b['author']['id'])
        await first.request('POST','bridge/contacts/note',dict(contactId=preserved['contactId'],key=preserved['key'],note='Unrelated retained note'))
        reverse_book=(await second.request('GET','bridge/contacts'))[0]
        await second.request('POST','bridge/contacts/delete',dict(contactId=reverse_book['contactId'],key=reverse_book['key']))
        assert len(await first.request('GET','contacts'))==2
        link=await second.request('GET','contacts/add/link')
        remote_duplicate_early=False
        try:
            pending=await first.add_remote_contact(link['link'],'Existing contact')
        except RemoteContactError as error:
            assert error.code=='remote_already_contact' and error.author_id==contact_a['author']['id']
            remote_duplicate_early=True
        else:
            # A nearby contact need not expose the remote-link handshake key before authentication.
            await first.request('DELETE','contacts/add/pending',dict(pendingContactId=pending['pendingContactId']))
        left,right=await asyncio.gather(first.request('POST','bridge/nearby/start',{}),second.request('POST','bridge/nearby/start',{}))
        await asyncio.gather(first.request('POST','bridge/nearby/scan',dict(session=left['session'],payload=right['payload'])),
            second.request('POST','bridge/nearby/scan',dict(session=right['session'],payload=left['payload'])))
        duplicate=await until(lambda:first.request('GET','bridge/nearby'),lambda row:row['state']=='contact_exists')
        assert duplicate['error']=='CONTACT_EXISTS' and duplicate['contactAuthor']==contact_a['author']['id']
        await stop_pair(first,second,left,right)
        current=await first.request('GET','bridge/contacts')
        target=next(row for row in current if row['key']==duplicate['contactAuthor'])
        await engine.delete_contact(target)
        # This diagnostic owns both sides; the product never removes a remote phone contact.
        for row in await second.request('GET','bridge/contacts'):
            await second.request('POST','bridge/contacts/delete',dict(contactId=row['contactId'],key=row['key']))
        await pair(first,second)
        restored=await first.request('GET','contacts')
        assert len(restored)==2 and all(row['verified'] for row in restored)
        unchanged=next(row for row in await first.request('GET','bridge/contacts') if row['key']==preserved['key'])
        assert unchanged['contactId']==preserved['contactId'] and unchanged['note']=='Unrelated retained note'
        assert (await first.request('GET','bridge/status'))['authorId']==states[0]['authorId']
        assert any(row['id']==forum['id'] for row in await first.request('GET','forums'))
        print(json.dumps(dict(native_accounts=3,verified_counterparties=2,bridge_created_forum=True,
            primary_zero_both_public_legs=True,independent_private_route=True,remote_deletion_not_inferred=True,
            remote_duplicate_identified_before_auth=remote_duplicate_early,nearby_duplicate_identity=True,mutual_readd=True,
            unrelated_contact_note_forum_identity_preserved=True,physical_radio=False,physical_phones=False)),flush=True)
    finally:
        if engine:
            await engine.close()
        await asyncio.gather(*(backend.stop() for backend in backends))
        profile.close()


if __name__=='__main__':
    asyncio.run(main())
