"""Command-line interface for Software Factory."""

from __future__ import annotations

import argparse
from getpass import getpass
import json
import os
import sys
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path

from software_factory import service
from software_factory.manifest import diagnose_manifest, load_manifest
from software_factory.policy import load_policy, resolve_policy
from software_factory.dispatch import load_dispatch_contract
from software_factory.runtime import ExecutionResult, FixtureRuntime, runtime_status
from software_factory.coordinator import Coordinator, coordinator_status
from software_factory.models import ModelProviderDescriptor, ModelEgressBroker, model_route_status, route as model_route
from software_factory.inference import resource_aware_status
from software_factory.workforce import list_roles, plan_workforce
from software_factory.workforce_persistence import (
    get_workforce_plan, list_workforce_plans, persist_workforce_plan,
)
from software_factory.workforce_dispatch import prepare_dispatch_contract
from software_factory.workforce_status import workforce_status
from software_factory.workforce_lifecycle import (
    bind_dispatch_attempt,
    get_workforce_plan_lifecycle,
    record_delegation_completion,
)
from software_factory.context import build_context, context_builder_status
from software_factory.skills import skill_status, verify_inventory, write_inventory
from software_factory.spec_kit import inventory_scaffold, verify_inventory as verify_spec_kit_inventory
from software_factory.spec_kit_preview import preview_spec_kit_feature
from software_factory.spec_kit_mapping import validate_spec_kit_mapping
from software_factory.sdd_contracts import validate_sdd_artifact
from software_factory.sdd_preview import preview_sdd_bundle
from software_factory.sdd_revision_registry import (
    register_sdd_revision, list_sdd_revisions, get_sdd_revision,
    verify_sdd_revision_chain, get_sdd_revision_review_status,
)
from software_factory.aca_sandbox_plan import TIERS, SandboxCostRates, build_aca_sandbox_plan, validate_aca_sandbox_plan
from software_factory.aca_sandbox_canary import (
    AcaSandboxGACanary,
    AcaSandboxGroupSnapshotLoader,
    AcaSandboxGroupSnapshotVerifier,
    OwnerSignedImageAttestationVerifier,
    create_aca_sandbox_clients,
    sign_image_attestation,
)
from software_factory.sandbox import (
    attest_report_file,
    collect_host_fingerprint,
    create_owner_attestor,
    inspect_sandbox_environment,
    load_attestation_trust_store,
    sandbox_status,
    validate_report_file,
)
from software_factory.tool_gateway import tool_gateway_status
from software_factory.azure_sessions import AzureCodeInterpreterClient, AzureSessionConfig, UrllibTransport, azure_session_status
from software_factory.azure_canary import run_azure_code_interpreter_canary
from software_factory.azure_arm_pool_policy import AzureArmPoolPolicyVerifier, AzureCliTokenProvider
from software_factory.artifacts import ArtifactStore
from software_factory.backup import create_backup, create_backup_key, restore_backup
from software_factory.cloudflare_pages import CloudflarePagesError
from software_factory.owner_approval_identity import (
    OwnerApprovalIdentityError,
    create_owner_identity,
    owner_identity_status,
    sign_approval_decision,
)
from software_factory.workspace import WorkspaceSnapshotBuilder
from software_factory.github_source import GitHubAppInstallationTokenProvider, GitHubRepositorySourceProvider
from software_factory.project_source import ProjectSourceResolver
from software_factory.github_checks import GitHubActionsChecksRuntime
from software_factory.delivery import (
    authorize_delivery,
    draft_pr_payload,
    get_delivery_package,
    handoff_status,
    prepare_delivery,
)
from software_factory.verification import (
    list_verifications,
    record_fixture_verification,
    verification_gate,
    verifier_status,
)
from software_factory.review import (
    list_reviews,
    record_fixture_review,
    review_gate,
    reviewer_status,
)
from software_factory.readiness import readiness_status
from software_factory.deployment_store import (
    deployment_ledger_status,
    get_deployment_run,
    list_deployment_runs,
)
from software_factory.dispatch_store import (
    cancel_dispatch_attempt,
    create_dispatch_attempt,
    list_dispatch_attempts,
)


def _parse_scope(values: list[str]) -> dict[str, str]:
    scope: dict[str, str] = {}
    for value in values:
        key, separator, item = value.partition("=")
        if not separator or not key.strip() or not item.strip():
            raise ValueError("scope entries must use non-empty KEY=VALUE pairs")
        key = key.strip()
        if key in scope:
            raise ValueError(f"duplicate scope key: {key}")
        scope[key] = item.strip()
    return scope


def _default_database() -> Path:
    return Path.home() / ".software-factory" / "factory.sqlite3"


def _resolve_cli_file_path(path: Path) -> Path:
    """Confine CLI file arguments to the current working directory and reject symlinks."""
    raw_path = Path(path)
    root = Path.cwd().resolve()
    if raw_path.is_absolute():
        try:
            relative_path = raw_path.relative_to(root)
        except ValueError as error:
            raise ValueError("CLI file paths must remain within the current working directory") from error
    else:
        relative_path = raw_path
    if not relative_path.parts or any(part in {"..", ""} for part in relative_path.parts):
        raise ValueError("CLI file paths must not contain parent-directory traversal")

    candidate = root.joinpath(relative_path)
    current = root
    for part in relative_path.parts:
        current = current / part
        if current.is_symlink():
            raise ValueError("CLI file paths must not traverse symbolic links")
    resolved = candidate.resolve(strict=False)
    try:
        resolved.relative_to(root)
    except ValueError as error:
        raise ValueError("CLI file paths must remain within the current working directory") from error
    return resolved


def _prepare_new_cli_output_path(path: Path) -> Path:
    """Validate every path component before creating any output directories."""
    safe_path = _resolve_cli_file_path(path)
    if safe_path.exists() or safe_path.is_symlink():
        raise ValueError("CLI output path must be a new, non-symlink file")
    safe_path.parent.mkdir(parents=True, exist_ok=True)
    return _resolve_cli_file_path(safe_path)


