import { performance } from "node:perf_hooks";

const MASK64 = (1n << 64n) - 1n;
const SEED = 0x9E3779B97F4A7C15n;
const SHA256_IV = [
  0x6A09E667, 0xBB67AE85, 0x3C6EF372, 0xA54FF53A,
  0x510E527F, 0x9B05688C, 0x1F83D9AB, 0x5BE0CD19,
];
const SHA256_K = [
  0x428A2F98, 0x71374491, 0xB5C0FBCF, 0xE9B5DBA5, 0x3956C25B, 0x59F111F1, 0x923F82A4, 0xAB1C5ED5,
  0xD807AA98, 0x12835B01, 0x243185BE, 0x550C7DC3, 0x72BE5D74, 0x80DEB1FE, 0x9BDC06A7, 0xC19BF174,
  0xE49B69C1, 0xEFBE4786, 0x0FC19DC6, 0x240CA1CC, 0x2DE92C6F, 0x4A7484AA, 0x5CB0A9DC, 0x76F988DA,
  0x983E5152, 0xA831C66D, 0xB00327C8, 0xBF597FC7, 0xC6E00BF3, 0xD5A79147, 0x06CA6351, 0x14292967,
  0x27B70A85, 0x2E1B2138, 0x4D2C6DFC, 0x53380D13, 0x650A7354, 0x766A0ABB, 0x81C2C92E, 0x92722C85,
  0xA2BFE8A1, 0xA81A664B, 0xC24B8B70, 0xC76C51A3, 0xD192E819, 0xD6990624, 0xF40E3585, 0x106AA070,
  0x19A4C116, 0x1E376C08, 0x2748774C, 0x34B0BCB5, 0x391C0CB3, 0x4ED8AA4A, 0x5B9CCA4F, 0x682E6FF3,
  0x748F82EE, 0x78A5636F, 0x84C87814, 0x8CC70208, 0x90BEFFFA, 0xA4506CEB, 0xBEF9A3F7, 0xC67178F2,
];
const BLAKE_PERMUTATION = [2, 6, 3, 10, 7, 0, 4, 13, 1, 11, 12, 5, 9, 14, 15, 8];

const SCALES = {
  small: { numericRounds: 20_000, sortKeys: 20_000, hashBytes: 1 << 20, vmOps: 100_000 },
  default: { numericRounds: 1_000_000, sortKeys: 200_000, hashBytes: 8 << 20, vmOps: 1_000_000 },
};

function mix64(value) {
  value &= MASK64;
  value ^= value >> 30n;
  value = (value * 0xBF58476D1CE4E5B9n) & MASK64;
  value ^= value >> 27n;
  value = (value * 0x94D049BB133111EBn) & MASK64;
  return (value ^ (value >> 31n)) & MASK64;
}

function xorshift64star(value) {
  value &= MASK64;
  value ^= (value << 13n) & MASK64;
  value ^= value >> 7n;
  value ^= (value << 17n) & MASK64;
  return (value * 0x2545F4914F6CDD1Dn) & MASK64;
}

function rotateLeft(value, bits) {
  bits &= 63;
  if (bits === 0) return value & MASK64;
  return ((value << BigInt(bits)) | (value >> BigInt(64 - bits))) & MASK64;
}

