# Часть scripts/update.py: зов раскладчика, архивы, затравка, эталон личности.
# Исполняется в пространстве имён update.py (exec), а не импортом: имена частей и точки
# входа общие, и подмена update.<имя> в пробе видна каждой части.

# Договор с раскладчиком: код 3 и этот маркер в stderr — «проект не тронут».
КОД_РАСКЛАДКА_НЕ_НАЧАТА = 3
МАРКЕР_РАСКЛАДКА_НЕ_НАЧАТА = "РАСКЛАДКА НЕ НАЧАТА: "


class LayoutNotStarted:
    """Раскладчик отказал до первой записи (код 3): проект не тронут.

    Ложен в булевом смысле, как и неудача раскладки, но откат по нему не
    раскладывает прежнюю версию: она упёрлась бы в ту же беду и сказала бы
    владельцу ложное «раскладка прежней версии не удалась».
    """

    def __init__(self, reason: str) -> None:
        self.reason = reason

    def __bool__(self) -> bool:
        return False


class LayoutTimedOut:
    """Раскладчик убит по пределу времени: проект мог остаться на середине.

    Ложен, как неудача, но отдельным классом: откат, оборванный по времени, не
    должен говорить владельцу «раскладка прежней версии не удалась» — файлы
    новой версии могут остаться, и это надо сказать прямо."""

    def __bool__(self) -> bool:
        return False


# Хвост вывода упавшего раскладчика в отчёте: строк — как у хвоста коммита укладки,
# байт — чтобы отчёт с ним влез в потолок записи сети.
LAYOUT_TAIL_LINES = 20
LAYOUT_TAIL_BYTES = 2000


class LayoutFailed:
    """Раскладчик вышел кодом не 0 и не 3: проект мог остаться на середине.

    Ложен, как прежнее False, но несёт код и хвост вывода: без них отчёт копии
    говорил только «раскладка пакета не удалась», и причину отката было не найти."""

    def __init__(self, code: int, tail: str) -> None:
        self.code, self.tail = code, tail

    def __bool__(self) -> bool:
        return False

    def report(self) -> dict:
        return {"код": self.code, "хвост": self.tail}


def _layout_tail(stdout: str, stderr: str) -> str:
    """Последние строки вывода (stderr последним — там беда), не длиннее LAYOUT_TAIL_BYTES."""
    lines = [line for line in f"{stdout or ''}\n{stderr or ''}".splitlines() if line.strip()]
    lines = lines[-LAYOUT_TAIL_LINES:]
    while len("\n".join(lines).encode("utf-8")) > LAYOUT_TAIL_BYTES and len(lines) > 1:
        lines.pop(0)
    tail = "\n".join(lines)
    return tail.encode("utf-8")[-LAYOUT_TAIL_BYTES:].decode("utf-8", "ignore")


def _причина_отказа_раскладки(stderr: str) -> str:
    строки = [с.strip() for с in stderr.splitlines() if с.strip()]
    for номер, строка in enumerate(строки):
        if строка.startswith(МАРКЕР_РАСКЛАДКА_НЕ_НАЧАТА):
            причина = строка[len(МАРКЕР_РАСКЛАДКА_НЕ_НАЧАТА):]
            # Раскладчик может назвать держателя замка отдельной строкой после маркера.
            следом = строки[номер + 1] if номер + 1 < len(строки) else ""
            return f"{причина}; {следом}" if следом.startswith("держатель") else причина
    return строки[0] if строки else "раскладчик отказал кодом 3 без объяснения"


# Строки суда описи (lib/layout_manifest.py) и двери: без «ключ … не задан» и
# «порог» владелец перед Ф-в прочёл бы «снимется», хотя без ключа не снимется.
ПРЕФИКСЫ_СТРОК_ОПИСИ = ("опись", "не снимается", "уже не было", "группа ", "ключ ", "порог",
                        "снято", "в расписании", "расписание", "не снято",
                        "откат по журналу", "оборванная раскладка", "оборванные журналы",
                        "положен укладкой", "остаток оборванной", "строка журнала не понята",
                        "по истории пакета", "вопрос о затравке", "не наш по содержимому",
                        "чужих вне описи", "пустых вне описи", "вне корней по истории",
                        "затравки нет", "история пакета неполная", "согласие не прочитано",
                        "удержан: ")
