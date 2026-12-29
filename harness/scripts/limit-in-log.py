#!/usr/bin/env python3
"""Лимит подписки в журнале сессии: машинный факт, а не догадка по экрану.

CLI пишет в транскрипт запись с `"error": "rate_limit"` и `"apiErrorStatus": 429`
в момент отказа. Это ФАКТ: слово «лимит» я и сам печатаю в отчётах, а экранный
признак угадывает чужой текст.

Один источник для двух сторожей. До 13.09.2026 разбор жил heredoc-ом внутри
`session-warden.sh`, и второму сторожу (ежеминутному `limit-watch.sh`) пришлось
бы его скопировать — а две копии одного признака расходятся молча, и
разошедшаяся половина молчит ровно тогда, когда нужна.

Прогон:
    python3 scripts/limit-in-log.py <транскрипт>   # минуты с последнего 429
    python3 scripts/limit-in-log.py --свежайший <транскрипт…>  # то же по самому свежему отказу из всех
    python3 scripts/limit-in-log.py --сброс-числом <транскрипт>  # unix-время обновления
    python3 scripts/limit-in-log.py --отказ-доступа <транскрипт>  # 403: подписка не пускает
    python3 scripts/limit-in-log.py --selftest
Код возврата: 0 — отказ найден (минуты на stdout), 1 — записей нет.
"""
import datetime
import json
import re
import os
import sys
import time
from pathlib import Path

# Хвост, а не весь файл: транскрипт растёт до сотен мегабайт, а нас интересует
# последний отказ. То же число, что у остальных веток сторожа.
ХВОСТ_БАЙТ = int(os.environ.get("STALL_TAIL_BYTES", 4_000_000))
# Экран /usage округляет: «99 %» у ещё полного окна — не свобода.
LIFTED_BELOW_PCT = 95


def _отказ_лимита(запись: dict) -> bool:
    """Отказ по лимиту называет САМ CLI своими полями — не наш поиск слов. Синтетическая
    запись об ошибке API без срока (перегрузка, сеть) лимитом не считается."""
    return (запись.get("error") == "rate_limit" or запись.get("apiErrorStatus") == 429
            or (запись.get("isApiErrorMessage") is True and _resets_at(запись) is not None))


