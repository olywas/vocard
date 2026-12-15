package vocard.prefetch;

import com.github.natanbc.lavadsp.timescale.TimescalePcmAudioFilter;
import com.sedmelluq.discord.lavaplayer.filter.PcmFilterFactory;
import com.sedmelluq.discord.lavaplayer.natives.opus.OpusDecoder;
import com.sedmelluq.discord.lavaplayer.player.AudioConfiguration;
import com.sedmelluq.discord.lavaplayer.player.AudioPlayerOptions;
import com.sedmelluq.discord.lavaplayer.track.playback.AudioFrame;
import com.sedmelluq.discord.lavaplayer.track.playback.AudioFrameBuffer;
import com.sedmelluq.discord.lavaplayer.track.playback.ImmutableAudioFrame;
import java.nio.ByteBuffer;
import java.nio.ByteOrder;
import java.nio.ShortBuffer;
import java.util.ArrayList;
import java.util.List;
import java.util.Locale;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.FutureTask;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.TimeoutException;
import java.util.concurrent.atomic.AtomicBoolean;
import java.util.function.LongFunction;
import kotlinx.serialization.json.Json;

import static com.sedmelluq.discord.lavaplayer.format.StandardAudioDataFormats.DISCORD_OPUS;
import static com.sedmelluq.discord.lavaplayer.format.StandardAudioDataFormats.DISCORD_PCM_S16_LE;

public final class VocardLiveCheck {
    private static final int FRAME_MS = 20;
    private static final long WAIT_SECONDS = 8;

    public static void main(String[] args) throws Exception {
        var failures = new ArrayList<String>();
        check(failures, "dry audio and seek", VocardLiveCheck::checkSeek);
        check(failures, "loud audio after seek", VocardLiveCheck::checkLoudSeek);
        check(failures, "seek during the DSP tail", VocardLiveCheck::checkSeekDuringTail);
        check(failures, "completed Nightcore exit survives repeated seeks", () -> checkNightcoreSeek(false));
        check(failures, "completed Nightcore entry survives repeated seeks", () -> checkNightcoreSeek(true));
        check(failures, "Nightcore exit keeps its progress during a seek", VocardLiveCheck::checkNightcoreFadeProgress);
        for (var effect : Effect.values()) {
            check(failures, effect + " short tail", () -> checkDuration(effect, 0.8, 5));
            check(failures, effect + " 100 frames at 0.8", () -> checkDuration(effect, 0.8, 100));
            check(failures, effect + " 100 frames at 1.25", () -> checkDuration(effect, 1.25, 100));
            check(failures, effect + " 0.05 speed and rate", () -> checkVerySlow(effect));
        }
        require(failures.isEmpty(), "Live PCM checks failed:\n" + String.join("\n", failures));
        System.out.println("Live PCM Opus, tempo, natural end, seek and release checks passed.");
    }

    private static void checkDuration(Effect effect, double speed, int sourceFrames) throws Exception {
        try (var fixture = new Fixture(effect.factory(speed, 1))) {
            fixture.feed(0, sourceFrames, true);
            long deadline = deadline();
            int outputFrames = 0;
            long lastOutputTimecode = -1;
            for (AudioFrame frame = fixture.next(deadline); !frame.isTerminator(); frame = fixture.next(deadline)) {
                checkOpus(frame);
                require(frame.getTimecode() > lastOutputTimecode, "Opus timecode did not advance");
                lastOutputTimecode = frame.getTimecode();
                outputFrames++;
            }
            fixture.awaitSource();
            int expected = (int) Math.ceil(sourceFrames / speed);
            System.out.printf(Locale.ROOT,
                "%s speed=%.2f input=%d frames, last source timecode=%d ms, output=%d frames (%d ms), last returned timecode=%d ms%n",
                effect, speed, sourceFrames, (sourceFrames - 1) * FRAME_MS,
                outputFrames, outputFrames * FRAME_MS, lastOutputTimecode);
            require(outputFrames > 0 && Math.abs(outputFrames - expected) <= 1,
                "Natural end kept " + outputFrames + " Opus frames; expected about " + expected);
        }
    }

