#!/usr/bin/env node
// T3 HTTP/1.1 + H2-Frame Gateway with Bearer HMAC Auth, OTLP JSON Transform, and I-2 Observability Toggle — Node.js.

import fs from "node:fs";
import http from "node:http";
import path from "node:path";

const MASK30 = (1 << 30) - 1;
const HMAC_SECRET = Buffer.from("kova-gw-hmac-key-2026", "utf8");
const VALID_TOKEN = Buffer.from("kova-gw-v1-prod-token-9f8e7d6c", "utf8");

function keyedHmacFnv32(secret, msgBuf) {
  const keyBlk = new Uint8Array(64);
  keyBlk.set(secret.subarray(0, Math.min(64, secret.length)), 0);

  let ih = 0x811c9dc5;
  for (let i = 0; i < 64; i++) ih = Math.imul(ih ^ (keyBlk[i] ^ 0x36), 0x01000193) >>> 0;
  for (let i = 0; i < msgBuf.length; i++) ih = Math.imul(ih ^ msgBuf[i], 0x01000193) >>> 0;

  let oh = 0x811c9dc5;
  for (let i = 0; i < 64; i++) oh = Math.imul(oh ^ (keyBlk[i] ^ 0x5c), 0x01000193) >>> 0;
  for (let p = 0; p < 4; p++) {
    oh = Math.imul(oh ^ ((ih >>> (8 * p)) & 0xff), 0x01000193) >>> 0;
  }
  return oh >>> 0;
}

const EXPECTED_MAC = keyedHmacFnv32(HMAC_SECRET, VALID_TOKEN);

let host = "127.0.0.1";
let port = 0;
let obsMode = process.env.BENCH_T3_OBS_MODE || "off";
let portDir = "";

const argv = process.argv.slice(2);
for (let i = 0; i < argv.length; i++) {
  if (argv[i] === "--host" && i + 1 < argv.length) host = argv[++i];
  else if (argv[i] === "--port" && i + 1 < argv.length) port = parseInt(argv[++i], 10);
  else if (argv[i] === "--obs" && i + 1 < argv.length) obsMode = argv[++i];
  else if (argv[i] === "--port-dir" && i + 1 < argv.length) portDir = argv[++i];
}

const obsEnabled = obsMode === "prod-standard";
let spansRecorded = 0;
const obsRing = new Array(1024).fill("");

function handleOtlp(rawBody) {
  let obj;
  try {
    obj = JSON.parse(rawBody);
  } catch {
    return [400, '{"error":"bad json"}'];
  }
  if (typeof obj.service !== "string" || typeof obj.duration_us !== "number" || typeof obj.attrs !== "number") {
    return [400, '{"error":"missing fields"}'];
  }
  if (obj.duration_us < 0 || obj.attrs < 0) {
    return [400, '{"error":"negative"}'];
  }
  const digest = ((obj.duration_us * 40503) + (obj.attrs * 97) + (Buffer.byteLength(obj.service) * 31) + 19) & MASK30;
  const shard = digest & 15;
  return [200, `{"accepted":true,"route":"otlp","shard":${shard},"digest":${digest}}`];
}

function handleH2Frame(rawBody) {
  const clean = rawBody.trim();
  if (clean.length < 18 || (clean.length & 1) !== 0 || !/^[0-9a-fA-F]+$/.test(clean)) {
    return [400, '{"error":"bad hex"}'];
  }
  const buf = Buffer.from(clean, "hex");
  const len24 = (buf[0] << 16) | (buf[1] << 8) | buf[2];
  const ftype = buf[3];
  const streamId = ((buf[5] & 0x7f) * 16777216) + (buf[6] << 16) + (buf[7] << 8) + buf[8];
  if ((ftype !== 0 && ftype !== 1) || streamId <= 0 || (streamId & 1) === 0 || 9 + len24 !== buf.length) {
    return [400, '{"error":"invalid h2 envelope"}'];
  }
  let pxor = 0;
  for (let i = 9; i < buf.length; i++) {
    pxor = ((pxor * 3) ^ buf[i]) & 0xffff;
  }
  const digest = Number(((BigInt(streamId) * 6789n) + (BigInt(len24) * 257n) + (BigInt(ftype) * 53n) + (BigInt(pxor) * 17n)) & BigInt(MASK30));
  return [200, `{"accepted":true,"route":"h2","stream":${streamId},"digest":${digest}}`];
}

const sockets = new Set();
const server = http.createServer((req, res) => {
  if (req.method === "GET" && req.url === "/healthz") {
    res.writeHead(200, { "Content-Type": "application/json" });
    res.end(`{"ok":true,"obs":"${obsMode}"}`);
    return;
  }
  if (req.method === "GET" && req.url === "/obs/stats") {
    res.writeHead(200, { "Content-Type": "application/json" });
    res.end(`{"obs":"${obsMode}","spans":${spansRecorded}}`);
    return;
  }
  if (req.method === "POST" && req.url === "/admin/shutdown") {
    res.writeHead(200, { "Content-Type": "application/json", Connection: "close" });
    res.end('{"shutdown":true}', () => {
      server.close(() => process.exit(0));
      for (const s of sockets) s.destroy();
    });
    return;
  }

  const chunks = [];
  req.on("data", (c) => chunks.push(c));
  req.on("end", () => {
    const t0 = obsEnabled ? process.hrtime.bigint() : 0n;
    const auth = req.headers["authorization"] || "";
    let authed = false;
    if (auth.startsWith("Bearer ")) {
      const tokBuf = Buffer.from(auth.slice(7).trim(), "utf8");
      authed = keyedHmacFnv32(HMAC_SECRET, tokBuf) === EXPECTED_MAC;
    }

    let status = 404;
    let bodyOut = '{"error":"not found"}';
    const rawBody = Buffer.concat(chunks).toString("utf8");
    if (!authed) {
      status = 401;
      bodyOut = '{"error":"unauthorized"}';
    } else if (req.method === "POST" && req.url === "/v1/otlp/traces") {
      [status, bodyOut] = handleOtlp(rawBody);
    } else if (req.method === "POST" && req.url === "/v1/h2-frame") {
      [status, bodyOut] = handleH2Frame(rawBody);
    }

    if (obsEnabled) {
      const elapsed = Number(process.hrtime.bigint() - t0);
      spansRecorded += 1;
      obsRing[spansRecorded & 1023] = JSON.stringify({
        level: "info",
        msg: "gw_request",
        route: req.url,
        status,
        latency_ns: elapsed,
        seq: spansRecorded,
      });
    }

    res.writeHead(status, {
      "Content-Type": "application/json",
      "Content-Length": Buffer.byteLength(bodyOut),
    });
    res.end(bodyOut);
  });
});

server.on("connection", (sock) => {
  sock.setNoDelay(true);
  sockets.add(sock);
  sock.on("close", () => sockets.delete(sock));
});

server.listen(port, host, () => {
  const actualPort = server.address().port;
  if (portDir) {
    fs.mkdirSync(portDir, { recursive: true });
    fs.writeFileSync(path.join(portDir, "ready.port"), `${actualPort}\n`);
  }
  console.log(`READY ${actualPort}`);
});
