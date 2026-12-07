package main

import (
	"encoding/json"
	"flag"
	"fmt"
	"os"
	"time"
)

const (
	seed = uint64(0x9E3779B97F4A7C15)
)

var sha256K = [64]uint32{
	0x428A2F98, 0x71374491, 0xB5C0FBCF, 0xE9B5DBA5,
	0x3956C25B, 0x59F111F1, 0x923F82A4, 0xAB1C5ED5,
	0xD807AA98, 0x12835B01, 0x243185BE, 0x550C7DC3,
	0x72BE5D74, 0x80DEB1FE, 0x9BDC06A7, 0xC19BF174,
	0xE49B69C1, 0xEFBE4786, 0x0FC19DC6, 0x240CA1CC,
	0x2DE92C6F, 0x4A7484AA, 0x5CB0A9DC, 0x76F988DA,
	0x983E5152, 0xA831C66D, 0xB00327C8, 0xBF597FC7,
	0xC6E00BF3, 0xD5A79147, 0x06CA6351, 0x14292967,
	0x27B70A85, 0x2E1B2138, 0x4D2C6DFC, 0x53380D13,
	0x650A7354, 0x766A0ABB, 0x81C2C92E, 0x92722C85,
	0xA2BFE8A1, 0xA81A664B, 0xC24B8B70, 0xC76C51A3,
	0xD192E819, 0xD6990624, 0xF40E3585, 0x106AA070,
	0x19A4C116, 0x1E376C08, 0x2748774C, 0x34B0BCB5,
	0x391C0CB3, 0x4ED8AA4A, 0x5B9CCA4F, 0x682E6FF3,
	0x748F82EE, 0x78A5636F, 0x84C87814, 0x8CC70208,
	0x90BEFFFA, 0xA4506CEB, 0xBEF9A3F7, 0xC67178F2,
}

var sha256IV = [8]uint32{
	0x6A09E667, 0xBB67AE85, 0x3C6EF372, 0xA54FF53A,
	0x510E527F, 0x9B05688C, 0x1F83D9AB, 0x5BE0CD19,
}

var blakePermutation = [16]uint32{2, 6, 3, 10, 7, 0, 4, 13, 1, 11, 12, 5, 9, 14, 15, 8}

type params struct {
	numericRounds int
	sortKeys      int
	hashBytes     int
	vmOps         int
}

func scaleParams(name string) (params, bool) {
	switch name {
	case "small":
		return params{numericRounds: 20_000, sortKeys: 20_000, hashBytes: 1 << 20, vmOps: 100_000}, true
	case "default":
		return params{numericRounds: 1_000_000, sortKeys: 200_000, hashBytes: 8 << 20, vmOps: 1_000_000}, true
	default:
		return params{}, false
	}
}

func mix64(value uint64) uint64 {
	value ^= value >> 30
	value *= 0xBF58476D1CE4E5B9
	value ^= value >> 27
	value *= 0x94D049BB133111EB
	return value ^ (value >> 31)
}

func xorshift64star(value uint64) uint64 {
	value ^= value << 13
	value ^= value >> 7
	value ^= value << 17
	return value * 0x2545F4914F6CDD1D
}

func numericChecksum(rounds int) uint64 {
	var matrixA [64]uint64
	var matrixB [64]uint64
	for i := uint64(0); i < 64; i++ {
		matrixA[i] = mix64(seed ^ (i * 0xA24BAED4963EE407))
		matrixB[i] = mix64(seed ^ 0x9FB21C651E98DF25 ^ (i * 0xC2B2AE3D27D4EB4F))
	}

	state := seed ^ 0x243F6A8885A308D3
	fnv := uint64(0xCBF29CE484222325)
	sip := uint64(0x736F6D6570736575)
	var dotAcc uint64

	for round := 0; round < rounds; round++ {
		state = xorshift64star(state)
		fnv = (fnv ^ state) * 0x100000001B3
		rotated := (state << 17) | (state >> 47)
		sip = sip ^ state ^ rotated
		sip = (sip << 13) | (sip >> 51)
		sip *= 0x9E3779B97F4A7C15

		row := (state >> 32) & 7
		col := (state >> 40) & 7
		var dot uint64
		for k := uint64(0); k < 8; k++ {
			dot += matrixA[row*8+k] * matrixB[k*8+col]
		}

		matrixA[(state>>48)&63] ^= dot ^ fnv
		rotatedDot := (dot << 29) | (dot >> 35)
		matrixB[(state>>56)&63] ^= rotatedDot ^ sip
		dotAcc += dot
	}

	acc := mix64(state ^ fnv ^ sip ^ dotAcc)
	for i := uint64(0); i < 64; i++ {
		rotatedB := (matrixB[i] << 7) | (matrixB[i] >> 57)
		acc = mix64(acc ^ matrixA[i] ^ rotatedB)
	}
	return acc
}

