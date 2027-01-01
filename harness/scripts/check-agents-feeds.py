#!/usr/bin/env python3
"""Сверка экрана «Агенты» на настоящих журналах: секреты не вышли, код не искажён. Печатает только счёт.

Ленты собираются той же Feed, что и для панели, во временный каталог, и каждая стирается сразу после суда. Ищутся
точные значения хранилища и имена его файлов. Правка сверяется с файлом в git: вне пометок «[скрыто: …]» и
укороченных путей проекта показанное обязано совпасть с ним знак в знак.

Запуск: python3 scripts/check-agents-feeds.py [--лент 120] [--правок 20] [--зерно 1]
Код: 0 — чисто, 1 — секрет вышел или правка искажена, 2 — сверять нечего.
"""
from __future__ import annotations

import collections
import json
import os
import random
import re
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "lib"))
import agents_feed  # noqa: E402
import agents_mask  # noqa: E402
import config  # noqa: E402
import living_helpers  # noqa: E402

LARGEST_SHARE = 3           # треть лент — самые большие журналы: там больше всего чужого вывода
FEED_LIMIT_S = 1800         # на занятой машине сотни вызовов git у смены идут минутами
VERSIONS = 60
SHOWN_SIGN = re.compile(r"\[скрыто: ([^\]\n]+)\]")


def words(value) -> str:
    """Весь текст готового файла экрана без записи JSON: экранированное иначе не нашлось бы."""
    if isinstance(value, dict):
        return "\n".join(map(words, value.values()))
    if isinstance(value, list):
        return "\n".join(map(words, value))
    return value if isinstance(value, str) else ""


def same(shown: str, real: str) -> bool:
    """Показанное — это настоящее, где на местах пометок стоит что угодно."""
    pieces = SHOWN_SIGN.split(shown)[::2]
    if len(pieces) == 1:
        return shown == real
    if not real.startswith(pieces[0]) or not real[len(pieces[0]):].endswith(pieces[-1]):
        return False
    at, end = len(pieces[0]), len(real) - len(pieces[-1])
    for piece in pieces[1:-1]:
        found = real.find(piece, at, end)
        if found < 0:
            return False
        at = found + len(piece)
    return True


def in_git(feed, name: str, lines: list) -> bool:
    """Есть ли в истории файла версия, где стоят все новые и прежние строки правки."""
    wanted = {line[1:] for line in lines if line[:1] in "+ "}
    return any(wanted <= set((feed.git("show", f"{version}:{name}") or "").split("\n"))
               for version in (feed.git("log", "--all", f"-{VERSIONS}", "--format=%H", "--", name) or "").split())


def journals(folder: Path, count: int, seed: int) -> list:
    found = sorted(folder.rglob("*.jsonl"), key=lambda path: -path.stat().st_size)
    largest = found[:count // LARGEST_SHARE]
    rest = found[len(largest):]
    return largest + random.Random(seed).sample(rest, min(len(rest), count - len(largest)))


def main() -> int:
    options = dict(zip(sys.argv[1::2], sys.argv[2::2]))
    count, edits_wanted, seed = (int(options.get(name, usual)) for name, usual in (("--лент", 120), ("--правок", 20), ("--зерно", 1)))
    folder = living_helpers.stall_judge().project_transcripts()
    if folder is None:
        print("журналов проекта нет")
        return 2
    values, names = agents_mask.known_values(), agents_mask.secret_names()
    vault, repo = str(config.конфиг().get("SECRETS_DIR") or ""), str(config.конфиг().get("PROJECT_DIR") or "")
    others = {name for name in map(os.path.basename, agents_mask._places_now()) if len(name) >= agents_mask.KNOWN_MIN} - names - {os.path.basename(vault)}
    mask, hits, signs, edits = agents_mask.Mask(values), collections.Counter(), collections.Counter(), []
    late = files = size = 0
    chosen = journals(folder, count, seed)
    with tempfile.TemporaryDirectory() as temporary:
        # Указатель живой службы не читается: запись о ленте своя.
        os.environ["LIVE_MAP_STATE_DIR"] = temporary
        panel = Path(temporary) / "agents"
        panel.mkdir()
        for number, path in enumerate(chosen):
            key = f"f{number}"
            feed = agents_feed.Feed({"id": key, "вид": "помощник" if path.parent.name == "subagents" else "сессия", "ветки": []}, path, panel, mask, repo)
            until = time.monotonic() + FEED_LIMIT_S
            while (busy := feed.step()) and time.monotonic() < until:
                pass
            late += busy
            for made in panel.glob(f"{key}.*"):
                text = words(json.loads(made.read_text(encoding="utf-8")))
                flat = agents_mask.BREAKS.sub("", text)
                files, size = files + 1, size + len(text)
                signs.update(SHOWN_SIGN.findall(text))
                hits["значений"] += sum(value in text or value in flat for value in values)
                hits["имён файлов"] += sum(name in text for name in names)
                hits["каталог хранилища"] += bool(vault) and vault in text
                hits["имён-слов и общих с кодом"] += sum(name in text for name in others)
            for place, row in feed.files.items():
                inside = re.sub(r"^\.claude/worktrees/[^/]+/", "", os.path.relpath(place, repo)) if place.startswith(f"{repo}/") else None
                edits += [(inside, edit["сырое"], edit["готово"]) for edit in row["правки"] if inside and "готово" in edit and not edit["готово"]["ещё"]]
            feed.remove()
    random.Random(seed).shuffle(edits)
    compared = matched = marked = 0
    for name, raw, ready in edits:
        lines = [line for _, line in raw]
        shown, real = "\n".join(line for _, line in ready["строки"]), "\n".join(lines)
        has_mark = bool(SHOWN_SIGN.search(shown))
        # Поровну со скрытым и без: правка без пометок не скажет, цел ли код вокруг них.
        if (marked if has_mark else compared - marked) >= (edits_wanted // 2 if has_mark else edits_wanted - edits_wanted // 2) or not in_git(feed, name, lines):
            continue
        compared += 1
        marked += has_mark
        matched += same(shown, mask._from_root(real))
    leaked = sum(hits[name] for name in ("значений", "имён файлов", "каталог хранилища"))
    print(f"лент {len(chosen)}, не успевших {late}, файлов {files}, знаков {size}")
    print(f"искали значений {len(values)}, имён {len(names)}, имён-слов и общих с кодом {len(others)}")
    print("встреч: " + ", ".join(f"{name} {hits[name]}" for name in ("значений", "имён файлов", "каталог хранилища", "имён-слов и общих с кодом")))
    print("пометок: " + ", ".join(f"{kind} {times}" for kind, times in signs.most_common()))
    print(f"правок сверено с git {compared} из {len(edits)}, совпало {matched}, с пометками {marked}")
    return 1 if leaked or matched < compared else 0


if __name__ == "__main__":
    sys.exit(main())
