package vocard.prefetch;

import com.fasterxml.jackson.databind.JsonNode;
import com.sedmelluq.discord.lavaplayer.filter.PcmFilterFactory;
import com.sedmelluq.discord.lavaplayer.player.AudioConfiguration;
import com.sedmelluq.discord.lavaplayer.player.AudioPlayer;
import com.sedmelluq.discord.lavaplayer.player.AudioPlayerManager;
import com.sedmelluq.discord.lavaplayer.player.AudioPlayerOptions;
import com.sedmelluq.discord.lavaplayer.player.DefaultAudioPlayer;
import com.sedmelluq.discord.lavaplayer.player.DefaultAudioPlayerManager;
import com.sedmelluq.discord.lavaplayer.player.event.TrackEndEvent;
import com.sedmelluq.discord.lavaplayer.tools.FriendlyException;
import com.sedmelluq.discord.lavaplayer.tools.io.MessageInput;
import com.sedmelluq.discord.lavaplayer.tools.io.MessageOutput;
import com.sedmelluq.discord.lavaplayer.track.AudioTrack;
import com.sedmelluq.discord.lavaplayer.track.AudioTrackEndReason;
import com.sedmelluq.discord.lavaplayer.track.AudioTrackState;
import com.sedmelluq.discord.lavaplayer.track.InternalAudioTrack;
import com.sedmelluq.discord.lavaplayer.track.TrackStateListener;
import com.sedmelluq.discord.lavaplayer.track.playback.AudioFrame;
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
import java.lang.invoke.MethodHandle;
import java.lang.invoke.MethodHandles;
import java.lang.invoke.MethodType;
import java.lang.invoke.VarHandle;
import java.lang.reflect.InvocationTargetException;
import java.lang.reflect.Proxy;
import java.nio.ByteBuffer;
import java.util.Arrays;
import java.util.Base64;
import java.util.Map;
import java.util.Set;
import java.util.UUID;
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.Executors;
import java.util.concurrent.RejectedExecutionException;
import java.util.concurrent.ScheduledExecutorService;
import java.util.concurrent.SynchronousQueue;
import java.util.concurrent.ThreadPoolExecutor;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.TimeoutException;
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
import org.springframework.web.bind.annotation.RequestParam;
import org.springframework.web.bind.annotation.RestController;
import org.springframework.web.context.request.RequestContextHolder;
import org.springframework.web.context.request.ServletRequestAttributes;
import vocard.telemetry.AudioTelemetry;
import static com.sedmelluq.discord.lavaplayer.format.StandardAudioDataFormats.DISCORD_OPUS;

@Configuration
public class TrackPrefetchPlugin {
    private static final Logger LOG = LoggerFactory.getLogger(TrackPrefetchPlugin.class);
    private static final String PREPARE_PATH = "/v4/vocard/sessions/{sessionId}/players/{guildId}/prepare";
    private static final String SCRATCH_PATH = "/v4/vocard/sessions/{sessionId}/players/{guildId}/scratch";
    private static final String CROSSFADE_PATH = "/v4/vocard/sessions/{sessionId}/players/{guildId}/crossfade";
    private static final Set<String> SOURCES = Set.of("youtube", "soundcloud", "spotify");
    private static final int MAX_BUFFER_MS = 8_000;
    private static final boolean LIVE_DSP = Boolean.parseBoolean(System.getProperty("vocard.liveDsp", "true"));
    private static final int MIN_FRAMES = 10;
    private static final long START_TIMEOUT_MS = 5_000;
    private static final long EXPIRY_MS = 20_000;
    private static final long RADIO_HANDOFF_TIMEOUT_MS = 2_500;
    private static final long ADOPTION_TIMEOUT_MS = 2_500;
    private static final long MIX_STALL_TIMEOUT_MS = 1_000;
    private static final VarHandle SHADOW_TRACK = shadowTrackHandle();
    private static final MethodHandle HANDLE_TERMINATOR = terminatorHandle();
    private static final boolean CROSSFADE_ENABLED = HANDLE_TERMINATOR != null && SHADOW_TRACK != null &&
        Boolean.parseBoolean(System.getProperty("vocard.crossfade.enabled", "true"));

