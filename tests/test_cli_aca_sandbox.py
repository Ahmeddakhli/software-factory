import json

from software_factory.aca_sandbox_sdk_client import AcaSandboxSDKClient
from software_factory.cli import main


class FakeReadOnlySession:
    def __init__(self, verified):
        self.verified = verified
        self.closed = False
        self.calls = []

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, traceback):
        self.closed = True

    def verify_disk_image(self, disk_image_id, image_digest):
        self.calls.append((disk_image_id, image_digest))
        return self.verified


def test_sandbox_inspect_aca_is_read_only_and_reports_verified_image(monkeypatch, capsys):
    session = FakeReadOnlySession(True)
    received = {}

    def connect(cls, **kwargs):
        received.update(kwargs)
        return session

    monkeypatch.setattr(AcaSandboxSDKClient, "connect", classmethod(connect))

    result = main([
        "sandbox", "inspect-aca",
        "--region", "uaenorth",
        "--subscription-id", "subscription",
        "--resource-group", "factory-rg",
        "--sandbox-group", "factory-workers",
        "--disk-image-id", "/subscriptions/subscription/resourceGroups/factory-rg/providers/Microsoft.App/sandboxGroups/factory-workers/diskImages/worker",
        "--image-digest", "sha256:" + "a" * 64,
    ])

    report = json.loads(capsys.readouterr().out)
    assert result == 0
    assert received == {
        "region": "uaenorth",
        "subscription_id": "subscription",
        "resource_group": "factory-rg",
        "sandbox_group": "factory-workers",
    }
    assert session.calls == [(
        "/subscriptions/subscription/resourceGroups/factory-rg/providers/Microsoft.App/sandboxGroups/factory-workers/diskImages/worker",
        "sha256:" + "a" * 64,
    )]
    assert session.closed is True
    assert report["disk_image_verified"] is True
    assert report["resources_created"] is False
    assert report["project_code_executed"] is False
    assert report["network_egress_enabled"] is False


def test_sandbox_inspect_aca_returns_nonzero_when_image_is_not_verified(monkeypatch, capsys):
    session = FakeReadOnlySession(False)
    monkeypatch.setattr(
        AcaSandboxSDKClient,
        "connect",
        classmethod(lambda cls, **kwargs: session),
    )

    result = main([
        "sandbox", "inspect-aca",
        "--region", "uaenorth",
        "--subscription-id", "subscription",
        "--resource-group", "factory-rg",
        "--sandbox-group", "factory-workers",
        "--disk-image-id", "/subscriptions/subscription/resourceGroups/factory-rg/providers/Microsoft.App/sandboxGroups/factory-workers/diskImages/worker",
        "--image-digest", "sha256:" + "a" * 64,
    ])

    report = json.loads(capsys.readouterr().out)
    assert result == 2
    assert report["disk_image_verified"] is False
    assert report["resources_created"] is False
    assert session.closed is True
