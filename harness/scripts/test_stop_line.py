#!/usr/bin/env python3
"""Пробы писателя стоп-линии `scripts/stop-line.py`, написанные ДО его кода.

Задача «выпуск без новых красных», фаза 1 (план
docs/plans/2026-11-26-release-always-green-phase1.md, Task 3; спека §3.1–§3.4,
приёмка §7 строка 1). Каждая красная ночных ворот вне карантина обязана стать
своей карточкой `master-red:<ключ>` с виновной правкой, позеленевшая — гаснуть.

Каждая группа случаев играет на СВОЁМ стенде: свой LOG_DIR, своя карта и архив,
свой паспорт и harness.conf (`ALERT_TASKS_PER_WATCHER=3`, `MASTER_RED_MAX=3`),
свой git-репозиторий с `scripts/gates.sh` из строк `проверка "<имя>" python3
scripts/<файл>.py` — настоящий `select-checks.py` выбирает имя по правилу 1
(файл проверки). Писатель тревог — настоящий `alert-task.py` (дверь
`STOP_LINE_ALERT_TASK`), выбор — настоящий `select-checks.py` за дверью
`STOP_LINE_SELECT`, которая пишет журнал своих вызовов. Журналы итогов — тексты
формы К-12 (`  ок · <имя> — …`, `  ПЛОХО · <имя> (код N) — …`, `  флейк · …`,
`  карантин · <имя> — красный, …`). Боевая карта сверяется по sha1 до и после.
CLAUDE_CODE_SESSION_ID снят со стенда: иначе писатель тревог ответил бы 6.

    python3 scripts/test_stop_line.py

Двери мутаций: STOP_LINE_UNDER_TEST — путь stop-line.py под пробой;
HARNESS_ALERT_TASK — путь alert-task.py, который стенд отдаёт писателю.
Последняя строка: «стоп-линия --selftest: случаев N, падений F».
"""
from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import secrets
import subprocess
import sys
import tempfile
from functools import partial
from pathlib import Path

import yaml

HERE = Path(__file__).resolve().parent            # scripts/ (harness/scripts/ в пакете)
ROOT = HERE.parent
sys.path.insert(0, str(HERE / "lib"))
from selftest_cases import Cases  # noqa: E402
from stand import git as stand_git  # noqa: E402

WRITER = Path(os.environ.get("STOP_LINE_UNDER_TEST") or HERE / "stop-line.py")
ALERT_TASK = Path(os.environ.get("HARNESS_ALERT_TASK") or HERE / "alert-task.py")
SELECT = HERE / "select-checks.py"
LIVE_MAP = ROOT / "dev-map.yaml"

ALERT_JOURNAL = "тревоги-сторожей.jsonl"
STOP_JOURNAL = "стоп-линия.jsonl"
MASTER_RED_MAX = 3

# Имя проверки → файл. «каппа» — в разделе `--всё` стендового gates.sh:
# выбор без `--всё` её не берёт, и виновник тяжёлой проверки терялся бы (К-19).
CHECK_FILES = {"альфа": "alpha", "бета": "beta", "гамма": "gamma", "дельта": "delta",
               "эпсилон": "epsilon", "дзета": "zeta", "эта": "eta", "тета": "theta",
               "йота": "iota"}
HEAVY = {"каппа": "kappa"}
ALL_NAMES = list(CHECK_FILES) + list(HEAVY)
LIVE_NAME = "журналы живые"

cases = Cases()
check = cases.check


def sha1_file(path: Path) -> str:
    try:
        return hashlib.sha1(path.read_bytes()).hexdigest()
    except OSError:
        return "нет файла"


def key_of(name: str) -> str:
    """Ключ тревоги ASCII (К-1): имя русское и с пробелами в ключ не ляжет."""
    return "master-red:" + hashlib.sha1(name.encode("utf-8")).hexdigest()[:12]


STAND_MAP = """version: 1
layers:
  - { id: infra, label: "Инфраструктура", color: "#5aa06a" }
queue: []
lines:
  - id: harness
    layer: infra
    name: "Харнес"
    tasks:
      - id: hr.sample-one
        status: plan
        owner_testable: false
        title: "образец карточки"
        summary: "образец"
        volume: { loc: 10, complexity: 1, tokens_k: 5, estimated: true }
        when: { started: null, done: null, tested: null, estimated: true }
"""

STAND_ARCHIVE = "version: 1\nlines: []\n"

# Дверь выбора: пишет свои доводы в журнал и зовёт настоящий select-checks.py.
SELECT_DOOR = """#!/usr/bin/env python3
import json, subprocess, sys
with open(sys.argv[0] + ".calls", "a", encoding="utf-8") as fh:
    fh.write(json.dumps(sys.argv[1:], ensure_ascii=False) + "\\n")
sys.exit(subprocess.run([sys.executable, %r, *sys.argv[1:]]).returncode)
"""


# Писатель тревог, который отказывает в гашении одного ключа, а прочее отдаёт настоящему.
REFUSE_RESOLVE = """import subprocess, sys
if sys.argv[1:] == ["--resolve", %r]:
    sys.exit(6)
sys.exit(subprocess.run([sys.executable, %r, *sys.argv[1:]]).returncode)
"""


def stand_gates() -> str:
    rows = [f'проверка "{n}" python3 scripts/{f}.py\n' for n, f in CHECK_FILES.items()]
    heavy = [f'    проверка "{n}" python3 scripts/{f}.py\n' for n, f in HEAVY.items()]
    return ("#!/usr/bin/env bash\n" + "".join(rows)
            + 'if [ "${1:-}" = "--всё" ]; then\n' + "".join(heavy) + "fi\n")


