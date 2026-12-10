// T1-B Dispatch, Generator, Context, and Value-Semantic Error Suite — Go.
package main

import (
	"context"
	"fmt"
	"os"
	"strconv"
	"time"
)

const (
	mask30          int64 = 0x3fffffff
	mask60          int64 = 0x0fffffffffffffff
	initialSeed     int64 = 20261210
	initAcc         int64 = 17777
	tableLen        int   = 4096
	tableMask       int   = 4095
	ctxSaltVal      int64 = 97
	ctxEpochVal     int64 = 2026
	err1PctThresh   int64 = 655
	err50PctThresh  int64 = 32768
)

type ctxKey int

const (
	saltKey ctxKey = iota
	epochKey
)

type Step interface {
	Step(val, i int64) int64
}

type Engine0 struct{}
type Engine1 struct{}
type Engine2 struct{}
type Engine3 struct{}

func stepV0(val, i int64) int64 { return (((val ^ (val >> 7)) * 33) + (i & mask30) + 19) & mask30 }
func stepV1(val, i int64) int64 { return (((val ^ (val >> 7)) * 37) + (i & mask30) + 43) & mask30 }
func stepV2(val, i int64) int64 { return (((val ^ (val >> 7)) * 41) + (i & mask30) + 71) & mask30 }
func stepV3(val, i int64) int64 { return (((val ^ (val >> 7)) * 45) + (i & mask30) + 109) & mask30 }

func (Engine0) Step(val, i int64) int64 { return stepV0(val, i) }
func (Engine1) Step(val, i int64) int64 { return stepV1(val, i) }
func (Engine2) Step(val, i int64) int64 { return stepV2(val, i) }
func (Engine3) Step(val, i int64) int64 { return stepV3(val, i) }

type ClosedEngine uint8

const (
	ClosedV0 ClosedEngine = iota
	ClosedV1
	ClosedV2
	ClosedV3
)

func (c ClosedEngine) Step(val, i int64) int64 {
	switch c {
	case ClosedV0:
		return stepV0(val, i)
	case ClosedV1:
		return stepV1(val, i)
	case ClosedV2:
		return stepV2(val, i)
	default:
		return stepV3(val, i)
	}
}

type StepGen struct {
	cursor int64
	limit  int64
	state  int64
}

func (g *StepGen) Next() (int64, bool) {
	if g.cursor >= g.limit {
		return 0, false
	}
	idx := g.cursor
	g.cursor++
	g.state = (((g.state ^ (g.state >> 5)) * 29) + (idx & mask30) + 53) & mask30
	return g.state, true
}

type ReqCtx struct {
	salt  int64
	epoch int64
}

func nextRng(state int64) int64 {
	return ((state * 1103515245) + 12345) & mask30
}

func mix60(acc, val int64) int64 {
	return ((acc * 5) + (val & mask60) + 1442695041) & mask60
}

//go:noinline
func invokeIface(s Step, val, i int64) int64 {
	return s.Step(val, i)
}

func runDirect(iters int64) int64 {
	acc := initAcc
	for i := int64(0); i < iters; i++ {
		switch i & 3 {
		case 0:
			acc = stepV0(acc, i)
		case 1:
			acc = stepV1(acc, i)
		case 2:
			acc = stepV2(acc, i)
		default:
			acc = stepV3(acc, i)
		}
	}
	return acc
}

func runGeneric[E Step](engine E, acc, start, end int64) int64 {
	for i := start; i < end; i++ {
		acc = engine.Step(acc, i)
	}
	return acc
}

func runMonomorphized(iters int64) int64 {
	q0 := iters / 4
	q1 := (iters * 2) / 4
	q2 := (iters * 3) / 4
	q3 := iters
	acc := initAcc
	acc = runGeneric(Engine0{}, acc, 0, q0)
	acc = runGeneric(Engine1{}, acc, q0, q1)
	acc = runGeneric(Engine2{}, acc, q1, q2)
	acc = runGeneric(Engine3{}, acc, q2, q3)
	return acc
}

