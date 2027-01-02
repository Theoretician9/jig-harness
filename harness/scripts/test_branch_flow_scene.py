#!/usr/bin/env python3
"""Проба экрана «Сейчас» (scripts/lib/branch_flow_scene.py): что идёт, чей проект, кто кого держит, предел времени.

Стенд свой: репозиторий, журналы, план со спекой, снимки помощников и мест. Боевое не читается.
Дверь мутаций — BRANCH_FLOW_LIB: каталог с копией модулей вкладки (умолчание — scripts/lib).

Прогон: python3 scripts/test_branch_flow_scene.py [--случай имя]
Последняя строка: «СЕТЬ ПРОЕКТОВ: путей N, неудач M».
"""
import datetime as dt
import json
import os
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import test_branch_flow as base  # noqa: E402  — он же ставит путь к модулям вкладки
import branch_flow  # noqa: E402
import branch_flow_plan  # noqa: E402

try:
    import branch_flow_scene as scene  # noqa: E402
except ImportError as error:
    print(f"ПЛОХО · сборщика сети проектов нет: {error}\nСЕТЬ ПРОЕКТОВ: путей 1, неудач 1")
    sys.exit(1)

NOW = base.NOW
scene.LIMIT_S, scene.WALL_S = 60.0, 600.0     # стенд судит содержание; пределы судит case_limit
DAY = dt.date.fromtimestamp(NOW) + dt.timedelta(days=30)
paths = failures = 0
SPEC = """# Спека
## 4. Этапы и шаги
### Дорожка «Папка» (с 30.12)
Карточка `hr.folder`. Два корня (шаг 2) нужны до М1, остальное — потом.
### Этап 1. Ускорение (сутки 1)
| Шаг | Что | После / не вместе |
|---|---|---|
| У1 | Первый, после У9 в тексте | — |
| У2 | Команда `a \\| b` | У1; М1: не один файл |
| У3 | Третий | до М1 |
| У4 | Четвёртый | разрез `big.py` |
### Этап 2. Части (сутки 2)
| Шаг | Что | После |
|---|---|---|
| М1 | Части | У1–У2; У4 не вместе с М1 |
## 5. Дальше
| М1 | не раздел 4 | У4 |
"""


def check(good, name, seen="") -> None:
    global paths, failures
    paths += 1
    failures += not good
    print(f"ок  · {name}" if good else f"ПЛОХО · {name}: {str(seen)[:500]}")


def moment(ago: float) -> str:
    return dt.datetime.fromtimestamp(NOW - ago, dt.timezone.utc).isoformat()


def card(title: str, status: str = "plan", **rest) -> dict:
    return {"title": title, "summary": "Суть", "status": status, "заведено": "2026-12-30", **rest}


def plan_data() -> dict:
    """Текущая веха из трёх пунктов, за ней две вехи шагами."""
    return {"начало": "2026-12-01", "спека": "spec.md", "шаг_карточки": {"hr.step": "У1", "hr.going": "У2", "hr.parts": "М1"},
            "шаги": {step: {"что": f"Шаг {step}", "даёт": "Польза"} for step in ("У1", "У2", "У3", "У4", "М1")},
            "проекты": {"п1": {"карточки": ["hr.by-data"]}, "hr.panel": {"коротко": "Панель", "элементы": ["channel.panel"]}},
            "этапы": [
                {"номер": 0, "имя": "Начатое", "срок": DAY, "пункты": [
                    {"номер": 1, "имя": "Очередь веток: приём и проверки", "срок": DAY, "карточки": ["hr.a", "hr.b", "hr.c", "hr.root"]},
                    {"номер": 2, "имя": "Письма", "коротко": "Письма копий", "срок": DAY, "карточки": ["hr.letter"], "новые": ["hr.evo-*"], "ждёт": "пункта 1 и отчёта одного из серверов"},
                    {"номер": 3, "имя": "Длинные файлы", "срок": DAY, "карточки": ["hr.split"], "файлы": {"было": 3, "что_за_файл": {"scripts/big.py": "Большой файл", "scripts/was.py": "Поделённый"}},
                     "большие": [("scripts/big.py", 3000)]}]},
                {"номер": 1, "имя": "Ускорить", "срок": DAY, "шаги": ["У1", "У2", "У3", "У4"]},
                {"номер": 2, "имя": "Части", "срок": DAY, "шаги": ["М1"]}]}


