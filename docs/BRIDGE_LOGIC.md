# Private bridge contract

Exactly one authenticated Briar contact maps to one remote Meshtastic PKI recipient. Administrator private/forum/blog and Meshtastic chats remain independent. There are nine supported direction/timing combinations.

Retired forum/blog starts are rejected before SDK access. Retained group routes cannot drain. Protected profile migration removes obsolete forwarding drafts without deleting the Briar account or administrator preferences; old encrypted group namespaces are not reassigned to a private conversation.

Tests exercise preloaded forbidden-direction queues, one-shot boundaries, stop during final radio checks, radio deselection during startup, wrong senders/recipients/keys, profile migration, shared radio leases, late ACKs, blocked contacts and administrator independence. Terminal cleanup also revokes administrator sends waiting for shared SDK access.

Native acceptance uses two real Briar Core accounts over LAN with Bluetooth and Tor disabled. It exercises private forwarding both ways through an inert radio adapter and separately confirms forum/blog synchronization without forwarding those posts. No physical RF delivery is claimed.
