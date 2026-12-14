const std = @import("std");

const MASK30: i64 = 1073741823;
const MASK60: i64 = 1152921504606846975;
const INITIAL_SEED: i64 = 20261214;
const TOTAL_WIRE_LEN: i64 = 64;
const RING_CAP: usize = 64;
const RING_MASK: usize = 63;
const DEFAULT_FRAMES: i64 = 200000;

inline fn nextRng(state: i64) i64 {
    return ((state * 1103515245) + 12345) & MASK30;
}

inline fn mix60(acc: i64, val: i64) i64 {
    return ((acc * 5) + (val & MASK60) + 1442695041) & MASK60;
}

noinline fn contractWireRangeValid(total_len: i64, start: i64, slice_len: i64) bool {
    if (total_len < 0 or start < 0 or slice_len < 0) return false;
    if (start > total_len or slice_len > total_len - start) return false;
    return (start & 3) == 0;
}

noinline fn contractSliceLenConserved(start: i64, end_idx: i64, out_len: i64) bool {
    return start >= 0 and end_idx >= start and out_len == (end_idx - start) and out_len >= 0;
}

noinline fn contractRingNextHead(head: usize, live_len: usize, cap: usize) usize {
    if (live_len < cap) return head;
    const next = head + 1;
    return if (next == cap) 0 else next; // T0E_SEED_SITE
}

noinline fn contractRingPost(old_head: usize, old_len: usize, new_head: usize, new_len: usize, cap: usize) bool {
    if (cap == 0 or new_head >= cap or new_len > cap) return false;
    if (old_len < cap) {
        return new_head == old_head and new_len == old_len + 1;
    }
    const exp_head: usize = if (old_head + 1 == cap) 0 else old_head + 1;
    return new_len == cap and new_head == exp_head;
}

fn executeBaseline(frames: i64) i64 {
    var wire: [64]i64 = undefined;
    for (0..64) |b| {
        const bi: i64 = @intCast(b);
        wire[b] = ((bi * 37) + 19) & 255;
    }

    var ring = [_]i64{0} ** RING_CAP;
    var head: usize = 0;
    var live_len: usize = 0;
    var rng: i64 = INITIAL_SEED;
    var rolling: i64 = 0;

    var i: i64 = 0;
    while (i < frames) : (i += 1) {
        rng = nextRng(rng);
        const start: usize = @intCast(((rng >> 4) & 7) * 4);
        const slice_len: usize = @intCast(((rng >> 10) & 7) + 4);
        const tag: i64 = ((rng >> 16) ^ ((i * 73) & MASK30)) & 255;
        var payload_acc: i64 = tag;
        for (0..slice_len) |k| {
            const ki: i64 = @intCast(k);
            payload_acc = ((payload_acc * 33) + wire[start + k] + ki) & MASK30;
        }

        var write_slot: usize = 0;
        var evicted: i64 = 0;
        if (live_len < RING_CAP) {
            write_slot = (head + live_len) & RING_MASK;
            live_len += 1;
        } else {
            write_slot = head;
            evicted = ring[head];
            head = if (head + 1 == RING_CAP) 0 else head + 1;
        }
        ring[write_slot] = payload_acc;
        const hi: i64 = @intCast(head);
        const li: i64 = @intCast(live_len);
        rolling = ((rolling * 7) + payload_acc + (evicted * 3) + hi + li) & MASK30;
    }

    var chk = mix60(0, rolling);
    chk = mix60(chk, @intCast(head));
    chk = mix60(chk, @intCast(live_len));
    for (0..live_len) |m| {
        const slot = (head + m) & RING_MASK;
        chk = mix60(chk, ring[slot]);
    }
    return chk;
}

