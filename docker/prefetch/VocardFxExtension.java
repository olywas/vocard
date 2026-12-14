package vocard.prefetch;

import com.github.natanbc.lavadsp.distortion.DistortionPcmAudioFilter;
import com.github.natanbc.lavadsp.karaoke.KaraokePcmAudioFilter;
import com.github.natanbc.lavadsp.lowpass.LowPassPcmAudioFilter;
import com.github.natanbc.lavadsp.rotation.RotationPcmAudioFilter;
import com.github.natanbc.lavadsp.timescale.TimescalePcmAudioFilter;
import com.github.natanbc.lavadsp.tremolo.TremoloPcmAudioFilter;
import com.github.natanbc.lavadsp.vibrato.VibratoPcmAudioFilter;
import com.sedmelluq.discord.lavaplayer.filter.FloatPcmAudioFilter;
import com.sedmelluq.discord.lavaplayer.format.AudioDataFormat;
import dev.arbjerg.lavalink.api.AudioFilterExtension;
import java.io.IOException;
import java.util.ArrayList;
import java.util.List;
import java.util.Properties;
import java.util.UUID;
import kotlinx.serialization.json.JsonArray;
import kotlinx.serialization.json.JsonElement;
import kotlinx.serialization.json.JsonObject;
import kotlinx.serialization.json.JsonPrimitive;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.stereotype.Component;

import static kotlinx.serialization.json.JsonElementKt.getDoubleOrNull;
import static kotlinx.serialization.json.JsonElementKt.getIntOrNull;
import static kotlinx.serialization.json.JsonElementKt.getBooleanOrNull;

@Component
public final class VocardFxExtension implements AudioFilterExtension {
    private static final Logger LOG = LoggerFactory.getLogger(VocardFxExtension.class);
    private static final int MAX_DURATION_MS = 5_000;
    static final int MAX_SOURCE_BRANCHES = 16;
    static final String VERSION = version();

    @Override
    public String getName() {
        return "vocardFx";
    }

    @Override
    public boolean isEnabled(JsonElement config) {
        try {
            return Transition.parse(config).enabled();
        } catch (IllegalArgumentException invalid) {
            LOG.warn("DJ_FX_CONFIG_INVALID id={} version={} component=vocardFx stage=validate field={}",
                UUID.randomUUID(), VERSION, invalid.getMessage());
            return false;
        }
    }

    @Override
    public FloatPcmAudioFilter build(JsonElement config, AudioDataFormat format, FloatPcmAudioFilter downstream) {
        Transition transition;
        try {
            transition = Transition.parse(config);
        } catch (IllegalArgumentException invalid) {
            return null;
        }
        if (!transition.enabled()) {
            return null;
        }
        return new VocardFxFilter(transition.from.timescale(), transition.fromMix, transition.to,
            frames(transition.durationMs, format), frames(transition.speedDurationMs, format),
            frames(transition.pitchDurationMs, format), frames(transition.rateDurationMs, format),
            transition.tuning, format, downstream);
    }

    private static int frames(int ms, AudioDataFormat format) {
        return ms * format.sampleRate / 1_000;
    }

    private static String version() {
        var properties = new Properties();
        try (var metadata = VocardFxExtension.class.getResourceAsStream("/lavalink-plugins/vocard-prefetch.properties")) {
            if (metadata != null) {
                properties.load(metadata);
            }
        } catch (IOException ignored) {
            // Diagnostics remain available if the build metadata cannot be read.
        }
        return properties.getProperty("version", "dev");
    }

