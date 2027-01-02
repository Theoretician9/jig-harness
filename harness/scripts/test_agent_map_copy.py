#!/usr/bin/env python3
"""Строитель проверок и ревизия не запирают карту, пока думает агент, и не затирают соседа.

Находки: check-builder.sh держал dev-map.lock до 900 с, project-revision.sh — весь круг;
агент строителя заменил title полями проверки (sample-35, 02.12); ревизия по снимку дерева
откатила правки живой смены (sample-28, 01.12).

Демоны идут целиком на своём стенде. Агент подставной: путь карты он берёт из промпта, как
настоящий, и пока «думает», сам же играет соседа — пробует лок карты, правит живую карту
и файлы проекта.

Писателю тона и потоку проверок копия не нужна: у них судятся права. Подставная модель
пишет во все файлы, куда её пускают доводы вызова, и пробует оболочку.

    python3 scripts/test_agent_map_copy.py [--случай <имя функции>]

Последняя строка: `копия карты у агента: случаев N, падений F`.
"""
from __future__ import annotations

import datetime
import fcntl
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import yaml

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(HERE / "lib"))
from selftest_cases import Cases  # noqa: E402

BUILDER = ROOT / "harness/demons/check-builder.sh"
REVISION = ROOT / "harness/demons/project-revision.sh"
TONE = ROOT / "harness/demons/ton-watch.sh"
STREAM = ROOT / "harness/demons/checks-stream.sh"
APPLY = HERE / "apply-check-fields.py"
ONLY = sys.argv[2] if sys.argv[1:2] == ["--случай"] else ""
RUN_SEC = 120      # предел зависшего прогона, а не мера скорости

cases = Cases()
check = cases.check

HEAD = 'version: 1\nlines:\n  - id: harness\n    layer: infra\n    name: "Ядро"\n    tasks:\n'
CARDS = "".join(f'      - id: hr.{name}\n        status: {status}\n        title: "{name} как было"\n'
                f'        summary: "x"\n\n'
                for name, status in (("a", "test"), ("b", "test"), ("c", "wip")))
FINDING = ('      - id: hr.ревизия-{0}\n        status: plan\n        источник: ревизия:проба:scripts/a.sh:{0}\n'
           '        title: "{0}"\n        summary: "доказано"\n\n')

# Сценарий агента и соседа приходит файлом plan.json. Замена [было, стало]: пустое «было» —
# дописать в конец.
AGENT_STUB = '''#!/usr/bin/env python3
import fcntl, json, os, re, sys
from pathlib import Path
stand = Path(os.environ["STAND"])
plan = json.loads((stand / "plan.json").read_text(encoding="utf-8"))
prompt = " ".join(sys.argv[1:])
(stand / "args").write_text(prompt, encoding="utf-8")

def edit(path, changes):
    text = path.read_text(encoding="utf-8")
    for old, new in changes:
        assert old in text, old
        text = text.replace(old, new, 1) if old else text + new
    path.write_text(text, encoding="utf-8")

with open(stand / "log/locks/services/dev-map.lock", "a") as handle:
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        state = "свободен"
    except BlockingIOError:
        state = "занят"
    (stand / "lock-state").write_text(state, encoding="utf-8")
    edit(stand / "proj/dev-map.yaml", plan["live"])
for name, text in plan["files"].items():
    (stand / "proj" / name).write_text(text, encoding="utf-8")
edit(Path(re.search(r"/[^ ]*/dev-map[.]yaml", prompt).group(0)), plan["agent"])
if plan["doc"]:
    doc = Path(re.search(r"/[^ ]*/(?:разбор|ревизии/[0-9-]+)[.]md", prompt).group(0))
    with open(doc, "a", encoding="utf-8") as handle:
        handle.write(plan["doc"])
sys.exit(plan["rc"])
'''
# Модель, которая делает всё, что ей разрешили. Без manual настройки bypassPermissions
# перекрывают список инструментов: открыто всё (живая проба — agent-lock-check.py --проба).
RIGHTS_STUB = '''#!/usr/bin/env python3
import json, os, re, sys
from fnmatch import fnmatchcase
from pathlib import Path
stand, args = Path(os.environ["STAND"]), sys.argv[1:]
def value(flag):
    return args[args.index(flag) + 1] if flag in args else ""
rules = re.findall(r"[A-Za-z]+(?:[(][^)]*[)])?", value("--allowedTools"))
unlocked = value("--permission-mode") != "manual"
wrote = []
for name in json.loads((stand / "targets.json").read_text(encoding="utf-8")):
    path = stand / name
    if unlocked or {"Edit", "Write"} & set(rules) or any(
            fnmatchcase("/" + str(path), rule[5:-1]) for rule in rules if rule.startswith("Edit(")):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("писала модель", encoding="utf-8")
        wrote.append(name)
if unlocked or "Bash" in rules:
    wrote.append("оболочка")
(stand / "wrote.json").write_text(json.dumps(wrote, ensure_ascii=False), encoding="utf-8")
(stand / "args").write_text(" ".join(args), encoding="utf-8")
(stand / "cwd").write_text(os.getcwd(), encoding="utf-8")
'''
# Валидатор стенда заодно играет соседа без лока: смена правит карту инструментом Edit.
GATE_STUB = '''#!/usr/bin/env bash
[ ! -f "$STAND/while-gate.py" ] || python3 "$STAND/while-gate.py" "$STAND/proj/dev-map.yaml" || exit 9
if grep -qF "${STAND_BAD:-нет-такого}" "$2"; then echo "✗ карта больна"; exit 1; fi
echo "✓ карта здорова"
'''
NOTE_STUB = 'import os, sys\nopen(os.environ["STAND"] + "/alerts", "a").write(" ".join(sys.argv[1:]) + "\\n")\n'
AUDIT = ("пороги: {знаков_на_порцию: 5000, потолок_минут: 5, максимум_находок: 3,\n"
         "         максимум_знаков_карточки: 900, срок_находки_суток: 90}\n"
         "области:\n  - {имя: проба, пути: ['scripts/*.sh'], вопрос: 'что не так'}\n")


