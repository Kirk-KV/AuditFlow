"""Read-only workflow overview and stage-specific review prompts."""

import os
import re
from html import escape
from pathlib import Path
from urllib.parse import quote

from auditflow.ai.context import extract_workpaper_sections
from auditflow.commands.evidence import compare_evidence
from auditflow.commands.observations import extract_observation_block, proposals, sources
from auditflow.commands.questions import REGISTER, questions
from auditflow.commands.refresh import ARCHIVE, OVERVIEW, PLAN, PROGRAM, REPORT, program_changes
from auditflow.commands.validate import collect_ids, validate_project
from auditflow.document_tables import mapping_rows
from auditflow.errors import AuditFlowDataError, AuditFlowError
from auditflow.ids import is_safe_workpaper_ref
from auditflow.localization import read_localized_template, read_project_language
from auditflow.scope import scope_history
from auditflow.yaml_io import read_optional_yaml_mapping

MANUAL = re.compile(r"<!-- MANUAL:(\w+) START -->(.*?)<!-- MANUAL:\1 END -->", re.S)
OVERVIEW_MARKER = "<!-- AuditFlow generated overview -->"


def load_yaml(path: Path) -> dict:
    try:
        return read_optional_yaml_mapping(path)
    except AuditFlowError:
        return {}  # validate_project reports the parse error.


def filled(value) -> bool:
    if isinstance(value, list):
        return any(filled(v) for v in value)
    return bool(str(value or "").strip())


def report_issues(root: Path, language: str) -> list[str]:
    path = root / REPORT
    if not path.is_file():
        return []
    content = path.read_text(encoding="utf-8")
    template = dict(MANUAL.findall(read_localized_template("report.qmd", language)))
    manual = dict(MANUAL.findall(content))
    issues = []
    for key, block in manual.items():
        text = re.sub(r"(?m)^:::.*$", "", block).strip()
        if (key == "DRAFT_NOTICE" and text) or (
            key != "DRAFT_NOTICE" and (not text or block.strip() == template.get(key, "").strip())
        ):
            issues.append(f"{REPORT}: {key}")
    if "OVERALL_CONCLUSION" not in manual:
        issues.append(f"{REPORT}: check overall conclusion")
    return issues


