#!/usr/bin/env python3
"""Проба сборщика живой карты (`scripts/live-map.py`).

Откуда взято. Владелец 21.11.2026: «весь процесс работы визуализировать … где
видно как ходят данные, где какие события происходят, где какие нагрузки, кто
это делает, в какой иерархии … в онлайн режиме». Спека живой карты
§5.1–§5.6, критерии К-1…К-8; план — Task 1–3 (задача — трейлер Dev-Map коммита).
Снимок уходит в браузер владельца каждые 5 с: если
сборщик врёт о части, о ребре или о том, кто работает, владелец решает по
неправде, а ворота этого не видят.

Каждый случай строит СВОЙ стенд во временном каталоге: свои LOG_DIR,
HARNESS_LOG_DIR, STATE_DIR, PANEL_STATE_DIR, HEARTBEAT_DIR, свой harness.conf с
ключами LIVE_MAP_*, свой journals.yaml (HARNESS_JOURNALS; записи скопированы из
боевого реестра РАЗБОРОМ, не руками), свой mechanisms.yaml (HARNESS_USTROJSTVO),
свой dev-map.yaml (HARNESS_DEVMAP) и свой реестр частей (HARNESS_ARCHITECTURE).
Модуля `architecture` на master нет (он в ветке 19c5ba51), поэтому стенд кладёт
подставной `architecture.py` по контракту 19c5ba51 и ставит его каталог первым
в PYTHONPATH сборщика. Боевые журналы и боевой каталог панели не читаются и не
пишутся.

Дверь мутаций — LIVE_MAP_BIN: путь сборщика (умолчание — `live-map.py` рядом
с пробой). Таблица объектов и связей подаётся дверью LIVE_MAP_EDGES; без неё
сборщик берёт боевую `harness/config/live-map.yaml`. Реестр частей стенд кладёт,
чтобы судить: снимок круга 5 частей не несёт и при живом реестре. Образец формата снимка —
`scripts/fixtures/live-map/snapshot-v1.json`.

Прогон (только фоном и через пул тяжёлых прогонов):
    python3 scripts/test_live_map.py
Последняя строка: «ЖИВАЯ КАРТА: путей N, неудач M»; код 0 — все пути зелёные.
"""
import datetime as dt
import fcntl
import json
import os
import re
import resource
import shutil
import subprocess
import sys
import tempfile
import time
import zlib
from pathlib import Path

import yaml

HERE = Path(__file__).resolve().parent
# Проект: scripts/ рядом с harness/; пакет: harness/scripts/ рядом с harness/config.
if (HERE.parent / "harness" / "config").is_dir():
    CONFIG_DIR = HERE.parent / "harness" / "config"
    LIVE_DEVMAP = HERE.parent / "dev-map.yaml"
else:
    CONFIG_DIR = HERE.parent / "config"
    LIVE_DEVMAP = HERE.parent / "dev-map.yaml"
LIB_DIR = HERE / "lib"
COLLECTOR = Path(os.environ.get("LIVE_MAP_BIN") or HERE / "live-map.py")
FIXTURE = HERE / "fixtures" / "live-map" / "snapshot-v1.json"
LIVE_EDGES = CONFIG_DIR / "live-map.yaml"
LIVE_JOURNALS = CONFIG_DIR / "journals.yaml"
LIVE_MECHANISMS = CONFIG_DIR / "mechanisms.yaml"
LIVE_PHRASES = CONFIG_DIR / "live-map-phrases.yaml"
LOADER = getattr(yaml, "CSafeLoader", yaml.SafeLoader)

TMP = Path(tempfile.mkdtemp(prefix="test-live-map-"))
SNAPSHOT_LIMIT = 65536
TEXT_LIMIT = 200
EVENTS_LIMIT = 200
SECRET = "deadbeefcafebabe0123456789abcdef01234567"  # не-секрет: образец больного случая
REPORT_RE = re.compile(r"прочитано_байт=(\d+) событий=(\d+) журналов=(\d+) сборка_мс=(\d+)")
CPU_RE = re.compile(r"цп_мс=(\d+)")
STATE_NAME = "live-map-state"
# Процесс витрины → механизм: записи process-library.json стенда. build-board несёт
# «механизмы», probe-sender — только «файлы»; агенты (helpers, claude-session…)
# приписаны к части строкой боевой таблицы live-map.yaml, а не файлом.
STAND_PROCESSES = [
    {"id": "build-board", "файлы": ["scripts/build-board.py"], "механизмы": ["scripts/build-board.py"]},
    {"id": "probe-sender", "файлы": ["scripts/tg_send.sh"], "механизмы": None},
    {"id": "helpers", "файлы": [".claude/agents/harness-worker.md"], "механизмы": None},
    {"id": "claude-session-commands", "файлы": ["scripts/gates.sh"], "механизмы": None},
]

sys.path.insert(0, str(LIB_DIR))
import events  # noqa: E402

paths = failures = 0


def path_ok(text: str) -> None:
    global paths
    paths += 1
    print("ок  · " + text)


def path_bad(text: str) -> None:
    global paths, failures
    paths += 1
    failures += 1
    print("ПЛОХО · " + text)


def check(condition, good: str, bad: str) -> None:
    if condition:
        path_ok(good)
    else:
        path_bad(bad)


def section(title: str) -> None:
    print(f"── {title}")


def finish() -> None:
    shutil.rmtree(TMP, ignore_errors=True)
    print(f"ЖИВАЯ КАРТА: путей {paths}, неудач {failures}")
    sys.exit(1 if failures else 0)


def load_yaml(path: Path):
    with open(path, encoding="utf-8") as fh:
        return yaml.load(fh, Loader=LOADER)


def now_local() -> dt.datetime:
    return dt.datetime.now().astimezone()


def iso(moment: dt.datetime) -> str:
    return moment.isoformat()


def iso_z(moment: dt.datetime) -> str:
    # Журнал токенов пишет время в UTC с «Z», как боевой сборщик токенов.
    return moment.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def v1_row(src: str, event: str, outcome: str = "ok", at: dt.datetime | None = None,
           task: str = "-", data: dict | None = None) -> dict:
    return {"v": 1, "ts": iso(at or now_local()), "src": src, "event": event,
            "outcome": outcome, "task": task, "task_from": "arg", "session": "probe-session",
            "data": data or {}}


# ── реестр частей стенда: восемь частей и контракты 19c5ba51 плюс выход №21 ──
# Части и пары взяты из `git show 19c5ba51:harness/config/architecture.yaml`
# (разбор 22.11); №21 `channel → внешний:владелец` добавляет версия 1 (§5.4).
STAND_PARTS = [
    {"id": "channel", "имя": "Канал",
     "входы": [{"от": "*", "что": "весть владельцу"}, {"от": "map", "что": "список задач для отчёта"},
               {"от": "внешний:владелец", "что": "сообщения"}],
     "выходы": [{"кому": "map", "что": "разбор сообщения"}, {"кому": "release", "что": "согласие"},
                {"кому": "executors", "что": "толчок смене"},
                {"кому": "внешний:владелец", "что": "весть, отчёт, кнопки согласия"}],
     "элементы": [{"id": "channel.intake", "имя": "Приём"}, {"id": "channel.send", "имя": "Отправка"},
                  {"id": "channel.panel", "имя": "Страница управления"}]},
    {"id": "map", "имя": "Карта",
     "входы": [{"от": "channel", "что": "разбор сообщения"}, {"от": "network", "что": "находка"},
               {"от": "quality", "что": "тревога о красном"}, {"от": "executors", "что": "статус работы"}],
     "выходы": [{"кому": "pipeline", "что": "карточка с элементом и глубиной"},
                {"кому": "channel", "что": "задачи для отчёта"}],
     "элементы": [{"id": "map.cards", "имя": "Карточки"}, {"id": "map.board", "имя": "Экран"}]},
    {"id": "pipeline", "имя": "Пайплайн",
     "входы": [{"от": "map", "что": "карточка"}],
     "выходы": [{"кому": "executors", "что": "шаг с моделью шага"},
                {"кому": "quality", "что": "перечень обязательных проверок задачи"}],
     "элементы": [{"id": "pipeline.steps", "имя": "Шаги"}]},
    {"id": "quality", "имя": "Качество",
     "входы": [{"от": "executors", "что": "правка в дереве"}, {"от": "pipeline", "что": "перечень проверок"}],
     "выходы": [{"кому": "release", "что": "вердикт ворот"}, {"кому": "map", "что": "тревога о красном"},
                {"кому": "channel", "что": "числа для вести"}],
     "элементы": [{"id": "quality.gates", "имя": "Ворота"}]},
    {"id": "executors", "имя": "Исполнители",
     "входы": [{"от": "pipeline", "что": "шаг"}, {"от": "machine", "что": "ресурс"},
               {"от": "channel", "что": "толчок смене"}],
     "выходы": [{"кому": "quality", "что": "правка"}, {"кому": "map", "что": "статус работы"},
                {"кому": "channel", "что": "пульс смены"}],
     "элементы": [{"id": "executors.launch", "имя": "Запуск"}]},
    {"id": "release", "имя": "Выпуск",
     "входы": [{"от": "quality", "что": "вердикт ворот"}, {"от": "channel", "что": "согласие"}],
     "выходы": [{"кому": "network", "что": "версия"}, {"кому": "machine", "что": "команда обновления"}],
     "элементы": [{"id": "release.deploy", "имя": "Выкат"}]},
    {"id": "machine", "имя": "Машина",
     "входы": [{"от": "*", "что": "регистрация процесса"}, {"от": "release", "что": "команда обновления"}],
     "выходы": [{"кому": "*", "что": "процесс, ресурс, копия данных"},
                {"кому": "channel", "что": "весть о беде сервера"}],
     "элементы": [{"id": "machine.processes", "имя": "Процессы"}]},
    {"id": "network", "имя": "Сеть копий",
     "входы": [{"от": "release", "что": "версия"}, {"от": "внешний:копии", "что": "находки"}],
     "выходы": [{"кому": "map", "что": "находка"}, {"кому": "channel", "что": "весть о копии"},
                {"кому": "внешний:копии", "что": "версия"}],
     "элементы": [{"id": "network.copies", "имя": "Копии"}]},
]

# Подставной модуль по контракту 19c5ba51 (`registry_path`, `load`, `part_of`,
# `RegistryError`): настоящий лежит в ветке, а проба обязана жить на master.
FAKE_ARCHITECTURE = '''import os
import yaml
class RegistryError(Exception):
    pass
def registry_path():
    return os.environ.get("HARNESS_ARCHITECTURE") or "/нет/architecture.yaml"
def load(path=None):
    try:
        with open(path or registry_path(), encoding="utf-8") as fh:
            data = yaml.load(fh, Loader=getattr(yaml, "CSafeLoader", yaml.SafeLoader))
    except (OSError, yaml.YAMLError) as exc:
        raise RegistryError(str(exc)) from exc
    if not isinstance(data, dict):
        raise RegistryError("корень не словарь")
    return data
def part_of(element):
    return element.split(".", 1)[0]
'''

STAND_MECHANISMS = [
    {"файл": "scripts/tg_send.sh", "элемент": "channel.send"},
    {"файл": "scripts/tg-dispatcher.sh", "элемент": "channel.intake"},
    {"файл": "scripts/gates.sh", "элемент": "quality.gates"},
    {"файл": "scripts/hooks/agent_budget_guard.py", "элемент": "executors.launch"},
    {"файл": "scripts/hooks/agent_finish_log.py", "элемент": "executors.launch"},
    {"файл": "scripts/build-board.py", "элемент": "map.board"},
]


def live_journals() -> dict:
    return load_yaml(LIVE_JOURNALS)


def pick_journals(registry: dict) -> dict:
    """Записи стенда — из боевого реестра разбором: адаптер обязан быть тем же, что у читалки."""
    journals = registry.get("journals") or {}
    chosen = {name: dict(journals[name]) for name in ("tg_out", "gates", "inbox", "вызовы-агентов")
              if name in journals}
    sample = next((n for n, e in journals.items() if e.get("kind") == "sample"
                   and e.get("time_kind") not in (None, "none")), None)
    no_time = next((n for n, e in journals.items() if e.get("time_kind") in (None, "none")
                    and e.get("kind") != "sample"), None)
    for name in (sample, no_time):
        if name:
            chosen[name] = dict(journals[name])
    return chosen


def token_template(registry: dict) -> tuple[str, dict] | None:
    family = sorted(n for n in (registry.get("journals") or {}) if re.fullmatch(r"tokens-\d{4}-\d{2}", n))
    if not family:
        return None
    return family[-1], dict(registry["journals"][family[-1]])


def month_name(moment: dt.datetime) -> str:
    return moment.strftime("tokens-%Y-%m")


def previous_month_name(moment: dt.datetime) -> str:
    first = moment.replace(day=1)
    return month_name(first - dt.timedelta(days=1))


