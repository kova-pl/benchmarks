"""Export compact (< 8 KB) static homepage benchmark JSON (kova.website_benchmarks.v1)."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timezone
import json
import math
from pathlib import Path
import platform
import re
import statistics
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple, Union

from .stats import filter_numeric_samples, student_t_crit_95

WEBSITE_SCHEMA = "kova.website_benchmarks.v1"
MAX_WEBSITE_JSON_BYTES = 8192
TRACKS: Tuple[str, str] = ("idiomatic", "safe-tuned")
HOMEPAGE_LANGUAGES: Tuple[str, ...] = ("kova", "rust", "go")
_ARCH_SUFFIX_RE = re.compile(r"-(x86_64|aarch64|arm64|amd64)$")

LANG_LABELS: Dict[str, str] = {
    "kova": "Kova 0.5",
    "rust": "Rust",
    "go": "Go",
}


@dataclass(frozen=True)
class CardSpec:
    card_id: str
    shard: str
    unit: str
    lower_is_better: bool
    languages: Tuple[str, ...]
    title_en: str
    title_zh: str
    subtitle_en: str
    subtitle_zh: str
    metric_en: str
    metric_zh: str
    note_en: str
    note_zh: str

    @property
    def source_url(self) -> str:
        return f"https://github.com/kova-pl/benchmarks/tree/main/workloads/{self.shard}"


HOMEPAGE_CARDS: Tuple[CardSpec, ...] = (
    CardSpec(
        card_id="parallel-worktrees",
        shard="t0d-parallel-worktrees",
        unit="ms",
        lower_is_better=True,
        languages=HOMEPAGE_LANGUAGES,
        title_en="Parallel Worktrees & 2nd Build",
        title_zh="并行 Worktree 与二次构建",
        subtitle_en="4 concurrent worktrees × 10 incremental steps",
        subtitle_zh="4 并发 Worktree × 10 步增量检查",
        metric_en="Loop wall time (ms, lower is better)",
        metric_zh="闭环总耗时 (ms，越低越好)",
        note_en="12-pkg DAG across 4 worktrees",
        note_zh="12 包 DAG 跨 4 Worktree",
    ),
    CardSpec(
        card_id="modal-memory",
        shard="t1a-modal-alloc",
        unit="ms",
        lower_is_better=True,
        languages=HOMEPAGE_LANGUAGES,
        title_en="Modal Memory & Arenas",
        title_zh="模态内存与 Arena",
        subtitle_en="65k frozen · 4k handles · 20k arenas",
        subtitle_zh="65k 冻结 · 4k 句柄 · 20k Arena",
        metric_en="Wall time (ms)",
        metric_zh="耗时 (ms)",
        note_en="Frozen reads & O(1) arena reset",
        note_zh="零 unsafe 冻结读与 Arena 复用",
    ),
    CardSpec(
        card_id="compute-dispatch",
        shard="t1b-compute-crypto",
        unit="ms",
        lower_is_better=True,
        languages=HOMEPAGE_LANGUAGES,
        title_en="Compute, Crypto & Dispatch",
        title_zh="数值、哈希与分派",
        subtitle_en="Numeric, merge sort, SHA-256 & VM dispatch",
        subtitle_zh="数值、归并排序、SHA-256 与分派",
        metric_en="Wall time (ms)",
        metric_zh="耗时 (ms)",
        note_en="Safe kernels (1 MiB SHA-256)",
        note_zh="安全核心 (1 MiB SHA-256)",
    ),
    CardSpec(
        card_id="json-gateway",
        shard="t1c-json-text",
        unit="ms",
        lower_is_better=True,
        languages=HOMEPAGE_LANGUAGES,
        title_en="JSON & UTF-8 Pipeline",
        title_zh="JSON 与 UTF-8 流水线",
        subtitle_en="10k NDJSON × 5 rounds parse & serialize",
        subtitle_zh="10k NDJSON × 5 轮解析与序列化",
        metric_en="Wall time (ms)",
        metric_zh="耗时 (ms)",
        note_en="UTF-8 NDJSON parse & canonical emit",
        note_zh="零 unsafe UTF-8 解析与规范化输出",
    ),
    CardSpec(
        card_id="agent-verify-loop",
        shard="t0e-agent-verify-loop",
        unit="ms",
        lower_is_better=True,
        languages=HOMEPAGE_LANGUAGES,
        title_en="Agent Verify & Contracts",
        title_zh="Agent 诊断与契约闭环",
        subtitle_en="Structured check + fix + 200k frames",
        subtitle_zh="结构化诊断修复 + 20 万帧核验",
        metric_en="Loop + kernel (ms)",
        metric_zh="总耗时 (ms)",
        note_en="Machine-readable check + contract kernel",
        note_zh="机器可读重检 + 契约核验",
    ),
    CardSpec(
        card_id="web-http-gateway",
        shard="t3-http-gateway",
        unit="µs",
        lower_is_better=True,
        languages=HOMEPAGE_LANGUAGES,
        title_en="Web HTTP/1.1 + H2 API Gateway",
        title_zh="Web HTTP/1.1 + H2 API 网关",
        subtitle_en="Bearer HMAC · OTLP JSON · H2 frame routing · obs tax",
        subtitle_zh="Bearer 鉴权 · OTLP JSON · H2 帧路由 · 可观测税",
        metric_en="Open-loop P99 tail latency (µs, lower is better)",
        metric_zh="开环 P99 尾延迟 (µs，越低越好)",
        note_en="Open-loop HTTP/1.1 + H2 (obs=off & prod)",
        note_zh="开环 HTTP/1.1 + H2 (obs 双态)",
    ),
)


def detect_host_summary() -> str:
    """Build a concise, factual host description for environment.host."""
    arch = platform.machine() or "unknown-arch"
    sys_name = platform.system() or "UnknownOS"
    rel = (platform.release() or "").split("-", 1)[0]
    cpu_model = ""
    vcpus = 0
    cpuinfo = Path("/proc/cpuinfo")
    if cpuinfo.is_file():
        try:
            for line in cpuinfo.read_text(encoding="utf-8", errors="replace").splitlines():
                if line.startswith("processor") and ":" in line:
                    vcpus += 1
                elif not cpu_model and line.lower().startswith("model name") and ":" in line:
                    cpu_model = line.split(":", 1)[1].strip()
        except OSError:
            pass
    if not cpu_model:
        cpu_model = platform.processor() or arch
    cpu_model = re.sub(r"\((?:R|TM)\)", "", cpu_model)
    cpu_model = " ".join(cpu_model.split())
    vcpu_part = f" ({vcpus} vCPU)" if vcpus > 0 else ""
    os_part = f"{sys_name} {rel}".strip()
    return f"{arch} · {cpu_model}{vcpu_part} · {os_part}"


def _normalize_shard_id(raw_shard: str) -> str:
    return _ARCH_SUFFIX_RE.sub("", raw_shard.strip())


def _extract_lang_and_tag(record: Mapping[str, Any]) -> Tuple[str, str]:
    target = str(record.get("target", "")).strip()
    if target:
        parts = target.split(":", 1)
        lang = parts[0].strip().lower()
        tag = parts[1].strip() if len(parts) > 1 else ""
        return lang, tag
    lang = str(record.get("lang") or record.get("language") or "").strip().lower()
    tag = str(record.get("tag", "")).strip()
    return lang, tag


def _is_preferred_kova_tag(tag: str) -> bool:
    if not tag:
        return True
    lowered = tag.lower()
    return lowered in ("head", "local") or lowered.startswith("v0.5") or lowered.startswith("0.5")


def _infer_track(record: Mapping[str, Any], path: Path) -> str:
    rec_track = str(record.get("track", "")).strip()
    if rec_track in TRACKS:
        return rec_track
    for part in reversed(path.parts):
        if part in TRACKS:
            return part
    return "idiomatic"


def _round_ms(val: float) -> Union[int, float]:
    r = round(val, 1) if val >= 100.0 else round(val, 2)
    return int(r) if float(r).is_integer() else r


def _compute_unit_median_and_ci95(
    unit_vals: Sequence[float],
) -> Tuple[Union[int, float], List[Union[int, float]]]:
    n = len(unit_vals)
    med = statistics.median(unit_vals)
    if n < 2:
        val = _round_ms(max(0.0, med))
        return val, [val, val]
    mean = statistics.fmean(unit_vals)
    stdev = statistics.stdev(unit_vals)
    se = stdev / math.sqrt(n)
    margin = student_t_crit_95(float(n - 1)) * se if se > 0.0 else 0.0
    low = max(0.0, min(med, mean - margin))
    high = max(med, mean + margin)
    med_r = _round_ms(med)
    low_r = _round_ms(min(float(med_r), low))
    high_r = _round_ms(max(float(med_r), high))
    return med_r, [low_r, high_r]


def _compute_ms_median_and_ci95(
    samples_ns: Sequence[float],
) -> Tuple[Union[int, float], List[Union[int, float]]]:
    ms_vals = [ns / 1_000_000.0 for ns in samples_ns]
    n = len(ms_vals)
    med = statistics.median(ms_vals)
    if n < 2:
        val = _round_ms(max(0.0, med))
        return val, [val, val]
    mean = statistics.fmean(ms_vals)
    stdev = statistics.stdev(ms_vals)
    se = stdev / math.sqrt(n)
    margin = student_t_crit_95(float(n - 1)) * se if se > 0.0 else 0.0
    low = max(0.0, min(med, mean - margin))
    high = max(med, mean + margin)
    med_r = _round_ms(med)
    low_r = _round_ms(min(float(med_r), low))
    high_r = _round_ms(max(float(med_r), high))
    return med_r, [low_r, high_r]


def _median_metric(records: Sequence[Mapping[str, Any]], key: str) -> Optional[float]:
    vals = filter_numeric_samples([r.get(key) for r in records])
    return statistics.median(vals) if vals else None


def _format_aux(shard: str, records: Sequence[Mapping[str, Any]]) -> Optional[str]:
    if not records:
        return None

    if shard == "t0d-parallel-worktrees":
        parts: List[str] = []
        second_ns = _median_metric(records, "second_worktree_ns")
        if second_ns is not None and second_ns > 0:
            parts.append(f"2nd wt {second_ns / 1e6:.0f}ms")
        disk_b = _median_metric(records, "allocated_disk_bytes")
        if disk_b is not None and disk_b > 0:
            parts.append(f"{disk_b / (1024.0 * 1024.0):.1f}MiB")
        return "·".join(parts) if parts else None

    if shard == "t1a-modal-alloc":
        rss_kib = _median_metric(records, "simultaneous_tree_peak_rss_kib") or _median_metric(records, "max_rss_kib")
        if rss_kib is not None and rss_kib > 0:
            return f"RSS {rss_kib / 1024.0:.1f}MiB"
        return None

    if shard == "t1b-compute-crypto":
        hash_mibs = _median_metric(records, "hash_mib_s")
        if hash_mibs is not None and hash_mibs > 0:
            return f"SHA {hash_mibs:.0f}MiB/s"
        return None

    if shard == "t1c-json-text":
        rps = _median_metric(records, "records_per_sec")
        if rps is not None and rps > 0:
            return f"{rps / 1000.0:.0f}k rec/s" if rps >= 1000.0 else f"{rps:.0f} rec/s"
        return None

    if shard == "t0e-agent-verify-loop":
        parts = []
        tok = _median_metric(records, "diag_est_tokens")
        structured = any(bool(r.get("diag_structured")) for r in records)
        if tok is not None and tok > 0:
            parts.append(f"{'JSON' if structured else 'txt'} {int(round(tok))}t")
        ver_ns = _median_metric(records, "verified_kernel_ns")
        if ver_ns is not None and ver_ns > 0:
            parts.append(f"k {ver_ns / 1e6:.2f}ms")
        return "·".join(parts) if parts else None

    if shard == "t3-http-gateway":
        parts = []
        p50_us = _median_metric(records, "p50_us")
        if p50_us is not None and p50_us > 0:
            parts.append(f"P50 {p50_us:.0f}µs")
        obs_tax = _median_metric(records, "obs_tax_rps_delta_pct")
        if obs_tax is not None:
            parts.append(f"obs {obs_tax:+.1f}%")
        if (rss_kib := _median_metric(records, "max_rss_kib")) is not None and rss_kib > 0 and len(parts) < 2:
            parts.append(f"RSS {rss_kib / 1024.0:.1f}MiB")
        return "·".join(parts)[:28] if parts else None

    return None


def _ingest_receipt_payload(
    payload: Mapping[str, Any],
    source_path: Path,
    bucket: Dict[Tuple[str, str, str], List[Dict[str, Any]]],
) -> None:
    track = _infer_track(payload, source_path)
    summaries = payload.get("target_summaries")
    if not isinstance(summaries, Mapping):
        return
    for raw_shard, targets in summaries.items():
        if not isinstance(targets, Mapping):
            continue
        shard = _normalize_shard_id(str(raw_shard))
        preferred_kova_seen = any(
            str(t).split(":", 1)[0] == "kova"
            and _is_preferred_kova_tag(str(t).split(":", 1)[1] if ":" in str(t) else "")
            for t in targets
        )
        for target, summary in targets.items():
            if not isinstance(summary, Mapping):
                continue
            lang, tag = _extract_lang_and_tag({"target": str(target)})
            if lang not in HOMEPAGE_LANGUAGES:
                continue
            if lang == "kova" and preferred_kova_seen and not _is_preferred_kova_tag(tag):
                continue
            n = int(summary.get("n", 0) or 0)
            med_ns = summary.get("wall_ns_median")
            mean_ns = summary.get("wall_ns_mean", med_ns)
            stdev_ns = float(summary.get("wall_ns_stdev", 0.0) or 0.0)
            if n <= 0 or med_ns is None:
                continue
            det_meds = summary.get("deterministic_medians") if isinstance(summary.get("deterministic_medians"), Mapping) else {}
            res_meds = summary.get("resource_medians") if isinstance(summary.get("resource_medians"), Mapping) else {}
            base_extra = {**det_meds, **res_meds, "_preferred_tag": _is_preferred_kova_tag(tag)}
            med_f = float(med_ns)
            if n == 1 or stdev_ns <= 0.0:
                for _ in range(max(1, n)):
                    bucket[(shard, track, lang)].append({"wall_ns": med_f, **base_extra})
            else:
                mean_f = float(mean_ns if mean_ns is not None else med_f)
                delta = stdev_ns * math.sqrt((n - 1) / 2.0)
                synth = [mean_f - delta, mean_f + delta] + [med_f] * max(0, n - 2)
                for s_val in synth:
                    bucket[(shard, track, lang)].append({"wall_ns": max(1.0, s_val), **base_extra})


def _ingest_prior_website_payload(
    payload: Mapping[str, Any],
    prior_rows: Dict[Tuple[str, str, str], Dict[str, Any]],
    env_meta: Dict[str, Any],
) -> None:
    if payload.get("schema") != WEBSITE_SCHEMA:
        return
    if isinstance(payload.get("environment"), Mapping):
        for k, v in payload["environment"].items():
            env_meta.setdefault(k, v)
    for k in ("kova_version", "kova_commit", "generated_at"):
        if payload.get(k):
            env_meta.setdefault(k, payload[k])
    cards = payload.get("cards")
    if not isinstance(cards, list):
        return
    for card in cards:
        if not isinstance(card, Mapping):
            continue
        shard = _normalize_shard_id(str(card.get("shard", "")))
        tracks = card.get("tracks")
        if not shard or not isinstance(tracks, Mapping):
            continue
        for track, rows in tracks.items():
            if track not in TRACKS or not isinstance(rows, list):
                continue
            for row in rows:
                if not isinstance(row, Mapping):
                    continue
                lang = str(row.get("lang", "")).strip().lower()
                if lang in HOMEPAGE_LANGUAGES and row.get("status") == "measured" and row.get("median") is not None:
                    prior_rows[(shard, track, lang)] = dict(row)


def load_input_measurements(
    input_path: Path,
) -> Tuple[
    Dict[Tuple[str, str, str], List[Dict[str, Any]]],
    Dict[Tuple[str, str, str], Dict[str, Any]],
    Dict[str, Any],
]:
    """Load JSONL shard records, metric JSON files, receipt.json, or prior website JSON from input_path."""
    if not input_path.exists():
        raise FileNotFoundError(f"Export input path does not exist: {input_path}")

    raw_records: List[Tuple[Path, Dict[str, Any]]] = []
    env_meta: Dict[str, Any] = {}
    bucket: Dict[Tuple[str, str, str], List[Dict[str, Any]]] = defaultdict(list)
    prior_rows: Dict[Tuple[str, str, str], Dict[str, Any]] = {}

    if input_path.is_file():
        files: List[Path] = [input_path]
    else:
        env_candidate = input_path / "environment.json"
        if env_candidate.is_file():
            loaded_env = json.loads(env_candidate.read_text(encoding="utf-8"))
            if isinstance(loaded_env, Mapping):
                env_meta.update(loaded_env)
        files = sorted(
            p
            for p in input_path.rglob("*")
            if p.is_file() and p.suffix in (".jsonl", ".json") and p.name != "environment.json"
        )

    has_jsonl = any(p.suffix == ".jsonl" for p in files)

    for fpath in files:
        if fpath.suffix == ".jsonl":
            for line in fpath.read_text(encoding="utf-8").splitlines():
                stripped = line.strip()
                if not stripped:
                    continue
                rec = json.loads(stripped)
                if isinstance(rec, dict) and not rec.get("is_warmup"):
                    raw_records.append((fpath, rec))
        elif fpath.suffix == ".json":
            data = json.loads(fpath.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                continue
            if data.get("schema") == WEBSITE_SCHEMA:
                _ingest_prior_website_payload(data, prior_rows, env_meta)
            elif "target_summaries" in data:
                if not has_jsonl:
                    _ingest_receipt_payload(data, fpath, bucket)
            elif "wall_ns" in data:
                raw_records.append((fpath, data))

    staged: Dict[Tuple[str, str, str], List[Tuple[bool, Dict[str, Any]]]] = defaultdict(list)
    for fpath, rec in raw_records:
        raw_shard = str(rec.get("shard", "")).strip()
        if not raw_shard:
            stem = fpath.stem
            raw_shard = stem.split("__", 1)[0]
        shard = _normalize_shard_id(raw_shard)
        lang, tag = _extract_lang_and_tag(rec)
        if not shard or lang not in HOMEPAGE_LANGUAGES or rec.get("wall_ns") is None:
            continue
        track = _infer_track(rec, fpath)
        staged[(shard, track, lang)].append((_is_preferred_kova_tag(tag), rec))

    for key, entries in staged.items():
        lang = key[2]
        if lang == "kova" and any(pref for pref, _ in entries):
            chosen = [rec for pref, rec in entries if pref]
        else:
            chosen = [rec for _, rec in entries]
        bucket[key].extend(chosen)

    return bucket, prior_rows, env_meta


def _load_lock_toolchains(lock_path: Optional[Path]) -> Dict[str, str]:
    defaults = {
        "rust": "1.96.1",
        "go": "1.27.3",
    }
    if lock_path and lock_path.is_file():
        try:
            data = json.loads(lock_path.read_text(encoding="utf-8"))
            tmap = data.get("toolchains", {})
            if isinstance(tmap, Mapping):
                for k in ("rust", "go"):
                    ver = str(tmap.get(k, {}).get("version", "")).strip()
                    if ver:
                        defaults[k] = ver
        except (OSError, json.JSONDecodeError):
            pass
    return defaults


def build_website_benchmarks_payload(
    *,
    input_path: Path,
    lock_path: Optional[Path] = None,
    kova_version: str = "0.5.0-breaking",
    kova_commit: str = "c553379",
    generated_at: str = "",
    mode: str = "sandbox-measured-preview",
    host: str = "",
) -> Dict[str, Any]:
    """Construct the validated kova.website_benchmarks.v1 dictionary from measured artifacts."""
    samples_map, prior_rows, env_meta = load_input_measurements(input_path)
    lock_versions = _load_lock_toolchains(lock_path)

    eff_kova_ver = str(env_meta.get("kova_version") or kova_version)
    eff_kova_commit = str(env_meta.get("kova_commit") or kova_commit)
    eff_generated_at = str(
        generated_at
        or env_meta.get("generated_at")
        or datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    )
    eff_mode = str(env_meta.get("mode") or mode)
    eff_host = str(host or env_meta.get("host") or detect_host_summary())

    toolchains: Dict[str, str] = {
        "kova": f"{eff_kova_ver} ({eff_kova_commit})",
        "rust": lock_versions["rust"],
        "go": lock_versions["go"],
    }
    env_toolchains = env_meta.get("toolchains")
    if isinstance(env_toolchains, Mapping):
        for k in HOMEPAGE_LANGUAGES:
            val = str(env_toolchains.get(k, "")).strip()
            if val:
                toolchains[k] = val

    cards_out: List[Dict[str, Any]] = []
    for spec in HOMEPAGE_CARDS:
        tracks_out: Dict[str, List[Dict[str, Any]]] = {}
        for track in TRACKS:
            rows: List[Dict[str, Any]] = []
            for lang in spec.languages:
                recs = samples_map.get((spec.shard, track, lang), [])
                p99_samples = (
                    filter_numeric_samples([r.get("p99_us") for r in recs])
                    if spec.shard == "t3-http-gateway"
                    else []
                )
                wall_samples = filter_numeric_samples([r.get("wall_ns") for r in recs])
                if p99_samples:
                    med_ms, ci95_ms = _compute_unit_median_and_ci95(p99_samples)
                elif wall_samples:
                    med_ms, ci95_ms = _compute_ms_median_and_ci95(wall_samples)
                if p99_samples or wall_samples:
                    aux_text = _format_aux(spec.shard, recs)
                    row: Dict[str, Any] = {
                        "lang": lang,
                        "label": LANG_LABELS[lang],
                        "status": "measured",
                        "median": med_ms,
                        "ci95": ci95_ms,
                    }
                    if aux_text:
                        row["aux"] = aux_text
                    rows.append(row)
                elif (spec.shard, track, lang) in prior_rows:
                    prior = prior_rows[(spec.shard, track, lang)]
                    row = {
                        "lang": lang,
                        "label": LANG_LABELS[lang],
                        "status": "measured",
                        "median": prior["median"],
                        "ci95": prior["ci95"],
                    }
                    if prior.get("aux"):
                        row["aux"] = prior["aux"]
                    rows.append(row)
                else:
                    rows.append(
                        {
                            "lang": lang,
                            "label": LANG_LABELS[lang],
                            "status": "pending_spot_run",
                            "median": None,
                            "ci95": None,
                        }
                    )
            tracks_out[track] = rows

        cards_out.append(
            {
                "id": spec.card_id,
                "shard": spec.shard,
                "unit": spec.unit,
                "lower_is_better": spec.lower_is_better,
                "title": {"en": spec.title_en, "zh": spec.title_zh},
                "subtitle": {"en": spec.subtitle_en, "zh": spec.subtitle_zh},
                "metric_label": {"en": spec.metric_en, "zh": spec.metric_zh},
                "secondary_note": {"en": spec.note_en, "zh": spec.note_zh},
                "source_url": spec.source_url,
                "tracks": tracks_out,
            }
        )

    return {
        "schema": WEBSITE_SCHEMA,
        "kova_version": eff_kova_ver,
        "kova_commit": eff_kova_commit,
        "generated_at": eff_generated_at,
        "environment": {
            "mode": eff_mode,
            "host": eff_host,
            "toolchains": toolchains,
        },
        "cards": cards_out,
    }


def _dumps_compact(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"))


def format_website_json(payload: Mapping[str, Any]) -> str:
    """Format payload as readable, line-oriented JSON guaranteed to stay under 8 KB."""
    lines: List[str] = ["{"]
    lines.append(f' "schema":{_dumps_compact(payload["schema"])},')
    lines.append(f' "kova_version":{_dumps_compact(payload["kova_version"])},')
    lines.append(f' "kova_commit":{_dumps_compact(payload["kova_commit"])},')
    lines.append(f' "generated_at":{_dumps_compact(payload["generated_at"])},')

    env = payload["environment"]
    lines.append(' "environment":{')
    lines.append(f'  "mode":{_dumps_compact(env["mode"])},')
    lines.append(f'  "host":{_dumps_compact(env["host"])},')
    lines.append(f'  "toolchains":{_dumps_compact(env["toolchains"])}')
    lines.append(" },")

    cards: Sequence[Mapping[str, Any]] = payload["cards"]
    lines.append(' "cards":[')
    for c_idx, card in enumerate(cards):
        c_comma = "," if c_idx + 1 < len(cards) else ""
        lines.append("  {")
        lines.append(f'   "id":{_dumps_compact(card["id"])},')
        lines.append(f'   "shard":{_dumps_compact(card["shard"])},')
        lines.append(f'   "unit":{_dumps_compact(card["unit"])},')
        lines.append(f'   "lower_is_better":{_dumps_compact(card["lower_is_better"])},')
        lines.append(f'   "title":{_dumps_compact(card["title"])},')
        lines.append(f'   "subtitle":{_dumps_compact(card["subtitle"])},')
        lines.append(f'   "metric_label":{_dumps_compact(card["metric_label"])},')
        lines.append(f'   "secondary_note":{_dumps_compact(card["secondary_note"])},')
        lines.append(f'   "source_url":{_dumps_compact(card["source_url"])},')
        lines.append('   "tracks":{')
        tracks_map: Mapping[str, Sequence[Mapping[str, Any]]] = card["tracks"]
        track_keys = list(tracks_map.keys())
        for t_idx, t_name in enumerate(track_keys):
            t_comma = "," if t_idx + 1 < len(track_keys) else ""
            rows = tracks_map[t_name]
            lines.append(f'    {_dumps_compact(t_name)}:[')
            for r_idx, row in enumerate(rows):
                r_comma = "," if r_idx + 1 < len(rows) else ""
                lines.append(f"     {_dumps_compact(row)}{r_comma}")
            lines.append(f"    ]{t_comma}")
        lines.append("   }")
        lines.append(f"  }}{c_comma}")
    lines.append(" ]")
    lines.append("}\n")

    pretty_text = "\n".join(lines)
    if len(pretty_text.encode("utf-8")) < MAX_WEBSITE_JSON_BYTES:
        return pretty_text

    lined_text = "\n".join(ln.lstrip(" ") for ln in lines)
    if len(lined_text.encode("utf-8")) < MAX_WEBSITE_JSON_BYTES:
        return lined_text

    compact_text = _dumps_compact(payload) + "\n"
    encoded_len = len(compact_text.encode("utf-8"))
    if encoded_len >= MAX_WEBSITE_JSON_BYTES:
        raise ValueError(
            f"Exported website JSON exceeds {MAX_WEBSITE_JSON_BYTES} bytes ({encoded_len} bytes)"
        )
    return compact_text


def export_website_benchmarks(
    *,
    input_path: Path,
    out_path: Path,
    lock_path: Optional[Path] = None,
    kova_version: str = "0.5.0-breaking",
    kova_commit: str = "c553379",
    generated_at: str = "",
    mode: str = "sandbox-measured-preview",
    host: str = "",
) -> Dict[str, Any]:
    """Build, validate (< 8 KB), and write kova.website_benchmarks.v1 JSON to out_path."""
    payload = build_website_benchmarks_payload(
        input_path=input_path,
        lock_path=lock_path,
        kova_version=kova_version,
        kova_commit=kova_commit,
        generated_at=generated_at,
        mode=mode,
        host=host,
    )
    rendered = format_website_json(payload)
    byte_len = len(rendered.encode("utf-8"))
    if byte_len >= MAX_WEBSITE_JSON_BYTES:
        raise ValueError(
            f"Website benchmark export must be < {MAX_WEBSITE_JSON_BYTES} bytes, got {byte_len}"
        )
    parsed = json.loads(rendered)
    if parsed != payload:
        raise RuntimeError("Internal serialization mismatch in website_export")

    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(rendered, encoding="utf-8", newline="\n")
    return payload
