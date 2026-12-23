from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest
from typer.testing import CliRunner

from auditflow.cli import app
from auditflow.commands.archive import update_archive
from auditflow.commands.audit_program import create_audit_program
from auditflow.commands.init_project import create_initial_project
from auditflow.commands.planning import create_planning_files
from auditflow.commands.refresh import ARCHIVE, OVERVIEW, PLAN, PROGRAM, REPORT, refresh_project
from auditflow.commands.report import update_report_qmd
from auditflow.commands.status import get_status, write_overview
from auditflow.commands.validate import validate_project
from auditflow.commands.workpapers import generate_workpapers
from auditflow.errors import AuditFlowDataError
from auditflow.scope import ACTUAL_SCOPE
from auditflow.yaml_io import read_yaml_mapping, write_yaml


def snapshot(root):
    return {f.relative_to(root): f.read_bytes() for f in root.rglob("*") if f.is_file()}


@pytest.fixture
def project(tmp_path):
    create_initial_project(tmp_path)
    write_yaml(
        tmp_path / "initial_data.yml",
        {
            "audit": {"id": "A1", "title": "Audit", "type": "assurance"},
            "objectives": [{"id": "O1", "statement": "Verify"}],
            "risks": [{"id": rid, "title": rid, "rationale": "Because"} for rid in ("R1", "R2")],
            "scope": {"in_scope": ["Original"], "out_of_scope": ["Other"]},
        },
    )
    create_planning_files(tmp_path)
    decision = read_yaml_mapping(tmp_path / PLAN)
    assert not decision["included_risks"]
    assert len(decision["pending_risks"]) == 2
    decision["included_risks"] = decision.pop("pending_risks")
    decision["controls"] = [
        {"id": "C1", "risk_id": r, "description": "Review"} for r in ("R1", "R2")
    ]
    decision["scope"]["in_scope"] = ["Planned"]
    write_yaml(tmp_path / PLAN, decision)
    create_audit_program(tmp_path)
    generate_workpapers(tmp_path)
    return tmp_path


def test_shared_control_reorder_and_insert(project):
    old = read_yaml_mapping(project / PROGRAM)
    old["program"]["status"] = "approved"
    for row in old["program_rows"]:
        row["test_hypothesis"] = "Check " + row["risk_id"]
        row["control_owner"] = "Refined"
        row["extra"] = "Custom"
    write_yaml(project / PROGRAM, old)
    plan = read_yaml_mapping(project / PLAN)
    plan["included_risks"].reverse()
    write_yaml(project / PLAN, plan)
    create_audit_program(project)
    updated = read_yaml_mapping(project / PROGRAM)
    assert updated["program"]["status"] == "approved"
    assert updated["program_rows"] == old["program_rows"][::-1]
    plan["controls"].insert(0, {"id": "C2", "risk_id": "R2"})
    write_yaml(project / PLAN, plan)
    create_audit_program(project)
    updated = read_yaml_mapping(project / PROGRAM)
    assert updated["program"]["status"] == "draft"
    assert updated["program_rows"][0]["test_id"] == "T-003"
    assert updated["program_rows"][1:] == old["program_rows"][::-1]


def test_multiple_tests_and_conflict_before_writes(project):
    decision = read_yaml_mapping(project / PLAN)
    decision["recommended_tests"] = [
        {"id": tid, "risk_id": "R1", "control_id": "C1", "title": tid} for tid in ("T-001", "T-009")
    ]
    write_yaml(project / PLAN, decision)
    create_audit_program(project)
    rows = read_yaml_mapping(project / PROGRAM)["program_rows"]
    assert [r["test_id"] for r in rows] == ["T-001", "T-009", "T-002"]
    assert rows[1]["test_objective"] == "T-009"
    assert len({r["workpaper_ref"] for r in rows}) == 3
    decision["recommended_tests"].pop()
    write_yaml(project / PLAN, decision)
    before = snapshot(project)
    with pytest.raises(AuditFlowDataError, match="T-009"):
        create_audit_program(project)
    assert before == snapshot(project)


