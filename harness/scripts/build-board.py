#!/usr/bin/env python3
"""Снимок доски канбана для панели владельца — функциями гейта пайплайна.

    python3 scripts/build-board.py      # пишет board.json в каталог состояния панели

Стадию задачи нигде не хранят: её вычисляет гейт `check-pipeline.py` из статуса
и бумаг. Доска зовёт ЕГО функции (импортом, не копией), поэтому то, что
владелец видит в колонке, — ровно то, что гейт скажет при закрытии задачи.
Служба панели git не зовёт и в проект не пишет — снимок собирает эта сторона
(пользователь agent) и кладёт готовым в каталог состояния панели.
"""
from __future__ import annotations

import contextlib
import copy
import fcntl
import functools
import hashlib
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "lib"))
import board_memory  # noqa: E402
import config  # noqa: E402
import events  # noqa: E402
import git_store  # noqa: E402
import live_config  # noqa: E402
import paper_versions  # noqa: E402
import shared_passes  # noqa: E402
import task_history  # noqa: E402

HERE = Path(__file__).resolve().parent
BOARD_DATA = Path(os.environ.get("HARNESS_BOARD_DATA")
                  or HERE.parent / "harness" / "config" / "board.yaml")
TEXT_LIMIT = 4000
SKILLS_TAIL = 2000
COMMITS_LIMIT = 20
# Стадия без бумаги: её признак — коммиты задачи в git проекта, а не файл.
# Ворот она не доказывает: git commit --no-verify обходит pre-commit.
CODE_STAGE = "код"
# Карточку со всеми бумагами спека ставит на ревью кода с «закрыть в test».
READY_STAGE = "ревью_кода"


def load_script(name: str, file: str):
    spec = importlib.util.spec_from_file_location(name, HERE / file)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def load_gate():
    return load_script("check_pipeline", "check-pipeline.py")


@functools.lru_cache(maxsize=1)
def key_filter():
    # Тот же фильтр, что у карточки: ключ, присланный владельцем в канал или
    # попавший в журнал задачи, не едет ни в карту, ни на доску веб-панели.
    return load_script("map_from_message", "map-from-message.py").без_ключей


@functools.lru_cache(maxsize=1)
def board_data() -> dict:
    import yaml
    return yaml.safe_load(BOARD_DATA.read_text(encoding="utf-8")) or {}


def stages() -> list:
    return list(board_data()["колонки"])


def status_stage(status) -> str | None:
    return (board_data().get("по_статусу") or {}).get(status)


def column_name(step: str) -> str:
    return step.replace("_", " ")


def code_step(features) -> dict:
    if features is None:
        return {"шаг": CODE_STAGE, "путь": None, "есть": None,
                "почему": "git молчит — коммиты задачи не прочитаны"}
    count = features.get("коммитов") or 0
    return {"шаг": CODE_STAGE, "путь": None, "есть": bool(count),
            "почему": f"коммитов с Dev-Map: {count}" if count else "коммитов с Dev-Map нет"}


def step_list(card: dict, judge, root, settings, features) -> list:
    """Шаги и код — в порядке колонок, с отметкой: есть / нет / машиной не
    судится. Список требуемых — тот, по которому гейт судит ЗАКРЫТИЕ
    (`шаги_под_состояние` при status=test, плюс шаги приёмки вне wip), а не
    объявленный уровень: иначе
    доска говорит «бумаги собраны», а закрывающий коммит красный. Отметку и
    путь бумаги даёт гейт (`беды_в_двух_корнях`, `путь_бумаги`), не доска."""
    required = judge.шаги_под_состояние(settings, {**card, "status": "test"})
    if card.get("status") != "wip":
        # Мутации отложены до приёмки: пока задача в работе их не просят, но
        # после test они положены, и доска не должна называть их «не положен».
        required = required + (judge.шаги_приёмки_задачи(card, root) or [])
    steps = [code_step(features)]
    for step in judge.шаги_уровня(settings, "крупная"):
        if step not in required:
            steps.append({"шаг": step, "путь": None, "есть": None, "почему": "не положен этой задаче"})
            continue
        if step == "тесты":
            steps.append({"шаг": step, "путь": None, "есть": None, "почему": "машиной не судится"})
            continue
        # Индекс — чужая незаконченная работа. Задачу в работе ждёт закрывающий коммит: ей — его мерка.
        debts = judge.беды_в_двух_корнях(card, [step], root, staged=False, closing=card.get("status") == "wip")
        path, _name, _trouble = judge.путь_бумаги(card, step, root)
        if path is None and not debts:
            steps.append({"шаг": step, "путь": None, "есть": None, "почему": "машиной не судится"})
            continue
        steps.append({"шаг": step, "путь": str(path) if path else None, "есть": not debts,
                      "почему": "; ".join(debts)})
    order = stages()
    return sorted(steps, key=lambda s: order.index(s["шаг"]) if s["шаг"] in order else len(order))


