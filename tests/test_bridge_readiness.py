"""Mode-aware startup requirements preserve PRIMARY zero and independent route selections."""
import unittest
from bridge_readiness import missing_requirements


class ReadinessTests(unittest.TestCase):
    """Exercise permitted zero, absent values and inactive-mode independence."""
    def test_public_primary_zero_and_secondary_need_no_private_participant(self):
        """A selected public route must not inherit private recipient/contact requirements."""
        for network, source in (('Briar','forum-id'),('Bitchat','public')):
            for channel in (0, 1, 7):
                self.assertEqual(missing_requirements(network, radio=True, connected=True,
                    public=True, public_source=source, available_sources=[source],
                    channel=channel, available_channels=[0,1,7]), ())

    def test_absent_channel_and_forum_have_distinct_reasons(self):
        """A generic combined error must not claim that both selected fields are missing."""
        value=dict(radio=True, public=True, public_source='forum', available_sources=['forum'],
                   channel=0, available_channels=[0])
        self.assertEqual(missing_requirements('Briar', **dict(value,channel=None)), ('Select a Meshtastic channel',))
        self.assertEqual(missing_requirements('Briar', **dict(value,public_source='')), ('Select a Briar forum',))
        for invalid in (False,-1,8,'0'):
            self.assertIn('Select a Meshtastic channel', missing_requirements('Briar',**dict(value,channel=invalid)))

    def test_private_mode_does_not_require_forum_or_channel(self):
        """The existing private route remains independent of public controls."""
        for network in ('Briar','Bitchat'):
            self.assertEqual(missing_requirements(network, radio=True, private=True, public=True,
                source=True, confirmed=True, recipient=20, local=10, key=True), ())

    def test_all_missing_conditions_and_changed_identity_are_reported(self):
        """A partial configuration must lose only the conditions actually satisfied."""
        missing=missing_requirements('Briar',client=False,private=True,public=True)
        self.assertEqual(len(missing),6)
        value=dict(radio=True,private=True,source=True,recipient=20,local=10)
        self.assertEqual(missing_requirements('Briar',**dict(value,key=False)), ('Selected recipient has no PKI key',))
        self.assertEqual(missing_requirements('Briar',**dict(value,recipient=10)), ('Select a remote Meshtastic recipient',))
