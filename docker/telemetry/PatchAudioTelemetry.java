import java.io.IOException;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.Arrays;
import java.util.List;
import java.util.zip.ZipFile;
import org.springframework.asm.ClassReader;
import org.springframework.asm.ClassVisitor;
import org.springframework.asm.ClassWriter;
import org.springframework.asm.Label;
import org.springframework.asm.MethodVisitor;
import org.springframework.asm.Opcodes;

/** Patches call sites in the pinned Lavalink 4.3.0 / Lavaplayer 2.2.7 jars. */
public final class PatchAudioTelemetry implements Opcodes {
    private static final String LP = "com/sedmelluq/discord/lavaplayer/";
    private static final String PLAYER = "lavalink/server/player/LavalinkPlayer";
    private static final String PROVIDER = PLAYER + "$Provider";
    private static final String AUDIO_PLAYER = LP + "player/AudioPlayer";
    private static final String MUTABLE_FRAME = LP + "track/playback/MutableAudioFrame";
    private static final String FRAME = LP + "track/playback/AudioFrame";
    private static final String BUFFER = LP + "track/playback/AudioFrameBuffer";
    private static final String LOCAL_EXECUTOR = LP + "track/playback/LocalAudioTrackExecutor";
    private static final String SEEKABLE_DRAIN = "vocardWaitOnEnd";
    private static final String ENCODER_LIB = LP + "natives/opus/OpusEncoderLibrary";
    private static final String PERSISTENT = LP + "tools/io/PersistentHttpStream";
    private static final String RESPONSE = "org/apache/http/client/methods/CloseableHttpResponse";
    private static final String STREAM = "Ljava/io/InputStream;";
    private static final String NETTY_BUFFER = "io/netty/buffer/ByteBuf";
    private static final String BYTE_BUFFER = "Ljava/nio/ByteBuffer;";
    private static final String AUDIO_TELEMETRY = "vocard/telemetry/AudioTelemetry";
    private static final String SOURCE_BUFFER = AUDIO_TELEMETRY + "$SourceBuffer";
    private static final String KOE = "moe/kyokobot/koe/poller/";
    private static final String FRAME_POLLER = KOE + "AbstractFramePoller";
    private static final String OPUS_POLLER = KOE + "AbstractOpusFramePoller";
    private static final String UDP_POLLER = KOE + "udpqueue/UdpQueueOpusFramePoller";
    private static final String UDP_POOL = KOE + "udpqueue/QueueManagerPool";
    private static final String UDP_WRAPPER = UDP_POOL + "$UdpQueueWrapper";
    private static final String OBSERVE_POLL = "vocardObservePoll";
    private static final String FIRST_POLL = "vocardScheduleFirstPoll";
    private static final String LAST_POLL = "vocardLastPollNs";
    private static final String LAST_READY = "vocardLastKoeReadyNs";

    private record Hook(String method, String methodDescriptor, String owner, String call,
                        String descriptor, String targetOwner, String target, String targetDescriptor,
                        boolean observeResult) {
        Hook(String method, String methodDescriptor, String owner, String call, String descriptor,
             String targetOwner, String target, String targetDescriptor) {
            this(method, methodDescriptor, owner, call, descriptor, targetOwner, target, targetDescriptor, false);
        }

        Hook(String method, String methodDescriptor, String owner, String call,
             String descriptor, String target, String targetDescriptor) {
            this(method, methodDescriptor, owner, call, descriptor, AUDIO_TELEMETRY, target, targetDescriptor);
        }

        static Hook observe(String method, String methodDescriptor, String owner, String call, String descriptor,
                            String target, String targetDescriptor) {
            return new Hook(method, methodDescriptor, owner, call, descriptor,
                AUDIO_TELEMETRY, target, targetDescriptor, true);
        }
    }

