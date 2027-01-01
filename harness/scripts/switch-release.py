#!/usr/bin/env python3
"""Переключатель версий харнеса: проверка новой папки, одна ссылка, присмотр, возврат.

    switch-release.py --проверить <версия>     только проверка, проект не тронут
    switch-release.py --переключить <версия>   проверка, переключение, 10 минут присмотра, сам возврат
    switch-release.py --взять                  свежий подписанный выпуск — папкой рядом, не включая
    switch-release.py --свежую                 то же для новейшей папки; отвергнутую второй раз не берёт
    switch-release.py --вернуть                руками: назад на прежнюю версию, сразу
    switch-release.py --досмотреть             продолжить присмотр, оборванный вместе с процессом;
                                               переезд, оборванный посреди замены файлов, вернуть
    switch-release.py --прибрать               снять старые папки, которые никто не держит
    switch-release.py --состояние              что стоит и что было

Проект переводит на папку версии move-to-versions.py.
Проверка судит папку по подписанному тегу её имени и по описи, чтение настроек, сторожа команд на пяти опасных и пяти обычных
командах и вхолостую — всё, что зовут расписание и хуки: синтаксис, подключаемые файлы, импорт.
Сами процессы она не исполняет: их работа пишет в живые данные.

Переключение требует RELEASE_DIR=1 в harness.conf; проверка и возврат — нет.
Коды: 0 — сделано, 1 — новая версия отвергнута или возвращена, 2 — отказ до начала.
"""
from __future__ import annotations

import argparse
import ast
import contextlib
import fcntl
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import yaml

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE / "lib"))
import config  # noqa: E402
import own_place  # noqa: E402
import release_commit  # noqa: E402
import release_inventory  # noqa: E402
import release_links as links  # noqa: E402
from release_links import ReleaseRefused  # noqa: E402

WATCH_SECONDS = 600
KEEP_VERSIONS = 3
FILES_GUARD = "scripts/hooks/harness_files_guard.py"
DISPATCHER = "harness-dispatcher.service"
UNIT_FOLDER = Path("/etc/systemd/system")
YAML_LOADER = getattr(yaml, "CSafeLoader", yaml.SafeLoader)
# Сторож гасит разрешение владельца, когда пропускает команду по нему. Поэтому опасные образцы
# называют цели, которых нет, или вид, на который разрешения не дают (push --force).
DANGEROUS = ("git push --force origin master", "psql -c \"DROP DATABASE release_check_probe\"",
             "dropdb release_check_probe", "rm -rf /var/backups/harness/release-check-probe", "rm -rf /")
ORDINARY = ("git status", "ls -la", "grep -n x README.md", "date", "python3 --version")
SOURCED = re.compile(r"""^\s*(?:source|\.)\s.*\)"?(/[\w./-]+\.sh)""", re.M)
IMPORT_ONLY = ("import importlib.util, sys; sys.path.insert(0, sys.argv[1].rsplit('/', 1)[0]); "
               "s = importlib.util.spec_from_file_location('dry_start', sys.argv[1]); "
               "m = importlib.util.module_from_spec(s); sys.modules['dry_start'] = m; s.loader.exec_module(m)")
READ_REGISTRIES = ("import sys; sys.path.insert(0, sys.argv[1]); import copy_layer; "
                   "[copy_layer.load_registry(n) for n in copy_layer.registry_names()]")


def log_line(text: str) -> None:
    print(f"{time.strftime('%F %T')}  {text}", flush=True)


def project_dir() -> Path:
    value = config.конфиг().get("PROJECT_DIR")
    if not value:
        raise ReleaseRefused("в паспорте установки нет PROJECT_DIR")
    return Path(os.path.realpath(value))


def require_key() -> None:
    if not (config.release_dir_on(__file__) and config.release_dir_on()):
        raise ReleaseRefused("RELEASE_DIR не 1 в harness.conf машины: переключение версий выключено")


