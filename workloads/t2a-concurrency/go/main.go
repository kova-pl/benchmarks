package main

import (
	"fmt"
	"os"
	"runtime"
	"strconv"
	"sync"
	"time"
)

type checksum struct {
	count, sum, xor uint64
}

func (s *checksum) add(value uint64) {
	s.count++
	s.sum += value
	s.xor ^= value
}

func (s *checksum) merge(other checksum) {
	s.count += other.count
	s.sum += other.sum
	s.xor ^= other.xor
}

func mix(value uint64) uint64 {
	value += 0x9E3779B97F4A7C15
	value = (value ^ (value >> 30)) * 0xBF58476D1CE4E5B9
	value = (value ^ (value >> 27)) * 0x94D049BB133111EB
	return value ^ (value >> 31)
}

func fanOut(tasks int64) checksum {
	start := make(chan struct{})
	results := make(chan uint64, tasks)
	var wave sync.WaitGroup
	wave.Add(int(tasks))
	for id := int64(0); id < tasks; id++ {
		go func(id int64) {
			defer wave.Done()
			<-start
			value := uint64(id)
			for round := 0; round < 4; round++ {
				value = mix(value)
			}
			results <- value
		}(id)
	}
	close(start)
	wave.Wait()
	close(results)

	var total checksum
	for value := range results {
		total.add(value)
	}
	return total
}

func pipeline(count, producers, consumers, capacity int64) checksum {
	messages := make(chan uint64, capacity)
	reports := make(chan checksum, consumers)
	var readers, writers sync.WaitGroup
	readers.Add(int(consumers))
	for i := int64(0); i < consumers; i++ {
		go func() {
			defer readers.Done()
			var local checksum
			for value := range messages {
				local.add(value)
			}
			reports <- local
		}()
	}
	writers.Add(int(producers))
	for id := int64(0); id < producers; id++ {
		go func(id int64) {
			defer writers.Done()
			for item := id; item < count; item += producers {
				messages <- mix(uint64(item))
			}
		}(id)
	}
	writers.Wait()
	close(messages)
	readers.Wait()
	close(reports)

	var total checksum
	for report := range reports {
		total.merge(report)
	}
	return total
}

func number(raw string, minimum int64) int64 {
	value, err := strconv.ParseInt(raw, 10, 32)
	if err != nil || value < minimum {
		fmt.Fprintln(os.Stderr, "invalid benchmark parameter:", raw)
		os.Exit(2)
	}
	return value
}

func main() {
	runtime.GOMAXPROCS(4)
	args := os.Args[1:]
	var total checksum
	start := time.Now()
	switch {
	case len(args) == 2 && args[0] == "fan-out":
		total = fanOut(number(args[1], 0))
	case len(args) == 5 && args[0] == "pipeline":
		total = pipeline(number(args[1], 0), number(args[2], 1), number(args[3], 1), number(args[4], 1))
	default:
		fmt.Fprintln(os.Stderr, "usage: fan-out TASKS | pipeline MESSAGES PRODUCERS CONSUMERS CAPACITY")
		os.Exit(2)
	}
	fmt.Printf("%d %d %d %d\n", total.count, total.sum, total.xor, time.Since(start).Nanoseconds())
	if os.Getenv("BENCH_T2A_RSS_HANDSHAKE") == "1" {
		var buffer [1]byte
		os.Stdin.Read(buffer[:])
	}
}
