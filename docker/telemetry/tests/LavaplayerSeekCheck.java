package vocard.telemetry;

import com.sedmelluq.discord.lavaplayer.player.AudioPlayer;
import com.sedmelluq.discord.lavaplayer.player.DefaultAudioPlayerManager;
import com.sedmelluq.discord.lavaplayer.player.event.AudioEventAdapter;
import com.sedmelluq.discord.lavaplayer.source.local.LocalAudioSourceManager;
import com.sedmelluq.discord.lavaplayer.track.AudioReference;
import com.sedmelluq.discord.lavaplayer.track.AudioTrack;
import com.sedmelluq.discord.lavaplayer.track.AudioTrackEndReason;
import com.sedmelluq.discord.lavaplayer.track.AudioTrackInfo;
import com.sedmelluq.discord.lavaplayer.track.BaseAudioTrack;
import com.sedmelluq.discord.lavaplayer.track.playback.AllocatingAudioFrameBuffer;
import com.sedmelluq.discord.lavaplayer.track.playback.ImmutableAudioFrame;
import com.sedmelluq.discord.lavaplayer.track.playback.LocalAudioTrackExecutor;
import java.io.ByteArrayInputStream;
import java.nio.file.Files;
import java.util.Arrays;
import java.util.concurrent.LinkedBlockingQueue;
import java.util.concurrent.TimeUnit;
import javax.sound.sampled.AudioFileFormat;
import javax.sound.sampled.AudioFormat;
import javax.sound.sampled.AudioInputStream;
import javax.sound.sampled.AudioSystem;

import static com.sedmelluq.discord.lavaplayer.format.StandardAudioDataFormats.DISCORD_PCM_S16_LE;

public final class LavaplayerSeekCheck {
    private static final long WAIT_SECONDS = 5;
    private static final int DURATION_MS = 4_000;

    public static void main(String[] args) throws Exception {
        checkQueuedSeek();
        checkWavDrain();
        System.out.println("Lavaplayer handles seeks before and during the EOF wait, natural end and stop.");
    }

    private static void checkQueuedSeek() throws InterruptedException {
        try (var fixture = new Fixture()) {
            fixture.player.startTrack(new SeekAtReadEnd(), false);
            fixture.requirePosition(2_000);
            require(fixture.drain() == 2_020, "The queued seek did not decode its new position");
            require(fixture.endReason() == AudioTrackEndReason.FINISHED, "Queued seek did not finish normally");
        }
    }

    private static void checkWavDrain() throws Exception {
        var wav = Files.createTempFile("lavaplayer-end-seek", ".wav");
        int samples = DISCORD_PCM_S16_LE.sampleRate * DURATION_MS / 1_000;
        var format = new AudioFormat(DISCORD_PCM_S16_LE.sampleRate, 16, 2, true, false);
        try {
            try (var audio = new AudioInputStream(new ByteArrayInputStream(new byte[samples * format.getFrameSize()]),
                    format, samples)) {
                AudioSystem.write(audio, AudioFileFormat.Type.WAVE, wav.toFile());
            }
            try (var fixture = new Fixture()) {
                var track = (AudioTrack) fixture.manager.loadItemSync(new AudioReference(wav.toString(), "Seek test"));
                require(track != null && track.isSeekable(), "The WAV fixture must be seekable");
                fixture.startAtEnd(track);
                for (long position : new long[]{1_200, 600}) {
                    track.setPosition(position);
                    fixture.requirePosition(position);
                    fixture.awaitDrain();
                }
                int last = fixture.drain();
                require(last == DURATION_MS - 20, "The natural end lost the last packet: " + last);
                require(fixture.endReason() == AudioTrackEndReason.FINISHED, "Unexpected end after seek");

                fixture.startAtEnd(track.makeClone());
                fixture.player.stopTrack();
                require(fixture.endReason() == AudioTrackEndReason.STOPPED, "Stop did not end the draining track");
                fixture.awaitDecoderExit();
            }
        } finally {
            Files.deleteIfExists(wav);
        }
    }

