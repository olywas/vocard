package vocard.prefetch;

import com.fasterxml.jackson.databind.JsonNode;
import com.sedmelluq.discord.lavaplayer.filter.PcmFilterFactory;
import com.sedmelluq.discord.lavaplayer.player.AudioConfiguration;
import com.sedmelluq.discord.lavaplayer.player.AudioPlayer;
import com.sedmelluq.discord.lavaplayer.player.AudioPlayerManager;
import com.sedmelluq.discord.lavaplayer.player.AudioPlayerOptions;
import com.sedmelluq.discord.lavaplayer.player.DefaultAudioPlayer;
import com.sedmelluq.discord.lavaplayer.player.DefaultAudioPlayerManager;
import com.sedmelluq.discord.lavaplayer.tools.FriendlyException;
import com.sedmelluq.discord.lavaplayer.tools.io.MessageInput;
import com.sedmelluq.discord.lavaplayer.tools.io.MessageOutput;
import com.sedmelluq.discord.lavaplayer.track.AudioTrack;
import com.sedmelluq.discord.lavaplayer.track.AudioTrackState;
import com.sedmelluq.discord.lavaplayer.track.InternalAudioTrack;
import com.sedmelluq.discord.lavaplayer.track.TrackStateListener;
import com.sedmelluq.discord.lavaplayer.track.playback.LocalAudioTrackExecutor;
import com.sedmelluq.discord.lavaplayer.track.playback.MutableAudioFrame;
import com.sedmelluq.discord.lavaplayer.track.playback.PrimordialAudioTrackExecutor;
import dev.arbjerg.lavalink.api.AudioPlayerManagerConfiguration;
import dev.arbjerg.lavalink.api.ISocketContext;
import dev.arbjerg.lavalink.api.ISocketServer;
import jakarta.annotation.PreDestroy;
import jakarta.servlet.http.HttpServletRequest;
import kotlinx.serialization.json.JsonObject;
import kotlinx.serialization.json.JsonPrimitive;
import java.io.ByteArrayInputStream;
import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.lang.invoke.MethodHandles;
import java.lang.invoke.VarHandle;
import java.lang.reflect.InvocationTargetException;
import java.lang.reflect.Proxy;
import java.util.Arrays;
import java.util.Base64;
import java.util.Map;
import java.util.Set;
import java.util.concurrent.Executors;
import java.util.concurrent.RejectedExecutionException;
import java.util.concurrent.ScheduledExecutorService;
import java.util.concurrent.SynchronousQueue;
import java.util.concurrent.ThreadPoolExecutor;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicReference;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.context.annotation.Bean;
import org.springframework.context.annotation.Configuration;
import org.springframework.http.ResponseEntity;
import org.springframework.web.bind.annotation.DeleteMapping;
import org.springframework.web.bind.annotation.PathVariable;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.PostMapping;
import org.springframework.web.bind.annotation.RequestBody;
import org.springframework.web.bind.annotation.RestController;
import vocard.telemetry.AudioTelemetry;

@Configuration
public class TrackPrefetchPlugin {
    private static final Logger LOG = LoggerFactory.getLogger(TrackPrefetchPlugin.class);
    private static final String PREPARE_PATH = "/v4/vocard/sessions/{sessionId}/players/{guildId}/prepare";
    private static final String SCRATCH_PATH = "/v4/vocard/sessions/{sessionId}/players/{guildId}/scratch";
    private static final Set<String> SOURCES = Set.of("youtube", "soundcloud", "spotify");
    private static final int MAX_BUFFER_MS = 8_000;
    private static final int MIN_FRAMES = 10;
    private static final long START_TIMEOUT_MS = 5_000;
    private static final long EXPIRY_MS = 20_000;
    private static final VarHandle SHADOW_TRACK = shadowTrackHandle();

