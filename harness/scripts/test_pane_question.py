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

import contextlib
import fcntl
import json
import os
import pty
import shutil
import struct
import subprocess
import sys
import tempfile
import termios
import threading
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
screen, keys, after = sys.argv[1:4]
fd = sys.stdin.fileno()
tty.setraw(fd)
def show(name):
    os.write(1, ("\x1b[2J\x1b[H" + open(name, encoding="utf-8").read().rstrip("\n").replace("\n", "\r\n")).encode())
show(screen)
while True:
    data = os.read(fd, 4096)
    with open(keys, "ab") as f: f.write(data)
    if data == b"\x1b" and after: show(after)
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

    def show(self, session: str, name: str, size: tuple[int, int] = (130, 60),
             after_escape: str = "") -> None:
        """Окно session показывает экран name (после Escape — after_escape); прежнее окно закрывается."""
        self.tmux("kill-session", "-t", f"={session}")
        self.keys_file(session).write_text("")
        self.tmux("-f", "/dev/null", "new-session", "-d", "-s", session, "-x", str(size[0]), "-y", str(size[1]),
                  str(self.root / "bin/node"), str(self.root / "claude.py"), str(SCREENS / f"{name}.txt"),
                  str(self.keys_file(session)), str(SCREENS / f"{after_escape}.txt") if after_escape else "")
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

    def warden_step(self, paused: bool = False, step: str = "finishing_question_step") -> str:
        """Живой шаг сторожа; шаг зовёт модуль по имени — на его место встаёт копия из двери мутаций."""
        scripts = self.root / "scripts"
        if not scripts.exists():
            shutil.copytree(LIB, scripts / "lib")
        shutil.copy(MODULE, scripts / "lib/pane_question.py")
        script = (f'set -euo pipefail\nHARNESS_SCRIPTS="{scripts}"; ROTATION_MAIN_SESSION={MAIN}; TMUX_SESSION={MAIN}\n'
                  'source "$HARNESS_SCRIPTS/lib/pane.sh"; source "$HARNESS_SCRIPTS/lib/warden_channel.sh"\n'
                  'source "$HARNESS_SCRIPTS/lib/warden_successor.sh"\n'
                  'say() { printf "%s\\n" "$*"; }; jlog() { printf "%s\\n" "$1" >> "$LOG_DIR/events"; }\n'
                  'tg_send() { printf "%s\\n" "$1" >> "$LOG_DIR/owner"; }; alert_task() { :; }\n'
                  f'pane_pause_held() {{ return {0 if paused else 1}; }}\n{step}\n')
        done = subprocess.run(["bash", "-c", script], env=self.env, capture_output=True, text=True, timeout=180)
        return done.stdout + done.stderr

    @contextlib.contextmanager
    def attached(self, session: str):
        """К окну подключён клиент на своём терминале — человек за клавиатурой."""
        master, slave = pty.openpty()
        fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", 60, 130, 0, 0))
        client = subprocess.Popen(["tmux", "attach", "-t", f"={session}"], env={**self.env, "TERM": "xterm"},
                                  stdin=slave, stdout=slave, stderr=slave, start_new_session=True)
        # Экран клиента надо читать: полный буфер терминала остановил бы сервер tmux.
        threading.Thread(target=lambda: [None for _ in iter(lambda: os.read(master, 65536), b"")], daemon=True).start()
        try:
            for _ in range(600):
                if self.tmux("list-clients", "-t", f"={session}").strip():
                    break
                time.sleep(0.1)
            else:
                raise RuntimeError("стенд: клиент tmux не подключился")
            yield master
        finally:
            client.kill()
            client.wait()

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


