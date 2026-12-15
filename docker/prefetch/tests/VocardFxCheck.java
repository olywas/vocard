package vocard.prefetch;

import com.github.natanbc.lavadsp.distortion.DistortionPcmAudioFilter;
import com.github.natanbc.lavadsp.karaoke.KaraokePcmAudioFilter;
import com.github.natanbc.lavadsp.lowpass.LowPassPcmAudioFilter;
import com.github.natanbc.lavadsp.rotation.RotationPcmAudioFilter;
import com.github.natanbc.lavadsp.tremolo.TremoloPcmAudioFilter;
import com.github.natanbc.lavadsp.util.VectorSupport;
import com.github.natanbc.lavadsp.vibrato.VibratoPcmAudioFilter;
import com.sedmelluq.discord.lavaplayer.filter.FloatPcmAudioFilter;
import com.sedmelluq.discord.lavaplayer.filter.UserProvidedAudioFilters;
import com.sedmelluq.discord.lavaplayer.format.StandardAudioDataFormats;
import com.sedmelluq.discord.lavaplayer.player.AudioConfiguration;
import com.sedmelluq.discord.lavaplayer.player.AudioPlayerOptions;
import com.sedmelluq.discord.lavaplayer.track.playback.AllocatingAudioFrameBuffer;
import com.sedmelluq.discord.lavaplayer.track.playback.AudioProcessingContext;
import com.sedmelluq.discord.lavaplayer.track.playback.ImmutableAudioFrame;
import dev.arbjerg.lavalink.api.AudioFilterExtension;
import java.util.List;
import kotlinx.serialization.json.Json;
import kotlinx.serialization.json.JsonElement;

public final class VocardFxCheck {
    private static final int RATE = 48_000;
    private static final int TONE = 440;
    private static final String DRY = "{}";
    private static final String NIGHTCORE = """
        {"timescale":{"speed":1.25,"pitch":1.3}}
        """;
    private static final String VAPORWAVE = """
        {"timescale":{"speed":0.8,"pitch":0.8}}
        """;

    public static void main(String[] args) throws Exception {
        AudioFilterExtension extension;
        try {
            extension = (AudioFilterExtension) Class.forName("vocard.prefetch.VocardFxExtension")
                .getConstructor().newInstance();
        } catch (ClassNotFoundException missing) {
            throw new AssertionError("The vocardFx extension is missing", missing);
        }
        checkInterruptedFixedFade(extension);
        checkStatefulHotSwap(extension, "tremolo", "{\"tremolo\":{\"frequency\":0.5,\"depth\":1}}", false);
        checkStatefulHotSwap(extension, "rotation", "{\"rotation\":{\"rotationHz\":1}}", false);
        checkStatefulHotSwap(extension, "vibrato", "{\"vibrato\":{\"frequency\":3,\"depth\":0.8}}", true);
        checkStatefulHotSwap(extension, "low-pass", "{\"lowPass\":{\"smoothing\":20}}", true);
        checkSteadyPresetHotSwap(extension);
        checkImmediatePresetHasNoRamp(extension);
        checkHotSwapUsesProcessedFrames(extension);
        checkHotSwapUsesActualTimescale(extension);
        checkDspHistoryDoesNotCrossPipelines(extension);
        checkExtendedDurations(extension);
        checkConfiguration(extension);
        checkCrossfadeAndSeek(extension);
        checkFixedEffectOrder(extension);
        checkTimescale(extension, "Nightcore in", DRY, NIGHTCORE, 440, 572, 1.25);
        checkTimescale(extension, "Nightcore out", NIGHTCORE, DRY, 572, 440, 1);
        checkTimescale(extension, "Vaporwave in", DRY, VAPORWAVE, 440, 352, 0.8);
        checkTimescale(extension, "Vaporwave out", VAPORWAVE, DRY, 352, 440, 1);
        checkTimescale(extension, "Vaporwave ramp interrupted by Nightcore", """
            {"timescale":{"speed":0.9,"pitch":0.9}}
            """, NIGHTCORE, 396, 572, 1.25);
        checkTimescale(extension, "Independent rate", DRY, """
            {"timescale":{"speed":0.9,"pitch":0.95,"rate":1.2}}
            """, 440, 502, 1.08);
        checkShortTrackFlush(extension);
        checkIndependentTuning(extension);
        checkTuningRetarget(extension);
        checkInterruptedFlush(extension, NIGHTCORE, 120);
        checkInterruptedFlush(extension, VAPORWAVE, 8);
        checkLinkedRateContinuity(extension);
        checkSlowTransitionDuration(extension);
        System.out.println("Vocard FX PCM transitions, final filters, seeks and flush OK");
    }

