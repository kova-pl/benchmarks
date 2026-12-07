#!/usr/bin/env python3
"""Deterministic 64-bit checksum oracle for the T1-B compute and hashing suite."""

from __future__ import annotations

import argparse
import hashlib
import json
import random
import time
from dataclasses import dataclass
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

MASK64 = (1 << 64) - 1

SEED = 0x9E3779B97F4A7C15
NUMERIC_ROUNDS_SMALL = 20_000
NUMERIC_ROUNDS_DEFAULT = 1_000_000
SORT_KEYS_SMALL = 20_000
SORT_KEYS_DEFAULT = 200_000
HASH_BYTES_SMALL = 1 << 20
HASH_BYTES_DEFAULT = 8 << 20
VM_OPS_SMALL = 100_000
VM_OPS_DEFAULT = 1_000_000

SHA256_IV = (
    0x6A09E667,
    0xBB67AE85,
    0x3C6EF372,
    0xA54FF53A,
    0x510E527F,
    0x9B05688C,
    0x1F83D9AB,
    0x5BE0CD19,
)
SHA256_K = (
    0x428A2F98, 0x71374491, 0xB5C0FBCF, 0xE9B5DBA5,
    0x3956C25B, 0x59F111F1, 0x923F82A4, 0xAB1C5ED5,
    0xD807AA98, 0x12835B01, 0x243185BE, 0x550C7DC3,
    0x72BE5D74, 0x80DEB1FE, 0x9BDC06A7, 0xC19BF174,
    0xE49B69C1, 0xEFBE4786, 0x0FC19DC6, 0x240CA1CC,
    0x2DE92C6F, 0x4A7484AA, 0x5CB0A9DC, 0x76F988DA,
    0x983E5152, 0xA831C66D, 0xB00327C8, 0xBF597FC7,
    0xC6E00BF3, 0xD5A79147, 0x06CA6351, 0x14292967,
    0x27B70A85, 0x2E1B2138, 0x4D2C6DFC, 0x53380D13,
    0x650A7354, 0x766A0ABB, 0x81C2C92E, 0x92722C85,
    0xA2BFE8A1, 0xA81A664B, 0xC24B8B70, 0xC76C51A3,
    0xD192E819, 0xD6990624, 0xF40E3585, 0x106AA070,
    0x19A4C116, 0x1E376C08, 0x2748774C, 0x34B0BCB5,
    0x391C0CB3, 0x4ED8AA4A, 0x5B9CCA4F, 0x682E6FF3,
    0x748F82EE, 0x78A5636F, 0x84C87814, 0x8CC70208,
    0x90BEFFFA, 0xA4506CEB, 0xBEF9A3F7, 0xC67178F2,
)


def signed64(value: int) -> int:
    value &= MASK64
    return value - (1 << 64) if value >> 63 else value


def mix64(value: int) -> int:
    value &= MASK64
    value ^= value >> 30
    value = (value * 0xBF58476D1CE4E5B9) & MASK64
    value ^= value >> 27
    value = (value * 0x94D049BB133111EB) & MASK64
    return (value ^ (value >> 31)) & MASK64


def rotl64(value: int, bits: int) -> int:
    bits &= 63
    value &= MASK64
    if bits == 0:
        return value
    return ((value << bits) | (value >> (64 - bits))) & MASK64


def rotr32(value: int, bits: int) -> int:
    bits &= 31
    value &= 0xFFFFFFFF
    if bits == 0:
        return value
    return ((value >> bits) | (value << (32 - bits))) & 0xFFFFFFFF


def xorshift64star(state: int) -> int:
    value = state & MASK64
    value ^= (value << 13) & MASK64
    value ^= value >> 7
    value ^= (value << 17) & MASK64
    return (value * 0x2545F4914F6CDD1D) & MASK64


@dataclass(frozen=True)
class Scale:
    name: str
    numeric_rounds: int
    sort_keys: int
    hash_bytes: int
    vm_ops: int


SCALES: Dict[str, Scale] = {
    "small": Scale("small", NUMERIC_ROUNDS_SMALL, SORT_KEYS_SMALL, HASH_BYTES_SMALL, VM_OPS_SMALL),
    "default": Scale(
        "default",
        NUMERIC_ROUNDS_DEFAULT,
        SORT_KEYS_DEFAULT,
        HASH_BYTES_DEFAULT,
        VM_OPS_DEFAULT,
    ),
}


