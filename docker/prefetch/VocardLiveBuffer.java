package vocard.prefetch;

import com.github.natanbc.lavadsp.timescale.TimescalePcmAudioFilter;
import com.sedmelluq.discord.lavaplayer.filter.PcmFilterFactory;
import com.sedmelluq.discord.lavaplayer.filter.AudioPostProcessor;
import com.sedmelluq.discord.lavaplayer.filter.FinalPcmAudioFilter;
import com.sedmelluq.discord.lavaplayer.filter.UserProvidedAudioFilters;
import com.sedmelluq.discord.lavaplayer.format.AudioDataFormat;
import com.sedmelluq.discord.lavaplayer.format.transcoder.AudioChunkEncoder;
import com.sedmelluq.discord.lavaplayer.player.AudioConfiguration;
import com.sedmelluq.discord.lavaplayer.player.AudioPlayerOptions;
import com.sedmelluq.discord.lavaplayer.track.playback.AllocatingAudioFrameBuffer;
import com.sedmelluq.discord.lavaplayer.track.playback.AudioFrame;
import com.sedmelluq.discord.lavaplayer.track.playback.AudioFrameBuffer;
import com.sedmelluq.discord.lavaplayer.track.playback.AudioProcessingContext;
import com.sedmelluq.discord.lavaplayer.track.playback.ImmutableAudioFrame;
import com.sedmelluq.discord.lavaplayer.track.playback.TerminatorAudioFrame;
import java.nio.ByteBuffer;
import java.nio.ByteOrder;
import java.nio.ShortBuffer;
import java.util.ArrayDeque;
import java.util.List;
import java.util.UUID;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.TimeoutException;
import java.util.concurrent.atomic.AtomicBoolean;
import org.slf4j.LoggerFactory;

import static com.sedmelluq.discord.lavaplayer.format.StandardAudioDataFormats.DISCORD_OPUS;
import static com.sedmelluq.discord.lavaplayer.format.StandardAudioDataFormats.DISCORD_PCM_S16_LE;

/** Buffer neutral PCM from the decoder. Only the consumer owns the live filters and Opus state. */
final class VocardLiveBuffer extends AllocatingAudioFrameBuffer {
    // Koe fills its 600 ms packet queue in one burst when a voice player starts.
    // Once handed off, keep only two frames ahead of the live controls.
    private static final int STARTUP_FRAMES = 600 / 20 + 2;
    private static final int OUTPUT_FRAMES = 2;
    private int limit = STARTUP_FRAMES;
    private long firstPacketAt;
    private static final int RAMP_SAMPLES = 48 * 60;
    private static final int SEEK_RAMP_SAMPLES = DISCORD_OPUS.sampleRate * 2 / 1000;
    private final AudioProcessingContext context;
    private final ArrayDeque<AudioFrame> ready = new ArrayDeque<>();
    // The receiver keeps its decoder across seeks. Keep the matching encoder
    // on the render thread for the lifetime of this track, even when filters reset.
    private AudioChunkEncoder encoder;
    private FinalPcmAudioFilter output;
    private UserProvidedAudioFilters filters;
    private long expected = -1;
    private boolean closed;
    private Thread renderer;
    private int generation;
    // The source can refill before the player consumes its first new packet.
    private volatile boolean awaitingSeekFrame;
    private int rendering;
    private double sourcePosition;
    private final AudioPlayerOptions snapshot = new AudioPlayerOptions();
    private TimescalePcmAudioFilter stock;
    private VocardFxFilter effects;

    static AudioConfiguration configuration(AudioConfiguration original, AudioPlayerOptions controls) {
        var source = original.copy();
        source.setOutputFormat(DISCORD_PCM_S16_LE);
        source.setFilterHotSwapEnabled(false);
        source.setFrameBufferFactory((duration, format, stopping) ->
            new VocardLiveBuffer(duration, format, stopping, original, controls));
        return source;
    }

    static AudioPlayerOptions sourceOptions(AudioPlayerOptions controls) {
        var source = new AudioPlayerOptions();
        source.frameBufferDuration.set(controls.frameBufferDuration.get());
        return source;
    }

    private VocardLiveBuffer(int duration, AudioDataFormat format, AtomicBoolean stopping,
                             AudioConfiguration original, AudioPlayerOptions controls) {
        super(duration, format, stopping);
        var render = original.copy();
        render.setFilterHotSwapEnabled(false);
        context = new AudioProcessingContext(render, this, controls, DISCORD_OPUS);
    }

