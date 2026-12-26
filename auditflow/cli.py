from __future__ import annotations

import re
import shutil
import sys
from importlib.util import find_spec
from pathlib import Path
from typing import Optional

import typer

from auditflow import __version__
from auditflow.ai.config import AIConfigError, resolve_ai_config
from auditflow.ai.providers import AIProviderError, create_provider
from auditflow.ai.service import (
    AIServiceError,
    PreparedAuditProgramReview,
    PreparedObservationDraft,
    PreparedObservationReview,
    generate_audit_program_review,
    generate_observation_draft,
    generate_observation_review,
    prepare_audit_program_review,
    prepare_observation_draft,
    prepare_observation_review,
)
from auditflow.commands.archive import update_archive
from auditflow.commands.audit_program import create_audit_program
from auditflow.commands.evidence import (
    EvidenceChange,
    EvidenceManifestError,
    compare_evidence,
    refresh_evidence_manifest,
)
from auditflow.commands.feedback import create_requests, create_summary
from auditflow.commands.init_project import create_initial_project
from auditflow.commands.excel import export_excel
from auditflow.commands.library import apply_procedure, catalog, save_procedure
from auditflow.commands.questions import questions
from auditflow.commands.repeat import repeat_audit
from auditflow.commands.review import changes_since, evidence_impact, review
from auditflow.commands.observations import generate_observations
from auditflow.commands.planning import create_planning_files
from auditflow.commands.report import update_report_qmd
from auditflow.commands.status import get_status, write_overview
from auditflow.commands.refresh import plan_changes, refresh_project
from auditflow.yaml_io import read_yaml_mapping, write_yaml
from auditflow.commands.validate import validate_project
from auditflow.commands.workpapers import generate_workpapers
from auditflow.errors import AuditFlowError
from auditflow.localization import UnsupportedLanguageError, read_project_language
from auditflow.project import AuditFlowProjectNotFound, relative_to_cwd, resolve_project
from auditflow.timeline import record_event, refresh_timeline

app = typer.Typer(
    name="auditflow",
    help="A lightweight framework for structured, traceable internal audit work.",
    no_args_is_help=False,
    invoke_without_command=True,
)

create_app = typer.Typer(help="Create staged audit artifacts.", no_args_is_help=True)
feedback_app = typer.Typer(help="Create feedback requests and summaries.", no_args_is_help=True)
timeline_app = typer.Typer(help="Work with audit timeline facts.", no_args_is_help=True)
ai_app = typer.Typer(help="Use approved AI profiles for audit assistance.", no_args_is_help=True)
evidence_app = typer.Typer(
    help="Track hashes of evidence files kept outside Git.",
    no_args_is_help=True,
)
library_app = typer.Typer(help="Reuse procedure drafts.", no_args_is_help=True)
export_app = typer.Typer(help="Export audit records.", no_args_is_help=True)
app.add_typer(library_app, name="library")
app.add_typer(export_app, name="export")
app.add_typer(create_app, name="create")
app.add_typer(feedback_app, name="feedback")
app.add_typer(timeline_app, name="timeline")
app.add_typer(ai_app, name="ai")
app.add_typer(evidence_app, name="evidence")


def _version_callback(value: bool) -> None:
    if value:
        typer.echo(f"AuditFlow {__version__}")
        raise typer.Exit()


@app.callback()
def root(
    ctx: typer.Context,
    version: bool = typer.Option(
        False,
        "--version",
        callback=_version_callback,
        is_eager=True,
        help="Show the installed AuditFlow version and exit.",
    ),
) -> None:
    """Run AuditFlow commands."""
    if ctx.invoked_subcommand is None:
        if sys.stdin.isatty() and sys.stdout.isatty():
            from auditflow.menu import launch

            launch()
        else:
            typer.echo(ctx.get_help())


def main() -> None:
    """Console entry point.

    Commands raise AuditFlowError for problems an auditor can fix, such as running
    a command before its prerequisite file exists. Those are reported as a plain
    message. Anything else is a defect and keeps its traceback.
    """

    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="backslashreplace")
    try:
        app()
    except AuditFlowError as exc:
        typer.echo(f"Error: {exc}", err=True)
        raise SystemExit(1) from exc


def project_option() -> Optional[Path]:
    return typer.Option(
        None,
        "--project",
        "-p",
        help="Audit project path. Omit when running inside an AuditFlow project.",
    )


def require_project(project: Optional[Path]) -> Path:
    try:
        return resolve_project(project)
    except AuditFlowProjectNotFound as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(code=1) from exc


