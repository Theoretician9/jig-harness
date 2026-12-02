#!/usr/bin/env python3
"""Пробы поезда выпусков по расписанию scripts/release-train.py — до кода (фаза 2).

Спека поезда выпусков: §4.2 (состояния среза 1–5), §4.1/§4.4
(журнал release-train.jsonl, хэши среза открыты — DIGEST_KEYS), §5.1 (ход, оповещение,
перезапуск словом владельца), §5.2 (согласие на 30 суток, вариант 1), §5.3 (замок, нет прошлого тега),
§11 «Фаза 2». Договор — контракт задачи (pretask.yaml), трейлер Dev-Map коммита.

Что проба ждёт от кода (сверх спеки, договор берёт сторону):
  * корни: проект — PROJECT_DIR из install.conf (HARNESS_INSTALL_CONF), пакет —
    config.katalog_paketa() (HARNESS_STARTER), журналы — HARNESS_LOG_DIR; cwd пробы — не проект;
  * ключи RELEASE_TRAIN_AT («ЧЧ:ММ», пусто — поезд выключен), RELEASE_TRAIN_NOTICE_MIN — из
    HARNESS_CONF; потолок согласия — release-train.yaml `согласие.потолок_сут` проекта;
  * поезд зовёт `bash $PROJECT_DIR/scripts/publish.sh --поезд [<sha пакета>]`, канал —
    `bash $PROJECT_DIR/scripts/tg_send.sh "<текст>"`, карточки —
    `python3 $PROJECT_DIR/scripts/alert-task.py --key release-train:<…> --title … --text …`;
    вердикт publish.sh читает из ПОСЛЕДНЕЙ строки train.step журнала, дописанной после зова;
  * `--ход [--на ISO]` — заход расписания (cron каждые 5 мин): до окна — ничего; в окне
    [AT − NOTICE_MIN, AT) — одно оповещение на день; с AT — один поезд на день;
  * `--сухо --на ISO` — печать «срез: … », «состав: … », «решение: … »; ни publish.sh, ни
    канала, ни строки train.day;
  * `--согласие [--на ISO]` — суд согласия: код 0 и «согласие: есть … до <ISO>», иначе 1 и причина;
  * строки поезда — events.emit в журнал release-train (src scripts/release-train.py):
    train.notice и train.day; в data — «на» (логическое время хода, ISO), у train.day —
    «состояние» 1–5 (None, если поезд не поехал до ворот), «решение», «причина», «срез_проекта»,
    «срез_пакета» (у выпуска — ВЫПУЩЕННЫЙ срез), «тег»;
  * согласие — $LOG_DIR/release-train-consent.json {v, источник: "inbox", id_входящего,
    цитата, до}; судья: id есть в inbox.jsonl (owner_word, с message_id) и чат строки — чат
    владельца (TG_CHAT_ID паспорта), ТЕКСТ входящего — сама фраза согласия (та же функция
    разбора, что у on_inbox: «согласен на поезд[.]», без вопроса и оговорок), цитата равна
    всему тексту, «дано» = ts входящего, до ≤ дано + min(потолок_сут, 30), на ≤ до, после
    «дано» нет «останови поезд»; «Стоп» (первое слово) после оповещения дня и до выхода —
    поезд дня отменён, запись цела;
  * согласие кнопкой — «Да» владельца (from_id) на просьбу вида «поезд», цель «поезд»
    (consent-requests.jsonl / consent-buttons.jsonl, owner_word): срок — момент «Да» +
    min(потолок_сут, 30);
  * on_inbox (`train_consent.py inbox <log_dir> <id>`) сам отвечает владельцу через
    tg_send.sh проекта: «записано до <дата>», «снято»; на «перезапусти поезд» при годном
    согласии (записью или кнопкой) — «принято, поезд пойдёт в ближайший ход»;
  * в срок поезд зовёт publish.sh со срезом пакета ИЗ ОПОВЕЩЕНИЯ дня (train.notice), а не HEAD;
  * перезапуск (решение управляющего 20.11): годное слово «перезапусти поезд» за день (текст
    входящего — сама фраза, цитата — весь текст, чат владельца) — ближайший ход cron БЕЗ флага
    едет вне расписания на СВЕЖЕМ срезе (HEAD на момент хода), владельцу — срез и состав; слово
    снимает более ранний «Стоп» дня и действует один раз;
  * допуск — один суд train_consent.admit: ход и замок 2 publish.sh (deploy_guard) судят
    одинаково; расписание (RELEASE_TRAIN_AT, NOTICE_MIN) — из ручек носителя, как у admit;
  * «Стоп» владельца — сообщение «поезд дня отменён по твоему слову», карточки «починка» нет;
  * `--на` в `--ход` принимается только с носителем стенда: из командной строки — отказ;
  * отказ publish.sh, кроме «уже идёт», — одно сообщение владельцу и карточка уровня
    «починка»; «уже идёт» — молча; «не пойдёт: нет согласия» — только при переходе.
  * F8 (решение владельца 20.11): слово, открывающее выпуск (согласие, «перезапусти поезд»), годно,
    только если Telegram его подтвердил; кнопка «Да» вида «поезд» согласием на срок не служит.
Носитель слова владельца на стенде — owner_word.Носитель стенда (обёртка, как в
test_consent_buttons.py): окружение судье не хозяин. Telegram стенда — подставной Bot API
(scripts/lib/bot_api_stub.py), у каждого стенда свой: слова стенда «есть в Telegram», если стенд
не сказал иного (say(real=False) — подложная строка журнала входящих).
Механизм — рядом или HARNESS_RELEASE_TRAIN (дверь для мутаций копии).

Прогон: python3 scripts/test_release_train.py [--случай <имя>]
(и `python3 scripts/release-train.py --selftest` — тот же прогон).
"""
from __future__ import annotations

import datetime as dt
import fcntl
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
# Заглушка Bot API — помощник пробы, берётся рядом с пробой, а не у механизма под дверью.
sys.path.insert(0, str(HERE / "lib"))
from bot_api_stub import BotApi, write_token  # noqa: E402
TRAIN = Path(os.environ.get("HARNESS_RELEASE_TRAIN") or HERE / "release-train.py")
LIB = TRAIN.parent / "lib"
# Замок 2 стенда GuardStand — НАСТОЯЩИЕ ворота: рядом с поездом или копия мутации.
GUARD = Path(os.environ.get("DEPLOY_GUARD_UNDER_TEST") or TRAIN.parent / "deploy_guard.py")
GIT_ENV = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
           "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"}
DAY = "2026-11-18"
TZ = "+05:00"
CONSENT_QUOTE = "согласен на поезд"
CONSENT_ID = "501"
CONSENT_TS = f"2026-11-10T10:00:00{TZ}"
CONSENT_UNTIL = f"2026-12-10T10:00:00{TZ}"
OWNER = "4242"
VERIFY_CHAT = "-1007770001"
# Подставные Bot API стендов текущего случая: закрываются после случая.
STUBS: list[BotApi] = []
HEX40 = re.compile(r"^[0-9a-f]{40}$")


def at(hhmm: str, day: str = DAY) -> str:
    return f"{day}T{hhmm}:00{TZ}"


# Носитель стенда в процессе поезда: судья согласия берёт owner_word.носитель.
RUNNER = r"""
import dataclasses, json, pathlib, runpy, sys
spec = json.loads(sys.argv[1])
sys.path.insert(0, spec["lib"])
import owner_word
extra = {"bot_api": spec["bot_api"]} if "bot_api" in {f.name for f in dataclasses.fields(owner_word.Носитель)} else {}
carrier = owner_word.Носитель(папка=pathlib.Path(spec["папка"]), uid=None, паспорт=spec["паспорт"],
                              граница=pathlib.Path(spec["граница"]), окно_мин=60,
                              срок_кнопки_мин=15, ручки=spec["ручки"], **extra)
owner_word.носитель = lambda: carrier
sys.argv = spec["argv"]
runpy.run_path(spec["argv"][0], run_name="__main__")
"""

# Писатель согласия (on_inbox) строит носитель сам, с боевым адресом Bot API: стенд подменяет
# константу адреса на свой подставной Telegram, иначе стенд ходил бы в настоящий.
ON_INBOX_RUNNER = r"""
import json, runpy, sys
spec = json.loads(sys.argv[1])
sys.path.insert(0, spec["lib"])
import owner_word
owner_word.LIVE_BOT_API = spec["bot_api"]
sys.argv = spec["argv"]
runpy.run_path(spec["argv"][0], run_name="__main__")
"""

# Заглушка publish.sh: как боевой — замок release-train.lock без ожидания, строка train.step
# на каждый ход (и на отказ замка), вердикт по плану стенда. Ключ плана — sha пакета из довода
# или «head»; срез проекта — из карты стенда «пакет → проект».
STUB_PUBLISH_PY = r"""
import fcntl, json, os, subprocess, sys, time
LOG, PKG, PROJ = sys.argv[1], sys.argv[2], sys.argv[3]
args = sys.argv[4:]
plan = json.load(open(os.path.join(LOG, "stub-publish-plan.json"), encoding="utf-8"))
slices = json.load(open(os.path.join(LOG, "stub-slices.json"), encoding="utf-8"))
arg = args[1] if len(args) > 1 and args[0] == "--поезд" else ""
pkg = arg or subprocess.run(["git", "-C", PKG, "rev-parse", "HEAD"], capture_output=True,
                            text=True).stdout.strip()
proj = slices.get(pkg) or subprocess.run(["git", "-C", PROJ, "rev-parse", "master"],
                                         capture_output=True, text=True).stdout.strip()
step = dict(plan.get(arg or "head") or {"состояние": "красный выбор", "красные": "нет плана"})

def row(data, outcome):
    data = {"срез_проекта": proj, "срез_пакета": pkg, "прошлый_тег": "v0.1.0", **data}
    line = {"v": 1, "ts": time.strftime("%Y-%m-%dT%H:%M:%S+05:00"), "src": "scripts/publish.sh",
            "event": "train.step", "outcome": outcome, "data": data}
    with open(os.path.join(LOG, "release-train.jsonl"), "a", encoding="utf-8") as fh:
        fh.write(json.dumps(line, ensure_ascii=False) + "\n")

def log(word):
    with open(os.path.join(LOG, "stub-publish.log"), "a", encoding="utf-8") as fh:
        fh.write(json.dumps({"доводы": args, "замок": word}, ensure_ascii=False) + "\n")

lock = open(os.path.join(LOG, "release-train.lock"), "a")
try:
    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
except BlockingIOError:
    log("занято")
    print(f"ОТКАЗ: поезд уже идёт — замок {LOG}/release-train.lock занят другим ходом")
    row({"состояние": "отказ", "ворота": ""}, "refused")
    sys.exit(1)
log("взял")
if "без_строки" in step:
    # Отказ до строки train.step (замок 2, грязное дерево, сеть): только вывод и код.
    print(step.get("вывод") or "ОТКАЗ")
    sys.exit(int(step["без_строки"]))
time.sleep(float(step.pop("сон", 0)))
state = step["состояние"]
green = state in ("выпущен", "ворота зелёные", "нечего везти")
step.setdefault("ворота", "зелёные" if green else state)
row(step, "ok" if green else "refused")
print(f"заглушка publish.sh: {state}")
sys.exit(0 if green else 1)
"""

