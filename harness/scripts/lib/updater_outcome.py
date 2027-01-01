# Часть scripts/update.py: итог отката и перезапуск служб.
# Исполняется в пространстве имён update.py (exec), а не импортом: имена частей и точки
# входа общие, и подмена update.<имя> в пробе видна каждой части.

def _judge_refusal_words(verdict) -> str:
    """Причина «не поставлено» от суда до постановки; пусто — суд не отказал."""
    if not verdict.refusal:
        return ""
    why = f". Причины: {слова_о_причинах(verdict.reds)}" if verdict.reds else ""
    return f"выпуск не прошёл проверку до постановки: {verdict.refusal}{why}. Пакет и проект не тронуты"


def _judge_trouble_words(verdict) -> str:
    """Сбой самого суда: выпуск встал прежней дорогой, и это названо."""
    return f" Проверка до постановки не удалась ({verdict.trouble}), выпуск проверен после неё." if verdict.trouble else ""


def _rollback_finished(launched, archive, rollback_of) -> bool:
    """Откат дошёл до «итог», но дверь вернула 1 (занятый путь): файлы уже разложены, и проект
    без пересборки производных остался бы с производными новой версии."""
    if launched is not False and not isinstance(launched, LayoutFailed) or rollback_of is None or archive is None:
        return False
    journal = layout_journal.read_journal(archive)[0]
    return journal is not None and journal.mode == "откат" and journal.has_total


def _new_files_count(forward) -> int | None:
    """Сколько файлов новой версии положил прямой прогон; None — журнал не прочитан."""
    journal, reason = layout_journal.read_journal(forward)
    if journal is None:
        return 0 if reason is None else None
    return layout_journal.count_new_version_files(journal)


def _in_parens(count: int | None) -> str:
    return "" if count is None else f" ({count})"


def _rollback_report(forward, rollback, result) -> tuple[str, dict | None]:
    """Слова владельцу об откатной раскладке и её итог по журналу отката (или None).

    «Убраны: 0» без журнала отката была бы ложью: раскладчик без Ф-г игнорирует
    довод --откат и раскладывает прежнюю версию как обычно."""
    count = _new_files_count(forward)
    journal, reason = layout_journal.read_journal(rollback)
    outcome = layout_journal.rollback_outcome(journal) if journal is not None else None
    finished = outcome is not None and outcome["по журналу"]
    if isinstance(result, LayoutTimedOut):
        if finished and not journal.has_total:
            return (f" Откат оборван по времени: возвращено {outcome['снято'] + outcome['возвращено']}, "
                    f"осталось {outcome['строк без готово']}."), None
        return (f" Откат оборван по времени: файлы новой версии могут остаться"
                f"{_in_parens(count)}."), None
    if isinstance(result, LayoutNotStarted):
        return f" Файлы новой версии не убраны{_in_parens(count)}: {result.reason.rstrip('.')}.", None
    if not result and finished and journal.has_total:
        return _occupied_words(outcome), outcome
    if not result:
        return (" Внимание: раскладка прежней версии не удалась — проект может "
                "нести устаревшие производные."), None
    if reason:
        return (f" Файлы новой версии не убраны{_in_parens(count)}: "
                f"журнал отката не прочитан: {reason}."), None
    if not finished:
        return (" Файлы новой версии не убраны: прежняя версия раскладчика "
                "откатывать по журналу не умеет."), None
    return _rollback_words(outcome), outcome


def _rollback_words(outcome: dict) -> str:
    words = (f" Файлы новой версии убраны: {outcome['снято']}. "
             f"Свои файлы возвращены: {outcome['возвращено']}.")
    kept = Counter(why for why, _ in outcome["оставлено"])
    edited = kept.pop("правлен после обновления", 0)
    if edited:
        words += f" Оставлено на месте (правлены после обновления): {edited}."
    other = sum(kept.values())
    if other:
        words += f" Оставлено на месте по другим причинам: {other}."
    return words


def _occupied_words(outcome: dict) -> str:
    busy = [path for why, path in outcome["оставлено"] if why == "занято"]
    if not busy:
        return _rollback_words(outcome)
    return (f"{_rollback_words(outcome)} Есть занятые пути, не возвращены ({len(busy)}): "
            f"{', '.join(busy[:5])}. Производные пересобраны.")


