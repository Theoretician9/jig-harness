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
import os
import re
import resource
import shutil
import subprocess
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
from stand import git_with, host_isolated_env  # noqa: E402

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
        "scripts/hooks/session_state.sh", "scripts/build-claude-md.py", "scripts/build-live-check-list.py",
        "scripts/lib/probe_coverage.py"))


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
        # Карточка вне lines[].tasks осталась бы номером, и гейт пайплайна не увидел бы её wip.
        for name, other in (("под чужим ключом линии", text.replace("    tasks:\n", "    other:\n", 1)),
                            ("в другом разделе", text + "extra:\n  - id: q\n    items:\n      - id: t.x\n        status: wip\n")):
            check(f"карточки {name} — те же данные", plain(other), yaml_fast.load_map(other))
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


BUILDERS = {"build-claude-md.py": "harness/CLAUDE.md",
            "build-live-check-list.py": "docs/живая-проверка-механизмов.md",
            "build-code-debt.py": "docs/code-debt.yaml"}
CLAUDE, LIVE, DEBT = BUILDERS
LIVE_STATE = "harness/config/live-check-state.yaml"
REPEAT_CPU_SECONDS = 1.0


class BuilderStand:
    """Дерево с данными этого репозитория и своим каталогом журналов: память сборщиков — в нём."""

    def __init__(self, top: Path) -> None:
        self.root, self.log = top / "дерево", top / "журналы"
        marks = (ROOT / BUILDERS[DEBT]).read_text(encoding="utf-8").splitlines()[1:]
        self.mark = marks[0]
        self.marked = [line.rsplit(": ", 1)[0].split("::")[0] for line in marks]
        library = [str(path.relative_to(ROOT)) for path in LIB.glob("*.py")]
        config = [str(path.relative_to(ROOT)) for path in (ROOT / "harness/config").glob("*.yaml")]
        for name in {*config, *self.marked, *library, *BUILDERS.values(), *(f"scripts/{name}" for name in BUILDERS),
                     "dev-map.yaml", "scripts/check-file-names.py", "harness/шаблоны-задач/CLAUDE-EN.md.in"}:
            if (ROOT / name).is_file():
                (self.root / name).parent.mkdir(parents=True, exist_ok=True)
                shutil.copy(ROOT / name, self.root / name)
        # Записи живой проверки — данные установки, у копии их может не быть: стенд кладёт свою.
        (self.root / LIVE_STATE).write_text(
            "проверено:\n  scripts/build-live-check-list.py:\n    исход: ок\n    живьём: позвал\n"
            "    увидели: собрано механизмов\n", encoding="utf-8")
        empty = top / "пусто.conf"
        empty.write_text("", encoding="utf-8")
        self.env = {**{key: value for key, value in host_isolated_env().items()
                       if not key.startswith(("GIT_DIR", "GIT_INDEX", "GIT_WORK", "HARNESS_"))},
                    "LOG_DIR": str(self.log), "HARNESS_CONF": str(empty), "HARNESS_INSTALL_CONF": str(empty),
                    "PYTHONDONTWRITEBYTECODE": "1"}
        git = git_with(env=self.env)
        git(self.root, "init", "-q")
        git(self.root, "add", "-A")
        git(self.root, "commit", "-q", "-m", "стенд")

    def run(self, builder: str, *args: str) -> tuple:
        """(код, вывод) и секунды процессора."""
        before = resource.getrusage(resource.RUSAGE_CHILDREN)
        done = subprocess.run([sys.executable, f"scripts/{builder}", *args], cwd=self.root,
                              env=self.env, capture_output=True, text=True)
        after = resource.getrusage(resource.RUSAGE_CHILDREN)
        return ((done.returncode, done.stdout + done.stderr),
                after.ru_utime + after.ru_stime - before.ru_utime - before.ru_stime)

    def verdict_with(self, builder: str, name: str, old: str, new: str) -> str:
        """Приговор сборщика при правке: «разошлось», иначе его вывод."""
        path = self.root / name
        text = path.read_text(encoding="utf-8")
        if old not in text:
            return f"в файле нет «{old}»"
        path.write_text(text.replace(old, new, 1), encoding="utf-8")
        code, out = self.run(builder, "--проверить")[0]
        path.write_text(text, encoding="utf-8")
        # Одного кода мало: без следов живой проверки (второй сервер) её судья красен и без правки.
        return "разошлось" if code == 1 and ("разошёлся" in out or "отстали" in out) else out


