#!/usr/bin/env python3
"""Проба поручений, переживших ротацию (scripts/lib/delegations.py), С9 часть D.

Находки sample-11-delegated-lost-at-rotation и CF-29-11 (1а): поручение
прежней смены и итог помощника, пришедший в сессию, которая его уже не прочтёт,
преемник не видел. delegations.py по журналу вызовов печатает такие поручения
с путём транскрипта помощника.

Стенд свой: журнал вызовов, каталог транскриптов (CLAUDE_PROJECTS_DIR), PROJECT_DIR.
Судит:
  * launch без finish сессии P — в списке, с путём транскрипта помощника;
  * finish позже последней записи транскрипта P (итог не прочитан) — в списке;
  * finish раньше конца P — не в списке (итог P прочла): одного наличия finish мало;
  * поручение текущей сессии — не в списке; журнал только текущей сессии — пусто;
  * возобновлённый текущей сессией после finish — не «итог потерян»;
  * старше суток — не в списке; вложенный запуск (есть родитель) — не отдельной строкой.

Механизм — рядом с пробой (scripts/lib/delegations.py) либо из HARNESS_DELEGATIONS
(дверь мутаций). Прогон: python3 scripts/test_delegations.py
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
MECH = Path(os.environ.get("HARNESS_DELEGATIONS") or HERE / "lib" / "delegations.py")
PREV, CUR = "p0000000-prev-sess", "c0000000-cur-sess"
PROJECT = "/srv/proba-delegations"
NOW = datetime.now(timezone.utc)

checked = failed = 0


def check(name: str, expected, actual) -> None:
    global checked, failed
    checked += 1
    if expected == actual:
        print(f"  ок    {name}")
    else:
        failed += 1
        print(f"  ПЛОХО {name}: ждали «{expected}», вышло «{actual}»")


def ago(minutes: float) -> str:
    return (NOW - timedelta(minutes=minutes)).isoformat(timespec="seconds")


def row(event: str, session: str, minutes: float, call: str, **data) -> dict:
    return {"v": 1, "ts": ago(minutes), "src": "проба", "event": event, "outcome": "ok",
            "session": session, "data": {"вызов": call, **data}}


def launch(session: str, minutes: float, call: str, desc: str, parent: str = "") -> dict:
    extra = {"родитель": parent} if parent else {}
    return row("agent.launch", session, minutes, call, описание=desc, тип="harness-worker",
               модель="opus", часть="Часть: hr.proba-delegations#1", **extra)


class Stand:
    def __init__(self) -> None:
        self.root = Path(tempfile.mkdtemp(prefix="delegations-"))
        self.journal = self.root / "log" / "вызовы-агентов.jsonl"
        self.journal.parent.mkdir()
        self.folder = self.root / "projects" / PROJECT.replace("/", "-")
        self.folder.mkdir(parents=True)
        install = self.root / "install.conf"
        install.write_text(f'PROJECT_DIR="{PROJECT}"\n', encoding="utf-8")
        self.env = {**os.environ, "LOG_DIR": str(self.root / "log"), "PROJECT_DIR": PROJECT,
                    "CLAUDE_PROJECTS_DIR": str(self.root / "projects"),
                    "HARNESS_INSTALL_CONF": str(install), "PYTHONDONTWRITEBYTECODE": "1"}

    def write(self, rows: list) -> None:
        self.journal.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")

    def session_end(self, session: str, minutes: float) -> None:
        body = self.folder / f"{session}.jsonl"
        body.write_text("{}\n", encoding="utf-8")
        moment = (NOW - timedelta(minutes=minutes)).timestamp()
        os.utime(body, (moment, moment))

    def helper(self, session: str, agent: str, call: str, tree: str = "", parent: str = "") -> Path:
        sub = self.folder / session / "subagents"
        sub.mkdir(parents=True, exist_ok=True)
        meta = {"toolUseId": call, "description": f"дело {agent}", **({"worktreePath": tree} if tree else {}),
                **({"parentAgentId": parent} if parent else {})}
        (sub / f"agent-{agent}.meta.json").write_text(json.dumps(meta), encoding="utf-8")
        body = sub / f"agent-{agent}.jsonl"
        body.write_text("{}\n", encoding="utf-8")
        return body

    def ledger(self, session: str, agent: str, started: float, notified: float | None = None) -> None:
        """Записи главной сессии: фоновый запуск помощника и, если дошло, уведомление о его конце."""
        rows = [{"type": "user", "timestamp": ago(started), "toolUseResult": {"status": "async_launched", "agentId": agent}}]
        if notified is not None:
            rows.append({"type": "queue-operation", "timestamp": ago(notified),
                         "content": f"<task-notification>\n<task-id>{agent}</task-id>"})
        with (self.folder / f"{session}.jsonl").open("a", encoding="utf-8") as fh:
            fh.writelines(json.dumps(r) + "\n" for r in rows)

    def finishing(self, session: str) -> None:
        state = self.root / "panel"
        state.mkdir()
        (state / "rotation-waits-helpers.json").write_text(json.dumps(
            {"сессия": session, "этап": "дорабатывает", "tmux": "agent-old-7", "помощников": 1}), encoding="utf-8")
        self.env |= {"HARNESS_PANEL_STATE": str(state), "ROTATE_SUCCESSOR": "1"}

    def run(self, *args: str) -> subprocess.CompletedProcess:
        return subprocess.run([sys.executable, str(MECH), "--журнал-вызовов", str(self.journal), *args],
                              env=self.env, capture_output=True, text=True, timeout=60)


def main() -> int:
    check("механизм есть по пути раскладки", True, MECH.is_file())
    st = Stand()
    try:
        st.session_end(PREV, 90)
        st.session_end(CUR, 0)
        open_body = st.helper(PREV, "a0pen", "toolu_open")
        late_body = st.helper(PREV, "a1ate", "toolu_late")
        st.helper(PREV, "aread", "toolu_read")
        st.helper(PREV, "aresumed", "toolu_resumed")
        # Помощник есть у каждого запуска: отсев без транскрипта не должен заменять проверяемый.
        for session, call in ((CUR, "toolu_cur"), (PREV, "toolu_old"), (PREV, "toolu_child")):
            st.helper(session, f"a{call}", call)
        st.write([
            launch(PREV, 120, "toolu_open", "незаконченное прежней"),
            launch(PREV, 180, "toolu_late", "итог после конца прежней"),
            row("agent.finish", PREV, 60, "toolu_late"),
            launch(PREV, 180, "toolu_read", "итог прочитанный прежней"),
            row("agent.finish", PREV, 120, "toolu_read"),
            launch(PREV, 180, "toolu_resumed", "возобновлённое текущей"),
            row("agent.finish", PREV, 60, "toolu_resumed"),
            row("agent.resume", CUR, 20, "toolu_resumed"),
            launch(CUR, 30, "toolu_cur", "своё текущей"),
            launch(PREV, 60 * 30, "toolu_old", "старше суток"),
            launch(PREV, 110, "toolu_child", "вложенное незаконченного", parent="toolu_open"),
        ])
        got = st.run("--сессия", CUR)
        out = got.stdout
        print("── БОЛЬНОЙ СЛУЧАЙ: прежняя смена ушла, поручение не закончено, итог пришёл в пустоту ──")
        check("код 0", 0, got.returncode)
        check("список не пуст и с ⚠", True, out.startswith("⚠"))
        check("launch без finish прежней сессии — в списке", True, "незаконченное прежней" in out)
        check("у незаконченного — путь транскрипта помощника", True, str(open_body) in out)
        check("finish позже конца хода прежней сессии — в списке (итог не прочитан)", True,
              "итог после конца прежней" in out)
        check("у непрочитанного итога — путь транскрипта помощника", True, str(late_body) in out)
        check("finish раньше конца хода прежней — не в списке (итог прочтён)", False,
              "итог прочитанный прежней" in out)
        check("возобновлённый текущей после finish — не «итог потерян»", False, "возобновлённое текущей" in out)
        check("поручение текущей сессии — не в списке", False, "своё текущей" in out)
        check("старше суток — не в списке", False, "старше суток" in out)
        check("вложенный запуск — не отдельной строкой", False, "вложенное незаконченного" in out)
        check("ровно два поручения строками «•»", 2, sum(1 for line in out.splitlines() if "•" in line))

        print("── много поручений: заголовок с полным числом, строк не больше четырёх ──")
        st.write([launch(PREV, 10 + n, f"toolu_many{n}", f"многое-{n}") for n in range(7)])
        for n in range(7):
            st.helper(PREV, f"amany{n}", f"toolu_many{n}")
        out = st.run("--сессия", CUR).stdout
        check("заголовок называет все 7", True, out.startswith("⚠ поручения прежних смен: 7 "))
        check("строк поручений 4 — с заголовком пять строк отчёта о старте", 4,
              sum(1 for line in out.splitlines() if "•" in line))

        print("── БОЛЬНОЙ СЛУЧАЙ 22.12: список звал доводить законченное и небывшее ──")
        # agent.finish не записан (хук SubagentStop не уложился в 5 с), а уведомление до смены дошло;
        # запуск, отказанный очередью ротации, в журнале стоит «ok», но помощника не было.
        told, live = "a" + "1" * 16, "a" + "2" * 16
        tree = f"{PROJECT}/.claude/worktrees/agent-{live}"
        st.helper(PREV, told, "toolu_told")
        live_body = st.helper(PREV, live, "toolu_live", tree)
        st.ledger(PREV, told, 100, 95)
        st.ledger(PREV, live, 100)
        st.write([launch(PREV, 100, "toolu_told", "конец без строки журнала"),
                  launch(PREV, 100, "toolu_refused", "отказанный очередью"),
                  launch(PREV, 100, "toolu_live", "идёт у прежней")])
        out = st.run("--сессия", CUR).stdout
        check("итог дошёл до смены уведомлением — не в списке", False, "конец без строки журнала" in out)
        check("запуск без помощника (отказан) — не в списке", False, "отказанный очередью" in out)
        check("идущее названо с деревом помощника", True,
              "идёт у прежней" in out and f"дерево .claude/worktrees/agent-{live}" in out)
        check("прежней смены нет — «не закончено»", True, "— не закончено," in out)
        st.finishing(PREV)
        out = st.run("--сессия", CUR).stdout
        check("прежняя смена дорабатывает — «ведёт прежняя смена», не «перезапусти»", True,
              "— ведёт прежняя смена," in out and "не дублируй" in out)

        print("── список читает главную, нужных помощников и их родителей, а не всех ──")
        # Транскриптов помощников у смены на сотни мегабайт: чтение всех не укладывалось в срок
        # хука старта. Чужой транскрипт здесь — труба без писателя: кто её откроет, повиснет.
        parent, child, stranger = "a" + "3" * 16, "a" + "4" * 16, "a" + "5" * 16
        parent_body = st.helper(PREV, parent, "toolu_parent")
        st.helper(PREV, child, "toolu_kid", parent=parent)
        st.ledger(PREV, child, 100)
        parent_body.write_text(json.dumps({
            "type": "queue-operation", "timestamp": ago(90),
            "content": f"<task-notification>\n<task-id>{child}</task-id>"}) + "\n", encoding="utf-8")
        pipe = st.helper(PREV, stranger, "toolu_stranger")
        pipe.unlink()
        os.mkfifo(pipe)
        st.write([launch(PREV, 100, "toolu_live", "идёт у прежней"),
                  launch(PREV, 100, "toolu_kid", "конец у родителя")])
        try:
            out = st.run("--сессия", CUR).stdout
        except subprocess.TimeoutExpired:
            out = "повис на чужом транскрипте"
        pipe.unlink()
        check("транскрипт ненужного помощника не открывается", True, "идёт у прежней" in out)
        check("уведомление о конце лежит у родителя — не в списке", (True, False),
              ("идёт у прежней" in out, "конец у родителя" in out))

        print("── дерево: занято, пока помощник идёт ──")
        got = st.run("--дерево", tree)
        check("дерево идущего — код 0 и его описание", (0, True), (got.returncode, f"дело {live}" in got.stdout))
        got = st.run("--дерево", f"{PROJECT}/.claude/worktrees/agent-{told}")
        check("дерево закончившего — код 1, пусто", (1, ""), (got.returncode, got.stdout.strip()))
        old = (NOW - timedelta(hours=9)).timestamp()
        os.utime(live_body, (old, old))
        check("помощник молчит 9 часов — дерево свободно", 1, st.run("--дерево", tree).returncode)
        st.ledger(PREV, live, 100, 1)
        os.utime(live_body)
        check("после уведомления о конце — дерево свободно", 1, st.run("--дерево", tree).returncode)

        print("── ЗДОРОВАЯ ПОЛОВИНА: журнал только текущей сессии — пусто ──")
        st.write([launch(CUR, 30, "toolu_cur", "своё текущей"), launch(CUR, 40, "toolu_cur2", "ещё своё")])
        got = st.run("--сессия", CUR)
        check("от текущей сессии — пусто, код 0", ("", 0), (got.stdout.strip(), got.returncode))
        st.write([])
        got = st.run("--сессия", CUR)
        check("пустой журнал — пусто, код 0", ("", 0), (got.stdout.strip(), got.returncode))
    finally:
        shutil.rmtree(st.root, ignore_errors=True)

    print(f"\nПОРУЧЕНИЯ ПРЕЖНИХ СМЕН: проверок {checked}, неудач {failed}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
