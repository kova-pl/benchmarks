// T2-B Zig wasm32-freestanding reference: same CRC32 + numeric transform.
const BUFFER_BYTES: usize = 1_048_576;
const MIX_MUL: u64 = 6364136223846793005;
const MIX_ADD: u64 = 1442695040888963407;
const FNV_MUL: u64 = 1099511628211;
const SEED: u64 = 0x13198a2e03707344;

var buffer: [BUFFER_BYTES]u8 = [_]u8{0} ** BUFFER_BYTES;

export fn buffer_ptr() usize {
    return @intFromPtr(&buffer);
}

export fn buffer_len() usize {
    return BUFFER_BYTES;
}

export fn compute(base: usize, length: usize, passes: usize) i64 {
    if (length > BUFFER_BYTES) return 0;
    const pointer: [*]const u8 = @ptrFromInt(base);
    const bytes = pointer[0..length];
    var table: [256]u32 = undefined;
    for (0..256) |n| {
        var c: u32 = @intCast(n);
        for (0..8) |_| {
            c = if ((c & 1) != 0) 0xedb88320 ^ (c >> 1) else c >> 1;
        }
        table[n] = c;
    }
    var crc: u32 = 0xffffffff;
    var state: u64 = SEED;
    var checksum: u64 = 0;
    var p: usize = 0;
    while (p < passes) : (p += 1) {
        var i: usize = 0;
        while (i < length) : (i += 1) {
            const byte = bytes[i];
            crc = table[(crc ^ @as(u32, byte)) & 255] ^ (crc >> 8);
            state = state *% MIX_MUL +% MIX_ADD +% @as(u64, @intCast(p * length + i));
            checksum ^= state;
            checksum = checksum *% FNV_MUL +% (@as(u64, crc) ^ (@as(u64, byte) << 32));
        }
    }
    const result = checksum ^ state ^ @as(u64, crc) ^ @as(u64, @intCast(passes * length));
    return @bitCast(result);
}
