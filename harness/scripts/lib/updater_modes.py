# Часть scripts/update.py: перенос режима работы в конфиге.
# Исполняется в пространстве имён update.py (exec), а не импортом: имена частей и точки
# входа общие, и подмена update.<имя> в пробе видна каждой части.

# Один переключатель режима (решение владельца 18.12): «полный» дублировал средний,
# ручку скорости считает судья от нагрузки, хакатон — запись режима, а не срок.
OLD_MODE_NAMES = {"полный": "обычный", "средний": "обычный", "лёгкий": "экономный"}
DROPPED_MODE_KEYS = ("HACKATHON_UNTIL", "SPEED_MODE")
# Средний раньше полного: при обоих слепках обычный наследует запись среднего.
OLD_MODE_SNAPSHOTS = (("лёгкий", "экономный"), ("средний", "обычный"), ("полный", "обычный"))
# [ \t], а не \s: у «КЛЮЧ=» без значения \s съел бы перевод строки, и значение легло бы следом.
CONF_KEY_LINE = re.compile(r"""[ \t]*([A-Z][A-Z0-9_]*)[ \t]*=[ \t]*("[^"]*"|'[^']*'|[^#\s]*)""")


def _hackathon_in_force(until: str, now: datetime) -> bool:
    try:
        срок = datetime.fromisoformat(until)
    except ValueError:      # пусто, «0» — срока нет
        return False
    # Без пояса — не в силе, как у прежнего hackathon._deadline_of: время без пояса не сравнить.
    return срок.tzinfo is not None and срок > now


def _renamed_mode(значения: dict) -> str:
    прежний = значения.get("HARNESS_MODE", "")
    # Пусто пишется явно обычным: читатели не гадают об умолчании (решение управляющего).
    return OLD_MODE_NAMES.get(прежний, прежний) or harness_modes.DEFAULT_MODE


def _migrated_mode(text: str, now: datetime) -> str:
    значения = конф_модуль.из_текста(text)
    if _hackathon_in_force(значения.get("HACKATHON_UNTIL", ""), now):
        return "хакатон"
    return _renamed_mode(значения)


def migrate_mode_conf(text: str, now: datetime | None = None) -> str:
    """harness.conf копии на один переключатель — правкой строк, комментарии и прочее целы.

    Удаление HACKATHON_UNTIL — не потеря: срок в силе перенесён в HARNESS_MODE."""
    режим = _migrated_mode(text, now or datetime.now().astimezone())
    строки = []
    for строка in text.splitlines(keepends=True):
        ключ = CONF_KEY_LINE.match(строка)
        имя = ключ.group(1) if ключ else ""
        if имя in DROPPED_MODE_KEYS:
            continue
        if имя == "HARNESS_MODE" and конф_модуль.из_текста(строка)[имя] != режим:
            строка = f'{строка[:ключ.start(2)]}"{режим}"{строка[ключ.end(2):]}'
        строки.append(строка)
    итог = "".join(строки)
    if "HARNESS_MODE" not in конф_модуль.из_текста(итог):
        итог += f'HARNESS_MODE="{режим}"\n'
    return итог


def migrate_mode_snapshots(state_dir: Path) -> list:
    """Слепки режимов старых имён — под новые → ["старое → новое"].

    Занятое новое имя не перетирается, а лишний старый отходит под не-.json именем: удалять
    слепок — решение владельца (И-1), а *.json в каталоге панель читает как режим."""
    каталог = Path(state_dir) / "modes"
    сделано = []
    for старое, новое in OLD_MODE_SNAPSHOTS:
        слепок, цель = каталог / f"{старое}.json", каталог / f"{новое}.json"
        if not слепок.is_file():
            continue
        if цель.exists():
            цель = каталог / f"{слепок.name}.до-переноса-{datetime.now():%Y%m%d%H%M%S%f}"
        слепок.rename(цель)
        сделано.append(f"{слепок.name} → {цель.name}")
    return сделано


def _save_mode_before_hackathon(текст: str, новый: str, state_dir: Path) -> list:
    """Срок в силе ставит метку хакатон, а значения в конфигах остаются прежнего режима:
    их слепок под новым именем прежнего — дорога назад при первом выходе из хакатона.

    Слепок пишет save_snapshot писателя режима, а не сам harness-mode.py: тот при входе
    правит models.yaml и pipeline.yaml, а их откат выката по снимкам «до/после» не
    возвращает (живые настройки раскладка не трогает)."""
    прежний = _renamed_mode(конф_модуль.из_текста(текст))
    if конф_модуль.из_текста(новый).get("HARNESS_MODE") != "хакатон" or прежний == "хакатон":
        return []
    писатель_режима = _соседний("harness_mode_writer", "harness-mode.py")
    ключи = harness_modes.all_keys(harness_modes.load())
    значения = писатель_режима.read_values(ключи, Path(конф_модуль.путь_harness_conf()),
                                           КОРЕНЬ / "harness" / "config")
    писатель_режима.save_snapshot(state_dir, прежний, значения)
    return [f"слепок {прежний}.json из значений до хакатона"]


def _перенести_режим() -> None:
    """Перенос на копии — под замком живых конфигов: те же файлы пишут harness-mode.py и
    доустановка. Сбой — строка в журнал обновления, поток обновления идёт дальше."""
    try:
        with harness_modes.live_config_lock():
            сделано = _перенести_режим_под_замком()
    except OSError as беда:
        сделано = None
        print(f"[обновление] перенос режима не сделан: {беда}")
    if сделано:    # журнал обновления несёт только сделанное: строка «ничего» — шум на каждом выпуске
        print(f"[обновление] перенос на один переключатель режима: {', '.join(сделано)}")


def _перенести_режим_под_замком() -> list | None:
    текст = _конфиг_сейчас()
    if текст is None:   # непрочитанный конфиг, принятый за пустой, перетёрся бы одной строкой режима
        print("[обновление] перенос режима не сделан: harness.conf не прочитан")
        return None
    новый = migrate_mode_conf(текст)
    state_dir = Path(конф_модуль.panel_state_dir())
    # Слепок — раньше переноса старых: прежний слепок того же режима отойдёт в сторону, а не затрёт свежий.
    сделано = _save_mode_before_hackathon(текст, новый, state_dir)
    if новый != текст:
        писатель.записать_атомарно(Path(конф_модуль.путь_harness_conf()), новый)
        сделано.append("harness.conf")
    return сделано + migrate_mode_snapshots(state_dir)
