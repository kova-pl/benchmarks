const std = @import("std");

const SEED: u64 = 0x9E3779B97F4A7C15;
const SHA256_IV = [8]u32{
    0x6A09E667, 0xBB67AE85, 0x3C6EF372, 0xA54FF53A,
    0x510E527F, 0x9B05688C, 0x1F83D9AB, 0x5BE0CD19,
};
const SHA256_K = [64]u32{
    0x428A2F98, 0x71374491, 0xB5C0FBCF, 0xE9B5DBA5, 0x3956C25B, 0x59F111F1, 0x923F82A4, 0xAB1C5ED5,
    0xD807AA98, 0x12835B01, 0x243185BE, 0x550C7DC3, 0x72BE5D74, 0x80DEB1FE, 0x9BDC06A7, 0xC19BF174,
    0xE49B69C1, 0xEFBE4786, 0x0FC19DC6, 0x240CA1CC, 0x2DE92C6F, 0x4A7484AA, 0x5CB0A9DC, 0x76F988DA,
    0x983E5152, 0xA831C66D, 0xB00327C8, 0xBF597FC7, 0xC6E00BF3, 0xD5A79147, 0x06CA6351, 0x14292967,
    0x27B70A85, 0x2E1B2138, 0x4D2C6DFC, 0x53380D13, 0x650A7354, 0x766A0ABB, 0x81C2C92E, 0x92722C85,
    0xA2BFE8A1, 0xA81A664B, 0xC24B8B70, 0xC76C51A3, 0xD192E819, 0xD6990624, 0xF40E3585, 0x106AA070,
    0x19A4C116, 0x1E376C08, 0x2748774C, 0x34B0BCB5, 0x391C0CB3, 0x4ED8AA4A, 0x5B9CCA4F, 0x682E6FF3,
    0x748F82EE, 0x78A5636F, 0x84C87814, 0x8CC70208, 0x90BEFFFA, 0xA4506CEB, 0xBEF9A3F7, 0xC67178F2,
};
const BLAKE_PERMUTATION = [16]u32{2, 6, 3, 10, 7, 0, 4, 13, 1, 11, 12, 5, 9, 14, 15, 8};

const Params = struct {
    numeric_rounds: usize,
    sort_keys: usize,
    hash_bytes: usize,
    vm_ops: usize,
};

fn scaleParams(name: []const u8) ?Params {
    if (std.mem.eql(u8, name, "small")) return Params{
        .numeric_rounds = 20_000,
        .sort_keys = 20_000,
        .hash_bytes = 1 << 20,
        .vm_ops = 100_000,
    };
    if (std.mem.eql(u8, name, "default")) return Params{
        .numeric_rounds = 1_000_000,
        .sort_keys = 200_000,
        .hash_bytes = 8 << 20,
        .vm_ops = 1_000_000,
    };
    return null;
}

inline fn mix64(value_in: u64) u64 {
    var value = value_in;
    value ^= value >> 30;
    value *%= 0xBF58476D1CE4E5B9;
    value ^= value >> 27;
    value *%= 0x94D049BB133111EB;
    return value ^ (value >> 31);
}

inline fn xorshift64star(value_in: u64) u64 {
    var value = value_in;
    value ^= value << 13;
    value ^= value >> 7;
    value ^= value << 17;
    return value *% 0x2545F4914F6CDD1D;
}

inline fn rotl64(value: u64, bits: u6) u64 {
    const shift: u6 = bits;
    return (value << shift) | (value >> @intCast(64 - @as(u64, shift)));
}

fn numericChecksum(rounds: usize) u64 {
    var matrix_a: [64]u64 = undefined;
    var matrix_b: [64]u64 = undefined;
    for (0..64) |i| {
        matrix_a[i] = mix64(SEED ^ (@as(u64, @intCast(i)) *% 0xA24BAED4963EE407));
        matrix_b[i] = mix64(SEED ^ 0x9FB21C651E98DF25 ^ (@as(u64, @intCast(i)) *% 0xC2B2AE3D27D4EB4F));
    }
    var state: u64 = SEED ^ 0x243F6A8885A308D3;
    var fnv: u64 = 0xCBF29CE484222325;
    var sip: u64 = 0x736F6D6570736575;
    var dot_acc: u64 = 0;
    for (0..rounds) |_| {
        state = xorshift64star(state);
        fnv = (fnv ^ state) *% 0x100000001B3;
        sip = rotl64(sip ^ state ^ rotl64(state, 17), 13);
        sip *%= 0x9E3779B97F4A7C15;
        const row: usize = @intCast((state >> 32) & 7);
        const col: usize = @intCast((state >> 40) & 7);
        var dot: u64 = 0;
        inline for (0..8) |k| {
            dot +%= matrix_a[row * 8 + k] *% matrix_b[k * 8 + col];
        }
        const a_index: usize = @intCast((state >> 48) & 63);
        const b_index: usize = @intCast((state >> 56) & 63);
        matrix_a[a_index] ^= dot ^ fnv;
        matrix_b[b_index] ^= rotl64(dot, 29) ^ sip;
        dot_acc +%= dot;
    }
    var acc = mix64(state ^ fnv ^ sip ^ dot_acc);
    for (0..64) |i| {
        acc = mix64(acc ^ matrix_a[i] ^ rotl64(matrix_b[i], 7));
    }
    return acc;
}