    private final AtomicReference<Preparation> pending = new AtomicReference<>();
    private final Set<PrefetchPlayer> crossfadeOutputs = ConcurrentHashMap.newKeySet();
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
        if (preparation != null) {
            preparation.player.expire(preparation);
        }
    }

    @PreDestroy
    public void close() {
        telemetry.close();
        scratch.close();
        expiry.shutdownNow();
        Preparation preparation = pending.get();
        if (preparation != null) {
            preparation.player.shutdownCrossfade();
        }
        for (PrefetchPlayer player : crossfadeOutputs) {
            player.shutdownCrossfade();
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

    private static MethodHandle terminatorHandle() {
        try {
            return MethodHandles.privateLookupIn(DefaultAudioPlayer.class, MethodHandles.lookup())
                .findVirtual(DefaultAudioPlayer.class, "handleTerminator", MethodType.methodType(void.class, InternalAudioTrack.class));
        } catch (ReflectiveOperationException | RuntimeException unavailable) {
            LOG.warn("CROSSFADE_TERMINATOR_UNAVAILABLE", unavailable);
            return null;
        }
    }

    private static ResponseEntity<?> crossfadeError(int status, String code) {
        String incident = UUID.randomUUID().toString();
        LOG.info("{} id={} version={} component=crossfade stage=request status={}",
            code, incident, VocardFxExtension.VERSION, status);
        return crossfadeError(status, code, incident);
    }

    private static ResponseEntity<?> crossfadeError(int status, String code, String incident) {
        return ResponseEntity.status(status).header("X-Vocard-Incident", incident)
            .header("X-Vocard-Error", code)
            .body(Map.of("code", code, "incidentId", incident));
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
            player.cancelOrdinaryPreparation();
            return ResponseEntity.noContent().build();
        }

        @GetMapping("/v4/vocard/capabilities")
        public ResponseEntity<?> capabilities(HttpServletRequest request) {
            if (!isLoopback(request)) {
                return error(403, "SCRATCH_REQUEST_LOCAL_REQUIRED");
            }
            return ResponseEntity.ok(Map.of("scratch", SCRATCH_ENABLED, "crossfade", CROSSFADE_ENABLED,
                "liveDsp", LIVE_DSP));
        }

        @PostMapping(CROSSFADE_PATH)
        public ResponseEntity<?> startCrossfade(@PathVariable("sessionId") String sessionId,
                                               @PathVariable("guildId") long guildId,
                                               @RequestBody(required = false) JsonNode body,
                                               HttpServletRequest request) {
            if (!isLoopback(request)) {
                return crossfadeError(403, "CROSSFADE_REQUEST_LOCAL_REQUIRED");
            }
            if (body == null || !body.isObject()) {
                return crossfadeError(400, "CROSSFADE_REQUEST_INVALID");
            }
            String id = body.path("playbackId").textValue();
            String encoded = body.path("encodedTrack").textValue();
            JsonNode volume = body.path("volume");
            JsonNode duration = body.path("durationMs");
            JsonNode tempoNode = body.path("tempo");
            double tempo = tempoNode.isMissingNode() ? 1 : tempoNode.doubleValue();
            if (!validPlaybackId(id) || encoded == null || encoded.isBlank() || encoded.length() > 8192 ||
                !volume.isIntegralNumber() || !volume.canConvertToInt() || volume.intValue() < 0 || volume.intValue() > 1000 ||
                !duration.isIntegralNumber() || !duration.canConvertToInt() || duration.intValue() < 1000 ||
                duration.intValue() > 12000 || duration.intValue() % 10 != 0 ||
                (!tempoNode.isMissingNode() && !tempoNode.isNumber()) || !Double.isFinite(tempo) || tempo < 0.1 || tempo > 5) {
                return crossfadeError(400, "CROSSFADE_REQUEST_INVALID");
            }
            PrefetchPlayer player = findPlayer(sessionId, guildId);
            if (player == null) {
                return crossfadeError(404, "CROSSFADE_PLAYER_UNAVAILABLE");
            }
            if (!CROSSFADE_ENABLED) {
                return crossfadeError(409, "CROSSFADE_UNAVAILABLE");
            }
            try {
                byte[] bytes = Base64.getDecoder().decode(encoded);
                AudioTrack track = playerManager.decodeTrack(new MessageInput(new ByteArrayInputStream(bytes))).decodedTrack;
                if (!(track instanceof InternalAudioTrack playable) || playable.getSourceManager() == null) {
                    return crossfadeError(400, "CROSSFADE_TRACK_INVALID");
                }
                return player.startCrossfade(id, playable, bytes, volume.intValue(), duration.intValue(), tempo);
            } catch (IOException | RuntimeException invalid) {
                return crossfadeError(400, "CROSSFADE_TRACK_INVALID");
            }
        }

        @GetMapping(CROSSFADE_PATH)
        public ResponseEntity<?> crossfadeStatus(@PathVariable("sessionId") String sessionId,
                                                 @PathVariable("guildId") long guildId,
                                                 @RequestParam("playbackId") String id,
                                                 HttpServletRequest request) {
            if (!isLoopback(request)) {
                return crossfadeError(403, "CROSSFADE_REQUEST_LOCAL_REQUIRED");
            }
            if (!validPlaybackId(id)) {
                return crossfadeError(400, "CROSSFADE_REQUEST_INVALID");
            }
            PrefetchPlayer player = findPlayer(sessionId, guildId);
            return player == null ? crossfadeError(404, "CROSSFADE_PLAYER_UNAVAILABLE") : player.crossfadeStatus(id);
        }

        @DeleteMapping(CROSSFADE_PATH)
        public ResponseEntity<?> cancelCrossfade(@PathVariable("sessionId") String sessionId,
                                                 @PathVariable("guildId") long guildId,
                                                 @RequestParam("playbackId") String id,
                                                 HttpServletRequest request) {
            if (!isLoopback(request)) {
                return crossfadeError(403, "CROSSFADE_REQUEST_LOCAL_REQUIRED");
            }
            if (!validPlaybackId(id)) {
                return crossfadeError(400, "CROSSFADE_REQUEST_INVALID");
            }
            PrefetchPlayer player = findPlayer(sessionId, guildId);
            return player == null ? crossfadeError(404, "CROSSFADE_PLAYER_UNAVAILABLE") : player.cancelCrossfade(id);
        }

        private static boolean validPlaybackId(String id) {
            return id != null && !id.isBlank() && id.length() <= 128;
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
            } else if (LIVE_DSP) {
                upstream.executeTrack(listener, track, VocardLiveBuffer.configuration(configuration, options),
                    VocardLiveBuffer.sourceOptions(options));
            } else {
                upstream.executeTrack(listener, track, configuration, options);
            }
        }
    }

    private final class PrefetchPlayer extends DefaultAudioPlayer {
        final ExecutionManager manager;
        private final VocardFxContinuity fxContinuity = new VocardFxContinuity();
        private final VocardScratch scratchOutput = new VocardScratch(scratch);
        private final VocardCrossfadeLeadIn leadIn = CROSSFADE_ENABLED ? new VocardCrossfadeLeadIn() : null;
        private final AtomicReference<LiveTrack> liveActive = new AtomicReference<>();
        private final AtomicReference<LiveTrack> liveShadow = new AtomicReference<>();
        private Crossfade crossfade;
        private CrossfadeFailure crossfadeFailure;
        private VocardCrossfadePcm crossfadeOutput;
        private InternalAudioTrack encodedOutputTrack;
        private boolean encodedOutputEnded;
        private Preparation adoptedCrossfade;
        volatile AudioPlayerOptions options;
        Preparation claimed;

        PrefetchPlayer(ExecutionManager manager) {
            super(manager);
            this.manager = manager;
            if (LIVE_DSP) {
                addListener(event -> {
                    if (event instanceof TrackEndEvent end && end.track instanceof InternalAudioTrack track) {
                        LiveTrack ended = liveActive.get();
                        if (ended == null || ended.track() != track || !liveActive.compareAndSet(ended, null)) {
                            ended = liveTrack(track);
                        }
                        if (end.endReason == AudioTrackEndReason.REPLACED && SHADOW_TRACK != null) {
                            // Lavaplayer publishes REPLACED before installing the outgoing track as its shadow.
                            releaseLiveTrack(liveShadow.getAndSet(ended));
                        } else {
                            releaseLiveTrack(ended);
                            if (getPlayingTrack() == null) releaseLiveTrack(liveShadow.getAndSet(null));
                        }
                    }
                });
            }
            AudioTelemetry.register(this);
        }

        private static LiveTrack liveTrack(AudioTrack track) {
            if (track instanceof InternalAudioTrack internal &&
                internal.getActiveExecutor() instanceof LocalAudioTrackExecutor local &&
                local.getAudioBuffer() instanceof VocardLiveBuffer) {
                return new LiveTrack(internal, local);
            }
            return null;
        }

        private static void releaseLiveTrack(LiveTrack track) {
            if (track != null) VocardLiveBuffer.release(track.executor().getAudioBuffer());
        }

        private void rememberLiveTrack(AudioTrack track) {
            if (!LIVE_DSP || track == null || getPlayingTrack() != track) return;
            LiveTrack running = liveTrack(track);
            if (running != null) {
                liveActive.set(running);
                if (getPlayingTrack() != track && liveActive.compareAndSet(running, null)) releaseLiveTrack(running);
            }
        }

        private LiveTrack currentLiveShadow() {
            LiveTrack retained = liveShadow.get();
            if (retained != null && SHADOW_TRACK.getVolatile(this) != retained.track()) {
                retireShadow(retained);
                return null;
            }
            return retained;
        }

        private void retireShadow(LiveTrack shadow) {
            SHADOW_TRACK.compareAndSet(this, shadow.track(), null);
            if (liveShadow.compareAndSet(shadow, null)) releaseLiveTrack(shadow);
        }

        private boolean startWithShadow(AudioTrack track, boolean noInterrupt) {
            try {
                return super.startTrack(track, noInterrupt);
            } catch (RuntimeException | Error failure) {
                if (LIVE_DSP && track != null && getPlayingTrack() == track) {
                    rememberLiveTrack(track);
                    try {
                        super.stopTrack();
                    } catch (RuntimeException | Error cleanup) {
                        failure.addSuppressed(cleanup);
                    }
                }
                throw failure;
            } finally {
                rememberLiveTrack(track);
                currentLiveShadow();
            }
        }

        private record LiveTrack(InternalAudioTrack track, LocalAudioTrackExecutor executor) {}

        synchronized boolean prepare(InternalAudioTrack track, int volume) throws IOException {
            return prepare(track, volume, false) != null;
        }

        private Preparation prepare(InternalAudioTrack track, int volume, boolean mixing) throws IOException {
            AudioPlayerOptions current = options;
            AudioTrack outgoing = getPlayingTrack();
            if (pending.get() != null || current == null || outgoing == null || isPaused() ||
                getVolume() != volume || (!mixing && current.filterFactory.get() != null) || track.getPosition() != 0 ||
                !track.isSeekable() || track.getInfo().isStream ||
                !SOURCES.contains(track.getSourceManager().getSourceName()) ||
                track.createLocalExecutor(manager.upstream) != null) {
                return null;
            }
            Integer specifiedBuffer = current.frameBufferDuration.get();
            int bufferMs = specifiedBuffer == null ? manager.upstream.getFrameBufferDuration() : specifiedBuffer;
            if (bufferMs > MAX_BUFFER_MS || bufferMs < MIN_FRAMES * 20) {
                return null;
            }
            String radio = !mixing && outgoing.getInfo().isStream && outgoing.getSourceManager() != null &&
                "http".equals(outgoing.getSourceManager().getSourceName()) ? playbackId(outgoing.getUserData()) : null;
            Preparation preparation = new Preparation(this, track, encode(track), volume, current, bufferMs, radio);
            if (!pending.compareAndSet(null, preparation)) {
                return null;
            }
            try {
                track.assignExecutor(preparation.executor, true);
                workers.execute(() -> run(preparation));
                return preparation;
            } catch (RejectedExecutionException full) {
                cancel(preparation);
                pending.compareAndSet(preparation, null);
                return null;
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
            if (crossfade != null && crossfade.next == preparation) {
                if (crossfade.incomingEnded) {
                    // Its terminator has already been consumed. Keep the completed handoff until PATCH or timeout.
                    return;
                }
                failCrossfade("CROSSFADE_SOURCE_ENDED", null);
            }
            cancel(preparation);
            pending.compareAndSet(preparation, null);
        }

        private synchronized void expire(Preparation preparation) {
            Crossfade current = crossfade;
            if (current != null && current.next == preparation) {
                if (!current.started && current.ageMs() >= START_TIMEOUT_MS) {
                    failCrossfade("CROSSFADE_PREPARATION_TIMEOUT", null);
                } else if (current.complete() && current.completeAgeMs() >= ADOPTION_TIMEOUT_MS) {
                    failCrossfade("CROSSFADE_ADOPTION_TIMEOUT", null);
                } else if (current.started && !current.complete() && current.outputAgeMs() >= MIX_STALL_TIMEOUT_MS) {
                    failCrossfade("CROSSFADE_OUTPUT_TIMEOUT", null);
                }
            } else if (preparation.expired() ||
                (preparation.ageMs() >= START_TIMEOUT_MS && !preparation.isReady())) {
                cancel(preparation);
            }
        }

        private ResponseEntity<?> startCrossfade(String id, InternalAudioTrack candidate, byte[] encoded,
                                                  int volume, int durationMs, double tempo) throws IOException {
            Crossfade current;
            VocardCrossfadeLeadIn.Snapshot history;
            synchronized (this) {
                AudioTrack observed = getPlayingTrack();
                if (observed == null || !id.equals(playbackId(observed.getUserData()))) {
                    return crossfadeError(409, "CROSSFADE_PLAYBACK_MISMATCH");
                }
                current = crossfade;
                if (current == null) {
                    return prepareCrossfade(id, observed, candidate, encoded, volume, durationMs, tempo);
                }
                if (current.outgoing != observed || !id.equals(current.playbackId) || current.requestedDurationMs != durationMs ||
                    !Arrays.equals(current.encoded, encoded)) {
                    return crossfadeError(409, "CROSSFADE_BUSY");
                }
                if (current.started) {
                    return current.response();
                }
                if (tooShortForCrossfade(current.next.track, durationMs, tempo)) {
                    failCrossfade("CROSSFADE_TRACK_TOO_SHORT", null);
                    return crossfadeFailure.response();
                }
                current.tempo = tempo;
                // B can buffer during a seek. Only start the mix once A's position is current.
                if (current.warming || waitingForSeek(current.outgoingExecutor) || !current.isReady()) {
                    return current.response();
                }
                if (crossfadeOutput != null) {
                    return activateCrossfade(current);
                }
                current.warming = true;
                history = leadIn.snapshot();
            }
            return warmCrossfade(current, history);
        }

        private ResponseEntity<?> warmCrossfade(Crossfade current, VocardCrossfadeLeadIn.Snapshot history) {
            VocardCrossfadePcm warm = null;
            try {
                // Pre-roll the codec with already transmitted A packets while the sender keeps passing A through.
                warm = new VocardCrossfadePcm();
                history.replay(warm);
                synchronized (this) {
                    if (crossfade != current) {
                        return crossfadeStatus(current.playbackId);
                    }
                    if (waitingForSeek(current.outgoingExecutor) || !leadIn.catchUp(history, warm)) {
                        return current.response();
                    }
                    crossfadeOutput = warm;
                    warm = null;
                    encodedOutputTrack = current.outgoing;
                    crossfadeOutputs.add(this);
                    return activateCrossfade(current);
                }
            } catch (RuntimeException | LinkageError unavailable) {
                synchronized (this) {
                    if (crossfade == current) {
                        failCrossfade("CROSSFADE_CODEC_UNAVAILABLE", unavailable);
                    }
                    return crossfadeStatus(current.playbackId);
                }
            } finally {
                synchronized (this) {
                    current.warming = false;
                }
                if (warm != null) {
                    warm.close();
                }
            }
        }

        private ResponseEntity<?> activateCrossfade(Crossfade current) {
            try {
                long remaining = current.outgoing.getDuration() - current.outgoing.getPosition();
                double steps = Math.floor(Math.max(0, remaining) / (current.tempo * 10));
                current.phaseDurationMs = (int) Math.max(10, Math.min(current.requestedDurationMs, steps * 10));
                current.outgoingTimecode = current.outgoing.getPosition();
                crossfadeOutput.start();
                scratchOutput.reset();
                current.started = true;
                current.lastOutput = System.nanoTime();
                return current.response();
            } catch (RuntimeException | LinkageError unavailable) {
                closeCrossfadeOutput();
                failCrossfade("CROSSFADE_CODEC_UNAVAILABLE", unavailable);
                return crossfadeFailure.response();
            }
        }

        private ResponseEntity<?> prepareCrossfade(String id, AudioTrack observed, InternalAudioTrack candidate,
                                                   byte[] encoded, int volume, int durationMs, double tempo) throws IOException {
            if (crossfadeFailure != null && id.equals(crossfadeFailure.playbackId())) {
                return crossfadeFailure.response();
            }
            if (!(observed instanceof InternalAudioTrack outgoing) ||
                !(outgoing.getActiveExecutor() instanceof LocalAudioTrackExecutor local) ||
                !outgoing.isSeekable() || outgoing.getInfo().isStream || isPaused() ||
                !DISCORD_OPUS.equals(manager.getConfiguration().getOutputFormat())) {
                return crossfadeError(409, "CROSSFADE_PLAYBACK_UNAVAILABLE");
            }
            if (tooShortForCrossfade(candidate, durationMs, tempo)) {
                return crossfadeError(409, "CROSSFADE_TRACK_TOO_SHORT");
            }
            Preparation preparation = pending.get();
            if (preparation != null && preparation.player == this) {
                if (preparation.cancelled || preparation.failure != null || preparation.volume != volume ||
                    !Arrays.equals(preparation.encoded, encode(candidate))) {
                    cancel(preparation);
                    pending.compareAndSet(preparation, null);
                    preparation = null;
                }
            }
            if (preparation == null) {
                preparation = prepare(candidate, volume, true);
            }
            if (preparation == null || preparation.player != this) {
                return crossfadeError(409, "CROSSFADE_PREPARATION_UNAVAILABLE");
            }
            crossfadeFailure = null;
            crossfade = new Crossfade(id, outgoing, local, preparation, encoded, durationMs, tempo);
            return crossfade.response();
        }

        private boolean tooShortForCrossfade(AudioTrack track, int durationMs, double tempo) {
            return track.getDuration() <= (durationMs + VocardCrossfadePcm.FRAME_MS) * Math.max(1, tempo);
        }

        private synchronized ResponseEntity<?> crossfadeStatus(String id) {
            if (crossfade != null && id.equals(crossfade.playbackId)) {
                return crossfade.response();
            }
            if (crossfadeFailure != null && id.equals(crossfadeFailure.playbackId())) {
                return crossfadeFailure.response();
            }
            return crossfadeError(409, "CROSSFADE_PLAYBACK_UNAVAILABLE");
        }

        private synchronized ResponseEntity<?> cancelCrossfade(String id) {
            if (crossfade != null && id.equals(crossfade.playbackId)) {
                discardCrossfade(true);
            } else if (crossfadeFailure != null && id.equals(crossfadeFailure.playbackId())) {
                crossfadeFailure = null;
            } else {
                AudioTrack observed = getPlayingTrack();
                if (observed != null && !id.equals(playbackId(observed.getUserData()))) {
                    return crossfadeError(409, "CROSSFADE_PLAYBACK_MISMATCH");
                }
            }
            return ResponseEntity.noContent().build();
        }

        private void failCrossfade(String code, Throwable cause) {
            String incident = UUID.randomUUID().toString();
            Crossfade current = crossfade;
            crossfadeFailure = new CrossfadeFailure(current.playbackId, code, incident);
            if (cause == null) {
                LOG.warn("{} id={} version={} component=crossfade stage=playback", code, incident, VocardFxExtension.VERSION);
            } else {
                LOG.warn("{} id={} version={} component=crossfade stage=playback cause={}", code, incident,
                    VocardFxExtension.VERSION, cause.getClass().getSimpleName());
            }
            discardCrossfade(true);
        }

        private void discardCrossfade(boolean restoreEnd) {
            Crossfade current = crossfade;
            if (current == null) {
                return;
            }
            crossfade = null;
            cancel(current.next);
            pending.compareAndSet(current.next, null);
            if (crossfadeOutput != null) {
                crossfadeOutput.discardIncoming();
                if (restoreEnd && current.started && !current.outgoingEnded) {
                    crossfadeOutput.restoreActive(current.elapsedMs, current.phaseDurationMs);
                }
            }
            if (restoreEnd && current.outgoingEnded) {
                finishOutgoing(current.outgoing);
                closeCrossfadeOutput();
            }
        }

        private void finishOutgoing(InternalAudioTrack track) {
            try {
                // This terminator was consumed in the mixer while the original player still owned A.
                HANDLE_TERMINATOR.invokeExact((DefaultAudioPlayer) this, track);
            } catch (Throwable problem) {
                throw new IllegalStateException("CROSSFADE_TERMINATOR_FAILED", problem);
            }
        }

        private synchronized void closeCrossfadeOutput() {
            if (crossfadeOutput != null) {
                VocardCrossfadePcm retired = crossfadeOutput;
                crossfadeOutput = null;
                encodedOutputTrack = null;
                encodedOutputEnded = false;
                crossfadeOutputs.remove(this);
                retired.close();
            }
        }

        private synchronized void shutdownCrossfade() {
            discardCrossfade(false);
            cancelOrdinaryPreparation();
            closeCrossfadeOutput();
        }

        @Override
        public boolean startTrack(AudioTrack requested, boolean noInterrupt) {
            synchronized (this) {
                if (noInterrupt && getPlayingTrack() != null) {
                    return false;
                }
                String requestedId = requested == null ? null : playbackId(requested.getUserData());
                if (adoptedCrossfade != null && getPlayingTrack() == adoptedCrossfade.track &&
                    requested instanceof InternalAudioTrack candidate && candidate.getPosition() == 0 &&
                    requestedId != null && requestedId.equals(playbackId(adoptedCrossfade.track.getUserData())) &&
                    sameTrack(adoptedCrossfade, candidate)) {
                    return true;
                }
                adoptedCrossfade = null;
                scratchOutput.reset();
                resetCrossfadeLeadIn();
                Crossfade current = crossfade;
                if (current != null) {
                    if (current.complete() && requested instanceof InternalAudioTrack candidate &&
                        candidate.getActiveExecutor() instanceof PrimordialAudioTrackExecutor &&
                        requestedId != null && !current.playbackId.equals(requestedId) &&
                        candidate.getPosition() == 0 && !current.next.cancelled && current.next.failure == null &&
                        sameTrack(current.next, candidate)) {
                        Preparation next = current.next;
                        next.adopted = true;
                        crossfade = null;
                        pending.compareAndSet(next, null);
                        next.track.setUserData(requested.getUserData());
                        crossfadeOutput.adopt();
                        encodedOutputTrack = next.track;
                        encodedOutputEnded = current.incomingEnded;
                        claimed = next;
                        try {
                            boolean started = startWithShadow(next.track, noInterrupt);
                            if (started) {
                                // The mix already handled the handoff. A must never be replayed as a shadow of B.
                                SHADOW_TRACK.setVolatile(this, null);
                                currentLiveShadow();
                                adoptedCrossfade = next;
                                LOG.info("AUDIO_CROSSFADE_ADOPTED positionMs={}", next.track.getPosition());
                            }
                            return started;
                        } finally {
                            claimed = null;
                        }
                    }
                    discardCrossfade(false);
                }
                crossfadeFailure = null;
                closeCrossfadeOutput();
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
                            boolean started = startWithShadow(preparation.track, noInterrupt);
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
                return startWithShadow(requested, noInterrupt);
            }
        }

        private boolean canClaim(Preparation preparation, InternalAudioTrack candidate) {
            return candidate.getPosition() == 0 && canUse(preparation) && sameTrack(preparation, candidate);
        }

        private boolean canUse(Preparation preparation) {
            return !isPaused() && !preparation.expired() && preparation.volume == getVolume() &&
                options.filterFactory.get() == null && !preparation.cancelled && preparation.failure == null &&
                preparation.isReady();
        }

        private boolean sameTrack(Preparation preparation, InternalAudioTrack candidate) {
            try {
                return Arrays.equals(preparation.encoded, encode(candidate));
            } catch (IOException | RuntimeException invalid) {
                return false;
            }
        }

        @Override
        public synchronized boolean provide(MutableAudioFrame targetFrame) {
            Crossfade current = crossfade;
            if (current != null) {
                if (getPlayingTrack() != current.outgoing || isPaused() ||
                    (current.started && waitingForSeek(current.outgoingExecutor)) ||
                    !current.playbackId.equals(playbackId(current.outgoing.getUserData()))) {
                    discardCrossfade(true);
                    closeCrossfadeOutput();
                } else if (current.started) {
                    return provideCrossfade(current, targetFrame);
                }
            }
            if (crossfadeOutput != null) {
                if (encodedOutputEnded && getPlayingTrack() == encodedOutputTrack) {
                    finishOutgoing(encodedOutputTrack);
                    closeCrossfadeOutput();
                } else if (getPlayingTrack() != encodedOutputTrack) {
                    closeCrossfadeOutput();
                } else if (encodedOutputTrack.getActiveExecutor() instanceof LocalAudioTrackExecutor local &&
                    isSeeking(local)) {
                    closeCrossfadeOutput();
                }
            }
            boolean provided = provideOrdinary(targetFrame);
            if (provided && crossfadeOutput != null && getPlayingTrack() == encodedOutputTrack) {
                continueActiveOutput(targetFrame);
            } else if (crossfadeOutput != null && getPlayingTrack() != encodedOutputTrack) {
                closeCrossfadeOutput();
            }
            if (adoptedCrossfade != null && getPlayingTrack() != adoptedCrossfade.track) {
                adoptedCrossfade = null;
            }
            return provided;
        }

        @Override
        public AudioFrame provide(long timeout, TimeUnit unit) throws TimeoutException, InterruptedException {
            AudioFrame result = super.provide(timeout, unit);
            if (liveShadow.get() == null) return result;
            synchronized (this) {
                LiveTrack shadow = currentLiveShadow();
                if (result == null && canPullLiveShadow(shadow, timeout)) {
                    result = shadow.executor().provide();
                    if (result != null && result.isTerminator()) {
                        retireShadow(shadow);
                        return null;
                    }
                }
                return result;
            }
        }

        @Override
        public boolean provide(MutableAudioFrame targetFrame, long timeout, TimeUnit unit)
            throws TimeoutException, InterruptedException {
            boolean provided = super.provide(targetFrame, timeout, unit);
            if (liveShadow.get() == null) return provided;
            synchronized (this) {
                LiveTrack shadow = currentLiveShadow();
                if (!provided && canPullLiveShadow(shadow, timeout) && shadow.executor().provide(targetFrame)) {
                    if (!targetFrame.isTerminator()) return true;
                    retireShadow(shadow);
                }
                return provided;
            }
        }

        private boolean canPullLiveShadow(LiveTrack shadow, long timeout) {
            // BaseAudioTrack.stop detaches its executor before the upstream shadow reads from the track.
            return shadow != null && timeout == 0 && !isPaused() && getPlayingTrack() != null;
        }

        private boolean provideOrdinary(MutableAudioFrame targetFrame) {
            if (!scratch.enabled() && leadIn == null) {
                return super.provide(targetFrame);
            }
            AudioTrack observed = getPlayingTrack();
            if (!(observed instanceof InternalAudioTrack track) || !canScratch(track) ||
                !(track.getActiveExecutor() instanceof LocalAudioTrackExecutor local)) {
                scratchOutput.reset();
                resetCrossfadeLeadIn();
                return super.provide(targetFrame);
            }
            long before = track.getPosition();
            Object userData = track.getUserData();
            boolean seeking = isSeeking(local);
            boolean provided = super.provide(targetFrame);
            if (getPlayingTrack() != track || track.getUserData() != userData || seeking || isSeeking(local) ||
                SHADOW_TRACK.getVolatile(this) != null || isPaused() || getVolume() == 0) {
                scratchOutput.reset();
                resetCrossfadeLeadIn();
            } else if (provided) {
                if (targetFrame.getTimecode() == track.getPosition()) {
                    if (leadIn != null) {
                        leadIn.record(targetFrame, before);
                    }
                    scratchOutput.accept(track, userData, targetFrame, before);
                } else {
                    scratchOutput.reset();
                    resetCrossfadeLeadIn();
                }
            }
            return provided;
        }

        private void resetCrossfadeLeadIn() {
            if (leadIn != null) {
                leadIn.reset();
            }
        }

        private void continueActiveOutput(MutableAudioFrame target) {
            try {
                crossfadeOutput.continueActive(target);
            } catch (RuntimeException | LinkageError problem) {
                LOG.warn("CROSSFADE_OUTPUT_FAILED id={} version={} component=crossfade stage=continuity cause={}",
                    UUID.randomUUID(), VocardFxExtension.VERSION, problem.getClass().getSimpleName());
                closeCrossfadeOutput();
            }
        }

        private boolean provideCrossfade(Crossfade current, MutableAudioFrame target) {
            if (current.incomingEnded) {
                return false;
            }
            // Once B leads, retain A's next packet during a gap in B so
            // cancellation can resume A from its last available position.
            MutableAudioFrame outgoing = current.complete() ? null : pollOutgoing(current);
            try {
                if (current.next.failure != null && !current.complete()) {
                    failCrossfade("CROSSFADE_SOURCE_FAILED", current.next.failure);
                } else {
                    MutableAudioFrame incoming = current.next.track.provide(current.incomingFrame) ? current.incomingFrame : null;
                    if (incoming == null || !incoming.isTerminator()) {
                        if (current.complete() && incoming != null) {
                            outgoing = pollOutgoing(current);
                        }
                        return renderCrossfade(current, target, outgoing, incoming);
                    }
                    if (current.complete()) {
                        current.incomingEnded = true;
                        return false;
                    }
                    failCrossfade("CROSSFADE_SOURCE_ENDED", null);
                }
            } catch (RuntimeException | LinkageError problem) {
                closeCrossfadeOutput();
                if (crossfade != null) {
                    failCrossfade("CROSSFADE_OUTPUT_FAILED", problem);
                }
            }
            if (outgoing != null) {
                target.store(outgoing.getData(), 0, outgoing.getDataLength());
                target.setFormat(outgoing.getFormat());
                target.setVolume(outgoing.getVolume());
                target.setTimecode(outgoing.getTimecode());
                target.setTerminator(false);
                if (crossfadeOutput != null) {
                    continueActiveOutput(target);
                }
            }
            return outgoing != null;
        }

        private MutableAudioFrame pollOutgoing(Crossfade current) {
            if (current.outgoingEnded || !current.outgoing.provide(current.outgoingFrame)) {
                return null;
            }
            if (current.outgoingFrame.isTerminator()) {
                current.outgoingEnded = true;
                return null;
            }
            return current.outgoingFrame;
        }

        private boolean renderCrossfade(Crossfade current, MutableAudioFrame target, MutableAudioFrame outgoing,
                                        MutableAudioFrame incoming) {
            if (current.complete()) {
                if (incoming == null) {
                    crossfadeOutput.markIncomingMissing();
                    return false;
                }
                crossfadeOutput.continueIncoming(target, outgoing, incoming);
            } else {
                if (outgoing == null && incoming == null) {
                    crossfadeOutput.markMissing();
                    return false;
                }
                crossfadeOutput.mix(target, outgoing, incoming, current.elapsedMs, current.phaseDurationMs);
                if (incoming != null) {
                    current.elapsedMs = Math.min(current.phaseDurationMs, current.elapsedMs + VocardCrossfadePcm.FRAME_MS);
                    current.lastOutput = System.nanoTime();
                    if (current.complete()) {
                        current.completed = current.lastOutput;
                    }
                }
            }
            long nextTimecode = current.outgoingTimecode + VocardCrossfadePcm.FRAME_MS;
            current.outgoingTimecode = outgoing == null ? nextTimecode : Math.max(current.outgoingTimecode, outgoing.getTimecode());
            target.setTimecode(current.outgoingTimecode);
            return true;
        }

        private boolean canScratch(AudioTrack track) {
            return track.isSeekable() && !track.getInfo().isStream && !isPaused() && getVolume() > 0 &&
                playbackId(track.getUserData()) != null;
        }

        private boolean waitingForSeek(LocalAudioTrackExecutor executor) {
            return isSeeking(executor) ||
                (executor.getAudioBuffer() instanceof VocardLiveBuffer live && live.awaitingSeekFrame());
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

        private synchronized ResponseEntity<?> scratch(double rate, boolean release, String id) {
            AudioTrack observed = getPlayingTrack();
            if (observed == null) {
                return PrepareController.error(409, "SCRATCH_PLAYBACK_UNAVAILABLE");
            }
            Object data = observed.getUserData();
            if (!id.equals(playbackId(data))) {
                return PrepareController.error(409, "SCRATCH_PLAYBACK_MISMATCH");
            }
            if (!release && crossfade != null) {
                return PrepareController.error(409, "SCRATCH_PLAYBACK_UNAVAILABLE");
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
                cancelOrdinaryPreparation();
                scratchOutput.reset();
            }
            super.setVolume(volume);
        }

        @Override
        public synchronized void setFilterFactory(PcmFilterFactory factory) {
            if (factory != null) {
                cancelOrdinaryPreparation();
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
                resetCrossfadeLeadIn();
            }
            super.setPaused(paused);
        }

        @Override
        public synchronized void stopTrack() {
            discardCrossfade(false);
            crossfadeFailure = null;
            adoptedCrossfade = null;
            if (!preserveRadioPreparation()) {
                cancelOrdinaryPreparation();
            }
            closeCrossfadeOutput();
            scratchOutput.reset();
            resetCrossfadeLeadIn();
            try {
                super.stopTrack();
            } finally {
                currentLiveShadow();
            }
        }

        private boolean preserveRadioPreparation() {
            Preparation preparation = pending.get();
            AudioTrack outgoing = getPlayingTrack();
            if (preparation == null || preparation.player != this || preparation.radioPlayback == null ||
                outgoing == null || !preparation.radioPlayback.equals(playbackId(outgoing.getUserData())) ||
                !(RequestContextHolder.getRequestAttributes() instanceof ServletRequestAttributes attributes)) {
                return false;
            }
            HttpServletRequest request = attributes.getRequest();
            // Only the authenticated, loopback player PATCH for this radio play may bridge STOPPED -> play.
            if (!"PATCH".equals(request.getMethod()) || !PrepareController.isLoopback(request) ||
                !preparation.radioPlayback.equals(request.getParameter("vocardPrefetchSkip")) || !canUse(preparation)) {
                return false;
            }
            preparation.handoffDeadline = System.nanoTime() + TimeUnit.MILLISECONDS.toNanos(RADIO_HANDOFF_TIMEOUT_MS);
            return true;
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
            discardCrossfade(true);
            cancelOrdinaryPreparation();
        }

        private synchronized void cancelOrdinaryPreparation() {
            Preparation preparation = pending.get();
            if (preparation != null && preparation.player == this &&
                (crossfade == null || crossfade.next != preparation)) {
                cancel(preparation);
            }
        }

        synchronized void cancel(Preparation preparation) {
            if (!preparation.adopted && !preparation.cancelled) {
                preparation.cancelled = true;
                preparation.executor.stop();
                VocardLiveBuffer.release(preparation.executor.getAudioBuffer());
            }
        }

        private byte[] encode(AudioTrack track) throws IOException {
            var output = new ByteArrayOutputStream();
            manager.upstream.encodeTrack(new MessageOutput(output), track);
            return output.toByteArray();
        }
    }

    private static final class Crossfade {
        final String playbackId;
        final InternalAudioTrack outgoing;
        final LocalAudioTrackExecutor outgoingExecutor;
        final Preparation next;
        final byte[] encoded;
        final int requestedDurationMs;
        double tempo;
        final long created = System.nanoTime();
        final MutableAudioFrame outgoingFrame = new MutableAudioFrame(ByteBuffer.allocate(VocardScratch.MAX_PACKET_BYTES));
        final MutableAudioFrame incomingFrame = new MutableAudioFrame(ByteBuffer.allocate(VocardScratch.MAX_PACKET_BYTES));
        boolean outgoingEnded;
        boolean incomingEnded;
        boolean started;
        boolean warming;
        int phaseDurationMs;
        int elapsedMs;
        long outgoingTimecode;
        long lastOutput;
        long completed;

        Crossfade(String playbackId, InternalAudioTrack outgoing, LocalAudioTrackExecutor outgoingExecutor,
                  Preparation next, byte[] encoded, int durationMs, double tempo) {
            this.playbackId = playbackId;
            this.outgoing = outgoing;
            this.outgoingExecutor = outgoingExecutor;
            this.next = next;
            this.encoded = encoded;
            this.requestedDurationMs = durationMs;
            this.tempo = tempo;
            this.outgoingTimecode = outgoing.getPosition();
        }

        boolean isReady() {
            var buffer = next.executor.getAudioBuffer();
            int minimum = Math.min(buffer.getFullCapacity(), 50);
            return buffer.getFullCapacity() - buffer.getRemainingCapacity() >= minimum;
        }

        boolean complete() {
            return started && elapsedMs == phaseDurationMs;
        }

        long ageMs() {
            return TimeUnit.NANOSECONDS.toMillis(System.nanoTime() - created);
        }

        long completeAgeMs() {
            return TimeUnit.NANOSECONDS.toMillis(System.nanoTime() - completed);
        }

        long outputAgeMs() {
            return TimeUnit.NANOSECONDS.toMillis(System.nanoTime() - lastOutput);
        }

        ResponseEntity<?> response() {
            if (!started) {
                return ResponseEntity.ok(Map.of("phase", "preparing"));
            }
            return ResponseEntity.ok(Map.of("phase", complete() ? "complete" : "mix", "elapsedMs", elapsedMs,
                "phaseDurationMs", phaseDurationMs, "positionMs", next.track.getPosition()));
        }
    }

    private record CrossfadeFailure(String playbackId, String code, String incident) {
        ResponseEntity<?> response() {
            return crossfadeError(409, code, incident);
        }
    }

    private static final class Preparation implements TrackStateListener {
        final PrefetchPlayer player;
        final InternalAudioTrack track;
        final byte[] encoded;
        final int volume;
        final LocalAudioTrackExecutor executor;
        final String radioPlayback;
        final long created = System.nanoTime();
        long handoffDeadline;
        volatile boolean adopted;
        volatile boolean cancelled;
        volatile FriendlyException failure;
        private TrackStateListener listener;

        Preparation(PrefetchPlayer player, InternalAudioTrack track, byte[] encoded, int volume,
                    AudioPlayerOptions options, int bufferMs, String radioPlayback) {
            this.player = player;
            this.track = track;
            this.encoded = encoded;
            this.volume = volume;
            this.radioPlayback = radioPlayback;
            var config = player.manager.getConfiguration();
            this.executor = new LocalAudioTrackExecutor(track,
                LIVE_DSP ? VocardLiveBuffer.configuration(config, options) : config,
                LIVE_DSP ? VocardLiveBuffer.sourceOptions(options) : options,
                player.manager.upstream.isUsingSeekGhosting(), bufferMs);
        }

        long ageMs() {
            return TimeUnit.NANOSECONDS.toMillis(System.nanoTime() - created);
        }

        boolean expired() {
            return ageMs() >= EXPIRY_MS || (handoffDeadline != 0 && System.nanoTime() - handoffDeadline >= 0);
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