# Заглушка publish.sh стенда GuardStand: ворота (замок 1) — план стенда, затем НАСТОЯЩИЙ замок 2 —
# deploy_guard.нет_согласия("публикация") с --поезд-согласие и --просить, как предполётный зов
# publish.sh. Часы машины стенда — stub-clock.json (момент хода «--на»): ход и замок судят один миг,
# иначе admit по часам машины судил бы другой день. Кнопку замок не просит по-настоящему: просьбу
# считает заглушка (поле «кнопка» строки зова). «слова_во_время_ворот» плана — слово владельца,
# сказанное, пока шли ворота: оно ложится в журнал входящих до суда замка 2.
GUARD_PUBLISH_PY = r"""
import contextlib, dataclasses, importlib.util, io, json, os, pathlib, subprocess, sys, time
LOG, PKG, GUARD, LIB = sys.argv[1:5]
args = sys.argv[5:]
def load(name):
    with open(os.path.join(LOG, name), encoding="utf-8") as fh:
        return json.load(fh)
clock = float(load("stub-clock.json")["сейчас"])
time.time = lambda: clock
def stamp(moment):
    return time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(moment))
plan, slices, spec = load("stub-publish-plan.json"), load("stub-slices.json"), load("carrier.json")
arg = args[1] if len(args) > 1 and args[0] == "--поезд" else ""
pkg = arg or subprocess.run(["git", "-C", PKG, "rev-parse", "HEAD"], capture_output=True,
                            text=True).stdout.strip()
step = dict(plan.get(pkg) or plan.get("head") or {"состояние": "красный выбор", "красные": "нет плана"})
words = step.pop("слова_во_время_ворот", [])

def row(data, outcome):
    data = {"срез_проекта": slices.get(pkg, ""), "срез_пакета": pkg, "прошлый_тег": "v0.1.0", **data}
    line = {"v": 1, "ts": stamp(clock), "src": "scripts/publish.sh", "event": "train.step",
            "outcome": outcome, "data": data}
    with open(os.path.join(LOG, "release-train.jsonl"), "a", encoding="utf-8") as fh:
        fh.write(json.dumps(line, ensure_ascii=False) + "\n")

def log(**kw):
    with open(os.path.join(LOG, "stub-publish.log"), "a", encoding="utf-8") as fh:
        fh.write(json.dumps({"доводы": args, "замок": "взял", **kw}, ensure_ascii=False) + "\n")

if step["состояние"] != "выпущен":
    log(замок2="не судился")
    row(step, "refused")
    print(f"заглушка publish.sh: {step['состояние']}")
    sys.exit(1)
for word in words:
    with open(os.path.join(LOG, "inbox.jsonl"), "a", encoding="utf-8") as fh:
        fh.write(json.dumps({"ts": stamp(clock - 60), "message_id": word["id"], "chat_id": "4242",
                             "text": word["text"]}, ensure_ascii=False) + "\n")
sys.path.insert(0, LIB)
found = importlib.util.spec_from_file_location("deploy_guard", GUARD)
g = importlib.util.module_from_spec(found)
found.loader.exec_module(g)
extra = {"bot_api": spec["bot_api"]} if "bot_api" in {f.name for f in dataclasses.fields(g.слово_вл.Носитель)} else {}
carrier = g.слово_вл.Носитель(папка=pathlib.Path(spec["папка"]), uid=None, паспорт=spec["паспорт"],
                              граница=pathlib.Path(spec["граница"]), окно_мин=60, срок_кнопки_мин=15,
                              ручки=spec["ручки"], **extra)
g.слово_вл.носитель = lambda: carrier
g._предмет = lambda действие: ("срез-стенда", None)
g.ПОЕЗД_СОГЛАСИЕ, g.ПРОСИТЬ = True, True
asked = []
g.слово_вл.попросить_кнопку = lambda *a, **k: (asked.append(a), (0, "кнопка попрошена (заглушка)"))[1]
out = io.StringIO()
with contextlib.redirect_stdout(out):
    refusal = g.нет_согласия("публикация")
log(замок2="открыт" if refusal is None else "закрыт", суд=out.getvalue().strip()[-400:],
    отказ=refusal or "", кнопка=len(asked))
if refusal is not None:
    print(out.getvalue(), end="")
    print(f"ОТКАЗ: замок 2 — {refusal}")
    sys.exit(1)
row(step, "ok")
print(f"заглушка publish.sh: выпущен {step.get('тег')}")
"""

STUB_TG = """#!/usr/bin/env bash
printf '%s' "$*" | tr '\\n' ' ' >> "{log}/stub-tg.log"; echo >> "{log}/stub-tg.log"
"""
STUB_ALERT = """#!/usr/bin/env python3
import json, sys
with open("{log}/stub-alert.log", "a", encoding="utf-8") as fh:
    fh.write(json.dumps(sys.argv[1:], ensure_ascii=False) + "\\n")
"""
RELEASE_TRAIN_YAML = """ядро:
  - имя: секреты по диапазону
    команда: "true"
ядро_потолок_мин: 10
выбор: {{ потолок_мин: 30 }}
согласие: {{ срок_среза_ч: 24, потолок_сут: {cap} }}
окно_срезов: 20
"""
DEV_MAP = """lines:
  - id: harness
    tasks:
      - {id: hr.a, status: done, title: проверенная}
      - {id: hr.b, status: test, title: непроверенная}
"""

checked = 0
failed = 0


def check(name: str, want, got) -> None:
    global checked, failed
    checked += 1
    ok = want == got
    if not ok:
        failed += 1
    print(f"  {'ок   ' if ok else 'ПЛОХО'} {name}" + ("" if ok else f": ждали {want!r}, получили {got!r}"))


def git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True,
                          env={**os.environ, **GIT_ENV}).stdout.strip()


def commit(repo: Path, message: str) -> str:
    git(repo, "commit", "-q", "--allow-empty", "-m", message)
    return git(repo, "rev-parse", "HEAD")


class Stand:
    """Проект и пакет git со срезами S0/P0 (прошлый выпуск v0.1.0), S1/P1 (hr.a), S2/P2 (hr.b)."""

    def __init__(self, root: Path, name: str, *, train_at: str = "12:00", notice_min: str = "60",
                 cap_days: int = 30, package_after: bool = True, released: bool = True,
                 consent: dict | None | bool = True):
        self.yard = root / name
        self.logs = self.yard / "log"
        self.api = BotApi()
        STUBS.append(self.api)
        self.proj = self.yard / "proj"
        self.pkg = self.yard / "pkg"
        for d in (self.logs, self.proj / "scripts", self.proj / "harness" / "config", self.pkg):
            d.mkdir(parents=True)
        git(self.proj, "init", "-q", "-b", "master")
        git(self.pkg, "init", "-q", "-b", "master")
        (self.proj / "dev-map.yaml").write_text(DEV_MAP, encoding="utf-8")
        (self.proj / "harness" / "config" / "release-train.yaml").write_text(
            RELEASE_TRAIN_YAML.format(cap=cap_days), encoding="utf-8")
        (self.proj / "scripts" / "stub_publish.py").write_text(STUB_PUBLISH_PY, encoding="utf-8")
        (self.proj / "scripts" / "publish.sh").write_text(
            "#!/usr/bin/env bash\nexec python3 \"$(dirname \"$0\")/stub_publish.py\" "
            f"'{self.logs}' '{self.pkg}' '{self.proj}' \"$@\"\n", encoding="utf-8")
        (self.proj / "scripts" / "tg_send.sh").write_text(STUB_TG.format(log=self.logs), encoding="utf-8")
        (self.proj / "scripts" / "alert-task.py").write_text(STUB_ALERT.format(log=self.logs), encoding="utf-8")
        git(self.proj, "add", "-A")
        self.s_old = commit(self.proj, "до прошлого выпуска\n\nDev-Map: hr.old")
        self.p_old = commit(self.pkg, "пакет до прошлого выпуска")
        self.s0 = commit(self.proj, "прошлый выпуск")
        self.p0 = commit(self.pkg, "пакет прошлого выпуска")
        self.s1, self.p1, self.s2, self.p2 = self.s0, self.p0, self.s0, self.p0
        if package_after:
            self.s1 = commit(self.proj, "правка а\n\nDev-Map: hr.a")
            self.p1 = commit(self.pkg, "пакет а")
            self.s2 = commit(self.proj, "правка б\n\nDev-Map: hr.b")
            self.p2 = commit(self.pkg, "пакет б")
        self.write_json("stub-slices.json", {self.p_old: self.s_old, self.p0: self.s0,
                                             self.p1: self.s1, self.p2: self.s2})
        self.plan({})
        (self.logs / "release-train.jsonl").write_text("", encoding="utf-8")
        if released:
            self.journal_row({"состояние": "выпущен", "тег": "v0.1.0", "срез_проекта": self.s0,
                              "срез_пакета": self.p0, "ворота": "зелёные"})
        (self.logs / "inbox.jsonl").write_text("", encoding="utf-8")
        self.say(CONSENT_TS, CONSENT_QUOTE, CONSENT_ID)
        if consent is True:
            self.consent()
        elif isinstance(consent, dict):
            self.consent(**consent)
        install = {"LOG_DIR": str(self.logs), "PROJECT_DIR": str(self.proj), "AUTONOMY": "full",
                   "TG_CHAT_ID": OWNER, "TG_TOKEN_FILE": str(write_token(self.yard)),
                   "TG_VERIFY_CHAT_ID": VERIFY_CHAT}
        harness = {"RELEASE_TRAIN_AT": train_at, "RELEASE_TRAIN_NOTICE_MIN": notice_min,
                   "STARTER_DIR": str(self.pkg)}
        self.install = self.yard / "install.conf"
        self.harness = self.yard / "harness.conf"
        self.install.write_text("".join(f'{k}="{v}"\n' for k, v in install.items()), encoding="utf-8")
        self.harness.write_text("".join(f'{k}="{v}"\n' for k, v in harness.items()), encoding="utf-8")
        self.passport, self.knobs = install, harness
        self.mark = 0
        # Пояс стенда — пояс его времён (+05:00): admit режет сутки и AT по местному поясу
        # процесса, и на машине в другом поясе «12:05+05:00» был бы до выхода.
        # Паспорт стенда — и в окружение: config.конфиг() ставит окружение выше файла, а ворота
        # поезда экспортируют PROJECT_DIR дерева среза — ход стенда звал бы его publish.sh.
        self.env = {**os.environ, **GIT_ENV, **install, "HARNESS_INSTALL_CONF": str(self.install),
                    "HARNESS_CONF": str(self.harness), "HARNESS_LOG_DIR": str(self.logs),
                    "HARNESS_STARTER": str(self.pkg), "TZ": "<+05>-5"}

    def write_json(self, name: str, data) -> None:
        (self.logs / name).write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")

    def plan(self, plan: dict) -> None:
        self.write_json("stub-publish-plan.json", plan)

    def journal_row(self, data: dict, *, src: str = "scripts/publish.sh", event: str = "train.step",
                    journal: str = "release-train.jsonl") -> None:
        line = {"v": 1, "ts": f"2026-11-17T09:00:00{TZ}", "src": src, "event": event, "outcome": "ok",
                "data": {"прошлый_тег": "v0.1.0", **data}}
        with open(self.logs / journal, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(line, ensure_ascii=False) + "\n")

    def green_slice(self, pkg: str, proj: str, **kw) -> None:
        self.journal_row({"состояние": "ворота зелёные", "срез_проекта": proj, "срез_пакета": pkg,
                          "ворота": "зелёные"}, **kw)

    def say(self, ts: str, text: str, message_id: str, chat: str = OWNER, *, real: bool = True) -> None:
        """Строка журнала входящих; real — то же сообщение есть в Telegram стенда (в чате chat)."""
        with open(self.logs / "inbox.jsonl", "a", encoding="utf-8") as fh:
            fh.write(json.dumps({"ts": ts, "message_id": message_id, "chat_id": chat, "text": text},
                                ensure_ascii=False) + "\n")
        if real:
            self.api.put(chat, message_id, text, dt.datetime.fromisoformat(ts).timestamp())

    def on_inbox(self, message_id: str) -> tuple[int, str]:
        """Зов писателя согласия, как его зовёт диспетчер: `train_consent.py inbox <log> <id>`."""
        spec = {"lib": str(LIB), "bot_api": self.api.url,
                "argv": [str(LIB / "train_consent.py"), "inbox", str(self.logs), message_id]}
        proc = subprocess.run([sys.executable, "-I", "-c", ON_INBOX_RUNNER, json.dumps(spec, ensure_ascii=False)],
                              cwd=str(self.yard), env=self.env, capture_output=True, text=True, timeout=60)
        return proc.returncode, proc.stdout + proc.stderr

    def consent_record(self) -> dict | None:
        path = self.logs / "release-train-consent.json"
        return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None

    def button(self, yes_ts: str, *, from_id: str = "4242", request: bool = True,
               after: tuple[str, str] | None = None) -> None:
        """Просьба ask-consent вида «поезд» и «Да» по кнопке (конверты events.emit, как пишут
        ask-consent и диспетчер); after — ещё одно нажатие владельца (событие, ts) позже «Да»."""
        def envelope(ts: str, event: str, data: dict) -> str:
            return json.dumps({"v": 1, "ts": ts, "src": "scripts/tg-dispatcher.sh", "event": event,
                               "outcome": "ok", "data": {"вид": "поезд", "цель": "поезд",
                                                         "nonce": "n" * 22, **data}}, ensure_ascii=False)
        asked = envelope(f"2026-11-10T09:55:00{TZ}", "consent.request", {"почему": "поезд выпусков"})
        (self.logs / "consent-requests.jsonl").write_text(asked + "\n" if request else "", encoding="utf-8")
        rows = [envelope(yes_ts, "consent.yes", {"from_id": from_id})]
        if after:
            rows.append(envelope(after[1], after[0], {"from_id": "4242"}))
        (self.logs / "consent-buttons.jsonl").write_text("\n".join(rows) + "\n", encoding="utf-8")

    def add_slice(self, task: str) -> tuple[str, str]:
        """Ещё один срез проекта и пакета — влитое после оповещения."""
        proj = commit(self.proj, f"правка {task}\n\nDev-Map: {task}")
        pkg = commit(self.pkg, f"пакет {task}")
        slices = json.loads((self.logs / "stub-slices.json").read_text(encoding="utf-8"))
        self.write_json("stub-slices.json", {**slices, pkg: proj})
        return proj, pkg

    def consent(self, **over) -> None:
        record = {"v": 1, "источник": "inbox", "id_входящего": CONSENT_ID, "цитата": CONSENT_QUOTE,
                  "до": CONSENT_UNTIL, **over}
        self.write_json("release-train-consent.json", record)

    def notice(self, day: str = DAY) -> None:
        """Заход 11:05 — оповещение дня; сообщения владельцу дальше считает said()."""
        self.train("--ход", "--на", at("11:05", day))
        self.mark = len(self.messages())

    def go(self, day: str = DAY) -> tuple[int, str]:
        """День по расписанию: оповещение 11:05, затем ход 12:05 (без оповещения поезд не идёт)."""
        self.notice(day)
        return self.train("--ход", "--на", at("12:05", day))

    def said(self) -> list[str]:
        """Сообщения владельцу после последнего оповещения стенда."""
        return self.messages()[self.mark:]

    def train(self, *args: str, timeout: int = 60) -> tuple[int, str]:
        spec = {"lib": str(LIB), "папка": str(self.logs), "паспорт": self.passport, "граница": str(self.yard),
                "ручки": self.knobs, "bot_api": self.api.url, "argv": [str(TRAIN), *args]}
        try:
            proc = subprocess.run([sys.executable, "-I", "-c", RUNNER, json.dumps(spec, ensure_ascii=False)],
                                  cwd=str(self.yard), env=self.env, capture_output=True, text=True,
                                  timeout=timeout)
        except subprocess.TimeoutExpired:
            return -9, "предел времени"
        if os.environ.get("PROBE_VERBOSE"):
            print(f"    [{' '.join(args)}] код {proc.returncode}: {(proc.stdout + proc.stderr)[-600:]}")
        return proc.returncode, proc.stdout + proc.stderr

    def start(self, *args: str) -> subprocess.Popen:
        spec = {"lib": str(LIB), "папка": str(self.logs), "паспорт": self.passport, "граница": str(self.yard),
                "ручки": self.knobs, "bot_api": self.api.url, "argv": [str(TRAIN), *args]}
        return subprocess.Popen([sys.executable, "-I", "-c", RUNNER, json.dumps(spec, ensure_ascii=False)],
                                cwd=str(self.yard), env=self.env, stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, text=True)

    def rows(self, event: str) -> list[dict]:
        found = []
        for line in (self.logs / "release-train.jsonl").read_text(encoding="utf-8").splitlines():
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if row.get("src") == "scripts/release-train.py" and row.get("event") == event:
                found.append(row)
        return found

    def raw_rows(self, event: str) -> list[str]:
        return [line for line in (self.logs / "release-train.jsonl").read_text(encoding="utf-8").splitlines()
                if f'"event": "{event}"' in line and "scripts/release-train.py" in line]

    def publish_calls(self) -> list[dict]:
        path = self.logs / "stub-publish.log"
        if not path.exists():
            return []
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]

    def published_args(self) -> list[list[str]]:
        return [c["доводы"] for c in self.publish_calls() if c["замок"] == "взял"]

    def messages(self) -> list[str]:
        path = self.logs / "stub-tg.log"
        return [line for line in path.read_text(encoding="utf-8").splitlines() if line.strip()] if path.exists() else []

    def alerts(self) -> list[list[str]]:
        path = self.logs / "stub-alert.log"
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()] if path.exists() else []

    def day(self) -> dict:
        """data последней строки train.day — или {}."""
        rows = self.rows("train.day")
        return rows[-1]["data"] if rows else {}


