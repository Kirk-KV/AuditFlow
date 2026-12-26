"""Interactive front end. Only explicit, allowlisted actions can invoke a command."""

import re
import shutil
import subprocess
from pathlib import Path

import typer

from auditflow.commands.actions import BUNDLES, EVENTS, prepare_bundle, run_action
from auditflow.commands.audit_program import get_control_id, get_description
from auditflow.commands.evidence import EXCLUDED_FILE_NAMES, EXCLUDED_ROOT_FILES
from auditflow.commands.excel import export_excel
from auditflow.commands.forms import INITIAL, attach_link, iso_date, save_form
from auditflow.commands.init_project import EVIDENCE_SUBFOLDERS
from auditflow.commands.library import apply_procedure, catalog
from auditflow.commands.observations import sources
from auditflow.commands.questions import REGISTER, questions
from auditflow.commands.refresh import ARCHIVE, OVERVIEW, PLAN, PROGRAM, REPORT, refresh_project
from auditflow.commands.review import evidence_links, review
from auditflow.commands.status import get_status, load_yaml
from auditflow.commands.workspace import upgrade
from auditflow.document_tables import mapping_rows
from auditflow.errors import AuditFlowDataError, AuditFlowError
from auditflow.localization import read_project_language
from auditflow.project import find_project_root, resolve_project, AuditFlowProjectNotFound
from auditflow.terminal import Back, Quit, Terminal, local_file, plain

LABELS = {
    "open": ("Open in editor", "Открыть в редакторе"),
    "preview": ("Preview in Quarto", "Посмотреть в Quarto"),
    "documents": ("Documents and related files", "Документы и связи"),
    "planning": ("Prepare planning documents", "Подготовить планирование"),
    "program": ("Create or update audit program", "Сформировать или обновить программу"),
    "papers": ("Create workpapers", "Создать рабочие бумаги"),
    "observations": ("Collect proposals from workpapers", "Собрать наблюдения из рабочих бумаг"),
    "report": ("Prepare draft report", "Подготовить проект отчёта"),
    "archive": ("Prepare archive", "Подготовить архив"),
    "request": (
        "Create feedback requests locally",
        "Подготовить запросы обратной связи без отправки",
    ),
    "summary": ("Build feedback summary", "Сформировать сводку обратной связи"),
    "timeline": ("Update timeline from events", "Обновить календарь по событиям"),
    "risk": ("Add risk", "Добавить риск"),
    "decision": ("Decide on a risk", "Рассмотреть риск"),
    "control": ("Add control", "Добавить контроль"),
    "test": ("Add procedure", "Добавить процедуру"),
    "library": ("Fill a test from the library", "Заполнить процедуру из библиотеки"),
    "action": ("Add action", "Добавить мероприятие"),
    "question": ("Add question", "Добавить вопрос"),
    "questions": ("Questions and requests", "Вопросы и запросы"),
    "resolve": ("Close a question", "Закрыть вопрос"),
    "link": ("Link an evidence file", "Добавить ссылку на доказательство"),
    "related": ("Related documents", "Связанные документы"),
    "refresh": ("Update existing documents", "Обновить существующие документы"),
    "review": ("Review risk coverage", "Проверить покрытие рисков"),
    "check": ("Check stage readiness", "Проверить готовность к этапу"),
    "validate": ("Show project problems", "Показать ошибки проекта"),
    "impact": ("Trace changed evidence", "Оценить влияние изменений доказательств"),
    "evidence": ("Compare evidence with baseline", "Сверить доказательства"),
    "export": ("Export Excel workbook", "Выгрузить Excel"),
    "board": ("Open audit overview", "Открыть обзор проверки"),
    "ai": ("AI assistance · preview first", "Помощь ИИ · сначала предпросмотр"),
    "doctor": ("Check environment", "Проверить окружение"),
    "upgrade": ("Update VS Code tasks and snippets", "Обновить задачи и заготовки VS Code"),
    "batch": ("Prepare several documents", "Подготовить комплект документов"),
    "plan": ("Risks, controls and tests", "Риски, контроли и процедуры"),
    "field": ("Workpapers and evidence", "Рабочие бумаги и доказательства"),
    "finish": ("Observations, report and archive", "Наблюдения, отчёт и архив"),
    "tools": ("Checks and settings", "Проверки и настройки"),
    "list": ("List open questions", "Показать открытые вопросы"),
    "exit": ("Exit", "Выйти"),
    "back": ("Back", "Назад"),
}
GROUPS = {
    "plan": "risk planning decision control test program library",
    "field": "papers link observations evidence impact",
    "finish": "observations action report export request summary archive",
    "questions": "list question resolve",
    "tools": "review check validate board timeline doctor upgrade",
}
PACKS = {
    "fieldwork": (
        "Fieldwork · planning, program, workpapers",
        "К проверке · план, программа, рабочие бумаги",
    ),
    "discussion": ("Discussion · proposals and overview", "К обсуждению · наблюдения и обзор"),
    "report": ("Draft report · observations and report", "К отчёту · наблюдения и проект отчёта"),
    "review": ("Review · refresh and check coverage", "К ревью · обновление и проверка"),
    "archive": ("Archive · update and check", "К архиву · обновление и проверка"),
}
FILES = {
    INITIAL: ("Initial data", "Исходные данные"),
    "00_admin/team.yml": ("Team", "Команда"),
    "00_admin/stakeholders.yml": ("Stakeholders", "Участники"),
    "00_admin/timeline.yml": ("Timeline", "Календарь"),
    PLAN: ("Planning decision", "Решение о планировании"),
    "01_planning/planning_document.qmd": ("Planning document", "Документ планирования"),
    PROGRAM: ("Audit program", "Программа аудита"),
    "03_audit_program/audit_program.qmd": ("Program table", "Таблица программы"),
    REGISTER: ("Questions", "Вопросы"),
    REPORT: ("Report", "Отчёт"),
    "07_reporting/actual_scope.yml": ("Actual scope", "Фактический периметр"),
    ARCHIVE: ("Audit story", "История проверки"),
    OVERVIEW: ("Overview", "Обзор"),
}


