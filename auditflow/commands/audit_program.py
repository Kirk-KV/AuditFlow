from __future__ import annotations

import json
import re
from collections import defaultdict
from pathlib import Path
from typing import Any

from auditflow.blocks import missing_block_names
from auditflow.document_tables import html_table, refresh_table_document
from auditflow.errors import AuditFlowDataError
from auditflow.ids import build_workpaper_ref, is_safe_workpaper_ref
from auditflow.localization import (
    load_messages,
    message,
    read_project_language,
    render_localized_template,
)
from auditflow.yaml_io import read_optional_yaml_mapping, read_yaml_mapping, update_yaml, write_yaml

PROGRAM_TABLE_FIELDS = (
    "test_id",
    "risk_id",
    "risk_title",
    "risk_reasoning",
    "control_id",
    "control_description",
    "control_owner",
    "design_assessment",
    "planning_approach",
    "test_objective",
    "test_hypothesis",
    "test_script",
    "workpaper_ref",
)


# Only these fields inherit planning edits. IDs and workpaper references are stable.
PLANNING_FIELDS = (
    "risk_title", "risk_reasoning", "control_description", "control_owner",
    "design_assessment", "planning_approach", "test_objective",
)


def normalize_id(value: Any) -> str | None:
    if value is None:
        return None

    result = str(value).strip()

    if result == "" or result.upper() in {"N/A", "NA", "NONE", "NULL"}:
        return None

    return result


def first_non_empty(item: dict[str, Any], *keys: str, default: Any = "") -> Any:
    for key in keys:
        value = item.get(key)
        if value not in (None, "", [], {}):
            return value

    return default


def get_control_id(control: dict[str, Any]) -> str | None:
    return normalize_id(first_non_empty(control, "control_id", "id"))


def get_risk_title(risk: dict[str, Any]) -> str:
    return str(first_non_empty(risk, "title", "risk_title", default=""))


def get_risk_reasoning(risk: dict[str, Any]) -> str:
    return str(first_non_empty(risk, "reasoning", "rationale", default=""))


def get_description(item: dict[str, Any]) -> str:
    return str(
        first_non_empty(
            item,
            "control_description",
            "description",
            "control",
            default="",
        )
    )


def get_owner(item: dict[str, Any]) -> str:
    return str(first_non_empty(item, "control_owner", "owner", default=""))


def index_by(items: list[dict[str, Any]], key: str) -> dict[str, dict[str, Any]]:
    return {str(item[key]): item for item in items if item.get(key) is not None}


def make_test_id(index: int) -> str:
    return f"T-{index:03d}"


def make_workpaper_ref(
    entity_id: str | None,
    fallback_test_id: str,
    *,
    taken: set[str],
    preferred: str | None = None,
) -> str:
    """Return the file-name-safe workpaper reference for one program row.

    The reference is written into audit_program.yml and used verbatim as the
    workpaper file name, so it is normalized here, at the point it is created,
    rather than by each consumer.
    """

    return build_workpaper_ref(
        control_id=normalize_id(entity_id),
        test_id=fallback_test_id,
        taken=taken,
        preferred=preferred,
    )


def _records(data: dict, field: str) -> list[dict]:
    items = data.get(field, [])
    if not isinstance(items, list) or not all(isinstance(item, dict) for item in items):
        raise AuditFlowDataError(f"{field} must be a list of mappings")
    return items


def _pair(item: dict) -> tuple[str, str | None]:
    return (
        normalize_id(first_non_empty(item, "risk_id", "risk")) or "",
        normalize_id(item.get("control_id")),
    )


