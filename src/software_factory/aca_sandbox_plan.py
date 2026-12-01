"""Pure, side-effect-free plan validation for the first ACA Sandbox pilot.

This module never authenticates to Azure or creates resources. It requires
subscription region eligibility, an immutable image digest, explicit regional
rates, and an approved maximum spend before it returns a plan.
"""
from __future__ import annotations

import hashlib
import json
import re
from datetime import date
from urllib.parse import urlsplit
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Any, Iterable

_SUPPORTED_REGIONS = frozenset(
    {
        "australiaeast", "austriaeast", "brazilsouth", "canadacentral",
        "canadaeast", "centralindia", "centralus", "chilecentral",
        "eastasia", "eastus", "eastus2", "francecentral",
        "germanywestcentral", "indonesiacentral", "italynorth",
        "japaneast", "japanwest", "koreacentral", "malaysiawest",
        "mexicocentral", "newzealandnorth", "northcentralus",
        "northeurope", "norwayeast", "polandcentral",
        "southafricanorth", "southcentralus", "southindia",
        "southeastasia", "spaincentral", "swedencentral",
        "switzerlandnorth", "uaenorth", "uksouth", "ukwest",
        "westcentralus", "westeurope", "westus", "westus2", "westus3",
    }
)
_IMAGE_DIGEST = re.compile(r"^sha256:[0-9a-f]{64}$")
_MAX_PILOT_SECONDS = 600


def _decimal(value: Decimal | str, label: str) -> Decimal:
    if isinstance(value, bool) or not isinstance(value, (Decimal, str)):
        raise ValueError(f"{label} must be a finite non-negative decimal")
    try:
        parsed = value if isinstance(value, Decimal) else Decimal(value)
    except (InvalidOperation, TypeError, ValueError) as error:
        raise ValueError(f"{label} must be a finite non-negative decimal") from error
    if not parsed.is_finite() or parsed < 0:
        raise ValueError(f"{label} must be a finite non-negative decimal")
    return parsed


@dataclass(frozen=True)
class SandboxTier:
    name: str
    vcpu: Decimal
    memory_gib: Decimal
    disk_gib: Decimal


TIERS = {
    "XS": SandboxTier("XS", Decimal("0.25"), Decimal("0.5"), Decimal("5")),
    "S": SandboxTier("S", Decimal("0.5"), Decimal("1"), Decimal("10")),
    "M": SandboxTier("M", Decimal("1"), Decimal("2"), Decimal("20")),
    "L": SandboxTier("L", Decimal("2"), Decimal("4"), Decimal("40")),
    "XL": SandboxTier("XL", Decimal("4"), Decimal("8"), Decimal("80")),
}


@dataclass(frozen=True)
class SandboxCostRates:
    """Rates must come from the current Azure pricing source for the chosen region."""

    vcpu_second_usd: Decimal
    gib_second_usd: Decimal
    storage_gib_month_usd: Decimal = Decimal("0")

    def __post_init__(self) -> None:
        for name in ("vcpu_second_usd", "gib_second_usd", "storage_gib_month_usd"):
            object.__setattr__(self, name, _decimal(getattr(self, name), name))
        if self.vcpu_second_usd <= 0 or self.gib_second_usd <= 0:
            raise ValueError("compute rates must be greater than zero")