def first_missing(steps: list) -> str | None:
    for step in steps:
        if step["есть"] is False:
            return column_name(step["шаг"])
    return None


def approval_pill(card: dict, judge) -> str:
    sent = judge.spec_approval.отправлена(card.get("id") or "")
    when = str((sent or {}).get("ts") or "")[:10]
    return f"ждёт твоего слова по спеке, отправлена {when}" if sent else \
        "ждёт твоего слова по спеке, не отправлена"


def light_gate_pill(card: dict, value, level: str, features) -> str:
    """Почему гейт бумаг не требует. У задачи с объявленным уровнем голое
    «цена 0, по коммитам мелкая» читалось как «задача мелкая»."""
    declared = (card.get("глубина") or {}).get("уровень")
    if not declared:
        return f"гейт шагов не требует: цена {value}, по коммитам {level}"
    if not (features or {}).get("коммитов"):
        return f"объявлена «{declared}», коммитов с Dev-Map ещё нет — гейт не судил"
    return (f"объявлена «{declared}», по коммитам пока «{level}» (цена {value}) — "
            f"бумаг гейт ещё не требует")


def wip_column(card: dict, judge, price, settings, root, steps, features) -> tuple:
    """(колонка, пилюли) задачи в работе — по суждению гейта."""
    value, debts = judge.долг_задачи(card, price, settings)
    if value is None:
        return None, ["история не прочитана: git молчит — это не «чисто»"]
    level = price.уровень(value, settings["пороги"])
    if level != "крупная":
        return (first_missing(steps) or column_name(READY_STAGE),
                [light_gate_pill(card, value, level, features)])
    waiting = judge.spec_approval.беды_одобрения(card.get("id") or "", card, root)
    if any(d in waiting for d in debts):
        return column_name("ревью_спеки"), [approval_pill(card, judge)]
    missing = first_missing(steps)
    if missing:
        return missing, []
    return column_name(READY_STAGE), ["бумаги собраны — закрыть в test"]


def closed_steps(card: dict, judge, price, settings, steps: list) -> tuple:
    """(шаги, пилюли) задачи, прошедшей закрытие. Цена не крупная — гейт бумаг
    не требовал: ✗ на бумаге читался бы как «пропустили», поэтому ○ и одна
    пилюля с ценой. Цена крупная — недостающие бумаги словами: задачу закрыли
    мимо гейта, и это новость."""
    value, _debts = judge.долг_задачи({**card, "status": "test"}, price, settings)
    if value is not None and price.уровень(value, settings["пороги"]) != "крупная":
        waived = [dict(s, есть=None, почему=f"не требовалось: цена {value}")
                  if s["есть"] is False and s["шаг"] != CODE_STAGE else s for s in steps]
        return waived, [f"гейт бумаг не требовал: цена {value}"]
    missing = [column_name(s["шаг"]) for s in steps if s["есть"] is False]
    return steps, [f"нет: {', '.join(missing)}"] if missing else []


STATUS_PILLS = {"беклог": "не трогаю без слова", "принято": "проверено машиной",
                "done": "проверено вами"}