    private final AtomicReference<Preparation> pending = new AtomicReference<>();
    // One worker can still own the now-playing track while a second prepares the next one.
    private final ThreadPoolExecutor workers = new ThreadPoolExecutor(
        0, 2, 20, TimeUnit.SECONDS, new SynchronousQueue<>(), task -> daemon(task, "vocard-prepare")
    );
    private final ScheduledExecutorService expiry = Executors.newSingleThreadScheduledExecutor(
        task -> daemon(task, "vocard-prepare-expiry")
    );
    private final AudioTelemetry.Exporter telemetry = new AudioTelemetry.Exporter();
    private static final boolean SCRATCH_ENABLED = SHADOW_TRACK != null &&
        Boolean.parseBoolean(System.getProperty("vocard.scratch.enabled", "true"));
    private final VocardScratch.Service scratch = new VocardScratch.Service(SCRATCH_ENABLED);
    private ExecutionManager executionManager;

    public TrackPrefetchPlugin() {
        expiry.scheduleWithFixedDelay(this::expire, 125, 125, TimeUnit.MILLISECONDS);
    }

    @Bean
    public AudioPlayerManagerConfiguration prefetchPlayerManagerConfiguration() {
        return manager -> {
            if (!(manager instanceof DefaultAudioPlayerManager upstream)) {
                return manager;
            }
            executionManager = new ExecutionManager(upstream);
            return (AudioPlayerManager) Proxy.newProxyInstance(
                AudioPlayerManager.class.getClassLoader(),
                new Class<?>[] {AudioPlayerManager.class},
                (proxy, method, arguments) -> {
                    if (method.getDeclaringClass() == Object.class) {
                        return switch (method.getName()) {
                            case "equals" -> proxy == arguments[0];
                            case "hashCode" -> System.identityHashCode(proxy);
                            default -> upstream.toString();
                        };
                    }
                    if (method.getName().equals("createPlayer")) {
                        return executionManager.createPlayer();
                    }
                    try {
                        return method.invoke(upstream, arguments);
                    } catch (InvocationTargetException problem) {
                        throw problem.getCause();
                    }
                }
            );
        };
    }

    private void expire() {
        Preparation preparation = pending.get();
        if (preparation != null &&
            (preparation.ageMs() >= EXPIRY_MS ||
                (preparation.ageMs() >= START_TIMEOUT_MS && !preparation.isReady()))) {
            preparation.player.cancel(preparation);
        }
    }

    @PreDestroy
    public void close() {
        telemetry.close();
        scratch.close();
        expiry.shutdownNow();
        Preparation preparation = pending.get();
        if (preparation != null) {
            preparation.player.cancel(preparation);
        }
        workers.shutdownNow();
        if (executionManager != null) {
            executionManager.shutdown();
        }
    }

    private static Thread daemon(Runnable task, String name) {
        Thread thread = new Thread(task, name);
        thread.setDaemon(true);
        return thread;
    }

    private static VarHandle shadowTrackHandle() {
        try {
            // The pinned DefaultAudioPlayer exposes the active track, but can return the shadow track's frame.
            return MethodHandles.privateLookupIn(DefaultAudioPlayer.class, MethodHandles.lookup())
                .findVarHandle(DefaultAudioPlayer.class, "shadowTrack", InternalAudioTrack.class);
        } catch (ReflectiveOperationException | RuntimeException unavailable) {
            LOG.warn("SCRATCH_FRAME_ORIGIN_UNAVAILABLE", unavailable);
            return null;
        }
    }

    @RestController
    public static final class PrepareController {
        private final ISocketServer server;
        private final AudioPlayerManager playerManager;

        public PrepareController(ISocketServer server, AudioPlayerManager playerManager) {
            this.server = server;
            this.playerManager = playerManager;
        }

        public record PrepareRequest(String encodedTrack, Integer volume) {}

