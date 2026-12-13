package com.sedmelluq.discord.lavaplayer.natives.opus;

import java.nio.ByteBuffer;
import java.nio.ShortBuffer;

class OpusDecoderLibrary {
    private OpusDecoderLibrary() {}

    static OpusDecoderLibrary getInstance() {
        VocardOpusLibrary.ensureLoaded();
        return new OpusDecoderLibrary();
    }

    long create(int sampleRate, int channels) {
        return VocardOpusLibrary.createDecoder(sampleRate, channels);
    }

    void destroy(long instance) {
        VocardOpusLibrary.destroyDecoder(instance);
    }

    int decode(long instance, ByteBuffer input, int inputLength, ShortBuffer output, int frameSize) {
        if (instance != 0 && output != null && output.isReadOnly()) {
            return VocardOpusLibrary.OPUS_BAD_ARG;
        }
        return VocardOpusLibrary.decode(instance, input, inputLength, output, frameSize);
    }
}
