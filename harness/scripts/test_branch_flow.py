#!/usr/bin/env python3
"""Проба вкладки «Ветки и выпуски» живой карты (scripts/lib/branch_flow.py и запись снимка).

Каждый случай строит свой стенд: свой репозиторий, свой каталог журналов, своя очередь, свои
замки. Боевые журналы не читаются. Дверь мутаций — BRANCH_FLOW_LIB: каталог с копией
branch_flow.py и branch_flow_facts.py (умолчание — scripts/lib).

Прогон: python3 scripts/test_branch_flow.py [--случай имя]
Последняя строка: «ВЕТКИ И ВЫПУСКИ: путей N, неудач M».
"""
import datetime as dt
import fcntl
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import yaml

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE / "lib"))
if os.environ.get("BRANCH_FLOW_LIB"):
    sys.path.insert(0, os.environ["BRANCH_FLOW_LIB"])
import branch_flow  # noqa: E402
from stand import git_with  # noqa: E402

CONFIG = next(p for p in (HERE.parent / "harness" / "config", HERE.parent / "config") if (p / "live-map-flow.yaml").exists())
WORDS = yaml.safe_load((CONFIG / "live-map-flow.yaml").read_text(encoding="utf-8"))
# Целое: git хранит дату коммита в секундах, с дробью возраст правки округлялся бы на секунду больше.
NOW = int(time.time())
stand_git = git_with(config=("user.name=a", "user.email=a@a"))
paths = failures = 0


def check(good, name, seen="") -> None:
    global paths, failures
    paths += 1
    failures += not good
    print(f"ок  · {name}" if good else f"ПЛОХО · {name}: {str(seen)[:400]}")


class Stand:
    """Свой репозиторий с веткой, журналы, очередь и карточки."""

    def __init__(self, root: Path):
        self.root, self.log, self.repo = root, root / "log", root / "repo"
        for name in ("заявки", "взяты", "готовы", "держатся"):
            (self.log / "merge-queue" / name).mkdir(parents=True)
        self.repo.mkdir()
        self.git("init", "-q", "-b", "master")
        self.commit("начало")
        self.cards = {"hr.one": {"title": "Поиск находит письма быстрее", "summary": "Суть <b>первой</b> задачи"}}
        self.state, self.locks, self.extra = {}, [], {}

    def git(self, *args) -> str:
        return stand_git(self.repo, *args)

    def commit(self, subject: str, task: str = "") -> str:
        self.git("commit", "-q", "--allow-empty", "-m", subject + (f"\n\nDev-Map: {task}" if task else ""))
        return self.git("rev-parse", "HEAD")

    def branch(self, name: str, subject: str, task: str = "") -> None:
        self.git("checkout", "-q", "-b", name, "master")
        self.commit(subject, task)
        self.git("checkout", "-q", "master")

    def row(self, journal: str, event: str, ago: float, outcome="ok", **data) -> None:
        ts = dt.datetime.fromtimestamp(NOW - ago).astimezone().isoformat()
        with open(self.log / journal, "a", encoding="utf-8") as fh:
            fh.write(json.dumps({"v": 1, "ts": ts, "event": event, "outcome": outcome, "data": data}, ensure_ascii=False) + "\n")

    def merge(self, event: str, ago: float, **data) -> None:
        data.setdefault("пачка", {"id": "p0"})
        self.row("merge-queue.jsonl", f"mq.{event}", ago, **data)

    def train(self, event: str, ago: float, **data) -> None:
        self.row("release-train.jsonl", f"train.{event}", ago, **data)

    def request(self, folder: str, name: str, **fields) -> None:
        stamp = dt.datetime.fromtimestamp(NOW - 300).astimezone().isoformat()
        place = len(list((self.log / "merge-queue").glob("*/*.json")))
        (self.log / "merge-queue" / folder / f"{place:03}.json").write_text(
            json.dumps({"ветка": name, "подано": stamp, "когда": stamp, **fields}, ensure_ascii=False), encoding="utf-8")

    def pack(self, *names, round_no=1, pid=None, since=600, reason="первый круг") -> None:
        (self.log / "merge-queue" / "пачка-идёт.json").write_text(json.dumps(
            {"пачка": "p1", "ветки": names, "с": NOW - since, "раунд": round_no, "причина_раунда": reason,
             "слиятель": pid or os.getpid()}, ensure_ascii=False), encoding="utf-8")

    def lock(self, name: str) -> None:
        handle = open(self.log / name, "a")
        fcntl.flock(handle, fcntl.LOCK_EX)
        self.locks.append(handle)

    def look(self, helpers=None, now=NOW, copies=None, plain=None, **options) -> dict:
        flow = branch_flow.Flow(self.log, self.repo, self.state, WORDS, branch_flow.make_scrub(copies or {}), release_wait_min=180,
                                plain=plain, **options)
        flow.step(now, self.cards, helpers or {})      # ветки обходит второй снимок процесса
        view, self.past = flow.step(now, self.cards, helpers or {})
        self.asks, self.flow = flow.asks(), flow
        self.state = json.loads(json.dumps(flow.state, ensure_ascii=False))
        return view