class GuardStand(Stand):
    """Стенд с НАСТОЯЩИМ замком 2 за заглушкой publish.sh (GUARD_PUBLISH_PY, ворота GUARD).

    Простая заглушка правду замка не видит: ход поезда и замок 2 расходились (ревью К-н1), а
    пробы были зелёными. Здесь publish.sh судит тем же deploy_guard, что в бою; AUTONOMY=semi —
    самый строгий путь ворот (ручки не отпускают суд)."""

    def __init__(self, root: Path, name: str, **kw):
        super().__init__(root, name, **kw)
        (self.proj / "scripts" / "stub_guard_publish.py").write_text(GUARD_PUBLISH_PY, encoding="utf-8")
        (self.proj / "scripts" / "publish.sh").write_text(
            "#!/usr/bin/env bash\nexec python3 \"$(dirname \"$0\")/stub_guard_publish.py\" "
            f"'{self.logs}' '{self.pkg}' '{GUARD}' '{LIB}' \"$@\"\n", encoding="utf-8")
        self.passport["AUTONOMY"] = "semi"
        self.write_json("carrier.json", {"папка": str(self.logs), "паспорт": self.passport,
                                         "граница": str(self.yard), "ручки": self.knobs,
                                         "bot_api": self.api.url})
        self.write_json("stub-clock.json", {"сейчас": dt.datetime.fromisoformat(at("12:05")).timestamp()})

    def train(self, *args: str, timeout: int = 60) -> tuple[int, str]:
        if "--на" in args:
            moment = dt.datetime.fromisoformat(args[args.index("--на") + 1]).timestamp()
            self.write_json("stub-clock.json", {"сейчас": moment})
        return super().train(*args, timeout=timeout)

    def locks(self) -> list[str]:
        """Исход замка 2 по зовам publish.sh: «открыт», «закрыт», «не судился» (красные ворота)."""
        return [c.get("замок2", "") for c in self.publish_calls()]

    def steps(self) -> list[dict]:
        """data строк train.step, которые написала заглушка publish.sh (без прошлого выпуска стенда)."""
        rows = [json.loads(line) for line in
                (self.logs / "release-train.jsonl").read_text(encoding="utf-8").splitlines() if line.strip()]
        return [r["data"] for r in rows if r.get("src") == "scripts/publish.sh"
                and r.get("event") == "train.step" and not r["ts"].startswith("2026-11-17")]


RELEASED = {"состояние": "выпущен", "тег": "v0.2.0"}
RESTART_PHRASE = "перезапусти поезд"


def restart(s: Stand, when: str, mid: str, text: str = RESTART_PHRASE, chat: str = "4242",
            day: str = DAY) -> list[str]:
    """Слово владельца и его разбор диспетчером (on_inbox), как в бою; → ответы владельцу на слово."""
    before = len(s.messages())
    s.say(at(when, day), text, mid, chat=chat)
    s.on_inbox(mid)
    return s.messages()[before:]


def stopped_day(s: Stand) -> None:
    """Оповещение 11:05, «Стоп» 11:30, ход по расписанию 12:05 — поезд дня отменён словом владельца."""
    s.notice()
    s.say(at("11:30"), "Стоп", "801")
    s.train("--ход", "--на", at("12:05"))


def has(text: str, *parts: str) -> bool:
    return all(part in text for part in parts)


# ── стенд жив: заглушка publish.sh сама по себе пишет строку и держит замок ──────────────
def case_stand_alive(root: Path) -> None:
    s = Stand(root, "стенд")
    s.plan({"head": {"состояние": "выпущен", "тег": "v0.2.0"}})
    proc = subprocess.run(["bash", str(s.proj / "scripts" / "publish.sh"), "--поезд"], env=s.env,
                          capture_output=True, text=True)
    check("стенд: заглушка publish.sh — код 0 на «выпущен»", 0, proc.returncode)
    check("стенд: заглушка пишет train.step со срезом P2", s.p2,
          json.loads((s.logs / "release-train.jsonl").read_text(encoding="utf-8").splitlines()[-1])["data"]
          .get("срез_пакета"))
    with open(s.logs / "release-train.lock", "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        busy = subprocess.run(["bash", str(s.proj / "scripts" / "publish.sh"), "--поезд"], env=s.env,
                              capture_output=True, text=True)
    check("стенд: занятый release-train.lock — заглушка отказывает", (1, True),
          (busy.returncode, "уже идёт" in busy.stdout))


# ── §4.2 состояния среза ────────────────────────────────────────────────────────────────
def case_state1_nothing(root: Path) -> None:
    # Поломка, которую ловит: поезд зовёт publish.sh и шлёт владельцу «выпуск», когда везти нечего.
    s = Stand(root, "сост1", package_after=False)
    s.plan({"head": {"состояние": "выпущен", "тег": "v0.2.0"}, s.p0: {"состояние": "выпущен", "тег": "v0.2.0"}})
    code, out = s.go()
    check("сост1: код 0", 0, code)
    check("сост1: publish.sh не зван", [], s.published_args())
    check("сост1: владельцу ничего после оповещения", [], s.said())
    check("сост1: строка train.day, состояние 1", 1, s.day().get("состояние"))


def case_state2_green(root: Path) -> None:
    # И-3: владелец решал «Стоп» по составу оповещения — едет срез оповещения (P2), а не HEAD
    # пакета на 12:00 (P3, влито после оповещения: опоздавшее — следующий поезд, §5.1 п. 5).
    # Поломка, которую ловит: зов `--поезд` без sha (HEAD) или с HEAD; состав сообщения по master.
    s = Stand(root, "сост2")
    s.plan({"head": {"состояние": "выпущен", "тег": "v0.2.0"}, s.p2: {"состояние": "выпущен", "тег": "v0.2.0"}})
    s.train("--ход", "--на", at("11:05"))
    notices = s.rows("train.notice")
    check("сост2: оповещение записало срез пакета P2", [s.p2], [r["data"].get("срез_пакета") for r in notices])
    s.add_slice("hr.late")
    code, out = s.train("--ход", "--на", at("12:05"))
    check("сост2: код 0", 0, code)
    check("сост2: publish.sh зван один раз на срез оповещения P2, не на HEAD", [["--поезд", s.p2]],
          s.published_args())
    day = s.day()
    check("сост2: состояние 2", 2, day.get("состояние"))
    check("сост2: тег v0.2.0 в записи", "v0.2.0", day.get("тег"))
    check("сост2: срез_пакета записи — P2", s.p2, day.get("срез_пакета"))
    check("сост2: срез_проекта записи — S2", s.s2, day.get("срез_проекта"))
    msgs = [m for m in s.messages() if "Выпуск" in m]
    check("сост2: владельцу одно сообщение о выпуске (кроме оповещения)", 2, len(s.messages()))
    # Оглашение замка 3: непроверенное едет и названо (И-4), состав — числом, состав
    # выпущенного среза (hr.late не едет).
    check("сост2: сообщение — тег, «2 задач», «не проверено тобой 1», hr.b, без hr.late", True,
          len(msgs) == 1 and has(msgs[0], "v0.2.0", "2 задач", "не проверено тобой 1", "hr.b")
          and "hr.late" not in msgs[0])
    check("сост2: «на» строки — логическое время хода", at("12:05"), day.get("на"))


def case_journal_digests_open(root: Path) -> None:
    # §4.1: _scrub_string маскирует хэш как секрет, если ключа нет в DIGEST_KEYS; строка — через
    # events.emit (конверт v/ts/src/event), не print в файл.
    s = Stand(root, "хэши")
    s.plan({"head": {"состояние": "выпущен", "тег": "v0.2.0"}, s.p2: {"состояние": "выпущен", "тег": "v0.2.0"}})
    s.go()
    raw = s.raw_rows("train.day")
    check("хэши: строка train.day есть", True, bool(raw))
    row = json.loads(raw[-1]) if raw else {}
    check("хэши: конверт events.emit (v, ts, outcome)", True,
          row.get("v") == 1 and bool(row.get("ts")) and row.get("outcome") in ("ok", "refused", "error"))
    data = row.get("data") or {}
    check("хэши: срез_проекта открыт (40 hex)", True, bool(HEX40.match(str(data.get("срез_проекта")))))
    check("хэши: срез_пакета открыт (40 hex)", True, bool(HEX40.match(str(data.get("срез_пакета")))))


def case_state3_previous_green(root: Path) -> None:
    s = Stand(root, "сост3")
    s.green_slice(s.p1, s.s1)
    s.plan({"head": {"состояние": "красный выбор", "красные": "проба-икс"},
            s.p2: {"состояние": "красный выбор", "красные": "проба-икс"},
            s.p1: {"состояние": "выпущен", "тег": "v0.2.0"}})
    code, out = s.go()
    check("сост3: publish.sh — срез оповещения P2, затем прошлый зелёный срез P1", [["--поезд", s.p2], ["--поезд", s.p1]],
          s.published_args())
    day = s.day()
    check("сост3: состояние 3", 3, day.get("состояние"))
    check("сост3: выпущен срез P1 (срез_пакета записи)", s.p1, day.get("срез_пакета"))
    check("сост3: тег v0.2.0", "v0.2.0", day.get("тег"))
    msgs = s.said()
    check("сост3: владельцу одно сообщение", 1, len(msgs))
    check("сост3: сообщение — «прошл…» срез и имя красной", True,
          bool(msgs) and has(msgs[0], "прошл", "проба-икс"))
    keys = [a[a.index("--key") + 1] for a in s.alerts() if "--key" in a]
    check("сост3: карточка на красную проверку — ключ release-train:red-<sha1 имени>",
          [red_key("проба-икс")], keys)


