package vocard.prefetch;

import com.github.natanbc.lavadsp.timescale.TimescalePcmAudioFilter;
import com.sedmelluq.discord.lavaplayer.filter.FloatPcmAudioFilter;
import com.sedmelluq.discord.lavaplayer.format.AudioDataFormat;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.Comparator;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;

import static vocard.prefetch.VocardFxExtension.MAX_SOURCE_BRANCHES;
import vocard.prefetch.VocardFxExtension.Effects;
import vocard.prefetch.VocardFxExtension.FixedEffect;
import vocard.prefetch.VocardFxExtension.Kind;
import vocard.prefetch.VocardFxExtension.Timescale;
import vocard.prefetch.VocardFxExtension.WeightedEffects;

final class VocardFxFilter implements FloatPcmAudioFilter {
    private FixedCrossfade beforeTimescale;
    private FixedCrossfade afterTimescale;
    private TimescalePcmAudioFilter timescale;
    private TimescaleSink timescaleSink;
    private VocardVarispeed linked;

    // SoundTouch keeps a partial window of PCM. Reuse it across live ramps rather than
    // flushing to silence and re-priming from the next part of the track.
    private static final class TimescaleSink implements FloatPcmAudioFilter {
        FixedCrossfade target;
        @Override public void process(float[][] input, int offset, int length) throws InterruptedException {
            target.process(input, offset, length);
        }
        @Override public void seekPerformed(long requested, long provided) {}
        @Override public void flush() {}
        @Override public void close() {}
    }

    double playbackRate() {
        if (linked != null) return linked.speed();
        return timescale == null ? 1 : timescale.getSpeed() * timescale.getRate();
    }

    private Timescale currentScale() {
        if (linked != null) return new Timescale(linked.speed(), linked.speed(), 1);
        return timescale == null ? Timescale.IDENTITY
            : new Timescale(timescale.getSpeed(), timescale.getPitch(), timescale.getRate());
    }

    private boolean useLinkedRate() {
        var target = to.timescale();
        return timescale == null && from.rate() == 1 && target.rate() == 1 &&
            from.speed() == from.pitch() && target.speed() == target.pitch() &&
            from.speed() >= 0.5 && from.speed() <= 1 && target.speed() >= 0.5 && target.speed() <= 1 &&
            (speedFrames == pitchFrames || from.speed() == target.speed());
    }
    private Timescale from;
    private List<WeightedEffects> fromMix;
    private final Effects to;
    private final AudioDataFormat format;
    private final FloatPcmAudioFilter downstream;
    private int durationFrames;
    private int speedFrames;
    private int pitchFrames;
    private int rateFrames;
    private double rampFrames;
    private final boolean tuning;
    private final int timescaleStep;
    private float[][] flushInput;
    private int untilNextUpdate;
    private double elapsed;
    private boolean keepChainsForRebuild;
    private Timescale retiredTimescale;

    VocardFxFilter(Timescale from, List<WeightedEffects> fromMix, Effects to, int durationFrames,
                   int speedFrames, int pitchFrames, int rateFrames, boolean tuning,
                   AudioDataFormat format, FloatPcmAudioFilter downstream) {
        this.from = from;
        this.fromMix = fromMix;
        this.to = to;
        this.format = format;
        this.downstream = downstream;
        this.durationFrames = durationFrames;
        this.speedFrames = speedFrames;
        this.pitchFrames = pitchFrames;
        this.rateFrames = rateFrames;
        this.tuning = tuning;
        this.timescaleStep = Math.max(1, format.sampleRate / 200);
        this.untilNextUpdate = timescaleStep;
    }

    private void initialize(Map<List<FixedEffect>, FixedChain> chains, boolean keepNativeTimescale) {
        rampFrames = Math.max(from.speed() == to.timescale().speed() ? 0 : speedFrames,
            Math.max(from.pitch() == to.timescale().pitch() ? 0 : pitchFrames,
                from.rate() == to.timescale().rate() ? 0 : rateFrames));
        if (!keepNativeTimescale && timescale == null && linked == null &&
            from.equals(Timescale.IDENTITY) && to.timescale().equals(Timescale.IDENTITY)) {
            beforeTimescale = new FixedCrossfade(fromMix, to.fixed(), durationFrames, format, downstream, chains);
        } else {
            // Lavalink applies karaoke after timescale and the other fixed effects before it.
            afterTimescale = new FixedCrossfade(selectStages(fromMix, true), selectEffects(to.fixed(), true),
                durationFrames, format, downstream, chains);
            if (!keepNativeTimescale && useLinkedRate()) {
                if (linked == null) linked = new VocardVarispeed(format.channelCount);
                linked.route(afterTimescale);
            } else {
                if (timescale == null) {
                    timescaleSink = new TimescaleSink();
                    timescale = new TimescalePcmAudioFilter(timescaleSink, format.channelCount, format.sampleRate);
                }
                timescaleSink.target = afterTimescale;
            }
            applyTimescale(true);
            flushInput = new float[format.channelCount][1];
            beforeTimescale = new FixedCrossfade(selectStages(fromMix, false), selectEffects(to.fixed(), false),
                durationFrames, format, linked != null ? linked : timescale, chains);
        }
    }

