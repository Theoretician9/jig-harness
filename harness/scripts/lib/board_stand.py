"""Стенд проб доски: своя карта, бумаги, журналы и история git во временном каталоге.

Общий у `test_build_board.py` (что показывает доска) и `test_board_memory.py` (что она
судит заново). Живая карта и боевые журналы не читаются: окружение ставится при импорте,
до загрузки гейта.
"""
import contextlib
import functools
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

HERE = Path(__file__).resolve().parents[1]
from stand import git_with  # noqa: E402

stand_git = git_with(config=("user.name=p", "user.email=p@p"))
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


git_root = functools.partial(stand_git, ROOT)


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
