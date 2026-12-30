#!/usr/bin/env python3
"""Проба датчиков ядра scripts/self-sensors.py — написана ДО кода.

Спека .tasks/hr.self-configuration-environment/spec.md, ред. 2, §7 (случаи 1–11).
Каждый случай играет на СВОЁМ стенде: свой LOG_DIR (он же HARNESS_LOG_DIR),
паспорт, harness.conf, проект с картой и архивом, копия self-sensors.yaml.
Код идёт из копии в стенде, рядом с которой лежит подменный alert-task.py:
он пишет зов в журнал зовов стенда и отвечает кодом из файла стенда. Живой
alert-task из сессии claude отвечает 6 (его родословную не снять), и проба
судила бы пустоту; карточки и «повтор» — договор alert-task, их судит его
проба. Поэтому проба одинакова из сессии и вне её. В конце — боевые карта и
журналы не изменились.

    python3 scripts/test_self_sensors.py

Двери для мутаций ([[probe-loads-the-live-mechanism]]):
    HARNESS_SELF_SENSORS         путь self-sensors.py под пробой
    HARNESS_SELF_SENSORS_CONFIG  путь self-sensors.yaml под пробой (проба кладёт
                                 его копию в стенд и передаёт коду в ТОЙ ЖЕ
                                 переменной — код читает конфиг из неё)

Договор с кодом, который судит проба:
    --show [--at <epoch>]  печатает итог одним JSON-объектом (data строки журнала):
        {"дата", "окно", "без_даты": N,
         "датчики": {<ключ из конфига>: {"сейчас", "прошлое", "вердикт",
                     "счёты": {"сейчас": {...}, "прошлое": {...}}}}}
        вердикт: «хуже» | «лучше» | «в пороге» | null; счёты по ключам:
        attention {напоминания, идеи} · autonomy {сообщения, закрыто} ·
        efficiency {токены — целое, контекст+вывод; закрыто} · creation {создано, сломано}
    --record  раз в сутки строка sensors.daily в $LOG_DIR/self-sensors.jsonl,
        --key/--resolve через alert-task.py рядом с собой; второй зов за сутки — код 0, «уже есть».
Последняя строка: `self-sensors проба: случаев N, падений F`.
"""
from __future__ import annotations

import datetime
import gzip
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import yaml

HERE = Path(__file__).resolve().parent            # scripts/ (harness/scripts/ в пакете)
ROOT = HERE.parent
sys.path.insert(0, str(HERE / "lib"))
from selftest_cases import Cases  # noqa: E402
from config import конфиг  # noqa: E402


def config_file(name: str) -> Path:
    """harness/config в проекте, config/ рядом со scripts/ в пакете."""
    for candidate in (ROOT / "harness" / "config" / name, ROOT / "config" / name):
        if candidate.is_file():
            return candidate
    return ROOT / "harness" / "config" / name


SENSORS = Path(os.environ.get("HARNESS_SELF_SENSORS") or HERE / "self-sensors.py")
CONFIG_SOURCE = Path(os.environ.get("HARNESS_SELF_SENSORS_CONFIG")
                     or config_file("self-sensors.yaml"))
LIVE_MAP = ROOT / "dev-map.yaml"
ALERT_JOURNAL = "тревоги-сторожей.jsonl"
SENSORS_JOURNAL = "self-sensors.jsonl"
KEYS = ("attention", "autonomy", "efficiency", "creation")

DAY = 86400
OWNER_TZ = datetime.timezone(datetime.timedelta(hours=5))
# Окна кончаются не в NOW, а в END = NOW − отставание из конфига: данные
# случаев 1–12 ставятся от END, поэтому мутация отставания краснеет только
# случаем 13, который судит само отставание.
# Даты карты — без времени, начало суток +05: сдвиг до суток. Поэтому «внутри
# окна» — 3 и 10 суток до END, далеко от границ 7 и 14.
NOW = int(time.time())
LAG = (yaml.safe_load(CONFIG_SOURCE.read_text(encoding="utf-8")) or {}).get("отставание_суток", 0) * DAY \
    if CONFIG_SOURCE.is_file() else 0
END = NOW - LAG
IN_CURRENT = END - 3 * DAY
IN_PAST = END - 10 * DAY
BEFORE_WINDOWS = END - 30 * DAY

cases = Cases()
check = cases.check


# ── помощники ──────────────────────────────────────────────────────────────

def sha1(path: Path) -> str:
    try:
        return hashlib.sha1(path.read_bytes()).hexdigest()
    except OSError:
        return "нет файла"


def day_of(moment: float) -> str:
    return datetime.datetime.fromtimestamp(moment, OWNER_TZ).date().isoformat()


def iso_of(moment: float) -> str:
    return datetime.datetime.fromtimestamp(moment, OWNER_TZ).isoformat(timespec="seconds")


def jsonl_rows(path: Path) -> list[dict]:
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    rows = []
    for line in lines:
        try:
            rows.append(json.loads(line))
        except ValueError:
            continue
    return rows


def task_block(task_id: str, status: str, done: str | None = None, tested: str | None = None,
               tested_at: str | None = None, accepted: str | None = None) -> str:
    def quoted(value):
        return f'"{value}"' if value else "null"
    extra = ""
    if tested_at:
        extra += f'        tested_at: "{tested_at}"\n'
    if accepted:
        extra += f'        принято_когда: "{accepted}"\n'
    return (f"      - id: {task_id}\n"
            f"        status: {status}\n"
            f"        owner_testable: false\n"
            f"        title: \"карточка стенда {task_id}\"\n"
            f"        summary: \"образец\"\n"
            f"{extra}"
            f"        volume: {{ loc: 1, complexity: 1, tokens_k: 1, estimated: true }}\n"
            f"        when: {{ started: null, done: {quoted(done)}, tested: {quoted(tested)}, "
            f"estimated: true }}\n")


def map_text(tasks: str = "") -> str:
    return ("version: 1\n"
            "layers:\n"
            "  - { id: infra, label: \"Инфраструктура\", color: \"#5aa06a\" }\n"
            "queue: []\n"
            "lines:\n"
            "  - id: harness\n"
            "    layer: infra\n"
            "    name: \"Харнес\"\n"
            "    tasks:\n"
            + task_block("hr.stand-plan", "plan") + tasks)


def archive_text(tasks: str = "") -> str:
    # Принятая задача далеко за окнами: нижняя граница прошлого окна её отсекает.
    # Дата — when.done: приёмка владельцем задачу не датирует (случай 16).
    return ("version: 1\n"
            "lines:\n"
            "  - id: harness\n"
            "    name: \"Харнес\"\n"
            "    tasks:\n"
            + task_block("hr.stand-ancient", "принято", done="2026-01-10", accepted="2026-01-10") + tasks)