fn executeVerified(frames: i64, safe_tuned: bool) !i64 {
    var wire: [64]i64 = undefined;
    for (0..64) |b| {
        const bi: i64 = @intCast(b);
        wire[b] = ((bi * 37) + 19) & 255;
    }

    var ring = [_]i64{0} ** RING_CAP;
    var head: usize = 0;
    var live_len: usize = 0;
    var rng: i64 = INITIAL_SEED;
    var rolling: i64 = 0;

    var i: i64 = 0;
    while (i < frames) : (i += 1) {
        rng = nextRng(rng);
        const start_i = ((rng >> 4) & 7) * 4;
        const slice_i = ((rng >> 10) & 7) + 4;
        if (!contractWireRangeValid(TOTAL_WIRE_LEN, start_i, slice_i)) return error.InvalidWireRange;
        if (!contractSliceLenConserved(start_i, start_i + slice_i, slice_i)) return error.InvalidSliceLen;

        const start: usize = @intCast(start_i);
        const slice_len: usize = @intCast(slice_i);
        const tag: i64 = ((rng >> 16) ^ ((i * 73) & MASK30)) & 255;
        var payload_acc: i64 = tag;
        for (0..slice_len) |k| {
            const ki: i64 = @intCast(k);
            payload_acc = ((payload_acc * 33) + wire[start + k] + ki) & MASK30;
        }

        const old_head = head;
        const old_len = live_len;
        const next_head = contractRingNextHead(old_head, old_len, RING_CAP);
        var write_slot: usize = 0;
        var evicted: i64 = 0;
        var next_len: usize = RING_CAP;
        if (old_len < RING_CAP) {
            write_slot = (old_head + old_len) & RING_MASK;
            next_len = old_len + 1;
        } else {
            write_slot = old_head;
            evicted = ring[old_head];
        }
        if (!safe_tuned and !contractRingPost(old_head, old_len, next_head, next_len, RING_CAP)) {
            return error.InvalidRingPost;
        }

        ring[write_slot] = payload_acc;
        head = next_head;
        live_len = next_len;
        const hi: i64 = @intCast(head);
        const li: i64 = @intCast(live_len);
        rolling = ((rolling * 7) + payload_acc + (evicted * 3) + hi + li) & MASK30;
    }

    var chk = mix60(0, rolling);
    chk = mix60(chk, @intCast(head));
    chk = mix60(chk, @intCast(live_len));
    for (0..live_len) |m| {
        const slot = (head + m) & RING_MASK;
        chk = mix60(chk, ring[slot]);
    }
    return chk;
}

pub fn main() !void {
    var gpa = std.heap.GeneralPurposeAllocator(.{}){};
    defer _ = gpa.deinit();
    const args = try std.process.argsAlloc(gpa.allocator());
    defer std.process.argsFree(gpa.allocator(), args);

    var frames: i64 = DEFAULT_FRAMES;
    if (args.len >= 2) {
        frames = try std.fmt.parseInt(i64, args[1], 10);
    }
    const safe_tuned = args.len >= 3 and std.mem.eql(u8, args[2], "safe-tuned");
    if (frames < 1) std.process.exit(2);

    if (contractWireRangeValid(64, 3, 8) or
        contractWireRangeValid(64, -4, 8) or
        contractWireRangeValid(64, 56, 12) or
        contractSliceLenConserved(8, 20, 11) or
        !contractWireRangeValid(64, 12, 16))
    {
        std.process.exit(3);
    }

    var timer = try std.time.Timer.start();
    const chk_base = executeBaseline(frames);
    const base_ns = timer.read();

    timer.reset();
    const chk_ver = executeVerified(frames, safe_tuned) catch std.process.exit(11);
    const ver_ns = timer.read();

    if (chk_base != chk_ver) std.process.exit(4);

    var out_buf: [256]u8 = undefined;
    const msg = try std.fmt.bufPrint(
        &out_buf,
        "METRICS {{\"baseline_kernel_ns\":{d},\"verified_kernel_ns\":{d},\"frames\":{d}}}\n{d}\n",
        .{ base_ns, ver_ns, frames, chk_ver },
    );
    try std.fs.File.stdout().writeAll(msg);
}