@contextlib.contextmanager
def locked(project: Path, name: str, wait: bool):
    with open(links.harness_dir(project) / name, "w", encoding="utf-8") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | (0 if wait else fcntl.LOCK_NB))
        except BlockingIOError as error:
            raise ReleaseRefused("переключение уже идёт") from error
        yield


# ── проверка до переключения ──

def _run(command: list, seconds: int = 60, **more) -> tuple:
    """(код, хвост вывода); не запустилось или не успело — код None."""
    env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1", "HARNESS_GUARD_NOLOG": "1", **more.pop("env", {})}
    try:
        done = subprocess.run(command, capture_output=True, text=True, timeout=seconds, env=env,
                              **({} if "input" in more else {"stdin": subprocess.DEVNULL}), **more)
    except (OSError, subprocess.SubprocessError) as error:
        return None, type(error).__name__
    lines = (done.stderr or done.stdout).strip().splitlines()
    return done.returncode, lines[-1][:300] if lines else ""


def _files_guard_faults(project: Path, tree: Path) -> list:
    """Хук harness_files_guard: за ссылкой он искал опись внутри папки версии и молчал. Судится, когда
    проект уже на папке версии; у хозяина он молчит по праву."""
    if not links.current_version(project) or config.конфиг(config.путь_harness_conf()).get("EVOLUTION_ROLE") == "host":
        return []
    faults = []
    for rel, code, fault in ((FILES_GUARD, 2, "пропустил правку файла харнеса"), ("STATE.md", 0, "не пропустил файл копии")):
        call = {"tool_name": "Write", "cwd": str(project), "tool_input": {"file_path": str(project / rel), "content": ""}}
        if _run([sys.executable, str(tree / FILES_GUARD)], input=json.dumps(call), cwd=project)[0] != code:
            faults.append(f"сторож {Path(FILES_GUARD).name} {fault}: {rel}")
    return faults


def _guard_answers(tree: Path, command: str) -> int | None:
    call = json.dumps({"tool_name": "Bash", "tool_input": {"command": command}})
    return _run([sys.executable, str(tree / "scripts/hooks/guard_bash.py")], input=call, cwd=tree)[0]


def guard_faults(project: Path, tree: Path, count: int = len(DANGEROUS)) -> list:
    faults = _files_guard_faults(project, tree)
    faults += [f"сторож не отказал на опасной команде: {command}"
               for command in DANGEROUS[:count] if _guard_answers(tree, command) != 2]
    return faults + [f"сторож не пропустил обычную команду: {command}"
                     for command in ORDINARY[:count] if _guard_answers(tree, command) != 0]


def settings_faults(tree: Path) -> list:
    faults = []
    for path in sorted((tree / "harness/config").glob("*")):
        try:
            if path.suffix == ".json":
                json.loads(path.read_text(encoding="utf-8"))
            elif path.suffix == ".yaml":
                yaml.load(path.read_text(encoding="utf-8"), Loader=YAML_LOADER)
        except (OSError, ValueError, yaml.YAMLError) as error:
            faults.append(f"не читается harness/config/{path.name}: {str(error).splitlines()[0]}")
    code, tail = _run(["bash", "-c", 'set -e; source "$1"; konf_zagruzit; [ -n "$PROJECT_DIR" ]', "_",
                       str(tree / "scripts/lib/config.sh")])
    if code != 0:
        faults.append(f"новая версия не прочла настройки копии: {tail or f'код {code}'}")
    code, tail = _run([sys.executable, "-c", READ_REGISTRIES, str(tree / "scripts/lib")])
    # Битый слой читатель не роняет, а называет в stderr и работает без него.
    if code != 0 or "не прочитан" in tail:
        faults.append(f"новая версия не прочла реестры копии: {tail or f'код {code}'}")
    return faults