# Подменный alert-task стенда: зов — строкой в журнал зовов, код — из файла стенда.
FAKE_ALERT_TASK = """import json, sys
from pathlib import Path
here = Path(__file__).resolve().parent
with (here / "alert-calls.jsonl").open("a", encoding="utf-8") as fh:
    fh.write(json.dumps(sys.argv[1:], ensure_ascii=False) + "\\n")
answer = here / "alert-code"
sys.exit(int(answer.read_text()) if answer.is_file() else 0)
"""


class Stand:
    """Свой мир одного случая."""

    def __init__(self, base: Path, tasks: str = "", archived: str = "", marker: str | None = None,
                 young: bool = False):
        self.base = base
        self.project = base / "project"
        self.log = base / "log"
        self.inbox = self.log / "inbox" / "обработано"
        self.map = self.project / "dev-map.yaml"
        self.archive = self.project / "docs" / "dev-map-archive.yaml"
        self.config = base / "self-sensors.yaml"
        self.bin = base / "bin"
        self.serial = 0
        for d in (self.project / "docs", self.log / "locks" / "services", base / "secrets",
                  base / "panel", base / "home", base / "heartbeat", base / "state", self.bin):
            d.mkdir(parents=True, exist_ok=True)
        shutil.copy(SENSORS, self.bin / "self-sensors.py")
        (self.bin / "lib").symlink_to(HERE / "lib")
        (self.bin / "alert-task.py").write_text(FAKE_ALERT_TASK, encoding="utf-8")
        self.map.write_text(map_text(tasks), encoding="utf-8")
        self.archive.write_text(archive_text(archived), encoding="utf-8")
        settings = yaml.safe_load(CONFIG_SOURCE.read_text(encoding="utf-8"))
        if marker:
            settings["маркеры"]["напоминание"].append(marker)
        self.config.write_text(yaml.safe_dump(settings, allow_unicode=True), encoding="utf-8")
        self.settings = {"ACTIVE_LINE": "harness", "ALERT_TASKS_PER_WATCHER": "3",
                         "ALERT_MASS_MIN": "3", "ALERT_LOCK_WAIT_SEC": "5",
                         "DEVMAP_SUMMARY_MAX": "500", "SERVICE_LOCKS_SUBDIR": "services"}
        passport = {"PROJECT_DIR": str(self.project), "LOG_DIR": str(self.log),
                    "SECRETS_DIR": str(base / "secrets"), "TMUX_SESSION": "proba-datchikov",
                    "AGENT_START_CMD": "true", "TG_CHAT_ID": "100500",   # чат стенда, не секрет
                    "TG_TOKEN_FILE": str(base / "token"), "OWNER_TZ": ""}
        (base / "install.conf").write_text(
            "".join(f'{k}="{v}"\n' for k, v in passport.items()), encoding="utf-8")
        (base / "harness.conf").write_text(
            "".join(f'{k}="{v}"\n' for k, v in self.settings.items()), encoding="utf-8")
        if not young:   # источники старше окон: иначе у прошлого окна нет базы (случай 25)
            self.message(BEFORE_WINDOWS, "Да")
            self.tokens(BEFORE_WINDOWS, 1, 0)

    def env(self) -> dict:
        env = dict(os.environ)
        env.pop("HARNESS_REPORT", None)
        env.update({
            "PYTHONDONTWRITEBYTECODE": "1",
            "HARNESS_HOME": str(self.base / "home"),
            "HARNESS_INSTALL_CONF": str(self.base / "install.conf"),
            "HARNESS_CONF": str(self.base / "harness.conf"),
            "PROJECT_DIR": str(self.project),
            "LOG_DIR": str(self.log), "HARNESS_LOG_DIR": str(self.log),
            "SECRETS_DIR": str(self.base / "secrets"),
            "HARNESS_DEVMAP": str(self.map), "DEVMAP_ARCHIVE": str(self.archive),
            "HARNESS_ACTIVE_LINE": "harness", "HARNESS_PANEL_STATE": str(self.base / "panel"),
            "HARNESS_DOSKA": str(self.log / "доска.json"),
            "HEARTBEAT_DIR": str(self.base / "heartbeat"), "STATE_DIR": str(self.base / "state"),
            "HARNESS_SELF_SENSORS_CONFIG": str(self.config),
        })
        env.update(self.settings)
        return env

    def run(self, *args: str) -> tuple[int, str, str]:
        try:
            done = subprocess.run([sys.executable, str(self.bin / "self-sensors.py"), *args], env=self.env(),
                                  capture_output=True, text=True, timeout=120, cwd=str(self.base))
        except subprocess.TimeoutExpired:
            return -9, "", "предел 120 с истёк"
        return done.returncode, done.stdout, done.stderr

    def show(self) -> tuple[int, dict, str]:
        """Итог --show; не JSON — пустой словарь и причина в третьем поле."""
        rc, out, err = self.run("--show", "--at", str(NOW))
        start = out.find("{")
        try:
            data, _ = json.JSONDecoder().raw_decode(out[start:]) if start >= 0 else ({}, 0)
        except ValueError:
            data = {}
        return rc, data if isinstance(data, dict) else {}, (err or out)[-300:]

    def record(self) -> tuple[int, str]:
        rc, out, err = self.run("--record")
        return rc, out + err

    def next_day(self) -> None:
        """Строка журнала за сегодня снята: следующий --record считает заново, как назавтра."""
        (self.log / SENSORS_JOURNAL).unlink(missing_ok=True)

    def message(self, moment: float, text: str) -> None:
        self.inbox.mkdir(parents=True, exist_ok=True)
        self.serial += 1
        (self.inbox / f"{int(moment)}.{self.serial:09d}.txt").write_text(text, encoding="utf-8")

    def our_message(self, moment: float, text: str) -> None:
        with (self.log / "tg_out.jsonl").open("a", encoding="utf-8") as fh:
            fh.write(json.dumps({"ts": iso_of(moment), "text": text}, ensure_ascii=False) + "\n")

    def tokens(self, moment: float, context: int, output: int) -> None:
        month = datetime.date.fromtimestamp(moment).strftime("%Y-%m")
        stamp = datetime.datetime.fromtimestamp(moment, datetime.timezone.utc)
        row = {"ts": stamp.strftime("%Y-%m-%dT%H:%M:%S.000Z"), "session": "stand",
               "model": "stand", "in": context, "out": output, "cache_w": 0, "cache_r": 0}
        with (self.log / f"tokens-{month}.jsonl").open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(row) + "\n")

    def alert(self, moment: float, key: str, event: str) -> None:
        row = {"ts": iso_of(moment), "ключ": key, "событие": event, "id": "",
               "сторож": key.split(":")[0], "почему": ""}
        with (self.log / ALERT_JOURNAL).open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")

    def miss(self, moment: float, what: str) -> None:
        row = {"дата": day_of(moment), "что": what, "механизм": "стенд",
               "почему": "стенд", "чинит": "стенд"}
        with (self.log / "пропуски.jsonl").open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")

    def answer(self, code: int) -> None:
        """Чем ответит подменный alert-task."""
        (self.bin / "alert-code").write_text(str(code), encoding="utf-8")

    def calls(self, key: str) -> list[list[str]]:
        """Зовы alert-task с ключом key: argv без имени скрипта."""
        return [c for c in jsonl_rows(self.bin / "alert-calls.jsonl") if isinstance(c, list) and key in c]

    def verbs(self, key: str) -> list[str]:
        return [c[0] for c in self.calls(key)]

    def daily_rows(self) -> list[dict]:
        return [r for r in jsonl_rows(self.log / SENSORS_JOURNAL) if r.get("event") == "sensors.daily"]


