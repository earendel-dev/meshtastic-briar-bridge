/* SPDX-License-Identifier: GPL-3.0-or-later; adapted from Briar KeyAgreementTaskImpl. */
package org.briarproject.bramble.keyagreement;

import java.io.IOException;
import javax.inject.Inject;
import org.briarproject.bramble.api.crypto.CryptoComponent;
import org.briarproject.bramble.api.crypto.KeyAgreementCrypto;
import org.briarproject.bramble.api.crypto.KeyPair;
import org.briarproject.bramble.api.crypto.SecretKey;
import org.briarproject.bramble.api.event.EventBus;
import org.briarproject.bramble.api.keyagreement.KeyAgreementResult;
import org.briarproject.bramble.api.keyagreement.Payload;
import org.briarproject.bramble.api.keyagreement.PayloadEncoder;
import org.briarproject.bramble.api.keyagreement.event.KeyAgreementListeningEvent;
import org.briarproject.bramble.api.keyagreement.event.KeyAgreementStoppedListeningEvent;
import org.briarproject.bramble.api.plugin.PluginManager;
import org.briarproject.bramble.api.plugin.duplex.DuplexTransportConnection;
import org.briarproject.bramble.api.record.RecordReaderFactory;
import org.briarproject.bramble.api.record.RecordWriterFactory;

/** Session-bound callbacks around the unmodified official BQP connector and protocol. */
public final class BridgeKeyAgreementTask extends Thread implements
        KeyAgreementProtocol.Callbacks, KeyAgreementConnector.Callbacks {
    /** Bind every asynchronous result to its originating session rather than global UI events. */
    public interface Observer {
        /** Publish only this task's binary payload. */
        void listening(byte[] payload);
        /** Publish a fixed operation state. */
        void state(String state);
        /** Complete the official contact exchange on the task's owned connection. */
        void finished(KeyAgreementResult result);
    }
    private final CryptoComponent crypto;
    private final KeyAgreementCrypto agreement;
    private final EventBus events;
    private final PayloadEncoder encoder;
    private final KeyPair keys;
    private final KeyAgreementConnector connector;
    private Observer observer;
    private Payload local, remote;
    private boolean cancelled, stoppedListening;
    private DuplexTransportConnection connection;

    /** Retain Core's exact cryptographic dependencies and fresh per-session key pair. */
    @Inject public BridgeKeyAgreementTask(CryptoComponent crypto, KeyAgreementCrypto agreement,
            EventBus events, PayloadEncoder encoder, PluginManager plugins, ConnectionChooser chooser,
            RecordReaderFactory readers, RecordWriterFactory writers) {
        super("briar-nearby-contact");
        setDaemon(true);
        this.crypto = crypto; this.agreement = agreement; this.events = events; this.encoder = encoder;
        keys = crypto.generateAgreementKeyPair();
        connector = new KeyAgreementConnector(this, agreement, plugins, chooser, readers, writers);
    }

    /** Bind once, then encode the official binary payload expected by Android's nearby scanner. */
    public synchronized void listen(Observer value) throws IOException {
        if (observer != null || cancelled) throw new IllegalStateException();
        observer = value;
        Payload payload = connector.listen(keys);
        if (payload.getTransportDescriptors().isEmpty()) {
            connector.stopListening();
            throw new IOException("No active nearby transport");
        }
        local = payload;
        events.broadcast(new KeyAgreementListeningEvent(local));
        observer.listening(encoder.encode(local));
    }

    /** Start the official protocol once both participants have scanned their peer's payload. */
    public synchronized void connect(Payload value) {
        if (local == null || remote != null || cancelled) throw new IllegalStateException();
        remote = value;
        start();
    }

    /** Close pending listeners and any still-owned handshake stream on cancellation. */
    public synchronized void cancel() {
        cancelled = true;
        interrupt();
        stopListeners();
        dispose(connection);
        connection = null;
    }

    /** Transfer a successfully exchanged stream to Core without letting later dialog close kill it. */
    public synchronized boolean release(DuplexTransportConnection value) {
        if (cancelled || connection != value) return false;
        connection = null;
        return true;
    }

    /** Stop Core listeners and balance plugin setup-limiting events exactly once. */
    private synchronized void stopListeners() {
        connector.stopListening();
        if (local != null && !stoppedListening) {
            stoppedListening = true;
            events.broadcast(new KeyAgreementStoppedListeningEvent());
        }
    }

    /** Dispose a stream while excluding dynamic errors from native diagnostics. */
    private static void dispose(DuplexTransportConnection value) {
        if (value == null) return;
        try { value.getReader().dispose(true, false); } catch (IOException ignored) {}
        try { value.getWriter().dispose(true); } catch (IOException ignored) {}
    }

    /** Run unchanged Core BQP before delegating authenticated contact exchange to the owner. */
    @Override public void run() {
        try {
            boolean alice = local.compareTo(remote) < 0;
            KeyAgreementTransport transport = connector.connect(remote, alice);
            if (transport == null) { observer.state("failed"); return; }
            synchronized (this) {
                if (cancelled) { dispose(transport.getConnection()); return; }
                connection = transport.getConnection();
            }
            KeyAgreementProtocol protocol = new KeyAgreementProtocol(this, crypto, agreement, encoder,
                transport, remote, local, keys, alice);
            SecretKey key = protocol.perform();
            synchronized (this) { if (cancelled) return; }
            observer.finished(new KeyAgreementResult(key, transport.getConnection(), transport.getTransportId(), alice));
        } catch (AbortException error) { observer.state("aborted"); }
        catch (IOException | RuntimeException error) { observer.state("failed"); }
        finally {
            stopListeners();
            synchronized (this) { dispose(connection); connection = null; }
        }
    }

    /** Leave the local QR visible until the peer has actually begun its protocol. */
    @Override public void connectionWaiting() { observer.state("waiting"); }
    /** Report protocol progress without a global result event that could target a later session. */
    @Override public void initialRecordReceived() { observer.state("exchanging"); }
}