@app.command()
def init(
    previous: Optional[Path] = typer.Option(None, "--from", help="Seed from a previous audit."),
    scripts: bool = typer.Option(False, "--scripts", help="Include previous Python and SQL scripts."),
    interactive: bool = typer.Option(False, "--interactive", help="Prompt for basic audit details."),
    dry_run: bool = typer.Option(False, "--dry-run"),
    path: Optional[Path] = typer.Argument(None, help="Path where the audit project should be created. Use . for the current folder."),
    overwrite: bool = typer.Option(False, help="Overwrite existing starter files if they already exist."),
    language: Optional[str] = typer.Option(
        None,
        "--language",
        "-l",
        help="Document language for the project: en or ru.",
    ),
    brand_css: Optional[Path] = typer.Option(
        None,
        "--brand-css",
        help=(
            "Optional path to company/project brand.css. "
            "If omitted, AUDITFLOW_BRAND_CSS is used when set; otherwise the default template is used."
        ),
    ),
    report_css: Optional[Path] = typer.Option(
        None,
        "--report-css",
        help=(
            "Optional path to company/project report.css. "
            "If omitted, AUDITFLOW_REPORT_CSS is used when set; otherwise the default template is used."
        ),
    ),
) -> None:
    """Create a new staged AuditFlow project."""
    if scripts and previous is None:
        raise typer.BadParameter("--scripts requires --from")
    if previous is not None:
        if path is None or overwrite or interactive:
            raise typer.BadParameter("--from requires a new folder without --overwrite or --interactive")
        source = require_project(previous)
        files = repeat_audit(
            source, path, scripts=scripts, dry_run=dry_run, brand_css=brand_css,
            report_css=report_css, language=language or read_project_language(source),
        )
        if dry_run:
            typer.echo("Preview only. No project files changed.")
            typer.echo("\n".join(files))
        else:
            record_event(path, event="project_initialized", command="auditflow init --from",
                         artifact="initial_data.yml")
            typer.echo(f"Created {path}. Review initial_data.yml and 01_planning/previous_audit.yml")
        return
    language = language or "en"
    if path is None:
        if not interactive:
            raise typer.BadParameter("Pass a project folder or use --interactive.")
        path = Path(typer.prompt("Папка проекта" if language == "ru" else "Project folder"))
    if interactive and (path / "initial_data.yml").exists() and not overwrite:
        raise typer.BadParameter("Existing initial_data.yml. Edit the existing project directly.")
    if dry_run:
        preview(path, lambda p: create_initial_project(
            p, overwrite=overwrite, brand_css=brand_css, report_css=report_css, language=language))
        return
    details = {}
    if interactive:
        ru = language == "ru"
        for key, en, localized in (("title", "Audit title", "Название аудита"),
                                   ("id", "Audit ID", "Код аудита"),
                                   ("company", "Company", "Компания"),
                                   ("from", "Start date", "Начало периода"),
                                   ("to", "End date", "Конец периода")):
            details[key] = typer.prompt(localized if ru else en, default="", show_default=False)
    try:
        result = create_initial_project(
            path,
            overwrite=overwrite,
            brand_css=brand_css,
            report_css=report_css,
            language=language,
        )
    except UnsupportedLanguageError as exc:
        typer.echo(f"Error: {exc}", err=True)
        raise typer.Exit(code=2) from exc
    if details:
        initial_path = path / "initial_data.yml"
        data = read_yaml_mapping(initial_path)
        data["period"].update({key: details.pop(key) for key in ("from", "to")})
        data["audit"].update(details)
        write_yaml(initial_path, data)
    typer.echo(f"AuditFlow project created: {result['project_root']}")
    typer.echo(f"Created folders: {len(result['created_dirs'])}")
    typer.echo(f"Created files: {len(result['created_files'])}")
    typer.echo(f"Document language: {result['language']}")
    record_event(
        result["project_root"],
        event="project_initialized",
        command="auditflow init",
        artifact="initial_data.yml",
    )
    typer.echo("Next: cd into the project and complete initial_data.yml and 00_admin/*.yml")


def preview(root: Path, operation) -> None:
    typer.echo("Preview only. No project files changed.")
    changes = plan_changes(root, operation)
    typer.echo("\n".join(changes) or "No changes.")


@app.command("menu")
def menu_command(
    project: Optional[Path] = project_option(),
    file: Optional[Path] = typer.Option(None, "--file", help="Show actions for an open document."),
) -> None:
    """Open the interactive audit menu."""
    from auditflow.menu import launch

    launch(project, file.resolve() if file else None)


@app.command("upgrade")
def upgrade_command(
    project: Optional[Path] = project_option(),
    dry_run: bool = typer.Option(False, "--dry-run"),
) -> None:
    """Preview and update project support files. Back up changed settings."""
    from auditflow.commands.workspace import upgrade
    from auditflow.terminal import Back, Quit, Terminal

    root = require_project(project)
    ui = Terminal(read_project_language(root))
    try:
        changes = upgrade(root, dry_run=dry_run, confirm=ui.changes)
    except (Back, Quit, EOFError):
        typer.echo(ui.tr("Cancelled.", "Отменено."))
        return
    if dry_run:
        typer.echo(ui.tr("Preview only.", "Предварительный просмотр."))
        typer.echo("\n".join(changes))
    if not changes:
        typer.echo(ui.tr("Already up to date.", "Обновлений нет."))
    elif not dry_run:
        typer.echo(ui.tr("Updated.", "Обновлено."))


@app.command("prepare")
def prepare_command(
    target: str = typer.Argument(..., help="fieldwork, discussion, report, review or archive"),
    project: Optional[Path] = project_option(),
    dry_run: bool = typer.Option(False, "--dry-run"),
) -> None:
    """Prepare a set of documents together without recording milestone dates."""
    from auditflow.commands.actions import prepare_bundle

    changes, notes = prepare_bundle(require_project(project), target, dry_run=dry_run)
    if dry_run:
        typer.echo("Preview only. No project files changed.")
    typer.echo("\n".join(changes) or "No changes.")
    for note in notes:
        typer.echo(f"Review: {note}")


@app.command("questions")
def list_questions(
    project: Optional[Path] = project_option(),
    owner: Optional[str] = typer.Option(None, "--for", "--owner"),
) -> None:
    """List unresolved requests, optionally for a single recipient."""
    rows = questions(require_project(project), owner=owner)
    for row in rows:
        flag = "OVERDUE " if row["overdue"] else ""
        typer.echo(f"{row['id']} {flag}{row['status']} {row.get('due_date', '')} "
                   f"{row.get('requested_from', '')} {row.get('related_to', '')} {row['question']}")
    if not rows:
        typer.echo("No open questions.")