    private static void checkConfiguration(AudioFilterExtension extension) {
        require(extension.getName().equals("vocardFx"), "Wrong extension name");
        require(!extension.isEnabled(transition(80, DRY, DRY)), "Dry-to-dry must bypass the extension");
        for (String invalid : new String[] {
            "{}", "[]",
            "{\"durationMs\":0,\"from\":{},\"to\":{}}",
            "{\"durationMs\":5001,\"from\":{},\"to\":{\"tremolo\":{}}}",
            "{\"durationMs\":\"800\",\"from\":{},\"to\":{}}",
            "{\"durationMs\":500,\"from\":{},\"to\":{\"timescale\":{\"rate\":0}}}",
            "{\"durationMs\":500,\"from\":{},\"to\":{\"lowPass\":{\"smoothing\":1e100}}}",
            "{\"durationMs\":500,\"from\":{},\"to\":{\"vibrato\":{\"frequency\":99}}}",
            "{\"durationMs\":500,\"from\":{},\"to\":{\"tremolo\":{}},\"fromMix\":[]}",
            """
                {"durationMs":500,"from":{},"to":{"tremolo":{}},
                 "fromMix":[{"weight":0.5,"effects":{}}]}
                """
        }) {
            var json = Json.Default.parseToJsonElement(invalid);
            require(!extension.isEnabled(json), "Invalid FX payload accepted: " + invalid);
            require(extension.build(json, StandardAudioDataFormats.DISCORD_OPUS, new Signal()) == null,
                "Invalid FX payload built: " + invalid);
        }
    }

    private static void checkInterruptedFixedFade(AudioFilterExtension extension) throws Exception {
        String wet = "{\"distortion\":{\"offset\":0.1,\"scale\":0}}";
        Signal output = new Signal();
        var entry = build(extension, transition(1_000, DRY, wet), output);
        try {
            constant(entry, RATE / 2);
            closeTo(output.left[output.size - 1], 0.25, 0.00002, "Entry fixture must reach half mix");
        } finally {
            entry.close();
        }

        var exit = build(extension, Json.Default.parseToJsonElement("""
            {"durationMs":1000,"from":%s,"to":{},
             "fromMix":[{"weight":0.5,"effects":{}},{"weight":0.5,"effects":%s}]}
            """.formatted(wet, wet)), output);
        try {
            constant(exit, RATE + 1);
            closeTo(output.left[RATE / 2], 0.25, 0.00002, "Exit jumped to the interrupted entry's target");
            closeTo(output.left[RATE], 0.325, 0.00002, "Exit did not fade out the existing mix");
            closeTo(output.left[RATE + RATE / 2], 0.4, 0.00002, "Exit did not restore dry audio");
        } finally {
            exit.close();
        }
    }

    private static void checkExtendedDurations(AudioFilterExtension extension) throws Exception {
        String wet = "{\"distortion\":{\"offset\":0.1,\"scale\":0}}";
        for (int durationMs : new int[] {500, 1000, 1500, 2000, 3000, 4000, 5000}) {
            var output = new Signal();
            var filter = build(extension, transition(durationMs, wet, DRY), output);
            int frames = durationMs * (RATE / 1_000);
            try {
                constant(filter, frames + 1);
                closeTo(output.left[frames / 2], 0.25, 0.00002, "Fade midpoint at " + durationMs + " ms");
                closeTo(output.left[frames], 0.4, 0.00002, "Fade end at " + durationMs + " ms");
            } finally {
                filter.close();
            }
        }
    }

