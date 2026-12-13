package vocard.telemetry;

import com.sedmelluq.discord.lavaplayer.player.AudioPlayer;
import com.sedmelluq.discord.lavaplayer.track.AudioTrack;
import com.sedmelluq.discord.lavaplayer.track.InternalAudioTrack;
import com.sedmelluq.discord.lavaplayer.track.playback.AudioFrame;
import com.sedmelluq.discord.lavaplayer.track.playback.AudioFrameBuffer;
import com.sedmelluq.discord.lavaplayer.track.playback.LocalAudioTrackExecutor;
import com.sedmelluq.discord.lavaplayer.track.playback.MutableAudioFrame;
import io.netty.buffer.ByteBuf;
import java.io.BufferedInputStream;
import java.io.FilterInputStream;
import java.io.IOException;
import java.io.InputStream;
import java.lang.ref.WeakReference;
import java.nio.ByteBuffer;
import java.nio.file.Files;
import java.nio.file.LinkOption;
import java.nio.file.Path;
import java.nio.file.StandardCopyOption;
import java.nio.file.attribute.PosixFilePermissions;
import java.util.Locale;
import java.util.UUID;
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.Executors;
import java.util.concurrent.ScheduledExecutorService;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicBoolean;
import java.util.concurrent.atomic.AtomicInteger;
import java.util.concurrent.atomic.AtomicLong;
import java.util.concurrent.locks.LockSupport;
import org.apache.http.HttpEntity;
import org.apache.http.client.methods.CloseableHttpResponse;
import org.slf4j.LoggerFactory;

/** JVM-only counters. Audio paths never write files or wait for the reporting thread. */
public final class AudioTelemetry {
    private static final ConcurrentHashMap<AudioPlayer, Voice> PLAYERS = new ConcurrentHashMap<>();
    private static final AtomicInteger OPEN_MEDIA_BODIES = new AtomicInteger();
    private static volatile Window current = new Window();

    private AudioTelemetry() {}

    private static final class Window {
        final AtomicInteger writers = new AtomicInteger();
        final AtomicLong frames = new AtomicLong();
        final AtomicLong opusBytes = new AtomicLong();
        final AtomicLong misses = new AtomicLong();
        final AtomicLong gapNs = new AtomicLong();
        final AtomicLong encoderCalls = new AtomicLong();
        final AtomicLong encoderNs = new AtomicLong();
        final AtomicLong encoderPeakNs = new AtomicLong();
        final AtomicLong passthrough = new AtomicLong();
        final AtomicLong sourceBytes = new AtomicLong();

        void written() {
            writers.decrementAndGet();
        }
    }

    // A producer can finish an event during rotation. Only the reporting thread waits for that event.
    private static Window writing() {
        while (true) {
            Window window = current;
            window.writers.incrementAndGet();
            if (window == current) {
                return window;
            }
            window.written();
        }
    }

    public static void register(AudioPlayer player) {
        PLAYERS.put(player, new Voice());
    }

    public static void unregister(AudioPlayer player) {
        PLAYERS.remove(player);
    }

    public static void resetVoice(AudioPlayer player) {
        Voice voice = PLAYERS.get(player);
        if (voice != null) {
            voice.lastFrameNs = 0;
        }
    }

    /** A miss is a Koe pull while playing, excluding user pause and natural EOF. */
    public static boolean pollFrame(AudioPlayer player, MutableAudioFrame frame, Object provider) {
        AudioTrack before = null;
        try {
            before = activeTrack(player);
        } catch (RuntimeException | LinkageError ignored) {
            // A failed observation cannot prevent the original pull.
        }
        boolean available = player.provide(frame);
        try {
            Voice voice = PLAYERS.get(player);
            AudioTrack track = activeTrack(player);
            if (voice == null) {
                return available;
            }
            if (voice.track.get() != track || voice.provider.get() != provider) {
                voice.lastFrameNs = 0;
                voice.track = new WeakReference<>(track);
                voice.provider = new WeakReference<>(provider);
            }
            if (track != null) {
                long now = System.nanoTime();
                voice.lastPollNs = now;
                if (!available && track == before) {
                    Window window = writing();
                    try {
                        window.misses.incrementAndGet();
                        recordGap(window, voice, now);
                    } finally {
                        window.written();
                    }
                }
            }
        } catch (RuntimeException | LinkageError ignored) {
            // A telemetry failure must not change provider availability.
        }
        return available;
    }

