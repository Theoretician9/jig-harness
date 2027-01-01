"""Журнал раскладки (journal.tsv архива прогона): разбор и суд отката.

Журнал пишет дверь укладки, здесь он только читается. Модуль на диск сам не ходит,
кроме поиска оборванных журналов в каталоге копий: решения отката судят диск и копии
архива прямого прогона, поданные вызывающим функциями.

Журнал — данные в каталоге копий, его можно подложить и его писала другая версия двери:
незнакомое действие и путь за проектом — отказ (откатывать вслепую нельзя), незнакомая
строка на «#» — не беда (новая версия пишет, старая откатывает).
"""
import os
import re

ACTIONS = ("перекрыт", "положен-новый", "снят", "возвращён")
NEW_VERSION_ACTIONS = ("перекрыт", "положен-новый", "снят")
ARCHIVE_NAME = "(%s)-[0-9]{8}-[0-9]{6}-[0-9]+(-откат)?"
MANIFEST_COPY_PREFIX = "# опись до прогона: files/.layout-manifest "
MANIFEST_MISSING_PREFIX = "# опись не снята: "
KEPT_PREFIX = "# оставлен\t"
SEED_PREFIX = "# по истории пакета: "
# Перед действием, которое снимает удержание правки копии. После «итог» пишут и шаги мимо двери (layout_after.py).
RELEASED_PREFIX = "# снято удержание\t"
NOT_A_FILE = "не файл"
LAID_SETTINGS = tuple(f"harness/config/{name}.yaml" for name in ("pipeline", "queue", "models", "audit"))

_BLOB = re.compile(r"[0-9a-f]{40}\Z")
_HEADER = re.compile(r"# прогон ([0-9]+) (обновление|раскладка|откат) план=([0-9]+) "
                     r"перекрыть=([0-9]+)(?: по=(.+))?\Z")
# Which of the two blob fields an action must carry; the other may be «-» or a blob.
_REQUIRED = {"перекрыт": (True, True), "положен-новый": (False, True),
             "снят": (True, False), "возвращён": (False, True)}