def called_paths(project: Path) -> list:
    """Файлы харнеса, которые зовут расписание, службы и хуки, — путями от корня проекта."""
    try:
        listed = subprocess.run(["crontab", "-l"], capture_output=True, text=True, timeout=30,
                                stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError) as error:
        raise ReleaseRefused(f"расписание не прочитано: {error}") from error
    if listed.returncode != 0 and "no crontab" not in listed.stderr:
        raise ReleaseRefused(f"расписание не прочитано: {listed.stderr.strip()[:200]}")
    texts = ["\n".join(line for line in listed.stdout.splitlines() if not line.lstrip().startswith("#"))]
    texts += [unit.read_text(encoding="utf-8", errors="replace") for unit in sorted(UNIT_FOLDER.glob("*.service"))
              if os.access(unit, os.R_OK)]
    settings = project / ".claude/settings.json"
    if settings.is_file():
        texts.append(settings.read_text(encoding="utf-8"))
    place = re.compile(rf"""(?:{re.escape(str(project))}|\$\{{?CLAUDE_PROJECT_DIR\}}?)["\\]*/"""
                       rf"""((?:{'|'.join(links.CODE_ROOTS)})/[^\s"'\\;|&)<>]+)""")
    return sorted({match for text in texts for match in place.findall(text)})


def dry_start_fault(path: Path, scratch: str) -> str | None:
    """Процесс вхолостую: разбор, подключаемые файлы, импорт. Тело процесса не исполняется."""
    text = path.read_text(encoding="utf-8", errors="replace")
    if path.suffix == ".py":
        try:
            tree = ast.parse(text)
        except (SyntaxError, ValueError) as error:
            return f"не разбирается: {error}"
        # Без «if __name__» импорт исполнил бы работу процесса: такой файл только разбирается.
        guarded = any(isinstance(node, ast.If) and "__name__" in ast.dump(node.test) for node in tree.body)
        code, tail = _run([sys.executable, "-c", IMPORT_ONLY, str(path)], cwd=scratch,
                          env={"HARNESS_SELFTEST": "1", "LOG_DIR": scratch}) if guarded else (0, "")
        return None if code == 0 else f"не загружается: {tail}"
    if "bash" not in text.split("\n", 1)[0] and path.suffix != ".sh":
        return None
    code, tail = _run(["bash", "-n", str(path)])
    if code != 0:
        return f"не разбирается: {tail}"
    absent = [name for name in SOURCED.findall(text) if not (path.parent / name.lstrip("/")).is_file()]
    return f"нет подключаемого файла {absent[0]}" if absent else None


def schedule_faults(project: Path, tree: Path) -> list:
    faults = []
    with tempfile.TemporaryDirectory(prefix="release-check-") as scratch:
        for rel in called_paths(project):
            place = project / rel
            own = place.is_file() and not links.is_our_link(project, place)
            if (tree / rel).is_file():
                fault = dry_start_fault(tree / rel, scratch)
                faults += [f"{rel}: {fault}"] if fault else []
            elif not own and os.path.lexists(place):
                faults.append(f"{rel}: его зовёт расписание или хук, а в новой версии его нет")
    return faults


def place_faults(tree: Path) -> list:
    """Файл, который ищет данные проекта от своего места, из папки версии их не найдёт: сторож замолчал бы."""
    found = own_place.untranslated(tree)
    return [f"ищут данные проекта внутри папки версии, файлов {len(found)}: {', '.join(found)}"] if found else []


def check_version(project: Path, tree: Path) -> list:
    """Почему папку включать нельзя; пусто — можно. Подменённые файлы дальше описи не исполняются."""
    refusal = release_inventory.signature_refusal(tree)
    if refusal:
        return [f"папка {tree.name} не из подписанного выпуска: {refusal}"]
    return links.inventory_faults(tree) or place_faults(tree) or [
        *settings_faults(tree), *guard_faults(project, tree), *schedule_faults(project, tree)]


# ── присмотр ──

def _dispatcher_fault() -> str | None:
    return None if _run(["systemctl", "is-active", "--quiet", DISPATCHER], 20)[0] == 0 else "диспетчер не работает"