def column(card: dict, judge) -> tuple:
    """(колонка, пилюли, шаги) карточки любого статуса. Шаги строятся для
    любого статуса: у test и done пройденный путь и нужен владельцу."""
    price = judge._модуль_цены()
    settings = price.конфиг()
    status = card.get("status")
    order = stages()
    first_step = column_name(next(s for s in order if s in judge.шаги_уровня(settings, "крупная")))
    steps, pills, place = [], [], None
    root, trouble = judge.корень_бумаг(card)
    if not card.get("глубина"):
        pills = ["глубины нет — шаги не назначены"] if status == "wip" else []
    elif trouble:
        pills = [f"судить нечем: {'PRODUCT_REPO пуст' if 'пуст' in trouble else trouble}"]
    else:
        features = price.признаки_задачи(card.get("id") or "")
        steps = step_list(card, judge, root, settings, features)
        if status == "wip":
            place, pills = wip_column(card, judge, price, settings, root, steps, features)
    if status == "wip":
        place = place or first_step
    elif status_stage(status):
        place = column_name(status_stage(status))
        if status == "test":
            pills = [card.get("чем_подтверждено") or "нечем подтверждено"]
        elif status in STATUS_PILLS:
            pills = [STATUS_PILLS[status]]
        if steps and status_stage(status) not in (order[0], status_stage("беклог")):   # в очереди и беклоге недостача — норма
            steps, verdict = closed_steps(card, judge, price, settings, steps)
            pills = pills + verdict
    else:
        place, pills = column_name(order[0]), [f"непонятный статус: {status}"]
    if card.get("blocked"):
        reason = str(card["blocked"])
        pills = pills + [reason if reason.startswith("ждёт") else f"ждёт: {reason}"]
    return place, pills, steps


def read_text(path: Path) -> str | None:
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    return key_filter()(text)[:TEXT_LIMIT]


def sources(card: dict, log_dir: Path) -> list:
    """Слова владельца, из которых задача заведена: inbox — текстом, иное — строкой."""
    found = []
    for raw in [card.get("источник")] + list(card.get("также_из") or []):
        if not raw:
            continue
        raw = str(raw)
        text = None
        if raw.startswith("inbox:"):
            message = raw[len("inbox:"):]
            for folder in (log_dir / "inbox" / "обработано", log_dir / "inbox"):
                text = read_text(folder / f"{message}.txt")
                if text is not None:
                    break
        found.append({"id": raw, "текст": text, "строка": raw})
    return found


def skills(log_dir: Path) -> dict:
    """Задача -> вызовы скилов из хвоста журнала: хвост разбирается раз на сборку."""
    calls: dict[str, list] = {}
    try:
        lines = (log_dir / "skills.jsonl").read_text(encoding="utf-8").splitlines()[-SKILLS_TAIL:]
    except OSError:
        return calls
    for line in lines:
        try:
            record = json.loads(line)
        except ValueError:
            continue
        calls.setdefault(record.get("task"), []).append(
            {"ts": record.get("ts"), "скил": record.get("skill"), "откуда_задача": record.get("откуда_задача")})
    return calls


def commits(task_id: str, repo: Path) -> list:
    return [{"хеш": commit.short, "дата": commit.authored, "тема": commit.subject}
            for commit in (task_history.commits(repo, task_id) or [])[:COMMITS_LIMIT]]


# Статус карточки → имя в счёте. Закрытое, ушедшее из карты, — отдельное поле «архив».
COUNTED = {"plan": "в_очереди", "wip": "в_работе", "test": "на_проверке", "беклог": "беклог", "принято": "закрыто", "done": "закрыто"}


def status_count(tasks: list) -> dict:
    """Сколько задач в каждом состоянии: вид показывает числа, а не вычитает одни из других."""
    found = dict.fromkeys([*COUNTED.values(), "непонятный_статус"], 0)
    for task in tasks:
        found[COUNTED.get(task["статус"], "непонятный_статус")] += 1
    return {**found, "всего": len(tasks)}


