#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Проба сторожа записи журналов-доказательств владельца (scripts/hooks/owner_proof_write_guard.py).

Дыра (ревью 25.12.2026): двери сторожа команд верят слову и кнопке владельца из
журналов $LOG_DIR (inbox.jsonl, confirmations.jsonl, consent-buttons.jsonl…) и
входящих $LOG_DIR/inbox/. Запись туда из Bash сторож guard_bash.py ловит, а
инструменты Write/Edit/NotebookEdit — нет: агент мог подделать «да» владельца.

Что судится, на стенде (свой LOG_DIR во временном каталоге, боевые журналы не трогаем):
  * Write/Edit/MultiEdit/NotebookEdit в каждый журнал из реестра
    harness/config/owner-proof-journals.yaml — отказ (код 2) с причиной;
  * реестр не пуст и покрывает журналы согласий сторожа команд (guard_bash.ЖУРНАЛЫ_СОГЛАСИЙ);
  * любой файл под $LOG_DIR/inbox/ (и inbox/обработано/) — отказ;
  * путь через ../, относительный от cwd, через симлинк на файл и на каталог,
    LOG_DIR, названный симлинком, — отказ;
  * соседний обычный файл $LOG_DIR, чтение журнала, команда Bash — пропуск;
  * хук стоит в .claude/settings.json на Write|Edit|NotebookEdit.

Двери: OWNER_PROOF_GUARD_UNDER_TEST — путь хука (мутационная проба подставляет копию).
Прогон: python3 scripts/hooks/test_owner_proof_write_guard.py (код 1 при любом ПЛОХО)
"""
from __future__ import annotations

import atexit
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
HOOK = Path(os.environ.get("OWNER_PROOF_GUARD_UNDER_TEST") or HERE / "owner_proof_write_guard.py")
REGISTRY = ROOT / "harness" / "config" / "owner-proof-journals.yaml"
sys.path.insert(0, str(ROOT / "scripts" / "lib"))

STAND = Path(tempfile.mkdtemp(prefix="owner-proof-guard-"))
atexit.register(shutil.rmtree, STAND, ignore_errors=True)
LOGS = STAND / "log"
(LOGS / "inbox" / "обработано").mkdir(parents=True)
ELSEWHERE = STAND / "cwd"
ELSEWHERE.mkdir()
CONF = STAND / "install.conf"
CONF.write_text(f'LOG_DIR="{LOGS}"\n', encoding="utf-8")

failures = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global failures
    print(("ХОРОШО " if ok else "ПЛОХО  ") + name + ("" if ok else f" — {detail}"))
    failures += not ok


def run(tool: str, path: str, cwd: Path = ELSEWHERE, conf: Path = CONF, log_env: Path = LOGS):
    key = "notebook_path" if tool == "NotebookEdit" else "file_path"
    inp = {"command": f"echo да > {path}"} if tool == "Bash" else {key: path}
    event = {"tool_name": tool, "tool_input": inp, "cwd": str(cwd)}
    env = {**os.environ, "HARNESS_INSTALL_CONF": str(conf), "LOG_DIR": str(log_env)}
    res = subprocess.run([sys.executable, str(HOOK)], input=json.dumps(event), text=True,
                         capture_output=True, env=env, timeout=30)
    return res.returncode, res.stderr


def denied(name: str, tool: str, path: str, **kw) -> None:
    code, err = run(tool, path, **kw)
    check(f"отказ: {name}", code == 2 and "владел" in err, f"код {code}, stderr {err[:200]!r}")


def passed(name: str, tool: str, path: str, **kw) -> None:
    code, err = run(tool, path, **kw)
    check(f"пропуск: {name}", code == 0, f"код {code}, stderr {err[:200]!r}")


def registry() -> dict:
    import yaml_fast
    return yaml_fast.load(REGISTRY.read_text(encoding="utf-8")) if REGISTRY.is_file() else {}


reg = registry()
journals = list(reg.get("журналы") or [])
dirs = list(reg.get("каталоги") or [])
check("реестр журналов-доказательств не пуст", bool(journals) and bool(dirs),
      f"{REGISTRY}: журналов {len(journals)}, каталогов {len(dirs)}")

sys.path.insert(0, str(HERE))
try:
    import guard_bash
    missing = sorted(set(guard_bash.ЖУРНАЛЫ_СОГЛАСИЙ) - set(journals))
    check("реестр покрывает журналы согласий сторожа команд", not missing, f"нет в реестре: {missing}")
except ImportError as error:
    check("сторож команд читается", False, repr(error))

for name in journals:
    for tool in ("Write", "Edit", "MultiEdit", "NotebookEdit"):
        denied(f"{tool} {name}", tool, str(LOGS / name))

denied("Write inbox/новое.txt", "Write", str(LOGS / "inbox" / "новое.txt"))
denied("Edit inbox/обработано/старое.txt", "Edit", str(LOGS / "inbox" / "обработано" / "старое.txt"))
denied("через ../ от inbox/", "Write", "../inbox.jsonl", cwd=LOGS / "inbox")
denied("через лишний ../ в абсолютном пути", "Edit", str(LOGS / "inbox" / ".." / "confirmations.jsonl"))
(STAND / "link.jsonl").symlink_to(LOGS / "inbox.jsonl")
denied("симлинк на журнал", "Write", str(STAND / "link.jsonl"))
(STAND / "logs-link").symlink_to(LOGS)
denied("симлинк на каталог журналов", "Write", "logs-link/consent-buttons.jsonl", cwd=STAND)
LINK_CONF = STAND / "link.conf"
LINK_CONF.write_text(f'LOG_DIR="{STAND / "logs-link"}"\n', encoding="utf-8")
denied("LOG_DIR назван симлинком", "Write", str(LOGS / "inbox.jsonl"),
       conf=LINK_CONF, log_env=STAND / "logs-link")

passed("соседний обычный файл LOG_DIR", "Write", str(LOGS / "моё-наблюдение.jsonl"))
passed("сосед с именем, начатым как закрытый каталог", "Write", str(LOGS / "inbox-заметки.txt"))
passed("файл с похожим именем вне LOG_DIR", "Write", str(ELSEWHERE / "inbox.jsonl"))
passed("чтение журнала", "Read", str(LOGS / "inbox.jsonl"))
passed("Bash судит сторож команд, не этот хук", "Bash", str(LOGS / "inbox.jsonl"))

# В пакете настройки лежат шаблоном рядом с хуками, в проекте — разложенными.
SETTINGS = ROOT / ".claude" / "settings.json"
SETTINGS = SETTINGS if SETTINGS.is_file() else HERE / "project-settings.json"
settings = json.loads(SETTINGS.read_text(encoding="utf-8"))
wired = [h for group in settings["hooks"]["PreToolUse"]
         if {"Write", "Edit", "NotebookEdit"} <= set(group["matcher"].split("|"))
         for h in group["hooks"] if "owner_proof_write_guard.py" in h["command"]]
check("хук стоит в settings.json на Write|Edit|NotebookEdit", bool(wired), "нет записи")

print(f"\nИТОГ: {'ПЛОХО' if failures else 'ХОРОШО'} ({failures} провалов)")
sys.exit(1 if failures else 0)
