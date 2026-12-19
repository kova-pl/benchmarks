package main

/*
#include "../meter.h"
static void finish(int64_t *samples, int count) {
    for (int i = 0; i < count; i++) bench_sample(samples[i]);
    bench_end();
}
*/
import "C"
import (
	"flag"
	"os"
	"time"
)

var source [8388864]byte

// Keep allocation and copying observable even for single-use scratch.
//
//go:noinline
func payload(i, size int) []byte {
	data := make([]byte, size)
	copy(data, source[i%256:])
	return data
}

func node(i int) []byte {
	return payload(i, 64+i*48271%4033)
}

func fold(h uint64, data []byte) uint64 {
	return (h ^ uint64(len(data)+int(data[0])+int(data[len(data)-1]))) * 1000003
}

func produce(base int) [][]byte {
	batch := make([][]byte, 32)
	for j := range batch {
		batch[j] = node(base + j)
	}
	return batch
}

func consume(h uint64, items [][]byte) uint64 {
	for _, data := range items {
		h = fold(h, data)
	}
	return h
}

func main() {
	scale := flag.String("scale", "default", "small or default")
	flag.Parse()
	n := 4096
	if *scale == "small" {
		n = 256
	} else if *scale != "default" {
		os.Exit(2)
	}
	if flag.NArg() != 0 {
		os.Exit(2)
	}
	for i := range source {
		source[i] = byte(i)
	}

	// Cross the cgo boundary once per histogram, outside request timings.
	samples := make([]C.int64_t, 16*n)
	finish := func(count int) { C.finish(&samples[0], C.int(count)) }
	h := uint64(17)
	b := n / 32
	C.bench_begin()
	for i := 0; i < 4*n+b; i++ {
		t := time.Now()
		size := 8192 + i*48271%24577
		if i >= n && i < n+b {
			size = 4194304 + i*48271%4194305
		}
		h = fold(h, payload(i, size))
		samples[i] = C.int64_t(time.Since(t).Nanoseconds())
		if i+1 == n {
			C.bench_phase(0)
		}
		if i+1 == n+b {
			C.bench_phase(1)
		}
	}
	C.bench_phase(2)
	finish(4*n + b)

	C.bench_begin()
	ring := make([][]byte, n)
	for i := range ring {
		ring[i] = node(i)
	}
	state := int64(17)
	for i := n; i < 17*n; i++ {
		t := time.Now()
		state = (state*1103515245 + 12345) & 0x3fffffff
		slot := int(state>>12) % n
		ring[slot] = node(i)
		h = fold(fold(h, ring[slot]), ring[(slot+1)%n])
		samples[i-n] = C.int64_t(time.Since(t).Nanoseconds())
	}
	C.bench_phase(3)
	h = consume(h, ring)
	finish(16 * n)

	C.bench_begin()
	kept := make([][]byte, n)
	for i := range kept {
		t := time.Now()
		kept[i] = node(10 * i)
		for j := 1; j < 10; j++ {
			h = fold(h, node(10*i+j))
		}
		samples[i] = C.int64_t(time.Since(t).Nanoseconds())
	}
	C.bench_phase(4)
	h = consume(h, kept)
	finish(n)

	C.bench_begin()
	for i := 0; i < n; i++ {
		t := time.Now()
		h = consume(h, produce(i*32))
		samples[i] = C.int64_t(time.Since(t).Nanoseconds())
	}
	C.bench_phase(5)
	finish(n)
	C.bench_report(C.uint64_t(h))
}
