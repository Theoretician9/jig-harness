#!/usr/bin/env python3
"""Проба: подсказки-команды в семенах UNIFIED/templates/*.sh не запрещены сторожем.

Откуда взята. Находка копии сети (sample-35, 22.11.2026, п. 2): семя devmap-selfheal.sh
велит агенту починки «проверить гейт» через `docker compose exec … pytest` и перед
этим `docker cp` манифест внутрь живого контейнера. Сторож команд (guard_bash.py)
отменяет `docker cp` внутрь контейнера как ручной выкат (И-2): агент, послушный
подсказке, упирается в отказ, а починка карты не идёт. Подсказка и сторож —
два судьи одной команды, и расходиться им нельзя.

Подсказка — команда в ТЕКСТЕ, который семя отдаёт агенту (многострочная строка
в кавычках: задание `claude -p "…"`), а не исполняемая строка самого скрипта.
Список подсказок берётся РАЗБОРОМ семян: пустой список — провал, а не «нарушений 0».
Каждая подсказка судится настоящим сторожем — его main() со входом хука, как в бою;
журнал отмен не пишется (HARNESS_GUARD_NOLOG=1).

    python3 scripts/test_seed_hints_obey_guard.py
Двери: SEED_HINTS_TEMPLATES — каталог семян, GUARD_UNDER_TEST — судимый сторож.
Код возврата: 0 — все пути прошли, 1 — есть упавший.
"""
from __future__ import annotations

import atexit
import functools
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE / "lib"))
import stand  # noqa: E402
from selftest_cases import Cases  # noqa: E402

# Проект: scripts/ и UNIFIED/ рядом; пакет: harness/scripts/ и UNIFIED/ уровнем выше;
# публичная сборка держит главы в sluzhebnoe/UNIFIED.
PLACES = [root / chapters / "templates" for root in (HERE.parent, HERE.parent.parent)
          for chapters in ("UNIFIED", "sluzhebnoe/UNIFIED")]
TEMPLATES = Path(os.environ.get("SEED_HINTS_TEMPLATES") or next((d for d in PLACES if d.is_dir()), PLACES[0]))
GUARD = Path(os.environ.get("GUARD_UNDER_TEST") or HERE / "hooks" / "guard_bash.py")

# Команда в прозе начинается словом инструмента в любом месте строки и тянется
# до скобки или конца строки.
TOOLS = r"(?:docker|git|python3?|bash|sh|npx|npm|pytest|psql|curl|rm|cp|mv|scripts/\S+)"
HINT_RE = re.compile(rf"(?:^|[\s(])({TOOLS}\s[^()\n]*)")


def prose_lines(text: str) -> list[tuple[int, str]]:
    """Строки, начавшиеся ВНУТРИ строки в кавычках (текст для агента, не код скрипта).

    Исполняемые строки семени — например pre-commit-gate.sh:48 `docker compose exec -T
    backend python -m pytest` — шаг самого продукта, не подсказка: они стоят вне кавычек
    и сюда не попадают. Судить их сторожем агента было бы неверно — их исполняет
    git-хук продукта, а не агент.
    """
    out, quote, line_no, line_start = [], None, 1, 0
    at_line_start_quote = None
    i = 0
    while i < len(text):
        ch = text[i]
        if ch == "\n":
            if at_line_start_quote:
                out.append((line_no, text[line_start:i]))
            line_no += 1
            line_start = i + 1
            at_line_start_quote = quote
            i += 1
            continue
        if quote is None:
            if ch == "\\":
                i += 2
                continue
            if ch == "#" and (i == 0 or text[i - 1] in " \t\n;("):
                while i < len(text) and text[i] != "\n":
                    i += 1
                continue
            if ch in "\"'":
                quote = ch
        elif quote == '"':
            if ch == "\\":
                i += 2
                continue
            if ch == '"':
                quote = None
        elif ch == "'":
            quote = None
        i += 1
    return out


def hints(templates: Path) -> list[tuple[str, int, str]]:
    return [hint for seed in sorted(templates.glob("*.sh"))
            for hint in hints_of_text(seed.read_text(encoding="utf-8"), seed.name)]