    private static void checkStatefulHotSwap(AudioFilterExtension extension, String name, String wet,
                                             boolean toneInput) throws Exception {
        int boundary = RATE / 2;
        var entry = transition(1_000, DRY, wet);
        var output = new Signal();
        var reference = new Signal();
        var test = new HotSwap(extension, entry, output);
        var uninterrupted = build(extension, entry, reference);
        try {
            if (toneInput) {
                tone(test.pipeline, 0, boundary);
                tone(uninterrupted, 0, boundary + 20);
            } else {
                constant(test.pipeline, boundary);
                constant(uninterrupted, boundary + 20);
            }
            test.change(Json.Default.parseToJsonElement("""
                {"durationMs":1000,"from":%s,"to":{},
                 "fromMix":[{"weight":0.5,"effects":{}},{"weight":0.5,"effects":%s}]}
                """.formatted(wet, wet)));
            if (toneInput) {
                tone(test.pipeline, boundary, 20);
            } else {
                constant(test.pipeline, 20);
            }
            closeTo(output.left[boundary], reference.left[boundary], 0.00005, name + " reset on a PCM hot swap");
        } finally {
            test.pipeline.close();
            uninterrupted.close();
        }
    }

    private static void checkHotSwapUsesProcessedFrames(AudioFilterExtension extension) throws Exception {
        String wet = "{\"distortion\":{\"offset\":0.1,\"scale\":0}}";
        var output = new Signal();
        var test = new HotSwap(extension, transition(1_000, DRY, wet), output);
        int boundary = RATE / 10;
        try {
            constant(test.pipeline, boundary);
            // While output is stalled, the controller can outwait the ramp without feeding PCM.
            test.change(transition(1_000, wet, DRY));
            constant(test.pipeline, 20);
            closeTo(output.left[boundary], 0.3916, 0.00005, "An interrupted ramp must use processed PCM");
        } finally {
            test.pipeline.close();
        }
    }

    private static void checkSteadyPresetHotSwap(AudioFilterExtension extension) throws Exception {
        String wet = "{\"tremolo\":{\"frequency\":0.5,\"depth\":1}}";
        var output = new Signal();
        var test = new HotSwap(extension, transition(1, wet, wet), output);
        try {
            constant(test.pipeline, RATE / 2);
            closeTo(output.left[0], 0.2, 0.00005, "An immediate preset must be fully active on the first frame");
            test.change(transition(1_000, wet, DRY));
            constant(test.pipeline, 20);
            closeTo(output.left[RATE / 2], 0.4, 0.00005, "Fading a steady preset restarted tremolo phase");
            test.change(transition(1, wet, wet));
            constant(test.pipeline, 20);
            closeTo(output.left[RATE / 2 + 20], 0.4, 0.0005, "Immediate re-enable should keep the tremolo phase");
        } finally {
            test.pipeline.close();
        }
    }

    private static void checkImmediatePresetHasNoRamp(AudioFilterExtension extension) throws Exception {
        String wet = "{\"distortion\":{\"offset\":0.1,\"scale\":0}}";
        var output = new Signal();
        var test = new HotSwap(extension, transition(1_000, DRY, wet), output);
        int boundary = RATE / 10;
        try {
            constant(test.pipeline, boundary);
            test.change(transition(1, wet, wet));
            constant(test.pipeline, 20);
            closeTo(output.left[boundary], 0.1, 0.00005, "A stationary preset resumed the old ramp on its first frame");
        } finally {
            test.pipeline.close();
        }
    }

    private static void checkHotSwapUsesActualTimescale(AudioFilterExtension extension) throws Exception {
        var output = new Signal();
        var test = new HotSwap(extension, transition(1_000, DRY, VAPORWAVE), output);
        int boundary = RATE / 4;
        try {
            tone(test.pipeline, 0, boundary);
            test.change(transition(1_000, VAPORWAVE, NIGHTCORE));
            tone(test.pipeline, boundary, RATE * 2);
            closeTo(frequency(output, 14_000, 17_000), 429, 24, "Hot swap used the previous target pitch");
            closeTo(frequency(output, output.size - 14_400, output.size - 4_800), 572, 14, "Hot swap final pitch");
        } finally {
            test.pipeline.close();
        }
    }