def минут_с_отказа(путь: str, хвост: int = ХВОСТ_БАЙТ, сейчас: float | None = None):
    """→ минуты с последнего отказа 429, либо None — отказов нет."""
    сейчас = сейчас if сейчас is not None else time.time()
    try:
        with open(путь, "rb") as файл:
            файл.seek(0, os.SEEK_END)
            начало = max(0, файл.tell() - хвост)
            файл.seek(начало)
            куски = файл.read().decode("utf-8", errors="replace")
    except OSError:
        return None
    последняя = None
    for строка in куски.splitlines():
        # Дешёвый отсев до разбора JSON: строк в транскрипте десятки тысяч.
        if "rate_limit" not in строка and "429" not in строка:
            continue
        try:
            запись = json.loads(строка)
        except ValueError:
            continue
        if _отказ_лимита(запись):
            метка = запись.get("timestamp")
            if метка:
                последняя = метка
    if not последняя:
        return None
    try:
        момент = datetime.datetime.fromisoformat(str(последняя).replace("Z", "+00:00"))
    except ValueError:
        return None
    return int((сейчас - момент.timestamp()) // 60)


def newest_refusal_min(paths: list) -> int | None:
    """Минуты с самого свежего отказа 429 среди транскриптов; отказов нет — None.

    Помощников у смены десятки: один запуск судьи на всех, а не по запуску на каждого.
    """
    found = []
    for path in paths:
        try:
            found.append(минут_с_отказа(path))
        except Exception as error:  # noqa: BLE001 — негодный транскрипт одного помощника не прячет отказ другого
            print(f"{path}: {type(error).__name__}: {error}", file=sys.stderr)
    return min((minutes for minutes in found if minutes is not None), default=None)


# Тот же факт, второй носитель: headless-прогон демона в журнал сессии не
# пишет — он получает отказ ТЕКСТОМ на экран («You've hit your weekly limit ·
# resets Sep 16, 6pm»). Судья обязан быть один: копия разбора внутри обёртки
# разошлась бы с этим прибором молча (случай 13.09.2026 — демоны принимали
# лимит за обычную неудачу и молчали двое суток).
СЛОВА_ЛИМИТА = re.compile(r"hit your .*limit|rate limit|429|usage limit",
                          re.IGNORECASE)
# Срок называют две фразы CLI: «resets 5:30pm» в отказе и «continuing
# automatically at 5:30pm» в заметке о лимите. Хвост «(error type…» — не срок:
# в срок входят только час и пояс «(Asia/Qostanay)», а скобка с пробелом внутри
# его обрывает. Перевода строки нет в классе отрицания — тот же капкан, что «\s
# включает \n»: совпадение тянулось через десятки строк и сообщение владельцу
# выходило на 15 КБ (находка CRITICAL-2 ревью 27.09.2026).
_СБРОС = re.compile(r"(?:resets(?:\s+at)?|continuing automatically at)\s+"
                    r"(?P<срок>[^·|\n\r(]+(?:\([\w/+\-]+\))?)", re.IGNORECASE)
# Сколько знаков строки сброса имеет смысл: владельцу нужен час, не простыня.
ПОТОЛОК_СТРОКИ = 200


# Часы вида «6pm», «3:10 PM» — в 24-часовые. Владелец 17.10.2026: «время
# должно быть в 24 часовом формате, написано все должно быть человеческим
# языком»; CLI печатает свой отказ по-американски («resets 3:10pm»), и этот
# текст уходил владельцу как есть. Перевод живёт ЗДЕСЬ, у судьи лимита: второй
# перевод того же часа в другом файле разъехался бы молча.
_ЧАС_AMPM = re.compile(r"\b(\d{1,2})(?::(\d{2}))?\s*([ap])\.?m\.?\b", re.IGNORECASE)


def в_24_часа(текст: str) -> str:
    """«resets 3:10pm (Asia/Qostanay)» → «resets 15:10 (Asia/Qostanay)»."""
    def заменить(совпадение: "re.Match[str]") -> str:
        часы = int(совпадение.group(1)) % 12
        if совпадение.group(3).lower() == "p":
            часы += 12
        return f"{часы:02d}:{совпадение.group(2) or '00'}"
    return _ЧАС_AMPM.sub(заменить, текст)


def лимит_в_тексте(текст: str) -> str | None:
    """Отказ по лимиту в выводе CLI → строка сброса (или «срок не назван»).

    None означает «это не лимит»: обычная неудача модели обязана остаться
    обычной неудачей, иначе демон начнёт пропускать работу без причины.
    """
    if not СЛОВА_ЛИМИТА.search(текст):
        return None
    найдено = _СБРОС.search(текст)
    # Времени нет — «resets None», пустая строка: часа, которого CLI не назвал,
    # не выдумываем. Пояс в скобках — часть срока: обрезка по «)» давала
    # «6pm (Asia/Qostanay», а владелец читает именно час.
    if not найдено or not re.search(r"\d", найдено.group("срок")):
        return "срок сброса CLI не назвал"
    # «resets 15:10» → «обновится в 15:10»: строка идёт ВЛАДЕЛЬЦУ, а он читает
    # час, а не английское слово (его правило 17.10.2026 — человеческим языком).
    return "обновится в " + в_24_часа(найдено.group("срок").strip()[:ПОТОЛОК_СТРОКИ])


def сброс_из_журнала(путь: str, хвост: int = ХВОСТ_БАЙТ,
                    сейчас: float | None = None) -> tuple[int, str] | None:
    """Когда обновится лимит по ПОСЛЕДНЕЙ записи отказа: (минут, «в HH:MM»).

    `None` — записей отказа в хвосте журнала нет.

    Время берётся ЧИСЛОМ из поля `resetsAt`, которое печатает сам CLI, а не
    разбором человеческой строки «resets 9pm»: разбор текста на журнале сессии
    ловил «429» внутри обычного JSON и цитату исходника сторожа, то есть
    объявлял лимит почти всегда, а захваченный кусок тянулся на 15 КБ и ломал
    сообщение владельцу целиком (CRITICAL-1 и CRITICAL-2 ревью 27.09.2026).
    Берётся ПОСЛЕДНЯЯ запись: первая в файле может быть недельной давности.
    """
    сейчас = сейчас if сейчас is not None else time.time()
    последний = сброс_числом(путь, хвост)
    if not последний:
        return None
    осталось = int((последний - сейчас) // 60)
    часы, минуты = divmod(max(0, осталось), 60)
    сколько = f"{часы} ч {минуты} мин" if часы else f"{минуты} мин"
    когда = datetime.datetime.fromtimestamp(последний).strftime("%H:%M")
    return осталось, f"в {когда}, через {сколько}"


def сброс_числом(путь: str, хвост: int = ХВОСТ_БАЙТ) -> int | None:
    """Unix-время обновления лимита по ПОСЛЕДНЕЙ записи отказа; None — записей нет.

    Числом его просит метка остановки (`limit_mark.py --поставить limit
    --сброс`), строкой — сообщение владельцу. Разбор один: час, разобранный
    дважды, разъезжается молча.
    """
    try:
        with open(путь, "rb") as файл:
            файл.seek(0, os.SEEK_END)
            файл.seek(max(0, файл.tell() - хвост))
            куски = файл.read().decode("utf-8", errors="replace")
    except OSError:
        return None
    последний = None
    for строка in куски.splitlines():
        if "resetsAt" not in строка:
            continue
        try:
            запись = json.loads(строка)
        except ValueError:
            continue
        метка = _resets_at(запись) if _отказ_лимита(запись) else None
        if метка:
            последний = метка
    return последний


def _resets_at(узел) -> int | None:
    """Значение `resetsAt` из записи, на любой глубине. Unix-время в секундах."""
    if isinstance(узел, dict):
        for ключ, значение in узел.items():
            if ключ == "resetsAt" and isinstance(значение, (int, float)):
                return int(значение)
            найдено = _resets_at(значение)
            if найдено:
                return найдено
    elif isinstance(узел, list):
        for значение in узел:
            найдено = _resets_at(значение)
            if найдено:
                return найдено
    return None


# Поток `--output-format stream-json --verbose`: отказ называют ПОЛЯ события
# result, а не слова. Слова судили бы и ответ модели — check-builder пишет
# пробы про лимиты, и «429» в его ответе объявлялся лимитом подписки.
def события_потока(текст: str) -> list[dict]:
    """JSON-события вывода; строки не-JSON (stderr, шум) пропускаются."""
    найдено = []
    for строка in текст.splitlines():
        if not строка.startswith("{"):
            continue
        try:
            событие = json.loads(строка)
        except ValueError:
            continue
        if isinstance(событие, dict) and "type" in событие:
            найдено.append(событие)
    return найдено


def итог_потока(события: list[dict]) -> dict | None:
    итоги = [e for e in события if e["type"] == "result"]
    return итоги[-1] if итоги else None


def _сброс_отказа(события: list[dict]) -> int | None:
    """resetsAt отказа: ПОСЛЕДНИЙ из assistant.api_error_params и rejected.

    allowed_warning — предупреждение о другом окне, его час не срок отказа.
    """
    метка = None
    for e in события:
        if e["type"] == "assistant":
            инфо = (e.get("api_error_params") or {}).get("rate_limit_info")
        elif e["type"] == "rate_limit_event":
            инфо = e.get("rate_limit_info")
            if (инфо or {}).get("status") != "rejected":
                инфо = None
        else:
            continue
        число = (инфо or {}).get("resetsAt")
        if isinstance(число, (int, float)):
            метка = int(число)
    return метка


def лимит_в_итоге(события: list[dict], итог: dict) -> str | None:
    """Строка сброса, если result — отказ по лимиту; None — не лимит."""
    if итог.get("is_error") is not True:
        return None
    по_полям = (итог.get("api_error") == "usage_limit_reached"
                or итог.get("api_error_status") == 429)
    текст = лимит_в_тексте(str(итог.get("result", "")))
    # Неизвестный вид отказа считается отсутствующим: CLI переименует вид, а
    # лимит должен остаться лимитом. Но текст судится ТОЛЬКО при is_error.
    if not по_полям and текст is None:
        return None
    число = _сброс_отказа(события)
    if число:
        return "обновится в " + datetime.datetime.fromtimestamp(число).strftime("%H:%M")
    return текст or "срок сброса CLI не назвал"


def строка_расхода(события: list[dict], итог: dict, демон: str, когда: str) -> dict:
    """Расход берётся из result.usage: у assistant счётчик промежуточный."""
    расход = итог.get("usage") or {}
    начало = next((e for e in события if e["type"] == "system"), {})
    return {"когда": когда, "демон": демон, "модель": начало.get("model"),
            "session_id": итог.get("session_id"),
            "total_cost_usd": итог.get("total_cost_usd"),
            "input_tokens": расход.get("input_tokens"),
            "output_tokens": расход.get("output_tokens"),
            "cache_creation_input_tokens": расход.get("cache_creation_input_tokens"),
            "cache_read_input_tokens": расход.get("cache_read_input_tokens"),
            "num_turns": итог.get("num_turns"), "duration_ms": итог.get("duration_ms"),
            "is_error": итог.get("is_error"), "api_error": итог.get("api_error")}


def в_потоке(путь: str, режим: str = "суд", демон: str = "", когда: str = "") -> int:
    """Судья потока. Коды: 0 лимит, 1 нет, 2 файл не прочитан, 3 нет result."""
    try:
        текст = Path(путь).read_text(encoding="utf-8", errors="replace")
    except OSError as беда:
        print(f"вывод не прочитан: {беда}", file=sys.stderr)
        return 2
    события = события_потока(текст)
    if not события:
        # Вывод без единого события (CLI упал до потока): прежний разбор слов.
        сброс = лимит_в_тексте(текст)
        if режим == "текст":
            print(текст, end="")
            return 0
        if режим == "расход":
            return 1
        if сброс is None:
            return 1
        print(сброс)
        return 0
    итог = итог_потока(события)
    if итог is None:
        return 3
    if режим == "текст":
        print(итог.get("result", ""))
        return 0
    if режим == "расход":
        print(json.dumps(строка_расхода(события, итог, демон, когда), ensure_ascii=False))
        return 0
    сброс = лимит_в_итоге(события, итог)
    if сброс is None:
        return 1
    print(сброс)
    return 0


# ── Единый судья «лимит держится» ───────────────────────────────────────────
# Лимит в журнале появляется раньше отказа 429: заметка CLI wrap_up и запись
# system/informational «continuing automatically at 5:30pm» стоят за десятки
# минут до него. Судья, видевший только 429, объявлял «доказан 0», и сторож
# каждые десять минут пинал смену в живой лимит (30.10.2026). Здесь все
# носители факта сведены к одному ответу: когда обновится и когда будить.
_ВРЕМЯ_СУТОК = re.compile(r"(\d{1,2})(?::(\d{2}))?\s*([ap])\.?m\b|(\d{1,2}):(\d{2})\b", re.IGNORECASE)
_ИМЯ_ПОЯСА = re.compile(r"\(([A-Za-z_]+/[\w/+\-]+|UTC)\)")


def _ключ_конфига(имя: str) -> str:
    sys.path.insert(0, str(Path(__file__).resolve().parent / "lib"))
    import config as конф                              # noqa: PLC0415
    return str(конф.конфиг(конф.путь_harness_conf()).get(имя) or "").strip()


def _пояс(имя: str):
    """Пояс срока: названный в тексте, иначе пояс владельца, иначе машины (None)."""
    from zoneinfo import ZoneInfo, ZoneInfoNotFoundError   # noqa: PLC0415
    for кандидат in (имя, _ключ_конфига("OWNER_TZ")):
        try:
            if кандидат:
                return ZoneInfo(кандидат)
        except ZoneInfoNotFoundError:
            continue
    return None


def сброс_из_текста(текст: str, якорь: float, после_якоря: bool = False) -> int | None:
    """unix-время срока из «resets 5:30pm (Asia/Qostanay)»; None — срока нет.

    Даты в тексте нет. Заметка CLI пишется в момент лимита и называет БУДУЩИЙ
    час — берётся первое наступление после её времени (`после_якоря`). Экран же
    может остаться после сброса, и «следующее наступление» обещало бы тот же
    час на завтра: для него берётся ближайшее к `якорю`.
    """
    найдено = _СБРОС.search(текст)
    время = _ВРЕМЯ_СУТОК.match(найдено.group("срок").strip()) if найдено else None
    if not время:
        return None
    if время.group(3):
        часы = int(время.group(1)) % 12 + (12 if время.group(3).lower() == "p" else 0)
        минуты = int(время.group(2) or 0)
    else:
        часы, минуты = int(время.group(4)), int(время.group(5))
    if часы > 23 or минуты > 59:
        return None
    названный = _ИМЯ_ПОЯСА.search(найдено.group("срок"))
    пояс = _пояс(названный.group(1) if названный else "")
    опорный = datetime.datetime.fromtimestamp(якорь, пояс)
    сутки = [опорный.replace(hour=часы, minute=минуты, second=0, microsecond=0)
             + datetime.timedelta(days=д) for д in (-1, 0, 1)]
    if после_якоря:
        return int(min(c.timestamp() for c in сутки if c.timestamp() > якорь))
    return int(min(сутки, key=lambda c: abs(c.timestamp() - якорь)).timestamp())


def _момент(запись: dict) -> float | None:
    try:
        return datetime.datetime.fromisoformat(
            str(запись.get("timestamp")).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def _текст_записи(запись: dict) -> str:
    содержимое = (запись.get("message") or {}).get("content")
    if isinstance(содержимое, str):
        return содержимое
    return " ".join(str(блок.get("text") or "") for блок in содержимое or [] if isinstance(блок, dict))


def _сигналы_журнала(путь: str, сейчас: float, хвост: int = ХВОСТ_БАЙТ):
    """→ ([(момент, сброс|None, вид)], момент последнего настоящего ответа,
    момент последнего содержательного ответа).

    Вид — «отказ» (429) или «текст» (заметка CLI). Настоящий ответ — не отказ и
    не синтетическая запись CLI: отказ без срока старше него уже не лимит.
    Содержательный ответ — настоящий, чей текст сам не говорит о лимите: он снимает
    метку и отказ старше себя.

    Заметка release сигналом НЕ является: CLI пишет её в ответ на пинок при
    ДЕРЖАЩЕМСЯ лимите. Записи новее `сейчас` не берутся: судят «на тот миг».
    """
    try:
        with open(путь, "rb") as файл:
            файл.seek(0, os.SEEK_END)
            файл.seek(max(0, файл.tell() - хвост))
            куски = файл.read().decode("utf-8", errors="replace")
    except OSError:
        return [], 0.0, 0.0
    сигналы, ответ, содержательный = [], 0.0, 0.0
    for строка in куски.splitlines():
        try:
            запись = json.loads(строка)
        except ValueError:
            continue
        момент = _момент(запись) if isinstance(запись, dict) else None
        if момент is None or момент > сейчас:
            continue
        сброс = _resets_at(запись)
        if запись.get("type") == "assistant" and _отказ_лимита(запись):
            сигналы.append((момент, сброс, "отказ"))
        elif запись.get("type") == "assistant" and (запись.get("message") or {}).get("model") != "<synthetic>":
            ответ = max(ответ, момент)
            if лимит_в_тексте(_текст_записи(запись)) is None:
                содержательный = max(содержательный, момент)
        elif запись.get("usageLimitNote") == "wrap_up":
            сигналы.append((момент, None, "текст"))
        elif запись.get("subtype") == "informational" and лимит_в_тексте(str(запись.get("content"))):
            сигналы.append((момент, сброс_из_текста(str(запись["content"]), момент, True), "текст"))
    return сигналы, ответ, содержательный


def lifted_early(путь: str, хвост: int = ХВОСТ_БАЙТ) -> bool:
    """Лимит снят раньше названного срока (сменили тариф): замер /usage аккаунта смены новее
    последнего отказа и показывает окно этого отказа свободным. Пинком это не проверяется: он стоит
    смене нового отказа. Замер выключен, старше отказа или окна на экране нет — срок в силе."""
    sys.path.insert(0, str(Path(__file__).resolve().parent / "lib"))
    import config                                      # noqa: PLC0415
    момент, окно = 0.0, None
    try:
        with open(путь, "rb") as файл:
            файл.seek(max(0, os.fstat(файл.fileno()).st_size - хвост))
            for строка in файл.read().decode("utf-8", errors="replace").splitlines():
                if '"rateLimitType"' in строка and строка.startswith("{") and строка.endswith("}"):
                    запись = json.loads(строка)
                    if _отказ_лимита(запись):
                        момент, окно = _момент(запись) or 0.0, (запись.get("quotaLimits") or {}).get("rateLimitType")
        сводка = json.loads(Path(config.panel_state_dir(), "account-status.json").read_text(encoding="utf-8"))
    except (OSError, ValueError, KeyError):
        return False
    for аккаунт in сводка["accounts"]:
        замер = аккаунт.get(окно) or {}
        if any(с["role"] == "смена" for с in аккаунт["sessions"]) and замер.get("source") == "экран /usage":
            return (замер["used_pct"] is not None and замер["used_pct"] < LIFTED_BELOW_PCT
                    and (_момент({"timestamp": замер["measured_at"]}) or 0) > момент > 0)
    return False


def действует(путь: str, экран: str = "", сейчас: float | None = None,
              с_меткой: bool = False, после: float = 0) -> tuple[int | None, int | None, bool] | None:
    """Держится ли лимит: (сброс, подъём, был_отказ); срок None — не назван; None — не держится.

    Лимит держится до подъёма (сброс + LIMIT_KICK_DELAY_SEC), если срок назван;
    без срока — пока признак моложе LIMIT_KICK_MAX_MIN. Срок из числа resetsAt старше срока из текста: текст
    («5:30pm») без даты, и учитывается лишь новее последнего отказа.

    `после` — момент смены ключа: сигналы не новее него принадлежат прежнему
    аккаунту и отбрасываются. С меткой он не меньше времени последнего перехода,
    так что `limit-watch` и сторож сами не принимают отказ прежнего ключа.
    """
    сейчас = сейчас if сейчас is not None else time.time()
    задержка = int(_ключ_конфига("LIMIT_KICK_DELAY_SEC") or 10)
    потолок = int(_ключ_конфига("LIMIT_KICK_MAX_MIN") or 60) * 60
    сигналы, ответ, содержательный = _сигналы_журнала(путь, сейчас)
    if с_меткой:
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        import limit_mark as метка                     # noqa: PLC0415
        после = max(после, метка.последний_переход())
        когда, повод, сброс = метка.прочитать()
        if метка.файл().exists() and повод == "limit" and сброс and когда <= сейчас:
            сигналы.append((когда, сброс, "метка"))
    сигналы = [с for с in сигналы if с[0] > после]
    # Смена отвечает по делу после метки или отказа — модель лимита не видит
    # (недельный лимит другой модели); держать лимит дальше значит глушить живую смену.
    сигналы = [с for с in сигналы if с[2] == "текст" or с[0] > содержательный]
    if экран and лимит_в_тексте(экран) is not None:
        сигналы.append((сейчас, сброс_из_текста(экран, сейчас), "текст"))
    машинный = max((м for м, _, вид in сигналы if вид != "текст"), default=0)
    сбросы = [с for м, с, вид in сигналы if с and (вид != "текст" or м > машинный)]
    подъём = max(сбросы) + задержка if сбросы else 0
    if сейчас < подъём and not (с_меткой and lifted_early(путь)):
        return max(сбросы), подъём, any(вид == "отказ" and с == max(сбросы) for _, с, вид in сигналы)
    # Заметка CLI ответом не гасится: в окно лимита смена отвечает сама
    # («лимит достигнут, останавливаюсь»). Отказ — гасится: он новее ответа или нет.
    новые = [вид for м, с, вид in сигналы
             if с is None and м > подъём and сейчас - м <= потолок and (вид == "текст" or м > ответ)]
    return (None, None, "отказ" in новые) if новые else None


# Отказ ДОСТУПА — не лимит. Находка копии сети 11.11.2026: два часа все сессии
# получали API 403 `oauth_org_not_allowed` («can't use your Claude subscription,
# usually because a payment is past due»), а сторож пинал мёртвую смену словами
# «признака лимита нет». Лимит кончается сам, отказ доступа — нет: нужен человек,
# вход или оплата. Признак — поля самого CLI в синтетической записи об ошибке;
# слова отказа в обычном ответе смены (я разбираю такие находки) — не отказ.
def _отказ_доступа(запись: dict) -> bool:
    return запись.get("isApiErrorMessage") is True and (
        запись.get("apiErrorStatus") == 403 or запись.get("error") == "oauth_org_not_allowed")


def отказ_доступа(путь: str, хвост: int = ХВОСТ_БАЙТ) -> str | None:
    """Текст последнего отказа доступа, пока после него нет настоящего ответа; None — доступ есть.

    OSError не глушится: звонящий отличает «не прочесть» от «отказа нет».
    """
    with open(путь, "rb") as файл:
        файл.seek(0, os.SEEK_END)
        файл.seek(max(0, файл.tell() - хвост))
        куски = файл.read().decode("utf-8", errors="replace")
    отказ = None
    for строка in куски.splitlines():
        if '"assistant"' not in строка:
            continue
        try:
            запись = json.loads(строка)
        except ValueError:
            continue
        if not isinstance(запись, dict) or запись.get("type") != "assistant":
            continue
        if _отказ_доступа(запись):
            отказ = _текст_записи(запись).strip() or f"отказ доступа {запись.get('apiErrorStatus')}"
        elif (запись.get("message") or {}).get("model") != "<synthetic>":
            отказ = None
    return отказ


def _фоновое_уведомление(запись: dict) -> bool:
    return (запись.get("origin") or {}).get("kind") == "task-notification"


def _отказ_без_продолжения(путь: str, это_отказ=_отказ_лимита) -> tuple[int | None, float, float] | None:
    """(сброс окна, время последнего фонового уведомления, время отказа), если последняя
    содержательная запись — отказ (это_отказ) и открытых вызовов нет; иначе None. OSError —
    звонящий различает «не прочесть».

    Открытый вызов инструмента (`tool_use` без `tool_result`) держит сессию: она ждёт команду,
    а не лимит. Уведомление, помеченное queueTranscriptOnly, модель не будит — его время не берётся.
    """
    with open(путь, encoding="utf-8", errors="replace") as файл:
        строки = файл.read().splitlines()
    последняя, уведомлена, вызовы, итоги = None, 0.0, set(), set()
    for строка in строки:
        try:
            запись = json.loads(строка)
        except ValueError:
            continue
        if not isinstance(запись, dict) or запись.get("type") not in ("assistant", "user"):
            continue
        if _фоновое_уведомление(запись):
            if not запись.get("queueTranscriptOnly"):
                уведомлена = _момент(запись) or уведомлена
            continue
        последняя = запись
        содержимое = (запись.get("message") or {}).get("content")
        for часть in содержимое if isinstance(содержимое, list) else []:
            if isinstance(часть, dict) and часть.get("type") == "tool_use":
                вызовы.add(часть.get("id"))
            elif isinstance(часть, dict) and часть.get("type") == "tool_result":
                итоги.add(часть.get("tool_use_id"))
    if последняя is None or последняя.get("type") != "assistant" or not это_отказ(последняя):
        return None
    return (_resets_at(последняя), уведомлена, _момент(последняя) or 0.0) if вызовы <= итоги else None


def стоит_в_лимите(путь: str) -> bool:
    """Ждёт ли сессия или помощник сброса окна: ход оборван отказом 429, а окно ещё не
    сброшено (срок не назван — считается несброшенным)."""
    отказ = _отказ_без_продолжения(путь)
    return отказ is not None and (отказ[0] is None or отказ[0] > time.time())


def ход_оборван_лимитом(путь: str) -> bool:
    """Кончился ли ход отказом 429. Сброс окна сам хода не возобновляет, поэтому и после него
    ход кончен; новый начинает уведомление, пришедшее после сброса, — до сброса и на него
    был бы отказ."""
    отказ = _отказ_без_продолжения(путь)
    return отказ is not None and (отказ[0] is None or отказ[1] < отказ[0])


def turn_cut_by_access(путь: str) -> bool:
    """Кончился ли ход отказом подписки (403). Срока у отказа нет: вернуть доступ может только
    человек. Уведомление после отказа начинает новый ход — доступ мог уже вернуться."""
    отказ = _отказ_без_продолжения(путь, _отказ_доступа)
    return отказ is not None and отказ[1] <= отказ[2]


def turn_cut_by_refusal(путь: str) -> bool:
    return ход_оборван_лимитом(путь) or turn_cut_by_access(путь)


def _пробы_сброса(проба) -> None:
    """Пробы на `сброс_из_журнала`. Больные случаи — из ревью 27.09.2026.

    C-1: признак лимита по словам ловил «429» внутри обычного JSON и цитату
    исходника сторожа — лимит объявлялся почти на любом живом журнале.
    M-1: бралось САМОЕ СТАРОЕ совпадение, то есть час недельной давности.
    """
    import tempfile
    from pathlib import Path as П
    сейчас = time.time()
    with tempfile.TemporaryDirectory() as врем:
        путь = П(врем) / "журнал.jsonl"
        # БОЛЬНОЙ СЛУЧАЙ: 429 в полях расхода и слова лимита в обычном тексте.
        путь.write_text(json.dumps({
            "type": "assistant",
            "message": {"usage": {"output_tokens": 429}},
            "text": "hit your session limit · resets 9pm"}) + "\n",
            encoding="utf-8")
        проба("БОЛЬНОЙ СЛУЧАЙ: «429» в расходе и слова лимита в тексте — не отказ",
              сброс_из_журнала(str(путь), сейчас=сейчас) is None)
        # Запись, которую отказом называет САМ CLI: время берётся числом.
        строки = [
            json.dumps({"apiErrorStatus": 429,
                        "quotaLimits": {"resetsAt": int(сейчас) + 3600}}),
            json.dumps({"type": "assistant", "message": {"content": "работаю"}}),
            json.dumps({"isApiErrorMessage": True,
                        "quotaLimits": {"resetsAt": int(сейчас) + 1800}}),
        ]
        путь.write_text("\n".join(строки) + "\n", encoding="utf-8")
        итог = сброс_из_журнала(str(путь), сейчас=сейчас)
        проба("время сброса взято из записи отказа",
              итог is not None and 29 <= итог[0] <= 30)
        проба("БОЛЬНОЙ СЛУЧАЙ: берётся ПОСЛЕДНЯЯ запись, а не первая в файле",
              итог is not None and "через 29 мин" in итог[1] or "через 30 мин" in итог[1])
        проба("строка для владельца коротка — не простыня",
              итог is not None and len(итог[1]) <= 60)
        # Сброс уже прошёл: минуты отрицательные, и это законный ответ.
        путь.write_text(json.dumps({
            "apiErrorStatus": 429,
            "quotaLimits": {"resetsAt": int(сейчас) - 600}}) + "\n",
            encoding="utf-8")
        итог = сброс_из_журнала(str(путь), сейчас=сейчас)
        проба("прошедший сброс даёт отрицательные минуты",
              итог is not None and итог[0] < 0)
        проба("файла нет — не отказ, а пусто (сброс)",
              сброс_из_журнала(str(П(врем) / "нету.jsonl")) is None)


def _пробы_ответа_после_отказа(проба) -> None:
    """Содержательный ответ новее отказа снимает лимит (больной случай 02.11.2026)."""
    import tempfile
    from pathlib import Path as П
    сейчас = time.time()

    def момент(назад: int) -> str:
        return datetime.datetime.fromtimestamp(сейчас - назад, datetime.timezone.utc).strftime(
            "%Y-%m-%dT%H:%M:%S.000Z")

    отказ = {"type": "assistant", "error": "rate_limit", "apiErrorStatus": 429, "isApiErrorMessage": True,
             "quotaLimits": {"resetsAt": int(сейчас) + 86400},
             "message": {"model": "<synthetic>", "content": [{"type": "text", "text": "You've hit your weekly limit"}]}}

    def ответ(текст: str) -> dict:
        return {"type": "assistant", "message": {"model": "claude-sonnet-4-5",
                                                 "content": [{"type": "text", "text": текст}]}}

    def судья(*записи: tuple[int, dict]) -> bool:
        with tempfile.TemporaryDirectory() as врем:
            путь = П(врем) / "журнал.jsonl"
            путь.write_text("".join(json.dumps({**з, "timestamp": момент(н)}) + "\n" for н, з in записи),
                            encoding="utf-8")
            return действует(str(путь), сейчас=сейчас) is not None

    проба("отказ со сроком впереди и без ответов — держится", судья((600, отказ)))
    проба("БОЛЬНОЙ СЛУЧАЙ: ответ по делу новее отказа — лимит снят",
          not судья((600, отказ), (60, ответ("Сделано: пробы написаны."))))
    проба("ответ с текстом лимита новее отказа не снимает",
          судья((600, отказ), (60, ответ("You've hit your weekly limit · resets Nov 4, 6pm"))))
    проба("отказ новее ответа — держится", судья((600, ответ("Сделано.")), (60, отказ)))


def _пробы_после_и_стоит(проба) -> None:
    """Довод `после` (смена ключа) и разбор «помощник стоит в лимите»."""
    import tempfile
    сейчас = time.time()

    def момент(назад: float) -> str:
        return datetime.datetime.fromtimestamp(сейчас - назад, datetime.timezone.utc).isoformat()
    отказ = {"type": "assistant", "error": "rate_limit", "apiErrorStatus": 429,
             "resetsAt": int(сейчас) + 3600, "message": {"model": "<synthetic>"}}
    ответ = {"type": "assistant", "message": {"model": "m", "content": [{"type": "text", "text": "ок"}]}}
    вызов = {"type": "assistant", "message": {"model": "m", "content": [
        {"type": "tool_use", "id": "t1", "name": "Bash", "input": {}}]}}
    итог = {"type": "user", "message": {"role": "user", "content": [
        {"type": "tool_result", "tool_use_id": "t1", "content": "ок"}]}}

    def журнал(*записи: tuple[int, dict]) -> str:
        путь = os.path.join(врем, "ж.jsonl")
        with open(путь, "w", encoding="utf-8") as ф:
            ф.write("".join(json.dumps({**з, "timestamp": момент(н)}) + "\n" for н, з in записи))
        return путь

    with tempfile.TemporaryDirectory() as врем:
        путь = журнал((600, отказ))
        проба("после: отказ новее смены ключа — держится",
              действует(путь, сейчас=сейчас, после=сейчас - 900) is not None)
        проба("БОЛЬНОЙ СЛУЧАЙ: отказ прежнего ключа старше смены — отброшен",
              действует(путь, сейчас=сейчас, после=сейчас - 300) is None)
        проба("помощник: последняя запись — отказ, стоит",
              стоит_в_лимите(журнал((600, ответ), (300, отказ))))
        проба("помощник: после отказа есть ответ — не стоит",
              not стоит_в_лимите(журнал((600, отказ), (300, ответ))))
        проба("помощник: открытый вызов держит — не стоит",
              not стоит_в_лимите(журнал((600, вызов), (300, отказ))))
        проба("помощник: вызов закрыт результатом, затем отказ — стоит",
              стоит_в_лимите(журнал((900, вызов), (600, итог), (300, отказ))))
        уведомление = {"type": "user", "origin": {"kind": "task-notification"},
                       "message": {"role": "user", "content": "<task-notification>\n<task-id>b1</task-id>"}}
        постановка = {"type": "queue-operation", "operation": "enqueue", "content": "<task-notification>"}
        слово = {"type": "user", "origin": {"kind": "human"}, "message": {"role": "user", "content": "продолжай"}}
        проба("БОЛЬНОЙ СЛУЧАЙ 25.12: отказ, затем два фоновых уведомления — стоит",
              стоит_в_лимите(журнал((600, ответ), (500, отказ), (400, постановка), (390, уведомление),
                                    (300, постановка), (290, уведомление))))
        проба("отказ, уведомление, затем обычный ответ модели — не стоит",
              not стоит_в_лимите(журнал((600, отказ), (400, уведомление), (300, ответ))))
        проба("ответ модели, затем уведомление — не стоит",
              not стоит_в_лимите(журнал((600, отказ), (400, ответ), (300, уведомление))))
        проба("отказ, затем слово человека — не стоит: на него ещё ответят",
              not стоит_в_лимите(журнал((600, отказ), (300, слово))))
        проба("одни уведомления без ответа модели — не стоит", not стоит_в_лимите(журнал((300, уведомление))))
        прошлый = {**отказ, "resetsAt": int(сейчас) - 60}
        проба("окно отказа сброшено — не стоит", not стоит_в_лимите(журнал((600, прошлый))))
        проба("окно отказа сброшено — ход всё равно оборван", ход_оборван_лимитом(журнал((600, прошлый))))
        проба("уведомление после сброса окна — модель отвечает, ход не оборван",
              not ход_оборван_лимитом(журнал((600, прошлый), (30, уведомление))))
        проба("уведомление до сброса окна — ход оборван",
              ход_оборван_лимитом(журнал((600, прошлый), (300, уведомление))))
        проба("уведомление после сброса без хода модели (queueTranscriptOnly) — ход оборван",
              ход_оборван_лимитом(журнал((600, прошлый), (30, {**уведомление, "queueTranscriptOnly": True}))))
        проба("после отказа есть ответ — ход не оборван",
              not ход_оборван_лимитом(журнал((600, прошлый), (300, ответ))))
        проба("срок отказа не назван — стоит",
              стоит_в_лимите(журнал((600, {к: з for к, з in отказ.items() if к != "resetsAt"}))))


def _пробы_отказа_доступа(проба) -> None:
    """Отказ доступа 403 (находка копии сети 11.11.2026): запись снята с живого транскрипта."""
    import tempfile
    отказ = {"type": "assistant", "isApiErrorMessage": True, "apiErrorStatus": 403,
             "error": "oauth_org_not_allowed", "apiErrorCode": "oauth_not_allowed_for_organization",
             "message": {"model": "<synthetic>", "content": [{"type": "text", "text":
                         "Your organization has disabled Claude subscription access for Claude Code"
                         " · Use an Anthropic API key instead, or ask your admin to enable access"}]}}
    ответ = {"type": "assistant", "message": {"model": "m", "content": [{"type": "text", "text": "ок"}]}}
    обсуждение = {"type": "assistant", "message": {"model": "m", "content": [{"type": "text", "text":
                  "разбираю находку: 403 oauth_org_not_allowed, payment is past due"}]}}
    пинок = {"type": "user", "message": {"role": "user", "content": "[сторож сессий] продолжай"}}

    with tempfile.TemporaryDirectory() as врем:
        def журнал(*записи: dict) -> str:
            путь = os.path.join(врем, "ж.jsonl")
            сейчас = time.time()
            with open(путь, "w", encoding="utf-8") as ф:
                for место, з in enumerate(записи):
                    момент = datetime.datetime.fromtimestamp(
                        сейчас - 60 * (len(записи) - место), datetime.timezone.utc).isoformat()
                    ф.write(json.dumps({**з, "timestamp": момент}, ensure_ascii=False) + "\n")
            return путь
        текст = отказ_доступа(журнал(ответ, пинок, отказ))
        проба("БОЛЬНОЙ СЛУЧАЙ 11.11: последняя запись — отказ 403 oauth_org_not_allowed, доступ отказан",
              текст is not None and "disabled Claude subscription access" in текст)
        проба("отказ доступа держится и после пинка, получившего новый 403",
              отказ_доступа(журнал(ответ, отказ, пинок, отказ)) is not None)
        проба("после отказа пришёл настоящий ответ — доступ вернулся",
              отказ_доступа(журнал(отказ, пинок, ответ)) is None)
        проба("слова отказа в обычном ответе смены — не отказ доступа",
              отказ_доступа(журнал(ответ, обсуждение)) is None)
        проба("отказ 429 — лимит, а не отказ доступа",
              отказ_доступа(журнал(ответ, {"type": "assistant", "isApiErrorMessage": True,
                                          "apiErrorStatus": 429, "error": "rate_limit",
                                          "message": {"model": "<synthetic>"}})) is None)
        проба("БОЛЬНОЙ СЛУЧАЙ 27.12: ход кончился отказом 403 — оборван",
              turn_cut_by_refusal(журнал(ответ, пинок, отказ)))
        уведомление = {"type": "user", "origin": {"kind": "task-notification"},
                       "message": {"role": "user", "content": "<task-notification>"}}
        проба("уведомление до отказа 403 — ход оборван", turn_cut_by_refusal(журнал(уведомление, отказ)))
        проба("уведомление после отказа 403 — начат новый ход", not turn_cut_by_refusal(журнал(отказ, уведомление)))
        проба("после отказа 403 слово смене — ход не оборван", not turn_cut_by_refusal(журнал(отказ, пинок)))
        проба("слова отказа в обычном ответе — ход не оборван", not turn_cut_by_refusal(журнал(обсуждение)))
        проба("отказ доступа лимитом не объявляется",
              действует(журнал(ответ, отказ), сейчас=time.time()) is None)


def _lifted_early_cases(проба) -> None:
    """Аккаунту подняли тариф посреди лимита: замер /usage новее отказа — срок отказа больше не держит."""
    import tempfile
    from unittest import mock
    сейчас = time.time()

    def stamp(назад: float) -> str:
        return datetime.datetime.fromtimestamp(сейчас - назад, datetime.timezone.utc).isoformat()

    with tempfile.TemporaryDirectory() as врем:
        журнал = Path(врем) / "ж.jsonl"
        журнал.write_text(json.dumps({
            "type": "assistant", "timestamp": stamp(1800), "apiErrorStatus": 429, "error": "rate_limit",
            "quotaLimits": {"resetsAt": int(сейчас) + 7200, "rateLimitType": "seven_day"}}) + "\n", encoding="utf-8")

        def holds(процент, назад=60, источник="экран /usage", роль="смена", окно="seven_day") -> bool:
            (Path(врем) / "account-status.json").write_text(json.dumps({"accounts": [{
                "sessions": [{"role": роль}],
                окно: {"used_pct": процент, "measured_at": stamp(назад), "source": источник}}]}), encoding="utf-8")
            with mock.patch.dict(os.environ, PANEL_STATE_DIR=врем, LOG_DIR=врем):
                return действует(str(журнал), с_меткой=True) is not None

        проба("БОЛЬНОЙ СЛУЧАЙ: замер новее отказа, окно занято на 12 % — лимит снят раньше срока", not holds(12))
        проба("окно по замеру полно — лимит держится", holds(100))
        проба("замер старше отказа — лимит держится", holds(12, назад=3600))
        проба("цифра не с экрана /usage — лимит держится", holds(12, источник="строка состояния смены"))
        проба("замер чужого аккаунта — лимит держится", holds(12, роль="демоны"))
        проба("на экране нет окна отказа — лимит держится", holds(12, окно="five_hour"))


def _selftest() -> int:
    import tempfile
    плохо = 0

    def проба(имя, хорошо):
        nonlocal плохо
        print(("  ок    " if хорошо else "  ПЛОХО ") + имя)
        плохо = плохо or not хорошо

    # БОЛЬНОЙ СЛУЧАЙ 17.10.2026 (снимок владельца): в канал ушло «resets
    # 3:10pm» — чужой формат часа и чужое слово. Его правило: 24 часа и
    # человеческим языком.
    проба("час после полудня переведён в 24-часовой",
          лимит_в_тексте("hit your limit · resets 3:10pm (Asia/Qostanay)")
          == "обновится в 15:10 (Asia/Qostanay)")
    проба("полночь не становится 12:05",
          лимит_в_тексте("rate limit · resets 12:05 AM") == "обновится в 00:05")
    проба("полдень становится 12:00, а не 00:00",
          в_24_часа("resets 12pm") == "resets 12:00")
    проба("час уже 24-часовой — не трогаем",
          лимит_в_тексте("rate limit · resets 15:10") == "обновится в 15:10")
    проба("обычная неудача модели лимитом не становится",
          лимит_в_тексте("connection reset by peer") is None)

    сейчас = time.time()
    давно = datetime.datetime.fromtimestamp(сейчас - 1800, datetime.timezone.utc).isoformat()
    недавно = datetime.datetime.fromtimestamp(сейчас - 120, datetime.timezone.utc).isoformat()

    with tempfile.TemporaryDirectory() as врем:
        путь = os.path.join(врем, "проба.jsonl")

        # БОЛЬНОЙ СЛУЧАЙ 13.09.2026: смена стояла в лимите, а владелец узнавал
        # об этом через 5 минут в лучшем случае — потому что признак искали
        # только на десятиминутном обходе.
        with open(путь, "w", encoding="utf-8") as ф:
            ф.write(json.dumps({"type": "assistant", "timestamp": давно}) + "\n")
            ф.write(json.dumps({"error": "rate_limit", "timestamp": недавно}) + "\n")
        вышло = минут_с_отказа(путь, сейчас=сейчас)
        проба(f"БОЛЬНОЙ СЛУЧАЙ: свежий отказ 429 найден ({вышло} мин назад)",
              вышло is not None and вышло <= 3)

        # Второе поле того же факта: apiErrorStatus вместо error.
        with open(путь, "w", encoding="utf-8") as ф:
            ф.write(json.dumps({"apiErrorStatus": 429, "timestamp": недавно}) + "\n")
        проба("отказ узнаётся и по apiErrorStatus",
              минут_с_отказа(путь, сейчас=сейчас) is not None)

        # Слово «лимит» в моём же отчёте признаком быть не должно.
        with open(путь, "w", encoding="utf-8") as ф:
            ф.write(json.dumps({"type": "assistant", "timestamp": недавно,
                                "message": "упёрся в лимит подписки, rate_limit"}) + "\n")
        проба("текст про лимит в моём отчёте признаком НЕ становится",
              минут_с_отказа(путь, сейчас=сейчас) is None)

        # Берётся ПОСЛЕДНИЙ отказ, а не первый: иначе старый лимит вечно
        # выглядел бы свежим.
        with open(путь, "w", encoding="utf-8") as ф:
            ф.write(json.dumps({"error": "rate_limit", "timestamp": давно}) + "\n")
            ф.write(json.dumps({"error": "rate_limit", "timestamp": недавно}) + "\n")
        вышло = минут_с_отказа(путь, сейчас=сейчас)
        проба(f"берётся последний отказ, а не первый ({вышло} мин)",
              вышло is not None and вышло <= 3)

        # Битая строка не роняет разбор: транскрипт пишется на лету.
        with open(путь, "w", encoding="utf-8") as ф:
            ф.write("{не json\n")
            ф.write(json.dumps({"error": "rate_limit", "timestamp": недавно}) + "\n")
        проба("битая строка не роняет разбор",
              минут_с_отказа(путь, сейчас=сейчас) is not None)

        проба("файла нет — не отказ, а пусто", минут_с_отказа(путь + ".нет") is None)


    # Поток: отказ называют поля result, слова в ответе модели — нет.
    успех = [{"type": "result", "is_error": False, "result": "проба: код 429, rate limit"}]
    отказ = [{"type": "result", "is_error": True, "api_error_status": 429,
              "result": "You've hit your usage limit"}]
    проба("поток: «429» в ответе модели при is_error false — не лимит",
          лимит_в_итоге(успех, успех[0]) is None)
    проба("поток: is_error и api_error_status 429 — лимит",
          лимит_в_итоге(отказ, отказ[0]) == "срок сброса CLI не назвал")
    проба("поток: час сброса числом из rejected, а не из allowed_warning",
          _сброс_отказа([{"type": "rate_limit_event", "rate_limit_info": {"status": "allowed_warning", "resetsAt": 1}},
                         {"type": "rate_limit_event", "rate_limit_info": {"status": "rejected", "resetsAt": 2}}]) == 2)

    _пробы_сброса(проба)
    _пробы_ответа_после_отказа(проба)
    _пробы_после_и_стоит(проба)
    _пробы_отказа_доступа(проба)
    _lifted_early_cases(проба)

    print("САМОТЕСТ %s: первым — больной случай"
          % ("ПРОВАЛЕН" if плохо else "ПРОЙДЕН"))
    return 1 if плохо else 0


def main(argv) -> int:
    if "--действует" in argv:
        # Зовёт сторож сессий (limit_active) и limit-watch: «1<TAB>сброс<TAB>подъём», код 0 —
        # лимит держится; «0», код 1 — нет. Срок не назван — поля пусты.
        def довод(ключ):
            return argv[argv.index(ключ) + 1] if ключ in argv else None
        экран = довод("--экран")
        текст = Path(экран).read_text(encoding="utf-8", errors="replace") if экран else ""
        сейчас = довод("--сейчас")
        после = довод("--после")
        итог = действует(argv[argv.index("--действует") + 1], текст,
                         float(сейчас) if сейчас else None, "--метка" in argv,
                         float(после) if после else 0)
        if итог is None:
            print(0)
            return 1
        срок = tuple("" if x is None else x for x in итог[:2])
        # Четвёртое поле — только по просьбе: оно говорит, был ли ОТКАЗ 429, а не
        # одна заметка CLI (владельцу «упёрся» говорят после отказа).
        print("1\t%s\t%s" % срок + ("\t%d" % итог[2] if "--с-отказом" in argv else ""))
        return 0
    if "--отказ-доступа" in argv:
        # Зовёт сторож сессий: 0 и первая строка ответа подписки — доступ отказан,
        # 1 — доступ есть, 2 — транскрипт не прочитан.
        try:
            текст = отказ_доступа(argv[argv.index("--отказ-доступа") + 1])
        except OSError as беда:
            print(f"транскрипт не прочитан: {беда}", file=sys.stderr)
            return 2
        if текст is None:
            return 1
        print(текст.splitlines()[0][:ПОТОЛОК_СТРОКИ])
        return 0
    for флаг, судья in (("--стоит-в-лимите", стоит_в_лимите), ("--ход-оборван-отказом", turn_cut_by_refusal)):
        if флаг in argv:
            # Зовёт сторож сессий: первым — помощника, вторым — смену. 0 — да, 1 — нет, 2 — не прочесть.
            try:
                return 0 if судья(argv[argv.index(флаг) + 1]) else 1
            except OSError as беда:
                print(f"транскрипт не прочитан: {беда}", file=sys.stderr)
                return 2
    if "--в-тексте" in argv:
        # Зовёт обёртка claude-demon.sh: у факта «лимит подписки» один судья.
        путь = argv[argv.index("--в-тексте") + 1]
        try:
            текст = Path(путь).read_text(encoding="utf-8", errors="replace")
        except OSError as беда:
            print(f"вывод не прочитан: {беда}", file=sys.stderr)
            return 2
        сброс = лимит_в_тексте(текст)
        if сброс is None:
            return 1
        print(сброс)
        return 0
    for флаг, режим in (("--в-потоке", "суд"), ("--текст-итога", "текст"), ("--расход", "расход")):
        if флаг in argv:
            # Зовёт обёртка: --расход <файл> <демон> <когда> печатает строку расхода.
            место = argv.index(флаг)
            хвост = argv[место + 1:]
            return в_потоке(хвост[0], режим, *хвост[1:3])
    if "--сброс" in argv:
        # Зовёт сторож сессий, и ТОЛЬКО при доказанном свежем отказе.
        # Печатает «<минут>\t<в HH:MM, через N мин>»: решение принимается ЧИСЛОМ,
        # а человеческая строка идёт владельцу.
        итог = сброс_из_журнала(argv[argv.index("--сброс") + 1])
        if итог is None:
            return 1
        print("%d\t%s" % итог)
        return 0
    if "--сброс-числом" in argv:
        # Зовёт ежеминутный limit-watch.sh, чтобы положить час в метку: метка
        # хранит ЧИСЛО, а слова владельцу собирает её судья (limit_mark.py).
        метка = сброс_числом(argv[argv.index("--сброс-числом") + 1])
        if метка is None:
            return 1
        print(метка)
        return 0
    if "--selftest" in argv:
        return _selftest()
    if not argv:
        print("нужен путь к транскрипту", file=sys.stderr)
        return 2
    минут = newest_refusal_min(argv[1:]) if argv[0] == "--свежайший" else минут_с_отказа(argv[0])
    if минут is None:
        return 1
    print(минут)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