fn quicksort(values: []i64) void {
    if (values.len < 2) return;
    const Span = struct { lo: isize, hi: isize };
    var stack: [128]Span = undefined;
    var stack_len: usize = 1;
    stack[0] = .{ .lo = 0, .hi = @as(isize, @intCast(values.len - 1)) };
    while (stack_len > 0) {
        stack_len -= 1;
        var lo = stack[stack_len].lo;
        var hi = stack[stack_len].hi;
        while (lo < hi) {
            const pivot = values[@intCast(lo + @divTrunc(hi - lo, 2))];
            var store = lo;
            var scan = lo;
            while (scan < hi) : (scan += 1) {
                if (values[@intCast(scan)] < pivot) {
                    const tmp = values[@intCast(store)];
                    values[@intCast(store)] = values[@intCast(scan)];
                    values[@intCast(scan)] = tmp;
                    store += 1;
                }
            }
            const tmp = values[@intCast(store)];
            values[@intCast(store)] = values[@intCast(hi)];
            values[@intCast(hi)] = tmp;
            if (store - lo > hi - store) {
                if (store > lo) {
                    std.debug.assert(stack_len < stack.len);
                    stack[stack_len] = .{ .lo = lo, .hi = store - 1 };
                    stack_len += 1;
                }
                lo = store + 1;
            } else {
                if (store < hi) {
                    std.debug.assert(stack_len < stack.len);
                    stack[stack_len] = .{ .lo = store + 1, .hi = hi };
                    stack_len += 1;
                }
                hi = store - 1;
            }
        }
    }
}

fn siftDown(values: []i64, root_in: usize, end: usize) void {
    var root = root_in;
    while (root * 2 + 1 <= end) {
        var child = root * 2 + 1;
        if (child + 1 <= end and values[child] < values[child + 1]) child += 1;
        if (values[root] < values[child]) {
            const tmp = values[root];
            values[root] = values[child];
            values[child] = tmp;
            root = child;
        } else return;
    }
}

fn heapsort(values: []i64) void {
    const count = values.len;
    if (count < 2) return;
    var start = (count - 2) / 2;
    while (true) {
        siftDown(values, start, count - 1);
        if (start == 0) break;
        start -= 1;
    }
    var end = count - 1;
    while (end > 0) : (end -= 1) {
        const tmp = values[0];
        values[0] = values[end];
        values[end] = tmp;
        siftDown(values, 0, end - 1);
    }
}

fn foldSorted(seed_value: u64, values: []const i64) u64 {
    var acc = mix64(seed_value ^ 0xA0761D6478BD642F);
    for (values) |value| acc = mix64(acc ^ mix64(@bitCast(value)));
    return mix64(acc ^ @as(u64, @intCast(values.len)));
}

fn sortChecksum(allocator: std.mem.Allocator, keys: usize) !u64 {
    var state: u64 = SEED ^ 0xE7037ED1A0B428DB;
    const quick_values = try allocator.alloc(i64, keys);
    defer allocator.free(quick_values);
    const heap_values = try allocator.alloc(i64, keys);
    defer allocator.free(heap_values);
    for (0..keys) |i| {
        state = xorshift64star(state);
        const value: i64 = @bitCast(state);
        quick_values[i] = value;
        heap_values[i] = value;
    }
    quicksort(quick_values);
    heapsort(heap_values);
    var equal = true;
    for (0..keys) |i| {
        if (quick_values[i] != heap_values[i]) {
            equal = false;
            break;
        }
    }
    const quick_fold = foldSorted(SEED ^ 0x8EBC6AF09C88C6E3, quick_values);
    const heap_fold = foldSorted(SEED ^ 0x589965CC75374CC3, heap_values);
    return mix64(quick_fold ^ rotl64(heap_fold, 29) ^ @intFromBool(equal));
}