    static void release(AudioFrameBuffer buffer) {
        if (buffer instanceof VocardLiveBuffer live) live.close();
    }

    @Override public void consume(AudioFrame frame) throws InterruptedException {
        synchronized (synchronizer) {
            if (closed) throw new InterruptedException("DSP released");
            if (clearOnInsert) {
                clear();
                awaitingSeekFrame = true;
                clearOnInsert = false;
            }
            if (renderer == null && !DISCORD_OPUS.equals(frame.getFormat())) {
                renderer = new Thread(this::run, "vocard-live-dsp");
                renderer.setDaemon(true);
                renderer.start();
            }
        }
        // May wait for room in the *source* queue, never hold the DSP lock here.
        super.consume(frame);
        synchronized (synchronizer) {
            if (closed) super.clear();
            synchronizer.notifyAll();
        }
    }

    @Override public void clear() {
        synchronized (synchronizer) {
            generation++;
            ready.clear();
            super.clear();
            synchronizer.notifyAll();
        }
    }

    @Override protected void signalWaiters() {
        super.signalWaiters();
        synchronized (synchronizer) {
            synchronizer.notifyAll();
        }
    }

    private void close() {
        synchronized (synchronizer) {
            if (closed) return;
            closed = true;
            terminated = true;
            clear();
            if (renderer != null && renderer != Thread.currentThread()) renderer.interrupt();
        }
    }

    boolean awaitingSeekFrame() {
        return awaitingSeekFrame;
    }

    @Override public AudioFrame provide() {
        synchronized (synchronizer) {
            if (closed) return TerminatorAudioFrame.INSTANCE;
            if (renderer == null) {
                var frame = super.provide();
                if (awaitingSeekFrame && frame != null && !frame.isTerminator()) awaitingSeekFrame = false;
                return frame;
            }
            if (ready.isEmpty()) return null;
            if (limit == STARTUP_FRAMES) {
                // Short clips and slow live streams must not wait for a full burst indefinitely.
                if (ready.size() < STARTUP_FRAMES && !ready.peekLast().isTerminator() &&
                    System.nanoTime() - firstPacketAt < TimeUnit.MILLISECONDS.toNanos(120)) return null;
                limit = OUTPUT_FRAMES;
            }
            var frame = ready.remove();
            synchronizer.notifyAll();
            if (frame.isTerminator()) {
                if (clearOnInsert) return null;
                terminated = true;
            } else if (awaitingSeekFrame) {
                awaitingSeekFrame = false;
            }
            return frame;
        }
    }

    @Override public AudioFrame provide(long timeout, TimeUnit unit)
        throws InterruptedException, TimeoutException {
        long left = unit.toNanos(timeout);
        long end = System.nanoTime() + left;
        synchronized (synchronizer) {
            AudioFrame result;
            while ((result = provide()) == null && left > 0) {
                TimeUnit.NANOSECONDS.timedWait(synchronizer, left);
                left = end - System.nanoTime();
            }
            return result;
        }
    }

    private void publish(AudioFrame frame) throws InterruptedException {
        synchronized (synchronizer) {
            while (!closed && rendering == generation && ready.size() >= limit)
                synchronizer.wait();
            if (closed) throw new InterruptedException("DSP released");
            if (rendering == generation) {
                if (ready.isEmpty()) firstPacketAt = System.nanoTime();
                ready.add(frame);
                synchronizer.notifyAll();
            }
        }
    }

    private void run() {
        try {
            while (true) {
                AudioFrame raw = null;
                boolean reset;
                synchronized (synchronizer) {
                    while (!closed && (ready.size() >= limit || (raw = super.provide()) == null))
                        synchronizer.wait();
                    if (closed) return;
                    if (raw.isTerminator()) {
                        // super.provide marks source EOF. Hold waitForTermination until the
                        // consumer actually receives the last DSP frame, or a seek supersedes it.
                        terminated = false;
                        if (clearOnInsert) continue;
                    }
                    reset = rendering != generation;
                    rendering = generation;
                }
                if (raw.isTerminator()) {
                    if (filters != null) {
                        filters.flush();
                        // LavaDSP's stock flush queues its tail but does not forward it.
                        if (stock != null) stock.process(new float[2][1], 0, 0);
                        output.flush();
                    }
                    publish(raw);
                    synchronized (synchronizer) {
                        while (!closed && !terminated && rendering == generation) synchronizer.wait();
                        if (closed || terminated) return;
                    }
                    continue;
                }
                render(raw, reset);
            }
        } catch (InterruptedException stopped) {
            Thread.currentThread().interrupt();
        } catch (RuntimeException failure) {
            LoggerFactory.getLogger(VocardLiveBuffer.class).warn(
                "DJ_LIVE_DSP_FAILED id={} version={} component=liveDsp stage=render reason={}",
                UUID.randomUUID(), VocardFxExtension.VERSION, failure.getClass().getSimpleName());
        } finally {
            try {
                closePipeline();
            } finally {
                try {
                    if (encoder != null) encoder.close();
                } finally {
                    close();
                }
            }
        }
    }