        @PostMapping(PREPARE_PATH)
        public ResponseEntity<?> prepare(@PathVariable("sessionId") String sessionId,
                                         @PathVariable("guildId") long guildId,
                                         @RequestBody PrepareRequest body,
                                         HttpServletRequest request) {
            if (!isLoopback(request)) {
                return error(403, "PREFETCH_REQUEST_LOCAL_REQUIRED");
            }
            PrefetchPlayer player = findPlayer(sessionId, guildId);
            if (player == null) {
                return error(404, "PREFETCH_PLAYER_UNAVAILABLE");
            }
            if (body == null || body.volume() == null || body.volume() < 0 || body.volume() > 1000 ||
                body.encodedTrack() == null || body.encodedTrack().isEmpty() || body.encodedTrack().length() > 8192) {
                return error(400, "PREFETCH_REQUEST_INVALID");
            }
            try {
                byte[] encoded = Base64.getDecoder().decode(body.encodedTrack());
                AudioTrack track = playerManager.decodeTrack(new MessageInput(new ByteArrayInputStream(encoded)))
                    .decodedTrack;
                if (!(track instanceof InternalAudioTrack playable) || playable.getSourceManager() == null) {
                    return error(400, "PREFETCH_TRACK_INVALID");
                }
                if (!player.prepare(playable, body.volume())) {
                    return error(409, "PREFETCH_TRACK_UNAVAILABLE");
                }
                return ResponseEntity.accepted().build();
            } catch (IOException | RuntimeException invalid) {
                return error(400, "PREFETCH_TRACK_INVALID");
            }
        }

        @DeleteMapping(PREPARE_PATH)
        public ResponseEntity<?> cancel(@PathVariable("sessionId") String sessionId,
                                        @PathVariable("guildId") long guildId,
                                        HttpServletRequest request) {
            if (!isLoopback(request)) {
                return error(403, "PREFETCH_REQUEST_LOCAL_REQUIRED");
            }
            PrefetchPlayer player = findPlayer(sessionId, guildId);
            if (player == null) {
                return error(404, "PREFETCH_PLAYER_UNAVAILABLE");
            }
            player.cancelCurrentPreparation();
            return ResponseEntity.noContent().build();
        }

        @GetMapping("/v4/vocard/capabilities")
        public ResponseEntity<?> capabilities(HttpServletRequest request) {
            if (!isLoopback(request)) {
                return error(403, "SCRATCH_REQUEST_LOCAL_REQUIRED");
            }
            return ResponseEntity.ok(Map.of("scratch", SCRATCH_ENABLED));
        }

        @PostMapping(SCRATCH_PATH)
        public ResponseEntity<?> scratch(@PathVariable("sessionId") String sessionId,
                                         @PathVariable("guildId") long guildId,
                                         @RequestBody(required = false) JsonNode body,
                                         HttpServletRequest request) {
            if (!isLoopback(request)) {
                return error(403, "SCRATCH_REQUEST_LOCAL_REQUIRED");
            }
            if (body == null || !body.isObject()) {
                return error(400, "SCRATCH_REQUEST_INVALID");
            }
            JsonNode rate = body.path("rate");
            JsonNode release = body.path("release");
            JsonNode playbackId = body.path("playbackId");
            double speed = rate.doubleValue();
            if (!rate.isNumber() || !Double.isFinite(speed) || Math.abs(speed) > 3 || !release.isBoolean() ||
                !playbackId.isTextual() || playbackId.textValue().isBlank() || playbackId.textValue().length() > 128) {
                return error(400, "SCRATCH_REQUEST_INVALID");
            }
            PrefetchPlayer player = findPlayer(sessionId, guildId);
            if (player == null) {
                return error(404, "SCRATCH_PLAYER_UNAVAILABLE");
            }
            return player.scratch(speed, release.booleanValue(), playbackId.textValue());
        }

        private PrefetchPlayer findPlayer(String sessionId, long guildId) {
            var context = server.getSessions().get(sessionId);
            if (context == null || context.getState() != ISocketContext.State.OPEN) {
                return null;
            }
            var player = context.getPlayers().get(guildId);
            return player != null && player.getAudioPlayer() instanceof PrefetchPlayer prefetch ? prefetch : null;
        }

        private static boolean isLoopback(HttpServletRequest request) {
            String address = request.getRemoteAddr();
            return "127.0.0.1".equals(address) || "::1".equals(address) || "0:0:0:0:0:0:0:1".equals(address);
        }