    private static void checkVerySlow(Effect effect) throws Exception {
        try (var fixture = new Fixture(effect.factory(0.05, 0.05))) {
            fixture.feed(0, 100, true);
            long deadline = deadline();
            for (int i = 0; i < 4; i++) {
                var frame = fixture.next(deadline);
                require(!frame.isTerminator(), "Playback ended after " + i + " frames at a supported tempo");
                checkOpus(frame);
            }
            fixture.release();
            require(fixture.next(deadline()).isTerminator(), "Released playback still provided audio");
            require(fixture.buffer.getRemainingCapacity() == fixture.buffer.getFullCapacity(),
                "The PCM buffer retained source audio after release");
        }
    }

    private static void checkSeek() throws Exception {
        try (var fixture = new Fixture(null)) {
            fixture.feed(0, 8, false);
            long deadline = deadline();
            for (int i = 0; i < 2; i++) {
                var frame = fixture.next(deadline);
                checkOpus(frame);
                require(frame.getTimecode() == i * FRAME_MS, "Dry playback started at the wrong timecode");
            }
            fixture.awaitSource();
            fixture.buffer.setClearOnInsert();
            long seekTime = 10_000;
            fixture.feed(seekTime, 8, true);
            int afterSeek = 0;
            for (AudioFrame frame = fixture.next(deadline); !frame.isTerminator(); frame = fixture.next(deadline)) {
                checkOpus(frame);
                if (frame.getTimecode() < seekTime) {
                    require(afterSeek == 0, "Audio from before the seek followed the new position");
                    continue;
                }
                require(frame.getTimecode() == seekTime + afterSeek * FRAME_MS, "Seek skipped or repeated audio");
                afterSeek++;
            }
            require(afterSeek == 8, "Natural end lost frames after the seek: " + afterSeek);
        }
    }

    private static void checkLoudSeek() throws Exception {
        int samples = DISCORD_PCM_S16_LE.chunkSampleCount;
        int rate = DISCORD_PCM_S16_LE.sampleRate;
        long seekTime = 29_600;
        var packet = ByteBuffer.allocateDirect(4096);
        var pcm = ByteBuffer.allocateDirect(DISCORD_PCM_S16_LE.totalSampleCount() * Short.BYTES)
            .order(ByteOrder.nativeOrder()).asShortBuffer();
        var config = new AudioConfiguration();
        config.setOpusEncodingQuality(10);
        int mostRailSamples = 0;
        double minimumRms = Double.POSITIVE_INFINITY;
        for (int playedFrames : new int[]{34, 41}) {
            var decoder = new OpusDecoder(rate, 2);
            try (var fixture = new Fixture(null, 1500, config)) {
                fixture.feed(0, 55, false, VocardLiveCheck::loudTone);
                fixture.awaitSource();
                int seekFrames = 8;
                long deadline = deadline();
                for (int i = 0; i < playedFrames; i++) {
                    decodeOpus(decoder, packet, pcm, fixture.next(deadline));
                }

                fixture.buffer.setClearOnInsert();
                fixture.feed(seekTime, seekFrames, false, VocardLiveCheck::loudTone);
                fixture.awaitSource();
                int railSamples = 0;
                double lowestRms = Double.POSITIVE_INFINITY;
                for (int i = 0; i < seekFrames; i++) {
                    var frame = fixture.next(deadline);
                    require(frame.getTimecode() == seekTime + i * FRAME_MS, "Loud seek skipped or repeated audio");
                    decodeOpus(decoder, packet, pcm, frame);
                    double squares = 0;
                    for (int sample = 0; sample < samples; sample++) {
                        int value = pcm.get(sample * 2);
                        if (Math.abs(value) >= Short.MAX_VALUE - 7) railSamples++;
                        squares += (double) value * value;
                    }
                    lowestRms = Math.min(lowestRms, Math.sqrt(squares / samples));
                }
                // Permit a few isolated peaks: the regression sustained clipping across multiple frames.
                System.out.printf(Locale.ROOT, "Loud 400 Hz seek after %d frames: rail samples %d, min RMS %.0f%n",
                    playedFrames, railSamples, lowestRms);
                mostRailSamples = Math.max(mostRailSamples, railSamples);
                minimumRms = Math.min(minimumRms, lowestRms);
            } finally {
                decoder.close();
            }
        }
        require(mostRailSamples <= 6 && minimumRms >= 6_000, "Loud seek clipped or dropped the signal");
    }

