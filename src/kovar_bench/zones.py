"""Lowest-price single-zone Spot VM selector and right-sized machine profiles."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Dict, Iterable, List, Optional, Sequence, Set


@dataclass(frozen=True)
class MachineSpec:
    machine_type: str
    vcpus: int
    memory_gib: int
    arch: str
    local_nvme_gib: int
    min_cpu_platform: Optional[str]


@dataclass(frozen=True)
class ZoneQuote:
    zone: str
    region: str
    hourly_usd: Dict[str, float]

    def bundle_hourly(self, machine_types: Sequence[str]) -> float:
        return sum(self.hourly_usd[m] for m in machine_types)


# Right-sized 4th-gen GCE machine profiles avoiding idle 16/32-vCPU waste.
MACHINE_CATALOG: Dict[str, MachineSpec] = {
    "c4d-standard-4": MachineSpec("c4d-standard-4", 4, 15, "x86_64", 0, "AMD Turin"),
    "c4-standard-4": MachineSpec("c4-standard-4", 4, 15, "x86_64", 0, "Intel Emerald Rapids"),
    "c4a-standard-4": MachineSpec("c4a-standard-4", 4, 16, "aarch64", 0, None),
    "c4-standard-4-lssd": MachineSpec("c4-standard-4-lssd", 4, 15, "x86_64", 375, "Intel Emerald Rapids"),
    "c4a-standard-4-lssd": MachineSpec("c4a-standard-4-lssd", 4, 16, "aarch64", 375, None),
    "c4-highcpu-8": MachineSpec("c4-highcpu-8", 8, 16, "x86_64", 0, "Intel Emerald Rapids"),
    "c4-standard-8": MachineSpec("c4-standard-8", 8, 30, "x86_64", 0, "Intel Emerald Rapids"),
}

# Reference Spot hourly rates (USD/hr) across low-cost GCE zones.
# Dynamic Cloud Billing SKU lookups can override these entries at runtime.
DEFAULT_SPOT_QUOTES: List[ZoneQuote] = [
    ZoneQuote(
        zone="us-central1-a",
        region="us-central1",
        hourly_usd={
            "c4d-standard-4": 0.0754,
            "c4-standard-4": 0.1183,
            "c4a-standard-4": 0.1071,
            "c4-standard-4-lssd": 0.1675,
            "c4a-standard-4-lssd": 0.1440,
            "c4-highcpu-8": 0.2036,
            "c4-standard-8": 0.2366,
        },
    ),
    ZoneQuote(
        zone="us-central1-b",
        region="us-central1",
        hourly_usd={
            "c4d-standard-4": 0.0754,
            "c4-standard-4": 0.1183,
            "c4a-standard-4": 0.1071,
            "c4-standard-4-lssd": 0.1675,
            "c4a-standard-4-lssd": 0.1440,
            "c4-highcpu-8": 0.2036,
            "c4-standard-8": 0.2366,
        },
    ),
    ZoneQuote(
        zone="us-east1-b",
        region="us-east1",
        hourly_usd={
            "c4d-standard-4": 0.0712,
            "c4-standard-4": 0.1120,
            "c4a-standard-4": 0.1018,
            "c4-standard-4-lssd": 0.1590,
            "c4a-standard-4-lssd": 0.1380,
            "c4-highcpu-8": 0.1940,
            "c4-standard-8": 0.2250,
        },
    ),
    ZoneQuote(
        zone="me-west1-b",
        region="me-west1",
        hourly_usd={
            "c4d-standard-4": 0.0408,
            "c4-standard-4": 0.0278,
            "c4a-standard-4": 0.0353,
            "c4-standard-4-lssd": 0.0450,
            "c4a-standard-4-lssd": 0.0353,
            "c4-highcpu-8": 0.0610,
            "c4-standard-8": 0.0850,
        },
    ),
]


def required_machines_for_stage(stage: str, arch: str) -> List[str]:
    """Return the exact right-sized VM shapes needed for an execution stage."""
    if stage == "t0-t2":
        return ["c4a-standard-4"] if arch == "aarch64" else ["c4d-standard-4"]
    if stage == "t3-net":
        sut = "c4a-standard-4-lssd" if arch == "aarch64" else "c4-standard-4-lssd"
        return [sut, "c4-highcpu-8"]
    if stage == "t3-bigmem":
        return ["c4-standard-8", "c4-highcpu-8"]
    raise ValueError(f"Unsupported stage: {stage}")


def select_cheapest_zone(
    machine_types: Sequence[str],
    quotes: Iterable[ZoneQuote] = DEFAULT_SPOT_QUOTES,
    allowed_regions: Optional[Set[str]] = None,
    zone_availability_fn: Optional[Callable[[str, Sequence[str]], bool]] = None,
) -> ZoneQuote:
    """Pick the single lowest-cost Spot zone supporting all requested machine types.

    All VMs within a stage are pinned to the returned single zone so intra-zone
    VPC traffic incurs $0 egress charges.
    """
    candidates: List[ZoneQuote] = []
    for quote in quotes:
        if allowed_regions and quote.region not in allowed_regions:
            continue
        if not all(m in quote.hourly_usd for m in machine_types):
            continue
        if zone_availability_fn and not zone_availability_fn(quote.zone, machine_types):
            continue
        candidates.append(quote)

    if not candidates:
        raise RuntimeError(
            f"No Spot zone satisfies machine types {list(machine_types)} "
            f"(allowed_regions={allowed_regions})"
        )

    return min(candidates, key=lambda q: (round(q.bundle_hourly(machine_types), 6), q.zone))


def estimate_stage_cost_usd(
    quote: ZoneQuote,
    machine_types: Sequence[str],
    duration_seconds: float,
    disk_gib_per_vm: int = 30,
) -> float:
    """Compute Spot VM + transient Hyperdisk Balanced boot disk cost for a stage."""
    billed_seconds = max(60.0, float(duration_seconds))
    hours = billed_seconds / 3600.0
    vm_cost = quote.bundle_hourly(machine_types) * hours
    # Hyperdisk Balanced space (~$0.00012/GiB-hr) deleted immediately on termination.
    disk_cost = len(machine_types) * disk_gib_per_vm * 0.00012 * hours
    return round(vm_cost + disk_cost, 4)
