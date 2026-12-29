#!/usr/bin/env python3
"""Проба замера окон аккаунтов экраном /usage (scripts/lib/account_usage.py).

Экраны scripts/fixtures/account-usage сняты с Claude Code 2.1.354 (22.12.2026):
debug-403 и debug-401 — строки журнала CLI неоплаченного профиля и негодного ключа,
debug-paid — оплаченного. reply-403-account — ответ CLI из потока демонов 11.11.2026, когда
сервер отказал самому аккаунту; reply-403-network — тот же CLI против заглушки, отдавшей
403 страницей HTML. weekly-only — настоящий аккаунт без 5-часового окна; both-windows и no-limits —
тот же CLI против местной заглушки сервера; cache-share — он же после одного ответа модели:
в расходе сессии стоит доля кэша, процент не из лимитов. weekly-2x-next-year — живой экран
с удвоенным лимитом в заголовке недели, а сброс в следующем году назван вместе с годом.

Что ловится:
  - неузнанный экран стал нулём, а не «нет замера»; раздел, который не разобран,
    выдан за «окна у аккаунта нет» и стёр прежнюю цифру;
  - процент вне разделов лимитов (доля кэша) сорвал замер;
  - удачный /usage снял отказ по лимиту, которого экран не показывает;
  - у копии с выключенным замером статус изменился;
  - сброс без даты или через Новый год посчитан неверно;
  - замер пошёл при ключе 0 или чаще периода; у действующего аккаунта период свой,
    и после перехода он не сменился;
  - зависший или просящий вход CLI остановил остальных, получил нажатие, стёр
    прежние цифры или остался жить;
  - не оплачен, вход истёк, замер сорвался и «окна нет» смешаны: экран «No usage
    limits» у них один (снято 22.12: настоящий неоплаченный профиль и негодный ключ);
  - сетевой 403 (прокси, блок региона) или 403 при медленном quota_check выдан за
    «не оплачен»; 403 двоим или действующему не признан сетью;
  - неоплаченному оставлены старые проценты; весть не одна, ушла по первому отказу
    или о том, кто и прежде не был виден оплаченным;
  - остатки убитого прохода лежат в /tmp или вместе с ними убрано чужое;
  - возраст замера и сорванная попытка не дошли до ответа коннектора;
  - профиль без ключа замерен ключом запуска (чужие цифры под его именем);
  - ключ попал в доводы процесса, вывод или файл замеров; вход смены тронут;
  - tmux замера остался жить или встал на сокет агента;
  - профиль без свежего замера назван свободным;
  - «окна 5 часов у аккаунта нет» и «окно есть, замера нет» смешаны.

Модель подставная (CLAUDE_BIN), носитель claude-run.sh и tmux настоящие.
Двери мутаций: ACCOUNT_USAGE_UNDER_TEST, ACCOUNT_STATUS_UNDER_TEST.

    python3 scripts/test_account_usage.py
Код возврата: 0 — все случаи прошли, 1 — есть упавший.
"""
import datetime as dt
import hashlib
import importlib.util
import json
import os
import re
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from unittest import mock
from zoneinfo import ZoneInfo

HERE = Path(__file__).resolve().parent
USAGE = Path(os.environ.get("ACCOUNT_USAGE_UNDER_TEST") or HERE / "lib" / "account_usage.py")
STATUS = Path(os.environ.get("ACCOUNT_STATUS_UNDER_TEST") or HERE / "lib" / "account_status.py")
CONNECTOR = HERE.parent / "harness" / "panel" / "mcp_connector.py"
FIXTURES = HERE / "fixtures" / "account-usage"
TZ = ZoneInfo("Asia/Qostanay")
SHOT = dt.datetime(2026, 12, 22, 10, 55, tzinfo=TZ).timestamp()

failed = total = 0


def case(name, ok, got=""):
    global failed, total
    total += 1
    failed += not ok
    print(f"  {'ок  ' if ok else 'ПЛОХО'} {name}" + ("" if ok else f": получили {got!r}"))


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def at(*parts):
    return int(dt.datetime(*parts, tzinfo=TZ).timestamp())


def screen(name):
    return (FIXTURES / f"{name}.txt").read_text()


def breakages(text):
    """Экран с обоими окнами, где CLI переписал по одной строке."""
    week = text.index("  Current week (all models)")
    return {"сброс другими словами": text.replace("Resets 12:50pm", "Resets in 2h"),
            "заголовок раздела другой": text.replace("Current session", "Current 5-hour window"),
            "процент другими словами": text.replace("42% used", "42.5 % consumed"),
            "процент недели другими словами": text.replace("63% used", "63.5 % consumed"),
            "раздел недели пропал": text[:week] + text[text.index("  Other limits"):],
            "процент без раздела": text.replace("  Current session\n", ""),
            "верх экрана срезан": text[text.index("  Current week (all models)"):]}


