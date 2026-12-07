"""Smoke tests for the migrated T1-D error/observability suite."""

from __future__ import annotations

import importlib.util
from pathlib import Path
import sys
import unittest


REPO_ROOT = Path(__file__).resolve().parents[1]
SUITE = REPO_ROOT / "workloads" / "t1d-err-obs-overhead"
RUNNER = SUITE / "run.py"


def load_runner():
    spec = importlib.util.spec_from_file_location("t1d_runner_test", RUNNER)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


class TestT1dErrObsOverhead(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.runner = load_runner()

    def test_closed_form_and_smoke_contract(self) -> None:
        runner = self.runner
        self.assertEqual(runner.expected_counts(200_000, 10), (180_000, 20_000))
        self.assertEqual(runner.expected_checksum(200_000, 10), 54_003_710_000)
        args = runner.parse_args(["--smoke", "--out-dir", "/tmp/t1d"])
        config = runner.configuration_for(args)
        self.assertEqual(config["measured_rounds"], 1)
        self.assertEqual(config["warmup_rounds"], 1)
        self.assertEqual(config["error_calls"], runner.SMOKE_ERROR_CALLS)
        self.assertEqual(config["http_requests"], runner.SMOKE_HTTP_REQUESTS)

    def test_frame_crc_rejects_tampering(self) -> None:
        runner = self.runner
        frame = runner.encode_frame(7, b"payload", flags=3, request_id=19)
        decoded = runner.decode_frame(frame)
        self.assertEqual(
            (decoded.opcode, decoded.flags, decoded.request_id, decoded.payload),
            (7, 3, 19, b"payload"),
        )
        damaged = bytearray(frame)
        damaged[-1] ^= 1
        with self.assertRaisesRegex(ValueError, "CRC"):
            runner.decode_frame(bytes(damaged))

    def test_migration_metadata(self) -> None:
        runner = self.runner
        self.assertEqual(runner.SOURCE_SUITE, "b12_err_obs_overhead")
        self.assertEqual(runner.DESTINATION_WORKLOAD, "t1d-err-obs-overhead")
        self.assertEqual(runner.SOURCE_COMMIT, "281da163028bd9f989a53b0c2fe876668db90821")


if __name__ == "__main__":
    unittest.main()
