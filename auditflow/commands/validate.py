from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlsplit

import yaml

from auditflow.blocks import (
    ARCHIVE_BLOCK_NAMES,
    REPORT_BLOCK_NAMES,
    missing_block_names,
    observations_digest,
    replace_auto_blocks,
    stamped_observations_digest,
)
from auditflow.commands.evidence import EvidenceManifestError, load_evidence_manifest
from auditflow.commands.observations import extract_observation_block, proposals, sources
from auditflow.commands.questions import questions
from auditflow.errors import AuditFlowError
from auditflow.ids import is_safe_workpaper_ref
from auditflow.scope import scope_history

REQUIRED_ADMIN_FILES = [
    "stakeholders.yml",
    "team.yml",
    "decisions.yml",
    "timeline.yml",
]

REQUIRED_EVIDENCE_FOLDERS = [
    "01_regulations",
    "02_raw_data",
    "03_correspondence",
    "04_reference_materials",
    "05_screenshots",
    "99_generated",
]


@dataclass
class ValidationResult:
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    def error(self, message: str) -> None:
        self.errors.append(message)

    def warning(self, message: str) -> None:
        self.warnings.append(message)

    def has_failures(self, *, strict: bool = False) -> bool:
        return bool(self.errors or (strict and self.warnings))


def load_yaml(path: Path, result: ValidationResult) -> Any:
    if not path.exists():
        result.error(f"Missing file: {path}")
        return {}

    try:
        with path.open("r", encoding="utf-8") as file:
            return yaml.safe_load(file) or {}
    except (yaml.YAMLError, OSError, UnicodeError) as exc:
        result.error(f"Invalid YAML in {path}: {exc}")
        return {}


def load_yaml_if_exists(path: Path, result: ValidationResult) -> Any:
    if not path.exists():
        return {}

    try:
        with path.open("r", encoding="utf-8") as file:
            return yaml.safe_load(file) or {}
    except (yaml.YAMLError, OSError, UnicodeError) as exc:
        result.error(f"Invalid YAML in {path}: {exc}")
        return {}


def load_qmd_front_matter(path: Path, result: ValidationResult) -> dict[str, Any]:
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeError) as exc:
        result.error(f"Could not read {path}: {exc}")
        return {}

    if not lines or lines[0].strip() != "---":
        return {}

    try:
        closing_index = next(
            index for index, line in enumerate(lines[1:], start=1) if line.strip() == "---"
        )
    except StopIteration:
        result.error(f"Invalid QMD front matter in {path}: closing delimiter is missing")
        return {}

    try:
        metadata = yaml.safe_load("\n".join(lines[1:closing_index])) or {}
    except (yaml.YAMLError, OSError, UnicodeError) as exc:
        result.error(f"Invalid QMD front matter in {path}: {exc}")
        return {}

    return metadata if isinstance(metadata, dict) else {}


def schema_root() -> Path:
    return Path(__file__).resolve().parents[1] / "schemas"


