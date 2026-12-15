package vocard.prefetch;

import com.github.natanbc.lavadsp.timescale.TimescalePcmAudioFilter;
import com.sedmelluq.discord.lavaplayer.filter.PcmFilterFactory;
import com.sedmelluq.discord.lavaplayer.player.AudioConfiguration;
import com.sedmelluq.discord.lavaplayer.player.AudioPlayerOptions;
import com.sedmelluq.discord.lavaplayer.track.playback.AudioFrame;
import com.sedmelluq.discord.lavaplayer.track.playback.AudioFrameBuffer;
import com.sedmelluq.discord.lavaplayer.track.playback.ImmutableAudioFrame;
import java.nio.ByteBuffer;
import java.nio.ByteOrder;
import java.util.ArrayList;
import java.util.List;
import java.util.Locale;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.FutureTask;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.TimeoutException;
import java.util.concurrent.atomic.AtomicBoolean;
import kotlinx.serialization.json.Json;

import static com.sedmelluq.discord.lavaplayer.format.StandardAudioDataFormats.DISCORD_OPUS;
import static com.sedmelluq.discord.lavaplayer.format.StandardAudioDataFormats.DISCORD_PCM_S16_LE;

public final class VocardLiveCheck {
    private static final int FRAME_MS = 20;
    private static final long WAIT_SECONDS = 8;

    public static void main(String[] args) throws Exception {
        var failures = new ArrayList<String>();
        check(failures, "dry audio and seek", VocardLiveCheck::checkSeek);
        check(failures, "seek during the DSP tail", VocardLiveCheck::checkSeekDuringTail);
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
            var controls = new AudioPlayerOptions();
            controls.filterFactory.set(factory);
            var config = VocardLiveBuffer.configuration(new AudioConfiguration(), controls);
            buffer = config.getFrameBufferFactory().create(500, DISCORD_PCM_S16_LE, stopping);
        }

        void feed(long startTime, int frames, boolean end) {
            require(feeder == null || !feeder.isAlive(), "The previous PCM producer is still running");
            byte[] data = tone();
            source = new FutureTask<>(() -> {
                for (int i = 0; i < frames; i++) {
                    buffer.consume(new ImmutableAudioFrame(startTime + i * FRAME_MS, data, 100, DISCORD_PCM_S16_LE));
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