def test_builders_repeat() -> None:
    """Повтор сборщика дёшев, а приговор и собранный файл — те же, что без памяти."""
    with tempfile.TemporaryDirectory() as folder:
        stand = BuilderStand(Path(folder))
        for builder, document in BUILDERS.items():
            built = stand.root / document
            stand.run(builder)
            cold = built.read_bytes()
            verdict, _ = stand.run(builder, "--проверить")
            # Соседи по машине удорожают и процессорную секунду: судится лучший из повторов.
            repeats = [stand.run(builder, "--проверить")]
            while len(repeats) < 3 or (len(repeats) < 10 and min(cpu for _, cpu in repeats) > REPEAT_CPU_SECONDS):
                repeats.append(stand.run(builder, "--проверить"))
            check(f"{builder}: повтор судит так же", [], [result for result, _ in repeats if result != verdict])
            spent = min(cpu for _, cpu in repeats)
            check(f"{builder}: повтор не дороже {REPEAT_CPU_SECONDS} с процессора ({spent:.2f})",
                  True, spent <= REPEAT_CPU_SECONDS)
            built.unlink() if builder != DEBT else None   # без отметок сборщик долга мерил бы всё дерево
            stand.run(builder)
            check(f"{builder}: собранное из памяти побайтно то же", True, cold == built.read_bytes())
        for builder, name, old, new in (
                (CLAUDE, "harness/config/mechanisms.yaml", "\n  вид: гейт\n", "\n  вид: иной\n"),
                (CLAUDE, "harness/config/invariants.yaml", '\n  И-1: "', '\n  И-1: "other '),
                (CLAUDE, "harness/шаблоны-задач/CLAUDE-EN.md.in", "#", "##"),
                (CLAUDE, BUILDERS[CLAUDE], "#", "##"),
                (LIVE, "harness/config/mechanisms.yaml", "\n  имя: ", "\n  имя: иное "),
                (LIVE, LIVE_STATE, "\n    увидели: ", "\n    иное: "),
                (LIVE, BUILDERS[LIVE], "#", "##"),
                (DEBT, stand.marked[0], (stand.root / stand.marked[0]).read_text(encoding="utf-8"), "x = 1\n"),
                (DEBT, BUILDERS[DEBT], stand.mark + "\n", "")):
            check(f"{builder}: правка {name} — красный", "разошлось", stand.verdict_with(builder, name, old, new))
        memory = list(stand.log.rglob("*.json"))
        check("память сборщиков лежит в каталоге журналов", True, len(memory) >= 4)
        want = [stand.run(builder, "--проверить")[0] for builder in BUILDERS]
        for path in memory:
            path.write_text(path.read_text(encoding="utf-8")[:-9], encoding="utf-8")
        check("оборванная память — приговоры те же", want, [stand.run(b, "--проверить")[0] for b in BUILDERS])
        # Память одна на все деревья: сборщик, считающий длины иначе, не отдаёт свой счёт исправному.
        source, honest = stand.root / "scripts" / DEBT, "used[key] = sizes(path, text, functions(path, text))"
        whole = source.read_text(encoding="utf-8")
        check("счёт длин сборщика найден", 1, whole.count(honest))
        (stand.log / "parsed-memory" / "code-sizes.json").unlink()
        source.write_text(whole.replace(honest, "used[key] = {path: 1}"), encoding="utf-8")
        stand.run(DEBT, "--проверить")
        source.write_text(whole, encoding="utf-8")
        check("память иного сборщика долга не читается", want[-1], stand.run(DEBT, "--проверить")[0])


