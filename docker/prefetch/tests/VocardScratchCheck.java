package vocard.prefetch;

import com.fasterxml.jackson.databind.ObjectMapper;
import com.sedmelluq.discord.lavaplayer.format.StandardAudioDataFormats;
import com.sedmelluq.discord.lavaplayer.natives.opus.OpusDecoder;
import com.sedmelluq.discord.lavaplayer.natives.opus.OpusEncoder;
import com.sedmelluq.discord.lavaplayer.player.AudioPlayer;
import com.sedmelluq.discord.lavaplayer.player.DefaultAudioPlayerManager;
import com.sedmelluq.discord.lavaplayer.track.AudioTrack;
import com.sedmelluq.discord.lavaplayer.track.AudioTrackInfo;
import com.sedmelluq.discord.lavaplayer.track.BaseAudioTrack;
import com.sedmelluq.discord.lavaplayer.track.playback.ImmutableAudioFrame;
import com.sedmelluq.discord.lavaplayer.track.playback.LocalAudioTrackExecutor;
import com.sedmelluq.discord.lavaplayer.track.playback.MutableAudioFrame;
import dev.arbjerg.lavalink.api.IPlayer;
import dev.arbjerg.lavalink.api.ISocketContext;
import dev.arbjerg.lavalink.api.ISocketServer;
import jakarta.servlet.http.HttpServletRequest;
import java.lang.reflect.Proxy;
import java.nio.ByteBuffer;
import java.nio.ByteOrder;
import java.nio.ShortBuffer;
import java.util.Arrays;
import java.util.Map;
import java.util.concurrent.TimeUnit;
import java.util.function.Function;
import kotlinx.serialization.json.Json;

public final class VocardScratchCheck {
    private static final int RATE = 48_000;
    private static final int CHANNELS = 2;
    private static final int FRAME = RATE / 50;
    private static final int SOURCE_CHANGE = 69;
    private static final int PLAYHEAD_START = 80;

    public static void main(String[] args) throws Exception {
        byte[][] packets = inputPackets();
        checkDirectionAndSpeed(packets);
        checkHoldAndRelease(packets);
        checkPacketRouting(packets);
        checkPlayerProvide(packets);
        System.out.println("Vocard scratch Opus stereo, signed playback, hold, release, deadline and dry passthrough OK");
    }

    private static byte[][] inputPackets() {
        byte[][] packets = new byte[180][];
        ShortBuffer input = pcmBuffer();
        ByteBuffer encoded = packetBuffer();
        var encoder = new OpusEncoder(RATE, CHANNELS, 8);
        try {
            double leftPhase = 0;
            double rightPhase = 0;
            for (int sequence = 1; sequence < packets.length; sequence++) {
                double leftStep = 2 * Math.PI * (sequence < SOURCE_CHANGE ? 460 : 1_040) / RATE;
                double rightStep = 2 * Math.PI * (sequence < SOURCE_CHANGE ? 660 : 1_440) / RATE;
                input.clear();
                for (int sample = 0; sample < FRAME; sample++) {
                    input.put((short) Math.round(12_000 * Math.sin(leftPhase += leftStep)));
                    input.put((short) Math.round(9_000 * Math.sin(rightPhase += rightStep)));
                }
                input.flip();
                int size = encoder.encode(input, FRAME, encoded);
                packets[sequence] = new byte[size];
                encoded.get(packets[sequence]);
            }
        } finally {
            encoder.close();
        }
        return packets;
    }

    private static void checkDirectionAndSpeed(byte[][] packets) {
        double[] forward = pitch(packets, 1);
        double[] reverse = pitch(packets, -1);
        double[] faster = pitch(packets, 2);
        near(forward[0], 1_040, 60, "Forward playback should visit the newer segment on the left");
        near(forward[1], 1_440, 60, "Forward playback should retain the independent right channel");
        near(reverse[0], 460, 60, "Reverse playback should visit the older segment on the left");
        near(reverse[1], 660, 60, "Reverse playback should visit the older segment on the right");
        near(faster[0], 2_080, 120, "A 2× spin should double the pitch");
        near(faster[1], 2_880, 120, "A 2× spin should double the right-channel pitch");
    }