def own_window(s: Stand) -> None:
    """Вопрос в окне самой работающей смены: запрос разрешения — Escape, прочее — тревога без клавиш."""
    import pane_question as pq
    owner = s.log / "owner"
    alarms = lambda: owner.read_text(encoding="utf-8").splitlines() if owner.exists() else []
    step = lambda paused=False: s.warden_step(paused, "main_question_step")
    (s.log / "events").unlink(missing_ok=True)
    s.show(MAIN, "calm-working")
    step()
    check("смена: вопроса нет — ни клавиши, ни тревоги", ("", []), (s.keys(MAIN), alarms()))
    s.show(MAIN, "dialog-bash", after_escape="calm-idle")
    step(paused=True)
    check("смена: на паузе вопрос не трогаем", ("", []), (s.keys(MAIN), alarms()))
    step()
    got = s.keys(MAIN)
    check("смена: запрос разрешения отклонён одним Escape до всякого текста", (True, 1), (got.startswith("\x1b"), got.count("\x1b")))
    check("смена: ей сказано, что отклонено, владельцу — ничего", (True, []), ("отклон" in got, alarms()))
    check("смена: отказ записан в журнал", ["main_question_declined"], s.events())
    s.show(MAIN, "dialog-bash")
    step()
    check("смена: Escape не снял вопрос — тревога, второй клавиши нет", ("\x1b", 1), (s.keys(MAIN), len(alarms())))
    s.show(MAIN, "calm-idle")
    step()
    s.show(MAIN, "dialog-bash-no-marked")
    step()
    check("смена: выбор в вопросе сдвинут человеком — не отклоняем", ("", 2), (s.keys(MAIN), len(alarms())))
    s.show(MAIN, "calm-idle")
    step()
    (s.log / "owner").unlink()
    typed = s.root / "typed.txt"
    typed.write_text(screen("dialog-bash").replace("4. No\n", "4. No, сначала покажи список\n"), encoding="utf-8")
    s.show(MAIN, str(typed.with_suffix("")))
    step()
    check("смена: в отказ вписан текст человека — ни клавиши, тревога", ("", 1), (s.keys(MAIN), len(alarms())))
    draft = s.root / "draft.txt"
    draft.write_text(screen("calm-idle").replace("❯", "❯ 1. Yes, набираю ответ"), encoding="utf-8")
    s.show(MAIN, str(draft.with_suffix("")))
    step()
    check("смена: в строке ввода набран текст — ни клавиши", "", s.keys(MAIN))
    decline = lambda name, paused=False, before="": s.warden_step(
        paused, f'{before}rc=0; pane_lock_run own_question_decline {pq.recognize(screen(name)).fingerprint} || rc=$?; echo "код $rc"')
    s.show(MAIN, "calm-working")
    check("под локом: на вопрос уже ответили, ход идёт — Escape не ушёл", (True, ""), ("код 2" in decline("dialog-bash"), s.keys(MAIN)))
    s.show(MAIN, "dialog-mcp")
    check("под локом: вопрос сменился другим — Escape не ушёл", (True, ""), ("код 2" in decline("dialog-bash"), s.keys(MAIN)))
    check("под локом: пауза пришла, пока ждали, — Escape не ушёл", (True, ""), ("код 2" in decline("dialog-mcp", paused=True), s.keys(MAIN)))
    s.show(FINISHING, "dialog-bash")
    s.tmux("kill-session", "-t", f"={MAIN}")
    step()
    check("окна смены нет — вопрос доживающей клавиш не получает", "", s.keys(FINISHING))
    seen = f'own_question_now() {{ printf "отказ\\t{pq.recognize(screen("dialog-bash")).fingerprint}\\tслова\\n"; }}; '
    check("окно смены исчезло перед нажатием — Escape не ушёл в «-old-»", (True, ""), ("код 1" in decline("dialog-bash", before=seen), s.keys(FINISHING)))
    s.tmux("kill-session", "-t", f"={FINISHING}")
    s.show(MAIN, "dialog-bash", after_escape="calm-idle")
    told = len(alarms())
    busy = s.warden_step(step='pane_lock_run() { PANE_REFUSAL="очередь нажатий занята"; return 1; }; main_question_step; echo "вопрос $MAIN_QUESTION"')
    check("очередь нажатий занята — ни клавиши, ни тревоги, вопрос помнится", (True, "", told),
          ("вопрос 1" in busy, s.keys(MAIN), len(alarms())))
    step()
    check("следующий прогон отклоняет тот же вопрос", True, s.keys(MAIN).startswith("\x1b"))
    (s.log / "owner").write_text("прежняя\n", encoding="utf-8")
    allow = s.root / "allow.txt"
    allow.write_text(screen("dialog-bash").replace("1. Yes", "1. Allow once"), encoding="utf-8")
    check("вопрос с чистым «No» в конце, но не «Yes» в начале — руками", "руками", pq.way(pq.recognize(allow.read_text(encoding="utf-8"))))
    s.show(MAIN, "dialog-bash", after_escape="dialog-mcp")
    said = s.warden_step(step='main_question_step; echo "вопрос $MAIN_QUESTION"')
    check("за снятым вопросом встал следующий — вопрос помнится, второй клавиши нет", (True, "\x1b", 1),
          ("вопрос 1" in said, s.keys(MAIN), len(alarms())))
    s.show(MAIN, "dialog-bash", after_escape="calm-idle")
    with s.attached(MAIN) as keyboard:
        step()
        check("к окну подключён человек, вопрос свежий — ни клавиши, ни тревоги", ("", 1), (s.keys(MAIN), len(alarms())))
        check("под локом: человек подключился, пока ждали, — Escape не ушёл", (True, ""),
              ("код 2" in decline("dialog-bash"), s.keys(MAIN)))
        time.sleep(61)
        # Сохранить и вернуть курсор: экран прежний, а окно для tmux только что менялось.
        pane = s.tmux("display-message", "-p", "-t", f"={MAIN}:", "#{pane_tty}").strip()
        refresh = lambda: Path(pane).write_bytes(b"\x1b7\x1b8")
        os.write(keyboard, b"x")
        time.sleep(1)
        refresh()
        s.warden_step(step="AGENT_ATTACHED_IDLE_MIN=1; main_question_step")
        check("человек нажал клавишу недавно — ждём его", "x", s.keys(MAIN))
        time.sleep(61)
        refresh()
        s.warden_step(step="AGENT_ATTACHED_IDLE_MIN=1; main_question_step")
        check("клиент забыт: клавиш нет дольше предела, экран обновляется — Escape", True, s.keys(MAIN).startswith("x\x1b"))
    s.show(MAIN, "dialog-ask")
    step()
    step()
    check("смена: незнакомый вопрос — одна тревога и ни одной клавиши", ("", 2), (s.keys(MAIN), len(alarms())))
    s.show(MAIN, "dialog-exit")
    step()
    check("смена: вопрос о фоновых задачах не подтверждён и не отклонён", ("", 3), (s.keys(MAIN), len(alarms())))
    s.show(MAIN, "dialog-tall-command-80x24", size=(80, 24))
    step()
    shown = [line.strip() for line in screen("dialog-tall-command-80x24").split("\n") if len(line.strip()) > 12]
    check("смена: куска команды в тревоге нет", (4, []), (len(alarms()), [l for l in shown if l in alarms()[-1]]))
    s.show(MAIN, "calm-idle")
    step()
    check("смена: вопрос ушёл — метки не остаётся", False, (s.log / "main-question.told").exists())


def wiring() -> None:
    warden = WARDEN.read_text(encoding="utf-8")
    check("шаг сторожа стоит до ветки доработки", True,
          -1 < warden.find("\nfinishing_question_step\n") < warden.index("\nветка_доработки\n"))
    check("вопрос смены разбирается до ротации и пинков", True,
          -1 < warden.find("\nmain_question_step\n") < warden.index("\nветка_доработки\n"))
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
        own_window(stand)
    finally:
        stand.tmux("kill-server")
        shutil.rmtree(root, ignore_errors=True)
    wiring()
    print(f"SELFTEST: {'КРАСНЫЙ' if FAILED else 'зелёный'} (случаев {COUNT}, провалов {len(FAILED)})")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
