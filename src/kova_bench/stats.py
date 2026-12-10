"""Statistical regression gates: anchor normalization, Welch's t-test, and Holm-Bonferroni."""

from __future__ import annotations

from dataclasses import dataclass
import math
import statistics
from typing import Dict, List, Mapping, Optional, Sequence, Tuple, Union

DETERMINISTIC_METRIC_KEYS: Tuple[str, ...] = (
    "alloc_count",
    "alloc_bytes",
    "text_bytes",
    "bss_bytes",
    "allocated_disk_bytes",
    "unique_inode_count",
)

INVERSE_DETERMINISTIC_METRIC_KEYS: Tuple[str, ...] = (
    "cas_hit_ratio",
    "cas_reuse_ratio",
)

NOISY_RESOURCE_METRIC_KEYS: Tuple[str, ...] = (
    "wall_ns",
    "simultaneous_tree_peak_rss_kib",
    "simultaneous_tree_peak_pss_kib",
    "os_write_bytes",
)


def _coerce_measured_float(value: object) -> Optional[float]:
    """Convert numeric observations to float while safely ignoring 'unsupported' and None."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        fval = float(value)
        return fval if math.isfinite(fval) else None
    if isinstance(value, str):
        stripped = value.strip()
        if not stripped or stripped.lower() == "unsupported":
            return None
        try:
            fval = float(stripped)
        except ValueError:
            return None
        return fval if math.isfinite(fval) else None
    return None


def filter_numeric_samples(values: Sequence[object]) -> List[float]:
    """Filter out None and 'unsupported' entries from a metric sample series."""
    out: List[float] = []
    for val in values:
        coerced = _coerce_measured_float(val)
        if coerced is not None:
            out.append(coerced)
    return out


@dataclass(frozen=True)
class ResourceMetricComparison:
    metric: str
    n_base: int
    n_exp: int
    median_base: float
    median_exp: float
    mean_delta_pct: float
    ci95_low_pct: float
    ci95_high_pct: float
    t_stat: float
    df: float
    p_one_sided: float
    regressed: bool
    status: str = "ok"


@dataclass(frozen=True)
class WelchComparison:
    shard: str
    baseline_target: str
    experiment_target: str
    n_base: int
    n_exp: int
    median_base_ns: float
    median_exp_ns: float
    normalized_speedup: float
    mean_delta_pct: float
    ci95_low_pct: float
    ci95_high_pct: float
    t_stat: float
    df: float
    p_one_sided: float
    p_adjusted: float = 1.0
    deterministic_alerts: Tuple[str, ...] = ()
    resource_alerts: Tuple[str, ...] = ()
    status: str = "ok"


def _betacf(a: float, b: float, x: float) -> float:
    """Continued fraction evaluation for regularized incomplete beta via Lentz's method."""
    max_iter = 200
    eps = 3.0e-14
    fpmin = 1.0e-300

    qab = a + b
    qap = a + 1.0
    qam = a - 1.0
    c = 1.0
    d = 1.0 - qab * x / qap
    if abs(d) < fpmin:
        d = fpmin
    d = 1.0 / d
    h = d

    for m in range(1, max_iter + 1):
        m2 = 2 * m
        aa = m * (b - m) * x / ((qam + m2) * (a + m2))
        d = 1.0 + aa * d
        if abs(d) < fpmin:
            d = fpmin
        c = 1.0 + aa / c
        if abs(c) < fpmin:
            c = fpmin
        d = 1.0 / d
        h *= d * c

        aa = -(a + m) * (qab + m) * x / ((a + m2) * (qap + m2))
        d = 1.0 + aa * d
        if abs(d) < fpmin:
            d = fpmin
        c = 1.0 + aa / c
        if abs(c) < fpmin:
            c = fpmin
        d = 1.0 / d
        delta = d * c
        h *= delta
        if abs(delta - 1.0) < eps:
            break
    return h


def regularized_incomplete_beta(a: float, b: float, x: float) -> float:
    """Compute I_x(a, b) for 0 <= x <= 1 using stdlib math.lgamma."""
    if x <= 0.0:
        return 0.0
    if x >= 1.0:
        return 1.0
    ln_bt = (
        math.lgamma(a + b)
        - math.lgamma(a)
        - math.lgamma(b)
        + a * math.log(x)
        + b * math.log(1.0 - x)
    )
    bt = math.exp(ln_bt)
    if x < (a + 1.0) / (a + b + 2.0):
        return bt * _betacf(a, b, x) / a
    return 1.0 - bt * _betacf(b, a, 1.0 - x) / b