    private static double[] pitch(byte[][] packets, double rate) {
        try (var scratch = new VocardScratchPcm(); var decoder = new Decode()) {
            prime(scratch, packets);
            int[] crossings = new int[CHANNELS];
            for (int i = 0; i < 7; i++) {
                feed(scratch, packets, PLAYHEAD_START + i);
                ShortBuffer samples = decoder.read(scratch.render(rate, false));
                if (i >= 4) {
                    for (int channel = 0; channel < CHANNELS; channel++) {
                        for (int j = channel + CHANNELS; j < samples.limit(); j += CHANNELS) {
                            if (samples.get(j - CHANNELS) < 0 && samples.get(j) >= 0) {
                                crossings[channel]++;
                            }
                        }
                    }
                }
            }
            return new double[] { crossings[0] * 50.0 / 3, crossings[1] * 50.0 / 3 };
        }
    }

    private static void checkHoldAndRelease(byte[][] packets) {
        try (var scratch = new VocardScratchPcm(); var decoder = new Decode()) {
            prime(scratch, packets);
            double held = 0;
            for (int i = 0; i < 8; i++) {
                feed(scratch, packets, PLAYHEAD_START + i);
                held = rms(decoder.read(scratch.render(0, false)));
            }
            require(held < 100, "A held platter kept playing: RMS " + held);
            double releaseStart = 0;
            double releaseEnd = 0;
            for (int i = 0; i < 4; i++) {
                feed(scratch, packets, PLAYHEAD_START + 8 + i);
                releaseEnd = rms(decoder.read(scratch.render(0, true)));
                if (i == 0) {
                    releaseStart = releaseEnd;
                }
            }
            require(releaseStart < releaseEnd * 0.6 && releaseEnd > 5_000,
                "Releasing the platter did not crossfade back to the source: " + releaseStart + " to " + releaseEnd);
            require(scratch.render(0, true) == null, "The release tail did not end after 80 ms");
        }
    }

    private static void checkPacketRouting(byte[][] packets) throws InterruptedException {
        try (var service = new VocardScratch.Service(true)) {
            var scratch = new VocardScratch(service);
            AudioTrack track = identityTrack();
            AudioTrack replacement = identityTrack();
            Object token = new Object();
            var frame = new MutableAudioFrame(ByteBuffer.allocate(VocardScratch.MAX_PACKET_BYTES));
            frame.setFormat(StandardAudioDataFormats.DISCORD_OPUS);
            frame.setVolume(100);
            for (int i = 1; i < 24; i++) {
                provide(scratch, frame, track, token, i, i, packets[i], true);
            }
            require(scratch.command(replacement, token, -1, false) == VocardScratch.Result.PLAYBACK_UNAVAILABLE,
                "A replacement track borrowed the previous track's history");
            require(scratch.command(track, new Object(), -1, false) == VocardScratch.Result.PLAYBACK_UNAVAILABLE,
                "A replacement token borrowed the previous token's history");
            require(scratch.command(track, token, -1, false) == VocardScratch.Result.ACCEPTED,
                "The gesture was rejected with enough valid history");
            int rendered = 0;
            try (var decoder = new Decode()) {
                for (int i = 24; i < 52; i++) {
                    Thread.sleep(22);
                    var original = packets[i];
                    provide(scratch, frame, track, token, i, i, original, i >= 45);
                    if (!Arrays.equals(frame.getData(), original)) {
                        decoder.read(frame.getData());
                        rendered++;
                    }
                }
            }
            require(rendered >= 3, "The player never received enough processed packets: " + rendered);
            provide(scratch, frame, track, token, 90, 90, packets[90], true);
            require(scratch.command(track, token, 2, false) == VocardScratch.Result.PLAYBACK_UNAVAILABLE,
                "A seek preserved the old scratch history");
            for (int i = 91; i < 108; i++) {
                provide(scratch, frame, track, token, i, i, packets[i], true);
            }
            require(scratch.command(track, token, 2, false) == VocardScratch.Result.ACCEPTED,
                "New history was not available after the seek");
            frame.setVolume(0);
            provide(scratch, frame, track, token, 108, 108, StandardAudioDataFormats.DISCORD_OPUS.silenceBytes(), true);
            require(scratch.command(track, token, 1, false) == VocardScratch.Result.PLAYBACK_UNAVAILABLE,
                "A mute preserved audible scratch history");
            frame.setVolume(100);
            provide(scratch, frame, replacement, token, 109, 1, packets[109], true);
            require(scratch.command(replacement, token, 1, false) == VocardScratch.Result.PLAYBACK_UNAVAILABLE,
                "A new track could start scratch before its own history accumulated");
        }
    }

