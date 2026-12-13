package com.sedmelluq.discord.lavaplayer.source.soundcloud;

import java.util.List;

public class SoundCloudCheck {
    public static void main(String[] args) throws Exception {
        var handler = new DefaultSoundCloudFormatHandler();
        var url = "https://api-v2.soundcloud.com/media/soundcloud:tracks:1/test/stream/hls";
        var mp3 = new DefaultSoundCloudTrackFormat("1", "hls", "audio/mpeg", url);
        var aac = new DefaultSoundCloudTrackFormat("1", "hls", "audio/mp4; codecs=\"mp4a.40.2\"", url);
        var adaptive = new DefaultSoundCloudTrackFormat("1", "hls", "audio/mpegurl", url);
        assert handler.buildFormatIdentifier(mp3).equals("U:" + url);
        assert handler.chooseBestFormat(List.of(adaptive, aac)) == aac;
        assert handler.getM3uInfo(handler.buildFormatIdentifier(aac)) != null;
        assert handler.chooseBestFormat(List.of(adaptive, mp3)) == mp3;
        assert handler.chooseBestFormat(List.of(aac, mp3)) == aac;
        String base = "https://media.sndcdn.com/a/list";
        assert SoundCloudM3uAudioTrack.mediaUrl(base, "start").equals("https://media.sndcdn.com/a/start");
        for (String invalid : List.of("https://other.example/file", "http://media.sndcdn.com/",
                "https://media.sndcdn.com:83/file", "https://user@media.sndcdn.com/file", "https://[bad")) {
            try {
                SoundCloudM3uAudioTrack.mediaUrl(base, invalid);
                throw new AssertionError("Invalid media URI accepted");
            } catch (java.io.IOException expected) {}
        }
        System.out.println("SoundCloud formats and media URLs OK");
    }
}