def sensor(data: dict, key: str) -> dict:
    return (data.get("датчики") or {}).get(key) or {}


def counts(data: dict, key: str, window: str) -> dict:
    return (sensor(data, key).get("счёты") or {}).get(window) or {}


def find_key(data, name: str):
    """Значение ключа где угодно в итоге: место счёта «без_даты» спека не закрепляет."""
    if isinstance(data, dict):
        if name in data:
            return data[name]
        data = list(data.values())
    if isinstance(data, list):
        for item in data:
            found = find_key(item, name)
            if found is not None:
                return found
    return None


def classify(base: Path, text: str, marker: str | None = None, quoted: str | None = None) -> str:
    """Чем код счёл ОДНО сообщение: по счётам внимания текущего окна."""
    st = Stand(base, marker=marker)
    if quoted:
        st.our_message(END - DAY - 600, quoted)
    st.message(END - DAY, text)
    rc, data, why = st.show()
    if rc != 0 or not data:
        return f"нет итога (код {rc}): {why}"
    now = counts(data, "attention", "сейчас")
    found = [label for label, field in (("напоминание", "напоминания"), ("идея", "идеи"))
             if now.get(field) == 1]
    return found[0] if len(found) == 1 else ("прочее" if not found else f"оба: {now}")


def attention_stand(base: Path, current_reminders: int, current_ideas: int) -> Stand:
    """Прошлое окно 1 напоминание / 5 идей = 0.17; текущее — как задано."""
    st = Stand(base)
    for i, text in enumerate(["почему пусто"] + ["предлагаю новый раздел"] * 5):
        st.message(IN_PAST + i * 60, text)
    for i in range(current_reminders):
        st.message(IN_CURRENT + i * 60, "почему пусто")
    for i in range(current_ideas):
        st.message(IN_CURRENT + 3600 + i * 60, "предлагаю новый раздел")
    return st


# ── случаи §7 ──────────────────────────────────────────────────────────────

def case_classifier(tmp: Path) -> None:
    print("── 1. классификатор ──")
    check("«почему не работает» → напоминание", "напоминание",
          classify(tmp / "a", "почему не работает"))
    check("«почему панель пустая» (только маркер «почему») → напоминание", "напоминание",
          classify(tmp / "b", "почему панель пустая"))
    check("«а где отчёт» → напоминание", "напоминание", classify(tmp / "c", "а где отчёт"))
    check("«давай сделаем экспорт отчётов» → идея", "идея",
          classify(tmp / "d", "давай сделаем экспорт отчётов"))
    check("«Да» → прочее", "прочее", classify(tmp / "e", "Да"))
    check("«везде тишина» — «где» целым словом не срабатывает → прочее", "прочее",
          classify(tmp / "f", "везде тишина"))
    check("без маркера в config «фиолетово» → прочее", "прочее",
          classify(tmp / "g", "фиолетово"))
    check("маркер «фиолетово», вставленный в config, работает без правки кода → напоминание",
          "напоминание", classify(tmp / "h", "фиолетово", marker="фиолетово"))


def case_quote(tmp: Path) -> None:
    print("── 2. цитата нашего сообщения ──")
    owner = "Почему не работает сборка панели: уже разбираю\nПринято"
    check("без нашего сообщения в tg_out — напоминание (цитата несёт маркер)", "напоминание",
          classify(tmp / "a", owner))
    check("строка из tg_out снята поодиночке — ответ не «напоминание» → прочее", "прочее",
          classify(tmp / "b", owner, quoted="Почему не работает сборка панели: уже разбираю"))


def case_windows(tmp: Path) -> None:
    print("── 3. окна ──")
    st = Stand(tmp)
    st.message(END - 8 * DAY, "почему пусто")
    st.message(END - DAY, "предлагаю новый раздел")
    rc, data, why = st.show()
    check(f"--show код 0 ({why[:80]})" if rc else "--show код 0", 0, rc)
    check("сообщение 8 суток назад в текущее окно не попало", 0,
          counts(data, "attention", "сейчас").get("напоминания"))
    check("сообщение 8 суток назад попало в прошлое окно", 1,
          counts(data, "attention", "прошлое").get("напоминания"))
    check("сообщение суток назад — в текущем окне", 1, counts(data, "attention", "сейчас").get("идеи"))
    check("автономность: непустых сообщений в текущем окне 1", 1,
          counts(data, "autonomy", "сейчас").get("сообщения"))


def case_closed(tmp: Path) -> None:
    print("── 4. закрытые задачи ──")
    tasks = (task_block("hr.closed-test-now", "test", done=day_of(IN_CURRENT))
             + task_block("hr.closed-moved", "принято", done=day_of(IN_PAST),
                          accepted=day_of(IN_CURRENT))
             + task_block("hr.closed-nodate", "test")
             + task_block("hr.wip-dated", "wip", done=day_of(IN_CURRENT)))
    archived = task_block("hr.arch-accepted", "принято", done=day_of(IN_CURRENT),
                          accepted=day_of(IN_CURRENT))
    st = Stand(tmp, tasks=tasks, archived=archived)
    rc, data, why = st.show()
    check(f"--show код 0 ({why[:80]})" if rc else "--show код 0", 0, rc)
    check("текущее окно: test+when.done и принятая из архива — закрыто 2", 2,
          counts(data, "autonomy", "сейчас").get("закрыто"))
    check("when.done в прошлом, принято_когда в текущем — считается в ПРОШЛОМ: закрыто 1", 1,
          counts(data, "autonomy", "прошлое").get("закрыто"))
    check("эффективность берёт тот же счёт закрытых", 2,
          counts(data, "efficiency", "сейчас").get("закрыто"))
    check("задача test без дат не считается: без_даты 1", 1, find_key(data, "без_даты"))


def case_minimum(tmp: Path) -> None:
    print("── 5. знаменатель меньше минимума ──")
    st = attention_stand(tmp, current_reminders=3, current_ideas=1)
    rc, data, why = st.show()
    check(f"--show код 0 ({why[:80]})" if rc else "--show код 0", 0, rc)
    check("знаменатель 4 < 5 → сейчас null", None, sensor(data, "attention").get("сейчас", "нет поля"))
    check("прошлое окно (6 ≥ 5) посчитано", True,
          isinstance(sensor(data, "attention").get("прошлое"), (int, float)))
    rc, out = st.record()
    check(f"--record код 0 ({out[-80:]})" if rc else "--record код 0", 0, rc)
    check("alert-task не звали: тревоги нет", [], st.verbs("self-sensors:attention"))


