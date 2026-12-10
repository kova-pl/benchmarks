import re

import pytest

from kova_bench.abba import resolve_runner
from kova_bench.cli import load_matrix, repo_root


MATRIX = load_matrix()


def test_matrix_shards_are_unique_and_nonempty():
    ids = [shard["id"] for shard in MATRIX]
    assert ids and len(ids) == len(set(ids))


@pytest.mark.parametrize("shard", MATRIX, ids=[shard["id"] for shard in MATRIX])
def test_matrix_workload_has_runners_and_current_kova_syntax(shard):
    workloads = repo_root() / "workloads"
    directory = workloads / shard["id"]
    assert directory.is_dir()
    assert shard["languages"]
    for language in shard["languages"]:
        assert resolve_runner(workloads, shard["id"], language).parent == directory
    for source in directory.rglob("*"):
        if source.suffix in {".kova", ".keel"}:
            retired = re.search(r"\borelse\b|\+\+|\bcatch\s*\|", source.read_text(encoding="utf-8"))
            assert retired is None, f"{source}: retired Kova syntax {retired.group()!r}"