    private static final class Fixture implements AutoCloseable {
        final DefaultAudioPlayerManager manager = new DefaultAudioPlayerManager();
        final AudioPlayer player = manager.createPlayer();
        private final LinkedBlockingQueue<Thread> drains = new LinkedBlockingQueue<>();
        private final LinkedBlockingQueue<AudioTrackEndReason> ended = new LinkedBlockingQueue<>();
        private Thread decoder;

        Fixture() {
            manager.setFrameBufferDuration(8_000);
            manager.setUseSeekGhosting(true);
            manager.getConfiguration().setOutputFormat(DISCORD_PCM_S16_LE);
            manager.getConfiguration().setFrameBufferFactory((duration, format, stopping) ->
                new AllocatingAudioFrameBuffer(duration, format, stopping) {
                    @Override public void waitForTermination() throws InterruptedException {
                        drains.add(Thread.currentThread());
                        super.waitForTermination();
                    }
                });
            manager.registerSourceManager(new LocalAudioSourceManager());
            player.addListener(new AudioEventAdapter() {
                @Override public void onTrackEnd(AudioPlayer player, AudioTrack track, AudioTrackEndReason reason) {
                    ended.add(reason);
                }
            });
        }

        void startAtEnd(AudioTrack track) throws InterruptedException {
            track.setPosition(2_600);
            require(player.startTrack(track, false), "Could not start WAV");
            awaitDrain();
        }

        void awaitDrain() throws InterruptedException {
            decoder = drains.poll(WAIT_SECONDS, TimeUnit.SECONDS);
            require(decoder != null, "The decoder never began draining");
        }

        void awaitDecoderExit() throws InterruptedException {
            long deadline = deadline();
            while (System.nanoTime() < deadline) {
                if (Arrays.stream(decoder.getStackTrace())
                        .noneMatch(entry -> entry.getClassName().equals(LocalAudioTrackExecutor.class.getName()))) return;
                Thread.sleep(1);
            }
            throw new AssertionError("Stop left the decoder waiting at the end of the WAV");
        }

        void requirePosition(long target) throws InterruptedException {
            long deadline = deadline();
            while (System.nanoTime() < deadline && player.getPlayingTrack() != null) {
                var frame = player.provide();
                if (frame != null && frame.getTimecode() == target) return;
                TimeUnit.MILLISECONDS.sleep(frame == null ? 1 : 20);
            }
            throw new AssertionError("No frame returned at the requested position " + target + " ms");
        }

        int drain() throws InterruptedException {
            long deadline = deadline();
            int lastPosition = -1;
            while (player.getPlayingTrack() != null && System.nanoTime() < deadline) {
                var frame = player.provide();
                if (frame == null) Thread.sleep(1);
                else lastPosition = (int) frame.getTimecode();
            }
            require(player.getPlayingTrack() == null, "The track did not finish draining");
            return lastPosition;
        }

        AudioTrackEndReason endReason() throws InterruptedException {
            return ended.poll(WAIT_SECONDS, TimeUnit.SECONDS);
        }

        @Override public void close() {
            player.destroy();
            manager.shutdown();
        }
    }

    private static final class SeekAtReadEnd extends BaseAudioTrack {
        SeekAtReadEnd() {
            super(new AudioTrackInfo("Seek test", "", 4_000, "seek-before-drain", false, null));
        }

        @Override public void process(LocalAudioTrackExecutor executor) {
            long[] position = {0};
            executor.executeProcessingLoop(() -> {
                if (position[0] == 0) {
                    setPosition(2_000);
                    // This read completed with the seek still queued, but without an interrupt to wake the drain.
                    Thread.interrupted();
                }
                for (int i = 0; i < 2; i++) {
                    byte[] pcm = new byte[DISCORD_PCM_S16_LE.totalSampleCount() * Short.BYTES];
                    executor.getAudioBuffer().consume(new ImmutableAudioFrame(position[0] + i * 20L, pcm, 100,
                        DISCORD_PCM_S16_LE));
                }
            }, target -> position[0] = target);
        }
    }

    private static long deadline() {
        return System.nanoTime() + TimeUnit.SECONDS.toNanos(WAIT_SECONDS);
    }

    private static void require(boolean condition, String message) {
        if (!condition) throw new AssertionError(message);
    }
}
