// SPDX-License-Identifier: Apache-2.0
package com.sedmelluq.discord.lavaplayer.source.soundcloud;

import com.sedmelluq.discord.lavaplayer.container.mpeg.MpegAacTrackConsumer;
import com.sedmelluq.discord.lavaplayer.container.mpeg.MpegFileLoader;
import com.sedmelluq.discord.lavaplayer.tools.io.SeekableInputStream;
import com.sedmelluq.discord.lavaplayer.track.playback.AudioProcessingContext;
import java.io.IOException;
import java.util.function.Supplier;

final class SoundCloudAacDecoder implements SoundCloudSegmentDecoder {
    private final Supplier<SeekableInputStream> open;

    SoundCloudAacDecoder(Supplier<SeekableInputStream> open) {
        this.open = open;
    }

    @Override public void prepareStream(boolean beginning) {}
    @Override public void resetStream() {}
    @Override public void close() {}

    @Override
    public void playStream(AudioProcessingContext context, long start, long requested)
            throws InterruptedException, IOException {
        try (var stream = open.get()) {
            var mp4 = new MpegFileLoader(stream);
            mp4.parseHeaders();
            var audio = mp4.getTrackList().stream()
                .filter(t -> "soun".equals(t.handler) && "mp4a".equals(t.codecName))
                .findFirst().orElseThrow(() -> new IOException("Missing AAC audio track"));
            var consumer = new MpegAacTrackConsumer(context, audio);
            try {
                consumer.initialise();
                var reader = mp4.loadReader(consumer);
                if (reader == null) throw new IOException("Missing fragmented MP4 reader");
                consumer.seekPerformed(requested, start);
                reader.provideFrames();
                consumer.flush();
            } finally {
                consumer.close();
            }
        }
    }
}
