"""Apply checked integration seams to the exact pinned upstream Briar sources."""
from pathlib import Path
import re


def replace_once(text: str, old: str, new: str) -> str:
    """Reject an upstream drift instead of silently building an incomplete integration."""
    if text.count(old) != 1:
        raise ValueError('Pinned Briar integration seam did not match')
    return text.replace(old, new, 1)


def integrate(root: Path) -> None:
    """Wire private startup, LAN, loopback API and the reviewed native Tor wrapper."""
    account = root / 'bramble-core/src/main/java/org/briarproject/bramble/account/AccountManagerImpl.java'
    text = replace_once(account.read_text(),
        'SecretKey key = loadAndDecryptDatabaseKey(oldPassword);\n\t\t\tencryptAndStoreDatabaseKey(key, newPassword);',
        'SecretKey key = loadAndDecryptDatabaseKey(oldPassword);\n'
        '\t\t\t// Do not report successful migration after a failed primary/backup write.\n'
        '\t\t\tif (!encryptAndStoreDatabaseKey(key, newPassword))\n'
        '\t\t\t\tthrow new IllegalStateException("Account password update failed");')
    account.write_text(text)
    base = root / 'briar-headless/src/main/java/org/briarproject/briar/headless'
    contact_controller = base / 'contact/ContactControllerImpl.kt'
    text = replace_once(contact_controller.read_text(encoding='utf-8'),
        'mapOf("error" to "CONTACT_EXISTS", "remoteAuthorName" to e.remoteAuthor.name)',
        'mapOf("error" to "CONTACT_EXISTS", "remoteAuthorId" to Base64.toBase64String(e.remoteAuthor.id.bytes))')
    contact_controller.write_text(text, encoding='utf-8')
    module = base / 'HeadlessModule.kt'
    text = module.read_text()
    text = replace_once(text, 'internal class HeadlessModule(private val appDir: File) {',
        'internal class HeadlessModule(private val appDir: File, private val launch: BridgeLaunchConfig) {\n'
        '    /** Supply only this private process launch to the dependency graph. */\n'
        '    @Provides\n    internal fun provideBridgeLaunchConfig(): BridgeLaunchConfig = launch\n')
    text = replace_once(text, 'internal fun provideTorSocksPort(): Int = DEFAULT_SOCKS_PORT',
                        'internal fun provideTorSocksPort(): Int = launch.socksPort')
    text = replace_once(text, 'internal fun provideTorControlPort(): Int = DEFAULT_CONTROL_PORT',
                        'internal fun provideTorControlPort(): Int = launch.controlPort')
    text = replace_once(text, 'winTor: WindowsTorPluginFactory\n',
                        'winTor: WindowsTorPluginFactory,\n'
                        '        lan: org.briarproject.bramble.plugin.tcp.LanTcpPluginFactory,\n'
                        '        bluetooth: org.briarproject.bramble.plugin.bluetooth.WindowsBluetoothPluginFactory\n')
    for platform in ('unixTor', 'macTor', 'winTor'):
        suffix = ', lan, bluetooth)' if platform == 'winTor' else ', lan)'
        text = replace_once(text, 'listOf(' + platform + ')', 'listOf(' + platform + suffix)
    module.write_text(text)

    bluetooth = root / 'bramble-core/src/main/java/org/briarproject/bramble/plugin/bluetooth/AbstractBluetoothPlugin.java'
    text = bluetooth.read_text()
    text = replace_once(text, 'state.clearServerSocket();\n\t\t\t\treturn;',
                        'state.clearServerSocket(ss);\n\t\t\t\treturn;')
    text = replace_once(text, 'if (stopped || serverSocket != null) return false;',
                        'if (stopped || !enabledByUser || serverSocket != null) return false;')
    text = replace_once(text, 'private void onSettingsUpdated(Settings settings) {',
                        'private synchronized void onSettingsUpdated(Settings ignored) {\n'
                        '\t\t// Read current policy while serializing settings tasks, not an obsolete event copy.\n'
                        '\t\tSettings settings = callback.getSettings();')
    text = replace_once(text, 'private synchronized SS clearServerSocket() {',
                        'private synchronized SS clearServerSocket(SS expected) {\n'
                        '\t\t\tif (serverSocket != expected) return null;\n'
                        '\t\t\treturn clearServerSocket();\n\t\t}\n\n'
                        '\t\t/** Clear the currently owned listener after adapter shutdown. */\n'
                        '\t\tprivate synchronized SS clearServerSocket() {')
    bluetooth.write_text(text)

    versioning = root / 'bramble-core/src/main/java/org/briarproject/bramble/versioning/ClientVersioningManagerImpl.java'
    text = replace_once(versioning.read_text(),
                        'BdfList body = encodeUpdate(states, updateVersion);\n\t\t\tlong now = clock.currentTimeMillis();',
                        'BdfList body = encodeUpdate(states, updateVersion);\n'
                        '\t\t\tContact contact = db.getContact(txn, clientHelper.getContactId(txn, g));\n'
                        '\t\t\t// Opposite peer roles must not generate an identical control-message ID.\n'
                        '\t\t\tlong now = BridgeVersionTimestamp.distinct(clock.currentTimeMillis(),\n'
                        '\t\t\t\t\tcontact.getLocalAuthorId().compareTo(contact.getAuthor().getId()));')
    versioning.write_text(text)

    router = base / 'Router.kt'
    text = router.read_text(encoding='utf-8')
    text = replace_once(text, 'import io.javalin.core.security.AccessManager\n'
        'import io.javalin.core.util.Header.AUTHORIZATION',
        'import java.nio.charset.StandardCharsets.UTF_8\nimport java.security.MessageDigest\n'
        'import io.javalin.http.UnauthorizedResponse')
    text = replace_once(text, 'import java.util.logging.Level.INFO\nimport java.util.logging.Logger.getLogger\n', '')
    text = replace_once(text, '    private val logger = getLogger(Router::javaClass.name)\n', '')
    text = replace_once(text, 'private val blogController: BlogController\n',
                        'private val blogController: BlogController,\n    private val bridgeControl: BridgeControl,\n'
                        '    private val bridgeNearby: BridgeNearby,\n    private val bridgeContactBook: BridgeContactBook\n')
    text = replace_once(text, 'private val stopped = AtomicBoolean(false)',
                        'private val stopped = AtomicBoolean(false)\n    private val requestedShutdown = AtomicBoolean(false)')
    old_start = text.index('        val accessManager = AccessManager')
    routes_start = text.index('        app.routes {', old_start)
    text = text[:old_start] + """        val expectedToken = authToken.toByteArray(UTF_8)
        val expectedHeader = ("Bearer " + authToken).toByteArray(UTF_8)
        lateinit var app: Javalin
        app = Javalin.create { config ->
            config.startup.showJavalinBanner = false
            config.startup.showOldJavalinVersionWarning = false
            config.jetty.host = "127.0.0.1"
            config.jetty.port = port
            config.jetty.modifyWebSocketServletFactory { factory ->
                // The only inbound WebSocket message is the bounded text credential.
                factory.maxTextMessageSize = 512L
                factory.maxBinaryMessageSize = 512L
            }
            config.http.maxRequestSize = 128_000L
            config.jsonMapper(io.javalin.json.JavalinJackson())
            config.events.serverStartFailed { serverStopped() }
            config.events.serverStopped { serverStopped() }
            config.routes.before { ctx ->
                val supplied = ctx.header("Authorization")?.toByteArray(UTF_8) ?: byteArrayOf()
                if (!MessageDigest.isEqual(expectedHeader, supplied))
                    throw UnauthorizedResponse()
                if (ctx.header("Transfer-Encoding") != null)
                    throw io.javalin.http.HttpResponseException(413, "Request exceeds limit")
            }
            config.routes.apiBuilder {
""" + text[routes_start + len('        app.routes {\n'):]
    ws_start = text.index('        app.ws(WS) {')
    ws_end = text.index('        return app.start(port)', ws_start)
    text = text[:ws_start] + """            config.routes.ws(WS) { ws ->
                ws.onMessage { ctx ->
                    if (MessageDigest.isEqual(expectedToken, ctx.message().toByteArray(UTF_8))
                        && !webSocketController.sessions.contains(ctx)) {
                        webSocketController.sessions.add(ctx)
                    } else {
                        ctx.closeSession(1008, "Unauthorized")
                    }
                }
                ws.onBinaryMessage { ctx -> ctx.closeSession(1008, "Unauthorized") }
                ws.onClose { ctx -> webSocketController.sessions.remove(ctx) }
            }
        }
""" + text[ws_end:]
    anchor = 'path("/$VERSION") {'
    routes = '''path("/bridge") {
                    get("/contacts") { ctx -> bridgeContactBook.list(ctx) }
                    post("/contacts/delete") { ctx -> bridgeContactBook.delete(ctx) }
                    post("/contacts/note") { ctx -> bridgeContactBook.note(ctx) }
                    get("/status") { ctx -> bridgeControl.status(ctx) }
                    get("/diagnostics") { ctx -> ctx.json(BridgeDiagnostics.snapshot()) }
                    get("/sync/state") { ctx -> bridgeControl.synchronization(ctx) }
                    post("/tor") { ctx -> bridgeControl.tor(ctx) }
                    post("/lan") { ctx -> bridgeControl.lan(ctx) }
                    post("/transports") { ctx -> bridgeControl.transports(ctx) }
                    get("/nearby") { ctx -> bridgeNearby.status(ctx) }
                    post("/nearby/start") { ctx -> bridgeNearby.start(ctx) }
                    post("/nearby/scan") { ctx -> bridgeNearby.scan(ctx) }
                    post("/nearby/stop") { ctx -> bridgeNearby.stopRequest(ctx) }
                    post("/messages/send") { ctx -> bridgeControl.sendPrivate(ctx) }
                    get("/messages") { ctx -> bridgeControl.readPrivate(ctx) }
                    get("/forum/posts") { ctx -> bridgeControl.forumPosts(ctx) }
                    post("/forum/posts") { ctx -> bridgeControl.writeForum(ctx) }
                    post("/forum/send") { ctx -> bridgeControl.sendForum(ctx) }
                    get("/blogs") { ctx -> bridgeControl.blogSources(ctx) }
                    get("/blog/posts") { ctx -> bridgeControl.blogPosts(ctx) }
                    get("/forum/invitations") { ctx -> bridgeControl.forumInvitations(ctx) }
                    post("/forum/invite") { ctx -> bridgeControl.inviteForum(ctx) }
                    post("/forum/respond") { ctx -> bridgeControl.respondForum(ctx) }
                    post("/forum/leave") { ctx -> bridgeControl.leaveForum(ctx) }
                    post("/shutdown") { ctx ->
                        bridgeNearby.stop()
                        requestedShutdown.set(true)
                        ctx.status(202).json(mapOf("stopping" to true))
                        Thread {
                            Thread.sleep(100)
                            app.stop()
                        }.start()
                    }
                }
'''
    text = replace_once(text, anchor, anchor + '\n                ' + routes)
    if text.count('/:contactId') != 5:
        raise ValueError('Pinned Briar contact routes did not match')
    text = text.replace('/:contactId', '/{contactId}')
    text = replace_once(text, 'return app.start(port)', 'return app.start()')
    text = replace_once(text, 'exitProcess(1)', 'exitProcess(if (requestedShutdown.get()) 0 else 1)')
    router.write_text(text, encoding='utf-8')

    events = base / 'event/WebSocketControllerImpl.kt'
    text = replace_once(events.read_text(encoding='utf-8'),
        'import io.javalin.plugin.json.JavalinJson.toJson', 'import com.fasterxml.jackson.databind.ObjectMapper')
    text = replace_once(text, 'import org.eclipse.jetty.websocket.api.WebSocketException\n', '')
    text = replace_once(text, 'constructor(@IoExecutor private val ioExecutor: Executor)',
        'constructor(@IoExecutor private val ioExecutor: Executor, private val mapper: ObjectMapper)')
    text = replace_once(text, 'val event = toJson(OutputEvent(name, obj))',
        'val event = mapper.writeValueAsString(OutputEvent(name, obj))')
    text = replace_once(text, '} catch (e: WebSocketException) {\n'
        '                    logException(logger, WARNING, e)\n'
        '                } catch (e: IOException) {', '} catch (e: Exception) {')
    text = replace_once(text, 'import java.io.IOException\n', '')
    events.write_text(text, encoding='utf-8')

    blog = base / 'blogs/BlogControllerImpl.kt'
    text = replace_once(blog.read_text(), 'db.transactionWithResult<BlogPostHeader, DbException>(true)',
                        'db.transactionWithResult<BlogPostHeader, DbException>(false)')
    text = replace_once(text, 'val posts = blogManager.blogs', 'var bytes = 0\n        val posts = blogManager.blogs')
    text = replace_once(text, '.map { header -> header.output(blogManager.getPostText(header.id)) }',
                        '.toList().takeLast(1000).asReversed().asSequence()\n'
                        '            .map { header -> header.output(blogManager.getPostText(header.id)) }\n'
                        '            .takeWhile { row -> bytes += objectMapper.writeValueAsBytes(row).size; bytes <= 4_000_000 }')
    text = replace_once(text, 'return ctx.json(posts)', 'return ctx.json(posts.asReversed())')
    blog.write_text(text)

    factory = root / 'bramble-java/src/main/java/org/briarproject/bramble/plugin/tor/WindowsTorPluginFactory.java'
    text = replace_once(factory.read_text(), 'new WindowsTorWrapper(',
                        'new org.briarproject.onionwrapper.BridgeWindowsTorWrapper(')
    factory.write_text(text)

    crypto = root / 'bramble-core/src/main/java/org/briarproject/bramble/crypto/CryptoComponentImpl.java'
    text = crypto.read_text(encoding='utf-8')
    text = replace_once(text, 'import net.i2p.crypto.eddsa.EdDSAPrivateKey;\n'
        'import net.i2p.crypto.eddsa.EdDSAPublicKey;\nimport net.i2p.crypto.eddsa.KeyPairGenerator;',
        'import org.bouncycastle.crypto.params.Ed25519PrivateKeyParameters;')
    text = replace_once(text, '\tprivate final KeyPairGenerator signatureKeyPairGenerator;\n', '')
    text = replace_once(text, '\t\tsignatureKeyPairGenerator = new KeyPairGenerator();\n'
        '\t\tsignatureKeyPairGenerator.initialize(SIGNATURE_KEY_PAIR_BITS,\n\t\t\t\tsecureRandom);\n', '')
    start = text.index('\t\tjava.security.KeyPair keyPair =')
    end = text.index('\t\treturn new KeyPair(publicKey, privateKey);', start)
    text = text[:start] + ('\t\tEd25519PrivateKeyParameters key = new Ed25519PrivateKeyParameters(secureRandom);\n'
        '\t\tPublicKey publicKey = new SignaturePublicKey(key.generatePublicKey().getEncoded());\n'
        '\t\tPrivateKey privateKey = new SignaturePrivateKey(key.getEncoded());\n') + text[end:]
    crypto.write_text(text, encoding='utf-8')
    core_build = root / 'bramble-core/build.gradle'
    text = replace_once(core_build.read_text(), "\timplementation 'net.i2p.crypto:eddsa:0.2.0'\n", '')
    core_build.write_text(text)
    database = root / 'bramble-core/src/main/java/org/briarproject/bramble/db/H2Database.java'
    text = replace_once(database.read_text(), '\t\turl = "jdbc:h2:split:" + path',
        '\t\tif (path.indexOf(\';\') >= 0)\n'
        '\t\t\tthrow new IllegalArgumentException("Unsupported character in database path");\n'
        '\t\turl = "jdbc:h2:split:" + path')
    database.write_text(text)
    api_build = root / 'bramble-api/build.gradle'
    text = replace_once(api_build.read_text(),
        'com.fasterxml.jackson.core:jackson-annotations:$jackson_version',
        'com.fasterxml.jackson.core:jackson-annotations:2.23')
    api_build.write_text(text)

    # Native assets come from the independently verified component tree. The
    # library still owns Tor control, rendezvous, encryption and synchronization.
    build_file = root / 'briar-headless/build.gradle'
    text = re.sub(r'^\s*(?:windows|linux|macos) "org\.briarproject:(?:tor|lyrebird)-[^\n]+\n',
                  '\n', build_file.read_text(), flags=re.MULTILINE)
    text = replace_once(text, "implementation 'io.javalin:javalin:3.5.0'", "implementation 'io.javalin:javalin:7.3.0'")
    text = replace_once(text, "implementation 'org.slf4j:slf4j-simple:1.7.30'", "implementation 'org.slf4j:slf4j-simple:2.0.20'")
    text = replace_once(text, 'jar.renameTo(srcFile)',
                        'java.nio.file.Files.move(jar.toPath(), srcFile.toPath(), '
                        'java.nio.file.StandardCopyOption.REPLACE_EXISTING)')
    text = replace_once(text, 'srcJarFile.close()',
                        'srcJarFile.close()\n\t\tjava.nio.file.Files.delete(srcFile.toPath())')
    text = replace_once(text, "exclude 'META-INF/*.SF', 'META-INF/*.DSA', 'META-INF/*.RSA'",
        "exclude 'META-INF/*.SF', 'META-INF/*.DSA', 'META-INF/*.RSA'\n"
        "\t\t\tif (os == 'windows') exclude 'org/h2/server/web/**', 'org/h2/tools/Console*.class'")
    build_file.write_text(text)
    # Remove assertions only for the native artifacts intentionally replaced by
    # the separately authenticated bundle; retain every other upstream digest.
    witness = root / 'briar-headless/witness.gradle'
    text = re.sub(r"^\s*'org\.briarproject:(?:tor|lyrebird)-(?:linux|windows|macos):[^\n]+\n",
                  '\n', witness.read_text(), flags=re.MULTILINE)
    witness.write_text(text)