def build_program_rows(
    planning_decision: dict[str, Any],
    existing_program: dict[str, Any] | None,
    messages: dict[str, Any],
    *,
    preserve_legacy_refs: bool = False,
    planning_baseline: dict | None = None,
) -> list[dict[str, Any]]:
    """Match explicit tests by ID, implicit ones by a unique risk/control pair."""
    risks = {}
    for risk in _records(planning_decision, "included_risks"):
        rid = normalize_id(risk.get("id"))
        if rid:
            if rid in risks:
                raise AuditFlowDataError(f"Duplicate included risk: {rid}")
            risks[rid] = risk

    for risk in _records(planning_decision, "excluded_risks"):
        if normalize_id(risk.get("id")) in risks:
            raise AuditFlowDataError(f"Risk {risk['id']} is both included and excluded")

    controls = {}
    for control in _records(planning_decision, "controls"):
        rid = _pair(control)[0]
        if rid not in risks:
            continue
        key = rid, get_control_id(control)
        if key in controls:
            raise AuditFlowDataError(
                f"Duplicate control for {key}. Use recommended_tests for multiple tests."
            )
        controls[key] = control

    previous = (existing_program or {}).get("planning_baseline", {})
    if not isinstance(previous, dict):
        raise AuditFlowDataError("audit_program.yml: planning_baseline must be a mapping")
    existing = {}
    refs = set()
    for row in _records(existing_program or {}, "program_rows"):
        tid = str(row.get("test_id") or "")
        ref = str(row.get("workpaper_ref") or "")
        if not re.fullmatch(r"T-[0-9]{3,}", tid) or tid in existing:
            raise AuditFlowDataError(f"Invalid or duplicate test_id: {tid!r}")
        if not is_safe_workpaper_ref(ref) or ref.casefold() in refs:
            raise AuditFlowDataError(f"Invalid or duplicate workpaper_ref: {ref!r}")
        existing[tid] = row
        refs.add(ref.casefold())

    recommendations = defaultdict(list)
    explicit = set()
    for test in _records(planning_decision, "recommended_tests"):
        key = _pair(test)
        if not key[0]:
            continue  # An unassigned idea in the planning document.
        if key[0] not in risks or (key[1] and key not in controls):
            raise AuditFlowDataError(f"recommended_tests: unknown risk/control {key}")
        tid = normalize_id(test.get("id"))
        if tid:
            if not re.fullmatch(r"T-[0-9]{3,}", tid) or tid in explicit:
                raise AuditFlowDataError(f"Invalid or duplicate recommended test: {tid}")
            if tid in existing and _pair(existing[tid]) != key:
                raise AuditFlowDataError(
                    f"{tid} already belongs to {_pair(existing[tid])}, not {key}"
                )
            explicit.add(tid)
        recommendations[key].append((tid, test))
        controls.setdefault(key, {})

    reserved = set(existing) | explicit
    next_index = max((int(tid[2:]) for tid in existing), default=0) + 1
    used = set()
    rows = []
    for rid, risk in risks.items():
        keys = [key for key in controls if key[0] == rid] or [(rid, None)]
        for key in keys:
            control = controls.get(key, {})
            tests = recommendations.get(key) or [(None, {})]
            candidates = [
                tid for tid, row in existing.items() if tid not in explicit and _pair(row) == key
            ]
            if any(not tid for tid, _ in tests) and (len(tests) > 1 or len(candidates) > 1):
                raise AuditFlowDataError(
                    f"Ambiguous tests for {key}. Specify IDs in recommended_tests."
                )
            for tid, test in tests:
                if not tid and candidates:
                    tid = candidates[0]
                if not tid:
                    while make_test_id(next_index) in reserved:
                        next_index += 1
                    tid = make_test_id(next_index)
                    reserved.add(tid)
                used.add(tid)
                old = existing.get(tid, {})
                ref = old.get("workpaper_ref") or make_workpaper_ref(
                    key[1] or f"{rid}-NO-CONTROL",
                    tid,
                    taken=refs,
                )
                default_design = (
                    "" if key[1] else message(messages, "audit_program.no_control_design")
                )
                row = {
                    "test_id": tid,
                    "risk_id": rid,
                    "risk_title": get_risk_title(risk),
                    "risk_reasoning": get_risk_reasoning(risk),
                    "control_id": key[1],
                    "control_description": get_description(control),
                    "control_owner": get_owner(control),
                    "design_assessment": first_non_empty(
                        control, "design_assessment", default=default_design
                    ),
                    "planning_approach": first_non_empty(control, "planning_approach"),
                    "test_objective": first_non_empty(test, "test_objective", "title"),
                    "test_hypothesis": "",
                    "test_script": [],
                    "workpaper_ref": ref,
                }
                # Snapshot defaults before applying any local overrides.
                if planning_baseline is not None:
                    planning_baseline[tid] = {field: row[field] for field in PLANNING_FIELDS}
                prior = previous.get(tid, {})
                if not isinstance(prior, dict):
                    raise AuditFlowDataError(f"Invalid planning_baseline for {tid}")
                for field, value in old.items():
                    if field in PLANNING_FIELDS:
                        # Without a baseline only blanks can safely inherit a new value.
                        if field in prior and value == prior[field]:
                            continue
                        if field not in prior and value in ("", None):
                            continue
                    if not preserve_legacy_refs and field in {
                        "analysis_refs", "output_refs", "evidence_refs",
                    }:
                        continue
                    row[field] = value
                rows.append(row)

    removed = sorted(set(existing) - used)
    if removed:
        raise AuditFlowDataError(
            f"Unmatched existing procedures: {', '.join(removed)}. "
            "Review planning and program IDs before removing or reassigning procedures."
        )
    return rows