def _load_json_object(path: Path, *, max_bytes: int = 64 * 1024) -> dict:
    safe_path = _resolve_cli_file_path(path)
    if safe_path.is_symlink() or not safe_path.is_file() or safe_path.stat().st_size > max_bytes:
        raise ValueError("JSON input must be a small regular non-symlink file")

    def unique_pairs(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("duplicate JSON object key")
            result[key] = value
        return result

    try:
        flags = os.O_RDONLY
        if hasattr(os, "O_NOFOLLOW"):
            flags |= os.O_NOFOLLOW
        file_descriptor = os.open(safe_path, flags)
        with os.fdopen(file_descriptor, "r", encoding="utf-8") as stream:
            if os.fstat(stream.fileno()).st_size > max_bytes:
                raise ValueError("JSON input must be a small regular non-symlink file")
            value = json.load(stream, object_pairs_hook=unique_pairs)
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as error:
        raise ValueError("JSON input is unreadable or invalid") from error
    if not isinstance(value, dict):
        raise ValueError("JSON input must contain an object")
    return value


def _write_new_json_file(path: Path, value: dict) -> None:
    safe_path = _resolve_cli_file_path(path)
    safe_path.parent.mkdir(parents=True, exist_ok=True)
    safe_path = _resolve_cli_file_path(safe_path)
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    try:
        # O_EXCL prevents overwrite; O_NOFOLLOW blocks a final-component symlink.
        file_descriptor = os.open(safe_path, flags, 0o600)
    except FileExistsError as error:
        raise ValueError("refusing to overwrite an existing or symlink output file") from error
    with os.fdopen(file_descriptor, "w", encoding="utf-8") as stream:
        json.dump(value, stream, ensure_ascii=False, indent=2)
        stream.write("\n")


def _confirm_approval_decision(approval_id: str, decision: str) -> None:
    """Require an interactive operator to confirm the exact approval identifier."""
    if not sys.stdin.isatty():
        raise ValueError(
            "approval decisions require an interactive terminal; "
            "non-interactive caller-asserted decisions are refused"
        )
    print(
        f"You are about to {decision.lower()} approval {approval_id}. "
        "This changes an authorization record."
    )
    confirmation = input("Type the complete approval ID to continue: ").strip()
    if confirmation != approval_id:
        raise ValueError("approval decision confirmation did not match the exact approval ID")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="sf", description="Software Factory CLI")
    parser.add_argument("--db", type=Path, default=_default_database(), help="Factory SQLite database")
    commands = parser.add_subparsers(dest="command", required=True)

    commands.add_parser("init", help="Initialize the local Factory database")
    commands.add_parser("readiness", help="Show unified read-only Factory readiness and blocking gates")

    backup = commands.add_parser("backup", help="Create authenticated encrypted local backups")
    backup_commands = backup.add_subparsers(dest="backup_command", required=True)
    backup_keygen = backup_commands.add_parser("keygen", help="Create a new owner-only 256-bit backup key")
    backup_keygen.add_argument("--key-file", type=Path, required=True)
    backup_create = backup_commands.add_parser("create", help="Create an encrypted full-instance backup")
    backup_create.add_argument("--artifact-store", type=Path, required=True)
    backup_create.add_argument("--key-file", type=Path, required=True)
    backup_create.add_argument("--output", type=Path, required=True)
    backup_restore = backup_commands.add_parser("restore", help="Restore a backup into a new directory")
    backup_restore.add_argument("--input", type=Path, required=True)
    backup_restore.add_argument("--key-file", type=Path, required=True)
    backup_restore.add_argument("--destination", type=Path, required=True)

    owner_identity = commands.add_parser("owner-identity", help="Manage passphrase-protected owner approval identity")
    owner_identity_commands = owner_identity.add_subparsers(dest="owner_identity_command", required=True)
    owner_identity_init = owner_identity_commands.add_parser("init", help="Create a local owner signing key and trust store")
    owner_identity_init.add_argument("--owner-id", required=True)
    owner_identity_init.add_argument("--private-key", type=Path, default=Path.home() / ".config/software-factory/owner-key.enc")
    owner_identity_init.add_argument("--trust-store", type=Path, default=Path.home() / ".config/software-factory/owner-trust.json")
    owner_identity_status_parser = owner_identity_commands.add_parser("status", help="Check local owner identity files")
    owner_identity_status_parser.add_argument("--owner-id", default=os.environ.get("SF_OWNER_ID"))
    owner_identity_status_parser.add_argument("--private-key", type=Path, default=Path(os.environ.get("SF_OWNER_KEY_FILE", str(Path.home() / ".config/software-factory/owner-key.enc"))))
    owner_identity_status_parser.add_argument("--trust-store", type=Path, default=Path(os.environ.get("SF_OWNER_TRUST_STORE", str(Path.home() / ".config/software-factory/owner-trust.json"))))

    deployment = commands.add_parser("deployment", help="Inspect persistent deployment runs")
    deployment_commands = deployment.add_subparsers(dest="deployment_command", required=True)
    deployment_commands.add_parser("status", help="Show deployment ledger and promotion readiness")
    deployment_list = deployment_commands.add_parser("list", help="List deployment runs for a project")
    deployment_list.add_argument("--project-id", required=True)
    deployment_list.add_argument("--environment", choices=("preview", "staging", "production"))
    deployment_show = deployment_commands.add_parser("show", help="Show one deployment run")
    deployment_show.add_argument("--deployment-id", required=True)
    deployment_plan = deployment_commands.add_parser("plan", help="Create a no-network static deployment approval plan")
    deployment_plan.add_argument("--artifact-dir", type=Path, required=True)
    deployment_plan.add_argument("--environment", choices=("preview", "staging", "production"), required=True)
    deployment_plan.add_argument("--branch", required=True)
    deployment_plan.add_argument("--commit-sha", required=True)
    deployment_plan.add_argument("--project-id", required=True)
    deployment_plan.add_argument("--work-item-id", required=True)
    deployment_plan.add_argument("--previous-deployment-id")
    deployment_deploy = deployment_commands.add_parser("deploy", help="Deploy a prebuilt static artifact through the qualified broker")
    deployment_deploy.add_argument("--artifact-dir", type=Path, required=True)
    deployment_deploy.add_argument("--environment", choices=("preview", "staging", "production"), required=True)
    deployment_deploy.add_argument("--branch", required=True)
    deployment_deploy.add_argument("--commit-sha", required=True)
    deployment_deploy.add_argument("--project-id", required=True)
    deployment_deploy.add_argument("--work-item-id", required=True)
    deployment_deploy.add_argument("--approval-id", required=True)
    deployment_deploy.add_argument("--previous-deployment-id")
    deployment_deploy.add_argument("--health-path", default="/")
    deployment_deploy.add_argument("--timeout-seconds", type=int, default=600)
    deployment_deploy.add_argument("--poll-interval-seconds", type=int, default=5)

    project = commands.add_parser("project", help="Manage registered projects")
    project_commands = project.add_subparsers(dest="project_command", required=True)
    add_project = project_commands.add_parser("add", help="Register a project")
    add_project.add_argument("--id", required=True)
    add_project.add_argument("--name", required=True)
    add_project.add_argument("--repository", required=True)
    project_commands.add_parser("list", help="List registered projects")
    validate_manifest = project_commands.add_parser(
        "validate-manifest", help="Validate a declarative project manifest"
    )
    validate_manifest.add_argument("--file", type=Path, required=True)
    diagnose_project = project_commands.add_parser(
        "diagnose", help="Inspect project onboarding completeness from a manifest"
    )
    diagnose_project.add_argument("--file", type=Path, required=True)

    work = commands.add_parser("work", help="Manage WorkItems")
    work_commands = work.add_subparsers(dest="work_command", required=True)
    create_work = work_commands.add_parser("create", help="Create a WorkItem")
    create_work.add_argument("--project", required=True)
    create_work.add_argument("--title", required=True)
    create_work.add_argument("--description", required=True)
    create_work.add_argument(
        "--acceptance-criteria",
        action="append",
        default=[],
        help="Acceptance criterion; repeat for multiple criteria",
    )
    transition_work = work_commands.add_parser(
        "transition", help="Move a WorkItem through an allowed lifecycle transition"
    )
    transition_work.add_argument("--id", required=True)
    transition_work.add_argument("--to", required=True)
    transition_work.add_argument("--expected-version", type=int, required=True)
    transition_work.add_argument("--reason")

    list_work = work_commands.add_parser("list", help="List WorkItems")
    list_work.add_argument("--project")

    approval = commands.add_parser("approval", help="Manage digest-bound operation approvals")
    approval_commands = approval.add_subparsers(dest="approval_command", required=True)
    request_approval = approval_commands.add_parser("request", help="Request an exact, expiring approval")
    request_approval.add_argument("--work-item", required=True)
    request_approval.add_argument("--action", required=True)
    request_approval.add_argument("--digest", required=True)
    request_approval.add_argument("--scope", action="append", required=True, help="Exact scope KEY=VALUE; repeat as needed")
    request_approval.add_argument("--ttl-seconds", type=int, default=3600)
    request_approval.add_argument("--sdd-revision", help="Bind sdd.artifact.approve to this exact immutable revision ID")

    for decision in ("approve", "deny", "revoke"):
        decide = approval_commands.add_parser(decision, help=f"{decision.title()} a pending approval")
        decide.add_argument("--id", required=True)
        decide.add_argument("--expected-version", type=int, required=True)

    consume = approval_commands.add_parser("consume", help="Consume an approval once for its exact operation")
    consume.add_argument("--id", required=True)
    consume.add_argument("--action", required=True)
    consume.add_argument("--digest", required=True)
    consume.add_argument("--scope", action="append", required=True)

    list_approval = approval_commands.add_parser("list", help="List approvals for a WorkItem")
    list_approval.add_argument("--work-item", required=True)

    policy = commands.add_parser("policy", help="Resolve layered Factory permissions")
    policy_commands = policy.add_subparsers(dest="policy_command", required=True)
    resolve = policy_commands.add_parser("resolve", help="Resolve one exact action against a policy file")
    resolve.add_argument("--file", type=Path, required=True)
    resolve.add_argument("--action", required=True)

    github = commands.add_parser("github", help="Read-only GitHub repository operations")
    github_commands = github.add_subparsers(dest="github_command", required=True)
    github_checks = github_commands.add_parser(
        "checks", help="Wait for named GitHub Actions checks on an immutable commit"
    )
    github_checks.add_argument("--repository", required=True)
    github_checks.add_argument("--commit", required=True)
    github_checks.add_argument("--required-check", action="append", required=True)
    github_checks.add_argument("--allowed-repository", action="append", required=True)
    github_checks.add_argument("--timeout", type=int, default=900)
    github_checks.add_argument("--poll-interval", type=int, default=5)

    source = commands.add_parser("source", help="Acquire immutable project source snapshots")
    source_commands = source.add_subparsers(dest="source_command", required=True)
    source_snapshot = source_commands.add_parser(
        "snapshot", help="Fetch an allowlisted GitHub commit and create a secret-filtered workspace"
    )
    source_snapshot.add_argument("--repository", required=True)
    source_snapshot.add_argument("--commit", required=True, help="Full immutable Git commit SHA")
    source_snapshot.add_argument("--artifact-store", type=Path, required=True)
    source_snapshot.add_argument("--workspace-root", type=Path, required=True)
    source_snapshot.add_argument(
        "--allowed-repository",
        action="append",
        required=True,
        help="Explicit owner/repo allowlist entry; repeat for additional repositories",
    )

    source_snapshot_project = source_commands.add_parser(
        "snapshot-project",
        help="Snapshot the registered repository for a project at an explicit immutable commit",
    )
    source_snapshot_project.add_argument("--project-id", required=True)
    source_snapshot_project.add_argument("--commit", required=True, help="Full immutable Git commit SHA")
    source_snapshot_project.add_argument("--db", type=Path, default=_default_database())
    source_snapshot_project.add_argument("--artifact-store", type=Path, required=True)
    source_snapshot_project.add_argument("--workspace-root", type=Path, required=True)
    source_snapshot_project.add_argument(
        "--allowed-repository",
        action="append",
        required=True,
        help="Explicit owner/repo allowlist entry; repeat for additional repositories",
    )

    dispatch = commands.add_parser("dispatch", help="Validate Worker dispatch contracts")
    dispatch_commands = dispatch.add_subparsers(dest="dispatch_command", required=True)
    validate_dispatch = dispatch_commands.add_parser("validate", help="Validate a declarative dispatch contract")
    validate_dispatch.add_argument("--file", type=Path, required=True)

    create_dispatch = dispatch_commands.add_parser("create", help="Persist a validated dispatch attempt")
    create_dispatch.add_argument("--file", type=Path, required=True)
    create_dispatch.add_argument("--artifact-store", type=Path, help="Required when the dispatch contract references a workspace snapshot")
    list_dispatch = dispatch_commands.add_parser("list", help="List dispatch attempts for a WorkItem")
    list_dispatch.add_argument("--work-item", required=True)
    cancel_dispatch = dispatch_commands.add_parser("cancel", help="Cancel an unstarted or running attempt")
    cancel_dispatch.add_argument("--attempt-id", required=True)
    cancel_dispatch.add_argument("--reason")

    runtime = commands.add_parser("runtime", help="Inspect available execution runtimes")
    runtime_commands = runtime.add_subparsers(dest="runtime_command", required=True)
    runtime_commands.add_parser("status", help="Show runtime qualification status")

    verify = commands.add_parser("verify", help="Record or inspect verification evidence")
    verify_commands = verify.add_subparsers(dest="verify_command", required=True)
    verify_fixture = verify_commands.add_parser(
        "fixture", help="Record explicitly untrusted fixture evidence"
    )
    verify_fixture.add_argument("--attempt-id", required=True)
    verify_fixture.add_argument("--file", type=Path, required=True)
    verify_list = verify_commands.add_parser(
        "list", help="List verification evidence for a WorkItem"
    )
    verify_list.add_argument("--work-item", required=True)
    verify_gate = verify_commands.add_parser(
        "gate", help="Inspect the trusted verification delivery gate"
    )
    verify_gate.add_argument("--work-item", required=True)
    verify_commands.add_parser("status", help="Show trusted verifier qualification status")

    review = commands.add_parser("review", help="Record or inspect independent review evidence")
    review_commands = review.add_subparsers(dest="review_command", required=True)
    review_fixture = review_commands.add_parser(
        "fixture", help="Record explicitly untrusted read-only review fixture"
    )
    review_fixture.add_argument("--attempt-id", required=True)
    review_fixture.add_argument("--reviewer-id", required=True)
    review_fixture.add_argument("--patch-digest", required=True)
    review_fixture.add_argument("--file", type=Path, required=True)
    review_list = review_commands.add_parser("list", help="List review evidence for a WorkItem")
    review_list.add_argument("--work-item", required=True)
    review_gate_command = review_commands.add_parser(
        "gate", help="Inspect the trusted independent review gate"
    )
    review_gate_command.add_argument("--work-item", required=True)
    review_commands.add_parser("status", help="Show independent reviewer qualification status")

    artifact = commands.add_parser("artifact", help="Manage immutable content-addressed artifacts")
    artifact_commands = artifact.add_subparsers(dest="artifact_command", required=True)
    artifact_put = artifact_commands.add_parser("put", help="Store a file by SHA-256 digest")
    artifact_put.add_argument("--file", type=Path, required=True)
    artifact_put.add_argument("--root", type=Path, default=Path.home() / ".software-factory" / "artifacts")
    artifact_verify = artifact_commands.add_parser("verify", help="Verify an artifact digest")
    artifact_verify.add_argument("--digest", required=True)
    artifact_verify.add_argument("--root", type=Path, default=Path.home() / ".software-factory" / "artifacts")

    delivery = commands.add_parser("delivery", help="Prepare and authorize final delivery")
    delivery_commands = delivery.add_subparsers(dest="delivery_command", required=True)
    delivery_prepare = delivery_commands.add_parser("prepare", help="Prepare a verified Draft PR package")
    delivery_prepare.add_argument("--work-item", required=True)
    delivery_prepare.add_argument("--attempt-id", required=True)
    delivery_prepare.add_argument("--verification-id", required=True)
    delivery_prepare.add_argument("--review-id", required=True)
    delivery_prepare.add_argument("--artifact-digest", required=True)
    delivery_prepare.add_argument("--base-branch", required=True)
    delivery_prepare.add_argument("--artifact-root", type=Path, default=Path.home() / ".software-factory" / "artifacts")
    delivery_authorize = delivery_commands.add_parser("authorize", help="Consume the exact approved Draft PR permission")
    delivery_authorize.add_argument("--id", required=True)
    delivery_authorize.add_argument("--approval-id", required=True)
    delivery_authorize.add_argument("--artifact-root", type=Path, default=Path.home() / ".software-factory" / "artifacts")
    delivery_show = delivery_commands.add_parser("show", help="Inspect a delivery package")
    delivery_show.add_argument("--id", required=True)
    delivery_payload = delivery_commands.add_parser("payload", help="Generate a Draft PR payload without creating a PR")
    delivery_payload.add_argument("--id", required=True)
    delivery_commands.add_parser("status", help="Show Draft PR handoff qualification")

    skill = commands.add_parser("skill", help="Inventory local skills without executing them")
    skill_commands = skill.add_subparsers(dest="skill_command", required=True)
    skill_scan = skill_commands.add_parser("scan", help="Create a digest-pinned local skill inventory")
    skill_scan.add_argument("--root", type=Path, required=True)
    skill_scan.add_argument("--output", type=Path, required=True)
    skill_verify = skill_commands.add_parser("verify", help="Verify a skill inventory against current files")
    skill_verify.add_argument("--root", type=Path, required=True)
    skill_verify.add_argument("--manifest", type=Path, required=True)
    skill_commands.add_parser("status", help="Show skill trust and execution defaults")

    spec_kit = commands.add_parser("spec-kit", help="Inventory, preview, and validate explicit mappings without importing them")
    spec_kit_commands = spec_kit.add_subparsers(dest="spec_kit_command", required=True)
    spec_kit_inventory = spec_kit_commands.add_parser("inventory", help="Create a read-only, digest-pinned scaffold inventory")
    spec_kit_inventory.add_argument("--root", type=Path, required=True)
    spec_kit_inventory.add_argument("--output", type=Path, required=True)
    spec_kit_verify = spec_kit_commands.add_parser("verify", help="Verify a scaffold against a prior inventory")
    spec_kit_verify.add_argument("--root", type=Path, required=True)
    spec_kit_verify.add_argument("--manifest", type=Path, required=True)

    spec_kit_preview = spec_kit_commands.add_parser("preview", help="Preview Spec Kit feature artifacts for manual Factory mapping")
    spec_kit_preview.add_argument("--root", type=Path, required=True)
    spec_kit_preview.add_argument("--feature-dir", required=True)
    spec_kit_preview.add_argument("--source-version", default="1.4.5")
    spec_kit_preview.add_argument("--source-commit", default="6ba8beefff8d6408cadd62038e92d459093e33a8")

    spec_kit_mapping = spec_kit_commands.add_parser("validate-mapping", help="Validate an explicit Spec Kit-to-Factory artifact mapping without importing it")
    spec_kit_mapping.add_argument("--root", type=Path, required=True)
    spec_kit_mapping.add_argument("--feature-dir", required=True)
    spec_kit_mapping.add_argument("--mapping-file", type=Path, required=True)

    sdd = commands.add_parser("sdd", help="Validate Factory-owned declarative SDD artifacts")
    sdd_commands = sdd.add_subparsers(dest="sdd_command", required=True)
    sdd_validate = sdd_commands.add_parser("validate", help="Validate linked Factory-owned SDD artifacts without dispatching them")
    sdd_validate.add_argument("--artifact-file", type=Path, required=True)
    sdd_validate.add_argument("--specification-file", type=Path)
    sdd_validate.add_argument("--technical-plan-file", type=Path)
    sdd_validate.add_argument("--task-dag-file", type=Path)
    sdd_validate.add_argument("--decision-log-file", type=Path)
    sdd_validate.add_argument("--analysis-report-file", type=Path)
    sdd_preview = sdd_commands.add_parser("preview", help="Preview a linked SDD bundle against an existing WorkItem without mutation")
    sdd_preview.add_argument("--specification-file", type=Path, required=True)
    sdd_preview.add_argument("--technical-plan-file", type=Path, required=True)
    sdd_preview.add_argument("--task-dag-file", type=Path, required=True)
    sdd_preview.add_argument("--analysis-report-file", type=Path, required=True)
    sdd_preview.add_argument("--decision-log-file", type=Path)
    sdd_preview.add_argument("--verification-evidence-file", type=Path)
    sdd_preview.add_argument("--workforce-binding-file", type=Path)

    sdd_register = sdd_commands.add_parser("register-revision", help="Validate and append an immutable SDD artifact revision")
    sdd_register.add_argument("--artifact-file", type=Path, required=True)
    sdd_register.add_argument("--actor-id", required=True)
    sdd_register.add_argument("--actor-role", required=True)
    sdd_register.add_argument("--provenance-file", type=Path)
    sdd_register.add_argument("--specification-file", type=Path)
    sdd_register.add_argument("--technical-plan-file", type=Path)
    sdd_register.add_argument("--task-dag-file", type=Path)
    sdd_register.add_argument("--decision-log-file", type=Path)
    sdd_register.add_argument("--analysis-report-file", type=Path)
    sdd_register.add_argument("--workforce-plan-file", type=Path)
    sdd_register.add_argument(
        "--evidence-for-revision",
        help="Bind verification_evidence to this exact registered specification revision",
    )

    sdd_list = sdd_commands.add_parser("list-revisions", help="List SDD revision metadata without artifact contents")
    sdd_list.add_argument("--work-item-id", required=True)
    sdd_list.add_argument("--artifact-type")
    sdd_list.add_argument("--artifact-id")

    sdd_verify = sdd_commands.add_parser("verify-revisions", help="Verify an SDD artifact's digest chain")
    sdd_verify.add_argument("--work-item-id", required=True)
    sdd_verify.add_argument("--artifact-type", required=True)
    sdd_verify.add_argument("--artifact-id", required=True)

    sdd_review_status = sdd_commands.add_parser(
        "review-status",
        help="Inspect author identity, evidence binding, and reviewer trust for one revision",
    )
    sdd_review_status.add_argument("--revision-id", required=True)

    model = commands.add_parser("model", help="Inspect or select a model route without invoking a provider")
    model_commands = model.add_subparsers(dest="model_command", required=True)
    model_route_command = model_commands.add_parser("route", help="Select a local-first route with egress controls")
    model_route_command.add_argument("--request-file", type=Path, required=True)
    model_route_command.add_argument("--local-provider-file", type=Path)
    model_route_command.add_argument("--remote-provider-file", type=Path)
    model_route_command.add_argument("--approval-id")
    model_commands.add_parser("status", help="Show model routing and egress defaults")

    context = commands.add_parser("context", help="Build project-isolated model context")
    context_commands = context.add_subparsers(dest="context_command", required=True)
    context_build = context_commands.add_parser("build", help="Build a role-filtered context bundle")
    context_build.add_argument("--work-item", required=True)
    context_build.add_argument("--role", required=True)
    context_build.add_argument("--budget-bytes", type=int, required=True)
    context_build.add_argument("--sources-file", type=Path, required=True)
    context_commands.add_parser("status", help="Show Context Builder guarantees")

    sandbox = commands.add_parser("sandbox", help="Inspect and validate sandbox qualification evidence")
    sandbox_commands = sandbox.add_subparsers(dest="sandbox_command", required=True)
    sandbox_commands.add_parser("inspect", help="Inspect host capabilities and bounded namespace preflight")
    sandbox_commands.add_parser("status", help="Show the current fail-closed sandbox gate")
    sandbox_validate = sandbox_commands.add_parser("validate-report", help="Validate a sandbox proof report")
    sandbox_validate.add_argument("--file", type=Path, required=True)
    sandbox_validate.add_argument("--trust-store", type=Path, help="Pinned Ed25519 public-key trust store")
    sandbox_init_attestor = sandbox_commands.add_parser("init-attestor", help="Create an owner-held Ed25519 attestor key outside the repository")
    sandbox_init_attestor.add_argument("--signer-id", default="owner-approval")
    sandbox_init_attestor.add_argument("--private-key", type=Path, default=Path.home() / ".software-factory" / "attestation" / "owner-ed25519.pem")
    sandbox_init_attestor.add_argument("--trust-store", type=Path, default=Path.home() / ".software-factory" / "trust" / "attestors.json")
    sandbox_attest = sandbox_commands.add_parser("attest-report", help="Sign an all-passed proof report after explicit human review")
    sandbox_attest.add_argument("--file", type=Path, required=True)
    sandbox_attest.add_argument("--signer-id", default="owner-approval")
    sandbox_attest.add_argument("--private-key", type=Path, default=Path.home() / ".software-factory" / "attestation" / "owner-ed25519.pem")
    sandbox_attest.add_argument("--trust-store", type=Path, default=Path.home() / ".software-factory" / "trust" / "attestors.json")
    sandbox_attest.add_argument("--reviewed", action="store_true", required=True, help="Confirm you reviewed every proof item and evidence digest")
    sandbox_plan = sandbox_commands.add_parser("plan-aca", help="Build a side-effect-free ACA Sandbox pilot plan")
    sandbox_plan.add_argument("--region", required=True)
    sandbox_plan.add_argument("--allowed-region", action="append", required=True, help="Subscription-allowed region; repeat for each region")
    sandbox_plan.add_argument("--image-reference", required=True, help="Immutable OCI image reference ending in @sha256:<digest>")
    sandbox_plan.add_argument("--image-digest", required=True, help="Pinned lowercase sha256:<64 hex> digest")
    sandbox_plan.add_argument("--tier", choices=sorted(TIERS), default="XS")
    sandbox_plan.add_argument("--max-runtime-seconds", type=int, default=120)
    sandbox_plan.add_argument("--vcpu-rate", required=True, help="Current regional USD per vCPU-second")
    sandbox_plan.add_argument("--memory-rate", required=True, help="Current regional USD per GiB-second")
    sandbox_plan.add_argument("--storage-rate", required=True, help="Current regional USD per GiB-month")
    sandbox_plan.add_argument("--image-storage-gib", required=True)
    sandbox_plan.add_argument("--image-retention-hours", type=int, default=1)
    sandbox_plan.add_argument("--max-cost-usd", required=True, help="Explicit planning ceiling in USD; not a provider-enforced spend cap")
    sandbox_plan.add_argument("--pricing-source-url", required=True, help="HTTPS Microsoft Azure pricing/documentation source")
    sandbox_plan.add_argument("--pricing-checked-on", required=True, help="Pricing verification date in YYYY-MM-DD format")
    sandbox_attest_image = sandbox_commands.add_parser(
        "attest-image", help="Owner-sign one digest-pinned Worker image after manually reviewing its build"
    )
    sandbox_attest_image.add_argument("--image-reference", required=True)
    sandbox_attest_image.add_argument("--image-digest", required=True)
    sandbox_attest_image.add_argument("--repository", default="Ahmeddakhli/software-factory")
    sandbox_attest_image.add_argument("--workflow", required=True, help="Exact reviewed build workflow path")
    sandbox_attest_image.add_argument("--commit-sha", required=True)
    sandbox_attest_image.add_argument("--run-id", required=True)
    sandbox_attest_image.add_argument("--signer-id", default="image-owner")
    sandbox_attest_image.add_argument("--private-key", type=Path, default=Path.home() / ".software-factory" / "attestation" / "image-ed25519.pem")
    sandbox_attest_image.add_argument("--output", type=Path, required=True)
    sandbox_attest_image.add_argument("--reviewed", action="store_true", required=True, help="Confirm the exact image digest and GitHub build run were independently reviewed")

    sandbox_canary_aca = sandbox_commands.add_parser(
        "canary-aca", help="Run one explicitly authorized, billable ACA Sandbox G-A evidence canary"
    )
    sandbox_canary_aca.add_argument("--plan-file", type=Path, required=True)
    sandbox_canary_aca.add_argument("--image-attestation", type=Path, required=True)
    sandbox_canary_aca.add_argument("--trust-store", type=Path, required=True)
    sandbox_canary_aca.add_argument("--subscription-id", required=True)
    sandbox_canary_aca.add_argument("--resource-group", required=True)
    sandbox_canary_aca.add_argument("--sandbox-group", required=True)
    sandbox_canary_aca.add_argument("--artifact-root", type=Path, default=Path.home() / ".software-factory" / "artifacts")
    sandbox_canary_aca.add_argument("--max-approved-spend-usd", required=True)
    sandbox_canary_aca.add_argument("--expected-repository", default="Ahmeddakhli/software-factory")
    sandbox_canary_aca.add_argument("--expected-workflow", required=True, help="Exact build workflow allowed by the image attestation trust policy")
    sandbox_canary_aca.add_argument("--report-output", type=Path, required=True)
    sandbox_canary_aca.add_argument("--authorize-live-provisioning", action="store_true", required=True, help="Authorize creating one temporary disk image and one sandbox")
    sandbox_canary_aca.add_argument("--acknowledge-no-provider-spend-cap", action="store_true", required=True, help="Acknowledge Azure does not enforce the local spend ceiling")

    tool = commands.add_parser("tool", help="Inspect Tool Gateway capability enforcement")
    tool_commands = tool.add_subparsers(dest="tool_command", required=True)
    tool_commands.add_parser("status", help="Show capability token and execution boundaries")

    azure_session = commands.add_parser("azure-session", help="Inspect Azure Dynamic Sessions readiness")
    azure_session_commands = azure_session.add_subparsers(dest="azure_session_command", required=True)
    azure_session_commands.add_parser("status", help="Show provider and pool readiness")
    verify_pool = azure_session_commands.add_parser("verify-pool", help="Read-only verify the configured Azure pool through ARM")
    verify_pool.add_argument("--endpoint", required=True, help="Azure Dynamic Sessions pool management endpoint")
    canary = azure_session_commands.add_parser("canary", help="Run a fixed Azure sandbox canary; allocates one billable session")
    canary.add_argument("--endpoint", required=True, help="Azure Dynamic Sessions pool management endpoint")
    canary.add_argument("--acknowledge-one-session-hour", action="store_true", required=True, help="Acknowledge Azure bills allocated code-interpreter sessions in one-hour increments")

    coordinator = commands.add_parser("coordinator", help="Coordinate one queued Worker attempt")
    coordinator_commands = coordinator.add_subparsers(dest="coordinator_command", required=True)
    run_next = coordinator_commands.add_parser(
        "run-next", help="Claim and process one queued fixture attempt"
    )
    run_next.add_argument("--worker-id", required=True)
    run_next.add_argument("--fixture-id", required=True)
    run_next.add_argument("--fixtures-file", type=Path, required=True)
    run_next.add_argument("--lease-seconds", type=int, default=60)
    coordinator_commands.add_parser("status", help="Show Coordinator execution boundaries")

    workforce = commands.add_parser("workforce", help="Plan a hybrid AI Workforce team without executing it")
    workforce_commands = workforce.add_subparsers(dest="workforce_command", required=True)
    workforce_commands.add_parser("roles", help="List built-in Workforce role contracts")
    workforce_commands.add_parser("status", help="Show read-only Workforce readiness and execution gates")
    workforce_plan = workforce_commands.add_parser("plan", help="Compose a role-based team and task plan from JSON")
    workforce_plan.add_argument("--file", type=Path, required=True)
    workforce_plan.add_argument("--persist", action="store_true", help="Persist the immutable plan and delegation envelopes for a registered Planned/Ready WorkItem")
    workforce_list = workforce_commands.add_parser("plans", help="List persisted Workforce plans")
    workforce_list.add_argument("--work-item", help="Filter by registered WorkItem ID")
    workforce_show = workforce_commands.add_parser("show", help="Show one persisted Workforce plan and its delegations")
    workforce_show.add_argument("--plan-id", required=True)
    workforce_lifecycle = workforce_commands.add_parser("lifecycle", help="Show evidence-derived delegation lifecycle")
    workforce_lifecycle.add_argument("--plan-id", required=True)
    workforce_bind = workforce_commands.add_parser("bind-attempt", help="Bind an existing exact dispatch attempt to a Worker delegation")
    workforce_bind.add_argument("--plan-id", required=True)
    workforce_bind.add_argument("--delegation-id", required=True)
    workforce_bind.add_argument("--attempt-id", required=True)
    workforce_complete = workforce_commands.add_parser("complete-delegation", help="Record completion backed by trusted passing verification")
    workforce_complete.add_argument("--plan-id", required=True)
    workforce_complete.add_argument("--delegation-id", required=True)
    workforce_complete.add_argument("--verification-id", required=True)
    workforce_dispatch = workforce_commands.add_parser("dispatch-contract", help="Prepare a validated dispatch contract without creating an attempt")
    workforce_dispatch.add_argument("--file", type=Path, required=True)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    try:
        if args.command == "owner-identity" and args.owner_identity_command == "init":
            first = getpass("Create owner identity passphrase (12+ characters): ")
            second = getpass("Confirm owner identity passphrase: ")
            if first != second:
                raise ValueError("owner identity passphrases do not match")
            result = create_owner_identity(
                owner_id=args.owner_id,
                private_key_path=args.private_key,
                trust_store_path=args.trust_store,
                passphrase=first,
            )
            print(json.dumps(result, ensure_ascii=False, indent=2))
            print("Set SF_OWNER_ID, SF_OWNER_KEY_FILE, and SF_OWNER_TRUST_STORE in the trusted operator shell.")
            return 0

        if args.command == "owner-identity" and args.owner_identity_command == "status":
            if not args.owner_id:
                raise ValueError("SF_OWNER_ID or --owner-id is required")
            result = owner_identity_status(
                owner_id=args.owner_id,
                private_key_path=args.private_key,
                trust_store_path=args.trust_store,
            )
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0

        if args.command == "backup" and args.backup_command == "keygen":
            result = create_backup_key(args.key_file)
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0

        if args.command == "backup" and args.backup_command == "create":
            result = create_backup(args.db, args.artifact_store, args.output, args.key_file)
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0

        if args.command == "backup" and args.backup_command == "restore":
            result = restore_backup(args.input, args.key_file, args.destination)
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0

        if args.command == "readiness":
            print(json.dumps(readiness_status(), ensure_ascii=False, indent=2))
            return 0

        if args.command == "workforce" and args.workforce_command == "roles":
            print(json.dumps(list_roles(), ensure_ascii=False, indent=2))
            return 0

        if args.command == "workforce" and args.workforce_command == "status":
            print(json.dumps(workforce_status(), ensure_ascii=False, indent=2))
            return 0

        if args.command == "workforce" and args.workforce_command == "plan":
            request = _load_json_object(args.file)
            allowed = {"work_item", "task_type", "risk", "requested_autonomy"}
            if set(request) - allowed or not {"work_item", "task_type", "risk"}.issubset(request):
                raise ValueError("Workforce plan file must contain work_item, task_type, risk, and optional requested_autonomy")
            result = plan_workforce(
                request["work_item"],
                task_type=request["task_type"],
                risk=request["risk"],
                requested_autonomy=request.get("requested_autonomy", "L1"),
            )
            if args.persist:
                persistence = persist_workforce_plan(args.db, result)
                print(json.dumps({"plan": result, "persistence": persistence}, ensure_ascii=False, indent=2))
            else:
                print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0

        if args.command == "workforce" and args.workforce_command == "plans":
            print(json.dumps(list_workforce_plans(args.db, work_item_id=args.work_item), ensure_ascii=False, indent=2))
            return 0

        if args.command == "workforce" and args.workforce_command == "show":
            print(json.dumps(get_workforce_plan(args.db, plan_id=args.plan_id), ensure_ascii=False, indent=2))
            return 0

        if args.command == "workforce" and args.workforce_command == "lifecycle":
            print(json.dumps(
                get_workforce_plan_lifecycle(args.db, plan_id=args.plan_id),
                ensure_ascii=False,
                indent=2,
            ))
            return 0

        if args.command == "workforce" and args.workforce_command == "bind-attempt":
            print(json.dumps(
                bind_dispatch_attempt(
                    args.db,
                    plan_id=args.plan_id,
                    delegation_id=args.delegation_id,
                    attempt_id=args.attempt_id,
                ),
                ensure_ascii=False,
                indent=2,
            ))
            return 0

        if args.command == "workforce" and args.workforce_command == "complete-delegation":
            print(json.dumps(
                record_delegation_completion(
                    args.db,
                    plan_id=args.plan_id,
                    delegation_id=args.delegation_id,
                    verification_id=args.verification_id,
                ),
                ensure_ascii=False,
                indent=2,
            ))
            return 0

        if args.command == "workforce" and args.workforce_command == "dispatch-contract":
            request = _load_json_object(args.file)
            required = {
                "plan_id", "delegation_id", "worker_id", "dispatch_id", "attempt_id",
                "policy_digest", "approval_ids", "created_at", "expires_at",
                "capabilities", "limits",
            }
            allowed = required | {"workspace"}
            if not required.issubset(request) or set(request) - allowed:
                raise ValueError("dispatch-contract file has missing or unknown fields")
            record = get_workforce_plan(args.db, plan_id=request["plan_id"])
            delegation = next(
                (item for item in record["delegations"] if item["delegation_id"] == request["delegation_id"]),
                None,
            )
            if delegation is None:
                raise ValueError("delegation_id does not belong to plan_id")
            arguments = {key: request[key] for key in required if key != "plan_id" and key != "delegation_id"}
            if "workspace" in request:
                arguments["workspace"] = request["workspace"]
            contract = prepare_dispatch_contract(record, delegation, **arguments)
            print(json.dumps(contract, ensure_ascii=False, indent=2))
            return 0

        if args.command == "init":
            path = service.initialize(args.db)
            print(f"Factory initialized: {path}")
            return 0

        if args.command == "project" and args.project_command == "add":
            project = service.register_project(
                args.db,
                project_id=args.id,
                name=args.name,
                repository=args.repository,
            )
            print(f"Project registered: {project['project_id']} ({project['name']})")
            return 0

        if args.command == "project" and args.project_command == "diagnose":
            report = diagnose_manifest(load_manifest(args.file))
            print(json.dumps(report, ensure_ascii=False, indent=2))
            return 0

        if args.command == "project" and args.project_command == "validate-manifest":
            manifest = load_manifest(args.file)
            repository = manifest["repository"]
            print(
                "Manifest valid: "
                f"{manifest['project_id']} "
                f"({repository['owner']}/{repository['name']})"
            )
            return 0

        if args.command == "project" and args.project_command == "list":
            projects = service.list_projects(args.db)
            if not projects:
                print("No projects registered.")
            for project in projects:
                print(f"{project['project_id']}\t{project['name']}\t{project['repository']}")
            return 0

        if args.command == "work" and args.work_command == "create":
            item = service.create_work_item(
                args.db,
                project_id=args.project,
                title=args.title,
                description=args.description,
                acceptance_criteria=args.acceptance_criteria,
            )
            print(f"Created WorkItem: {item['work_item_id']} [{item['status']}]")
            return 0

        if args.command == "work" and args.work_command == "transition":
            item = service.transition_work_item(
                args.db,
                work_item_id=args.id,
                target_status=args.to,
                expected_version=args.expected_version,
                reason=args.reason,
            )
            print(
                f"WorkItem {item['work_item_id']}: "
                f"{item['from_status']} -> {item['status']} "
                f"(version {item['version']})"
            )
            return 0

        if args.command == "work" and args.work_command == "list":
            items = service.list_work_items(args.db, project_id=args.project)
            if not items:
                print("No WorkItems found.")
            for item in items:
                print(
                    f"{item['work_item_id']}\t{item['status']}\t"
                    f"v{item['version']}\t{item['title']}"
                )
            return 0

        if args.command == "approval" and args.approval_command == "request":
            approval_record = service.request_approval(
                args.db,
                work_item_id=args.work_item,
                action=args.action,
                subject_digest=args.digest,
                scope=_parse_scope(args.scope),
                ttl_seconds=args.ttl_seconds,
                sdd_revision_id=args.sdd_revision,
            )
            print(
                f"Approval requested: {approval_record['approval_id']} "
                f"[{approval_record['status']}]"
            )
            return 0

        if args.command == "approval" and args.approval_command in {"approve", "deny", "revoke"}:
            status = {
                "approve": "Approved",
                "deny": "Denied",
                "revoke": "Revoked",
            }[args.approval_command]
            _confirm_approval_decision(args.id, status)
            approval_record = service.get_approval(args.db, approval_id=args.id)
            approver_args = {}
            expired = datetime.fromisoformat(
                approval_record["expires_at"].replace("Z", "+00:00")
            ) <= datetime.now(timezone.utc)
            if approval_record["action"].startswith("deploy.") and not expired:
                owner_id = os.environ.get("SF_OWNER_ID")
                private_key_path = Path(os.environ.get(
                    "SF_OWNER_KEY_FILE",
                    str(Path.home() / ".config/software-factory/owner-key.enc"),
                ))
                trust_store_path = Path(os.environ.get(
                    "SF_OWNER_TRUST_STORE",
                    str(Path.home() / ".config/software-factory/owner-trust.json"),
                ))
                if not owner_id:
                    raise ValueError("SF_OWNER_ID is required for deployment approval decisions")
                passphrase = getpass("Owner identity passphrase: ")
                assertion = sign_approval_decision(
                    owner_id=owner_id,
                    private_key_path=private_key_path,
                    trust_store_path=trust_store_path,
                    passphrase=passphrase,
                    approval_id=args.id,
                    action=approval_record["action"],
                    subject_digest=approval_record["subject_digest"],
                    scope=approval_record["scope"],
                    decision=status,
                    expected_version=args.expected_version,
                )
                approver_args = {
                    "approver_id": owner_id,
                    "approver_attestation": assertion,
                    "approver_trust_store_path": trust_store_path,
                }
            result = service.decide_approval(
                args.db,
                approval_id=args.id,
                decision=status,
                expected_version=args.expected_version,
                **approver_args,
            )
            print(f"Approval {result['approval_id']}: {result['status']} (version {result['version']})")
            return 0

        if args.command == "approval" and args.approval_command == "consume":
            result = service.consume_approval(
                args.db,
                approval_id=args.id,
                action=args.action,
                subject_digest=args.digest,
                scope=_parse_scope(args.scope),
            )
            print(f"Approval {result['approval_id']}: {result['status']} (consumed={result['consumed']})")
            return 0

        if args.command == "approval" and args.approval_command == "list":
            records = service.list_approvals(args.db, work_item_id=args.work_item)
            print(json.dumps(records, ensure_ascii=False, indent=2))
            return 0

        if args.command == "policy" and args.policy_command == "resolve":
            report = resolve_policy(load_policy(args.file), args.action)
            print(json.dumps(report, ensure_ascii=False, indent=2))
            return 0

        if args.command == "github" and args.github_command == "checks":
            token_provider = GitHubAppInstallationTokenProvider.from_environment(
                requested_permissions={"checks": "read"}
            )
            runtime = GitHubActionsChecksRuntime(
                token_provider,
                allowed_repositories=set(args.allowed_repository),
                timeout_seconds=args.timeout,
                poll_interval_seconds=args.poll_interval,
            )
            result = runtime.execute({
                "repository": args.repository,
                "source_revision": args.commit,
                "required_checks": args.required_check,
                "timeout_seconds": args.timeout,
                "poll_interval_seconds": args.poll_interval,
            })
            print(json.dumps({
                "exit_code": result.exit_code,
                "stdout": result.stdout,
                "stderr": result.stderr,
                "project_code_executed_by_factory": False,
            }, ensure_ascii=False, indent=2))
            return result.exit_code

        if args.command == "source" and args.source_command == "snapshot":
            if not args.workspace_root.is_dir() or args.workspace_root.is_symlink():
                raise ValueError("workspace-root must be an existing non-symlink directory")
            artifact_store = ArtifactStore(args.artifact_store)
            workspace_builder = WorkspaceSnapshotBuilder(
                artifact_store,
                allowed_root=args.workspace_root,
            )
            token_provider = GitHubAppInstallationTokenProvider.from_environment()
            source_provider = GitHubRepositorySourceProvider(
                token_provider,
                allowed_repositories=set(args.allowed_repository),
            )
            result = source_provider.fetch_snapshot(
                args.repository,
                args.commit,
                workspace_builder,
            )
            print(json.dumps({
                "repository": result.repository,
                "commit_sha": result.commit_sha,
                "workspace": result.to_dispatch_descriptor(),
                "source_acquisition_only": True,
                "execution_performed": False,
            }, ensure_ascii=False, indent=2))
            return 0

        if args.command == "source" and args.source_command == "snapshot-project":
            if not args.workspace_root.is_dir() or args.workspace_root.is_symlink():
                raise ValueError("workspace-root must be an existing non-symlink directory")
            artifact_store = ArtifactStore(args.artifact_store)
            workspace_builder = WorkspaceSnapshotBuilder(
                artifact_store,
                allowed_root=args.workspace_root,
            )
            token_provider = GitHubAppInstallationTokenProvider.from_environment()
            source_provider = GitHubRepositorySourceProvider(
                token_provider,
                allowed_repositories=set(args.allowed_repository),
            )
            resolver = ProjectSourceResolver(
                args.db,
                source_provider,
                workspace_builder,
            )
            result = resolver.fetch_snapshot(args.project_id, args.commit)
            print(json.dumps({
                "project_id": result.project_id,
                "project_name": result.project_name,
                "repository": result.repository,
                "commit_sha": result.commit_sha,
                "workspace": result.to_dispatch_descriptor(),
                "source_acquisition_only": True,
                "execution_performed": False,
            }, ensure_ascii=False, indent=2))
            return 0

        if args.command == "dispatch" and args.dispatch_command == "validate":
            contract = load_dispatch_contract(args.file)
            print(json.dumps({
                "valid": True,
                "dispatch_id": contract["dispatch_id"],
                "attempt_id": contract["attempt_id"],
                "work_item_id": contract["work_item_id"],
                "contract_digest": contract["contract_digest"],
                "execution_performed": False,
            }, ensure_ascii=False, indent=2))
            return 0

        if args.command == "dispatch" and args.dispatch_command == "create":
            artifact_store = ArtifactStore(args.artifact_store) if args.artifact_store else None
            attempt = create_dispatch_attempt(
                args.db,
                load_dispatch_contract(args.file),
                artifact_store=artifact_store,
            )
            print(json.dumps({
                "dispatch_id": attempt["dispatch_id"],
                "attempt_id": attempt["attempt_id"],
                "status": attempt["status"],
                "contract_digest": attempt["contract_digest"],
            }, ensure_ascii=False, indent=2))
            return 0

        if args.command == "dispatch" and args.dispatch_command == "list":
            attempts = list_dispatch_attempts(args.db, work_item_id=args.work_item)
            print(json.dumps(attempts, ensure_ascii=False, indent=2))
            return 0

        if args.command == "dispatch" and args.dispatch_command == "cancel":
            result = cancel_dispatch_attempt(
                args.db, attempt_id=args.attempt_id, reason=args.reason
            )
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0

        if args.command == "runtime" and args.runtime_command == "status":
            print(json.dumps(runtime_status(), ensure_ascii=False, indent=2))
            return 0

        if args.command == "verify" and args.verify_command == "fixture":
            with args.file.open("r", encoding="utf-8") as stream:
                results = json.load(stream)
            report = record_fixture_verification(
                args.db, attempt_id=args.attempt_id, results=results
            )
            print(json.dumps(report, ensure_ascii=False, indent=2))
            return 0

        if args.command == "verify" and args.verify_command == "list":
            report = list_verifications(args.db, work_item_id=args.work_item)
            print(json.dumps(report, ensure_ascii=False, indent=2))
            return 0

        if args.command == "verify" and args.verify_command == "gate":
            report = verification_gate(args.db, work_item_id=args.work_item)
            print(json.dumps(report, ensure_ascii=False, indent=2))
            return 0

        if args.command == "verify" and args.verify_command == "status":
            print(json.dumps(verifier_status(), ensure_ascii=False, indent=2))
            return 0

        if args.command == "review" and args.review_command == "fixture":
            with args.file.open("r", encoding="utf-8") as stream:
                payload = json.load(stream)
            if not isinstance(payload, dict) or set(payload) != {"summary", "findings"}:
                raise ValueError("review fixture file must contain only summary and findings")
            report = record_fixture_review(
                args.db,
                attempt_id=args.attempt_id,
                reviewer_id=args.reviewer_id,
                patch_digest=args.patch_digest,
                summary=payload["summary"],
                findings=payload["findings"],
            )
            print(json.dumps(report, ensure_ascii=False, indent=2))
            return 0

        if args.command == "review" and args.review_command == "list":
            report = list_reviews(args.db, work_item_id=args.work_item)
            print(json.dumps(report, ensure_ascii=False, indent=2))
            return 0

        if args.command == "review" and args.review_command == "gate":
            report = review_gate(args.db, work_item_id=args.work_item)
            print(json.dumps(report, ensure_ascii=False, indent=2))
            return 0

        if args.command == "review" and args.review_command == "status":
            print(json.dumps(reviewer_status(), ensure_ascii=False, indent=2))
            return 0

        if args.command == "artifact" and args.artifact_command == "put":
            result = ArtifactStore(args.root).put_file(args.file)
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0

        if args.command == "artifact" and args.artifact_command == "verify":
            result = ArtifactStore(args.root).verify(args.digest)
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0

        if args.command == "delivery" and args.delivery_command == "prepare":
            result = prepare_delivery(
                args.db,
                artifact_root=args.artifact_root,
                work_item_id=args.work_item,
                attempt_id=args.attempt_id,
                verification_id=args.verification_id,
                review_id=args.review_id,
                artifact_digest=args.artifact_digest,
                base_branch=args.base_branch,
            )
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0

        if args.command == "delivery" and args.delivery_command == "authorize":
            result = authorize_delivery(
                args.db,
                delivery_id=args.id,
                approval_id=args.approval_id,
                artifact_root=args.artifact_root,
            )
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0

        if args.command == "delivery" and args.delivery_command == "show":
            result = get_delivery_package(args.db, delivery_id=args.id)
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0

        if args.command == "delivery" and args.delivery_command == "payload":
            result = draft_pr_payload(args.db, delivery_id=args.id)
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0

        if args.command == "delivery" and args.delivery_command == "status":
            print(json.dumps(handoff_status(), ensure_ascii=False, indent=2))
            return 0

        if args.command == "skill" and args.skill_command == "scan":
            result = write_inventory(args.root, args.output)
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0

        if args.command == "skill" and args.skill_command == "verify":
            result = verify_inventory(args.root, args.manifest)
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0 if result["valid"] else 1

        if args.command == "skill" and args.skill_command == "status":
            print(json.dumps(skill_status(), ensure_ascii=False, indent=2))
            return 0



        if args.command == "spec-kit" and args.spec_kit_command == "validate-mapping":
            result = validate_spec_kit_mapping(
                args.db,
                str(args.root),
                args.feature_dir,
                _load_json_object(args.mapping_file),
            )
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0

        if args.command == "spec-kit" and args.spec_kit_command == "preview":
            result = preview_spec_kit_feature(
                args.root,
                args.feature_dir,
                source_version=args.source_version,
                source_commit=args.source_commit,
            )
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0

        if args.command == "spec-kit" and args.spec_kit_command == "inventory":
            root = _resolve_cli_file_path(args.root)
            output = _prepare_new_cli_output_path(args.output)
            result = inventory_scaffold(root)
            _write_new_json_file(output, result)
            print(json.dumps({
                "inventory_file": str(output),
                "file_count": result["file_count"],
                "total_bytes": result["total_bytes"],
                "adoption": result["adoption"],
                "execution_performed": result["execution_performed"],
            }, ensure_ascii=False, indent=2))
            return 0

        if args.command == "spec-kit" and args.spec_kit_command == "verify":
            root = _resolve_cli_file_path(args.root)
            manifest = _load_json_object(args.manifest, max_bytes=2 * 1024 * 1024)
            result = verify_spec_kit_inventory(root, manifest)
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0 if result["valid"] else 1


        if args.command == "sdd" and args.sdd_command == "preview":
            result = preview_sdd_bundle(
                args.db,
                specification=_load_json_object(args.specification_file),
                technical_plan=_load_json_object(args.technical_plan_file),
                task_dag=_load_json_object(args.task_dag_file),
                analysis_report=_load_json_object(args.analysis_report_file),
                decision_log=(
                    _load_json_object(args.decision_log_file)
                    if args.decision_log_file is not None else None
                ),
                verification_evidence=(
                    _load_json_object(args.verification_evidence_file)
                    if args.verification_evidence_file is not None else None
                ),
                workforce_binding=(
                    _load_json_object(args.workforce_binding_file)
                    if args.workforce_binding_file is not None else None
                ),
            )
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0

        if args.command == "sdd" and args.sdd_command == "register-revision":
            result = register_sdd_revision(
                args.db, _load_json_object(args.artifact_file),
                actor_id=args.actor_id, actor_role=args.actor_role,
                provenance=(
                    _load_json_object(args.provenance_file)
                    if args.provenance_file is not None else None
                ),
                specification=(
                    _load_json_object(args.specification_file)
                    if args.specification_file is not None else None
                ),
                technical_plan=(
                    _load_json_object(args.technical_plan_file)
                    if args.technical_plan_file is not None else None
                ),
                task_dag=(
                    _load_json_object(args.task_dag_file)
                    if args.task_dag_file is not None else None
                ),
                decision_log=(
                    _load_json_object(args.decision_log_file)
                    if args.decision_log_file is not None else None
                ),
                analysis_report=(
                    _load_json_object(args.analysis_report_file)
                    if args.analysis_report_file is not None else None
                ),
                workforce_plan=(
                    _load_json_object(args.workforce_plan_file)
                    if args.workforce_plan_file is not None else None
                ),
                evidence_for_revision_id=args.evidence_for_revision,
            )
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0

        if args.command == "sdd" and args.sdd_command == "list-revisions":
            result = list_sdd_revisions(
                args.db, work_item_id=args.work_item_id,
                artifact_type=args.artifact_type, artifact_id=args.artifact_id,
            )
            print(json.dumps({"revisions": result}, ensure_ascii=False, indent=2))
            return 0

        if args.command == "sdd" and args.sdd_command == "verify-revisions":
            result = verify_sdd_revision_chain(
                args.db, work_item_id=args.work_item_id,
                artifact_type=args.artifact_type, artifact_id=args.artifact_id,
            )
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0 if result["valid"] else 1

        if args.command == "sdd" and args.sdd_command == "review-status":
            result = get_sdd_revision_review_status(
                args.db, revision_id=args.revision_id,
            )
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0

        if args.command == "sdd" and args.sdd_command == "validate":
            artifact = _load_json_object(args.artifact_file)
            specification = (
                _load_json_object(args.specification_file)
                if args.specification_file is not None else None
            )
            technical_plan = (
                _load_json_object(args.technical_plan_file)
                if args.technical_plan_file is not None else None
            )
            task_dag = (
                _load_json_object(args.task_dag_file)
                if args.task_dag_file is not None else None
            )
            decision_log = (
                _load_json_object(args.decision_log_file)
                if args.decision_log_file is not None else None
            )
            analysis_report = (
                _load_json_object(args.analysis_report_file)
                if args.analysis_report_file is not None else None
            )
            result = validate_sdd_artifact(
                artifact, specification=specification,
                technical_plan=technical_plan, task_dag=task_dag,
                decision_log=decision_log, analysis_report=analysis_report,
            )
            print(json.dumps({
                "valid": True,
                "artifact_type": result["artifact_type"],
                "artifact_id": result["artifact_id"],
                "schema_version": result["schema_version"],
                "dispatch_performed": False,
                "execution_performed": False,
            }, ensure_ascii=False, indent=2))
            return 0

        if args.command == "model" and args.model_command == "route":
            with args.request_file.open("r", encoding="utf-8") as stream:
                request = json.load(stream)
            local_provider = None
            remote_provider = None
            if args.local_provider_file:
                with args.local_provider_file.open("r", encoding="utf-8") as stream:
                    provider_data = json.load(stream)
                try:
                    local_provider = ModelProviderDescriptor(**provider_data)
                except TypeError as error:
                    raise ValueError(f"invalid local provider descriptor: {error}") from error
            if args.remote_provider_file:
                with args.remote_provider_file.open("r", encoding="utf-8") as stream:
                    provider_data = json.load(stream)
                try:
                    remote_provider = ModelProviderDescriptor(**provider_data)
                except TypeError as error:
                    raise ValueError(f"invalid remote provider descriptor: {error}") from error
            result = model_route(
                request,
                local_provider=local_provider,
                remote_provider=remote_provider,
                broker=ModelEgressBroker(),
                database_path=str(args.db),
                remote_approval_id=args.approval_id,
            )
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0

        if args.command == "model" and args.model_command == "status":
            status = model_route_status()
            status["resource_aware_inference"] = resource_aware_status()
            print(json.dumps(status, ensure_ascii=False, indent=2))
            return 0

        if args.command == "context" and args.context_command == "build":
            items = service.list_work_items(args.db)
            item = next(
                (candidate for candidate in items if candidate["work_item_id"] == args.work_item),
                None,
            )
            if item is None:
                raise ValueError(f"Unknown WorkItem: {args.work_item}")
            with args.sources_file.open("r", encoding="utf-8") as stream:
                sources = json.load(stream)
            result = build_context(
                item,
                role=args.role,
                budget_bytes=args.budget_bytes,
                sources=sources,
            )
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0

        if args.command == "context" and args.context_command == "status":
            print(json.dumps(context_builder_status(), ensure_ascii=False, indent=2))
            return 0

        if args.command == "sandbox" and args.sandbox_command == "inspect":
            print(json.dumps(inspect_sandbox_environment(), ensure_ascii=False, indent=2))
            return 0

        if args.command == "sandbox" and args.sandbox_command == "status":
            print(json.dumps(sandbox_status(), ensure_ascii=False, indent=2))
            return 0

        if args.command == "sandbox" and args.sandbox_command == "plan-aca":
            result = build_aca_sandbox_plan(
                region=args.region,
                subscription_allowed_regions=args.allowed_region,
                image_reference=args.image_reference,
                image_digest=args.image_digest,
                tier_name=args.tier,
                max_runtime_seconds=args.max_runtime_seconds,
                rates=SandboxCostRates(
                    vcpu_second_usd=args.vcpu_rate,
                    gib_second_usd=args.memory_rate,
                    storage_gib_month_usd=args.storage_rate,
                ),
                image_storage_gib=args.image_storage_gib,
                image_retention_hours=args.image_retention_hours,
                max_cost_usd=args.max_cost_usd,
                pricing_source_url=args.pricing_source_url,
                pricing_checked_on=args.pricing_checked_on,
            )
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0

        if args.command == "sandbox" and args.sandbox_command == "attest-image":
            from getpass import getpass
            passphrase = getpass("Image attestor key passphrase: ")
            attestation = sign_image_attestation(
                image_reference=args.image_reference,
                image_digest=args.image_digest,
                repository=args.repository,
                workflow=args.workflow,
                commit_sha=args.commit_sha,
                run_id=args.run_id,
                signer_id=args.signer_id,
                private_key_path=args.private_key,
                passphrase=passphrase,
            )
            _write_new_json_file(args.output, attestation)
            print(json.dumps({
                "attestation_file": str(args.output),
                "image_reference": args.image_reference,
                "image_digest": args.image_digest,
                "signer_id": args.signer_id,
                "owner_review_confirmed": True,
            }, ensure_ascii=False, indent=2))
            return 0

        if args.command == "sandbox" and args.sandbox_command == "canary-aca":
            plan = validate_aca_sandbox_plan(_load_json_object(args.plan_file))
            try:
                approved_ceiling = Decimal(args.max_approved_spend_usd)
            except (InvalidOperation, TypeError, ValueError) as error:
                raise ValueError("--max-approved-spend-usd must be a valid decimal") from error
            if not approved_ceiling.is_finite() or approved_ceiling <= 0:
                raise ValueError("--max-approved-spend-usd must be greater than zero")
            if Decimal(plan["cost_estimate_usd"]["total"]) > approved_ceiling:
                raise ValueError("plan estimate exceeds --max-approved-spend-usd")
            report_output = _prepare_new_cli_output_path(args.report_output)

            trust_store = load_attestation_trust_store(args.trust_store)
            image_verifier = OwnerSignedImageAttestationVerifier(
                attestation_path=args.image_attestation,
                trust_store=trust_store,
                expected_repository=args.expected_repository,
                expected_workflow=args.expected_workflow,
            )
            credential = None
            group_client = None
            management_client = None
            try:
                try:
                    from azure.identity import DefaultAzureCredential
                except ImportError as error:
                    raise ValueError(
                        "install the reviewed azure-identity dependency before using the live ACA canary"
                    ) from error
                credential = DefaultAzureCredential(exclude_interactive_browser_credential=True)
                group_client, management_client = create_aca_sandbox_clients(
                    region=plan["region"],
                    credential=credential,
                    subscription_id=args.subscription_id,
                    resource_group=args.resource_group,
                    sandbox_group=args.sandbox_group,
                )
                resource_id = (
                    f"/subscriptions/{args.subscription_id}/resourceGroups/{args.resource_group}"
                    f"/providers/Microsoft.App/sandboxGroups/{args.sandbox_group}"
                )
                snapshot_loader = AcaSandboxGroupSnapshotLoader(
                    management_client,
                    group_client,
                    group_name=args.sandbox_group,
                )
                group_verifier = AcaSandboxGroupSnapshotVerifier(
                    snapshot_loader,
                    expected_resource_id=resource_id,
                )
                canary = AcaSandboxGACanary(
                    group_client=group_client,
                    expected_group_resource_id=(
                        f"/subscriptions/{args.subscription_id}/resourceGroups/{args.resource_group}"
                        f"/providers/Microsoft.App/sandboxGroups/{args.sandbox_group}"
                    ),
                    group_policy_verifier=group_verifier,
                    image_attestation_verifier=image_verifier.verify,
                    artifact_store=ArtifactStore(args.artifact_root),
                )
                result = canary.run(
                    plan,
                    authorize_live_provisioning=args.authorize_live_provisioning,
                    acknowledge_no_provider_spend_cap=args.acknowledge_no_provider_spend_cap,
                    max_approved_spend_usd=args.max_approved_spend_usd,
                )
                output = {
                    "canary_operation_succeeded": (
                        not result["errors"]
                        and all(
                            result["cleanup"].get(key) is True
                            for key in ("sandbox_deleted", "sandbox_absent", "image_deleted", "image_absent")
                        )
                        and not any(
                            item["status"] == "Failed"
                            for item in result["report"]["checks"].values()
                        )
                    ),
                    "g_a_qualified": result["qualification_status"] == "qualified",
                    "qualification_status": result["qualification_status"],
                    "report": result["report"],
                    "evidence_bundle_digest": result["evidence_bundle_digest"],
                    "evidence_bundle_size_bytes": result["evidence_bundle_size_bytes"],
                    "cleanup": result["cleanup"],
                    "errors": result["errors"],
                    "azure_hard_spend_cap_enforced": False,
                    "untrusted_project_code_executed": False,
                }
                _write_new_json_file(report_output, output)
                print(json.dumps(output, ensure_ascii=False, indent=2))
                return 0 if output["canary_operation_succeeded"] else 1
            finally:
                for client in (management_client, group_client, credential):
                    close = getattr(client, "close", None) if client is not None else None
                    if callable(close):
                        close()

        if args.command == "sandbox" and args.sandbox_command == "validate-report":
            verifier = load_attestation_trust_store(args.trust_store) if args.trust_store else None
            result = validate_report_file(args.file, attestation_verifier=verifier)
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0 if result["qualified"] else 1

        if args.command == "sandbox" and args.sandbox_command == "init-attestor":
            from getpass import getpass
            first = getpass("Create attestor passphrase (12+ characters): ")
            second = getpass("Confirm attestor passphrase: ")
            if first != second:
                raise ValueError("attestor passphrases do not match")
            result = create_owner_attestor(
                signer_id=args.signer_id,
                private_key_path=args.private_key,
                trust_store_path=args.trust_store,
                passphrase=first,
            )
            result.pop("public_key_base64", None)
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0

        if args.command == "sandbox" and args.sandbox_command == "attest-report":
            from getpass import getpass
            passphrase = getpass("Attestor key passphrase: ")
            result = attest_report_file(
                args.file,
                signer_id=args.signer_id,
                private_key_path=args.private_key,
                trust_store_path=args.trust_store,
                passphrase=passphrase,
                expected_host_fingerprint=collect_host_fingerprint()["fingerprint"],
            )
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0 if result["qualified"] else 1

        if args.command == "deployment" and args.deployment_command == "status":
            print(json.dumps(deployment_ledger_status(), ensure_ascii=False, indent=2))
            return 0

        if args.command == "deployment" and args.deployment_command == "list":
            result = list_deployment_runs(
                args.db, project_id=args.project_id, environment=args.environment
            )
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0

        if args.command == "deployment" and args.deployment_command == "show":
            result = get_deployment_run(args.db, deployment_id=args.deployment_id)
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0

        if args.command == "deployment" and args.deployment_command in {"plan", "deploy"}:
            from software_factory.cloudflare_pages import CloudflarePagesClient, PagesConfig
            from software_factory.deployment_broker import CloudflarePagesDeploymentBroker

            account_id = os.environ.get("CLOUDFLARE_ACCOUNT_ID", "")
            api_token = os.environ.get("CLOUDFLARE_API_TOKEN", "")
            project_names = {
                "preview": os.environ.get("SF_PAGES_PREVIEW_PROJECT", ""),
                "staging": os.environ.get("SF_PAGES_STAGING_PROJECT", ""),
                "production": os.environ.get("SF_PAGES_PRODUCTION_PROJECT", ""),
            }
            if args.deployment_command == "deploy" and not api_token:
                raise ValueError("CLOUDFLARE_API_TOKEN is required for deployment")
            config = PagesConfig(
                account_id=account_id,
                project_names=project_names,
                api_token=api_token or "plan-only",
            )
            client = CloudflarePagesClient(config)
            broker = CloudflarePagesDeploymentBroker(args.db, client)
            common = {
                "environment": args.environment,
                "branch": args.branch,
                "commit_sha": args.commit_sha,
                "factory_project_id": args.project_id,
                "work_item_id": args.work_item_id,
                "previous_deployment_id": args.previous_deployment_id,
            }
            if args.deployment_command == "plan":
                result = broker.plan_static(args.artifact_dir, **common)
                print(json.dumps(result, ensure_ascii=False, indent=2))
                return 0
            result = broker.deploy_static(
                args.artifact_dir,
                approval_id=args.approval_id,
                health_path=args.health_path,
                timeout_seconds=args.timeout_seconds,
                poll_interval_seconds=args.poll_interval_seconds,
                **common,
            )
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0 if result.get("status") == "Healthy" else 1 if result.get("status") in {"Failed", "RolledBack"} else 2

        if args.command == "tool" and args.tool_command == "status":
            print(json.dumps(tool_gateway_status(), ensure_ascii=False, indent=2))
            return 0

        if args.command == "azure-session" and args.azure_session_command == "status":
            print(json.dumps(azure_session_status(), ensure_ascii=False, indent=2))
            return 0

        if args.command == "azure-session" and args.azure_session_command == "verify-pool":
            AzureSessionConfig(pool_endpoint=args.endpoint)
            from urllib.parse import urlsplit
            parts = urlsplit(args.endpoint).path.rstrip("/").split("/")
            token_provider = AzureCliTokenProvider(subscription_id=parts[2])
            verifier = AzureArmPoolPolicyVerifier(
                token_provider=token_provider,
                transport=UrllibTransport(),
            )
            result = verifier.verify_pool(args.endpoint)
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0

        if args.command == "azure-session" and args.azure_session_command == "canary":
            AzureSessionConfig(pool_endpoint=args.endpoint)
            from urllib.parse import urlsplit
            parts = urlsplit(args.endpoint).path.rstrip("/").split("/")
            token_provider = AzureCliTokenProvider(subscription_id=parts[2])
            transport = UrllibTransport()
            verifier = AzureArmPoolPolicyVerifier(
                token_provider=token_provider,
                transport=transport,
            )
            client = AzureCodeInterpreterClient(
                AzureSessionConfig(pool_endpoint=args.endpoint),
                token_provider=token_provider,
                pool_policy_verifier=verifier,
                transport=transport,
            )
            print(
                "Cost notice: this canary allocates one Azure Code Interpreter session, "
                "which is billed in one-hour increments.",
                file=sys.stderr,
            )
            result = run_azure_code_interpreter_canary(client)
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0

        if args.command == "coordinator" and args.coordinator_command == "status":
            print(json.dumps(coordinator_status(), ensure_ascii=False, indent=2))
            return 0

        if args.command == "coordinator" and args.coordinator_command == "run-next":
            with args.fixtures_file.open("r", encoding="utf-8") as stream:
                fixture_data = json.load(stream)
            if not isinstance(fixture_data, dict) or not fixture_data:
                raise ValueError("fixtures file must be a non-empty object keyed by fixture ID")
            fixtures = {}
            for fixture_id, payload in fixture_data.items():
                if (
                    not isinstance(fixture_id, str) or not fixture_id.strip()
                    or not isinstance(payload, dict)
                    or not {"exit_code"} <= set(payload)
                    or set(payload) - {"exit_code", "stdout", "stderr", "artifacts"}
                ):
                    raise ValueError("each fixture must contain exit_code and optional stdout, stderr, artifacts")
                artifacts = payload.get("artifacts", [])
                if not isinstance(artifacts, list):
                    raise ValueError("fixture artifacts must be a list of strings")
                fixtures[fixture_id] = ExecutionResult(
                    exit_code=payload["exit_code"],
                    stdout=payload.get("stdout", ""),
                    stderr=payload.get("stderr", ""),
                    artifacts=tuple(artifacts),
                )
            result = Coordinator(args.db, FixtureRuntime(fixtures)).run_next(
                worker_id=args.worker_id,
                fixture_id=args.fixture_id,
                lease_seconds=args.lease_seconds,
            )
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 1 if result["status"] == "Failed" else 0

        parser.error("Unsupported command")
    except (ValueError, OSError, CloudflarePagesError, OwnerApprovalIdentityError) as error:
        print(f"Error: {error}", file=sys.stderr)
        return 2

    return 0
