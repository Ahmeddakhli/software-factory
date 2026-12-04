# Local-first Software Factory Quickstart

**Scope:** first-time local installation and declarative intake only. This guide does not execute project code, enable Workers, call model providers, or deploy anything.

## Requirements

- Linux or macOS shell (Windows users can use WSL).
- Python 3.12 or newer.
- Git.

## 1. Clone and install the Factory

```bash
git clone https://github.com/Ahmeddakhli/software-factory.git
cd software-factory

python3 --version  # confirm Python 3.12 or newer
python3 -m venv .venv
. .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install -e ".[dev]"
```

The `dev` extra installs the test runner and the optional cryptography dependency used by encrypted local backups. It does not install dependencies for any registered project.

## 2. Verify the installation

```bash
sf --help
python -m pytest
sf readiness
```

- `sf --help` confirms the CLI entry point is available.
- `python -m pytest` runs the Factory's automated tests.
- `sf readiness` prints a read-only report. It does not initialize the database, probe the host, start a Worker, or enable a blocked gate.

A green test suite is not proof that the current host is a qualified sandbox. Keep project-code execution disabled unless the separate G-A/G-B qualification process has been completed and accepted.

## 3. Initialize a local database

```bash
mkdir -p "$HOME/.software-factory"
sf --db "$HOME/.software-factory/factory.sqlite3" init
```

Keep this database and its artifact store in a private local directory. Do not commit them to the Factory repository.

## 4. Register the safe sample project

The repository includes `projects/transitx/project.json`, a declarative onboarding snapshot for the TransitX pilot. Its repository identity is recorded, but its stack, workspace root, and build/test/lint commands remain unknown. Do not fill those fields by guessing.

```bash
sf --db "$HOME/.software-factory/factory.sqlite3" project add \
  --id transitx \
  --name TransitX \
  --repository Ahmeddakhli/TransitX

sf --db "$HOME/.software-factory/factory.sqlite3" project validate-manifest \
  --file projects/transitx/project.json

sf --db "$HOME/.software-factory/factory.sqlite3" project diagnose \
  --file projects/transitx/project.json
```

Manifest validation and diagnosis read declarative metadata only. They do not clone the TransitX repository, inspect source files, install dependencies, or execute manifest commands.

## 5. Create a first WorkItem

```bash
sf --db "$HOME/.software-factory/factory.sqlite3" work create \
  --project transitx \
  --title "Document the current repository state" \
  --description "Record only facts supported by repository evidence; leave unknown stack and commands unset." \
  --acceptance-criteria "The report distinguishes verified facts from unknowns." \
  --acceptance-criteria "No project command or project code is executed."

sf --db "$HOME/.software-factory/factory.sqlite3" work list --project transitx
```

This is a local intake example. It does not authorize dispatch, verification, review, delivery, repository writes, or deployment.

## Safety boundaries

- Do not run `npm install`, `composer install`, build scripts, tests, or other commands inside a registered project as part of this quickstart.
- Do not configure real provider credentials or approve remote model egress.
- Do not provision paid cloud resources.
- Do not enable G-A/G-B or attempt to bypass the current host's fail-closed qualification result.
- Do not treat fixture verification or a successful CI run as trusted operational verification.
- Backup/restore remains operationally unproven until the intended host drill, offline recovery-key verification, and RPO/RTO evidence are completed.

For the detailed evidence model and current blockers, see [Factory readiness and end-to-end acceptance](../implementation/FACTORY-READINESS-AND-ACCEPTANCE.md).
