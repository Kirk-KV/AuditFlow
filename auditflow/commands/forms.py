"""Small, reversible edits for the menu. Keep the project files human-editable."""

import re
import shutil
from datetime import date
from pathlib import Path
from urllib.parse import quote

from markdown_it import MarkdownIt

from auditflow.commands.audit_program import build_audit_program, get_control_id, normalize_id
from auditflow.commands.evidence import EXCLUDED_FILE_NAMES
from auditflow.commands.init_project import EVIDENCE_SUBFOLDERS
from auditflow.commands.planning import create_planning_files
from auditflow.commands.questions import REGISTER, questions
from auditflow.commands.refresh import PLAN, PROGRAM, check_markers, plan_changes
from auditflow.commands.review import evidence_links
from auditflow.errors import AuditFlowDataError
from auditflow.ids import is_safe_workpaper_ref
from auditflow.yaml_io import read_optional_yaml_mapping, read_yaml_mapping, update_yaml

INITIAL = "initial_data.yml"


def iso_date(value: str) -> str:
    if not value:
        return ""
    if re.fullmatch(r"\d\d\.\d\d\.\d{4}", value):
        value = "-".join(reversed(value.split(".")))
    if not re.fullmatch(r"\d{4}-\d\d-\d\d", value):
        raise ValueError(value)
    return date.fromisoformat(value).isoformat()


def next_id(prefix, keys):
    numbers = [int(str(k).split("-")[-1]) for k in keys if re.fullmatch(rf"{prefix}-\d+", str(k))]
    return f"{prefix}-{max(numbers, default=0) + 1:03}"


def rows(data, key):
    items = data.setdefault(key, [])
    if not isinstance(items, list) or any(not isinstance(item, dict) for item in items):
        raise AuditFlowDataError(f"Check {key} in YAML")
    return items


def append_record(items, record, key="id"):
    # Reuse an empty placeholder shipped with the starter instead of creating a second row.
    for item in items:
        if item.get(key) in (None, "", record.get(key)) and all(
            field == key or value in ("", None, [], [""]) for field, value in item.items()
        ):
            item.update(record)
            return
    items.append(record)


def add_test(plan, program, risk_id, control_id, objective):
    """Pin existing implicit tests before adding another test to the same control."""
    tests = rows(plan, "recommended_tests")
    previous = rows(program, "program_rows")
    reserved = {r.get("test_id") for r in previous} | {r.get("id") for r in tests}

    def matches(row):
        return (
            normalize_id(row.get("risk_id") or row.get("risk")) == risk_id
            and normalize_id(row.get("control_id")) == control_id
        )

    existing = [r for r in previous if matches(r)]
    assigned = {r.get("id") for r in tests if matches(r)}
    for row in tests:
        if matches(row) and not normalize_id(row.get("id")):
            candidates = [r for r in existing if r["test_id"] not in assigned]
            if len(candidates) > 1:
                raise AuditFlowDataError("Check ambiguous recommended_tests IDs")
            tid = candidates[0]["test_id"] if candidates else next_id("T", reserved)
            row["id"] = tid
            assigned.add(tid)
            reserved.add(tid)
    for row in existing:
        if row["test_id"] not in assigned:
            append_record(
                tests,
                dict(
                    id=row["test_id"],
                    risk_id=risk_id,
                    control_id=control_id or "",
                    test_objective=program.get("planning_baseline", {})
                    .get(row["test_id"], {})
                    .get("test_objective", ""),
                ),
            )
    append_record(
        tests,
        dict(
            id=next_id("T", reserved),
            risk_id=risk_id,
            control_id=control_id or "",
            test_objective=objective,
        ),
    )


