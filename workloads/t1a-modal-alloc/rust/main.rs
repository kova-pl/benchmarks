//! T1-A Modal Memory & Allocator Benchmark — Safe Rust implementation.
//! Enforces `#![forbid(unsafe_code)]` across both `idiomatic` and `safe-tuned` tracks.

#![forbid(unsafe_code)]

use std::env;
use std::hint::black_box;
use std::process;
use std::time::Instant;

const MASK30: i64 = 1_073_741_823;
const MASK60: i64 = 1_152_921_504_606_846_975;
const ITEMS_PER_REQ: usize = 32;
const LANES: usize = 28;
const INITIAL_SEED: i64 = 20_261_203;

#[inline(always)]
fn next_rng(state: i64) -> i64 {
    ((state * 1_103_515_245) + 12_345) & MASK30
}

#[inline(always)]
fn mix60(acc: i64, val: i64) -> i64 {
    ((acc * 5) + val + 1_442_695_041) & MASK60
}

#[inline(never)]
fn validate_frame(declared_items: usize, actual_tags_len: usize) -> bool {
    declared_items > 0 && declared_items <= ITEMS_PER_REQ && declared_items == actual_tags_len
}

#[repr(C)]
#[derive(Clone)]
struct CatalogNode {
    node_id: i64,
    category: i64,
    base_price: i64,
    weight: i64,
    lanes: [i64; LANES],
}

#[derive(Clone, Copy)]
struct Handle {
    index: usize,
    generation: i64,
}

#[derive(Clone, Copy, Default)]
struct SessionEntry {
    tenant_id: i64,
    credit_limit: i64,
    rolling_hash: i64,
}

struct SlotTable {
    generations: Vec<i64>,
    occupied: Vec<bool>,
    entries: Vec<SessionEntry>,
    free_stack: Vec<usize>,
    next_unallocated: usize,
}

impl SlotTable {
    fn with_capacity(capacity: usize) -> Self {
        Self {
            generations: vec![1; capacity],
            occupied: vec![false; capacity],
            entries: vec![SessionEntry::default(); capacity],
            free_stack: Vec::with_capacity(capacity),
            next_unallocated: 0,
        }
    }

    fn insert(&mut self, entry: SessionEntry) -> Handle {
        let idx = if let Some(reused) = self.free_stack.pop() {
            reused
        } else {
            assert!(self.next_unallocated < self.entries.len(), "SlotTable exhausted");
            let fresh = self.next_unallocated;
            self.next_unallocated += 1;
            fresh
        };
        self.occupied[idx] = true;
        self.entries[idx] = entry;
        Handle {
            index: idx,
            generation: self.generations[idx],
        }
    }

    fn get(&self, h: Handle) -> Option<SessionEntry> {
        if h.index >= self.entries.len() || !self.occupied[h.index] {
            return None;
        }
        if self.generations[h.index] != h.generation {
            return None;
        }
        Some(self.entries[h.index])
    }

    fn update_rolling_hash(&mut self, h: Handle, new_hash: i64) -> bool {
        if h.index >= self.entries.len() || !self.occupied[h.index] {
            return false;
        }
        if self.generations[h.index] != h.generation {
            return false;
        }
        self.entries[h.index].rolling_hash = new_hash;
        true
    }

    fn remove(&mut self, h: Handle) -> Option<SessionEntry> {
        let entry = self.get(h)?;
        self.occupied[h.index] = false;
        self.generations[h.index] += 1;
        self.free_stack.push(h.index);
        Some(entry)
    }
}

#[derive(Clone, Copy)]
struct OrderLine {
    node_idx: usize,
    qty: i64,
    lane_idx: usize,
    subtotal: i64,
}

struct ScratchArena {
    lines: Vec<OrderLine>,
    tags: Vec<i64>,
}

impl ScratchArena {
    fn with_capacity(cap: usize) -> Self {
        Self {
            lines: Vec::with_capacity(cap),
            tags: Vec::with_capacity(cap),
        }
    }

    fn reset(&mut self) {
        self.lines.clear();
        self.tags.clear();
    }
}

