#!/usr/bin/env python3
"""Замер второго сервера: команда входа «нагрузка» и сборщик, который живёт, пока на экран смотрят.

  команда   — настоящий runner-entry: довод и чужая команда отказаны, ответ без доводов процессов, environ не открыт;
              ответ больше потолка и долгий замер обрываются, а не едут;
  сборщик   — зритель есть: замеры копятся в файле панели; ушёл: выход; связи нет: беда словами, прежние замеры целы;
              второй сборщик при живом первом выходит сразу;
  минута    — без зрителя: один вопрос в минуту своим коротким соединением, обрыв — пауза; десять тяжёлых — в журнал;
  карта     — оборот живой карты зовёт сборщик.

Прогон:
    bash scripts/heavy-slot.sh -- python3 scripts/test_second_server_load.py
"""
import fcntl
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE / "lib")]

ENTRY = HERE.parent / "harness" / "runner" / "runner-entry"
SECRET = "SEKRET-7731"  # не-секрет: метка утечки для пробы
total = failures = 0


def check(name: str, expected, actual) -> None:
    global total, failures
    total += 1
    failures += 0 if expected == actual else 1
    print(f"ок  · {name}" if expected == actual else f"ПЛОХО · {name}: ждали {expected!r}, вышло {actual!r}")


def entry(command: str, *argv: str) -> subprocess.CompletedProcess:
    """Вход так, как его зовёт sshd: присланное — в SSH_ORIGINAL_COMMAND."""
    return subprocess.run([sys.executable, *(argv or [str(ENTRY)])], env={**os.environ, "SSH_ORIGINAL_COMMAND": command},
                          capture_output=True, text=True, timeout=60)


# Тот же вход, но с правкой модуля перед командой и журналом открытых файлов.
WRAPPED = """import importlib.machinery, importlib.util, sys
loader = importlib.machinery.SourceFileLoader("entry", {path!r})
entry = importlib.util.module_from_spec(importlib.util.spec_from_loader("entry", loader))
loader.exec_module(entry)
opened = []
sys.addaudithook(lambda event, args: opened.append(str(args[0])) if event == "open" else None)
{change}
code = entry.main()
print(sum(name.endswith(("environ", "cmdline")) for name in opened), len(opened), file=sys.stderr)
sys.exit(code)
"""


def wrapped(change: str = "") -> subprocess.CompletedProcess:
    return entry("нагрузка", "-c", WRAPPED.format(path=str(ENTRY), change=change))


def command_cases(_tmp: Path) -> None:
    for command in ("нагрузка сейчас", "нагрузка /proc/1/environ", "нагрузка x-1-1", "нагрузка; id", "нагрузка --все", "cat /proc/stat", "НАГРУЗКА", "bash",
                    "нагрузка\n", "нагрузка\nid", "\nнагрузка", "'нагрузка'", "нагр''узка", "нагрузка&&id", "нагрузка|id", "$(нагрузка)", "нагрузка #"):
        done = entry(command)
        check(f"отказано: {command!r}", (2, ""), (done.returncode, done.stdout))
    marked = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)", f"--token={SECRET}"], env={**os.environ, "KEY": SECRET})
    try:
        done = wrapped()
        check("нагрузка: код 0", 0, done.returncode)
        answer = json.loads(done.stdout)
        check("ни доводов, ни окружения процессов в ответе", False, SECRET in done.stdout)
        check("environ и cmdline не открыты ни разу", "0", done.stderr.split()[0])
        row = next((row for row in answer["процессы"] if row[0] == marked.pid), [None] * 6)
        check("процесс — номер, родитель, старт, имя, тики, память", (marked.pid, os.getpid(), int, "python3", int, int),
              (row[0], row[1], type(row[2]), str(row[3])[:7], type(row[4]), type(row[5])))
    finally:
        marked.kill()
        marked.wait()
    check("файлы замера — только названные", ["cpuinfo", "diskstats", "loadavg", "meminfo", "net/dev", "stat", "uptime"], sorted(answer["файлы"]))
    check("stat — только строки процессора", True, all(line.startswith("cpu") for line in answer["файлы"]["stat"].splitlines()))
    check("место на диске", True, answer["место"][0] >= answer["место"][1] > 0)
    foreign = subprocess.run([sys.executable, str(ENTRY)], env={"PATH": "/usr/bin:/bin", "LANG": "C", "LC_ALL": "C", "RUNNER_STAND_ROOT": "/etc",
                             "SSH_ORIGINAL_COMMAND": "нагрузка"}, capture_output=True, timeout=60)
    check("среда ssh ответа не меняет", (0, sorted(answer)), (foreign.returncode, sorted(json.loads(foreign.stdout or b"{}"))))
    big = wrapped("entry.LOAD_LIMIT_BYTES = 100")
    check("ответ больше потолка не едет", (1, ""), (big.returncode, big.stdout))
    slow = wrapped("entry.LOAD_LIMIT_S = 1\nentry.os.listdir = lambda *a: __import__('time').sleep(4) or []")
    check("долгий замер оборван", (True, ""), (slow.returncode != 0, slow.stdout))


