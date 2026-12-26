import json
from pathlib import Path

import json5
import pytest
from typer.testing import CliRunner

from auditflow.cli import app
from auditflow.commands.actions import prepare_bundle, run_action
from auditflow.commands.forms import INITIAL, attach_link, save_form
from auditflow.commands.init_project import create_initial_project
from auditflow.commands.questions import REGISTER, questions
from auditflow.commands.refresh import ARCHIVE, OVERVIEW, PLAN, PROGRAM, REPORT
from auditflow.commands.review import evidence_links
from auditflow.commands.workspace import SNIPPETS, STATE, TASKS, upgrade
from auditflow.errors import AuditFlowDataError, AuditFlowFileError
from auditflow.menu import Menu, next_action
from auditflow.terminal import Terminal
from auditflow.yaml_io import read_yaml_mapping, write_yaml


def yes(*args):
    return True


def snapshot(root):
    return {f.relative_to(root): f.read_bytes() for f in root.rglob("*") if f.is_file()}


@pytest.fixture
def project(tmp_path):
    root = tmp_path / "Тест закупок"
    create_initial_project(root, language="ru")
    return root


def setup_plan(root):
    save_form(root, "risk", dict(title="Повторная оплата", rationale="Риск потерь"), yes)
    run_action(root, "planning", yes)
    save_form(root, "decision", dict(risk_id="R-001", include=True, rationale="Значимый риск"), yes)
    save_form(root, "control", dict(risk_id="R-001", description="Сверка", owner="Отдел"), yes)


def test_tasks(project):
    for lang in ("ru", "en"):
        folder = project.parent / lang
        create_initial_project(folder, language=lang)
        tasks = json.loads((folder / TASKS).read_text(encoding="utf-8"))["tasks"]
        assert tasks[0]["args"] == ["menu"] and tasks[0]["group"]["isDefault"]
        assert "${file}" in tasks[1]["args"]
        assert ("панель" in tasks[0]["label"]) == (lang == "ru")
        labels = {t["label"] for t in tasks}
        assert len(labels) == len(tasks)
        assert all(t["dependsOn"] in labels for t in tasks if "dependsOn" in t)
        assert all(t["type"] == "process" for t in tasks)
        assert len(json.loads((folder / SNIPPETS).read_text(encoding="utf-8"))) == 8
        assert upgrade(folder) == []


def test_upgrade_custom_jsonc_backup_and_repeat(project):
    path = project / TASKS
    original = b'{"version":"2.0.0","tasks":[// keep\n{"label":"My task","group":{"kind":"build","isDefault":true}},],}'
    path.write_bytes(original)
    (project / STATE).unlink()
    (project / SNIPPETS).unlink()
    (project / REGISTER).unlink()
    settings = project / ".vscode/settings.json"
    settings.write_text(
        '{"editor.fontSize":15, // notes\n"yaml.schemas":{"local":"data.yml"},}', encoding="utf-8"
    )
    before = snapshot(project)
    assert upgrade(project, dry_run=True)
    assert not upgrade(project, confirm=lambda files: False)
    assert snapshot(project) == before
    assert upgrade(project, confirm=yes)
    settings_text = settings.read_text(encoding="utf-8")
    assert (
        "// notes" in settings_text
        and json5.loads(settings_text)["yaml.schemas"]["local"] == "data.yml"
    )
    tasks = json5.loads(path.read_text(encoding="utf-8"))["tasks"]
    assert tasks[-1]["label"] == "My task" and "group" not in tasks[0]
    assert (
        next((project / ".vscode/.auditflow-backups").glob("*/tasks.json")).read_bytes() == original
    )
    assert (project / REGISTER).is_file()
    assert upgrade(project) == []


def test_upgrade_malformed_files_and_newer_version_abort(project):
    (project / TASKS).write_text("{broken", encoding="utf-8")
    before = snapshot(project)
    with pytest.raises(AuditFlowDataError):
        upgrade(project)
    assert before == snapshot(project)
    (project / STATE).write_text('{"version":999}', encoding="utf-8")
    with pytest.raises(AuditFlowDataError):
        upgrade(project)


