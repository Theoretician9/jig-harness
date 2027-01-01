#!/usr/bin/env python3
"""История нагрузки машины: кольцо постоянного размера, которое живая карта пишет круглые сутки.

  кольцо     — час, сутки и неделя из одних замеров; средние верны; старше срока не показано; размер файла не растёт;
  чужие      — доли из чисел второго сервера не выходят за 0 и 100;
  перезапуск — новый процесс продолжает с того же места и без разрыва;
  разрыв     — машина стояла или перезагрузилась: точек нет, а не ноль;
  файл       — права как у снимка карты, подложенная ссылка чужой файл не портит, битый файл заводится заново;
  прошлое    — новое кольцо берёт общий процессор из журнала процессов, чего там нет — пусто;
  карта      — оборот живой карты пишет историю и без зрителя; сбой записи карту не роняет;
  экран      — кольцо и панель считают одни и те же числа;
  цена       — дописать замер стоит меньше 5 мс процессора, файл меньше 5 МБ при любом числе ядер.

Прогон:
    bash scripts/heavy-slot.sh -- python3 scripts/test_load_history.py
"""
import importlib.util
import json
import os
import stat
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE / "lib"), str(HERE.parent / "harness" / "panel")]
import load_history  # noqa: E402

NOW = 1_800_000_000 // 86400 * 86400
total = failures = 0


def check(name: str, expected, actual) -> None:
    global total, failures
    total += 1
    failures += 0 if expected == actual else 1
    print(f"ок  · {name}" if expected == actual else f"ПЛОХО · {name}: ждали {expected!r}, вышло {actual!r}")


def sample(moment: float, busy: float = 50, boot: str = "a", cores: int = 2) -> dict:
    """Замер машины, у которой с начала времён занято busy % каждого ядра, память 60 %, диск читает 1000 секторов в секунду."""
    t = moment - NOW + 1e6
    return {"в": moment, "загрузка": boot, "ядра": [[t * busy, t * 100]] * (cores + 1), "память": 60.0, "диск": [t * 1000, 0, t * 500], "сеть": [t * 10, t * 20]}


def feed(ring, start: float, end: float, step: float = 10, **kw) -> None:
    moment = start
    while moment <= end:
        ring.add(sample(moment, **kw))
        moment += step


def ring_cases(tmp: Path) -> None:
    path = tmp / "ring"
    ring = load_history.Ring(path)
    feed(ring, NOW - 7200, NOW)
    size = path.stat().st_size
    hour, day, week = (load_history.read(path, name, NOW) for name in ("hour", "day", "week"))
    check("час — шаг 10 секунд, только последний час", (360, True), (len(hour), hour[0]["в"] >= NOW - 3600))
    check("сутки — шаг минута", (True, 60), (119 <= len(day) <= 121, day[1]["в"] - day[0]["в"]))
    check("неделя — шаг 10 минут", (True, 600), (12 <= len(week) <= 13, week[1]["в"] - week[0]["в"]))
    for name, points in (("час", hour), ("сутки", day), ("неделя", week)):
        point = points[-2]
        check(f"{name}: числа точки", (50.0, [50.0, 50.0], 60.0, 512000, 0, 50.0, 10, 20),
              tuple(point[key] for key in ("процессор", "ядра", "память", "чтение", "запись", "диск_занят", "приём", "отдача")))
    feed(ring, NOW + 10, NOW + 3 * 3600)
    check("размер файла постоянный", size, path.stat().st_size)
    check("старое вытеснено: час остался часом", 360, len(load_history.read(path, "hour", NOW + 3 * 3600)))
    check("неделю не писали — прошлое кольца за нынешнее не выдано", [], load_history.read(path, "week", NOW + 30 * 86400))
    ring.add(sample(NOW + 3 * 3600 - 3600 * 2))
    ring.add(sample(NOW + 3 * 3600 - 3600 * 2 + 10))
    check("часы перевели назад: свежие точки целы", 360, len(load_history.read(path, "hour", NOW + 3 * 3600)))
    mixed = load_history.Ring(tmp / "mixed")
    mixed.add({**sample(NOW), "ядра": [[0, 0]] * 3})
    mixed.add({**sample(NOW + 10), "ядра": [[1000, 1000]] * 3})
    mixed.add({**sample(NOW + 20), "ядра": [[1000, 2000]] * 3})
    check("точка минуты — среднее своих замеров, а не последний", 50.0, load_history.read(tmp / "mixed", "day", NOW + 20)[-1]["процессор"])


