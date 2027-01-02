"""Путь задачи: какие этапы ей положены, какие пройдены и какая доля пути за ней — одним местом.

Каждый этап судит факт, а не слово карточки: бумагу — гейт (его отметки лежат в снимке доски), код и слияние —
коммиты с меткой задачи, выпуск — срез последнего выпуска, «проверено» — закрытый статус, который ставит приёмка.

Чек-лист карточки к этапам не прибавляется: он говорит, на какую часть работы этап пройден. Код, его проверка,
слияние и выпуск двух шагов из четырёх — половина этих этапов; один и тот же шаг дважды не посчитан.
«Мутации» этапом не идут: их судит приёмка, то есть само «проверено».
"""
from __future__ import annotations

import re
import subprocess
from pathlib import Path
from typing import NamedTuple

NAMES = {"спека": "Описание", "ревью_спеки": "Проверка описания", "план": "План работы", "контракт": "Условия готовности",
         "код": "Код", "ревью_кода": "Проверка кода", "безопасность": "Проверка безопасности",
         "слияние": "Слияние", "выпуск": "Выпуск", "проверено": "Проверено"}
BEFORE_CODE = ("спека", "ревью_спеки", "план", "контракт")
CODE_PAPERS = ("ревью_кода", "безопасность")
CLOSED = frozenset({"done", "принято"})
HANDED_IN = "test"
BRANCHES = 150               # свежие ветки, которые видит путь: веток тысячи, обход всех стоит минуту
BATCH = 400                  # коммитов за снимок: они стоят около двух секунд, а при первом запуске их тысячи и снимок раз в минуту
GIT_TIMEOUT = 20
SEP = "\x1f"
COMMIT = re.compile(r"(?<![0-9a-f])[0-9a-f]{9}(?![0-9a-f])")
# Имя бумаги в ветке → этап. Путь, который назвал гейт, старше: он берётся из снимка доски.
PAPER_NAMES = ((re.compile(r"\.tasks/[^/]+/план\.md"), "план"), (re.compile(r"\.tasks/[^/]+/pretask\.yaml"), "контракт"),
               (re.compile(r"\.tasks/[^/]+/harness-code-review\.md|docs/specs/.*-CODE-REVIEW\.md"), "ревью_кода"),
               (re.compile(r"\.tasks/[^/]+/безопасность\.yaml"), "безопасность"),
               (re.compile(r"docs/specs/.*-REVIEW\.md"), "ревью_спеки"), (re.compile(r"docs/specs/.*\.md"), "спека"))
# Правила и скилы в .md — тоже работа; бумаги, карта задач и память — нет.
NOT_CODE = re.compile(r"\.tasks/|docs/|память/|harness/память/|dev-map\.yaml$|STATE\.md$")


class Work(NamedTuple):
    """Код и бумаги задачи по git. papers — пути бумаг из ещё не слитых веток."""
    merged: int = 0
    shipped: int = 0
    in_branch: int = 0
    branch: str | None = None
    papers: tuple = ()


def is_code(files) -> bool:
    return any(not NOT_CODE.match(name) for name in files)


def board_steps(task: dict) -> list:
    """Отметки гейта из снимка доски. Код уже пишется, а его цена мала — бумаг до кода гейт при сдаче не спросит:
    этапом, которого ждут, они не стоят. Хакатону их спрашивают при любой цене."""
    steps = [{key: step.get(key) for key in ("шаг", "есть", "путь")} for step in task["шаги"]]
    started = any(step["шаг"] == "код" and step["есть"] for step in steps)
    light = task.get("уровень_по_коммитам") not in (None, "крупная") and task.get("уровень_объявлен") != "хакатон"
    return [{**step, "есть": None} if started and light and step["шаг"] in BEFORE_CODE and step["есть"] is False else step for step in steps]


def paper_stage(name: str, steps: list) -> str | None:
    named = next((step["шаг"] for step in steps if step.get("путь") and str(step["путь"]).endswith(f"/{name}")), None)
    return named or next((stage for rule, stage in PAPER_NAMES if rule.fullmatch(name)), None)


