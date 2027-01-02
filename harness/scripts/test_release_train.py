#!/usr/bin/env python3
"""Пробы поезда выпусков по заполнению scripts/release-train.py — до кода (фаза 2; слово владельца 04.12).

Спека поезда выпусков: §4.2 (состояния среза 1–5), §4.1/§4.4
(журнал release-train.jsonl, хэши среза открыты — DIGEST_KEYS), §5.1 (ход, весть выхода,
перезапуск словом владельца), §5.2 (согласие без срока: поезд едет сам, слово 17.11), §5.3 (замок, нет прошлого тега),
§11 «Фаза 2». Договор — контракт задачи (pretask.yaml), трейлер Dev-Map коммита.

Что проба ждёт от кода (сверх спеки, договор берёт сторону):
  * корни: проект — PROJECT_DIR из install.conf (HARNESS_INSTALL_CONF), пакет —
    config.katalog_paketa() (HARNESS_STARTER), журналы — HARNESS_LOG_DIR; cwd пробы — не проект;
  * ключ RELEASE_TRAIN_AT — выключатель (пусто — поезд выключен, иначе «ЧЧ:ММ»; расписания нет);
    предел ожидания очереди — `ждёт_очередь_мин` проекта; срока у согласия нет;
  * поезд зовёт `bash $PROJECT_DIR/scripts/publish.sh --поезд [<sha пакета>]`, канал —
    `bash $PROJECT_DIR/scripts/tg_send.sh "<текст>"`, карточки —
    `python3 $PROJECT_DIR/scripts/alert-task.py --key release-train:<…> --title … --text …`;
    вердикт publish.sh читает из ПОСЛЕДНЕЙ строки train.step журнала, дописанной после зова;
  * `--ход [--на ISO]` — заход (cron каждые 5 мин). Новый поезд (прошлый выпустил или отказал
    не красными) едет от одной правки (срез пакета ≠ прошлого выпуска), когда очередь слияния
    пуста или с прибытия прошлого (train.day «конец») прошло `ждёт_очередь_мин`; повтор после
    красных (состояние 3–4, не поехал) — первым заходом с новым срезом, не ждёт; выпусков в
    сутки сколько угодно; владельцу одна весть — итог хода с составом, без вопроса
    («Поезд ушёл» до publish.sh не шлётся: при отказе чек-листа шла парой с «не ушёл»);
  * `--сухо --на ISO` — печать «срез: … », «состав: … », «решение: … »; ни publish.sh, ни
    канала, ни строки train.day;
  * `--согласие [--на ISO]` — суд согласия: код 0 и «согласие: есть …» без даты «до», иначе 1 и причина;
  * строки поезда — events.emit в журнал release-train (src scripts/release-train.py):
    train.day; в data — «на» (логическое время хода, ISO) и «конец», у train.day —
    «состояние» 1–5 (None, если поезд не поехал до ворот), «решение», «причина», «срез_проекта»,
    «срез_пакета» (у выпуска — ВЫПУЩЕННЫЙ срез), «тег»;
  * согласие — $LOG_DIR/release-train-consent.json {v, источник: "inbox", id_входящего,
    цитата}; записи нет — судится последнее слово «согласен на поезд» журнала входящих (нет
    ни одного — согласия нет: предохранитель новой установки); судья: id есть в inbox.jsonl (owner_word, с message_id) и чат строки — чат
    владельца (TG_CHAT_ID паспорта), ТЕКСТ входящего — сама фраза согласия (та же функция
    разбора, что у on_inbox: «согласен на поезд[.]», без вопроса и оговорок), цитата равна
    всему тексту, «дано» — по Telegram, после «дано» нет «останови поезд»; давность не судится. Суд
    согласия — только `--согласие`: допуск (ход и замок 2) его не спрашивает — поезд едет сам (слово
    владельца 03.12/04.12); «Стоп» (первое слово) после прибытия прошлого поезда —
    выход на этом срезе отменён, запись цела; новая правка — новый поезд;
  * согласие кнопкой — «Да» владельца (from_id) на просьбу вида «поезд», цель «поезд»
    (consent-requests.jsonl / consent-buttons.jsonl, owner_word) — согласием не служит (F8);
  * on_inbox (`train_consent.py inbox <log_dir> <id>`) сам отвечает владельцу через
    tg_send.sh проекта: «записано» (без срока), «снято»; на «перезапусти поезд» из чата владельца —
    «принято, поезд пойдёт в ближайший ход»;
  * поезд зовёт publish.sh со срезом пакета захода (HEAD), sha в доводе;
  * граница прицепов (план поезда §6а, слово владельца 04.12 05:32): прицеп — коммит пакета после
    выпущенного среза пакета (его и везёт publish.sh: «после среза влито N коммит(ов) в пакет —
    следующий поезд»); ход берёт не больше `прицепов_на_ход` (нет ключа — 20): срез — N-й прицеп,
    его пара в проекте — по метке очереди «Очередь слияния: <ветка> <sha12 проекта>» в сообщении
    коммита пакета; пару поезд кладёт строкой журнала поезда до зова (её читает publish.sh, как
    train_journal_find), состав — задачи проекта до пары. Ход HEAD целиком (прицепов ≤ N, повтор
    после красных, перезапуск, меток нет) пары не пишет: срез проекта publish.sh снимает под
    замком очереди; меток нет среди первых N — в train.cut «без_метки: true». Отказ до зова
    пишет срез хода, а не HEAD: «тот же срез — не ехать» судит его. Прицепов больше 3N — одна весть
    «поезд отстаёт на K коммитов» (K — прицепов на заходе), до отставания ≤ N вторая не шлётся;
    в перегрузе новый поезд не ждёт очередь слияния, пока отставание не станет ≤ N;
  * ход работает кодом, загруженным на заходе: правка файлов поезда во время хода не действует;
  * перезапуск (решение управляющего 20.11): годное слово «перезапусти поезд» за день (текст
    входящего — сама фраза, цитата — весь текст, чат владельца) — ближайший ход cron БЕЗ флага
    едет, не дожидаясь очереди и без нового среза, на СВЕЖЕМ срезе (HEAD на момент хода), владельцу — срез и состав; слово
    снимает более ранний «Стоп» и действует один раз;
  * тот же срез после отказа не повторяется; «Стоп» держит и повтор;
  * допуск — один суд train_consent.admit: ход и замок 2 publish.sh (deploy_guard) судят
    одинаково; выключатель RELEASE_TRAIN_AT — из ручек носителя, как у admit;
  * «Стоп» владельца — сообщение «поезд отменён по твоему слову», карточки «починка» нет;
  * `--на` в `--ход` принимается только с носителем стенда: из командной строки — отказ;
  * отказ publish.sh, кроме «уже идёт», — одно сообщение владельцу и карточка уровня
    «починка»; «уже идёт» — молча; отказ до ворот — владельцу только при переходе.
  * F8 (решение владельца 20.11): согласие годно, только если Telegram его подтвердил; кнопка «Да»
    вида «поезд» согласием на срок не служит. Допуск и «перезапусти поезд» Telegram не спрашивают:
    сверка — пересылка из чата владельца, а пересланное он видит своим сообщением от бота.
Носитель слова владельца на стенде — owner_word.Носитель стенда (обёртка, как в
test_consent_buttons.py): окружение судье не хозяин. Telegram стенда — подставной Bot API
(scripts/lib/bot_api_stub.py), у каждого стенда свой: слова стенда «есть в Telegram», если стенд
не сказал иного (say(real=False) — подложная строка журнала входящих).
Механизм — рядом или HARNESS_RELEASE_TRAIN (дверь для мутаций копии).

Прогон: python3 scripts/test_release_train.py [--случай <имя>] [--шард i/N] [--список]
(и `python3 scripts/release-train.py --selftest` — тот же прогон).
"""
from __future__ import annotations

import datetime as dt
import fcntl
import hashlib
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import types
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
# Заглушка Bot API — помощник пробы, берётся рядом с пробой, а не у механизма под дверью.
sys.path.insert(0, str(HERE / "lib"))
import demon_parts  # noqa: E402
from bot_api_stub import BotApi, write_token  # noqa: E402
from stand import git_with  # noqa: E402
TRAIN = Path(os.environ.get("HARNESS_RELEASE_TRAIN") or HERE / "release-train.py")
LIB = TRAIN.parent / "lib"
# Замок 2 стенда GuardStand — НАСТОЯЩИЕ ворота: рядом с поездом или копия мутации.
GUARD = Path(os.environ.get("DEPLOY_GUARD_UNDER_TEST") or TRAIN.parent / "deploy_guard.py")
STOP_LINE = HERE / "stop-line.py"
GIT_ENV = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
           "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"}
DAY = "2026-11-18"
TZ = "+05:00"
CONSENT_QUOTE = "согласен на поезд"
CONSENT_ID = "501"
CONSENT_TS = f"2026-11-10T10:00:00{TZ}"
OWNER = "4242"
VERIFY_CHAT = "-1007770001"
# Подставные Bot API стендов текущего случая: закрываются после случая.
STUBS: list = []  # BotApi и QueueHolder: закрываются в конце случая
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
if spec.get("постоянные"):
    # Час ожидания пробе не нужен: постоянные поезда (период, а не поведение) стенд ставит свои.
    import importlib.util
    found = importlib.util.spec_from_file_location("release_train", spec["argv"][0])
    train = importlib.util.module_from_spec(found)
    found.loader.exec_module(train)
    for name, value in spec["постоянные"].items():
        getattr(train, name)  # нет такой постоянной — проба падает, а не судит прежнюю
        setattr(train, name, value)
    sys.exit(train.main(sys.argv[1:]))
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
# или «head»; срез проекта — из карты стенда «пакет → проект», иначе (при доводе) из журнала
# поезда, как у боевого publish.sh (train_journal_find), иначе master.
STUB_PUBLISH_PY = r"""
import fcntl, json, os, subprocess, sys, time
LOG, PKG, PROJ = sys.argv[1], sys.argv[2], sys.argv[3]
args = sys.argv[4:]
plan = json.load(open(os.path.join(LOG, "stub-publish-plan.json"), encoding="utf-8"))
slices = json.load(open(os.path.join(LOG, "stub-slices.json"), encoding="utf-8"))
arg = args[1] if len(args) > 1 and args[0] == "--поезд" else ""
pkg = arg or subprocess.run(["git", "-C", PKG, "rev-parse", "HEAD"], capture_output=True,
                            text=True).stdout.strip()

def paired(pkg):
    # Как train_journal_find боевого publish.sh: срез проекта — из последней строки журнала
    # поезда с этим срезом пакета (только при доводе).
    found = ""
    for line in open(os.path.join(LOG, "release-train.jsonl"), encoding="utf-8").read().splitlines():
        try:
            data = json.loads(line)["data"]
        except (ValueError, KeyError, TypeError):
            continue
        if isinstance(data, dict) and data.get("срез_пакета") == pkg and data.get("срез_проекта"):
            found = str(data["срез_проекта"])
    return found

proj = slices.get(pkg) or (arg and paired(pkg)) or subprocess.run(
    ["git", "-C", PROJ, "rev-parse", "master"], capture_output=True, text=True).stdout.strip()
step = dict(plan.get(arg or "head") or {"состояние": "красный выбор", "красные": "нет плана"})

def row(data, outcome):
    data = {"срез_проекта": proj, "срез_пакета": pkg, "прошлый_тег": "v0.1.0", **data}
    line = {"v": 1, "ts": time.strftime("%Y-%m-%dT%H:%M:%S+05:00"), "src": "scripts/publish.sh",
            "event": "train.step", "outcome": outcome, "data": data}
    with open(os.path.join(LOG, "release-train.jsonl"), "a", encoding="utf-8") as fh:
        fh.write(json.dumps(line, ensure_ascii=False) + "\n")

def log(word):
    # Текст файла заметок довода — в строку зова: поезд вправе стереть файл после хода.
    notes = (open(args[args.index("--заметки-поезда") + 1], encoding="utf-8").read()
             if "--заметки-поезда" in args else None)
    with open(os.path.join(LOG, "stub-publish.log"), "a", encoding="utf-8") as fh:
        fh.write(json.dumps({"доводы": args, "замок": word, "заметки": notes}, ensure_ascii=False) + "\n")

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
published = step.pop("опубликовал", None)  # {сборка, файл, текст}: в тег ложится не то, что дал ход
if published:
    git = ["git", "-C", published["сборка"], "-c", "user.name=t", "-c", "user.email=t@t"]
    with open(os.path.join(published["сборка"], published["файл"]), "w", encoding="utf-8") as fh:
        fh.write(published["текст"])
    for command in (["add", "-A"], ["commit", "-qm", "выпуск"], ["tag", step["тег"]]):
        subprocess.run([*git, *command], check=True, capture_output=True)
print(step.pop("печать", ""), flush=True)
sys.stdout.buffer.write(bytes.fromhex(step.pop("байты", "")))
sys.stdout.buffer.flush()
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
text=(); while [ $# -gt 0 ]; do case "$1" in --вид) shift ;; *) text+=("$1") ;; esac; shift; done
printf '%s' "${{text[*]}}" | tr '\\n' ' ' >> "{log}/stub-tg.log"; echo >> "{log}/stub-tg.log"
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
согласие: {{ срок_среза_ч: 24 }}
окно_срезов: 20
"""
DEV_MAP = """lines:
  - id: harness
    tasks:
      - {id: hr.a, status: done, title: проверенная}
      - {id: hr.b, status: test, title: непроверенная}
"""

NOTES = "ЧТО-НОВОГО.md"
RELEASED_NOTES = """# Что нового

## 2026-11-17 — Выпуск 0.1.0: первый выпуск

### Добавлено

- Первый выпуск.

### Что изменилось для вас

- Харнес можно поставить.
"""
# Карта стенда заметок: починка → «Исправлено», разработка → «Добавлено»; письмо копии
# (завёл evolution-net.py) и название со словарём смены — счётом одной строкой.
NOTES_DEV_MAP = """lines:
  - id: harness
    tasks:
      - {id: hr.fix, status: test, title: "Панель не теряет кнопку режима", глубина: {характер: починка},
         summary: "Кнопка режима пропадала с панели после перезагрузки страницы"}
      - {id: hr.feat, status: test, title: "Поезд сам пишет запись о выпуске", глубина: {характер: разработка}}
      - {id: hr.evo-sample-35-x, status: test, title: "? от sample-35: x", завёл: scripts/evolution-net.py, глубина: {характер: разработка}}
      - {id: hr.jargon, status: test, title: "Гейт карты читает dev-map.yaml", глубина: {характер: починка}}
"""

checked = 0
failed = 0


# Предел одного хода на стенде — страховка от зависания, а не мера скорости: 22.12 при нагрузке 30–40 на
# 8 ядрах исправный ход не укладывался в 60 с, и проба краснела на пустом выводе.
RUN_CAP_SEC = 240


def settled_lines(path: Path, calls: int = 0, quiet: float = 1.5, cap: float = 20.0) -> list[list[str]]:
    """Строки лога заглушки alert-task: поезд зовёт её отсоединённо и не ждёт, под нагрузкой она
    пишет заметно позже конца хода. Ждём calls строк (не дольше cap), затем тишины quiet секунд —
    лишний зов тоже успевает попасть в ответ. calls=0 — зова быть не должно: ждём только тишины."""
    started, last, seen_at = time.monotonic(), "", time.monotonic()
    while time.monotonic() - started < cap:
        text = path.read_text(encoding="utf-8") if path.exists() else ""
        if text != last:
            last, seen_at = text, time.monotonic()
        elif last.count("\n") >= calls and time.monotonic() - seen_at >= quiet:
            break
        time.sleep(0.1)
    return [json.loads(line) for line in last.splitlines() if line.strip()]


def check(name: str, want, got) -> None:
    global checked, failed
    checked += 1
    ok = want == got
    if not ok:
        failed += 1
    print(f"  {'ок   ' if ok else 'ПЛОХО'} {name}" + ("" if ok else f": ждали {want!r}, получили {got!r}"))


git = git_with(env=GIT_ENV)


def commit(repo: Path, message: str) -> str:
    # Метка карточки без кода новостью не считается: правка стенда с меткой несёт файл кода.
    if "\nDev-Map: " in message:
        with open(repo / "правки.txt", "a", encoding="utf-8") as fh:
            fh.write(message.splitlines()[0] + "\n")
        git(repo, "add", "правки.txt")
    git(repo, "commit", "-q", "--allow-empty", "-m", message)
    return git(repo, "rev-parse", "HEAD")


class Stand:
    """Проект и пакет git со срезами S0/P0 (прошлый выпуск v0.1.0), S1/P1 (hr.a), S2/P2 (hr.b)."""

    def __init__(self, root: Path, name: str, *, train_at: str = "12:00",
                 package_after: bool = True, released: bool = True,
                 consent: dict | None | bool = True, notes: str | None = None, dev_map: str = DEV_MAP):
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
        (self.proj / "dev-map.yaml").write_text(dev_map, encoding="utf-8")
        (self.proj / "harness" / "config" / "release-train.yaml").write_text(
            RELEASE_TRAIN_YAML.format(), encoding="utf-8")
        (self.proj / "scripts" / "stub_publish.py").write_text(STUB_PUBLISH_PY, encoding="utf-8")
        (self.proj / "scripts" / "publish.sh").write_text(
            "#!/usr/bin/env bash\nexec python3 \"$(dirname \"$0\")/stub_publish.py\" "
            f"'{self.logs}' '{self.pkg}' '{self.proj}' \"$@\"\n", encoding="utf-8")
        (self.proj / "scripts" / "tg_send.sh").write_text(STUB_TG.format(log=self.logs), encoding="utf-8")
        (self.proj / "scripts" / "alert-task.py").write_text(STUB_ALERT.format(log=self.logs), encoding="utf-8")
        git(self.proj, "add", "-A")
        if notes is not None:
            # Заметки выпуска пакета: записи прошлого выпуска лежат в его срезе P0.
            (self.pkg / NOTES).write_text(notes, encoding="utf-8")
            git(self.pkg, "add", "-A")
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
        # consent=False — новая установка: ни записи, ни слова согласия в журнале входящих.
        if consent is not False:
            self.say(CONSENT_TS, CONSENT_QUOTE, CONSENT_ID)
        if consent is True:
            self.consent()
        elif isinstance(consent, dict):
            self.consent(**consent)
        install = {"LOG_DIR": str(self.logs), "PROJECT_DIR": str(self.proj), "AUTONOMY": "full",
                   "TG_CHAT_ID": OWNER, "TG_TOKEN_FILE": str(write_token(self.yard)),
                   "TG_VERIFY_CHAT_ID": VERIFY_CHAT}
        harness = {"RELEASE_TRAIN_AT": train_at,
                   "STARTER_DIR": str(self.pkg)}
        self.install = self.yard / "install.conf"
        self.harness = self.yard / "harness.conf"
        self.install.write_text("".join(f'{k}="{v}"\n' for k, v in install.items()), encoding="utf-8")
        self.harness.write_text("".join(f'{k}="{v}"\n' for k, v in harness.items()), encoding="utf-8")
        self.configured("08:00")
        self.passport, self.knobs = install, harness
        self.constants: dict = {}
        self.mark = 0
        # Пояс стенда — пояс его времён (+05:00): admit режет сутки и AT по местному поясу
        # процесса, и на машине в другом поясе «12:05+05:00» был бы до выхода.
        # Паспорт стенда — и в окружение: config.конфиг() ставит окружение выше файла, а ворота
        # поезда экспортируют PROJECT_DIR дерева среза — ход стенда звал бы его publish.sh.
        self.env = {**os.environ, **GIT_ENV, **install, "HARNESS_INSTALL_CONF": str(self.install),
                    "HARNESS_CONF": str(self.harness), "HARNESS_LOG_DIR": str(self.logs),
                    "HARNESS_STARTER": str(self.pkg), "TZ": "<+05>-5"}

    def configured(self, hhmm: str) -> None:
        """harness.conf изменён в hhmm дня стенда: поезд сравнивает время файла с началом суда красных."""
        moment = dt.datetime.fromisoformat(at(hhmm)).timestamp()
        os.utime(self.harness, (moment, moment))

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
                              cwd=str(self.yard), env=self.env, capture_output=True, text=True, timeout=RUN_CAP_SEC)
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

    def finished_cards(self, ids: list[str]) -> None:
        """Карточки ids закончены: дописаны в карту и лежат в следующем коммите проекта."""
        with open(self.proj / "dev-map.yaml", "a", encoding="utf-8") as fh:
            fh.writelines(f"      - {{id: {task}, status: test, title: задача {task[3:]}}}\n" for task in ids)
        git(self.proj, "add", "dev-map.yaml")

    def add_slice(self, task: str) -> tuple[str, str]:
        """Ещё один срез проекта и пакета — новая правка в master; карта рабочего дерева — в срезе."""
        git(self.proj, "add", "-A")
        proj = commit(self.proj, f"правка {task}\n\nDev-Map: {task}")
        pkg = commit(self.pkg, f"пакет {task}")
        slices = json.loads((self.logs / "stub-slices.json").read_text(encoding="utf-8"))
        self.write_json("stub-slices.json", {**slices, pkg: proj})
        return proj, pkg

    def consent(self, **over) -> None:
        record = {"v": 1, "источник": "inbox", "id_входящего": CONSENT_ID, "цитата": CONSENT_QUOTE, **over}
        self.write_json("release-train-consent.json", record)

    def mark_said(self) -> None:
        """Сообщения владельцу дальше считает said()."""
        self.mark = len(self.messages())

    def go(self, day: str = DAY) -> tuple[int, str]:
        """Заход 12:05: правки есть, очередь слияния пуста — поезд по заполнению едет."""
        self.mark_said()
        return self.train("--ход", "--на", at("12:05", day))

    def said(self) -> list[str]:
        """Сообщения владельцу после метки — об исходе; «Поезд ушёл» не шлётся вовсе
        (case_checklist_one_message), и прошедшая весть не прячется за фильтром."""
        return self.messages()[self.mark:]

    def train(self, *args: str, timeout: int = RUN_CAP_SEC) -> tuple[int, str]:
        spec = {"lib": str(LIB), "папка": str(self.logs), "паспорт": self.passport, "граница": str(self.yard),
                "ручки": self.knobs, "bot_api": self.api.url, "argv": [str(TRAIN), *args],
                "постоянные": self.constants}
        try:
            proc = subprocess.run([sys.executable, "-I", "-c", RUNNER, json.dumps(spec, ensure_ascii=False)],
                                  cwd=str(self.yard), env=self.env, capture_output=True, text=True,
                                  timeout=timeout)
        except subprocess.TimeoutExpired:
            print(f"    [{' '.join(args)}] ход снят: предел {timeout} с")
            return -9, "предел времени"
        if os.environ.get("PROBE_VERBOSE"):
            print(f"    [{' '.join(args)}] код {proc.returncode}: {(proc.stdout + proc.stderr)[-600:]}")
        return proc.returncode, proc.stdout + proc.stderr

    def start(self, *args: str, code: Path = TRAIN) -> subprocess.Popen:
        spec = {"lib": str(code.parent / "lib"), "папка": str(self.logs), "паспорт": self.passport,
                "граница": str(self.yard), "ручки": self.knobs, "bot_api": self.api.url,
                "argv": [str(code), *args], "постоянные": self.constants}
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

    def alerts(self, calls: int = 0) -> list[list[str]]:
        return settled_lines(self.logs / "stub-alert.log", calls)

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

    def train(self, *args: str, timeout: int = RUN_CAP_SEC) -> tuple[int, str]:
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
RELEASED3 = {"состояние": "выпущен", "тег": "v0.3.0"}
RESTART_PHRASE = "перезапусти поезд"


def restart(s: Stand, when: str, mid: str, text: str = RESTART_PHRASE, chat: str = "4242",
            day: str = DAY) -> list[str]:
    """Слово владельца и его разбор диспетчером (on_inbox), как в бою; → ответы владельцу на слово."""
    before = len(s.messages())
    s.say(at(when, day), text, mid, chat=chat)
    s.on_inbox(mid)
    return s.messages()[before:]


def stopped_day(s: Stand) -> None:
    """«Стоп» 11:30, заход 12:05 — выход на срезе P2 отменён словом владельца."""
    s.mark_said()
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
    # Поломка, которую ловит: поезд зовёт publish.sh и шлёт владельцу «Поезд ушёл», когда везти
    # нечего; каждый заход cron пишет строку хода.
    s = Stand(root, "сост1", package_after=False)
    s.plan({"head": RELEASED, s.p0: RELEASED})
    code, out = s.go()
    check("сост1: код 0", 0, code)
    check("сост1: publish.sh не зван", [], s.published_args())
    check("сост1: владельцу ничего — и вести выхода нет", [], s.messages())
    check("сост1: строки хода нет — заход cron без правок не пишет журнал", [], s.rows("train.day"))


def case_state2_green(root: Path) -> None:
    # Поезд везёт срез захода — HEAD master и пакета (master линеен) — и отдаёт sha пакета
    # publish.sh: выпущен ровно тот срез, чей состав сказан владельцу.
    # Поломка, которую ловит: зов `--поезд` без sha (publish.sh возьмёт HEAD, что влилось позже
    # вести); состав сообщения не по выпущенному срезу.
    s = Stand(root, "сост2")
    s.plan({"head": RELEASED, s.p2: RELEASED})
    code, out = s.go()
    check("сост2: код 0", 0, code)
    check("сост2: publish.sh зван один раз на срез захода P2 (sha в доводе)", [["--поезд", s.p2]],
          s.published_args())
    day = s.day()
    check("сост2: состояние 2", 2, day.get("состояние"))
    check("сост2: тег v0.2.0 в записи", "v0.2.0", day.get("тег"))
    check("сост2: срез_пакета записи — P2", s.p2, day.get("срез_пакета"))
    check("сост2: срез_проекта записи — S2", s.s2, day.get("срез_проекта"))
    msgs = [m for m in s.messages() if "Выпуск" in m]
    check("сост2: владельцу одна весть — итог выпуска", 1, len(s.messages()))
    # Оглашение замка 3: непроверенное едет и названо (И-4), состав — числом.
    check("сост2: сообщение — тег, «Закончено задач: 2», «Ждут твоей проверки: 1 — непроверенная», без hr.", True,
          len(msgs) == 1 and has(msgs[0], "v0.2.0", "Закончено задач: 2.", "Ждут твоей проверки: 1 — непроверенная")
          and "hr." not in msgs[0])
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
    check("сост3: publish.sh — свежий срез P2, затем прошлый зелёный срез P1", [["--поезд", s.p2], ["--поезд", s.p1]],
          s.published_args())
    day = s.day()
    check("сост3: состояние 3", 3, day.get("состояние"))
    check("сост3: выпущен срез P1 (срез_пакета записи)", s.p1, day.get("срез_пакета"))
    check("сост3: тег v0.2.0", "v0.2.0", day.get("тег"))
    msgs = s.said()
    check("сост3: владельцу одно сообщение", 1, len(msgs))
    check("сост3: владельцу — что вышло; срез и имя красной — в журнале", (True, False, False, "проба-икс"),
          (bool(msgs) and msgs[0].startswith("Выпуск v0.2.0 вышел."), "срез" in "".join(msgs),
           "проба-икс" in "".join(msgs), day.get("красные_свежего")))
    keys = [a[a.index("--key") + 1] for a in s.alerts(1) if "--key" in a]
    check("сост3: карточка на красную проверку — ключ release-train:red-<sha1 имени>",
          [red_key("проба-икс")], keys)


def case_state3_green_git_calls(root: Path) -> None:
    # Журнал копится месяцами: git на каждую зелёную строку держал ход и замок очереди больше 10 минут.
    sys.path.insert(0, str(LIB))
    import train_journal  # noqa: E402
    s = Stand(root, "сост3-счёт")

    def asked(since: str, window: int) -> tuple[str, int]:
        with mock.patch.object(train_journal.subprocess, "run", wraps=subprocess.run) as run:
            found = train_journal.previous_green(s.logs / train_journal.JOURNAL, s.proj, since, window) or {}
        return found.get("срез_проекта", ""), run.call_count

    seen = []
    for pkg, proj in [(s.p1, s.s1), (s.p_old, s.s_old)] * 20:
        s.green_slice(pkg, proj)
        seen.append((asked(s.s0, 1), asked(s.s0, 0)))
    check("сост3-счёт: срез на краю окна взят, за окном — нет", (s.s1, ""), (seen[0][0][0], seen[0][1][0]))
    check("сост3-счёт: журнал в 20 раз длиннее — ответ и число запусков git те же", seen[0], seen[-1])
    git(s.proj, "checkout", "-q", "--detach", s.s0)
    s.green_slice(s.p2, commit(s.proj, "мимо master"))
    check("сост3-счёт: пустой и неизвестный прошлый выпуск, срез мимо master — не берутся", ["", "", s.s1],
          [asked(since, 9)[0] for since in ("", "f" * 40, s.s0)])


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
    check("сост4: карточка уровня «починка»", True, any("починка" in " ".join(a) for a in s.alerts(1)))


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
    check("сост5: карточка уровня «починка»", True, any("починка" in " ".join(a) for a in s.alerts(1)))


def case_no_previous_release(root: Path) -> None:
    # §5.3: нет прошлого тега — поезд не идёт; первая публикация — --первая.
    s = Stand(root, "без-тега", released=False)
    s.plan({"head": {"состояние": "выпущен", "тег": "v0.1.0"}, s.p2: {"состояние": "выпущен", "тег": "v0.1.0"}})
    code, out = s.go()
    check("без-тега: publish.sh не зван", [], s.published_args())
    check("без-тега: причина «прошлого выпуска нет»", True, "прошлого выпуска нет" in (s.day().get("причина") or out))


# ── выход по заполнению и весть выхода (§5.1; слово владельца 04.12) ───────────────────────────────────────────────────────
def case_departure_message(root: Path) -> None:
    # Слово владельца 04.12: вместо оповещения с вопросом — короткая весть при выходе, без вопроса.
    # Поломка, которую ловит: весть просит ответа («ответь», «Стоп», «перезапусти поезд»); вести
    # нет; весть не влезает в предел сторожа канала (1200 знаков; 03.12 55 id дали 1834).
    s = Stand(root, "весть-выхода")
    s.plan({"head": RELEASED, s.p2: RELEASED})
    s.go()
    msgs = s.messages()
    # Весть одна — итог хода: «ушёл» до publish.sh при отказе чек-листа шла парой с «не ушёл».
    check("весть-выхода: одна весть — итог «Выпуск v0.2.0 вышел», «Ждут твоей проверки: 1 — непроверенная», без hr.", True,
          len(msgs) == 1 and msgs[0].startswith("Выпуск v0.2.0 вышел.")
          and has(msgs[0], "Ждут твоей проверки: 1 — непроверенная") and "hr." not in msgs[0])
    check("весть-выхода: ни вопроса, ни просьбы ответить", False,
          any(word in m for m in msgs for word in ("ответь", "?", "перезапусти", "Стоп")))
    long = Stand(root, "весть-длинная")
    ids = [f"hr.very-long-task-identifier-for-channel-limit-{n:02d}" for n in range(55)]
    long.finished_cards(ids)
    for task in ids:
        commit(long.proj, f"правка {task}\n\nDev-Map: {task}")
    long.plan({"head": RELEASED, long.p2: RELEASED})
    long.go()
    first = long.messages()[:1]
    check("весть-длинная: весть выхода ≤1200 знаков и с «ещё»", (1, True, True),
          (len(first), bool(first) and len(first[0]) <= 1200, bool(first) and "ещё" in first[0]))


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