def foreign_cases(tmp: Path) -> None:
    """Счётчики второго сервера могут быть любыми: ни долей меньше нуля, ни больше ста на графике."""
    files = {"stat": "cpu 0 0 0 0 0 0 0 0\ncpu0 0 0 0 0 0 0 0 0\n", "meminfo": "MemTotal: 1 kB\nMemAvailable: 99999999999999999999 kB\n", "diskstats": "", "net/dev": ""}
    later = {**files, "stat": "cpu 900 0 0 0 0 0 0 0\ncpu0 900 0 0 0 0 0 0 0\n"}
    first = {**files, "stat": "cpu 0 0 0 800 0 0 0 0\ncpu0 0 0 0 800 0 0 0 0\n"}
    ring = load_history.Ring(tmp / "ring")
    for moment, texts in ((NOW, first), (NOW + 10, later)):
        ring.add(load_history.sample(texts.__getitem__, set(), set(), moment))
    point = load_history.read(tmp / "ring", "hour", NOW + 10)[-1]
    check("чужие числа — в пределах от нуля до ста", (100.0, [100.0], 0.0), (point["процессор"], point["ядра"], point["память"]))


def restart_cases(tmp: Path) -> None:
    path = tmp / "ring"
    feed(load_history.Ring(path), NOW - 600, NOW - 40)
    ring = load_history.Ring(path)
    feed(ring, NOW, NOW + 300)
    points = load_history.read(path, "hour", NOW + 300)
    steps = [b["в"] - a["в"] for a, b in zip(points, points[1:])]
    check("перезапуск: прежние точки на месте, счёт продолжен через паузу", (True, 40), (points[0]["в"] < NOW - 500, max(steps)))
    check("первая точка после перезапуска посчитана от прошлого процесса", 50.0, next(p for p in points if p["в"] >= NOW)["процессор"])


def gap_cases(tmp: Path) -> None:
    path = tmp / "ring"
    ring = load_history.Ring(path)
    feed(ring, NOW - 3000, NOW - 2000)
    feed(ring, NOW - 1000, NOW)
    points = load_history.read(path, "hour", NOW)
    check("машина стояла: между точками пусто, нулей нет", (True, []),
          (max(b["в"] - a["в"] for a, b in zip(points, points[1:])) > load_history.GAP_S, [p for p in points if not p["процессор"]]))
    check("первый замер после простоя точкой не стал: он был бы средним за простой", [], [p for p in points if NOW - 1990 < p["в"] < NOW - 990])
    ring.add({**sample(NOW + 10, boot="b"), "ядра": [[5, 10]] * 3, "диск": [0, 0, 0], "сеть": [0, 0]})
    check("перезагрузка: счётчики с нуля точкой не стали", len(points), len([p for p in load_history.read(path, "hour", NOW + 10) if p["в"] >= NOW - 3000]))
    ring.add({**sample(NOW + 20, boot="b"), "ядра": [[10, 20]] * 3, "диск": [0, 0, 0], "сеть": [0, 0]})
    late = load_history.Ring(tmp / "late")
    late.add(sample(NOW))
    late.add({**sample(NOW + 10), "ядра": [[5, 10]] * 3})
    check("номера загрузки нет, а счётчики пошли с начала — тоже разрыв", [], load_history.read(tmp / "late", "hour", NOW + 10))
    check("после неё счёт идёт дальше", 50.0, load_history.read(path, "hour", NOW + 20)[-1]["процессор"])