CARDS = {
    "hr.a": card("Ветки принимаются быстрее", "wip"), "hr.b": card("Проверки идут рядом", "test"), "hr.c": card("Очередь не стоит", "done"),
    "hr.root": card("Зонтик приёма веток", "wip"), "hr.child": card("Дитя зонтика", "wip", spec=".tasks/hr.root/шаг.md"),
    "hr.letter": card("Письмо о сбое", "wip", blocked="ждёт слова владельца"), "hr.evo-sample-36-sboj": card("Сбой при запуске", "wip"),
    "hr.step": card("Папки помощников убраны"), "hr.going": card("Смена уходит сразу", "wip"), "hr.parts": card("Ясные границы", зависит_от="hr.step"),
    "hr.panel-tab": card("Вкладка в панели", "wip", элемент="channel.panel"), "hr.alone": card("Отдельное дело: без плана", "wip", checklist=[{"label": "Первый шаг", "done": True}, {"label": "Второй шаг", "done": False}]),
    "hr.by-data": card("Названа в данных плана", "wip"), "hr.old": card("Давно не трогали", "wip"), "hr.closed": card("Закрыта сегодня", "done"),
    "hr.split": card("Правила деления файлов", "done")}


class Net:
    """Вкладка после двух снимков и сцена на ней."""

    def __init__(self, stand, helpers: dict, copies=None, cards=None, speed=None):
        self.panel = stand.root / "панель"
        (self.panel / "agents").mkdir(parents=True, exist_ok=True)
        (stand.repo / "spec.md").write_text(SPEC, encoding="utf-8")
        rows = [{"id": key, "вид": "помощник", "имя": f"Помощник {key}", "задача": task, "с": "2027-01-01T00:00:00Z",
                 "до": dt.datetime.fromtimestamp(NOW - 30, dt.timezone.utc).isoformat(), "идёт": True, "токены": 7} for key, task in helpers.items()]
        rows.append({**rows[0], "id": "ушёл", "задача": "hr.old", "идёт": False} if rows else {"вид": "сессия", "идёт": True, "задача": "hr.old"})
        (self.panel / "agents" / "live.json").write_text(json.dumps({"v": 1, "строки": rows}), encoding="utf-8")
        (self.panel / "скорость.json").write_text(json.dumps({"ts": moment(60), "добор": 0, "добор_почему": "начатых 9 при пределе 5", "к_взятию": ["hr.parts", "hr.step"], **(speed or {})}), encoding="utf-8")
        self.flow = branch_flow.Flow(stand.log, stand.repo, {}, base.WORDS, branch_flow.make_scrub(copies or {}), plan=plan_data())
        self.cards = cards or CARDS
        for _ in range(2):                       # свежие ветки обходит второй снимок
            self.flow.step(NOW, self.cards, {task: NOW - 600 for task in helpers.values()})
        self.scene = scene.Scene(self.flow, self.panel, HERE / "hooks", "своя")

    def look(self) -> dict:
        self.answer = self.scene.view()
        self.streams = {stream["id"]: stream for stream in self.answer["сеть"]["потоки"]}
        return self.streams

    def states(self, key: str) -> dict:
        return {row.get("id") or row["ключ"]: row["состояние"] for row in self.streams.get(key, {"задачи": []})["задачи"]}


def case_relations(_stand) -> None:
    after = scene.relations(SPEC, ["У1", "У2", "У3", "У4", "М1"])
    check(after["У2"] == {"У1"}, "черта в коде строку не рвёт, «не один файл» — не порядок", after)
    check(after["М1"] == {"У1", "У2", "У3", "hr.folder"}, "промежуток раскрыт, «до М1» перевёрнуто, дорожка держит карточкой", after)
    check(after["У4"] == {"big.py"} and not after["У1"], "«разрез файла» — ждёт файла; текст других клеток связью не стал", after)


