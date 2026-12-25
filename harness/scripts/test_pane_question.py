#!/usr/bin/env python3
"""Проба: вопрос в окне доживающей смены узнан, и новая смена знает о нём.

Авария 22.12.2026: «Do you want to proceed?» простоял в окне ~70 минут, сторожа видели лишь
«работы не видно». Экраны в fixtures/pane-question сняты с Claude Code 2.1.354 (dialog-* — вопрос
открыт, calm-* — вопроса нет), два — снимки сторожа 21.09.2026.

Стенд: свой TMUX_TMPDIR и LOG_DIR. В окне — поддельный claude (python под именем node): показывает
экран из файла и пишет каждый ввод в журнал клавиш. Шаг сторожа — живая функция из его частей.

    python3 scripts/test_pane_question.py
Код возврата: 0 — зелёная, 1 — красная.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
LIB = HERE / "lib"
SCREENS = HERE / "fixtures" / "pane-question"
# Дверь мутаций: копия модуля вместо живого.
MODULE = Path(os.environ.get("HARNESS_PANE_QUESTION") or LIB / "pane_question.py")
WARDEN = next((p for p in (HERE.parent / "harness/demons/session-warden.sh",
                           HERE.parent / "demons/session-warden.sh") if p.is_file()), None)
MAIN = "c8c"
FINISHING = "c8c-old-1766480000"
FAILED: list[str] = []
COUNT = 0

FAKE_CLAUDE = r'''
import os, sys, tty
screen, keys = sys.argv[1:3]
fd = sys.stdin.fileno()
tty.setraw(fd)
os.write(1, ("\x1b[2J\x1b[H" + open(screen, encoding="utf-8").read().rstrip("\n").replace("\n", "\r\n")).encode())
while True:
    data = os.read(fd, 4096)
    with open(keys, "ab") as f: f.write(data)
'''


def check(name: str, expected, got) -> None:
    global COUNT
    COUNT += 1
    if expected == got:
        print(f"  ок    {name}")
    else:
        FAILED.append(name)
        print(f"  ПЛОХО {name}: ждали {expected!r}, вышло {got!r}")


def screen(name: str) -> str:
    return (SCREENS / f"{name}.txt").read_text(encoding="utf-8")


EXIT_OPTIONS = ("Exit and stop tasks", "Move to background and exit", "Stay")
KINDS = {
    "dialog-mcp": ("разрешение", ("Yes", "Yes, and don't ask again for this tool in this project", "No")),
    "dialog-helper": ("разрешение", None),
    "dialog-bash": ("разрешение", None),
    "dialog-bash-no-marked": ("разрешение", None),
    "dialog-write": ("разрешение", None),
    "dialog-rm-variable": ("разрешение", None),
    "dialog-rm-dangerous": ("разрешение", ("Yes", "No")),
    "dialog-ask": ("вопрос", ("Первый", "Второй", "Type something else")),
    "dialog-ask-multi": ("вопрос", None),
    "dialog-trust": ("вопрос", ("No, exit", "Yes, I trust this folder")),
    "dialog-bypass": ("вопрос", ("No, exit", "Yes, I accept")),
    "dialog-exit": ("выход", EXIT_OPTIONS),
    "dialog-exit-2026-09-21": ("выход", EXIT_OPTIONS),
    "dialog-model": ("вопрос", None),
    "dialog-login": ("вопрос", None),
    "dialog-tall-command-80x24": ("разрешение", None),
    "dialog-tall-write-80x24": ("разрешение", None),
    "dialog-rule-inside-80x24": ("разрешение", None),
    "dialog-ask-80x24": ("вопрос", None),
    "dialog-model-80x24": ("вопрос", ("Default (recommended)", "Opus", "Fable", "Sonnet", "Haiku")),
}


def recognition() -> None:
    import pane_question as pq
    files = sorted(p.stem for p in SCREENS.glob("*.txt"))
    check("каталог экранов сверен со списком пробы", sorted(KINDS), [f for f in files if f.startswith("dialog-")])
    check("контрольных экранов не меньше семи", True, sum(f.startswith("calm-") for f in files) >= 7)
    for name in files:
        found = pq.recognize(screen(name))
        if name.startswith("calm-"):
            check(f"{name}: вопроса нет", None, found and found.title)
            continue
        kind, options = KINDS[name]
        check(f"{name}: узнан, вид «{kind}»", kind, found and found.kind)
        if options and found:
            check(f"{name}: пункты с экрана", options, found.options)
    check("вопрос помощника называет помощника", "general-purpose", pq.recognize(screen("dialog-helper")).helper)
    dangerous = screen("dialog-rm-dangerous")
    later = dangerous.replace("in 1:55", "in 0:12")
    check("отсчёт CLI не меняет отпечаток", (True, True),
          (later != dangerous, pq.recognize(later).fingerprint == pq.recognize(dangerous).fingerprint))
    check("сдвиг выбора не меняет отпечаток", pq.recognize(screen("dialog-bash")).fingerprint,
          pq.recognize(screen("dialog-bash-no-marked")).fingerprint)
    for name in ("dialog-tall-command-80x24", "dialog-tall-write-80x24"):
        check(f"{name}: верх срезан окном — вопрос виден не целиком", False, pq.recognize(screen(name)).whole)
    check("вопрос с верхом на экране виден целиком", True, pq.recognize(screen("dialog-model-80x24")).whole)
    check("разные вопросы — разные отпечатки", True,
          pq.recognize(screen("dialog-bash")).fingerprint != pq.recognize(screen("dialog-mcp")).fingerprint)


class Stand:
    def __init__(self, root: Path):
        self.root, self.log = root, root / "log"
        for d in ("tmux", "bin", "log"):
            (root / d).mkdir()
        (root / "bin/node").symlink_to(sys.executable)
        (root / "claude.py").write_text(FAKE_CLAUDE)
        self.env = {**os.environ, "TMUX_TMPDIR": str(root / "tmux"), "LOG_DIR": str(self.log),
                    "HARNESS_LOG_DIR": str(self.log), "PANE_QUESTION_SETTLE_SEC": "0.2",
                    "LC_ALL": "C.UTF-8", "PANE_ENTER_DELAY": "0.1"}
        self.env.pop("TMUX", None)
        # Якорь: с закрытием последней сессии сервер tmux уходит, и следующее окно с ним гонится.
        self.tmux("-f", "/dev/null", "new-session", "-d", "-s", "anchor", "sleep", "900")

    def tmux(self, *args: str) -> str:
        return subprocess.run(["tmux", *args], env=self.env, capture_output=True, text=True, timeout=20).stdout

    def show(self, session: str, name: str, size: tuple[int, int] = (130, 60)) -> None:
        """Окно session показывает экран name; прежнее окно закрывается."""
        self.tmux("kill-session", "-t", f"={session}")
        self.keys_file(session).write_text("")
        self.tmux("-f", "/dev/null", "new-session", "-d", "-s", session, "-x", str(size[0]), "-y", str(size[1]),
                  str(self.root / "bin/node"), str(self.root / "claude.py"), str(SCREENS / f"{name}.txt"),
                  str(self.keys_file(session)))
        last = [line for line in screen(name).split("\n") if line.strip()][-1].strip()
        for _ in range(600):  # под нагрузкой python стенда поднимается десятки секунд
            if last in self.tmux("capture-pane", "-p", "-t", f"={session}:"):
                return
            time.sleep(0.1)
        raise RuntimeError(f"стенд: экран {name} не появился")

    def keys_file(self, session: str) -> Path:
        return self.root / f"{session}.keys"

    def keys(self, session: str) -> str:
        time.sleep(0.4)
        return self.keys_file(session).read_text(encoding="utf-8")

    def warden_step(self, paused: bool = False) -> str:
        """Живой шаг сторожа; шаг зовёт модуль по имени — на его место встаёт копия из двери мутаций."""
        scripts = self.root / "scripts"
        if not scripts.exists():
            shutil.copytree(LIB, scripts / "lib")
        shutil.copy(MODULE, scripts / "lib/pane_question.py")
        script = (f'set -euo pipefail\nHARNESS_SCRIPTS="{scripts}"; ROTATION_MAIN_SESSION={MAIN}; TMUX_SESSION={MAIN}\n'
                  'source "$HARNESS_SCRIPTS/lib/pane.sh"; source "$HARNESS_SCRIPTS/lib/warden_channel.sh"\n'
                  'source "$HARNESS_SCRIPTS/lib/warden_successor.sh"\n'
                  'say() { printf "%s\\n" "$*"; }; jlog() { printf "%s\\n" "$1" >> "$LOG_DIR/events"; }\n'
                  f'pane_pause_held() {{ return {0 if paused else 1}; }}\nfinishing_question_step\n')
        done = subprocess.run(["bash", "-c", script], env=self.env, capture_output=True, text=True, timeout=180)
        return done.stdout + done.stderr

    def events(self) -> list[str]:
        path = self.log / "events"
        return path.read_text(encoding="utf-8").split() if path.exists() else []


def signal(s: Stand) -> None:
    s.show(MAIN, "calm-idle")
    s.show(FINISHING, "calm-working")
    s.warden_step()
    check("вопроса нет — новой смене ни слова", "", s.keys(MAIN))
    s.show(FINISHING, "dialog-helper")
    s.warden_step(paused=True)
    check("пауза владельца: весть не подана", ("", []), (s.keys(MAIN), s.events()))
    said = s.warden_step()
    told = s.keys(MAIN)
    check("новая смена узнала: окно, помощник, запрет отвечать", (True, True, True),
          (FINISHING in told, "general-purpose" in told, "За неё не отвечай" in told))
    check("в окно доживающей клавиш не ушло", "", s.keys(FINISHING))
    check("событие в журнале сторожа одно", ["finishing_question"], s.events())
    s.warden_step()
    check("тот же вопрос второй раз не повторяется", (told, 1), (s.keys(MAIN), len(s.events())))
    s.show(FINISHING, "dialog-tall-command-80x24", size=(80, 24))
    said = s.warden_step()
    check("новый вопрос — новая весть", 2, len(s.events()))
    shown = [line.strip() for line in screen("dialog-tall-command-80x24").split("\n") if len(line.strip()) > 12]
    leaked = [line for line in shown if line in said or line in s.keys(MAIN)]
    check("верх срезан — куска команды в вести нет", [], leaked)
    s.show(FINISHING, "calm-working")
    s.warden_step()
    s.show(FINISHING, "dialog-helper")
    s.warden_step()
    check("вопрос ушёл и встал снова — весть снова", 3, len(s.events()))
    s.tmux("kill-session", "-t", f"={FINISHING}")
    s.show(MAIN, "dialog-bash")
    s.warden_step()
    check("вопрос в окне самой смены — не дело этого шага", 3, len(s.events()))
    check("меток о закрытых окнах не остаётся", [], sorted(p.name for p in s.log.glob("finishing-question.*")))


def wiring() -> None:
    warden = WARDEN.read_text(encoding="utf-8")
    check("шаг сторожа стоит до ветки доработки", True,
          -1 < warden.find("\nfinishing_question_step\n") < warden.index("\nветка_доработки\n"))
    done = subprocess.run([sys.executable, str(MODULE), "press", "x"], capture_output=True, text=True, timeout=30)
    check("иной вызов модуля — отказ со справкой", (2, True), (done.returncode, "finishing" in done.stderr))


def main() -> int:
    if not MODULE.is_file():
        print(f"  ПЛОХО нет механизма {MODULE}")
        return 1
    sys.path[:0] = [str(MODULE.parent), str(LIB)]
    recognition()
    root = Path(tempfile.mkdtemp(prefix="pane-question-"))
    stand = Stand(root)
    try:
        signal(stand)
    finally:
        stand.tmux("kill-server")
        shutil.rmtree(root, ignore_errors=True)
    wiring()
    print(f"SELFTEST: {'КРАСНЫЙ' if FAILED else 'зелёный'} (случаев {COUNT}, провалов {len(FAILED)})")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
