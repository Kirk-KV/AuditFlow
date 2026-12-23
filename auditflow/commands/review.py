"""Local read-only audit review, evidence impact and semantic Git comparisons."""

import subprocess
from collections import defaultdict
from pathlib import Path
from urllib.parse import unquote, urlsplit

import yaml

from auditflow.commands.audit_program import get_risk_reasoning, get_risk_title
from auditflow.commands.evidence import MANIFEST_RELATIVE_PATH, compare_evidence
from auditflow.commands.observations import sources
from auditflow.commands.questions import REGISTER
from auditflow.commands.refresh import PLAN, PROGRAM, REPORT
from auditflow.commands.report import read_observations
from auditflow.commands.status import get_status, load_yaml
from auditflow.commands.validate import ValidationResult, validate_workpaper_evidence_links
from auditflow.document_tables import mapping_rows
from auditflow.errors import AuditFlowDataError
from auditflow.scope import ACTUAL_SCOPE
from auditflow.yaml_io import read_optional_yaml_mapping

DEPENDENCIES = "00_admin/evidence_dependencies.yml"


def evidence_links(root: Path, wp: Path) -> set[Path]:
    result = ValidationResult()
    targets = validate_workpaper_evidence_links(root, wp, result)
    if targets is None:
        raise AuditFlowDataError(" ".join(result.errors + result.warnings))
    # Keep deleted files in the index so that broken links appear in the impact report.
    return {(wp.parent / unquote(urlsplit(url).path)).resolve() for url in targets}


def evidence_impact(root: Path) -> list[str]:
    comparison = compare_evidence(root)
    if not comparison.manifest_exists:
        raise AuditFlowDataError("No baseline. Review files before auditflow evidence refresh.")
    evidence = (root / "04_evidence").resolve()

    def local(value):
        if isinstance(value, str) and value and not Path(value).anchor:
            path = (evidence / value).resolve()
            if path != evidence and path.is_relative_to(evidence):
                return path
        raise AuditFlowDataError(f"{DEPENDENCIES}: expected a path relative to 04_evidence")

    dependents = defaultdict(set)
    for output, inputs in read_optional_yaml_mapping(root / DEPENDENCIES).items():
        if not isinstance(inputs, list) or not inputs:
            raise AuditFlowDataError(f"{DEPENDENCIES}: list inputs for {output}")
        for source in inputs:
            dependents[local(source)].add(local(output))
    papers = defaultdict(set)
    for wp in sorted((root / "05_workpapers").glob("*.qmd")):
        for path in evidence_links(root, wp):
            papers[path].add(wp.stem)
    findings = defaultdict(set)
    for obs in read_observations(root):
        for ref in sources(obs):
            findings[ref].add(obs["_path"].stem)
    lines = []
    for change in comparison.changes:
        lines.append(f"{change.kind} {change.path}")
        changed = local(change.path)
        queue = [changed]
        visited = set()
        matched = False
        while queue:
            path = queue.pop()
            if path in visited:
                continue
            visited.add(path)
            if path != changed:
                lines.append(f"  -> {path.relative_to(evidence).as_posix()}")
            queue.extend(sorted(dependents[path] - visited, reverse=True))
            for ref in sorted(papers[path]):
                matched = True
                downstream = ", ".join(sorted(findings[ref]))
                if downstream and (root / REPORT).is_file():
                    downstream += f" -> {REPORT}"
                lines.append(f"  -> {ref}" + (f" -> {downstream}" if downstream else ""))
        if not matched:
            lines.append("  No linked workpaper found")
    return lines


def review(root: Path) -> list[str]:
    data = get_status(root)
    plan = load_yaml(root / PLAN)
    ru = data["language"] == "ru"
    lines = [
        data["audit_title"],
        (
            "Риск | Тесты | Выводы | Ссылки на доказательства | Наблюдения"
            if ru
            else "Risk | Tests | Conclusions | Evidence links | Observations"
        ),
    ]
    for risk in mapping_rows(plan.get("included_risks")):
        rid = str(risk.get("id") or "")
        if not rid:
            continue
        tests = [row for row in data["trace"] if row[0] == rid]
        links = set()
        observations = set()
        for row in tests:
            wp = root / row[3]
            if wp.is_file():
                links.update(evidence_links(root, wp))
            observations.update(Path(path).stem for path in row[5])
        ids = ", ".join(row[2] for row in tests) or "—"
        lines.append(
            f"{rid} {get_risk_title(risk)} | {ids} | {sum(row[4] for row in tests)}/{len(tests)}"
            f" | {len(links)} | {', '.join(sorted(observations)) or '—'}"
        )
    for risk in mapping_rows(plan.get("excluded_risks")):
        if risk.get("id"):
            label = "Исключён" if ru else "Excluded"
            lines.append(
                f"{label} {risk['id']} {get_risk_title(risk)} | {get_risk_reasoning(risk) or '—'}"
            )
    for item in data["requests"]:
        flag = ("просрочено" if ru else "overdue") if item["overdue"] else item["status"]
        lines.append(
            f"{item['id']} {item.get('related_to', '')} {flag} {item.get('due_date', '')} "
            f"{item.get('requested_from', '')} {item['question']}"
        )
    return lines + [f"! {v}" for v in data["errors"] + data["issues"]]


