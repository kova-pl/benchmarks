#!/usr/bin/env node
// T1-C JSON/text workload — Node.js implementation.
//
// Generates 10,000 deterministic NDJSON records, parses and filters them over
// several rounds, then projects the matched records into a canonical NDJSON
// stream and hashes it with FNV-1a 64.

const DEFAULT_RECORDS = 10000;
const DEFAULT_ROUNDS = 5;
const FNV_OFFSET = 0xcbf29ce484222325n;
const FNV_PRIME = 0x100000001b3n;
const MASK64 = (1n << 64n) - 1n;

const REGIONS = ["us-east-1", "us-west-2", "eu-central-1", "ap-southeast-1"];

function argValue(name, fallback) {
  const index = process.argv.indexOf(name);
  if (index < 0 || index + 1 >= process.argv.length) {
    return fallback;
  }
  const value = Number.parseInt(process.argv[index + 1], 10);
  if (!Number.isInteger(value) || value < 0) {
    throw new Error(`${name} must be a non-negative integer`);
  }
  return value;
}

function buildRecord(id) {
  const region = REGIONS[id % REGIONS.length];
  const amount = (((id * 48271) ^ (id << 7) ^ 0x5a5a) % 9000) + 100;
  const active = id % 5 !== 0;
  const status = active ? "ok" : "skip";
  const message = `row ${id}: said "quoted" and used \\ path C:\\tmp\\${id}\n\tstatus=${status}`;
  return {
    id,
    tenant: `tenant-${id % 97}`,
    region,
    amount,
    active,
    tags: [`tag-${(id * 3) % 17}`, `team-${id % 11}`, region],
    checks: [
      { name: "schema", ok: id % 7 !== 0 },
      { name: "policy", ok: id % 13 !== 0 },
    ],
    message,
  };
}

function recordLine(record) {
  return JSON.stringify({
    id: record.id,
    tenant: record.tenant,
    region: record.region,
    amount: record.amount,
    active: record.active,
    tags: record.tags,
    checks: record.checks,
    message: record.message,
  });
}

function buildPayload(records) {
  const lines = new Array(records);
  for (let id = 0; id < records; id += 1) {
    lines[id] = recordLine(buildRecord(id));
  }
  const text = lines.join("\n") + (lines.length > 0 ? "\n" : "");
  return { text, lines };
}

function includeRecord(record) {
  return record.active && record.amount >= 600;
}

function projectRecord(record) {
  const checksOk = record.checks.reduce((count, check) => count + (check.ok ? 1 : 0), 0);
  return {
    id: record.id,
    tenant: record.tenant,
    region: record.region,
    amount: record.amount,
    score: Math.floor(record.amount / 100) + record.tags.length * 3 + checksOk * 7,
    tags: record.tags,
    checks_ok: checksOk,
    message: record.message,
  };
}

function mixText(state, text) {
  for (let index = 0; index < text.length; index += 1) {
    state ^= BigInt(text.charCodeAt(index));
    state = (state * FNV_PRIME) & MASK64;
  }
  return state;
}

function run(records, rounds) {
  const payload = buildPayload(records);
  let checksum = FNV_OFFSET;
  let matched = 0;
  let outputBytes = 0;
  const parsedLines = new Array(payload.lines.length);

  const started = performance.now();
  for (let round = 0; round < rounds; round += 1) {
    for (let index = 0; index < parsedLines.length; index += 1) {
      const record = JSON.parse(payload.lines[index]);
      parsedLines[index] = record;
      if (!includeRecord(record)) {
        continue;
      }
      const projected = JSON.stringify(projectRecord(record));
      checksum = mixText(checksum, projected);
      checksum = mixText(checksum, "\n");
      outputBytes += Buffer.byteLength(projected, "utf8") + 1;
      matched += 1;
    }
  }
  const wallNs = BigInt(Math.round((performance.now() - started) * 1_000_000));

  return {
    checksum,
    inputBytes: Buffer.byteLength(payload.text, "utf8"),
    matched,
    outputBytes,
    wallNs,
  };
}

function main() {
  const records = argValue("--records", DEFAULT_RECORDS);
  const rounds = argValue("--rounds", DEFAULT_ROUNDS);
  if (records < 1) throw new Error("--records must be >= 1");
  if (rounds < 1) throw new Error("--rounds must be >= 1");

  const result = run(records, rounds);
  const secs = Number(result.wallNs) / 1_000_000_000;
  const metrics = {
    wall_ns: result.wallNs.toString(),
    records: records,
    rounds: rounds,
    matched: result.matched,
    input_bytes: result.inputBytes,
    output_bytes: result.outputBytes,
    records_per_sec: result.matched / secs,
    mi_b_per_sec: result.inputBytes / (1024 * 1024) / secs,
  };
  console.log(`METRICS ${JSON.stringify(metrics)}`);
  console.log(result.checksum.toString());
}

main();