    private static AudioTrack activeTrack(AudioPlayer player) {
        return player.isPaused() ? null : player.getPlayingTrack();
    }

    /** Counts the exact Opus bytes handed to Koe, before packetization and network transport. */
    public static ByteBuf writeFrame(ByteBuf target, ByteBuffer source, AudioPlayer player, Object provider) {
        int bytes = source.remaining();
        ByteBuf result = target.writeBytes(source);
        Window window = writing();
        try {
            window.frames.incrementAndGet();
            window.opusBytes.addAndGet(bytes);
            Voice voice = PLAYERS.get(player);
            if (voice != null && voice.track.get() != null && voice.provider.get() == provider) {
                long now = System.nanoTime();
                recordGap(window, voice, now);
                voice.lastFrameNs = now;
            }
        } catch (RuntimeException | LinkageError ignored) {
            // The original write has already completed.
        } finally {
            window.written();
        }
        return result;
    }

    private static void recordGap(Window window, Voice voice, long now) {
        long lastFrame = voice.lastFrameNs;
        if (lastFrame != 0) {
            window.gapNs.accumulateAndGet(now - lastFrame, Math::max);
        }
    }

    private static final class Voice {
        WeakReference<Object> provider = new WeakReference<>(null);
        WeakReference<AudioTrack> track = new WeakReference<>(null);
        volatile long lastFrameNs;
        volatile long lastPollNs = Long.MIN_VALUE;
    }

    public static void recordEncode(long elapsedNs) {
        Window window = writing();
        try {
            window.encoderCalls.incrementAndGet();
            window.encoderNs.addAndGet(elapsedNs);
            window.encoderPeakNs.accumulateAndGet(elapsedNs, Math::max);
        } finally {
            window.written();
        }
    }

    public static void passThrough(AudioFrameBuffer buffer, AudioFrame frame) throws InterruptedException {
        buffer.consume(frame);
        Window window = writing();
        try {
            window.passthrough.incrementAndGet();
        } finally {
            window.written();
        }
    }

    /** Counts media response body reads below the source's BufferedInputStream. */
    public static InputStream openSource(HttpEntity entity) throws IOException {
        InputStream content = entity.getContent();
        try {
            var type = entity.getContentType();
            if (type != null && type.getValue() != null) {
                String media = type.getValue().split(";", 2)[0].strip().toLowerCase(Locale.ROOT);
                if (!media.endsWith("mpegurl") && (media.startsWith("audio/") || media.startsWith("video/") ||
                    media.equals("application/ogg") || media.equals("application/mp4"))) {
                    return new MediaBody(content);
                }
            }
        } catch (RuntimeException | LinkageError ignored) {
            // Preserve the original HTTP stream if observation is unavailable.
        }
        return content;
    }

    public static final class SourceBuffer extends BufferedInputStream {
        private final MediaBody observed;

        public SourceBuffer(InputStream source) {
            super(source);
            observed = source instanceof MediaBody body ? body : null;
        }
    }

    /** PersistentHttpStream closes the response directly, independently of its buffered stream. */
    public static void closeSource(CloseableHttpResponse response, InputStream content) throws IOException {
        try {
            response.close();
        } finally {
            if (content instanceof SourceBuffer buffer && buffer.observed != null) {
                buffer.observed.finished();
            }
        }
    }

    private static void recordSourceBytes(long bytes) {
        Window window = writing();
        try {
            window.sourceBytes.addAndGet(bytes);
        } finally {
            window.written();
        }
    }

    private static final class MediaBody extends FilterInputStream {
        private final AtomicBoolean open = new AtomicBoolean(true);

        MediaBody(InputStream source) {
            super(source);
            OPEN_MEDIA_BODIES.incrementAndGet();
        }

        @Override
        public int read() throws IOException {
            int value = in.read();
            if (value >= 0) {
                recordSourceBytes(1);
            } else {
                finished();
            }
            return value;
        }

        @Override
        public int read(byte[] bytes, int offset, int length) throws IOException {
            int count = in.read(bytes, offset, length);
            if (count > 0) {
                recordSourceBytes(count);
            } else if (count < 0) {
                finished();
            }
            return count;
        }

        @Override
        public long skip(long bytes) throws IOException {
            long skipped = in.skip(bytes);
            if (skipped > 0) {
                recordSourceBytes(skipped);
            }
            return skipped;
        }

        @Override
        public void close() throws IOException {
            try {
                in.close();
            } finally {
                finished();
            }
        }

        private void finished() {
            if (open.compareAndSet(true, false)) {
                OPEN_MEDIA_BODIES.decrementAndGet();
            }
        }
    }

