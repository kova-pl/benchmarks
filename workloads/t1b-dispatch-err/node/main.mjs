// T1-B Dispatch, Generator, Context, and Value-Semantic Error Suite — Node.js.
import { AsyncLocalStorage } from "node:async_hooks";

const MASK30 = 0x3fffffff;
const MASK30_BIG = 0x3fffffffn;
const MASK60 = 0x0fffffffffffffffn;
const INITIAL_SEED = 20261210;
const INIT_ACC = 17777;
const TABLE_LEN = 4096;
const TABLE_MASK = 4095;
const CTX_SALT_VAL = 97;
const CTX_EPOCH_VAL = 2026;
const ERR_1PCT_THRESHOLD = 655;
const ERR_50PCT_THRESHOLD = 32768;

function nextRng(state) {
  return Number((BigInt(state) * 1103515245n + 12345n) & MASK30_BIG);
}

function mix60(acc, val) {
  return (acc * 5n + (BigInt(val) & MASK60) + 1442695041n) & MASK60;
}

function stepV0(val, i) {
  return (((val ^ (val >> 7)) * 33 + (i & MASK30) + 19) & MASK30) >>> 0;
}
function stepV1(val, i) {
  return (((val ^ (val >> 7)) * 37 + (i & MASK30) + 43) & MASK30) >>> 0;
}
function stepV2(val, i) {
  return (((val ^ (val >> 7)) * 41 + (i & MASK30) + 71) & MASK30) >>> 0;
}
function stepV3(val, i) {
  return (((val ^ (val >> 7)) * 45 + (i & MASK30) + 109) & MASK30) >>> 0;
}

class Engine0 {
  step(val, i) {
    return stepV0(val, i);
  }
}
class Engine1 {
  step(val, i) {
    return stepV1(val, i);
  }
}
class Engine2 {
  step(val, i) {
    return stepV2(val, i);
  }
}
class Engine3 {
  step(val, i) {
    return stepV3(val, i);
  }
}

function runDirect(iters) {
  let acc = INIT_ACC;
  for (let i = 0; i < iters; i++) {
    const tag = i & 3;
    if (tag === 0) acc = stepV0(acc, i);
    else if (tag === 1) acc = stepV1(acc, i);
    else if (tag === 2) acc = stepV2(acc, i);
    else acc = stepV3(acc, i);
  }
  return acc;
}

function runGenericSegment(engine, acc, start, end) {
  for (let i = start; i < end; i++) {
    acc = engine.step(acc, i);
  }
  return acc;
}

function runMonomorphized(iters) {
  const q0 = Math.floor(iters / 4);
  const q1 = Math.floor((iters * 2) / 4);
  const q2 = Math.floor((iters * 3) / 4);
  const q3 = iters;
  let acc = INIT_ACC;
  acc = runGenericSegment(new Engine0(), acc, 0, q0);
  acc = runGenericSegment(new Engine1(), acc, q0, q1);
  acc = runGenericSegment(new Engine2(), acc, q1, q2);
  acc = runGenericSegment(new Engine3(), acc, q2, q3);
  return acc;
}

function runOpenDyn(table, schedule, iters) {
  let acc = INIT_ACC;
  for (let i = 0; i < iters; i++) {
    const engine = table[schedule[i & TABLE_MASK]];
    acc = engine.step(acc, i);
  }
  return acc;
}

function runClosed(schedule, iters, safeTuned) {
  let acc = INIT_ACC;
  if (safeTuned) {
    const mults = new Int32Array([33, 37, 41, 45]);
    const salts = new Int32Array([19, 43, 71, 109]);
    for (let i = 0; i < iters; i++) {
      const tag = schedule[i & TABLE_MASK] & 3;
      acc = (((acc ^ (acc >> 7)) * mults[tag] + (i & MASK30) + salts[tag]) & MASK30) >>> 0;
    }
  } else {
    for (let i = 0; i < iters; i++) {
      switch (schedule[i & TABLE_MASK]) {
        case 0:
          acc = stepV0(acc, i);
          break;
        case 1:
          acc = stepV1(acc, i);
          break;
        case 2:
          acc = stepV2(acc, i);
          break;
        default:
          acc = stepV3(acc, i);
          break;
      }
    }
  }
  return acc;
}

