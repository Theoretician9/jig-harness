#!/usr/bin/env python3
"""Проба очереди запусков на время ожидания ротации (scripts/hooks/rotation_queue_guard.py).

Карточка hr.drain-queue-before-rotation, спека
docs/specs/2026-11-02-ротация-ждёт-помощников.md (итерация 2). Слово владельца
02.11.2026: «…кодом запрещать начинать выполнять любые новые задачи, только
класть в очередь».

Пока сторож держит флаг «ротация ждёт помощников», новая задача смены не
стартует: запуск помощника (Agent/Task) и новое поручение законченному
(SendMessage) отказаны честным текстом и легли строкой в очередь. Преемник
после смены получает очередь списком; записи помечаются выпущенными ПОСЛЕ
доставки (--mark) и не удаляются.

Что судит, на стенде (свой каталог состояния через HARNESS_PANEL_STATE — дверь
pause.py, свой LOG_DIR, конфиг установки — пустой):
  * флаг живой своей сессии — отказ кодом 2 своими словами, строка очереди со
    всеми полями; повтор того же поручения — одна строка (R-13);
  * битый, но живой флаг — флаг стоит;
  * флага нет / флаг чужой сессии (R-4) / протухший флаг (R-5) — пропуск, у
    двух последних — след в журнале;
  * управляющий (harness-lead): новый запуск — отказ и очередь, SendMessage своему
    исполнителю — пропуск со следом; иной помощник — в очередь (R-16, находка копии сети 12.11);
  * служебное «[ротация] доведи и остановись» помощнику — пропуск, одно на помощника; повтор
    отказан и преемнику не уходит;
  * дорабатывает дольше ROTATE_FINISHING_MAX_MIN — новые запуски управляющего в очередь;
  * SendMessage без преемника — в очередь (R-6), с преемником — проходит любому адресату;
    чужой инструмент — пропуск;
  * --release печатает и НЕ помечает, --mark помечает, после — пусто (R-13);
  * восемь параллельных запусков при выпуске — восемь строк (R-17);
  * путь флага по умолчанию — panel-state, куда пишет пользователь агента (R-1);
  * флаг ротации входящих владельца НЕ держит: pause.py --holds-inbox держит
    только на паузе владельца, отказ хука велит отвечать владельцу в канал,
    диспетчер спрашивает --holds-inbox (R-14);
  * --help каждого сторожа каталога печатает справку, не ожидая ввода; пустой ввод — код 0;
  * хук зарегистрирован на Agent|Task|SendMessage.

Механизм берётся рядом с пробой либо из HARNESS_ROTATION_QUEUE_GUARD (дверь
мутаций). Прогон: python3 scripts/hooks/test_rotation_queue_guard.py
"""
from __future__ import annotations

import ast
import atexit
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
GUARD = Path(os.environ.get("HARNESS_ROTATION_QUEUE_GUARD") or HERE / "rotation_queue_guard.py")
# Раскладка: в проекте scripts/hooks рядом со scripts/, в пакете harness/hooks
# рядом с harness/scripts/.
SCRIPTS = next((p for p in (HERE.parent, HERE.parent / "scripts") if (p / "pause.py").is_file()), HERE.parent)
PAUSE = SCRIPTS / "pause.py"
DISPATCHER = SCRIPTS / "tg-dispatcher.sh"
LIB = SCRIPTS / "lib"
sys.path.insert(0, str(LIB))
import demon_parts  # noqa: E402

SETTINGS = next((p for p in (HERE.parent.parent / ".claude" / "settings.json",
                             HERE / "project-settings.json") if p.is_file()), None)
FLAG = "rotation-waits-helpers.json"
QUEUE = "rotation-queue.jsonl"
SID = "5d2a9c1e-7b3f-4e10-9a8d-0c1b2a3f4e5d"
REFUSAL = "ждёт ротации"
HELP_LIMIT_S = 40      # общий предел на справку всех сторожей: нагруженная машина грузит их долго

checked = failed = 0


def check(name: str, expected, actual) -> None:
    global checked, failed
    checked += 1
    if expected == actual:
        print(f"  ок    {name}")
    else:
        failed += 1
        print(f"  ПЛОХО {name}: ждали «{expected}», вышло «{actual}»")


# Предел одного зова — от зависания, а не мера скорости: под местом проба идёт с nice 19.
CALL_LIMIT_S = 180