def case_record_once(tmp: Path) -> None:
    print("── 6. --record дважды за сутки ──")
    st = Stand(tmp)
    rc1, out1 = st.record()
    rc2, out2 = st.record()
    check("первый --record код 0", 0, rc1)
    check("второй --record код 0", 0, rc2)
    check("второй отвечает «уже есть»", True, "уже есть" in out2)
    check("в журнале одна строка sensors.daily", 1, len(st.daily_rows()))
    row = (st.daily_rows() or [{}])[0]
    check("в строке data с четырьмя датчиками", sorted(KEYS),
          sorted((row.get("data") or {}).get("датчики") or {}))


def case_worse(tmp: Path) -> None:
    print("── 7. ухудшение > порога → одна карточка ──")
    st = attention_stand(tmp, current_reminders=4, current_ideas=2)
    rc, data, why = st.show()
    check("внимание 0.17 → 0.67: вердикт «хуже»", "хуже", sensor(data, "attention").get("вердикт"))
    rc, out = st.record()
    check(f"--record код 0 ({out[-80:]})" if rc else "--record код 0", 0, rc)
    calls = st.calls("self-sensors:attention")
    check("один зов alert-task --key self-sensors:attention", ["--key"], [c[0] for c in calls])
    title = calls[0][calls[0].index("--title") + 1] if calls and "--title" in calls[0][:-1] else ""
    check("заголовок «… ушёл не туда …»", True, "ушёл не туда" in title)
    check("другие датчики (знаменатель 0) alert-task не звали", [],
          [k for k in KEYS[1:] if st.calls(f"self-sensors:{k}")])
    check("строка дня записана после ответа 0", 1, len(st.daily_rows()))
    st.next_day()
    rc, out = st.record()
    check("второй прогон код 0", 0, rc)
    check("второй прогон снова зовёт --key (повтор решает alert-task)", ["--key", "--key"],
          st.verbs("self-sensors:attention"))


def case_attention_fewer_ideas(tmp: Path) -> None:
    print("── 7а. доля напоминаний выросла: от числа напоминаний или от нехватки идей ──")
    # Находка sample-29: напоминаний 11 → 9, идей 22 → 10, и датчик завёл тревогу.
    for reminders, ideas, now_reminders, now_ideas, expected in (
            (11, 22, 9, 10, "в пороге"), (9, 10, 14, 10, "хуже")):
        st = Stand(tmp / expected)
        for start, count, text in ((IN_PAST, reminders, "почему пусто"), (IN_PAST + 3600, ideas, "предлагаю новый раздел"),
                                   (IN_CURRENT, now_reminders, "почему пусто"),
                                   (IN_CURRENT + 3600, now_ideas, "предлагаю новый раздел")):
            for i in range(count):
                st.message(start + i * 60, text)
        rc, data, why = st.show()
        check(f"напоминания {reminders} → {now_reminders}, идеи {ideas} → {now_ideas}: вердикт «{expected}»",
              expected, sensor(data, "attention").get("вердикт") if data else why)


def case_resolve(tmp: Path) -> None:
    print("── 8. возврат в порог → --resolve ──")
    st = attention_stand(tmp, current_reminders=4, current_ideas=2)
    st.record()
    check("до возврата alert-task звали --key", ["--key"], st.verbs("self-sensors:attention"))
    for i in range(18):
        st.message(IN_CURRENT + 7200 + i * 60, "предлагаю новый раздел")
    rc, data, why = st.show()
    check("внимание 4/24 = прошлому 1/6: вердикт «в пороге»", "в пороге",
          sensor(data, "attention").get("вердикт"))
    st.next_day()
    rc, out = st.record()
    check(f"--record код 0 ({out[-80:]})" if rc else "--record код 0", 0, rc)
    check("последний зов alert-task — --resolve self-sensors:attention",
          ["--resolve", "self-sensors:attention"],
          (st.calls("self-sensors:attention") or [["нет зовов"]])[-1])


def case_empty(tmp: Path) -> None:
    print("── 9. нет входящих и журнала токенов ──")
    st = Stand(tmp, young=True)
    rc, data, why = st.show()
    check(f"--show код 0 ({why[:80]})" if rc else "--show код 0", 0, rc)
    check("все четыре датчика сейчас null", {k: None for k in KEYS},
          {k: sensor(data, k).get("сейчас", "нет поля") for k in KEYS})
    rc, out = st.record()
    check(f"--record код 0 ({out[-80:]})" if rc else "--record код 0", 0, rc)


def case_token_window(tmp: Path) -> None:
    print("── 10. верхняя граница окна токенов ──")
    st = Stand(tmp)
    st.tokens(IN_PAST, 100, 900)
    st.tokens(END - 2 * DAY, 3, 4)
    rc, data, why = st.show()
    check(f"--show код 0 ({why[:80]})" if rc else "--show код 0", 0, rc)
    check("текущее окно: токенов 7", 7, counts(data, "efficiency", "сейчас").get("токены"))
    check("прошлое окно: токенов 1000 — событие текущего окна в него не попало", 1000,
          counts(data, "efficiency", "прошлое").get("токены"))


def case_own_alerts(tmp: Path) -> None:
    print("── 11. своя карточка не «сломано» ──")
    st = Stand(tmp)
    st.alert(END - 2 * DAY, "self-sensors:attention", "заведена")
    st.alert(END - 2 * DAY, "nightly-gates:red", "заведена")
    st.alert(END - 2 * DAY + 60, "nightly-gates:red", "повтор")
    st.alert(IN_PAST, "nightly-gates:old", "заведена")
    st.miss(IN_CURRENT, "пропуск стенда")
    rc, data, why = st.show()
    check(f"--show код 0 ({why[:80]})" if rc else "--show код 0", 0, rc)
    check("сломано сейчас 2: чужая «заведена» + пропуск; self-sensors и «повтор» не входят", 2,
          counts(data, "creation", "сейчас").get("сломано"))
    check("сломано в прошлом окне 1", 1, counts(data, "creation", "прошлое").get("сломано"))


def case_alert_refused(tmp: Path) -> None:
    print("── 12. alert-task отказал → строки дня нет ──")
    st = attention_stand(tmp, current_reminders=4, current_ideas=2)
    st.answer(6)
    rc, out = st.record()
    check(f"alert-task ответил 6: --record код 0 ({out[-80:]})" if rc else "--record код 0", 0, rc)
    check("alert-task ответил 6: строки дня в журнале нет", [], st.daily_rows())
    st.answer(0)
    st.record()
    check("alert-task ответил 0: строка дня записана", 1, len(st.daily_rows()))