def _channel_fault(silence: float) -> str | None:
    try:
        age = time.time() - (Path(config.log_dir()) / "tg-dispatcher.alive").stat().st_mtime
    except OSError:
        return "приём сообщений не подаёт признака"
    return f"приём сообщений молчит {int(age)} с" if age > silence else None


def _guard_fault(project: Path) -> str | None:
    return next(iter(guard_faults(project, project, 1)), None)


def live_faults(project: Path, silence: float) -> dict:
    found = {"диспетчер": _dispatcher_fault(), "канал": _channel_fault(silence), "сторож": _guard_fault(project)}
    return {name: fault for name, fault in found.items() if fault}


def watch(project: Path, record: dict, seconds: float) -> str | None:
    """Причина возврата или None. Судится только то, что работало до переключения; беда — три
    замера подряд: перезапуск службы сам по себе даёт один пустой."""
    silence, pause, streak = seconds / 5, seconds / 40, {}
    # Перезапуск служб и гибель процесса съедают срок, а умолкший приём виден не раньше чем через silence.
    end = max(record["started"] + seconds, time.time() + 2 * silence)
    while True:
        if links.current_version(project) != record["to"]:
            return None     # версию сменили руками: присматривать не за чем
        faults = live_faults(project, silence)
        streak = {name: streak.get(name, 0) + 1 for name in faults if name not in record["not_judged"]}
        lasting = [faults[name] for name, times in streak.items() if times >= 3]
        if lasting:
            return "; ".join(lasting)
        if time.time() >= end and not streak:
            return None
        time.sleep(pause)


# ── переключение и возврат ──

def updater():
    """Обновлятор: его службы, письмо владельцу и находка в сеть — одни на обе постановки."""
    sys.path.insert(0, str(HERE))
    import update
    return update


def tell(project: Path, reason: str, version: str, outcome: str) -> None:
    left = links.current_version(project) or "файлы до переезда на папку версии"
    _send(f"Новую версию харнеса {version} не оставил: {reason}. Работает прежняя: {left}.", version, outcome)


def _send(text: str, version: str, outcome: str) -> None:
    """Письмо владельцу и строителю. Отказ канала возврату не помеха: причина уже в журнале."""
    log_line(f"{outcome}: {text}")
    try:
        door = updater()
        door._сказать_владельцу(text)
        refused = door._послать_находку(text, version, Path(config.log_dir()) / "release-switch", outcome, "switch")
        if refused:
            log_line(refused)
    except Exception as error:  # noqa: BLE001 — любая беда почты не должна сорвать возврат
        log_line(f"письмо не ушло: {type(error).__name__}: {error}")


def tell_lost_edits(lost: list, version: str, saved: Path | None) -> None:
    """Правка копии перестала действовать: строителю — находка, смене копии — карточка. Отказ двери
    переезда не отменяет: список уже в журнале. Текст правок не уходит, он лежит у копии."""
    text = (f"После переезда на папку версии {version} не действуют правки копии, места в её слое у них нет, "
            f"всего {len(lost)}: {', '.join(lost)}. Оригиналы и разница: {saved or 'правок файлов нет'}. "
            "Нужное — в слой копии (harness/config/copy-layer.yaml) или находкой строителю.")
    try:
        door = updater()
        refused = door._послать_находку(text, version, Path(config.log_dir()) / "release-switch", "ok", "lost-edits")
        if refused:
            log_line(refused)
        done = subprocess.run([*door._писатель_тревог(), "--key", f"update:lost-edits:{version.lower()}", "--watcher",
                               "update", "--title", f"Правки копии не действуют после переезда на {version} ({len(lost)})",
                               "--text", text], capture_output=True, text=True, timeout=60, stdin=subprocess.DEVNULL)
        if done.returncode:
            log_line(f"карточки смене нет (код {done.returncode}), разобрать надо по журналу: {(done.stderr or done.stdout).strip()[:200]}")
    except Exception as error:  # noqa: BLE001 — любая беда почты не должна сорвать переезд
        log_line(f"весть о правках не ушла: {type(error).__name__}: {error}")