def collector_cases(tmp: Path) -> None:
    import second_server_load as module
    panel = tmp / "panel"
    panel.mkdir()
    viewer = panel / module.VIEWER
    module.panel_dir = lambda: panel
    module.PERIOD_S, module.VIEWER_S = 0.05, 0.6
    module.state_dir, module.has_second, module.events.emit = (lambda: tmp), (lambda: False), (lambda *a, **kw: None)      # живого журнала проба не касается
    asked, reply = [], tmp / "ответ"

    def argv(_door, *command) -> list:
        asked.append(command)
        return ["/bin/sh", str(reply)]
    module.remote = lambda: SimpleNamespace(door=lambda: SimpleNamespace(values={}), ssh_argv=argv)

    def replies(body: str, code: int = 0) -> None:
        """Второй сервер отвечает этим текстом и кодом."""
        (tmp / "тело").write_text(body, encoding="utf-8")
        reply.write_text(f"cat '{tmp / 'тело'}'; exit {code}", encoding="utf-8")

    def read() -> dict:
        return json.loads((panel / module.FILE).read_text(encoding="utf-8"))

    check("второго сервера и зрителя нет: сборщик выходит, никуда не ходит", (0, []), (module.main(), asked))
    started = []
    module.start = lambda: started.append(1)
    module.start_if_due()
    check("и карта его не запускает", [], started)
    viewer.touch()
    module.start_if_due()
    module.start_if_due()
    check("зритель пришёл: запуск один, а не на каждый оборот карты", [1], started)

    # Настоящий вход отвечает один раз, дальше — тем же ответом: на занятой машине трёх замеров иначе не дождаться.
    first = entry("нагрузка")
    replies(first.stdout)
    viewer.touch()
    module.VIEWER_S = 4                 # на занятой машине за полсекунды выходит один замер, а судятся три
    check("зритель ушёл — сборщик вышел сам", 0, module.main())
    module.VIEWER_S = 1.5               # отметка не должна состариться раньше, чем сборщик на неё взглянет
    shots = read()
    check("спрошена только «нагрузка», без доводов", {("нагрузка",)}, set(asked))
    check("замеры в файле, беды нет", (True, None), (len(shots["замеры"]) >= 3, shots["беда"]))
    check("процессы — только у двух последних замеров", True,
          all(("процессы" in shot) == (i >= len(shots["замеры"]) - 2) for i, shot in enumerate(shots["замеры"])))
    import load_history
    points = load_history.read(panel / load_history.SECOND_FILE, "hour", time.time())
    check("тот же замер — в кольце истории второго сервера", True, len(points) >= 1 and points[-1]["память"] > 0)
    odd = {**shots["замеры"][-1], "файлы": {**shots["замеры"][-1]["файлы"], "meminfo": "MemTotal: 0\nMemAvailable: 0\n"}}
    check("негодный замер историю не портит и сборщик не роняет", None, module.keep_history(odd))
    check("файл читает группа панели, не все", "0o640", oct((panel / module.FILE).stat().st_mode & 0o777))

    def lost(name: str, word: str) -> None:
        viewer.touch()
        module.main()
        got = read()
        check(f"{name}: беда словами", True, word in (got["беда"] or ""))
        check(f"{name}: прежние замеры целы", len(shots["замеры"]), len(got["замеры"]))

    good = json.loads(first.stdout)
    row = [7, 1, 5, "python3", 1, 1]
    for name, body, code, word in (("ssh молчит", "", 255, "Связи"), ("вход старый", "", 2, "обновлен"), ("ответ битый", "{обрыв", 0, "непонят"),
                                   ("ответ не тот", "[1]", 0, "непонят"), ("ответ-матрёшка", "[" * 200_000, 0, "непонят"),
                                   ("число длиннее счётчика", json.dumps({**good, "файлы": {**good["файлы"], "meminfo": "MemTotal: " + "9" * 400}}), 0, "непонят"),
                                   ("нагрузка бесконечна", json.dumps({**good, "файлы": {**good["файлы"], "loadavg": "inf nan 1 1/2 3"}}), 0, "непонят"),
                                   ("ядер тысячи", json.dumps({**good, "файлы": {**good["файлы"], "stat": "cpu 1\n" + "cpu0 1\n" * 5000}}), 0, "непонят"),
                                   ("память процесса без меры", json.dumps({**good, "процессы": [[*row[:5], 10 ** 30]]}), 0, "непонят"),
                                   ("номер процесса — разметка", json.dumps({**good, "процессы": [["<b>", *row[1:]]]}), 0, "непонят"),
                                   ("место — бесконечность", json.dumps({**good, "место": [float("inf"), 1]}), 0, "непонят"),
                                   ("ответ больше потолка", json.dumps({**good, "лишнее": "x" * module.ANSWER_BYTES}), 0, "непонят")):
        replies(body, code)
        lost(name, word)
    module.ANSWER_S = 0.3
    reply.write_text("exec sleep 5", encoding="utf-8")
    begun = time.monotonic()
    lost("ответ тянется", "Связи")
    check("ответ тянется: сборщик не ждёт его до конца", True, time.monotonic() - begun < 4)
    reply.write_text("exec yes", encoding="utf-8")
    module.ANSWER_S = 10
    lost("ответ без конца", "непонят")

    odd = {**good, "лишнее": SECRET, "процессы": [[7, 1, 5, "\u202eимя\x1b[31m\ud800" + "x" * 500, 1, 1]]}
    replies(json.dumps(odd))
    viewer.touch()
    module.main()
    last = read()["замеры"][-1]
    check("имя процесса — печатные знаки и не длиннее предела", ("?имя?[31m?", module.NAME_LIMIT), (last["процессы"][0][3][:10], len(last["процессы"][0][3])))
    check("лишнего поля второго сервера в файле нет", ["в", "диски", "место", "процессы", "сети", "файлы"], sorted(last))

    os.utime(viewer, (time.time() + 9999,) * 2)
    asked.clear()
    waited, module.pause = module.pause, lambda _seconds: viewer.unlink(missing_ok=True)      # поверил бы — проба не зависла бы, а покраснела
    check("отметка из будущего вечным зрителем не стала", (0, []), (module.main(), asked))
    module.pause = waited
    viewer.touch()
    planted = tmp / "чужой"
    planted.write_text(json.dumps({"замеры": [{"в": 1, "тайна": SECRET}]}), encoding="utf-8")
    (panel / module.FILE).unlink()
    (panel / module.FILE).symlink_to(planted)
    replies("", 255)
    viewer.touch()
    module.main()
    check("ссылка на месте замера: чужой файл не прочитан и цел", ([], False, True),
          (read()["замеры"], (panel / module.FILE).is_symlink(), SECRET in planted.read_text(encoding="utf-8")))
    (panel / module.FILE).unlink()
    os.mkfifo(panel / module.FILE)
    check("труба на месте замера сборщик не подвесила", [], module.earlier(panel / module.FILE))
    (panel / module.FILE).unlink()

    with open(panel / module.LOCK, "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        asked.clear()
        viewer.touch()
        check("живой сборщик уже есть: второй выходит", (0, []), (module.main(), asked))


def minute_cases(tmp: Path) -> None:
    """Без зрителя: раз в минуту, одним своим коротким соединением; нет ответа — пауза, а не очередь попыток."""
    import load_history
    import second_server_load as module
    panel = tmp / "panel"
    panel.mkdir()
    module.panel_dir, module.state_dir = (lambda: panel), (lambda: tmp)
    asked, reply, started, written = [], tmp / "ответ", [], []

    def argv(_door, *command) -> list:
        asked.append(command)
        return ["ssh", "-o", "ControlMaster=auto", "-o", "ControlPath=/общее", "стенд", *command]
    module.remote = lambda: SimpleNamespace(door=lambda: SimpleNamespace(values={}), ssh_argv=argv)
    module.start = lambda: started.append(1)
    module.answer = lambda line: (written.append(line), (0, reply.read_bytes()) if reply.stat().st_size else (255, b""))[1]
    module.has_second = lambda: True
    rows = []
    module.events.emit = lambda src, event, outcome, **kw: rows.append((event, kw["journal"], kw["data"]))

    def turn() -> int:
        module._next_look = module._next_start = 0.0
        module.start_if_due()
        return len(started)

    def shot(ago: float, busy: int) -> None:
        """Ответ машины, у которой с прошлого раза занято busy тиков у «proba» и по тику у двадцати мелких."""
        raw = json.loads(first.stdout)
        raw["процессы"] = [[2, 0, 1, "kthreadd", 0, 0], [50, 1, 500, "proba", busy, 2**20], [51, 1, 500, "proba", busy, 2**20],
                           *[[100 + n, 1, 500, f"мелкий{n}", busy // 100 + n, 4096] for n in range(20)]]
        reply.write_text(json.dumps(raw, ensure_ascii=False), encoding="utf-8")
        clock[0] = NOW + ago

    first, NOW = entry("нагрузка"), time.time()
    clock = [NOW]
    module.now, module.PERIOD_S, module.VIEWER_S = (lambda: clock[0]), 5, 15
    module.pause = lambda seconds: clock.__setitem__(0, clock[0] + seconds)
    module.has_second = lambda: False
    check("второго сервера у копии нет — сборщик не запускается", 0, turn())
    module.has_second = lambda: True
    check("второй сервер есть, зрителя нет — запуск", 1, turn())
    shot(0, 1000)
    check("один вызов без зрителя — один вопрос", (0, 1), (module.main(), len(asked)))
    line = written[-1]
    check("соединение своё и короткое, держимое прогонами не тронуто", ("ControlPath=none", "ControlMaster=no"), (line[2], line[4]))
    check("спрошена та же команда, без доводов", ("нагрузка",), asked[-1])
    check("минута не прошла — новых запусков нет", 1, turn())
    clock[0] = NOW + 61
    check("прошла — запуск", 2, turn())
    shot(61, 4000)
    module.main()
    points = load_history.read(panel / load_history.SECOND_FILE, "hour", NOW + 61)
    check("минутные замеры дают точку истории", 1, len(points))
    event, journal, data = rows[-1]
    check("процессы — в свой журнал тем же видом, что у этого сервера", ("process.sample", "second-load", {}), (event, journal, data["остаток"]))
    top = data["группы"]
    check("десять самых тяжёлых, одноимённые вместе", (10, "proba", 60.0, 2.0, 2), (len(top), top[0]["id"], top[0]["cpu_с"], top[0]["rss_мб"], top[0]["процессов"]))
    check("потоки ядра и доводы в журнал не идут", True, "kthreadd" not in str(data) and set(top[0]) == {"id", "cpu_с", "rss_мб", "процессов"})
    before, count = len(rows), len(asked)
    shot(70, 4100)
    (panel / module.VIEWER).touch()
    os.utime(panel / module.VIEWER, (clock[0], clock[0]))
    module.main()
    check("зритель — раз в пять секунд и по держимому соединению", (4, "ControlMaster=auto"), (len(asked) - count, written[-1][2]))
    kept = len(load_history.read(panel / load_history.SECOND_FILE, "hour", clock[0]))
    check("раньше минуты строка журнала не пишется", before, len(rows))

    reply.write_bytes(b"")
    clock[0] = NOW + 150
    module.main()
    check("нет ответа — беда названа", True, "Связи" in json.loads((panel / module.FILE).read_text(encoding="utf-8"))["беда"])
    clock[0] = NOW + 250
    count = turn()
    check("и пауза длиннее минуты", count, turn())
    clock[0] = NOW + 151 + module.PAUSE_S
    check("пауза вышла — новая попытка", count + 1, turn())
    clock[0] = NOW - 5000
    check("часы перевели назад — сборщик не уснул", count + 2, turn())
    shot(151 + module.PAUSE_S, 9000)
    module.main()
    points = load_history.read(panel / load_history.SECOND_FILE, "hour", clock[0])
    check("связи не было — в истории разрыв, а не точка", kept, len(points))
    check("и в журнал среднее за простой не легло", before, len(rows))
    client, write = module.remote, module.write_atomic

    def full(path, *rest) -> None:
        if path.name == module.FILE:
            raise OSError("места нет")
        write(path, *rest)
    for name, door in (("дверь закрыта", None), ("файл не записан", client().door())):
        module.remote = lambda: SimpleNamespace(door=lambda: door, ssh_argv=argv)
        module.write_atomic = full
        clock[0] += module.PAUSE_S + 1
        count = turn()
        try:
            module.main()
        except OSError:
            pass
        clock[0] += module.RESTART_S + 1
        check(f"{name} — пауза, а не новая попытка каждые десять секунд", count, turn())
    module.remote, module.write_atomic = client, write
    (tmp / module.STATE).write_text("{обрыв", encoding="utf-8")
    check("битое состояние сборщика не роняет", (0, True), (module.main(), turn() > 0))


def hook_cases(tmp: Path) -> None:
    """Оборот живой карты: сама карта подставлена, судится только зов сборщика. Каталог панели — свой: карта пишет туда историю."""
    import importlib.util
    spec = importlib.util.spec_from_file_location("live_map", HERE / "live-map.py")
    card = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(card)
    turns = []
    card.publish_accounts = lambda: None
    card.own_state_dir = card.panel_dir = lambda: tmp
    card.Collector = lambda: SimpleNamespace(flow=None, launches={}, snap=lambda _period: None)
    card.agents_index.turn = lambda *_: None                 # указатель агентов пошёл бы в живой каталог панели
    card.second_server_load.start_if_due = lambda: turns.append(1)
    os.environ["LIVE_MAP_DEADLINE_S"] = "1"
    try:
        card.daemon()
    finally:
        del os.environ["LIVE_MAP_DEADLINE_S"]
    check("живая карта на каждом обороте смотрит, нужен ли замер", True, len(turns) >= 1)
    check("история пробы легла в её каталог, а не в живой", True, (tmp / card.load_history.FILE).is_file())


def main() -> int:
    for name, run in (("команда", command_cases), ("сборщик", collector_cases), ("минута", minute_cases), ("карта", hook_cases)):
        with tempfile.TemporaryDirectory() as tmp:
            try:
                run(Path(tmp))
            except Exception as error:  # noqa: BLE001 — обрыв случая виден строкой
                check(f"{name}: дошёл до конца", "да", f"{type(error).__name__}: {error}")
    print(f"ЗАМЕР ВТОРОГО СЕРВЕРА: путей {total}, неудач {failures}")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