def case_closed_window(tmp: Path) -> None:
    print("── 13. судится закрытое окно: закрытия доезжают задним числом ──")
    # Токены пишутся сразу, а закрытия задач датируются задним числом: за
    # последние сутки токены уже есть, закрытий ещё нет. Каждые сутки, кроме
    # последних, — 2 закрытия и 1 млн токенов, все в полдень суток (далеко от
    # границ окон при любом целом отставании ≤ 1). Последние сутки — 5 млн
    # токенов и 0 закрытий. Датчик без отставания видит в них «хуже»
    # (11 млн / 12 против 7 млн / 14).
    def noon(k: int) -> float:
        return NOW - (k + 0.5) * DAY
    tasks = "".join(task_block(f"hr.closed-day{k}-{i}", "test", tested_at=iso_of(noon(k) + i * 60))
                    for k in range(1, 16) for i in range(2))
    st = Stand(tmp, tasks=tasks)
    for k in range(1, 16):
        st.tokens(noon(k), 1_000_000, 0)
    st.tokens(noon(0), 5_000_000, 0)
    rc, before, why = st.show()
    check(f"--show код 0 ({why[:80]})" if rc else "--show код 0", 0, rc)
    check("последние сутки ещё дописываются: эффективность не «хуже» — сравниваются закрытые окна",
          "в пороге", sensor(before, "efficiency").get("вердикт"))
    late = "".join(task_block(f"hr.closed-late-{i}", "test", tested_at=iso_of(noon(0) + i * 60))
                   for i in range(10))
    st.map.write_text(map_text(tasks + late), encoding="utf-8")
    rc, after, why = st.show()
    check("закрытия, доехавшие задним числом за последние сутки, не меняют судимые окна",
          [sensor(before, k).get("счёты") for k in ("autonomy", "efficiency")],
          [sensor(after, k).get("счёты") for k in ("autonomy", "efficiency")])


def commit_map(st: "Stand", tasks: str, moment: float, archived: str = "") -> None:
    """Коммит карты и архива стенда с датой коммита moment."""
    st.map.write_text(map_text(tasks), encoding="utf-8")
    st.archive.write_text(archive_text(archived), encoding="utf-8")
    stamp = f"{int(moment)} +0500"
    env = {**os.environ, "GIT_AUTHOR_NAME": "stand", "GIT_AUTHOR_EMAIL": "stand@stand",
           "GIT_COMMITTER_NAME": "stand", "GIT_COMMITTER_EMAIL": "stand@stand",
           "GIT_AUTHOR_DATE": stamp, "GIT_COMMITTER_DATE": stamp}
    git = ["git", "-C", str(st.project)]
    subprocess.run([*git, "add", "-A"], env=env, check=True, capture_output=True)
    subprocess.run([*git, "commit", "-q", "-m", "карта стенда"], env=env, check=True, capture_output=True)


def case_closed_by_history(tmp: Path) -> None:
    print("── 14. закрытие без даты датируется коммитом карты, где статус стал закрытым ──")
    # 14.11 задачи шли в test пачкой карты (ad015bf8: 9 карточек) с when.tested: null —
    # датчик их не видел: 39 закрытых против 93 по истории карты, ложное «хуже».
    st = Stand(tmp)
    subprocess.run(["git", "init", "-q", str(st.project)], check=True, capture_output=True)
    ids = ("hr.flip-past", "hr.flip-now", "hr.flip-dated", "hr.flip-ancient")
    def tasks(**status) -> str:
        return "".join(task_block(i, status.get(i.replace("hr.flip-", ""), "plan"),
                                  tested_at=iso_of(IN_PAST) if i == "hr.flip-dated" else None)
                       for i in ids)
    commit_map(st, tasks(), END - 40 * DAY)
    commit_map(st, tasks(ancient="test"), END - 30 * DAY)
    commit_map(st, tasks(ancient="test", past="test"), IN_PAST)
    # Задача, переехавшая в архив принятой, — не закрытие в момент переезда.
    moved = task_block("hr.flip-archived", "принято")
    commit_map(st, tasks(ancient="test", past="test", now="test", dated="test"), IN_CURRENT,
               archived=moved)
    rc, data, why = st.show()
    check(f"--show код 0 ({why[:80]})" if rc else "--show код 0", 0, rc)
    check("test без дат, закрытый коммитом в текущем окне: закрыто 1", 1,
          counts(data, "autonomy", "сейчас").get("закрыто"))
    check("закрытый коммитом в прошлом окне и tested_at в прошлом: закрыто 2", 2,
          counts(data, "autonomy", "прошлое").get("закрыто"))


def case_whole_days(tmp: Path) -> None:
    print("── 15. окна — целые сутки: дата без времени попадает в свои сутки ──")
    # Крон меряет в 00:05: край окна 07.11 00:05, а «2026-11-07» — полночь, и
    # закрытия первого дня текущего окна уходили в прошлое (15.11: 17 задач).
    # Пояс стенда пуст — пояс машины, поэтому сутки здесь — местные.
    lag = round(LAG / DAY)
    midnight = datetime.datetime.combine(datetime.date.today(), datetime.time())
    at = midnight + datetime.timedelta(minutes=5)
    first = (at - datetime.timedelta(days=lag + 7)).date()
    tasks = (task_block("hr.day-first-current", "test", tested_at=first.isoformat())
             + task_block("hr.day-last-past", "test", tested_at=(first - datetime.timedelta(days=1)).isoformat())
             + task_block("hr.day-lag", "test", tested_at=(at - datetime.timedelta(days=lag)).date().isoformat()))
    st = Stand(tmp, tasks=tasks)
    rc, out, err = st.run("--show", "--at", str(int(at.timestamp())))
    data = json.JSONDecoder().raw_decode(out[out.find("{"):])[0] if "{" in out else {}
    check(f"--show код 0 ({err[-80:]})" if rc else "--show код 0", 0, rc)
    check("дата первого дня текущего окна — в текущем: закрыто 1", 1,
          counts(data, "autonomy", "сейчас").get("закрыто"))
    check("дата последнего дня прошлого окна — в прошлом: закрыто 1", 1,
          counts(data, "autonomy", "прошлое").get("закрыто"))