    private static void decodeOpus(OpusDecoder decoder, ByteBuffer packet, ShortBuffer pcm, AudioFrame frame) {
        checkOpus(frame);
        packet.clear().put(frame.getData()).flip();
        require(decoder.decode(packet, pcm) == DISCORD_PCM_S16_LE.chunkSampleCount,
            "Expected 20 ms of decoded audio");
    }

    private static PcmFilterFactory nightcoreTransition(boolean enabled) {
        String dry = "{}";
        String nightcore = "{\"timescale\":{\"speed\":1.25,\"pitch\":1.3,\"rate\":1}}";
        var transition = Json.Default.parseToJsonElement("{\"durationMs\":2400,\"from\":" +
            (enabled ? dry : nightcore) + ",\"to\":" + (enabled ? nightcore : dry) + "}");
        var extension = new VocardFxExtension();
        var continuity = new VocardFxContinuity();
        return continuity.wrap((track, format, output) -> List.of(extension.build(transition, format, output)));
    }

    private static void checkNightcoreSeek(boolean enabled) throws Exception {
        var decoder = new OpusDecoder(DISCORD_OPUS.sampleRate, 2);
        var packet = ByteBuffer.allocateDirect(4096);
        var pcm = ByteBuffer.allocateDirect(DISCORD_PCM_S16_LE.totalSampleCount() * Short.BYTES)
            .order(ByteOrder.nativeOrder()).asShortBuffer();
        int frameStep = enabled ? 25 : 20;
        int targetPitch = enabled ? 520 : 400;
        try (var fixture = new Fixture(nightcoreTransition(enabled), 1500, new AudioConfiguration())) {
            fixture.feed(0, 250, false, VocardLiveCheck::loudTone);
            long deadline = deadline();
            AudioFrame frame;
            do {
                frame = fixture.next(deadline);
                decodeOpus(decoder, packet, pcm, frame);
            } while (frame.getTimecode() < 4_300);
            fixture.awaitSource();

            for (long seekTime : new long[]{24_000, 7_000}) {
                fixture.buffer.setClearOnInsert();
                fixture.feed(seekTime, 20, false, VocardLiveCheck::loudTone);
                fixture.awaitSource();
                deadline = deadline();
                int crossings = 0;
                short previous = 0;
                for (int i = 0; i < 10; i++) {
                    frame = fixture.next(deadline);
                    decodeOpus(decoder, packet, pcm, frame);
                    long expected = seekTime + i * frameStep;
                    require(frame.getTimecode() == expected,
                        "Seek restored the old tempo: expected " + expected + " ms, got " + frame.getTimecode());
                    if (i < 2) continue;
                    for (int sample = 0; sample < pcm.capacity(); sample += 2) {
                        short value = pcm.get(sample);
                        if (previous <= 0 && value > 0) crossings++;
                        previous = value;
                    }
                }
                double pitch = crossings / 0.16;
                require(Math.abs(pitch - targetPitch) <= 16,
                    "Seek restored the old pitch: expected " + targetPitch + " Hz, got " + pitch + " Hz");
            }
        } finally {
            decoder.close();
        }
    }

    private static void checkNightcoreFadeProgress() throws Exception {
        try (var fixture = new Fixture(nightcoreTransition(false), 1500, new AudioConfiguration())) {
            fixture.feed(0, 100, false, VocardLiveCheck::loudTone);
            long deadline = deadline();
            for (int i = 0; i < 55; i++) checkOpus(fixture.next(deadline));
            fixture.awaitSource();

            long seekTime = 20_000;
            fixture.buffer.setClearOnInsert();
            fixture.feed(seekTime, 20, false, VocardLiveCheck::loudTone);
            fixture.awaitSource();
            var first = fixture.next(deadline);
            checkOpus(first);
            require(first.getTimecode() == seekTime, "The first frame was not at the seek position");
            AudioFrame frame = first;
            for (int i = 0; i < 6; i++) {
                frame = fixture.next(deadline);
                checkOpus(frame);
            }
            long sourceAdvance = frame.getTimecode() - first.getTimecode();
            require(sourceAdvance >= 124 && sourceAdvance <= 140,
                "During the exit ramp, 120 ms of audio should still cover 124–140 ms of source, got " + sourceAdvance);
        }
    }