def test_menu_no_writes_and_cancel(project, monkeypatch):
    runner = CliRunner()
    monkeypatch.chdir(project / "00_admin")
    before = snapshot(project)
    result = runner.invoke(app, ["menu"], input="5\n1\nНазвание\nПричина\n1\nq\n")
    assert (
        result.exit_code == 0
        and "Продолжить работу" in result.output
        and "Сохранить" in result.output
    )
    assert snapshot(project) == before
    result = runner.invoke(app, ["menu", "--file", str(project / INITIAL)], input="0\n")
    assert result.exit_code == 0 and "Добавить риск" in result.output
    assert snapshot(project) == before
    result = runner.invoke(app, [])
    assert result.exit_code == 0 and "Usage" in result.output
    assert next_action({"next_command": "auditflow unknown --overwrite"}) == "documents"


def test_session_and_context(project, monkeypatch):
    runner = CliRunner()
    args = ["menu", "-p", str(project)]
    result = runner.invoke(app, args, input="5\n1\nОплата\nОбоснование\n2\nq\n")
    assert result.exit_code == 0, result.exception
    assert read_yaml_mapping(project / INITIAL)["risks"][0]["title"] == "Оплата"
    seen = []
    monkeypatch.setattr(Terminal, "open", lambda self, root, rel, line=1: seen.append(rel))
    result = runner.invoke(app, args, input="1\nq\n")
    assert result.exit_code == 0 and seen == [INITIAL]
    result = runner.invoke(app, args, input="9\n3\nq\n")
    assert result.exit_code == 0 and "Validating audit project" in result.output


def test_risk_decisions_and_additional_procedures(project):
    setup_plan(project)
    prepare_bundle(project, "fieldwork")
    path = project / PROGRAM
    path.write_text(
        path.read_text(encoding="utf-8").replace("test_script: []", "test_script: []  # аудитору"),
        encoding="utf-8",
    )
    original = read_yaml_mapping(project / PROGRAM)["program_rows"][0]
    save_form(
        project, "test", dict(risk_id="R-001", control_id="C-001", objective="Второй тест"), yes
    )
    prepare_bundle(project, "fieldwork")
    rows = read_yaml_mapping(project / PROGRAM)["program_rows"]
    assert "# аудитору" in path.read_text(encoding="utf-8")
    assert len(rows) == 2 and rows[0] == original and rows[1]["test_objective"] == "Второй тест"
    save_form(project, "risk", dict(title="New", rationale="Reason"), yes)
    plan = read_yaml_mapping(project / PLAN)
    assert plan["pending_risks"][0]["id"] == "R-002" and len(plan["included_risks"]) == 1
    save_form(project, "decision", dict(risk_id="R-002", include=False, rationale="External"), yes)
    plan = read_yaml_mapping(project / PLAN)
    assert not plan["pending_risks"] and plan["excluded_risks"][0]["id"] == "R-002"


def test_bundles_and_links(project):
    setup_plan(project)
    before = snapshot(project)
    preview, notes = prepare_bundle(project, "fieldwork", dry_run=True)
    assert preview and before == snapshot(project)
    assert not prepare_bundle(project, "fieldwork", confirm=lambda files, notes: False)[0]
    assert before == snapshot(project)
    assert prepare_bundle(project, "fieldwork", confirm=yes)[0] == preview
    assert not prepare_bundle(project, "fieldwork", dry_run=True)[0]
    wp = project / "05_workpapers/WP-C-001.qmd"
    source = project / "04_evidence/02_raw_data/А Б (1)#.csv"
    source.write_bytes(b"sample")
    attach_link(project, wp.stem, source, "Выгрузка [данных]", yes)
    assert evidence_links(project, wp) == {source}
    assert not attach_link(project, wp.stem, source, "Again", yes)
    with pytest.raises(AuditFlowDataError):
        attach_link(project, wp.stem, project / INITIAL, "outside", yes)
    wp.write_text(
        wp.read_text(encoding="utf-8").replace('  title: ""', "  title: Finding"), encoding="utf-8"
    )
    prepare_bundle(project, "discussion")
    obs = project / "06_observations/OBS-001.yml"
    assert obs.exists() and not (project / REPORT).exists()
    with obs.open("a", encoding="utf-8") as handle:
        handle.write("\n# keep me\ncustom: |\n  paragraph\n")
    for action in ("First", "Second"):
        save_form(
            project,
            "action",
            dict(observation="OBS-001", action=action, responsible_name="А", due_date="31.12.2028"),
            yes,
        )
    actions = read_yaml_mapping(obs)["management_action_plan"]
    assert [r["action_id"] for r in actions] == ["MAP-001", "MAP-002"]
    assert actions[0]["due_date"] == "2028-12-31"
    assert "# keep me" in obs.read_text(encoding="utf-8")
    for target in ("report", "review", "archive"):
        prepare_bundle(project, target)
    assert all((project / rel).exists() for rel in (OVERVIEW, ARCHIVE, REPORT))
    assert (project / "00_admin/timeline.yml").read_bytes() == before[Path("00_admin/timeline.yml")]
    assert not (project / "04_evidence/evidence_manifest.yml").exists()
    assert source.read_bytes() == b"sample"


