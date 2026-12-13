package com.sedmelluq.discord.lavaplayer.natives.opus;

import java.nio.ByteBuffer;
import java.nio.ShortBuffer;

import org.slf4j.LoggerFactory;

final class VocardOpusLibrary {
    static final int OPUS_BAD_ARG = -1;
    private static final String PATH = "/opt/Lavalink/libvocard-opus.so";
    private static final String EXPECTED_VERSION = "libopus 1.6.1";

    static {
        String actualVersion;
        try {
            System.load(PATH);
            actualVersion = version();
        } catch (UnsatisfiedLinkError cause) {
            throw new IllegalStateException("VOCARD_OPUS_LOAD_LIBRARY Could not load " + PATH, cause);
        }

        if (!EXPECTED_VERSION.equals(actualVersion)) {
            throw new IllegalStateException("VOCARD_OPUS_LOAD_VERSION Expected " + EXPECTED_VERSION
                    + ", got " + actualVersion + " from " + PATH);
        }

        LoggerFactory.getLogger(VocardOpusLibrary.class).info("Vocard Opus JNI loaded ({})", actualVersion);
    }

    private VocardOpusLibrary() {}

    static void ensureLoaded() {
        // Calling this method completes the load and version check through class initialization.
    }

    private static native String version();

    static native long createEncoder(int sampleRate, int channels, int application, int quality);

    static native void destroyEncoder(long instance);

    static native int encode(long instance, ShortBuffer input, int frameSize, ByteBuffer output, int outputLength);

    static native long createDecoder(int sampleRate, int channels);

    static native void destroyDecoder(long instance);

    static native int decode(long instance, ByteBuffer input, int inputLength, ShortBuffer output, int frameSize);
}
