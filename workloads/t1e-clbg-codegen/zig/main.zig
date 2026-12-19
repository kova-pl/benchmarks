const std = @import("std");
const c = @cImport({
    @cInclude("time.h");
    @cInclude("stdio.h");
});
const alloc = std.heap.page_allocator;
fn now() u64 {
    var ts: c.struct_timespec = undefined;
    if (c.clock_gettime(c.CLOCK_MONOTONIC, &ts) != 0) @panic("clock");
    return @intCast(ts.tv_sec * 1000000000 + ts.tv_nsec);
}
const Node = struct { left: ?*Node = null, right: ?*Node = null };
fn tree(pool: std.mem.Allocator, d: usize) *Node {
    const p = pool.create(Node) catch @panic("tree allocation");
    p.* = if (d == 0) .{} else .{ .left = tree(pool, d - 1), .right = tree(pool, d - 1) };
    return p;
}
fn check(p: *Node) usize {
    return if (p.left) |l| 1 + check(l) + check(p.right.?) else 1;
}
fn trees(depth: usize) usize {
    var batch = std.heap.ArenaAllocator.init(alloc);
    defer batch.deinit();
    var live = std.heap.ArenaAllocator.init(alloc);
    defer live.deinit();
    var total = check(tree(batch.allocator(), depth + 1));
    _ = batch.reset(.retain_capacity);
    const root = tree(live.allocator(), depth);
    var d: usize = 4;
    while (d <= depth) : (d += 2) {
        const count = @as(usize, 1) << @intCast(depth - d + 4);
        for (0..count) |_| total += check(tree(batch.allocator(), d));
        _ = batch.reset(.retain_capacity);
    }
    return total + check(root);
}
const Flips = struct { sum: i64, best: usize };
fn fannkuch(n: usize) Flips {
    var perm = [_]usize{ 0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10 };
    var count = [_]usize{0} ** 11;
    var sum: i64 = 0;
    var best: usize = 0;
    var sign: i64 = 1;
    while (true) {
        var p = perm;
        var flips: usize = 0;
        while (p[0] != 0) : (flips += 1) std.mem.reverse(usize, p[0 .. p[0] + 1]);
        sum += sign * @as(i64, @intCast(flips));
        sign = -sign;
        best = @max(best, flips);
        var k: usize = 1;
        while (k < n) : (k += 1) {
            const first = perm[0];
            std.mem.copyForwards(usize, perm[0..k], perm[1 .. k + 1]);
            perm[k] = first;
            count[k] += 1;
            if (count[k] <= k) break;
            count[k] = 0;
        }
        if (k == n) return .{ .sum = sum, .best = best };
    }
}
const Body = struct { x: [3]f64, v: [3]f64, mass: f64 };
fn nbody(steps: usize) i64 {
    var p = [_]Body{
        .{ .x = .{ 0.0, 0.0, 0.0 }, .v = .{ 0.0, 0.0, 0.0 }, .mass = 39.47841760435743 },
        .{ .x = .{ 4.841431442464721, -1.1603200440274284, -0.10362204447112311 }, .v = .{ 0.606326392995832, 2.81198684491626, -0.02521836165988763 }, .mass = 0.03769367487038949 },
        .{ .x = .{ 8.34336671824458, 4.124798564124305, -0.4035234171143214 }, .v = .{ -1.0107743461787924, 1.8256623712304119, 0.008415761376584154 }, .mass = 0.011286326131968767 },
        .{ .x = .{ 12.894369562139131, -15.111151401698631, -0.22330757889265573 }, .v = .{ 1.0827910064415354, 0.8687130181696082, -0.010832637401363636 }, .mass = 0.0017237240570597112 },
        .{ .x = .{ 15.379697114850917, -25.919314609987964, 0.17925877295037118 }, .v = .{ 0.979090732243898, 0.5946989986476762, -0.034755955504078104 }, .mass = 0.0020336868699246304 },
    };
    for (0..3) |k| {
        var momentum: f64 = 0;
        for (p[1..]) |b| momentum += b.v[k] * b.mass;
        p[0].v[k] = -momentum / p[0].mass;
    }
    var energy: f64 = 0;
    for (0..steps + 1) |step| {
        for (&p, 0..) |*a, i| {
            for (p[i + 1 ..]) |*b| {
                var delta: [3]f64 = undefined;
                var r2: f64 = 0;
                for (0..3) |k| {
                    delta[k] = a.x[k] - b.x[k];
                    r2 += delta[k] * delta[k];
                }
                if (step == steps) {
                    energy -= a.mass * b.mass / @sqrt(r2);
                    continue;
                }
                const mag = 0.01 / (r2 * @sqrt(r2));
                for (delta, 0..) |x, k| {
                    a.v[k] -= x * b.mass * mag;
                    b.v[k] += x * a.mass * mag;
                }
            }
            for (a.v, 0..) |v, k| {
                if (step == steps) {
                    energy += 0.5 * a.mass * v * v;
                } else {
                    a.x[k] += 0.01 * v;
                }
            }
        }
    }
    return @intFromFloat(energy * 1e9);
}
fn multiply(src: []const f64, dst: []f64, transpose: bool) void {
    for (dst, 0..) |*out, i| {
        var sum: f64 = 0;
        for (src, 0..) |x, j| {
            const s = i + j;
            const row = if (transpose) j else i;
            sum += x / @as(f64, @floatFromInt(s * (s + 1) / 2 + row + 1));
        }
        out.* = sum;
    }
}
fn spectral(n: usize) i64 {
    var u = [_]f64{1} ** 2000;
    var v: [2000]f64 = undefined;
    var tmp: [2000]f64 = undefined;
    for (0..10) |_| {
        multiply(u[0..n], tmp[0..n], false);
        multiply(tmp[0..n], v[0..n], true);
        multiply(v[0..n], tmp[0..n], false);
        multiply(tmp[0..n], u[0..n], true);
    }
    var uv: f64 = 0;
    var vv: f64 = 0;
    for (0..n) |i| {
        uv += u[i] * v[i];
        vv += v[i] * v[i];
    }
    return @intFromFloat(@sqrt(uv / vv) * 1e9);
}
const offset: u64 = 14695981039346656037;
fn fold(h: u64, v: u64) u64 {
    return (h ^ v) *% 1099511628211;
}
const Buffer = std.ArrayList(u8);
fn extension(dst: *Buffer, len: usize) void {
    if (len < 15) return;
    var n = len - 15;
    while (n >= 255) : (n -= 255) dst.appendAssumeCapacity(255);
    dst.appendAssumeCapacity(@intCast(n));
}
fn compress(data: []const u8, dst: *Buffer) void {
    var table = [_]usize{std.math.maxInt(usize)} ** 65536;
    var i: usize = 0;
    var anchor: usize = 0;
    while (true) {
        var m: usize = 4;
        var distance: usize = 0;
        if (i + 12 <= data.len) {
            const w = std.mem.readInt(u32, data[i..][0..4], .little);
            const key = (w *% 2654435761) >> 16;
            const prev = table[key];
            table[key] = i;
            if (prev > i or i - prev > 65535 or std.mem.readInt(u32, data[prev..][0..4], .little) != w) {
                i += 1;
                continue;
            }
            distance = i - prev;
            while (i + m < data.len - 5 and data[i + m] == data[prev + m]) m += 1;
        } else i = data.len;
        const lit = i - anchor;
        dst.appendAssumeCapacity(@intCast(@as(usize, @min(lit, 15)) * 16 + @min(m - 4, 15)));
        extension(dst, lit);
        dst.appendSliceAssumeCapacity(data[anchor..i]);
        if (i == data.len) return;
        dst.appendAssumeCapacity(@truncate(distance));
        dst.appendAssumeCapacity(@intCast(distance >> 8));
        extension(dst, m - 4);
        i += m;
        anchor = i;
    }
}
fn length(src: []const u8, pos: *usize, initial: usize) usize {
    var n = initial;
    if (n == 15) {
        while (true) {
            const b = src[pos.*];
            pos.* += 1;
            n += b;
            if (b != 255) break;
        }
    }
    return n;
}
fn decompress(src: []const u8, dst: *Buffer) void {
    var i: usize = 0;
    while (i < src.len) {
        const token = src[i];
        i += 1;
        const lit = length(src, &i, token >> 4);
        dst.appendSliceAssumeCapacity(src[i .. i + lit]);
        i += lit;
        if (i == src.len) break;
        const dist = std.mem.readInt(u16, src[i..][0..2], .little);
        i += 2;
        const m = 4 + length(src, &i, token & 15);
        for (0..m) |_| dst.appendAssumeCapacity(dst.items[dst.items.len - dist]);
    }
}
fn block(size: usize) !u64 {
    const data = try alloc.alloc(u8, size);
    defer alloc.free(data);
    for (0..size / 64) |i| {
        std.mem.writeInt(u32, data[i * 64 ..][0..4], @intCast(i), .little);
        @memcpy(data[i * 64 + 4 ..][0..60], "The swift fox crosses the river. {\"type\":\"event\",\"ok\":true}\n");
    }
    var encoded = try Buffer.initCapacity(alloc, size + size / 255 + 16);
    defer encoded.deinit(alloc);
    var decoded = try Buffer.initCapacity(alloc, size);
    defer decoded.deinit(alloc);
    compress(data, &encoded);
    decompress(encoded.items, &decoded);
    if (!std.mem.eql(u8, data, decoded.items)) return error.Roundtrip;
    var h = offset;
    for (decoded.items) |b| h = fold(h, b);
    return fold(fold(offset, encoded.items.len), h);
}
pub export fn main(argc: c_int, argv: [*][*:0]u8) c_int {
    var small = false;
    if (argc != 1) {
        if (argc != 3 or !std.mem.eql(u8, std.mem.span(argv[1]), "--scale")) return 2;
        small = std.mem.eql(u8, std.mem.span(argv[2]), "small");
        if (!small and !std.mem.eql(u8, std.mem.span(argv[2]), "default")) return 2;
    }
    const size: usize = if (small) 262144 else 4194304;
    const a = now();
    const t = trees(if (small) 12 else 16);
    const b = now();
    const f = fannkuch(if (small) 9 else 11);
    const cc = now();
    const e = nbody(if (small) 100000 else 5000000);
    const d = now();
    const s = spectral(if (small) 250 else 2000);
    const g = now();
    const lz = block(size) catch return 3;
    const end = now();
    var h = offset;
    for ([_]u64{ t, @bitCast(f.sum), f.best, @bitCast(e), @bitCast(s), lz }) |v| h = fold(h, v);
    var buf: [1024]u8 = undefined;
    const line = std.fmt.bufPrintZ(&buf, "METRICS {{\"wall_ns\":{d},\"binary_trees_ns\":{d},\"fannkuch_ns\":{d},\"nbody_ns\":{d},\"spectral_ns\":{d},\"lz4_ns\":{d},\"lz4_mib_s\":{d},\"binary_trees\":{d},\"fannkuch\":{d},\"max_flips\":{d},\"nbody\":{d},\"spectral\":{d},\"lz4\":{d}}}\n{d}", .{ end - a, b - a, cc - b, d - cc, g - d, end - g, size * 1000000000 / (end - g) / 1048576, t, @as(u64, @intCast(f.sum)), f.best, e, @as(u64, @intCast(s)), lz, h }) catch return 4;
    _ = c.puts(line.ptr);
    return 0;
}
