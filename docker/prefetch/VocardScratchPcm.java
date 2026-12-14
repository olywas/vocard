package vocard.prefetch;

import com.sedmelluq.discord.lavaplayer.format.StandardAudioDataFormats;
import com.sedmelluq.discord.lavaplayer.natives.opus.OpusDecoder;
import com.sedmelluq.discord.lavaplayer.natives.opus.OpusEncoder;
import java.nio.ByteBuffer;
import java.nio.ByteOrder;
import java.nio.ShortBuffer;

/** Decodes chronological Opus once, then plays its stereo samples at a signed rate. Worker-thread only. */
final class VocardScratchPcm implements AutoCloseable {
    private static final int RATE = StandardAudioDataFormats.DISCORD_OPUS.sampleRate;
    private static final int CHANNELS = StandardAudioDataFormats.DISCORD_OPUS.channelCount;
    private static final int FRAME = StandardAudioDataFormats.DISCORD_OPUS.chunkSampleCount;
    private static final int INTERLEAVED_FRAME = FRAME * CHANNELS;
    private static final int HISTORY = VocardScratch.HISTORY_FRAMES * FRAME;
    private static final int FADE_SAMPLES = 4 * FRAME;
    private static final int SPEED_RAMP = RATE / 150;
    private static final int CODEC_SWITCH_GAP = RATE / 200;
    private static final int CODEC_SWITCH_FADE = RATE / 100;

    private final ByteBuffer packet = ByteBuffer.allocateDirect(VocardScratch.MAX_PACKET_BYTES);
    private final ShortBuffer samples = ByteBuffer.allocateDirect(INTERLEAVED_FRAME * Short.BYTES)
        .order(ByteOrder.nativeOrder()).asShortBuffer();
    private final short[] history = new short[HISTORY * CHANNELS];
    private final OpusDecoder decoder;
    private final OpusEncoder encoder;
    private long firstSequence;
    private long newest;
    private double position = Double.NaN;
    private double speed = 1;
    private double level = 1;
    private int mix;
    private boolean started;

    VocardScratchPcm() {
        decoder = new OpusDecoder(RATE, CHANNELS);
        try {
            encoder = new OpusEncoder(RATE, CHANNELS, 5);
        } catch (RuntimeException | LinkageError unavailable) {
            decoder.close();
            throw unavailable;
        }
    }

    void decode(long sequence, byte[] input, int offset, int length) {
        packet.clear();
        packet.put(input, offset, length).flip();
        if (decoder.decode(packet, samples) != FRAME) {
            throw new IllegalArgumentException("Expected a 20 ms Discord Opus packet");
        }
        samples.get(history, index(sequence * FRAME), INTERLEAVED_FRAME);
        if (newest == 0 || sequence != newest + 1) {
            firstSequence = sequence;
        }
        newest = sequence;
    }

    byte[] render(double rate, boolean release) {
        if (release && (!started || mix == 0)) {
            return null;
        }
        long start = Math.max(firstSequence, newest - VocardScratch.HISTORY_FRAMES + 1) * FRAME;
        long dry = newest * FRAME;
        long end = dry + FRAME - 1;
        boolean beginning = !started;
        if (beginning) {
            // Advance the new encoder through the source just before its first transmitted packet.
            for (long leadIn = Math.max(start, dry - 2L * FRAME); leadIn <= dry; leadIn += FRAME) {
                samples.clear();
                samples.put(history, index(leadIn), INTERLEAVED_FRAME).flip();
                encoder.encode(samples, FRAME, packet);
            }
            position = Math.max(start, dry - 8L * FRAME);
            started = true;
        }

        samples.clear();
        for (int i = 0; i < FRAME; i++) {
            speed += ((release ? 1 : rate) - speed) / SPEED_RAMP;
            position = Math.max(start, Math.min(end, position));
            long floor = (long) position;
            double fraction = position - floor;
            int previous = index(floor);
            int following = index(Math.min(end, floor + 1));
            int dryIndex = index(dry + i);
            mix = release ? Math.max(0, mix - 1) : Math.min(FADE_SAMPLES, mix + 2);
            double motion = Math.min(1, Math.abs(speed) * 10);
            if (speed < 0) {
                motion *= Math.min(1, (position - start) / SPEED_RAMP);
            }
            level += (motion - level) / (release ? FRAME : SPEED_RAMP);
            double blend = (double) mix / FADE_SAMPLES;
            double outgoing = blend * blend * (3 - 2 * blend);
            // After switching encoders, let the receiver's overlap settle before adding scratch audio.
            double entry = beginning ? Math.max(0, Math.min(1, (i - CODEC_SWITCH_GAP) / (double) CODEC_SWITCH_FADE)) : 1;
            for (int channel = 0; channel < CHANNELS; channel++) {
                double wet = history[previous + channel] * (1 - fraction) + history[following + channel] * fraction;
                double mixed = wet * level * outgoing + history[dryIndex + channel] * (1 - outgoing);
                samples.put((short) Math.round(mixed * entry));
            }
            // Spread the available media across this packet as the playhead catches the live edge.
            double step = speed > 0 ? Math.min(speed, (end - position) / (FRAME - i)) : speed;
            position += step;
        }
        samples.flip();
        int length = encoder.encode(samples, FRAME, packet);
        byte[] output = new byte[length];
        packet.get(output);
        return output;
    }

    private static int index(long sample) {
        return (int) (sample % HISTORY) * CHANNELS;
    }

    @Override
    public void close() {
        try {
            encoder.close();
        } finally {
            decoder.close();
        }
    }
}