    public static void main(String[] args) throws IOException {
        Path output = Path.of(args[2]);
        var encode = "(JLjava/nio/ShortBuffer;I" + BYTE_BUFFER + "I)I";
        var consume = "(L" + FRAME + ";)V";
        var stream = "()" + STREAM;
        var write = "(" + BYTE_BUFFER + ")L" + NETTY_BUFFER + ";";
        try (var lavalink = new ZipFile(args[0]); var lavaplayer = new ZipFile(args[1])) {
            patch(lavalink, "BOOT-INF/classes/", PROVIDER, output, List.of(
                new Hook("canProvide", "()Z", AUDIO_PLAYER, "provide", "(L" + MUTABLE_FRAME + ";)Z",
                    "pollFrame", "(L" + AUDIO_PLAYER + ";L" + MUTABLE_FRAME + ";Ljava/lang/Object;)Z"),
                new Hook("provideFrame", "(L" + NETTY_BUFFER + ";)Z", NETTY_BUFFER, "writeBytes", write,
                    "writeFrame", "(L" + NETTY_BUFFER + ";" + BYTE_BUFFER + "L" + AUDIO_PLAYER +
                        ";Ljava/lang/Object;)L" + NETTY_BUFFER + ";")));
            patch(lavaplayer, "", LP + "natives/opus/OpusEncoder", output, List.of(
                new Hook("encode", "(Ljava/nio/ShortBuffer;I" + BYTE_BUFFER + ")I", ENCODER_LIB, "encode", encode,
                    LP + "natives/opus/NativeOpusTelemetry", "encode", receiver(ENCODER_LIB, encode))));
            patch(lavaplayer, "", LP + "container/common/OpusPacketRouter", output, List.of(
                new Hook("passThrough", "(" + BYTE_BUFFER + ")V", BUFFER, "consume", consume,
                    "passThrough", receiver(BUFFER, consume))));
            patch(lavaplayer, "", LOCAL_EXECUTOR, output, List.of(
                new Hook("executeProcessingLoop", "(L" + LOCAL_EXECUTOR + "$ReadExecutor;L" + LOCAL_EXECUTOR +
                    "$SeekExecutor;Z)V", LOCAL_EXECUTOR, "waitOnEnd", "()V", LOCAL_EXECUTOR, SEEKABLE_DRAIN, "()V")));
            patch(lavaplayer, "", PERSISTENT, output, List.of(
                new Hook("createContentInputStream", "(Lorg/apache/http/HttpResponse;)" + STREAM,
                    "org/apache/http/HttpEntity", "getContent", stream, "openSource",
                    receiver("org/apache/http/HttpEntity", stream)),
                new Hook("close", "()V", RESPONSE, "close", "()V", "closeSource", "(L" + RESPONSE + ";" + STREAM + ")V")));
            patch(lavaplayer, "", LP + "tools/http/HttpStreamTools", output, List.of(
                new Hook("streamContent", "(L" + LP + "tools/io/HttpInterface;Lorg/apache/http/client/methods/HttpUriRequest;)" + STREAM,
                    "org/apache/http/HttpEntity", "getContent", stream, "openSource",
                    receiver("org/apache/http/HttpEntity", stream))));
        }
        Path libraries = Path.of(args[1]).getParent();
        try (var core = new ZipFile(libraries.resolve("core-3.2.0.jar").toFile());
             var udpqueue = new ZipFile(libraries.resolve("ext-udpqueue-3.2.0.jar").toFile())) {
            patch(core, "", FRAME_POLLER, output, List.of(
                new Hook("poll", "()V", FRAME_POLLER, "pollAndSend", "()Z", FRAME_POLLER, OBSERVE_POLL, "()Z"),
                new Hook("start", "()V", FRAME_POLLER, "scheduleNext", "()V", FRAME_POLLER, FIRST_POLL, "()V")));
            String send = "(L" + NETTY_BUFFER + ";II)V";
            patch(core, "", OPUS_POLLER, output, List.of(
                Hook.observe("pollSingleFrame", "()Z", "moe/kyokobot/koe/media/AudioFrameProvider",
                    "canProvide", "()Z", "deferSilence", "(ZZ)Z"),
                Hook.observe("sendSilenceFrame", "()Z", OPUS_POLLER, "sendFramePayload", send,
                    "observeSilenceFrame", "()V"),
                Hook.observe("pollSingleFrame", "()Z", OPUS_POLLER, "canSendFrame", "()Z",
                    "observeKoeTransportReady", "(Z)Z"),
                Hook.observe("pollSingleFrame", "()Z", OPUS_POLLER, "isE2EEReady", "()Z",
                    "observeKoeDaveReady", "(Z)Z")));
            String pool = "L" + UDP_POOL + ";";
            String next = "()L" + UDP_WRAPPER + ";";
            patch(udpqueue, "", UDP_POLLER, output, List.of(
                new Hook("sendFramePayload", send, UDP_POOL, "getNextWrapper", next,
                    "vocard/udp/VocardSender", "replace", "(" + pool + "L" + UDP_WRAPPER + ";)L" + UDP_WRAPPER + ";"),
                Hook.observe("getPollsPerTick", "()I", UDP_WRAPPER, "getRemainingCapacity", "()I",
                    "observeKoeQueueCapacity", "(I)I"),
                Hook.observe("sendFramePayload", "(L" + NETTY_BUFFER + ";II)V",
                    UDP_WRAPPER, "queuePacket", "(" + BYTE_BUFFER + "Ljava/net/InetSocketAddress;)Z",
                    "observeKoePacketQueued", "(Z)Z")));
        }
    }