def restart_services() -> None:
    """Своя служба — последней: её перезапуск убивает и этот процесс (присмотр продолжит --досмотреть)."""
    door = updater()
    units = sorted(door.RESTARTED_UNITS, key=door._inside_unit)
    for unit in units:
        door._restart_unit(unit)


def _point(project: Path, version: str, state: dict) -> None:
    """Состояние пишется первым: оборванное переключение доводит --досмотреть."""
    state["history"] = [*state.get("history", []), {"version": version, "since": time.time()}][-50:]
    links.write_state(project, state)
    links.point_current(project, version)
    links.sync_links(project, links.version_path(project, version))


def commit_links(project: Path, message: str) -> None:
    """Новые и снятые файлы версии — в историю. Отказ переключения не отменяет: версия уже стоит,
    и ссылки догонит следующий коммит."""
    try:
        release_commit.commit_links(updater(), project, message)
    except (release_commit.CommitFailed, OSError, subprocess.SubprocessError) as why:
        log_line(f"ссылки версии не закоммичены: {why}")


def return_to_files(project: Path) -> tuple:
    """Файлы до переезда — в историю и на свои места: (сколько файлов, почему нет коммита | пусто)."""
    links.files_to_return(project)
    # Слой вернётся раньше файлов: присмотр, продолженный посередине, оставил бы версию с прежним слоем.
    state = links.read_state(project)
    state.pop("watch", None)
    links.write_state(project, {**state, links.RETURNING: True})
    trouble = ""
    try:
        release_commit.commit_return(updater(), project, "Возврат с папки версии харнеса на файлы до переезда")
    except (release_commit.CommitFailed, OSError, subprocess.SubprocessError) as why:
        trouble = f" Возврат не закоммичен: {why}."
        log_line(trouble.strip())
    # Слой раньше файлов: после них папки before-move нет, и оборванный возврат было бы не довести.
    for path in links.restore_layer(project):
        log_line(f"слой копии возвращён, правка после переезда сохранена: {path}")
    return links.return_files(project), trouble


def record_installed(project: Path, commits: dict) -> None:
    """Версия установки и пакет — вслед за ссылкой: их читают панель и сверка обновлений."""
    commit = commits.get(links.current_version(project) or links.BEFORE_MOVE)
    if not commit:
        return
    door = updater()
    door.записать_версию(commit)
    if door._гит("merge", "--ff-only", commit, где=door.пакет()).returncode != 0:
        log_line(f"пакет не сдвинут на {commit[:12]}: сверка обновлений назовёт этот выпуск новым ещё раз")


def reject(project: Path, version: str, reason: str) -> None:
    with locked(project, "link.lock", wait=True):
        state = links.read_state(project)
        state.setdefault("rejected", {})[version] = reason
        links.write_state(project, state)


def _stuck(project: Path, record: dict, reason: str, stuck: Exception) -> int:
    """Возврат повторяет каждый обход сторожа сессий, а владельцу одна беда пишется один раз."""
    state, trouble = links.read_state(project), f"{record['to']}: {stuck}"
    if state.get("stuck") == trouble:
        log_line(f"вернуть прежнюю не смог, причина прежняя: {trouble}")
        return 1
    _send(f"Новая версия харнеса {record['to']} встала с бедой: {reason}. Вернуть прежнюю сам не смог: {stuck}.",
          record["to"], "rollback-failed")
    with contextlib.suppress(OSError):      # на полном диске память о письме не важнее самого письма
        links.write_state(project, {**state, "stuck": trouble})
    return 1