@app.command("review")
def review_command(
    project: Optional[Path] = project_option(),
    since: Optional[str] = typer.Option(None, "--since", help="Compare to a Git revision."),
) -> None:
    """Review risk coverage, unresolved questions and changes locally."""
    root = require_project(project)
    typer.echo("\n".join(review(root)))
    if since:
        typer.echo(f"Changes since {since}")
        typer.echo("\n".join(changes_since(root, since)) or "No changes.")


@evidence_app.command("impact")
def impact_command(project: Optional[Path] = project_option()) -> None:
    """Trace changes since the evidence baseline through workpapers and observations."""
    typer.echo("\n".join(evidence_impact(require_project(project))) or "No evidence changes.")


@export_app.command("excel")
def excel_command(
    project: Optional[Path] = project_option(),
    output: Optional[Path] = typer.Option(None, "--output", "-o"),
    overwrite: bool = typer.Option(False, "--overwrite"),
) -> None:
    """Export program, observations and actions to a local workbook."""
    typer.echo(export_excel(require_project(project), output, overwrite=overwrite))


@library_app.command("list")
def list_library(
    library: Optional[Path] = typer.Option(None, "--library"),
    language: str = typer.Option("en", "--language", "-l"),
) -> None:
    """Show bundled procedures or a YAML library."""
    for name, row in catalog(library, language).items():
        typer.echo(f"{name} | {row['test_objective'] or row['test_hypothesis']}")


@library_app.command("save")
def save_command(
    test_id: str, name: str,
    library: Path = typer.Option(..., "--library"),
    project: Optional[Path] = project_option(),
    dry_run: bool = typer.Option(False, "--dry-run"),
) -> None:
    """Save objective, hypothesis and steps without evidence or results."""
    save_procedure(require_project(project), test_id, name, library, dry_run)
    typer.echo(f"{'Would save' if dry_run else 'Saved'} {name} -> {library}")


@library_app.command("apply")
def apply_command(
    name: str, test_id: str,
    library: Optional[Path] = typer.Option(None, "--library"),
    project: Optional[Path] = project_option(),
    dry_run: bool = typer.Option(False, "--dry-run"),
) -> None:
    """Fill blank procedure fields and return a changed program to draft."""
    changes = apply_procedure(require_project(project), test_id, name, library, dry_run)
    if dry_run:
        typer.echo("Preview only. No project files changed.")
    typer.echo("\n".join(changes) or "No changes.")


@app.command()
def doctor() -> None:
    """Check the local environment without installing software or contacting AI providers."""
    typer.echo(f"AuditFlow {__version__} / Python {sys.version.split()[0]} / {sys.executable}")
    typer.echo(f"Output: {sys.stdout.encoding}")
    if (sys.stdout.encoding or "").lower() not in ("utf-8", "utf8"):
        typer.echo("For Unicode output use python -X utf8 -m auditflow")
    for tool in ("quarto", "git"):
        path = shutil.which(tool)
        note = "optional" if tool == "git" else "install Quarto to render QMD"
        typer.echo(f"{tool}: {path or note}")
    for module in ("jupyter", "ipykernel", "pandas", "plotly"):
        note = "OK" if find_spec(module) else "optional: pip install 'auditflow[analysis]'"
        typer.echo(f"{module}: {note}")


@app.command()
def status(project: Optional[Path] = project_option(), details: bool = False) -> None:
    """Show progress and next actions. Use --details to list review prompts."""
    root = require_project(project)
    data = get_status(root, verify_manifest=details and (root / "04_evidence/evidence_manifest.yml").exists())
    ru = data["language"] == "ru"
    typer.echo(f"{data['audit_title']} ({relative_to_cwd(root)})")
    for row in data["rows"]:
        typer.echo(f"[{row['state']}] {row['name']} {row['details']}".rstrip())
    items = data["errors"] + data["issues"]
    if items:
        typer.echo(("Требует внимания" if ru else "Review") + f" ({len(items)})")
        for item in items if details else items[:3]:
            typer.echo(f"- {item}")
        if len(items) > 3 and not details:
            typer.echo("auditflow status --details")
    typer.echo(("Далее: " if ru else "Next: ") + data["next_command"])


@app.command()
def overview(project: Optional[Path] = project_option()) -> None:
    """Write a linked QMD board. Preview with quarto preview audit_overview.qmd."""
    typer.echo(write_overview(require_project(project)))


@app.command()
def refresh(project: Optional[Path] = project_option(), dry_run: bool = typer.Option(False, "--dry-run")) -> None:
    """Refresh existing views and the overview without rebuilding the program."""
    changes, notes = refresh_project(require_project(project), dry_run=dry_run)
    if dry_run:
        typer.echo("Preview only. No project files changed.")
    typer.echo("\n".join(changes) or "No changes.")
    for note in notes:
        typer.echo(f"Review: {note}")


