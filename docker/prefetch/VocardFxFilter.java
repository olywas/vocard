package vocard.prefetch;

import com.github.natanbc.lavadsp.timescale.TimescalePcmAudioFilter;
import com.sedmelluq.discord.lavaplayer.filter.FloatPcmAudioFilter;
import com.sedmelluq.discord.lavaplayer.format.AudioDataFormat;
import java.util.ArrayList;
import java.util.List;

import vocard.prefetch.VocardFxExtension.Effects;
import vocard.prefetch.VocardFxExtension.FixedEffect;
import vocard.prefetch.VocardFxExtension.Kind;
import vocard.prefetch.VocardFxExtension.Timescale;

final class VocardFxFilter implements FloatPcmAudioFilter {
    private final FixedCrossfade beforeTimescale;
    private final FixedCrossfade afterTimescale;
    private final TimescalePcmAudioFilter timescale;
    private final Timescale from;
    private final Timescale to;
    private final int durationFrames;
    private final int timescaleStep;
    private final float[][] flushInput;
    private int untilNextUpdate;
    private double elapsed;

    VocardFxFilter(Effects from, Effects to, int durationFrames,
                   AudioDataFormat format, FloatPcmAudioFilter downstream) {
        this.from = from.timescale();
        this.to = to.timescale();
        this.durationFrames = durationFrames;
        this.timescaleStep = Math.max(1, format.sampleRate / 200);
        this.untilNextUpdate = timescaleStep;

        if (this.from.equals(Timescale.IDENTITY) && this.to.equals(Timescale.IDENTITY)) {
            timescale = null;
            afterTimescale = null;
            flushInput = null;
            beforeTimescale = new FixedCrossfade(from.fixed(), to.fixed(), durationFrames, format, downstream);
        } else {
            // Lavalink applies karaoke after timescale and the other fixed effects before it.
            afterTimescale = new FixedCrossfade(karaoke(from), karaoke(to), durationFrames, format, downstream);
            timescale = new TimescalePcmAudioFilter(afterTimescale, format.channelCount, format.sampleRate);
            applyTimescale(0);
            flushInput = new float[format.channelCount][1];
            beforeTimescale = new FixedCrossfade(preTimescaleEffects(from), preTimescaleEffects(to),
                durationFrames, format, timescale);
        }
    }

    private static List<FixedEffect> karaoke(Effects effects) {
        return effects.fixed().stream().filter(effect -> effect.kind() == Kind.KARAOKE).toList();
    }

    private static List<FixedEffect> preTimescaleEffects(Effects effects) {
        return effects.fixed().stream().filter(effect -> effect.kind() != Kind.KARAOKE).toList();
    }

    @Override
    public void process(float[][] input, int offset, int length) throws InterruptedException {
        double outputFramesPerInputFrame = outputFramesPerInputFrame();
        if (timescale != null && !from.equals(to)) {
            while (length > 0 && elapsed < durationFrames) {
                int remaining = (int) Math.ceil((durationFrames - elapsed) / outputFramesPerInputFrame);
                int block = Math.min(length, Math.min(remaining, untilNextUpdate));
                beforeTimescale.process(input, offset, block, outputFramesPerInputFrame);
                elapsed = block == remaining ? durationFrames : elapsed + block * outputFramesPerInputFrame;
                offset += block;
                length -= block;
                untilNextUpdate -= block;
                if (untilNextUpdate == 0 || elapsed >= durationFrames) {
                    applyTimescale(smoothstep(Math.min(1, elapsed / durationFrames)));
                    outputFramesPerInputFrame = outputFramesPerInputFrame();
                    untilNextUpdate = timescaleStep;
                }
            }
        }
        if (length > 0) {
            beforeTimescale.process(input, offset, length, outputFramesPerInputFrame);
        }
    }

    private double outputFramesPerInputFrame() {
        // Pitch does not change duration. SoundTouch emits PCM in bursts, so integrate
        // the current tempo and rate before the converter instead of using its output count.
        return timescale == null ? 1 : 1 / (timescale.getSpeed() * timescale.getRate());
    }

    private void applyTimescale(double mix) {
        double speed = interpolate(from.speed(), to.speed(), mix);
        double pitch = interpolate(from.pitch(), to.pitch(), mix);
        double rate = interpolate(from.rate(), to.rate(), mix);
        if (timescale.getSpeed() != speed) {
            timescale.setSpeed(speed);
        }
        if (timescale.getPitch() != pitch) {
            timescale.setPitch(pitch);
        }
        if (timescale.getRate() != rate) {
            timescale.setRate(rate);
        }
    }

    private static double interpolate(double from, double to, double mix) {
        return mix == 1 ? to : from + (to - from) * mix;
    }

    private static double smoothstep(double mix) {
        return mix * mix * (3 - 2 * mix);
    }

