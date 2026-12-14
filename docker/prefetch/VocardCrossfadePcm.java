package vocard.prefetch;

import com.sedmelluq.discord.lavaplayer.natives.opus.OpusDecoder;
import com.sedmelluq.discord.lavaplayer.natives.opus.OpusEncoder;
import com.sedmelluq.discord.lavaplayer.track.playback.MutableAudioFrame;
import java.nio.ByteBuffer;
import java.nio.ByteOrder;
import java.nio.ShortBuffer;

import static com.sedmelluq.discord.lavaplayer.format.StandardAudioDataFormats.DISCORD_OPUS;

/** Stereo Opus codec state owned by the player's audio output. */
final class VocardCrossfadePcm implements AutoCloseable {
    static final int FRAME_MS = 20;
    private static final int RATE = DISCORD_OPUS.sampleRate;
    private static final int CHANNELS = DISCORD_OPUS.channelCount;
    private static final int SAMPLES = DISCORD_OPUS.chunkSampleCount;
    private static final int RESTORE_SAMPLES = 3 * SAMPLES;
    private static final int PACKET_BYTES = VocardScratch.MAX_PACKET_BYTES;
    private static final double PEAK_KNEE = 0.86 * Short.MAX_VALUE;
    private static final double PEAK_HEADROOM = 0.10 * Short.MAX_VALUE;

    private final ByteBuffer packet = ByteBuffer.allocateDirect(PACKET_BYTES);
    private final byte[] bytes = new byte[PACKET_BYTES];
    private final ShortBuffer mixed = samples();
    private final ShortBuffer first = samples();
    private final ShortBuffer second = samples();
    private final OpusEncoder encoder;
    private OpusDecoder active;
    private OpusDecoder incoming;
    private int restorePosition = RESTORE_SAMPLES;
    private double restoreGain;
    private boolean outgoingAvailable;
    private boolean incomingAvailable;

    VocardCrossfadePcm() {
        active = new OpusDecoder(RATE, CHANNELS);
        try {
            encoder = new OpusEncoder(RATE, CHANNELS, 5);
        } catch (RuntimeException | LinkageError unavailable) {
            active.close();
            throw unavailable;
        }
    }

    void start() {
        incoming = new OpusDecoder(RATE, CHANNELS);
        restorePosition = RESTORE_SAMPLES;
        outgoingAvailable = true;
        incomingAvailable = true;
    }

    void warm(byte[] data, int length) {
        decode(active, data, length, first);
        encoder.encode(first, SAMPLES, packet);
    }

    void mix(MutableAudioFrame target, MutableAudioFrame outgoing, MutableAudioFrame next,
             int elapsedMs, int durationMs) {
        if (outgoing != null) {
            decode(active, outgoing, first);
        }
        if (next != null) {
            decode(incoming, next, second);
        }
        mixed.clear();
        boolean overlap = outgoing != null && next != null;
        boolean recoverOutgoing = outgoing != null && !outgoingAvailable;
        boolean recoverIncoming = next != null && !incomingAvailable;
        for (int i = 0; i < SAMPLES; i++) {
            double elapsed = next == null ? elapsedMs : elapsedMs + i / (RATE / 1000.0);
            double angle = fadeAngle(elapsed, durationMs);
            double recovery = (i + 1) / (double) SAMPLES;
            double outGain = Math.cos(angle) * (recoverOutgoing ? recovery : 1);
            double inGain = Math.sin(angle) * (recoverIncoming ? recovery : 1);
            int sample = i * CHANNELS;
            double left = (outgoing == null ? 0 : first.get(sample) * outGain)
                + (next == null ? 0 : second.get(sample) * inGain);
            double right = (outgoing == null ? 0 : first.get(sample + 1) * outGain)
                + (next == null ? 0 : second.get(sample + 1) * inGain);
            double gain = overlap ? softKneeGain(Math.max(Math.abs(left), Math.abs(right))) : 1;
            mixed.put((short) Math.round(left * gain)).put((short) Math.round(right * gain));
        }
        outgoingAvailable = outgoing != null;
        incomingAvailable = next != null;
        mixed.flip();
        encode(target, outgoing == null ? next : outgoing, mixed);
    }