def test_question_forms_and_concurrent_edit(project):
    values = dict(question="On", requested_from="Team", related_to="T-001", due_date="2099-12-31")
    save_form(project, "question", values, yes)
    row = questions(project)[0]
    assert row["question"] == "On" and row["status"] == "waiting"

    def concurrent(files):
        (project / REGISTER).write_text("open_items: []\n# another user", encoding="utf-8")
        return True

    with pytest.raises(AuditFlowFileError, match="Changed during"):
        save_form(project, "resolve", dict(id=row["id"], resolution="No"), concurrent)
    assert "another user" in (project / REGISTER).read_text(encoding="utf-8")
    save_form(project, "question", values, yes)
    save_form(project, "resolve", dict(id=row["id"], resolution="No"), yes)
    assert not questions(project)
    assert read_yaml_mapping(project / REGISTER)["open_items"][0]["resolution"] == "No"


def test_related_navigation_and_ai_cancel(project, monkeypatch):
    setup_plan(project)
    prepare_bundle(project, "fieldwork")
    ui = Terminal("ru")
    ui.choose = lambda title, items: next(k for k, v in items if k[0] == PROGRAM)
    opened = []
    ui.open = lambda root, path, line: opened.append((path, line))
    menu = Menu(project, ui)
    menu.related("05_workpapers/WP-C-001.qmd")
    assert opened[0][0] == PROGRAM and opened[0][1] > 1
    calls = []
    monkeypatch.setattr("auditflow.menu.run_cli", lambda root, *args: calls.append(args))
    from auditflow.terminal import Back

    def cancel(*args):
        raise Back()

    ui.confirm = cancel
    with pytest.raises(Back):
        menu.run("ai", "05_workpapers/WP-C-001.qmd")
    assert calls == [("ai", "draft-observation", "WP-C-001", "--dry-run")]


def test_bad_proposal_or_broken_auto_does_not_partially_write(project):
    setup_plan(project)
    prepare_bundle(project, "fieldwork")
    wp = project / "05_workpapers/WP-C-001.qmd"
    wp.write_text(
        wp.read_text(encoding="utf-8").replace('  title: ""', "  title: [invalid"), encoding="utf-8"
    )
    before = snapshot(project)
    with pytest.raises(AuditFlowDataError):
        prepare_bundle(project, "report")
    assert snapshot(project) == before


def test_import_and_rollback(project, monkeypatch):
    setup_plan(project)
    prepare_bundle(project, "fieldwork")
    wp = project / "05_workpapers/WP-C-001.qmd"
    source = project.parent / "data #1.csv"
    source.write_bytes(b"raw")
    target = project / "04_evidence/02_raw_data" / source.name

    def attach(confirm):
        return attach_link(project, wp.stem, source, "Sample", confirm, copy_to="02_raw_data")

    before = snapshot(project)
    assert not attach(lambda files: False)
    assert snapshot(project) == before

    def fail(*args):
        raise OSError("locked")

    with monkeypatch.context() as m:
        m.setattr("auditflow.commands.refresh._replace", fail)
        with pytest.raises(AuditFlowFileError):
            attach(yes)
    assert snapshot(project) == before
    attach(yes)
    assert target.read_bytes() == source.read_bytes()
    assert evidence_links(project, wp) == {target}
    with pytest.raises(AuditFlowDataError):
        attach(yes)
    with pytest.raises(AuditFlowDataError):
        attach_link(project, wp.stem, source, "Sample", yes, copy_to="../outside")