    private static byte[] loudTone(long timecode) {
        int rate = DISCORD_PCM_S16_LE.sampleRate;
        var data = ByteBuffer.allocate(DISCORD_PCM_S16_LE.totalSampleCount() * Short.BYTES)
            .order(ByteOrder.LITTLE_ENDIAN);
        for (int sample = 0; sample < DISCORD_PCM_S16_LE.chunkSampleCount; sample++) {
            double time = timecode / 1000.0 + sample / (double) rate;
            double amplitude = 0.72 + 0.17 * Math.cos(2 * Math.PI * 11 * time);
            short value = (short) (Short.MAX_VALUE * amplitude * Math.sin(2 * Math.PI * 400 * time));
            data.putShort(value).putShort((short) Math.round(value * 0.55));
        }
        return data.array();
    }

    private static void checkSeekDuringTail() throws Exception {
        var oldTailStarted = new CountDownLatch(1);
        var resumeTail = new CountDownLatch(1);
        PcmFilterFactory factory = (track, format, output) -> List.of(new TimescalePcmAudioFilter(
            output, format.channelCount, format.sampleRate) {
            @Override public void flush() {
                super.flush();
                oldTailStarted.countDown();
                try {
                    resumeTail.await();
                } catch (InterruptedException stopped) {
                    Thread.currentThread().interrupt();
                }
            }
        }.setSpeed(0.8));
        try (var fixture = new Fixture(factory)) {
            try {
                fixture.feed(0, 5, true);
                fixture.awaitSource();
                require(oldTailStarted.await(WAIT_SECONDS, TimeUnit.SECONDS), "Raw EOF never reached DSP");

                var playbackEnded = new FutureTask<Void>(() -> {
                    fixture.buffer.waitForTermination();
                    return null;
                });
                var endWaiter = new Thread(playbackEnded, "vocard-live-check-end");
                endWaiter.setDaemon(true);
                endWaiter.start();
                boolean endedAtRawEof;
                try {
                    playbackEnded.get(150, TimeUnit.MILLISECONDS);
                    endedAtRawEof = true;
                } catch (TimeoutException stillPlaying) {
                    endedAtRawEof = false;
                }

                fixture.buffer.setClearOnInsert();
                long seekTime = 10_000;
                fixture.feed(seekTime, 5, true);
                fixture.awaitSource();
                resumeTail.countDown();

                var positions = new ArrayList<Long>();
                boolean endedBeforeLastFrame = false;
                long deadline = deadline();
                for (AudioFrame frame = fixture.next(deadline); !frame.isTerminator(); frame = fixture.next(deadline)) {
                    checkOpus(frame);
                    positions.add(frame.getTimecode());
                    endedBeforeLastFrame |= playbackEnded.isDone();
                }
                playbackEnded.get(WAIT_SECONDS, TimeUnit.SECONDS);
                var expected = List.of(seekTime, seekTime + 16, seekTime + 32, seekTime + 48,
                    seekTime + 64, seekTime + 80, seekTime + 96);
                require(!endedAtRawEof && !endedBeforeLastFrame && positions.equals(expected),
                    "Raw EOF reported playback end=" + endedAtRawEof +
                    ", ended before receiving all seek audio=" + endedBeforeLastFrame +
                    ", positions after seek=" + positions + ", expected=" + expected);
            } finally {
                resumeTail.countDown();
            }
        }
    }

    private static void checkOpus(AudioFrame frame) {
        require(!frame.isTerminator() && DISCORD_OPUS.equals(frame.getFormat()) && frame.getDataLength() > 0,
            "Expected an Opus audio frame");
    }

    private static long deadline() {
        return System.nanoTime() + TimeUnit.SECONDS.toNanos(WAIT_SECONDS);
    }

    private static byte[] tone() {
        var data = ByteBuffer.allocate(DISCORD_PCM_S16_LE.totalSampleCount() * Short.BYTES)
            .order(ByteOrder.LITTLE_ENDIAN);
        for (int i = 0; i < DISCORD_PCM_S16_LE.chunkSampleCount; i++) {
            short sample = (short) (8_000 * Math.sin(i * 2 * Math.PI * 450 / DISCORD_PCM_S16_LE.sampleRate));
            data.putShort(sample).putShort(sample);
        }
        return data.array();
    }

