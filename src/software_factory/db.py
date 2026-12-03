"""SQLite persistence for the Factory control plane."""

from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

SCHEMA_VERSION = 19

_MIGRATIONS = {
    1: """
    CREATE TABLE projects (
        project_id TEXT PRIMARY KEY,
        name TEXT NOT NULL,
        repository TEXT NOT NULL,
        created_at TEXT NOT NULL
    );

    CREATE TABLE work_items (
        work_item_id TEXT PRIMARY KEY,
        project_id TEXT NOT NULL REFERENCES projects(project_id),
        title TEXT NOT NULL,
        description TEXT NOT NULL,
        acceptance_criteria_json TEXT NOT NULL,
        status TEXT NOT NULL DEFAULT 'Created' CHECK (status = 'Created'),
        created_at TEXT NOT NULL
    );

    CREATE INDEX idx_work_items_project_created
        ON work_items(project_id, created_at);

    CREATE TABLE events (
        event_id TEXT PRIMARY KEY,
        aggregate_type TEXT NOT NULL,
        aggregate_id TEXT NOT NULL,
        event_type TEXT NOT NULL,
        payload_json TEXT NOT NULL,
        created_at TEXT NOT NULL
    );

    CREATE INDEX idx_events_aggregate
        ON events(aggregate_type, aggregate_id, created_at);

    CREATE TRIGGER events_no_update
    BEFORE UPDATE ON events
    BEGIN
        SELECT RAISE(ABORT, 'events are append-only');
    END;

    CREATE TRIGGER events_no_delete
    BEFORE DELETE ON events
    BEGIN
        SELECT RAISE(ABORT, 'events are append-only');
    END;
    """,
    2: """
    CREATE TABLE work_items_v2 (
        work_item_id TEXT PRIMARY KEY,
        project_id TEXT NOT NULL REFERENCES projects(project_id),
        title TEXT NOT NULL,
        description TEXT NOT NULL,
        acceptance_criteria_json TEXT NOT NULL,
        status TEXT NOT NULL DEFAULT 'Created'
            CHECK (status IN (
                'Created', 'Clarifying', 'Specified', 'Planned', 'Ready',
                'InProgress', 'Verifying', 'InReview', 'Blocked',
                'Completed', 'Cancelled'
            )),
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        version INTEGER NOT NULL DEFAULT 0 CHECK (version >= 0)
    );

    INSERT INTO work_items_v2 (
        work_item_id, project_id, title, description,
        acceptance_criteria_json, status, created_at, updated_at, version
    )
    SELECT
        work_item_id, project_id, title, description,
        acceptance_criteria_json, status, created_at, created_at, 0
    FROM work_items;

    DROP TABLE work_items;
    ALTER TABLE work_items_v2 RENAME TO work_items;

    CREATE INDEX idx_work_items_project_created
        ON work_items(project_id, created_at);
    """,
    3: """
    CREATE TABLE approvals (
        approval_id TEXT PRIMARY KEY,
        work_item_id TEXT NOT NULL REFERENCES work_items(work_item_id),
        action TEXT NOT NULL CHECK (action IN (
            'worker.execute', 'model.remote', 'git.push', 'git.merge',
            'deploy.preview', 'deploy.staging', 'deploy.production',
            'sdd.artifact.approve'
        )),
        subject_digest TEXT NOT NULL CHECK (length(subject_digest) = 64),
        scope_json TEXT NOT NULL,
        status TEXT NOT NULL DEFAULT 'Pending' CHECK (status IN (
            'Pending', 'Approved', 'Denied', 'Revoked', 'Consumed', 'Expired'
        )),
        expires_at TEXT NOT NULL,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        version INTEGER NOT NULL DEFAULT 0 CHECK (version >= 0),
        approved_at TEXT,
        denied_at TEXT,
        consumed_at TEXT,
        revoked_at TEXT
    );

    CREATE INDEX idx_approvals_work_item_status
        ON approvals(work_item_id, status, created_at);
    """,
    4: """
    CREATE TABLE dispatch_attempts (
        dispatch_id TEXT PRIMARY KEY,
        attempt_id TEXT NOT NULL UNIQUE,
        work_item_id TEXT NOT NULL REFERENCES work_items(work_item_id),
        worker_id TEXT NOT NULL,
        contract_digest TEXT NOT NULL CHECK (length(contract_digest) = 64),
        contract_json TEXT NOT NULL,
        status TEXT NOT NULL DEFAULT 'Created' CHECK (status IN (
            'Created', 'Running', 'Succeeded', 'Failed', 'Cancelled', 'Expired'
        )),
        lease_owner TEXT,
        lease_token_hash TEXT,
        lease_expires_at TEXT,
        fencing_token INTEGER NOT NULL DEFAULT 0 CHECK (fencing_token >= 0),
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        version INTEGER NOT NULL DEFAULT 0 CHECK (version >= 0),
        finished_at TEXT,
        failure_reason TEXT
    );

    CREATE INDEX idx_dispatch_attempts_work_item
        ON dispatch_attempts(work_item_id, created_at);
    CREATE INDEX idx_dispatch_attempts_status_lease
        ON dispatch_attempts(status, lease_expires_at);
    """,
    5: """
    CREATE TABLE verification_runs (
        verification_id TEXT PRIMARY KEY,
        work_item_id TEXT NOT NULL REFERENCES work_items(work_item_id),
        attempt_id TEXT NOT NULL REFERENCES dispatch_attempts(attempt_id),
        work_item_version INTEGER NOT NULL CHECK (work_item_version >= 0),
        contract_digest TEXT NOT NULL CHECK (length(contract_digest) = 64),
        verifier_kind TEXT NOT NULL CHECK (verifier_kind IN ('fixture', 'trusted')),
        trusted INTEGER NOT NULL CHECK (trusted IN (0, 1)),
        result_status TEXT NOT NULL CHECK (result_status IN ('Passed', 'Failed', 'Incomplete')),
        created_at TEXT NOT NULL,
        CHECK ((verifier_kind = 'fixture' AND trusted = 0) OR
               (verifier_kind = 'trusted' AND trusted = 1))
    );

    CREATE INDEX idx_verification_runs_work_item
        ON verification_runs(work_item_id, created_at);
    CREATE INDEX idx_verification_runs_attempt
        ON verification_runs(attempt_id, created_at);

    CREATE TABLE verification_checks (
        check_id TEXT PRIMARY KEY,
        verification_id TEXT NOT NULL REFERENCES verification_runs(verification_id),
        criterion_index INTEGER NOT NULL CHECK (criterion_index >= 0),
        criterion_text TEXT NOT NULL,
        status TEXT NOT NULL CHECK (status IN ('Passed', 'Failed', 'NotRun')),
        evidence_type TEXT NOT NULL,
        evidence_summary TEXT NOT NULL,
        evidence_digest TEXT NOT NULL CHECK (length(evidence_digest) = 64),
        created_at TEXT NOT NULL,
        UNIQUE (verification_id, criterion_index)
    );

    CREATE INDEX idx_verification_checks_run
        ON verification_checks(verification_id, criterion_index);

    CREATE TRIGGER verification_runs_no_update
    BEFORE UPDATE ON verification_runs
    BEGIN
        SELECT RAISE(ABORT, 'verification evidence is append-only');
    END;
    CREATE TRIGGER verification_runs_no_delete
    BEFORE DELETE ON verification_runs
    BEGIN
        SELECT RAISE(ABORT, 'verification evidence is append-only');
    END;
    CREATE TRIGGER verification_checks_no_update
    BEFORE UPDATE ON verification_checks
    BEGIN
        SELECT RAISE(ABORT, 'verification evidence is append-only');
    END;
    CREATE TRIGGER verification_checks_no_delete
    BEFORE DELETE ON verification_checks
    BEGIN
        SELECT RAISE(ABORT, 'verification evidence is append-only');
    END;
    """,
    6: """
    CREATE TABLE review_runs (
        review_id TEXT PRIMARY KEY,
        work_item_id TEXT NOT NULL REFERENCES work_items(work_item_id),
        attempt_id TEXT NOT NULL REFERENCES dispatch_attempts(attempt_id),
        verification_id TEXT NOT NULL REFERENCES verification_runs(verification_id),
        work_item_version INTEGER NOT NULL CHECK (work_item_version >= 0),
        contract_digest TEXT NOT NULL CHECK (length(contract_digest) = 64),
        patch_digest TEXT NOT NULL CHECK (length(patch_digest) = 64),
        worker_id TEXT NOT NULL,
        reviewer_id TEXT NOT NULL,
        reviewer_kind TEXT NOT NULL CHECK (reviewer_kind IN ('fixture', 'trusted')),
        trusted INTEGER NOT NULL CHECK (trusted IN (0, 1)),
        result_status TEXT NOT NULL CHECK (result_status IN ('Accepted', 'ChangesRequested', 'Blocked')),
        summary TEXT NOT NULL,
        created_at TEXT NOT NULL,
        CHECK (worker_id <> reviewer_id),
        CHECK ((reviewer_kind = 'fixture' AND trusted = 0) OR
               (reviewer_kind = 'trusted' AND trusted = 1))
    );

    CREATE INDEX idx_review_runs_work_item
        ON review_runs(work_item_id, created_at);
    CREATE INDEX idx_review_runs_attempt
        ON review_runs(attempt_id, created_at);

    CREATE TABLE review_findings (
        finding_id TEXT PRIMARY KEY,
        review_id TEXT NOT NULL REFERENCES review_runs(review_id),
        severity TEXT NOT NULL CHECK (severity IN ('info', 'warning', 'blocker')),
        category TEXT NOT NULL,
        path TEXT,
        line_start INTEGER CHECK (line_start IS NULL OR line_start > 0),
        line_end INTEGER CHECK (line_end IS NULL OR line_end > 0),
        title TEXT NOT NULL,
        description TEXT NOT NULL,
        created_at TEXT NOT NULL,
        CHECK (line_start IS NULL OR line_end IS NULL OR line_end >= line_start)
    );

    CREATE INDEX idx_review_findings_run
        ON review_findings(review_id, severity);
    CREATE TRIGGER review_runs_no_update
    BEFORE UPDATE ON review_runs
    BEGIN
        SELECT RAISE(ABORT, 'review records are append-only');
    END;
    CREATE TRIGGER review_runs_no_delete
    BEFORE DELETE ON review_runs
    BEGIN
        SELECT RAISE(ABORT, 'review records are append-only');
    END;
    CREATE TRIGGER review_findings_no_update
    BEFORE UPDATE ON review_findings
    BEGIN
        SELECT RAISE(ABORT, 'review records are append-only');
    END;
    CREATE TRIGGER review_findings_no_delete
    BEFORE DELETE ON review_findings
    BEGIN
        SELECT RAISE(ABORT, 'review records are append-only');
    END;
    """,
    7: """
    CREATE TABLE delivery_packages (
        delivery_id TEXT PRIMARY KEY,
        work_item_id TEXT NOT NULL REFERENCES work_items(work_item_id),
        work_item_version INTEGER NOT NULL CHECK (work_item_version >= 0),
        attempt_id TEXT NOT NULL REFERENCES dispatch_attempts(attempt_id),
        verification_id TEXT NOT NULL REFERENCES verification_runs(verification_id),
        review_id TEXT NOT NULL REFERENCES review_runs(review_id),
        approval_id TEXT NOT NULL REFERENCES approvals(approval_id),
        artifact_digest TEXT NOT NULL CHECK (length(artifact_digest) = 64),
        artifact_size_bytes INTEGER NOT NULL CHECK (artifact_size_bytes > 0),
        package_digest TEXT NOT NULL CHECK (length(package_digest) = 64),
        repository TEXT NOT NULL,
        base_branch TEXT NOT NULL,
        proposed_branch TEXT NOT NULL,
        status TEXT NOT NULL DEFAULT 'Prepared' CHECK (status IN (
            'Prepared', 'Authorized', 'HandedOff', 'Cancelled', 'Expired'
        )),
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        version INTEGER NOT NULL DEFAULT 0 CHECK (version >= 0),
        handed_off_at TEXT,
        external_pr_url TEXT
    );

    CREATE INDEX idx_delivery_packages_work_item
        ON delivery_packages(work_item_id, created_at);
    CREATE INDEX idx_delivery_packages_status
        ON delivery_packages(status, updated_at);
    CREATE UNIQUE INDEX idx_delivery_packages_idempotency
        ON delivery_packages(review_id, artifact_digest, base_branch);
    """,
    8: """
    CREATE TABLE capability_tokens (
        token_id TEXT PRIMARY KEY,
        token_hash TEXT NOT NULL UNIQUE CHECK (length(token_hash) = 64),
        attempt_id TEXT NOT NULL REFERENCES dispatch_attempts(attempt_id),
        project_id TEXT NOT NULL,
        work_item_id TEXT NOT NULL REFERENCES work_items(work_item_id),
        worker_id TEXT NOT NULL,
        operation TEXT NOT NULL CHECK (operation IN (
            'filesystem.read', 'filesystem.write', 'process.exec'
        )),
        resource TEXT NOT NULL,
        route TEXT NOT NULL CHECK (route = 'local'),
        fencing_token INTEGER NOT NULL CHECK (fencing_token > 0),
        expires_at TEXT NOT NULL,
        status TEXT NOT NULL DEFAULT 'Issued' CHECK (status IN (
            'Issued', 'Consumed', 'Revoked', 'Expired'
        )),
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        consumed_at TEXT,
        revoked_at TEXT,
        version INTEGER NOT NULL DEFAULT 0 CHECK (version >= 0)
    );

    CREATE INDEX idx_capability_tokens_attempt
        ON capability_tokens(attempt_id, status, expires_at);
    CREATE INDEX idx_capability_tokens_worker
        ON capability_tokens(worker_id, status, expires_at);

    CREATE TRIGGER capability_tokens_scope_immutable
    BEFORE UPDATE OF token_hash, attempt_id, project_id, work_item_id,
                     worker_id, operation, resource, route, fencing_token,
                     expires_at, created_at
    ON capability_tokens
    BEGIN
        SELECT RAISE(ABORT, 'capability token scope is immutable');
    END;

    CREATE TRIGGER capability_tokens_no_delete
    BEFORE DELETE ON capability_tokens
    BEGIN
        SELECT RAISE(ABORT, 'capability token records cannot be deleted');
    END;

    CREATE TRIGGER dispatch_attempt_fence_capabilities
    AFTER UPDATE OF status, fencing_token ON dispatch_attempts
    WHEN NEW.status <> 'Running' OR NEW.fencing_token <> OLD.fencing_token
    BEGIN
        UPDATE capability_tokens
        SET status = 'Revoked',
            revoked_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now'),
            updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now'),
            version = version + 1
        WHERE attempt_id = NEW.attempt_id AND status = 'Issued';
    END;
    """,
    9: """
    CREATE TABLE workforce_plans (
        plan_id TEXT PRIMARY KEY,
        work_item_id TEXT NOT NULL REFERENCES work_items(work_item_id),
        project_id TEXT NOT NULL REFERENCES projects(project_id),
        work_item_version INTEGER NOT NULL CHECK (work_item_version >= 0),
        plan_digest TEXT NOT NULL CHECK (length(plan_digest) = 64),
        plan_json TEXT NOT NULL,
        created_at TEXT NOT NULL,
        UNIQUE (work_item_id, work_item_version, plan_digest)
    );
    CREATE INDEX idx_workforce_plans_work_item
        ON workforce_plans(work_item_id, work_item_version, created_at);

    CREATE TABLE workforce_delegations (
        delegation_id TEXT PRIMARY KEY,
        plan_id TEXT NOT NULL REFERENCES workforce_plans(plan_id),
        task_id TEXT NOT NULL,
        role_id TEXT NOT NULL,
        executor_id TEXT,
        executor_kind TEXT CHECK (executor_kind IS NULL OR executor_kind IN ('agent', 'worker', 'tool')),
        status TEXT NOT NULL CHECK (status IN ('Prepared', 'BlockedUnassigned', 'BlockedDependency')),
        task_digest TEXT NOT NULL CHECK (length(task_digest) = 64),
        task_json TEXT NOT NULL,
        created_at TEXT NOT NULL,
        UNIQUE (plan_id, task_id),
        CHECK ((executor_id IS NULL AND executor_kind IS NULL AND status = 'BlockedUnassigned')
            OR (executor_id IS NOT NULL AND executor_kind IS NOT NULL AND status IN ('Prepared', 'BlockedDependency')))
    );
    CREATE INDEX idx_workforce_delegations_plan
        ON workforce_delegations(plan_id, created_at, task_id);

    CREATE TRIGGER workforce_plans_no_update
    BEFORE UPDATE ON workforce_plans
    BEGIN SELECT RAISE(ABORT, 'workforce plans are immutable'); END;
    CREATE TRIGGER workforce_plans_no_delete
    BEFORE DELETE ON workforce_plans
    BEGIN SELECT RAISE(ABORT, 'workforce plans are immutable'); END;
    CREATE TRIGGER workforce_delegations_no_update
    BEFORE UPDATE ON workforce_delegations
    BEGIN SELECT RAISE(ABORT, 'workforce delegations are immutable'); END;
    CREATE TRIGGER workforce_delegations_no_delete
    BEFORE DELETE ON workforce_delegations
    BEGIN SELECT RAISE(ABORT, 'workforce delegations are immutable'); END;
    """,
    10: """
    CREATE TABLE workforce_delegation_events (
        event_id TEXT PRIMARY KEY,
        delegation_id TEXT NOT NULL REFERENCES workforce_delegations(delegation_id),
        event_type TEXT NOT NULL CHECK (event_type IN (
            'WorkforceDispatchBound', 'WorkforceDelegationCompleted'
        )),
        attempt_id TEXT NOT NULL REFERENCES dispatch_attempts(attempt_id),
        verification_id TEXT REFERENCES verification_runs(verification_id),
        contract_digest TEXT NOT NULL CHECK (length(contract_digest) = 64),
        payload_json TEXT NOT NULL,
        created_at TEXT NOT NULL,
        CHECK (
            (event_type = 'WorkforceDispatchBound' AND verification_id IS NULL)
            OR
            (event_type = 'WorkforceDelegationCompleted' AND verification_id IS NOT NULL)
        )
    );
    CREATE INDEX idx_workforce_delegation_events_delegation
        ON workforce_delegation_events(delegation_id, created_at, event_id);
    CREATE UNIQUE INDEX idx_workforce_delegation_one_dispatch
        ON workforce_delegation_events(delegation_id)
        WHERE event_type = 'WorkforceDispatchBound';
    CREATE UNIQUE INDEX idx_workforce_delegation_one_completion
        ON workforce_delegation_events(delegation_id)
        WHERE event_type = 'WorkforceDelegationCompleted';

    CREATE TRIGGER workforce_delegation_events_no_update
    BEFORE UPDATE ON workforce_delegation_events
    BEGIN SELECT RAISE(ABORT, 'workforce delegation events are append-only'); END;
    CREATE TRIGGER workforce_delegation_events_no_delete
    BEFORE DELETE ON workforce_delegation_events
    BEGIN SELECT RAISE(ABORT, 'workforce delegation events are append-only'); END;
    """,
    11: """
    CREATE TABLE sdd_artifact_revisions (
        revision_id TEXT PRIMARY KEY,
        project_id TEXT NOT NULL REFERENCES projects(project_id),
        work_item_id TEXT NOT NULL REFERENCES work_items(work_item_id),
        work_item_version INTEGER NOT NULL CHECK (work_item_version >= 0),
        artifact_type TEXT NOT NULL CHECK (artifact_type IN (
            'specification', 'technical_plan', 'task_dag', 'decision_log',
            'analysis_report', 'verification_evidence', 'workforce_binding'
        )),
        artifact_id TEXT NOT NULL,
        schema_version INTEGER NOT NULL CHECK (schema_version > 0),
        revision_number INTEGER NOT NULL CHECK (revision_number > 0),
        artifact_digest TEXT NOT NULL CHECK (length(artifact_digest) = 64),
        previous_revision_digest TEXT CHECK (
            previous_revision_digest IS NULL OR length(previous_revision_digest) = 64
        ),
        content_json TEXT NOT NULL,
        provenance_json TEXT NOT NULL,
        actor_id TEXT NOT NULL,
        actor_role TEXT NOT NULL,
        actor_identity_kind TEXT NOT NULL DEFAULT 'caller_asserted'
            CHECK (actor_identity_kind = 'caller_asserted'),
        created_at TEXT NOT NULL,
        UNIQUE (work_item_id, artifact_type, artifact_id, revision_number),
        UNIQUE (work_item_id, artifact_type, artifact_id, artifact_digest)
    );
    CREATE INDEX idx_sdd_revisions_artifact_chain
        ON sdd_artifact_revisions(work_item_id, artifact_type, artifact_id, revision_number);
    CREATE INDEX idx_sdd_revisions_project
        ON sdd_artifact_revisions(project_id, created_at, revision_id);
    CREATE TRIGGER sdd_artifact_revisions_no_update
    BEFORE UPDATE ON sdd_artifact_revisions
    BEGIN SELECT RAISE(ABORT, 'SDD artifact revisions are append-only'); END;
    CREATE TRIGGER sdd_artifact_revisions_no_delete
    BEFORE DELETE ON sdd_artifact_revisions
    BEGIN SELECT RAISE(ABORT, 'SDD artifact revisions are append-only'); END;
    """,

    12: """
    CREATE TABLE approvals_v12 (
        approval_id TEXT PRIMARY KEY,
        work_item_id TEXT NOT NULL REFERENCES work_items(work_item_id),
        action TEXT NOT NULL CHECK (action IN (
            'worker.execute', 'model.remote', 'git.push', 'git.merge',
            'deploy.preview', 'deploy.staging', 'deploy.production',
            'sdd.artifact.approve'
        )),
        subject_digest TEXT NOT NULL CHECK (length(subject_digest) = 64),
        scope_json TEXT NOT NULL,
        status TEXT NOT NULL DEFAULT 'Pending' CHECK (status IN (
            'Pending', 'Approved', 'Denied', 'Revoked', 'Consumed', 'Expired'
        )),
        expires_at TEXT NOT NULL,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        version INTEGER NOT NULL DEFAULT 0 CHECK (version >= 0),
        approved_at TEXT,
        denied_at TEXT,
        consumed_at TEXT,
        revoked_at TEXT
    );
    INSERT INTO approvals_v12(
        approval_id, work_item_id, action, subject_digest, scope_json, status,
        expires_at, created_at, updated_at, version, approved_at, denied_at,
        consumed_at, revoked_at
    )
    SELECT approval_id, work_item_id, action, subject_digest, scope_json, status,
           expires_at, created_at, updated_at, version, approved_at, denied_at,
           consumed_at, revoked_at
    FROM approvals;
    DROP TABLE approvals;
    ALTER TABLE approvals_v12 RENAME TO approvals;
    CREATE INDEX idx_approvals_work_item_status
        ON approvals(work_item_id, status, created_at);

    CREATE TABLE sdd_revision_approval_bindings (
        approval_id TEXT PRIMARY KEY REFERENCES approvals(approval_id),
        revision_id TEXT NOT NULL REFERENCES sdd_artifact_revisions(revision_id),
        artifact_digest TEXT NOT NULL CHECK (length(artifact_digest) = 64),
        created_at TEXT NOT NULL
    );
    CREATE INDEX idx_sdd_revision_approval_revision
        ON sdd_revision_approval_bindings(revision_id, created_at);
    CREATE TRIGGER sdd_revision_approval_binding_validate
    BEFORE INSERT ON sdd_revision_approval_bindings
    WHEN NOT EXISTS (
        SELECT 1
        FROM approvals a
        JOIN sdd_artifact_revisions r ON r.revision_id = NEW.revision_id
        WHERE a.approval_id = NEW.approval_id
          AND a.work_item_id = r.work_item_id
          AND a.action = 'sdd.artifact.approve'
          AND a.subject_digest = r.artifact_digest
          AND NEW.artifact_digest = r.artifact_digest
          AND json_valid(a.scope_json)
          AND json_extract(a.scope_json, '$.project_id') = r.project_id
          AND json_extract(a.scope_json, '$.work_item_id') = r.work_item_id
          AND json_extract(a.scope_json, '$.revision_id') = r.revision_id
          AND json_extract(a.scope_json, '$.artifact_type') = r.artifact_type
          AND json_extract(a.scope_json, '$.artifact_id') = r.artifact_id
          AND json_extract(a.scope_json, '$.revision_number') = CAST(r.revision_number AS TEXT)
          AND (SELECT COUNT(*) FROM json_each(a.scope_json)) = 6
    )
    BEGIN
        SELECT RAISE(ABORT, 'SDD approval must bind the exact revision digest and scope');
    END;
    CREATE TRIGGER sdd_revision_approval_bindings_no_update
    BEFORE UPDATE ON sdd_revision_approval_bindings
    BEGIN SELECT RAISE(ABORT, 'SDD revision approval bindings are append-only'); END;
    CREATE TRIGGER sdd_revision_approval_bindings_no_delete
    BEFORE DELETE ON sdd_revision_approval_bindings
    BEGIN SELECT RAISE(ABORT, 'SDD revision approval bindings are append-only'); END;
    """,
    13: """
    CREATE TABLE sdd_revision_principal_bindings (
        revision_id TEXT PRIMARY KEY REFERENCES sdd_artifact_revisions(revision_id),
        issuer TEXT NOT NULL, subject_id TEXT NOT NULL,
        roles_json TEXT NOT NULL CHECK (json_valid(roles_json)),
        authn_context TEXT NOT NULL,
        assurance_level TEXT NOT NULL CHECK (assurance_level IN ('low', 'substantial', 'high')),
        signer_id TEXT NOT NULL, claims_digest TEXT NOT NULL CHECK (length(claims_digest) = 64),
        created_at TEXT NOT NULL,
        CHECK (length(issuer) BETWEEN 1 AND 256),
        CHECK (length(subject_id) BETWEEN 1 AND 256)
    );
    CREATE INDEX idx_sdd_revision_principal_subject ON sdd_revision_principal_bindings(issuer, subject_id, created_at);
    CREATE TRIGGER sdd_revision_principal_binding_validate
    BEFORE INSERT ON sdd_revision_principal_bindings
    WHEN NOT EXISTS (SELECT 1 FROM sdd_artifact_revisions r WHERE r.revision_id = NEW.revision_id AND r.actor_id = NEW.subject_id)
    BEGIN SELECT RAISE(ABORT, 'attested revision author must match the recorded actor'); END;
    CREATE TRIGGER sdd_revision_principal_bindings_no_update BEFORE UPDATE ON sdd_revision_principal_bindings
    BEGIN SELECT RAISE(ABORT, 'SDD revision principal bindings are append-only'); END;
    CREATE TRIGGER sdd_revision_principal_bindings_no_delete BEFORE DELETE ON sdd_revision_principal_bindings
    BEGIN SELECT RAISE(ABORT, 'SDD revision principal bindings are append-only'); END;
    """,

    14: """
    CREATE TABLE sdd_revision_approval_reviewer_bindings (
        approval_id TEXT NOT NULL REFERENCES approvals(approval_id),
        decision_version INTEGER NOT NULL CHECK (decision_version > 0),
        revision_id TEXT NOT NULL REFERENCES sdd_artifact_revisions(revision_id),
        artifact_digest TEXT NOT NULL CHECK (length(artifact_digest) = 64),
        decision_status TEXT NOT NULL CHECK (decision_status IN ('Approved', 'Denied', 'Revoked')),
        identity_kind TEXT NOT NULL CHECK (identity_kind IN ('caller_asserted', 'externally_attested')),
        issuer TEXT, subject_id TEXT, roles_json TEXT CHECK (roles_json IS NULL OR json_valid(roles_json)),
        authn_context TEXT, assurance_level TEXT,
        signer_id TEXT, claims_digest TEXT, created_at TEXT NOT NULL,
        PRIMARY KEY (approval_id, decision_version),
        CHECK (
            (identity_kind = 'caller_asserted' AND issuer IS NULL AND subject_id IS NULL
             AND roles_json IS NULL AND authn_context IS NULL AND assurance_level IS NULL
             AND signer_id IS NULL AND claims_digest IS NULL)
            OR
            (identity_kind = 'externally_attested' AND issuer IS NOT NULL AND subject_id IS NOT NULL
             AND roles_json IS NOT NULL AND authn_context IS NOT NULL
             AND assurance_level IN ('low', 'substantial', 'high')
             AND signer_id IS NOT NULL AND claims_digest IS NOT NULL
             AND length(claims_digest) = 64 AND json_valid(roles_json)
             AND length(issuer) BETWEEN 1 AND 256
             AND length(subject_id) BETWEEN 1 AND 256
             AND length(authn_context) BETWEEN 1 AND 128
             AND length(signer_id) BETWEEN 1 AND 128)
        )
    );
    CREATE INDEX idx_sdd_revision_reviewer_history
        ON sdd_revision_approval_reviewer_bindings(approval_id, decision_version DESC);
    CREATE TRIGGER sdd_revision_approval_reviewer_binding_validate
    BEFORE INSERT ON sdd_revision_approval_reviewer_bindings
    WHEN NOT EXISTS (
        SELECT 1
        FROM approvals a
        JOIN sdd_revision_approval_bindings b ON b.approval_id = a.approval_id
        JOIN sdd_artifact_revisions r ON r.revision_id = b.revision_id
        WHERE a.approval_id = NEW.approval_id
          AND a.action = 'sdd.artifact.approve'
          AND a.version = NEW.decision_version
          AND a.status = NEW.decision_status
          AND b.revision_id = NEW.revision_id
          AND b.artifact_digest = NEW.artifact_digest
          AND a.subject_digest = NEW.artifact_digest
          AND r.artifact_digest = NEW.artifact_digest
          AND (
              NEW.identity_kind = 'caller_asserted'
              OR (
                  NEW.identity_kind = 'externally_attested'
                  AND EXISTS (
                      SELECT 1 FROM sdd_revision_principal_bindings author
                      WHERE author.revision_id = NEW.revision_id
                        AND author.subject_id <> NEW.subject_id
                  )
                  AND EXISTS (
                      SELECT 1 FROM json_each(NEW.roles_json) role
                      WHERE role.value = 'reviewer'
                  )
              )
          )
    )
    BEGIN SELECT RAISE(ABORT, 'reviewer identity must bind the exact SDD revision and an independent author'); END;
    CREATE TRIGGER sdd_revision_approval_reviewer_bindings_no_update
    BEFORE UPDATE ON sdd_revision_approval_reviewer_bindings
    BEGIN SELECT RAISE(ABORT, 'SDD reviewer bindings are append-only'); END;
    CREATE TRIGGER sdd_revision_approval_reviewer_bindings_no_delete
    BEFORE DELETE ON sdd_revision_approval_reviewer_bindings
    BEGIN SELECT RAISE(ABORT, 'SDD reviewer bindings are append-only'); END;
    """,
    15: """
    CREATE TABLE sdd_revision_evidence_bindings (
        evidence_revision_id TEXT PRIMARY KEY REFERENCES sdd_artifact_revisions(revision_id),
        specification_revision_id TEXT NOT NULL REFERENCES sdd_artifact_revisions(revision_id),
        evidence_digest TEXT NOT NULL CHECK (length(evidence_digest) = 64),
        specification_digest TEXT NOT NULL CHECK (length(specification_digest) = 64),
        source_revision TEXT NOT NULL CHECK (
            length(source_revision) = 40 AND source_revision NOT GLOB '*[^0-9a-f]*'
        ),
        created_at TEXT NOT NULL
    );
    CREATE INDEX idx_sdd_revision_evidence_specification
        ON sdd_revision_evidence_bindings(specification_revision_id, created_at);
    CREATE TRIGGER sdd_revision_evidence_binding_validate
    BEFORE INSERT ON sdd_revision_evidence_bindings
    WHEN NOT EXISTS (
        SELECT 1
        FROM sdd_artifact_revisions evidence
        JOIN sdd_artifact_revisions specification
          ON specification.revision_id = NEW.specification_revision_id
        WHERE evidence.revision_id = NEW.evidence_revision_id
          AND evidence.artifact_type = 'verification_evidence'
          AND evidence.artifact_digest = NEW.evidence_digest
          AND json_extract(evidence.content_json, '$.source_revision') = NEW.source_revision
          AND json_extract(evidence.content_json, '$.specification_id') = specification.artifact_id
          AND evidence.project_id = specification.project_id
          AND evidence.work_item_id = specification.work_item_id
          AND specification.artifact_type = 'specification'
          AND specification.artifact_digest = NEW.specification_digest
    )
    BEGIN SELECT RAISE(ABORT, 'verification evidence must bind the exact specification revision and source commit'); END;
    CREATE TRIGGER sdd_revision_evidence_bindings_no_update
    BEFORE UPDATE ON sdd_revision_evidence_bindings
    BEGIN SELECT RAISE(ABORT, 'SDD verification evidence bindings are append-only'); END;
    CREATE TRIGGER sdd_revision_evidence_bindings_no_delete
    BEFORE DELETE ON sdd_revision_evidence_bindings
    BEGIN SELECT RAISE(ABORT, 'SDD verification evidence bindings are append-only'); END;
    """,

    16: """
    DROP TRIGGER sdd_revision_approval_reviewer_binding_validate;
    CREATE TRIGGER sdd_revision_approval_reviewer_binding_validate
    BEFORE INSERT ON sdd_revision_approval_reviewer_bindings
    WHEN NOT EXISTS (
        SELECT 1
        FROM approvals a
        JOIN sdd_revision_approval_bindings b ON b.approval_id = a.approval_id
        JOIN sdd_artifact_revisions r ON r.revision_id = b.revision_id
        WHERE a.approval_id = NEW.approval_id
          AND a.action = 'sdd.artifact.approve'
          AND a.version = NEW.decision_version
          AND a.status = NEW.decision_status
          AND b.revision_id = NEW.revision_id
          AND b.artifact_digest = NEW.artifact_digest
          AND a.subject_digest = NEW.artifact_digest
          AND r.artifact_digest = NEW.artifact_digest
          AND (
              r.artifact_type <> 'verification_evidence'
              OR EXISTS (
                  SELECT 1 FROM sdd_revision_evidence_bindings evidence
                  WHERE evidence.evidence_revision_id = NEW.revision_id
                    AND evidence.evidence_digest = NEW.artifact_digest
              )
          )
          AND (
              NEW.identity_kind = 'caller_asserted'
              OR (
                  NEW.identity_kind = 'externally_attested'
                  AND EXISTS (
                      SELECT 1 FROM sdd_revision_principal_bindings author
                      WHERE author.revision_id = NEW.revision_id
                        AND author.subject_id <> NEW.subject_id
                  )
                  AND EXISTS (
                      SELECT 1 FROM json_each(NEW.roles_json) role
                      WHERE role.value = 'reviewer'
                  )
              )
          )
    )
    BEGIN SELECT RAISE(ABORT, 'reviewer identity must bind the exact SDD revision, evidence link, and an independent author'); END;
    """,

    17: """
    CREATE TABLE principal_assertion_consumptions (
        assertion_id TEXT PRIMARY KEY CHECK (length(assertion_id) BETWEEN 1 AND 256),
        issuer TEXT NOT NULL CHECK (length(issuer) BETWEEN 1 AND 256),
        subject_id TEXT NOT NULL CHECK (length(subject_id) BETWEEN 1 AND 256),
        audience TEXT NOT NULL CHECK (length(audience) BETWEEN 1 AND 256),
        session_binding_digest TEXT NOT NULL CHECK (
            length(session_binding_digest) = 64
            AND session_binding_digest NOT GLOB '*[^0-9a-f]*'
        ),
        claims_digest TEXT NOT NULL CHECK (
            length(claims_digest) = 64 AND claims_digest NOT GLOB '*[^0-9a-f]*'
        ),
        operation_kind TEXT NOT NULL CHECK (
            operation_kind IN ('sdd.revision.register', 'sdd.approval.decide')
        ),
        operation_id TEXT NOT NULL CHECK (length(operation_id) BETWEEN 1 AND 256),
        consumed_at TEXT NOT NULL
    );
    CREATE INDEX idx_principal_assertion_consumptions_subject
        ON principal_assertion_consumptions(subject_id, consumed_at);
    CREATE TRIGGER principal_assertion_consumptions_no_update
    BEFORE UPDATE ON principal_assertion_consumptions
    BEGIN SELECT RAISE(ABORT, 'principal assertion consumption is append-only'); END;
    CREATE TRIGGER principal_assertion_consumptions_no_delete
    BEFORE DELETE ON principal_assertion_consumptions
    BEGIN SELECT RAISE(ABORT, 'principal assertion consumption is append-only'); END;
    """,


    18: """
    CREATE TABLE deployment_runs (
        deployment_id TEXT PRIMARY KEY,
        project_id TEXT NOT NULL REFERENCES projects(project_id),
        work_item_id TEXT NOT NULL REFERENCES work_items(work_item_id),
        approval_id TEXT NOT NULL UNIQUE REFERENCES approvals(approval_id),
        provider_id TEXT NOT NULL CHECK (provider_id = 'cloudflare_pages'),
        target_id TEXT NOT NULL CHECK (length(target_id) BETWEEN 1 AND 128),
        environment TEXT NOT NULL CHECK (environment IN ('preview', 'staging', 'production')),
        profile TEXT NOT NULL CHECK (profile IN ('static_spa')),
        branch TEXT NOT NULL CHECK (length(branch) BETWEEN 1 AND 128),
        commit_sha TEXT NOT NULL CHECK (
            (length(commit_sha) = 40 OR length(commit_sha) = 64)
            AND commit_sha NOT GLOB '*[^0-9a-f]*'
        ),
        artifact_digest TEXT NOT NULL CHECK (
            length(artifact_digest) = 64 AND artifact_digest NOT GLOB '*[^0-9a-f]*'
        ),
        plan_digest TEXT NOT NULL CHECK (
            length(plan_digest) = 64 AND plan_digest NOT GLOB '*[^0-9a-f]*'
        ),
        previous_deployment_id TEXT,
        provider_deployment_id TEXT,
        deployment_url TEXT,
        status TEXT NOT NULL CHECK (
            status IN ('Prepared', 'Deploying', 'Healthy', 'Failed', 'RolledBack', 'RecoveryRequired')
        ),
        health_status TEXT NOT NULL DEFAULT 'pending' CHECK (
            health_status IN ('pending', 'healthy', 'unhealthy', 'unknown')
        ),
        rollback_status TEXT NOT NULL DEFAULT 'not_attempted' CHECK (
            rollback_status IN ('not_attempted', 'not_needed', 'succeeded', 'failed', 'unavailable_no_previous_release')
        ),
        error_type TEXT,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        version INTEGER NOT NULL DEFAULT 0 CHECK (version >= 0),
        CHECK (environment <> 'preview' OR previous_deployment_id IS NULL)
    );
    CREATE INDEX idx_deployment_runs_project_environment
        ON deployment_runs(project_id, environment, created_at DESC);
    CREATE INDEX idx_deployment_runs_artifact_promotion
        ON deployment_runs(project_id, artifact_digest, commit_sha, environment, status);
    CREATE TRIGGER deployment_runs_validate_approval
    BEFORE INSERT ON deployment_runs
    WHEN NOT EXISTS (
        SELECT 1
        FROM approvals a
        JOIN work_items w ON w.work_item_id = a.work_item_id
        WHERE a.approval_id = NEW.approval_id
          AND a.work_item_id = NEW.work_item_id
          AND w.project_id = NEW.project_id
          AND a.action = 'deploy.' || NEW.environment
          AND a.subject_digest = NEW.plan_digest
          AND a.status = 'Consumed'
          AND json_extract(a.scope_json, '$.project_id') = NEW.project_id
          AND json_extract(a.scope_json, '$.work_item_id') = NEW.work_item_id
          AND json_extract(a.scope_json, '$.provider_id') = NEW.provider_id
          AND json_extract(a.scope_json, '$.target_id') = NEW.target_id
          AND json_extract(a.scope_json, '$.environment') = NEW.environment
          AND json_extract(a.scope_json, '$.branch') = NEW.branch
          AND json_extract(a.scope_json, '$.commit_sha') = NEW.commit_sha
          AND json_extract(a.scope_json, '$.artifact_digest') = NEW.artifact_digest
          AND json_extract(a.scope_json, '$.plan_digest') = NEW.plan_digest
          AND json_extract(a.scope_json, '$.previous_deployment_id') = COALESCE(NEW.previous_deployment_id, 'none')
    )
    BEGIN SELECT RAISE(ABORT, 'deployment run must bind an exact consumed deployment approval'); END;
    CREATE TRIGGER deployment_runs_validate_promotion
    BEFORE INSERT ON deployment_runs
    WHEN (
        NEW.environment = 'staging'
        AND NOT EXISTS (
            SELECT 1 FROM deployment_runs lower_run
            WHERE lower_run.project_id = NEW.project_id
              AND lower_run.environment = 'preview'
              AND lower_run.artifact_digest = NEW.artifact_digest
              AND lower_run.commit_sha = NEW.commit_sha
              AND lower_run.status = 'Healthy'
        )
    ) OR (
        NEW.environment = 'production'
        AND NOT EXISTS (
            SELECT 1 FROM deployment_runs lower_run
            WHERE lower_run.project_id = NEW.project_id
              AND lower_run.environment = 'staging'
              AND lower_run.artifact_digest = NEW.artifact_digest
              AND lower_run.commit_sha = NEW.commit_sha
              AND lower_run.status = 'Healthy'
        )
    )
    BEGIN SELECT RAISE(ABORT, 'deployment promotion requires a healthy lower-environment run for the same artifact and commit'); END;
    CREATE TRIGGER deployment_runs_update_guard
    BEFORE UPDATE ON deployment_runs
    WHEN
        NEW.deployment_id <> OLD.deployment_id
        OR NEW.project_id <> OLD.project_id
        OR NEW.work_item_id <> OLD.work_item_id
        OR NEW.approval_id <> OLD.approval_id
        OR NEW.provider_id <> OLD.provider_id
        OR NEW.target_id <> OLD.target_id
        OR NEW.environment <> OLD.environment
        OR NEW.profile <> OLD.profile
        OR NEW.branch <> OLD.branch
        OR NEW.commit_sha <> OLD.commit_sha
        OR NEW.artifact_digest <> OLD.artifact_digest
        OR NEW.plan_digest <> OLD.plan_digest
        OR COALESCE(NEW.previous_deployment_id, '') <> COALESCE(OLD.previous_deployment_id, '')
        OR NEW.created_at <> OLD.created_at
        OR NEW.version <> OLD.version + 1
        OR (NEW.status = 'Deploying' AND (NEW.provider_deployment_id IS NULL OR NEW.deployment_url IS NULL))
        OR (NEW.status = 'Healthy' AND (
            NEW.provider_deployment_id IS NULL OR NEW.deployment_url IS NULL
            OR NEW.health_status <> 'healthy'
        ))
        OR (NEW.status = 'RolledBack' AND (
            NEW.rollback_status <> 'succeeded' OR NEW.health_status <> 'healthy'
        ))
        OR (NEW.status = 'RecoveryRequired' AND (
            NEW.health_status NOT IN ('unknown', 'unhealthy')
            AND NEW.rollback_status NOT IN ('failed', 'unavailable_no_previous_release')
        ))
        OR NOT (
            (OLD.status = 'Prepared' AND NEW.status IN ('Deploying', 'Failed', 'RecoveryRequired'))
            OR (OLD.status = 'Deploying' AND NEW.status IN ('Healthy', 'Failed', 'RolledBack', 'RecoveryRequired'))
            OR (OLD.status = 'Healthy' AND NEW.status IN ('RolledBack', 'RecoveryRequired'))
        )
    BEGIN SELECT RAISE(ABORT, 'invalid deployment run state transition or immutable field change'); END;
    CREATE TRIGGER deployment_runs_no_delete
    BEFORE DELETE ON deployment_runs
    BEGIN SELECT RAISE(ABORT, 'deployment runs are retained for audit'); END;
    """,


    19: """
    CREATE TABLE approval_principal_bindings (
        binding_id TEXT PRIMARY KEY,
        approval_id TEXT NOT NULL REFERENCES approvals(approval_id),
        decision_version INTEGER NOT NULL CHECK (decision_version >= 1),
        decision_status TEXT NOT NULL CHECK (decision_status IN ('Approved', 'Denied', 'Revoked')),
        action TEXT NOT NULL,
        subject_digest TEXT NOT NULL CHECK (
            length(subject_digest) = 64 AND subject_digest NOT GLOB '*[^0-9a-f]*'
        ),
        issuer TEXT NOT NULL,
        subject_id TEXT NOT NULL,
        roles_json TEXT NOT NULL CHECK (json_valid(roles_json)),
        authn_context TEXT NOT NULL,
        assurance_level TEXT NOT NULL CHECK (assurance_level IN ('low', 'substantial', 'high')),
        signer_id TEXT NOT NULL,
        claims_digest TEXT NOT NULL CHECK (
            length(claims_digest) = 64 AND claims_digest NOT GLOB '*[^0-9a-f]*'
        ),
        assertion_id TEXT NOT NULL UNIQUE,
        audience TEXT NOT NULL,
        session_binding_digest TEXT NOT NULL CHECK (
            length(session_binding_digest) = 64 AND session_binding_digest NOT GLOB '*[^0-9a-f]*'
        ),
        attestation_json TEXT NOT NULL CHECK (json_valid(attestation_json)),
        created_at TEXT NOT NULL,
        UNIQUE(approval_id, decision_version)
    );
    CREATE INDEX idx_approval_principal_bindings_approval
        ON approval_principal_bindings(approval_id, decision_version DESC);
    CREATE TRIGGER approval_principal_bindings_validate
    BEFORE INSERT ON approval_principal_bindings
    WHEN NOT EXISTS (
        SELECT 1 FROM approvals a
        WHERE a.approval_id = NEW.approval_id
          AND a.version = NEW.decision_version
          AND a.status = NEW.decision_status
          AND a.action = NEW.action
          AND a.subject_digest = NEW.subject_digest
          AND NEW.issuer = 'software-factory-local-owner'
          AND NEW.signer_id = 'local-owner:' || NEW.subject_id
          AND NEW.assurance_level = 'substantial'
          AND NEW.audience = 'software-factory-approval-cli'
          AND NEW.authn_context = 'local-passphrase-protected-ed25519'
          AND json_extract(NEW.attestation_json, '$.issuer') = NEW.issuer
          AND json_extract(NEW.attestation_json, '$.subject_id') = NEW.subject_id
          AND json_extract(NEW.attestation_json, '$.authn_context') = NEW.authn_context
          AND json_extract(NEW.attestation_json, '$.assurance_level') = NEW.assurance_level
          AND json_extract(NEW.attestation_json, '$.attestation.signer_id') = NEW.signer_id
          AND json_extract(NEW.attestation_json, '$.audience') = NEW.audience
          AND json_extract(NEW.attestation_json, '$.session_binding_digest') = NEW.session_binding_digest
          AND json_extract(NEW.attestation_json, '$.assertion_id') = NEW.assertion_id
          AND EXISTS (
              SELECT 1 FROM json_each(NEW.roles_json) r WHERE r.value = 'approver'
          )
          AND EXISTS (
              SELECT 1 FROM json_each(NEW.attestation_json, '$.roles') r WHERE r.value = 'approver'
          )
    )
    BEGIN SELECT RAISE(ABORT, 'approval principal binding must match the exact signed decision'); END;
    CREATE TRIGGER approval_principal_bindings_no_update
    BEFORE UPDATE ON approval_principal_bindings
    BEGIN SELECT RAISE(ABORT, 'approval principal bindings are immutable'); END;
    CREATE TRIGGER approval_principal_bindings_no_delete
    BEFORE DELETE ON approval_principal_bindings
    BEGIN SELECT RAISE(ABORT, 'approval principal bindings are retained for audit'); END;

    DROP TRIGGER deployment_runs_validate_approval;
    CREATE TRIGGER deployment_runs_validate_approval
    BEFORE INSERT ON deployment_runs
    WHEN NOT EXISTS (
        SELECT 1
        FROM approvals a
        JOIN work_items w ON w.work_item_id = a.work_item_id
        JOIN approval_principal_bindings p
          ON p.approval_id = a.approval_id
         AND p.decision_version = a.version - 1
        WHERE a.approval_id = NEW.approval_id
          AND a.work_item_id = NEW.work_item_id
          AND w.project_id = NEW.project_id
          AND a.action = 'deploy.' || NEW.environment
          AND a.subject_digest = NEW.plan_digest
          AND a.status = 'Consumed'
          AND p.decision_status = 'Approved'
          AND p.action = a.action
          AND p.subject_digest = a.subject_digest
          AND p.issuer = 'software-factory-local-owner'
          AND p.signer_id = 'local-owner:' || p.subject_id
          AND p.assurance_level = 'substantial'
          AND p.audience = 'software-factory-approval-cli'
          AND p.authn_context = 'local-passphrase-protected-ed25519'
          AND json_extract(p.roles_json, '$[0]') = 'approver'
          AND json_extract(a.scope_json, '$.project_id') = NEW.project_id
          AND json_extract(a.scope_json, '$.work_item_id') = NEW.work_item_id
          AND json_extract(a.scope_json, '$.provider_id') = NEW.provider_id
          AND json_extract(a.scope_json, '$.target_id') = NEW.target_id
          AND json_extract(a.scope_json, '$.environment') = NEW.environment
          AND json_extract(a.scope_json, '$.branch') = NEW.branch
          AND json_extract(a.scope_json, '$.commit_sha') = NEW.commit_sha
          AND json_extract(a.scope_json, '$.artifact_digest') = NEW.artifact_digest
          AND json_extract(a.scope_json, '$.plan_digest') = NEW.plan_digest
          AND json_extract(a.scope_json, '$.previous_deployment_id') = COALESCE(NEW.previous_deployment_id, 'none')
    )
    BEGIN SELECT RAISE(ABORT, 'deployment run requires exact consumed approval with trusted owner attestation'); END;
    """,

}