class JournalBroken(Exception):
    """Журнал, который нельзя читать: пустой Journal из него не получается никогда."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class Action:
    __slots__ = ("kind", "was", "now", "path", "done")

    def __init__(self, kind: str, was: str, now: str, path: str) -> None:
        self.kind, self.was, self.now, self.path = kind, was, now, path
        self.done = False

    def __repr__(self) -> str:
        return f"Action({self.kind!r}, {self.was!r}, {self.now!r}, {self.path!r}, {self.done})"


class Journal:
    def __init__(self) -> None:
        self.mode: str | None = None
        self.forward_of: str | None = None
        self.actions: list = []
        self.released: list = []      # действия, снявшие удержание правок копии
        self.releasing: set = set()   # пути с меткой снятия, чьё действие ещё не прочитано
        self.has_total = False
        self.resolved_by: list = []
        self.kept: list = []
        self.seed_paths: set = set()
        self.manifest_copy: str | None = None
        self.manifest_missing: str | None = None

    @property
    def undone(self) -> int:
        return sum(1 for action in self.actions if not action.done)


def _bad_path(path: str) -> bool:
    return not path or path.startswith("/") or ".." in path.split("/")


def _action(fields: list, line: str) -> Action:
    kind, was, now, path = fields
    for value, required in zip((was, now), _REQUIRED[kind]):
        if not (_BLOB.match(value) or (value == "-" and not required)):
            raise JournalBroken(f"blob не из 40 знаков hex: {line!r}")
    if _bad_path(path):
        raise JournalBroken(f"путь за проектом: {line!r}")
    return Action(kind, was, now, path)


def _comment(journal: Journal, line: str) -> None:
    if line.startswith(MANIFEST_COPY_PREFIX):
        journal.manifest_copy = line[len(MANIFEST_COPY_PREFIX):]
    elif line.startswith(MANIFEST_MISSING_PREFIX):
        journal.manifest_missing = line[len(MANIFEST_MISSING_PREFIX):]
    elif line.startswith(SEED_PREFIX):
        journal.seed_paths.add(line[len(SEED_PREFIX):])
    elif line.startswith(RELEASED_PREFIX):
        journal.releasing.add(line[len(RELEASED_PREFIX):])
    elif line.startswith(KEPT_PREFIX):
        fields = line.split("\t")
        if len(fields) != 3 or _bad_path(fields[2]):
            raise JournalBroken(f"строка журнала не понята: {line!r}")
        journal.kept.append((fields[1], fields[2]))


def _close_action(journal: Journal, path: str) -> None:
    """«Готово» закрывает последнее открытое действие ЭТОГО пути; чужой путь ничего не закрывает."""
    for action in reversed(journal.actions):
        if action.path == path and not action.done:
            action.done = True
            return


def _header(journal: Journal, line: str) -> None:
    match = _HEADER.match(line)
    if not match:
        raise JournalBroken(f"шапка журнала не понята: {line!r}")
    journal.mode = match.group(2)
    journal.forward_of = match.group(5)


def _body_line(journal: Journal, line: str) -> None:
    if line.startswith("#"):
        _comment(journal, line)
        return
    fields = line.split("\t")
    if len(fields) != 4:
        raise JournalBroken(f"строка журнала не понята: {line!r}")
    word = fields[0]
    if word in ACTIONS:
        journal.actions.append(_action(fields, line))
        if fields[3] in journal.releasing:
            journal.releasing.discard(fields[3])
            journal.released.append(journal.actions[-1])
    elif word == "готово":
        _close_action(journal, fields[3])
    elif word == "итог":
        journal.has_total = True
    elif word == "разобран":
        journal.resolved_by.append(fields[3])
    else:
        raise JournalBroken(f"строка журнала не понята: {line!r}")


def parse_journal(text: str) -> Journal:
    journal = Journal()
    lines = text.split("\n")
    lines.pop()     # последняя строка без перевода строки — обрыв посреди записи, не действие
    for index, line in enumerate(lines):
        if index == 0:
            _header(journal, line)
        else:
            _body_line(journal, line)
    return journal


def archive_name_pattern(project_name: str) -> re.Pattern:
    """Точное имя проекта: маска «<имя>-*» поймала бы архивы проекта «<имя>-x» второй установки."""
    return re.compile("^" + ARCHIVE_NAME % re.escape(project_name) + r"\Z")


# Журнал — сотни строк; предел нужен нерегулярному файлу (симлинк на /dev/zero читается вечно).
JOURNAL_LIMIT = 64 * 1024 * 1024


def read_journal_text(path: str) -> str:
    with open(path, encoding="utf-8") as handle:
        text = handle.read(JOURNAL_LIMIT + 1)
    if len(text) > JOURNAL_LIMIT:
        raise JournalBroken("журнал слишком велик")
    return text


def read_journal(archive) -> tuple:
    """→ (журнал | None, причина | None). Нет файла — (None, None): раскладка архив не открывала.
    Нечитаемый или чужого формата — причина словами: «нет» и «не прочитан» разные ответы."""
    try:
        return parse_journal(read_journal_text(os.path.join(str(archive), "journal.tsv"))), None
    except FileNotFoundError:
        return None, None
    except OSError as trouble:
        return None, trouble.strerror or str(trouble)
    except (ValueError, JournalBroken) as trouble:
        return None, str(trouble)


def _journals(root: str, project_name: str):
    """(архив, журнал, причина) своих архивов проекта; журнал None — не прочитан (причина) или не открыт."""
    pattern = archive_name_pattern(project_name)
    try:
        names = sorted(os.listdir(root))
    except OSError:
        return
    for name in names:
        archive = os.path.join(root, name)
        if pattern.match(name) and os.path.isdir(archive):
            journal, reason = read_journal(archive)
            if journal is not None or reason:
                yield archive, journal, reason


def _real(path) -> str:
    return os.path.realpath(str(path))


def find_orphans(raskladka_root: str, project_name: str, exclude: set) -> list:
    """[(архив, строк без «готово» | None, причина)] журналов без «итог» и без «разобран».
    Нечитаемый журнал не молчит: строк нет (None), причина словами."""
    skip = {_real(path) for path in exclude}
    found = []
    for archive, journal, reason in _journals(raskladka_root, project_name):
        if _real(archive) in skip:
            continue
        if journal is None:
            found.append((archive, None, reason))
        elif not journal.has_total and not journal.resolved_by:
            found.append((archive, journal.undone, ""))
    return found


def resolved_by_archive(raskladka_root: str, project_name: str, archives: set) -> list:
    """[(архив, строк без «готово»)] оборванных журналов, чья строка «разобран» называет один из archives.
    Журнал с «итог» оборванным не был: «разобран» в нём только метка прогона."""
    wanted = {_real(path) for path in archives}
    return [(archive, journal.undone) for archive, journal, _ in _journals(raskladka_root, project_name)
            if journal is not None and not journal.has_total
            and any(_real(name) in wanted for name in journal.resolved_by if name != "-")]


class Decisions:
    """Что откат сделает с каждым путём прямого журнала."""

    def __init__(self) -> None:
        self.remove: dict = {}        # путь → blob новой версии на диске
        self.restore: dict = {}       # путь → blob, который лежит в копии архива прямого
        self.keep: dict = {}          # путь → причина, по которой откат путь не трогает
        self.relaid_new: list = []    # «положен-новый» путь плана A: его положит укладка A
        self.undone = 0               # действий прямого журнала без «готово»


def _decide_new(action: Action, plan_a: dict, disk, found: Decisions) -> None:
    path = action.path
    if path in plan_a:
        found.relaid_new.append(path)
    elif disk == action.now:
        found.remove[path] = action.now
    elif disk is None:
        # Без «готово» и без файла замена не дошла до диска: убирать нечего, оставлять нечего.
        if action.done:
            found.keep[path] = "уже не было"
    elif disk == NOT_A_FILE:
        found.keep[path] = NOT_A_FILE
    else:
        found.keep[path] = "правлен после обновления"


def _decide_overwritten(action: Action, plan_a: dict, disk, copy, found: Decisions,
                        mode_differs: bool) -> None:
    path, own = action.path, action.was
    # Тот же blob не значит тот же файл: укладка A кладёт режим пакета, копия хранит режим владельца.
    if plan_a.get(path) == own and not mode_differs:
        return
    if not action.done and disk == own:
        return          # Stop до replace: файл так и остался своим
    if disk is None:
        found.keep[path] = "уже не было"
    elif disk == NOT_A_FILE:
        found.keep[path] = NOT_A_FILE
    elif disk not in (plan_a.get(path), action.now):
        found.keep[path] = "правлен после обновления"
    # Возврат из копии, не из «was» журнала: blob в журнале — запись, байты лежат в копии.
    elif copy == own:
        found.restore[path] = own
    else:
        found.keep[path] = "копии нет в архиве"


def _decide_removed(action: Action, plan_a: dict, disk, copy, found: Decisions) -> None:
    path = action.path
    if path in plan_a or disk == action.was:
        return          # укладка A кладёт файл плана; диск = X — снятие не дошло (EXDEV)
    if disk is None:
        # Копия может быть правленой (Stop после rename): владельцу возвращается то, что
        # лежит в архиве, пока пути в проекте нет.
        if copy is None:
            found.keep[path] = "копии нет в архиве"
        else:
            found.restore[path] = copy
    else:
        found.keep[path] = "занято"


def rollback_decisions(journal: Journal, plan_a: dict, disk_blob, forward_copy_blob,
                       mode_differs=lambda path: False) -> Decisions:
    """Таблица отката — единственное место. Порядок суда: действие → путь в плане A → диск
    после укладки A → копия в архиве прямого. «Готово» не судит (его нет при обрыве между
    записью и строкой): судит диск."""
    found = Decisions()
    found.undone = journal.undone
    for action in journal.actions:
        if action.kind == "положен-новый":
            _decide_new(action, plan_a, disk_blob(action.path), found)
        elif action.kind == "перекрыт":
            _decide_overwritten(action, plan_a, disk_blob(action.path),
                                forward_copy_blob(action.path), found,
                                mode_differs(action.path))
        elif action.kind == "снят":
            _decide_removed(action, plan_a, disk_blob(action.path),
                            forward_copy_blob(action.path), found)
    return found


def rollback_outcome(journal: Journal) -> dict:
    """Итог по журналу отката: считаются только действия с «готово»."""
    done = [action.kind for action in journal.actions if action.done]
    return {"по журналу": journal.mode == "откат",
            "снято": done.count("снят"),
            "возвращено": done.count("возвращён"),
            "оставлено": list(journal.kept),
            "строк без готово": journal.undone}


def count_new_version_files(journal: Journal) -> int:
    return sum(1 for action in journal.actions if action.kind in NEW_VERSION_ACTIONS)


def _archives_root() -> str:
    """Каталог архивов раскладки; ключа BACKUP_DIR нет — пусто, и ни один архив не признан."""
    import sys
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import config
    try:
        return os.path.realpath(config.backup_dir() / "раскладка")
    except LookupError:
        return ""


def _rollback_journal(archive: str) -> tuple:
    """→ (журнал отката | None, почему архив — не откат)."""
    name = os.path.basename(archive.rstrip("/"))
    if not (re.fullmatch(ARCHIVE_NAME % ".+", name) and name.endswith("-откат")):
        return None, f"{archive!r} — не архив раскладки отката"
    if os.path.dirname(os.path.realpath(archive)) != _archives_root():
        return None, f"архив {archive} не из каталога копий: журнал отката пишет туда обновлятор"
    journal, reason = read_journal(archive)
    if journal is None or journal.mode != "откат":
        return None, f"журнал отката в {archive} не прочитан: {reason or 'нет журнала отката'}"
    return journal, ""


def rollback_returned(archive: str, path: str, blob: str | None) -> bool:
    """Содержимое `path` положил именно этот откат: правленное после него — уже не возврат."""
    journal, _ = _rollback_journal(archive)
    laid = [action.now for action in (journal.actions if journal else []) if action.path == path and action.done]
    return bool(laid) and laid[-1] == blob


def rollback_commit_refusal(archive: str, staged: list) -> str:
    """Пусто — коммит целиком из раскладки отката `archive`; иначе — почему не он.

    Имя переменной без архива, журнал не отката или путь коммита вне журнала — не откат:
    иначе `HARNESS_LAYOUT_ROLLBACK=… git commit` выключал бы гейты чистоты кому угодно."""
    journal, refusal = _rollback_journal(archive)
    if journal is None:
        return refusal
    outside = sorted(set(staged) - {action.path for action in journal.actions})
    if not staged or outside:
        return f"пути коммита вне журнала отката: {', '.join(outside[:5]) or 'коммит пуст'}"
    return ""


def _laid_settings(archive: str) -> dict:
    """Путь → blob, который оставила последняя укладка этого проекта, — живые настройки и скилы: в описи
    их нет. Архив не из каталога копий не признан: журнал, написанный руками, снимал бы гейты."""
    folder, name = os.path.split(os.path.realpath(archive))
    named = re.fullmatch(ARCHIVE_NAME % ".+", name)
    if folder != _archives_root() or not named:
        return {}
    last = {action.path: action for _, journal, _ in _journals(folder, named.group(1)) if journal
            for action in journal.actions if action.done}
    return {path: action.now for path, action in last.items() if action.kind in ("перекрыт", "положен-новый")
            and (path in LAID_SETTINGS or path.startswith("harness/skills/"))}


def layout_commit_refusal(archive: str, body: dict, staged: list) -> str:
    """Пусто — коммит целиком из укладки прогона `archive`; иначе — почему не он.

    staged — (статус, blob индекса, путь); body — путь → blob тела описи копии. Путь с
    содержимым несёт ровно blob описи (настройка и скил — blob последней укладки), удалённый —
    «снят» журнала архива: правленный копией или чужой путь судят полные гейты, голое имя
    переменной их не выключает."""
    name = os.path.basename(archive.rstrip("/"))
    if not re.fullmatch(ARCHIVE_NAME % ".+", name) or name.endswith("-откат"):
        return f"{archive!r} — не архив раскладки"
    journal, reason = read_journal(archive)
    if journal is None or journal.mode == "откат":
        return f"журнал укладки в {archive} не прочитан: {reason or 'нет журнала укладки'}"
    removed = {action.path for action in journal.actions if action.kind == "снят" and action.done}
    body = {**_laid_settings(archive), **body}
    outside = sorted(path for status, blob, path in staged
                     if not (path in removed or body.get(path) == "" if status == "D" else body.get(path) == blob))
    if not staged or outside:
        return f"пути коммита не из укладки: {', '.join(outside[:5]) or 'коммит пуст'}"
    return ""


def rollback_return_refusal(archive: str, staged: list, built: dict) -> str:
    """Пусто — каждый путь коммита ровно таков, каким его вернул откат `archive`; иначе — почему нет.

    staged — (статус, blob индекса, путь); built — собранное после укладки, в журнале его нет.
    Строже rollback_commit_refusal: та снимает с коммита гейты чистоты по одним именам путей,
    эта — все гейты, кроме секретов, поэтому сверяет содержимое."""
    journal, refusal = _rollback_journal(archive)
    if journal is None:
        return refusal
    laid = {**built, **{action.path: "" if action.kind == "снят" else action.now
                        for action in journal.actions if action.done}}
    outside = sorted(path for status, blob, path in staged
                     if laid.get(path) != ("" if status == "D" else blob))
    if not staged or outside:
        return f"пути коммита не те, что вернул откат: {', '.join(outside[:5]) or 'коммит пуст'}"
    return ""


def _git(*args: str) -> str:
    import subprocess
    return subprocess.run(["git", "-c", "core.quotepath=false", *args],
                          capture_output=True, text=True, check=True).stdout


def _staged() -> list:
    """(статус, blob индекса, путь) коммита; `--raw -z` — «:режимы blob-ы статус\\0путь\\0».
    Blob ссылки — хеш её цели и совпадает с файлом того же текста: ссылка файлом укладки не бывает."""
    fields = _git("diff", "--cached", "--raw", "--no-renames", "--no-abbrev", "-z").split("\0")
    return [(meta.split()[4], NOT_A_FILE if meta.split()[1] == "120000" else meta.split()[3], path)
            for meta, path in zip(fields[::2], fields[1::2])]


def released_setting(package, project, path: str, blob) -> bool:
    """Живая настройка ровно такова, какой её несёт выпуск, и не старее той, что в HEAD. Правленную
    копией укладка выпуском не заменяет, а выпуск назад не меняет: такой возврат — решение копии."""
    import layout_manifest
    import live_settings
    if path not in LAID_SETTINGS:
        return False
    releases = [release for release, _ in live_settings.versions(package / path)]
    committed = layout_manifest.head_blob(project, path)
    return blob in releases and (not committed or committed in releases[releases.index(blob):])


def _staged_built(staged: list) -> dict:
    """Собранное после укладки (карточки, скилы, документы), если коммит его касается, и живые
    настройки, равные выпуску: журнал той укладки, что их положила, уборка уже могла снять."""
    import sys
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import config
    import layout_manifest
    package, project = config.katalog_paketa(), _git("rev-parse", "--show-toplevel").strip()
    released = {path: blob for _, blob, path in staged if released_setting(package, project, path, blob)}
    return {**layout_manifest.built_files(project, {path for _, _, path in staged}), **released}


def _layout_commit_word(archive: str) -> str:
    """Отказ или пусто по описи копии и индексу."""
    import sys
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import layout_manifest
    manifest = os.path.join(_git("rev-parse", "--show-toplevel").strip(), layout_manifest.MANIFEST_NAME)
    try:
        with open(manifest, "rb") as handle:
            parsed = layout_manifest.parse_bytes(handle.read())
    except OSError as trouble:
        return f"опись {manifest} не прочитана: {trouble.strerror or trouble}"
    if isinstance(parsed, layout_manifest.ManifestBroken):
        return f"опись {manifest} не прочитана: {parsed.reason}"
    staged, body = _staged(), {path: blob for path, (blob, _) in parsed.body.items()}
    body.update(_staged_built(staged))
    return layout_commit_refusal(archive, body, staged)


if __name__ == "__main__":
    # pre-commit: «--коммит-отката», «--возврат-отката», «--коммит-укладки» <архив> → 0, если коммит — он.
    import sys
    if sys.argv[1:2] not in (["--коммит-отката"], ["--возврат-отката"], ["--коммит-укладки"]) or len(sys.argv) != 3:
        sys.exit("использование: layout_journal.py --коммит-отката|--возврат-отката|--коммит-укладки <архив>")
    if sys.argv[1] == "--возврат-отката":
        staged = _staged()
        refusal = rollback_return_refusal(sys.argv[2], staged, _staged_built(staged))
        print(refusal or f"возврат отката укладки {sys.argv[2]}")
        sys.exit(1 if refusal else 0)
    if sys.argv[1] == "--коммит-укладки":
        refusal = _layout_commit_word(sys.argv[2])
        print(refusal or f"коммит укладки {sys.argv[2]}")
        sys.exit(1 if refusal else 0)
    names = _git("diff", "--cached", "--name-only", "-z")
    refusal = rollback_commit_refusal(sys.argv[2], [name for name in names.split("\0") if name])
    print(refusal or f"коммит отката укладки {sys.argv[2]}")
    sys.exit(1 if refusal else 0)