def case_two_releases_a_day(root: Path) -> None:
    # Слово владельца 04.12: поезд по заполнению, не раз в сутки — новая правка после выпуска
    # едет тем же днём. Поломка, которую ловит: «поезд сегодня уже выпускал» (admit или ход).
    s = GuardStand(root, "два-в-день")
    s.plan({"head": RELEASED, s.p2: RELEASED})
    s.go()
    _, p3 = s.add_slice("hr.c")
    s.plan({"head": RELEASED3, s.p2: RELEASED, p3: RELEASED3})
    s.train("--ход", "--на", at("12:10"))
    check("два-в-день: второй выпуск дня — P3, замок 2 открыт оба раза", ([["--поезд", s.p2], ["--поезд", p3]],
          ["открыт", "открыт"], 2), (s.published_args(), s.locks(), s.day().get("состояние")))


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
    # Ручной publish.sh --поезд держит release-train.lock: поезд не выдаёт это за
    # «красное ядро»/«не дошли» — ни карточки «починка», ни тревожного сообщения.
    s = Stand(root, "замок-чужой")
    s.plan({"head": {"состояние": "выпущен", "тег": "v0.2.0"}, s.p2: {"состояние": "выпущен", "тег": "v0.2.0"}})
    s.mark_said()
    with open(s.logs / "release-train.lock", "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        code, out = s.train("--ход", "--на", at("12:05"))
    check("замок-чужой: выпуска нет", [], s.published_args())
    check("замок-чужой: вывод «уже идёт»", True, "уже идёт" in out)
    check("замок-чужой: ни карточек, ни состояний 4/5", ([], False),
          (s.alerts(), s.day().get("состояние") in (4, 5)))
    # И-4: «уже идёт» — единственный отказ, о котором поезд молчит.
    check("замок-чужой: владельцу ничего об исходе — «уже идёт» молча", [], s.said())


def case_lock_two_trains(root: Path) -> None:
    s = Stand(root, "замок-два")
    s.plan({"head": {"состояние": "выпущен", "тег": "v0.2.0", "сон": 3}, s.p2: {"состояние": "выпущен", "тег": "v0.2.0", "сон": 3}})
    s.mark_said()
    first = s.start("--ход", "--на", at("12:05"))
    time.sleep(0.8)
    second = s.start("--ход", "--на", at("12:06"))
    for proc in (first, second):
        try:
            proc.communicate(timeout=RUN_CAP_SEC)
        except subprocess.TimeoutExpired:
            proc.kill()
    check("замок-два: выпуск один", 1, len(s.published_args()))
    check("замок-два: владельцу одно сообщение об исходе", 1, len(s.said()))
    check("замок-два: состояние 2 записано один раз", 1,
          sum(1 for r in s.rows("train.day") if r["data"].get("состояние") == 2))
    check("замок-два: ни карточек, ни состояний 4/5", ([], False),
          ([a for a in s.alerts() if "--key" in a],
           any(r["data"].get("состояние") in (4, 5) for r in s.rows("train.day"))))


def case_lock_day_busy(root: Path) -> None:
    # Замок хода занят (идёт прошлый ход): заход ничего не делает и не пишет; ход кончился —
    # ближайший заход едет. Поломка, которую ловит: заход при занятом замке пишет отказ или зовёт
    # publish.sh параллельно.
    s = Stand(root, "замок-хода")
    s.plan({"head": RELEASED, s.p2: RELEASED})
    with open(s.logs / "release-train-day.lock", "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        code, out = s.train("--ход", "--на", at("12:05"))
    check("замок-хода: занят — ни зова, ни train.day, ни вести", (0, [], [], []),
          (code, s.published_args(), s.rows("train.day"), s.messages()))
    s.train("--ход", "--на", at("12:10"))
    check("замок-хода: свободен — ход едет на P2", ([["--поезд", s.p2]], 2), (s.published_args(), s.day().get("состояние")))


# ── согласие (§5.2, вариант 1) ───────────────────────────────────────────────────────────
def consent_verdict(s: Stand, when: str = "12:05") -> tuple[int, str]:
    return s.train("--согласие", "--на", at(when))


def case_consent_valid(root: Path) -> None:
    # Срока нет: поезд едет сам, пока владелец не сказал «останови поезд». Поломка, которую ловит:
    # срок вернулся (30 суток от CONSENT_TS 10.11 — к 20.01 согласие «просрочено»); «до» в выводе.
    s = Stand(root, "согласие")
    code, out = consent_verdict(s)
    check("согласие: годное — код 0", 0, code)
    check("согласие: вывод «согласие: есть», даты «до» нет", (True, False), (has(out, "согласие: есть"), " до " in out))
    code, out = s.train("--согласие", "--на", at("12:05", "2027-01-20"))
    check("согласие: через 71 сутки после слова — по-прежнему есть, код 0", (0, True), (code, "согласие: есть" in out))


def case_consent_missing(root: Path) -> None:
    # Слово владельца 03.12/04.12: поезд едет сам, без его подтверждения; стоп — только «Стоп».
    # Суд --согласие по-прежнему отвечает, есть ли запись, но допуск его не спрашивает.
    # Поломка, которую ловит: admit снова требует согласия — поезд новой установки встаёт навсегда.
    s = Stand(root, "без-согласия", consent=False)
    s.plan({"head": {"состояние": "выпущен", "тег": "v0.2.0"}, s.p2: {"состояние": "выпущен", "тег": "v0.2.0"}})
    code, out = consent_verdict(s)
    check("без-согласия: суд — код 1, «нет согласия»", (1, True), (code, "нет согласия" in out))
    s.go()
    check("без-согласия: ни записи, ни слова, «Стопа» нет — поезд едет на P2", [["--поезд", s.p2]],
          s.published_args())
    day = s.day()
    check("без-согласия: train.day — выпуск, причины «нет согласия» нет", (2, False),
          (day.get("состояние"), "нет согласия" in (day.get("причина") or "")))
    g = GuardStand(root, "без-согласия-замок", consent=False)
    g.plan({"head": RELEASED, g.p2: RELEASED})
    g.go()
    check("без-согласия: НАСТОЯЩИЙ замок 2 открыт без согласия и без кнопки", (["открыт"], [0]),
          (g.locks(), [c.get("кнопка") for c in g.publish_calls()]))


def case_stop_without_consent(root: Path) -> None:
    # Согласия нет, а «Стоп» есть — поезд стоит по «Стопу». Поломка, которую ловит: вместе с судом
    # согласия из допуска ушёл и «Стоп» (_day_refusal не зовётся).
    s = Stand(root, "стоп-без-согласия", consent=False)
    s.plan({"head": RELEASED, s.p2: RELEASED})
    s.mark_said()
    s.say(at("11:30"), "Стоп", "811")
    s.train("--ход", "--на", at("12:05"))
    check("стоп-без-согласия: поезд не идёт", [], s.published_args())
    check("стоп-без-согласия: train.day — причина «стоп»", True, "стоп" in (s.day().get("причина") or "").lower())
    check("стоп-без-согласия: владельцу «отменён по твоему слову»", True,
          any("отменён по твоему слову" in m for m in s.said()))


def case_withdraw_word_stops(root: Path) -> None:
    # Решение оркестратора 07.12: «останови поезд» останавливает, как «Стоп» (человек сказал
    # остановить — поезд стоит), и ответ владельцу говорит «остановлен», а не «согласие снято».
    # Поломка, которую ловит: допуск судит только «Стоп» — «останови поезд» без согласия поезд не
    # держит; ответ обещает снятие согласия, которого допуск не спрашивает.
    s = Stand(root, "останови-как-стоп", consent=False)
    s.plan({"head": RELEASED, s.p2: RELEASED})
    before = len(s.messages())
    s.say(at("11:30"), "останови поезд", "841")
    s.on_inbox("841")
    replies = s.messages()[before:]
    check("останови-как-стоп: владельцу одно сообщение «поезд остановлен», «согласие снято» нет", (1, True, False),
          (len(replies), any("остановлен" in m for m in replies), any("согласие снято" in m for m in replies)))
    s.mark_said()
    s.train("--ход", "--на", at("12:05"))
    check("останови-как-стоп: без согласия поезд не едет, train.day — причина «стоп»", ([], True),
          (s.published_args(), "стоп" in (s.day().get("причина") or "").lower()))
    _, p3 = s.add_slice("hr.c")
    s.train("--ход", "--на", at("12:15"))
    check("останови-как-стоп: новая правка — новый поезд, как после «Стоп»", [["--поезд", p3]], s.published_args())


def case_admission_no_forward(root: Path) -> None:
    # Допуск (ход, замок 2, слово «перезапусти поезд» и ответ на него) не пересылает сообщения
    # владельца: forwardMessage из его чата он видит как своё сообщение (вложение 07.12). Поломка,
    # которую ловит: admit или restart_word зовут owner_word.telegram_confirms. Поломка, которая
    # оставит зелёной: пересылка другим методом Bot API — заглушка считает и copyMessage ниже.
    s = GuardStand(root, "допуск-без-пересылки")
    s.plan({"head": RELEASED, s.p2: RELEASED})
    stopped_day(s)
    said = restart(s, "13:50", "921")
    s.train("--ход", "--на", at("14:00"))
    check("без-пересылки: «Стоп», затем «перезапусти поезд» — ход едет, замок 2 открыт", ["открыт"], s.locks())
    check("без-пересылки: на слово владельцу «принято»", True, any("принято" in m for m in said))
    check("без-пересылки: ни forwardMessage, ни copyMessage за весь путь допуска", [],
          [m for m, _ in s.api.calls if m in ("forwardMessage", "copyMessage")])


def case_consent_old_record(root: Path) -> None:
    # Запись прежней формы с полем «до» в прошлом — согласие есть: срок не судится, поезд идёт.
    s = Stand(root, "давнее", consent=False)
    s.say(f"2026-10-15T10:00:00{TZ}", CONSENT_QUOTE, "601")
    s.consent(id_входящего="601", цитата=CONSENT_QUOTE, до=f"2026-11-14T10:00:00{TZ}")
    s.plan({"head": RELEASED, s.p2: RELEASED})
    code, out = consent_verdict(s)
    check("давнее: слово 15.10, «до» 14.11 прошло — суд: код 0, «согласие: есть»", (0, True),
          (code, "согласие: есть" in out))
    s.go()
    check("давнее: поезд едет на P2", [["--поезд", s.p2]], s.published_args())


def case_consent_word_without_record(root: Path) -> None:
    # Записи нет, а слово «согласен на поезд» в журнале входящих есть — согласие дано, пока после
    # последнего такого слова нет «останови поезд». Поломка, которую ловит: без записи — «нет
    # согласия» (запись пропала — поезд встал); судится первое слово, а не последнее.
    s = Stand(root, "слово-без-записи", consent=False)
    s.say(CONSENT_TS, CONSENT_QUOTE, "651")
    code, out = consent_verdict(s)
    check("слово-без-записи: слово есть, записи нет — код 0, «согласие: есть»", (0, True),
          (code, "согласие: есть" in out))
    s.say(f"2026-11-12T10:00:00{TZ}", "останови поезд", "652")
    code, out = consent_verdict(s)
    check("слово-без-записи: «останови поезд» после слова — код 1, «снято»", (1, True), (code, "снято" in out))
    s.say(f"2026-11-14T10:00:00{TZ}", CONSENT_QUOTE, "653")
    code, out = consent_verdict(s)
    check("слово-без-записи: новое слово после «останови поезд» — снова код 0", 0, code)
    s.say(at("13:00"), "останови поезд", "654")
    code, _ = consent_verdict(s)
    check("слово-без-записи: «останови поезд» позже момента суда (--на) не судится — код 0", 0, code)
    s.say(at("12:00"), "останови поезд", "655")
    s.say(at("12:30"), CONSENT_QUOTE, "656")
    code, _ = consent_verdict(s)
    check("слово-без-записи: слово согласия позже момента суда (--на) не судится — снято в 12:00, код 1", 1, code)


def case_consent_unknown_inbox_id(root: Path) -> None:
    s = Stand(root, "чужой-id", consent={"id_входящего": "999"})
    s.plan({"head": {"состояние": "выпущен", "тег": "v0.2.0"}, s.p2: {"состояние": "выпущен", "тег": "v0.2.0"}})
    code, out = consent_verdict(s)
    check("чужой-id: суд — код 1, «нет в журнале входящих»", (1, True), (code, "нет в журнале входящих" in out))
    s.go()
    check("чужой-id: допуск запись не судит — поезд едет на P2", [["--поезд", s.p2]], s.published_args())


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


def case_stop_holds_slice(root: Path) -> None:
    # «Стоп» без всякого оповещения годен: судится от прибытия прошлого поезда. Он отменяет выход на
    # этом срезе; новая правка — новый поезд («Стоп» старше прибытия его не держит).
    # Поломка, которую ловит: «Стоп» судится только после оповещения (его больше нет — «Стоп»
    # мёртв); после отказа «Стопом» тот же срез едет следующим заходом; «Стоп» держит навсегда.
    s = Stand(root, "стоп")
    s.plan({"head": RELEASED, s.p2: RELEASED})
    before = (s.logs / "release-train-consent.json").read_bytes()
    s.say(at("11:30"), "Стоп", "801")
    s.train("--ход", "--на", at("12:05"))
    check("стоп: поезд не идёт", [], s.published_args())
    check("стоп: train.day — причина «стоп»", True, "стоп" in (s.day().get("причина") or "").lower())
    check("стоп: запись согласия цела", before, (s.logs / "release-train-consent.json").read_bytes())
    code, _ = consent_verdict(s, "12:10")
    check("стоп: согласие после «Стоп» по-прежнему годно", 0, code)
    s.train("--ход", "--на", at("12:10"))
    check("стоп: тот же срез — следующий заход не едет", [], s.published_args())
    _, p3 = s.add_slice("hr.c")
    s.plan({"head": RELEASED, s.p2: RELEASED, p3: RELEASED})
    s.train("--ход", "--на", at("12:15"))
    check("стоп: новая правка — новый поезд на P3", [["--поезд", p3]], s.published_args())


def case_stop_before_notice(root: Path) -> None:
    # «Стоп» вчерашнего дня, поезда ещё не было — сегодняшний поезд идёт: иначе одно слово — стоп
    # навсегда (без прибытия «Стоп» судится от начала суток).
    s = Stand(root, "стоп-вчера")
    s.plan({"head": RELEASED, s.p2: RELEASED})
    s.say(at("15:00", "2026-11-17"), "Стоп", "802")
    s.train("--ход", "--на", at("12:05"))
    check("стоп-вчера: поезд идёт — на срезе P2", [["--поезд", s.p2]], s.published_args())


class QueueHolder:
    """Живой держатель замка очереди слияния — отдельный процесс queue_lock.py hold.

    Очередь занята, только пока замок держит живой процесс (queue_lock.busy): файл заявки без
    держателя поезд не держит. close() отпускает замок и ждёт выхода держателя."""

    def __init__(self, logs: Path):
        self.proc = subprocess.Popen([sys.executable, "-I", str(LIB / "queue_lock.py"), "hold", str(logs), "10"],
                                     stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        line = self.proc.stdout.readline().strip()
        if line != "взят":
            self.close()
            raise RuntimeError(f"держатель замка очереди не взял замок: «{line}»")

    def close(self) -> None:
        if self.proc.poll() is None:
            self.proc.stdin.close()
            try:
                self.proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait()
        self.proc.stdout.close()


def busy_queue(s: Stand) -> QueueHolder:
    """Очередь слияния занята — правка на последних стадиях: у замка живой держатель до конца случая."""
    holder = QueueHolder(s.logs)
    STUBS.append(holder)
    s.queue_holder = holder
    return holder


def free_queue(s: Stand) -> None:
    """Очередь опустела: держатель отпустил замок."""
    s.queue_holder.close()


def released_then_change(root: Path, name: str, wait_min: int | None = None) -> tuple[Stand, str]:
    """Выпуск 12:05 (прибытие ≈12:05), затем одна правка P3 и заявка в очереди слияния."""
    s = Stand(root, name)
    if wait_min is not None:
        conf = s.proj / "harness" / "config" / "release-train.yaml"
        conf.write_text(conf.read_text(encoding="utf-8") + f"ждёт_очередь_мин: {wait_min}\n", encoding="utf-8")
    s.plan({"head": RELEASED, s.p2: RELEASED})
    s.go()
    _, p3 = s.add_slice("hr.c")
    s.plan({"head": RELEASED3, s.p2: RELEASED, p3: RELEASED3})
    busy_queue(s)
    return s, p3


def case_fill_waits_queue(root: Path) -> None:
    # Слово владельца 04.12: новый поезд — от одной правки, дожидаясь коммитов на последних
    # стадиях (очередь слияния), но не дольше часа с прибытия прошлого.
    # Поломка, которую ловит: ехать при занятой очереди сразу; ждать её без предела; предел от
    # момента правки, а не от прибытия.
    s, p3 = released_then_change(root, "заполнение")
    check("заполнение: первый выпуск (стенд жив)", 1, len(s.published_args()))
    s.train("--ход", "--на", at("12:35"))
    check("заполнение: правка есть, очередь занята, 30 мин с прибытия — ждёт", 1, len(s.published_args()))
    s.train("--ход", "--на", at("13:06"))
    check("заполнение: 61 мин с прибытия — едет на P3", (2, p3), (len(s.published_args()), s.day().get("срез_пакета")))


def case_fill_refusal_not_arrival(root: Path) -> None:
    # 05.12 00:37→01:40: отказ чек-листа до ворот перезапускал час ожидания очереди, и починка
    # стояла час. Слово 04.12: прибытие — выпуск или ход, дошедший до ворот, не отказ до них.
    # Поломка, которую ловит: arrival() считает отказ до ворот (состояние None) прибытием.
    s, p3 = released_then_change(root, "заполнение-отказ")
    free_queue(s)
    refused = {"состояние": "чек-лист"}
    s.plan({"head": refused, s.p2: RELEASED, p3: refused})
    s.train("--ход", "--на", at("12:40"))
    check("заполнение-отказ: ход 12:40 отказан чек-листом до ворот", (None, "publish.sh: чек-лист"),
          (s.day().get("состояние"), s.day().get("причина")))
    _, p4 = s.add_slice("hr.d")
    s.plan({"head": RELEASED3, s.p2: RELEASED, p3: refused, p4: RELEASED3})
    busy_queue(s)
    s.train("--ход", "--на", at("13:06"))
    check("заполнение-отказ: 61 мин с выпуска, 26 с отказа, очередь занята — едет на починке P4",
          (3, p4), (len(s.published_args()), s.day().get("срез_пакета")))


def case_fill_empty_queue_goes(root: Path) -> None:
    # Правка есть, очередь пуста — ближайший заход едет, предела не ждёт.
    s, p3 = released_then_change(root, "заполнение-пусто")
    free_queue(s)
    s.train("--ход", "--на", at("12:10"))
    check("заполнение-пусто: очередь пуста — едет сразу на P3", [["--поезд", s.p2], ["--поезд", p3]],
          s.published_args())


def case_fill_nothing_to_carry(root: Path) -> None:
    # Нет правок после выпуска — ни хода, ни вести, ни строки, сколько бы ни прошло.
    s = Stand(root, "заполнение-пусто-правок")
    s.plan({"head": RELEASED, s.p2: RELEASED})
    s.go()
    mark, rows = len(s.messages()), len(s.rows("train.day"))
    for when in ("12:10", "13:30", "18:00"):
        s.train("--ход", "--на", at(when))
    check("заполнение-пусто-правок: ни зова, ни вести, ни строки хода", (1, mark, rows),
          (len(s.published_args()), len(s.messages()), len(s.rows("train.day"))))


def case_fill_wait_from_data(root: Path) -> None:
    # Предел — ключ release-train.yaml «ждёт_очередь_мин», не число в коде.
    s, _ = released_then_change(root, "заполнение-данные", wait_min=30)
    s.train("--ход", "--на", at("12:30"))
    check("заполнение-данные: предел 30, 25 мин с прибытия — ждёт", 1, len(s.published_args()))
    s.train("--ход", "--на", at("12:40"))
    check("заполнение-данные: предел 30, 35 мин с прибытия — едет", 2, len(s.published_args()))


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
    # Заходы — в пределе красное_держит_мин (60) от красного хода 12:05: дальше срез идёт сам.
    s.train("--ход", "--на", at("12:30"))
    check("вне-расписания: без слова владельца второго хода нет", 1, len(s.published_args()))
    restart(s, "12:32", "901")
    record = s.consent_record() or {}
    check("вне-расписания: запись согласия цела — id_входящего прежний", CONSENT_ID, record.get("id_входящего"))
    code, out = s.train("--ход", "--на", at("12:40"))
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
    # В пределе красное_держит_мин (60) от красного хода 12:05: дальше срез идёт сам.
    for when, over in (("12:30", None), ("12:35", {"id_входящего": "998", "цитата": RESTART_PHRASE})):
        if over:
            s.consent(вне_расписания=over)
        code, out = s.train("--ход", "--на", at(when))
        tag = f"вне-расписания {when}"
        check(f"{tag}: отказ правилом — код 0, трассировки нет", (0, False), (code, "Traceback" in out))
        check(f"{tag}: publish.sh второй раз не зван", 1, len(s.published_args()))


def case_guard_stand_alive(root: Path) -> None:
    # Стенд с настоящим замком 2 жив: заход открывается замком и выпускает срез захода.
    # Без этого «закрыт» в случаях перезапуска мог бы значить сломанную заглушку, а не правду замка.
    s = GuardStand(root, "замок-жив")
    s.plan({"head": RELEASED, s.p2: RELEASED})
    code, out = s.go()
    check("замок-жив: плановый ход — publish.sh зван раз, замок 2 открыт, кнопки не просил",
          (0, ["открыт"], [0]), (code, s.locks(), [c.get("кнопка") for c in s.publish_calls()]))
    check("замок-жив: train.day — выпуск (состояние 2) на срезе захода P2", (2, s.p2),
          (s.day().get("состояние"), s.day().get("срез_пакета")))


def case_restart_after_stop(root: Path) -> None:
    # К-н1, И-н1, Н-н2: «Стоп» отменил выход на P2, владелец сказал «перезапусти поезд». Ход cron
    # (без флага) едет на том же срезе (новой правки нет — без слова тот же срез не повторяется),
    # и НАСТОЯЩИЙ замок 2 его пускает: слово снимает более ранний «Стоп» у одного суда admit.
    # Новая правка сама дала бы новый поезд — здесь её нет нарочно.
    # Поломка, которую ловит: ход пускает, замок режет (две правды, ревью К-н1, — «закрыт»);
    # перезапуск зовёт только флаг; на слово владельцу нет ответа;
    # слово действует снова — второй ход 14:05. Поломка, которая оставит зелёной: слово снимает
    # «Стоп», сказанный и ПОСЛЕ него, — ловит case_stop_after_restart.
    s = GuardStand(root, "стоп-перезапуск")
    s.plan({"head": RELEASED, s.p2: RELEASED})
    stopped_day(s)
    check("перезапуск: после «Стоп» поезд не идёт (стенд жив)", [], s.published_args())
    s.train("--ход", "--на", at("13:00"))
    check("перезапуск: без слова тот же срез после «Стоп» не едет", [], s.published_args())
    p3 = s.p2
    said = restart(s, "13:50", "901")
    check("перезапуск: владельцу одно сообщение «принято, поезд пойдёт в ближайший ход»", True,
          len(said) == 1 and has(said[0], "принято", "ближайший ход"))
    mark = len(s.messages())
    code, out = s.train("--ход", "--на", at("14:00"))
    check("перезапуск: ход cron без флага — код 0, publish.sh зван один раз", (0, 1),
          (code, len(s.published_args())))
    check("перезапуск: НАСТОЯЩИЙ замок 2 открыт — ход и замок судят одинаково", ["открыт"], s.locks())
    check("перезапуск: выпущен срез захода P2 (HEAD на момент хода)", [p3],
          [st.get("срез_пакета") for st in s.steps() if st.get("состояние") == "выпущен"])
    check("перезапуск: train.day — выпуск, состояние 2, срез P2", (2, p3),
          (s.day().get("состояние"), s.day().get("срез_пакета")))
    said = s.messages()[mark:]
    check("перезапуск: владельцу — выпуск и состав, без номера среза; в журнале — перезапуск", (True, False, "перезапуск"),
          (any(has(m, "вышел.", "Закончено задач: ") for m in said), any(p3[:7] in m for m in said), s.day().get("ход")))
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
    # Прежде F8: без согласия на «перезапусти поезд» ни «принято», ни хода. Слово владельца
    # 03.12/04.12 — согласия поезд не ждёт: перезапуск без записи и с одной кнопкой едет.
    # Поломка, которую ловит: on_inbox или допуск снова требуют согласия на перезапуск.
    s = GuardStand(root, "перезапуск-кнопкой", consent=False)
    s.button(CONSENT_TS)
    s.plan({"head": RELEASED, s.p2: RELEASED})
    stopped_day(s)
    check("перезапуск-кнопкой: «Стоп» — поезд дня не идёт (стенд жив)", [], s.published_args())
    said = restart(s, "13:50", "904")
    check("перезапуск-кнопкой: без согласия — «принято, поезд пойдёт в ближайший ход»", True,
          len(said) == 1 and has(said[0], "принято", "ближайший ход"))
    s.train("--ход", "--на", at("14:00"))
    check("перезапуск-кнопкой: ход едет, замок 2 открыт", ["открыт"], s.locks())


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
    check("подлог: допуск согласия не судит — поезд едет", [["--поезд", s.p2]], s.published_args())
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
    check("подлог: допуск согласия не судит — поезд едет", [["--поезд", w.p2]], w.published_args())
    # «перезапусти поезд» судится, как «Стоп», по строке журнала из чата владельца: сверка с Telegram
    # пересылала бы его сообщение ему же.
    g = GuardStand(root, "подлог-перезапуска")
    g.plan({"head": RELEASED, g.p2: RELEASED})
    stopped_day(g)
    g.say(at("13:50"), RESTART_PHRASE, "1702", real=False)
    g.on_inbox("1702")
    g.train("--ход", "--на", at("14:00"))
    check("подлог: «перезапусти поезд», которого нет в Telegram, — ход едет, замок 2 открыт (Telegram не спрошен)",
          (["открыт"], []), (g.locks(), g.api.forwards()))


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


def case_restart_word_lines(root: Path) -> None:
    # Слово перезапуска — одна строка сообщения целиком: владелец 04.12 написал приказ с
    # продолжением на других строках, и поезд стоял. Вопрос, оговорка в той же строке и чужая
    # форма глагола по-прежнему не слово. Поломка, которую ловит: fullmatch по всему тексту
    # (приказ с продолжением не едет); search по строке (вопрос и оговорка едут).
    # Поломка, которая оставит зелёной: строка судится без strip — текст владельца с пробелом
    # в конце строки ловит и её.
    variants = (("владелец", "перезапусти поезд \nИ в следующий раз не спрашивай об этом \nВыполняй цель", 1),
                ("вопрос", "перезапусти поезд?", 0),
                ("оговорка", "перезапусти поезд, если зелёное", 0),
                ("чужая-форма", "а зачем перезапускать поезд", 0))
    for n, (tag, text, rides) in enumerate(variants):
        s = GuardStand(root, f"перезапуск-строка-{tag}")
        s.plan({"head": RELEASED, s.p2: RELEASED})
        stopped_day(s)
        restart(s, "13:50", str(931 + n), text)
        code, out = s.train("--ход", "--на", at("14:00"))
        check(f"перезапуск-строка {tag}: {text!r} — publish.sh зван {rides} раз",
              (0, False, rides), (code, "Traceback" in out, len(s.published_args())))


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
    s.mark_said()
    s.say(at("11:30"), "Стоп", "801")
    s.train("--ход", "--на", at("12:05"))
    said = s.said()
    check("стоп-слово: владельцу одно сообщение «поезд отменён по твоему слову»", True,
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


def case_switch_one_source(root: Path) -> None:
    # Н-н4: выключатель RELEASE_TRAIN_AT — один, ручки носителя (файл машины), как читает admit.
    # Окружение процесса и HARNESS_CONF его не двигают: ход и замок судят одинаково.
    # Поломка, которую ловит: Context читает ключ из HARNESS_CONF или окружения.
    for tag, carrier_at, file_at, goes in (("носитель-пуст", "", "12:00", False),
                                           ("носитель-задан", "12:00", "", True)):
        s = Stand(root, f"выключатель-{tag}", train_at=carrier_at)
        s.plan({"head": RELEASED, s.p2: RELEASED})
        s.harness.write_text(s.harness.read_text(encoding="utf-8")
                             .replace(f'RELEASE_TRAIN_AT="{carrier_at}"', f'RELEASE_TRAIN_AT="{file_at}"'),
                             encoding="utf-8")
        s.env.update(RELEASE_TRAIN_AT=file_at)
        s.go()
        check(f"выключатель {tag}: ключ носителя «{carrier_at}», окружения «{file_at}» — поезд "
              f"{'идёт' if goes else 'выключен'}", [["--поезд", s.p2]] if goes else [], s.published_args())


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
    # Гашение прочих красных («--settle») судит case_release_resolves_train_alerts: его строка — третья.
    raised = [c for c in settled_lines(log, len(names) + 1) if "--settle" not in c]
    calls = sorted(raised, key=lambda c: names.index(next(n for n in names if n in " ".join(c))))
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


SLOW_ALERT = """#!/usr/bin/env python3
import json, sys, time
time.sleep(150)
with open({log!r}, "a", encoding="utf-8") as fh:
    fh.write(json.dumps(sys.argv[1:], ensure_ascii=False) + "\\n")
"""


def case_red_card_not_awaited(root: Path) -> None:
    # 16.12: после отказа 21:31 ход поезда 40 мин стоял на дочернем alert-task.py — тот ждал замок
    # очереди ~99 тревог, а cron-заходы писали «ход поезда уже идёт». Тревога уходит отсоединённо:
    # ход кончается, не дожидаясь её. Поломка: subprocess.run (ход ≥150 с) — красная.
    s = Stand(root, "тревога-не-ждём")
    log = s.yard / "slow-alert.log"
    (s.proj / "scripts" / "alert-task.py").write_text(SLOW_ALERT.format(log=str(log)), encoding="utf-8")
    red = {"состояние": "красный выбор", "красные": "проба-икс"}
    s.plan({"head": red, s.p2: red})
    started = time.monotonic()
    s.go()
    took = time.monotonic() - started
    check("тревога не ждём: ход кончился раньше сна заглушки alert-task (150 с)", True, took < 140)
    check("тревога не ждём: заглушка alert-task ещё не дописала лог к концу хода", False, log.exists())


OPEN_ALERT = """#!/usr/bin/env python3
import json, sys
with open({log!r}, "a", encoding="utf-8") as fh:
    fh.write(json.dumps(sys.argv[1:], ensure_ascii=False) + "\\n")
"""


def case_release_resolves_train_alerts(root: Path) -> None:
    # 06.12: v0.18.1 вышел без красных, а карточка «переключатели» (red-306eea4f2f02) с 04.12
    # оставалась красной — поезд ключи заводил, но не гасил ни одного. Выпуск свежего среза
    # опровергает все тревоги поезда; чужие ключи не его. 22.12: проверку починили, следующий срез
    # назвал красной другую, а тревога первой ждала выпуска — красный срез гасит не названные им.
    # Поломка, которую ловит: снятие не зовётся, зовётся на чужую приставку, красный срез гасит
    # своё красное или прочие тревоги поезда; красное ядро без списка гасит все красные.
    for tag, plan, want in (
            ("выпуск", RELEASED, [["--settle", "release-train:", "--red"]]),
            # Карантин пускает выпуск, но проверку не чинит: её тревога не гаснет.
            ("выпуск-карантин", {**RELEASED, "в_карантине_имена": "старая красная, ещё одна"},
             [["--settle", "release-train:", "--red", *sorted(map(red_key, ("старая красная", "ещё одна")))]]),
            ("красный-карантин", {"состояние": "красный выбор", "красные": "переключатели",
                                  "в_карантине_имена": "старая красная"},
             [["--settle", "release-train:red-", "--red",
               *sorted(map(red_key, ("переключатели", "старая красная")))]]),
            # Тревога, поднятая этим же ходом, им же не гасится.
            ("выпуск-превышение", {**RELEASED, "печать": "замок 6г · типовая копия: превышение срока: 900 с"},
             [["--settle", "release-train:", "--red", "release-train:typical-overrun"]]),
            ("красный", {"состояние": "красный выбор", "красные": "переключатели"},
             [["--settle", "release-train:red-", "--red", red_key("переключатели")]]),
            ("ядро", {"состояние": "красное ядро", "ядро": "проба"}, [])):
        s = Stand(root, f"снятие-{tag}")
        log = s.yard / "open-alert.log"
        (s.proj / "scripts" / "alert-task.py").write_text(OPEN_ALERT.format(log=str(log)), encoding="utf-8")
        s.plan({"head": plan, s.p2: plan})
        s.go()
        # Ход с тревогой (красный срез, превышение) зовёт писателя дважды: тревога и гашение.
        raised = tag not in ("выпуск", "выпуск-карантин")
        calls = [c for c in settled_lines(log, len(want) + raised) if c[:1] == ["--settle"]]
        check(f"снятие-{tag}: гашение писателем — приставка и названные красными", want, calls)


def case_release_keeps_quarantined_alert(root: Path) -> None:
    # 23.12: «пайплайн-история» под карантином, выбор v0.23.19 её не взял, и поезд погасил её тревогу
    # через 20 с после выпуска. Писатель тревог — настоящий. Поломка, которую ловит: выпуск или
    # красный срез гасит карантинную, которой нет среди прогнанных; карантин назван проверкой, а
    # тревога — её шардом; нечитаемый карантин читается как «карантинных нет».
    sys.path.insert(0, str(HERE))
    import test_alert_task as alert_writer
    writer = alert_writer.Stand(root / "карантин-писатель", per_watcher="9", lock_wait="30")

    def ride(tag: str, plan: dict, entries: str | None, calls: int) -> set[str]:
        s = Stand(root, f"карантин-{tag}")
        log = s.yard / "alert-door.log"
        writer.write_door(s.proj / "scripts" / "alert-task.py", log)
        if entries is not None:
            (s.proj / "harness" / "config" / "gates-quarantine.yaml").write_text(entries, encoding="utf-8")
        s.plan({"head": plan, s.p2: plan})
        s.go()
        settled_lines(log, calls, cap=90)
        writer.run("--drain")
        return set(writer.open_keys())

    def red(*names: str) -> dict:
        return {"состояние": "красный выбор", "красные": ", ".join(names)}

    held = "карантин:\n" + "".join(f'  - гейт: "{gate}"\n    срок: "2099-01-01"\n' for gate in ("старая", "шардовая"))
    kept = {red_key("старая"), red_key("шардовая")}
    check("карантин стенд: три красные — три тревоги", kept | {red_key("починенная")},
          ride("красный", red("старая", "починенная", "шардовая 2/3"), None, 4))
    check("карантин: выпуск без карантинных в выборе — их тревоги открыты, починенная погашена", kept,
          ride("выпуск", RELEASED, held, 1))
    check("карантин: красный срез с другой красной карантинных не гасит", kept | {red_key("третья")},
          ride("другая", red("третья"), held, 2))
    check("карантин: файл оборван — не гаснет ничего", kept | {red_key("третья")},
          ride("обрыв", RELEASED, "карантин: [\n", 0))
    check("карантин: файл пуст — не гаснет ничего", kept | {red_key("третья")}, ride("пусто", RELEASED, "", 0))
    check("карантин: записей нет — выпуск гасит всё", set(), ride("снят", RELEASED, "карантин: []\n", 1))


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
        s.consent(id_входящего=mid, цитата=quote)
        s.plan({"head": {"состояние": "выпущен", "тег": "v0.2.0"}, s.p2: {"состояние": "выпущен", "тег": "v0.2.0"}})
        code, out = consent_verdict(s)
        check(f"судья {tag}: «{text}» (чат {chat}) + цитата «{quote}» — не согласие, код 1", 1, code)
        s.go()
        check(f"судья {tag}: допуск согласия не судит — поезд едет на P2", [["--поезд", s.p2]],
              s.published_args())
    for n, text in enumerate((CONSENT_QUOTE, "Согласен на поезд.")):
        s = Stand(root, f"судья-годно-{n}", consent=False)
        s.say(CONSENT_TS, text, "781")
        s.consent(id_входящего="781", цитата=text)
        code, out = consent_verdict(s)
        check(f"судья: «{text}», цитата — весь текст — согласие есть, код 0", 0, code)


NOT_GRANTS = ("согласен на поезд?", "согласен ли ты на поезд?", "согласен, но не на поезд",
              "Согласен, что поезд пока рано пускать", "не согласен на поезд", "я думаю, согласен на поезд",
              "согласен с тобой, поезд пусть стоит", "согласен на поезд? подумаю",
              "согласен на поезд выпусков на 30 дней")
GRANTS = (CONSENT_QUOTE, "Согласен на поезд.")


def case_grant_word(root: Path) -> None:
    # F2/И-2: разбор слова в on_inbox — фраза согласия целиком; вопрос, оговорка и отрицание где
    # угодно — не согласие. Владелец узнаёт правду: поезд согласия не ждёт.
    # Поломка, которая оставит зелёной: ответ шлётся и на не-согласие («не про поезд») — ловит
    # проверка «ответа нет»; срок в записи — ловит «до» записи.
    s = Stand(root, "слово-согласия", consent=False)
    path = s.logs / "release-train-consent.json"
    for n, text in enumerate(NOT_GRANTS):
        mid = str(1100 + n)
        s.say(at("09:00"), text, mid)
        s.on_inbox(mid)
        check(f"слово: «{text}» — не согласие, записи нет", False, path.exists())
        path.unlink(missing_ok=True)
    check("слово: на не-согласие владельцу ответа нет", [], s.messages())
    for n, text in enumerate(GRANTS):
        mid, before = str(1200 + n), len(s.messages())
        s.say(at("09:00"), text, mid)
        s.on_inbox(mid)
        record = s.consent_record() or {}
        check(f"слово: «{text}» — согласие записано, id {mid}", mid, record.get("id_входящего"))
        check(f"слово: «{text}» — цитата равна всему тексту", text.strip(), record.get("цитата"))
        check(f"слово: «{text}» — в записи нет срока «до»", False, "до" in record)
        if n == 0:
            code, _ = consent_verdict(s)
            check("слово: запись on_inbox судья принимает — код 0", 0, code)
        said = s.messages()[before:]
        check(f"слово: «{text}» — владельцу одно сообщение: поезд согласия не ждёт", True,
              len(said) == 1 and has(said[0], "согласия не ждёт", "останови поезд") and "записано" not in said[0])
        path.unlink(missing_ok=True)
    s.consent()
    before = len(s.messages())
    s.say(at("10:00"), "останови поезд", "1300")
    s.on_inbox("1300")
    check("слово: «останови поезд» — запись снята", False, path.exists())
    said = s.messages()[before:]
    check("слово: «останови поезд» — владельцу одно сообщение «поезд остановлен»", True,
          len(said) == 1 and "поезд остановлен" in said[0])


def case_button_consent(root: Path) -> None:
    # F8 (решение управляющего 20.11): кнопка «Да» вида «поезд» согласием на срок НЕ служит —
    # нажатие задним числом в Telegram не сверить, а журнал кнопок агент дописывает так же, как
    # журнал входящих. Прежние отказы кнопки (31 сутки, чужой from_id, без просьбы, «Нет» после
    # «Да», «останови поезд») остаются: ни один из них не должен открыть поезд. Поломка, которую
    # ловит: суд кнопки «Да» на поезд остался (прежний _judge_button). Поломка, которая оставит
    # зелёной: кнопка годна при записи согласия рядом — здесь записи нет вовсе.
    yes = CONSENT_TS
    s = Stand(root, "кнопка", consent=False)
    s.plan({"head": {"состояние": "выпущен", "тег": "v0.2.0"}, s.p2: {"состояние": "выпущен", "тег": "v0.2.0"}})
    s.button(yes)
    code, out = consent_verdict(s)
    check("кнопка: «Да» владельца на «поезд» — не согласие: код 1, «нет согласия»", (1, True),
          (code, "нет согласия" in out))
    check("кнопка: в выводе нет «согласие: есть»", False, "согласие: есть" in out)
    s.go()
    check("кнопка: допуск ни кнопки, ни согласия не судит — поезд едет", 1, len(s.published_args()))
    code, _ = s.train("--согласие", "--на", at("12:05", "2026-12-11"))
    check("кнопка: через 31 сутки после «Да» — нет согласия, код 1", 1, code)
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
        alerts = s.alerts(1)
        keys = [a[a.index("--key") + 1] for a in alerts if "--key" in a]
        check(f"отказ {tag}: одна карточка уровня «починка», ключ release-train:… по КЛЮЧ_ТРЕВОГИ", True,
              len(alerts) == 1 and "починка" in " ".join(alerts[0]) and len(keys) == 1
              and keys[0].startswith("release-train:") and bool(patterns.КЛЮЧ_ТРЕВОГИ.fullmatch(keys[0])))
        if tag == "без-строки":
            check("отказ без-строки: в сообщении — причина из вывода publish.sh", True,
                  bool(msgs) and "замок 2" in msgs[0])


def case_refusal_line_is_reason(root: Path) -> None:
    # 15.12: после «ОТКАЗ: очередь слияния занята…» publish.sh допечатал строку замка 6г, судьи
    # которого шёл рядом, и весть назвала причиной 6г («новых красных нет»). Поломка, которую
    # ловит: причина снова берётся последней строкой вывода, а не строкой «ОТКАЗ: …».
    refusal = "ОТКАЗ: очередь слияния занята дольше 1800 с — публикация не начата"
    tail = ("ворота поезда · конец 2026-12-15T01:23:02+05:00\n"
            "замок 6г · типовая копия: update.py --поставить встал, новых красных нет")
    plan = {"без_строки": 1, "вывод": f"очередь слияния занята, жду до 1800 с\n{refusal}\n{tail}"}
    s = Stand(root, "отказ-не-последней-строкой")
    s.plan({"head": plan, s.p2: plan})
    s.go()
    msgs = s.said()
    check("отказ строкой ОТКАЗ: весть называет её, а не замок 6г", (1, True, False),
          (len(msgs), bool(msgs) and refusal in msgs[0], bool(msgs) and "замок 6г" in msgs[0]))
    # Слова «стоп владельца» и «уже идёт» печатают и пробы ворот. Поломка, которую ловит: они ищутся
    # во всём выводе — настоящий отказ уходит «отменён по твоему слову» без карточки или молча.
    for tag, noise in (("стоп", "ок    «Стоп» закрывает замок: стоп владельца"),
                       ("занят", "ок    второй ход: поезд уже идёт")):
        s = Stand(root, f"отказ-чужие-слова-{tag}")
        plan = {"без_строки": 1, "вывод": f"{noise}\n{refusal}"}
        s.plan({"head": plan, s.p2: plan})
        s.go()
        msgs = s.said()
        check(f"отказ с чужими словами «{tag}» в выводе: весть об отказе и карточка", (1, True, 1),
              (len(msgs), bool(msgs) and refusal in msgs[0], len(s.alerts(1))))


def case_no_consent_said_once(root: Path) -> None:
    # Прежде И-5: «не пойдёт: нет согласия» при переходе. Слово владельца 03.12/04.12 — согласия
    # поезд не ждёт: без него ни дня «не пойдёт» («останови поезд» судит case_withdraw_word_stops).
    # Поломка, которую ловит: отказ «нет согласия» вернулся в допуск (весть «не пойдёт»).
    s = Stand(root, "нет-согласия-раз", consent=False)
    s.plan({"head": {"состояние": "выпущен", "тег": "v0.2.0"}, s.p2: {"состояние": "выпущен", "тег": "v0.2.0"}})
    said = []
    for day in ("2026-11-18", "2026-11-19", "2026-11-20"):
        s.go(day)
        said += [m for m in s.said() if "не пойдёт" in m]
    check("нет-согласия: за три дня «не пойдёт» не сказано, поезд выпустил P2", (0, [["--поезд", s.p2]]),
          (len(said), s.published_args()))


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
                          env=s.env, capture_output=True, text=True, timeout=RUN_CAP_SEC)
    out = proc.stdout + proc.stderr
    check("на-в-бою: --ход --на из командной строки — отказ, код ≠ 0", True, proc.returncode != 0)
    check("на-в-бою: отказ правилом, называет «--на», без трассировки", (True, False),
          ("--на" in out, "Traceback" in out))
    check("на-в-бою: ни publish.sh, ни train.day, ни train.notice", ([], [], []),
          (s.published_args(), s.rows("train.day"), s.rows("train.notice")))
    dry = subprocess.run([sys.executable, str(TRAIN), "--сухо", "--на", at("12:05")], cwd=str(s.yard),
                         env=s.env, capture_output=True, text=True, timeout=RUN_CAP_SEC)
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
        calls = settled_lines(log, 1)
        check(f"карточка-отказ {tag}: alert-task отвечает 1 — зов ровно один, ключ {key}", [key],
              [c[c.index("--key") + 1] for c in calls if "--key" in c])


# ── повтор после красных без слова (слова владельца 03.12, 04.12): новый срез едет сам ──────
RED = {"состояние": "красный выбор", "красные": "проба-икс"}


def red_day(root: Path, name: str) -> Stand:
    """Ход 12:05 красный на срезе P2 — поезд не поехал (отказ красными)."""
    s = Stand(root, name)
    s.plan({"head": RED, s.p2: RED})
    s.go()
    return s


def case_retry_after_fixed_red(root: Path) -> None:
    # Красная починена новым срезом: ближайший заход cron везёт свежий HEAD без слова владельца.
    # Поломка, которую ловит: второй ход только по слову «перезапусти поезд» (прежний гейт);
    # повтор везёт прежний срез P2, а не свежий P3.
    s = red_day(root, "повтор-починено")
    check("повтор-починено: плановый ход красный — один зов (стенд жив)", 1, len(s.published_args()))
    _, p3 = s.add_slice("hr.fix")
    s.plan({"head": RELEASED, s.p2: RED, p3: RELEASED})
    code, out = s.train("--ход", "--на", at("12:10"))
    check("повтор-починено: заход без слова владельца — второй зов publish.sh", (0, 2),
          (code, len(s.published_args())))
    check("повтор-починено: train.day — выпуск свежего среза P3", (2, p3),
          (s.day().get("состояние"), s.day().get("срез_пакета")))
    s.train("--ход", "--на", at("12:15"))
    check("повтор-починено: после выпуска третьего хода нет", 2, len(s.published_args()))


def case_retry_same_slice_no_loop(root: Path) -> None:
    # Без круга: тот же срез — ни зова, ни сообщения; новый срез с той же красной — один ход,
    # потом снова тишина до следующего среза. Поломка, которую ловит: повтор каждые 5 минут.
    s = red_day(root, "повтор-круг")
    mark = len(s.messages())
    s.train("--ход", "--на", at("12:10"))
    s.train("--ход", "--на", at("12:15"))
    check("повтор-круг: тот же срез — повтора нет, владельцу ничего", (1, 0),
          (len(s.published_args()), len(s.messages()) - mark))
    _, p3 = s.add_slice("hr.not-fix")
    s.plan({"head": RED, s.p2: RED, p3: RED})
    s.train("--ход", "--на", at("12:20"))
    check("повтор-круг: новый срез — один повтор", 2, len(s.published_args()))
    s.train("--ход", "--на", at("12:25"))
    s.train("--ход", "--на", at("12:30"))
    check("повтор-круг: тот же новый срез и та же красная — больше не едет", 2, len(s.published_args()))


STUB_SELECT = """import json, pathlib, sys
log = pathlib.Path({log!r})
with open(log / "select-calls.jsonl", "a", encoding="utf-8") as fh:
    fh.write(json.dumps(sys.argv[1:], ensure_ascii=False) + "\\n")
answer = json.loads((log / "stub-select.json").read_text(encoding="utf-8"))
print(answer["выбор"])
print(answer.get("ошибки", ""), end="", file=sys.stderr)
sys.exit(answer["код"])
"""


def stub_select(s: Stand, names: str, code: int = 0, stderr: str = "") -> None:
    """select-checks.py проекта стенда: печатает names (как `--имена`), stderr — в поток ошибок,
    выходит кодом code."""
    (s.proj / "scripts" / "select-checks.py").write_text(STUB_SELECT.format(log=str(s.logs)), encoding="utf-8")
    s.write_json("stub-select.json", {"выбор": names, "код": code, "ошибки": stderr})


def select_calls(s: Stand) -> list[list[str]]:
    path = s.logs / "select-calls.jsonl"
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()] if path.exists() else []


def case_retry_untouched_reds_held(root: Path) -> None:
    # 17.12 20:55, 22:25, 23:15: красная «население кода», и каждый новый срез master (правки мимо
    # неё) гнал повтор 20–30 мин до того же «прошлого зелёного среза нет». Срез «тот же», если сдвиг
    # прошлый..новый не задел ни одной красной прошлого хода (выбор select-checks.py).
    # Поломка, которую ловит: повтор при любой смене среза; суд без диапазона прошлого хода;
    # пропуск, когда сдвиг задел красную; пропуск, когда выбор не ответил.
    s = red_day(root, "повтор-не-задет")
    stub_select(s, "другая-проба|ещё-одна")
    s3, p3 = s.add_slice("hr.unrelated")
    s.plan({"head": RED, s.p2: RED, p3: RED})
    s.train("--ход", "--на", at("12:10"))
    check("повтор-не-задет: сдвиг мимо красной — пропуск, зов один",
          (1, "пропуск: сдвиг не задел красные"),
          (len(s.published_args()), (s.rows("train.skip") or [{"data": {}}])[-1]["data"].get("причина")))
    check("повтор-не-задет: выбор судит диапазон прошлый..новый срез проекта",
          True, any(f"{s.s2}..{s3}" in call for call in select_calls(s)))
    stub_select(s, "другая-проба|проба-икс")
    _, p4 = s.add_slice("hr.fix")
    s.plan({"head": RELEASED, s.p2: RED, p3: RED, p4: RELEASED})
    s.train("--ход", "--на", at("12:15"))
    check("повтор-не-задет: сдвиг задел красную — едет на P4", (2, 2, p4),
          (len(s.published_args()), s.day().get("состояние"), s.day().get("срез_пакета")))
    m = red_day(root, "повтор-выбор-молчит")
    stub_select(m, "", code=2)
    _, q3 = m.add_slice("hr.any")
    m.plan({"head": RED, m.p2: RED, q3: RED})
    m.train("--ход", "--на", at("12:10"))
    check("повтор-выбор-молчит: выбор отказал — идёт, как раньше", 2, len(m.published_args()))


def case_retry_unrelated_refusal_not_held(root: Path) -> None:
    # 06–07.12: отказ, не зависящий от среза (замок «Что нового», чек-лист), лёг в train.day с парой
    # среза, и каждый заход 20 ч писал «пропуск: срез не изменился». Тот же срез держит только отказ
    # красными ворот этого среза. Поломка, которую ловит: пропуск по срезу после любого отказа;
    # пропуск, не различающий и красные ворот (повтор каждые 5 минут).
    s = Stand(root, "отказ-не-от-среза")
    s.plan({"head": {"состояние": "чек-лист"}, s.p2: {"состояние": "чек-лист"}})
    s.go()
    s.plan({"head": RELEASED, s.p2: RELEASED})
    s.train("--ход", "--на", at("12:10"))
    check("отказ-не-от-среза: чек-лист отказал — тот же срез заходит снова и выпускает",
          ([["--поезд", s.p2]] * 2, [], 2),
          (s.published_args(), s.rows("train.skip"), s.day().get("состояние")))
    r = red_day(root, "отказ-красными")
    r.train("--ход", "--на", at("12:10"))
    check("отказ-красными: тот же срез — пропуск, зов один", (1, "пропуск: срез не изменился"),
          (len(r.published_args()), (r.rows("train.skip") or [{"data": {}}])[-1]["data"].get("причина")))


def case_retry_typical_reds_held(root: Path) -> None:
    # 10.12 09:00–09:38: отказ чек-листа «замок 6г» (красные прошлого стенда ещё красны на этой
    # сборке) — вердикт сборки, а не машины; тот же срез заходил каждые 5 минут, 8 отказов по 3,5 мин
    # чек-листа. publish.sh при отказе чек-листа пары среза не пишет — её несёт ход поезда.
    # Поломка, которую ловит: 6г не держит срез; держит любой отказ чек-листа (06–07.12, 20 ч).
    typical = {"состояние": "чек-лист", "красные": "замок 6г", "срез_проекта": "", "срез_пакета": ""}
    s = Stand(root, "отказ-6г")
    s.plan({"head": typical, s.p2: typical})
    s.go()
    check("отказ-6г: запись хода несёт пару среза, хотя publish.sh её не дал", (s.s2, s.p2),
          (s.day().get("срез_проекта"), s.day().get("срез_пакета")))
    s.train("--ход", "--на", at("12:10"))
    check("отказ-6г: тот же срез — пропуск, зов один", (1, "пропуск: срез не изменился"),
          (len(s.published_args()), (s.rows("train.skip") or [{"data": {}}])[-1]["data"].get("причина")))
    _, p3 = s.add_slice("hr.fix")
    s.plan({"head": RELEASED, s.p2: typical, p3: RELEASED})
    s.train("--ход", "--на", at("12:15"))
    check("отказ-6г: новый срез пакета — едет сразу", 2, len(s.published_args()))
    mixed = {**typical, "красные": "замок 6в, замок 6г"}
    m = Stand(root, "отказ-6г-и-6в")
    m.plan({"head": mixed, m.p2: mixed})
    m.go()
    m.plan({"head": RELEASED, m.p2: RELEASED})
    m.train("--ход", "--на", at("12:10"))
    check("отказ-6г-и-6в: среди находок не только 6г — тот же срез заходит снова", 2, len(m.published_args()))


def case_retry_traces_held(root: Path) -> None:
    # 20.12 06:25–07:11: отказ чек-листа «замок 6» (след установки в сборке) — вердикт сборки
    # среза; тот же срез пакета заходил пять раз по 2–10 мин чек-листа и заметок модели, пока
    # починка не легла в пакет новым срезом. Поломка, которую ловит: замок 6 не держит срез.
    traces = {"состояние": "чек-лист", "красные": "замок 6", "срез_проекта": "", "срез_пакета": ""}
    s = Stand(root, "отказ-следы")
    s.plan({"head": traces, s.p2: traces})
    s.go()
    s.train("--ход", "--на", at("12:10"))
    check("отказ-следы: тот же срез — пропуск, зов один", (1, "пропуск: срез не изменился"),
          (len(s.published_args()), (s.rows("train.skip") or [{"data": {}}])[-1]["data"].get("причина")))
    _, p3 = s.add_slice("hr.fix")
    s.plan({"head": RELEASED, s.p2: traces, p3: RELEASED})
    s.train("--ход", "--на", at("12:15"))
    check("отказ-следы: срез с починкой следа — едет сразу на нём", [["--поезд", s.p2], ["--поезд", p3]],
          [a[:2] for a in s.published_args()])


def case_retry_project_moved_same_cut(root: Path) -> None:
    # Живьём 05.12: после красного выбора master проекта двигали коммиты мимо пакета (передача,
    # карта), а срез пакета стоял. publish.sh берёт срез проекта из журнала по срезу пакета —
    # ворота шли на том же срезе каждые 30 мин по ~28 мин, и очередь слияния возвращала пачки.
    # Поломка, которую ловит: тот же срез судится по master, а не по срезу, который повезёт publish.sh.
    s = red_day(root, "повтор-тот-же-срез")
    commit(s.proj, "Передача: смена")
    s.train("--ход", "--на", at("12:10"))
    s.train("--ход", "--на", at("12:15"))
    check("повтор-тот-же-срез: master сдвинут мимо пакета — зова publish.sh нет", 1, len(s.published_args()))
    skips = [r["data"] for r in s.rows("train.skip")]
    check("повтор-тот-же-срез: пропуск записан — причина и срез отказа",
          ("пропуск: срез не изменился", s.s2, s.p2),
          (skips[-1].get("причина"), skips[-1].get("срез_проекта"), skips[-1].get("срез_пакета")) if skips else None)
    _, p3 = s.add_slice("hr.fix")
    s.plan({"head": RELEASED, s.p2: RED, p3: RELEASED})
    s.train("--ход", "--на", at("12:20"))
    check("повтор-тот-же-срез: новый срез пакета — повтор сразу", [["--поезд", s.p2], ["--поезд", p3]],
          s.published_args())


def train_cut(s: Stand) -> str:
    """Срез, который выберет publish.sh: `train_journal.py cut` — тот же зов, что в train_cut_slice."""
    proc = subprocess.run([sys.executable, "-I", str(LIB / "train_journal.py"), "cut",
                           str(s.logs / "release-train.jsonl"), str(s.proj), str(s.pkg)],
                          env=s.env, capture_output=True, text=True, timeout=RUN_CAP_SEC)
    return proc.stdout.strip()


def case_retry_project_fix_unsticks_cut(root: Path) -> None:
    # Живьём 19.12 13:07–14:01: красная «пайплайн-история» на паре (1661cdef9, d23cd8139), починка —
    # коммит ТОЛЬКО проекта (dev-map.yaml), пакет стоит. Пара по срезу пакета залипла на старом
    # срезе проекта, и каждый заход писал «срез не изменился» — красное, чинимое правкой проекта,
    # не уходило никогда. Поломка, которую ловит: срез проекта липнет после красного отказа, когда
    # сдвиг мимо пакета задел красную; срез отпущен, когда сдвиг красных не задел.
    s = red_day(root, "починка-проектом")
    stub_select(s, "проба-икс|другая-проба")
    fix = commit(s.proj, "Карта: починка входа красной")
    s.plan({"head": RELEASED, s.p2: RELEASED})
    check("починка-проектом: publish.sh выберет срез проекта master", f"{fix}|{s.p2}", train_cut(s))
    s.train("--ход", "--на", at("12:10"))
    check("починка-проектом: заход без «срез не изменился» — второй зов publish.sh", ([], 2),
          ([r["data"].get("причина") for r in s.rows("train.skip")], len(s.published_args())))
    check("починка-проектом: срез хода — master проекта", fix,
          ([r["data"] for r in s.rows("train.cut")] or [{}])[-1].get("срез_проекта"))
    u = red_day(root, "сдвиг-мимо-красных")
    stub_select(u, "другая-проба")
    commit(u.proj, "Передача: смена")
    check("сдвиг-мимо-красных: срез проекта остаётся прежним", f"{u.s2}|{u.p2}", train_cut(u))
    u.train("--ход", "--на", at("12:10"))
    check("сдвиг-мимо-красных: пропуск «срез не изменился», зов один", (1, "пропуск: срез не изменился"),
          (len(u.published_args()), (u.rows("train.skip") or [{"data": {}}])[-1]["data"].get("причина")))


UNEXPANDED = "читатели: dev-map.yaml — 40 проверок, судит полный прогон\n"


def case_retry_unexpanded_touches_reds(root: Path) -> None:
    # Живьём 19.12 14:46: красная «пайплайн-история» починена коммитом dev-map.yaml, а у него
    # читателей больше потолка — select-checks его не раскрывает (stderr «читатели: … судит полный
    # прогон»), и в выборе красной нет. reds_untouched и red_fixed читали «не раскрыт» как «не задет»:
    # «пропуск: сдвиг не задел красные», красное залипало. Поломка, которую ловит: нераскрытый файл
    # сдвига не задевает красные; любая строка stderr задевает (пропуск по раскрытому сдвигу пропал).
    s = red_day(root, "нераскрыт-проект")
    stub_select(s, "другая-проба", stderr=UNEXPANDED)
    fix = commit(s.proj, "Карта: починка входа красной")
    s.plan({"head": RELEASED, s.p2: RELEASED})
    check("нераскрыт-проект: publish.sh выберет срез проекта master", f"{fix}|{s.p2}", train_cut(s))
    s.train("--ход", "--на", at("12:10"))
    check("нераскрыт-проект: заход без пропуска — второй зов publish.sh", ([], 2),
          ([r["data"].get("причина") for r in s.rows("train.skip")], len(s.published_args())))
    p = red_day(root, "нераскрыт-пакет")
    stub_select(p, "другая-проба", stderr=UNEXPANDED)
    _, p3 = p.add_slice("hr.unrelated")
    p.plan({"head": RELEASED, p.p2: RED, p3: RELEASED})
    p.train("--ход", "--на", at("12:10"))
    check("нераскрыт-пакет: новый срез с нераскрытым файлом — не пропуск, едет на P3", ([], 2, p3),
          ([r["data"].get("причина") for r in p.rows("train.skip")], len(p.published_args()),
           p.day().get("срез_пакета")))
    k = red_day(root, "раскрыт-мимо")
    stub_select(k, "другая-проба", stderr="select-checks: предупреждение\n")
    _, k3 = k.add_slice("hr.unrelated")
    k.plan({"head": RED, k.p2: RED, k3: RED})
    k.train("--ход", "--на", at("12:10"))
    check("раскрыт-мимо: раскрытый сдвиг мимо красной — пропуск остаётся", (1, "пропуск: сдвиг не задел красные"),
          (len(k.published_args()), (k.rows("train.skip") or [{"data": {}}])[-1]["data"].get("причина")))

def quarantine(s: Stand, *entries: tuple[str, str], note: str = "проба", package: bool = True) -> str:
    """Карантин из пар (гейт, срок) прямым коммитом: в проект и, как 23.12, в пакет."""
    path = "harness/config/gates-quarantine.yaml"
    text = "карантин:\n" + "".join(
        f'  - гейт: "{gate}"\n    срок: "{due}"\n    причина: "{note}"\n' for gate, due in entries)
    if package:
        put(s.pkg, text, "Карантин ворот", path)
    return put(s.proj, text, "Карантин ворот", path)


def case_retry_quarantined_red_releases_cut(root: Path) -> None:
    # Живьём 23.12 09:20: обе красные хода внесены в карантин прямым коммитом в проект (0a4a64d10) и в
    # пакет (8d15d365) без метки очереди, а срез остался на метке: «пропуск: сдвиг не задел красные».
    # Поломка, которую ловит: новая запись не отпускает срез; отпускает чужая, частичная или прежняя
    # запись; продление — не новая; карантин, которого в пакете нет, едет или держит срез молча.
    def red(name: str, reds: dict = RED, before: tuple = ()) -> tuple[Stand, str]:
        s, _ = cars_stand(root, name, 0)
        if before:
            quarantine(s, before)
        proj, pkg = add_cars(s, 1, 1)[0]
        s.plan({pkg: reds})
        s.go()
        stub_select(s, "другая-проба")
        return s, proj

    s, _ = red("карантин-красной")
    fix = quarantine(s, ("проба-икс", "2026-12-26"))
    pkg = git(s.pkg, "rev-parse", "HEAD")
    s.plan({pkg: RELEASED})
    check("карантин-красной: ход едет на карантине из проекта и пакета", ((fix, pkg), [], 2),
          (retry_pair(s), skips(s), s.day().get("состояние")))
    n, old = red("карантин-без-пакета")
    fix = quarantine(n, ("проба-икс", "2026-12-26"), package=False)
    _, out = n.train("--ход", "--на", at("12:10"))
    skip = (skips(n) or [{}])[-1]
    name = "harness/config/gates-quarantine.yaml"
    check("карантин-без-пакета: поезд не едет, срез прежний", (1, "пропуск: срез не изменился", old),
          (len(n.published_args()), skip.get("причина"), skip.get("срез_проекта")))
    check("карантин-без-пакета: названо, что ждёт и чего нет в пакете — в журнале и в выводе",
          (f"master {fix[:9]} задел красную, но пакет с ним расходится", [name], True),
          (skip.get("починка_ждёт"), skip.get("пакет_расходится"), name in out))
    f, old = red("карантин-чужой")
    quarantine(f, ("чужая-проба", "2026-12-26"))
    check("карантин-чужой: срез проекта прежний", old, retry_pair(f)[0])
    h, old = red("карантин-одной-из-двух", {**RED, "красные": "проба-икс, проба-игрек"})
    quarantine(h, ("проба-икс", "2026-12-26"))
    check("карантин-одной-из-двух: срез проекта прежний", old, retry_pair(h)[0])
    b, old = red("карантин-прежний", before=("проба-икс", "2026-12-20"))
    quarantine(b, ("проба-икс", "2026-12-20"), note="правка причины")
    b.plan({git(b.pkg, "rev-parse", "HEAD"): RED})
    check("карантин-прежний: запись была до красной — срез проекта прежний", old, retry_pair(b)[0])
    fix = quarantine(b, ("проба-икс", "2026-12-26"))
    check("карантин-продлён: новый срок отпускает срез", fix, retry_pair(b, "12:15")[0])


def case_covered_unexpanded_not_counted(root: Path) -> None:
    # Красная 07.12: правку dev-map.yaml выбор не раскрыл (читателей 0 или сверх потолка — «судит
    # полный прогон»), а зачёт зелёных covered() судил через affected() и нераскрытого не видел:
    # строка постоянного прогона писала «покрыто», мост брал её итог, красная «пайплайн-история»
    # уезжала в master. Поломка, которую ловит: нераскрытый файл сдвига не снимает зачёт.
    sys.path.insert(0, str(LIB))
    import train_journal  # noqa: E402
    now = {"зелёные": ["другая-проба"], "красные": []}
    got = {}
    for name, stderr in (("нераскрыт", UNEXPANDED), ("раскрыт", "select-checks: предупреждение\n")):
        proj, logs = root / name, root / f"{name}-logs"
        (proj / "scripts").mkdir(parents=True)
        logs.mkdir()
        (proj / "scripts" / "select-checks.py").write_text(STUB_SELECT.format(log=str(logs)), encoding="utf-8")
        (logs / "stub-select.json").write_text(json.dumps({"выбор": "другая-проба", "код": 0, "ошибки": stderr},
                                                          ensure_ascii=False), encoding="utf-8")
        got[name] = train_journal.covered([], proj, "a" * 40, "b" * 40, now)
    check("зачёт-нераскрыт: нераскрытый файл сдвига — зачёт снят; раскрытый — зачёт есть",
          {"нераскрыт": (["другая-проба"], False), "раскрыт": (["другая-проба"], True)}, got)


def case_retry_red_hold_expires(root: Path) -> None:
    # Живьём 19.12 13:23–16:22: красный срез держали «сдвиг не задел красные» (выбор не связал
    # починку dev-map.yaml с красной) три часа, ручной ход тоже. Удержание красного — не дольше
    # «красное_держит_мин» (release-train.yaml) от конца прошлого хода; дальше ворота сами
    # перегоняют красные. Поломка, которую ловит: удержание бессрочно; предел — число в коде, не
    # ключ данных; предел снимает и молодое удержание; «срез не изменился» держит бессрочно.
    young = red_day(root, "красное-молодо")
    stub_select(young, "другая-проба")
    _, y3 = young.add_slice("hr.unrelated")
    young.plan({"head": RED, young.p2: RED, y3: RED})
    young.train("--ход", "--на", at("12:50"))
    check("красное-молодо: 45 мин с красного хода, сдвиг мимо — пропуск, зов один",
          (1, "пропуск: сдвиг не задел красные"),
          (len(young.published_args()), (young.rows("train.skip") or [{"data": {}}])[-1]["data"].get("причина")))
    old = red_day(root, "красное-старо")
    stub_select(old, "другая-проба")
    _, o3 = old.add_slice("hr.unrelated")
    old.plan({"head": RELEASED, old.p2: RED, o3: RELEASED})
    old.train("--ход", "--на", at("13:10"))
    check("красное-старо: 65 мин с красного хода, сдвиг мимо — едет на P3", ([], 2, o3),
          ([r["data"].get("причина") for r in old.rows("train.skip")], len(old.published_args()),
           old.day().get("срез_пакета")))
    same = red_day(root, "красное-тот-же-срез")
    same.plan({"head": RELEASED, same.p2: RELEASED})
    same.train("--ход", "--на", at("13:10"))
    check("красное-тот-же-срез: 65 мин на том же срезе — едет", ([], 2),
          ([r["data"].get("причина") for r in same.rows("train.skip")], len(same.published_args())))
    data = red_day(root, "красное-предел-данные")
    conf = data.proj / "harness" / "config" / "release-train.yaml"
    conf.write_text(conf.read_text(encoding="utf-8") + "красное_держит_мин: 30\n", encoding="utf-8")
    stub_select(data, "другая-проба")
    _, d3 = data.add_slice("hr.unrelated")
    data.plan({"head": RELEASED, data.p2: RED, d3: RELEASED})
    data.train("--ход", "--на", at("12:30"))
    check("красное-предел-данные: предел 30, 25 мин — пропуск", 1, len(data.published_args()))
    data.train("--ход", "--на", at("12:40"))
    check("красное-предел-данные: предел 30, 35 мин — едет", 2, len(data.published_args()))
    typical = {"состояние": "чек-лист", "красные": "замок 6г", "срез_проекта": "", "срез_пакета": ""}
    lock = Stand(root, "красное-6г-старо")
    lock.plan({"head": typical, lock.p2: typical})
    lock.go()
    lock.plan({"head": RELEASED, lock.p2: RELEASED})
    lock.train("--ход", "--на", at("13:10"))
    check("красное-6г-старо: замок чек-листа предел не снимает — 65 мин, пропуск", 1, len(lock.published_args()))


# gates.sh среза: красные, карантин и сон — из stub-gates.json; зов — строкой с деревом и видом пакета.
STUB_GATES = """import json, os, pathlib, signal, subprocess, sys, time
log = pathlib.Path({log!r})
plan = json.loads((log / "stub-gates.json").read_text(encoding="utf-8"))


def head(where):
    return subprocess.run(["git", "-C", os.environ[where], "rev-parse", "HEAD"],
                          capture_output=True, text=True).stdout.strip()


if plan.get("глухая"):
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
names = sys.argv[sys.argv.index("--только") + 1].split("|")
(log / "gates-env.json").write_text(json.dumps({{"pid": os.getpid(), **{{key: os.environ.get(key) for key in (
    "RUNNER_KINDS", "HARNESS_GATES_NO_RECHECK", "GATES_NO_CACHE")}}}}, ensure_ascii=False), encoding="utf-8")
with open(log / "gates-calls.jsonl", "a", encoding="utf-8") as fh:
    fh.write(json.dumps([names, head("PROJECT_DIR"), head("HARNESS_STARTER")], ensure_ascii=False) + "\\n")
if plan.get("первая_до_сна"):
    print(f"  ок · {{names[0]}} — цел", flush=True)
time.sleep(plan.get("сон", 0))
known = [n for n in names if n not in plan.get("нет", [])]
fixed = plan.get("чинит") == head("PROJECT_DIR")
red = [n for n in known if n in plan["красные"] and not fixed]
held = [n for n in red if n in plan.get("карантин", [])]
for n in known:
    print(f"  ПЛОХО · {{n}} (код 1)" if n in red else f"  ок · {{n}} — цел")
for n in held:
    print(f"  карантин · {{n}} — красный, карточка hr.x, срок 2026-12-30")
print(f"=== итог: зелёных {{len(known) - len(red)}}, красных {{len(red)}} ===")
sys.exit(len(red) - len(held) + len(names) - len(known))
"""


def stub_gates(s: Stand, red: tuple[str, ...], **plan) -> None:
    """Настоящий судья среза в проекте стенда и заглушка gates.sh, которую он зовёт в дереве среза."""
    judge = s.proj / "scripts" / "judge-slice.sh"
    if not judge.exists():
        judge.symlink_to(HERE / "judge-slice.sh")
        (s.proj / "scripts" / "gates.sh").write_text(
            f"#!/usr/bin/env bash\nexec python3 '{s.logs}/stub-gates.py' \"$@\"\n", encoding="utf-8")
        (s.logs / "stub-gates.py").write_text(STUB_GATES.format(log=str(s.logs)), encoding="utf-8")
    s.write_json("stub-gates.json", {"красные": list(red), **plan})


def gates_calls(s: Stand) -> list[list]:
    path = s.logs / "gates-calls.jsonl"
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()] if path.exists() else []


STILL_RED = "пропуск: красные прошлого хода ещё красны"


def reds_retry(root: Path, name: str, red: tuple[str, ...], first: dict = RED, then: dict = RELEASED,
               green: dict | None = None, **plan) -> tuple[Stand, str, str]:
    """Красный ход 12:05, затем новый срез S3/P3, чей сдвиг красную задел; red — красные на S3;
    green — исход прошлого зелёного среза P1 в красном ходе."""
    s = Stand(root, name)
    s.plan({"head": first, s.p2: first, s.p1: green})
    if green:
        s.green_slice(s.p1, s.s1)
    s.go()
    stub_select(s, "проба-икс|другая-проба")
    stub_gates(s, red, **plan)
    s3, p3 = s.add_slice("hr.fix")
    s.plan({"head": then, s.p2: first, p3: then})
    s.mark_said()
    return s, s3, p3


def skips(s: Stand) -> list[dict]:
    return [r["data"] for r in s.rows("train.skip")]


def case_reds_first_still_red(root: Path) -> None:
    # 19–24.12: 13 ходов на той же красной заняли 694 минуты и прислали 13 вестей. Повтор сначала
    # гонит красные прошлого хода на новом срезе. Поломка, которую ловит: полный ход при живой
    # красной; весть о ней второй раз; суд не того дерева или пакета; проверка каждые 5 минут на том
    # же срезе; срез залип на проверенном, и починка только проекта не едет.
    s, s3, p3 = reds_retry(root, "красные-сперва", ("проба-икс",))
    s.train("--ход", "--на", at("12:10"))
    check("красные-сперва: ещё красна — publish.sh не зван, хода и вестей нет", (1, 1, []),
          (len(s.published_args()), len(s.rows("train.cut")), s.said()))
    check("красные-сперва: судилась только прошлая красная — на срезе S3 и пакете P3",
          [[["проба-икс"], s3, p3]], gates_calls(s))
    last = (skips(s) or [{}])[-1]
    check("красные-сперва: пропуск назван с именем красной и срезом", (STILL_RED, "проба-икс", s3, p3),
          (last.get("причина"), last.get("красные"), last.get("срез_проекта"), last.get("срез_пакета")))
    check("красные-сперва: дерево проверки снято", 1, len(git(s.proj, "worktree", "list").splitlines()))
    s.train("--ход", "--на", at("12:15"))
    check("красные-сперва: тот же срез второй раз не проверяется", (1, "пропуск: срез не изменился"),
          (len(gates_calls(s)), (skips(s) or [{}])[-1].get("причина")))
    stub_gates(s, ())
    fix = commit(s.proj, "Карта: починка входа красной")
    s.train("--ход", "--на", at("12:20"))
    check("красные-сперва: позеленела — обычный ход на срезе починки", (2, 2, fix),
          (len(s.published_args()), s.day().get("состояние"),
           ([r["data"] for r in s.rows("train.cut")] or [{}])[-1].get("срез_проекта")))


def case_reds_first_partial(root: Path) -> None:
    # Из двух красных одна починена: держит вторая, и назван только её имя. Красная под карантином
    # ход не держит — ворота её простят. Поломка, которую ловит: хватает одной зелёной; карантин держит.
    two = {**RED, "красные": "проба-икс, проба-игрек"}
    s, _, _ = reds_retry(root, "красные-частью", ("проба-игрек",), first=two)
    s.train("--ход", "--на", at("12:10"))
    last = (skips(s) or [{}])[-1]
    check("красные-частью: держит оставшаяся красная", (1, STILL_RED, "проба-игрек"),
          (len(s.published_args()), last.get("причина"), last.get("красные")))
    q, _, _ = reds_retry(root, "красные-карантин", ("проба-икс",), карантин=["проба-икс"])
    q.train("--ход", "--на", at("12:10"))
    check("красные-карантин: прощённая карантином ход не держит", (2, 1),
          (len(q.published_args()), len(gates_calls(q))))


def case_reds_first_limit(root: Path) -> None:
    # 27.12 06:50: красные проверены красными в 06:43, а через час от красного хода поезд начал полный ход
    # на том же срезе. Час отсчитывается от последней проверки и ведёт к новой проверке, а не к ходу.
    # Поломка, которую ловит: ход на заведомо красном срезе; перегон каждые 5 минут; поезд стоит вечно —
    # красная позеленела без сдвига, а её не перегнали; «не дошла» = «красна».
    s, _, _ = reds_retry(root, "красные-предел", ("проба-икс",))
    seen = []
    for when in ("12:50", "13:10", "13:55", "14:00"):
        s.train("--ход", "--на", at(when))
        seen.append((len(s.published_args()), len(gates_calls(s))))
    check("красные-предел: ещё красна — полного хода нет, перегон раз в час от прошлой проверки",
          [(1, 1), (1, 1), (1, 2), (1, 2)], seen)
    check("красные-предел: о той же красной вести нет", [], s.said())
    stub_gates(s, ())
    s.train("--ход", "--на", at("15:00"))
    check("красные-предел: позеленела на том же срезе — ход", (2, 2), (len(s.published_args()), s.day().get("состояние")))
    u, _, _ = reds_retry(root, "красные-мимо", ("проба-икс",))
    stub_select(u, "другая-проба")
    u.train("--ход", "--на", at("12:50"))
    u.train("--ход", "--на", at("13:10"))
    check("красные-мимо: сдвиг не задел — через час проверка, а не ход",
          (["пропуск: сдвиг не задел красные", STILL_RED], 1, 1),
          ([d.get("причина") for d in skips(u)], len(u.published_args()), len(gates_calls(u))))
    t, _, _ = reds_retry(root, "красные-долго", ("проба-икс",), сон=300)
    with open(t.proj / "harness" / "config" / "release-train.yaml", "a", encoding="utf-8") as fh:
        fh.write("красное_держит_мин: 0.1\n")
    t.train("--ход", "--на", at("13:05"))
    check("красные-долго: проверка снята на пределе — обычный ход", ([], 2),
          (skips(t), len(t.published_args())))
    n, _, _ = reds_retry(root, "красные-нет-проверки", ("проба-икс",), нет=["проба-икс"])
    n.train("--ход", "--на", at("12:10"))
    check("красные-нет-проверки: ворота имени не знают — обычный ход", ([], 2, 1),
          (skips(n), len(n.published_args()), len(gates_calls(n))))


def case_reds_held_green_rides(root: Path) -> None:
    # Красная держит свежий срез, а прошлый зелёный не уехал из-за временного отказа: везёт его повтор.
    # Поломка, которую ловит: зелёный ждёт починки красной; ради него гонится полный ход красного среза;
    # зелёный, который ворота потом судили красным, гоняется каждым повтором.
    s, _, p3 = reds_retry(root, "зелёный-ждёт", ("проба-икс",), green={"состояние": "чек-лист"})
    s.plan({p3: RED, s.p1: {"состояние": "выпущен", "тег": "v0.2.0"}})
    s.train("--ход", "--на", at("12:10"))
    check("зелёный-ждёт: временный отказ прошёл — едет зелёный, свежий красный не гонится",
          ([["--поезд", s.p2], ["--поезд", s.p1], ["--поезд", s.p1]], "прошлый зелёный", "v0.2.0"),
          (s.published_args(), s.day().get("решение"), s.day().get("тег")))
    check("зелёный-ждёт: одна весть — о выпуске; красная свежего среза — в журнале", ([True], [False], "проба-икс"),
          ([m.startswith("Выпуск v0.2.0 вышел.") for m in s.said()], ["проба-икс" in m for m in s.said()],
           s.day().get("красные_свежего")))
    k, _, _ = reds_retry(root, "зелёный-снова", ("проба-икс",), green={"состояние": "чек-лист"})
    k.plan({k.p1: {"состояние": "чек-лист"}})
    k.train("--ход", "--на", at("12:10"))
    k.train("--ход", "--на", at("12:15"))
    check("зелёный-снова: отказ повторился — вести нет, тот же срез не гонится", (3, 1, []),
          (len(k.published_args()), len(gates_calls(k)), k.said()))
    r, _, _ = reds_retry(root, "зелёный-покраснел", ("проба-икс",), green={**RED, "красные": "проба-игрек"})
    r.train("--ход", "--на", at("12:10"))
    check("зелёный-покраснел: ворота судили его красным — больше не едет", (2, [STILL_RED]),
          (len(r.published_args()), [d.get("причина") for d in skips(r)]))


def case_reds_held_owner_told(root: Path) -> None:
    # Поезд стоит на красной — владелец знает об этом из одной вести. Канал её не принял — она уходит
    # следующей проверкой, и дальше молчание. Поломка, которую ловит: пропуски прячут потерянную весть.
    s = Stand(root, "весть-потеряна")
    sender = s.proj / "scripts" / "tg_send.sh"
    works = sender.read_text(encoding="utf-8")
    sender.write_text("#!/usr/bin/env bash\nexit 1\n", encoding="utf-8")
    s.plan({"head": RED, s.p2: RED})
    s.go()
    sender.write_text(works, encoding="utf-8")
    stub_select(s, "проба-икс")
    stub_gates(s, ("проба-икс",))
    said = []
    for number, when in enumerate(("12:10", "12:15")):
        s.add_slice(f"hr.fix{number}")
        s.train("--ход", "--на", at(when))
        said.append(["проба-икс" in m for m in s.said()])
    check("весть-потеряна: уходит первой же проверкой, вторая молчит, полного хода нет", ([[True], [True]], 1),
          (said, len(s.published_args())))


def case_red_news_once(root: Path) -> None:
    # Весть о красной — при первой поломке, при ДРУГОЙ красной и при новой причине; та же красная
    # следующего полного хода — запись и карточка без вести. Недоставленная весть — не сказанная.
    # Поломка, которую ловит: весть каждым ходом; новая красная молчит; первая весть потеряна.
    def second(name: str, then: dict, delivered: bool = True, green: bool = False) -> list[str]:
        s = Stand(root, name)
        sender = s.proj / "scripts" / "tg_send.sh"
        works = sender.read_text(encoding="utf-8")
        if not delivered:
            sender.write_text("#!/usr/bin/env bash\nexit 1\n", encoding="utf-8")
        s.plan({"head": RED, s.p2: RED})
        s.go()
        check(f"{name}: первая весть о поломке", int(delivered), len(s.said()))
        sender.write_text(works, encoding="utf-8")
        s.plan({"head": then, s.p2: then, s.p1: {"состояние": "нечего везти"}})
        if green:
            s.green_slice(s.p1, s.s1)
        s.mark_said()
        s.train("--ход", "--на", at("13:10"))
        check(f"{name}: полный ход после предела был", 2 + green, len(s.published_args()))
        return [m[:len("Поезд не ушёл")] for m in s.said()]

    told = ["Поезд не ушёл"]
    check("весть-та-же: та же красная — вести нет", [], second("весть-та-же", RED))
    check("весть-другая: добавилась другая красная — весть", told,
          second("весть-другая", {**RED, "красные": "проба-икс, проба-игрек"}))
    check("весть-новая-причина: та же красная, но причина отказа другая — весть", told,
          second("весть-новая-причина", RED, green=True))
    check("весть-недоставленная: первую канал не принял — вторая уходит", told,
          second("весть-недоставленная", RED, delivered=False))


def red_ended(s: Stand, moment: str) -> None:
    """Конец красного хода — ровно moment: остаток предела не зависит от того, сколько шёл ход стенда."""
    path = s.logs / "release-train.jsonl"
    rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    last = [r for r in rows if r["event"] == "train.day"][-1]
    last["data"]["конец"] = moment
    path.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")


def check_stages(s: Stand, phase: str) -> list[dict]:
    """Строки train.stage проверки прошлых красных — строки publish.sh сюда не входят."""
    return [r for r in s.rows("train.stage") if r["data"].get("фаза") == phase]


def alive(pid: int) -> bool:
    try:
        return Path(f"/proc/{pid}/stat").read_text().rpartition(")")[2].split()[0] != "Z"
    except OSError:
        return False


def case_red_news_after_green(root: Path) -> None:
    # Быстрая проверка видела красную зелёной, полный ход снова красен на ней: это новая поломка.
    # Поломка, которую ловит: весть судится только по именам прошлого хода и молчит; зелёная из
    # пропуска (её увидел прошлый заход) забыта; после вести молчание о той же красной не вернулось.
    s, _, _ = reds_retry(root, "весть-позеленела", (), then=RED)
    s.train("--ход", "--на", at("12:10"))
    check("весть-позеленела: проверка зелёная, полный ход красен на той же — весть", (1, 2, 1),
          (len(gates_calls(s)), len(s.published_args()), len(s.said())))
    s.train("--ход", "--на", at("13:20"))
    check("весть-позеленела: та же красная следующего хода — вести нет", (3, 1),
          (len(s.published_args()), len(s.said())))
    two = {**RED, "красные": "проба-икс, проба-игрек"}
    t, _, _ = reds_retry(root, "весть-позеленела-раньше", ("проба-игрек",), first=two)
    t.train("--ход", "--на", at("12:10"))
    stub_gates(t, ())
    stub_select(t, "проба-игрек")
    _, p4 = t.add_slice("hr.fix2")
    t.plan({"head": RED, p4: RED})
    t.train("--ход", "--на", at("12:15"))
    check("весть-позеленела-раньше: зелёной её видел прошлый заход — весть", ([STILL_RED], 2, 1),
          ([d.get("причина") for d in skips(t)], len(t.published_args()), len(t.said())))


def case_reds_limit_bounds(root: Path) -> None:
    # Проверке дано красное_держит_мин. Поломка, которую ловит: конец красного хода в будущем
    # (часы назад) даёт ей 4 часа вместо часа.
    s, _, _ = reds_retry(root, "предел-часы-назад", ("проба-икс",))
    red_ended(s, at("15:10"))
    s.train("--ход", "--на", at("12:10"))
    check("предел-часы-назад: проверке дано не больше красное_держит_мин", [3600],
          [r["data"].get("предел_с") for r in check_stages(s, "начало")])


def case_reds_tree_fails(root: Path) -> None:
    # Упавший на выкладке `git worktree add` снимает каталог сам. Поломка, которую ловит: уборка
    # падает на снятом каталоге, и заход роняется каждые 5 минут до конца предела.
    s, _, _ = reds_retry(root, "дерево-упало", ("проба-икс",))
    git(s.proj, "config", "filter.broken.smudge", "false")
    git(s.proj, "config", "filter.broken.required", "true")
    (s.proj / ".git" / "info" / "attributes").write_text("* filter=broken\n", encoding="utf-8")
    code, _ = s.train("--ход", "--на", at("12:10"))
    check("дерево-упало: заход жив, обычный ход прошёл", (0, 2, 2, 0),
          (code, len(s.published_args()), s.day().get("состояние"), len(gates_calls(s))))
    check("дерево-упало: деревьев и каталогов проверки не осталось", (1, []),
          (len(git(s.proj, "worktree", "list").splitlines()),
           [p.name for p in (s.proj / ".claude" / "worktrees").iterdir()]))


def warden_says(s: Stand, rows: list[dict], now: dt.datetime) -> str:
    """Слово сторожа (train_stall_text живого session-warden.sh) по журналу rows при занятом замке хода."""
    warden = demon_parts.inline(HERE.parent, "harness/demons/session-warden.sh")
    body = re.search(r"^train_stall_text\(\) \{.*?^\}$", warden, re.M | re.S).group(0)
    journal, text = s.logs / "stall.jsonl", s.logs / "stall.log"
    journal.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")
    text.write_text("ход поезда уже идёт — этот заход ничего не делает\n", encoding="utf-8")
    return subprocess.run(["bash", "-c", body + '\ntrain_stall_text "$@"', "сторож", str(journal), str(text),
                           str(int(now.timestamp())), "20", "1"], capture_output=True, text=True).stdout


def case_reds_check_not_hung(root: Path) -> None:
    # Проверка дольше TRAIN_STALL_MIN — работа, а не «ход висит». Поломка, которую ловит: журнал
    # поезда молчит всю проверку; одно начало без отметок спасает только первые 20 минут.
    s, _, _ = reds_retry(root, "проверка-видна", ("проба-икс",), сон=6)
    s.constants = {"CHECK_PULSE_SEC": 1}
    s.train("--ход", "--на", at("12:10"))
    ends = check_stages(s, "конец")
    check("проверка-видна: одно начало и один конец с кодом стадии и секундами", (1, [("ok", 0, 1, True)]),
          (len(check_stages(s, "начало")),
           [(r["outcome"], r["data"].get("код"), r["data"].get("судья"), r["data"].get("секунды", 0) >= 6)
            for r in ends]))
    # Отметки разведены на 10 минут, как шли бы у долгой проверки; сейчас — 35-я минута.
    begun = dt.datetime.fromisoformat(at("12:10"))
    spread = [{**r, "ts": (begun + dt.timedelta(minutes=10 * i)).isoformat()}
              for i, r in enumerate((check_stages(s, "начало") + check_stages(s, "идёт"))[:4])]
    now = begun + dt.timedelta(minutes=35)
    check("проверка-видна: без отметок сторож сказал бы «ход висит», с ними — нет", (True, False),
          ("ход висит" in warden_says(s, spread[:1], now), "ход висит" in warden_says(s, spread, now)))


def case_reds_judge_call(root: Path) -> None:
    # Поломка, которую ловит: виды работ runner не переданы — проверка молча идёт здесь, а не на втором
    # сервере; соло не снято — красная гонится дважды; предел гасит клиента, а ворота живут сиротой.
    # Вида «ворота» стенд не называет: с ним судья пошёл бы на настоящий второй сервер.
    shard = {**RED, "красные": "проба-икс 1/3"}
    s, _, _ = reds_retry(root, "судья-среда", ("проба-икс 1/3",), first=shard)
    stub_select(s, "проба-икс 1/3")
    s.knobs["RUNNER_KINDS"] = "вид-стенда"
    s.train("--ход", "--на", at("12:10"))
    seen = json.loads((s.logs / "gates-env.json").read_text(encoding="utf-8"))
    check("судья-среда: воротам переданы RUNNER_KINDS и имя без шарда в HARNESS_GATES_NO_RECHECK",
          ("вид-стенда", "проба-икс"), (seen["RUNNER_KINDS"], seen["HARNESS_GATES_NO_RECHECK"]))
    t, _, _ = reds_retry(root, "судья-снят", ("проба-икс",), сон=300)
    with open(t.proj / "harness" / "config" / "release-train.yaml", "a", encoding="utf-8") as fh:
        fh.write("красное_держит_мин: 0.4\n")
    t.train("--ход", "--на", at("12:10"))
    # Файла нет — ворота не начались за 25 с, снимать было нечего: проба краснеет, а не молчит.
    started = t.logs / "gates-env.json"
    pid = json.loads(started.read_text(encoding="utf-8"))["pid"] if started.exists() else 0
    orphan = bool(pid) and alive(pid)
    check("судья-снят: на пределе ворота начаты и сняты, ход обычный", (True, False, 2),
          (bool(pid), orphan, len(t.published_args())))
    if orphan:
        os.kill(pid, 9)


def case_reds_check_falls(root: Path) -> None:
    # Поломка, которую ловит: падение внутри проверки оставляет в журнале стадию без конца.
    s, _, _ = reds_retry(root, "проверка-упала", ("проба-икс",))
    (s.proj / ".claude").mkdir()
    (s.proj / ".claude" / "worktrees").write_text("не каталог", encoding="utf-8")
    s.train("--ход", "--на", at("12:10"))
    check("проверка-упала: у начатой стадии есть конец, код — не дошла", (1, [2]),
          (len(check_stages(s, "начало")), [r["data"].get("код") for r in check_stages(s, "конец")]))


def case_reds_check_terminated(root: Path) -> None:
    # Поломка, которую ловит: SIGTERM поезду убивает его одного — ворота проверки живут сиротой,
    # дерево среза и открытая стадия остаются; снятый заход продолжает ход.
    s, _, _ = reds_retry(root, "проверка-снята", ("проба-икс",), сон=300)
    train = s.start("--ход", "--на", at("12:10"))
    started, waited = s.logs / "gates-calls.jsonl", time.monotonic()
    while not started.exists() and train.poll() is None and time.monotonic() - waited < 120:
        time.sleep(0.1)
    pid = json.loads((s.logs / "gates-env.json").read_text(encoding="utf-8"))["pid"]
    before = alive(pid)
    train.terminate()
    train.communicate(timeout=60)
    orphan = alive(pid)
    check("проверка-снята: ворота шли и сняты вместе с поездом, код — SIGTERM", (True, False, 143),
          (before, orphan, train.returncode))
    check("проверка-снята: стадия закрыта, дерева нет, хода не было", (1, 1, 1),
          (len(check_stages(s, "конец")), len(git(s.proj, "worktree", "list").splitlines()),
           len(s.published_args())))
    if orphan:
        os.kill(pid, 9)


# Писатель тревог стенда: открытые ключи — файлом; журнал зовов — кто и держал ли поезд замок хода.
OPEN_KEYS_ALERT = """import fcntl, json, pathlib, sys
log = pathlib.Path({log!r})
keys = log / "open-keys.json"
opened = json.loads(keys.read_text(encoding="utf-8"))
with open(log / "release-train-day.lock", "a") as lock:
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        held = False
    except BlockingIOError:
        held = True
with open(log / "open-keys-calls.jsonl", "a", encoding="utf-8") as fh:
    fh.write(json.dumps([sys.argv[1:], held], ensure_ascii=False) + "\\n")
if "--open" in sys.argv and (log / "open-broken").exists():
    sys.exit("писатель сломан")
elif "--resolve" in sys.argv and (log / "resolve-broken").exists():
    sys.exit("писатель не гасит")
elif "--open" in sys.argv:
    print("\\n".join(key + "\\tкарточка" for key in opened))
elif "--resolve" in sys.argv:
    keys.write_text(json.dumps([k for k in opened if k != sys.argv[sys.argv.index("--resolve") + 1]]), encoding="utf-8")
"""


def master_red(name: str) -> str:
    return "master-red:" + hashlib.sha1(name.encode("utf-8")).hexdigest()[:12]


def later_labeled(s: Stand) -> tuple[str, str]:
    """Ещё один срез с меткой очереди слияния."""
    git(s.proj, "add", "-A")
    proj = commit(s.proj, "правка дальше\n\nDev-Map: hr.b")
    return proj, commit(s.pkg, f"пакет дальше\n\nОчередь слияния: worktree-agent-y {proj[:12]}")


def recheck_stand(root: Path, name: str, opened: tuple[str, ...], red: tuple[str, ...] = (), state: dict = RELEASED,
                  held: str = "", live: str = "", **plan) -> tuple[Stand, str, str]:
    """Срез S3/P3 с меткой очереди везётся ходом 12:05; opened — открытые master-red, red — красные на нём.
    Стоп-линия настоящая, писатель тревог — OPEN_KEYS_ALERT."""
    s = Stand(root, name)
    stub_gates(s, red, **plan)
    with open(s.proj / "scripts" / "gates.sh", "a", encoding="utf-8") as fh:
        fh.writelines(f'проверка "{n}" true\n' for n in opened)
    (s.proj / "scripts" / "stop-line.py").symlink_to(STOP_LINE)
    (s.proj / "scripts" / "alert-task.py").write_text(OPEN_KEYS_ALERT.format(log=str(s.logs)), encoding="utf-8")
    if held:
        (s.proj / "harness" / "config" / "gates-quarantine.yaml").write_text(
            f'карантин:\n  - гейт: "{held}"\n    срок: "2099-01-01"\n', encoding="utf-8")
    if live:
        (s.proj / "harness" / "config" / "gates-live.yaml").write_text(
            f'живое:\n  - проверка: "{live}"\n    почему: "судит машину"\n', encoding="utf-8")
    s.write_json("open-keys.json", [master_red(n) for n in opened])
    s.env["STOP_LINE_ALERT_TASK"] = str(s.proj / "scripts" / "alert-task.py")
    s3, p3 = later_labeled(s)
    s.plan({"head": state, p3: state})
    return s, s3, p3


def still_open(s: Stand) -> set[str]:
    return set(json.loads((s.logs / "open-keys.json").read_text(encoding="utf-8")))


def rechecks(s: Stand) -> list[dict]:
    path = s.logs / "release-train-run.jsonl"
    rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()] if path.exists() else []
    return [r["data"] for r in rows if r.get("event") == "train.recheck"]


