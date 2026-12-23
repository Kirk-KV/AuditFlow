"""Resolve the scope at each decision point without changing upstream records."""

from pathlib import Path

from auditflow.errors import AuditFlowDataError
from auditflow.yaml_io import read_optional_yaml_mapping

ACTUAL_SCOPE = "07_reporting/actual_scope.yml"
FIELDS = ("in_scope", "out_of_scope", "rationale")


def resolve_scope(source: dict, previous: dict | None = None) -> dict:
    if not isinstance(source, dict):
        raise AuditFlowDataError("scope must be a mapping")
    result = dict(previous or {})
    for key in FIELDS:
        values = source.get(key)
        if values is None:
            continue
        if not isinstance(values, list):
            raise AuditFlowDataError(f"scope.{key} must be a list")
        items = [str(value).strip() for value in values if str(value or "").strip()]
        # A blank template inherits. An explicitly empty list clears the field.
        if items or not values:
            result[key] = items
    return result


def scope_history(root: Path) -> tuple[dict, dict, dict]:
    initial = read_optional_yaml_mapping(root / "initial_data.yml")
    decision = read_optional_yaml_mapping(root / "01_planning/planning_decision.yml")
    original = resolve_scope(initial.get("scope", {}))
    planned = resolve_scope(decision.get("scope", {}), original)
    actual = resolve_scope(read_optional_yaml_mapping(root / ACTUAL_SCOPE), planned)
    return original, planned, actual
