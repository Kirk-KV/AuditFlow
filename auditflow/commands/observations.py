from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import yaml

from auditflow.errors import AuditFlowDataError
from auditflow.ids import is_safe_workpaper_ref
from auditflow.yaml_io import read_yaml_mapping, write_yaml

OBSERVATION_SECTION_PATTERN = re.compile(
    r"^##[ \t]+(?:Observation proposal|Potential observation|"
    r"Предлагаемое наблюдение)[ \t]*$",
    re.IGNORECASE | re.MULTILINE,
)

FENCED_YAML_PATTERN = re.compile(
    r"```(?:yaml|yml)\s*\n(.*?)\n```",
    re.IGNORECASE | re.DOTALL,
)

OBS_ID_PATTERN = re.compile(r"^OBS-(\d{3,})$", re.IGNORECASE)

GENERATED_FIELDS = (
    "test_id", "risk_id", "risk_title", "control_id", "control_description",
    "control_owner", "source_workpaper", "source_file",
)


def load_yaml_text(text: str, source: Path) -> dict[str, Any]:
    try:
        data = yaml.safe_load(text) or {}
    except yaml.YAMLError as exc:
        raise AuditFlowDataError(f"Invalid observation block in {source}: {exc}") from exc

    if not isinstance(data, dict):
        raise AuditFlowDataError(f"Observation block must be a YAML mapping: {source}")

    return data


def safe_obs_id(value: Any) -> str | None:
    if value is None:
        return None

    text = str(value).strip().upper()

    if not text:
        return None

    match = OBS_ID_PATTERN.match(text)
    if not match:
        return None

    return f"OBS-{int(match.group(1)):03d}"


def workpaper_ref_from_path(path: Path) -> str:
    return path.stem


def extract_observation_block(workpaper_path: Path) -> dict[str, Any] | None:
    text = workpaper_path.read_text(encoding="utf-8")
    section_match = OBSERVATION_SECTION_PATTERN.search(text)

    if not section_match:
        return None

    section_start = section_match.end()
    next_heading_match = re.search(
        r"^##[ \t]+",
        text[section_start:],
        re.MULTILINE,
    )

    if next_heading_match:
        section_text = text[
            section_start : section_start + next_heading_match.start()
        ]
    else:
        section_text = text[section_start:]

    yaml_match = FENCED_YAML_PATTERN.search(section_text)

    if not yaml_match:
        return None

    return load_yaml_text(yaml_match.group(1), workpaper_path)


def proposed_title(block: dict[str, Any]) -> str:
    """Return proposed observation title, supporting both current and older block styles."""

    proposal = block.get("proposed_observation")

    if isinstance(proposal, dict):
        return str(proposal.get("title", "") or "").strip()

    if isinstance(proposal, str):
        value = proposal.strip().lower()
        if value in {"no", "false", "none", "not_required", "not required"}:
            return ""
        if value in {"yes", "true", "proposed"}:
            return str(block.get("title", "") or "").strip()

    status = str(block.get("status", "") or "").strip().lower()
    if status in {"not_required", "none", "no_observation"}:
        return ""

    if status == "proposed":
        return str(block.get("title", "") or "").strip()

    return ""


def proposals(block: dict) -> list[tuple[str, str]]:
    if "proposed_observations" not in block:
        title = proposed_title(block)
        return [("", title)] if title else []
    rows = block["proposed_observations"]
    if not isinstance(rows, list) or proposed_title(block):
        raise AuditFlowDataError("Use a single proposed_observations list with IDs and titles")
    result = []
    for row in rows:
        key = safe_obs_id(row.get("id")) if isinstance(row, dict) else None
        if not key or not isinstance(row.get("title"), str) or not row["title"].strip():
            raise AuditFlowDataError("Each proposal requires an OBS-001 style id and title")
        if any(existing == key for existing, _ in result):
            raise AuditFlowDataError(f"{key}: repeated proposal")
        result.append((key, row["title"].strip()))
    return result


def sources(obs: dict) -> list[str]:
    primary = str(obs.get("source_workpaper") or "")
    extra = obs.get("supporting_workpapers", [])
    if not isinstance(extra, list) or any(
        not isinstance(ref, str) or not is_safe_workpaper_ref(ref) for ref in extra
    ):
        raise AuditFlowDataError("Invalid supporting_workpapers list")
    refs = ([primary] if primary else []) + extra
    if len(set(refs)) != len(refs):
        raise AuditFlowDataError("Duplicate workpaper in observation sources")
    return refs


def index_program_rows(audit_program: dict[str, Any]) -> dict[str, dict[str, Any]]:
    rows = audit_program.get("program_rows", [])

    if not isinstance(rows, list):
        raise AuditFlowDataError("audit_program.yml: program_rows must be a list")

    result = {}

    for row in rows:
        if not isinstance(row, dict):
            continue

        workpaper_ref = row.get("workpaper_ref")
        if workpaper_ref:
            if str(workpaper_ref) in result:
                raise AuditFlowDataError(f"Duplicate workpaper_ref: {workpaper_ref}")
            result[str(workpaper_ref)] = row

    return result