def compute_numeric(rounds: int) -> int:
    matrix_a = [0] * 64
    matrix_b = [0] * 64
    for i in range(64):
        matrix_a[i] = mix64(SEED ^ ((i * 0xA24BAED4963EE407) & MASK64))
        matrix_b[i] = mix64(SEED ^ 0x9FB21C651E98DF25 ^ ((i * 0xC2B2AE3D27D4EB4F) & MASK64))

    state = SEED ^ 0x243F6A8885A308D3
    fnv = 0xCBF29CE484222325
    sip = 0x736F6D6570736575
    dot_acc = 0

    for _ in range(rounds):
        state = xorshift64star(state)
        fnv = ((fnv ^ state) * 0x100000001B3) & MASK64
        sip = rotl64(sip ^ state ^ rotl64(state, 17), 13)
        sip = (sip * 0x9E3779B97F4A7C15) & MASK64

        row = (state >> 32) & 7
        col = (state >> 40) & 7
        dot = 0
        for k in range(8):
            dot = (dot + matrix_a[row * 8 + k] * matrix_b[k * 8 + col]) & MASK64

        matrix_a[(state >> 48) & 63] ^= dot ^ fnv
        matrix_b[(state >> 56) & 63] ^= rotl64(dot, 29) ^ sip
        dot_acc = (dot_acc + dot) & MASK64

    acc = mix64(state ^ fnv ^ sip ^ dot_acc)
    for i in range(64):
        acc = mix64(acc ^ matrix_a[i] ^ rotl64(matrix_b[i], 7))
    return acc