def case_accepted_not_dated(tmp: Path) -> None:
    print("── 16. приёмка владельцем не датирует закрытие: принято_когда не дата окна ──")
    # 19.11: 10 задач, закрытых агентом до 04.11 и принятых владельцем в окне
    # 04–10.11, засчитаны в него — знаменатель эффективности 114 вместо 104.
    st = Stand(tmp)
    subprocess.run(["git", "init", "-q", str(st.project)], check=True, capture_output=True)
    accepted = day_of(IN_CURRENT)
    def tasks(early: str, flip: str) -> str:
        return (task_block("hr.accept-early", early, accepted=accepted if early == "принято" else None)
                + task_block("hr.accept-flip", flip, accepted=accepted if flip == "принято" else None))
    commit_map(st, tasks("plan", "plan"), END - 40 * DAY)
    commit_map(st, tasks("test", "plan"), END - 30 * DAY)
    commit_map(st, tasks("test", "test"), IN_PAST)
    commit_map(st, tasks("принято", "принято"), IN_CURRENT)
    rc, data, why = st.show()
    check(f"--show код 0 ({why[:80]})" if rc else "--show код 0", 0, rc)
    check("закрыта до окон, принята в текущем окне: в текущее не засчитана — закрыто 0", 0,
          counts(data, "efficiency", "сейчас").get("закрыто"))
    check("закрыта коммитом в прошлом окне, принята в текущем: засчитана в прошлое — закрыто 1", 1,
          counts(data, "efficiency", "прошлое").get("закрыто"))


def case_empty_past(tmp: Path) -> None:
    print("── 17. прошлое окно 0 — нет базы, не «хуже» ──")
    # Прошлое: 6 закрытий, ни токенов, ни сообщений (журнала ещё не было).
    # Текущее: 6 закрытий, токены и сообщения есть. Рост от нуля процентом не
    # меряется: «хуже» здесь — тревога о том, что прошлых данных нет.
    tasks = "".join(task_block(f"hr.empty-past-{w}-{i}", "test", tested_at=iso_of(at + i * 60))
                    for w, at in (("past", IN_PAST), ("now", IN_CURRENT)) for i in range(6))
    st = Stand(tmp, tasks=tasks)
    st.tokens(IN_CURRENT, 3_000_000, 0)
    for i in range(3):
        st.message(IN_CURRENT + i * 60, "предлагаю новый раздел")
    rc, data, why = st.show()
    check(f"--show код 0 ({why[:80]})" if rc else "--show код 0", 0, rc)
    check("прошлое эффективности и автономности 0 (знаменатель 6 ≥ 5)", [0, 0],
          [sensor(data, k).get("прошлое") for k in ("efficiency", "autonomy")])
    check("вердикт эффективности и автономности null — базы нет", [None, None],
          [sensor(data, k).get("вердикт", "нет поля") for k in ("efficiency", "autonomy")])
    rc, out = st.record()
    check(f"--record код 0 ({out[-80:]})" if rc else "--record код 0", 0, rc)
    check("alert-task --key по эффективности и автономности не звали", [],
          [k for k in ("efficiency", "autonomy") if "--key" in st.verbs(f"self-sensors:{k}")])


def case_named_inbox(tmp: Path) -> None:
    print("── 18. имя входящего не число — время из mtime, датчик не падает ──")
    # Находка sample-28 07.12: приёмник пересылки кладёт `vlad-728.txt`, и
    # float(имени) ронял весь --show; журнал датчиков встал на пять суток.
    st = Stand(tmp)
    st.message(IN_CURRENT, "почему пусто")
    named = st.inbox / "vlad-728.txt"
    named.write_text("предлагаю новый раздел", encoding="utf-8")
    os.utime(named, (IN_CURRENT + 60, IN_CURRENT + 60))
    rc, data, why = st.show()
    check(f"--show код 0 ({why[:80]})" if rc else "--show код 0", 0, rc)
    check("пересланное vlad-728 — не слово владельца: в текущем окне одно сообщение", 1,
          counts(data, "autonomy", "сейчас").get("сообщения"))
    check("идея из пересланного не засчитана", 0, counts(data, "attention", "сейчас").get("идеи"))


def case_token_archive(tmp: Path) -> None:
    print("── 19. токены месяца, ушедшего в archive/.gz, видны окну ──")
    # Находка sample-11 13.12: сжатие перенесло tokens-<месяц>.jsonl в
    # archive/…jsonl.gz, на месте остался пустой файл — прошлое окно потеряло 3 дня.
    st = Stand(tmp)
    st.tokens(IN_PAST, 100, 900)
    month = datetime.date.fromtimestamp(IN_PAST).strftime("%Y-%m")
    live = st.log / f"tokens-{month}.jsonl"
    (st.log / "archive").mkdir()
    (st.log / "archive" / f"tokens-{month}-20261209-0302.jsonl.gz").write_bytes(gzip.compress(live.read_bytes()))
    live.write_text("", encoding="utf-8")
    st.tokens(END - 2 * DAY, 3, 4)
    rc, data, why = st.show()
    check(f"--show код 0 ({why[:80]})" if rc else "--show код 0", 0, rc)
    check("прошлое окно: 1000 токенов из архива месяца", 1000,
          counts(data, "efficiency", "прошлое").get("токены"))
    check("текущее окно: 7 — архив не удваивает живой журнал", 7,
          counts(data, "efficiency", "сейчас").get("токены"))


def commit_mechanisms(st: "Stand", entries: int, moment: float, message: str = "реестр стенда") -> None:
    """Коммит реестра механизмов стенда с entries записями и датой moment."""
    path = st.project / "harness" / "config" / "mechanisms.yaml"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(f"- файл: m{i}\n" for i in range(entries)), encoding="utf-8")
    stamp = f"{int(moment)} +0500"
    env = {**os.environ, "GIT_AUTHOR_NAME": "stand", "GIT_AUTHOR_EMAIL": "stand@stand",
           "GIT_COMMITTER_NAME": "stand", "GIT_COMMITTER_EMAIL": "stand@stand",
           "GIT_AUTHOR_DATE": stamp, "GIT_COMMITTER_DATE": stamp}
    git = ["git", "-C", str(st.project)]
    subprocess.run([*git, "add", "-A"], env=env, check=True, capture_output=True)
    subprocess.run([*git, "commit", "-q", "--allow-empty", "-m", message], env=env, check=True, capture_output=True)


def case_creation_first_window(tmp: Path) -> None:
    print("── 20. реестр родился внутри окна — его прирост не судится ──")
    # Находка sample-28 01.12: до края прошлого окна коммита нет, mechanisms_at
    # давал 0, и прошлое окно засчитало весь реестр (665) «созданным».
    st = Stand(tmp / "born")
    subprocess.run(["git", "init", "-q", str(st.project)], check=True, capture_output=True)
    commit_mechanisms(st, 10, IN_PAST)
    commit_mechanisms(st, 16, IN_CURRENT)
    rc, data, why = st.show()
    check(f"--show код 0 ({why[:80]})" if rc else "--show код 0", 0, rc)
    check("прошлое окно созидательности null — базы нет", None,
          sensor(data, "creation").get("прошлое", "нет поля"))
    check("вердикт созидательности null", None, sensor(data, "creation").get("вердикт", "нет поля"))
    old = Stand(tmp / "old")
    subprocess.run(["git", "init", "-q", str(old.project)], check=True, capture_output=True)
    commit_mechanisms(old, 10, END - 30 * DAY)
    commit_mechanisms(old, 16, IN_PAST)
    commit_mechanisms(old, 20, IN_CURRENT)
    rc, data, why = old.show()
    check("реестр старше окон: создано прошлое 6, сейчас 4", [6, 4],
          [counts(data, "creation", w).get("создано") for w in ("прошлое", "сейчас")])


