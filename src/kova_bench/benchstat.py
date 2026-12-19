"""Compare repeated Go benchmark lines or JSON samples by benchmark and unit."""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict
import json
import math
from pathlib import Path
import random
from statistics import median


def percentile(values, q):
    """Linearly interpolate order statistics, including both endpoints."""
    ordered = sorted(values)
    pos = q * (len(ordered) - 1)
    index = int(pos)
    return ordered[index] + (ordered[math.ceil(pos)] - ordered[index]) * (pos - index)


def geomean(values):
    values = list(values)
    if any(x < 0 for x in values) or not values:
        raise ValueError("expected nonempty nonnegative values")
    if 0 in values:
        return 0.0
    return math.exp(math.fsum(map(math.log, values)) / len(values))


def mann_whitney_u(a, b):
    """Two-sided p-value using absolute distance from the null rank sum."""
    n, m = len(a), len(b)
    if not n or not m:
        raise ValueError("both samples must be nonempty")
    total = n + m
    left = Counter(a)
    pooled = left + Counter(b)
    ranks = []
    observed = tie_sum = offset = 0
    for x in sorted(pooled):
        count = pooled[x]
        rank = 2 * offset + count + 1  # doubled midrank stays integral
        observed += left[x] * rank
        tie_sum += count**3 - count
        if max(n, m) <= 20:
            ranks.extend([rank] * count)
        offset += count
    center = n * (total + 1)
    distance = abs(observed - center)
    if not distance:
        return 1.0
    if ranks:
        # Count subsets of labeled observations, including all permutations of ties.
        ways = [Counter() for _ in range(n + 1)]
        ways[0][0] = 1
        for i, rank in enumerate(ranks):
            for k in range(min(i + 1, n), 0, -1):
                for score, count in ways[k - 1].items():
                    ways[k][score + rank] += count
        extreme = sum(c for s, c in ways[n].items() if abs(s - center) >= distance)
        return extreme / math.comb(total, n)
    variance = n * m / 12 * (total + 1 - tie_sum / (total * (total - 1)))
    return math.erfc((distance - 1) / math.sqrt(8 * variance))  # continuity correction


def compare_samples(old, new, alpha=0.05):
    before, after = median(old), median(new)
    p = mann_whitney_u(old, new)
    delta = 100 * (after / before - 1) if before else None
    change = "n/a" if delta is None else f"{delta:+.1f}%"
    return dict(old=before, new=after, delta_pct=delta, p=p,
                change="~" if p >= alpha else change)


def bootstrap_ci(old, new):
    """Reproducible 95% percentile interval for the median difference in native units."""
    rng = random.Random(0)
    diffs = [
        median(rng.choices(new, k=len(new))) - median(rng.choices(old, k=len(old)))
        for _ in range(2000)
    ]
    return [percentile(diffs, q) for q in (0.025, 0.975)]


def parse_line(line):
    fields = line.split()
    if (len(fields) < 4 or len(fields) % 2 or not fields[0].startswith("Benchmark")
            or fields[3] != "ns/op"):
        raise ValueError(f"invalid benchmark line: {line}")
    return dict(name=fields[0][9:], n=int(fields[1]),
                metrics={u: float(v) for v, u in zip(fields[2::2], fields[3::2])})


def format_line(sample):
    metrics = sample["metrics"]
    units = ["ns/op", *(u for u in metrics if u != "ns/op")]
    pairs = " ".join(f"{metrics[u]:.15g} {u}" for u in units)
    return f"Benchmark{sample['name']} {sample.get('n', 1)} {pairs}"


UNITS = {
    "wall_ns": "ns/op", "ns_per_op": "ns/op", "B_per_op": "B/op",
    "bytes_per_op": "B/op", "allocs_per_op": "allocs/op",
    "rss_kib": "max_rss_KiB", "max_rss_kib": "max_rss_KiB",
    "text_bytes": "text_B", "bss_bytes": "bss_B",
}


def json_samples(data):
    for item in data["samples"]:
        if isinstance(item, (float, int)):
            item = {"ns_per_op": item}
        name = item.get("name") or item.get("benchmark") or data["suite"]
        metrics = {UNITS.get(k, k): v for k, v in item.get("metrics", item).items()
                   if k not in {"n", "N", "round", "iterations", "checksum", "index"}
                   and type(v) in (float, int)}
        yield dict(name=name, metrics=metrics)


def load_samples(path):
    raw = path.read_text()
    if raw.lstrip().startswith("{"):
        samples = json_samples(json.loads(raw))
    else:
        samples = (parse_line(s) for s in raw.splitlines() if s.startswith("Benchmark"))
    groups = defaultdict(list)
    for sample in samples:
        for unit, value in sample["metrics"].items():
            if not math.isfinite(value) or value < 0:
                raise ValueError(f"invalid {unit} value: {value}")
            groups[sample["name"], unit].append(value)
    return groups


def compare(old, new, alpha):
    rows = []
    by_unit = defaultdict(list)
    for name, unit in sorted(old.keys() & new.keys()):
        a, b = old[name, unit], new[name, unit]
        row = compare_samples(a, b, alpha)
        row.update(name=name, unit=unit, ci95=bootstrap_ci(a, b))
        for key, values in (("old", a), ("new", b)):
            row[key + "_iqr"] = percentile(values, .75) - percentile(values, .25)
        rows.append(row)
        by_unit[unit].append(row)
    if not rows:
        raise ValueError("no matching benchmark names and units")
    means = []
    for unit, group in by_unit.items():
        a = geomean(r["old"] for r in group)
        b = geomean(r["new"] for r in group)
        means.append(dict(unit=unit, old=a, new=b, delta_pct=100 * (b / a - 1) if a else None))
    return dict(alpha=alpha, rows=rows, geomean=means)


def table(headers, rows, markdown=False):
    lines = [headers, *rows]
    if markdown:
        lines.insert(1, ["---"] * len(headers))
        return "\n".join("| " + " | ".join(s.replace("|", r"\|").replace("\n", " ")
                                           for s in row) + " |" for row in lines)
    widths = [max(map(len, col)) for col in zip(*lines)]
    return "\n".join("  ".join(s.ljust(w) for s, w in zip(row, widths)).rstrip()
                     for row in lines)


def render(report, fmt):
    if fmt == "json":
        return json.dumps(report, indent=2, allow_nan=False)
    headers = ["Benchmark", "Unit", "Old (IQR)", "New (IQR)", "Change", "p-value", "95% CI (new-old)"]
    rows = []
    for r in report["rows"]:
        low, high = r["ci95"]
        rows.append([r["name"], r["unit"], f"{r['old']:.6g} ({r['old_iqr']:.4g})",
                     f"{r['new']:.6g} ({r['new_iqr']:.4g})", r["change"],
                     f"p={r['p']:.3g}", f"[{low:.4g}, {high:.4g}]"])
    for r in report["geomean"]:
        delta = r["delta_pct"]
        rows.append(["geomean", r["unit"], f"{r['old']:.6g}", f"{r['new']:.6g}",
                     "n/a" if delta is None else f"{delta:+.1f}%", "", ""])
    return table(headers, rows, fmt == "md")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("old", type=Path)
    parser.add_argument("new", type=Path)
    parser.add_argument("--format", choices=["text", "md", "json"], default="text")
    parser.add_argument("--alpha", type=float, default=.05)
    args = parser.parse_args(argv)
    if not 0 < args.alpha < 1:
        parser.error("alpha must be between 0 and 1")
    try:
        report = compare(load_samples(args.old), load_samples(args.new), args.alpha)
        print(render(report, args.format))
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
