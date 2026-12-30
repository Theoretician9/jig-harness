#!/usr/bin/env python3
"""Пробы чтения YAML через libyaml (scripts/lib/yaml_fast.py).

Полный разбор чистым Python сверяется на mechanisms.yaml и мелких файлах; карта
сверяется первыми строками до середины списка задач — разбор её целиком SafeLoader
стоит 20 с ЦП, а синтаксис там один и тот же.

Прогон: bash scripts/heavy-slot.sh -- python3 scripts/test_yaml_fast.py
Итог: «ЧТЕНИЕ YAML: случаев N, неудач M», код 0/1.
"""
import contextlib
import importlib.util
import io
import re
import sys
import tempfile
from datetime import date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import yaml

ROOT = Path(__file__).resolve().parent.parent
LIB = ROOT / "scripts" / "lib"
sys.path.insert(0, str(LIB))
import demon_parts  # noqa: E402

SMALL_FILES = 10
SLOW = re.compile(r"\byaml\.safe_load\(|Loader=yaml\.SafeLoader\b")
cases, failures = 0, 0


def check(name: str, expected, got) -> None:
    global cases, failures
    cases += 1
    if expected == got:
        print(f"  ок    {name}")
    else:
        failures += 1
        print(f"  ПЛОХО {name}: ждали {str(expected)[:200]}, получили {str(got)[:200]}")


def load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def map_head(text: str) -> str:
    """Начало карты до границы карточки около 200-й тысячи знаков: остаётся валидным YAML."""
    cut = text.find("\n      - id: ", 200_000)
    return text if cut < 0 else text[:cut + 1]


def test_equal(yaml_fast) -> None:
    config = ROOT / "harness" / "config"
    small = sorted((p for p in config.glob("*.yaml") if p.stat().st_size < 20_000))[:SMALL_FILES]
    check("мелкие файлы для сверки нашлись", SMALL_FILES, len(small))
    texts = {p.name: p.read_text(encoding="utf-8") for p in (*small, config / "mechanisms.yaml")}
    texts["dev-map.yaml"] = map_head((ROOT / "dev-map.yaml").read_text(encoding="utf-8"))
    different = [name for name, text in texts.items()
                 if repr(yaml_fast.load(text)) != repr(yaml.safe_load(text))]
    check("данные те же, что у safe_load", [], different)


def test_edges(yaml_fast) -> None:
    check("пустой файл — None", None, yaml_fast.load(""))
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "a.yaml"
        path.write_text("a: да\n", encoding="utf-8")
        with open(path, encoding="utf-8") as stream:
            check("читает открытый файл", {"a": "да"}, yaml_fast.load(stream))
    try:
        yaml_fast.load("a: 1\nb: c: d\n")
        line = "ошибки нет"
    except yaml.YAMLError as error:
        line = error.problem_mark.line
    check("битый файл — YAMLError с номером строки", 1, line)


def test_loader_choice(yaml_fast) -> None:
    if yaml.__with_libyaml__:
        check("libyaml есть — разбирает она", "CSafeLoader", yaml_fast.LOADER.__name__)
        fast = yaml.CSafeLoader
        del yaml.CSafeLoader
        try:
            bare = load_module("yaml_fast_bare", LIB / "yaml_fast.py")
        finally:
            yaml.CSafeLoader = fast
    else:
        bare = yaml_fast
    check("без libyaml — SafeLoader", "SafeLoader", bare.LOADER.__name__)
    check("без libyaml данные читаются", {"a": [1, 2]}, bare.load("a: [1, 2]\n"))


def test_renew_reads_map_once() -> None:
    judge = load_module("gates_quarantine", ROOT / "scripts" / "gates-quarantine.py")
    judge.renew_days = lambda: 3
    today = date(2030, 1, 10)
    with tempfile.TemporaryDirectory() as tmp:
        devmap, quarantine = Path(tmp) / "dev-map.yaml", Path(tmp) / "quarantine.yaml"
        devmap.write_text("lines:\n  - id: l\n    tasks:\n      - id: hr.probe\n", encoding="utf-8")
        quarantine.write_text(
            'карантин:\n  - гейт: "проба"\n    карточка: hr.probe\n    владелец: смена\n'
            f'    заведено: "{today - timedelta(days=6)}"\n    срок: "{today}"\n', encoding="utf-8")
        reads, real = [], Path.read_text

        def counted(self, *args, **kwargs):
            reads.append(self.name)
            return real(self, *args, **kwargs)

        Path.read_text = counted
        try:
            with contextlib.redirect_stdout(io.StringIO()):
                code = judge.renew(SimpleNamespace(
                    quarantine=str(quarantine), devmap=str(devmap), hours=48,
                    now=datetime(2030, 1, 10, 12).astimezone().isoformat()))
        finally:
            Path.read_text = real
        check("--продлить продлил запись", (0, True),
              (code, "продлено:" in quarantine.read_text(encoding="utf-8")))
        check("--продлить читает карту один раз", 1, reads.count("dev-map.yaml"))


