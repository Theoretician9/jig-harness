# Часть scripts/update.py: юниты, crontab и конфиг до и после раскладки.
# Исполняется в пространстве имён update.py (exec), а не импортом: имена частей и точки
# входа общие, и подмена update.<имя> в пробе видна каждой части.

def _каталог_юнитов() -> Path:
    return Path(os.environ.get("HARNESS_SYSTEMD_DIR") or "/etc/systemd/system")


def _юниты_харнеса() -> list:
    """Имена юнитов harness-* в каталоге (каталог добавок *.d — не юнит); каталог не читается — OSError."""
    return sorted(п.name for п in _каталог_юнитов().iterdir()
                  if п.name.startswith("harness-") and п.suffix in (".service", ".timer", ".slice"))


def _записать_юниты_до(архив: Path) -> None:
    """Снимок «до» для отката: юниты ставит root-часть после прямого прогона, и без него
    не отличить новые от прежних. Не прочитан — файл `юниты.до.сбой`."""
    try:
        имена = _юниты_харнеса()
    except OSError:
        _записать_снимок(архив / "юниты.до", None)
        return
    _записать_снимок(архив / "юниты.до", "".join(и + "\n" for и in имена))


def _команда_systemctl() -> list:
    return shlex.split(os.environ.get("HARNESS_SYSTEMCTL") or "sudo -n systemctl")


def _снять_юниты_новой_версии(прямой_архив) -> tuple:
    """Откат: harness-юниты «сейчас − до» выключить и убрать → (снятые, слова о не снятых).

    Прав может не быть (юниты root): тогда ничего не падает, а владельцу уходит точная
    команда. Нет снимка «до» — не снимается ничего: разность без него снесла бы прежние юниты."""
    if (прямой_архив / "юниты.до.сбой").exists():
        return [], "снимок юнитов до прямого прогона не прочитан — ничего не снято"
    try:
        до = set((прямой_архив / "юниты.до").read_text(encoding="utf-8").split())
    except OSError:
        return [], ""
    try:
        новые = [ю for ю in _юниты_харнеса() if ю not in до]
    except OSError as беда:
        return [], f"каталог юнитов не прочитан ({беда})"
    снято, беды = [], []
    for юнит in новые:
        файл = _каталог_юнитов() / юнит
        команда_root = (f"sudo systemctl disable --now {юнит} && sudo rm {файл} "
                        f"&& sudo systemctl daemon-reload")
        try:
            готово = subprocess.run([*_команда_systemctl(), "disable", "--now", юнит],
                                    capture_output=True, text=True, timeout=60)
        except (OSError, subprocess.SubprocessError):
            беды.append(f"{юнит} — запустите: {команда_root}")
            continue
        if готово.returncode != 0:
            беды.append(f"{юнит} — запустите: {команда_root}")
            continue
        try:
            файл.unlink()
        except OSError:
            беды.append(f"{юнит} выключен, файл остался — запустите: sudo rm {файл} && sudo systemctl daemon-reload")
            continue
        снято.append(юнит)
    if снято:
        try:
            subprocess.run([*_команда_systemctl(), "daemon-reload"], capture_output=True,
                           text=True, timeout=60)
        except (OSError, subprocess.SubprocessError):
            беды.append("daemon-reload не выполнен — запустите: sudo systemctl daemon-reload")
    return снято, "; ".join(беды)


def _слова_о_снятых_юнитах(архив_отката) -> str:
    слова = ""
    try:
        снято = (архив_отката / "юниты.снято").read_text(encoding="utf-8").split()
        слова = f" Снято из systemd (юниты новой версии): {'; '.join(снято)}." if снято else ""
    except OSError:
        pass
    try:
        не_снято = (архив_отката / "юниты.не-снято").read_text(encoding="utf-8").strip()
    except OSError:
        return слова
    return f"{слова} юниты не сняты: {не_снято}." if не_снято else слова


def _crontab_сейчас() -> str | None:
    """Текст crontab; «no crontab for» — пусто законно; None — снять не удалось.

    Сбой, принятый за пустой crontab, делает «после − до» равным всему crontab, и откат
    снял бы строки владельца."""
    try:
        готово = subprocess.run(["crontab", "-l"], capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.SubprocessError):
        return None
    if готово.returncode == 0:
        return готово.stdout
    return "" if "no crontab for" in готово.stderr else None


