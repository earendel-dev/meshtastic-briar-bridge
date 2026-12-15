package org.briarproject.bramble.plugin.tor;

import java.util.Arrays;

import org.bouncycastle.crypto.digests.SHA512Digest;
import org.bouncycastle.crypto.params.Ed25519PrivateKeyParameters;
import org.bouncycastle.util.encoders.Base64;
import org.briarproject.bramble.api.crypto.CryptoComponent;

import static org.briarproject.bramble.util.StringUtils.US_ASCII;

/** Derive the same v3 onion keys without retaining the obsolete EdDSA provider. */
class TorRendezvousCryptoImpl implements TorRendezvousCrypto {

    private final CryptoComponent crypto;

    TorRendezvousCryptoImpl(CryptoComponent crypto) {
        this.crypto = crypto;
    }

    @Override
    public String getOnion(byte[] seed) {
        Ed25519PrivateKeyParameters key = new Ed25519PrivateKeyParameters(seed, 0);
        return crypto.encodeOnion(key.generatePublicKey().getEncoded());
    }

    @Override
    public String getPrivateKeyBlob(byte[] seed) {
        if (seed.length != Ed25519PrivateKeyParameters.KEY_SIZE)
            throw new IllegalArgumentException("Invalid rendezvous seed");
        SHA512Digest digest = new SHA512Digest();
        byte[] expanded = new byte[digest.getDigestSize()];
        digest.update(seed, 0, seed.length);
        digest.doFinal(expanded, 0);
        expanded[0] &= (byte) 248;
        expanded[31] &= 63;
        expanded[31] |= 64;
        try {
            return "ED25519-V3:" + new String(Base64.encode(expanded), US_ASCII);
        } finally {
            Arrays.fill(expanded, (byte) 0);
        }
    }
}