class Stand:
    """Свой мир одной группы случаев: репозиторий, карта, журналы, паспорт."""

    def __init__(self, base: Path, max_red: int = MASTER_RED_MAX):
        self.base = base
        self.alert = ALERT_TASK
        self.alert_timeout = 60                   # под нагрузкой настоящий писатель тревог идёт дольше 2 с
        self.repo = base / "repo"
        self.log = base / "log"
        self.map = base / "map" / "dev-map.yaml"
        self.archive = base / "map" / "dev-map-archive.yaml"
        self.secrets = base / "secrets"
        self.select_door = base / "select-door.py"
        self.select_calls = Path(str(self.select_door) + ".calls")
        for d in (self.repo / "scripts", self.repo / "harness" / "config", self.log / "locks",
                  self.map.parent, self.secrets, base / "panel", base / "home",
                  base / "heartbeat", base / "state"):
            d.mkdir(parents=True, exist_ok=True)
        self.map.write_text(STAND_MAP, encoding="utf-8")
        self.archive.write_text(STAND_ARCHIVE, encoding="utf-8")
        (self.secrets / "probe-key").write_text("sk" + secrets.token_hex(16) + "\n",
                                                encoding="utf-8")
        (base / "token").write_text("11" + secrets.token_hex(16) + "\n", encoding="utf-8")
        self.select_door.write_text(SELECT_DOOR % str(SELECT), encoding="utf-8")
        self.select_door.chmod(0o755)
        self.settings = {
            "ACTIVE_LINE": "harness", "ALERT_TASKS_PER_WATCHER": "3",
            "MASTER_RED_MAX": str(max_red),
            "ALERT_LOCK_WAIT_SEC": "5", "DEVMAP_SUMMARY_MAX": "500",
            "SERVICE_LOCKS_SUBDIR": "services",
        }
        passport = {
            "PROJECT_DIR": str(self.repo), "LOG_DIR": str(self.log),
            "SECRETS_DIR": str(self.secrets), "TMUX_SESSION": "proba-stop-line",
            "AGENT_START_CMD": "true", "TG_CHAT_ID": "100500",   # не секрет: чат стенда
            "TG_TOKEN_FILE": str(base / "token"), "OWNER_TZ": "",
        }
        (base / "install.conf").write_text(
            "".join(f'{k}="{v}"\n' for k, v in passport.items()), encoding="utf-8")
        (base / "harness.conf").write_text(
            "".join(f'{k}="{v}"\n' for k, v in self.settings.items()), encoding="utf-8")
        self.git = partial(stand_git, self.repo, config=("user.name=proba", "user.email=proba@stand.invalid",
                                                         "core.hooksPath=/dev/null", "commit.gpgsign=false"))
        self._init_repo()

    # ── репозиторий стенда ────────────────────────────────────────────────
    def _init_repo(self) -> None:
        self.git("init", "-q", "-b", "master")
        (self.repo / "scripts" / "gates.sh").write_text(stand_gates(), encoding="utf-8")
        for f in list(CHECK_FILES.values()) + list(HEAVY.values()):
            (self.repo / "scripts" / f"{f}.py").write_text("print('ok')\n", encoding="utf-8")
        (self.repo / "harness" / "config" / "release-train.yaml").write_text(
            "{}\n", encoding="utf-8")
        (self.repo / "harness" / "config" / "mechanisms.yaml").write_text(
            "механизмы: []\n", encoding="utf-8")
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "стенд: начало\n\nDev-Map: hr.stand-base")
        self.c0 = self.head()

    def head(self) -> str:
        return self.git("rev-parse", "HEAD")

    def commit(self, files: list[str], dev_map: str) -> str:
        for rel in files:
            path = self.repo / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("a", encoding="utf-8") as fh:
                fh.write(f"# правка {dev_map}\n")
            self.git("add", rel)
        self.git("commit", "-q", "-m", f"правка {dev_map}\n\nDev-Map: {dev_map}")
        return self.head()

    # ── окружение и зовы ──────────────────────────────────────────────────
    def env(self) -> dict:
        env = dict(os.environ)
        for name in ("CLAUDE_CODE_SESSION_ID", "HARNESS_REPORT",
                     "ALERT_TASKS_PER_WATCHER_MASTER_RED"):
            env.pop(name, None)
        env.update({
            "PYTHONDONTWRITEBYTECODE": "1",
            "HARNESS_HOME": str(self.base / "home"),
            "HARNESS_INSTALL_CONF": str(self.base / "install.conf"),
            "HARNESS_CONF": str(self.base / "harness.conf"),
            "PROJECT_DIR": str(self.repo), "LOG_DIR": str(self.log),
            "SECRETS_DIR": str(self.secrets),
            "HARNESS_DEVMAP": str(self.map), "DEVMAP_ARCHIVE": str(self.archive),
            "HARNESS_ACTIVE_LINE": "harness", "HARNESS_PANEL_STATE": str(self.base / "panel"),
            "HARNESS_DOSKA": str(self.log / "доска.json"),
            "HEARTBEAT_DIR": str(self.base / "heartbeat"), "STATE_DIR": str(self.base / "state"),
            # Проба — корень стенда: ворота гонят из сессии, `claude` — предок пробы.
            "ALERT_STAND_ROOT": str(os.getpid()),
            "STOP_LINE_ALERT_TASK": str(self.alert),
            "STOP_LINE_ALERT_TIMEOUT_SEC": str(self.alert_timeout),
            "STOP_LINE_SELECT": str(self.select_door),
        })
        env.update(self.settings)
        return env

    def result_log(self, name: str, red=(), green=(), flake=(), quarantine=(),
                   noise: bool = False) -> Path:
        """Журнал итога формы К-12; quarantine — красные, которых судит карантин."""
        rows = ["=== ворота харнеса: стенд ==="]
        rows += [f"  ок · {n} — зелёная" for n in green]
        if noise:
            # Вложенный вывод пробы с тем же словом — не вердикт ворот.
            rows.append("       ПЛОХО · вложенный случай чужой пробы — шум журнала")
        rows += [f"  ПЛОХО · {n} (код 1) — красная и соло" for n in list(red) + list(quarantine)]
        rows += [f"  флейк · {n} — красная в общем прогоне (код 1), соло зелёная" for n in flake]
        reds = len(red) + len(quarantine)
        rows.append(f"=== итог: зелёных {len(green) + len(flake)}, красных {reds} ===")
        if quarantine:
            rows += [f"  карантин · {n} — красный, карточка hr.stand-q, до 2099-01-01"
                     for n in quarantine]
            rows.append(f"=== карантин: красных всего {reds}, в карантине {len(quarantine)}, "
                        f"новых красных {len(red)}, бед карантина 0 ===")
        path = self.log / name
        path.write_text("\n".join(rows) + "\n", encoding="utf-8")
        return path

    def stop_line(self, sha: str, clean: bool, journal: Path,
                  live: Path | None = None) -> tuple[int, str, str]:
        args = [sys.executable, str(WRITER), "--источник", "ночной", "--sha", sha,
                "--чисто", "true" if clean else "false", "--журнал", str(journal)]
        if live is not None:
            args += ["--живой-журнал", str(live)]
        try:
            done = subprocess.run(args, env=self.env(), capture_output=True, text=True,
                                  timeout=300, cwd=str(self.base))
        except subprocess.TimeoutExpired:
            return -9, "", "предел 300 с истёк"
        return done.returncode, done.stdout, done.stderr

    def writer(self, *args: str) -> tuple[int, str]:
        """Зов писателя стоп-линии без итога прогона: --открытые, --только-гасить."""
        done = subprocess.run([sys.executable, str(WRITER), *args], env=self.env(), capture_output=True,
                              text=True, timeout=300, cwd=str(self.base))
        return done.returncode, done.stdout

    def open_keys(self) -> set[str]:
        done = subprocess.run([sys.executable, str(ALERT_TASK), "--open"], env=self.env(), capture_output=True,
                              text=True, timeout=60, cwd=str(self.base))
        return {line.split("\t")[0] for line in done.stdout.splitlines()}

    def is_green(self, name: str) -> int:
        done = subprocess.run([sys.executable, str(ALERT_TASK), "--is-green", key_of(name)],
                              env=self.env(), capture_output=True, text=True, timeout=60,
                              cwd=str(self.base))
        return done.returncode

    # ── что вышло ─────────────────────────────────────────────────────────
    def tasks(self) -> list[dict]:
        data = yaml.safe_load(self.map.read_text(encoding="utf-8")) or {}
        return [t for line in data.get("lines") or [] for t in line.get("tasks") or []]

    def cards(self, key: str) -> list[dict]:
        return [t for t in self.tasks() if t.get("источник") == f"тревога:{key}"]

    def card_of(self, name: str) -> dict:
        found = self.cards(key_of(name))
        return found[0] if found else {}

    def master_red_cards(self) -> list[dict]:
        return [t for t in self.tasks()
                if str(t.get("источник") or "").startswith("тревога:master-red:")]

    def events(self, kind: str | None = None) -> list[dict]:
        rows = []
        try:
            lines = (self.log / ALERT_JOURNAL).read_text(encoding="utf-8").splitlines()
        except OSError:
            return rows
        for line in lines:
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if kind is None or row.get("событие") == kind:
                rows.append(row)
        return rows

    def ceiling_events(self) -> int:
        return sum(1 for e in self.events("потолок")
                   if str(e.get("ключ") or "").startswith("master-red:"))

    def stop_rows(self) -> list[dict]:
        try:
            lines = (self.log / STOP_JOURNAL).read_text(encoding="utf-8").splitlines()
        except OSError:
            return []
        return [json.loads(x) for x in lines if x.strip()]

    def select_call_list(self) -> list[list[str]]:
        try:
            lines = self.select_calls.read_text(encoding="utf-8").splitlines()
        except OSError:
            return []
        return [json.loads(x) for x in lines if x.strip()]