@app.command()
def check(
    project: Optional[Path] = project_option(),
    target: str = typer.Option("report", "--for", help="fieldwork, report or archive"),
    strict: bool = False,
) -> None:
    """Review readiness without modifying documents or judging audit quality."""
    if target not in ("fieldwork", "report", "archive"):
        raise typer.BadParameter("Choose fieldwork, report or archive.")
    data = get_status(require_project(project), check_evidence=True, target=target)
    for item in data["errors"]:
        typer.echo(f"ERROR {item}")
    for item in data["issues"]:
        typer.echo(f"REVIEW {item}")
    errors, warnings = len(data["errors"]), len(data["issues"])
    if data["language"] == "ru":
        typer.echo(f"{target}: ошибок {errors}, вопросов {warnings}. Содержание оценивает аудитор.")
    else:
        typer.echo(f"{target}: {errors} errors, {warnings} review items. Structural checks only.")
    if errors or (strict and warnings):
        raise typer.Exit(1)


@create_app.command("planning")
def create_planning_command(
    project: Optional[Path] = project_option(),
    dry_run: bool = typer.Option(False, "--dry-run"),
    overwrite: bool = typer.Option(False, help="Overwrite existing planning files. Use carefully."),
) -> None:
    """Create planning_document.qmd and planning_decision.yml."""
    project_root = require_project(project)
    if dry_run:
        preview(project_root, lambda p: create_planning_files(p, overwrite=overwrite))
        return
    result = create_planning_files(project_root, overwrite=overwrite)
    typer.echo(f"Planning directory: {result['planning_dir']}")
    typer.echo(f"Created: {len(result['created'])}")
    typer.echo(f"Updated: {len(result['updated'])}")
    typer.echo(f"Kept existing: {len(result['kept'])}")
    _echo_missing_blocks(result["missing_blocks"], "01_planning/planning_document.qmd")
    record_event(
        project_root,
        event="planning_created",
        command="auditflow create planning",
        artifact="01_planning/planning_decision.yml",
    )


@create_app.command("audit-program")
def create_audit_program_command(
    project: Optional[Path] = project_option(),
    dry_run: bool = typer.Option(False, "--dry-run"),
    overwrite: bool = typer.Option(False, help="Overwrite existing manual fields in audit_program.yml."),
) -> None:
    """Create or update the audit program YAML and its QMD table."""
    project_root = require_project(project)

    def generate(root: Path) -> dict:
        result = create_audit_program(root, overwrite=overwrite)
        if result["manual_fields_preserved"]:
            for change in result["planning_changes"]:
                typer.echo(change)
        return result

    if dry_run:
        preview(project_root, generate)
        return
    result = generate(project_root)
    typer.echo(f"Audit program generated: {result['path']}")
    typer.echo(f"Audit program document: {result['document_path']}")
    _echo_missing_blocks(result["missing_blocks"], "03_audit_program/audit_program.qmd")
    typer.echo(f"Rows: {result['rows']}")
    if result["manual_fields_preserved"]:
        typer.echo("Manual fields preserved.")
    record_event(
        project_root,
        event="audit_program_created",
        command="auditflow create audit-program",
        artifact="03_audit_program/audit_program.yml",
    )


@create_app.command("workpapers")
def create_workpapers_command(
    project: Optional[Path] = project_option(),
    dry_run: bool = typer.Option(False, "--dry-run"),
    overwrite: bool = typer.Option(False, help="Overwrite existing workpaper files. Use carefully."),
) -> None:
    """Create workpaper QMD templates from audit_program.yml."""
    project_root = require_project(project)
    if dry_run:
        preview(project_root, lambda p: generate_workpapers(p, overwrite=overwrite))
        return
    result = generate_workpapers(project_root, overwrite=overwrite)
    typer.echo(f"Workpapers created: {result['created']}")
    typer.echo(f"Workpapers updated: {result['updated']}")
    typer.echo(f"Workpapers skipped: {result['skipped']}")
    typer.echo(f"Rows without workpaper_ref: {result.get('missing_workpaper_ref', 0)}")
    typer.echo(f"Output directory: {result['workpapers_dir']}")
    record_event(
        project_root,
        event="workpapers_created",
        command="auditflow create workpapers",
        artifact="05_workpapers",
    )


@create_app.command("observations")
def create_observations_command(
    project: Optional[Path] = project_option(),
    dry_run: bool = typer.Option(False, "--dry-run"),
    overwrite: bool = typer.Option(False, help="Overwrite existing OBS-XXX.yml files."),
    clean_stale: bool = typer.Option(False, help="Delete stale observations whose source workpaper no longer proposes an observation."),
    verbose: bool = typer.Option(False, help="Show workpapers without parseable Observation proposal YAML blocks."),
) -> None:
    """Create individual OBS-XXX.yml files from workpaper Observation proposal blocks."""
    project_root = require_project(project)
    if dry_run:
        preview(project_root, lambda p: generate_observations(
            audit_project_root=p,
            overwrite=overwrite,
            clean_stale=clean_stale,
        ))
        return
    if clean_stale:
        preview(project_root, lambda p: generate_observations(
            audit_project_root=p, overwrite=overwrite, clean_stale=True))
        typer.confirm("Apply the changes above, including deletions?", abort=True)
    result = generate_observations(
        audit_project_root=project_root,
        overwrite=overwrite,
        clean_stale=clean_stale,
    )
    typer.echo(f"Output directory: {result['observations_dir']}")
    typer.echo(f"Created: {result['created']}")
    typer.echo(f"Updated: {result['updated']}")
    typer.echo(f"Skipped existing: {result['skipped_existing']}")
    typer.echo(f"Skipped not required: {result['skipped_not_required']}")
    typer.echo(f"Workpapers without Observation proposal YAML block: {len(result['missing_block'])}")

    if verbose and result["missing_block"]:
        typer.echo("Missing or unparsable blocks:")
        for name in result["missing_block"]:
            typer.echo(f"  - {name}")

    if result["stale_candidates"]:
        typer.echo(f"Stale observation files: {len(result['stale_candidates'])}")
        if not clean_stale:
            typer.echo("Use --clean-stale to delete stale observation files.")
    record_event(
        project_root,
        event="observations_created",
        command="auditflow create observations",
        artifact="06_observations",
    )


