"""План работ для вкладки живой карты: сейчас, дальше, потом — с задачами и местом каждой.

Данные — dev-plan.yaml в корне проекта: пересказ раздела 4 спеки развития, их сверяет проба
scripts/test_branch_flow_plan.py. Сделанное считает код по статусам карточек карты задач, а у
пункта про большие файлы — по отметкам долга кода. Место задачи — тоже по данным: где стоит её
ветка, работает ли над ней помощник, что в карточке; не видно — так и сказано. У копии файла
плана нет — нет и раздела на странице.
"""
from __future__ import annotations

import csv
import datetime as dt
import fnmatch
import hashlib
import re
import subprocess
from collections import Counter
from pathlib import Path

import code_debt
import yaml_fast

PLAN = "dev-plan.yaml"
DONE = frozenset({"test", "done", "принято"})
CHECKED = frozenset({"done", "принято"})      # проверено; test — сделано, но ждёт живой проверки
OPEN = frozenset({"plan", "wip"})
NEW_LETTER = "Новые письма с других серверов, ещё не разобраны"
STARTED_LETTER = "Письма с других серверов без понятного названия, работа уже начата"
# Место задачи: (слова, близость к концу). Список на странице идёт от ближних к концу.
UNNAMED = (NEW_LETTER, STARTED_LETTER)
PLACES = {
    "сливается": ("принимается в основную версию", 9), "проверяется": ("проверяется", 8), "собирается": ("готовится к проверке", 8),
    "в_очереди": ("в очереди", 7), "готова": ("готова, встанет в очередь", 6), "отложена": ("отложена из-за помехи", 5),
    "ревью": ("у другого помощника на проверке", 5), "вернулась": ("вернулась с ошибкой, надо чинить", 4), "пишется": ("пишется", 4),
    "слита": ("принята в основную версию, осталось проверить и закрыть", 3), "не_подана": ("сделано, на проверку ещё не отправлено", 3),
    "ждёт": ("ждёт", 2), "неясно": ("статус не определён", 1), "не_начата": ("не начата", 0),
}
# Место → (состояние на линии плана, чего ждёт). Причину места «ждёт» называет сама карточка;
# None у ждущей — причина есть, но записана служебными словами.
STATES = {
    **dict.fromkeys(("сливается", "проверяется", "собирается", "ревью", "пишется"), ("делается", None)),
    "в_очереди": ("ждёт", "своей очереди на проверку"), "готова": ("ждёт", "места в очереди"), "отложена": ("ждёт", "пока уйдёт помеха"),
    "вернулась": ("ждёт", "исправления ошибки"), "слита": ("ждёт", "проверки на работающей системе"),
    "не_подана": ("ждёт", "отправки на проверку"), "ждёт": ("ждёт", None),
    "неясно": ("ждёт", "помощника, начатое сейчас стоит"), "не_начата": ("не начата", None),
}
SHARES = ("сделано", "делается", "ждёт", "не начата")
NO_NAME = "Задачи без понятного названия"
# Имена из кода: вызов, файл, путь, ключ, карточка, ветка, номер части. Владельцу такое название ничего не говорит.
CODE_WORDS = re.compile(r"\w\(\)|\.(?:py|sh|js|md|json|ya?ml)\b|\w_\w|\bhr\.|(?<!\S)--\w|[<>`]|[a-z]/[a-z]|\b[a-z]+\d*(?:-[a-z0-9]+)+\b"
                        r"|\b(?=[a-z]*\d)(?=\d*[a-z])[0-9a-z]{6,}\b|\b[А-ЯA-Z]\d+[а-я]?\b")


def load(project: Path) -> dict | None:
    """План, таблица «карточка → шаг спеки» и отметки больших файлов; файла плана нет — None."""
    path = project / PLAN
    if not path.exists():
        return None
    plan = yaml_fast.load(path.read_text(encoding="utf-8"))
    with open(project / plan["карточки"], encoding="utf-8", newline="") as table:
        plan["шаг_карточки"] = {row["id"]: row["шаг"] for row in csv.DictReader(table, delimiter="\t")}
    for item in items_of(plan):
        if item.get("файлы"):
            item["большие"] = big_files(project, item["файлы"])
    return plan


