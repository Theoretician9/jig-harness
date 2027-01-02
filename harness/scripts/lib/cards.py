#!/usr/bin/env python3
"""Границы карточки задачи в карте разработки — один разбор на всех писателей.

СЛУЧАЙ. Карту правят шесть механизмов, и границы блока карточки заново писал
каждый (ревизия архитектуры 12.09.2026). Класс дефекта чинится в ОДНОЙ копии:
12.09 архиватор перевёл отступ на класс `[ \\t]`, а приёмка осталась на `\\s`,
который включает перевод строки, — то есть могла закрыть соседнюю карточку.
Две аварии этого класса за четыре дня: 88 задач 09.09, 15 задач 12.09.

Почему текстом, а не через YAML. Карта правится ХИРУРГИЧЕСКИ: yaml.dump
переписал бы весь файл — порядок ключей, комментарии, форматирование, — и
дифф задачи стал бы диффом всей карты.

    python3 scripts/lib/cards.py --selftest
    python3 scripts/lib/cards.py --границы <id> <файл>   # для bash-писателей
    … | python3 scripts/lib/cards.py --записать-карту <карта>  # запись карты из bash, текст со stdin
    python3 scripts/lib/cards.py --статус <id> <статус> <карта>  # статус карточки под локом карты
"""
from __future__ import annotations

import contextlib
import datetime
import fcntl
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import yaml

# Отступ считается КЛАССОМ [ \\t], а не \\s: `\\s` включает перевод строки, и у
# карточки, перед которой стоит пустая строка, «отступ» выходил на единицу
# больше. Улика 12.09.2026: условие «следующий отступ ≤ моего» не сработало ни
# разу, и блок карточки поглотил ОДИННАДЦАТЬ соседних задач.
НАЧАЛО = re.compile(r"^([ \t]+)- id:\s*(\S+)\s*$", re.M)
# Строка, которая кончает список задач: что-то на отступе МЕНЬШЕ, чем у «- id:».
МЕНЬШИЙ_ОТСТУП = re.compile(r"^([ \t]*)\S", re.M)


def блоки(текст: str) -> list[tuple[str, str, int, int]]:
    """[(id, текст блока, начало, конец)] по всем задачам карты.

    Конец блока — следующая задача ТОГО ЖЕ уровня ЛИБО первая строка с меньшим
    отступом: конец списка задач, начало новой секции файла. «До конца файла»
    нельзя: блок последней задачи утаскивал всё, что стоит ниже, и карта
    оставалась валидным YAML — то есть пропажу не поймал бы никто.
    """
    итог = []
    совпадения = list(НАЧАЛО.finditer(текст))
    for i, совпало in enumerate(совпадения):
        отступ = len(совпало.group(1))
        начало = совпало.start()
        конец = len(текст)
        # Индексом, а не срезом: срез копировал бы остаток списка на каждую карточку.
        for j in range(i + 1, len(совпадения)):
            if len(совпадения[j].group(1)) <= отступ:
                конец = совпадения[j].start()
                break
        # Поиск кончается на границе следующей задачи: до конца списка он делал разбор
        # квадратичным, а разбор идёт под локом карты.
        for строка in МЕНЬШИЙ_ОТСТУП.finditer(текст, совпало.end(), конец):
            if len(строка.group(1)) < отступ:
                конец = min(конец, строка.start())
                break
        итог.append((совпало.group(2), текст[начало:конец], начало, конец))
    return итог


def блок(текст: str, ид: str) -> tuple[str, int, int] | None:
    """(текст блока, начало, конец) одной карточки либо None."""
    for найден, тело, начало, конец in блоки(текст):
        if найден == ид:
            return тело, начало, конец
    return None


def fold_checklists(text: str) -> str:
    """Карта, где у карточки один `checklist:`. Модель вписывает второй под заголовком, не
    заметив прежнего ниже по карточке; её пункты уходят в конец последнего из списков."""
    for _, block, start, end in reversed(блоки(text)):
        indent = re.match(r"[ \t]*", block)[0] + "  "
        parts = re.split(rf"(?m)^(?={indent}[^\s#-])", block)
        lists = [i for i, part in enumerate(parts) if re.match(r"\s*checklist:[ \t]*\n", part)]
        if len(lists) < 2:
            continue
        *extra, host = lists
        items = "".join(parts[i].split("\n", 1)[1].rstrip("\n") + "\n" for i in extra)
        body = parts[host].rstrip("\n") + "\n"
        parts[host] = body + items + parts[host][len(body):]
        text = text[:start] + "".join(part for i, part in enumerate(parts) if i not in extra) + text[end:]
    return text


def поле(блок_текста: str, имя: str) -> str | None:
    """Значение поля верхнего уровня карточки: строкой, без кавычек."""
    найдено = re.search(rf"^\s+{re.escape(имя)}:\s*(.*)$", блок_текста, re.M)
    if not найдено:
        return None
    значение = найдено.group(1).strip()
    if значение[:1] in "\"'" and значение[-1:] == значение[:1]:
        значение = значение[1:-1]
    return значение


# ── общий писатель карточек и состояние тревог ─────────────────────────────
# Карту пишут map-from-message.py и alert-task.py. Лок, вставка перед якорем и
# сверка «ни один id не пропал, прибавилось ровно новых» живут ЗДЕСЬ в одной
# копии: вторая копия сверки расходится молча (улика 09.09.2026: 88 задач).