function numericChecksum(rounds) {
  const matrixA = new BigUint64Array(64);
  const matrixB = new BigUint64Array(64);
  for (let i = 0n; i < 64n; i++) {
    matrixA[i] = mix64(SEED ^ ((i * 0xA24BAED4963EE407n) & MASK64));
    matrixB[i] = mix64(SEED ^ 0x9FB21C651E98DF25n ^ ((i * 0xC2B2AE3D27D4EB4Fn) & MASK64));
  }
  let state = SEED ^ 0x243F6A8885A308D3n;
  let fnv = 0xCBF29CE484222325n;
  let sip = 0x736F6D6570736575n;
  let dotAcc = 0n;
  for (let round = 0; round < rounds; round++) {
    state = xorshift64star(state);
    fnv = ((fnv ^ state) * 0x100000001B3n) & MASK64;
    sip = rotateLeft(sip ^ state ^ rotateLeft(state, 17), 13);
    sip = (sip * 0x9E3779B97F4A7C15n) & MASK64;
    const row = Number((state >> 32n) & 7n);
    const col = Number((state >> 40n) & 7n);
    let dot = 0n;
    for (let k = 0; k < 8; k++) {
      dot = (dot + matrixA[row * 8 + k] * matrixB[k * 8 + col]) & MASK64;
    }
    matrixA[Number((state >> 48n) & 63n)] ^= dot ^ fnv;
    matrixB[Number((state >> 56n) & 63n)] ^= rotateLeft(dot, 29) ^ sip;
    dotAcc = (dotAcc + dot) & MASK64;
  }
  let acc = mix64(state ^ fnv ^ sip ^ dotAcc);
  for (let i = 0; i < 64; i++) {
    acc = mix64(acc ^ matrixA[i] ^ rotateLeft(matrixB[i], 7));
  }
  return acc;
}

function quicksort(values) {
  if (values.length < 2) return;
  const stack = [[0, values.length - 1]];
  while (stack.length > 0) {
    let [lo, hi] = stack.pop();
    while (lo < hi) {
      const pivot = values[lo + Math.floor((hi - lo) / 2)];
      let store = lo;
      for (let scan = lo; scan < hi; scan++) {
        if (values[scan] < pivot) {
          const temp = values[store];
          values[store] = values[scan];
          values[scan] = temp;
          store++;
        }
      }
      const temp = values[store];
      values[store] = values[hi];
      values[hi] = temp;
      if (store - lo > hi - store) {
        if (store > lo) stack.push([lo, store - 1]);
        lo = store + 1;
      } else {
        if (store < hi) stack.push([store + 1, hi]);
        hi = store - 1;
      }
    }
  }
}

function siftDown(values, root, end) {
  while (root * 2 + 1 <= end) {
    let child = root * 2 + 1;
    if (child + 1 <= end && values[child] < values[child + 1]) child++;
    if (values[root] < values[child]) {
      const temp = values[root];
      values[root] = values[child];
      values[child] = temp;
      root = child;
    } else {
      return;
    }
  }
}

function heapsort(values) {
  const count = values.length;
  if (count < 2) return;
  for (let start = Math.floor((count - 2) / 2); start >= 0; start--) {
    siftDown(values, start, count - 1);
  }
  for (let end = count - 1; end > 0; end--) {
    const temp = values[0];
    values[0] = values[end];
    values[end] = temp;
    siftDown(values, 0, end - 1);
  }
}

function foldSorted(seedValue, values) {
  let acc = mix64(seedValue ^ 0xA0761D6478BD642Fn);
  for (let i = 0; i < values.length; i++) {
    acc = mix64(acc ^ mix64(BigInt(values[i]) & MASK64));
  }
  return mix64(acc ^ BigInt(values.length));
}

function sortChecksum(keys) {
  let state = SEED ^ 0xE7037ED1A0B428DBn;
  const quickValues = new BigInt64Array(keys);
  const heapValues = new BigInt64Array(keys);
  for (let i = 0; i < keys; i++) {
    state = xorshift64star(state);
    quickValues[i] = BigInt.asIntN(64, state);
    heapValues[i] = BigInt.asIntN(64, state);
  }
  quicksort(quickValues);
  heapsort(heapValues);
  let equal = true;
  for (let i = 0; i < keys; i++) {
    if (quickValues[i] !== heapValues[i]) {
      equal = false;
      break;
    }
  }
  const quickFold = foldSorted(SEED ^ 0x8EBC6AF09C88C6E3n, quickValues);
  const heapFold = foldSorted(SEED ^ 0x589965CC75374CC3n, heapValues);
  return mix64(quickFold ^ rotateLeft(heapFold, 29) ^ (equal ? 1n : 0n));
}

