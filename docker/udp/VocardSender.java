package vocard.udp;

import java.io.IOException;
import java.io.InputStream;
import java.lang.ref.Cleaner;
import java.net.InetSocketAddress;
import java.nio.ByteBuffer;
import java.util.UUID;
import vocard.telemetry.AudioTelemetry;
import java.util.concurrent.ArrayBlockingQueue;
import java.util.concurrent.Semaphore;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicBoolean;
import moe.kyokobot.koe.poller.udpqueue.QueueManagerPool;
import moe.kyokobot.koe.poller.udpqueue.QueueManagerPool.UdpQueueWrapper;

/**
 * Moves the existing packet budget outside the JVM. The poller never waits for a pipe
 * write. A slot stays occupied across Java, the pipe and the pacer until sendto returns.
 * The original Koe wrapper remains available if the child cannot run.
 */
public final class VocardSender extends UdpQueueWrapper {
    private static final String BINARY = "/opt/Lavalink/vocard-udp";
    private static final Cleaner CLEANER = Cleaner.create();
    private static final Semaphore CHILDREN = new Semaphore(8);
    private static final long TIMEOUT = TimeUnit.SECONDS.toNanos(2);
    private final UdpQueueWrapper original;
    private final int limit;
    private boolean retired;
    private final Link link;
    private final InputStream replies;
    private final byte[] acks;
    private long progress = System.nanoTime();
    private int pending;
    private int failures;
    private boolean ready;
    private boolean fallback;

    public static UdpQueueWrapper begin(UdpQueueWrapper original) {
        return original instanceof VocardSender ? original : open(original, BINARY);
    }

    public static UdpQueueWrapper end(UdpQueueWrapper manager) {
        if (!(manager instanceof VocardSender sender)) return manager;
        synchronized (sender) {
            sender.retired = true;
            sender.link.close();
            return sender.original;
        }
    }

    public static UdpQueueWrapper next(QueueManagerPool pool) {
        return begin(pool.getNextWrapper());
    }

    public static UdpQueueWrapper replace(QueueManagerPool pool, UdpQueueWrapper previous) {
        end(previous);
        return next(pool);
    }

    static UdpQueueWrapper open(UdpQueueWrapper original, String path) {
        int limit = original.getRemainingCapacity();
        if (limit < 1 || limit > 100 || Boolean.getBoolean("vocard.udp.legacy")) return original;
        if (!CHILDREN.tryAcquire()) {
            warn("LIMIT");
            return original;
        }
        Process process = null;
        try {
            var builder = new ProcessBuilder(path);
            builder.environment().clear();
            process = builder.start();
            process.onExit().thenRun(CHILDREN::release);
            return new VocardSender(original, limit, process);
        } catch (IOException | RuntimeException error) {
            if (process == null) CHILDREN.release();
            else process.toHandle().destroyForcibly();
            warn("START");
            return original;
        }
    }

    private static void warn(String reason) {
        AudioTelemetry.pacerStatus(0, 0, true);
        System.err.printf("%s AUDIO_UDP_%s id=%s version=%s component=udp stage=pacer "
            + "Using the built-in Koe queue. Check the audio report and the container log.%n",
            java.time.Instant.now(), reason, UUID.randomUUID(), System.getenv().getOrDefault("VOCARD_RELEASE", "dev"));
    }

    private VocardSender(UdpQueueWrapper original, int limit, Process process) {
        super(original.getManager(), original.getQueueKey());
        this.original = original;
        this.limit = limit;
        this.link = new Link(process, limit);
        this.replies = process.getInputStream();
        this.acks = new byte[limit + 1];
        CLEANER.register(this, link::close);
        var writer = new Thread(link, "VocardPacerPipe");
        writer.setDaemon(true);
        writer.start();
    }

    private void fail(String reason) {
        // Do not replay ambiguous packets. Their RTP sequence may already be on the wire.
        fallback = true;
        link.close();
        warn(reason);
    }

