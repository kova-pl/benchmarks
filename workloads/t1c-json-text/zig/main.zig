// T1-C JSON/text workload — Zig implementation.
//
// Compile: zig build-exe main.zig -OReleaseFast -femit-bin=t1c_zig
// Uses std.json / std.ArrayList and a manual FNV-1a 64 hash.

const std = @import("std");

const default_records: usize = 10_000;
const default_rounds: usize = 5;
const FNV_OFFSET: u64 = 0xcbf29ce484222325;
const FNV_PRIME: u64 = 0x100000001b3;

const regions = [_][]const u8{ "us-east-1", "us-west-2", "eu-central-1", "ap-southeast-1" };

const Check = struct {
    name: []const u8,
    ok: bool,
};

const PayloadRecord = struct {
    id: u64,
    tenant: []const u8,
    region: []const u8,
    amount: u64,
    active: bool,
    tags: []const []const u8,
    checks: []const Check,
    message: []const u8,
};

const ParsedRecord = struct {
    id: ?u64 = null,
    tenant: ?[]const u8 = null,
    region: ?[]const u8 = null,
    amount: ?u64 = null,
    active: ?bool = null,
    tags: ?[]const []const u8 = null,
    checks: ?[]const Check = null,
    message: ?[]const u8 = null,
};

fn argValue(name: []const u8, fallback: usize) usize {
    var args = std.process.args();
    _ = args.next();
    while (args.next()) |arg| {
        if (std.mem.eql(u8, arg, name)) {
            const value = args.next() orelse return fallback;
            return std.fmt.parseInt(usize, value, 10) catch fallback;
        }
    }
    return fallback;
}

fn fnvUpdate(state: u64, text: []const u8) u64 {
    var hash = state;
    for (text) |byte| {
        hash ^= @as(u64, byte);
        hash = hash *% FNV_PRIME;
    }
    return hash;
}

fn writeJsonString(out: *std.ArrayList(u8), text: []const u8) !void {
    try out.append('"');
    for (text) |byte| {
        switch (byte) {
            '"' => try out.appendSlice("\\\""),
            '\\' => try out.appendSlice("\\\\"),
            '\n' => try out.appendSlice("\\n"),
            '\t' => try out.appendSlice("\\t"),
            '\r' => try out.appendSlice("\\r"),
            0x08 => try out.appendSlice("\\b"),
            0x0c => try out.appendSlice("\\f"),
            0...0x1f => try out.writer().print("\\u{x:0>4}", byte),
            else => try out.append(byte),
        }
    }
    try out.append('"');
}

fn recordToJson(allocator: std.mem.Allocator, record: PayloadRecord) ![]u8 {
    var out = std.ArrayList(u8).init(allocator);
    errdefer out.deinit();
    try out.appendSlice("{\"id\":");
    try out.writer().print("{d}", .{record.id});
    try out.appendSlice(",\"tenant\":");
    try writeJsonString(&out, record.tenant);
    try out.appendSlice(",\"region\":");
    try writeJsonString(&out, record.region);
    try out.appendSlice(",\"amount\":");
    try out.writer().print("{d}", .{record.amount});
    try out.appendSlice(",\"active\":");
    try out.appendSlice(if (record.active) "true" else "false");
    try out.appendSlice(",\"tags\":[");
    for (record.tags, 0..) |tag, index| {
        if (index > 0) try out.append(',');
        try writeJsonString(&out, tag);
    }
    try out.appendSlice("],\"checks\":[");
    for (record.checks, 0..) |check, index| {
        if (index > 0) try out.append(',');
        try out.appendSlice("{\"name\":");
        try writeJsonString(&out, check.name);
        try out.appendSlice(",\"ok\":");
        try out.appendSlice(if (check.ok) "true" else "false");
        try out.append('}');
    }
    try out.appendSlice("],\"message\":");
    try writeJsonString(&out, record.message);
    try out.append('}');
    return out.toOwnedSlice();
}

fn buildPayload(allocator: std.mem.Allocator, records: usize) !struct { text: []u8, lines: [][]u8 } {
    var lines = try allocator.alloc([]u8, records);
    errdefer {
        for (lines) |line| allocator.free(line);
        allocator.free(lines);
    }
    var tags: [3][]const u8 = undefined;
    for (0..records) |index| {
        const region = regions[index % regions.len];
        const amount: u64 = @intCast((((index * 48271) ^ (index << 7) ^ 0x5a5a) % 9000) + 100);
        const active = index % 5 != 0;
        const status = if (active) "ok" else "skip";
        tags[0] = try std.fmt.allocPrint(allocator, "tag-{d}", .{(index * 3) % 17});
        tags[1] = try std.fmt.allocPrint(allocator, "team-{d}", .{index % 11});
        tags[2] = region;
        const tenant = try std.fmt.allocPrint(allocator, "tenant-{d}", .{index % 97});
        const message = try std.fmt.allocPrint(
            allocator,
            "row {d}: said \"quoted\" and used \\ path C:\\tmp\\{d}\n\tstatus={s}",
            .{ index, index, status },
        );
        const checks = [_]Check{
            .{ .name = "schema", .ok = index % 7 != 0 },
            .{ .name = "policy", .ok = index % 13 != 0 },
        };
        defer allocator.free(tenant);
        defer allocator.free(message);
        defer allocator.free(tags[0]);
        defer allocator.free(tags[1]);
        lines[index] = try recordToJson(allocator, .{
            .id = index,
            .tenant = tenant,
            .region = region,
            .amount = amount,
            .active = active,
            .tags = &tags,
            .checks = &checks,
            .message = message,
        });
    }
    var text = std.ArrayList(u8).init(allocator);
    errdefer text.deinit();
    for (lines) |line| {
        try text.appendSlice(line);
        try text.append('\n');
    }
    return .{ .text = try text.toOwnedSlice(), .lines = lines };
}