def _echo_missing_blocks(missing: tuple[str, ...], document: str) -> None:
    """Report AUTO blocks the document no longer contains.

    Without this, deleting a marker looks like a successful generation while the
    generated section quietly stops appearing in the document.
    """

    if not missing:
        return
    typer.echo("")
    typer.echo(
        f"Warning: {document} has no marker for {len(missing)} generated "
        "section(s), so their content was not written:"
    )
    for name in missing:
        typer.echo(f"- AUTO:{name}")
    typer.echo(
        "Add or restore the '<!-- AUTO:NAME START -->' and '<!-- AUTO:NAME END -->' "
        "comment pair in the document, then rerun the command."
    )


@create_app.command("report")
def create_report_command(
    project: Optional[Path] = project_option(),
    dry_run: bool = typer.Option(False, "--dry-run"),
    reset_report: bool = typer.Option(False, help="Recreate report.qmd from template. Deletes manual edits."),
) -> None:
    """Create or update 07_reporting/report.qmd using protected AUTO blocks."""
    project_root = require_project(project)
    if dry_run:
        preview(project_root, lambda p: update_report_qmd(p, reset_report=reset_report))
        return
    result = update_report_qmd(project_root, reset_report=reset_report)
    typer.echo(f"Report updated: {result.path}")
    _echo_missing_blocks(result.missing_blocks, "07_reporting/report.qmd")
    record_event(
        project_root,
        event="report_created",
        command="auditflow create report",
        artifact="07_reporting/report.qmd",
    )


@create_app.command("archive")
def create_archive_command(
    project: Optional[Path] = project_option(),
    dry_run: bool = typer.Option(False, "--dry-run"),
    reset_archive: bool = typer.Option(False, help="Recreate audit_story.qmd from template. Deletes manual edits."),
) -> None:
    """Create or update 09_archive/audit_story.qmd."""
    project_root = require_project(project)
    if dry_run:
        preview(project_root, lambda p: update_archive(p, reset=reset_archive, evidence_root=project_root))
        return
    result = update_archive(project_root, reset=reset_archive)
    typer.echo(f"Audit story updated: {result.path}")
    _echo_missing_blocks(result.missing_blocks, "09_archive/audit_story.qmd")
    record_event(
        project_root,
        event="archive_created",
        command="auditflow create archive",
        artifact="09_archive/audit_story.qmd",
    )


@feedback_app.command("request")
def feedback_request_command(
    project: Optional[Path] = project_option(),
    dry_run: bool = typer.Option(False, "--dry-run"),
    include_sponsor: bool = typer.Option(False, help="Also generate a request for sponsor."),
    response_due_date: str = typer.Option("", help="Optional response due date, e.g. 2026-04-15."),
    overwrite: bool = typer.Option(False, help="Overwrite generated request text files."),
    reset_response_templates: bool = typer.Option(False, help="Reset response YAML templates. This can delete entered feedback."),
) -> None:
    """Create plain-text feedback requests and response templates."""
    project_root = require_project(project)
    if dry_run:
        preview(project_root, lambda p: create_requests(
            project_root=p,
            include_sponsor=include_sponsor,
            response_due_date=response_due_date,
            overwrite_requests=overwrite,
            reset_response_templates=reset_response_templates,
        ))
        return
    result = create_requests(
        project_root=project_root,
        include_sponsor=include_sponsor,
        response_due_date=response_due_date,
        overwrite_requests=overwrite,
        reset_response_templates=reset_response_templates,
    )
    typer.echo(f"Generated feedback requests: {result['generated']}")
    typer.echo(f"Request directory: {result['request_dir']}")
    typer.echo(f"Response directory: {result['response_dir']}")
    for path in result["kept_filled"]:
        typer.echo(f"Kept filled response template: {path}")
    for path in result["kept_blank"]:
        typer.echo(f"Kept existing response template: {path}")
    record_event(
        project_root,
        event="feedback_requested",
        command="auditflow feedback request",
        artifact="08_feedback/request",
    )


@feedback_app.command("summary")
def feedback_summary_command(
    project: Optional[Path] = project_option(),
    dry_run: bool = typer.Option(False, "--dry-run"),
) -> None:
    """Create one 08_feedback/feedback_summary.qmd from response templates."""
    project_root = require_project(project)
    if dry_run:
        preview(project_root, lambda p: create_summary(p))
        return
    result = create_summary(project_root)
    typer.echo(f"Feedback summary created: {result['summary_path']}")
    typer.echo(f"Responses: {result['received']} received of {result['responses']}")


@timeline_app.command("refresh")
def timeline_refresh_command(
    project: Optional[Path] = project_option(),
    dry_run: bool = typer.Option(False, "--dry-run"),
    overwrite_facts: bool = typer.Option(
        False,
        help="Overwrite existing fact dates from recorded events.",
    ),
) -> None:
    """Refresh timeline fact dates from recorded workflow events."""
    project_root = require_project(project)
    if dry_run:
        preview(project_root, lambda p: refresh_timeline(p, overwrite_facts=overwrite_facts))
        return
    result = refresh_timeline(project_root, overwrite_facts=overwrite_facts)
    events = result.get("events", [])
    event_count = len(events) if isinstance(events, list) else 0
    typer.echo("Timeline refreshed.")
    typer.echo(f"Events: {event_count}")


