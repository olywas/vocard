package vocard.prefetch;

import com.fasterxml.jackson.databind.ObjectMapper;
import com.sedmelluq.discord.lavaplayer.filter.FloatPcmAudioFilter;
import com.sedmelluq.discord.lavaplayer.natives.opus.OpusDecoder;
import com.sedmelluq.discord.lavaplayer.natives.opus.OpusEncoder;
import com.sedmelluq.discord.lavaplayer.player.AudioPlayer;
import com.sedmelluq.discord.lavaplayer.player.AudioPlayerManager;
import com.sedmelluq.discord.lavaplayer.player.DefaultAudioPlayerManager;
import com.sedmelluq.discord.lavaplayer.player.event.TrackEndEvent;
import com.sedmelluq.discord.lavaplayer.source.AudioSourceManager;
import com.sedmelluq.discord.lavaplayer.tools.io.MessageOutput;
import com.sedmelluq.discord.lavaplayer.track.AudioItem;
import com.sedmelluq.discord.lavaplayer.track.AudioReference;
import com.sedmelluq.discord.lavaplayer.track.AudioTrack;
import com.sedmelluq.discord.lavaplayer.track.AudioTrackEndReason;
import com.sedmelluq.discord.lavaplayer.track.AudioTrackInfo;
import com.sedmelluq.discord.lavaplayer.track.AudioTrackState;
import com.sedmelluq.discord.lavaplayer.track.InternalAudioTrack;
import com.sedmelluq.discord.lavaplayer.track.BaseAudioTrack;
import com.sedmelluq.discord.lavaplayer.track.playback.ImmutableAudioFrame;
import com.sedmelluq.discord.lavaplayer.track.playback.LocalAudioTrackExecutor;
import com.sedmelluq.discord.lavaplayer.track.playback.MutableAudioFrame;
import dev.arbjerg.lavalink.api.IPlayer;
import dev.arbjerg.lavalink.api.ISocketContext;
import dev.arbjerg.lavalink.api.ISocketServer;
import jakarta.servlet.http.HttpServletRequest;
import java.io.ByteArrayOutputStream;
import java.io.DataInput;
import java.io.DataOutput;
import java.lang.management.ManagementFactory;
import java.lang.reflect.Proxy;
import java.nio.ByteBuffer;
import java.nio.ByteOrder;
import java.nio.ShortBuffer;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.Base64;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.TimeUnit;
import java.util.function.Function;
import kotlinx.serialization.json.Json;
import org.springframework.http.ResponseEntity;

import static com.sedmelluq.discord.lavaplayer.format.StandardAudioDataFormats.DISCORD_OPUS;

public final class VocardCrossfadeCheck {
    private static final int RATE = 48_000;
    private static final int SAMPLES = 960;
    private static final int FIRST = 400;
    private static final int SECOND = 1_000;
    private static final int RECOVERY_FRAMES = 4;
    private static final ObjectMapper JSON = new ObjectMapper();
    private static final HttpServletRequest LOCAL = stub(HttpServletRequest.class,
        method -> method.equals("getRemoteAddr") ? "127.0.0.1" : null);
    private static final HttpServletRequest EXTERNAL = stub(HttpServletRequest.class,
        method -> method.equals("getRemoteAddr") ? "192.0.2.1" : null);

    public static void main(String[] args) throws Exception {
        checkPeakProtectionWithEffects();
        var source = new Fixtures();
        try (var test = new Harness(source)) {
            liveControls(test);
        }
        try (var test = new Harness(source)) {
            signalAndAdoption(test);
        }
        try (var test = new Harness(source)) {
            cancelAtEnd(test);
        }
        try (var test = new Harness(source)) {
            validationAndCancellation(test);
        }
        try (var test = new Harness(source)) {
            adoptIncomingEnd(test);
        }
        try (var test = new Harness(source)) {
            adoptedFinalTrackFinishesNaturally(test);
        }
        try (var test = new Harness(source)) {
            incomingContinuesWithoutOutgoing(test);
        }
        try (var test = new Harness(source)) {
            outgoingHoldsItsGainWhileIncomingStalls(test);
        }
        try (var test = new Harness(source)) {
            outgoingRecoversAfterIncomingTimesOut(test);
        }
        try (var test = new Harness(source)) {
            cancellationDoesNotLoseTailWhileWaitingForAdoption(test);
        }
        try (var test = new Harness(source)) {
            shortenToOutgoing(test);
        }
        try (var test = new Harness(source)) {
            waitForSeekBeforeMixing(test);
        }
        System.out.println("Crossfade Opus signal, 10 ms control, continuity, end and cancellation checks passed.");
    }