func quicksort(values []int64) {
	if len(values) < 2 {
		return
	}
	type span struct{ lo, hi int }
	stack := []span{{0, len(values) - 1}}
	for len(stack) > 0 {
		current := stack[len(stack)-1]
		stack = stack[:len(stack)-1]
		lo, hi := current.lo, current.hi
		for lo < hi {
			pivot := values[lo+(hi-lo)/2]
			store := lo
			for scan := lo; scan < hi; scan++ {
				if values[scan] < pivot {
					values[store], values[scan] = values[scan], values[store]
					store++
				}
			}
			values[store], values[hi] = values[hi], values[store]
			if store-lo > hi-store {
				if store > lo {
					stack = append(stack, span{lo, store - 1})
				}
				lo = store + 1
			} else {
				if store < hi {
					stack = append(stack, span{store + 1, hi})
				}
				hi = store - 1
			}
		}
	}
}

func siftDown(values []int64, root int, end int) {
	for root*2+1 <= end {
		child := root*2 + 1
		if child+1 <= end && values[child] < values[child+1] {
			child++
		}
		if values[root] < values[child] {
			values[root], values[child] = values[child], values[root]
			root = child
		} else {
			return
		}
	}
}

func heapsort(values []int64) {
	count := len(values)
	if count < 2 {
		return
	}
	for start := (count - 2) / 2; ; start-- {
		siftDown(values, start, count-1)
		if start == 0 {
			break
		}
	}
	for end := count - 1; end > 0; end-- {
		values[0], values[end] = values[end], values[0]
		siftDown(values, 0, end-1)
	}
}

func foldSorted(seed uint64, values []int64) uint64 {
	acc := mix64(seed ^ 0xA0761D6478BD642F)
	for _, value := range values {
		acc = mix64(acc ^ mix64(uint64(value)))
	}
	return mix64(acc ^ uint64(len(values)))
}

func sortChecksum(keys int) uint64 {
	state := seed ^ 0xE7037ED1A0B428DB
	quickValues := make([]int64, keys)
	heapValues := make([]int64, keys)
	for i := 0; i < keys; i++ {
		state = xorshift64star(state)
		quickValues[i] = int64(state)
		heapValues[i] = int64(state)
	}
	quicksort(quickValues)
	heapsort(heapValues)
	equal := true
	for i := range quickValues {
		if quickValues[i] != heapValues[i] {
			equal = false
			break
		}
	}
	quickFold := foldSorted(seed^0x8EBC6AF09C88C6E3, quickValues)
	heapFold := foldSorted(seed^0x589965CC75374CC3, heapValues)
	rotatedHeap := (heapFold << 29) | (heapFold >> 35)
	equality := uint64(0)
	if equal {
		equality = 1
	}
	return mix64(quickFold ^ rotatedHeap ^ equality)
}

func rotr32(value uint32, bits uint32) uint32 {
	return (value >> bits) | (value << (32 - bits))
}

func sha256Block(state *[8]uint32, block []byte) {
	var schedule [64]uint32
	for i := 0; i < 16; i++ {
		p := i * 4
		schedule[i] = uint32(block[p])<<24 | uint32(block[p+1])<<16 | uint32(block[p+2])<<8 | uint32(block[p+3])
	}
	for i := 16; i < 64; i++ {
		x := schedule[i-15]
		y := schedule[i-2]
		s0 := rotr32(x, 7) ^ rotr32(x, 18) ^ (x >> 3)
		s1 := rotr32(y, 17) ^ rotr32(y, 19) ^ (y >> 10)
		schedule[i] = schedule[i-16] + s0 + schedule[i-7] + s1
	}

	a, b, c, d, e, f, g, h := state[0], state[1], state[2], state[3], state[4], state[5], state[6], state[7]
	for i := 0; i < 64; i++ {
		s1 := rotr32(e, 6) ^ rotr32(e, 11) ^ rotr32(e, 25)
		choose := (e & f) ^ (^e & g)
		t1 := h + s1 + choose + sha256K[i] + schedule[i]
		s0 := rotr32(a, 2) ^ rotr32(a, 13) ^ rotr32(a, 22)
		majority := (a & b) ^ (a & c) ^ (b & c)
		t2 := s0 + majority
		h = g
		g = f
		f = e
		e = d + t1
		d = c
		c = b
		b = a
		a = t1 + t2
	}
	state[0] += a
	state[1] += b
	state[2] += c
	state[3] += d
	state[4] += e
	state[5] += f
	state[6] += g
	state[7] += h
}

