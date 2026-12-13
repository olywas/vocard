package com.sedmelluq.discord.lavaplayer.natives.opus;

import java.nio.ByteBuffer;
import java.nio.ShortBuffer;
import vocard.telemetry.AudioTelemetry;

/** Times the native encoder call without altering its signature or return value. */
public final class NativeOpusTelemetry {
    private NativeOpusTelemetry() {}

    public static int encode(OpusEncoderLibrary library, long instance, ShortBuffer input, int samples,
                             ByteBuffer output, int capacity) {
        long start = System.nanoTime();
        try {
            return library.encode(instance, input, samples, output, capacity);
        } finally {
            try {
                AudioTelemetry.recordEncode(System.nanoTime() - start);
            } catch (RuntimeException | LinkageError ignored) {
                // Codec output and failures stay independent from diagnostics.
            }
        }
    }
}
