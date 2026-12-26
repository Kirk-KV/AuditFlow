"""VS Code integration. Upgrade only project support files, never audit documents."""

import hashlib
import json
from datetime import datetime
from pathlib import Path

from auditflow.errors import AuditFlowDataError
from auditflow.localization import read_project_language
from auditflow.template_utils import read_template

VERSION = 1
STATE = ".vscode/auditflow.json"
SNIPPETS = ".vscode/auditflow.code-snippets"
TASKS = ".vscode/tasks.json"
LABELS = {
    "menu": ("Open AuditFlow", "Открыть панель управления"),
    "current": ("Actions for current file", "Действия с текущим файлом"),
    "status": ("What’s next?", "Что делать дальше?"),
    "preview changes": ("Preview changes", "Посмотреть изменения"),
    "refresh": ("Update existing documents", "Обновить существующие документы"),
    "preview current document": ("Preview current document", "Посмотреть текущий документ"),
    "preview overview": ("Preview audit overview", "Открыть обзор проверки"),
    "overview": ("Build audit overview", "Сформировать обзор проверки"),
    "create planning": ("Planning · Prepare documents", "Планирование · Подготовить документы"),
    "create audit-program": ("Planning · Build program", "Планирование · Сформировать программу"),
    "create workpapers": ("Fieldwork · Create workpapers", "Проверка · Создать рабочие бумаги"),
    "questions": ("Fieldwork · Open questions", "Проверка · Открытые вопросы"),
    "check evidence": ("Fieldwork · Check evidence", "Проверка · Сверить доказательства"),
    "evidence impact": ("Fieldwork · Trace changes", "Проверка · Оценить влияние изменений"),
    "create observations": ("Report · Create observations", "Отчёт · Создать наблюдения"),
    "create report": ("Report · Prepare draft", "Отчёт · Подготовить проект"),
    "check report": ("Report · Check readiness", "Отчёт · Проверить готовность"),
    "export excel": ("Report · Export to Excel", "Отчёт · Выгрузить в Excel"),
    "review": ("Review · Inspect risk coverage", "Ревью · Проверить покрытие рисков"),
    "request": ("Close · Prepare feedback requests", "Завершение · Запросить обратную связь"),
    "summary": ("Close · Summarize feedback", "Завершение · Собрать обратную связь"),
    "create archive": ("Close · Prepare archive", "Завершение · Подготовить архив"),
    "timeline": ("Tools · Update timeline", "Сервис · Обновить календарь"),
    "validate": ("Tools · Show project problems", "Сервис · Найти ошибки в проекте"),
    "doctor": ("Tools · Check environment", "Сервис · Проверить окружение"),
    "upgrade": ("Tools · Update VS Code tools", "Сервис · Обновить инструменты VS Code"),
}


def dump(obj):
    return json.dumps(obj, ensure_ascii=False, indent=2) + "\n"


def tasks(language):
    template = json.loads(read_template(TASKS))
    base = {item["label"].removeprefix("AuditFlow: "): item for item in template["tasks"]}
    args = {
        "menu": ["menu"],
        "current": ["menu", "-p", "${workspaceFolder}", "--file", "${file}"],
        "request": ["feedback", "request"],
        "summary": ["feedback", "summary"],
        "timeline": ["timeline", "refresh"],
        "upgrade": ["upgrade"],
    }
    names = {
        key: f"AuditFlow {i:02} · {labels[language == 'ru']}"
        for i, (key, labels) in enumerate(LABELS.items())
    }
    result = []
    for key, name in names.items():
        item = base.get(key) or dict(
            type="process", command="auditflow", args=args[key], problemMatcher=[]
        )
        item["label"] = name
        if key == "menu":
            item["group"] = {"kind": "build", "isDefault": True}
        if key in ("current", "menu", "upgrade"):
            item["presentation"] = {"focus": True, "panel": "dedicated", "reveal": "always"}
        if key == "preview overview":
            item["dependsOn"] = names["overview"]
        result.append(item)
    return {"version": "2.0.0", "tasks": result}


def digest(text):
    return hashlib.sha256(text.replace("\r\n", "\n").encode()).hexdigest()


def starter_files(language):
    files = {TASKS: dump(tasks(language)), SNIPPETS: read_template(".vscode/snippets.json")}
    for name in ("settings", "extensions"):
        rel = f".vscode/{name}.json"
        files[rel] = read_template(rel)
    schemas = Path(__file__).resolve().parents[1] / "schemas"
    for name in ("initial", "planning", "audit_program", "observations", "open_items"):
        rel = f".vscode/schemas/{name}.schema.json"
        if name == "initial":
            sources = [
                json.loads((schemas / f"{part}.schema.json").read_text(encoding="utf-8"))
                for part in ("audit", "risks")
            ]
            files[rel] = dump({"allOf": sources})
        else:
            files[rel] = (schemas / Path(rel).name).read_text(encoding="utf-8")
    files[STATE] = dump({"version": VERSION, "managed": {k: digest(v) for k, v in files.items()}})
    return files