def case_state3_foreign_green(root: Path) -> None:
    # Прошлый зелёный — только из СВОЕЙ записи: журнал очереди не годится (хэши скрыты, мимо очереди).
    s = Stand(root, "сост3-чужой")
    s.green_slice(s.p1, s.s1, journal="merge-queue.jsonl", src="scripts/merge-queue.py", event="mq.влито")
    s.plan({"head": {"состояние": "красный выбор", "красные": "проба-икс"},
            s.p2: {"состояние": "красный выбор", "красные": "проба-икс"},
            s.p1: {"состояние": "выпущен", "тег": "v0.2.0"}})
    s.go()
    check("сост3-чужой: зелёное из merge-queue.jsonl не берётся — один зов publish.sh",
          [["--поезд", s.p2]], s.published_args())
    day = s.day()
    check("сост3-чужой: состояние 3, без тега", (3, ""), (day.get("состояние"), day.get("тег") or ""))
    check("сост3-чужой: владельцу одно сообщение", 1, len(s.said()))
    # Н-4: здесь прошлого зелёного среза действительно нет — причина так и названа.
    check("сост3-чужой: причина и сообщение — «прошлого зелёного среза нет»", True,
          "прошлого зелёного среза нет" in (day.get("причина") or "")
          and any("прошлого зелёного среза нет" in m for m in s.said()))


def case_state3_older_than_tag(root: Path) -> None:
    # «новее прошлого тега»: зелёный срез ДО прошлого выпуска вёз бы назад.
    s = Stand(root, "сост3-старый")
    s.green_slice(s.p_old, s.s_old)
    s.plan({"head": {"состояние": "красный выбор", "красные": "проба-икс"},
            s.p2: {"состояние": "красный выбор", "красные": "проба-икс"},
            s.p_old: {"состояние": "выпущен", "тег": "v0.2.0"}})
    s.go()
    check("сост3-старый: срез старше прошлого тега не берётся", [["--поезд", s.p2]], s.published_args())


def case_state4_core_red(root: Path) -> None:
    s = Stand(root, "сост4")
    s.green_slice(s.p1, s.s1)
    s.plan({"head": {"состояние": "красное ядро", "ядро": "красное: секреты по диапазону"},
            s.p2: {"состояние": "красное ядро", "ядро": "красное: секреты по диапазону"},
            s.p1: {"состояние": "красное ядро", "ядро": "красное: секреты по диапазону"}})
    s.go()
    check("сост4: ядро судится и на прошлом зелёном срезе", [["--поезд", s.p2], ["--поезд", s.p1]],
          s.published_args())
    day = s.day()
    check("сост4: состояние 4, без тега", (4, ""), (day.get("состояние"), day.get("тег") or ""))
    msgs = s.said()
    check("сост4: владельцу одно сообщение с причиной «ядро»", True, len(msgs) == 1 and "ядр" in msgs[0])
    check("сост4: карточка уровня «починка»", True, any("починка" in " ".join(a) for a in s.alerts()))


def case_state5_not_finished(root: Path) -> None:
    s = Stand(root, "сост5")
    s.green_slice(s.p1, s.s1)
    s.plan({"head": {"состояние": "не дошли"}, s.p2: {"состояние": "не дошли"}, s.p1: {"состояние": "выпущен", "тег": "v0.2.0"}})
    s.go()
    check("сост5: после «не дошли» второго хода нет", [["--поезд", s.p2]], s.published_args())
    day = s.day()
    check("сост5: состояние 5", 5, day.get("состояние"))
    msgs = s.said()
    check("сост5: одно сообщение «не дошли», не «красн…»", True,
          len(msgs) == 1 and "не дошли" in msgs[0] and "красн" not in msgs[0])
    check("сост5: карточка уровня «починка»", True, any("починка" in " ".join(a) for a in s.alerts()))


def case_no_previous_release(root: Path) -> None:
    # §5.3: нет прошлого тега — поезд не идёт; первая публикация — --первая.
    s = Stand(root, "без-тега", released=False)
    s.plan({"head": {"состояние": "выпущен", "тег": "v0.1.0"}, s.p2: {"состояние": "выпущен", "тег": "v0.1.0"}})
    code, out = s.go()
    check("без-тега: publish.sh не зван", [], s.published_args())
    check("без-тега: причина «прошлого выпуска нет»", True, "прошлого выпуска нет" in (s.day().get("причина") or out))


# ── расписание и оповещение (§5.1) ───────────────────────────────────────────────────────
def case_schedule_before_window(root: Path) -> None:
    s = Stand(root, "рано")
    s.plan({"head": {"состояние": "выпущен", "тег": "v0.2.0"}})
    code, out = s.train("--ход", "--на", at("10:00"))
    check("рано: код 0", 0, code)
    check("рано: ни publish.sh, ни канала, ни строк поезда", ([], [], [], []),
          (s.published_args(), s.messages(), s.rows("train.day"), s.rows("train.notice")))


def case_notice(root: Path) -> None:
    s = Stand(root, "оповещение")
    s.plan({"head": {"состояние": "выпущен", "тег": "v0.2.0"}})
    s.train("--ход", "--на", at("11:05"))
    msgs = s.messages()
    check("оповещение: одно сообщение за час до выхода", 1, len(msgs))
    check("оповещение: «12:00», «2 задач», «не проверено тобой 1», «Стоп»", True,
          bool(msgs) and has(msgs[0], "12:00", "2 задач", "не проверено тобой 1", "Стоп"))
    check("оповещение: publish.sh не зван", [], s.published_args())
    check("оповещение: строка train.notice с «на»", [at("11:05")], [r["data"].get("на") for r in s.rows("train.notice")])
    s.train("--ход", "--на", at("11:10"))
    check("оповещение: второй заход в окне — второго сообщения нет", 1, len(s.messages()))


def case_notice_minutes_from_data(root: Path) -> None:
    # RELEASE_TRAIN_NOTICE_MIN — данные: 30 минут, заход в 11:05 — ещё рано, в 11:35 — пора.
    s = Stand(root, "оповещение-30", notice_min="30")
    s.train("--ход", "--на", at("11:05"))
    check("оповещение-30: в 11:05 молчит", [], s.messages())
    s.train("--ход", "--на", at("11:35"))
    check("оповещение-30: в 11:35 оповестил", 1, len(s.messages()))


def case_train_at_from_data(root: Path) -> None:
    # RELEASE_TRAIN_AT — данные: и окно оповещения [14:00, 15:00), и выход 15:00 считаются от него.
    # Поломка, которую ловит: 12:00 зашито в коде (оповещения в 14:05 нет, в 15:05 «уже ходил»
    # или «не было оповещения»); окно оповещения от зашитого часа при выходе по данным.
    # Поломка, которая оставит зелёной: NOTICE_MIN зашит 60 (здесь он и есть 60 — ловит
    # case_notice_minutes_from_data).
    s = Stand(root, "в-15", train_at="15:00")
    s.plan({"head": {"состояние": "выпущен", "тег": "v0.2.0"}, s.p2: {"состояние": "выпущен", "тег": "v0.2.0"}})
    s.train("--ход", "--на", at("12:05"))
    check("в-15: в 12:05 при RELEASE_TRAIN_AT=15:00 ни поезда, ни оповещения", ([], []),
          (s.published_args(), s.rows("train.notice")))
    s.train("--ход", "--на", at("14:05"))
    check("в-15: в 14:05 оповещение дня со срезом P2", [s.p2],
          [r["data"].get("срез_пакета") for r in s.rows("train.notice")])
    s.train("--ход", "--на", at("15:05"))
    check("в-15: в 15:05 поезд ушёл на срез оповещения P2", [["--поезд", s.p2]], s.published_args())


def case_train_off(root: Path) -> None:
    s = Stand(root, "выключен", train_at="")
    s.plan({"head": {"состояние": "выпущен", "тег": "v0.2.0"}})
    code, out = s.train("--ход", "--на", at("12:05"))
    check("выключен: код 0, publish.sh не зван, канал молчит", (0, [], []), (code, s.published_args(), s.messages()))
    check("выключен: вывод называет «выключен»", True, "выключен" in out)


CONFIG = HERE.parent / "harness" / "config"
# Двери мутации: копия образца или списка заданий подставляется сюда, боевой файл не трогается.
CONF_TEMPLATE = Path(os.environ.get("HARNESS_CONF_TEMPLATE") or CONFIG / "harness.conf")
JOB_SOURCES = (Path(os.environ.get("HARNESS_SYSTEM_JOBS") or CONFIG / "system-jobs.yaml"),
               Path(os.environ.get("HARNESS_PROCESS_LIBRARY") or CONFIG / "process-library.yaml"))


def train_jobs(path: Path) -> list[dict]:
    import yaml
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    jobs = data.get("задания") or [{"имя": k, **v} for k, v in (data.get("процессы") or {}).items()]
    return [j for j in jobs if "release-train.py" in str(j.get("команда", ""))]


def case_template_train_off(root: Path) -> None:
    # Образец harness.conf дописывается в живой конф при доустановке (дополнить_из_образца), а
    # задание поезда ставится при `если_задан`: непустой ключ в образце сам включил бы поезд на
    # каждой машине после слияния. Включение — слово владельца, образец обязан держать ключ пустым.
    # Поломка, которую ловит: в образце RELEASE_TRAIN_AT="12:00". Пустой список заданий или
    # задание без `если_задан` — провал: судить нечего, а не «всё выключено».
    import config
    conf = config.из_файла(str(CONF_TEMPLATE))
    for src in JOB_SOURCES:
        jobs = train_jobs(src)
        check(f"образец: в {src.name} есть задание с release-train.py и у каждого если_задан", True,
              bool(jobs) and all(j.get("если_задан") for j in jobs))
        for job in jobs:
            key = job.get("если_задан")
            check(f"образец: {key} (если_задан {job.get('имя')}, {src.name}) объявлен в образце и пуст — "
                  "поезд не включается слиянием", "", conf.get(key))


def case_one_train_per_day(root: Path) -> None:
    # Красный день без выпуска: второй заход того же дня не гонит поезд снова и не шлёт второго
    # сообщения; назавтра — своё оповещение и свой поезд. Поломка, которую ловит: «уже ходил»
    # по любой строке train.day (не дня) — назавтра молчит; «поехал, раз есть оповещение дня»
    # без суда train.day — второй заход в 12:10 едет снова. Поломка, которая оставит зелёной:
    # день по UTC вместо местного (12:05+05:00 — та же дата в UTC).
    s = Stand(root, "раз-в-день")
    s.plan({"head": {"состояние": "красный выбор", "красные": "проба-икс"},
            s.p2: {"состояние": "красный выбор", "красные": "проба-икс"}})
    s.train("--ход", "--на", at("11:05"))
    after_notice = len(s.messages())
    s.train("--ход", "--на", at("12:05"))
    s.train("--ход", "--на", at("12:10"))
    check("раз-в-день: publish.sh зван один раз — на срез оповещения P2", [["--поезд", s.p2]],
          s.published_args())
    check("раз-в-день: владельцу одно сообщение после оповещения", 1, len(s.messages()) - after_notice)
    s.train("--ход", "--на", at("11:05", "2026-11-19"))
    s.train("--ход", "--на", at("12:05", "2026-11-19"))
    check("раз-в-день: назавтра поезд снова идёт — со своим оповещением", [["--поезд", s.p2]] * 2,
          s.published_args())


def case_dry_run(root: Path) -> None:
    s = Stand(root, "сухо")
    s.plan({"head": {"состояние": "выпущен", "тег": "v0.2.0"}})
    code, out = s.train("--сухо", "--на", "2026-11-18T12:00:00+05:00")
    check("сухо: код 0", 0, code)
    check("сухо: печатает срез проекта S2 и пакета P2", True, has(out, "срез:", s.s2, s.p2))
    check("сухо: печатает состав — «2 задач», «не проверено тобой 1», hr.b", True,
          has(out, "состав:", "2 задач", "не проверено тобой 1", "hr.b"))
    check("сухо: печатает решение", True, "решение:" in out)
    check("сухо: ни publish.sh, ни канала, ни train.day", ([], [], []),
          (s.publish_calls(), s.messages(), s.rows("train.day")))