    public static final class Exporter implements AutoCloseable {
        private static final Path DIRECTORY = Path.of("/tmp/vocard-jvm");
        private static final Path LIVE = DIRECTORY.resolve("live.json");
        private final ScheduledExecutorService scheduler = Executors.newSingleThreadScheduledExecutor(task -> {
            var thread = new Thread(task, "vocard-audio-telemetry");
            thread.setDaemon(true);
            return thread;
        });
        private long previous = System.nanoTime();
        private boolean failureReported;

        public Exporter() {
            scheduler.scheduleWithFixedDelay(this::publish, 1, 1, TimeUnit.SECONDS);
        }

        private void publish() {
            try {
                writeSample(sample(System.nanoTime()));
                failureReported = false;
            } catch (IOException | RuntimeException | LinkageError failure) {
                if (!failureReported) {
                    LoggerFactory.getLogger(AudioTelemetry.class).warn(
                        "AUDIO_TELEMETRY_EXPORT_FAILED id={} cause={}. Check write access to /tmp/vocard-jvm.",
                        UUID.randomUUID(), failure.getClass().getSimpleName());
                    failureReported = true;
                }
            }
        }

        private String sample(long now) {
            Window window = current;
            current = new Window();
            while (window.writers.get() != 0) {
                LockSupport.parkNanos(100_000);
            }
            long durationMs = TimeUnit.NANOSECONDS.toMillis(now - previous);
            int active = 0;
            int requested = 0;
            int minBufferMs = Integer.MAX_VALUE;
            for (var entry : PLAYERS.entrySet()) {
                if (entry.getValue().lastPollNs > previous) {
                    requested++;
                }
                AudioTrack track = activeTrack(entry.getKey());
                if (track != null) {
                    active++;
                    if (track instanceof InternalAudioTrack internal &&
                        internal.getActiveExecutor() instanceof LocalAudioTrackExecutor executor) {
                        var buffer = executor.getAudioBuffer();
                        int frames = buffer.getFullCapacity() - buffer.getRemainingCapacity();
                        minBufferMs = Math.min(minBufferMs, Math.max(0, frames) * 20);
                    }
                }
            }
            previous = now;
            long sourceBytes = window.sourceBytes.get();
            boolean sourceSeen = sourceBytes > 0 || OPEN_MEDIA_BODIES.get() > 0;
            return String.format(Locale.ROOT, """
                {"schema":1,"sampled_at_ms":%d,"interval_ms":%d,"active_players":%d,"voice_players":%d,
                "opus_frames":%d,"opus_bytes":%d,"frame_misses":%d,"max_gap_ms":%s,"buffer_ms":%s,
                "opus_encode_calls":%d,"opus_encode_ms":%.3f,"peak_opus_encode_ms":%s,
                "opus_passthrough_packets":%d,"source_bytes":%s}
                """, System.currentTimeMillis(), durationMs, active, requested,
                window.frames.get(), window.opusBytes.get(), window.misses.get(), decimalMillis(window.gapNs.get()),
                minBufferMs == Integer.MAX_VALUE ? "null" : Integer.toString(minBufferMs),
                window.encoderCalls.get(), window.encoderNs.get() / 1_000_000.0, decimalMillis(window.encoderPeakNs.get()),
                window.passthrough.get(), sourceSeen ? Long.toString(sourceBytes) : "null");
        }

        private static String decimalMillis(long nanos) {
            return nanos == 0 ? "null" : String.format(Locale.ROOT, "%.3f", nanos / 1_000_000.0);
        }

        private static void writeSample(String contents) throws IOException {
            Files.createDirectories(DIRECTORY, PosixFilePermissions.asFileAttribute(PosixFilePermissions.fromString("rwx------")));
            if (!Files.isDirectory(DIRECTORY, LinkOption.NOFOLLOW_LINKS)) {
                throw new IOException("Telemetry directory is unavailable");
            }
            Path file = Files.createTempFile(DIRECTORY, ".live-", ".tmp",
                PosixFilePermissions.asFileAttribute(PosixFilePermissions.fromString("rw-------")));
            try {
                Files.writeString(file, contents);
                Files.move(file, LIVE, StandardCopyOption.ATOMIC_MOVE, StandardCopyOption.REPLACE_EXISTING);
            } finally {
                Files.deleteIfExists(file);
            }
        }

        @Override
        public void close() {
            scheduler.shutdownNow();
        }
    }
}
