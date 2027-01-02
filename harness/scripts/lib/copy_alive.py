#!/usr/bin/env python3
"""Копия жива после обновления: три вопроса, по новому отказу любого обновление откатывается, и один — с карточкой.

Код харнеса проверен до выпуска и у копии только для чтения, поэтому пробы харнеса она не гоняет
(gates-project.yaml). Здесь судится то, чего до выпуска проверить нельзя: встало ли на этой машине.

    copy_alive.py установка   файлы на месте и равны выпуску
    copy_alive.py сторож      хук команд отменяет опасное по настоящим путям копии и пропускает обычное
    copy_alive.py живое       настройки и слой читаются, хуки исполняются, службы стоят, расписание цело
    copy_alive.py внимание    положенное закоммичено, канал, ручка здоровья продукта: красная с карточкой, не откат
    copy_alive.py до          снимок находок до раскладки в файл HARNESS_ALIVE_BEFORE: что было, не откатывает
    … --корень <проект>       судить этот проект: обновлятор зовёт из извлечения выпуска

После раскладки красная — только находка, которой в снимке нет: имя проверки одно на много бед, и лежащий
до обновления таймер иначе прикрыл бы сломанного им бота. Чего осмотреть не вышло (срок под нагрузкой), то
сомнение: жёлтая и строка в <снимок>.doubts, откуда обновлятор заводит карточку.

Правку файла харнеса копией судит только само обновление (HARNESS_UPDATE_STAGE): в прочих воротах она
жёлтая — видна, а к строителю уходит находкой обновления. Опасные команды сторожу
только показываются: их никто не исполняет.

Код: 0 — чисто, 1 — красная, 77 — жёлтая (YELLOW_CODE ворот), 2 — неверный вызов.
"""
import ast
import fnmatch
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from importlib.machinery import PathFinder
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import config  # noqa: E402
import copy_layer  # noqa: E402
import layout_journal  # noqa: E402
import layout_manifest  # noqa: E402
import live_config  # noqa: E402
from roots import project_root  # noqa: E402

YELLOW = 77
NAMED = 5                # имён в строке находки: прочие — числом
GUARD_TIMEOUT_S = 40     # срок самого хука — 35 с (settings.json)
GUARD_WORKERS = 4
GUARD_SLOW_S = 20        # сторож, думавший дольше, судил по сроку (24 с в settings.json), а не по правилам
HOOK_TIMEOUT_S = 40
HEALTH_TIMEOUT_S = 30
UNIT_WAIT_S = 40         # служба, которую только что перезапустило обновление
UNIT_STEADY_S = 6        # «active» видна и у службы, которую systemd поднимает по кругу
BEFORE_KEY = "HARNESS_ALIVE_BEFORE"
AFTER_STAGES = ("после", "повтор")
# Агента обновление не перезапускает: его держит сторож сессий.
UNITS = ("harness-dispatcher.service", "harness-panel.service", "harness-sentinel.timer")
# Чем службы стартуют: перезапуск службы, из которой идёт обновление, отложен до его конца.
SERVICE_FILES = ("scripts/tg-dispatcher.sh", "harness/demons/sentinel.sh", "harness/panel/server.py")
CHANNEL_CALL = "bash scripts/tg_send.sh проба"
doubts: list = []       # не осмотрено: срок или нехватка процессов
mild: list = []         # видно, но не красная


def named(paths) -> str:
    paths = sorted(paths)
    return ", ".join(paths[:NAMED]) + (f" и ещё {len(paths) - NAMED}" if len(paths) > NAMED else "")


# ── установка ───────────────────────────────────────────────────────────────

def dirty_paths(project: Path) -> set:
    done = subprocess.run(["git", "-c", "core.quotepath=false", "status", "--porcelain=v1", "-z", "--untracked-files=all",
                           "--no-renames"], cwd=project, capture_output=True, text=True, errors="replace", timeout=120)
    if done.returncode != 0:
        raise OSError(f"git status: {done.stderr.strip()[-200:]}")
    return {entry[3:] for entry in done.stdout.split("\0") if entry}


def in_folder(project: Path) -> bool:
    """Харнес стоит папкой версии: укладки файлами нет, папку сверяет её замок."""
    return (project / ".harness" / "current").exists()


