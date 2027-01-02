"""Экран «Сейчас»: сеть проектов — какие идут разом, какие ждут и кто их держит.

Зовёт branch_flow_tab.py после снимка вкладки: карточки, план, места задач и их пути уже посчитаны там, второго
счёта здесь нет. Проект — пункт плана, будущая веха или идущая карточка вне их. Чей проект у карточки, говорят данные:
раздел «проекты» плана, пункт, зонтик (спека карточки лежит в .tasks/<зонтик>/), элемент; не сказали — она сама проект.
Кто кого держит — таблицы «После» спеки, поле ожидания, предел мест и заявки на файлы. Не разобрали — пусто, а не догадка.
"""
from __future__ import annotations

import fnmatch
import importlib.util
import json
import re
import time
import zlib
from collections import Counter, defaultdict
from pathlib import Path

import branch_flow
import branch_flow_plan as plans
import living_helpers
import task_path

EVERY_S = 15                 # чаще сцена не пересобирается: она стоит четверть секунды процессора
LIMIT_S = 1.0                # больше работы (секунд процессора) сцена не берёт: остаётся прежняя со своим временем
WALL_S = 10.0                # и дольше этого по часам снимок карты не задерживает: на занятой машине та же работа идёт в разы дольше
SPEED_FRESH_S = 900          # служба темпа пишет раз в две минуты; снимок старше о свободных местах уже не говорит
LIVE_S = 3 * 3600            # карточка с правкой свежее этого идёт и без помощника
PACK_TASKS = 3               # правка с большим числом карточек — бумаги пачкой, а не работа над ними
SHORT_NAME = 24
MERGING = frozenset({"сливается", "проверяется", "собирается", "в_очереди"})
REPORT = re.compile(r"-update-[0-9a-f]{7}")       # запись об установке у копии — отчёт, а не работа
GATES = {"место": "Свободное место", "владелец": "Слово владельца", "серверы": "Другие серверы", "вживую": "Проверка вживую"}
GATE_WORDS = (("вживую", re.compile(r"работающей системе|жив(?:ая|ой) проверк")), ("владелец", re.compile(r"владел|\broot\b")),
              ("серверы", re.compile(r"сервер|\bкопи[яийюе]|\bкопиями?\b|обновлени")), ("место", re.compile(r"помощника|отправки|\bмест[ао]?\b")))
# С этих слов карточка называет, чего ждёт; остальная причина — пояснения, и слова в них воротами не считаются.
WAITS_FOR = re.compile(r"(?:ждёт|отложен|живая проверк)[^;:(—.]*")
POINT = re.compile(r"пункт[а-я]* (\d+)")
UMBRELLA = re.compile(r"\.tasks/([^/]+)/")
CARD = re.compile(r"\b(?:hr|pr|pb)\.[\w.-]*\w")
STEP = r"[А-Я]\d+[а-я]?"
STEP_RANGE = re.compile(rf"\b({STEP})(?:\s*[–-]\s*({STEP}))?(?!\w)")
NOT_ORDER = re.compile(r"не ждёт|не один файл|не вместе")
CODE_FILE = re.compile(r"`([\w./-]+\.\w+)`")


def family_root(task: str, cards: dict) -> str:
    """Зонтик карточки: чья папка .tasks/ держит её спеку — правило семьи то же, что в отчёте о делах; нет его — она сама."""
    found = UMBRELLA.search(str((cards.get(task) or {}).get("spec") or ""))
    return found[1] if found and found[1] in cards else task


def slim(row: dict) -> dict:
    """Строка без того, чего экран не читает: пустых полей, пути сделанного и долей этапов. Путь общий с планом — здесь его копия."""
    path = row.get("путь") if row["состояние"] != "done" else None
    short = path and {"сейчас": path["сейчас"], "этапы": [{key: stage[key] for key in ("ключ", "имя", "состояние")} for stage in path["этапы"]]}
    return {key: value for key, value in {**row, "путь": short}.items() if value is not None or key == "имя"}


