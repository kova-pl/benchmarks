"""Persisted run schedule and validation for completed ABBA shards."""

from __future__ import annotations

import json
from pathlib import Path
import re

from .abba import comparison_candidates, generate_abba_schedule


MANIFEST_NAME = "manifest.json"
MANIFEST_VERSION = 1


def load_run_manifest(path: Path, run_id: str) -> dict:
    manifest = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(manifest, dict) or (
        manifest.get("schema_version") != MANIFEST_VERSION or manifest.get("run_id") != run_id
    ):
        raise ValueError(f"Invalid run manifest for {run_id}")

    shards = manifest["shards"]
    rounds = manifest["rounds"]
    arches = manifest["architectures"]
    languages = manifest["languages"]
    if (
        not isinstance(shards, dict) or not shards
        or type(rounds) is not int or rounds < 2
        or arches not in (["x86_64"], ["aarch64"], ["x86_64", "aarch64"])
        or manifest["track"] not in ("idiomatic", "safe-tuned")
        or manifest["phase"] not in ("t0-t2", "t3", "all")
        or not isinstance(languages, list) or not languages
        or not all(isinstance(lang, str) for lang in languages)
    ):
        raise ValueError(f"Invalid run configuration for {run_id}")

    for name, shard in shards.items():
        if not isinstance(shard, dict):
            raise ValueError(f"Invalid shard {name} in run manifest for {run_id}")
        shard_id = shard["id"]
        if (
            not isinstance(shard_id, str) or not re.fullmatch(r"[a-z0-9][a-z0-9_-]*", shard_id)
            or not shard_id.endswith(tuple(f"-{arch}" for arch in arches))
            or name != f"{shard_id}.jsonl"
            or not isinstance(shard["languages"], list)
            or any(lang not in languages for lang in shard["languages"])
        ):
            raise ValueError(f"Invalid shard {name} in run manifest for {run_id}")
        targets = comparison_candidates(
            shard["languages"], manifest["anchor_base"], manifest["anchor_prev"],
            manifest["head"], rounds,
        )
        if targets != shard["targets"]:
            raise ValueError(f"Target schedule mismatch for {name} in run manifest for {run_id}")
    return manifest


def validate_shard_files(paths: list[Path], manifest: dict, *, complete: bool) -> None:
    files = {path.name: path for path in paths}
    shards = manifest["shards"]
    if unexpected := files.keys() - shards.keys():
        raise ValueError(f"Unexpected shards for {manifest['run_id']}: {', '.join(sorted(unexpected))}")
    if complete and (missing := shards.keys() - files.keys()):
        raise ValueError(f"Missing expected shards for {manifest['run_id']}: {', '.join(sorted(missing))}")

    for name, path in files.items():
        shard = shards[name]
        schedule = generate_abba_schedule(shard["targets"], manifest["rounds"])
        records = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()
                   if line.strip()]
        if len(records) != len(schedule):
            raise ValueError(f"Sample count mismatch for {name}: expected {len(schedule)}, got {len(records)}")
        for index, (record, (pair, leg, target)) in enumerate(zip(records, schedule), start=1):
            if (
                not isinstance(record, dict)
                or record["shard"] != shard["id"] or record["track"] != manifest["track"]
                or record["pair_index"] != pair or record["leg"] != leg or record["target"] != target
                or type(record["wall_ns"]) is not int or record["wall_ns"] < 0
            ):
                raise ValueError(f"Sample {index} in {name} mismatches the run manifest")