    @Override
    public void seekPerformed(long requested, long provided) {
        // A seek resets the native histories without rewinding the envelopes.
        beforeTimescale.seekPerformed(requested, provided);
        if (timescale != null) {
            timescale.seekPerformed(requested, provided);
            afterTimescale.seekPerformed(requested, provided);
        }
    }

    @Override
    public void flush() {
        try {
            beforeTimescale.flush();
            if (timescale != null) {
                timescale.flush();
                // The upstream flush queues the tail; a zero-input call forwards it.
                timescale.process(flushInput, 0, 0);
                afterTimescale.flush();
            }
        } catch (InterruptedException interrupted) {
            // Lavaplayer catches filter flush exceptions without restoring the interrupt.
            Thread.currentThread().interrupt();
        }
    }

    @Override
    public void close() {
        beforeTimescale.close();
        if (timescale != null) {
            timescale.close();
            afterTimescale.close();
        }
    }

    private static final class FixedCrossfade implements FloatPcmAudioFilter {
        // ConverterPcmAudioFilter can emit multiple blocks above 4096 frames.
        private static final int BLOCK_FRAMES = 1024;
        private final FloatPcmAudioFilter downstream;
        private final FixedChain target;
        private final int durationFrames;
        private FixedChain source;
        private float[][] scratch;
        private double elapsed;

        FixedCrossfade(List<FixedEffect> from, List<FixedEffect> to, int durationFrames,
                       AudioDataFormat format, FloatPcmAudioFilter downstream) {
            this.downstream = downstream;
            this.durationFrames = durationFrames;
            target = new FixedChain(to, format);
            if (!from.equals(to)) {
                source = new FixedChain(from, format);
                scratch = new float[format.channelCount][BLOCK_FRAMES];
            }
        }

        @Override
        public void process(float[][] input, int offset, int length) throws InterruptedException {
            process(input, offset, length, 1);
        }

        void process(float[][] input, int offset, int length, double outputFramesPerInputFrame)
                throws InterruptedException {
            while (source != null && length > 0) {
                int remaining = (int) Math.ceil((durationFrames - elapsed) / outputFramesPerInputFrame);
                int block = Math.min(length, Math.min(BLOCK_FRAMES, remaining));
                for (int channel = 0; channel < scratch.length; channel++) {
                    System.arraycopy(input[channel], offset, scratch[channel], 0, block);
                }
                source.first.process(scratch, 0, block);
                target.first.process(input, offset, block);

                for (int frame = 0; frame < block; frame++) {
                    double progress = (elapsed + frame * outputFramesPerInputFrame) / durationFrames;
                    float mix = (float) smoothstep(progress);
                    for (int channel = 0; channel < scratch.length; channel++) {
                        int position = source.offset + frame;
                        float[] samples = source.output[channel];
                        samples[position] += (target.output[channel][target.offset + frame] - samples[position]) * mix;
                    }
                }
                downstream.process(source.output, source.offset, block);
                source.output = null;
                target.output = null;
                elapsed = block == remaining ? durationFrames : elapsed + block * outputFramesPerInputFrame;
                offset += block;
                length -= block;
                if (elapsed >= durationFrames) {
                    source.close();
                    source = null;
                    scratch = null;
                }
            }

            while (length > 0) {
                int block = target.filters.isEmpty() ? length : Math.min(length, BLOCK_FRAMES);
                target.first.process(input, offset, block);
                downstream.process(target.output, target.offset, block);
                target.output = null;
                offset += block;
                length -= block;
            }
        }

        @Override
        public void seekPerformed(long requested, long provided) {
            if (source != null) {
                source.seekPerformed(requested, provided);
            }
            target.seekPerformed(requested, provided);
        }

        @Override
        public void flush() throws InterruptedException {
            if (source != null) {
                source.flush();
            }
            target.flush();
        }

        @Override
        public void close() {
            if (source != null) {
                source.close();
            }
            target.close();
        }
    }

    private static final class FixedChain implements FloatPcmAudioFilter {
        private final List<FloatPcmAudioFilter> filters;
        private final FloatPcmAudioFilter first;
        private float[][] output;
        private int offset;

        FixedChain(List<FixedEffect> effects, AudioDataFormat format) {
            filters = new ArrayList<>(effects.size());
            FloatPcmAudioFilter next = this;
            for (FixedEffect effect : effects) {
                next = effect.build(format, next);
                // All DSP stages forward PCM synchronously. Lavalink invokes the lifecycle separately.
                filters.add(0, next);
            }
            first = next;
        }

        @Override
        public void process(float[][] input, int offset, int length) {
            output = input;
            this.offset = offset;
        }

        @Override
        public void seekPerformed(long requested, long provided) {
            for (var filter : filters) {
                filter.seekPerformed(requested, provided);
            }
        }

        @Override
        public void flush() throws InterruptedException {
            for (var filter : filters) {
                filter.flush();
            }
        }

        @Override
        public void close() {
            for (var filter : filters) {
                filter.close();
            }
        }
    }
}