class TooLong(Exception):
    """Сцена не уложилась в свой предел."""


def read_json(path: Path) -> dict:
    """Чужой снимок; нет его или он недописан — пусто."""
    try:
        found = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return found if isinstance(found, dict) else {}


def steps_between(first: str, last: str, order: list) -> list:
    """«У5–У7» — шаги плана между ними; «У8» — он сам."""
    if first not in order or (last or first) not in order:
        return []
    return order[order.index(first):order.index(last or first) + 1]


def relations(text: str, order: list) -> dict:
    """{шаг: что ему нужно раньше} из раздела 4 спеки: шаги, карточка дорожки или файл, который сперва делят.
    «до X» переворачивает связь; «не вместе» — не порядок."""
    section = re.search(r"^## 4\. .*?(?=^## |\Z)", text, re.M | re.S)
    after = defaultdict(set)
    for part in re.split(r"^### ", section[0] if section else "", flags=re.M)[1:]:
        if part.startswith("Дорожка "):
            lane = CARD.search(part)
            for step in re.findall(rf"\bдо\s+({STEP})(?!\w)", part) if lane else []:
                after[step].add(lane[0])
            continue
        for step, cells in re.findall(rf"^\| ({STEP}) \|(.+)\|\s*$", part, re.M):
            for said in re.split(r"[;,]|\.\s", re.split(r"(?<!\\)\|", cells)[-1]):
                if NOT_ORDER.search(said):
                    continue
                others = [name for first, last in STEP_RANGE.findall(said) for name in steps_between(first, last, order)]
                before = re.search(r"\bдо\b", said)
                for other in others:
                    after[other if before else step].add(step if before else other)
                if "разрез" in said and not before:
                    after[step].update(Path(name).name for name in CODE_FILE.findall(said))
    return after


def gates_of(text) -> list:
    """Ворота, о которых говорит причина ожидания: первые — те, что точнее."""
    return [key for key, words in GATE_WORDS if words.search(str(text or ""))]


def card_gates(reason) -> list:
    """Ворота из причины карточки; «дубль…», «делается в…» и прочее не об ожидании — пусто."""
    said = WAITS_FOR.match(str(reason or ""))
    return gates_of(said[0]) if said else []


def brief(name: str) -> str:
    """Короткое имя, которого нет в данных: первая мысль названия."""
    return branch_flow.shorten(re.split(r"[:;,.(—]", name)[0], SHORT_NAME)


def matches(task: str, patterns) -> bool:
    return any(fnmatch.fnmatchcase(task, pattern) for pattern in patterns or [])