def records(name: str, data: dict) -> dict:
    """Compare by stable identity, ignoring mapping order and formatting."""
    result = {}

    def add(key, row):
        if key in result:
            raise AuditFlowDataError(f"{name}: ambiguous ID {key}")
        if not isinstance(row, dict):
            raise AuditFlowDataError(f"{name}: expected mapping for {key}")
        result[key] = row

    def rows(section, field="id"):
        for i, row in enumerate(mapping_rows(data.get(section))):
            add(f"{section} {row.get(field) or f'#{i + 1}'}", row)

    if name == PLAN:
        for section in ("included_risks", "excluded_risks", "pending_risks", "recommended_tests"):
            rows(section)
        for i, row in enumerate(mapping_rows(data.get("controls"))):
            add(f"control {row.get('risk_id')} {row.get('id') or i + 1}", row)
        add("planning", {k: data.get(k) for k in ("scope", "overall_conclusion")})
    elif name == PROGRAM:
        rows("program_rows", "test_id")
        add("program", data.get("program", {}))
    elif name == "initial_data.yml":
        rows("risks")
        rows("objectives")
        add("initial", {k: v for k, v in data.items() if k not in ("risks", "objectives")})
    elif name.startswith("06_observations/"):
        key = Path(name).stem
        add(key, {k: v for k, v in data.items() if k != "management_action_plan"})
        for i, row in enumerate(mapping_rows(data.get("management_action_plan"))):
            add(f"{key} {row.get('action_id') or i + 1}", row)
    elif name == REGISTER:
        rows("open_items")
    elif name == MANIFEST_RELATIVE_PATH.as_posix():
        rows("files", "path")
    else:
        add(name, data)
    return result


def changes_since(root: Path, ref: str) -> list[str]:
    def git(*args):
        try:
            return subprocess.run(
                ["git", "-C", str(root), *args],
                check=True,
                capture_output=True,
                encoding="utf-8",
                errors="replace",
                timeout=30,
            ).stdout
        except (OSError, subprocess.SubprocessError) as exc:
            raise AuditFlowDataError(f"Check Git repository and revision {ref!r}: {exc}") from exc

    root = root.resolve()
    sha = git("rev-parse", "--verify", "--end-of-options", ref + "^{commit}").strip()
    paths = {
        PLAN,
        PROGRAM,
        REGISTER,
        "initial_data.yml",
        ACTUAL_SCOPE,
        MANIFEST_RELATIVE_PATH.as_posix(),
        DEPENDENCIES,
    }
    before = set(
        git(
            "ls-tree", "-r", "-z", "--name-only", sha, "--", *sorted(paths), "06_observations"
        ).split("\0")
    )
    paths.update(p for p in before if p.startswith("06_observations/OBS-") and p.endswith(".yml"))
    paths.update(
        p.relative_to(root).as_posix() for p in (root / "06_observations").glob("OBS-*.yml")
    )
    lines = []
    for name in sorted(paths):
        path = root / name
        if path.resolve() != path or not path.resolve().is_relative_to(root):
            raise AuditFlowDataError(f"Cannot compare linked file {name}")
        old = {}
        if name in before:
            try:
                raw = yaml.safe_load(git("show", f"{sha}:./{name}")) or {}
            except yaml.YAMLError as exc:
                raise AuditFlowDataError(f"Invalid YAML at {ref} in {name}") from exc
            if not isinstance(raw, dict):
                raise AuditFlowDataError(f"Expected YAML mapping at {ref} in {name}")
            old = records(name, raw)
        new = records(name, read_optional_yaml_mapping(path)) if path.exists() else {}
        for key in sorted(old.keys() | new.keys()):
            if key not in old or key not in new:
                lines.append(("+ " if key in new else "- ") + key)
            elif old[key] != new[key]:
                a, b = old[key], new[key]
                fields = []
                for field in sorted(a.keys() | b.keys()):
                    if a.get(field) != b.get(field) or (field in a) != (field in b):
                        detail = (
                            f" ({a.get(field)} -> {b.get(field)})"
                            if field in ("status", "severity", "due_date", "risk_id", "control_id")
                            else ""
                        )
                        fields.append(field + detail)
                lines.append(f"~ {key}: {', '.join(fields)}")
    for name in git(
        "diff",
        "--no-ext-diff",
        "--relative",
        "--name-only",
        "-z",
        sha,
        "--",
        "05_workpapers",
        REPORT,
        "04_evidence/02_raw_data/scripts",
    ).split("\0"):
        if name:
            lines.append(f"~ {name}")
    new_files = git(
        "ls-files",
        "-z",
        "--others",
        "--exclude-standard",
        "--",
        "05_workpapers",
        REPORT,
        "04_evidence/02_raw_data/scripts",
    )
    lines.extend("+ " + name for name in new_files.split("\0") if name)
    return lines
