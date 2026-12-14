package vocard.prefetch;

import com.sedmelluq.discord.lavaplayer.format.StandardAudioDataFormats;
import com.sedmelluq.discord.lavaplayer.track.AudioTrack;
import com.sedmelluq.discord.lavaplayer.track.playback.MutableAudioFrame;
import java.util.UUID;
import java.util.concurrent.ArrayBlockingQueue;
import java.util.concurrent.RejectedExecutionException;
import java.util.concurrent.Semaphore;
import java.util.concurrent.ThreadPoolExecutor;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicReference;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;

/** Captures the original packets and optionally substitutes one already-encoded packet on the Koe path. */
final class VocardScratch {
    static final int HISTORY_FRAMES = 100;
    static final int MAX_PACKET_BYTES = StandardAudioDataFormats.DISCORD_OPUS.maximumChunkSize();
    private static final long CONTROL_TIMEOUT = TimeUnit.MILLISECONDS.toNanos(300);
    private static final int MIN_HISTORY_FRAMES = 12;
    private static final Logger LOG = LoggerFactory.getLogger(VocardScratch.class);

    enum Result { ACCEPTED, PLAYBACK_UNAVAILABLE, BUSY, RENDER_FAILED }

    static final class Service implements AutoCloseable {
        private static final int MAX_HISTORIES = 8;
        private final Semaphore histories = new Semaphore(MAX_HISTORIES);
        private final ArrayBlockingQueue<Packets> available = new ArrayBlockingQueue<>(MAX_HISTORIES);
        private final AtomicReference<Run> owner = new AtomicReference<>();
        private final ThreadPoolExecutor worker = new ThreadPoolExecutor(0, 1, 15, TimeUnit.SECONDS,
            new ArrayBlockingQueue<>(1), task -> {
                Thread thread = new Thread(task, "vocard-scratch");
                thread.setDaemon(true);
                return thread;
            });
        private volatile boolean enabled;

        Service(boolean enabled) {
            this.enabled = enabled;
        }

        boolean enabled() {
            return enabled;
        }

        private Packets acquire() {
            if (!histories.tryAcquire()) {
                return null;
            }
            Packets cached = available.poll();
            return cached == null ? new Packets() : cached;
        }

        private void recycle(Packets packets) {
            packets.newest = 0;
            available.offer(packets);
            histories.release();
        }

        private boolean start(Run run, Runnable task) {
            if (!enabled || !owner.compareAndSet(null, run)) {
                return false;
            }
            try {
                worker.execute(task);
                return true;
            } catch (RejectedExecutionException unavailable) {
                owner.compareAndSet(run, null);
                return false;
            }
        }

        @Override
        public void close() {
            enabled = false;
            worker.shutdownNow();
        }
    }

    private static final class Packets {
        final byte[] data = new byte[HISTORY_FRAMES * MAX_PACKET_BYTES];
        final int[] sizes = new int[HISTORY_FRAMES];
        long newest;

        private static int slot(long sequence) {
            return (int) (sequence % HISTORY_FRAMES);
        }

        void add(MutableAudioFrame frame) {
            int index = slot(++newest);
            sizes[index] = frame.getDataLength();
            frame.getData(data, index * MAX_PACKET_BYTES);
        }

        void copyAfter(long previous, Packets copy) {
            long first = Math.max(previous + 1, newest - HISTORY_FRAMES + 1);
            for (long sequence = first; sequence <= newest; sequence++) {
                int index = slot(sequence);
                int offset = index * MAX_PACKET_BYTES;
                copy.sizes[index] = sizes[index];
                System.arraycopy(data, offset, copy.data, offset, sizes[index]);
            }
            copy.newest = newest;
        }
    }

    private static final class Run {
        double rate;
        boolean released;
        long lastCommand;
        long outputSequence;
        byte[] output;
    }

    private final Service service;
    private AudioTrack track;
    private Object userData;
    private Packets packets;
    private long position;
    private long lastFrame;
    private long failedAt;
    private volatile String failureReference;

    String failureReference() {
        return failureReference;
    }
    private Run run;

    VocardScratch(Service service) {
        this.service = service;
    }