    void resumeAfterSeek(VocardFxFilter prior) {
        if (prior.beforeTimescale == null) return;
        // The same transition keeps its PCM progress. Its delay lines and converters start empty.
        from = prior.from;
        fromMix = prior.fromMix;
        durationFrames = prior.durationFrames;
        speedFrames = prior.speedFrames;
        pitchFrames = prior.pitchFrames;
        rateFrames = prior.rateFrames;
        untilNextUpdate = prior.untilNextUpdate;
        elapsed = prior.elapsed;
        initialize(new LinkedHashMap<>(), prior.timescale != null);
        beforeTimescale.advanceTo(prior.beforeTimescale.elapsed);
        if (afterTimescale != null) afterTimescale.advanceTo(prior.afterTimescale.elapsed);
    }

    void continueAfter(VocardFxFilter prior) {
        keepChainsForRebuild = true;
        if (prior == null || prior.beforeTimescale == null || !format.equals(prior.format)) {
            return;
        }
        boolean live = prior.retiredTimescale == null;
        if (live) {
            prior.retiredTimescale = prior.currentScale();
            timescale = prior.timescale;
            timescaleSink = prior.timescaleSink;
            prior.timescale = null;
            prior.timescaleSink = null;
        }
        if (tuning || !from.equals(to.timescale()) || !fromMix.equals(List.of(new WeightedEffects(1, to.fixed())))) {
            from = prior.retiredTimescale;
            fromMix = prior.currentFixedMix();
        }
        if (tuning) {
            // Supersede only changed destinations. Continue the other axes from the actual PCM playhead.
            Timescale previousTarget = prior.to.timescale();
            Timescale target = to.timescale();
            if (previousTarget.speed() == target.speed()) speedFrames = prior.remaining(prior.speedFrames);
            if (previousTarget.pitch() == target.pitch()) pitchFrames = prior.remaining(prior.pitchFrames);
            if (previousTarget.rate() == target.rate()) rateFrames = prior.remaining(prior.rateFrames);
            if (prior.to.fixed().equals(to.fixed())) durationFrames = prior.remaining(prior.durationFrames);
        }
        if (live && prior.linked != null) {
            if (useLinkedRate()) {
                linked = prior.linked;
            } else {
                try {
                    prior.linked.flush();
                } catch (InterruptedException stopped) {
                    Thread.currentThread().interrupt();
                }
            }
            prior.linked = null;
        }
        var chains = new LinkedHashMap<List<FixedEffect>, FixedChain>();
        prior.beforeTimescale.takeChains(chains);
        if (prior.afterTimescale != null) {
            prior.afterTimescale.takeChains(chains);
        }
        try {
            initialize(chains, false);
        } finally {
            chains.values().forEach(FixedChain::close);
        }
    }

    private List<WeightedEffects> currentFixedMix() {
        double mix = blend(durationFrames);
        if (mix == 1) {
            return List.of(new WeightedEffects(1, to.fixed()));
        }
        var weights = new LinkedHashMap<List<FixedEffect>, Double>();
        for (WeightedEffects branch : fromMix) {
            weights.merge(branch.fixed(), branch.weight() * (1 - mix), Double::sum);
        }
        if (mix > 0) {
            weights.merge(to.fixed(), mix, Double::sum);
        }
        var branches = new ArrayList<>(weights.entrySet());
        if (branches.size() > MAX_SOURCE_BRANCHES) {
            branches.sort(Map.Entry.comparingByValue(Comparator.reverseOrder()));
            branches.subList(MAX_SOURCE_BRANCHES, branches.size()).clear();
        }
        double total = branches.stream().mapToDouble(Map.Entry::getValue).sum();
        return branches.stream().map(branch -> new WeightedEffects(branch.getValue() / total, branch.getKey())).toList();
    }

    private int remaining(int frames) {
        return (int) Math.ceil(Math.max(0, frames - elapsed));
    }

    private static List<WeightedEffects> selectStages(List<WeightedEffects> mix, boolean karaoke) {
        return mix.stream().map(branch -> new WeightedEffects(branch.weight(), selectEffects(branch.fixed(), karaoke)))
            .toList();
    }