def student_t_two_sided_p(abs_t: float, df: float) -> float:
    if abs_t == 0.0:
        return 1.0
    z = df / (df + abs_t * abs_t)
    return regularized_incomplete_beta(0.5 * df, 0.5, z)


def student_t_crit_95(df: float) -> float:
    """Two-sided 95% critical t-value (alpha=0.05) solved via bisection."""
    lo, hi = 0.0, 128.0
    while student_t_two_sided_p(hi, df) > 0.05:
        hi *= 2.0
    for _ in range(64):
        mid = 0.5 * (lo + hi)
        if student_t_two_sided_p(mid, df) > 0.05:
            lo = mid
        else:
            hi = mid
    return 0.5 * (lo + hi)


def _welch_core(
    base_vals: Sequence[float],
    exp_vals: Sequence[float],
) -> Tuple[int, int, float, float, float, float, float, float, float, float, float]:
    n1, n2 = len(base_vals), len(exp_vals)
    if n1 < 2 or n2 < 2:
        raise ValueError("Welch t-test requires at least 2 observations per sample")

    m1 = statistics.fmean(base_vals)
    m2 = statistics.fmean(exp_vals)
    med1 = statistics.median(base_vals)
    med2 = statistics.median(exp_vals)
    v1 = statistics.variance(base_vals)
    v2 = statistics.variance(exp_vals)

    se_sq = (v1 / n1) + (v2 / n2)
    diff = m2 - m1
    mean_delta_pct = (diff / m1) * 100.0 if m1 > 0 else 0.0
    speedup = (med1 / med2) if med2 > 0 else 1.0

    if se_sq <= 0.0:
        t_stat = 0.0 if diff == 0.0 else math.copysign(1e9, diff)
        df = float(n1 + n2 - 2)
        p_one = 0.0 if diff > 0.0 else 1.0
        ci_low_pct = mean_delta_pct
        ci_high_pct = mean_delta_pct
    else:
        se = math.sqrt(se_sq)
        t_stat = diff / se
        denom = ((v1 / n1) ** 2) / (n1 - 1) + ((v2 / n2) ** 2) / (n2 - 1)
        df = (se_sq ** 2) / denom if denom > 0 else float(n1 + n2 - 2)
        p_two = student_t_two_sided_p(abs(t_stat), df)
        p_one = 0.5 * p_two if t_stat > 0 else 1.0 - 0.5 * p_two
        t_crit = student_t_crit_95(df)
        margin = t_crit * se
        ci_low_pct = ((diff - margin) / m1) * 100.0 if m1 > 0 else 0.0
        ci_high_pct = ((diff + margin) / m1) * 100.0 if m1 > 0 else 0.0

    return n1, n2, med1, med2, speedup, mean_delta_pct, ci_low_pct, ci_high_pct, t_stat, df, p_one


def evaluate_deterministic_alerts(
    det_base: Optional[Mapping[str, object]],
    det_exp: Optional[Mapping[str, object]],
    det_threshold_pct: float = 0.5,
) -> Tuple[str, ...]:
    """Evaluate strict deterministic byte/count/inode regression gates while ignoring 'unsupported'."""
    if not det_base or not det_exp:
        return ()
    alerts: List[str] = []
    for key in DETERMINISTIC_METRIC_KEYS:
        b_val = _coerce_measured_float(det_base.get(key))
        e_val = _coerce_measured_float(det_exp.get(key))
        if b_val is not None and e_val is not None and b_val > 0:
            pct = ((e_val - b_val) / b_val) * 100.0
            if pct >= det_threshold_pct:
                alerts.append(f"{key} +{pct:.2f}%")
    for key in INVERSE_DETERMINISTIC_METRIC_KEYS:
        b_val = _coerce_measured_float(det_base.get(key))
        e_val = _coerce_measured_float(det_exp.get(key))
        if b_val is not None and e_val is not None and b_val > 0:
            drop_pct = ((b_val - e_val) / b_val) * 100.0
            if drop_pct >= det_threshold_pct:
                alerts.append(f"{key} -{drop_pct:.2f}%")
    return tuple(alerts)