CLOSED_STATUSES = ("done", "принято")
DEV_MAP_TRAILER = re.compile(r"^Dev-Map:(.*)$", re.M)


def dev_map_ids(text: str) -> list[str]:
    """id из строк сообщения коммита, что начинаются с «Dev-Map:»; порядок появления, без повторов.

    Единственный разбор трейлера: суд пайплайна, приёмка и доска обязаны видеть
    один и тот же набор задач, иначе коммит «чужой» для одного и «свой» для другого.
    """
    found = (task_id for line in DEV_MAP_TRAILER.findall(text)
             for task_id in re.split(r"[,\s]+", line) if task_id)
    return list(dict.fromkeys(found))
JOURNAL_NAME = "тревоги-сторожей.jsonl"
QUEUE_NAME = "тревоги-ждут.jsonl"
ALERT_SOURCE_PREFIX = "тревога:"
# События журнала, после которых ключ считается открытым / зелёным.
OPEN_EVENTS = ("заведена", "донесена", "повтор")
BIRTH_EVENTS = ("заведена", "донесена")
GREEN_EVENT = "зелёное"
# Статусы, в которых карточка тревоги работой модели не считается: test ждёт
# проверки, беклог — слово владельца «не трогать».
NOT_WEIGHTED_STATUSES = CLOSED_STATUSES + ("test", "беклог")


class LockBusy(Exception):
    """Лок карты не взят за отведённое время. Не отказ: намерение можно отложить."""


class MapRefused(SystemExit):
    """Сверка под локом не сошлась. SystemExit, чтобы прежние писатели не изменились."""


class MapInvalid(MapRefused):
    """Готовую карту отверг валидатор; текст — его строка с причиной, reasons — все строки причин."""
    reasons: tuple = ()


class MapChanged(MapRefused):
    """Карту сменили между чтением и заменой: сменивший лока не брал."""


def lock_path() -> Path:
    """Путь лока карты — из конфига, а не из аргумента вызывающего: забытый или
    чужой путь лока оставил бы запись без общего замка."""
    from config import из_файла, конфиг, путь_harness_conf
    settings = конфиг()
    subdir = (settings.get("SERVICE_LOCKS_SUBDIR") or os.environ.get("SERVICE_LOCKS_SUBDIR")
              or из_файла(путь_harness_conf()).get("SERVICE_LOCKS_SUBDIR") or "services")
    return Path(settings["LOG_DIR"]) / "locks" / subdir / "dev-map.lock"


