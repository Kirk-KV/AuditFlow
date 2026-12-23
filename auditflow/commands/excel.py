"""One-way export of current audit records."""

from pathlib import Path
from shutil import copyfileobj
from tempfile import NamedTemporaryFile

from auditflow.commands.audit_program import PROGRAM_TABLE_FIELDS
from auditflow.commands.refresh import PROGRAM
from auditflow.commands.report import read_observations
from auditflow.errors import AuditFlowDataError, AuditFlowFileError
from auditflow.yaml_io import read_optional_yaml_mapping

OBS_FIELDS = (
    "observation_id",
    "title",
    "status",
    "severity",
    "risk_id",
    "test_id",
    "source_workpaper",
    "supporting_workpapers",
    "criteria",
    "condition",
    "cause",
    "risk_effect",
    "recommendation",
)
MAP_FIELDS = (
    "observation_id",
    "title",
    "action_id",
    "action",
    "responsible_name",
    "due_date",
    "status",
)


def export_excel(root: Path, output: Path | None = None, *, overwrite: bool = False) -> Path:
    try:
        from openpyxl import Workbook
    except ImportError as exc:
        raise AuditFlowFileError(
            "Excel export requires openpyxl. Install the updated package."
        ) from exc
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter
    from openpyxl.utils.exceptions import IllegalCharacterError

    output = output or root / "07_reporting/audit.xlsx"
    if output.suffix.lower() != ".xlsx" or output.is_symlink():
        raise AuditFlowFileError("Choose a regular .xlsx file")
    if output.resolve().is_relative_to((root / "04_evidence").resolve()):
        raise AuditFlowFileError("Choose an export destination outside 04_evidence")
    if output.exists() and not overwrite:
        raise AuditFlowFileError(f"{output} exists. Choose another file or pass --overwrite.")
    tests = read_optional_yaml_mapping(root / PROGRAM).get("program_rows", [])
    observations = read_observations(root)
    actions = []
    for obs in observations:
        rows = obs.get("management_action_plan", [])
        if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
            raise AuditFlowDataError(f"{obs['_path']}: invalid management_action_plan")
        actions.extend(
            {**row, "observation_id": obs.get("observation_id"), "title": obs.get("title")}
            for row in rows
        )
    book = Workbook()
    book.remove(book.active)
    for name, fields, records in (
        ("Program", PROGRAM_TABLE_FIELDS, tests),
        ("Observations", OBS_FIELDS, observations),
        ("Actions", MAP_FIELDS, actions),
    ):
        if not isinstance(records, list) or not all(isinstance(row, dict) for row in records):
            raise AuditFlowDataError(f"{name}: expected a list of records")
        sheet = book.create_sheet(name)
        sheet.freeze_panes = "B2"
        sheet.append(list(fields))
        for index, key in enumerate(fields, 1):
            header = sheet.cell(1, index)
            header.fill = PatternFill("solid", fgColor="193952")
            header.font = Font(bold=True, color="FFFFFF")
            width = max(len(key) + 5, 18)
            for number, row in enumerate(records, 2):
                value = row.get(key)
                if value is None:
                    continue
                text = "\n".join(map(str, value)) if isinstance(value, list) else str(value)
                if len(text) > 32767:
                    raise AuditFlowDataError(
                        f"{name} row {number} {key} exceeds Excel's cell limit"
                    )
                try:
                    cell = sheet.cell(number, index, text)
                except IllegalCharacterError as exc:
                    raise AuditFlowDataError(
                        f"{name} row {number} {key}: invalid character"
                    ) from exc
                cell.data_type = "s"  # Never interpret user text as an Excel formula.
                cell.alignment = Alignment(wrap_text=True, vertical="top")
                width = max(width, min(58, len(text) + 2))
            sheet.column_dimensions[get_column_letter(index)].width = width
        sheet.auto_filter.ref = sheet.dimensions
    try:
        output.parent.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile(dir=output.parent, suffix=".xlsx", delete=False) as handle:
            temp = Path(handle.name)
        try:
            book.save(temp)
            if overwrite:
                temp.replace(output)
            else:
                # Exclusive creation also works on volumes without hard links.
                with temp.open("rb") as source:
                    target = output.open("xb")
                    try:
                        with target:
                            copyfileobj(source, target)
                    except OSError:
                        output.unlink(missing_ok=True)
                        raise
        finally:
            temp.unlink(missing_ok=True)
    except OSError as exc:
        raise AuditFlowFileError(f"Cannot export {output}: {exc}") from exc
    return output
