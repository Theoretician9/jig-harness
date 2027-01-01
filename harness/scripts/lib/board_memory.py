"""Память доски: карточка, чьи входы не сменились, второй раз не судится.

`CardInputs.fingerprint` — отпечаток всего, из чего судьи выводят место карточки: её
запись в карте, коммиты, файлы коммитов, бумаги, журналы. `Memory` держит на диске
«отпечаток → готовая карточка».

Отпечаток повторяет то, что читают судьи, поэтому новый источник у судьи обязан появиться
и здесь. Забытый поймает суточная полная сборка: она судит всё заново и сверяет с памятью.
Отпечатка нет (git молчит, скан не ответил) — карточка судится и не запоминается.
"""
from __future__ import annotations

import collections
import hashlib
import json
import os
import re
import sys
from datetime import datetime, timedelta
from pathlib import Path

import config
import task_history
import paper_versions
from roots import code_root

ROOT = code_root()      # исполнявшийся код зовётся настоящим путём, он в папке версии
SCHEMA = 1
FULL_EVERY = timedelta(hours=24)
SECURITY_PAPER = "безопасность.yaml"
PAPER_COMMIT = re.compile(r"коммит ([0-9a-f]{7,40})$")
# Двери судей, которые меняют ответ; прочее окружение (номер прогона, сессия) — не вход.
DOORS = ("AUTOMATION_LEVEL", "PRODUCT_REPO", "HARNESS_PAPERS_ROOT", "HARNESS_ACTIVE_LINE", "HARNESS_MODE",
         "SECURITY_CHECKLIST", "SECURITY_NPM")
# Ключи harness.conf, которые читают судьи доски. Файл целиком — не вход: его правят по
# многу раз в день ради чужих ключей.
JUDGE_KEYS = ("AUTOMATION_LEVEL", "PRODUCT_REPO", "ACTIVE_LINE", "HARNESS_MODE", "MIGRATIONS_GLOB",
              "PROD_PATHS", "GUARD_PATHS")
APPROVAL_JOURNALS = ("спеки-владельцу.jsonl", "inbox.jsonl", "consent-buttons.jsonl", "consent-requests.jsonl",
                     "согласие.json")
SECRET_LENGTH = 16

_executed: dict[str, str] = {}


def _remember_code(name: str) -> None:
    if name.startswith(f"{ROOT}/") and name not in _executed and Path(name).is_file():
        _executed[name] = content(name)


def _watch(event: str, args: tuple) -> None:
    if event == "exec":
        _remember_code(getattr(args[0], "co_filename", ""))


def watch_code() -> None:
    """Записывать, какой код исполнялся: судьи грузят соседей на ходу, списком их не перечислить.
    Отпечаток снимается при загрузке: сборка идёт минуты, и слияние посреди неё сменит файл,
    а ответы уже дал прежний код."""
    executed_code()
    sys.addaudithook(_watch)


def digest(value) -> str:
    text = json.dumps(value, ensure_ascii=False, default=str)
    return hashlib.sha256(text.encode("utf-8", "surrogateescape")).hexdigest()


def content(path) -> str:
    """sha256 файла; каталог — его список; нет — «нет»."""
    path = Path(path)
    try:
        if path.is_dir():
            return digest(sorted(os.listdir(path)))
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:
        return "нет"


def executed_code() -> dict[str, str]:
    """{файл кода проекта, исполнявшийся в этом процессе: sha256 при загрузке}."""
    for module in list(sys.modules.values()):
        _remember_code(getattr(module, "__file__", None) or "")
    return dict(_executed)


def common_inputs(config_files) -> str:
    """Отпечаток входов, общих всем карточкам: сменился — судятся все."""
    conf = config.из_файла(config.путь_harness_conf())
    secrets = config.конфиг().get("SECRETS_DIR") or ""
    values = set()
    for path in sorted(Path(secrets).iterdir()) if secrets and Path(secrets).is_dir() else ():
        # Фильтр ключей вырезает из текстов доски значения от 16 знаков: они — вход, счётчики рядом — нет.
        try:
            values |= {line.strip() for line in path.read_text(encoding="utf-8", errors="ignore").splitlines()}
        except OSError:
            continue
    return digest([SCHEMA, sys.version, [[str(f), content(f)] for f in config_files],
                   [[door, os.environ.get(door)] for door in DOORS],
                   [[key, conf.get(key)] for key in JUDGE_KEYS],
                   sorted(value for value in values if len(value) >= SECRET_LENGTH)])


