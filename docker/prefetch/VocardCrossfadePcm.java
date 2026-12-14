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
    private static final int PACKET_BYTES = VocardScratch.MAX_PACKET_BYTES;

    private final ByteBuffer packet = ByteBuffer.allocateDirect(PACKET_BYTES);
    private final byte[] bytes = new byte[PACKET_BYTES];
    private final ShortBuffer mixed = samples();
    private final ShortBuffer first = samples();
    private final ShortBuffer second = samples();
    private final OpusEncoder encoder;
    private OpusDecoder active;
    private OpusDecoder incoming;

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
        decode(incoming, next, second);
        mixed.clear();
        double start = elapsedMs * (RATE / 1000);
        double fadeSamples = durationMs * (RATE / 1000);
        for (int i = 0; i < SAMPLES; i++) {
            double progress = Math.min(1, (start + i) / fadeSamples);
            double angle = progress * Math.PI / 2;
            double outGain = Math.cos(angle);
            double inGain = Math.sin(angle);
            for (int channel = 0; channel < CHANNELS; channel++) {
                int sample = i * CHANNELS + channel;
                double out = outgoing == null ? 0 : first.get(sample) * outGain;
                double value = out + second.get(sample) * inGain;
                mixed.put((short) Math.round(Math.max(Short.MIN_VALUE, Math.min(Short.MAX_VALUE, value))));
            }
        }
        mixed.flip();
        encode(target, outgoing == null ? next : outgoing, mixed);
    }

    void continueIncoming(MutableAudioFrame target, MutableAudioFrame outgoing, MutableAudioFrame next) {
        if (outgoing != null) {
            decode(active, outgoing, first);
        }
        decode(incoming, next, second);
        encode(target, outgoing == null ? next : outgoing, second);
    }

    void continueActive(MutableAudioFrame frame) {
        decode(active, frame, first);
        encode(frame, frame, first);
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
