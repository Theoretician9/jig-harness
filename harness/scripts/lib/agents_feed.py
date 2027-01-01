#!/usr/bin/env python3
"""Лента одного агента для экрана «Агенты»: что поручили, что ответил, что запускал, какие файлы как правил.

Процесс запускает живая карта, когда панель поставила отметку «смотрят», и живёт он, пока отметки свежи; уходя,
убирает свои файлы. Пишет в <состояние панели>/agents/ только закрытое маской (agents_mask.py):

    <номер>.head.json   итог, счёт размышлений, список файлов и коммитов, сколько порций
    <номер>.<n>.json    порция ленты; последняя готовится первой — с неё начинают читать
    <номер>.f<n>.json   правки одного файла: было и стало
    <номер>.c<n>.json   один коммит: что изменил
"""
from __future__ import annotations

import json
import os
import re
import signal
import subprocess
import sys
import time
from pathlib import Path

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent))
import agents_index
import agents_mask
import append_reader
import config
import living_helpers

PORTION = 40
OUTPUT_MAX, SPEECH_MAX, COMMAND_MAX = 4_000, 20_000, 4_000
EDIT_LINES, EDIT_CHARS, COMMIT_CHARS = 400, 40_000, 60_000
FILE_EDITS = 60
COMMITS_MAX = 30
TOGETHER = 3                # смотрят разом; остальные ждут очереди
STEP_S = 1.0                # столько подряд работаем на одного: соседний зритель не ждёт
PAUSE_S = 0.3
GIT_EVERY_S = 60
GIT_TIMEOUT_S = 20
EDITS = {"Edit", "MultiEdit", "Write", "NotebookEdit"}
READS = {"Read": "file_path", "Grep": "pattern", "Glob": "pattern", "LS": "path"}
COMMITTED = re.compile(r"^\[([^\]\n]{1,120}?) (?:\([^)\n]*\) )?([0-9a-f]{7,40})\] (.+)$", re.M)
# В фон команда уходит и сама, не уложившись в срок: слова тогда другие. Monitor называет свой номер по-своему.
IN_BACKGROUND = re.compile(r"\bbackground(?:ed)?\b[^\n]{0,30}?\bID: (\w+)|^Monitor started \(task (\w+)")
SERVICE_TEXT = re.compile(r"<system-reminder>.*?</system-reminder>", re.S)


def result_text(content) -> str:
    """Вывод инструмента словами: картинка и прочее не-текст названы, а не показаны."""
    if isinstance(content, str):
        return content
    parts = content if isinstance(content, list) else []
    return "\n".join(str(part.get("text") or "") if part.get("type") == "text" else f"({part.get('type') or 'не текст'})"
                     for part in parts if isinstance(part, dict))


def hunk_lines(hunks) -> list:
    """Строки правки с номерами: [[номер, строка]]; знак правки — первый знак строки."""
    lines = []
    for hunk in hunks if isinstance(hunks, list) else ():
        old, new = hunk.get("oldStart") or 0, hunk.get("newStart") or 0
        for line in hunk.get("lines") or ():
            sign = line[:1]
            lines.append([old if sign == "-" else new, line])
            old, new = old + (sign != "+"), new + (sign != "-")
    return lines