def case_projects(stand) -> None:
    """Чей проект у идущей карточки: пункт, зонтик, данные плана, элемент, сама."""
    stand.git("checkout", "-q", "-b", "fresh", "master")
    # Слитую копию правки узнают по секунде автора: у правок ветки она своя, не та, что у начала master.
    for n, (name, tasks) in enumerate((("code.py", ["hr.alone"]), ("many.py", ["hr.old", "hr.b", "hr.c", "hr.step"])), 1):
        (stand.repo / name).write_text("x = 1\n")
        stand.git("add", name)
        stand.git("commit", "-q", f"--date=@{int(NOW) - 100 * n} +0000", "-m", f"Код {name}\n\n" + "\n".join(f"Dev-Map: {task}" for task in tasks))
    stand.git("checkout", "-q", "master")
    net = Net(stand, {"h1": "hr.a", "h2": "hr.a", "h3": "hr.child", "h4": "hr.by-data", "h5": "hr.panel-tab", "h6": "hr.going", "h7": "hr.no-card", "h8": "hr.evo-sample-36-sboj"})
    streams = net.look()
    check(list(streams)[:3] == ["п1", "п2", "п3"] and {"У", "М", "hr.panel", "hr.going", "hr.alone", "hr.no-card"} == set(list(streams)[3:]), "проекты: пункты, вехи и идущее вне их", list(streams))
    check(net.states("п1") == {"hr.a": "go", "hr.b": "done", "hr.c": "done", "hr.root": "wait", "hr.child": "go", "hr.by-data": "go"}, "зонтик и данные плана привели карточки в пункт", net.states("п1"))
    check([row["ключ"] for row in streams["п1"]["задачи"] if row.get("id") == "hr.a"] == ["hr.a#h1", "hr.a#h2"], "на каждого помощника своя строка")
    check((streams["п1"]["сделано"], streams["п1"]["всего"]) == (2, 6), "две строки одной карточки — одна задача", streams["п1"]["всего"])
    check(net.states("hr.panel") == {"hr.panel-tab": "go"} and streams["hr.panel"]["имя"] == "Панель", "элемент карточки ведёт в проект из данных", streams["hr.panel"])
    check(net.states("hr.alone") == {"hr.alone": "go", "hr.alone|шаг0": "done", "hr.alone|шаг1": "none"}, "свежая правка кода — идёт и без помощника, шаги списка рядом", net.states("hr.alone"))
    check("hr.old" not in streams and net.states("п1")["hr.b"] == "done", "правка на четыре карточки и ушедший помощник работой не стали", list(streams))
    check("hr.going" not in net.states("У") and net.states("У")["У|У3|шаг"] == "none", "идущее ушло из вехи своим проектом, шаг без карточек — пустое место", net.states("У"))
    check(net.states("п2")["hr.evo-sample-36-sboj"] == "go", "письмо — в пункте о письмах", net.states("п2"))
    names = {key: stream["имя"] for key, stream in streams.items()}
    check(names["п1"] == "Очередь веток" and names["п2"] == "Письма копий" and all(len(name) <= 24 for name in names.values()), "короткое имя — из данных, нет его — первая мысль названия", names)
    lone = streams["hr.no-card"]["задачи"][0]
    check(lone["имя"] == "Помощник h7" and lone["путь"]["сейчас"], "карточки ещё нет — имя от помощника, путь тем же расчётом", lone)
    check(set(lone["помощник"]) == {"id", "имя", "с"} and abs(lone["свежо"] - NOW + 30) < 1, "о помощнике — только имя и начало", lone)