# Дверь печатает путь архива в той же строке итога, что и числа; итог без архива — шум.
ЗНАК_АРХИВА_В_СТРОКЕ_ДВЕРИ = ", архив "


HELD_SHOWN = 20


def held_words() -> str:
    """«Удержано: <файлы>» — правки копии, которые раскладка оставила прежними, или пусто: новая
    проверка рядом с прежним файлом краснеет, и без этой строки причину ищут в выпуске."""
    try:
        manifest = layout_manifest.parse_bytes(Path(_layout_project()[1]).read_bytes())
    except OSError:
        return ""
    if isinstance(manifest, layout_manifest.ManifestBroken):
        return ""
    held = sorted(p for p, (_, why) in manifest.kept.items() if why == layout_manifest.REASON_COPY_EDIT)
    rest = f" и ещё {len(held) - HELD_SHOWN}" if len(held) > HELD_SHOWN else ""
    return f"Удержано (правка копии, файл прежний): {', '.join(held[:HELD_SHOWN])}{rest}." if held else ""


def _строка_описи(строка: str) -> bool:
    return строка.startswith(ПРЕФИКСЫ_СТРОК_ОПИСИ) or (
        строка.startswith("дверь укладки") and ЗНАК_АРХИВА_В_СТРОКЕ_ДВЕРИ in строка)


def _напечатать_строки_описи(вывод: str) -> None:
    """Строки описи раскладки в журнал обновления (stdout уходит в update-watch.log).

    Кортеж итога не трогаем: на нём стоят вызывающие; владельцу в канал строки
    описи не идут.
    """
    for строка in вывод.splitlines():
        if _строка_описи(строка):
            print(f"[обновление] {строка}")


# Раскладчик снял обёртку сторожа команд или заменил его предел: запреты обёртки больше не действуют,
# и владелец копии обязан это узнать, а не найти.
SETTINGS_LINE = ".claude/settings.json: "
SETTINGS_NOTES = "settings-notes.txt"


def _settings_lines(stdout: str) -> list:
    lines = [line.strip() for line in stdout.splitlines()]
    return [line.removeprefix(SETTINGS_LINE) for line in lines if line.startswith(SETTINGS_LINE)]


def _keep_settings_lines(stdout: str, archive) -> None:
    """В журнал обновления и в архив раскладки: весть владельцу собирается по архиву."""
    lines = _settings_lines(stdout)
    for line in lines:
        print(f"[обновление] {SETTINGS_LINE}{line}")
    if lines and archive is not None:
        Path(archive).mkdir(parents=True, exist_ok=True)
        (Path(archive) / SETTINGS_NOTES).write_text("\n".join(lines) + "\n", encoding="utf-8")


def _settings_words(archive) -> str:
    notes = Path(archive) / SETTINGS_NOTES if archive else None
    if notes is None or not notes.is_file():
        return ""
    return f" Настройки хуков: {_named(notes.read_text(encoding='utf-8').splitlines())}."


INSTALL_NOTES = "install-notes.txt"


def _keep_install_troubles(stderr: str, archive) -> None:
    """Беды доустановки с кодом 0 (ненулевой откатил бы всё обновление): в журнал и в архив для отчёта."""
    lines = [line.strip() for line in events.mask_secrets(stderr).splitlines() if line.strip()]
    for line in lines:
        print(f"[обновление] {line}")
    if lines and archive is not None:
        Path(archive).mkdir(parents=True, exist_ok=True)
        (Path(archive) / INSTALL_NOTES).write_text("\n".join(lines) + "\n", encoding="utf-8")


