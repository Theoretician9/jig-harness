"""Вкладка «Ветки и выпуски» живой карты: что происходит с ветками, выпусками и выкатами — словами.

Зовёт scripts/live-map.py тем же ходом, что и снимок карты. Факты берёт из журналов очереди и
поезда (branch_flow_facts.py), имена этапов и причин переводит таблицей
harness/config/live-map-flow.yaml, описание ветки — из карточки задачи по трейлеру Dev-Map её
коммитов. Незнакомое имя показывается как есть с пометкой, а не пропадает.

Только чтение: очередь, замки и журналы модуль не трогает, держателя замка узнаёт по /proc/locks.
"""
from __future__ import annotations

import datetime as dt
import functools
import os
import re
import statistics
import subprocess
import zlib
from pathlib import Path

import branch_flow_facts as facts
import branch_flow_plan
import events
import layout_lock
import queue_lock
from release_draft import RAW_LETTER
import server_turn
import task_path
import task_path_history

PACK_MARK = "пачка-идёт.json"
QUEUE_LOCK = queue_lock.LOCK_NAME
# Ход выпуска держит один из двух: заход поезда или сам publish.sh.
RELEASE_LOCKS = ("release-train-day.lock", "release-train.lock")
# Кому нужны описания — пишет сборщик карты; сами описания — branch-descriptions.py.
ASKS, PLAIN = "live-map-flow.asks.json", "live-map-flow.plain.json"
DEPLOY_LOCK = "locks/deploy.lock"
RECENT_DAYS = 2             # сегодня и вчера — в снимке, старше — отдельным файлом
RETURNED_FOR = facts.DAY    # вернувшаяся раньше — уже не «чинится», а история
SLOW = 1.5                  # во столько раз дольше обычного — уже «долго»
MAX_TITLE = 140
MAX_DETAIL = 500
MAX_SUBJECTS = 6
MAX_CARGO = 8
OWNER_CARDS, OWNER_TITLE_CUT = "scripts/map-from-message.py", 110
MAX_RETURNED = 12
FRESH_BRANCHES = 150
GIT_TIMEOUT = 20
SEP = "\x1f"
LOG_FORMAT = f"--format=%H{SEP}%T{SEP}%(trailers:key=Dev-Map,valueonly,separator=%x2C){SEP}%s"
CARD_ID = re.compile(r"\b(?:hr|pr|pb)\.[\w.-]*\w(?:#\d+)?:?\s*")
CYRILLIC, LATIN = re.compile(r"[а-яё]", re.I), re.compile(r"[a-z]", re.I)
MAIL = re.compile(r"(?<![\w.+-])[\w.+-]+@[\w-]+\.[\w.-]+")
FILE_PATH = re.compile(r"(?<![\w/])/(?:[\w.@+-]+/)+[\w.@+-]+")
ADDRESS = re.compile(r"\b\d{1,3}(?:\.\d{1,3}){3}\b")
# Коммиты самой очереди и бумаг: о содержании ветки не говорят.
SERVICE_SUBJECT = re.compile(r"^(Очередь слияния:|Карта:|Ревью|Карточка|Merge )")


def count_words(n: int, one: str, few: str, many: str) -> str:
    if n % 10 == 1 and n % 100 != 11:
        return f"{n} {one}"
    return f"{n} {few if 2 <= n % 10 <= 4 and not 12 <= n % 100 <= 14 else many}"


def branches_words(n: int) -> str:
    return count_words(n, "ветка", "ветки", "веток")


def make_scrub(copies: dict):
    """Чистка чужого текста перед страницей: ключи, почта, адреса машин, имена копий и аккаунтов."""
    known = {name: word for name, word in copies.items() if len(name) > 2}
    names = "|".join(re.escape(name) for name in sorted(known, key=len, reverse=True))
    # Начало составного имени («имя-машина») узнаётся и само, и слитым с продолжением: так его пишут в ветках.
    heads = {name.split("-")[0]: word for name, word in known.items() if "-" in name and len(name.split("-")[0]) > 3}
    parts = "|".join(re.escape(head) for head in heads)
    named = re.compile(rf"(?<![^\W_])(?:(?:{names})(?![^\W_])" + (rf"|(?:{parts})[a-z]*)" if parts else ")"), re.I) if names else None
    lower = {name.lower(): word for name, word in known.items()}

    def head_word(found: str) -> str:
        return next(word for head, word in heads.items() if found.startswith(head.lower()))

    @functools.lru_cache(maxsize=4096)
    def scrub(text: str) -> str:
        text = ADDRESS.sub("<адрес>", FILE_PATH.sub("<файл>", MAIL.sub("<почта>", events.mask_secrets(text))))
        return named.sub(lambda hit: lower.get(hit[0].lower()) or head_word(hit[0].lower()), text) if named else text
    return scrub


def scrubbed(value, scrub):
    """Снимок целиком через чистку: новое поле не минует её по забывчивости."""
    if isinstance(value, str):
        return scrub(value)
    if isinstance(value, list):
        return [scrubbed(item, scrub) for item in value]
    if isinstance(value, dict):
        return {key: scrubbed(item, scrub) for key, item in value.items()}
    return value


def shorten(text: str, limit: int) -> str:
    text = re.sub(r"\s+", " ", text).strip()
    return text if len(text) <= limit else text[:limit - 1].rsplit(" ", 1)[0].rstrip(" ,;:—-") + "…"


def russian(text: str) -> bool:
    return len(CYRILLIC.findall(text)) > len(LATIN.findall(text))


def is_raw_letter(card: dict) -> bool:
    """Письмо другого сервера, которое ещё никто не разобрал: в карточке лишь имя файла письма."""
    return bool(RAW_LETTER.match(str(card.get("title") or "")))


def whole_words(card: dict) -> str:
    """Название карточки; код, заводя её из сообщения, режет слова владельца посреди слова."""
    title = str(card.get("title") or "")
    cut = card.get("завёл") == OWNER_CARDS and len(title) >= OWNER_TITLE_CUT
    return title.rsplit(" ", 1)[0].rstrip(" ,;:(—-") + "…" if cut else title