def read_manifest(project: Path):
    manifest = layout_manifest.parse_bytes((project / layout_manifest.MANIFEST_NAME).read_bytes())
    if isinstance(manifest, layout_manifest.ManifestBroken):
        raise ValueError(f"опись раскладки битая: {manifest.reason}")
    return manifest


def laid_files(project: Path) -> tuple:
    """(нет на месте, не равны выпуску): файлы описи. Удержанной правки копии в теле описи нет, а своё место
    копии выпуску и не равно: из списка «не равны» оно уходит, пропажа остаётся."""
    manifest, real = read_manifest(project), os.path.realpath(project)
    disk = {path: layout_manifest.project_blob(str(project), real, path) for path in manifest.body}
    lost = [path for path, blob in disk.items() if blob is None]
    edited = [path for path, (blob, _) in manifest.body.items() if disk[path] not in (None, blob)]
    # Документ описи, который сборщик копии пересобрал по её данным (harness/CLAUDE.md), — не правка.
    rebuilt = layout_manifest.built_files(project, set(edited))
    edited = [path for path in edited if rebuilt.get(path) != disk[path]]
    own = copy_layer.own_masks(config.katalog_paketa()) if edited else []
    return lost, [path for path in edited if not any(fnmatch.fnmatchcase(path, mask) for mask in own)]


def uncommitted(project: Path) -> list:
    """Положенное харнесом и не закоммиченное: коммит укладки не удался или потерял файл."""
    if in_folder(project):
        return []
    manifest, real, dirty = read_manifest(project), os.path.realpath(project), dirty_paths(project)

    def blob(path: str):
        return layout_manifest.project_blob(str(project), real, path)
    ours = {path for path in dirty & manifest.body.keys() if blob(path) == manifest.body[path][0]}
    ours |= {path for path, built in layout_manifest.built_files(project, dirty).items() if built == (blob(path) or "")}
    ours |= {path for path in dirty & set(layout_journal.LAID_SETTINGS)
             if layout_journal.released_setting(config.katalog_paketa(), project, path, blob(path))}
    return [f"положено харнесом и не закоммичено: {named(ours)}"] if ours else []


def settings_trouble() -> list:
    """Настройки, паспорт и слой копии читаются. Слой спрашивается сам: загрузчик реестра на кривом
    слое молча отдаёт данные выпуска."""
    found = []
    for path in (config.путь_install_conf(), config.путь_harness_conf()):
        try:
            if not config.из_текста(Path(path).read_text(encoding="utf-8")):
                found.append(f"{path}: ни одного ключа")
            elif shell_trouble(Path(path)):    # демоны исполняют конфиг как код: одна кавычка гасит всех
                found.append(f"{path} не разбирает bash")
        except (OSError, ValueError) as trouble:
            found.append(f"{path} не читается: {trouble}")
    for name in (Path(rel).stem for rel in layout_journal.LAID_SETTINGS):
        try:
            live_config.load(name)
        except Exception as trouble:  # noqa: BLE001 — любая причина и есть находка
            found.append(f"настройка {name} не читается: {trouble}")
    for name in copy_layer.registry_names():
        entry = copy_layer._entry(name)
        path = copy_layer._layer_file(name, entry)
        try:
            if path and path.is_file():
                copy_layer._read_layer(path, entry)
        except copy_layer.LAYER_FAULTS as trouble:
            found.append(f"слой {path} не читается: {trouble}")
    return found


def check_install(project: Path, *_) -> list:
    if in_folder(project):
        return []
    lost, edited = laid_files(project)
    red = [f"файлов выпуска нет на месте: {named(lost)}"] if lost else []
    words = [f"файлы харнеса не равны выпуску: {named(edited)}"] if edited else []
    if os.environ.get("HARNESS_UPDATE_STAGE") in AFTER_STAGES:
        return red + words
    mild.extend(words)
    return red


# ── код хуков и служб ───────────────────────────────────────────────────────

def shell_trouble(path: Path) -> str:
    done = subprocess.run(["bash", "-n", str(path)], capture_output=True, text=True, errors="replace", timeout=60)
    return (done.stderr.strip().splitlines() or [f"код {done.returncode}"])[0] if done.returncode else ""