def parse_cases(usage):
    print("── разбор снятых экранов ──")

    def parse(text, now=SHOT):
        got = usage.parse_screen(text, now)
        return got if isinstance(got, tuple) else (got, "")
    both, week = screen("both-windows"), screen("weekly-only")
    full = {"five_hour": [42, at(2026, 12, 22, 12, 50)], "seven_day": [63, at(2026, 12, 25, 10, 30)]}
    got = parse(both)
    case("оба окна: проценты и сбросы", got == (full, ""), got)
    got = parse(week)
    case("план без 5 часов: только неделя, экран разобран целиком", got == ({"seven_day": [1, at(2026, 12, 26)]}, ""), got)
    cached, evening = screen("cache-share"), at(2026, 12, 22, 18, 22)
    late = {"five_hour": [42, at(2026, 12, 22, 20, 18)], "seven_day": [11, at(2026, 12, 26, 0, 8)]}
    got = parse(cached, evening)
    case("доля кэша в расходе сессии замеру не мешает", got == (late, ""), got)
    for old, key in (("42% used", "five_hour"), ("11% used", "seven_day")):
        got = parse(cached.replace(old, "7% of the limit"), evening)
        case(f"рядом с долей кэша неузнанный процент {key} срывает замер", key not in got[0] and bool(got[1]), got)
    for name, text in (("«нет лимитов»", screen("no-limits")), ("чужой экран", "Please run /login\n❯ ")):
        got = parse(text)
        case(f"{name} — окон нет и причина названа, не ноль", got[0] == {} and bool(got[1]), got)
    for name, text in breakages(both).items():
        got = parse(text)
        case(f"{name} — экран не разобран, а не «окна нет»", bool(got[1]), got)
    got = parse(both.replace("42% used", "42.5% used"))
    case("дробный процент читается целиком, а не как 5", got == ({**full, "five_hour": [42.5, full["five_hour"][1]]}, ""), got)
    got = parse(both.replace("42% used", "1.42.5% used"))
    case("число с лишней точкой — процент не узнан", "five_hour" not in got[0] and bool(got[1]), got)
    renamed = both.replace("Current session", "Session window")
    for line in ("42 percent used", "42% of the limit", "42%"):
        got = parse(renamed.replace("42% used", line))
        case(f"«{line}» под новым заголовком — замер сорвался, а не «окна нет»", bool(got[1]), got)
    other = both.replace("Current week (all models)", "Current week (Opus)")
    got = parse(other)
    case("неделя одной модели не выдана за общую", "seven_day" not in got[0] and bool(got[1]), got)
    extra = "  Current week (Opus)\n  ███   9% used\n  Resets Dec 25, 10:30am (Asia/Qostanay)\n\n"
    got = parse(both.replace("  Other limits", extra + "  Other limits"))
    case("неделя одной модели рядом с общей разбору не мешает", got == (full, ""), got)
    got = parse(both.replace("12:50pm", "1am"), at(2026, 12, 22, 23, 0))[0].get("five_hour")
    case("время без даты после полуночи — завтра", got == [42, at(2026, 12, 23, 1)], got)
    got = parse(week.replace("Dec 26, 12am", "Jan 2, 12am"), at(2026, 12, 29))[0].get("seven_day")
    case("сброс через Новый год", got == [1, at(2027, 1, 2)], got)
    promo, moment = screen("weekly-2x-next-year"), at(2026, 12, 27, 16, 28)
    got = parse(promo, moment)
    case("настоящий экран «· 2x», сброс назван с годом", got == ({"seven_day": [51, at(2027, 1, 2)]}, ""), got)
    for name, line in (("с прошедшим годом", "Jan 2, 2026, 12am"), ("с далёким годом", "Jan 2, 2028, 12am"),
                       ("с годом другого вида", "Jan 2 '27, 12am")):
        got = parse(promo.replace("Jan 2, 2027, 12am", line), moment)
        case(f"сброс {name} — беда, а не выдуманное число", got[0] == {} and bool(got[1]), got)
    got = parse(week.replace("Dec 26, 12am", "Mar 2, 12am"))
    case("сброс дальше длины окна — не узнан", got[0] == {} and bool(got[1]), got)


FAKE_CLAUDE = r'''#!/usr/bin/env python3
import hashlib, json, os, signal, sys, termios, time
key = os.environ.get("CLAUDE_CODE_OAUTH_TOKEN", "")
with open(os.environ["PROBE_CALLS"], "a") as fh:
    fh.write(json.dumps({"key": hashlib.sha256(key.encode()).hexdigest()[:8], "argv": sys.argv[1:],
                         "in_argv": bool(key) and key in " ".join(sys.argv), "cwd": os.listdir("."),
                         "home": os.environ.get("CLAUDE_CONFIG_DIR", ""), "tmux": os.environ.get("TMUX", "")}) + "\n")
if "-p" in sys.argv:                # уточнение отказа: ответ сервера на /v1/messages
    reply = json.loads(os.environ.get("PROBE_REPLIES", "{}")).get(key[-2:])
    if reply:
        print(open(os.path.join(os.environ["PROBE_SCREENS"], reply)).read())
    sys.exit(1 if reply else 0)
mode = json.loads(os.environ.get("PROBE_MODES", "{}")).get(key[-2:])
asked = 0
if mode:
    for sig in (signal.SIGHUP, signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, signal.SIG_IGN)
    open(os.environ["PROBE_CALLS"] + ".pids", "a").write(f"{os.getpid()}\n")
    attrs = termios.tcgetattr(0)
    attrs[3] &= ~termios.ECHO
    termios.tcsetattr(0, termios.TCSANOW, attrs)
    if mode == "dialog":            # строка ввода мелькнула, потом её закрыл вопрос
        print("❯ ", flush=True)
        time.sleep(1.2)
    print("\033[2J\033[HSelect login method:\n❯ 1. Claude account", flush=True)
    for line in sys.stdin:
        open(os.environ["PROBE_CALLS"] + ".pressed", "a").write(key[-2:] + repr(line))
    while True:
        time.sleep(1)
print("❯ ", end="", flush=True)
for line in sys.stdin:
    if "/usage" in line:
        asked += 1
        log = json.loads(os.environ.get("PROBE_LOGS", "{}")).get(key[-2:])
        if log and "--debug-file" in sys.argv:
            text = open(os.path.join(os.environ["PROBE_SCREENS"], log)).read()
            open(sys.argv[sys.argv.index("--debug-file") + 1], "w").write(text)
        name = json.loads(os.environ.get("PROBE_SHOWN", "{}")).get(key[-2:]) or (
            "bad" if log or key.endswith("k3") else "good")
        if key[-2:] in os.environ.get("PROBE_SLOW", "") and asked > 1:    # ответ quota_check пришёл позже
            name = "good"
        print(open(os.path.join(os.environ["PROBE_SCREENS"], name)).read() + "\n❯ ", end="", flush=True)
'''