def connect(database_path: str | Path) -> sqlite3.Connection:
    """Open the Factory database and apply any pending schema migrations."""
    path = Path(database_path).expanduser().resolve()
    path.parent.mkdir(parents=True, exist_ok=True)

    connection = sqlite3.connect(path, timeout=5.0)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    connection.execute("PRAGMA busy_timeout = 5000")
    connection.execute("PRAGMA journal_mode = WAL")
    try:
        _ensure_schema(connection)
    except Exception:
        connection.close()
        raise
    return connection


@contextmanager
def session(database_path: str | Path) -> Iterator[sqlite3.Connection]:
    """Provide a transaction-scoped connection and always close it."""
    connection = connect(database_path)
    try:
        with connection:
            yield connection
    finally:
        connection.close()


def _ensure_schema(connection: sqlite3.Connection) -> None:
    connection.execute(
        """
        CREATE TABLE IF NOT EXISTS schema_migrations (
            version INTEGER PRIMARY KEY,
            applied_at TEXT NOT NULL
        )
        """
    )
    row = connection.execute(
        "SELECT COALESCE(MAX(version), 0) AS version FROM schema_migrations"
    ).fetchone()
    current_version = int(row["version"])

    if current_version > SCHEMA_VERSION:
        raise RuntimeError(
            f"Database schema version {current_version} is newer than "
            f"supported version {SCHEMA_VERSION}"
        )

    for version, migration_sql in sorted(_MIGRATIONS.items()):
        if version <= current_version:
            continue

        # executescript commits any pending implicit transaction first, so the
        # explicit transaction is part of the script and covers DDL + version.
        script = f"""
        BEGIN IMMEDIATE;
        {migration_sql}
        INSERT INTO schema_migrations(version, applied_at)
        VALUES ({version}, strftime('%Y-%m-%dT%H:%M:%fZ', 'now'));
        COMMIT;
        """
        try:
            connection.executescript(script)
        except Exception:
            connection.rollback()
            raise