def case_holders(stand) -> None:
    net = Net(stand, {"h1": "hr.a"})
    streams = net.look()
    holders = {key: {row["кто"]: row["сколько"] for row in stream["держат"]} for key, stream in streams.items()}
    check(holders["п1"] == {}, "идущий проект никто не держит", holders["п1"])
    check(holders["п2"] == {"п1": 1, "ворота:серверы": 1, "ворота:владелец": 1}, "пункт держат пункт из его слов, серверы и слово владельца", holders["п2"])
    check(holders["У"] == {"ворота:место": 3, "п3": 1}, "два шага без предшественника и вставшую задачу держит место, разрез — пункт о файлах, свои шаги — никто", holders["У"])
    check(holders["М"]["У"] == 2, "веху держит веха: шагом спеки и карточкой из «зависит_от»", holders["М"])
    check([row["сколько"] for row in streams["М"]["держат"]] == sorted(holders["М"].values(), reverse=True), "сильнейший первым")
    check([(row.get("id"), row["номер"]) for row in streams["У"]["задачи"] if row.get("номер") == 1] == [("hr.step", 1)], "номер — по порядку взятия")
    gates = {gate["ключ"]: gate["говорит"] for gate in net.answer["сеть"]["ворота"]}
    check(gates == {"место": "начатых 9 при пределе 5", "владелец": None, "серверы": None, "вживую": None}, "ворота места говорят словами службы темпа", gates)
    waits = {row["id"]: row.get("ворота") for row in streams["п1"]["задачи"]}
    check(waits["hr.b"] == "вживую" and waits["hr.c"] is None, "сдано, но не проверено — ждёт проверки вживую", waits)
    done = [row["имя"] for row in streams["п3"]["задачи"] if row["состояние"] == "done"]
    check(done == ["Правила деления файлов", "Поделённый", None], "у пункта о файлах сделанное — карточки и файлы, неизвестное имя — пусто", done)
    check((streams["п3"]["сделано"], streams["п3"]["всего"]) == (3, 4), "«сделано» — столько же, сколько сделанных строк", streams["п3"])
    closed = dict(CARDS, **{"hr.step": card("Папки помощников убраны", "done")})
    later = Net(stand, {"h1": "hr.a"}, cards=closed)
    later.look()
    check(later.streams["М"]["держат"][0] == {"кто": "У", "сколько": 1}, "сделанный шаг и закрытая карточка больше не держат", later.streams["М"]["держат"])


def case_fresh(stand) -> None:
    """Движение идущего — самое позднее: запись помощника, правка ветки карточки (и бумаги тоже) или его собственной ветки."""
    for n, (branch, ago, task) in enumerate((("topic", 600, "hr.a"), ("topic", 20, "hr.b"), ("worktree-agent-h2full", 10, "hr.root"))):
        stand.git("checkout", "-q", *(() if n == 1 else ("-b",)), branch, *(() if n == 1 else ("master",)))
        (stand.repo / "docs").mkdir(exist_ok=True)
        (stand.repo / "docs" / f"{n}.txt").write_text("бумага\n")
        stand.git("add", "docs")
        os.environ["GIT_COMMITTER_DATE"] = f"@{int(NOW) - ago} +0000"
        try:
            stand.git("commit", "-q", f"--date=@{int(NOW) - ago} +0000", "-m", f"Бумага {n}\n\nDev-Map: {task}")
        finally:
            del os.environ["GIT_COMMITTER_DATE"]
    stand.git("checkout", "-q", "master")
    net = Net(stand, {"h1": "hr.a", "h2": "hr.by-data", "h3": "hr.letter"})
    ages = {row["id"]: round(NOW - row["свежо"]) for stream in net.look().values() for row in stream["задачи"] if row["состояние"] == "go"}
    check(ages == {"hr.a": 20, "hr.by-data": 10, "hr.letter": 30}, "свежее записи помощника — правка ветки карточки и правка его ветки", ages)


def case_room(stand) -> None:
    """Место держит, только когда служба темпа сейчас говорит, что мест нет."""
    for name, speed in (("место есть", {"добор": 3, "добор_почему": "свободно 3"}), ("снимок темпа старый", {"ts": moment(3600)}), ("снимок темпа без времени", {"ts": None})):
        net = Net(stand, {"h1": "hr.a"}, speed=speed)
        held = [row["кто"] for stream in net.look().values() for row in stream["держат"]]
        check("ворота:место" not in held and net.streams["У"]["держат"] == [{"кто": "п3", "сколько": 1}], f"{name} — свободного места никто не ждёт", held)
        check({gate["ключ"]: gate["говорит"] for gate in net.answer["сеть"]["ворота"]}["место"] is None, f"{name} — ворота молчат")


