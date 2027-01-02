#!/usr/bin/env python3
"""Разрезанный демон цел: части подключены все и до первого ожидания, гейты и выбор их видят.

Случаи:
  1. на диске и в точке входа одни и те же части: забытый source или файл без source — красный;
  2. каждая часть, кроме самотеста, подключена раньше настроек: ротация ждёт до 15 минут, и часть,
     прочитанная после ожидания, могла бы прийти уже из следующей версии харнеса;
  3. fold склеивает части с точкой входа и сами по себе их не оставляет;
  4. гейт «функция до определения» видит вызов в одной части и определение ниже, в другой;
  5. правка части выбирает не меньше проверок, чем правка точки входа;
  6. без любой из частей точка входа выходит с ошибкой и называет её: так выглядит запуск посреди
     раскладки обновления;
  7. правка части при `--прямые` выбирает (или называет тяжёлой) каждую пробу, чья дверь подмены
     называет точку входа;
  8. части двери выпуска перечислены среди обязательных в публичной сборке: сборка без части — отказ.
  9. Python-точка входа (update.py, merge-queue.py): её кортеж частей и части на диске одни и те же,
     без части она выходит с ошибкой и называет её, правка части выбирает всё то же, что правка точки
     входа; у update.py часть другой сборки — отказ словами, а не NameError.
 10. новый разрез виден без записи в demon_parts.py: маску даёт код самой точки входа. Файл, который
     лишь упоминает PARTS или зовёт библиотеки, точкой входа не становится, а часть без файла видна.

    python3 scripts/test_demon_parts.py
"""
import contextlib
import functools
import importlib.util
import io
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import yaml

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE / "lib"))
import demon_parts  # noqa: E402
import layout_manifest  # noqa: E402
from selftest_cases import Cases  # noqa: E402

ROOT = HERE.parent
SOURCE = re.compile(r'^(\s*)source "\$(?:HARNESS_SCRIPTS|SCRIPTS_REAL)/(lib/[\w.]+\.sh)"$', re.M)

# Диспетчер читает канал владельца, дверь выпуска зовёт поезд: отказ обязан сказать и причину, а не только имя файла.
SAYS_ON_HALF = dict.fromkeys(("scripts/tg-dispatcher.sh", "scripts/publish.sh", "scripts/mutation-probe.sh"), "раскладка не закончена")

GUARD = "scripts/hooks/guard_bash.py"
# Дверей подмены в пробах у неё нет: суду «чья дверь называет точку входа» судить нечего.
DOORLESS = ("scripts/update_impact.py",)
# Спокойный ответ точки входа, под которым пропавшая часть прошла бы молча: «сети здесь нет» у evolution-net,
# «текущий не в лимите» у двери аккаунтов.
CALM_CODE = {"scripts/evolution-net.py": 4, "scripts/account-switch.py": 1}
DOOR_LIBS = ("scripts/lib/door_checks.sh", "scripts/lib/door_stages.sh")   # их подключает deploy.sh под set -euo pipefail
# Соседи из scripts/, которых точки входа берут импортом: первый — у разбора обновлений, прочие — у гейта пайплайна.
NEIGHBOURS = ("stack_freshness.py", "spec_approval.py", "hackathon.py")
# Живая карта при загрузке ищет рядом каталог панели: в проекте он под harness/, в пакете — рядом со scripts.
PANEL = next(path for path in (ROOT / "harness/panel", HERE.parent / "panel") if path.is_dir())
cases = Cases()


def load(name: str, file: str):
    spec = importlib.util.spec_from_file_location(name, HERE / file)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def once_per_tree(function):
    """Ответ по доводам, один на прогон. Годится только чтению дерева: проба его не меняет, а ответ не правят."""
    answers = {}

    def key_of(value):
        if isinstance(value, (set, frozenset)):
            return frozenset(value)
        try:
            hash(value)
        except TypeError:
            return id(value)   # тексты и граф приходят из этой же памяти: тот же предмет — тот же номер
        return value

    @functools.wraps(function)
    def remembered(*args, **named):
        key = (tuple(map(key_of, args)), tuple((name, key_of(value)) for name, value in sorted(named.items())))
        if key not in answers:
            answers[key] = (function(*args, **named), args, named)   # доводы держим живыми: номер не займёт другой
        return answers[key][0]
    return remembered