def file_cases(tmp: Path) -> None:
    path, victim = tmp / "ring", tmp / "victim"
    old = os.umask(0o077)
    feed(load_history.Ring(path), NOW, NOW)
    os.umask(old)
    check("права — как у снимка карты", 0o640, stat.S_IMODE(path.stat().st_mode))
    victim.write_text("чужое", encoding="utf-8")
    path.unlink()
    path.symlink_to(victim)
    feed(load_history.Ring(path), NOW, NOW + 20)
    check("подложенная ссылка: чужой файл цел, кольцо своё", ("чужое", False), (victim.read_text(encoding="utf-8"), path.is_symlink()))
    path.unlink()
    other = tmp / "other"
    feed(load_history.Ring(other), NOW - 50, NOW - 30)
    before = other.read_bytes()
    os.link(other, path)
    feed(load_history.Ring(path), NOW, NOW + 20)
    check("подложенное второе имя чужого кольца: оно цело", True, other.read_bytes() == before)
    path.write_bytes(b"\0" * 100)
    check("битый файл читателю — нет истории", [], load_history.read(path, "hour", NOW))
    feed(load_history.Ring(path), NOW, NOW + 20)
    check("битый файл заведён заново", 2, len(load_history.read(path, "hour", NOW + 20)))
    good = path.read_bytes()
    head = json.loads(good.partition(b"\n")[0])
    for name, old in (("прежней версии", {**head, "v": 0}), ("без строения", {key: value for key, value in head.items() if key != "строение"}),
                      ("другого строения того же размера", {**head, "строение": "[]"}), ("будущей версии", {**head, "v": 99})):
        raw = json.dumps(old, ensure_ascii=False).encode() + b"\n"
        path.write_bytes(raw + good[len(raw):])
        check(f"файл {name}: читателю — нет истории", (len(good), []), (path.stat().st_size, load_history.read(path, "hour", NOW + 20)))
        feed(load_history.Ring(path, past=lambda now: [(now - 600, 25.0, 60.0)]), NOW, NOW + 20)
        points = load_history.read(path, "hour", NOW + 20)
        check(f"файл {name}: заведён новый, с прошлым из журнала", (3, 25.0, 50.0), (len(points), points[0]["процессор"], points[-1]["процессор"]))
    feed(load_history.Ring(path), NOW + 30, NOW + 50, cores=4)
    check("ядер стало больше — кольцо новое, под них", 4, len(load_history.read(path, "hour", NOW + 50)[-1]["ядра"]))
    path.unlink()
    os.mkfifo(path)
    feed(load_history.Ring(path), NOW, NOW + 20)
    check("подложенная труба: кольцо заведено заново", (True, 2), (path.is_file(), len(load_history.read(path, "hour", NOW + 20))))
    check("файла нет — нет истории", [], load_history.read(tmp / "нет", "hour", NOW))


def past_cases(tmp: Path) -> None:
    logs = tmp / "logs"
    logs.mkdir()
    rows = [{"ts": time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(NOW - ago)), "event": "process.sample",
             "data": {"окно_с": 60.0, "ядер": 2, "машина_cpu_с": 5.0, "группы": [{"id": "a", "cpu_с": 20.0}, {"id": "b", "cpu_с": 10.0}], "цена": {"cpu_мс": 900}}} for ago in range(3000, 0, -60)]
    (logs / "process-load.jsonl").write_text("".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows) + '{"обрыв', encoding="utf-8")
    ring = load_history.Ring(tmp / "ring", past=lambda now: load_history.past_cpu(logs, now))
    ring.add(sample(NOW))
    points = load_history.read(tmp / "ring", "day", NOW)
    check("прошлое — сумма по процессам журнала, а не потерянные тики машины", (True, {25.0}), (len(points) >= 49, {p["процессор"] for p in points}))
    check("чего в журнале нет — пусто, а не ноль", (None, None, [None, None]), (points[0]["память"], points[0]["чтение"], points[0]["ядра"]))
    hour = load_history.read(tmp / "ring", "hour", NOW)
    check("минутное прошлое на часовом графике без разрывов", True, max(b["в"] - a["в"] for a, b in zip(hour, hour[1:])) <= load_history.GAP_S)