def stand() -> dict:
    root = Path(tempfile.mkdtemp(prefix="rotation-queue-"))
    atexit.register(shutil.rmtree, root, ignore_errors=True)
    (root / "state").mkdir()
    (root / "log").mkdir()
    env = dict(os.environ)
    env.update({"HARNESS_PANEL_STATE": str(root / "state"), "LOG_DIR": str(root / "log"),
                "HARNESS_INSTALL_CONF": str(root / "нет-install.conf"),
                # Без преемника смена ждёт помощников; случаи с преемником ставят "1" сами.
                "ROTATE_SUCCESSOR": "0",
                # Без имени задачи каждое событие ищет его разбором всей карты: у свежего стенда нет кэша
                # current-task.json, и зов стоит 4,5 с процессора вместо долей секунды.
                "HARNESS_TASK": "hr.проба-очереди",
                "ROTATE_FLAG_STALE_MIN": "30", "PYTHONDONTWRITEBYTECODE": "1"})
    return {"root": root, "state": root / "state", "log": root / "log", "env": env}


def run(st: dict, payload: dict | None = None, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, str(GUARD), *args], env=st["env"],
                          input=json.dumps(payload, ensure_ascii=False) if payload is not None else "",
                          capture_output=True, text=True, timeout=CALL_LIMIT_S)


def launch(description: str, agent_id: str = "", agent_type: str = "harness-lead",
           session: str = SID) -> dict:
    payload = {"hook_event_name": "PreToolUse", "tool_name": "Agent", "session_id": session,
               "transcript_path": "/нет/такого.jsonl",
               "tool_input": {"description": description, "subagent_type": "harness-worker",
                              "model": "sonnet",
                              "prompt": f"Часть: hr.проба-очереди#2\n{description}: сделай дело"}}
    if agent_id:
        payload["agent_id"] = agent_id
        payload["agent_type"] = agent_type
    return payload


def send_message(to: str, message: str) -> dict:
    return {"hook_event_name": "PreToolUse", "tool_name": "SendMessage", "session_id": SID,
            "transcript_path": "/нет/такого.jsonl", "tool_input": {"to": to, "message": message}}


def put_flag(st: dict, text: str | None = None, session: str = SID, age_sec: int = 0) -> None:
    path = st["state"] / FLAG
    moment = time.time() - age_sec
    path.write_text(
        text if text is not None else json.dumps(
            {"сессия": session, "этап": "ждёт", "с": int(moment), "проверено": int(moment),
             "ждали_сек": 0, "причина": "окно ≈76% ≥ 75%", "помощников": 2, "принуждена": 0,
             "сказано": None}, ensure_ascii=False),
        encoding="utf-8")
    os.utime(path, (moment, moment))


def queue(st: dict) -> list:
    path = st["state"] / QUEUE
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def traced(st: dict, event: str, outcome: str | None = None) -> bool:
    """Событие записано хуком в rotation.jsonl стенда (журнал ротации, источник — хук);
    с outcome — ещё и с этим исходом: панель отличает отказ от пропуска и от беды."""
    path = st["log"] / "rotation.jsonl"
    rows = [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x.strip()] if path.exists() else []
    return any(r.get("event") == event and r.get("src") == "scripts/hooks/rotation_queue_guard.py"
               and (outcome is None or r.get("outcome") == outcome) for r in rows)


def hook_with_vanished_flag(st: dict, payload: dict) -> int:
    """hook() в процессе, где флаг исчез между проверкой main() и state() (гонка
    со снятием флага сторожем): state() отвечает «нет»."""
    code = ("import importlib.util, json, sys\n"
            "spec = importlib.util.spec_from_file_location('rqg', sys.argv[1])\n"
            "m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)\n"
            "m.rotation_flag.state = lambda now=None: ('нет', {})\n"
            "sys.exit(m.hook(json.loads(sys.argv[2])))\n")
    return subprocess.run([sys.executable, "-c", code, str(GUARD), json.dumps(payload, ensure_ascii=False)],
                          env=st["env"], capture_output=True, text=True, timeout=CALL_LIMIT_S).returncode


def numbers(text: str) -> list[str]:
    return re.findall(r"^\s*(\d+)\.", text, re.MULTILINE)