def _записать_снимок(путь: Path, текст: str | None) -> None:
    """Снимок crontab или harness.conf; не снятый — файл `<имя>.сбой`: откат отличит сбой от раскладки без расписания."""
    try:
        if текст is None:
            (путь.parent / f"{путь.name}.сбой").write_text("снимок не прочитан\n", encoding="utf-8")
        else:
            путь.write_text(текст, encoding="utf-8")
    except OSError as беда:
        print(f"[обновление] снимок {путь.name} не записан: {беда}")


def _записать_crontab(текст: str) -> str:
    """Беда словами или пусто."""
    отказ = schedule_guard.refusal()
    if отказ:
        return отказ
    try:
        готово = subprocess.run(["crontab", "-"], input=текст, text=True, capture_output=True, timeout=30)
    except (OSError, subprocess.SubprocessError) as беда:
        return str(беда)
    return "" if готово.returncode == 0 else готово.stderr.strip() or f"crontab - вернул код {готово.returncode}"


def _вернуть_до_доустановки(crontab: str | None, конфиг: str | None) -> None:
    """Расписание и настройки — какими были до доустановки отката; не прочитанное (None) не пишется."""
    беда = _записать_crontab(crontab) if crontab is not None and _crontab_сейчас() != crontab else ""
    if конфиг is not None and _конфиг_сейчас() != конфиг:
        try:
            писатель.записать_атомарно(Path(конф_модуль.путь_harness_conf()), конфиг)
        except OSError as сбой:
            беда = f"{беда} harness.conf: {сбой}".strip()
    if беда:
        print(f"[обновление] состояние до доустановки отката не возвращено: {беда}", file=sys.stderr)


def _снять_строки_новой_версии(прямой_архив) -> tuple:
    """Откат: из нынешнего crontab снять строки, которые добавила доустановка прямого
    прогона (после − до), по точному совпадению строки → (снятые строки, почему не снято).

    Доустановка только добавляет, и без снятия прежняя версия держит задания новой.
    Прочие строки, в том числе владельца с тем же именем задания, не трогаются. Нет
    снимка «до» или «после» — не снимается ничего: разность без них снесла бы чужое."""
    if any((прямой_архив / f"crontab.{снимок}.сбой").exists() for снимок in ("до", "после")):
        return [], "снимок crontab до доустановки не прочитан"
    try:
        до = (прямой_архив / "crontab.до").read_text(encoding="utf-8").splitlines()
        после = (прямой_архив / "crontab.после").read_text(encoding="utf-8").splitlines()
    except OSError:
        return [], ""
    добавлено = set(после) - set(до)
    нынешний = _crontab_сейчас()
    if нынешний is None:
        return [], "crontab не прочитан"
    строки = нынешний.splitlines()
    снято = [с for с in строки if с in добавлено]
    # Переписанная доустановкой строка (новое время, обёртка) — пара: снять новую и не вернуть
    # прежнюю значит оставить копию без задания.
    новые = _строки_после_отката(строки, до, после)
    if новые == строки:
        return [], ""
    беда = _записать_crontab("".join(с + "\n" for с in новые))
    return ([], беда) if беда else (снято, "")


def _конфиг_сейчас() -> str | None:
    """Текст живого harness.conf; нет файла — пусто законно; None — прочитать не удалось.

    Тот же договор, что у crontab: сбой, принятый за пустой конфиг, сделал бы «после − до»
    равным всему конфигу, и откат снёс бы ключи владельца."""
    try:
        return Path(конф_модуль.путь_harness_conf()).read_text(encoding="utf-8")
    except FileNotFoundError:
        return ""
    except (OSError, UnicodeDecodeError):
        return None


def _строки_после_отката(нынешние, до, после) -> list:
    """Строки «после − до» убрать, строки «до − после» вернуть на прежнее место.

    Дописанное владельцем после укладки в обе разности не входит и остаётся. Изменённая
    доустановкой строка (метки HEARTBEAT_PERIODS) — это пара: новая уходит, прежняя
    встаёт на место новой, а не в конец файла."""
    добавлено, было_после = set(после) - set(до), set(после)
    прежние = iter([с for с in до if с not in было_после])
    итог = []
    for строка in нынешние:
        if строка not in добавлено:
            итог.append(строка)
        elif (вернуть := next(прежние, None)) is not None:
            итог.append(вернуть)
    return итог + list(прежние)