@functools.cache
def own_passport() -> Path:
    """Паспорт машины со своим каталогом журналов: сбои судимого сторожа — не сбои живого."""
    yard = Path(tempfile.mkdtemp(prefix="proba-seed-hints-"))
    atexit.register(shutil.rmtree, yard, ignore_errors=True)
    return stand.quiet_passport(yard)


def guard_verdict(cmd: str) -> tuple[int, str]:
    """(код, первая строка причины) сторожа на команду, как её подаст хук агента."""
    payload = json.dumps({"tool_name": "Bash", "tool_input": {"command": cmd},
                          "session_id": "proba-seed-hints"})
    done = subprocess.run([sys.executable, str(GUARD)], input=payload, capture_output=True,
                          text=True, timeout=60, env=dict(os.environ, HARNESS_GUARD_NOLOG="1",
                                                          HARNESS_INSTALL_CONF=str(own_passport())))
    lines = [l for l in done.stderr.splitlines() if l.strip()]
    return done.returncode, (lines[1] if len(lines) > 1 else "")


def parser_cases(cases: Cases) -> None:
    """Разбор сам на подставном семени: проза в кавычках — подсказки, код вне кавычек — нет."""
    seed = ('#!/usr/bin/env bash\n'
            'docker compose exec -T backend pytest tests/  # код, не подсказка\n'
            'claude -p "Сделай так.\n'
            '- Проверь: docker cp a.yaml app:/app/\n'
            '1. Найди (git log --oneline) и посмотри.\n'
            'Сначала выполни docker cp b.yaml app:/app/\n'
            '" --strict-mcp-config\n'
            "echo 'одна строка: docker cp x y:/z'\n")
    got = [h for _, _, h in hints_of_text(seed)]
    cases.check("Р разбор: подсказки — только из многострочной прозы в кавычках",
                ["docker cp a.yaml app:/app/", "git log --oneline", "docker cp b.yaml app:/app/"], got)


def hints_of_text(text: str, name: str = "стенд") -> list[tuple[str, int, str]]:
    return [(name, n, m.group(1).strip().rstrip(".,;"))
            for n, line in prose_lines(text) for m in HINT_RE.finditer(line)]


def map_check_cases(cases: Cases, found: list[tuple[str, int, str]]) -> None:
    """Проверка карты из подсказки devmap-selfheal.sh исполняется как написана: хук коммита карту
    по этому пути не судит, и неработающая команда оставила бы битую карту незамеченной."""
    manifest = "backend/app/modules/dev_map/dev-map.yaml"
    cmds = [cmd for seed, _, cmd in found if seed == "devmap-selfheal.sh" and cmd.endswith(manifest)]
    cases.check("К подсказка проверяет карту по тому пути, который агент правит", 1, len(cmds))
    if not cmds:
        return
    with tempfile.TemporaryDirectory(prefix="proba-seed-map-") as tmp:
        (Path(tmp) / "scripts").symlink_to(HERE)
        target = Path(tmp) / manifest
        target.parent.mkdir(parents=True)
        for name, text, want in (("битая карта — код 1", "lines: [\n", 1),
                                 ("живая карта — код 0", "version: 1\nlayers: []\nqueue: []\nlines: []\n", 0)):
            target.write_text(text, encoding="utf-8")
            done = subprocess.run(shlex.split(cmds[0]), cwd=tmp, capture_output=True, text=True, timeout=60)
            cases.check(f"К {name}", want, done.returncode)


def main() -> int:
    cases = Cases()
    parser_cases(cases)
    found = hints(TEMPLATES)
    map_check_cases(cases, found)
    cases.check(f"условие: подсказки найдены разбором {TEMPLATES} (пустой список — провал)",
                True, bool(found))
    denied = []
    for seed, line_no, cmd in found:
        code, why = guard_verdict(cmd)
        print(f"    {seed}:{line_no}: код {code}: {cmd[:90]}")
        if code != 0:
            denied.append(f"{seed}:{line_no} «{cmd[:60]}» — {why[:80]}")
    cases.check("каждая подсказка семян пропускается сторожем (подсказка не учит запрещённому)",
                [], denied)
    print(f"ИТОГ: путей {cases.paths}, плохих {cases.failures}")
    return 0 if cases.ok else 1


if __name__ == "__main__":
    sys.exit(main())