def case_recheck_quenches_green(root: Path) -> None:
    # Постоянная проверка master выключена: гасить master-red некому, кроме поезда. Поломка, которую
    # ловит: гаснет красная; гоняется карантинная; прогон идёт под замком хода или не на нынешнем master.
    s, s3, p3 = recheck_stand(root, "перепроверка", ("зелёная-икс", "красная-икс", "карантинная"),
                              ("красная-икс",), held="карантинная")
    s.knobs["RUNNER_KINDS"] = "вид-стенда"
    code, _ = s.go()
    check("перепроверка: выпуск вышел, код 0", (0, 2), (code, s.day().get("состояние")))
    check("перепроверка: прогнаны открытые без карантинной, на нынешней паре master", [[["зелёная-икс", "красная-икс"], s3, p3]],
          [[sorted(names), *pair] for names, *pair in gates_calls(s)])
    check("перепроверка: зелёная погашена, красная и карантинная открыты",
          {master_red("красная-икс"), master_red("карантинная")}, still_open(s))
    calls = [json.loads(line) for line in (s.logs / "open-keys-calls.jsonl").read_text(encoding="utf-8").splitlines()]
    check("перепроверка: замок хода свободен", {False}, {held for args, held in calls if args[0] in ("--open", "--resolve")})
    # Поломка, которую ловит: зелёная из кэша — проверка не шла — гасит тревогу.
    seen = json.loads((s.logs / "gates-env.json").read_text(encoding="utf-8"))
    check("перепроверка: воротам велено кэш не читать", ("1", "вид-стенда"), (seen.get("GATES_NO_CACHE"), seen["RUNNER_KINDS"]))
    check("перепроверка: дерева среза не осталось", 1, len(git(s.proj, "worktree", "list").splitlines()))