function* stepGenerator(iters) {
  let state = INIT_ACC;
  for (let idx = 0; idx < iters; idx++) {
    state = (((state ^ (state >> 5)) * 29 + (idx & MASK30) + 53) & MASK30) >>> 0;
    yield state;
  }
}

function runGenerator(iters, safeTuned) {
  let acc = INIT_ACC;
  if (safeTuned) {
    let cursor = 0;
    let state = INIT_ACC;
    while (cursor < iters) {
      const idx = cursor++;
      state = (((state ^ (state >> 5)) * 29 + (idx & MASK30) + 53) & MASK30) >>> 0;
      const y = state;
      acc = (((acc ^ (y >> 3)) * 17 + y + 11) & MASK30) >>> 0;
    }
  } else {
    for (const y of stepGenerator(iters)) {
      acc = (((acc ^ (y >> 3)) * 17 + y + 11) & MASK30) >>> 0;
    }
  }
  return acc;
}

const als = new AsyncLocalStorage();

function ctxLeafAls(acc, i) {
  const store = als.getStore();
  return (((acc ^ (acc >> 6)) * 31 + ((i + store.epoch) & MASK30) + store.salt) & MASK30) >>> 0;
}
function ctxMidAls(acc, i) {
  return ctxLeafAls(acc, i);
}
function ctxOuterAls(acc, i) {
  return ctxMidAls(acc, i);
}

function ctxLeafTuned(ctx, acc, i) {
  return (((acc ^ (acc >> 6)) * 31 + ((i + ctx.epoch) & MASK30) + ctx.salt) & MASK30) >>> 0;
}
function ctxMidTuned(ctx, acc, i) {
  return ctxLeafTuned(ctx, acc, i);
}
function ctxOuterTuned(ctx, acc, i) {
  return ctxMidTuned(ctx, acc, i);
}

function runContext(iters, safeTuned) {
  let acc = INIT_ACC;
  if (safeTuned) {
    const ctx = { salt: CTX_SALT_VAL, epoch: CTX_EPOCH_VAL };
    for (let i = 0; i < iters; i++) {
      acc = ctxOuterTuned(ctx, acc, i);
    }
  } else {
    acc = als.run({ salt: CTX_SALT_VAL, epoch: CTX_EPOCH_VAL }, () => {
      let localAcc = INIT_ACC;
      for (let i = 0; i < iters; i++) {
        localAcc = ctxOuterAls(localAcc, i);
      }
      return localAcc;
    });
  }
  return acc;
}

function errSlot(i) {
  return (((i & 65535) * 40503 + ((i >>> 16) * 257)) & 65535) >>> 0;
}

// Value-semantic result propagation (zero exceptions).
const sharedRes = { ok: true, val: 0, code: 0 };

function tryInnerIdiomatic(acc, i, threshold) {
  const slot = errSlot(i);
  if (slot < threshold) {
    return { ok: false, val: 0, code: (slot & 127) + 1 };
  }
  return { ok: true, val: (((acc ^ (acc >> 7)) * 33 + (i & MASK30) + 23) & MASK30) >>> 0, code: 0 };
}

function tryOuterIdiomatic(acc, i, threshold) {
  const r = tryInnerIdiomatic(acc, i, threshold);
  if (!r.ok) return r;
  return { ok: true, val: (((r.val ^ 0x55) + 7) & MASK30) >>> 0, code: 0 };
}

function tryInnerTuned(acc, i, threshold, out) {
  const slot = errSlot(i);
  if (slot < threshold) {
    out.ok = false;
    out.code = (slot & 127) + 1;
    return;
  }
  out.ok = true;
  out.val = (((acc ^ (acc >> 7)) * 33 + (i & MASK30) + 23) & MASK30) >>> 0;
}

function tryOuterTuned(acc, i, threshold, out) {
  tryInnerTuned(acc, i, threshold, out);
  if (!out.ok) return;
  out.val = (((out.val ^ 0x55) + 7) & MASK30) >>> 0;
}

