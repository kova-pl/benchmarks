const std = @import("std");
const Value = std.json.Value;
const offset: u64 = 14695981039346656037;
const alloc = std.heap.page_allocator;

fn fold(h: u64, n: i64) u64 {
    var bits: u64 = @bitCast(n);
    var result = h;
    for (0..8) |_| {
        result = (result ^ (bits & 255)) *% 1099511628211;
        bits >>= 8;
    }
    return result;
}
fn field(obj: Value, key: []const u8) Value {
    return obj.object.get(key).?;
}
fn polygon(poly: Value, v: *[6]i64) void {
    v[0] += 1;
    for (poly.array.items) |ring| {
        for (ring.array.items) |pt| {
            v[1] += 1;
            for (pt.array.items, 0..) |axis, i| {
                const x: f64 = switch (axis) {
                    .integer => |n| @floatFromInt(n),
                    .float => |n| n,
                    else => unreachable,
                };
                const u: i64 = @intFromFloat(@round(x * 1e6));
                v[2 + i] = @min(v[2 + i], u);
                v[4 + i] = @max(v[4 + i], u);
            }
        }
    }
}
const Phase = enum { canada, twitter, citm_catalog, @"ast-eval" };
fn project(phase: Phase, data: []const u8) !u64 {
    const parsed = try std.json.parseFromSlice(Value, alloc, data, .{});
    defer parsed.deinit();
    const doc = parsed.value;
    var v = [_]i64{0} ** 6;
    switch (phase) {
        .canada => {
            v = .{ 0, 0, 180000000, 90000000, -180000000, -90000000 };
            for (field(doc, "features").array.items) |f| {
                const g = field(f, "geometry");
                const coords = field(g, "coordinates");
                if (std.mem.eql(u8, field(g, "type").string, "Polygon")) {
                    polygon(coords, &v);
                } else {
                    for (coords.array.items) |poly| polygon(poly, &v);
                }
            }
        },
        .twitter => {
            for (field(doc, "statuses").array.items) |post| {
                v[0] += 1;
                if (field(field(post, "user"), "verified").bool) v[1] += 1;
                const text = field(post, "text").string;
                v[2] += @intCast(text.len);
                for (text) |ch| {
                    if (ch == 10 or ch == 34 or ch == 92) v[3] += 1;
                }
            }
        },
        .citm_catalog => {
            v[0] = @intCast(field(doc, "events").object.count());
            for (field(doc, "performances").array.items) |show| {
                v[1] += 1;
                for (field(show, "prices").array.items) |p| {
                    v[2] += 1;
                    v[3] += field(p, "amount").integer;
                }
            }
        },
        else => unreachable,
    }
    var h = offset;
    const len: usize = if (phase == .canada) 6 else 4;
    for (v[0..len]) |n| h = fold(h, n);
    return h;
}

const Node = struct {
    op: u8,
    a: *Node = undefined,
    b: *Node = undefined,
    c: *Node = undefined,
    fn parse(pool: std.mem.Allocator, src: *[]const u8) !*Node {
        const n = try pool.create(Node);
        n.* = .{ .op = src.*[0] };
        src.* = src.*[1..];
        if (n.op != 'x' and !std.ascii.isDigit(n.op)) {
            n.a = try parse(pool, src);
            n.b = try parse(pool, src);
            if (n.op == '?') n.c = try parse(pool, src);
        }
        return n;
    }
    fn eval(n: *Node, x: i64) i64 {
        return switch (n.op) {
            'x' => x,
            'L' => n.b.eval(n.a.eval(x)),
            '?' => if (n.a.eval(x) != 0) n.b.eval(x) else n.c.eval(x),
            '+' => n.a.eval(x) + n.b.eval(x),
            '-' => n.a.eval(x) - n.b.eval(x),
            '*' => n.a.eval(x) * n.b.eval(x),
            '<' => @intFromBool(n.a.eval(x) < n.b.eval(x)),
            else => n.op - '0',
        };
    }
};
fn ast(data: []const u8) !u64 {
    var arena = std.heap.ArenaAllocator.init(alloc);
    defer arena.deinit();
    var rest = data;
    var h = offset;
    while (rest.len > 0) {
        const root = try Node.parse(arena.allocator(), &rest);
        h = fold(h, root.eval(0));
        rest = rest[1..];
    }
    return h;
}

const modern = @hasDecl(std.process, "Init");
pub const main = if (modern) run else legacy;
fn legacy() !void {
    return run({});
}
fn run(init: if (modern) std.process.Init else void) !void {
    const paths = [_][]const u8{ "canada_like.json", "twitter_like.json", "citm_like.json", "expressions.txt" };
    inline for (std.meta.tags(Phase), paths) |phase, path| {
        const data = if (modern) try std.Io.Dir.cwd().readFileAlloc(init.io, path, alloc, .limited(1 << 30)) else try std.fs.cwd().readFileAlloc(alloc, path, 1 << 30);
        defer alloc.free(data);
        var timer = if (modern) std.Io.Timestamp.now(init.io, .awake) else try std.time.Timer.start();
        const h = if (phase == .@"ast-eval") try ast(data) else try project(phase, data);
        const ns = if (modern) timer.durationTo(std.Io.Timestamp.now(init.io, .awake)).toNanoseconds() else timer.read();
        std.debug.print("{s} {d} {d}\n", .{ @tagName(phase), h, ns });
    }
}
