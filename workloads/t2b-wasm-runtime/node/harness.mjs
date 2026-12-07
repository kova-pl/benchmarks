#!/usr/bin/env node
// Universal T2-B Wasm32 harness: cold instantiation, warm execution, and
// exact checksum verification on macOS, Linux, and Windows.
import {readFileSync} from "node:fs"
import {performance} from "node:perf_hooks"
import {resolve} from "node:path"
import {pathToFileURL} from "node:url"

const BUFFER_BYTES = 1048576
const DEFAULT_PASSES = 16
const EXPECTED_CHECKSUM = 4534571369389734676n

function parseArgs(argv) {
  const options = {}
  for (let index = 0; index < argv.length; index++) {
    const token = argv[index]
    if (!token.startsWith("--")) throw new Error(`unexpected argument: ${token}`)
    const key = token.slice(2)
    const value = argv[index + 1]
    if (value === undefined || value.startsWith("--")) throw new Error(`missing value for --${key}`)
    options[key] = value
    index++
  }
  return options
}

function positiveInt(options, name, fallback) {
  const raw = options[name]
  if (raw === undefined) {
    if (fallback === undefined) throw new Error(`missing --${name}`)
    return fallback
  }
  const value = Number(raw)
  if (!Number.isSafeInteger(value) || value <= 0) throw new Error(`invalid --${name}: ${raw}`)
  return value
}

function nonNegativeInt(options, name, fallback) {
  const raw = options[name]
  if (raw === undefined) return fallback
  const value = Number(raw)
  if (!Number.isSafeInteger(value) || value < 0) throw new Error(`invalid --${name}: ${raw}`)
  return value
}

function exportValue(value) {
  if (typeof value === "bigint") return value.toString()
  if (typeof value === "number") return value
  throw new Error(`unsupported return type: ${typeof value}`)
}

function readModule(path) {
  const started = performance.now()
  const bytes = readFileSync(path)
  const readMs = performance.now() - started
  return {bytes, readMs}
}

function moduleInfo(module) {
  return {
    imports: WebAssembly.Module.imports(module).map(({module, name, kind}) => ({module, name, kind})),
    exports: WebAssembly.Module.exports(module).map(({name, kind}) => ({name, kind})),
  }
}

function resolveMemory(exports) {
  const memory = exports.memory
  if (!(memory instanceof WebAssembly.Memory)) throw new Error("module does not export linear memory")
  return memory
}

function bufferAddress(exports) {
  if (typeof exports.buffer_ptr !== "function") throw new Error("module does not export buffer_ptr")
  const value = exports.buffer_ptr()
  return {address: Number(value), pointer64: typeof value === "bigint"}
}

function fillLinearMemory(memory, address, length) {
  const view = new Uint8Array(memory.buffer, address, length)
  for (let i = 0; i < length; i++) {
    view[i] = ((i * 31 + 90) ^ (i >> 3) ^ (i >> 11)) & 0xff
  }
}

function callChecksum(exports, address, length, passes, pointer64) {
  if (typeof exports.compute !== "function") throw new Error("module does not export compute")
  const value = pointer64
    ? exports.compute(BigInt(address), BigInt(length), BigInt(passes))
    : exports.compute(address, length, passes)
  return typeof value === "bigint" ? value : BigInt(value)
}

function assertChecksum(actual, expected) {
  if (actual !== expected) {
    throw new Error(`checksum mismatch: got ${actual}, expected ${expected}`)
  }
}

async function wasmCold(options) {
  const path = resolve(options.module)
  const loaded = readModule(path)
  const compileStarted = performance.now()
  const module = await WebAssembly.compile(loaded.bytes)
  const compileMs = performance.now() - compileStarted
  const instantiateStarted = performance.now()
  const instance = await WebAssembly.instantiate(module)
  const instantiateMs = performance.now() - instantiateStarted
  const info = moduleInfo(module)
  if (info.imports.length !== 0) {
    throw new Error("benchmark modules must not import host functions")
  }

  const memory = resolveMemory(instance.exports)
  const {address, pointer64} = bufferAddress(instance.exports)
  const length = positiveInt(options, "bytes", BUFFER_BYTES)
  const passes = positiveInt(options, "passes", DEFAULT_PASSES)
  if (address + length > memory.buffer.byteLength) throw new Error("buffer exceeds linear memory")
  fillLinearMemory(memory, address, length)
  const checksum = callChecksum(instance.exports, address, length, passes, pointer64)
  const expected = EXPECTED_CHECKSUM
  assertChecksum(checksum, expected)

  return {
    mode: "cold",
    runtime: "node-v8",
    node: process.version,
    v8: process.versions.v8,
    raw_bytes: loaded.bytes.length,
    read_ms: loaded.readMs,
    compile_ms: compileMs,
    instantiate_ms: instantiateMs,
    total_ms: loaded.readMs + compileMs + instantiateMs,
    buffer_address: address,
    buffer_bytes: length,
    passes,
    checksum: exportValue(checksum),
    imports: info.imports,
    exports: info.exports,
  }
}