def human_title(card: dict, subjects: list) -> str | None:
    """Что меняет ветка: «коротко» или название карточки, иначе тема её последней содержательной правки."""
    if is_raw_letter(card) and not subjects:
        return "Новое письмо с другого сервера, ещё не разобрано"
    for text in (card.get("коротко"), None if is_raw_letter(card) else whole_words(card), *subjects):
        text = CARD_ID.sub("", str(text or "")).strip()
        if text and russian(text):
            return shorten(text, MAX_TITLE)
    return None


def card_key(task: str, card: dict) -> str:
    """Под этим именем хранится описание задачи: сменилось название — нужно новое."""
    return f"{task}|{zlib.crc32(str(card.get('title')).encode()):08x}"


class Words:
    """Таблица перевода: имя → слова; незнакомое имя — само с пометкой."""

    def __init__(self, table: dict):
        self.table = table

    def unknown(self, name) -> str:
        return str(self.table.get("без_перевода") or "{имя}").replace("{имя}", str(name))

    def of(self, section: str, name) -> str:
        return (self.table.get(section) or {}).get(name) or self.unknown(name)

    def outcome(self, item: dict) -> str:
        """Чем кончилась подача: причина точнее итога, а класс находки точнее причины."""
        cause = item.get("причина")
        text = self.of("причины", cause) if cause else self.of("итоги", item.get("итог"))
        found = list(dict.fromkeys(self.of("находки", name) for name in item.get("находки") or []))
        return f"{text}: {'; '.join(found)}" if found else text

    def round(self, reason) -> str:
        """Числа причины («префикс 2 из 4») встают в слова на места {0}, {1}."""
        rows = self.table.get("круги") or []
        text = next((r["слова"] for r in rows if str(reason).startswith(r["начало"])), None) or self.unknown(reason)
        for place, number in enumerate(re.findall(r"\d+", str(reason))):
            text = text.replace(f"{{{place}}}", number)
        return text

    def ready_refusal(self, reason: str) -> str:
        rows = self.table.get("отказы_готовности") or []
        return next((r["слова"] for r in rows if reason.startswith(r["начало"])), None) or self.unknown(shorten(reason, 90))

    def checks(self, item: dict) -> dict:
        """Какие проверки не прошли — словами; исходные имена отдельно, вторым планом. У столкновения
        правок имена — это файлы, о них говорит сам итог."""
        names, rows = item.get("что") or [], self.table.get("проверки") or []
        said = [next((r["слова"] for r in rows if name.startswith(r["начало"])), "другая проверка") for name in names]
        return {"что": [] if item.get("итог") in ("конфликт", "мешают-правки") else list(dict.fromkeys(said)), "что_имена": names}

    def refusal(self, *names) -> str:
        text = " ".join(str(name) for name in names if name)
        rows = self.table.get("отказы_выпуска") or []
        return next((r["слова"] for r in rows if r["есть"].lower() in text.lower()), None) or self.unknown(shorten(text, 90))

    def stage(self, name) -> dict:
        return (self.table.get("стадии") or {}).get(name) or {"этап": None, "слова": self.unknown(name)}