def case_attention_false_reminders(tmp: Path) -> None:
    print("── 21. ложные напоминания: голое «где», идея со словом работы, письмо сети ──")
    # Находка sample-28 10.12: 9 из 52 «напоминаний» окна ложные.
    check("«где контакты встроить» — постановка задачи, не напоминание", True,
          classify(tmp / "a", "где контакты встроить") != "напоминание")
    check("«а где ролики» → напоминание", "напоминание", classify(tmp / "b", "а где ролики"))
    check("«почему бы не так, надо переделать меню» — слово работы вне маркера напоминания → идея",
          "идея", classify(tmp / "c", "почему бы не так, надо переделать меню"))
    check("«почему не работает» — «не работает» внутри напоминания идеей не делает",
          "напоминание", classify(tmp / "d", "почему не работает"))
    st = Stand(tmp / "e")
    st.message(IN_CURRENT, "письмо от sample-28\nпочему пусто")
    rc, data, why = st.show()
    check("письмо сети — не слово владельца: сообщений 0", 0,
          counts(data, "autonomy", "сейчас").get("сообщения"))


def with_field(block: str, line: str) -> str:
    return block.replace("        owner_testable:", f"        {line}\n        owner_testable:", 1)


def case_weeding_not_closed(tmp: Path) -> None:
    print("── 22. прополка карты (closed_reason, дубль_из) — не закрытие работы ──")
    # Находка sample-11 05.12: неделя прополки дала 636 «закрытых» против
    # 169, и знаменатель автономности мерил уборку карты, а не работу.
    tasks = (task_block("hr.real-work", "test", tested_at=iso_of(IN_CURRENT))
             + with_field(task_block("hr.weed-reason", "test", tested_at=iso_of(IN_CURRENT)),
                          'closed_reason: "дубль"')
             + with_field(task_block("hr.weed-dup", "test", tested_at=iso_of(IN_CURRENT)),
                          "дубль_из: hr.other"))
    st = Stand(tmp, tasks=tasks)
    rc, data, why = st.show()
    check(f"--show код 0 ({why[:80]})" if rc else "--show код 0", 0, rc)
    check("закрыто в текущем окне 1 — прополка не в счёте", 1,
          counts(data, "autonomy", "сейчас").get("закрыто"))


def case_mass_weeding_without_reason(tmp: Path) -> None:
    print("── 24. пачка карточек без кода, закрытая одним коммитом карты, — прополка ──")
    # 26.12: разбор почты закрыл 239 писем одним коммитом карты без closed_reason. Поломка,
    # которую ловит: они сосчитаны работой; с ними выпали тревоги, карточка с кодом или малая пачка.
    letters = [f"hr.letter-{n}" for n in range(20)]
    alerts = [f"hr.alert-red-{n}" for n in range(3)]
    few = [f"hr.few-{n}" for n in range(4)]

    def cards(closed: list) -> str:
        return "".join(task_block(t, "test" if t in closed else "wip") for t in [*letters, *alerts, *few, "hr.coded"])
    st = Stand(tmp, tasks=cards([]))
    subprocess.run(["git", "init", "-q", str(st.project)], check=True, capture_output=True)
    commit_mechanisms(st, 10, END - 30 * DAY)
    (st.project / "код.txt").write_text("код", encoding="utf-8")
    commit_mechanisms(st, 10, IN_PAST, "правка\n\nDev-Map: hr.coded")
    st.map.write_text(map_text(cards(few)), encoding="utf-8")
    commit_mechanisms(st, 10, IN_CURRENT)
    st.map.write_text(map_text(cards([*few, *letters, *alerts, "hr.coded"])), encoding="utf-8")
    commit_mechanisms(st, 10, IN_CURRENT + 60)
    rc, data, why = st.show()
    check(f"--show код 0 ({why[:80]})" if rc else "--show код 0", 0, rc)
    check("закрыто 8: малая пачка 4, тревоги 3 и карточка с кодом; 20 писем не в счёте", 8,
          counts(data, "autonomy", "сейчас").get("закрыто"))


PRODUCT_LINE = "  - id: shop\n    layer: product\n    name: \"Продукт\"\n    tasks:\n"


def case_creation_counts_product(tmp: Path) -> None:
    print("── 23. закрытая карточка продукта — тоже создано ──")
    # Находка sample-11 05.12: неделя шла в продукт, реестр механизмов не рос,
    # и датчик дал 0 против 205. Поломка, которую ловит: работа продукта не в счёте;
    # в счёте карточки харнеса, уборка карты, начатое или число коммитов.
    done = iso_of(IN_CURRENT)
    product = (task_block("pr.one", "test", tested_at=done) + task_block("pr.two", "test", tested_at=done)
               + task_block("pr.past", "test", tested_at=iso_of(IN_PAST)) + task_block("pr.begun", "wip")
               + with_field(task_block("pr.weed", "test", tested_at=done), 'closed_reason: "дубль"'))
    st = Stand(tmp / "product", tasks=task_block("hr.own", "test", tested_at=done) + PRODUCT_LINE + product)
    # Архив слоя у линии не хранит: слой берётся у той же линии живой карты.
    st.archive.write_text(archive_text() + PRODUCT_LINE.replace("    layer: product\n", "")
                          + task_block("pr.archived", "принято", tested_at=done), encoding="utf-8")
    subprocess.run(["git", "init", "-q", str(st.project)], check=True, capture_output=True)
    commit_mechanisms(st, 10, END - 30 * DAY)
    for n in range(3):
        (st.project / "код.txt").write_text(str(n), encoding="utf-8")
        commit_mechanisms(st, 10, IN_CURRENT + n)
    rc, data, why = st.show()
    check(f"--show код 0 ({why[:80]})" if rc else "--show код 0", 0, rc)
    check("реестр не рос, продукт закрыл 1 и 3 карточки: создано прошлое 1, сейчас 3", [1, 3],
          [counts(data, "creation", w).get("создано") for w in ("прошлое", "сейчас")])
    host = Stand(tmp / "host", tasks=task_block("hr.own", "test", tested_at=done))
    subprocess.run(["git", "init", "-q", str(host.project)], check=True, capture_output=True)
    commit_mechanisms(host, 10, END - 30 * DAY)
    commit_mechanisms(host, 14, IN_CURRENT)
    rc, data, why = host.show()
    check("продукта в карте нет: создано — только прирост реестра, 0 и 4", [0, 4],
          [counts(data, "creation", w).get("создано") for w in ("прошлое", "сейчас")])


