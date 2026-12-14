package vocard.prefetch;

import com.sedmelluq.discord.lavaplayer.track.playback.MutableAudioFrame;
import java.util.Arrays;

import static com.sedmelluq.discord.lavaplayer.format.StandardAudioDataFormats.DISCORD_OPUS;

/** A bounded history of untouched packets, accessed under the player lock. */
final class VocardCrossfadeLeadIn {
    private static final int CAPACITY = 8;
    private static final int MAX_CATCH_UP = 2;

    private final byte[][] packets = new byte[CAPACITY][VocardScratch.MAX_PACKET_BYTES];
    private final int[] lengths = new int[CAPACITY];
    private long position;
    private long sequence;
    private long generation;
    private int size;

    void record(MutableAudioFrame frame, long before) {
        int length = frame.getDataLength();
        if (!DISCORD_OPUS.equals(frame.getFormat()) || length <= 0 || length > VocardScratch.MAX_PACKET_BYTES ||
            frame.getVolume() == 0) {
            reset();
            return;
        }
        if (position != before || frame.getTimecode() < before || frame.getTimecode() - before > 120) {
            reset();
        }
        int slot = slot(sequence++);
        lengths[slot] = length;
        frame.getData(packets[slot], 0);
        position = frame.getTimecode();
        size = Math.min(CAPACITY, size + 1);
    }

    Snapshot snapshot() {
        byte[][] data = new byte[size][];
        for (int i = 0; i < size; i++) {
            int slot = slot(sequence - size + i);
            data[i] = Arrays.copyOf(packets[slot], lengths[slot]);
        }
        return new Snapshot(generation, sequence, data);
    }

    boolean catchUp(Snapshot started, VocardCrossfadePcm output) {
        if (started.generation != generation || sequence - started.sequence > MAX_CATCH_UP) {
            return false;
        }
        for (long i = started.sequence; i < sequence; i++) {
            int slot = slot(i);
            output.warm(packets[slot], lengths[slot]);
        }
        return true;
    }

    void reset() {
        if (size != 0) {
            generation++;
            size = 0;
        }
    }

    private static int slot(long sequence) {
        return (int) (sequence % CAPACITY);
    }

    record Snapshot(long generation, long sequence, byte[][] packets) {
        void replay(VocardCrossfadePcm output) {
            for (byte[] packet : packets) {
                output.warm(packet, packet.length);
            }
        }
    }
}