def case_recheck_nothing_open(root: Path) -> None:
    # Поломка, которую ловит: ворота зовутся без открытых тревог; перепроверка идёт без выпуска.
    s, _, _ = recheck_stand(root, "нет-открытых", ())
    s.go()
    check("нет-открытых: ворота не званы, записи нет", (2, [], []), (s.day().get("состояние"), gates_calls(s), rechecks(s)))
    t, _, _ = recheck_stand(root, "не-выпущен", ("проба-икс",), state={"состояние": "не дошли"})
    t.go()
    check("не-выпущен: перепроверки нет", (5, []), (t.day().get("состояние"), gates_calls(t)))


def troubles(s: Stand) -> list[str]:
    return [r["беда"] for r in rechecks(s) if r.get("беда")]


def case_recheck_live_left_open(root: Path) -> None:
    # Живая проверка судит эту машину: на втором сервере она зелёная вхолостую. Поломка, которую ловит:
    # живая уходит в перегон и гаснет; список живых не прочитан — гонится всё подряд.
    s, _, _ = recheck_stand(root, "живая", ("проба-икс", "живая-икс"), live="живая-икс")
    s.go()
    check("живая: не гоняется и остаётся открытой, прочая погашена", ([["проба-икс"]], {master_red("живая-икс")}),
          ([call[0] for call in gates_calls(s)], still_open(s)))
    t, _, _ = recheck_stand(root, "живые-не-прочитаны", ("проба-икс",), live="нет-такой-проверки")
    t.go()
    check("живые-не-прочитаны: перегона нет, беда в журнале", (2, [], 1, 1),
          (t.day().get("состояние"), gates_calls(t), len(still_open(t)), len(troubles(t))))


def case_recheck_writer_broken(root: Path) -> None:
    # Поломка, которую ловит: сломанный alert-task.py --open читается как «открытых нет».
    s, _, _ = recheck_stand(root, "писатель-сломан", ("проба-икс",))
    (s.logs / "open-broken").write_text("", encoding="utf-8")
    s.go()
    check("писатель-сломан: выпуск вышел, перегона нет, беда названа в журнале", (2, [], 1, True),
          (s.day().get("состояние"), gates_calls(s), len(still_open(s)), "писатель сломан" in "".join(troubles(s))))


def case_recheck_git_hangs(root: Path) -> None:
    # Поломка, которую ловит: git перегона завис — заход живёт без предела и держит замок перепроверки.
    s, _, _ = recheck_stand(root, "git-завис", ("проба-икс",))
    door = s.yard / "bin"
    door.mkdir()
    (door / "git").write_text('#!/usr/bin/env bash\ncase "$*" in *"worktree add"*master-reds-*) exec sleep 120 ;; esac\n'
                              f'exec {shutil.which("git")} "$@"\n', encoding="utf-8")
    (door / "git").chmod(0o755)
    s.env["PATH"] = f"{door}:{s.env['PATH']}"
    s.constants = {"RECHECK_LIMIT_SEC": 15, "RECHECK_QUENCH_SEC": 5}
    code, _ = s.go()
    rows = [json.loads(line) for line in (s.logs / "open-keys-calls.jsonl").read_text(encoding="utf-8").splitlines()]
    check("git-завис: выпуск вышел, предел назван бедой в журнале, гашения нет", (0, 2, 1, True, False),
          (code, s.day().get("состояние"), len(still_open(s)), "предел" in "".join(troubles(s)),
           any("--resolve" in args for args, _ in rows)))
    # Поломка, которую ловит: беда без имён — следующий выпуск снова берёт ту же пачку целиком.
    check("git-завис: строка беды называет проверки", [["проба-икс"]], [r.get("имена") for r in rechecks(s)])


def case_recheck_slow_tree(root: Path) -> None:
    # Поломка, которую ловит: выкладка дерева съела запас, общий предел обрывает снятие ворот, глухих к
    # SIGTERM, — они живут сиротой, дерево остаётся.
    s, _, _ = recheck_stand(root, "дерево-долго", ("проба-икс",), сон=300, глухая=True)
    door = s.yard / "bin"
    door.mkdir()
    (door / "git").write_text('#!/usr/bin/env bash\ncase "$*" in *"worktree add"*master-reds-*) sleep 20 ;; esac\n'
                              f'exec {shutil.which("git")} "$@"\n', encoding="utf-8")
    (door / "git").chmod(0o755)
    s.env["PATH"] = f"{door}:{s.env['PATH']}"
    s.constants = {"RECHECK_LIMIT_SEC": 80, "RECHECK_QUENCH_SEC": 45}
    s.go()
    pid = json.loads((s.logs / "gates-env.json").read_text(encoding="utf-8"))["pid"]
    orphan = alive(pid)
    check("дерево-долго: выпуск вышел, глухие ворота сняты, дерева не осталось", (2, False, 1),
          (s.day().get("состояние"), orphan, len(git(s.proj, "worktree", "list").splitlines())))
    if orphan:
        os.kill(pid, 9)


def recheck_alerts(s: Stand) -> list[list[str]]:
    """Зовы писателя о самой перепроверке: тревога поднята или снята."""
    calls = settled_lines(s.logs / "open-keys-calls.jsonl", 1)
    return [args[:2] for args, _ in calls if args[1:2] == ["train-recheck:failed"]]


