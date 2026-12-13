// Modified for Vocard, 2026-12-13. Based on Lavaplayer 2.2.7 (Apache-2.0).
package com.sedmelluq.discord.lavaplayer.source.soundcloud;

import com.sedmelluq.discord.lavaplayer.container.playlists.HlsStreamSegment;
import com.sedmelluq.discord.lavaplayer.container.playlists.HlsStreamSegmentParser;
import com.sedmelluq.discord.lavaplayer.container.playlists.ExtendedM3uParser;
import com.sedmelluq.discord.lavaplayer.tools.io.HttpClientTools;
import com.sedmelluq.discord.lavaplayer.tools.http.HttpStreamTools;
import com.sedmelluq.discord.lavaplayer.tools.io.ChainedInputStream;
import com.sedmelluq.discord.lavaplayer.tools.io.HttpInterface;
import com.sedmelluq.discord.lavaplayer.tools.io.NonSeekableInputStream;
import com.sedmelluq.discord.lavaplayer.tools.io.SeekableInputStream;
import com.sedmelluq.discord.lavaplayer.track.AudioTrackInfo;
import com.sedmelluq.discord.lavaplayer.track.DelegatedAudioTrack;
import com.sedmelluq.discord.lavaplayer.track.playback.LocalAudioTrackExecutor;
import org.apache.http.client.methods.HttpGet;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;

import java.io.IOException;
import java.io.InputStream;
import java.io.ByteArrayInputStream;
import java.net.URI;
import java.util.List;
import java.util.Objects;
import java.util.concurrent.TimeUnit;

public class SoundCloudM3uAudioTrack extends DelegatedAudioTrack {
    private static final Logger log = LoggerFactory.getLogger(SoundCloudM3uAudioTrack.class);

    private static final long SEGMENT_UPDATE_INTERVAL = TimeUnit.MINUTES.toMillis(10);

    private final HttpInterface httpInterface;
    private final SoundCloudM3uInfo m3uInfo;

    public SoundCloudM3uAudioTrack(AudioTrackInfo trackInfo, HttpInterface httpInterface, SoundCloudM3uInfo m3uInfo) {
        super(trackInfo);
        this.httpInterface = httpInterface;
        this.m3uInfo = m3uInfo;
    }

    @Override
    public void process(LocalAudioTrackExecutor localExecutor) throws Exception {
        try (SegmentTracker segmentTracker = createSegmentTracker()) {
            segmentTracker.decoder.prepareStream(true);

            localExecutor.executeProcessingLoop(() -> segmentTracker.decoder.playStream(
                localExecutor.getProcessingContext(),
                segmentTracker.streamStartPosition,
                segmentTracker.desiredPosition
            ), segmentTracker::seekToTimecode, true);
        }
    }

    private record Playlist(List<HlsStreamSegment> segments, String init) {}

    static String mediaUrl(String base, String path) throws IOException {
        URI uri;
        try {
            uri = URI.create(base).resolve(path);
        } catch (IllegalArgumentException ex) {
            throw new IOException("Invalid SoundCloud media URL");
        }
        String host = uri.getHost();
        if (!"https".equals(uri.getScheme()) || host == null || uri.getRawUserInfo() != null ||
                (uri.getPort() != -1 && uri.getPort() != 443) ||
                !(host.endsWith(".sndcdn.com") || host.endsWith(".soundcloud.cloud"))) {
            throw new IOException("Unexpected SoundCloud media URL");
        }
        return uri.toString();
    }

    private Playlist loadSegments() throws IOException {
        String playbackUrl = SoundCloudHelper.loadPlaybackUrl(httpInterface, m3uInfo.lookupUrl);
        String[] lines = HttpClientTools.fetchResponseLines(httpInterface,
            new HttpGet(mediaUrl(playbackUrl, playbackUrl)), "SoundCloud media playlist");
        String init = null;
        for (String line : lines) {
            if (line.startsWith("#EXT-X-MAP:")) {
                var map = ExtendedM3uParser.parseLine(line).directiveArguments;
                if (init != null || !map.containsKey("URI") || map.containsKey("BYTERANGE")) {
                    throw new IOException("Unsupported SoundCloud init segment");
                }
                init = mediaUrl(playbackUrl, map.get("URI"));
            }
        }
        var segments = HlsStreamSegmentParser.parseFromLines(lines);
        for (int i = 0; i < segments.size(); i++) {
            var part = segments.get(i);
            segments.set(i, new HlsStreamSegment(mediaUrl(playbackUrl, part.url), part.duration, part.name));
        }
        if (segments.isEmpty()) throw new IOException("Empty SoundCloud media playlist");
        return new Playlist(segments, init);
    }

