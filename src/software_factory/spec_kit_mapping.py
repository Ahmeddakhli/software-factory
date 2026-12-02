"""Validate explicit Spec Kit to Factory SDD mappings without importing or persisting."""

from __future__ import annotations

from typing import Any, Mapping

from software_factory.sdd_preview import preview_sdd_bundle
from software_factory.sdd_contracts import validate_specification, validate_task_dag
from software_factory.spec_kit_preview import preview_spec_kit_feature


class SpecKitMappingError(ValueError):
    """Raised when an explicit Spec Kit-to-Factory mapping is incomplete or stale."""


def validate_spec_kit_mapping(
    database_path: str,
    scaffold_root: str,
    feature_dir: str,
    mapping: Mapping[str, Any],
) -> dict[str, Any]:
    """Validate source digests, crosswalks, Factory contracts, and WorkItem binding."""
    source_preview = preview_spec_kit_feature(scaffold_root, feature_dir)
    data = _object(mapping, "mapping")
    _exact_keys(data, {
        "schema_version", "artifact_type", "artifact_id", "source",
        "source_mappings", "specification", "technical_plan", "task_dag",
        "analysis_report", "decision_log", "verification_evidence",
        "workforce_binding",
    }, "mapping")
    if type(data["schema_version"]) is not int or data["schema_version"] != 1 or data["artifact_type"] != "spec_kit_mapping":
        raise SpecKitMappingError("unsupported Spec Kit mapping schema")
    _text(data["artifact_id"], "artifact_id", 256)

    source = _object(data["source"], "source")
    _exact_keys(source, {"version", "commit", "feature_dir", "files"}, "source")
    if (
        source["version"] != source_preview["source"]["version"]
        or source["commit"] != source_preview["source"]["commit"]
        or source["feature_dir"] != source_preview["feature_dir"]
    ):
        raise SpecKitMappingError("mapping source pin or feature directory is stale")
    files = _object(source["files"], "source.files")
    expected_files = source_preview["source_files"]
    if set(files) != {"spec.md", "plan.md", "tasks.md"}:
        raise SpecKitMappingError("source.files must bind spec.md, plan.md, and tasks.md exactly")
    for name in ("spec.md", "plan.md", "tasks.md"):
        source_file = expected_files[name]
        if source_file is None:
            raise SpecKitMappingError(f"Spec Kit source file is missing: {name}")
        entry = _object(files[name], f"source.files.{name}")
        _exact_keys(entry, {"path", "sha256"}, f"source.files.{name}")
        if entry["path"] != source_file["path"] or entry["sha256"] != source_file["sha256"]:
            raise SpecKitMappingError(f"source digest does not match current Spec Kit file: {name}")

    spec = validate_specification(_object(data["specification"], "specification"))
    plan = _object(data["technical_plan"], "technical_plan")
    dag = validate_task_dag(
        _object(data["task_dag"], "task_dag"), specification=spec
    )
    analysis = _object(data["analysis_report"], "analysis_report")
    decision_log = _optional_object(data["decision_log"], "decision_log")
    evidence = _optional_object(data["verification_evidence"], "verification_evidence")
    workforce_binding = _optional_object(data["workforce_binding"], "workforce_binding")

    mapping_coverage = _validate_source_mappings(
        data["source_mappings"],
        source_preview=source_preview,
        specification=spec,
        task_dag=dag,
    )
    preview = preview_sdd_bundle(
        database_path,
        specification=spec,
        technical_plan=plan,
        task_dag=dag,
        analysis_report=analysis,
        decision_log=decision_log,
        verification_evidence=evidence,
        workforce_binding=workforce_binding,
    )
    return {
        "valid": True,
        "mapping_artifact_id": data["artifact_id"],
        "source": {
            "version": source_preview["source"]["version"],
            "commit": source_preview["source"]["commit"],
            "feature_dir": source_preview["feature_dir"],
            "provenance_verified": False,
        },
        "source_mapping_coverage": mapping_coverage,
        "factory_preview": preview,
        "manual_review_required": True,
        "adoption": "disabled_review_required",
        "persistence_performed": False,
        "execution_performed": False,
        "dispatch_performed": False,
    }


