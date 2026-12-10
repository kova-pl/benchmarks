//! T1-B Dispatch, Generator, Context, and Value-Semantic Error Suite — Rust.
#![forbid(unsafe_code)]

use std::cell::Cell;
use std::env;
use std::hint::black_box;
use std::process;
use std::time::Instant;

const MASK30: i64 = 0x3FFF_FFFF;
const MASK60: i64 = 0x0FFF_FFFF_FFFF_FFFF;
const INITIAL_SEED: i64 = 20_261_210;
const INIT_ACC: i64 = 17_777;
const TABLE_LEN: usize = 4096;
const TABLE_MASK: usize = 4095;
const CTX_SALT_VAL: i64 = 97;
const CTX_EPOCH_VAL: i64 = 2026;
const ERR_1PCT_THRESHOLD: i64 = 655;
const ERR_50PCT_THRESHOLD: i64 = 32_768;

thread_local! {
    static TLS_CTX: Cell<(i64, i64)> = const { Cell::new((0, 0)) };
}

trait Step {
    fn step(&self, val: i64, i: i64) -> i64;
}

struct Engine0;
struct Engine1;
struct Engine2;
struct Engine3;

#[inline(always)]
fn step_v0(val: i64, i: i64) -> i64 {
    (((val ^ (val >> 7)) * 33) + (i & MASK30) + 19) & MASK30
}

#[inline(always)]
fn step_v1(val: i64, i: i64) -> i64 {
    (((val ^ (val >> 7)) * 37) + (i & MASK30) + 43) & MASK30
}

#[inline(always)]
fn step_v2(val: i64, i: i64) -> i64 {
    (((val ^ (val >> 7)) * 41) + (i & MASK30) + 71) & MASK30
}

#[inline(always)]
fn step_v3(val: i64, i: i64) -> i64 {
    (((val ^ (val >> 7)) * 45) + (i & MASK30) + 109) & MASK30
}

impl Step for Engine0 {
    fn step(&self, val: i64, i: i64) -> i64 {
        step_v0(val, i)
    }
}

impl Step for Engine1 {
    fn step(&self, val: i64, i: i64) -> i64 {
        step_v1(val, i)
    }
}

impl Step for Engine2 {
    fn step(&self, val: i64, i: i64) -> i64 {
        step_v2(val, i)
    }
}

impl Step for Engine3 {
    fn step(&self, val: i64, i: i64) -> i64 {
        step_v3(val, i)
    }
}

#[derive(Clone, Copy)]
enum ClosedEngine {
    V0,
    V1,
    V2,
    V3,
}

impl ClosedEngine {
    #[inline]
    fn step(self, val: i64, i: i64) -> i64 {
        match self {
            Self::V0 => step_v0(val, i),
            Self::V1 => step_v1(val, i),
            Self::V2 => step_v2(val, i),
            Self::V3 => step_v3(val, i),
        }
    }
}

struct StepGen {
    cursor: i64,
    limit: i64,
    state: i64,
}

impl Iterator for StepGen {
    type Item = i64;

    #[inline]
    fn next(&mut self) -> Option<Self::Item> {
        if self.cursor >= self.limit {
            return None;
        }
        let idx = self.cursor;
        self.cursor += 1;
        self.state = (((self.state ^ (self.state >> 5)) * 29) + (idx & MASK30) + 53) & MASK30;
        Some(self.state)
    }
}

#[derive(Clone, Copy)]
struct StepErr {
    code: i64,
}

#[derive(Clone, Copy)]
struct ReqCtx {
    salt: i64,
    epoch: i64,
}

#[inline]
fn next_rng(state: i64) -> i64 {
    ((state * 1_103_515_245) + 12_345) & MASK30
}

#[inline]
fn mix60(acc: i64, val: i64) -> i64 {
    ((acc * 5) + (val & MASK60) + 1_442_695_041) & MASK60
}

#[inline(never)]
fn invoke_dyn(engine: &dyn Step, val: i64, i: i64) -> i64 {
    engine.step(val, i)
}

fn run_direct(iters: i64) -> i64 {
    let mut acc = INIT_ACC;
    for i in 0..iters {
        acc = match i & 3 {
            0 => step_v0(acc, i),
            1 => step_v1(acc, i),
            2 => step_v2(acc, i),
            _ => step_v3(acc, i),
        };
    }
    acc
}

fn run_generic<E: Step>(engine: &E, mut acc: i64, start: i64, end: i64) -> i64 {
    for i in start..end {
        acc = engine.step(acc, i);
    }
    acc
}

fn run_monomorphized(iters: i64) -> i64 {
    let q0 = iters / 4;
    let q1 = (iters * 2) / 4;
    let q2 = (iters * 3) / 4;
    let q3 = iters;
    let mut acc = INIT_ACC;
    acc = run_generic(&Engine0, acc, 0, q0);
    acc = run_generic(&Engine1, acc, q0, q1);
    acc = run_generic(&Engine2, acc, q1, q2);
    acc = run_generic(&Engine3, acc, q2, q3);
    acc
}