    private record Transition(int durationMs, int speedDurationMs, int pitchDurationMs, int rateDurationMs,
                              boolean tuning, Effects from, Effects to, List<WeightedEffects> fromMix) {
        static Transition parse(JsonElement config) {
            if (!(config instanceof JsonObject payload)) {
                throw new IllegalArgumentException("vocardFx");
            }
            boolean tuning = payload.get("tuning") instanceof JsonPrimitive primitive && !primitive.isString()
                && Boolean.TRUE.equals(getBooleanOrNull(primitive));
            int duration = duration(payload, "durationMs", -1, tuning ? 0 : 1);
            Effects from = Effects.parse(payload.get("from"), "from");
            Effects to = Effects.parse(payload.get("to"), "to");
            JsonElement mix = payload.get("fromMix");
            return new Transition(duration, duration(payload, "speedDurationMs", duration, 0),
                duration(payload, "pitchDurationMs", duration, 0), duration(payload, "rateDurationMs", duration, 0),
                tuning, from, to, mix == null ? List.of(new WeightedEffects(1, from.fixed)) : WeightedEffects.parse(mix));
        }

        boolean enabled() {
            return tuning || !from.timescale.equals(Timescale.IDENTITY) || to.enabled()
                || fromMix.stream().anyMatch(branch -> !branch.fixed.isEmpty());
        }

        private static int duration(JsonObject payload, String key, int fallback, int minimum) {
            JsonElement value = payload.get(key);
            Integer duration = value == null ? Integer.valueOf(fallback) : value instanceof JsonPrimitive primitive && !primitive.isString()
                ? getIntOrNull(primitive) : null;
            if (duration == null || duration < minimum || duration > MAX_DURATION_MS) {
                throw new IllegalArgumentException(key);
            }
            return duration;
        }
    }

    record WeightedEffects(double weight, List<FixedEffect> fixed) {
        static List<WeightedEffects> parse(JsonElement value) {
            if (!(value instanceof JsonArray branches) || branches.isEmpty() || branches.size() > MAX_SOURCE_BRANCHES) {
                throw new IllegalArgumentException("fromMix");
            }
            var mix = new ArrayList<WeightedEffects>(branches.size());
            double totalWeight = 0;
            for (JsonElement element : branches) {
                if (!(element instanceof JsonObject branch)) {
                    throw new IllegalArgumentException("fromMix");
                }
                double weight = setting(branch, "weight", 0, Double.MIN_VALUE, 1);
                Effects effects = Effects.parse(branch.get("effects"), "fromMix.effects");
                if (weight == 0 || !effects.timescale.equals(Timescale.IDENTITY)) {
                    throw new IllegalArgumentException("fromMix");
                }
                mix.add(new WeightedEffects(weight, effects.fixed));
                totalWeight += weight;
            }
            if (Math.abs(totalWeight - 1) > 1e-6) {
                throw new IllegalArgumentException("fromMix.weight");
            }
            return List.copyOf(mix);
        }
    }

    record Effects(Timescale timescale, List<FixedEffect> fixed) {
        static Effects parse(JsonElement element, String endpoint) {
            if (!(element instanceof JsonObject object)) {
                throw new IllegalArgumentException(endpoint);
            }
            var timescale = Timescale.IDENTITY;
            var fixed = new ArrayList<FixedEffect>();
            // Build from downstream to upstream, as Lavalink's FilterChain does.
            for (Kind kind : Kind.values()) {
                JsonElement config = object.get(kind.key);
                if (config == null) {
                    continue;
                }
                if (!(config instanceof JsonObject fields)) {
                    throw new IllegalArgumentException(kind.key);
                }
                if (kind == Kind.TIMESCALE) {
                    timescale = new Timescale(
                        setting(fields, "speed", 1, 0.05, 5),
                        setting(fields, "pitch", 1, 0.05, 5),
                        setting(fields, "rate", 1, 0.05, 5));
                } else {
                    FixedEffect effect = FixedEffect.parse(kind, fields);
                    if (effect.enabled()) {
                        fixed.add(effect);
                    }
                }
            }
            return new Effects(timescale, List.copyOf(fixed));
        }

        boolean enabled() {
            return !timescale.equals(Timescale.IDENTITY) || !fixed.isEmpty();
        }
    }

    enum Kind {
        KARAOKE("karaoke"),
        TIMESCALE("timescale"),
        TREMOLO("tremolo"),
        VIBRATO("vibrato"),
        DISTORTION("distortion"),
        ROTATION("rotation"),
        LOW_PASS("lowPass");

        final String key;

        Kind(String key) {
            this.key = key;
        }
    }

