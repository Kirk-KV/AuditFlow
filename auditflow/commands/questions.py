"""Optional follow-up register. Nothing is sent to recipients."""

import json
from datetime import date
from pathlib import Path

from jsonschema import Draft202012Validator, FormatChecker

from auditflow.errors import AuditFlowDataError
from auditflow.yaml_io import read_yaml_mapping

REGISTER = "00_admin/open_items.yml"


def questions(root: Path, *, owner: str | None = None, today: date | None = None) -> list[dict]:
    path = root / REGISTER
    if not path.exists():
        return []
    data = read_yaml_mapping(path)
    rows = data.get("open_items")
    if isinstance(rows, list):
        for row in rows:
            if isinstance(row, dict):
                for key in ("requested_at", "due_date"):
                    if isinstance(row.get(key), date):
                        row[key] = row[key].isoformat()
    schema = Path(__file__).resolve().parents[1] / "schemas/open_items.schema.json"
    validator = Draft202012Validator(
        json.loads(schema.read_text(encoding="utf-8")), format_checker=FormatChecker()
    )
    for error in validator.iter_errors(data):
        raise AuditFlowDataError(f"{REGISTER} {error.json_path}: {error.message}")
    seen = set()
    result = []
    for row in rows:
        key = row["id"]
        if key in seen:
            raise AuditFlowDataError(f"{REGISTER}: duplicate {key}")
        seen.add(key)
        due = row.get("due_date")
        if due and due < row.get("requested_at", ""):
            raise AuditFlowDataError(f"{REGISTER}: {key} due before requested_at")
        if row["status"] == "resolved":
            continue
        if owner and owner.casefold() != row.get("requested_from", "").casefold():
            continue
        row["overdue"] = bool(due and due < (today or date.today()).isoformat())
        result.append(row)
    return sorted(result, key=lambda row: (row.get("due_date", "9999-12-31"), row["id"]))