def part_done(card: dict, done: int, total: int) -> float:
    """На какую часть работы пройдены этапы кода. Код есть — хотя бы одна часть тронута; сданную задачу судил гейт."""
    return max(done, 1) / total if total and card.get("status") != HANDED_IN else 1.0


def shares_of(card: dict, steps: list, work: Work, part: float, releases: bool) -> tuple:
    """([(этап, доля)] положенных этапов, этапы, пройденные только в ветке)."""
    asked = {step["шаг"]: step["есть"] for step in steps if step.get("есть") is not None}
    drafts = {paper_stage(name, steps) for name in work.papers}
    commits = work.merged + work.in_branch
    without_code = card.get("status") == HANDED_IN and not commits      # ответ, повтор, отчёт: сливать и выпускать нечего
    touched = bool(commits) or without_code
    rows = [(stage, float(asked[stage] or stage in drafts)) for stage in BEFORE_CODE if stage in asked]
    rows.append(("код", part * touched))
    if not without_code:
        rows += [(stage, part * (touched and (asked[stage] or stage in drafts))) for stage in CODE_PAPERS if stage in asked]
        rows.append(("слияние", part * work.merged / commits if commits else 0.0))
        rows += [("выпуск", part * work.shipped / commits if commits else 0.0)] if releases else []
    rows.append(("проверено", 0.0))
    only_branch = {stage for stage in drafts if asked.get(stage) is False} | ({"код"} if commits and not work.merged else set())
    return rows, only_branch


def current_stage(rows: list) -> int:
    """Где задача сейчас: после последнего пройденного целиком — начатый этап, а начатого нет — ближайший."""
    after = max((n for n, (_, share) in enumerate(rows) if share >= 1), default=-1) + 1
    return next((n for n in range(after, len(rows)) if rows[n][1] > 0), after)


def task_path(card: dict, steps: list, work: Work, part: float = 1.0, releases: bool = True) -> dict:
    """Путь задачи: доля, процент, этап «сейчас» и полоска этапов. Закрытая — ровно 1, незакрытая — всегда меньше."""
    closed = card.get("status") in CLOSED
    rows, only_branch = shares_of(card, steps, work, part, releases)
    if closed:
        rows, only_branch = [(stage, 1.0) for stage, _ in rows], set()
    now = len(rows) if closed else current_stage(rows)
    share = sum(value for _, value in rows) / len(rows)

    def state(n: int, value: float) -> str:
        if value >= 1:
            return "пройден"
        return "сейчас" if n == now else "частью" if value > 0 else "пропущен" if n < now else "впереди"

    return {"доля": round(share, 4), "процент": int(100 * share + 1e-9), "сейчас": None if closed else rows[now][0],
            "ветка": work.branch, "этапы": [
                {"ключ": stage, "имя": NAMES[stage], "состояние": state(n, value), "доля": round(value, 3), "в_ветке": stage in only_branch}
                for n, (stage, value) in enumerate(rows)]}


def named_commits(cards: dict) -> dict:
    """{задача: коммиты, названные в сданной карточке}: у старых правок метки задачи нет. В открытой карточке это
    часто чужой коммит, в котором нашли ошибку."""
    return {task: said for task, card in cards.items() if card.get("status") == HANDED_IN
            and (said := set(COMMIT.findall(f"{card.get('summary')} {card.get('checklist')}")))}


# ── факты из git ─────────────────────────────────────────────────────────────────


