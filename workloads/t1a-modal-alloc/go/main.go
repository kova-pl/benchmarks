// T1-A Modal Memory & Allocator Benchmark — Go implementation.
// Contrasts idiomatic GC heap allocation over a 16 MiB live snapshot against
// safe-tuned sync.Pool + debug.SetMemoryLimit scratch reuse, reporting runtime.MemStats.
package main

import (
	"fmt"
	"os"
	"runtime"
	"runtime/debug"
	"strconv"
	"sync"
	"time"
)

const (
	mask30      int64 = 1073741823
	mask60      int64 = 1152921504606846975
	itemsPerReq int   = 32
	lanesCount  int   = 28
	initialSeed int64 = 20261203
)

func nextRng(state int64) int64 {
	return ((state * 1103515245) + 12345) & mask30
}

func mix60(acc, val int64) int64 {
	return ((acc * 5) + val + 1442695041) & mask60
}

//go:noinline
func validateFrame(declaredItems, actualTagsLen int) bool {
	return declaredItems > 0 && declaredItems <= itemsPerReq && declaredItems == actualTagsLen
}

type CatalogNode struct {
	NodeID    int64
	Category  int64
	BasePrice int64
	Weight    int64
	Lanes     [lanesCount]int64
}

type Handle struct {
	Index      int
	Generation int64
}

type SessionEntry struct {
	TenantID    int64
	CreditLimit int64
	RollingHash int64
}

type SlotTable struct {
	generations     []int64
	occupied        []bool
	entries         []SessionEntry
	freeStack       []int
	nextUnallocated int
}

func newSlotTable(capacity int) *SlotTable {
	gens := make([]int64, capacity)
	for i := range gens {
		gens[i] = 1
	}
	return &SlotTable{
		generations: gens,
		occupied:    make([]bool, capacity),
		entries:     make([]SessionEntry, capacity),
		freeStack:   make([]int, 0, capacity),
	}
}

func (t *SlotTable) insert(entry SessionEntry) Handle {
	var idx int
	if n := len(t.freeStack); n > 0 {
		idx = t.freeStack[n-1]
		t.freeStack = t.freeStack[:n-1]
	} else {
		if t.nextUnallocated >= len(t.entries) {
			panic("SlotTable exhausted")
		}
		idx = t.nextUnallocated
		t.nextUnallocated++
	}
	t.occupied[idx] = true
	t.entries[idx] = entry
	return Handle{Index: idx, Generation: t.generations[idx]}
}

func (t *SlotTable) get(h Handle) (SessionEntry, bool) {
	if h.Index < 0 || h.Index >= len(t.entries) || !t.occupied[h.Index] {
		return SessionEntry{}, false
	}
	if t.generations[h.Index] != h.Generation {
		return SessionEntry{}, false
	}
	return t.entries[h.Index], true
}

func (t *SlotTable) updateRollingHash(h Handle, newHash int64) bool {
	if h.Index < 0 || h.Index >= len(t.entries) || !t.occupied[h.Index] {
		return false
	}
	if t.generations[h.Index] != h.Generation {
		return false
	}
	t.entries[h.Index].RollingHash = newHash
	return true
}

func (t *SlotTable) remove(h Handle) (SessionEntry, bool) {
	entry, ok := t.get(h)
	if !ok {
		return SessionEntry{}, false
	}
	t.occupied[h.Index] = false
	t.generations[h.Index]++
	t.freeStack = append(t.freeStack, h.Index)
	return entry, true
}

type OrderLine struct {
	NodeIdx  int
	Qty      int64
	LaneIdx  int
	Subtotal int64
}

type pooledScratch struct {
	lines []OrderLine
	tags  []int64
}

var scratchSink int

