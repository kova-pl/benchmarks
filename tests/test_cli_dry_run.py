import json
from pathlib import Path
import subprocess

import pytest

from kova_bench import cli
from kova_bench.abba import generate_abba_schedule
from kova_bench.run_manifest import MANIFEST_NAME


RUN_ID = "run-test"
RUN_PREFIX = f"gs://bucket/runs/{RUN_ID}"
RUN_ARGS = ["run", "--project", "project", "--bucket", "bucket", "--run-id", RUN_ID,
            "--arch", "both", "--rounds", "3"]
ANALYZE_ARGS = ["analyze", "--run-id", RUN_ID]


@pytest.fixture
def run_storage(monkeypatch):
    objects = {}
    bundles = []
    stage_calls = []
    monkeypatch.setattr(cli, "load_matrix", lambda: [
        {"id": "t1a-modal-alloc", "phase": "t0-t2", "languages": ["kova", "rust", "go"]},
    ])
    monkeypatch.setattr(cli, "build_deterministic_bundle",
                        lambda root, paths, work: ("suite-digest", work / "suite.tar.gz", ".tar.gz"))
    monkeypatch.setattr(cli.GCloudRunner, "stage_suite_bundle", lambda *args: bundles.append(args))

    def execute(**kwargs):
        stage_calls.append(kwargs["completed_shards"].copy())
        return 0

    def gcloud(runner, args, check=True):
        assert args[:2] == ["gcloud", "storage"]
        if args[2] == "ls":
            assert args[3] == f"{RUN_PREFIX}/**"
            return subprocess.CompletedProcess(args, 0, stdout="\n".join(objects))
        assert args[2] == "cp"
        src, dest = args[3:5]
        if src.startswith("gs://"):
            Path(dest).write_text(objects[src], encoding="utf-8")
        else:
            assert "--if-generation-match=0" in args
            assert dest not in objects
            objects[dest] = Path(src).read_text(encoding="utf-8")
        return subprocess.CompletedProcess(args, 0)

    monkeypatch.setattr(cli, "_execute_stage_group", execute)
    monkeypatch.setattr(cli.GCloudRunner, "exec", gcloud)
    return objects, bundles, stage_calls


def shard_rows(manifest, name):
    shard = manifest["shards"][name]
    return [
        dict(shard=shard["id"], target=target, track=manifest["track"], pair_index=pair, leg=leg,
             wall_ns=(9400 if target == "kova:HEAD" else 10000) + pair * 20, alloc_bytes=1024)
        for pair, leg, target in generate_abba_schedule(shard["targets"], manifest["rounds"])
    ]


def write_checkpoint(objects, manifest, name, rows=None):
    if rows is None:
        rows = shard_rows(manifest, name)
    objects[f"{RUN_PREFIX}/shards/{name}"] = "\n".join(map(json.dumps, rows))


@pytest.mark.parametrize("latest", [[], ["--latest"], ["--latest", "--run-id", RUN_ID]])
def test_analyze_requires_only_explicit_run_id(tmp_path, capsys, latest):
    assert cli.main(["analyze", "--input-dir", str(tmp_path), *latest]) != 0
    assert "requires an explicit --run-id" in capsys.readouterr().err


@pytest.mark.parametrize("change", [
    ["--rounds", "4"], ["--track", "safe-tuned"], ["--head", "new"],
    ["--anchor-prev", "v0.4.5"], ["--arch", "x86_64"], ["--langs", "kova,rust"],
    ["--phase", "all"],
])
def test_resume_rejects_changed_config(run_storage, capsys, change):
    objects, bundles, stage_calls = run_storage
    assert cli.main(RUN_ARGS) == 0
    manifest = json.loads(objects[f"{RUN_PREFIX}/{MANIFEST_NAME}"])
    write_checkpoint(objects, manifest, "t1a-modal-alloc-x86_64.jsonl")
    assert cli.main([*RUN_ARGS, *change]) != 0
    assert "Run configuration mismatch" in capsys.readouterr().err
    assert len(bundles) == 1
    assert len(stage_calls) == 2


def test_resume_rejects_unmanifested_checkpoints(run_storage, capsys):
    objects, bundles, stage_calls = run_storage
    objects[f"{RUN_PREFIX}/shards/t1a-modal-alloc-x86_64.jsonl"] = ""
    assert cli.main(RUN_ARGS) != 0
    assert "checkpoints without a run manifest" in capsys.readouterr().err
    assert not bundles and not stage_calls


def test_resume_validates_checkpoints_before_reusing_them(run_storage, capsys):
    objects, bundles, stage_calls = run_storage
    assert cli.main(RUN_ARGS) == 0
    manifest = json.loads(objects[f"{RUN_PREFIX}/{MANIFEST_NAME}"])
    name = "t1a-modal-alloc-x86_64.jsonl"
    rows = shard_rows(manifest, name)
    rows[0]["track"] = "safe-tuned"
    write_checkpoint(objects, manifest, name, rows)
    assert cli.main(RUN_ARGS) != 0
    assert "mismatches the run manifest" in capsys.readouterr().err
    assert len(bundles) == 1
    assert len(stage_calls) == 2

    write_checkpoint(objects, manifest, name)
    assert cli.main(RUN_ARGS) == 0
    assert stage_calls[-2:] == [{"t1a-modal-alloc-x86_64"}] * 2


