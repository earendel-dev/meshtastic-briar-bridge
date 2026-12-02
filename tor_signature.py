"""Verify Tor archives against a pinned OpenPGP authority before extraction.

PGPy supplies OpenPGP parsing and primitive verification. This module separately
enforces the management checks its generic verifier does not implement: issuer
pinning, authorized signing-subkey binding, signing flags, expiry, revocation
presence, strong hashes and a verified primary self-certification.
"""
from datetime import datetime, timedelta, timezone
from pathlib import Path
import sys
import pgpy
from pgpy.constants import HashAlgorithm, KeyFlags, SignatureType, PubKeyAlgorithm
from cryptography.hazmat.primitives import hashes

FINGERPRINT = 'EF6E286DDA85EA2A4BA7DE684E2C6E8793298290'
STRONG_HASHES = {HashAlgorithm.SHA256, HashAlgorithm.SHA384, HashAlgorithm.SHA512}


def _crypto_verify(key, subject, signature):
    """Use PGpy's pinned packet API and cryptography's RSA implementation.

    Management policy is enforced below rather than delegated to PGpy's
    incomplete generic verifier. This also permits valid historical installed
    packages to keep working after their signing subkey expires.
    """
    if (key.key_algorithm not in (PubKeyAlgorithm.RSAEncryptOrSign, PubKeyAlgorithm.RSASign)
            or signature.hash_algorithm not in STRONG_HASHES):
        return False
    return key._key.verify(signature.hashdata(subject), signature.__sig__,
                           getattr(hashes, signature.hash_algorithm.name)()) is True


def _binding_valid(primary, subkey, signature, now, valid_at):
    """Authenticate an unexpired signing authorization from the pinned key."""
    if (signature.type != SignatureType.Subkey_Binding or signature.signer != primary.fingerprint.keyid
            or signature.hash_algorithm not in STRONG_HASHES or KeyFlags.Sign not in signature.key_flags
            or signature.expires_at is not None and signature.expires_at <= valid_at
            or signature.created > now + timedelta(days=1)):
        return False
    if signature.key_expiration and subkey.created + signature.key_expiration <= valid_at:
        return False
    return _crypto_verify(primary, subkey, signature)


def verify_archive(payload, detached, public_key=None, *, historical=False):
    """Return the authenticated package-signing time or reject the archive."""
    if not 0 < len(payload) <= 64 * 1024 * 1024 or len(detached) > 16384:
        raise ValueError('Tor signature input exceeds its bound')
    if public_key is None:
        root = Path(sys._MEIPASS) if getattr(sys, 'frozen', False) else Path(__file__).resolve().parent
        public_key = (root / 'data/tor_signing_key.asc').read_bytes()
    if len(public_key) > 256 * 1024:
        raise ValueError('Tor signing key exceeds its bound')
    now = datetime.now(timezone.utc)
    try:
        primary, _ = pgpy.PGPKey.from_blob(public_key)
        signature = pgpy.PGPSignature.from_blob(detached)
        if str(primary.fingerprint) != FINGERPRINT or not primary.is_public or primary.key_size < 3072:
            raise ValueError('Unrecognized Tor signing authority')
        if len(primary.subkeys) > 64 or len(primary.userids) > 16:
            raise ValueError('Tor signing key exceeds its structural bound')
        valid_at = signature.created if historical else now
        if list(primary.revocation_signatures):
            raise ValueError('Tor signing authority is revoked')
        if (signature.type != SignatureType.BinaryDocument or signature.hash_algorithm not in STRONG_HASHES
                or signature.expires_at is not None and signature.expires_at <= valid_at
                or signature.created > now + timedelta(days=1)):
            raise ValueError('Unsupported or expired Tor package signature')
        if not any(sig.signer == primary.fingerprint.keyid and sig.hash_algorithm in STRONG_HASHES
                   and (sig.expires_at is None or sig.expires_at > valid_at)
                   and sig.created <= now + timedelta(days=1)
                   and (not sig.key_expiration or primary.created + sig.key_expiration > valid_at)
                   and _crypto_verify(primary, uid, sig)
                   for uid in primary.userids for sig in [uid.selfsig] if sig is not None):
            raise ValueError('Tor primary key has no valid self-certification')
        signer = primary if signature.signer == primary.fingerprint.keyid else primary.subkeys.get(signature.signer)
        if signer is None or signer.key_size < 3072 or list(signer.revocation_signatures) or signature.created < signer.created:
            raise ValueError('Tor package signer is not authorized')
        if signer is not primary:
            if not any(_binding_valid(primary, signer, item, now, valid_at) for item in signer._signatures):
                raise ValueError('Tor signing subkey has no valid authorization')
        if not _crypto_verify(signer, payload, signature):
            raise ValueError('Tor package signature does not match')
        return signature.created
    except (TypeError, AttributeError, KeyError, pgpy.errors.PGPError) as error:
        raise ValueError('Tor package signature could not be verified') from error