class Feed:
    def __init__(self, record: dict, path: Path, panel: Path, mask, repo: str):
        self.record, self.path, self.panel, self.mask, self.repo = record, path, panel, mask, repo
        self.given = mask
        self.begin()

    def begin(self) -> None:
        self.mark, self.events, self.by_call = None, [], {}
        self.dirty, self.files, self.dirty_files = set(), {}, set()
        self.thoughts = {"всего": 0, "с_текстом": 0, "знаков": 0}
        self.said, self.commits, self.shown_commits, self.git_at = [], {}, [], 0.0
        self.secret_tasks, self.read_commits = set(), {}
        self.heard, self.mask = set(), self.given
        self.branch, self.commits_ready, self.stale_head, self.git_work = None, False, True, None

    # ── разбор ──

    def read(self) -> None:
        try:
            got = append_reader.appended(self.path, self.mark)
        except OSError:
            return
        if got.restarted and self.mark:
            self.begin()
        self.mark = got.mark
        for line in got.lines:
            if b'"type":"assistant"' in line or b'"type":"user"' in line:
                try:
                    self.take(json.loads(line))
                except (ValueError, AttributeError, TypeError):
                    continue

    def take(self, row: dict) -> None:
        kind, message = row.get("type"), row.get("message")
        if kind not in ("assistant", "user") or row.get("isMeta") or not isinstance(message, dict):
            return
        when, content = row.get("timestamp"), message.get("content")
        blocks = [{"type": "text", "text": content}] if isinstance(content, str) else [part for part in content or () if isinstance(part, dict)]
        for block in blocks:
            name = block.get("type")
            if name == "text":
                self.take_text(kind, when, block.get("text") or "", row)
            elif name == "thinking":
                self.take_thought(when, block.get("thinking") or "")
            elif name == "tool_use":
                self.take_call(when, block, row.get("cwd") or "")
            elif name == "tool_result":
                self.take_result(block, row.get("toolUseResult"))

    def add(self, event: dict) -> dict:
        event["n"] = len(self.events)
        self.events.append(event)
        self.touch(event)
        return event

    def touch(self, event: dict) -> None:
        event["готово"] = None
        self.dirty.add(event["n"] // PORTION)
        self.stale_head = True

    def take_text(self, kind: str, when, text: str, row: dict) -> None:
        text = SERVICE_TEXT.sub("", text).strip()
        if not text:
            return
        if kind == "assistant":
            self.said.append((when, text))
            self.add({"вид": "ответ", "в": when, "сырое": text})
            return
        origin = row.get("origin") if isinstance(row.get("origin"), dict) else {}
        first = not self.events and self.record["вид"] == "помощник"
        self.add({"вид": "задание" if first else "извещение" if origin.get("kind") == "task-notification" else "слово", "в": when, "сырое": text})

    def take_thought(self, when, text: str) -> None:
        self.thoughts["всего"] += 1
        self.stale_head = True
        if text.strip():
            self.thoughts["с_текстом"] += 1
            self.thoughts["знаков"] += len(text)
            self.add({"вид": "мысль", "в": when, "сырое": text})

    def take_call(self, when, block: dict, place: str) -> None:
        tool, asked = str(block.get("name") or ""), block.get("input") if isinstance(block.get("input"), dict) else {}
        kind = "команда" if tool == "Bash" else "правка" if tool in EDITS else "чтение" if tool in READS else "помощник" if tool in ("Agent", "Task") else "инструмент"
        event = {"вид": kind, "в": when, "инструмент": tool, "вопрос": asked, "место": place, "вывод": None, "отказ": False}
        self.by_call[block.get("id")] = self.add(event)

    def take_result(self, block: dict, details) -> None:
        event = self.by_call.pop(block.get("tool_use_id"), None)
        if event is None:
            return
        details = details if isinstance(details, dict) else {}
        event["вывод"], event["отказ"] = result_text(block.get("content")), bool(block.get("is_error"))
        self.touch(event)
        task = IN_BACKGROUND.search(event["вывод"])
        if self.is_secret(event):
            if task:
                self.secret_tasks.add(task[1] or task[2])
            if new := agents_mask.heard(event["вывод"]) - self.heard:
                self.heard |= new
                self.mask = self.given.learned(self.heard)
        shell, made = details.get("bashEditDiff"), COMMITTED.findall(str(details.get("stdout") or ""))
        if not (shell or made or event["вид"] == "правка") or self.is_secret(event):
            return
        for place, name, text in made:
            self.commits.pop(text, None)            # исправленный коммит несёт ту же тему: нужен последний
            self.commits[text] = {"хеш": name, "ветка": place}
            self.git_at = 0.0
        if event["вид"] == "правка" and not event["отказ"]:
            self.edit(event, event["вопрос"], details)
        for changed in (shell.get("files") or ()) if isinstance(shell, dict) else ():
            if not agents_mask.secret_work("Edit", {"file_path": changed.get("filePath")}):
                self.keep_edit(event, changed.get("filePath"), hunk_lines(changed.get("hunks")), "команда")

    def is_secret(self, event: dict) -> bool:
        """Суд команды дорог, а их в журнале смены тысячи: судится то, что показывается, когда до него дошла очередь.
        Вывод фоновой команды дочитывают по её номеру, и пути к секрету там уже нет."""
        if "секрет" not in event:
            event["секрет"] = agents_mask.secret_work(event["инструмент"], event["вопрос"], event["место"]) or self.is_about_secret(event["вопрос"].values())
        return event["секрет"]

    def is_about_secret(self, words) -> bool:
        return any(task in str(word) for word in words for task in self.secret_tasks)

    def edit(self, event: dict, asked: dict, details: dict) -> None:
        path = asked.get("file_path") or asked.get("notebook_path")
        lines, how = hunk_lines(details.get("structuredPatch")), "правка"
        if not lines and asked.get("content") is not None:
            lines, how = [[number, f"+{line}"] for number, line in enumerate(str(asked["content"]).split("\n"), 1)], "новый файл"
        elif not lines:
            pairs = asked.get("edits") if isinstance(asked.get("edits"), list) else [asked]
            for pair in pairs:
                lines += [[None, f"-{line}"] for line in str(pair.get("old_string") or "").split("\n")]
                lines += [[None, f"+{line}"] for line in str(pair.get("new_string") or pair.get("new_source") or "").split("\n")]
        self.keep_edit(event, path, lines, how)

    def keep_edit(self, event: dict, path, lines: list, how: str) -> None:
        if not path or not lines:
            return
        signs = [line[:1] for _, line in lines]
        plus, minus = signs.count("+"), signs.count("-")
        event["строк"] = [(event.get("строк") or [0, 0])[0] + plus, (event.get("строк") or [0, 0])[1] + minus]
        known = self.files.setdefault(str(path), {"номер": len(self.files), "плюс": 0, "минус": 0, "правки": []})
        known["плюс"] += plus
        known["минус"] += minus
        known["правки"].append({"в": event["в"], "как": how, "событие": event["n"], "сырое": lines})
        self.dirty_files.add(str(path))
        self.stale_head = True

    # ── под маской ──

    def shown(self, event: dict) -> dict:
        if event["готово"] is None:
            event["готово"] = self.build(event)
        return event["готово"]

    def build(self, event: dict) -> dict:
        base = {"n": event["n"], "вид": event["вид"], "в": event["в"]}
        if event["вид"] in ("извещение", "слово") and self.is_about_secret([event["сырое"]]):
            return {**base, "текст": "Извещение о работе с секретом", "вырезано": 0}
        if "сырое" in event:
            text, gone = self.mask.cut(event["сырое"], SPEECH_MAX)
            return {**base, "текст": text, "вырезано": gone}
        base.update({"инструмент": self.mask.text(event["инструмент"])[:80], "отказ": event["отказ"], "идёт": event["вывод"] is None})
        if self.is_secret(event):
            return {**base, "скрыто": "секрет", "текст": "Работа с секретом", "вывод": None}
        known = event["инструмент"] in agents_mask.OWN_TOOLS
        base.update(self.question(event) if known else {"текст": "Подключённая служба"})
        if not known:
            return {**base, "скрыто": "служба", "вывод": None}
        if event["вид"] in ("чтение", "правка") and not event["отказ"]:
            return {**base, "вывод": None}          # содержимое файла: у чтения не нужно, у правки — на вкладке «Файлы»
        output, gone = self.mask.cut(SERVICE_TEXT.sub("", event["вывод"] or ""), OUTPUT_MAX)
        return {**base, "вывод": output, "вырезано": gone}

    def question(self, event: dict) -> dict:
        asked, kind = event["вопрос"], event["вид"]
        if kind == "команда":
            command, gone = self.mask.cut(asked.get("command") or "", COMMAND_MAX)
            return {"текст": self.mask.text(asked.get("description") or "")[:300], "команда": command, "команда_вырезано": gone}
        if kind == "правка":
            return {"текст": self.mask.path(asked.get("file_path") or asked.get("notebook_path") or ""), "строк": event.get("строк")}
        if kind == "чтение":
            value = asked.get(READS[event["инструмент"]]) or ""
            return {"текст": self.mask.path(value) if event["инструмент"] in ("Read", "LS") else self.mask.text(value)[:300]}
        if kind == "помощник":
            return {"текст": self.mask.text(asked.get("description") or "")[:300], "команда": self.mask.cut(asked.get("prompt") or "", COMMAND_MAX)[0]}
        said = asked.get("message") or asked.get("summary") or asked.get("command") or asked.get("skill") or asked.get("query") or ""
        return {"текст": self.mask.cut(said, COMMAND_MAX)[0]}

    def edit_lines(self, lines: list, limit: int) -> tuple[list, int, str]:
        """Правка закрывается целым куском: частный ключ и пароль на соседней строке построчно не узнать.
        Маска меняет число строк, только когда вырезала многострочное, — тогда номера не ставятся."""
        kept = lines[:EDIT_LINES]
        text = "\n".join(line for _, line in kept)
        if len(text) > limit:
            kept = kept[:max(1, text[:limit].count("\n"))]
            text = agents_mask.head("\n".join(line for _, line in kept), limit)
        text, note = self.mask.edit(text)
        masked = text.split("\n")
        numbers = [number for number, _ in kept] if len(masked) == len(kept) else [None] * len(masked)
        return [[number, line] for number, line in zip(numbers, masked)], len(lines) - len(kept), note

    # ── запись ──

    def put(self, name: str, value: dict) -> None:
        agents_index.save(self.panel / f"{self.record['id']}.{name}.json", {"v": 1, **value}, 0o640)

    def step(self) -> bool:
        """Дочитать и записать готовое; True — осталась работа. Сперва конец ленты, он на экране."""
        until = time.monotonic() + STEP_S
        self.read()
        if self.stale_head:
            self.write_head()
        while self.dirty and time.monotonic() < until:
            number = max(self.dirty)
            self.dirty.discard(number)
            self.put(str(number), {"события": [self.shown(event) for event in self.events[number * PORTION:(number + 1) * PORTION]]})
        while not self.dirty and self.dirty_files and time.monotonic() < until:
            self.write_file(self.dirty_files.pop())
        if not self.dirty and not self.dirty_files and self.git_work is None and time.monotonic() - self.git_at > GIT_EVERY_S:
            self.git_at, self.git_work = time.monotonic(), self.look_at_git()
        # По коммиту за раз: у смены их десятки, и сосед ждал бы свою ленту.
        while self.git_work is not None and time.monotonic() < until:
            self.git_work = self.git_work if next(self.git_work, None) else None
        return bool(self.dirty or self.dirty_files or self.git_work)

    def write_head(self) -> None:
        when, text = self.said[-1] if self.said else (None, "")
        final, gone = self.mask.cut(text, SPEECH_MAX)
        files = [{"n": row["номер"], "имя": self.mask.path(path), "плюс": row["плюс"], "минус": row["минус"], "правок": len(row["правки"]),
                  "в": row["правки"][-1]["в"]} for path, row in self.files.items()]
        self.put("head", {"событий": len(self.events), "порций": (len(self.events) + PORTION - 1) // PORTION, "размышления": self.thoughts,
                          "итог": {"в": when, "текст": final, "вырезано": gone} if text else None, "файлы": files,
                          "ветка": self.branch, "коммиты": self.shown_commits, "коммиты_готовы": self.commits_ready})
        self.stale_head = False

    def write_file(self, path: str) -> None:
        row, edits = self.files[path], []
        for edit in row["правки"][-FILE_EDITS:]:
            if "готово" not in edit:
                lines, more, note = self.edit_lines(edit["сырое"], EDIT_CHARS)
                edit["готово"] = {"в": edit["в"], "как": " · ".join(filter(None, (edit["как"], note))), "строки": lines, "ещё": more}
            edits.append(edit["готово"])
        self.put(f"f{row['номер']}", {"имя": self.mask.path(path), "правки": edits, "раньше": len(row["правки"]) - len(edits)})

    # ── ветка и коммиты ──

    def git(self, *arguments: str) -> str | None:
        try:
            done = subprocess.run(["git", "--no-optional-locks", "-c", "core.quotepath=false", "-C", self.repo, *arguments], capture_output=True,
                                  timeout=GIT_TIMEOUT_S, stdin=subprocess.DEVNULL, check=False)
        except (OSError, subprocess.TimeoutExpired):
            return None
        return done.stdout.decode("utf-8", "replace") if done.returncode == 0 else None

    def look_at_git(self):
        """Коммиты агента — те, о которых сказал вывод git в его журнале; ветка — где лёг последний из них, а без
        коммитов — где он работал: помощник, начавший в общем дереве, пишет свои ветки только в выводе git."""
        own = agents_index.find(self.record["id"]) or self.record
        places = [*own["ветки"], *(row["ветка"] for row in self.commits.values() if " " not in row["ветка"] and row["ветка"] not in agents_index.MASTER)]
        name = places[-1] if places else None
        tip = (self.git("rev-parse", "--verify", "--quiet", f"refs/heads/{name}") or "").strip() if name else ""
        main = (self.git("rev-parse", "--verify", "--quiet", "refs/heads/master") or self.git("rev-parse", "--verify", "--quiet", "refs/heads/main") or "").strip()
        made = {text: row["хеш"] for text, row in self.commits.items()}
        if tip and main:
            for line in reversed((self.git("log", "--no-merges", f"-{COMMITS_MAX}", "--format=%H%x09%s", tip, "--not", main) or "").splitlines()):
                ident, _, text = line.partition("\t")
                made[text] = ident
        found = []
        for text, ident in list(made.items())[-COMMITS_MAX:]:
            # Коммит не меняется: пока смотрят, git спрашивают раз в минуту, и второй раз читать его незачем.
            if ident not in self.read_commits:
                self.read_commits[ident] = self.commit(text, ident)
                yield True
            if self.read_commits[ident]:
                found.append((text, *self.read_commits[ident]))
        hashes, subjects = self.landed(main, [stamp for _, _, stamp, _, _ in found])
        shown = []
        for number, (text, full, _, row, patch) in enumerate(found):
            self.put(f"c{number}", {"хеш": row["хеш"], **patch})
            shown.append({**row, "n": number, "в_основной": full in hashes or text in subjects})
        self.shown_commits, self.commits_ready = shown, True
        self.branch = None if not name else {"имя": self.mask.text(name), "вершина": tip[:9] or None, "слита": self.merged(tip, main, shown)}
        self.write_head()

    def commit(self, text: str, ident: str) -> tuple | None:
        """(полный номер, когда написан, показываемая строка, правка)."""
        raw = self.git("show", "--no-color", "--no-ext-diff", "--no-textconv", "--format=%h%x09%ct%x09%H%x09%at", "--numstat", "-p", ident)
        if raw is None:
            return None
        head, _, rest = raw.partition("\n")
        name, stamp, full, written = head.split("\t")
        numbers, mark, patch = rest.partition("\ndiff --git ")
        rows = [line.split("\t", 2) for line in numbers.strip().splitlines() if line.count("\t") >= 2]
        shown, gone = self.patch(mark.lstrip("\n") + patch)
        return full, int(written), {
                "хеш": name, "тема": self.mask.text(text)[:200], "в": int(stamp),
                "плюс": sum(int(plus) for plus, _, _ in rows if plus.isdecimal()), "минус": sum(int(minus) for _, minus, _ in rows if minus.isdecimal()),
                "файлов": len(rows)}, {"текст": shown, "ещё": gone}

    def patch(self, text: str) -> tuple[str, int]:
        """Правка коммита без файлов секретов: их в хранилище быть не должно, но судить об этом не здесь."""
        parts = re.split(r"(?m)^(?=diff --git )", text)
        kept = [part if not agents_mask.secret_work("Edit", {"file_path": part.partition("\n")[0]}) else agents_mask.SECRET_FILE + "\n" for part in parts]
        whole = "".join(kept)
        head = whole if len(whole) <= COMMIT_CHARS else whole[:COMMIT_CHARS].rsplit("\n", 1)[0]
        shown, note = self.mask.edit(head)
        return f"{note}\n{shown}" if note else shown, whole.count("\n") - head.count("\n")

    def landed(self, main: str, written: list) -> tuple[set, set]:
        """Номера и темы основной ветки с дня первого из коммитов: коммит лёг туда сам или пересобранный очередью слияния —
        под новым номером с той же темой."""
        if not main or not written:
            return set(), set()
        rows = [line.partition("\t") for line in (self.git("log", main, f"--since={min(written) - 86400}", "--format=%H%x09%s") or "").splitlines()]
        return {ident for ident, _, _ in rows}, {subject for _, _, subject in rows}

    def merged(self, tip: str, main: str, shown: list) -> str:
        """Словами. Нет ветки — судим по коммитам: ветку убирают после слияния."""
        if shown:
            inside = sum(row["в_основной"] for row in shown)
            return "да" if inside == len(shown) else "нет" if not inside else "частью"
        if not tip:
            return "ветки нет"
        return "своих коммитов нет" if self.git("merge-base", "--is-ancestor", tip, main) is not None else "нет"

    def remove(self) -> None:
        forget(self.panel, self.record["id"])


def forget(panel: Path, key: str) -> None:
    for entry in list(os.scandir(panel)):
        if entry.name.startswith(f"{key}.") and not entry.name.endswith(agents_index.WANT):
            os.unlink(entry.path)


def serve(panel: Path, transcripts: Path, mask, repo: str, until: float | None = None) -> None:
    """Пока кто-то смотрит. until — предел для пробы."""
    feeds, unknown, idle_from = {}, set(), time.time()
    try:
        while time.time() - idle_from < agents_index.WATCHED_S and (until is None or time.time() < until):
            asked = [key for key in agents_index.wanted(panel, time.time()) if key not in unknown]
            # Начатых не бросаем: отметки обновляются вразнобой, и четвёртый зритель заставлял бы читать журналы заново без конца.
            wanted = sorted(asked, key=lambda key: key not in feeds)[:TOGETHER]
            for key in feeds.keys() - set(wanted):
                feeds.pop(key).remove()
            for key in wanted:
                record = None if key in feeds else agents_index.find(key)
                if record:
                    forget(panel, key)
                    feeds[key] = Feed(record, transcripts / record["файл"], panel, mask, repo)
                elif key not in feeds:
                    unknown.add(key)
            idle_from = time.time() if wanted or agents_index.is_open(panel, time.time()) else idle_from
            # Открытый только что — первым: у остальных на экране уже что-то есть.
            busy = [feed.step() for feed in sorted(feeds.values(), key=lambda feed: feed.mark is not None)]
            if not any(busy):
                time.sleep(PAUSE_S)
    finally:
        for feed in feeds.values():
            feed.remove()


def main() -> int:
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))       # остановка снаружи тоже убирает файлы ленты
    held = agents_index.lock("feed.lock")
    transcripts, panel = living_helpers.stall_judge().project_transcripts(), agents_index.panel_dir()
    if held is None or transcripts is None:
        return 0
    try:
        mask = agents_mask.Mask(agents_mask.known_values())
    except Exception as error:  # noqa: BLE001 — без хранилища секретов показывать нельзя ничего, и человек должен узнать почему
        agents_index.save(panel / "trouble.json", {"v": 1, "беда": "Хранилище секретов не прочитано, поэтому ленты закрыты", "вид": type(error).__name__}, 0o640)
        return 1
    (panel / "trouble.json").unlink(missing_ok=True)
    serve(panel, transcripts, mask, str(config.конфиг().get("PROJECT_DIR") or ""))
    return 0


if __name__ == "__main__":
    sys.exit(main())
