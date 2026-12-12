"""Diagnostic boundaries preserve useful startup causes without exposing arbitrary data."""
import unittest
from bridge_diagnostics import context, safe_context, startup_failure


class DiagnosticTests(unittest.TestCase):
    """Exercise actual privacy and failure-classification behavior."""

    def test_context_masks_identity_and_keeps_primary_zero(self):
        """Correlate selections while excluding raw names, endpoints and bodies."""
        data = context(private=True, public=True, channel=0, source='private-forum',
            recipient='private-recipient', radio='private-endpoint', channel_name='private-channel',
            missing=('Select a Meshtastic recipient',))
        self.assertEqual(safe_context(data), data)
        self.assertEqual(data['channel'], 0)
        self.assertNotIn('private-', str(data))

    def test_untrusted_dynamic_fields_cannot_enter_journal(self):
        """Reject raw identities, message-like reasons and unknown fields at the boundary."""
        data = safe_context(dict(source='raw contact', recipient='raw identity',
            missing=['message body'], channel=True, private_on='true', secret='raw key'))
        self.assertEqual(data, {})
        self.assertEqual(safe_context(None), {})
        self.assertEqual(safe_context({'missing': [None]}), {})

    def test_startup_errors_have_fixed_actionable_causes(self):
        """Actual known failures remain distinct and unknown exceptions reveal no body."""
        self.assertIn('save bridge settings', startup_failure(PermissionError('private path')))
        self.assertIn('timed out', startup_failure(TimeoutError('private address')))
        self.assertEqual(startup_failure(ConnectionError('private address')), 'Radio is not connected')
        self.assertIn('integrity', startup_failure(RuntimeError('backend_integrity_failed')))
        self.assertNotIn('secret body', startup_failure(RuntimeError('secret body')))
