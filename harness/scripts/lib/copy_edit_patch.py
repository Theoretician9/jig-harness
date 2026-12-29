"""Правки копии в пакете харнеса — строителю патчем, один раз на один и тот же diff.

Раскладка затирает правки копии в файлах харнеса, и починка, сделанная у копии,
не доходила до строителя (sample-11: heartbeat-watch.sh --по-падениям; sample-29:
16 изменённых и 13 новых файлов). Патч уходит той же дверью находки, что и отчёт
обновления (`send`). Запись сети ограничена, поэтому большой патч идёт частями по файлам:
блоки diff всех частей подряд — целый патч. Каждая ушедшая часть пишется в метку в каталоге
журналов обновления с хэшем целого патча: повторный прогон шлёт только неушедшее, а новая правка —
новый патч, и он идёт весь. Частей сверх потолка не шлём: остаток назван, целый патч лежит в архиве.
"""
from __future__ import annotations

import difflib
import hashlib
import re
import subprocess
from pathlib import Path
from typing import Callable

STAMP_NAME = "copy-edit-patch.sent"
FAILED = "патч строителю не ушёл"
# Место в записи под шапку части; имена её файлов считаются отдельно.
HEAD_BYTES = 900
ARCHIVE_DIR = "патчи-копии"


def _git(folder: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(folder), *args], capture_output=True, text=True,
                          check=True, stdin=subprocess.DEVNULL).stdout


def copy_edits_diff(folder: Path, base: str) -> list:
    """[(путь, diff файла)] правок копии против `base`: свои коммиты и рабочее дерево отслеживаемых
    файлов плюс новые файлы вне git. Нечитаемое как UTF-8 пропускается: патч — текст."""
    tracked = _git(folder, "diff", "--no-color", "--no-ext-diff", base)
    # Строка тела diff начинается с пробела, «+», «-», «@» или «\\», поэтому «diff --git» — всегда шапка файла.
    files = [(text.split("\n", 1)[0].rsplit(" b/", 1)[-1], text)
             for text in re.split(r"^(?=diff --git )", tracked, flags=re.M) if text]
    for path in filter(None, _git(folder, "ls-files", "--others", "--exclude-standard", "-z").split("\0")):
        try:
            text = (folder / path).read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        files.append((path, "".join(difflib.unified_diff([], text.splitlines(True), "/dev/null", f"b/{path}"))))
    return files


def shown_weigher(files: list, clean: Callable[[str], str]) -> Callable[[str], int]:
    """Вес текста в записи, байты: дверь заменяет следы установки именами, и строка бывает длиннее исходной.
    Чистка — отдельный процесс, поэтому зовётся один раз на весь патч, а вес берётся по строкам."""
    lines = [line for path, text in files for line in (path, *text.split("\n"))]
    weights = {"": 0} | {line: max(len(line.encode("utf-8")), len(shown.encode("utf-8")))
                         for line, shown in zip(lines, clean("\n".join(lines)).split("\n"))}
    return lambda text: sum(weights[line] for line in text.split("\n")) + text.count("\n")


def _chunks(text: str, room: int, weigh: Callable[[str], int]) -> list:
    """diff одного файла кусками по целым строкам, каждый не тяжелее room."""
    chunks, size = [""], 0
    for line in re.findall(r"[^\n]*\n|[^\n]+", text):
        weight = weigh(line)
        if chunks[-1] and size + weight > room:
            chunks.append("")
            size = 0
        chunks[-1] += line
        size += weight
    return chunks


def split_parts(files: list, limit: int, weigh: Callable[[str], int]) -> list:
    """Части патча: [(пути, diff)], каждая с шапкой влезает в запись. Файл делится, только если не влезает один."""
    parts, size = [], 0
    for path, text in files:
        room = limit - HEAD_BYTES - weigh(path)
        for chunk in _chunks(text, room, weigh):
            weight = weigh(chunk) + weigh(path) + len(", ")
            if not parts or size + weight > limit - HEAD_BYTES:
                parts.append(([], ""))
                size = 0
            paths, diff = parts[-1]
            parts[-1] = ([*paths, path], diff + chunk)
            size += weight
    return parts


def patch_text(paths: list, diff: str, base: str, number: int, total: int, rest: str = "") -> str:
    part = f", часть {number} из {total}" if total > 1 else ""
    join = "Целый патч — блоки diff всех частей подряд.\n\n" if total > 1 else ""
    join = f"{rest}\n\n" if rest else join
    return ("---\nвид: патч\nважность: средняя\n---\n"
            f"# Правки копии в файлах харнеса против {base[:7]}: патч строителю{part}\n\n"
            f"Файлов {len(paths)}: {', '.join(paths)}.\n\n{join}```diff\n{diff}```\n")


def unsent_words(parts: list, max_parts: int, archive: Path) -> str:
    """Что останется у копии сверх потолка частей, или пусто."""
    left = {path for paths, _ in parts[max_parts:] for path in paths}
    if not left:
        return ""
    return (f"Патч велик: уходят первые {max_parts} частей из {len(parts)}, не целиком файлов {len(left)}; "
            f"весь патч — у копии, {archive.parent.name}/{archive.name}.")


def send_once(folder: Path, base: str, stamp_dir: Path, send: Callable[[str, str], str], limit: int,
              clean: Callable[[str], str], max_parts: int) -> str:
    """Шлёт части патча, которых нет в метке. → строка для вывода или пусто.
    `send(текст, часть)` — пусто при успехе, иначе слово об отказе двери; часть — «2-of-5-<хэш
    патча>», у целого пусто: по хэшу приёмник сводит части в одну карточку (evolution-net.py, card_key).
    `clean(текст)` — текст таким, каким он ляжет в запись, `limit` — её потолок, `max_parts` — потолок частей."""
    try:
        files = copy_edits_diff(folder, base)
        parts = split_parts(files, limit, shown_weigher(files, clean))
        whole = "".join(diff for _, diff in parts)
        digest = hashlib.sha256(whole.encode("utf-8")).hexdigest()
        archive = stamp_dir / ARCHIVE_DIR / f"copy-edits-{digest[:8]}.diff"
        rest = unsent_words(parts, max_parts, archive)
        if rest:
            archive.parent.mkdir(parents=True, exist_ok=True)
            archive.write_text(whole, encoding="utf-8")
    except (OSError, subprocess.SubprocessError) as trouble:
        return f"{FAILED}: diff не собран ({trouble})"
    stamp = stamp_dir / STAMP_NAME
    sent = stamp.read_text(encoding="utf-8").split() if stamp.is_file() else []
    said = ""
    for number, (paths, diff) in enumerate(parts[:max_parts], 1):
        label = f"{number}-of-{len(parts)}-{digest[:8]}" if len(parts) > 1 else ""
        mark = f"{digest}-{number}-of-{len(parts)}" if label else digest
        if mark in sent:
            continue
        trouble = send(patch_text(paths, diff, base, number, len(parts), rest), label)
        if trouble:
            return f"{FAILED}{f' (часть {number} из {len(parts)})' if label else ''}: {trouble}"
        said = rest
        try:
            stamp_dir.mkdir(parents=True, exist_ok=True)
            with open(stamp, "a", encoding="utf-8") as handle:
                handle.write(mark + "\n")
        except OSError as error:
            return f"патч строителю ушёл, метка не записана — следующий прогон пошлёт его снова: {error}"
    return said
