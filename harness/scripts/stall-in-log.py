#!/usr/bin/env python3
"""Немота агента по журналу сессии: минуты с последнего УСПЕШНОГО ответа.

Зачем отдельный прибор. Про «работает ли смена» судили двое и разными мерками:
`session-warden.sh` читал записи журнала и отбрасывал ответы об ошибке,
`limit-watch.sh` смотрел на `stat -c %Y` транскрипта — то есть считал работой
ЛЮБУЮ дописанную строку. Пинок сторожа дописывает строку, отказ 429 дописывает
строку. Улика 26.09.2026: 21:20 сторож пишет «лимит подписки: тишина 25 мин —
пробую разбудить смену», 21:21 ежеминутный пишет владельцу «работа пошла снова,
простой 0 мин». Работа при этом стояла. Всего таких «простой 0 мин» в журнале
пять (ревью 27.09.2026, F-01).

Тот же урок, что у `limit-in-log.py`: у факта один судья, и живёт он в одном
файле, который зовут оба сторожа.

Ответ об ошибке работой не считается — улика 12.09.2026: лимит держался 160
минут, CLI записал 20 сообщений «error: rate_limit, apiErrorStatus: 429» с
типом assistant, прибор считал их работой, и владелец остался без единого
слова.

Тот же прибор судит и РАБОТУ ПОМОЩНИКОВ. 25.10.2026 главная сессия 21 минуту
стояла у приглашения и ждала уведомления помощника, помощник отвечал каждые
полминуты, а сторож объявил «Работа встала» — он смотрел только на главную.
Работа сессии = последний успешный ответ главной ИЛИ живого помощника.

Прогон:
    python3 scripts/stall-in-log.py <транскрипт>   # минуты с последнего ответа
    python3 scripts/stall-in-log.py --работа <транскрипт|sid> [--на <ISO UTC>]
    python3 scripts/stall-in-log.py --работа --shift [--на <ISO UTC>]
    python3 scripts/stall-in-log.py --shift-path <каталог> [--skip <sid>]  # путь смены
    python3 scripts/stall-in-log.py --entrypoint <транскрипт>              # вход прогона или «нет»
    python3 scripts/stall-in-log.py --ждёт-ли <транскрипт> <эпоха>         # 0 — ход после эпохи кончен словом «жду»
    python3 scripts/stall-in-log.py --selftest
Код возврата: 0 — ответ найден (минуты на stdout), 1 — ответов нет или файл
нечитаем. «Не прочитали» и «ответов нет» здесь одно: в обоих случаях сказать о
немоте нечего, а положительного утверждения прибор не делает.
У `--работа` код 1 — только «транскрипта нет»: ответов у главной может не быть,
а помощники при этом идти. Код 3: реестр помощников не узнал живой транскрипт —
судить о помощниках нечем, и «помощников 0» не печатается (молчать о настоящей
работе хуже, чем отказаться).

«Помощник идёт» — это запуск без результата в транскрипте родителя, а не
свежий ответ: помощник, ждущий длинный инструмент (лог ворот, прогон тестов),
молчит десятки минут, а ротация или перезапуск оборвали бы его так же, как
пишущего. Свежесть ответов остаётся меркой пульса «работа идёт» (`работа_мин`)
и потолком «завис» (HELPER_HUNG_MIN).
"""
import copy
import datetime
import hashlib
import json
import os
import re
import sys
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path

# Хвост, а не весь файл: транскрипт растёт до сотен мегабайт, а нужен последний
# ответ. То же число, что у остальных веток сторожа.
ХВОСТ_БАЙТ = int(os.environ.get("STALL_TAIL_BYTES", 4_000_000))


def последний_ответ(путь: str, хвост: int = ХВОСТ_БАЙТ):
    """→ метка времени последнего успешного ответа ассистента, либо None."""
    try:
        with open(путь, "rb") as файл:
            файл.seek(0, os.SEEK_END)
            файл.seek(max(0, файл.tell() - хвост))
            текст = файл.read().decode("utf-8", errors="replace")
    except OSError:
        return None
    метка = None
    for строка in текст.splitlines():
        строка = строка.strip()
        if not строка or '"assistant"' not in строка:
            continue
        try:
            запись = json.loads(строка)
        except ValueError:
            continue
        if запись.get("type") != "assistant":
            continue
        if запись.get("isApiErrorMessage") or запись.get("error"):
            continue
        if запись.get("timestamp"):
            метка = запись["timestamp"]
    return метка


