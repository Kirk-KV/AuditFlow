from datetime import date
import shutil
import subprocess

from openpyxl import load_workbook
import pytest
from typer.testing import CliRunner

from auditflow.cli import app
from auditflow.commands.archive import update_archive
from auditflow.commands.audit_program import create_audit_program
from auditflow.commands.evidence import MANIFEST_RELATIVE_PATH, refresh_evidence_manifest
from auditflow.commands.excel import export_excel
from auditflow.commands.init_project import create_initial_project
from auditflow.commands.library import apply_procedure, catalog, save_procedure
from auditflow.commands.observations import generate_observations
from auditflow.commands.questions import REGISTER, questions
from auditflow.commands.refresh import ARCHIVE, OVERVIEW, PLAN, PROGRAM, REPORT, refresh_project
from auditflow.commands.repeat import PREVIOUS, SCRIPTS
from auditflow.commands.report import update_report_qmd
from auditflow.commands.review import DEPENDENCIES, changes_since, evidence_impact, review
from auditflow.commands.status import get_status
from auditflow.commands.validate import validate_project
from auditflow.commands.workpapers import generate_workpapers
from auditflow.errors import AuditFlowDataError, AuditFlowFileError
from auditflow.yaml_io import read_yaml_mapping, write_yaml


@pytest.fixture
def audit(tmp_path):
    root = tmp_path / "audit"
    create_initial_project(root)
    write_yaml(
        root / PLAN,
        {
            "included_risks": [{"id": "R-001", "title": "Orders"}],
            "excluded_risks": [{"id": "R-002", "title": "Returns", "rationale": "Other team"}],
            "controls": [{"id": "C-001", "risk_id": "R-001"}, {"id": "C-002", "risk_id": "R-001"}],
        },
    )
    create_audit_program(root)
    generate_workpapers(root)
    wp = root / "05_workpapers/WP-C-001.qmd"
    wp.write_text(
        wp.read_text(encoding="utf-8").replace(
            'proposed_observation:\n  title: ""',
            "proposed_observations:\n  - {id: OBS-005, title: First}\n  - {id: OBS-007, title: Second}",
        ),
        encoding="utf-8",
    )
    assert (
        generate_observations(audit_project_root=root, overwrite=False, clean_stale=False)[
            "created"
        ]
        == 2
    )
    path = root / "06_observations/OBS-005.yml"
    obs = read_yaml_mapping(path)
    obs.update(title="=1+2", supporting_workpapers=["WP-C-002"])
    write_yaml(path, obs)
    return root


def test_multiple_sources_and_proposals_survive_refresh(audit):
    update_report_qmd(audit)
    update_archive(audit)
    refresh_project(audit, dry_run=False)
    for name in (REPORT, ARCHIVE):
        text = (audit / name).read_text(encoding="utf-8")
        assert "WP-C-001, WP-C-002" in text and "=1+2" in text
    assert [len(row[-1]) for row in get_status(audit)["trace"]] == [2, 1]
    result = "\n".join(review(audit))
    assert "OBS-005, OBS-007" in result and "Other team" in result
    assert refresh_project(audit, dry_run=True)[0] == []


def test_repeated_id_and_unknown_support(audit):
    wp = audit / "05_workpapers/WP-C-001.qmd"
    wp.write_text(wp.read_text(encoding="utf-8").replace("OBS-007", "OBS-005"), encoding="utf-8")
    with pytest.raises(AuditFlowDataError, match="repeated proposal"):
        generate_observations(audit_project_root=audit, overwrite=True, clean_stale=True)
    file = audit / "06_observations/OBS-005.yml"
    assert read_yaml_mapping(file)["title"] == "=1+2"
    write_yaml(file, {**read_yaml_mapping(file), "supporting_workpapers": ["WP-UNKNOWN"]})
    assert any("unknown supporting" in v for v in validate_project(audit).errors)