def _signal_install_troubles(troubles: list) -> None:
    """Отчёт установки уходит строителю, а чинить своей смене: беда становится карточкой копии."""
    key = "update:install-troubles"
    if not troubles:
        _позвать_писателя_тревог(["--resolve", key])
        return
    _позвать_писателя_тревог(["--key", key, "--watcher", "update",
                              "--title", "Обновление встало, но доустановка сделала не всё",
                              "--text", "; ".join(troubles)])


def _install_troubles(archive: Path) -> list:
    notes = archive / INSTALL_NOTES
    return notes.read_text(encoding="utf-8").splitlines() if notes.is_file() else []


# Обновлятор и разрезанный сторож команд ложатся целиком, и с правкой копии: в ней бывает защита живой базы.
REPLACED_LINE = "опись: правка копии в "
REPLACED_NOTES = "replaced-edits.txt"


def _keep_replaced_lines(stdout: str, archive) -> None:
    lines = [line.removeprefix("опись: ") for line in stdout.splitlines() if line.startswith(REPLACED_LINE)]
    if lines and archive is not None:
        (Path(archive) / REPLACED_NOTES).write_text("\n".join(lines) + "\n", encoding="utf-8")


def _replaced_paths(archive) -> set:
    """Пути правок, которые укладка заменила сама: строка вести кончается местом прежнего файла в архиве."""
    notes, files = Path(archive) / REPLACED_NOTES, f"{Path(archive) / 'files'}/"
    lines = notes.read_text(encoding="utf-8").splitlines() if notes.is_file() else []
    return {line.rpartition(files)[2] for line in lines if files in line}


def _replaced_words(archive) -> str:
    """Первая правка целиком, сторож раньше обновлятора; прочие — путями под потолок: длинную весть канал отвергает."""
    notes = Path(archive) / REPLACED_NOTES
    if not notes.is_file():
        return ""
    first, *rest = sorted(notes.read_text(encoding="utf-8").splitlines(), key=lambda line: "стороже команд" not in line)
    others = sorted(_replaced_paths(archive) - {first.rpartition(f"{Path(archive) / 'files'}/")[2]})
    return f" Внимание: {first}." + (f" Так же заменены: {_named(others)}." if rest else "")


# Бюджет §3.5: ожидание замка раскладки (300 с) и сама раскладка. Постоянная модуля,
# а не литерал: проба подменяет предел, а не спит его целиком.
LAYOUT_TIMEOUT_SEC = 900
ROLLBACK_SUFFIX = "-откат"


def _layout_root() -> Path:
    return конф_модуль.backup_dir() / "раскладка"


def _layout_archives() -> tuple[Path, Path]:
    """Пути архивов прямой и откатной раскладки; только выбирает.

    Каталоги создаёт дверь укладки: запись в архив — её граница §0. Единственное
    исключение — подкаталог мусор-прогона/, который update.py кладёт ДО двери (копии
    файлов-мусора, пока пакет не тронут); дверь его не читает и не мешает ему:
    plan_archive судит files/<rel>, open_archive создаёт с exist_ok. Имя занято (два обновления в одну секунду одним процессом) —
    время сдвигается вперёд: имя обязано держать форму, по которой журналы ищет
    читатель оборванных."""
    project = конф_модуль.конфиг().get("PROJECT_NAME", "")
    for shift in itertools.count():
        stamp = time.strftime("%Y%m%d-%H%M%S", time.localtime(time.time() + shift))
        forward = _layout_root() / f"{project}-{stamp}-{os.getpid()}"
        rollback = forward.with_name(forward.name + ROLLBACK_SUFFIX)
        if not (os.path.lexists(forward) or os.path.lexists(rollback)):
            return forward, rollback


