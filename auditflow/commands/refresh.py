"""Plan updates in isolation. Never copy raw evidence, execute QMD or update its manifest."""

from collections.abc import Callable
from pathlib import Path
from tempfile import NamedTemporaryFile, TemporaryDirectory

from auditflow.blocks import AUTO_BLOCK_RE
from auditflow.commands.archive import update_archive
from auditflow.commands.audit_program import build_audit_program, planning_changes, render_program
from auditflow.commands.observations import generate_observations
from auditflow.commands.planning import create_planning_files
from auditflow.commands.report import update_report_qmd
from auditflow.commands.workpapers import generate_workpapers
from auditflow.errors import AuditFlowDataError, AuditFlowFileError
from auditflow.localization import project_messages
from auditflow.yaml_io import read_yaml_mapping

PLAN = "01_planning/planning_decision.yml"
PROGRAM = "03_audit_program/audit_program.yml"
REPORT = "07_reporting/report.qmd"
ARCHIVE = "09_archive/audit_story.qmd"
OVERVIEW = "audit_overview.qmd"

# Include inputs and writable documents only. No raw files or user scripts.
INPUTS = (
    "initial_data.yml",
    "00_admin/team.yml",
    "00_admin/open_items.yml",
    "00_admin/stakeholders.yml",
    "00_admin/settings.yml",
    "00_admin/timeline.yml",
    "00_admin/decisions.yml",
    "00_admin/ai.yml",
    PLAN,
    "01_planning/planning_document.qmd",
    PROGRAM,
    "03_audit_program/audit_program.qmd",
    "05_workpapers/*.qmd",
    "06_observations/OBS-*.yml",
    REPORT,
    "07_reporting/assets/company_logo.svg",
    "07_reporting/actual_scope.yml",
    ARCHIVE,
    "08_feedback/request/*_request.txt",
    "08_feedback/response/*_response.yml",
    "08_feedback/feedback_summary.qmd",
    "08_feedback/README.md",
    OVERVIEW,
    ".vscode/*.json",
    ".vscode/auditflow.code-snippets",
    ".vscode/schemas/*.json",
    "styles/*.css",
    "styles/quarto-html.yml",
    ".gitignore",
    "04_evidence/README.md",
    "04_evidence/*/.gitkeep",
)


def _replace(path: Path, data: bytes | None) -> None:
    if data is None:
        path.unlink()
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=path.parent, delete=False) as handle:
        temp = Path(handle.name)
        handle.write(data)
    try:
        temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)


def plan_changes(
    root: Path,
    operation: Callable[[Path], object],
    *,
    apply: bool = False,
    overview: bool = False,
    confirm: Callable[[list[str]], bool] | None = None,
    inputs: tuple[str, ...] = INPUTS,
) -> list[str]:
    """Build the same file set for preview and commit. Roll back failed writes."""
    root = root.resolve()
    before = {}
    with TemporaryDirectory(prefix="af-") as directory:
        stage = Path(directory)
        for pattern in inputs:
            for path in root.glob(pattern):
                if not path.is_file():
                    continue
                rel = path.relative_to(root)
                if path.resolve() != path:
                    raise AuditFlowFileError(f"Cannot stage linked document: {rel}")
                before[rel] = path.read_bytes()
                (stage / rel).parent.mkdir(parents=True, exist_ok=True)
                (stage / rel).write_bytes(before[rel])
        operation(stage)
        if overview:
            from auditflow.commands.status import write_overview

            write_overview(stage, evidence_root=root)
        after = {p.relative_to(stage): p.read_bytes() for p in stage.rglob("*") if p.is_file()}
    changes = sorted(k for k in before.keys() | after.keys() if before.get(k) != after.get(k))
    summary = []
    for rel in changes:
        action = "CREATE" if rel not in before else "DELETE" if rel not in after else "UPDATE"
        summary.append(f"{action} {rel.as_posix()}")
        target = root / rel
        if target.resolve() != target:
            raise AuditFlowFileError(f"Cannot write through a link: {rel}")
    if apply and changes:
        if confirm is not None and not confirm(summary):
            return []
        for rel in before.keys() | set(changes):
            target = root / rel
            if target.resolve() != target or (
                target.read_bytes() if target.exists() else None
            ) != before.get(rel):
                raise AuditFlowFileError(f"Changed during refresh: {rel}. Please retry.")
        written = []
        try:
            for rel in changes:
                _replace(root / rel, after.get(rel))
                written.append(rel)
        except OSError as exc:
            for rel in reversed(written):
                _replace(root / rel, before.get(rel))
            raise AuditFlowFileError(f"Update failed: {exc}") from exc
    return summary