def _echo_evidence_changes(changes: tuple[EvidenceChange, ...]) -> None:
    for change in changes:
        if change.kind == "modified":
            typer.echo(
                f"- MODIFIED {change.path}: "
                f"{str(change.expected_sha256)[:12]} -> "
                f"{str(change.actual_sha256)[:12]}"
            )
        elif change.kind == "added":
            typer.echo(
                f"- ADDED {change.path}: sha256 "
                f"{str(change.actual_sha256)[:12]}"
            )
        else:
            typer.echo(
                f"- MISSING {change.path}: expected sha256 "
                f"{str(change.expected_sha256)[:12]}"
            )


@evidence_app.command("status")
def evidence_status_command(
    project: Optional[Path] = project_option(),
) -> None:
    """Compare local evidence files with the tracked SHA-256 manifest."""
    project_root = require_project(project)
    try:
        comparison = compare_evidence(project_root)
    except EvidenceManifestError as exc:
        typer.echo(f"Evidence status error: {exc}", err=True)
        raise typer.Exit(code=1) from exc

    typer.echo(f"Evidence files found: {len(comparison.current_files)}")
    if not comparison.manifest_exists:
        typer.echo(
            "Evidence manifest is missing. Run 'auditflow evidence refresh' to create it."
        )
        raise typer.Exit(code=1)
    if comparison.changes:
        typer.echo("Evidence differs from 04_evidence/evidence_manifest.yml:")
        _echo_evidence_changes(comparison.changes)
        typer.echo(
            "Review the changes, then run 'auditflow evidence refresh' only when the "
            "new evidence state is accepted for review."
        )
        raise typer.Exit(code=1)
    typer.echo("Evidence matches 04_evidence/evidence_manifest.yml.")


@evidence_app.command("refresh")
def evidence_refresh_command(
    dry_run: bool = typer.Option(False, "--dry-run"),
    project: Optional[Path] = project_option(),
) -> None:
    """Record the current local evidence hashes in the tracked manifest."""
    project_root = require_project(project)
    if dry_run:
        _echo_evidence_changes(compare_evidence(project_root).changes)
        return
    try:
        result = refresh_evidence_manifest(project_root)
    except EvidenceManifestError as exc:
        typer.echo(f"Evidence refresh error: {exc}", err=True)
        raise typer.Exit(code=1) from exc

    if result.previous_changes:
        typer.echo("Evidence snapshot changes recorded:")
        _echo_evidence_changes(result.previous_changes)
    typer.echo(f"Evidence files recorded: {len(result.files)}")
    typer.echo(
        f"Evidence manifest {'updated' if result.changed else 'unchanged'}: "
        f"{result.manifest_path}"
    )
    typer.echo(
        "Commit the manifest change for manager review; do not add evidence file "
        "contents to Git."
    )


@ai_app.command("status")
def ai_status_command(
    project: Optional[Path] = project_option(),
    check_provider: bool = typer.Option(
        True,
        "--check-provider/--no-check-provider",
        help="Check provider availability and whether the selected model is installed.",
    ),
) -> None:
    """Show resolved AI policy, profile, and project permissions."""
    project_root = require_project(project)
    try:
        config = resolve_ai_config(project_root)
    except AIConfigError as exc:
        typer.echo(f"AI configuration error: {exc}", err=True)
        raise typer.Exit(code=1) from exc

    profile = config.profile
    rules = config.rules
    typer.echo(f"AI enabled: {'yes' if config.enabled else 'no'}")
    typer.echo(f"Policy: {config.policy_id}")
    typer.echo(f"Policy source: {config.policy_source}")
    typer.echo(f"Policy hash: {config.policy_hash[:12]}")
    typer.echo(f"Project settings: {config.project_settings_source}")
    typer.echo(f"Profile: {profile.name}")
    typer.echo(f"Provider: {profile.provider}")
    typer.echo(f"Destination: {profile.base_url}")
    typer.echo(f"Data boundary: {profile.data_boundary}")
    typer.echo(f"Model: {config.model}")
    typer.echo(f"Project classification: {config.project_classification}")
    typer.echo(f"Raw evidence: {'allowed' if rules.allow_raw_evidence else 'denied'}")
    typer.echo(f"Preflight: {'required' if rules.require_preflight else 'optional'}")
    typer.echo(f"Sensitive-data findings: {rules.sensitive_data_action}")
    typer.echo(f"AI output folder: {rules.output_folder}")
    typer.echo(
        "External confirmation: "
        + ("required" if rules.require_confirmation_for_external else "not required")
    )
    if profile.api_key_env:
        key_status = "configured" if config.api_key_configured else "missing"
        typer.echo(f"API key environment: {profile.api_key_env} ({key_status})")

    if check_provider:
        try:
            provider = create_provider(config)
            provider_status = provider.status(config.model)
            typer.echo(
                f"Provider connection: {'available' if provider_status.reachable else 'unavailable'}"
            )
            typer.echo(f"Provider detail: {provider_status.detail}")
            if config.enabled and (
                not provider_status.reachable or not provider_status.model_available
            ):
                raise typer.Exit(code=1)
        except AIProviderError as exc:
            typer.echo(f"Provider connection: unavailable ({exc})")
            if config.enabled:
                raise typer.Exit(code=1) from exc