def _run_layout(command: list, env: dict, timeout: float) -> subprocess.CompletedProcess:
    """Раскладчик своей группой процессов. По пределу убивается вся группа: прежний
    `subprocess.run` убивал одного ребёнка, а внук (генератор) продолжал писать в
    проект. Код по пределу — -9 всегда: лидер мог выйти сам, и 0 прочёлся бы успехом."""
    with subprocess.Popen(command, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          text=True, start_new_session=True) as proc:
        try:
            out, err = proc.communicate(timeout=timeout)
            timed_out = False
        except subprocess.TimeoutExpired:
            with contextlib.suppress(ProcessLookupError):
                os.killpg(proc.pid, signal.SIGKILL)
            out, err = proc.communicate()
            timed_out = True
    done = subprocess.CompletedProcess(command, -9 if timed_out else proc.returncode, out, err)
    done.timed_out = timed_out
    return done


# Список вопроса берёт тот же судья, что снимает: дверь прямого прогона. Итог прогона
# ложится в LOG_DIR: `--затравка` показывает его без новой раскладки.
_SEED_LINE = re.compile(r"^по истории пакета снял бы \d+: .+; ждёт «да, убрать»$", re.M)
_SEED_LIST = re.compile(r"^список затравки: (\[.*\])$", re.M)
QUESTION_CEILING = 600
LISTED_CEILING = 400


def _save_seed_view(stdout: str) -> None:
    line = _SEED_LINE.search(stdout)
    listed = _SEED_LIST.search(stdout)
    paths = json.loads(listed.group(1)) if listed else []
    try:
        layout_history.record_seed_view(конф_модуль.log_dir(), datetime.now().astimezone(),
                                        paths, line.group(0) if line else "")
    except OSError as trouble:
        print(f"[обновление] итог затравки не записан: {trouble.strerror or trouble}")


def _seed_paths_since(moment) -> list:
    """Пути последнего итога, если он записан этим прогоном, а не прежним."""
    view = layout_history.last_seed_view(конф_модуль.log_dir())
    if isinstance(view, layout_history.SeedView) and view.ts >= moment:
        return view.paths
    return []


def _ask_about_seed(paths: list, спросить) -> None:
    """Вопрос о файлах от прежних версий: тот же набор моложе 7 суток не повторяется.
    Время берётся до отправки, носитель пишется только при коде 0: неотправленный
    вопрос не должен глушить следующий."""
    if not paths:
        return
    log_dir = конф_модуль.log_dir()
    previous = layout_history.last_question(log_dir)
    if isinstance(previous, layout_history.Unreadable):
        print(f"[обновление] вопрос о затравке не задан: {previous.reason}")
        return
    text, asked = layout_history.question_text(paths, QUESTION_CEILING)
    asked_at = datetime.now().astimezone()
    window = timedelta(days=layout_history.CONSENT_MAX_AGE_DAYS)
    if previous and asked_at - previous.ts < window and set(previous.paths) == set(asked):
        return
    if спросить(text) == 0:
        layout_history.record_question(log_dir, asked_at, asked, text)


def _files_words(count: int) -> str:
    return f"{count} {_plural_ru(count, 'файл', 'файла', 'файлов')}"


def _named(paths: list, ceiling: int = LISTED_CEILING) -> str:
    """Пути через «, » под потолок знаков; остальные — числом: отчёт об успехе
    длиннее жёсткого предела канала не дойдёт до владельца вовсе."""
    shown = []
    for path in paths:
        if shown and len(", ".join(shown + [path])) > ceiling:
            break
        shown.append(path)
    rest = len(paths) - len(shown)
    return ", ".join(shown) + (f" и ещё {rest}" if rest else "")


# Сообщение об обновлении несёт строку заметок простым языком, только пока
# остаётся заметно ниже отказа сторожа канала (900/1800): вылететь из канала
# целиком из-за выдержки оно не должно.
RELEASE_NOTE_CEILING = 800


def _with_release_note(message: str, package_dir) -> str:
    """Сообщение плюс «Что нового: …» из заметок пакета, если влезает в потолок."""
    notes = Path(package_dir) / release_notes.ИМЯ_ФАЙЛА
    note = release_notes.кратко(notes.read_text(encoding="utf-8")) if notes.is_file() else ""
    longer = f"{message} Что нового: {note}" if note else message
    return longer if len(longer) <= RELEASE_NOTE_CEILING else message