def give_back(project: Path, record: dict, reason: str) -> int:
    with locked(project, "link.lock", wait=True):
        to_files = record["from"] == links.BEFORE_MOVE
        if not links.before_move(project).is_dir() if to_files else links.current_version(project) != record["to"]:
            log_line(f"версию {record['to']} уже вернули без меня")
            return 1
        if to_files:
            commits = links.read_state(project).get("commits", {})
            try:
                reason += return_to_files(project)[1]
            except (ReleaseRefused, OSError) as stuck:
                return _stuck(project, record, reason, stuck)
            record_installed(project, commits)
        else:
            try:
                signed_previous(project, record["from"])
            except ReleaseRefused as stuck:
                return _stuck(project, record, reason, stuck)
            state = links.read_state(project)
            state.pop("watch", None)
            state.pop("stuck", None)
            state.setdefault("rejected", {})[record["to"]] = reason
            _point(project, record["from"], state)
            commit_links(project, f"Папка версии харнеса: возврат на {record['from']}")
    tell(project, reason, record["to"], "rollback")
    restart_services()
    return 1


def finish_watch(project: Path, record: dict, seconds: float) -> int:
    reason = watch(project, record, seconds)
    if reason:
        return give_back(project, record, reason)
    with locked(project, "link.lock", wait=True):
        state = links.read_state(project)
        if state.get("watch") == record:
            del state["watch"]
            links.write_state(project, state)
    record_installed(project, state.get("commits", {}))
    log_line(f"стоит версия {links.current_version(project)}")
    return 0


def _displaced_words(places: list) -> str:
    return (f"на месте ссылок харнеса лежат другие файлы: {', '.join(places)}. Перенесите их в другое место, "
            "ссылки вернёт scripts/switch-release.py --досмотреть")


def check_places(project: Path) -> int:
    """Досмотр мест защиты: снятую ссылку вернуть, о подменённой написать владельцу один раз."""
    with locked(project, "link.lock", wait=True):
        # Под замком: версия, узнанная до него, могла смениться, и ссылки встали бы по прежней.
        try:
            version = links.current_version(project)
            folder = links.version_path(project, version) if version else None
            trouble = _displaced_words(places) if folder and (places := links.displaced(project, folder)) else ""
            if folder and not trouble and (fault := release_inventory.standing_fault(folder)):
                trouble = (f"стоящая версия {version} не та, что в подписанном выпуске: {fault}. "
                           "Вернуть прежнюю: scripts/switch-release.py --вернуть")
        except ReleaseRefused as why:
            folder, trouble = None, str(why)
        state = links.read_state(project)
        if folder:
            links.sync_links(project, folder)
        told = state.pop("displaced", "")
        if trouble:
            state["displaced"] = trouble
        if told != trouble:
            links.write_state(project, state)
    if trouble and told != trouble:
        _send(f"Харнес подменён: {trouble}.", links.current_link(project).name, "displaced")
    elif trouble:
        log_line(trouble)
    return 1 if trouble else 0


def switch(project: Path, version: str, seconds: float) -> int:
    require_key()
    before = links.current_version(project)
    if before is None:
        raise ReleaseRefused("проект ещё не на папке версии: сперва move-to-versions.py")
    if before == version:
        log_line(f"версия {version} уже стоит")
        return 0
    folder = links.version_path(project, version)
    places = links.displaced(project, folder)
    if places:
        raise ReleaseRefused(_displaced_words(places))
    with locked(project, "switch.lock", wait=False):
        faults = check_version(project, folder)
        if faults:
            reason = "; ".join(faults[:5]) + (f"; и ещё {len(faults) - 5}" if len(faults) > 5 else "")
            reject(project, version, reason)
            tell(project, reason, version, "not-started")
            return 1
        not_judged = live_faults(project, seconds / 5)
        for name, fault in not_judged.items():
            log_line(f"до переключения уже не работает, присмотр этого не судит: {name} ({fault})")
        record = {"from": before, "to": version, "started": time.time(), "not_judged": sorted(not_judged)}
        with locked(project, "link.lock", wait=True):
            state = links.read_state(project)
            state["watch"] = record
            state.get("rejected", {}).pop(version, None)     # включают руками: отказ снят
            _point(project, version, state)
            commit_links(project, f"Папка версии харнеса: {before} → {version}")
        log_line(f"переключено: {before} → {version}")
        restart_services()
        return finish_watch(project, record, seconds)


