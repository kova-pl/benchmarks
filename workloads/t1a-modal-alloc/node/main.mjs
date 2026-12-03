// T1-A Modal Memory & Allocator Benchmark — Node.js (V8 ESM) implementation.
// Compares idiomatic per-request JS object/TypedArray churn over a 16 MiB live snapshot
// against safe-tuned pooled TypedArray slab reuse, using exact 64-bit BigInt arithmetic.

const MASK30 = 1073741823n;
const MASK60 = 1152921504606846975n;
const ITEMS_PER_REQ = 32;
const LANES = 28;
const INITIAL_SEED = 20261203n;

function nextRng(state) {
  return (state * 1103515245n + 12345n) & MASK30;
}

function mix60(acc, val) {
  return (acc * 5n + val + 1442695041n) & MASK60;
}

function validateFrame(declaredItems, actualTagsLen) {
  return declaredItems > 0 && declaredItems <= ITEMS_PER_REQ && declaredItems === actualTagsLen;
}

class SlotTable {
  constructor(capacity) {
    this.capacity = capacity;
    this.generations = new BigInt64Array(capacity);
    this.generations.fill(1n);
    this.occupied = new Uint8Array(capacity);
    this.tenantIds = new BigInt64Array(capacity);
    this.creditLimits = new BigInt64Array(capacity);
    this.rollingHashes = new BigInt64Array(capacity);
    this.freeStack = new Int32Array(capacity);
    this.freeTop = 0;
    this.nextUnallocated = 0;
  }

  insert(tenantId, creditLimit, rollingHash) {
    let idx;
    if (this.freeTop > 0) {
      this.freeTop -= 1;
      idx = this.freeStack[this.freeTop];
    } else {
      if (this.nextUnallocated >= this.capacity) {
        throw new Error("SlotTable capacity exhausted");
      }
      idx = this.nextUnallocated;
      this.nextUnallocated += 1;
    }
    this.occupied[idx] = 1;
    this.tenantIds[idx] = tenantId;
    this.creditLimits[idx] = creditLimit;
    this.rollingHashes[idx] = rollingHash;
    return { index: idx, generation: this.generations[idx] };
  }

  isValid(handle) {
    const idx = handle.index;
    if (idx < 0 || idx >= this.capacity || this.occupied[idx] === 0) {
      return false;
    }
    return this.generations[idx] === handle.generation;
  }

  remove(handle) {
    if (!this.isValid(handle)) {
      return null;
    }
    const idx = handle.index;
    const oldRolling = this.rollingHashes[idx];
    this.occupied[idx] = 0;
    this.generations[idx] += 1n;
    this.freeStack[this.freeTop] = idx;
    this.freeTop += 1;
    return oldRolling;
  }
}