def test_questions_and_board(audit):
    row = {
        "id": "Q-001",
        "question": "<sample>",
        "requested_from": "Sales",
        "status": "waiting",
        "due_date": date(2000, 1, 2),
    }
    write_yaml(audit / REGISTER, {"open_items": [row, dict(row, id="Q-002", status="resolved")]})
    assert not questions(audit, owner="finance")
    assert not questions(audit, today=date(2000, 1, 2))[0]["overdue"]
    result = CliRunner().invoke(app, ["questions", "-p", str(audit), "--for", "sales"])
    assert result.exit_code == 0 and "OVERDUE" in result.output and "Q-002" not in result.output
    refresh_project(audit, dry_run=False)
    board = (audit / OVERVIEW).read_text(encoding="utf-8")
    assert "waiting 1" in board and "&lt;sample&gt;" in board
    write_yaml(audit / REGISTER, {"open_items": [row, row]})
    assert any("duplicate Q-001" in v for v in validate_project(audit).errors)
    write_yaml(audit / REGISTER, {"open_items": [dict(row, due_date="2026-02-31")]})
    assert any("due_date" in v for v in get_status(audit)["errors"])


def test_impact_indirect_deleted_and_unmatched(audit):
    evidence = audit / "04_evidence"
    raw = evidence / "02_raw_data/raw.csv"
    raw.write_bytes(b"before")
    output = evidence / "99_generated/a b.csv"
    output.write_bytes(b"result")
    wp = audit / "05_workpapers/WP-C-002.qmd"
    with wp.open("a", encoding="utf-8") as handle:
        handle.write("\n[output](../04_evidence/99_generated/a%20b.csv#section)\n")
    with pytest.raises(AuditFlowDataError, match="baseline"):
        evidence_impact(audit)
    refresh_evidence_manifest(audit)
    baseline = (audit / MANIFEST_RELATIVE_PATH).read_bytes()
    write_yaml(
        audit / DEPENDENCIES,
        {
            "99_generated/a b.csv": ["intermediate"],
            "intermediate": ["02_raw_data/raw.csv", "99_generated/a b.csv"],
        },
    )
    update_report_qmd(audit)
    raw.write_bytes(b"after")
    output.unlink()
    (evidence / "unknown.txt").write_bytes(b"unlinked")
    text = "\n".join(evidence_impact(audit))
    assert "modified 02_raw_data/raw.csv" in text and "missing 99_generated/a b.csv" in text
    assert text.count("WP-C-002 -> OBS-005 -> 07_reporting/report.qmd") == 2
    assert "No linked workpaper" in text and "OBS-007" not in text
    assert (audit / MANIFEST_RELATIVE_PATH).read_bytes() == baseline
    write_yaml(audit / DEPENDENCIES, {"output": ["../outside"]})
    with pytest.raises(AuditFlowDataError, match="relative"):
        evidence_impact(audit)


@pytest.mark.skipif(not shutil.which("git"), reason="Git unavailable")
def test_semantic_review_nested_repository(audit, monkeypatch):
    # The fixture owns its Git repository, even when pytest runs inside a Git hook.
    for key in ("GIT_CONFIG_COUNT", "GIT_INDEX_FILE", "GIT_DIR", "GIT_WORK_TREE"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(audit.parent / "empty.gitconfig"))

    def git(*args):
        subprocess.run(["git", "-C", str(audit.parent), *args], check=True)

    git("init")
    git("add", "audit")
    git(
        "-c",
        "user.name=Test",
        "-c",
        "user.email=test@example.com",
        "-c",
        "commit.gpgsign=false",
        "commit",
        "-m",
        "baseline",
    )
    assert changes_since(audit, "HEAD") == []
    path = audit / "06_observations/OBS-005.yml"
    data = read_yaml_mapping(path)
    data["management_action_plan"][0]["due_date"] = "2027-01-30"
    data["severity"] = "High"
    write_yaml(path, data)
    plan = read_yaml_mapping(audit / PLAN)
    plan["controls"].reverse()
    plan["included_risks"].append({"id": "R-003", "title": "New"})
    write_yaml(audit / PLAN, plan)
    result = "\n".join(changes_since(audit, "HEAD"))
    assert "OBS-005 MAP-001: due_date" in result and "2027-01-30" in result
    assert "+ included_risks R-003" in result and "severity" in result and "control " not in result
    with pytest.raises(AuditFlowDataError):
        changes_since(audit, "--help")