class Memory:
    """Готовые карточки прошлых сборок: отпечаток входов → карточка."""

    def __init__(self, place, config_files, now: datetime):
        self.place = Path(place)
        self.config_files = list(config_files)
        self.common = common_inputs(self.config_files)
        kept = paper_versions.read_json(self.place)
        self.code = kept.get("code") or {}
        usable = (kept.get("schema") == SCHEMA and kept.get("common") == self.common
                  and all(content(name) == sha for name, sha in self.code.items()))
        self.before = kept.get("cards") or {} if usable else {}
        # Негодная память — судить всё, но сверять не с чем: срок сверки остаётся прежним,
        # и она пройдёт на первой годной памяти. Памяти не было — срок идёт с этой сборки.
        self.full = not usable or is_due(kept.get("full_at"), now)
        self.full_at = now.isoformat() if usable and self.full else kept.get("full_at") or now.isoformat()
        self.cards: dict[str, dict] = {}
        self.judged: list[tuple] = []
        self.silent: list = []       # запуски этой сборки, которые не ответили

    def sure(self) -> bool:
        """У каждой судимой карточки все чтения ответили: такую доску можно отдавать, пока входы те же."""
        return all(mark is not None for mark, _, _ in self.judged)

    def get(self, mark: str | None) -> dict | None:
        found = None if self.full or mark is None else self.before.get(mark)
        if found is not None:
            self.cards[mark] = found
        return found

    def put(self, mark: str | None, card: dict, snapshot: dict) -> None:
        self.judged.append((mark, card, snapshot))

    def compared(self) -> int:
        """Сколько карточек полной сборки было с чем сверить."""
        return sum(mark in self.before for mark, _, _ in self.judged) if self.full else 0

    def diverged(self) -> list[str]:
        """Карточки, у которых входы те же, а полная сборка судит иначе, чем помнит память."""
        if not self.full:
            return []
        return [snapshot["id"] for mark, _, snapshot in self.judged
                if mark in self.before and self.before[mark] != json.loads(json.dumps(snapshot, ensure_ascii=False))]

    def settle(self, fingerprint_again) -> None:
        """Запомнить судимые карточки. `fingerprint_again(карточка)` — отпечаток по дереву ПОСЛЕ
        сборки: сменился посреди неё — ответ судили по смеси входов, и помнить его нельзя.
        None — дерево за сборку не менялось."""
        for mark, card, snapshot in self.judged:
            if mark is not None and (fingerprint_again is None or fingerprint_again(card) == mark):
                self.cards[mark] = snapshot

    def save(self) -> None:
        if not self.judged and not self.full and self.cards.keys() == self.before.keys():
            return
        if common_inputs(self.config_files) != self.common:
            return
        code = {**self.code, **executed_code()} if self.before else executed_code()
        paper_versions.write_json(self.place, {
            "schema": SCHEMA, "common": self.common, "code": code, "cards": self.cards,
            "full_at": self.full_at})


def is_due(full_at, now: datetime) -> bool:
    try:
        return not timedelta(0) <= now - datetime.fromisoformat(full_at) < FULL_EVERY
    except (TypeError, ValueError):
        return True


def full_due(place, now: datetime) -> bool:
    """Пора ли судить всё заново — вопрос до сборки, по файлу памяти."""
    return is_due(paper_versions.read_json(Path(place)).get("full_at"), now)


def _jsonl(path: Path) -> list[dict]:
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    rows = []
    for line in lines:
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict):
            rows.append(row)
    return rows