def get_status(
    project_root: Path,
    *,
    evidence_root: Path | None = None,
    check_evidence: bool = False,
    verify_manifest: bool = False,
    target: str = "archive",
) -> dict:
    root = project_root
    real = evidence_root or root
    language = read_project_language(root)
    ru = language == "ru"

    def tr(en, rus):
        return rus if ru else en

    def read(rel):
        return load_yaml(root / rel)

    def has_name(person):
        return isinstance(person, dict) and filled(person.get("name"))

    initial = read("initial_data.yml")
    audit = initial.get("audit")
    audit = audit if isinstance(audit, dict) else {}
    plan = read(PLAN)
    program = read(PROGRAM)
    tests = mapping_rows(program.get("program_rows"))
    validation = validate_project(root, strict=True, evidence_project=evidence_root, target=target)
    errors = validation.errors
    issues = validation.warnings
    stages = []
    trace = []
    complete = tr("filled", "заполнено")
    pending = tr("in progress", "в работе")
    missing = tr("not started", "не начато")
    attention = tr("review", "проверить")
    optional = tr("optional", "по желанию")
    created = tr("created", "создано")

    def stage(name, path, state, action, detail=""):
        stages.append(
            dict(
                name=name,
                path=path,
                state=state,
                details=detail,
                done=state in (complete, optional),
                next=action,
            )
        )

    title = str(audit.get("title") or audit.get("id") or real.name)
    initial_ready = (
        filled(audit.get("title"))
        and filled(audit.get("id"))
        and any(filled(row.get("statement")) for row in mapping_rows(initial.get("objectives")))
    )
    try:
        initial_scope, planned, actual = scope_history(root)
        initial_ready = initial_ready and filled(initial_scope.get("in_scope"))
        if target != "fieldwork" and (root / REPORT).exists():
            if not actual.get("in_scope"):
                issues.append(tr("Actual scope is empty", "Не заполнен фактический периметр"))
            if actual != planned and not filled(
                read("07_reporting/actual_scope.yml").get("rationale")
            ):
                issues.append("07_reporting/actual_scope.yml: rationale")
    except AuditFlowError:
        initial_ready = False
    stage(
        tr("Initial data", "Исходные данные"),
        "initial_data.yml",
        complete if initial_ready else pending if audit.get("title") else created,
        tr("Complete initial_data.yml", "Заполните initial_data.yml"),
    )

    team = read("00_admin/team.yml")
    people = team["team"] if isinstance(team.get("team"), dict) else team
    lead = has_name(people.get("engagement_lead"))
    sponsor = has_name(read("00_admin/stakeholders.yml").get("sponsor"))
    admin_path = "00_admin/stakeholders.yml" if lead else "00_admin/team.yml"
    stage(
        tr("Team and sponsor", "Команда и спонсор"),
        admin_path,
        complete if lead and sponsor else pending if lead or sponsor else created,
        tr("Check ", "Проверьте ") + admin_path,
    )

    included = collect_ids(plan.get("included_risks"), "id")
    excluded = collect_ids(plan.get("excluded_risks"), "id")
    undecided = (
        (collect_ids(initial.get("risks"), "id") | collect_ids(plan.get("pending_risks"), "id"))
        - included
        - excluded
    )
    plan_ready = included and not undecided and not included.intersection(excluded)
    stage(
        tr("Planning", "Планирование"),
        PLAN,
        complete if plan_ready else pending if plan else missing,
        PLAN if plan else "auditflow create planning",
        tr("Included", "Включено")
        + f" {len(included)} / "
        + tr("undecided", "без решения")
        + f" {len(undecided)}",
    )
    if undecided and plan:
        issues.append(
            f"{PLAN}: " + tr("undecided", "без решения") + " " + ", ".join(sorted(undecided))
        )

    changes = []
    try:
        changes = program_changes(root)
        if changes:
            issues.append("auditflow create audit-program -> " + ", ".join(changes))
    except AuditFlowError as exc:
        issues.append(str(exc))
        changes = [str(exc)]
    ready = sum(filled(t.get("test_hypothesis")) and filled(t.get("test_script")) for t in tests)
    metadata = program.get("program")
    draft = not isinstance(metadata, dict) or metadata.get("status") in (None, "", "draft")
    program_state = (
        missing
        if not program
        else attention
        if changes
        else created
        if not tests
        else pending
        if ready < len(tests) or draft
        else complete
    )
    stage(
        tr("Audit program", "Программа"),
        PROGRAM,
        program_state,
        "auditflow create audit-program" if not tests or changes else PROGRAM,
        f"{ready}/{len(tests)}" + (" draft" if draft and program else ""),
    )

    observations = {}
    primary = {}
    files = [] if target == "fieldwork" else sorted((root / "06_observations").glob("OBS-*.yml"))
    for path in files:
        obs = load_yaml(path)
        primary.setdefault(str(obs.get("source_workpaper")), set()).add(path.stem)
        try:
            for ref in sources(obs):
                observations.setdefault(ref, []).append(path.relative_to(root).as_posix())
        except AuditFlowError:
            continue  # Already reported by validation.
        for key in ("title", "management_action_plan"):
            if not obs.get(key):
                issues.append(f"{path.relative_to(root)}: {key}")
    template = read_localized_template("workpaper.qmd", language)
    placeholder = extract_workpaper_sections(template).get("Conclusion")
    count = conclusions = 0
    outstanding = []
    for test in tests:
        ref = str(test.get("workpaper_ref") or "")
        if not is_safe_workpaper_ref(ref):
            continue
        rel = f"05_workpapers/{ref}.qmd"
        path = root / rel
        concluded = False
        if target != "fieldwork" and path.is_file():
            count += 1
            try:
                body = path.read_text(encoding="utf-8")
                conclusion = extract_workpaper_sections(body).get("Conclusion", "")
                concluded = bool(conclusion and conclusion != placeholder)
                conclusions += int(concluded)
                block = extract_observation_block(path)
                entries = proposals(block or {})
                expected = {key for key, _ in entries}
                linked = primary.get(ref, set())
                if (expected - {""}) - linked or ("" in expected and not linked):
                    outstanding.append(ref)
                if (linked - expected and "" not in expected) or ("" in expected and len(linked) > 1):
                    issues.append(tr("Review proposal IDs in ", "Проверьте ID наблюдений в ") + rel)
                if not concluded and target != "fieldwork":
                    issues.append(f"{rel}: " + tr("check conclusion", "проверьте вывод"))
            except (AuditFlowError, UnicodeError, OSError) as exc:
                errors.append(f"{rel}: {exc}")
        trace.append(
            (
                str(test.get("risk_id")),
                str(test.get("risk_title")),
                str(test.get("test_id")),
                rel,
                concluded,
                observations.get(ref, []),
            )
        )
    if outstanding:
        issues.append("auditflow create observations -> " + ", ".join(outstanding))
    stage(
        tr("Workpaper conclusions", "Выводы по тестам"),
        "05_workpapers",
        missing if not count else complete if conclusions == len(tests) else pending,
        "auditflow create workpapers"
        if count < len(tests)
        else next((row[3] for row in trace if not row[4]), PROGRAM),
        f"{conclusions}/{len(tests)}",
    )
    obs_state = (
        attention
        if outstanding
        else complete
        if files
        else tr("not applicable", "не требуется")
        if tests and conclusions == len(tests)
        else missing
    )
    stage(
        tr("Observations", "Наблюдения"),
        "06_observations",
        obs_state,
        "auditflow create observations",
        str(len(files)),
    )
    if not files and not outstanding:
        stages[-1]["done"] = True

    if target != "fieldwork":
        try:
            issues.extend(report_issues(root, language))
        except (OSError, UnicodeError) as exc:
            errors.append(str(exc))
    stage(
        tr("Report", "Отчёт"),
        REPORT,
        complete if (root / REPORT).is_file() else missing,
        REPORT if (root / REPORT).is_file() else "auditflow create report",
    )
    feedback = root / "08_feedback"
    requested = any((feedback / "request").glob("*_request.txt"))
    stage(
        tr("Feedback", "Обратная связь"),
        "08_feedback",
        complete
        if (feedback / "feedback_summary.qmd").exists()
        else pending
        if requested
        else optional,
        "auditflow feedback summary",
    )
    if target == "archive" and (root / ARCHIVE).is_file():
        try:
            content = (root / ARCHIVE).read_text(encoding="utf-8")
            template = dict(MANUAL.findall(read_localized_template("audit_story.qmd", language)))
            for key, block in MANUAL.findall(content):
                if not block.strip() or block.strip() == template.get(key, "").strip():
                    issues.append(f"{ARCHIVE}: {key}")
        except (OSError, UnicodeError) as exc:
            errors.append(str(exc))
    stage(
        tr("Archive", "Архив"),
        ARCHIVE,
        complete if (root / ARCHIVE).exists() else missing,
        "auditflow create archive",
    )
    evidence_state = tr("not checked", "не проверено")
    if (check_evidence or verify_manifest) and target != "fieldwork":
        try:
            evidence = compare_evidence(real)
            if not evidence.manifest_exists:
                issues.append(
                    "04_evidence/evidence_manifest.yml: " + tr("missing", "нет манифеста")
                )
            else:
                evidence_state = attention if evidence.changes else tr("matches", "совпадает")
                issues.extend(f"04_evidence/{item.path}: {item.kind}" for item in evidence.changes)
        except (AuditFlowError, OSError) as exc:
            errors.append(str(exc))
    stage(
        tr("Evidence", "Доказательства"), "04_evidence", evidence_state, "auditflow evidence status"
    )
    stages[-1]["done"] = True  # Evidence tracking is optional.
    if check_evidence:
        if not lead or not sponsor:
            issues.append(
                tr("Check team and sponsor", "Проверьте команду и спонсора") + f" ({admin_path})"
            )
        if not included:
            issues.append(f"{PLAN}: included_risks")
        if not initial_ready:
            issues.append("initial_data.yml: audit.id, audit.title, objectives, scope")
        for rel in {
            "fieldwork": [PLAN, PROGRAM],
            "report": [PLAN, PROGRAM, REPORT],
            "archive": [PLAN, PROGRAM, REPORT, ARCHIVE],
        }[target]:
            if not (root / rel).is_file():
                issues.append(tr("Missing ", "Нет файла ") + rel)
    try:
        requests = questions(root)
    except AuditFlowError:
        requests = []  # Validation already reports errors in the register.
    if requests:
        waiting = sum(row["status"] == "waiting" for row in requests)
        late = sum(row["overdue"] for row in requests)
        stage(
            tr("Open questions", "Открытые вопросы"), REGISTER, pending, "auditflow questions",
            f"{len(requests)} / " + tr("waiting", "ждём ответа") + f" {waiting} / "
            + tr("overdue", "просрочено") + f" {late}",
        )
    errors, issues = (
        [
            v.replace(str(root) + os.sep, "").replace(str(real) + os.sep, "")
            for v in dict.fromkeys(group)
        ]
        for group in (errors, issues)
    )
    for row in stages:
        if any(row["path"].replace("/", "\\") in v.replace("/", "\\") for v in errors + issues):
            if row["state"] == complete:
                row.update(state=attention, done=False, next=row["path"])
    action = next((r["next"] for r in stages if not r["done"]), "auditflow check --for archive")
    if errors:
        action = "auditflow validate"
    elif any("outdated AUTO" in item or "observations changed" in item for item in issues):
        action = "auditflow refresh --dry-run"
    return dict(
        audit_title=title,
        rows=stages,
        trace=trace,
        requests=requests,
        next_command=action,
        errors=errors,
        issues=issues,
        language=language,
    )