def case_empty(s: Stand) -> None:
    view = s.look()
    check(view["сейчас"]["текст"] == "Очередь веток пуста", "пустая очередь названа пустой", view["сейчас"])
    check(any("ещё не заведён" in t for t in view["беды"]), "нет журнала — сказано словами", view["беды"])
    check(view["выпуск"]["последний"] is None and not view["выпуск"]["идёт"], "выпусков не было — не выдуманы", view["выпуск"])
    check(view["выкаты"]["сейчас"] == "Записей об установках на этом сервере нет", "выкатов нет — сказано", view["выкаты"])
    check("не бывает" in s.look(own_deploys=False)["выкаты"]["сейчас"], "сервер без продукта — выкатов тут не бывает")


def case_queue(s: Stand) -> None:
    s.branch("b1", "Поиск: быстрый путь", "hr.one")
    s.branch("b2", "Почта уходит сразу")
    s.branch("b3", "fix stuff")
    s.pack("b1", "b2")
    s.request("взяты", "b1")
    s.request("заявки", "b3")
    s.request("заявки", "b4", первой=True)
    s.request("готовы", "b5", после="b1")
    view = s.look()
    pack = view["пачка"]
    check(pack["этап"] == "проверяется" and len(pack["ветки"]) == 2, "ветки одной пачки вместе, этап «проверяется»", pack)
    check(view["сейчас"]["текст"] == "Проверяются вместе 2 ветки", "строка «что сейчас»", view["сейчас"])
    check(pack["ветки"][0]["заголовок"] == "Поиск находит письма быстрее", "описание — из карточки задачи", pack["ветки"][0])
    check(pack["ветки"][1]["заголовок"] == "Почта уходит сразу", "карточки нет — тема коммита", pack["ветки"][1])
    queue = view["очередь"]
    check([c["ветка"] for c in queue] == ["b4", "b3"], "срочная впереди, взятая пачкой второй раз не стоит", queue)
    check("2 ветки на проверке" in queue[1]["ждёт"] and "1 ветка" in queue[1]["ждёт"], "сказано, за кем стоит", queue[1])
    check(not queue[1]["описана"] and "нет" in queue[1]["заголовок"], "ветка без описания не пропала", queue[1])
    check("Поиск находит" in view["готовы"][0]["ждёт"], "готовая ждёт названную ветку", view["готовы"])