        private static ResponseEntity<Map<String, String>> error(int status, String code) {
            return ResponseEntity.status(status).body(Map.of("code", code));
        }
    }

    // Use the ordinary upstream executor for every cold start. A prepared track already owns its executor.
    private final class ExecutionManager extends DefaultAudioPlayerManager {
        final DefaultAudioPlayerManager upstream;

        ExecutionManager(DefaultAudioPlayerManager upstream) {
            this.upstream = upstream;
        }

        @Override
        protected AudioPlayer constructPlayer() {
            return new PrefetchPlayer(this);
        }

        @Override
        public AudioConfiguration getConfiguration() {
            return upstream.getConfiguration();
        }

        @Override
        public long getTrackStuckThresholdNanos() {
            return upstream.getTrackStuckThresholdNanos();
        }

        @Override
        public void executeTrack(TrackStateListener listener, InternalAudioTrack track,
                                 AudioConfiguration configuration, AudioPlayerOptions options) {
            PrefetchPlayer player = (PrefetchPlayer) listener;
            player.options = options;
            Preparation preparation = player.claimed;
            if (preparation != null && preparation.track == track) {
                preparation.attach(listener);
            } else {
                upstream.executeTrack(listener, track, configuration, options);
            }
        }
    }

    private final class PrefetchPlayer extends DefaultAudioPlayer {
        final ExecutionManager manager;
        private final VocardFxContinuity fxContinuity = new VocardFxContinuity();
        private final VocardScratch scratchOutput = new VocardScratch(scratch);
        volatile AudioPlayerOptions options;
        Preparation claimed;

        PrefetchPlayer(ExecutionManager manager) {
            super(manager);
            this.manager = manager;
            AudioTelemetry.register(this);
        }

        synchronized boolean prepare(InternalAudioTrack track, int volume) throws IOException {
            AudioPlayerOptions current = options;
            if (pending.get() != null || current == null || getPlayingTrack() == null || isPaused() ||
                getVolume() != volume || current.filterFactory.get() != null || track.getPosition() != 0 ||
                !track.isSeekable() || track.getInfo().isStream ||
                !SOURCES.contains(track.getSourceManager().getSourceName()) ||
                track.createLocalExecutor(manager.upstream) != null) {
                return false;
            }
            Integer specifiedBuffer = current.frameBufferDuration.get();
            int bufferMs = specifiedBuffer == null ? manager.upstream.getFrameBufferDuration() : specifiedBuffer;
            if (bufferMs > MAX_BUFFER_MS || bufferMs < MIN_FRAMES * 20) {
                return false;
            }
            Preparation preparation = new Preparation(this, track, encode(track), volume, current, bufferMs);
            if (!pending.compareAndSet(null, preparation)) {
                return false;
            }
            try {
                track.assignExecutor(preparation.executor, true);
                workers.execute(() -> run(preparation));
                return true;
            } catch (RejectedExecutionException full) {
                cancel(preparation);
                pending.compareAndSet(preparation, null);
                return false;
            } catch (RuntimeException invalid) {
                cancel(preparation);
                pending.compareAndSet(preparation, null);
                throw invalid;
            }
        }

        private void run(Preparation preparation) {
            try {
                preparation.executor.execute(preparation);
            } finally {
                finish(preparation);
            }
        }

        private synchronized void finish(Preparation preparation) {
            cancel(preparation);
            pending.compareAndSet(preparation, null);
        }