def test_excel_literal_text_and_no_clobber(audit):
    path = export_excel(audit)
    book = load_workbook(path)
    assert book.sheetnames == ["Program", "Observations", "Actions"]
    assert book["Observations"]["B2"].data_type == "s"
    assert book["Observations"]["B2"].value == "=1+2"
    assert book["Actions"]["C2"].value == "MAP-001"
    assert book["Actions"].freeze_panes == "B2"
    book.close()
    with pytest.raises(AuditFlowFileError):
        export_excel(audit)
    with pytest.raises(AuditFlowFileError):
        export_excel(audit, audit / "04_evidence/x.xlsx", overwrite=True)


def test_library_preserves_auditor_work(audit, tmp_path):
    program = read_yaml_mapping(audit / PROGRAM)
    program["program"]["status"] = "approved"
    program["program_rows"][0].update(test_objective="My work", evidence_refs=["SECRET"])
    write_yaml(audit / PROGRAM, program)
    preview = apply_procedure(audit, "T-001", "approval-timing", None, True)
    assert preview and read_yaml_mapping(audit / PROGRAM) == program
    assert apply_procedure(audit, "T-001", "approval-timing", None, False) == preview
    updated = read_yaml_mapping(audit / PROGRAM)
    assert updated["program"]["status"] == "draft"
    assert updated["program_rows"][0]["test_objective"] == "My work"
    assert updated["program_rows"][0]["test_script"]
    library = tmp_path / "library.yml"
    save_procedure(audit, "T-001", "verify", library, False)
    assert "SECRET" not in library.read_text(encoding="utf-8")
    with pytest.raises(AuditFlowDataError, match="exists"):
        save_procedure(audit, "T-001", "verify", library, False)
    assert apply_procedure(audit, "T-002", "verify", library, False)
    assert not apply_procedure(audit, "T-002", "verify", library, False)


def test_repeat_project_is_a_fresh_draft(audit, tmp_path):
    apply_procedure(audit, "T-001", "approval-timing", None, False)
    folder = audit / SCRIPTS
    folder.mkdir()
    (folder / "test.py").write_text("raise RuntimeError()", encoding="utf-8")
    (folder / "secret.csv").write_bytes(b"secret")
    (audit / "00_admin/ai.yml").write_bytes(b"secret: value")
    target = tmp_path / "new"
    run = CliRunner()
    args = ["init", str(target), "--from", str(audit)]
    preview = run.invoke(app, args + ["--dry-run"])
    assert preview.exit_code == 0 and "test.py" not in preview.output and not target.exists()
    result = run.invoke(app, args + ["--scripts"])
    assert result.exit_code == 0, result.exception
    assert not (target / PROGRAM).exists() and not (target / "06_observations").exists()
    assert not (target / PLAN).samefile(audit / PLAN)
    plan = read_yaml_mapping(target / PLAN)
    assert len(plan["pending_risks"]) == 2 and not plan["included_risks"]
    assert "secret" not in read_yaml_mapping(target / "00_admin/ai.yml")
    assert (target / SCRIPTS / "test.py").exists() and not (
        target / SCRIPTS / "secret.csv"
    ).exists()
    assert catalog(target / PREVIOUS)["T-001"]["test_script"]
    assert read_yaml_mapping(target / PREVIOUS)["previous_observations"][0]["id"] == "OBS-005"
    assert run.invoke(app, args).exit_code != 0


def test_library_keeps_comments_and_localizes_drafts(audit):
    path = audit / PROGRAM
    path.write_bytes(b"# manual note\n" + path.read_bytes())
    write_yaml(audit / "00_admin/settings.yml", {"language": "ru"})
    apply_procedure(audit, "T-001", "approval-timing", None, False)
    assert "# manual note" in path.read_text(encoding="utf-8")
    assert "согласование" in read_yaml_mapping(path)["program_rows"][0]["test_objective"]

def test_excel_preserves_existing_workbook_on_failed_replace(audit, monkeypatch):
    path = export_excel(audit)
    before = path.read_bytes()

    def locked(*args):
        raise PermissionError("locked")

    monkeypatch.setattr(type(path), "replace", locked)
    with pytest.raises(AuditFlowFileError, match="locked"):
        export_excel(audit, overwrite=True)
    assert path.read_bytes() == before
    monkeypatch.setattr("auditflow.commands.excel.copyfileobj", locked)
    other = path.with_name("new.xlsx")
    with pytest.raises(AuditFlowFileError, match="locked"):
        export_excel(audit, other)
    assert not other.exists()
