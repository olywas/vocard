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
    private static final ThreadLocal<KoePoll> KOE_POLL = new ThreadLocal<>();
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
        final AtomicLong koePollTicks = new AtomicLong();
        final AtomicLong koeDeferredMisses = new AtomicLong();
        final AtomicLong koeSilenceFrames = new AtomicLong();
        final AtomicLong koeQueueFullTicks = new AtomicLong();
        final AtomicLong koeTransportBlockedTicks = new AtomicLong();
        final AtomicLong koeDaveBlockedTicks = new AtomicLong();
        final AtomicLong koeUdpPacketsQueued = new AtomicLong();
        final AtomicLong koeUdpQueueRejected = new AtomicLong();
        final AtomicInteger koeQueueRemainingMin = new AtomicInteger(Integer.MAX_VALUE);
        final AtomicInteger koeQueueRemainingMax = new AtomicInteger(-1);
        final AtomicLong koePollGapNs = new AtomicLong();
        final AtomicLong koePollToProvideNs = new AtomicLong();
        final AtomicLong koeProvideNs = new AtomicLong();
        final AtomicLong koeWriteNs = new AtomicLong();
        final AtomicLong koeReadyToQueueNs = new AtomicLong();
        final AtomicLong koeReadyToNextPollNs = new AtomicLong();
        final AtomicLong pacerSent = new AtomicLong();
        final AtomicLong pacerSendErrors = new AtomicLong();
        final AtomicLong pacerFallbacks = new AtomicLong();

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

    /** Count a pacer status update without doing I/O on the calling thread. */
    public static void pacerStatus(int sent, int errors, boolean fellBack) {
        if (sent <= 0 && errors <= 0 && !fellBack) {
            return;
        }
        Window window = writing();
        try {
            if (sent > 0) {
                window.pacerSent.addAndGet(sent);
            }
            if (errors > 0) {
                window.pacerSendErrors.addAndGet(errors);
            }
            if (fellBack) {
                window.pacerFallbacks.incrementAndGet();
            }
        } finally {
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

    // Koe calls its provider and its queue synchronously inside a Netty tick.
    // Reuse a scratch object per event-loop thread and publish once when the tick returns.
    private static final class KoePoll {
        boolean active;
        long start;
        long pollGap;
        long priorReadyToPoll;
        int remaining;
        boolean transportBlocked;
        boolean daveBlocked;
        boolean provided;
        int pacerDepth;
        boolean activeMiss;
        boolean deferredMiss;
        int silenceFrames;
        int queued;
        int rejected;
        long pollToProvide;
        long provide;
        long write;
        long lastReady;
        long frameReady;
        long readyToQueue;
    }

    public static long beginKoePoll(long previousPoll, long previousReady) {
        long now = System.nanoTime();
        KoePoll poll = KOE_POLL.get();
        if (poll == null) {
            poll = new KoePoll();
            KOE_POLL.set(poll);
        }
        poll.active = true;
        poll.start = now;
        poll.pollGap = previousPoll == 0 ? 0 : now - previousPoll;
        poll.priorReadyToPoll = previousReady == 0 ? 0 : now - previousReady;
        poll.remaining = -1;
        poll.transportBlocked = false;
        poll.daveBlocked = false;
        poll.provided = false;
        poll.pacerDepth = 0;
        poll.activeMiss = false;
        poll.deferredMiss = false;
        poll.silenceFrames = 0;
        poll.queued = poll.rejected = 0;
        poll.pollToProvide = poll.provide = poll.write = 0;
        poll.lastReady = poll.frameReady = poll.readyToQueue = 0;
        return now;
    }

    private static KoePoll currentKoePoll() {
        KoePoll poll = KOE_POLL.get();
        return poll != null && poll.active ? poll : null;
    }

    public static void observePacerDepth(int pending) {
        KoePoll poll = currentKoePoll();
        if (poll != null) poll.pacerDepth = pending;
    }

    // Koe treats a single empty pull as the end of speech and inserts five
    // silence packets. Leave the RTP clock alone and retry on the next tick
    // while the external sender still has those five frames plus three in reserve.
    public static boolean deferSilence(boolean available, boolean wasProviding) {
        if (available || !wasProviding) return false;
        KoePoll poll = currentKoePoll();
        if (poll == null || !poll.activeMiss || poll.pacerDepth < 8
                || System.nanoTime() - poll.start >= TimeUnit.MILLISECONDS.toNanos(20)) return false;
        poll.deferredMiss = true;
        return true;
    }

    public static void observeSilenceFrame() {
        KoePoll poll = currentKoePoll();
        if (poll != null) poll.silenceFrames++;
    }

    public static int observeKoeQueueCapacity(int capacity) {
        KoePoll poll = currentKoePoll();
        if (poll != null) {
            poll.remaining = capacity;
        }
        return capacity;
    }

    public static boolean observeKoeTransportReady(boolean ready) {
        KoePoll poll = currentKoePoll();
        if (poll != null && !ready) {
            poll.transportBlocked = true;
        }
        return ready;
    }

    public static boolean observeKoeDaveReady(boolean ready) {
        KoePoll poll = currentKoePoll();
        if (poll != null && !ready) {
            poll.daveBlocked = true;
        }
        return ready;
    }

    public static boolean observeKoePacketQueued(boolean queued) {
        KoePoll poll = currentKoePoll();
        if (poll != null) {
            if (queued) {
                poll.queued++;
            } else {
                poll.rejected++;
            }
            if (poll.frameReady != 0) {
                poll.readyToQueue = Math.max(poll.readyToQueue, System.nanoTime() - poll.frameReady);
                poll.frameReady = 0;
            }
        }
        return queued;
    }

    public static long finishKoePoll() {
        KoePoll poll = KOE_POLL.get();
        poll.active = false;
        Window window = writing();
        try {
            window.koePollTicks.incrementAndGet();
            if (poll.deferredMiss) window.koeDeferredMisses.incrementAndGet();
            if (poll.silenceFrames > 0) window.koeSilenceFrames.addAndGet(poll.silenceFrames);
            if (poll.remaining >= 0) {
                window.koeQueueRemainingMin.accumulateAndGet(poll.remaining, Math::min);
                window.koeQueueRemainingMax.accumulateAndGet(poll.remaining, Math::max);
                if (poll.remaining == 0) {
                    window.koeQueueFullTicks.incrementAndGet();
                }
            }
            if (poll.transportBlocked) {
                window.koeTransportBlockedTicks.incrementAndGet();
            }
            if (poll.daveBlocked) {
                window.koeDaveBlockedTicks.incrementAndGet();
            }
            window.koeUdpPacketsQueued.addAndGet(poll.queued);
            window.koeUdpQueueRejected.addAndGet(poll.rejected);
            window.koePollGapNs.accumulateAndGet(poll.pollGap, Math::max);
            window.koePollToProvideNs.accumulateAndGet(poll.pollToProvide, Math::max);
            window.koeProvideNs.accumulateAndGet(poll.provide, Math::max);
            window.koeWriteNs.accumulateAndGet(poll.write, Math::max);
            window.koeReadyToQueueNs.accumulateAndGet(poll.readyToQueue, Math::max);
            window.koeReadyToNextPollNs.accumulateAndGet(poll.priorReadyToPoll, Math::max);
        } finally {
            window.written();
        }
        return poll.lastReady;
    }

    /** A miss is a Koe pull while playing, excluding user pause and natural EOF. */
    public static boolean pollFrame(AudioPlayer player, MutableAudioFrame frame, Object provider) {
        AudioTrack before = null;
        try {
            before = activeTrack(player);
        } catch (RuntimeException | LinkageError ignored) {
            // A failed observation cannot prevent the original pull.
        }
        KoePoll poll = currentKoePoll();
        long started = poll == null ? 0 : System.nanoTime();
        boolean available = player.provide(frame);
        if (poll != null) {
            poll.activeMiss = false;
            poll.provide = Math.max(poll.provide, System.nanoTime() - started);
            if (!poll.provided) {
                poll.pollToProvide = started - poll.start;
                poll.provided = true;
            }
            poll.frameReady = 0;
        }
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
                    if (poll != null) poll.activeMiss = true;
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
        KoePoll poll = currentKoePoll();
        long started = poll == null ? 0 : System.nanoTime();
        ByteBuf result = target.writeBytes(source);
        if (poll != null) {
            long ready = System.nanoTime();
            poll.write = Math.max(poll.write, ready - started);
            poll.lastReady = poll.frameReady = ready;
        }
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
        private static final boolean COMPACT = "audio-compact".equals(System.getenv("VOCARD_ROLE"));
        private static final Path DIRECTORY = Path.of(COMPACT ? "/config/web/jvm" : "/tmp/vocard-jvm");
        private static final Path LIVE = DIRECTORY.resolve("live.json");
        private static final Path PAUSES = DIRECTORY.resolve("pauses.log");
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
                        "AUDIO_TELEMETRY_EXPORT_FAILED id={} cause={}. Check write access to {}.",
                        UUID.randomUUID(), failure.getClass().getSimpleName(), DIRECTORY);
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
            long pacerSent = window.pacerSent.get();
            long pacerSendErrors = window.pacerSendErrors.get();
            return String.format(Locale.ROOT, """
                {"schema":1,"sampled_at_ms":%d,"interval_ms":%d,"active_players":%d,"voice_players":%d,
                "opus_frames":%d,"opus_bytes":%d,"frame_misses":%d,"max_gap_ms":%s,"buffer_ms":%s,
                "opus_encode_calls":%d,"opus_encode_ms":%.3f,"peak_opus_encode_ms":%s,
                "opus_passthrough_packets":%d,"source_bytes":%s,
                "koe_poll_ticks":%d,"koe_queue_full_ticks":%d,"koe_transport_blocked_ticks":%d,"koe_dave_blocked_ticks":%d,
                "koe_udp_packets_queued":%d,"koe_udp_queue_rejected":%d,
                "koe_deferred_misses":%d,"koe_silence_frames":%d,
                "koe_queue_remaining_min":%s,"koe_queue_remaining_max":%s,
                "koe_poll_gap_ms":%s,"koe_poll_to_provide_ms":%s,"koe_provide_ms":%s,"koe_write_ms":%s,
                "koe_ready_to_queue_ms":%s,"koe_ready_to_next_poll_ms":%s,
                "pacer_sent":%d,"pacer_send_errors":%d,"pacer_fallbacks":%d,"pacer_active":%d}
                """, System.currentTimeMillis(), durationMs, active, requested,
                window.frames.get(), window.opusBytes.get(), window.misses.get(), decimalMillis(window.gapNs.get()),
                minBufferMs == Integer.MAX_VALUE ? "null" : Integer.toString(minBufferMs),
                window.encoderCalls.get(), window.encoderNs.get() / 1_000_000.0, decimalMillis(window.encoderPeakNs.get()),
                window.passthrough.get(), sourceSeen ? Long.toString(sourceBytes) : "null",
                window.koePollTicks.get(), window.koeQueueFullTicks.get(), window.koeTransportBlockedTicks.get(),
                window.koeDaveBlockedTicks.get(), window.koeUdpPacketsQueued.get(), window.koeUdpQueueRejected.get(),
                window.koeDeferredMisses.get(), window.koeSilenceFrames.get(),
                window.koeQueueRemainingMin.get() == Integer.MAX_VALUE ? "null" : window.koeQueueRemainingMin.toString(),
                window.koeQueueRemainingMax.get() < 0 ? "null" : window.koeQueueRemainingMax.toString(),
                decimalMillis(window.koePollGapNs.get()), decimalMillis(window.koePollToProvideNs.get()),
                decimalMillis(window.koeProvideNs.get()), decimalMillis(window.koeWriteNs.get()),
                decimalMillis(window.koeReadyToQueueNs.get()), decimalMillis(window.koeReadyToNextPollNs.get()),
                pacerSent, pacerSendErrors, window.pacerFallbacks.get(), pacerSent > 0 || pacerSendErrors > 0 ? 1 : 0);
        }

        private static String decimalMillis(long nanos) {
            return nanos == 0 ? "null" : String.format(Locale.ROOT, "%.3f", nanos / 1_000_000.0);
        }

        private static int reportMode(Path path) throws IOException {
            var info = Files.readAttributes(path, "unix:mode,uid,nlink", LinkOption.NOFOLLOW_LINKS);
            int mode = (int) info.get("mode");
            if ((mode & 0177000) != 0100000 || (int) info.get("uid") != 568 || (int) info.get("nlink") != 1
                    || (mode & 0600) != 0600) {
                throw new IOException("Unexpected report file type, owner, links or permissions");
            }
            return mode & 0777;
        }

        private static void restrictReport(Path path) throws IOException {
            int mode = reportMode(path);
            if (mode == 0600 || mode == 0700) return;
            Files.setAttribute(path, "unix:mode", 0600, LinkOption.NOFOLLOW_LINKS);
            mode = reportMode(path);
            if (mode != 0600 && mode != 0700) throw new IOException("Cannot secure report file");
        }

        private static void writeSample(String contents) throws IOException {
            if (COMPACT) {
                if (!Files.isDirectory(DIRECTORY.getParent(), LinkOption.NOFOLLOW_LINKS) || Files.isSymbolicLink(LIVE)) {
                    throw new IOException("Telemetry path is unavailable");
                }
            } else {
                Files.createDirectories(DIRECTORY, PosixFilePermissions.asFileAttribute(PosixFilePermissions.fromString("rwx------")));
            }
            if (!Files.isDirectory(DIRECTORY, LinkOption.NOFOLLOW_LINKS)) {
                throw new IOException("Telemetry directory is unavailable");
            }
            Path file = Files.createTempFile(DIRECTORY, ".live-", ".tmp",
                PosixFilePermissions.asFileAttribute(PosixFilePermissions.fromString("rw-------")));
            try {
                if (COMPACT) restrictReport(file);
                Files.writeString(file, contents);
                Files.move(file, LIVE, StandardCopyOption.ATOMIC_MOVE, StandardCopyOption.REPLACE_EXISTING);
            } finally {
                Files.deleteIfExists(file);
            }
            // HotSpot re-creates the active log on rotation. Keep this on the export thread
            // and after the atomic sample update, so optional GC logs cannot block live data.
            if (COMPACT && Files.exists(PAUSES, LinkOption.NOFOLLOW_LINKS)) restrictReport(PAUSES);
        }

        @Override
        public void close() {
            scheduler.shutdownNow();
        }
    }
}