    private static List<FixedEffect> selectEffects(List<FixedEffect> effects, boolean karaoke) {
        return effects.stream().filter(effect -> (effect.kind() == Kind.KARAOKE) == karaoke).toList();
    }

    @Override
    public void process(float[][] input, int offset, int length) throws InterruptedException {
        if (beforeTimescale == null) {
            initialize(new LinkedHashMap<>(), false);
        }
        double outputFramesPerInputFrame = outputFramesPerInputFrame();
        if (timescale != null || linked != null) {
            while (length > 0 && elapsed < rampFrames) {
                // Land on each deadline before processing the next block.
                double deadline = rampFrames;
                if (speedFrames > elapsed) deadline = Math.min(deadline, speedFrames);
                if (pitchFrames > elapsed) deadline = Math.min(deadline, pitchFrames);
                if (rateFrames > elapsed) deadline = Math.min(deadline, rateFrames);
                int remaining = (int) Math.ceil((deadline - elapsed) / outputFramesPerInputFrame);
                int block = Math.min(length, Math.min(remaining, untilNextUpdate));
                beforeTimescale.process(input, offset, block, outputFramesPerInputFrame);
                elapsed = block == remaining ? deadline : elapsed + block * outputFramesPerInputFrame;
                offset += block;
                length -= block;
                untilNextUpdate -= block;
                if (untilNextUpdate == 0 || elapsed >= deadline) {
                    applyTimescale(false);
                    outputFramesPerInputFrame = outputFramesPerInputFrame();
                    untilNextUpdate = timescaleStep;
                }
            }
        }
        if (length > 0) {
            beforeTimescale.process(input, offset, length, outputFramesPerInputFrame);
            elapsed = Math.min(Math.max(durationFrames, rampFrames), elapsed + length * outputFramesPerInputFrame);
        }
    }

    private double outputFramesPerInputFrame() {
        // Pitch does not change duration. SoundTouch emits PCM in bursts, so integrate
        // the current tempo and rate before the converter instead of using its output count.
        return 1 / playbackRate();
    }