class History:
    """Описания веток и состав выпусков из git; найденное лежит в состоянии и второй раз не ищется."""

    def __init__(self, project: Path, state: dict):
        self.project, self.state, self.refresh_due = project, state, False
        self.fresh_tips = None      # {ветка: вершина} свежих веток, когда этот процесс их обошёл

    def git(self, *args: str) -> list[str]:
        try:
            done = subprocess.run(["git", "-C", str(self.project), *args], capture_output=True, text=True,
                                  timeout=GIT_TIMEOUT)
        except (OSError, subprocess.TimeoutExpired):
            return []
        return done.stdout.splitlines() if done.returncode == 0 else []

    def commits(self, *args: str) -> list[dict]:
        rows = [line.split(SEP, 3) for line in self.git("log", LOG_FORMAT, *args)]
        return [{"sha": r[0], "дерево": r[1], "задачи": [t for t in r[2].split(",") if t], "тема": r[3]}
                for r in rows if len(r) == 4]

    def tips(self, names: set) -> dict:
        refs = [f"refs/heads/{name}" for name in sorted(names | {"master"})]
        rows = [line.split(SEP) for line in self.git("for-each-ref", f"--format=%(refname:lstrip=2){SEP}%(objectname)", *refs)]
        return {name: sha for name, sha in rows}

    @staticmethod
    def text_of(tip: str, commits: list) -> dict:
        """Задача новейшей содержательной правки — первой: ветка поверх чужой несёт и чужие коммиты."""
        own = [c for c in commits if not SERVICE_SUBJECT.match(c["тема"])]
        ids = dict.fromkeys(task for commit in [*own, *commits] for task in commit["задачи"])
        return {"вершина": tip, "число": len(commits), "задачи": list(ids), "правки": [c["тема"] for c in own or commits[:1]][:MAX_SUBJECTS]}

    def learn_live(self, names: set, tips: dict) -> None:
        texts = self.state["texts"]
        for name in names & set(tips):
            if texts.get(name, {}).get("вершина") != tips[name]:
                own = self.commits("-n", "60", f"master..{tips[name]}")
                if own or name not in texts:      # уже слитая ветка своего прироста не имеет: прежнее описание вернее
                    old = texts.get(name, {}).get("вершина")
                    texts[name] = {**self.text_of(tips[name], own), "прежняя": old}

    def learn_past(self) -> None:
        """Слитые без описания и состав выпусков — одним проходом master: ветки уже удалены, но дерево
        слитого коммита записано в журнале очереди."""
        items = self.state["history"].values()
        merged = [i for i in items if i["вид"] == "слита" and i["ветка"] not in self.state["texts"]]
        shipped = [i for i in items if i["вид"] == "выпуск" and "задачи" not in i]
        if not merged and not shipped:
            return
        log = self.commits(f"--since={facts.KEEP_DAYS + 1} days ago", "master")
        ends = {i["дерево"] for i in items if i["вид"] == "слита" and i["дерево"]}
        by_tree = {commit["дерево"]: n for n, commit in reversed(list(enumerate(log)))}
        by_sha = {commit["sha"]: n for n, commit in enumerate(log)}
        for item in merged:
            start = by_tree.get(item["дерево"])
            own = [] if start is None else self.until_next(log, start, ends)
            self.state["texts"][item["ветка"]] = self.text_of(own[0]["sha"] if own else "", own)
        for item in shipped:
            top, bottom = by_sha.get(item["срез"]), by_sha.get(item["прошлый"])
            own = log[top:bottom] if top is not None and bottom is not None else []
            item.update(self.span_of(own))

    @staticmethod
    def until_next(log: list, start: int, ends: set) -> list:
        own = [log[start]]
        for commit in log[start + 1:start + 60]:
            if commit["дерево"] in ends:
                break
            own.append(commit)
        return own

    def span_of(self, commits: list) -> dict:
        """Состав отрезка: деревья слитых в нём веток и задачи — для веток, чьего слияния журнал уже не помнит."""
        ends = {i["дерево"] for i in self.state["history"].values() if i["вид"] == "слита" and i["дерево"]}
        return {"деревья": [c["дерево"] for c in commits if c["дерево"] in ends],
                "задачи": list(dict.fromkeys(task for commit in commits for task in commit["задачи"]))}

    def cargo(self, base: str, top: str) -> dict:
        """Состав между прошлым выпуском и вершиной; тот же отрезок — из памяти."""
        known = self.state["cargo"] or {}
        if (known.get("от"), known.get("до")) != (base, top):
            self.state["cargo"] = known = {"от": base, "до": top, **self.span_of(self.commits(f"{base}..{top}"))}
        return known

    def fresh_branches(self) -> dict:
        """{ветка: задачи её вершины} у веток последних дней со своими ещё не слитыми коммитами: новое дерево
        помощника стоит на вершине master и чужих трейлеров своими не делает. Веток тысячи, обход стоит секунду
        процессора: он один на процесс, на втором снимке, а первый, и без того самый дорогой, берёт прежнее."""
        if self.refresh_due:
            self.refresh_due = False
            rows = [line.split(SEP) for line in self.git(
                "for-each-ref", "--sort=-committerdate", f"--count={FRESH_BRANCHES}",
                f"--format=%(refname:lstrip=2){SEP}%(objectname){SEP}%(contents:trailers:key=Dev-Map,valueonly,separator=%x2C)", "refs/heads")]
            rows = [row for row in rows if len(row) == 3 and row[0] != "master"]
            self.fresh_tips = {name: tip for name, tip, _ in rows}
            own = set(self.git("rev-list", *(row[1] for row in rows), "--not", "master")) if rows else set()
            self.state["fresh"] = {name: [t for t in tasks.split(",") if t] for name, tip, tasks in rows if tip in own}
        return self.state["fresh"]

    def changed_files(self, name: str) -> list:
        """Файлы, которые меняет ветка; та же вершина — из памяти."""
        text = self.state["texts"].get(name) or {}
        if text.get("вершина") and "файлы" not in text:
            text["файлы"] = self.git("-c", "core.quotepath=off", "diff", "--name-only", f"master...{text['вершина']}")
        return text.get("файлы") or []

    def last_deploy_tag(self) -> dict | None:
        rows = self.git("for-each-ref", "--sort=-creatordate", "--count=1",
                        f"--format=%(refname:lstrip=2){SEP}%(creatordate:unix)", "refs/tags/deploy-*")
        name, _, at = rows[0].partition(SEP) if rows else ("", "", "")
        return {"тег": name, "ts": float(at)} if at else None