def _removed_words(archive) -> str:
    """Что убрала раскладка, словами владельцу; по пометке журнала история и опись раздельно.
    Журнал, который не прочитался, — не «ничего не убрано»."""
    if not archive:
        return ""
    journal, reason = layout_journal.read_journal(archive)
    if journal is None:
        return f" Что убрано, не прочитал: {reason}." if reason else ""
    removed = [a.path for a in journal.actions if a.kind == "снят" and a.done]
    seeded = [p for p in removed if p in journal.seed_paths]
    listed = len(removed) - len(seeded)
    words = ""
    if seeded:
        pronoun = "он" if len(seeded) == 1 else "они"
        words += (f" Убрал по истории пакета {_files_words(len(seeded))}: "
                  f"{_named(seeded)} — {pronoun} в архиве копий.")
    if listed:
        pronoun = "он" if listed == 1 else "они"
        words += f" Убрал {_files_words(listed)} прежней версии — {pronoun} в архиве копий."
    return words


@contextlib.contextmanager
def _command_answered(env: dict, command: str, calls: list, code: int):
    """Окружение, где `command` на эти зовы (доводы строкой) молча отвечает кодом `code`, а
    прочие передаёт настоящей команде."""
    with tempfile.TemporaryDirectory(prefix=f"harness-rollback-{command}-") as folder:
        door = Path(folder) / command
        answered = "|".join(shlex.quote(call) for call in calls)
        door.write_text(f'#!/bin/sh\ncase "$*" in {answered}) exit {code} ;; esac\n'
                        f'exec {shlex.quote(shutil.which(command) or f"/usr/bin/{command}")} "$@"\n', encoding="utf-8")
        door.chmod(0o755)
        yield {**env, "PATH": f"{folder}:{env.get('PATH', os.defpath)}"}


def _sudo_without_restarts(env: dict):
    """Раскладка отката: `sudo` отказывает в перезапуске служб, которые обновлятор перезапустит
    сам. Откат раскладывает прежний пакет его же раскладчиком, а тот перезапускал диспетчер из
    середины раскладки и гиб вместе с ним; отказ он переживает и идёт дальше."""
    return _command_answered(env, "sudo", [f"-n systemctl restart {unit}" for unit in RESTARTED_UNITS], 1)


def _systemctl_without_units(env: dict):
    """Коммит отката: гейт «внешние_вызовы» не видит служб. Они ещё на снятом коде — их перезапуск
    идёт после коммита и вести, — и гейт отвергал бы каждый откат. Расписания он судит как обычно.
    Послабление здесь, а не в гейте: хук на диске уже прежней версии."""
    return _command_answered(env, "systemctl", ["list-units --type=service --all --no-legend harness-*"], 0)


def _launch_layout(archive=None, rollback_of=None, timeout=LAYOUT_TIMEOUT_SEC):
    """Только раскладчик → True | LayoutFailed | LayoutNotStarted | LayoutTimedOut.

    Без пересборки и доустановки: они пишут живой crontab и harness.conf, поэтому
    пробы зовут эту половину. Архив и откат идут доводами, а не окружением процесса
    update.py: переменная утекла бы в ворота и вложенные раскладки самотестов."""
    command = ["bash", str(пакет() / "harness" / "razlozhit-harnes.sh")]
    if rollback_of is not None:
        command += ["--откат", str(rollback_of)]
    env = {k: v for k, v in os.environ.items() if k not in ("HARNESS_LAYOUT_ARCHIVE", "HARNESS_LAYOUT_CARRIED")}
    if archive is not None:
        env["HARNESS_LAYOUT_ARCHIVE"] = str(archive)
    if rollback_of is None:
        env["HARNESS_LAYOUT_CARRIED"] = "\n".join(carry_project_records(_layout_project()[0]))
    with _sudo_without_restarts(env) if rollback_of is not None else contextlib.nullcontext(env) as layout_env:
        done = _run_layout(command, layout_env, timeout)
    if getattr(done, "timed_out", False):
        return LayoutTimedOut()
    if done.returncode == КОД_РАСКЛАДКА_НЕ_НАЧАТА:
        return LayoutNotStarted(_причина_отказа_раскладки(done.stderr))
    if done.returncode != 0:
        return LayoutFailed(done.returncode, _layout_tail(done.stdout, done.stderr))
    _напечатать_строки_описи(done.stdout)
    _keep_settings_lines(done.stdout, archive)
    _keep_replaced_lines(done.stdout, archive)
    if rollback_of is None:
        _save_seed_view(done.stdout)
    return True