def _insert(text, start, extra, populated):
    """Prepend members so existing JSONC comments, trailing commas and formatting survive."""
    body = dump(extra).strip()[1:-1]
    return text[: start + 1] + body + ("," if populated else "") + text[start + 1 :]


def extend_json(text, rel, fresh):
    import json5
    import re

    current = json5.loads(text, allow_duplicate_keys=False)
    if not isinstance(current, dict):
        raise AuditFlowDataError(f"Expected a JSON object in {rel}")
    if rel == SNIPPETS:
        extra = {k: v for k, v in fresh.items() if k not in current}
        prop = None
    elif rel == TASKS:
        prop = "tasks"
        existing = current.get(prop, [])
        labels = {row.get("label") for row in existing}
        extra = [row for row in fresh[prop] if row["label"] not in labels]
        if any(
            isinstance(row.get("group"), dict)
            and row["group"].get("kind") == "build"
            and row["group"].get("isDefault")
            for row in existing
        ):
            for row in extra:
                row.pop("group", None)
    elif rel.endswith("extensions.json"):
        prop = "recommendations"
        extra = [k for k in fresh[prop] if k not in current.get(prop, [])]
    elif rel.endswith("settings.json"):
        prop = "yaml.schemas"
        extra = {k: v for k, v in fresh[prop].items() if k not in current.get(prop, {})}
    else:
        return text  # Preserve custom schemas.
    if not extra:
        return text
    expected = current.copy()
    if not prop or prop not in current:
        members = {prop: extra} if prop else extra
        expected.update(members)
        updated = _insert(text, text.index("{"), members, bool(current))
    else:
        old = current[prop]
        expected[prop] = {**extra, **old} if isinstance(extra, dict) else extra + old
        match = re.search(r'"' + re.escape(prop) + r'"\s*:\s*[\[{]', text)
        if not match:
            raise AuditFlowDataError(f"Check {prop} in {rel}")
        updated = _insert(text, match.end() - 1, extra, bool(old))
    if json5.loads(updated, allow_duplicate_keys=False) != expected:
        raise AuditFlowDataError(f"Cannot safely merge {rel}")
    return updated


def upgrade(root: Path, *, dry_run=False, confirm=None) -> list[str]:
    from auditflow.commands.refresh import plan_changes

    templates = starter_files(read_project_language(root))
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    inputs = (
        *templates,
        "00_admin/open_items.yml",
        "00_admin/settings.yml",
        ".vscode/.auditflow-backups/.gitignore",
    )

    def prepare(stage):
        state = stage / STATE
        prior = json.loads(state.read_text(encoding="utf-8")) if state.exists() else {}
        if not isinstance(prior, dict) or prior.get("version", 0) > VERSION:
            raise AuditFlowDataError(f"Check {STATE} or upgrade AuditFlow first")
        managed = {}
        for rel, content in templates.items():
            path = stage / rel
            old = path.read_text(encoding="utf-8-sig") if path.exists() else None
            if rel == STATE:
                content = dump({"version": VERSION, "managed": managed})
            elif old is None or old == content or digest(old) == prior.get("managed", {}).get(rel):
                managed[rel] = digest(content)
            elif rel == TASKS and json.loads(read_template(TASKS)) == _legacy_tasks(old):
                managed[rel] = digest(content)
            else:
                content = extend_json(old, rel, json.loads(content))
            if content == old:
                continue
            if old is not None:
                backups = stage / ".vscode/.auditflow-backups"
                backups.mkdir(parents=True, exist_ok=True)
                if not (backups / ".gitignore").exists():
                    (backups / ".gitignore").write_text("*\n", encoding="utf-8")
                backup = (
                    stage / ".vscode/.auditflow-backups" / stamp / Path(rel).relative_to(".vscode")
                )
                backup.parent.mkdir(parents=True, exist_ok=True)
                backup.write_bytes(path.read_bytes())
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content, encoding="utf-8")
        register = stage / "00_admin/open_items.yml"
        if not register.exists():
            register.parent.mkdir(parents=True, exist_ok=True)
            register.write_text(read_template("open_items.yml"), encoding="utf-8")

    try:
        return plan_changes(root, prepare, apply=not dry_run, confirm=confirm, inputs=inputs)
    except (ValueError, KeyError, TypeError, AttributeError, OSError) as exc:
        raise AuditFlowDataError(f"Cannot update VS Code files: {exc}") from exc


def _legacy_tasks(text):
    try:
        return json.loads(text)
    except ValueError:
        return None
