// T1-A Modal Memory & Allocator Benchmark — Zig implementation.
// Compares per-request ArenaAllocator init/deinit (idiomatic) against a single
// ArenaAllocator reset with .retain_capacity across waves (safe-tuned).

const std = @import("std");
const cfg = @import("bench_cfg.zig");

const MASK30: i64 = 1_073_741_823;
const MASK60: i64 = 1_152_921_504_606_846_975;
const ITEMS_PER_REQ: usize = 32;
const LANES: usize = 28;
const INITIAL_SEED: i64 = 20_261_203;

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

inline fn nextRng(state: i64) i64 {
    return ((state * 1_103_515_245) + 12_345) & MASK30;
}

inline fn mix60(acc: i64, val: i64) i64 {
    return ((acc * 5) + val + 1_442_695_041) & MASK60;
}

noinline fn validateFrame(declared_items: usize, actual_tags_len: usize) bool {
    return declared_items > 0 and declared_items <= ITEMS_PER_REQ and declared_items == actual_tags_len;
}

const CatalogNode = extern struct {
    node_id: i64,
    category: i64,
    base_price: i64,
    weight: i64,
    lanes: [LANES]i64,
};

comptime {
    if (@sizeOf(CatalogNode) != 256) {
        @compileError("CatalogNode must be 256 bytes");
    }
}

const Handle = struct {
    index: usize,
    generation: i64,
};

const SessionEntry = struct {
    tenant_id: i64,
    credit_limit: i64,
    rolling_hash: i64,
};

const SlotTable = struct {
    generations: []i64,
    occupied: []bool,
    entries: []SessionEntry,
    free_stack: []usize,
    free_top: usize,
    next_unallocated: usize,

    fn init(alloc: std.mem.Allocator, capacity: usize) !SlotTable {
        const gens = try alloc.alloc(i64, capacity);
        @memset(gens, 1);
        const occ = try alloc.alloc(bool, capacity);
        @memset(occ, false);
        const ents = try alloc.alloc(SessionEntry, capacity);
        const fstack = try alloc.alloc(usize, capacity);
        return SlotTable{
            .generations = gens,
            .occupied = occ,
            .entries = ents,
            .free_stack = fstack,
            .free_top = 0,
            .next_unallocated = 0,
        };
    }

    fn deinit(self: *SlotTable, alloc: std.mem.Allocator) void {
        alloc.free(self.generations);
        alloc.free(self.occupied);
        alloc.free(self.entries);
        alloc.free(self.free_stack);
    }

    fn insert(self: *SlotTable, entry: SessionEntry) Handle {
        var idx: usize = 0;
        if (self.free_top > 0) {
            self.free_top -= 1;
            idx = self.free_stack[self.free_top];
        } else {
            idx = self.next_unallocated;
            self.next_unallocated += 1;
        }
        self.occupied[idx] = true;
        self.entries[idx] = entry;
        return Handle{ .index = idx, .generation = self.generations[idx] };
    }

    fn get(self: *const SlotTable, h: Handle) ?SessionEntry {
        if (h.index >= self.entries.len or !self.occupied[h.index]) return null;
        if (self.generations[h.index] != h.generation) return null;
        return self.entries[h.index];
    }

    fn updateRollingHash(self: *SlotTable, h: Handle, new_hash: i64) bool {
        if (h.index >= self.entries.len or !self.occupied[h.index]) return false;
        if (self.generations[h.index] != h.generation) return false;
        self.entries[h.index].rolling_hash = new_hash;
        return true;
    }

    fn remove(self: *SlotTable, h: Handle) ?SessionEntry {
        const entry = self.get(h) orelse return null;
        self.occupied[h.index] = false;
        self.generations[h.index] += 1;
        self.free_stack[self.free_top] = h.index;
        self.free_top += 1;
        return entry;
    }
};

const OrderLine = struct {
    node_idx: usize,
    qty: i64,
    lane_idx: usize,
    subtotal: i64,
};

