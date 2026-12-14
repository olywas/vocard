#define _GNU_SOURCE

#include <errno.h>
#include <fcntl.h>
#include <netinet/in.h>
#include <poll.h>
#include <stdbool.h>
#include <stdint.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/syscall.h>
#include <time.h>
#include <unistd.h>

enum {
    HEADER_SIZE = 21,
    MAX_PAYLOAD = 4096,
    QUEUE_CAPACITY = 32,
    FRAME_INTERVAL_NS = 20000000,
    STARTUP_RESERVE_NS = 30000000,
    MAX_PHASE_CORRECTION_NS = 2000000
};

struct frame {
    uint8_t bytes[HEADER_SIZE + MAX_PAYLOAD];
    size_t payload_size;
};

struct queue {
    struct frame frames[QUEUE_CAPACITY];
    size_t head;
    size_t count;
    size_t received;
};

static int64_t monotonic_ns(void)
{
    struct timespec time;

    if (clock_gettime(CLOCK_MONOTONIC, &time) != 0) {
        return -1;
    }
    return (int64_t)time.tv_sec * 1000000000 + time.tv_nsec;
}

static bool nonblocking(int fd)
{
    int flags = fcntl(fd, F_GETFL);
    return flags >= 0 && fcntl(fd, F_SETFL, flags | O_NONBLOCK) == 0;
}

static bool write_status(uint8_t status)
{
    ssize_t written;
    do {
        written = write(STDOUT_FILENO, &status, sizeof(status));
    } while (written < 0 && errno == EINTR);

    // With at most 100 records in flight, their status bytes fit in the pipe.
    return written == sizeof(status);
}

static bool valid_header(struct frame *frame)
{
    const uint8_t *header = frame->bytes;
    const uint8_t ipv4_padding[12] = {0};

    frame->payload_size = ((size_t)header[3] << 8) | header[4];
    return frame->payload_size > 0 && frame->payload_size <= MAX_PAYLOAD
        && (header[0] == 6
            || (header[0] == 4 && memcmp(header + 9, ipv4_padding, sizeof(ipv4_padding)) == 0));
}

static bool read_input(struct queue *queue)
{
    struct frame *frame = &queue->frames[(queue->head + queue->count) % QUEUE_CAPACITY];
    size_t size = HEADER_SIZE;
    if (queue->received >= HEADER_SIZE) {
        size += frame->payload_size;
    }
    ssize_t received = read(STDIN_FILENO, frame->bytes + queue->received, size - queue->received);
    if (received <= 0) {
        return received < 0 && (errno == EINTR || errno == EAGAIN || errno == EWOULDBLOCK);
    }

    queue->received += (size_t)received;
    if (queue->received == HEADER_SIZE && !valid_header(frame)) {
        return false;
    }
    if (queue->received >= HEADER_SIZE && queue->received == HEADER_SIZE + frame->payload_size) {
        queue->count++;
        queue->received = 0;
    }
    return true;
}

static bool send_frame(const struct frame *frame, int udp4, int udp6)
{
    const uint8_t *header = frame->bytes;
    struct sockaddr_in ipv4 = {.sin_family = AF_INET};
    struct sockaddr_in6 ipv6 = {.sin6_family = AF_INET6};
    const struct sockaddr *destination;
    socklen_t address_size;
    int fd;

    if (header[0] == 4) {
        memcpy(&ipv4.sin_port, header + 1, sizeof(ipv4.sin_port));
        memcpy(&ipv4.sin_addr, header + 5, sizeof(ipv4.sin_addr));
        destination = (const struct sockaddr *)&ipv4;
        address_size = sizeof(ipv4);
        fd = udp4;
    } else {
        memcpy(&ipv6.sin6_port, header + 1, sizeof(ipv6.sin6_port));
        memcpy(&ipv6.sin6_addr, header + 5, sizeof(ipv6.sin6_addr));
        destination = (const struct sockaddr *)&ipv6;
        address_size = sizeof(ipv6);
        fd = udp6;
    }
    if (fd < 0) {
        return false;
    }

    bool waited_for_socket = false;
    for (int attempt = 0; attempt < 4; attempt++) {
        ssize_t sent = sendto(fd, frame->bytes + HEADER_SIZE, frame->payload_size,
                              MSG_DONTWAIT, destination, address_size);
        if (sent >= 0) {
            return (size_t)sent == frame->payload_size;
        }
        if (errno == EINTR) {
            continue;
        }
        if (waited_for_socket || (errno != EAGAIN && errno != EWOULDBLOCK)) {
            return false;
        }

        struct pollfd writable = {.fd = fd, .events = POLLOUT};
        const struct timespec wait = {.tv_nsec = 500000};
        waited_for_socket = true;
        if (ppoll(&writable, 1, &wait, NULL) <= 0 || !(writable.revents & POLLOUT)) {
            return false;
        }
    }
    return false;
}