    record Timescale(double speed, double pitch, double rate) {
        static final Timescale IDENTITY = new Timescale(1, 1, 1);
    }

    record FixedEffect(Kind kind, List<Float> values) {
        static FixedEffect parse(Kind kind, JsonObject fields) {
            return new FixedEffect(kind, switch (kind) {
                case KARAOKE -> List.of(
                    setting(fields, "level", 1),
                    setting(fields, "monoLevel", 1),
                    setting(fields, "filterBand", 220),
                    setting(fields, "filterWidth", 100));
                case TREMOLO, VIBRATO -> List.of(
                    (float) setting(fields, "frequency", 2, Float.MIN_NORMAL, kind == Kind.VIBRATO ? 14 : Float.MAX_VALUE),
                    (float) setting(fields, "depth", 0.5, 0, 1));
                case DISTORTION -> List.of(
                    setting(fields, "sinOffset", 0),
                    setting(fields, "sinScale", 1),
                    setting(fields, "cosOffset", 0),
                    setting(fields, "cosScale", 1),
                    setting(fields, "tanOffset", 0),
                    setting(fields, "tanScale", 1),
                    setting(fields, "offset", 0),
                    setting(fields, "scale", 1));
                case ROTATION -> List.of(setting(fields, "rotationHz", 0));
                case LOW_PASS -> List.of(setting(fields, "smoothing", 20));
                case TIMESCALE -> throw new IllegalArgumentException(kind.key);
            });
        }

        boolean enabled() {
            return switch (kind) {
                case KARAOKE -> true;
                case TREMOLO, VIBRATO -> values.get(1) != 0;
                case DISTORTION -> !values.equals(List.of(0f, 1f, 0f, 1f, 0f, 1f, 0f, 1f));
                case ROTATION -> values.get(0) != 0;
                case LOW_PASS -> values.get(0) > 1;
                case TIMESCALE -> throw new IllegalArgumentException(kind.key);
            };
        }

        FloatPcmAudioFilter build(AudioDataFormat format, FloatPcmAudioFilter downstream) {
            return switch (kind) {
                case KARAOKE -> new KaraokePcmAudioFilter(downstream, format.channelCount, format.sampleRate)
                    .setLevel(values.get(0))
                    .setMonoLevel(values.get(1))
                    .setFilterBand(values.get(2))
                    .setFilterWidth(values.get(3));
                case TREMOLO -> new TremoloPcmAudioFilter(downstream, format.channelCount, format.sampleRate)
                    .setFrequency(values.get(0)).setDepth(values.get(1));
                case VIBRATO -> new VibratoPcmAudioFilter(downstream, format.channelCount, format.sampleRate)
                    .setFrequency(values.get(0)).setDepth(values.get(1));
                case DISTORTION -> new DistortionPcmAudioFilter(downstream, format.channelCount)
                    .setSinOffset(values.get(0)).setSinScale(values.get(1))
                    .setCosOffset(values.get(2)).setCosScale(values.get(3))
                    .setTanOffset(values.get(4)).setTanScale(values.get(5))
                    .setOffset(values.get(6)).setScale(values.get(7));
                case ROTATION -> new RotationPcmAudioFilter(downstream, format.sampleRate)
                    .setRotationSpeed(values.get(0));
                case LOW_PASS -> new LowPassPcmAudioFilter(downstream, format.channelCount)
                    .setSmoothing(values.get(0));
                case TIMESCALE -> throw new IllegalArgumentException(kind.key);
            };
        }
    }

    private static float setting(JsonObject fields, String key, float defaultValue) {
        return (float) setting(fields, key, defaultValue, -Float.MAX_VALUE, Float.MAX_VALUE);
    }

    private static double setting(JsonObject fields, String key, double defaultValue, double min, double max) {
        JsonElement element = fields.get(key);
        if (element == null) {
            return defaultValue;
        }
        Double value = element instanceof JsonPrimitive primitive && !primitive.isString()
            ? getDoubleOrNull(primitive) : null;
        if (value == null || !Double.isFinite(value) || value < min || value > max) {
            throw new IllegalArgumentException(key);
        }
        return value == 0 ? 0 : value;
    }
}