# Чтение дерева внутри выбора: от файлов правки не зависит, а стоит почти всю цену каждого вызова.
TREE_READERS = ("parse_checks", "load_yaml", "mechanism_inputs", "registry_targets", "convergence_names",
                "code_texts", "call_graph", "tree_paths", "probe_texts")
TEXT_READERS = ("door_paths", "imported_names")     # то же в разборе текстов проб, lib/stand_copies.py


@functools.cache
def selector():
    """Выбор проверок, который читает дерево один раз на все точки входа; правила судят каждую правку заново."""
    select = load("select_checks", "select-checks.py")
    gone = []
    for module, names in ((select, TREE_READERS), (select.stand_copies, TEXT_READERS)):
        gone += [f"{module.__name__}.{name}" for name in names if not hasattr(module, name)]
        for name in filter(functools.partial(hasattr, module), names):
            setattr(module, name, once_per_tree(getattr(module, name)))
    cases.check("функции выбора, которые запоминает проба, на месте (нет — поправь TREE_READERS, TEXT_READERS)", [], gone)
    import gates_cache  # noqa: PLC0415 — нужен только здесь, выбор берёт тот же модуль
    gates_cache.expand_inputs = once_per_tree(gates_cache.expand_inputs)
    who = select.who_module()
    who.без_слов = once_per_tree(who.без_слов)
    who.файлы_населения = once_per_tree(who.файлы_населения)
    return select


def sourced_parts(entry: str, text: str) -> dict:
    prefix = "lib/" + Path(demon_parts.PARTS[entry]).name.split("*")[0]
    return {m.group(2): m for m in SOURCE.finditer(text) if m.group(2).startswith(prefix)}


def judge_sources(entry: str) -> None:
    text = (ROOT / entry).read_text(encoding="utf-8")
    on_disk = {f"lib/{p.name}" for p in demon_parts.parts_of(ROOT, entry)}
    found = sourced_parts(entry, text)
    cases.check(f"{entry}: части на диске и в точке входа одни и те же", sorted(on_disk), sorted(found))
    config = re.search(r'^source .*/lib/config\.sh"$', text, re.M)
    if entry in DOOR_LIBS:   # настройки грузит deploy.sh, раньше библиотек двери
        cases.check(f"{entry}: настройки грузит не она", None, config)
        return
    config = config.start()
    late = [name for name, m in found.items() if m.start() > config]
    cases.check(f"{entry}: части подключены раньше настроек и любых ожиданий", [], late)


def judge_missing_part(entry: str) -> None:
    text = (ROOT / entry).read_text(encoding="utf-8")
    always = [name for name, m in sourced_parts(entry, text).items() if not m.group(1)]
    silent = []
    with tempfile.TemporaryDirectory(prefix="demon-parts-") as tmp:
        stand = Path(tmp)
        shutil.copytree(HERE / "lib", stand / "scripts/lib", ignore=shutil.ignore_patterns("__pycache__"))
        (stand / entry).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(ROOT / entry, stand / entry)
        # Паспорта на стенде нет: точка входа, не заметившая пропажи, встанет на нём, а не пойдёт работать.
        env = {**os.environ, "HARNESS_INSTALL_CONF": str(stand / "нет.conf"), "LOG_DIR": str(stand)}
        for name in always:
            part = stand / "scripts" / name
            part.rename(part.with_suffix(".снят"))
            shell = ["bash", "-euo", "pipefail"] if entry in DOOR_LIBS else ["bash"]
            done = subprocess.run([*shell, str(stand / entry)], env=env, capture_output=True, text=True, timeout=60)
            if done.returncode == 0 or part.name not in done.stderr or SAYS_ON_HALF.get(entry, "") not in done.stderr:
                silent.append(f"{name}: код {done.returncode}, {done.stderr[-160:]!r}")
            part.with_suffix(".снят").rename(part)
    cases.check(f"{entry}: части подключаются без условия (пусто — судить нечего)", True, len(always) > 0)
    cases.check(f"{entry}: без части — отказ, и часть названа", [], silent)