@pytest.mark.parametrize("failure", ["no-manifest", "missing-shard", "extra-shard", "truncated",
                                     "wrong-id", "wrong-track", "wrong-leg", "wrong-target"])
def test_analyze_rejects_incomplete_or_mismatched_run(run_storage, tmp_path, capsys, failure):
    objects, _, _ = run_storage
    assert cli.main(RUN_ARGS) == 0
    manifest = json.loads(objects[f"{RUN_PREFIX}/{MANIFEST_NAME}"])
    for name in manifest["shards"]:
        write_checkpoint(objects, manifest, name)
    name = "t1a-modal-alloc-x86_64.jsonl"
    rows = shard_rows(manifest, name)
    if failure == "no-manifest":
        del objects[f"{RUN_PREFIX}/{MANIFEST_NAME}"]
    elif failure == "missing-shard":
        del objects[f"{RUN_PREFIX}/shards/{name}"]
    elif failure == "extra-shard":
        write_checkpoint(objects, manifest, "unexpected.jsonl", rows)
    elif failure == "truncated":
        write_checkpoint(objects, manifest, name, rows[:-1])
    else:
        field, value = {
            "wrong-id": ("shard", "fake"), "wrong-track": ("track", "safe-tuned"),
            "wrong-leg": ("leg", "warmup"), "wrong-target": ("target", "kova:other"),
        }[failure]
        rows[0][field] = value
        write_checkpoint(objects, manifest, name, rows)

    for uri, content in objects.items():
        (tmp_path / uri.rsplit("/", 1)[-1]).write_text(content, encoding="utf-8")
    out = tmp_path / "out"
    assert cli.main([*ANALYZE_ARGS, "--input-dir", str(tmp_path), "--output-dir", str(out)]) != 0
    assert "benchctl error" in capsys.readouterr().err
    assert not out.exists()


def test_cloud_analysis_downloads_manifest_and_shards_for_the_same_run(run_storage, tmp_path, monkeypatch):
    objects, _, _ = run_storage
    assert cli.main(RUN_ARGS) == 0
    manifest_uri = f"{RUN_PREFIX}/{MANIFEST_NAME}"
    manifest = json.loads(objects[manifest_uri])
    for name in manifest["shards"]:
        write_checkpoint(objects, manifest, name)
    stale = tmp_path / "old.jsonl"
    stale.write_text("stale shard", encoding="utf-8")
    downloads = []

    def download(command, *, check):
        assert check and command[:3] == ["gcloud", "storage", "cp"]
        src, dst = command[3:]
        downloads.append(src)
        if src == manifest_uri:
            assert Path(dst).parent != tmp_path
            Path(dst).write_text(objects[src], encoding="utf-8")
        else:
            assert src == f"{RUN_PREFIX}/shards/*.jsonl" and Path(dst) != tmp_path
            for name in manifest["shards"]:
                (Path(dst) / name).write_text(objects[f"{RUN_PREFIX}/shards/{name}"], encoding="utf-8")

    monkeypatch.setattr(cli.subprocess, "run", download)
    assert cli.main([*ANALYZE_ARGS, "--bucket", "bucket", "--output-dir", str(tmp_path)]) == 0
    assert downloads == [manifest_uri, f"{RUN_PREFIX}/shards/*.jsonl"]
    report = json.loads((tmp_path / "report.json").read_text(encoding="utf-8"))
    assert len(report) == 2
    assert {row["status"] for row in report} == {"improved"}


def test_dry_run_all_phases():
    assert cli.main([*RUN_ARGS, "--phase", "all", "--langs", "kova,rust,go,zig,node",
                     "--regions", "us-central1", "--dry-run"]) == 0


def test_peer_only_analysis_uses_scheduled_languages(run_storage, tmp_path, capsys):
    objects, _, _ = run_storage
    assert cli.main([*RUN_ARGS, "--langs", "rust,go"]) == 0
    manifest_text = objects[f"{RUN_PREFIX}/{MANIFEST_NAME}"]
    manifest = json.loads(manifest_text)
    (tmp_path / MANIFEST_NAME).write_text(manifest_text, encoding="utf-8")
    for name in manifest["shards"]:
        write_checkpoint(objects, manifest, name)
        (tmp_path / name).write_text(objects[f"{RUN_PREFIX}/shards/{name}"], encoding="utf-8")
    out = tmp_path / "out"
    args = [*ANALYZE_ARGS, "--input-dir", str(tmp_path), "--output-dir", str(out)]
    assert cli.main([*args, "--baseline-target", "kova:v0.4.6"]) != 0
    assert "Missing comparison pair in run manifest" in capsys.readouterr().err
    assert not out.exists()

    assert cli.main(args) == 0
    report = json.loads((out / "report.json").read_text(encoding="utf-8"))
    assert len(report) == 2
    assert {(row["baseline_target"], row["experiment_target"]) for row in report} == {("rust", "go")}


def test_unsupported_peer_only_phase_fails_before_provisioning(monkeypatch, capsys):
    def unexpected_cloud_access(**kwargs):
        pytest.fail("Run attempted to access GCS or provision VMs")

    monkeypatch.setattr(cli, "GCloudRunner", unexpected_cloud_access)
    assert cli.main([*RUN_ARGS, "--phase", "t3", "--langs", "rust,go"]) != 0
    assert "Shard t3-c250k-fanout-x86_64: Missing comparison pair" in capsys.readouterr().err