class Stand:
    """Свой каталог на один случай: счётчики одного случая не мешают другому."""

    def __init__(self, name: str, *, conf: dict | None = None):
        self.root = TMP / name
        self.log = self.root / "log"
        self.state = self.root / "state"
        self.panel = self.root / "panel-state"
        self.heartbeat = self.state / "heartbeat"
        self.own_state = self.log / STATE_NAME
        self.archdir = self.root / "archmod"
        for directory in (self.log, self.state, self.panel, self.heartbeat, self.archdir,
                          self.log / "heavy-slots"):
            directory.mkdir(parents=True, exist_ok=True)
        (self.archdir / "architecture.py").write_text(FAKE_ARCHITECTURE, encoding="utf-8")
        self.architecture = self.archdir / "architecture.yaml"
        self.write_yaml(self.architecture, {"версия": 1, "части": STAND_PARTS})
        self.mechanisms = self.root / "mechanisms.yaml"
        self.write_yaml(self.mechanisms, {"механизмы": STAND_MECHANISMS})
        self.process_library = self.root / "process-library.json"
        self.process_library.write_text(json.dumps({"версия": 1, "процессы": STAND_PROCESSES},
                                                   ensure_ascii=False), encoding="utf-8")
        self.devmap = self.root / "dev-map.yaml"
        self.write_yaml(self.devmap, {"version": 1, "lines": [{"id": "hr", "tasks": [
            {"id": "hr.probe-mapped", "status": "wip", "элемент": "map.cards", "title": "проба"}]}]})
        self.journals_path = self.root / "journals.yaml"
        registry = live_journals()
        self.journals = pick_journals(registry)
        self.disk_families = registry.get("disk_families") or []
        self.save_journals()
        for slot in range(1, 5):
            (self.log / "heavy-slots" / f"{slot}.lock").touch()
        self.conf = {"LIVE_MAP_PERIOD_S": "5", "LIVE_MAP_IDLE_S": "60", "LIVE_MAP_VIEWER_S": "120",
                     "LIVE_MAP_WINDOW_S": "60", "HEAVY_SLOTS": "4"}
        self.conf.update(conf or {})
        self.harness_conf = self.root / "harness.conf"
        self.harness_conf.write_text("".join(f'{k}="{v}"\n' for k, v in self.conf.items()),
                                     encoding="utf-8")
        self.install_conf = self.root / "install.conf"
        self.install_conf.write_text(
            f'LOG_DIR="{self.log}"\nSTATE_DIR="{self.state}"\nPANEL_STATE_DIR="{self.panel}"\n'
            f'HEARTBEAT_DIR="{self.heartbeat}"\nPROJECT_DIR="{self.root / "proj"}"\n', encoding="utf-8")
        self.with_module = True
        self.project = self.root / "proj"
        self.claude = self.root / "claude"
        self.transcripts = self.claude / re.sub(r"[^a-zA-Z0-9]", "-", str(self.project))
        self.transcripts.mkdir(parents=True)

    @staticmethod
    def write_yaml(path: Path, data) -> None:
        path.write_text(yaml.safe_dump(data, allow_unicode=True, sort_keys=False), encoding="utf-8")

    def save_journals(self) -> None:
        self.write_yaml(self.journals_path, {"disk_families": self.disk_families, "journals": self.journals})

    def journal_path(self, name: str) -> Path:
        return self.log / self.journals[name]["file"]

    def touch_all(self) -> None:
        for name in self.journals:
            self.journal_path(name).touch()

    def append(self, name: str, rows, raw: str = "") -> None:
        with open(self.journal_path(name), "a", encoding="utf-8") as fh:
            for row in rows:
                fh.write((row if isinstance(row, str) else json.dumps(row, ensure_ascii=False)) + "\n")
            fh.write(raw)
        if name == "вызовы-агентов":
            self.keep_logs(rows)

    def keep_logs(self, rows) -> None:
        """Журнал помощника, как его ведёт Claude: пишется с запуска, после конца замирает, с продолжением оживает."""
        for row in rows:
            call = (row.get("data") or {}).get("вызов")
            if row["event"] == "agent.finish":
                self.helper_log(call, quiet_s=time.time() - dt.datetime.fromisoformat(row["ts"]).timestamp())
            elif call and row["outcome"] == "ok":
                self.helper_log(call)

    def helper_log(self, call: str, quiet_s: float = 0, prompt: str = "", session: str = "probe-session", **meta) -> None:
        folder = self.transcripts / session / "subagents"
        folder.mkdir(parents=True, exist_ok=True)
        log = folder / f"agent-a{zlib.crc32(call.encode()):08x}.jsonl"    # вызов стенда бывает длиннее имени файла
        log.write_text(json.dumps({"type": "user", "timestamp": iso_z(now_local() - dt.timedelta(minutes=12)),
                                   "message": {"role": "user", "content": prompt}}, ensure_ascii=False) + "\n", encoding="utf-8")
        log.with_suffix(".meta.json").write_text(
            json.dumps({"toolUseId": call, **meta}, ensure_ascii=False), encoding="utf-8")
        os.utime(log, (time.time() - quiet_s,) * 2)

    def env(self, **extra) -> dict:
        env = dict(os.environ)
        env.update({
            "HARNESS_HOME": str(self.root), "HARNESS_CONF": str(self.harness_conf),
            "HARNESS_INSTALL_CONF": str(self.install_conf),
            "LOG_DIR": str(self.log), "HARNESS_LOG_DIR": str(self.log),
            "HARNESS_EVENTS_STATE": str(self.log / ".events"),
            "STATE_DIR": str(self.state), "PANEL_STATE_DIR": str(self.panel),
            "HEARTBEAT_DIR": str(self.heartbeat),
            "HARNESS_JOURNALS": str(self.journals_path), "HARNESS_ARCHITECTURE": str(self.architecture),
            "HARNESS_USTROJSTVO": str(self.mechanisms), "HARNESS_DEVMAP": str(self.devmap),
            "HARNESS_PROCESS_LIBRARY_JSON": str(self.process_library),
            "HARNESS_PROCESS_LIBRARY_LOCAL": str(self.root / "нет-слоя.json"),
            "HARNESS_PROCESS_MEASURE": str(self.root / "нет-замера.json"),
            "CLAUDE_PROJECTS_DIR": str(self.claude), "PROJECT_DIR": str(self.project),
            "PYTHONDONTWRITEBYTECODE": "1",
        })
        env.update(self.conf)
        env.pop("LIVE_MAP_EDGES", None)
        old = env.get("PYTHONPATH", "")
        env["PYTHONPATH"] = (str(self.archdir) + (":" + old if old else "")) if self.with_module else old
        env.update({k: str(v) for k, v in extra.items()})
        return env

    def run(self, *args, timeout: float = 60, **extra) -> subprocess.CompletedProcess:
        if not COLLECTOR.is_file():
            return subprocess.CompletedProcess([str(COLLECTOR)], 127, "",
                                               f"сборщика нет: {COLLECTOR}")
        try:
            return subprocess.run([sys.executable, str(COLLECTOR), *args], env=self.env(**extra),
                                  capture_output=True, text=True, timeout=timeout)
        except subprocess.TimeoutExpired:
            return subprocess.CompletedProcess([str(COLLECTOR)], 124, "", f"не уложился в {timeout} с")

    def state_file(self) -> Path:
        return self.own_state / "live-map.state.json"

    def saved_state(self) -> dict:
        try:
            return json.loads(self.state_file().read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}

    def snapshot_path(self) -> Path:
        return self.panel / "live-map.json"

    def snapshot(self) -> dict | None:
        try:
            return json.loads(self.snapshot_path().read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None


def why(proc: subprocess.CompletedProcess) -> str:
    tail = (proc.stderr or proc.stdout or "").strip().splitlines()[-1:] or [""]
    return f"код {proc.returncode}: {tail[0][:200]}"


def report_numbers(proc: subprocess.CompletedProcess) -> dict | None:
    found = REPORT_RE.search(proc.stdout or "")
    if not found:
        return None
    numbers = dict(zip(("bytes", "events", "journals", "build_ms"), map(int, found.groups())))
    cpu = CPU_RE.search(proc.stdout or "")
    numbers["cpu_ms"] = int(cpu.group(1)) if cpu else None
    return numbers


def all_strings(node):
    """Каждая строка снимка — и значения, и ключи: в браузер уходят обе."""
    if isinstance(node, dict):
        for key, value in node.items():
            yield str(key)
            yield from all_strings(value)
    elif isinstance(node, list):
        for value in node:
            yield from all_strings(value)
    elif isinstance(node, str):
        yield node


def table_rows() -> list[dict]:
    """Журналы связей боевой таблицы: их события бегут по стрелкам, и фраза у них обязана быть."""
    try:
        doc = load_yaml(LIVE_EDGES) or {}
    except OSError:
        return []
    return [j for link in doc.get("связи") or [] for j in link.get("журналы") or []]


def fixture_keys(snap: dict, key: str) -> None:
    """Ключи элементов списка снимка — как у образца §5.5: обе стороны волны судят по нему."""
    try:
        sample = (json.loads(FIXTURE.read_text(encoding="utf-8")).get(key) or [{}])[0]
    except (OSError, ValueError) as exc:
        path_bad(f"«{key}[]»: образец {FIXTURE} не прочитан ({type(exc).__name__})")
        return
    items = snap.get(key) or []
    bad = [item for item in items if set(item) != set(sample)]
    check(sample and items and not bad, f"ключи «{key}[]» — как у образца",
          f"«{key}[]»: элементов {len(items)}, ключи {sorted(set(bad[0])) if bad else '—'} "
          f"против образца {sorted(set(sample))}")


# ═════════════════════════ Task 1: ядро ═════════════════════════

def case_k1_shape() -> None:
    section("К-1(в): формат снимка по образцу §5.5")
    stand = Stand("k1-shape")
    stand.touch_all()
    proc = stand.run("--один-снимок")
    check(proc.returncode == 0, "один снимок: код 0", f"один снимок упал — {why(proc)}")
    raw = stand.snapshot_path().read_bytes() if stand.snapshot_path().exists() else b""
    snap = stand.snapshot()
    check(snap is not None, "снимок проходит json.load",
          f"снимка {stand.snapshot_path()} нет или он не JSON")
    snap = snap or {}
    check(snap.get("v") == 1, "v == 1", f"v = {snap.get('v')!r}, ждали 1")
    check("части" not in snap, "ключа «части» нет, хоть реестр частей на стенде есть",
          f"части {[p.get('id') for p in snap.get('части') or []]!r}: снимок несёт старую карту")
    check(0 < len(raw) <= SNAPSHOT_LIMIT, f"размер {len(raw)} ≤ {SNAPSHOT_LIMIT} байт",
          f"размер снимка {len(raw)} байт (пустой или больше {SNAPSHOT_LIMIT})")
    mode = stand.snapshot_path().stat().st_mode & 0o777 if raw else None
    check(mode == 0o640, "права снимка 0640", f"права снимка {oct(mode) if mode else '—'}, ждали 0o640")
    state = stand.state_file()
    check(state.is_file(), "файл состояния $LOG_DIR/live-map-state/live-map.state.json записан",
          f"нет файла состояния {state}")
    taken = snap.get("снято")
    try:
        aware = dt.datetime.fromisoformat(taken).tzinfo is not None
    except (TypeError, ValueError):
        aware = False
    check(aware, "«снято» — RFC 3339 со смещением", f"«снято» = {taken!r}: не время со смещением")
    leftovers = [p.name for p in stand.panel.iterdir() if p.name != "live-map.json"
                 and p.name.startswith("live-map") and p.name != "live-map.viewer"]
    check(raw and not leftovers, "временных файлов записи в каталоге панели не осталось",
          f"после записи остались {leftovers or 'нет снимка'}: запись не атомарна или её нет")

    ids = [o.get("id") for o in snap.get("объекты") or []]
    check(ids == R5_ORDER, "объекты — 9 боевой таблицы в её порядке", f"объекты {ids}, ждали {R5_ORDER}")
    links = [x.get("id") for x in snap.get("связи") or []]
    check(links == R5_LINK_IDS, "связи — 5 боевой таблицы в её порядке", f"связи {links}, ждали {R5_LINK_IDS}")
    numbers = {o.get("id"): o.get("за_час") for o in snap.get("объекты") or []}
    check(numbers and all(isinstance(v, int) for v in numbers.values()), "у каждого объекта «за_час» — целое",
          f"за_час объектов {numbers!r}")
    quiet = [o.get("id") for o in snap.get("объекты") or [] if o.get("id") in ("checks", "merge")
             and (o.get("за_час") != 0 or o.get("состояние") != "quiet")]
    check(numbers and not quiet, "пустые журналы: Проверки и Слияние — за_час 0, quiet",
          f"не тихие на пустых журналах: {quiet}")

    try:
        fixture = json.loads(FIXTURE.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        path_bad(f"образец {FIXTURE} не прочитан ({type(exc).__name__}) — формат не с чем сверить")
        return
    check(set(snap) == set(fixture), "ключи верхнего уровня — как у образца",
          f"ключи снимка расходятся с образцом: лишние {sorted(set(snap) - set(fixture))}, "
          f"недостающие {sorted(set(fixture) - set(snap))}")
    old = sorted(k for k in R5_OLD_KEYS if k in fixture)
    check(not old, "образец без ключей старой карты (части, рёбра, внешние, без_места)",
          f"в образце остались {old}")
    for key in ("объекты", "связи"):
        fixture_keys(snap, key)


def case_k2_place() -> None:
    section("К-2: событие — в свой объект и на свою связь")
    stand = Stand("k2")
    stand.touch_all()
    first = stand.run("--один-снимок")
    check(first.returncode == 0, "первый снимок на пустых журналах: код 0", f"первый снимок — {why(first)}")
    # Битые строки: читалка их пропускает, свой json.loads сборщика на них упадёт —
    # так проба отличает подачу строк в iter_journal_events от второго разбора.
    stand.append("tg_out", ["{не json", "[1, 2]", v1_row("scripts/tg_send.sh", "tg.sent")])
    stand.append("gates", [v1_row("scripts/gates.sh", "gate.verdict", outcome="refused")])
    stand.append("inbox", [v1_row("scripts/not-a-mechanism.sh", "probe.unplaced")])
    proc = stand.run("--один-снимок")
    check(proc.returncode == 0, "снимок по дописи: код 0", f"снимок по дописи — {why(proc)}")
    snap = stand.snapshot() or {}
    owner, checks = r5_object(snap, "owner"), r5_object(snap, "checks")
    check(owner.get("за_час") == 1, "owner.за_час == 1 (tg.sent)", f"owner.за_час = {owner.get('за_час')!r}, ждали 1")
    check(checks.get("за_час") == 1, "checks.за_час == 1 (gate.verdict)",
          f"checks.за_час = {checks.get('за_час')!r}, ждали 1")
    others = {o.get("id"): o.get("за_час") for o in snap.get("объекты") or []
              if o.get("id") in ("shift", "merge", "release")}
    check(others and all(n == 0 for n in others.values()), "Смена, Слияние, Выпуск — с нулём за час",
          f"события у чужих объектов: {others or 'объектов нет'}")
    check(checks.get("состояние") == "error", "красный вердикт — checks в состоянии error",
          f"checks.состояние {checks.get('состояние')!r}")
    last = owner.get("последнее") or {}
    check(last.get("ts") and last.get("фраза"), "owner.последнее — с ts и фразой", f"owner.последнее = {last!r}")
    by_src = {e.get("src"): e for e in snap.get("события") or []}
    tg_event = by_src.get("scripts/tg_send.sh") or {}
    check(tg_event.get("связь") == "word", "событие tg_out — на связи word", f"событие tg_out {tg_event!r}")
    check(tg_event.get("объект") == "owner", "событие tg_out — у объекта owner",
          f"событие tg_out: объект {tg_event.get('объект')!r}")
    gate_event = by_src.get("scripts/gates.sh") or {}
    check(gate_event.get("связь") == "change", "gate.verdict — на связи change",
          f"связь события gates {gate_event.get('связь')!r}")
    word = r5_link(snap, "word")
    check(word.get("за_час") == 1 and word.get("последнее"), "связь word: за час 1, последнее есть",
          f"связь word: {word!r}")
    unplaced_event = by_src.get("scripts/not-a-mechanism.sh") or {}
    check(unplaced_event.get("объект") is None and unplaced_event.get("связь") is None
          and "scripts/not-a-mechanism.sh" in by_src,
          "событие без строки таблицы — без объекта и связи", f"событие без строки таблицы: {unplaced_event!r}")
    check("без_места" not in snap, "ключа «без_места» нет: чужое событие лишь без объекта",
          f"без_места = {snap.get('без_места')!r}")
    fixture_keys(snap, "события")


def case_k3_cursor() -> None:
    section("К-3: курсор читает только допись")
    stand = Stand("k3-big")
    stand.touch_all()
    big = stand.journal_path("inbox")
    old = now_local() - dt.timedelta(hours=2)
    with open(big, "wb") as fh:
        fh.truncate(50 * 1024 * 1024)
    stand.append("inbox", [], raw="\n" + json.dumps(v1_row("scripts/tg-dispatcher.sh", "inbox.received",
                                                         at=old), ensure_ascii=False) + "\n")
    first = stand.run("--один-снимок", "--отчёт")
    numbers = report_numbers(first)
    check(first.returncode == 0 and numbers is not None, "первый проход по журналу 50 МБ с отчётом",
          f"первый проход — {why(first)}; строка отчёта {numbers!r}")
    check(numbers and numbers["bytes"] <= 256 * 1024,
          "первый проход читает хвост ≤ 256 КиБ, а не журнал целиком",
          f"первый проход прочитал {numbers and numbers['bytes']} байт")
    stand.append("inbox", [v1_row("scripts/tg-dispatcher.sh", "inbox.received")])
    proc = stand.run("--один-снимок", "--отчёт")
    numbers = report_numbers(proc)
    check(numbers is not None, "строка «--отчёт» разобрана",
          f"нет строки «прочитано_байт=… событий=… журналов=… сборка_мс=…»: {why(proc)}")
    numbers = numbers or {}
    check(numbers.get("bytes", 1 << 30) <= SNAPSHOT_LIMIT, f"допись: прочитано {numbers.get('bytes')} ≤ 65536 байт",
          f"допись: прочитано {numbers.get('bytes')} байт — курсор не держит смещение")
    check(numbers.get("events") == 1, "допись: событий 1", f"допись: событий {numbers.get('events')!r}")
    snap = stand.snapshot() or {}
    check(len(snap.get("события") or []) == 1 and r5_object(snap, "owner").get("за_час") == 1,
          "в снимке 1 событие окна, owner.за_час 1", f"в снимке событий {len(snap.get('события') or [])}, "
          f"owner.за_час {r5_object(snap, 'owner').get('за_час')!r}")

    section("К-3: недописанная строка ждёт своего «\\n»")
    half = json.dumps(v1_row("scripts/tg-dispatcher.sh", "inbox.received"), ensure_ascii=False)
    stand.append("inbox", [], raw=half)
    proc = stand.run("--один-снимок", "--отчёт")
    numbers = report_numbers(proc) or {}
    check(numbers.get("events") == 0, "строка без «\\n» не взята",
          f"строка без «\\n» взята: событий {numbers.get('events')!r}")
    stand.append("inbox", [], raw="\n")
    proc = stand.run("--один-снимок", "--отчёт")
    numbers = report_numbers(proc) or {}
    check(numbers.get("events") == 1, "дописанный «\\n» — строка взята один раз",
          f"после «\\n»: событий {numbers.get('events')!r}, ждали 1")

    section("К-3: подмена файла (новый ino) — строки нового не теряются")
    rot = Stand("k3-rotate")
    rot.touch_all()
    pad = "п" * 60
    rot.append("gates", [v1_row("scripts/gates.sh", "gate.verdict", at=old, data={"pad": pad})
                         for _ in range(3)])
    first = rot.run("--один-снимок")
    check(first.returncode == 0, "снимок до подмены: код 0", f"снимок до подмены — {why(first)}")
    size_before = rot.journal_path("gates").stat().st_size
    fresh = rot.root / "gates.new"
    with open(fresh, "w", encoding="utf-8") as fh:
        for index in range(5):
            row = v1_row("scripts/gates.sh", "gate.verdict", data={"pad": pad * 2, "n": index})
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
    os.replace(fresh, rot.journal_path("gates"))
    check(rot.journal_path("gates").stat().st_size > size_before,
          "новый файл длиннее старого смещения: судит именно смену ino",
          "условие стенда: новый файл короче старого — смена ino не отличена от усечения")
    proc = rot.run("--один-снимок")
    snap = rot.snapshot() or {}
    check(r5_object(snap, "checks").get("за_час") == 5, "после подмены — все 5 строк нового файла",
          f"после подмены checks.за_час = {r5_object(snap, 'checks').get('за_час')!r}, ждали 5 ({why(proc)})")

    section("К-3: журналы kind: sample и time_kind: none не читаются")
    skip = Stand("k3-skip")
    skipped = [n for n, e in skip.journals.items()
               if e.get("kind") == "sample" or e.get("time_kind") in (None, "none")]
    check(len(skipped) == 2, f"стенд несёт sample и none: {skipped}",
          f"в боевом реестре не нашлось журнала sample или none: {skipped}")
    skip.touch_all()
    for name in skipped:
        skip.append(name, [v1_row("scripts/tg_send.sh", "tg.sent")])
    readable = len(skip.journals) - len(skipped)
    proc = skip.run("--один-снимок", "--отчёт")
    numbers = report_numbers(proc) or {}
    check(readable > 0 and numbers.get("journals") == readable,
          f"журналов={readable}: sample и none не в счёте",
          f"журналов={numbers.get('journals')!r}, ждали {readable} ({why(proc)})")
    snap = skip.snapshot() or {}
    check(snap and not snap.get("события"),
          "строки журналов sample и none не попали в события",
          f"событий {len(snap.get('события') or [])} — прочитан журнал без времени")


# ═════════════════════════ Task 2: нагрузка, токены, исполнители ═════════════════════════

def case_k5_executors() -> None:
    section("К-5: иерархия исполнителей")
    stand = Stand("k5")
    stand.touch_all()
    now = now_local()
    launch = "scripts/hooks/agent_budget_guard.py"
    long_task = "hr.probe ключ " + SECRET + " " + "длинно " * 60

    def started(call, at, **data):
        return v1_row(launch, "agent.launch", at=at, task=data.pop("задача", "-"),
                      data={"вызов": call, "тип": "harness-worker", "модель": "sonnet", **data})

    stand.append("вызовы-агентов", [
        started("toolu_old", now - dt.timedelta(seconds=7300), задача="hr.old"),
        started("toolu_root", now - dt.timedelta(seconds=40), задача="hr.root"),
        started("toolu_mgr", now - dt.timedelta(seconds=35), задача="hr.probe-mapped"),
        started("toolu_worker", now - dt.timedelta(seconds=30), задача=long_task,
                родитель="toolu_mgr", управляющий="agent-mgr"),
        v1_row("scripts/hooks/agent_finish_log.py", "agent.finish", at=now - dt.timedelta(seconds=10),
               data={"вызов": "toolu_root"}),
    ])
    stand.helper_log("toolu_old", quiet_s=7300)
    proc = stand.run("--один-снимок")
    snap = stand.snapshot() or {}
    executors = {e.get("вызов"): e for e in snap.get("исполнители") or []}
    check(set(executors) == {"toolu_mgr", "toolu_worker"},
          "в исполнителях двое: управляющий и исполнитель",
          f"исполнители {sorted(executors, key=str)} ({why(proc)}), ждали toolu_mgr и toolu_worker")
    check(executors and "toolu_root" not in executors, "корень с agent.finish исключён",
          f"корень с agent.finish: исполнители {sorted(executors, key=str)}")
    check(executors and "toolu_old" not in executors, "помощник, чей журнал замолчал два часа назад, отсутствует",
          f"замолчавший помощник: исполнители {sorted(executors, key=str)}")
    worker = executors.get("toolu_worker") or {}
    check(worker.get("родитель") == "toolu_mgr", "у исполнителя родитель — управляющий",
          f"родитель исполнителя {worker.get('родитель')!r}")
    check(worker.get("управляющий") == "agent-mgr", "управляющий взят из data",
          f"управляющий исполнителя {worker.get('управляющий')!r}")
    manager = executors.get("toolu_mgr") or {}
    check(manager.get("название") == "проба" and "часть" not in manager,
          "название — title карточки dev-map.yaml, поля «часть» нет",
          f"управляющий: название {manager.get('название')!r}, часть {manager.get('часть', 'нет ключа')!r}")
    check(manager.get("тип") == "harness-worker" and manager.get("модель") == "sonnet",
          "тип и модель взяты из запуска", f"управляющий {manager!r}")
    text = json.dumps(snap, ensure_ascii=False)
    mask = getattr(events, "mask_secrets", None) or getattr(events, "_mask_secrets")
    check(SECRET not in mask(long_task), "условие стенда: образец ключа маскируется",
          "условие стенда: events не маскирует образец ключа — проба ничего не судит")
    check(snap and SECRET not in text, "ключ из имени задачи замаскирован в снимке",
          "ключ из имени задачи лёг в снимок, который уходит в браузер")
    check(worker and len(worker.get("задача") or "") <= TEXT_LIMIT,
          f"имя задачи обрезано до {TEXT_LIMIT}",
          f"имя задачи длиной {len(worker.get('задача') or '')} — не обрезано")
    fixture_keys(snap, "исполнители")


def write_tokens(stand: Stand, name: str, last: dt.datetime) -> tuple[int, dt.datetime]:
    """Строки раз в 7 мин за 84 мин: 60 мин не ложатся на границу ни одной строки."""
    rows, total = [], 0
    for step in range(12, -1, -1):
        moment = last - dt.timedelta(minutes=7 * step)
        row = {"ts": iso_z(moment), "session": "probe", "model": "probe",
               "in": 10 + step, "out": 100 * (step + 1), "cache_w": 1000 + step, "cache_r": 99999}
        rows.append(row)
        if 7 * step < 60:
            total += row["in"] + row["out"] + row["cache_w"]
    path = stand.log / f"{name}.jsonl"
    path.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    return total, last


def tokens_source(snap: dict, name_prefix: str = "tokens") -> list[dict]:
    return [s for s in snap.get("источники") or [] if str(s.get("имя", "")).startswith(name_prefix)]


def case_k8_tokens() -> None:
    section("К-8: токены за час")
    template = token_template(live_journals())
    check(template is not None, f"образец записи токенов из боевого реестра: {template and template[0]}",
          "в боевом journals.yaml нет записи tokens-ГГГГ-ММ — стенд не построить")
    if template is None:
        return
    now = now_local()
    current, previous = month_name(now), previous_month_name(now)

    stand = Stand("k8-month")
    stand.journals[current] = dict(template[1], file=f"{current}.jsonl")
    stand.save_journals()
    stand.touch_all()
    expected, last = write_tokens(stand, current, now - dt.timedelta(minutes=2))
    proc = stand.run("--один-снимок")
    tokens = (stand.snapshot() or {}).get("токены") or {}
    check(tokens.get("за_час") == expected, f"за_час = {expected}: in+out+cache_w за 60 мин до последней",
          f"за_час = {tokens.get('за_час')!r}, ждали {expected} ({why(proc)})")
    try:
        until = dt.datetime.fromisoformat(str(tokens.get("до")).replace("Z", "+00:00"))
        close = abs((until - last).total_seconds()) < 1
    except ValueError:
        close = False
    check(close, "«до» — время последней строки", f"«до» = {tokens.get('до')!r}, ждали {iso(last)}")
    try:
        local = dt.datetime.fromisoformat(str(tokens.get("до"))).utcoffset() == now.utcoffset()
    except ValueError:
        local = False
    check(local, "«до» — местное время, как «снято»",
          f"«до» = {tokens.get('до')!r}: смещение не местное ({now.utcoffset()})")
    check(tokens.get("источник") == current, f"источник — {current}",
          f"источник токенов {tokens.get('источник')!r}, ждали {current}")

    stand = Stand("k8-pattern")
    stand.journals[previous] = dict(template[1], file=f"{previous}.jsonl")
    stand.save_journals()
    stand.touch_all()
    expected, _ = write_tokens(stand, current, now - dt.timedelta(minutes=2))
    proc = stand.run("--один-снимок")
    snap = stand.snapshot() or {}
    check(((snap.get("токены") or {}).get("за_час")) == expected,
          "записи месяца нет, файл есть — сумма по образцу прошлого месяца",
          f"по образцу: за_час = {(snap.get('токены') or {}).get('за_час')!r}, ждали {expected} ({why(proc)})")
    rows = [s for s in tokens_source(snap) if s.get("имя") == current]
    check(rows and f"по образцу {previous}" in str(rows[0].get("беда")),
          f"в источниках {current} с бедой «по образцу {previous}»",
          f"источники токенов {tokens_source(snap)}")

    stand = Stand("k8-none")
    stand.journals[previous] = dict(template[1], file=f"{previous}.jsonl")
    stand.save_journals()
    stand.touch_all()
    proc = stand.run("--один-снимок")
    snap = stand.snapshot()
    check(snap is not None and snap.get("токены") is None, "ни записи, ни файла — токены: null",
          f"без источника токены = {(snap or {}).get('токены')!r} ({why(proc)})")
    check(any(s.get("беда") for s in tokens_source(snap or {})), "в источниках беда токенов",
          f"беды токенов в источниках нет: {(snap or {}).get('источники')!r}")

    stand = Stand("k8-empty")
    stand.journals[current] = dict(template[1], file=f"{current}.jsonl")
    stand.save_journals()
    stand.touch_all()
    proc = stand.run("--один-снимок")
    snap = stand.snapshot()
    rows = [s for s in tokens_source(snap or {}) if s.get("имя") == current and s.get("беда")]
    check(snap is not None and snap.get("токены") is None and rows,
          "файл месяца пуст — токены: null и беда в источниках",
          f"пустой файл месяца: токены {(snap or {}).get('токены')!r}, источники {tokens_source(snap or {})} ({why(proc)})")


def case_k1_size() -> None:
    section("К-1(в): 1 000 событий в окне — снимок ≤ 64 КиБ")
    stand = Stand("k1-size")
    stand.touch_all()
    first = stand.run("--один-снимок")
    check(first.returncode == 0, "первый снимок: код 0", f"первый снимок — {why(first)}")
    start = now_local() - dt.timedelta(seconds=50)
    # Слова через пробел: сплошной прогон знаков маска секретов приняла бы за ключ.
    # Метка строки — в задаче: событие tg.sent, чтобы все 1000 легли в счёт Владельца.
    rows = [v1_row("scripts/tg_send.sh", "tg.sent", task=f"e{index:04d} " + "событие пробы " * 13,
                   at=start + dt.timedelta(milliseconds=45 * index)) for index in range(1000)]
    stand.append("tg_out", rows)
    proc = stand.run("--один-снимок")
    size = stand.snapshot_path().stat().st_size if stand.snapshot_path().exists() else 0
    snap = stand.snapshot() or {}
    kept = [str(e.get("задача", ""))[:5] for e in snap.get("события") or []]
    check(0 < size <= SNAPSHOT_LIMIT, f"размер {size} ≤ {SNAPSHOT_LIMIT}",
          f"размер снимка {size} байт ({why(proc)})")
    check(0 < len(kept) <= EVENTS_LIMIT, f"события урезаны: {len(kept)} из 1000",
          f"событий в снимке {len(kept)}")
    newest = {f"e{index:04d}" for index in range(1000 - len(kept), 1000)}
    check(kept and set(kept) == newest, "срезаны самые старые", "в снимке остались не самые новые события")
    check(r5_object(snap, "owner").get("за_час") == 1000, "счёт объекта — все 1000 событий окна",
          f"owner.за_час = {r5_object(snap, 'owner').get('за_час')!r}, ждали 1000")
    long_names = [e for e in snap.get("события") or [] if len(str(e.get("задача", ""))) > TEXT_LIMIT]
    check(snap and not long_names, f"строки событий ≤ {TEXT_LIMIT} знаков", "строка события длиннее 200")


def case_slots() -> None:
    section("Места тяжёлых прогонов и нагрузка машины")
    stand = Stand("slots")
    stand.touch_all()
    holder = subprocess.Popen(
        [sys.executable, "-c", "import fcntl,sys,time\nf=open(sys.argv[1],'a')\n"
         "fcntl.flock(f,fcntl.LOCK_EX)\nprint('держу',flush=True)\ntime.sleep(120)",
         str(stand.log / "heavy-slots" / "1.lock")], stdout=subprocess.PIPE, text=True)
    try:
        holder.stdout.readline()
        proc = stand.run("--один-снимок")
    finally:
        holder.kill()
        holder.wait()
    machine = (stand.snapshot() or {}).get("машина") or {}
    check(machine.get("места") == {"занято": 1, "всего": 4}, "места: занято 1 из 4",
          f"места {machine.get('места')!r} ({why(proc)}), ждали занято 1 всего 4")
    check(machine.get("ядер") == os.cpu_count() and isinstance(machine.get("load1"), (int, float)),
          "ядер и load1 сняты", f"машина {machine!r}")
    free = []
    for slot in range(2, 5):
        with open(stand.log / "heavy-slots" / f"{slot}.lock", "a") as fh:
            try:
                fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
                free.append(slot)
            except OSError:
                pass
    check(machine and free == [2, 3, 4], "сборщик не держит места после снимка",
          f"после снимка свободны {free}, машина {machine!r}")


# ═════════════════════════ Task 3: ритм, будильник, запуск ═════════════════════════

def case_k1_start() -> None:
    section("К-1(б): холодный старт на боевых реестрах ≤ 3,0 с ЦП")
    if not (LIVE_MECHANISMS.is_file() and LIVE_DEVMAP.is_file()):
        path_bad(f"нет копий для стенда: {LIVE_MECHANISMS} или {LIVE_DEVMAP}")
        return
    stand = Stand("k1-start")
    # Боевые реестры одной копией: порог судит настоящий холодный старт. Удвоение
    # было запасом на рост, пока реестры были малы; к 15.12 они сами выросли
    # вдвое (1,16 и 1,84 МБ), и удвоенные стоили 4,1–4,3 с ЦП при чистом коде.
    # Одна копия — 2,2–2,3 с, yaml.SafeLoader вместо CSafeLoader — 10–13 с:
    # мутация К-1(б) красная с запасом. Рост реестров за 3,0 с — уже живая беда.
    for source, target in ((LIVE_MECHANISMS, stand.mechanisms), (LIVE_DEVMAP, stand.devmap)):
        target.write_text(source.read_text(encoding="utf-8"), encoding="utf-8")
    stand.touch_all()
    state = stand.state_file()
    for title, keep_state in (("без файла состояния", False), ("с файлом состояния", True)):
        # Судится время ЦП подпроцесса (user+sys), стена только печатается: при
        # load 30 на 8 ядрах стена черновика 22.11 была 3,4–7,7 с при чистом коде,
        # и проба краснела от соседей. yaml.safe_load вместо CSafeLoader стоит
        # ~3 с ЦП на реестрах 870 и 919 КБ (§5.3) — это видно и под нагрузкой.
        # Живая стена К-1(б) меряется в Task 8 (`/usr/bin/time`).
        if not keep_state:
            state.unlink(missing_ok=True)
        before = resource.getrusage(resource.RUSAGE_CHILDREN)
        started = time.perf_counter()
        proc = stand.run("--один-снимок")
        wall = time.perf_counter() - started
        after = resource.getrusage(resource.RUSAGE_CHILDREN)
        cpu = (after.ru_utime - before.ru_utime) + (after.ru_stime - before.ru_stime)
        check(proc.returncode == 0 and cpu <= 3.0, f"{title}: ЦП {cpu:.2f} с ≤ 3,0 с (стена {wall:.2f} с)",
              f"{title}: ЦП {cpu:.2f} с > 3,0 с или сбой (стена {wall:.2f} с; {why(proc)})")
    check(state.is_file(), "файл состояния после запусков есть", f"после запусков нет {state}")


def wait_snapshots(stand: Stand, deadline: float, count: int, seen: list) -> None:
    """Новый снимок — новый ino файла: запись атомарна, rename меняет ino каждый раз."""
    path = stand.snapshot_path()
    last_ino = seen[-1][1] if seen else None
    target = len(seen) + count
    while time.perf_counter() < deadline and len(seen) < target:
        try:
            ino = path.stat().st_ino
        except OSError:
            ino = None
        if ino is not None and ino != last_ino:
            last_ino = ino
            seen.append((time.perf_counter(), ino, stand.snapshot() or {}))
        time.sleep(0.05)


def case_k7_rhythm() -> None:
    section("К-7: ритм простоя, будильник зрителя, частый ритм")
    life = 20
    stand = Stand("k7", conf={"LIVE_MAP_IDLE_S": "4", "LIVE_MAP_PERIOD_S": "1"})
    stand.touch_all()
    if not COLLECTOR.is_file():
        path_bad(f"сборщика нет: {COLLECTOR} — ритм не судим")
        return
    daemon = subprocess.Popen([sys.executable, str(COLLECTOR)], env=stand.env(LIVE_MAP_DEADLINE_S=life),
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    seen: list = []
    try:
        wait_snapshots(stand, time.perf_counter() + 14, 3, seen)
        idle = seen[:3]
        steps = [round(b[0] - a[0], 2) for a, b in zip(idle, idle[1:])]
        check(len(idle) == 3 and all(3.0 <= s <= 5.0 for s in steps)
              and all(s[2].get("период_с") == 4 for s in idle),
              f"без зрителя: шаг {steps} с ≈ 4±1, период_с 4",
              f"без зрителя: снимков {len(idle)}, шаги {steps}, период_с "
              f"{[s[2].get('период_с') for s in idle]}")
        time.sleep(0.3)
        touched = time.perf_counter()
        (stand.panel / "live-map.viewer").touch()
        wait_snapshots(stand, touched + 1.5, 1, seen)
        woke = len(seen) > len(idle)
        check(woke, f"будильник: снимок через {seen[-1][0] - touched:.2f} с после отметки зрителя"
              if woke else "", "будильник: за 1,5 с после отметки зрителя нового снимка нет")
        if woke:
            # Снимок будильника — не шаг частого ритма: под нагрузкой первый шаг после
            # него дольше (2,44 с при load 10–14). Судятся три шага между следующими.
            # Верх шага — середина между частым (1 с) и простоем (4 с): при load 10–12 на
            # 8 ядрах шаг частого ритма доходит до 2 с, а ритм простоя — всё равно ≥ 3 с.
            fast_from = len(seen)
            wait_snapshots(stand, time.perf_counter() + 9, 4, seen)
            fast = seen[fast_from:]
            steps = [round(b[0] - a[0], 2) for a, b in zip(fast, fast[1:])]
            check(len(fast) == 4 and all(0.5 <= s <= 2.5 for s in steps)
                  and all(s[2].get("период_с") == 1 for s in fast),
                  f"при зрителе: после снимка будильника три шага {steps} — от 0,5 до 2,5 с, период_с 1",
                  f"при зрителе: снимков после будильника {len(fast)}, шаги {steps}, период_с "
                  f"{[s[2].get('период_с') for s in fast]}")
        else:
            path_bad("частый ритм не судим: будильник не сработал")
        try:
            rc = daemon.wait(timeout=life + 5)
        except subprocess.TimeoutExpired:
            rc = None
        check(rc == 0, f"демон вышел сам к пределу {life} с, код 0",
              f"демон к пределу {life} + 5 с: код {rc!r}")
        check((stand.heartbeat / "live-map").exists(), "метка свежести live-map поставлена",
              f"нет метки свежести {stand.heartbeat / 'live-map'}")
    finally:
        if daemon.poll() is None:
            daemon.kill()
        daemon.wait()


def case_single_instance() -> None:
    section("Второй запуск при живом первом — выход 0 без снимка")
    stand = Stand("lock", conf={"LIVE_MAP_IDLE_S": "30", "LIVE_MAP_PERIOD_S": "30"})
    stand.touch_all()
    if not COLLECTOR.is_file():
        path_bad(f"сборщика нет: {COLLECTOR} — замок не судим")
        return
    first = subprocess.Popen([sys.executable, str(COLLECTOR)], env=stand.env(LIVE_MAP_DEADLINE_S=25),
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        seen: list = []
        wait_snapshots(stand, time.perf_counter() + 10, 1, seen)
        check(seen, "первый демон снял снимок", "первый демон за 10 с снимка не снял")
        before = stand.snapshot_path().stat().st_ino if seen else None
        second = subprocess.Popen([sys.executable, str(COLLECTOR)], env=stand.env(LIVE_MAP_DEADLINE_S=25),
                                  stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            rc = second.wait(timeout=8)
        except subprocess.TimeoutExpired:
            second.kill()
            second.wait()
            rc = None
        check(rc == 0, "второй запуск вышел сразу с кодом 0",
              f"второй запуск: код {rc!r} (None — жил дольше 8 с: замок не взят)")
        after = stand.snapshot_path().stat().st_ino if stand.snapshot_path().exists() else None
        check(before is not None and before == after, "второй запуск снимка не писал",
              "снимок переписан при живом первом демоне")
    finally:
        first.kill()
        first.wait()


def write_big_tokens(stand: Stand, name: str, last: dt.datetime, size: int) -> tuple[int, int]:
    """Журнал токенов ~size байт: давние строки, затем час строк до last. Час
    (3000 строк по ~330 Б) шире блока 256 КиБ: стыков блоков в нём не меньше трёх,
    и строка, разрезанная стыком, обязана дойти до суммы. → (сумма, байт часа)."""
    old = json.dumps({"ts": iso_z(last - dt.timedelta(hours=2)), "session": "probe", "model": "probe",
                      "in": 7, "out": 7, "cache_w": 7, "cache_r": 1}) + "\n"
    hour = [json.dumps({"ts": iso_z(last - dt.timedelta(seconds=1.15 * k)), "session": "probe",
                        "model": "probe", "pad": "п" * 120, "in": k % 7, "out": 2, "cache_w": 3,
                        "cache_r": 1}, ensure_ascii=False) + "\n"
            for k in range(2999, -1, -1)]
    with open(stand.log / f"{name}.jsonl", "w", encoding="utf-8") as fh:
        fh.write(old * (size // len(old)))
        fh.write("".join(hour))
    return sum(k % 7 + 5 for k in range(3000)), len("".join(hour).encode())


def case_k1_tokens() -> None:
    section("К-1(а): журнал токенов ~30 МБ — снимок с состоянием ≤ 300 мс ЦП")
    template = token_template(live_journals())
    if template is None:
        path_bad("в боевом journals.yaml нет записи tokens-ГГГГ-ММ — стенд не построить")
        return
    now = now_local()
    current = month_name(now)
    stand = Stand("k1-tokens")
    stand.journals[current] = dict(template[1], file=f"{current}.jsonl")
    stand.save_journals()
    stand.touch_all()
    last = now - dt.timedelta(minutes=2)
    expected, hour_bytes = write_big_tokens(stand, current, last, 30 * 1024 * 1024)
    size = (stand.log / f"{current}.jsonl").stat().st_size
    check(size >= 30 * 1024 * 1024 and hour_bytes >= 3 * 256 * 1024,
          f"условие стенда: журнал токенов {size} байт, час {hour_bytes} байт (≥ 3 блоков)",
          f"условие стенда: журнал токенов {size} байт, час {hour_bytes} — меньше 30 МиБ или 3 блоков")
    cold = stand.run("--один-снимок", "--отчёт")
    numbers = report_numbers(cold) or {}
    tokens = (stand.snapshot() or {}).get("токены") or {}
    check(tokens.get("за_час") == expected, f"холодный: за_час = {expected}",
          f"холодный: за_час = {tokens.get('за_час')!r}, ждали {expected} ({why(cold)})")
    check(0 < numbers.get("bytes", 0) <= hour_bytes + 2 * 256 * 1024,
          f"холодный: прочитано {numbers.get('bytes')} ≤ час + 2 блока — журнал токенов читается с конца блоками",
          f"холодный: прочитано {numbers.get('bytes')!r} байт — журнал токенов не читался с конца "
          f"(или его байты не в счётчике «--отчёт»)")
    stand.append(current, [json.dumps({"ts": iso_z(last + dt.timedelta(seconds=1)), "session": "probe",
                                       "model": "probe", "in": 10, "out": 20, "cache_w": 30, "cache_r": 1})])
    before = resource.getrusage(resource.RUSAGE_CHILDREN)
    started = time.perf_counter()
    warm = stand.run("--один-снимок", "--отчёт")
    wall = time.perf_counter() - started
    after = resource.getrusage(resource.RUSAGE_CHILDREN)
    process_cpu = (after.ru_utime - before.ru_utime) + (after.ru_stime - before.ru_stime)
    numbers = report_numbers(warm) or {}
    tokens = (stand.snapshot() or {}).get("токены") or {}
    check(tokens.get("за_час") == expected + 60, f"с состоянием: за_час = {expected + 60} (допись учтена)",
          f"с состоянием: за_час = {tokens.get('за_час')!r}, ждали {expected + 60} ({why(warm)})")
    check(numbers.get("cpu_ms") is not None and numbers["cpu_ms"] <= 300,
          f"с состоянием: снимок {numbers.get('cpu_ms')} мс ЦП ≤ 300 (сборка_мс {numbers.get('build_ms')}, "
          f"стена процесса {wall:.2f} с)",
          f"с состоянием: снимок {numbers.get('cpu_ms')!r} мс ЦП > 300 или нет «цп_мс=» в «--отчёт» "
          f"(сборка_мс {numbers.get('build_ms')!r}; {why(warm)})")
    check(numbers.get("bytes") is not None and numbers["bytes"] <= SNAPSHOT_LIMIT,
          f"с состоянием: прочитано {numbers.get('bytes')} ≤ 65536 байт — журнал токенов на курсоре",
          f"с состоянием: прочитано {numbers.get('bytes')!r} байт — журнал токенов перечитан")
    # Процесс целиком, а не только снимок: тяжёлое, унесённое в запуск, цп_мс не видит.
    # Стенд малый (реестры в строки), чистый запуск — десятые доли секунды ЦП.
    check(process_cpu <= 1.0, f"с состоянием: процесс целиком {process_cpu:.2f} с ЦП ≤ 1,0",
          f"с состоянием: процесс целиком {process_cpu:.2f} с ЦП > 1,0 — журнал токенов читается при запуске")


def case_state_dir() -> None:
    section("§5.1: состояние и замок — в $LOG_DIR/live-map-state, не под STATE_DIR (root)")
    stand = Stand("state-dir")
    stand.touch_all()
    stand.state.chmod(0o555)
    try:
        proc = stand.run("--один-снимок")
    finally:
        stand.state.chmod(0o755)
    check(proc.returncode == 0 and stand.snapshot() is not None and stand.state_file().is_file(),
          "STATE_DIR закрыт — снимок и состояние в $LOG_DIR/live-map-state",
          f"STATE_DIR закрыт: {why(proc)}; снимок {stand.snapshot_path().exists()}, "
          f"состояние {stand.state_file()} {stand.state_file().exists()}")
    mode = stand.own_state.stat().st_mode & 0o777 if stand.own_state.is_dir() else None
    check(mode == 0o700, "каталог состояния создан с правами 0700",
          f"каталог {stand.own_state}: права {oct(mode) if mode else 'нет'}")
    mode = stand.state_file().stat().st_mode & 0o777 if stand.state_file().exists() else None
    check(mode == 0o600, "права файла состояния 0600",
          f"права файла состояния {oct(mode) if mode else '—'}, ждали 0o600: в нём сырые строки журналов")
    leftovers = [p.name for p in stand.own_state.iterdir() if p.name.endswith(".tmp")] \
        if stand.own_state.is_dir() else []
    check(not leftovers, "временных файлов состояния не осталось", f"остались {leftovers}")
    daemon = stand.run(LIVE_MAP_DEADLINE_S=2)
    check(daemon.returncode == 0 and (stand.own_state / "live-map.lock").exists(),
          "демон берёт замок в $LOG_DIR/live-map-state и выходит с кодом 0", f"демон: {why(daemon)}")

    kept = Stand("state-dir-kept")
    kept.touch_all()
    kept.own_state.mkdir(mode=0o700)
    kept.log.chmod(0o555)
    try:
        proc = kept.run("--один-снимок")
    finally:
        kept.log.chmod(0o755)
    check(proc.returncode == 0 and kept.state_file().is_file(),
          "LOG_DIR закрыт, каталог состояния есть — состояние записано",
          f"LOG_DIR закрыт, каталог есть: {why(proc)}")

    closed = Stand("state-dir-closed")
    closed.touch_all()
    closed.log.chmod(0o555)
    try:
        check(not os.access(closed.log, os.W_OK), "условие стенда: LOG_DIR без права записи",
              "условие стенда: в LOG_DIR пишется (проба под root?) — случай не судит")
        proc = closed.run("--один-снимок")
    finally:
        closed.log.chmod(0o755)
    check(proc.returncode != 0 and str(closed.own_state) in (proc.stderr or ""),
          "LOG_DIR закрыт и каталога нет — отказ с путём каталога состояния",
          f"каталога нет: {why(proc)} — путь {closed.own_state} не назван")


def case_mask_fields() -> None:
    section("§5.5: строки данных в снимке маскируются и режутся")
    stand = Stand("mask")
    secret_src = f"scripts/{SECRET}.sh"
    stand.write_yaml(stand.mechanisms, {"механизмы": STAND_MECHANISMS + [
        {"файл": secret_src, "элемент": "channel.send"}]})
    stand.touch_all()
    first = stand.run("--один-снимок")
    check(first.returncode == 0, "первый снимок: код 0", f"первый снимок — {why(first)}")
    tail = " длинно" * 60
    loaded = f"x {SECRET}{tail}"
    # Исход v1 читалка берёт только из словаря исходов: ключа он не несёт.
    stand.append("tg_out", [v1_row(secret_src, "tg.sent")])
    stand.append("inbox", [v1_row(f"scripts/none-{SECRET}{tail}", "probe.unplaced")])
    stand.append("вызовы-агентов", [v1_row("scripts/hooks/agent_budget_guard.py", "agent.launch",
                                           task="hr.probe-mapped",
                                           data={key: loaded for key in ("вызов", "тип", "модель",
                                                                         "родитель", "управляющий")})])
    proc = stand.run("--один-снимок")
    snap = stand.snapshot() or {}
    check(SECRET not in events.mask_secrets(secret_src) and SECRET not in events.mask_secrets(loaded),
          "условие стенда: образцы маскируются", "условие стенда: маска не берёт образцы — случай не судит")
    unplaced = [e for e in snap.get("события") or [] if e.get("событие") == "probe.unplaced"]
    check(r5_object(snap, "owner").get("за_час") == 1 and snap.get("исполнители") and unplaced,
          "событие объекта, событие без объекта и исполнитель — в снимке",
          f"стенд не дал полей: owner {r5_object(snap, 'owner').get('за_час')!r}, "
          f"исполнители {snap.get('исполнители')!r}, без объекта {len(unplaced)} ({why(proc)})")
    leaked = [text[:60] for text in all_strings(snap) if SECRET in text]
    check(snap and not leaked, "ни одна строка снимка не несёт ключа",
          f"ключ в снимке: {leaked}")
    longer = [text[:60] for text in all_strings(snap) if len(text) > TEXT_LIMIT]
    check(snap and not longer, f"ни одна строка снимка не длиннее {TEXT_LIMIT}",
          f"строки длиннее {TEXT_LIMIT}: {longer}")


def case_new_journal_tail() -> None:
    section("К-3: новый журнал при живом состоянии — хвост 256 КиБ, не с нуля")
    stand = Stand("new-journal")
    stand.touch_all()
    first = stand.run("--один-снимок")
    check(first.returncode == 0 and stand.state_file().is_file(), "состояние после первого снимка есть",
          f"первый снимок — {why(first)}")
    stand.journals["probe-late"] = dict(stand.journals["gates"], file="probe-late.jsonl")
    stand.save_journals()
    old = json.dumps(v1_row("scripts/gates.sh", "gate.verdict",
                            at=now_local() - dt.timedelta(hours=2)), ensure_ascii=False) + "\n"
    stand.journal_path("probe-late").write_text(old * (2 * 1024 * 1024 // len(old.encode())), encoding="utf-8")
    proc = stand.run("--один-снимок", "--отчёт")
    numbers = report_numbers(proc) or {}
    check(numbers.get("bytes") is not None and numbers["bytes"] <= 256 * 1024 + SNAPSHOT_LIMIT,
          f"журнал 2 МиБ без курсора: прочитано {numbers.get('bytes')} ≤ 256 КиБ + допись",
          f"журнал 2 МиБ без курсора: прочитано {numbers.get('bytes')!r} байт — читан с нуля ({why(proc)})")


def case_own_journal() -> None:
    section("Свой журнал запусков сборщика — не лента событий")
    stand = Stand("own-journal")
    entry = (live_journals().get("journals") or {}).get("live-map")
    check(entry is not None, "в боевом journals.yaml есть запись live-map",
          "в боевом journals.yaml нет записи live-map — стенд не построить")
    if entry is None:
        return
    stand.journals["live-map"] = dict(entry)
    stand.save_journals()
    stand.write_yaml(stand.mechanisms, {"механизмы": STAND_MECHANISMS + [
        {"файл": "scripts/live-map.py", "элемент": "channel.panel"}]})
    stand.touch_all()
    first = stand.run("--один-снимок")
    stand.append("live-map", [v1_row("scripts/live-map.py", "run.start")])
    proc = stand.run("--один-снимок")
    snap = stand.snapshot() or {}
    own = [e for e in snap.get("события") or [] if e.get("событие") == "run.start"]
    check(first.returncode == 0 and snap and not own,
          "run.start сборщика не мигает в ленте событий",
          f"run.start в событиях: {len(own)} ({why(proc)}): сборщик читает свой журнал")


# ═════════════════════ человеческие слова (lpuls5) ═════════════════════
# Владелец 26.11.2026: «Прикольно, но ничего не понятно»; «Я посмотрев сразу
# должен понять что происходит во всем харнесе с одного взгляда». Блок части
# писал «событий N» и служебное имя события — снимок обязан нести слова.

HUMAN_TITLE = "Живая карта человеческими словами"
UNKNOWN_EVENT = "probe.unknown-human"
# Служебное имя события: латиница через точку, дефис или подчёркивание
# (gate.check, heavy.slot-wait, speed_kick). В сводке владельцу его быть не должно.
SERVICE_NAME_RE = re.compile(r"\b[a-z]+(?:[._-][a-z]+)+\b")


def phrases_doc() -> dict:
    try:
        return load_yaml(LIVE_PHRASES) or {}
    except (OSError, yaml.YAMLError):
        return {}


def lines_of(snap: dict, object_id: str) -> list:
    """Строки объекта: сводки частей переехали в «строки» объектов (спека круга 5, §4)."""
    return r5_object(snap, object_id).get("строки") or []


def case_phrases_data() -> None:
    section("Словарь фраз — данные: событие → фраза")
    doc = phrases_doc()
    table = doc.get("фразы") or {}
    check(isinstance(table, dict) and len(table) >= 20, f"{LIVE_PHRASES.name}: фраз {len(table)}",
          f"словаря {LIVE_PHRASES} нет или в нём меньше 20 фраз")
    named = {ev for row in table_rows() for ev in row.get("события") or [] if ev != "*"}
    missing = sorted(named - set(table))
    check(named and not missing, f"у каждого события связей таблицы ({len(named)}) есть фраза",
          f"событий связей таблицы без фразы: {missing or 'таблица пуста'}")
    bad = [k for k, v in table.items() if not isinstance(v, str) or not re.search(r"[а-яё]", v)
           or SERVICE_NAME_RE.search(v)]
    check(table and not bad, "каждая фраза — русские слова без служебного имени",
          f"фразы не человеческие: {bad[:5]}")
    stages = [row.get("этап") for row in doc.get("этапы") or []]
    check({"спека", "план", "пробы", "ревью", "очередь"} <= set(stages),
          "этапы словаря: спека, план, пробы, ревью, очередь",
          f"этапы словаря {stages}")


def human_stand() -> Stand:
    stand = Stand("human")
    stand.write_yaml(stand.devmap, {"version": 1, "lines": [{"id": "hr", "tasks": [
        {"id": "hr.probe-mapped", "status": "wip", "элемент": "map.cards", "title": "проба"},
        {"id": "hr.human-card", "status": "wip", "элемент": "executors.launch", "title": HUMAN_TITLE}]}]})
    stand.touch_all()
    return stand


def check_empty_summaries(stand: Stand) -> None:
    first = stand.run("--один-снимок")
    empty = stand.snapshot() or {}
    check(first.returncode == 0 and empty, "пустой снимок: код 0", f"пустой снимок — {why(first)}")
    lists = {o.get("id"): o.get("строки") for o in empty.get("объекты") or []}
    not_lists = [oid for oid, s in lists.items() if not (isinstance(s, list) and all(isinstance(x, str) and x for x in s))]
    check(lists and not not_lists, "у каждого объекта «строки» — список непустых строк",
          f"строки не список строк у {not_lists or 'всех (объектов нет)'}")
    check(lines_of(empty, "helpers") == [] and r5_object(empty, "helpers").get("число") == 0,
          "Помощники без помощников — число 0, строк нет",
          f"helpers пустого снимка {r5_dump(r5_object(empty, 'helpers'))}")
    check(lines_of(empty, "checks") == ["за час 0 зелёных, 0 красных"],
          "Проверки без вердиктов (журнал ворот есть) — «за час 0 зелёных, 0 красных»",
          f"строки checks пустого снимка {lines_of(empty, 'checks')!r}")
    check(lines_of(empty, "release") == ["нет данных"], "Выпуск: журнала поезда и сети на стенде нет — «нет данных»",
          f"строки release без источника {lines_of(empty, 'release')!r}")
    owner = r5_object(empty, "owner")
    check(owner.get("строки") == [] and owner.get("плашка") is None, "Владелец без писем и вопросов — строк и плашки нет",
          f"owner пустого снимка {r5_dump(owner)}")
    check("сводка" not in json.dumps(empty.get("объекты"), ensure_ascii=False) and "части" not in empty,
          "сводок частей в снимке нет: строки — у объектов", f"ключи снимка {sorted(empty)}")
    quiet = [oid for oid, s in lists.items() if "тишина" in json.dumps(s, ensure_ascii=False)]
    check(lists and not quiet, "слова «тишина» в строках нет", f"«тишина» в строках у {quiet}")


def feed_human(stand: Stand) -> None:
    now = now_local()
    launch = "scripts/hooks/agent_budget_guard.py"
    stand.append("tg_out", [v1_row("scripts/tg_send.sh", "tg.sent", task="hr.human-card")])
    stand.append("inbox", [v1_row("scripts/not-a-mechanism.sh", UNKNOWN_EVENT)])
    stand.append("gates", [v1_row("scripts/gates.sh", "gate.verdict"),
                           v1_row("scripts/gates.sh", "gate.verdict"),
                           v1_row("scripts/gates.sh", "gate.verdict", outcome="refused")])
    stand.append("вызовы-агентов", [
        v1_row(launch, "agent.launch", at=now - dt.timedelta(seconds=30), task="hr.human-card",
               data={"вызов": "toolu_tests", "тип": "harness-worker", "модель": "opus", "ревью": False,
                     "описание": "lpuls5: красные пробы карты"}),
        v1_row(launch, "agent.launch", at=now - dt.timedelta(seconds=20), task="hr.human-card",
               data={"вызов": "toolu_review", "тип": "harness-worker", "модель": "sonnet", "ревью": True,
                     "описание": "lpuls7: разбор правки"}),
    ])


def check_phrases(stand: Stand, snap: dict, phrases: dict) -> None:
    last = r5_object(snap, "owner").get("последнее") or {}
    check(last.get("фраза") == phrases.get("tg.sent"),
          f"owner.последнее.фраза — из словаря: «{phrases.get('tg.sent')}»",
          f"owner.последнее = {last!r}")
    by_event = {e.get("событие"): e for e in snap.get("события") or []}
    tg = by_event.get("tg.sent") or {}
    check(tg.get("фраза") == phrases.get("tg.sent"), "событие tg.sent несёт фразу словаря",
          f"событие tg.sent = {tg!r}")
    check(tg.get("задача") == "hr.human-card", "событие несёт задачу из журнала",
          f"задача события tg.sent {tg.get('задача')!r}")
    unknown = by_event.get(UNKNOWN_EVENT) or {}
    check(unknown.get("фраза") == f"работа: {UNKNOWN_EVENT}",
          f"событие не из словаря — «работа: {UNKNOWN_EVENT}»", f"событие не из словаря = {unknown!r}")
    window = stand.saved_state().get("window") or []
    tasks = [w.get("task") for w in window if w.get("событие") == "tg.sent"]
    check(window and all("task" in w for w in window) and tasks == ["hr.human-card"],
          "запись окна событий в состоянии несёт task",
          f"окно состояния: task у tg.sent {tasks!r}, ключи {sorted(window[0]) if window else '—'}")


def check_agents_words(snap: dict) -> None:
    agents = {a.get("вызов"): a for a in snap.get("исполнители") or []}
    tests, review = agents.get("toolu_tests") or {}, agents.get("toolu_review") or {}
    check(tests.get("название") == HUMAN_TITLE and review.get("название") == HUMAN_TITLE,
          "исполнитель несёт название задачи из dev-map (title)",
          f"названия: {tests.get('название')!r}, {review.get('название')!r}")
    check(tests.get("этап") == "пробы", "описание «красные пробы» — этап «пробы»",
          f"этап toolu_tests {tests.get('этап')!r}")
    check(review.get("этап") == "ревью", "флаг ревью запуска — этап «ревью»",
          f"этап toolu_review {review.get('этап')!r}")
    lines = lines_of(snap, "helpers")
    for stage, model in (("пробы", "opus"), ("ревью", "sonnet")):
        want = f"{HUMAN_TITLE} — {stage}, {model}"
        check(want in lines, f"строки Помощников: «{want}»", f"строки helpers {lines!r}")
    check(r5_object(snap, "helpers").get("число") == 2,
          "Помощники: число 2", f"helpers.число {r5_object(snap, 'helpers').get('число')!r}")


def check_summary_words(snap: dict, phrases: dict) -> None:
    quality = lines_of(snap, "checks")
    text = " · ".join(quality)
    check(re.search(r"(^|\D)2 зелён", text) and re.search(r"(^|\D)1 красн", text),
          "строки Проверок: «2 зелёных», «1 красных»", f"строки checks {quality!r}")
    every = [x for o in snap.get("объекты") or [] for x in o.get("строки") or []]
    service = [x for x in every if SERVICE_NAME_RE.search(x) or x in phrases]
    check(every and not service, "в строках объектов нет служебных имён событий", f"служебные имена: {service[:4]}")
    bare = [x for x in every if re.fullmatch(r"[\d\s.,/]+", x)]
    check(every and not bare, "числа в строках — со словами, не голые", f"голые числа: {bare}")
    long = [x for x in every if len(x) > TEXT_LIMIT]
    check(every and not long, f"строки объектов не длиннее {TEXT_LIMIT}", f"длинные: {[x[:40] for x in long]}")


def case_human_words() -> None:
    section("Человеческие слова: фраза, название задачи, этап, строки объектов")
    phrases = phrases_doc().get("фразы") or {}
    check(phrases.get("tg.sent") and UNKNOWN_EVENT not in phrases,
          "условие стенда: у tg.sent фраза есть, у пробного события — нет",
          "условие стенда: словарь фраз не годится — случай не судит")
    stand = human_stand()
    check_empty_summaries(stand)
    feed_human(stand)
    proc = stand.run("--один-снимок")
    snap = stand.snapshot() or {}
    check(proc.returncode == 0 and snap, "снимок по дописи: код 0", f"снимок по дописи — {why(proc)}")
    check_phrases(stand, snap, phrases)
    check_agents_words(snap)
    check_summary_words(snap, phrases)
    fixture_keys(snap, "события")
    fixture_keys(snap, "исполнители")


PLAIN_TITLE = "Карточка без элемента"


def case_title_without_element() -> None:
    """У большинства карточек dev-map поля «элемент» нет: название берётся и у них,
    иначе исполнитель и сводка показывают владельцу служебный id задачи."""
    section("Название задачи у карточки без «элемент»")
    stand = Stand("plain-title")
    stand.write_yaml(stand.devmap, {"version": 1, "lines": [{"id": "hr", "tasks": [
        {"id": "hr.probe-mapped", "status": "wip", "элемент": "map.cards", "title": "проба"},
        {"id": "hr.plain-card", "status": "wip", "title": PLAIN_TITLE}]}]})
    stand.touch_all()
    stand.append("вызовы-агентов", [v1_row(
        "scripts/hooks/agent_budget_guard.py", "agent.launch", at=now_local() - dt.timedelta(seconds=30),
        task="hr.plain-card", data={"вызов": "toolu_plain", "тип": "harness-worker", "модель": "haiku",
                                    "ревью": False, "описание": "lpuls8: код"})])
    proc = stand.run("--один-снимок")
    snap = stand.snapshot() or {}
    check(proc.returncode == 0 and snap, "снимок: код 0", f"снимок — {why(proc)}")
    agent = {a.get("вызов"): a for a in snap.get("исполнители") or []}.get("toolu_plain") or {}
    check(agent.get("название") == PLAIN_TITLE,
          "исполнитель задачи без «элемент» несёт title карточки",
          f"название {agent.get('название')!r}, ждали {PLAIN_TITLE!r}")
    lines = lines_of(snap, "helpers")
    check(any(x.startswith(f"{PLAIN_TITLE} — ") for x in lines)
          and not any("hr.plain-card" in x for x in lines),
          "строки Помощников: title карточки без «элемент», не id",
          f"строки helpers {lines!r}")



# ── Кто над чем и на какой стадии; сводки вместо «ничего не идёт» (владелец 26.11, 05:0x) ──
# «непонятно кто над какой задачей работает и на какой стадии. и почему так много
# "ничего не идёт" и "нет данных"». Договор для кода:
#   stage_of: флаг ревью → «ревью»; data.вид (хук пишет первое слово «Вид работы:»
#     приказа) — по словам этапов словаря; тип harness-lead → «управляет»,
#     harness-explorer → «разведка»; слова описания; иначе «работа», не «код».
#   сводка простой части: последнее её событие за сутки (LIVE_MAP_DAY_S, 86400) —
#     «последнее N мин назад: <фраза>» (с часа — «N ч назад»); за сутки пусто —
#     «ничего не идёт».
#   channel: вопросов без consent.yes/consent.no и не просроченных (срок —
#     owner_word.срок_кнопки_мин(вид)) — «N вопрос(а/ов) ждёт(ут) решения владельца»;
#     последний tg.sent — «последнее сообщение владельцу N мин назад».
#   release: последний train.step «выпущен» release-train — «выпуск <тег> — N ч назад».
#   network: STATE_DIR/EVOLUTION_STATE_SUBDIR/evolution-net.json — «N копии», по копии
#     (keys[].copy) «<копия> — письмо ДД.ММ» по свежей дате находки/<копия>/ГГГГ-ММ-ДД-…
#     из accepted и carded, без находок — «<копия> — писем не было».
#   у каждой части снимка «откуда» — непустое имя источника сводки; «нет данных» —
#     только когда этого источника нет.
DAY_TITLE = "Сводки частей по суткам"
STAGE_CASES = (  # вызов → (данные запуска, ждём этап)
    ("toolu_lead", {"тип": "harness-lead", "описание": "лид: обновления за 10 мин"}, "управляет"),
    ("toolu_explore", {"тип": "harness-explorer", "описание": "найди писателя журнала"}, "разведка"),
    ("toolu_kind_mut", {"тип": "harness-worker", "описание": "lpuls9: часть 3", "вид": "мутации"}, "мутации"),
    ("toolu_kind_test", {"тип": "harness-worker", "описание": "lpuls9: часть 2", "вид": "тесты"}, "пробы"),
    ("toolu_plain_work", {"тип": "harness-worker", "описание": "lpuls9: часть 4"}, "работа"),
)
CONSENT_ASK, CONSENT_PRESS, TRAIN = "consent-requests", "consent-buttons", "release-train"
EXTRA_JOURNALS = (CONSENT_ASK, CONSENT_PRESS, TRAIN)


def day_stand(name: str = "day-summaries") -> Stand:
    stand = Stand(name, conf={"EVOLUTION_STATE_SUBDIR": "evolution-net",
                                         "CONSENT_BUTTON_TTL_MIN": "15"})
    registry = live_journals().get("journals") or {}
    for name in EXTRA_JOURNALS:
        if name in registry:
            stand.journals[name] = dict(registry[name])
    stand.save_journals()
    stand.write_yaml(stand.devmap, {"version": 1, "lines": [{"id": "hr", "tasks": [
        {"id": "hr.probe-mapped", "status": "wip", "элемент": "map.cards", "title": "проба"},
        {"id": "hr.day-card", "status": "wip", "title": DAY_TITLE}]}]})
    stand.touch_all()
    return stand


def feed_day(stand: Stand) -> None:
    now = now_local()
    ago = lambda **kw: now - dt.timedelta(**kw)  # noqa: E731
    launch = "scripts/hooks/agent_budget_guard.py"
    stand.append("вызовы-агентов", [
        v1_row(launch, "agent.launch", at=ago(seconds=40), task="hr.day-card",
               data={"вызов": call, "модель": "opus", "ревью": False, **data})
        for call, data, _ in STAGE_CASES] + [
        # Карта: событие 12 мин назад — вне окна 60 с, но за сутки.
        v1_row("scripts/build-board.py", "task.taken", at=ago(minutes=12), task="hr.day-card")])
    stand.append("tg_out", [v1_row("scripts/tg_send.sh", "tg.sent", at=ago(minutes=7))])
    request = lambda nonce, kind, minutes: v1_row(  # noqa: E731
        "scripts/ask-consent.py", "consent.request", at=ago(minutes=minutes),
        data={"nonce": nonce, "вид": kind, "цель": f"предмет {nonce}", "почему": "проба"})
    stand.append(CONSENT_ASK, [request("n-wait", "спека", 30), request("n-yes", "спека", 40),
                               request("n-old", "удаление", 30)])
    stand.append(CONSENT_PRESS, [
        v1_row("scripts/lib/consent_buttons.py", "consent.sent", at=ago(minutes=39), data={"nonce": "n-yes"}),
        v1_row("scripts/lib/consent_buttons.py", "consent.yes", at=ago(minutes=35), data={"nonce": "n-yes"})])
    stand.append(TRAIN, [
        v1_row("scripts/publish.sh", "train.step", at=ago(hours=5), data={"состояние": "выпущен", "тег": "v9.9.0"}),
        v1_row("scripts/publish.sh", "train.step", at=ago(hours=3), data={"состояние": "выпущен", "тег": "v9.9.1"}),
        v1_row("scripts/publish.sh", "train.step", outcome="refused", at=ago(hours=1),
               data={"состояние": "отказ"})])
    net = stand.state / "evolution-net"
    net.mkdir(parents=True, exist_ok=True)
    (net / "evolution-net.json").write_text(json.dumps({
        "checked_at": iso(ago(minutes=2)), "pending": {},
        "keys": {"SHA256:a": {"copy": "sample-35", "status": "занесён"},
                 "SHA256:b": {"copy": "sample-29", "status": "занесён"}},
        "accepted": {"находки/sample-35/2026-11-11-a.md": "1", "находки/.gitkeep": "2"},
        "carded": {"находки/sample-35/2026-11-20-b.md": "3", "находки/sample-29/2026-11-10-c.md": "4"},
    }, ensure_ascii=False), encoding="utf-8")


def check_day_stages(snap: dict) -> None:
    agents = {a.get("вызов"): a for a in snap.get("исполнители") or []}
    for call, data, want in STAGE_CASES:
        got = (agents.get(call) or {}).get("этап")
        check(got == want, f"этап {data.get('тип')} «{data.get('вид') or data['описание']}» — «{want}»",
              f"этап {call} {got!r}, ждали «{want}»")


def check_day_parts(snap: dict) -> None:
    owner = r5_object(snap, "owner")
    check(owner.get("плашка") == "ждёт твоей кнопки: 1",
          "Владелец: ждёт 1 вопрос (отвеченный и просроченный не в счёт)", f"owner {r5_dump(owner)}")
    check(r5_has_line(owner, r"последний ответ [78] мин назад"),
          "Владелец: «последний ответ 7 мин назад»", f"строки owner {owner.get('строки')!r}")
    release = lines_of(snap, "release")
    check("выпуск v9.9.1 — 3 ч назад" in release, "Выпуск: последний тег и когда — «выпуск v9.9.1 — 3 ч назад»",
          f"строки release {release!r}")
    for want in ("sample-35 — письмо 20.11", "sample-29 — письмо 10.11"):
        check(want in release, f"Выпуск и копии: «{want}»", f"строки release {release!r}")
    objects = snap.get("объекты") or []
    no_data = [o.get("id") for o in objects if "нет данных" in (o.get("строки") or [])]
    check(objects and not no_data, "все источники на месте — «нет данных» ни у одного объекта",
          f"«нет данных» у {no_data}")


def case_day_summaries() -> None:
    section("Кто над чем и на какой стадии; строки Владельца и Выпуска по суткам")
    stand = day_stand()
    missing = [n for n in EXTRA_JOURNALS if n not in stand.journals]
    check(not missing, "условие стенда: журналы согласий и поезда есть в реестре",
          f"условие стенда: нет в реестре {missing} — случай не судит")
    feed_day(stand)
    proc = stand.run("--один-снимок")
    snap = stand.snapshot() or {}
    check(proc.returncode == 0 and snap, "снимок суток: код 0", f"снимок суток — {why(proc)}")
    check_day_stages(snap)
    check_day_parts(snap)


# ── Сутки при холодном старте: из хвостов журналов, а не из окна первого чтения ──
# Первое чтение без курсора берёт только FIRST_READ_TAIL (256 КиБ): события старше
# хвоста сутки «не видели бы», и Канал с Выпуском твердили бы «нет данных».
# Договор: без состояния сборщик берёт сутки из хвоста журналов (до 4 МиБ);
# при сохранённом состоянии хвосты заново не читает — только курсор.
FILLER_BYTES = 300 * 1024
LATE_EVENT, HOLD_EVENT = "consent.request", "probe.placehold"   # одной длины: подмена на месте


def pad_past_tail(stand: Stand, name: str) -> None:
    row = json.dumps(v1_row("scripts/probe-filler.py", "probe.filler", data={"pad": "x" * 200}),
                     ensure_ascii=False) + "\n"
    stand.append(name, [], raw=row * (FILLER_BYTES // len(row.encode()) + 1))


def feed_cold(stand: Stand) -> tuple[int, bytes]:
    """События 3 ч, 7 мин и неотвеченный вопрос — до 300 КиБ заполнителя в каждом журнале.
    Возвращает место и байты строки-заглушки, которую потом подменит поздний вопрос."""
    now = now_local()
    ago = lambda **kw: now - dt.timedelta(**kw)  # noqa: E731
    ask = lambda nonce, minutes, event=LATE_EVENT: json.dumps(v1_row(  # noqa: E731
        "scripts/ask-consent.py", event, at=ago(minutes=minutes),
        data={"nonce": nonce, "вид": "спека", "цель": f"предмет {nonce}", "почему": "проба"}), ensure_ascii=False)
    stand.append(TRAIN, [v1_row("scripts/publish.sh", "train.step", at=ago(hours=3),
                                data={"состояние": "выпущен", "тег": "v7.7.7"})])
    stand.append("tg_out", [v1_row("scripts/tg_send.sh", "tg.sent", at=ago(minutes=7))])
    stand.append(CONSENT_ASK, [ask("n-wait", 30)])
    offset = stand.journal_path(CONSENT_ASK).stat().st_size
    late = ask("n-late", 20).encode()
    hold = ask("n-late", 20, HOLD_EVENT).encode()
    assert len(hold) == len(late)
    stand.append(CONSENT_ASK, [hold.decode()])
    for name in (TRAIN, "tg_out", CONSENT_ASK):
        pad_past_tail(stand, name)
    return offset, late


def cold_run(stand: Stand, state_dir: Path) -> tuple[subprocess.CompletedProcess, dict]:
    proc = stand.run("--один-снимок", LIVE_MAP_STATE_DIR=str(state_dir))
    return proc, stand.snapshot() or {}


def case_cold_day_backfill() -> None:
    section("Холодный старт: сутки из хвостов журналов; при состоянии хвосты не перечитываются")
    stand = day_stand("cold-day")
    missing = [n for n in EXTRA_JOURNALS if n not in stand.journals]
    check(not missing, "условие стенда: журналы согласий и поезда есть в реестре",
          f"условие стенда: нет в реестре {missing} — случай не судит")
    if missing:
        return
    offset, late = feed_cold(stand)
    state_dir = stand.root / "own-state"
    sizes = {n: stand.journal_path(n).stat().st_size for n in (TRAIN, "tg_out", CONSENT_ASK)}
    check(all(s > 256 * 1024 for s in sizes.values()), "условие: события лежат дальше хвоста 256 КиБ",
          f"условие: журналы меньше хвоста первого чтения {sizes}")
    proc, snap = cold_run(stand, state_dir)
    check(proc.returncode == 0 and snap, "холодный снимок: код 0", f"холодный снимок — {why(proc)}")
    release, owner = lines_of(snap, "release"), r5_object(snap, "owner")
    check("выпуск v7.7.7 — 3 ч назад" in release, "холодный старт: «выпуск v7.7.7 — 3 ч назад»",
          f"холодный старт: строки release {release!r}")
    check(owner.get("плашка") == "ждёт твоей кнопки: 1", "холодный старт: «ждёт твоей кнопки: 1»",
          f"холодный старт: owner {r5_dump(owner)}")
    check(r5_has_line(owner, r"последний ответ [78] мин назад"),
          "холодный старт: «последний ответ 7 мин назад»",
          f"холодный старт: строки owner {owner.get('строки')!r}")
    check((state_dir / "live-map.state.json").is_file(), "состояние легло в LIVE_MAP_STATE_DIR",
          f"в {state_dir} нет live-map.state.json")
    # Счётчик по журналу: заглушка дальше хвоста становится вторым вопросом. Размер
    # и курсор те же — увидеть вопрос можно, только перечитав хвост заново.
    with open(stand.journal_path(CONSENT_ASK), "r+b") as fh:
        fh.seek(offset)
        fh.write(late)
    proc, snap = cold_run(stand, state_dir)
    badge = r5_object(snap, "owner").get("плашка")
    check(proc.returncode == 0 and badge == "ждёт твоей кнопки: 1",
          "второй запуск при состоянии хвосты не перечитал: вопрос за курсором не виден",
          f"второй запуск — {why(proc)}; плашка owner {badge!r} (ждали 1 вопрос)")
    # Обратная сторона: без состояния тот же журнал даёт 2 — подмена видна чтению хвоста.
    (state_dir / "live-map.state.json").unlink(missing_ok=True)
    proc, snap = cold_run(stand, state_dir)
    badge = r5_object(snap, "owner").get("плашка")
    check(badge == "ждёт твоей кнопки: 2",
          "без состояния подмена видна: «ждёт твоей кнопки: 2» — счётчик второго запуска не слеп",
          f"без состояния — {why(proc)}; плашка owner {badge!r} (ждали 2 вопроса)")


# ── Исполнители: одна строка на «задача + этап + модель», «×N», не больше 3 строк ──
# Решение смены 26.11: одинаковые помощники — одной строкой «×N»; в блоке
# MAX_AGENT_LINES (3) строк, хвоста «и ещё K» нет — число помощников крупной цифрой.
GROUP_TASKS = [f"hr.group-{i}" for i in range(8)]


def launch_row(call, task, at, **data):
    return v1_row("scripts/hooks/agent_budget_guard.py", "agent.launch", at=at, task=task,
                  data={"вызов": call, "тип": "harness-worker", "модель": "sonnet", "ревью": False,
                        "описание": "проба", "вид": "тесты", **data})


def case_executors_grouping() -> None:
    section("Помощники: одинаковые — «×N», в блоке три строки, число — все помощники")
    stand = Stand("executors-group")
    stand.write_yaml(stand.devmap, {"version": 1, "lines": [{"id": "hr", "tasks": [
        {"id": t, "status": "wip", "title": f"Задача {i}"} for i, t in enumerate(GROUP_TASKS)]}]})
    stand.touch_all()
    at = now_local() - dt.timedelta(seconds=30)
    rows = [launch_row(f"toolu_same_{k}", GROUP_TASKS[0], at) for k in range(3)]
    rows.append(launch_row("toolu_other_model", GROUP_TASKS[0], at, модель="opus"))
    rows += [launch_row(f"toolu_g{i}", GROUP_TASKS[i], at) for i in range(1, 8)]
    stand.append("вызовы-агентов", rows)
    proc = stand.run("--один-снимок")
    helpers = r5_object(stand.snapshot(), "helpers")
    body = helpers.get("строки") or []
    check(proc.returncode == 0 and body, "снимок исполнителей: код 0", f"снимок — {why(proc)}")
    check(helpers.get("число") == 11, "число Помощников считает помощников, не строки: 11",
          f"helpers.число {helpers.get('число')!r}")
    check(any(x.startswith("Задача 0 — пробы, sonnet") and x.endswith("×3") for x in body),
          "три одинаковых помощника — одна строка «Задача 0 — пробы, sonnet ×3»", f"строки {body!r}")
    check(any(x.startswith("Задача 0 — пробы, opus") and "×" not in x for x in body),
          "та же задача на другой модели — своя строка без «×»", f"строки {body!r}")
    check(len(body) == 3, "строк в блоке Помощников ровно 3 (групп 9)", f"строк {len(body)}: {body!r}")
    check(not any(x.startswith("и ещё") for x in body), "хвоста «и ещё» в блоке нет: он в трёх строках не помещается",
          f"строки {body!r}")

# ── Продолжение помощника: agent.resume снова открывает его на карте ──
# Владелец 26.11 08:16: на карте «2 помощника», у смены работало ~5. Продолженный
# (SendMessage) помощник пишет agent.resume с вызовом первого запуска, после
# agent.finish первого хода. Договор: resume возвращает помощника в исполнители с
# задачей, этапом и моделью первого запуска.
def case_agent_resume() -> None:
    section("Исполнители: продолженный помощник (agent.resume) снова на карте")
    stand = Stand("agent-resume")
    stand.write_yaml(stand.devmap, {"version": 1, "lines": [{"id": "hr", "tasks": [
        {"id": "hr.resumed", "status": "wip", "title": "Продолженная задача"},
        {"id": "hr.long", "status": "wip", "title": "Долгая задача"}]}]})
    stand.touch_all()
    now = now_local()
    ago = lambda **kw: now - dt.timedelta(**kw)  # noqa: E731
    finish = lambda call, at: v1_row("scripts/hooks/agent_finish_log.py", "agent.finish",  # noqa: E731
                                     at=at, task="hr.resumed", data={"вызов": call})
    resume = lambda call, at: v1_row("scripts/hooks/agent_budget_guard.py", "agent.resume",  # noqa: E731
                                     at=at, data={"вызов": call})
    stand.append("вызовы-агентов", [
        launch_row("toolu_resumed", "hr.resumed", ago(minutes=50), модель="opus"),
        finish("toolu_resumed", ago(minutes=30)),
        resume("toolu_resumed", ago(minutes=10)),
        # Запуск двух с половиной часов назад, продолжен 5 мин назад — жив.
        launch_row("toolu_long", "hr.long", ago(minutes=150)),
        finish("toolu_long", ago(minutes=140)),
        resume("toolu_long", ago(minutes=5))])
    proc = stand.run("--один-снимок")
    snap = stand.snapshot() or {}
    agents = {a.get("вызов"): a for a in snap.get("исполнители") or []}
    check(proc.returncode == 0 and snap, "снимок: код 0", f"снимок — {why(proc)}")
    got = agents.get("toolu_resumed") or {}
    check(got.get("название") == "Продолженная задача" and got.get("модель") == "opus",
          "продолженный после finish помощник в исполнителях — с задачей и моделью первого запуска",
          f"toolu_resumed {got or 'нет в исполнителях'}; исполнители {sorted(agents)}")
    check("toolu_long" in agents, "запуск 150 мин назад, продолженный 5 мин назад, — жив",
          f"toolu_long нет; исполнители {sorted(agents)}")
    helpers = r5_object(snap, "helpers")
    check(helpers.get("число") == 2, "Помощники — число 2", f"helpers {r5_dump(helpers)}")


# ── Живой — тот, чей журнал пишется ──
# Строки сняты с боевого вызовы-агентов.jsonl, сдвинуто только время: такого помощника карта теряла живым.
SEEN_ROWS = {
    "долгий": """{"v": 1, "ts": "%s", "src": "scripts/hooks/agent_budget_guard.py", "event": "agent.launch", "outcome": "ok", "task": "-", "task_from": "arg", "session": "probe-session", "data": {"ревью": false, "описание": "Папка харнеса: довести до слияния и включения", "тип": "harness-worker", "модель": "opus", "вызов": "toolu_01UDkZVX39EkXUZj9w2vJE4Y", "вид": "код", "часть": "Часть: hr.long#2", "уровень": "без-задачи"}}""",
    "продолжен": """{"v": 1, "ts": "%s", "src": "scripts/hooks/agent_budget_guard.py", "event": "agent.resume", "outcome": "ok", "task": "-", "task_from": "arg", "session": "probe-session", "data": {"вызов": "toolu_01UDkZVX39EkXUZj9w2vJE4Y"}}""",
    "конец": """{"v": 1, "ts": "%s", "src": "scripts/hooks/agent_finish_log.py", "event": "agent.finish", "outcome": "ok", "task": "hr.other", "task_from": "history", "session": "probe-session", "data": {"вызов": "%s"}}""",
}


def case_living_by_log() -> None:
    section("Исполнители: живой — чей журнал пишется, а не чьи события свежи")
    stand = Stand("living-by-log")
    stand.write_yaml(stand.devmap, {"version": 1, "lines": [{"id": "hr", "tasks": [
        {"id": "hr.no-row", "status": "wip", "title": "Новый вид панели"}]}]})
    stand.touch_all()
    ago = lambda minutes: iso(now_local() - dt.timedelta(minutes=minutes))  # noqa: E731
    long_call, no_row, ended = "toolu_01UDkZVX39EkXUZj9w2vJE4Y", "toolu_no_launch_row", "toolu_01XL3rDPnghZG2VzWZfQYZjw"
    stand.append("вызовы-агентов", [json.loads(line) for line in (
        SEEN_ROWS["долгий"] % ago(300), SEEN_ROWS["конец"] % (ago(200), long_call), SEEN_ROWS["продолжен"] % ago(190),
        SEEN_ROWS["конец"] % (ago(5), ended), SEEN_ROWS["конец"] % (ago(40), "toolu_lost_resume"))])
    stand.helper_log(no_row, description="Переписка серверов в новой панели", agentType="harness-worker", model="opus",
                     prompt="Часть: hr.no-row#7\nВид работы: код\nСделай")
    stand.helper_log("toolu_lost_resume", description="Продолжен без записи")
    stand.helper_log("toolu_huge_prompt", description="Поручение на два мегабайта", prompt="Часть: hr.no-row#9\n" + "x" * (2 << 20))
    # Конец пишет хук, последняя строка журнала помощника ложится следом.
    stand.helper_log(ended, quiet_s=5 * 60 - 5, description="Ревью второй части папки харнеса")
    proc = stand.run("--один-снимок")
    snap = stand.snapshot() or {}
    agents = {a.get("вызов"): a for a in snap.get("исполнители") or []}
    check(proc.returncode == 0 and snap, "снимок: код 0", f"снимок — {why(proc)}")
    check(long_call in agents, "последнее событие три часа назад, журнал пишется — жив",
          f"долгого нет; исполнители {sorted(agents)}")
    got = agents.get(no_row) or {}
    check(got.get("описание") == "Переписка серверов в новой панели" and got.get("название") == "Новый вид панели"
          and got.get("модель") == "opus" and got.get("этап") == "код",
          "без записи о запуске — в карте, с описанием, задачей и этапом из журнала", f"{got or 'нет в исполнителях'}")
    check(got.get("агент") == f"a{zlib.crc32(no_row.encode()):08x}", "у исполнителя — id помощника: по нему диспетчер задач узнаёт процессы",
          f"агент {got.get('агент')!r}")
    huge = agents.get("toolu_huge_prompt") or {}
    check(huge.get("описание") == "Поручение на два мегабайта" and huge.get("задача") == "-", "поручение длиннее предела не читается, помощник на карте есть", f"{huge or 'нет в исполнителях'}")
    check("Сделай" not in str(snap) and "x" * 50 not in str(snap), "слов поручения в снимке нет", "поручение попало в снимок")
    check("toolu_lost_resume" in agents, "журнал пишется после конца — продолжен, хотя записи нет",
          f"исполнители {sorted(agents)}")
    check(ended not in agents, "закончил только что — не в исполнителях", f"исполнители {sorted(agents)}")
    shown = r5_object(snap, "helpers").get("число")
    check(shown == 4, "число Помощников — четверо живых", f"число {shown!r}")
    judged = subprocess.run([sys.executable, "-c", JUDGE_COUNT, str(LIB_DIR)], env=stand.env(), text=True, capture_output=True)
    check(judged.stdout.strip() == str(shown), "судья скорости насчитал столько же, сколько карта",
          f"судья {judged.stdout.strip()!r} {judged.stderr[-300:]}, карта {shown!r}")


JUDGE_COUNT = """
import importlib.util, sys, time
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import parallel_tasks
speed = parallel_tasks.load_speed_mode(Path(sys.argv[1]).parent.parent)
print(speed.count_launches(time.time(), speed.load_data(), set())["helpers"])
"""


# ── Тихий день: источник есть, событий нет — не «нет данных»; Качество за сутки ──
# Договор круга 3: «нет данных» — только без журнала части. Канал при живых журналах
# без событий — «вопросов к владельцу нет» и «сообщений владельцу за сутки не было»;
# Выпуск — «выпусков не было». Качество считает gate.verdict за сутки, не за окно 60 с.
def case_quiet_day_and_quality() -> None:
    section("Тихий день не «нет данных»; Проверки — вердикты ворот за час")
    stand = day_stand("quiet-day")
    missing = [n for n in EXTRA_JOURNALS if n not in stand.journals]
    check(not missing, "условие стенда: журналы согласий и поезда есть в реестре",
          f"условие стенда: нет в реестре {missing}")
    now = now_local()
    verdict = lambda outcome, hours: v1_row("scripts/gates.sh", "gate.verdict", outcome=outcome,  # noqa: E731
                                            at=now - dt.timedelta(hours=hours))
    stand.append("gates", [verdict("ok", 5), verdict("ok", 3), verdict("refused", 2), verdict("ok", 30)])
    proc = stand.run("--один-снимок")
    snap = stand.snapshot() or {}
    check(proc.returncode == 0 and snap, "снимок тихого дня: код 0", f"снимок — {why(proc)}")
    owner = r5_object(snap, "owner")
    check(owner.get("строки") == [] and owner.get("плашка") is None and owner.get("состояние") == "owner",
          "Владелец в тихий день: строк и плашки нет, состояние owner — не «нет данных»",
          f"owner {r5_dump(owner)}")
    release = lines_of(snap, "release")
    check(release[:1] == ["выпусков не было"], "Выпуск в тихий день — «выпусков не было»", f"строки release {release!r}")
    checks = r5_object(snap, "checks")
    check(checks.get("строки") == ["за час 0 зелёных, 0 красных"],
          "Проверки: вердикты 2–30 ч назад вне часа — «за час 0 зелёных, 0 красных»",
          f"строки checks {checks.get('строки')!r}")
    check(checks.get("за_час") == 0 and checks.get("состояние") == "quiet", "Проверки: за_час 0, quiet",
          f"checks {r5_dump(checks)}")

# ═════════════════════ Круг 5: девять объектов, пять связей ═════════════════════
# Спека-круг5.md §1.2–§3.3, план docs/plans/2026-11-26-live-map-round5.md, срез 1.
# Объекты и связи — данные таблицы live-map.yaml (ключи «объекты», «журналы_объектов»,
# «связи», «ждём»); стенд держит свою полную таблицу, чтобы порча судилась на ней, а
# боевая таблица — отдельным путём против своего реестра журналов.

R5_ORDER = ["owner", "shift", "tasks", "helpers", "checks", "merge", "release", "machine", "fuel"]
R5_LINK_IDS = ["word", "order", "change", "version", "alarm"]
# Поля старой карты частей: срез 7 убирает их из снимка — судится «ключа нет», не «пусто».
R5_OLD_KEYS = ("части", "рёбра", "внешние", "без_места")
R5_STAND_TABLE = {
    "ждём": {"объектов": 9, "связей": 5},
    "объекты": [
        {"id": "owner", "имя": "Владелец", "знак": "фигурка", "место": [1, 1], "подпись": "писем и ответов за час"},
        {"id": "shift", "имя": "Смена", "знак": "звезда", "место": [1, 2], "подпись": "толчков смене за час"},
        {"id": "tasks", "имя": "Задачи", "знак": "доска", "место": [1, 3], "подпись": "переходов статуса за час"},
        {"id": "helpers", "имя": "Помощники", "знак": "фигурки", "место": [2, 3], "подпись": "работают сейчас"},
        {"id": "checks", "имя": "Проверки", "знак": "щит", "место": [2, 2], "подпись": "прогонов ворот за час"},
        {"id": "merge", "имя": "Слияние в master", "знак": "воронка", "место": [2, 1], "подпись": "слито за час"},
        {"id": "release", "имя": "Выпуск и копии", "знак": "ракета", "место": [3, 1], "подпись": "выпусков за сутки"},
        {"id": "machine", "имя": "Машина", "знак": "стойка", "место": [3, 2], "подпись": "нагрузка из ядер"},
        {"id": "fuel", "имя": "Топливо", "знак": "шкала", "место": [3, 3], "подпись": "лимита подписки израсходовано"},
    ],
    "журналы_объектов": [
        {"журнал": "inbox", "события": ["inbox.received"], "объект": "owner"},
        {"журнал": "tg_out", "события": ["tg.sent"], "объект": "owner"},
        {"журнал": "gates", "события": ["gate.verdict"], "объект": "checks"},
        {"журнал": "merge-queue", "события": ["*"], "объект": "merge"},
        {"журнал": "вызовы-агентов", "события": ["*"], "объект": "helpers"},
    ],
    "связи": [
        {"id": "word", "имя": "Слово", "цвет": "#3b82f6", "отрезки": [["owner", "shift"], ["shift", "owner"]],
         "журналы": [{"журнал": "inbox", "события": ["inbox.received"]},
                     {"журнал": "tg_out", "события": ["tg.sent"]}]},
        {"id": "order", "имя": "Поручение", "цвет": "#7c5cff", "отрезки": [["shift", "tasks"], ["tasks", "helpers"]],
         "журналы": [{"журнал": "вызовы-агентов", "события": ["agent.launch"]}]},
        {"id": "change", "имя": "Правка", "цвет": "#22c55e",
         "отрезки": [["helpers", "checks"], ["checks", "merge"], ["merge", "release"]],
         "журналы": [{"журнал": "gates", "события": ["gate.verdict"]},
                     {"журнал": "merge-queue", "события": ["mq.слито", "mq.ворота"]}]},
        {"id": "version", "имя": "Версия", "цвет": "#ff5a1f", "отрезки": [["release", "tasks"]],
         "журналы": [{"журнал": "release-train", "события": ["train.step"]}]},
        {"id": "alarm", "имя": "Тревога", "цвет": "#ef4444", "отрезки": [["machine", "shift"], ["fuel", "shift"]],
         "журналы": [{"журнал": "тревоги-сторожей", "события": ["*"]}]},
    ],
}


def r5_table_journals(doc: dict) -> set:
    """Журналы, названные таблицей: рёбра, журналы объектов и журналы связей — разбором."""
    rows = list(doc.get("рёбра") or []) + list(doc.get("журналы_объектов") or [])
    rows += [j for link in doc.get("связи") or [] for j in link.get("журналы") or []]
    return {r.get("журнал") for r in rows}


def r5_stand(name: str, doc: dict) -> Stand:
    """Стенд, чей journals.yaml несёт все журналы таблицы doc из боевого реестра."""
    stand = Stand(name)
    live = live_journals().get("journals") or {}
    stand.journals.update({n: dict(live[n]) for n in r5_table_journals(doc) if n in live})
    stand.save_journals()
    return stand


def r5_claims(proc: subprocess.CompletedProcess) -> list[str]:
    return [line for line in proc.stdout.splitlines() if line.startswith("претензия:")]


def r5_object(snap: dict | None, object_id: str) -> dict:
    return next((o for o in (snap or {}).get("объекты") or [] if o.get("id") == object_id), {})


def r5_link(snap: dict | None, link_id: str) -> dict:
    return next((x for x in (snap or {}).get("связи") or [] if x.get("id") == link_id), {})


def case_r5_table() -> None:
    section("Круг 5, T1.1: таблица объектов и связей судима самотестом")
    live_doc = load_yaml(LIVE_EDGES) or {}
    stand = r5_stand("r5-table", live_doc)
    proc = stand.run("--selftest")
    check(proc.returncode == 0 and "объектов 9, связей 5" in proc.stdout and not r5_claims(proc),
          "боевая таблица: претензий 0, код 0, «объектов 9, связей 5»",
          f"самотест боевой таблицы — {why(proc)}; претензии {r5_claims(proc)}; "
          f"вывод {proc.stdout.strip()[-200:]!r}")

    stand = r5_stand("r5-table-stand", R5_STAND_TABLE)
    good = stand.root / "live-map-r5.yaml"
    Stand.write_yaml(good, R5_STAND_TABLE)
    proc = stand.run("--selftest", LIVE_MAP_EDGES=good)
    check(proc.returncode == 0 and "объектов 9, связей 5" in proc.stdout and not r5_claims(proc),
          "таблица стенда (9 объектов, 5 связей, журналы есть): претензий 0",
          f"самотест таблицы стенда — {why(proc)}; претензии {r5_claims(proc)}")

    def spoiled(title: str, change, wanted: str, only: bool = True) -> None:
        doc = json.loads(json.dumps(R5_STAND_TABLE, ensure_ascii=False))
        change(doc)
        path = stand.root / f"live-map-r5-{len(list(stand.root.glob('live-map-r5-*')))}.yaml"
        Stand.write_yaml(path, doc)
        result = stand.run("--selftest", LIVE_MAP_EDGES=path)
        claims = r5_claims(result)
        hit = [c for c in claims if wanted in c]
        check(result.returncode == 1 and hit and (len(claims) == 1 or not only),
              f"{title}: претензия «{wanted}», код 1",
              f"{title}: {why(result)}; претензии {claims}, ждали «{wanted}»{' одну' if only else ''}")

    # Сверка журнала связи с journals.yaml: самотест, что только считает строки, её не видит.
    spoiled("журнал связи не в реестре",
            lambda d: d["связи"][2]["журналы"].append({"журнал": "нет-такого", "события": ["x"]}),
            "журнала нет-такого нет")
    # Призрак в «к»: сверка только начала отрезка его пропускает.
    spoiled("конец отрезка не объект", lambda d: d["связи"][2]["отрезки"].__setitem__(1, ["checks", "ghost"]),
            "объекта ghost нет")
    spoiled("журнал объекта не в реестре",
            lambda d: d["журналы_объектов"].append({"журнал": "нет-объекта", "события": ["*"], "объект": "owner"}),
            "журнала нет-объекта нет")
    # Счёт — из «ждём» таблицы. Удалённый fuel тянет и претензию к отрезку fuel → shift.
    spoiled("объектов 8", lambda d: d["объекты"].pop(), "объектов 8, ждали 9", only=False)
    # Цвет связи — данные: без него или с цветом соседа страница снова рисует все одним.
    spoiled("цвет связи не #rrggbb", lambda d: d["связи"][1].__setitem__("цвет", "фиолетовый"),
            "связь order: цвет 'фиолетовый' не #rrggbb")
    spoiled("два одинаковых цвета", lambda d: d["связи"][1].__setitem__("цвет", "#3b82f6"),
            "цвет #3b82f6 у двух связей")
    spoiled("связей 4", lambda d: d["связи"].pop(3), "связей 4, ждали 5")
    # Таблица, потерявшая все четыре ключа, — не «старая таблица», а порча: самотест,
    # что судит счёт только при наличии ключа, здесь молчит.
    spoiled("таблица без «ждём», «объекты», «журналы_объектов», «связи»",
            lambda d: [d.pop(k) for k in ("ждём", "объекты", "журналы_объектов", "связи")],
            "объектов 0", only=False)


def case_r5_hour() -> None:
    section("Круг 5, T1.2: счётчик за час — минутные корзины в состоянии")
    stand = r5_stand("r5-hour", R5_STAND_TABLE)
    table = stand.root / "live-map-r5.yaml"
    Stand.write_yaml(table, R5_STAND_TABLE)
    stand.touch_all()
    now = now_local()
    stand.append("gates", [v1_row("scripts/gates.sh", "gate.verdict", at=now - dt.timedelta(minutes=minutes))
                           for minutes in (61, 30, 1)])
    for title, rows, extra, wanted in (
            ("холодный старт: −61 мин вне часа, −30 и −1 в счёте", [], {}, 2),
            ("второй снимок без новых строк — счёт из состояния, хвост не учтён дважды", [], {}, 2),
            ("новая строка «сейчас» — +1", [v1_row("scripts/gates.sh", "gate.verdict")], {}, 3),
            ("час 15 мин (LIVE_MAP_HOUR_S=900): корзина −30 мин выброшена", [], {"LIVE_MAP_HOUR_S": "900"}, 2)):
        stand.append("gates", rows)
        proc = stand.run("--один-снимок", LIVE_MAP_EDGES=table, **extra)
        snap = stand.snapshot() or {}
        got = r5_object(snap, "checks").get("за_час")
        link = r5_link(snap, "change").get("за_час")
        check(proc.returncode == 0 and got == wanted and link == wanted,
              f"{title}: checks.за_час == change.за_час == {wanted}",
              f"{title}: checks.за_час {got!r}, change.за_час {link!r}, ждали {wanted} ({why(proc)})")
    hour = stand.saved_state().get("hour") or {}
    buckets = (hour.get("объекты") or {}).get("checks") or {}
    check(set(hour) == {"объекты", "связи"} and sum(buckets.values()) == 2 and len(buckets) == 2,
          "состояние: hour.объекты.checks — две минутные корзины по одному событию",
          f"состояние hour {json.dumps(hour, ensure_ascii=False)[:300]}")


def case_r5_shape() -> None:
    section("Круг 5, T1.3: поля «объекты», «связи» и метки событий")
    live_doc = load_yaml(LIVE_EDGES) or {}
    stand = r5_stand("r5-shape", live_doc)
    live = live_journals().get("journals") or {}
    for name in ("merge-queue", "gates", "inbox"):
        if name in live:
            stand.journals[name] = dict(live[name])
    # Журнал, которого нет ни в одной таблице: имя только у стенда.
    stand.journals["probe-free"] = {**dict(live["gates"]), "file": "probe-free.jsonl"}
    stand.save_journals()
    stand.touch_all()
    stand.append("gates", [v1_row("scripts/gates.sh", "gate.verdict")])
    stand.append("inbox", [v1_row("scripts/tg-dispatcher.sh", "inbox.received"),
                           v1_row("scripts/tg-dispatcher.sh", "probe.unplaced")])
    stand.append("merge-queue", [v1_row("scripts/merge-queue.py", "mq.слито")])
    stand.append("probe-free", [v1_row("scripts/probe-free.sh", "probe.free")])
    proc = stand.run("--один-снимок")
    snap = stand.snapshot() or {}
    check(proc.returncode == 0 and snap, "снимок с событиями gates, inbox, merge-queue: код 0",
          f"снимок — {why(proc)}")
    ids = [o.get("id") for o in snap.get("объекты") or []]
    check(ids == R5_ORDER, "объекты — 9 в порядке круга (спека 1.2)", f"объекты {ids}, ждали {R5_ORDER}")
    links = snap.get("связи") or []
    segments = sum(len(x.get("отрезки") or []) for x in links)
    # 2 + 2 + 3 + 1 + 2 = 10 отрезков (спека 1.3, R5_STAND_TABLE).
    check([x.get("id") for x in links] == R5_LINK_IDS and segments == 10, "связи — 5 видов, 10 отрезков",
          f"связи {[x.get('id') for x in links]}, отрезков {segments}")
    by_event = {e.get("событие"): e for e in snap.get("события") or []}
    for event, obj, link in (("gate.verdict", "checks", "change"), ("inbox.received", "owner", "word"),
                             ("mq.слито", "merge", "change"), ("probe.unplaced", None, None),
                             ("probe.free", None, None)):
        ev = by_event.get(event) or {}
        check(event in by_event and ev.get("объект") == obj and ev.get("связь") == link,
              f"{event}: объект {obj}, связь {link}",
              f"{event}: {'нет в событиях' if event not in by_event else (ev.get('объект'), ev.get('связь'))}, "
              f"ждали ({obj}, {link})")
    checks, release = r5_object(snap, "checks"), r5_object(snap, "release")
    check(checks.get("за_час") == 1 and checks.get("состояние") == "active"
          and (checks.get("последнее") or {}).get("ts"),
          "checks: за_час 1, состояние active, «последнее» с ts",
          f"checks {json.dumps(checks, ensure_ascii=False)[:300]}")
    check(release.get("за_час") == 0 and release.get("состояние") == "quiet",
          "release без событий: за_час 0, quiet", f"release {json.dumps(release, ensure_ascii=False)[:300]}")
    size = len(json.dumps({"объекты": snap.get("объекты"), "связи": snap.get("связи")},
                          ensure_ascii=False).encode())
    check(snap.get("объекты") and size <= 8192, f"новые поля {size} ≤ 8 КиБ", f"новые поля {size} байт")
    fixture_keys(snap, "объекты")
    fixture_keys(snap, "связи")

    section("Круг 5, T1.3: объект и связь — по журналу И событию, первая подходящая строка")
    doc = json.loads(json.dumps(live_doc, ensure_ascii=False))
    if not doc.get("журналы_объектов") or not doc.get("связи"):
        path_bad(f"боевая таблица {LIVE_EDGES} без «журналы_объектов»/«связи» — подменную не из чего строить")
        return
    # Строки одного журнала gates с чужим событием стоят ПЕРВЫМИ: выбор по одному журналу
    # отдаст gate.verdict машине и слову.
    doc["журналы_объектов"].insert(0, {"журнал": "gates", "события": ["probe.other"], "объект": "machine"})
    word = next(x for x in doc["связи"] if x.get("id") == "word")
    word.setdefault("журналы", []).insert(0, {"журнал": "gates", "события": ["probe.other"]})
    swapped = stand.root / "live-map-swapped.yaml"
    Stand.write_yaml(swapped, doc)
    stand.append("gates", [v1_row("scripts/gates.sh", "gate.verdict"), v1_row("scripts/gates.sh", "probe.other")])
    proc = stand.run("--один-снимок", LIVE_MAP_EDGES=swapped)
    events_ = [e for e in (stand.snapshot() or {}).get("события") or [] if e.get("src") == "scripts/gates.sh"]
    marks = sorted({(e.get("событие"), e.get("объект"), e.get("связь")) for e in events_}, key=str)
    want = [("gate.verdict", "checks", "change"), ("probe.other", "machine", "word")]
    check(proc.returncode == 0 and marks == want, "gate.verdict → checks/change, probe.other → machine/word",
          f"метки событий gates {marks}, ждали {want} ({why(proc)})")


# ── Круг 5, срезы 2–3: данные объектов (план, Task 2.1–2.3, 3.1–3.4) ──
# Стенд — боевая таблица live-map.yaml (сборщик без LIVE_MAP_EDGES) и журналы из
# боевого реестра разбором: объект судится так, как его соберёт живой демон.
# Срез 2 и срез 3 — разные строители OBJECT_BUILDERS и разные случаи ниже.

def r5_live_stand(name: str, journals: tuple, conf: dict | None = None) -> Stand:
    """Стенд с журналами боевой таблицы и названными журналами; каждый файл журнала есть."""
    live_doc = load_yaml(LIVE_EDGES) or {}
    stand = Stand(name, conf=conf)
    live = live_journals().get("journals") or {}
    names = r5_table_journals(live_doc) | set(journals)
    stand.journals.update({n: dict(live[n]) for n in names if n in live})
    stand.save_journals()
    stand.touch_all()
    missing = [n for n in journals if n not in stand.journals]
    check(not missing, f"условие стенда {name}: журналы {list(journals)} есть в реестре",
          f"условие стенда {name}: нет в реестре {missing} — случай не судит")
    return stand


def r5_shot(stand: Stand, title: str, object_id: str) -> dict:
    proc = stand.run("--один-снимок", **getattr(stand, "doors", {}))
    obj = r5_object(stand.snapshot(), object_id)
    check(proc.returncode == 0 and obj, f"{title}: снимок, объект {object_id} есть",
          f"{title}: {why(proc)}; объекта {object_id} нет")
    return obj


def r5_dump(obj: dict) -> str:
    return json.dumps(obj, ensure_ascii=False)[:400]


def r5_has_line(obj: dict, pattern: str) -> bool:
    return any(re.fullmatch(pattern, line or "") for line in obj.get("строки") or [])


# ═══════════ срез 2: Владелец, Смена, Задачи ═══════════

def case_r5_owner() -> None:
    section("Круг 5, T2.1: Владелец — письма и ответы за час, «ждёт твоей кнопки»")
    stand = r5_live_stand("r5-owner", ("inbox", "tg_out", CONSENT_ASK, CONSENT_PRESS),
                          conf={"CONSENT_BUTTON_TTL_MIN": "15"})
    now = now_local()
    ago = lambda **kw: now - dt.timedelta(**kw)  # noqa: E731
    ask = lambda nonce, minutes: v1_row(  # noqa: E731
        "scripts/ask-consent.py", "consent.request", at=ago(minutes=minutes),
        data={"nonce": nonce, "вид": "удаление", "цель": f"предмет {nonce}", "почему": "проба"})
    press = lambda event, nonce, minutes: v1_row(  # noqa: E731
        "scripts/lib/consent_buttons.py", event, at=ago(minutes=minutes), data={"nonce": nonce})
    # Срок кнопки вида «удаление» — 15 мин: C (−30 мин) просрочен, A и B живы.
    stand.append(CONSENT_ASK, [ask("r5-c", 30), ask("r5-a", 10), ask("r5-b", 8)])
    stand.append(CONSENT_PRESS, [press("consent.yes", "r5-a", 5)])
    # Письмо −70 мин — вне часа; за час два письма и один ответ.
    stand.append("inbox", [v1_row("scripts/tg-dispatcher.sh", "inbox.received", at=ago(minutes=m))
                           for m in (70, 20, 3)])
    stand.append("tg_out", [v1_row("scripts/tg_send.sh", "tg.sent", at=ago(minutes=6))])
    owner = r5_shot(stand, "A отвечен, C просрочен, B ждёт", "owner")
    check(owner.get("плашка") == "ждёт твоей кнопки: 1" and owner.get("состояние") == "waiting",
          "ответ по A и просроченный C не в счёте: плашка «ждёт твоей кнопки: 1», состояние waiting",
          f"owner {r5_dump(owner)}")
    check(owner.get("число") == 3, "число = inbox.received + tg.sent за час = 3 (письмо −70 мин и consent.* не в счёте)",
          f"owner.число {owner.get('число')!r}, ждали 3")
    check(r5_has_line(owner, r"последнее письмо [34] мин назад"), "строка «последнее письмо 3 мин назад»",
          f"owner.строки {owner.get('строки')!r}")
    check(r5_has_line(owner, r"последний ответ [67] мин назад"), "строка «последний ответ 6 мин назад»",
          f"owner.строки {owner.get('строки')!r}")
    stand.append(CONSENT_PRESS, [press("consent.no", "r5-b", 0)])
    owner = r5_shot(stand, "B отвечен «нет»", "owner")
    check(owner.get("плашка") is None and owner.get("состояние") == "owner",
          "все вопросы закрыты: плашки нет, состояние owner",
          f"owner {r5_dump(owner)}")


R5_S1 = "s1aaaaaa-0000-4000-8000-000000000001"
R5_S2 = "s2bbbbbb-0000-4000-8000-000000000002"
R5_S3 = "s3cccccc-0000-4000-8000-000000000003"


def warden_row(event: str, session: str, at: dt.datetime) -> dict:
    """Строка rotation.jsonl в формате session-warden.sh (не v1): ts, event, session, detail."""
    return {"ts": at.isoformat(timespec="seconds"), "event": event, "session": session, "detail": "проба"}


def case_r5_shift() -> None:
    section("Круг 5, T2.2: Смена — сессия из ведущих событий, замена, режим, молчание")
    stand = r5_live_stand("r5-shift", ("rotation", "режим-скорости", "доставка", "tg_out"))
    now = now_local().replace(microsecond=0)
    ago = lambda **kw: now - dt.timedelta(**kw)  # noqa: E731
    s2_start = ago(minutes=35)
    stand.append("rotation", [
        warden_row("speed_kick", R5_S1, ago(minutes=90)),
        warden_row("agent_restarted", R5_S1, ago(minutes=40)),
        warden_row("speed_kick", R5_S2, s2_start),
        # Строка замены другой сессии (её сборщик хранит) — не смена, пока та не дала ведущего события.
        warden_row("work_resumed", R5_S3, ago(minutes=6)),
        # Чужой флаг пишет хук другой сессии: последняя строка журнала — не смена.
        warden_row("rotation_flag_foreign", R5_S3, ago(minutes=5))])
    mode = "harness/demons/speed_mode.py"
    # Поля — как в живом режим-скорости.jsonl 26.11: mode.change несёт числа,
    # имя режима и задач — у mode.decision.
    stand.append("режим-скорости", [
        v1_row(mode, "mode.decision", at=ago(minutes=50), data={"выбранный": "low", "выбранный_задач": 1}),
        v1_row(mode, "mode.change", at=ago(minutes=25), data={"было": 1, "стало": 3}),
        v1_row(mode, "mode.decision", at=ago(minutes=20), data={"выбранный": "medium", "выбранный_задач": 3})])
    stand.append("доставка", [v1_row("scripts/lib/pane.sh", "delivery.kick_sent", at=ago(minutes=10))])
    stand.append("tg_out", [v1_row("scripts/tg_send.sh", "tg.sent", at=ago(minutes=45))])

    shift = r5_shot(stand, "смена S2 работает", "shift")
    inside = shift.get("внутри") or {}
    started = inside.get("с")
    same_start = isinstance(started, str) and abs((dt.datetime.fromisoformat(started) - s2_start).total_seconds()) < 1
    check(inside.get("сессия") == R5_S2 and same_start,
          "сессия — S2 из ведущих событий (чужой флаг S3 не смена), «с» — первая строка S2",
          f"shift.внутри сессия {inside.get('сессия')!r} с {started!r}, ждали {R5_S2} с {s2_start.isoformat()}")
    # Начало вчера (первые 35 мин после полуночи) сборщик пишет с датой — ожидание по тому же правилу.
    stamp = "%H:%M" if s2_start.date() == now.date() else "%d.%m %H:%M"
    want_shift = f"смена {R5_S2[:8]} с {s2_start.strftime(stamp)}"
    check(want_shift in (shift.get("строки") or []), f"строка «{want_shift}»", f"shift.строки {shift.get('строки')!r}")
    check(inside.get("режим") == "medium" and "режим: medium, задач 3" in (shift.get("строки") or []),
          "режим — из последнего mode.decision: внутри.режим medium, строка «режим: medium, задач 3»",
          f"shift.внутри.режим {inside.get('режим')!r}, строки {shift.get('строки')!r}")
    check(r5_has_line(shift, r"последний толчок 1[01] мин назад"),
          "последний толчок — delivery.kick_sent −10 мин, новее speed_kick −35",
          f"shift.строки {shift.get('строки')!r}")
    check(shift.get("число") == 2, "число — толчков за час: speed_kick −35 и delivery.kick_sent −10 = 2",
          f"shift.число {shift.get('число')!r}, ждали 2")
    check(inside.get("замена") is False and shift.get("состояние") == "active",
          "замены нет, молчания нет (pulse/silence_kick не было): замена false, состояние active",
          f"shift {r5_dump(shift)}")

    stand.append("rotation", [warden_row("rotation_flag_set", R5_S2, ago(minutes=3))])
    shift = r5_shot(stand, "флаг ротации новее agent_restarted", "shift")
    check((shift.get("внутри") or {}).get("замена") is True and shift.get("состояние") == "waiting",
          "rotation_flag_set новее agent_restarted: замена true, состояние waiting",
          f"shift {r5_dump(shift)}")

    stand.append("rotation", [warden_row("work_resumed", R5_S2, ago(minutes=2)),
                              warden_row("pulse_kick", R5_S2, ago(minutes=1))])
    shift = r5_shot(stand, "pulse_kick −1 мин, последний tg.sent −45 мин", "shift")
    check(shift.get("состояние") == "error" and (shift.get("внутри") or {}).get("замена") is False,
          "толчок новее ответа владельцу больше чем на 30 мин: состояние error (work_resumed снял замену)",
          f"shift {r5_dump(shift)}")
    check(shift.get("число") == 3, "pulse_kick — третий толчок за час", f"shift.число {shift.get('число')!r}, ждали 3")

    stand.append("tg_out", [v1_row("scripts/tg_send.sh", "tg.sent", at=now_local() - dt.timedelta(seconds=30))])
    shift = r5_shot(stand, "ответ владельцу после толчка", "shift")
    check(shift.get("состояние") == "active", "tg.sent после pulse_kick — смена не молчит: состояние active",
          f"shift {r5_dump(shift)}")


# ── Смена из реестра живых сессий Claude (ревью срезов 4–6, находка «смена 4697aede») ──
# 28.11 warden слал silence_kick отставной 4697aede (процесс жив) за 10 мин до pulse_kick
# живой add93d7b: Смена эти 10 мин показывала отставную и сбрасывала «с». Договор: сессия
# Смены — сессия главной панели по реестру Claude (agent_processes.session_of_tmux(
# TMUX_SESSION), тот же судья, что у warden); реестр молчит — последнее ведущее событие.
# Блок Смены строится только из строк этой сессии: событие отставной его не меняет.
R5_RETIRED = "4697aede-0000-4000-8000-00000000000a"
R5_SUCCESSOR = "add93d7b-0000-4000-8000-00000000000b"
R5_DEAD = "dead0000-0000-4000-8000-00000000000c"
R5_RETIRED_RATES = {"seven_day": {"used_percentage": 97, "resets_at": int(time.time()) + 3 * 86400}}


def claude_registry(stand: Stand, now: dt.datetime, live: bool = True) -> dict:
    """Свои /proc, реестр сессий Claude и заглушка tmux стенда → двери окружения сборщика.
    Панель «agent» — преемник (pid 501 под корнем 500), «agent-old-1» — отставная (601 под 600),
    обе живы; запись 701 — свежайшая, но процесса нет. live=False — реестр пуст, tmux молчит."""
    root = stand.root / "claude"
    proc, sessions, bin_ = root / "proc", root / "sessions", root / "bin"
    for directory in (proc, sessions, bin_):
        directory.mkdir(parents=True, exist_ok=True)
    started = lambda minutes: int((now - dt.timedelta(minutes=minutes)).timestamp() * 1000)  # noqa: E731
    for pid, ppid in ((500, 1), (501, 500), (600, 1), (601, 600)):
        (proc / str(pid)).mkdir(exist_ok=True)
        (proc / str(pid) / "status").write_text(f"PPid:\t{ppid}\nUid:\t{os.getuid()}\t0\t0\t0\n", encoding="utf-8")
        (proc / str(pid) / "comm").write_text("claude\n" if pid % 100 else "bash\n", encoding="utf-8")
    records = {501: (R5_SUCCESSOR, started(12.5), "agent:@2.%2"), 601: (R5_RETIRED, started(95.5), "agent:@0.%0"),
               701: (R5_DEAD, started(1.5), "agent:@3.%3")}
    for pid, (sid, at, pane) in records.items() if live else ():
        (sessions / f"{pid}.json").write_text(json.dumps(
            {"pid": pid, "sessionId": sid, "cwd": str(stand.root), "startedAt": at, "kind": "interactive",
             "tmux": pane, "status": "busy"}), encoding="utf-8")
    stub = bin_ / "tmux"
    answer = 'case "$*" in *"=agent:"*) echo 500;; *"=agent-old-1:"*) echo 600;; esac' if live else "exit 1"
    stub.write_text(f"#!/bin/sh\n{answer}\n", encoding="utf-8")
    stub.chmod(0o755)
    return {"PATH": f"{bin_}:{os.environ.get('PATH', '')}", "AGENT_PROC_ROOT": str(proc),
            "CLAUDE_SESSIONS_DIR": str(sessions), "TMUX_SESSION": "agent"}


def shift_session_stand(name: str, now: dt.datetime, retired_kick: bool, live: bool = True) -> tuple:
    """Отставная толкала смену до ротации; преемник поднят 12,5 мин назад. Минуты — с половиной:
    «N мин назад» двух стендов не расходятся на границе минуты."""
    stand = r5_live_stand(name, ("rotation", "tg_out"), conf={"TMUX_SESSION": "agent"})
    ago = lambda minutes: now - dt.timedelta(minutes=minutes)  # noqa: E731
    rows = [warden_row("speed_kick", R5_RETIRED, ago(95.5)), warden_row("pulse_kick", R5_RETIRED, ago(60.5)),
            warden_row("speed_kick", R5_SUCCESSOR, ago(12.5))]
    if retired_kick:
        rows.append(warden_row("silence_kick", R5_RETIRED, ago(2.5)))
    stand.append("rotation", rows)
    stand.append("tg_out", [v1_row("scripts/tg_send.sh", "tg.sent", at=ago(50.5))])
    return stand, claude_registry(stand, now, live)


def shift_shot(stand: Stand, doors: dict, title: str) -> dict:
    proc = stand.run("--один-снимок", **doors)
    shift = r5_object(stand.snapshot(), "shift")
    check(proc.returncode == 0 and shift, f"{title}: снимок, объект shift есть", f"{title}: {why(proc)}")
    return shift


def case_r5_shift_session() -> None:
    section("Смена: сессия — из реестра живых сессий Claude; толчок отставной блок не меняет")
    now = now_local().replace(microsecond=0)
    stand, doors = shift_session_stand("r5-shift-retired", now, retired_kick=True)
    shift = shift_shot(stand, doors, "silence_kick отставной −2,5 мин")
    inside = shift.get("внутри") or {}
    started = inside.get("с")
    begun = now - dt.timedelta(minutes=12.5)
    same_start = isinstance(started, str) and abs((dt.datetime.fromisoformat(started) - begun).total_seconds()) < 1
    check(inside.get("сессия") == R5_SUCCESSOR,
          "сессия Смены — преемник главной панели по реестру, не отставная с более свежим толчком",
          f"shift.внутри.сессия {inside.get('сессия')!r}, ждали {R5_SUCCESSOR} (отставная {R5_RETIRED})")
    check(same_start, "«с» — первая строка преемника, а не отставной",
          f"shift.внутри.с {started!r}, ждали {begun.isoformat()}")
    want = f"смена {R5_SUCCESSOR[:8]} с {begun.strftime('%H:%M')}"
    check(want in (shift.get("строки") or []), f"строка «{want}»", f"shift.строки {shift.get('строки')!r}")
    # Толчки rotation лежат в корзине сессии: «последнее» без неё — пусто или чужое.
    last = (shift.get("последнее") or {}).get("ts")
    check(isinstance(last, str) and abs((dt.datetime.fromisoformat(last) - begun).total_seconds()) < 1,
          "«последнее» Смены — толчок преемника из корзины его сессии",
          f"shift.последнее {shift.get('последнее')!r}, ждали ts {begun.isoformat()}")
    check(shift.get("состояние") == "active",
          "silence_kick отставной не красит Смену в «молчит»: у преемника толчков молчания нет",
          f"shift {r5_dump(shift)}")
    calm, calm_doors = shift_session_stand("r5-shift-calm", now, retired_kick=False)
    calm_shift = shift_shot(calm, calm_doors, "тот же журнал без толчка отставной")
    differ = sorted(k for k in set(shift) | set(calm_shift) if shift.get(k) != calm_shift.get(k))
    check(shift and calm_shift and not differ, "толчок отставной не меняет блок Смены ни в одном поле",
          f"поля расходятся: {differ}; с толчком {r5_dump(shift)}; без {r5_dump(calm_shift)}")

    quiet, quiet_doors = shift_session_stand("r5-shift-no-registry", now, retired_kick=True, live=False)
    fallback = shift_shot(quiet, quiet_doors, "реестр пуст, tmux молчит")
    check((fallback.get("внутри") or {}).get("сессия") == R5_RETIRED,
          "реестр молчит — сессия по последнему ведущему событию (как до реестра)",
          f"shift.внутри.сессия {(fallback.get('внутри') or {}).get('сессия')!r}, ждали {R5_RETIRED}")


R5_CARDS = (("hr.r5-a", "plan"), ("hr.r5-b", "wip"), ("hr.r5-c", "test"), ("hr.r5-d", "принято"))


def write_cards(stand: Stand, statuses: dict) -> None:
    stand.write_yaml(stand.devmap, {"version": 1, "lines": [{"id": "hr", "tasks": [
        {"id": card, "status": statuses[card], "title": f"Карточка {card[-1].upper()}"} for card, _ in R5_CARDS]}]})


def case_r5_tasks() -> None:
    section("Круг 5, T2.3: Задачи — счёт по статусам и переходы между запусками")
    stand = r5_live_stand("r5-tasks", ())
    first = dict(R5_CARDS)
    write_cards(stand, first)
    want = {"plan": 1, "wip": 1, "test": 1, "done": 0, "беклог": 0, "прочее": 1}
    tasks = r5_shot(stand, "первый запуск", "tasks")
    statuses = (tasks.get("внутри") or {}).get("статусы")
    check(statuses == want and tasks.get("за_час") == 0 and tasks.get("состояние") == "quiet",
          "первый запуск: статусы {plan 1, wip 1, test 1, done 0, беклог 0, прочее 1}, переходов 0, quiet",
          f"tasks.внутри.статусы {statuses!r}, за_час {tasks.get('за_час')!r}, состояние {tasks.get('состояние')!r}")
    check((tasks.get("строки") or [])[:2] == ["в работе 1 · ждут проверки 1 · план 1", "беклог 0"],
          "строки «в работе 1 · ждут проверки 1 · план 1», «беклог 0»", f"tasks.строки {tasks.get('строки')!r}")
    # Обмен A↔B: счёт по статусам тот же — переходы видны только разностью {id: статус}.
    write_cards(stand, {**first, "hr.r5-a": "wip", "hr.r5-b": "plan"})
    tasks = r5_shot(stand, "второй запуск после обмена A↔B", "tasks")
    statuses = (tasks.get("внутри") or {}).get("статусы")
    check(statuses == want, "после обмена A plan→wip, B wip→plan счёт статусов прежний",
          f"tasks.внутри.статусы {statuses!r}")
    check(tasks.get("за_час") == 2 and tasks.get("число") == 2 and tasks.get("состояние") == "active",
          "переходов за час 2 (новый процесс помнит статусы из состояния), состояние active",
          f"tasks за_час {tasks.get('за_час')!r}, число {tasks.get('число')!r}, состояние {tasks.get('состояние')!r}")
    moves = [e for e in (stand.snapshot() or {}).get("события") or [] if e.get("событие") == "task.move"]
    phrases = {e.get("фраза") for e in moves}
    check({"hr.r5-a: план → в работе", "Карточка A: план → в работе"} & phrases and len(moves) == 2,
          "в событиях два task.move, у A — «A: план → в работе»",
          f"task.move {[(e.get('фраза'), e.get('объект')) for e in moves]}")
    check(moves and all(e.get("объект") == "tasks" for e in moves), "task.move — вспышка объекта tasks",
          f"объекты task.move {[e.get('объект') for e in moves]}")


# ═══════════ срез 3: Помощники, Проверки, Слияние, Выпуск ═══════════

def case_r5_helpers() -> None:
    section("Круг 5, T3.1: Помощники — работают сейчас, дерево от Смены")
    stand = r5_live_stand("r5-helpers", ("вызовы-агентов",))
    stand.write_yaml(stand.devmap, {"version": 1, "lines": [{"id": "hr", "tasks": [
        {"id": "hr.r5-help", "status": "wip", "title": "Помощь"}]}]})
    now = now_local()
    ago = lambda **kw: now - dt.timedelta(**kw)  # noqa: E731
    stand.append("вызовы-агентов", [
        # Q — запуск вне часа, закончил: его ребёнок Z не теряется, а висит под Сменой.
        launch_row("toolu_q", "hr.r5-help", ago(minutes=90)),
        v1_row("scripts/hooks/agent_finish_log.py", "agent.finish", at=ago(minutes=70), task="hr.r5-help",
               data={"вызов": "toolu_q"}),
        launch_row("toolu_x", "hr.r5-help", ago(minutes=20)),
        launch_row("toolu_y", "hr.r5-help", ago(minutes=15), родитель="toolu_x"),
        launch_row("toolu_z", "hr.r5-help", ago(minutes=10), родитель="toolu_q")])
    helpers = r5_shot(stand, "X, Y от X, Z от закончившего Q", "helpers")
    check(helpers.get("число") == 3 and helpers.get("состояние") == "active",
          "работают сейчас 3 (Q закончил), состояние active", f"helpers {r5_dump(helpers)}")
    check(helpers.get("за_час") == 3, "запусков за час 3 (запуск Q −90 мин вне часа)",
          f"helpers.за_час {helpers.get('за_час')!r}")
    tree = {n.get("вызов"): n for n in (helpers.get("внутри") or {}).get("дерево") or []}
    check(set(tree) == {"toolu_x", "toolu_y", "toolu_z"}, "в дереве X, Y, Z", f"дерево {sorted(tree)}")
    x, y, z = (tree.get(c) or {} for c in ("toolu_x", "toolu_y", "toolu_z"))
    check(x.get("родитель") == "shift" and not x.get("пометка"), "X без родителя — ребёнок Смены (shift)",
          f"X {x}")
    check(y.get("родитель") == "toolu_x", "Y — под X", f"Y {y}")
    check(z.get("родитель") == "shift" and z.get("пометка") == "родитель закончил",
          "Z, чей родитель Q закончил, — под shift с пометкой «родитель закончил»", f"Z {z}")
    check(x.get("этап") == "пробы" and x.get("модель") == "sonnet", "узел дерева несёт этап и модель",
          f"X {x}")
    check(helpers.get("строки") == ["Помощь — пробы, sonnet ×3"],
          "строки — по задаче без строки счёта (число крупно): «Помощь — пробы, sonnet ×3»",
          f"helpers.строки {helpers.get('строки')!r}")
    agents = (stand.snapshot() or {}).get("исполнители") or []
    check(len(agents) == 3, "старое поле «исполнители» остаётся (3)", f"исполнителей {len(agents)}")


def gate_row(verdict: str) -> dict:
    """Строка gates.jsonl в формате pre-commit-gate.sh: исход — из verdict через outcome_map."""
    return {"ts": iso(now_local()), "gate": "pre-commit", "head": "0000000", "staged": 1,
            "verdict": verdict, "failed": "" if verdict == "pass" else "проба", "secs": 1}


def case_r5_checks() -> None:
    section("Круг 5, T3.2: Проверки — зелёные и красные ворота, отказы сторожа")
    stand = r5_live_stand("r5-checks", ("gates", "guard"))
    stand.append("gates", [gate_row("pass"), gate_row("pass")])
    checks = r5_shot(stand, "два зелёных прогона", "checks")
    check(checks.get("состояние") == "active" and checks.get("число") == 2
          and r5_has_line(checks, r"за час 2 зел\S*, 0 красн\S*"),
          "pass ×2: active, число 2, «за час 2 зелёных, 0 красных»", f"checks {r5_dump(checks)}")
    stand.append("guard", [{"ts": iso(now_local()), "verdict": "deny", "rule": "проба", "argv0": "rm"}])
    checks = r5_shot(stand, "плюс отказ сторожа", "checks")
    check(checks.get("состояние") == "waiting" and r5_has_line(checks, r"сторож отказал 1 раз"),
          "отказ сторожа — по правилу, не сбой: waiting, «сторож отказал 1 раз»", f"checks {r5_dump(checks)}")
    check(checks.get("число") == 2, "число — прогонов ворот, отказ сторожа не прогон: 2",
          f"checks.число {checks.get('число')!r}")
    stand.append("gates", [gate_row("fail")])
    checks = r5_shot(stand, "плюс красные ворота", "checks")
    check(checks.get("состояние") == "error" and r5_has_line(checks, r"за час 2 зел\S*, 1 красн\S*"),
          "fail ворот (исход refused) — красный: error, «за час 2 зелёных, 1 красных»",
          f"checks {r5_dump(checks)}")


def queue_files(stand: Stand, files: dict) -> None:
    for folder in ("заявки", "взяты", "держатся"):
        (stand.log / "merge-queue" / folder).mkdir(parents=True, exist_ok=True)
    for folder, names in files.items():
        for name in names:
            (stand.log / "merge-queue" / folder / f"{name}.json").write_text("{}", encoding="utf-8")


def mq_row(event: str, outcome: str, result: str, minutes: float) -> dict:
    return v1_row("scripts/merge-queue.py", event, outcome=outcome,
                  at=now_local() - dt.timedelta(minutes=minutes), data={"итог": result})


def case_r5_merge() -> None:
    section("Круг 5, T3.3: Слияние — очередь из каталогов, отказ из data.итог")
    stand = r5_live_stand("r5-merge", ("merge-queue",))
    queue_files(stand, {"заявки": ["1", "2"], "взяты": ["3"], "держатся": ["4"]})
    # Имя события и итог разные: итог отказа берётся из data.итог.
    stand.append("merge-queue", [mq_row("mq.слито", "ok", "слито", 20),
                                 mq_row("mq.ворота", "error", "пакет разошёлся", 10)])
    merge = r5_shot(stand, "очередь 2+1, держится 1, отказ за час", "merge")
    inside = merge.get("внутри") or {}
    check(inside.get("очередь") == 3 and inside.get("держится") == 1,
          "внутри.очередь 3 (заявки и взятая), держится 1", f"merge.внутри {inside!r}")
    check(merge.get("состояние") == "error" and merge.get("число") == 1,
          "отказ за час: состояние error; число — слито за час 1", f"merge {r5_dump(merge)}")
    check(r5_has_line(merge, r"последний отказ: пакет разошёлся,? (— )?1[01] мин назад"),
          "строка «последний отказ: пакет разошёлся 10 мин назад» — итог из data.итог",
          f"merge.строки {merge.get('строки')!r}")
    check("в очереди 3, держится 1" in (merge.get("строки") or []), "строка «в очереди 3, держится 1»",
          f"merge.строки {merge.get('строки')!r}")

    stand = r5_live_stand("r5-merge-wait", ("merge-queue",))
    queue_files(stand, {"заявки": ["1"]})
    stand.append("merge-queue", [mq_row("mq.слито", "ok", "слито", 5)])
    merge = r5_shot(stand, "очередь не пуста, отказа нет", "merge")
    check(merge.get("состояние") == "waiting", "без отказа за час, очередь 1: waiting", f"merge {r5_dump(merge)}")

    stand = r5_live_stand("r5-merge-done", ("merge-queue",))
    queue_files(stand, {})
    stand.append("merge-queue", [mq_row("mq.слито", "ok", "слито", 5)])
    merge = r5_shot(stand, "очередь пуста, слито", "merge")
    check(merge.get("состояние") == "active" and (merge.get("внутри") or {}).get("очередь") == 0,
          "пустая очередь и mq.слито: active, очередь 0", f"merge {r5_dump(merge)}")


def release_stand(name: str) -> Stand:
    stand = r5_live_stand(name, (TRAIN,), conf={"EVOLUTION_STATE_SUBDIR": "evolution-net"})
    net = stand.state / "evolution-net"
    net.mkdir(parents=True, exist_ok=True)
    (net / "evolution-net.json").write_text(json.dumps({
        "keys": {"SHA256:a": {"copy": "sample-35"}, "SHA256:b": {"copy": "sample-29"}},
        "accepted": {}, "carded": {"находки/sample-35/2026-11-20-b.md": "1", "находки/sample-29/2026-11-10-c.md": "2"},
    }, ensure_ascii=False), encoding="utf-8")
    return stand


def case_r5_release() -> None:
    section("Круг 5, T3.4: Выпуск и копии — выпуски за сутки, сеть копий")
    stand = release_stand("r5-release")
    now = now_local()
    stand.append(TRAIN, [
        v1_row("scripts/publish.sh", "train.step", at=now - dt.timedelta(hours=2),
               data={"состояние": "выпущен", "тег": "v9.9.9"}),
        # Шаг поезда без выпуска — не выпуск.
        v1_row("scripts/publish.sh", "train.step", outcome="refused", at=now - dt.timedelta(hours=1),
               data={"состояние": "красный выбор"})])
    release = r5_shot(stand, "выпуск v9.9.9 −2 ч и красный шаг −1 ч", "release")
    check(release.get("состояние") == "release" and release.get("число") == 1,
          "выпуск за сутки: состояние release, число 1 (шаг «красный выбор» не выпуск)", f"release {r5_dump(release)}")
    check("выпуск v9.9.9 — 2 ч назад" in (release.get("строки") or []), "строка «выпуск v9.9.9 — 2 ч назад»",
          f"release.строки {release.get('строки')!r}")
    check(r5_has_line(release, r".*sample-35.*20\.11.*"), "строка сети копий: sample-35 — письмо 20.11",
          f"release.строки {release.get('строки')!r}")

    stand = release_stand("r5-release-quiet")
    release = r5_shot(stand, "выпусков за сутки нет", "release")
    check(release.get("состояние") == "quiet" and release.get("число") == 0,
          "без выпуска: quiet, число 0", f"release {r5_dump(release)}")
    check(r5_has_line(release, r".*sample-35.*20\.11.*"), "строка сети копий остаётся без выпуска",
          f"release.строки {release.get('строки')!r}")

    # Шаг поезда без выпуска: у части release (publish.sh → release.publish) есть последнее
    # событие за сутки, а выпуска нет — так на живой машине почти всегда.
    stand = release_stand("r5-release-step-only")
    stand.write_yaml(stand.mechanisms, {"механизмы": STAND_MECHANISMS + [
        {"файл": "scripts/publish.sh", "элемент": "release.publish"}]})
    stand.append(TRAIN, [v1_row("scripts/publish.sh", "train.step", outcome="refused",
                                at=now_local() - dt.timedelta(hours=1), data={"состояние": "красный выбор"})])
    release = r5_shot(stand, "только красный шаг поезда −1 ч", "release")
    check(release.get("состояние") == "quiet" and release.get("число") == 0,
          "шаг без выпуска: снимок собран, quiet, число 0", f"release {r5_dump(release)}")

    # Ревью С1 П-6: карта читает то же место, что пишет evolution-net.py. STATE_DIR копии
    # root-овый — состояние сети в $PANEL_STATE_DIR/agent-state/<ключ>; читай карта прежнее
    # место, панель показывала бы «писем не было» при живой сети.
    stand = release_stand("r5-release-agent-state")
    home = stand.panel / "agent-state"
    home.mkdir(mode=0o700, parents=True)
    (stand.state / "evolution-net").rename(home / "evolution-net")
    stand.state.chmod(0o555)
    try:
        release = r5_shot(stand, "STATE_DIR только на чтение, сеть в agent-state", "release")
    finally:
        stand.state.chmod(0o755)
    check(r5_has_line(release, r".*sample-35.*20\.11.*"), "STATE_DIR только на чтение: сеть копий читается из agent-state",
          f"release.строки {release.get('строки')!r}")


# ═══════════ срез 4: Машина и Топливо ═══════════
# Нагрузка подаётся дверью LIVE_MAP_LOADAVG (файл в формате /proc/loadavg): живая
# нагрузка машины пробы плавает, и состояние Машины судилось бы по случаю.

R5_PERIODS = "alpha:10 beta:10 gamma:10 delta:10"  # минуты, как HEARTBEAT_PERIODS
CORES = os.cpu_count() or 1


def machine_stand(name: str, load1: float, ages_min: dict, conf: dict | None = None) -> Stand:
    """Сторожа alpha…delta с периодом 10 мин: метка — файл HEARTBEAT_DIR/<имя> с mtime ages_min назад."""
    loadavg = TMP / name / "loadavg"
    stand = r5_live_stand(name, ("runner", "тревоги-сторожей"), conf={
        "HEARTBEAT_PERIODS": R5_PERIODS, "LIVE_MAP_LOADAVG": str(loadavg), "REMOTE_RUNNER": "", **(conf or {})})
    loadavg.write_text(f"{load1:.2f} 0.50 0.40 1/100 999\n", encoding="utf-8")
    moment = time.time()
    for mark, minutes in ages_min.items():
        path = stand.heartbeat / mark
        path.touch()
        os.utime(path, (moment - minutes * 60, moment - minutes * 60))
    return stand


def human_load(load1: float) -> str:
    return f"{load1:.1f}".replace(".", ",") + f" из {CORES}"


FRESH = {"alpha": 1, "beta": 1, "gamma": 1, "delta": 1}


def case_r5_watchers() -> None:
    section("Круг 5, T4.1: Машина — нагрузка, места, сторожа по HEARTBEAT_PERIODS × 2")
    # beta −25 мин при периоде 10 — молчит; gamma метки нет — молчит; delta −15 мин — жив (порог 20).
    stand = machine_stand("r5-machine-silent", 0.1, {"alpha": 1, "beta": 25, "delta": 15})
    machine = r5_shot(stand, "beta старая, gamma нет, delta −15 мин", "machine")
    watch = (machine.get("внутри") or {}).get("сторожа")
    check(watch == {"живы": 2, "молчат": ["beta", "gamma"]},
          "внутри.сторожа {живы 2, молчат [beta, gamma]}: метки нет — молчит, −15 мин при периоде 10 — жив",
          f"machine.внутри.сторожа {watch!r}")
    check(machine.get("состояние") == "error", "молчит сторож — состояние error",
          f"machine.состояние {machine.get('состояние')!r}")
    want = ["места 0/4", "сторожа: 2 живы, 2 молчат (beta, gamma)", "runner: выключен"]
    check(machine.get("строки") == want, f"строки {want}", f"machine.строки {machine.get('строки')!r}")
    check(machine.get("число") == human_load(0.1), f"число — нагрузка «{human_load(0.1)}»",
          f"machine.число {machine.get('число')!r}")

    stand = machine_stand("r5-machine-calm", 0.6 * CORES, FRESH)
    machine = r5_shot(stand, "все свежие, нагрузка 0,6 ядер", "machine")
    check(machine.get("состояние") == "active" and (machine.get("внутри") or {}).get("сторожа")
          == {"живы": 4, "молчат": []},
          "все метки свежие, нагрузка ≤ 0,7 ядер, места свободны: active, живы 4",
          f"machine {r5_dump(machine)}")
    check("сторожа: 4 живы, молчащих нет" in (machine.get("строки") or []), "строка «сторожа: 4 живы, молчащих нет»",
          f"machine.строки {machine.get('строки')!r}")

    stand = machine_stand("r5-machine-busy", 0.8 * CORES, FRESH)
    machine = r5_shot(stand, "нагрузка 0,8 ядер", "machine")
    check(machine.get("состояние") == "waiting", "нагрузка > 0,7 ядер, но ≤ ядер: waiting",
          f"machine.состояние {machine.get('состояние')!r}, число {machine.get('число')!r}")

    stand = machine_stand("r5-machine-hot", CORES + 1, FRESH)
    machine = r5_shot(stand, "нагрузка больше ядер", "machine")
    check(machine.get("состояние") == "error", "нагрузка > ядер: error",
          f"machine.состояние {machine.get('состояние')!r}, число {machine.get('число')!r}")

    stand = machine_stand("r5-machine-seats", 0.1, FRESH)
    held = []
    try:
        for slot in range(1, 5):
            fh = open(stand.log / "heavy-slots" / f"{slot}.lock", "a")
            fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
            held.append(fh)
        machine = r5_shot(stand, "все четыре места заняты", "machine")
    finally:
        for fh in held:
            fh.close()
    check(machine.get("состояние") == "waiting" and "места 4/4" in (machine.get("строки") or []),
          "все места заняты при малой нагрузке: waiting, строка «места 4/4»", f"machine {r5_dump(machine)}")


def runner_row(minutes: float, reason: str) -> dict:
    return v1_row("scripts/remote-run.py", "runner.fallback", outcome="skipped",
                  at=now_local() - dt.timedelta(minutes=minutes), data={"причина": reason})


def case_r5_runner() -> None:
    section("Круг 5, T4.2: Машина — runner: выключен, идёт, отказ, нет данных (писатель среза 5 ещё не влит)")
    address = {"REMOTE_RUNNER": "probe@192.0.2.10"}
    reason = f"ssh: ключ {SECRET} отвергнут — runner недоступен" + " подробно" * 40

    stand = machine_stand("r5-runner-running", 0.1, FRESH, conf=address)
    running = stand.state / "runner" / "идут"
    running.mkdir(parents=True, exist_ok=True)
    (running / "r1").write_text("{}", encoding="utf-8")
    stand.append("runner", [runner_row(10, reason)])
    machine = r5_shot(stand, "идут/r1 есть, отказ −10 мин", "machine")
    inside = (machine.get("внутри") or {}).get("runner")
    check("runner: идёт 1" in (machine.get("строки") or []) and (inside or {}).get("идёт") == 1,
          "каталог идут/ важнее журнала: «runner: идёт 1», внутри.runner.идёт 1",
          f"machine.строки {machine.get('строки')!r}, внутри.runner {inside!r}")

    stand = machine_stand("r5-runner-refused", 0.1, FRESH, conf=address)
    stand.append("runner", [runner_row(30, "старый отказ"), runner_row(10, reason)])
    machine = r5_shot(stand, "идут/ пуст, последний отказ −10 мин", "machine")
    lines = [line for line in machine.get("строки") or [] if line.startswith("runner:")]
    inside = (machine.get("внутри") or {}).get("runner") or {}
    check(len(lines) == 1 and lines[0].startswith("runner: отказ — ssh: ключ ") and "runner недоступен" in lines[0],
          "строка «runner: отказ — <причина последнего runner.fallback>»", f"строки runner {lines!r}")
    check(SECRET not in r5_dump(machine) and SECRET not in json.dumps(stand.snapshot() or {}, ensure_ascii=False),
          "причина отказа маскируется: ключа в снимке нет", f"ключ в снимке: {lines!r}")
    check(lines and len(lines[0]) <= len("runner: отказ — ") + TEXT_LIMIT,
          f"причина обрезана до {TEXT_LIMIT} знаков", f"строка длиной {len(lines[0]) if lines else None}")
    check(inside.get("состояние") == "отказ" and inside.get("идёт") == 0,
          "внутри.runner {идёт 0, состояние отказ}", f"внутри.runner {inside!r}")

    stand = machine_stand("r5-runner-nodata", 0.1, FRESH, conf=address)
    machine = r5_shot(stand, "адрес задан, событий runner нет", "machine")
    lines = [line for line in machine.get("строки") or [] if line.startswith("runner:")]
    check(lines == ["runner: включён, событий нет"],
          "без runner.start/end и отказов — ясная строка «runner: включён, событий нет», не выдуманный прогон",
          f"строки runner {lines!r}")
    check(((machine.get("внутри") or {}).get("runner") or {}).get("состояние") == "нет данных",
          "внутри.runner.состояние «нет данных»", f"внутри {machine.get('внутри')!r}")


def human_count(n: int) -> str:
    """Тот же счёт, что humanCount в live_map.js: страница и сборщик говорят одно."""
    if n >= 1e6:
        return f"{n / 1e6:.1f}".replace(".", ",") + " млн"
    if n >= 1e3:
        return f"{round(n / 1e3)} тыс"
    return str(n)


def fuel_stand(name: str, windows: dict | None, account: str | None = "beta",
               held_min: float | None = None) -> tuple[Stand, int | None]:
    """windows: {окно: (доля, сброс через секунд)} смены; файл лимитов не пишется при None. Рядом —
    снимок отставной смены: её 97 % не должны попасть ни в один случай."""
    stand = r5_live_stand(name, ("придержано-лимитом", "account-switch"), conf={"TMUX_SESSION": "agent"})
    stand.doors = claude_registry(stand, now_local())
    if windows is not None:
        moment = time.time()
        rates = {key: {"used_percentage": share, "resets_at": int(moment + ahead)}
                 for key, (share, ahead) in windows.items()}
        (stand.panel / "лимиты-подписки.json").write_text(
            json.dumps({"sessions": {R5_SUCCESSOR: {"ts": moment, "rate_limits": rates},
                                     R5_RETIRED: {"ts": moment, "rate_limits": R5_RETIRED_RATES}}}), encoding="utf-8")
    if account:
        (stand.state / "account").mkdir(parents=True, exist_ok=True)
        (stand.state / "account" / "state.json").write_text(json.dumps({"идёт": account}), encoding="utf-8")
    if held_min is not None:
        at = now_local() - dt.timedelta(minutes=held_min)
        stand.append("придержано-лимитом", [{"ts": iso(at), "script": "tg_send", "why": "проба", "sbros": "",
                                              "досыл": True, "text": "проба"}])
    template = token_template(live_journals())
    if template is None:
        return stand, None
    month = month_name(now_local())
    stand.journals[month] = dict(template[1], file=f"{month}.jsonl")
    stand.save_journals()
    total, _ = write_tokens(stand, month, now_local() - dt.timedelta(minutes=2))
    return stand, total


def reset_stamp(stand: Stand, window: str) -> str:
    """Сброс окна из файла стенда: минута берётся из записанного resets_at, не из часов пробы."""
    rates = json.loads((stand.panel / "лимиты-подписки.json").read_text(encoding="utf-8"))
    rates = rates["sessions"][R5_SUCCESSOR]["rate_limits"]
    return dt.datetime.fromtimestamp(rates[window]["resets_at"]).strftime("%d.%m %H:%M")


WEEK_AHEAD = 6 * 86400
FIVE_AHEAD = 2 * 3600


def case_r5_fuel() -> None:
    section("Круг 5, T4.3: Топливо — доля лимита, окно, сброс, аккаунт, токены, tg.held")
    stand, tokens = fuel_stand("r5-fuel-week", {"seven_day": (39.4, WEEK_AHEAD)})
    fuel = r5_shot(stand, "seven_day 39,4 %, сброс через 6 сут", "fuel")
    inside = fuel.get("внутри") or {}
    check(fuel.get("число") == "39 %" and inside.get("доля") == 39.4 and inside.get("окно") == "7 дн",
          "число «39 %», внутри.доля 39.4, окно «7 дн»", f"fuel {r5_dump(fuel)}")
    want = f"сброс {reset_stamp(stand, "seven_day")} · окно 7 дн"
    check(want in (fuel.get("строки") or []), f"строка «{want}»", f"fuel.строки {fuel.get('строки')!r}")
    check(fuel.get("состояние") == "fuel", "доля < 80 %, tg.held нет: состояние fuel",
          f"fuel.состояние {fuel.get('состояние')!r}")
    check("аккаунт beta" in (fuel.get("строки") or []) and inside.get("аккаунт") == "beta",
          "state.json «идёт: beta» → строка «аккаунт beta», внутри.аккаунт", f"fuel {r5_dump(fuel)}")
    check(tokens is not None and f"токенов {human_count(tokens)} за час" in (fuel.get("строки") or []),
          f"строка «токенов {tokens and human_count(tokens)} за час» — из поля снимка «токены»",
          f"fuel.строки {fuel.get('строки')!r}, токенов стенда {tokens!r}")
    try:
        reset_ok = abs(dt.datetime.fromisoformat(inside.get("сброс")).timestamp() - (time.time() + WEEK_AHEAD)) < 120
    except (TypeError, ValueError):
        reset_ok = False
    check(reset_ok, "внутри.сброс — ISO-время сброса окна", f"внутри.сброс {inside.get('сброс')!r}")

    stand, _ = fuel_stand("r5-fuel-five", {"seven_day": (39.4, WEEK_AHEAD), "five_hour": (85, FIVE_AHEAD)})
    fuel = r5_shot(stand, "плюс five_hour 85 %", "fuel")
    inside = fuel.get("внутри") or {}
    check(fuel.get("число") == "85 %" and inside.get("окно") == "5 ч",
          "окно с большей долей среди несброшенных: «85 %», окно «5 ч»", f"fuel {r5_dump(fuel)}")
    want = f"сброс {reset_stamp(stand, "five_hour")} · окно 5 ч"
    check(want in (fuel.get("строки") or []), f"строка «{want}»", f"fuel.строки {fuel.get('строки')!r}")
    check(fuel.get("состояние") == "waiting", "доля ≥ 80 %: waiting", f"fuel.состояние {fuel.get('состояние')!r}")

    stand, _ = fuel_stand("r5-fuel-stale", {"seven_day": (39.4, -60), "five_hour": (85, -60)})
    fuel = r5_shot(stand, "сброс обоих окон прошёл", "fuel")
    lines = fuel.get("строки") or []
    check(fuel.get("число") is None and "лимит: нет свежих данных" in lines
          and not any("%" in line for line in lines) and (fuel.get("внутри") or {}).get("доля") is None,
          "прошедший сброс — «лимит: нет свежих данных», число null, ни старого процента, ни 0 %",
          f"fuel {r5_dump(fuel)}")
    check(fuel.get("состояние") == "quiet", "нет свежих данных: quiet", f"fuel.состояние {fuel.get('состояние')!r}")

    stand, _ = fuel_stand("r5-fuel-foreign", {})
    limits = stand.panel / "лимиты-подписки.json"
    limits.write_text(json.dumps({"sessions": {R5_RETIRED: {"ts": time.time(), "rate_limits": R5_RETIRED_RATES}}}),
                      encoding="utf-8")
    fuel = r5_shot(stand, "снимок только у отставной смены, 97 %", "fuel")
    check(fuel.get("число") is None and "лимит: нет свежих данных" in (fuel.get("строки") or []),
          "чужие проценты не показаны: «лимит: нет свежих данных»", f"fuel {r5_dump(fuel)}")

    stand, _ = fuel_stand("r5-fuel-nofile", None, account=None)
    fuel = r5_shot(stand, "файла лимитов нет, аккаунта нет", "fuel")
    lines = fuel.get("строки") or []
    check(fuel.get("число") is None and "лимит: нет свежих данных" in lines
          and not any(line.startswith("аккаунт") for line in lines),
          "файла нет — «лимит: нет свежих данных»; без state.json строки аккаунта нет", f"fuel {r5_dump(fuel)}")

    stand, _ = fuel_stand("r5-fuel-held", {"seven_day": (39.4, WEEK_AHEAD)}, held_min=5)
    fuel = r5_shot(stand, "tg.held −5 мин", "fuel")
    check(fuel.get("состояние") == "error", "tg.held за час — лимит наступил: error",
          f"fuel.состояние {fuel.get('состояние')!r}")

    stand, _ = fuel_stand("r5-fuel-held-old", {"seven_day": (39.4, WEEK_AHEAD)}, held_min=90)
    fuel = r5_shot(stand, "tg.held −90 мин", "fuel")
    check(fuel.get("состояние") == "fuel", "tg.held старше часа не красит: fuel",
          f"fuel.состояние {fuel.get('состояние')!r}")


ACCOUNT_PROFILES = [
    {"имя": "alpha", "подпись": "alpha.mail", "орг": "org-alpha-0001", "почта": "", "ключ": "key-file-alpha.txt", "отпечаток": "aa11bb22"},
    {"имя": "beta", "подпись": "beta.mail", "орг": "org-beta-0002", "почта": "", "ключ": "key-file-beta.txt", "отпечаток": "cc33dd44"},
    {"имя": "gamma", "подпись": "", "орг": "org-gamma-0003", "почта": "", "ключ": "key-file-gamma.txt", "отпечаток": "ee55ff66"},
]


def account_stand(name: str, state: dict, profiles: list | None) -> Stand:
    stand, _ = fuel_stand(name, {"seven_day": (39.4, WEEK_AHEAD)})
    folder = stand.state / "account"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "state.json").write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
    if profiles is not None:
        (folder / "profiles.json").write_text(json.dumps({"профили": profiles}, ensure_ascii=False), encoding="utf-8")
    return stand


def case_r10_fuel_accounts() -> None:
    section("Срез 10: Топливо — все аккаунты списком, лимит, когда освободится, куда переход")
    # Зелёной оставит: список только из идущего аккаунта, сброс прошлого лимита как «в лимите»,
    # кандидат готовности, равный идущему, как «переход», или имя файла ключа в снимке.
    ahead, past = int(time.time()) + 3 * 3600, int(time.time()) - 3600
    state = {"идёт": "beta", "запуск": "beta",
             "лимиты": {"alpha": {"сброс": ahead, "окно": "five_hour", "когда": "2026-11-29T10:00:00+05:00"},
                        "gamma": {"сброс": past, "окно": "seven_day", "когда": "2026-11-20T10:00:00+05:00"}},
             "готовность": {"кандидат": "gamma", "процент": 81, "окно": "7д", "сброс": ahead, "когда": "2026-11-29T11:00:00+05:00"}}
    stand = account_stand("r10-accounts", state, ACCOUNT_PROFILES)
    fuel = r5_shot(stand, "три профиля, alpha в лимите, gamma — кандидат", "fuel")
    inside = fuel.get("внутри") or {}
    rows = inside.get("аккаунты")
    names = [r.get("имя") for r in rows] if isinstance(rows, list) else None
    check(names == ["alpha.mail", "beta.mail", "gamma"],
          "внутри.аккаунты — все профили по порядку, имя — подпись профиля (нет подписи — имя)",
          f"внутри.аккаунты {rows!r}")
    by = {r.get("имя"): r for r in rows} if isinstance(rows, list) else {}
    alpha, beta, gamma = (by.get(k) or {} for k in ("alpha.mail", "beta.mail", "gamma"))
    try:
        alpha_free = abs(dt.datetime.fromisoformat(alpha.get("сброс")).timestamp() - ahead) < 2
    except (TypeError, ValueError):
        alpha_free = False
    check(alpha.get("в_лимите") is True and alpha_free and alpha.get("окно") == "5 ч" and alpha.get("сейчас") is False,
          "alpha: в лимите, сброс — ISO времени сброса из state.json:лимиты, окно «5 ч»", f"alpha {alpha!r}")
    check(beta.get("сейчас") is True and beta.get("доля") == 39.4 and beta.get("сброс") == inside.get("сброс"),
          "beta (идёт): сейчас, доля и сброс — из окна файла лимитов", f"beta {beta!r}, внутри.сброс {inside.get('сброс')!r}")
    check(gamma.get("в_лимите") is False and gamma.get("сброс") is None and gamma.get("доля") is None,
          "gamma: прошедший сброс — не в лимите, сброса и доли нет (не выдумывается)", f"gamma {gamma!r}")
    check(inside.get("переход") == {"куда": "gamma", "идёт": False, "когда": "2026-11-29T11:00:00+05:00"},
          "переход — кандидат готовности: {куда gamma, идёт false, когда}", f"внутри.переход {inside.get('переход')!r}")
    dump = json.dumps(stand.snapshot() or {}, ensure_ascii=False)
    leaked = [s for p in ACCOUNT_PROFILES for s in (p["ключ"], p["орг"], p["отпечаток"])]
    check(not [s for s in leaked if s in dump], "в снимке нет имени файла ключа, орг и отпечатка (И-3)",
          f"в снимке: {[s for s in leaked if s in dump]}")

    going = dict(state, переключение={"откуда": "beta", "куда": "alpha", "начало": "2026-11-29T12:00:00+05:00"})
    fuel = r5_shot(account_stand("r10-accounts-going", going, ACCOUNT_PROFILES), "переключение на alpha идёт", "fuel")
    check((fuel.get("внутри") or {}).get("переход") == {"куда": "alpha.mail", "идёт": True, "когда": "2026-11-29T12:00:00+05:00"},
          "идущее переключение важнее готовности: {куда alpha.mail, идёт true}", f"внутри.переход {(fuel.get('внутри') or {}).get('переход')!r}")

    same = dict(state, готовность={"кандидат": "beta", "когда": "2026-11-29T11:00:00+05:00"})
    fuel = r5_shot(account_stand("r10-accounts-same", same, ACCOUNT_PROFILES), "кандидат = идущий", "fuel")
    check((fuel.get("внутри") or {}).get("переход") is None,
          "кандидат, равный идущему, — перехода нет (null)", f"внутри.переход {(fuel.get('внутри') or {}).get('переход')!r}")

    fuel = r5_shot(account_stand("r10-accounts-none", {"идёт": "beta"}, None), "profiles.json нет", "fuel")
    inside = fuel.get("внутри") or {}
    check(inside.get("аккаунты") == [] and inside.get("переход") is None,
          "профилей нет — аккаунты [] и переход null: рисунок скажет «нет данных»", f"внутри {inside!r}")


def case_r5_runner_words() -> None:
    section("Круг 5, T5.1: прогон на runner — объект Машина и фразы начала и конца")
    # Зелёной оставит: писатель есть, а журнал runner не приписан к Машине — событие уйдёт в никуда;
    # приписан, но без фразы — владелец увидит служебное имя.
    wanted = {"runner.start", "runner.end"}
    rows = [row for row in (load_yaml(LIVE_EDGES) or {}).get("журналы_объектов") or []
            if row.get("журнал") == "runner" and row.get("объект") == "machine"]
    covered = {ev for row in rows for ev in row.get("события") or []}
    check(rows and (wanted <= covered or "*" in covered),
          "журналы_объектов: runner → machine с runner.start и runner.end",
          f"строки runner → machine: {rows or 'нет'}")
    table = phrases_doc().get("фразы") or {}
    missing = sorted(ev for ev in wanted if not isinstance(table.get(ev), str)
                     or not re.search(r"[а-яё]", table[ev]) or SERVICE_NAME_RE.search(table[ev]))
    check(not missing, "фразы runner.start и runner.end — русские слова",
          f"нет человеческой фразы у {missing}")


# ═══════════ срез 7: уборка снимка (план, Task 7.1) ═══════════
# Части кода, рёбра контрактов, внешние и «без места» уходят из снимка; реестр частей
# (architecture.yaml) и разбор mechanisms.yaml сборщику не нужны. Ключа нет — не «пусто»:
# «части: []» тоже старая карта.

def case_r5_no_parts() -> None:
    section("Круг 5, T7.1: снимок без частей, рёбер, внешних и «без места»; реестр частей не нужен")
    # Реестр частей у стенда ЕСТЬ: ключей нет не оттого, что реестра нет.
    stand = Stand("r5-no-parts")
    stand.touch_all()
    stand.append("tg_out", [v1_row("scripts/tg_send.sh", "tg.sent")])
    stand.append("inbox", [v1_row("scripts/not-a-mechanism.sh", "probe.unplaced")])
    stand.append("вызовы-агентов", [launch_row("toolu_no_part", "hr.probe-mapped", now_local() - dt.timedelta(seconds=20))])
    proc = stand.run("--один-снимок")
    snap = stand.snapshot() or {}
    check(proc.returncode == 0 and snap.get("объекты"), "снимок при реестре частей: код 0, объекты есть",
          f"снимок — {why(proc)}")
    for key in R5_OLD_KEYS:
        check(snap and key not in snap, f"ключа «{key}» в снимке нет (не пустой — нет)",
              f"«{key}» = {json.dumps(snap.get(key), ensure_ascii=False)[:120]}")
    marks = sorted({k for e in snap.get("события") or [] for k in ("часть", "ребро") if k in e})
    check(snap.get("события") and not marks, "у событий нет полей «часть» и «ребро»", f"у событий ключи {marks}")
    agents = snap.get("исполнители") or []
    check(agents and not any("часть" in a for a in agents), "у исполнителей нет поля «часть»",
          f"исполнители {[sorted(a) for a in agents][:1]}")
    views = [row for row in snap.get("источники") or [] if row.get("имя") == "process-dispatcher-view"]
    check(snap and not views, "в источниках нет витрины процессов: доли ядра частей нет",
          f"источник витрины {views!r}")

    for title, with_module in (("модуля architecture нет", False), ("модуль есть, architecture.yaml нет", True)):
        bare = Stand("r5-no-arch-" + ("mod" if with_module else "nomod"))
        bare.with_module = with_module
        bare.touch_all()
        bare.append("gates", [v1_row("scripts/gates.sh", "gate.verdict")])
        proc = bare.run("--один-снимок", HARNESS_ARCHITECTURE=bare.root / "нет-architecture.yaml")
        snap = bare.snapshot() or {}
        check(proc.returncode == 0 and r5_object(snap, "checks").get("за_час") == 1,
              f"{title}: код 0, checks.за_час 1", f"{title}: {why(proc)}; checks {r5_dump(r5_object(snap, 'checks'))}")
        check(snap and "беда" not in snap, f"{title}: поля «беда» нет — реестр частей карте не нужен",
              f"{title}: беда {snap.get('беда')!r}")

    live_doc = load_yaml(LIVE_EDGES) or {}
    lone = r5_stand("r5-no-arch-selftest", live_doc)
    lone.with_module = False
    proc = lone.run("--selftest", HARNESS_ARCHITECTURE=lone.root / "нет-architecture.yaml")
    check(proc.returncode == 0 and "объектов 9, связей 5" in proc.stdout and "с источником" not in proc.stdout,
          "самотест без реестра частей: код 0, «объектов 9, связей 5», сверки рёбер нет",
          f"самотест без реестра — {why(proc)}; вывод {proc.stdout.strip()[-200:]!r}")

    # К-1 круга 5: разбор mechanisms.yaml (~1 МБ) уходит из старта — на его месте каталог,
    # и сборщик, что его открывает, падает. Карта — боевая (почему не удвоенная — К-1(б)),
    # суток в журналах нет.
    cold = Stand("r5-cold-start")
    cold.mechanisms.unlink()
    cold.mechanisms.mkdir()
    if LIVE_DEVMAP.is_file():
        cold.devmap.write_text(LIVE_DEVMAP.read_text(encoding="utf-8"), encoding="utf-8")
    cold.touch_all()
    before = resource.getrusage(resource.RUSAGE_CHILDREN)
    started = time.perf_counter()
    proc = cold.run("--один-снимок")
    wall = time.perf_counter() - started
    after = resource.getrusage(resource.RUSAGE_CHILDREN)
    cpu = (after.ru_utime - before.ru_utime) + (after.ru_stime - before.ru_stime)
    check(proc.returncode == 0, "mechanisms.yaml на старте не открывается (на его месте каталог): код 0",
          f"сборщик читает mechanisms.yaml — {why(proc)}")
    check(proc.returncode == 0 and cpu <= 3.0, f"холодный старт без суток: ЦП {cpu:.2f} с ≤ 3,0 с (стена {wall:.2f} с)",
          f"холодный старт без суток: ЦП {cpu:.2f} с, код {proc.returncode} (стена {wall:.2f} с)")


# ═══════════ срез 8: карта по образцу (словарь-объектов.png, спека-круг5 §1.2–1.3) ═══════════
# Цвет, знак и пунктир связи — данные таблицы, страница их только рисует; внутри Машины —
# нагрузка, ядра и места для полосы и клеток; подпись числа Машины и Топлива говорит, что
# это за число; помощник без задачи — «без задачи», не «-».
R8_LINKS = {
    "word": {"цвет": "#3b82f6", "знак": "конверт", "пунктир": False},
    "order": {"цвет": "#7c5cff", "знак": "карточка", "пунктир": False},
    "change": {"цвет": "#22c55e", "знак": "квадрат", "пунктир": False},
    "version": {"цвет": "#ff5a1f", "знак": "коробка", "пунктир": False},
    "alarm": {"цвет": "#ef4444", "знак": "молния", "пунктир": True},
}


def case_r8_link_colours() -> None:
    section("Срез 8: у каждой связи свой цвет, знак и пунктир — из таблицы live-map.yaml")
    stand = r5_live_stand("r8-links", ())
    proc = stand.run("--один-снимок")
    links = {x.get("id"): x for x in (stand.snapshot() or {}).get("связи") or []}
    check(proc.returncode == 0 and len(links) == 5, "снимок: 5 связей", f"связей {len(links)} ({why(proc)})")
    for link_id, want in R8_LINKS.items():
        got = {k: (links.get(link_id) or {}).get(k) for k in want}
        check(got == want, f"связь {link_id}: цвет {want['цвет']}, знак {want['знак']}, пунктир {want['пунктир']}",
              f"связь {link_id}: {got}")
    colours = {(x.get("цвет") or "") for x in links.values()}
    check(len(colours) == 5, "пять связей — пять разных цветов (не один зелёный)", f"цвета {sorted(colours)}")


def case_r8_captions() -> None:
    section("Срез 8: подпись числа Машины и Топлива — что это за число, не «событий за час»")
    stand = r5_live_stand("r8-captions", ())
    proc = stand.run("--один-снимок")
    snap = stand.snapshot() or {}
    for object_id, word in (("machine", "нагрузк"), ("fuel", "лимит")):
        caption = r5_object(snap, object_id).get("подпись") or ""
        check(proc.returncode == 0 and "событий" not in caption and word in caption,
              f"{object_id}: подпись без «событий», со словом «{word}…»",
              f"{object_id}.подпись {caption!r}")


def case_r8_machine_inside() -> None:
    section("Срез 8: внутри Машины — нагрузка, ядра и места для полосы и клеток")
    load1 = 0.6 * CORES
    stand = machine_stand("r8-machine-inside", load1, FRESH)
    machine = r5_shot(stand, f"нагрузка {load1:.2f}, места свободны", "machine")
    inside = machine.get("внутри") or {}
    check(isinstance(inside.get("нагрузка"), (int, float)) and abs(inside["нагрузка"] - round(load1, 2)) < 0.01,
          f"внутри.нагрузка — load1 {load1:.2f} числом", f"внутри.нагрузка {inside.get('нагрузка')!r}")
    check(inside.get("ядер") == CORES, f"внутри.ядер — {CORES}", f"внутри.ядер {inside.get('ядер')!r}")
    check(inside.get("места") == {"занято": 0, "всего": 4}, "внутри.места {занято 0, всего 4}",
          f"внутри.места {inside.get('места')!r}")


def case_r8_helper_without_task() -> None:
    section("Срез 8: помощник без задачи — строка «без задачи — этап, модель», не «- — …»")
    stand = r5_live_stand("r8-no-task", ("вызовы-агентов",))
    stand.append("вызовы-агентов", [launch_row("toolu_free", "-", now_local() - dt.timedelta(minutes=5))])
    helpers = r5_shot(stand, "запуск с task «-»", "helpers")
    lines = helpers.get("строки") or []
    check(lines and not any(line.startswith("-") for line in lines)
          and any(line.startswith("без задачи — ") and line.endswith(", sonnet") for line in lines),
          "строка помощника без задачи — «без задачи — <этап>, sonnet»", f"helpers.строки {lines!r}")


def main() -> None:
    print(f"сборщик: {COLLECTOR}")
    if not COLLECTOR.is_file():
        print(f"  сборщика нет: {COLLECTOR} — пути ниже красные")
    if "--случай" in sys.argv:
        globals()[f"case_{sys.argv[sys.argv.index('--случай') + 1]}"]()
        finish()
        return
    case_k1_shape()
    case_k2_place()
    case_k3_cursor()
    case_k5_executors()
    case_k8_tokens()
    case_k1_size()
    case_slots()
    case_k1_start()
    case_k7_rhythm()
    case_single_instance()
    case_k1_tokens()
    case_state_dir()
    case_mask_fields()
    case_new_journal_tail()
    case_own_journal()
    case_phrases_data()
    case_human_words()
    case_title_without_element()
    case_day_summaries()
    case_cold_day_backfill()
    case_executors_grouping()
    case_agent_resume()
    case_living_by_log()
    case_quiet_day_and_quality()
    case_r5_table()
    case_r5_hour()
    case_r5_shape()
    case_r5_owner()
    case_r5_shift()
    case_r5_shift_session()
    case_r5_tasks()
    case_r5_helpers()
    case_r5_checks()
    case_r5_merge()
    case_r5_release()
    case_r5_watchers()
    case_r5_runner()
    case_r5_fuel()
    case_r10_fuel_accounts()
    case_r5_runner_words()
    case_r5_no_parts()
    case_r8_link_colours()
    case_r8_captions()
    case_r8_machine_inside()
    case_r8_helper_without_task()
    finish()


if __name__ == "__main__":
    main()
