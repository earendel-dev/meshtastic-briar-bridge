"""Versioned password envelope using Argon2id and AES-256-GCM.

DPAPI wrapping and atomic file replacement belong to secure_config. The
password-derived key wraps a random profile key; history uses that profile key
and contains no independently password-unlockable copy of it.
"""
from dataclasses import dataclass, field
import hashlib
import secrets

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.argon2 import Argon2id

PASSWORD_MAGIC = b'MESHBRIARBRIDGE-CONFIG\x00\x02'
DATA_MAGIC = b'MESHBRIARBRIDGE-DATA\x00\x02'
ENVELOPE_SIZE = 16 + 12 + 48


def derive(password, salt):
    """Derive the password wrapping key with the configured Argon2id parameters."""
    encoded = password.encode('utf-8') if isinstance(password, str) else bytes(password)
    if not 1 <= len(encoded) <= 1024:
        raise ValueError('Invalid password length')
    return Argon2id(salt=salt, length=32, iterations=3, lanes=4,
                   memory_cost=64 * 1024).derive(encoded)


@dataclass
class ProfileCipher:
    key: bytearray = field(repr=False)
    envelope: bytes = field(repr=False)

    @classmethod
    def create(cls, password, key=None):
        """Create an authenticated password envelope around a random profile key."""
        if not isinstance(password, str) or len(password.strip()) < 12:
            raise ValueError('Use at least 12 characters')
        master = bytes(key) if key is not None else secrets.token_bytes(32)
        salt, nonce = secrets.token_bytes(16), secrets.token_bytes(12)
        wrapped = AESGCM(derive(password, salt)).encrypt(nonce, master, PASSWORD_MAGIC + salt)
        return cls(bytearray(master), salt + nonce + wrapped)

    @classmethod
    def unlock(cls, blob, password):
        """Authenticate the password and unwrap the protected profile key."""
        if len(blob) < ENVELOPE_SIZE + 12 + 16:
            raise ValueError('Invalid password profile')
        envelope = blob[:ENVELOPE_SIZE]
        salt, nonce, wrapped = envelope[:16], envelope[16:28], envelope[28:]
        master = AESGCM(derive(password, salt)).decrypt(nonce, wrapped, PASSWORD_MAGIC + salt)
        context = cls(bytearray(master), envelope)
        try:
            plaintext = context.decrypt(blob, profile=True)
        except Exception:
            context.close()
            raise
        return context, plaintext

    def encrypt(self, plaintext, *, profile):
        """Encrypt profile bytes with AES-256-GCM and a fresh nonce."""
        nonce = secrets.token_bytes(12)
        aad = PASSWORD_MAGIC + hashlib.sha256(self.envelope).digest() if profile else DATA_MAGIC
        ciphertext = AESGCM(bytes(self.key)).encrypt(nonce, plaintext, aad)
        return (self.envelope if profile else b'') + nonce + ciphertext

    def decrypt(self, blob, *, profile):
        """Authenticate the stored AES-256-GCM payload before returning plaintext."""
        if profile:
            if blob[:ENVELOPE_SIZE] != self.envelope:
                raise InvalidTag()
            blob = blob[ENVELOPE_SIZE:]
        if len(blob) < 28:
            raise ValueError('Invalid encrypted data')
        aad = PASSWORD_MAGIC + hashlib.sha256(self.envelope).digest() if profile else DATA_MAGIC
        return AESGCM(bytes(self.key)).decrypt(blob[:12], blob[12:], aad)

    def close(self):
        """Discard mutable profile-key material held by this context."""
        self.key[:] = b'\x00' * len(self.key)
