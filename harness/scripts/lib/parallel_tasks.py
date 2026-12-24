"""Какие задачи карты можно запустить прямо сейчас, не столкнувшись файлами.

Зовёт `scripts/work-queue.py <карта> --запустить [N]`: порядок задач считает он, занятость —
судья скорости (harness/demons/speed_mode.py), здесь — файлы задач, занятые файлы и отбор.
Карта, журналы и чужие деревья только читаются.

Файлы задачи: поле `файлы` карточки; без него — оценка, первая непустая:
  1. коммиты с её Dev-Map и пути кода из её текста;
  2. письмо копии, по которому она заведена (из него берутся только пути, что есть в репозитории).
Ни того, ни другого — «файлы не известны»: такую задачу запускают одну. Оценки по родне нет: за 8 дней
она ошиблась в 12 случаях из 14 и при этом занимала чужие файлы.
Общие файлы (`запуск.общие_файлы` в queue.yaml) пересечением не считаются.

Память — $LOG_DIR/parallel-tasks/: history.json — коммиты master с их файлами, cards.json — разобранные
карточки по отпечатку текста. То и другое неизменно, поэтому читается только новое; испорченная или
чужая память собирается заново.
"""
from __future__ import annotations

import fnmatch
import functools
import importlib.util
import json
import re
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import NamedTuple

import config

DEFAULTS = {"сразу": 10, "запас_минимум": 10, "общие_файлы": ["dev-map.yaml", ".tasks/*", "docs/*"]}
CODE_PATH = re.compile(r"(?:scripts|harness|panel|skills|\.claude)/[\w./-]+")
# Эту фразу пишет заводящий скрипт в каждую свою карточку: путь в ней — автор, а не предмет правки.
AUTHOR_NOTE = re.compile(r"[Кк]арточка заведена КОДОМ \([^)]*\)")
TEXT_FIELDS = ("title", "summary", "checklist")
LETTER_SOURCE = re.compile(r"evolution:(находки/.+?)@")
FOLDED_INTO = re.compile(r"→\s*([a-z]+\.[\w-]+)")
TASK_ID = re.compile(r"[a-z]+\.[^\s,]+")
TREES = ".claude/worktrees/"
HELPER_TREE = re.compile(r"^\.claude/worktrees/[^/]+/")
OPEN = ("plan", "wip")
# Полмегабайта запусков — около пяти суток; весь журнал разбирался бы дольше карты.
LAUNCHES_TAIL, CLAIMS_TAIL = 1 << 19, 1 << 20
# Оценке хватает последних коммитов: у долгой карточки старые называют уже чужие файлы.
COMMITS_PER_CARD = 15
GIT_THREADS = 8

# Причины, по которым задача не готова. Снимаемые одним шагом — у них есть, что назвать смене.
NO_FILES, OVERLAP, WAITS, TAKEN, PAUSED = ("файлы не известны", "пересекается", "ждёт", "уже ведётся",
                                            "отложена владельцем")
TRIAGE, CLOSING, REPORT = "сперва разбор", "осталось закрыть", "отчёт, не задача"
KINDS = (CLOSING, TRIAGE, OVERLAP, WAITS, TAKEN, PAUSED, NO_FILES, REPORT)
ONE_STEP = {NO_FILES: "назвать файлы (поле `файлы`)", OVERLAP: "дождаться", WAITS: "снять ожидание",
            TRIAGE: "разобрать", CLOSING: "закрыть"}


COMMIT_ROW = "%x1e%H%x1f%ct%x1f%s%x1f%(trailers:key=Dev-Map,valueonly,separator=%x2C)%x1f%S%x1f"
MEMORY = "parallel-tasks/history.json"
CARDS_MEMORY = "parallel-tasks/cards.json"
# Заголовок «<вид> от <сервер>: <имя файла>» пишет сеть серверов; разобравший письмо его переписывает.
RAW_LETTER = re.compile(r"^\S+ от \S+: ")
UPDATE_REPORT = re.compile(r"-update-[0-9a-f]{7}-(?!.*-patch-).*-ok$")
LEFTOVER = re.compile(r"остаток:\s*(.+)", re.I | re.S)
NOT_TRIAGED = re.compile(r"не разобран")
CLOSING_WORK = re.compile(r"ревью|review|бумаг|при[её]мк|кода нет|жив(?:ая|ой|ую)\s+(?:\S+\s+)?(?:проверк|прогон)", re.I)
# Ветка моложе — сделанное ждёт ревью или подачи; старше — брошена, её задачу надо брать заново.
UNMERGED_DAYS = 3