    private static void liveControls(Harness test) throws Exception {
        test.start("controls");
        try (var decode = new Decode()) {
            // After the first packet, Koe immediately asks for the rest of the 600 ms burst.
            for (int i = 1; i < 30; i++) {
                require(test.player.provide(test.frame), "Startup burst inserted silence at frame " + i);
                require(test.frame.getTimecode() == 20L * i, "Startup changed the playhead");
            }
            int frame = 30;
            for (int volume : new int[]{100, 35, 0, 100}) {
                test.player.setVolume(volume);
                for (int i = 0; i < 12; i++) {
                    test.provide();
                    require(test.frame.getTimecode() == 20L * frame++, "Volume changed the playhead");
                    decode.accept(test.frame.getData());
                }
                double peak = decode.level(FIRST);
                require(volume == 0 ? peak < 200 : volume == 35 ? peak > 1_000 && peak < 6_000 : peak > 8_000,
                    "Volume did not reach the output without a queue rebuild: " + volume + " " + peak);
            }
            var calls = new java.util.concurrent.atomic.AtomicInteger();
            test.player.setFilterFactory((track, format, output) -> {
                calls.incrementAndGet();
                return List.of();
            });
            for (int i = 0; i < 4; i++) {
                test.provide();
                require(test.frame.getTimecode() == 20L * frame++, "Effect changed the playhead");
            }
            require(calls.get() > 0, "Effect waited for the source buffer");
            test.player.setFilterFactory(null);
        }
    }

    private static void checkPeakProtectionWithEffects() throws Exception {
        var quiet = mixEffectPackets(0.35f);
        var loud = mixEffectPackets(0.89f);
        require(quiet.clippedSamples == 0 && quiet.peak > 13_400 && quiet.peak < 17_100,
            "The headroom protection changed normal equal-power mixing: " + quiet.peak);
        require(loud.soloPeak < 32_000 && loud.soloPeak > 26_000,
            "The loud fixture must be close to full scale without clipping each input: " + loud.soloPeak);
        require(loud.peak < 32_700 && loud.clippedSamples == 0,
            "Joining two hot tracks clipped after effects: " + loud);
        require(loud.stereoRatio > 0.51 && loud.stereoRatio < 0.58,
            "The headroom protection changed the stereo balance: " + loud.stereoRatio);
    }

    private record MixMeasurement(int peak, int soloPeak, int clippedSamples, double stereoRatio) {}

    private static MixMeasurement mixEffectPackets(float amplitude) throws Exception {
        int count = 50;
        int durationMs = count * 20;
        byte[][] data = packetsWithEffects(amplitude, count);
        var outgoing = new MutableAudioFrame(ByteBuffer.allocate(4_096));
        var incoming = new MutableAudioFrame(ByteBuffer.allocate(4_096));
        var target = new MutableAudioFrame(ByteBuffer.allocate(4_096));
        var clock = ManagementFactory.getThreadMXBean();
        var nanoseconds = new long[count];

        int peak = 0;
        int soloPeak = 0;
        int clipped = 0;
        double leftPower = 0;
        double rightPower = 0;
        try (var mixer = new VocardCrossfadePcm(); var mixed = new Decode(); var solo = new Decode()) {
            mixer.start();
            for (int index = 0; index < count; index++) {
                setPacket(outgoing, data[index], index);
                setPacket(incoming, data[index], index);
                long started = clock.getCurrentThreadCpuTime();
                mixer.mix(target, outgoing, incoming, index * 20, durationMs);
                nanoseconds[index] = clock.getCurrentThreadCpuTime() - started;
                require(target.getTimecode() == 20L * index && target.getFormat().equals(DISCORD_OPUS),
                    "The mixer changed the frame count, order or voice format");
                mixed.accept(target.getData());
                solo.accept(data[index]);
                if (index >= 15 && index < 35) {
                    for (int sample = 0; sample < SAMPLES; sample++) {
                        int left = mixed.pcm.get(sample * 2);
                        int right = mixed.pcm.get(sample * 2 + 1);
                        int level = Math.max(Math.abs(left), Math.abs(right));
                        peak = Math.max(peak, level);
                        soloPeak = Math.max(soloPeak, Math.abs((int) solo.pcm.get(sample * 2)));
                        clipped += level >= 32_760 ? 1 : 0;
                        leftPower += (double) left * left;
                        rightPower += (double) right * right;
                    }
                }
            }
        }
        Arrays.sort(nanoseconds);
        var measurement = new MixMeasurement(peak, soloPeak, clipped, Math.sqrt(rightPower / leftPower));
        System.out.printf(Locale.ROOT,
            "Mix FX amplitude %.2f: %s, %d Opus packets / %d ms, CPU p50 %.3f, p95 %.3f, max %.3f ms%n",
            amplitude, measurement, count, durationMs, nanoseconds[count / 2] / 1e6,
            nanoseconds[(int) (count * 0.95)] / 1e6, nanoseconds[count - 1] / 1e6);
        return measurement;
    }

    private static void setPacket(MutableAudioFrame frame, byte[] data, int index) {
        frame.store(data, 0, data.length);
        frame.setFormat(DISCORD_OPUS);
        frame.setVolume(100);
        frame.setTimecode(index * 20L);
    }