# ── замок (§5.3) ─────────────────────────────────────────────────────────────────────────
def case_lock_held_outside(root: Path) -> None:
    # Ручной publish.sh --поезд держит release-train.lock: поезд расписания не выдаёт это за
    # «красное ядро»/«не дошли» — ни карточки «починка», ни тревожного сообщения.
    s = Stand(root, "замок-чужой")
    s.plan({"head": {"состояние": "выпущен", "тег": "v0.2.0"}, s.p2: {"состояние": "выпущен", "тег": "v0.2.0"}})
    s.notice()
    with open(s.logs / "release-train.lock", "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        code, out = s.train("--ход", "--на", at("12:05"))
    check("замок-чужой: выпуска нет", [], s.published_args())
    check("замок-чужой: вывод «уже идёт»", True, "уже идёт" in out)
    check("замок-чужой: ни карточек, ни состояний 4/5", ([], False),
          (s.alerts(), s.day().get("состояние") in (4, 5)))
    # И-4: «уже идёт» — единственный отказ, о котором поезд молчит.
    check("замок-чужой: владельцу ничего после оповещения — «уже идёт» молча", [], s.said())


def case_lock_two_trains(root: Path) -> None:
    s = Stand(root, "замок-два")
    s.plan({"head": {"состояние": "выпущен", "тег": "v0.2.0", "сон": 3}, s.p2: {"состояние": "выпущен", "тег": "v0.2.0", "сон": 3}})
    s.notice()
    first = s.start("--ход", "--на", at("12:05"))
    time.sleep(0.8)
    second = s.start("--ход", "--на", at("12:06"))
    for proc in (first, second):
        try:
            proc.communicate(timeout=60)
        except subprocess.TimeoutExpired:
            proc.kill()
    check("замок-два: выпуск один", 1, len(s.published_args()))
    check("замок-два: владельцу одно сообщение после оповещения", 1, len(s.said()))
    check("замок-два: состояние 2 записано один раз", 1,
          sum(1 for r in s.rows("train.day") if r["data"].get("состояние") == 2))
    check("замок-два: ни карточек, ни состояний 4/5", ([], False),
          (s.alerts(), any(r["data"].get("состояние") in (4, 5) for r in s.rows("train.day"))))


# ── согласие (§5.2, вариант 1) ───────────────────────────────────────────────────────────
def consent_verdict(s: Stand, when: str = "12:05") -> tuple[int, str]:
    return s.train("--согласие", "--на", at(when))


def case_consent_valid(root: Path) -> None:
    s = Stand(root, "согласие")
    code, out = consent_verdict(s)
    check("согласие: годное — код 0", 0, code)
    check("согласие: вывод «согласие: есть» и срок", True, has(out, "согласие: есть", "2026-12-10"))


def case_consent_missing(root: Path) -> None:
    s = Stand(root, "без-согласия", consent=False)
    s.plan({"head": {"состояние": "выпущен", "тег": "v0.2.0"}, s.p2: {"состояние": "выпущен", "тег": "v0.2.0"}})
    code, out = consent_verdict(s)
    check("без-согласия: суд — код 1, «нет согласия»", (1, True), (code, "нет согласия" in out))
    s.go()
    check("без-согласия: поезд дня не идёт", [], s.published_args())
    day = s.day()
    check("без-согласия: train.day — не поехал, причина «нет согласия»", (None, True),
          (day.get("состояние"), "нет согласия" in (day.get("причина") or "")))


def case_consent_expired(root: Path) -> None:
    s = Stand(root, "просрочено", consent=False)
    s.say(f"2026-10-15T10:00:00{TZ}", CONSENT_QUOTE, "601")
    s.consent(id_входящего="601", цитата=CONSENT_QUOTE, до=f"2026-11-14T10:00:00{TZ}")
    s.plan({"head": {"состояние": "выпущен", "тег": "v0.2.0"}, s.p2: {"состояние": "выпущен", "тег": "v0.2.0"}})
    code, out = consent_verdict(s)
    check("просрочено: суд — код 1, «просрочено»", (1, True), (code, "просрочено" in out))
    s.go()
    check("просрочено: поезд дня не идёт", [], s.published_args())


def case_consent_cap_from_data(root: Path) -> None:
    # Потолок — данные release-train.yaml: при потолке 10 суток согласие 8-дневной давности
    # (CONSENT_TS 10.11 → на 18.11) со сроком «до» 10.12 больше потолка — отказ.
    s = Stand(root, "потолок-10", cap_days=10)
    code, out = consent_verdict(s)
    check("потолок-10: суд — код 1, «потолок»", (1, True), (code, "потолк" in out))


def case_consent_until_over_cap(root: Path) -> None:
    s = Stand(root, "до-за-потолком", consent={"до": f"2026-12-20T10:00:00{TZ}"})
    code, out = consent_verdict(s)
    check("до-за-потолком: «до» дальше «дано + 30 суток» — код 1, «потолок»", (1, True), (code, "потолк" in out))


def case_consent_unknown_inbox_id(root: Path) -> None:
    s = Stand(root, "чужой-id", consent={"id_входящего": "999"})
    s.plan({"head": {"состояние": "выпущен", "тег": "v0.2.0"}, s.p2: {"состояние": "выпущен", "тег": "v0.2.0"}})
    code, out = consent_verdict(s)
    check("чужой-id: суд — код 1, «нет в журнале входящих»", (1, True), (code, "нет в журнале входящих" in out))
    s.go()
    check("чужой-id: поезд дня не идёт", [], s.published_args())


def case_consent_quote_mismatch(root: Path) -> None:
    s = Stand(root, "чужая-цитата", consent={"цитата": "согласен на всё навсегда"})
    code, out = consent_verdict(s)
    check("чужая-цитата: цитаты нет в тексте входящего — код 1, «цитата»", (1, True), (code, "цитата" in out))


def case_consent_withdrawn(root: Path) -> None:
    s = Stand(root, "снято")
    s.say(f"2026-11-15T09:00:00{TZ}", "останови поезд", "701")
    code, out = consent_verdict(s)
    check("снято: «останови поезд» после согласия — код 1, «снято»", (1, True), (code, "снято" in out))


def case_consent_broken(root: Path) -> None:
    s = Stand(root, "битое", consent=False)
    (s.logs / "release-train-consent.json").write_text("{битое", encoding="utf-8")
    code, out = consent_verdict(s)
    check("битое: нечитаемое согласие — код 1, «не прочитано»", (1, True), (code, "не прочитано" in out))


def case_stop_after_notice(root: Path) -> None:
    s = Stand(root, "стоп")
    s.plan({"head": {"состояние": "выпущен", "тег": "v0.2.0"}, s.p2: {"состояние": "выпущен", "тег": "v0.2.0"}})
    s.train("--ход", "--на", at("11:05"))
    before = (s.logs / "release-train-consent.json").read_bytes()
    s.say(at("11:30"), "Стоп", "801")
    s.train("--ход", "--на", at("12:05"))
    check("стоп: поезд дня не идёт", [], s.published_args())
    check("стоп: train.day — причина «стоп»", True, "стоп" in (s.day().get("причина") or "").lower())
    check("стоп: запись согласия цела", before, (s.logs / "release-train-consent.json").read_bytes())
    code, _ = consent_verdict(s, "12:10")
    check("стоп: согласие после «Стоп» по-прежнему годно", 0, code)
    # Назавтра — своё оповещение; вчерашний «Стоп» раньше него и сегодняшний поезд не отменяет.
    # Поломка, которую ловит: «Стоп» после ЛЮБОГО оповещения отменяет поезд — назавтра молчит.
    # Поломка, которая оставит зелёной: «Стоп» судится без границы выхода (после 12:00) —
    # ловить нечем, здесь «Стоп» до выхода.
    s.train("--ход", "--на", at("11:05", "2026-11-19"))
    s.train("--ход", "--на", at("12:05", "2026-11-19"))
    check("стоп: назавтра поезд идёт — на срез оповещения дня P2", [["--поезд", s.p2]], s.published_args())


def case_stop_before_notice(root: Path) -> None:
    # «Стоп» вчерашнего дня не отменяет сегодняшний поезд: иначе одно слово — стоп навсегда.
    s = Stand(root, "стоп-вчера")
    s.plan({"head": {"состояние": "выпущен", "тег": "v0.2.0"}, s.p2: {"состояние": "выпущен", "тег": "v0.2.0"}})
    s.say(at("15:00", "2026-11-17"), "Стоп", "802")
    s.train("--ход", "--на", at("11:05"))
    s.train("--ход", "--на", at("12:05"))
    check("стоп-вчера: поезд дня идёт — на срезе оповещения P2", [["--поезд", s.p2]], s.published_args())


def case_no_notice_no_train(root: Path) -> None:
    # Решение управляющего 20.11: владелец решает «Стоп» по составу оповещения — день без
    # оповещения (заход в окне пропущен: машина спала, cron не шёл) поезд не везёт: train.day
    # «не поехал», причина «не было оповещения», одно сообщение владельцу и карточка alert-task.
    # Поломка, которую ловит: без оповещения ехать на HEAD (прежнее поведение); оповещение
    # вчерашнего дня засчитано сегодняшним; молча не поехать; карточка с русским ключом (строгая
    # заглушка отвечает 2); каждый заход cron дня — новое сообщение и карточка.
    # Поломка, которая оставит зелёной: оповещение дня засчитано, хотя записано ПОСЛЕ выхода
    # (на ≥ 12:00) — здесь его нет вовсе; закрыть отдельным случаем, если понадобится.
    sys.path.insert(0, str(LIB))
    import patterns
    s = Stand(root, "без-оповещения")
    log = s.yard / "strict-alert.log"
    (s.proj / "scripts" / "alert-task.py").write_text(STRICT_ALERT.format(lib=str(LIB), log=str(log)),
                                                      encoding="utf-8")
    s.plan({"head": {"состояние": "выпущен", "тег": "v0.2.0"}, s.p2: {"состояние": "выпущен", "тег": "v0.2.0"}})
    s.train("--ход", "--на", at("11:05", "2026-11-17"))
    check("без-оповещения: вчерашнее оповещение записано (стенд жив)", 1, len(s.rows("train.notice")))
    before = len(s.messages())
    code, out = s.train("--ход", "--на", at("12:05"))
    check("без-оповещения: код 0, без трассировки", (0, False), (code, "Traceback" in out))
    check("без-оповещения: publish.sh не зван", [], s.publish_calls())
    day = s.day()
    check("без-оповещения: train.day — не поехал, состояние None, «на» хода", (None, "не поехал", at("12:05")),
          (day.get("состояние"), day.get("решение"), day.get("на")))
    check("без-оповещения: причина «не было оповещения»", True, "не было оповещения" in (day.get("причина") or ""))
    said = s.messages()[before:]
    check("без-оповещения: владельцу одно сообщение с причиной «не было оповещения»", True,
          len(said) == 1 and "не было оповещения" in said[0])
    calls = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()] if log.exists() else []
    keys = [c[c.index("--key") + 1] if "--key" in c else "" for c in calls]
    check("без-оповещения: одна карточка alert-task, ключ release-train:… по КЛЮЧ_ТРЕВОГИ", True,
          len(keys) == 1 and keys[0].startswith("release-train:")
          and bool(patterns.КЛЮЧ_ТРЕВОГИ.fullmatch(keys[0])))
    s.train("--ход", "--на", at("12:10"))
    check("без-оповещения: второй заход дня — ни зова, ни второго сообщения, ни второй карточки",
          ([], 1, 1, 1), (s.publish_calls(), len(s.messages()[before:]),
                          len(log.read_text(encoding="utf-8").splitlines()) if log.exists() else 0,
                          len(s.rows("train.day"))))


# ── перезапуск (§5.1 п. 5; решение управляющего 20.11): слово владельца, ход cron без флага ─────
def case_off_schedule(root: Path) -> None:
    # Переписан под решение 20.11: флага --вне-расписания нет — красный день, слово «перезапусти
    # поезд» через on_inbox, и обычный ход cron сам едет второй раз. Поломка, которую ловит: ход
    # после train.day дня молчит (прежнее «один ход в день» без слова); слово не нужно — ход 14:00
    # без слова уже второй. Поломка, которая оставит зелёной: ход везёт утренний срез (здесь
    # свежий срез тот же P2 — ловит case_restart_after_stop).
    s = Stand(root, "вне-расписания")
    red = {"состояние": "красный выбор", "красные": "проба-икс"}
    s.plan({"head": red, s.p2: red})
    s.go()
    s.plan({"head": RELEASED, s.p2: RELEASED})
    s.train("--ход", "--на", at("14:00"))
    check("вне-расписания: без слова владельца второго хода нет", 1, len(s.published_args()))
    restart(s, "14:02", "901")
    record = s.consent_record() or {}
    check("вне-расписания: запись согласия цела — id_входящего и до прежние", (CONSENT_ID, CONSENT_UNTIL),
          (record.get("id_входящего"), record.get("до")))
    code, out = s.train("--ход", "--на", at("14:10"))
    check("вне-расписания: слово владельца дня — второй ход, ход cron без флага", (0, 2),
          (code, len(s.published_args())))
    bare = Stand(root, "вне-расписания-без-согласия", consent=False)
    restart(bare, "13:50", "902")
    check("вне-расписания: без согласия «перезапусти поезд» записи не создаёт", None, bare.consent_record())