def choices(ui, keys):
    return [(key, ui.tr(*LABELS[key])) for key in keys.split()]


def documents(root, ui):
    result = {rel: ui.tr(*labels) for rel, labels in FILES.items() if (root / rel).is_file()}
    tests = mapping_rows(load_yaml(root / PROGRAM).get("program_rows"))
    descriptions = {
        str(r.get("workpaper_ref")): r.get("test_objective")
        or r.get("control_description")
        or r.get("risk_title")
        for r in tests
    }
    for pattern in (
        "05_workpapers/*.qmd",
        "06_observations/OBS-*.yml",
        "08_feedback/*.qmd",
        "00_admin/*.yml",
        "01_planning/*.yml",
    ):
        for path in sorted(root.glob(pattern)):
            rel = path.relative_to(root).as_posix()
            name = (
                descriptions.get(path.stem)
                if path.suffix == ".qmd"
                else load_yaml(path).get("title")
            )
            result.setdefault(rel, f"{path.stem}  {name or ''}".strip())
    return result


def next_action(status):
    """Use status only as a hint. Never execute strings from the project."""
    action = status["next_command"]
    commands = {"auditflow " + command: key for key, (_, command, _) in EVENTS.items()}
    commands.update(
        {
            "auditflow refresh --dry-run": "refresh",
            "auditflow validate": "validate",
            "auditflow feedback summary": "summary",
            "auditflow questions": "questions",
            "auditflow check --for archive": "check",
        }
    )
    if action in commands:
        return commands[action]
    if action.startswith("05_workpapers/") and action.endswith(".qmd"):
        return action
    return next((rel for rel in FILES if action.endswith(rel)), "documents")


def run_cli(root, *args):
    # Reuse preflights, errors and provider boundaries of the public CLI.
    from auditflow.cli import app

    argv = list(args)
    if args[0] != "doctor":
        argv += ["--project", str(root)]
    return app(args=argv, prog_name="auditflow", standalone_mode=False)


