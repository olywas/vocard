import java.io.IOException;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.Arrays;
import java.util.List;
import java.util.zip.ZipFile;
import org.springframework.asm.ClassReader;
import org.springframework.asm.ClassVisitor;
import org.springframework.asm.ClassWriter;
import org.springframework.asm.MethodVisitor;
import org.springframework.asm.Opcodes;

/** Adds telemetry at the call sites in the pinned Lavalink 4.3.0 / Lavaplayer 2.2.7 jars. */
public final class PatchAudioTelemetry implements Opcodes {
    private static final String LP = "com/sedmelluq/discord/lavaplayer/";
    private static final String PLAYER = "lavalink/server/player/LavalinkPlayer";
    private static final String PROVIDER = PLAYER + "$Provider";
    private static final String AUDIO_PLAYER = LP + "player/AudioPlayer";
    private static final String MUTABLE_FRAME = LP + "track/playback/MutableAudioFrame";
    private static final String FRAME = LP + "track/playback/AudioFrame";
    private static final String BUFFER = LP + "track/playback/AudioFrameBuffer";
    private static final String ENCODER_LIB = LP + "natives/opus/OpusEncoderLibrary";
    private static final String PERSISTENT = LP + "tools/io/PersistentHttpStream";
    private static final String RESPONSE = "org/apache/http/client/methods/CloseableHttpResponse";
    private static final String STREAM = "Ljava/io/InputStream;";
    private static final String NETTY_BUFFER = "io/netty/buffer/ByteBuf";
    private static final String BYTE_BUFFER = "Ljava/nio/ByteBuffer;";
    private static final String AUDIO_TELEMETRY = "vocard/telemetry/AudioTelemetry";
    private static final String SOURCE_BUFFER = AUDIO_TELEMETRY + "$SourceBuffer";

    private record Hook(String method, String methodDescriptor, String owner, String call,
                        String descriptor, String targetOwner, String target, String targetDescriptor) {
        Hook(String method, String methodDescriptor, String owner, String call,
             String descriptor, String target, String targetDescriptor) {
            this(method, methodDescriptor, owner, call, descriptor, AUDIO_TELEMETRY, target, targetDescriptor);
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
                            super.visitMethodInsn(INVOKESTATIC, hook.targetOwner, hook.target, hook.targetDescriptor, false);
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
}