static int pace(int udp4, int udp6, int parent_fd)
{
    struct queue queue = {0};
    int64_t next_send = 0;

    for (;;) {
        struct timespec timeout = {0};
        const struct timespec *wait = NULL;
        if (queue.count > 0) {
            int64_t now = monotonic_ns();
            if (now < 0) {
                return 1;
            }
            if (next_send == 0) {
                // Buffer startup jitter once, without adding latency after later idle periods.
                next_send = now + STARTUP_RESERVE_NS;
            }
            if (next_send > now) {
                int64_t remaining = next_send - now;
                timeout.tv_sec = remaining / 1000000000;
                timeout.tv_nsec = remaining % 1000000000;
            }
            wait = &timeout;
        }

        struct pollfd watched[] = {
            {.fd = STDIN_FILENO, .events = queue.count < QUEUE_CAPACITY ? POLLIN : 0},
            {.fd = STDOUT_FILENO},
            {.fd = parent_fd, .events = POLLIN}
        };
        if (ppoll(watched, sizeof(watched) / sizeof(watched[0]), wait, NULL) < 0) {
            if (errno == EINTR) {
                continue;
            }
            return 1;
        }
        if (watched[1].revents || watched[2].revents) {
            return 0;
        }
        if (watched[0].revents & (POLLERR | POLLNVAL)) {
            return 1;
        }
        if (watched[0].revents & POLLHUP) {
            // Closing the pipe cancels queued audio, including during transition to another stream.
            return queue.received != 0 && !(watched[0].revents & POLLIN);
        }

        if (queue.count > 0) {
            int64_t now = monotonic_ns();
            if (now < 0) {
                return 1;
            }
            if (now >= next_send) {
                bool sent = send_frame(&queue.frames[queue.head], udp4, udp6);
                int64_t completed = monotonic_ns();
                if (completed < 0 || !write_status(sent ? 1 : 0)) {
                    return 1;
                }
                queue.head = (queue.head + 1) % QUEUE_CAPACITY;
                queue.count--;

                // Preserve the phase through normal jitter. Rebase after idle,
                // a late wake-up or a slow send to avoid compressing the next gap.
                if (completed - next_send > MAX_PHASE_CORRECTION_NS) {
                    next_send = completed;
                }
                next_send += FRAME_INTERVAL_NS;
            }
        }

        // Do at most one short, nonblocking read before checking the deadline again.
        if ((watched[0].revents & POLLIN) && !read_input(&queue)) {
            return 1;
        }
    }
}

int main(int argc, char **argv)
{
    (void)argv;
    if (argc != 1 || !nonblocking(STDIN_FILENO) || !nonblocking(STDOUT_FILENO)) {
        return 1;
    }

    pid_t parent = getppid();
    // A pidfd tracks the whole JVM even when the thread that launched us exits.
    // On kernels without pidfd support, closed pipes still detect JVM teardown.
    int parent_fd = (int)syscall(SYS_pidfd_open, parent, 0);
    if (getppid() != parent || (parent_fd < 0 && errno == ESRCH)) {
        return 0;
    }
    int udp4 = socket(AF_INET, SOCK_DGRAM | SOCK_CLOEXEC, 0);
    int udp6 = socket(AF_INET6, SOCK_DGRAM | SOCK_CLOEXEC, 0);
    if ((udp4 < 0 && udp6 < 0) || !write_status(0x7f)) {
        return 1;
    }

    // Process exit closes the two sockets, the parent descriptor and both pipes.
    return pace(udp4, udp6, parent_fd);
}