def save_form(root: Path, kind: str, values: dict, confirm) -> list[str]:
    """Stage input before asking for confirmation. No partial edits on cancellation."""

    inputs = {
        "risk": (INITIAL, PLAN),
        "decision": (
            INITIAL,
            PLAN,
            "00_admin/settings.yml",
            "00_admin/team.yml",
            "00_admin/stakeholders.yml",
            "01_planning/planning_document.qmd",
        ),
        "control": (PLAN, PROGRAM),
        "test": (PLAN, PROGRAM),
        "action": ("06_observations/OBS-*.yml",),
        "question": (REGISTER,),
        "resolve": (REGISTER,),
    }

    def stage_form(stage):
        new_plan = kind == "decision" and not (stage / PLAN).exists()
        if new_plan:
            check_markers(stage)
            create_planning_files(stage)
        plan = read_optional_yaml_mapping(stage / PLAN)
        program = read_optional_yaml_mapping(stage / PROGRAM)
        initial = read_optional_yaml_mapping(stage / INITIAL)
        groups = ("included_risks", "excluded_risks", "pending_risks")
        known = [r for group in groups for r in rows(plan, group)]
        risk = values.get("risk_id")
        if kind in ("control", "test") and risk not in [
            r.get("id") for r in plan["included_risks"] if r.get("id")
        ]:
            raise AuditFlowDataError("Choose an included risk")
        if kind == "risk":
            keys = [r.get("id") for r in known + rows(initial, "risks")]
            rid = next_id("R", keys)
            if not any(r.get("id") == "R-001" for r in known) and any(
                r.get("id") == "R-001"
                and all(k == "id" or v in ("", None, [], [""]) for k, v in r.items())
                for r in initial["risks"]
            ):
                rid = "R-001"
            record = dict(id=rid, **values)
            update_yaml(stage / INITIAL, lambda doc: append_record(rows(doc, "risks"), record))
            if (stage / PLAN).exists():
                update_yaml(
                    stage / PLAN, lambda doc: append_record(rows(doc, "pending_risks"), record)
                )
        elif kind == "decision":
            if any(r.get("id") == risk for r in plan["included_risks"] + plan["excluded_risks"]):
                raise AuditFlowDataError("Risk already decided")
            source = next(
                (r for r in plan["pending_risks"] + rows(initial, "risks") if r.get("id") == risk),
                None,
            )
            if not source:
                raise AuditFlowDataError("Unknown risk")

            def decide(doc):
                pending = rows(doc, "pending_risks")
                item = next((r for r in pending if r.get("id") == risk), None)
                if item is not None:
                    pending.remove(item)
                else:
                    item = dict(id=risk, title=source["title"])
                item["rationale"] = values["rationale"]
                if "reasoning" in item:
                    item["reasoning"] = values["rationale"]
                append_record(
                    rows(doc, "included_risks" if values["include"] else "excluded_risks"), item
                )

            update_yaml(stage / PLAN, decide)
            if new_plan:
                create_planning_files(stage)
        elif kind in ("control", "test"):

            def edit(doc):
                if kind == "test":
                    add_test(doc, program, **values)
                else:
                    controls = rows(doc, "controls")
                    cid = next_id("C", [get_control_id(r) for r in controls])
                    append_record(controls, dict(id=cid, **values))
                    # An earlier substantive procedure must keep its identity when
                    # the risk gains its first control.
                    for row in rows(program, "program_rows"):
                        if row["risk_id"] == risk and not normalize_id(row.get("control_id")):
                            tests = rows(doc, "recommended_tests")
                            if not any(
                                t.get("risk_id") == risk and not normalize_id(t.get("control_id"))
                                for t in tests
                            ):
                                append_record(
                                    tests,
                                    dict(
                                        id=row["test_id"],
                                        risk_id=risk,
                                        control_id="",
                                        test_objective=program.get("planning_baseline", {})
                                        .get(row["test_id"], {})
                                        .get("test_objective", ""),
                                    ),
                                )

            update_yaml(stage / PLAN, edit)
            build_audit_program(read_yaml_mapping(stage / PLAN), program)
        elif kind == "action":
            obs = values["observation"]
            if not re.fullmatch(r"OBS-\d{3,}", obs):
                raise AuditFlowDataError("Invalid observation")

            def action(doc):
                if doc.get("observation_id") != obs:
                    raise AuditFlowDataError("Check observation ID")
                items = rows(doc, "management_action_plan")
                keys = [item.get("action_id") for item in items]
                key = next(
                    (
                        item["action_id"]
                        for item in items
                        if item.get("action_id")
                        and all(k == "action_id" or v in ("", None) for k, v in item.items())
                    ),
                    next_id("MAP", keys),
                )
                append_record(
                    items,
                    dict(
                        action_id=key,
                        action=values["action"],
                        responsible_name=values["responsible_name"],
                        due_date=iso_date(values["due_date"]),
                    ),
                    "action_id",
                )

            update_yaml(stage / f"06_observations/{obs}.yml", action)
        elif kind in ("question", "resolve"):

            def question(doc):
                items = rows(doc, "open_items")
                if kind == "question":
                    row = dict(id=next_id("Q", [i.get("id") for i in items]), **values)
                    if row.get("due_date"):
                        row["due_date"] = iso_date(row["due_date"])
                    else:
                        row.pop("due_date", None)
                    if row.get("requested_from"):
                        row.update(status="waiting", requested_at=date.today().isoformat())
                    else:
                        row["status"] = "open"
                    items.append(row)
                else:
                    item = next(
                        (
                            i
                            for i in items
                            if i.get("id") == values["id"] and i.get("status") != "resolved"
                        ),
                        None,
                    )
                    if not item:
                        raise AuditFlowDataError("Question is no longer open")
                    item.update(status="resolved", resolution=values["resolution"])

            if not (stage / REGISTER).exists():
                (stage / REGISTER).parent.mkdir(parents=True, exist_ok=True)
                (stage / REGISTER).write_text("open_items: []\n", encoding="utf-8")
            update_yaml(stage / REGISTER, question)
            questions(stage)
        else:
            raise AuditFlowDataError(f"Unknown form {kind}")

    return plan_changes(root, stage_form, apply=True, confirm=confirm, inputs=inputs.get(kind, ()))