def quicksort(values: List[int]) -> None:
    if len(values) < 2:
        return
    stack: List[Tuple[int, int]] = [(0, len(values) - 1)]
    while stack:
        lo, hi = stack.pop()
        while lo < hi:
            pivot = values[lo + (hi - lo) // 2]
            store = lo
            for scan in range(lo, hi):
                if values[scan] < pivot:
                    values[store], values[scan] = values[scan], values[store]
                    store += 1
            values[store], values[hi] = values[hi], values[store]

            if store - lo > hi - store:
                if store > lo:
                    stack.append((lo, store - 1))
                lo = store + 1
            else:
                if store < hi:
                    stack.append((store + 1, hi))
                hi = store - 1


def sift_down(values: List[int], root: int, end: int) -> None:
    while root * 2 + 1 <= end:
        child = root * 2 + 1
        if child + 1 <= end and values[child] < values[child + 1]:
            child += 1
        if values[root] < values[child]:
            values[root], values[child] = values[child], values[root]
            root = child
        else:
            return


def heapsort(values: List[int]) -> None:
    count = len(values)
    if count < 2:
        return
    start = (count - 2) // 2
    while True:
        sift_down(values, start, count - 1)
        if start == 0:
            break
        start -= 1
    end = count - 1
    while end > 0:
        values[0], values[end] = values[end], values[0]
        sift_down(values, 0, end - 1)
        end -= 1


def fold_sorted(seed: int, values: Iterable[int]) -> int:
    count = 0
    acc = mix64(seed ^ 0xA0761D6478BD642F)
    for value in values:
        acc = mix64(acc ^ mix64(value & MASK64))
        count += 1
    return mix64(acc ^ count)


def compute_sort(keys: int) -> int:
    state = SEED ^ 0xE7037ED1A0B428DB
    quick_values: List[int] = [0] * keys
    heap_values: List[int] = [0] * keys
    for i in range(keys):
        state = xorshift64star(state)
        quick_values[i] = signed64(state)
        heap_values[i] = signed64(state)

    quicksort(quick_values)
    heapsort(heap_values)
    equal = quick_values == heap_values
    quick_fold = fold_sorted(SEED ^ 0x8EBC6AF09C88C6E3, quick_values)
    heap_fold = fold_sorted(SEED ^ 0x589965CC75374CC3, heap_values)
    return mix64(quick_fold ^ rotl64(heap_fold, 29) ^ (1 if equal else 0))


def sha256_block(state: List[int], block: bytes) -> List[int]:
    schedule = [0] * 64
    for i in range(16):
        p = i * 4
        schedule[i] = (
            (block[p] << 24)
            | (block[p + 1] << 16)
            | (block[p + 2] << 8)
            | block[p + 3]
        )
    for i in range(16, 64):
        x = schedule[i - 15]
        y = schedule[i - 2]
        s0 = rotr32(x, 7) ^ rotr32(x, 18) ^ (x >> 3)
        s1 = rotr32(y, 17) ^ rotr32(y, 19) ^ (y >> 10)
        schedule[i] = (schedule[i - 16] + s0 + schedule[i - 7] + s1) & 0xFFFFFFFF

    a, b, c, d, e, f, g, h = state
    for i in range(64):
        s1 = rotr32(e, 6) ^ rotr32(e, 11) ^ rotr32(e, 25)
        choose = (e & f) ^ (~e & g)
        t1 = (h + s1 + choose + SHA256_K[i] + schedule[i]) & 0xFFFFFFFF
        s0 = rotr32(a, 2) ^ rotr32(a, 13) ^ rotr32(a, 22)
        majority = (a & b) ^ (a & c) ^ (b & c)
        t2 = (s0 + majority) & 0xFFFFFFFF
        h = g
        g = f
        f = e
        e = (d + t1) & 0xFFFFFFFF
        d = c
        c = b
        b = a
        a = (t1 + t2) & 0xFFFFFFFF
    return [
        (state[0] + a) & 0xFFFFFFFF,
        (state[1] + b) & 0xFFFFFFFF,
        (state[2] + c) & 0xFFFFFFFF,
        (state[3] + d) & 0xFFFFFFFF,
        (state[4] + e) & 0xFFFFFFFF,
        (state[5] + f) & 0xFFFFFFFF,
        (state[6] + g) & 0xFFFFFFFF,
        (state[7] + h) & 0xFFFFFFFF,
    ]


def sha256_digest(data: bytes) -> Tuple[int, ...]:
    state = list(SHA256_IV)
    full_blocks = len(data) // 64
    for block_index in range(full_blocks):
        offset = block_index * 64
        state = sha256_block(state, data[offset:offset + 64])

    remainder = data[full_blocks * 64:]
    tail = bytearray(remainder)
    tail.append(0x80)
    if len(tail) > 56:
        tail.extend(b"\x00" * (64 - len(tail)))
        state = sha256_block(state, bytes(tail))
        tail = bytearray()
    tail.extend(b"\x00" * (56 - len(tail)))
    tail.extend((len(data) * 8).to_bytes(8, "big"))
    state = sha256_block(state, bytes(tail))
    return tuple(state)


BLAKE3_IV = SHA256_IV
BLAKE3_MSG_PERMUTATION = (2, 6, 3, 10, 7, 0, 4, 13, 1, 11, 12, 5, 9, 14, 15, 8)


def blake3_g(v: List[int], a: int, b: int, c: int, d: int, x: int, y: int) -> None:
    v[a] = (v[a] + v[b] + x) & 0xFFFFFFFF
    v[d] = rotr32(v[d] ^ v[a], 16)
    v[c] = (v[c] + v[d]) & 0xFFFFFFFF
    v[b] = rotr32(v[b] ^ v[c], 12)
    v[a] = (v[a] + v[b] + y) & 0xFFFFFFFF
    v[d] = rotr32(v[d] ^ v[a], 8)
    v[c] = (v[c] + v[d]) & 0xFFFFFFFF
    v[b] = rotr32(v[b] ^ v[c], 7)


def blake3_compress(chaining: List[int], block: bytes, counter: int) -> List[int]:
    message = [0] * 16
    for i in range(16):
        p = i * 4
        message[i] = block[p] | (block[p + 1] << 8) | (block[p + 2] << 16) | (block[p + 3] << 24)
    v = [
        chaining[0], chaining[1], chaining[2], chaining[3],
        chaining[4], chaining[5], chaining[6], chaining[7],
        BLAKE3_IV[0], BLAKE3_IV[1], BLAKE3_IV[2], BLAKE3_IV[3],
        counter & 0xFFFFFFFF, (counter >> 32) & 0xFFFFFFFF, 64, 0,
    ]
    for round_index in range(7):
        blake3_g(v, 0, 4, 8, 12, message[0], message[1])
        blake3_g(v, 1, 5, 9, 13, message[2], message[3])
        blake3_g(v, 2, 6, 10, 14, message[4], message[5])
        blake3_g(v, 3, 7, 11, 15, message[6], message[7])
        blake3_g(v, 0, 5, 10, 15, message[8], message[9])
        blake3_g(v, 1, 6, 11, 12, message[10], message[11])
        blake3_g(v, 2, 7, 8, 13, message[12], message[13])
        blake3_g(v, 3, 4, 9, 14, message[14], message[15])
        if round_index != 6:
            message = [message[i] for i in BLAKE3_MSG_PERMUTATION]
    return [(v[i] ^ v[i + 8]) & 0xFFFFFFFF for i in range(8)]


def blake3_style_digest(data: bytes) -> Tuple[int, ...]:
    chaining = list(BLAKE3_IV)
    for block_index in range(len(data) // 64):
        offset = block_index * 64
        chaining = blake3_compress(chaining, data[offset:offset + 64], block_index)
    return tuple(chaining)


def deterministic_bytes(size: int) -> bytes:
    return bytes(((i ^ (i >> 7) ^ (i * 13)) & 255) for i in range(size))


def compute_hash(size: int) -> int:
    data = deterministic_bytes(size)
    digest = sha256_digest(data)
    blake = blake3_style_digest(data)
    acc = SEED ^ 0x3C79AC492BA7B653
    for word in digest:
        acc = mix64(acc ^ word)
    for word in blake:
        acc = mix64(acc ^ word ^ 0x94D049BB133111EB)
    return mix64(acc ^ size)


def vm_code() -> List[int]:
    state = SEED ^ 0xDB4F0B9175AE2165
    words = [0] * 1024
    for i in range(1024):
        state = xorshift64star(state)
        words[i] = state
    return words


def compute_vm(ops: int) -> int:
    code = vm_code()
    regs = [0] * 16
    memory = [0] * 256
    pc = 0

    for _ in range(ops):
        inst = code[pc]
        pc = (pc + 1) & 1023
        op = inst & 15
        a = (inst >> 4) & 15
        b = (inst >> 8) & 15
        shift = (inst >> 12) & 63
        imm = (inst >> 16) & 0xFFFF

        if op == 0:
            regs[a] = (regs[a] + regs[b]) & MASK64
        elif op == 1:
            regs[a] = (regs[a] - regs[b]) & MASK64
        elif op == 2:
            regs[a] = (regs[a] ^ regs[b]) & MASK64
        elif op == 3:
            regs[a] &= regs[b]
        elif op == 4:
            regs[a] |= regs[b]
        elif op == 5:
            regs[a] = (regs[a] * regs[b]) & MASK64
        elif op == 6:
            regs[a] = rotl64(regs[a], shift)
        elif op == 7:
            regs[a] = (regs[a] << shift) & MASK64
        elif op == 8:
            regs[a] = regs[a] >> shift
        elif op == 9:
            regs[a] = mix64(regs[a] ^ regs[b] ^ imm)
        elif op == 10:
            regs[a] = memory[(b + imm) & 255]
        elif op == 11:
            memory[(b + imm) & 255] = regs[a] & 255
        elif op == 12:
            temp = regs[a]
            regs[a] = regs[b]
            regs[b] = temp
        elif op == 13:
            regs[a] = (regs[a] ^ MASK64) & MASK64
        elif op == 14:
            if regs[b] != 0:
                pc = (pc + ((regs[a] & 31) + (imm & 31))) & 1023
        else:
            regs[a] = (regs[a] + imm) & MASK64

    acc = SEED ^ 0xD6E8FEB86659FD93
    for value in regs:
        acc = mix64(acc ^ value)
    for value in memory:
        acc = mix64(acc ^ value)
    return mix64(acc ^ ops ^ pc)


def combine(numeric: int, sort: int, hashing: int, vm: int) -> int:
    return mix64(mix64(numeric ^ rotl64(sort, 17)) ^ mix64(hashing ^ rotl64(vm, 33)))


def compute_checksums(scale: Scale) -> Dict[str, int]:
    return {
        "numeric": compute_numeric(scale.numeric_rounds),
        "sort": compute_sort(scale.sort_keys),
        "hash": compute_hash(scale.hash_bytes),
        "vm": compute_vm(scale.vm_ops),
    }


def compute_total(scale: Scale) -> int:
    phases = compute_checksums(scale)
    return combine(phases["numeric"], phases["sort"], phases["hash"], phases["vm"])


KNOWN_CHECKSUMS: Dict[str, Optional[Tuple[Dict[str, int], int]]] = {
    "small": (
        {
            "numeric": 0x164BB7948653C0EA,
            "sort": 0xDA17B2E6366A4BFB,
            "hash": 0x83F0ABAC20867DB6,
            "vm": 0xBB80631AE8DE95CF,
        },
        0x9816398688997ADD,
    ),
    "default": (
        {
            "numeric": 0x88F4304EEB489C4B,
            "sort": 0x46D9743D1533A1B3,
            "hash": 0x14D2E7D981119BA4,
            "vm": 0x7AB9A523A082DDCB,
        },
        0x2C516D96AEE33433,
    ),
}


def _known(scale: Scale, force: bool) -> Optional[Tuple[Dict[str, int], int]]:
    if force:
        return None
    return KNOWN_CHECKSUMS.get(scale.name)


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="T1-B deterministic checksum oracle.")
    parser.add_argument("--scale", choices=sorted(SCALES), default="default")
    parser.add_argument("--force-recompute", action="store_true")
    parser.add_argument("--json", action="store_true", help="Emit phase checksums and parameters.")
    parser.add_argument(
        "--phase",
        choices=("all", "numeric", "sort", "hash", "vm"),
        default="all",
        help="Compute one phase or the combined checksum.",
    )
    parser.add_argument("--hash-sha256", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--selftest", action="store_true", help="Verify SHA-256 and frozen checksum vectors.")
    args = parser.parse_args(argv)

    scale = SCALES[args.scale]
    if args.selftest:
        sizes = [0, 1, 55, 56, 63, 64, 65, 119, 120, 127, 128, 129]
        rng = random.Random(12345)
        sizes.extend(rng.randrange(0, 4096) for _ in range(6))
        for size in sizes:
            data = deterministic_bytes(size)
            expected = hashlib.sha256(data).digest()
            words = tuple(int.from_bytes(expected[i : i + 4], "big") for i in range(0, 32, 4))
            if sha256_digest(data) != words:
                print(f"SHA-256 mismatch at size {size}", file=sys.stderr)
                return 1
        phases, total = KNOWN_CHECKSUMS["small"] or ({}, 0)
        if compute_checksums(SCALES["small"]) != phases:
            print("small phase vector mismatch", file=sys.stderr)
            return 1
        if combine(phases["numeric"], phases["sort"], phases["hash"], phases["vm"]) != total:
            print("small combined vector mismatch", file=sys.stderr)
            return 1
        print("ok")
        return 0
    if args.phase == "numeric":
        value = compute_numeric(scale.numeric_rounds)
        print(f"0x{value:016x}")
        return 0
    if args.phase == "sort":
        print(f"0x{compute_sort(scale.sort_keys):016x}")
        return 0
    if args.phase == "hash":
        print(f"0x{compute_hash(scale.hash_bytes):016x}")
        return 0
    if args.phase == "vm":
        print(f"0x{compute_vm(scale.vm_ops):016x}")
        return 0

    known = _known(scale, args.force_recompute)
    if known is None:
        started_ns = time.perf_counter_ns()
        phases = compute_checksums(scale)
        total = combine(phases["numeric"], phases["sort"], phases["hash"], phases["vm"])
        elapsed_ns = time.perf_counter_ns() - started_ns
        if args.json:
            payload = {
                "scale": scale.name,
                "parameters": {
                    "numeric_rounds": scale.numeric_rounds,
                    "sort_keys": scale.sort_keys,
                    "hash_bytes": scale.hash_bytes,
                    "vm_ops": scale.vm_ops,
                },
                "phases": {name: f"0x{value:016x}" for name, value in phases.items()},
                "checksum": str(signed64(total)),
                "checksum_hex": f"0x{total:016x}",
                "oracle_elapsed_ns": elapsed_ns,
            }
            print(json.dumps(payload, sort_keys=True))
        else:
            print(signed64(total))
        return 0

    phases, total = known
    if args.json:
        payload = {
            "scale": scale.name,
            "parameters": {
                "numeric_rounds": scale.numeric_rounds,
                "sort_keys": scale.sort_keys,
                "hash_bytes": scale.hash_bytes,
                "vm_ops": scale.vm_ops,
            },
            "phases": {name: f"0x{value:016x}" for name, value in phases.items()},
            "checksum": str(signed64(total)),
            "checksum_hex": f"0x{total:016x}",
            "precomputed": True,
        }
        print(json.dumps(payload, sort_keys=True))
    else:
        print(signed64(total))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