func sha256Digest(data []byte) [8]uint32 {
	state := sha256IV
	offset := 0
	for offset+64 <= len(data) {
		sha256Block(&state, data[offset:offset+64])
		offset += 64
	}
	tail := make([]byte, 0, 128)
	tail = append(tail, data[offset:]...)
	tail = append(tail, 0x80)
	if len(tail) > 56 {
		for len(tail) < 64 {
			tail = append(tail, 0)
		}
		sha256Block(&state, tail)
		tail = tail[:0]
	}
	for len(tail) < 56 {
		tail = append(tail, 0)
	}
	bitLength := uint64(len(data)) * 8
	for shift := 56; shift >= 0; shift -= 8 {
		tail = append(tail, byte(bitLength>>uint(shift)))
	}
	sha256Block(&state, tail)
	return state
}

func blake3G(v *[16]uint32, a, b, c, d int, x, y uint32) {
	v[a] += v[b] + x
	v[d] = rotr32(v[d]^v[a], 16)
	v[c] += v[d]
	v[b] = rotr32(v[b]^v[c], 12)
	v[a] += v[b] + y
	v[d] = rotr32(v[d]^v[a], 8)
	v[c] += v[d]
	v[b] = rotr32(v[b]^v[c], 7)
}

func blake3Compress(chaining [8]uint32, block []byte, counter uint64) [8]uint32 {
	var message [16]uint32
	for i := 0; i < 16; i++ {
		p := i * 4
		message[i] = uint32(block[p]) | uint32(block[p+1])<<8 | uint32(block[p+2])<<16 | uint32(block[p+3])<<24
	}
	v := [16]uint32{
		chaining[0], chaining[1], chaining[2], chaining[3],
		chaining[4], chaining[5], chaining[6], chaining[7],
		sha256IV[0], sha256IV[1], sha256IV[2], sha256IV[3],
		uint32(counter), uint32(counter >> 32), 64, 0,
	}
	for round := 0; round < 7; round++ {
		blake3G(&v, 0, 4, 8, 12, message[0], message[1])
		blake3G(&v, 1, 5, 9, 13, message[2], message[3])
		blake3G(&v, 2, 6, 10, 14, message[4], message[5])
		blake3G(&v, 3, 7, 11, 15, message[6], message[7])
		blake3G(&v, 0, 5, 10, 15, message[8], message[9])
		blake3G(&v, 1, 6, 11, 12, message[10], message[11])
		blake3G(&v, 2, 7, 8, 13, message[12], message[13])
		blake3G(&v, 3, 4, 9, 14, message[14], message[15])
		if round != 6 {
			var previous [16]uint32 = message
			for i := 0; i < 16; i++ {
				message[i] = previous[blakePermutation[i]]
			}
		}
	}
	var output [8]uint32
	for i := 0; i < 8; i++ {
		output[i] = v[i] ^ v[i+8]
	}
	return output
}

func blake3StyleDigest(data []byte) [8]uint32 {
	chaining := sha256IV
	for blockIndex := 0; blockIndex+64 <= len(data); blockIndex += 64 {
		chaining = blake3Compress(chaining, data[blockIndex:blockIndex+64], uint64(blockIndex/64))
	}
	return chaining
}

func deterministicBytes(size int) []byte {
	data := make([]byte, size)
	for i := range data {
		data[i] = byte((i ^ (i >> 7) ^ (i * 13)) & 255)
	}
	return data
}

func hashChecksum(size int) uint64 {
	data := deterministicBytes(size)
	sha := sha256Digest(data)
	blake := blake3StyleDigest(data)
	acc := seed ^ 0x3C79AC492BA7B653
	for _, word := range sha {
		acc = mix64(acc ^ uint64(word))
	}
	for _, word := range blake {
		acc = mix64(acc ^ uint64(word) ^ 0x94D049BB133111EB)
	}
	return mix64(acc ^ uint64(size))
}