    private static void check(List<String> failures, String name, CheckedCase test) throws Exception {
        try {
            test.run();
            System.out.println("PASS " + name);
        } catch (AssertionError failure) {
            failures.add(name + " - " + failure.getMessage());
        }
    }

    private static void require(boolean condition, String message) {
        if (!condition) throw new AssertionError(message);
    }

    @FunctionalInterface
    private interface CheckedCase {
        void run() throws Exception;
    }

    private enum Effect {
        STOCK, VOCARD;

        PcmFilterFactory factory(double speed, double rate) {
            if (this == STOCK) {
                return (track, format, output) -> List.of(new TimescalePcmAudioFilter(output,
                    format.channelCount, format.sampleRate).setSpeed(speed).setRate(rate));
            }
            String profile = String.format(Locale.ROOT, """
                {"timescale":{"speed":%f,"rate":%f}}
                """, speed, rate);
            var config = Json.Default.parseToJsonElement(
                "{\"durationMs\":1,\"from\":" + profile + ",\"to\":" + profile + "}");
            var extension = new VocardFxExtension();
            return (track, format, output) -> List.of(extension.build(config, format, output));
        }
    }

    private static final class Fixture implements AutoCloseable {
        private final AtomicBoolean stopping = new AtomicBoolean();
        private final AudioFrameBuffer buffer;
        private FutureTask<Void> source;
        private Thread feeder;

        Fixture(PcmFilterFactory factory) {
            this(factory, 500, new AudioConfiguration());
        }

        Fixture(PcmFilterFactory factory, int bufferDuration, AudioConfiguration config) {
            var controls = new AudioPlayerOptions();
            controls.filterFactory.set(factory);
            var live = VocardLiveBuffer.configuration(config, controls);
            buffer = live.getFrameBufferFactory().create(bufferDuration, DISCORD_PCM_S16_LE, stopping);
        }

        void feed(long startTime, int frames, boolean end) {
            byte[] data = tone();
            feed(startTime, frames, end, timecode -> data);
        }

        void feed(long startTime, int frames, boolean end, LongFunction<byte[]> samples) {
            require(feeder == null || !feeder.isAlive(), "The previous PCM producer is still running");
            source = new FutureTask<>(() -> {
                for (int i = 0; i < frames; i++) {
                    long timecode = startTime + i * FRAME_MS;
                    buffer.consume(new ImmutableAudioFrame(timecode, samples.apply(timecode), 100, DISCORD_PCM_S16_LE));
                }
                if (end) buffer.setTerminateOnEmpty();
                return null;
            });
            feeder = new Thread(source, "vocard-live-check-source");
            feeder.setDaemon(true);
            feeder.start();
        }

        AudioFrame next(long deadline) throws Exception {
            while (System.nanoTime() < deadline) {
                var frame = buffer.provide();
                if (frame != null) return frame;
                if (source.isDone()) source.get();
                TimeUnit.MILLISECONDS.sleep(2);
            }
            throw new AssertionError("Timed out waiting for DSP output or natural end");
        }

        void awaitSource() throws Exception {
            source.get(WAIT_SECONDS, TimeUnit.SECONDS);
            feeder.join(TimeUnit.SECONDS.toMillis(WAIT_SECONDS));
            require(!feeder.isAlive(), "The PCM producer did not finish");
        }

        void release() throws InterruptedException {
            if (stopping.getAndSet(true)) return;
            if (feeder != null) feeder.interrupt();
            VocardLiveBuffer.release(buffer);
            if (feeder != null) {
                feeder.join(TimeUnit.SECONDS.toMillis(WAIT_SECONDS));
                require(!feeder.isAlive(), "The PCM producer did not stop after release");
            }
        }

        @Override public void close() {
            try {
                release();
            } catch (InterruptedException interrupted) {
                Thread.currentThread().interrupt();
                throw new AssertionError("Interrupted while releasing the live PCM buffer", interrupted);
            }
        }
    }
}