        @Override
        public boolean startTrack(AudioTrack requested, boolean noInterrupt) {
            synchronized (this) {
                if (noInterrupt && getPlayingTrack() != null) {
                    return false;
                }
                scratchOutput.reset();
                Preparation preparation = pending.get();
                if (preparation != null && preparation.player == this) {
                    if (requested instanceof InternalAudioTrack candidate &&
                        candidate.getActiveExecutor() instanceof PrimordialAudioTrackExecutor initial &&
                        canClaim(preparation, candidate)) {
                        preparation.adopted = true;
                        pending.compareAndSet(preparation, null);
                        preparation.track.setUserData(requested.getUserData());
                        initial.applyStateToExecutor(preparation.executor);
                        claimed = preparation;
                        try {
                            boolean started = super.startTrack(preparation.track, noInterrupt);
                            if (started) {
                                LOG.info("AUDIO_PREFETCH_ADOPTED");
                            }
                            return started;
                        } finally {
                            claimed = null;
                        }
                    }
                    cancel(preparation);
                }
            }
            return super.startTrack(requested, noInterrupt);
        }

        private boolean canClaim(Preparation preparation, InternalAudioTrack candidate) {
            if (candidate.getPosition() != 0 || isPaused() || preparation.ageMs() >= EXPIRY_MS ||
                preparation.volume != getVolume() || options.filterFactory.get() != null ||
                preparation.cancelled || preparation.failure != null || !preparation.isReady()) {
                return false;
            }
            try {
                return Arrays.equals(preparation.encoded, encode(candidate));
            } catch (IOException | RuntimeException invalid) {
                return false;
            }
        }

        @Override
        public boolean provide(MutableAudioFrame targetFrame) {
            if (!scratch.enabled()) {
                return super.provide(targetFrame);
            }
            AudioTrack observed = getPlayingTrack();
            if (!(observed instanceof InternalAudioTrack track) || !canScratch(track) ||
                !(track.getActiveExecutor() instanceof LocalAudioTrackExecutor local)) {
                scratchOutput.reset();
                return super.provide(targetFrame);
            }
            long before = track.getPosition();
            Object userData = track.getUserData();
            boolean seeking = isSeeking(local);
            boolean provided = super.provide(targetFrame);
            if (getPlayingTrack() != track || track.getUserData() != userData || seeking || isSeeking(local) ||
                SHADOW_TRACK.getVolatile(this) != null || isPaused() || getVolume() == 0) {
                scratchOutput.reset();
            } else if (provided) {
                if (targetFrame.getTimecode() == track.getPosition()) {
                    scratchOutput.accept(track, userData, targetFrame, before);
                } else {
                    scratchOutput.reset();
                }
            }
            return provided;
        }

        private boolean canScratch(AudioTrack track) {
            return track.isSeekable() && !track.getInfo().isStream && !isPaused() && getVolume() > 0 &&
                playbackId(track.getUserData()) != null;
        }

        private boolean isSeeking(LocalAudioTrackExecutor executor) {
            return executor.getState() == AudioTrackState.SEEKING || executor.getAudioBuffer().hasClearOnInsert();
        }

        private String playbackId(Object userData) {
            if (userData instanceof JsonObject data && data.get("playbackId") instanceof JsonPrimitive id && id.isString()) {
                return id.getContent();
            }
            return null;
        }

        private ResponseEntity<?> scratch(double rate, boolean release, String id) {
            AudioTrack observed = getPlayingTrack();
            if (observed == null) {
                return PrepareController.error(409, "SCRATCH_PLAYBACK_UNAVAILABLE");
            }
            Object data = observed.getUserData();
            if (!id.equals(playbackId(data))) {
                return PrepareController.error(409, "SCRATCH_PLAYBACK_MISMATCH");
            }
            if (!release && (!scratch.enabled() || !canScratch(observed) ||
                !(observed instanceof InternalAudioTrack track) ||
                !(track.getActiveExecutor() instanceof LocalAudioTrackExecutor local) || isSeeking(local))) {
                return PrepareController.error(409, "SCRATCH_PLAYBACK_UNAVAILABLE");
            }
            return switch (scratchOutput.command(observed, data, rate, release)) {
                case ACCEPTED -> ResponseEntity.accepted().build();
                case PLAYBACK_UNAVAILABLE -> PrepareController.error(409, "SCRATCH_PLAYBACK_UNAVAILABLE");
                case BUSY -> PrepareController.error(429, "SCRATCH_BUSY");
                case RENDER_FAILED -> ResponseEntity.status(503)
                    .header("X-Vocard-Incident", scratchOutput.failureReference())
                    .body(Map.of("code", "DJ_SCRATCH_RENDER_FAILED"));
            };
        }