    private static void provide(VocardScratch scratch, MutableAudioFrame frame, AudioTrack track, Object token,
                                int packet, int time, byte[] original, boolean expectOld) {
        long timecode = time * 20L;
        frame.setTimecode(timecode);
        frame.store(original, 0, original.length);
        scratch.accept(track, token, frame, timecode - 20);
        require(frame.getTimecode() == timecode, "Scratch changed the upstream timecode");
        if (expectOld) {
            require(Arrays.equals(original, frame.getData()), "The original packet changed at packet " + packet);
        }
    }

    private static void checkPlayerProvide(byte[][] packets) throws Exception {
        var plugin = new TrackPrefetchPlugin();
        var manager = new DefaultAudioPlayerManager();
        var wrapped = plugin.prefetchPlayerManagerConfiguration().configure(manager);
        var player = wrapped.createPlayer();
        try {
            var socketPlayer = stub(IPlayer.class, method -> method.equals("getAudioPlayer") ? player : null);
            var session = stub(ISocketContext.class, method -> switch (method) {
                case "getPlayers" -> Map.of(1L, socketPlayer);
                case "getState" -> ISocketContext.State.OPEN;
                default -> null;
            });
            var server = stub(ISocketServer.class, method -> method.equals("getSessions") ? Map.of("test", session) : null);
            var controller = new TrackPrefetchPlugin.PrepareController(server, wrapped);
            var loopback = stub(HttpServletRequest.class, method -> method.equals("getRemoteAddr") ? "127.0.0.1" : null);
            var external = stub(HttpServletRequest.class, method -> method.equals("getRemoteAddr") ? "192.0.2.1" : null);
            require(controller.capabilities(loopback).getBody() instanceof Map<?, ?> capabilities &&
                    Boolean.TRUE.equals(capabilities.get("scratch")),
                    "Scratch capability missing");
            require(controller.capabilities(external).getStatusCode().value() == 403,
                    "Capabilities exposed outside of loopback");
            var mapper = new ObjectMapper();
            var gesture = mapper.readTree("{\"rate\":-1,\"release\":false,\"playbackId\":\"one\"}");
            var release = mapper.readTree("{\"rate\":0,\"release\":true,\"playbackId\":\"one\"}");
            var stringRate = mapper.readTree("{\"rate\":\"-1\",\"release\":false,\"playbackId\":\"one\"}");
            require(controller.scratch("test", 1, gesture, external).getStatusCode().value() == 403,
                "A non-loopback scratch request was accepted");
            require(controller.scratch("test", 1, stringRate, loopback).getStatusCode().value() == 400,
                "Scratch accepted a rate encoded as a string");

            player.startTrack(new TestTrack(packets, "one"), false);
            var frame = new MutableAudioFrame(ByteBuffer.allocate(VocardScratch.MAX_PACKET_BYTES));
            for (int i = 1; i < 24; i++) {
                provide(player, frame);
                require(frame.getTimecode() == i * 20L && Arrays.equals(packets[i], frame.getData()),
                    "Normal DefaultAudioPlayer Opus output changed at " + i);
            }
            require(controller.scratch("test", 1, gesture, loopback).getStatusCode().value() == 202,
                "The actual player did not capture a usable scratch history");
            int replaced = 0;
            for (int i = 24; i < 34; i++) {
                Thread.sleep(22);
                provide(player, frame);
                require(frame.getTimecode() == i * 20L, "The live clock changed during a scratch gesture");
                if (!Arrays.equals(packets[i], frame.getData())) {
                    replaced++;
                }
            }
            require(replaced >= 3, "The actual player never substituted enough frames: " + replaced);
            require(controller.scratch("test", 1, release, loopback).getStatusCode().value() == 202,
                "The actual player did not accept release");
            player.setPaused(true);
            require(!player.provide(frame), "Scratch produced audio during pause");
            require(controller.scratch("test", 1, gesture, loopback).getStatusCode().value() == 409,
                "Scratch accepted a paused player");
            player.setPaused(false);
            player.startTrack(new TestTrack(packets, "two"), false);
            require(controller.scratch("test", 1, gesture, loopback).getStatusCode().value() == 409,
                "A request from the old token was accepted on a replacement track");
            provide(player, frame);
            require(Arrays.equals(packets[(int) (frame.getTimecode() / 20)], frame.getData()),
                "Starting a track preserved the previous scratch tail");
        } finally {
            player.destroy();
            plugin.close();
            manager.shutdown();
        }
    }

