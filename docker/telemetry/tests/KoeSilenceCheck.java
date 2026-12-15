package vocard.telemetry;

import com.sedmelluq.discord.lavaplayer.player.AudioPlayer;
import com.sedmelluq.discord.lavaplayer.track.AudioTrack;
import com.sedmelluq.discord.lavaplayer.track.playback.MutableAudioFrame;
import io.netty.buffer.ByteBuf;
import io.netty.buffer.UnpooledByteBufAllocator;
import java.lang.reflect.Proxy;
import java.nio.ByteBuffer;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.List;
import java.util.function.BiFunction;
import moe.kyokobot.koe.KoeOptions;
import moe.kyokobot.koe.MediaConnection;
import moe.kyokobot.koe.codec.CodecInstance;
import moe.kyokobot.koe.codec.OpusCodecInfo;
import moe.kyokobot.koe.media.AudioFrameProvider;
import moe.kyokobot.koe.poller.AbstractOpusFramePoller;

/** Exercises the pinned Koe poller without a voice connection or real-time scheduling. */
public final class KoeSilenceCheck {
    private static final byte[] FIRST = {1, 2, 3, 4};
    private static final byte[] SECOND = {4, 3, 2, 1};
    private static final int NO_PACER = -1;

    public static void main(String[] args) throws Exception {
        continuesThroughBufferedMiss(19);
        continuesThroughBufferedMiss(8);
        keepsSilenceBurst("low pacer depth", 7, false, true);
        keepsSilenceBurst("paused track", 19, true, true);
        keepsSilenceBurst("stopped track", 19, false, false);
        keepsSilenceBurst("no pacer measurement", NO_PACER, false, true);
        keepsSilenceBurstWhenPacerDrains();
        var sample = AudioTelemetry.Exporter.class.getDeclaredMethod("sample", long.class);
        sample.setAccessible(true);
        try (var exporter = new AudioTelemetry.Exporter()) {
            exporter.close();
            String report = (String) sample.invoke(exporter, System.nanoTime());
            AudioTelemetryCheck.counter(report, "koe_silence_frames", 25);
            AudioTelemetryCheck.counter(report, "koe_deferred_misses", 5);
        }
        System.out.println("Koe music gaps, RTP timestamps and five-packet silence fallback passed.");
    }

    private static void continuesThroughBufferedMiss(int depth) {
        try (var source = new Source(); var poller = new Capture(source)) {
            prime(source, poller, depth);
            require(!poller.tick(depth), "Buffered miss emitted a packet at pacer depth " + depth);
            require(poller.packets.size() == 1, "Buffered miss queued silence at pacer depth " + depth);

            source.next = SECOND;
            require(poller.tick(depth), "The next available music packet was delayed");
            require(poller.packets.size() == 2, "Expected one music packet on the next tick");
            requirePacket(poller.packets.get(1), SECOND, 960);

            require(!poller.tick(depth), "A second buffered miss emitted a packet");
            source.next = FIRST;
            require(poller.tick(depth) && poller.packets.size() == 3, "Music did not resume after the second gap");
            requirePacket(poller.packets.get(2), FIRST, 1920);
        }
    }

    private static void keepsSilenceBurst(String reason, int depth, boolean paused, boolean playing) {
        try (var source = new Source(); var poller = new Capture(source)) {
            prime(source, poller, 19);
            source.paused = paused;
            source.playing = playing;
            requireSilenceBurst(poller, depth, reason);
        }
    }

    private static void keepsSilenceBurstWhenPacerDrains() {
        try (var source = new Source(); var poller = new Capture(source)) {
            prime(source, poller, 19);
            require(!poller.tick(19), "Buffered miss queued audio before the pacer drained");
            requireSilenceBurst(poller, 7, "pacer drained during the gap");
        }
    }

    private static void requireSilenceBurst(Capture poller, int depth, String reason) {
        for (int i = 1; i <= 5; i++) {
            require(poller.tick(depth), reason + " lost silence packet " + i);
            require(poller.packets.size() == i + 1, reason + " queued an unexpected number of packets");
            requirePacket(poller.packets.get(i), OpusCodecInfo.SILENCE_FRAME, 960 * i);
        }
        require(!poller.tick(depth) && poller.packets.size() == 6, reason + " sent more than five silence packets");
    }

