from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import yaml

from auditflow.errors import AuditFlowDataError
from auditflow.ids import require_safe_workpaper_ref
from auditflow.localization import (
    message,
    project_messages,
    read_project_language,
    render_localized_template,
)
from auditflow.yaml_io import read_yaml_mapping


FRONT_MATTER = re.compile(r"\A\ufeff?---[ \t]*\r?\n(.*?)^---[ \t]*\r?$", re.MULTILINE | re.DOTALL)


def text_value(value: Any) -> str:
    return "" if value is None else str(value).strip()


def workpaper_title(row: dict[str, Any], default_title: str = "Workpaper") -> str:
    workpaper_ref = text_value(row.get("workpaper_ref", ""))
    control_description = text_value(row.get("control_description", ""))
    risk_title = text_value(row.get("risk_title", ""))
    test_id = text_value(row.get("test_id", ""))

    subject = control_description or risk_title or test_id or default_title

    if workpaper_ref:
        return f"{workpaper_ref} — {subject}"

    return subject


def sync_workpaper_title(path: Path, title: str, *, require_generated: bool = False) -> bool:
    """Replace the title value and keep the rest of the file byte-for-byte."""
    content = path.read_bytes().decode("utf-8")
    header = FRONT_MATTER.match(content)
    if not header:
        return False
    try:
        metadata = yaml.safe_load(header[1])
        document = yaml.compose(header[1], Loader=yaml.SafeLoader)
    except yaml.YAMLError:
        return False
    if not isinstance(metadata, dict) or not isinstance(document, yaml.MappingNode):
        return False
    audit = metadata.get("auditflow", {})
    previous = audit.get("generated_title") if isinstance(audit, dict) else None
    if require_generated and previous is None:
        return False
    if previous is not None and previous != metadata.get("title"):
        return False  # The auditor has chosen a custom title.
    if metadata.get("title") == title:
        return False
    titles = [value for key, value in document.value
              if isinstance(key, yaml.ScalarNode) and key.value == "title"]
    if len(titles) != 1 or not isinstance(titles[0], yaml.ScalarNode):
        return False
    node = titles[0]
    if node.start_mark is None or node.end_mark is None:
        return False
    start = header.start(1) + node.start_mark.index
    end = header.start(1) + node.end_mark.index
    old_value = content[start:end]
    # An alias can point elsewhere, and replacing an anchor would break its aliases.
    line_start = content.rfind("\n", 0, start) + 1
    if (
        not re.fullmatch(r"""["']?title["']?:[ \t]*""", content[line_start:start])
        or old_value.startswith("&")
    ):
        return False
    line_ending = "\r\n" if old_value.endswith("\r\n") else "\n" if old_value.endswith("\n") else ""
    replacement = json.dumps(title, ensure_ascii=False) + line_ending
    content = content[:start] + replacement + content[end:]
    if previous is not None:
        pattern = r"(?m)^(  generated_title: )[^\r\n]*"
        updated_header = FRONT_MATTER.match(content)
        if not updated_header or not re.search(pattern, updated_header[1]):
            return False
        content = re.sub(pattern, lambda m: m[1] + json.dumps(title, ensure_ascii=False),
                         content, count=1)
    path.write_bytes(content.encode("utf-8"))
    return True


def build_workpaper_qmd(
    row: dict[str, Any],
    *,
    language: str = "en",
    default_title: str = "Workpaper",
) -> str:
    workpaper_ref = text_value(row.get("workpaper_ref", ""))

    if not workpaper_ref:
        raise AuditFlowDataError("Program row is missing workpaper_ref.")

    return render_localized_template(
        "workpaper.qmd",
        {
            "title": json.dumps(workpaper_title(row, default_title=default_title), ensure_ascii=False),
            "workpaper_ref": workpaper_ref,
        },
        language,
    )


def generate_workpapers(
    project_root: Path, overwrite: bool = False, *, existing_only: bool = False,
    preserve_legacy_titles: bool = False,
) -> dict[str, Any]:
    audit_program_path = project_root / "03_audit_program" / "audit_program.yml"
    workpapers_dir = project_root / "05_workpapers"
    workpapers_dir.mkdir(parents=True, exist_ok=True)

    audit_program = read_yaml_mapping(
        audit_program_path,
        label="Audit program (run 'auditflow create audit-program' first)",
    )
    rows = audit_program.get("program_rows", [])
    language = read_project_language(project_root)
    messages = project_messages(project_root)

    if not isinstance(rows, list):
        raise AuditFlowDataError(
            "Expected audit_program.yml to contain a list field: program_rows"
        )

    created = 0
    updated = 0
    skipped = 0
    missing_workpaper_ref = 0
    seen_refs: dict[str, str] = {}
    validated_rows: list[tuple[dict[str, Any], str]] = []

    for row in rows:
        if not isinstance(row, dict):
            continue

        workpaper_ref = text_value(row.get("workpaper_ref", ""))
        test_id = text_value(row.get("test_id", "")) or "?"

        if not workpaper_ref:
            missing_workpaper_ref += 1
            continue

        # The reference is the workpaper's file name. Two rows sharing one
        # reference would overwrite each other's workpaper, so this is refused
        # rather than reported as a skip.
        require_safe_workpaper_ref(workpaper_ref, f"Program row {test_id}")
        ref_key = workpaper_ref.casefold()
        if ref_key in seen_refs:
            raise AuditFlowDataError(
                f"03_audit_program/audit_program.yml: rows {seen_refs[ref_key]} "
                f"and {test_id} share workpaper_ref {workpaper_ref}. "
                "Run 'auditflow create audit-program' to reassign unique references."
            )
        seen_refs[ref_key] = test_id
        validated_rows.append((row, workpaper_ref))

    # Validate all references before overwriting any auditor-owned file.
    default_title = message(messages, "workpaper.default_title")
    for row, workpaper_ref in validated_rows:
        target = workpapers_dir / f"{workpaper_ref}.qmd"

        if existing_only and not target.exists():
            skipped += 1
            continue
        if target.exists() and not overwrite:
            if sync_workpaper_title(
                target, workpaper_title(row, default_title),
                require_generated=existing_only or preserve_legacy_titles,
            ):
                updated += 1
            else:
                skipped += 1
            continue

        target.write_text(
            build_workpaper_qmd(
                row,
                language=language,
                default_title=default_title,
            ),
            encoding="utf-8",
        )
        created += 1

    return {
        "created": created,
        "updated": updated,
        "skipped": skipped,
        "missing_workpaper_ref": missing_workpaper_ref,
        "workpapers_dir": str(workpapers_dir),
    }