def card_cases(tmp: Path) -> None:
    spec = importlib.util.spec_from_file_location("live_map", HERE / "live-map.py")
    card = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(card)
    card.publish_accounts = lambda: None
    card.own_state_dir = lambda: tmp
    card.Collector = lambda: SimpleNamespace(flow=None, launches={}, snap=lambda _period: None)
    card.agents_index.turn = lambda *_: None                 # указатель агентов пошёл бы в живой каталог панели
    panel = tmp / "panel"
    panel.mkdir()
    card.panel_dir = lambda: panel
    card.second_server_load.start_if_due = lambda: None      # настоящий второй сервер проба не спрашивает
    os.environ["LIVE_MAP_DEADLINE_S"], ring = "2", load_history.Ring
    try:
        for _ in range(2):
            card.daemon()
            time.sleep(max(0, load_history.EVERY_S - 2))
        card.daemon()
        points = load_history.read(panel / load_history.FILE, "hour", time.time())
        check("экран закрыт, зрителя нет — история копится", True, any(p["память"] is not None and 0 <= p["процессор"] <= 100 for p in points))
        (panel / load_history.FILE).write_bytes(b'{"v": 0}\n' + b"\0" * 5000)
        card.daemon()
        check("карта пережила файл прежнего строения и пишет новый", True, load_history._head((panel / load_history.FILE).read_bytes()) is not None)
        card.load_history.Ring = lambda *a, **kw: (_ for _ in ()).throw(OSError("места нет"))
        check("запись не удалась — карта работает", 0, card.daemon())
    finally:
        load_history.Ring = ring
        del os.environ["LIVE_MAP_DEADLINE_S"]


def screen_cases(tmp: Path) -> None:
    """Один снимок /proc — два счёта: панель меряет сама, пока открыта, и её точки ложатся поверх кольца."""
    import task_manager
    machine = [task_manager._take_machine(), load_history.take()]
    time.sleep(1)
    after = [task_manager._take_machine(), load_history.take()]
    panel = task_manager._point({**machine[0], "at": machine[0]["moment"]}, {**after[0], "at": after[0]["moment"]})
    ring = load_history.Ring(tmp / "ring")
    ring.add(machine[1])
    ring.add(after[1])
    point = load_history.read(tmp / "ring", "hour", after[1]["в"])[-1]
    check("одинаковые поля", sorted(panel), sorted(point))
    check("одинаковое число ядер", len(panel["ядра"]), len(point["ядра"]))
    check("процессор и память сходятся", (True, True), (abs(panel["процессор"] - point["процессор"]) <= 10, abs(panel["память"] - point["память"]) <= 2))


def cost_cases(tmp: Path) -> None:
    ring, spent = load_history.Ring(tmp / "ring"), []
    for _ in range(30):
        begun = time.thread_time()
        ring.add(load_history.take())
        spent.append((time.thread_time() - begun) * 1000)
    check(f"дописать замер, мс процессора: лучший {min(spent):.2f}, средний {sorted(spent)[15]:.2f}", True, min(spent) < 5)
    size = (tmp / "ring").stat().st_size
    check(f"размер файла здесь {size / 1024:.0f} КБ, самый большой {load_history.file_size(load_history.MAX_CORES) / 2**20:.1f} МБ", True, load_history.file_size(load_history.MAX_CORES) < 5 * 2**20)


CASES = {"кольцо": ring_cases, "чужие": foreign_cases, "перезапуск": restart_cases, "разрыв": gap_cases, "файл": file_cases, "прошлое": past_cases,
         "карта": card_cases, "экран": screen_cases, "цена": cost_cases}


def main() -> int:
    for name in [sys.argv[2]] if sys.argv[1:2] == ["--случай"] else CASES:
        with tempfile.TemporaryDirectory() as tmp:
            try:
                CASES[name](Path(tmp))
            except Exception as error:  # noqa: BLE001 — обрыв случая виден строкой
                check(f"{name}: дошёл до конца", "да", f"{type(error).__name__}: {error}")
    print(f"ИСТОРИЯ НАГРУЗКИ: путей {total}, неудач {failures}")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
