#!/usr/bin/env python3
"""Гейт середины пайплайна: у крупной задачи есть спека и ревью спеки.

Откуда взят. Владелец 11.09.2026: «пайплайн контролируется по концам. Вход и
выход. Середина на честном слове <…> всё, что можно поручить коду, поручается коду
кодом». Первый из трёх названных им пунктов: «Задачу крупного тира не коммитить
без файла спеки, привязанного к её id».

Три решения, каждое — находка adversarial-ревью спеки:

* **Якорь — поле `spec:` в карточке задачи** `dev-map.yaml`, а не имя файла и не
  строка в тексте. Замер 11.09: файлов `спека.md` в `.tasks/` — ноль, строку
  «Задача карты» несут 2 файла из 63, а глоб `спека*.md` ловил `спека-REVIEW.md`
  и зачёл бы ревью за спеку (ложный зелёный).
* **Водораздел по дате.** Судятся задачи, начатые не раньше даты в конфиге.
  Переписывать 63 старых файла под новую конвенцию — работа без пользы, а
  краснеющий на истории гейт отключают.
* **Честная дверь.** `HARNESS_PIPELINE_FORCE=1` вместе с причиной в
  `HARNESS_PIPELINE_WHY` пропускает гейт и оставляет строку в журнале обходов.
  Гейт без двери обходят `--no-verify`, и следа не остаётся вовсе.

Прогон:
    python3 scripts/check-pipeline.py            # судит текущий индекс
    python3 scripts/check-pipeline.py --selftest
Код возврата: 0 — чисто, 1 — нарушение, 77 — жёлтый (обкатка, коммит идёт).
"""
import contextlib
import functools
import hashlib
import json
import os
import re
import subprocess
import sys
from datetime import date, datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent / "lib"))
import config as конф                                     # noqa: E402
import spec_approval                                      # noqa: E402
import hackathon                                          # noqa: E402
import cards                                              # noqa: E402
import spec_review                                        # noqa: E402
import task_history                                       # noqa: E402
import record_merge                                       # noqa: E402
import paper_versions                                     # noqa: E402
import yaml_fast                                          # noqa: E402
from roots import project_root                            # noqa: E402

КОРЕНЬ = project_root(Path(__file__).resolve().parent.parent)


def _дерево_коммита() -> Path:
    """Корень БУМАГ задачи — дерево, где идёт коммит, а не дерево этого файла.

    Хук — симлинк в основное дерево, и путь гейта всегда ведёт туда, а коммит
    помощника идёт из его git worktree: git зовёт хук с cwd = корень того
    дерева. Корень кода (импорты, конфиг) остаётся своим. Вне репозитория
    (прогон руками из чужого каталога) — КОРЕНЬ, как и прежде.

    Дверь HARNESS_PAPERS_ROOT — корень бумаг стенда пробы. Стенд не git-дерево,
    и откат на КОРЕНЬ пускал судью безопасности сканировать секреты по всему
    боевому репозиторию: 03.12.2026 так висели 25 сирот check-secrets.sh из
    пробы виджета. Окружение — единственное, что доходит до всех детей стенда.
    """
    дверь = os.environ.get("HARNESS_PAPERS_ROOT")
    if дверь:
        return Path(дверь)
    try:
        вывод = subprocess.run(["git", "rev-parse", "--show-toplevel"],
                               capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.SubprocessError):
        return КОРЕНЬ
    путь = вывод.stdout.strip()
    return Path(путь) if вывод.returncode == 0 and путь else КОРЕНЬ


БУМАГИ = _дерево_коммита()

ЖУРНАЛ_ОБХОДОВ = Path(конф.log_dir()) / "пайплайн-обходы.jsonl"


_ЦЕНА = None


