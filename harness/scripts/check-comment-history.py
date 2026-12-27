#!/usr/bin/env python3
"""Гейт коммита: новая история в комментариях кода не ложится.

История — дата, номер задачи или сообщения, «было N, стало M»; её место — сообщение коммита.
Судятся только добавленные строки файлов кода (CODE_NAME_EXTS); docstring — тоже комментарий.

    check-comment-history.py     индекс против HEAD; код 1 — есть новая история
"""
import importlib.util
import os
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE / "lib"))
from stand import git, git_run  # noqa: E402

MAP = "dev-map.yaml"
# Версия Ubuntu 24.04 неотличима от даты, поэтому программы названы поимённо.
PROGRAMS = ("Alpine|Android|Bash|Caddy|Chrome|Claude Code|Compose|containerd|curl|Debian|Docker|Fedora|Firefox|git|iOS|"
            "Java|Kotlin|Linux|macOS|MySQL|Next\\.js|nginx|Node(?:\\.js)?|npm|OpenSSH|OpenSSL|PHP|pg_dump|Playwright|"
            "Postgres|PostgreSQL|psql|Python|React|Redis|rsync|Ruby|SQLite|systemd|tmux|TypeScript|Ubuntu")
NUMBER = r"v?(?!\d\d\.\d\d\.20\d\d)\d+(?:\.\d+)*\b"
VERSION = rf"\b(?:{PROGRAMS})\b[\s(]*(?:верси[яиюей]+|version|[<>=]+)?\s*{NUMBER}(?:\s(?:и|или|and|or)\s{NUMBER})*"
DAY_IN_COMMAND = r"--[\w-]+[= ]20\d\d-\d\d-\d\d\b"
LAWFUL = re.compile(f"{VERSION}|{DAY_IN_COMMAND}", re.I)

DAY, MONTH = r"(?:0[1-9]|[12]\d|3[01])", r"(?:0[1-9]|1[0-2])"
UNIT = r"\s*(?:(?:сек|мс|мин|ч|[КМГ]Б|[KMG]B|%)(?!\w)|с(?=\s*(?:[,.;:)]|$)))"
HISTORY = (rf"(?<![\w./-])20\d\d-{MONTH}-{DAY}(?![\w/]|-\w|\.\w)",          # имя файла с датой — не история
           rf"(?<![\w.,:/-]){DAY}\.{MONTH}(?:\.(?:20)?\d\d)?(?![\w/%]|[.,]\d|-\w|{UNIT})",
           r"inbox:\d{6,}(?:\.\d+)?",
           r"\b(?:был[оаи]?|раньше|прежде)\b.{0,30}?\d.{0,60}?\b(?:стал[оаи]?|теперь|сейчас)\s\D{0,30}?\d+")

STRING = r"\"(?:\\.|[^\"\\\n])*\"|'(?:\\.|[^'\\\n])*'"
DOCSTRING = r'"""(?:\\.|[^\\])*?"""' + r"|'''(?:\\.|[^\\])*?'''"
PYTHON = re.compile(rf"(?P<note>\#[^\n]*)|(?P<long>{DOCSTRING})|{STRING}", re.S)
SQL = re.compile(r"'(?:''|[^'])*'|(?P<note>--[^\n]*|/\*.*?\*/)", re.S)
C_LIKE = re.compile(rf"{STRING}|`(?:\\.|[^`\\])*`|(?P<note>(?<!:)//[^\n]*|/\*.*?\*/)", re.S)


# ── Комментарии файла: (место, текст) ───────────────────────────────────────

def python_notes(text):
    """Docstring — длинная строка с начала строчки, перед которой двоеточие или вовсе нет кода."""
    code, end = "", 0
    for found in PYTHON.finditer(text):
        code += text[end:found.start()]
        end = found.end()
        before = code.rstrip(" \trbuRBU")
        opens = not before.strip() or (before.endswith("\n") and before.rstrip().endswith(":"))
        if found["note"] or (found["long"] and opens):
            yield found.start(), found[0]
        if not found["note"]:
            code = "строка"


def shell_notes(text):
    start = 0
    for line in text.splitlines(keepends=True):
        for found in re.finditer(r"(?<![^\s;(])#", line):
            before = line[:found.start()]
            if before.count('"') % 2 == 0 and before.count("'") % 2 == 0:
                yield start + found.start(), line[found.start():]
                break
        start += len(line)