    private static byte[][] packetsWithEffects(float amplitude, int count) throws InterruptedException {
        var packets = new byte[count][];
        var pcm = samples();
        var bytes = ByteBuffer.allocateDirect(4_096);
        var input = new float[2][SAMPLES];
        var fx = Json.Default.parseToJsonElement("""
            {"durationMs":1,"from":{},"to":{"lowPass":{"smoothing":4},
              "tremolo":{"frequency":0.7,"depth":0.07}}}
            """);
        var encoder = new OpusEncoder(RATE, 2, 10);
        try {
            var filter = new VocardFxExtension().build(fx, DISCORD_OPUS, new FloatPcmAudioFilter() {
                int next;

                @Override public void process(float[][] block, int offset, int length) {
                    for (int end = offset + length; offset < end; offset++) {
                        pcm.put((short) Math.round(block[0][offset] * Short.MAX_VALUE));
                        pcm.put((short) Math.round(block[1][offset] * Short.MAX_VALUE));
                        if (!pcm.hasRemaining()) {
                            pcm.flip();
                            byte[] data = new byte[encoder.encode(pcm, SAMPLES, bytes)];
                            bytes.get(data);
                            packets[next++] = data;
                            pcm.clear();
                        }
                    }
                }

                @Override public void seekPerformed(long requested, long provided) {}
                @Override public void flush() {}
                @Override public void close() {}
            });
            try {
                for (int index = 0; index < count; index++) {
                    for (int sample = 0; sample < SAMPLES; sample++) {
                        float value = (float) (amplitude * Math.sin(2 * Math.PI * FIRST * sample / RATE));
                        input[0][sample] = value;
                        input[1][sample] = value * 0.55f;
                    }
                    filter.process(input, 0, SAMPLES);
                }
            } finally {
                filter.close();
            }
        } finally {
            encoder.close();
        }
        require(Arrays.stream(packets).noneMatch(java.util.Objects::isNull),
            "The effects fixture did not produce all its Opus packets");
        return packets;
    }

    private static void signalAndAdoption(Harness test) throws Exception {
        test.player.setFilterFactory((track, format, output) -> List.of());
        AudioTrack outgoing = test.start("a");
        AudioTrack successor = test.track("b", "B");
        try (var decoder = new Decode()) {
            for (int index = 0; index < 14; index++) {
                test.provide();
                byte[] original = test.source.first[(int) (test.frame.getTimecode() / 20)];
                require(Arrays.equals(test.frame.getData(), original), "Warming changed passthrough before the mix");
                decoder.accept(test.frame.getData());
            }
            double outgoingLevel = decoder.rms();
            long start = outgoing.getPosition();
            test.begin("b", 1010);
            require(number(test.status(), "elapsedMs") == 0, "Polling advanced the mixer without an audio packet");
            double firstMixLevel = Double.POSITIVE_INFINITY;
            for (int index = 0; index < 51; index++) {
                test.provide();
                decoder.accept(test.frame.getData());
                if (index < 3) {
                    firstMixLevel = Math.min(firstMixLevel, decoder.rms());
                }
                if (index == 11) {
                    test.player.setFilterFactory((track, format, output) -> List.of());
                }
                if (index == 24) {
                    require(phase(test.post("b", 1010, "A", LOCAL)).equals("mix"), "POST restarted the mix");
                    require(number(test.status(), "elapsedMs") == 500, "Clock did not follow 25 output packets");
                    double first = decoder.level(FIRST);
                    double second = decoder.level(SECOND);
                    require(first > 4_000 && second > 4_000 && Math.abs(first - second) < 1_800,
                        "Expected both tones at equal power in the middle: " + first + " / " + second);
                    System.out.printf(java.util.Locale.ROOT, "Midpoint amplitudes: A %.1f, B %.1f%n", first, second);
                }
            }
            // The decoded energy of an isolated sine depends on phase across the codec boundary.
            // This threshold guards the measured 400 Hz case. The UDP check has a separate absolute threshold.
            require(firstMixLevel >= outgoingLevel * 0.60,
                "Opus dipped at the first mixer packets: RMS " + firstMixLevel + " versus " + outgoingLevel);
            System.out.printf(java.util.Locale.ROOT, "Entry RMS: baseline %.1f, minimum %.1f%n", outgoingLevel, firstMixLevel);
            require(outgoing.getPosition() == start + 1020, "A did not continue from its live playhead");
            Map<?, ?> complete = body(test.status());
            require("complete".equals(complete.get("phase")) && ((Number) complete.get("elapsedMs")).intValue() == 1010,
                "A 1010 ms transition did not complete at the requested precision");
            test.provide();
            long before = number(test.status(), "positionMs");
            require(before >= 1000, "B did not advance before adoption");
            require(test.player.startTrack(successor, false), "Standard track update rejected B");
            require(test.player.getPlayingTrack() != successor && test.player.getPlayingTrack().getPosition() == before,
                "The update restarted B instead of adopting its running executor");
            test.provide();
            require(test.frame.getTimecode() == before + 20, "The first adopted packet jumped or repeated");
            decoder.accept(test.frame.getData());
            require(decoder.level(SECOND) > 5_000 && decoder.level(FIRST) < 400,
                "Adopted output did not continue cleanly with B");
            AudioTrack adopted = test.player.getPlayingTrack();
            require(test.player.startTrack(test.track("b", "B"), false) && test.player.getPlayingTrack() == adopted,
                "Retrying the PATCH restarted B");
            require(test.ends.equals(List.of(AudioTrackEndReason.REPLACED)), "A ended twice or independently of adoption");
        }
    }

