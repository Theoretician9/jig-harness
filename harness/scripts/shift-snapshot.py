#!/usr/bin/env python3
"""Механический слепок состояния смены, снятый кодом, без хода модели.

Зовёт сторож сессий, когда смена упёрлась в лимит аккаунта и передачу написать
не может. Слепок — файл $PROJECT_DIR/docs/handover/SNAPSHOT-<дата>-<ЧЧММСС>.md
с семью полями; его путь — единственная строка stdout. Не снят — код 1 и
причина одной строкой в stderr (stdout пуст).

Поля 4 и 6 проходят общую маску секретов до обрезки. Слепок только перечисляет: пути, имена, первые строки. Содержимое файлов проекта,
каталог секретов и окружение не читаются (кроме одного ключа — предела обхода worktree WORKTREE_SCAN_SEC) — слепок идёт в журнал и в чат преемнику.

    python3 shift-snapshot.py --reason <текст> --sid <sid> --role <роль>
                              --tmux <имя> --transcripts <каталог транскриптов>
"""
import argparse
import json
import os
import re
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

import yaml

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE / "lib"))
from config import конфиг  # noqa: E402
from events import mask_secrets  # noqa: E402

NONE = "нет"
TAIL_TEXTS = 3
TAIL_CHARS = 600
GIT_BUSY_TRIES = 3
INBOX_CHARS = 200
SUBPROCESS_SEC = 30
WORKTREE_SCAN_SEC = float(os.environ.get("WORKTREE_SCAN_SEC") or 5)
WORKTREE_FILES = 10
HEADINGS = ("Шапка", "Git", "Работа", "Канал", "Помощники", "Хвост смены", "Ссылки")


def section(title, body):
    # Пустое поле — пустой список: «нет» подставляет только эта функция, иначе
    # преемник не отличил бы «данных нет» от «поле забыли».
    return f"## {title}\n" + ("\n".join(body) if body else NONE) + "\n"


def git(root, *args):
    """Вывод git или None, если репозиторий занят (index.lock не ушёл за все попытки).

    quotePath выключен: русские имена файлов должны читаться, а не быть восьмеричными байтами."""
    for attempt in range(GIT_BUSY_TRIES):
        if not (root / ".git" / "index.lock").exists():
            done = subprocess.run(["git", "-c", "core.quotePath=false", "--no-optional-locks", "-C", str(root), *args],
                                  capture_output=True, text=True, timeout=SUBPROCESS_SEC)
            return done.stdout if done.returncode == 0 else ""
        if attempt < GIT_BUSY_TRIES - 1:
            time.sleep(1)
    return None


def status_paths(root):
    out = git(root, "status", "--porcelain")
    return [line[3:] for line in (out or "").splitlines() if line.strip()]


def dirty_worktrees(root):
    """Грязные worktree в пределах WORKTREE_SCAN_SEC: на сотнях деревьев обход иначе съедает бюджет перехода."""
    out = git(root, "worktree", "list", "--porcelain") or ""
    paths = [line[len("worktree "):] for line in out.splitlines() if line.startswith("worktree ")][1:]
    deadline = time.monotonic() + WORKTREE_SCAN_SEC
    found, checked = [], 0
    for path in paths:
        if time.monotonic() >= deadline:
            break
        checked += 1
        files = status_paths(Path(path))
        if files:
            more = f", …ещё {len(files) - WORKTREE_FILES}" if len(files) > WORKTREE_FILES else ""
            found.append(f"- worktree {path}: " + ", ".join(files[:WORKTREE_FILES]) + more)
    if checked < len(paths):
        found.append(f"worktree: проверено {checked} из {len(paths)} за {WORKTREE_SCAN_SEC:g} с, остальные не смотрел")
    return found


def git_field(root):
    head = git(root, "log", "-1", "--format=%h %s")
    branch = git(root, "rev-parse", "--abbrev-ref", "HEAD")
    commit_time = git(root, "log", "-1", "--format=%ct")
    if None in (head, branch, commit_time):
        return [f"git: занят, повторено {GIT_BUSY_TRIES} раза"], None
    lines = [f"ветка: {branch.strip() or NONE}", f"HEAD: {head.strip() or NONE}"]
    lines += [f"- {path}" for path in status_paths(root)]
    lines += dirty_worktrees(root)
    commit_time = commit_time.strip()
    return lines, int(commit_time) if commit_time.isdigit() else None


def work_field(root):
    """Карточки dev-map.yaml со status: wip."""
    try:
        data = yaml.safe_load((root / "dev-map.yaml").read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError):
        return []
    cards = []

    def walk(node):
        if isinstance(node, dict):
            if "id" in node and node.get("status") == "wip":
                cards.append(f"- {node['id']} — {' '.join(str(node.get('title') or '').split())}")
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for value in node:
                walk(value)

    walk(data)
    return cards


