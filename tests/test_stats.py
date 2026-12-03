import unittest

from kovar_bench.stats import (
    apply_holm_bonferroni_gate,
    student_t_crit_95,
    student_t_two_sided_p,
    welch_compare_samples,
)


class TestStats(unittest.TestCase):
    def test_student_t_known_quantiles(self) -> None:
        # Known two-sided 95% t critical values: df=10 -> 2.2281, df=20 -> 2.0860.
        self.assertAlmostEqual(student_t_crit_95(10.0), 2.2281, places=3)
        self.assertAlmostEqual(student_t_crit_95(20.0), 2.0860, places=3)
        self.assertAlmostEqual(student_t_two_sided_p(2.22813885, 10.0), 0.05, places=4)

    def test_welch_and_holm_bonferroni_regression_gate(self) -> None:
        # Clear +12% slowdown with tight variance -> must flag "regression".
        base = [100.0, 100.5, 99.8, 100.2, 99.9, 100.1, 100.3, 99.7, 100.0, 100.1]
        slow = [112.0, 112.4, 111.8, 112.1, 112.3, 111.9, 112.2, 112.0, 111.7, 112.5]
        c_reg = welch_compare_samples(
            shard="t2c-wire-serde",
            baseline_target="kovar:v0.4.3",
            experiment_target="kovar:HEAD",
            base_ns=base,
            exp_ns=slow,
        )

        # Tiny +0.4% noise -> must stay "ok".
        noisy = [100.4, 99.6, 101.0, 99.9, 100.8, 100.1, 99.7, 100.5, 100.3, 100.2]
        c_ok = welch_compare_samples(
            shard="t2a-bytes-utf8",
            baseline_target="kovar:v0.4.3",
            experiment_target="kovar:HEAD",
            base_ns=base,
            exp_ns=noisy,
        )

        # Zero wall regression, but +4% BSS bloat -> deterministic gate must flag "regression".
        c_det = welch_compare_samples(
            shard="t0-compiler-build",
            baseline_target="kovar:v0.4.3",
            experiment_target="kovar:HEAD",
            base_ns=base,
            exp_ns=base,
            det_base={"bss_bytes": 4096.0},
            det_exp={"bss_bytes": 4300.0},
        )

        gated = apply_holm_bonferroni_gate([c_reg, c_ok, c_det])
        self.assertEqual(gated[0].status, "regression")
        self.assertLessEqual(gated[0].p_adjusted, 0.001)
        self.assertEqual(gated[1].status, "ok")
        self.assertEqual(gated[2].status, "regression")
        self.assertIn("bss_bytes", gated[2].deterministic_alerts[0])


if __name__ == "__main__":
    unittest.main()
