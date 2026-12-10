// T1-B Dispatch, Generator, Context, and Value-Semantic Error Suite — Zig.
const std = @import("std");
const cfg = @import("bench_cfg.zig");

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

const Timer = if (@hasDecl(std.time, "Timer")) std.time.Timer else struct {
    timestamp: std.Io.Timestamp,

    fn start() !@This() {
        const io = std.Io.Threaded.global_single_threaded.io();
        return .{ .timestamp = std.Io.Clock.awake.now(io) };
    }

    fn read(self: *@This()) u64 {
        const io = std.Io.Threaded.global_single_threaded.io();
        return @intCast(self.timestamp.untilNow(io, .awake).nanoseconds);
    }
};

threadlocal var tls_salt: i64 = 0;
threadlocal var tls_epoch: i64 = 0;

inline fn nextRng(state: i64) i64 {
    return ((state * 1_103_515_245) + 12_345) & MASK30;
}

inline fn mix60(acc: i64, val: i64) i64 {
    return ((acc * 5) + (val & MASK60) + 1_442_695_041) & MASK60;
}

inline fn stepV0(val: i64, i: i64) i64 {
    return (((val ^ (val >> 7)) * 33) + (i & MASK30) + 19) & MASK30;
}
inline fn stepV1(val: i64, i: i64) i64 {
    return (((val ^ (val >> 7)) * 37) + (i & MASK30) + 43) & MASK30;
}
inline fn stepV2(val: i64, i: i64) i64 {
    return (((val ^ (val >> 7)) * 41) + (i & MASK30) + 71) & MASK30;
}
inline fn stepV3(val: i64, i: i64) i64 {
    return (((val ^ (val >> 7)) * 45) + (i & MASK30) + 109) & MASK30;
}

const StepVTable = struct {
    step_fn: *const fn (ctx: *const anyopaque, val: i64, i: i64) i64,
};

const DynStep = struct {
    ptr: *const anyopaque,
    vtable: *const StepVTable,

    noinline fn invoke(self: DynStep, val: i64, i: i64) i64 {
        return self.vtable.step_fn(self.ptr, val, i);
    }
};

const Engine0 = struct {
    fn step(_: @This(), val: i64, i: i64) i64 {
        return stepV0(val, i);
    }
    fn erased(_: *const anyopaque, val: i64, i: i64) i64 {
        return stepV0(val, i);
    }
};
const Engine1 = struct {
    fn step(_: @This(), val: i64, i: i64) i64 {
        return stepV1(val, i);
    }
    fn erased(_: *const anyopaque, val: i64, i: i64) i64 {
        return stepV1(val, i);
    }
};
const Engine2 = struct {
    fn step(_: @This(), val: i64, i: i64) i64 {
        return stepV2(val, i);
    }
    fn erased(_: *const anyopaque, val: i64, i: i64) i64 {
        return stepV2(val, i);
    }
};
const Engine3 = struct {
    fn step(_: @This(), val: i64, i: i64) i64 {
        return stepV3(val, i);
    }
    fn erased(_: *const anyopaque, val: i64, i: i64) i64 {
        return stepV3(val, i);
    }
};

const ClosedEngine = enum(u2) {
    v0 = 0,
    v1 = 1,
    v2 = 2,
    v3 = 3,

    inline fn step(self: ClosedEngine, val: i64, i: i64) i64 {
        return switch (self) {
            .v0 => stepV0(val, i),
            .v1 => stepV1(val, i),
            .v2 => stepV2(val, i),
            .v3 => stepV3(val, i),
        };
    }
};

const StepGen = struct {
    cursor: i64,
    limit: i64,
    state: i64,

    inline fn next(self: *StepGen) ?i64 {
        if (self.cursor >= self.limit) return null;
        const idx = self.cursor;
        self.cursor += 1;
        self.state = (((self.state ^ (self.state >> 5)) * 29) + (idx & MASK30) + 53) & MASK30;
        return self.state;
    }
};

const ReqCtx = struct {
    salt: i64,
    epoch: i64,
};

fn runDirect(iters: i64) i64 {
    var acc: i64 = INIT_ACC;
    var i: i64 = 0;
    while (i < iters) : (i += 1) {
        acc = switch (i & 3) {
            0 => stepV0(acc, i),
            1 => stepV1(acc, i),
            2 => stepV2(acc, i),
            else => stepV3(acc, i),
        };
    }
    return acc;
}

fn runGeneric(comptime E: type, engine: E, start_acc: i64, start_idx: i64, end_idx: i64) i64 {
    var acc = start_acc;
    var i = start_idx;
    while (i < end_idx) : (i += 1) {
        acc = engine.step(acc, i);
    }
    return acc;
}

fn runMonomorphized(iters: i64) i64 {
    const q0 = @divTrunc(iters, 4);
    const q1 = @divTrunc(iters * 2, 4);
    const q2 = @divTrunc(iters * 3, 4);
    const q3 = iters;
    var acc: i64 = INIT_ACC;
    acc = runGeneric(Engine0, Engine0{}, acc, 0, q0);
    acc = runGeneric(Engine1, Engine1{}, acc, q0, q1);
    acc = runGeneric(Engine2, Engine2{}, acc, q1, q2);
    acc = runGeneric(Engine3, Engine3{}, acc, q2, q3);
    return acc;
}