    private static void cancelAtEnd(Harness test) throws Exception {
        test.start("near-end");
        test.begin("b", 1000);
        for (int index = 0; index < 50; index++) {
            test.provide();
        }
        require(phase(test.status()).equals("complete") && test.ends.isEmpty(),
            "Natural end of A interrupted the transition while B still had audio");
        require(test.delete("A").getStatusCode().value() == 204, "Cancellation failed after mix completion");
        require(test.ends.equals(List.of(AudioTrackEndReason.FINISHED)), "Cancellation lost the natural end of A");
        require(!test.player.provide(test.frame), "B leaked after a cancellation");
    }

    private static void validationAndCancellation(Harness test) throws Exception {
        AudioTrack outgoing = test.start("a");
        var mismatch = test.post("b", 1000, "B", LOCAL);
        require(mismatch.getStatusCode().value() == 409, "Rejected neither stale nor foreign ID");
        String incident = mismatch.getHeaders().getFirst("X-Vocard-Incident");
        String engineCode = mismatch.getHeaders().getFirst("X-Vocard-Error");
        require("CROSSFADE_PLAYBACK_MISMATCH".equals(engineCode) && incident != null &&
            incident.replace("-", "").matches("[a-f0-9]{12}4[a-f0-9]{3}[89ab][a-f0-9]{15}") &&
            Map.of("code", engineCode, "incidentId", incident).equals(mismatch.getBody()),
            "The HTTP 409 did not carry a matching engine code and incident in its headers and body");
        require(test.post("b", 1001, "A", LOCAL).getStatusCode().value() == 400, "Accepted sub-10 ms step");
        require(test.post("b", 1000, "A", EXTERNAL).getStatusCode().value() == 403, "Accepted external access");
        require(test.post("short-b", 1000, "A", LOCAL).getStatusCode().value() == 409, "Accepted a clip too short to adopt");
        test.begin("b", 1000);
        test.provide();
        require(test.controller.cancel("test", 1, LOCAL).getStatusCode().value() == 204 && phase(test.status()).equals("mix"),
            "Ordinary prefetch cancellation affected an active crossfade");
        long before = outgoing.getPosition();
        require(test.delete("B").getStatusCode().value() == 409 && phase(test.status()).equals("mix"),
            "A stale cancellation affected the active transition");
        require(test.delete("A").getStatusCode().value() == 204, "Original transition could not be cancelled");
        test.provide();
        require(outgoing == test.player.getPlayingTrack() && outgoing.getPosition() == before + 20,
            "Cancelling the mix did not resume A from the current position");
    }

    private static void adoptIncomingEnd(Harness test) throws Exception {
        test.start("a");
        test.begin("barely-b", 1000);
        for (int i = 0; i < 52; i++) {
            test.provide();
        }
        require(!test.player.provide(test.frame), "A returned to output after B ended");
        require(phase(test.status()).equals("complete"), "The end of B erased its completed handoff");
        var decoded = test.track("barely-b", "B");
        test.player.startTrack(decoded, false);
        require(test.player.getPlayingTrack() != decoded, "A short B was restarted at adoption");
        require(!test.player.provide(test.frame), "The ended B produced a second copy of its audio");
        require(test.ends.equals(List.of(AudioTrackEndReason.REPLACED, AudioTrackEndReason.FINISHED)),
            "B did not emit exactly one end event after adoption");
    }

    private static void adoptedFinalTrackFinishesNaturally(Harness test) throws Exception {
        test.start("a");
        test.begin("barely-b", 1000);
        for (int i = 0; i < 50; i++) {
            test.provide();
        }
        test.player.startTrack(test.track("barely-b", "B"), false);
        for (int i = 50; i < 52; i++) {
            test.provide();
            require(test.frame.getTimecode() == 20L * i, "Adoption skipped the tail of the final track");
        }
        test.awaitEnd();
        require(test.ends.equals(List.of(AudioTrackEndReason.REPLACED, AudioTrackEndReason.FINISHED)),
            "The final track did not end exactly once");
    }