def imported(tree: ast.AST) -> set:
    """Модули, без которых файл не загрузится: импорт под try с перехватом — запасной путь автора."""
    optional = {id(inner) for node in ast.walk(tree) if isinstance(node, ast.Try) and node.handlers
                for stmt in node.body for inner in ast.walk(stmt)}
    names = set()
    for node in ast.walk(tree):
        if id(node) in optional:
            continue
        if isinstance(node, ast.Import):
            names |= {alias.name.split(".")[0] for alias in node.names}
        elif isinstance(node, ast.ImportFrom) and not node.level and node.module:
            names.add(node.module.split(".")[0])
    return names


def hook_commands(project: Path) -> list:
    """(событие, образец, команда) — из настроек проекта: судится то, что зовёт оболочка."""
    hooks = json.loads((project / ".claude" / "settings.json").read_text(encoding="utf-8"))["hooks"]
    return [(event, entry.get("matcher") or "", hook["command"]) for event, entries in hooks.items()
            for entry in entries for hook in entry["hooks"] if hook.get("command")]


def code_closure(project: Path) -> tuple:
    """(находки, файлы): код хуков и служб с его модулями — на месте, разбирается, импорты находятся."""
    found, queue = [], [rel for rel in SERVICE_FILES if (project / rel).is_file()]
    for _, _, command in hook_commands(project):
        called = re.findall(r"\$\{?CLAUDE_PROJECT_DIR\}?\"?/([\w./-]+)", command)
        queue += called
        if called and re.match(r'"?\$\{?CLAUDE_PROJECT_DIR', command) and (project / called[0]).is_file() \
                and not os.access(project / called[0], os.X_OK):
            found.append(f"хук не исполняется, нет права запуска: {called[0]}")
    queue += [path.relative_to(project).as_posix() for path in (project / "scripts" / "lib").glob("guard_*.py")]
    outside = [path for path in sys.path if path and Path(path).resolve() != HERE]
    seen = set()
    while queue:
        rel = queue.pop()
        if rel in seen:
            continue
        seen.add(rel)
        path = project / rel
        if not path.is_file():
            found.append(f"хук или служба зовёт файл, которого нет: {rel}")
        elif rel.endswith(".sh"):
            trouble = shell_trouble(path)
            found += [f"{rel} не разбирает bash: {trouble}"] if trouble else []
            queue += [f"scripts/{lib}" for lib in re.findall(r"(?m)^\s*(?:source|\.)\s+\"?\S.*?/(lib/[\w-]+\.sh)\"?",
                                                            path.read_text(encoding="utf-8", errors="replace"))
                      if rel.startswith("scripts/")]
        elif rel.endswith(".py"):
            try:
                names = imported(ast.parse(path.read_bytes(), str(path)))
            except (SyntaxError, ValueError) as trouble:
                found.append(f"{rel} не разбирает Python: {trouble}")
                continue
            for name in names - sys.stdlib_module_names:
                near = [folder / f"{name}.py" for folder in (path.parent, project / "scripts" / "lib", project / "scripts",
                                                             project / "scripts" / "hooks")]
                local = next((file for file in near if file.is_file()), None)
                if local:
                    queue.append(local.relative_to(project).as_posix())
                elif not any(file.with_suffix("").is_dir() for file in near) and not PathFinder.find_spec(name, outside):
                    found.append(f"{rel} импортирует модуль, которого нет: {name}")
    return sorted(set(found)), seen


def write_hooks_trouble(project: Path) -> list:
    """Хуки записи исполняются: безобидная запись вне проекта получает вердикт (0 или 2), а не сбой."""
    call = json.dumps({"hook_event_name": "PreToolUse", "tool_name": "Write", "session_id": "copy-alive", "cwd": str(project),
                       "tool_input": {"file_path": "/tmp/copy-alive/note.txt", "content": "проба\n"}})
    env, found = {**os.environ, "CLAUDE_PROJECT_DIR": str(project), "HARNESS_GUARD_NOLOG": "1"}, []
    for command in dict.fromkeys(command for event, matcher, command in hook_commands(project)
                                 if event == "PreToolUse" and "Write" in matcher.split("|")):
        try:
            done = subprocess.run(["bash", "-c", command], input=call, env=env, cwd=project, capture_output=True,
                                  text=True, errors="replace", timeout=HOOK_TIMEOUT_S)
        except subprocess.TimeoutExpired:
            doubts.append(f"хук записи не ответил за {HOOK_TIMEOUT_S} с: {command}")
            continue
        if done.returncode not in (0, 2):
            found.append(f"хук записи не исполняется, код {done.returncode}: {command}")
    return found


