// T3 HTTP/1.1 + H2-Frame Gateway with Bearer HMAC Auth, OTLP JSON Transform, and I-2 Observability Toggle — Zig stdlib.
const std = @import("std");

const MASK30: i64 = (@as(i64, 1) << 30) - 1;
const HMAC_SECRET = "kova-gw-hmac-key-2026";
const VALID_TOKEN = "kova-gw-v1-prod-token-9f8e7d6c";

fn keyedHmacFnv32(secret: []const u8, msg: []const u8) u32 {
    var key_blk = [_]u8{0} ** 64;
    const cap = @min(@as(usize, 64), secret.len);
    @memcpy(key_blk[0..cap], secret[0..cap]);
    var ih: u32 = 0x811c_9dc5;
    for (0..64) |i| ih = (ih ^ @as(u32, key_blk[i] ^ 0x36)) *% 0x0100_0193;
    for (msg) |b| ih = (ih ^ @as(u32, b)) *% 0x0100_0193;
    var oh: u32 = 0x811c_9dc5;
    for (0..64) |i| oh = (oh ^ @as(u32, key_blk[i] ^ 0x5c)) *% 0x0100_0193;
    for (0..4) |p| oh = (oh ^ ((ih >> @intCast(8 * p)) & 0xff)) *% 0x0100_0193;
    return oh;
}

fn extractJsonStr(body: []const u8, pat: []const u8) ?[]const u8 {
    const idx = std.mem.indexOf(u8, body, pat) orelse return null;
    const start = idx + pat.len;
    const end_rel = std.mem.indexOfScalar(u8, body[start..], '"') orelse return null;
    return body[start .. start + end_rel];
}

fn extractJsonInt(body: []const u8, pat: []const u8) ?i64 {
    const idx = std.mem.indexOf(u8, body, pat) orelse return null;
    const start = idx + pat.len;
    var end = start;
    while (end < body.len and body[end] >= '0' and body[end] <= '9') : (end += 1) {}
    if (end == start) return null;
    return std.fmt.parseInt(i64, body[start..end], 10) catch null;
}

fn hexVal(ch: u8) ?u8 {
    if (ch >= '0' and ch <= '9') return ch - '0';
    if (ch >= 'a' and ch <= 'f') return ch - 'a' + 10;
    if (ch >= 'A' and ch <= 'F') return ch - 'A' + 10;
    return null;
}

fn decodeHexByte(s: []const u8, idx: usize) ?u8 {
    const hi = hexVal(s[idx * 2]) orelse return null;
    const lo = hexVal(s[idx * 2 + 1]) orelse return null;
    return (hi << 4) | lo;
}

fn checkBearerAuth(headers: []const u8, expected_mac: u32) bool {
    var lines = std.mem.splitSequence(u8, headers, "\r\n");
    while (lines.next()) |line| {
        const colon = std.mem.indexOfScalar(u8, line, ':') orelse continue;
        const k = std.mem.trim(u8, line[0..colon], " \t");
        if (std.ascii.eqlIgnoreCase(k, "authorization")) {
            const v = std.mem.trim(u8, line[colon + 1 ..], " \t");
            if (std.mem.startsWith(u8, v, "Bearer ")) {
                const tok = std.mem.trim(u8, v[7..], " \t");
                return keyedHmacFnv32(HMAC_SECRET, tok) == expected_mac;
            }
        }
    }
    return false;
}

fn parseContentLen(headers: []const u8) usize {
    var lines = std.mem.splitSequence(u8, headers, "\r\n");
    while (lines.next()) |line| {
        const colon = std.mem.indexOfScalar(u8, line, ':') orelse continue;
        const k = std.mem.trim(u8, line[0..colon], " \t");
        if (std.ascii.eqlIgnoreCase(k, "content-length")) {
            const v = std.mem.trim(u8, line[colon + 1 ..], " \t");
            return std.fmt.parseInt(usize, v, 10) catch 0;
        }
    }
    return 0;
}

