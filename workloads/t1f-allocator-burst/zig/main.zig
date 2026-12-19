const std = @import("std");
const Allocator = std.mem.Allocator;

extern fn bench_begin() void;
extern fn bench_now() i64;
extern fn bench_sample(ns: i64) void;
extern fn bench_phase(index: i64) void;
extern fn bench_end() void;
extern fn bench_report(hash: u64) void;
extern fn bench_read(hash: u64, data: [*]const u8, len: i64) u64;

var source: [8388864]u8 = undefined;

fn payload(a: Allocator, i: usize, len: usize) []u8 {
    return a.dupe(u8, source[i % 256 ..][0..len]) catch @panic("allocation failed");
}

fn node(a: Allocator, i: usize) []u8 {
    return payload(a, i, 64 + i * 48271 % 4033);
}

fn fold(h: u64, data: []const u8) u64 {
    return bench_read(h, data.ptr, @intCast(data.len));
}

fn produce(a: Allocator, base: usize) [][]u8 {
    const batch = a.alloc([]u8, 32) catch @panic("allocation failed");
    for (batch, 0..) |*item, j| item.* = node(a, base + j);
    return batch;
}

fn consume(a: Allocator, initial: u64, items: [][]u8) u64 {
    var h = initial;
    for (items) |item| {
        h = fold(h, item);
        a.free(item);
    }
    a.free(items);
    return h;
}

pub fn main() !void {
    var args = std.process.args();
    _ = args.next();
    var n: usize = 4096;
    if (args.next()) |flag| {
        if (!std.mem.eql(u8, flag, "--scale")) return error.BadFlag;
        const scale = args.next() orelse return error.MissingScale;
        if (std.mem.eql(u8, scale, "small")) {
            n = 256;
        } else if (!std.mem.eql(u8, scale, "default")) return error.BadScale;
        if (args.next() != null) return error.BadFlag;
    }
    for (&source, 0..) |*byte, i| byte.* = @truncate(i);
    var gpa = std.heap.GeneralPurposeAllocator(.{}){};
    const a = gpa.allocator();
    var arena = std.heap.ArenaAllocator.init(a);
    var h: u64 = 17;
    const b = n / 32;
    bench_begin();
    for (0..4 * n + b) |i| {
        const t = bench_now();
        const len = if (i >= n and i < n + b) 4194304 + i * 48271 % 4194305 else 8192 + i * 48271 % 24577;
        h = fold(h, payload(arena.allocator(), i, len));
        _ = arena.reset(.retain_capacity);
        bench_sample(bench_now() - t);
        if (i + 1 == n) bench_phase(0);
        if (i + 1 == n + b) bench_phase(1);
    }
    bench_phase(2);
    bench_end();
    arena.deinit();

    bench_begin();
    const ring = try a.alloc([]u8, n);
    for (ring, 0..) |*item, i| item.* = node(a, i);
    var state: usize = 17;
    for (n..17 * n) |i| {
        const t = bench_now();
        state = (state * 1103515245 + 12345) & 0x3fffffff;
        const slot = (state >> 12) % n;
        const next = node(a, i);
        a.free(ring[slot]);
        ring[slot] = next;
        h = fold(fold(h, next), ring[(slot + 1) % n]);
        bench_sample(bench_now() - t);
    }
    bench_phase(3);
    h = consume(a, h, ring);
    bench_end();

    bench_begin();
    const kept = try a.alloc([]u8, n);
    for (kept, 0..) |*item, i| {
        const t = bench_now();
        item.* = node(a, 10 * i);
        for (1..10) |j| {
            const tmp = node(a, 10 * i + j);
            h = fold(h, tmp);
            a.free(tmp);
        }
        bench_sample(bench_now() - t);
    }
    bench_phase(4);
    h = consume(a, h, kept);
    bench_end();

    bench_begin();
    for (0..n) |i| {
        const t = bench_now();
        h = consume(a, h, produce(a, 32 * i));
        bench_sample(bench_now() - t);
    }
    bench_phase(5);
    bench_end();
    if (gpa.deinit() == .leak) return error.Leak;
    bench_report(h);
}