fn projectRecord(allocator: std.mem.Allocator, record: PayloadRecord) ![]u8 {
    const tags = record.tags;
    const checks = record.checks;
    var checks_ok: usize = 0;
    for (checks) |check| {
        if (check.ok) checks_ok += 1;
    }
    const score = record.amount / 100 + tags.len * 3 + checks_ok * 7;
    var out = std.ArrayList(u8).init(allocator);
    errdefer out.deinit();
    try out.appendSlice("{\"id\":");
    try out.writer().print("{d}", .{record.id});
    try out.appendSlice(",\"tenant\":");
    try writeJsonString(&out, record.tenant);
    try out.appendSlice(",\"region\":");
    try writeJsonString(&out, record.region);
    try out.appendSlice(",\"amount\":");
    try out.writer().print("{d}", .{record.amount});
    try out.appendSlice(",\"score\":");
    try out.writer().print("{d}", .{score});
    try out.appendSlice(",\"tags\":[");
    for (tags, 0..) |tag, index| {
        if (index > 0) try out.append(',');
        try writeJsonString(&out, tag);
    }
    try out.appendSlice("],\"checks_ok\":");
    try out.writer().print("{d}", .{checks_ok});
    try out.appendSlice(",\"message\":");
    try writeJsonString(&out, record.message);
    try out.append('}');
    return out.toOwnedSlice();
}

fn main() !void {
    var general_purpose = std.heap.GeneralPurposeAllocator(.{}){};
    defer _ = general_purpose.deinit();
    const allocator = general_purpose.allocator();

    const records = argValue("--records", default_records);
    const rounds = argValue("--rounds", default_rounds);
    if (records < 1 or rounds < 1) {
        std.debug.print("--records and --rounds must be >= 1\n", .{});
        std.process.exit(2);
    }

    const payload = try buildPayload(allocator, records);
    defer allocator.free(payload.text);
    defer {
        for (payload.lines) |line| allocator.free(line);
        allocator.free(payload.lines);
    }

    var checksum: u64 = FNV_OFFSET;
    var matched: u64 = 0;
    var output_bytes: u64 = 0;
    var timer = try std.time.Timer.start();

    for (0..rounds) |_| {
        for (payload.lines) |line| {
            const parsed_record = try std.json.parseFromSlice(ParsedRecord, allocator, line, .{});
            defer parsed_record.deinit();
            const record = parsed_record.value;
            if (!(record.active orelse false) or (record.amount orelse 0) < 600) continue;
            const projected = try projectRecord(allocator, .{
                .id = record.id orelse return error.MissingField,
                .tenant = record.tenant orelse return error.MissingField,
                .region = record.region orelse return error.MissingField,
                .amount = record.amount orelse return error.MissingField,
                .active = record.active orelse return error.MissingField,
                .tags = record.tags orelse return error.MissingField,
                .checks = record.checks orelse return error.MissingField,
                .message = record.message orelse return error.MissingField,
            });
            defer allocator.free(projected);
            checksum = fnvUpdate(checksum, projected);
            checksum = fnvUpdate(checksum, "\n");
            output_bytes += projected.len + 1;
            matched += 1;
        }
    }
    const wall_ns = timer.read();
    const secs = @as(f64, @floatFromInt(wall_ns)) / 1_000_000_000.0;
    const records_per_sec = @as(f64, @floatFromInt(matched)) / secs;
    const mib_per_sec = @as(f64, @floatFromInt(payload.text.len)) / (1024.0 * 1024.0) / secs;
    const stdout = std.io.getStdOut().writer();
    try stdout.print(
        "METRICS {{\"matched\":{d},\"records\":{d},\"rounds\":{d},\"input_bytes\":{d},\"output_bytes\":{d},\"records_per_sec\":{d},\"mi_b_per_sec\":{d},\"wall_ns\":{d}}}\n",
        .{ matched, records, rounds, payload.text.len, output_bytes, records_per_sec, mib_per_sec, wall_ns },
    );
    try stdout.print("{d}\n", .{checksum});
}