class CardInputs:
    """Отпечатки карточек одной сборки; общее (таблицы, журналы, история) читается раз."""

    def __init__(self, judge, answers, repo: Path, log_dir: Path, called: dict):
        self.judge, self.answers = judge, answers
        self.repo, self.log_dir, self.called = Path(repo), Path(log_dir), called
        self.acceptance = judge._sibling("acceptance", "acceptance.py")
        self.security = judge._sibling("check_security", "check-security.py")
        self.checklist = self.security.load_checklist()
        self.partial = judge.spec_approval.уровень() != judge.spec_approval.ПОЛНЫЙ
        self.approvals = self.approval_inputs() if self.partial else ""
        self.seals = collections.defaultdict(list)
        for row in _jsonl(self.log_dir / "artifact-seals.jsonl"):
            self.seals[row.get("file")].append(row)
        self.reviews = collections.defaultdict(list)
        for row in _jsonl(self.log_dir / "skills.jsonl"):
            if row.get("skill") == "security-check":
                self.reviews[row.get("агент")].append(row)
        self.tables: dict[str, dict] = {}
        self.secrets: dict[str, dict] = {}
        self.files: dict[tuple, str] = {}

    def approval_inputs(self) -> str:
        """Слово владельца о спеке ищется во всех входящих и среди соседних карточек карты."""
        inbox = []
        for folder in (self.log_dir / "inbox", self.log_dir / "inbox" / "обработано"):
            for path in sorted(folder.glob("*.txt")):
                info = path.stat()
                inbox.append([str(path), info.st_mtime_ns, info.st_size])
        return digest([inbox, [content(self.log_dir / name) for name in APPROVAL_JOURNALS],
                       content(self.repo / "dev-map.yaml")])

    def fingerprint(self, card: dict) -> str | None:
        task_id = card.get("id") or ""
        history = task_history.commits(self.repo, task_id)
        if history is None or not task_id:
            return None
        parts = [card, history, self.called.get(task_id), self.sources(card),
                 content(self.repo / ".tasks" / task_id / "журнал.md")]
        if card.get("глубина"):
            root, trouble = self.judge.корень_бумаг(card)
            parts.append(trouble)
            for place in dict.fromkeys([str(self.repo), *([str(root)] if root else [])]):
                judged = self.judged_in(card, task_id, place)
                if judged is None:
                    return None
                parts.append(judged)
            if self.partial and card.get("status") == "wip" and card.get("spec"):
                parts += [self.approvals, [self.changed_at(place, card["spec"]) for place in (self.repo, root) if place]]
        return digest(parts)

    @staticmethod
    def changed_at(root, name: str) -> int | None:
        try:
            return (Path(root) / name).stat().st_mtime_ns
        except OSError:
            return None

    def sources(self, card: dict) -> list:
        names = [str(raw)[len("inbox:"):] for raw in [card.get("источник"), *(card.get("также_из") or [])]
                 if str(raw or "").startswith("inbox:")]
        return [content(folder / f"{name}.txt") for name in names
                for folder in (self.log_dir / "inbox" / "обработано", self.log_dir / "inbox")]

    def judged_in(self, card: dict, task_id: str, root: str) -> list | None:
        """Что судьи читают в одном корне; None — корень не ответил."""
        history = task_history.commits(root, task_id)
        secrets = self.secret_rows(root)
        if history is None or secrets is None:
            return None
        names = sorted({name for commit in history for name in commit.files})
        table = self.mutation_rows(root)
        rows = {row for name in names for row in table["by_file"].get(name, ())}
        mechanisms = {name for row in rows for name in table["mechanisms"][row]}
        rows |= {row for name in mechanisms for row in table["by_file"].get(name, ())}
        judged = [name for name in names if name in table["by_file"] or self.is_code(name)]
        papers = self.papers(card, task_id, root)
        outside = self.paper_outside_history(root, task_id)
        if outside:
            # Бумага вне истории судится содержимым механизмов и их доказательств, чьи бы они ни были.
            judged += sorted({name for row in rows for name in table["files"][row]})
        seals = self.seals.get(f".tasks/{task_id}/{SECURITY_PAPER}", [])
        return [history, [self.file(root, name) for name in judged], sorted(rows),
                [[name, table["laid"].get(name)] for name in names if name in table["laid"]],
                [self.file(root, name) for name in papers], outside,
                [secrets.get(name) for name in names if name in secrets],
                sorted(paper_versions.fingerprints(root, f".tasks/{task_id}/{SECURITY_PAPER}").items()),
                seals, [self.reviews.get(agent, []) for agent in sorted({str(s.get("agent")) for s in seals})]]

    def is_code(self, name: str) -> bool:
        excluded = self.security.is_excluded
        return not (excluded(name, self.checklist) or excluded(name, self.checklist, "shared_registries"))

    def file(self, root: str, name: str) -> str:
        """Содержимое, запись в индексе и история файла — всё, от чего зависят blame и diff."""
        key = (root, name)
        if key not in self.files:
            facts = self.answers.file_facts(root, name)
            self.files[key] = digest([name, facts if facts is not None else content(Path(root) / name)])
        return self.files[key]

    def papers(self, card: dict, task_id: str, root: str) -> list[str]:
        """Бумаги задачи: её каталог, спека с соседями, названное полем «бумаги», план главы."""
        named = [f".tasks/{task_id}"]
        if card.get("spec"):
            spec = Path(str(card["spec"]))
            named += [str(spec), *(str(spec.with_name(f"{spec.stem}{tail}{spec.suffix}"))
                                   for tail in ("-REVIEW", "-CODE-REVIEW") if spec.name)]
        named += _strings(card.get("бумаги"))
        chapter = str(card.get("глава") or "").split("/")[0].strip()
        if chapter:
            named.append(f"docs/plans/{chapter}.md")
        found = []
        for name in dict.fromkeys(named):
            if Path(name).is_absolute() or ".." in Path(name).parts:
                continue             # такой путь гейт отвергает, не читая
            place = Path(root) / name
            if place.is_dir():
                found += sorted(str(p.relative_to(root)) for p in place.rglob("*") if not p.is_dir())
            found.append(name)
        return found

    def paper_outside_history(self, root: str, task_id: str) -> str:
        """sha из шапки мутации.log, которого нет в истории HEAD; пусто — есть или бумаги нет."""
        try:
            with open(Path(root) / ".tasks" / task_id / "мутации.log", encoding="utf-8", errors="replace") as handle:
                head = PAPER_COMMIT.match(handle.readline().rstrip("\n"))
        except OSError:
            return ""
        facts = self.answers.root_facts(root)
        if not head or facts is None or head[1] in facts["commits"]:
            return ""
        short = len(head[1]) < 40 and any(sha.startswith(head[1]) for sha in facts["commits"])
        return "" if short else head[1]

    def mutation_rows(self, root: str) -> dict:
        """Записи таблиц мутаций по файлам. Таблицу правит каждая третья задача, поэтому вход
        карточки — её записи, а не файл целиком. Судья читает и дерево, и HEAD."""
        if root in self.tables:
            return self.tables[root]
        table = {"by_file": collections.defaultdict(set), "mechanisms": {}, "files": {},
                 "laid": self.acceptance._laid_blobs(Path(root))}
        for name, field in zip(self.acceptance.ТАБЛИЦЫ_МУТАЦИЙ, ("пробы", "инварианты")):
            tree, head = self.table_texts(root, name)
            in_tree = entries_of(tree, field)
            in_head = in_tree if head == tree else entries_of(head, field)
            for row, (key, entry) in {**in_head, **in_tree}.items():
                # Где запись стоит — тоже вход: коммит меняет HEAD, а строка таблицы та же.
                self.add_row(table, f"{row}:{row in in_tree}:{row in in_head}", key, entry)
        self.tables[root] = table
        return table

    def table_texts(self, root: str, name: str) -> tuple[str, str]:
        try:
            tree = (Path(root) / name).read_text(encoding="utf-8")
        except OSError:
            tree = ""
        head = self.acceptance._git_lines(Path(root), "show", f"HEAD:{name}")
        return "\n".join(tree.splitlines()), "\n".join(head or [])

    def add_row(self, table: dict, row: str, key, entry: dict) -> None:
        named = entry.get("механизм") if key else entry.get("файл")
        mechanisms = [str(name) for name in (named if isinstance(named, list) else [named])]
        files = mechanisms + ([self.acceptance.proof_path(key)] if key else [])
        table["mechanisms"][row], table["files"][row] = mechanisms, files
        for name in files:
            table["by_file"][name].add(row)

    def secret_rows(self, root: str) -> dict[str, list] | None:
        """Находки скана секретов по файлам; None — скан не ответил."""
        if root not in self.secrets:
            place = Path(root)
            try:
                out = self.security.once_per_run(("secrets", root, ()), lambda: self.security.scan_secrets(place, ()))
            except self.security.Unreadable:
                return None
            rows = collections.defaultdict(list)
            for row in out.splitlines():
                if row.startswith("СЕКРЕТ? "):
                    rows[row[len("СЕКРЕТ? "):].partition(":")[0]].append(row)
            self.secrets[root] = dict(rows)
        return self.secrets[root]


def entries_of(text: str, field: str) -> dict[str, tuple]:
    """Записи таблицы мутаций: отпечаток записи → (ключ пробы или None, запись)."""
    import yaml
    entries = (yaml.safe_load(text) or {}).get(field) or {}
    pairs = entries.items() if isinstance(entries, dict) else ((None, entry) for entry in entries)
    return {digest([field, key, entry]): (key, entry) for key, entry in pairs if entry}


def _strings(value) -> list[str]:
    if isinstance(value, dict):
        value = list(value.values())
    if isinstance(value, (list, tuple)):
        return [name for item in value for name in _strings(item)]
    return [str(value)] if value else []