def case_recheck_trouble_told(root: Path) -> None:
    # Поломка, которую ловит: беда перепроверки повторяется, а видна только строкой журнала; тревога с
    # первой же беды; удачная перепроверка её не снимает и счёт подряд не сбрасывает; отказ гашения
    # бедой не считается, потому что ворота дошли.
    s, _, _ = recheck_stand(root, "беда-подряд", ("проба-икс",))
    raised, settled = ["--key", "train-recheck:failed"], ["--resolve", "train-recheck:failed"]
    for number, (broken, want) in enumerate((
            ("open-broken", []), ("resolve-broken", [raised]), ("", [raised, settled]),
            ("open-broken", [raised, settled])), start=1):
        for name in ("open-broken", "resolve-broken"):
            (s.logs / name).unlink(missing_ok=True)
        if broken:
            (s.logs / broken).write_text("", encoding="utf-8")
        s.train("--ход", "--на", at(f"{10 + 2 * number}:05"))
        check(f"беда-подряд: выпуск {number} ({broken or 'исправно'})", (2, want),
              (s.day().get("состояние"), recheck_alerts(s)))
        _, package = later_labeled(s)
        released = {"состояние": "выпущен", "тег": f"v0.{number + 2}.0"}
        s.plan({"head": released, package: released})


def case_recheck_not_finished(root: Path) -> None:
    # Поломка, которую ловит: предел не держится; недошедший прогон гасит; медленная держит
    # пачку вечно — после предела следующий выпуск берёт одну.
    s, _, _ = recheck_stand(root, "предел", ("проба-а", "проба-б"), сон=300, первая_до_сна=True)
    s.constants = {"RECHECK_LIMIT_SEC": 45, "RECHECK_QUENCH_SEC": 20}
    started = time.monotonic()
    s.go()
    printed = "  ок · " in (s.logs / "master-reds-recheck.log").read_text(encoding="utf-8")
    check("предел: «ок» до предела напечатан, но не дошла — ничего не погашено", (2, True, 2, [None]),
          (s.day().get("состояние"), printed, len(still_open(s)), [r["судья"] for r in rechecks(s)]))
    pid = json.loads((s.logs / "gates-env.json").read_text(encoding="utf-8"))["pid"]
    check("предел: ворота сняты, прогон не дождался их сна", (False, True), (alive(pid), time.monotonic() - started < 250))
    stub_gates(s, ("проба-а", "проба-б"))
    _, p4 = later_labeled(s)
    s.plan({"head": RELEASED3, p4: RELEASED3})
    s.train("--ход", "--на", at("14:05"))
    check("предел: следующим выпуском — одна", 1, len(gates_calls(s)[-1][0]))


def case_recheck_five_then_rest(root: Path) -> None:
    # Поломка, которую ловит: больше пяти за раз; каждый выпуск гоняет те же пять, а остальные не судит никто.
    names = tuple(f"проба-{i}" for i in range(7))
    s, _, _ = recheck_stand(root, "пять", names, names)
    s.go()
    _, p4 = later_labeled(s)
    s.plan({"head": RELEASED3, p4: RELEASED3})
    s.train("--ход", "--на", at("14:05"))
    first, second = (set(call[0]) for call in gates_calls(s))
    check("пять: первым выпуском пять, вторым — остальные первыми", (5, 5, True),
          (len(first), len(second), set(names) - first <= second))


