"""Actions shared by the terminal menu and non-interactive preparation commands."""

from pathlib import Path

from auditflow.commands.archive import update_archive
from auditflow.commands.audit_program import create_audit_program
from auditflow.commands.feedback import create_requests, create_summary
from auditflow.commands.observations import generate_observations
from auditflow.commands.planning import create_planning_files
from auditflow.commands.refresh import (
    ARCHIVE,
    PLAN,
    PROGRAM,
    REPORT,
    plan_changes,
    check_markers,
    refresh_project,
)
from auditflow.commands.report import update_report_qmd
from auditflow.commands.status import get_status, write_overview
from auditflow.commands.workpapers import generate_workpapers
from auditflow.errors import AuditFlowDataError
from auditflow.timeline import record_event, refresh_timeline
from auditflow.yaml_io import read_yaml_mapping

EVENTS = {
    "planning": ("planning_created", "create planning", PLAN),
    "program": ("audit_program_created", "create audit-program", PROGRAM),
    "papers": ("workpapers_created", "create workpapers", "05_workpapers"),
    "observations": ("observations_created", "create observations", "06_observations"),
    "report": ("report_created", "create report", REPORT),
    "request": ("feedback_requested", "feedback request", "08_feedback/request"),
    "archive": ("archive_created", "create archive", ARCHIVE),
}

BUNDLES = {
    "fieldwork": ("planning", "program", "papers"),
    "discussion": ("observations",),
    "report": ("observations", "report"),
    "review": (),
    "archive": ("archive",),
}


def generate(stage, root, key, notes):
    if key == "planning":
        result = create_planning_files(stage)
    elif key == "program":
        result = create_audit_program(stage)
        notes.extend(result["planning_changes"])
    elif key == "papers":
        result = generate_workpapers(stage, preserve_legacy_titles=True)
    elif key == "observations":
        result = generate_observations(audit_project_root=stage, overwrite=False, clean_stale=False)
        notes.extend(f"Review {Path(p).name}" for p in result["stale_candidates"])
        notes.extend(f"Missing proposal block: {p}" for p in result["missing_block"])
    elif key == "report":
        result = update_report_qmd(stage)
    elif key == "archive":
        result = update_archive(stage, evidence_root=root)
    elif key == "request":
        result = create_requests(
            project_root=stage,
            include_sponsor=False,
            response_due_date="",
            overwrite_requests=False,
            reset_response_templates=False,
        )
    elif key == "summary":
        result = create_summary(stage)
    elif key == "timeline":
        refresh_timeline(stage)
        return
    elif key == "overview":
        write_overview(stage, evidence_root=root)
        return
    else:
        raise AuditFlowDataError(f"Unknown action {key}")
    missing = result.get("missing_blocks") if isinstance(result, dict) else result.missing_blocks
    if missing and key in {"planning", "program"}:
        notes.append(f"{key}: missing AUTO {', '.join(missing)}")
    elif missing:
        raise AuditFlowDataError(f"{key}: missing AUTO {', '.join(missing)}")


def run_action(root, key, confirm):
    notes = []

    def action(stage):
        if key in {"planning", "program", "report", "archive"}:
            document = (
                "01_planning/planning_document.qmd"
                if key == "planning"
                else Path(EVENTS[key][2]).with_suffix(".qmd").as_posix()
            )
            check_markers(stage, (document,))
        generate(stage, root, key, notes)
        if key in EVENTS:
            event, command, artifact = EVENTS[key]
            record_event(stage, event=event, command="auditflow " + command, artifact=artifact)

    return plan_changes(root, action, apply=True, confirm=lambda changes: confirm(changes, notes))


def prepare_bundle(root: Path, target: str, *, dry_run=False, confirm=None):
    if target not in BUNDLES:
        raise AuditFlowDataError("Choose fieldwork, discussion, report, review or archive")

    def prepare(stage, notes):
        if target == "fieldwork":
            if not (stage / PLAN).exists() or not any(
                isinstance(row, dict) and row.get("id")
                for row in read_yaml_mapping(stage / PLAN).get("included_risks", [])
            ):
                raise AuditFlowDataError(f"{PLAN}: choose at least one included risk first")
        if target == "archive" and not (stage / REPORT).is_file():
            raise AuditFlowDataError(f"Prepare {REPORT} first")
        for key in BUNDLES[target]:
            generate(stage, root, key, notes)

    # A bundle prepares drafts. Only explicit stage commands record milestone dates.
    changes, notes = refresh_project(
        root,
        dry_run=dry_run,
        prepare=prepare,
        confirm=confirm,
    )
    if target in {"review", "report", "archive"} and not dry_run:
        status = get_status(
            root, target="report" if target == "report" else "archive", check_evidence=True
        )
        notes.extend(status["errors"] + status["issues"])
    return changes, notes