def big_files(project: Path, rule: dict) -> list:
    """Файлы кода длиннее предела по списку проверки долга кода на master: [(путь, строк)], длинные сверху."""
    done = subprocess.run(["git", "-C", str(project), "show", f"master:{rule['список']}"], capture_output=True, text=True)
    marks = code_debt.parse_marks(done.stdout if done.returncode == 0 else (project / rule["список"]).read_text(encoding="utf-8"))
    files = [(key, lines) for key, lines in marks.items()
             if "::" not in key and not fnmatch.fnmatchcase(Path(key).name, rule["кроме"])]
    return sorted(files, key=lambda row: -row[1])


def seal(cells: list) -> str:
    """Печать строки таблицы спеки: сменилась строка — слова шага или пункта надо перечитать."""
    return hashlib.sha256("|".join(cells).encode()).hexdigest()[:10]


def waits_for(place: str, card: dict) -> tuple:
    """(состояние, чего ждёт) задачи; служебные слова причины из карточки на страницу не выносятся."""
    state, reason = STATES[place]
    said = str(card.get("blocked") or "").strip()
    if place == "ждёт" and said and len(said) <= 120 and not CODE_WORDS.search(said):
        reason = said.removeprefix("ждёт ")
    return state, reason


def shares(done: int, rows: list) -> dict:
    """Сколько работ пачки в каждом состоянии; строка безымянных писем считается своим числом."""
    found = Counter({"сделано": done})
    for row in rows:
        found[row["состояние"]] += row.get("штук", 1)
    return {name: found[name] for name in SHARES}


def closed_on(pairs: list) -> dt.date | None:
    """День, когда закрыта последняя из задач; хоть у одной дня нет — неизвестен и общий."""
    days = [str(when.get("tested") or when.get("done") or "")[:10] for when in (card.get("when") or {} for _, card in pairs)]
    return dt.date.fromisoformat(max(days)) if days and all(days) else None


def items_of(plan: dict) -> list:
    """Пункты по порядку: у этапа без пунктов пункт — он сам."""
    return [item for stage in plan["этапы"] for item in stage.get("пункты") or [stage]]