def case_stages(s: Stand) -> None:
    s.branch("b1", "Правка", "hr.one")
    s.pack("b1", round_no=0)
    check(s.look()["пачка"]["этап"] == "собирается", "круга ворот ещё не было — собирается")
    s.lock("server-turn-train.lock")
    pack = s.look()["пачка"]
    check(pack["тон"] == "ждёт" and "второй сервер" in pack["сейчас"], "второй сервер у выпуска — так и сказано", pack)
    s.pack("b1", round_no=0, since=5)
    check(s.look()["пачка"]["с"] < NOW - 500, "метка двигает начало, пока пачка ждёт, — минуты не обнуляются")
    s.lock("server-turn-pack.lock")
    s.pack("b1", round_no=2, reason="деление красной пачки: префикс 1 из 2")
    pack = s.look()["пачка"]
    check("первые 1 из 2" in pack["сейчас"] and pack["повтор"] and pack["этап_с"] > pack["с"] + 500,
          "повторный круг: какая часть пачки проверяется и с какого мига", pack)
    s.pack("b1", round_no=3, reason="небывалый круг")
    check("небывалый круг (новое название" in s.look()["пачка"]["сейчас"], "незнакомая причина видна с пометкой")
    s.merge("префикс", 1, ветки=["b1"], итог="зелёный", красные=[])
    check(s.look()["пачка"]["этап"] == "сливается", "вся пачка зелёная — сливается")
    s.pack("b1", round_no=1, pid=2 ** 22 + 7)
    dead = s.look()
    check(dead["пачка"]["тон"] == "беда" and dead["сейчас"]["почему"], "ведущий пачку умер — беда, а не работа", dead["пачка"])


def case_slow(s: Stand) -> None:
    for n in range(4):
        s.merge("слито", 5000 - n, ветка=f"x{n}", итог="слито", пачка={"id": f"i{n}", "шаги_с": {"ворота": 500, "всего": 900, "ждёт поезд": 300}})
    s.branch("b1", "Правка", "hr.one")
    s.pack("b1", since=800)
    check(not s.look()["пачка"]["долго"], "800 с при обычных 600 — ещё не долго")
    s.pack("b1", since=1000, round_no=0)
    line = s.look()["сейчас"]
    check("Дольше обычного: обычно около 10 мин" in (line["почему"] or ""), "дольше обычного — с причиной; ожидание выпуска не в счёт", line)


def case_returned(s: Stand) -> None:
    s.branch("b1", "Поиск: быстрый путь", "hr.one")
    s.branch("b2", "Почта: повтор")
    (s.repo / "f").write_text("1")
    s.git("add", "f")
    s.commit("Почта: повтор")
    s.branch("b3", "Доска: цвет")
    s.branch("other", "Поиск: быстрый путь", "hr.other")
    s.request("заявки", "other")
    for ago in (900, 800):
        s.merge("ворота", ago, ветка="b1", итог="ворота", причина="красные", красные=["сторож"])
    s.merge("конфликт", 700, ветка="b2", итог="конфликт")
    s.merge("слито", 600, ветка="b2-new", итог="слито", дерево=s.git("rev-parse", "HEAD^{tree}"))
    s.merge("новинка", 500, ветка="b3", итог="небывалый-итог")
    view = s.look(helpers={"hr.one": NOW - 120})
    cards = {c["ветка"]: c for c in view["вернулись"]}
    check(set(cards) == {"b1", "b3"}, "слитая под другим именем в вернувшихся не стоит, а тёзка правки у чужой задачи не прячет", list(cards))
    check(cards["b1"]["сейчас"] == "Проверка нашла ошибку" and cards["b1"]["раз"] == 2, "почему вернулась и который раз", cards["b1"])
    check("работает помощник" in cards["b1"]["чинит"] and "не записано" in cards["b3"]["чинит"], "кто чинит — если известно", cards)
    check("небывалый-итог (новое название" in cards["b3"]["сейчас"], "незнакомый итог виден с пометкой", cards["b3"])
    s.row("merge-queue.jsonl", "mq.ворота", 5, "error", ветка="b3", итог="ворота", причина="предпроверка", предпроверка=[])
    s.look()
    check(sum(i["вид"] == "вернулась" for i in s.past["недавно"]["история"]) == 3, "предпроверка без подачи — не возврат", s.past["недавно"])
    s.request("взяты", "b1", первой=True)
    s.merge("возврат", 10, ветка="b1", причина_возврата="хвост")
    view = s.look()
    check(cards["b1"]["что"] == ["проверка защиты от опасных команд"] and cards["b1"]["что_имена"] == ["сторож"], "имя проверки — словом, исходное — вторым планом", cards["b1"])
    check("b1" not in [c["ветка"] for c in view["вернулись"]] and "соседняя ветка" in view["очередь"][0]["сейчас"],
          "поданная снова ушла из вернувшихся, возврат в очередь объяснён", view["очередь"])