    private static void prime(Source source, Capture poller, int depth) {
        source.next = FIRST;
        require(poller.tick(depth) && poller.packets.size() == 1, "The first music packet was not sent");
        requirePacket(poller.packets.get(0), FIRST, 0);
    }

    private static void requirePacket(Packet packet, byte[] payload, int timestamp) {
        require(Arrays.equals(packet.payload(), payload), "Unexpected payload at RTP timestamp " + timestamp);
        require(packet.timestamp() == timestamp, "Expected RTP timestamp " + timestamp + ", got " + packet.timestamp());
    }

    private record Packet(int timestamp, byte[] payload) {}

    private static final class Capture extends AbstractOpusFramePoller {
        final List<Packet> packets = new ArrayList<>();

        Capture(Source source) {
            super(connection(source), OpusCodecInfo.INSTANCE.instantiate());
        }

        boolean tick(int depth) {
            AudioTelemetry.beginKoePoll(0, 0);
            try {
                if (depth != NO_PACER) {
                    AudioTelemetry.observePacerDepth(depth);
                }
                return pollAndSend();
            } finally {
                AudioTelemetry.finishKoePoll();
            }
        }

        @Override protected boolean canSendFrame() { return true; }

        @Override protected void sendFramePayload(ByteBuf buffer, int length, int timestamp) {
            byte[] payload = new byte[length];
            buffer.getBytes(buffer.readerIndex(), payload);
            packets.add(new Packet(timestamp, payload));
        }
    }

    private static MediaConnection connection(Source source) {
        KoeOptions options = stub(KoeOptions.class, (method, args) -> switch (method) {
            case "getByteBufAllocator" -> UnpooledByteBufAllocator.DEFAULT;
            case "getEventLoopGroup" -> null;
            case "isSendSpeakingStop" -> true;
            default -> throw new AssertionError(method);
        });
        return stub(MediaConnection.class, (method, args) -> switch (method) {
            case "getOptions" -> options;
            case "getAudioSender" -> source;
            case "getSpeakingMask" -> 1;
            case "registerListener", "unregisterListener", "updateSpeakingState" -> null;
            default -> throw new AssertionError(method);
        });
    }

    private static final class Source implements AudioFrameProvider, AutoCloseable {
        boolean paused;
        boolean playing = true;
        byte[] next;
        private final AudioTrack track = stub(AudioTrack.class, (method, args) -> { throw new AssertionError(method); });
        private final MutableAudioFrame frame = new MutableAudioFrame(ByteBuffer.allocate(16));
        private final AudioPlayer player = stub(AudioPlayer.class, (method, args) -> switch (method) {
            case "getPlayingTrack" -> playing ? track : null;
            case "isPaused" -> paused;
            case "provide" -> pull((MutableAudioFrame) args[0]);
            default -> throw new AssertionError(method);
        });

        Source() {
            AudioTelemetry.register(player);
        }

        private boolean pull(MutableAudioFrame target) {
            if (next == null || paused || !playing) {
                return false;
            }
            target.store(next, 0, next.length);
            next = null;
            return true;
        }

        @Override public boolean canProvide() { return AudioTelemetry.pollFrame(player, frame, this); }

        @Override public boolean provideFrame(ByteBuf target) {
            AudioTelemetry.writeFrame(target, ByteBuffer.wrap(frame.getData()), player, this);
            return true;
        }

        @Override public void onCodecChanged(CodecInstance codec) {}
        @Override public void dispose() {}
        @Override public void close() { AudioTelemetry.unregister(player); }
    }

    private static <T> T stub(Class<T> type, BiFunction<String, Object[], Object> methods) {
        return type.cast(Proxy.newProxyInstance(type.getClassLoader(), new Class<?>[] {type},
            (proxy, method, args) -> switch (method.getName()) {
                case "hashCode" -> System.identityHashCode(proxy);
                case "equals" -> proxy == args[0];
                case "toString" -> type.getSimpleName() + " test fixture";
                default -> methods.apply(method.getName(), args);
            }));
    }

    private static void require(boolean condition, String message) {
        if (!condition) {
            throw new AssertionError(message);
        }
    }
}