def write_overview(root: Path, *, evidence_root: Path | None = None) -> Path:
    path = root / OVERVIEW
    if path.exists() and OVERVIEW_MARKER not in path.read_text(encoding="utf-8"):
        raise AuditFlowDataError(f"{OVERVIEW} already contains a custom document. Rename it first.")
    data = get_status(
        root,
        evidence_root=evidence_root,
        verify_manifest=((evidence_root or root) / "04_evidence/evidence_manifest.yml").exists(),
    )
    ru = data["language"] == "ru"

    def link(rel, label):
        if not rel:
            return "—"
        safe = escape(str(label))
        if not (root / rel).exists():
            return safe
        return f'<a href="{quote(rel)}">{safe}</a>'

    def table(headers, rows):
        return (
            "<table><thead><tr>"
            + "".join(f"<th>{h}</th>" for h in headers)
            + "</tr></thead><tbody>\n"
            + "\n".join("<tr>" + "".join(f"<td>{v}</td>" for v in row) + "</tr>" for row in rows)
            + "\n</tbody></table>"
        )

    content = [
        "---\nformat:\n  html:\n    page-layout: full\n---",
        OVERVIEW_MARKER,
        "```{=html}",
        f"<h1>{escape(data['audit_title'])}</h1>",
        "<strong>"
        + ("Следующее действие" if ru else "Next action")
        + "</strong> &nbsp; "
        + link(data["next_command"], data["next_command"]),
        table(
            ["Этап", "Состояние", "Детали"] if ru else ["Stage", "Status", "Details"],
            [(link(r["path"], r["name"]), r["state"], escape(r["details"])) for r in data["rows"]],
        ),
        "<h2>" + ("Требует внимания" if ru else "Review") + "</h2>",
        "<ul>"
        + "".join(f"<li>{escape(v)}</li>" for v in data["errors"] + data["issues"])
        + "</ul>",
        table(
            ["ID", "Связь", "Вопрос", "Адресат", "Срок", "Статус"]
            if ru else ["ID", "Related", "Question", "Recipient", "Due", "Status"],
            [
                [link(REGISTER, row["id"])]
                + [escape(row.get(key, "")) for key in
                   ("related_to", "question", "requested_from", "due_date")]
                + [row["status"] + ((" • просрочено" if ru else " • overdue") if row["overdue"] else "")]
                for row in data["requests"]
            ],
        ) if data["requests"] else "",
        "<h2>" + ("Покрытие рисков" if ru else "Risk coverage") + "</h2>",
        table(
            ["Риск", "Тест", "Рабочий документ", "Вывод", "Наблюдение"]
            if ru
            else ["Risk", "Test", "Workpaper", "Conclusion", "Observation"],
            [
                (
                    link(PLAN, rid + " " + title),
                    link(PROGRAM, tid),
                    link(wp, Path(wp).stem),
                    "+" if done else "—",
                    ", ".join(link(path, Path(path).stem) for path in obs) or "—",
                )
                for rid, title, tid, wp, done, obs in data["trace"]
            ],
        ),
        "```",
        "",
    ]
    path.write_text("\n".join(content), encoding="utf-8")
    return path