def summary_has(card: dict, *parts: str) -> bool:
    text = str(card.get("summary") or "")
    return bool(card) and all(p in text for p in parts)


def greens_except(*red: str) -> list[str]:
    return [n for n in ALL_NAMES if n not in red]


# ── случаи 1, 4, 5, 12: засев, повтор, позеленела, флейк ───────────────────

SEED = ["альфа", "бета", "гамма", "дельта", "эпсилон", "дзета"]


def group_seed(tmp: Path) -> None:
    print("── засев, повтор, позеленела, флейк (случаи 1, 4, 5, 12) ──")
    st = Stand(tmp / "seed", max_red=len(SEED))      # засев не массовый: 6 ≤ предела
    log1 = st.result_log("seed-1.log", red=SEED, green=greens_except(*SEED), noise=True)
    rc, out, err = st.stop_line(st.c0, True, log1)
    cards_born = sum(len(st.cards(key_of(n))) for n in SEED)
    check("1 БОЛЬНОЙ: засев — 6 красных первого итога → код 0, 6 карточек master-red:, "
          "событий «потолок» 0", (0, 6, 0), (rc, cards_born, st.ceiling_events()))
    check("1 засев: в summary каждой карточки «до начала журнала»", [],
          [n for n in SEED if not summary_has(st.card_of(n), "до начала журнала")])
    check("1 засев: title карточки называет имя проверки", [],
          [n for n in SEED if n not in str(st.card_of(n).get("title") or "")])
    rows = st.stop_rows()
    row = rows[-1] if rows else {}
    check("1 засев: строка стоп-линия.jsonl — источник, sha, чисто, красные (шум не вердикт)",
          ("ночной", st.c0, True, sorted(SEED)),
          (row.get("источник"), row.get("sha"), row.get("чисто"), sorted(row.get("красные") or [])))
    check("1 засев: вывод — одна строка «стоп-линия: красных 6, …»", True,
          out.strip().count("\n") == 0 and out.startswith("стоп-линия: красных 6,"))

    c1 = st.commit(["notes.txt"], "hr.stand-seed-1")
    log2 = st.result_log("seed-2.log", red=SEED, green=greens_except(*SEED))
    repeats_before = len(st.events("повтор"))
    rc, out, _ = st.stop_line(c1, True, log2)
    repeated = {e.get("ключ") for e in st.events("повтор")[repeats_before:]}
    check("4 повтор тех же красных → код 0, новых карточек 0, событие «повтор» у всех 6",
          (0, 6, set()),
          (rc, len(st.master_red_cards()), {key_of(n) for n in SEED} - repeated))

    c2 = st.commit(["notes.txt"], "hr.stand-seed-2")
    log3 = st.result_log("seed-3.log", red=SEED[1:], green=greens_except(*SEED[1:]))
    rc, _, _ = st.stop_line(c2, True, log3)
    check("5 позеленела → код 0, alert-task --is-green её ключа 0, соседняя красная — 1",
          (0, 0, 1), (rc, st.is_green("альфа"), st.is_green("бета")))

    c3 = st.commit(["notes.txt"], "hr.stand-seed-3")
    log4 = st.result_log("seed-4.log", red=SEED[2:], green=greens_except(*SEED[1:]),
                         flake=["бета"])
    rc, _, _ = st.stop_line(c3, True, log4)
    check("12 «флейк ·» — зелёный: код 0, открытый ключ гасится (--is-green 0)",
          (0, 0), (rc, st.is_green("бета")))