function rotr32(value, bits) {
  bits &= 31;
  value >>>= 0;
  if (bits === 0) return value;
  return ((value >>> bits) | (value << (32 - bits))) >>> 0;
}

function sha256Block(state, block) {
  const schedule = new Uint32Array(64);
  for (let i = 0; i < 16; i++) {
    const p = i * 4;
    schedule[i] = ((block[p] << 24) | (block[p + 1] << 16) | (block[p + 2] << 8) | block[p + 3]) >>> 0;
  }
  for (let i = 16; i < 64; i++) {
    const x = schedule[i - 15];
    const y = schedule[i - 2];
    const s0 = rotr32(x, 7) ^ rotr32(x, 18) ^ (x >>> 3);
    const s1 = rotr32(y, 17) ^ rotr32(y, 19) ^ (y >>> 10);
    schedule[i] = (schedule[i - 16] + s0 + schedule[i - 7] + s1) >>> 0;
  }
  let [a, b, c, d, e, f, g, h] = state;
  for (let i = 0; i < 64; i++) {
    const s1 = rotr32(e, 6) ^ rotr32(e, 11) ^ rotr32(e, 25);
    const choose = (e & f) ^ (~e & g);
    const t1 = (h + s1 + choose + SHA256_K[i] + schedule[i]) >>> 0;
    const s0 = rotr32(a, 2) ^ rotr32(a, 13) ^ rotr32(a, 22);
    const majority = (a & b) ^ (a & c) ^ (b & c);
    const t2 = (s0 + majority) >>> 0;
    h = g;
    g = f;
    f = e;
    e = (d + t1) >>> 0;
    d = c;
    c = b;
    b = a;
    a = (t1 + t2) >>> 0;
  }
  state[0] = (state[0] + a) >>> 0;
  state[1] = (state[1] + b) >>> 0;
  state[2] = (state[2] + c) >>> 0;
  state[3] = (state[3] + d) >>> 0;
  state[4] = (state[4] + e) >>> 0;
  state[5] = (state[5] + f) >>> 0;
  state[6] = (state[6] + g) >>> 0;
  state[7] = (state[7] + h) >>> 0;
}

function sha256Digest(data) {
  const state = SHA256_IV.slice();
  const fullBlocks = Math.floor(data.length / 64);
  for (let blockIndex = 0; blockIndex < fullBlocks; blockIndex++) {
    sha256Block(state, data.subarray(blockIndex * 64, blockIndex * 64 + 64));
  }
  const tail = Array.from(data.subarray(fullBlocks * 64));
  tail.push(0x80);
  if (tail.length > 56) {
    while (tail.length < 64) tail.push(0);
    sha256Block(state, tail);
    tail.length = 0;
  }
  while (tail.length < 56) tail.push(0);
  const bitLength = BigInt(data.length) * 8n;
  for (let shift = 56n; shift >= 0n; shift -= 8n) {
    tail.push(Number((bitLength >> shift) & 255n));
  }
  sha256Block(state, tail);
  return state;
}

function blake3G(v, a, b, c, d, x, y) {
  v[a] = (v[a] + v[b] + x) >>> 0;
  v[d] = rotr32(v[d] ^ v[a], 16);
  v[c] = (v[c] + v[d]) >>> 0;
  v[b] = rotr32(v[b] ^ v[c], 12);
  v[a] = (v[a] + v[b] + y) >>> 0;
  v[d] = rotr32(v[d] ^ v[a], 8);
  v[c] = (v[c] + v[d]) >>> 0;
  v[b] = rotr32(v[b] ^ v[c], 7);
}