def fresh_screen():
    """Снятый экран с живыми сроками: постоянная дата через неделю стала бы прошлой."""
    now = dt.datetime.now(TZ)
    clock = lambda t: t.strftime("%I:%M%p").lstrip("0").lower()  # noqa: E731
    week = now + dt.timedelta(days=3)
    return (screen("both-windows").replace("12:50pm", clock(now + dt.timedelta(hours=2)))
            .replace("Dec 25, 10:30am", f"{week:%b} {week.day}, {clock(week)}"))


def stand(tmp):
    dirs = {n: tmp / n for n in ("account", "panel", "secrets", "logs", "proc", "screens", "bin", "t")}
    for d in dirs.values():
        d.mkdir()
    (dirs["logs"] / "demon-stream").mkdir()
    profiles = []
    for n in ("p1", "p2", "p3", "p4"):
        key = f"stend-{n.replace('p', 'k')}"
        if n != "p4":
            (dirs["secrets"] / f"key-{n}").write_text(key + "\n")
        profiles.append({"имя": n, "подпись": n, "орг": f"org-{n}", "ключ": f"key-{n}",
                         "отпечаток": hashlib.sha256(key.encode()).hexdigest()[:8]})
    (dirs["account"] / "profiles.json").write_text(json.dumps({"профили": profiles}))
    (dirs["account"] / "state.json").write_text(json.dumps({"идёт": "p1", "запуск": "p1"}))
    (dirs["panel"] / "лимиты-подписки.json").write_text(json.dumps(
        {"sessions": {"s-1": {"ts": time.time(), "measured_ts": time.time(), "rate_limits": {
            "seven_day": {"used_percentage": 1, "resets_at": int(time.time()) + 86400}}}}}))
    (dirs["screens"] / "good").write_text(fresh_screen())
    (dirs["screens"] / "bad").write_text(screen("no-limits"))
    for name in ("debug-403", "debug-401"):
        (dirs["screens"] / name).write_text(screen(f"{name}.log"))
    for name in ("reply-403-account", "reply-403-network"):
        (dirs["screens"] / name).write_text((FIXTURES / f"{name}.jsonl").read_text())
    sender = dirs["bin"] / "tg_send.sh"
    sender.write_text('printf "%s\\n" "$*" >> "$PROBE_CALLS.tg"; exit "${PROBE_TG_CODE:-0}"\n')
    claude = dirs["bin"] / "claude"
    claude.write_text(FAKE_CLAUDE)
    claude.chmod(0o755)
    prompt = tmp / "self_prompt.py"
    prompt.write_text("import sys\nopen(sys.argv[sys.argv.index('--в')+1],'w').write('Метка сборки: проба\\n')\n")
    alert = tmp / "alert.py"
    alert.write_text("")
    (tmp / "install.conf").write_text(
        f'PROJECT_NAME="Proba"\nLOG_DIR="{dirs["logs"]}"\nSECRETS_DIR="{dirs["secrets"]}"\n'
        f'PANEL_STATE_DIR="{dirs["panel"]}"\nSTATE_DIR="{tmp}"\nHEARTBEAT_DIR="{tmp}/hb"\n')
    os.environ.pop("CLAUDE_CODE_OAUTH_TOKEN", None)
    os.environ.update(HARNESS_INSTALL_CONF=str(tmp / "install.conf"), HARNESS_CONF=str(tmp / "harness.conf"),
                      HARNESS_ACCOUNT_DIR=str(dirs["account"]), LOG_DIR=str(dirs["logs"]),
                      SECRETS_DIR=str(dirs["secrets"]), PANEL_STATE_DIR=str(dirs["panel"]),
                      AGENT_PROC_ROOT=str(dirs["proc"]), AGENT_MAINPID="0", CLAUDE_BIN=str(claude),
                      SELF_PROMPT_PY=str(prompt), HARNESS_ALERT_TASK=str(alert),
                      PROBE_CALLS=str(tmp / "calls"), PROBE_SCREENS=str(dirs["screens"]),
                      TG_SEND=str(sender), TMPDIR=str(dirs["t"]), TMUX_TMPDIR=str(dirs["t"]),
                      ACCOUNT_USAGE_WAIT_S="20")
    return dirs


def conf(tmp, on):
    (tmp / "harness.conf").write_text(f'ACCOUNT_USAGE_MEASURE="{on}"\nACCOUNT_USAGE_PERIOD_MIN="60"\n'
                                      'ACCOUNT_USAGE_ACTIVE_PERIOD_MIN="15"\n')