def archived(map_path: Path, shared: Path | None = None) -> int | None:
    """Сколько карточек в архиве; None — архив не прочитан (0 соврал бы). Разбор архива
    стоит секунды ради одного числа: в `shared` оно помнится по содержимому файла."""
    import yaml
    archive = map_path.parent / "docs" / "dev-map-archive.yaml"
    sha = board_memory.content(archive)
    kept = paper_versions.read_json(shared / "archive.json") if shared else {}
    if kept.get("sha") == sha:
        return kept.get("count")
    try:
        data = yaml.safe_load(archive.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError):
        return None
    if not isinstance(data, dict):
        return None
    count = sum(len(line.get("tasks") or []) for line in data.get("lines") or []
                if isinstance(line, dict))
    if shared:
        paper_versions.write_json(shared / "archive.json", {"sha": sha, "count": count})
    return count


def snapshot_of(card: dict, judge, repo: Path, log_dir: Path, called: dict) -> dict:
    place, pills, steps = column(card, judge)
    task_id = card.get("id") or ""
    value, level = None, None
    if card.get("status") == "wip" and card.get("глубина"):
        price = judge._модуль_цены()
        settings = price.конфиг()
        features = price.признаки_задачи(task_id)
        if features is not None:
            value = price.цена(features, settings["веса"])
            level = price.уровень(value, settings["пороги"])
    return {
        "id": task_id, "название": card.get("title") or task_id, "статус": card.get("status"),
        "колонка": place, "пилюли": pills, "уровень_объявлен": (card.get("глубина") or {}).get("уровень"),
        "уровень_по_коммитам": level, "цена": value, "шаги": steps,
        "источники": sources(card, log_dir), "журнал": read_text(repo / ".tasks" / task_id / "журнал.md"),
        "коммиты": commits(task_id, repo), "скилы": called.get(task_id, []),
    }


@contextlib.contextmanager
def run_caches(judge=None, store=None, run=None, silent=None):
    """Общее считается один раз на сборку, а не на карточку.

    За сборку дерево не меняется, а судьи на каждой карточке заново звали одни и
    те же чтения git и скан секретов всего репо (2 с на карточку) и заново
    разбирали одни и те же YAML. Кэш живёт ровно в этом блоке: следующая сборка
    видит дерево заново. Кэшируются только чтения: git и check-secrets.sh.
    `store` — хранилище на диске (git_store.AnswerStore): ответы git, не
    менявшиеся между сборками, отдаются из него, а не живым git.
    `run` — чем запускать вместо subprocess.run (shared_passes.SharedPasses.run).
    `silent` — список, куда ложатся запуски, которые не ответили: вышло время, убит
    сигналом. Судья называет это бедой карточки, но помнить такой ответ нельзя.
    """
    import yaml
    silent = [] if silent is None else silent
    system_run, real_load = subprocess.run, yaml.safe_load
    real_run = run or system_run
    runs, texts = {}, {}
    loader = getattr(yaml, "CSafeLoader", yaml.SafeLoader)

    def stored_run(args, kwargs):
        stored_key = store.key(args, kwargs) if store is not None else None
        if stored_key is None:
            return real_run(args, **kwargs)
        done = store.get(stored_key, args)
        if done is None:
            done = real_run(args, **kwargs)
            store.put(stored_key, done, args, kwargs)
        return done

    def heard_run(call, args, failed):
        try:
            done = call()
        except (OSError, subprocess.SubprocessError):
            silent.append(args)
            raise
        if failed(done.returncode):
            silent.append(args)
        return done

    def read_once(args, kwargs):
        text = store.file_commits(args, kwargs) if store is not None else None
        return subprocess.CompletedProcess(args, 0, text, "") if text is not None else stored_run(args, kwargs)

    def cached_run(args, *rest, **kwargs):
        reads = (isinstance(args, list) and not rest and
                 (args[:1] == ["git"] or args[:1] == ["bash"] and str(args[1]).endswith("check-secrets.sh")))
        if not reads:
            # npm audit спрашивает сеть: её отказ — любой ненулевой код.
            return heard_run(lambda: real_run(args, *rest, **kwargs), args, bool)
        key = (tuple(args), tuple(sorted(kwargs.items())))
        if key in runs:
            return runs[key]
        # Код git больше нуля — ответ («нет такого файла»), меньше — git убили, и спросить надо заново.
        done = heard_run(lambda: read_once(args, kwargs), args, lambda code: code < 0)
        if done.returncode >= 0:
            runs[key] = done
        return done

    def cached_load(stream, Loader=None):
        # Разобранное отдаём копией: вызвавший вправе менять своё дерево.
        if hasattr(stream, "read"):
            stream = stream.read()
        if stream not in texts:
            texts[stream] = yaml.load(stream, Loader=loader)
        return copy.deepcopy(texts[stream])

    # Общее для всех карточек помнят сами судьи, их области открывает гейт — те же, что
    # у суда всей истории: своя выборка областей здесь отстала бы от новой памяти гейта.
    scope = judge.память_прогона() if judge is not None else contextlib.nullcontext()
    subprocess.run, yaml.safe_load = cached_run, cached_load
    try:
        with scope:
            yield
    finally:
        subprocess.run, yaml.safe_load = system_run, real_load