def _напечатать_эталон() -> None:
    """Просит у root печать эталона личности по только что разложенному пакету.

    Отказ (права нет, печать упала) оставляет эталон прежним: модели получают
    старую личность, а обновление выглядело бы успешным. Поэтому отказ — сигнал
    писателю тревог (карточка), а не тишина. Удачная печать снимает тревогу. Вывод sudo владельцу не показываем."""
    try:
        done = subprocess.run(["sudo", "-n", "/usr/local/lib/harness/self-seal", str(пакет())],
                              capture_output=True, text=True, timeout=60)
        refused = done.returncode != 0
        detail = f"код {done.returncode}: {(done.stderr or done.stdout).strip()[-300:]}"
    except (OSError, subprocess.SubprocessError) as error:
        refused, detail = True, f"не запущено: {error}"
    if refused:
        _сигнал_отказа_печати(detail)
    else:
        _позвать_писателя_тревог(["--resolve", "update:self-seal-refused"])


def _пересобрать_карточки() -> bool:
    """Карточки несут слой 1: после печати эталона они пересобираются по нему.

    Код 3 — эталона нет, карточки собраны из дерева (не сбой). Любой иной код, таймаут и
    ошибка запуска — сбой: True, если пересборка не удалась. Исключение наружу не выходит."""
    try:
        done = subprocess.run([sys.executable, str(КОРЕНЬ / "scripts" / "self-prompt.py"), "--карточки", "--в",
                               str(КОРЕНЬ / ".claude" / "agents")], capture_output=True, text=True, timeout=120)
    except (OSError, subprocess.SubprocessError):
        return True
    return done.returncode not in (0, 3)


def _эталон_личности() -> str:
    """Каталог эталона из того же источника, что читает self-prompt.py."""
    return os.environ.get("SELF_ETALON_DIR") or конф_модуль.корень_машины() + "/self"