def slow_readers(*names: str) -> list:
    return [name for name in names if SLOW.search(demon_parts.text_at(ROOT / name))]


def test_hot_readers() -> None:
    # Голый safe_load в них возвращает машине десятки секунд ЦП. Пути стоят прямо в вызове
    # чтения: сохранённый путь хука test_session_carrier.sh (Т15) считает его запуском.
    check("горячие читатели не зовут медленный разбор", [], slow_readers(
        "scripts/gates-quarantine.py", "scripts/weed-the-map.py", "scripts/work-queue.py",
        "scripts/inbox-digest.py", "scripts/report-digest.py", "scripts/lib/train_journal.py",
        "scripts/status_picture.py", "scripts/spec_approval.py",
        "scripts/hooks/agent_budget_guard.py", "scripts/hooks/harness_files_guard.py",
        "scripts/hooks/lead_role_guard.py", "scripts/hooks/model_guard.py",
        "scripts/hooks/search_guard.py", "scripts/hooks/skill_log.sh",
        "scripts/hooks/session_state.sh"))


def test_map_in_parts(yaml_fast) -> None:
    """load_map: карточки разбирают процессы, а данные те же, что у обычного разбора."""
    cards = "".join(f"""      - id: t.{n}
        title: "Карточка {n}: # не комментарий"
        summary: |
          строка

            - id: внутри текста
        checklist:
          - {{ label: "шаг", done: true, done_at: 2026-12-{n % 28 + 1:02d} }}

      # пометка между карточками
""" for n in range(yaml_fast.SMALL_MAP + 7))
    text = f"version: 1\nqueue: [t.1]\nlines:\n  - id: a\n    tasks:\n{cards}  - id: b\n    tasks:\n  - id: c\n    tasks: []\n"
    # Подменяется yaml внутри модуля, а не load: load уходит процессам по имени.
    calls, plain = [], lambda source: yaml.load(source, Loader=yaml_fast.LOADER)
    yaml_fast.yaml = SimpleNamespace(YAMLError=yaml.YAMLError, load=lambda source, Loader: (
        calls.append(source) or yaml.load(source, Loader=Loader)))
    try:
        check("карта по частям — те же данные", plain(text), yaml_fast.load_map(text))
        check("целиком карта при этом не разбиралась", True, max(map(len, calls)) < len(text) // 2)
        aliased = text.replace("title: \"Карточка 0:", "глубина: &d {к: 1}\n        title: \"Карточка 0:").replace(
            "title: \"Карточка 1:", "глубина: *d\n        title: \"Карточка 1:")
        check("якорь между карточками — обычный разбор, данные те же", plain(aliased), yaml_fast.load_map(aliased))
        with tempfile.TemporaryDirectory() as folder:
            memory = Path(folder) / "cards" / "map.json"
            check("с пустой памятью — те же данные", plain(text), yaml_fast.load_map(text, memory))
            edited = text.replace("Карточка 5:", "Правка 5:")
            calls.clear()
            check("правка одной карточки поверх памяти — те же данные", plain(edited), yaml_fast.load_map(edited, memory))
            check("разобрана одна карточка, а не карта", True, sum("title" in source for source in calls) == 1
                  and sum(source.count("title") for source in calls) == 1)
            memory.write_text('{"битая', encoding="utf-8")
            check("битая память — те же данные", plain(text), yaml_fast.load_map(text, memory))
    finally:
        yaml_fast.yaml = yaml


def test_compose_tags(yaml_fast) -> None:
    text = ("a: !reset [1]\nb: !override [1, x]\nc: !override true\nd: !override 'true'\n"
            "e: !override {k: !reset null, n: 5}\n")
    check("метки compose: !reset снимает, !override оставляет с типом",
          {"a": None, "b": [1, "x"], "c": True, "d": "true", "e": {"k": None, "n": 5}}, yaml_fast.load_compose(text))
    for loader in (yaml.SafeLoader, yaml_fast.LOADER):
        try:
            yaml.load(text, Loader=loader)
            check(f"{loader.__name__} меток compose не знает — реестры харнеса их не примут", "отказ", "разобрал")
        except yaml.YAMLError:
            check(f"{loader.__name__} меток compose не знает — реестры харнеса их не примут", "отказ", "отказ")


def main() -> int:
    test_hot_readers()
    test_renew_reads_map_once()
    if (LIB / "yaml_fast.py").is_file():
        import yaml_fast
        test_edges(yaml_fast)
        test_compose_tags(yaml_fast)
        test_loader_choice(yaml_fast)
        test_equal(yaml_fast)
        test_map_in_parts(yaml_fast)
    else:
        check("scripts/lib/yaml_fast.py есть", True, False)
    print(f"ЧТЕНИЕ YAML: случаев {cases}, неудач {failures}")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
