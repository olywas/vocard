package vocard.udp;

import java.net.DatagramPacket;
import java.net.DatagramSocket;
import java.net.InetAddress;
import java.net.InetSocketAddress;
import java.nio.ByteBuffer;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.Arrays;
import java.util.List;
import java.util.concurrent.TimeUnit;
import moe.kyokobot.koe.poller.udpqueue.QueueManagerPool;
import moe.kyokobot.koe.poller.udpqueue.QueueManagerPool.UdpQueueWrapper;

public final class SenderCheck {
    private static final String PACER = "/opt/Lavalink/vocard-udp";
    private static final String LEGACY = "vocard.udp.legacy";
    private static final int CAPACITY = 30;
    private static final int PAYLOAD_SIZE = 4096;

    public static void main(String[] args) throws Exception {
        var pool = new QueueManagerPool(1, CAPACITY * 20);
        try (var receiver = new DatagramSocket(0, InetAddress.getLoopbackAddress())) {
            receiver.setSoTimeout(2000);
            receiver.setReceiveBufferSize(1024 * 1024);
            var destination = (InetSocketAddress) receiver.getLocalSocketAddress();
            missingExecutable(pool, receiver, destination);
            disabledPacer(pool, receiver, destination);
            nativePacerAndFallback(pool, receiver, destination);
            reconnect(pool);
            stalledSender(pool, receiver, destination);
        } finally {
            pool.close();
        }
        System.out.println("SenderCheck passed: startup and disabled fallback, 30 UDP frames, child exit fallback");
    }

    private static void missingExecutable(QueueManagerPool pool, DatagramSocket receiver,
                                          InetSocketAddress destination) throws Exception {
        var original = pool.getNextWrapper();
        var directory = Files.createTempDirectory("vocard-sender-check");
        try {
            var sender = VocardSender.open(original, directory.resolve("missing-vocard-udp").toString());
            check(sender == original, "a missing executable did not return the original Koe queue");
            sendPacket(sender, receiver, destination, (byte) 0x11);
        } finally {
            Files.delete(directory);
        }
    }

    private static void disabledPacer(QueueManagerPool pool, DatagramSocket receiver,
                                      InetSocketAddress destination) throws Exception {
        var original = pool.getNextWrapper();
        var oldValue = System.getProperty(LEGACY);
        System.setProperty(LEGACY, "true");
        try {
            var before = pacerChildren();
            var sender = VocardSender.open(original, PACER);
            check(sender == original, "disabling the pacer did not return the original Koe queue");
            check(pacerChildren().equals(before), "disabling the pacer spawned a child");
            sendPacket(sender, receiver, destination, (byte) 0x22);
        } finally {
            if (oldValue == null) {
                System.clearProperty(LEGACY);
            } else {
                System.setProperty(LEGACY, oldValue);
            }
        }
    }

    private static void nativePacerAndFallback(QueueManagerPool pool, DatagramSocket receiver,
                                                InetSocketAddress destination) throws Exception {
        var before = pacerChildren();
        var sender = VocardSender.next(pool);
        check(sender instanceof VocardSender, "next(pool) did not select the external pacer");
        waitForCapacity(sender, CAPACITY);
        var firstChild = pacerChildren().stream().filter(child -> !before.contains(child)).findFirst().orElseThrow();
        sender = VocardSender.replace(pool, sender);
        check(sender instanceof VocardSender, "endpoint switch did not start a new pacer");
        // On endpoint changes Koe queues the current frame before its next capacity poll.
        sendPacket(sender, receiver, destination, (byte) 0x40);
        firstChild.onExit().get(2, TimeUnit.SECONDS);
        waitForCapacity(sender, CAPACITY);
        var started = pacerChildren().stream().filter(child -> !before.contains(child)).toList();
        check(started.size() == 1, "expected exactly one new child with the pacer executable");

        var child = started.get(0);
        try {
            fillBudget(sender, destination);
            for (int index = 0; index < CAPACITY; index++) {
                check(Arrays.equals(receive(receiver), payload(index)), "UDP payload or order changed at " + index);
            }
            waitForCapacity(sender, CAPACITY);

            stopOwnedChild(child);
            waitForCapacity(sender, CAPACITY);
            sendPacket(sender, receiver, destination, (byte) 0x33);
            check(pacerChildren().stream().noneMatch(candidate -> !before.contains(candidate)),
                "runtime fallback started another pacer");
        } finally {
            if (child.isAlive()) {
                stopOwnedChild(child);
            }
        }
    }