    private static void checkDspHistoryDoesNotCrossPipelines(AudioFilterExtension extension) throws Exception {
        String wet = "{\"distortion\":{\"offset\":0.1,\"scale\":0}}";
        var continuity = new VocardFxContinuity();
        var first = new HotSwap(extension, transition(1_000, DRY, wet), new Signal(), continuity);
        constant(first.pipeline, RATE / 2);
        first.pipeline.close();

        var output = new Signal();
        var second = new HotSwap(extension, transition(1_000, wet, DRY), output, continuity);
        try {
            constant(second.pipeline, 20);
            closeTo(output.left[0], 0.1, 0.00005, "Previous track's mix leaked into a different pipeline");

            second.options.filterFactory.set(continuity.wrap(null));
            constant(second.pipeline, 20);
            closeTo(output.left[20], 0.4, 0.00005, "Disabling filters did not bypass the previous DSP");
            second.change(transition(1_000, DRY, wet));
            constant(second.pipeline, 20);
            closeTo(output.left[40], 0.4, 0.00005, "A new filter used history left behind after disable");
        } finally {
            second.pipeline.close();
        }

        for (int track = 0; track < 64; track++) {
            var restarted = new Signal();
            var player = new HotSwap(extension, transition(1_000, wet, DRY), restarted, continuity);
            try {
                constant(player.pipeline, 20);
                closeTo(restarted.left[0], 0.1, 0.00005, "Previous track's mix leaked across repeated restarts");
            } finally {
                player.pipeline.close();
            }
        }
    }

    private static final class HotSwap {
        final AudioFilterExtension extension;
        final AudioPlayerOptions options = new AudioPlayerOptions();
        final VocardFxContinuity continuity;
        final UserProvidedAudioFilters pipeline;

        HotSwap(AudioFilterExtension extension, JsonElement configuration, Signal output) {
            this(extension, configuration, output, new VocardFxContinuity());
        }

        HotSwap(AudioFilterExtension extension, JsonElement configuration, Signal output,
                VocardFxContinuity continuity) {
            this.extension = extension;
            this.continuity = continuity;
            change(configuration);
            var settings = new AudioConfiguration();
            settings.setFilterHotSwapEnabled(true);
            var format = StandardAudioDataFormats.DISCORD_OPUS;
            var context = new AudioProcessingContext(settings, null, options, format);
            pipeline = new UserProvidedAudioFilters(context, VectorSupport.makeUniversal(output, format.channelCount));
        }

        void change(JsonElement configuration) {
            options.filterFactory.set(continuity.wrap((track, format, sink) ->
                List.of(extension.build(configuration, format, sink))));
        }
    }

    private static void checkCrossfadeAndSeek(AudioFilterExtension extension) throws Exception {
        String quiet = "{\"distortion\":{\"offset\":0.2,\"scale\":0}}";
        Signal output = new Signal();
        FloatPcmAudioFilter filter = build(extension, transition(100, DRY, quiet), output);
        try {
            filter.seekPerformed(0, 0);
            constant(filter, 2_400);
            filter.seekPerformed(12_000, 12_000);
            constant(filter, 2_700);
            require(output.size == 5_100, "Fixed-size fade changed the sample count");
            closeTo(output.left[0], 0.4, 0.00001, "Initial seek canceled fade");
            closeTo(output.left[1_200], 0.36875, 0.0001, "Fade curve at 25%");
            closeTo(output.left[2_400], 0.30, 0.0001, "Seek restarted an in-progress fade");
            closeTo(output.left[4_800], 0.20, 0.00001, "Fade did not reach target");
            filter.seekPerformed(15_000, 15_000);
            constant(filter, 100);
            closeTo(output.left[5_100], 0.20, 0.00001, "Seek restarted a completed fade");
            require(output.seeks == 0, "Extension called seek on the outer Lavalink chain");
        } finally {
            filter.close();
        }
        require(output.closes == 0, "Extension closed the outer Lavalink chain");

        output = new Signal();
        filter = build(extension, transition(100, quiet, DRY), output);
        try {
            constant(filter, 6_000);
            closeTo(output.left[0], 0.2, 0.00001, "Exit did not begin at source");
            closeTo(output.left[2_400], 0.3, 0.0001, "Exit midpoint");
            closeTo(output.left[5_900], 0.4, 0.00001, "Exit did not restore dry audio");
        } finally {
            filter.close();
        }
    }