class GitWork:
    """Коммиты задач в master, в выпуске и в свежих ветках. Просмотренное лежит в kept и второй раз не читается."""

    def __init__(self, project: Path, kept: dict):
        self.project, self.kept = project, kept
        for name, empty in (("вершина", ""), ("код", {}), ("последний", {}), ("ждут", []), ("ветки", {}), ("ветки_все", False), ("не_вышли", []), ("выпуск", []),
                            ("названы", {"до": "", "есть": [], "нет": []}), ("свежие", {})):
            kept.setdefault(name, empty)
        self.facts, self.version = None, 0      # version растёт, когда факты сменились: пока она та же, пути считать незачем
        self.sound, self.drafts, self.named, self.unshipped = False, {}, {}, set(kept["не_вышли"])

    def git(self, *args: str, lines=None) -> list | None:
        """Строки ответа; None — git не ответил: это не «ничего нет»."""
        try:
            done = subprocess.run(["git", "-C", str(self.project), "-c", "core.quotepath=off", *args], capture_output=True, text=True,
                                  errors="replace", timeout=GIT_TIMEOUT, input=None if lines is None else "".join(f"{line}\n" for line in lines))
        except (OSError, subprocess.TimeoutExpired):
            return None
        return done.stdout.splitlines() if done.returncode == 0 else None

    def commits(self, *args: str, lines=None) -> list | None:
        """[отпечаток, время, [задачи], время автора, ветка] коммитов с меткой задачи."""
        got = self.git("log", "--no-merges", f"--format=%H{SEP}%ct{SEP}%(trailers:key=Dev-Map,valueonly,separator=%x2C){SEP}%at{SEP}%S", *args, lines=lines)
        rows = None if got is None else [line.split(SEP) for line in got]
        return rows if rows is None else [[sha, int(at), [task.strip() for task in tasks.split(",")], int(wrote), ref.removeprefix("refs/heads/")]
                                          for sha, at, tasks, wrote, ref in rows if tasks]

    def files(self, shas: list) -> dict | None:
        """{отпечаток: файлы}; удалённый файл работой не считается."""
        got = self.git("diff-tree", "--stdin", "--root", "-r", "--name-only", "--no-renames", "--diff-filter=d", lines=shas) if shas else []
        if got is None:
            return None
        found, current, asked = {sha: [] for sha in shas}, None, set(shas)
        for line in got:
            if line in asked:
                current = line
            else:
                found[current].append(line)
        return found

    def learn_master(self, tip: str, wanted) -> bool:
        kept = self.kept
        if tip != kept["вершина"]:
            fresh = self.commits(f"{kept['вершина']}..{tip}" if kept["вершина"] else tip)
            if fresh is None:
                return False
            kept["ждут"] = [[sha, at, tasks] for sha, at, tasks, *_ in fresh] + kept["ждут"]
            kept["вершина"] = tip
        if not kept["ждут"]:
            return True
        # Задачи плана — первыми: остальная история master досматривается следующими снимками.
        queue = sorted(kept["ждут"], key=lambda row: wanted.isdisjoint(row[2]))
        batch, kept["ждут"] = queue[:BATCH], queue[BATCH:]
        files = self.files([sha for sha, *_ in batch])
        if files is None:
            kept["ждут"] = queue
            return False
        for sha, at, tasks in batch:
            for task in tasks if is_code(files[sha]) else []:
                kept["код"].setdefault(task, []).append(sha[:9])
                kept["последний"][task] = max(at, kept["последний"].get(task, 0))
        return not any(wanted.intersection(tasks) for *_, tasks in kept["ждут"])

    def learn_release(self, cut: str | None, tip: str) -> bool:
        if cut and self.kept["выпуск"] != [cut, tip]:
            later = self.git("rev-list", f"{cut}..{tip}")
            if later is None:
                return False
            self.kept.update({"выпуск": [cut, tip], "не_вышли": [sha[:9] for sha in later]})
            self.unshipped = set(self.kept["не_вышли"])
        return True

    def learn_named(self, said: set, tip: str) -> bool:
        """Какие коммиты, названные в карточках, есть в master. История обходится целиком только ради незнакомых имён."""
        kept = self.kept["названы"]
        new = said - {*kept["есть"], *kept["нет"]}
        if new or kept["нет"] and kept["до"] != tip:
            lines = self.git("rev-list", tip if new else f"{kept['до']}..{tip}")
            if lines is None:
                return False
            found = {sha[:9] for sha in lines} & said
            kept.update({"есть": sorted(found | said & set(kept["есть"])), "нет": sorted(said - found - set(kept["есть"]))})
        kept["до"] = tip
        return True

    def fresh_tips(self) -> dict | None:
        rows = self.git("for-each-ref", "--sort=-committerdate", f"--count={BRANCHES}", "--format=%(refname:lstrip=2) %(objectname)", "refs/heads")
        return rows if rows is None else dict(row.split(" ") for row in rows)

    def learn_branches(self, tips: dict | None) -> bool:
        """Коммиты свежих веток, которых ещё нет в master. tips — {ветка: вершина}; те же вершины второй раз не обходятся."""
        tips = self.fresh_tips() if tips is None else tips
        if tips is None:
            return False
        seen = {**tips, "master": self.kept["вершина"]}
        if seen == self.kept["свежие"] and self.kept["ветки_все"]:
            return True
        names = [f"refs/heads/{name}" for name in tips if name != "master"]
        rows = self.commits("--source", "--stdin", lines=[*names, "--not", "refs/heads/master"]) if names else []
        if rows is None:
            return False
        # Перенос ветки в master меняет отпечаток коммита, но не время автора: по нему узнаётся копия уже слитой правки.
        merged = self.git("log", f"--since={min(row[1] for row in rows)}", "--format=%at", "refs/heads/master") if rows else []
        if merged is None:
            return False
        rows = [row for row in rows if str(row[3]) not in set(merged)]
        known = self.kept["ветки"]
        new = [row[0] for row in rows if row[0] not in known]
        files = self.files(new[:BATCH])
        if files is None:
            return False
        for sha, at, tasks, wrote, ref in rows:
            if sha in files:
                papers = [name for name in files[sha] if any(rule.fullmatch(name) for rule, _ in PAPER_NAMES)]
                known[sha] = [at, tasks, wrote, ref, is_code(files[sha]), papers]
        alive = {row[0] for row in rows}
        self.kept["ветки"] = {sha: row for sha, row in known.items() if sha in alive}
        self.kept.update({"ветки_все": len(new) <= BATCH, "свежие": seen})
        return True

    def gather_drafts(self) -> None:
        """{задача: (коммиты кода, ветка, бумаги)} работы новее слитой: старая копия уже слитой правки работой не считается."""
        found = {}
        for at, tasks, wrote, ref, code, papers in sorted(self.kept["ветки"].values(), key=lambda row: row[0]):
            for task in tasks:
                if at > self.kept["последний"].get(task, 0):
                    row = found.setdefault(task, {"код": set(), "ветка": None, "бумаги": set()})
                    row["код"] |= {wrote} if code else set()        # перенос ветки меняет отпечаток, но не время автора
                    row["ветка"] = ref
                    row["бумаги"] |= set(papers)
        self.drafts = found

    def learn(self, tip: str, cut: str | None, wanted: set, tips: dict | None = None, named: dict | None = None) -> None:
        """Один снимок. tips — вершины свежих веток, если их в этот раз обходили; named — {задача: коммиты, названные в карточке}.
        sound=False — часть фактов ещё не прочитана, и судить о возврате рано."""
        self.named = named or {}
        ready = [self.learn_master(tip, wanted), self.learn_release(cut, tip), self.learn_named(set().union(*self.named.values()), tip),
                 self.learn_branches(tips) if tips is not None or not self.kept["ветки_все"] else True]
        self.sound = all(ready) and self.kept["ветки_все"]
        facts = (self.kept["вершина"], len(self.kept["ждут"]), self.kept["выпуск"], id(self.kept["ветки"]), id(named), self.sound)
        if facts != self.facts:
            self.facts, self.version = facts, self.version + 1
            self.gather_drafts()

    def of(self, task: str) -> Work:
        code = self.kept["код"].get(task) or sorted(self.named.get(task, set()) & set(self.kept["названы"]["есть"]))
        draft = self.drafts.get(task) or {"код": (), "ветка": None, "бумаги": ()}
        shipped = sum(sha not in self.unshipped for sha in code) if self.kept["выпуск"] else 0
        return Work(len(code), shipped, len(draft["код"]), draft["ветка"], tuple(sorted(draft["бумаги"])))