    private static void shortenToOutgoing(Harness test) throws Exception {
        AudioTrack outgoing = test.start("tempo-a");
        require(test.post("b", 1000, "A", LOCAL, 5.1).getStatusCode().value() == 400, "Accepted invalid tempo");
        require(test.post("barely-b", 1000, "A", LOCAL, 2.0).getStatusCode().value() == 409,
            "B was too short at the requested tempo");
        require(phase(test.post("barely-b", 1000, "A", LOCAL, 1.0)).equals("preparing"),
            "B was not prepared at the original tempo");
        var shortTrack = test.post("barely-b", 1000, "A", LOCAL, 2.0);
        require(shortTrack.getStatusCode().value() == 409 && shortTrack.getBody() instanceof Map<?, ?> problem &&
            "CROSSFADE_TRACK_TOO_SHORT".equals(problem.get("code")), "A tempo change skipped rechecking B's length");
        require(test.delete("A").getStatusCode().value() == 204, "Failed to clear the rejected preparation");
        require(phase(test.post("b", 1000, "A", LOCAL, 1.0)).equals("preparing"), "Failed to prepare at tempo 1");
        for (int i = 0; i < 10; i++) {
            test.provide();
        }
        require(outgoing.getPosition() == 200, "The outgoing fixture did not advance while preparing");
        long deadline = System.nanoTime() + TimeUnit.SECONDS.toNanos(2);
        ResponseEntity<?> response;
        do {
            require(System.nanoTime() < deadline, "Timed out waiting for B at tempo 2");
            response = test.post("b", 1000, "A", LOCAL, 2.0);
            Thread.sleep(5);
        } while (phase(response).equals("preparing"));
        require(number(response, "phaseDurationMs") == 500, "Used the original time in place of A's remaining 500 ms");
        for (int i = 0; i < 25; i++) {
            test.provide();
        }
        response = test.post("b", 1000, "A", LOCAL, 1.5);
        require(phase(response).equals("complete") && number(response, "elapsedMs") == 500,
            "Mix time or POST retry did not retain the shortened length");
    }

    private static void incomingContinuesWithoutOutgoing(Harness test) throws Exception {
        AudioTrack outgoing = test.start("gap-a");
        test.begin("b", 1000);
        try (var decoder = new Decode()) {
            for (int i = 0; i < 55; i++) {
                test.provide();
                decoder.accept(test.frame.getData());
            }
            require(outgoing.getPosition() == 800, "The outgoing fixture did not stall at 800 ms");
            require(phase(test.status()).equals("complete") && number(test.status(), "positionMs") == 1080,
                "A stall stopped ready B before or after completion");
            require(decoder.level(SECOND) > 8000 && decoder.level(FIRST) < 400,
                "Audio fell back to the stalled outgoing track");
            test.player.startTrack(test.track("b", "B"), false);
            test.provide();
            require(test.frame.getTimecode() == 1100, "B resumed from the wrong playhead");
        }
    }

    private static void outgoingHoldsItsGainWhileIncomingStalls(Harness test) throws Exception {
        test.start("a");
        test.begin("gap-b", 1600);
        try (var decoder = new Decode()) {
            for (int i = 0; i < 55; i++) {
                test.provide();
                decoder.accept(test.frame.getData());
            }
            require(phase(test.status()).equals("mix") && number(test.status(), "elapsedMs") == 1000,
                "The mix clock advanced during a gap in B");
            double held = decoder.level(FIRST);
            require(held > 4900 && held < 8100 && decoder.level(SECOND) < 500,
                "A did not stay at approximately 56% gain during a gap in B: " + held);
            CountDownLatch resumed = test.source.released("gap-b");
            test.source.open("gap-b").countDown();
            require(resumed.await(2, TimeUnit.SECONDS), "B did not buffer the recovery frames");
            for (int i = 0; i < RECOVERY_FRAMES; i++) {
                test.provide();
                decoder.accept(test.frame.getData());
            }
            require(number(test.status(), "elapsedMs") == 1080 && decoder.level(SECOND) > 8000 &&
                Math.abs(decoder.level(FIRST) - held) < 1600, "Recovery did not resume the last gain envelope");
        }
    }

    private static void outgoingRecoversAfterIncomingTimesOut(Harness test) throws Exception {
        test.start("a");
        test.begin("timeout-b", 1600);
        try (var decoder = new Decode()) {
            for (int i = 0; i < 55; i++) {
                test.provide();
                decoder.accept(test.frame.getData());
            }
            require(number(test.status(), "elapsedMs") == 1000, "The incoming timeout fixture did not stall");
            long deadline = System.nanoTime() + TimeUnit.SECONDS.toNanos(2);
            ResponseEntity<?> status;
            do {
                require(System.nanoTime() < deadline, "The incoming stall did not time out");
                Thread.sleep(25);
                status = test.status();
            } while (status.getStatusCode().is2xxSuccessful());
            require(status.getBody() instanceof Map<?, ?> problem && "CROSSFADE_OUTPUT_TIMEOUT".equals(problem.get("code")),
                "The stall produced an unrelated error");
            test.provide();
            decoder.accept(test.frame.getData());
            require(decoder.level(FIRST) < 9500, "Timeout jumped immediately to the full outgoing level");
            for (int i = 0; i < 5; i++) {
                test.provide();
                decoder.accept(test.frame.getData());
            }
            require(decoder.level(FIRST) > 10500 && decoder.level(SECOND) < 500,
                "The outgoing track did not recover to full level after the timeout");
        }
    }