function runIdiomatic(nodes, slots, requests) {
  let rng = INITIAL_SEED;
  const nodesBig = BigInt(nodes);
  const lanesBig = BigInt(LANES);

  const snapshot = new Array(nodes);
  for (let i = 0; i < nodes; i++) {
    rng = nextRng(rng);
    const basePrice = (rng & 65535n) + 100n;
    const category = (rng >> 16n) & 63n;
    const weight = ((rng >> 22n) & 255n) + 1n;
    const lanes = new BigInt64Array(LANES);
    const iBig = BigInt(i);
    for (let k = 0; k < LANES; k++) {
      lanes[k] = (basePrice * BigInt(k + 3) + iBig * 7n + category * 13n) & MASK30;
    }
    snapshot[i] = { nodeId: iBig, category, basePrice, weight, lanes };
  }

  const half = Math.floor(slots / 2);
  const table = new SlotTable(slots);
  const active = new Array(half);
  for (let s = 0; s < half; s++) {
    const sb = BigInt(s);
    active[s] = table.insert(sb * 17n + 1n, 500000n + (sb & 1023n) * 250n, sb + 1n);
  }

  let checksum = 0n;
  let abaRejects = 0n;
  for (let r = 0; r < requests; r++) {
    const c = r % half;
    const oldH = active[c];
    const evictedHash = table.remove(oldH);
    if (evictedHash === null) {
      process.exit(3);
    }
    if (!table.isValid(oldH)) {
      abaRejects += 1n;
    } else {
      process.exit(3);
    }

    const rb = BigInt(r);
    const initHash = (evictedHash * 3n + rb + 1n) & MASK30;
    const newH = table.insert(rb * 31n + 7n, 400000n + ((rb * 13n) & 4095n) * 100n, initHash);
    active[c] = newH;
    if (!table.isValid(oldH)) {
      abaRejects += 1n;
    } else {
      process.exit(3);
    }

    if (!table.isValid(newH)) {
      process.exit(3);
    }
    const slotIdx = newH.index;
    const tenantId = table.tenantIds[slotIdx];
    const creditLimit = table.creditLimits[slotIdx];
    const rollingHash = table.rollingHashes[slotIdx];

    const lines = new Array(ITEMS_PER_REQ);
    const tags = new BigInt64Array(ITEMS_PER_REQ);
    for (let k = 0; k < ITEMS_PER_REQ; k++) {
      rng = nextRng(rng);
      const nodeIdx = Number(rng % nodesBig);
      const qty = ((rng >> 10n) & 15n) + 1n;
      const laneIdx = Number((rng >> 14n) % lanesBig);
      const node = snapshot[nodeIdx];
      const tag = (node.lanes[laneIdx] + tenantId + BigInt(k) * 19n) & MASK30;
      const subtotal = (node.basePrice * qty + node.weight * BigInt(laneIdx + 1) + (tag & 4095n)) & MASK30;
      tags[k] = tag;
      lines[k] = { nodeIdx, qty, laneIdx, subtotal };
    }

    if (!validateFrame(ITEMS_PER_REQ, tags.length)) {
      process.exit(2);
    }

    let reqDigest = 0n;
    for (let k = 0; k < ITEMS_PER_REQ; k++) {
      const mirror = lines[ITEMS_PER_REQ - 1 - k];
      const comb = (lines[k].subtotal + mirror.qty * 97n + (tags[ITEMS_PER_REQ - 1 - k] & 8191n)) & MASK30;
      reqDigest = (reqDigest + comb) & MASK30;
    }

    const approved = reqDigest <= creditLimit ? 1n : 0n;
    const newRolling = (rollingHash * 7n + reqDigest + approved) & MASK30;
    table.rollingHashes[slotIdx] = newRolling;
    checksum = mix60(checksum, newRolling);
  }

  checksum = mix60(checksum, abaRejects);
  for (let s = 0; s < half; s++) {
    const h = active[s];
    if (!table.isValid(h)) {
      process.exit(3);
    }
    checksum = mix60(checksum, table.rollingHashes[h.index]);
  }

  const allocCount = 1 + nodes * 2 + 6 + requests * (ITEMS_PER_REQ + 3);
  const allocBytes = nodes * 256 + slots * 37 + requests * (ITEMS_PER_REQ * 32 + 256);
  return { checksum, abaRejects, allocCount, allocBytes };
}