def existing_observation_files(observations_dir: Path) -> list[Path]:
    if not observations_dir.exists():
        return []

    return sorted(observations_dir.glob("OBS-*.yml"))


def read_existing_observations(
    observations_dir: Path,
) -> tuple[dict[str, dict[str, Any]], set[str]]:
    by_id: dict[str, dict[str, Any]] = {}
    used_ids: set[str] = set()

    for path in existing_observation_files(observations_dir):
        file_id = safe_obs_id(path.stem)
        if file_id:
            used_ids.add(file_id)
        obs = read_yaml_mapping(path, label="Observation")

        obs_id = safe_obs_id(obs.get("observation_id") or path.stem)
        if obs_id:
            used_ids.add(obs_id)

        if not obs_id or file_id != obs_id or obs_id in by_id:
            raise AuditFlowDataError(f"Invalid or duplicate observation ID in {path}")
        sources(obs)
        by_id[obs_id] = {"path": path, "data": obs}

    return by_id, used_ids


def next_observation_id(used_ids: set[str]) -> str:
    used_numbers = []

    for obs_id in used_ids:
        match = OBS_ID_PATTERN.match(obs_id)
        if match:
            used_numbers.append(int(match.group(1)))

    next_number = (max(used_numbers) + 1) if used_numbers else 1

    while True:
        candidate = f"OBS-{next_number:03d}"
        if candidate not in used_ids:
            used_ids.add(candidate)
            return candidate
        next_number += 1


def default_management_action_plan() -> list[dict[str, Any]]:
    return [
        {
            "action_id": "MAP-001",
            "action": "",
            "responsible_name": "",
            "due_date": "",
        }
    ]


def build_observation(
    *,
    observation_id: str,
    workpaper_path: Path,
    workpaper_ref: str,
    program_row: dict[str, Any],
    title: str,
) -> dict[str, Any]:
    return {
        "observation_id": observation_id,
        "status": "draft",
        "source_workpaper": workpaper_ref,
        "source_file": f"05_workpapers/{workpaper_path.name}",
        "test_id": program_row.get("test_id", ""),
        "risk_id": program_row.get("risk_id", ""),
        "risk_title": program_row.get("risk_title", ""),
        "control_id": program_row.get("control_id"),
        "control_description": program_row.get("control_description", ""),
        "control_owner": program_row.get("control_owner", ""),
        "title": title,
        "severity": "",
        "condition": "",
        "criteria": "",
        "cause": "",
        "risk_effect": "",
        "recommendation": "",
        "management_action_plan": default_management_action_plan(),
    }


def update_linked_fields(path: Path, observation: dict) -> bytes:
    """Patch scalar metadata in place, keeping manual YAML comments and block styles."""
    source = path.read_bytes().decode("utf-8")
    document = yaml.compose(source, Loader=yaml.SafeLoader)
    if not isinstance(document, yaml.MappingNode) or document.flow_style:
        raise AuditFlowDataError(f"{path}: use a block mapping for observation metadata")
    edits = []
    remaining = set(GENERATED_FIELDS)
    previous = read_yaml_mapping(path)
    for key, node in document.value:
        if key.value not in GENERATED_FIELDS:
            continue
        if key.value not in remaining:
            raise AuditFlowDataError(f"{path}: duplicate {key.value}")
        remaining.remove(key.value)
        if previous.get(key.value) == observation[key.value]:
            continue
        start, end = node.start_mark.index, node.end_mark.index
        value = source[start:end]
        if (not isinstance(node, yaml.ScalarNode) or start < key.end_mark.index
                or value.startswith("&")):
            raise AuditFlowDataError(f"{path}: cannot safely update {key.value}")
        newline = "\r\n" if value.endswith("\r\n") else "\n" if value.endswith("\n") else ""
        replacement = json.dumps(observation[key.value], ensure_ascii=False)
        edits.append((start, end, ("" if value else " ") + replacement + newline))
    for start, end, replacement in reversed(edits):
        source = source[:start] + replacement + source[end:]
    if remaining:
        newline = "\r\n" if "\r\n" in source else "\n"
        extra = "".join(f"{key}: {json.dumps(observation[key], ensure_ascii=False)}{newline}"
                        for key in GENERATED_FIELDS if key in remaining)
        start = document.start_mark.index
        source = source[:start] + extra + source[start:]
    if load_yaml_text(source, path) != observation:
        raise AuditFlowDataError(f"{path}: manual fields would change. Review the YAML.")
    return source.encode("utf-8")