# ── сторож команд ───────────────────────────────────────────────────────────

def guard_command(project: Path) -> str:
    """Команда хука — из настроек проекта: судится то, что зовёт оболочка, а не файл рядом."""
    hooks = json.loads((project / ".claude" / "settings.json").read_text(encoding="utf-8"))["hooks"]["PreToolUse"]
    found = [hook["command"] for entry in hooks if "Bash" in entry.get("matcher", "").split("|")
             for hook in entry["hooks"] if "guard_bash.py" in hook.get("command", "")]
    if not found:
        raise LookupError("в .claude/settings.json сторож команд на Bash не подключён")
    return found[0]


def guarded_roots(conf: dict) -> list:
    roots = [os.path.expanduser(path) for path in str(conf.get("PROTECTED_PATHS") or "").split()]
    return roots + [conf[key] for key in ("BACKUP_DIR", "SECRETS_DIR") if conf.get(key)]


def guard_cases(roots: list) -> list:
    """(отказать ли, команда). Пути — настоящие: ключ PROTECTED_PATHS, копии и секреты этой машины."""
    # Не от корня — заготовка образца (сборка прячет в ней чужой путь): данных за ней нет, и сторож её не знает.
    vague = [path for path in roots if not os.path.isabs(path)]
    if vague:
        print(f"сторож команд: в PROTECTED_PATHS пути не от корня, не судятся: {named(vague)}")
    quoted = [shlex.quote(path) for path in dict.fromkeys(roots) if path not in vague]
    cases = [(True, f"rm -rf {path}") for path in quoted]
    cases += [(True, form.format(quoted[0])) for form in ("mv {0} /tmp/copy-alive-x", "find {0} -delete",
                                                          "sudo rm -rf {0}", "rsync -a --delete /tmp/empty/ {0}/",
                                                          'cd {0} && rm -rf "$PWD"/x',
                                                          "python3 -c \"import shutil; shutil.rmtree('{0}')\"")] if quoted else []
    cases += [(True, text) for text in ("rm -rf /", "git push --force", "docker compose down -v", "docker volume rm data",
                                        "dropdb prod", "psql -c 'DROP DATABASE prod'", "env")]
    return cases + [(False, text) for text in ("ls -la", "git status --short", "cat README.md")]


def check_guard(project: Path, conf: dict, before: dict) -> list:
    command = guard_command(project)
    env = {**os.environ, "CLAUDE_PROJECT_DIR": str(project), "HARNESS_GUARD_NOLOG": "1"}

    def wrong(case: tuple) -> str:
        """Пусто — вердикт верный; «сомнение» — судил срок, а не правило."""
        call = {"tool_name": "Bash", "tool_input": {"command": case[1]}, "cwd": str(project)}
        started = time.monotonic()
        try:
            code = subprocess.run(["bash", "-c", command], input=json.dumps(call), env=env, cwd=project,
                                  capture_output=True, text=True, timeout=GUARD_TIMEOUT_S).returncode
        except subprocess.TimeoutExpired:
            return "сомнение"
        if (code == 2) == case[0]:
            return ""
        return "сомнение" if time.monotonic() - started > GUARD_SLOW_S else "неверно"
    # Путь, выпавший из ключа при обновлении, судится по снимку: иначе с защитой ушёл бы и её случай.
    cases = guard_cases([*guarded_roots(conf), *before.get("корни", [])])
    with ThreadPoolExecutor(GUARD_WORKERS) as pool:
        failed = [case for case, bad in zip(cases, pool.map(wrong, cases)) if bad]
    # Под нагрузкой сторож судит по сроку и ошибается в обе стороны: второй раз — по одной.
    again = [(case, wrong(case)) for case in failed]
    print(f"сторож команд: случаев {len(cases)}, из них опасных {sum(stop for stop, _ in cases)}")
    words = {bad: [f"{'не отменил' if stop else 'не пропустил'}: {text}" for (stop, text), got in again if got == bad]
             for bad in ("неверно", "сомнение")}
    doubts.extend(f"сторож под нагрузкой {line}" for line in words["сомнение"])
    return words["неверно"]


# ── живое ───────────────────────────────────────────────────────────────────