    private static void provide(AudioPlayer player, MutableAudioFrame frame) throws InterruptedException {
        long deadline = System.nanoTime() + TimeUnit.SECONDS.toNanos(2);
        while (!player.provide(frame)) {
            require(System.nanoTime() < deadline, "Timed out waiting for the synthetic Opus source");
            Thread.sleep(2);
        }
    }

    private static <T> T stub(Class<T> type, Function<String, Object> methods) {
        return type.cast(Proxy.newProxyInstance(type.getClassLoader(), new Class<?>[] {type},
            (proxy, method, args) -> methods.apply(method.getName())));
    }

    private static final class TestTrack extends BaseAudioTrack {
        private final byte[][] packets;
        private int sequence = 1;

        TestTrack(byte[][] packets, String token) {
            super(new AudioTrackInfo("Opus fixture", "Synthetic", packets.length * 20L, token, false, null));
            this.packets = packets;
            setUserData(Json.Default.parseToJsonElement("{\"playbackId\":\"" + token + "\"}"));
        }

        @Override
        public void process(LocalAudioTrackExecutor executor) {
            executor.executeProcessingLoop(() -> {
                while (sequence < packets.length) {
                    executor.getAudioBuffer().consume(new ImmutableAudioFrame(sequence * 20L, packets[sequence], 100,
                        StandardAudioDataFormats.DISCORD_OPUS));
                    sequence++;
                }
            }, seek -> sequence = Math.max(1, (int) (seek / 20)));
        }
    }

    private static AudioTrack identityTrack() {
        return (AudioTrack) Proxy.newProxyInstance(AudioTrack.class.getClassLoader(),
            new Class<?>[] {AudioTrack.class}, (proxy, method, args) -> {
                throw new AssertionError("Unexpected AudioTrack call " + method.getName());
            });
    }

    private static void prime(VocardScratchPcm scratch, byte[][] packets) {
        for (int sequence = 1; sequence < PLAYHEAD_START; sequence++) {
            feed(scratch, packets, sequence);
        }
    }

    private static void feed(VocardScratchPcm scratch, byte[][] packets, int sequence) {
        byte[] packet = packets[sequence];
        scratch.decode(sequence, packet, 0, packet.length);
    }

    private static final class Decode implements AutoCloseable {
        final OpusDecoder decoder = new OpusDecoder(RATE, CHANNELS);
        final ShortBuffer pcm = pcmBuffer();
        final ByteBuffer packet = packetBuffer();

        ShortBuffer read(byte[] encoded) {
            packet.clear();
            packet.put(encoded).flip();
            require(decoder.decode(packet, pcm) == FRAME, "Replacement packet is not 20 ms of Discord Opus");
            return pcm;
        }

        @Override
        public void close() {
            decoder.close();
        }
    }

    private static ByteBuffer packetBuffer() {
        return ByteBuffer.allocateDirect(VocardScratch.MAX_PACKET_BYTES);
    }

    private static ShortBuffer pcmBuffer() {
        return ByteBuffer.allocateDirect(FRAME * CHANNELS * Short.BYTES).order(ByteOrder.nativeOrder()).asShortBuffer();
    }

    private static double rms(ShortBuffer block) {
        double energy = 0;
        for (int i = 0; i < block.limit(); i++) {
            energy += block.get(i) * (double) block.get(i);
        }
        return Math.sqrt(energy / block.limit());
    }

    private static void near(double actual, double expected, double range, String context) {
        require(Math.abs(actual - expected) <= range, context + " (" + actual + " Hz)");
    }

    private static void require(boolean valid, String context) {
        if (!valid) {
            throw new AssertionError(context);
        }
    }
}
