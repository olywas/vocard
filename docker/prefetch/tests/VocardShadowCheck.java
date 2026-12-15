package vocard.prefetch;

import com.sedmelluq.discord.lavaplayer.player.AudioPlayer;
import com.sedmelluq.discord.lavaplayer.player.DefaultAudioPlayer;
import com.sedmelluq.discord.lavaplayer.player.DefaultAudioPlayerManager;
import com.sedmelluq.discord.lavaplayer.player.event.TrackEndEvent;
import com.sedmelluq.discord.lavaplayer.tools.FriendlyException;
import com.sedmelluq.discord.lavaplayer.track.AudioTrackEndReason;
import com.sedmelluq.discord.lavaplayer.track.AudioTrackInfo;
import com.sedmelluq.discord.lavaplayer.track.BaseAudioTrack;
import com.sedmelluq.discord.lavaplayer.track.playback.AudioFrame;
import com.sedmelluq.discord.lavaplayer.track.playback.AudioFrameBuffer;
import com.sedmelluq.discord.lavaplayer.track.playback.AudioTrackExecutor;
import com.sedmelluq.discord.lavaplayer.track.playback.ImmutableAudioFrame;
import com.sedmelluq.discord.lavaplayer.track.playback.LocalAudioTrackExecutor;
import com.sedmelluq.discord.lavaplayer.track.playback.MutableAudioFrame;
import com.sedmelluq.discord.lavaplayer.track.playback.PrimordialAudioTrackExecutor;
import java.nio.ByteBuffer;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.TimeUnit;
import java.util.function.Consumer;

import static com.sedmelluq.discord.lavaplayer.format.StandardAudioDataFormats.DISCORD_OPUS;

public final class VocardShadowCheck {
    public static void main(String[] args) throws Exception {
        for (boolean mutable : new boolean[]{true, false}) {
            checkFirstFrameTakesOver(mutable);
        }
        checkNextReplacement();
        checkExplicitEnd("stop", AudioPlayer::stopTrack);
        checkExplicitEnd("destroy", AudioPlayer::destroy);
        checkExplicitEnd("empty start", player -> player.startTrack(null, false));
        checkExplicitEnd("idle cleanup", player -> ((DefaultAudioPlayer) player).checkCleanup(0));
        checkFailedIncomingTrack();
        checkFailedStart();
        System.out.println("Live playback bridges slow replacements and releases retired buffers.");
    }

    private static void checkFirstFrameTakesOver(boolean mutable) throws Exception {
        try (var test = new Harness()) {
            var old = test.start(1, false);
            old.awaitFrames();
            expect(test.pull(mutable), 1, 0, "first track must be playing");
            var incoming = test.start(2, true);
            if (!(old.getActiveExecutor() instanceof PrimordialAudioTrackExecutor)) {
                throw new AssertionError("Lavaplayer must detach the outgoing executor on stop");
            }
            expect(test.pull(mutable), 1, 20, "replacement must bridge with the next buffered frame");
            expect(test.pull(mutable), 1, 40, "bridge must last until an incoming frame arrives");

            incoming.open.countDown();
            incoming.awaitFrames();
            expect(test.pull(mutable), 2, 0, "first incoming frame must take over immediately");
            checkReleased(old, "first incoming frame");
        }
    }

    private static void checkNextReplacement() throws Exception {
        try (var test = new Harness()) {
            var old = test.start(1, false);
            old.awaitFrames();
            expect(test.pull(true), 1, 0, "first track must be playing");
            var middle = test.start(2, false);
            middle.awaitFrames();
            var incoming = test.start(3, true);
            checkReleased(old, "replacement of the bridge");
            expect(test.pull(true), 2, 0, "last replaced track must provide the bridge");

            incoming.open.countDown();
            incoming.awaitFrames();
            expect(test.pull(true), 3, 0, "latest track must take over");
            checkReleased(middle, "latest track takeover");
        }
    }

    private static void checkExplicitEnd(String reason, Consumer<AudioPlayer> end) throws Exception {
        try (var test = new Harness()) {
            var old = test.start(1, false);
            old.awaitFrames();
            expect(test.pull(true), 1, 0, "first track must be playing");
            var incoming = test.start(2, true);
            expect(test.pull(true), 1, 20, "replacement must preserve the bridge before " + reason);
            end.accept(test.player);
            checkReleased(old, reason);
            checkReleased(incoming, reason);
        }
    }

    private static void checkReleased(Fixture track, String event) {
        AudioFrame frame = track.buffer.provide();
        if (frame == null || !frame.isTerminator()) {
            throw new AssertionError("Retired live buffer must be closed after " + event);
        }
    }