    void continueIncoming(MutableAudioFrame target, MutableAudioFrame outgoing, MutableAudioFrame next) {
        if (outgoing != null) {
            decode(active, outgoing, first);
        }
        decode(incoming, next, second);
        if (!incomingAvailable) {
            for (int i = 0; i < SAMPLES; i++) {
                double gain = (i + 1) / (double) SAMPLES;
                scaleSample(second, i, gain);
            }
        }
        incomingAvailable = true;
        encode(target, outgoing == null ? next : outgoing, second);
    }

    void continueActive(MutableAudioFrame frame) {
        decode(active, frame, first);
        if (restorePosition < RESTORE_SAMPLES) {
            for (int i = 0; i < SAMPLES; i++) {
                double gain = restoreGain + (1 - restoreGain) * ++restorePosition / RESTORE_SAMPLES;
                scaleSample(first, i, gain);
            }
        }
        encode(frame, frame, first);
    }

    void restoreActive(int elapsedMs, int durationMs) {
        restoreGain = Math.cos(fadeAngle(elapsedMs, durationMs));
        restorePosition = 0;
    }

    void markMissing() {
        outgoingAvailable = false;
        incomingAvailable = false;
    }

    void markIncomingMissing() {
        incomingAvailable = false;
    }

    private static double softKneeGain(double peak) {
        if (peak <= PEAK_KNEE) {
            return 1;
        }
        // The curve starts at unity slope and stays below 96% full scale before Opus.
        // Apply the same instantaneous gain to both channels to keep their balance.
        double excess = peak - PEAK_KNEE;
        double limited = PEAK_KNEE + PEAK_HEADROOM * excess / (PEAK_HEADROOM + excess);
        return limited / peak;
    }

    private static void scaleSample(ShortBuffer pcm, int index, double gain) {
        for (int channel = 0; channel < CHANNELS; channel++) {
            int sample = index * CHANNELS + channel;
            pcm.put(sample, (short) Math.round(pcm.get(sample) * gain));
        }
    }

    private static double fadeAngle(double elapsedMs, int durationMs) {
        return Math.min(1, elapsedMs / durationMs) * Math.PI / 2;
    }

    void adopt() {
        OpusDecoder retired = active;
        active = incoming;
        incoming = null;
        retired.close();
    }

    void discardIncoming() {
        if (incoming != null) {
            OpusDecoder retired = incoming;
            incoming = null;
            retired.close();
        }
    }

    private void decode(OpusDecoder decoder, MutableAudioFrame frame, ShortBuffer destination) {
        int length = frame.getDataLength();
        if (!DISCORD_OPUS.equals(frame.getFormat()) || length <= 0 || length > PACKET_BYTES) {
            throw new IllegalArgumentException("Expected Discord Opus");
        }
        frame.getData(bytes, 0);
        decode(decoder, bytes, length, destination);
    }

    private void decode(OpusDecoder decoder, byte[] input, int length, ShortBuffer destination) {
        packet.clear();
        packet.put(input, 0, length).flip();
        if (decoder.decode(packet, destination) != SAMPLES) {
            throw new IllegalArgumentException("Expected a 20 ms Discord Opus packet");
        }
    }

    private void encode(MutableAudioFrame target, MutableAudioFrame clock, ShortBuffer pcm) {
        int length = encoder.encode(pcm, SAMPLES, packet);
        packet.get(bytes, 0, length);
        target.store(bytes, 0, length);
        target.setFormat(DISCORD_OPUS);
        target.setTerminator(false);
        target.setVolume(clock.getVolume());
        target.setTimecode(clock.getTimecode());
    }

    private static ShortBuffer samples() {
        return ByteBuffer.allocateDirect(SAMPLES * CHANNELS * Short.BYTES).order(ByteOrder.nativeOrder()).asShortBuffer();
    }

    @Override
    public void close() {
        try {
            discardIncoming();
        } finally {
            try {
                active.close();
            } finally {
                encoder.close();
            }
        }
    }
}