def judge_cut_part(library: str) -> None:
    """Пустую и оборванную между функциями часть source принимает с кодом 0: отказать обязана сама библиотека."""
    text = (ROOT / library).read_text(encoding="utf-8")
    silent = []
    with tempfile.TemporaryDirectory(prefix="demon-parts-") as tmp:
        stand = Path(tmp)
        shutil.copytree(HERE / "lib", stand / "scripts/lib", ignore=shutil.ignore_patterns("__pycache__"))
        shell = ["bash", "-euo", "pipefail", str(stand / library)]
        whole = subprocess.run(shell, capture_output=True, text=True, timeout=60)
        cases.check(f"{library}: целые части подключаются", (0, ""), (whole.returncode, whole.stderr))
        for name in sourced_parts(library, text):
            part = stand / "scripts" / name
            body = part.read_text(encoding="utf-8")
            for damage, left in (("пуста", ""), ("оборвана", body[:body.rindex("\n}\n") + 3])):
                part.write_text(left, encoding="utf-8")
                done = subprocess.run(shell, capture_output=True, text=True, timeout=60)
                if done.returncode == 0 or part.name not in done.stderr:
                    silent.append(f"{name} {damage}: код {done.returncode}, {done.stderr[-160:]!r}")
            part.write_text(body, encoding="utf-8")
    cases.check(f"{library}: пустая или оборванная часть — отказ, и часть названа", [], silent)


def judge_fold(entry: str) -> None:
    part = str(demon_parts.parts_of(ROOT, entry)[0].relative_to(ROOT))
    folded = demon_parts.fold({entry: "вход\n", part: "часть\n", "scripts/x.sh": "чужой\n"})
    cases.check(f"{entry}: fold — часть внутри точки входа, чужой файл цел",
                {entry: "вход\nчасть\n", "scripts/x.sh": "чужой\n"}, folded)
    alone = {part: "часть\n"}
    cases.check(f"{entry}: fold без точки входа ничего не теряет", alone, demon_parts.fold(alone))


def judge_order(entry: str) -> None:
    gate = load("function_order", "check-function-before-definition.py")
    early = '    late_function "проба"\n'
    late = 'late_function() {\n    echo "$1"\n}\n'
    for name, first, second, expected in (("вызов выше определения — красный", early, late, 1),
                                          ("определение выше вызова — зелёный", late, early, 0)):
        with tempfile.TemporaryDirectory(prefix="demon-parts-") as tmp:
            root = Path(tmp)
            for rel, text in ((demon_parts.PARTS[entry].replace("*", "a"), first),
                              (demon_parts.PARTS[entry].replace("*", "b"), second)):
                (root / rel).parent.mkdir(parents=True, exist_ok=True)
                (root / rel).write_text(text, encoding="utf-8")
            (root / entry).parent.mkdir(parents=True, exist_ok=True)
            (root / entry).write_text("".join(
                f'source "$HARNESS_SCRIPTS/lib/{p.name}"\n' for p in demon_parts.parts_of(root, entry)), encoding="utf-8")
            gate.КОРЕНЬ = str(root)
            with contextlib.redirect_stdout(io.StringIO()):
                code = gate.main()
        cases.check(f"{entry}: {name}", expected, code)


def judge_selection(entry: str) -> None:
    select = selector()
    names = lambda path, **how: {row[0].name for row in select.run(ROOT, [path], not how, **how)}  # noqa: E731
    whole = names(entry)
    part = str(demon_parts.parts_of(ROOT, entry)[0].relative_to(ROOT))
    parts = [str(p.relative_to(ROOT)) for p in demon_parts.parts_of(ROOT, entry)]
    cases.check(f"{entry}: каждая часть приводит в выбор точку входа", [],
                [p for p in parts if demon_parts.entries_of([p]) != [entry]])
    cases.check(f"{entry}: точка входа выбирает проверки (пусто — судить нечего)", True, len(whole) > 0)
    cases.check(f"{entry}: правка {part} выбирает всё то же", [], sorted(whole - names(part)))
    if entry not in DOORLESS:
        judge_doors(entry, part, select)
    if entry in demon_parts.PY_PARTS:
        cases.check(f"{entry}: и при --прямые правка {part} выбирает всё то же", [],
                    sorted(names(entry, direct=True) - names(part, direct=True)))