def build_aca_sandbox_plan(
    *,
    region: str,
    subscription_allowed_regions: Iterable[str],
    image_reference: str,
    image_digest: str,
    tier_name: str,
    max_runtime_seconds: int,
    rates: SandboxCostRates,
    max_cost_usd: Decimal | str,
    pricing_source_url: str,
    pricing_checked_on: str,
    image_storage_gib: Decimal | str = Decimal("0"),
    image_retention_hours: int = 0,
) -> dict[str, Any]:
    """Validate and estimate a one-sandbox, default-deny pilot without side effects."""
    normalized_region = region.strip().lower() if isinstance(region, str) else ""
    if isinstance(subscription_allowed_regions, (str, bytes)):
        raise ValueError("subscription_allowed_regions must be an iterable of region names")
    allowed = {
        item.strip().lower()
        for item in subscription_allowed_regions
        if isinstance(item, str) and item.strip()
    }
    if normalized_region not in _SUPPORTED_REGIONS:
        raise ValueError("region is not in the current ACA Sandboxes supported-region list")
    if normalized_region not in allowed:
        raise ValueError("region is not allowed by the selected Azure subscription")
    if not isinstance(image_reference, str) or not image_reference.strip():
        raise ValueError("image_reference must be a non-empty immutable image reference")
    if not isinstance(image_digest, str) or not _IMAGE_DIGEST.fullmatch(image_digest):
        raise ValueError("image_digest must be a lowercase sha256:<64 hex> digest")
    if not image_reference.strip().endswith("@" + image_digest):
        raise ValueError("image_reference must end with @ and the exact pinned image_digest")
    if tier_name not in TIERS:
        raise ValueError(f"tier_name must be one of {', '.join(TIERS)}")
    if type(max_runtime_seconds) is not int or not 1 <= max_runtime_seconds <= _MAX_PILOT_SECONDS:
        raise ValueError(f"max_runtime_seconds must be between 1 and {_MAX_PILOT_SECONDS}")
    if type(image_retention_hours) is not int or not 0 <= image_retention_hours <= 24:
        raise ValueError("image_retention_hours must be between 0 and 24")
    image_size = _decimal(image_storage_gib, "image_storage_gib")
    if rates.storage_gib_month_usd <= 0:
        raise ValueError("storage_gib_month_usd must be greater than zero for a custom image")
    if not Decimal("0") < image_size <= Decimal("100"):
        raise ValueError("image_storage_gib must be greater than 0 and at most 100 GiB")
    if not 1 <= image_retention_hours <= 24:
        raise ValueError("image_retention_hours must be between 1 and 24 for a retained custom image")
    if not isinstance(rates, SandboxCostRates):
        raise ValueError("rates must be a SandboxCostRates instance")

    try:
        pricing_url = urlsplit(pricing_source_url) if isinstance(pricing_source_url, str) else None
        pricing_port = pricing_url.port if pricing_url is not None else None
    except ValueError as error:
        raise ValueError("pricing_source_url must be a valid HTTPS Microsoft Azure pricing URL") from error
    if (
        pricing_url is None
        or pricing_url.scheme != "https"
        or pricing_url.hostname not in {"azure.microsoft.com", "sandboxes.azure.com", "learn.microsoft.com"}
        or pricing_url.username is not None
        or pricing_url.password is not None
        or pricing_port is not None
    ):
        raise ValueError("pricing_source_url must be an HTTPS Microsoft Azure pricing/documentation URL")
    if not isinstance(pricing_checked_on, str) or not re.fullmatch(r"\\d{4}-\\d{2}-\\d{2}", pricing_checked_on):
        raise ValueError("pricing_checked_on must use YYYY-MM-DD")
    try:
        pricing_date = date.fromisoformat(pricing_checked_on)
    except (TypeError, ValueError) as error:
        raise ValueError("pricing_checked_on must use YYYY-MM-DD") from error
    pricing_age_days = (date.today() - pricing_date).days
    if not 0 <= pricing_age_days <= 7:
        raise ValueError("pricing_checked_on must be today or within the last 7 days")

    ceiling = _decimal(max_cost_usd, "max_cost_usd")
    if ceiling <= 0:
        raise ValueError("max_cost_usd must be greater than zero")

    tier = TIERS[tier_name]
    seconds = Decimal(max_runtime_seconds)
    compute = (
        tier.vcpu * rates.vcpu_second_usd * seconds
        + tier.memory_gib * rates.gib_second_usd * seconds
    )
    # The sandbox's ephemeral OS disk is not billed as persistent storage.
    # Estimate only the retained custom disk image, snapshot, or volume data.
    storage = (
        image_size
        * rates.storage_gib_month_usd
        * Decimal(image_retention_hours)
        / Decimal(24 * 30)
    )
    estimated = compute + storage
    if estimated > ceiling:
        raise ValueError(
            f"estimated pilot cost USD {estimated:.8f} exceeds approved ceiling USD {ceiling:.8f}"
        )

    payload = {
        "schema_version": 1,
        "provider": "azure-container-apps-sandboxes",
        "region": normalized_region,
        "image_reference": image_reference.strip(),
        "image_digest": image_digest,
        "tier": {
            "name": tier.name,
            "vcpu": str(tier.vcpu),
            "memory_gib": str(tier.memory_gib),
            "disk_gib": str(tier.disk_gib),
        },
        "limits": {
            "max_runtime_seconds": max_runtime_seconds,
            "max_sandboxes": 1,
            "max_concurrent_sandboxes": 1,
            "image_storage_gib": str(image_size),
            "image_retention_hours": image_retention_hours,
        },
        "network": {
            "default_action": "Deny",
            "traffic_inspection": "Full",
            "rules": [],
            "vnet": False,
            "inbound_ports": [],
        },
        "identity": {"managed_identity": False, "secrets_in_guest": False},
        "persistence": {"volumes": [], "snapshots": False},
        "pricing_source_url": pricing_source_url,
        "pricing_checked_on": pricing_checked_on,
        "rates_usd": {
            "vcpu_second": str(rates.vcpu_second_usd),
            "gib_second": str(rates.gib_second_usd),
            "storage_gib_month": str(rates.storage_gib_month_usd),
        },
        "cost_estimate_usd": {
            "compute": f"{compute:.8f}",
            "storage": f"{storage:.8f}",
            "total": f"{estimated:.8f}",
            "planning_ceiling": f"{ceiling:.8f}",
            "included": ["sandbox compute", "retained custom image storage"],
            "excluded": ["taxes", "network or egress charges", "additional storage, snapshots, and volumes", "other Azure control-plane charges"],
        },
        "side_effects": False,
        "provisioning_authorized": False,
        "spend_cap_enforced": False,
    }
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    payload["plan_digest"] = "sha256:" + hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    return payload
