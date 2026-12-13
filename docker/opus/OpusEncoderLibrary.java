package com.sedmelluq.discord.lavaplayer.natives.opus;

import java.nio.ByteBuffer;
import java.nio.ShortBuffer;

class OpusEncoderLibrary {
    static final int APPLICATION_AUDIO = 2049;

    private OpusEncoderLibrary() {}

    static OpusEncoderLibrary getInstance() {
        VocardOpusLibrary.ensureLoaded();
        return new OpusEncoderLibrary();
    }

    long create(int sampleRate, int channels, int application, int quality) {
        return VocardOpusLibrary.createEncoder(sampleRate, channels, application, quality);
    }

    void destroy(long instance) {
        VocardOpusLibrary.destroyEncoder(instance);
    }

    int encode(long instance, ShortBuffer input, int frameSize, ByteBuffer output, int outputLength) {
        if (instance != 0 && output != null && output.isReadOnly()) {
            return VocardOpusLibrary.OPUS_BAD_ARG;
        }
        return VocardOpusLibrary.encode(instance, input, frameSize, output, outputLength);
    }
}