def немота_минут(путь: str, хвост: int = ХВОСТ_БАЙТ, сейчас: float | None = None):
    """→ минуты с последнего успешного ответа, либо None."""
    метка = последний_ответ(путь, хвост)
    if not метка:
        return None
    try:
        момент = datetime.datetime.fromisoformat(str(метка).replace("Z", "+00:00"))
    except ValueError:
        return None
    сейчас = сейчас if сейчас is not None else time.time()
    return max(0, int((сейчас - момент.timestamp()) // 60))


# ── работа помощников ───────────────────────────────────────────────────────
AGENT_ID = re.compile(r"a[0-9a-f]{16}")
NOTIFICATION = re.compile(r"<task-id>(a[0-9a-f]{16})</task-id>")
# Подстроки отбора строк: транскрипт растёт до сотен мегабайт, а разбирать JSON
# нужно только там, где может лежать запуск, возобновление или уведомление.
LEDGER_NEEDLES = ("async_launched", "SendMessage", '"is_error":true', '"is_error": true', 'success', "<task-id>a")
HELPER_FRESH_DEFAULT_MIN = 20
# Потолок «завис»: минут без продвижения (ответ или результат инструмента).
# Ждать помощников вечно дороже, чем ошибочно назвать зависшим долгий инструмент.
HELPER_HUNG_DEFAULT_MIN = 30
# Запуск помощника не фоном: tool_use в транскрипте родителя, ответ — tool_result
# с тем же id. Отбор строк регулярками, без разбора JSON: tool_result в
# транскрипте на порядки больше запусков.
LAUNCH_CALL = re.compile(r'"name":\s*"(?:Agent|Task)"')
RESULT_ID = re.compile(r'"tool_use_id":\s*"(toolu_[A-Za-z0-9_]+)"')
RECORD_STAMP = re.compile(r'"timestamp":\s*"([^"]+)"')
LAUNCH_TOOLS = ("Agent", "Task")


class LedgerRefusal(Exception):
    """Реестр запусков не узнал живой транскрипт помощника: формат записи сменился."""


@dataclass
class LedgerEntry:
    started_at: float | None = None
    resumed_at: float | None = None
    notified_at: float | None = None   # самое раннее уведомление ПОСЛЕ последнего подъёма

    @property
    def activated_at(self) -> float | None:
        moments = [m for m in (self.started_at, self.resumed_at) if m is not None]
        return max(moments) if moments else None


@dataclass
class Helper:
    agent_id: str
    description: str
    answer_min: int      # с последнего успешного ответа; ответов не было — с начала запуска
    running_min: int
    silent_min: int      # минут без продвижения помощника (ответ или результат инструмента)


@dataclass
class Judgement:
    work_sec: int | None
    main_min: int | None
    helpers: list = field(default_factory=list)
    hung: list = field(default_factory=list)

    @property
    def work_min(self) -> int | None:
        return None if self.work_sec is None else self.work_sec // 60


def _epoch(stamp) -> float | None:
    try:
        return datetime.datetime.fromisoformat(str(stamp).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def _minutes_key(key: str, default: int) -> int:
    """Порог в минутах: окружение старше файла, число из харнес-конфига."""
    raw = os.environ.get(key)
    if not raw:
        sys.path.insert(0, str(Path(__file__).resolve().parent / "lib"))
        try:
            import config
            raw = config.из_файла(config.путь_harness_conf()).get(key)
        except ImportError:
            raw = None
    return int(raw) if raw and raw.isdigit() else default


def fresh_minutes() -> int:
    return _minutes_key("HELPER_FRESH_MIN", HELPER_FRESH_DEFAULT_MIN)


def hung_minutes() -> int:
    return _minutes_key("HELPER_HUNG_MIN", HELPER_HUNG_DEFAULT_MIN)


def _lines(path, needles=None):
    """Разобранные записи файла; needles — отбор строк по подстрокам до разбора."""
    try:
        with open(path, encoding="utf-8", errors="replace") as stream:
            for line in stream:
                if needles and not any(needle in line for needle in needles):
                    continue
                try:
                    yield json.loads(line)
                except ValueError:
                    continue
    except OSError:
        return


def _notification_text(record) -> str:
    kind = record.get("type")
    if kind == "queue-operation":
        text = record.get("content")
    elif kind == "attachment":
        attachment = record.get("attachment")
        text = attachment.get("prompt") if isinstance(attachment, dict) else None
    elif kind == "user":
        message = record.get("message")
        text = message.get("content") if isinstance(message, dict) else None
        if isinstance(text, list):
            text = " ".join(b.get("text", "") for b in text
                            if isinstance(b, dict) and b.get("type") == "text")
    else:
        return ""
    return text if isinstance(text, str) and "<task-notification>" in text else ""


def _is_refusal(block) -> bool:
    """Отказ вызова: is_error, либо ответ SendMessage — JSON с "success": false.

    Живой отказ 07.11 пришёл БЕЗ is_error, текстом в списке блоков text.
    """
    if block.get("is_error") is True:
        return True
    content = block.get("content")
    if isinstance(content, list):
        content = " ".join(b.get("text", "") for b in content if isinstance(b, dict))
    if not isinstance(content, str) or '"success"' not in content:
        return False
    try:
        answer = json.loads(content)
    except ValueError:
        return False
    return isinstance(answer, dict) and answer.get("success") is False


def _ledger_events(record):
    """→ [(вид, id помощника, момент, id вызова)]: start | resume | notify | refused."""
    moment = _epoch(record.get("timestamp"))
    if moment is None:
        return []
    events = []
    result = record.get("toolUseResult")
    if isinstance(result, dict) and result.get("status") == "async_launched":
        agent_id = str(result.get("agentId") or "")
        if AGENT_ID.fullmatch(agent_id):
            events.append(("start", agent_id, moment, ""))
    message = record.get("message")
    content = message.get("content") if isinstance(message, dict) else None
    for block in content if isinstance(content, list) else []:
        if not isinstance(block, dict):
            continue
        if record.get("type") == "assistant" and block.get("type") == "tool_use" and block.get("name") == "SendMessage":
            target = str((block.get("input") or {}).get("to") or "")
            if AGENT_ID.fullmatch(target):
                events.append(("resume", target, moment, str(block.get("id"))))
        elif block.get("type") == "tool_result" and _is_refusal(block):
            events.append(("refused", "", moment, str(block.get("tool_use_id"))))
    for agent_id in NOTIFICATION.findall(_notification_text(record)):
        events.append(("notify", agent_id, moment, ""))
    return events


def helpers_dir(main_path) -> Path:
    return Path(str(main_path)[:-len(".jsonl")]) / "subagents"


def _helper_files(main_path):
    return sorted(helpers_dir(main_path).glob("agent-*.jsonl"))


def _bodies_of(main_path, agents) -> list:
    """Транскрипты названных помощников и их родителей."""
    folder = helpers_dir(main_path)
    parents = {str(_meta(folder / f"agent-{agent}.jsonl").get("parentAgentId") or "") for agent in agents}
    return [folder / f"agent-{agent}.jsonl" for agent in sorted({*agents, *parents} - {""})]


def helper_ledger(main_path, at: float | None = None, agents=None) -> dict:
    """Реестр помощников сессии: id → LedgerEntry.

    Старты и возобновления берутся и из транскриптов самих помощников: запуск
    помощника второго уровня лежит в транскрипте РОДИТЕЛЯ, в главной от него
    только уведомление. Читается весь файл — запуск трёхчасовой давности лежит
    глубже хвоста. agents — судить только этих помощников: читаются главная, они и
    их родители (все транскрипты смены — сотни мегабайт, хук старта столько не ждёт).
    """
    at = float("inf") if at is None else at
    sources = [main_path, *(_helper_files(main_path) if agents is None else _bodies_of(main_path, agents))]
    return _ledger_of(event for path in sources for record in _lines(path, LEDGER_NEEDLES)
                      for event in _ledger_events(record) if event[2] <= at)


def _ledger_of(events) -> dict:
    """Реестр из событий _ledger_events всех транскриптов сессии."""
    starts, resumes, notes = {}, {}, {}
    sends, refused_calls = [], set()
    for kind, agent_id, moment, call_id in events:
        if kind == "start":
            starts[agent_id] = max(moment, starts.get(agent_id, 0.0))
        elif kind == "resume":
            sends.append((call_id, agent_id, moment))
        elif kind == "refused":
            refused_calls.add(call_id)
        else:
            notes.setdefault(agent_id, []).append(moment)
    # Возврат, который хук отклонил, помощника не поднял: без этого он вечно
    # «идёт» — уведомления о конце после него не будет.
    for call_id, agent_id, moment in sends:
        if call_id not in refused_calls:
            resumes[agent_id] = max(moment, resumes.get(agent_id, 0.0))
    ledger = {}
    for agent_id in set(starts) | set(resumes) | set(notes):
        entry = LedgerEntry(starts.get(agent_id), resumes.get(agent_id))
        after = [m for m in notes.get(agent_id, []) if entry.activated_at is None or m > entry.activated_at]
        entry.notified_at = min(after) if after else None
        ledger[agent_id] = entry
    return ledger


def helper_running(main_path, agent_id: str, at: float) -> bool:
    """Идёт ли ОДИН помощник сессии: запущен или возобновлён позже своего последнего уведомления,
    и его транскрипт с тех пор пишется, не молча дольше порога «завис».

    Дешёвый вопрос для хука: реестр (helper_ledger) читает транскрипты всех помощников, здесь —
    главная и родитель. Отказанное возобновление транскрипта не тронуло — помощник не идёт.
    """
    body = helpers_dir(main_path) / f"agent-{agent_id}.jsonl"
    written = _mtime(body)
    if written is None or at - written >= hung_minutes() * 60:
        return False
    parent = _meta(body).get("parentAgentId")
    sources = [main_path] + ([helpers_dir(main_path) / f"agent-{parent}.jsonl"] if parent else [])
    activated = notified = 0.0
    for path in sources:
        for record in _lines(path, (agent_id,)):
            for kind, who, moment, _ in _ledger_events(record):
                if who != agent_id:
                    continue
                if kind == "notify":
                    notified = max(notified, moment)
                else:
                    activated = max(activated, moment)
    return activated > notified and written >= int(activated)


def last_answer(path, at: float | None = None):
    """→ (последний успешный ответ, последний отказ), оба datetime|None, не позже at."""
    at = float("inf") if at is None else at
    success = refusal = None
    for record in _lines(path, ('"assistant"',)):
        if record.get("type") != "assistant":
            continue
        moment = _epoch(record.get("timestamp"))
        if moment is None or moment > at:
            continue
        if record.get("isApiErrorMessage") or record.get("error"):
            refusal = moment if refusal is None else max(refusal, moment)
        else:
            success = moment if success is None else max(success, moment)
    to_dt = lambda m: None if m is None else datetime.datetime.fromtimestamp(m, datetime.timezone.utc)
    return to_dt(success), to_dt(refusal)


def _answers(path, at):
    success, refusal = last_answer(path, at)
    return (None if success is None else success.timestamp(),
            None if refusal is None else refusal.timestamp())


def _meta(path) -> dict:
    try:
        meta = json.loads(Path(str(path)[:-len(".jsonl")] + ".meta.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return meta if isinstance(meta, dict) else {}


def _description(path) -> str:
    return " ".join(str(_meta(path).get("description") or "").split())


def _launch_calls(record) -> dict:
    """{id вызова Agent/Task: описание} записи ассистента."""
    message = record.get("message")
    content = message.get("content") if isinstance(message, dict) else None
    return {str(block.get("id")): " ".join(str((block.get("input") or {}).get("description") or "").split())
            for block in (content if isinstance(content, list) else [])
            if isinstance(block, dict) and block.get("type") == "tool_use" and block.get("name") in LAUNCH_TOOLS}


def _mtime(path) -> float | None:
    try:
        return path.stat().st_mtime
    except OSError:
        return None   # помощник исчез между перечислением и чтением


def _is_progress(record) -> bool:
    """Продвижение помощника: его ответ или результат его инструмента.

    Уведомления, вложения и очередь тоже дописывают транскрипт, но молчащего
    помощника не двигают.
    """
    if record.get("type") == "assistant":
        return True
    message = record.get("message")
    content = message.get("content") if record.get("type") == "user" and isinstance(message, dict) else None
    return isinstance(content, list) and any(
        isinstance(b, dict) and b.get("type") == "tool_result" for b in content)


# ── факты транскрипта и память о них ───────────────────────────────────────
# Судья спрашивает у транскрипта одно и то же каждую минуту, а сессия с помощниками — сотни
# мегабайт. Факты накапливаются построчно, поэтому между запусками помнится место и свод до него.
MEMORY_NAME = "stall-memory.json"
MEMORY_SESSIONS = 4      # смена, дорабатывающая и запас: судят их, остальное — прошлое


def _no_facts() -> dict:
    """events — для реестра; calls — запуски {id: [момент, описание]}; answered — те из них, у которых есть
    результат; success, refusal, progress — последние моменты; newest — самая новая учтённая запись."""
    return {"events": [], "calls": {}, "answered": [], "success": None, "refusal": None, "progress": None, "newest": 0.0}


def _latest(facts: dict, name: str, moment: float) -> None:
    facts[name] = moment if facts[name] is None else max(facts[name], moment)


def _fold_line(facts: dict, line: str, at: float) -> None:
    """Вносит в факты одну строку транскрипта не позже at.

    Результат и отказ помнятся только для своего вызова: он в транскрипте всегда раньше ответа,
    а чужих tool_result на порядки больше.
    """
    if not ('"assistant"' in line or '"tool_result"' in line or any(needle in line for needle in LEDGER_NEEDLES)):
        return
    if '"tool_result"' in line:
        stamp = RECORD_STAMP.search(line)
        moment = _epoch(stamp.group(1)) if stamp else None
        if moment is None or moment <= at:
            facts["answered"] += [call for call in RESULT_ID.findall(line) if call in facts["calls"]]
    try:
        record = json.loads(line)
    except ValueError:
        return
    moment = _epoch(record.get("timestamp"))
    if moment is None or moment > at:
        return
    facts["newest"] = max(facts["newest"], moment)
    if '"tool_result"' not in line and '"tool_use"' in line:
        facts["calls"].update((call, [moment, description]) for call, description in _launch_calls(record).items())
    for event in _ledger_events(record):
        if event[0] != "refused" or any(kind == "resume" and call == event[3] for kind, _, _, call in facts["events"]):
            facts["events"].append(list(event))
    kind = record.get("type")
    if kind == "assistant":
        _latest(facts, "refusal" if record.get("isApiErrorMessage") or record.get("error") else "success", moment)
    if _is_progress(record):
        _latest(facts, "progress", moment)


def _facts_of(path, at: float) -> dict:
    """Факты транскрипта на момент at, чтением целиком; файла нет — пустые."""
    facts = _no_facts()
    try:
        with open(path, encoding="utf-8", errors="replace") as stream:
            for line in stream:
                _fold_line(facts, line, at)
    except OSError:
        pass   # помощник исчез между перечислением и чтением
    return facts


def _facts_since_mark(reader, path, entry: dict, at: float) -> tuple:
    """(запись памяти о транскрипте, факты на момент at)."""
    fresh = reader.appended(path, entry.get("mark"))
    facts = _no_facts() if fresh.restarted else entry["facts"]
    for line in fresh.lines:
        _fold_line(facts, line.decode("utf-8", "replace"), float("inf"))
    entry = {"mark": fresh.mark, "facts": facts}
    if fresh.tail:
        # Недописанная строка судится сейчас, но в память не идёт: её дочитает следующий запуск.
        facts = copy.deepcopy(facts)
        _fold_line(facts, fresh.tail.decode("utf-8", "replace"), float("inf"))
    # Свод знает «сейчас», а спросили о прошлом (или часы писателя впереди) — только чтение целиком.
    return entry, facts if facts["newest"] <= at else _facts_of(path, at)


def session_facts(paths, at: float) -> dict:
    """{путь: факты} транскриптов сессии без памяти."""
    return {str(path): _facts_of(path, at) for path in paths}


def remembered_facts(paths, at: float) -> dict:
    """То же, что session_facts, но читается только дописанное с прошлого запуска.

    Память — ускоритель, а не источник: нет её, испорчена, писана другой редакцией судьи или
    некуда писать — транскрипты читаются целиком.
    """
    sys.path.insert(0, str(Path(__file__).resolve().parent / "lib"))
    try:
        import append_reader
        import config
    except ImportError:
        return session_facts(paths, at)      # стенд пробы без библиотек
    memory_path = Path(config.log_dir()) / MEMORY_NAME
    judge = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
    try:
        memory = json.loads(memory_path.read_text(encoding="utf-8"))
        sessions = memory["sessions"] if memory["judge"] == judge else {}
    except (OSError, ValueError, KeyError, TypeError):
        sessions = {}
    main_path = str(paths[0])
    known, entries, facts = sessions.pop(main_path, {}), {}, {}
    for path in map(str, paths):
        try:
            entries[path], facts[path] = _facts_since_mark(append_reader, path, known.get(path, {}), at)
        except OSError:
            facts[path] = _no_facts()        # помощник исчез между перечислением и чтением
    others = [(path, entry) for path, entry in sessions.items() if os.path.exists(path)]
    recent = dict([*others, (main_path, entries)][-MEMORY_SESSIONS:])
    _remember(memory_path, {"judge": judge, "sessions": recent})
    return facts


def _remember(memory_path: Path, memory: dict) -> None:
    """Судей несколько (сторожа, хуки), замка нет: пишется целый файл, и прав любой последний."""
    try:
        draft, name = tempfile.mkstemp(dir=memory_path.parent, prefix=MEMORY_NAME + ".")
    except OSError:
        return
    try:
        with os.fdopen(draft, "w", encoding="utf-8") as stream:
            json.dump(memory, stream, ensure_ascii=False)
        os.replace(name, memory_path)
    except OSError:
        os.unlink(name)


def _newest_of(facts: dict, paths, name: str) -> float | None:
    return max((facts[str(path)][name] for path in paths if facts[str(path)][name] is not None), default=None)


def _with_live_descendants(paths, files, ledger):
    """Транскрипты и их ещё не закончившие потомки: управляющий жив, пока идёт его исполнитель."""
    ids = {p.stem[len("agent-"):] for p in paths}
    kids = [p for agent_id, p in files.items() if _meta(p).get("parentAgentId") in ids
            and (agent_id not in ledger or ledger[agent_id].notified_at is None)]
    return [*paths, *(_with_live_descendants(kids, files, ledger) if kids else [])]


def _orphan(path, ledger) -> bool:
    """Родитель помощника уже закончил: его результат принимать некому."""
    parent = ledger.get(_meta(path).get("parentAgentId"))
    return parent is not None and parent.notified_at is not None


def _minutes_since(moment: float, at: float) -> int:
    return max(0, int((at - moment) // 60))


def _make_helper(agent_id, description, answered, started, silent_since, at) -> Helper:
    """Строка помощника; answered=None — ответов не было, ответ мерится с запуска."""
    return Helper(agent_id, description, _minutes_since(answered if answered is not None else started, at),
                  _minutes_since(started, at), _minutes_since(silent_since, at))


def _is_fresh_work(answered, refused, at: float, fresh_sec: int) -> bool:
    """Мерка пульса: недавний успешный ответ, за которым не стоит отказ."""
    if answered is None or at - answered >= fresh_sec:
        return False
    return refused is None or refused <= answered


def work_judgement(main_path, at: float, fresh_min: int, hung_min: int = HELPER_HUNG_DEFAULT_MIN,
                   read_facts=session_facts) -> Judgement:
    """Работа сессии: главная ИЛИ живой помощник; at — момент суждения (epoch).

    helpers — идущие (запуск без результата), hung — идущие, но молчащие дольше
    hung_min; обе группы удерживают ротацию, а в `работа_*` входят только свежие
    ответы. read_facts — чем читать транскрипты: целиком или с памятью (remembered_facts).
    """
    files = {path.stem[len("agent-"):]: path for path in _helper_files(main_path)}
    facts = read_facts([main_path, *files.values()], at)
    ledger = _ledger_of(event for found in facts.values() for event in found["events"])
    calls = {call: info for found in facts.values() for call, info in found["calls"].items()}
    answered_calls = {call for found in facts.values() for call in found["answered"]}
    open_calls = {call: info for call, info in calls.items() if call not in answered_calls}
    fresh_sec, hung_sec = fresh_min * 60, hung_min * 60
    live, hung, ages = [], [], []

    def place(helper: Helper, answered, refused, silent_sec, orphan=False):
        limit = min(fresh_sec, hung_sec) if orphan else hung_sec
        (hung if silent_sec >= limit else live).append(helper)
        if _is_fresh_work(answered, refused, at, fresh_sec):
            ages.append(max(0, at - answered))

    for agent_id, entry in sorted(ledger.items()):
        if entry.activated_at is None or entry.notified_at is not None:
            continue
        path = files.get(agent_id)
        answered, refused = (facts[str(path)][name] if path else None for name in ("success", "refusal"))
        started = entry.started_at if entry.started_at is not None else entry.activated_at
        written = _newest_of(facts, _with_live_descendants([path], files, ledger), "progress") if path else None
        silent_since = max(started, written) if written is not None else started
        helper = _make_helper(agent_id, _description(path) if path else "", answered, started, silent_since, at)
        place(helper, answered, refused, at - silent_since, bool(path) and _orphan(path, ledger))

    # Файлы вне реестра: помощник не фоном (его вызов открыт) либо реестр не узнал живого.
    registered = set(ledger)
    outside = {agent_id: path for agent_id, path in files.items() if agent_id not in registered}
    claimed = {agent_id for agent_id, path in outside.items() if _meta(path).get("toolUseId") in calls}
    stray = [agent_id for agent_id in outside if agent_id not in claimed]
    for call, (moment, description) in sorted(open_calls.items(), key=lambda item: item[1][0]):
        mine = [outside[a] for a in outside if _meta(outside[a]).get("toolUseId") == call]
        # Без метки вызова в .meta.json помощник не фоном — любой посторонний файл,
        # тронутый после запуска: старее запуска он принадлежать этому вызову не может.
        mine = mine or [outside[a] for a in stray if (_mtime(outside[a]) or 0) >= moment]
        answered, refused = _newest_of(facts, mine, "success"), _newest_of(facts, mine, "refusal")
        written = _newest_of(facts, _with_live_descendants(mine, files, ledger), "progress")
        silent_since = max(moment, written) if written is not None else moment
        place(_make_helper(call, description, answered, moment, silent_since, at),
              answered, refused, at - silent_since, any(_orphan(path, ledger) for path in mine))

    if not open_calls:
        unknown = []
        for agent_id in stray:
            written = _mtime(outside[agent_id])
            if written is None or 0 <= at - written >= fresh_sec:
                continue    # файл, не тронутый дольше порога, свежего ответа не несёт
            answered = facts[str(outside[agent_id])]["success"]
            if answered is not None and at - answered < fresh_sec:
                unknown.append(agent_id)
        if unknown:
            raise LedgerRefusal(
                f"отказ: в реестре помощников нет {len(unknown)} живых транскриптов "
                f"(моложе {fresh_min} мин): {', '.join(unknown)} — формат записи запуска сменился?")
    main_answered = facts[str(main_path)]["success"]
    main_min = None
    if main_answered is not None:
        ages.append(max(0, at - main_answered))
        main_min = int(ages[-1] // 60)
    return Judgement(int(min(ages)) if ages else None, main_min, live, hung)


def idle_minutes(main_path, mark_epoch: float, at: float) -> int:
    """Простой от последней работы: между последним ответом до метки и первым после.

    Работа — успешный ответ главной ИЛИ любого помощника сессии. Ответа после
    метки нет — до at; до метки не было ответов вовсе — от самой метки.
    """
    moments = []
    for path in [main_path, *_helper_files(main_path)]:
        for record in _lines(path, ('"assistant"',)):
            if record.get("type") != "assistant" or record.get("isApiErrorMessage") or record.get("error"):
                continue
            moment = _epoch(record.get("timestamp"))
            if moment is not None and moment <= at:
                moments.append(moment)
    before = max((m for m in moments if m <= mark_epoch), default=mark_epoch)
    after = min((m for m in moments if m > mark_epoch), default=at)
    return max(0, int((after - before) // 60))


def answered_after(main_path, mark_epoch: float, at: float) -> bool:
    """Был ли успешный ответ главной или помощника НОВЕЕ метки."""
    for path in [main_path, *_helper_files(main_path)]:
        success, _ = _answers(path, at)
        if success is not None and success > mark_epoch:
            return True
    return False


# Только первое лицо: «карточка ждёт проверки» — обычные слова отчёта смены, которая работает дальше.
WAIT_WORDS = re.compile(r"(?<!не )\b(?:жду|жд[её]м|ожида(?:ю|ем))\b", re.I)


def reply_waits(path, since: float) -> bool:
    """Кончился ли ход после since словами «жду»: в последней реплике или в статусе владельцу,
    после которого других вызовов не было.

    Последней записью обязана быть реплика: ход, оборванный на инструменте, — простой, а не ожидание.
    """
    status_waits, last = False, ""
    for record in _lines(path, ('"assistant"',)):
        moment = _epoch(record.get("timestamp"))
        if record.get("type") != "assistant" or moment is None or moment <= since \
                or record.get("isApiErrorMessage") or record.get("error"):
            continue
        content = (record.get("message") or {}).get("content") or []
        blocks = [b for b in content if isinstance(b, dict)] if isinstance(content, list) else []
        commands = [str((b.get("input") or {}).get("command")) for b in blocks if b.get("type") == "tool_use"]
        for command in commands:
            status_waits = "--статус" in command and bool(WAIT_WORDS.search(command))
        last = "" if commands else " ".join(str(b.get("text")) for b in blocks if b.get("type") == "text")
    return bool(last) and (status_waits or bool(WAIT_WORDS.search(last)))


def projects_dir() -> Path:
    return Path(os.environ.get("CLAUDE_PROJECTS_DIR") or Path.home() / ".claude" / "projects")


def project_transcripts() -> Path | None:
    """Каталог транскриптов проекта: то же правило кодирования пути, что у сторожей."""
    sys.path.insert(0, str(Path(__file__).resolve().parent / "lib"))
    import config
    project = config.конфиг().get("PROJECT_DIR") or ""
    for encoded in (project.replace("/", "-"), re.sub(r"[^a-zA-Z0-9]", "-", project)):
        if project and (projects_dir() / encoded).is_dir():
            return projects_dir() / encoded
    return None


def _entrypoint(path) -> str | None:
    """Откуда запущена сессия (cli — смена, sdk-cli — headless-прогон); из первых записей."""
    for number, record in enumerate(_lines(path)):
        if record.get("entrypoint"):
            return str(record["entrypoint"])
        if number >= 50:
            break
    return None


def shift_transcript(folder: Path, skip: str = "") -> str | None:
    """Свежайший верхний транскрипт СМЕНЫ: headless-прогоны (sdk-cli) пропускаются.

    Они пишут рядом и бывают свежее смены (16 из 40 последних), а помощники
    живут в транскрипте смены. skip — sid смены, которую надо исключить:
    дорабатывающая смена пишет рядом с преемником и бывает свежее его.
    """
    for path in sorted(folder.glob("*.jsonl"), key=lambda p: p.stat().st_mtime, reverse=True):
        if _entrypoint(path) == "cli" and path.stem != skip:
            return str(path)
    return None


def resolve_transcript(argument: str) -> str | None:
    """Путь к транскрипту по пути или по sid; без довода — свежайший транскрипт проекта."""
    if argument and os.path.isfile(argument):
        return argument
    folder = project_transcripts()
    if folder is None:
        return None
    if argument:
        candidate = folder / f"{argument}.jsonl"
        return str(candidate) if candidate.is_file() else None
    files = sorted(folder.glob("*.jsonl"), key=lambda p: p.stat().st_mtime, reverse=True)
    return str(files[0]) if files else None


def _format_judgement(judgement: Judgement) -> str:
    # Пустое значение, а не «нет»: у ответов главной может не быть, а потребители
    # (limit-watch, сторож) числовые поля сверяют регуляркой и пустое отбрасывают.
    blank = lambda value: "" if value is None else value
    rows = [("работа_мин", blank(judgement.work_min)), ("работа_сек", blank(judgement.work_sec)),
            ("главная_мин", "нет" if judgement.main_min is None else judgement.main_min),
            ("помощников", len(judgement.helpers)), ("зависших", len(judgement.hung))]
    lines = [f"{key}\t{value}" for key, value in rows]
    lines += [f"помощник\t{h.agent_id}\t{h.answer_min}\t{h.running_min}\t{h.description}"
              for h in judgement.helpers]
    lines += [f"зависший\t{h.agent_id}\t{h.silent_min}\t{h.running_min}\t{h.description}"
              for h in judgement.hung]
    return "\n".join(lines)


def _work_cli(argv) -> int:
    if not argv or (argv[0].startswith("--") and argv[0] != "--shift"):
        print("нужен транскрипт, sid или --shift", file=sys.stderr)
        return 2
    at = time.time()
    rest = argv[1:]
    if rest:
        if rest[0] != "--на" or len(rest) != 2 or _epoch(rest[1]) is None:
            print("незнакомый довод: ожидалось --на <ISO UTC>", file=sys.stderr)
            return 2
        at = _epoch(rest[1])
    if argv[0] == "--shift":
        folder = project_transcripts()
        path = shift_transcript(folder) if folder is not None else None
    else:
        path = resolve_transcript(argv[0])
    if path is None:
        return 1
    try:
        judgement = work_judgement(path, at, fresh_minutes(), hung_minutes(), remembered_facts)
    except LedgerRefusal as refusal:
        print(refusal, file=sys.stderr)
        return 3
    print(_format_judgement(judgement))
    # Какой транскрипт судили: `--shift` выбирает его сам, а сторожу нужен id смены.
    print(f"транскрипт\t{path}")
    return 0


def _selftest() -> int:
    import tempfile
    плохо = 0
    путей = 0

    def проба(зачем, вышло, ждём):
        nonlocal плохо, путей
        путей += 1
        if вышло == ждём:
            print(f"  ок    {зачем}")
        else:
            плохо += 1
            print(f"  ПЛОХО {зачем}: вышло {вышло!r}, ждали {ждём!r}")

    # Целые секунды: дробное «сейчас» округляется в метке до микросекунды, и
    # ровно 25 минут становятся 24,99… — пол даёт 24 примерно в каждом втором прогоне.
    сейчас = float(int(time.time()))

    def метка(минут_назад):
        момент = datetime.datetime.fromtimestamp(
            сейчас - минут_назад * 60, datetime.timezone.utc)
        return момент.isoformat().replace("+00:00", "Z")

    с_каталогом = tempfile.mkdtemp()
    журнал = os.path.join(с_каталогом, "transkript.jsonl")

    # БОЛЬНОЙ СЛУЧАЙ 26.09.2026: сессия стоит в лимите, но строки в журнал
    # ПИШУТСЯ — отказы и пинки. По mtime это выглядело работой «простой 0 мин».
    with open(журнал, "w", encoding="utf-8") as фх:
        фх.write(json.dumps({"type": "assistant", "timestamp": метка(25)}) + "\n")
        for сколько in (4, 3, 2, 1, 0):
            фх.write(json.dumps({"type": "assistant", "timestamp": метка(сколько),
                                 "isApiErrorMessage": True,
                                 "apiErrorStatus": 429}) + "\n")
    проба("БОЛЬНОЙ СЛУЧАЙ: свежие отказы 429 работой не считаются",
          немота_минут(журнал, сейчас=сейчас), 25)

    with open(журнал, "a", encoding="utf-8") as фх:
        фх.write(json.dumps({"type": "assistant", "timestamp": метка(1),
                             "error": "rate_limit"}) + "\n")
    проба("поле error без isApiErrorMessage — тоже не работа",
          немота_минут(журнал, сейчас=сейчас), 25)

    with open(журнал, "a", encoding="utf-8") as фх:
        фх.write(json.dumps({"type": "user", "timestamp": метка(0)}) + "\n")
    проба("запись пользователя работой агента не считается",
          немота_минут(журнал, сейчас=сейчас), 25)

    with open(журнал, "a", encoding="utf-8") as фх:
        фх.write(json.dumps({"type": "assistant", "timestamp": метка(2)}) + "\n")
    проба("успешный ответ немоту сбрасывает",
          немота_минут(журнал, сейчас=сейчас), 2)

    with open(журнал, "a", encoding="utf-8") as фх:
        фх.write("{битая строка\n")
    проба("битая строка соседей не рушит",
          немота_минут(журнал, сейчас=сейчас), 2)

    пустой = os.path.join(с_каталогом, "пусто.jsonl")
    open(пустой, "w", encoding="utf-8").close()
    проба("ответов нет — немоты не назвать", немота_минут(пустой), None)
    проба("файла нет — «не прочитали», а не ноль",
          немота_минут(os.path.join(с_каталогом, "нет-такого.jsonl")), None)

    кривое = os.path.join(с_каталогом, "кривая-метка.jsonl")
    with open(кривое, "w", encoding="utf-8") as фх:
        фх.write(json.dumps({"type": "assistant", "timestamp": "позавчера"}) + "\n")
    проба("метка не разбирается — не назвать, а не ноль",
          немота_минут(кривое), None)

    будущее = os.path.join(с_каталогом, "будущее.jsonl")
    with open(будущее, "w", encoding="utf-8") as фх:
        фх.write(json.dumps({"type": "assistant", "timestamp": метка(-10)}) + "\n")
    проба("метка из будущего не даёт отрицательной немоты",
          немота_минут(будущее, сейчас=сейчас), 0)

    # ── помощники: «идёт» = запуск без результата, а не свежий ответ ─────────
    helper_id = "a" + "1" * 16

    def запись(вид, минут_назад, **extra):
        return {"type": вид, "timestamp": метка(минут_назад), "entrypoint": "cli", **extra}

    def сцена(имя, главная, помощник=None, помощник_молчит_мин=0, meta=None):
        папка = os.path.join(с_каталогом, имя)
        os.makedirs(os.path.join(папка, "s", "subagents"))
        путь = os.path.join(папка, "s.jsonl")
        with open(путь, "w", encoding="utf-8") as фх:
            фх.writelines(json.dumps(r, ensure_ascii=False) + "\n" for r in главная)
        if помощник is not None:
            файл = os.path.join(папка, "s", "subagents", f"agent-{helper_id}.jsonl")
            with open(файл, "w", encoding="utf-8") as фх:
                фх.writelines(json.dumps(r, ensure_ascii=False) + "\n" for r in помощник)
            os.utime(файл, (сейчас - помощник_молчит_мин * 60,) * 2)
            if meta:
                with open(файл[:-len(".jsonl")] + ".meta.json", "w", encoding="utf-8") as фх:
                    json.dump(meta, фх, ensure_ascii=False)
        return путь

    def запуск_фоном(минут_назад):
        return [запись("assistant", минут_назад, message={"content": [
                    {"type": "tool_use", "id": "toolu_bg", "name": "Agent",
                     "input": {"description": "фон", "run_in_background": True}}]}),
                запись("user", минут_назад, message={"content": [
                    {"type": "tool_result", "tool_use_id": "toolu_bg", "content": "запущен"}]},
                       toolUseResult={"status": "async_launched", "agentId": helper_id})]

    def вызов_не_фоном(минут_назад):
        return запись("assistant", минут_назад, message={"content": [
            {"type": "tool_use", "id": "toolu_fg", "name": "Agent",
             "input": {"description": "не-фон", "prompt": "работа"}}]})

    ответ_главной = запись("assistant", 1, message={"content": [{"type": "text", "text": "жду"}]})
    ответ_помощника = lambda минут: запись("assistant", минут, agentId=helper_id, isSidechain=True,
                                           message={"content": [{"type": "text", "text": "шаг"}]})

    def суд(путь):
        return work_judgement(путь, сейчас, 20, 120)

    j = суд(сцена("тихий", запуск_фоном(60) + [ответ_главной], [ответ_помощника(25)], 25))
    проба("БОЛЬНОЙ СЛУЧАЙ 02.11: помощник молчит 25 мин, уведомления нет — идёт",
          (len(j.helpers), len(j.hung)), (1, 0))
    j = суд(сцена("законченный", запуск_фоном(60) + [ответ_главной, запись("user", 5, message={"content":
          "<task-notification>\n<task-id>" + helper_id + "</task-id>\n</task-notification>"})],
          [ответ_помощника(6)], 6))
    проба("уведомление о конце — не идёт", (len(j.helpers), len(j.hung)), (0, 0))
    уведомление = lambda минут: запись("user", минут, message={"content":
        "<task-notification>\n<task-id>" + helper_id + "</task-id>\n</task-notification>"})
    счётчик_вызовов = iter(range(100))

    # Форма снята с живого tool_result 07.11 (транскрипт 35b41ed1…): без is_error,
    # content — список блоков text, в тексте JSON.
    отказ_без_ошибки = [{"type": "text", "text": json.dumps({"success": False, "message":
        'Agent "' + helper_id + '" could not be resumed: No transcript found for agent ID: ' + helper_id + "."},
        separators=(",", ":"))}]
    успех_json = [{"type": "text", "text": json.dumps({"success": True, "message": "Message queued"})}]

    def возврат(минут, отклонён=False, content="итог"):
        вызов = f"toolu_sm{next(счётчик_вызовов)}"
        итог = {"type": "tool_result", "tool_use_id": вызов, "content": content}
        if отклонён:
            итог["is_error"] = True
        return [запись("assistant", минут, message={"content": [
                    {"type": "tool_use", "id": вызов, "name": "SendMessage", "input": {"to": helper_id}}]}),
                запись("user", минут, message={"content": [итог]})]
    j = суд(сцена("возвращён-и-закончил", запуск_фоном(90) + [уведомление(80), *возврат(30),
          уведомление(20), ответ_главной], [ответ_помощника(21)], 21))
    проба("возвращён и закончил (уведомление после возврата) — не идёт и не завис",
          (len(j.helpers), len(j.hung)), (0, 0))
    j = суд(сцена("возвращён-идёт", запуск_фоном(90) + [уведомление(80), *возврат(30), ответ_главной],
          [ответ_помощника(2)], 2))
    проба("возвращён и ещё не закончил — идёт", (len(j.helpers), len(j.hung)), (1, 0))
    j = суд(сцена("возвращён-закончил-возвращён", запуск_фоном(90) + [уведомление(80), *возврат(60),
          уведомление(50), *возврат(10), ответ_главной], [ответ_помощника(2)], 2))
    проба("возвращён, закончил, возвращён снова — идёт", (len(j.helpers), len(j.hung)), (1, 0))
    j = суд(сцена("возврат-отклонён", запуск_фоном(90) + [уведомление(80), *возврат(10, отклонён=True), ответ_главной],
          [ответ_помощника(81)], 81))
    проба("БОЛЬНОЙ СЛУЧАЙ 04.11: возврат отклонён хуком — помощник не поднят, не идёт",
          (len(j.helpers), len(j.hung)), (0, 0))
    j = суд(сцена("отказ-без-is_error", запуск_фоном(90) + [уведомление(80), *возврат(10, content=отказ_без_ошибки),
          ответ_главной], [ответ_помощника(81)], 81))
    проба("БОЛЬНОЙ СЛУЧАЙ 07.11: отказ SendMessage текстом success:false без is_error — помощник не идёт",
          (len(j.helpers), len(j.hung)), (0, 0))
    j = суд(сцена("успех-json", запуск_фоном(90) + [уведомление(80), *возврат(10, content=успех_json),
          ответ_главной], [ответ_помощника(2)], 2))
    проба("успешный SendMessage (success:true) — помощник идёт", (len(j.helpers), len(j.hung)), (1, 0))
    j = суд(сцена("завис", запуск_фоном(300) + [ответ_главной], [ответ_помощника(130)], 130))
    проба("молчит 130 мин (> 120) — завис, а не идёт", (len(j.helpers), len(j.hung)), (0, 1))
    # БОЛЬНОЙ СЛУЧАЙ 13.11: служебная строка (уведомление, вложение) двигала mtime
    # транскрипта и обнуляла молчание помощника, который ничего не делал.
    # «progress» несёт вложенный ответ: грубый отбор строк его пропускает, решает
    # разбор записи.
    служебная = lambda минут: [
        запись("user", минут, origin={"kind": "task-notification"}, message={"content":
            "[SYSTEM NOTIFICATION - NOT USER INPUT]"}),
        запись("attachment", минут),
        запись("progress", минут, data={"message": {"type": "assistant"}})]
    суд30 = lambda путь: work_judgement(путь, сейчас, 20, 30)
    ид = lambda строки: [h.agent_id for h in строки]
    j = суд30(сцена("служебные-строки", запуск_фоном(300) + [ответ_главной],
          [ответ_помощника(45), *служебная(1)], 0))
    проба("БОЛЬНОЙ СЛУЧАЙ 13.11: после ответа 45 мин назад только служебные строки — завис",
          (len(j.helpers), len(j.hung)), (0, 1))
    j = суд30(сцена("результат-инструмента", запуск_фоном(300) + [ответ_главной],
          [ответ_помощника(45), запись("user", 5, message={"content": [
              {"type": "tool_result", "tool_use_id": "toolu_x", "content": "вывод"}]})], 0))
    проба("результат инструмента 5 мин назад — продвижение, идёт", (len(j.helpers), len(j.hung)), (1, 0))
    родитель = "a" + "2" * 16
    запуск_родителя = запись("user", 400, message={"content": "запуск"},
                             toolUseResult={"status": "async_launched", "agentId": родитель})
    родитель_закончил = запись("user", 90, message={"content":
        "<task-notification>\n<task-id>" + родитель + "</task-id>\n</task-notification>"})
    ребёнок = {"parentAgentId": родитель, "spawnDepth": 2}
    j = суд30(сцена("сирота", запуск_фоном(300) + [запуск_родителя, родитель_закончил, ответ_главной],
          [ответ_помощника(25)], 25, ребёнок))
    проба("БОЛЬНОЙ СЛУЧАЙ 13.11: родитель закончил, помощник молчит 25 мин (>20) — завис",
          (helper_id in ид(j.hung), helper_id in ид(j.helpers)), (True, False))
    j = суд30(сцена("не-сирота", запуск_фоном(300) + [запуск_родителя, ответ_главной],
          [ответ_помощника(25)], 25, ребёнок))
    проба("родитель ещё идёт, помощник молчит 25 мин — идёт",
          (helper_id in ид(j.hung), helper_id in ид(j.helpers)), (False, True))
    j = суд30(сцена("сирота-работает", запуск_фоном(300) + [запуск_родителя, родитель_закончил, ответ_главной],
          [ответ_помощника(5)], 5, ребёнок))
    проба("родитель закончил, но помощник отвечал 5 мин назад — идёт",
          (helper_id in ид(j.hung), helper_id in ид(j.helpers)), (False, True))
    # M1: управляющий молча ждёт своего исполнителя — жив, пока тот продвигается.
    исполнитель = "a" + "3" * 16

    def сцена_с_исполнителем(имя, шаг_исполнителя_мин_назад, уведомление_мин_назад=None):
        запуск_исполнителя = запись("user", 40, message={"content": "запуск"},
                                    toolUseResult={"status": "async_launched", "agentId": исполнитель})
        конец = [] if уведомление_мин_назад is None else [запись("user", уведомление_мин_назад, message={"content":
            "<task-notification>\n<task-id>" + исполнитель + "</task-id>\n</task-notification>"})]
        путь = сцена(имя, запуск_фоном(300) + [ответ_главной],
                     [ответ_помощника(45), запуск_исполнителя, *конец], 45)
        файл = os.path.join(os.path.dirname(путь), "s", "subagents", f"agent-{исполнитель}.jsonl")
        with open(файл, "w", encoding="utf-8") as фх:
            фх.write(json.dumps(запись("assistant", шаг_исполнителя_мин_назад, agentId=исполнитель,
                                       isSidechain=True, message={"content": [{"type": "text", "text": "шаг"}]}),
                                ensure_ascii=False) + "\n")
        with open(файл[:-len(".jsonl")] + ".meta.json", "w", encoding="utf-8") as фх:
            json.dump({"parentAgentId": helper_id}, фх)
        return путь
    j = суд30(сцена_с_исполнителем("исполнитель-идёт", 3))
    проба("M1: исполнитель шагнул 3 мин назад — управляющий идёт, не завис",
          (helper_id in ид(j.hung), helper_id in ид(j.helpers)), (False, True))
    j = суд30(сцена_с_исполнителем("исполнитель-молчит", 35))
    проба("M1: исполнитель молчит 35 мин — оба зависли",
          (helper_id in ид(j.hung), исполнитель in ид(j.hung)), (True, True))
    j = суд30(сцена_с_исполнителем("исполнитель-закончил", 21, 20))
    проба("M1: исполнитель закончил (уведомление) — его шаг управляющему не засчитан, завис",
          (helper_id in ид(j.hung), исполнитель in ид(j.helpers) + ид(j.hung)), (True, False))
    j = суд(сцена("не-фоном", [вызов_не_фоном(30), ответ_главной], [ответ_помощника(1)], 1))
    проба("вызов не фоном без результата — идёт, строка несёт id вызова и описание",
          [(h.agent_id, h.description) for h in j.helpers], [("toolu_fg", "не-фон")])
    j = суд(сцена("не-фоном-готов", [вызов_не_фоном(30), запись("user", 20, message={"content": [
          {"type": "tool_result", "tool_use_id": "toolu_fg", "content": "готово"}]}), ответ_главной]))
    проба("вызов не фоном получил результат — не идёт", (len(j.helpers), len(j.hung)), (0, 0))
    проба("помощников нет и ответов главной нет — суждение есть, работы нет",
          суд(сцена("пусто", [])).work_sec, None)

    headless = os.path.join(с_каталогом, "проект")
    os.makedirs(headless)
    for имя, вход, назад in (("смена", "cli", 5), ("прогон", "sdk-cli", 1)):
        файл = os.path.join(headless, имя + ".jsonl")
        with open(файл, "w", encoding="utf-8") as фх:
            фх.write(json.dumps({"type": "assistant", "entrypoint": вход, "timestamp": метка(назад)}) + "\n")
        os.utime(файл, (сейчас - назад * 60,) * 2)
    проба("--shift пропускает headless-прогон и берёт свежайшую смену",
          os.path.basename(shift_transcript(Path(headless)) or ""), "смена.jsonl")

    import subprocess

    def cli(*доводы):
        return subprocess.run([sys.executable, __file__, *доводы], capture_output=True, text=True)

    # CLI идёт первым: без довода skip вызов ниже падает TypeError и прячет красноту CLI.
    вышло = cli("--shift-path", headless)
    проба("CLI --shift-path печатает путь смены",
          (вышло.stdout.strip(), вышло.returncode), (os.path.join(headless, "смена.jsonl"), 0))
    вышло = cli("--shift-path", headless, "--skip", "смена")
    проба("CLI --shift-path без смены — код 1, stdout пуст", (вышло.stdout, вышло.returncode), ("", 1))
    # Без довода старый разбор принял бы «--shift-path» за путь транскрипта и вернул 1:
    # код 2 отличает «плохие доводы» от «смены нет».
    проба("CLI --shift-path без каталога — код 2", cli("--shift-path").returncode, 2)
    проба("CLI --shift-path --skip без sid — код 2", cli("--shift-path", headless, "--skip").returncode, 2)
    вышло = cli("--entrypoint", os.path.join(headless, "прогон.jsonl"))
    проба("CLI --entrypoint называет вход прогона", (вышло.stdout.strip(), вышло.returncode), ("sdk-cli", 0))
    без_поля = os.path.join(с_каталогом, "без-входа.jsonl")
    with open(без_поля, "w", encoding="utf-8") as фх:
        фх.write(json.dumps({"type": "assistant", "timestamp": метка(1)}) + "\n")
    вышло = cli("--entrypoint", без_поля)
    проба("CLI --entrypoint без поля — «нет», код 0", (вышло.stdout.strip(), вышло.returncode), ("нет", 0))

    # Дорабатывающая смена пишет рядом с преемником и бывает свежее его (спека 14.3 п. 5):
    # сторож сессий исключает её sid. Фильтр живёт здесь, а не копией в session-warden.sh.
    # Вторая cli-смена старше: реализация «skip задан → None» на одной смене прошла бы.
    старая = os.path.join(headless, "старая.jsonl")
    with open(старая, "w", encoding="utf-8") as фх:
        фх.write(json.dumps({"type": "assistant", "entrypoint": "cli", "timestamp": метка(10)}) + "\n")
    os.utime(старая, (сейчас - 10 * 60,) * 2)
    try:
        пропуск = os.path.basename(shift_transcript(Path(headless), skip="смена") or "")
    except TypeError as ошибка:
        пропуск = f"TypeError: {ошибка}"
    проба("--skip исключает sid и берёт следующую смену", пропуск, "старая.jsonl")
    вышло = cli("--shift-path", headless, "--skip", "смена")
    проба("CLI --shift-path --skip берёт следующую смену",
          (вышло.stdout.strip(), вышло.returncode), (старая, 0))
    проба("--skip пустой — прежнее поведение, свежайшая смена",
          os.path.basename(shift_transcript(Path(headless)) or ""), "смена.jsonl")

    if плохо:
        print(f"САМОТЕСТ ПРОВАЛЕН: путей {путей}, неудач {плохо}")
        return 1
    print(f"САМОТЕСТ ПРОЙДЕН: {путей} путей, больной случай первым")
    return 0


def _shift_path_cli(args) -> int:
    """--shift-path <каталог> [--skip <sid>]: 0 — путь на stdout, 1 — смены нет, 2 — плохие доводы."""
    skip = ""
    if len(args) == 3 and args[1] == "--skip":
        skip = args[2]
    elif len(args) != 1:
        print("нужно: --shift-path <каталог> [--skip <sid>]", file=sys.stderr)
        return 2
    path = shift_transcript(Path(args[0]), skip)
    if path is None:
        return 1
    print(path)
    return 0


def _entrypoint_cli(args) -> int:
    if len(args) != 1:
        print("нужно: --entrypoint <транскрипт>", file=sys.stderr)
        return 2
    print(_entrypoint(args[0]) or "нет")
    return 0


def main(argv) -> int:
    if "--selftest" in argv:
        return _selftest()
    if argv and argv[0] == "--shift-path":
        return _shift_path_cli(argv[1:])
    if argv and argv[0] == "--entrypoint":
        return _entrypoint_cli(argv[1:])
    if argv and argv[0] == "--работа":
        return _work_cli(argv[1:])
    if argv and argv[0] == "--ждёт-ли":
        return 0 if reply_waits(argv[1], float(argv[2])) else 1
    if not argv:
        print("нужен путь к транскрипту", file=sys.stderr)
        return 2
    минут = немота_минут(argv[0])
    if минут is None:
        return 1
    print(минут)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