def case_recheck_one_at_a_time(root: Path) -> None:
    # Поломка, которую ловит: вторая перепроверка сносит дерево идущей.
    s, _, _ = recheck_stand(root, "одна-разом", ("проба-икс",))
    with open(s.logs / "master-reds.lock", "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        s.go()
    check("одна-разом: выпуск вышел, вторая перепроверка не начата", (2, []), (s.day().get("состояние"), gates_calls(s)))


# gates.sh среза на НАСТОЯЩЕЙ обёртке ворот (соло красной, флейк). «проба-икс»: файл «сломана» — красна
# везде; «сломана-в-ходе» — в ходе и соло после него, но не в быстрой проверке; иначе красна только в
# общем прогоне хода. Быстрая проверка узнаётся по каталогу её дерева.
REAL_GATES = """#!/usr/bin/env bash
set -uo pipefail
export LC_ALL=C.UTF-8
cd "$(dirname "$0")/.."
export LOG_DIR='{log}/ворота' ONCE; ONCE=$(mktemp -d -p '{log}'); mkdir -p "$LOG_DIR"
ONLY_CHECKS="$2" GATES_AUTO_INPUTS=0 GATES_JOBS=1
. '{lib}/gates_check.sh'
GATES_RECHECK=1
проверка "проба-икс" bash -c '
    [ ! -e "{log}/сломана" ] || exit 1
    case "$PWD" in *train-reds-*) exit 0 ;; esac
    [ ! -e "{log}/сломана-в-ходе" ] || exit 1
    [ -e "$ONCE/был" ] || {{ : > "$ONCE/был"; exit 1; }}'
проверка "другая-проба" true
gates_wait_all
gates_recheck_reds
echo "=== итог: зелёных $GREEN, красных $RED ==="
[ "$RED" = 0 ]
"""

# publish.sh, чей вердикт — настоящий судья среза (judge-slice.sh --диапазон) по журналу ворот хода.
JUDGE_PUBLISH_PY = r"""
import datetime, json, os, pathlib, re, subprocess, sys
LOG, PKG, PROJ, SCRIPTS = map(pathlib.Path, sys.argv[1:5])
pkg = sys.argv[6]
cut = json.loads((LOG / "stub-slices.json").read_text(encoding="utf-8"))[pkg]
journal = LOG / "release-train.jsonl"
past = [r["data"] for r in map(json.loads, journal.read_text(encoding="utf-8").splitlines())
        if r["event"] == "train.step" and r["data"]["состояние"] == "выпущен"][-1]
turn = len(list(LOG.glob("release-train-gates-*.log"))) + 1
gates, tree = LOG / f"release-train-gates-{turn}.log", LOG / f"дерево-{turn}"
git = ["git", "-C", str(PROJ), "worktree"]
subprocess.run([*git, "add", "-q", "--detach", str(tree), cut], check=True)
code = subprocess.run(["bash", str(SCRIPTS / "judge-slice.sh"), "--дерево", str(tree), "--пакет-sha", pkg,
                       "--журнал", str(gates), "--диапазон", past["срез_проекта"] + ".." + cut],
                      env={**os.environ, "SCRIPTS_REAL": str(SCRIPTS), "JUDGE_PACKAGE_REPO": str(PKG),
                           "RUNNER_KINDS": ""}).returncode
subprocess.run([*git, "remove", "--force", str(tree)], check=True)
red = re.findall(r"^  ПЛОХО · (.+?) \(код", gates.read_text(encoding="utf-8"), re.M)
state = {0: "выпущен", 1: "красный выбор"}.get(code, "не дошли")
data = {"состояние": state, "тег": f"v0.{turn + 1}.0" if code == 0 else "", "красные": ", ".join(red),
        "ворота": "зелёные" if code == 0 else state, "журнал_ворот": str(gates), "срез_проекта": cut,
        "срез_пакета": pkg, "прошлый_тег": past["тег"], "прошлый_sha_проекта": past["срез_проекта"]}
row = {"v": 1, "ts": datetime.datetime.now().astimezone().isoformat(), "src": "scripts/publish.sh",
       "event": "train.step", "outcome": "ok" if code == 0 else "refused", "data": data}
with open(journal, "a", encoding="utf-8") as fh:
    fh.write(json.dumps(row, ensure_ascii=False) + "\n")
sys.exit(code)
"""


def case_red_only_in_turn(root: Path) -> None:
    # Быстрая проверка и ход — через настоящие judge-slice.sh, gates_check.sh и known-reds. Красная
    # только в общем прогоне хода — флейк: её снимает соло. Поломка, которую ловит: ворота считают
    # позеленевшую «красной и соло» и соло не гонят — каждый ход отказ и весть; соло прощает и настоящую.
    s = Stand(root, "красна-только-в-ходе")
    scripts = s.proj / "scripts"
    stub_select(s, "проба-икс|другая-проба")
    (scripts / "judge-slice.sh").symlink_to(TRAIN.parent / "judge-slice.sh")
    (scripts / "gates.sh").write_text(REAL_GATES.format(log=s.logs, lib=LIB), encoding="utf-8")
    (scripts / "judge_publish.py").write_text(JUDGE_PUBLISH_PY, encoding="utf-8")
    (scripts / "publish.sh").write_text(
        f"#!/usr/bin/env bash\nexec python3 '{scripts}/judge_publish.py' '{s.logs}' '{s.pkg}' '{s.proj}' "
        f"'{TRAIN.parent}' \"$@\"\n", encoding="utf-8")
    with open(s.proj / "harness" / "config" / "release-train.yaml", "a", encoding="utf-8") as fh:
        fh.write("повтор_зелёных_ч: 24\n")

    def turn(minute: int, *broken: str) -> tuple:
        """Новый срез и заход; → (состояние хода, красные, вестей об отказе)."""
        for flag in ("сломана", "сломана-в-ходе"):
            (s.logs / flag).unlink(missing_ok=True)
        for flag in broken:
            (s.logs / flag).touch()
        s.add_slice(f"hr.turn{minute}")
        s.mark_said()
        s.train("--ход", "--на", at(f"12:{minute:02d}"))
        return s.day().get("состояние"), s.day().get("красные"), sum("Поезд не ушёл" in m for m in s.said())

    for n in range(3):
        check(f"красна-в-ходе {n + 1}: сломана — отказ и весть", (3, "проба-икс", 1), turn(5 + 10 * n, "сломана"))
        check(f"красна-в-ходе {n + 1}: проверка зелёная, в ходе красная, соло зелёная — выпуск без вести об отказе",
              (2, "", 0), turn(10 + 10 * n))
    turn(40, "сломана")
    check("красна-в-ходе: проверка зелёная, в ходе и соло красная — новая поломка, весть", (3, "проба-икс", 1),
          turn(45, "сломана-в-ходе"))
    check("красна-в-ходе: быстрых проверок было четыре", 4, len(check_stages(s, "конец")))


def case_reds_judge_not_finished(root: Path) -> None:
    # Код 2 судьи — «не дошли»: красная, напечатанная до обрыва, ход не держит, её судят ворота хода.
    # Поломка, которую ловит: держит любой ненулевой код.
    s, _, _ = reds_retry(root, "судья-не-дошёл", ("проба-икс",))
    judge = s.proj / "scripts" / "judge-slice.sh"
    judge.unlink()
    judge.write_text("#!/usr/bin/env bash\nwhile [ \"$1\" != --журнал ]; do shift; done\n"
                     "echo '  ПЛОХО · проба-икс (код 1)' >> \"$2\"\nexit 2\n", encoding="utf-8")
    s.train("--ход", "--на", at("12:10"))
    check("судья-не-дошёл: код 2 с частичным «ПЛОХО» — обычный ход", ([], 2, [2]),
          (skips(s), len(s.published_args()), [r["data"].get("судья") for r in check_stages(s, "конец")]))


def case_refusal_news_limit(root: Path) -> None:
    # Отказ и превышение срока — одна весть, пока влезают в предел канала; длиннее — две, и каждая
    # в пределе. Поломка, которую ловит: длинную общую весть сторож канала отменяет целиком.
    def news(name: str, steps: int) -> list[tuple[bool, bool, bool]]:
        s = Stand(root, name)
        slow = {**RED, "печать": f"замок 6г · типовая копия: превышение срока: {'шаг ' * steps}"}
        s.plan({"head": slow, s.p2: slow})
        s.go()
        return [("Поезд не ушёл" in m, "превышение срока" in m, len(m) <= 1200) for m in s.said()]

    check("весть-предел: короткое превышение — одна весть с отказом", [(True, True, True)],
          news("весть-срок-короткая", 5))
    check("весть-предел: вместе длиннее 1200 — две вести, каждая в пределе",
          [(True, False, True), (False, True, True)], news("весть-срок-длинная", 272))


def case_retry_stop_holds(root: Path) -> None:
    # «Стоп» владельца после отказа держит день и тогда, когда красная починена.
    s = red_day(root, "повтор-стоп")
    s.say(at("12:07"), "Стоп", "820")
    _, p3 = s.add_slice("hr.fix")
    s.plan({"head": RELEASED, s.p2: RED, p3: RELEASED})
    s.train("--ход", "--на", at("12:10"))
    s.train("--ход", "--на", at("12:15"))
    check("повтор-стоп: «Стоп» после отказа — повтора нет", 1, len(s.published_args()))
    check("повтор-стоп: train.day — отменён словом владельца", "стоп владельца", s.day().get("причина"))


def case_retry_red_no_wait(root: Path) -> None:
    # Уточнение владельца 04.12: поезд после красных не копит и не ждёт очередь — первый заход с
    # новым срезом везёт повтор (короткий путь — зачёт зелёного и повтор с красных — в publish.sh).
    # Поломка, которую ловит: повтор ждёт пустой очереди или часа (как новый поезд).
    s = red_day(root, "повтор-сразу")
    # Живьём 04.12: после красного хода заходы писали отказы до ворот (состояние None) — они поезд
    # не останавливали, режим судит последний ход с вердиктом ворот.
    s.journal_row({"на": at("12:07"), "конец": at("12:07"), "состояние": None, "решение": "не поехал",
                   "причина": "не было оповещения", "срез_проекта": s.s2, "срез_пакета": s.p2},
                  src="scripts/release-train.py", event="train.day")
    _, p3 = s.add_slice("hr.fix")
    s.plan({"head": RELEASED, s.p2: RED, p3: RELEASED})
    busy_queue(s)
    s.mark_said()
    s.train("--ход", "--на", at("12:10"))
    check("повтор-сразу: отказ до ворот после красного, новый срез, очередь занята — повтор едет сразу на P3", [["--поезд", s.p2], ["--поезд", p3]],
          s.published_args())
    said = [m for m in s.messages()[s.mark:] if m.startswith("Выпуск")]
    check("повтор-сразу: весть итога — без слов о повторе и срезе, повтор — в журнале", (1, [], "повтор после красных"),
          (len(said), [w for w in ("повтор", "красн", "срез") if w in "".join(said)], s.day().get("ход")))


def case_checklist_one_message(root: Path) -> None:
    # Поломка, которую ловит: «Поезд ушёл» до publish.sh и сразу «не ушёл» — два сообщения на отказ.
    s = Stand(root, "чек-лист-весть")
    refused = {"состояние": "чек-лист"}
    s.plan({"head": refused, s.p2: refused})
    s.go()
    msgs = s.messages()
    check("чек-лист-весть: отказ чек-листа — ровно одно сообщение, отказ, без «Поезд ушёл»", (1, True, False),
          (len(msgs), bool(msgs) and msgs[0].startswith("Поезд не ушёл"),
           any(m.startswith("Поезд ушёл") for m in msgs)))


def case_same_refusal_said_once(root: Path) -> None:
    # Спам 04.12: cron каждые 5 мин на новом срезе с тем же отказом publish.sh слал
    # «Поезд не ушёл: …» каждый заход. Поломка, которую ловит: весть отказа без already_told.
    s = Stand(root, "тот-же-отказ")
    refused = {"состояние": "чек-лист"}
    s.plan({"head": refused, s.p2: refused})
    s.go()
    s.plan({"head": refused, s.p2: refused, s.add_slice("hr.d")[1]: refused})
    s.train("--ход", "--на", at("12:10"))
    days = s.rows("train.day")
    check("тот-же-отказ: два хода с одним отказом, владельцу одна весть", (["publish.sh: чек-лист"] * 2, 1),
          ([d["data"].get("причина") for d in days], len([m for m in s.messages() if m.startswith("Поезд не ушёл")])))


# ── граница прицепов на ход (план поезда §6а; слово владельца 04.12 05:32) ─────────────────────
def add_cars(s: Stand, count: int, first: int) -> list[tuple[str, str]]:
    """Прицепы first…first+count-1: пары (проект, пакет), как кладёт очередь слияния — коммит
    пакета несёт метку «Очередь слияния: <ветка> <sha12 проекта>». В карту заглушки пары не
    идут: срез проекта заглушка, как боевой publish.sh, берёт из журнала поезда. Каждый прицеп
    выпускается своим тегом."""
    cars = []
    s.finished_cards([f"hr.car{i:03d}" for i in range(first, first + count)])
    for i in range(first, first + count):
        proj = commit(s.proj, f"прицеп {i}\n\nDev-Map: hr.car{i:03d}")
        pkg = commit(s.pkg, f"прицеп {i}\n\nОчередь слияния: worktree-agent-car{i:03d} {proj[:12]}")
        cars.append((proj, pkg))
    plan = json.loads((s.logs / "stub-publish-plan.json").read_text(encoding="utf-8"))
    plan.update({pkg: {"состояние": "выпущен", "тег": f"v0.2.{first + n}"} for n, (_, pkg) in enumerate(cars)})
    s.plan(plan)
    return cars


def cars_stand(root: Path, name: str, count: int, per_turn: int | None = 20, **kw) -> tuple[Stand, list]:
    """Прошлый выпуск S0/P0, за ним count прицепов; per_turn — ключ прицепов_на_ход (None — нет ключа)."""
    s = Stand(root, name, package_after=False, **kw)
    if per_turn is not None:
        conf = s.proj / "harness" / "config" / "release-train.yaml"
        conf.write_text(conf.read_text(encoding="utf-8") + f"прицепов_на_ход: {per_turn}\n", encoding="utf-8")
    return s, add_cars(s, count, 1)


def alarms(s: Stand) -> list[str]:
    return [m for m in s.messages() if "отстаёт на" in m]


def case_cars_cut_at_n(root: Path) -> None:
    # Поломка, которую ловит: срез без границы (HEAD при 50 прицепах); граница N+1; пара проекта
    # не та (состав и ворота судили бы HEAD проекта, а вёз бы 20-й пакета).
    s, cars = cars_stand(root, "прицепы-срез", 50)
    s.go()
    check("прицепы-срез: 50 прицепов, N=20 — publish.sh на 20-м прицепе пакета",
          [["--поезд", cars[19][1]]], s.published_args())
    d = s.day()
    check("прицепы-срез: выпущена пара 20-го прицепа, состав — 20 задач",
          (2, cars[19][0], cars[19][1], 20), (d.get("состояние"), d.get("срез_проекта"), d.get("срез_пакета"),
                                              d.get("задач")))
    check("прицепы-срез: весть выпуска — одна, без счёта задач", True, any(m.startswith("Выпуск v0.2.20 вышел.") for m in s.said()))
    s.train("--ход", "--на", at("12:10"))
    check("прицепы-срез: следующий ход — 40-й прицеп (остальные ждали)", ["--поезд", cars[39][1]],
          (s.published_args() or [[]])[-1])


def case_cars_under_n(root: Path) -> None:
    # Контроль: прицепов меньше N — срез HEAD, граница не режет лишнего.
    s, cars = cars_stand(root, "прицепы-мало", 15)
    s.go()
    d = s.day()
    check("прицепы-мало: 15 прицепов — срез HEAD, 15 задач", ([["--поезд", cars[-1][1]]], cars[-1][0], 15),
          (s.published_args(), d.get("срез_проекта"), d.get("задач")))


def case_cars_overload_once(root: Path) -> None:
    # Поломка, которую ловит: тревоги нет; тревога каждый заход; нет сброса после отставания ≤ N.
    s, cars = cars_stand(root, "прицепы-тревога", 90)
    s.go()
    first = alarms(s)
    check("прицепы-тревога: 90 > 3N — одна весть «отстаёт на 90»", (1, True),
          (len(first), bool(first) and bool(re.search(r"[Пп]оезд отстаёт на 90\b", first[0]))))
    for when in ("12:10", "12:15", "12:20"):
        s.train("--ход", "--на", at(when))
    check("прицепы-тревога: заходы при отставании 70, 50, 30 — второй вести нет, ходы шли",
          (1, 4), (len(alarms(s)), len(s.published_args())))
    s.train("--ход", "--на", at("12:25"))
    check("прицепы-тревога: отставание 10 ≤ N — срез HEAD, вести нет", (cars[-1][1], 1),
          ((s.published_args() or [[""]])[-1][-1], len(alarms(s))))
    add_cars(s, 70, 91)
    s.train("--ход", "--на", at("12:30"))
    again = alarms(s)
    check("прицепы-тревога: после сброса новый перегруз — вторая весть «отстаёт на 70»", (2, True),
          (len(again), len(again) == 2 and bool(re.search(r"отстаёт на 70\b", again[1]))))


def case_cars_overload_no_pause(root: Path) -> None:
    # Поломка, которую ловит: перегруз ждёт очередь слияния, как новый поезд; пауза снимается лишь
    # выше 3N, а не до отставания ≤ N; ниже N пауза не возвращается.
    s, _ = cars_stand(root, "прицепы-без-паузы", 90)
    busy_queue(s)
    counts = []
    for when in ("12:05", "12:10", "12:15", "12:20", "12:25"):
        s.train("--ход", "--на", at(when))
        counts.append(len(s.published_args()))
    check("прицепы-без-паузы: очередь занята — ходы при отставании 90, 70, 50, 30 подряд, при 10 — ждёт",
          [1, 2, 3, 4, 4], counts)


def case_cars_default_n(root: Path) -> None:
    # Поломка, которую ловит: нет ключа — границы нет (HEAD) или граница не 20.
    s, cars = cars_stand(root, "прицепы-умолчание", 50, per_turn=None)
    s.go()
    check("прицепы-умолчание: ключа нет — граница 20", [["--поезд", cars[19][1]]], s.published_args())


def case_cars_from_data(root: Path) -> None:
    # Поломка, которую ловит: граница вшита в код, ключ прицепов_на_ход не читается.
    s, cars = cars_stand(root, "прицепы-данные", 10, per_turn=7)
    s.go()
    check("прицепы-данные: N=7 из release-train.yaml — срез 7-й прицеп, 7 задач",
          ([["--поезд", cars[6][1]]], 7), (s.published_args(), s.day().get("задач")))


def case_cars_red_retry_head(root: Path) -> None:
    # Поломка, которую ловит: граница держит и повтор после красных — красный N-й срез везётся
    # снова и снова, а починка, влитая дальше N-го прицепа, не уезжает никогда.
    s, cars = cars_stand(root, "прицепы-повтор", 50)
    red = {"состояние": "красный выбор", "красные": "проба x"}
    plan = json.loads((s.logs / "stub-publish-plan.json").read_text(encoding="utf-8"))
    s.plan({**plan, "head": red, cars[19][1]: red, cars[-1][1]: red})
    s.go()
    fix = add_cars(s, 1, 51)
    s.train("--ход", "--на", at("12:10"))
    check("прицепы-повтор: после красного — повтор везёт HEAD с починкой", ["--поезд", fix[0][1]],
          (s.published_args() or [[]])[-1])


def case_cars_live_code(root: Path) -> None:
    # Страж: правка поезда едет в master сразу, идущий ход работает кодом, загруженным на заходе.
    # Поломка, которую ловит: ход перечитывает свой файл или библиотеку после зова publish.sh
    # (перезапуск себя, ленивый импорт, зов соседнего скрипта поезда) — правка вступила бы посреди хода.
    for name, publishes in (("свежий срез", 1), ("прошлый зелёный", 2)):
        s = Stand(root, f"живой-код-{publishes}", dev_map=DEV_MAP.replace("status: done", "status: test"))
        slow = {**RELEASED, "сон": 3}
        s.plan({s.p2: slow})
        if publishes == 2:
            s.green_slice(s.p1, s.s1)
            s.plan({s.p2: RED, s.p1: slow})
        code = s.yard / "code"
        shutil.copytree(TRAIN.parent / "lib", code / "lib", ignore=shutil.ignore_patterns("__pycache__"))
        for part in (TRAIN.name, "vitrina_status.py", "version.py", "transliterate.py"):
            shutil.copy2(TRAIN.parent / part, code / part)
        s.mark_said()
        proc = s.start("--ход", "--на", at("12:05"), code=code / TRAIN.name)
        deadline = time.monotonic() + 60
        while len(s.publish_calls()) < publishes and time.monotonic() < deadline and proc.poll() is None:
            time.sleep(0.1)
        for path in code.rglob("*.py"):
            path.write_text('raise SystemExit("ход прочёл живой файл поезда")\n', encoding="utf-8")
        try:
            out = proc.communicate(timeout=RUN_CAP_SEC)[0]
        except subprocess.TimeoutExpired:
            proc.kill()
            out = "предел времени"
        said = "".join(s.said())
        check(f"живой-код ({name}): правка файлов поезда во время хода — ход доехал своим кодом",
              (0, "v0.2.0", True, True, False),
              (proc.returncode, s.day().get("тег"), said.startswith("Выпуск"), "Ждут твоей проверки" in said,
               "живой файл" in out))


def cuts(s: Stand) -> list[dict]:
    return [r["data"] for r in s.rows("train.cut")]


def case_cars_pair_always(root: Path) -> None:
    # Простой 06.12: срез без пары publish.sh снимал под замком очереди слияния и ждал его при
    # вечно занятой очереди. Пару пишет каждый ход: срез пакета — последний прицеп окна (N-й или
    # HEAD), срез проекта — по последней метке очереди не позже него (метку очередь ставит под
    # своим замком: пара согласована без замка поезда). Ручной коммит пакета после метки пары в
    # проекте не имеет — он едет с проектом последней метки.
    # Поломка, которую ловит: ход «HEAD целиком» пары не пишет (publish.sh берёт замок очереди);
    # пара проекта не по метке; ручной коммит пакета сверху отрезан от среза.
    s, cars = cars_stand(root, "прицепы-пара", 50)
    s.go()
    cut = (cuts(s) or [{}])[-1]
    check("прицепы-пара: 50 прицепов — train.cut несёт пару 20-го прицепа по метке",
          (cars[19][0], cars[19][1]), (cut.get("срез_проекта"), cut.get("срез_пакета")))
    t, few = cars_stand(root, "прицепы-пара-голова", 15)
    hand = commit(t.pkg, "пакет руками после очереди")
    t.plan({hand: RELEASED})
    t.go()
    cut = (cuts(t) or [{}])[-1]
    check("прицепы-пара-голова: 15 прицепов и ручной коммит сверху — пара (проект 15-го, HEAD пакета)",
          (few[-1][0], hand, 16, False), (cut.get("срез_проекта"), cut.get("срез_пакета"), cut.get("прицепов"),
                                          cut.get("без_метки")))
    check("прицепы-пара-голова: publish.sh зван на HEAD пакета, срез проекта — по метке",
          ([["--поезд", hand]], few[-1][0]), (t.published_args(), t.day().get("срез_проекта")))


def case_cars_shipped_not_carried(root: Path) -> None:
    # 21.12 15:59 v0.23.3 выпустил проект 6f109ec на пакете 88cc5cf (red_fixed поднял проект до
    # master), а коммит пакета 8dc19da с меткой того же 6f109ec остался «прицепом 1»: ход в 16:05
    # и 16:10 звал publish.sh, замок 6в отказывал (задач 0), владельцу — «не ушёл» сразу за
    # «Выпуск». Прицеп, чья метка уже в выпущенном срезе проекта, уже уехал.
    # Поломка, которую ловит: прицепы считаются от среза пакета, а не от выпущенного проекта —
    # зов publish.sh и весть владельцу на выпущенном срезе; новый прицеп после него не едет.
    s, cars = cars_stand(root, "прицепы-уехали", 1)
    s.journal_row({"состояние": "выпущен", "тег": "v0.2.0", "срез_проекта": cars[0][0],
                   "срез_пакета": s.p0, "ворота": "зелёные"})
    s.go()
    skips = [r for r in s.rows("train.skip") if "нечего везти" in str(r["data"].get("причина"))]
    check("прицепы-уехали: прицеп выпущенного проекта — ни зова, ни вести, train.skip «нечего везти»",
          ([], [], 0, True), (s.published_args(), s.said(), len(s.rows("train.day")), bool(skips)))
    fresh = add_cars(s, 1, 2)
    s.train("--ход", "--на", at("12:10"))
    check("прицепы-уехали: новый прицеп после — едет он один (прицепов 1)",
          ([["--поезд", fresh[0][1]]], 1), (s.published_args(), (cuts(s) or [{}])[-1].get("прицепов")))


def queue_report(s: Stand, sha: str, package_files: int = 0, left: tuple = ()) -> None:
    """Итог слияния, как его кладёт очередь: merge-queue/итоги/<заявка>.json."""
    folder = s.logs / "merge-queue" / "итоги"
    folder.mkdir(parents=True, exist_ok=True)
    report = {"итог": "слито", "sha_после": sha, "пакет_файлов": package_files, "не_перенесено": list(left)}
    (folder / f"{sha}.json").write_text(json.dumps({"отчёт": report}, ensure_ascii=False), encoding="utf-8")


def last_pair(s: Stand) -> tuple:
    cut = (cuts(s) or [{}])[-1]
    return cut.get("срез_проекта"), cut.get("срез_пакета")


def case_cut_takes_project_only_merge(root: Path) -> None:
    # 23.12 17:22: починка красной страницы (ec198dfca) слита очередью без файлов пакета, метки
    # в пакете не дала, и ход снова взял срез до неё. Поломка, которую ловит: срез проекта стоит на
    # метке последнего прицепа; или едет дальше согласованной пары — прямой коммит, неслитая
    # ветка, проект прицепа, которого в срезе пакета нет.
    s, cars = cars_stand(root, "срез-только-проект", 2)
    fix = commit(s.proj, "починка только проекта")
    queue_report(s, fix)
    commit(s.proj, "прямой коммит мимо очереди")
    loose = git(s.proj, "commit-tree", f"{fix}^{{tree}}", "-p", fix, "-m", "неслитая ветка").strip()
    queue_report(s, loose)
    s.go()
    check("срез-только-проект: проект — слияние очереди, без прямого коммита и неслитой ветки; пакет прежний",
          (fix, cars[-1][1]), last_pair(s))
    s.train("--ход", "--на", at("12:10"))
    after = commit(s.proj, "ещё одна правка проекта")
    queue_report(s, after)
    s.train("--ход", "--на", at("12:20"))
    check("срез-только-проект: выпущено, дальше только проект — пустого выпуска нет", 1, len(s.published_args()))

    t, pair = cars_stand(root, "срез-пара", 2, per_turn=1)
    queue_report(t, commit(t.proj, "правка проекта поверх второго прицепа"))
    t.go()
    check("срез-пара: второй прицеп не в срезе пакета — проект до него", pair[0], last_pair(t))

    u, one = cars_stand(root, "срез-недонесён", 1)
    queue_report(u, commit(u.proj, "файлы пакета не перенесены"), left=("scripts/x.py",))
    queue_report(u, commit(u.proj, "правка проекта поверх"))
    u.go()
    check("срез-недонесён: слияние, чьих файлов в пакете нет, срез не берёт", one[0], last_pair(u))


def case_cut_project_only_after_red(root: Path) -> None:
    # Поломка, которую ловит: после красного отказа слияние только проекта судится прежней парой
    # журнала («срез не изменился»), хотя повезли бы новую; без слияния пропуск пропал.
    s, cars = cars_stand(root, "красный-проект", 1)
    s.plan({cars[0][1]: RED})
    s.go()
    s.train("--ход", "--на", at("12:10"))
    check("красный-проект: слияний нет — пропуск «срез не изменился», зов один", (1, "пропуск: срез не изменился"),
          (len(s.published_args()), (s.rows("train.skip") or [{"data": {}}])[-1]["data"].get("причина")))
    stub_select(s, "другая-проба")
    queue_report(s, commit(s.proj, "правка мимо красной"))
    s.train("--ход", "--на", at("12:15"))
    check("красный-проект: слияние мимо красной — пропуск «сдвиг не задел красные»",
          (1, "пропуск: сдвиг не задел красные"),
          (len(s.published_args()), (s.rows("train.skip") or [{"data": {}}])[-1]["data"].get("причина")))
    stub_select(s, "проба-икс|другая-проба")
    fix = commit(s.proj, "починка красной")
    queue_report(s, fix)
    s.plan({cars[0][1]: RELEASED})
    s.train("--ход", "--на", at("12:20"))
    check("красный-проект: слияние задело красную — едет с ним", (2, (fix, cars[0][1])),
          (len(s.published_args()), last_pair(s)))


def case_cut_judged_is_carried(root: Path) -> None:
    # Поломка, которую ловит: заход судит один срез, а везёт другой — красную чинит прямой коммит
    # после слияния только проекта, суд пускает ход по master, а в train.cut ложится слияние без починки.
    s, cars = cars_stand(root, "суд-и-ход", 1)
    s.plan({cars[0][1]: RED})
    s.go()
    stub_select(s, "проба-икс|другая-проба")
    queue_report(s, commit(s.proj, "слияние только проекта"))
    fix = commit(s.proj, "починка красной прямым коммитом")
    check("суд-и-ход: publish.sh после красных выберет master с починкой", f"{fix}|{cars[0][1]}", train_cut(s))
    s.plan({cars[0][1]: RELEASED})
    s.train("--ход", "--на", at("12:10"))
    check("суд-и-ход: ход везёт тот же срез, по которому пущен", (2, (fix, cars[0][1])),
          (len(s.published_args()), last_pair(s)))


TWIN = "harness/config/probe-mutations.yaml"


def put(repo: Path, text: str, message: str, path: str = TWIN) -> str:
    """Коммит файла в проект или пакет: место TWIN в обоих одно."""
    (repo / path).parent.mkdir(parents=True, exist_ok=True)
    (repo / path).write_text(text, encoding="utf-8")
    git(repo, "add", "--", path)
    return commit(repo, message)


def patched_red(root: Path, name: str, select: str = "проба-икс|другая-проба") -> tuple[Stand, str]:
    """26.12 до починки: заплата пакета без метки, красный ход на первом прицепе, затем прицеп 2 с меткой."""
    s, cars = cars_stand(root, name, 0)
    # Таблица уже в прошлом выпуске: сдвиг одной стороны обязан быть виден и тогда, когда другая стоит.
    released = {"срез_проекта": put(s.proj, "прежний", "таблица проекта"),
                "срез_пакета": put(s.pkg, "прежний", "таблица пакета")}
    s.journal_row({"состояние": "выпущен", "тег": "v0.1.1", "ворота": "зелёные", **released})
    put(s.pkg, "заплата", "Заплата руками", "USTANOVIT.sh")
    cars = add_cars(s, 1, 1)
    s.plan({cars[0][1]: RED})
    s.go()
    stub_select(s, select)
    # Судья красных читает дерево среза: заглушки обязаны лежать в коммите прицепа — и в пакете, как их
    # кладёт очередь, иначе пара несогласована.
    stub_gates(s, ("проба-икс",))
    shutil.copytree(s.proj / "scripts", s.pkg / "harness" / "scripts", symlinks=True)
    shutil.copytree(s.proj / "harness" / "config", s.pkg / "harness" / "config", dirs_exist_ok=True)
    for repo in (s.proj, s.pkg):
        git(repo, "add", "-A")
    return s, add_cars(s, 1, 2)[0][0]


def retry_pair(s: Stand, when: str = "12:10") -> tuple:
    """Срез, который взял следующий заход: train.cut или пропуск."""
    s.train("--ход", "--на", at(when))
    moves = max((s.rows("train.cut"), s.rows("train.skip")), key=lambda rows: rows[-1]["data"]["на"] if rows else "")
    return moves[-1]["data"].get("срез_проекта"), moves[-1]["data"].get("срез_пакета")


def case_red_fixed_by_direct_commit(root: Path) -> None:
    # 26.12, 11:22–12:31: заплата пакета сломала «мутации стоят», починка легла прямым коммитом в
    # проект и пакет без метки очереди. Срез брал проект по метке прошлого прицепа (без починки), а
    # пакет с починкой: красная осталась красной, и поезд час ждал чужого слияния.
    # Поломка, которую ловит: после красной срез не берёт master, согласованный с пакетом.
    s, label = patched_red(root, "починка-прямая")
    pkg = put(s.pkg, "починка", "Починка красной")
    fix = put(s.proj, "починка", "Починка красной")
    stub_gates(s, ("проба-икс",), чинит=fix)
    s.plan({pkg: RELEASED})
    refused = s.day().get("срез_проекта")
    s.train("--ход", "--на", at("12:10"))
    asked = [arg for call in select_calls(s) for arg in call if arg.endswith(f"..{fix}")]
    check("починка-прямая: связь с красной судится от среза отказа, а не от метки",
          (True, False), (f"{refused}..{fix}" in asked, f"{label}..{fix}" in asked))
    check("починка-прямая: следующий заход едет на починке — срез, выпуск, без пропусков",
          ((fix, pkg), 2, pkg, []), (last_pair(s), s.day().get("состояние"), s.day().get("срез_пакета"), skips(s)))
    check("починка-прямая: до хода красная проверена на срезе починки", [[["проба-икс"], fix, pkg]], gates_calls(s))

    k, _ = patched_red(root, "починка-не-помогла")
    pkg = put(k.pkg, "починка", "Починка красной")
    fix = put(k.proj, "починка", "Починка красной")
    pair = retry_pair(k)
    check("починка-не-помогла: красная жива — пропуск на срезе починки, хода нет",
          ((fix, pkg), [STILL_RED], 1), (pair, [r.get("причина") for r in skips(k)], len(k.published_args())))
    stub_select(k, "другая-проба")
    commit(k.proj, "Передача: смена")
    pair = retry_pair(k, "12:15")
    check("починка-не-помогла: сдвиг мимо красной — тот же срез, проверка не повторяется",
          ((fix, pkg), "пропуск: срез не изменился", 1),
          (pair, skips(k)[-1].get("причина"), len(gates_calls(k))))


def case_red_direct_commit_not_taken(root: Path) -> None:
    # Поломка, которую ловит: после красной master берётся без сверки с пакетом (посреди слияния
    # проект уже с веткой, а пакет без неё, или наоборот); без связи с красной; или вовсе без красной.
    a, label = patched_red(root, "проект-впереди")
    put(a.proj, "починка", "Слияние без пакета")
    head = git(a.pkg, "rev-parse", "HEAD").strip()
    check("проект-впереди: пакет без файла проекта — срез по метке", (label, head), retry_pair(a))

    b, label = patched_red(root, "пакет-впереди")
    pkg = put(b.pkg, "починка", "Починка пока только в пакете")
    commit(b.proj, "другой прямой коммит")
    check("пакет-впереди: проект без файла пакета — срез по метке", (label, pkg), retry_pair(b))

    c, label = patched_red(root, "мимо-красной", select="другая-проба")
    commit(c.proj, "прямой коммит мимо красной")
    head = git(c.pkg, "rev-parse", "HEAD").strip()
    check("мимо-красной: прямой коммит красной не задел — срез по метке", (label, head), retry_pair(c))

    # Пара отказа записана: срез двигает red_fixed. Посреди слияния проект уже с файлом, пакет ещё нет.
    f, cars = cars_stand(root, "пара-отказа-без-пакета", 1)
    f.plan({cars[0][1]: RED})
    f.go()
    stub_select(f, "проба-икс")
    put(f.proj, "починка", "Слияние, пакет ещё не записан")
    f.train("--ход", "--на", at("12:10"))
    check("пара-отказа-без-пакета: старый пакет с новым проектом не едет, срез прежний",
          (1, [cars[0]], f"{cars[0][0]}|{cars[0][1]}"),
          (len(f.published_args()), [(r.get("срез_проекта"), r.get("срез_пакета")) for r in skips(f)], train_cut(f)))

    e, cars = cars_stand(root, "назад-не-ходит", 1)
    e.plan({cars[0][1]: RED})
    e.go()
    stub_select(e, "проба-икс")
    newer = add_cars(e, 1, 2)[0]
    check("назад-не-ходит: срез отказа старше метки — срез по метке", newer, retry_pair(e))

    d, cars = cars_stand(root, "без-красной", 1)
    stub_select(d, "проба-икс")
    commit(d.proj, "прямой коммит без красной")
    d.go()
    check("без-красной: красного отказа не было — срез по метке", cars[-1], last_pair(d))


def case_red_fixed_in_package_only(root: Path) -> None:
    # Красную внесла заплата пакета, и чинит её правка там же: проект стоит, выбор по пустому сдвигу пуст.
    # Поломка, которую ловит: «сдвиг не задел красные» держит новый пакет до красное_держит_мин.
    s, cars = cars_stand(root, "починка-пакетом", 1)
    s.plan({cars[0][1]: RED})
    s.go()
    stub_select(s, "")
    s.train("--ход", "--на", at("12:10"))
    check("починка-пакетом: пакет прежний — пропуск", 1, len(s.published_args()))
    pkg = put(s.pkg, "починка", "Заплата отменена", "USTANOVIT.sh")
    s.plan({pkg: RELEASED})
    s.train("--ход", "--на", at("12:15"))
    check("починка-пакетом: новый пакет при том же проекте — едет", (2, (cars[0][0], pkg)),
          (len(s.published_args()), last_pair(s)))


def case_red_fixed_by_settings(root: Path) -> None:
    # 26.12, 16:36–16:50: красную чинил harness.conf, срез не менялся, и заходы писали «срез не изменился».
    # Поломка, которую ловит: правка настройки красных не перегоняет; одна правка перегоняет их каждый заход.
    s = red_day(root, "настройка-чинит")
    s.train("--ход", "--на", at("12:10"))
    check("настройка-чинит: конфиг прежний — пропуск", (1, "пропуск: срез не изменился"),
          (len(s.published_args()), skips(s)[-1].get("причина")))
    s.configured("12:12")
    s.plan({"head": RELEASED, s.p2: RELEASED})
    s.train("--ход", "--на", at("12:15"))
    check("настройка-чинит: конфиг изменён — тот же срез едет", (2, s.p2, 2),
          (len(s.published_args()), s.day().get("срез_пакета"), s.day().get("состояние")))

    m = red_day(root, "настройка-посреди-хода")
    m.configured("12:06")
    red_ended(m, at("12:08"))
    m.train("--ход", "--на", at("12:10"))
    check("настройка-посреди-хода: правка после начала, до конца хода — перегон", 2, len(m.published_args()))

    k, _ = patched_red(root, "настройка-не-помогла")
    k.train("--ход", "--на", at("12:10"))
    runs = []
    for changed, visit in (("12:12", "12:15"), (None, "12:20"), ("12:22", "12:25"), (None, "12:30")):
        if changed:
            k.configured(changed)
        k.train("--ход", "--на", at(visit))
        runs.append(len(gates_calls(k)))
    check("настройка-не-помогла: по одному перегону на правку, хода нет", ([2, 2, 3, 3], 1),
          (runs, len(k.published_args())))

    # Часы, переведённые назад, оставляют файл из будущего: он новее любого суда.
    w, _ = patched_red(root, "настройка-из-будущего")
    w.train("--ход", "--на", at("12:10"))
    w.configured("12:32")
    runs = []
    for visit in ("12:15", "12:20", "12:35", "12:40"):
        w.train("--ход", "--на", at(visit))
        runs.append(len(gates_calls(w)))
    check("настройка-из-будущего: перегона нет, пока время не пришло, потом один", [1, 1, 2, 2], runs)


def case_publish_output_cut_mid_letter(root: Path) -> None:
    # 26.12 14:29: вывод publish.sh оборвался посреди буквы, поезд упал UnicodeDecodeError после
    # отказа чек-листа: ни записи дня, ни вести, ни карточки, причина отказа не дошла и до лога.
    # Поломка, которую ловит: негодный байт вывода роняет ход.
    s = Stand(root, "обрыв-буквы")
    s.plan({"head": (refused := {"состояние": "чек-лист", "находки": ["замок 6г: код 1"], "печать": "ОТКАЗ: замок 6г",
                                 "байты": "d0bdd00a"}), s.p2: refused})
    code, out = s.go()
    check("обрыв-буквы: ход дошёл — код 0, день записан с причиной, вывод в логе",
          (0, "publish.sh: чек-лист — замок 6г: код 1", True),
          (code, s.day().get("причина"), "ОТКАЗ: замок 6г" in out))
    check("обрыв-буквы: владелец извещён, карточка заведена", (True, True),
          (any("замок 6г" in m for m in s.said()), any("release-train:refused" in a for a in s.alerts(1))))


def case_cars_stop_stays_cancelled(root: Path) -> None:
    # Ревью §6а, находка 2: отказ до зова писал в train.day HEAD, а тот же срез судится по
    # ограниченному срезу — при прицепах > N «тот же срез — не ехать» не срабатывал.
    # Поломка, которую ловит: «Поезд отменён» каждые 5 минут; отказ допуска пишется каждый заход.
    s, _ = cars_stand(root, "прицепы-стоп", 50)
    s.mark_said()
    s.say(at("11:30"), "Стоп", "830")
    for when in ("12:05", "12:10", "12:15"):
        s.train("--ход", "--на", at(when))
    check("прицепы-стоп: 50 прицепов, «Стоп» — один отказ, одна весть «отменён», зовов нет",
          (1, 1, 0), (len(s.rows("train.day")), len([m for m in s.said() if "отменён" in m]),
                      len(s.published_args())))


def case_cars_no_label_named(root: Path) -> None:
    # Ревью §6а, находка 4: меток очереди нет среди прицепов — ход везёт HEAD; это не молча. Пару
    # (master, HEAD) ход пишет сам: publish.sh замка очереди не берёт.
    # Поломка, которую ловит: ход без метки неотличим в журнале от хода с меткой; пары нет.
    s, _ = cars_stand(root, "прицепы-без-метки", 0)
    for i in range(30):
        commit(s.proj, f"правка руками {i}\n\nDev-Map: hr.hand{i:03d}")
        head = commit(s.pkg, f"пакет руками {i}")
    s.plan({head: RELEASED})
    s.go()
    cut = (cuts(s) or [{}])[-1]
    check("прицепы-без-метки: 30 прицепов без меток — HEAD, train.cut «без_метки: true» и пара (master, HEAD)",
          ([["--поезд", head]], True, head, git(s.proj, "rev-parse", "master")),
          (s.published_args(), cut.get("без_метки"), cut.get("срез_пакета"), cut.get("срез_проекта")))
    t, _ = cars_stand(root, "прицепы-с-меткой", 30)
    t.go()
    check("прицепы-с-меткой: метка есть — «без_метки: false»", False, (cuts(t) or [{}])[-1].get("без_метки"))


def case_cars_overload_edges(root: Path) -> None:
    # Края перегруза: ровно 3N — не перегруз (новый поезд ждёт занятую очередь), 3N+1 — перегруз.
    # Поломка, которую ловит: порог перегруза N или 3N−1 вместо 3N (мутация M5 круга 1 выжила).
    s, _ = cars_stand(root, "прицепы-края", 1)
    s.go()
    busy_queue(s)
    add_cars(s, 60, 2)
    s.train("--ход", "--на", at("12:10"))
    check("прицепы-края: 60 = 3N, очередь занята — ждёт, вести нет", (1, 0), (len(s.published_args()), len(alarms(s))))
    add_cars(s, 1, 62)
    s.train("--ход", "--на", at("12:15"))
    check("прицепы-края: 61 > 3N — едет без паузы, весть «отстаёт на 61»", (2, 1, True),
          (len(s.published_args()), len(alarms(s)), bool(alarms(s)) and "отстаёт на 61" in alarms(s)[0]))
    check("прицепы-края: срез — 20-й прицеп после выпущенного", "v0.2.21", s.day().get("тег"))


# ── поезд сам пишет запись «Что нового» — в выпуск, не в пакет ─────────────────────────────────
# Простой 04.12 16:00–18:4x и 05.12 00:3x: замок 6в отказывал «запись … уже выходила», запись
# нового номера писала смена руками. Теперь её пишет поезд. Простой 06.12 с 10:50: запись поезд
# коммитил в пакет под замком очереди слияния, а очередь при ~20 заявках не пустеет — ход
# отказывал «очередь слияния занята» каждые 5 минут. Запись едет файлом в доводе publish.sh
# (--заметки-поезда), пакет поезд не трогает и замка очереди не берёт.
NOTES_TASKS = ("hr.fix", "hr.feat", "hr.evo-sample-35-x", "hr.jargon")


def notes_stand(root: Path, name: str, dev_map: str = NOTES_DEV_MAP, tasks: tuple[str, ...] = NOTES_TASKS,
                **kw) -> Stand:
    """Прошлый выпуск v0.1.0 с записью «Выпуск 0.1.0» в срезе P0; за ним четыре задачи карты."""
    s = Stand(root, name, package_after=False, notes=kw.pop("notes", RELEASED_NOTES), **kw)
    (s.proj / "dev-map.yaml").write_text(dev_map, encoding="utf-8")
    for task in tasks:
        s.add_slice(task)
    return s


def judged(text: str, released: str) -> list:
    """Суд замка 6в над верхней записью — тот же модуль, что у check-release-notes.py."""
    sys.path.insert(0, str(LIB))
    import release_notes
    return release_notes.отказы(text, {h for h, _ in release_notes.записи(released)})


def notes_calls(s: Stand) -> list[tuple[list[str], str | None]]:
    """(доводы, текст файла заметок) каждого зова publish.sh, взявшего замок поезда."""
    return [(c["доводы"], c.get("заметки")) for c in s.publish_calls() if c["замок"] == "взял"]


def sent_notes(s: Stand) -> str:
    """Текст файла заметок последнего зова; файла нет — пусто."""
    calls = notes_calls(s)
    return (calls[-1][1] or "") if calls else ""


def headings(text: str) -> list[str]:
    return [line[3:] for line in text.splitlines() if line.startswith("## ")]


def untouched(s: Stand, before: str) -> tuple[str, str]:
    """(HEAD пакета, его незакоммиченное) — поезд не коммитит и не пишет файл в пакет."""
    return git(s.pkg, "rev-parse", "HEAD"), git(s.pkg, "status", "--porcelain")


def case_notes_drafted(root: Path) -> None:
    # Поломка, которую ловит: поезд везёт пакет без новой записи (замок 6в стоит часами);
    # запись без номера или с чужим; жаргон и письма копий списком; запись коммитится в пакет.
    s = notes_stand(root, "заметки-черновик")
    before = git(s.pkg, "rev-parse", "HEAD")
    s.go()
    text = sent_notes(s)
    top = text.split("\n## ")[1] if "\n## " in text else ""
    check("заметки-черновик: пакет не тронут — ни коммита, ни правки файла", (before, ""), untouched(s, before))
    check("заметки-черновик: publish.sh зван на срезе захода с файлом заметок",
          [["--поезд", before, "--заметки-поезда"]], [a[:3] for a, _ in notes_calls(s)])
    check("заметки-черновик: верхняя запись — «2026-11-18 — Выпуск 0.1.1»", True,
          top.startswith("2026-11-18 — Выпуск 0.1.1"))
    check("заметки-черновик: замок 6в запись пускает", [], judged(text, RELEASED_NOTES))
    sections = top.split("### ")
    fixed = next((p for p in sections if p.startswith("Исправлено")), "")
    added = next((p for p in sections if p.startswith("Добавлено")), "")
    check("заметки-черновик: починка — в «Исправлено», разработка — в «Добавлено»", (True, True),
          ("Панель не теряет кнопку режима" in fixed, "Поезд сам пишет запись о выпуске" in added))
    check("заметки-черновик: письмо копии и жаргон — не пунктами, а одной строкой о внутренней работе",
          (False, False, 1), ("? от sample-35" in top, "dev-map" in top, top.count("внутренняя работа")))
    check("заметки-черновик: «для вас» называет задачи выпуска, а не их число", (True, None),
          ("- Главное в выпуске: Панель не теряет кнопку режима; Поезд сам пишет запись о выпуске." in top,
           re.search(r"\d+ правок|собран поездом|служебных правок", top)))
    check("заметки-черновик: прошлая запись цела под новой", True, "## 2026-11-17 — Выпуск 0.1.0" in text)


def case_release_message_single(root: Path) -> None:
    # Дефект 10.12 19:48–19:49: на выпуск v0.20.0 владельцу ушли две вести — список id от поезда
    # и «Что нового» руками смены. Владелец: «это разве не одно и тоже?», «мне надо там тоже по
    # человечески». Поломка, которую ловит: весть без «Что нового» (смена допишет вторую);
    # хвост проверки номерами карточек, а не названиями; две вести на выпуск.
    s = notes_stand(root, "весть-одна")
    s.plan({git(s.pkg, "rev-parse", "HEAD"): RELEASED})
    s.go()
    msgs = s.messages()
    text = msgs[0] if msgs else ""
    check("весть-одна: на выпуск ровно одна весть", 1, len(msgs))
    check("весть-одна: в ней «Что нового» — пункты записи выпуска", True,
          has(text, "Что нового", "Панель не теряет кнопку режима", "Поезд сам пишет запись о выпуске"))
    check("весть-одна: хвост — сколько ждёт проверки, названиями", True,
          has(text, "Ждут твоей проверки: 4", "и ещё 2"))
    check("весть-одна: ни одного номера карточки вида hr.xxx", [], re.findall(r"\bhr\.[a-z-]+", text))
    # Слово владельца 20:16: «в одном месте делалось то что дублируется» — весть о выпуске шлёт
    # один зов в коде; разбор — по тексту механизма, пустой разбор = провал.
    senders = re.findall(r"say\(ctx, f\"Выпуск ", TRAIN.read_text(encoding="utf-8"))
    check("весть-одна: в поезде ровно один зов вести о выпуске", 1, len(senders))


def case_release_message_limit(root: Path) -> None:
    # Поломка, которую ловит: «Что нового» длинным выпуском перерастает предел сторожа канала
    # (1200 знаков) — tg_send.sh весть отменяет, и владелец не узнаёт о выпуске вовсе.
    s = Stand(root, "весть-предел", package_after=False, notes=RELEASED_NOTES)
    rows = [f'      - {{id: hr.long-{n:02d}, status: test, title: "Длинное название задачи номер {n:02d}'
            f' о том, как поезд везёт выпуск владельцу", глубина: {{характер: разработка}}}}' for n in range(30)]
    (s.proj / "dev-map.yaml").write_text("lines:\n  - id: harness\n    tasks:\n" + "\n".join(rows) + "\n",
                                         encoding="utf-8")
    for n in range(30):
        s.add_slice(f"hr.long-{n:02d}")
    s.plan({git(s.pkg, "rev-parse", "HEAD"): RELEASED})
    s.go()
    msgs = s.messages()
    text = msgs[0] if msgs else ""
    check("весть-предел: одна весть, в ней «Что нового», не длиннее 1200 знаков", (1, True, True),
          (len(msgs), "Что нового" in text, 0 < len(text) <= 1200))
    # Ревью П2: обрезка с конца срезала хвост «Ждут твоей проверки» — оглашение непроверенного
    # (И-4) пропадало молча. Поломка, которую ловит: хвост проверки срезан или обрублен; счёт в
    # нём не 30; «Что нового» обрублен посреди названия, а не урезан пунктами с «и ещё».
    # Заглушка канала склеивает переводы строк в пробелы — разбор по словам, не по «\n».
    news, _, tail = text.partition("Ждут твоей проверки: ")
    shown = len(re.findall(r"Длинное название задачи номер \d\d о том, как поезд везёт выпуск владельцу", tail))
    more = re.search(r" и ещё (\d+)\.\s*$", tail)
    check("весть-предел: хвост «Ждут твоей проверки: 30 — …» цел, названо + «и ещё K» = 30",
          (True, True, 30), (tail.startswith("30 — "), text.rstrip().endswith("."),
                             shown + (int(more.group(1)) if more else 0)))
    check("весть-предел: ни одного обрубленного названия — каждое начатое дописано до конца",
          text.count("Длинное название"), text.count("выпуск владельцу"))
    check("весть-предел: «Что нового» урезан пунктами — в нём «и ещё»", True,
          "Что нового" in news and " и ещё " in news.partition("Что нового")[2])


def case_release_message_green_slice(root: Path) -> None:
    # Ревью П1: выпуск на ПРОШЛОМ зелёном срезе называл в «Ждут твоей проверки» задачи СВЕЖЕГО
    # (красного) среза — состав считался по prev..голова, а уехал зелёный срез. Поломка, которую
    # ловит: хвост проверки по свежему срезу; хвост без задачи, которая уехала зелёным срезом.
    s = Stand(root, "весть-зелёный", dev_map=(
        "lines:\n  - id: harness\n    tasks:\n"
        "      - {id: hr.a, status: test, title: задача зелёного среза}\n"
        "      - {id: hr.b, status: test, title: задача красного среза}\n"))
    s.green_slice(s.p1, s.s1)
    s.plan({"head": {"состояние": "красный выбор", "красные": "проба-икс"},
            s.p2: {"состояние": "красный выбор", "красные": "проба-икс"},
            s.p1: {"состояние": "выпущен", "тег": "v0.2.0"}})
    s.go()
    msgs = s.said()
    text = msgs[0] if msgs else ""
    check("весть-зелёный: выпуск на срезе P1, одна весть", ([["--поезд", s.p2], ["--поезд", s.p1]], 1),
          (s.published_args(), len(msgs)))
    check("весть-зелёный: ждёт проверки задача зелёного среза, задачи красного среза в вести нет",
          (True, False), ("Ждут твоей проверки: 1 — задача зелёного среза" in text, "задача красного среза" in text))


# Дефект 22.12: v0.23.11 назвал владельцу «Исправлено» карточку в plan — её метка стояла на коммите
# с одной правкой передачи, кода в выпуске не было. Новость — карточка, законченная на СРЕЗЕ.
UNFINISHED_DEV_MAP = NOTES_DEV_MAP + """      - {id: hr.doc-only, status: plan, title: "Лимиты мерить живьём", глубина: {характер: починка}}
      - {id: hr.half, status: wip, title: "Половина кода уехала", глубина: {характер: разработка}}
"""


def doc_slice(s: Stand, task: str) -> None:
    """Срез, где метка карточки стоит на коммите только с документом."""
    (s.proj / "handover.md").write_text(f"передача: {task}\n", encoding="utf-8")
    s.add_slice(task)


def case_news_only_finished(root: Path) -> None:
    # Поломка, которую ловит: состав берётся из меток, статус не смотрится — plan и wip в «Что
    # нового», в «Ждут твоей проверки» или в счёте служебных; статус читается из рабочего файла, а
    # не со среза (карточка закрыта после среза — выпуск её не вёз); метка со списком id через
    # запятую теряет законченную карточку.
    s = Stand(root, "новость-законченное", package_after=False, notes=RELEASED_NOTES)
    live = s.proj / "dev-map.yaml"
    live.write_text(UNFINISHED_DEV_MAP, encoding="utf-8")
    doc_slice(s, "hr.doc-only")
    s.add_slice("hr.half")
    s.add_slice("hr.fix, hr.feat")
    live.write_text(UNFINISHED_DEV_MAP.replace("status: plan", "status: test").replace("status: wip", "status: test"),
                    encoding="utf-8")
    s.plan({git(s.pkg, "rev-parse", "HEAD"): RELEASED})
    s.go()
    notes, text = sent_notes(s), (s.said() or [""])[0]
    check("новость-законченное: законченные названы и в записи, и в вести", (True, True),
          tuple(has(t, "Панель не теряет кнопку режима", "Поезд сам пишет запись о выпуске") for t in (notes, text)))
    check("новость-законченное: plan и wip не названы ни в записи, ни в вести", [],
          [w for w in ("Лимиты мерить живьём", "Половина кода уехала") for t in (notes, text) if w in t])
    check("новость-законченное: и не сосчитаны — служебных нет, ждут проверки 2, в журнале 2 задачи", (False, True, 2),
          ("внутренняя работа" in notes + text, "Ждут твоей проверки: 2 — " in text, s.day().get("задач")))


def case_news_nothing_finished(root: Path) -> None:
    # Поломка, которую ловит: законченных карточек нет — запись пустая, замок 6в отказывает и поезд
    # стоит; или модель всё равно пишет новость по заголовкам незаконченной работы.
    s = model_stand(root, "новость-пусто", {"ответ": GOOD_ANSWER}, UNFINISHED_DEV_MAP, ("hr.doc-only",), "hr.half")
    s.plan({git(s.pkg, "rev-parse", "HEAD"): RELEASED})
    s.go()
    notes, text = sent_notes(s), (s.said() or [""])[0]
    check("новость-пусто: замок 6в запись пускает, она новая", ([], "2026-11-18 — Выпуск 0.1.1"),
          (judged(notes, RELEASED_NOTES), (headings(notes) or [""])[0]))
    check("новость-пусто: выпуск ушёл, владельцу ни слова, в журнале — выпуск без вести", (1, [], 2, 0, False),
          (len(notes_calls(s)), s.said(), s.day().get("состояние"), s.day().get("задач"), s.day().get("весть")))
    check("новость-пусто: ни названия незаконченного, ни зова модели", ([], 0),
          ([w for w in ("Лимиты мерить живьём", "Половина кода уехала") if w in notes + text], len(model_calls(s))))


PARTS_DEV_MAP = """lines:
  - id: harness
    tasks:
      - id: hr.half
        status: wip
        title: "Половина кода уехала"
        checklist:
          - {label: "scripts/a.py, было раньше", done: true, summary: "Давно готовая часть."}
          - {label: "scripts/b.py", done: false, summary: "Ночная починка карты не возвращает старые статусы."}
          - {label: "scripts/c.py без слов для человека", done: false}
"""


def case_news_parts(root: Path) -> None:
    # Выпуски 24.12 везли готовые части больших карточек, а владельцу говорили «0 задач»: карточка в
    # работе не считалась вовсе. Поломка, которую ловит: выпуск с готовой частью молчит или зовётся
    # «0 задач»; часть, готовая до прошлого выпуска, объявлена снова; пункт без summary попал в новости.
    s = Stand(root, "новость-части", package_after=False, notes=RELEASED_NOTES, dev_map=PARTS_DEV_MAP)
    (s.proj / "dev-map.yaml").write_text(PARTS_DEV_MAP.replace("done: false", "done: true"), encoding="utf-8")
    s.add_slice("hr.half")
    s.plan({git(s.pkg, "rev-parse", "HEAD"): RELEASED})
    s.go()
    notes, text = sent_notes(s), (s.said() or [""])[0]
    check("новость-части: весть о готовой части идёт, счёта задач и частей в ней нет", (True, None),
          (text.startswith("Выпуск v0.2.0 вышел."), re.search(r"\d+ задач|частей", text)))
    check("новость-части: часть названа в записи и в вести", (True, True),
          tuple("Ночная починка карты не возвращает старые статусы" in t for t in (notes, text)))
    check("новость-части: прежняя часть и пункт без слов для человека не названы", [],
          [w for w in ("Давно готовая", "без слов для человека") if w in notes + text])
    check("новость-части: журнал — задач 0, частей 1, весть есть", (0, 1, True),
          tuple(s.day().get(k) for k in ("задач", "частей", "весть")))


LATER_DEV_MAP = """lines:
  - id: harness
    tasks:
      - {id: hr.coded, status: wip, title: "Помощник не отправляет код сам"}
      - {id: hr.paper, status: wip, title: "Письмо без кода"}
      - {id: hr.weeded, status: wip, title: "Дубль другой карточки"}
      - {id: hr.alarm, status: wip, title: "Погасшая тревога", завёл: scripts/alert-task.py}
"""


def case_news_closed_later(root: Path) -> None:
    # 24.12 код уехал выпуском, пока карточка была в работе, а закрыл её позже коммит карты с чужой
    # меткой: ни один выпуск её не назвал. Поломка, которую ловит: закрытая позже карточка не
    # сосчитана; за новость сошли карточка без кода, дубль из уборки карты и погасшая тревога.
    s = Stand(root, "новость-закрыта-позже", package_after=False, notes=RELEASED_NOTES, dev_map=LATER_DEV_MAP)
    (s.proj / "код.txt").write_text("код\n", encoding="utf-8")
    _, first = s.add_slice("hr.coded, hr.weeded, hr.alarm")
    s.plan({first: RELEASED})
    s.go()
    check("новость-закрыта-позже: пока карточки в работе, выпуск молчит", (2, []), (s.day().get("состояние"), s.said()))
    (s.proj / "dev-map.yaml").write_text(
        LATER_DEV_MAP.replace("status: wip", "status: test").replace("{id: hr.weeded,", "{id: hr.weeded, closed_reason: дубль,"),
        encoding="utf-8")
    _, second = s.add_slice("hr.map-keeper")
    s.plan({first: RELEASED, second: RELEASED3})
    s.go(day="2026-11-19")
    text = (s.said() or [""])[0]
    check("новость-закрыта-позже: названа одна карточка — с кодом", (True, True, []),
          (text.startswith("Выпуск v0.3.0 вышел."), "Помощник не отправляет код сам" in text,
           [w for w in ("Письмо без кода", "Дубль другой", "Погасшая тревога") if w in text]))


def case_news_restart_answered(root: Path) -> None:
    # Поломка, которую ловит: владелец сказал «перезапусти поезд», новостей в выпуске нет, и ход молчит.
    s = GuardStand(root, "новость-перезапуск", dev_map=re.sub("status: (test|done)", "status: wip", DEV_MAP))
    s.plan({"head": RELEASED, s.p2: RELEASED})
    stopped_day(s)
    restart(s, "13:50", "951")
    mark = len(s.messages())
    s.train("--ход", "--на", at("14:00"))
    check("новость-перезапуск: на слово владельца ответ есть и без новостей", True,
          any(m.startswith("Выпуск v0.2.0 вышел.") for m in s.messages()[mark:]))


def case_news_shift_unfinished(root: Path) -> None:
    # Поломка, которую ловит: к записи смены дописывается слитое позже без суда статуса.
    s = Stand(root, "новость-смена", package_after=False, notes=RELEASED_NOTES)
    (s.proj / "dev-map.yaml").write_text(UNFINISHED_DEV_MAP, encoding="utf-8")
    entry = ("## 2026-11-18 — Выпуск 0.1.1: запись смены\n\n### Исправлено\n\n- Своими словами\n\n"
             "### Что изменилось для вас\n\n- Ничего делать не нужно\n\n")
    (s.pkg / NOTES).write_text(RELEASED_NOTES.replace("## 2026-11-17", entry + "## 2026-11-17", 1), encoding="utf-8")
    git(s.pkg, "add", "-A")
    commit(s.pkg, "Что нового: запись смены")
    later_slice(s, "hr.doc-only", 1)
    later_slice(s, "hr.fix", 2)
    s.go()
    notes = sent_notes(s)
    check("новость-смена: дописано законченное, незаконченного нет", (True, False),
          ("Панель не теряет кнопку режима" in notes, "Лимиты мерить живьём" in notes))


def case_news_shift_only(root: Path) -> None:
    # Поломка, которую ловит: законченных карточек нет, и запись, написанная сменой, до владельца не дошла.
    s = Stand(root, "новость-слова-смены", package_after=False, notes=RELEASED_NOTES)
    entry = ("## 2026-11-18 — Выпуск 0.1.1: запись смены\n\n### Исправлено\n\n- Своими словами\n\n"
             "### Что изменилось для вас\n\n- Ничего делать не нужно.\n\n")
    (s.pkg / NOTES).write_text(RELEASED_NOTES.replace("## 2026-11-17", entry + "## 2026-11-17", 1), encoding="utf-8")
    git(s.pkg, "add", "-A")
    s.add_slice("hr.nothing")
    s.plan({git(s.pkg, "rev-parse", "HEAD"): RELEASED})
    s.go()
    check("новость-слова-смены: весть с её словами ушла", True, any("Своими словами" in m for m in s.said()))


def case_waiting_same_titles(root: Path) -> None:
    # Ревью П3: у двух карточек одно название — sections его не повторяет, а «и ещё» считалось от
    # числа карточек и завышалось. K = (исправлено + добавлено − показанные) + служебные.
    # Поломка, которую ловит: «и ещё» от len(ids); служебные выпали из «ещё».
    sys.path.insert(0, str(LIB))
    import release_draft
    tasks = {"a": {"id": "a", "title": "Икс"}, "b": {"id": "b", "title": "Икс"},
             "c": {"id": "c", "title": "Игрек"}, "d": {"id": "d", "title": "Зет"},
             "e": {"id": "e", "title": "Дубль-вэ"}}
    check("ждут-одинаковые: 5 карточек, 4 названия, показано 3 — «и ещё 1»",
          "5 — Икс; Игрек; Зет и ещё 1", release_draft.waiting(list("abcde"), tasks, 3))
    check("ждут-одинаковые: служебная (нет в карте) входит в «ещё»",
          "6 — Икс; Игрек; Зет и ещё 2", release_draft.waiting([*"abcde", "x"], tasks, 3))
    check("ждут-одинаковые: все названия показаны — без «и ещё»",
          "2 — Икс", release_draft.waiting(["a", "b"], tasks, 3))


def case_notes_queue_busy_no_wait(root: Path) -> None:
    # Простой 06.12 с 10:50: запись ждала замок очереди слияния 120 с и отказывала «очередь
    # слияния занята» — при вечно занятой очереди поезд не ехал вовсе.
    # Поломка, которую ловит: ход берёт merge-queue.lock (ждёт и отказывает) или коммитит в пакет.
    s = notes_stand(root, "заметки-очередь-занята")
    before = git(s.pkg, "rev-parse", "HEAD")
    with open(s.logs / "merge-queue.lock", "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        started = time.monotonic()
        code, out = s.go()
        seconds = time.monotonic() - started
    check("заметки-очередь-занята: замок очереди держат — ход доехал до publish.sh, не ждал",
          (0, 1, False, True), (code, len(notes_calls(s)), "очередь слияния занята" in out + refusal(s),
                                seconds < 30))
    check("заметки-очередь-занята: пакет не тронут, запись — в файле довода",
          (before, "", True), (*untouched(s, before), sent_notes(s).startswith("# Что нового")))


PUBLISHED_OLDER = """# Что нового

## 2026-11-16 — Выпуск 0.0.9: старый выпуск

### Добавлено

- Старое.

### Что изменилось для вас

- Ничего.
"""
TRAIN_ENTRY_PUBLISHED = """## 2026-11-17 — Выпуск 0.1.0

### Добавлено

- Запись поезда, вышедшая только в сборке.

### Что изменилось для вас

- Выпуск собран поездом: 1 правок, перечисленных выше.

"""


def published_stand(root: Path, name: str, package_notes: str, published: str) -> Stand:
    """Стенд заметок со сборкой: ЧТО-НОВОГО.md опубликован на теге v0.1.0 сборки (PUBLIC_BUILD_DIR
    ручек), пакет его записи поезда не несёт."""
    s = notes_stand(root, name, notes=package_notes)
    build = s.yard / "сборка"
    build.mkdir()
    git(build, "init", "-q", "-b", "master")
    (build / NOTES).write_text(published, encoding="utf-8")
    git(build, "add", "-A")
    commit(build, "версия v0.1.0")
    git(build, "tag", "v0.1.0")
    s.knobs["PUBLIC_BUILD_DIR"] = str(build)
    return s


def case_release_message_published(root: Path) -> None:
    # Выпуск v0.27.0: запись исправили, пока шли ворота, опубликовали исправленную, а владельцу ушёл
    # черновик из памяти хода. Поломка, которую ловит: весть не из опубликованного тега — на свежем
    # срезе или на прошлом зелёном; без новостей в опубликованной записи весть всё равно идёт по памяти.
    fixed = TRAIN_ENTRY_PUBLISHED.replace("Выпуск 0.1.0", "Выпуск 0.2.0")
    line = "Исправленная после хода строка."
    text = "# Что нового\n\n" + re.sub(r"(?m)^- .*$", f"- {line}", fixed)
    for name, green in (("свежий", False), ("зелёный", True)):
        s = published_stand(root, f"весть-тег-{name}", PUBLISHED_OLDER, PUBLISHED_OLDER)
        head = git(s.pkg, "rev-parse", "HEAD")
        out = {**RELEASED, "тег": "v0.2.0", "опубликовал": {"сборка": s.knobs["PUBLIC_BUILD_DIR"], "файл": NOTES, "текст": text}}
        if green:
            green_head = git(s.pkg, "rev-parse", "HEAD~1")
            s.green_slice(green_head, json.loads((s.logs / "stub-slices.json").read_text(encoding="utf-8"))[green_head])
            s.plan({head: RED, green_head: out})
        else:
            s.plan({head: out})
        s.go()
        said = "".join(s.said()).partition("Ждут твоей проверки")[0]
        check(f"весть-тег ({name}): владельцу — опубликованная запись, а не память хода", (True, False),
              (line in said, "Панель не теряет кнопку режима" in said))


def case_notes_copy_names(root: Path) -> None:
    # Поломка, которую ловит: имя чужой установки, записанное по-русски, в другом порядке слов и в
    # падеже, проходит в публичную запись — образец знает только «имя-копии» латиницей.
    dev_map = NOTES_DEV_MAP + (
        '      - {id: hr.n1, status: test, title: "Письма от Верблюда доходят", завёл: смена}\n'
        '      - {id: hr.n2, status: test, title: "Выкат verblud-crm не виснет", завёл: смена}\n'
        '      - {id: hr.n3, status: test, title: "Сервер видит обновление", завёл: смена}\n')
    s = notes_stand(root, "заметки-имена-копий", dev_map=dev_map, tasks=(*NOTES_TASKS, "hr.n1", "hr.n2", "hr.n3"))
    servers = s.yard / "net" / "серверы"
    servers.mkdir(parents=True)
    (servers / "verblud-crm.md").write_text("копия\n", encoding="utf-8")
    with open(s.harness, "a", encoding="utf-8") as fh:
        fh.write(f'EVOLUTION_DIR="{servers.parent}"\n')
    s.go()
    text = sent_notes(s)
    check("заметки-имена-копий: ни по-русски, ни латиницей; прочее название цело", (False, False, True),
          ("Верблюд" in text, "verblud" in text, "Сервер видит обновление" in text))


def case_notes_published_history_kept(root: Path) -> None:
    # Запись поезда больше не ложится в пакет: история выпусков живёт в опубликованном файле.
    # Поломка, которую ловит: база текста — файл пакета (вышедшая запись поезда 0.1.0 пропала бы
    # из публичного файла); вышедшая запись смены, перенумерованная выпуском, принята за новую.
    s = published_stand(root, "заметки-история", PUBLISHED_OLDER,
                        PUBLISHED_OLDER.replace("## 2026-11-16", TRAIN_ENTRY_PUBLISHED + "## 2026-11-16", 1))
    s.go()
    check("заметки-история: текст = опубликованная история + новая верхняя запись",
          ["2026-11-18 — Выпуск 0.1.1", "2026-11-17 — Выпуск 0.1.0", "2026-11-16 — Выпуск 0.0.9: старый выпуск"],
          headings(sent_notes(s)))
    shift = PUBLISHED_OLDER.replace("## 2026-11-16", "## 2026-11-17 — Выпуск 0.0.10: запись смены\n\n"
                                    "### Добавлено\n\n- Своё.\n\n### Что изменилось для вас\n\n- Своё.\n\n## 2026-11-16", 1)
    t = published_stand(root, "заметки-история-смена", shift,
                        shift.replace("Выпуск 0.0.10: запись смены", "Выпуск 0.1.0: запись смены", 1))
    t.go()
    check("заметки-история-смена: вышедшая запись смены (номер дал выпуск) не новая — запись поезда сверху",
          ["2026-11-18 — Выпуск 0.1.1", "2026-11-17 — Выпуск 0.1.0: запись смены",
           "2026-11-16 — Выпуск 0.0.9: старый выпуск"], headings(sent_notes(t)))



# ── переписанная история «Что нового» ─────────────────────────────────────────────────────────
# Слово владельца 09.12 и 10.12: в опубликованном файле цитаты и названия карточек — историю
# переписать человеческим языком. Носитель — файл истории в проекте; поезд заменяет им старые
# записи базы, новее истории — не трогает.
HISTORY_CONST = re.compile(r'^NOTES_HISTORY\s*=\s*"([^"]+)"', re.MULTILINE)
RELEASE_NUMBER = re.compile(r"^\d{4}-\d{2}-\d{2} — Выпуск ([0-9]+(?:\.[0-9]+)+)\b")
LONG_QUOTE = re.compile(r"«([^«»]+)»|\"([^\"\n]+)\"|„([^„“\n]+)“")
PUBLISHED_WITH_UNNUMBERED = """# Что нового

## 2026-11-17 — Выпуск 0.1.0

### Добавлено

- Запись поезда, вышедшая только в сборке.

### Что изменилось для вас

- Выпуск собран поездом.

## 2026-11-16 — Выпуск 0.0.10: десятый патч новее девятого

### Добавлено

- Цело: десятый патч.

### Что изменилось для вас

- Ничего.

## 2026-11-16 — Выпуск 0.0.9: старый выпуск

### Добавлено

- Старое девятое.

### Что изменилось для вас

- Ничего.

## 2026-11-15 — Выпуск 0.0.8: ещё старее

### Исправлено

- Старое восьмое.

### Что изменилось для вас

- Ничего.

## 2026-11-10 — первые шаги

### Добавлено

- Старое без номера.

### Что изменилось для вас

- Ничего.
"""
REWRITTEN_HISTORY = """## 2026-11-16 — Выпуск 0.0.9: панель запоминает выбранный режим

### Исправлено

- Переписанное девятое.

### Что изменилось для вас

- Ничего делать не нужно.

## 2026-11-15 — Выпуск 0.0.8: бот отвечает быстрее

### Добавлено

- Переписанное восьмое.

### Что изменилось для вас

- Ничего делать не нужно.
"""


def history_path() -> str:
    """Путь файла истории из кода поезда: константа NOTES_HISTORY; её нет — пусто (провал)."""
    found = HISTORY_CONST.search(TRAIN.read_text(encoding="utf-8")) if TRAIN.exists() else None
    return found.group(1) if found else ""


def version_key(number: str) -> tuple[int, ...]:
    return tuple(int(part) for part in number.split("."))


def case_notes_history_replaces(root: Path) -> None:
    # Поломка, которую ловит: поезд не читает файл истории (старые записи с цитатами едут дальше);
    # заменяет только записи с номером, оставляя записи без номера; съедает запись новее истории
    # (0.1.0); сравнивает номера строкой; кладёт новую запись не сверху.
    s = published_stand(root, "заметки-история-переписана", PUBLISHED_OLDER, PUBLISHED_WITH_UNNUMBERED)
    rel = history_path()
    check("история-переписана: путь файла истории — константа NOTES_HISTORY в коде поезда", True, bool(rel))
    if rel:
        (s.proj / rel).parent.mkdir(parents=True, exist_ok=True)
        (s.proj / rel).write_text(REWRITTEN_HISTORY, encoding="utf-8")
    s.go()
    text = sent_notes(s)
    titles = headings(text)
    check("история-переписана: новая 0.1.1 сверху, 0.1.0 цела, 0.0.9 и 0.0.8 — из истории, без номера — нет",
          [True, "2026-11-17 — Выпуск 0.1.0", "2026-11-16 — Выпуск 0.0.10: десятый патч новее девятого",
           "2026-11-16 — Выпуск 0.0.9: панель запоминает выбранный режим",
           "2026-11-15 — Выпуск 0.0.8: бот отвечает быстрее"],
          [bool(titles) and titles[0].startswith("2026-11-18 — Выпуск 0.1.1"), *titles[1:]])
    check("история-переписана: пункты истории на месте, старых нет, пункт 0.1.0 цел",
          (True, True, [], True, True),
          ("Переписанное девятое." in text, "Переписанное восьмое." in text,
           [old for old in ("Старое девятое.", "Старое восьмое.", "Старое без номера.") if old in text],
           "Запись поезда, вышедшая только в сборке." in text and "Цело: десятый патч." in text, text.startswith("# Что нового")))


def case_notes_history_top_released(root: Path) -> None:
    # Опубликованный файл уже с заголовками истории, а верхняя запись пакета — старая запись смены с
    # прежним заголовком, номер не выше наибольшего в истории. Поломка, которую ловит: поезд не находит её
    # среди вышедших, перенумеровывает и публикует сверху повторно.
    s = published_stand(root, "заметки-история-верх-вышла", PUBLISHED_OLDER, "# Что нового\n\n" + REWRITTEN_HISTORY)
    rel = history_path()
    if rel:
        (s.proj / rel).parent.mkdir(parents=True, exist_ok=True)
        (s.proj / rel).write_text(REWRITTEN_HISTORY, encoding="utf-8")
    s.go()
    text = sent_notes(s)
    check("история-верх-вышла: старая запись смены не опубликована повторно, история цела",
          (False, True), ("- Старое.\n" in text, "2026-11-16 — Выпуск 0.0.9: панель запоминает выбранный режим" in headings(text)))


def case_notes_history_absent(root: Path) -> None:
    # Контроль: файла истории нет — текст прежний (опубликованный + новая запись), байт в байт
    # ниже новой записи. Поломка, которую ловит: поезд без файла истории роняет записи без номера
    # или ломает базу.
    s = published_stand(root, "заметки-история-нет", PUBLISHED_OLDER, PUBLISHED_WITH_UNNUMBERED)
    s.go()
    text = sent_notes(s)
    titles = headings(text)
    check("история-нет: опубликованные записи все на месте под новой 0.1.1",
          [True, "2026-11-17 — Выпуск 0.1.0", "2026-11-16 — Выпуск 0.0.10: десятый патч новее девятого",
           "2026-11-16 — Выпуск 0.0.9: старый выпуск",
           "2026-11-15 — Выпуск 0.0.8: ещё старее", "2026-11-10 — первые шаги"],
          [bool(titles) and titles[0].startswith("2026-11-18 — Выпуск 0.1.1"), *titles[1:]])
    tail = PUBLISHED_WITH_UNNUMBERED[PUBLISHED_WITH_UNNUMBERED.index("## 2026-11-17"):]
    check("история-нет: ниже новой записи — опубликованный текст байт в байт", True, text.endswith(tail))


def history_items(entry_text: str) -> list[str]:
    """Пункты записи целиком: строка «- …» вместе со строками-продолжениями (записи берёт только первую)."""
    items: list[str] = []
    inside = False
    for line in entry_text.splitlines():
        if re.match(r"\s*[-*] +\S", line):
            items.append(re.sub(r"^\s*[-*] +", "", line).strip())
            inside = True
        elif inside and line.startswith(" ") and line.strip():
            items[-1] += " " + line.strip()
        else:
            inside = False
    return items


def case_notes_history_file(root: Path) -> None:
    # Суд самого файла истории (зеленеет, когда текст написан). Поломка, которую ловит: файла нет
    # или он пуст; запись без «Выпуск X.Y.Z»; повтор или беспорядок номеров; запись без «Что
    # изменилось для вас»; жаргон, поручение человеку, номер карточки или цитата владельца
    # в «» — хоть в строке-продолжении пункта.
    sys.path.insert(0, str(LIB))
    import release_notes
    rel = history_path()
    path = TRAIN.parent.parent / rel if rel else None
    text = path.read_text(encoding="utf-8") if path and path.is_file() else ""
    check("история-файл: константа NOTES_HISTORY и файл по ней есть", (True, True), (bool(rel), bool(text)))
    entries = release_notes.записи(text)
    check("история-файл: разбор не пуст", True, len(entries) > 0)
    chunks = re.split(r"(?m)^(?=## )", text)
    bodies = [chunk for chunk in chunks if chunk.startswith("## ")]
    numbers = [RELEASE_NUMBER.match(title) for title, _ in entries]
    check("история-файл: у каждой записи «ГГГГ-ММ-ДД — Выпуск X.Y.Z»",
          [], [title for (title, _), number in zip(entries, numbers) if not number])
    keys = [version_key(number.group(1)) for number in numbers if number]
    check("история-файл: номера уникальны и строго убывают", True,
          bool(keys) and all(a > b for a, b in zip(keys, keys[1:])))
    refused = {title: why for title, why in ((b.splitlines()[0][3:], release_notes.отказы(b, set())) for b in bodies) if why}
    check("история-файл: каждая запись проходит суд замка 6в как верхняя", {}, refused)
    dirty = [(item[:60], why) for body in bodies for item in history_items(body)
             for why in (release_notes.жаргон_в(item), release_notes.поручение_в(item)) if why]
    dirty += [(title[:60], why) for title, _ in entries for why in (release_notes.жаргон_в(title),) if why]
    check("история-файл: пункты и заголовки без жаргона, путей, номеров карточек и поручений", [], dirty)
    quotes = [q for match in LONG_QUOTE.finditer(text) for q in match.groups() if q and len(q.split()) > 2]
    check("история-файл: нет цитат в кавычках длиннее 2 слов", [], quotes[:5])
    check("история-файл: нет номеров карточек", [], re.findall(r"\b(?:hr|pr|pb)\.[a-z0-9][a-z0-9.-]+", text)[:5])


def case_notes_shift_first(root: Path) -> None:
    # Контроль приоритета: запись смены для нового номера есть — поезд везёт её как есть.
    s = notes_stand(root, "заметки-смены")
    own = RELEASED_NOTES.replace("## 2026-11-17", "## 2026-11-18 — Выпуск 0.1.1: запись смены\n\n"
                                 "### Добавлено\n\n- Своё.\n\n### Что изменилось для вас\n\n- Своё.\n\n## 2026-11-17", 1)
    (s.pkg / NOTES).write_text(own, encoding="utf-8")
    git(s.pkg, "add", "-A")
    head = commit(s.pkg, "Что нового: запись смены")
    s.go()
    check("заметки-смены: пакет не тронут, publish.sh на HEAD смены, запись смены — текст довода",
          ((head, ""), [["--поезд", head, "--заметки-поезда"]], own.rstrip("\n")),
          (untouched(s, head), [a[:3] for a, _ in notes_calls(s)], sent_notes(s).rstrip("\n")))


def case_notes_minor_number(root: Path) -> None:
    # Номер записи — тем же счётом, что тег (version.py): новый механизм в пакете — минор.
    # Поломка, которую ловит: черновик всегда «патч» — замок 6в отказал бы несовпадением номера.
    s = notes_stand(root, "заметки-минор")
    (s.pkg / "harness" / "demons").mkdir(parents=True)
    (s.pkg / "harness" / "demons" / "new.sh").write_text("true\n", encoding="utf-8")
    git(s.pkg, "add", "-A")
    commit(s.pkg, "новый демон")
    s.go()
    text = sent_notes(s)
    top = text.split("\n## ")[1] if "\n## " in text else ""
    check("заметки-минор: новый демон — «Выпуск 0.2.0»", True, top.startswith("2026-11-18 — Выпуск 0.2.0"))


def case_notes_bounded_slice(root: Path) -> None:
    # Прицепов больше прицепов_на_ход, а записи нет: запись едет файлом с N-м прицепом — срез
    # не уходит на HEAD ради коммита записи.
    # Поломка, которую ловит: ход везёт 20-й прицеп без записи; запись коммитится в пакет.
    s, cars = cars_stand(root, "заметки-срез", 25, notes=RELEASED_NOTES)
    before = git(s.pkg, "rev-parse", "HEAD")
    s.go()
    cut = (cuts(s) or [{}])[0]
    check("заметки-срез: 25 прицепов без записи — publish.sh на 20-м прицепе с файлом, пакет не тронут",
          ([["--поезд", cars[19][1], "--заметки-поезда"]], cars[19][1], (before, "")),
          ([a[:3] for a, _ in notes_calls(s)][:1], cut.get("срез_пакета"), untouched(s, before)))
    text = sent_notes(s)
    top = text.split("\n## ")[1] if "\n## " in text else ""
    check("заметки-срез: верхняя запись — «Выпуск 0.1.1»", True, top.startswith("2026-11-18 — Выпуск 0.1.1"))


def refusal(s: Stand) -> str:
    return str(s.day().get("причина") or "") if s.day().get("решение") == "не поехал" else ""


def case_notes_dirty_kept(root: Path) -> None:
    # Смена правит ЧТО-НОВОГО.md в пакете и ещё не закоммитила: поезд правку не затирает и едет
    # на закоммиченном срезе.
    # Поломка, которую ловит: поезд пишет файл пакета поверх правки смены.
    s = notes_stand(root, "заметки-грязный-пакет")
    before = git(s.pkg, "rev-parse", "HEAD")
    draft = RELEASED_NOTES.replace("## 2026-11-17", "## 2026-11-18 — Выпуск 0.1.1: смена пишет руками\n\n"
                                   "## 2026-11-17", 1)
    (s.pkg / NOTES).write_text(draft, encoding="utf-8")
    s.go()
    check("заметки-грязный-пакет: правка смены цела, HEAD не сдвинут, publish.sh зван с записью поезда",
          (True, before, 1, "2026-11-18 — Выпуск 0.1.1"),
          ((s.pkg / NOTES).read_text(encoding="utf-8") == draft, git(s.pkg, "rev-parse", "HEAD"),
           len(notes_calls(s)), (headings(sent_notes(s)) or [""])[0]))


def case_notes_retry_renumbers(root: Path) -> None:
    # Повтор после красных: до него в пакет влит новый механизм — номер стал 0.2.0. Запись
    # пишется заново под новый номер, второй не появляется.
    # Поломка, которую ловит: повтор везёт старый номер (6в отказывает навсегда) или две записи.
    s = notes_stand(root, "заметки-повтор")
    s.plan({"head": {"состояние": "красный выбор", "красные": "проба x"}})
    s.go()
    (s.pkg / "harness" / "demons").mkdir(parents=True)
    (s.pkg / "harness" / "demons" / "new.sh").write_text("true\n", encoding="utf-8")
    git(s.pkg, "add", "-A")
    head = commit(s.pkg, "починка: новый демон")
    s.train("--ход", "--на", at("12:10"))
    check("заметки-повтор: запись «Выпуск 0.2.0», второй нет, прошлая цела",
          ["2026-11-18 — Выпуск 0.2.0", "2026-11-17 — Выпуск 0.1.0: первый выпуск"], headings(sent_notes(s)))
    check("заметки-повтор: publish.sh зван дважды, второй раз на HEAD с починкой, пакет не тронут",
          ([["--поезд", head, "--заметки-поезда"]], (head, "")),
          ([a[:3] for a, _ in notes_calls(s)][1:], untouched(s, head)))


def case_notes_shift_renumbered(root: Path) -> None:
    # Простой 05.12 05:0x–05:12: сверху запись смены «Выпуск 0.1.1», затем влит новый механизм —
    # номер стал 0.2.0. Номер ставит поезд, а не смена: заголовок перенумерован, текст смены цел.
    # Поломка, которую ловит: поезд везёт чужую запись со старым номером — 6в отказывает навсегда.
    s = notes_stand(root, "заметки-смена-перенумерована")
    body = "### Добавлено\n\n- Своё.\n\n### Что изменилось для вас\n\n- Своё.\n\n"
    shift = RELEASED_NOTES.replace("## 2026-11-17", "## 2026-11-18 — Выпуск 0.1.1: запись смены\n\n"
                                   + body + "## 2026-11-17", 1)
    (s.pkg / NOTES).write_text(shift, encoding="utf-8")
    (s.pkg / "harness" / "demons").mkdir(parents=True)
    (s.pkg / "harness" / "demons" / "new.sh").write_text("true\n", encoding="utf-8")
    git(s.pkg, "add", "-A")
    before = commit(s.pkg, "Что нового: запись смены; новый демон")
    s.go()
    check("заметки-смена-перенумерована: пакет не тронут, publish.sh на HEAD с файлом",
          ((before, ""), [["--поезд", before, "--заметки-поезда"]]),
          (untouched(s, before), [a[:3] for a, _ in notes_calls(s)]))
    check("заметки-смена-перенумерована: заголовок — 0.2.0, остальной текст смены тот же",
          shift.replace("Выпуск 0.1.1: запись смены", "Выпуск 0.2.0: запись смены", 1).rstrip("\n"),
          sent_notes(s).rstrip("\n"))


LATE_DEV_MAP = NOTES_DEV_MAP + """      - {id: hr.late-fix, status: test, title: "Пункты после записи смены не теряются", глубина: {характер: починка}}
      - {id: hr.late-feat, status: test, title: "Выпуск называет правки, слитые позже", глубина: {характер: разработка}}
      - {id: hr.late-same, status: test, title: "Своё словами смены", глубина: {характер: разработка}}
"""


def later_slice(s: Stand, task: str, minutes: int) -> None:
    """Срез, слитый через minutes минут после записи смены: время коммита — данные пробы."""
    os.environ["GIT_COMMITTER_DATE"] = f"{int(time.time()) + minutes * 60} +0500"
    try:
        s.add_slice(task)
    finally:
        del os.environ["GIT_COMMITTER_DATE"]


def case_notes_shift_appended(root: Path) -> None:
    # Пробел 05.12: запись смены «Выпуск 0.18.0» написана в 00:43, после неё слиты новые карточки —
    # их пунктов в выпуске не было: поезд в чужую запись не дописывал.
    # Поломка, которую ловит: слитое после записи смены не попадает в выпуск; или поезд дублирует
    # описанное сменой (карточка слита до записи, ещё один её коммит — после; название уже пунктом);
    # или переписывает запись смены, ставит её не первой.
    s = Stand(root, "заметки-смена-дописана", package_after=False, notes=RELEASED_NOTES)
    (s.proj / "dev-map.yaml").write_text(LATE_DEV_MAP, encoding="utf-8")
    for task in ("hr.fix", "hr.feat"):
        s.add_slice(task)
    body = ("### Исправлено\n\n- Кнопка режима на месте.\n\n"
            "### Что изменилось для вас\n\n- Своё словами смены\n\n")
    shift = RELEASED_NOTES.replace("## 2026-11-17", "## 2026-11-18 — Выпуск 0.1.1: запись смены\n\n"
                                   + body + "## 2026-11-17", 1)
    (s.pkg / NOTES).write_text(shift, encoding="utf-8")
    git(s.pkg, "add", "-A")
    commit(s.pkg, "Что нового: запись смены")
    for minutes, task in enumerate(("hr.late-fix", "hr.late-feat", "hr.late-same", "hr.fix", "hr.evo-sample-35-x"), 1):
        later_slice(s, task, minutes)
    before = git(s.pkg, "rev-parse", "HEAD")
    s.go()
    text = sent_notes(s)
    check("заметки-смена-дописана: пакет не тронут, publish.sh на HEAD с файлом, запись смены первая",
          ((before, ""), [["--поезд", before, "--заметки-поезда"]], "2026-11-18 — Выпуск 0.1.1: запись смены"),
          (untouched(s, before), [a[:3] for a, _ in notes_calls(s)], (headings(text) or [""])[0]))
    sys.path.insert(0, str(LIB))
    import release_notes
    parts = (release_notes.записи(text) or [("", {})])[0][1]
    check("заметки-смена-дописана: пункты слитых позже — в разделах, описанное сменой не повторено",
          {"Исправлено": ["Кнопка режима на месте.", "Пункты после записи смены не теряются"],
           "Добавлено": ["Выпуск называет правки, слитые позже"],
           release_notes.ДЛЯ_ВАС: ["Своё словами смены"]}, parts)
    check("заметки-смена-дописана: замок 6в пускает", [], judged(text, RELEASED_NOTES))
    added = ("- Пункты после записи смены не теряются", "- Выпуск называет правки, слитые позже")
    top, _, rest = text.partition("\n## 2026-11-17")
    top = top.replace("\n### Добавлено\n", "\n", 1)
    check("заметки-смена-дописана: без дописанного — текст смены тот же, строка в строку",
          [line for line in shift.splitlines() if line],
          [line for line in (top + "\n## 2026-11-17" + rest).splitlines() if line and line not in added])


def case_notes_shift_after_train(root: Path) -> None:
    # Начало записи смены — первый коммит файла заметок НЕ от поезда: запись поезда (коммит в пакет
    # до 06.12) не выехала, смена написала свою поверх; слитое между ними смена видела и описала.
    # Поломка, которую ловит: коммит поезда принят за начало записи смены — карточку, слитую до
    # записи смены, поезд дописывает повтором.
    s = Stand(root, "заметки-смена-после-поезда", package_after=False, notes=RELEASED_NOTES)
    (s.proj / "dev-map.yaml").write_text(LATE_DEV_MAP, encoding="utf-8")
    train_entry = "## 2026-11-18 — Выпуск 0.1.1\n\n### Добавлено\n\n- Черновик поезда\n\n"
    (s.pkg / NOTES).write_text(RELEASED_NOTES.replace("## 2026-11-17", train_entry + "## 2026-11-17", 1),
                               encoding="utf-8")
    git(s.pkg, "add", "-A")
    commit(s.pkg, "Что нового: запись о выпуске 0.1.1")
    later_slice(s, "hr.late-fix", 1)
    shift_entry = ("## 2026-11-18 — Выпуск 0.1.1: запись смены\n\n### Исправлено\n\n- Своими словами смены\n\n"
                   "### Что изменилось для вас\n\n- Смена сказала сама\n\n")
    (s.pkg / NOTES).write_text(RELEASED_NOTES.replace("## 2026-11-17", shift_entry + "## 2026-11-17", 1),
                               encoding="utf-8")
    git(s.pkg, "add", "-A")
    os.environ["GIT_COMMITTER_DATE"] = f"{int(time.time()) + 2 * 60} +0500"
    try:
        commit(s.pkg, "Что нового: запись смены")
    finally:
        del os.environ["GIT_COMMITTER_DATE"]
    later_slice(s, "hr.late-feat", 3)
    s.go()
    sys.path.insert(0, str(LIB))
    import release_notes
    check("заметки-смена-после-поезда: слитое до записи смены не дописано, слитое после — дописано",
          {"Исправлено": ["Своими словами смены"], "Добавлено": ["Выпуск называет правки, слитые позже"],
           release_notes.ДЛЯ_ВАС: ["Смена сказала сама"]},
          (release_notes.записи(sent_notes(s)) or [("", {})])[0][1])


# ── запись «Что нового» пишет модель (слово владельца 09.12) ──────────────────────────────────
# Черновик из НАЗВАНИЙ карточек выходил цитатами владельца — «полная чушь». Теперь запись пишет
# модель через дверь харнеса ask-the-model.py проекта (на стенде — заглушка); ответ судят замок 6в
# и судья: нет id карточек, цитат в «», следов установки. Модель упала или ответ не прошёл —
# прежний черновик из названий, поезд едет, в журнале поезда train.notes с причиной.
STUB_MODEL_PY = r"""
import json, os, sys
LOG = {log!r}
args = sys.argv[1:]
question = open(args[args.index("--вопрос-файл") + 1], encoding="utf-8").read()
with open(os.path.join(LOG, "stub-model.log"), "a", encoding="utf-8") as fh:
    fh.write(json.dumps({{"доводы": args, "вопрос": question}}, ensure_ascii=False) + "\n")
plan = json.load(open(os.path.join(LOG, "stub-model.json"), encoding="utf-8"))
if "подряд" in plan:  # свой ответ на каждый зов, последний повторяется
    asked = len(open(os.path.join(LOG, "stub-model.log"), encoding="utf-8").read().splitlines())
    plan = plan["подряд"][min(asked, len(plan["подряд"])) - 1]
if plan.get("код"):
    print(plan.get("ошибка", ""), file=sys.stderr)
    sys.exit(plan["код"])
print(json.dumps(plan["ответ"], ensure_ascii=False))
"""
GOOD_ANSWER = {"главное": "кнопка режима на месте, запись о выпуске пишется сама",
               "исправлено": ["Кнопка режима на панели больше не пропадает после перезагрузки страницы."],
               "добавлено": ["Запись о выпуске теперь появляется сама при каждом выпуске."],
               "при_обновлении": ["Ничего делать не нужно."]}


def model_stand(root: Path, name: str, plan: dict, dev_map: str = NOTES_DEV_MAP,
                tasks: tuple[str, ...] = NOTES_TASKS, last: str = "hr.feat") -> Stand:
    """Стенд заметок с заглушкой модели в scripts проекта и новым файлом в пакете."""
    s = notes_stand(root, name, dev_map, tasks)
    (s.proj / "scripts" / "ask-the-model.py").write_text(STUB_MODEL_PY.format(log=str(s.logs)), encoding="utf-8")
    s.write_json("stub-model.json", plan)
    (s.pkg / "новый-механизм.md").write_text("новое\n", encoding="utf-8")
    git(s.pkg, "add", "-A")
    proj, pkg = commit(s.proj, f"правка вторая\n\nDev-Map: {last}"), commit(s.pkg, "пакет: новый механизм")
    slices = json.loads((s.logs / "stub-slices.json").read_text(encoding="utf-8"))
    s.write_json("stub-slices.json", {**slices, pkg: proj})
    return s


def model_calls(s: Stand) -> list[dict]:
    path = s.logs / "stub-model.log"
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()] if path.exists() else []


def notes_rows(s: Stand) -> list[dict]:
    return [r.get("data", {}) | {"исход": r.get("outcome")} for r in s.rows("train.notes")]


def case_notes_model_writes(root: Path) -> None:
    # Поломка, которую ловит: запись по-прежнему из названий карточек; модель зовётся не дверью
    # харнеса (не тем поводом); в вопрос не попали заголовки пакета, summary карточек, новые файлы.
    s = model_stand(root, "заметки-модель", {"ответ": GOOD_ANSWER})
    pair = json.loads((s.logs / "stub-slices.json").read_text(encoding="utf-8"))
    (s.pkg / "память.md").write_text("запись\n", encoding="utf-8")
    git(s.pkg, "add", "-A")
    memory = commit(s.pkg, "Сохранил в git файлы памяти: указания владельца")
    s.write_json("stub-slices.json", {**pair, memory: git(s.proj, "rev-parse", "HEAD")})
    s.go()
    text = sent_notes(s)
    top = text.split("\n## ")[1] if "\n## " in text else ""
    calls = model_calls(s)
    check("заметки-модель: модель звана один раз, поводом «запись-что-нового»", (1, True),
          (len(calls), bool(calls) and "запись-что-нового" in calls[0]["доводы"]))
    question = calls[0]["вопрос"] if calls else ""
    check("заметки-модель: в вопросе заголовки пакета, summary карточки, новый файл", (True, True, True),
          ("пакет hr.fix" in question, "пропадала с панели после перезагрузки" in question,
           "новый-механизм.md" in question))
    check("заметки-модель: служебных коммитов в вопросе нет", False, "Сохранил в git" in question)
    check("заметки-модель: заголовок — дата, номер и главное", True,
          top.startswith("2026-11-18 — Выпуск 0.1.1 — кнопка режима на месте"))
    check("заметки-модель: пункты модели в записи, названий карточек нет", (True, True, False),
          ("больше не пропадает после перезагрузки" in top, "Ничего делать не нужно." in top,
           "Панель не теряет кнопку режима" in top))
    check("заметки-модель: замок 6в запись пускает", [], judged(text, RELEASED_NOTES))
    check("заметки-модель: train.notes «модель»", ["модель"], [r.get("путь") for r in notes_rows(s)])


def case_notes_model_judged(root: Path) -> None:
    # Поломка, которую ловит: ответ модели с id карточки, цитатой в «» или следом установки уходит
    # в выпуск; суд отказал, а поезд встал вместо отката на черновик из названий.
    bad = {"id карточки": ["Починили hr.fix-panel: кнопка на месте."],
           "цитата": ["Владелец писал, что кнопка «пропадала с панели после перезагрузки», теперь она на месте."],
           "след установки": ["Кнопка Тайнопись на месте."]}
    for number, (name, items) in enumerate(bad.items()):
        s = model_stand(root, f"заметки-суд-{number}", {"ответ": {**GOOD_ANSWER, "исправлено": items}})
        with open(s.harness, "a", encoding="utf-8") as fh:
            fh.write('PUBLIC_FORBIDDEN_WORDS="Тайнопись"\n')
        s.go()
        text = sent_notes(s)
        top = text.split("\n## ")[1] if "\n## " in text else ""
        rows = notes_rows(s)
        check(f"заметки-суд ({name}): откат на черновик из названий, поезд едет", (1, True, False),
              (len(notes_calls(s)), "Панель не теряет кнопку режима" in top, items[0] in text))
        check(f"заметки-суд ({name}): train.notes «черновик» с причиной «{name}»", ("черновик", True),
              (rows[-1].get("путь") if rows else None,
               bool(rows) and name in str(rows[-1].get("причина", ""))))


def case_notes_draft_trace(root: Path) -> None:
    # Поломка, которую ловит: модель отвергнута за след установки, а черновик из названий карточек
    # везёт тот же след названием карточки — замок 6 отказывает поезду.
    s = model_stand(root, "заметки-след-черновика", {"ответ": GOOD_ANSWER})
    with open(s.harness, "a", encoding="utf-8") as fh:
        fh.write('PUBLIC_FORBIDDEN_WORDS="режима"\n')
    s.go()
    text = sent_notes(s)
    top = text.split("\n## ")[1].split("\n## ")[0] if "\n## " in text else ""
    check("заметки-след-черновика: название со следом — служебной строкой, поезд едет", (1, False, True),
          (len(notes_calls(s)), "режима" in top.casefold(), "внутренняя работа" in top))


NETWORK_DEV_MAP = """lines:
  - id: harness
    tasks:
      - {id: hr.evo-raw, status: test, title: "? от kopiya-odin: raw-letter", завёл: scripts/evolution-net.py}
      - {id: hr.evo-kind, status: test, title: "косяк от ?: установка-падает-на-проверках", завёл: scripts/evolution-net.py}
      - {id: hr.evo-named, status: test, title: "Итог проверок после обновления читается", завёл: scripts/evolution-net.py,
         глубина: {характер: починка}}
      - {id: hr.evo-trace, status: test, title: "Счётчик писем у kopiya-odin завышал", завёл: scripts/evolution-net.py}
      - {id: hr.evo-part, status: wip, title: "Голосовое теряло текст", завёл: scripts/evolution-net.py, checklist: [
          {label: "а", done: true, summary: "Готовая часть голосового приходит"},
          {label: "б", done: true, summary: "Проверено на kopiya-odin"}]}
"""


def case_notes_network_card(root: Path) -> None:
    # Выпуск v0.25.14: разобранные находки копий, уже названные словами для человека, уехали строкой
    # «служебных». Поломка, которую ловит: разобранная карточка сети не названа; неразобранная
    # (заголовок собран кодом: «вид от копии: имя-файла») названа; имя копии попало в запись.
    s = notes_stand(root, "заметки-карточка-сети", dev_map=NETWORK_DEV_MAP,
                    tasks=("hr.evo-raw", "hr.evo-kind", "hr.evo-named", "hr.evo-trace", "hr.evo-part"))
    servers = s.yard / "net" / "серверы"
    servers.mkdir(parents=True)
    (servers / "kopiya-odin.md").write_text("копия\n", encoding="utf-8")
    with open(s.harness, "a", encoding="utf-8") as fh:
        fh.write(f'EVOLUTION_DIR="{servers.parent}"\n')
    s.go()
    text = sent_notes(s)
    top = text.split("\n## ")[1] if "\n## " in text else ""
    check("заметки-карточка-сети: разобранная названа в «Исправлено»", True,
          "- Итог проверок после обновления читается" in top.split("### Добавлено")[0])
    check("заметки-карточка-сети: сделанный пункт карточки в работе назван", True,
          "- Готовая часть голосового приходит" in top)
    check("заметки-карточка-сети: неразобранные и названная именем копии — строкой о внутренней работе",
          (True, False, False), ("внутренняя работа" in top, "raw-letter" in top, "установка-падает" in top))
    check("заметки-карточка-сети: имени копии в записи нет", (True, False), (bool(top), "kopiya-odin" in text))


def case_notes_model_title_ok(root: Path) -> None:
    # Поломка, которую ловит: суд считает цитатой любые «» — запись модели с названиями раздела
    # и панели («Что нового», «Панели») отброшена, хотя дословной фразы из материала в ней нет.
    items = ["В разделе «Что нового» видно, что кнопка режима на «Панели» больше не пропадает."]
    s = model_stand(root, "заметки-названия", {"ответ": {**GOOD_ANSWER, "исправлено": items}})
    s.go()
    text = sent_notes(s)
    top = text.split("\n## ")[1] if "\n## " in text else ""
    rows = notes_rows(s)
    check("заметки-названия: запись модели с названиями в «» в выпуске", (1, True, False),
          (len(notes_calls(s)), items[0] in top, "Панель не теряет кнопку режима" in top))
    check("заметки-названия: train.notes «модель» без причины", ("модель", ""),
          (rows[-1].get("путь") if rows else None, str(rows[-1].get("причина") or "") if rows else None))


# Слово владельца 10.12: «Пользователь не должен проверять, что файл есть». «Что нового» не
# поручает человеку ничего проверять или делать руками — это делает система.
ERRANDS = ("Если ваш файл настроек отличается от образца, проверьте, что этот параметр в нём есть.",
           "Убедитесь, что служба запущена.",
           "После обновления запустите установку ещё раз.",
           "Выполните команду обновления.",
           "Настройте порог в панели.",
           "Добавьте ключ в файл настроек.",
           "Старые ключи обновите вручную.",
           "Для установки нужен sudo.",
           "Откройте файл настроек и поменяйте порог.",
           "Если кнопки нет, перезапустите панель.",
           "Пожалуйста, скачайте новую версию.")
DESCRIPTIVE = ("Система проверяет, что параметр есть в файле настроек.",
               "Обновление само проверит файл настроек и допишет недостающее.",
               "Переключение при лимите теперь срабатывает раньше.",
               "Ничего делать не нужно.",
               "Запись о выпуске появляется на сайте сама.",
               "Вы видите в панели, что выпуск собран.")


def case_notes_errand_words(root: Path) -> None:
    # Поломка, которую ловит: суд пускает пункт, поручающий человеку проверить или сделать руками
    # (явное слово или повелительное на -ите/-йте в начале фразы); или ложно режет описание того,
    # что делает система («система проверяет», «при лимите», «на сайте»); черновик из названий
    # карточек пускает название-поручение пунктом.
    sys.path.insert(0, str(LIB))
    import release_draft
    import release_notes

    def top(item: str) -> str:
        return ("# Что нового\n\n## 2026-12-10 — Выпуск 0.1.1\n\n### Исправлено\n\n- Кнопка на месте.\n\n"
                f"### {release_notes.ДЛЯ_ВАС}\n\n- {item}\n")
    missed = [e for e in ERRANDS if not any("поручение" in r for r in release_notes.отказы(top(e), set()))]
    check("поручения: каждое поручение человеку суд отвергает", [], missed)
    false = [d for d in DESCRIPTIVE if release_notes.отказы(top(d), set())]
    check("поручения: описание того, что делает система, суд пускает", [], false)
    tasks = {"hr.a": {"id": "hr.a", "title": "Проверьте порог переключения вручную"},
             "hr.b": {"id": "hr.b", "title": "Порог переключения при лимите"}}
    check("поручения: название-поручение в черновике — служебной строкой", ([], ["Порог переключения при лимите"], 1),
          release_draft.sections(["hr.a", "hr.b"], tasks))


def case_notes_model_errand(root: Path) -> None:
    # Поломка, которую ловит: ответ модели с поручением человеку («проверьте, что параметр есть»)
    # уходит в выпуск; вопрос модели не запрещает поручать человеку действия.
    items = [ERRANDS[0]]
    s = model_stand(root, "заметки-поручение", {"ответ": {**GOOD_ANSWER, "при_обновлении": items}})
    s.go()
    text = sent_notes(s)
    rows = notes_rows(s)
    question = (model_calls(s) or [{}])[0].get("вопрос", "")
    check("заметки-поручение: откат на черновик, поручения в выпуске нет", (1, False, []),
          (len(notes_calls(s)), items[0] in text, judged(text, RELEASED_NOTES)))
    check("заметки-поручение: train.notes «черновик», причина — поручение", ("черновик", True),
          (rows[-1].get("путь") if rows else None, bool(rows) and "поручение" in str(rows[-1].get("причина", ""))))
    check("заметки-поручение: вопрос модели запрещает поручать человеку действия", True,
          "Не поручай человеку" in question)


def case_notes_model_nothing_to_do(root: Path) -> None:
    # 19–24.12: 34 из 57 отказов заметок — «раздел пуст»: запрос не говорил о поле ни слова, и
    # модель честно отвечала пустым списком. Пустой список — ответ «ничего»; пропущенное поле —
    # не ответ: модель могла забыть нужное действие. Поломка, которую ловит: пустой список —
    # отказ; пропуск поля печатает «ничего»; запрос не требует явного ответа.
    silent = {key: value for key, value in GOOD_ANSWER.items() if key != "при_обновлении"}
    for name, answer, want in (("пустой-список", {**silent, "при_обновлении": []}, ("модель", True)),
                               ("поля-нет", silent, ("черновик", False)),
                               ("пустая-строка", {**silent, "при_обновлении": [" "]}, ("черновик", False))):
        s = model_stand(root, f"заметки-{name}", {"ответ": answer})
        s.go()
        text, rows = sent_notes(s), notes_rows(s)
        check(f"заметки-{name}: путь и пункты модели в выпуске", want,
              (rows[-1].get("путь") if rows else None, GOOD_ANSWER["исправлено"][0] in text))
        if want[1]:
            top = text.split("\n## ")[1] if "\n## " in text else ""
            check(f"заметки-{name}: раздел «для вас» говорит, что делать нечего", True,
                  "### Что изменилось для вас\n\n- Ничего делать не нужно.\n" in top + "\n")
            question = (model_calls(s) or [{}])[0].get("вопрос", "")
            check("заметки: запрос требует явного ответа в при_обновлении", (True, True),
                  ("при_обновлении" in question, "пустой список" in question))


def case_notes_model_down(root: Path) -> None:
    # Поломка, которую ловит: модель недоступна — поезд встаёт или везёт пакет без записи.
    s = model_stand(root, "заметки-модель-упала", {"код": 2, "ошибка": "отказ: модель недоступна"})
    s.go()
    text = sent_notes(s)
    top = text.split("\n## ")[1] if "\n## " in text else ""
    rows = notes_rows(s)
    check("заметки-модель-упала: поезд едет с черновиком из названий", (1, True, []),
          (len(notes_calls(s)), "Панель не теряет кнопку режима" in top, judged(text, RELEASED_NOTES)))
    check("заметки-модель-упала: train.notes «черновик», причина — отказ модели", ("черновик", True),
          (rows[-1].get("путь") if rows else None, bool(rows) and "недоступна" in str(rows[-1].get("причина", ""))))


def case_notes_model_retry(root: Path) -> None:
    # Выпуск v0.26.5: одно слово в одном пункте — и весь рассказ модели заменён шаблоном. Поломка,
    # которую ловит: отвергнутый ответ не переспрошен; в повторе не сказано, что исправить; отказ
    # двери повторён той же моделью; исчерпанный потолок переспрашивают впустую.
    bad = {"ответ": {**GOOD_ANSWER, "исправлено": ["Починили hr.fix-panel: кнопка на месте."]}}
    good, down = {"ответ": GOOD_ANSWER}, {"код": 2, "ошибка": "отказ: модель недоступна"}
    ceiling = {"код": 3, "ошибка": "отказ: уже спрашивали при потолке"}
    for name, plans, want in (("суд", [bad, good], ("модель", 2)), ("сбой", [down, good], ("модель", 2)),
                              ("потолок", [ceiling, good], ("черновик", 1)), ("предел", [bad], ("черновик", 3))):
        s = model_stand(root, f"заметки-повтор-{name}", {"подряд": plans})
        s.go()
        rows, calls = notes_rows(s), model_calls(s)
        check(f"заметки-повтор ({name}): путь записи и число вопросов", want,
              (rows[-1].get("путь") if rows else None, len(calls)))
        if name == "суд":
            check("заметки-повтор (суд): повтор называет, что исправить, модель прежняя", (True, False),
                  ("hr.fix-panel" in calls[-1]["вопрос"], "--вид" in calls[-1]["доводы"]))
        if name == "сбой":
            check("заметки-повтор (сбой): после отказа двери — другая модель", (False, True),
                  tuple("--вид" in call["доводы"] for call in calls))


def case_notes_model_deadline(root: Path) -> None:
    # Поломка, которую ловит: повторы складывают сроки, и поезд ждёт запись дольше прежних 300 с.
    sys.path.insert(0, str(LIB))
    spec = importlib.util.spec_from_file_location("train_deadline", TRAIN)
    train = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = train
    spec.loader.exec_module(train)
    clock, limits = [0.0], []

    def hang(args, timeout, **_):
        limits.append((timeout, int(args[args.index("--таймаут") + 1])))
        clock[0] += timeout
        raise subprocess.TimeoutExpired(args, timeout)

    train.traces_of = lambda _: None
    train.time = types.SimpleNamespace(monotonic=lambda: clock[0])
    train.subprocess = types.SimpleNamespace(run=hang, TimeoutExpired=subprocess.TimeoutExpired)
    root.mkdir(parents=True, exist_ok=True)
    ctx = types.SimpleNamespace(log=root, project=root)
    written, why = train.written_by_model(ctx, "0.1.1", "вопрос")
    check("заметки-срок: молчащую модель переспросили, все попытки вместе не дольше 300 с", (True, True, ""),
          (len(limits) > 1, clock[0] <= 300, written))
    check("заметки-срок: дверь сдаётся раньше поезда, причина названа", (True, True),
          (bool(limits) and all(0 < door < outer for outer, door in limits), "не ответила" in why))


def case_notes_draft_human(root: Path) -> None:
    # Поломка, которую ловит: запасная запись печатает «N правок», тревоги машины, дословные слова
    # владельца, шифры разделов и английские названия вместо рассказа о выпуске.
    sys.path.insert(0, str(LIB))
    import release_draft
    tasks = {name: {"id": name, "title": title, "завёл": maker, "глубина": {"характер": kind}}
             for name, title, maker, kind in (
                 ("hr.a", "С12-E: рабочие копии больше не копятся (разбор 12.12 P2)", "смена", "починка"),
                 ("hr.b", "красная проверка в поезде: писатель тревог", "scripts/alert-task.py", "починка"),
                 ("hr.c", "Бери в первую очередь все что ускоряет", "scripts/map-from-message.py", "разработка"),
                 ("hr.d", "Выкаты: rollback live digest (разбор 12.12 P15)", "смена", "разработка"),
                 ("hr.e", "Обновление ставится быстрее.", "смена", "разработка"))}
    news = release_draft.news(list(tasks), tasks)
    check("черновик-человеку: шифр и ссылка на разбор сняты, чужие слова — во внутренней работе",
          (["Рабочие копии больше не копятся"], ["Обновление ставится быстрее"], 3), news)
    marks = ("Случай П9о закрыт", "Случаи П9к–П9м проверены", "Правки по С7 вошли в выпуск", "Случай м3 зелёный",
             "Отказ видит УКАЗАНИЯ.md", "Рабочие копии в /var/tmp убираются")
    check("черновик-человеку: шифр плана и путь внутри названия или части — не для читателя",
          (([], [], len(marks)), ["Очередь не стоит"]),
          (release_draft.news(list(marks), {t: {"id": t, "title": t, "завёл": "смена"} for t in marks}),
           release_draft.parts_for_reader([*marks, "Очередь не стоит. Случай П9о закрыт."])))
    study = {"hr.s": {"id": "hr.s", "title": "Находки копий: разбор", "глубина": {"характер": "исследование"}}}
    check("черновик-человеку: исследование — не новость", ([], [], 1), release_draft.news(["hr.s"], study))
    for main, why in (("Проверьте порог", "поручение"), ("правка в scripts/a.py", "жаргон")):
        entry = release_draft.written_entry("2026-12-28", "9.9.9", {**GOOD_ANSWER, "главное": main})
        check(f"черновик-человеку: «главное» судится как пункты ({why})", True,
              why in release_draft.written_refusal(entry, "9.9.9", None))
    # Выпуск v0.27.0: в запись попали тревога о несохранённой памяти и отчётные хвосты готовых частей.
    service = ("Не сохранил в git файлы памяти: отметки разбора", "Сохранил в git файлы памяти: указания",
               "Карта: семь задач — в test", "Состояние на 21:36: поезд ждёт")
    check("черновик-человеку: служебная запись названием не идёт, кто бы её ни завёл", ([], [], 4),
          release_draft.news(list(service), {t: {"id": t, "title": t, "завёл": "смена"} for t in service}))
    check("черновик-человеку: у готовой части снят отчёт о пробах и ревью, обрывок с именем файла не идёт",
          ["Виджет получает проценты каждого аккаунта", "Перед Новым годом недельное окно не теряется"],
          release_draft.parts_for_reader([
              "Виджет получает проценты каждого аккаунта. Пробы 27.12: замер 142 случая, упало 0.",
              "Перед Новым годом недельное окно не теряется. Ревью этой правки — сливать.",
              "глава, выгрузка и скил; в standards.md такого совета нет", "Повторное ревью пройдено."]))
    text = release_draft.entry("2026-12-28", "9.9.9", *news)
    check("черновик-человеку: ни счёта правок, ни поезда", None, re.search(r"\d+ правок|поездом|служебных", text))
    inner = release_draft.entry("2026-12-28", "9.9.9", [], [], 3)
    check("черновик-человеку: замок 6в пускает обе записи", ([], []),
          (judged(text, RELEASED_NOTES), judged(inner, RELEASED_NOTES)))


def case_notes_no_file_untouched(root: Path) -> None:
    # Контроль соседей: у пакета без файла заметок (стенды прочих случаев) поезд файла не заводит.
    s = Stand(root, "заметки-нет-файла")
    s.go()
    check("заметки-нет-файла: пакет не тронут, publish.sh на P2 без файла заметок", (s.p2, [["--поезд", s.p2]]),
          (git(s.pkg, "rev-parse", "HEAD"), s.published_args()))


def case_cars_master_row_not_cut(root: Path) -> None:
    # Мост (TRAIN_TAKE_MASTER_GATES=1) берёт итог только о точной паре среза хода (спека
    # РАЗБОР-ВЫКАТОВ-2026-12-12.md §4 П1, §5.2): зелёная строка постоянного прогона о предке среза
    # хода срез не переносит — пара по метке очереди, ворота publish.sh судят её сами.
    # Поломка, которую ловит: ход ставит срез на пару строки (3-й прицеп вместо 5-го).
    sys.path.insert(0, str(LIB))
    import train_journal  # noqa: E402 — судья тот же, что у хода под дверью
    s, cars = cars_stand(root, "прицепы-строка-предок", 5)
    s.knobs["TRAIN_TAKE_MASTER_GATES"] = "1"  # ручки носителя: ход читает ключ из них
    row = {"ts": dt.datetime.now().astimezone().isoformat(timespec="seconds"),
           "sha_проекта": cars[2][0], "sha_пакета": cars[2][1], "прошлый_выпуск": "v0.1.0",
           "прошлый_sha_проекта": s.s0, "судимый_с": s.s0, "судья": train_journal.judge_id(TRAIN.parent),
           "выбрано": 1, "красных": 0, "красные": [], "в_карантине": [], "покрыто": True, "код": 0}
    (s.logs / "постоянный-прогон.jsonl").write_text(json.dumps(row, ensure_ascii=False) + "\n", encoding="utf-8")
    s.go()
    cut = (cuts(s) or [{}])[-1]
    check("прицепы-строка-предок: ключ 1, строка о 3-м прицепе — срез хода пара 5-го по метке",
          (cars[4][0], cars[4][1]), (cut.get("срез_проекта"), cut.get("срез_пакета")))



def master_gates_stand(root: Path, name: str, lag: str, car: int, count: int = 5,
                       per_turn: int | None = 20, **over) -> tuple[Stand, list]:
    """Прицепы и одна строка постоянного прогона о прицепе car (1…count); lag — ключ
    TRAIN_SLICE_MASTER_GATES_LAG в ручках носителя (пусто — ключа нет)."""
    sys.path.insert(0, str(LIB))
    import train_journal  # noqa: E402 — судья тот же, что у хода под дверью
    s, cars = cars_stand(root, name, count, per_turn)
    if lag:
        s.knobs["TRAIN_SLICE_MASTER_GATES_LAG"] = lag
    row = {"ts": dt.datetime.now().astimezone().isoformat(timespec="seconds"),
           "sha_проекта": cars[car - 1][0], "sha_пакета": cars[car - 1][1], "прошлый_выпуск": "v0.1.0",
           "прошлый_sha_проекта": s.s0, "судимый_с": s.s0, "судья": train_journal.judge_id(TRAIN.parent),
           "выбрано": 1, "красных": 0, "красные": [], "в_карантине": [], "покрыто": True, "код": 0, **over}
    (s.logs / "постоянный-прогон.jsonl").write_text(json.dumps(row, ensure_ascii=False) + "\n", encoding="utf-8")
    return s, cars


def case_cut_at_master_row(root: Path) -> None:
    # Решение оркестратора 20.12 (f3f4, вариант 1): поезд режет срез по последней годной зелёной
    # строке постоянного прогона, а не по метке N-го прицепа: иначе пара хода почти никогда не
    # совпадает со строкой, и тень моста всегда «неприменим».
    # Поломка, которую ловит: ключ не читается; срез берёт строку, но пакет — HEAD/N-й прицеп,
    # а не sha пакета строки; publish.sh по журналу поезда находит не тот срез проекта.
    sys.path.insert(0, str(LIB))
    import train_journal  # noqa: E402
    s, cars = master_gates_stand(root, "срез-по-строке", "5", 3)
    s.go()
    cut = (cuts(s) or [{}])[-1]
    check("срез-по-строке: ключ 5, строка о 3-м прицепе — срез хода её пара, publish.sh зовётся с её пакетом",
          (cars[2][0], cars[2][1], [["--поезд", cars[2][1]]]),
          (cut.get("срез_проекта"), cut.get("срез_пакета"), s.published_args()[:1]))
    again = train_journal.cut_slice(s.logs / train_journal.JOURNAL, s.proj, s.pkg, cars[2][1]) or {}
    check("срез-по-строке: publish.sh по журналу поезда находит ту же пару", (cars[2][0], cars[2][1]),
          (again.get("срез_проекта"), again.get("срез_пакета")))


def case_cut_at_master_row_off(root: Path) -> None:
    # Откат одним ключом: 0 или нет ключа — срез по метке N-го прицепа, как до варианта 1.
    for lag in ("0", ""):
        s, cars = master_gates_stand(root, f"срез-по-строке-выкл{lag or '-нет'}", lag, 3)
        s.go()
        cut = (cuts(s) or [{}])[-1]
        check(f"срез-по-строке-выкл: ключ «{lag}» — пара 5-го прицепа по метке",
              (cars[4][0], cars[4][1]), (cut.get("срез_проекта"), cut.get("срез_пакета")))


def case_cut_at_master_row_unfit(root: Path) -> None:
    # Строка не годна — срез как раньше. Отставание считается коммитами master от строки: 3-й
    # прицеп отстаёт на 2. Пакет строки вне окна хода (прицепов_на_ход 2) не берётся: граница
    # прицепов на ход держится.
    for name, lag, over, per_turn, want in (
            ("отставание", "1", {}, 20, 4), ("красная", "5", {"код": 1, "красных": 1}, 20, 4),
            ("не-покрыта", "5", {"покрыто": False}, 20, 4),
            ("чужой-выпуск", "5", {"прошлый_sha_проекта": "0" * 40}, 20, 4),
            ("вне-окна", "5", {}, 2, 1)):
        s, cars = master_gates_stand(root, f"срез-по-строке-{name}", lag, 3, per_turn=per_turn, **over)
        s.go()
        cut = (cuts(s) or [{}])[-1]
        check(f"срез-по-строке-{name}: строка не годна — пара прицепа {want + 1} по метке",
              (cars[want][0], cars[want][1]), (cut.get("срез_проекта"), cut.get("срез_пакета")))

CASES = (case_stand_alive,
         case_state1_nothing, case_state2_green, case_departure_message, case_journal_digests_open, case_state3_previous_green,
         case_state3_green_git_calls, case_state3_foreign_green, case_state3_older_than_tag, case_state4_core_red, case_state5_not_finished, case_no_previous_release,
         case_train_off, case_template_train_off, case_two_releases_a_day, case_dry_run,
         case_lock_held_outside, case_lock_two_trains, case_lock_day_busy, case_consent_valid, case_consent_missing, case_stop_without_consent,
         case_withdraw_word_stops, case_admission_no_forward, case_consent_old_record,
         case_consent_word_without_record, case_consent_unknown_inbox_id, case_consent_quote_mismatch,
         case_consent_withdrawn, case_consent_broken, case_stop_holds_slice, case_stop_before_notice,
         case_fill_waits_queue, case_fill_refusal_not_arrival, case_fill_empty_queue_goes, case_fill_nothing_to_carry, case_fill_wait_from_data,
         case_off_schedule, case_off_schedule_refusal_not_crash, case_red_check_card_key, case_red_card_not_awaited, case_release_resolves_train_alerts,
         case_release_keeps_quarantined_alert,
         case_judge_text_is_grant, case_grant_word, case_button_consent,
         case_publish_refusal_tells, case_refusal_line_is_reason, case_no_consent_said_once, case_red_core_then_red_choice,
         case_on_refused_in_battle, case_alert_refused_single_call,
         case_guard_stand_alive, case_restart_after_stop, case_restart_once_after_red,
         case_restart_button_consent, case_forged_word, case_stop_after_restart, case_restart_word_forged, case_restart_word_lines,
         case_stop_tells_owner,
         case_switch_one_source, case_retry_after_fixed_red, case_retry_same_slice_no_loop,
         case_retry_untouched_reds_held, case_retry_unrelated_refusal_not_held, case_retry_typical_reds_held, case_retry_traces_held,
         case_retry_project_moved_same_cut, case_retry_project_fix_unsticks_cut,
         case_retry_unexpanded_touches_reds, case_retry_quarantined_red_releases_cut,
         case_covered_unexpanded_not_counted, case_retry_red_hold_expires,
         case_reds_first_still_red, case_reds_first_partial, case_reds_first_limit, case_reds_held_green_rides, case_reds_held_owner_told,
         case_red_news_once,
         case_red_news_after_green, case_reds_limit_bounds, case_reds_tree_fails, case_reds_check_not_hung,
         case_reds_judge_call, case_reds_check_falls, case_reds_check_terminated, case_red_only_in_turn,
         case_reds_judge_not_finished, case_refusal_news_limit,
         case_recheck_quenches_green, case_recheck_nothing_open, case_recheck_not_finished,
         case_recheck_five_then_rest, case_recheck_one_at_a_time, case_recheck_live_left_open,
         case_recheck_writer_broken, case_recheck_git_hangs, case_recheck_slow_tree, case_recheck_trouble_told,
         case_retry_stop_holds, case_retry_red_no_wait,
         case_checklist_one_message, case_same_refusal_said_once,
         case_cars_cut_at_n, case_cars_under_n, case_cars_overload_once, case_cars_overload_no_pause,
         case_cars_default_n, case_cars_from_data, case_cars_red_retry_head, case_cars_live_code,
         case_cars_pair_always, case_cars_shipped_not_carried,
         case_cut_takes_project_only_merge, case_cut_project_only_after_red, case_cut_judged_is_carried,
         case_red_fixed_by_direct_commit, case_red_direct_commit_not_taken, case_red_fixed_in_package_only, case_red_fixed_by_settings,
         case_publish_output_cut_mid_letter,
         case_cars_stop_stays_cancelled, case_cars_no_label_named,
         case_cars_master_row_not_cut, case_cut_at_master_row, case_cut_at_master_row_off,
         case_cut_at_master_row_unfit,
         case_cars_overload_edges,
         case_notes_drafted, case_release_message_single, case_release_message_limit, case_release_message_green_slice, case_news_only_finished, case_news_nothing_finished, case_news_shift_unfinished,
         case_news_parts, case_news_closed_later, case_news_restart_answered, case_news_shift_only,
         case_waiting_same_titles, case_notes_queue_busy_no_wait, case_notes_published_history_kept,
         case_notes_history_replaces, case_notes_history_top_released, case_notes_history_absent, case_notes_history_file,
         case_notes_shift_first, case_notes_minor_number, case_notes_bounded_slice,
         case_notes_dirty_kept, case_notes_retry_renumbers, case_notes_shift_renumbered, case_notes_shift_appended,
         case_notes_shift_after_train,
         case_notes_model_writes, case_notes_model_judged, case_notes_draft_trace, case_notes_network_card,
         case_notes_model_title_ok,
         case_release_message_published, case_notes_copy_names, case_notes_model_retry, case_notes_model_deadline, case_notes_draft_human,
         case_notes_model_down, case_notes_model_nothing_to_do, case_notes_errand_words, case_notes_model_errand,
         case_notes_no_file_untouched)


# Секунды долгих случаев на втором сервере — веса деления на шарды; прочие весят USUAL_SEC. Устаревший
# вес только перекашивает доли: случай из набора не выпадает.
USUAL_SEC = 5
SLOW_SEC = {
    "case_recheck_slow_tree": 68, "case_release_keeps_quarantined_alert": 44, "case_red_only_in_turn": 40,
    "case_reds_first_limit": 37, "case_reds_judge_call": 34, "case_recheck_not_finished": 29,
    "case_release_resolves_train_alerts": 28, "case_cars_overload_once": 27, "case_judge_text_is_grant": 27,
    "case_red_direct_commit_not_taken": 26, "case_restart_word_forged": 24,
    "case_retry_quarantined_red_releases_cut": 23, "case_red_fixed_by_settings": 23,
    "case_retry_red_hold_expires": 21, "case_red_news_once": 20}


def shard_of(cases: list, spec: str) -> list:
    """Доля `i/N` набора: случаи от долгих к коротким ложатся в самый лёгкий шард — части кончаются вместе.
    Довод вне 1…N или не «i/N» — ValueError."""
    left, sep, right = spec.partition("/")
    if not (sep and left.isdigit() and right.isdigit() and 1 <= int(left) <= int(right)):
        raise ValueError(spec)
    loads, mine = [0.0] * int(right), set()
    for case in sorted(cases, key=lambda c: -SLOW_SEC.get(c.__name__, USUAL_SEC)):
        lightest = loads.index(min(loads))
        loads[lightest] += SLOW_SEC.get(case.__name__, USUAL_SEC)
        if lightest + 1 == int(left):
            mine.add(case)
    return [case for case in cases if case in mine]


def main(argv: list[str]) -> int:
    global checked, failed
    only = argv[argv.index("--случай") + 1] if "--случай" in argv else None
    chosen = [c for c in CASES if only is None or c.__name__ == f"case_{only}" or c.__name__ == only]
    if "--шард" in argv:
        spec = "".join(argv[argv.index("--шард") + 1:][:1])
        try:
            chosen = shard_of(chosen, spec)
        except ValueError:
            print(f"--шард {spec}: нужен вид i/N, 1 <= i <= N", file=sys.stderr)
            return 2
    if "--список" in argv:
        print("\n".join(case.__name__ for case in chosen))
        return 0
    if not chosen:
        print(f"нет случая «{only}» — разбор пуст, это провал")
        return 1
    if not TRAIN.exists():
        print(f"нет {TRAIN}: случаи идут, механизма нет — красные")
    with tempfile.TemporaryDirectory(prefix="проба-поезда-") as raw:
        for case in chosen:
            print(f"— {case.__name__}")
            started = time.monotonic()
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
            print(f"  секунд {time.monotonic() - started:.1f} · {case.__name__}")
    print(f"SELFTEST: {'зелёный' if not failed else 'КРАСНЫЙ'} ({checked} проверок, "
          f"{len(chosen)} случаев, неудач {failed})")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
