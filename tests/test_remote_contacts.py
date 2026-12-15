"""Check real form callbacks and bounded native error handling without external contact requests."""
import os
os.environ['QT_QPA_PLATFORM'] = 'offscreen'
import base64
import gzip
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
from PySide6.QtWidgets import QApplication
from briar_backend import BackendError, BriarBackend
from gui.remote_contact_dialog import RemoteContactDialog
from remote_contacts import RemoteContactError

LINK = 'briar://' + base64.b32encode(b'\x00' + bytes(range(1, 33))).decode().lower().rstrip('=')
OWN = 'briar://' + base64.b32encode(b'\x00' + bytes(range(2, 34))).decode().lower().rstrip('=')


class RemoteContactFormTests(unittest.TestCase):
    """Exercise actual Qt form validation and asynchronous completion ownership."""

    @classmethod
    def setUpClass(cls):
        """Keep an offscreen Qt application alive for all form tests."""
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        """Open a form with independent native-response and submit observation."""
        self.dialog = RemoteContactDialog(own_link=OWN)
        self.submitted = []
        self.dialog.submitted.connect(lambda *values: self.submitted.append(values))
        self.dialog.show()
        self.app.processEvents()

    def tearDown(self):
        """Close the form after processing each owned response."""
        self.dialog.close()
        self.app.processEvents()

    def test_invalid_fields_and_multibyte_alias_do_not_submit(self):
        """Enforce the native 50-byte alias limit rather than a character-count approximation."""
        for link in ('', 'briar://bad', LINK + '/extra', 'https://example.org', LINK + '\x00'):
            self.dialog.link.setText(link)
            self.dialog.add.click()
        self.dialog.link.setText(LINK)
        for alias in ('', ' ', '🙂' * 13, 'x\x00y'):
            self.dialog.alias.setText(alias)
            self.dialog.add.click()
        self.assertEqual(self.submitted, [])
        self.dialog.alias.setText('🙂' * 12)
        self.assertTrue(self.dialog.add.isEnabled())

    def test_failure_retains_both_fields_and_allows_one_retry(self):
        """A failed native operation must not erase the draft or submit concurrent duplicates."""
        self.dialog.link.setText(LINK)
        self.dialog.alias.setText('Chosen alias')
        self.dialog.add.click()
        self.dialog._submit()
        self.assertEqual(self.submitted, [(LINK, 'Chosen alias')])
        self.dialog.complete(None, 'operation_failed')
        self.assertEqual(self.dialog.link.text(), LINK)
        self.assertEqual(self.dialog.alias.text(), 'Chosen alias')
        self.assertTrue(self.dialog.add.isEnabled())
        self.assertTrue(self.dialog.isVisible())
        self.dialog.add.click()
        self.assertEqual(len(self.submitted), 2)

    def test_duplicate_is_explicit_and_success_waits_for_native_response(self):
        """Distinguish a retained pending request from a newly accepted contact."""
        self.dialog.link.setText(LINK)
        self.dialog.add.click()
        self.dialog.complete(dict(added=False, error='remote_already_pending'))
        self.assertIn('already waiting', self.dialog.message.text())
        self.assertEqual(self.dialog.link.text(), LINK)
        with patch.object(self.dialog, 'accept') as accepted:
            self.dialog.add.click()
            accepted.assert_not_called()
            self.dialog.complete(dict(added=True))
            accepted.assert_called_once()

    def test_duplicate_recovery_keeps_draft_and_requires_successful_deletion(self):
        """The recovery button never deletes or retries without explicit confirmed completion."""
        author = base64.b64encode(bytes(range(32))).decode()
        self.dialog.link.setText(LINK)
        self.dialog.alias.setText('Retained alias')
        requested = []
        self.dialog.replaceRequested.connect(requested.append)
        self.dialog.complete(dict(added=False, error='remote_already_contact', author_id=author))
        self.dialog.recover.click()
        self.assertEqual(requested, [author])
        self.assertEqual(self.submitted, [])
        self.dialog.recovery_complete(False, 'cancelled')
        self.assertEqual(self.dialog.alias.text(), 'Retained alias')
        self.dialog.recover.click()
        self.dialog.recovery_complete(True)
        self.assertEqual(self.submitted, [(LINK, 'Retained alias')])

    def test_editing_link_revokes_the_previous_duplicate_identity(self):
        """A duplicate proven for one link must not authorize deletion after the draft changes."""
        author = base64.b64encode(bytes(range(32))).decode()
        self.dialog.link.setText(LINK)
        self.dialog.complete(dict(added=False, error='remote_already_contact', author_id=author))
        self.assertTrue(self.dialog.recover.isVisible())
        self.dialog.link.setText(OWN)
        self.assertFalse(self.dialog.recover.isVisible())
        self.assertEqual(self.dialog._duplicate_author, '')

    def test_own_link_is_rejected_and_closed_dialog_ignores_late_completion(self):
        """Do not create a self contact or reopen a cancelled form on a late result."""
        self.dialog.link.setText(OWN)
        self.assertFalse(self.dialog.add.isEnabled())
        self.assertIn('your own', self.dialog.message.text())
        self.dialog.link.setText(LINK)
        self.dialog.add.click()
        self.dialog.hide()
        with patch.object(self.dialog, 'accept') as accepted:
            self.dialog.complete(dict(added=True))
            accepted.assert_not_called()