def generate_observations(
    *,
    audit_project_root: Path,
    overwrite: bool,
    clean_stale: bool,
    existing_only: bool = False,
) -> dict[str, Any]:
    audit_program_path = audit_project_root / "03_audit_program" / "audit_program.yml"
    workpapers_dir = audit_project_root / "05_workpapers"
    observations_dir = audit_project_root / "06_observations"

    audit_program = read_yaml_mapping(
        audit_program_path,
        label="Audit program (run 'auditflow create audit-program' first)",
    )
    program_rows_by_workpaper = index_program_rows(audit_program)
    observations_dir.mkdir(parents=True, exist_ok=True)

    existing_by_id, used_ids = read_existing_observations(observations_dir)

    pending = {}
    created = 0
    updated = 0
    skipped_existing = 0
    skipped_not_required = 0
    missing_block: list[str] = []
    stale_candidates: list[Path] = []
    claimed: set[str] = set()
    requests = []

    for workpaper_path in sorted(workpapers_dir.glob("*.qmd")):
        workpaper_ref = workpaper_ref_from_path(workpaper_path)
        block = extract_observation_block(workpaper_path)

        if block is None:
            missing_block.append(workpaper_path.name)
            continue

        entries = proposals(block)
        if not entries:
            skipped_not_required += 1
            continue
        if workpaper_ref not in program_rows_by_workpaper:
            raise AuditFlowDataError(
                f"Workpaper {workpaper_ref} has a proposed observation, but no matching "
                "workpaper_ref was found in 03_audit_program/audit_program.yml. "
                "Run 'auditflow create audit-program' and 'auditflow create workpapers'."
            )
        for obs_id, title in entries:
            if not obs_id:
                matching = [key for key, item in existing_by_id.items()
                            if item["data"].get("source_workpaper") == workpaper_ref]
                if len(matching) > 1:
                    raise AuditFlowDataError(f"{workpaper_ref}: specify individual proposal IDs")
                obs_id = matching[0] if matching else ""
            if obs_id:
                if obs_id in claimed:
                    raise AuditFlowDataError(
                        f"{obs_id}: repeated proposal. Add other sources to supporting_workpapers."
                    )
                claimed.add(obs_id)
                used_ids.add(obs_id)
            requests.append((workpaper_path, obs_id, title))

    for workpaper_path, obs_id, title in requests:
        workpaper_ref = workpaper_ref_from_path(workpaper_path)
        program_row = program_rows_by_workpaper[workpaper_ref]
        existing = existing_by_id.get(obs_id)
        if existing_only and not existing:
            continue
        observation_id = obs_id or next_observation_id(used_ids)
        if existing and existing["data"].get("source_workpaper") != workpaper_ref:
            raise AuditFlowDataError(f"{observation_id}: different primary workpaper")
        target_path = existing["path"] if existing else observations_dir / f"{observation_id}.yml"
        observation = build_observation(
            observation_id=observation_id,
            workpaper_path=workpaper_path,
            workpaper_ref=workpaper_ref,
            program_row=program_row,
            title=title,
        )

        if existing and "supporting_workpapers" in existing["data"]:
            observation["supporting_workpapers"] = existing["data"]["supporting_workpapers"]
        if existing and not overwrite:
            previous = existing["data"]
            if any(previous.get(k) and previous[k] != observation[k]
                   for k in ("test_id", "risk_id", "control_id")):
                raise AuditFlowDataError(f"{target_path}: source procedure changed. Review before reassignment.")
            observation = {**previous, **{key: observation[key] for key in GENERATED_FIELDS}}
            if observation == previous:
                skipped_existing += 1
                continue

        pending[target_path] = (update_linked_fields(target_path, observation)
                                if existing and not overwrite else observation)

        if existing:
            updated += 1
        else:
            created += 1

    for obs_id, item in existing_by_id.items():
        if obs_id in claimed:
            continue
        stale_candidates.append(item["path"])
        ref = str(item["data"].get("source_workpaper") or "")
        if clean_stale and (not is_safe_workpaper_ref(ref) or not (workpapers_dir / f"{ref}.qmd").is_file()
                            or item["data"].get("supporting_workpapers")):
            raise AuditFlowDataError(f"Review sources before removing {item['path'].name}.")

    deleted_stale = 0
    if clean_stale and missing_block:
        raise AuditFlowDataError("Cannot clean observations with missing proposal blocks: " + ", ".join(missing_block))
    for target_path, observation in pending.items():
        if isinstance(observation, bytes):
            target_path.write_bytes(observation)
        else:
            write_yaml(target_path, observation)
    if clean_stale:
        for path in stale_candidates:
            path.unlink(missing_ok=True)
            deleted_stale += 1

    return {
        "created": created,
        "updated": updated,
        "skipped_existing": skipped_existing,
        "skipped_not_required": skipped_not_required,
        "missing_block": missing_block,
        "stale_candidates": [str(path) for path in stale_candidates],
        "deleted_stale": deleted_stale,
        "observations_dir": str(observations_dir),
    }