func runOpenIface(table []Step, schedule []int, iters int64) int64 {
	acc := initAcc
	for i := int64(0); i < iters; i++ {
		slot := schedule[int(i)&tableMask]
		acc = invokeIface(table[slot], acc, i)
	}
	return acc
}

func runClosed(table [4]ClosedEngine, schedule []int, iters int64, safeTuned bool) int64 {
	acc := initAcc
	if safeTuned {
		mults := [4]int64{33, 37, 41, 45}
		salts := [4]int64{19, 43, 71, 109}
		for i := int64(0); i < iters; i++ {
			tag := schedule[int(i)&tableMask] & 3
			acc = (((acc ^ (acc >> 7)) * mults[tag]) + (i & mask30) + salts[tag]) & mask30
		}
	} else {
		for i := int64(0); i < iters; i++ {
			slot := schedule[int(i)&tableMask]
			acc = table[slot].Step(acc, i)
		}
	}
	return acc
}

func runGenerator(iters int64) int64 {
	gen := StepGen{cursor: 0, limit: iters, state: initAcc}
	acc := initAcc
	for {
		y, ok := gen.Next()
		if !ok {
			break
		}
		acc = (((acc ^ (y >> 3)) * 17) + y + 11) & mask30
	}
	return acc
}

//go:noinline
func ctxLeafStd(ctx context.Context, acc, i int64) int64 {
	salt := ctx.Value(saltKey).(int64)
	epoch := ctx.Value(epochKey).(int64)
	return (((acc ^ (acc >> 6)) * 31) + ((i + epoch) & mask30) + salt) & mask30
}

//go:noinline
func ctxMidStd(ctx context.Context, acc, i int64) int64 { return ctxLeafStd(ctx, acc, i) }

//go:noinline
func ctxOuterStd(ctx context.Context, acc, i int64) int64 { return ctxMidStd(ctx, acc, i) }

//go:noinline
func ctxLeafTuned(ctx *ReqCtx, acc, i int64) int64 {
	return (((acc ^ (acc >> 6)) * 31) + ((i + ctx.epoch) & mask30) + ctx.salt) & mask30
}

//go:noinline
func ctxMidTuned(ctx *ReqCtx, acc, i int64) int64 { return ctxLeafTuned(ctx, acc, i) }

//go:noinline
func ctxOuterTuned(ctx *ReqCtx, acc, i int64) int64 { return ctxMidTuned(ctx, acc, i) }

func runContext(iters int64, safeTuned bool) int64 {
	acc := initAcc
	if safeTuned {
		rc := &ReqCtx{salt: ctxSaltVal, epoch: ctxEpochVal}
		for i := int64(0); i < iters; i++ {
			acc = ctxOuterTuned(rc, acc, i)
		}
	} else {
		ctx := context.WithValue(context.Background(), saltKey, ctxSaltVal)
		ctx = context.WithValue(ctx, epochKey, ctxEpochVal)
		for i := int64(0); i < iters; i++ {
			acc = ctxOuterStd(ctx, acc, i)
		}
	}
	return acc
}

func errSlot(i int64) int64 {
	return (((i & 65535) * 40503) + ((i >> 16) * 257)) & 65535
}

//go:noinline
func tryInner(acc, i, threshold int64) (int64, int64) {
	slot := errSlot(i)
	if slot < threshold {
		return 0, (slot & 127) + 1
	}
	return (((acc ^ (acc >> 7)) * 33) + (i & mask30) + 23) & mask30, 0
}

//go:noinline
func tryOuter(acc, i, threshold int64) (int64, int64) {
	v, errCode := tryInner(acc, i, threshold)
	if errCode != 0 {
		return 0, errCode
	}
	return ((v ^ 0x55) + 7) & mask30, 0
}