    private static void cancellationDoesNotLoseTailWhileWaitingForAdoption(Harness test) throws Exception {
        AudioTrack outgoing = test.start("tempo-a");
        test.begin("timeout-b", 1000);
        for (int i = 0; i < 50; i++) {
            test.provide();
        }
        require(phase(test.status()).equals("complete"), "The fixture did not reach the handoff");
        long before = outgoing.getPosition();
        for (int i = 0; i < 5; i++) {
            require(!test.player.provide(test.frame), "B unexpectedly provided audio during the handoff gap");
        }
        require(test.delete("A").getStatusCode().value() == 204, "Cancellation failed");
        require(test.player.getPlayingTrack() == outgoing, "The canceled successor replaced A");
        for (long position = before + 20; position <= 1180; position += 20) {
            test.provide();
            require(test.frame.getTimecode() == position, "The mixer discarded A's tail while B had no audio");
        }
        test.awaitEnd();
        require(test.ends.equals(List.of(AudioTrackEndReason.FINISHED)), "A did not finish once after cancellation");
    }

    private static void waitForSeekBeforeMixing(Harness test) throws Exception {
        String outgoingId = "seek-a";
        String incomingId = "seek-b";
        String retryId = "seek-retry-b";
        test.manager.setUseSeekGhosting(true);
        AudioTrack outgoing = test.start(outgoingId);
        outgoing.setPosition(5_300);
        try {
            require(test.source.released(outgoingId).await(2, TimeUnit.SECONDS),
                "A did not enter its asynchronous seek");
            var executor = (LocalAudioTrackExecutor) ((InternalAudioTrack) outgoing).getActiveExecutor();
            require(executor.getState() == AudioTrackState.SEEKING && executor.getAudioBuffer().hasClearOnInsert(),
                "Seek and retained pre-seek audio were not active");
            require(phase(test.post(incomingId, 2_000, "A", LOCAL)).equals("preparing"),
                "Crossfade did not prepare while seeking");
            require(test.source.released(incomingId).await(2, TimeUnit.SECONDS), "B did not preroll");
            test.player.provide(test.frame);
            require(phase(test.status()).equals("preparing") &&
                phase(test.post(incomingId, 2_000, "A", LOCAL)).equals("preparing"),
                "Crossfade started with old A audio or was discarded by the audio thread");

            require(test.delete("A").getStatusCode().value() == 204, "The pending crossfade did not cancel");
            require(test.status().getStatusCode().value() == 409 && test.player.getPlayingTrack() == outgoing,
                "Cancellation did not clear the pending mix or replaced A");

            require(phase(test.post(retryId, 2_000, "A", LOCAL)).equals("preparing"),
                "The canceled preparation could not be restarted");
            require(test.source.released(retryId).await(2, TimeUnit.SECONDS), "The restarted B did not preroll");
            test.source.open(outgoingId).countDown();
            long deadline = System.nanoTime() + TimeUnit.SECONDS.toNanos(2);
            while (executor.getState() == AudioTrackState.SEEKING || executor.getAudioBuffer().hasClearOnInsert()) {
                require(System.nanoTime() < deadline, "A did not decode new audio");
                Thread.sleep(2);
            }
            require(outgoing.getPosition() < 5_300, "The fixture consumed post-seek audio before the audio poll");
            require(phase(test.post(retryId, 2_000, "A", LOCAL)).equals("preparing"),
                "Crossfade used A's stale position before the first post-seek audio poll");
            do {
                test.provide();
                require(System.nanoTime() < deadline, "A did not provide post-seek audio");
            } while (test.frame.getTimecode() < 5_300);

            ResponseEntity<?> active;
            do {
                active = test.post(retryId, 2_000, "A", LOCAL);
                require(System.nanoTime() < deadline, "Crossfade did not start after new audio");
                if (phase(active).equals("preparing")) Thread.sleep(5);
            } while (phase(active).equals("preparing"));
            long shortened = number(active, "phaseDurationMs");
            require(phase(active).equals("mix") && shortened == outgoing.getDuration() - test.frame.getTimecode(),
                "The mix did not shorten to A's actual remaining duration: " + shortened);
            System.out.printf("Crossfade prepared during seek, canceled, and restarted for %d ms.%n", shortened);
        } finally {
            test.source.open(outgoingId).countDown();
        }
    }

    private static Map<?, ?> body(ResponseEntity<?> response) {
        require(response.getStatusCode().is2xxSuccessful(), "Unexpected response " + response);
        return (Map<?, ?>) response.getBody();
    }

    private static String phase(ResponseEntity<?> response) {
        return (String) body(response).get("phase");
    }

    private static long number(ResponseEntity<?> response, String name) {
        return ((Number) body(response).get(name)).longValue();
    }

    private static final class Harness implements AutoCloseable {
        final TrackPrefetchPlugin plugin = new TrackPrefetchPlugin();
        final DefaultAudioPlayerManager manager = new DefaultAudioPlayerManager();
        final AudioPlayerManager wrapped = plugin.prefetchPlayerManagerConfiguration().configure(manager);
        final AudioPlayer player = wrapped.createPlayer();
        final MutableAudioFrame frame = new MutableAudioFrame(ByteBuffer.allocate(4_096));
        final List<AudioTrackEndReason> ends = new ArrayList<>();
        final Fixtures source;
        final TrackPrefetchPlugin.PrepareController controller;