def case_waits(stand) -> None:
    """Ворота карточки — из того, чего она ждёт, а не из любого слова причины."""
    said = {"ждёт решения владельца: может ли ревьюер одобрять": ["владелец"], "отложено владельцем 26.12: «сделаем когда дойдём»": ["владелец"],
            "ждёт срока обновления от сервера после репетиции": ["серверы"], "живая проверка — следующая перезагрузка сервера": ["вживую"],
            "дубль hr.other: спека согласована владельцем 09.12": [], "не отдельная задача — регулярная проверка мест, где код ждёт владельца": [],
            "ждёт итога опытов (с 11.12): раскатывать копиям нечего": [], "делается в hr.other (помощник 09.12): отправитель у копии": [], "": [], None: []}
    for words, gates in said.items():
        check(scene.card_gates(words) == gates, f"«{words}»", scene.card_gates(words))
    cards = {**CARDS, "hr.letter": card("Письмо о сбое", "wip", blocked="дубль hr.other: согласовано владельцем")}
    net = Net(stand, {"h1": "hr.a"}, cards=cards)
    row = next(row for row in net.look()["п2"]["задачи"] if row.get("id") == "hr.letter")
    check(row["состояние"] == "wait" and row.get("ворота") is None, "не разобрали — пусто, а не догадка", row)


def case_claims(stand) -> None:
    """Длинный файл пишет помощник другого проекта — он и держит пункт."""
    os.environ["LOG_DIR"] = os.environ["HARNESS_LOG_DIR"] = str(stand.log)
    net = Net(stand, {"h1": "hr.a"})
    net.look()
    guard = net.scene.claims_of
    root = guard.tree_roots()[0]
    row = {"ts": dt.datetime.fromtimestamp(NOW - 60).astimezone().isoformat(), "src": guard.SRC, "event": guard.CLAIM_EVENT, "outcome": "ok", "task": "hr.a",
           "data": {"путь": f"{root}/.claude/worktrees/agent-h1/scripts/big.py", "агент": "h1"}}
    guard.journal_path().write_text(json.dumps(row, ensure_ascii=False) + "\n", encoding="utf-8")
    check(str(guard.journal_path()).startswith(str(stand.root)), "журнал заявок — свой", guard.journal_path())
    check({"кто": "п1", "сколько": 1} in net.look()["п3"]["держат"], "заявка на файл держит пункт о файлах", net.streams["п3"]["держат"])


def case_slim(stand) -> None:
    """В ответе нет того, чего экран не читает; путь плана при этом цел."""
    net = Net(stand, {"h1": "hr.a"})
    rows = [row for stream in net.look().values() for row in stream["задачи"]]
    paths = [row["путь"] for row in rows if row.get("путь")]
    check(paths and all(set(path) <= {"сейчас", "этапы"} and {key for stage in path["этапы"] for key in stage} == {"ключ", "имя", "состояние"} for path in paths), "в пути — этап сейчас и полоска этапов", paths[:1])
    check(not [row for row in rows if row["состояние"] == "done" and "путь" in row], "у сделанного пути нет")
    check(not [row for row in rows if any(value is None for key, value in row.items() if key != "имя")], "пустых полей нет, кроме названия", [row for row in rows if None in row.values()][:2])
    check("доля" in net.flow.path_of("hr.a", CARDS["hr.a"]), "путь, общий с планом, не тронут")