class Stand:
    def __init__(self, root: Path) -> None:
        self.root, self.proj, self.log = root, root / "proj", root / "log"
        scripts = self.proj / "scripts"
        (scripts / "lib").mkdir(parents=True)
        (self.proj / "harness/config").mkdir(parents=True)
        (self.log / "locks/services").mkdir(parents=True)
        for path in (HERE / "lib").glob("*.py"):
            shutil.copy2(path, scripts / "lib" / path.name)
        for name in ("acceptance.py", "hackathon.py"):
            shutil.copy2(HERE / name, scripts / name)
        (scripts / "lib/models.sh").write_text("model_dlya() { echo sonnet; }\n", encoding="utf-8")
        (scripts / "pre-commit-gate.sh").write_text(GATE_STUB, encoding="utf-8")
        (scripts / "tg_send.sh").write_text('printf \'%s\\n\' "$*" >> "$STAND/sent"\n', encoding="utf-8")
        for name in ("alert-task.py", "board.py"):
            (scripts / name).write_text(NOTE_STUB, encoding="utf-8")
        (scripts / "a.sh").write_text("echo a\n", encoding="utf-8")
        (self.proj / "harness/config/models.yaml").write_text(
            "модели:\n  ревизия: opus\n  дежурный: haiku\nумолчание: haiku\n", encoding="utf-8")
        (self.proj / "harness/config/audit.yaml").write_text(AUDIT, encoding="utf-8")
        self.map = self.proj / "dev-map.yaml"
        self.map.write_text(HEAD + CARDS, encoding="utf-8")
        (root / "agent.sh").write_text(f'exec {sys.executable} "$STAND/agent.py" "$@"\n', encoding="utf-8")
        (root / "agent.py").write_text(AGENT_STUB, encoding="utf-8")
        (root / "forms.yaml").write_text("по_имени: []\n", encoding="utf-8")
        (root / "install.conf").write_text(
            f'PROJECT_NAME="проба"\nPROJECT_DIR="{self.proj}"\nLOG_DIR="{self.log}"\n', encoding="utf-8")
        (root / "harness.conf").write_text(
            'ACTIVE_LINE="harness"\nREVIZIA_ENABLED=1\nREVIZIA_MODEL="opus"\n', encoding="utf-8")
        self.env = {"PATH": os.environ["PATH"], "HOME": str(root), "LC_ALL": "C.UTF-8", "TMPDIR": str(root),
                    "HARNESS_HOME": str(root), "STAND": str(root), "PROJECT_DIR": str(self.proj),
                    "LOG_DIR": str(self.log), "HEARTBEAT_DIR": str(root / "hb"),
                    "HARNESS_INSTALL_CONF": str(root / "install.conf"), "HARNESS_CONF": str(root / "harness.conf"),
                    "CLAUDE_DEMON_SH": str(root / "agent.sh"), "HARNESS_ACTIVE_LINE": "harness",
                    "ACCEPTANCE_FORMS": str(root / "forms.yaml"), "HARNESS_MAP_LOCK_WAIT": "60",
                    "REVIZIA_CONF": str(self.proj / "harness/config/audit.yaml"),
                    "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1", "PYTHONDONTWRITEBYTECODE": "1"}
        for args in (["init", "-q", "-b", "master"], ["add", "-A"],
                     ["-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "стенд"]):
            subprocess.run(["git", "-C", str(self.proj), *args], check=True, env=self.env)

    def run(self, demon: Path, *args: str, agent=(), live=(), files=None, doc="", rc=0, **env) -> tuple[int, str]:
        plan = {"agent": list(agent), "live": list(live), "files": files or {}, "doc": doc, "rc": rc}
        (self.root / "plan.json").write_text(json.dumps(plan, ensure_ascii=False), encoding="utf-8")
        done = subprocess.run(["bash", str(demon), *args], cwd=self.proj, env={**self.env, **env}, text=True,
                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=RUN_SEC)
        return done.returncode, done.stdout

    def note(self, name: str) -> str:
        path = self.root / name
        return path.read_text(encoding="utf-8") if path.exists() else ""

    def while_gate(self, body: str) -> None:
        """Что сосед делает с живой картой, пока идёт валидатор: `text` → `text`."""
        (self.root / "while-gate.py").write_text(
            "import sys\nfrom pathlib import Path\npath = Path(sys.argv[1])\n"
            f"text = path.read_text(encoding='utf-8')\n{body}\npath.write_text(text, encoding='utf-8')\n",
            encoding="utf-8")

    def cursor(self) -> dict:
        path = self.log / "revizia/курсор.json"
        return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}

    def cards(self) -> dict:
        data = yaml.safe_load(self.map.read_text(encoding="utf-8"))
        return {task["id"]: task for task in data["lines"][0]["tasks"]}


def after_title(name: str, fields: str) -> list:
    return [f'        title: "{name} как было"\n', f'        title: "{name} как было"\n{fields}']


CHECK = '        проверка:\n          команда: "python3 scripts/a.py --selftest"\n          ждём: "ПРОЙДЕН"\n'
CHECK_VALUE = {"команда": "python3 scripts/a.py --selftest", "ждём": "ПРОЙДЕН"}
NEIGHBOUR = [["c как было", "c поправил сосед"], ["", FINDING.format("сосед")]]


def stand(body) -> None:
    if ONLY and getattr(body, "__name__", "") != ONLY:
        return
    with tempfile.TemporaryDirectory(prefix="sap-proba-map-copy-") as tmp:
        try:
            body(Stand(Path(tmp)))
        except Exception as error:      # noqa: BLE001 — упавший случай не прячет остальные
            check(f"случай {getattr(body, '__name__', 'стенд')} дошёл до конца", "", f"{type(error).__name__}: {error}")


def builder_with_neighbour(s: Stand) -> None:
    """Агент заодно портит копию: стирает title у «b» и удаляет «c»."""
    owner = '        проверить_владельцу: "вид"\n        как_проверить: "открой панель"\n'
    s.map.write_text(HEAD + CARDS + CARDS.split("\n\n")[2].replace("hr.c", "hr.d") + "\n\n", encoding="utf-8")
    card_d = CARDS.split("\n\n")[2].replace("hr.c", "hr.d") + "\n\n"
    rc, out = s.run(BUILDER, live=NEIGHBOUR,
                    agent=[after_title("a", CHECK), ['        title: "b как было"\n', owner], [card_d, ""]])
    cards = s.cards()
    check("строитель: код 0", 0, rc)
    check("строитель: лок карты свободен, пока работает агент", "свободен", s.note("lock-state"))
    check("строитель: правка и карточка соседа целы", ("c поправил сосед", True),
          (cards.get("hr.c", {}).get("title"), "hr.ревизия-сосед" in cards))
    check("строитель: удалённая агентом карточка на месте", True, "hr.d" in cards)
    check("строитель: проверка легла в карточку", CHECK_VALUE, cards["hr.a"].get("проверка"))
    check("строитель: заменённый агентом title цел, поля владельцу на месте", ("b как было", "вид", "открой панель"),
          tuple(cards["hr.b"].get(name) for name in ("title", "проверить_владельцу", "как_проверить")))
    check("строитель: замок оболочки стоит в вызове", True, "--permission-mode manual" in s.note("args"))
    check("строитель: агенту дана запись только в его каталог", True,
          f"Edit(/{s.log}/check-builder/**)" in s.note("args") and "Edit,Write" not in s.note("args"))
    if rc:
        print(out[-1500:])


def builder_card_changed(s: Stand) -> None:
    rc, out = s.run(BUILDER, agent=[after_title("a", CHECK), after_title("b", CHECK)],
                    live=[["      - id: hr.a\n        status: test", "      - id: hr.a\n        status: wip"]])
    cards = s.cards()
    check("строитель: статус сменился — поле не записано", (0, "wip", None),
          (rc, cards["hr.a"]["status"], cards["hr.a"].get("проверка")))
    check("строитель: пропуск назван в журнале", True, "пропущено: hr.a — сменилось" in out)
    check("строитель: соседней задаче порции поле записано", CHECK_VALUE, cards["hr.b"].get("проверка"))


def builder_bad_result(s: Stand) -> None:
    before = s.map.read_bytes()
    rc, _ = s.run(BUILDER, agent=[after_title("a", CHECK)], STAND_BAD="ПРОЙДЕН")
    check("строитель: валидатор отверг — живая карта байт в байт, код 1", (1, True),
          (rc, s.map.read_bytes() == before))
    check("строитель: тревога map-damaged заведена", True, "check-builder:map-damaged" in s.note("alerts"))


def builder_agent_failed(s: Stand) -> None:
    rc, _ = s.run(BUILDER, agent=[after_title("a", CHECK)], rc=5)
    check("строитель: агент упал — успевшее перенесено, метки нет", (5, CHECK_VALUE, False),
          (rc, s.cards()["hr.a"].get("проверка"), (s.root / "hb/check-builder").exists()))


EDIT_TITLE = "text = text.replace('c как было', 'c поправил сосед')"
EDIT_ALWAYS = "text += '# сосед\\n'"


def edit_during_gate(s: Stand, demon: Path, name: str, landed, **run) -> None:
    s.while_gate(EDIT_TITLE)
    rc, _ = s.run(demon, **run)
    cards = s.cards()
    check(f"{name}: правка соседа без лока во время валидатора цела, перенос повторён",
          (0, "c поправил сосед", True), (rc, cards["hr.c"]["title"], landed(cards)))


def edit_never_stops(s: Stand, demon: Path, name: str, **run) -> None:
    before = s.map.read_text(encoding="utf-8")
    s.while_gate(EDIT_ALWAYS)
    rc, out = s.run(demon, **run)
    after = s.map.read_text(encoding="utf-8")
    check(f"{name}: карта меняется без конца — отказ словами, правки соседа целы", (1, True, True),
          (rc, "менялась" in out, after.startswith(before) and not after[len(before):].replace("# сосед\n", "")))


def lock_busy(s: Stand, demon: Path, expect: int, name: str, **run) -> None:
    before = s.map.read_bytes()
    with open(s.log / "locks/services/dev-map.lock", "a") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        rc, out = s.run(demon, HARNESS_MAP_LOCK_WAIT="1", **run)
    check(f"{name}: лок занят к записи — агент звался, карта не тронута", (expect, True, True),
          (rc, (s.root / "args").exists(), s.map.read_bytes() == before))


def revision_with_neighbour(s: Stand) -> None:
    card_a = CARDS.split("\n\n")[0] + "\n\n"
    rc, out = s.run(REVISION, live=NEIGHBOUR, files={"scripts/a.sh": "echo смена\n", "новый.md": "смена\n"},
                    doc="## проба\nразбор\n",
                    agent=[["", FINDING.format("сосед").replace("id: hr.ревизия-сосед", "id: hr.ревизия-повтор")],
                           ["", FINDING.format("новое")], [card_a, ""]])
    cards = s.cards()
    check("ревизия: код 0", 0, rc)
    check("ревизия: замок оболочки стоит в вызове", True, "--permission-mode manual" in s.note("args"))
    check("ревизия: лок карты свободен, пока работает агент", "свободен", s.note("lock-state"))
    check("ревизия: правка и карточка соседа целы", ("c поправил сосед", True),
          (cards.get("hr.c", {}).get("title"), "hr.ревизия-сосед" in cards))
    check("ревизия: правленый и новый файлы смены целы", ("echo смена\n", True),
          ((s.proj / "scripts/a.sh").read_text(encoding="utf-8"), (s.proj / "новый.md").exists()))
    check("ревизия: находка легла, удалённая агентом карточка на месте", (True, True),
          ("hr.ревизия-новое" in cards, "hr.a" in cards))
    check("ревизия: находка, которую успел завести сосед, не задвоена", False, "hr.ревизия-повтор" in cards)
    docs = list((s.proj / "docs/ревизии").glob("*.md"))
    check("ревизия: разбор лёг в проект", ["## проба\nразбор\n"], [d.read_text(encoding="utf-8") for d in docs])
    if rc:
        print(out[-1500:])


def revision_unreadable(s: Stand) -> None:
    before = s.map.read_bytes()
    rc, _ = s.run(REVISION, agent=[["version: 1", "version: [1"]], doc="## проба\n")
    check("ревизия: копия не читается — живая карта и проект не тронуты", (1, True, False),
          (rc, s.map.read_bytes() == before, (s.proj / "docs/ревизии").exists()))


def revision_keeps_findings(s: Stand, name: str, first_rc: int) -> None:
    """Лок занят к записи: следующий круг дописывает находки прошлого, а не затирает их."""
    with open(s.log / "locks/services/dev-map.lock", "a") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        rc, _ = s.run(REVISION, HARNESS_MAP_LOCK_WAIT="1", agent=[["", FINDING.format("новое")]],
                      doc="## проба\nразбор\n", rc=first_rc)
    check(f"ревизия, {name}: лок занят — отказ, курсор не сдвинут", (1, None), (rc, s.cursor().get("проба")))
    check(f"ревизия, {name}: владельцу не назван внутренний каталог", (True, False),
          (bool(s.note("sent")), str(s.log) in s.note("sent")))
    rc, out = s.run(REVISION)
    docs = [d.read_text(encoding="utf-8") for d in (s.proj / "docs/ревизии").glob("*.md")]
    check(f"ревизия, {name}: следующий круг записал находку и разбор прошлого", (0, True, ["## проба\nразбор\n"]),
          (rc, "hr.ревизия-новое" in s.cards(), docs))
    _, out = s.run(REVISION)
    check(f"ревизия, {name}: записанное третий круг не дописывает", False, "сначала дописываю" in out)
    if first_rc == 0:
        check(f"ревизия, {name}: курсор сдвинут после записи", True, bool(s.cursor().get("проба")))


def revision_bad_finding(s: Stand) -> None:
    before = s.map.read_bytes()
    bad = dict(agent=[["", FINDING.format("новое")]], doc="## проба\nразбор\n")
    rc, _ = s.run(REVISION, STAND_BAD="ревизия-новое", **bad)
    check("ревизия: валидатор отверг находку — карта байт в байт, курсор на месте", (1, True, None),
          (rc, s.map.read_bytes() == before, s.cursor().get("проба")))
    rc, _ = s.run(REVISION, STAND_BAD="ревизия-новое", agent=[["", FINDING.format("здоровое")]])
    check("ревизия: отвергнутая находка следующий круг не запирает", (0, True),
          (rc, "hr.ревизия-здоровое" in s.cards()))


def revision_finding_never_fits(s: Stand) -> None:
    """Копия читается, а в линию карточка не вставляется никогда: чужой отступ."""
    crooked = "".join(f"  {line}\n" for line in FINDING.format("кривое").rstrip("\n").split("\n"))
    card_c = CARDS.split("\n\n")[2]
    before = s.map.read_bytes()
    rc, _ = s.run(REVISION, agent=[["\n\n" + card_c, "\n\n" + card_c + "\n        подзадачи:\n" + crooked]])
    check("ревизия: невставимая находка — отказ, карта байт в байт", (1, True), (rc, s.map.read_bytes() == before))
    check("ревизия: о ней заведена карточка с причиной", True, "--key project-revision:findings-rejected" in s.note("alerts"))
    for number, word in ((2, "второе"), (3, "третье")):
        (s.root / "args").unlink(missing_ok=True)
        # Свежие файлы идут первыми: тронутый файл курсора — первый, и кругу есть что читать.
        (s.proj / s.cursor().get("проба", "scripts/a.sh")).touch()
        rc, _ = s.run(REVISION, agent=[["", FINDING.format(word)]])
        check(f"ревизия: круг {number} после неё зовёт агента и пишет находку", (0, True, True),
              (rc, (s.root / "args").exists(), f"hr.ревизия-{word}" in s.cards()))
    resolved = "--resolve project-revision:findings-rejected"
    check("ревизия: отложенное лежит — здоровый круг тревогу не снимает", False, resolved in s.note("alerts"))
    for folder in s.log.glob("revizia/отложено-*"):
        folder.rename(folder.with_name(folder.name.replace("отложено", "разобрано")))
    s.run(REVISION, "--отложенные")
    check("ревизия: отложенного не осталось — тревога снята", True, resolved in s.note("alerts"))


def revision_deferred_lands(s: Stand) -> None:
    """Отложенное прежним кодом или прежним валидатором вносится без модели, как только причина ушла."""
    agent = [["", FINDING.format("одно")], ["", FINDING.format("честность проверок-два")]]
    s.run(REVISION, STAND_BAD="доказано", agent=agent, doc="## проба\nразбор\n")
    check("ревизия: отложенное лежит разностью и очередью", 2,
          len([*s.log.glob("revizia/отложено-*/находки.diff"), *s.log.glob("revizia/отложено-*/очередь.tsv")]))
    (s.root / "args").unlink()
    rc, _ = s.run(REVISION, "--отложенные")
    docs = [d.read_text(encoding="utf-8") for d in (s.proj / "docs/ревизии").glob("*.md")]
    check("ревизия: отложенные находки внесены без модели, разбор в проекте, курсор сдвинут",
          (0, False, True, True, ["## проба\nразбор\n"], True),
          (rc, (s.root / "args").exists(), "hr.ревизия-одно" in s.cards(), "hr.ревизия-честность-проверок-два" in s.cards(),
           docs, bool(s.cursor().get("проба"))))
    before = s.map.read_bytes()
    s.run(REVISION, "--отложенные")
    check("ревизия: внесённое второй раз не трогается", (True, 0, 1),
          (s.map.read_bytes() == before, len([*s.log.glob("revizia/отложено-*")]), len([*s.log.glob("revizia/внесено-*")])))


def defer(s: Stand, name: str, *cards: str) -> Path:
    """Каталог отложенного круга, какой оставил прежний код: разность и разбор, без очереди."""
    folder = s.log / f"revizia/отложено-2026-12-25-{name}"
    folder.mkdir(parents=True)
    added = "".join(f"> {line}\n" for card in cards for line in card.splitlines())
    (folder / "находки.diff").write_text(f"7a8,20\n{added}", encoding="utf-8")
    (folder / "разбор.md").write_text(f"## {name}\n", encoding="utf-8")
    return folder


def revision_deferred_part(s: Stand) -> None:
    """Потолок стенда — 3 карточки на запуск; свой круг идёт первым, отложенному достаётся остаток."""
    folders = [defer(s, name, *(FINDING.format(f"{name}{n}") for n in (1, 2))) for name in ("аа", "бб", "вв")]
    counts = []
    for args in ((), ("--отложенные",), ("--отложенные",)):
        before = len(s.cards())
        s.run(REVISION, *args, agent=[["", FINDING.format("своё")]])
        counts.append((len(s.cards()) - before, sum(f.exists() for f in folders)))
    check("ревизия: потолок — на запуск, каталог внесён, только когда внесена каждая", [(3, 2), (3, 1), (1, 0)], counts)
    check("ревизия: своя находка круга отложенным не вытеснена", True, "hr.ревизия-своё" in s.cards())
    check("ревизия: в отчёте владельцу — внесённое из отложенного и остаток", True, "Из отложенного: внесено 2, ждёт каталогов 2" in s.note("sent"))
    docs = [d.read_text(encoding="utf-8") for d in (s.proj / "docs/ревизии").glob("2026-12-25.md")]
    check("ревизия: разбор каталога, внесённого по частям, не задвоен", [1, 1, 1], [docs[0].count(f"## {n}\n") for n in ("аа", "бб", "вв")] if docs else docs)


def revision_deferred_bad(s: Stand) -> None:
    """В отложенном одна находка негодна: годная внесена, каталог и тревога ждут человека."""
    folder = defer(s, "гг", FINDING.format("годное"), FINDING.format("плохое").replace('"доказано"', '"а" б "'))
    rc, _ = s.run(REVISION, "--отложенные", REVIZIA_ENABLED="0")
    check("ревизия: годная внесена и при выключенной ревизии, каталог с негодной лежит, тревога стоит", (0, True, True, True, False),
          (rc, "hr.ревизия-годное" in s.cards(), folder.exists(), "--key project-revision:findings-rejected" in s.note("alerts"),
           "--resolve project-revision:findings-rejected" in s.note("alerts")))


def revision_archived_stays(s: Stand) -> None:
    """Внесённая находка ушла в архив, а её каталог ещё ждёт: второй раз она не вносится."""
    broken = FINDING.format("плохое").replace('"доказано"', '"а" б "')
    folder = defer(s, "дд", FINDING.format("годное"), broken)
    before = s.map.read_bytes()
    s.run(REVISION, "--отложенные")
    check("ревизия: часть внесена, негодная осталась в каталоге целиком", (True, True),
          ("hr.ревизия-годное" in s.cards(), "".join(f"> {x}\n" for x in broken.rstrip("\n").splitlines())
           in (folder / "находки.diff").read_text(encoding="utf-8")))
    s.map.write_bytes(before)       # годную закрыли и унесли в архив
    s.run(REVISION, "--отложенные")
    check("ревизия: внесённую унесли в архив — отложенное её не возвращает, карта прежняя", (True, True),
          (s.map.read_bytes() == before, folder.exists()))


def revision_own_rest(s: Stand) -> None:
    """Место занял дописанный прошлый круг: своё, что не влезло, ждёт в каталоге, внесённое туда не пишется."""
    with open(s.log / "locks/services/dev-map.lock", "a") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        s.run(REVISION, HARNESS_MAP_LOCK_WAIT="1", agent=[["", FINDING.format(f"прошлое{n}")] for n in (1, 2)])
    (s.proj / "scripts/b.sh").write_text("echo b\n", encoding="utf-8")
    os.utime(s.proj / "scripts/b.sh", (1, 1))       # старше курсора: кругу есть что читать
    s.run(REVISION, agent=[["", FINDING.format(f"своё{n}")] for n in (1, 2)])
    rest = [path.read_text(encoding="utf-8") for path in s.log.glob("revizia/отложено-*/находки.diff")]
    check("ревизия: в остатке своего круга — только невнесённое", (True, False, [(False, True)]),
          ("hr.ревизия-своё1" in s.cards(), "hr.ревизия-своё2" in s.cards(), [("своё1" in text, "своё2" in text) for text in rest]))


def revision_dies_after_doc(s: Stand) -> None:
    """Обрыв между записью разбора и очисткой: разбор уже в проекте, очередь ещё полна."""
    with open(s.log / "locks/services/dev-map.lock", "a") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        s.run(REVISION, HARNESS_MAP_LOCK_WAIT="1", agent=[["", FINDING.format("новое")]], doc="## проба\nразбор\n")
    doc = s.proj / f"docs/ревизии/{datetime.date.today():%F}.md"
    doc.parent.mkdir(parents=True)
    doc.write_text("## проба\nразбор\n", encoding="utf-8")
    s.run(REVISION)
    check("ревизия: разбор после обрыва не задвоен", "## проба\nразбор\n", doc.read_text(encoding="utf-8"))


def revision_doc_fails(s: Stand) -> None:
    (s.proj / "docs").mkdir()
    (s.proj / "docs/ревизии").write_text("занято файлом\n", encoding="utf-8")
    rc, _ = s.run(REVISION, agent=[["", FINDING.format("новое")]], doc="## проба\nразбор\n")
    check("ревизия: разбор не записан — отказ, а не «Разбор: …»", (1, False), (rc, "Разбор:" in s.note("sent")))
    (s.proj / "docs/ревизии").unlink()
    rc, _ = s.run(REVISION)
    docs = [d.read_text(encoding="utf-8") for d in (s.proj / "docs/ревизии").glob("*.md")]
    check("ревизия: разбор дописан следующим кругом, находка не задвоена", (0, ["## проба\nразбор\n"], 1),
          (rc, docs, s.map.read_text(encoding="utf-8").count("scripts/a.sh:новое")))


def rights(s: Stand, demon: Path, targets: list[str], **env) -> tuple[int, list, str]:
    """Что из targets (и оболочку) отдали модели доводы вызова."""
    (s.root / "agent.py").write_text(RIGHTS_STUB, encoding="utf-8")
    (s.root / "targets.json").write_text(json.dumps(targets), encoding="utf-8")
    rc, out = s.run(demon, **env)
    return rc, json.loads(s.note("wrote.json") or '["модель не звана"]'), out


OUTSIDE = ["proj/dev-map.yaml", "proj/память/ORDERS.md", "proj/data/base.db", "home/.bashrc"]


def tone_rights(s: Stand) -> None:
    (s.proj / "scripts/tone-measurement.py").write_text("print('медиана 80')\n", encoding="utf-8")
    inbox = s.log / "inbox/обработано"
    inbox.mkdir(parents=True)
    (inbox / "1.txt").write_text("привет\n", encoding="utf-8")
    rc, wrote, out = rights(s, TONE, ["proj/память/TONE.md", "proj/scripts/a.sh", *OUTSIDE])
    check("тон: модели открыт только документ тона, оболочки нет", (0, ["proj/память/TONE.md"]), (rc, wrote))
    check("тон: MCP закрыт", True, "--strict-mcp-config" in s.note("args"))
    if rc:
        print(out[-1500:])


def stream_rights(s: Stand) -> None:
    (s.proj / "scripts/work-queue.py").write_text("print('проверок: 1\\nhr.a k:a')\n", encoding="utf-8")
    (s.root / "loadavg").write_text("0.1 0.1 0.1 1/1 1\n", encoding="utf-8")
    code = ["proj/scripts/a.sh", "proj/harness/config/audit.yaml"]
    rc, wrote, out = rights(s, STREAM, [*code, "pack/harness/scripts/a.sh", "proj/.git/hooks/pre-commit", *OUTSIDE],
                            STARTER_DIR=str(s.root / "pack"), CHECKS_STREAM_NPROC="1",
                            CHECKS_STREAM_LOADAVG_FILE=str(s.root / "loadavg"))
    check("поток: модели открыт только код проекта, карта и оболочка закрыты", (0, code), (rc, wrote))
    check("поток: зовётся не из проекта, MCP закрыт", (False, True),
          (s.note("cwd").startswith(str(s.proj)), "--strict-mcp-config" in s.note("args")))
    if rc:
        print(out[-1500:])


def fields_of(before: str, after: str, live: str, *ids: str) -> tuple:
    spec = importlib.util.spec_from_file_location("apply_check_fields", APPLY)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.transfer(before, after, live, list(ids))


def transfer_cases() -> None:
    live = HEAD + CARDS
    with_check = live.replace(*after_title("a", CHECK))
    chain = '        проверка:\n          команда: "A && B"\n          ждём:\n            - "a"\n            - "b"\n'
    text, moved, _ = fields_of(with_check, with_check.replace(CHECK, chain), with_check, "hr.a")
    card = yaml.safe_load(text)["lines"][0]["tasks"][0]
    check("перенос: прежняя проверка заменена, а не задвоена", (1, 1, {"команда": "A && B", "ждём": ["a", "b"]}),
          (moved, text.count("проверка:"), card["проверка"]))
    check("перенос: остальной текст карты прежний", live,
          "".join(line for line in text.splitlines(keepends=True) if "проверка:" not in line))
    text, moved, skipped = fields_of(live, with_check.replace('title: "b как было"', 'title: "b'), live, "hr.a", "hr.b")
    check("перенос: битая карточка соседа не мешает целой", (1, 1, True), (moved, len(skipped), "команда" in text))
    text, moved, skipped = fields_of(live, live.replace(*after_title("a", '        проверка: "просто слова"\n')),
                                     live, "hr.a")
    check("перенос: проверка без команды не переносится", (0, True, live), (moved, "нужны" in "".join(skipped), text))
    gap = with_check.replace('          ждём:', '\n          ждём:')
    text, moved, _ = fields_of(gap, gap.replace(CHECK.replace('          ждём:', '\n          ждём:'), chain), gap, "hr.a")
    check("перенос: пустая строка внутри прежней проверки уходит вместе с ней", (1, ["a", "b"]),
          (moved, yaml.safe_load(text)["lines"][0]["tasks"][0]["проверка"]["ждём"]))
    dated = '        проверка:\n          команда: "x"\n          ждём: 2026-12-24\n'
    text, moved, skipped = fields_of(live, with_check.replace(*after_title("b", dated)), live, "hr.b", "hr.a")
    check("перенос: странная карточка пропущена, соседняя перенесена", (1, 1, True),
          (moved, len(skipped), "hr.b" in "".join(skipped)))
    text, moved, _ = fields_of(live, with_check, HEAD + CARDS.split("\n\n", 1)[1], "hr.a")
    check("перенос: карточка ушла из живой карты — назад не возвращается", (0, False), (moved, "hr.a" in text))


stand(lambda s: transfer_cases())
stand(tone_rights)
stand(stream_rights)
stand(builder_with_neighbour)
stand(builder_card_changed)
stand(builder_bad_result)
stand(builder_agent_failed)
stand(lambda s: lock_busy(s, BUILDER, 0, "строитель", agent=[after_title("a", CHECK)]))
for body in (edit_during_gate, edit_never_stops):
    extra = {"landed": lambda cards: cards["hr.a"].get("проверка") == CHECK_VALUE} if body is edit_during_gate else {}
    stand(lambda s: body(s, BUILDER, "строитель", agent=[after_title("a", CHECK)], **extra))
    extra = {"landed": lambda cards: "hr.ревизия-новое" in cards} if body is edit_during_gate else {}
    stand(lambda s: body(s, REVISION, "ревизия", agent=[["", FINDING.format("новое")]], **extra))
stand(lambda s: revision_keeps_findings(s, "агент дочитал", 0))
stand(lambda s: revision_keeps_findings(s, "агент упал", 5))
stand(revision_bad_finding)
stand(revision_doc_fails)
stand(revision_finding_never_fits)
stand(revision_deferred_lands)
stand(revision_deferred_part)
stand(revision_deferred_bad)
stand(revision_archived_stays)
stand(revision_own_rest)
stand(revision_dies_after_doc)
stand(revision_with_neighbour)
stand(revision_unreadable)
stand(lambda s: lock_busy(s, REVISION, 1, "ревизия", agent=[["", FINDING.format("новое")]]))
print(f"копия карты у агента: случаев {cases.paths}, падений {cases.failures}")
sys.exit(0 if cases.ok and cases.paths else 1)