function timedRounds(call, rounds, warmup) {
  for (let index = 0; index < warmup; index++) call()
  const samples = []
  for (let index = 0; index < rounds; index++) {
    const started = performance.now()
    const checksum = call()
    samples.push({execution_ms: performance.now() - started, checksum: exportValue(checksum)})
  }
  return samples
}

async function wasmRun(options) {
  const path = resolve(options.module)
  const loaded = readModule(path)
  const module = await WebAssembly.compile(loaded.bytes)
  const info = moduleInfo(module)
  if (info.imports.length !== 0) throw new Error("benchmark modules must not import host functions")
  const instance = await WebAssembly.instantiate(module)
  const memory = resolveMemory(instance.exports)
  const {address, pointer64} = bufferAddress(instance.exports)
  const length = positiveInt(options, "bytes", BUFFER_BYTES)
  const passes = positiveInt(options, "passes", DEFAULT_PASSES)
  const rounds = positiveInt(options, "rounds", 5)
  const warmup = nonNegativeInt(options, "warmup", 2)
  if (address + length > memory.buffer.byteLength) throw new Error("buffer exceeds linear memory")
  fillLinearMemory(memory, address, length)

  const call = () => callChecksum(instance.exports, address, length, passes, pointer64)
  const samples = timedRounds(call, rounds, warmup)
  const first = BigInt(samples[0].checksum)
  assertChecksum(first, EXPECTED_CHECKSUM)
  for (const sample of samples) assertChecksum(BigInt(sample.checksum), EXPECTED_CHECKSUM)

  const executionMs = samples.map(sample => sample.execution_ms)
  const medianMs = median(executionMs)
  return {
    mode: "warm-run",
    runtime: "node-v8",
    node: process.version,
    v8: process.versions.v8,
    raw_bytes: loaded.bytes.length,
    buffer_address: address,
    buffer_bytes: length,
    passes,
    rounds,
    warmup,
    execution_ms: metric(executionMs),
    median_execution_ms: medianMs,
    megabyte_passes_per_second: (length * passes / 1048576) / (medianMs / 1000.0),
    checksum: exportValue(first),
    samples,
  }
}

async function jsBaseline(options) {
  const path = resolve(options.module)
  const imported = await import(pathToFileURL(path).href)
  const length = positiveInt(options, "bytes", BUFFER_BYTES)
  const passes = positiveInt(options, "passes", DEFAULT_PASSES)
  const rounds = positiveInt(options, "rounds", 5)
  const warmup = nonNegativeInt(options, "warmup", 2)
  if (typeof imported.compute !== "function") throw new Error("JS baseline does not export compute")
  const fill = imported.fill
  const compute = imported.compute
  if (typeof fill !== "function") throw new Error("JS baseline does not export fill")

  const buffer = new Uint8Array(length)
  fill(buffer)
  const call = () => BigInt(compute(buffer, passes))
  const samples = timedRounds(call, rounds, warmup)
  for (const sample of samples) assertChecksum(BigInt(sample.checksum), EXPECTED_CHECKSUM)

  const executionMs = samples.map(sample => sample.execution_ms)
  return {
    mode: "native-run",
    runtime: "node-v8",
    node: process.version,
    v8: process.versions.v8,
    raw_bytes: 0,
    buffer_bytes: length,
    passes,
    rounds,
    warmup,
    execution_ms: metric(executionMs),
    median_execution_ms: median(executionMs),
    megabyte_passes_per_second: (length * passes / 1048576) / (median(executionMs) / 1000.0),
    checksum: exportValue(BigInt(samples[0].checksum)),
    samples,
  }
}

function metric(values) {
  if (!values.length) throw new Error("metric requires samples")
  return {
    median: median(values),
    min: Math.min(...values),
    max: Math.max(...values),
    samples: values,
  }
}

function median(values) {
  const sorted = [...values].sort((a, b) => a - b)
  const middle = Math.floor(sorted.length / 2)
  return sorted.length % 2 ? sorted[middle] : (sorted[middle - 1] + sorted[middle]) / 2
}

async function main() {
  const options = parseArgs(process.argv.slice(2))
  let result
  if (options.mode === "cold") result = await wasmCold(options)
  else if (options.mode === "warm-run") result = await wasmRun(options)
  else if (options.mode === "js-baseline") result = await jsBaseline(options)
  else throw new Error(`unknown --mode: ${options.mode}`)
  process.stdout.write(`${JSON.stringify(result)}\n`)
}

main().catch(error => {
  process.stderr.write(`${error.stack || error.message}\n`)
  process.exitCode = 1
})