def main() -> int:
    check("механизм есть по пути раскладки", True, GUARD.is_file())

    print("── БОЛЬНОЙ СЛУЧАЙ 02.11.2026: ротация назрела, смена запускает нового помощника ──")
    st = stand()
    put_flag(st)
    got = run(st, launch("проба-один"))
    # Код и текст одной проверкой: python без файла механизма тоже отвечает
    # кодом 2, и «отказ» без своих слов — не отказ хука.
    check("флаг стоит — отказ кодом 2 своими словами «ждёт ротации… в очереди»",
          (2, True, True),
          (got.returncode, REFUSAL in got.stderr, "в очереди" in got.stderr))
    check("отказ велит не повторять запуск и не делать задачу самой (R-13)", True,
          "не повторяй" in got.stderr and "не делай" in got.stderr)
    check("отказ велит отвечать владельцу в канал: флаг ротации не глушит владельца (R-14)", True,
          "отвечай ему в канал" in got.stderr)
    rows = queue(st)
    check("в очереди ровно одна строка", 1, len(rows))
    row = rows[0] if rows else {}
    check("строка несёт description", "проба-один", row.get("description"))
    check("строка несёт subagent_type", "harness-worker", row.get("subagent_type"))
    check("строка несёт model", "sonnet", row.get("model"))
    check("строка несёт prompt целиком", True, "проба-один: сделай дело" in str(row.get("prompt")))
    check("строка несёт часть из метки поручения", "Часть: hr.проба-очереди#2", row.get("часть"))
    check("строка несёт время", True, bool(row.get("время")))
    check("строка несёт сессию", SID, row.get("сессия"))
    check("строка несёт номер", 1, row.get("номер"))
    check("строка ещё не выпущена", None, row.get("выпущено"))
    check("отказ с постановкой в очередь оставил событие rotation_queued с outcome «refused»", True,
          traced(st, "rotation_queued", "refused"))

    run(st, launch("проба-два"))
    check("второй запуск — вторая строка, первая цела", ["проба-один", "проба-два"],
          [r.get("description") for r in queue(st)])
    got = run(st, launch("проба-один"))
    check("повтор того же поручения — отказ, но строка не задвоена (R-13)",
          (2, ["проба-один", "проба-два"]),
          (got.returncode, [r.get("description") for r in queue(st)]))

    print("── R-6: новое поручение законченному помощнику (SendMessage) — тоже в очередь ──")
    got = run(st, send_message("a0c57aae0ddba1100", "Теперь сделай ещё и вот это"))
    check("SendMessage при флаге — отказ своими словами", (2, True), (got.returncode, REFUSAL in got.stderr))
    last = queue(st)[-1] if queue(st) else {}
    check("строка SendMessage несёт to и message", ("a0c57aae0ddba1100", "Теперь сделай ещё и вот это"),
          (last.get("to"), last.get("message")))

    print("── флаг битый, но живой — всё равно флаг ──")
    st2 = stand()
    put_flag(st2, "{битый")
    got = run(st2, launch("при-битом"))
    check("битый флаг — отказ и строка очереди", (2, 1), (got.returncode, len(queue(st2))))
    check("у отказа при битом флаге свои слова", True, REFUSAL in got.stderr)

    print("── ЗДОРОВАЯ ПОЛОВИНА: флага нет — работа как раньше ──")
    st3 = stand()
    got = run(st3, launch("без-флага"))
    check("флага нет — пропуск", 0, got.returncode)
    check("флага нет — очереди нет", 0, len(queue(st3)))
    got = run(st3, send_message("a0c57aae0ddba1100", "продолжай"))
    check("флага нет — SendMessage проходит", 0, got.returncode)

    print("── R-4: флаг другой сессии — пропуск со следом ──")
    st4 = stand()
    put_flag(st4, session="ushedshaya-smena-0000")
    got = run(st4, launch("новая-смена"))
    check("флаг чужой сессии — пропуск, очереди нет", (0, 0), (got.returncode, len(queue(st4))))
    check("пропуск по чужому флагу оставил след rotation_flag_foreign", True,
          traced(st4, "rotation_flag_foreign"))

    print("── R-5: флаг протух (сторож не освежал 2 часа) — пропуск со следом ──")
    st5 = stand()
    put_flag(st5, age_sec=7200)
    got = run(st5, launch("при-протухшем"))
    check("протухший флаг — пропуск, очереди нет", (0, 0), (got.returncode, len(queue(st5))))
    check("протухший флаг оставил след rotation_flag_stale", True, traced(st5, "rotation_flag_stale"))
    check("след rotation_flag_stale — с outcome «error» (флаг брошен сторожем — беда, не пропуск)", True,
          traced(st5, "rotation_flag_stale", "error"))
    fail_open = st5["log"] / "guard_exceptions.log"
    check("протухший флаг записан в guard_exceptions.log (log_fail_open)", True,
          fail_open.exists() and "протух" in fail_open.read_text(encoding="utf-8"))

    print("── БОЛЬНОЙ СЛУЧАЙ копии сети 12.11.2026: управляющий, начатый до ротации, запускает исполнителей ──")
    # Смена ждала ротацию 69+ мин: управляющий проходил хук и запускал новых
    # исполнителей, «идущих помощников» всегда было ≥ 1. Новые запуски при флаге
    # отказаны и ему; идущих он доводит (SendMessage своему исполнителю проходит).
    # Это путь без преемника: ротация там ждёт помощников (ROTATE_SUCCESSOR=0).
    st["env"]["ROTATE_SUCCESSOR"] = "0"
    before = len(queue(st))
    got = run(st, launch("исполнитель-управляющего", agent_id="a0c57aae0ddba1100"))
    check("БОЛЬНОЙ СЛУЧАЙ: запуск из управляющего при флаге — отказ кодом 2", 2, got.returncode)
    check("отказ управляющему велит довести идущее и остановиться", True,
          "доведи" in got.stderr and "остановись" in got.stderr)
    check("запуск управляющего лёг строкой в очередь преемника", before + 1, len(queue(st)))
    check("строка управляющего называет, от кого она", "a0c57aae0ddba1100",
          (queue(st)[-1] if queue(st) else {}).get("от"))
    check("отказ управляющему оставил след rotation_queue_lead_refused с outcome «refused»", True,
          traced(st, "rotation_queue_lead_refused", "refused"))
    lead_msg = {**send_message("a77e0c0de0000001", "продолжай с шага 3"),
                "agent_id": "a0c57aae0ddba1100", "agent_type": "harness-lead"}
    before = len(queue(st))
    got = run(st, lead_msg)
    check("SendMessage управляющего своему исполнителю — пропуск (идущее доводится), очередь не растёт",
          (0, before), (got.returncode, len(queue(st))))
    check("пропуск управляющего оставил след rotation_queue_lead_pass", True,
          traced(st, "rotation_queue_lead_pass"))
    check("след rotation_queue_lead_pass — с outcome «ok»", True, traced(st, "rotation_queue_lead_pass", "ok"))
    worker_msg = {**send_message("a77e0c0de0000002", "сделай ещё"),
                  "agent_id": "a1511aa2c0ffee001", "agent_type": "harness-worker"}
    got = run(st, worker_msg)
    check("SendMessage из исполнителя при флаге — отказ и строка", (2, before + 1),
          (got.returncode, len(queue(st))))
    before = len(queue(st))
    got = run(st, launch("запуск-исполнителя", agent_id="a1511aa2c0ffee001", agent_type="harness-worker"))
    check("запуск из помощника другого типа при флаге — отказ и строка", (2, before + 1),
          (got.returncode, len(queue(st))))

    print("── находка копии сети 12.11 (б): смена говорит идущему помощнику «доведи и остановись» ──")
    st10 = stand()
    put_flag(st10)
    got = run(st10, send_message("lead-abc", "что-то новое"))
    check("отказ смене называет служебную дверь «[ротация] доведи и остановись»", (2, True),
          (got.returncode, "[ротация] доведи и остановись" in got.stderr))
    queued = len(queue(st10))
    got = run(st10, send_message("lead-abc", "[ротация] доведи и остановись: новых не запускай, отчитайся"))
    check("служебное «[ротация] доведи и остановись» помощнику — пропуск", 0, got.returncode)
    check("служебное сообщение не лежит невыпущенным в очереди преемника", (1, 0),
          (len(queue(st10)) - queued,
           sum(1 for r in queue(st10) if not r.get("выпущено") and str(r.get("message", "")).startswith("[ротация]"))))
    check("служебное сообщение оставило след rotation_stop_message", True,
          traced(st10, "rotation_stop_message", "ok"))
    got = run(st10, send_message("lead-abc", "[ротация] доведи и остановись — и ещё вот это сделай"))
    check("второе служебное тому же помощнику — отказ без строки очереди (дверь одна на помощника)",
          (2, queued + 1), (got.returncode, len(queue(st10))))
    check("отказ повторному служебному не говорит «задача в очереди»", (True, False),
          ("уже отправлено" in got.stderr, "Задача в очереди" in got.stderr))
    check("отказ повторному служебному оставил след rotation_stop_repeat", True,
          traced(st10, "rotation_stop_repeat", "refused"))
    got = run(st10, send_message("lead-def", "[ротация] доведи и остановись"))
    check("служебное другому помощнику — пропуск", 0, got.returncode)
    got = run(st10, send_message("lead-xyz", "Пожалуйста: [ротация] доведи и остановись"))
    check("слова двери не в начале сообщения — не служебное, отказ", 2, got.returncode)

    before = len(queue(st))
    got = run(st, {"hook_event_name": "PreToolUse", "tool_name": "Bash", "session_id": SID,
                   "tool_input": {"command": "ls"}})
    check("чужой инструмент своей сессии при живом флаге — пропуск, очередь не растёт", (0, before),
          (got.returncode, len(queue(st))))

    print("── M-01: флаг исчез между проверками (сторож снял его) — пропуск, очереди нет ──")
    st9 = stand()
    code = hook_with_vanished_flag(st9, launch("флаг-исчез"))
    check("hook() при state() «нет» — пропуск (0), очередь не создана", (0, False),
          (code, (st9["state"] / QUEUE).exists()))

    print("── R-13: выпуск очереди преемнику — пометка только после доставки ──")
    total = len(queue(st))
    got = run(st, None, "--release")
    check("выпуск — код 0", 0, got.returncode)
    check("преемник получает задачи списком", True,
          "проба-один" in got.stdout and "проба-два" in got.stdout)
    check("список называет часть задачи", True, "hr.проба-очереди#2" in got.stdout)
    listed = numbers(got.stdout)
    check("список пронумерован по всем невыпущенным (список не пуст)", (True, total), (bool(listed), len(listed)))
    check("--release сам НЕ помечает (доставка ещё не подтверждена)", True,
          bool(queue(st)) and not any(r.get("выпущено") for r in queue(st)))
    again = run(st, None, "--release")
    check("доставка не подтверждена — второй выпуск печатает те же задачи", (True, listed),
          (bool(listed), numbers(again.stdout)))
    got = run(st, None, "--mark", *listed)
    check("--mark — код 0", 0, got.returncode)
    rows = queue(st)
    check("после пометки записи НЕ удалены (очередь не пуста)", (True, total), (total > 0, len(rows)))
    check("после пометки каждая запись помечена «выпущено»", True,
          bool(rows) and all(r.get("выпущено") for r in rows))
    check("prompt в файле сохранён после выпуска", True,
          bool(rows) and "проба-один: сделай дело" in str(rows[0].get("prompt")))
    again = run(st, None, "--release")
    check("после пометки выпуск пуст — задача не уходит преемнику дважды", ("", 0),
          (again.stdout.strip(), again.returncode))
    got = run(st3, None, "--release")
    check("выпуск без очереди — пусто, код 0", ("", 0), (got.stdout.strip(), got.returncode))

    print("── R-17: пачка запусков и выпуск одновременно — ни одна строка не теряется ──")
    st6 = stand()
    put_flag(st6)
    procs = []
    for n in range(8):
        procs.append(subprocess.Popen([sys.executable, str(GUARD)], env=st6["env"], stdin=subprocess.PIPE,
                                      stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, text=True))
        if n == 3:
            procs.append(subprocess.Popen([sys.executable, str(GUARD), "--release"], env=st6["env"],
                                          stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                          stderr=subprocess.DEVNULL))
    payloads = iter(json.dumps(launch(f"пачка-{n}"), ensure_ascii=False) for n in range(8))
    for proc in procs:
        if proc.stdin:
            try:
                proc.stdin.write(next(payloads))
                proc.stdin.close()
            except BrokenPipeError:
                pass    # механизма нет — python вышел, не читая; судит счёт строк ниже
    for proc in procs:
        proc.wait(timeout=60)
    check("8 параллельных запусков при выпуске — 8 строк очереди",
          sorted(f"пачка-{n}" for n in range(8)), sorted(r.get("description", "") for r in queue(st6)))

    print("── R-1: путь по умолчанию — туда, куда пишет пользователь агента ──")
    clean = {k: v for k, v in os.environ.items()
             if k not in ("HARNESS_PANEL_STATE", "STATE_DIR", "PANEL_STATE_DIR", "HARNESS_INSTALL_CONF",
                          "HARNESS_HOME", "LOG_DIR")}
    where = subprocess.run([sys.executable, str(GUARD), "--where"], env=clean, capture_output=True,
                           text=True, timeout=CALL_LIMIT_S)
    folder = Path(where.stdout.strip()) if where.returncode == 0 and where.stdout.strip() else None
    expected = subprocess.run([sys.executable, "-c", "import sys; sys.path.insert(0, sys.argv[1]); "
                               "import config; print(config.panel_state_dir())", str(LIB)],
                              env=clean, capture_output=True, text=True, timeout=CALL_LIMIT_S).stdout.strip()
    check("--where без окружения называет каталог состояния панели (config.panel_state_dir)",
          expected or "config молчит", str(folder) if folder else f"нет ответа (код {where.returncode})")
    check("пользователь агента может писать в каталог флага по умолчанию", True,
          bool(folder) and folder.is_dir() and os.access(folder, os.W_OK))

    print("── R-14: флаг ротации входящих владельца не держит, держит только пауза ──")
    st7 = stand()

    def holds(st_: dict) -> tuple[int, str]:
        got_ = subprocess.run([sys.executable, str(PAUSE), "--holds-inbox"], env=st_["env"],
                              capture_output=True, text=True, timeout=CALL_LIMIT_S)
        return got_.returncode, got_.stdout.strip()

    check("pause.py есть по раскладке", True, PAUSE.is_file())
    code, _ = holds(st7)
    check("ни паузы, ни флага — входящие не держатся (код 1)", 1, code)
    put_flag(st7)
    code, word = holds(st7)
    check("живой флаг ротации без паузы — входящие не держатся (код 1)", (1, ""), (code, word))
    idle = subprocess.run([sys.executable, str(PAUSE), "--идёт-ли"], env=st7["env"],
                          capture_output=True, text=True, timeout=CALL_LIMIT_S)
    check("--идёт-ли при одном флаге ротации — паузы нет, как раньше (код 1)", 1, idle.returncode)
    put_flag(st7, age_sec=7200)
    code, _ = holds(st7)
    check("протухший флаг входящих не держит (код 1)", 1, code)
    st8 = stand()
    put_flag(st8)
    subprocess.run([sys.executable, str(PAUSE), "--поставить", "проба", "--кто", "владелец"],
                   env=st8["env"], capture_output=True, text=True, timeout=CALL_LIMIT_S)
    code, word = holds(st8)
    check("пауза владельца при живом флаге ротации — входящие держатся (код 0, слово «пауза»)", (0, True), (code, "пауза" in word))
    held = ""
    if DISPATCHER.is_file():
        text = demon_parts.inline(SCRIPTS.parent, "scripts/tg-dispatcher.sh")
        match = re.search(r"^pauza_derzhit\(\) \{.*?^\}", text, re.MULTILINE | re.DOTALL)
        held = match.group(0) if match else ""
    check("тело pauza_derzhit в диспетчере найдено", True, bool(held))
    check("диспетчер спрашивает --holds-inbox, а не только паузу", True, "--holds-inbox" in held)

    print("── С9-D: письма дорабатывающей идут адресату, новый запуск — в очередь ──")
    # Находка sample-35-rotation-queue-resume-undeliverable: SendMessage дорабатывающей своему
    # помощнику ложился в очередь преемника, а преемник id не знает («No transcript found»).
    st11 = stand()
    st11["env"]["ROTATE_SUCCESSOR"] = "1"
    put_flag(st11)
    flag = json.loads((st11["state"] / FLAG).read_text(encoding="utf-8"))
    (st11["state"] / FLAG).write_text(json.dumps({**flag, "этап": "дорабатывает", "tmux": "agent-old-1"},
                                                 ensure_ascii=False), encoding="utf-8")
    transcript = st11["root"] / "projects" / f"{SID}.jsonl"
    (transcript.parent / SID / "subagents").mkdir(parents=True)
    transcript.write_text("", encoding="utf-8")
    (transcript.parent / SID / "subagents" / "agent-a0wnhe1per0001.meta.json").write_text(
        json.dumps({"toolUseId": "toolu_own"}), encoding="utf-8")

    def own(to: str) -> dict:
        return {**send_message(to, "Продолжай: допиши пробу"), "transcript_path": str(transcript)}

    got = run(st11, own("a0wnhe1per0001"))
    check("дорабатывающая → свой помощник (meta в её каталоге): код 0, очередь пуста",
          (0, 0), (got.returncode, len(queue(st11))))
    check("пропуск письма оставил след rotation_queue_letter_pass «ok»", True,
          traced(st11, "rotation_queue_letter_pass", "ok"))
    # 22–26.12: восемь писем соседним сессиям и самому преемнику вернулись преемнику же с
    # просьбой «отправь заново». Чужой id CLI отклонит сам и сразу — отправитель это увидит.
    for name, to in (("соседняя сессия по имени", "project-b6"),
                     ("преемник по имени", "Восстановление сессии по STATE.md"),
                     ("чужой id (meta нет)", "a0therhe1per0002")):
        got = run(st11, own(to))
        check(f"дорабатывающая → {name}: код 0, очередь пуста", (0, 0), (got.returncode, len(queue(st11))))
    got = run(st11, {**launch("новый-из-дорабатывающей"), "transcript_path": str(transcript)})
    check("Agent из дорабатывающей — по-прежнему отказ и строка очереди", (2, 1),
          (got.returncode, len(queue(st11))))
    got = run(st11, own("uds:/tmp/claude-peer.sock"))
    check("адрес uds: в очередь не кладётся: код 0, очередь не растёт", (0, 1),
          (got.returncode, len(queue(st11))))
    st12 = stand()
    st12["env"]["ROTATE_SUCCESSOR"] = "0"
    put_flag(st12)
    (st12["state"] / FLAG).write_text(json.dumps({**flag, "этап": "ждёт"}, ensure_ascii=False), encoding="utf-8")
    got = run(st12, own("a0wnhe1per0001"))
    check("этап «ждёт»: новое поручение своему помощнику — по-прежнему очередь (R-6)", (2, 1),
          (got.returncode, len(queue(st12))))
    got = run(st12, own("uds:/tmp/claude-peer.sock"))
    check("этап «ждёт»: адрес uds: в очередь не кладётся", (0, 1), (got.returncode, len(queue(st12))))
    check("выпуск письма называет смену помощника: преемнику он недоступен", True,
          f"a0wnhe1per0001 (помощник смены {SID[:8]}: другой смене недоступен) — возобновление, "
          in run(st12, None, "--release").stdout)

    print("── ротация с преемником помощников не ждёт: их работа идёт на любом этапе ──")
    # 18–21.12: 15 запусков управляющих легли в очередь, смена перезапускала их руками, а
    # управляющий оставался без исполнителя. Преемнику чужой исполнитель не нужен.
    for stage in ("идёт", "дорабатывает"):
        st13 = stand()
        st13["env"]["ROTATE_SUCCESSOR"] = "1"
        put_flag(st13)
        (st13["state"] / FLAG).write_text(json.dumps({**flag, "этап": stage}, ensure_ascii=False), encoding="utf-8")
        got = run(st13, launch("исполнитель", agent_id="a0c57aae0ddba1100"))
        check(f"этап «{stage}»: управляющий запускает исполнителя — код 0, очередь пуста", (0, 0),
              (got.returncode, len(queue(st13))))
        got = run(st13, own("a0wnhe1per0001"))
        check(f"этап «{stage}»: слово своему помощнику — код 0, очередь пуста", (0, 0),
              (got.returncode, len(queue(st13))))
        got = run(st13, launch("новая задача смены"))
        check(f"этап «{stage}»: новый запуск самой смены — отказ и строка очереди", (2, 1),
              (got.returncode, len(queue(st13))))

    print("── срок доработки: после ROTATE_FINISHING_MAX_MIN управляющий новых не запускает ──")
    # Живой случай: 694 минуты доработки, следующая ротация ждала её закрытия, окно
    # преемника доросло до 82 %.
    def finishing_stand(minutes: int, **fields) -> dict:
        made = stand()
        made["env"] |= {"ROTATE_SUCCESSOR": "1", "ROTATE_FINISHING_MAX_MIN": "360"}
        put_flag(made)
        since = int(time.time()) - minutes * 60
        (made["state"] / FLAG).write_text(json.dumps(
            {**flag, "этап": "дорабатывает", "с_доработки": since, **fields}, ensure_ascii=False), encoding="utf-8")
        return made

    lead_launch = launch("исполнитель", agent_id="a0c57aae0ddba1100")
    st14 = finishing_stand(350)
    got = run(st14, lead_launch)
    check("дорабатывает 350 мин из 360: управляющий запускает — код 0, очередь пуста", (0, 0),
          (got.returncode, len(queue(st14))))
    st15 = finishing_stand(361)
    got = run(st15, lead_launch)
    check("дорабатывает 361 мин из 360: запуск управляющего — отказ и строка очереди", (2, 1),
          (got.returncode, len(queue(st15))))
    check("отказ по сроку называет срок и велит довести идущих", True,
          "360 мин" in got.stderr and "доведи" in got.stderr)
    got = run(st15, {**send_message("a77e0c0de0000001", "продолжай с шага 3"),
                     "agent_id": "a0c57aae0ddba1100", "agent_type": "harness-lead"})
    check("после срока слово управляющего идущему исполнителю проходит", (0, 1),
          (got.returncode, len(queue(st15))))
    st16 = finishing_stand(361, этап="идёт")
    got = run(st16, lead_launch)
    check("срок судит только этап «дорабатывает»", (0, 0), (got.returncode, len(queue(st16))))

    print("── стоп-приказ старой смены преемнику не уходит ни в одном случае ──")
    stop = "[ротация] доведи и остановись"
    # Одно служебное слово на помощника — правило ожидания; с преемником письма не держатся вовсе.
    for name, target, successor, stage, second in (
            ("помощник по имени", "lead-abc", "1", "дорабатывает", 0),
            ("чужой id", "a0therhe1per0002", "1", "дорабатывает", 0),
            ("ROTATE_SUCCESSOR=0", "a0wnhe1per0001", "0", "ждёт", 2)):
        made = finishing_stand(5, этап=stage)
        made["env"]["ROTATE_SUCCESSOR"] = successor
        codes = [run(made, own(target) | {"tool_input": {"to": target, "message": text}}).returncode
                 for text in (stop, f"{stop}: повтор")]
        check(f"{name}: первый стоп проходит, второй — код {second}, преемнику — ничего", ([0, second], ""),
              (codes, run(made, None, "--release").stdout.strip()))
    made = finishing_stand(5, этап="ждёт")
    made["env"]["ROTATE_SUCCESSOR"] = "0"
    worker_stop = {**send_message("a77e0c0de0000003", stop), "agent_id": "a1511aa2c0ffee001",
                   "agent_type": "harness-worker"}
    codes = [run(made, worker_stop).returncode for _ in range(2)]
    check("стоп от помощника старой смены: первый проходит, второй отказан, преемнику — ничего", ([0, 2], ""),
          (codes, run(made, None, "--release").stdout.strip()))

    print("── справка сторожей каталога ──")
    # Ввод открыт и пуст: без ветки справки хук ждёт его до предела вызова.
    # guard_bash.py судит своя проба; *_cases.py и guard_forks.py — части проб, их хуком не зовут.
    made = stand()
    hooks = {p.name: p for p in sorted(HERE.glob("*.py")) if not p.name.startswith("test_") and not p.name.endswith("_cases.py") and p.name not in ("guard_bash.py", "guard_forks.py")}
    hooks["rotation_queue_guard.py"] = GUARD
    check("список сторожей собран", True, len(hooks) > 1)
    started = {name: subprocess.Popen([sys.executable, str(path), "--help"], env=made["env"], text=True,
                                      stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
               for name, path in hooks.items()}
    deadline = time.time() + HELP_LIMIT_S
    for name, process in started.items():
        try:
            code = process.wait(max(0.1, deadline - time.time()))
        except subprocess.TimeoutExpired:
            process.kill()
            code = "завис"
        first = next((line for line in process.stdout.read().splitlines() if line.strip()), "")
        doc = (ast.get_docstring(ast.parse(hooks[name].read_text(encoding="utf-8"))) or "").splitlines()
        check(f"{name} --help печатает справку, не ожидая ввода", (0, doc[0] if doc else "нет справки"), (code, first))
    put_flag(made)
    empty = subprocess.run([sys.executable, str(GUARD)], env=made["env"], stdin=subprocess.DEVNULL,
                           capture_output=True, text=True, timeout=HELP_LIMIT_S)
    check("пустой ввод при флаге — код 0 сразу", 0, empty.returncode)

    print("── регистрация хука ──")
    blocks = []
    if SETTINGS:
        data = json.loads(SETTINGS.read_text(encoding="utf-8"))
        blocks = [(set(m.get("matcher", "").split("|")), [h.get("command", "") for h in m.get("hooks", [])])
                  for m in data.get("hooks", {}).get("PreToolUse", [])]
    check("в настройках есть блок Agent|Task с хуками (список разобран, не пуст)", True,
          any({"Agent", "Task"} <= names and cmds for names, cmds in blocks))
    check("rotation_queue_guard.py зарегистрирован на Agent, Task и SendMessage", True,
          any({"Agent", "Task", "SendMessage"} <= names and any("rotation_queue_guard.py" in c for c in cmds)
              for names, cmds in blocks))

    print(f"\nОЧЕРЕДЬ НА ВРЕМЯ РОТАЦИИ: проверок {checked}, неудач {failed}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
