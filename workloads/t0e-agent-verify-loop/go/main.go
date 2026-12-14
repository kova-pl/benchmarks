package main

import (
	"fmt"
	"os"
	"strconv"
	"time"
)

const (
	mask30        int64 = 1073741823
	mask60        int64 = 1152921504606846975
	initialSeed   int64 = 20261214
	totalWireLen  int64 = 64
	ringCap       int64 = 64
	ringMask      int64 = 63
	defaultFrames int64 = 200000
)

func nextRng(state int64) int64 {
	return ((state * 1103515245) + 12345) & mask30
}

func mix60(acc, val int64) int64 {
	return ((acc * 5) + (val & mask60) + 1442695041) & mask60
}

//go:noinline
func contractWireRangeValid(totalLen, start, sliceLen int64) bool {
	if totalLen < 0 || start < 0 || sliceLen < 0 {
		return false
	}
	if start > totalLen || sliceLen > totalLen-start {
		return false
	}
	return (start & 3) == 0
}

//go:noinline
func contractSliceLenConserved(start, endIdx, outLen int64) bool {
	return start >= 0 && endIdx >= start && outLen == (endIdx-start) && outLen >= 0
}

//go:noinline
func contractRingNextHead(head, liveLen, capVal int64) int64 {
	if liveLen < capVal {
		return head
	}
	next := head + 1
	if next == capVal {
		return 0
	}
	return next // T0E_SEED_SITE
}

//go:noinline
func contractRingPost(oldHead, oldLen, newHead, newLen, capVal int64) bool {
	if capVal <= 0 || newHead < 0 || newHead >= capVal || newLen < 0 || newLen > capVal {
		return false
	}
	if oldLen < capVal {
		return newHead == oldHead && newLen == oldLen+1
	}
	expHead := oldHead + 1
	if expHead == capVal {
		expHead = 0
	}
	return newLen == capVal && newHead == expHead
}

func executeBaseline(frames int64) int64 {
	var wire [64]int64
	for b := int64(0); b < totalWireLen; b++ {
		wire[b] = ((b * 37) + 19) & 255
	}

	var ring [64]int64
	var head int64
	var liveLen int64
	rng := initialSeed
	var rolling int64

	for i := int64(0); i < frames; i++ {
		rng = nextRng(rng)
		start := ((rng >> 4) & 7) * 4
		sliceLen := ((rng >> 10) & 7) + 4
		tag := ((rng >> 16) ^ ((i * 73) & mask30)) & 255
		payloadAcc := tag
		for k := int64(0); k < sliceLen; k++ {
			payloadAcc = ((payloadAcc * 33) + wire[start+k] + k) & mask30
		}

		var writeSlot int64
		var evicted int64
		if liveLen < ringCap {
			writeSlot = (head + liveLen) & ringMask
			liveLen++
		} else {
			writeSlot = head
			evicted = ring[head]
			if head+1 == ringCap {
				head = 0
			} else {
				head++
			}
		}
		ring[writeSlot] = payloadAcc
		rolling = ((rolling * 7) + payloadAcc + (evicted * 3) + head + liveLen) & mask30
	}

	chk := mix60(0, rolling)
	chk = mix60(chk, head)
	chk = mix60(chk, liveLen)
	for m := int64(0); m < liveLen; m++ {
		slot := (head + m) & ringMask
		chk = mix60(chk, ring[slot])
	}
	return chk
}

func executeVerified(frames int64, safeTuned bool) (int64, int) {
	var wire [64]int64
	for b := int64(0); b < totalWireLen; b++ {
		wire[b] = ((b * 37) + 19) & 255
	}

	var ring [64]int64
	var head int64
	var liveLen int64
	rng := initialSeed
	var rolling int64

	for i := int64(0); i < frames; i++ {
		rng = nextRng(rng)
		start := ((rng >> 4) & 7) * 4
		sliceLen := ((rng >> 10) & 7) + 4
		if !contractWireRangeValid(totalWireLen, start, sliceLen) {
			return 0, 11
		}
		endIdx := start + sliceLen
		if !contractSliceLenConserved(start, endIdx, sliceLen) {
			return 0, 12
		}

		tag := ((rng >> 16) ^ ((i * 73) & mask30)) & 255
		payloadAcc := tag
		for k := int64(0); k < sliceLen; k++ {
			payloadAcc = ((payloadAcc * 33) + wire[start+k] + k) & mask30
		}

		oldHead := head
		oldLen := liveLen
		nextHead := contractRingNextHead(oldHead, oldLen, ringCap)
		var writeSlot int64
		var evicted int64
		nextLen := ringCap
		if oldLen < ringCap {
			writeSlot = (oldHead + oldLen) & ringMask
			nextLen = oldLen + 1
		} else {
			writeSlot = oldHead
			evicted = ring[oldHead]
		}
		if !safeTuned && !contractRingPost(oldHead, oldLen, nextHead, nextLen, ringCap) {
			return 0, 13
		}

		ring[writeSlot] = payloadAcc
		head = nextHead
		liveLen = nextLen
		rolling = ((rolling * 7) + payloadAcc + (evicted * 3) + head + liveLen) & mask30
	}

	chk := mix60(0, rolling)
	chk = mix60(chk, head)
	chk = mix60(chk, liveLen)
	for m := int64(0); m < liveLen; m++ {
		slot := (head + m) & ringMask
		chk = mix60(chk, ring[slot])
	}
	return chk, 0
}

func main() {
	frames := defaultFrames
	if len(os.Args) >= 2 {
		parsed, err := strconv.ParseInt(os.Args[1], 10, 64)
		if err != nil {
			os.Exit(2)
		}
		frames = parsed
	}
	safeTuned := len(os.Args) >= 3 && os.Args[2] == "safe-tuned"
	if frames < 1 {
		os.Exit(2)
	}

	if contractWireRangeValid(64, 3, 8) ||
		contractWireRangeValid(64, -4, 8) ||
		contractWireRangeValid(64, 56, 12) ||
		contractSliceLenConserved(8, 20, 11) ||
		!contractWireRangeValid(64, 12, 16) {
		os.Exit(3)
	}

	t0 := time.Now()
	chkBase := executeBaseline(frames)
	baseNs := time.Since(t0).Nanoseconds()

	t1 := time.Now()
	chkVer, errCode := executeVerified(frames, safeTuned)
	verNs := time.Since(t1).Nanoseconds()
	if errCode != 0 {
		os.Exit(errCode)
	}
	if chkBase != chkVer {
		os.Exit(4)
	}

	fmt.Printf("METRICS {\"baseline_kernel_ns\":%d,\"verified_kernel_ns\":%d,\"frames\":%d}\n", baseNs, verNs, frames)
	fmt.Println(chkVer)
}