func vmChecksum(ops int) uint64 {
	state := seed ^ 0xDB4F0B9175AE2165
	var code [1024]uint64
	for i := range code {
		state = xorshift64star(state)
		code[i] = state
	}
	var regs [16]uint64
	var memory [256]uint64
	pc := 0
	for step := 0; step < ops; step++ {
		inst := code[pc]
		pc = (pc + 1) & 1023
		op := inst & 15
		a := (inst >> 4) & 15
		b := (inst >> 8) & 15
		shift := (inst >> 12) & 63
		imm := (inst >> 16) & 0xFFFF
		switch op {
		case 0:
			regs[a] += regs[b]
		case 1:
			regs[a] -= regs[b]
		case 2:
			regs[a] ^= regs[b]
		case 3:
			regs[a] &= regs[b]
		case 4:
			regs[a] |= regs[b]
		case 5:
			regs[a] *= regs[b]
		case 6:
			regs[a] = (regs[a] << shift) | (regs[a] >> (64 - shift))
		case 7:
			regs[a] <<= shift
		case 8:
			regs[a] >>= shift
		case 9:
			regs[a] = mix64(regs[a] ^ regs[b] ^ imm)
		case 10:
			regs[a] = memory[(b+imm)&255]
		case 11:
			memory[(b+imm)&255] = regs[a] & 255
		case 12:
			regs[a], regs[b] = regs[b], regs[a]
		case 13:
			regs[a] ^= ^uint64(0)
		case 14:
			if regs[b] != 0 {
				pc = (pc + int(regs[a]&31) + int(imm&31)) & 1023
			}
		default:
			regs[a] += imm
		}
	}
	acc := seed ^ 0xD6E8FEB86659FD93
	for _, value := range regs {
		acc = mix64(acc ^ value)
	}
	for _, value := range memory {
		acc = mix64(acc ^ value)
	}
	return mix64(acc ^ uint64(ops) ^ uint64(pc))
}

func combine(numeric, sort, hashing, vm uint64) uint64 {
	rotatedSort := (sort << 17) | (sort >> 47)
	rotatedVM := (vm << 33) | (vm >> 31)
	return mix64(mix64(numeric^rotatedSort) ^ mix64(hashing^rotatedVM))
}

func hex64(value uint64) string {
	return fmt.Sprintf("0x%016x", value)
}

type phaseReport struct {
	Checksum    string            `json:"checksum"`
	ChecksumHex string            `json:"checksum_hex"`
	ElapsedNS   uint64            `json:"elapsed_ns"`
	Phases      map[string]string `json:"phases"`
	PhaseNS     map[string]uint64 `json:"phase_ns"`
}

func main() {
	scaleName := flag.String("scale", "default", "small or default")
	phase := flag.String("phase", "all", "all, numeric, sort, hash, or vm")
	flag.Parse()

	params, ok := scaleParams(*scaleName)
	if !ok {
		fmt.Fprintf(os.Stderr, "invalid scale: %s\n", *scaleName)
		os.Exit(2)
	}

	start := func() time.Time { return time.Now() }
	elapsed := func(t time.Time) uint64 { return uint64(time.Since(t).Nanoseconds()) }

	switch *phase {
	case "numeric":
		t := start()
		value := numericChecksum(params.numericRounds)
		fmt.Printf("%s %d\n", hex64(value), elapsed(t))
	case "sort":
		t := start()
		value := sortChecksum(params.sortKeys)
		fmt.Printf("%s %d\n", hex64(value), elapsed(t))
	case "hash":
		t := start()
		value := hashChecksum(params.hashBytes)
		fmt.Printf("%s %d\n", hex64(value), elapsed(t))
	case "vm":
		t := start()
		value := vmChecksum(params.vmOps)
		fmt.Printf("%s %d\n", hex64(value), elapsed(t))
	case "all":
		totalStart := time.Now()
		numericStart := time.Now()
		numeric := numericChecksum(params.numericRounds)
		numericNS := elapsed(numericStart)
		sortStart := time.Now()
		sortValue := sortChecksum(params.sortKeys)
		sortNS := elapsed(sortStart)
		hashStart := time.Now()
		hashing := hashChecksum(params.hashBytes)
		hashNS := elapsed(hashStart)
		vmStart := time.Now()
		vm := vmChecksum(params.vmOps)
		vmNS := elapsed(vmStart)
		total := combine(numeric, sortValue, hashing, vm)
		report := phaseReport{
			Checksum:    fmt.Sprintf("%d", int64(total)),
			ChecksumHex: hex64(total),
			ElapsedNS:   elapsed(totalStart),
			Phases: map[string]string{
				"numeric": hex64(numeric),
				"sort":    hex64(sortValue),
				"hash":    hex64(hashing),
				"vm":      hex64(vm),
			},
			PhaseNS: map[string]uint64{
				"numeric": numericNS,
				"sort":    sortNS,
				"hash":    hashNS,
				"vm":      vmNS,
			},
		}
		encoded, err := json.Marshal(report)
		if err != nil {
			fmt.Fprintln(os.Stderr, err)
			os.Exit(1)
		}
		fmt.Println(string(encoded))
	default:
		fmt.Fprintf(os.Stderr, "invalid phase: %s\n", *phase)
		os.Exit(2)
	}
}