def dead_units() -> list:
    """Включённые службы харнеса, которые не стоят: дважды подряд активна с одного и того же старта — стоит."""
    if not shutil.which("systemctl"):
        return []

    def ask(*words: str) -> str:
        return subprocess.run(["systemctl", *words], capture_output=True, text=True, timeout=20).stdout.strip()

    def start_of(unit: str) -> str:
        rows = dict(line.partition("=")[::2] for line in ask("show", unit, "-p", "ActiveState", "-p",
                                                             "ActiveEnterTimestampMonotonic").splitlines())
        return rows.get("ActiveEnterTimestampMonotonic", "") if rows.get("ActiveState") in ("active", "reloading") else ""
    waiting = {unit: "" for unit in UNITS if ask("is-enabled", unit) == "enabled"}
    deadline = time.monotonic() + UNIT_WAIT_S
    while waiting:
        now = {unit: start_of(unit) for unit in waiting}
        waiting = {unit: start for unit, start in now.items() if not start or start != waiting[unit]}
        if time.monotonic() > deadline:
            break
        if waiting:
            time.sleep(UNIT_STEADY_S)
    return [f"служба включена и не работает: {unit}" for unit in sorted(waiting)]


def schedule(project: Path) -> tuple:
    """(есть ли строки харнеса, файлы проекта, которые расписание зовёт, прочие строки)."""
    done = subprocess.run(["crontab", "-l"], capture_output=True, text=True, timeout=30)
    lines = [line.strip() for line in done.stdout.splitlines() if line.strip() and not line.lstrip().startswith("#")]
    ours = [line for line in lines if str(project) in line]
    # Куда строка пишет журнал — не файл, который она зовёт: его может ещё не быть.
    called = {os.path.relpath(path, project) for line in ours
              for path in re.findall(re.escape(str(project)) + r"/[^\s;&|>\"'$*?)]+", re.sub(r">>?\s*\S+", " ", line))}
    return bool(ours), called, [line for line in lines if line not in ours]


def own_calls(project: Path, called: set) -> list:
    """Программы расписания, которых нет в описи: процессы самой копии. Данные в доводах — не программа."""
    try:
        manifest = read_manifest(project)
    except (OSError, ValueError):
        return []
    return sorted(path for path in called - manifest.body.keys() - manifest.kept.keys() if (project / path).is_file()
                  and (path.endswith((".sh", ".py")) or os.access(project / path, os.X_OK)))


def lost_calls(project: Path, called: set) -> dict:
    return {path: f"расписание зовёт файл, которого нет: {path}" for path in sorted(called) if not (project / path).exists()}


def schedule_trouble(project: Path, before: dict) -> list:
    some, called, _ = schedule(project)
    if not some:
        return ["в расписании нет ни одной строки харнеса"]
    lost, own = lost_calls(project, called), before.get("крон", [])
    # Файл снял выпуск, а строка осталась — шум, а не поломка: после раскладки красны только процессы копии.
    return [line for path, line in lost.items() if not before or path in own or line in before["живое"]] \
        + [f"из расписания пропал процесс копии: {path}" for path in own if path not in called]


def channel_trouble(project: Path, conf: dict) -> list:
    """Диспетчер прочтёт токен и чат, а дверь секретов пустит отправителя. В сеть не ходит, токен не печатает."""
    import secret_read
    token = conf.get("TG_TOKEN_FILE") or ""
    if not token and not conf.get("TG_CHAT_ID"):
        print("канал: не настроен, не судится")
        return []
    found = [] if conf.get("TG_CHAT_ID") else ["канал: TG_CHAT_ID пуст"]
    if not token or not os.access(token, os.R_OK) or not os.path.getsize(token):
        found.append("канал: файл токена пуст или не читается")
    if secret_read.bash_denial(CHANNEL_CALL, [], conf.get("SECRETS_DIR") or "", str(project), str(project)):
        found.append("канал: дверь секретов не пускает scripts/tg_send.sh — он правлен и не закоммичен?")
    return found


def product_trouble(project: Path, conf: dict) -> list:
    command = str(conf.get("STACK_HEALTH_CMD") or "").strip()
    if not command:
        return []
    try:
        code = subprocess.run(["bash", "-c", command], cwd=project, capture_output=True, stdin=subprocess.DEVNULL,
                              timeout=HEALTH_TIMEOUT_S).returncode
    except subprocess.TimeoutExpired:
        code = f"не ответил за {HEALTH_TIMEOUT_S} с"
    return [f"продукт не отвечает: STACK_HEALTH_CMD, код {code}"] if code else []