def attach_link(
    root: Path, ref: str, evidence: Path, label: str, confirm, *, copy_to: str | None = None
) -> list[str]:
    """Insert a local Markdown link under the evidence heading without running the QMD."""
    root = root.resolve()
    source_file = evidence.absolute()
    if not source_file.is_file() or source_file.name in EXCLUDED_FILE_NAMES:
        raise AuditFlowDataError(f"Check file: {source_file}")
    evidence = source_file
    if copy_to is not None:
        if copy_to not in EVIDENCE_SUBFOLDERS or source_file.name.casefold() in {
            ".git",
            ".gitignore",
            ".gitattributes",
        }:
            raise AuditFlowDataError("Choose a regular evidence file and folder")
        evidence = root / "04_evidence" / copy_to / source_file.name
        if evidence.exists():
            raise AuditFlowDataError(f"File already exists: {evidence.name}")
    if (
        not is_safe_workpaper_ref(ref)
        or evidence.resolve() != evidence
        or not evidence.is_relative_to(root / "04_evidence")
    ):
        raise AuditFlowDataError("Select a local evidence file and workpaper")
    rel = f"05_workpapers/{ref}.qmd"
    target = quote(evidence.relative_to(root).as_posix(), safe="/")
    title = re.sub(r"([\\\[\]<>*\x60_{}$!])", r"\\\1", label or evidence.name)
    if not title.isprintable():
        raise AuditFlowDataError("Use a single-line evidence label")
    line = f"- [{title}](../{target})"

    def insert(stage):
        wp = stage / rel
        source = wp.read_bytes().decode("utf-8")
        newline = "\r\n" if "\r\n" in source else "\n"
        tokens = MarkdownIt("commonmark").parse(source)
        headings = [
            token.map[1]
            for i, token in enumerate(tokens)
            if token.type == "heading_open"
            and token.tag == "h2"
            and tokens[i + 1].content.strip().casefold()
            in {"доказательства", "evidence used and evaluated", "evidence"}
        ]
        if len(headings) != 1:
            raise AuditFlowDataError(f"Check the evidence heading in {rel}")
        lines = source.splitlines(keepends=True)
        if evidence in evidence_links(root, root / rel):
            return
        lines.insert(headings[0], newline + line + newline)
        wp.write_bytes("".join(lines).encode("utf-8"))
        if stage / evidence.relative_to(root) not in evidence_links(stage, wp):
            raise AuditFlowDataError("Cannot verify the evidence link")

    # Keep raw evidence out of staging. Copy only after an explicit preview, and
    # roll back our own copy if the workpaper changed during confirmation.
    created = None

    def approve(files):
        nonlocal created
        if copy_to is None:
            return confirm(files)
        if not confirm([f"CREATE {evidence.relative_to(root).as_posix()}", *files]):
            return False
        if evidence.resolve() != evidence:
            raise AuditFlowDataError("Check evidence folder")
        evidence.parent.mkdir(parents=True, exist_ok=True)
        with source_file.open("rb") as src, evidence.open("xb") as dest:
            created = evidence.stat()
            shutil.copyfileobj(src, dest)
        return True

    try:
        return plan_changes(root, insert, apply=True, confirm=approve, inputs=(rel,))
    except BaseException:
        if created and evidence.is_file() and evidence.stat().st_ino == created.st_ino:
            evidence.unlink()
        raise
