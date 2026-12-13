package com.sedmelluq.discord.lavaplayer.natives.opus;

import java.nio.ByteBuffer;
import java.nio.ByteOrder;
import java.nio.ShortBuffer;

import com.sedmelluq.discord.lavaplayer.format.StandardAudioDataFormats;
import com.sedmelluq.discord.lavaplayer.format.transcoder.OpusChunkDecoder;
import com.sedmelluq.discord.lavaplayer.format.transcoder.OpusChunkEncoder;
import com.sedmelluq.discord.lavaplayer.natives.ConnectorNativeLibLoader;
import com.sedmelluq.discord.lavaplayer.player.AudioConfiguration;

public final class OpusCheck {
    private static final int SAMPLE_RATE = 48_000;
    private static final int FRAME_SAMPLES = 960;
    private static final int CHANNELS = 2;
    private static final int COMPLEXITY = 10;
    private static final int PACKET_CAPACITY = 4096;
    private static final int OPUS_BAD_ARG = -1;

    public static void main(String[] args) throws Exception {
        boolean connectorFirst = args.length == 1 && args[0].equals("connector-first");
        if (connectorFirst) {
            ConnectorNativeLibLoader.loadConnectorLibrary();
        }
        checkDiscordRoundTrip();
        checkVersion();
        checkBufferBounds();
        System.out.println("Opus 1.6.1 round trip and buffer guards OK"
                + (connectorFirst ? " with the upstream connector preloaded" : ""));
    }

    private static void checkDiscordRoundTrip() {
        var config = new AudioConfiguration();
        config.setOpusEncodingQuality(COMPLEXITY);
        var format = StandardAudioDataFormats.DISCORD_OPUS;
        var encoder = new OpusChunkEncoder(config, format);
        try {
            var decoder = new OpusChunkDecoder(format);
            try {
                ShortBuffer input = pcmBuffer(FRAME_SAMPLES * CHANNELS);
                ShortBuffer output = pcmBuffer(FRAME_SAMPLES * CHANNELS);
                for (int frame = 0; frame < 10; frame++) {
                    input.clear();
                    for (int sample = 0; sample < FRAME_SAMPLES; sample++) {
                        int offset = frame * FRAME_SAMPLES + sample;
                        double tone = Math.sin(2 * Math.PI * 660 * offset / SAMPLE_RATE);
                        input.put((short) (12_000 * tone)).put((short) (6_000 * tone));
                    }
                    input.flip();
                    byte[] packet = encoder.encode(input);
                    require(packet.length > 0 && packet.length <= PACKET_CAPACITY, "Unexpected packet size");
                    decoder.decode(packet, output);
                    require(output.remaining() == FRAME_SAMPLES * CHANNELS, "Unexpected decoded sample count");
                }
                checkDecodedSignal(output);
            } finally {
                decoder.close();
            }
        } finally {
            encoder.close();
        }
    }

    private static void checkDecodedSignal(ShortBuffer output) {
        long leftEnergy = 0;
        long rightEnergy = 0;
        int previous = 0;
        int crossings = 0;
        for (int sample = 0; sample < FRAME_SAMPLES; sample++) {
            int left = output.get();
            int right = output.get();
            leftEnergy += (long) left * left;
            rightEnergy += (long) right * right;
            if (sample > 0 && (left < 0) != (previous < 0)) {
                crossings++;
            }
            previous = left;
        }
        require(rightEnergy > 1_000_000_000L && leftEnergy > 2 * rightEnergy, "Stereo amplitude did not survive encoding");
        require(crossings >= 24 && crossings <= 28, "Decoded tone frequency out of range: " + crossings);
    }