function blake3Compress(chaining, block, counter) {
  const message = new Uint32Array(16);
  for (let i = 0; i < 16; i++) {
    const p = i * 4;
    message[i] = (block[p] | (block[p + 1] << 8) | (block[p + 2] << 16) | (block[p + 3] << 24)) >>> 0;
  }
  const v = new Uint32Array([
    chaining[0], chaining[1], chaining[2], chaining[3],
    chaining[4], chaining[5], chaining[6], chaining[7],
    SHA256_IV[0], SHA256_IV[1], SHA256_IV[2], SHA256_IV[3],
    Number(counter & 0xFFFFFFFFn), Number((counter >> 32n) & 0xFFFFFFFFn), 64, 0,
  ]);
  for (let round = 0; round < 7; round++) {
    blake3G(v, 0, 4, 8, 12, message[0], message[1]);
    blake3G(v, 1, 5, 9, 13, message[2], message[3]);
    blake3G(v, 2, 6, 10, 14, message[4], message[5]);
    blake3G(v, 3, 7, 11, 15, message[6], message[7]);
    blake3G(v, 0, 5, 10, 15, message[8], message[9]);
    blake3G(v, 1, 6, 11, 12, message[10], message[11]);
    blake3G(v, 2, 7, 8, 13, message[12], message[13]);
    blake3G(v, 3, 4, 9, 14, message[14], message[15]);
    if (round !== 6) {
      const previous = message.slice();
      for (let i = 0; i < 16; i++) message[i] = previous[BLAKE_PERMUTATION[i]];
    }
  }
  const output = new Uint32Array(8);
  for (let i = 0; i < 8; i++) output[i] = (v[i] ^ v[i + 8]) >>> 0;
  return output;
}

function blake3StyleDigest(data) {
  let chaining = new Uint32Array(SHA256_IV);
  const fullBlocks = Math.floor(data.length / 64);
  for (let blockIndex = 0; blockIndex < fullBlocks; blockIndex++) {
    chaining = blake3Compress(chaining, data.subarray(blockIndex * 64, blockIndex * 64 + 64), BigInt(blockIndex));
  }
  return chaining;
}

function deterministicBytes(size) {
  const data = new Uint8Array(size);
  for (let i = 0; i < size; i++) data[i] = (i ^ (i >> 7) ^ (i * 13)) & 255;
  return data;
}

function hashChecksum(size) {
  const data = deterministicBytes(size);
  const sha = sha256Digest(data);
  const blake = blake3StyleDigest(data);
  let acc = SEED ^ 0x3C79AC492BA7B653n;
  for (const word of sha) acc = mix64(acc ^ BigInt(word));
  for (const word of blake) acc = mix64(acc ^ BigInt(word) ^ 0x94D049BB133111EBn);
  return mix64(acc ^ BigInt(size));
}

function vmChecksum(ops) {
  let state = SEED ^ 0xDB4F0B9175AE2165n;
  const code = new BigUint64Array(1024);
  for (let i = 0; i < 1024; i++) {
    state = xorshift64star(state);
    code[i] = state;
  }
  const regs = new BigUint64Array(16);
  const memory = new BigUint64Array(256);
  let pc = 0;
  for (let step = 0; step < ops; step++) {
    const inst = code[pc];
    pc = (pc + 1) & 1023;
    const op = Number(inst & 15n);
    const a = Number((inst >> 4n) & 15n);
    const b = Number((inst >> 8n) & 15n);
    const shift = BigInt(Number((inst >> 12n) & 63n));
    const imm = (inst >> 16n) & 0xFFFFn;
    switch (op) {
      case 0: regs[a] = (regs[a] + regs[b]) & MASK64; break;
      case 1: regs[a] = (regs[a] - regs[b]) & MASK64; break;
      case 2: regs[a] = (regs[a] ^ regs[b]) & MASK64; break;
      case 3: regs[a] &= regs[b]; break;
      case 4: regs[a] |= regs[b]; break;
      case 5: regs[a] = (regs[a] * regs[b]) & MASK64; break;
      case 6: regs[a] = rotateLeft(regs[a], Number(shift)); break;
      case 7: regs[a] = (regs[a] << shift) & MASK64; break;
      case 8: regs[a] = regs[a] >> shift; break;
      case 9: regs[a] = mix64(regs[a] ^ regs[b] ^ imm); break;
      case 10: regs[a] = memory[Number((BigInt(b) + imm) & 255n)]; break;
      case 11: memory[Number((BigInt(b) + imm) & 255n)] = regs[a] & 255n; break;
      case 12: {
        const temp = regs[a];
        regs[a] = regs[b];
        regs[b] = temp;
        break;
      }
      case 13: regs[a] ^= MASK64; break;
      case 14:
        if (regs[b] !== 0n) pc = (pc + Number(regs[a] & 31n) + Number(imm & 31n)) & 1023;
        break;
      default: regs[a] = (regs[a] + imm) & MASK64;
    }
  }
  let acc = SEED ^ 0xD6E8FEB86659FD93n;
  for (const value of regs) acc = mix64(acc ^ value);
  for (const value of memory) acc = mix64(acc ^ value);
  return mix64(acc ^ BigInt(ops) ^ BigInt(pc));
}