fn run_open_dyn_boxed(table: &[Box<dyn Step>], schedule: &[usize], iters: i64) -> i64 {
    let mut acc = INIT_ACC;
    for i in 0..iters {
        let slot = schedule[(i as usize) & TABLE_MASK];
        acc = invoke_dyn(black_box(table[slot].as_ref()), acc, i);
    }
    acc
}

fn run_open_dyn_refs(table: &[&dyn Step; 4], schedule: &[usize], iters: i64) -> i64 {
    let mut acc = INIT_ACC;
    for i in 0..iters {
        let slot = schedule[(i as usize) & TABLE_MASK];
        acc = invoke_dyn(black_box(table[slot]), acc, i);
    }
    acc
}

fn run_closed(table: &[ClosedEngine; 4], schedule: &[usize], iters: i64, safe_tuned: bool) -> i64 {
    let mut acc = INIT_ACC;
    if safe_tuned {
        const MULTS: [i64; 4] = [33, 37, 41, 45];
        const SALTS: [i64; 4] = [19, 43, 71, 109];
        for i in 0..iters {
            let tag = schedule[(i as usize) & TABLE_MASK] & 3;
            acc = (((acc ^ (acc >> 7)) * MULTS[tag]) + (i & MASK30) + SALTS[tag]) & MASK30;
        }
    } else {
        for i in 0..iters {
            let slot = schedule[(i as usize) & TABLE_MASK];
            acc = table[slot].step(acc, i);
        }
    }
    acc
}

fn run_generator(iters: i64) -> i64 {
    let gen = StepGen {
        cursor: 0,
        limit: iters,
        state: INIT_ACC,
    };
    let mut acc = INIT_ACC;
    for y in gen {
        acc = (((acc ^ (y >> 3)) * 17) + y + 11) & MASK30;
    }
    acc
}

#[inline(never)]
fn ctx_leaf_tls(acc: i64, i: i64) -> i64 {
    let (salt, epoch) = TLS_CTX.with(Cell::get);
    (((acc ^ (acc >> 6)) * 31) + ((i + epoch) & MASK30) + salt) & MASK30
}

#[inline(never)]
fn ctx_mid_tls(acc: i64, i: i64) -> i64 {
    ctx_leaf_tls(acc, i)
}

#[inline(never)]
fn ctx_outer_tls(acc: i64, i: i64) -> i64 {
    ctx_mid_tls(acc, i)
}

#[inline(never)]
fn ctx_leaf_explicit(ctx: ReqCtx, acc: i64, i: i64) -> i64 {
    (((acc ^ (acc >> 6)) * 31) + ((i + ctx.epoch) & MASK30) + ctx.salt) & MASK30
}

#[inline(never)]
fn ctx_mid_explicit(ctx: ReqCtx, acc: i64, i: i64) -> i64 {
    ctx_leaf_explicit(ctx, acc, i)
}

#[inline(never)]
fn ctx_outer_explicit(ctx: ReqCtx, acc: i64, i: i64) -> i64 {
    ctx_mid_explicit(ctx, acc, i)
}

fn run_context(iters: i64, safe_tuned: bool) -> i64 {
    let mut acc = INIT_ACC;
    if safe_tuned {
        let ctx = ReqCtx {
            salt: CTX_SALT_VAL,
            epoch: CTX_EPOCH_VAL,
        };
        for i in 0..iters {
            acc = ctx_outer_explicit(black_box(ctx), acc, i);
        }
    } else {
        TLS_CTX.with(|c| c.set((CTX_SALT_VAL, CTX_EPOCH_VAL)));
        for i in 0..iters {
            acc = ctx_outer_tls(acc, i);
        }
    }
    acc
}

#[inline]
fn err_slot(i: i64) -> i64 {
    (((i & 65_535) * 40_503) + ((i >> 16) * 257)) & 65_535
}

#[inline(never)]
fn try_inner(acc: i64, i: i64, threshold: i64) -> Result<i64, StepErr> {
    let slot = err_slot(i);
    if slot < threshold {
        return Err(StepErr {
            code: (slot & 127) + 1,
        });
    }
    Ok((((acc ^ (acc >> 7)) * 33) + (i & MASK30) + 23) & MASK30)
}

#[inline(never)]
fn try_outer(acc: i64, i: i64, threshold: i64) -> Result<i64, StepErr> {
    let v = try_inner(acc, i, threshold)?;
    Ok(((v ^ 0x55) + 7) & MASK30)
}

fn run_error_branch(iters: i64, threshold: i64) -> (i64, i64) {
    let mut acc = INIT_ACC;
    let mut errs = 0_i64;
    for i in 0..iters {
        match try_outer(acc, i, threshold) {
            Ok(w) => {
                acc = ((acc + w) ^ (i & 255)) & MASK30;
            }
            Err(e) => {
                errs += 1;
                acc = (((acc ^ e.code) * 3) + 29) & MASK30;
            }
        }
    }
    (acc, errs)
}