    private static void checkFixedEffectOrder(AudioFilterExtension extension) throws Exception {
        Signal expected = new Signal();
        FloatPcmAudioFilter[] nativeFilters = new FloatPcmAudioFilter[6];
        nativeFilters[0] = new KaraokePcmAudioFilter(expected, 2, RATE).setLevel(0.7f)
            .setMonoLevel(1).setFilterBand(220).setFilterWidth(100);
        nativeFilters[1] = new TremoloPcmAudioFilter(nativeFilters[0], 2, RATE).setFrequency(3.2f).setDepth(0.4f);
        nativeFilters[2] = new VibratoPcmAudioFilter(nativeFilters[1], 2, RATE).setFrequency(4.0f).setDepth(0.3f);
        nativeFilters[3] = new DistortionPcmAudioFilter(nativeFilters[2], 2).setScale(0.8f);
        nativeFilters[4] = new RotationPcmAudioFilter(nativeFilters[3], RATE).setRotationSpeed(0.4);
        nativeFilters[5] = new LowPassPcmAudioFilter(nativeFilters[4], 2).setSmoothing(10);
        Signal actual = new Signal();
        FloatPcmAudioFilter filter = build(extension, transition(100, DRY, """
            {"karaoke":{"level":0.7}, "tremolo":{"frequency":3.2,"depth":0.4},
             "vibrato":{"frequency":4,"depth":0.3}, "rotation":{"rotationHz":0.4},
             "distortion":{"scale":0.8}, "lowPass":{"smoothing":10}}
            """), actual);
        try {
            tone(nativeFilters[5], 0, 4_800);
            tone(nativeFilters[5], 4_800, 15_200);
            tone(filter, 0, 4_800);
            tone(filter, 4_800, 15_200);
            require(actual.size == expected.size, "Fixed effects lost samples");
            for (int i = 12_000; i < actual.size; i++) {
                closeTo(actual.left[i], expected.left[i], 0.0003, "Fixed effects diverged at frame " + i);
            }
        } finally {
            filter.close();
            for (var nativeFilter : nativeFilters) {
                nativeFilter.close();
            }
        }
    }

    private static void checkTimescale(AudioFilterExtension extension, String name, String from, String to,
                                       int startHz, int endHz, double targetTempo) throws Exception {
        Signal output = new Signal();
        var filter = build(extension, transition(1_200, from, to), output);
        try {
            filter.seekPerformed(0, 0);
            tone(filter, 0, RATE * 2);
            var first = frequency(output, 4_800, 9_600);
            var middle = frequency(output, 21_600, 33_600);
            closeTo(first, startHz, 33, name + " initial frequency");
            require(middle > Math.min(startHz, endHz) + 10 && middle < Math.max(startHz, endHz) - 10,
                name + " skipped intermediate pitches: " + middle);
            int before = output.size;
            tone(filter, RATE * 2, RATE);
            closeTo(output.size - before, RATE / targetTempo, RATE * 0.09, name + " target tempo");
            closeTo(frequency(output, output.size - 24_000, output.size - 4_800), endHz, 12,
                name + " target pitch");
            filter.seekPerformed(42_000, 42_000);
            before = output.size;
            tone(filter, 0, RATE);
            closeTo(frequency(output, before + 4_800, before + 19_200), endHz, 12, name + " pitch after seek");
            double rms = output.rms(before + 4_800, before + 19_200);
            require(rms > 0.16 && rms < 0.26, name + " changed overall loudness: " + rms);
        } finally {
            filter.close();
        }
    }

    private static void checkShortTrackFlush(AudioFilterExtension extension) throws Exception {
        Signal output = new Signal();
        var filter = build(extension, transition(1200, DRY, VAPORWAVE), output);
        try {
            tone(filter, 0, 1200);
            filter.flush();
            closeTo(output.size, 1200, 125, "Flush dropped the native timescale tail");
            require(output.flushes == 0, "Extension called flush on the outer Lavalink chain");
        } finally {
            filter.close();
        }
    }

    private static void checkIndependentTuning(AudioFilterExtension extension) throws Exception {
        var output = new Signal();
        var configuration = Json.Default.parseToJsonElement("""
            {"durationMs":2000,"speedDurationMs":0,"pitchDurationMs":2000,"tuning":true,
             "from":{},"to":{"timescale":{"speed":1.25,"pitch":1.5}}}
            """);
        var filter = build(extension, configuration, output);
        try {
            tone(filter, 0, RATE);
            closeTo(output.size, RATE / 1.25, RATE * 0.1, "Immediate tempo must apply before the pitch ramp ends");
            double midway = frequency(output, 24_000, 32_000);
            require(midway > 455 && midway < 588, "Pitch must ramp independently of tempo: " + midway);
            tone(filter, RATE, RATE * 3);
            closeTo(frequency(output, output.size - 24_000, output.size - 4_800), 660, 18,
                "Pitch ramp must reach its independent target");
        } finally {
            filter.close();
        }
    }