@contextlib.contextmanager
def map_lock(path: Path, wait_sec: float | None = None):
    """Эксклюзивный flock. `wait_sec=None` — ждать без предела (как всегда);
    число — попытки LOCK_NB с шагом 0,2 с и LockBusy по истечении: лок карты
    держат демоны по полчаса, и сторожу, который ждёт молча, нельзя стоять."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a", encoding="utf-8") as handle:
        if wait_sec is None:
            fcntl.flock(handle, fcntl.LOCK_EX)
        else:
            deadline = time.monotonic() + wait_sec
            while True:
                try:
                    fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    if time.monotonic() >= deadline:
                        raise LockBusy(str(path))
                    time.sleep(0.2)
        yield


def parse_map(text: str) -> dict:
    """Разбор карты C-загрузчиком: карта ~2 МБ, а разборов под замком карты 5–6
    на запись; safe_load стоит ~13 с на разбор, CSafeLoader ~2,4 с."""
    return yaml.load(text, Loader=getattr(yaml, "CSafeLoader", yaml.SafeLoader)) or {}


def card_id(text: str) -> str:
    """id, который прочтёт каждый читатель карты: они ищут его до первого пробела. Пробел и прочие
    негодные знаки — дефис; буквы любые, точка и подчёркивание остаются."""
    return re.sub(r"[^\w.-]+", "-", text).strip("-")


def task_ids(data: dict) -> set:
    return {t.get("id") for line in data.get("lines") or [] for t in line.get("tasks") or []}


def insert_position(lines: list, line_id: str) -> int:
    """Номер строки, ПЕРЕД которой встаёт новая карточка: первая задача своей
    линии. Вставка перед якорем не трогает ни одной существующей строки —
    правка структурного файла регулярками съедала соседей (09.09.2026)."""
    in_line = False
    for number, line in enumerate(lines):
        if re.match(rf"^\s*-\s+id:\s*{re.escape(line_id)}\s*$", line):
            in_line = True
            continue
        if in_line and re.match(r"^\s{6}-\s+id:\s", line):
            return number
        if in_line and re.match(r"^\s{0,4}-\s+id:\s", line):
            break          # началась следующая линия, задач в нашей нет
    # MapRefused, а не голый SystemExit: писатель тревог ловит именно его и кладёт
    # намерение в очередь; на линии без задач (`tasks: []` или пустой хвост) иначе оно терялось.
    raise MapRefused(f"в карте не нашлось места для задачи линии «{line_id}»")


def insert_cards(text: str, line_id: str, cards: list) -> str:
    """Текст карты с карточками перед первой задачей линии. Сверка числом и id
    стоит здесь, одна на обоих писателей."""
    before = parse_map(text)
    before_ids = task_ids(before)
    lines = text.splitlines(keepends=True)
    at = insert_position(lines, line_id)
    lines[at:at] = ["".join(c) for c in cards]
    new_text = "".join(lines)
    after_ids = task_ids(parse_map(new_text))
    lost = before_ids - after_ids
    if lost:
        raise MapRefused(f"ОТКАЗ: правка потеряла задачи: {sorted(lost)}")
    if len(after_ids) != len(before_ids) + len(cards):
        raise MapRefused(f"ОТКАЗ: задач было {len(before_ids)}, стало "
                         f"{len(after_ids)}, добавляли {len(cards)}")
    return new_text


def write_map(path, content, expected: str | None = None) -> None:
    """Единственная дверь записи карты и её архива: временный файл рядом и замена.

    Читатели карты лок не берут, и запись на месте показывает им половину файла
    (ScannerError в live-map.log, 21.12.2026). Права и владелец остаются прежними,
    ссылка остаётся ссылкой. От гонки писателей дверь не спасает: лок карты берёт
    вызывающий. Прямую запись мимо неё не пускает scripts/check-map-writers.py.

    `expected` — текст, из которого собран `content`: смена правит карту инструментом Edit,
    а он лока не берёт. Сверка стоит вплотную к замене; карта другая — MapChanged."""
    target = os.path.realpath(path)
    data = content.encode("utf-8") if isinstance(content, str) else content
    if not data.strip():        # упавший источник (`git show … |`), а не пустая карта
        raise MapRefused(f"ОТКАЗ: текст пуст — {path} не тронут")
    was = os.stat(target) if os.path.exists(target) else None
    fd, temp = tempfile.mkstemp(dir=os.path.dirname(target), prefix=".dev-map-")
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            mine = os.fstat(handle.fileno())
            if was and (was.st_uid, was.st_gid) != (mine.st_uid, mine.st_gid):
                os.fchown(handle.fileno(), was.st_uid, was.st_gid)
            os.fchmod(handle.fileno(), was.st_mode & 0o7777 if was else 0o644)
        if expected is not None and Path(target).read_bytes() != expected.encode("utf-8"):
            raise MapChanged(f"ОТКАЗ: {path} сменилась после чтения")
        os.replace(temp, target)
    except BaseException:
        os.unlink(temp)
        raise


UPDATE_ATTEMPTS = 5


def update_map(path, build, gate=None) -> None:
    """Правка карты без потери чужой: `build(свежий текст)` → валидатор `gate` → замена,
    если карта за это время не сменилась; сменилась — всё заново от новой.

    Лок карты держит вызывающий, но смена его не берёт, а валидатор идёт до полминуты."""
    path = Path(path)
    for _ in range(UPDATE_ATTEMPTS):
        text = path.read_text(encoding="utf-8")
        new_text = build(text)
        if gate is not None:
            validate_map(new_text, gate)
        if new_text == text:
            return
        try:
            write_map(path, new_text, expected=text)
            return
        except MapChanged:
            continue
    raise MapChanged(f"ОТКАЗ: карта менялась при каждой из {UPDATE_ATTEMPTS} попыток записи — не тронута")


def set_status(text: str, card: str, status: str) -> str:
    """Карта с новым статусом одной карточки: меняется только строка `status:` её блока."""
    found = блок(text, card)
    if not found:
        raise MapRefused(f"ОТКАЗ: карточки «{card}» в карте нет")
    body, start, end = found
    new_body, count = re.subn(r"^([ \t]+status:[ \t]*)\S.*$", lambda m: m.group(1) + status,
                              body, count=1, flags=re.M)
    if not count:
        raise MapRefused(f"ОТКАЗ: у карточки «{card}» нет строки status")
    return text[:start] + new_body + text[end:]


def validate_map(text: str, gate) -> None:
    """Тот же валидатор, что у коммита (`pre-commit-gate.sh --devmap-only`): yaml берёт дубль
    ключа молча последним, а коммиты на таком встают все."""
    with tempfile.TemporaryDirectory(prefix="map-gate-") as tmp:
        candidate = Path(tmp) / "dev-map.yaml"
        candidate.write_text(text, encoding="utf-8")
        done = subprocess.run(["bash", str(gate), "--devmap-only", str(candidate)], capture_output=True, text=True)
    if done.returncode:
        lines = (done.stdout + done.stderr).strip().splitlines() or [f"код {done.returncode}"]
        reasons = tuple(line for line in lines if "✗" in line) or (lines[-1],)
        error = MapInvalid(reasons[0])
        error.reasons = reasons
        raise error


def write_cards_locked(map_path, line_id, cards, *, recheck=None, lock_wait_sec=None,
                       lock_file=None, committed=None) -> bool:
    """Пишет карточки в карту под общим локом. False — писать уже нечего.

    `recheck(текст карты)` зовётся ПОД локом: между проверкой снаружи и записью
    карточку мог завести другой зов. `cards` — список или функция от текста
    карты (id нельзя занять заранее, пока лок не взят). `committed()` зовётся
    под тем же локом после записи и ДО коммита: журнал исхода ложится до того, как лок
    возьмёт соседний зов, и переживает писателя, снятого по пределу посреди pre-commit
    (20.12: карточка на диске, строки рождения нет — тревогу не погасить никому). `lock_file` нужен только пробам, у боевых зовов путь
    берётся из конфига."""
    map_path = Path(map_path)
    with map_lock(Path(lock_file) if lock_file else lock_path(), lock_wait_sec):
        text = map_path.read_text(encoding="utf-8")
        if recheck is not None and not recheck(text):
            return False
        chosen = cards(text) if callable(cards) else cards
        write_map(map_path, insert_cards(text, line_id, chosen))
        if committed is not None:
            committed()
        commit_cards(map_path, line_id, chosen)
        return True


COMMIT_WRAPPER = Path(__file__).resolve().parent.parent / "git-commit-locked.sh"


def _git(repo: Path, *args: str, **kw) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, **kw)


# Карта и её архив коммитятся вместе: перенос в архив (archive-map.py --перенести)
# меняет оба файла, а гейт check-map-keeps-tasks.py отвергает карту, из которой
# id исчез, без архива того же коммита.
MAP_FILES = ("dev-map.yaml", "docs/dev-map-archive.yaml")


def dirty_map_files(repo: Path) -> list[str]:
    """Файлы карты, которые в рабочем дереве отличаются от HEAD или индекса."""
    out = _git(repo, "status", "--porcelain", "-z", "--", *MAP_FILES).stdout
    return [entry[3:] for entry in out.split("\0") if entry]


def commit_cards(map_path: Path, line_id: str, chosen: list) -> None:
    """Коммитит СВОИ карточки сразу, под локом карты: незакоммиченная карта в
    основном дереве останавливает очередь слияния для всех помощников (код 4).

    В коммит идёт карта HEAD плюс те же карточки, а не файл с диска: чужая
    незакоммиченная правка карты остаётся в дереве у своего автора. Личный индекс
    от HEAD, коммит обёрткой без путей; общий индекс лечит хук post-commit.
    Отказ коммита — не отказ записи: карточка уже на диске, её догонит
    devmap-selfheal, а причина уходит в stderr."""
    ids = [НАЧАЛО.search("".join(card)).group(2) for card in chosen]
    commit_from_head(map_path, lambda head, name: {name: insert_cards(head(name), line_id, chosen)},
                     ids, "запись")


def merge_queue_lock():
    """Замок очереди слияния без ожидания; None — занят. Коммит в master посреди пачки
    начинает её круг заново, а держим до конца коммита: иначе окно на время pre-commit."""
    from config import log_dir
    import queue_lock
    return queue_lock.try_take(log_dir())


def commit_from_head(map_path: Path, edit, ids: list, what: str) -> None:
    """Коммит писателя карты: `edit(head, имя карты)` строит {путь от корня: текст}
    из HEAD (`head(путь)` — текст файла в HEAD или None), а не из файлов на диске —
    чужие незакоммиченные правки остаются у автора. Личный индекс от HEAD, коммит
    обёрткой без путей. Карта вне git (стенд, копия) — коммита нет."""
    map_path = Path(map_path)
    folder = map_path.resolve().parent
    if _git(folder, "ls-files", "--error-unmatch", map_path.name).returncode:
        return                              # карта вне git: стенд, копия
    repo = Path(_git(folder, "rev-parse", "--show-toplevel").stdout.strip())
    name = map_path.resolve().relative_to(repo).as_posix()
    base = _git(repo, "rev-parse", "HEAD").stdout.strip()

    def head(path: str) -> str | None:
        done = _git(repo, "show", f"{base}:{path}")
        return done.stdout if done.returncode == 0 else None

    if head(name) is None:
        print(f"карта записана, коммит не собран: {name} нет в HEAD", file=sys.stderr)
        return
    with tempfile.TemporaryDirectory(prefix="map-commit-") as tmp:
        index = os.path.join(tmp, "index")
        # Лёгкий путь pre-commit: полный набор держал замки коммита и очереди 276–543 с (22.12).
        env = {**os.environ, "GIT_INDEX_FILE": index, "HARNESS_COMMIT_MAP_ONLY": "1"}
        # Ждём под замками карты и очереди: предел — их, а не длинный предел одиночного коммита.
        env.setdefault("HARNESS_COMMIT_LOCK_WAIT",
                       конфиг(путь_harness_conf()).get("COMMIT_LOCK_WAIT_SEC") or "300")
        try:
            files = edit(head, name)
        except MapRefused as error:
            print(f"карта записана, коммит не собран: {error}", file=sys.stderr)
            return
        _git(repo, "read-tree", base, env=env)
        for path, text in files.items():
            blob = _git(repo, "hash-object", "-w", "--stdin", f"--path={path}",
                        input=text).stdout.strip()
            _git(repo, "update-index", "--add", "--cacheinfo", f"100644,{blob},{path}", env=env)
        writer = os.path.basename(sys.argv[0]) or "писатель карты"
        message = (f"Карта: {', '.join(ids)} — {what} {writer}\n\n"
                   f"Писатель карты коммитит свою запись сам: грязная карта в основном\n"
                   f"дереве держит очередь слияния.\n\n"
                   + "".join(f"Dev-Map: {i}\n" for i in ids))
        queue = merge_queue_lock()
        if queue is None:
            print("карта записана, коммит отложен: пачка очереди слияния держит замок, "
                  "карту закоммитит очередь в начале круга", file=sys.stderr)
            return
        with queue:
            done = subprocess.run(["bash", str(COMMIT_WRAPPER), "--base", base, "-F", "-"],
                                  cwd=repo, env=env, input=message, capture_output=True, text=True)
    if done.returncode:
        tail = (done.stderr.strip().splitlines() or ["?"])[-1]
        print(f"карта записана, коммит не лёг (код {done.returncode}): {tail}", file=sys.stderr)


# ── ведение карты: умолчания по схеме и факт `when` из истории git ──────────
# Процесс scripts/devmap-keeper.py; контракт — docs/specs/2026-11-20-devmap-keeper.md.

WORK_STATUSES = ("wip", "test", "принято", "done")
TESTED_STATUSES = ("принято", "done")
CARD_STATUS_LINE = re.compile(r"^([+-])\s+status: (\S+)")
CARD_ID_LINE = re.compile(r"^([ +-])\s+- id: (\S+)")


def schema_defaults(schema: dict) -> dict:
    """{поле: умолчание} по ключу «умолчание» полей схемы; поля без него не входят."""
    return {name: spec["умолчание"] for name, spec in (schema.get("поля") or {}).items()
            if isinstance(spec, dict) and "умолчание" in spec}


def _flow(value) -> str:
    """Значение однострочным flow-YAML: словарь, null, true/false, число, строка в кавычках."""
    if isinstance(value, dict):
        return "{ " + ", ".join(f"{k}: {_flow(v)}" for k, v in value.items()) + " }"
    if value is None or isinstance(value, bool):
        return "null" if value is None else str(value).lower()
    return json.dumps(value, ensure_ascii=False)


def _field_indent(lines: list) -> str:
    first = next((i for i, s in enumerate(lines) if "- id:" in s), 0)
    # Пустая строка не несёт отступа: в живой карте есть карточки с пустыми строками между полями.
    after = next((s for s in lines[first + 1:] if s.strip()), "        x")
    return after[:len(after) - len(after.lstrip())]


def _insert_field(lines: list, indent: str, text: str) -> None:
    """Строка поля встаёт перед `checklist:` уровня полей, иначе в конец блока: после
    `status:` нельзя — соседняя строка правки статуса в ветке дала бы конфликт слияния."""
    at = next((i for i, s in enumerate(lines) if s.startswith(f"{indent}checklist:")), None)
    if at is None:
        at = len(lines)
        while at > 1 and not lines[at - 1].strip():
            at -= 1
    lines.insert(at, f"{indent}{text}\n")


def fill_defaults(block: str, defaults: dict) -> str:
    """Блок с дописанными НЕДОСТАЮЩИМИ полями; стоящее поле (даже `when: null`) не трогается."""
    lines = block.splitlines(keepends=True)
    indent = _field_indent(lines)
    for name, value in defaults.items():
        if not any(s.startswith(f"{indent}{name}:") for s in lines):
            _insert_field(lines, indent, f"{name}: {_flow(value)}")
    return "".join(lines)


def status_transitions(repo: Path, map_rel: str) -> dict:
    """{id: [(время коммита, старый статус|None, новый)]} по возрастанию времени.

    Коммит судится целиком: перенос карточки между линиями — удаление в одном куске
    и вставка в другом, статус тот же, перехода нет; уезд в архив (нового статуса нет)
    тоже не переход. --no-merges: коммиты веток видны и после слияния."""
    proc = subprocess.Popen(
        ["git", "-C", str(repo), "log", "--no-merges", "-p", "-U3", "--format=%x1e%at", "--", map_rel],
        stdout=subprocess.PIPE, text=True, encoding="utf-8", errors="replace")
    found: dict = {}
    when, changes = 0, {}

    def settle() -> None:
        for task_id, (old, new) in changes.items():
            if new is not None and old != new:
                found.setdefault(task_id, []).append((when, old, new))

    old_id = new_id = None
    for raw in proc.stdout:
        line = raw.rstrip("\n")
        if line.startswith("\x1e"):
            settle()
            when, changes = int(line[1:]), {}
        elif line.startswith("@@"):
            old_id = new_id = None
        elif (match := CARD_ID_LINE.match(line)):
            side, task_id = match.groups()
            old_id = task_id if side in " -" else old_id
            new_id = task_id if side in " +" else new_id
        elif (match := CARD_STATUS_LINE.match(line)):
            side, status = match.groups()
            task_id = old_id if side == "-" else new_id
            if task_id:
                pair = changes.setdefault(task_id, [None, None])
                slot = 0 if side == "-" else 1
                pair[slot] = pair[slot] or status
    settle()
    proc.wait()
    return {task_id: rows[::-1] for task_id, rows in found.items()}   # git log идёт от нового к старому


def when_fact(transitions: list) -> dict:
    """Даты жизни по переходам: started — первый вход в работу, done — последний вход в
    закрытое из незакрытого, tested — последний вход в принято/done. Дата локальная."""
    def date(at: int) -> str:
        return time.strftime("%Y-%m-%d", time.localtime(at))

    def entered(group: tuple, last: bool):
        hits = [at for at, old, new in transitions if new in group and old not in group]
        return date(hits[-1 if last else 0]) if hits else None

    return {"started": entered(WORK_STATUSES, False),
            "done": entered(("test",) + TESTED_STATUSES, True),
            "tested": entered(TESTED_STATUSES, True)}


def set_when(block: str, fact: dict) -> str:
    """Поле `when` одной строкой с фактом и `estimated: false`; без факта блок не меняется."""
    if not any(fact.values()):
        return block
    lines = block.splitlines(keepends=True)
    indent = _field_indent(lines)
    text = "when: " + _flow({**fact, "estimated": False})
    at = next((i for i, s in enumerate(lines) if s.startswith(f"{indent}when:")), None)
    if at is None:
        _insert_field(lines, indent, text)
        return "".join(lines)
    end = at + 1
    while end < len(lines) and lines[end].strip() and len(lines[end]) - len(lines[end].lstrip()) > len(indent):
        end += 1                                  # подполя блочного `when:`
    lines[at:end] = [f"{indent}{text}\n"]
    return "".join(lines)


def keep_map(text: str, transitions: dict, defaults: dict) -> tuple[str, list]:
    """(новый текст карты, id изменённых карточек): умолчания, затем факт `when`.
    Сверка как у insert_cards: id и их число прежние, вне {умолчания, when} ключи равны."""
    before = parse_map(text)
    live = task_ids(before)
    result, changed = text, []
    for task_id, block_text, start, end in reversed(блоки(text)):
        if task_id not in live:
            continue                              # блоки() отдаёт и линии
        new_block = set_when(fill_defaults(block_text, defaults), when_fact(transitions.get(task_id, [])))
        if new_block != block_text:
            result = result[:start] + new_block + result[end:]
            changed.append(task_id)
    after = parse_map(result)
    if task_ids(after) != live:
        raise MapRefused("ОТКАЗ: правка изменила состав задач карты")
    skip = set(defaults) | {"when"}
    old = {t["id"]: t for ln in before.get("lines") or [] for t in ln.get("tasks") or []}
    new = {t["id"]: t for ln in after.get("lines") or [] for t in ln.get("tasks") or []}
    for task_id in changed:
        if {k: v for k, v in old[task_id].items() if k not in skip} != \
                {k: v for k, v in new[task_id].items() if k not in skip}:
            raise MapRefused(f"ОТКАЗ: правка задела чужие поля карточки {task_id}")
    return result, sorted(changed)


def open_card_by_source(map_text: str, source: str) -> dict | None:
    return open_card_in(parse_map(map_text), source)


def open_card_in(data: dict, source: str) -> dict | None:
    """Открытая (не done/принято) карточка с этим источником либо None. Статус
    беклог — тоже открытая: решать за владельца, что с ней делать, нельзя."""
    for line in data.get("lines") or []:
        for task in line.get("tasks") or []:
            if task.get("источник") == source and task.get("status") not in CLOSED_STATUSES:
                return dict(task, _line=line.get("id"))
    return None


def parse_journal(lines) -> list:
    """Строки журнала тревог как словари; битая строка пропускается."""
    rows = []
    for line in lines:
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict):
            rows.append(row)
    return rows


def fold_journal(rows: list) -> dict:
    """{ключ: состояние} за ОДИН проход журнала.

    Состояние: judged — последнее судимое событие, has_card — есть ли у ключа
    карточка, birth — последнее рождение, repeats — повторов после него. «Повтор»
    пишется, только когда карточка открыта в карте: рождения журнал не помнит —
    им считается первый повтор с id (находка sample-29: такую тревогу не гасил никто).
    Разбор журнала на каждый ключ отдельно растёт как ключи × строки, а осмотр
    очереди зовёт это на каждом вызове."""
    folded: dict = {}
    for row in rows:
        key = row.get("ключ")
        if not key:
            continue
        item = folded.setdefault(key, {"judged": None, "has_card": False,
                                       "birth": None, "repeats": 0})
        event = row.get("событие")
        if event in OPEN_EVENTS or event == GREEN_EVENT:
            item["judged"] = event
        if event in BIRTH_EVENTS and row.get("id"):
            item["has_card"] = True
            item["birth"] = row
            item["repeats"] = 0
        elif event == "повтор":
            item["repeats"] += int(row.get("число") or 1)
            if item["birth"] is None and row.get("id"):
                item["has_card"], item["birth"] = True, row
    return folded


def state_of(item: dict | None) -> str:
    if not item or item["judged"] is None:
        return "нет"
    if item["judged"] == GREEN_EVENT:
        return "зелёное"
    return "открыта" if item["has_card"] else "нет"


def key_state(lines, key: str) -> str:
    """«открыта» | «зелёное» | «нет» — ОДИН судья для писателя, веса и приёмки."""
    rows = [r for r in parse_journal(lines) if r.get("ключ") == key]
    return state_of(fold_journal(rows).get(key))


COMPACT_AGE_SEC = 86400
# События, которые состояния ключа не меняют: их серия сливается, хоть они и чередуются.
STATELESS_EVENTS = ("потолок", "отложено")


def compact_rows(rows: list, now: float) -> list:
    """Подряд идущие повторы одного ключа старше суток сливаются в одну строку
    с полем «число». Порядок событий ключа и его состояние не меняются: сливается
    только серия повторов без рождений и зелёных между ними. «Потолок» и «отложено»
    состояния не меняют — у ключа по одной старой строке каждого (22.12 их было
    33 тыс. из 35, журнал — 7,8 МБ на каждый зов). Свежие строки остаются дословно —
    «200 зовов = 200 строк» верно за последние сутки."""
    out: list = []
    last_of: dict = {}
    for row in rows:
        event = row.get("событие")
        key = row.get("ключ") and (row["ключ"], event if event in STATELESS_EVENTS else "")
        old = epoch(row.get("ts")) < now - COMPACT_AGE_SEC
        prev = last_of.get(key)
        if (key and event in ("повтор", *STATELESS_EVENTS) and old and prev is not None
                and prev.get("событие") == event and prev.get("_old")):
            prev["число"] = int(prev.get("число") or 1) + int(row.get("число") or 1)
            prev["ts"] = row.get("ts")
            continue
        entry = dict(row, _old=old) if key else dict(row)
        out.append(entry)
        if key:
            last_of[key] = entry
    return [{k: v for k, v in r.items() if k != "_old"} for r in out]


def epoch(stamp) -> float:
    try:
        return datetime.datetime.fromisoformat(str(stamp)).timestamp()
    except ValueError:
        return 0.0


def alert_weights(journal_path: str, data: dict) -> dict:
    """{id: ключ} для ВСЕХ открытых тревог.

    Признак срочности ставит демон (журнал), а не смена (карта): поле в карте
    пишет тот, кому оно выгодно. Журнал и карта сверяются в обе стороны."""
    try:
        lines = Path(journal_path).read_text(encoding="utf-8").splitlines()
    except OSError:
        return {}
    tasks = {t.get("id"): t for line in data.get("lines") or [] for t in line.get("tasks") or []}
    # Вес бывает только у ключа с карточкой: прочие строки не разбираем — их на шторме десятки тысяч,
    # а осмотр очереди читает журнал на каждом шаге.
    carded = {str(t.get("источник")).removeprefix(ALERT_SOURCE_PREFIX) for t in tasks.values()
              if str(t.get("источник")).startswith(ALERT_SOURCE_PREFIX) and t.get("status") not in NOT_WEIGHTED_STATUSES}
    if not carded:
        return {}
    named = re.compile("|".join(map(re.escape, carded)))
    folded = fold_journal(parse_journal(line for line in lines if named.search(line)))
    found = {}
    for key, item in folded.items():
        if state_of(item) != "открыта":
            continue
        birth = item["birth"]
        task = tasks.get(birth["id"])
        if (task and task.get("источник") == ALERT_SOURCE_PREFIX + key
                and task.get("status") not in NOT_WEIGHTED_STATUSES):
            found[birth["id"]] = key
    return found


# ── перенесено из map-from-message.py ──────────────────────────────────────

from config import конфиг, путь_harness_conf  # noqa: E402
from neighbor import модуль  # noqa: E402


def транслит(слово: str) -> str:
    """Запасной перевод имени — ОБЩИМ прибором: вторая таблица дала бы два
    разных имени для одного слова ([[the-install-does-not-reproduce]])."""
    return модуль("transliterate").перевести(слово)


def идентификатор(приставка: str, заголовок: str, занятые: set,
                  имя_англ: str = "") -> str:
    """Ключ карточки. Имя от модели — английское; без неё транслит.

    Имена в карте всегда латиницей (слово владельца 11.09.2026), а транслит
    английским не считается — поэтому английское имя спрашивается у модели в
    том же вызове, что и задачи. Запасной путь нужен: модель молчит или
    уперлась в потолок, а исход обязан быть всегда, иначе гейт красен. Замер
    13.10.2026: 29 ключей в карте были кириллицей.
    """
    чистое = "-".join(re.findall(r"[a-z0-9]+", (имя_англ or "").lower()))[:60]
    if чистое:
        основа = чистое
    else:
        основа = "-".join(транслит(с) for с in
                          re.findall(r"[а-яёa-z0-9]+", заголовок.lower())[:5]) or "task"
    ид = f"{приставка}.{основа}"
    номер = 2
    while ид in занятые:
        ид = f"{приставка}.{основа}-{номер}"
        номер += 1
    return ид


# Значения, которые нельзя копировать в карту НИКОГДА: наши живые ключи.
#
# Владелец присылает их прямо в канал (29.09.2026 — ключ учёта), а карточка
# заводится дословной цитатой его сообщения. Карта едет в гит и в контекст
# каждой сессии, поэтому ключ вырезается ЗДЕСЬ, у источника, а не только
# гейтом секретов на коммите: между записью карты и коммитом памяти нет
# человека, который бы это заметил.
#
# Короткие значения не берём: имя бота и номер чата дали бы совпадение на
# ровном месте. Каталог ключей — из паспорта установки, как и у гейта.
МЕТКА_КЛЮЧА = "<ключ вырезан: лежит в каталоге ключей>"


def без_ключей(текст: str, каталог_ключей: str | None = None) -> str:
    """Вырезать из текста значения наших ключей. Не находим каталог — не
    молчим: пустой ответ и сообщение о причине сделали бы утечку тихой."""
    try:
        каталог = Path(каталог_ключей or конфиг().get("SECRETS_DIR") or "")
    except Exception:
        return текст
    if not каталог.is_dir():
        return текст
    for файл in sorted(каталог.iterdir()):
        if not файл.is_file():
            continue
        try:
            содержимое = файл.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        for строка in содержимое.splitlines():
            значение = строка.strip()
            if len(значение) >= 16 and значение in текст:
                текст = текст.replace(значение, МЕТКА_КЛЮЧА)
    return текст


def глубина_строкой(текст: str, сегодня: str) -> str:
    """Заготовка глубины для новой карточки — одной строкой YAML.

    Владелец 13.09.2026: «это должно быть не просто памятью, должен работать
    чёткий механизм». Правило «пересмотр сразу ставит задаче статус и глубину»
    держалось вниманием смены: замер того дня — 15 карточек из 21, заведённых
    отсюда, поля «глубина» не имели вовсе, и 12 из них уже дошли до статуса
    test. Поле дописывалось руками, когда краснел гейт.

    Судья один — pipeline.py: своя копия правил здесь стала бы четвёртой и
    разошлась бы с остальными молча.
    """
    import importlib.util
    спец = importlib.util.spec_from_file_location(
        "пайплайн", Path(__file__).resolve().parent.parent / "pipeline.py")
    модуль = importlib.util.module_from_spec(спец)
    спец.loader.exec_module(модуль)
    поля = модуль.глубина_для_карточки(текст, сегодня)
    внутри = ", ".join(f"{к}: {в}" for к, в in поля.items())
    return "{ " + внутри + " }"


def приставка_линии(линия: dict) -> str:
    """Приставка id берётся у соседей той же линии: в «hr.*» новая задача не
    имеет права называться «pr.*»."""
    for з in линия.get("tasks") or []:
        ид = str(з.get("id") or "")
        if "." in ид:
            return ид.split(".", 1)[0]
    return str(линия.get("id") or "task")[:2]


место_вставки = insert_position


def _selftest() -> int:
    from selftest_cases import Cases
    случаи = Cases()
    проба = случаи.check

    карта = (
        "tasks:\n"
        "  - id: первая\n"
        "    status: wip\n"
        "    summary: \"раз\"\n"
        "\n"                      # ПУСТАЯ СТРОКА — она и ломала прежний разбор
        "  - id: вторая\n"
        "    status: test\n"
        "lines:\n"
        "  - имя: линия\n")
    все = блоки(карта)
    проба("найдены обе карточки", ["первая", "вторая"], [и for и, _, _, _ in все])
    # БОЛЬНОЙ СЛУЧАЙ 12.09.2026: перед карточкой пустая строка, и блок соседа
    # утаскивал её вместе с собой.
    проба("первая карточка не глотает вторую", False, "вторая" in все[0][1])
    проба("последняя карточка не утаскивает соседнюю секцию", False,
          "lines:" in все[1][1])
    проба("блок по id", "вторая", блок(карта, "вторая")[0].split("\n")[0].split(": ")[1])
    проба("нет такой карточки — None", None, блок(карта, "нет-такой"))
    проба("поле читается без кавычек", "раз", поле(все[0][1], "summary"))
    проба("нет поля — None", None, поле(все[0][1], "провал_проверки"))
    проба("статус читается", "test", поле(все[1][1], "status"))

    # Инлайн-форма карточки (вся в одной строке) картой тоже используется:
    # её блок — ровно эта строка, и соседей она не трогает.
    плоская = ("tasks:\n"
               "  - { id: плоская, status: wip }\n"
               "  - id: следом\n"
               "    status: plan\n")
    проба("инлайн-карточка не мешает соседней", ["следом"],
          [и for и, _, _, _ in блоки(плоская)])

    print(f"SELFTEST: {'зелёный' if случаи.ok else 'КРАСНЫЙ'} ({случаи.paths} путей; "
          "больной первый — пустая строка перед карточкой)")
    return 0 if случаи.ok and _пробы_писателя() == 0 else 1


def _пробы_писателя() -> int:
    """Пробы общего писателя карты живут в test_cards_lib.py рядом со скриптами;
    самотест библиотеки обязан их исполнять, иначе они зелёные в никуда."""
    import subprocess
    проба = Path(__file__).resolve().parent.parent / "test_cards_lib.py"
    if not проба.is_file():
        print(f"ПРОБЫ ПИСАТЕЛЯ: нет {проба.name}")
        return 1
    # Проба сама зовёт этот самотест: метка гасит круг, где самотест снова
    # запустил бы пробу, а та самотест.
    окружение = dict(os.environ, CARDS_LIB_PROBE_NESTED="1")
    сделано = subprocess.run([sys.executable, str(проба)], capture_output=True,
                             text=True, env=окружение, timeout=600)
    print(сделано.stdout.rstrip().splitlines()[-1] if сделано.stdout.strip()
          else "ПРОБЫ ПИСАТЕЛЯ: пустой вывод")
    return сделано.returncode


def главная(argv: list[str]) -> int:
    if "--selftest" in argv:
        return _selftest()
    if "--границы" in argv:
        # Для писателей на оболочке: печатает номер первой и последней строки
        # блока (1-based, конец включительно) — им нужна построчная хирургия.
        ид, путь = argv[argv.index("--границы") + 1:argv.index("--границы") + 3]
        текст = open(путь, encoding="utf-8").read()
        найдено = блок(текст, ид)
        if not найдено:
            print(f"карточки «{ид}» в {путь} нет", file=sys.stderr)
            return 1
        тело, начало, конец = найдено
        первая = текст[:начало].count("\n") + 1
        последняя = первая + тело.rstrip("\n").count("\n")
        print(f"{первая} {последняя}")
        return 0
    if "--в-id" in argv:
        print(card_id(argv[argv.index("--в-id") + 1]))
        return 0
    if "--записать-карту" in argv:
        write_map(argv[argv.index("--записать-карту") + 1], sys.stdin.buffer.read())
        return 0
    if "--статус" in argv:
        # Лок — из конфига, сверка — валидатором коммита: смена правила статус
        # самодельным python и брала лок в корне проекта, мимо общего.
        ид, статус, путь = argv[argv.index("--статус") + 1:argv.index("--статус") + 4]
        with map_lock(lock_path()):
            update_map(путь, lambda текст: set_status(текст, ид, статус),
                       gate=Path(__file__).resolve().parent.parent / "pre-commit-gate.sh")
        print(f"{ид}: status {статус}")
        return 0
    print(__doc__)
    return 0


if __name__ == "__main__":
    sys.exit(главная(sys.argv[1:]))