# ── случай 2: переход трёх проверок, виновник по выбору ────────────────────

def group_transition(tmp: Path) -> None:
    print("── переход и виновник (случай 2) ──")
    st = Stand(tmp / "transition")
    st.stop_line(st.c0, True, st.result_log("tr-1.log", green=ALL_NAMES))
    culprits = {"альфа": st.commit(["scripts/alpha.py"], "hr.stand-alpha"),
                "бета": st.commit(["scripts/beta.py"], "hr.stand-beta"),
                "каппа": st.commit(["scripts/kappa.py"], "hr.stand-kappa")}
    red_sha = st.commit(["notes.txt"], "hr.stand-notes")
    red = list(culprits)
    rc, out, _ = st.stop_line(red_sha, True,
                              st.result_log("tr-2.log", red=red, green=greens_except(*red)))
    check("2 переход 3 проверок → код 0, 3 карточки master-red:", (0, 3),
          (rc, sum(len(st.cards(key_of(n))) for n in red)))
    dev_maps = {"альфа": "hr.stand-alpha", "бета": "hr.stand-beta", "каппа": "hr.stand-kappa"}
    check("2 в summary — sha8 и Dev-Map своего виновника (и тяжёлой «каппа»: выбор с --всё)", [],
          [n for n in red if not summary_has(st.card_of(n), culprits[n][:8], dev_maps[n])])
    calls = st.select_call_list()
    check("2 выбор зван, и каждый зов — с --всё и --корень стенда", (True, []),
          (bool(calls), [c for c in calls if "--всё" not in c or str(st.repo) not in c]))
    check("2 вывод называет переходов 3", True, "переходов 3" in out)


# ── случай 17: длинный диапазон — один тяжёлый зов, ответ прежний ───────────

LONG_SPAN = 40


def choice_one_by_one(st: Stand, commits: list[str]) -> list[tuple[str, set]]:
    """[(подпись коммита, имена его проверок)]: выбор зван на каждый коммит отдельным процессом."""
    choice = []
    for commit in commits:
        files = [f for f in st.git("diff-tree", "-r", "-m", "--no-commit-id", "--name-only", commit).split("\n") if f]
        chosen = subprocess.run([sys.executable, str(SELECT), "--корень", str(st.repo), "--всё", "--имена",
                                 "--файлы", *files], capture_output=True, text=True, timeout=60, check=True)
        trailer = st.git("log", "-1", "--format=%(trailers:key=Dev-Map,valueonly)", commit).strip()
        choice.append((f"{commit[:8]} ({trailer})", set(chosen.stdout.strip().split("|"))))
    return choice


def culprit_text(name: str, choice: list[tuple[str, set]], span: str) -> str:
    """Образец ответа стоп-линии по выбору на каждый коммит."""
    suspects = [label for label, names in choice if name in names]
    return "виновник среди: " + ", ".join(suspects[:5]) if suspects else f"виновник не найден выбором: {span}"


def group_long_span(tmp: Path) -> None:
    print("── длинный диапазон (случай 17) ──")
    st = Stand(tmp / "long")
    st.stop_line(st.c0, True, st.result_log("ls-1.log", green=ALL_NAMES))
    # Альфу правят 7 коммитов — больше предела показа; каппа — тяжёлая, одним, вместе с чужим файлом.
    touched = {i: ["scripts/alpha.py"] for i in range(3, LONG_SPAN, 6)}
    touched[20] = ["scripts/beta.py", "scripts/kappa.py"]
    commits = [st.commit(touched.get(i, ["notes.txt"]), f"hr.stand-ls-{i}") for i in range(LONG_SPAN)]
    red = ["альфа", "каппа", "йота"]                      # йоту не выбирает никто
    rc, _, _ = st.stop_line(commits[-1], True, st.result_log("ls-2.log", red=red, green=greens_except(*red)))
    check(f"17 БОЛЬНОЙ: {LONG_SPAN} коммитов, 3 красных → select-checks зван один раз", (0, 1),
          (rc, len(st.select_call_list())))
    span = f"{st.c0[:8]}..{commits[-1][:8]}"
    choice = choice_one_by_one(st, commits)
    want = {n: culprit_text(n, choice, span) for n in red}
    check("17 образец не пуст: альфу подозревают пять, каппу — один, йоту — никто", [5, 1, 0],
          [want[n].count("(hr.stand-ls-") for n in red])
    check("17 ответ тот же, что у выбора на каждый коммит: состав, порядок, предел показа", [],
          [n for n in red if not summary_has(st.card_of(n), want[n] + ".")])