    private static void checkTuningRetarget(AudioFilterExtension extension) throws Exception {
        var output = new Signal();
        var test = new HotSwap(extension, Json.Default.parseToJsonElement("""
            {"durationMs":0,"speedDurationMs":500,"pitchDurationMs":1500,"tuning":true,
             "from":{},"to":{"timescale":{"speed":1.25,"pitch":1.5}}}
            """), output);
        try {
            tone(test.pipeline, 0, RATE);
            double midway = frequency(output, 24_000, 31_000);
            require(midway > 485 && midway < 600, "Pitch completed with the shorter tempo ramp: " + midway);
            test.change(Json.Default.parseToJsonElement("""
                {"durationMs":0,"speedDurationMs":250,"pitchDurationMs":0,"tuning":true,
                 "from":{"timescale":{"speed":1.25,"pitch":1.5}},"to":{"timescale":{"pitch":1.5}}}
                """));
            tone(test.pipeline, RATE, RATE / 2);
            double stillRamping = frequency(output, 41_000, 49_000);
            require(stillRamping > 550 && stillRamping < 645, "Retargeting tempo jumped to the target pitch: " + stillRamping);
            int before = output.size;
            tone(test.pipeline, RATE * 3 / 2, RATE * 2);
            closeTo(output.size - before, RATE * 2, RATE * 0.1, "Tempo did not return to 1x");
            closeTo(frequency(output, output.size - 24_000, output.size - 4_800), 660, 18,
                "Pitch changed while tempo returned to 1x");
            test.change(Json.Default.parseToJsonElement("""
                {"durationMs":0,"speedDurationMs":0,"pitchDurationMs":0,"tuning":true,
                 "from":{"timescale":{"pitch":1.5}},"to":{}}
                """));
            before = output.size;
            tone(test.pipeline, RATE * 7 / 2, RATE);
            closeTo(frequency(output, before + 4_800, before + 24_000), 440, 12,
                "Zero-duration pitch reset left an audible ramp");
        } finally {
            test.pipeline.close();
        }
    }



    private static void checkLinkedRateContinuity(AudioFilterExtension extension) throws Exception {
        var signal = new Signal();
        var first = (VocardFxFilter) build(extension, transition(500, DRY, VAPORWAVE), signal);
        var second = (VocardFxFilter) build(extension, transition(500, VAPORWAVE, DRY), signal);
        try {
            first.continueAfter(null);
            tone(first, 0, RATE);
            second.continueAfter(first);
            first.flush();
            first.close();
            tone(second, RATE, RATE);
            second.flush();
            closeTo(frequency(signal, 32_000, 44_000), 352, 4, "Linked pitch");
            closeTo(frequency(signal, signal.size - 18_000, signal.size - 300), 440, 4, "Restored pitch");
            // Maximum step of a 440 Hz, 0.3 amplitude sine is 0.0173 at 48 kHz.
            for (int i = 20; i < signal.size - 20; i++) {
                require(Math.abs(signal.left[i] - signal.left[i - 1]) < 0.019,
                    "Phase jump during a Vaporwave ramp at sample " + i);
            }
        } finally {
            first.close();
            second.close();
        }
    }

    private static void checkInterruptedFlush(AudioFilterExtension extension, String target, int samples) throws Exception {
        var format = StandardAudioDataFormats.DISCORD_OPUS;
        var buffer = new AllocatingAudioFrameBuffer(0, format, null);
        var originalFrame = new ImmutableAudioFrame(0, format.silenceBytes(), 100, format);
        var tailFrame = new ImmutableAudioFrame(20, format.silenceBytes(), 100, format);
        buffer.consume(originalFrame);
        var output = new Signal() {
            @Override
            public void process(float[][] input, int offset, int length) throws InterruptedException {
                super.process(input, offset, length);
                Thread.currentThread().interrupt();
                buffer.consume(tailFrame);
            }
        };
        var filter = build(extension, transition(1_200, DRY, target), output);
        try {
            tone(filter, 0, samples);
            require(output.size == 0, "Test must reach the full buffer during flush");
            filter.flush();
            require(Thread.currentThread().isInterrupted(), "Flush lost the audio thread's interrupt");
            require(output.calls == 1, "Flush attempted another write after being interrupted");
            require(buffer.provide() == originalFrame && buffer.provide() == null,
                "The canceled flush inserted a stale tail into the buffer");
        } finally {
            Thread.interrupted();
            filter.close();
        }
    }