def case_release(s: Stand) -> None:
    base = s.git("rev-parse", "HEAD")
    s.train("day", 9000, решение="выпуск", состояние=2, тег="v1.0.0", срез_проекта=base)
    s.commit("Поиск", "hr.one")
    s.lock("merge-queue.lock")
    view = s.look()["выпуск"]
    check(view["последний"]["тег"] == "v1.0.0" and view["войдёт"] == ["Поиск находит письма быстрее"], "последний выпуск и что войдёт", view)
    check("опустеет очередь" in view["следующий"] and abs(view["следующий_до"] - (NOW - 9000 + 180 * 60)) < 2, "когда следующий и чего ждёт", view)
    s.train("cut", 300, срез_проекта=s.git("rev-parse", "HEAD"))
    s.train("stage", 200, стадия="6г", фаза="начало")
    s.train("stage", 190, стадия="ворота", фаза="начало")
    check(s.look()["выпуск"]["тон"] == "беда", "ход открыт, а замка нет — оборвался")
    s.lock("release-train-day.lock")
    view = s.look()["выпуск"]
    check(view["идёт"] and [x["состояние"] for x in view["шаги"]] == ["прошёл", "прошёл", "идёт", "будет", "будет", "будет"], "где выпуск сейчас", view["шаги"])
    check("пробный сервер" in view["сейчас"] and "полная проверка" in view["сейчас"], "обе идущие рядом стадии названы", view["сейчас"])
    s.train("stage", 180, стадия="новая-стадия", фаза="начало")
    check("новая-стадия (новое название" in s.look()["выпуск"]["сейчас"], "незнакомая стадия видна с пометкой")
    s.train("stage", 100, стадия="ворота", фаза="конец", код=1)
    s.train("day", 90, решение="не поехал", состояние=3, причина="прошлого зелёного среза нет", красные="сторож")
    s.train("skip", 30, причина="пропуск: срез не изменился")
    refused = s.look()["выпуск"]
    check(refused["отказ"]["где"] == "Идёт полная проверка" and refused["отказ"]["почему"] == "Проверка нашла ошибку"
          and refused["отказ"]["что_имена"] == ["сторож"] and "не приняты" in refused["отказ"]["теперь"], "отказ: этап, причина, что дальше", refused)
    check("исправлено" in refused["следующий"], "после отказа следующий ждёт починки", refused["следующий"])


def case_history(s: Stand) -> None:
    s.git("checkout", "-q", "-b", "gone")
    (s.repo / "f").write_text("1")
    s.git("add", "f")
    s.commit("Поиск", "hr.one")
    tree = s.git("rev-parse", "HEAD^{tree}")
    s.git("checkout", "-q", "master")
    s.git("merge", "-q", "--ff-only", "gone")
    s.git("branch", "-q", "-d", "gone")
    s.merge("слито", 5 * 86400, ветка="old", итог="слито")
    s.merge("слито", 60, ветка="gone", итог="слито", дерево=tree)
    s.row("deploy-results.jsonl", "deploy.result", 30, "error", тег="deploy-1", итог="откат")
    view = s.look()
    recent = s.past["недавно"]["история"]
    check([i["вид"] for i in recent][:2] == ["выкат", "слита"], "лента по времени, новое сверху", recent)
    check(recent[1]["заголовок"] == "Поиск находит письма быстрее", "удалённая ветка описана по дереву слитого коммита", recent[1])
    check(view["раньше"] == 1 and len(s.past["раньше"]["история"]) == 1, "старше вчерашнего — отдельно", view["раньше"])
    check(view["выкаты"]["последний"]["успех"] is False, "неудачный выкат назван", view["выкаты"])
    s.look()
    check(len(s.past["недавно"]["история"]) == len(recent), "второй проход тех же строк не удваивает")