def validate_with_schema(
    *,
    data_path: Path,
    schema_name: str,
    result: ValidationResult,
    as_warning: bool = False,
) -> None:
    """Check a project file against a bundled JSON schema.

    Files AuditFlow generates are reported as errors. Files the auditor fills in
    by hand are reported with `as_warning=True` while drafting, because they ship
    from `auditflow init` as blank placeholders and would otherwise fail
    validation on a brand new project. Strict mode fails on warnings, so the same
    checks still block finalization.
    """

    if not data_path.exists():
        return

    try:
        from jsonschema import Draft202012Validator, FormatChecker
    except ImportError:
        result.warning("Schema validation skipped because jsonschema is not installed.")
        return

    schema_path = schema_root() / schema_name
    if not schema_path.exists():
        result.warning(f"Schema validation skipped because schema is missing: {schema_path}")
        return

    try:
        schema = json.loads(schema_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        result.error(f"Invalid JSON schema {schema_path}: {exc}")
        return

    data = load_yaml_if_exists(data_path, result)
    validator = Draft202012Validator(schema, format_checker=FormatChecker())
    errors = sorted(validator.iter_errors(data), key=lambda item: item.path)

    report = result.warning if as_warning else result.error
    for error in errors:
        path = ".".join(str(part) for part in error.path) or "<root>"
        report(f"{data_path}: schema error at {path}: {error.message}")


def validate_required_structure(project_root: Path, result: ValidationResult) -> None:
    for relative_path in ["initial_data.yml", "00_admin", "04_evidence"]:
        path = project_root / relative_path
        if not path.exists():
            result.error(f"Missing required path: {relative_path}")

    for file_name in REQUIRED_ADMIN_FILES:
        path = project_root / "00_admin" / file_name
        if not path.exists():
            result.error(f"Missing required admin file: 00_admin/{file_name}")

    for folder_name in REQUIRED_EVIDENCE_FOLDERS:
        path = project_root / "04_evidence" / folder_name
        if not path.exists():
            result.error(f"Missing required evidence folder: 04_evidence/{folder_name}")


def duplicate_values(values: list[str]) -> set[str]:
    seen: set[str] = set()
    duplicates: set[str] = set()
    for value in values:
        if value in seen:
            duplicates.add(value)
        seen.add(value)
    return duplicates


def validate_reference(
    project_root: Path,
    reference: str,
    context: str,
    result: ValidationResult,
) -> None:
    reference_path = Path(reference)
    if reference_path.is_absolute():
        result.error(f"{context}: reference must be relative to the project: {reference}")
        return

    project_root = project_root.resolve()
    resolved = (project_root / reference_path).resolve()
    try:
        resolved.relative_to(project_root)
    except ValueError:
        result.error(f"{context}: reference escapes the project folder: {reference}")
        return

    if not resolved.is_file():
        result.error(f"{context}: referenced file does not exist: {reference}")


def validate_workpaper_evidence_links(
    project_root: Path,
    workpaper_path: Path,
    result: ValidationResult,
    evidence_project: Path | None = None,
) -> list[str] | None:
    try:
        from markdown_it import MarkdownIt
    except ImportError:
        result.warning(
            f"{workpaper_path}: evidence link validation skipped because "
            "markdown-it-py is not installed"
        )
        return None

    try:
        source = workpaper_path.read_text(encoding="utf-8")
        tokens = MarkdownIt("commonmark").parse(source)
    except (OSError, RuntimeError, ValueError) as exc:
        result.error(f"Could not parse Markdown links in {workpaper_path}: {exc}")
        return None

    targets: list[str] = []
    for token in tokens:
        if token.type != "inline":
            continue
        for child in token.children or []:
            if child.type == "link_open":
                target = child.attrGet("href")
            elif child.type == "image":
                target = child.attrGet("src")
            else:
                continue
            if target:
                targets.append(target)

    evidence_root = (project_root / "04_evidence").resolve()
    evidence_targets: list[str] = []
    seen_paths: set[Path] = set()

    for target in targets:
        parsed = urlsplit(target)
        if parsed.scheme or parsed.netloc or not parsed.path:
            continue

        relative_path = Path(unquote(parsed.path))
        if relative_path.is_absolute():
            continue

        resolved = (workpaper_path.parent / relative_path).resolve()
        try:
            resolved.relative_to(evidence_root)
        except ValueError:
            continue

        if resolved in seen_paths:
            continue
        seen_paths.add(resolved)
        evidence_targets.append(target)

        if evidence_project:
            resolved = evidence_project / "04_evidence" / resolved.relative_to(evidence_root)
        if not resolved.is_file():
            result.error(
                f"{workpaper_path}: linked evidence file does not exist or is not a file: "
                f"{target}"
            )

    return evidence_targets


def validate_audit_program(
    project_root: Path,
    result: ValidationResult,
    *,
    strict: bool = False,
    included_risk_ids: set[str] | None = None,
    evidence_project: Path | None = None,
    fieldwork: bool = False,
) -> list[dict[str, Any]]:
    audit_program_path = project_root / "03_audit_program" / "audit_program.yml"
    if not audit_program_path.exists():
        result.warning("Audit program not created yet: 03_audit_program/audit_program.yml")
        return []

    validate_with_schema(
        data_path=audit_program_path,
        schema_name="audit_program.schema.json",
        result=result,
    )

    data = load_yaml_if_exists(audit_program_path, result)
    rows = data.get("program_rows", []) if isinstance(data, dict) else []

    if strict and rows == []:
        result.warning("03_audit_program/audit_program.yml: no procedures")
    if strict and isinstance(data, dict):
        program = data.get("program", {})
        if isinstance(program, dict) and str(program.get("status") or "").lower() == "draft":
            result.warning("03_audit_program/audit_program.yml: program status is draft")

    if not isinstance(rows, list):
        result.error("03_audit_program/audit_program.yml: program_rows must be a list")
        return []

    valid_rows = [row for row in rows if isinstance(row, dict)]
    test_ids = [str(row.get("test_id")) for row in valid_rows if row.get("test_id")]
    workpaper_refs = [
        str(row.get("workpaper_ref")) for row in valid_rows if row.get("workpaper_ref")
    ]
    for duplicate in sorted(duplicate_values(test_ids)):
        result.error(f"03_audit_program/audit_program.yml: duplicate test_id: {duplicate}")
    for duplicate in sorted(duplicate_values([ref.casefold() for ref in workpaper_refs])):
        result.error(f"03_audit_program/audit_program.yml: duplicate workpaper_ref: {duplicate}")

    proposal_sources = {}
    for index, row in enumerate(rows, start=1):
        if not isinstance(row, dict):
            result.error(
                f"03_audit_program/audit_program.yml: "
                f"program_rows[{index}] must be a mapping"
            )
            continue

        row_risk_id = str(row.get("risk_id") or "").strip()
        if row_risk_id and included_risk_ids is not None and row_risk_id not in included_risk_ids:
            result.error(
                f"Program row {row.get('test_id', index)}: risk {row_risk_id} is not in "
                "01_planning/planning_decision.yml included_risks"
            )

        workpaper_ref = str(row.get("workpaper_ref") or "")
        if workpaper_ref and not is_safe_workpaper_ref(workpaper_ref):
            result.error(
                f"Program row {row.get('test_id', index)}: workpaper_ref {workpaper_ref} "
                "cannot be used as a file name. Run 'auditflow create audit-program' "
                "to regenerate valid references."
            )
        elif workpaper_ref and not fieldwork:
            workpaper_path = project_root / "05_workpapers" / f"{workpaper_ref}.qmd"
            if not workpaper_path.exists():
                result.warning(
                    f"Program row {row.get('test_id', index)} references missing workpaper: "
                    f"05_workpapers/{workpaper_ref}.qmd"
                )
            else:
                try:
                    for key, _ in proposals(extract_observation_block(workpaper_path) or {}):
                        if key and key in proposal_sources:
                            result.error(
                                f"{workpaper_path}: {key} already proposed in {proposal_sources[key]}"
                            )
                        if key:
                            proposal_sources[key] = workpaper_ref
                except (AuditFlowError, OSError, UnicodeError) as exc:
                    result.error(f"{workpaper_path}: {exc}")
                metadata = load_qmd_front_matter(workpaper_path, result)
                auditflow_metadata = metadata.get("auditflow", {})
                declared_ref = (
                    str(auditflow_metadata.get("workpaper_ref") or "")
                    if isinstance(auditflow_metadata, dict)
                    else ""
                )
                if declared_ref and declared_ref != workpaper_ref:
                    result.error(
                        f"{workpaper_path}: front matter workpaper_ref {declared_ref} "
                        f"does not match audit_program.yml reference {workpaper_ref}"
                    )
                elif strict and not declared_ref:
                    result.warning(
                        f"{workpaper_path}: front matter auditflow.workpaper_ref is missing"
                    )
                if not isinstance(auditflow_metadata, dict):
                    result.error(f"{workpaper_path}: front matter auditflow must be a mapping")

                evidence_links = validate_workpaper_evidence_links(
                    project_root,
                    workpaper_path,
                    result,
                    evidence_project,
                )
                if evidence_links == []:
                    result.warning(
                        f"{workpaper_path}: no local Markdown links to files in 04_evidence"
                    )

        if strict:
            test_id = str(row.get("test_id") or index)
            if not str(row.get("test_hypothesis") or "").strip():
                result.warning(f"Program row {test_id}: test_hypothesis is empty")
            if not row.get("test_script"):
                result.warning(f"Program row {test_id}: test_script is empty")

    return valid_rows


def validate_observations(
    project_root: Path,
    program_rows: list[dict[str, Any]],
    result: ValidationResult,
    *,
    strict: bool = False,
) -> None:
    observations_dir = project_root / "06_observations"
    if not observations_dir.exists():
        return

    rows_by_workpaper = {
        str(row.get("workpaper_ref")): row
        for row in program_rows
        if row.get("workpaper_ref")
    }
    test_ids = {str(row.get("test_id")) for row in program_rows if row.get("test_id")}
    risk_ids = {str(row.get("risk_id")) for row in program_rows if row.get("risk_id")}
    observation_ids: list[str] = []

    for observation_path in sorted(observations_dir.glob("OBS-*.yml")):
        validate_with_schema(
            data_path=observation_path,
            schema_name="observations.schema.json",
            result=result,
        )
        observation = load_yaml_if_exists(observation_path, result)
        if not isinstance(observation, dict):
            result.error(f"{observation_path}: observation file must contain a YAML mapping")
            continue

        observation_id = str(observation.get("observation_id") or "")
        if observation_id:
            observation_ids.append(observation_id)
            if observation_id != observation_path.stem:
                result.error(f"{observation_path}: filename must match {observation_id}")

        source_workpaper = str(observation.get("source_workpaper") or "")
        if source_workpaper and source_workpaper not in rows_by_workpaper:
            result.error(
                f"{observation_path}: source_workpaper {source_workpaper} "
                "is not present in audit_program.yml"
            )

        try:
            for ref in sources(observation):
                if ref != source_workpaper and ref not in rows_by_workpaper:
                    result.error(f"{observation_path}: unknown supporting workpaper {ref}")
                elif ref != source_workpaper:
                    validate_reference(project_root, f"05_workpapers/{ref}.qmd", str(observation_path), result)
        except AuditFlowError as exc:
            result.error(f"{observation_path}: {exc}")
        linked_row = rows_by_workpaper.get(source_workpaper)

        test_id = str(observation.get("test_id") or "")
        if test_id and test_id not in test_ids:
            result.error(
                f"{observation_path}: test_id {test_id} is not present in audit_program.yml"
            )
        elif linked_row and test_id != str(linked_row.get("test_id") or ""):
            result.error(
                f"{observation_path}: test_id {test_id} does not match "
                f"source_workpaper {source_workpaper}"
            )

        risk_id = str(observation.get("risk_id") or "")
        if risk_id and risk_id not in risk_ids:
            result.error(
                f"{observation_path}: risk_id {risk_id} is not present in audit_program.yml"
            )
        elif linked_row and risk_id != str(linked_row.get("risk_id") or ""):
            result.error(
                f"{observation_path}: risk_id {risk_id} does not match "
                f"source_workpaper {source_workpaper}"
            )

        source_file = str(observation.get("source_file") or "")
        if source_file:
            validate_reference(project_root, source_file, str(observation_path), result)
            expected_source = f"05_workpapers/{source_workpaper}.qmd"
            if source_file.replace("\\", "/") != expected_source:
                result.error(
                    f"{observation_path}: source_file must match source_workpaper: "
                    f"expected {expected_source}"
                )

        actions = observation.get("management_action_plan", [])
        if isinstance(actions, list):
            action_ids = [
                str(action.get("action_id"))
                for action in actions
                if isinstance(action, dict) and action.get("action_id")
            ]
            for duplicate in sorted(duplicate_values(action_ids)):
                result.error(f"{observation_path}: duplicate action_id: {duplicate}")

            for action in actions:
                if not isinstance(action, dict):
                    continue
                due_date = str(action.get("due_date") or "").strip()
                if due_date:
                    try:
                        date.fromisoformat(due_date)
                    except ValueError:
                        result.error(
                            f"{observation_path}: invalid management action due_date: {due_date}"
                        )

        if strict:
            if str(observation.get("status") or "").lower() == "draft":
                result.warning(f"{observation_path}: observation status is draft")
            for field_name in (
                "condition",
                "criteria",
                "cause",
                "risk_effect",
                "recommendation",
            ):
                if not str(observation.get(field_name) or "").strip():
                    result.warning(f"{observation_path}: {field_name} is empty")
            if isinstance(actions, list):
                for action_index, action in enumerate(actions, start=1):
                    if not isinstance(action, dict):
                        continue
                    for field_name in ("action", "responsible_name", "due_date"):
                        if not str(action.get(field_name) or "").strip():
                            result.warning(
                                f"{observation_path}: management_action_plan[{action_index}]."
                                f"{field_name} is empty"
                            )

    for duplicate in sorted(duplicate_values(observation_ids)):
        result.error(f"06_observations: duplicate observation_id: {duplicate}")


def collect_ids(items: Any, *keys: str) -> set[str]:
    found: set[str] = set()
    if not isinstance(items, list):
        return found
    for item in items:
        if not isinstance(item, dict):
            continue
        for key in keys:
            value = str(item.get(key) or "").strip()
            if value:
                found.add(value)
                break
    return found


def validate_initial_data(project_root: Path, result: ValidationResult) -> set[str]:
    """Check the root audit descriptor and return the risk IDs it declares."""

    initial_data_path = project_root / "initial_data.yml"
    for schema_name in ("audit.schema.json", "risks.schema.json"):
        validate_with_schema(
            data_path=initial_data_path,
            schema_name=schema_name,
            result=result,
            as_warning=True,
        )

    data = load_yaml_if_exists(initial_data_path, result)
    if not isinstance(data, dict):
        return set()
    return collect_ids(data.get("risks"), "id")


def validate_planning_decision(
    project_root: Path,
    declared_risk_ids: set[str],
    result: ValidationResult,
    *,
    strict: bool = False,
) -> set[str] | None:
    """Check the Risk -> Control link and return the risk IDs taken into testing.

    This is the first link of the traceability chain: every risk the audit
    program tests should come from the risk assessment, and every control should
    attach to a risk the audit actually took into scope.
    """

    planning_path = project_root / "01_planning" / "planning_decision.yml"
    if not planning_path.exists():
        result.warning("Planning decision not created yet: 01_planning/planning_decision.yml")
        return None

    data = load_yaml_if_exists(planning_path, result)
    if not isinstance(data, dict):
        result.error(f"{planning_path}: planning decision must be a YAML mapping")
        return None

    for field_name in ("included_risks", "excluded_risks", "controls", "recommended_tests", "pending_risks"):
        items = data.get(field_name, [])
        if not isinstance(items, list) or any(not isinstance(item, dict) for item in items):
            result.error(f"{planning_path}: {field_name} must be a list of mappings")
            return None

    included_ids = collect_ids(data.get("included_risks"), "id")
    excluded_ids = collect_ids(data.get("excluded_risks"), "id")

    for group in ("included_risks", "excluded_risks"):
        ids = [str(row["id"]) for row in data.get(group, []) if row.get("id")]
        for rid in sorted(duplicate_values(ids)):
            result.error(f"{planning_path}: duplicate risk {rid} in {group}")
    if declared_risk_ids:
        for risk_id in sorted((included_ids | excluded_ids) - declared_risk_ids):
            result.warning(
                f"{planning_path}: risk {risk_id} is not declared in initial_data.yml"
            )
        if strict:
            for risk_id in sorted(declared_risk_ids - included_ids - excluded_ids):
                result.warning(
                    f"{planning_path}: risk {risk_id} from initial_data.yml is neither "
                    "included nor excluded, so the scoping decision is not documented"
                )

    for risk_id in sorted(included_ids & excluded_ids):
        result.error(
            f"{planning_path}: risk {risk_id} is both included and excluded"
        )

    controls = data.get("controls")
    if isinstance(controls, list):
        for index, control in enumerate(controls, start=1):
            if not isinstance(control, dict):
                continue
            control_risk = str(control.get("risk_id") or control.get("risk") or "").strip()
            if not control_risk:
                continue
            if control_risk not in included_ids:
                result.warning(
                    f"{planning_path}: controls[{index}] references risk {control_risk}, "
                    "which is not in included_risks, so it produces no audit program row"
                )

    return included_ids


def validate_generated_document(
    project_root: Path,
    relative_path: str,
    expected_blocks: tuple[str, ...],
    result: ValidationResult,
) -> None:
    """Check that a generated QMD document can still receive generated content.

    A deleted AUTO marker makes `auditflow create report` silently stop writing
    that section, and a stale digest means the document predates the current
    observations. Both leave a document that looks finished but no longer matches
    the audit file it is supposed to be rebuilt from.
    """

    document_path = project_root / relative_path
    if not document_path.exists():
        return

    try:
        content = document_path.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as exc:
        result.error(f"Could not read {relative_path}: {exc}")
        return

    for name in missing_block_names(content, expected_blocks):
        result.error(
            f"{relative_path}: generated section AUTO:{name} has no marker, so its "
            "content is missing from the document"
        )

    if not result.errors:
        from auditflow.commands import archive, report

        try:
            generator = report if expected_blocks == REPORT_BLOCK_NAMES else archive
            blocks = generator.build_blocks(project_root)
            # Ignore the file inventory here: a reviewer may not have raw evidence.
            blocks.pop("EVIDENCE_MAP", None)
            changed = [key for key, body in blocks.items()
                       if replace_auto_blocks(content, {key: body}, keep_unknown=True) != content]
            if changed:
                result.warning(f"{relative_path}: outdated AUTO sections: {', '.join(changed)}. "
                               "Run auditflow refresh.")
        except (AuditFlowError, AttributeError, TypeError, ValueError, OSError) as exc:
            result.error(f"{relative_path}: cannot compare generated sections: {exc}")

    stamped = stamped_observations_digest(content)
    if not stamped:
        result.warning(
            f"{relative_path}: no generation stamp, so it cannot be checked against "
            "06_observations. Regenerate it to record one."
        )
    elif stamped != observations_digest(project_root):
        result.warning(
            f"{relative_path}: observations changed after this document was "
            "generated. Regenerate it before sharing."
        )


def validate_evidence_manifest(project_root: Path, result: ValidationResult) -> None:
    manifest_path = project_root / "04_evidence" / "evidence_manifest.yml"
    if not manifest_path.exists():
        return
    try:
        load_evidence_manifest(project_root)
    except EvidenceManifestError as exc:
        result.error(f"Invalid evidence manifest: {exc}")


def validate_project(project_root: Path, *, strict: bool = False,
                     evidence_project: Path | None = None, target: str = "archive") -> ValidationResult:
    result = ValidationResult()
    validate_required_structure(evidence_project or project_root, result)
    try:
        if target != "fieldwork":
            scope_history(project_root)
    except AuditFlowError as exc:
        result.error(str(exc))
    load_yaml(project_root / "initial_data.yml", result)
    for file_name in REQUIRED_ADMIN_FILES:
        load_yaml(project_root / "00_admin" / file_name, result)

    try:
        questions(project_root)
    except AuditFlowError as exc:
        result.error(str(exc))

    declared_risk_ids = validate_initial_data(project_root, result)
    included_risk_ids = validate_planning_decision(
        project_root,
        declared_risk_ids,
        result,
        strict=strict,
    )

    program_rows = validate_audit_program(
        project_root,
        result,
        strict=strict,
        included_risk_ids=included_risk_ids,
        evidence_project=evidence_project,
        fieldwork=target == "fieldwork",
    )
    if target == "fieldwork":
        return result
    validate_observations(project_root, program_rows, result, strict=strict)
    validate_evidence_manifest(evidence_project or project_root, result)
    validate_generated_document(
        project_root,
        "07_reporting/report.qmd",
        REPORT_BLOCK_NAMES,
        result,
    )
    if target == "report":
        return result
    validate_generated_document(
        project_root,
        "09_archive/audit_story.qmd",
        ARCHIVE_BLOCK_NAMES,
        result,
    )

    return result
