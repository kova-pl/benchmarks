#!/usr/bin/env python3
"""Reference payload generator and deterministic 64-bit checksum oracle for T1-C."""

from __future__ import annotations

import argparse
from dataclasses import dataclass
import json
from typing import Dict, Iterator, List, Optional, Sequence, Tuple

DEFAULT_RECORDS = 10000
DEFAULT_ROUNDS = 5

FNV_OFFSET_BASIS = 0xCBF29CE484222325
FNV_PRIME = 0x100000001B3
U64_MASK = 0xFFFFFFFFFFFFFFFF

REGIONS: Tuple[str, ...] = ("us-east-1", "us-west-2", "eu-central-1", "ap-southeast-1")


@dataclass(frozen=True)
class Check:
    name: str
    ok: bool


@dataclass(frozen=True)
class Record:
    id: int
    tenant: str
    region: str
    amount: int
    active: bool
    tags: Tuple[str, ...]
    checks: Tuple[Check, Check]
    message: str

    def score(self) -> int:
        passed = sum(1 for check in self.checks if check.ok)
        return (self.amount // 100) + (len(self.tags) * 3) + (passed * 7)


def make_record(index: int) -> Record:
    region = REGIONS[index % len(REGIONS)]
    amount = (((index * 48271) ^ (index << 7) ^ 0x5A5A) % 9000) + 100
    active = (index % 5) != 0
    status = "ok" if active else "skip"
    message = (
        f'row {index}: said "quoted" and used \\ path C:\\tmp\\{index}'
        f"\n\tstatus={status}"
    )
    return Record(
        id=index,
        tenant=f"tenant-{index % 97}",
        region=region,
        amount=amount,
        active=active,
        tags=(f"tag-{(index * 3) % 17}", f"team-{index % 11}", region),
        checks=(Check("schema", (index % 7) != 0), Check("policy", (index % 13) != 0)),
        message=message,
    )


def record_to_dict(record: Record) -> Dict[str, object]:
    return {
        "id": record.id,
        "tenant": record.tenant,
        "region": record.region,
        "amount": record.amount,
        "active": record.active,
        "tags": list(record.tags),
        "checks": [{"name": check.name, "ok": check.ok} for check in record.checks],
        "message": record.message,
    }


def compact_json(value: object) -> str:
    return json.dumps(value, ensure_ascii=True, separators=(",", ":"))


def payload_lines(records: int = DEFAULT_RECORDS) -> Iterator[str]:
    for index in range(records):
        yield compact_json(record_to_dict(make_record(index)))


def build_payload(records: int = DEFAULT_RECORDS) -> str:
    if records < 0:
        raise ValueError("records must be >= 0")
    return "".join(line + "\n" for line in payload_lines(records))


def include_record(record: Dict[str, object]) -> bool:
    return bool(record["active"]) and int(record["amount"]) >= 600


def project_record(record: Dict[str, object]) -> Dict[str, object]:
    tags = record["tags"]
    checks = record["checks"]
    if not isinstance(tags, list) or not isinstance(checks, list):
        raise TypeError("payload tags and checks must be arrays")
    checks_ok = sum(1 for check in checks if bool(check["ok"]))
    score = (int(record["amount"]) // 100) + (len(tags) * 3) + (checks_ok * 7)
    return {
        "id": int(record["id"]),
        "tenant": str(record["tenant"]),
        "region": str(record["region"]),
        "amount": int(record["amount"]),
        "score": score,
        "tags": [str(tag) for tag in tags],
        "checks_ok": checks_ok,
        "message": str(record["message"]),
    }


def fnv1a64_update(state: int, text: str) -> int:
    for byte in text.encode("utf-8"):
        state ^= byte
        state = (state * FNV_PRIME) & U64_MASK
    return state


@dataclass(frozen=True)
class WorkloadResult:
    records: int
    rounds: int
    matched: int
    input_bytes: int
    output_bytes: int
    checksum: int


def evaluate_payload(payload: str, records: int, rounds: int) -> WorkloadResult:
    if rounds < 1:
        raise ValueError("rounds must be >= 1")
    lines = payload.splitlines()
    if len(lines) != records:
        raise ValueError(f"expected {records} payload lines, found {len(lines)}")
    checksum = FNV_OFFSET_BASIS
    matched = 0
    output_bytes = 0
    for _ in range(rounds):
        for line in lines:
            record = json.loads(line)
            if not include_record(record):
                continue
            encoded = compact_json(project_record(record))
            checksum = fnv1a64_update(checksum, encoded)
            checksum = fnv1a64_update(checksum, "\n")
            output_bytes += len(encoded.encode("utf-8")) + 1
            matched += 1
    return WorkloadResult(
        records=records,
        rounds=rounds,
        matched=matched,
        input_bytes=len(payload.encode("utf-8")),
        output_bytes=output_bytes,
        checksum=checksum,
    )


def compute_checksum(records: int = DEFAULT_RECORDS, rounds: int = DEFAULT_ROUNDS) -> int:
    payload = build_payload(records)
    return evaluate_payload(payload, records, rounds).checksum


def emit_projection(payload: str, rounds: int) -> str:
    chunks: List[str] = []
    for _ in range(rounds):
        for line in payload.splitlines():
            record = json.loads(line)
            if include_record(record):
                chunks.append(compact_json(project_record(record)))
    return "\n".join(chunks) + ("\n" if chunks else "")


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="T1-C JSON/text payload generator and checksum oracle.")
    parser.add_argument("--records", type=int, default=DEFAULT_RECORDS)
    parser.add_argument("--rounds", type=int, default=DEFAULT_ROUNDS)
    parser.add_argument("--emit-payload", action="store_true", help="write canonical NDJSON to stdout")
    parser.add_argument("--emit-projection", action="store_true", help="write filtered projected NDJSON")
    parser.add_argument("--json", action="store_true", help="emit workload metrics as JSON")
    args = parser.parse_args(argv)
    if args.records < 0:
        parser.error("--records must be >= 0")
    if args.rounds < 1:
        parser.error("--rounds must be >= 1")

    payload = build_payload(args.records)
    if args.emit_payload:
        print(payload, end="")
        return 0
    if args.emit_projection:
        print(emit_projection(payload, args.rounds), end="")
        return 0

    result = evaluate_payload(payload, args.records, args.rounds)
    if args.json:
        print(
            json.dumps(
                {
                    "checksum": str(result.checksum),
                    "input_bytes": result.input_bytes,
                    "matched": result.matched,
                    "output_bytes": result.output_bytes,
                    "records": result.records,
                    "rounds": result.rounds,
                },
                sort_keys=True,
            )
        )
    else:
        print(result.checksum)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