class RemoteContactBackendTests(unittest.IsolatedAsyncioTestCase):
    """Use actual HTTP response parsing so native reasons remain safe and actionable."""

    async def asyncSetUp(self):
        """Install only a loopback HTTP boundary; leave native processes and the internet untouched."""
        self.requests = []
        self.status, self.body = 200, dict(id='opaque-test-pending-id')
        self.backend = BriarBackend(Path(__file__).resolve().parents[1], Path('unused-test-account'))
        self.backend.process = SimpleNamespace(returncode=None)

        def respond(request):
            """Return the current fixture body while recording exact protocol destinations."""
            self.requests.append(request)
            if request.method == 'GET':
                return httpx.Response(200, json=dict(link=OWN))
            return httpx.Response(self.status, json=self.body)

        self.backend.client = httpx.AsyncClient(base_url='http://127.0.0.1/', transport=httpx.MockTransport(respond))

    async def asyncTearDown(self):
        """Close the inert HTTP client after every failure path."""
        await self.backend.client.aclose()

    async def test_valid_link_and_name_reach_the_pending_endpoint(self):
        """Normalization preserves the contact key and strips only outer whitespace."""
        result = await self.backend.add_remote_contact(' ' + LINK.upper() + ' ', ' Local name ')
        self.assertEqual(result, self.body)
        import json
        self.assertEqual(json.loads(self.requests[-1].content), dict(link=LINK, alias='Local name'))

    async def test_known_native_rejections_remain_specific_without_peer_details(self):
        """Surface only fixed reasons, excluding native alias, author and identifier fields."""
        self.status = 403
        for native, code in (('PENDING_EXISTS', 'remote_already_pending'), ('CONTACT_EXISTS', 'remote_already_contact'),
                             ('INVALID_LINK', 'remote_invalid_link'), ('INVALID_PUBLIC_KEY', 'remote_invalid_link')):
            self.body = dict(error=native, remoteAuthorName='private-peer-value')
            with self.assertRaises(RemoteContactError) as caught:
                await self.backend.add_remote_contact(LINK, 'Alias')
            self.assertEqual(str(caught.exception), code)
            self.assertNotIn('private-peer-value', str(caught.exception))

    async def test_malformed_oversized_or_unknown_native_errors_stay_generic(self):
        """Do not expose arbitrary server data or accept unbounded error metadata."""
        self.status = 400
        for body in (dict(error='arbitrary-peer-text'), dict(error={}), ['native-error'],
                     dict(error='CONTACT_EXISTS', extra='x' * 5000)):
            self.body = body
            with self.assertRaises(RemoteContactError) as caught:
                await self.backend.add_remote_contact(LINK, 'Alias')
            self.assertEqual(str(caught.exception), 'remote_request_failed')

    async def test_duplicate_identity_is_bounded_and_never_part_of_error_text(self):
        """Authenticated native metadata identifies only the duplicate and stays out of diagnostics."""
        author = base64.b64encode(bytes(range(32))).decode()
        self.status = 403
        self.body = dict(error='CONTACT_EXISTS', remoteAuthorId=author)
        with self.assertRaises(RemoteContactError) as caught:
            await self.backend.add_remote_contact(LINK, 'Alias')
        self.assertEqual(caught.exception.author_id, author)
        self.assertNotIn(author, str(caught.exception))
        self.body['remoteAuthorId'] = 'arbitrary-untrusted-value'
        with self.assertRaises(RemoteContactError) as caught:
            await self.backend.add_remote_contact(LINK, 'Alias')
        self.assertEqual(caught.exception.author_id, '')

    async def test_invalid_and_self_links_do_not_create_a_pending_contact(self):
        """Keep invalid user input outside native mutation and reject the actual account link."""
        for link, alias in ((LINK, ''), (LINK, '🙂' * 13), ('briar://bad', 'Alias'), (OWN, 'Alias')):
            with self.assertRaises(RemoteContactError):
                await self.backend.add_remote_contact(link, alias)
        self.assertFalse(any(request.method == 'POST' for request in self.requests))

    async def test_worker_keeps_domain_reasons_instead_of_a_generic_failure(self):
        """Exercise the actual worker dispatch used by the window rather than a fixture response."""
        from gui.worker import EngineWorker
        worker = EngineWorker(Path(__file__).resolve().parents[1], SimpleNamespace())
        worker.engine = SimpleNamespace(backend=self.backend)
        self.status, self.body = 403, dict(error='PENDING_EXISTS', pendingContactAlias='private-peer-value')
        result = await worker._dispatch('add_remote_contact', (LINK, 'Alias'))
        self.assertEqual(result, dict(added=False, error='remote_already_pending'))
        self.assertNotIn('private-peer-value', worker.export_log())