def inbox_field(log_dir):
    inbox = Path(log_dir) / "inbox"
    if not inbox.is_dir():
        return []
    lines = []
    for item in sorted(inbox.iterdir()):
        if item.is_file():
            text = item.read_text(encoding="utf-8", errors="replace")
            lines.append(f"- {item.name}: " + mask_secrets(" ".join(text.split()))[:INBOX_CHARS])
    return lines


def run_neighbor(script, *args):
    done = subprocess.run([sys.executable, str(HERE / script), *args],
                          capture_output=True, text=True, timeout=SUBPROCESS_SEC)
    return done.returncode, done.stdout


def shift_transcript(transcripts):
    code, out = run_neighbor("stall-in-log.py", "--shift-path", transcripts)
    path = out.strip()
    return path if code == 0 and path else None


def helper_in_limit(transcript, agent_id):
    folder = transcript[:-len(".jsonl")] + "/subagents"
    code, _ = run_neighbor("limit-in-log.py", "--стоит-в-лимите", f"{folder}/agent-{agent_id}.jsonl")
    return "да" if code == 0 else "нет"


def helpers_field(transcript):
    if transcript is None:
        return []
    code, out = run_neighbor("stall-in-log.py", "--работа", transcript)
    lines = [f"транскрипт: {transcript}"]
    for row in (out.splitlines() if code == 0 else []):
        parts = row.split("\t", 4)
        if parts[0] in ("помощник", "зависший") and len(parts) == 5:
            lines.append(f"- {parts[0]} {parts[1]} — {parts[4]} — в лимите: {helper_in_limit(transcript, parts[1])}")
    return lines


def assistant_texts(transcript):
    texts = []
    with open(transcript, encoding="utf-8", errors="replace") as handle:
        for line in handle:
            try:
                record = json.loads(line)
            except ValueError:
                continue
            content = (record.get("message") or {}).get("content")
            if record.get("type") == "assistant" and isinstance(content, list):
                texts += [b["text"] for b in content
                          if isinstance(b, dict) and b.get("type") == "text" and isinstance(b.get("text"), str)]
    return texts


def tail_field(transcript):
    if transcript is None:
        return []
    lines = []
    for text in assistant_texts(transcript)[-TAIL_TEXTS:]:
        # Цитата построчно: строка текста с «## » не должна стать заголовком поля.
        lines += ["> " + row for row in mask_secrets(text)[:TAIL_CHARS].splitlines()]
        lines.append("")
    return lines[:-1]


def stamp(path):
    return datetime.fromtimestamp(path.stat().st_mtime).astimezone().isoformat()


def links_field(root, commit_time):
    lines = []
    state = root / "STATE.md"
    lines.append(f"STATE.md — правлен {stamp(state)}" if state.is_file() else "STATE.md: нет")
    handoffs = sorted((root / "docs" / "handover").glob("SESSION-HANDOFF-*.md"), key=lambda p: p.stat().st_mtime) \
        if (root / "docs" / "handover").is_dir() else []
    if handoffs:
        fresh = handoffs[-1]
        note = " — старше последнего коммита" if commit_time and fresh.stat().st_mtime < commit_time else ""
        lines.append(f"docs/handover/{fresh.name} — правлена {stamp(fresh)}{note}")
    else:
        lines.append("docs/handover/SESSION-HANDOFF-*.md: нет")
    return lines


def build(args, root, log_dir):
    git_lines, commit_time = git_field(root)
    transcript = shift_transcript(args.transcripts) if args.transcripts else None
    header = [f"время: {datetime.now().astimezone().isoformat()}",
              f"причина: {args.reason or NONE}", f"sid: {args.sid or NONE}",
              f"роль: {args.role or NONE}", f"tmux: {args.tmux or NONE}"]
    bodies = [header, git_lines, work_field(root), inbox_field(log_dir),
              helpers_field(transcript), tail_field(transcript), links_field(root, commit_time)]
    head = "# Слепок состояния смены (механический, без хода модели)\n"
    return head + "\n" + "\n".join(section(f"{n}. {t}", b) for n, (t, b) in enumerate(zip(HEADINGS, bodies), 1))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("reason", "sid", "role", "tmux", "transcripts"):
        parser.add_argument(f"--{name}", default="")
    args = parser.parse_args()
    values = конфиг()
    root, log_dir = Path(values["PROJECT_DIR"]), values["LOG_DIR"]
    try:
        text = build(args, root, log_dir)
        target_dir = root / "docs" / "handover"
        target_dir.mkdir(parents=True, exist_ok=True)
        target = target_dir / f"SNAPSHOT-{datetime.now():%Y-%m-%d-%H%M%S}.md"
        target.write_text(text, encoding="utf-8")
    except (OSError, subprocess.SubprocessError) as trouble:
        print(f"слепок не записан: {' '.join(str(trouble).split())}", file=sys.stderr)
        return 1
    print(target)
    return 0


if __name__ == "__main__":
    sys.exit(main())