def test_live_check_inputs() -> None:
    """Каждый вход судьи живой проверки, изменённый поверх памяти, меняет приговор."""
    padding = "# заполнитель: память держит только большие файлы\n" * 900
    source = (ROOT / "scripts" / LIVE).read_text(encoding="utf-8")
    inputs = {
        "HARNESS_MECHANISMS": ("механизмы:\n" + "".join(
            f"- {{файл: scripts/{name}, имя: и, вид: гейт, проверяется: п}}\n"
            for name in ("test_a.py", "test_b.py", "c.py", "d.py")), "- {файл: scripts/d.py", "- {файл: scripts/e.py"),
        "HARNESS_LIVE_CHECK_STATE": ("проверено:\n" + "".join(
            f"  scripts/{name}: {{исход: {outcome}, живьём: позвал, увидели: вывод самого механизма, след: СЛЕД{more}}}\n"
            for name, outcome, more in (("test_a.py", "ок", ""), ("test_b.py", "ок", ""), ("c.py", "ок", ""),
                                        ("d.py", "косяк", ", находка: hr.found"))),
            "увидели: вывод самого механизма", "увидели: чего в следе не было"),
        "HARNESS_LIVE_CHECK_CLASSES": ("классы:\n  scripts/test_a.py: {класс: D}\n  scripts/test_b.py: {класс: D}\n"
                                       "  scripts/c.py: {класс: B2}\n  scripts/d.py: {класс: E}\n", "класс: D", "класс: C1"),
        "HARNESS_DEVMAP": ("lines:\n  - id: l\n    tasks:\n      - id: hr.found\n", "hr.found", "hr.other"),
        "HARNESS_PROBE_MUTATIONS": ("пробы:\n  scripts/test_a.py: {мутация: м}\n", "test_a.py", "test_z.py"),
        "HARNESS_INVARIANTS": ("инварианты:\n- {id: И-1-а, мутация: м, доказательство: python3 scripts/test_b.py}\n",
                               "test_b.py", "test_z.py"),
        "HARNESS_LIVE_CHECK_UNITS": ("юниты:\n  scripts/c.py: {зовёт: d}\n", "зовёт", "не_зовёт"),
    }
    doors = set(re.findall(r'_путь\(\s*"(\w+)"', source))
    check("названы все входы судьи", doors, {*inputs, "HARNESS_LIVE_CHECK_DOC"})
    with tempfile.TemporaryDirectory() as folder:
        top = Path(folder)
        trace = top / "след.log"
        trace.write_text("механизм: м\n--- вывод механизма ---\nвывод самого механизма\nкод возврата: 0\n", encoding="utf-8")
        env = {**os.environ, "LOG_DIR": str(top / "журналы"), "HARNESS_LIVE_CHECK_DOC": str(top / "doc.md"),
               **{door: str(top / f"{door}.yaml") for door in inputs}}
        for door, (text, _, _) in inputs.items():
            Path(env[door]).write_text(padding + text.replace("СЛЕД", str(trace)), encoding="utf-8")

        def judge() -> tuple:
            done = subprocess.run([sys.executable, str(ROOT / "scripts" / LIVE), "--данные"],
                                  env=env, capture_output=True, text=True)
            return done.returncode, done.stderr[-300:]

        check("судья живой проверки: чистый стенд, дважды", [(0, "")] * 2, [judge(), judge()])
        for door, (_, old, new) in inputs.items():
            path = Path(env[door])
            text = path.read_text(encoding="utf-8")
            path.write_text(text.replace(old, new), encoding="utf-8")
            check(f"судья живой проверки: правка {door} — красный", 1, judge()[0])
            path.write_text(text, encoding="utf-8")
        trace.write_text("пусто\n", encoding="utf-8")
        check("судья живой проверки: правка следа — красный", 1, judge()[0])


def test_load_file(yaml_fast) -> None:
    """Память файла данных: ключ — содержимое, а место в ней общее у многих содержимых."""
    texts = [f"версия: {n}\nдата: 2026-12-0{n % 9 + 1}\n" + "# заполнитель\n" * 3000 for n in range(12)]
    with tempfile.TemporaryDirectory() as folder:
        path, memory = Path(folder) / "данные.yaml", Path(folder) / "память"
        wrong = []
        for text in texts * 2:
            path.write_text(text, encoding="utf-8")
            wrong += [text[:12]] if yaml_fast.load_file(path, memory) != yaml.safe_load(text) else []
        check("содержимых больше, чем мест, — каждое прочитано своим", [], wrong)
        check("память не растёт", True, 0 < len(list(memory.iterdir())) <= yaml_fast.FILE_SLOTS)
        place = Path(folder) / "занято" / "память.json"
        place.mkdir(parents=True)
        yaml_fast.remember_cards(place, {"ключ": 1})
        check("место памяти занято — черновик убран", [place], list(place.parent.iterdir()))
        calls = []
        yaml_fast.yaml = SimpleNamespace(YAMLError=yaml.YAMLError, __version__=yaml.__version__,
                                         load=lambda source, Loader: calls.append(1) or yaml.load(source, Loader=Loader))
        try:
            yaml_fast.load_file(path, memory)
            check("то же содержимое не разбирается", 0, len(calls))
            check("каталог памяти не дался — данные те же", yaml.safe_load(texts[-1]),
                  yaml_fast.load_file(path, path / "нельзя"))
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
    if "--случай" in sys.argv:
        globals()[sys.argv[sys.argv.index("--случай") + 1]]()
        print(f"ЧТЕНИЕ YAML: случаев {cases}, неудач {failures}")
        return 1 if failures else 0
    test_hot_readers()
    test_renew_reads_map_once()
    if (LIB / "yaml_fast.py").is_file():
        import yaml_fast
        test_edges(yaml_fast)
        test_compose_tags(yaml_fast)
        test_loader_choice(yaml_fast)
        test_equal(yaml_fast)
        test_map_in_parts(yaml_fast)
        test_load_file(yaml_fast)
    else:
        check("scripts/lib/yaml_fast.py есть", True, False)
    test_live_check_inputs()
    test_builders_repeat()
    print(f"ЧТЕНИЕ YAML: случаев {cases}, неудач {failures}")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