def compare_resource_samples(
    resource_base: Optional[Mapping[str, Sequence[object]]],
    resource_exp: Optional[Mapping[str, Sequence[object]]],
    *,
    alpha: float = 0.01,
    min_regression_pct: float = 3.0,
    metrics: Sequence[str] = NOISY_RESOURCE_METRIC_KEYS,
) -> Dict[str, ResourceMetricComparison]:
    """Compare noisy OS resource metrics via Welch's t-test + 95% CI, ignoring 'unsupported' values."""
    if not resource_base or not resource_exp:
        return {}

    comparisons: Dict[str, ResourceMetricComparison] = {}
    for key in metrics:
        if key not in resource_base and key not in resource_exp:
            continue
        b_vals = filter_numeric_samples(resource_base.get(key, ()))
        e_vals = filter_numeric_samples(resource_exp.get(key, ()))
        if len(b_vals) < 2 or len(e_vals) < 2:
            comparisons[key] = ResourceMetricComparison(
                metric=key,
                n_base=len(b_vals),
                n_exp=len(e_vals),
                median_base=0.0,
                median_exp=0.0,
                mean_delta_pct=0.0,
                ci95_low_pct=0.0,
                ci95_high_pct=0.0,
                t_stat=0.0,
                df=0.0,
                p_one_sided=1.0,
                regressed=False,
                status="unsupported",
            )
            continue

        n1, n2, med1, med2, _, mean_delta_pct, ci_low_pct, ci_high_pct, t_stat, df, p_one = _welch_core(
            b_vals, e_vals
        )
        m1 = statistics.fmean(b_vals)
        regressed = bool(m1 > 0 and p_one <= alpha and ci_low_pct >= min_regression_pct)
        if regressed:
            status = "regression"
        elif m1 > 0 and p_one <= alpha and mean_delta_pct >= min_regression_pct:
            status = "warning"
        elif m1 > 0 and ci_high_pct <= -min_regression_pct:
            status = "improved"
        else:
            status = "ok"

        comparisons[key] = ResourceMetricComparison(
            metric=key,
            n_base=n1,
            n_exp=n2,
            median_base=med1,
            median_exp=med2,
            mean_delta_pct=round(mean_delta_pct, 3),
            ci95_low_pct=round(ci_low_pct, 3),
            ci95_high_pct=round(ci_high_pct, 3),
            t_stat=round(t_stat, 4),
            df=round(df, 2),
            p_one_sided=p_one,
            regressed=regressed,
            status=status,
        )
    return comparisons


def welch_compare_samples(
    *,
    shard: str,
    baseline_target: str,
    experiment_target: str,
    base_ns: Sequence[float],
    exp_ns: Sequence[float],
    det_base: Optional[Mapping[str, Union[float, int, str, None]]] = None,
    det_exp: Optional[Mapping[str, Union[float, int, str, None]]] = None,
    det_threshold_pct: float = 0.5,
    resource_base: Optional[Mapping[str, Sequence[object]]] = None,
    resource_exp: Optional[Mapping[str, Sequence[object]]] = None,
    resource_alpha: float = 0.01,
    resource_min_regression_pct: float = 3.0,
) -> WelchComparison:
    """Compare baseline vs experiment samples (positive delta_pct = slower experiment)."""
    clean_base = filter_numeric_samples(base_ns)
    clean_exp = filter_numeric_samples(exp_ns)
    n1, n2, med1, med2, speedup, mean_delta_pct, ci_low_pct, ci_high_pct, t_stat, df, p_one = _welch_core(
        clean_base, clean_exp
    )

    det_alerts = evaluate_deterministic_alerts(det_base, det_exp, det_threshold_pct=det_threshold_pct)

    res_comps = compare_resource_samples(
        resource_base,
        resource_exp,
        alpha=resource_alpha,
        min_regression_pct=resource_min_regression_pct,
        metrics=("simultaneous_tree_peak_rss_kib", "simultaneous_tree_peak_pss_kib", "os_write_bytes"),
    )
    res_alerts = tuple(
        f"{name} +{comp.mean_delta_pct:.2f}% (95% CI [{comp.ci95_low_pct:+.2f}%, {comp.ci95_high_pct:+.2f}%])"
        for name, comp in res_comps.items()
        if comp.regressed
    )

    return WelchComparison(
        shard=shard,
        baseline_target=baseline_target,
        experiment_target=experiment_target,
        n_base=n1,
        n_exp=n2,
        median_base_ns=med1,
        median_exp_ns=med2,
        normalized_speedup=round(speedup, 4),
        mean_delta_pct=round(mean_delta_pct, 3),
        ci95_low_pct=round(ci_low_pct, 3),
        ci95_high_pct=round(ci_high_pct, 3),
        t_stat=round(t_stat, 4),
        df=round(df, 2),
        p_one_sided=p_one,
        deterministic_alerts=det_alerts,
        resource_alerts=res_alerts,
    )