def build(map_path, judge, now: datetime, store=None, memory=None) -> dict:
    """`store` — каталог хранилища ответов git или None (всё живым git).
    `memory` — board_memory.Memory: карточка с прежними входами берётся готовой."""
    if store is None:
        with run_caches(judge):
            return build_uncached(map_path, judge, now)
    store, repo = Path(store), Path(map_path).parent
    # Рядом, а не внутри: `prune` убирает из хранилища всё, чего сборка не спросила.
    shared = store.with_name(store.name + "-shared")
    fresh = memory is not None and memory.full

    @contextlib.contextmanager
    def opened(reread: bool):
        run = shared_passes.SharedPasses(shared, subprocess.run, reread).run
        paper_versions.use_store(shared, reread)
        answers = git_store.AnswerStore(store, run)
        try:
            with run_caches(judge, answers, run, memory.silent if memory is not None else None):
                yield answers
        finally:
            paper_versions.use_store(None)

    def card_inputs(answers):
        log_dir = Path(config.log_dir())
        return board_memory.CardInputs(judge, answers, repo, log_dir, skills(log_dir))

    before = inputs_fingerprint(repo)
    with opened(fresh) as answers:
        board = build_uncached(map_path, judge, now, shared, memory, memory and card_inputs(answers))
    if board.get("беда"):
        return board
    # Чистим только после целой сборки: остальные не знают, что спросит полная.
    if memory is None or fresh:
        answers.prune()
    if memory is not None and memory.judged:
        if inputs_fingerprint(repo) == before:
            memory.settle(None)
        else:
            with opened(False) as answers:
                memory.settle(card_inputs(answers).fingerprint)
    return board


def build_uncached(map_path, judge, now: datetime, shared=None, memory=None, inputs=None) -> dict:
    map_path = Path(map_path)
    columns = [column_name(s) for s in stages()]
    board = {"снято": now.isoformat(timespec="seconds"), "направление": config.активная_линия(),
             "архив": archived(map_path, shared), "колонки": columns, "задачи": [], "беда": None}
    import yaml
    try:
        data = yaml.safe_load(map_path.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError) as trouble:
        board["беда"] = f"карта не прочитана: {trouble}"
        return board
    if not isinstance(data, dict):
        board["беда"] = "карта не прочитана: верхний уровень — не словарь"
        return board
    log_dir = Path(config.log_dir())
    # Направление, над которым работаем; пусто — все. Отложенные направления
    # на доске не мешают — так же делит карту страница панели.
    line = board["направление"]
    own = {t.get("id") for l in data.get("lines") or [] if l.get("id") == line
           for t in l.get("tasks") or []}
    cards = [c for c in judge._все_карточки() if not line or c.get("id") in own]
    called = skills(log_dir)

    def snapshot(card: dict) -> dict:
        if memory is None:
            return snapshot_of(card, judge, map_path.parent, log_dir, called)
        silent = len(memory.silent)
        mark = inputs.fingerprint(card)
        known = memory.get(mark)
        if known is None:
            known = snapshot_of(card, judge, map_path.parent, log_dir, called)
            memory.put(mark if len(memory.silent) == silent else None, card, known)
        return known

    board["задачи"] = [snapshot(card) for card in cards]
    board["счёт"] = status_count(board["задачи"])
    return board