        Harness(Fixtures source) {
            this.source = source;
            manager.registerSourceManager(source);
            var socketPlayer = stub(IPlayer.class, method -> method.equals("getAudioPlayer") ? player : null);
            var session = stub(ISocketContext.class, method -> switch (method) {
                case "getPlayers" -> Map.of(1L, socketPlayer);
                case "getState" -> ISocketContext.State.OPEN;
                default -> null;
            });
            var server = stub(ISocketServer.class, method -> method.equals("getSessions") ? Map.of("test", session) : null);
            controller = new TrackPrefetchPlugin.PrepareController(server, wrapped);
            player.addListener(event -> {
                if (event instanceof TrackEndEvent end) {
                    ends.add(end.endReason);
                }
            });
            Object capabilities = controller.capabilities(LOCAL).getBody();
            require(capabilities instanceof Map<?, ?> flags && Boolean.TRUE.equals(flags.get("crossfade")),
                "Missing crossfade capability");
        }

        AudioTrack track(String id, String token) {
            AudioTrack track = source.track(id);
            track.setUserData(Json.Default.parseToJsonElement("{\"playbackId\":\"" + token + "\"}"));
            return track;
        }

        AudioTrack start(String id) throws InterruptedException {
            AudioTrack outgoing = track(id, "A");
            player.startTrack(outgoing, false);
            provide();
            return outgoing;
        }

        void provide() throws InterruptedException {
            long deadline = System.nanoTime() + TimeUnit.SECONDS.toNanos(2);
            while (!player.provide(frame)) {
                require(System.nanoTime() < deadline, "Timed out waiting for an audio packet");
                Thread.sleep(2);
            }
        }

        void awaitEnd() throws InterruptedException {
            long deadline = System.nanoTime() + TimeUnit.SECONDS.toNanos(2);
            while (player.getPlayingTrack() != null) {
                require(!player.provide(frame), "The last track replayed audio past its end");
                require(System.nanoTime() < deadline, "The final track did not finish");
                Thread.sleep(2);
            }
        }

        void begin(String id, int duration) throws Exception {
            long deadline = System.nanoTime() + TimeUnit.SECONDS.toNanos(2);
            require(phase(post(id, duration, "A", LOCAL)).equals("preparing"), "First request did not prepare B");
            while (phase(post(id, duration, "A", LOCAL)).equals("preparing")) {
                require(System.nanoTime() < deadline, "B never became ready");
                Thread.sleep(5);
            }
            require(phase(status()).equals("mix"), "Ready B never started mixing");
        }

        ResponseEntity<?> post(String id, int duration, String token, HttpServletRequest request) throws Exception {
            return post(id, duration, token, request, null);
        }

        ResponseEntity<?> post(String id, int duration, String token, HttpServletRequest request, Double tempo) throws Exception {
            var bytes = new ByteArrayOutputStream();
            wrapped.encodeTrack(new MessageOutput(bytes), source.track(id));
            var payload = JSON.createObjectNode().put("playbackId", token)
                .put("encodedTrack", Base64.getEncoder().encodeToString(bytes.toByteArray()))
                .put("volume", 100).put("durationMs", duration);
            if (tempo != null) {
                payload.put("tempo", tempo);
            }
            return controller.startCrossfade("test", 1L, payload, request);
        }

        ResponseEntity<?> status() throws Exception {
            return controller.crossfadeStatus("test", 1L, "A", LOCAL);
        }

        ResponseEntity<?> delete(String token) throws Exception {
            return controller.cancelCrossfade("test", 1L, token, LOCAL);
        }

        @Override
        public void close() {
            player.destroy();
            plugin.close();
            manager.shutdown();
        }
    }

    private static final class Fixtures implements AudioSourceManager {
        final byte[][] first = packets(FIRST);
        final byte[][] second = packets(SECOND);
        private final ConcurrentHashMap<String, CountDownLatch> gates = new ConcurrentHashMap<>();
        private final ConcurrentHashMap<String, CountDownLatch> released = new ConcurrentHashMap<>();

        CountDownLatch open(String id) { return gates.computeIfAbsent(id, key -> new CountDownLatch(1)); }
        CountDownLatch released(String id) { return released.computeIfAbsent(id, key -> new CountDownLatch(1)); }

        AudioTrack track(String id) {
            int count = switch (id) {
                case "short-b" -> 40;
                case "barely-b" -> 52;
                case "tempo-a" -> 60;
                default -> 300;
            };
            var info = new AudioTrackInfo("Fixture " + id, "Synthetic", count * 20L, id, false, null);
            return decodeTrack(info, null);
        }