def run_door():
    """Проход замера отдельным процессом: так видно всё, что он печатает."""
    return subprocess.run([sys.executable, "-c",
                           "import importlib.util as u, sys\n"
                           "sys.path.insert(0, sys.argv[1])\n"
                           "def load(n, p):\n"
                           "    s = u.spec_from_file_location(n, p); m = u.module_from_spec(s)\n"
                           "    sys.modules[n] = m; s.loader.exec_module(m); return m\n"
                           "usage = load('account_usage', sys.argv[2])\n"
                           "status = load('account_status', sys.argv[3])\n"
                           "usage.measure_due(status.collect)\n",
                           str(HERE / "lib"), str(USAGE), str(STATUS)],
                          capture_output=True, text=True, timeout=240)


def calls(tmp):
    path = tmp / "calls"
    return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []


def measure_cases(usage, status, tmp):
    print("── замер на стенде ──")
    dirs = stand(tmp)
    conf(tmp, 0)
    case("ключ 0: сроков нет", usage.due_profiles(status.collect(), time.time()) == [])
    usage.measure_due(status.collect)
    case("ключ 0: модель не звана", calls(tmp) == [], calls(tmp))
    (tmp / "harness.conf").write_text("")
    case("ключа нет вовсе — тоже выключено", usage.due_profiles(status.collect(), time.time()) == [])

    rows = {r["name"]: r for r in status.collect()["accounts"]}
    case("замер выключен — статус прежний: free без свежих цифр", rows["p2"]["status"] == "free", rows["p2"])
    conf(tmp, 1)
    # Процессов смены у стенда нет: она на p1, её запись — s-1 — названы на один этот снимок.
    real_sessions = status.live_sessions
    status.live_sessions = lambda *_: [{"role": "смена", "account": "p1", "session_id": "s-1"}]
    rows = {r["name"]: r for r in status.collect()["accounts"]}
    status.live_sessions = real_sessions
    case("без замера — unmeasured, не free", rows["p2"]["status"] == "unmeasured", rows["p2"]["status"])
    case("аккаунт со свежей строкой состояния измерен и без /usage", rows["p1"]["status"] == "active",
         rows["p1"]["status"])

    case("строка состояния без 5 часов отсутствия окна не доказывает: поле есть, процент null",
         rows["p1"].get("five_hour", {}).get("used_pct", "нет поля") is None, rows["p1"])

    before = (dirs["account"] / "state.json").read_text()
    due = usage.due_profiles(status.collect(), time.time())
    case("к замеру все: свежая строка состояния действующего /usage не заменяет", due == ["p1", "p2", "p3", "p4"], due)
    door = run_door()
    case("дверь замера: код 0", door.returncode == 0, door.stderr[-600:])
    made = calls(tmp)
    prints = [hashlib.sha256(f"stend-k{i}".encode()).hexdigest()[:8] for i in (1, 2, 3)]
    case("вызваны p1, p2 и p3 своими ключами; p4 без ключа не вызван", [c["key"] for c in made] == prints, made)
    case("ключа в доводах нет", bool(made) and not any(c["in_argv"] for c in made))
    case("--strict-mcp-config, без -p", bool(made) and all(
        "--strict-mcp-config" in c["argv"] and "-p" not in c["argv"] for c in made), made)
    case("рабочий каталог пуст", bool(made) and all(c["cwd"] == [] for c in made), made)
    case("каталог настроек свой и убран", bool(made) and all(
        c["home"] and c["home"] != os.path.expanduser("~/.claude") and not os.path.exists(c["home"])
        for c in made), made)
    sockets = [c["tmux"].split(",")[0] for c in made]
    case("tmux на своём сокете и погашен", bool(sockets) and all(
        s and os.path.basename(s) != "default"
        and subprocess.run(["tmux", "-S", s, "ls"], capture_output=True).returncode for s in sockets), sockets)
    case("сокет у каждого профиля свой и удалён", len(set(sockets)) == len(made)
         and not any(os.path.exists(s) for s in sockets), sockets)
    case("каталог замера убран целиком", bool(made) and not any(
        os.path.exists(os.path.dirname(c["home"])) for c in made), made)
    case("вход смены не тронут", (dirs["account"] / "state.json").read_text() == before)
    store = dirs["account"] / usage.STORE_NAME
    stored = store.read_text() if store.exists() else "stend-k: файла нет"
    case("ключей нет в выводе и файле замеров", "stend-k" not in stored + door.stdout + door.stderr)

    summary = status.collect()
    rows = {r["name"]: r for r in summary["accounts"]}
    p2 = rows["p2"]
    case("p2: 42 % и 63 %, свободен по замеру", (p2["five_hour"]["used_pct"], p2["seven_day"]["used_pct"],
                                                p2["status"]) == (42, 63, "free"), p2)
    case("p2: сброс и момент замера у обоих окон", all(p2[w]["resets_at"] and p2[w]["measured_at"]
                                                     for w in ("five_hour", "seven_day")), p2)
    case("неузнанный экран — проценты null, unmeasured", rows["p3"]["seven_day"]["used_pct"] is None
         and rows["p3"]["status"] == "unmeasured", rows["p3"])
    case("одна форма у всех строк и окон", len({(tuple(r), tuple(r.get("five_hour") or ()), tuple(r["seven_day"]))
                                               for r in summary["accounts"]}) == 1)
    case("раньше периода не повторяется, и неудача тоже", usage.due_profiles(summary, time.time()) == [],
         usage.due_profiles(summary, time.time()))
    period_cases(usage, status, dirs, summary)
    late = status.collect(time.time() + 11 * 3600)
    case("замер старше двух периодов — unmeasured",
         next(r for r in late["accounts"] if r["name"] == "p2")["status"] == "unmeasured")