fn main() {
    let args: Vec<String> = env::args().collect();
    let iters: i64 = args
        .get(1)
        .and_then(|s| s.parse().ok())
        .unwrap_or(2_000_000);
    let track = args.get(2).map(String::as_str).unwrap_or("idiomatic");
    let safe_tuned = track == "safe-tuned";
    if iters < 4 {
        process::exit(2);
    }

    let t_total = Instant::now();

    let mut pred = vec![0_usize; TABLE_LEN];
    let mut shuf = vec![0_usize; TABLE_LEN];
    for k in 0..TABLE_LEN {
        pred[k] = k & 3;
        shuf[k] = k & 3;
    }
    let mut rng = INITIAL_SEED;
    for idx in (1..TABLE_LEN).rev() {
        rng = next_rng(rng);
        let j = (rng as usize) % (idx + 1);
        shuf.swap(idx, j);
    }

    let e0 = Engine0;
    let e1 = Engine1;
    let e2 = Engine2;
    let e3 = Engine3;
    let open_refs: [&dyn Step; 4] = [&e0, &e1, &e2, &e3];
    let open_boxed: Vec<Box<dyn Step>> = if safe_tuned {
        Vec::new()
    } else {
        vec![
            Box::new(Engine0),
            Box::new(Engine1),
            Box::new(Engine2),
            Box::new(Engine3),
        ]
    };
    let closed_table = [
        ClosedEngine::V0,
        ClosedEngine::V1,
        ClosedEngine::V2,
        ClosedEngine::V3,
    ];

    let d_direct = run_direct(iters);
    let d_mono = run_monomorphized(iters);

    let t_pred = Instant::now();
    let d_dyn_pred = if safe_tuned {
        run_open_dyn_refs(&open_refs, &pred, iters)
    } else {
        run_open_dyn_boxed(&open_boxed, &pred, iters)
    };
    let dyn_pred_ns = t_pred.elapsed().as_nanos() as u64;

    let t_shuf = Instant::now();
    let d_dyn_shuf = if safe_tuned {
        run_open_dyn_refs(&open_refs, &shuf, iters)
    } else {
        run_open_dyn_boxed(&open_boxed, &shuf, iters)
    };
    let dyn_shuf_ns = t_shuf.elapsed().as_nanos() as u64;

    let d_closed = run_closed(&closed_table, &shuf, iters, safe_tuned);
    let d_gen = run_generator(iters);
    let d_ctx = run_context(iters, safe_tuned);

    let t_e1 = Instant::now();
    let (d_err1, err1_count) = run_error_branch(iters, ERR_1PCT_THRESHOLD);
    let err1_ns = t_e1.elapsed().as_nanos() as u64;

    let t_e50 = Instant::now();
    let (d_err50, err50_count) = run_error_branch(iters, ERR_50PCT_THRESHOLD);
    let err50_ns = t_e50.elapsed().as_nanos() as u64;

    if d_direct != d_dyn_pred || d_dyn_shuf != d_closed {
        process::exit(3);
    }

    let wall_ns = t_total.elapsed().as_nanos() as u64;
    let total_ops = (iters as f64) * 9.0;
    let ns_per_op = (wall_ns as f64) / total_ops;
    let mispredict_ratio = (dyn_shuf_ns as f64) / (dyn_pred_ns.max(1) as f64);
    let err1_ns_per_op = (err1_ns as f64) / (iters as f64);
    let err50_ns_per_op = (err50_ns as f64) / (iters as f64);

    let alloc_count: u64 = if safe_tuned { 2 } else { 7 };
    let alloc_bytes: u64 = if safe_tuned {
        (TABLE_LEN * std::mem::size_of::<usize>() * 2) as u64
    } else {
        (TABLE_LEN * std::mem::size_of::<usize>() * 2 + 4 * 16 + 64) as u64
    };

    let mut chk = 0_i64;
    for v in [
        d_direct,
        d_mono,
        d_dyn_pred,
        d_dyn_shuf,
        d_closed,
        d_gen,
        d_ctx,
        d_err1,
        err1_count,
        d_err50,
        err50_count,
    ] {
        chk = mix60(chk, v);
    }

    println!(
        "METRICS {{\"wall_ns\":{},\"ns_per_op\":{:.4},\"branch_mispredict_ratio\":{:.4},\"err_1pct_ns_per_op\":{:.4},\"err_50pct_ns_per_op\":{:.4},\"alloc_count\":{},\"alloc_bytes\":{}}}",
        wall_ns, ns_per_op, mispredict_ratio, err1_ns_per_op, err50_ns_per_op, alloc_count, alloc_bytes
    );
    println!("{}", chk);
}