class Menu:
    def __init__(self, root, ui):
        self.root, self.ui = root, ui
        self.tr, self.choose, self.ask = ui.tr, ui.choose, ui.ask

    def select_file(self, prefix=""):
        return self.choose(
            self.tr("Choose a document", "Выберите документ"),
            [
                (rel, label)
                for rel, label in documents(self.root, self.ui).items()
                if rel.startswith(prefix)
            ],
        )

    def date(self, optional=False):
        while True:
            value = self.ask("Due date YYYY-MM-DD", "Срок ДД.ММ.ГГГГ", optional=optional)
            try:
                return iso_date(value)
            except ValueError:
                typer.echo(self.tr("Check the date.", "Проверьте дату."))

    def form(self, key, rel):
        ask = self.ask
        plan = load_yaml(self.root / PLAN)
        included = mapping_rows(plan.get("included_risks"))
        if key == "risk":
            values = dict(title=ask("Risk", "Риск"), rationale=ask("Why it matters", "Обоснование"))
        elif key == "decision":
            known = {r.get("id") for r in included + mapping_rows(plan.get("excluded_risks"))}
            risks = mapping_rows(load_yaml(self.root / INITIAL).get("risks")) + mapping_rows(
                plan.get("pending_risks")
            )
            options = {
                r["id"]: f"{r['id']}  {r['title']}"
                for r in risks
                if r.get("id") and r["id"] not in known and r.get("title")
            }
            rid = self.choose(self.tr("Pending risk", "Риск без решения"), list(options.items()))
            include = self.choose(
                plain(options[rid]),
                [(True, self.tr("Include", "Включить")), (False, self.tr("Exclude", "Исключить"))],
            )
            values = dict(
                risk_id=rid, include=include, rationale=ask("Reason", "Обоснование решения")
            )
        elif key in ("control", "test"):
            if not any(r.get("id") for r in included):
                raise AuditFlowDataError(
                    self.tr(
                        "Include a risk in planning first.",
                        "Сначала включите риск в план проверки.",
                    )
                )
            rid = self.choose(
                self.tr("Risk", "Риск"),
                [(r["id"], f"{r['id']}  {r.get('title', '')}") for r in included if r.get("id")],
            )
            if key == "control":
                values = dict(
                    risk_id=rid,
                    description=ask("Control", "Описание контроля"),
                    owner=ask("Owner", "Владелец", optional=True),
                )
            else:
                controls = [
                    (get_control_id(r), f"{get_control_id(r)}  {get_description(r)}")
                    for r in mapping_rows(plan.get("controls"))
                    if (r.get("risk_id") or r.get("risk")) == rid and get_control_id(r)
                ]
                cid = self.choose(
                    self.tr("Control", "Контроль"),
                    controls + [("", self.tr("No control", "Без контроля"))],
                )
                values = dict(
                    risk_id=rid,
                    control_id=cid or None,
                    objective=ask("Objective", "Цель процедуры"),
                )
        elif key == "question":
            values = dict(
                question=ask("Question", "Вопрос"),
                related_to=Path(rel).stem
                if rel
                else ask("Related ID", "Связанный документ или риск", optional=True),
                requested_from=ask("Already requested from", "У кого уже запросили", optional=True),
                due_date=self.date(True),
            )
        elif key == "resolve":
            qid = self.choose(
                self.tr("Question", "Вопрос"),
                [(r["id"], f"{r['id']}  {r['question']}") for r in questions(self.root)],
            )
            values = dict(id=qid, resolution=ask("Resolution", "Ответ"))
        else:
            obs = (
                rel
                if rel and rel.startswith("06_observations/")
                else self.select_file("06_observations/")
            )
            values = dict(
                observation=Path(obs).stem,
                action=ask("Action", "Мероприятие"),
                responsible_name=ask("Responsible person", "Ответственный"),
                due_date=self.date(),
            )
        if key == "decision":
            typer.echo(
                self.tr("Include", "Включить") if include else self.tr("Exclude", "Исключить")
            )
        typer.echo(" · ".join(plain(v) for v in values.values() if v and not isinstance(v, bool)))
        return save_form(self.root, key, values, self.ui.changes)

    def attach(self, rel):
        if not rel or not rel.startswith("05_workpapers/"):
            rel = self.select_file("05_workpapers/")
        folder = self.root / "04_evidence"
        files = [
            (p, p.relative_to(folder).as_posix())
            for p in sorted(folder.rglob("*"))
            if p.is_file()
            and p.resolve() == p
            and p.name not in EXCLUDED_FILE_NAMES
            and p.relative_to(folder).as_posix() not in EXCLUDED_ROOT_FILES
        ]
        files.append(
            ("copy", self.tr("Copy a file into the audit…", "Скопировать файл в проверку…"))
        )
        evidence = self.choose(self.tr("Evidence", "Доказательство"), files)
        category = None
        if evidence == "copy":
            evidence = Path(self.ask("File path", "Путь к файлу").strip('"')).expanduser()
            folders = self.tr(
                [
                    "Regulations",
                    "Raw data",
                    "Correspondence",
                    "Reference materials",
                    "Screenshots",
                    "Generated files",
                ],
                [
                    "Регламенты",
                    "Исходные данные",
                    "Переписка",
                    "Справочные материалы",
                    "Снимки экрана",
                    "Результаты анализа",
                ],
            )
            category = self.choose(
                self.tr("Save a copy in", "Куда сохранить копию"),
                list(zip(EVIDENCE_SUBFOLDERS, folders, strict=True)),
            )
        label = self.ask("Link text", "Текст ссылки", default=evidence.name)
        return attach_link(
            self.root, Path(rel).stem, evidence, label, self.ui.changes, copy_to=category
        )

    def related(self, rel):
        root = self.root
        files = documents(root, self.ui)
        options = {}

        def add(path, line=1):
            if path != rel and path in files:
                options[(path, line)] = files[path]

        if rel.startswith("06_observations/"):
            for ref in sources(load_yaml(root / rel)):
                add(f"05_workpapers/{ref}.qmd")
        if rel.startswith("05_workpapers/"):
            for path in files:
                if path.startswith("06_observations/") and Path(rel).stem in sources(
                    load_yaml(root / path)
                ):
                    add(path)
            for path in sorted(evidence_links(root, root / rel)):
                if path.is_file():
                    name = path.relative_to(root).as_posix()
                    options[(name, 1)] = name
        tests = mapping_rows(load_yaml(root / PROGRAM).get("program_rows"))
        if rel.startswith("05_workpapers/"):
            tests = [r for r in tests if r.get("workpaper_ref") == Path(rel).stem]
        if rel.startswith("06_observations/"):
            refs = sources(load_yaml(root / rel))
            tests = [r for r in tests if r.get("workpaper_ref") in refs]
        for test in tests:
            add(f"05_workpapers/{test.get('workpaper_ref')}.qmd")
            for path, field in ((PROGRAM, "test_id"), (PLAN, "risk_id")):
                if path in files and path != rel:
                    value = str(test.get(field) or "")
                    lines = (root / path).read_text(encoding="utf-8").splitlines()
                    index = next(
                        (
                            i
                            for i, line in enumerate(lines, 1)
                            if re.search(
                                r"\b"
                                + ("id" if path == PLAN else field)
                                + r":\s*['\"]?"
                                + re.escape(value)
                                + r"['\"]?\s*$",
                                line,
                            )
                        ),
                        1,
                    )
                    options[(path, index)] = f"{files[path]}  {value}"
        for path in (PLAN, PROGRAM, REPORT):
            if not any(name == path for name, _ in options):
                add(path)
        if rel == REPORT:
            for path in files:
                if path.startswith("06_observations/"):
                    add(path)
        path, line = self.choose(
            self.tr("Related files", "Связанные документы"), list(options.items())
        )
        self.ui.open(root, path, line)

    def context(self, rel):
        path = local_file(self.root, rel)
        keys = "open related question"
        if path.suffix == ".qmd":
            keys += " preview"
        if rel.startswith("05_workpapers/"):
            keys += " link observations ai"
        elif rel.startswith("06_observations/"):
            keys += " action report ai"
        elif rel == PROGRAM:
            keys += " library papers ai"
        elif rel == PLAN:
            keys += " decision control test program"
        elif rel == INITIAL:
            keys += " risk planning"
        elif rel == REGISTER:
            keys += " list resolve"
        elif rel == REPORT:
            keys += " check export"
        keys += " refresh back"
        key = self.choose(path.name, choices(self.ui, keys))
        if key != "back":
            self.run(key, rel)

    def run(self, key, rel=None):
        root, ui, tr = self.root, self.ui, self.tr
        if key in GROUPS:
            item = self.choose(tr(*LABELS[key]), choices(ui, GROUPS[key] + " back"))
            if item != "back":
                self.run(item)
            return
        if key == "documents":
            return self.context(self.select_file())
        if key == "open":
            return ui.open(root, rel)
        if key == "related":
            return self.related(rel)
        if key == "board":
            run_action(root, "overview", ui.changes)
            return self.run("preview", OVERVIEW)
        if key == "preview":
            path = local_file(root, rel)
            if path.suffix != ".qmd" or not shutil.which("quarto"):
                raise AuditFlowDataError(
                    tr("Check Quarto and the QMD path.", "Проверьте Quarto и путь к QMD.")
                )
            ui.confirm(
                tr(
                    "Preview trusted QMD? It may execute code.",
                    "Открыть доверенный QMD? Возможен запуск кода.",
                )
            )
            subprocess.run(["quarto", "preview", str(path)], cwd=root, check=True)
            return
        if key == "review":
            typer.echo("\n".join(review(root)))
            return
        if key == "list":
            run_cli(root, "questions")
            return
        if key == "check":
            target = self.choose(
                tr("Check readiness", "Проверить готовность"),
                [(k, tr(*PACKS[k])) for k in ("fieldwork", "report", "archive")],
            )
            run_cli(root, "check", "--for", target)
            return
        if key in ("impact", "evidence", "doctor", "validate"):
            args = {
                "impact": ["evidence", "impact"],
                "evidence": ["evidence", "status"],
                "doctor": ["doctor"],
                "validate": ["validate", "--strict"],
            }
            run_cli(root, *args[key])
            return
        if key == "export":
            path = root / "07_reporting/audit.xlsx"
            if path.exists():
                ui.confirm(
                    tr(
                        "Replace audit.xlsx including any workbook edits?",
                        "Заменить audit.xlsx вместе с ручными правками в Excel?",
                    )
                )
                typer.echo(export_excel(root, overwrite=True))
            else:
                typer.echo(export_excel(root))
            return
        if key == "ai":
            args = ["ai", "review-audit-program"]
            if rel.startswith("05_workpapers/"):
                args = ["ai", "draft-observation", Path(rel).stem]
            elif rel.startswith("06_observations/"):
                args = ["ai", "review-observation", Path(rel).stem]
            if run_cli(root, *args, "--dry-run") in (None, 0):
                ui.confirm(
                    tr(
                        "Send the previewed context to the configured AI provider?",
                        "Передать показанный контекст настроенному провайдеру ИИ?",
                    )
                )
                run_cli(root, *args)
            return
        if key == "library":
            tests = mapping_rows(load_yaml(root / PROGRAM).get("program_rows"))
            tid = self.choose(
                tr("Procedure", "Процедура"),
                [
                    (r["test_id"], f"{r['test_id']}  {r.get('risk_title')}")
                    for r in tests
                    if r.get("test_id")
                ],
            )
            previous = Path("01_planning/previous_audit.yml")
            library = None
            if (root / previous).is_file():
                library = self.choose(
                    tr("Library", "Библиотека"),
                    [
                        ("", tr("Bundled", "Встроенная")),
                        (str(previous), tr("Previous audit", "Предыдущий аудит")),
                    ],
                )
                library = root / library if library else None
            name = self.choose(
                tr("Template", "Шаблон"),
                [
                    (k, f"{k}  {r['test_objective']}")
                    for k, r in catalog(library, read_project_language(root)).items()
                ],
            )
            changes = apply_procedure(root, tid, name, library, False, confirm=ui.changes)
        elif key == "upgrade":
            changes = upgrade(root, confirm=ui.changes)
        elif key == "refresh":
            changes, notes = refresh_project(root, dry_run=False, confirm=ui.changes)
            typer.echo("\n".join(notes))
        elif key == "batch":
            target = self.choose(
                tr(
                    "Prepare drafts without recording dates",
                    "Подготовить документы без фиксации дат",
                ),
                [(k, tr(*PACKS[k])) for k in BUNDLES],
            )
            changes, notes = prepare_bundle(root, target, confirm=ui.changes)
            typer.echo("\n".join(notes))
        elif key == "link":
            changes = self.attach(rel)
        elif key in ("risk", "decision", "control", "test", "question", "resolve", "action"):
            changes = self.form(key, rel)
        else:
            changes = run_action(root, key, ui.changes)
        typer.echo(tr("Saved.", "Сохранено.") if changes else tr("No changes.", "Изменений нет."))

    def home(self):
        ui, tr = self.ui, self.tr
        status = get_status(self.root)
        next_key = next_action(status)
        if next_key == PLAN and any(
            r.get("title") and r.get("id")
            for r in mapping_rows(load_yaml(self.root / PLAN).get("pending_risks"))
        ):
            next_key = "decision"
        label = (
            tr(*LABELS[next_key])
            if next_key in LABELS
            else documents(self.root, ui).get(next_key, next_key)
        )
        title = plain(status["audit_title"])
        trace = status["trace"]
        if trace:
            title += (
                tr("  ·  Conclusions ", "  ·  Выводы ") + f"{sum(r[4] for r in trace)}/{len(trace)}"
            )
        title += tr("  ·  Questions ", "  ·  Вопросы ") + str(len(status["requests"]))
        alerts = status["errors"] + status["issues"]
        overdue = sum(row["overdue"] for row in status["requests"])
        if overdue:
            title += tr("  ·  Overdue ", "  ·  Просрочено ") + str(overdue)
        if alerts:
            title += (
                "\n" + tr("Review", "Проверить") + f" ({len(alerts)})  " + plain(alerts[0])[:105]
            )
        items = [("next", tr("Continue", "Продолжить работу") + "  →  " + label)]
        items += choices(ui, "documents refresh batch plan field questions finish tools exit")
        try:
            key = self.choose(title, items)
        except Back:
            raise Quit() from None
        if key == "exit":
            raise Quit()
        if key == "next":
            if next_key not in LABELS:
                return ui.open(self.root, next_key)
            key = next_key
        self.run(key)