def case_broken(s: Stand) -> None:
    s.merge("слито", 60, ветка="a", итог="слито")
    with open(s.log / "merge-queue.jsonl", "a", encoding="utf-8") as fh:
        fh.write('{"оборвано\n[1]\n{"ts": "x", "event": "mq.слито", "data": 5}\n')
    (s.log / "merge-queue" / "заявки" / "9.json").write_text("{", encoding="utf-8")
    (s.log / "merge-queue" / "пачка-идёт.json").write_text("не json", encoding="utf-8")
    s.train("day", 50, решение="выпуск", состояние=2, тег="v1", срез_проекта="нет-такого")
    os.chmod(s.log / "release-train.jsonl", 0)
    view = s.look()
    check(any("повреждён: 3 записи" in t for t in view["беды"]), "битые строки сочтены и названы", view["беды"])
    if os.geteuid():
        check(any("Журнал выпусков не читается: нет прав" in t for t in view["беды"]), "нет прав — сказано", view["беды"])
    check(view["пачка"] is None and view["сейчас"]["слияние"], "целые записи показаны, страница собрана", view["сейчас"])


def case_words(s: Stand) -> None:
    """Описание простыми словами: по вершине, без ожидания, одно на ветку, историю задним числом не трогает."""
    s.branch("b1", "Поиск: быстрый путь", "hr.one")
    s.request("заявки", "b1")
    s.merge("слито", 5 * 86400, ветка="old", итог="слито")
    tip = s.git("rev-parse", "b1")
    card = s.look()["очередь"][0]
    check(card["пометка"] == "Описание готовится" and card["заголовок"] == "Поиск находит письма быстрее", "описания ещё нет — прежний заголовок с пометкой", card)
    check([(a["ветка"], a["вершина"], a["число"]) for a in s.asks] == [("b1", tip, 1)], "просим одну ветку, старую слитую — нет", s.asks)
    plain = {tip: {"что": "Письма найдутся сразу", "зачем": "Сейчас поиск идёт минуту", "когда": NOW}}
    card = s.look(plain=plain)["очередь"][0]
    check(card["заголовок"] == "Письма найдутся сразу" and card["зачем"] and not card["пометка"] and not s.asks, "описание есть — на странице и второй раз не просим", card)
    s.git("checkout", "-q", "b1")
    s.commit("Поиск: ещё правка", "hr.one")
    s.git("checkout", "-q", "master")
    card = s.look(plain=plain)["очередь"][0]
    check(card["заголовок"] == "Письма найдутся сразу" and len(s.asks) == 1, "вершина сдвинулась — просим новое, пока стоит прежнее", card)
    refused = {s.git("rev-parse", "b1"): {"отказ": "длинно", "когда": NOW}}
    card = s.look(plain=refused)["очередь"][0]
    check(not card["пометка"] and not s.asks, "писатель отказался — не ждём и не просим снова", card)