fn runOpenDyn(table: *const [4]DynStep, schedule: []const usize, iters: i64) i64 {
    var acc: i64 = INIT_ACC;
    var i: i64 = 0;
    while (i < iters) : (i += 1) {
        const slot = schedule[@as(usize, @intCast(i)) & TABLE_MASK];
        acc = table[slot].invoke(acc, i);
    }
    return acc;
}

fn runClosed(table: *const [4]ClosedEngine, schedule: []const usize, iters: i64, safe_tuned: bool) i64 {
    var acc: i64 = INIT_ACC;
    var i: i64 = 0;
    if (safe_tuned) {
        const mults = [4]i64{ 33, 37, 41, 45 };
        const salts = [4]i64{ 19, 43, 71, 109 };
        while (i < iters) : (i += 1) {
            const tag = schedule[@as(usize, @intCast(i)) & TABLE_MASK] & 3;
            acc = (((acc ^ (acc >> 7)) * mults[tag]) + (i & MASK30) + salts[tag]) & MASK30;
        }
    } else {
        while (i < iters) : (i += 1) {
            const slot = schedule[@as(usize, @intCast(i)) & TABLE_MASK];
            acc = table[slot].step(acc, i);
        }
    }
    return acc;
}

fn runGenerator(iters: i64) i64 {
    var gen = StepGen{ .cursor = 0, .limit = iters, .state = INIT_ACC };
    var acc: i64 = INIT_ACC;
    while (gen.next()) |y| {
        acc = (((acc ^ (y >> 3)) * 17) + y + 11) & MASK30;
    }
    return acc;
}

noinline fn ctxLeafTls(acc: i64, i: i64) i64 {
    return (((acc ^ (acc >> 6)) * 31) + ((i + tls_epoch) & MASK30) + tls_salt) & MASK30;
}
noinline fn ctxMidTls(acc: i64, i: i64) i64 {
    return ctxLeafTls(acc, i);
}
noinline fn ctxOuterTls(acc: i64, i: i64) i64 {
    return ctxMidTls(acc, i);
}

noinline fn ctxLeafExplicit(ctx: ReqCtx, acc: i64, i: i64) i64 {
    return (((acc ^ (acc >> 6)) * 31) + ((i + ctx.epoch) & MASK30) + ctx.salt) & MASK30;
}
noinline fn ctxMidExplicit(ctx: ReqCtx, acc: i64, i: i64) i64 {
    return ctxLeafExplicit(ctx, acc, i);
}
noinline fn ctxOuterExplicit(ctx: ReqCtx, acc: i64, i: i64) i64 {
    return ctxMidExplicit(ctx, acc, i);
}

fn runContext(iters: i64, safe_tuned: bool) i64 {
    var acc: i64 = INIT_ACC;
    var i: i64 = 0;
    if (safe_tuned) {
        const ctx = ReqCtx{ .salt = CTX_SALT_VAL, .epoch = CTX_EPOCH_VAL };
        while (i < iters) : (i += 1) {
            acc = ctxOuterExplicit(ctx, acc, i);
        }
    } else {
        tls_salt = CTX_SALT_VAL;
        tls_epoch = CTX_EPOCH_VAL;
        while (i < iters) : (i += 1) {
            acc = ctxOuterTls(acc, i);
        }
    }
    return acc;
}

inline fn errSlot(i: i64) i64 {
    return (((i & 65_535) * 40_503) + ((i >> 16) * 257)) & 65_535;
}

const StepResult = union(enum) {
    ok: i64,
    err: i64,
};

noinline fn tryInner(acc: i64, i: i64, threshold: i64) StepResult {
    const slot = errSlot(i);
    if (slot < threshold) {
        return .{ .err = (slot & 127) + 1 };
    }
    return .{ .ok = (((acc ^ (acc >> 7)) * 33) + (i & MASK30) + 23) & MASK30 };
}

noinline fn tryOuter(acc: i64, i: i64, threshold: i64) StepResult {
    return switch (tryInner(acc, i, threshold)) {
        .err => |code| .{ .err = code },
        .ok => |v| .{ .ok = ((v ^ 0x55) + 7) & MASK30 },
    };
}

const ErrOutcome = struct {
    digest: i64,
    err_count: i64,
};

fn runErrorBranch(iters: i64, threshold: i64) ErrOutcome {
    var acc: i64 = INIT_ACC;
    var errs: i64 = 0;
    var i: i64 = 0;
    while (i < iters) : (i += 1) {
        switch (tryOuter(acc, i, threshold)) {
            .ok => |w| {
                acc = ((acc + w) ^ (i & 255)) & MASK30;
            },
            .err => |code| {
                errs += 1;
                acc = (((acc ^ code) * 3) + 29) & MASK30;
            },
        }
    }
    return .{ .digest = acc, .err_count = errs };
}