class Plan:
    """places — {задача: ключ PLACES}, titles — функция «карточка → (название, зачем)»."""

    def __init__(self, data: dict):
        self.data, self.items = data, items_of(data)
        self.start = str(data["начало"])
        self.owner_of_step, self.sorted_for, self.sorted = {}, None, ({}, 0)
        for item in self.items:
            for step in item.get("шаги") or []:
                self.owner_of_step.setdefault(step, item)

    # ── чья карточка ─────────────────────────────────────────────────────────────

    def item_of(self, task: str, card: dict) -> dict | None:
        """Пункт карточки: названная поимённо — раньше шага спеки, шаг — раньше образца новых."""
        named = next((i for i in self.items if any(fnmatch.fnmatchcase(task, p) for p in i.get("карточки") or [])), None)
        if named or (step := self.owner_of_step.get(self.data["шаг_карточки"].get(task))):
            return named or step
        if str(card.get("заведено") or "") < self.start:
            return None
        return next((i for i in self.items if any(fnmatch.fnmatchcase(task, p) for p in i.get("новые") or [])), None)

    def sort(self, cards: dict) -> tuple:
        """({пункт: [(задача, карточка)]}, сколько открытых вне плана); карточки те же — ответ из памяти.
        Карточек таблицы спеки, которых в карте уже нет, — ушедшие в архив: они сделаны."""
        if self.sorted_for is cards:
            return self.sorted
        found, outside = {id(item): [] for item in self.items}, 0
        for task, card in cards.items():
            item = self.item_of(task, card)
            if item is not None and card.get("status") in DONE | OPEN:
                found[id(item)].append((task, card))
            outside += item is None and card.get("status") in OPEN
        for task, step in self.data["шаг_карточки"].items():
            if task not in cards and step in self.owner_of_step:
                found[id(self.owner_of_step[step])].append((task, {"status": "done", "архив": True}))
        self.sorted_for, self.sorted = cards, (found, outside)
        return self.sorted

    def of_branch(self, tasks: list, cards: dict) -> dict | None:
        found = (self.item_of(task, cards.get(task) or {}) for task in tasks)
        return next((item for item in found if item is not None), None)

    def label(self, tasks: list, cards: dict) -> str:
        item = self.of_branch(tasks, cards)
        if item is None:
            return "Вне плана"
        later = any(item is stage for stage in self.data["этапы"])
        return f"План, дальше: {item['имя']}" if later else f"План: {item['имя']}"

    def promised(self, item: dict, task: str) -> bool:
        """Обещана планом, а не пришла позже по образцу новых."""
        named = any(fnmatch.fnmatchcase(task, p) for p in item.get("карточки") or [])
        return named or self.data["шаг_карточки"].get(task) in (item.get("шаги") or [])

    # ── задачи ───────────────────────────────────────────────────────────────────

    def place(self, task: str, card: dict, places: dict) -> str:
        """Ключ места. Видимое по веткам и помощникам старше статуса: карточка отстаёт от работы."""
        if task in places:
            return places[task]
        if card.get("blocked"):
            return "ждёт"
        return "не_начата" if card["status"] == "plan" else "неясно"

    def tasks(self, pairs: list, places: dict, titles) -> tuple:
        """(оставшиеся от ближних к концу, названия сделанных)."""
        left, done = [], []
        for task, card in pairs:
            title, why, pending = titles(task, card)
            if card["status"] in DONE:
                done += [title] if not card.get("архив") else []
                continue
            place = self.place(task, card, places)
            word, rank = PLACES[place]
            state, reason = waits_for(place, card)
            left.append({"id": task, "имя": title, "зачем": why, "пометка": pending, "где": word, "ранг": rank,
                         "состояние": state, "ждёт": reason, "без_названия": bool(CODE_WORDS.search(title))})
        done = self.named(done)
        archived = sum(bool(card.get("архив")) for _, card in pairs)
        done += [f"Ушли в архив: {archived}"] if archived else []
        return self.gathered(sorted(left, key=lambda row: -row["ранг"])), done

    @staticmethod
    def named(titles: list) -> list:
        """Названия сделанного; безымянные письма и названия из кода — строками с числом, в конце."""
        nameless = Counter(title if title in UNNAMED else NO_NAME for title in titles if title in UNNAMED or CODE_WORDS.search(title))
        clear = [title for title in titles if title not in UNNAMED and not CODE_WORDS.search(title)]
        return clear + [f"{name}: {nameless[name]}" for name in (*UNNAMED, NO_NAME) if nameless[name]]

    @staticmethod
    def gathered(rows: list) -> list:
        """Письма без понятного названия — одной строкой с числом на каждое место, в конце списка."""
        named = [row for row in rows if row["имя"] not in UNNAMED]
        groups = {}
        for row in rows:
            if row["имя"] in UNNAMED:
                groups.setdefault((row["имя"], row["где"]), []).append(row)
        return named + [{**same[0], "имя": f"{name}: {len(same)}", "штук": len(same)} for (name, _), same in groups.items()]

    def files(self, item: dict, moving: dict) -> list:
        """Оставшиеся большие файлы; moving — {путь: ключ места} по веткам порядка в коде, что его меняют."""
        names = item["файлы"].get("что_за_файл") or {}
        rows = []
        for path, lines in item["большие"]:
            place = moving.get(path, "не_начата")
            state, reason = waits_for(place, {})
            rows.append({"id": path, "имя": names.get(path) or Path(path).name, "зачем": f"{lines} строк, нужно не больше 1200", "пометка": None,
                         "где": PLACES[place][0], "ранг": PLACES[place][1], "состояние": state, "ждёт": reason, "без_названия": path not in names})
        return sorted(rows, key=lambda row: -row["ранг"])

    # ── вид ──────────────────────────────────────────────────────────────────────

    def row(self, item: dict, left: int, done: int, moving: bool, now: float, unchecked: int = 0, whole: bool = True) -> dict:
        """whole=False — часть работ ещё не заведена карточками: пустой остаток не значит «сделано»."""
        finished = bool(done) and not left and whole
        end = dt.datetime.combine(item["срок"] + dt.timedelta(days=1), dt.time()).astimezone().timestamp()
        return {"номер": item.get("номер"), "имя": item["имя"], "даёт": item.get("даёт"), "осталось": left, "сделано": done,
                "ждут_проверки": unchecked,
                "срок": item["срок"].strftime("%d.%m"), "просрочен": now >= end and not finished,
                "статус": "сделано" if finished else "делается" if moving else "ждёт", "ждёт": None if finished else item.get("ждёт")}

    def point(self, item: dict, found: dict, places: dict, moving: dict, titles, now: float) -> dict:
        pairs = [pair for pair in found[id(item)] if self.promised(item, pair[0])]
        later, came = self.tasks([pair for pair in found[id(item)] if pair not in pairs], places, titles)
        left, done = self.tasks(pairs, places, titles)
        count = sum(card["status"] in DONE for _, card in pairs)
        unchecked = [task for task, card in pairs if card["status"] in DONE - CHECKED]
        extra = {"готовые_ждут": [titles(task, card)[0] for task, card in pairs if task in unchecked], "откуда": item.get("откуда"), "позже": {"осталось": sum(r.get("штук", 1) for r in later), "сделано": len(came), "задачи": later} if later or came else None}
        if item.get("большие") is not None:
            files = self.files(item, moving)
            extra.update({"чего": "длинных файлов программы", "файлы": files})
            view = self.row(item, len(files), max(0, item["файлы"]["было"] - len(files)), any(r["ранг"] for r in files + left), now)
        else:
            view = self.row(item, sum(r.get("штук", 1) for r in left), count, any(r["ранг"] > 2 for r in left), now, len(unchecked))
        return {**view, "доли": shares(view["сделано"], extra.get("файлы", left)), "задачи": left, "готовые": done, **extra}

    def taken_by(self, step: str, stage: dict) -> dict | None:
        """Шаг, который раньше взяла другая веха: её имя и имя пачки; у вехи без пачек пачка — None."""
        owner = self.owner_of_step[step]
        if owner is stage:
            return None
        home = next(s for s in self.data["этапы"] if owner is s or any(owner is item for item in s.get("пункты") or []))
        return {"веха": home["имя"], "пачка": None if owner is home else owner["имя"]}

    def steps(self, stage: dict, found: dict, places: dict, titles) -> list:
        """Шаги этапа словами; у шага — его задачи, если они уже заведены."""
        by_step = {}
        for task, card in found[id(stage)]:
            by_step.setdefault(self.data["шаг_карточки"].get(task), []).append((task, card))
        rows = []
        for step in stage["шаги"]:
            left, done = self.tasks(by_step.get(step) or [], places, titles)
            total = sum(card["status"] in DONE for _, card in by_step.get(step) or [])
            unchecked = sum(card["status"] in DONE - CHECKED for _, card in by_step.get(step) or [])
            words = {name: text for name, text in self.data["шаги"][step].items() if name != "печать"}
            rows.append({"номер": step, **words, "ждут_проверки": unchecked, "осталось": sum(r.get("штук", 1) for r in left), "сделано": total, "доли": shares(total, left),
                         "задачи": left, "готовые": done, "взят": self.taken_by(step, stage)})
        return rows

    def view(self, cards: dict, places: dict, moving: dict, titles, now: float) -> dict:
        """titles(задача, карточка) → (название, зачем, пометка)."""
        found, outside = self.sort(cards)
        stages = []
        for stage in self.data["этапы"]:
            if stage.get("пункты"):
                points = [self.point(item, found, places, moving, titles, now) for item in stage["пункты"]]
                left, done = sum(p["осталось"] for p in points), sum(p["сделано"] for p in points)
                unchecked = sum(p["ждут_проверки"] for p in points)
                pairs = [pair for item in stage["пункты"] for pair in found[id(item)] if self.promised(item, pair[0])]
                counted = all(item.get("большие") is None for item in stage["пункты"])   # у файлов дня закрытия нет
                stages.append({**self.row(stage, left, done, True, now, unchecked), "закрыта": closed_on(pairs) if counted else None, "пункты": points, "шаги": []})
            else:
                steps = self.steps(stage, found, places, titles)
                left, done = sum(s["осталось"] for s in steps), sum(s["сделано"] for s in steps)
                unchecked = sum(s["ждут_проверки"] for s in steps)
                whole = all(s["осталось"] or s["сделано"] or s["взят"] for s in steps)
                stages.append({**self.row(stage, left, done, False, now, unchecked, whole), "закрыта": closed_on(found[id(stage)]), "пункты": [], "шаги": steps})
        ahead = [stage for stage in stages if stage["статус"] != "сделано"]
        # Прошлая — закрытая последней; без дней закрытия — последняя по порядку плана.
        closed = sorted((stage for stage in stages if stage["статус"] == "сделано"), key=lambda stage: stage["закрыта"] or dt.date.min)
        for stage in stages:
            stage["закрыта"] = stage["закрыта"].strftime("%d.%m") if stage["закрыта"] and stage in closed else None
        return {"прошлая": closed[-1] if closed else None, "сейчас": ahead[0] if ahead else None, "дальше": ahead[1] if len(ahead) > 1 else None,
                "потом": ahead[2:], "вне_плана": outside}