    private void applyTimescale(boolean initial) {
        double speed = interpolate(from.speed(), to.timescale().speed(), blend(speedFrames));
        double pitch = interpolate(from.pitch(), to.timescale().pitch(), blend(pitchFrames));
        double rate = interpolate(from.rate(), to.timescale().rate(), blend(rateFrames));
        if (linked != null) {
            linked.setSpeed(speed, initial || elapsed >= rampFrames ? 0 : timescaleStep);
            return;
        }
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

    private double blend(int frames) {
        return frames == 0 ? 1 : smoothstep(Math.min(1, elapsed / frames));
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
        if (beforeTimescale == null) {
            return;
        }
        beforeTimescale.seekPerformed(requested, provided);
        if (afterTimescale != null) {
            if (linked != null) linked.seekPerformed(requested, provided);
            else timescale.seekPerformed(requested, provided);
            afterTimescale.seekPerformed(requested, provided);
        }
    }

    @Override
    public void flush() {
        if (retiredTimescale != null || beforeTimescale == null) {
            return;
        }
        try {
            beforeTimescale.flush();
            if (linked != null) {
                linked.flush();
                afterTimescale.flush();
            } else if (timescale != null) {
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
        if (retiredTimescale != null) {
            return;
        }
        retiredTimescale = currentScale();
        if (timescale != null) {
            timescale.close();
        }
        // Fixed LavaDSP stages are Java-only. The replacement can take over their history.
        if (!keepChainsForRebuild) {
            releaseRetiredChains();
        }
    }

    void releaseRetiredChains() {
        if (retiredTimescale == null) {
            return;
        }
        if (beforeTimescale != null) {
            beforeTimescale.close();
        }
        if (afterTimescale != null) {
            afterTimescale.close();
        }
    }

    private static final class FixedCrossfade implements FloatPcmAudioFilter {
        // ConverterPcmAudioFilter can emit multiple blocks above 4096 frames.
        private static final int BLOCK_FRAMES = 1024;
        private final FloatPcmAudioFilter downstream;
        private final List<FixedEffect> targetEffects;
        private FixedChain target;
        private final int durationFrames;
        private final float targetWeight;
        private List<WeightedChain> sources;
        private float[][] scratch;
        private float[][] sourceMix;
        private double elapsed;

        FixedCrossfade(List<WeightedEffects> from, List<FixedEffect> to, int durationFrames,
                       AudioDataFormat format, FloatPcmAudioFilter downstream,
                       Map<List<FixedEffect>, FixedChain> reusable) {
            this.downstream = downstream;
            this.durationFrames = durationFrames;
            targetEffects = to;
            target = takeChain(reusable, to, format);
            var weights = new LinkedHashMap<List<FixedEffect>, Float>();
            for (WeightedEffects branch : from) {
                weights.merge(branch.fixed(), (float) branch.weight(), Float::sum);
            }
            targetWeight = weights.getOrDefault(to, 0f);
            weights.remove(to);
            if (durationFrames > 0 && !weights.isEmpty()) {
                sources = new ArrayList<>(weights.size());
                weights.forEach((effects, weight) -> sources.add(
                    new WeightedChain(effects, takeChain(reusable, effects, format), weight)));
                scratch = new float[format.channelCount][BLOCK_FRAMES];
                sourceMix = new float[format.channelCount][BLOCK_FRAMES];
            }
        }

        private static FixedChain takeChain(Map<List<FixedEffect>, FixedChain> reusable, List<FixedEffect> effects,
                                            AudioDataFormat format) {
            var chain = reusable.remove(effects);
            return chain == null ? new FixedChain(effects, format) : chain;
        }

        void takeChains(Map<List<FixedEffect>, FixedChain> reusable) {
            if (sources != null) {
                for (WeightedChain source : sources) {
                    retainChain(reusable, source.effects, source.chain);
                }
                sources = null;
            }
            if (target != null) {
                retainChain(reusable, targetEffects, target);
                target = null;
            }
        }

        private static void retainChain(Map<List<FixedEffect>, FixedChain> reusable, List<FixedEffect> effects,
                                        FixedChain chain) {
            chain.output = null;
            if (effects.isEmpty()) {
                chain.close();
            } else {
                reusable.put(effects, chain);
            }
        }

        @Override
        public void process(float[][] input, int offset, int length) throws InterruptedException {
            process(input, offset, length, 1);
        }

        void process(float[][] input, int offset, int length, double outputFramesPerInputFrame)
                throws InterruptedException {
            while (sources != null && length > 0) {
                int remaining = (int) Math.ceil((durationFrames - elapsed) / outputFramesPerInputFrame);
                int block = Math.min(length, Math.min(BLOCK_FRAMES, remaining));
                mixSources(input, offset, block);
                target.first.process(input, offset, block);
                for (int frame = 0; frame < block; frame++) {
                    double progress = (elapsed + frame * outputFramesPerInputFrame) / durationFrames;
                    float mix = (float) smoothstep(progress);
                    float targetMix = mix + (1 - mix) * targetWeight;
                    for (int channel = 0; channel < scratch.length; channel++) {
                        int position = target.offset + frame;
                        float[] samples = target.output[channel];
                        samples[position] = (1 - mix) * sourceMix[channel][frame] + targetMix * samples[position];
                    }
                }
                downstream.process(target.output, target.offset, block);
                target.output = null;
                advanceTo(block == remaining ? durationFrames : elapsed + block * outputFramesPerInputFrame);
                offset += block;
                length -= block;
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

        void advanceTo(double frame) {
            elapsed = frame;
            if (elapsed >= durationFrames) {
                closeSources();
                sources = null;
                scratch = null;
                sourceMix = null;
            }
        }

        private void mixSources(float[][] input, int offset, int block) throws InterruptedException {
            for (float[] samples : sourceMix) {
                Arrays.fill(samples, 0, block, 0f);
            }
            for (WeightedChain source : sources) {
                for (int channel = 0; channel < scratch.length; channel++) {
                    System.arraycopy(input[channel], offset, scratch[channel], 0, block);
                }
                FixedChain chain = source.chain;
                chain.first.process(scratch, 0, block);
                for (int channel = 0; channel < scratch.length; channel++) {
                    for (int frame = 0; frame < block; frame++) {
                        sourceMix[channel][frame] += source.weight * chain.output[channel][chain.offset + frame];
                    }
                }
                chain.output = null;
            }
        }

        @Override
        public void seekPerformed(long requested, long provided) {
            if (sources != null) {
                sources.forEach(source -> source.chain.seekPerformed(requested, provided));
            }
            target.seekPerformed(requested, provided);
        }

        @Override
        public void flush() throws InterruptedException {
            if (sources != null) {
                for (WeightedChain source : sources) {
                    source.chain.flush();
                }
            }
            target.flush();
        }

        @Override
        public void close() {
            closeSources();
            sources = null;
            if (target != null) {
                target.close();
                target = null;
            }
        }

        private void closeSources() {
            if (sources != null) {
                sources.forEach(source -> source.chain.close());
            }
        }

        private record WeightedChain(List<FixedEffect> effects, FixedChain chain, float weight) {}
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