    private static void checkFailedIncomingTrack() throws Exception {
        try (var test = new Harness()) {
            var old = test.start(1, false);
            old.awaitFrames();
            var incoming = test.start(2, true);
            expect(test.pull(true), 1, 0, "replacement must preserve the bridge before a decoder failure");
            var failure = new CountDownLatch(1);
            var ended = new CountDownLatch(1);
            test.player.addListener(event -> {
                if (event instanceof com.sedmelluq.discord.lavaplayer.player.event.TrackExceptionEvent error &&
                    error.track == incoming) failure.countDown();
                if (event instanceof TrackEndEvent end && end.track == incoming && end.endReason == AudioTrackEndReason.LOAD_FAILED) {
                    ended.countDown();
                }
            });
            incoming.fail = true;
            incoming.open.countDown();
            // The executor enqueues its terminator before reporting the failure to the player.
            if (!failure.await(5, TimeUnit.SECONDS)) throw new AssertionError("Missing decoder exception event");
            long deadline = System.nanoTime() + TimeUnit.SECONDS.toNanos(5);
            while (ended.getCount() != 0 && System.nanoTime() < deadline) {
                test.pull(true);
                ended.await(1, TimeUnit.MILLISECONDS);
            }
            if (ended.getCount() != 0) throw new AssertionError("Incoming decoder failure was not observed");
            checkReleased(old, "incoming decoder failure");
            checkReleased(incoming, "incoming decoder failure");
        }
    }

    private static void checkFailedStart() throws Exception {
        try (var test = new Harness()) {
            var old = test.start(1, false);
            old.awaitFrames();
            var incoming = test.start(2, true);
            expect(test.pull(true), 1, 0, "replacement must preserve the bridge before a failed start");
            try {
                test.player.startTrack(old, false);
                throw new AssertionError("Lavaplayer must reject starting the same track twice");
            } catch (IllegalStateException expected) {
                checkReleased(old, "failed start");
                checkReleased(incoming, "failed start");
            }
        }
    }

    private static void expect(AudioFrame frame, int track, long time, String message) {
        if (frame == null || frame.getTimecode() != time || frame.getData()[0] != track) {
            String actual = frame == null ? "no frame" : "track " + frame.getData()[0] + " at " + frame.getTimecode() + " ms";
            throw new AssertionError(message + ", got " + actual);
        }
    }

    private static final class Harness implements AutoCloseable {
        private final DefaultAudioPlayerManager manager = new DefaultAudioPlayerManager();
        private final TrackPrefetchPlugin plugin = new TrackPrefetchPlugin();
        private final AudioPlayer player = plugin.prefetchPlayerManagerConfiguration().configure(manager).createPlayer();
        private final MutableAudioFrame target = new MutableAudioFrame();

        Harness() {
            target.setBuffer(ByteBuffer.allocate(4_096));
        }

        Fixture start(int id, boolean blocked) throws InterruptedException {
            var track = new Fixture(id, blocked);
            if (!player.startTrack(track, false)) throw new AssertionError("Synthetic track did not start");
            if (!track.started.await(5, TimeUnit.SECONDS)) throw new AssertionError("Synthetic source did not enter its decoder");
            return track;
        }

        AudioFrame pull(boolean mutable) {
            if (mutable) return player.provide(target) ? target : null;
            return player.provide();
        }

        @Override public void close() {
            player.destroy();
            plugin.close();
            manager.shutdown();
        }
    }

    private static final class Fixture extends BaseAudioTrack {
        private final int id;
        private final CountDownLatch open;
        private final CountDownLatch started = new CountDownLatch(1);
        private final CountDownLatch buffered = new CountDownLatch(1);
        private AudioFrameBuffer buffer;
        private volatile boolean fail;

        Fixture(int id, boolean blocked) {
            super(new AudioTrackInfo("Track " + id, "Fixture", 10_000, Integer.toString(id), false, null));
            this.id = id;
            open = new CountDownLatch(blocked ? 1 : 0);
        }

        void awaitFrames() throws InterruptedException {
            if (!buffered.await(5, TimeUnit.SECONDS)) throw new AssertionError("Synthetic frames were not buffered");
        }

        @Override public void assignExecutor(AudioTrackExecutor executor, boolean applyPrimordialState) {
            super.assignExecutor(executor, applyPrimordialState);
            buffer = ((LocalAudioTrackExecutor) executor).getAudioBuffer();
        }

        @Override public void process(LocalAudioTrackExecutor executor) {
            executor.executeProcessingLoop(() -> {
                started.countDown();
                open.await();
                if (fail) throw new FriendlyException("Synthetic decoder failure", FriendlyException.Severity.COMMON, null);
                for (int i = 0; i < 10; i++) {
                    executor.getAudioBuffer().consume(new ImmutableAudioFrame(i * 20L, new byte[]{(byte) id}, 100, DISCORD_OPUS));
                }
                buffered.countDown();
                new CountDownLatch(1).await();
            }, ignored -> {});
        }
    }
}