class Files(NamedTuple):
    paths: frozenset
    source: str


class Offer(NamedTuple):
    card: dict
    files: Files
    note: str = ""


class Commit(NamedTuple):
    sha: str
    at: int
    subject: str
    ids: list
    branch: str
    paths: list


class Unmerged(NamedTuple):
    branch: str
    at: int


class Refusal(NamedTuple):
    card: dict
    kind: str
    why: str
    steps: int          # сколько разных препятствий держит задачу


class Occupied(NamedTuple):
    paths: dict         # путь → кто держит
    cards: dict         # id карточки → кто ведёт
    helpers: int
    branches: int
    silent: list        # [(карточка, кто)] помощники, что ещё ничего не записали
    unread: list        # чего прочитать не удалось: молчание выглядело бы как «свободно»


def git(root: Path, *args: str, stdin: str | None = None) -> str | None:
    """Вывод git; None — команда не удалась. Блокировок не берёт: деревья чужие и живые."""
    done = subprocess.run(["git", "--no-optional-locks", "-c", "core.quotePath=false", "-C", str(root), *args],
                          input=stdin, capture_output=True, text=True, errors="replace")
    return done.stdout if done.returncode == 0 else None


class Background:
    """git, который идёт, пока разбирается карта. Вывод — в файл: полный канал его остановил бы,
    а поток-читатель нельзя заводить до ветвления процессов разбора."""

    def __init__(self, root: Path, *args: str):
        self.output = tempfile.TemporaryFile("w+", encoding="utf-8", errors="replace")
        self.process = subprocess.Popen(["git", "-c", "core.quotePath=false", "-C", str(root), *args],
                                        stdout=self.output, stderr=subprocess.DEVNULL)

    def text(self) -> str:
        if self.process.wait():
            raise RuntimeError(f"git не ответил: {' '.join(self.process.args[5:8])}")
        self.output.seek(0)
        return self.output.read()


