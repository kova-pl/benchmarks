#ifndef __APPLE__
#define _POSIX_C_SOURCE 200809L
#endif
#include "meter.h"
#include <inttypes.h>
#include <stdio.h>
#include <sys/socket.h>
#include <stdlib.h>
#include <time.h>
#include <unistd.h>
#ifdef __APPLE__
#include <mach/mach.h>
#endif

static const char *names[] = {"burst-rss-decay", "larson-churn", "rptest-mixed", "xmalloc-handoff"};
static const char *phases[] = {"warm", "spike", "post", "ring", "retained", "handoff"};
static int64_t samples[65536], rss[6], start, wall;
static int count, kernel;
static struct {
    int64_t elapsed, quantiles[4];
    int requests;
} stats[4];

int64_t bench_now(void) {
    struct timespec t;
#ifdef __APPLE__
    if (clock_gettime(CLOCK_MONOTONIC_RAW, &t)) abort();
#else
    if (clock_gettime(CLOCK_MONOTONIC, &t)) abort();
#endif
    return t.tv_sec * INT64_C(1000000000) + t.tv_nsec;
}

static int64_t current_rss(void) {
#ifdef __APPLE__
    mach_task_basic_info_data_t info;
    mach_msg_type_number_t size = MACH_TASK_BASIC_INFO_COUNT;
    if (task_info(mach_task_self(), MACH_TASK_BASIC_INFO, (task_info_t)&info, &size) == KERN_SUCCESS)
        return info.resident_size / 1024;
#elif defined(__linux__)
    FILE *f = fopen("/proc/self/statm", "r");
    if (f) {
        long pages;
        int ok = fscanf(f, "%*d %ld", &pages);
        fclose(f);
        if (ok == 1) return pages * sysconf(_SC_PAGESIZE) / 1024;
    }
#endif
    return -1;
}

void bench_phase(int64_t index) {
    rss[index] = current_rss();
    // Only pause at a phase boundary if the native RSS query failed.
    if (rss[index] <= 0 && getenv("T1F_RSS_FD")) {
        int fd = atoi(getenv("T1F_RSS_FD"));
        int64_t value;
        if (send(fd, "?", 1, 0) == 1 &&
            recv(fd, &value, sizeof(value), MSG_WAITALL) == sizeof(value))
            rss[index] = value;
    }
    fprintf(stderr, "PHASE %s %" PRId64 "\n", phases[index], rss[index]);
}

void bench_begin(void) {
    count = 0;
    start = bench_now();
}

void bench_sample(int64_t ns) {
    if (count >= 65536 || ns < 0) abort();
    samples[count++] = ns;
}

static int compare(const void *a, const void *b) {
    int64_t x = *(const int64_t *)a, y = *(const int64_t *)b;
    return (x > y) - (x < y);
}

void bench_end(void) {
    if (!count || kernel >= 4) abort();
    stats[kernel].elapsed = bench_now() - start;
    wall += stats[kernel].elapsed;
    stats[kernel].requests = count;
    qsort(samples, count, sizeof(*samples), compare);
    const int ranks[] = {500, 950, 990, 999};
    for (int j = 0; j < 4; j++)
        stats[kernel].quantiles[j] = samples[(count * ranks[j] - 1) / 1000];
    kernel++;
}

static void percentiles(int k) {
    int64_t *q = stats[k].quantiles;
    printf("\"p50_ns\":%" PRId64 ",\"p95_ns\":%" PRId64 ",\"p99_ns\":%" PRId64
           ",\"p999_ns\":%" PRId64, q[0], q[1], q[2], q[3]);
}

static int64_t retained[3];
void bench_retained(int64_t index, int64_t bytes) {
    retained[index] = bytes;
}

void bench_report(uint64_t checksum) {
    if (kernel != 4) abort();
    printf("METRICS {\"wall_ns\":%" PRId64 ",", wall);
    if (retained[0])
        printf("\"arena_retained_bytes\":[%" PRId64 ",%" PRId64 ",%" PRId64 "],",
               retained[0], retained[1], retained[2]);
    percentiles(0);
    printf(",\"baseline_rss_kib\":%" PRId64 ",\"peak_rss_kib\":%" PRId64
           ",\"post_burst_rss_kib\":%" PRId64 ",\"steady_rss_kib\":%" PRId64
           ",\"decay_ratio\":", rss[0], rss[1], rss[2], rss[2]);
    if (rss[1] > rss[0] && rss[0] >= 0 && rss[2] >= 0)
        printf("%.9g", (double)(rss[1] - rss[2]) / (rss[1] - rss[0]));
    else printf("null");
    printf(",\"kernels\":{");
    for (int k = 0; k < 4; k++) {
        printf("%s\"%s\":{\"wall_ns\":%" PRId64 ",\"requests\":%d,\"rss_kib\":%" PRId64 ",",
               k ? "," : "", names[k], stats[k].elapsed, stats[k].requests, rss[k + 2]);
        percentiles(k);
        printf("}");
    }
    printf("}}\n%" PRIu64 "\n", checksum);
    fflush(stdout);
}

// Separate translation unit keeps payload copies observable to native optimizers.
uint64_t bench_read(uint64_t hash, const unsigned char *data, int64_t len) {
    return bench_fold(hash, len + data[0] + data[len - 1]);
}

uint64_t bench_fold(uint64_t hash, int64_t value) {
    return (hash ^ (uint64_t)value) * UINT64_C(1000003);
}