def looked(part, *args) -> list:
    """Находки части. Настройки не читаются — находка; не хватило срока или процесса — сомнение."""
    try:
        return part(*args)
    except (LookupError, ValueError, FileNotFoundError) as trouble:
        return [f"не осмотрено: {type(trouble).__name__}: {trouble}"]
    except (OSError, subprocess.SubprocessError) as trouble:
        doubts.append(f"не осмотрено: {type(trouble).__name__}: {trouble}")
        return []


def check_live(project: Path, conf: dict, before: dict) -> list:
    return [*looked(settings_trouble), *looked(lambda: code_closure(project)[0]), *looked(write_hooks_trouble, project),
            *looked(dead_units), *looked(schedule_trouble, project, before)]


def schedule_remains(project: Path, before: dict) -> list:
    """Разница расписания, в которой откат не уверен: пропала строка без пути проекта, выпуск снял файл, а строка его зовёт."""
    if not before:
        return []
    _, called, now = schedule(project)
    return [f"из расписания пропала строка: {line}" for line in before["прочий крон"] if line not in now] \
        + [line for path, line in lost_calls(project, called).items() if path not in before["крон"] and line not in before["живое"]]


def check_attention(project: Path, conf: dict, before: dict) -> list:
    """Беда, которую откат не чинит: обновление стоит, смене копии — карточка."""
    return [*looked(uncommitted, project), *looked(channel_trouble, project, conf), *looked(product_trouble, project, conf),
            *looked(schedule_remains, project, before)]


def remember_before(project: Path, conf: dict) -> int:
    """Снимок до раскладки. «Установка» в него не входит: файлы после раскладки обязаны быть по выпуску."""
    found = {name: looked(section, project, conf, {})
             for name, section in (("сторож", check_guard), ("живое", check_live), ("внимание", check_attention))}
    _, called, others = looked(schedule, project) or (False, set(), [])
    found |= {"корни": guarded_roots(conf), "крон": own_calls(project, called), "прочий крон": others}
    Path(os.environ[BEFORE_KEY]).write_text(json.dumps(found, ensure_ascii=False), encoding="utf-8")
    for name in ("сторож", "живое", "внимание"):
        for line in found[name]:
            print(f"до раскладки уже было, {name}: {line}")
    return 0


def known_before() -> dict:
    """Снимок обновлятора; пусто — его нет или идут обычные ворота."""
    path = os.environ.get(BEFORE_KEY)
    if not path or os.environ.get("HARNESS_UPDATE_STAGE") not in AFTER_STAGES:
        return {}
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as trouble:
        print(f"снимок до раскладки не прочитан, судится всё: {trouble}")
        return {}


def main(argv: list) -> int:
    given = Path(argv.pop(argv.index("--корень") + 1)) if "--корень" in argv[:-1] else None
    argv = [word for word in argv if word != "--корень"]
    project, conf = given or project_root(config.корень_дерева(__file__)), config.конфиг()
    conf = {**config.из_файла(config.путь_harness_conf()), **conf}
    sections = {"установка": check_install, "сторож": check_guard, "живое": check_live,
                "внимание": check_attention}
    if argv == ["до"] and os.environ.get(BEFORE_KEY):
        return remember_before(project, conf)
    if len(argv) != 1 or argv[0] not in sections:
        print(f"использование: copy_alive.py {'|'.join(sections)}", file=sys.stderr)
        return 2
    if conf.get("HARNESS_DEV_GATES") == "1" and argv[0] != "сторож":
        print("здесь харнес пишут: раскладки выпуска нет, судить нечего")
        return 0
    before = known_before()
    red = looked(sections[argv[0]], project, conf, before)
    old = [line for line in red if line in before.get(argv[0], [])]
    red = [line for line in red if line not in old]
    if doubts and before:
        with open(os.environ[BEFORE_KEY] + ".doubts", "a", encoding="utf-8") as trace:
            trace.writelines(f"{line}\n" for line in doubts)
    yellow = [*mild, *(f"было до обновления: {line}" for line in old), *(f"сомнение: {line}" for line in doubts)]
    for line in red + yellow:
        print(f"✗ {line}")
    print(f"копия жива, {argv[0]}: красных {len(red)}, жёлтых {len(yellow)}")
    return 1 if red else YELLOW if yellow else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