def group_select_refuses(tmp: Path) -> None:
    print("── выбор отказал (случай 18) ──")
    for label, body in (("код 2", "import sys\nsys.exit(2)\n"),
                        ("строк меньше, чем наборов", "print('альфа')\n")):
        st = Stand(tmp / label.replace(" ", "-"))
        st.stop_line(st.c0, True, st.result_log("rf-1.log", green=ALL_NAMES))
        st.git("commit", "-q", "--allow-empty", "-m", "пустой\n\nDev-Map: hr.stand-rf-0")
        first = st.commit(["scripts/alpha.py"], "hr.stand-rf-1")
        last = st.commit(["notes.txt"], "hr.stand-rf-2")
        st.select_door.write_text(body, encoding="utf-8")
        rc, _, _ = st.stop_line(last, True, st.result_log("rf-2.log", red=["альфа"], green=greens_except("альфа")))
        check(f"18 {label} → «выбор отказал» на первом коммите с файлами, а не ложный виновник", (0, True),
              (rc, summary_has(st.card_of("альфа"), f"виновник не найден: выбор отказал на {first[:8]}")))


# ── случаи 3, 6: грязное дерево, карантин ──────────────────────────────────

def group_dirty(tmp: Path) -> None:
    print("── грязное дерево и карантин (случаи 3, 6) ──")
    st = Stand(tmp / "dirty")
    st.stop_line(st.c0, True, st.result_log("dirty-1.log", green=ALL_NAMES))
    c1 = st.commit(["scripts/alpha.py"], "hr.stand-dirty-a")
    c2 = st.commit(["scripts/beta.py"], "hr.stand-dirty-b")
    calls_before = len(st.select_call_list())
    log2 = st.result_log("dirty-2.log", red=["альфа"], quarantine=["тета"],
                         green=greens_except("альфа", "тета"))
    rc, _, _ = st.stop_line(c2, False, log2)
    check("3 итог «чисто: false» с переходом → «виновник не ищется: дерево грязное», "
          "выбор не зван", (0, True, 0),
          (rc, summary_has(st.card_of("альфа"), "виновник не ищется: дерево грязное"),
           len(st.select_call_list()) - calls_before))
    check("3 sha виновника в summary нет", False, c1[:8] in str(st.card_of("альфа").get("summary")))
    rows = st.stop_rows()
    row = rows[-1] if rows else {}
    check("6 красная под «карантин ·» → карточки нет, имя в «карантин» строки журнала",
          (0, 1, ["тета"], False),
          (rc, len(st.cards(key_of("альфа"))), row.get("карантин"),
           "тета" in (row.get("красные") or [])))
    check("6 у карантинной карточки нет", 0, len(st.cards(key_of("тета"))))


# ── случай 7: массовое покраснение и его память ────────────────────────────

def group_mass(tmp: Path) -> None:
    print("── массовое покраснение (случай 7) ──")
    st = Stand(tmp / "mass")
    st.stop_line(st.c0, True, st.result_log("mass-1.log", green=ALL_NAMES))
    red = ["альфа", "бета", "гамма", "дельта"]          # MASTER_RED_MAX + 1
    c1 = st.commit([f"scripts/{CHECK_FILES[n]}.py" for n in red], "hr.stand-mass")
    rc, _, _ = st.stop_line(c1, True, st.result_log("mass-2.log", red=red,
                                                    green=greens_except(*red)))
    mass = [t for t in st.master_red_cards()
            if str(t.get("источник")).startswith("тревога:master-red:mass-")]
    own = sum(len(st.cards(key_of(n))) for n in red)
    check(f"7 переходов {MASTER_RED_MAX + 1} > MASTER_RED_MAX={MASTER_RED_MAX} → код 0, "
          "одна карточка mass-, своих 0", (0, 1, 0), (rc, len(mass), own))
    check("7 карточка массового называет все имена", [],
          [n for n in red if not mass or n not in str(mass[0].get("summary"))])
    c2 = st.commit(["notes.txt"], "hr.stand-mass-2")
    rc, _, _ = st.stop_line(c2, True, st.result_log("mass-3.log", red=red,
                                                    green=greens_except(*red)))
    check("7 следующий итог с теми же красными → своих по-прежнему 0, master-red: карточка одна",
          (0, 0, 1), (rc, sum(len(st.cards(key_of(n))) for n in red),
                      len(st.master_red_cards())))


def group_mass_unseen(tmp: Path) -> None:
    print("── массовое: красные имена, которых журнал не видел (случай 16) ──")
    st = Stand(tmp / "unseen", max_red=8)
    st.stop_line(st.c0, True, st.result_log("us-1.log", green=ALL_NAMES))
    red = [f"новая-{i:02d}" for i in range(12)]
    rc, _, _ = st.stop_line(st.commit(["notes.txt"], "hr.stand-us"), True,
                            st.result_log("us-2.log", red=red, green=ALL_NAMES))
    cards = st.master_red_cards()
    check("16 БОЛЬНОЙ: 12 красных без истории > 8 → одна карточка mass- со всеми именами", (0, 1, True, []),
          (rc, len(cards), str(cards[0].get("источник")).startswith("тревога:master-red:mass-") if cards else False,
           [n for n in red if not cards or n not in str(cards[0].get("summary"))]))


# ── случаи 14, 15: массовое на пустом журнале, писатель тревог висит ───────

def group_first_mass(tmp: Path) -> None:
    print("── массовое на первом прогоне (случай 14) ──")
    st = Stand(tmp / "first", max_red=8)
    red = [f"красная-{i:02d}" for i in range(20)]
    rc, out, _ = st.stop_line(st.c0, True, st.result_log("fm-1.log", red=red, green=ALL_NAMES))
    mass = [t for t in st.master_red_cards()
            if str(t.get("источник")).startswith("тревога:master-red:mass-")]
    rows = st.stop_rows()
    check("14 пустой журнал, 20 красных > MASTER_RED_MAX=8 → код 0, одна карточка mass-, "
          "своих 0, строка журнала записана", (0, 1, 1, 1),
          (rc, len(mass), len(st.master_red_cards()), len(rows)))


