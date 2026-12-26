"""Curated procedures can populate empty fields in a current audit program."""

from pathlib import Path

import yaml

from auditflow.commands.audit_program import render_program
from auditflow.commands.refresh import PROGRAM, check_markers, plan_changes
from auditflow.document_tables import mapping_rows
from auditflow.errors import AuditFlowDataError
from auditflow.localization import read_project_language
from auditflow.template_utils import load_yaml_template
from auditflow.yaml_io import read_yaml_mapping, write_yaml

FIELDS = ("test_objective", "test_hypothesis", "test_script")


def procedure(row: dict) -> dict:
    item = {key: row.get(key, [] if key == "test_script" else "") for key in FIELDS}
    if (
        not all(isinstance(item[k], str) for k in FIELDS[:2])
        or not isinstance(item["test_script"], list)
        or not all(isinstance(step, str) for step in item["test_script"])
    ):
        raise AuditFlowDataError("Expected text for objective and hypothesis and a list of steps")
    return item


def catalog(path: Path | None, language: str = "en") -> dict:
    template = "procedures_ru.yml" if language == "ru" else "procedures.yml"
    data = read_yaml_mapping(path) if path else load_yaml_template(template)
    items = data.get("procedures")
    if not isinstance(items, dict) or not all(
        isinstance(key, str) and isinstance(row, dict) for key, row in items.items()
    ):
        raise AuditFlowDataError("Expected procedures keyed by unique names")
    return {key: procedure(row) for key, row in items.items()}


def find_test(program: dict, test_id: str) -> dict:
    matches = [r for r in mapping_rows(program.get("program_rows")) if r.get("test_id") == test_id]
    if len(matches) != 1:
        raise AuditFlowDataError(f"Expected one test {test_id} in {PROGRAM}")
    return matches[0]


def save_procedure(root: Path, test_id: str, name: str, path: Path, dry_run: bool) -> None:
    if path.suffix.lower() not in (".yaml", ".yml") or not name.strip():
        raise AuditFlowDataError("Supply a procedure name and YAML library path")
    if path.is_symlink() or path.resolve().is_relative_to((root / "04_evidence").resolve()):
        raise AuditFlowDataError("Choose a library outside evidence folders and symbolic links")
    data = read_yaml_mapping(path) if path.exists() else {"procedures": {}}
    if path.exists():
        catalog(path)
    if name in data["procedures"]:
        raise AuditFlowDataError(f"Procedure {name} already exists")
    item = procedure(find_test(read_yaml_mapping(root / PROGRAM), test_id))
    if not any(item.values()):
        raise AuditFlowDataError(f"{test_id} is empty")
    data["procedures"][name] = item
    if not dry_run:
        write_yaml(path, data)


def write_program(path: Path, program: dict) -> None:
    # Preserve authored YAML comments and formatting outside edited fields.
    source = path.read_bytes().decode("utf-8")
    if "#" not in source:
        write_yaml(path, program)
        return
    original = read_yaml_mapping(path)
    edits = []

    def patch(node, old, new):
        if old == new:
            return
        if isinstance(node, yaml.MappingNode) and isinstance(old, dict) and isinstance(new, dict):
            if old.keys() != new.keys():
                raise AuditFlowDataError(
                    f"{path}: add missing keys before applying to commented YAML"
                )
            for key, child in node.value:
                patch(child, old[key.value], new[key.value])
        elif (
            isinstance(node, yaml.SequenceNode)
            and old
            and isinstance(new, list)
            and len(old) == len(new)
        ):
            for child, a, b in zip(node.value, old, new):
                patch(child, a, b)
        else:
            import json

            start, end = node.start_mark.index, node.end_mark.index
            edits.append((start, end, " " + json.dumps(new, ensure_ascii=False)))

    patch(yaml.compose(source, Loader=yaml.SafeLoader), original, program)
    for start, end, value in sorted(edits, reverse=True):
        source = source[:start] + value + source[end:]
    if yaml.safe_load(source) != program:
        raise AuditFlowDataError(f"{path}: cannot safely update this YAML")
    path.write_bytes(source.encode("utf-8"))


def apply_procedure(
    root: Path, test_id: str, name: str, path: Path | None, dry_run: bool, *, confirm=None
) -> list[str]:
    item = catalog(path, read_project_language(root)).get(name)
    if not item:
        raise AuditFlowDataError(f"Unknown procedure {name}")

    def apply(stage: Path):
        check_markers(stage, (Path(PROGRAM).with_suffix(".qmd").as_posix(),))
        program = read_yaml_mapping(stage / PROGRAM)
        row = find_test(program, test_id)
        updates = {key: value for key, value in item.items() if value and not row.get(key)}
        if not updates:
            return
        if not isinstance(program.get("program", {}), dict):
            raise AuditFlowDataError(f"{PROGRAM}: expected program metadata")
        row.update(updates)
        program.setdefault("program", {})["status"] = "draft"
        write_program(stage / PROGRAM, program)
        render_program(stage, program)

    return plan_changes(root, apply, apply=not dry_run, confirm=confirm)