def load_speed_mode(root: Path):
    spec = importlib.util.spec_from_file_location("speed_mode", root / "harness" / "demons" / "speed_mode.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules["speed_mode"] = module
    spec.loader.exec_module(module)
    return module


# ───────────────────────── файлы задачи ─────────────────────────

@functools.lru_cache
def pattern(shapes: tuple) -> re.Pattern:
    return re.compile("|".join(map(fnmatch.translate, shapes)) or r"(?!)")


def matches(name: str, shapes) -> bool:
    return bool(pattern(tuple(shapes)).match(name))


def as_list(value) -> list:
    return [value] if isinstance(value, str) else [v for v in value or [] if isinstance(v, str)]


def commit_rows(text: str) -> list:
    """[Commit] вывода git log с форматом COMMIT_ROW; пути — если просили --name-only."""
    rows = [row.split("\x1f") for row in text.split("\x1e")[1:]]
    return [Commit(sha, int(at), subject, TASK_ID.findall(trailer), branch.removeprefix("refs/heads/"),
                   [path for path in paths.split("\n") if path])
            for sha, at, subject, trailer, branch, paths in rows]


class History:
    """Коммиты master с файлами: помнятся на диске, дочитываются новые."""

    def __init__(self, project: Path, memory: Path):
        self.memory = memory
        self.tip = (git(project, "rev-parse", "master") or "").strip()
        known, self.old = self.remembered()
        if known and git(project, "merge-base", "--is-ancestor", known, "master") is None:
            known, self.old = "", []
        self.known = known
        self.fresh = Background(project, "log", "--no-merges", "--no-renames", "--name-only",
                                f"--format={COMMIT_ROW}", f"{known}..{self.tip}" if known else self.tip)

    def remembered(self) -> tuple[str, list]:
        try:
            body = json.loads(self.memory.read_text(encoding="utf-8"))
            return (body["tip"], [Commit(*row) for row in body["rows"]]) if body["form"] == COMMIT_ROW else ("", [])
        except (OSError, ValueError, KeyError, TypeError):
            return "", []

    def commits(self) -> list:
        """Новые первыми, как их отдаёт git log."""
        found = commit_rows(self.fresh.text()) + self.old
        if self.known != self.tip:
            self.remember(found)
        return found

    def remember(self, commits: list) -> None:
        # Память ускоряет, но не нужна для ответа: диск не дал записать — в следующий раз прочтём заново.
        try:
            self.memory.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile("w", dir=self.memory.parent, delete=False, encoding="utf-8") as draft:
                json.dump({"form": COMMIT_ROW, "tip": self.tip, "rows": commits}, draft, ensure_ascii=False)
            Path(draft.name).replace(self.memory)
        except OSError:
            pass


class TaskFiles:
    """Файлы карточек и то, что о них знает история."""

    def __init__(self, project: Path, shared: list, letters: Path, memory: Path):
        self.project, self.shared, self.letters, self.now = project, shared, letters, time.time()
        self.history = History(project, memory)
        branches = ("log", "--branches", "--no-merges", f"--format={COMMIT_ROW}")
        self.all_unmerged = Background(project, *branches, "--not", "master")
        self.fresh_unmerged = Background(project, *branches, f"--since={UNMERGED_DAYS}.days", "--no-renames",
                                         "--name-only", "--not", "master")
        self.listing = Background(project, "ls-tree", "-r", "--name-only", "master")
        self.tracked: set = set()
        self.master: list = []          # коммиты master, новые первыми
        self.commits: dict = {}         # id → его коммиты в master
        self.unmerged: dict = {}        # id → самая свежая неслитая ветка с его коммитом
        self.branch_paths: dict = {}    # путь → свежая неслитая ветка, которая его правит
        self.cards: dict = {}

    def read(self, cards: dict) -> None:
        self.cards, self.tracked = cards, set(self.listing.text().splitlines())
        self.master = self.history.commits()
        for commit in self.master:
            for task_id in commit.ids:
                self.commits.setdefault(task_id, []).append(commit)
        # Слитость — по заголовку: очередь переносит коммит, и sha у него другой.
        merged = {commit.subject for commit in self.master}
        for commit in commit_rows(self.all_unmerged.text()):
            if commit.subject in merged:
                continue
            for task_id in commit.ids:
                if task_id not in self.unmerged or self.unmerged[task_id].at < commit.at:
                    self.unmerged[task_id] = Unmerged(commit.branch, commit.at)
        for commit in commit_rows(self.fresh_unmerged.text()):
            if commit.subject not in merged:
                self.branch_paths.update(dict.fromkeys(commit.paths, commit.branch))

    def branch_age(self, card: dict) -> float | None:
        """Сколько суток неслитой ветке карточки; None — ветки нет."""
        found = self.unmerged.get(card["id"])
        return (self.now - found.at) / 86400 if found else None

    def merged_code(self, card: dict) -> set:
        recent = self.commits.get(card["id"], [])[:COMMITS_PER_CARD]
        return self.known(path for commit in recent for path in commit.paths)

    def changed_after(self, task_id: str, paths: list, moment: float) -> str | None:
        """Коммит по карточке или в названные пути не раньше момента: «sha по карточке», «sha в пробу»."""
        later = [commit for commit in self.master if commit.at >= moment]
        for commit in later:
            if task_id in commit.ids:
                return f"{commit.sha[:9]} по карточке"
        folders = tuple(f"{path.rstrip('/')}/" for path in paths)
        for commit in later:
            if any(path in paths or path.startswith(folders) for path in commit.paths):
                return f"{commit.sha[:9]} в пробу"
        return None

    def known(self, paths) -> set:
        """Пути, которые есть в master и не общие: удалённый и выдуманный файл ни с кем не спорит."""
        return {path for path in paths if path in self.tracked and not matches(path, self.shared)}

    def named_in(self, text: str) -> set:
        return self.known(path.rstrip(".,/") for path in CODE_PATH.findall(text))

    def letter(self, card: dict) -> set:
        found = LETTER_SOURCE.match(str(card.get("источник") or ""))
        if not found or ".." in found[1]:
            return set()
        try:
            return self.named_in((self.letters / found[1]).read_text(encoding="utf-8", errors="replace"))
        except OSError:
            return set()

    def declared(self, card: dict) -> set:
        """Каталог с косой чертой на конце раскрывается; пути ещё не созданных файлов остаются."""
        paths = set()
        for path in as_list(card.get("файлы")):
            paths |= {t for t in self.tracked if t.startswith(path)} if path.endswith("/") else {path}
        return {path for path in paths if not matches(path, self.shared)}

    def of(self, card: dict) -> Files | None:
        if as_list(card.get("файлы")):
            return Files(frozenset(self.declared(card)), "карточка")
        text = AUTHOR_NOTE.sub("", " ".join(str(card.get(key) or "") for key in TEXT_FIELDS))
        paths = self.merged_code(card) | self.named_in(text)
        if paths:
            return Files(frozenset(paths), "оценка: коммиты и текст карточки")
        paths = self.letter(card)
        return Files(frozenset(paths), "оценка: письмо копии") if paths else None


# ───────────────────────── кто что занял ─────────────────────────

def open_calls(rows: list, speed) -> dict:
    """Вызов → строка запуска, чей последний запуск или возобновление позже последнего конца."""
    launched, started, finished = {}, {}, {}
    for row in rows:
        call, at = (row.get("data") or {}).get("вызов"), speed.parse_ts(row.get("ts"))
        if not call or at is None:
            continue
        row["_at"] = at
        if row.get("event") == "agent.finish":
            finished[call] = at
        elif row.get("outcome") == "ok":
            started[call] = at
            if row.get("event") == "agent.launch" or call not in launched:
                launched[call] = row
    return {call: row for call, row in launched.items() if started[call] > finished.get(call, 0)}


def described(meta: Path) -> str:
    """Описание из meta помощника: у возобновлённого строка запуска могла уйти из хвоста журнала."""
    try:
        return str(json.loads(meta.read_text(encoding="utf-8")).get("description") or "")
    except (OSError, ValueError, AttributeError):
        return ""


def live_helpers(speed, logs: Path, card_ids: set, now: float) -> list:
    """[(id помощника или "", карточка, описание)] — кто пишет сейчас."""
    data, stall = speed.load_data(), speed.load_script("stall_in_log", "stall-in-log.py")
    rows = speed.read_tail_rows(logs / "вызовы-агентов.jsonl",
                                ("agent.launch", "agent.finish", "agent.resume"), LAUNCHES_TAIL)
    by_call = {row["data"]["вызов"]: row for row in rows
               if row.get("event") == "agent.launch" and (row.get("data") or {}).get("вызов")}
    transcripts, hung, cache, found = stall.project_transcripts(), stall.hung_minutes() * 60, {}, []
    for call, row in open_calls(rows, speed).items():
        if speed.launch_state(row, now, data, transcripts, hung, cache) != "alive":
            continue
        meta = cache[row.get("session")].get(call)
        agent = meta.name.removeprefix("agent-").removesuffix(".meta.json") if meta else ""
        title = row["data"].get("описание") or (described(meta) if meta else "") or call
        found.append((agent, speed.task_of(row, by_call, card_ids), title))
    return found


def tree_files(tree: Path) -> list | None:
    """Файлы ветки дерева против master вместе с незакоммиченным; None — дерево не прочитано."""
    changed = git(tree, "diff", "--name-only", "--merge-base", "master")
    fresh = git(tree, "ls-files", "--others", "--exclude-standard")
    return None if changed is None or fresh is None else changed.splitlines() + fresh.splitlines()


def fresh_claims(speed, logs: Path, project: Path, now: float) -> tuple[dict, set]:
    """({помощник: пути от корня проекта}, {карточки}) свежих заявок: дерева у помощника может не быть."""
    window = speed.conf_float("FILE_CLAIM_MIN", 60) * 60
    paths, cards = {}, set()
    for row in speed.read_tail_rows(logs / "заявки-на-файлы.jsonl", ('"file.claim"',), CLAIMS_TAIL):
        if row.get("outcome") != "ok" or now - (speed.parse_ts(row.get("ts")) or 0) > window:
            continue
        data = row.get("data") or {}
        cards.add(row.get("task"))
        path = str(data.get("путь") or "")
        if path.startswith(f"{project}/"):
            paths.setdefault(data.get("агент"), set()).add(HELPER_TREE.sub("", path.removeprefix(f"{project}/")))
    return paths, cards


def occupied(root: Path, project: Path, cards: list, shared: list) -> Occupied:
    """`cards` — [(линия, карточка)], как их ждёт судья скорости."""
    speed, logs, now = load_speed_mode(root), Path(config.log_dir()), time.time()
    helpers = live_helpers(speed, logs, {card["id"] for _, card in cards}, now)
    branches, (claims, claimed) = speed.waiting_branches(), fresh_claims(speed, logs, project, now)
    paths, taken, silent, unread = {}, {}, [], []
    trees = [project / TREES / f"agent-{agent}" for agent, _, _ in helpers]
    with ThreadPoolExecutor(GIT_THREADS) as pool:
        in_trees = list(pool.map(lambda tree: tree_files(tree) if tree.is_dir() else [], trees))
        in_queue = list(pool.map(lambda b: git(project, "diff", "--name-only", f"master...{b}"), branches))
    for branch, listed in zip(branches, in_queue):
        if listed is None:
            unread.append(f"ветка очереди {branch}")
        for path in (listed or "").splitlines():
            paths.setdefault(path, f"ветка очереди {branch}")
    for (agent, task_id, title), listed in zip(helpers, in_trees):
        holder = f"помощник «{title}»"
        taken.setdefault(task_id, holder)
        if listed is None:
            unread.append(f"дерево помощника «{title}»")
        written = {p for p in {*(listed or []), *claims.get(agent, ())} if not matches(p, shared)}
        for path in written:
            paths.setdefault(path, holder)
        if not written:
            silent.append((task_id, holder))
    for reason, ids in (("ветка по ней в очереди слияния", speed.queued_cards(cards)),
                        ("свежая заявка на файл", claimed),
                        ("свежий коммит кода в master", speed.recent_commit_cards(now))):
        for task_id in ids:
            taken.setdefault(task_id, reason)
    for task_id in speed.busy_batches(cards, set(taken)):
        taken[task_id] = "ведут её пачку"
    for task_id in speed.umbrella_cards(cards):
        taken.setdefault(task_id, "зонтик: работу ведут дети")
    return Occupied(paths, taken, len(helpers), len(branches), silent, unread)


# ───────────────────────── отбор ─────────────────────────

def paused(card: dict, pauses: list) -> str:
    """Чем владелец отложил задачу. `карточки` — образцы id, `слова` — в заголовке (в описании они
    цитаты), `признак` сужает `карточки`: хотя бы одно его слово стоит в заголовке или описании."""
    title = str(card.get("title") or "").lower()
    text = f"{title} {str(card.get('summary') or '').lower()}"
    for pause in pauses:
        signs = pause.get("признак") or [""]
        by_id = matches(card["id"], pause.get("карточки") or []) and any(sign in text for sign in signs)
        if by_id or any(word in title for word in pause.get("слова") or []):
            return str(pause.get("почему") or "слово владельца")
    return ""


def said_leftovers(card: dict) -> list:
    """Что осталось, словами карточки: части после «ОСТАТОК:»."""
    said = LEFTOVER.search(str(card.get("summary") or ""))
    return [part.strip() for part in re.split(r";|\.\s", said[1]) if part.strip(" .")] if said else []


def closing_only(part: str, cards: dict) -> bool:
    """Остаток без кода: бумага, ревью, живая проверка либо работа, которую ведёт другая карточка."""
    return bool(CLOSING_WORK.search(part)) or any(i.rstrip(".;:)") in cards for i in TASK_ID.findall(part))


def not_a_launch(card: dict, files: TaskFiles) -> tuple[str, str] | None:
    """(вид, почему), если карточке нужен не помощник с кодом, а разбор или закрытие."""
    if RAW_LETTER.match(str(card.get("title") or "")) and str(card.get("источник") or "").startswith("evolution:"):
        if UPDATE_REPORT.search(card["id"]):
            return REPORT, "копия обновилась без ошибок"
        return TRIAGE, "письмо копии никто не разобрал"
    said = said_leftovers(card)
    if any(NOT_TRIAGED.search(part) for part in said):
        return TRIAGE, "остаток не разобран"
    if said:
        return (CLOSING, "; ".join(said)) if all(closing_only(part, files.cards) for part in said) else None
    # Остаток не назван: судят открытые пункты, и только когда код начатой карточки вышел весь.
    if card.get("status") != "wip" or not files.merged_code(card) or card["id"] in files.unmerged:
        return None
    left = [str(item.get("label")) for item in card.get("checklist") or [] if not item.get("done")]
    if all(closing_only(part, files.cards) for part in left):
        return CLOSING, f"код в master; {'; '.join(left) or 'открытых пунктов нет'}"
    return None


def priority(card: dict, groups: list) -> int:
    return next((n for n, group in enumerate(groups) if matches(card["id"], group.get("карточки") or [])),
                len(groups))


def folded(card: dict, cards: dict) -> str:
    """Карточка, в которую эту свели при разборе: работа живёт там."""
    found = FOLDED_INTO.findall(str(card.get("summary") or ""))
    target = card.get("дубль_из") or (found[-1] if found else "")
    return target if target != card["id"] and target in cards else ""


def obstacles(card: dict, waits: dict, busy: Occupied, pauses: list, files: TaskFiles) -> list:
    """[(вид, почему)] — всё, что держит задачу, кроме файлов. `waits` — то же от прибора очереди."""
    found = []
    cards = files.cards
    pause, target, holder = paused(card, pauses), folded(card, cards), busy.cards.get(card["id"])
    other = not_a_launch(card, files)
    if pause:
        found.append((PAUSED, pause))
    if holder:
        found.append((TAKEN, holder))
    elif card["id"] in files.unmerged and files.branch_age(card) < UNMERGED_DAYS:
        found.append((TAKEN, f"есть неслитая ветка {files.unmerged[card['id']].branch}"))
    if target:
        found.append((TAKEN, f"сведена в {target} ({cards[target].get('status')})"))
    if card.get("исполнитель") == "строитель":
        found.append((TAKEN, "чинит строитель харнеса"))
    return found + waits.get(card["id"], []) + ([other] if other else [])


def select(ordered: list, waits: dict, busy: Occupied, files: TaskFiles, pauses: list) -> tuple:
    """(предложения, отказы): задачи берутся по порядку, занятое ими занято для следующих.

    Предложений столько, сколько набралось: сколько показать, решает печать, а весь запас — число.
    """
    held, offers, refusals = {p: h for p, h in busy.paths.items() if not matches(p, files.shared)}, [], []
    # Только что запущенный ещё ничего не записал: держит то, что назовёт его карточка.
    for task_id, holder in busy.silent:
        expected = files.of(files.cards[task_id]) if task_id in files.cards else None
        for path in expected.paths if expected else ():
            held.setdefault(path, holder)
    for path, branch in files.branch_paths.items():
        if not matches(path, files.shared):
            held.setdefault(path, f"неслитая ветка {branch}")
    # У карточки со старой веткой работа, возможно, уже сделана: она уступает файлы остальным.
    for card in sorted(ordered, key=lambda card: card["id"] in files.unmerged):
        found = obstacles(card, waits, busy, pauses, files)
        named = files.of(card)
        if named is None:
            found.append((NO_FILES, "запускать только одну, не в пачке"))
        else:
            clashes = {}
            for path in sorted(named.paths & held.keys()):
                clashes.setdefault(held[path], []).append(path)
            found += [(OVERLAP, f"{holder}: {', '.join(paths[:3])}") for holder, paths in clashes.items()]
        if found:
            refusals.append(Refusal(card, *found[0], len(found)))
            continue
        old = files.unmerged.get(card["id"])
        note = old and (f"есть старая ветка {old.branch}, {int(files.branch_age(card))} суток: "
                        "сперва посмотри, что в ней сделано")
        offers.append(Offer(card, named, note or ""))
        held.update(dict.fromkeys(named.paths, card["id"]))
    return offers, refusals


def one_step(refusals: list) -> list:
    return [r for r in refusals if r.steps == 1 and r.kind in ONE_STEP]


# ───────────────────────── печать ─────────────────────────

def short(paths, limit: int = 4) -> str:
    listed = sorted(paths)
    return ", ".join(listed[:limit]) + (f" и ещё {len(listed) - limit}" if len(listed) > limit else "")


def clip(text, limit: int = 110) -> str:
    line = " ".join(str(text).split())
    return line if len(line) <= limit else line[:limit - 1] + "…"


def report(offers: list, refusals: list, busy: Occupied, why: dict, cfg: dict, limit: int,
           full: bool = False) -> list:
    lines = [f"запустить сейчас: {min(limit, len(offers))} из запаса {len(offers)} — по оценке, без общих файлов "
             f"между собой, с помощниками ({busy.helpers}) и ветками очереди ({busy.branches})"]
    lines += [f"ВНИМАНИЕ, не прочитано, пересечения с ним не видны: {name}" for name in busy.unread]
    for number, (card, files, note) in enumerate(offers[:limit], 1):
        lines += [f"  {number}. {card['id']} — {clip(card.get('title'))}",
                  f"     почему: {clip(why.get(card['id'], ''), 160)}",
                  f"     файлы ({files.source}): {short(files.paths) or 'только общие'}"]
        lines += [f"     {note}"] if note else []
    lines.append(f"не готовы: {len(refusals)}")
    for kind in KINDS:
        group = [r for r in refusals if r.kind == kind]
        shown = group if full else group[:3]
        if group:
            lines.append(f"  {kind}: {len(group)}")
            lines += [f"    {r.card['id']} — {clip(r.why, 160)}" for r in shown]
    minimum = cfg["запас_минимум"]
    if len(offers) < minimum:
        near = one_step(refusals)
        lines.append(f"запас мал: {len(offers)}, нужно не меньше {minimum}. "
                     f"Одного шага не хватает карточкам: {len(near)}")
        lines += [f"  {r.card['id']} — {ONE_STEP[r.kind]}: {clip(r.why, 140)}"
                  for r in (near if full else near[:minimum])]
    return lines


def ranked(places: list, cards: dict, groups: list) -> list:
    """Карточки по местам прибора очереди, но сперва группы приоритета владельца. Выше групп —
    стоящий поезд, красный master и прямое слово владельца; остальное начатое и тревоги — ниже:
    иначе первые места занимает брошенное начатое, а названное владельцем первым не видно."""
    def rank(place: dict) -> int:
        urgent = place["ступень"] == 0 and place["ярус"] <= 0
        if place["ярус"] < 0 or urgent or "внимание владельца" in place["почему"]:
            return -1
        return priority(cards[place["id"]], groups)
    return [cards[place["id"]] for place in sorted((p for p in places if p["id"] in cards), key=rank)]


def launchable(places: list, waits: dict, busy: Occupied, files: TaskFiles, cfg: dict, plan: dict,
               limit: int | None, full: bool) -> list:
    """Строки ответа. `places` — все открытые карточки линии в порядке прибора очереди,
    `plan` — разделы `приоритет` и `пауза` из work-plan.yaml."""
    ordered = ranked(places, files.cards, plan.get("приоритет") or [])
    offers, refusals = select(ordered, waits, busy, files, plan.get("пауза") or [])
    return report(offers, refusals, busy, {p["id"]: p["почему"] for p in places}, cfg,
                  limit or cfg["сразу"], full)