def notes(path, text):
    if path.endswith(".py"):
        return python_notes(text)
    if path.endswith(".sh"):
        return shell_notes(text)
    grammar = SQL if path.endswith(".sql") else C_LIKE
    return ((found.start(), found["note"]) for found in grammar.finditer(text) if found["note"])


# ── Коммит ──────────────────────────────────────────────────────────────────

def code_extensions():
    spec = importlib.util.spec_from_file_location("check_file_names", HERE / "check-file-names.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.расширения_кода()


def changed_lines(extensions):
    """({файл: {номер: строка}} добавленных, [снятые строки])."""
    diff = git(None, "-c", "core.quotepath=false", "diff", "--cached", "-U0", "-M", "--no-color", "--no-ext-diff",
               "--src-prefix=a/", "--dst-prefix=b/", "HEAD", "--", *(f"*{one}" for one in extensions), ":!.tasks/",
               strip=False, errors="replace")
    added, removed, path, number, inside = {}, [], "", 0, False
    for line in diff.split("\n"):
        if line.startswith("diff --git "):
            inside = False
        elif line.startswith("@@"):
            number, inside = int(re.search(r"\+(\d+)", line)[1]), True
        elif not inside:
            if line.startswith("+++ "):
                path = line[6:].rstrip("\t")
        elif line.startswith("-"):
            removed.append(line[1:].strip())
        elif line.startswith("+"):
            added.setdefault(path, {})[number] = line[1:]
            number += 1
    return added, removed


def patterns():
    """Приставки номеров задач у каждой копии свои — их называет её карта."""
    path = Path(MAP)
    text = path.read_text(encoding="utf-8", errors="replace") if path.is_file() else ""
    prefixes = "|".join(sorted({"hr", *re.findall(r"- id: ([a-z][a-z0-9]*)\.", text)}))
    task = rf"(?<![\w./-])(?:{prefixes})\.[a-z0-9]+(?:-[a-z0-9]+)+(?![\w-]|\.\w)"
    return re.compile("|".join((*HISTORY, task)), re.I)


def generated(path):
    fields = git(None, "check-attr", "--cached", "-z", "linguist-generated", "linguist-vendored", "--", path).split("\0")
    return any(value in ("set", "true") for value in fields[2::3])


def was_here(path, line):
    """Строка уже была в истории файла: это возврат коммита. В дереве очереди иначе его не узнать."""
    return bool(git(None, "log", "-1", "--format=%h", f"-S{line.strip()}", "HEAD", "--", path))


def new_history(added, removed, history):
    """[(файл, строка, находка)]; комментарий, снятый в этом же коммите в другом месте, — переезд, а не новое."""
    for path, lines in added.items():
        suspects = {number for number, line in lines.items() if history.search(LAWFUL.sub("", line))}
        if not suspects or generated(path):
            continue
        text = git(None, "show", f":{path}", strip=False, errors="replace")
        for start, note in notes(path, text):
            first = text.count("\n", 0, start) + 1
            for number, line in enumerate(note.split("\n"), first):
                found = history.search(LAWFUL.sub("", line)) if number in suspects else None
                if not found:
                    continue
                moved = next((old for old in removed if old.endswith(line.strip())), None)
                if moved is not None:
                    removed.remove(moved)
                elif not was_here(path, line):
                    yield path, number, found[0].strip()


def main():
    git_dir = Path(git(None, "rev-parse", "--git-dir"))
    if git_run(None, "rev-parse", "-q", "--verify", "HEAD", check=False).returncode \
            or (git_dir / "MERGE_HEAD").exists():
        print("[история в комментариях] первый коммит и слияние не судятся")
        return 0
    os.chdir(git(None, "rev-parse", "--show-toplevel"))
    added, removed = changed_lines(code_extensions())
    found = list(new_history(added, removed, patterns())) if added else []
    if not found:
        print(f"[история в комментариях] чисто: файлов кода {len(added)}")
        return 0
    print("[история в комментариях] комментарий говорит, почему код такой сейчас; история правки в нём устаревает молча:")
    for path, number, text in found:
        print(f"    {path}:{number}: «{text}»")
    print("  Куда деть: дату, номер задачи и «было — стало» — в сообщение коммита, в комментарии оставь причину.\n"
          "  Законно: версия рядом с именем программы (Ubuntu 24.04, Docker версии 20.10; список — PROGRAMS\n"
          "  в scripts/check-comment-history.py), дата в команде (--день 2026-12-26), имя файла с датой, вид даты ГГГГ-ММ-ДД.")
    return 1


if __name__ == "__main__":
    sys.exit(main())