    private static void checkVersion() throws Exception {
        Class<?> bridge;
        try {
            bridge = Class.forName("com.sedmelluq.discord.lavaplayer.natives.opus.VocardOpusLibrary");
        } catch (ClassNotFoundException cause) {
            throw new AssertionError("The isolated libopus 1.6.1 bridge is missing", cause);
        }
        var version = bridge.getDeclaredMethod("version");
        version.setAccessible(true);
        require("libopus 1.6.1".equals(version.invoke(null)), "Unexpected native Opus version");
    }

    private static void checkBufferBounds() {
        var encoder = OpusEncoderLibrary.getInstance();
        var decoder = OpusDecoderLibrary.getInstance();
        long encodeState = encoder.create(SAMPLE_RATE, CHANNELS, OpusEncoderLibrary.APPLICATION_AUDIO, COMPLEXITY);
        long decodeState = decoder.create(SAMPLE_RATE, CHANNELS);
        try {
            require(encodeState != 0 && decodeState != 0, "Could not create codec state");
            var pcm = pcmBuffer(FRAME_SAMPLES * CHANNELS);
            var packet = ByteBuffer.allocateDirect(PACKET_CAPACITY);
            require(encoder.encode(encodeState, pcmBuffer(FRAME_SAMPLES), FRAME_SAMPLES, packet, packet.capacity())
                    == OPUS_BAD_ARG, "Encoder accepted an input that was too short for stereo");
            require(encoder.encode(encodeState, pcm, FRAME_SAMPLES, packet, packet.capacity() + 1)
                    == OPUS_BAD_ARG, "Encoder accepted a write beyond the packet buffer");
            require(encoder.encode(encodeState, pcm, FRAME_SAMPLES, packet.asReadOnlyBuffer(), packet.capacity())
                    == OPUS_BAD_ARG, "Encoder accepted a read-only output");
            require(encoder.encode(encodeState, pcm, Integer.MAX_VALUE, packet, packet.capacity())
                    == OPUS_BAD_ARG, "Encoder accepted an overflowing sample count");
            require(encoder.encode(encodeState, ShortBuffer.allocate(pcm.capacity()), FRAME_SAMPLES,
                    packet, packet.capacity()) == OPUS_BAD_ARG, "Encoder accepted heap PCM");

            int packetSize = encoder.encode(encodeState, pcm, FRAME_SAMPLES, packet, packet.capacity());
            require(packetSize > 0, "Encoder could not encode after invalid calls");
            require(decoder.decode(decodeState, packet, packet.capacity() + 1, pcm, FRAME_SAMPLES)
                    == OPUS_BAD_ARG, "Decoder accepted a read beyond the packet buffer");
            require(decoder.decode(decodeState, packet, packetSize, pcmBuffer(FRAME_SAMPLES), FRAME_SAMPLES)
                    == OPUS_BAD_ARG, "Decoder accepted an output too short for stereo");
            require(decoder.decode(decodeState, packet, packetSize, pcm.asReadOnlyBuffer(), FRAME_SAMPLES)
                    == OPUS_BAD_ARG, "Decoder accepted a read-only output");
            require(decoder.decode(decodeState, packet, packetSize, pcm, Integer.MAX_VALUE)
                    == OPUS_BAD_ARG, "Decoder accepted an overflowing sample count");
            require(decoder.decode(decodeState, ByteBuffer.allocate(PACKET_CAPACITY), packetSize, pcm, FRAME_SAMPLES)
                    == OPUS_BAD_ARG, "Decoder accepted a heap packet");
            require(decoder.decode(decodeState, packet, packetSize, pcm, FRAME_SAMPLES)
                    == FRAME_SAMPLES, "Decoder could not decode after invalid calls");
        } finally {
            decoder.destroy(decodeState);
            encoder.destroy(encodeState);
        }
    }

    private static ShortBuffer pcmBuffer(int samples) {
        return ByteBuffer.allocateDirect(samples * Short.BYTES).order(ByteOrder.nativeOrder()).asShortBuffer();
    }

    private static void require(boolean condition, String reason) {
        if (!condition) {
            throw new AssertionError(reason);
        }
    }
}