def _orphan_report(archives) -> tuple[str, list]:
    """Прошлые раскладки без итога, которые разобрала эта постановка (прямой или откатный
    прогон назвал свой архив в строке «разобран»). Числа берутся из журналов, а не из
    вывода двери: вывод могли не прочесть."""
    project = конф_модуль.конфиг().get("PROJECT_NAME", "")
    found = layout_journal.resolved_by_archive(
        str(_layout_root()), project, {str(archive) for archive in archives})
    names = [[Path(str(archive)).name, k] for archive, k in found]
    words = "".join(
        f" Прошлая раскладка оборвалась на середине: {k} {_plural_ru(k, 'файл', 'файла', 'файлов')} без итога."
        for _, k in names)
    return words, names


def _archive_line(result: dict) -> str | None:
    """Строка журнала обновления: где архив раскладки и что в нём; архива нет — нет строки."""
    archive = result.get("архив раскладки")
    journal = layout_journal.read_journal(archive)[0] if archive else None
    if journal is None:
        return None
    kinds = Counter(action.kind for action in journal.actions)
    return (f"[обновление] архив раскладки: {archive}; перекрыто {kinds['перекрыт']}, "
            f"новых {kinds['положен-новый']}, снято {kinds['снят']}")


CGROUP_FILE = Path("/proc/self/cgroup")
_own_units: list = []   # службы, чей перезапуск убьёт этот процесс: ждут его конца


def _inside_unit(unit: str) -> bool:
    """Процесс живёт в cgroup этой службы? `setsid` и `nohup` из неё не выводят."""
    try:
        return any(unit in line.strip().split("/") for line in CGROUP_FILE.read_text(encoding="utf-8").splitlines())
    except OSError:
        return False


RESTART_TIMEOUT_SEC = 120


def _cgroup_hidden() -> bool:
    """В cgroup процесса нет ни одного имени (`0::/`): свою службу по ней не узнать."""
    try:
        lines = CGROUP_FILE.read_text(encoding="utf-8").splitlines()
    except OSError:
        return True
    return not any(line.split(":", 2)[-1].strip("/") for line in lines)


def _restart_unit(unit: str) -> bool:
    try:
        done = subprocess.run(["sudo", "-n", "systemctl", "restart", unit],
                              capture_output=True, timeout=RESTART_TIMEOUT_SEC).returncode == 0
        trouble = "" if done else "не перезапущена и работает на прежнем коде"
    # PermissionError — тот же предел: sudo — процесс root, и снять его по пределу ядро не даёт.
    except (subprocess.TimeoutExpired, PermissionError):
        done, trouble = False, (f"не подтвердила перезапуск за {RESTART_TIMEOUT_SEC} с и может работать "
                                f"на прежнем коде")
    if trouble:
        print(f"[обновление] {unit} {trouble}. Перезапустить: sudo systemctl restart {unit}", file=sys.stderr)
    # Отказ в чужой службе — нехватка прав, её везёт строителю отчёт установки (root-часть).
    if trouble and (unit in _own_units or "не подтвердила" in trouble):
        _сказать_владельцу(f"Служба {unit} {trouble}.")
    return done


def _перезапустить_службы() -> bool:
    """Носители обновлённого кода — RESTARTED_UNITS, диспетчер последним.

    Службу, из которой запущен сам обновлятор, systemd гасит вместе с ним (KillMode=control-group,
    находка копии сети 23.12.2026): её перезапуск откладывается до конца процесса. Выйти из cgroup
    самому нельзя: у агента копии нет ни root на systemd-run, ни своей шины systemd --user."""
    _own_units[:] = [unit for unit in RESTARTED_UNITS if _inside_unit(unit)]
    return all([_restart_unit(unit) for unit in RESTARTED_UNITS if unit not in _own_units])


def _restart_own_units() -> None:
    """Последнее действие процесса: на удавшемся перезапуске он здесь и кончается."""
    for unit in _own_units:
        print(f"[обновление] последним шагом перезапускаю {unit}: обновлятор запущен из неё")
        _restart_unit(unit)
