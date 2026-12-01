"""Command-line interface for Software Factory."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from software_factory import service
from software_factory.manifest import diagnose_manifest, load_manifest


def _default_database() -> Path:
    return Path.home() / ".software-factory" / "factory.sqlite3"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="sf", description="Software Factory CLI")
    parser.add_argument("--db", type=Path, default=_default_database(), help="Factory SQLite database")
    commands = parser.add_subparsers(dest="command", required=True)

    commands.add_parser("init", help="Initialize the local Factory database")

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
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    try:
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

        parser.error("Unsupported command")
    except ValueError as error:
        print(f"Error: {error}", file=sys.stderr)
        return 2

    return 0