def case_off_schedule_refusal_not_crash(root: Path) -> None:
    # Переписан под решение 20.11 (без флага): слова нет или запись ссылается на чужой id — ход
    # дня после красного не едет; отказ правилом, а не падение. Строки причины прежнего флага
    # («вне расписания: …») больше не договор — судятся код, трассировка и число зовов.
    s = Stand(root, "вне-расписания-отказ")
    red = {"состояние": "красный выбор", "красные": "проба-икс"}
    s.plan({"head": red, s.p2: red})
    s.go()
    s.plan({"head": RELEASED, s.p2: RELEASED})
    for when, over in (("14:00", None), ("14:05", {"id_входящего": "998", "цитата": RESTART_PHRASE})):
        if over:
            s.consent(вне_расписания=over)
        code, out = s.train("--ход", "--на", at(when))
        tag = f"вне-расписания {when}"
        check(f"{tag}: отказ правилом — код 0, трассировки нет", (0, False), (code, "Traceback" in out))
        check(f"{tag}: publish.sh второй раз не зван", 1, len(s.published_args()))


def case_guard_stand_alive(root: Path) -> None:
    # Стенд с настоящим замком 2 жив: плановый день открывается замком и выпускает срез оповещения.
    # Без этого «закрыт» в случаях перезапуска мог бы значить сломанную заглушку, а не правду замка.
    s = GuardStand(root, "замок-жив")
    s.plan({"head": RELEASED, s.p2: RELEASED})
    code, out = s.go()
    check("замок-жив: плановый ход — publish.sh зван раз, замок 2 открыт, кнопки не просил",
          (0, ["открыт"], [0]), (code, s.locks(), [c.get("кнопка") for c in s.publish_calls()]))
    check("замок-жив: train.day — выпуск (состояние 2) на срезе оповещения P2", (2, s.p2),
          (s.day().get("состояние"), s.day().get("срез_пакета")))


def case_restart_after_stop(root: Path) -> None:
    # К-н1, И-н1, Н-н2: «Стоп» после оповещения, починка влила hr.c, владелец сказал «перезапусти
    # поезд». Ход cron (без флага) едет на СВЕЖЕМ срезе P3 (HEAD на момент хода, не P2 оповещения),
    # и НАСТОЯЩИЙ замок 2 его пускает: слово снимает более ранний «Стоп» дня у одного суда admit.
    # Поломка, которую ловит: ход пускает, замок режет (две правды, ревью К-н1, — «закрыт»); ход
    # везёт срез оповещения (P2); перезапуск зовёт только флаг; на слово владельцу нет ответа;
    # слово действует снова — второй ход 14:05. Поломка, которая оставит зелёной: слово снимает
    # «Стоп», сказанный и ПОСЛЕ него, — ловит case_stop_after_restart.
    s = GuardStand(root, "стоп-перезапуск")
    s.plan({"head": RELEASED, s.p2: RELEASED})
    stopped_day(s)
    check("перезапуск: после «Стоп» поезд дня не идёт (стенд жив)", [], s.published_args())
    _, p3 = s.add_slice("hr.c")
    s.plan({"head": RELEASED, s.p2: RELEASED, p3: RELEASED})
    said = restart(s, "13:50", "901")
    check("перезапуск: владельцу одно сообщение «принято, поезд пойдёт в ближайший ход»", True,
          len(said) == 1 and has(said[0], "принято", "ближайший ход"))
    mark = len(s.messages())
    code, out = s.train("--ход", "--на", at("14:00"))
    check("перезапуск: ход cron без флага — код 0, publish.sh зван один раз", (0, 1),
          (code, len(s.published_args())))
    check("перезапуск: НАСТОЯЩИЙ замок 2 открыт — ход и замок судят одинаково", ["открыт"], s.locks())
    check("перезапуск: выпущен СВЕЖИЙ срез P3 (HEAD на момент хода), не P2 оповещения", [p3],
          [st.get("срез_пакета") for st in s.steps() if st.get("состояние") == "выпущен"])
    check("перезапуск: train.day — выпуск, состояние 2, срез P3", (2, p3),
          (s.day().get("состояние"), s.day().get("срез_пакета")))
    said = s.messages()[mark:]
    check("перезапуск: владельцу — срез (P3) и состав («задач»)", True,
          any(has(m, p3[:7], "задач") for m in said))
    s.train("--ход", "--на", at("14:05"))
    check("перезапуск: слово действует один раз — ход 14:05 не едет", 1, len(s.published_args()))


def case_restart_once_after_red(root: Path) -> None:
    # Слово действует один раз и тогда, когда перезапуск красный: иначе cron каждые 5 минут гонит
    # 10–40 минут ворот на том же срезе. Поломка, которую ловит: слово гасит только выпуск (судят
    # «выпускал сегодня»), а не сам ход; новое слово после хода не действует. Поломка, которая
    # оставит зелёной: слово гасится ходом другого дня — здесь всё в один день.
    s = GuardStand(root, "перезапуск-раз")
    red = {"состояние": "красный выбор", "красные": "проба-икс"}
    s.plan({"head": red, s.p2: red})
    s.go()
    check("перезапуск-раз: плановый ход дня красный — один зов (стенд жив)", 1, len(s.published_args()))
    restart(s, "13:50", "902")
    s.train("--ход", "--на", at("14:00"))
    check("перезапуск-раз: слово дня — второй ход", 2, len(s.published_args()))
    s.train("--ход", "--на", at("14:05"))
    s.train("--ход", "--на", at("14:10"))
    check("перезапуск-раз: красный перезапуск — третьего хода по тому же слову нет", 2, len(s.published_args()))
    restart(s, "14:20", "903")
    s.train("--ход", "--на", at("14:25"))
    check("перезапуск-раз: новое слово — новый ход", 3, len(s.published_args()))


def case_restart_button_consent(root: Path) -> None:
    # F8 (решение управляющего 20.11): кнопка «Да» (файла записи нет) согласием не служит — на
    # «перезапусти поезд» ни «принято», ни хода. Н-н2 остаётся: перезапуск достижим, как только
    # согласие дано подлинным словом владельца; тогда на «перезапусти поезд» тот же ответ.
    # Поломка, которую ловит: кнопка снова согласие (ход едет на одной кнопке); on_inbox молчит на
    # перезапуск при согласии словом. Поломка, которая оставит зелёной: «принято» уходит и без
    # согласия вовсе — ловит первая проверка ответа.
    s = GuardStand(root, "перезапуск-кнопкой", consent=False)
    s.button(CONSENT_TS)
    s.plan({"head": RELEASED, s.p2: RELEASED})
    stopped_day(s)
    check("перезапуск-кнопкой: «Стоп» — поезд дня не идёт (стенд жив)", [], s.published_args())
    said = restart(s, "13:50", "904")
    check("перезапуск-кнопкой: кнопка не согласие — на слово «принято» не уходит", [],
          [m for m in said if "принято" in m])
    s.train("--ход", "--на", at("14:00"))
    check("перезапуск-кнопкой: ход по одной кнопке не едет — publish.sh не зван", [], s.locks())
    s.say(at("14:10"), CONSENT_QUOTE, "907")
    s.on_inbox("907")
    said = restart(s, "14:15", "908")
    check("перезапуск-кнопкой: согласие подлинным словом — «принято, поезд пойдёт в ближайший ход»", True,
          len(said) == 1 and has(said[0], "принято", "ближайший ход"))
    s.train("--ход", "--на", at("14:20"))
    check("перезапуск-кнопкой: после подлинного слова ход едет, замок 2 открыт", ["открыт"], s.locks())


def case_forged_word(root: Path) -> None:
    # F8 (решение владельца 20.11): строка журнала входящих, которой нет в Telegram (агент дописал
    # её сам), — не слово владельца: ни суда согласия, ни записи on_inbox, ни перезапуска через
    # НАСТОЯЩИЙ замок 2. Поломка, которую ловит: суд по одной строке журнала (до F8). Поломка,
    # которая оставит зелёной: Telegram спрашивается, но ответ не судится — ловит
    # test_owner_word_telegram.py (текст, автор, дата).
    s = Stand(root, "подлог-согласия", consent=False)
    s.say(CONSENT_TS, CONSENT_QUOTE, "1700", real=False)
    s.consent(id_входящего="1700")
    s.plan({"head": RELEASED, s.p2: RELEASED})
    code, out = consent_verdict(s)
    check("подлог: запись по строке, которой нет в Telegram, — код 1, причина называет Telegram", (1, True),
          (code, "Telegram" in out))
    s.go()
    check("подлог: поезд дня по подложной строке не идёт", [], s.published_args())
    # Писатель on_inbox запись по подложному слову пишет (сверяет тот, кто судит), но поезд она не
    # открывает: суд согласия идёт в Telegram.
    w = Stand(root, "подлог-слова", consent=False)
    w.plan({"head": RELEASED, w.p2: RELEASED})
    w.say(at("09:00"), CONSENT_QUOTE, "1701", real=False)
    w.on_inbox("1701")
    code, out = consent_verdict(w)
    check("подлог: запись on_inbox по подложному «согласен на поезд» — суд: код 1, называет Telegram", (1, True),
          (code, "Telegram" in out))
    w.go()
    check("подлог: поезд дня по записи с подложного слова не идёт", [], w.published_args())
    g = GuardStand(root, "подлог-перезапуска")
    g.plan({"head": RELEASED, g.p2: RELEASED})
    stopped_day(g)
    g.say(at("13:50"), RESTART_PHRASE, "1702", real=False)
    g.on_inbox("1702")
    g.train("--ход", "--на", at("14:00"))
    check("подлог: подложное «перезапусти поезд» — ход не едет, publish.sh не зван", [], g.published_args())
    restart(g, "14:10", "1703")
    g.train("--ход", "--на", at("14:15"))
    check("подлог: подлинное слово после подложного — ход едет, замок 2 открыт", ["открыт"], g.locks())


def case_stop_after_restart(root: Path) -> None:
    # Слово «перезапусти поезд» снимает только более ранний «Стоп»: «Стоп» после него держит день.
    # Поломка, которую ловит: окно «Стоп» после перезапуска не судится вовсе (прежний clearance
    # при --вне-расписания) или любое слово дня снимает любой «Стоп».
    s = GuardStand(root, "стоп-после-перезапуска")
    s.plan({"head": RELEASED, s.p2: RELEASED})
    stopped_day(s)
    restart(s, "13:50", "905")
    s.say(at("13:55"), "Стоп", "906")
    s.train("--ход", "--на", at("14:00"))
    check("стоп-после-перезапуска: «Стоп» позже слова — поезд не идёт", [], s.published_args())


def case_restart_word_forged(root: Path) -> None:
    # F9: слово перезапуска судится как согласие — ТЕКСТ входящего сама фраза (fullmatch), цитата —
    # весь текст, чат владельца, сказано сегодня. Подложное поле записи («привет» + цитата «п»)
    # и слово не той формы перезапуск не открывают. Поломка, которую ловит: цитата — подстрока
    # текста (раунд 1, off_schedule_word); RESTART_WORD.search вместо fullmatch; чат не судится;
    # слово вчерашнего дня. Поломка, которая оставит зелёной: слово судится по журналу входящих
    # без записи вовсе — тогда поле игнорируется и случаи «привет» и «998» тоже не едут (это годно).
    variants = (("привет-п", "13:50", "911", "привет", "п", "4242", DAY, False),
                ("не-вся-фраза", "13:50", "912", "перезапусти поезд, но после обеда",
                 "перезапусти поезд, но после обеда", "4242", DAY, True),
                ("вопрос", "13:50", "913", "перезапусти поезд?", "перезапусти поезд?", "4242", DAY, True),
                ("чужой-чат", "13:50", "914", RESTART_PHRASE, RESTART_PHRASE, "9999", DAY, False),
                ("вчера", "13:50", "915", RESTART_PHRASE, RESTART_PHRASE, "4242", "2026-11-17", True),
                ("нет-id", "", "998", "", RESTART_PHRASE, "4242", DAY, False))
    for tag, when, mid, text, quote, chat, day, writer in variants:
        s = GuardStand(root, f"перезапуск-подлог-{tag}")
        s.plan({"head": RELEASED, s.p2: RELEASED})
        stopped_day(s)
        if writer:
            restart(s, when, mid, text, chat=chat, day=day)
        elif text:
            s.say(at(when, day), text, mid, chat=chat)
        s.consent(вне_расписания={"id_входящего": mid, "цитата": quote})
        code, out = s.train("--ход", "--на", at("14:00"))
        check(f"перезапуск-подлог {tag}: «{text}» (чат {chat}, {day}) + цитата «{quote}» — не едет",
              (0, False, []), (code, "Traceback" in out, s.published_args()))