def period_cases(usage, status, dirs, summary):
    now = time.time()
    due = usage.due_profiles(summary, now + 16 * 60)
    case("через 16 минут пора только действующему", due == ["p1"], due)
    due = usage.due_profiles(summary, now + 61 * 60)
    case("через час пора всем", due == ["p1", "p2", "p3", "p4"], due)
    state = dirs["account"] / "state.json"
    before = state.read_text()
    state.write_text(json.dumps({"идёт": "p2", "запуск": "p1"}))
    due = usage.due_profiles(status.collect(), now + 16 * 60)
    state.write_text(before)
    case("после перехода на p2 чаще меряется p2, а p1 — раз в час", due == ["p2"], due)
    moved = json.loads(json.dumps(summary))
    moved["accounts"][2]["sessions"] = [{"role": "смена"}]
    due = usage.due_profiles(moved, now + 16 * 60)
    case("живая смена на p3 старше записи «идёт»", due == ["p3"], due)


def alive(pid):
    try:
        return Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0] != "Z"
    except OSError:
        return False


def trouble_cases(usage, status, tmp):
    print("── зависший CLI, вопрос вместо строки ввода ──")
    store = Path(os.environ["HARNESS_ACCOUNT_DIR"], usage.STORE_NAME)
    data = json.loads(store.read_text())
    data["p3"].update(data["p2"])
    for row in data.values():
        row["tried_at"] = 0
        row["ts"] = row["ts"] and row["ts"] - 1800
    store.write_text(json.dumps(data))
    os.environ.update(PROBE_MODES=json.dumps({"k1": "hang", "k3": "dialog"}), ACCOUNT_USAGE_WAIT_S="20")
    started = time.time()
    door = run_door()
    os.environ.pop("PROBE_MODES")
    case("проход с зависшим CLI: код 0", door.returncode == 0, door.stderr[-600:])
    path = Path(status.publish())
    connector = load("mcp_connector", CONNECTOR)
    reply = connector.call_tool({"name": "accounts_status"}, path.parent, time.time())["structuredContent"]
    rows = {r["name"]: r for r in reply["accounts"]}
    case("за зависшим p1 измерен p2", rows["p2"]["seven_day"].get("age_min") == 0
         and rows["p2"].get("last_try", {"error": 1})["error"] is None, rows["p2"])
    for name in ("p1", "p3"):
        row = rows[name]
        five, last = row["five_hour"], row.get("last_try") or {}
        case(f"{name}: прежние цифры целы, их возраст виден", five["used_pct"] == 42 and five.get("age_min", 0) >= 30, row)
        case(f"{name}: сорванная попытка видна в ответе коннектора", bool(last.get("error"))
             and dt.datetime.fromisoformat(last["at"]).timestamp() >= int(started), row)
    pressed = tmp / "calls.pressed"
    case("на вопрос CLI ничего не нажато", not pressed.exists(), pressed.exists() and pressed.read_text())
    pids = (tmp / "calls.pids").read_text().split()
    deadline = time.time() + 12
    while any(map(alive, pids)) and time.time() < deadline:
        time.sleep(0.3)
    case("CLI, глухой к сигналам, добит", len(pids) == 2 and not any(map(alive, pids)), pids)

    class Stuck(usage.Terminal):
        def tmux(self, *args, **kw):
            raise subprocess.TimeoutExpired("tmux", 15)
    real, usage.Terminal = usage.Terminal, Stuck
    closing = type("Closing", (Stuck,), {"__init__": lambda self, *a: None, "name": "stuck", "shown": ""})
    try:
        for name, kind in (("не поднялся", Stuck), ("не гасится", closing)):
            usage.Terminal = kind
            try:
                got = usage.measure({"имя": "p1", "ключ": "key-p1"})
            except subprocess.SubprocessError as err:
                got = {"error": "", "вылет": type(err).__name__}
            case(f"tmux {name} — неудача замера, а не обрыв прохода", bool(got["error"]), got)
    finally:
        usage.Terminal = real