fn rotr32(value: u32, bits: u5) u32 {
    if (bits == 0) return value;
    return (value >> bits) | (value << @intCast(32 - @as(u6, bits)));
}

fn sha256Block(state: *[8]u32, block: []const u8) void {
    var schedule: [64]u32 = undefined;
    for (0..16) |i| {
        const p = i * 4;
        schedule[i] = std.mem.readInt(u32, block[p..][0..4], .big);
    }
    for (16..64) |i| {
        const x = schedule[i - 15];
        const y = schedule[i - 2];
        const s0 = rotr32(x, 7) ^ rotr32(x, 18) ^ (x >> 3);
        const s1 = rotr32(y, 17) ^ rotr32(y, 19) ^ (y >> 10);
        schedule[i] = schedule[i - 16] +% s0 +% schedule[i - 7] +% s1;
    }
    var a = state[0];
    var b = state[1];
    var c = state[2];
    var d = state[3];
    var e = state[4];
    var f = state[5];
    var g = state[6];
    var h = state[7];
    for (0..64) |i| {
        const s1 = rotr32(e, 6) ^ rotr32(e, 11) ^ rotr32(e, 25);
        const choose = (e & f) ^ (~e & g);
        const t1 = h +% s1 +% choose +% SHA256_K[i] +% schedule[i];
        const s0 = rotr32(a, 2) ^ rotr32(a, 13) ^ rotr32(a, 22);
        const majority = (a & b) ^ (a & c) ^ (b & c);
        const t2 = s0 +% majority;
        h = g;
        g = f;
        f = e;
        e = d +% t1;
        d = c;
        c = b;
        b = a;
        a = t1 +% t2;
    }
    state[0] +%= a;
    state[1] +%= b;
    state[2] +%= c;
    state[3] +%= d;
    state[4] +%= e;
    state[5] +%= f;
    state[6] +%= g;
    state[7] +%= h;
}

fn sha256Digest(allocator: std.mem.Allocator, data: []const u8) ![8]u32 {
    var state = SHA256_IV;
    const full_blocks = data.len / 64;
    for (0..full_blocks) |block_index| {
        sha256Block(&state, data[block_index * 64 ..][0..64]);
    }
    const remainder = data[full_blocks * 64 ..];
    var tail: [128]u8 = [_]u8{0} ** 128;
    @memcpy(tail[0..remainder.len], remainder);
    tail[remainder.len] = 0x80;
    if (remainder.len >= 56) {
        sha256Block(&state, tail[0..64]);
        tail = [_]u8{0} ** 128;
    }
    const bit_length: u64 = @as(u64, @intCast(data.len)) * 8;
    std.mem.writeInt(u64, tail[56..64], bit_length, .big);
    sha256Block(&state, tail[0..64]);
    _ = allocator;
    return state;
}

inline fn blake3G(v: *[16]u32, a: usize, b: usize, c: usize, d: usize, x: u32, y: u32) void {
    v[a] +%= v[b] +% x;
    v[d] = rotr32(v[d] ^ v[a], 16);
    v[c] +%= v[d];
    v[b] = rotr32(v[b] ^ v[c], 12);
    v[a] +%= v[b] +% y;
    v[d] = rotr32(v[d] ^ v[a], 8);
    v[c] +%= v[d];
    v[b] = rotr32(v[b] ^ v[c], 7);
}

fn blake3Compress(chaining: [8]u32, block: []const u8, counter: u64) [8]u32 {
    var message: [16]u32 = undefined;
    for (0..16) |i| {
        const p = i * 4;
        message[i] = std.mem.readInt(u32, block[p..][0..4], .little);
    }
    var v = [16]u32{
        chaining[0], chaining[1], chaining[2], chaining[3],
        chaining[4], chaining[5], chaining[6], chaining[7],
        SHA256_IV[0], SHA256_IV[1], SHA256_IV[2], SHA256_IV[3],
        @truncate(counter), @truncate(counter >> 32), 64, 0,
    };
    for (0..7) |round_index| {
        blake3G(&v, 0, 4, 8, 12, message[0], message[1]);
        blake3G(&v, 1, 5, 9, 13, message[2], message[3]);
        blake3G(&v, 2, 6, 10, 14, message[4], message[5]);
        blake3G(&v, 3, 7, 11, 15, message[6], message[7]);
        blake3G(&v, 0, 5, 10, 15, message[8], message[9]);
        blake3G(&v, 1, 6, 11, 12, message[10], message[11]);
        blake3G(&v, 2, 7, 8, 13, message[12], message[13]);
        blake3G(&v, 3, 4, 9, 14, message[14], message[15]);
        if (round_index != 6) {
            const previous = message;
            for (0..16) |i| message[i] = previous[BLAKE_PERMUTATION[i]];
        }
    }
    return [8]u32{
        v[0] ^ v[8], v[1] ^ v[9], v[2] ^ v[10], v[3] ^ v[11],
        v[4] ^ v[12], v[5] ^ v[13], v[6] ^ v[14], v[7] ^ v[15],
    };
}

