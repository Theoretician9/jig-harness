# Часть scripts/work-queue.py: что поднимает карточку: слово владельца, стоящий поезд, тревоги сторожей.
# Исполняется в пространстве имён work-queue.py (exec), а не импортом: имена частей и точки
# входа общие, и подмена функции прибора в пробе видна каждой части.

def внимание_владельца(журнал: str | Path | None = None, суток: int = 3,
                       сейчас: float | None = None) -> dict:
    """{id сообщения: слово} по журналу, который ведёт ДИСПЕТЧЕР канала.

    Признак срочности ставит тот, чьи это слова, а не тот, кому он выгоден:
    агент этот файл только читает (находка ревью C-10 — та же, по которой
    отвергнуто поле priority в карточке).

    Просроченное не возвращается: у пометки обязан быть срок, иначе через
    неделю она поднимает наверх то, что владелец давно забыл.
    """
    import json
    import time
    файл = Path(журнал) if журнал else Path(
        конф.log_dir()) / "внимание.jsonl"
    сейчас = time.time() if сейчас is None else сейчас
    итог = {}
    try:
        строки = файл.read_text(encoding="utf-8").splitlines()
    except OSError:
        return итог
    for строка in строки:
        try:
            запись = json.loads(строка)
            ид = str(запись["id"])
            когда = float(запись.get("метка") or ид)
        except (ValueError, KeyError, TypeError):
            continue          # битую строку журнала пропускаем, но не падаем
        if сейчас - когда <= суток * 86400:
            итог[ид] = запись.get("слово") or "прямое слово владельца"
    return итог


def _источник_метка(задача: dict) -> float:
    """Метка времени сообщения, из которого заведена задача. Нет — 0."""
    сырое = str(задача.get("источник") or "")
    метки = формы.ИСТОЧНИК_INBOX.findall(сырое)
    значения = []
    for м in метки:
        try:
            значения.append(float(м))
        except ValueError:
            continue
    return max(значения) if значения else 0.0


def train_days(rule: dict) -> list[dict]:
    """Записи дня поезда (train.day) из журнала правила «поезд_стоит»."""
    return [r for r in _конверты(Path(конф.log_dir()) / rule["журнал"]) if r.get("event") == "train.day"]


def отказов_подряд(days: list[dict]) -> int:
    """Отказов дня поезда подряд в конце журнала; любой иной исход счёт обнуляет."""
    итог = 0
    for запись in days:
        итог = итог + 1 if запись.get("outcome") == "refused" else 0
    return итог


def quarantine_cards(rule: dict) -> tuple[set, str]:
    """Карточки карантина ворот и причина, если файл не прочитан: «не прочитал» — не «пусто»."""
    root = Path(конф.конфиг().get("PROJECT_DIR") or Path(__file__).resolve().parent.parent)
    try:
        body = yaml_fast.load((root / rule["карантин"]).read_text(encoding="utf-8")) or {}
    except FileNotFoundError:
        return set(), ""
    except (OSError, yaml.YAMLError) as error:
        return set(), f"карантин не прочитан ({rule['карантин']}: {type(error).__name__})"
    return {entry.get("карточка") for entry in body.get("карантин") or []}, ""


def train_line(rule: dict) -> str:
    """Строка о поезде для сводки старта смены: то же правило, что поднимает держателей."""
    journal = Path(конф.log_dir()) / rule["журнал"]
    if journal.exists():
        journal.open().close()      # нечитаемый журнал — отказ вызова, а не «журнала нет»
    days = train_days(rule)
    if not days:
        return "поезд: журнала нет"
    last = next((r["ts"] for r in reversed(days) if r["data"].get("решение") == "выпуск"), "не было")
    refused = отказов_подряд(days)
    if refused < rule["отказов"]:
        return f"поезд: последний выпуск {last}"
    reason = days[-1]["data"].get("причина") or "?"
    unread = quarantine_cards(rule)[1]
    return (f"⚠ ПОЕЗД СТОИТ: последний выпуск {last}, отказов {refused}, причина: {reason}"
            + (f"; {unread} — держатели только по тревогам" if unread else ""))


def держат_поезд(data: dict, наст: dict) -> dict[str, int]:
    """{id: отказов} карточек, которые держат стоящий поезд; поезд едет — пусто.

    Держатели — из того, что уже пишет машина: поле «карточка» записей
    карантина ворот (чек-лист выпуска судит их сроки) и источник тревог поезда
    (alert-task.py). Порог, журнал и префиксы — данные queue.yaml."""
    правило = наст.get("поезд_стоит") or {}
    if not правило:
        return {}
    отказов = отказов_подряд(train_days(правило))
    if отказов < правило["отказов"]:
        return {}
    ид, unread = quarantine_cards(правило)
    if unread:
        print(f"work-queue: {unread} — держатели поезда только по тревогам", file=sys.stderr)
    тревоги = tuple(карточки_общие.ALERT_SOURCE_PREFIX + п for п in правило.get("тревоги") or [])
    ид |= {т.get("id") for line in data.get("lines") or [] for т in line.get("tasks") or []
           if тревоги and str(т.get("источник") or "").startswith(тревоги)}
    return {и: отказов for и in ид if и}


def тревоги_сторожей(data: dict) -> dict:
    """{id: ключ} открытых тревог по журналу, который пишет сторож
    (alert-task.py). Признак ставит демон, а не смена: поле в карте пишет тот,
    кому оно выгодно (находка ревью C-10)."""
    журнал = Path(конф.log_dir()) / карточки_общие.JOURNAL_NAME
    return карточки_общие.alert_weights(str(журнал), data)
