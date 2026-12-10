#!/usr/bin/env node
// T3 C250K High-Density Idle Connection & Topic Pub/Sub Fan-Out Server — Node.js event loop.

import fs from "node:fs";
import net from "node:net";
import path from "node:path";

const MASK30 = 1073741823n;

let host = "127.0.0.1";
let port = 0;
let portDir = "";

const argv = process.argv.slice(2);
for (let i = 0; i < argv.length; i++) {
  if (argv[i] === "--host" && i + 1 < argv.length) host = argv[++i];
  else if (argv[i] === "--port" && i + 1 < argv.length) port = parseInt(argv[++i], 10);
  else if (argv[i] === "--port-dir" && i + 1 < argv.length) portDir = argv[++i];
}

const topics = [new Set(), new Set(), new Set(), new Set()];
const allSockets = new Set();

const server = net.createServer((sock) => {
  sock.setNoDelay(true);
  allSockets.add(sock);
  let subscribedTopic = -1;
  let rem = "";

  sock.on("data", (chunk) => {
    rem += chunk.toString("utf8");
    let nl;
    while ((nl = rem.indexOf("\n")) !== -1) {
      const line = rem.slice(0, nl).trim();
      rem = rem.slice(nl + 1);
      if (!line) continue;

      if (line.startsWith("IDLE ")) {
        sock.write(`OK IDLE ${line.slice(5)}\n`);
      } else if (line.startsWith("PING ")) {
        const seed = BigInt(parseInt(line.slice(5).trim(), 10) || 0);
        const dg = ((seed * 257n) + 13n) & MASK30;
        sock.write(`PONG ${dg}\n`);
      } else if (line.startsWith("SUB ")) {
        const t = (parseInt(line.slice(4).trim(), 10) || 0) & 3;
        subscribedTopic = t;
        topics[t].add(sock);
        sock.write(`OK SUB ${t}\n`);
      } else if (line.startsWith("PUB ")) {
        const parts = line.slice(4).trim().split(/\s+/);
        if (parts.length !== 3) continue;
        const t = (parseInt(parts[0], 10) || 0) & 3;
        const seq = BigInt(parseInt(parts[1], 10) || 0);
        const seed = BigInt(parseInt(parts[2], 10) || 0);
        const dg = ((BigInt(t) * 131071n) + (seq * 40503n) + ((seed * 6789n) & MASK30) + 29n) & MASK30;
        const frame = `MSG ${t} ${seq} ${dg}\n`;
        for (const sub of topics[t]) {
          sub.write(frame);
        }
        sock.write(`ACK ${seq} ${dg}\n`);
      } else if (line === "SHUTDOWN") {
        sock.end("BYE\n", () => {
          server.close(() => process.exit(0));
          for (const s of allSockets) s.destroy();
        });
        return;
      }
    }
  });

  sock.on("close", () => {
    allSockets.delete(sock);
    if (subscribedTopic >= 0) topics[subscribedTopic].delete(sock);
  });
  sock.on("error", () => {});
});

server.listen(port, host, () => {
  const actualPort = server.address().port;
  if (portDir) {
    fs.mkdirSync(portDir, { recursive: true });
    fs.writeFileSync(path.join(portDir, "ready.port"), `${actualPort}\n`);
  }
  console.log(`READY ${actualPort}`);
});