func runWorkload(nodes, slots, requests int, safeTuned bool) (int64, int64, uint64, uint64) {
	if safeTuned {
		debug.SetMemoryLimit(256 << 20)
	}

	var msBefore, msAfter runtime.MemStats
	runtime.ReadMemStats(&msBefore)

	rng := initialSeed
	snapshot := make([]CatalogNode, nodes)
	for i := 0; i < nodes; i++ {
		rng = nextRng(rng)
		basePrice := (rng & 65535) + 100
		category := (rng >> 16) & 63
		weight := ((rng >> 22) & 255) + 1
		node := CatalogNode{
			NodeID:    int64(i),
			Category:  category,
			BasePrice: basePrice,
			Weight:    weight,
		}
		i64Val := int64(i)
		for k := 0; k < lanesCount; k++ {
			node.Lanes[k] = ((basePrice * int64(k+3)) + (i64Val * 7) + (category * 13)) & mask30
		}
		snapshot[i] = node
	}

	half := slots / 2
	table := newSlotTable(slots)
	active := make([]Handle, half)
	for s := 0; s < half; s++ {
		s64 := int64(s)
		active[s] = table.insert(SessionEntry{
			TenantID:    (s64 * 17) + 1,
			CreditLimit: 500000 + ((s64 & 1023) * 250),
			RollingHash: s64 + 1,
		})
	}

	var pool sync.Pool
	pool.New = func() any {
		return &pooledScratch{
			lines: make([]OrderLine, itemsPerReq),
			tags:  make([]int64, itemsPerReq),
		}
	}

	var checksum int64
	var abaRejects int64
	nodes64 := int64(nodes)
	lanes64 := int64(lanesCount)

	for r := 0; r < requests; r++ {
		c := r % half
		oldH := active[c]
		evicted, ok := table.remove(oldH)
		if !ok {
			os.Exit(3)
		}
		if _, exists := table.get(oldH); !exists {
			abaRejects++
		} else {
			os.Exit(3)
		}

		r64 := int64(r)
		initHash := ((evicted.RollingHash * 3) + r64 + 1) & mask30
		newH := table.insert(SessionEntry{
			TenantID:    (r64 * 31) + 7,
			CreditLimit: 400000 + (((r64 * 13) & 4095) * 100),
			RollingHash: initHash,
		})
		active[c] = newH

		if _, exists := table.get(oldH); !exists {
			abaRejects++
		} else {
			os.Exit(3)
		}

		sess, ok := table.get(newH)
		if !ok {
			os.Exit(3)
		}

		var lines []OrderLine
		var tags []int64
		var leased *pooledScratch
		if safeTuned {
			leased = pool.Get().(*pooledScratch)
			lines = leased.lines
			tags = leased.tags
		} else {
			lines = make([]OrderLine, itemsPerReq)
			tags = make([]int64, itemsPerReq)
		}

		for k := 0; k < itemsPerReq; k++ {
			rng = nextRng(rng)
			nodeIdx := int(rng % nodes64)
			qty := ((rng >> 10) & 15) + 1
			laneIdx := int((rng >> 14) % lanes64)
			node := &snapshot[nodeIdx]
			tag := (node.Lanes[laneIdx] + sess.TenantID + (int64(k) * 19)) & mask30
			subtotal := ((node.BasePrice * qty) + (node.Weight * int64(laneIdx+1)) + (tag & 4095)) & mask30
			tags[k] = tag
			lines[k] = OrderLine{
				NodeIdx:  nodeIdx,
				Qty:      qty,
				LaneIdx:  laneIdx,
				Subtotal: subtotal,
			}
		}

		if !validateFrame(itemsPerReq, len(tags)) {
			os.Exit(2)
		}

		var reqDigest int64
		for k := 0; k < itemsPerReq; k++ {
			mirrorIdx := itemsPerReq - 1 - k
			mirror := lines[mirrorIdx]
			scratchSink ^= mirror.NodeIdx ^ mirror.LaneIdx
			comb := (lines[k].Subtotal + (mirror.Qty * 97) + (tags[mirrorIdx] & 8191)) & mask30
			reqDigest = (reqDigest + comb) & mask30
		}

		if leased != nil {
			pool.Put(leased)
		}

		var approved int64
		if reqDigest <= sess.CreditLimit {
			approved = 1
		}
		newRolling := ((sess.RollingHash * 7) + reqDigest + approved) & mask30
		if !table.updateRollingHash(newH, newRolling) {
			os.Exit(3)
		}
		checksum = mix60(checksum, newRolling)
	}

	runtime.KeepAlive(snapshot)
	checksum = mix60(checksum, abaRejects)
	for s := 0; s < half; s++ {
		sess, ok := table.get(active[s])
		if !ok {
			os.Exit(3)
		}
		checksum = mix60(checksum, sess.RollingHash)
	}

	runtime.ReadMemStats(&msAfter)
	return checksum, abaRejects, msAfter.Mallocs - msBefore.Mallocs, msAfter.TotalAlloc - msBefore.TotalAlloc
}

func parseArgInt(idx, fallback int) int {
	if len(os.Args) <= idx {
		return fallback
	}
	v, err := strconv.Atoi(os.Args[idx])
	if err != nil {
		return fallback
	}
	return v
}

func main() {
	nodes := parseArgInt(1, 65536)
	slots := parseArgInt(2, 4096)
	requests := parseArgInt(3, 20000)
	track := "idiomatic"
	if len(os.Args) > 4 {
		track = os.Args[4]
	}

	if nodes < 1 || slots < 2 || requests < 1 {
		os.Exit(2)
	}
	if validateFrame(32, 12) || !validateFrame(32, 32) || validateFrame(0, 0) {
		os.Exit(2)
	}

	t0 := time.Now()
	checksum, abaRejects, allocCount, allocBytes := runWorkload(nodes, slots, requests, track == "safe-tuned")
	wallNs := time.Since(t0).Nanoseconds()

	fmt.Printf(
		"METRICS {\"wall_ns\":%d,\"alloc_count\":%d,\"alloc_bytes\":%d,\"aba_rejects\":%d}\n%d\n",
		wallNs, allocCount, allocBytes, abaRejects, checksum,
	)
}