class NativeIpcTests(unittest.IsolatedAsyncioTestCase):
    """Use inert HTTP and WebSocket fixtures without opening sockets or profiles."""

    def setUp(self):
        """Prepare the normal client path with an inert process lifecycle."""
        self.backend = BriarBackend(Path(__file__).resolve().parents[1], Path('unused-test-account'))
        self.backend.process = SimpleNamespace(returncode=None)

    async def read(self, response):
        """Return the specified response through the normal owned HTTP reader."""
        def respond(request):
            """Require identity encoding on the local HTTP boundary."""
            self.assertEqual(request.headers['Accept-Encoding'], 'identity')
            return response

        async with httpx.AsyncClient(base_url='http://127.0.0.1/v1/',
                                    transport=httpx.MockTransport(respond)) as client:
            self.backend.client = client
            return await self.backend.request('GET', 'bridge/status')

    async def test_owned_http_returns_normal_json(self):
        """Plain native JSON remains unchanged for the caller."""
        self.assertEqual(await self.read(httpx.Response(200, json={'protocol': 1})), {'protocol': 1})

    async def test_owned_http_requires_uncompressed_response(self):
        """A compressed response is outside the local API contract."""
        data = gzip.compress(b'{"protocol":1}')
        response = httpx.Response(200, content=data, headers={'Content-Encoding': 'gzip'})
        with self.assertRaisesRegex(BackendError, '^local_api_response_encoding$'):
            await self.read(response)

    async def test_owned_http_bounds_and_normalizes_decode_errors(self):
        """A failed decoder or excess bytes returns a fixed local API error."""
        with patch('briar_backend.MAX_RESPONSE', 12):
            response = httpx.Response(200, json={'status': 'ready'})
            with self.assertRaisesRegex(BackendError, '^local_api_response_too_large$'):
                await self.read(response)
        with patch('briar_backend.json.loads', side_effect=RecursionError('fixture decoder error')):
            response = httpx.Response(200, content=b'{"status":"ready"}')
            with self.assertRaisesRegex(BackendError, '^local_api_request_failed$'):
                await self.read(response)

    async def test_event_stream_authenticates_and_validates_shape(self):
        """Pass through a typed event and close cleanly when a row cannot be consumed."""
        self.backend.client = SimpleNamespace(base_url=SimpleNamespace(port=18001))
        self.backend._token = 'owned-test-credential'
        valid = '{"type":"event","name":"ContactAddedEvent","data":{}}'
        for invalid in (b'{}', '{"type":"event","name":"ContactAddedEvent","data":null}', '{'):
            with self.subTest(invalid=invalid):
                connection = MagicMock()
                connection.__aenter__.return_value = connection
                connection.__aiter__.return_value = [valid, invalid]
                connection.send = AsyncMock()
                with patch('websockets.asyncio.client.connect', return_value=connection):
                    stream = self.backend.events()
                    self.assertEqual((await anext(stream))['name'], 'ContactAddedEvent')
                    with self.assertRaisesRegex(BackendError, '^invalid_native_event$'):
                        await anext(stream)
                connection.send.assert_awaited_once_with(self.backend._token)
                connection.__aexit__.assert_awaited_once()