def _модуль_цены():
    """Импорт модуля цены (один раз на процесс): имя файла кириллицей, обычным import не берётся."""
    global _ЦЕНА
    if _ЦЕНА is None:
        import importlib.util
        путь = КОРЕНЬ / "scripts" / "pipeline.py"
        спец = importlib.util.spec_from_file_location("пайплайн", путь)
        _ЦЕНА = importlib.util.module_from_spec(спец)
        спец.loader.exec_module(_ЦЕНА)
    return _ЦЕНА


# Тело гейта — части lib/check_pipeline_<имя>.py: исполняются здесь, в пространстве имён этого модуля, по
# порядку кортежа. Загрузчик — слово в слово образец LOADER из lib/split_proof.py: им очередь доказывает, что
# разрезанный судья равен прежнему.
PARTS = ("cards", "papers", "security", "map", "closing", "history", "commit", "verdict", "selftest")
PART_FILES = tuple(Path(__file__).resolve().parent / "lib" / f"check_pipeline_{part}.py" for part in PARTS)
for _part in PART_FILES:
    try:
        _text = _part.read_text(encoding="utf-8")
    except FileNotFoundError:
        raise ImportError(f"check-pipeline.py: нет части {_part}: раскладка не закончена, повтори позже") from None
    exec(compile(_text, str(_part), "exec"), globals())
del _part, _text


def записать_обход(причина, задача, повод=""):
    """Строка журнала обходов: id задачи ОТДЕЛЬНО от повода, время с часами.

    27.09.2026: поле «задача» несло то id, то описание ситуации («закрытие
    задачи», «крупная работа без названной задачи») — 4 записи из 19. Ночной
    режим `--по-истории` судит ПО ID, и такие записи для него немы: долг,
    честно пройденный дверью, ночью снова красил прогон. Дата без часа туда
    же: два обхода одной задачи за сутки неразличимы.
    """
    строка = json.dumps({"ts": datetime.now().isoformat(timespec="seconds"),
                         "гейт": "пайплайн",
                         "задача": задача or "-", "повод": повод,
                         "почему": причина},
                        ensure_ascii=False)
    try:
        ЖУРНАЛ_ОБХОДОВ.parent.mkdir(parents=True, exist_ok=True)
        with open(ЖУРНАЛ_ОБХОДОВ, "a", encoding="utf-8") as fh:
            fh.write(строка + "\n")
    except OSError:
        pass


def main():
    if "--selftest" in sys.argv:
        return самотест()
    if "--по-истории" in sys.argv:
        return по_истории(sys.argv[sys.argv.index("--карточки") + 1:] if "--карточки" in sys.argv else ())
    if "--commit-msg" in sys.argv:
        position = sys.argv.index("--commit-msg") + 1
        if position >= len(sys.argv):
            print("нужно: --commit-msg <файл сообщения>", file=sys.stderr)
            return 2
        code = commit_msg_gate(sys.argv[position])
        if code == 0:
            подсказать_перевод_в_wip(sys.argv[position])
            записать_дверь_в_сообщение(sys.argv[position])
        return code

    price = _модуль_цены()
    _, card = wip_task_in_index()
    maps = _cards_head_and_index()
    if maps is None:
        print("[пайплайн] карта не прочитана: git не отдал dev-map.yaml — "
              "судить нечем. «Нечем судить» это не «нарушений нет».")
        return 1
    # Суд хакатона (режим, запреты, шаги) ведёт стадия commit-msg по трейлеру: карточка
    # в wip не должна судить чужие коммиты, а после срока запирать репозиторий.
    if hackathon.is_hackathon(card):
        return 0
    # Очередь слияний стадии commit-msg не гонит: трейлеры коммитов ветки она
    # передаёт сюда переменной (пустая — трейлеров у ветки нет).
    named = os.environ.get("HARNESS_PIPELINE_DEV_MAP")
    named = None if named is None else named.split()
    return run_checks(price, False, named, shares=shares_of_batch(price, named))


if __name__ == "__main__":
    sys.exit(main())