def broken_screen_cases(usage, status, tmp):
    print("── CLI переписал экран: до ответа виджету ──")
    store = Path(os.environ["HARNESS_ACCOUNT_DIR"], usage.STORE_NAME)
    now = time.time()
    good = {"ts": now - 1800, "windows": {"five_hour": [42, now + 7200], "seven_day": [63, now + 259200]},
            "error": "", "tried_at": 0}
    store.write_text(json.dumps({name: good for name in ("p1", "p2", "p3")}))
    screens = Path(os.environ["PROBE_SCREENS"])
    fresh = (screens / "good").read_text()
    clock = re.search(r"Resets \d[^ ]*", fresh).group(0)
    (screens / "reset").write_text(fresh.replace(clock, "Resets in 2h", 1))
    (screens / "title").write_text(fresh.replace("Current session", "Current 5-hour window"))
    (screens / "percent").write_text(fresh.replace("42% used", "42.5 % consumed"))
    os.environ["PROBE_SHOWN"] = json.dumps({"k1": "reset", "k2": "title", "k3": "percent"})
    run_door()
    os.environ.pop("PROBE_SHOWN")
    connector = load("mcp_connector", CONNECTOR)
    reply = connector.call_tool({"name": "accounts_status"}, Path(status.publish()).parent, time.time())
    for row in reply["structuredContent"]["accounts"][:3]:
        five = row.get("five_hour") or {}
        case(f"{row['name']}: 5 часов на месте с прежней цифрой и возрастом, причина видна",
             five.get("used_pct") == 42 and (five.get("age_min") or 0) >= 30
             and bool((row.get("last_try") or {}).get("error")), row)

    data = json.loads(store.read_text())
    data["p1"]["tried_at"] = 0
    store.write_text(json.dumps(data))
    kept = usage.measure, usage.save_measure
    usage.measure = lambda *a, **kw: {"ts": None, "windows": {}, "error": "проба", "refused": ""}

    def torn(*_a, **_kw):
        raise OSError("диск полон")
    usage.save_measure = torn
    try:
        usage.measure_due(status.collect)
    except OSError:
        pass
    usage.measure, usage.save_measure = kept
    due = usage.due_profiles(status.collect(), time.time())
    case("запись замера упала — тот же профиль не меряется каждую минуту", "p1" not in due, due)


def refusal_cases(usage):
    print("── почему CLI не показал лимитов ──")
    judge = getattr(usage, "refusal", lambda *a: "судьи нет")
    empty = screen("no-limits")
    for name, shown, log, want in (
            ("403 на вход — подозрение, не приговор", empty, screen("debug-403.log"), "403"),
            ("401 на вход — ключ не принят", empty, screen("debug-401.log"), "401"),
            ("тот же экран без отказа в журнале — не судим", empty, screen("debug-paid.log"), ""),
            ("журнала нет — не судим", empty, "", ""),
            ("403 в журнале, а окна на экране есть — не судим", screen("weekly-only"), screen("debug-403.log"), "")):
        case(name, judge(shown, log) == want, judge(shown, log))


def unpaid_cases(usage, status, tmp):
    print("── не оплачен / вход истёк / сорвался ──")
    store = Path(os.environ["HARNESS_ACCOUNT_DIR"], usage.STORE_NAME)
    sent = tmp / "calls.tg"
    now = time.time()
    good = {"ts": now - 1800, "windows": {"five_hour": [42, now + 7200], "seven_day": [63, now + 259200]},
            "error": "", "paid": True}
    names = ("p1", "p2", "p3", "p4")

    def reset(**unseen):
        store.write_text(json.dumps({n: {**good, "tried_at": now, **unseen.get(n, {})} for n in names}))

    def again(who, reply="account", **env):
        """Проход, где срок истёк только у who, а CLI каждого из них получил 403; строки сводки по именам."""
        data = json.loads(store.read_text())
        for name, row in data.items():
            row["tried_at"] = 0 if name in who.split() else time.time()
        store.write_text(json.dumps(data))
        keys = [name.replace("p", "k") for name in who.split()]
        kept = dict(os.environ)
        os.environ.update({"PROBE_LOGS": json.dumps(dict.fromkeys(keys, "debug-403")), "ACCOUNT_USAGE_WAIT_S": "12",
                           "PROBE_REPLIES": json.dumps(dict.fromkeys(keys, f"reply-403-{reply}")), **env})
        door = run_door()
        os.environ.clear()
        os.environ.update(kept)
        case(f"проход {who}, ответ {reply}: код 0", door.returncode == 0, door.stderr[-600:])
        return {r["name"]: r for r in status.collect()["accounts"]}

    def letters():
        return sent.read_text().splitlines() if sent.exists() else []

    def torn(row):
        # пять часов: неделю действующего даёт ещё и строка состояния
        return (row["status"] != "payment_error" and row["five_hour"]["used_pct"] == 42
                and bool((row.get("last_try") or {}).get("error")))
    reset()
    p2 = again("p2", "network")["p2"]
    case("сетевой 403 одному аккаунту — замер сорвался, прежние цифры целы", torn(p2), p2)
    rows = again("p1 p2 p3", "network")
    case("сетевой 403 всем — сорвались все", all(torn(rows[n]) for n in ("p1", "p2", "p3")), rows)
    p2 = again("p2", "network", PROBE_SLOW="k2", ACCOUNT_USAGE_WAIT_S="30")["p2"]
    case("403 на policy_limits, а окна пришли вторым экраном — измерен", p2["status"] == "free"
         and p2["seven_day"]["age_min"] == 0 and (p2.get("last_try") or {}).get("error") is None, p2)
    reset()
    p1 = again("p1")["p1"]
    case("403 действующему — сеть, а не «не оплачен»", torn(p1), p1)
    rows = again("p2 p3")
    case("403 двоим в одном проходе — сеть, а не «не оплачены»", torn(rows["p2"]) and torn(rows["p3"]), rows)
    case("о сети владельцу вестей нет", letters() == [], letters())

    started = int(time.time())
    p2 = again("p2")["p2"]
    case("отказ самого аккаунта: статус «не оплачен»", (p2["status"], p2["status_text"]) == ("payment_error", "не оплачен"), p2)
    case("не оплачен: время проверки названо", bool(p2.get("status_checked_at"))
         and dt.datetime.fromisoformat(p2["status_checked_at"]).timestamp() >= started, p2)
    case("не оплачен: старые проценты не выданы", p2["seven_day"]["used_pct"] is None
         and p2["five_hour"]["used_pct"] is None, p2)
    case("не оплачен: это ответ, а не сорванный замер", (p2.get("last_try") or {}).get("error") is None, p2)
    case("первый доказанный отказ — вести ещё нет", letters() == [], letters())
    checked = p2.get("status_checked_at")
    p2 = again("p2", "network")["p2"]
    case("сорванный замер «не оплачен» не снимает, и время проверки прежнее", p2["status"] == "payment_error"
         and p2.get("status_checked_at") == checked and bool((p2.get("last_try") or {}).get("error")), p2)
    again("p2")
    case("отказ, сеть, отказ — не подряд, вести нет", letters() == [], letters())
    again("p2", PROBE_TG_CODE="1")
    case("второй отказ подряд — одна весть", len(letters()) == 1 and "Аккаунт p2 " in letters()[0]
         and "--вид авария" in letters()[0], letters())
    again("p2")
    case("недоставленная весть повторена", len(letters()) == 2, letters())
    rows = again("p2 p3")
    case("доставленная больше не повторяется", len(letters()) == 2, letters())
    case("давно неоплаченный рядом не прячет нового", (rows["p2"]["status"], rows["p3"]["status"])
         == ("payment_error", "payment_error"), rows)
    p2 = again("p2", PROBE_LOGS="{}")["p2"]
    case("оплатили — состояние снято само, цифры вернулись", p2["status"] == "free"
         and p2["seven_day"]["used_pct"] == 63, p2)
    again("p2")
    again("p2")
    case("снова не оплачен — новая весть", len(letters()) == 3, letters())

    reset(p2={"paid": False}, p3={"paid": False})
    again("p2")
    again("p2")
    case("кого оплаченным не видели, о том вести нет", len(letters()) == 3, letters())
    p3 = again("p3", PROBE_LOGS=json.dumps({"k3": "debug-401"}))["p3"]
    case("401: «вход истёк», не «не оплачен»", p3["status"] == "login_expired", p3)


