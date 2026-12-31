#!/usr/bin/env python3
"""Замер второго сервера: команда входа «нагрузка» и сборщик, который живёт, пока на экран смотрят.

  команда   — настоящий runner-entry: довод и чужая команда отказаны, ответ без доводов процессов, environ не открыт;
              ответ больше потолка и долгий замер обрываются, а не едут;
  сборщик   — зритель есть: замеры копятся в файле панели; ушёл: выход; связи нет: беда словами, прежние замеры целы;
              второй сборщик при живом первом выходит сразу; без зрителя карта его не запускает;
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

    check("без зрителя: сборщик выходит, на второй сервер не ходит", (0, []), (module.main(), asked))
    started = []
    module.start = lambda: started.append(1)
    module.start_if_watched()
    check("без зрителя карта сборщик не запускает", [], started)
    viewer.touch()
    module.start_if_watched()
    module.start_if_watched()
    check("зритель пришёл: запуск один, а не на каждый оборот карты", [1], started)

    # Настоящий вход отвечает один раз, дальше — тем же ответом: на занятой машине трёх замеров иначе не дождаться.
    first = entry("нагрузка")
    replies(first.stdout)
    viewer.touch()
    module.VIEWER_S = 4                 # на занятой машине за полсекунды выходит один замер, а судятся три
    check("зритель ушёл — сборщик вышел сам", 0, module.main())
    module.VIEWER_S = 0.6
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
    check("отметка из будущего вечным зрителем не стала", (0, []), (module.main(), asked))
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


def hook_cases(tmp: Path) -> None:
    """Оборот живой карты: сама карта подставлена, судится только зов сборщика. Каталог панели — свой: карта пишет туда историю."""
    import importlib.util
    spec = importlib.util.spec_from_file_location("live_map", HERE / "live-map.py")
    card = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(card)
    turns = []
    card.publish_accounts = lambda: None
    card.own_state_dir = card.panel_dir = lambda: tmp
    card.Collector = lambda: SimpleNamespace(flow=None, snap=lambda _period: None)
    card.second_server_load.start_if_watched = lambda: turns.append(1)
    os.environ["LIVE_MAP_DEADLINE_S"] = "1"
    try:
        card.daemon()
    finally:
        del os.environ["LIVE_MAP_DEADLINE_S"]
    check("живая карта на каждом обороте смотрит, нужен ли замер", True, len(turns) >= 1)
    check("история пробы легла в её каталог, а не в живой", True, (tmp / card.load_history.FILE).is_file())


def main() -> int:
    for name, run in (("команда", command_cases), ("сборщик", collector_cases), ("карта", hook_cases)):
        with tempfile.TemporaryDirectory() as tmp:
            try:
                run(Path(tmp))
            except Exception as error:  # noqa: BLE001 — обрыв случая виден строкой
                check(f"{name}: дошёл до конца", "да", f"{type(error).__name__}: {error}")
    print(f"ЗАМЕР ВТОРОГО СЕРВЕРА: путей {total}, неудач {failures}")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