def planning_changes(previous: dict, planned: dict) -> list[str]:
    """Describe changes before writing, including conflicting local refinements."""
    existing = index_by(previous.get("program_rows", []), "test_id")
    baseline = previous.get("planning_baseline", {})
    changes = []
    for row in planned["program_rows"]:
        tid = row["test_id"]
        if tid not in existing:
            changes.append(f"{tid} ({row['risk_id']}, {row['control_id'] or '-'})")
            continue
        old = existing[tid]
        prior = baseline.get(tid, {})
        incoming = planned["planning_baseline"][tid]
        updated = [key for key in PLANNING_FIELDS if row[key] != old.get(key, "")]
        retained = [
            key for key in PLANNING_FIELDS
            if row[key] != incoming[key] and prior.get(key) != incoming[key]
        ]
        if updated:
            changes.append(f"{tid} update {', '.join(updated)}")
        if retained:
            changes.append(f"{tid} review retained program values for {', '.join(retained)}")
    return changes


def build_planning_warnings(
    planning_decision: dict[str, Any],
    messages: dict[str, Any],
) -> dict[str, Any]:
    included_risks = planning_decision.get("included_risks", [])
    risks_by_id = index_by(included_risks, "id")
    included_risk_ids = {rid for rid in risks_by_id if rid.strip()}
    risk_ids_with_controls: set[str] = set()

    for control in planning_decision.get("controls", []):
        if not isinstance(control, dict):
            continue

        risk_id = normalize_id(first_non_empty(control, "risk_id", "risk"))
        control_id = get_control_id(control)

        if risk_id in included_risk_ids and control_id:
            risk_ids_with_controls.add(risk_id)

    risks_without_controls = []

    for risk_id in sorted(included_risk_ids - risk_ids_with_controls):
        risk = risks_by_id[risk_id]
        risks_without_controls.append(
            {
                "risk_id": risk_id,
                "risk_title": get_risk_title(risk),
                "message": message(messages, "audit_program.no_control_warning"),
            }
        )

    return {
        "included_risks_without_valid_controls": risks_without_controls,
    }


def build_audit_program(
    planning_decision: dict[str, Any],
    existing_program: dict[str, Any] | None,
    messages: dict[str, Any] | None = None,
    *,
    preserve_legacy_refs: bool = False,
) -> dict[str, Any]:
    messages = messages or load_messages("en")
    previous = existing_program or {}
    baseline = {}
    rows = build_program_rows(
        planning_decision, existing_program, messages,
        preserve_legacy_refs=preserve_legacy_refs, planning_baseline=baseline,
    )
    metadata = previous.get("program", {})
    if not isinstance(metadata, dict):
        raise AuditFlowDataError("audit_program.yml: program must be a mapping")
    result = {
        **previous,
        "program": {
            "status": "draft",
            "source": {
                "planning_decision": "01_planning/planning_decision.yml",
            },
            "note": message(messages, "audit_program.note"),
            **metadata,
        },
        "program_rows": rows,
        "planning_baseline": baseline,
        "planning_warnings": build_planning_warnings(planning_decision, messages),
    }
    if planning_changes(previous, result):
        result["program"]["status"] = "draft"
    return result


