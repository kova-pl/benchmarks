"""Statistical regression gates: anchor normalization, Welch's t-test, and Holm-Bonferroni."""

from __future__ import annotations

from dataclasses import dataclass
import math
import statistics
from typing import Dict, List, Optional, Sequence, Tuple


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


def welch_compare_samples(
    *,
    shard: str,
    baseline_target: str,
    experiment_target: str,
    base_ns: Sequence[float],
    exp_ns: Sequence[float],
    det_base: Optional[Dict[str, float]] = None,
    det_exp: Optional[Dict[str, float]] = None,
    det_threshold_pct: float = 0.5,
) -> WelchComparison:
    """Compare baseline vs experiment samples (positive delta_pct = slower experiment)."""
    n1, n2 = len(base_ns), len(exp_ns)
    if n1 < 2 or n2 < 2:
        raise ValueError("Welch t-test requires at least 2 observations per sample")

    m1 = statistics.fmean(base_ns)
    m2 = statistics.fmean(exp_ns)
    med1 = statistics.median(base_ns)
    med2 = statistics.median(exp_ns)
    v1 = statistics.variance(base_ns)
    v2 = statistics.variance(exp_ns)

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

    alerts: List[str] = []
    if det_base and det_exp:
        for key in ("alloc_count", "alloc_bytes", "text_bytes", "bss_bytes"):
            b_val = det_base.get(key)
            e_val = det_exp.get(key)
            if b_val and e_val is not None and b_val > 0:
                pct = ((e_val - b_val) / b_val) * 100.0
                if pct >= det_threshold_pct:
                    alerts.append(f"{key} +{pct:.2f}%")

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
        deterministic_alerts=tuple(alerts),
    )


def apply_holm_bonferroni_gate(
    comparisons: Sequence[WelchComparison],
    alpha: float = 0.01,
    min_regression_pct: float = 3.0,
) -> List[WelchComparison]:
    """Apply Holm-Bonferroni step-down adjustment and classify regressions.

    Follows Node.js compare-node-bench discipline: a wall-clock regression is
    flagged only when adjusted one-sided p <= alpha AND the entire 95% CI is
    slower than +min_regression_pct (or a deterministic size/alloc gate fires).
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
        if wall_regressed or det_regressed:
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