def worsened_stand(base: Path, young: bool = False) -> Stand:
    """Прошлое окно заполнено одним своим последним днём, выборка выше минимума; текущее хуже втрое."""
    tasks = "".join(task_block(f"hr.base-{w}-{i}", "test", tested_at=iso_of(at + i * 60))
                    for w, at in (("past", END - 8 * DAY), ("now", IN_CURRENT)) for i in range(5))
    st = Stand(base, tasks=tasks, young=young)
    for start, reminders, ideas, tokens in ((END - 8 * DAY, 1, 5, 1_000_000), (IN_CURRENT, 12, 6, 3_000_000)):
        for i in range(reminders + ideas):
            st.message(start + i * 60, "почему пусто" if i < reminders else "предлагаю новый раздел")
        st.tokens(start, tokens, 0)
    return st


def case_source_younger_than_window(tmp: Path) -> None:
    print("── 25. источник моложе левого края прошлого окна — базы нет ──")
    # Копия поставлена за 6,5 часа до конца прошлого окна, и день
    # установки сравнили с полной неделей — две ложные тревоги.
    judged = ("attention", "autonomy", "efficiency")

    def verdicts(st: Stand) -> list:
        rc, data, why = st.show()
        return [sensor(data, k).get("вердикт", "нет поля") for k in judged] if rc == 0 else [why]
    young = worsened_stand(tmp / "young", young=True)
    check("источники начались в прошлом окне: вердикты null", [None] * 3, verdicts(young))
    rc, data, why = young.show()
    check("источники начались в прошлом окне: прошлое null, сейчас посчитано", [(None, True)] * 3,
          [(sensor(data, k).get("прошлое", "нет поля"), bool(sensor(data, k).get("сейчас"))) for k in judged])
    rc, out = young.record()
    check(f"--record код 0 ({out[-80:]})" if rc else "--record код 0", 0, rc)
    check("источники начались в прошлом окне: карточек нет", [], [k for k in judged if young.calls(f"self-sensors:{k}")])
    check("источники старше прошлого окна: вердикты «хуже»", ["хуже"] * 3, verdicts(worsened_stand(tmp / "old")))
    archived = worsened_stand(tmp / "archived", young=True)
    archived.message(BEFORE_WINDOWS, "Да")
    (archived.log / "archive").mkdir()
    month = datetime.date.fromtimestamp(BEFORE_WINDOWS).strftime("%Y-%m")
    stamp = datetime.datetime.fromtimestamp(BEFORE_WINDOWS, datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")
    (archived.log / "archive" / f"tokens-{month}-20261209-0302.jsonl.gz").write_bytes(
        gzip.compress(json.dumps({"ts": stamp, "in": 1, "out": 0}).encode()))
    check("старые токены сжаты в archive/: журнал не помолодел, вердикты «хуже»", ["хуже"] * 3, verdicts(archived))
    new_map = worsened_stand(tmp / "map")
    subprocess.run(["git", "init", "-q", str(new_map.project)], check=True, capture_output=True)
    commit_mechanisms(new_map, 10, END - 8 * DAY)
    check("карта родилась в прошлом окне: датчики с «закрыто» null, внимание судится", ["хуже", None, None],
          verdicts(new_map))
    # Живую карту коммитят каждый день: начало — первый её коммит, а не последний.
    old_map = worsened_stand(tmp / "old-map")
    subprocess.run(["git", "init", "-q", str(old_map.project)], check=True, capture_output=True)
    commit_mechanisms(old_map, 10, BEFORE_WINDOWS)
    old_map.map.write_text(old_map.map.read_text(encoding="utf-8") + "# правка\n", encoding="utf-8")
    commit_mechanisms(old_map, 10, IN_CURRENT)
    check("старую карту правили в текущем окне: база есть, вердикты «хуже»", ["хуже"] * 3, verdicts(old_map))
    # Край окна — полночь, он лежит между END − 15 и END − 14 суток.
    for days, expected in ((13, [None] * 3), (15, ["хуже"] * 3)):
        edge = worsened_stand(tmp / f"edge-{days}", young=True)
        edge.message(END - days * DAY - 60, "Да")
        edge.tokens(END - days * DAY - 60, 1, 0)
        check(f"источники начались за {days} суток до конца окон: {'базы нет' if days == 13 else 'база есть'}",
              expected, verdicts(edge))


CASES = (case_classifier, case_quote, case_windows, case_closed, case_minimum,
         case_record_once, case_worse, case_attention_fewer_ideas, case_resolve, case_empty, case_token_window,
         case_own_alerts, case_alert_refused, case_closed_window, case_closed_by_history,
         case_whole_days, case_accepted_not_dated, case_empty_past, case_named_inbox,
         case_token_archive, case_creation_first_window, case_attention_false_reminders,
         case_weeding_not_closed, case_creation_counts_product,
         case_mass_weeding_without_reason, case_source_younger_than_window)


# ── стенд не протёк ────────────────────────────────────────────────────────

def live_state() -> dict:
    """Боевые карта и журналы. Журнал тревог пишут и живые сторожа во время
    прогона, а карту правят соседние задачи, поэтому судятся не sha, а числа
    строк и карточек с ключом self-sensors."""
    log = Path(конфиг()["LOG_DIR"])
    own = sum(1 for r in jsonl_rows(log / ALERT_JOURNAL)
              if str(r.get("ключ", "")).startswith("self-sensors:"))
    cards = sum(1 for line in (yaml.safe_load(LIVE_MAP.read_text(encoding="utf-8")) or {}).get("lines") or []
                for task in line.get("tasks") or []
                if str(task.get("источник", "")).startswith("тревога:self-sensors:"))
    return {"карточек self-sensors в карте": cards, "журнал датчиков": sha1(log / SENSORS_JOURNAL),
            "строк self-sensors в журнале тревог": own}


def main() -> int:
    check("код scripts/self-sensors.py существует", True, SENSORS.is_file())
    check("конфиг self-sensors.yaml существует", True, CONFIG_SOURCE.is_file())
    if not (SENSORS.is_file() and CONFIG_SOURCE.is_file()):
        missing = "нет scripts/self-sensors.py" if not SENSORS.is_file() else "нет self-sensors.yaml"
        print(f"self-sensors проба: случаев {cases.paths}, падений {cases.failures} — "
              f"{missing}, случаи 1–17 не прогнаны")
        return 1
    before = live_state()
    with tempfile.TemporaryDirectory(prefix="self-sensors-probe-") as tmp:
        for case in CASES:
            try:
                case(Path(tmp) / case.__name__)
            except Exception as error:  # падение случая — провал, а не тишина
                check(f"{case.__name__} дошёл до конца", "дошёл",
                      f"упал: {type(error).__name__}: {error}")
    check("боевые карта и журналы не тронуты", before, live_state())
    print(f"self-sensors проба: случаев {cases.paths}, падений {cases.failures}")
    return 0 if cases.ok else 1


if __name__ == "__main__":
    sys.exit(main())