fn build_snapshot(nodes: usize, rng: &mut i64) -> Vec<CatalogNode> {
    let mut snapshot = Vec::with_capacity(nodes);
    for i in 0..nodes {
        *rng = next_rng(*rng);
        let base_price = (*rng & 65_535) + 100;
        let category = (*rng >> 16) & 63;
        let weight = ((*rng >> 22) & 255) + 1;
        let mut lanes = [0_i64; LANES];
        let i_i64 = i as i64;
        for (k, slot) in lanes.iter_mut().enumerate() {
            *slot = ((base_price * ((k as i64) + 3)) + (i_i64 * 7) + (category * 13)) & MASK30;
        }
        snapshot.push(CatalogNode {
            node_id: i_i64,
            category,
            base_price,
            weight,
            lanes,
        });
    }
    snapshot
}

fn run_workload(nodes: usize, slots: usize, requests: usize, safe_tuned: bool) -> (i64, i64, u64, u64) {
    let mut rng = INITIAL_SEED;
    let snapshot = build_snapshot(nodes, &mut rng);

    let half = slots / 2;
    let mut table = SlotTable::with_capacity(slots);
    let mut active = Vec::with_capacity(half);
    for s in 0..half {
        let s_i64 = s as i64;
        active.push(table.insert(SessionEntry {
            tenant_id: (s_i64 * 17) + 1,
            credit_limit: 500_000 + ((s_i64 & 1023) * 250),
            rolling_hash: s_i64 + 1,
        }));
    }

    let mut reusable_scratch = if safe_tuned {
        Some(ScratchArena::with_capacity(ITEMS_PER_REQ))
    } else {
        None
    };

    let mut alloc_count: u64 = 1 + 4 + 1 + u64::from(safe_tuned) * 2;
    let mut alloc_bytes: u64 = (nodes * std::mem::size_of::<CatalogNode>()
        + slots * (8 + 1 + std::mem::size_of::<SessionEntry>() + 8)
        + half * std::mem::size_of::<Handle>()) as u64;
    if safe_tuned {
        alloc_bytes += (ITEMS_PER_REQ * (std::mem::size_of::<OrderLine>() + 8)) as u64;
    }

    let mut checksum: i64 = 0;
    let mut aba_rejects: i64 = 0;
    let nodes_i64 = nodes as i64;
    let lanes_i64 = LANES as i64;

    for r in 0..requests {
        let c = r % half;
        let old_h = active[c];
        let Some(evicted) = table.remove(old_h) else {
            process::exit(3);
        };
        if table.get(old_h).is_none() {
            aba_rejects += 1;
        } else {
            process::exit(3);
        }

        let r_i64 = r as i64;
        let init_hash = ((evicted.rolling_hash * 3) + r_i64 + 1) & MASK30;
        let new_h = table.insert(SessionEntry {
            tenant_id: (r_i64 * 31) + 7,
            credit_limit: 400_000 + (((r_i64 * 13) & 4095) * 100),
            rolling_hash: init_hash,
        });
        active[c] = new_h;

        if table.get(old_h).is_none() {
            aba_rejects += 1;
        } else {
            process::exit(3);
        }

        let Some(sess) = table.get(new_h) else {
            process::exit(3);
        };

        let req_digest = if let Some(arena) = reusable_scratch.as_mut() {
            arena.reset();
            for k in 0..ITEMS_PER_REQ {
                rng = next_rng(rng);
                let node_idx = (rng % nodes_i64) as usize;
                let qty = ((rng >> 10) & 15) + 1;
                let lane_idx = ((rng >> 14) % lanes_i64) as usize;
                let node = &snapshot[node_idx];
                let tag = ((node.lanes[lane_idx] + sess.tenant_id + ((k as i64) * 19)) & MASK30);
                let subtotal = ((node.base_price * qty)
                    + (node.weight * ((lane_idx as i64) + 1))
                    + (tag & 4095))
                    & MASK30;
                arena.tags.push(tag);
                arena.lines.push(OrderLine {
                    node_idx,
                    qty,
                    lane_idx,
                    subtotal,
                });
            }
            if !validate_frame(ITEMS_PER_REQ, arena.tags.len()) {
                process::exit(2);
            }
            let lines_ref = black_box(arena.lines.as_slice());
            let tags_ref = black_box(arena.tags.as_slice());
            let mut digest = 0_i64;
            for k in 0..ITEMS_PER_REQ {
                let mirror_idx = ITEMS_PER_REQ - 1 - k;
                let mirror = &lines_ref[mirror_idx];
                let _ = black_box(mirror.node_idx ^ mirror.lane_idx);
                let comb = ((lines_ref[k].subtotal + (mirror.qty * 97) + (tags_ref[mirror_idx] & 8191))
                    & MASK30);
                digest = (digest + comb) & MASK30;
            }
            digest
        } else {
            let mut lines = Vec::with_capacity(ITEMS_PER_REQ);
            let mut tags = Vec::with_capacity(ITEMS_PER_REQ);
            alloc_count += 2;
            alloc_bytes += (ITEMS_PER_REQ * (std::mem::size_of::<OrderLine>() + 8)) as u64;

            for k in 0..ITEMS_PER_REQ {
                rng = next_rng(rng);
                let node_idx = (rng % nodes_i64) as usize;
                let qty = ((rng >> 10) & 15) + 1;
                let lane_idx = ((rng >> 14) % lanes_i64) as usize;
                let node = &snapshot[node_idx];
                let tag = ((node.lanes[lane_idx] + sess.tenant_id + ((k as i64) * 19)) & MASK30);
                let subtotal = ((node.base_price * qty)
                    + (node.weight * ((lane_idx as i64) + 1))
                    + (tag & 4095))
                    & MASK30;
                tags.push(tag);
                lines.push(OrderLine {
                    node_idx,
                    qty,
                    lane_idx,
                    subtotal,
                });
            }
            if !validate_frame(ITEMS_PER_REQ, tags.len()) {
                process::exit(2);
            }
            let lines_ref = black_box(lines.as_slice());
            let tags_ref = black_box(tags.as_slice());
            let mut digest = 0_i64;
            for k in 0..ITEMS_PER_REQ {
                let mirror_idx = ITEMS_PER_REQ - 1 - k;
                let mirror = &lines_ref[mirror_idx];
                let _ = black_box(mirror.node_idx ^ mirror.lane_idx);
                let comb = ((lines_ref[k].subtotal + (mirror.qty * 97) + (tags_ref[mirror_idx] & 8191))
                    & MASK30);
                digest = (digest + comb) & MASK30;
            }
            digest
        };

        let approved = i64::from(req_digest <= sess.credit_limit);
        let new_rolling = ((sess.rolling_hash * 7) + req_digest + approved) & MASK30;
        if !table.update_rolling_hash(new_h, new_rolling) {
            process::exit(3);
        }
        checksum = mix60(checksum, new_rolling);
    }

    black_box(&snapshot);
    checksum = mix60(checksum, aba_rejects);
    for h in &active {
        let Some(sess) = table.get(*h) else {
            process::exit(3);
        };
        checksum = mix60(checksum, sess.rolling_hash);
    }

    (checksum, aba_rejects, alloc_count, alloc_bytes)
}

fn main() {
    assert_eq!(std::mem::size_of::<CatalogNode>(), 256);
    let args: Vec<String> = env::args().collect();
    let nodes: usize = args.get(1).and_then(|s| s.parse().ok()).unwrap_or(65_536);
    let slots: usize = args.get(2).and_then(|s| s.parse().ok()).unwrap_or(4_096);
    let requests: usize = args.get(3).and_then(|s| s.parse().ok()).unwrap_or(20_000);
    let track = args.get(4).map(String::as_str).unwrap_or("idiomatic");

    if nodes < 1 || slots < 2 || requests < 1 {
        process::exit(2);
    }
    if validate_frame(32, 12) || !validate_frame(32, 32) || validate_frame(0, 0) {
        process::exit(2);
    }

    let t0 = Instant::now();
    let (checksum, aba_rejects, alloc_count, alloc_bytes) =
        run_workload(nodes, slots, requests, track == "safe-tuned");
    let wall_ns = t0.elapsed().as_nanos();

    println!(
        "METRICS {{\"wall_ns\":{wall_ns},\"alloc_count\":{alloc_count},\"alloc_bytes\":{alloc_bytes},\"aba_rejects\":{aba_rejects}}}"
    );
    println!("{checksum}");
}
