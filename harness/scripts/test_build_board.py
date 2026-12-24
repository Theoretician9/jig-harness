#!/usr/bin/env python3
"""Проверка снимка доски канбана (`build-board.py`, спека hr.kanban §3).

Откуда взято. Владелец 13.10.2026: «все задачи … на какой они стадии (весь
пайплайн) были на канбане и чтобы прям точно это соблюдалось … железобетонно».
Стадия нигде не записана — её при коммите выводит гейт `check-pipeline.py`.
Любая вторая реализация «стадии» для экрана разойдётся с ним молча, и владелец
закроет задачу по доске, а упрётся в красные ворота. Поэтому тест судит две
вещи: каждая строка таблицы §3.2 даёт свою колонку и пилюлю, и доска говорит
то же, что гейт (§7.1, приложение Б2).

Всё — на своих фикстурах во временном каталоге: своя карта, свои бумаги, свой
LOG_DIR, свой PANEL_STATE_DIR, свой harness.conf. Живая карта и боевые журналы
не читаются и не пишутся: `беды_одобрения` дописывает журнал одобрений, и тест
без своего LOG_DIR писал бы в боевой (контракт, Б12).

Судья (`judge`) — свежая копия модуля гейта, у которой подменено ровно то, что
считает цену по git: модуль цены отдаёт признаки коммитов из таблицы теста. Шаг
«мутации» судится настоящей историей: корень фикстуры — свой git с коммитом
механизма. Остальное — НАСТОЯЩИЕ функции гейта (`долг_задачи`, `шаги_для_задачи`, `корень_бумаг`,
`беды_в_двух_корнях`, `spec_approval.беды_одобрения`): доска и гейт обязаны
говорить одно, а сверка с переписанной копией гейта зеленела бы всегда.
Корни гейта (`КОРЕНЬ` и корень бумаг `БУМАГИ`) переставлены на каталог фикстуры — значит снимок обязан
брать модуль цены через `judge._модуль_цены()`, карточки — через
`judge._все_карточки()` и корень бумаг — через `judge.корень_бумаг()`.

Прогон:
    python3 scripts/test_build_board.py
Последняя строка: «ДОСКА: путей N, неудач M»; код 0 — все пути зелёные.
"""
import contextlib
import importlib.util
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import traceback
import types
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
TMP = Path(tempfile.mkdtemp(prefix="test-build-board-"))
ROOT = TMP / "repo"
LOGS = TMP / "log"
PANEL = TMP / "panel-state"
for directory in (ROOT, LOGS / "inbox" / "обработано", PANEL):
    directory.mkdir(parents=True, exist_ok=True)

# Окружение ставится ДО импорта гейта: журнал обходов и путь harness.conf
# вычисляются при импорте, и поздняя подмена увела бы их на боевые места.
HARNESS_CONF = TMP / "harness.conf"
HARNESS_CONF.write_text('PRODUCT_REPO=""\nAUTOMATION_LEVEL="partial"\nACTIVE_LINE=""\n',
                        encoding="utf-8")
INSTALL_CONF = TMP / "install.conf"
SECRETS = TMP / "secrets"
SECRETS.mkdir()
SECRET_VALUE = "deadbeefcafebabe0123456789abcdef01234567"  # не-секрет: образец больного случая
(SECRETS / "probe_key").write_text(SECRET_VALUE + "\n", encoding="utf-8")
INSTALL_CONF.write_text(f'LOG_DIR="{LOGS}"\nPANEL_STATE_DIR="{PANEL}"\n'
                        f'STATE_DIR="{TMP / "state"}"\nSECRETS_DIR="{SECRETS}"\n', encoding="utf-8")
os.environ.update({
    "HARNESS_CONF": str(HARNESS_CONF),
    "HARNESS_INSTALL_CONF": str(INSTALL_CONF),
    "LOG_DIR": str(LOGS),
    "HARNESS_LOG_DIR": str(LOGS),
    "PANEL_STATE_DIR": str(PANEL),
    "AUTOMATION_LEVEL": "partial",
    "HARNESS_ACTIVE_LINE": "",
})
os.environ.pop("PRODUCT_REPO", None)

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


def check(condition: bool, good: str, bad: str) -> None:
    if condition:
        path_ok(good)
    else:
        path_bad(bad)


def finish() -> None:
    shutil.rmtree(TMP, ignore_errors=True)
    print(f"ДОСКА: путей {paths}, неудач {failures}")
    sys.exit(1 if failures else 0)


def load(name: str, file: Path):
    spec = importlib.util.spec_from_file_location(name, file)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# ── фикстура: карта, бумаги, журналы ──────────────────────────────────────
import yaml  # noqa: E402

STARTED = {"started": "2026-10-10"}   # позже всех дат «шаги_включены»: судятся все шаги
DEPTH = {"уровень": "крупная", "характер": "разработка", "кем": "проба", "когда": "2026-10-10"}
LONG = "ключ " + "deadbeefcafebabe0123456789abcdef01234567" + " " + "длинный текст пробы " * 300  # не-секрет: образец
SOURCE_ID = "1790000000.000000001"


def card(task_id: str, status: str, **fields) -> dict:
    return {"id": task_id, "status": status, "title": f"проба {task_id}",
            "owner_testable": True, "when": dict(STARTED), **fields}


def wip(task_id: str, spec: str, **fields) -> dict:
    return card(task_id, "wip", глубина=dict(DEPTH), spec=spec, **fields)


HARNESS_TASKS = [
    card("t.plan", "plan", источник="ревизия:проба:scripts/x.py:строка как есть"),
    card("t.backlog", "беклог"),
    card("t.queued", "plan", глубина=dict(DEPTH), spec="docs/specs/t-queued.md"),
    card("t.nodepth", "wip", spec="docs/specs/t-nodepth.md"),
    wip("t.small", "docs/specs/t-small.md"),
    wip("t.debt", "docs/specs/t-debt.md"),
    wip("t.debt2", "docs/specs/t-debt2.md"),
    wip("t.approval", "docs/specs/t-approval.md"),
    wip("t.approval2", "docs/specs/t-approval2.md"),
    wip("t.allpapers", "docs/specs/t-all.md", источник=f"inbox:{SOURCE_ID}"),
    wip("t.gitmute", "docs/specs/t-gitmute.md"),
    card("t.nospec", "wip", глубина=dict(DEPTH)),
    wip("t.named", "docs/specs/t-named.md", бумаги={"план": "docs/plans/общий-план.md"}),
    wip("t.nocode", "docs/specs/t-nocode.md"),
    # Объявлена «обычная», цена коммитов крупная, плана нет: гейт при закрытии
    # судит по «крупной» и плана потребует (ревью кода, B-1).
    card("t.obych", "wip", spec="docs/specs/t-obych.md", глубина=dict(DEPTH, уровень="обычная")),
    # Характер «починка» оставляет тесты и ревью кода: спека и план не положены.
    card("t.fix", "wip", глубина=dict(DEPTH, характер="починка")),
    card("t.test1", "test", чем_подтверждено="селфтест 12 путей и живой прогон",
         глубина=dict(DEPTH), spec="docs/specs/t-test1.md"),
    card("t.test2", "test"),
    # Мелкая по цене задача в test без бумаг «крупной»: гейт их не требовал.
    card("t.smalltest", "test", глубина=dict(DEPTH, уровень="мелкая"), spec="docs/specs/t-smalltest.md"),
    card("t.accepted", "принято"),
    card("t.done", "done", tested_at="2026-10-12", глубина=dict(DEPTH), spec="docs/specs/t-done.md"),
    card("t.weird", "почти"),
    card("t.blockedplan", "plan", blocked="ключ от владельца"),
    card("t.blockedtwice", "plan", blocked="ждёт владельца: ребут"),
    wip("t.blockedwip", "docs/specs/t-blockedwip.md", blocked="чужая поставка"),
]
PRODUCT_TASKS = [wip("t.product", "docs/specs/t-product.md")]
MAP = {"version": 1, "lines": [
    {"id": "harness", "layer": "infra", "name": "Харнес", "tasks": HARNESS_TASKS},
    {"id": "product", "layer": "product", "name": "Продукт", "tasks": PRODUCT_TASKS},
]}
MAP_PATH = ROOT / "dev-map.yaml"
MAP_PATH.write_text(yaml.safe_dump(MAP, allow_unicode=True, sort_keys=False), encoding="utf-8")
ALL_IDS = [t["id"] for line in MAP["lines"] for t in line["tasks"]]