def test_scope_and_refresh_no_data_loss(project):
    report = update_report_qmd(project).path
    assert "Planned" in report.read_text(encoding="utf-8")
    report.write_text(report.read_text(encoding="utf-8") + "\nManual note\n", encoding="utf-8")
    update_archive(project)
    write_yaml(
        project / ACTUAL_SCOPE, {"in_scope": ["Actual"], "out_of_scope": [], "rationale": ["Why"]}
    )
    assert any("AUDIT_FACTS" in w for w in validate_project(project).warnings)
    before = snapshot(project)
    preview, _ = refresh_project(project, dry_run=True)
    assert before == snapshot(project)
    assert refresh_project(project, dry_run=False)[0] == preview
    assert refresh_project(project, dry_run=True)[0] == []
    text = report.read_text(encoding="utf-8")
    assert all(v in text for v in ("Actual", "Manual note"))
    assert "Original" not in text and "Other" not in text
    story = (project / ARCHIVE).read_text(encoding="utf-8")
    assert all(v in story for v in ("Original", "Planned", "Actual", "Why"))
    assert (project / PROGRAM).read_bytes() == before[Path(PROGRAM)]
    assert not any("AUDIT_FACTS" in w for w in validate_project(project).warnings)


def test_no_mutation_for_broken_report(project):
    path = update_report_qmd(project).path
    path.write_text(
        path.read_text(encoding="utf-8").replace("AUTO:COVER START", "oops"), encoding="utf-8"
    )
    before = snapshot(project)
    with pytest.raises(AuditFlowDataError, match="AUTO"):
        refresh_project(project, dry_run=False)
    assert before == snapshot(project)


def test_planning_changes_reach_existing_program_and_observations(project):
    from auditflow.commands.observations import generate_observations

    wp = project / "05_workpapers/WP-C1.qmd"
    wp.write_text(
        wp.read_text(encoding="utf-8").replace('  title: ""', "  title: Manual finding"),
        encoding="utf-8",
    )
    generate_observations(audit_project_root=project, overwrite=False, clean_stale=False)
    update_report_qmd(project)
    program = read_yaml_mapping(project / PROGRAM)
    program["program"]["status"] = "approved"
    program["program_rows"][0].update(
        test_hypothesis="Keep this", test_script=["Check"], control_owner="Local owner",
        custom="Extension", evidence_refs=["my.csv"],
    )
    write_yaml(project / PROGRAM, program)
    plan = read_yaml_mapping(project / PLAN)
    plan["included_risks"][0].update(title="Updated risk", rationale="New reasoning")
    plan["controls"][0].update(
        description="New description", owner="Plan owner",
        design_assessment="Revised design", planning_approach="Inspect",
    )
    plan["recommended_tests"] = [
        {"id": "T-001", "risk_id": "R1", "control_id": "C1", "test_objective": "New objective"}
    ]
    write_yaml(project / PLAN, plan)
    before = snapshot(project)
    assert any("risk_title" in v for v in get_status(project)["issues"])
    assert any("control_description" in v for v in refresh_project(project, dry_run=True)[1])
    runner = CliRunner()
    args = ["create", "audit-program", "-p", str(project)]
    preview = runner.invoke(app, [*args, "--dry-run"])
    assert preview.exit_code == 0 and "review retained program values for control_owner" in preview.output
    assert snapshot(project) == before
    result = runner.invoke(app, args)
    assert result.exit_code == 0 and "test_objective" in result.output
    updated = read_yaml_mapping(project / PROGRAM)
    assert updated["program"]["status"] == "draft"
    assert updated["program_rows"][0] == {
        **program["program_rows"][0], "risk_title": "Updated risk", "risk_reasoning": "New reasoning",
        "control_description": "New description", "design_assessment": "Revised design",
        "planning_approach": "Inspect", "test_objective": "New objective",
    }
    assert updated["program_rows"][1] == program["program_rows"][1]
    assert "New objective" in (project / PROGRAM).with_suffix(".qmd").read_text(encoding="utf-8")
    assert create_audit_program(project)["planning_changes"] == []
    assert read_yaml_mapping(project / PROGRAM) == updated
    refresh_project(project, dry_run=False)
    assert "New description" in wp.read_text(encoding="utf-8").splitlines()[1]
    obs = read_yaml_mapping(project / "06_observations/OBS-001.yml")
    assert obs["title"] == "Manual finding" and obs["risk_title"] == "Updated risk"
    assert obs["control_owner"] == "Local owner"
    assert "Updated risk" in (project / REPORT).read_text(encoding="utf-8")
    assert not refresh_project(project, dry_run=True)[0]