def program_changes(root: Path) -> list[str]:
    if not (root / PROGRAM).exists() or not (root / PLAN).exists():
        return []
    existing = read_yaml_mapping(root / PROGRAM)
    planned = build_audit_program(read_yaml_mapping(root / PLAN), existing, project_messages(root))
    if not isinstance(existing.get("program_rows"), list):
        raise AuditFlowDataError(f"{PROGRAM}: program_rows must be a list")
    return planning_changes(existing, planned)


def check_markers(
    stage: Path,
    documents: tuple[str, ...] = (
        "01_planning/planning_document.qmd",
        "03_audit_program/audit_program.qmd",
        REPORT,
        ARCHIVE,
    ),
) -> None:
    for rel in documents:
        path = stage / rel
        if not path.exists():
            continue
        content = path.read_text(encoding="utf-8")
        matches = list(AUTO_BLOCK_RE.finditer(content))
        names = [m["name"] for m in matches]
        if (
            len(set(names)) != len(names)
            or content.count("<!-- AUTO:") != 2 * len(matches)
            or any("<!-- MANUAL:" in m[0] for m in matches)
        ):
            raise AuditFlowDataError(f"{rel}: inconsistent AUTO markers. Check block boundaries.")


def refresh_project(
    root: Path,
    *,
    dry_run: bool,
    confirm: Callable[[list[str], list[str]], bool] | None = None,
    prepare: Callable[[Path, list[str]], None] | None = None,
) -> tuple[list[str], list[str]]:
    notes = []

    def refresh(stage: Path) -> None:
        check_markers(stage)
        if prepare:
            prepare(stage, notes)
        if (stage / PLAN).exists() and (stage / "01_planning/planning_document.qmd").exists():
            missing = create_planning_files(stage)["missing_blocks"]
            if missing:
                notes.append("planning_document.qmd: missing AUTO " + ", ".join(missing))
        if (stage / PROGRAM).exists():
            for test in program_changes(stage):
                notes.append(f"{test} -> auditflow create audit-program")
            program = read_yaml_mapping(stage / PROGRAM)
            if not isinstance(program.get("program_rows"), list):
                raise AuditFlowDataError(f"{PROGRAM}: program_rows must be a list")
            missing = render_program(stage, program)["missing_blocks"]
            if missing:
                notes.append("audit_program.qmd: missing AUTO " + ", ".join(missing))
            generate_workpapers(stage, existing_only=True)
            if (stage / "06_observations").exists():
                result = generate_observations(
                    audit_project_root=stage, overwrite=False, clean_stale=False, existing_only=True
                )
                notes.extend(f"Review source: {Path(p).name}" for p in result["stale_candidates"])
        for rel, generate in ((REPORT, update_report_qmd), (ARCHIVE, update_archive)):
            if (stage / rel).exists():
                result = generate(stage, evidence_root=root) if rel == ARCHIVE else generate(stage)
                if result.missing_blocks:
                    raise AuditFlowDataError(
                        f"{rel}: missing AUTO {', '.join(result.missing_blocks)}"
                    )

    try:
        approve = (lambda files: confirm(files, notes)) if confirm else None
        return plan_changes(root, refresh, apply=not dry_run, overview=True, confirm=approve), notes
    except (OSError, UnicodeError, TypeError, AttributeError) as exc:
        raise AuditFlowFileError(f"Cannot refresh project: {exc}") from exc