    synchronized void accept(AudioTrack current, Object data, MutableAudioFrame frame, long before) {
        if (!service.enabled() || frame.getVolume() == 0 || !StandardAudioDataFormats.DISCORD_OPUS.equals(frame.getFormat()) ||
            frame.getDataLength() < 1 || frame.getDataLength() > MAX_PACKET_BYTES) {
            reset();
            return;
        }
        if (track != current || userData != data || position != before || frame.getTimecode() < before ||
            frame.getTimecode() - before > 120) {
            reset();
        }
        if (packets == null) {
            packets = service.acquire();
            if (packets == null) {
                return;
            }
        }
        track = current;
        userData = data;
        position = frame.getTimecode();
        lastFrame = System.nanoTime();
        packets.add(frame);
        if (run != null) {
            if (run.outputSequence == packets.newest && run.output != null) {
                frame.store(run.output, 0, run.output.length);
                run.output = null;
            }
            notifyAll();
        }
    }

    synchronized Result command(AudioTrack current, Object data, double rate, boolean release) {
        if (release && run == null) {
            return Result.ACCEPTED;
        }
        long now = System.nanoTime();
        if (failedAt != 0 && now - failedAt < TimeUnit.SECONDS.toNanos(5)) {
            return Result.RENDER_FAILED;
        }
        if (!service.enabled() || track != current || userData != data || packets == null ||
            packets.newest < MIN_HISTORY_FRAMES || now - lastFrame >= CONTROL_TIMEOUT) {
            return Result.PLAYBACK_UNAVAILABLE;
        }
        Run requested = run;
        if (requested == null) {
            requested = new Run();
            Run newRun = requested;
            if (!service.start(newRun, () -> render(newRun))) {
                return Result.BUSY;
            }
            run = requested;
        }
        requested.rate = rate;
        requested.released = release;
        requested.lastCommand = now;
        notifyAll();
        return Result.ACCEPTED;
    }

    synchronized void reset() {
        if (packets != null) {
            service.recycle(packets);
            packets = null;
        }
        if (run != null) {
            run = null;
            notifyAll();
        }
        track = null;
        userData = null;
    }

    private void render(Run active) {
        try (var pcm = new VocardScratchPcm()) {
            Packets input = new Packets();
            while (true) {
                long previous = input.newest;
                double rate;
                boolean release;
                synchronized (this) {
                    while (run == active && service.enabled() && packets.newest == previous) {
                        long remaining = CONTROL_TIMEOUT - (System.nanoTime() - lastFrame);
                        if (remaining <= 0) {
                            return;
                        }
                        TimeUnit.NANOSECONDS.timedWait(this, remaining);
                    }
                    if (run != active || !service.enabled()) {
                        return;
                    }
                    rate = active.rate;
                    release = active.released || System.nanoTime() - active.lastCommand >= CONTROL_TIMEOUT;
                    packets.copyAfter(previous, input);
                }
                long first = Math.max(previous + 1, input.newest - HISTORY_FRAMES + 1);
                for (long sequence = first; sequence <= input.newest; sequence++) {
                    int slot = Packets.slot(sequence);
                    pcm.decode(sequence, input.data, slot * MAX_PACKET_BYTES, input.sizes[slot]);
                }
                byte[] output = pcm.render(rate, release);
                synchronized (this) {
                    if (run != active || !service.enabled()) {
                        return;
                    }
                    if (output == null) {
                        // A fresh gesture may have arrived while the release block was being rendered.
                        if (!active.released && System.nanoTime() - active.lastCommand < CONTROL_TIMEOUT) {
                            continue;
                        }
                        run = null;
                        return;
                    }
                    active.outputSequence = input.newest + 1;
                    active.output = output;
                }
            }
        } catch (InterruptedException stopped) {
            Thread.currentThread().interrupt();
        } catch (RuntimeException | LinkageError error) {
            synchronized (this) {
                failureReference = UUID.randomUUID().toString().replace("-", "");
                failedAt = System.nanoTime();
            }
            LOG.warn("DJ_SCRATCH_RENDER_FAILED id={} component=lavalink stage=audio reason={}",
                failureReference, error.getClass().getSimpleName());
        } finally {
            synchronized (this) {
                if (run == active) {
                    run = null;
                }
                service.owner.compareAndSet(active, null);
            }
        }
    }
}