def test_legacy_program_bootstrap_protects_unknown_edits(project):
    program = read_yaml_mapping(project / PROGRAM)
    program.pop("planning_baseline")
    program["program_rows"][0]["risk_title"] = "Existing wording"
    write_yaml(project / PROGRAM, program)
    plan = read_yaml_mapping(project / PLAN)
    plan["controls"][0]["owner"] = "New owner"
    write_yaml(project / PLAN, plan)
    changes = create_audit_program(project)["planning_changes"]
    assert any("retained" in v and "risk_title" in v for v in changes)
    row = read_yaml_mapping(project / PROGRAM)["program_rows"][0]
    assert row["risk_title"] == "Existing wording" and row["control_owner"] == "New owner"
    plan["controls"][0]["owner"] = "Another owner"
    plan["controls"][0]["description"] = "Another description"
    write_yaml(project / PLAN, plan)
    create_audit_program(project)
    row = read_yaml_mapping(project / PROGRAM)["program_rows"][0]
    assert row["risk_title"] == "Existing wording"
    assert row["control_owner"] == "Another owner"
    assert row["control_description"] == "Another description"
    # Deleting a key opts that field back into inheritance.
    program = read_yaml_mapping(project / PROGRAM)
    del program["program_rows"][0]["risk_title"]
    write_yaml(project / PROGRAM, program)
    create_audit_program(project)
    assert read_yaml_mapping(project / PROGRAM)["program_rows"][0]["risk_title"] == "R1"


def test_manual_workpaper_title_and_no_observations(project):
    for wp in (project / "05_workpapers").glob("*.qmd"):
        text = wp.read_text(encoding="utf-8")
        text = text.replace('title: "WP-', 'title: "Custom WP-', 1)
        text = text.replace("State the workpaper conclusion.", "No deviations.")
        wp.write_text(text, encoding="utf-8")
    assert generate_workpapers(project)["skipped"] == 2
    data = get_status(project)
    assert all(r[4] for r in data["trace"])
    assert next(r for r in data["rows"] if r["name"] == "Observations")["state"] == "not applicable"
    assert not (project / REPORT).exists()
    assert any(
        "report.qmd" in v
        for v in get_status(project, check_evidence=True, target="report")["issues"]
    )


def test_interactive_and_blank_status(tmp_path):
    runner = CliRunner()
    result = runner.invoke(
        app,
        ["init", str(tmp_path), "--interactive", "-l", "ru"],
        input="Закупки\nA1\nТест\n2026-01-01\n2026-02-01\n",
    )
    assert result.exit_code == 0, result.exception
    assert read_yaml_mapping(tmp_path / "initial_data.yml")["audit"]["title"] == "Закупки"
    result = runner.invoke(app, ["status", "-p", str(tmp_path), "--details"])
    assert result.exit_code == 0 and "Далее: Заполните initial_data.yml" in result.output
    settings = json.loads((tmp_path / ".vscode/settings.json").read_text(encoding="utf-8"))
    for rel in settings["yaml.schemas"]:
        assert (tmp_path / rel).is_file()
    assert runner.invoke(app, ["doctor"]).exit_code == 0


@pytest.mark.parametrize(
    "args",
    [
        ["create", "workpapers", "--overwrite"],
        ["create", "planning", "--overwrite"],
        ["create", "audit-program", "--overwrite"],
        ["create", "report", "--reset-report"],
        ["create", "archive", "--reset-archive"],
        ["create", "observations", "--clean-stale"],
        ["refresh"],
        ["timeline", "refresh"],
        ["evidence", "refresh"],
    ],
)
def test_preview_is_read_only(project, args):
    before = snapshot(project)
    result = CliRunner().invoke(app, [*args, "--dry-run", "-p", str(project)])
    assert result.exit_code == 0, result.exception
    assert before == snapshot(project)


def test_check_report_only(project):
    update_report_qmd(project)
    runner = CliRunner()
    before = snapshot(project)
    args = ["check", "-p", str(project), "--for"]
    result = runner.invoke(app, [*args, "report"])
    assert result.exit_code == 0 and "DRAFT_NOTICE" in result.output
    assert "OVERALL_CONCLUSION" in result.output and "audit_story" not in result.output
    assert runner.invoke(app, [*args, "report", "--strict"]).exit_code == 1
    assert "DRAFT_NOTICE" not in runner.invoke(app, [*args, "fieldwork"]).output
    assert "audit_story" in runner.invoke(app, [*args, "archive"]).output
    assert before == snapshot(project)


