#include <stdint.h>

int64_t bench_now(void);
void bench_begin(void);
void bench_sample(int64_t ns);
void bench_phase(int64_t index);
void bench_end(void);
void bench_report(uint64_t checksum);
uint64_t bench_read(uint64_t hash, const unsigned char *data, int64_t len);