fn writeJsonResp(stream: std.net.Stream, status: u16, body: []const u8, keep_alive: bool) !void {
    const reason = switch (status) {
        200 => "OK",
        400 => "Bad Request",
        401 => "Unauthorized",
        else => "Not Found",
    };
    const conn_hdr = if (keep_alive) "keep-alive" else "close";
    try stream.writer().print(
        "HTTP/1.1 {d} {s}\r\nContent-Type: application/json\r\nContent-Length: {d}\r\nConnection: {s}\r\n\r\n{s}",
        .{ status, reason, body.len, conn_hdr, body },
    );
}

pub fn main() !void {
    var gpa = std.heap.GeneralPurposeAllocator(.{}){};
    defer _ = gpa.deinit();
    const alloc = gpa.allocator();

    var host: []const u8 = "127.0.0.1";
    var port: u16 = 0;
    var obs_mode: []const u8 = "off";
    var port_dir: []const u8 = "";

    var args = try std.process.argsWithAllocator(alloc);
    defer args.deinit();
    _ = args.next();
    while (args.next()) |arg| {
        if (std.mem.eql(u8, arg, "--host")) {
            if (args.next()) |v| host = v;
        } else if (std.mem.eql(u8, arg, "--port")) {
            if (args.next()) |v| port = try std.fmt.parseInt(u16, v, 10);
        } else if (std.mem.eql(u8, arg, "--obs")) {
            if (args.next()) |v| obs_mode = v;
        } else if (std.mem.eql(u8, arg, "--port-dir")) {
            if (args.next()) |v| port_dir = v;
        }
    }

    const obs_enabled = std.mem.eql(u8, obs_mode, "prod-standard");
    const expected_mac = keyedHmacFnv32(HMAC_SECRET, VALID_TOKEN);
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

    var spans_recorded: u64 = 0;
    var obs_ring: [1024][192]u8 = undefined;
    var obs_ring_len = [_]usize{0} ** 1024;
    var stop = false;

    while (!stop) {
        var conn = server.accept() catch break;
        defer conn.stream.close();
        var buf: [16384]u8 = undefined;
        var filled: usize = 0;

        while (true) {
            var hdr_end_opt = std.mem.indexOf(u8, buf[0..filled], "\r\n\r\n");
            while (hdr_end_opt == null) {
                const n = conn.stream.read(buf[filled..]) catch 0;
                if (n == 0) break;
                filled += n;
                hdr_end_opt = std.mem.indexOf(u8, buf[0..filled], "\r\n\r\n");
            }
            const hdr_end = hdr_end_opt orelse break;
            const headers = buf[0..hdr_end];
            const clen = parseContentLen(headers);
            const frame_end = hdr_end + 4 + clen;
            while (filled < frame_end) {
                const n = conn.stream.read(buf[filled..]) catch 0;
                if (n == 0) break;
                filled += n;
            }
            if (filled < frame_end) break;

            const body = buf[hdr_end + 4 .. frame_end];
            var rbuf: [256]u8 = undefined;

            if (std.mem.startsWith(u8, headers, "GET /healthz ")) {
                const out = try std.fmt.bufPrint(&rbuf, "{{\"ok\":true,\"obs\":\"{s}\"}}", .{obs_mode});
                try writeJsonResp(conn.stream, 200, out, true);
            } else if (std.mem.startsWith(u8, headers, "GET /obs/stats ")) {
                const out = try std.fmt.bufPrint(&rbuf, "{{\"obs\":\"{s}\",\"spans\":{d}}}", .{ obs_mode, spans_recorded });
                try writeJsonResp(conn.stream, 200, out, true);
            } else if (std.mem.startsWith(u8, headers, "POST /admin/shutdown ")) {
                try writeJsonResp(conn.stream, 200, "{\"shutdown\":true}", false);
                stop = true;
                break;
            } else {
                const t0: i128 = if (obs_enabled) std.time.nanoTimestamp() else 0;
                var status: u16 = 404;
                var out: []const u8 = "{\"error\":\"not found\"}";
                var route: []const u8 = "/unknown";

                if (!checkBearerAuth(headers, expected_mac)) {
                    status = 401;
                    out = "{\"error\":\"unauthorized\"}";
                } else if (std.mem.startsWith(u8, headers, "POST /v1/otlp/traces ")) {
                    route = "/v1/otlp/traces";
                    const svc = extractJsonStr(body, "\"service\":\"");
                    const dur = extractJsonInt(body, "\"duration_us\":");
                    const attrs = extractJsonInt(body, "\"attrs\":");
                    if (svc != null and dur != null and attrs != null and dur.? >= 0 and attrs.? >= 0) {
                        const dg = ((dur.? * 40503) + (attrs.? * 97) + (@as(i64, @intCast(svc.?.len)) * 31) + 19) & MASK30;
                        const sh = dg & 15;
                        status = 200;
                        out = try std.fmt.bufPrint(&rbuf, "{{\"accepted\":true,\"route\":\"otlp\",\"shard\":{d},\"digest\":{d}}}", .{ sh, dg });
                    } else {
                        status = 400;
                        out = "{\"error\":\"bad otlp\"}";
                    }
                } else if (std.mem.startsWith(u8, headers, "POST /v1/h2-frame ")) {
                    route = "/v1/h2-frame";
                    const clean = std.mem.trim(u8, body, " \t\r\n");
                    if (clean.len >= 18 and (clean.len & 1) == 0) {
                        const total_bytes = clean.len / 2;
                        const b0 = decodeHexByte(clean, 0);
                        const b1 = decodeHexByte(clean, 1);
                        const b2 = decodeHexByte(clean, 2);
                        const ft = decodeHexByte(clean, 3);
                        const s0 = decodeHexByte(clean, 5);
                        const s1 = decodeHexByte(clean, 6);
                        const s2 = decodeHexByte(clean, 7);
                        const s3 = decodeHexByte(clean, 8);
                        if (b0 != null and b1 != null and b2 != null and ft != null and s0 != null and s1 != null and s2 != null and s3 != null) {
                            const len24 = (@as(usize, b0.?) << 16) | (@as(usize, b1.?) << 8) | @as(usize, b2.?);
                            const sid = (@as(i64, s0.? & 0x7f) << 24) | (@as(i64, s1.?) << 16) | (@as(i64, s2.?) << 8) | @as(i64, s3.?);
                            if ((ft.? == 0 or ft.? == 1) and sid > 0 and (sid & 1) == 1 and (9 + len24) == total_bytes) {
                                var pxor: i64 = 0;
                                var valid_hex = true;
                                var k: usize = 0;
                                while (k < len24) : (k += 1) {
                                    if (decodeHexByte(clean, 9 + k)) |pb| {
                                        pxor = ((pxor * 3) ^ @as(i64, pb)) & 0xffff;
                                    } else {
                                        valid_hex = false;
                                        break;
                                    }
                                }
                                if (valid_hex) {
                                    const dg = ((sid * 6789) + (@as(i64, @intCast(len24)) * 257) + (@as(i64, ft.?) * 53) + (pxor * 17)) & MASK30;
                                    status = 200;
                                    out = try std.fmt.bufPrint(&rbuf, "{{\"accepted\":true,\"route\":\"h2\",\"stream\":{d},\"digest\":{d}}}", .{ sid, dg });
                                } else {
                                    status = 400;
                                    out = "{\"error\":\"bad payload hex\"}";
                                }
                            } else {
                                status = 400;
                                out = "{\"error\":\"bad h2 envelope\"}";
                            }
                        } else {
                            status = 400;
                            out = "{\"error\":\"bad hex\"}";
                        }
                    } else {
                        status = 400;
                        out = "{\"error\":\"short h2\"}";
                    }
                }

                if (obs_enabled) {
                    const elapsed: i64 = @intCast(std.time.nanoTimestamp() - t0);
                    spans_recorded += 1;
                    const slot: usize = @intCast(spans_recorded & 1023);
                    const line = std.fmt.bufPrint(
                        &obs_ring[slot],
                        "{{\"level\":\"info\",\"msg\":\"gw_request\",\"route\":\"{s}\",\"status\":{d},\"latency_ns\":{d},\"seq\":{d}}}",
                        .{ route, status, elapsed, spans_recorded },
                    ) catch "";
                    obs_ring_len[slot] = line.len;
                }
                try writeJsonResp(conn.stream, status, out, true);
            }

            if (filled > frame_end) {
                std.mem.copyForwards(u8, buf[0 .. filled - frame_end], buf[frame_end..filled]);
            }
            filled -= frame_end;
        }
    }
}