        @Override
        public synchronized void setVolume(int volume) {
            int effective = Math.min(1000, Math.max(0, volume));
            if (getVolume() != effective) {
                cancelCurrentPreparation();
                scratchOutput.reset();
            }
            super.setVolume(volume);
        }

        @Override
        public synchronized void setFilterFactory(PcmFilterFactory factory) {
            if (factory != null) {
                cancelCurrentPreparation();
            }
            scratchOutput.reset();
            super.setFilterFactory(fxContinuity.wrap(factory));
        }

        @Override
        public synchronized void setFrameBufferDuration(Integer milliseconds) {
            cancelCurrentPreparation();
            super.setFrameBufferDuration(milliseconds);
        }

        @Override
        public synchronized void setPaused(boolean paused) {
            if (isPaused() != paused) {
                AudioTelemetry.resetVoice(this);
            }
            if (paused) {
                cancelCurrentPreparation();
                scratchOutput.reset();
            }
            super.setPaused(paused);
        }

        @Override
        public void stopTrack() {
            cancelCurrentPreparation();
            scratchOutput.reset();
            super.stopTrack();
        }

        @Override
        public void destroy() {
            try {
                super.destroy();
            } finally {
                AudioTelemetry.unregister(this);
            }
        }

        synchronized void cancelCurrentPreparation() {
            Preparation preparation = pending.get();
            if (preparation != null && preparation.player == this) {
                cancel(preparation);
            }
        }

        synchronized void cancel(Preparation preparation) {
            if (!preparation.adopted && !preparation.cancelled) {
                preparation.cancelled = true;
                preparation.executor.stop();
            }
        }

        private byte[] encode(AudioTrack track) throws IOException {
            var output = new ByteArrayOutputStream();
            manager.upstream.encodeTrack(new MessageOutput(output), track);
            return output.toByteArray();
        }
    }

    private static final class Preparation implements TrackStateListener {
        final PrefetchPlayer player;
        final InternalAudioTrack track;
        final byte[] encoded;
        final int volume;
        final LocalAudioTrackExecutor executor;
        final long created = System.nanoTime();
        volatile boolean adopted;
        volatile boolean cancelled;
        volatile FriendlyException failure;
        private TrackStateListener listener;

        Preparation(PrefetchPlayer player, InternalAudioTrack track, byte[] encoded, int volume,
                    AudioPlayerOptions options, int bufferMs) {
            this.player = player;
            this.track = track;
            this.encoded = encoded;
            this.volume = volume;
            this.executor = new LocalAudioTrackExecutor(track, player.manager.getConfiguration(), options,
                player.manager.upstream.isUsingSeekGhosting(), bufferMs);
        }

        long ageMs() {
            return TimeUnit.NANOSECONDS.toMillis(System.nanoTime() - created);
        }

        boolean isReady() {
            var buffer = executor.getAudioBuffer();
            return buffer.getFullCapacity() - buffer.getRemainingCapacity() >= MIN_FRAMES;
        }

        void attach(TrackStateListener listener) {
            FriendlyException recorded;
            synchronized (this) {
                this.listener = listener;
                recorded = failure;
            }
            if (recorded != null) {
                listener.onTrackException(track, recorded);
            }
        }

        @Override
        public void onTrackException(AudioTrack track, FriendlyException failure) {
            TrackStateListener destination;
            synchronized (this) {
                this.failure = failure;
                destination = listener;
            }
            if (destination != null) {
                destination.onTrackException(track, failure);
            }
        }

        @Override
        public void onTrackStuck(AudioTrack track, long thresholdMs) {
            TrackStateListener destination;
            synchronized (this) {
                destination = listener;
            }
            if (destination != null) {
                destination.onTrackStuck(track, thresholdMs);
            }
        }
    }
}
