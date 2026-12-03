"""Approval-gated Cloudflare Pages deployment broker with persistent run tracking."""
from __future__ import annotations

from pathlib import Path
from typing import Callable
from typing import Any

from software_factory.cloudflare_pages import (
    CloudflarePagesClient,
    CloudflarePagesError,
    DuplicateDeploymentRunError,
)
from software_factory.deployment_store import (
    DeploymentLedgerError,
    DeploymentRunAuthorizer,
    get_deployment_run_by_approval,
    list_deployment_runs,
    transition_deployment_run,
)


class CloudflarePagesDeploymentBroker:
    def __init__(
        self,
        database_path: str | Path,
        client: CloudflarePagesClient,
        *,
        qualification_check: Callable[[], bool] | None = None,
        approval_identity_check: Callable[[], bool] | None = None,
    ):
        self.database_path = Path(database_path)
        self.base_client = client
        self.qualification_check = qualification_check or client.qualification_check
        self.approval_identity_check = approval_identity_check or (lambda: False)

    def plan_static(self, output_directory: str | Path, **kwargs: Any) -> dict[str, Any]:
        return self.base_client.plan_static(output_directory, **kwargs)

    def deploy_static(
        self,
        output_directory: str | Path,
        *,
        environment: str,
        branch: str,
        commit_sha: str,
        approval_id: str,
        factory_project_id: str,
        work_item_id: str,
        previous_deployment_id: str | None = None,
        health_path: str = "/",
        timeout_seconds: int = 600,
        poll_interval_seconds: int = 5,
    ) -> dict[str, Any]:
        client = CloudflarePagesClient(
            self.base_client.config,
            transport=self.base_client.transport,
            authorizer=DeploymentRunAuthorizer(
                self.database_path, identity_check=self.approval_identity_check
            ),
            qualification_check=self.qualification_check,
        )
        plan = client.plan_static(
            output_directory,
            environment=environment,
            branch=branch,
            commit_sha=commit_sha,
            factory_project_id=factory_project_id,
            work_item_id=work_item_id,
            previous_deployment_id=previous_deployment_id,
        )

        existing = get_deployment_run_by_approval(
            self.database_path, approval_id=approval_id
        )
        if existing is not None:
            if (
                existing["plan_digest"] != plan["plan_digest"]
                or existing["project_id"] != factory_project_id
                or existing["work_item_id"] != work_item_id
            ):
                raise DeploymentLedgerError(
                    "approval already has a deployment run for a different deployment plan or WorkItem"
                )
            return {"status": existing["status"], "idempotent": True, "run": existing}

        project = client.config.project_names.get(environment)
        if project is None:
            raise CloudflarePagesError("environment must be preview, staging, or production")
        if not self.qualification_check():
            raise CloudflarePagesError(
                "deployment blocked: the current sandbox environment is not qualified"
            )
        previous = None
        if previous_deployment_id is not None:
            if environment == "preview":
                raise CloudflarePagesError("preview deployments do not support rollback targets")
            previous = next(
                (
                    run for run in list_deployment_runs(
                        self.database_path,
                        project_id=factory_project_id,
                        environment=environment,
                    )
                    if run["provider_deployment_id"] == previous_deployment_id
                    and run["status"] == "Healthy"
                    and run["target_id"] == project
                    and isinstance(run["deployment_url"], str)
                ),
                None,
            )
            if previous is None:
                raise CloudflarePagesError(
                    "rollback target must be a Factory-recorded healthy deployment for this exact project and environment"
                )
            client._validate_deployment_url(previous["deployment_url"])

        try:
            created = client.deploy_static(
                output_directory,
                environment=environment,
                branch=branch,
                commit_sha=commit_sha,
                approval_id=approval_id,
                factory_project_id=factory_project_id,
                work_item_id=work_item_id,
                previous_deployment_id=previous_deployment_id,
            )
        except Exception as error:
            if (
                isinstance(error, DeploymentLedgerError)
                and str(error).startswith(
                    "deployment blocked: trusted owner approval identity provider is not configured"
                )
            ):
                raise CloudflarePagesError(str(error)) from error
            run = get_deployment_run_by_approval(
                self.database_path, approval_id=approval_id
            )
            if run is None:
                raise
            if isinstance(error, DuplicateDeploymentRunError):
                return {"status": run["status"], "idempotent": True, "run": run}
            if run["status"] == "Prepared":
                next_status = "Failed" if environment == "preview" else "RecoveryRequired"
                run = transition_deployment_run(
                    self.database_path,
                    deployment_id=run["deployment_id"],
                    expected_version=run["version"],
                    status=next_status,
                    health_status="unknown",
                    rollback_status="not_attempted",
                    error_type=type(error).__name__,
                )
            return {
                "status": run["status"],
                "reason": type(error).__name__,
                "run": run,
            }

        deployment_run_id = created.get("deployment_run_id")
        if not deployment_run_id:
            raise CloudflarePagesError("provider adapter did not return a persistent deployment run ID")
        run = get_deployment_run_by_approval(
            self.database_path, approval_id=approval_id
        )
        if run is None or run["deployment_id"] != deployment_run_id:
            raise DeploymentLedgerError("persistent deployment run does not match provider authorization")

        try:
            run = transition_deployment_run(
                self.database_path,
                deployment_id=deployment_run_id,
                expected_version=run["version"],
                status="Deploying",
                provider_deployment_id=created["deployment_id"],
                deployment_url=created["url"],
            )
        except Exception as error:
            current = get_deployment_run_by_approval(
                self.database_path, approval_id=approval_id
            )
            if current is not None and current["status"] == "Prepared":
                transition_deployment_run(
                    self.database_path,
                    deployment_id=deployment_run_id,
                    expected_version=current["version"],
                    status="RecoveryRequired",
                    health_status="unknown",
                    rollback_status="not_attempted",
                    error_type=type(error).__name__,
                )
            raise

        try:
            client.wait_for_deployment(
                project,
                created["deployment_id"],
                timeout_seconds=timeout_seconds,
                poll_interval_seconds=poll_interval_seconds,
            )
        except Exception as error:
            next_status = "Failed" if environment == "preview" else "RecoveryRequired"
            run = transition_deployment_run(
                self.database_path,
                deployment_id=deployment_run_id,
                expected_version=run["version"],
                status=next_status,
                health_status="unknown",
                rollback_status="not_attempted",
                error_type=type(error).__name__,
            )
            return {
                **created,
                "status": run["status"],
                "reason": type(error).__name__,
                "run": run,
            }

        try:
            health = client.health_check(created["url"], path=health_path)
        except Exception as error:
            health = {"healthy": False, "status_code": None, "error": type(error).__name__}

        if health["healthy"]:
            run = transition_deployment_run(
                self.database_path,
                deployment_id=deployment_run_id,
                expected_version=run["version"],
                status="Healthy",
                health_status="healthy",
                rollback_status="not_needed",
            )
            return {**created, "status": run["status"], "health_check": health, "run": run}

        if environment == "preview":
            run = transition_deployment_run(
                self.database_path,
                deployment_id=deployment_run_id,
                expected_version=run["version"],
                status="Failed",
                health_status="unhealthy",
                rollback_status="not_attempted",
                error_type=health.get("error") or "HealthCheckFailed",
            )
            return {**created, "status": run["status"], "health_check": health, "run": run}

        if previous is None:
            run = transition_deployment_run(
                self.database_path,
                deployment_id=deployment_run_id,
                expected_version=run["version"],
                status="RecoveryRequired",
                health_status="unhealthy",
                rollback_status="unavailable_no_previous_release",
                error_type=health.get("error") or "HealthCheckFailed",
            )
            return {**created, "status": run["status"], "health_check": health, "run": run}

        try:
            rollback_result = client.rollback(environment, previous_deployment_id)
            rollback_id = rollback_result.get("id", previous_deployment_id)
            rollback_url = rollback_result.get("url", previous["deployment_url"])
            client._validate_deployment_url(rollback_url)
            client.wait_for_deployment(
                project,
                rollback_id,
                timeout_seconds=timeout_seconds,
                poll_interval_seconds=poll_interval_seconds,
            )
            rollback_health = client.health_check(rollback_url, path=health_path)
            if rollback_health["healthy"]:
                run = transition_deployment_run(
                    self.database_path,
                    deployment_id=deployment_run_id,
                    expected_version=run["version"],
                    status="RolledBack",
                    health_status="healthy",
                    rollback_status="succeeded",
                    error_type="HealthCheckFailedBeforeRollback",
                )
                return {
                    **created,
                    "status": run["status"],
                    "health_check": health,
                    "rollback_health_check": rollback_health,
                    "rollback_deployment_id": rollback_id,
                    "run": run,
                }
            rollback_error = "RollbackHealthCheckFailed"
        except Exception as error:
            rollback_health = {"healthy": False, "error": type(error).__name__}
            rollback_error = type(error).__name__

        run = transition_deployment_run(
            self.database_path,
            deployment_id=deployment_run_id,
            expected_version=run["version"],
            status="RecoveryRequired",
            health_status="unhealthy",
            rollback_status="failed",
            error_type=rollback_error,
        )
        return {
            **created,
            "status": run["status"],
            "health_check": health,
            "rollback_health_check": rollback_health,
            "rollback_status": "failed",
            "run": run,
        }