def judge_doors(entry: str, part: str, select) -> None:
    name = re.escape(Path(entry).name)
    # Две записи двери: `${ПЕРЕМЕННАЯ:-…/имя}` и `os.environ.get("ПЕРЕМЕННАЯ") or … "имя"`.
    door = re.compile(r"^[^#\n]*(?:\$\{\w+:-[^}\n]*/" + name + r"[\"']?\}|environ\.get\(\s*[\"']\w+[\"']\s*"
                      r"(?:,|\)\s*or\b)[^#\n]*[\"'/]" + name + r"[\"'])", re.M)
    doored = set()
    for check in select.parse_checks((ROOT / select.GATES).read_text(encoding="utf-8")):
        own = select.check_file(check.words)
        if own and (ROOT / own).is_file() and door.search((ROOT / own).read_text(encoding="utf-8", errors="replace")):
            doored.add(check.name)
    unrun = io.StringIO()
    with contextlib.redirect_stderr(unrun):
        picked = {row[0].name for row in select.run(ROOT, [part], False, direct=True)}
    cases.check(f"{entry}: пробы с дверью подмены есть (пусто — судить нечего)", True, len(doored) > 0)
    cases.check(f"{entry}: правка {part} берёт пробы, чья дверь называет точку входа", [],
                sorted(name for name in doored - picked if name not in unrun.getvalue()))


def judge_public_build(entry: str) -> None:
    rules = yaml.safe_load((ROOT / "harness/config/public-build.yaml").read_text(encoding="utf-8"))
    wanted = {f"harness/{p.relative_to(ROOT)}" for p in demon_parts.parts_of(ROOT, entry)}
    listed = {name for name in rules["оставить"] if Path(name).match({**demon_parts.PARTS, **demon_parts.PY_PARTS}[entry])}
    cases.check(f"{entry}: каждая часть обязательна в публичной сборке, лишних нет", sorted(wanted), sorted(listed))


def judge_py_parts(entry: str) -> None:
    listed = demon_parts.loaded_parts(entry, (ROOT / entry).read_text(encoding="utf-8"))
    on_disk = sorted(p.relative_to(ROOT).as_posix() for p in demon_parts.parts_of(ROOT, entry))
    cases.check(f"{entry}: части на диске и в точке входа одни и те же", on_disk,
                sorted(listed))


def judge_py_missing_part(entry: str) -> None:
    silent = []
    parts = demon_parts.parts_of(ROOT, entry)
    with tempfile.TemporaryDirectory(prefix="demon-parts-") as tmp:
        stand = Path(tmp)
        shutil.copytree(HERE / "lib", stand / "scripts/lib", ignore=shutil.ignore_patterns("__pycache__"))
        (stand / entry).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(ROOT / entry, stand / entry)
        for neighbour in NEIGHBOURS:
            shutil.copy(HERE / neighbour, stand / "scripts")
        (stand / "harness").mkdir(exist_ok=True)
        (stand / "harness/panel").symlink_to(PANEL)
        env = {**os.environ, "HARNESS_INSTALL_CONF": str(stand / "нет.conf"), "LOG_DIR": str(stand)}
        for part in parts:
            moved = stand / "scripts/lib" / part.name
            moved.rename(moved.with_suffix(".снят"))
            done = subprocess.run([sys.executable, str(stand / entry), "--версия"], env=env,
                                  capture_output=True, text=True, timeout=60)
            if done.returncode in (0, CALM_CODE.get(entry, 0)) or part.name not in done.stderr or "раскладка" not in done.stderr:
                silent.append(f"{part.name}: код {done.returncode}, {done.stderr[-160:]!r}")
            moved.with_suffix(".снят").rename(moved)
    cases.check(f"{entry}: части есть (пусто — судить нечего)", True, len(parts) > 0)
    cases.check(f"{entry}: без части — отказ, и часть названа", [], silent)