def _echo_ai_preflight(
    prepared: (
        PreparedObservationDraft
        | PreparedObservationReview
        | PreparedAuditProgramReview
    ),
    subject: str,
) -> None:
    preflight = prepared.preflight
    config = prepared.config
    typer.echo(f"AI preflight: {subject}")
    typer.echo(f"Destination: {config.profile.name} ({config.profile.base_url})")
    typer.echo(f"Data boundary: {config.profile.data_boundary}")
    typer.echo(f"Project classification: {config.project_classification}")
    typer.echo(f"Raw evidence included: {'yes' if preflight.raw_evidence_included else 'no'}")
    typer.echo(f"Context characters: {prepared.context.character_count}")
    typer.echo("Sources:")
    for source in preflight.sources:
        typer.echo(
            f"- {source.path}: {source.selection} "
            f"({source.character_count} characters, sha256 {source.sha256[:12]})"
        )
    if preflight.findings:
        typer.echo("Findings:")
        for finding in preflight.findings:
            source_suffix = f" [{finding.source}]" if finding.source else ""
            typer.echo(
                f"- {finding.severity.upper()} {finding.code}: "
                f"{finding.message}{source_suffix}"
            )
    else:
        typer.echo("Findings: none")
    typer.echo(f"Decision: {preflight.decision}")


@ai_app.command("draft-observation")
def ai_draft_observation_command(
    workpaper_ref: str = typer.Argument(..., help="Workpaper reference, e.g. WP-C-001."),
    project: Optional[Path] = project_option(),
    dry_run: bool = typer.Option(
        False,
        "--dry-run",
        help="Run preflight and show the source manifest without contacting the provider.",
    ),
    confirm_send: bool = typer.Option(
        False,
        "--confirm-send",
        help="Explicitly confirm sending context when company policy requires confirmation.",
    ),
) -> None:
    """Prepare an AI observation draft without changing OBS-*.yml files."""
    project_root = require_project(project)
    try:
        prepared = prepare_observation_draft(project_root, workpaper_ref)
    except (AIConfigError, AIServiceError) as exc:
        typer.echo(f"AI preparation error: {exc}", err=True)
        raise typer.Exit(code=1) from exc

    _echo_ai_preflight(prepared, prepared.context.workpaper_ref)
    if prepared.preflight.decision == "blocked":
        raise typer.Exit(code=1)
    if dry_run:
        typer.echo("Dry run complete. No data was sent and no AI output was created.")
        return

    confirmation_granted = confirm_send
    if prepared.preflight.decision == "confirmation_required" and not confirmation_granted:
        confirmation_granted = typer.confirm(
            "Company policy requires confirmation before sending this context. Continue?",
            default=False,
        )
        if not confirmation_granted:
            typer.echo("AI request cancelled. No data was sent.")
            raise typer.Exit(code=1)

    try:
        result = generate_observation_draft(
            project_root,
            prepared,
            confirmation_granted=confirmation_granted,
        )
    except AIServiceError as exc:
        typer.echo(f"AI generation error: {exc}", err=True)
        raise typer.Exit(code=1) from exc

    typer.echo(f"AI draft created: {result.draft_path}")
    typer.echo(f"Run manifest: {result.manifest_path}")
    typer.echo(
        "Observation needed: "
        + ("yes" if result.content.get("observation_needed") else "no")
    )
    if result.quality_findings:
        typer.echo("Draft quality warnings:")
        for finding in result.quality_findings:
            typer.echo(f"- {finding.field}: {finding.message}")
    else:
        typer.echo("Draft quality warnings: none")
    risk_review = result.content.get("risk_formulation_review", {})
    if isinstance(risk_review, dict):
        typer.echo(f"Risk formulation: {risk_review.get('structure', 'not reviewed')}")
        reminder = str(risk_review.get("reminder") or "").strip()
        if reminder:
            typer.echo(f"Risk reminder: {reminder}")
    typer.echo("Review the draft manually. No OBS-*.yml file was changed.")


@ai_app.command("review-observation")
def ai_review_observation_command(
    observation_id: str = typer.Argument(..., help="Observation ID, e.g. OBS-001."),
    project: Optional[Path] = project_option(),
    dry_run: bool = typer.Option(
        False,
        "--dry-run",
        help="Run preflight and show the source manifest without contacting the provider.",
    ),
    confirm_send: bool = typer.Option(
        False,
        "--confirm-send",
        help="Explicitly confirm sending context when company policy requires confirmation.",
    ),
) -> None:
    """Review an observation without changing its OBS-*.yml file."""
    project_root = require_project(project)
    try:
        prepared = prepare_observation_review(project_root, observation_id)
    except (AIConfigError, AIServiceError) as exc:
        typer.echo(f"AI preparation error: {exc}", err=True)
        raise typer.Exit(code=1) from exc

    _echo_ai_preflight(prepared, prepared.context.workpaper_ref)
    if prepared.preflight.decision == "blocked":
        raise typer.Exit(code=1)
    if dry_run:
        typer.echo("Dry run complete. No data was sent and no AI output was created.")
        return

    confirmation_granted = confirm_send
    if prepared.preflight.decision == "confirmation_required" and not confirmation_granted:
        confirmation_granted = typer.confirm(
            "Company policy requires confirmation before sending this context. Continue?",
            default=False,
        )
        if not confirmation_granted:
            typer.echo("AI request cancelled. No data was sent.")
            raise typer.Exit(code=1)

    try:
        result = generate_observation_review(
            project_root,
            prepared,
            confirmation_granted=confirmation_granted,
        )
    except AIServiceError as exc:
        typer.echo(f"AI review error: {exc}", err=True)
        raise typer.Exit(code=1) from exc

    typer.echo(f"AI review created: {result.review_path}")
    typer.echo(f"Run manifest: {result.manifest_path}")
    risk_review = result.content.get("risk_formulation_review", {})
    if isinstance(risk_review, dict):
        typer.echo(f"Risk formulation: {risk_review.get('structure', 'not reviewed')}")
        reminder = str(risk_review.get("reminder") or "").strip()
        if reminder:
            typer.echo(f"Risk reminder: {reminder}")
    if result.quality_findings:
        typer.echo("AI response quality warnings:")
        for finding in result.quality_findings:
            typer.echo(f"- {finding.field}: {finding.message}")
    typer.echo("Review comments are advisory. No OBS-*.yml file was changed.")