def case_titles(s: Stand) -> None:
    """Неразобранное письмо и обрезанные слова владельца — по-человечески; сменённая ветка не зовёт чинить."""
    s.cards["hr.letter"] = {"title": "? от sample-35: red-probes", "summary": "Запись сети серверов: от sample-35, вид ?"}
    s.cards["hr.word"] = {"title": "а тебе надо " * 9 + "ра", "завёл": "scripts/map-from-message.py"}
    s.branch("b1", "Карта: письмо", "hr.letter")
    s.branch("b2", "Карта: слова", "hr.word")
    s.request("заявки", "b1")
    s.request("заявки", "b2")
    letter, word = s.look()["очередь"]
    check("вид ?" not in json.dumps(letter, ensure_ascii=False), "сырой текст письма на страницу не идёт", letter)
    check(branch_flow.human_title(s.cards["hr.letter"], []) == "Новое письмо с другого сервера, ещё не разобрано", "неразобранное письмо названо письмом")
    check("Карта" in s.flow.letter_title("hr.letter", {"title": "? от sample-35: x", "status": "wip"}), "письмо с веткой названо по ветке, а не «не разобрано»")
    check(word["заголовок"].endswith("надо…"), "обрезанные слова владельца — по целому слову с многоточием", word["заголовок"])
    s.branch("old", "Виджет", "hr.widget")
    s.merge("ворота", 900, ветка="old", итог="ворота", причина="красные", красные=["нечто"])
    check([c["что"] for c in s.look()["вернулись"]] == [["другая проверка"]], "незнакомая проверка не пропала")
    time.sleep(1.1)      # порядок веток — по времени правки, а оно в git целыми секундами
    s.branch("new", "Виджет: перенос", "hr.widget")
    check(not s.look()["вернулись"], "ветку сменила новая с той же карточкой — чинить старую не зовём")


def case_refused(s: Stand) -> None:
    """Отклонённая отметка готовности: сама не подастся — ждёт автора."""
    s.branch("b1", "Поиск: быстрый путь", "hr.one")
    s.branch("b2", "Почта: повтор", "hr.two")
    s.request("готовы", "b1", причина="вершина сдвинулась после отметки 7b82a486f5")
    s.request("готовы", "b2", причина="чего-то новое")
    moved, other = s.look()["готовы"]
    check(moved["тон"] == "беда" and moved["сейчас"] == "Вернулась до очереди, ждёт автора" and "заново" in moved["ждёт"], "отклонённая отметка ждёт автора", moved)
    check("сама" not in moved["ждёт"] and "7b82a486f5" in moved["что_имена"][0], "сама в очередь не встанет; исходная причина — вторым планом", moved)
    check("не пропустила" in other["ждёт"] and other["что_имена"] == ["чего-то новое"], "незнакомая причина не пропала", other)


def case_successor(s: Stand) -> None:
    """Свежее дерево помощника на вершине master чужих трейлеров своими не делает и вернувшуюся не прячет."""
    s.branch("old", "Виджет", "hr.widget")
    s.merge("ворота", 900, ветка="old", итог="ворота", причина="красные", красные=["нечто"])
    time.sleep(1.1)      # порядок веток — по времени правки, а оно в git целыми секундами
    s.commit("Соседняя правка", "hr.widget")
    s.git("branch", "-q", "empty")
    flow = branch_flow.Flow(s.log, s.repo, {}, WORDS, branch_flow.make_scrub({}))
    seen = [bool(flow.step(NOW, s.cards, {}) and flow.state["fresh"]) for _ in range(3)]
    check(seen == [False, True, True], "ветки обходит второй снимок процесса, первый берёт прежнее", seen)
    check([c["ветка"] for c in s.look()["вернулись"]] == ["old"], "ветка без своих коммитов — не преемница")
    s.branch("new", "Виджет: перенос", "hr.widget")
    check(not s.look()["вернулись"], "ветка со своим неслитым коммитом — преемница")


def case_mask(s: Stand) -> None:
    """Название задачи и причина ожидания — чужой текст: ключ, адрес, почта и путь к файлу на страницу не едут."""
    key = "ghp_" + "a1B2" * 9  # не-секрет: образец пробы
    said = branch_flow.scrubbed({"план": [{"имя": f"Ключ {key} на 203.0.113.77", "ждёт": "файла /etc/harness/secrets/bot.token от dev@firma.example"}]}, branch_flow.make_scrub({}))
    check(not [word for word in (key, "203.0.113.77", "/etc/", "bot.token", "dev@") if word in str(said)], "ключ, адрес, путь и почта закрыты", said)
    check(branch_flow.make_scrub({})("ветка fix/a и scripts/lib/a.py, https://a.example/b/c") == "ветка fix/a и scripts/lib/a.py, https://a.example/b/c", "ветка, путь в проекте и ссылка целы")