def group_alert_hangs(tmp: Path) -> None:
    print("── писатель тревог висит (случай 15) ──")
    st = Stand(tmp / "hang")
    st.alert_timeout = 2
    st.alert = tmp / "hang-alert.py"
    st.alert.write_text("import time\ntime.sleep(30)\n", encoding="utf-8")
    rc, _, err = st.stop_line(st.c0, True, st.result_log("hang-1.log", red=["альфа"],
                                                         green=greens_except("альфа")))
    check("15 писатель тревог висит дольше предела → код 1, строка журнала записана, "
          "отказ назван, без трассировки", (1, 1, True, False),
          (rc, len(st.stop_rows()), "писатель тревог отказал" in err, "Traceback" in err))


# ── случай 8: «не судилась» — не «зелёная» ─────────────────────────────────

def group_unjudged(tmp: Path) -> None:
    print("── пропуск суда (случай 8) ──")
    st = Stand(tmp / "unjudged")
    st.stop_line(st.c0, True, st.result_log("un-1.log", green=ALL_NAMES))
    c1 = st.commit(["scripts/alpha.py"], "hr.stand-un-1")
    st.stop_line(c1, True, st.result_log("un-2.log", green=greens_except("альфа")))
    c2 = st.commit(["notes.txt"], "hr.stand-un-2")
    rc, _, _ = st.stop_line(c2, True, st.result_log("un-3.log", red=["альфа"],
                                                    green=greens_except("альфа")))
    card = st.card_of("альфа")
    check("8 X не судилась в итоге 2 → итог 3 берёт зелёный итог 1: виновник — правка из "
          "итога 2, а не последняя", (0, True, False),
          (rc, summary_has(card, c1[:8], "hr.stand-un-1"), c2[:8] in str(card.get("summary"))))


# ── случаи 9, 10, 11: выбор пуст, один коммит, живая проверка ──────────────

def group_selection(tmp: Path) -> None:
    print("── виновник не найден, один коммит, живая (случаи 9, 10, 11) ──")
    st = Stand(tmp / "nobody")
    st.stop_line(st.c0, True, st.result_log("nb-1.log", green=ALL_NAMES))
    st.commit(["notes.txt"], "hr.stand-nb-1")
    c2 = st.commit(["readme.txt"], "hr.stand-nb-2")
    rc, _, _ = st.stop_line(c2, True, st.result_log("nb-2.log", red=["альфа"],
                                                    green=greens_except("альфа")))
    check("9 ни один коммит не выбирает X → код 0, «виновник не найден выбором»", (0, True),
          (rc, summary_has(st.card_of("альфа"), "виновник не найден выбором")))

    st = Stand(tmp / "single")
    st.stop_line(st.c0, True, st.result_log("one-1.log", green=ALL_NAMES))
    c1 = st.commit(["notes.txt"], "hr.stand-one")
    rc, _, _ = st.stop_line(c1, True, st.result_log("one-2.log", red=["альфа"],
                                                    green=greens_except("альфа")))
    check("10 один коммит в диапазоне → виновник он (sha8 и Dev-Map), select-checks не зван",
          (0, True, 0), (rc, summary_has(st.card_of("альфа"), c1[:8], "hr.stand-one"),
                         len(st.select_call_list())))

    st = Stand(tmp / "live")
    live1 = st.base / "live-1.log"
    live1.write_text(f"  ок · {LIVE_NAME} — зелёная\n=== итог: зелёных 1, красных 0 ===\n",
                     encoding="utf-8")
    st.stop_line(st.c0, True, st.result_log("lv-1.log", green=ALL_NAMES), live1)
    st.commit(["scripts/alpha.py"], "hr.stand-lv-1")
    c2 = st.commit(["notes.txt"], "hr.stand-lv-2")
    live2 = st.base / "live-2.log"
    live2.write_text(f"  ПЛОХО · {LIVE_NAME} (код 1) — красная и соло\n"
                     "=== итог: зелёных 0, красных 1 ===\n", encoding="utf-8")
    rc, _, _ = st.stop_line(c2, True, st.result_log("lv-2.log", green=ALL_NAMES), live2)
    check("11 имя из --живой-журнал → код 0, «судит машину», select-checks не зван",
          (0, True, 0), (rc, summary_has(st.card_of(LIVE_NAME), "судит машину"),
                         len(st.select_call_list())))


# ── случай 14: имя проверки с « — » ─────────────────────────────────────────

def group_dash(tmp: Path) -> None:
    # Почему: вердикт «  ок · <имя> — <хвост>» делит имя и хвост тем же « — », что
    # бывает внутри имени (8 проверок gates.sh). Срезанное имя уходило в карточку,
    # и `gates.sh --только '<имя из карточки>'` отвечал «выбрано, не прогнано».
    print("── имя проверки с « — » (случай 14) ──")
    name = "лямбда — с тире"
    st = Stand(tmp / "dash")
    with (st.repo / "scripts" / "gates.sh").open("a", encoding="utf-8") as fh:
        fh.write(f'проверка "{name}" python3 scripts/alpha.py\n')
    # Разбор — без писателя тревог: откажи он, карточек нет ни по полному имени, ни по срезу,
    # и случай ниже судил бы пустоту.
    spec = importlib.util.spec_from_file_location("stop_line_under_test", WRITER)
    writer = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(writer)
    parsed = writer.parse_verdicts(st.result_log("d-0.log", red=[name], green=["альфа", "бета"])
                                   .read_text(encoding="utf-8"), writer.declared_names(st.repo))
    check("14 разбор: красная и зелёные по полным именам", ([name], ["альфа", "бета"]),
          (parsed["красные"], parsed["зелёные"]))
    st.stop_line(st.c0, True, st.result_log("d-1.log", green=ALL_NAMES + [name]))
    c1 = st.commit(["notes.txt"], "hr.stand-dash")
    rc, _, _ = st.stop_line(c1, True, st.result_log("d-2.log", red=[name], green=ALL_NAMES))
    check("14 красная с « — » в имени → карточка по ПОЛНОМУ имени, не по срезу", (0, 1, 0),
          (rc, len(st.cards(key_of(name))), len(st.cards(key_of("лямбда")))))
    rc, _, _ = st.stop_line(c1, True, st.result_log("d-3.log", green=ALL_NAMES + [name]))
    check("14 зелёная с « — » в имени гасит свою карточку", (0, 0), (rc, st.is_green(name)))