fn blake3StyleDigest(data: []const u8) [8]u32 {
    var chaining = SHA256_IV;
    for (0..(data.len / 64)) |block_index| {
        chaining = blake3Compress(chaining, data[block_index * 64 ..][0..64], block_index);
    }
    return chaining;
}

fn deterministicBytes(allocator: std.mem.Allocator, size: usize) ![]u8 {
    const data = try allocator.alloc(u8, size);
    for (0..size) |i| data[i] = @truncate((i ^ (i >> 7) ^ (i * 13)));
    return data;
}

fn hashChecksum(allocator: std.mem.Allocator, size: usize) !u64 {
    const data = try deterministicBytes(allocator, size);
    defer allocator.free(data);
    const sha = try sha256Digest(allocator, data);
    const blake = blake3StyleDigest(data);
    var acc = SEED ^ 0x3C79AC492BA7B653;
    for (sha) |word| acc = mix64(acc ^ word);
    for (blake) |word| acc = mix64(acc ^ word ^ 0x94D049BB133111EB);
    return mix64(acc ^ @as(u64, @intCast(size)));
}

fn vmChecksum(ops: usize) u64 {
    var state: u64 = SEED ^ 0xDB4F0B9175AE2165;
    var code: [1024]u64 = undefined;
    for (&code) |*word| {
        state = xorshift64star(state);
        word.* = state;
    }
    var regs = [_]u64{0} ** 16;
    var memory = [_]u64{0} ** 256;
    var pc: usize = 0;
    for (0..ops) |_| {
        const inst = code[pc];
        pc = (pc + 1) & 1023;
        const op: usize = @intCast(inst & 15);
        const a: usize = @intCast((inst >> 4) & 15);
        const b: usize = @intCast((inst >> 8) & 15);
        const shift: u6 = @intCast((inst >> 12) & 63);
        const imm: u64 = (inst >> 16) & 0xFFFF;
        switch (op) {
            0 => regs[a] +%= regs[b],
            1 => regs[a] -%= regs[b],
            2 => regs[a] ^= regs[b],
            3 => regs[a] &= regs[b],
            4 => regs[a] |= regs[b],
            5 => regs[a] *%= regs[b],
            6 => regs[a] = rotl64(regs[a], shift),
            7 => regs[a] = regs[a] << shift,
            8 => regs[a] >>= shift,
            9 => regs[a] = mix64(regs[a] ^ regs[b] ^ imm),
            10 => regs[a] = memory[@intCast((b + imm) & 255)],
            11 => memory[@intCast((b + imm) & 255)] = regs[a] & 255,
            12 => {
                const temp = regs[a];
                regs[a] = regs[b];
                regs[b] = temp;
            },
            13 => regs[a] = ~regs[a],
            14 => {
                if (regs[b] != 0) pc = (pc + @as(usize, @intCast(regs[a] & 31)) + @as(usize, @intCast(imm & 31))) & 1023;
            },
            else => regs[a] +%= imm,
        }
    }
    var acc = SEED ^ 0xD6E8FEB86659FD93;
    for (regs) |value| acc = mix64(acc ^ value);
    for (memory) |value| acc = mix64(acc ^ value);
    return mix64(acc ^ @as(u64, @intCast(ops)) ^ @as(u64, @intCast(pc)));
}

inline fn combine(numeric: u64, sort_value: u64, hashing: u64, vm: u64) u64 {
    return mix64(mix64(numeric ^ rotl64(sort_value, 17)) ^ mix64(hashing ^ rotl64(vm, 33)));
}

fn hex64(buffer: []u8, value: u64) []const u8 {
    return std.fmt.bufPrint(buffer, "0x{x:0>16}", .{value}) catch unreachable;
}

fn signedDecimal(buffer: []u8, value: u64) []const u8 {
    return std.fmt.bufPrint(buffer, "{d}", .{@as(i64, @bitCast(value))}) catch unreachable;
}

fn elapsedSince(start: std.time.Instant) u64 {
    const current = std.time.Instant.now() catch return 0;
    return current.since(start);
}