        @Override public String getSourceName() { return "youtube"; }
        @Override public AudioItem loadItem(AudioPlayerManager manager, AudioReference reference) { return null; }
        @Override public boolean isTrackEncodable(AudioTrack track) { return true; }
        @Override public void encodeTrack(AudioTrack track, DataOutput out) {}
        @Override public AudioTrack decodeTrack(AudioTrackInfo info, DataInput in) {
            return new BaseAudioTrack(info) {
                int sequence;

                @Override public AudioSourceManager getSourceManager() { return Fixtures.this; }
                @Override public void process(LocalAudioTrackExecutor executor) {
                    byte[][] data = info.identifier.endsWith("b") ? second : first;
                    executor.executeProcessingLoop(() -> {
                        int count = "near-end".equals(info.identifier) ? 20 : (int) (info.length / 20);
                        int stallAt = switch (info.identifier) {
                            case "gap-a" -> 41;
                            case "gap-b", "timeout-b" -> 50;
                            default -> -1;
                        };
                        while (sequence < count) {
                            if (sequence == stallAt) {
                                open(info.identifier).await();
                            }
                            var format = executor.getProcessingContext().outputFormat;
                            if ("controls".equals(info.identifier) && !format.equals(DISCORD_OPUS)) {
                                var pcm = ByteBuffer.allocate(SAMPLES * 4).order(ByteOrder.LITTLE_ENDIAN);
                                for (int n = 0; n < SAMPLES; n++) {
                                    short value = (short) (12_000 * Math.sin(2 * Math.PI * FIRST * n / RATE));
                                    pcm.putShort(value).putShort(value);
                                }
                                executor.getAudioBuffer().consume(new ImmutableAudioFrame(sequence * 20L,
                                    pcm.array(), 100, format));
                            } else {
                                executor.getAudioBuffer().consume(new ImmutableAudioFrame(sequence * 20L,
                                    data[sequence], 100, DISCORD_OPUS));
                            }
                            // The test consumes four frames without a real-time clock. Signal only
                            // after all four are queued, even if the producer is preempted after one.
                            if ("gap-b".equals(info.identifier) && sequence == stallAt + RECOVERY_FRAMES - 1) {
                                released(info.identifier).countDown();
                            }
                            sequence++;
                            if (sequence == 53 && info.identifier.startsWith("seek-") && info.identifier.endsWith("-b")) {
                                released(info.identifier).countDown();
                            }
                        }
                    }, seek -> {
                        if ("seek-a".equals(info.identifier)) {
                            released(info.identifier).countDown();
                            open(info.identifier).await();
                        }
                        sequence = (int) (seek / 20);
                    });
                }
            };
        }
        @Override public void shutdown() {}
    }

    private static byte[][] packets(int frequency) {
        byte[][] packets = new byte[300][];
        ShortBuffer pcm = samples();
        var bytes = ByteBuffer.allocateDirect(4_096);
        var encoder = new OpusEncoder(RATE, 2, 10);
        try {
            for (int packet = 0; packet < packets.length; packet++) {
                pcm.clear();
                for (int i = 0; i < SAMPLES; i++) {
                    short value = (short) (12_000 * Math.sin(2 * Math.PI * frequency * i / RATE));
                    pcm.put(value).put(value);
                }
                pcm.flip();
                packets[packet] = new byte[encoder.encode(pcm, SAMPLES, bytes)];
                bytes.get(packets[packet]);
            }
        } finally {
            encoder.close();
        }
        return packets;
    }

    private static ShortBuffer samples() {
        return ByteBuffer.allocateDirect(SAMPLES * 2 * Short.BYTES).order(ByteOrder.nativeOrder()).asShortBuffer();
    }

    private static final class Decode implements AutoCloseable {
        final OpusDecoder decoder = new OpusDecoder(RATE, 2);
        final ShortBuffer pcm = samples();
        final ByteBuffer packet = ByteBuffer.allocateDirect(4_096);

        void accept(byte[] bytes) {
            packet.clear();
            packet.put(bytes).flip();
            require(decoder.decode(packet, pcm) == SAMPLES, "Output is not a 20 ms Discord frame");
        }

        double level(int frequency) {
            double inPhase = 0;
            double quadrature = 0;
            for (int i = 0; i < SAMPLES; i++) {
                double angle = 2 * Math.PI * frequency * i / RATE;
                inPhase += pcm.get(i * 2) * Math.cos(angle);
                quadrature += pcm.get(i * 2) * Math.sin(angle);
            }
            return Math.hypot(inPhase, quadrature) * 2 / SAMPLES;
        }

        double rms() {
            double squares = 0;
            for (int i = 0; i < SAMPLES; i++) {
                double sample = pcm.get(i * 2);
                squares += sample * sample;
            }
            return Math.sqrt(squares / SAMPLES);
        }

        @Override public void close() { decoder.close(); }
    }

    private static <T> T stub(Class<T> type, Function<String, Object> methods) {
        return type.cast(Proxy.newProxyInstance(type.getClassLoader(), new Class<?>[] {type},
            (proxy, method, args) -> methods.apply(method.getName())));
    }

    private static void require(boolean condition, String reason) {
        if (!condition) {
            throw new AssertionError(reason);
        }
    }
}
