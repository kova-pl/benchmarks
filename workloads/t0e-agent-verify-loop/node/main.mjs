// T0-E Agent Verification & Contract Loop — Safe Node.js V8 TypedArray implementation.

const MASK30 = 1073741823n;
const MASK60 = 1152921504606846975n;
const INITIAL_SEED = 20261214n;
const TOTAL_WIRE_LEN = 64;
const RING_CAP = 64;
const RING_MASK = 63;
const DEFAULT_FRAMES = 200000;

function nextRng(state) {
  return ((state * 1103515245n) + 12345n) & MASK30;
}

function mix60(acc, val) {
  return ((acc * 5n) + (val & MASK60) + 1442695041n) & MASK60;
}

function contractWireRangeValid(totalLen, start, sliceLen) {
  if (totalLen < 0 || start < 0 || sliceLen < 0) return false;
  if (start > totalLen || sliceLen > totalLen - start) return false;
  return (start & 3) === 0;
}

function contractSliceLenConserved(start, endIdx, outLen) {
  return start >= 0 && endIdx >= start && outLen === (endIdx - start) && outLen >= 0;
}

function contractRingNextHead(head, liveLen, cap) {
  if (liveLen < cap) return head;
  const next = head + 1;
  return next === cap ? 0 : next; // T0E_SEED_SITE
}

function contractRingPost(oldHead, oldLen, newHead, newLen, cap) {
  if (cap <= 0 || newHead < 0 || newHead >= cap || newLen < 0 || newLen > cap) return false;
  if (oldLen < cap) {
    return newHead === oldHead && newLen === oldLen + 1;
  }
  const expHead = (oldHead + 1 === cap) ? 0 : (oldHead + 1);
  return newLen === cap && newHead === expHead;
}

function executeBaseline(frames) {
  const wire = new BigInt64Array(TOTAL_WIRE_LEN);
  for (let b = 0; b < TOTAL_WIRE_LEN; b++) {
    wire[b] = BigInt(((b * 37) + 19) & 255);
  }

  const ring = new BigInt64Array(RING_CAP);
  let head = 0;
  let liveLen = 0;
  let rng = INITIAL_SEED;
  let rolling = 0n;

  for (let i = 0; i < frames; i++) {
    rng = nextRng(rng);
    const start = Number((rng >> 4n) & 7n) * 4;
    const sliceLen = Number((rng >> 10n) & 7n) + 4;
    const tag = ((rng >> 16n) ^ ((BigInt(i) * 73n) & MASK30)) & 255n;
    let payloadAcc = tag;
    for (let k = 0; k < sliceLen; k++) {
      payloadAcc = ((payloadAcc * 33n) + wire[start + k] + BigInt(k)) & MASK30;
    }

    let writeSlot = 0;
    let evicted = 0n;
    if (liveLen < RING_CAP) {
      writeSlot = (head + liveLen) & RING_MASK;
      liveLen += 1;
    } else {
      writeSlot = head;
      evicted = ring[head];
      head = (head + 1 === RING_CAP) ? 0 : (head + 1);
    }
    ring[writeSlot] = payloadAcc;
    rolling = ((rolling * 7n) + payloadAcc + (evicted * 3n) + BigInt(head) + BigInt(liveLen)) & MASK30;
  }

  let chk = mix60(0n, rolling);
  chk = mix60(chk, BigInt(head));
  chk = mix60(chk, BigInt(liveLen));
  for (let m = 0; m < liveLen; m++) {
    const slot = (head + m) & RING_MASK;
    chk = mix60(chk, ring[slot]);
  }
  return chk;
}

function executeVerified(frames, safeTuned) {
  const wire = new BigInt64Array(TOTAL_WIRE_LEN);
  for (let b = 0; b < TOTAL_WIRE_LEN; b++) {
    wire[b] = BigInt(((b * 37) + 19) & 255);
  }

  const ring = new BigInt64Array(RING_CAP);
  let head = 0;
  let liveLen = 0;
  let rng = INITIAL_SEED;
  let rolling = 0n;

  for (let i = 0; i < frames; i++) {
    rng = nextRng(rng);
    const start = Number((rng >> 4n) & 7n) * 4;
    const sliceLen = Number((rng >> 10n) & 7n) + 4;
    if (!contractWireRangeValid(TOTAL_WIRE_LEN, start, sliceLen)) {
      throw new Error("wire range contract violation");
    }
    const endIdx = start + sliceLen;
    if (!contractSliceLenConserved(start, endIdx, sliceLen)) {
      throw new Error("slice conservation violation");
    }

    const tag = ((rng >> 16n) ^ ((BigInt(i) * 73n) & MASK30)) & 255n;
    let payloadAcc = tag;
    for (let k = 0; k < sliceLen; k++) {
      payloadAcc = ((payloadAcc * 33n) + wire[start + k] + BigInt(k)) & MASK30;
    }

    const oldHead = head;
    const oldLen = liveLen;
    const nextHead = contractRingNextHead(oldHead, oldLen, RING_CAP);
    let writeSlot = 0;
    let evicted = 0n;
    let nextLen = RING_CAP;
    if (oldLen < RING_CAP) {
      writeSlot = (oldHead + oldLen) & RING_MASK;
      nextLen = oldLen + 1;
    } else {
      writeSlot = oldHead;
      evicted = ring[oldHead];
    }
    if (!safeTuned && !contractRingPost(oldHead, oldLen, nextHead, nextLen, RING_CAP)) {
      throw new Error("ring postcondition violation");
    }

    ring[writeSlot] = payloadAcc;
    head = nextHead;
    liveLen = nextLen;
    rolling = ((rolling * 7n) + payloadAcc + (evicted * 3n) + BigInt(head) + BigInt(liveLen)) & MASK30;
  }

  let chk = mix60(0n, rolling);
  chk = mix60(chk, BigInt(head));
  chk = mix60(chk, BigInt(liveLen));
  for (let m = 0; m < liveLen; m++) {
    const slot = (head + m) & RING_MASK;
    chk = mix60(chk, ring[slot]);
  }
  return chk;
}

function main() {
  const frames = process.argv.length >= 3 ? Number.parseInt(process.argv[2], 10) : DEFAULT_FRAMES;
  const safeTuned = process.argv.length >= 4 && process.argv[3] === "safe-tuned";
  if (!Number.isFinite(frames) || frames < 1) {
    process.exit(2);
  }

  if (
    contractWireRangeValid(64, 3, 8) ||
    contractWireRangeValid(64, -4, 8) ||
    contractWireRangeValid(64, 56, 12) ||
    contractSliceLenConserved(8, 20, 11) ||
    !contractWireRangeValid(64, 12, 16)
  ) {
    process.exit(3);
  }

  const t0 = process.hrtime.bigint();
  const chkBase = executeBaseline(frames);
  const baseNs = process.hrtime.bigint() - t0;

  const t1 = process.hrtime.bigint();
  const chkVer = executeVerified(frames, safeTuned);
  const verNs = process.hrtime.bigint() - t1;

  if (chkBase !== chkVer) {
    process.exit(4);
  }

  console.log(`METRICS {"baseline_kernel_ns":${baseNs},"verified_kernel_ns":${verNs},"frames":${frames}}`);
  console.log(chkVer.toString());
}

main();
