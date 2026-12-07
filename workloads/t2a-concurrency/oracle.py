"""Reference checksums for the T2A task wave and bounded channel pipeline.

Tasks and messages each have IDs in [0, count). A task applies four rounds
of the mixer to its ID, and a message carries one round. Values and sums are
unsigned 64-bit integers with arithmetic modulo 2**64. XOR and addition are
order independent, so the oracle is independent of delivery order and topology.
"""

import argparse
from dataclasses import dataclass
import json

TASKS = 10_000
MESSAGES = 100_000
PRODUCERS = 4
CONSUMERS = 4
CAPACITY = 64
MASK64 = (1 << 64) - 1
MAX_COUNT = (1 << 31) - 1


@dataclass(frozen=True)
class Checksum:
    count: int
    sum: int
    xor: int

    def token(self) -> str:
        return f"{self.count}:{self.sum:016x}:{self.xor:016x}"


def mix(value: int) -> int:
    value = (value + 0x9E3779B97F4A7C15) & MASK64
    value = ((value ^ (value >> 30)) * 0xBF58476D1CE4E5B9) & MASK64
    value = ((value ^ (value >> 27)) * 0x94D049BB133111EB) & MASK64
    return value ^ (value >> 31)


def expected_checksum(phase: str, count: int) -> Checksum:
    rounds = {"fan-out": 4, "pipeline": 1}[phase]
    if not 0 <= count <= MAX_COUNT:
        raise ValueError(f"count must be between 0 and {MAX_COUNT}")
    total = xor = 0
    for item in range(count):
        value = item
        for _ in range(rounds):
            value = mix(value)
        total += value
        xor ^= value
    return Checksum(count, total & MASK64, xor)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("phase", choices=("fan-out", "pipeline"))
    parser.add_argument("count", type=int, nargs="?")
    args = parser.parse_args()
    count = args.count
    if count is None:
        count = TASKS if args.phase == "fan-out" else MESSAGES
    try:
        checksum = expected_checksum(args.phase, count)
    except ValueError as error:
        parser.error(str(error))
    print(json.dumps(vars(checksum)))


if __name__ == "__main__":
    main()