# ── случаи 19–22: гашение узким прогоном ───────────────────────────────────

def group_quench(tmp: Path) -> None:
    print("── узкий прогон только гасит (случай 19) ──")
    st = Stand(tmp / "quench")
    shard = "альфа 1/2"
    red = [shard, "бета", "гамма"]
    st.stop_line(st.c0, True, st.result_log("q-1.log", red=red, green=greens_except("альфа", *red)))
    rows, cards = len(st.stop_rows()), len(st.master_red_cards())
    rc, out = st.writer("--открытые")
    check("19 --открытые: имена открытых красных, шард — своим именем", (0, sorted(red)), (rc, sorted(out.splitlines())))
    # «дельта» красна впервые: полный итог завёл бы ей карточку.
    rc, out = st.writer("--только-гасить", "--журнал",
                        str(st.result_log("q-2.log", red=["бета", "дельта"], green=[shard])))
    check("19 узкий прогон: зелёная погашена, красная и не прогнанная открыты", (0, {key_of("бета"), key_of("гамма")}),
          (rc, st.open_keys()))
    check("19 узкий прогон: новых карточек и строк итога нет, «снято 1»", (cards, rows, True),
          (len(st.master_red_cards()), len(st.stop_rows()), "снято 1" in out))


def group_quench_both(tmp: Path) -> None:
    print("── имя и «ок», и «ПЛОХО» в одном журнале (случай 23) ──")
    st = Stand(tmp / "both")
    st.stop_line(st.c0, True, st.result_log("b-1.log", red=["альфа", "бета"], green=greens_except("альфа", "бета")))
    st.writer("--только-гасить", "--журнал", str(st.result_log("b-2.log", red=["альфа"], green=["альфа", "бета"])))
    check("23 БОЛЬНОЙ: красная сильнее зелёной — тревога открыта, просто зелёная погашена", {key_of("альфа")}, st.open_keys())


def group_quench_refused(tmp: Path) -> None:
    print("── писатель тревог отказал в гашении (случай 20) ──")
    st = Stand(tmp / "refused")
    st.stop_line(st.c0, True, st.result_log("r-1.log", red=["альфа", "бета"], green=greens_except("альфа", "бета")))
    st.alert = tmp / "refuse-alert.py"
    st.alert.write_text(REFUSE_RESOLVE % (key_of("альфа"), str(ALERT_TASK)), encoding="utf-8")
    log = st.result_log("r-2.log", green=ALL_NAMES)
    rc, out = st.writer("--только-гасить", "--журнал", str(log))
    check("20 отказ в гашении не в счёте: снято 1 из 2, код 1", (1, True, {key_of("альфа")}),
          (rc, "снято 1" in out, st.open_keys()))
    # Поломка, которую ловит: код --open не смотрится, и «писатель сломан» читается как «открытых нет».
    st.alert.write_text("import sys\nsys.exit('писатель сломан')\n", encoding="utf-8")
    check("20 БОЛЬНОЙ: --open сломан — --открытые отвечает кодом 1, а не пустым списком", (1, ""), st.writer("--открытые"))
    rc, out = st.writer("--только-гасить", "--журнал", str(log))
    check("20 --open сломан — гашение отказано кодом 1", (1, False), (rc, "снято" in out))


def group_quench_mass(tmp: Path) -> None:
    print("── массовая гаснет по своим проверкам (случай 21) ──")
    st = Stand(tmp / "mass-narrow")
    red = ["альфа", "бета", "гамма", "дельта"]
    st.stop_line(st.c0, True, st.result_log("m-1.log", green=ALL_NAMES))
    c1 = st.commit(["notes.txt"], "hr.stand-mn")
    st.stop_line(c1, True, st.result_log("m-2.log", red=red, green=greens_except(*red)))
    mass = {f"master-red:mass-{c1[:8]}"}
    check("21 стенд: открыта одна массовая", mass, st.open_keys())
    st.writer("--только-гасить", "--журнал", str(st.result_log("m-3.log", green=red[:2])))
    check("21 БОЛЬНОЙ: прогон судил две из четырёх — массовая открыта", mass, st.open_keys())
    c2 = st.commit(["notes.txt"], "hr.stand-mn-2")
    st.stop_line(c2, True, st.result_log("m-4.log", green=greens_except("дельта"), quarantine=["дельта"]))
    check("21 три зелёные, четвёртая судима под карантином — массовая погашена", set(), st.open_keys())