    private static String receiver(String owner, String descriptor) {
        return "(L" + owner + ";" + descriptor.substring(1);
    }

    private static void patch(ZipFile jar, String prefix, String type, Path output, List<Hook> hooks) throws IOException {
        String path = type + ".class";
        var entry = jar.getEntry(prefix + path);
        if (entry == null) {
            throw new IOException("Pinned telemetry class missing: " + type);
        }
        var reader = new ClassReader(jar.getInputStream(entry).readAllBytes());
        var writer = new ClassWriter(reader, ClassWriter.COMPUTE_MAXS);
        int[] installed = new int[hooks.size()];
        int[] sourceBuffer = new int[2];
        reader.accept(new ClassVisitor(ASM9, writer) {
            @Override
            public void visitEnd() {
                if (type.equals(FRAME_POLLER)) {
                    wrapKoePoll(this);
                } else if (type.equals(UDP_POLLER)) {
                    // A connection can retain its poller after disconnect and start it again.
                    for (String action : List.of("start", "stop", "close")) {
                        senderLifecycle(this, action);
                    }
                } else if (type.equals(LOCAL_EXECUTOR)) {
                    wrapWaitOnEnd(this);
                }
                super.visitEnd();
            }

            @Override
            public MethodVisitor visitMethod(int access, String name, String descriptor, String signature,
                                             String[] exceptions) {
                var method = super.visitMethod(access, name, descriptor, signature, exceptions);
                boolean wrapSourceBuffer = type.equals(PERSISTENT) && name.equals("createContentInputStream");
                return new MethodVisitor(ASM9, method) {
                    @Override
                    public void visitTypeInsn(int opcode, String owner) {
                        if (wrapSourceBuffer && opcode == NEW && owner.equals("java/io/BufferedInputStream")) {
                            super.visitTypeInsn(opcode, SOURCE_BUFFER);
                            sourceBuffer[0]++;
                            return;
                        }
                        super.visitTypeInsn(opcode, owner);
                    }

                    @Override
                    public void visitMethodInsn(int opcode, String owner, String call, String desc, boolean iface) {
                        if (wrapSourceBuffer && opcode == INVOKESPECIAL && owner.equals("java/io/BufferedInputStream") &&
                            call.equals("<init>") && desc.equals("(" + STREAM + ")V")) {
                            super.visitMethodInsn(opcode, SOURCE_BUFFER, call, desc, iface);
                            sourceBuffer[1]++;
                            return;
                        }
                        for (int i = 0; i < hooks.size(); i++) {
                            var hook = hooks.get(i);
                            if (!hook.method.equals(name) || !hook.methodDescriptor.equals(descriptor) ||
                                !hook.owner.equals(owner) || !hook.call.equals(call) || !hook.descriptor.equals(desc)) {
                                continue;
                            }
                            installed[i]++;
                            if (hook.observeResult) {
                                super.visitMethodInsn(opcode, owner, call, desc, iface);
                            }
                            if (hook.target.equals("deferSilence")) {
                                // Keep canProvide's result for Koe. On a buffered miss,
                                // break this tick before changing lastProvide or silenceCounter.
                                var proceed = new Label();
                                super.visitInsn(DUP);
                                super.visitVarInsn(ALOAD, 0);
                                super.visitFieldInsn(GETFIELD, OPUS_POLLER, "lastProvide", "Z");
                                super.visitMethodInsn(INVOKESTATIC, hook.targetOwner, hook.target, hook.targetDescriptor, false);
                                super.visitJumpInsn(IFEQ, proceed);
                                super.visitInsn(POP);
                                super.visitInsn(ICONST_0);
                                super.visitInsn(IRETURN);
                                super.visitLabel(proceed);
                                super.visitFrame(F_SAME1, 0, null, 1, new Object[] {INTEGER});
                                return;
                            }
                            if (hook.target.equals("replace")) {
                                super.visitVarInsn(ALOAD, 0);
                                super.visitFieldInsn(GETFIELD, UDP_POLLER, "manager", "L" + UDP_WRAPPER + ";");
                            }
                            if (hook.target.equals("writeFrame")) {
                                super.visitVarInsn(ALOAD, 0);
                                super.visitFieldInsn(GETFIELD, PROVIDER, "this$0", "L" + PLAYER + ";");
                                super.visitMethodInsn(INVOKEVIRTUAL, PLAYER, "getAudioPlayer", "()L" + AUDIO_PLAYER + ";", false);
                            }
                            if (type.equals(PROVIDER)) {
                                super.visitVarInsn(ALOAD, 0);
                            }
                            if (hook.target.equals("closeSource")) {
                                super.visitVarInsn(ALOAD, 0);
                                super.visitFieldInsn(GETFIELD, PERSISTENT, "currentContent", STREAM);
                            }
                            int replacement = hook.targetOwner.equals(FRAME_POLLER) || hook.targetOwner.equals(LOCAL_EXECUTOR)
                                ? INVOKESPECIAL : INVOKESTATIC;
                            super.visitMethodInsn(replacement, hook.targetOwner, hook.target, hook.targetDescriptor, false);
                            return;
                        }
                        super.visitMethodInsn(opcode, owner, call, desc, iface);
                    }
                };
            }
        }, 0);
        if (Arrays.stream(installed).anyMatch(count -> count != 1)) {
            throw new IOException("Unexpected pinned telemetry call sites in " + type + ": " + Arrays.toString(installed));
        }
        if (type.equals(PERSISTENT) && (sourceBuffer[0] != 1 || sourceBuffer[1] != 1)) {
            throw new IOException("Unexpected pinned source buffer in " + type + ": " + Arrays.toString(sourceBuffer));
        }
        Path destination = output.resolve(path);
        Files.createDirectories(destination.getParent());
        Files.write(destination, writer.toByteArray());
    }