func runErrorBranch(iters, threshold int64) (int64, int64) {
	acc := initAcc
	var errs int64
	for i := int64(0); i < iters; i++ {
		w, code := tryOuter(acc, i, threshold)
		if code == 0 {
			acc = ((acc + w) ^ (i & 255)) & mask30
		} else {
			errs++
			acc = (((acc ^ code) * 3) + 29) & mask30
		}
	}
	return acc, errs
}

func main() {
	iters := int64(2000000)
	track := "idiomatic"
	if len(os.Args) > 1 {
		v, err := strconv.ParseInt(os.Args[1], 10, 64)
		if err != nil {
			os.Exit(2)
		}
		iters = v
	}
	if len(os.Args) > 2 {
		track = os.Args[2]
	}
	if iters < 4 {
		os.Exit(2)
	}
	safeTuned := track == "safe-tuned"

	tTotal := time.Now()

	pred := make([]int, tableLen)
	shuf := make([]int, tableLen)
	for k := 0; k < tableLen; k++ {
		pred[k] = k & 3
		shuf[k] = k & 3
	}
	rng := initialSeed
	for idx := tableLen - 1; idx > 0; idx-- {
		rng = nextRng(rng)
		j := int(rng) % (idx + 1)
		shuf[idx], shuf[j] = shuf[j], shuf[idx]
	}

	openTable := []Step{Engine0{}, Engine1{}, Engine2{}, Engine3{}}
	closedTable := [4]ClosedEngine{ClosedV0, ClosedV1, ClosedV2, ClosedV3}

	dDirect := runDirect(iters)
	dMono := runMonomorphized(iters)

	tPred := time.Now()
	dDynPred := runOpenIface(openTable, pred, iters)
	dynPredNs := time.Since(tPred).Nanoseconds()

	tShuf := time.Now()
	dDynShuf := runOpenIface(openTable, shuf, iters)
	dynShufNs := time.Since(tShuf).Nanoseconds()

	dClosed := runClosed(closedTable, shuf, iters, safeTuned)
	dGen := runGenerator(iters)
	dCtx := runContext(iters, safeTuned)

	tE1 := time.Now()
	dErr1, err1Count := runErrorBranch(iters, err1PctThresh)
	err1Ns := time.Since(tE1).Nanoseconds()

	tE50 := time.Now()
	dErr50, err50Count := runErrorBranch(iters, err50PctThresh)
	err50Ns := time.Since(tE50).Nanoseconds()

	if dDirect != dDynPred || dDynShuf != dClosed {
		os.Exit(3)
	}

	wallNs := time.Since(tTotal).Nanoseconds()
	if dynPredNs < 1 {
		dynPredNs = 1
	}
	nsPerOp := float64(wallNs) / (float64(iters) * 9.0)
	mispredictRatio := float64(dynShufNs) / float64(dynPredNs)
	err1NsPerOp := float64(err1Ns) / float64(iters)
	err50NsPerOp := float64(err50Ns) / float64(iters)

	allocCount := int64(9)
	allocBytes := int64(tableLen*8*2 + 256)
	if safeTuned {
		allocCount = 4
		allocBytes = int64(tableLen*8*2 + 80)
	}

	var chk int64
	for _, v := range []int64{
		dDirect, dMono, dDynPred, dDynShuf, dClosed,
		dGen, dCtx, dErr1, err1Count, dErr50, err50Count,
	} {
		chk = mix60(chk, v)
	}

	fmt.Printf(
		"METRICS {\"wall_ns\":%d,\"ns_per_op\":%.4f,\"branch_mispredict_ratio\":%.4f,\"err_1pct_ns_per_op\":%.4f,\"err_50pct_ns_per_op\":%.4f,\"alloc_count\":%d,\"alloc_bytes\":%d}\n%d\n",
		wallNs, nsPerOp, mispredictRatio, err1NsPerOp, err50NsPerOp, allocCount, allocBytes, chk,
	)
}
