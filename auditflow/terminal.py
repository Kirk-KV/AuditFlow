"""Small terminal controls with a numbered fallback for pipes and basic terminals."""

import os
import sys
import re
import shutil
import subprocess
from pathlib import Path

import typer

from auditflow.errors import AuditFlowDataError


class Back(Exception):
    """Cancel the current selection or form."""


class Quit(Exception):
    """Leave the menu."""


def plain(value):
    return re.sub(r"[\x00-\x1f\x7f-\x9f]", " ", str(value))


class Terminal:
    def __init__(self, language):
        self.ru = language == "ru"
        self.interactive = (
            sys.stdin.isatty() and sys.stdout.isatty() and os.getenv("TERM") != "dumb"
        )

    def tr(self, en, ru):
        return ru if self.ru else en

    def bindings(self, menu=False):
        from prompt_toolkit.key_binding import KeyBindings

        keys = KeyBindings()

        @keys.add("escape")
        def cancel(event):
            event.app.exit(exception=Back())

        if menu:

            @keys.add("й", eager=True)
            @keys.add("q", eager=True)
            @keys.add("c-d", eager=True)
            def quit_menu(event):
                event.app.exit(exception=Quit())

        return keys

    def choose(self, title, options):
        options = [(key, plain(value)) for key, value in options]
        if not options:
            typer.echo(self.tr("Nothing here yet.", "Пока нет записей."))
            raise Back()
        if self.interactive:
            from prompt_toolkit.shortcuts import choice
            from prompt_toolkit.styles import Style

            return choice(
                title,
                options=options,
                key_bindings=self.bindings(True),
                style=Style.from_dict(
                    {"selected-option": "bold ansicyan", "number": "ansibrightblack"}
                ),
                bottom_toolbar=self.tr(
                    " ↑↓ Choose   Enter Select   Esc Back   Q Quit",
                    " ↑↓ Выбор   Enter Открыть   Esc Назад   Q Выход",
                ),
            )
        typer.echo(title)
        for i, (_, label) in enumerate(options, 1):
            typer.echo(f"  {i}. {label}")
        while True:
            value = input(
                self.tr("Number · 0 Back · Q Quit > ", "Номер · 0 Назад · Q Выход > ")
            ).strip()
            if value.lower() in ("q", "й"):
                raise Quit()
            if value in ("0", "", "\x1b"):
                raise Back()
            if value.isdecimal() and 1 <= int(value) <= len(options):
                return options[int(value) - 1][0]

    def ask(self, en, ru, *, optional=False, default=""):
        label = self.tr(en, ru)
        if optional:
            label += self.tr(" (optional)", " (необязательно)")
        while True:
            if self.interactive:
                from prompt_toolkit import prompt

                value = prompt(label + " › ", default=default, key_bindings=self.bindings()).strip()
            else:
                value = (
                    input(label + (f" [{default}]" if default else "") + " > ").strip() or default
                )
            if value in ("/cancel", "\x1b"):
                raise Back()
            if value or optional:
                return value

    def confirm(self, title):
        if not self.choose(
            title, [(False, self.tr("Cancel", "Отмена")), (True, self.tr("Apply", "Применить"))]
        ):
            raise Back()
        return True

    def changes(self, files, notes=()):
        for value in dict.fromkeys(notes):
            typer.echo("  " + plain(value))
        for value in files:
            operation, _, path = value.partition(" ")
            marker = {"CREATE": "+", "UPDATE": "~", "DELETE": "−"}.get(operation, operation)
            typer.echo(f"  {marker} {plain(path)}")
        return self.confirm(self.tr("Save these changes?", "Сохранить эти изменения?"))

    def open(self, root: Path, rel: str, line=1):
        path = local_file(root, rel)
        typer.echo(f"{path}:{line}")
        editor = shutil.which("code") or shutil.which("code-insiders")
        if not editor:
            typer.echo(self.tr("Open this path in your editor.", "Откройте этот путь в редакторе."))
            return
        # The Windows .cmd shim is a shell. Pass untrusted paths directly to Code.exe.
        if Path(editor).suffix.lower() in (".cmd", ".bat"):
            exe = "Code - Insiders.exe" if "insiders" in editor.lower() else "Code.exe"
            editor = Path(editor).parent.parent / exe
            if not editor.is_file():
                return
        subprocess.Popen([str(editor), "--reuse-window", "--goto", f"{path}:{line}"], cwd=root)


def local_file(root, rel):
    path = root / rel
    if not path.is_file() or path.resolve() != path or not path.resolve().is_relative_to(root):
        raise AuditFlowDataError(f"Check project file: {rel}")
    return path