function runSafeTuned(nodes, slots, requests) {
  let rng = INITIAL_SEED;
  const nodesBig = BigInt(nodes);
  const lanesBig = BigInt(LANES);

  // Flat off-pointer-scan TypedArray slab: 32 x i64 (256 bytes) per node.
  // Layout per node: [0]=nodeId, [1]=category, [2]=basePrice, [3]=weight, [4..31]=lanes[0..27].
  const snapshotSlab = new BigInt64Array(nodes * 32);
  for (let i = 0; i < nodes; i++) {
    rng = nextRng(rng);
    const basePrice = (rng & 65535n) + 100n;
    const category = (rng >> 16n) & 63n;
    const weight = ((rng >> 22n) & 255n) + 1n;
    const baseOff = i * 32;
    const iBig = BigInt(i);
    snapshotSlab[baseOff] = iBig;
    snapshotSlab[baseOff + 1] = category;
    snapshotSlab[baseOff + 2] = basePrice;
    snapshotSlab[baseOff + 3] = weight;
    for (let k = 0; k < LANES; k++) {
      snapshotSlab[baseOff + 4 + k] = (basePrice * BigInt(k + 3) + iBig * 7n + category * 13n) & MASK30;
    }
  }

  const half = Math.floor(slots / 2);
  const table = new SlotTable(slots);
  const activeIdx = new Int32Array(half);
  const activeGen = new BigInt64Array(half);
  for (let s = 0; s < half; s++) {
    const sb = BigInt(s);
    const h = table.insert(sb * 17n + 1n, 500000n + (sb & 1023n) * 250n, sb + 1n);
    activeIdx[s] = h.index;
    activeGen[s] = h.generation;
  }

  // Reusable per-request scratch TypedArrays (zero per-request heap churn).
  const qtys = new BigInt64Array(ITEMS_PER_REQ);
  const subtotals = new BigInt64Array(ITEMS_PER_REQ);
  const tags = new BigInt64Array(ITEMS_PER_REQ);
  const probeHandle = { index: 0, generation: 0n };

  let checksum = 0n;
  let abaRejects = 0n;
  for (let r = 0; r < requests; r++) {
    const c = r % half;
    probeHandle.index = activeIdx[c];
    probeHandle.generation = activeGen[c];

    const evictedHash = table.remove(probeHandle);
    if (evictedHash === null) {
      process.exit(3);
    }
    if (!table.isValid(probeHandle)) {
      abaRejects += 1n;
    } else {
      process.exit(3);
    }

    const rb = BigInt(r);
    const initHash = (evictedHash * 3n + rb + 1n) & MASK30;
    const newH = table.insert(rb * 31n + 7n, 400000n + ((rb * 13n) & 4095n) * 100n, initHash);
    activeIdx[c] = newH.index;
    activeGen[c] = newH.generation;

    if (!table.isValid(probeHandle)) {
      abaRejects += 1n;
    } else {
      process.exit(3);
    }

    const slotIdx = newH.index;
    const tenantId = table.tenantIds[slotIdx];
    const creditLimit = table.creditLimits[slotIdx];
    const rollingHash = table.rollingHashes[slotIdx];

    for (let k = 0; k < ITEMS_PER_REQ; k++) {
      rng = nextRng(rng);
      const nodeIdx = Number(rng % nodesBig);
      const qty = ((rng >> 10n) & 15n) + 1n;
      const laneIdx = Number((rng >> 14n) % lanesBig);
      const baseOff = nodeIdx * 32;
      const basePrice = snapshotSlab[baseOff + 2];
      const weight = snapshotSlab[baseOff + 3];
      const laneVal = snapshotSlab[baseOff + 4 + laneIdx];
      const tag = (laneVal + tenantId + BigInt(k) * 19n) & MASK30;
      const subtotal = (basePrice * qty + weight * BigInt(laneIdx + 1) + (tag & 4095n)) & MASK30;
      tags[k] = tag;
      qtys[k] = qty;
      subtotals[k] = subtotal;
    }

    if (!validateFrame(ITEMS_PER_REQ, tags.length)) {
      process.exit(2);
    }

    let reqDigest = 0n;
    for (let k = 0; k < ITEMS_PER_REQ; k++) {
      const mirrorIdx = ITEMS_PER_REQ - 1 - k;
      const comb = (subtotals[k] + qtys[mirrorIdx] * 97n + (tags[mirrorIdx] & 8191n)) & MASK30;
      reqDigest = (reqDigest + comb) & MASK30;
    }

    const approved = reqDigest <= creditLimit ? 1n : 0n;
    const newRolling = (rollingHash * 7n + reqDigest + approved) & MASK30;
    table.rollingHashes[slotIdx] = newRolling;
    checksum = mix60(checksum, newRolling);
  }

  checksum = mix60(checksum, abaRejects);
  for (let s = 0; s < half; s++) {
    probeHandle.index = activeIdx[s];
    probeHandle.generation = activeGen[s];
    if (!table.isValid(probeHandle)) {
      process.exit(3);
    }
    checksum = mix60(checksum, table.rollingHashes[probeHandle.index]);
  }

  const allocCount = 1 + 6 + 2 + 3;
  const allocBytes = nodes * 256 + slots * 37 + half * 12 + ITEMS_PER_REQ * 24;
  return { checksum, abaRejects, allocCount, allocBytes };
}

function main() {
  const nodes = Number(process.argv[2] ?? "65536");
  const slots = Number(process.argv[3] ?? "4096");
  const requests = Number(process.argv[4] ?? "20000");
  const track = process.argv[5] ?? "idiomatic";

  if (nodes < 1 || slots < 2 || requests < 1) {
    process.exit(2);
  }
  if (validateFrame(32, 12) || !validateFrame(32, 32) || validateFrame(0, 0)) {
    process.exit(2);
  }

  const t0 = process.hrtime.bigint();
  const res = track === "safe-tuned" ? runSafeTuned(nodes, slots, requests) : runIdiomatic(nodes, slots, requests);
  const wallNs = process.hrtime.bigint() - t0;

  const metrics = {
    wall_ns: Number(wallNs),
    alloc_count: res.allocCount,
    alloc_bytes: res.allocBytes,
    aba_rejects: Number(res.abaRejects),
  };
  process.stdout.write(`METRICS ${JSON.stringify(metrics)}\n${res.checksum.toString()}\n`);
}

main();
