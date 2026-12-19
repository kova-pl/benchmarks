"""Allocation-free reference model for the four payload traces."""
import argparse

MASK = (1 << 64) - 1
KERNELS = ("burst-rss-decay", "larson-churn", "rptest-mixed", "xmalloc-handoff")


def checksum(scale):
    n = {"small": 256, "default": 4096}[scale]
    h = 17

    def consume(i, size):
        # Source byte j is j modulo 256. Each payload starts at offset i % 256.
        nonlocal h
        value = size + (i & 255) + ((i + size - 1) & 255)
        h = ((h ^ value) * 1000003) & MASK

    def node(i):
        return i, 64 + (i * 48271 % 4033)

    b = n // 32
    for i in range(4 * n + b):
        size = (4194304 + i * 48271 % 4194305 if n <= i < n + b
                else 8192 + i * 48271 % 24577)
        consume(i, size)

    ring = [node(i) for i in range(n)]
    state = 17
    for i in range(n, 17 * n):
        state = (state * 1103515245 + 12345) & 0x3fffffff
        slot = (state >> 12) % n
        ring[slot] = node(i)
        consume(*ring[slot])
        consume(*ring[(slot + 1) % n])
    for item in ring:
        consume(*item)

    for wave in range(n):
        for j in range(1, 10):
            consume(*node(10 * wave + j))
    for wave in range(n):
        consume(*node(10 * wave))

    for batch in range(n):
        for j in range(32):
            consume(*node(32 * batch + j))
    return h


def verify_negative_input():
    try:
        checksum("invalid-scale")
    except KeyError:
        return True
    return False


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--scale", choices=("small", "default"), default="default")
    print(checksum(parser.parse_args().scale))