ARCHIVE = {"version": 1, "lines": [{"id": "harness", "tasks": [
    card("t.old1", "done", closed_reason="проба"), card("t.old2", "plan", closed_reason="проба")]}]}
(ROOT / "docs").mkdir(parents=True, exist_ok=True)
(ROOT / "docs" / "dev-map-archive.yaml").write_text(
    yaml.safe_dump(ARCHIVE, allow_unicode=True, sort_keys=False), encoding="utf-8")


def put(relative: str, text: str = "бумага пробы\n") -> None:
    target = ROOT / relative
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8")


def papers(task_id: str, spec_stem: str, steps: list) -> None:
    """Кладёт бумаги шагов по конвенции гейта (`_где_артефакт`)."""
    where = {
        "спека": f"docs/specs/{spec_stem}.md",
        "ревью_спеки": f"docs/specs/{spec_stem}-REVIEW.md",
        "ревью_кода": f"docs/specs/{spec_stem}-CODE-REVIEW.md",
        "контракт": f".tasks/{task_id}/pretask.yaml",
        "план": f".tasks/{task_id}/план.md",
        "мутации": f".tasks/{task_id}/мутации.log",
        "безопасность": f".tasks/{task_id}/безопасность.yaml",
    }
    for step in steps:
        put(where[step])


SPEC_ONLY = ["спека", "ревью_спеки"]
# «безопасность» сюда НЕ входит, пока шаг не включён в живом пульте: доска берёт
# шаги из него, и бумага шага, которого там нет, не отмечается.
ALL_PAPERS = ["спека", "ревью_спеки", "контракт", "план", "ревью_кода", "мутации"]
papers("t.small", "t-small", SPEC_ONLY)
papers("t.debt", "t-debt", SPEC_ONLY)
papers("t.debt2", "t-debt2", SPEC_ONLY + ["план", "контракт"])
papers("t.nocode", "t-nocode", SPEC_ONLY + ["план", "контракт"])
papers("t.test1", "t-test1", ALL_PAPERS)
papers("t.obych", "t-obych", ["спека", "ревью_спеки", "контракт", "ревью_кода", "мутации"])
put(".tasks/t.fix/harness-code-review.md")
papers("t.done", "t-done", SPEC_ONLY)
papers("t.smalltest", "t-smalltest", SPEC_ONLY)
papers("t.approval", "t-approval", SPEC_ONLY)
papers("t.approval2", "t-approval2", ALL_PAPERS)
papers("t.allpapers", "t-all", ALL_PAPERS)
papers("t.gitmute", "t-gitmute", SPEC_ONLY)
papers("t.blockedwip", "t-blockedwip", SPEC_ONLY)
papers("t.named", "t-named", ["спека", "ревью_спеки", "контракт"])
put("docs/plans/общий-план.md")
put(".tasks/t.allpapers/журнал.md", LONG)
(LOGS / "inbox" / "обработано" / f"{SOURCE_ID}.txt").write_text(LONG, encoding="utf-8")


def git_root(*args: str) -> str:
    done = subprocess.run(["git", "-C", str(ROOT), "-c", "user.name=p", "-c", "user.email=p@p",
                           *args], check=True, capture_output=True, text=True)
    return done.stdout.strip()


# Шаг «мутации» читает историю git корня бумаг (acceptance.mutation_paper_debts),
# а не признаки цены, поэтому механизм задачи здесь — настоящий коммит с Dev-Map.
# t.done тронула механизм без бумаги: её долг мутаций назовёт сам гейт.
MECHANISM = "scripts/mechanism.txt"
MUTATION_TABLE = "harness/config/probe-mutations.yaml"
GREEN_PAPER_TASKS = ("t.test1", "t.obych", "t.approval2", "t.allpapers")
put(MECHANISM)
put(MUTATION_TABLE, yaml.safe_dump({"пробы": {"scripts/probe.txt": {"механизм": MECHANISM, "мутация": "s/а/б/"}}},
                                   allow_unicode=True))
git_root("init", "-q")
# Коммит механизма — не корневой: шаг судит механизм, пока в нём живы строки задачи
# (task_changed_lines), а разница считается от родителя первого коммита задачи —
# у корневого коммита родителя нет, и механизм выпал бы из шага.
git_root("commit", "-q", "--allow-empty", "-m", "база")
git_root("add", MECHANISM, MUTATION_TABLE)
git_root("commit", "-qm", "механизм\n\n" + "\n".join(f"Dev-Map: {t}" for t in (*GREEN_PAPER_TASKS, "t.done")))
for task_id in GREEN_PAPER_TASKS:
    put(f".tasks/{task_id}/мутации.log",
        f"коммит {git_root('rev-parse', 'HEAD')}\n--- {MECHANISM}\nпокраснели как надо 1, дыр 0\n")

# Журнал одобрений спек: у одних задач слово владельца есть, у t.approval2
# спека отправлена, но слова нет, у t.approval не отправлена вовсе.
journal = []
for task_id in ("t.debt", "t.debt2", "t.allpapers", "t.blockedwip", "t.named", "t.nocode", "t.obych", "t.fix"):
    journal.append({"ts": "2026-10-11T10:00:00", "событие": "отправлена", "задача": task_id})
    journal.append({"ts": "2026-10-11T11:00:00", "событие": "одобрена", "задача": task_id,
                    "сказано": "2026-10-11T11:00:00"})