@pytest.mark.integration
def test_overview_render(project):
    quarto = shutil.which("quarto")
    if not quarto:
        pytest.skip("Quarto unavailable")
    write_overview(project)
    subprocess.run([quarto, "render", OVERVIEW], check=True, cwd=project, capture_output=True)
    html = (project / "audit_overview.html").read_text(encoding="utf-8")
    assert "Risk coverage" in html and "WP-C1.qmd" in html


def test_refresh_preserves_brand_and_manual_observation_yaml(project):
    from auditflow.commands.observations import generate_observations

    logo = project / "07_reporting/assets/company_logo.svg"
    logo.parent.mkdir(parents=True)
    logo.write_text("<svg/>", encoding="utf-8")
    wp = project / "05_workpapers/WP-C1.qmd"
    wp.write_text(
        wp.read_text(encoding="utf-8").replace('  title: ""', "  title: Finding"), encoding="utf-8"
    )
    generate_observations(audit_project_root=project, overwrite=False, clean_stale=False)
    obs = project / "06_observations/OBS-001.yml"
    obs.write_text(
        obs.read_text(encoding="utf-8") + "\n# keep this note\ncustom: |\n  More\n",
        encoding="utf-8",
    )
    updated = read_yaml_mapping(project / PROGRAM)
    updated["program_rows"][0]["control_owner"] = "New owner"
    write_yaml(project / PROGRAM, updated)
    update_report_qmd(project)
    refresh_project(project, dry_run=False)
    assert read_yaml_mapping(obs)["control_owner"] == "New owner"
    assert "# keep this note\ncustom: |" in obs.read_text(encoding="utf-8")
    assert "company_logo.svg" in (project / REPORT).read_text(encoding="utf-8")
    assert not any("outdated AUTO" in w for w in validate_project(project).warnings)
    assert not refresh_project(project, dry_run=True)[0]


def test_no_observation_cleanup_on_invalid_yaml(project):
    from auditflow.commands.observations import generate_observations

    path = project / "06_observations/OBS-001.yml"
    path.parent.mkdir()
    path.write_text("invalid: [", encoding="utf-8")
    before = snapshot(project)
    with pytest.raises(AuditFlowDataError):
        generate_observations(audit_project_root=project, overwrite=False, clean_stale=True)
    assert before == snapshot(project)


def test_refresh_recommends_procedure_without_changing_program(project):
    plan = read_yaml_mapping(project / PLAN)
    plan["controls"].append({"risk_id": "R1", "id": "C3"})
    write_yaml(project / PLAN, plan)
    before = (project / PROGRAM).read_bytes()
    _, notes = refresh_project(project, dry_run=False)
    assert "C3" in str(notes)
    assert before == (project / PROGRAM).read_bytes()
    assert not (project / "05_workpapers/WP-C3.qmd").exists()


def test_legacy_story_and_unknown_auto_sections_survive(project):
    story = update_archive(project).path
    source = story.read_text(encoding="utf-8")
    start = source.index("<!-- AUTO:ONE_PAGE_STORY END -->")
    end = source.index("<!-- MANUAL:STORY END -->") + len("<!-- MANUAL:STORY END -->")
    source = (
        source[:start] + "::: {.manual-block}\nCustom story\n:::\n"
        "<!-- AUTO:ONE_PAGE_STORY END -->" + source[end:]
    )
    story.write_text(
        source + "\n<!-- AUTO:CUSTOM START -->Keep<!-- AUTO:CUSTOM END -->", encoding="utf-8"
    )
    refresh_project(project, dry_run=False)
    assert "Custom story" in story.read_text(encoding="utf-8")
    assert "Keep" in story.read_text(encoding="utf-8")
    assert refresh_project(project, dry_run=True)[0] == []


def test_check_fieldwork_ignores_invalid_later_documents(project):
    path = project / ARCHIVE
    path.parent.mkdir()
    path.write_text("broken archive", encoding="utf-8")
    assert not get_status(project, target="fieldwork")["errors"]
    assert get_status(project, target="archive")["errors"]


def test_refresh_does_not_consume_manual_block(project):
    path = update_report_qmd(project).path
    source = path.read_text(encoding="utf-8").replace("<!-- AUTO:COVER END -->", "")
    path.write_text(source + "\n<!-- AUTO:COVER END -->", encoding="utf-8")
    before = snapshot(project)
    with pytest.raises(AuditFlowDataError, match="AUTO"):
        refresh_project(project, dry_run=False)
    assert before == snapshot(project)