def apply_holm_bonferroni_gate(
    comparisons: Sequence[WelchComparison],
    alpha: float = 0.01,
    min_regression_pct: float = 3.0,
) -> List[WelchComparison]:
    """Apply Holm-Bonferroni step-down adjustment and classify regressions.

    Follows Node.js compare-node-bench discipline: a wall-clock or noisy resource
    regression is flagged only when adjusted one-sided p <= alpha AND the entire
    95% CI is slower/larger than +min_regression_pct, while deterministic byte,
    allocation, and unique-inode gates fire at det_threshold_pct (0.5%).
    """
    m = len(comparisons)
    if m == 0:
        return []

    indexed = sorted(enumerate(comparisons), key=lambda item: item[1].p_one_sided)
    adjusted = [1.0] * m
    running_max = 0.0

    for rank, (orig_idx, comp) in enumerate(indexed):
        factor = m - rank
        p_adj = min(1.0, comp.p_one_sided * factor)
        running_max = max(running_max, p_adj)
        adjusted[orig_idx] = running_max

    results: List[WelchComparison] = []
    for idx, comp in enumerate(comparisons):
        p_adj = adjusted[idx]
        wall_regressed = p_adj <= alpha and comp.ci95_low_pct >= min_regression_pct
        det_regressed = len(comp.deterministic_alerts) > 0
        res_regressed = len(comp.resource_alerts) > 0
        if wall_regressed or det_regressed or res_regressed:
            status = "regression"
        elif p_adj <= alpha and comp.mean_delta_pct >= min_regression_pct:
            status = "warning"
        elif comp.ci95_high_pct <= -min_regression_pct:
            status = "improved"
        else:
            status = "ok"

        results.append(
            WelchComparison(
                **{
                    **comp.__dict__,
                    "p_adjusted": round(p_adj, 6),
                    "status": status,
                }
            )
        )
    return results



@dataclass(frozen=True)
class ThreePointAnchorSummary:
    shard: str
    anchor_base: str
    anchor_prev: str
    head_tag: str
    base_median_ns: float
    prev_vs_base_ratio: Optional[float]
    head_vs_base_ratio: float
    head_vs_prev_ratio: Optional[float]


def normalize_three_point_anchors(
    *,
    shard: str,
    samples_by_target: Mapping[str, Sequence[object]],
    anchor_base: str = "v0.4.3",
    anchor_prev: str = "",
    head_tag: str = "HEAD",
) -> ThreePointAnchorSummary:
    """Compute co-scheduled 3-way ABBA longitudinal ratios (anchor_base, anchor_prev, HEAD)."""
    base_key = anchor_base if ":" in anchor_base else f"kova:{anchor_base}"
    head_key = head_tag if ":" in head_tag else f"kova:{head_tag}"
    prev_key = (anchor_prev if ":" in anchor_prev else f"kova:{anchor_prev}") if anchor_prev else ""

    base_vals = filter_numeric_samples(samples_by_target.get(base_key, ()))
    head_vals = filter_numeric_samples(samples_by_target.get(head_key, ()))
    if not base_vals or not head_vals:
        raise ValueError(f"Missing baseline ({base_key}) or head ({head_key}) samples for shard {shard}")

    base_med = statistics.median(base_vals)
    head_med = statistics.median(head_vals)
    if base_med <= 0:
        raise ValueError("anchor_base median wall_ns must be positive")

    prev_vs_base: Optional[float] = None
    head_vs_prev: Optional[float] = None
    if prev_key and prev_key in samples_by_target:
        prev_vals = filter_numeric_samples(samples_by_target.get(prev_key, ()))
        if prev_vals:
            prev_med = statistics.median(prev_vals)
            prev_vs_base = round(prev_med / base_med, 4)
            if prev_med > 0:
                head_vs_prev = round(head_med / prev_med, 4)

    return ThreePointAnchorSummary(
        shard=shard,
        anchor_base=base_key,
        anchor_prev=prev_key,
        head_tag=head_key,
        base_median_ns=base_med,
        prev_vs_base_ratio=prev_vs_base,
        head_vs_base_ratio=round(head_med / base_med, 4),
        head_vs_prev_ratio=head_vs_prev,
    )