class Scene:
    """Сеть проектов на один момент. flow — branch_flow.Flow после своего шага, panel — каталог состояния панели."""

    def __init__(self, flow, panel: Path, hooks: Path, own: str | None = None):
        """hooks — каталог хуков с журналом заявок, own — имя этой копии: себя среди других серверов она не называет."""
        self.flow, self.panel, self.hooks, self.own = flow, panel, hooks, own
        self.plan, self.projects = flow.plan, flow.plan.data.get("проекты") or {}
        self.order = [step for stage in self.plan.data["этапы"] for step in stage.get("шаги") or []]
        self.spec_seen, self.after, self.claims_of = None, {}, None
        self.families_of, self.families = None, {}

    def tick(self) -> None:
        if time.process_time() > self.work_end or time.monotonic() > self.wall_end:
            raise TooLong(f"сцена дольше {LIMIT_S:g} с работы или {WALL_S:g} с по часам")

    # ── что известно ─────────────────────────────────────────────────────────────

    def learn(self) -> None:
        """Факты этого снимка: помощники экрана «Агенты», свежие правки карточек, места, очередь взятия."""
        self.cards = self.flow.cards
        self.helpers = defaultdict(list)
        for row in read_json(self.panel / "agents" / "live.json").get("строки") or []:
            if row.get("идёт") and row.get("вид") == "помощник" and row.get("задача"):
                self.helpers[row["задача"]].append(row)
        self.touched = dict(self.flow.work.kept["последний"])
        for at, tasks, _, _, code, papers in self.flow.work.kept["ветки"].values():
            for task in tasks if (code or papers) and len(tasks) <= PACK_TASKS else []:
                self.touched[task] = max(at, self.touched.get(task, 0))
        self.moved, self.branch_at = dict(self.touched), {}
        of_task = defaultdict(set)
        for at, tasks, _, ref, _, _ in self.flow.work.kept["ветки"].values():
            self.branch_at[ref] = max(at, self.branch_at.get(ref, 0))
            for task in tasks if len(tasks) <= PACK_TASKS else []:
                of_task[task].add(ref)
        for task, refs in of_task.items():
            self.moved[task] = max(self.touched.get(task, 0), *(self.branch_at[ref] for ref in refs))
        self.merging = {task for task, place in self.flow.task_places.items() if place in MERGING}
        self.speed = read_json(self.panel / "скорость.json")
        told = living_helpers.epoch(self.speed.get("ts"))
        # Мест нет — только по свежему слову службы темпа; не знаем — никого местом не держим.
        self.no_room = self.speed.get("добор_почему") if told and self.flow.now - told < SPEED_FRESH_S and self.speed.get("добор") == 0 else None
        self.turn = {task: n for n, task in enumerate(self.speed.get("к_взятию") or [])}
        stages = [self.flow.raw_plan[name] for name in ("сейчас", "дальше")] + self.flow.raw_plan["потом"]
        self.shown = [(stage, next(s for s in self.plan.data["этапы"] if s["имя"] == stage["имя"])) for stage in stages if stage]
        self.keys = self.plan_keys()
        now_stage = self.shown[0][1] if self.shown else {}
        self.current = {id(item) for item in now_stage.get("пункты") or [now_stage]}
        self.pairs = self.plan.sort(self.cards)[0]
        if self.families_of is not self.cards:
            self.families_of, self.families = self.cards, defaultdict(list)
            for task in self.cards:
                if (parent := family_root(task, self.cards)) != task:
                    self.families[parent].append(task)
        self.streams, self.open_steps, self.titled = {}, {}, {}

    def plan_keys(self) -> dict:
        """Постоянные ключи проектов плана: у пункта — номер, у вехи — буква её шагов. Веха, чьи шаги все взяли другие, — не проект."""
        found = {}
        for _, stage in self.shown:
            found.update({id(item): f"п{item['номер']}" for item in stage.get("пункты") or []})
            own = [] if stage.get("пункты") else [step for step in stage["шаги"] if self.plan.owner_of_step[step] is stage]
            found.update({id(stage): own[0][0]} if own else {})
        return found

    def is_live(self, task: str) -> bool:
        status = (self.cards.get(task) or {}).get("status")
        if self.helpers.get(task) or task in self.flow.helpers:
            return True
        if REPORT.search(task):
            return False
        return task in self.merging or status in plans.OPEN and self.flow.now - self.touched.get(task, 0) < LIVE_S

    def project_of(self, task: str, seen: tuple = ()) -> str:
        """Проект карточки по данным; не сказано ничего — она сама."""
        named = next((key for key, rule in self.projects.items() if task == key or matches(task, rule.get("карточки"))), None)
        if named:
            return named
        card = self.cards.get(task) or {}
        item = self.plan.item_of(task, card)
        if item is not None and id(item) in self.current and id(item) in self.keys:
            return self.keys[id(item)]
        parent = family_root(task, self.cards)
        if parent != task and parent not in seen:
            return self.project_of(parent, (*seen, task))
        by_element = next((key for key, rule in self.projects.items() if card.get("элемент") in (rule.get("элементы") or [])), None) if item is None else None
        return by_element or task

    # ── задачи ───────────────────────────────────────────────────────────────────

    def titles(self, task: str, card: dict) -> tuple:
        """(название, зачем, пометка) — одним обращением на снимок."""
        if task not in self.titled:
            self.titled[task] = self.flow.task_title(task, card)
        return self.titled[task]

    def title(self, task: str, card: dict) -> str | None:
        """Название для экрана; из кода или безымянное письмо — None, экран скажет сам."""
        if not card.get("title"):
            return None
        name = self.titles(task, card)[0]
        return None if name in plans.UNNAMED or plans.CODE_WORDS.search(name) else name

    def rows(self, task: str, card: dict, prefix: str) -> list:
        """Карточка: у идущей строка на каждого помощника, у остальных одна."""
        self.tick()
        live = self.is_live(task)
        if card.get("status") in plans.DONE and not live:
            unchecked = card["status"] not in plans.CHECKED
            return [{"ключ": f"{prefix}|{task}", "id": task, "имя": self.title(task, card), "состояние": "done", "ворота": "вживую" if unchecked else None}]
        path = self.flow.path_of(task, card)
        row = self.plan.task_row(task, card or {"status": "wip"}, self.flow.task_places, self.titles, path)
        base = {"ключ": task, "id": task, "имя": self.title(task, card), **{key: row[key] for key in ("зачем", "где", "ждёт", "шаги", "путь")}}
        if live:
            return [self.going(base, helper) for helper in self.helpers.get(task) or [None]]
        if row["состояние"] == "не начата":
            return [{**base, "состояние": "none"}]
        gates = self.standing(card_gates(card["blocked"]) if card.get("blocked") and row["где"] == plans.PLACES["ждёт"][0] else gates_of(row["ждёт"]))
        return [{**base, "состояние": "wait", "ворота": gates[0] if gates else None}]

    def standing(self, gates: list) -> list:
        """Ворота, которые держат сейчас: места ждут, только пока их нет."""
        return [gate for gate in gates if gate != "место" or self.no_room]

    def going(self, base: dict, helper: dict | None) -> dict:
        """Свежо — последнее из записи помощника, правок ветки карточки и правок его собственной ветки."""
        moved = [self.moved.get(base["id"])]
        if helper:
            moved += [living_helpers.epoch(helper["до"]), *(at for ref, at in self.branch_at.items() if ref.startswith(f"worktree-agent-{helper['id']}"))]
        return {**base, "ключ": f"{base['id']}#{helper['id'] if helper else ''}", "имя": base["имя"] or (helper or {}).get("имя"), "состояние": "go",
                "свежо": max(filter(None, moved), default=None), "помощник": helper and {key: helper[key] for key in ("id", "имя", "с")}}

    def file_rows(self, item: dict, point: dict, key: str) -> list:
        """Пункт про длинные файлы: работа в нём — файл, и у разделённых названо то имя, что есть в данных."""
        states = {"делается": "go", "ждёт": "wait", "не начата": "none"}
        rows = [{"ключ": f"{key}|{row['id']}", "имя": None if row["без_названия"] else row["имя"], "состояние": states[row["состояние"]],
                 "зачем": row["зачем"], "где": row["где"], "ждёт": row["ждёт"], "помощник": None, "свежо": None,
                 "ворота": next(iter(self.standing(gates_of(row["ждёт"]))), None)} for row in point["файлы"]]
        left = {path for path, _ in item["большие"]}
        divided = [name for path, name in (item["файлы"].get("что_за_файл") or {}).items() if path not in left][:point["сделано"]]
        divided += [None] * (point["сделано"] - len(divided))
        return rows + [{"ключ": f"{key}|поделён|{n}", "имя": name, "состояние": "done", "ворота": None} for n, name in enumerate(divided)]

    # ── проекты ──────────────────────────────────────────────────────────────────

    def add(self, key: str, full: str, short: str | None, items: list, **rest) -> None:
        """Сделано и всего — счёт тех же строк, что на экране."""
        waiting = sorted((row for row in items if row["состояние"] == "none"), key=lambda row: self.turn.get(row.get("id"), len(self.turn)))
        for n, row in enumerate(waiting, 1):
            row["номер"] = n
        live = [row for row in items if row["состояние"] == "go"]
        done = {row["ключ"] for row in items if row["состояние"] == "done"}
        made, total = (len(done), len(done | {row.get("id") or row["ключ"] for row in items if row["состояние"] != "done"}))
        self.streams[key] = {"id": key, "имя": short or brief(full), "полное": full, "идёт": bool(live), "свежо": max((row["свежо"] or 0 for row in live), default=0) or None,
                             "сделано": made, "всего": total, "срок": None, "ждёт": None, "просрочен": False, "держат": [], "задачи": items, **rest}

    def point_stream(self, item: dict, point: dict, guests: list) -> None:
        """Пункт плана: обещанные карточки и то идущее, что к нему пришло."""
        key = self.keys[id(item)]
        own = [(task, card) for task, card in self.pairs[id(item)] if self.plan.promised(item, task)
               and not (self.is_live(task) and self.project_of(task) != key)]
        known = {task for task, _ in own}
        items = [row for task, card in [*own, *((task, self.cards.get(task) or {}) for task in guests if task not in known)] for row in self.rows(task, card, key)]
        if item.get("большие") is not None:
            items += self.file_rows(item, point, key)
        self.add(key, item["имя"], item.get("коротко"), items, срок=point["срок"], ждёт=point["ждёт"], просрочен=point["просрочен"])

    def stage_stream(self, stage: dict, view: dict, guests: list) -> None:
        """Веха шагами: идущее из неё ушло своими проектами, шаг без карточек — пустое место."""
        key, by_step = self.keys[id(stage)], defaultdict(list)
        for task, card in self.pairs[id(stage)]:
            by_step[self.plan.data["шаг_карточки"].get(task)].append((task, card))
        items = []
        for step in (step for step in stage["шаги"] if self.plan.owner_of_step[step] is stage):
            self.open_steps[step] = key
            pairs = by_step[step]
            if pairs and all(card["status"] in plans.DONE for _, card in pairs):
                del self.open_steps[step]
            items += [row for task, card in pairs if not self.is_live(task) or self.project_of(task) == key for row in self.rows(task, card, key)]
            if not pairs:
                words = self.plan.data["шаги"][step]
                items.append({"ключ": f"{key}|{step}|шаг", "имя": words["что"], "состояние": "none", "зачем": words.get("даёт"), "пусто": True})
        known = {task for task, _ in self.pairs[id(stage)]}
        items += [row for task in guests if task not in known for row in self.rows(task, self.cards.get(task) or {}, key)]
        self.add(key, stage["имя"], stage.get("коротко"), items, срок=view["срок"], ждёт=view["ждёт"], просрочен=view["просрочен"])

    def card_stream(self, key: str, guests: list) -> None:
        """Проект вокруг карточки: идущее, дети зонтика и шаги её списка."""
        card = self.cards.get(key) or {}
        children = [task for task in self.families.get(key, []) if task not in guests and self.cards[task].get("status") in plans.DONE | plans.OPEN
                    and self.plan.item_of(task, self.cards[task]) is None]
        items = [row for task in [*guests, *children] for row in self.rows(task, self.cards.get(task) or {}, key)]
        items += [{"ключ": f"{key}|шаг{n}", "имя": None if step["без_названия"] else step["имя"], "состояние": "done" if step["сделан"] else "none"}
                  for n, step in enumerate(plans.named_steps(card))]
        said = str(card.get("коротко") or "")
        short = (self.projects.get(key) or {}).get("коротко") or (said if 0 < len(said) <= SHORT_NAME else None)
        full = self.title(key, card) or short or next((row["имя"] for row in items if row["имя"]), None) or key
        self.add(key, full, short, items)

    def build(self) -> list:
        candidates = {*self.helpers, *self.flow.helpers, *self.merging, *(task for task, at in self.touched.items() if self.flow.now - at < LIVE_S)}
        groups = defaultdict(list)
        for task in sorted(task for task in candidates if self.is_live(task)):
            groups[self.project_of(task)].append(task)
        for view, stage in self.shown:
            for item, point in zip(stage.get("пункты") or [], view["пункты"]):
                self.point_stream(item, point, groups.pop(self.keys[id(item)], []))
                for step in item.get("шаги") or []:
                    pairs = [card for task, card in self.pairs[id(item)] if self.plan.data["шаг_карточки"].get(task) == step]
                    if not pairs or any(card["status"] not in plans.DONE for card in pairs):
                        self.open_steps[step] = self.keys[id(item)]
            if id(stage) in self.keys:
                self.stage_stream(stage, view, groups.pop(self.keys[id(stage)], []))
        for key, guests in groups.items():
            self.card_stream(key, guests)
        for stream in self.streams.values():
            if not stream["идёт"] and any(row["состояние"] != "done" for row in stream["задачи"]):
                stream["держат"] = self.holders(stream)
        return list(self.streams.values())

    # ── кто держит ───────────────────────────────────────────────────────────────

    def learn_relations(self) -> dict:
        path = self.flow.git.project / self.plan.data["спека"] if self.plan.data.get("спека") else None
        seen = path.stat().st_mtime_ns if path and path.is_file() else None
        if seen != self.spec_seen:
            self.after, self.spec_seen = relations(path.read_text(encoding="utf-8"), self.order) if seen else {}, seen
        return self.after

    def needed(self, name: str) -> str | None:
        """Проект того, чего ждёт шаг; сделанное никого не держит."""
        if name in self.order:
            return self.open_steps.get(name)
        if name in self.streams:
            return name
        return next((self.keys[id(item)] for item in self.plan.items if id(item) in self.keys
                     for path, _ in item.get("большие") or [] if Path(path).name == name), None)

    def holders(self, stream: dict) -> list:
        """Кто держит ждущий проект, сильнейший первым. Шаг, которому ждать некого, держит только место."""
        key, found, after = stream["id"], Counter(), self.learn_relations()
        for step in [step for step, owner in self.open_steps.items() if owner == key]:
            needs = {owner for name in after.get(step, ()) if (owner := self.needed(name))}
            found.update(needs - {key})
            found["ворота:место"] += bool(self.no_room) and not needs
        waits = stream["ждёт"]
        found.update(f"п{number}" for number in POINT.findall(waits or ""))
        found.update(f"ворота:{gate}" for gate in self.standing(gates_of(waits)))
        for row in stream["задачи"]:
            if row["состояние"] in ("wait", "none"):
                found.update(self.card_needs(row, key))
        if self.no_room and not any(owner == key for owner in self.open_steps.values()):      # у вехи место уже посчитано шагами
            found["ворота:место"] += sum(row["состояние"] == "none" for row in stream["задачи"])
        found.update(self.claimed(key))
        return [{"кто": who, "сколько": count} for who, count in found.most_common()
                if count and who != key and (who in self.streams or who.startswith("ворота:"))]

    def card_needs(self, row: dict, key: str) -> list:
        """Ворота задачи и проекты карточек, которых она ждёт: поля «зависит_от» и «blocked»."""
        card = self.cards.get(row.get("id")) or {}
        named = set(CARD.findall(f"{card.get('зависит_от') or ''} {card.get('blocked') or ''}"))
        needs = {self.place_of(task) for task in named if (self.cards.get(task) or {}).get("status") in plans.OPEN}
        return [*(needs - {key}), *([f"ворота:{row['ворота']}"] if row.get("ворота") in ("место", "владелец", "серверы") else [])]

    def place_of(self, task: str) -> str:
        """Проект, где карточка видна: неидущая из будущей вехи осталась в самой вехе."""
        item = self.plan.item_of(task, self.cards[task])
        return self.keys[id(item)] if id(item) in self.keys and not self.is_live(task) else self.project_of(task)

    def claimed(self, key: str) -> list:
        """Проекты, чьи помощники сейчас пишут длинные файлы этого пункта."""
        item = next((item for item in self.plan.items if self.keys.get(id(item)) == key and item.get("большие")), None)
        if item is None:
            return []
        if self.claims_of is None:
            spec = importlib.util.spec_from_file_location("file_claim_guard", self.hooks / "file_claim_guard.py")
            self.claims_of = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(self.claims_of)
        guard, files, found = self.claims_of, {path for path, _ in item["большие"]}, {}
        for path, agents in guard.holders(guard.recent_rows(self.flow.now, guard.window_seconds())).items():
            rel = re.sub(r"^\.claude/worktrees/[^/]+/", "", guard.tree_rel(path or "") or "")
            if rel in files:
                found.update({(rel, self.project_of(row["task"])): 1 for row in agents.values() if self.helpers.get(row.get("task"))})
        return [project for _, project in found if project != key]

    # ── серверы ──────────────────────────────────────────────────────────────────

    def servers(self) -> list:
        """Версия копии — по её последнему отчёту об удачной установке. Копия без отчёта — «неизвестно»."""
        if not self.flow.letters:
            return []
        # Теги сборки лежат в состоянии: на занятой машине их список стоит до секунды, а меняется он раз в выпуск.
        kept, newest = self.flow.state.setdefault("сцена", {}), (self.flow.state["release"] or {}).get("тег")
        reports = {name: row and list(row) for name, row in self.flow.letters.seen.items()}
        if kept.get("отчёты") != reports or kept.get("выпуск") != newest:
            kept.update({"отчёты": reports, "выпуск": newest, "теги": self.flow.letters.tags()})
        by_build = {build: tag for tag, build in reversed(kept["теги"].items())}
        rows, hidden = [], Counter()
        for name, (build, when) in sorted((name, row or (None, None)) for name, row in reports.items()):
            tag = by_build.get(build)
            shown = self.flow.scrub(name)
            hidden[shown] += name not in (shown, self.own)      # под маской все копии на одно имя: различает их номер по алфавиту
            if name != self.own:
                rows.append({"имя": name if shown == name else f"{shown} {hidden[shown]}", "версия": tag, "когда": when,
                             "свежесть": "unknown" if not tag else "new" if build == kept["теги"].get(newest) else "old"})
        return rows

    # ── ответ ────────────────────────────────────────────────────────────────────

    def view(self) -> dict:
        """Сеть проектов под маской вкладки. Предел — LIMIT_S и WALL_S: дольше — TooLong, и прежний снимок остаётся."""
        self.work_end, self.wall_end = time.process_time() + LIMIT_S, time.monotonic() + WALL_S
        self.learn()
        streams = self.build()
        gates = [{"ключ": key, "имя": name, "говорит": self.no_room if key == "место" else None}
                 for key, name in GATES.items()]
        for stream in streams:
            self.hide_keys(stream)
            stream["задачи"] = [slim(row) for row in stream["задачи"]]
        found = {"сейчас": self.flow.now, "сеть": {"потоки": streams, "ворота": gates}, "серверы": {"копии": self.servers()}}
        self.tick()
        shown = branch_flow.scrubbed(found, self.flow.scrub)
        self.tick()
        return shown

    def hide_keys(self, stream: dict) -> None:
        stream["id"] = self.stable(stream["id"])
        for holder in stream["держат"]:
            holder["кто"] = self.stable(holder["кто"])
        for row in stream["задачи"]:
            row["ключ"] = self.stable(row["ключ"])

    def stable(self, key: str) -> str:
        """Маска делает ключи разных копий одинаковыми; печать прежнего ключа их различает."""
        hidden = self.flow.scrub(key)
        return key if hidden == key else f"{hidden}~{zlib.crc32(key.encode()):08x}"