    private static void checkSlowTransitionDuration(AudioFilterExtension extension) throws Exception {
        String slow = "{\"timescale\":{\"speed\":0.5}}";
        String slowAndSilent = """
            {"timescale":{"speed":0.5},"distortion":{"offset":0,"scale":0}}
            """;
        Signal output = new Signal();
        var filter = build(extension, transition(1_000, slow, slowAndSilent), output);
        try {
            tone(filter, 0, RATE);
            double centerRms = output.rms(22_800, 25_200);
            require(centerRms > 0.075 && centerRms < 0.145,
                "Half-speed fade midpoint is not at 0.5s of output: " + centerRms);
            require(output.rms(54_000, 61_200) < 0.005, "Half-speed fade lasted beyond 1s of output");
        } finally {
            filter.close();
        }

        output = new Signal();
        filter = build(extension, transition(1_000, slow, """
            {"timescale":{"speed":0.7,"pitch":1.3}}
            """), output);
        try {
            tone(filter, 0, RATE * 2);
            closeTo(frequency(output, 53_000, 60_000), 572, 14,
                "Half-speed pitch ramp did not finish in 1s of output");
        } finally {
            filter.close();
        }
    }

    private static JsonElement transition(int durationMs, String from, String to) {
        return Json.Default.parseToJsonElement("""
            {"durationMs":%d,"from":%s,"to":%s}
            """.formatted(durationMs, from, to));
    }

    private static FloatPcmAudioFilter build(AudioFilterExtension extension, JsonElement config, Signal output) {
        require(extension.isEnabled(config), "Valid transition not enabled: " + config);
        var filter = extension.build(config, StandardAudioDataFormats.DISCORD_OPUS, output);
        require(filter != null, "Valid transition was not built");
        return filter;
    }

    private static void constant(FloatPcmAudioFilter filter, int frames) throws Exception {
        float[][] pcm = new float[2][frames + 7];
        java.util.Arrays.fill(pcm[0], 7, pcm[0].length, 0.4f);
        java.util.Arrays.fill(pcm[1], 7, pcm[1].length, 0.2f);
        filter.process(pcm, 7, frames);
    }

    private static void tone(FloatPcmAudioFilter filter, int start, int count) throws Exception {
        final int blockSize = 789;
        float[][] pcm = new float[2][blockSize + 7];
        for (int frame = start; frame < start + count; frame += blockSize) {
            int block = Math.min(blockSize, start + count - frame);
            for (int i = 0; i < block; i++) {
                double position = 2 * Math.PI * (frame + i) / RATE;
                pcm[0][i + 7] = (float) (0.3 * Math.sin(TONE * position));
                pcm[1][i + 7] = (float) (0.2 * Math.sin(550 * position));
            }
            filter.process(pcm, 7, block);
        }
    }

    private static double frequency(Signal output, int start, int stop) {
        require(output.size >= stop, "Too few PCM frames to measure the pitch");
        int crossings = 0;
        for (int frame = start + 1; frame < stop; frame++) {
            if (output.left[frame - 1] < 0 && output.left[frame] >= 0) {
                crossings++;
            }
        }
        return (double) crossings * RATE / (stop - start);
    }

    private static void closeTo(double actual, double expected, double tolerance, String message) {
        require(Math.abs(actual - expected) <= tolerance, message + " (" + actual + " vs " + expected + ")");
    }

    private static void require(boolean condition, String message) {
        if (!condition) {
            throw new AssertionError(message);
        }
    }

    private static class Signal implements FloatPcmAudioFilter {
        final float[] left = new float[RATE * 6];
        int size;
        int calls;
        int seeks;
        int flushes;
        int closes;

        @Override
        public void process(float[][] input, int offset, int length) throws InterruptedException {
            calls++;
            require(size + length <= left.length, "Unexpected PCM length");
            for (int i = offset; i < offset + length; i++) {
                require(Float.isFinite(input[0][i]) && Float.isFinite(input[1][i]), "Non-finite PCM");
                left[size++] = input[0][i];
            }
        }

        double rms(int start, int stop) {
            double energy = 0;
            for (int i = start; i < stop; i++) {
                energy += left[i] * left[i];
            }
            return Math.sqrt(energy / (stop - start));
        }

        @Override
        public void seekPerformed(long requested, long provided) {
            seeks++;
        }

        @Override
        public void flush() {
            flushes++;
        }

        @Override
        public void close() {
            closes++;
        }
    }
}