def merge_program(doc: dict, program: dict) -> None:
    """Keep comments on existing procedures when planning introduces new ones."""
    for key, value in program.items():
        if doc.get(key) == value:
            continue
        if key == "program_rows" and isinstance(doc.get(key), list):
            existing = index_by(doc[key], "test_id")
            ordered = []
            for item in value:
                row = existing.get(item["test_id"], {})
                row.update({k: v for k, v in item.items() if k not in row or v != row[k]})
                ordered.append(row)
            doc[key][:] = ordered
        elif isinstance(value, dict) and isinstance(doc.get(key), dict):
            doc[key].update({k: v for k, v in value.items() if doc[key].get(k) != v})
        else:
            doc[key] = value
    if doc != program:
        raise AuditFlowDataError("Cannot safely merge the commented audit program")


def create_audit_program(project_root: Path, overwrite: bool = False) -> dict[str, Any]:
    planning_decision_path = project_root / "01_planning" / "planning_decision.yml"
    audit_program_path = project_root / "03_audit_program" / "audit_program.yml"
    language = read_project_language(project_root)
    messages = load_messages(language)

    planning_decision = read_yaml_mapping(
        planning_decision_path,
        label="Planning decision (run 'auditflow create planning' first)",
    )

    existing_program = None
    if audit_program_path.exists() and not overwrite:
        existing_program = read_yaml_mapping(audit_program_path, label="Audit program")

    audit_program = build_audit_program(
        planning_decision=planning_decision,
        existing_program=existing_program,
        messages=messages,
        preserve_legacy_refs=True,
    )

    if not overwrite:
        previous_refs = {
            r["workpaper_ref"] for r in (existing_program or {}).get("program_rows", [])
        }
        for row in audit_program["program_rows"]:
            ref = row["workpaper_ref"]
            if (
                ref not in previous_refs
                and (project_root / "05_workpapers" / f"{ref}.qmd").exists()
            ):
                raise AuditFlowDataError(
                    f"Unlinked workpaper {ref} already exists. Review before reuse."
                )
    if audit_program != existing_program:
        if existing_program and b"#" in audit_program_path.read_bytes():
            update_yaml(audit_program_path, lambda doc: merge_program(doc, audit_program))
        else:
            write_yaml(audit_program_path, audit_program)
    result = render_program(project_root, audit_program, bool(existing_program))
    result["planning_changes"] = planning_changes(existing_program or {}, audit_program)
    return result


def render_program(project_root: Path, audit_program: dict, preserved: bool = True) -> dict:
    audit_program_path = project_root / "03_audit_program/audit_program.yml"
    document_path = audit_program_path.with_suffix(".qmd")
    language = read_project_language(project_root)
    messages = load_messages(language)
    if document_path.exists():
        content = document_path.read_bytes().decode("utf-8")
    else:
        initial = read_optional_yaml_mapping(project_root / "initial_data.yml")
        audit = initial.get("audit")
        title = audit.get("title") if isinstance(audit, dict) else None
        title = str(title or message(messages, "planning.audit_default"))
        document_title = f"{message(messages, 'audit_program.document_title')} — {title}"
        content = render_localized_template(
            "audit_program.qmd",
            {"title": json.dumps(document_title, ensure_ascii=False)},
            language,
        )
    rows = audit_program["program_rows"]
    table = html_table(
        message(messages, "audit_program.table_headers"),
        [[row.get(field) for field in PROGRAM_TABLE_FIELDS] for row in rows],
        message(messages, "planning.approach.empty"),
    )
    refresh_table_document(document_path, content, "AUDIT_PROGRAM", table)

    return {
        "path": str(audit_program_path),
        "document_path": str(document_path),
        "missing_blocks": missing_block_names(content, ("AUDIT_PROGRAM",)),
        "rows": len(audit_program["program_rows"]),
        "manual_fields_preserved": preserved,
    }
