#![forbid(unsafe_code)]

use std::env;
use std::time::Instant;

const MASK30: i64 = 1_073_741_823;
const MASK60: i64 = 1_152_921_504_606_846_975;
const INITIAL_SEED: i64 = 20_261_214;
const TOTAL_WIRE_LEN: i64 = 64;
const RING_CAP: usize = 64;
const RING_MASK: usize = 63;
const DEFAULT_FRAMES: i64 = 200_000;

#[inline(always)]
fn next_rng(state: i64) -> i64 {
    ((state * 1_103_515_245) + 12_345) & MASK30
}

#[inline(always)]
fn mix60(acc: i64, val: i64) -> i64 {
    ((acc * 5) + (val & MASK60) + 1_442_695_041) & MASK60
}

#[inline(never)]
fn contract_wire_range_valid(total_len: i64, start: i64, slice_len: i64) -> bool {
    if total_len < 0 || start < 0 || slice_len < 0 {
        return false;
    }
    if start > total_len || slice_len > total_len - start {
        return false;
    }
    (start & 3) == 0
}

#[inline(never)]
fn contract_slice_len_conserved(start: i64, end_idx: i64, out_len: i64) -> bool {
    start >= 0 && end_idx >= start && out_len == (end_idx - start) && out_len >= 0
}

#[inline(never)]
fn contract_ring_next_head(head: usize, live_len: usize, cap: usize) -> usize {
    if live_len < cap {
        return head;
    }
    let next = head + 1;
    if next == cap { 0 } else { next } // T0E_SEED_SITE
}

#[inline(never)]
fn contract_ring_post(old_head: usize, old_len: usize, new_head: usize, new_len: usize, cap: usize) -> bool {
    if cap == 0 || new_head >= cap || new_len > cap {
        return false;
    }
    if old_len < cap {
        return new_head == old_head && new_len == old_len + 1;
    }
    let exp_head = if old_head + 1 == cap { 0 } else { old_head + 1 };
    new_len == cap && new_head == exp_head
}

fn execute_baseline(frames: i64) -> i64 {
    let mut wire = [0_i64; 64];
    for (b, slot) in wire.iter_mut().enumerate() {
        *slot = (((b as i64) * 37) + 19) & 255;
    }

    let mut ring = [0_i64; RING_CAP];
    let mut head: usize = 0;
    let mut live_len: usize = 0;
    let mut rng = INITIAL_SEED;
    let mut rolling: i64 = 0;

    for i in 0..frames {
        rng = next_rng(rng);
        let start = (((rng >> 4) & 7) * 4) as usize;
        let slice_len = (((rng >> 10) & 7) + 4) as usize;
        let tag = ((rng >> 16) ^ ((i * 73) & MASK30)) & 255;
        let mut payload_acc = tag;
        for k in 0..slice_len {
            payload_acc = ((payload_acc * 33) + wire[start + k] + (k as i64)) & MASK30;
        }

        let write_slot: usize;
        let mut evicted: i64 = 0;
        if live_len < RING_CAP {
            write_slot = (head + live_len) & RING_MASK;
            live_len += 1;
        } else {
            write_slot = head;
            evicted = ring[head];
            head = if head + 1 == RING_CAP { 0 } else { head + 1 };
        }
        ring[write_slot] = payload_acc;
        rolling = ((rolling * 7) + payload_acc + (evicted * 3) + (head as i64) + (live_len as i64)) & MASK30;
    }

    let mut chk = mix60(0, rolling);
    chk = mix60(chk, head as i64);
    chk = mix60(chk, live_len as i64);
    for m in 0..live_len {
        let slot = (head + m) & RING_MASK;
        chk = mix60(chk, ring[slot]);
    }
    chk
}

fn execute_verified(frames: i64, safe_tuned: bool) -> Result<i64, i32> {
    let mut wire = [0_i64; 64];
    for (b, slot) in wire.iter_mut().enumerate() {
        *slot = (((b as i64) * 37) + 19) & 255;
    }

    let mut ring = [0_i64; RING_CAP];
    let mut head: usize = 0;
    let mut live_len: usize = 0;
    let mut rng = INITIAL_SEED;
    let mut rolling: i64 = 0;

    for i in 0..frames {
        rng = next_rng(rng);
        let start_i = ((rng >> 4) & 7) * 4;
        let slice_i = ((rng >> 10) & 7) + 4;
        if !contract_wire_range_valid(TOTAL_WIRE_LEN, start_i, slice_i) {
            return Err(11);
        }
        let end_i = start_i + slice_i;
        if !contract_slice_len_conserved(start_i, end_i, slice_i) {
            return Err(12);
        }

        let start = start_i as usize;
        let slice_len = slice_i as usize;
        let tag = ((rng >> 16) ^ ((i * 73) & MASK30)) & 255;
        let mut payload_acc = tag;
        for k in 0..slice_len {
            payload_acc = ((payload_acc * 33) + wire[start + k] + (k as i64)) & MASK30;
        }

        let old_head = head;
        let old_len = live_len;
        let next_head = contract_ring_next_head(old_head, old_len, RING_CAP);
        let write_slot: usize;
        let mut evicted: i64 = 0;
        let next_len: usize;
        if old_len < RING_CAP {
            write_slot = (old_head + old_len) & RING_MASK;
            next_len = old_len + 1;
        } else {
            write_slot = old_head;
            evicted = ring[old_head];
            next_len = RING_CAP;
        }
        if !safe_tuned && !contract_ring_post(old_head, old_len, next_head, next_len, RING_CAP) {
            return Err(13);
        }

        ring[write_slot] = payload_acc;
        head = next_head;
        live_len = next_len;
        rolling = ((rolling * 7) + payload_acc + (evicted * 3) + (head as i64) + (live_len as i64)) & MASK30;
    }

    let mut chk = mix60(0, rolling);
    chk = mix60(chk, head as i64);
    chk = mix60(chk, live_len as i64);
    for m in 0..live_len {
        let slot = (head + m) & RING_MASK;
        chk = mix60(chk, ring[slot]);
    }
    Ok(chk)
}

fn main() {
    let argv: Vec<String> = env::args().collect();
    let frames: i64 = argv.get(1).and_then(|s| s.parse().ok()).unwrap_or(DEFAULT_FRAMES);
    let safe_tuned = argv.get(2).map(|s| s == "safe-tuned").unwrap_or(false);
    if frames < 1 {
        std::process::exit(2);
    }

    if contract_wire_range_valid(64, 3, 8)
        || contract_wire_range_valid(64, -4, 8)
        || contract_wire_range_valid(64, 56, 12)
        || contract_slice_len_conserved(8, 20, 11)
        || !contract_wire_range_valid(64, 12, 16)
    {
        std::process::exit(3);
    }

    let t0 = Instant::now();
    let chk_base = execute_baseline(frames);
    let base_ns = t0.elapsed().as_nanos() as u64;

    let t1 = Instant::now();
    let chk_ver = match execute_verified(frames, safe_tuned) {
        Ok(v) => v,
        Err(code) => std::process::exit(code),
    };
    let ver_ns = t1.elapsed().as_nanos() as u64;

    if chk_base != chk_ver {
        std::process::exit(4);
    }

    println!(
        "METRICS {{\"baseline_kernel_ns\":{},\"verified_kernel_ns\":{},\"frames\":{}}}",
        base_ns, ver_ns, frames
    );
    println!("{}", chk_ver);
}
