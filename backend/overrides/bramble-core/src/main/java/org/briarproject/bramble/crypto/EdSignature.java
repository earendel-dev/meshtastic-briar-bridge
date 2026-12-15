package org.briarproject.bramble.crypto;

import org.bouncycastle.crypto.params.Ed25519PrivateKeyParameters;
import org.bouncycastle.crypto.params.Ed25519PublicKeyParameters;
import org.bouncycastle.crypto.signers.Ed25519Signer;
import org.briarproject.bramble.api.crypto.PrivateKey;
import org.briarproject.bramble.api.crypto.PublicKey;
import org.briarproject.nullsafety.NotNullByDefault;

import static org.briarproject.bramble.api.crypto.CryptoConstants.KEY_TYPE_SIGNATURE;

/** Use one Ed25519 implementation while preserving Briar's raw keys and wire signatures. */
@NotNullByDefault
class EdSignature implements Signature {

    private final Ed25519Signer signer = new Ed25519Signer();

    @Override
    public void initSign(PrivateKey key) {
        if (!key.getKeyType().equals(KEY_TYPE_SIGNATURE))
            throw new IllegalArgumentException();
        signer.init(true, new Ed25519PrivateKeyParameters(key.getEncoded(), 0));
    }

    @Override
    public void initVerify(PublicKey key) {
        if (!key.getKeyType().equals(KEY_TYPE_SIGNATURE))
            throw new IllegalArgumentException();
        signer.init(false, new Ed25519PublicKeyParameters(key.getEncoded(), 0));
    }

    @Override
    public void update(byte value) {
        signer.update(value);
    }

    @Override
    public void update(byte[] value) {
        signer.update(value, 0, value.length);
    }

    @Override
    public void update(byte[] value, int offset, int length) {
        signer.update(value, offset, length);
    }

    @Override
    public byte[] sign() {
        return signer.generateSignature();
    }

    @Override
    public boolean verify(byte[] signature) {
        return signer.verifySignature(signature);
    }
}