def case_stop_tells_owner(root: Path) -> None:
    # Н-н3: «Стоп» — слово владельца, не поломка. Сказан после оповещения — одно сообщение «поезд
    # дня отменён по твоему слову», карточки нет. Сказан, пока шли ворота, — НАСТОЯЩИЙ замок 2
    # закрывает правилом дня без просьбы кнопки (И-н3), а поезд не заводит «починку».
    # Поломка, которую ловит: «Стоп» молча (прежнее tell=False); отказ замка по «Стоп» как отказ
    # publish.sh — «Поезд дня не ушёл» и карточка «Уровень: починка»; замок просит кнопку на «Стоп».
    # Поломка, которая оставит зелёной: сообщение уходит и на «Стоп» вчерашнего дня — ловит
    # case_stop_before_notice (поезд идёт), не текст сообщения.
    s = Stand(root, "стоп-слово")
    s.plan({"head": RELEASED, s.p2: RELEASED})
    s.notice()
    s.say(at("11:30"), "Стоп", "801")
    s.train("--ход", "--на", at("12:05"))
    said = s.said()
    check("стоп-слово: владельцу одно сообщение «поезд дня отменён по твоему слову»", True,
          len(said) == 1 and "отменён по твоему слову" in said[0])
    check("стоп-слово: карточки нет", [], s.alerts())
    g = GuardStand(root, "стоп-во-время-ворот")
    g.plan({"head": RELEASED, g.p2: {**RELEASED, "слова_во_время_ворот": [{"id": "807", "text": "Стоп"}]}})
    g.go()
    calls = g.publish_calls()
    check("стоп-во-время-ворот: publish.sh зван, замок 2 закрыт (стенд жив)", ["закрыт"], g.locks())
    check("стоп-во-время-ворот: замок 2 кнопку не просит (отказ правилом дня)", [0],
          [c.get("кнопка") for c in calls])
    check("стоп-во-время-ворот: отказ замка называет «стоп»", True,
          bool(calls) and "стоп" in (calls[0].get("отказ") or "").lower())
    said = g.said()
    check("стоп-во-время-ворот: владельцу одно сообщение «отменён по твоему слову»", True,
          len(said) == 1 and "отменён по твоему слову" in said[0])
    check("стоп-во-время-ворот: карточки «починка» нет", [], g.alerts())
    check("стоп-во-время-ворот: train.day — не поехал, причина «стоп»", ("не поехал", True),
          (g.day().get("решение"), "стоп" in (g.day().get("причина") or "").lower()))


def case_schedule_one_source(root: Path) -> None:
    # Н-н4: расписание — одно, ручки носителя (файл машины), как читает admit. Окружение процесса
    # (RELEASE_TRAIN_AT, HARNESS_CONF с другим AT и NOTICE_MIN) его не двигает: ход и замок судят
    # одинаково. Поломка, которую ловит: Context читает AT/NOTICE из HARNESS_CONF или окружения
    # (раунд 1). Поломка, которая оставит зелёной: NOTICE_MIN читается из окружения, а AT — нет, при
    # равных значениях — здесь значения разные в обе стороны.
    for tag, carrier_at, file_at, notice_at, go_at, quiet_at in (
            ("носитель-12", "12:00", "15:00", "11:05", "12:05", None),
            ("носитель-15", "15:00", "12:00", "14:05", "15:05", "12:05")):
        s = Stand(root, f"одно-расписание-{tag}", train_at=carrier_at)
        s.plan({"head": RELEASED, s.p2: RELEASED})
        s.harness.write_text(s.harness.read_text(encoding="utf-8")
                             .replace(f'RELEASE_TRAIN_AT="{carrier_at}"', f'RELEASE_TRAIN_AT="{file_at}"')
                             .replace('RELEASE_TRAIN_NOTICE_MIN="60"', 'RELEASE_TRAIN_NOTICE_MIN="30"'),
                             encoding="utf-8")
        s.env.update(RELEASE_TRAIN_AT=file_at, RELEASE_TRAIN_NOTICE_MIN="30")
        if quiet_at:
            s.train("--ход", "--на", at("11:05"))
            s.train("--ход", "--на", at(quiet_at))
            check(f"одно-расписание {tag}: по AT окружения {file_at} — ни оповещения, ни поезда", ([], []),
                  (s.rows("train.notice"), s.published_args()))
        s.train("--ход", "--на", at(notice_at))
        check(f"одно-расписание {tag}: оповещение в {notice_at} по ручкам носителя (AT {carrier_at}, за 60 мин)",
              1, len(s.rows("train.notice")))
        s.train("--ход", "--на", at(go_at))
        check(f"одно-расписание {tag}: поезд в {go_at} по AT носителя", [["--поезд", s.p2]], s.published_args())


STRICT_ALERT = """#!/usr/bin/env python3
import json, sys
sys.path.insert(0, {lib!r})
import patterns
with open({log!r}, "a", encoding="utf-8") as fh:
    fh.write(json.dumps(sys.argv[1:], ensure_ascii=False) + "\\n")
key = sys.argv[sys.argv.index("--key") + 1] if "--key" in sys.argv else ""
sys.exit(0 if patterns.КЛЮЧ_ТРЕВОГИ.fullmatch(key) else 2)
"""


def red_key(name: str) -> str:
    return "release-train:red-" + hashlib.sha1(name.encode("utf-8")).hexdigest()[:12]


def case_red_check_card_key(root: Path) -> None:
    # Ключ карточки красной проверки — латиница от имени (sha1), один зов alert-task на имя;
    # русское имя — в заголовке и тексте. Заглушка, как боевой alert-task.py, отвергает ключ
    # не по patterns.КЛЮЧ_ТРЕВОГИ кодом 2.
    sys.path.insert(0, str(LIB))
    import patterns
    s = Stand(root, "ключ-красной")
    log = s.yard / "strict-alert.log"
    (s.proj / "scripts" / "alert-task.py").write_text(STRICT_ALERT.format(lib=str(LIB), log=str(log)),
                                                      encoding="utf-8")
    names = ["секреты по диапазону", "проба памяти"]
    red = {"состояние": "красный выбор", "красные": ", ".join(names)}
    s.plan({"head": red, s.p2: red})
    s.go()
    calls = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()] if log.exists() else []
    keys = [c[c.index("--key") + 1] if "--key" in c else "" for c in calls]
    titles = [c[c.index("--title") + 1] if "--title" in c else "" for c in calls]
    texts = [c[c.index("--text") + 1] if "--text" in c else "" for c in calls]
    check("ключ красной: два красных имени — два зова alert-task", 2, len(calls))
    check("ключ красной: ключи разные", len(keys), len(set(keys)))
    check("ключ красной: каждый ключ — patterns.КЛЮЧ_ТРЕВОГИ целиком", True,
          bool(keys) and all(patterns.КЛЮЧ_ТРЕВОГИ.fullmatch(k) for k in keys))
    check("ключ красной: ключ = release-train:red-<sha1(имя)[:12]>", [red_key(n) for n in names], keys)
    check("ключ красной: русское имя — в заголовке", True,
          len(titles) == len(names) and all(n in t for n, t in zip(names, titles)))
    check("ключ красной: русское имя — в тексте", True,
          len(texts) == len(names) and all(n in t for n, t in zip(names, texts)))
    check("ключ красной: общего ключа release-train:red нет", 0, keys.count("release-train:red"))


# ── раунд 1 правок по ревью и безопасности (20.11) ───────────────────────────────────────
def case_judge_text_is_grant(root: Path) -> None:
    # К-1/F1: подлинное слово владельца, которое НЕ согласие, с цитатой-кусочком давало месяц
    # выпусков. Судья требует: текст входящего — сама фраза согласия, цитата — весь текст,
    # чат — чат владельца. Поломка, которая оставит зелёной: судья судит цитату (а не текст
    # входящего) функцией разбора — «п»/«да» отсекутся, но «согласен» как цитата к тексту
    # «согласен на поезд» пройдёт; поэтому случай «часть согласия» отдельный.
    forged = (("не-согласие", "777", "привет, как дела с картой?", "п", "4242"),
              ("голое-да", "778", "да", "да", "4242"),
              ("часть-согласия", "779", CONSENT_QUOTE, "согласен", "4242"),
              ("чужой-чат", "780", CONSENT_QUOTE, CONSENT_QUOTE, "9999"))
    for tag, mid, text, quote, chat in forged:
        s = Stand(root, f"судья-{tag}", consent=False)
        s.say(CONSENT_TS, text, mid, chat=chat)
        s.consent(id_входящего=mid, цитата=quote, до=CONSENT_UNTIL)
        s.plan({"head": {"состояние": "выпущен", "тег": "v0.2.0"}, s.p2: {"состояние": "выпущен", "тег": "v0.2.0"}})
        code, out = consent_verdict(s)
        check(f"судья {tag}: «{text}» (чат {chat}) + цитата «{quote}» — не согласие, код 1", 1, code)
        s.go()
        check(f"судья {tag}: поезд дня не идёт", [], s.published_args())
    for n, text in enumerate((CONSENT_QUOTE, "Согласен на поезд.")):
        s = Stand(root, f"судья-годно-{n}", consent=False)
        s.say(CONSENT_TS, text, "781")
        s.consent(id_входящего="781", цитата=text, до=CONSENT_UNTIL)
        code, out = consent_verdict(s)
        check(f"судья: «{text}», цитата — весь текст — согласие есть, код 0", 0, code)


NOT_GRANTS = ("согласен на поезд?", "согласен ли ты на поезд?", "согласен, но не на поезд",
              "Согласен, что поезд пока рано пускать", "не согласен на поезд", "я думаю, согласен на поезд",
              "согласен с тобой, поезд пусть стоит", "согласен на поезд? подумаю")
GRANTS = (CONSENT_QUOTE, "Согласен на поезд.")


def same_moment(a, b: str) -> bool:
    try:
        return dt.datetime.fromisoformat(str(a)) == dt.datetime.fromisoformat(b)
    except ValueError:
        return False


def case_grant_word(root: Path) -> None:
    # F2/И-2: разбор слова в on_inbox — фраза согласия целиком; вопрос, оговорка и отрицание где
    # угодно — не согласие. Владелец узнаёт итог: «записано до <дата>», «снято».
    # Поломка, которая оставит зелёной: ответ шлётся и на не-согласие («не про поезд») — ловит
    # проверка «записано не уходит»; ответ без даты — ловит дата в ответе.
    s = Stand(root, "слово-согласия", consent=False)
    path = s.logs / "release-train-consent.json"
    for n, text in enumerate(NOT_GRANTS):
        mid = str(1100 + n)
        s.say(at("09:00"), text, mid)
        s.on_inbox(mid)
        check(f"слово: «{text}» — не согласие, записи нет", False, path.exists())
        path.unlink(missing_ok=True)
    check("слово: на не-согласие владельцу «записано» не уходит", [],
          [m for m in s.messages() if "записано" in m])
    for n, text in enumerate(GRANTS):
        mid, before = str(1200 + n), len(s.messages())
        s.say(at("09:00"), text, mid)
        s.on_inbox(mid)
        record = s.consent_record() or {}
        check(f"слово: «{text}» — согласие записано, id {mid}", mid, record.get("id_входящего"))
        check(f"слово: «{text}» — цитата равна всему тексту", text.strip(), record.get("цитата"))
        check(f"слово: «{text}» — до = дано + 30 суток", True, same_moment(record.get("до"), at("09:00", "2026-12-18")))
        if n == 0:
            code, _ = consent_verdict(s)
            check("слово: запись on_inbox судья принимает — код 0", 0, code)
        said = s.messages()[before:]
        check(f"слово: «{text}» — владельцу одно сообщение «записано до 2026-12-18»", True,
              len(said) == 1 and "записано до" in said[0] and ("2026-12-18" in said[0] or "18.12" in said[0]))
        path.unlink(missing_ok=True)
    s.consent()
    before = len(s.messages())
    s.say(at("10:00"), "останови поезд", "1300")
    s.on_inbox("1300")
    check("слово: «останови поезд» — запись снята", False, path.exists())
    said = s.messages()[before:]
    check("слово: «останови поезд» — владельцу одно сообщение «снято»", True,
          len(said) == 1 and "снято" in said[0])


