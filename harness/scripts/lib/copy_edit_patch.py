"""Правки копии в пакете харнеса — строителю патчем, один раз на один и тот же diff.

Раскладка затирает правки копии в файлах харнеса, и починка, сделанная у копии,
не доходила до строителя (sample-11: heartbeat-watch.sh --по-падениям; sample-28:
16 изменённых и 13 новых файлов). Патч уходит той же дверью находки, что и отчёт
обновления (`send`); хэш diff пишется в метку в каталоге журналов обновления,
и повторный прогон с тем же diff молчит.
"""
from __future__ import annotations

import difflib
import hashlib
import subprocess
from pathlib import Path
from typing import Callable

STAMP_NAME = "copy-edit-patch.sent"
FAILED = "патч строителю не ушёл"


def _git(folder: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(folder), *args], capture_output=True, text=True,
                          check=True, stdin=subprocess.DEVNULL).stdout


def copy_edits_diff(folder: Path, base: str) -> str:
    """diff правок копии против `base`: свои коммиты и рабочее дерево отслеживаемых файлов
    плюс новые файлы вне git. Нечитаемое как UTF-8 пропускается: патч — текст."""
    diff = _git(folder, "diff", "--no-color", "--no-ext-diff", base)
    for path in filter(None, _git(folder, "ls-files", "--others", "--exclude-standard", "-z").split("\0")):
        try:
            text = (folder / path).read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        diff += "".join(difflib.unified_diff([], text.splitlines(True), "/dev/null", f"b/{path}"))
    return diff


def patch_text(diff: str, base: str) -> str:
    files = sorted({line[6:] for line in diff.splitlines() if line.startswith("+++ b/")})
    return ("---\nвид: патч\nважность: средняя\n---\n"
            f"# Правки копии в файлах харнеса против {base[:7]}: патч строителю\n\n"
            f"Файлов {len(files)}: {', '.join(files)}.\n\n```diff\n{diff}```\n")


def send_once(folder: Path, base: str, stamp_dir: Path, send: Callable[[str], str]) -> str:
    """Шлёт патч, если diff непуст и его хэша нет в метке. → строка для вывода или пусто.
    `send(текст)` — пусто при успехе, иначе слово об отказе двери."""
    try:
        diff = copy_edits_diff(folder, base)
    except (OSError, subprocess.SubprocessError) as trouble:
        return f"{FAILED}: diff не собран ({trouble})"
    if not diff:
        return ""
    digest = hashlib.sha256(diff.encode("utf-8")).hexdigest()
    stamp = stamp_dir / STAMP_NAME
    if stamp.is_file() and digest in stamp.read_text(encoding="utf-8").split():
        return ""
    trouble = send(patch_text(diff, base))
    if trouble:
        return f"{FAILED}: {trouble}"
    try:
        stamp_dir.mkdir(parents=True, exist_ok=True)
        with open(stamp, "a", encoding="utf-8") as handle:
            handle.write(digest + "\n")
    except OSError as error:
        return f"патч строителю ушёл, метка не записана — следующий прогон пошлёт его снова: {error}"
    return ""