def group_quarantine_row(tmp: Path) -> None:
    print("── строка беды карантина — не проверка (случай 22) ──")
    st = Stand(tmp / "quarantine-row")
    log = st.result_log("k-1.log", red=["альфа"], green=greens_except("альфа"))
    with log.open("a", encoding="utf-8") as fh:
        fh.write("  ПЛОХО · карантин: бета — срок вышел 2026-12-19 (карточка hr.stand-q)\n")
    rc, _, _ = st.stop_line(st.c0, True, log)
    check("22 БОЛЬНОЙ: беда карантина тревоги master-red не заводит, красная проверка — заводит",
          (0, {key_of("альфа")}), (rc, st.open_keys()))
    # Тревога, заведённая на такую строку прежним кодом: зелёной с этим именем не бывает.
    old = key_of("карантин: бета")
    subprocess.run([sys.executable, str(ALERT_TASK), "--key", old, "--title", "Красна в master: карантин: бета"],
                   env=st.env(), capture_output=True, timeout=60, cwd=str(st.base), check=True)
    _, out = st.writer("--открытые")
    check("22 прежняя тревога на строку карантина: --открытые называет саму проверку", ["альфа", "бета"],
          sorted(out.splitlines()))
    st.writer("--только-гасить", "--журнал", str(st.result_log("k-2.log", red=["бета 2/2"], green=["бета 1/2"])))
    check("22 зелен один шард из двух — прежняя тревога открыта", {key_of("альфа"), old}, st.open_keys())
    st.writer("--только-гасить", "--журнал", str(st.result_log("k-3.log", red=["альфа"], green=["бета 1/2", "бета 2/2"])))
    check("22 проверка зелёная всеми шардами — прежняя тревога погашена", {key_of("альфа")}, st.open_keys())


# ── случай 13: немой разбор ────────────────────────────────────────────────

def group_mute(tmp: Path) -> None:
    print("── немой разбор (случай 13) ──")
    st = Stand(tmp / "mute")
    mute = st.log / "mute.log"
    mute.write_text("=== ворота харнеса: стенд ===\n=== итог: зелёных 0, красных 0 ===\n",
                    encoding="utf-8")
    rc, _, err = st.stop_line(st.c0, True, mute)
    check("13 итог без строк вердиктов, но с «=== итог» → писатель есть, код 2, строки в "
          "журнале нет, без трассировки", (True, 2, 0, False),
          (WRITER.is_file(), rc, len(st.stop_rows()), "Traceback" in err))


def group_red_output(tmp: Path) -> None:
    print("── полный вывод красной назван в тревоге (случай 24) ──")
    st = Stand(tmp / "red-output")
    folder = st.log / "gates-red"
    st.stop_line(st.c0, True, st.result_log("ro-1.log", green=ALL_NAMES))
    journal = st.log / "ro-2.log"
    # «бета» отложена сразу под «альфой»: её первый файл не должен достаться «альфе».
    journal.write_text(
        "  ПЛОХО · альфа (код 1)\n       первая строка пробы\n"
        f"       вывод целиком: {folder}/1-альфа.log\n"
        "  красная в общем прогоне · бета (код 1) — перепрогон соло в конце\n"
        f"       вывод целиком: {folder}/2-бета.log\n"
        f"  ПЛОХО · бета (код 1) — красная и соло\n       вывод соло целиком: {folder}/3-бета.log\n"
        "  ПЛОХО · гамма (код 1)\n       старые ворота файла не пишут\n", encoding="utf-8")
    rc, _, _ = st.stop_line(st.commit(["notes.txt"], "hr.stand-ro"), True, journal)
    check("24 БОЛЬНОЙ: карточка красной называет файл её вывода, а не соседкин", (0, True, False),
          (rc, summary_has(st.card_of("альфа"), f"{folder}/1-альфа.log"), summary_has(st.card_of("альфа"), "бета.log")))
    check("24 красная и соло → назван вывод соло", True, summary_has(st.card_of("бета"), f"{folder}/3-бета.log"))
    check("24 файла нет → карточка есть, пути нет", (True, False),
          (bool(st.card_of("гамма")), summary_has(st.card_of("гамма"), "вывод:")))
    mass = Stand(tmp / "red-output-mass")
    mass.stop_line(mass.c0, True, mass.result_log("ro-3.log", green=ALL_NAMES))
    journal = mass.log / "ro-4.log"
    journal.write_text("".join(f"  ПЛОХО · {n} (код 1)\n       вывод целиком: {folder}/{n}.log\n" for n in SEED),
                       encoding="utf-8")
    mass.stop_line(mass.commit(["notes.txt"], "hr.stand-ro"), True, journal)
    cards = mass.master_red_cards()
    check("24 массовая называет каталог выводов", (1, True),
          (len(cards), summary_has(cards[0] if cards else {}, f"Выводы красных: {folder}.")))


GROUPS = {"seed": group_seed, "red_output": group_red_output, "transition": group_transition, "dirty": group_dirty,
          "mass": group_mass, "unjudged": group_unjudged, "selection": group_selection,
          "mute": group_mute, "first_mass": group_first_mass, "alert_hangs": group_alert_hangs,
          "dash": group_dash, "long_span": group_long_span, "select_refuses": group_select_refuses,
          "mass_unseen": group_mass_unseen, "quench": group_quench, "quench_refused": group_quench_refused,
          "quench_both": group_quench_both,
          "quench_mass": group_quench_mass, "quarantine_row": group_quarantine_row}


def main(argv: list[str]) -> int:
    if not WRITER.is_file():
        print(f"ПРОБА КРАСНАЯ: писателя нет ({WRITER})")
    chosen = argv[argv.index("--group") + 1].split(",") if "--group" in argv else list(GROUPS)
    check("писатель scripts/stop-line.py существует", True, WRITER.is_file())
    live_before = sha1_file(LIVE_MAP)
    with tempfile.TemporaryDirectory(prefix="stop-line-probe-") as tmp:
        for name in chosen:
            try:
                GROUPS[name](Path(tmp) / name)
            except Exception as error:  # падение группы — провал, а не тишина
                check(f"группа {name} дошла до конца", "дошла",
                      f"упала: {type(error).__name__}: {error}")
            check(f"группа {name}: боевая карта не тронута", live_before, sha1_file(LIVE_MAP))
    print(f"стоп-линия --selftest: случаев {cases.paths}, падений {cases.failures}")
    return 0 if cases.ok else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