def judge_py_mixed_build(entry: str) -> None:
    """Часть не той сборки: имя пропало для другой части при загрузке или уже на ходу."""
    part = "scripts/lib/updater_version.py"
    lib = HERE / "lib"
    with tempfile.TemporaryDirectory(prefix="demon-parts-") as tmp:
        stand = Path(tmp)
        shutil.copytree(lib, stand / "scripts/lib", ignore=shutil.ignore_patterns("__pycache__"))
        shutil.copy(ROOT / entry, stand / entry)
        whole = (stand / part).read_text(encoding="utf-8")
        rows = {part: (layout_manifest.git_blob(str(stand / part)), "scripts-sub")}
        (stand / layout_manifest.MANIFEST_NAME).write_text(
            layout_manifest.render(layout_manifest.Manifest("-", rows, {})), encoding="utf-8")
        env = {**os.environ, "HARNESS_INSTALL_CONF": str(stand / "нет.conf"), "LOG_DIR": str(stand),
               "HARNESS_STARTER": str(stand / "пакет")}
        for when, text in (("при загрузке", whole + "\nНОВОЕ = НЕТ_ТАКОГО_ИМЕНИ\n"),
                           ("на ходу", whole.replace("def версия_установки(", "def версия_иначе("))):
            cases.check(f"{entry}: стенд «{when}» отличается от целой сборки", True, text != whole)
            (stand / part).write_text(text, encoding="utf-8")
            done = subprocess.run([sys.executable, str(stand / entry), "--версия"], env=env,
                                  capture_output=True, text=True, timeout=60)
            said = done.stderr
            cases.check(f"{entry}: смесь сборок {when} — отказ словами: часть и команда, без трассы",
                        (1, True, True, False),
                        (done.returncode, part in said, f"bash {stand}/пакет/harness/razlozhit-harnes.sh" in said,
                         "Traceback" in said))


def judge_text_at() -> None:
    """Текст точки входа несёт каждую её часть; загрузчик, которого не узнать, — ошибка, а не текст без частей."""
    with tempfile.TemporaryDirectory(prefix="demon-parts-") as tmp:
        stand = Path(tmp)
        shutil.copytree(HERE / "lib", stand / "scripts/lib", ignore=shutil.ignore_patterns("__pycache__"))
        for entry in demon_parts.PACKAGE_PARTS:
            (stand / entry).write_text(f'source "$HERE/scripts/lib/{demon_parts.PACKAGE_LOADER}"\n', encoding="utf-8")
        for root, entries in ((ROOT, {**demon_parts.PARTS, **demon_parts.PY_PARTS}), (stand, demon_parts.PACKAGE_PARTS)):
            for entry in entries:
                text, parts = demon_parts.text_at(root / entry), demon_parts.parts_of(root, entry)
                lost = [p.name for p in parts if p.read_text(encoding="utf-8").strip() not in text]
                cases.check(f"{entry}: text_at несёт все части", (True, []), (len(parts) > 0, lost))
        for entry in demon_parts.PY_PARTS:
            (stand / entry).parent.mkdir(parents=True, exist_ok=True)
            source = (ROOT / entry).read_text(encoding="utf-8")
            (stand / entry).write_text(source.replace("\nfor _part", "\nfor _piece"), encoding="utf-8")
            try:
                said = f"молча отдан текст в {len(demon_parts.text_at(stand / entry))} знаков"
            except ValueError as trouble:
                said = "ошибка" if entry in str(trouble) else str(trouble)
            cases.check(f"{entry}: загрузчик не узнан — ошибка", "ошибка", said)