    private void closePipeline() {
        if (filters != null) filters.close();
        if (output != null) output.close();
        filters = null;
        output = null;
    }

    private PcmFilterFactory applied;

    private void render(AudioFrame raw, boolean reset) throws InterruptedException {
        long time = raw.getTimecode();
        PcmFilterFactory requested = context.playerOptions.filterFactory.get();
        VocardFxFilter seekEffects = null;
        if (reset || filters == null || Math.abs(time - expected) > 2) {
            if (requested == applied) seekEffects = effects;
            closePipeline();
            sourcePosition = time;
            boolean resumeAfterSeek = reset && encoder != null;
            if (encoder == null) encoder = DISCORD_OPUS.createEncoder(context.configuration);
            output = new FinalPcmAudioFilter(context, List.of(new Output(resumeAfterSeek)));
            output.seekPerformed(time, time);
        }
        if (filters == null || requested != applied) {
            var previous = filters;
            if (previous != null && stock != null) {
                previous.flush();
                stock.process(new float[2][1], 0, 0);
            }
            var priorStock = stock;
            stock = null;
            effects = null;
            snapshot.filterFactory.set(requested == null ? null : (track, format, sink) -> {
                var chain = requested.buildChain(track, format, sink);
                for (var stage : chain) {
                    if (stage instanceof TimescalePcmAudioFilter scale) stock = scale;
                    if (stage instanceof VocardFxFilter fx) effects = fx;
                }
                return chain;
            });
            // Build first, so VocardFxContinuity can hand the native converter to the next ramp.
            filters = new UserProvidedAudioFilters(
                new AudioProcessingContext(context.configuration, this, snapshot, DISCORD_OPUS), output);
            applied = requested;
            if (previous != null) {
                try {
                    if (priorStock == null) previous.flush();
                } finally {
                    previous.close();
                }
            } else {
                if (effects != null && seekEffects != null) effects.resumeAfterSeek(seekEffects);
                filters.seekPerformed(time, time);
            }
        }
        expected = time + 20;
        filters.process(ByteBuffer.wrap(raw.getData()).order(ByteOrder.LITTLE_ENDIAN).asShortBuffer());
    }

    private final class Output implements AudioPostProcessor {
        private int volume = context.playerOptions.volumeLevel.get();
        private double gain = multiplier(volume);
        private double target = gain;
        private int remaining;

        Output(boolean resumeAfterSeek) {
            if (resumeAfterSeek) {
                gain = 0;
                remaining = SEEK_RAMP_SAMPLES;
            }
        }

        @Override public void process(long time, ShortBuffer pcm) throws InterruptedException {
            int requested = context.playerOptions.volumeLevel.get();
            if (volume != requested) {
                volume = requested;
                target = multiplier(volume);
                remaining = RAMP_SAMPLES;
            }
            if (gain != 1 || remaining > 0) {
                for (int i = pcm.position(); i < pcm.limit(); i += 2) {
                    if (remaining > 0) gain += (target - gain) / remaining--;
                    pcm.put(i, scale(pcm.get(i)));
                    pcm.put(i + 1, scale(pcm.get(i + 1)));
                }
            }
            double rate = effects != null ? effects.playbackRate() : stock == null ? 1 : stock.getSpeed() * stock.getRate();
            publish(new ImmutableAudioFrame(Math.round(sourcePosition), encoder.encode(pcm), volume, DISCORD_OPUS));
            sourcePosition += 20 * rate;
        }

        private short scale(short sample) {
            return (short) Math.max(Short.MIN_VALUE, Math.min(Short.MAX_VALUE, Math.round(sample * gain)));
        }

        @Override public void close() {
            // The filter chain owns this processor, the renderer owns the encoder.
        }
    }

    // Same curve as Lavaplayer's PcmVolumeProcessor, with unity at 100.
    private static double multiplier(int volume) {
        if (volume == 100) return 1;
        return volume <= 150 ? Math.tan(volume * 0.0079f) : 2.4621 * volume / 150;
    }
}