@ai_app.command("review-audit-program")
def ai_review_audit_program_command(
    project: Optional[Path] = project_option(),
    dry_run: bool = typer.Option(
        False,
        "--dry-run",
        help="Run preflight and show the source manifest without contacting the provider.",
    ),
    confirm_send: bool = typer.Option(
        False,
        "--confirm-send",
        help="Explicitly confirm sending context when company policy requires confirmation.",
    ),
) -> None:
    """Review audit-program risks, coverage, traceability, and consistency."""
    project_root = require_project(project)
    try:
        prepared = prepare_audit_program_review(project_root)
    except (AIConfigError, AIServiceError) as exc:
        typer.echo(f"AI preparation error: {exc}", err=True)
        raise typer.Exit(code=1) from exc

    _echo_ai_preflight(prepared, "audit program")
    typer.echo("Test scripts included: no")
    if prepared.preflight.decision == "blocked":
        raise typer.Exit(code=1)
    if dry_run:
        typer.echo("Dry run complete. No data was sent and no AI output was created.")
        return

    confirmation_granted = confirm_send
    if prepared.preflight.decision == "confirmation_required" and not confirmation_granted:
        confirmation_granted = typer.confirm(
            "Company policy requires confirmation before sending this context. Continue?",
            default=False,
        )
        if not confirmation_granted:
            typer.echo("AI request cancelled. No data was sent.")
            raise typer.Exit(code=1)

    try:
        result = generate_audit_program_review(
            project_root,
            prepared,
            confirmation_granted=confirmation_granted,
        )
    except AIServiceError as exc:
        typer.echo(f"AI review error: {exc}", err=True)
        raise typer.Exit(code=1) from exc

    typer.echo(f"AI review created: {result.review_path}")
    typer.echo(f"Run manifest: {result.manifest_path}")
    typer.echo(f"Risk formulation reviews: {len(result.content['risk_reviews'])}")
    typer.echo(f"Coverage reviews: {len(result.content['coverage_reviews'])}")
    typer.echo(f"Traceability issues: {len(result.content['traceability_issues'])}")
    if result.quality_findings:
        typer.echo("AI response quality warnings:")
        for finding in result.quality_findings:
            typer.echo(f"- {finding.field}: {finding.message}")
    else:
        typer.echo("AI response quality warnings: none")
    typer.echo(
        "Review comments are advisory. The audit program was not changed, and "
        "test scripts were not assessed."
    )


@app.command()
def validate(
    vscode: bool = typer.Option(False, "--vscode"),
    project: Optional[Path] = project_option(),
    strict: bool = typer.Option(
        False,
        help="Add finalization-oriented structural checks and fail on warnings.",
    ),
) -> None:
    """Validate project structure, references, and artifact links."""
    project_root = require_project(project)
    mode = "strict" if strict else "soft"
    result = validate_project(project_root, strict=strict)

    if vscode:
        for level, items in (("error", result.errors), ("warning", result.warnings)):
            for item in items:
                match = re.search(r"((?:[A-Za-z]:)?[^:\n]*?\.(?:yml|qmd)):", item)
                path = Path(match[1]) if match else Path("initial_data.yml")
                if item.startswith("Program row "):
                    path = Path("03_audit_program/audit_program.yml")
                if not path.is_absolute():
                    path = project_root / path
                location = re.search(r"line (\d+), column (\d+)", item)
                line, column = location.groups() if location else ("1", "1")
                if not location and path.is_file():
                    field = re.search(r"schema error at ([\w.]+):|(\w+) is (?:empty|draft)", item)
                    if field:
                        key = (field[1] or field[2]).split(".")[-1]
                        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
                        test = re.search(r"Program row (T-\d+)", item)
                        active = not test
                        for index, value in enumerate(lines, 1):
                            if test and "test_id:" in value:
                                active = test[1] in value
                            if active and value.lstrip(" -").startswith(key + ":"):
                                line = str(index)
                                break
                typer.echo(f"{path}:{line}:{column}: {level}: {' '.join(item.splitlines())}")
        if result.has_failures(strict=strict):
            raise typer.Exit(1)
        return
    typer.echo(f"Validating audit project: {project_root}")
    typer.echo(f"Validation mode: {mode}")
    typer.echo("Scope: structural integrity only; audit quality and conclusions are not assessed.")

    if result.errors:
        typer.echo("")
        typer.echo("Errors:")
        for message in result.errors:
            typer.echo(f"- {message}")

    if result.warnings:
        typer.echo("")
        typer.echo("Warnings:")
        for message in result.warnings:
            typer.echo(f"- {message}")

    if not result.errors and not result.warnings:
        typer.echo("")
        typer.echo("No validation issues found.")

    if result.has_failures(strict=strict):
        raise typer.Exit(code=1)