journal.append({"ts": "2026-10-12T09:30:00", "событие": "отправлена", "задача": "t.approval2"})
(LOGS / "спеки-владельцу.jsonl").write_text(
    "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in journal), encoding="utf-8")
(LOGS / "skills.jsonl").write_text(json.dumps(
    {"ts": "2026-10-12T08:00:00Z", "skill": "plan-writing", "task": "t.allpapers",
     "откуда_задача": "карта", "источник": "хук", "успех": True}, ensure_ascii=False) + "\n",
    encoding="utf-8")

# Признаки коммитов по задаче — вместо git. None — «git молчит» (форма
# настоящего `признаки_задачи`), {"коммитов": 0} — работы не было.
BIG = {"коммитов": 3, "сторож_или_гейт": True, "код_продукта": True}
MID = {"коммитов": 1, "сторож_или_гейт": True}
FEATURES = {task_id: dict(BIG) for task_id in ALL_IDS}
FEATURES["t.small"] = dict(MID)
FEATURES["t.gitmute"] = None
FEATURES["t.nocode"] = {"коммитов": 0}
FEATURES["t.smalltest"] = dict(MID)

_loaded = 0


def make_judge(root: Path, features: dict):
    """Свежая копия гейта: корень — фикстура, git заменён таблицей признаков."""
    global _loaded
    _loaded += 1
    gate = load(f"check_pipeline_probe_{_loaded}", HERE / "check-pipeline.py")
    real_price = getattr(gate, "_модуль_цены")()
    fake_price = types.SimpleNamespace(
        **{name: value for name, value in vars(real_price).items() if not name.startswith("__")})

    def fake_features(task_id, *args, **kwargs):
        return features.get(task_id, {"коммитов": 0})

    setattr(fake_price, "признаки_задачи", fake_features)
    setattr(gate, "_модуль_цены", lambda: fake_price)
    setattr(gate, "КОРЕНЬ", root)
    setattr(gate, "БУМАГИ", root)
    setattr(gate.spec_approval, "КОРЕНЬ", root)
    return gate, fake_price


def joined(pills) -> str:
    return " | ".join(str(p) for p in pills or [])


# ── загрузка снимка ──────────────────────────────────────────────────────
print("── загрузка ──")
try:
    board_module = load("build_board", HERE / "build-board.py")
    path_ok("build-board.py загружен")
except Exception as exc:  # noqa: BLE001 — красный прогон обязан назвать причину
    path_bad(f"build-board.py не загружен: {type(exc).__name__}: {exc}")
    finish()

judge, price = make_judge(ROOT, FEATURES)
settings = getattr(price, "конфиг")()
STEP_KEYS = getattr(price, "шаги_уровня")(settings, "крупная")
CODE_STAGE = "код"
# Порядок колонок — пайплайн CLAUDE.md («spec → spec review → plan → contract →
# tests before code → code → gates → review → …»); мутации идут за ревью кода
# (pipeline.yaml). Ожидание записано здесь, а снимок обязан брать порядок из
# ДАННЫХ (harness/config/board.yaml): тест сверяет и то, и другое.
PIPELINE_ORDER = ["очередь", "спека", "ревью_спеки", "план", "контракт", "тесты", CODE_STAGE,
                  "ревью_кода", "безопасность", "мутации", "живая_проверка", "закрытие"]
COLUMNS = [stage.replace("_", " ") for stage in PIPELINE_ORDER]
QUEUE, CHECK, DONE = "очередь", "живая проверка", "закрытие"
# Беклог — своя колонка ВНЕ пайплайна: «беклог: не трогать, пока владелец не скажет» не входит
# ни в очередь, ни в приёмку, иначе число над колонкой «очередь» считает его.
BACKLOG = "беклог"
FIRST = "спека"
BOARD_DATA = HERE.parent / "harness" / "config" / "board.yaml"
try:
    board_stages = (yaml.safe_load(BOARD_DATA.read_text(encoding="utf-8")) or {}).get("колонки")
except OSError as exc:
    board_stages = None
    path_bad(f"данных колонок нет: {BOARD_DATA} — {exc}")
check([s for s in board_stages or [] if s != BACKLOG] == PIPELINE_ORDER,
      "колонки пайплайна в данных board.yaml — в порядке CLAUDE.md",
      f"колонки board.yaml {board_stages}, ждали {PIPELINE_ORDER} (+ «{BACKLOG}»)")
check(BACKLOG in (board_stages or []), f"у беклога своя колонка «{BACKLOG}» в board.yaml",
      f"колонки «{BACKLOG}» в board.yaml нет: {board_stages}")
check((yaml.safe_load(BOARD_DATA.read_text(encoding="utf-8")) or {}).get("по_статусу", {}).get("беклог")
      == BACKLOG, "статус беклог → колонка «беклог» в данных",
      "статус беклог в board.yaml ведёт не в свою колонку")
# Шаг, заведённый в пульте, но без колонки, положил бы карточку «вне списка».
all_steps = {s for level in (settings.get("шаги") or {}).values() for s in level or []}
check(all_steps <= set(board_stages or []), "у каждого шага пульта есть колонка доски",
      f"шаги без колонки: {sorted(all_steps - set(board_stages or []))}")
cards = {c["id"]: c for c in getattr(judge, "_все_карточки")()}
check(set(cards) == set(ALL_IDS), "гейт видит все карточки фикстуры",
      f"гейт видит не те карточки: {sorted(set(cards) ^ set(ALL_IDS))}")
check(cards.get("t.product", {}).get("layer") == "product",
      "слой product спущен с линии на карточку (Б3)", "у карточки продукта нет слоя линии")


def price_pill(features: dict) -> str:
    value = getattr(price, "цена")(features, settings["веса"])
    level = getattr(price, "уровень")(value, settings["пороги"])
    return f"по коммитам пока «{level}» (цена {value})"


# ── строки таблицы §3.2 ──────────────────────────────────────────────────
# Каждая строка охраняет одно состояние задачи, которое владелец видит на
# доске. Ожидание — (колонка, подстроки, которые ОБЯЗАНЫ быть в пилюлях,
# подстроки, которых быть НЕ должно). Ошибка любой строки — владелец видит не
# ту стадию: «чисто» там, где судить нечем, или «готово» там, где долг.
ROWS = [
    # plan — задача ещё не взята: место в очереди, без пометок.
    ("t.plan", QUEUE, [], ["ждёт", "непонятный"], "plan → очередь"),
    # У задачи в очереди бумаг ещё нет по определению: «нет: …» было бы шумом.
    ("t.queued", QUEUE, [], ["нет:"], "plan с глубиной → очередь без «нет: …»"),
    # Беклог трогает только владелец (28.09.2026) — доска говорит это прямо.
    ("t.backlog", BACKLOG, ["не трогаю без слова"], [], "беклог → своя колонка с «не трогаю без слова»"),
    # Взята без глубины: гейт шагов не назначил — шагов нет, жёлтая пометка.
    ("t.nodepth", FIRST, ["глубины нет — шаги не назначены"], [],
     "wip без глубины → первая колонка шагов"),
    # Цена по коммитам ниже «крупной», уровень объявлен: гейт бумаг не требует,
    # доска ставит первый шаг без бумаги и говорит, ЧТО объявлено и что пока
    # насчитал гейт. Прежняя «гейт шагов не требует: цена 0, по коммитам мелкая»
    # у крупной задачи читалась как «задача мелкая» (владелец 14.10).
    ("t.small", "план", ["объявлена «крупная»", price_pill(MID), "бумаг гейт ещё не требует"],
     ["бумаги собраны", "гейт шагов не требует"],
     "wip ниже крупной → первый шаг без бумаги, пилюля: объявлено и насчитано"),
    # Коммитов с Dev-Map нет: цена 0 — это «гейт ещё не судил», а не «мелкая»;
    # бумаги до кода собраны — карточка на стадии кода.
    ("t.nocode", "код", ["объявлена «крупная»", "коммитов с Dev-Map ещё нет"],
     ["цена 0", "мелкая", "бумаги собраны"], "крупная без коммитов, бумаги до кода есть → код"),
    # Одна правда: список шагов — тот, по которому гейт судит закрытие, а не
    # объявленный уровень. «Обычная» без плана при крупной цене — долг по плану.
    ("t.obych", "план", [], ["бумаги собраны"],
     "объявлена «обычная», цена крупная, плана нет → план (как судит гейт)"),
    # Характер сужает список гейта — и доски: починке спеку не требуют.
    ("t.fix", "ревью кода", ["бумаги собраны"], [], "починка с ревью кода → «бумаги собраны»"),
    # Крупная с долгом: колонка — первый шаг, по которому гейт называет долг
    # по ПОЛНОМУ списку. Без этого доска ставила бы «ревью кода» при пустом плане.
    ("t.debt", "план", [], ["бумаги собраны"], "wip крупная, нет плана и контракта → план"),
    # Шаг «тесты» гейт файлом не судит — карточку он не держит; коммиты есть —
    # код пройден, держит ревью кода.
    ("t.debt2", "ревью кода", [], ["бумаги собраны"],
     "wip крупная, нет ревью кода → ревью кода (тесты не держат, код пройден)"),
    # Спека и ревью есть, уровень «частичный», спека не отправлена — ждём слова владельца.
    ("t.approval", "ревью спеки", ["ждёт твоего слова по спеке", "не отправлена"], ["бумаги собраны"],
     "ждёт одобрения, не отправлена → ревью спеки"),
    # Отправлена, слова нет — даже при всех бумагах: работа начинается после одобрения.
    ("t.approval2", "ревью спеки", ["ждёт твоего слова по спеке", "отправлена 2026-10-12"],
     ["бумаги собраны", "не отправлена"], "отправлена без одобрения при всех бумагах → ревью спеки"),
    # Все бумаги и одобрение: осталось закрыть в test.
    ("t.allpapers", "ревью кода", ["бумаги собраны — закрыть в test"], [],
     "все бумаги → ревью кода, «бумаги собраны»"),
    # Задача продукта при пустом PRODUCT_REPO: судить нечем — красным, и это
    # НЕ «история не прочитана» и не «чисто» (Б4: два смысла одной None-цены).
    ("t.product", FIRST, ["судить нечем: PRODUCT_REPO пуст"], ["бумаги собраны", "история не прочитана"],
     "layer product + пустой PRODUCT_REPO → «судить нечем»"),
    # git не ответил: «не прочитали» — не «нарушений нет».
    ("t.gitmute", FIRST, ["история не прочитана"], ["бумаги собраны", "судить нечем"],
     "git молчит → «история не прочитана»"),
    # Крупная без поля spec: гейт называет долг «нет поля spec:» без имени шага —
    # доска обязана поставить карточку на спеку, а не пропустить её (ревью G-01).
    ("t.nospec", FIRST, [], ["бумаги собраны"], "крупная без spec → колонка «спека»"),
    # План назван картой (поле «бумаги») не по конвенции: гейт его видит — и
    # доска тоже, путь шага — названный (ревью G-02).
    ("t.named", "ревью кода", [], ["бумаги собраны"], "бумага по полю «бумаги» засчитана"),
    # test — ждёт живой проверки; чем подтверждено — видно на карточке.
    ("t.test1", CHECK, ["селфтест 12 путей и живой прогон"], ["нечем подтверждено", "нет:"],
     "test с чем_подтверждено → живая проверка"),
    ("t.test2", CHECK, ["нечем подтверждено"], [], "test без чем_подтверждено → живая проверка, жёлтая"),
    # Гейт бумаг не требовал (цена не крупная): «нет: …» читалось бы как
    # «пропустили», а надо «не требовалось» (повторное ревью, N-1).
    ("t.smalltest", CHECK, ["гейт бумаг не требовал: цена"], ["нет:"],
     "test с некрупной ценой → «гейт бумаг не требовал», без «нет: …»"),
    # Готово: чьей проверкой — машины или владельца.
    ("t.accepted", DONE, ["проверено машиной"], ["проверено вами"], "принято → закрытие, машиной"),
    # Недостающие шаги у закрытой задачи названы словами, а не молчаливыми ✗.
    ("t.done", DONE, ["проверено вами", "нет: план, контракт, ревью кода, мутации"],
     ["проверено машиной"], "done → закрытие, вами; недостающие шаги словами"),
    # Статус вне списка не теряется и не прячется в очередь молча.
    ("t.weird", QUEUE, ["непонятный статус: почти"], [], "статус вне списка → красная пилюля"),
    # blocked не двигает карточку, а добавляет причину — в любой колонке.
    ("t.blockedplan", QUEUE, ["ждёт: ключ от владельца"], [], "blocked в очереди → «ждёт: …»"),
    # Причина уже начинается с «ждёт» — второго префикса нет (N-3).
    ("t.blockedtwice", QUEUE, ["ждёт владельца: ребут"], ["ждёт: ждёт"], "blocked «ждёт …» без двойного «ждёт: »"),
    ("t.blockedwip", "план", ["ждёт: чужая поставка"], ["бумаги собраны"],
     "blocked в колонке шага → та же колонка + «ждёт: …»"),
]

print("── таблица §3.2 ──")
column = getattr(board_module, "column", None)
results = {}
for task_id, want_column, must, must_not, label in ROWS:
    try:
        got_column, pills, _steps = column(cards[task_id], judge)
    except Exception as exc:  # noqa: BLE001
        path_bad(f"{label}: column() упала — {type(exc).__name__}: {exc}")
        continue
    results[task_id] = (got_column, pills)
    text = joined(pills)
    problems = []
    if got_column != want_column:
        problems.append(f"колонка «{got_column}», ждали «{want_column}»")
    problems += [f"нет пилюли «{m}»" for m in must if m not in text]
    problems += [f"лишняя пилюля «{m}»" for m in must_not if m in text]
    if task_id == "t.plan" and pills:
        problems.append(f"у plan пилюли быть не должно: {text}")
    check(not problems, label, f"{label}: {'; '.join(problems)} (пилюли: {text or '—'})")

# ── колонка беклога из данных ─────────────────────────────────────────────
# Имя колонки беклога — ДАННЫЕ board.yaml (`по_статусу.беклог`). Константа в
# коде рядом с данными — вторая правда: переименуй колонку, и каждая карточка
# беклога с глубиной получит «нет: спека, …» — шум «пропустили бумаги» у того,
# что не трогали по слову владельца. Дверь подмены — переменная окружения
# HARNESS_BOARD_DATA с путём к своему board.yaml, читаемая build-board.py при
# загрузке модуля; свежая копия модуля грузится с ней.
print("── колонка беклога из данных ──")
RENAMED = "отложено"
renamed_data = yaml.safe_load(BOARD_DATA.read_text(encoding="utf-8")) or {}
renamed_data["колонки"] = [RENAMED if c == BACKLOG else c for c in renamed_data.get("колонки") or []]
renamed_data.setdefault("по_статусу", {})["беклог"] = RENAMED
RENAMED_BOARD = TMP / "board-renamed.yaml"
RENAMED_BOARD.write_text(yaml.safe_dump(renamed_data, allow_unicode=True, sort_keys=False),
                         encoding="utf-8")
os.environ["HARNESS_BOARD_DATA"] = str(RENAMED_BOARD)
try:
    renamed_module = load("build_board_renamed", HERE / "build-board.py")
finally:
    os.environ.pop("HARNESS_BOARD_DATA", None)
renamed_stages = renamed_module.stages()
# Посылка: без двери копия читает боевой board.yaml, и красный ниже значил бы
# «стенд не тот», а не «константа в коде».
check(RENAMED in renamed_stages and BACKLOG not in renamed_stages,
      f"дверь HARNESS_BOARD_DATA: копия модуля читает свой board.yaml (колонка «{RENAMED}»)",
      f"дверь HARNESS_BOARD_DATA не подключена: колонки копии {renamed_stages}")
# Глубина с долгом бумаг: без неё шагов нет и пилюлям «нет: …» неоткуда взяться.
deep_backlog = dict(cards["t.backlog"], глубина=dict(DEPTH))   # цена BIG: гейт требует бумаги
try:
    got_column, pills, _steps = renamed_module.column(deep_backlog, judge)
except Exception as exc:  # noqa: BLE001
    got_column, pills = None, [f"column() упала — {type(exc).__name__}: {exc}"]
text = joined(pills)
check(got_column == RENAMED and "не трогаю без слова" in text and "нет:" not in text,
      f"беклог с глубиной → колонка «{RENAMED}» из данных, без «нет: …»",
      f"беклог с глубиной в переименованной колонке: «{got_column}», пилюли: {text or '—'}")
# Та же копия у закрытой задачи «нет: …» называет: иначе зелёный выше значил бы
# «сверку шагов выключили всем», а не «беклог узнан по данным».
got_column, pills, _steps = renamed_module.column(cards["t.done"], judge)
check("нет: план" in joined(pills), "та же копия: у done недостача шагов названа",
      f"та же копия: у done нет «нет: план…» — сверка шагов не работает: {joined(pills)}")

# ── одна правда (§7.1, приложение Б2) ────────────────────────────────────
# Охраняет главное: владелец закрывает задачу по доске — и гейт обязан
# согласиться. «Бумаги собраны» ⇔ гейт при переходе в test долга не назовёт;
# «ждёт твоего слова» ⇔ в долге гейта беда одобрения. Судят НАСТОЯЩИЕ функции
# гейта на той же фикстуре; расхождение — две правды о стадии.
print("── одна правда ──")
debt_of = getattr(judge, "долг_задачи")
paper_root = getattr(judge, "корень_бумаг")
approval_of = getattr(judge.spec_approval, "беды_одобрения")
big_wip = [t for t in ALL_IDS if cards[t]["status"] == "wip" and FEATURES.get(t) == BIG]
seen_ready = seen_waiting = False
for task_id in big_wip:
    if task_id not in results:
        path_bad(f"{task_id}: колонки нет — одна правда не проверена")
        continue
    got_column, pills = results[task_id]
    text = joined(pills)
    the_card = cards[task_id]
    board_ready = got_column == "ревью кода" and "бумаги собраны" in text
    gate_ready = debt_of({**the_card, "status": "test"}, price, settings)[1] == []
    check(board_ready == gate_ready,
          f"{task_id}: «бумаги собраны» на доске ({board_ready}) = гейт при закрытии чист ({gate_ready})",
          f"{task_id}: доска «бумаги собраны»={board_ready}, а гейт при закрытии чист={gate_ready}")
    root, trouble = paper_root(the_card)
    waiting_debts = approval_of(task_id, the_card, root) if root is not None else []
    gate_waiting = any(d in waiting_debts for d in debt_of(the_card, price, settings)[1])
    board_waiting = got_column == "ревью спеки" and "ждёт твоего слова по спеке" in text
    check(board_waiting == gate_waiting,
          f"{task_id}: «ждёт слова» на доске ({board_waiting}) = беда одобрения у гейта ({gate_waiting})",
          f"{task_id}: доска «ждёт слова»={board_waiting}, а беда одобрения у гейта={gate_waiting}")
    seen_ready |= gate_ready
    seen_waiting |= gate_waiting
# Предикат, ни разу не истинный, доказывает только себя: нужна хоть одна
# фикстура, где гейт чист, и хоть одна, где он ждёт одобрения.
check(seen_ready and seen_waiting, "одна правда не пустая: есть и «чисто», и «ждёт слова»",
      f"фикстура вырождена: чисто={seen_ready}, ждёт слова={seen_waiting}")

# Тот же разбор «git молчит» и «PRODUCT_REPO пуст» гейтом: обе — (None, [беда]),
# различаются только корнем бумаг. Проверка фикстуры, а не снимка: без неё
# строки таблицы выше могли бы зеленеть на неверной посылке.
mute = debt_of(cards["t.gitmute"], price, settings)
prod = debt_of(cards["t.product"], price, settings)
check(mute[0] is None and prod[0] is None and paper_root(cards["t.product"])[1]
      and not paper_root(cards["t.gitmute"])[1],
      "гейт: оба случая — цена None, различаются по корню бумаг (Б4)",
      f"посылка фикстуры неверна: git молчит {mute}, продукт {prod}")

# ── формат board.json (§3.3) ─────────────────────────────────────────────
# Охраняет то, что читает панель: колонки в порядке пульта владельца (данные,
# не литерал), ни одна карточка не потеряна (обрезка 40 была причиной задачи),
# тексты источников обрезаны — снимок едет в браузер.
print("── формат снимка ──")
NOW = datetime(2026, 10, 14, 12, 0, 0)
board = None
try:
    board = getattr(board_module, "build")(MAP_PATH, judge, NOW)
    path_ok("build() отдал снимок")
except Exception as exc:  # noqa: BLE001
    path_bad(f"build() упал — {type(exc).__name__}: {exc}")
    traceback.print_exc(limit=3)

if isinstance(board, dict):
    top = {"снято", "направление", "архив", "колонки", "задачи", "беда"}
    check(top <= set(board), "ключи верхнего уровня на месте",
          f"нет ключей: {sorted(top - set(board))}")
    check([c for c in board.get("колонки") or [] if c != BACKLOG] == COLUMNS
          and BACKLOG in (board.get("колонки") or []),
          f"колонки — полный пайплайн ({len(COLUMNS)}) и своя «{BACKLOG}»",
          f"колонки {board.get('колонки')}, ждали {COLUMNS} + «{BACKLOG}»")
    check(str(board.get("снято", "")).startswith("2026-10-14T12:00"), "«снято» — переданное время в ISO",
          f"«снято» = {board.get('снято')!r}")
    check(board.get("беда") is None, "у исправной карты беды нет", f"беда: {board.get('беда')!r}")
    check(board.get("архив") == 2, "архив — числом (2 закрытых в фикстуре)",
          f"архив = {board.get('архив')!r}, ждали 2")
    tasks = board.get("задачи") or []
    ids = [t.get("id") for t in tasks]
    check(len(tasks) == len(ALL_IDS) and set(ids) == set(ALL_IDS),
          f"все карточки карты в снимке: {len(tasks)} = {len(ALL_IDS)}",
          f"в снимке {len(tasks)} задач, в карте {len(ALL_IDS)}; расхождение {sorted(set(ids) ^ set(ALL_IDS))}")
    task_keys = {"id", "название", "статус", "колонка", "пилюли", "уровень_объявлен",
                 "уровень_по_коммитам", "цена", "шаги", "источники", "журнал", "коммиты", "скилы"}
    missing = {t.get("id"): sorted(task_keys - set(t)) for t in tasks if task_keys - set(t)}
    check(not missing, "у каждой задачи полный набор полей §3.3", f"нет полей: {missing}")
    stray = {t.get("id"): t.get("колонка") for t in tasks if t.get("колонка") not in COLUMNS + [BACKLOG]}
    check(not stray, "колонка каждой задачи — из списка колонок", f"колонки вне списка: {stray}")
    # Счёт колонки «очередь» — то, что владелец видит числом над колонкой.
    statuses = {t["id"]: t["status"] for line in MAP["lines"] for t in line["tasks"]}
    in_queue = [t.get("id") for t in tasks if t.get("колонка") == QUEUE]
    backlog_in_queue = [i for i in in_queue if statuses.get(i) == "беклог"]
    check(not backlog_in_queue and "t.backlog" not in in_queue,
          f"счёт колонки «очередь» ({len(in_queue)}) без беклога",
          f"беклог в колонке «очередь»: {backlog_in_queue} — счёт очереди врёт")
    backlog_col = [t.get("id") for t in tasks if t.get("колонка") == BACKLOG]
    check(backlog_col == ["t.backlog"], f"в колонке «{BACKLOG}» ровно беклог: {backlog_col}",
          f"в колонке «{BACKLOG}» {backlog_col}, ждали ['t.backlog']")
    by_id = {t.get("id"): t for t in tasks}
    same = {i: (by_id[i].get("колонка"), results[i][0]) for i in results
            if i in by_id and by_id[i].get("колонка") != results[i][0]}
    check(not same, "снимок и column() ставят задачи в одни колонки", f"расходятся: {same}")

    full = by_id.get("t.allpapers") or {}
    steps = {s.get("шаг"): s for s in full.get("шаги") or []}
    check(set(steps) == set(STEP_KEYS) | {CODE_STAGE}, "шаги задачи — полный список «крупной» и код",
          f"шаги задачи: {sorted(steps)}, ждали {STEP_KEYS} + {CODE_STAGE}")
    order = [s.get("шаг") for s in full.get("шаги") or []]
    check(order == [s for s in PIPELINE_ORDER if s in steps],
          "шаги задачи идут в порядке колонок доски", f"порядок шагов: {order}")
    check(steps.get(CODE_STAGE, {}).get("есть") is True and "3" in str(steps.get(CODE_STAGE, {}).get("почему")),
          "код: есть — коммиты с Dev-Map (3)", f"код: {steps.get(CODE_STAGE)}")

    # Больной случай 14.10: задача в test и done показывала «шаги: []» —
    # пройденный путь не виден ровно тогда, когда он важен.
    tested = {s.get("шаг"): s for s in (by_id.get("t.test1") or {}).get("шаги") or []}
    check(tested and all(tested.get(k, {}).get("есть") is True for k in ALL_PAPERS + [CODE_STAGE]),
          "задача в test показывает пройденные шаги (бумаги и код — есть)",
          f"шаги t.test1 (test): {tested or 'пусто'}")
    closed = {s.get("шаг"): s for s in (by_id.get("t.done") or {}).get("шаги") or []}
    check(closed.get("спека", {}).get("есть") is True and closed.get("план", {}).get("есть") is False,
          "задача в done показывает шаги: что было и чего не было",
          f"шаги t.done (done): {closed or 'пусто'}")
    small = [s for s in (by_id.get("t.smalltest") or {}).get("шаги") or [] if s.get("есть") is False]
    check(not small, "гейт бумаг не требовал — ✗ на шагах нет, только ○",
          f"✗ у t.smalltest: {[s.get('шаг') for s in small]}")
    nocode = {s.get("шаг"): s for s in (by_id.get("t.nocode") or {}).get("шаги") or []}
    check(nocode.get(CODE_STAGE, {}).get("есть") is False, "нет коммитов с Dev-Map — код отмечен «нет»",
          f"код t.nocode: {nocode.get(CODE_STAGE)}")
    step_keys = {"шаг", "путь", "есть", "почему"}
    check(all(step_keys <= set(s) for s in steps.values()), "у шага есть шаг/путь/есть/почему",
          f"неполные шаги: {[s for s in steps.values() if not step_keys <= set(s)]}")
    check(steps.get("тесты", {}).get("есть", False) is None,
          "«тесты» машиной не судятся: есть = null", f"тесты: {steps.get('тесты')}")
    wip_papers = [k for k in ALL_PAPERS if k != "мутации"]
    check(all(steps.get(k, {}).get("есть") is True for k in wip_papers),
          "положенные бумаги отмечены «есть»", f"шаги: {steps}")
    # Когда судятся мутации, решает пульт (шаги_приёмки): отложены до приёмки — wip-задаче шаг не
    # положен; список пуст (так в пакете) — шаг спрошен и судится бумагой, как прочие.
    deferred = "мутации" in (settings.get("шаги_приёмки") or [])
    asked = steps.get("мутации", {}).get("почему") != "не положен этой задаче"
    check(asked is not deferred, "wip: мутации спрошены там, где велит шаги_приёмки",
          f"отложены: {deferred}, мутации wip: {steps.get('мутации')}")
    check(str(steps.get("спека", {}).get("путь", "")).endswith("docs/specs/t-all.md"),
          "путь спеки — тот, что назвал гейт", f"путь спеки: {steps.get('спека')}")
    named = {s.get("шаг"): s for s in (by_id.get("t.named") or {}).get("шаги") or []}.get("план", {})
    check(str(named.get("путь", "")).endswith("docs/plans/общий-план.md") and named.get("есть") is True,
          "путь бумаги из поля «бумаги» — тот, что назвала карта", f"план t.named: {named}")
    contract = {s.get("шаг"): s for s in (by_id.get("t.debt") or {}).get("шаги") or []}.get("контракт", {})
    check(contract.get("есть") is False, "недостающая бумага отмечена «нет»", f"контракт t.debt: {contract}")

    sources = full.get("источники") or []
    text = (sources[0].get("текст") if sources else None) or ""
    check(sources and sources[0].get("id") == f"inbox:{SOURCE_ID}" and 0 < len(text) <= 4000,
          f"текст источника из inbox обрезан до 4000 ({len(text)})",
          f"источник: {[(s.get('id'), len(s.get('текст') or '')) for s in sources]}")
    # Владелец присылал в канал ключ (29.09.2026): карточка вырезает его
    # фильтром разборщика, а доска брала сырой текст и несла ключ в веб-панель.
    check(SECRET_VALUE not in json.dumps(board, ensure_ascii=False),
          "ключ из сообщения владельца на доску не попадает",
          "ключ из сообщения владельца лежит в снимке доски")
    log_text = full.get("журнал") or ""
    check(0 < len(log_text) <= 4000, f"журнал.md обрезан до 4000 ({len(log_text)})",
          f"журнал: {len(log_text)} знаков")
    plan_sources = (by_id.get("t.plan") or {}).get("источники") or []
    check(plan_sources and plan_sources[0].get("текст") is None
          and plan_sources[0].get("строка") == "ревизия:проба:scripts/x.py:строка как есть",
          "источник не из inbox — строкой как есть, текст null", f"источник t.plan: {plan_sources}")
    skills = full.get("скилы") or []
    check(len(skills) == 1 and skills[0].get("скил") == "plan-writing"
          and skills[0].get("откуда_задача") == "карта",
          "журнал скилов — по задаче, с «откуда_задача»", f"скилы: {skills}")
    check(isinstance(full.get("коммиты"), list), "коммиты — списком (вне git — пусто, не падение)",
          f"коммиты: {full.get('коммиты')!r}")
    check(full.get("уровень_объявлен") == "крупная" and full.get("цена") == getattr(price, "цена")(BIG, settings["веса"]),
          "уровень объявленный и цена по коммитам — оба на карточке (C3)",
          f"уровень {full.get('уровень_объявлен')!r}, цена {full.get('цена')!r}")

# ── общее — раз на сборку, не на карточку ────────────────────────────────
# Тревога 29.11: сборка 660 карточек
# шла ~1000 с при кроне */5, и метка пульса старела. Цена росла с числом
# карточек: таблицу мутаций каждая карточка читала и копировала заново, а
# `git log --grep` по всей истории шёл живым git на каждую. Судится счётчиком
# вызовов, не секундами: секунды на загруженной машине флейкают.
print("── общее — раз на сборку ──")
import pathlib  # noqa: E402

table_reads, launches = [], []
real_read_text, real_subprocess_run = pathlib.Path.read_text, subprocess.run


def counting_read_text(self, *args, **kwargs):
    if self.name == "probe-mutations.yaml":
        table_reads.append(str(self))
    return real_read_text(self, *args, **kwargs)


def counting_run(args, *rest, **kwargs):
    # Ставится ДО build(): run_caches берёт его как «настоящий» запуск, и
    # счётчик видит только то, что дошло до git и check-secrets.sh вживую.
    if isinstance(args, list):
        launches.append([str(a) for a in args])
    return real_subprocess_run(args, *rest, **kwargs)


def counted_build(**options) -> dict | None:
    table_reads.clear()
    launches.clear()
    pathlib.Path.read_text, subprocess.run = counting_read_text, counting_run
    try:
        return getattr(board_module, "build")(MAP_PATH, judge, NOW, **options)
    except Exception as exc:  # noqa: BLE001
        path_bad(f"build() со счётчиками упал — {type(exc).__name__}: {exc}")
        return None
    finally:
        pathlib.Path.read_text, subprocess.run = real_read_text, real_subprocess_run


def judged(snapshot, step: str) -> list:
    return [t["id"] for t in (snapshot or {}).get("задачи") or []
            if any(s["шаг"] == step and s["есть"] is not None for s in t.get("шаги") or [])]


def whole_history_greps() -> list:
    # Запрос по всей истории: после «log» только ключи — без пути и диапазона.
    # С путём или диапазоном ответ общей историей не даётся, их не судим.
    found = []
    for args in launches:
        if args[:1] == ["git"] and "log" in args:
            tail = args[args.index("log") + 1:]
            if all(a.startswith("-") and a != "--" for a in tail) and any(a.startswith("--grep=") for a in tail):
                found.append(" ".join(a for a in args if not a.startswith("/")))
    return found


shared = counted_build()
mutation_cards = judged(shared, "мутации")
if len(mutation_cards) < 2:
    path_bad(f"посылка: шаг «мутации» судился у {len(mutation_cards)} карточек — счёт «раз на сборку» пуст")
else:
    check(len(table_reads) == 1,
          f"таблица мутаций прочитана 1 раз на {len(mutation_cards)} карточек с шагом «мутации»",
          f"таблица мутаций прочитана {len(table_reads)} раз на {len(mutation_cards)} карточек — "
          f"разбор растёт с числом карточек")
greps = whole_history_greps()
check(not greps, "`git log --grep` по всей истории живым git не зовётся — ответ из одного прохода истории",
      f"живых `git log --grep` по всей истории: {len(greps)}, первый: {greps[:1]}")
# Тревога 30.11: сборка шла 940–1046 с; горячее — task_changed_lines, на каждый
# файл каждой задачи `git log --reverse --grep … -- <файл>` обходил всю историю.
# Файлы коммитов уже есть в общем проходе истории — путь отвечается из него.
path_greps = [" ".join(a for a in args if not a.startswith("/")) for args in launches
              if args[:1] == ["git"] and "log" in args and "--" in args
              and any(a.startswith("--grep=") for a in args)]
check(not path_greps and mutation_cards,
      "`git log --reverse --grep … -- <файл>` живым git не зовётся — ответ из одного прохода истории",
      f"живых `git log --grep … -- <файл>`: {len(path_greps)}, первый: {path_greps[:1]}")

# Кэш живёт одну сборку: между сборками таблица правится, и кэш, переживший
# свою сборку, отдал бы следующей старую таблицу.
counted_build()
check(len(table_reads) == 1, "следующая сборка перечитала таблицу мутаций 1 раз — кэш не пережил сборку",
      f"следующая сборка прочитала таблицу {len(table_reads)} раз (ждали 1)")

# Шаг «безопасность» в пульте фикстуры не включён, а на живой доске судится:
# его судья зовётся напрямую на нескольких карточках внутри одной сборки.
# Скан секретов всего репо (`rule_secrets` → check-secrets.sh) от карточки не
# зависит — фильтр по строкам задачи идёт после него.
security_ids = [t["id"] for t in HARNESS_TASKS if t.get("глубина")][:4]
launches.clear()
subprocess.run = counting_run
try:
    with getattr(board_module, "run_caches")():
        for task_id in security_ids:
            getattr(judge, "security_debts")(cards[task_id], ROOT)
except Exception as exc:  # noqa: BLE001
    path_bad(f"security_debts в сборке упал — {type(exc).__name__}: {exc}")
finally:
    subprocess.run = real_subprocess_run
secrets_runs = [a for a in launches if a[:1] == ["bash"] and a[1:2] and a[1].endswith("check-secrets.sh")]
check(len(secrets_runs) == 1,
      f"скан секретов всего репо — 1 запуск на {len(security_ids)} карточек одной сборки",
      f"скан секретов запущен {len(secrets_runs)} раз на {len(security_ids)} карточек одной сборки")

# ── ответы git — между сборками ──────────────────────────────────────────
# Тревога 01.12: сборка 672 задач шла 375–419 с, из них git ~300–340 с (blame
# 262, `log -p` и `diff SHA^` на каждый файл каждой задачи) — а крон */5. Между
# сборками ответы почти все те же: хранилище на диске (`store`) отдаёт их
# второй сборке, пока не сменился файл или его история. Судится счётчиком
# живых вызовов, не секундами. Хранилище — своё, во временном каталоге.
print("── ответы git — между сборками ──")


def heavy_calls() -> list:
    """Живые blame, `show -U0 … -- F` и `diff SHA^ -- F` последней сборки."""
    found = []
    for args in launches:
        if args[:1] != ["git"] or "--" not in args:
            continue
        head = args[:args.index("--")]
        if ("blame" in head or "show" in head and "-U0" in head
                or "diff" in head and any(a.endswith("^") for a in head)):
            found.append(" ".join(a for a in args if not a.startswith("/")))
    return found


def comparable(snapshot) -> str:
    return json.dumps(snapshot, ensure_ascii=False, sort_keys=True)


STORE = TMP / "git-store"
plain = counted_build()
plain_heavy = heavy_calls()
check(any(MECHANISM in c for c in plain_heavy),
      f"посылка: сборка без хранилища зовёт blame/`show -U0`/`diff SHA^` по механизму ({len(plain_heavy)})",
      f"посылка: стенд не зовёт blame/`show -U0`/`diff SHA^` по механизму — хранилищу нечего отдавать: {plain_heavy[:3]}")
cold = counted_build(store=STORE)
cold_heavy = heavy_calls()
warm = counted_build(store=STORE)
warm_heavy = heavy_calls()
if plain is None or cold is None or warm is None:
    path_bad("посылка: сборка с хранилищем не состоялась — build() не принимает store (см. выше)")
elif not cold_heavy:
    path_bad("посылка: первая сборка не позвала ни blame, ни `show -U0`, ни `diff SHA^` — судить нечего")
else:
    check(not warm_heavy,
          f"вторая сборка: живых blame/`show -U0`/`diff SHA^` 0 (в первой {len(cold_heavy)}) — ответы из хранилища",
          f"вторая сборка снова зовёт git вживую: {len(warm_heavy)} из {len(cold_heavy)}, первый: {warm_heavy[:1]}")
    check(comparable(cold) == comparable(plain) and comparable(warm) == comparable(plain),
          "доска с хранилищем (холодным и тёплым) совпадает с доской без него",
          "доска с хранилищем расходится с доской без него — хранилище отдало не тот ответ")

# Свежесть: правка механизма в дереве и новый коммит его меняют ключ — сборка
# обязана спросить git вживую и собрать ту же доску, что собрала бы без хранилища.
if plain is not None and cold is not None:
    mechanism = ROOT / MECHANISM
    kept = mechanism.read_text(encoding="utf-8")
    for what, act in (
            ("правка механизма в дереве", lambda: mechanism.write_text(kept + "строка в работе\n", encoding="utf-8")),
            ("новый коммит механизма", lambda: (git_root("add", MECHANISM),
                                                git_root("commit", "-qm", "механизм ещё\n\nDev-Map: t.test1")))):
        act()
        fresh = counted_build(store=STORE)
        fresh_heavy = [c for c in heavy_calls() if MECHANISM in c]
        truth = counted_build()
        check(fresh is not None and fresh_heavy and comparable(fresh) == comparable(truth),
              f"{what}: механизм спрошен вживую ({len(fresh_heavy)}), доска = доске без хранилища",
              f"{what}: живых вызовов по механизму {len(fresh_heavy)}, доска "
              f"{'совпала' if fresh is not None and comparable(fresh) == comparable(truth) else 'разошлась'}"
              f" с доской без хранилища — старый ответ пережил смену файла")

# ── тяжёлое не растёт с числом карточек ──────────────────────────────────
# Тревога 24.12: 1330 карточек собирались ~21 мин. На каждую заново разбирались
# счёт строк всей истории (2,8 МБ) и журнал скилов, а история файла читалась
# своим `git log -p` на каждую задачу, его правившую (у каждой — своя база).
print("── тяжёлое не растёт с числом карточек ──")
(ROOT / MECHANISM).write_text((ROOT / MECHANISM).read_text(encoding="utf-8") + "строка t.queued\n", encoding="utf-8")
git_root("add", MECHANISM)
git_root("commit", "-qm", "механизм другой задачей\n\nDev-Map: t.queued")
journal_reads = []


def counting_journal(self, *args, **kwargs):
    if self.name == "skills.jsonl":
        journal_reads.append(str(self))
    return counting_read_text(self, *args, **kwargs)


# Одинаковый запуск git гасит кэш сборки, а разбор его ответа — нет: он считается сам.
blame_parses, judge_acceptance = [], getattr(judge, "_sibling")("acceptance", "acceptance.py")
real_read_blame = getattr(judge_acceptance, "_read_blame")
setattr(judge_acceptance, "_read_blame", lambda root, name: blame_parses.append(name) or real_read_blame(root, name))
launches.clear()
pathlib.Path.read_text, subprocess.run = counting_journal, counting_run
try:
    getattr(board_module, "build")(MAP_PATH, judge, NOW)
finally:
    setattr(judge_acceptance, "_read_blame", real_read_blame)
    pathlib.Path.read_text, subprocess.run = real_read_text, real_subprocess_run
walks = [a for a in launches if a[:1] == ["git"] and a[-1:] == [MECHANISM] and "-U0" in a and "diff" not in a]
check(len(walks) == 1, "правки файла прочитаны 1 раз на все его задачи",
      f"правки {MECHANISM} прочитаны {len(walks)} раз — по разу на базу каждой задачи")
check(blame_parses == [MECHANISM], "blame файла разобран 1 раз на все его задачи",
      f"blame разобран {len(blame_parses)} раз на задачи одного файла")
check(len(journal_reads) == 1, "журнал скилов прочитан 1 раз на сборку",
      f"журнал скилов прочитан {len(journal_reads)} раз на {len(ALL_IDS)} карточек")

real_price = getattr(judge, "_ЦЕНА")
real_state, counts_read = getattr(real_price, "состояние"), []
setattr(real_price, "состояние", lambda *a: counts_read.append(a) or real_state(*a))
ask_features = getattr(real_price, "признаки_задачи")
COMMITTED = [*GREEN_PAPER_TASKS, "t.done", "t.queued"]
try:
    alone = {i: ask_features(i, ROOT) for i in COMMITTED}
    counts_read.clear()
    with getattr(board_module, "run_caches")(judge):
        together = {i: ask_features(i, ROOT) for i in COMMITTED}
    check(len(counts_read) == 1, f"счёт строк истории разобран 1 раз на {len(COMMITTED)} задач",
          f"счёт строк истории разобран {len(counts_read)} раз на {len(COMMITTED)} задач")
    check(together == alone and all(f.get("коммитов") for f in alone.values()),
          "признаки задач в сборке те же, что у задачи поодиночке", f"в сборке {together}, поодиночке {alone}")
finally:
    setattr(real_price, "состояние", real_state)

# Битая карта — беда словами, а не пустая доска: пустая доска читается как
# «задач нет», и владелец не узнает, что снимок не прочитал карту.
print("── битая карта ──")
BROKEN = TMP / "broken"
BROKEN.mkdir()
(BROKEN / "dev-map.yaml").write_text("lines: [ {id: harness, tasks: [\n", encoding="utf-8")
try:
    broken_judge, _ = make_judge(BROKEN, FEATURES)
    broken = getattr(board_module, "build")(BROKEN / "dev-map.yaml", broken_judge, NOW)
    check(str(broken.get("беда") or "").startswith("карта не прочитана"),
          "битая карта → «беда»: карта не прочитана", f"беда: {broken.get('беда')!r}")
except Exception as exc:  # noqa: BLE001
    path_bad(f"битая карта уронила build() — {type(exc).__name__}: {exc}")

# ── main(): атомарная запись ─────────────────────────────────────────────
# Служба панели читает board.json в любой момент: полфайла — битая доска,
# огрызок tmp — мусор в каталоге состояния. Запись — tmp + os.replace, права
# 0640 (группа читает, контракт). Сборка подменена готовым снимком: main()
# судится за запись, а не за чтение живой карты.
print("── main() ──")
target = PANEL / "board.json"
target.write_text("старый снимок", encoding="utf-8")
# Каталог состояния пишет и служба панели: подложенный ею симлинк на месте
# временного файла заставил бы снимок агента затирать чужой файл каждую минуту.
victim = TMP / "victim.txt"
victim.write_text("чужой файл", encoding="utf-8")
(PANEL / "board.json.tmp").symlink_to(victim)
old_inode = target.stat().st_ino
fixture_board = board if isinstance(board, dict) else {
    "снято": NOW.isoformat(), "направление": "", "архив": 0, "колонки": COLUMNS,
    "задачи": [], "беда": None}
setattr(board_module, "build", lambda *args, **kwargs: fixture_board)
saved_argv = sys.argv
sys.argv = [str(HERE / "build-board.py")]
output = io.StringIO()
try:
    with contextlib.redirect_stdout(output):
        rc = getattr(board_module, "main")()
    check(rc in (0, None), "main() вернул 0", f"main() вернул {rc!r}")
except SystemExit as stop:
    check(stop.code in (0, None), "main() вышел с 0", f"main() вышел с {stop.code!r}")
except Exception as exc:  # noqa: BLE001
    path_bad(f"main() упал — {type(exc).__name__}: {exc}")
finally:
    sys.argv = saved_argv
printed = output.getvalue()
check("доска: задач" in printed and "снято" in printed, "main() печатает «доска: задач N, снято ЧЧ:ММ»",
      f"вывод main(): {printed.strip()!r}")
try:
    written = json.loads(target.read_text(encoding="utf-8"))
    check(written == fixture_board, "board.json — валидный JSON, ровно снимок",
          "board.json не совпадает со снимком")
except (OSError, ValueError) as exc:
    path_bad(f"board.json не читается как JSON: {exc}")
check(target.exists() and target.stat().st_ino != old_inode,
      "файл заменён целиком (os.replace), а не дописан поверх",
      "inode тот же — запись поверх живого файла, служба увидит полфайла")
check(victim.read_text(encoding="utf-8") == "чужой файл",
      "подложенный симлинк на tmp не ведёт запись в чужой файл",
      "снимок записан через подложенный симлинк в чужой файл")
(PANEL / "board.json.tmp").unlink(missing_ok=True)
leftovers = sorted(p.name for p in PANEL.iterdir() if p.name != "board.json")
check(not leftovers, "в каталоге состояния нет tmp-огрызков", f"огрызки: {leftovers}")
mode = target.stat().st_mode & 0o777 if target.exists() else None
check(mode == 0o640, "права board.json 0640", f"права board.json {oct(mode) if mode else mode}")

# ── пересборка только при смене входов ───────────────────────────────────
# Замер О7 28.10.2026: снимок пересобирался каждые 5 минут (16,9 с) без
# проверки, менялось ли что-то. Отпечаток входов: HEAD, незакоммиченное в
# дереве, журналы и состояние вне дерева, час. Совпал — снимок не собирается,
# но «снято» и метка обновляются: панель судит возраст снимка, сторож — метку.
print("── отпечаток входов ──")

FP = TMP / "fp-repo"
FP.mkdir()


def git_fp(*args: str) -> None:
    subprocess.run(["git", "-C", str(FP), "-c", "user.name=p", "-c", "user.email=p@p",
                    *args], check=True, capture_output=True)


git_fp("init", "-q")
(FP / "dev-map.yaml").write_text("lines: []\n", encoding="utf-8")
git_fp("add", "-A")
git_fp("commit", "-qm", "старт")
fingerprint = getattr(board_module, "inputs_fingerprint", None)
if fingerprint is None:
    path_bad("inputs_fingerprint нет — снимок пересобирается без проверки входов")
else:
    HOUR = datetime(2026, 10, 29, 4, 10)
    base = fingerprint(FP, HOUR)
    check(base == fingerprint(FP, HOUR.replace(minute=55)), "те же входы в тот же час — тот же отпечаток",
          "отпечаток плавает без смены входов")

    def changed(what: str, act) -> None:
        global base
        before = base
        act()
        base = fingerprint(FP, HOUR)
        check(base != before, f"{what} — отпечаток другой", f"{what}, а отпечаток прежний — доска застынет")

    paper = FP / ".tasks" / "t" / "журнал.md"
    changed("новая бумага задачи (неотслеживаемая)",
            lambda: (paper.parent.mkdir(parents=True), paper.write_text("а", encoding="utf-8")))
    changed("та же бумага дописана", lambda: paper.write_text("аб", encoding="utf-8"))
    changed("коммит", lambda: (git_fp("add", "-A"), git_fp("commit", "-qm", "бумага")))
    changed("правка закоммиченной карты", lambda: (FP / "dev-map.yaml").write_text("lines: [] \n", encoding="utf-8"))
    changed("вызов скила в журнале",
            lambda: (LOGS / "skills.jsonl").open("a", encoding="utf-8").write('{"task": "t"}\n'))
    changed("новое сообщение во входящих", lambda: (LOGS / "inbox" / "m1.txt").write_text("я", encoding="utf-8"))
    changed("доска состояния", lambda: (LOGS / "доска.json").write_text("{}", encoding="utf-8"))
    changed("направление в harness.conf",
            lambda: HARNESS_CONF.write_text(HARNESS_CONF.read_text(encoding="utf-8") + "# \n", encoding="utf-8"))
    check(fingerprint(FP, HOUR.replace(hour=5)) != base, "новый час — отпечаток другой (снимок не старше часа)",
          "смена часа отпечаток не меняет — то, что отпечаток не видит, застынет навсегда")

    print("── main(): входы те же — снимок не собирается ──")
    builds = []

    def counting_build(*_args, **_kwargs):
        builds.append(1)
        return dict(fixture_board, снято=datetime.now().isoformat(timespec="seconds"))

    setattr(board_module, "build", counting_build)
    setattr(board_module, "load_gate", lambda: types.SimpleNamespace(КОРЕНЬ=FP))
    mark = TMP / "state" / "heartbeat" / "build-board"

    def run_main() -> str:
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            getattr(board_module, "main")()
        return out.getvalue()

    try:
        run_main()
        stale = dict(json.loads(target.read_text(encoding="utf-8")), снято="2000-01-01T00:00:00")
        target.write_text(json.dumps(stale, ensure_ascii=False), encoding="utf-8")
        os.utime(mark, (0, 0))
        said = run_main()
        again = json.loads(target.read_text(encoding="utf-8"))
        check(len(builds) == 1, "второй прогон без смены входов снимок не собирает",
              f"сборок {len(builds)} при неизменных входах")
        check(again.get("снято") != "2000-01-01T00:00:00" and again.get("задачи") == stale.get("задачи"),
              "«снято» обновлено, задачи прежние — панель не зовёт демон молчащим",
              f"снято {again.get('снято')!r} — панель через 15 минут скажет «демон молчит»")
        check(mark.stat().st_mtime > 0, "метка обновлена и без сборки — сторож меток не зовёт мёртвым",
              "метка не тронута при пропуске сборки")
        check("без изменений" in said, "пропуск назван в журнале словами", f"вывод: {said!r}")
        (LOGS / "skills.jsonl").open("a", encoding="utf-8").write('{"task": "t2"}\n')
        run_main()
        check(len(builds) == 2, "вход сменился — снимок собран заново", f"сборок {len(builds)} после смены входа")
        target.unlink()
        run_main()
        check(len(builds) == 3, "снимка нет — собран, даже при прежних входах",
              f"сборок {len(builds)}: отпечаток пережил пропавший снимок")
    except Exception as exc:  # noqa: BLE001
        path_bad(f"main() с отпечатком упал — {type(exc).__name__}: {exc}\n{traceback.format_exc()}")

finish()
