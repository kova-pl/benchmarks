"""Thin, testable wrapper over gcloud CLI for Spot VMs, placement policies, and GCS."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
import shlex
import subprocess
from typing import Dict, List, Optional, Sequence


@dataclass
class GCloudRunner:
    project: str
    bucket: str
    dry_run: bool = False
    recorded_commands: List[List[str]] = field(default_factory=list)

    @property
    def clean_bucket(self) -> str:
        return self.bucket.removeprefix("gs://").strip("/")

    def exec(self, args: Sequence[str], check: bool = True) -> subprocess.CompletedProcess[str]:
        cmd = list(args)
        self.recorded_commands.append(cmd)
        if self.dry_run:
            printable = " ".join(shlex.quote(part) for part in cmd)
            print(f"[dry-run] {printable}")
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
        return subprocess.run(cmd, check=check, text=True, capture_output=True)

    def object_exists(self, gcs_uri: str) -> bool:
        if self.dry_run:
            return False
        res = self.exec(["gcloud", "storage", "ls", gcs_uri, f"--project={self.project}"], check=False)
        return res.returncode == 0

    def stage_suite_bundle(self, local_zst: Path, cache_uri: str, run_uri: str) -> None:
        """Upload suite bundle once by SHA-256, then server-side copy into run prefix."""
        if not self.object_exists(cache_uri):
            self.exec(["gcloud", "storage", "cp", str(local_zst), cache_uri, f"--project={self.project}"])
        self.exec(["gcloud", "storage", "cp", cache_uri, run_uri, f"--project={self.project}"])

    def run_prefix(self, run_id: str) -> str:
        return f"gs://{self.clean_bucket}/runs/{run_id}"

    def list_run_objects(self, run_id: str) -> set[str]:
        cmd = ["gcloud", "storage", "ls", f"{self.run_prefix(run_id)}/**", f"--project={self.project}"]
        res = self.exec(cmd, check=False)
        if res.returncode:
            if res.stderr.strip() == "ERROR: (gcloud.storage.ls) One or more URLs matched no objects.":
                return set()
            raise subprocess.CalledProcessError(res.returncode, cmd, res.stdout, res.stderr)
        return set(res.stdout.splitlines())

    def check_zone_supports_machines(self, zone: str, machine_types: Sequence[str]) -> bool:
        if self.dry_run:
            return True
        flt = "name:(" + " ".join(machine_types) + ")"
        res = self.exec(
            [
                "gcloud",
                "compute",
                "machine-types",
                "list",
                f"--project={self.project}",
                f"--zones={zone}",
                f"--filter={flt}",
                "--format=value(name)",
            ],
            check=False,
        )
        if res.returncode != 0:
            return False
        found = {line.strip() for line in res.stdout.splitlines() if line.strip()}
        return all(m in found for m in machine_types)

    def create_compact_policy(self, policy_name: str, region: str) -> None:
        self.exec(
            [
                "gcloud",
                "compute",
                "resource-policies",
                "create",
                "group-placement",
                policy_name,
                f"--project={self.project}",
                f"--region={region}",
                "--collocation=COLLOCATED",
            ]
        )

    def delete_compact_policy(self, policy_name: str, region: str) -> None:
        self.exec(
            [
                "gcloud",
                "compute",
                "resource-policies",
                "delete",
                policy_name,
                f"--project={self.project}",
                f"--region={region}",
                "--quiet",
            ],
            check=False,
        )

    def create_spot_vm(
        self,
        *,
        name: str,
        zone: str,
        machine_type: str,
        arch: str,
        startup_script: Path,
        metadata: Dict[str, str],
        max_run_seconds: int = 2700,
        min_cpu_platform: Optional[str] = None,
        placement_policy: Optional[str] = None,
        boot_disk_gib: int = 30,
    ) -> None:
        image_family = "ubuntu-2404-lts-arm64" if arch == "aarch64" else "ubuntu-2404-lts-amd64"
        # Metadata values can contain comma-separated tags, languages and corpora.
        meta_pairs = "~".join(f"{k}={v}" for k, v in sorted(metadata.items()) if v != "")

        cmd = [
            "gcloud",
            "compute",
            "instances",
            "create",
            name,
            f"--project={self.project}",
            f"--zone={zone}",
            f"--machine-type={machine_type}",
            "--provisioning-model=SPOT",
            "--instance-termination-action=DELETE",
            "--maintenance-policy=TERMINATE",
            f"--max-run-duration={max_run_seconds}s",
            f"--image-family={image_family}",
            "--image-project=ubuntu-os-cloud",
            "--boot-disk-type=hyperdisk-balanced",
            f"--boot-disk-size={boot_disk_gib}GB",
            "--network-interface=nic-type=GVNIC,stack-type=IPV4_ONLY",
            "--scopes=https://www.googleapis.com/auth/devstorage.read_write",
            f"--metadata-from-file=startup-script={startup_script}",
        ]
        if meta_pairs:
            cmd.append(f"--metadata=^~^{meta_pairs}")
        if min_cpu_platform:
            cmd.append(f"--min-cpu-platform={min_cpu_platform}")
        if placement_policy:
            cmd.append(f"--resource-policies={placement_policy}")

        self.exec(cmd)

    def get_internal_ip(self, name: str, zone: str) -> str:
        if self.dry_run:
            return "192.0.2.10"
        res = self.exec(
            [
                "gcloud",
                "compute",
                "instances",
                "describe",
                name,
                f"--project={self.project}",
                f"--zone={zone}",
                "--format=get(networkInterfaces[0].networkIP)",
            ]
        )
        return res.stdout.strip()

    def run_ssh_shard(self, name: str, zone: str, remote_command: str) -> int:
        res = self.exec(
            [
                "gcloud",
                "compute",
                "ssh",
                name,
                f"--project={self.project}",
                f"--zone={zone}",
                "--tunnel-through-iap",
                "--command",
                remote_command,
            ],
            check=False,
        )
        return res.returncode

    def delete_instances(self, names: Sequence[str], zone: str) -> None:
        if not names:
            return
        self.exec(
            [
                "gcloud",
                "compute",
                "instances",
                "delete",
                *names,
                f"--project={self.project}",
                f"--zone={zone}",
                "--quiet",
            ],
            check=False,
        )
