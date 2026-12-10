// T3 C250K High-Density Idle Connection & Topic Pub/Sub Fan-Out Server — Zig stdlib.
const std = @import("std");

const MASK30: i64 = (@as(i64, 1) << 30) - 1;

pub fn main() !void {
    var gpa = std.heap.GeneralPurposeAllocator(.{}){};
    defer _ = gpa.deinit();
    const alloc = gpa.allocator();

    var host: []const u8 = "127.0.0.1";
    var port: u16 = 0;
    var port_dir: []const u8 = "";

    var args = try std.process.argsWithAllocator(alloc);
    defer args.deinit();
    _ = args.next();
    while (args.next()) |arg| {
        if (std.mem.eql(u8, arg, "--host")) {
            if (args.next()) |v| host = v;
        } else if (std.mem.eql(u8, arg, "--port")) {
            if (args.next()) |v| port = try std.fmt.parseInt(u16, v, 10);
        } else if (std.mem.eql(u8, arg, "--port-dir")) {
            if (args.next()) |v| port_dir = v;
        }
    }

    const addr = try std.net.Address.parseIp(host, port);
    var server = try addr.listen(.{ .reuse_address = true });
    defer server.deinit();

    const actual_port = server.listen_address.getPort();
    if (port_dir.len > 0) {
        try std.fs.cwd().makePath(port_dir);
        var dir = try std.fs.cwd().openDir(port_dir, .{});
        defer dir.close();
        var pbuf: [32]u8 = undefined;
        const ps = try std.fmt.bufPrint(&pbuf, "{d}\n", .{actual_port});
        try dir.writeFile(.{ .sub_path = "ready.port", .data = ps });
    }
    try std.io.getStdOut().writer().print("READY {d}\n", .{actual_port});

    var topics: [4]std.ArrayList(std.net.Stream) = .{
        std.ArrayList(std.net.Stream).init(alloc),
        std.ArrayList(std.net.Stream).init(alloc),
        std.ArrayList(std.net.Stream).init(alloc),
        std.ArrayList(std.net.Stream).init(alloc),
    };
    defer for (&topics) |*t| {
        for (t.items) |s| s.close();
        t.deinit();
    };

    var idles = std.ArrayList(std.net.Stream).init(alloc);
    defer {
        for (idles.items) |s| s.close();
        idles.deinit();
    }

    var pollfds = std.ArrayList(std.posix.pollfd).init(alloc);
    defer pollfds.deinit();

    var stop = false;
    while (!stop) {
        pollfds.clearRetainingCapacity();
        try pollfds.append(.{ .fd = server.stream.handle, .events = std.posix.POLL.IN, .revents = 0 });
        for (idles.items) |s| {
            try pollfds.append(.{ .fd = s.handle, .events = std.posix.POLL.IN, .revents = 0 });
        }

        _ = try std.posix.poll(pollfds.items, 10);
        if ((pollfds.items[0].revents & std.posix.POLL.IN) != 0) {
            const conn = try server.accept();
            try idles.append(conn.stream);
        }

        var idx: usize = 0;
        while (idx < idles.items.len) {
            const p_idx = idx + 1;
            if (p_idx >= pollfds.items.len or (pollfds.items[p_idx].revents & (std.posix.POLL.IN | std.posix.POLL.HUP)) == 0) {
                idx += 1;
                continue;
            }
            var lbuf: [512]u8 = undefined;
            const n = idles.items[idx].read(&lbuf) catch 0;
            if (n == 0) {
                idles.items[idx].close();
                _ = idles.swapRemove(idx);
                continue;
            }
            var lines = std.mem.splitScalar(u8, lbuf[0..n], '\n');
            var became_sub = false;
            while (lines.next()) |raw_ln| {
                const line = std.mem.trim(u8, raw_ln, " \t\r");
                if (line.len == 0) continue;
                if (std.mem.startsWith(u8, line, "IDLE ")) {
                    try idles.items[idx].writer().print("OK IDLE {s}\n", .{line[5..]});
                } else if (std.mem.startsWith(u8, line, "PING ")) {
                    const seed = std.fmt.parseInt(i64, std.mem.trim(u8, line[5..], " "), 10) catch 0;
                    const dg = ((seed * 257) + 13) & MASK30;
                    try idles.items[idx].writer().print("PONG {d}\n", .{dg});
                } else if (std.mem.startsWith(u8, line, "SUB ")) {
                    const tidx_i = (std.fmt.parseInt(i64, std.mem.trim(u8, line[4..], " "), 10) catch 0) & 3;
                    const tidx: usize = @intCast(tidx_i);
                    const s = idles.items[idx];
                    try topics[tidx].append(s);
                    try s.writer().print("OK SUB {d}\n", .{tidx});
                    _ = idles.swapRemove(idx);
                    became_sub = true;
                    break;
                } else if (std.mem.startsWith(u8, line, "PUB ")) {
                    var tok = std.mem.tokenizeScalar(u8, line[4..], ' ');
                    const t_s = tok.next() orelse continue;
                    const seq_s = tok.next() orelse continue;
                    const seed_s = tok.next() orelse continue;
                    const tidx_i = (std.fmt.parseInt(i64, t_s, 10) catch 0) & 3;
                    const seq = std.fmt.parseInt(i64, seq_s, 10) catch 0;
                    const seed = std.fmt.parseInt(i64, seed_s, 10) catch 0;
                    const dg = ((tidx_i * 131071) + (seq * 40503) + ((seed * 6789) & MASK30) + 29) & MASK30;
                    var fbuf: [128]u8 = undefined;
                    const frame = try std.fmt.bufPrint(&fbuf, "MSG {d} {d} {d}\n", .{ tidx_i, seq, dg });
                    for (topics[@intCast(tidx_i)].items) |sub| {
                        sub.writeAll(frame) catch {};
                    }
                    try idles.items[idx].writer().print("ACK {d} {d}\n", .{ seq, dg });
                } else if (std.mem.eql(u8, line, "SHUTDOWN")) {
                    try idles.items[idx].writeAll("BYE\n");
                    stop = true;
                    break;
                }
            }
            if (!became_sub) idx += 1;
        }
    }
}