function combine(numeric, sortValue, hashing, vm) {
  return mix64(mix64(numeric ^ rotateLeft(sortValue, 17)) ^ mix64(hashing ^ rotateLeft(vm, 33)));
}

function signedDecimal(value) {
  return BigInt.asIntN(64, value).toString();
}

function hex64(value) {
  return `0x${(value & MASK64).toString(16).padStart(16, "0")}`;
}

function parseArgs(argv) {
  let scale = "default";
  let phase = "all";
  for (let i = 0; i < argv.length; i++) {
    if (argv[i] === "--scale" && i + 1 < argv.length) scale = argv[++i];
    else if (argv[i] === "--phase" && i + 1 < argv.length) phase = argv[++i];
  }
  return [scale, phase];
}

const [scaleName, phase] = parseArgs(process.argv.slice(2));
const params = SCALES[scaleName];
if (!params) {
  console.error(`invalid scale: ${scaleName}`);
  process.exit(2);
}

const started = performance.now();
function nsSince(start) {
  return Math.floor((performance.now() - start) * 1_000_000);
}

let result;
if (phase === "numeric") {
  const start = performance.now();
  result = `${hex64(numericChecksum(params.numericRounds))} ${nsSince(start)}`;
} else if (phase === "sort") {
  const start = performance.now();
  result = `${hex64(sortChecksum(params.sortKeys))} ${nsSince(start)}`;
} else if (phase === "hash") {
  const start = performance.now();
  result = `${hex64(hashChecksum(params.hashBytes))} ${nsSince(start)}`;
} else if (phase === "vm") {
  const start = performance.now();
  result = `${hex64(vmChecksum(params.vmOps))} ${nsSince(start)}`;
} else if (phase === "all") {
  const numericStart = performance.now();
  const numeric = numericChecksum(params.numericRounds);
  const numericNS = nsSince(numericStart);
  const sortStart = performance.now();
  const sortValue = sortChecksum(params.sortKeys);
  const sortNS = nsSince(sortStart);
  const hashStart = performance.now();
  const hashing = hashChecksum(params.hashBytes);
  const hashNS = nsSince(hashStart);
  const vmStart = performance.now();
  const vm = vmChecksum(params.vmOps);
  const vmNS = nsSince(vmStart);
  const total = combine(numeric, sortValue, hashing, vm);
  result = JSON.stringify({
    checksum: signedDecimal(total),
    checksum_hex: hex64(total),
    elapsed_ns: nsSince(started),
    phases: {
      numeric: hex64(numeric),
      sort: hex64(sortValue),
      hash: hex64(hashing),
      vm: hex64(vm),
    },
    phase_ns: {
      numeric: numericNS,
      sort: sortNS,
      hash: hashNS,
      vm: vmNS,
    },
  });
} else {
  console.error(`invalid phase: ${phase}`);
  process.exit(2);
}
console.log(result);