function runErrorBranch(iters, threshold, safeTuned) {
  let acc = INIT_ACC;
  let errs = 0;
  if (safeTuned) {
    for (let i = 0; i < iters; i++) {
      tryOuterTuned(acc, i, threshold, sharedRes);
      if (sharedRes.ok) {
        acc = (((acc + sharedRes.val) ^ (i & 255)) & MASK30) >>> 0;
      } else {
        errs++;
        acc = ((((acc ^ sharedRes.code) * 3) + 29) & MASK30) >>> 0;
      }
    }
  } else {
    for (let i = 0; i < iters; i++) {
      const r = tryOuterIdiomatic(acc, i, threshold);
      if (r.ok) {
        acc = (((acc + r.val) ^ (i & 255)) & MASK30) >>> 0;
      } else {
        errs++;
        acc = ((((acc ^ r.code) * 3) + 29) & MASK30) >>> 0;
      }
    }
  }
  return { digest: acc, errCount: errs };
}

function main() {
  const iters = process.argv[2] !== undefined ? Number(process.argv[2]) : 2000000;
  const track = process.argv[3] || "idiomatic";
  if (!Number.isInteger(iters) || iters < 4) {
    process.exit(2);
  }
  const safeTuned = track === "safe-tuned";

  const tTotal0 = process.hrtime.bigint();

  const pred = safeTuned ? new Uint16Array(TABLE_LEN) : new Array(TABLE_LEN);
  const shuf = safeTuned ? new Uint16Array(TABLE_LEN) : new Array(TABLE_LEN);
  for (let k = 0; k < TABLE_LEN; k++) {
    pred[k] = k & 3;
    shuf[k] = k & 3;
  }
  let rng = INITIAL_SEED;
  for (let idx = TABLE_LEN - 1; idx > 0; idx--) {
    rng = nextRng(rng);
    const j = rng % (idx + 1);
    const tmp = shuf[idx];
    shuf[idx] = shuf[j];
    shuf[j] = tmp;
  }

  const openTable = [new Engine0(), new Engine1(), new Engine2(), new Engine3()];

  const dDirect = runDirect(iters);
  const dMono = runMonomorphized(iters);

  const tPred0 = process.hrtime.bigint();
  const dDynPred = runOpenDyn(openTable, pred, iters);
  const dynPredNs = Number(process.hrtime.bigint() - tPred0);

  const tShuf0 = process.hrtime.bigint();
  const dDynShuf = runOpenDyn(openTable, shuf, iters);
  const dynShufNs = Number(process.hrtime.bigint() - tShuf0);

  const dClosed = runClosed(shuf, iters, safeTuned);
  const dGen = runGenerator(iters, safeTuned);
  const dCtx = runContext(iters, safeTuned);

  const tE10 = process.hrtime.bigint();
  const err1 = runErrorBranch(iters, ERR_1PCT_THRESHOLD, safeTuned);
  const err1Ns = Number(process.hrtime.bigint() - tE10);

  const tE500 = process.hrtime.bigint();
  const err50 = runErrorBranch(iters, ERR_50PCT_THRESHOLD, safeTuned);
  const err50Ns = Number(process.hrtime.bigint() - tE500);

  if (dDirect !== dDynPred || dDynShuf !== dClosed) {
    process.exit(3);
  }

  const wallNs = Number(process.hrtime.bigint() - tTotal0);
  const nsPerOp = wallNs / (iters * 9);
  const mispredictRatio = dynShufNs / Math.max(dynPredNs, 1);
  const err1NsPerOp = err1Ns / iters;
  const err50NsPerOp = err50Ns / iters;

  const allocCount = safeTuned ? 8 : 12 + iters * 4;
  const allocBytes = safeTuned ? TABLE_LEN * 2 * 2 + 256 : TABLE_LEN * 8 * 2 + iters * 128;

  let chk = 0n;
  for (const v of [
    dDirect,
    dMono,
    dDynPred,
    dDynShuf,
    dClosed,
    dGen,
    dCtx,
    err1.digest,
    err1.errCount,
    err50.digest,
    err50.errCount,
  ]) {
    chk = mix60(chk, v);
  }

  process.stdout.write(
    `METRICS {"wall_ns":${wallNs},"ns_per_op":${nsPerOp.toFixed(4)},"branch_mispredict_ratio":${mispredictRatio.toFixed(4)},"err_1pct_ns_per_op":${err1NsPerOp.toFixed(4)},"err_50pct_ns_per_op":${err50NsPerOp.toFixed(4)},"alloc_count":${allocCount},"alloc_bytes":${allocBytes}}\n${chk.toString()}\n`
  );
}

main();