def case_cap_over_30(root: Path) -> None:
    # F6: потолок в данных выше 30 суток — отказ или обрезка до 30, не 3650 суток выпусков.
    s = Stand(root, "потолок-3650", cap_days=3650, consent={"до": f"2026-12-20T10:00:00{TZ}"})
    code, _ = consent_verdict(s)
    check("потолок-3650: запись «дано + 40 сут» при потолке 3650 — код 1", 1, code)
    t = Stand(root, "потолок-3650-слово", cap_days=3650, consent=False)
    t.say(at("09:00"), CONSENT_QUOTE, "1400")
    t.on_inbox("1400")
    record = t.consent_record()
    check("потолок-3650: on_inbox пишет «до» не дальше дано + 30 суток (или не пишет)", True,
          record is None or dt.datetime.fromisoformat(str(record.get("до"))) <= dt.datetime.fromisoformat(at("09:00", "2026-12-18")))


def case_button_consent(root: Path) -> None:
    # F8 (решение управляющего 20.11): кнопка «Да» вида «поезд» согласием на срок НЕ служит —
    # нажатие задним числом в Telegram не сверить, а журнал кнопок агент дописывает так же, как
    # журнал входящих. Прежние отказы кнопки (31 сутки, чужой from_id, без просьбы, «Нет» после
    # «Да», «останови поезд») остаются: ни один из них не должен открыть поезд. Поломка, которую
    # ловит: суд кнопки «Да» на поезд остался (прежний _judge_button). Поломка, которая оставит
    # зелёной: кнопка годна при записи согласия рядом — здесь записи нет вовсе.
    yes = CONSENT_TS
    for cap in (30, 3650):
        s = Stand(root, f"кнопка-{cap}", consent=False, cap_days=cap)
        s.plan({"head": {"состояние": "выпущен", "тег": "v0.2.0"}, s.p2: {"состояние": "выпущен", "тег": "v0.2.0"}})
        s.button(yes)
        if cap == 30:
            code, out = consent_verdict(s)
            check("кнопка: «Да» владельца на «поезд» — не согласие на срок: код 1, «нет согласия»", (1, True),
                  (code, "нет согласия" in out))
            check("кнопка: срока от «Да» нет — в выводе нет «согласие: есть»", False, "согласие: есть" in out)
            s.go()
            check("кнопка: поезд дня по кнопке не идёт", 0, len(s.published_args()))
        code, _ = s.train("--согласие", "--на", at("12:05", "2026-12-11"))
        check(f"кнопка-{cap}: через 31 сутки после «Да» — нет согласия, код 1", 1, code)
    s = Stand(root, "кнопка-нельзя", consent=False)
    for tag, kw in (("чужой from_id", {"from_id": "5555"}), ("без просьбы", {"request": False}),
                    ("«Нет» после «Да»", {"after": ("consent.no", f"2026-11-12T10:00:00{TZ}")})):
        s.button(yes, **kw)
        code, _ = consent_verdict(s)
        check(f"кнопка: {tag} — нет согласия, код 1", 1, code)
    s.button(yes)
    s.say(f"2026-11-12T10:00:00{TZ}", "останови поезд", "1500")
    code, _ = consent_verdict(s)
    check("кнопка: «останови поезд» после «Да» — нет согласия, код 1", 1, code)


def case_publish_refusal_tells(root: Path) -> None:
    # И-4: отказ publish.sh без строки train.step (замок 2, грязное дерево) и неизвестное
    # состояние — одно сообщение владельцу и одна карточка «починка», не молча.
    sys.path.insert(0, str(LIB))
    import patterns
    for tag, plan in (("без-строки", {"без_строки": 2, "вывод": "ОТКАЗ: замок 2 — согласия поезда нет"}),
                      ("неизвестное", {"состояние": "что-то новое"})):
        s = Stand(root, f"отказ-{tag}")
        s.plan({"head": plan, s.p2: plan})
        s.go()
        msgs = s.said()
        check(f"отказ {tag}: владельцу одно сообщение", 1, len(msgs))
        alerts = s.alerts()
        keys = [a[a.index("--key") + 1] for a in alerts if "--key" in a]
        check(f"отказ {tag}: одна карточка уровня «починка», ключ release-train:… по КЛЮЧ_ТРЕВОГИ", True,
              len(alerts) == 1 and "починка" in " ".join(alerts[0]) and len(keys) == 1
              and keys[0].startswith("release-train:") and bool(patterns.КЛЮЧ_ТРЕВОГИ.fullmatch(keys[0])))
        if tag == "без-строки":
            check("отказ без-строки: в сообщении — причина из вывода publish.sh", True,
                  bool(msgs) and "замок 2" in msgs[0])


def case_no_consent_said_once(root: Path) -> None:
    # И-5: «не пойдёт: нет согласия» — при переходе (первый день или вчера было согласие), не
    # каждый день. Поломка, которая оставит зелёной: молчать всегда — ловит первое сообщение.
    s = Stand(root, "нет-согласия-раз", consent=False)
    s.plan({"head": {"состояние": "выпущен", "тег": "v0.2.0"}, s.p2: {"состояние": "выпущен", "тег": "v0.2.0"}})
    said = []
    for n, day in enumerate(("2026-11-18", "2026-11-19", "2026-11-20")):
        s.go(day)
        said += [m for m in s.said() if "не пойдёт" in m]
        check(f"нет-согласия {day}: «не пойдёт» сказано один раз (первый день)", 1, len(said))
    t = Stand(root, "снято-раз")
    t.plan({"head": {"состояние": "выпущен", "тег": "v0.2.0"}, t.p2: {"состояние": "выпущен", "тег": "v0.2.0"}})
    said = []
    t.go()
    said += [m for m in t.said() if "не пойдёт" in m]
    t.say(at("09:00", "2026-11-19"), "останови поезд", "1600")
    for day, want in (("2026-11-19", 1), ("2026-11-20", 1)):
        t.go(day)
        said += [m for m in t.said() if "не пойдёт" in m]
        check(f"снято {day}: «не пойдёт» — при переходе один раз", want, len(said))


def case_red_core_then_red_choice(root: Path) -> None:
    # Н-4: красное ядро на свежем, красный выбор на прошлом зелёном — прошлый срез был, и
    # причина — исход второго хода; список красных пуст — нет «красные ; …».
    s = Stand(root, "н4")
    s.green_slice(s.p1, s.s1)
    s.plan({"head": {"состояние": "красное ядро", "ядро": "красное: секреты по диапазону"},
            s.p2: {"состояние": "красное ядро", "ядро": "красное: секреты по диапазону"},
            s.p1: {"состояние": "красный выбор", "красные": "проба-игрек"}})
    s.go()
    check("н4: прошлый зелёный срез P1 пробован", [["--поезд", s.p2], ["--поезд", s.p1]], s.published_args())
    msgs = s.said()
    day = s.day()
    check("н4: владельцу одно сообщение", 1, len(msgs))
    check("н4: нет «красные ;» при пустом списке красных", False, any("красные ;" in m for m in msgs))
    check("н4: причина — не «прошлого зелёного среза нет» (он был)", False,
          "прошлого зелёного среза нет" in (day.get("причина") or "")
          or any("прошлого зелёного среза нет" in m for m in msgs))


def case_on_refused_in_battle(root: Path) -> None:
    # К-2 (сторона поезда): `--ход --на <завтра>` сдвигал день, окно «Стоп» и «уже ходил»;
    # боевой ход судит по часам машины. Зов без носителя стенда — как из командной строки.
    s = Stand(root, "на-в-бою")
    s.plan({"head": {"состояние": "выпущен", "тег": "v0.2.0"}})
    proc = subprocess.run([sys.executable, str(TRAIN), "--ход", "--на", at("12:05")], cwd=str(s.yard),
                          env=s.env, capture_output=True, text=True, timeout=60)
    out = proc.stdout + proc.stderr
    check("на-в-бою: --ход --на из командной строки — отказ, код ≠ 0", True, proc.returncode != 0)
    check("на-в-бою: отказ правилом, называет «--на», без трассировки", (True, False),
          ("--на" in out, "Traceback" in out))
    check("на-в-бою: ни publish.sh, ни train.day, ни train.notice", ([], [], []),
          (s.published_args(), s.rows("train.day"), s.rows("train.notice")))
    dry = subprocess.run([sys.executable, str(TRAIN), "--сухо", "--на", at("12:05")], cwd=str(s.yard),
                         env=s.env, capture_output=True, text=True, timeout=60)
    check("на-в-бою: --сухо --на принят (код 0, «решение:»)", (0, True),
          (dry.returncode, "решение:" in dry.stdout))


FAILING_ALERT = """#!/usr/bin/env python3
import json, sys
with open({log!r}, "a", encoding="utf-8") as fh:
    fh.write(json.dumps(sys.argv[1:], ensure_ascii=False) + "\\n")
sys.exit(1)
"""


def case_alert_refused_single_call(root: Path) -> None:
    # Отказ alert-task.py не повод звать его второй раз с общим ключом: мутация «при отказе —
    # второй зов с release-train:red» иначе зелёная (строгая заглушка отвечает 0 на годный ключ).
    for tag, plan, key in (("красная", {"состояние": "красный выбор", "красные": "проба-икс"},
                            red_key("проба-икс")),
                           ("не-дошли", {"состояние": "не дошли"}, "release-train:not-finished")):
        s = Stand(root, f"карточка-отказ-{tag}")
        log = s.yard / "failing-alert.log"
        (s.proj / "scripts" / "alert-task.py").write_text(FAILING_ALERT.format(log=str(log)), encoding="utf-8")
        s.plan({"head": plan, s.p2: plan})
        s.go()
        calls = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()] if log.exists() else []
        check(f"карточка-отказ {tag}: alert-task отвечает 1 — зов ровно один, ключ {key}", [key],
              [c[c.index("--key") + 1] for c in calls if "--key" in c])


CASES = (case_stand_alive,
         case_state1_nothing, case_state2_green, case_journal_digests_open, case_state3_previous_green,
         case_state3_foreign_green, case_state3_older_than_tag, case_state4_core_red,
         case_state5_not_finished, case_no_previous_release,
         case_schedule_before_window, case_notice, case_notice_minutes_from_data, case_train_at_from_data,
         case_train_off, case_template_train_off, case_one_train_per_day, case_dry_run,
         case_lock_held_outside, case_lock_two_trains,
         case_consent_valid, case_consent_missing, case_consent_expired, case_consent_cap_from_data,
         case_consent_until_over_cap, case_consent_unknown_inbox_id, case_consent_quote_mismatch,
         case_consent_withdrawn, case_consent_broken, case_stop_after_notice, case_stop_before_notice,
         case_no_notice_no_train,
         case_off_schedule, case_off_schedule_refusal_not_crash, case_red_check_card_key,
         case_judge_text_is_grant, case_grant_word, case_cap_over_30, case_button_consent,
         case_publish_refusal_tells, case_no_consent_said_once, case_red_core_then_red_choice,
         case_on_refused_in_battle, case_alert_refused_single_call,
         case_guard_stand_alive, case_restart_after_stop, case_restart_once_after_red,
         case_restart_button_consent, case_forged_word, case_stop_after_restart, case_restart_word_forged, case_stop_tells_owner,
         case_schedule_one_source)


def main(argv: list[str]) -> int:
    global checked, failed
    only = argv[argv.index("--случай") + 1] if "--случай" in argv else None
    chosen = [c for c in CASES if only is None or c.__name__ == f"case_{only}" or c.__name__ == only]
    if not chosen:
        print(f"нет случая «{only}» — разбор пуст, это провал")
        return 1
    if not TRAIN.exists():
        print(f"нет {TRAIN}: случаи идут, механизма нет — красные")
    with tempfile.TemporaryDirectory(prefix="проба-поезда-") as raw:
        for case in chosen:
            print(f"— {case.__name__}")
            try:
                case(Path(raw))
            except Exception as exc:  # noqa: BLE001 — падение случая = провал, не падение пробы
                checked += 1
                failed += 1
                print(f"  ПЛОХО {case.__name__}: исключение {type(exc).__name__}: {exc}")
            finally:
                # Стенды случая больше не зовутся: их серверы закрываются сразу, иначе потоки
                # всех стендов прогона не помещаются в предел памяти (ulimit -v).
                while STUBS:
                    STUBS.pop().close()
    print(f"SELFTEST: {'зелёный' if not failed else 'КРАСНЫЙ'} ({checked} проверок, "
          f"{len(chosen)} случаев, неудач {failed})")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