def case_delay(s: Stand) -> None:
    """Описания не будет сейчас — сказано почему, а не «готовится»."""
    s.branch("b1", "Поиск: быстрый путь", "hr.one")
    s.request("заявки", "b1")
    flow = branch_flow.Flow(s.log, s.repo, {}, WORDS, branch_flow.make_scrub({}))
    for why, said in (("предел вызовов", "завтра"), ("модель не ответила", "не отвечает"), ("писатель упал", "сломалась"), (None, "готовится")):
        flow.delay = why
        note = flow.step(NOW, s.cards, {})[0]["очередь"][0]["пометка"]
        check(said in note, f"описания нет, причина «{why}» — словами", note)


def case_writer(s: Stand) -> None:
    """Писатель описаний с подставной дверью модели: суд ответа, повтор с причиной, пауза, один вопрос на вершину."""
    s.branch("b1", "Поиск: быстрый путь", "hr.one")
    s.request("заявки", "b1")
    s.look()
    folder, door = s.root / "state", s.root / "door.py"
    folder.mkdir()
    (folder / branch_flow.ASKS).write_text(json.dumps(s.asks, ensure_ascii=False), encoding="utf-8")
    door.write_text("import sys, pathlib\nhere = pathlib.Path(__file__).parent\nasked = here / 'asked'\n"
                    "text = pathlib.Path(sys.argv[sys.argv.index('--вопрос-файл') + 1]).read_text()\n"
                    "(here / 'args').write_text(' '.join(sys.argv))\n"
                    "with open(asked, 'a') as fh: fh.write(text + '\\n=====\\n')\n"
                    "answers = (here / 'answers').read_text().splitlines()\n"
                    "answer = answers[min(len(asked.read_text().split('=====')) - 2, len(answers) - 1)]\n"
                    "sys.exit(int(answer)) if answer.isdigit() else print(answer)\n", encoding="utf-8")

    def write(*answers) -> tuple:
        (s.root / "asked").unlink(missing_ok=True)
        (s.root / "answers").write_text("\n".join(a if isinstance(a, str) else json.dumps(a, ensure_ascii=False) for a in answers))
        env = {**os.environ, "HARNESS_LOG_DIR": str(s.log), "LOG_DIR": str(s.log), "LIVE_MAP_STATE_DIR": str(folder), "PROJECT_DIR": str(s.repo), "ASK_MODEL_BIN": str(door)}
        done = subprocess.run([sys.executable, os.environ.get("BRANCH_WRITER_BIN") or str(HERE / "branch-descriptions.py")], env=env, capture_output=True, text=True)
        book = json.loads((folder / branch_flow.PLAIN).read_text(encoding="utf-8")) if (folder / branch_flow.PLAIN).exists() else {}
        asked = (s.root / "asked").read_text().split("=====")[:-1] if (s.root / "asked").exists() else []
        return book, asked, done.stderr[-300:]

    good = {"что": "Письма найдутся сразу", "зачем": "Сейчас поиск идёт минуту"}
    book, asked, err = write("2")
    check(book.get("пауза_до", 0) > time.time() and not book["описания"], "модель молчит — пауза, страница живёт дальше", (book, err))
    check(write(good)[1] == [], "в паузу модель не зовётся")
    (folder / branch_flow.PLAIN).unlink()
    tip = s.asks[0]["вершина"]
    book, asked, err = write({"что": "Гейт в scripts/x.py чинится", "зачем": "Сейчас плохо"}, good)
    check(book["описания"][tip]["что"] == good["что"] and "не принят" in asked[1], "слово смены отвергнуто, повтор знает причину", (book, asked, err))
    check("Поиск: быстрый путь" in asked[0] and "Dev-Map" not in asked[0], "в вопросе темы правок без служебных строк", asked[0][-300:])
    check(write(good)[1] == [], "вершина описана — второй раз не спрашиваем")
    (folder / branch_flow.PLAIN).unlink()
    book, asked, err = write({"что": "Очень " * 30, "зачем": "Сейчас плохо"})
    check(len(asked) == 2 and "--зачем описание-ветки-замер" in (s.root / "args").read_text(), "прогон со своим каталогом считается отдельно от живого")
    (folder / branch_flow.PLAIN).unlink()
    crashed = write("не json")[0]
    check(crashed.get("почему") == "писатель упал", "падение писателя записано для страницы", crashed)
    (folder / branch_flow.PLAIN).unlink()
    book, asked, err = write({"что": "Очень " * 30, "зачем": "Сейчас плохо"})
    check(len(asked) == 2 and "отказ" in book["описания"][tip], "два негодных ответа — отказ записан, круга нет", (book, len(asked), err))