const RunSummary = struct {
    checksum: i64,
    aba_rejects: i64,
    alloc_count: u64,
    alloc_bytes: u64,
};

noinline fn executeWorkload(nodes: usize, slots: usize, requests: usize, safe_tuned: bool) !RunSummary {
    const base_alloc = std.heap.page_allocator;
    var rng: i64 = INITIAL_SEED;

    const snapshot = try base_alloc.alloc(CatalogNode, nodes);
    defer base_alloc.free(snapshot);

    for (0..nodes) |i| {
        rng = nextRng(rng);
        const base_price = (rng & 65_535) + 100;
        const category = (rng >> 16) & 63;
        const weight = ((rng >> 22) & 255) + 1;
        var node = CatalogNode{
            .node_id = @intCast(i),
            .category = category,
            .base_price = base_price,
            .weight = weight,
            .lanes = undefined,
        };
        const i64_val: i64 = @intCast(i);
        for (0..LANES) |k| {
            const k64: i64 = @intCast(k + 3);
            node.lanes[k] = ((base_price * k64) + (i64_val * 7) + (category * 13)) & MASK30;
        }
        snapshot[i] = node;
    }

    const half = slots / 2;
    var table = try SlotTable.init(base_alloc, slots);
    defer table.deinit(base_alloc);

    const active = try base_alloc.alloc(Handle, half);
    defer base_alloc.free(active);

    for (0..half) |s| {
        const s64: i64 = @intCast(s);
        active[s] = table.insert(SessionEntry{
            .tenant_id = (s64 * 17) + 1,
            .credit_limit = 500_000 + ((s64 & 1023) * 250),
            .rolling_hash = s64 + 1,
        });
    }

    var shared_arena = std.heap.ArenaAllocator.init(base_alloc);
    defer shared_arena.deinit();

    var alloc_count: u64 = 1 + 4 + 1 + @as(u64, if (safe_tuned) 2 else 0);
    var alloc_bytes: u64 = @intCast(nodes * @sizeOf(CatalogNode) +
        slots * (@sizeOf(i64) + @sizeOf(bool) + @sizeOf(SessionEntry) + @sizeOf(usize)) +
        half * @sizeOf(Handle));
    if (safe_tuned) {
        alloc_bytes += @intCast(ITEMS_PER_REQ * (@sizeOf(OrderLine) + @sizeOf(i64)));
    }

    var checksum: i64 = 0;
    var aba_rejects: i64 = 0;
    const nodes64: i64 = @intCast(nodes);
    const lanes64: i64 = @intCast(LANES);

    for (0..requests) |r| {
        const c = r % half;
        const old_h = active[c];
        const evicted = table.remove(old_h) orelse std.process.exit(3);
        if (table.get(old_h) == null) {
            aba_rejects += 1;
        } else {
            std.process.exit(3);
        }

        const r64: i64 = @intCast(r);
        const init_hash = ((evicted.rolling_hash * 3) + r64 + 1) & MASK30;
        const new_h = table.insert(SessionEntry{
            .tenant_id = (r64 * 31) + 7,
            .credit_limit = 400_000 + (((r64 * 13) & 4095) * 100),
            .rolling_hash = init_hash,
        });
        active[c] = new_h;

        if (table.get(old_h) == null) {
            aba_rejects += 1;
        } else {
            std.process.exit(3);
        }

        const sess = table.get(new_h) orelse std.process.exit(3);

        var local_arena = std.heap.ArenaAllocator.init(base_alloc);
        defer if (!safe_tuned) local_arena.deinit();

        const req_alloc = if (safe_tuned) shared_arena.allocator() else local_arena.allocator();
        if (!safe_tuned) {
            alloc_count += 2;
            alloc_bytes += @intCast(ITEMS_PER_REQ * (@sizeOf(OrderLine) + @sizeOf(i64)));
        }

        const lines = try req_alloc.alloc(OrderLine, ITEMS_PER_REQ);
        const tags = try req_alloc.alloc(i64, ITEMS_PER_REQ);

        for (0..ITEMS_PER_REQ) |k| {
            rng = nextRng(rng);
            const node_idx: usize = @intCast(@rem(rng, nodes64));
            const qty = ((rng >> 10) & 15) + 1;
            const lane_idx: usize = @intCast(@rem(rng >> 14, lanes64));
            const node = &snapshot[node_idx];
            const k64: i64 = @intCast(k);
            const lane_i64: i64 = @intCast(lane_idx + 1);
            const tag = (node.lanes[lane_idx] + sess.tenant_id + (k64 * 19)) & MASK30;
            const subtotal = ((node.base_price * qty) + (node.weight * lane_i64) + (tag & 4095)) & MASK30;
            tags[k] = tag;
            lines[k] = OrderLine{
                .node_idx = node_idx,
                .qty = qty,
                .lane_idx = lane_idx,
                .subtotal = subtotal,
            };
        }

        if (!validateFrame(ITEMS_PER_REQ, tags.len)) {
            std.process.exit(2);
        }

        std.mem.doNotOptimizeAway(lines.ptr);
        std.mem.doNotOptimizeAway(tags.ptr);

        var req_digest: i64 = 0;
        for (0..ITEMS_PER_REQ) |k| {
            const mirror_idx = ITEMS_PER_REQ - 1 - k;
            const mirror = lines[mirror_idx];
            const comb = (lines[k].subtotal + (mirror.qty * 97) + (tags[mirror_idx] & 8191)) & MASK30;
            req_digest = (req_digest + comb) & MASK30;
        }

        if (safe_tuned) {
            _ = shared_arena.reset(.retain_capacity);
        }

        const approved: i64 = if (req_digest <= sess.credit_limit) 1 else 0;
        const new_rolling = ((sess.rolling_hash * 7) + req_digest + approved) & MASK30;
        if (!table.updateRollingHash(new_h, new_rolling)) {
            std.process.exit(3);
        }
        checksum = mix60(checksum, new_rolling);
    }

    std.mem.doNotOptimizeAway(snapshot.ptr);
    checksum = mix60(checksum, aba_rejects);
    for (0..half) |s| {
        const sess = table.get(active[s]) orelse std.process.exit(3);
        checksum = mix60(checksum, sess.rolling_hash);
    }

    return RunSummary{
        .checksum = checksum,
        .aba_rejects = aba_rejects,
        .alloc_count = alloc_count,
        .alloc_bytes = alloc_bytes,
    };
}

pub fn main() !void {
    if (cfg.nodes < 1 or cfg.slots < 2 or cfg.requests < 1) {
        std.process.exit(2);
    }
    if (validateFrame(32, 12) or !validateFrame(32, 32) or validateFrame(0, 0)) {
        std.process.exit(2);
    }

    var timer = try Timer.start();
    const res = try executeWorkload(cfg.nodes, cfg.slots, cfg.requests, cfg.safe_tuned);
    const wall_ns = timer.read();

    var buf: [256]u8 = undefined;
    const out = try std.fmt.bufPrint(
        &buf,
        "METRICS {{\"wall_ns\":{d},\"alloc_count\":{d},\"alloc_bytes\":{d},\"aba_rejects\":{d}}}\n{d}\n",
        .{ wall_ns, res.alloc_count, res.alloc_bytes, res.aba_rejects, res.checksum },
    );
    if (@hasDecl(std.Io, "Threaded")) {
        const io = std.Io.Threaded.global_single_threaded.io();
        try std.Io.File.stdout().writeStreamingAll(io, out);
    } else {
        const stdout = if (@hasDecl(std.fs.File, "stdout")) std.fs.File.stdout() else std.io.getStdOut();
        try stdout.writeAll(out);
    }
}