def leftover_cases(tmp):
    print("── остатки убитых проходов ──")
    base = Path(os.environ["TMPDIR"])
    sockets = base / f"tmux-{os.getuid()}"
    sockets.mkdir(mode=0o700, exist_ok=True)
    old = time.time() - 7200
    kinds = {"dead": "harness-usage-dead0001", "young": "harness-usage-young001", "busy": "harness-usage-busy0001",
             "alien": "harness-other-dead0001", "longer": "harness-usage-dead0001-notes"}
    for name in kinds.values():
        (base / name / "config").mkdir(parents=True)
        (base / name / "config" / ".claude.json").write_text("{}")
        if name != kinds["young"]:
            os.utime(base / name, (old, old))
    for name in ("harness-usage-dead0002", "harness-other-dead0002"):
        with socket.socket(socket.AF_UNIX) as sock:
            sock.bind(str(sockets / name))
        os.utime(sockets / name, (old, old))
    holder = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)", str(base / kinds["busy"])])
    try:
        door = run_door()
    finally:
        holder.kill()
        holder.wait()
    left = {kind for kind, name in kinds.items() if (base / name).exists()}
    case("убран только старый свой каталог без живого процесса", left == set(kinds) - {"dead"}, left)
    left = {p.name for p in sockets.iterdir()}
    case("сокет мёртвого прохода убран, чужой цел", left == {"harness-other-dead0002"}, left)
    case("число убранного — в журнале", "остатков прежних проходов убрано: 2" in door.stdout, door.stdout)


def env_cases(usage):
    print("── окружение CLI ──")
    foreign = {"ANTHROPIC_API_KEY": "x", "ANTHROPIC_AUTH_TOKEN": "x", "ANTHROPIC_BASE_URL": "http://x", "TMUX": "x"}
    with mock.patch.dict(os.environ, {**foreign, "CLAUDE_CODE_OAUTH_TOKEN": "x"}):
        env = usage.cli_env("свой", "/home-of-probe")
    case("ключ и адрес запуска до CLI не доходят, ключ профиля на месте",
         not foreign.keys() & env.keys() and env["CLAUDE_CODE_OAUTH_TOKEN"] == "свой", sorted(env.keys() & foreign.keys()))


def default_cases():
    print("── умолчания пакета ──")
    root = HERE.parent / "harness" / "config"
    for name, sep in (("harness.conf", "="), ("system-jobs.yaml", ": ")):
        text = (root / name).read_text()
        for key, value in (("MEASURE", 0), ("PERIOD_MIN", 60), ("ACTIVE_PERIOD_MIN", 15)):
            found = re.findall(rf'^\s*ACCOUNT_USAGE_{key}{sep}"?(\d+)', text, re.MULTILINE)
            case(f"{name}: ACCOUNT_USAGE_{key} = {value}", found == [str(value)], found)