    private int fallbackCapacity() {
        // SIGKILL is asynchronous. Let the next tick retry instead of blocking the poller.
        return link.process.isAlive() ? 0 : super.getRemainingCapacity();
    }

    // One consumer (Koe poller). available() avoids waiting for a future send.
    @Override public synchronized int getRemainingCapacity() {
        if (retired) return 0;
        if (fallback) return fallbackCapacity();
        try {
            if (link.closed.get() || !link.process.isAlive()) throw new IOException();
            int available = replies.available();
            if (available > 0) {
                int count = replies.read(acks, 0, Math.min(available, acks.length));
                if (count < 1) throw new IOException();
                for (int i = 0; i < count; i++) {
                    if (!ready) {
                        if (acks[i] != 0x7f) throw new IOException();
                        ready = true;
                    } else {
                        if (pending == 0 || (acks[i] != 0 && acks[i] != 1)) throw new IOException();
                        pending--;
                        AudioTelemetry.pacerStatus(acks[i], 1 - acks[i], false);
                        failures = acks[i] == 1 ? 0 : failures + 1;
                        if (failures >= 3) {
                            fail("SEND");
                            return fallbackCapacity();
                        }
                    }
                }
                progress = System.nanoTime();
            }
            long timeout = ready ? TimeUnit.MILLISECONDS.toNanos(600) : TIMEOUT;
            if ((!ready || pending > 0) && System.nanoTime() - progress > timeout) {
                fail("TIMEOUT");
                return fallbackCapacity();
            }
            if (ready) AudioTelemetry.observePacerDepth(pending);
            return ready ? limit - pending : 0;
        } catch (IOException error) {
            fail("PIPE");
            return fallbackCapacity();
        }
    }

    @Override public synchronized boolean queuePacket(ByteBuffer packet, InetSocketAddress destination) {
        if (retired) return false;
        if (fallback) return !link.process.isAlive() && super.queuePacket(packet, destination);
        // Koe may queue the first packet of a replacement before the first capacity poll.
        // The bounded writer can already accept it while the ready byte is in transit.
        if (pending >= limit || !packet.hasRemaining() || packet.remaining() > 4096
                || destination.isUnresolved() || destination.getPort() == 0) return false;
        byte[] address = destination.getAddress().getAddress();
        // Copy before Netty releases the encrypted buffer. Preserve position and limit.
        ByteBuffer frame = ByteBuffer.allocate(21 + packet.remaining());
        frame.put((byte)(address.length == 4 ? 4 : 6)).putShort((short)destination.getPort())
             .putShort((short)packet.remaining()).put(address);
        frame.position(21).put(packet.duplicate());
        if (link.closed.get() || !link.outbound.offer(frame.array())) {
            fail("PIPE");
            return !link.process.isAlive() && super.queuePacket(packet, destination);
        }
        if (pending++ == 0) progress = System.nanoTime();
        return true;
    }

    // No strong reference from the writer or Cleaner back to the wrapper.
    private static final class Link implements Runnable {
        final Process process;
        final ArrayBlockingQueue<byte[]> outbound;
        final AtomicBoolean closed = new AtomicBoolean();

        Link(Process process, int limit) {
            this.process = process;
            outbound = new ArrayBlockingQueue<>(limit);
        }

        void close() {
            if (closed.compareAndSet(false, true) && process.isAlive()) {
                process.toHandle().destroyForcibly();
            }
        }

        public void run() {
            try (var pipe = process.getOutputStream()) {
                while (!closed.get() && process.isAlive()) {
                    byte[] data = outbound.poll(1, TimeUnit.SECONDS);
                    if (data == null) continue;
                    pipe.write(data);
                    pipe.flush();
                }
            } catch (InterruptedException stopped) {
                Thread.currentThread().interrupt();
            } catch (IOException brokenPipe) {
                // Next poll logs the incident and switches back to Koe.
            } finally {
                close();
            }
        }
    }
}
