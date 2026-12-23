"""Seed a separate audit from selected inputs, without carrying forward decisions."""

import shutil
from pathlib import Path
from tempfile import TemporaryDirectory

from auditflow.commands.audit_program import get_control_id, get_description, get_risk_title
from auditflow.commands.init_project import create_initial_project
from auditflow.commands.library import procedure
from auditflow.commands.planning import create_planning_files
from auditflow.commands.questions import questions
from auditflow.commands.refresh import PLAN, PROGRAM
from auditflow.commands.report import read_observations
from auditflow.document_tables import mapping_rows
from auditflow.errors import AuditFlowDataError, AuditFlowFileError
from auditflow.yaml_io import read_optional_yaml_mapping, read_yaml_mapping, write_yaml

PREVIOUS = "01_planning/previous_audit.yml"
SCRIPTS = "04_evidence/02_raw_data/scripts"


def seed(previous: Path, stage: Path, *, scripts: bool, **options) -> None:
    create_initial_project(stage, **options)
    initial = read_yaml_mapping(stage / "initial_data.yml")
    old = read_yaml_mapping(previous / "initial_data.yml")
    plan = read_optional_yaml_mapping(previous / PLAN)
    program = read_optional_yaml_mapping(previous / PROGRAM)
    audit = old.get("audit", {})
    if not isinstance(audit, dict):
        raise AuditFlowDataError("Invalid previous audit metadata")
    for field in ("title", "company", "type"):
        initial["audit"][field] = audit.get(field, "")
    for key in ("objectives", "notes", "scope", "process_description"):
        if key in old:
            initial[key] = old[key]
    risks = {}
    for group in (
        old.get("risks"),
        plan.get("pending_risks"),
        plan.get("included_risks"),
        plan.get("excluded_risks"),
    ):
        for risk in mapping_rows(group):
            if risk.get("id") and get_risk_title(risk):
                prior = risks.get(risk["id"], {})
                risks[risk["id"]] = {
                    "id": risk["id"],
                    "title": get_risk_title(risk),
                    "source": "Previous audit",
                    "preliminary_rating": "",
                    "rationale": risk.get("rationale", ""),
                    "possible_audit_focus": risk.get(
                        "possible_audit_focus", prior.get("possible_audit_focus", [])
                    ),
                }
    if risks:
        initial["risks"] = list(risks.values())
    write_yaml(stage / "initial_data.yml", initial)
    create_planning_files(stage)
    ideas = {}
    controls = {}
    for row in mapping_rows(plan.get("controls")):
        if get_control_id(row):
            controls[(row.get("risk_id"), get_control_id(row))] = get_description(row)
    for row in mapping_rows(program.get("program_rows")):
        key = row.get("test_id")
        if not key or key in ideas:
            raise AuditFlowDataError(f"Missing or duplicate test ID {key}")
        ideas[key] = {
            **procedure(row),
            "previous_risk": row.get("risk_id"),
            "previous_control": row.get("control_id"),
        }
        if row.get("control_id"):
            controls[(row.get("risk_id"), row["control_id"])] = row.get("control_description", "")
    reference = {
        "previous_audit_id": audit.get("id", ""),
        "status": "draft",
        "control_ideas": [
            {"risk_id": r, "id": c, "description": desc} for (r, c), desc in controls.items()
        ],
        "procedures": ideas,
        "previous_observations": [
            {
                "id": obs.get("observation_id"),
                "title": obs.get("title"),
                "source": obs["_path"].relative_to(previous).as_posix(),
            }
            for obs in read_observations(previous)
        ],
        "topics_to_revisit": [row["question"] for row in questions(previous)],
    }
    write_yaml(stage / PREVIOUS, reference)
    if scripts:
        folder = previous / SCRIPTS
        for path in folder.rglob("*"):
            if path.suffix.lower() not in (".sql", ".py") or not path.is_file():
                continue
            if path.resolve() != path or any(
                p.startswith(".") for p in path.relative_to(folder).parts
            ):
                continue
            dest = stage / path.relative_to(previous)
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(path, dest)


def repeat_audit(previous: Path, target: Path, *, dry_run: bool, **options) -> list[str]:
    previous, target = previous.resolve(), target.resolve()
    if target.is_relative_to(previous) or target.exists():
        raise AuditFlowFileError("Choose a new project folder outside the previous audit")
    try:
        if not dry_run:
            target.parent.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(dir=None if dry_run else target.parent, prefix="af-") as directory:
            stage = Path(directory) / "new"
            seed(previous, stage, **options)
            files = sorted(p.relative_to(stage).as_posix() for p in stage.rglob("*") if p.is_file())
            if not dry_run:
                stage.rename(target)
            return files
    except OSError as exc:
        raise AuditFlowFileError(f"Could not initialize {target}: {exc}") from exc