    private SegmentTracker createSegmentTracker() throws IOException {
        SegmentTracker tracker = new SegmentTracker(loadSegments());
        tracker.setupDecoder(m3uInfo.decoderFactory);
        return tracker;
    }

    private class SegmentTracker implements AutoCloseable {
        private Playlist playlist;
        private long desiredPosition = 0;
        private long streamStartPosition = 0;
        private long lastUpdate;
        private SoundCloudSegmentDecoder decoder;
        private int segmentIndex = 0;

        private SegmentTracker(Playlist playlist) {
            this.playlist = playlist;
            this.lastUpdate = System.currentTimeMillis();
        }

        private void setupDecoder(SoundCloudSegmentDecoder.Factory factory) {
            decoder = factory.create(this::createChainedStream);
        }

        private SeekableInputStream createChainedStream() {
            checkSegmentListUpdate();
            // Repeat the MP4 initialization after a seek. A zero-payload "free" box
            // stops MpegFileLoader.parseHeaders before it consumes the first moof.
            return new NonSeekableInputStream(new ChainedInputStream(new ChainedInputStream.Provider() {
                int phase = playlist.init == null ? 2 : 0;
                public InputStream next() {
                    if (phase == 0) {
                        phase++;
                        return HttpStreamTools.streamContent(httpInterface, new HttpGet(playlist.init));
                    }
                    if (phase == 1) {
                        phase++;
                        return new ByteArrayInputStream(new byte[]{0, 0, 0, 8, 'f', 'r', 'e', 'e'});
                    }
                    return getNextStream();
                }
            }));
        }

        private void seekToTimecode(long timecode) throws IOException {
            long segmentTimecode = 0;
            List<HlsStreamSegment> segments = playlist.segments;

            for (int i = 0; i < segments.size(); i++) {
                Long duration = segments.get(i).duration;

                if (duration == null) {
                    break;
                }

                long nextTimecode = segmentTimecode + duration;

                if (timecode >= segmentTimecode && timecode < nextTimecode) {
                    seekToSegment(i, timecode, segmentTimecode);
                    return;
                }

                segmentTimecode = nextTimecode;
            }

            seekToEnd();
        }

        private void seekToSegment(int index, long requestedTimecode, long segmentTimecode) throws IOException {
            decoder.resetStream();

            segmentIndex = index;
            desiredPosition = requestedTimecode;
            streamStartPosition = segmentTimecode;

            decoder.prepareStream(streamStartPosition == 0);
        }

        private void seekToEnd() throws IOException {
            decoder.resetStream();

            segmentIndex = playlist.segments.size();
        }

        private InputStream getNextStream() {
            HlsStreamSegment segment = getNextSegment();

            if (segment == null) {
                return null;
            }

            return HttpStreamTools.streamContent(httpInterface, new HttpGet(segment.url));
        }

        private void updateSegmentList() {
            try {
                Playlist updated = loadSegments();
                List<HlsStreamSegment> segments = playlist.segments;
                List<HlsStreamSegment> newSegments = updated.segments;

                if (newSegments.size() != segments.size()) {
                    log.warn("SoundCloud playlist length changed on refresh");
                    return;
                }

                for (int i = 0; i < segments.size(); i++) {
                    if (!Objects.equals(newSegments.get(i).duration, segments.get(i).duration)) {
                        log.warn("SoundCloud segment {} duration changed on refresh", i);
                        return;
                    }
                }

                playlist = updated;
            } catch (Exception e) {
                log.warn("SoundCloud playlist refresh failed ({})", e.getClass().getSimpleName());
            }
        }

        private void checkSegmentListUpdate() {
            long now = System.currentTimeMillis();
            long delta = now - lastUpdate;

            if (delta > SEGMENT_UPDATE_INTERVAL) {
                log.debug("Refreshing SoundCloud playlist after {}ms", delta);

                updateSegmentList();
                lastUpdate = now;
            }
        }

        private HlsStreamSegment getNextSegment() {
            int current = segmentIndex++;

            if (current < playlist.segments.size()) {
                checkSegmentListUpdate();
                return playlist.segments.get(current);
            } else {
                return null;
            }
        }

        @Override
        public void close() throws Exception {
            decoder.resetStream();
        }
    }
}