def case_private(s: Stand) -> None:
    s.cards["hr.one"] = {"title": "Письмо от sample-35 про 10.1.2.3 и ivan@mail.ru", "summary": "ключ ghp_" + "a1B2" * 9}
    s.branch("b1", "Правка", "hr.one")
    s.request("заявки", "b1")
    s.branch("agent-vasyakey", "Перейди на vasya", "hr.none")
    s.request("заявки", "agent-vasyakey")
    text = json.dumps(s.look(copies={"sample-35": "копия", "vasya-f3d": "аккаунт"}), ensure_ascii=False)
    for secret in ("sample-35", "vasya", "10.1.2.3", "ivan@", "ghp_"):
        check(secret not in text, f"на страницу не уходит: {secret[:5]}")


def case_stale(s: Stand) -> None:
    """Смена сборщика раз в минуту — не «данные устарели»: порог снимка её переживает."""
    os.environ.update({"LOG_DIR": str(s.log), "HARNESS_LOG_DIR": str(s.log), "PROJECT_DIR": str(s.repo), "PANEL_STATE_DIR": str(s.root)})
    import branch_flow_tab
    tab = branch_flow_tab.FlowTab(s.root, {}, release_on=True, own_deploys=False)
    for period, limit in ((5, 90), (60, 180)):
        tab.snap(period, dt.datetime.now().astimezone(), s.cards, {})
        shot = json.loads((s.root / "live-map-flow.json").read_text(encoding="utf-8"))
        check(shot["порог_с"] == limit and shot["период_с"] == period, f"период {period} с — устареет через {limit} с", shot.get("порог_с"))


def case_link(s: Stand) -> None:
    """Ссылка, подложенная на прежнее предсказуемое имя временного файла, запись не уводит."""
    spec = importlib.util.spec_from_file_location("live_map", os.environ.get("LIVE_MAP_BIN") or HERE / "live-map.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    victim, target = s.root / "чужой", s.root / "live-map-flow.json"
    victim.write_text("цел")
    (s.root / f".{target.name}.{os.getpid()}.tmp").symlink_to(victim)
    module.write_atomic(target, "снимок", 0o640)
    check(victim.read_text() == "цел" and target.read_text() == "снимок", "запись снимка не идёт по подложенной ссылке")
    check(target.stat().st_mode & 0o777 == 0o640, "права снимка 0640", oct(target.stat().st_mode))


def main(argv: list) -> int:
    cases = {name[5:]: case for name, case in globals().items() if name.startswith("case_")}
    chosen = [argv[1]] if argv[:1] == ["--случай"] else list(cases)
    for name in chosen:
        print(f"── {name}")
        with tempfile.TemporaryDirectory(prefix="test-branch-flow-") as tmp:
            cases[name](Stand(Path(tmp)))
    print(f"ВЕТКИ И ВЫПУСКИ: путей {paths}, неудач {failures}")
    return 1 if failures or not paths else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