pub fn main() !void {
    const allocator = std.heap.page_allocator;

    const args = try std.process.argsAlloc(allocator);
    defer std.process.argsFree(allocator, args);
    var scale_name: []const u8 = "default";
    var phase: []const u8 = "all";
    var i: usize = 1;
    while (i < args.len) : (i += 1) {
        if (std.mem.eql(u8, args[i], "--scale") and i + 1 < args.len) {
            i += 1;
            scale_name = args[i];
        } else if (std.mem.eql(u8, args[i], "--phase") and i + 1 < args.len) {
            i += 1;
            phase = args[i];
        }
    }
    const params = scaleParams(scale_name) orelse {
        try std.fs.File.stderr().writeAll("invalid scale\n");
        std.process.exit(2);
    };
    const stdout = std.fs.File.stdout();
    var hex_buffer: [32]u8 = undefined;
    var total_hex_buffer: [32]u8 = undefined;
    var second_hex: [32]u8 = undefined;
    var third_hex: [32]u8 = undefined;
    var fourth_hex: [32]u8 = undefined;
    var decimal_buffer: [32]u8 = undefined;
    var line_buffer: [1024]u8 = undefined;

    if (std.mem.eql(u8, phase, "numeric")) {
        const started = std.time.Instant.now() catch return error.ClockUnsupported;
        const value = numericChecksum(params.numeric_rounds);
        const text = try std.fmt.bufPrint(&line_buffer, "{s} {d}\n", .{ hex64(&hex_buffer, value), elapsedSince(started) });
        try stdout.writeAll(text);
    } else if (std.mem.eql(u8, phase, "sort")) {
        const started = std.time.Instant.now() catch return error.ClockUnsupported;
        const value = try sortChecksum(allocator, params.sort_keys);
        const text = try std.fmt.bufPrint(&line_buffer, "{s} {d}\n", .{ hex64(&hex_buffer, value), elapsedSince(started) });
        try stdout.writeAll(text);
    } else if (std.mem.eql(u8, phase, "hash")) {
        const started = std.time.Instant.now() catch return error.ClockUnsupported;
        const value = try hashChecksum(allocator, params.hash_bytes);
        const text = try std.fmt.bufPrint(&line_buffer, "{s} {d}\n", .{ hex64(&hex_buffer, value), elapsedSince(started) });
        try stdout.writeAll(text);
    } else if (std.mem.eql(u8, phase, "vm")) {
        const started = std.time.Instant.now() catch return error.ClockUnsupported;
        const value = vmChecksum(params.vm_ops);
        const text = try std.fmt.bufPrint(&line_buffer, "{s} {d}\n", .{ hex64(&hex_buffer, value), elapsedSince(started) });
        try stdout.writeAll(text);
    } else if (std.mem.eql(u8, phase, "all")) {
        const total_started = std.time.Instant.now() catch return error.ClockUnsupported;
        const numeric_started = std.time.Instant.now() catch return error.ClockUnsupported;
        const numeric = numericChecksum(params.numeric_rounds);
        const numeric_ns = elapsedSince(numeric_started);
        const sort_started = std.time.Instant.now() catch return error.ClockUnsupported;
        const sort_value = try sortChecksum(allocator, params.sort_keys);
        const sort_ns = elapsedSince(sort_started);
        const hash_started = std.time.Instant.now() catch return error.ClockUnsupported;
        const hashing = try hashChecksum(allocator, params.hash_bytes);
        const hash_ns = elapsedSince(hash_started);
        const vm_started = std.time.Instant.now() catch return error.ClockUnsupported;
        const vm = vmChecksum(params.vm_ops);
        const vm_ns = elapsedSince(vm_started);
        const total = combine(numeric, sort_value, hashing, vm);
        const text = try std.fmt.bufPrint(
            &line_buffer,
            "{{\"checksum\":\"{s}\",\"checksum_hex\":\"{s}\",\"elapsed_ns\":{d},\"phases\":{{\"hash\":\"{s}\",\"numeric\":\"{s}\",\"sort\":\"{s}\",\"vm\":\"{s}\"}},\"phase_ns\":{{\"hash\":{d},\"numeric\":{d},\"sort\":{d},\"vm\":{d}}}}}\n",
            .{
                signedDecimal(&decimal_buffer, total),
                hex64(&total_hex_buffer, total),
                elapsedSince(total_started),
                hex64(&second_hex, hashing),
                hex64(&third_hex, numeric),
                hex64(&fourth_hex, sort_value),
                hex64(&hex_buffer, vm),
                hash_ns,
                numeric_ns,
                sort_ns,
                vm_ns,
            },
        );
        try stdout.writeAll(text);
    } else {
        try std.fs.File.stderr().writeAll("invalid phase\n");
        std.process.exit(2);
    }
}