def launch(project=None, file=None):
    try:
        try:
            root = resolve_project(project) if project or not file else find_project_root(file)
        except AuditFlowProjectNotFound:
            if project or file:
                raise
            ui = Terminal("en")
            mode = ui.choose(
                "AuditFlow",
                [("open", "Открыть проект / Open project"), ("new", "Новый аудит / New audit")],
            )
            folder = Path(ui.ask("Папка проекта / Project folder", "")).expanduser().resolve()
            if mode == "new":
                if folder.exists() and (not folder.is_dir() or any(folder.iterdir())):
                    raise AuditFlowDataError("Choose a new or empty project folder")
                lang = ui.choose("Язык / Language", [("ru", "Русский"), ("en", "English")])
                from auditflow.cli import app

                app(args=["init", str(folder), "-l", lang, "--interactive"], standalone_mode=False)
            root = resolve_project(folder)
        ui = Terminal(read_project_language(root))
        menu = Menu(root, ui)
        current = local_file(root, file).relative_to(root).as_posix() if file else None
        while True:
            try:
                if current:
                    menu.context(current)
                    return
                menu.home()
            except Back:
                if current:
                    return
            except (AuditFlowError, OSError, subprocess.CalledProcessError, ValueError) as exc:
                typer.echo(plain(exc), err=True)
                if current:
                    raise typer.Exit(1) from exc
                ui.choose(
                    ui.tr("Action failed", "Действие не выполнено"),
                    [("back", ui.tr("Return to menu", "В меню"))],
                )
    except (Quit, Back, KeyboardInterrupt, EOFError):
        return
