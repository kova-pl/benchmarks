import unittest

from kovar_bench.zones import (
    ZoneQuote,
    estimate_stage_cost_usd,
    required_machines_for_stage,
    select_cheapest_zone,
)


class TestZones(unittest.TestCase):
    def test_right_sized_machines_per_stage(self) -> None:
        self.assertEqual(required_machines_for_stage("t0-t2", "x86_64"), ["c4d-standard-4"])
        self.assertEqual(required_machines_for_stage("t0-t2", "aarch64"), ["c4a-standard-4"])
        self.assertEqual(
            required_machines_for_stage("t3-net", "x86_64"),
            ["c4-standard-4-lssd", "c4-highcpu-8"],
        )
        self.assertEqual(
            required_machines_for_stage("t3-bigmem", "x86_64"),
            ["c4-standard-8", "c4-highcpu-8"],
        )

    def test_select_cheapest_single_zone_and_region_filter(self) -> None:
        global_cheapest = select_cheapest_zone(["c4d-standard-4"])
        self.assertEqual(global_cheapest.zone, "me-west1-b")

        us_central = select_cheapest_zone(["c4d-standard-4"], allowed_regions={"us-central1"})
        self.assertEqual(us_central.zone, "us-central1-a")

    def test_availability_callback_skips_unavailable_zone(self) -> None:
        picked = select_cheapest_zone(
            ["c4-standard-4-lssd", "c4-highcpu-8"],
            zone_availability_fn=lambda z, _: z != "me-west1-b",
        )
        self.assertEqual(picked.zone, "us-east1-b")

    def test_minimum_one_minute_billing_floor_and_cost(self) -> None:
        quote = ZoneQuote("us-central1-a", "us-central1", {"c4d-standard-4": 0.0754})
        cost_18m = estimate_stage_cost_usd(quote, ["c4d-standard-4"], duration_seconds=1080)
        self.assertAlmostEqual(cost_18m, 0.0237, places=3)
        cost_short = estimate_stage_cost_usd(quote, ["c4d-standard-4"], duration_seconds=5)
        self.assertGreater(cost_short, 0.0)


if __name__ == "__main__":
    unittest.main()