    private static void wrapWaitOnEnd(ClassVisitor writer) {
        String interrupted = "java/lang/InterruptedException";
        String atomicLong = "java/util/concurrent/atomic/AtomicLong";
        var method = writer.visitMethod(ACC_PRIVATE | ACC_SYNTHETIC, SEEKABLE_DRAIN, "()V", null,
            new String[] {interrupted});
        var start = new Label();
        var wait = new Label();
        var end = new Label();
        var failed = new Label();
        method.visitCode();
        method.visitTryCatchBlock(start, end, failed, null);
        setSeekInterruptible(method, true);
        method.visitLabel(start);
        // A seek may have been queued just before the decoder entered the interruptible wait.
        method.visitVarInsn(ALOAD, 0);
        method.visitFieldInsn(GETFIELD, LOCAL_EXECUTOR, "queuedSeek", "L" + atomicLong + ";");
        method.visitMethodInsn(INVOKEVIRTUAL, atomicLong, "get", "()J", false);
        method.visitLdcInsn(-1L);
        method.visitInsn(LCMP);
        method.visitJumpInsn(IFEQ, wait);
        method.visitTypeInsn(NEW, interrupted);
        method.visitInsn(DUP);
        method.visitMethodInsn(INVOKESPECIAL, interrupted, "<init>", "()V", false);
        method.visitInsn(ATHROW);
        method.visitLabel(wait);
        method.visitFrame(F_SAME, 0, null, 0, null);
        method.visitVarInsn(ALOAD, 0);
        method.visitMethodInsn(INVOKEVIRTUAL, LOCAL_EXECUTOR, "waitOnEnd", "()V", false);
        method.visitLabel(end);
        setSeekInterruptible(method, false);
        method.visitInsn(RETURN);
        method.visitLabel(failed);
        method.visitFrame(F_SAME1, 0, null, 1, new Object[] {"java/lang/Throwable"});
        setSeekInterruptible(method, false);
        method.visitInsn(ATHROW);
        method.visitMaxs(0, 0);
        method.visitEnd();
    }