def write_atomic(target: Path, board: dict) -> None:
    # Каталог пишет и служба панели: временное имя — уникальное (O_EXCL, без
    # перехода по симлинку), права — по дескриптору, а не по пути.
    descriptor, temp = tempfile.mkstemp(dir=target.parent, prefix=".board.")
    try:
        os.fchmod(descriptor, 0o640)
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            json.dump(board, handle, ensure_ascii=False, indent=1)
        os.replace(temp, target)
    except BaseException:
        Path(temp).unlink(missing_ok=True)
        raise


def outside_inputs(log: Path) -> list:
    """Входы суда вне репозиториев, которые судятся временем правки и размером."""
    return [log / "skills.jsonl", log / "artifact-seals.jsonl", log / "пайплайн-обходы.jsonl",
            *(log / name for name in board_memory.APPROVAL_JOURNALS),
            Path(os.environ.get("HARNESS_DOSKA") or log / "доска.json"),
            log / "inbox", log / "inbox" / "обработано",
            Path(config.путь_harness_conf()), BOARD_DATA]


def repo_state(repo: Path) -> tuple:
    """(ответы git о состоянии репозитория, его незакоммиченные файлы)."""
    def git(*args: str) -> bytes:
        try:
            done = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, timeout=20)
        except (OSError, subprocess.TimeoutExpired):
            done = None
        # Не ответил — состояние неизвестно: два молчания подряд не «входы те же».
        return os.urandom(16).hex().encode() if done is None or done.returncode < 0 else done.stdout

    status = git("status", "--porcelain", "-z", "--untracked-files=all")
    dirty, tokens = [], iter(status.split(b"\0"))
    for token in tokens:
        if len(token) > 3:
            dirty.append(repo / os.fsdecode(token[3:]))
            if token[:1] in (b"R", b"C"):
                next(tokens, None)   # у переименования следом идёт прежнее имя
    return git("rev-parse", "HEAD") + status + git("for-each-ref", "--format=%(objectname)"), dirty


def inputs_fingerprint(repo: Path) -> str:
    """Отпечаток всего, из чего собирается снимок.

    Закоммиченное — HEAD (код, карта, бумаги) и ветки (бумагу безопасности печатают
    в ветке помощника), незакоммиченное — статус дерева и размер со временем каждого
    грязного файла; то же у репозитория продукта, где лежат бумаги его карточек. Вне
    дерева — журналы (`outside_inputs`), конфиги и двери (`board_memory.common_inputs`).
    Что отпечаток не видит, застынет не дольше суток: их кончает полная сборка.
    """
    product = (config.конфиг(config.путь_harness_conf()).get("PRODUCT_REPO") or "").strip()
    digest = hashlib.sha256(board_memory.common_inputs(config_files()).encode())
    dirty = []
    for root in dict.fromkeys([Path(repo), *([Path(product)] if product else [])]):
        state, changed = repo_state(root)
        digest.update(state)
        dirty += changed
    for path in dirty + outside_inputs(Path(config.log_dir())):
        try:
            info = path.stat()
            digest.update(f"{path}\t{info.st_mtime_ns}\t{info.st_size}\n".encode())
        except OSError:
            digest.update(f"{path}\tнет\n".encode())
    return digest.hexdigest()