def case_mask(stand) -> None:
    cards = {**CARDS, "hr.evo-sample-29-sboj": card("Сбой при запуске у sample-29", "wip"), "hr.evo-sample-36-sboj": card("Сбой при запуске у sample-36", "wip")}
    net = Net(stand, {"h1": "hr.evo-sample-36-sboj", "h2": "hr.evo-sample-29-sboj"}, copies={"sample-36": "копия", "sample-29": "копия"}, cards=cards)
    net.flow.letters = type("Letters", (), {"seen": {"sample-36": ("aaaaaaa", 5.0), "sample-29": None, "своя": ("bbbbbbb", 6.0)}, "tags": lambda self: {"v1.0.0": "aaaaaaa", "v1.0.1": "aaaaaaa"}})()
    net.flow.state["release"] = {"тег": "v1.0.1", "ts": NOW}
    streams = net.look()
    text = json.dumps(net.answer, ensure_ascii=False)
    check("sample-36" not in text and "sample-29" not in text, "имён копий в ответе нет")
    keys = [row["ключ"] for stream in streams.values() for row in stream["задачи"]]
    check(len(keys) == len(set(keys)), "под маской ключи остались разными", keys)
    first = [row["ключ"] for row in streams["п2"]["задачи"]]
    net.look()
    check(first == [row["ключ"] for row in net.streams["п2"]["задачи"]], "и не меняются от снимка к снимку")
    copies = net.answer["серверы"]["копии"]
    check([(row["имя"], row["версия"], row["свежесть"]) for row in copies] == [("копия 1", "v1.0.0", "new"), ("копия 2", None, "unknown")], "копии: себя нет, без отчёта — неизвестно", copies)


def case_limit(stand) -> None:
    """Не уложилась — исключение, а вкладка оставляет прежний файл с его временем."""
    import branch_flow_tab
    net = Net(stand, {"h1": "hr.a"})
    said = []
    tab = branch_flow_tab.FlowTab.__new__(branch_flow_tab.FlowTab)
    tab.panel, tab.scene, tab.scene_trouble, tab.scene_due = net.panel, net.scene, None, 0.0
    emit, limit, wall_limit = branch_flow_tab.events.emit, scene.LIMIT_S, scene.WALL_S
    branch_flow_tab.events.emit = lambda *args, **data: said.append((args[1], data["data"]["ошибка"]))
    try:
        tab.write_scene({"v": 1, "снято": "первый"})
        file = net.panel / "live-map-scene.json"
        check(json.loads(file.read_text())["снято"] == "первый" and tab.scene_due > 0 and file.stat().st_mode & 0o777 == 0o640, "снимок записан, следующий — в свой срок")
        scene.LIMIT_S = -1.0
        for _ in range(2):
            tab.write_scene({"v": 1, "снято": "второй"})
        check(json.loads(file.read_text())["снято"] == "первый", "не уложилась в предел — прежний снимок со своим временем")
        check(len(said) == 1 and "TooLong" in said[0][1], "беда названа один раз", said)
        check(tab.scene_due > branch_flow_tab.time.monotonic() + 5, "после неудачи сцена ждёт своего срока, а не пробует каждый снимок", tab.scene_due)
    finally:
        branch_flow_tab.events.emit, scene.LIMIT_S = emit, limit
    # Часы стенда свои: на занятой машине по часам проходит вдвое больше предела, а работы нет; потом наоборот.
    real = scene.time
    for name, wall, work, whole in (("на занятой машине сцена собирается: предел — по работе, а не по часам", 2.0, 0.0, True),
                                    ("работы больше предела — сцена не задерживает карту", 0.0, 2.0, False), ("и по часам без конца не ждёт", 60.0, 0.0, False)):
        steps = {"monotonic": iter([0.0]), "process_time": iter([0.0])}
        scene.time = type("Clock", (), {"monotonic": staticmethod(lambda: next(steps["monotonic"], wall)), "process_time": staticmethod(lambda: next(steps["process_time"], work))})
        scene.LIMIT_S, scene.WALL_S = 1.0, 10.0
        try:
            built = bool(net.look())
        except scene.TooLong:
            built = False
        finally:
            scene.time = real
            scene.LIMIT_S, scene.WALL_S = limit, wall_limit
        check(built == whole, name)


def main(argv: list) -> int:
    cases = {name[5:]: case for name, case in globals().items() if name.startswith("case_")}
    for name in [argv[1]] if argv[:1] == ["--случай"] else list(cases):
        print(f"── {name}")
        with tempfile.TemporaryDirectory(prefix="test-branch-flow-scene-") as tmp:
            cases[name](base.Stand(Path(tmp)))
    print(f"СЕТЬ ПРОЕКТОВ: путей {paths}, неудач {failures}")
    return 1 if failures or not paths else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