    private static void reconnect(QueueManagerPool pool) throws Exception {
        var original = pool.getNextWrapper();
        var before = pacerChildren();
        for (int i = 0; i < 10; i++) {
            var sender = VocardSender.begin(original);
            check(sender instanceof VocardSender, "pacer slot leaked at reconnect " + i);
            waitForCapacity(sender, CAPACITY);
            var child = pacerChildren().stream().filter(p -> !before.contains(p)).findFirst().orElseThrow();
            check(VocardSender.end(sender) == original, "disconnect must restore the native wrapper");
            child.onExit().get(2, TimeUnit.SECONDS);
            check(sender.getRemainingCapacity() == 0, "retired sender can still be polled");
        }
    }

    private static void stalledSender(QueueManagerPool pool, DatagramSocket receiver,
                                      InetSocketAddress destination) throws Exception {
        var before = pacerChildren();
        var sender = VocardSender.next(pool);
        waitForCapacity(sender, CAPACITY);
        var child = pacerChildren().stream().filter(p -> !before.contains(p)).findFirst().orElseThrow();
        try {
            check(new ProcessBuilder("kill", "-STOP", Long.toString(child.pid())).start().waitFor() == 0,
                "cannot pause test sender");
            fillBudget(sender, destination);
            long started = System.nanoTime();
            waitForCapacity(sender, CAPACITY);
            check(!child.isAlive(), "two senders active during fallback");
            check(System.nanoTime() - started < TimeUnit.MILLISECONDS.toNanos(1200), "late fallback");
            sendPacket(sender, receiver, destination, (byte) 0x59);
        } finally {
            if (child.isAlive()) stopOwnedChild(child);
        }
    }

    private static void fillBudget(UdpQueueWrapper sender, InetSocketAddress destination) {
        // Keep ACK collection on the next poll, as in the Koe poller.
        var packet = ByteBuffer.allocateDirect(PAYLOAD_SIZE + 2);
        for (int index = 0; index < CAPACITY; index++) {
            packet.clear().put((byte) 0x45).put(payload(index)).put((byte) 0x67);
            packet.position(1).limit(PAYLOAD_SIZE + 1);
            check(sender.queuePacket(packet, destination), "packet rejected before budget at " + index);
            check(packet.position() == 1 && packet.limit() == PAYLOAD_SIZE + 1,
                "queueing changed the source buffer slice at " + index);
            // Reuse the same direct buffer before the pipe writer can consume every frame.
            packet.put(1, (byte) 0x7f);
        }
        check(!sender.queuePacket(packet, destination), "packet accepted beyond the 30-frame budget");
    }

    private static byte[] payload(int index) {
        var data = new byte[PAYLOAD_SIZE];
        data[0] = (byte) index;
        data[data.length - 1] = (byte) ~index;
        return data;
    }

    private static void sendPacket(UdpQueueWrapper sender, DatagramSocket receiver,
                                         InetSocketAddress destination, byte value) throws Exception {
        var data = new byte[] {(byte) 0x80, value, (byte) 0xff};
        var packet = ByteBuffer.allocateDirect(data.length);
        packet.put(data).flip();
        check(sender.queuePacket(packet, destination), "the selected queue rejected the test packet");
        check(Arrays.equals(receive(receiver), data), "the test packet did not arrive intact");
    }

    private static byte[] receive(DatagramSocket receiver) throws Exception {
        var packet = new DatagramPacket(new byte[PAYLOAD_SIZE + 1], PAYLOAD_SIZE + 1);
        receiver.receive(packet);
        return Arrays.copyOf(packet.getData(), packet.getLength());
    }

    private static void waitForCapacity(UdpQueueWrapper sender, int expected) throws InterruptedException {
        long deadline = System.nanoTime() + TimeUnit.SECONDS.toNanos(3);
        int actual;
        while ((actual = sender.getRemainingCapacity()) != expected && System.nanoTime() < deadline) {
            Thread.sleep(2);
        }
        check(actual == expected, "expected capacity " + expected + ", got " + actual);
    }

    private static List<ProcessHandle> pacerChildren() {
        try (var children = ProcessHandle.current().children()) {
            return children.filter(child -> child.info().command().filter(PACER::equals).isPresent()).toList();
        }
    }

    private static void stopOwnedChild(ProcessHandle child) throws Exception {
        check(pacerChildren().contains(child), "refusing to stop a process outside this test's pacer children");
        check(child.destroyForcibly(), "could not stop this test's pacer child");
        child.onExit().get(2, TimeUnit.SECONDS);
    }

    private static void check(boolean passed, String message) {
        if (!passed) {
            throw new AssertionError(message);
        }
    }
}