NEW_ENTRIES = {   # файл стенда: (текст, маска его частей или None)
    "scripts/new-tool.py": ('PARTS = ("one", "lost")\nfor _part in PARTS:\n'
                            '    exec((LIB / f"fresh_{_part}.py").read_text(), globals())\ndel _part\n',
                            "scripts/lib/fresh_*.py"),
    "scripts/texts-tool.py": ('PARTS = ("one",)\ntry:\n    TEXTS = {p: p.read_text() for p in (\n'
                              '        LIB / f"texts_tool_{part}.py" for part in PARTS)}\nexcept OSError:\n    raise\n'
                              'for _part, _text in TEXTS.items():\n    exec(_text, globals())\n',
                              "scripts/lib/texts_tool_*.py"),
    "scripts/new-door.sh": ('source "$SCRIPTS_REAL/lib/config.sh"\nsource "$SCRIPTS_REAL/lib/new_door_run.sh"\n',
                            "scripts/lib/new_door_*.sh"),
    "harness/demons/night-owl.sh": ('if true; then\n    source "$HARNESS_SCRIPTS/lib/owl_eyes.sh"\nfi\n',
                                    "scripts/lib/owl_*.sh"),
    # Часть зовёт библиотеку, чьё имя начато хвостом имени части: сама она от этого не точка входа.
    "scripts/lib/owl_eyes.sh": ('source "$HARNESS_SCRIPTS/lib/eyes_send.sh"\n', None),
    "scripts/words.py": ('PARTS = ("one",)\nfor part in PARTS:\n    print(f"words_{part}.py")\n', None),
    "scripts/quotes.py": ('TEXT = """\nPARTS = ("one",)\nfor part in PARTS:\n    exec(f"quotes_{part}.py")\n"""\n', None),
    "scripts/other.py": ('PARTS = ("one",)\nfor word in PARTS:\n    exec(word)\nprint(f"other_{NAME}.py")\n', None),
    "scripts/broken.py": ('PARTS = ("one",\nfor part in PARTS:\n    exec(part)\n', None),
    # Часть зовёт общую библиотеку, чьё имя начинается с её хвоста. Точки входа рядом нет: в пакете демоны лежат вне harness/demons.
    "scripts/lib/keeper_channel.sh": ('source "$HARNESS_SCRIPTS/lib/channel_common.sh"\n', None),
    "scripts/lib/door_fresh.sh": ('source "$HARNESS_SCRIPTS/lib/door_fresh_run.sh"\n', "scripts/lib/door_fresh_*.sh"),
    "scripts/calls.sh": ('source "$HARNESS_SCRIPTS/lib/release_mark.sh"\n# source "$SCRIPTS_REAL/lib/calls_run.sh"\n', None),
}


def judge_discovery() -> None:
    with tempfile.TemporaryDirectory(prefix="demon-parts-") as tmp:
        stand = Path(tmp).resolve()
        for name, (text, _) in {**NEW_ENTRIES, "scripts/lib/fresh_one.py": ("", None)}.items():
            (stand / name).parent.mkdir(parents=True, exist_ok=True)
            (stand / name).write_text(f"# стенд\n{text}", encoding="utf-8")
        shutil.copy(HERE / "lib/demon_parts.py", stand / "scripts/lib")
        shutil.copy(HERE / "lib/roots.py", stand / "scripts/lib")
        fresh = load("fresh_demon_parts", str(stand / "scripts/lib/demon_parts.py"))
        for kind, suffix, table in (("оболочка", ".sh", fresh.PARTS), ("Python", ".py", fresh.PY_PARTS)):
            wanted = {name: mask for name, (_, mask) in NEW_ENTRIES.items() if mask and name.endswith(suffix)}
            cases.check(f"новый разрез виден без записи в таблице, упоминание — не разрез: {kind}", wanted, table)
        entry = "scripts/new-tool.py"
        listed = fresh.loaded_parts(entry, NEW_ENTRIES[entry][0]) if entry in fresh.PY_PARTS else []
        cases.check("имя в PARTS без файла — пропавшая часть видна", ["scripts/lib/fresh_lost.py"],
                    [name for name in listed if not (stand / name).is_file()])


judge_discovery()
judge_text_at()
for entry in demon_parts.PY_PARTS:
    judge_py_parts(entry)
    # Сторож команд отвечает на негодную часть через свой вход: его судит hooks/test_guard_entry.py.
    if entry != GUARD:
        judge_py_missing_part(entry)
    judge_selection(entry)
judge_py_mixed_build("scripts/update.py")
for demon in demon_parts.PARTS:
    judge_sources(demon)
    judge_missing_part(demon)
    judge_fold(demon)
    judge_order(demon)
    judge_selection(demon)
judge_public_build("scripts/publish.sh")
judge_public_build(GUARD)
for library in DOOR_LIBS:
    judge_cut_part(library)
    judge_public_build(library)
print(f"ЧАСТИ ДЕМОНОВ: путей {cases.paths}, неудач {cases.failures}")
sys.exit(0 if cases.ok else 1)