def unchanged_board(target: Path, stamp: Path, fingerprint: str) -> dict | None:
    """Прежний снимок, если входы с его сборки не менялись; иначе None."""
    try:
        if stamp.read_text(encoding="utf-8") != fingerprint:
            return None
        board = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return board if isinstance(board, dict) else None


def take_lock():
    """Неблокирующий замок сборки: сборка идёт дольше шага крона, копии
    наслаивались. None — прошлая сборка ещё держит замок. Дескриптор
    ненаследуемый (PEP 446) и subprocess его не передаёт: git-потомок не удержит замок."""
    path = Path(config.log_dir()) / "locks" / "services" / "build-board.lock"
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = open(path, "a")
    try:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        handle.close()
        return None
    return handle


def config_files() -> list:
    """Конфиги, от которых зависит каждая карточка. Таблицы мутаций сюда не входят: их
    строки — вход только тех карточек, чьих файлов они касаются."""
    return [BOARD_DATA, HERE.parent / "harness" / "config" / "pipeline.yaml",
            load_script("check_security_paths", "check-security.py").checklist_path(),
            config.путь_install_conf(), *filter(None, [live_config.layer_path("pipeline")])]


def report_divergence(memory) -> None:
    """Полная сборка разошлась с памятью: доска уже новая, а событие говорит, что отпечаток
    карточки не видит какого-то входа судей. Сверять было не с чем — так и сказать."""
    if memory.full:
        compared = memory.compared()
        print(f"доска: сверено с памятью карточек {compared} из {len(memory.judged)}" if compared else
              "доска: сверка с памятью не состоялась — прошлых ответов тех же судей нет")
    wrong = memory.diverged()
    if wrong:
        events.emit("scripts/build-board.py", "board.diverged", "error", journal="build-board",
                    data={"задач": len(wrong), "первые": wrong[:20]})
        print(f"доска: память разошлась с полной сборкой, задач {len(wrong)}: {', '.join(wrong[:5])}")


def main() -> int:
    lock = take_lock()
    if lock is None:
        print("прошлая сборка идёт — пропуск")
        return 0
    board_memory.watch_code()
    judge = load_gate()
    now = datetime.now()
    target = Path(config.panel_state_dir()) / "board.json"
    # Метка пульса: молчащий снимок — устаревшая доска, и сторож меток обязан
    # назвать это владельцу, а не ждать, пока он сам заметит старое время.
    marks = Path(config.heartbeat_dir())
    marks.mkdir(parents=True, exist_ok=True)
    # Точка в начале — служебный файл, не метка: сверка сроков его не судит.
    stamp = marks / ".build-board.fingerprint"
    cache = Path(config.log_dir()) / "cache"
    remembered = cache / "build-board-cards.json"
    fingerprint = inputs_fingerprint(judge.КОРЕНЬ)
    previous = None if board_memory.full_due(remembered, now) else unchanged_board(target, stamp, fingerprint)
    if previous is not None:
        # «Снято» — когда снимок сверен с входами: по нему панель судит, жив ли демон.
        write_atomic(target, dict(previous, снято=now.isoformat(timespec="seconds")))
        (marks / "build-board").touch()
        print(f"доска: входы без изменений, задач {len(previous.get('задачи') or [])}, снято {now:%H:%M}")
        return 0
    memory = board_memory.Memory(remembered, config_files(), now)
    board = build(judge.КОРЕНЬ / "dev-map.yaml", judge, now, store=cache / "build-board-git", memory=memory)
    report_divergence(memory)
    write_atomic(target, board)
    if not board.get("беда"):
        memory.save()
    # Карточка с молчащим чтением судится заново на следующем шаге, хотя входы те же.
    stamp.write_text(fingerprint if memory.sure() else "", encoding="utf-8")
    (marks / "build-board").touch()
    print(f"доска: задач {len(board.get('задачи') or [])}, судили {len(memory.judged)}"
          f"{' (полная)' if memory.full else ''}, снято {now:%H:%M}"
          + (f" — беда: {board['беда']}" if board.get("беда") else ""))
    return 0


if __name__ == "__main__":
    sys.exit(main())