    private static void setSeekInterruptible(MethodVisitor method, boolean enabled) {
        method.visitVarInsn(ALOAD, 0);
        method.visitInsn(enabled ? ICONST_1 : ICONST_0);
        method.visitMethodInsn(INVOKESPECIAL, LOCAL_EXECUTOR, "setInterruptibleForSeek", "(Z)V", false);
    }

    private static void senderLifecycle(ClassVisitor writer, String action) {
        var method = writer.visitMethod(ACC_PUBLIC | ACC_SYNCHRONIZED, action, "()V", null, null);
        String wrapper = "L" + UDP_WRAPPER + ";";
        boolean start = action.equals("start");
        method.visitCode();
        if (!start) {
            method.visitVarInsn(ALOAD, 0);
            method.visitMethodInsn(INVOKESPECIAL, OPUS_POLLER, action, "()V", false);
        }
        method.visitVarInsn(ALOAD, 0);
        method.visitVarInsn(ALOAD, 0);
        method.visitFieldInsn(GETFIELD, UDP_POLLER, "manager", wrapper);
        method.visitMethodInsn(INVOKESTATIC, "vocard/udp/VocardSender", start ? "begin" : "end",
                "(" + wrapper + ")" + wrapper, false);
        method.visitFieldInsn(PUTFIELD, UDP_POLLER, "manager", wrapper);
        if (start) {
            method.visitVarInsn(ALOAD, 0);
            method.visitMethodInsn(INVOKESPECIAL, OPUS_POLLER, action, "()V", false);
        }
        method.visitInsn(RETURN);
        method.visitMaxs(0, 0);
        method.visitEnd();
    }

    private static void wrapKoePoll(ClassVisitor writer) {
        writer.visitField(ACC_PRIVATE, LAST_POLL, "J", null, null).visitEnd();
        writer.visitField(ACC_PRIVATE, LAST_READY, "J", null, null).visitEnd();

        var first = writer.visitMethod(ACC_PRIVATE, FIRST_POLL, "()V", null, null);
        first.visitCode();
        for (String field : List.of(LAST_POLL, LAST_READY)) {
            first.visitVarInsn(ALOAD, 0);
            first.visitInsn(LCONST_0);
            first.visitFieldInsn(PUTFIELD, FRAME_POLLER, field, "J");
        }
        first.visitVarInsn(ALOAD, 0);
        first.visitMethodInsn(INVOKESPECIAL, FRAME_POLLER, "scheduleNext", "()V", false);
        first.visitInsn(RETURN);
        first.visitMaxs(0, 0);
        first.visitEnd();

        var method = writer.visitMethod(ACC_PRIVATE, OBSERVE_POLL, "()Z", null, null);
        var start = new Label();
        var end = new Label();
        var failed = new Label();
        method.visitCode();
        method.visitTryCatchBlock(start, end, failed, null);
        method.visitVarInsn(ALOAD, 0);
        method.visitVarInsn(ALOAD, 0);
        method.visitFieldInsn(GETFIELD, FRAME_POLLER, LAST_POLL, "J");
        method.visitVarInsn(ALOAD, 0);
        method.visitFieldInsn(GETFIELD, FRAME_POLLER, LAST_READY, "J");
        method.visitMethodInsn(INVOKESTATIC, AUDIO_TELEMETRY, "beginKoePoll", "(JJ)J", false);
        method.visitFieldInsn(PUTFIELD, FRAME_POLLER, LAST_POLL, "J");
        method.visitLabel(start);
        method.visitVarInsn(ALOAD, 0);
        method.visitMethodInsn(INVOKEVIRTUAL, FRAME_POLLER, "pollAndSend", "()Z", false);
        method.visitLabel(end);
        finishKoePoll(method);
        method.visitInsn(IRETURN);
        method.visitLabel(failed);
        method.visitFrame(F_SAME1, 0, null, 1, new Object[] { "java/lang/Throwable" });
        finishKoePoll(method);
        method.visitInsn(ATHROW);
        method.visitMaxs(0, 0);
        method.visitEnd();
    }

    private static void finishKoePoll(MethodVisitor method) {
        method.visitVarInsn(ALOAD, 0);
        method.visitMethodInsn(INVOKESTATIC, AUDIO_TELEMETRY, "finishKoePoll", "()J", false);
        method.visitFieldInsn(PUTFIELD, FRAME_POLLER, LAST_READY, "J");
    }
}