def _validate_source_mappings(
    value: Any,
    *,
    source_preview: Mapping[str, Any],
    specification: Mapping[str, Any],
    task_dag: Mapping[str, Any],
) -> dict[str, Any]:
    if not isinstance(value, list) or len(value) > 500:
        raise SpecKitMappingError("source_mappings must be a bounded list")
    source_sets = {
        "requirement": set(source_preview["observed_structure"]["specification"]["requirement_ids"]),
        "success_criterion": set(source_preview["observed_structure"]["specification"]["success_criteria_ids"]),
        "task": set(source_preview["observed_structure"]["task_dag"]["task_ids"]),
    }
    factory_sets = {
        "specification_requirement": {
            item["id"] for item in specification.get("requirements", [])
            if isinstance(item, dict) and isinstance(item.get("id"), str)
        },
        "specification_success_criterion": {
            item["id"] for item in specification.get("success_criteria", [])
            if isinstance(item, dict) and isinstance(item.get("id"), str)
        },
        "task_dag_task": {
            item["id"] for item in task_dag.get("tasks", [])
            if isinstance(item, dict) and isinstance(item.get("id"), str)
        },
    }
    expected_factory_kind = {
        "requirement": "specification_requirement",
        "success_criterion": "specification_success_criterion",
        "task": "task_dag_task",
    }
    seen_sources: set[tuple[str, str]] = set()
    seen_targets: set[tuple[str, str]] = set()
    covered: dict[str, set[str]] = {kind: set() for kind in source_sets}
    for index, item in enumerate(value):
        where = f"source_mappings[{index}]"
        record = _object(item, where)
        _exact_keys(record, {"source_kind", "source_id", "factory_kind", "factory_id"}, where)
        source_kind = record["source_kind"]
        if not isinstance(source_kind, str) or source_kind not in source_sets:
            raise SpecKitMappingError(f"{where}.source_kind is unsupported")
        _text(record["source_id"], f"{where}.source_id", 128)
        _text(record["factory_id"], f"{where}.factory_id", 128)
        if record["factory_kind"] != expected_factory_kind[source_kind]:
            raise SpecKitMappingError(f"{where}.factory_kind does not match source_kind")
        source_key = (source_kind, record["source_id"])
        target_key = (record["factory_kind"], record["factory_id"])
        if source_key in seen_sources:
            raise SpecKitMappingError(f"duplicate upstream source mapping: {source_key}")
        if target_key in seen_targets:
            raise SpecKitMappingError(f"duplicate Factory target mapping: {target_key}")
        if record["source_id"] not in source_sets[source_kind]:
            raise SpecKitMappingError(f"{where} references an unknown upstream ID")
        if record["factory_id"] not in factory_sets[record["factory_kind"]]:
            raise SpecKitMappingError(f"{where} references an unknown Factory artifact ID")
        seen_sources.add(source_key)
        seen_targets.add(target_key)
        covered[source_kind].add(record["source_id"])

    missing = {
        kind: sorted(ids - covered[kind])
        for kind, ids in source_sets.items()
        if ids - covered[kind]
    }
    if missing:
        raise SpecKitMappingError(f"upstream IDs are not mapped to Factory artifacts: {missing}")
    return {
        "upstream_counts": {kind: len(ids) for kind, ids in source_sets.items()},
        "mapped_counts": {kind: len(covered[kind]) for kind in source_sets},
        "complete": True,
    }


def _object(value: Any, where: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise SpecKitMappingError(f"{where} must be an object")
    return value


def _optional_object(value: Any, where: str) -> dict[str, Any] | None:
    return None if value is None else _object(value, where)


def _exact_keys(value: dict[str, Any], expected: set[str], where: str) -> None:
    actual = set(value)
    missing = expected - actual
    unknown = actual - expected
    if missing:
        raise SpecKitMappingError(f"{where} is missing fields: {', '.join(sorted(missing))}")
    if unknown:
        raise SpecKitMappingError(f"{where} contains unknown fields: {', '.join(sorted(unknown))}")


def _text(value: Any, where: str, maximum: int) -> None:
    if not isinstance(value, str) or not value.strip() or len(value) > maximum:
        raise SpecKitMappingError(f"{where} must be a non-empty string of at most {maximum} characters")