def _снять_строки_конфига_новой_версии(прямой_архив) -> tuple:
    """Откат: вернуть harness.conf к состоянию до доустановки прямого прогона →
    (снятые строки, почему не снято).

    Доустановка дописывает метки и ключи новой версии, и без возврата сторож пульса
    объявляет демоны новой версии мёртвыми (копия сети 20.11). Нет снимка
    «до» или «после» — не снимается ничего. Ничего не изменилось — файл не пишется."""
    if any((прямой_архив / f"harness.conf.{снимок}.сбой").exists() for снимок in ("до", "после")):
        return [], "снимок harness.conf до доустановки не прочитан"
    try:
        до = (прямой_архив / "harness.conf.до").read_text(encoding="utf-8").splitlines()
        после = (прямой_архив / "harness.conf.после").read_text(encoding="utf-8").splitlines()
    except OSError:
        return [], ""
    нынешний = _конфиг_сейчас()
    if нынешний is None:
        return [], "harness.conf не прочитан"
    строки = нынешний.splitlines()
    добавлено = set(после) - set(до)
    снято = [с for с in строки if с in добавлено]
    новые = _строки_после_отката(строки, до, после)
    if новые == строки:
        return [], ""
    файл = Path(конф_модуль.путь_harness_conf())
    try:
        # Копия до записи (И-1) — снимок «перед-откатом» в архиве отката, его пишет вызывающий:
        # копия панели легла бы в живой LOG_DIR и из пробы.
        писатель.записать_атомарно(файл, "".join(с + "\n" for с in новые))
    except OSError as беда:
        return [], str(беда)
    return снято, ""


def _слова_о_снятом_конфиге(архив_отката) -> str:
    """Слова канала называют только КЛЮЧИ: значение строки конфига бывает паролем
    (учётка Postgres стенда), а сообщение уходит в Telegram (И-3)."""
    слова = ""
    try:
        снято = (архив_отката / "harness.conf.снято").read_text(encoding="utf-8").splitlines()
        ключи = sorted({с.split("=", 1)[0].strip() for с in снято})
        слова = f" Возвращено в harness.conf (ключи новой версии): {', '.join(ключи)}." if ключи else ""
    except OSError:
        pass
    try:
        не_снято = (архив_отката / "harness.conf.не-снято").read_text(encoding="utf-8").strip()
    except OSError:
        return слова
    return f"{слова} не возвращено в harness.conf: {не_снято}." if не_снято else слова


def _слова_о_снятом_crontab(архив_отката) -> str:
    слова = ""
    try:
        снято = (архив_отката / "crontab.снято").read_text(encoding="utf-8").splitlines()
        слова = f" Снято из расписания (строки новой версии): {'; '.join(снято)}." if снято else ""
    except OSError:
        pass
    try:
        не_снято = (архив_отката / "crontab.не-снято").read_text(encoding="utf-8").strip()
    except OSError:
        return слова
    return f"{слова} не снято из расписания: {не_снято}." if не_снято else слова


def _записать_шаги_после_двери(archive) -> None:
    """Карточки, производные и доустановка пишут в проект после раскладчика: их записи —
    в тот же журнал отката (снимок «до» раскладчик положил в архив)."""
    записано = subprocess.run(
        [sys.executable, "-B", str(КОРЕНЬ / "scripts" / "lib" / "layout_after.py"), "record",
         str(КОРЕНЬ), str(archive)],
        capture_output=True, text=True, timeout=300)
    строка = (записано.stdout or записано.stderr).strip().splitlines()
    print(f"[обновление] {строка[-1] if строка else 'журнал шагов после двери: без ответа'}")


def _retention_words(archive: Path) -> str:
    """Сменённые постановкой числа хранения копий — владельцу, с прежним значением: меньшее число удаляет старое."""
    try:
        before, after = (конф_модуль.из_текста((archive / f"harness.conf.{when}").read_text(encoding="utf-8"))
                         for when in ("до", "после"))
    except OSError:
        return ""
    # Ключи поимённо: в BACKUP_DBS лежит команда дампа, а в ней бывает пароль (И-3).
    changed = [f"{key}: было {before[key]}, стало {after[key]}"
               for key in ("BACKUP_KEEP_DAYS", "BACKUP_PRE_DEPLOY_KEEP", "BACKUP_UPDATE_KEEP")
               if key in before and before[key] != after.get(key, before[key])]
    if not changed:
        return ""
    return (f" Изменилось, сколько резервных копий хранить на сервере: {'; '.join(changed)}. Лишние старые уйдут, "
            "когда накопятся новые целые, не раньше третьей ночи. Вернуть своё число — напиши мне: впишу его "
            "в harness.conf, и обновления его больше не сменят.")