def _позвать_писателя_тревог(args: list) -> None:
    try:
        subprocess.run(_писатель_тревог() + args, capture_output=True, text=True, timeout=60, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        pass


def _сигнал_отказа_печати(detail: str) -> None:
    _позвать_писателя_тревог([
        "--key", "update:self-seal-refused", "--watcher", "update",
        "--title", "Обновление: эталон личности не напечатан (self-seal отказал)",
        "--text", f"После раскладки sudo self-seal отказал ({detail}). Модели читают прежний "
                  f"эталон {_эталон_личности()}. Напечатать эталон по кнопке согласия или "
                  "выдать право sudo на self-seal."])


def _разложить_пакет(archive=None, rollback_of=None) -> tuple:
    """Раскладка пакета в проект И пересборка производных → (раскладка_ок, упавшие).

    Пересборка обязательна: документ устройства собирается из реестра, и без
    неё гейт `check-registry.py` краснеет побайтно — то есть КАЖДОЕ
    обновление откатывалось бы самопроверкой. Упавшие сборщики отдаются
    отдельно от успеха раскладки: см. `_разложить_и_проверить`.
    """
    launched = _launch_layout(archive, rollback_of)
    if not launched and not _rollback_finished(launched, archive, rollback_of):
        return launched, []
    if launched:   # откат с кодом 1 не печатает: эталон ставит только удавшаяся раскладка
        _напечатать_эталон()
        карточки_упали = _пересобрать_карточки()
    else:
        карточки_упали = False
    упавшие = пересобрать_производные()
    if карточки_упали:
        упавшие = [*упавшие, ("карточки помощников", "self-prompt.py --карточки не собрал карточки")]
    # Новый демон без строки cron и без периода метки мёртв и незаметен
    # (находка C7): доустановка добавляет недостающее и ничего не удаляет.
    снимать_расписание = launched and archive is not None and rollback_of is None
    if снимать_расписание:
        _записать_снимок(archive / "crontab.до", _crontab_сейчас())
        _записать_снимок(archive / "harness.conf.до", _конфиг_сейчас())
        _записать_юниты_до(archive)
    # Доустановка прежней версии сводит настройки с образцом НОВОЙ: значение владельца, равное новому
    # умолчанию, она вернула бы к прежнему. Возвращают снимки прямого прогона, не она.
    откат = rollback_of is not None and archive is not None
    до_доустановки = (_crontab_сейчас(), _конфиг_сейчас()) if откат else None
    доставлено = subprocess.run(
        [sys.executable, str(КОРЕНЬ / "scripts" / "install-new.py")],
        capture_output=True, text=True, timeout=300)
    _keep_install_troubles(доставлено.stderr, archive)
    # Перенос — до снимка «после»: откат по снимкам вернёт прежнему коду его имена режима.
    if launched and rollback_of is None:
        _перенести_режим()
    if снимать_расписание:
        _записать_снимок(archive / "crontab.после", _crontab_сейчас())
        _записать_снимок(archive / "harness.conf.после", _конфиг_сейчас())
    elif откат:
        _вернуть_до_доустановки(*до_доустановки)
        снято, не_снято = _снять_строки_новой_версии(rollback_of)
        _записать_снимок(archive / "crontab.снято", "".join(с + "\n" for с in снято))
        if не_снято:
            _записать_снимок(archive / "crontab.не-снято", не_снято)
        _записать_снимок(archive / "harness.conf.перед-откатом", _конфиг_сейчас())
        снято_к, не_снято_к = _снять_строки_конфига_новой_версии(rollback_of)
        _записать_снимок(archive / "harness.conf.снято", "".join(с + "\n" for с in снято_к))
        if не_снято_к:
            _записать_снимок(archive / "harness.conf.не-снято", не_снято_к)
        снято_ю, не_снято_ю = _снять_юниты_новой_версии(rollback_of)
        _записать_снимок(archive / "юниты.снято", "".join(ю + "\n" for ю in снято_ю))
        if не_снято_ю:
            _записать_снимок(archive / "юниты.не-снято", не_снято_ю)
    if launched and archive is not None and rollback_of is None:
        _записать_шаги_после_двери(archive)
    return bool(launched) and доставлено.returncode == 0, упавшие


def _sweep_orphan_alerts() -> None:
    """Тревоги сторожей, которых откат убрал из раскладки, гасить больше некому (находка sample-35).
    Прежняя версия писателя довода может не знать — откат от этого не хуже."""
    writer = _layout_project()[0] / "scripts" / "alert-task.py"
    if not writer.is_file():
        return
    try:
        done = subprocess.run([sys.executable, str(writer), "--sweep-orphans"], capture_output=True,
                              text=True, timeout=120, stdin=subprocess.DEVNULL)
        print(f"[обновление] {_first_line(done.stdout or done.stderr)}")
    except (OSError, subprocess.SubprocessError) as беда:
        print(f"[обновление] тревоги снятых сторожей не погашены: {беда}", file=sys.stderr)


def _lay_out_and_sweep(archive=None, rollback_of=None) -> tuple:
    """Боевая раскладка: `_разложить_пакет`, а после отката — гашение тревог-сирот."""
    outcome = _разложить_пакет(archive=archive, rollback_of=rollback_of)
    if rollback_of is not None:
        _sweep_orphan_alerts()
    return outcome