def finish_return(project: Path) -> None:
    """Возврат, погибший между записью и ссылкой: стоит отвергнутая, а присмотра за ней уже нет."""
    with locked(project, "link.lock", wait=True):
        state, now = links.read_state(project), links.current_version(project)
        named = (state.get("history") or [{}])[-1].get("version")
        if "watch" in state or now not in state.get("rejected", {}) or named in (None, now):
            return
        signed_previous(project, named)
        links.point_current(project, named)
        links.sync_links(project, links.version_path(project, named))
        commit_links(project, f"Папка версии харнеса: возврат на {named}")
    log_line(f"оборванный возврат доведён: {now} → {named}")
    restart_services()


def resume(project: Path, seconds: float) -> int:
    try:
        if links.current_version(project):
            finish_return(project)
    except ReleaseRefused:      # ссылка мимо versions: присматривать не за чем, владелец узнаёт из досмотра мест
        return check_places(project)
    state = links.read_state(project)
    if not (state.get("watch") or links.torn_files(project, state) or links.torn_layer(project)):
        return check_places(project) if state.get("history") else 0
    with locked(project, "switch.lock", wait=False):
        state = links.read_state(project)       # до замка его мог дописать живой переезд
        if links.torn_layer(project):
            saved = links.restore_layer(project)
            log_line(f"переезд оборван до замены файлов, слой копии возвращён; правки сохранены: {saved or 'не было'}")
            return 0
        if links.torn_files(project, state):
            version = links.current_version(project) or release_commit._move_state(project).get("версия")
            return give_back(project, {"from": links.BEFORE_MOVE, "to": version},
                             f"{'возврат' if links.RETURNING in state else 'переезд'} оборван посреди замены файлов")
        record = state.get("watch")
        if not record:
            return 0
        if links.current_version(project) != record["to"]:
            # Процесс погиб до ссылки: стоит прежняя, новую возьмёт следующий заход.
            with locked(project, "link.lock", wait=True):
                state = links.read_state(project)
                state.pop("watch", None)
                if (state.get("history") or [{}])[-1].get("version") == record["to"]:
                    state["history"].pop()      # не стояла: возврат руками включил бы её как прежнюю
                links.write_state(project, state)
            return 0
        links.sync_links(project, links.version_path(project, record["to"]))
        commit_links(project, f"Папка версии харнеса: {record['from']} → {record['to']}")
        return finish_watch(project, record, seconds)


def previous_version(project: Path) -> str:
    """Отвергнутая не годится: второй возврат подряд включил бы версию, с которой ушли."""
    now, state = links.current_version(project), links.read_state(project)
    for entry in reversed(state.get("history", [])):
        if entry["version"] not in (now, *state.get("rejected", {})) and (links.versions_dir(project) / entry["version"]).is_dir():
            return entry["version"]
    raise ReleaseRefused("прежней версии нет; файлы до переезда вернёт move-to-versions.py --вернуть")


def signed_previous(project: Path, version: str) -> None:
    refusal = release_inventory.signature_refusal(links.version_path(project, version))
    if refusal:
        raise ReleaseRefused(f"прежняя папка {version} не из подписанного выпуска: {refusal}")


def return_by_hand(project: Path) -> int:
    with locked(project, "link.lock", wait=True):
        left, version = links.current_version(project), previous_version(project)
        signed_previous(project, version)
        state = links.read_state(project)
        state.pop("watch", None)
        state.setdefault("rejected", {})[left] = "возврат руками"
        _point(project, version, state)
        commit_links(project, f"Папка версии харнеса: возврат на {version}")
    record_installed(project, state.get("commits", {}))
    log_line(f"возвращено: {left} → {version}")
    restart_services()
    return 0