def test_first_decision_and_legacy_title(project):
    save_form(project, "risk", dict(title="Повтор", rationale="Сумма"), yes)
    save_form(project, "decision", dict(risk_id="R-001", include=True, rationale="Причина"), yes)
    prepare_bundle(project, "fieldwork")
    doc = read_yaml_mapping(project / PROGRAM)
    row = doc["program_rows"][0]
    row["test_objective"] = "Личная формулировка"
    write_yaml(project / PROGRAM, doc)
    wp = project / f"05_workpapers/{row['workpaper_ref']}.qmd"
    wp.write_text('---\ntitle: "Моя бумага"\n---\n\n## Вывод\n', encoding="utf-8")
    before = wp.read_bytes()
    save_form(project, "control", dict(risk_id="R-001", description="Новый", owner=""), yes)
    prepare_bundle(project, "fieldwork")
    assert wp.read_bytes() == before
    assert row in read_yaml_mapping(project / PROGRAM)["program_rows"]
    assert "Личная формулировка" not in (project / PLAN).read_text(encoding="utf-8")


def test_keyboard_shortcuts():
    from prompt_toolkit.application import create_app_session
    from prompt_toolkit.input import create_pipe_input
    from prompt_toolkit.output import DummyOutput
    from auditflow.terminal import Quit, Back

    ui = Terminal("ru")
    ui.interactive = True
    with create_pipe_input() as pipe, create_app_session(input=pipe, output=DummyOutput()):

        def choose(keys):
            pipe.send_text(keys)
            return ui.choose("Выбор", [(1, "Первый"), (2, "Второй")])

        assert choose("\x1b[B\r") == 2
        with pytest.raises(Back):
            choose("\x1b")
        with pytest.raises(Quit):
            choose("q")
        with pytest.raises(Quit):
            choose("й")


def test_from_empty_folder_and_legacy_tasks(tmp_path, monkeypatch):
    from auditflow.template_utils import read_template

    monkeypatch.chdir(tmp_path)
    runner = CliRunner()
    result = runner.invoke(app, ["menu"], input="2\nNew audit\n1\nЗакупки\nAU-1\nКомпания\n\n\nq\n")
    assert result.exit_code == 0, result.exception
    root = tmp_path / "New audit"
    assert read_yaml_mapping(root / INITIAL)["audit"]["title"] == "Закупки"
    (root / TASKS).write_text(read_template(TASKS), encoding="utf-8")
    (root / STATE).unlink()
    before = snapshot(root)
    result = runner.invoke(app, ["upgrade", "-p", str(root), "--dry-run"])
    assert result.exit_code == 0 and TASKS in result.output and snapshot(root) == before
    result = runner.invoke(app, ["upgrade", "-p", str(root)], input="2\n")
    assert result.exit_code == 0
    tasks = json.loads((root / TASKS).read_text(encoding="utf-8"))["tasks"]
    assert len(tasks) == 26 and tasks[0]["args"] == ["menu"]
    assert upgrade(root) == []


def test_unrelated_broken_file_and_unsafe_marker(project):
    (project / INITIAL).write_bytes(b"error: [")
    save_form(project, "question", dict(question="Question"), yes)
    assert questions(project)[0]["question"] == "Question"
    (project / REPORT).parent.mkdir(exist_ok=True)
    (project / REPORT).write_text("<!-- AUTO:SUMMARY START -->\nManual text", encoding="utf-8")
    before = snapshot(project)
    with pytest.raises(AuditFlowDataError, match="AUTO"):
        run_action(project, "report", yes)
    assert snapshot(project) == before
