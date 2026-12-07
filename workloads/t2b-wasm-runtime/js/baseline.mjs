// Pure V8 JavaScript baseline: same deterministic CRC32 + 64-bit transform.
const MASK64 = (1n << 64n) - 1n
const MIX_MUL = 6364136223846793005n
const MIX_ADD = 1442695040888963407n
const FNV_MUL = 1099511628211n
const INITIAL_STATE = 0x13198a2e03707344n

const CRC_TABLE = (() => {
  const table = new Uint32Array(256)
  for (let n = 0; n < 256; n++) {
    let c = n
    for (let bit = 0; bit < 8; bit++) {
      c = (c & 1) ? (0xedb88320 ^ (c >>> 1)) : (c >>> 1)
    }
    table[n] = c
  }
  return table
})()

export function fill(buffer) {
  for (let i = 0; i < buffer.length; i++) {
    buffer[i] = ((i * 31 + 90) ^ (i >> 3) ^ (i >> 11)) & 0xff
  }
}

export function compute(buffer, passes) {
  const length = BigInt(buffer.length)
  let crc = 0xffffffff
  let state = INITIAL_STATE
  let checksum = 0n
  for (let p = 0; p < passes; p++) {
    for (let i = 0; i < buffer.length; i++) {
      const byte = buffer[i]
      crc = (CRC_TABLE[(crc ^ byte) & 0xff] ^ (crc >>> 8)) >>> 0
      state = (state * MIX_MUL + MIX_ADD + (BigInt(p) * length + BigInt(i))) & MASK64
      checksum ^= state
      checksum = (checksum * FNV_MUL + (BigInt(crc) ^ (BigInt(byte) << 32n))) & MASK64
    }
  }
  return BigInt.asIntN(64, checksum ^ state ^ BigInt(crc) ^ (BigInt(passes) * length))
}