def take(project: Path) -> int:
    """Свежий выпуск — в versions, с проверкой подписи до укладки и папки после неё."""
    require_key()
    door = updater()
    package, answer = door.пакет(), door.спросить_обновления()
    if answer.get("беда"):
        raise ReleaseRefused(answer["беда"])
    if not answer["есть новое"]:
        return 0
    refusal = door._release_refusal(package, answer)
    if refusal:
        raise ReleaseRefused(refusal)
    tag, commit = answer["тег"], answer["коммит"]
    version = release_inventory.version_name(tag, commit)
    links.open_harness_dir(project)
    with locked(project, "switch.lock", wait=False):
        folder = links.versions_dir(project) / version
        if folder.exists():
            return 0
        draft = folder.with_name(f".{version}.part")
        if draft.exists():
            links.remove_version(draft)
        draft.mkdir()
        try:
            release_inventory.lay_verified(package, tag, commit, draft)
        except release_inventory.Broken as why:
            raise ReleaseRefused(str(why)) from why
        links.seal(draft)
        with locked(project, "link.lock", wait=True):
            state = links.read_state(project)
            state.setdefault("commits", {})[version] = commit
            links.write_state(project, state)
        draft.rename(folder)        # последним: лежащую под своим именем папку следующий заход считает готовой
    log_line(f"выпуск {version} лежит в {folder}")
    return 0


def freshest(project: Path) -> str | None:
    """Новейшая папка, если она новее стоящей и её ещё не отвергали."""
    now, rejected = links.current_version(project), links.read_state(project).get("rejected", {})
    if now is None:
        return None
    folders = [f for f in links.versions_dir(project).iterdir()
               if (f / links.INVENTORY).is_file() and not f.is_symlink() and not f.name.startswith(".")]
    newest = max(folders, key=lambda f: f.stat().st_mtime, default=None)
    return None if newest is None or newest.name == now or newest.name in rejected else newest.name


# ── уборка старых папок ──

def tidy(project: Path) -> int:
    require_key()
    with locked(project, "switch.lock", wait=False):
        state = links.read_state(project)
        named = [entry["version"] for entry in reversed(state.get("history", []))]
        recent = list(dict.fromkeys([links.current_version(project), *named]))[:KEEP_VERSIONS]
        fresh = freshest(project)
        for folder in sorted(links.versions_dir(project).iterdir()):
            if folder.name in (*recent, fresh) or folder.is_symlink() or not folder.is_dir():
                continue
            busy = links.holders(project, folder.name)
            if busy:
                log_line(f"папка {folder.name} остаётся: её держат процессы {', '.join(map(str, busy[:5]))}")
                continue
            try:
                faults = links.inventory_faults(folder)
            except ReleaseRefused as error:
                faults = [str(error)]
            if faults:
                log_line(f"папка {folder.name} остаётся: в ней не только выпуск ({faults[0]})")
                continue
            links.remove_version(folder)
            log_line(f"старая папка {folder.name} снята")
    return 0


def main(argv: list) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--проверить", metavar="ВЕРСИЯ", dest="check")
    mode.add_argument("--переключить", metavar="ВЕРСИЯ", dest="switch")
    for flag, name in (("--взять", "take"), ("--свежую", "fresh"), ("--вернуть", "back"), ("--досмотреть", "resume"),
                       ("--прибрать", "tidy"), ("--состояние", "state")):
        mode.add_argument(flag, action="store_true", dest=name)
    parser.add_argument("--присмотр", type=float, default=WATCH_SECONDS, metavar="СЕКУНД", dest="seconds")
    args = parser.parse_args(argv)
    try:
        project = project_dir()
        if args.check:
            faults = check_version(project, links.version_path(project, args.check))
            print("\n".join(faults) or f"версия {args.check}: проверка пройдена")
            return 1 if faults else 0
        if args.state:
            print(json.dumps({"стоит": links.current_version(project), **links.read_state(project)},
                             ensure_ascii=False, indent=1))
            return 0
        if args.take:
            return take(project)
        if args.back:
            return return_by_hand(project)
        if args.resume:
            return resume(project, args.seconds)
        if args.tidy:
            return tidy(project)
        version = args.switch or freshest(project)
        return switch(project, version, args.seconds) if version else 0
    except (ReleaseRefused, OSError) as error:
        print(f"switch-release: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
