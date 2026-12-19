#include "../meter.h"
#include <stdlib.h>
#include <string.h>

typedef struct {
    unsigned char *data;
    int64_t len;
} Buffer;

static unsigned char source[8388864];

static Buffer copy(int64_t i, int64_t len) {
    unsigned char *data = malloc(len);
    if (!data) abort();
    memcpy(data, source + i % 256, len);
    return (Buffer){data, len};
}

static Buffer node(int64_t i) {
    return copy(i, 64 + i * 48271 % 4033);
}

static uint64_t fold(uint64_t h, Buffer b) {
    return bench_read(h, b.data, b.len);
}

static uint64_t consume(uint64_t h, Buffer *items, int64_t count) {
    for (int64_t j = 0; j < count; j++) {
        h = fold(h, items[j]);
        free(items[j].data);
    }
    free(items);
    return h;
}

static Buffer *batch(int64_t count) {
    Buffer *items = malloc(count * sizeof(*items));
    if (!items) abort();
    return items;
}

static Buffer *produce(int64_t base) {
    Buffer *items = batch(32);
    for (int j = 0; j < 32; j++) items[j] = node(base + j);
    return items;
}

int main(int argc, char **argv) {
    int64_t n = 4096;
    if (argc != 1) {
        if (argc != 3 || strcmp(argv[1], "--scale")) return 2;
        if (!strcmp(argv[2], "small")) n = 256;
        else if (strcmp(argv[2], "default")) return 2;
    }
    for (size_t i = 0; i < sizeof(source); i++) source[i] = (unsigned char)i;
    uint64_t h = 17;
    int64_t b = n / 32;
    bench_begin();
    for (int64_t i = 0; i < 4 * n + b; i++) {
        int64_t t = bench_now();
        int64_t len = i >= n && i < n + b ? 4194304 + i * 48271 % 4194305
                                           : 8192 + i * 48271 % 24577;
        Buffer tmp = copy(i, len);
        h = fold(h, tmp);
        free(tmp.data);
        bench_sample(bench_now() - t);
        if (i + 1 == n) bench_phase(0);
        if (i + 1 == n + b) bench_phase(1);
    }
    bench_phase(2);
    bench_end();

    bench_begin();
    Buffer *ring = batch(n);
    for (int64_t i = 0; i < n; i++) ring[i] = node(i);
    int64_t state = 17;
    for (int64_t i = n; i < 17 * n; i++) {
        int64_t t = bench_now();
        state = (state * 1103515245 + 12345) & 0x3fffffff;
        int64_t slot = (state >> 12) % n;
        Buffer next = node(i);
        free(ring[slot].data);
        ring[slot] = next;
        h = fold(fold(h, next), ring[(slot + 1) % n]);
        bench_sample(bench_now() - t);
    }
    bench_phase(3);
    h = consume(h, ring, n);
    bench_end();

    bench_begin();
    Buffer *kept = batch(n);
    for (int64_t i = 0; i < n; i++) {
        int64_t t = bench_now();
        kept[i] = node(10 * i);
        for (int j = 1; j < 10; j++) {
            Buffer tmp = node(10 * i + j);
            h = fold(h, tmp);
            free(tmp.data);
        }
        bench_sample(bench_now() - t);
    }
    bench_phase(4);
    h = consume(h, kept, n);
    bench_end();

    bench_begin();
    for (int64_t i = 0; i < n; i++) {
        int64_t t = bench_now();
        h = consume(h, produce(32 * i), 32);
        bench_sample(bench_now() - t);
    }
    bench_phase(5);
    bench_end();
    bench_report(h);
}