class Flow:
    """Один проход: журналы → факты → снимок вкладки. cards — карточки карты задач, helpers —
    {задача: когда взялся} работающих помощников, release_wait_min — сколько выпуск ждёт очередь."""

    def __init__(self, log_dir, project, state: dict, words: dict, scrub, *, release_wait_min=0, release_on=True, own_deploys=True, plain=None, plan=None, letters=None):
        """letters — (переписка серверов, публичная сборка): каталоги для счёта правок по письмам; пусто — счёта нет."""
        self.log = Path(log_dir)
        self.state = {**facts.empty_state(), **(state or {})}
        self.words, self.scrub = Words(words), scrub
        self.git = History(Path(project), self.state)
        self.release_wait_min, self.release_on = release_wait_min, release_on
        self.own_deploys = own_deploys
        self.plan = branch_flow_plan.Plan(plan) if plan else None
        self.letters = branch_flow_plan.Letters(self.git, *letters, self.log / "release-train.jsonl") if letters and all(letters) else None
        self.delay = None            # почему писатель описаний встал: ключ таблицы «описание_задержано»
        self.plain = plain or {}     # вершина → {"что", "зачем"}: пишет branch-descriptions.py
        self.deploy_tag = False      # False — ещё не спрашивали, None — меток нет
        self.cards, self.helpers, self.now, self.locks = {}, {}, 0.0, None
        self.past, self.past_key, self.asked = None, None, []
        self.steps = 0
        self.live, self.reviews, self.shown_plan, self.raw_plan = set(), set(), None, None
        self.task_places = {}        # {задача: ключ места} последнего снимка плана
        # board — {задача: шаги} из снимка доски: отметки гейта. None — доску не прочитали, и судить о бумагах нечем.
        self.board, self.paths, self.paths_key, self.named_for, self.named = None, {}, None, None, {}
        self.work = task_path.GitWork(Path(project), self.state.setdefault("путь", {}))

    # ── общее ────────────────────────────────────────────────────────────────────

    def held(self, lock: str) -> bool:
        """Жив ли держатель замка. /proc/locks читается раз за проход: чтение стоит десятки миллисекунд."""
        path = self.log / lock
        if self.locks is None:
            self.locks = Path("/proc/locks").read_text(encoding="utf-8")
        return path.exists() and bool(layout_lock.holder_pids(self.locks, layout_lock.lock_key(str(path))))

    def branch_card(self, branch: str, **fields) -> dict:
        """Карточка ветки: заголовок и суть — из карточки задачи, служебные имена — вторым планом."""
        text = self.state["texts"].get(branch) or {"задачи": [], "правки": []}
        ids = text["задачи"]
        card = next((self.cards[i] for i in ids if i in self.cards), {})
        title = human_title(card, text["правки"])
        plain = self.plain.get(text.get("вершина")) or {}
        said = plain if plain.get("что") else self.plain.get(text.get("прежняя")) or {}
        delay = "Описание готовится" if not self.delay else self.words.of("описание_задержано", self.delay)
        waits = None if said.get("что") or plain.get("отказ") or not text.get("вершина") or not self.wanted(branch) else delay
        subjects = [shorten(CARD_ID.sub("", s), MAX_TITLE) for s in text["правки"]]
        # Большая задача идёт многими ветками под одним названием: различает их последняя правка.
        fresh = subjects[0] if subjects and subjects[0] != title else None
        return {"ветка": branch, "заголовок": said.get("что") or title or "Описания нет: у ветки нет карточки задачи",
                "описана": bool(said.get("что") or title), "зачем": said.get("зачем"), "пометка": waits,
                "задача": title if said.get("что") else None, "правка": fresh, "план": self.plan.label(ids, self.cards) if self.plan else None, "подробно": "" if is_raw_letter(card) else shorten(str(card.get("summary") or ""), MAX_DETAIL),
                "правки": subjects, "задачи": ids[:4], **fields}

    def title_of(self, branch: str) -> str:
        return self.branch_card(branch)["заголовок"]

    def contents(self, span: dict) -> list:
        """Что в выпуске: слитые в отрезке ветки своими описаниями, новые сверху; ни одной не помним — задачи."""
        trees = span.get("деревья") or []
        merged = {i["дерево"]: i["ветка"] for i in self.state["history"].values() if i["вид"] == "слита"}
        titles = [self.title_of(merged[tree]) for tree in trees if tree in merged]
        titles = titles or [human_title(self.cards.get(i) or {}, []) or i for i in span.get("задачи") or []]
        return list(dict.fromkeys(titles))

    # ── простые слова ────────────────────────────────────────────────────────────

    def wanted(self, branch: str) -> bool:
        """Описание пишется живым веткам и слитым сегодня и вчера: старую историю задним числом не переписываем."""
        return branch in self.asked

    def asks(self) -> list:
        """Кому ещё нет описания, в порядке важности для страницы: [{ветка, вершина, число, название, суть}]."""
        found = []
        for branch in self.asked:
            text = self.state["texts"].get(branch) or {}
            if text.get("вершина") and text["вершина"] not in self.plain:
                card = next((self.cards[i] for i in text["задачи"] if i in self.cards), {})
                found.append({"ветка": branch, "вершина": text["вершина"], "число": max(1, text.get("число") or 1),
                              "название": str(card.get("title") or ""), "суть": str(card.get("summary") or "")})
        return [*found, *self.plan_asks(self.raw_plan)]

    def ask_order(self, folders: dict, returned: list) -> list:
        edge = self.midnight(RECENT_DAYS - 1)
        merged = sorted((i for i in self.state["history"].values() if i["вид"] == "слита" and i["ts"] >= edge), key=lambda i: -i["ts"])
        rows = [*folders["заявки"], *folders["готовы"], *folders["держатся"], *returned, *merged]
        return list(dict.fromkeys([*((folders["пачка"] or {}).get("ветки") or []), *(r["ветка"] for r in rows)]))

    # ── очередь ──────────────────────────────────────────────────────────────────

    def read_queue(self) -> dict:
        folders = {name: facts.queue_folder(self.log, name) for name in ("заявки", "взяты", "готовы", "держатся")}
        mark = facts.json_file(self.log / "merge-queue" / PACK_MARK)
        folders["пачка"] = mark if mark and mark.get("ветки") and mark.get("с") else None
        in_pack = set(folders["пачка"]["ветки"]) if folders["пачка"] else set()
        folders["заявки"] = sorted([*folders["взяты"], *folders["заявки"]], key=lambda r: (not r.get("первой"), r["файл"]))
        folders["заявки"] = [r for r in folders["заявки"] if r["ветка"] not in in_pack]
        return folders

    def pack_seen(self, mark: dict) -> dict:
        """Начало пачки: метка двигает «с», пока пачка ждёт выпуск, — держим первое увиденное."""
        seen, names = self.state["pack"] or {}, sorted(mark["ветки"])
        rounds = mark.get("раунд") or 0
        if seen.get("ветки") != names or seen.get("пачка") != mark.get("пачка") or rounds < seen.get("раунд", 0):
            seen = {"пачка": mark.get("пачка"), "ветки": names, "с": mark["с"], "этап": None}
        seen["раунд"] = rounds
        self.state["pack"] = seen
        return seen

    def pack_stage(self, mark: dict, seen: dict) -> tuple:
        """(этап дорожки, что происходит, тон) идущей пачки."""
        if not Path(f"/proc/{mark.get('слиятель')}").exists():
            return "собирается" if not seen["раунд"] else "проверяется", \
                "Проверка остановилась без итога: программа, которая принимает ветки, не работает. Её поднимут сами в течение 10 минут", "беда"
        verdict = self.state["verdict"] or {}
        if (verdict.get("итог") == "зелёный" and verdict["ts"] >= seen["с"]
                and sorted(verdict["ветки"]) == seen["ветки"]):
            return "сливается", "Проверки прошли, правки вносятся в основную версию", "работа"
        if self.held(server_turn.TRAIN) and not self.held(server_turn.PACK):
            return "собирается", "Готово к проверке и ждёт второй сервер: он занят проверкой выпуска", "ждёт"
        if not seen["раунд"]:
            return "собирается", "Ветки складываются вместе с основной версией", "работа"
        return "проверяется", self.words.round(mark.get("причина_раунда") or "первый круг"), "работа"

    def usual_seconds(self) -> float | None:
        walls = [seconds for _, seconds in self.state["walls"].values()]
        return statistics.median(walls) if len(walls) >= 3 else None

    def pack_view(self, mark: dict | None) -> dict | None:
        if mark is None:
            self.state["pack"] = None
            return None
        seen = self.pack_seen(mark)
        stage, text, tone = self.pack_stage(mark, seen)
        if seen["этап"] != (stage, tone):
            seen["этап"], seen["этап_с"] = (stage, tone), self.now if seen["этап"] else seen["с"]
        usual = self.usual_seconds()
        slow = bool(usual and self.now - seen["с"] > SLOW * usual)
        again = stage == "проверяется" and seen["раунд"] > 1
        if stage == "проверяется":      # начало круга — последняя запись метки: её правит каждый новый круг
            seen["этап_с"] = max(seen["с"], (self.log / "merge-queue" / PACK_MARK).stat().st_mtime)
        cards = [self.branch_card(name, этап=stage, тон=tone) for name in mark["ветки"]]
        return {"повтор": again, "этап": stage, "сейчас": text, "тон": tone, "с": seen["с"], "этап_с": seen["этап_с"],
                "обычно_мин": round(usual / 60) if usual else None, "долго": slow, "ветки": cards}

    def queue_cards(self, folders: dict, pack: dict | None) -> list:
        cards = []
        for place, request in enumerate(folders["заявки"], 1):
            branch, back = request["ветка"], self.state["sent_back"].get(request["ветка"])
            ahead = [f"{branches_words(len(pack['ветки']))} на проверке"] if pack else []
            ahead += [branches_words(place - 1)] if place > 1 else []
            waits = f"Впереди {' и ещё '.join(ahead)}" if ahead else "Следующая: войдёт в ближайшую проверку"
            cards.append(self.branch_card(
                branch, этап="в_очереди", тон="ждёт", место=place, срочная=bool(request.get("первой")),
                с=self.when(request.get("подано")), сейчас=self.words.of("возвраты", back["причина"]) if back else None, ждёт=waits))
        return cards

    def when(self, text) -> float | None:
        try:
            return facts.epoch(text)
        except ValueError:
            return None

    def ready_cards(self, folders: dict) -> list:
        cards = []
        for mark in folders["готовы"]:
            if mark.get("причина"):      # очередь такую сама больше не подаёт: ждёт новой отметки автора
                cards.append(self.branch_card(mark["ветка"], этап="готова", тон="беда", с=self.when(mark.get("когда")),
                                              сейчас="Вернулась до очереди, ждёт автора", ждёт=self.words.ready_refusal(mark["причина"]),
                                              что_имена=[shorten(mark["причина"], MAX_DETAIL)]))
                continue
            after = mark.get("после")
            waits = f"Встанет в очередь после ветки «{self.title_of(after)}»" if after else "Встанет в очередь сама, в течение 10 минут"
            cards.append(self.branch_card(mark["ветка"], этап="готова", тон="ждёт", с=self.when(mark.get("когда")),
                                          сейчас=None, ждёт=waits))
        return cards

    def held_cards(self, folders: dict) -> list:
        return [self.branch_card(r["ветка"], этап="в_очереди", тон="беда", с=self.when(r.get("держится_с") or r.get("подано")),
                                 сейчас=self.words.of("причины", r.get("причина") or "держится"),
                                 ждёт="Отложена: вернётся в очередь, когда помеха уйдёт") for r in folders["держатся"]]

    def returned_names(self, busy: set) -> list:
        """Ветки, чей последний итог — возврат за сутки, и сейчас они нигде не стоят; новые сверху."""
        last = {}
        for item in self.state["history"].values():
            if item.get("ветка") and item["ts"] > last.get(item["ветка"], {"ts": 0})["ts"]:
                last[item["ветка"]] = item
        fresh = [i for i in last.values() if i["вид"] == "вернулась" and self.now - i["ts"] < RETURNED_FOR]
        alive = [i for i in fresh if i["ветка"] not in busy and not self.replaced(i, last.values(), busy)]
        return sorted(alive, key=lambda i: -i["ts"])

    def replaced(self, item: dict, others, busy: set) -> bool:
        """Ветку сменила новая с той же карточкой: стоит в очереди, решена позже или её правка свежее."""
        own = self.state["texts"].get(item["ветка"]) or {}
        task = (own.get("задачи") or [None])[0]
        moved = busy | {o["ветка"] for o in others if o["ts"] > item["ts"]}
        if not task:      # карточки нет — преемницу узнаём по той же правке
            subject = (own.get("правки") or [None])[0]
            return any(subject in (self.state["texts"].get(name) or {}).get("правки", []) for name in moved)
        if any(task in (self.state["texts"].get(name) or {}).get("задачи", [])[:1] for name in moved):
            return True
        fresh = list(self.git.fresh_branches().items())      # новые сверху
        newer = fresh[:next((n for n, (name, _) in enumerate(fresh) if name == item["ветка"]), 0)]
        return any(task in tasks for name, tasks in newer)

    def fixer(self, branch: str) -> dict:
        tasks = (self.state["texts"].get(branch) or {}).get("задачи") or []
        since = next((self.helpers[task] for task in tasks if task in self.helpers), None)
        text = "Над этой задачей сейчас работает помощник" if since else "Кто чинит, пока не записано"
        return {"чинит": text, "чинит_с": since}

    def returned_cards(self, items: list) -> list:
        return [self.branch_card(i["ветка"], этап="готова", тон="беда", с=i["ts"], сейчас=self.words.outcome(i),
                                 **self.words.checks(i), раз=i["раз"], **self.fixer(i["ветка"])) for i in items]

    # ── выпуск ───────────────────────────────────────────────────────────────────

    def stage_track(self, current: str | None, tone: str) -> list:
        steps = self.words.table.get("этапы_выпуска") or []
        at = next((n for n, step in enumerate(steps) if step["ключ"] == current), -1)
        mark = lambda n: "будет" if n > at else tone if n == at else "прошёл"  # noqa: E731
        return [{"имя": step["имя"], "состояние": mark(n)} for n, step in enumerate(steps)]

    def run_view(self, run: dict) -> dict:
        """Идущий выпуск. Стадии проверки идут рядом: на дорожке — самая поздняя, словами — все открытые."""
        order = [step["ключ"] for step in self.words.table.get("этапы_выпуска") or []]
        stages = run["стадии"][-1:] if all(s["до"] for s in run["стадии"]) else [s for s in run["стадии"] if not s["до"]]
        known = [self.words.stage(s["имя"]) for s in stages]
        placed = [w["этап"] for s in run["стадии"] if (w := self.words.stage(s["имя"]))["этап"] in order]
        current = max((w["этап"] for w in known if w["этап"] in order), key=order.index, default=placed[-1] if placed else None)
        if not any(self.held(lock) for lock in RELEASE_LOCKS):
            return {"идёт": False, "тон": "беда", "сейчас": "Выпуск оборвался без итога на этом этапе", "с": run["с"],
                    "этап_с": None, "шаги": self.stage_track(current, "беда")}
        waits = any(s["имя"] in ("ждёт пачку", "очередь") for s in stages)
        texts = list(dict.fromkeys(w["слова"] for w in known)) or ["Выпуск начинается"]
        return {"идёт": True, "тон": "ждёт" if waits else "работа", "сейчас": ". ".join(texts), "с": run["с"],
                "этап_с": min((s["с"] for s in stages), default=run["с"]),
                "шаги": self.stage_track(current, "ждёт" if waits else "идёт")}

    def next_release(self, cargo: bool, queue_busy: bool) -> tuple:
        """(когда возможен следующий выпуск, крайний срок или None) — теми же условиями, что release-train.py."""
        refusal = self.state["refusal"]
        if not self.release_on:
            return "Выпуски выключены в настройках", None
        if refusal and refusal["состояние"] in (3, 4):
            return "Сразу, как только будет исправлено то, что остановило прошлый", None
        if not cargo:
            return "Новых правок для выпуска нет", None
        latest = (self.state["arrival"] or 0) + self.release_wait_min * 60
        if queue_busy and latest > self.now:
            return "Когда опустеет очередь веток, но не позже", latest
        return "В ближайшие 5 минут", None

    def refusal_view(self) -> dict | None:
        refusal = self.state["refusal"]
        if not refusal:
            return None
        stage = self.words.stage(refusal["стадия"]) if refusal["стадия"] else None
        skip = self.state["skip"]
        later = self.words.refusal(skip["причина"]) if skip and skip["ts"] > refusal["ts"] else None
        return {"ts": refusal["ts"], "где": stage and stage["слова"], "этап": stage and stage["этап"],
                "почему": self.words.refusal(refusal["причина"], refusal["состояние"]),
                **self.words.checks({"что": refusal["что"].split(", ") if refusal["что"] else []}), "теперь": later}

    def release_view(self, tips: dict) -> dict:
        run, last, refusal = self.state["run"], self.state["release"], self.refusal_view()
        base, top = (last or {}).get("срез"), (run or {}).get("срез") or tips.get("master")
        cargo = self.git.cargo(base, top) if base and top else {}
        if run:
            view = self.run_view(run)
        else:
            view = {"идёт": False, "тон": "беда" if refusal else "тихо", "с": None, "этап_с": None,
                    "сейчас": "Прошлая попытка не удалась" if refusal else "Сейчас выпуск не идёт",
                    "шаги": self.stage_track((refusal or {}).get("этап"), "беда")}
        titles = self.contents(cargo)
        when, latest = self.next_release(bool(titles), self.held(QUEUE_LOCK))
        return {**view, "войдёт": titles[:MAX_CARGO], "войдёт_ещё": max(0, len(titles) - MAX_CARGO), "отказ": refusal,
                "следующий": "После того, как закончится этот" if view["идёт"] else when,
                "следующий_до": None if view["идёт"] else latest,
                "последний": {"тег": last["тег"], "ts": last["ts"]} if last else None}

    # ── выкаты ───────────────────────────────────────────────────────────────────

    def deploy_view(self) -> dict:
        last, lock = self.state["deploy"], self.log / DEPLOY_LOCK
        going = self.held(DEPLOY_LOCK)
        view = {"идёт": going, "с": lock.stat().st_mtime if going else None, "последний": last, "сейчас": "Сейчас ничего не устанавливается"}
        if going:
            view["сейчас"] = "Идёт установка новой версии"
        elif not last and not self.own_deploys:
            view["сейчас"] = "Отдельной установки здесь не бывает: новый код начинает работать на этом сервере, когда ветка принята"
        elif not last:
            if self.deploy_tag is False:
                self.deploy_tag = self.git.last_deploy_tag()
            view["метка"] = self.deploy_tag
            view["сейчас"] = "Записей об установках на этом сервере нет"
        return view

    # ── история ──────────────────────────────────────────────────────────────────

    def past_view(self, item: dict) -> dict:
        kind = item["вид"]
        if kind in ("слита", "вернулась"):
            card = self.branch_card(item["ветка"])
            text = None if item["итог"] == "слито" else self.words.outcome(item)
            return {"ts": item["ts"], "вид": kind, "заголовок": card["заголовок"], "зачем": card["зачем"], "пометка": card["пометка"], "текст": text,
                    **self.words.checks(item), "раз": item["раз"], "ветка": item["ветка"]}
        if kind == "выпуск":
            titles = self.contents(item)
            return {"ts": item["ts"], "вид": kind, "заголовок": f"Вышел выпуск {item['тег']}", "с": item["с"], "список": titles[:MAX_CARGO],
                    "ещё": max(0, len(titles) - MAX_CARGO)}
        if kind == "отказ":
            where = self.words.stage(item["стадия"])["слова"] if item["стадия"] else None
            return {"ts": item["ts"], "вид": kind, "заголовок": "Выпуск не вышел", "с": item["с"],
                    "текст": self.words.refusal(item["причина"], item["состояние"]), "где": where, **self.words.checks({"что": item["что"].split(", ") if item["что"] else []})}
        return {"ts": item["ts"], "вид": kind, "успех": item["успех"], "заголовок": "Установка прошла" if item["успех"] else "Установка не прошла",
                "текст": item["итог"], "что": [item["тег"]] if item["тег"] else []}

    def history_views(self) -> dict:
        """История двумя кусками: сегодня со вчера и старше. Пересобирается, лишь когда в ней новое:
        пересказ тысячи строк на каждом проходе стоил бы больше всего остального снимка."""
        edge, items = self.midnight(RECENT_DAYS - 1), self.state["history"]
        key = (edge, len(items), max((i["ts"] for i in items.values()), default=0), id(self.cards), id(self.plain))
        if key != self.past_key:
            views = [self.past_view(i) for i in sorted(items.values(), key=lambda i: -i["ts"])]
            recent = [v for v in views if v["ts"] >= edge]
            self.past = {name: {"история": scrubbed(part, self.scrub)}
                         for name, part in (("недавно", recent), ("раньше", views[len(recent):]))}
            self.past_key = key
        return self.past

    # ── снимок ───────────────────────────────────────────────────────────────────

    def headline(self, pack: dict | None, waiting: int, release: dict) -> dict:
        """Одна строка «что сейчас» и причина, если стоит или идёт дольше обычного."""
        merged = max((i["ts"] for i in self.state["history"].values() if i["вид"] == "слита"), default=None)
        line = {"слияние": merged, "с": None, "почему": None, "тон": "тихо", "выпуск": release["сейчас"] if release["идёт"] else None}
        if pack:
            count = len(pack["ветки"])
            verbs = {"собирается": ("Готовится к проверке", "Готовятся к проверке вместе"), "проверяется": ("Проверяется", "Проверяются вместе"),
                     "сливается": ("Принимается", "Принимаются вместе")}
            line.update({"текст": f"{verbs[pack['этап']][count > 1]} {branches_words(count)}", "с": pack["с"], "тон": pack["тон"]})
            if pack["тон"] != "работа":
                line["почему"] = pack["сейчас"]
            elif pack["долго"]:
                line["тон"] = "ждёт"
                line["почему"] = f"Дольше обычного: обычно около {pack['обычно_мин']} мин. {pack['сейчас']}"
        elif waiting:
            moving = self.held(QUEUE_LOCK)
            line.update({"текст": f"В очереди {branches_words(waiting)}, проверка ещё не началась", "тон": "работа" if moving else "ждёт",
                         "почему": None if moving else "Проверка ещё не запущена, начнётся сама в течение 10 минут"})
        else:
            line["текст"] = "Очередь веток пуста"
        return line

    def troubles(self, unread: dict) -> list:
        names = {facts.QUEUE_JOURNAL: "Журнал очереди веток", facts.TRAIN_JOURNAL: "Журнал выпусков", facts.DEPLOY_JOURNAL: "Журнал установок"}
        words = {facts.NO_FILE: "ещё не заведён: записей нет", facts.NO_RIGHTS: "не читается: нет прав. Данные ниже неполные"}
        # Журнала выкатов нет у сервера без продукта — об этом говорит сам раздел выкатов.
        found = [f"{names[name]} {words[why]}" for name, why in unread.items()
                 if why and (name, why) != (facts.DEPLOY_JOURNAL, facts.NO_FILE)]
        found += [f"{names[name]} повреждён: {count_words(torn['число'], 'запись', 'записи', 'записей')} не прочитать, остальное показано"
                  for name, torn in self.state["torn"].items()]
        queue = self.log / "merge-queue"
        if queue.exists() and not os.access(queue, os.R_OK | os.X_OK):
            found.append("Папка очереди не читается: нет прав. Очередь ниже может быть неполной")
        return found

    def midnight(self, days_back: int) -> float:
        day = dt.datetime.fromtimestamp(self.now).astimezone().replace(hour=0, minute=0, second=0, microsecond=0)
        return (day - dt.timedelta(days=days_back)).timestamp()

    # ── план ─────────────────────────────────────────────────────────────────────

    def places(self, folders: dict, pack: dict | None, returned: list) -> dict:
        """{задача: где она}: по веткам с её трейлером и помощникам; из нескольких мест — ближнее к концу."""
        refused = [r["ветка"] for r in folders["готовы"] if r.get("причина")]
        rows = [("вернулась", [*refused, *(i["ветка"] for i in returned)]), ("в_очереди", [r["ветка"] for r in folders["заявки"]]),
                ("готова", [r["ветка"] for r in folders["готовы"] if not r.get("причина")]), ("отложена", [r["ветка"] for r in folders["держатся"]])]
        rows += [(pack["этап"], [card["ветка"] for card in pack["ветки"]])] if pack else []
        busy = {name for _, names in rows for name in names}
        merged = [i["ветка"] for i in self.state["history"].values() if i["вид"] == "слита" and i["ветка"] not in busy]
        found = [(key, task) for key, names in [*rows, ("слита", merged)] for name in names
                 for task in (self.state["texts"].get(name) or {}).get("задачи") or []]
        found += [("не_подана", task) for name, tasks in self.git.fresh_branches().items() if name not in busy and name not in merged for task in tasks]
        found += [("ревью" if task in self.reviews else "пишется", task) for task in self.helpers]
        ranked = branch_flow_plan.PLACES
        return {task: key for key, task in sorted(found, key=lambda row: ranked[row[0]][1])}

    def files_moving(self, places: dict) -> dict:
        """Большой файл → место ветки порядка в коде, которая его меняет."""
        if self.plan is None:
            return {}
        item = next((i for i in self.plan.items if i.get("большие") is not None), None)
        moving = {}
        for name in self.asked:
            tasks = (self.state["texts"].get(name) or {}).get("задачи") or []
            if item and name in self.live and self.plan.of_branch(tasks, self.cards) is item:
                moving.update({path: places.get(tasks[0], "неясно") for path in self.git.changed_files(name)})
        return moving

    def letter_title(self, task: str, card: dict) -> str:
        """Письмо без названия, но с веткой уже разобрано: говорит о нём ветка, если она не общая на много задач."""
        own = [name for name, text in self.state["texts"].items() if task in text["задачи"] and len(text["задачи"]) <= 2]
        if own:
            return self.title_of(own[-1])
        started = card["status"] != "plan" or any(task in text["задачи"] for text in self.state["texts"].values())
        return branch_flow_plan.STARTED_LETTER if started else branch_flow_plan.NEW_LETTER

    def task_title(self, task: str, card: dict) -> tuple:
        """(название, зачем, пометка) задачи плана; описание простыми словами пишет тот же писатель, что и веткам."""
        if is_raw_letter(card):      # описывать нечего: модель сочинила бы смысл по имени файла
            return self.letter_title(task, card), None, None
        said = self.plain.get(card_key(task, card)) or {}
        if said.get("что"):
            return said["что"], said.get("зачем"), None
        title = human_title(card, []) or shorten(str(card.get("summary") or ""), MAX_TITLE) or task
        return title, None, None if said.get("отказ") else self.words.of("описание_задержано", self.delay) if self.delay else "Описание готовится"

    def plan_view(self, folders: dict, pack: dict | None, returned: list, tip: str) -> dict | None:
        """План работ; у копии плана нет — None."""
        if not self.plan:
            return None
        self.task_places = places = self.places(folders, pack, returned)
        letters = self.letters.counts(self.cards, tip, self.state.setdefault("письма", {})) if self.letters else None
        self.paths = self.task_paths(tip)
        # Пока история master не дочитана или доски нет, процент занижен: страница должна об этом сказать.
        return {**self.plan.view(self.cards, places, self.files_moving(places), self.task_title, self.now, letters, self.paths),
                "этапы_полны": self.facts_whole()}

    def facts_whole(self) -> bool:
        return self.work.sound and self.board is not None

    def task_paths(self, tip: str) -> dict:
        """{задача плана: её путь}. Свежие ветки обходит второй снимок процесса, как и fresh_branches."""
        cards = self.plan.on_plan(self.cards)
        cut = (self.state["release"] or {}).get("срез")
        if self.named_for is not self.cards:
            self.named_for, self.named = self.cards, task_path.named_commits(cards)
        self.work.learn(tip, cut, set(cards), self.git.fresh_tips if self.steps == 2 else None, self.named)
        key = (id(self.cards), id(self.board), self.work.version)
        if key == self.paths_key:
            return self.paths
        self.paths_key = key
        return {task: self.new_path(task, card) for task, card in cards.items()}

    def new_path(self, task: str, card: dict) -> dict:
        return task_path.task_path(card, (self.board or {}).get(task) or [], self.work.of(task),
                                   task_path.part_done(card, *branch_flow_plan.steps_of(card)), self.release_on)

    def path_of(self, task: str, card: dict) -> dict:
        """Путь любой задачи: у задач плана он уже посчитан, у остальных — тем же расчётом."""
        return self.paths.get(task) or self.new_path(task, card)

    def note_changes(self, changes) -> dict | None:
        """Сдвиги плана за 14 дней, если появился новый. Пока факты прочитаны не все, сравнивать нечего. Задачу, которой
        доска ещё не видела, ждём: без отметок гейта её бумаги выглядят пропавшими."""
        if not self.raw_plan or not self.facts_whole():
            return None
        known = {task: path for task, path in self.paths.items() if task in self.board or path["сейчас"] is None}
        if not changes.note(self.now, known, task_path_history.percents(self.raw_plan)) and changes.shown:
            return None
        changes.shown = True
        return scrubbed(changes.view(self.now, lambda task: self.task_title(task, self.cards.get(task) or {"title": task, "status": "done"})[0]), self.scrub)

    def plan_asks(self, shown: dict | None) -> list:
        """Кому из задач плана нужно описание: открытым текущего и следующего этапа, ближние к концу — раньше."""
        stages = [s for s in ((shown or {}).get("сейчас"), (shown or {}).get("дальше")) if s]
        rows = [row for stage in stages for part in [*stage["пункты"], *stage["шаги"]] for row in part["задачи"] if row["пометка"]]
        found = []
        for row in sorted(rows, key=lambda r: -r["ранг"]):
            card = self.cards[row["id"]]
            found.append({"ветка": row["id"], "вершина": card_key(row["id"], card), "число": 0,
                          "название": str(card.get("title") or ""), "суть": str(card.get("summary") or "")})
        return found

    def forget_texts(self, live: set) -> None:
        keep = live | {i.get("ветка") for i in self.state["history"].values()}
        self.state["texts"] = {name: text for name, text in self.state["texts"].items() if name in keep}

    def state_key(self) -> str:
        """Печать состояния: пока она прежняя, писать его на диск незачем — оно весит сотни килобайт."""
        small = {name: value for name, value in self.state.items() if name not in ("history", "texts")}
        tips = sorted((name, text["вершина"]) for name, text in self.state["texts"].items())
        return f"{small}{self.past_key}{tips}"

    def step(self, now: float, cards: dict, helpers: dict, reviews=frozenset()) -> tuple:
        """(снимок вкладки, {"недавно": …, "раньше": …} — история двумя кусками). reviews — задачи, где помощник судит чужую работу."""
        self.reviews = set(reviews)
        self.steps += 1
        self.git.refresh_due = self.steps == 2
        self.now, self.cards, self.helpers, self.locks = now, cards, helpers, None
        unread = {name: facts.read_journal(self.state, self.log, name) for name in facts.TAKERS}
        facts.expire(self.state, now)
        folders = self.read_queue()
        marks = [*folders["заявки"], *folders["готовы"], *folders["держатся"]]
        busy = {r["ветка"] for r in marks} | set((folders["пачка"] or {}).get("ветки") or [])
        live = busy | {r["после"] for r in folders["готовы"] if r.get("после")}
        live |= {i["ветка"] for i in self.returned_names(busy)}
        tips = self.git.tips(live)
        self.git.learn_live(live, tips)
        self.git.learn_past()
        returned = [i for i in self.returned_names(busy) if i["ветка"] in tips]
        self.forget_texts(live)
        self.asked = self.ask_order(folders, returned)
        pack = self.pack_view(folders["пачка"])
        release = self.release_view(tips)
        self.live = busy | {i["ветка"] for i in returned}
        self.raw_plan = self.plan_view(folders, pack, returned, tips.get("master") or "")
        self.shown_plan = scrubbed(self.raw_plan, self.scrub)
        past = self.history_views()
        view = {"сейчас": self.headline(pack, len(folders["заявки"]), release), "беды": self.troubles(unread),
                "этапы": self.words.table.get("этапы_ветки") or [], "пачка": pack,
                "очередь": self.queue_cards(folders, pack), "готовы": self.ready_cards(folders),
                "держатся": self.held_cards(folders), "вернулись": self.returned_cards(returned[:MAX_RETURNED]),
                "вернулись_ещё": max(0, len(returned) - MAX_RETURNED),
                "выпуск": release, "выкаты": self.deploy_view(),
                "раньше": len(past["раньше"]["история"])}
        return scrubbed(view, self.scrub), past