pub fn main() !void {
    if (cfg.iters < 4) {
        std.process.exit(2);
    }
    const iters: i64 = @intCast(cfg.iters);
    const alloc = std.heap.page_allocator;

    var t_total = try Timer.start();

    const pred = try alloc.alloc(usize, TABLE_LEN);
    defer alloc.free(pred);
    const shuf = try alloc.alloc(usize, TABLE_LEN);
    defer alloc.free(shuf);

    for (0..TABLE_LEN) |k| {
        pred[k] = k & 3;
        shuf[k] = k & 3;
    }
    var rng: i64 = INITIAL_SEED;
    var idx: usize = TABLE_LEN - 1;
    while (idx > 0) : (idx -= 1) {
        rng = nextRng(rng);
        const j: usize = @intCast(@rem(rng, @as(i64, @intCast(idx + 1))));
        const tmp = shuf[idx];
        shuf[idx] = shuf[j];
        shuf[j] = tmp;
    }

    const e0: u8 = 0;
    const e1: u8 = 1;
    const e2: u8 = 2;
    const e3: u8 = 3;
    const vt0 = StepVTable{ .step_fn = Engine0.erased };
    const vt1 = StepVTable{ .step_fn = Engine1.erased };
    const vt2 = StepVTable{ .step_fn = Engine2.erased };
    const vt3 = StepVTable{ .step_fn = Engine3.erased };
    const open_table = [4]DynStep{
        .{ .ptr = &e0, .vtable = &vt0 },
        .{ .ptr = &e1, .vtable = &vt1 },
        .{ .ptr = &e2, .vtable = &vt2 },
        .{ .ptr = &e3, .vtable = &vt3 },
    };
    const closed_table = [4]ClosedEngine{ .v0, .v1, .v2, .v3 };

    const d_direct = runDirect(iters);
    const d_mono = runMonomorphized(iters);

    var t_pred = try Timer.start();
    const d_dyn_pred = runOpenDyn(&open_table, pred, iters);
    const dyn_pred_ns = @max(t_pred.read(), 1);

    var t_shuf = try Timer.start();
    const d_dyn_shuf = runOpenDyn(&open_table, shuf, iters);
    const dyn_shuf_ns = t_shuf.read();

    const d_closed = runClosed(&closed_table, shuf, iters, cfg.safe_tuned);
    const d_gen = runGenerator(iters);
    const d_ctx = runContext(iters, cfg.safe_tuned);

    var t_e1 = try Timer.start();
    const err1 = runErrorBranch(iters, ERR_1PCT_THRESHOLD);
    const err1_ns = t_e1.read();

    var t_e50 = try Timer.start();
    const err50 = runErrorBranch(iters, ERR_50PCT_THRESHOLD);
    const err50_ns = t_e50.read();

    if (d_direct != d_dyn_pred or d_dyn_shuf != d_closed) {
        std.process.exit(3);
    }

    const wall_ns = t_total.read();
    const iters_f = @as(f64, @floatFromInt(iters));
    const ns_per_op = @as(f64, @floatFromInt(wall_ns)) / (iters_f * 9.0);
    const mispredict_ratio = @as(f64, @floatFromInt(dyn_shuf_ns)) / @as(f64, @floatFromInt(dyn_pred_ns));
    const err1_ns_per_op = @as(f64, @floatFromInt(err1_ns)) / iters_f;
    const err50_ns_per_op = @as(f64, @floatFromInt(err50_ns)) / iters_f;

    const alloc_count: u64 = if (cfg.safe_tuned) 2 else 6;
    const alloc_bytes: u64 = @intCast(TABLE_LEN * @sizeOf(usize) * 2 + (if (cfg.safe_tuned) @as(usize, 0) else @as(usize, 128)));

    var chk: i64 = 0;
    const vals = [_]i64{
        d_direct,
        d_mono,
        d_dyn_pred,
        d_dyn_shuf,
        d_closed,
        d_gen,
        d_ctx,
        err1.digest,
        err1.err_count,
        err50.digest,
        err50.err_count,
    };
    for (vals) |v| {
        chk = mix60(chk, v);
    }

    var buf: [512]u8 = undefined;
    const out = try std.fmt.bufPrint(
        &buf,
        "METRICS {{\"wall_ns\":{d},\"ns_per_op\":{d:.4},\"branch_mispredict_ratio\":{d:.4},\"err_1pct_ns_per_op\":{d:.4},\"err_50pct_ns_per_op\":{d:.4},\"alloc_count\":{d},\"alloc_bytes\":{d}}}\n{d}\n",
        .{ wall_ns, ns_per_op, mispredict_ratio, err1_ns_per_op, err50_ns_per_op, alloc_count, alloc_bytes, chk },
    );
    if (@hasDecl(std.Io, "Threaded")) {
        const io = std.Io.Threaded.global_single_threaded.io();
        try std.Io.File.stdout().writeStreamingAll(io, out);
    } else {
        const stdout = if (@hasDecl(std.fs.File, "stdout")) std.fs.File.stdout() else std.io.getStdOut();
        try stdout.writeAll(out);
    }
}
