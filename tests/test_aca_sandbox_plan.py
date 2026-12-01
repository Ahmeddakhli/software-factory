from datetime import date
from decimal import Decimal

import pytest

from software_factory.aca_sandbox_plan import (
    SandboxCostRates,
    build_aca_sandbox_plan,
)

IMAGE_DIGEST = "sha256:" + "a" * 64
IMAGE = f"ghcr.io/example/factory-worker@{IMAGE_DIGEST}"


def rates():
    return SandboxCostRates(
        vcpu_second_usd=Decimal("0.00001"),
        gib_second_usd=Decimal("0.000002"),
        storage_gib_month_usd=Decimal("0.10"),
    )


def plan(**overrides):
    values = {
        "region": "uaenorth",
        "subscription_allowed_regions": {"uaenorth", "francecentral"},
        "image_reference": IMAGE,
        "image_digest": IMAGE_DIGEST,
        "tier_name": "XS",
        "max_runtime_seconds": 120,
        "rates": rates(),
        "max_cost_usd": Decimal("0.01"),
        "pricing_source_url": "https://azure.microsoft.com/pricing/calculator/",
        "pricing_checked_on": date.today().isoformat(),
        "image_storage_gib": Decimal("5"),
        "image_retention_hours": 1,
    }
    values.update(overrides)
    return build_aca_sandbox_plan(**values)


def test_plan_is_side_effect_free_and_defaults_to_strict_isolation():
    result = plan()
    assert result["provider"] == "azure-container-apps-sandboxes"
    assert result["region"] == "uaenorth"
    assert result["network"] == {
        "default_action": "Deny",
        "traffic_inspection": "Full",
        "rules": [],
        "vnet": False,
        "inbound_ports": [],
    }
    assert result["identity"] == {
        "managed_identity": False,
        "secrets_in_guest": False,
    }
    assert result["persistence"] == {"volumes": [], "snapshots": False}
    assert result["limits"]["max_sandboxes"] == 1
    assert result["limits"]["max_concurrent_sandboxes"] == 1
    assert result["side_effects"] is False
    assert result["provisioning_authorized"] is False
    assert result["spend_cap_enforced"] is False
    assert result["pricing_source_url"].startswith("https://azure.microsoft.com/")
    assert result["plan_digest"].startswith("sha256:")


def test_plan_requires_region_to_be_both_service_supported_and_subscription_allowed():
    with pytest.raises(ValueError, match="supported-region"):
        plan(region="denmarkeast")
    with pytest.raises(ValueError, match="not allowed by the selected Azure subscription"):
        plan(region="germanywestcentral", subscription_allowed_regions={"uaenorth"})


@pytest.mark.parametrize(
    "overrides,message",
    [
        ({"image_reference": "ubuntu"}, "image_reference"),
        ({"image_digest": "sha256:ABC"}, "image_digest"),
        ({"image_digest": "sha256:" + "b" * 64}, "end with @ and the exact pinned image_digest"),
        ({"tier_name": "2XL"}, "tier_name"),
        ({"max_runtime_seconds": 0}, "max_runtime_seconds"),
        ({"max_runtime_seconds": 601}, "max_runtime_seconds"),
        ({"max_runtime_seconds": True}, "max_runtime_seconds"),
        ({"image_retention_hours": 25}, "image_retention_hours"),
        ({"image_storage_gib": Decimal("0")}, "image_storage_gib"),
        ({"max_cost_usd": 0.01}, "max_cost_usd"),
        ({"max_cost_usd": "0"}, "max_cost_usd"),
        ({"pricing_source_url": "http://azure.microsoft.com/pricing"}, "pricing_source_url"),
        ({"pricing_checked_on": "2020-01-01"}, "within the last 7 days"),
    ],
)
def test_plan_rejects_unsafe_or_incomplete_configuration(overrides, message):
    with pytest.raises(ValueError, match=message):
        plan(**overrides)


def test_plan_refuses_estimated_cost_above_explicit_ceiling():
    with pytest.raises(ValueError, match="exceeds approved ceiling"):
        plan(max_cost_usd=Decimal("0.00000001"))


def test_plan_estimate_uses_decimal_arithmetic_and_storage_retention():
    result = plan(image_storage_gib=Decimal("5"), image_retention_hours=24, max_cost_usd=Decimal("0.02"))
    compute = Decimal(result["cost_estimate_usd"]["compute"])
    storage = Decimal(result["cost_estimate_usd"]["storage"])
    total = Decimal(result["cost_estimate_usd"]["total"])
    assert total == compute + storage
    assert storage == Decimal("0.01666667")


def test_plan_rejects_invalid_cost_rates():
    with pytest.raises(ValueError, match="vcpu_second_usd"):
        SandboxCostRates(
            vcpu_second_usd=Decimal("-1"),
            gib_second_usd=Decimal("0.1"),
        )
    with pytest.raises(ValueError, match="gib_second_usd"):
        SandboxCostRates(
            vcpu_second_usd=Decimal("0.1"),
            gib_second_usd=Decimal("NaN"),
        )


def test_plan_rejects_missing_rate_model_and_zero_storage_rate():
    with pytest.raises(ValueError, match="SandboxCostRates"):
        plan(rates={"vcpu_second_usd": "0.1"})
    zero_storage = SandboxCostRates(
        vcpu_second_usd=Decimal("0.1"),
        gib_second_usd=Decimal("0.1"),
        storage_gib_month_usd=Decimal("0"),
    )
    with pytest.raises(ValueError, match="storage_gib_month_usd"):
        plan(rates=zero_storage)