def newer_cases(status):
    print("── новый замер против старых бед ──")
    now = time.time()
    profile = [{"имя": "x", "отпечаток": "fp"}]
    window = {"seven_day": (10, now + 86400)}
    good = {"x": {"ts": now - 60, "windows": window}}
    bad = {"fp": {"ts": now - 3600, "windows": {}, "status": "", "reset": None, "error": "billing_error"}}

    def verdict(state, stream, measures):
        return status.build(profile, state, None, stream, [], {}, now, measures)["accounts"][0]["status"]
    case("ошибка оплаты старше удачного замера снята", verdict({}, bad, good) == "free", verdict({}, bad, good))
    case("ошибка оплаты новее замера держится",
         verdict({}, bad, {"x": {"ts": now - 7200, "windows": window}}) == "payment_error")
    hit = {"лимиты": {"x": {"сброс": now + 3600, "окно": "7д", "когда": status.iso(now - 3600)}}}
    case("упор старше замера с запасом снят", verdict(hit, {}, good) == "free", verdict(hit, {}, good))
    other = {"лимиты": {"x": {**hit["лимиты"]["x"], "окно": "seven_day_opus"}}}
    case("упор по окну, которого экран не показывает, держится до сброса", verdict(other, {}, good) == "limited",
         verdict(other, {}, good))

    def rejected(kind, reset):
        event = {"type": "rate_limit_event",
                 "rate_limit_info": {"status": "rejected", "rateLimitType": kind, "resetsAt": reset}}
        mark = {"type": "harness_account", "отпечаток": "fp", "ts": now - 3600}
        return status.read_stream_calls_from_text("\n".join(map(json.dumps, (mark, event))), now - 3600)
    for kind, reset, want in (("seven_day", now + 3600, "free"), ("seven_day_opus", now + 3600, "limited"),
                              ("", now + 3600, "limited"), ("seven_day_opus", now - 60, "free")):
        got = verdict({}, rejected(kind, reset), good)
        case(f"отказ «{kind or 'без имени'}» раньше замера, сброс {'впереди' if reset > now else 'прошёл'} — {want}",
             got == want, got)
    full = {"x": {"ts": now - 60, "windows": {"seven_day": (100, now + 86400)}}}
    case("замер 100 % — limited", verdict({}, {}, full) == "limited", verdict({}, {}, full))


def window_cases(status):
    print("── окна 5 часов нет у аккаунта / окно есть, замера нет ──")
    now = time.time()
    profile = [{"имя": "x", "отпечаток": "fp"}]
    week, five = {"seven_day": (10, now + 86400)}, {"five_hour": (5, now + 3600)}

    def row(measure=None, call=None, snapshot=None):
        calls = {"fp": {"status": "allowed", "reset": None, "error": None, **call}} if call else {}
        sessions = [{"role": "смена", "account": "x", "session_id": "s"}] if snapshot else []
        return status.build(profile, {"идёт": "x"}, {"s": snapshot}, calls, sessions, {}, now,
                            {"x": measure} if measure else {})["accounts"][0]
    got = row({"ts": now - 60, "windows": week})
    case("успешный замер: неделя есть, 5 часов нет — поля five_hour нет", "five_hour" not in got
         and got["seven_day"]["used_pct"] == 10, got)
    got = row(call={"ts": now - 60, "windows": week})
    case("то же из ответа сервера в потоке", "five_hour" not in got, got)
    unknown = {"замера не было": row(), "замер неудачен": row({"ts": None, "windows": {}, "error": "экран не узнан"}),
               "вызов без окон": row(call={"ts": now - 60, "windows": {}, "error": "server_error"})}
    for name, got in unknown.items():
        case(f"{name} — five_hour отдаётся с null", got.get("five_hour", {}).get("used_pct", "нет поля") is None, got)
    got = row({"ts": now - 60, "windows": {**week, **five}}, {"ts": now - 7200, "windows": week})
    case("новый замер с 5 часами отменяет старое «окна нет»", got.get("five_hour", {}).get("used_pct") == 5, got)
    got = row({"ts": now - 7200, "windows": {**week, **five}}, {"ts": now - 60, "windows": week})
    case("новое «окна нет» отменяет старый процент", "five_hour" not in got, got)
    line = {"ts": now, "measured_ts": now, "rate_limits": {"seven_day": {"used_percentage": 11, "resets_at": now + 86400}}}
    got = row({"ts": now - 60, "windows": week}, snapshot=line)
    line5 = {"ts": now, "measured_ts": now, "rate_limits": {"five_hour": {"used_percentage": 7, "resets_at": now + 3600}}}
    got5 = row({"ts": now - 60, "windows": week}, snapshot=line5)
    case("окно 5 часов появилось в строке состояния — поле вернулось",
         got5.get("five_hour", {}).get("used_pct") == 7, got5)
    case("доказанное отсутствие держится при свежей строке состояния", "five_hour" not in got
         and got["seven_day"]["used_pct"] == 11, got)


def main():
    if not USAGE.is_file():
        print(f"ПРОБА КРАСНАЯ: нет {USAGE}")
        return 1
    sys.path.insert(0, str(HERE / "lib"))
    usage = load("account_usage", USAGE)
    status = load("account_status", STATUS)
    parse_cases(usage)
    refusal_cases(usage)
    newer_cases(status)
    window_cases(status)
    env_cases(usage)
    with tempfile.TemporaryDirectory(prefix="acc-usage-") as tmp:
        measure_cases(usage, status, Path(tmp))
        trouble_cases(usage, status, Path(tmp))
        unpaid_cases(usage, status, Path(tmp))
        broken_screen_cases(usage, status, Path(tmp))
        leftover_cases(Path(tmp))
    default_cases()
    print(f"ЗАМЕР-АККАУНТОВ: случаев {total}, упало {failed}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
