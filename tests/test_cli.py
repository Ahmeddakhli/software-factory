from software_factory.cli import main


def test_init_creates_factory_database(tmp_path, capsys):
    database = tmp_path / "factory" / "factory.sqlite3"

    assert main(["--db", str(database), "init"]) == 0

    assert database.exists()
    assert "Factory initialized" in capsys.readouterr().out


def test_project_can_be_registered_and_listed(tmp_path, capsys):
    database = tmp_path / "factory.sqlite3"
    main(["--db", str(database), "init"])

    assert main([
        "--db", str(database), "project", "add",
        "--id", "transitx",
        "--name", "TransitX",
        "--repository", "Ahmeddakhli/TransitX",
    ]) == 0
    assert main(["--db", str(database), "project", "list"]) == 0

    output = capsys.readouterr().out
    assert "TransitX" in output
    assert "transitx" in output


def test_work_item_requires_registered_project_and_acceptance_criteria(tmp_path, capsys):
    database = tmp_path / "factory.sqlite3"
    main(["--db", str(database), "init"])

    assert main([
        "--db", str(database), "project", "add",
        "--id", "transitx", "--name", "TransitX",
        "--repository", "Ahmeddakhli/TransitX",
    ]) == 0

    assert main([
        "--db", str(database), "work", "create",
        "--project", "transitx",
        "--title", "Document the current booking flow",
        "--description", "Read-only discovery task",
        "--acceptance-criteria", "The flow is documented with source references",
    ]) == 0

    assert main(["--db", str(database), "work", "list", "--project", "transitx"]) == 0
    output = capsys.readouterr().out
    assert "Document the current booking flow" in output
    assert "Created" in output


def test_work_item_for_unknown_project_is_rejected(tmp_path, capsys):
    database = tmp_path / "factory.sqlite3"
    main(["--db", str(database), "init"])

    result = main([
        "--db", str(database), "work", "create",
        "--project", "missing",
        "--title", "Should not be accepted",
        "--description", "No project exists",
        "--acceptance-criteria", "Reject unknown project",
    ])

    assert result == 2
    assert "Unknown project" in capsys.readouterr().err


def test_work_item_without_acceptance_criteria_is_rejected(tmp_path, capsys):
    database = tmp_path / "factory.sqlite3"
    main(["--db", str(database), "init"])
    main([
        "--db", str(database), "project", "add",
        "--id", "transitx", "--name", "TransitX",
        "--repository", "Ahmeddakhli/TransitX",
    ])

    result = main([
        "--db", str(database), "work", "create",
        "--project", "transitx",
        "--title", "Unspecified work",
        "--description", "No acceptance criteria",
    ])

    assert result == 2
    assert "acceptance criterion" in capsys.readouterr().err.lower()
