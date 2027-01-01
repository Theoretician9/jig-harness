#!/usr/bin/env python3
"""Проба режимов харнеса, срез 1 (спека задачи режимов §3, §7;
план docs/plans/2026-11-26-harness-modes.md, Task 1, 4, 5, 6).

Форма записи режима в harness/config/modes.yaml (её держит случай А):
    обязательные_задания: [id, …]
    режимы:
      хакатон: {смысл: …, кроме_заданий: [id, …]}   # ключей нет: вход — значения образцов
      экономный:
        смысл: …
        harness.conf: {КЛЮЧ: "значение"}           # ключи образца harness.conf
        models.yaml:  {"модели.смена": opus, …}     # путь «раздел.ключ» -> значение
        pipeline.yaml: {"шаги.мелкая": [], "помощники.мелкая": {всего: 0, ревью: 0}}
        задания: [id, …]          # сверх обязательных
        службы_проверок: []

Механизмы проба находит РЯДОМ С СОБОЙ (подмена «из-копии»): из копии дерева зовётся
копия пробы, и мутант судится там же. Стенд свой на каждый случай: mktemp, свои
HARNESS_HOME / HARNESS_CONF / HARNESS_INSTALL_CONF / STATE_DIR / LOG_DIR / HARNESS_STARTER.
Боевой /etc и живые журналы не трогаются.

    python3 scripts/test_harness_modes.py [имя-группы …]   # А Б В Г Д Ж З И К Л М Н О П Р С Т У

Группы Ж–Р — ядро режимов (план docs/plans/2026-12-01-harness-modes-standard.md, Task 1):
одно «разрешено ли» harness_modes.allowed, картина picture(), цель смены без слепка, печать
без довода (строка на каждое выключенное, в строке — его id), --подключить, весть через
<корень>/scripts/tg_send.sh, check-name/current, смена opus в каждом режиме.
"""
import base64
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import tokenize
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts" / "lib"))
import demon_parts  # noqa: E402
import machine_stubs  # noqa: E402

CONFIG = ROOT / "harness" / "config"
MODES = CONFIG / "modes.yaml"
MODE_PY = ROOT / "scripts" / "harness-mode.py"
RUN_BG = ROOT / "scripts" / "run-background.sh"
INSTALL_NEW = ROOT / "scripts" / "install-new.py"

LIGHT = "экономный"
# Запись без ключей: вход в неё — значения образцов пакета, задания — все, кроме своих «кроме_заданий».
HACKATHON = "хакатон"
# Пустой HARNESS_MODE — обычный: под этим именем уходит слепок исходного стенда.
USUAL = "обычный"
MODELS = {"opus", "sonnet", "haiku", "fable"}
# Должно жить в любом режиме (спека §2 «во всех режимах», ревью Р-4).
MUST_LIVE = {"backup", "restore-probe", "memory-commit", "update-watch", "session-warden",
             "sentinel", "limit-watch", "check-login-expiry", "heavy-queue", "claude-mem-fix",
             "process-dispatcher"}
# Фоновые с моделью и службы проверок: в экономном погашены (спека §2, ревью Р-3, Р-5).
LIGHT_OFF = {"check-builder", "checks-stream", "nightly-gates", "nightly-mutations",
             "acceptance-watch", "devmap-selfheal", "task-closer", "build-board",
             "product-health", "project-revision", "ton-watch", "self-prompt-live"}
# id, которые обёртку зовут не из крона (ревью Р-5).
NESTED_IDS = {"self-prompt-live"}

results = []


def check(name: str, ok: bool, detail: str = "") -> None:
    results.append((name, bool(ok)))
    print(f"  {'ок   ' if ok else 'ПРОВАЛ'} {name}" + ("" if ok else f" — {detail}"))


def load_yaml(path: Path):
    return yaml.safe_load(path.read_text(encoding="utf-8")) or {}


def modes_data():
    """(данные, причина): modes.yaml не прочитан — это провал, а не пустота."""
    if not MODES.is_file():
        return None, f"нет {MODES.relative_to(ROOT)}"
    try:
        return load_yaml(MODES), ""
    except yaml.YAMLError as err:
        return None, f"modes.yaml не читается: {err}"


def dotted(data: dict, path: str):
    section, _, key = path.partition(".")
    value = data.get(section)
    if not key:
        return value
    return (value or {}).get(key) if isinstance(value, dict) else None


def conf_values(path: Path) -> dict:
    sys.path.insert(0, str(ROOT / "scripts" / "lib"))
    import config
    return config.из_файла(str(path))


def comment_lines(path: Path) -> int:
    return sum(1 for line in path.read_text(encoding="utf-8").splitlines()
               if line.lstrip().startswith("#"))


def universe() -> set:
    library = load_yaml(CONFIG / "process-library.yaml")
    return set((library.get("процессы") or {}).keys()) | NESTED_IDS


def light_jobs(data: dict) -> set:
    light = (data.get("режимы") or {}).get(LIGHT) or {}
    jobs = [j for j in (light.get("задания") or []) if not str(j).startswith("+")]
    return set(jobs) | set(data.get("обязательные_задания") or [])


class Stand:
    """Корень стенда: дерево (harness/config), паспорт (etc), пакет (pkg), состояние, журналы."""

    def __init__(self):
        self.root = Path(tempfile.mkdtemp(prefix="modes-probe-"))
        self.cfg = self.root / "harness" / "config"
        self.cfg.mkdir(parents=True)
        self.etc = self.root / "etc"
        self.etc.mkdir()
        self.pkg_cfg = self.root / "pkg" / "harness" / "config"
        self.pkg_cfg.mkdir(parents=True)
        for name in ("models.yaml", "pipeline.yaml", "process-library.yaml", "system-jobs.yaml"):
            shutil.copy(CONFIG / name, self.cfg / name)
            shutil.copy(CONFIG / name, self.pkg_cfg / name)
        if MODES.is_file():
            shutil.copy(MODES, self.cfg / "modes.yaml")
        shutil.copy(CONFIG / "harness.conf", self.etc / "harness.conf")
        shutil.copy(CONFIG / "harness.conf", self.pkg_cfg / "harness.conf")
        (self.etc / "install.conf").write_text(
            f'PROJECT_DIR="{self.root}"\nPROJECT_NAME="modes-probe"\n', encoding="utf-8")
        for sub in ("state", "log", "hb", "panel"):
            (self.root / sub).mkdir()

    @property
    def conf(self) -> Path:
        return self.etc / "harness.conf"

    def env(self, **extra) -> dict:
        env = dict(os.environ)
        for key in ("HARNESS_MODE", "BACKGROUND_PROCESSES", "MAP_FROM_MESSAGE_ENABLED"):
            env.pop(key, None)
        env.update({
            "HARNESS_HOME": str(self.etc), "HARNESS_CONF": str(self.conf),
            "HARNESS_INSTALL_CONF": str(self.etc / "install.conf"),
            "STATE_DIR": str(self.root / "state"), "LOG_DIR": str(self.root / "log"),
            "HARNESS_LOG_DIR": str(self.root / "log"), "HARNESS_RUNS_DIR": str(self.root / "log"),
            "HEARTBEAT_DIR": str(self.root / "hb"), "PANEL_STATE_DIR": str(self.root / "panel"),
            "HARNESS_STARTER": str(self.root / "pkg"),
            "HARNESS_MODES": str(self.cfg / "modes.yaml"),
            "HARNESS_PROCESS_LIBRARY": str(self.cfg / "process-library.yaml"),
            "HARNESS_SELFTEST": "1",
        })
        env.update(extra)
        return env

    def set_conf(self, key: str, value: str) -> None:
        lines = [l for l in self.conf.read_text(encoding="utf-8").splitlines()
                 if not l.startswith(f"{key}=")]
        lines.append(f'{key}="{value}"')
        self.conf.write_text("\n".join(lines) + "\n", encoding="utf-8")

    def mode(self, *args, timeout=60):
        return subprocess.run([sys.executable, str(MODE_PY), *args, "--корень", str(self.root)],
                              env=self.env(), capture_output=True, text=True, timeout=timeout)

    def files(self) -> dict:
        return {"harness.conf": self.conf.read_bytes(),
                "models.yaml": (self.cfg / "models.yaml").read_bytes(),
                "pipeline.yaml": (self.cfg / "pipeline.yaml").read_bytes()}

    def cleanup(self):
        shutil.rmtree(self.root, ignore_errors=True)


# --- А: данные режимов ------------------------------------------------------------------
def group_a():
    print("А) данные harness/config/modes.yaml")
    data, why = modes_data()
    check("А1 modes.yaml читается, режимы — ровно хакатон, обычный, экономный, обязательные_задания непусты",
          data is not None and set((data.get("режимы") or {}).keys()) == {HACKATHON, USUAL, LIGHT}
          and bool(data.get("обязательные_задания")), why or "нет режима или обязательных")
    if data is None:
        for name in ("А2 id списков — из вселенной process-library.yaml + вложенные",
                     "А3 обязательные включают всё, что должно жить",
                     "А4 экономный гасит фоновые с моделью и службы проверок",
                     "А5 ключи экономного есть в образцах, модели из перечня",
                     "А6 экономный НЕ ставит смене sonnet: модели.смена = opus",
                     "А7 экономный: разбор сообщений моделью выкл, помощников 0, ступеней мелкой нет"):
            check(name, False, why)
        return
    light = data["режимы"][LIGHT]
    ids = light_jobs(data) | set(light.get("службы_проверок") or [])
    unknown = sorted(ids - universe())
    check("А2 id списков — из вселенной process-library.yaml + вложенные",
          bool(ids) and not unknown, f"неизвестные: {unknown}" if unknown else "списки пусты")
    missing = sorted(MUST_LIVE - set(data.get("обязательные_задания") or []))
    check("А3 обязательные включают всё, что должно жить", not missing, f"нет: {missing}")
    leaked = sorted(LIGHT_OFF & ids)
    check("А4 экономный гасит фоновые с моделью и службы проверок",
          not leaked and light.get("службы_проверок") == [], f"в списке экономного: {leaked}, "
          f"службы_проверок={light.get('службы_проверок')!r}")
    sample = conf_values(CONFIG / "harness.conf")
    bad_keys = sorted(k for k in (light.get("harness.conf") or {}) if k not in sample)
    models_cfg = load_yaml(CONFIG / "models.yaml")
    bad_models = sorted(f"{k}={v}" for k, v in (light.get("models.yaml") or {}).items()
                        if str(v) not in MODELS or dotted(models_cfg, k) is None)
    pipeline_cfg = load_yaml(CONFIG / "pipeline.yaml")
    bad_pipe = sorted(k for k in (light.get("pipeline.yaml") or {}) if dotted(pipeline_cfg, k) is None)
    check("А5 ключи экономного есть в образцах, модели из перечня",
          bool(light.get("harness.conf")) and bool(light.get("models.yaml"))
          and not bad_keys and not bad_models and not bad_pipe,
          f"harness.conf: {bad_keys}, models.yaml: {bad_models}, pipeline.yaml: {bad_pipe}")
    shift = (light.get("models.yaml") or {}).get("модели.смена")
    check("А6 экономный НЕ ставит смене sonnet: модели.смена = opus", shift == "opus",
          f"модели.смена={shift!r} (слово владельца 26.11 17:0x)")
    pipe = light.get("pipeline.yaml") or {}
    helpers = pipe.get("помощники.мелкая") or {}
    check("А7 экономный: разбор сообщений моделью выкл, помощников 0, ступеней мелкой нет",
          str((light.get("harness.conf") or {}).get("MAP_FROM_MESSAGE_ENABLED")) == "0"
          and helpers.get("всего") == 0 and pipe.get("шаги.мелкая") == [],
          f"MAP_FROM_MESSAGE_ENABLED={(light.get('harness.conf') or {}).get('MAP_FROM_MESSAGE_ENABLED')!r}, "
          f"помощники.мелкая={helpers!r}, шаги.мелкая={pipe.get('шаги.мелкая')!r}")
    group_a_hackathon(data)


def group_a_hackathon(data: dict) -> None:
    """Хакатон — запись без ключей и без белого списка: гасит только свои «кроме_заданий»."""
    entry = data["режимы"].get(HACKATHON) or {}
    denied = set(entry.get("кроме_заданий") or [])
    keyed = [name for name in SWITCH_FILES if entry.get(name)]
    check("А8 хакатон: ключей нет, белого списка нет, гасит ночные прогоны и мутации, обязательные не гасит",
          bool(entry) and not keyed and "задания" not in entry
          and {"nightly-gates", "nightly-mutations"} <= denied <= universe()
          and not denied & set(data.get("обязательные_задания") or []),
          f"ключи у {keyed}; задания={entry.get('задания')!r}; кроме_заданий={sorted(denied)}")
    sys.path.insert(0, str(LIB))
    import harness_modes
    order = list(data["режимы"])
    answers = {pair: harness_modes.heavier(*pair, data) for pair in
               ((HACKATHON, LIGHT), (HACKATHON, ""), (USUAL, LIGHT), (LIGHT, HACKATHON), (USUAL, ""), (LIGHT, ""))}
    check("А9 тяжелее: экономный < обычный < хакатон; пустой текущий — обычный",
          order == [HACKATHON, USUAL, LIGHT] and answers == {
              (HACKATHON, LIGHT): True, (HACKATHON, ""): True, (USUAL, LIGHT): True,
              (LIGHT, HACKATHON): False, (USUAL, ""): False, (LIGHT, ""): False},
          f"порядок записей {order}; ответы {answers}")


# --- Б: переключение harness-mode.py --------------------------------------------------
def light_expected(stand: Stand):
    data = load_yaml(stand.cfg / "modes.yaml") if (stand.cfg / "modes.yaml").is_file() else {}
    return ((data.get("режимы") or {}).get(LIGHT)) or {}


def mismatches(stand: Stand, entry: dict) -> list:
    bad = []
    conf = conf_values(stand.conf)
    for key, value in (entry.get("harness.conf") or {}).items():
        if conf.get(key) != str(value):
            bad.append(f"harness.conf {key}={conf.get(key)!r}≠{value!r}")
    for name in ("models.yaml", "pipeline.yaml"):
        live = load_yaml(stand.cfg / name)
        for key, value in (entry.get(name) or {}).items():
            if dotted(live, key) != value:
                bad.append(f"{name} {key}={dotted(live, key)!r}≠{value!r}")
    return bad


def group_b():
    print("Б) harness-mode.py: запись, слепок, возврат")
    if not MODE_PY.is_file():
        for name in ("Б1 экономный пишет ключи режима и HARNESS_MODE", "Б2 комментарии целы, yaml читается",
                     "Б3 смена после экономного — opus", "Б4 повтор — 0 изменений", "Б5 неизвестный режим — код 2",
                     "Б6 --показать называет расхождения", "Б7 слепок уходящего обычного (пустой HARNESS_MODE) записан",
                     "Б8 обычный → экономный → обычный: файлы равны исходным",
                     "Б9 ручная правка в экономном переживает экономный → хакатон → экономный",
                     "Б10 хакатон без слепка — значения образца пакета", "Б11 журнал смены режима",
                     B12, B13):
            check(name, False, f"нет {MODE_PY.relative_to(ROOT)}")
        return
    s = Stand()
    try:
        before = s.files()
        comments = {n: comment_lines(p) for n, p in
                    (("harness.conf", s.conf), ("models.yaml", s.cfg / "models.yaml"),
                     ("pipeline.yaml", s.cfg / "pipeline.yaml"))}
        run = s.mode(LIGHT)
        entry = light_expected(s)
        bad = mismatches(s, entry)
        check("Б1 экономный пишет ключи режима и HARNESS_MODE",
              run.returncode == 0 and bool(entry) and not bad
              and conf_values(s.conf).get("HARNESS_MODE") == LIGHT,
              f"rc={run.returncode} {run.stderr.strip()[:200]}; {bad[:5]}; "
              f"HARNESS_MODE={conf_values(s.conf).get('HARNESS_MODE')!r}")
        loads = True
        try:
            load_yaml(s.cfg / "models.yaml"), load_yaml(s.cfg / "pipeline.yaml")
        except yaml.YAMLError:
            loads = False
        after = {n: comment_lines(p) for n, p in
                 (("harness.conf", s.conf), ("models.yaml", s.cfg / "models.yaml"),
                  ("pipeline.yaml", s.cfg / "pipeline.yaml"))}
        check("Б2 комментарии целы, yaml читается", loads and after == comments,
              f"комментариев было {comments}, стало {after}")
        shift = dotted(load_yaml(s.cfg / "models.yaml"), "модели.смена")
        check("Б3 смена после экономного — opus", shift == "opus", f"модели.смена={shift!r}")
        once = s.files()
        again = s.mode(LIGHT)
        check("Б4 повтор — 0 изменений", again.returncode == 0 and s.files() == once,
              f"rc={again.returncode}; изменились: {[n for n in once if once[n] != s.files()[n]]}")
        wrong = s.mode("нет-такого")
        check("Б5 неизвестный режим — код 2", wrong.returncode == 2, f"rc={wrong.returncode}")
        s.set_conf("CTX_ROTATE_PCT", "77")
        show = s.mode(LIGHT, "--показать")
        check("Б6 --показать называет расхождения",
              show.returncode == 0 and "CTX_ROTATE_PCT" in show.stdout and conf_values(s.conf).get("CTX_ROTATE_PCT") == "77",
              f"rc={show.returncode}, вывод: {show.stdout.strip()[:200]!r}")
        s.mode(LIGHT)
        snap = s.root / "panel" / "modes" / f"{USUAL}.json"
        try:
            snap_data = json.loads(snap.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            snap_data = None
        check("Б7 слепок уходящего обычного (пустой HARNESS_MODE) записан",
              isinstance(snap_data, dict) and "CTX_ROTATE_PCT" in json.dumps(snap_data, ensure_ascii=False)
              and "модели.смена" in json.dumps(snap_data, ensure_ascii=False),
              f"{snap}: {str(snap_data)[:160]!r}")
        back = s.mode(USUAL)
        now = s.files()
        diff = [n for n in before if n != "harness.conf" and before[n] != now[n]]
        conf_before = {k: v for k, v in conf_values_text(before["harness.conf"]).items() if k != "HARNESS_MODE"}
        conf_now = {k: v for k, v in conf_values(s.conf).items() if k != "HARNESS_MODE"}
        conf_diff = sorted(k for k in set(conf_before) | set(conf_now) if conf_before.get(k) != conf_now.get(k))
        check("Б8 обычный → экономный → обычный: файлы равны исходным",
              back.returncode == 0 and not diff and not conf_diff,
              f"rc={back.returncode}; разные файлы {diff}; ключи harness.conf {conf_diff[:6]}")
        s.mode(LIGHT)
        s.set_conf("CTX_ROTATE_PCT", "55")
        s.mode(HACKATHON)
        s.mode(LIGHT)
        check("Б9 ручная правка в экономном переживает экономный → хакатон → экономный",
              conf_values(s.conf).get("CTX_ROTATE_PCT") == "55",
              f"CTX_ROTATE_PCT={conf_values(s.conf).get('CTX_ROTATE_PCT')!r}")
        log = s.root / "log" / "mode-changes.jsonl"
        rows = log.read_text(encoding="utf-8").splitlines() if log.is_file() else []
        check("Б11 журнал смены режима", len(rows) >= 4 and all(_row_ok(r) for r in rows),
              f"{log}: строк {len(rows)}")
    finally:
        s.cleanup()
    s = Stand()
    try:
        s.mode(LIGHT)
        shutil.rmtree(s.root / "panel" / "modes", ignore_errors=True)
        shutil.rmtree(s.root / "state" / "modes", ignore_errors=True)
        s.set_conf("HARNESS_MODE", LIGHT)
        back = s.mode(HACKATHON)
        pkg_models = (s.pkg_cfg / "models.yaml").read_bytes()
        pkg_pipe = (s.pkg_cfg / "pipeline.yaml").read_bytes()
        conf_now = conf_values(s.conf)
        pkg_conf = conf_values(s.pkg_cfg / "harness.conf")
        keys = list((light_expected(s).get("harness.conf") or {}).keys())
        wrong = [k for k in keys if conf_now.get(k) != pkg_conf.get(k)]
        check("Б10 хакатон без слепка — значения образца пакета",
              back.returncode == 0 and (s.cfg / "models.yaml").read_bytes() == pkg_models
              and (s.cfg / "pipeline.yaml").read_bytes() == pkg_pipe and bool(keys) and not wrong,
              f"rc={back.returncode}; ключи не по образцу: {wrong[:6]}")
    finally:
        s.cleanup()
    group_b_state_and_dispatcher()


B12 = "Б12 STATE_DIR без права записи — смена проходит, слепок в PANEL_STATE_DIR/modes"
B13 = "Б13 смена ключа разбора называет перезапуск диспетчера, повтор — нет"
DISPATCHER_LINE = "MAP_FROM_MESSAGE_ENABLED подхватит диспетчер после перезапуска"


def group_b_state_and_dispatcher():
    # STATE_DIR на установке принадлежит root: слепок обязан лечь в каталог состояния панели.
    s = Stand()
    state = s.root / "state"
    try:
        state.chmod(0o555)
        run = s.mode(LIGHT)
        snap = s.root / "panel" / "modes" / f"{USUAL}.json"
        check(B12, run.returncode == 0 and snap.is_file() and not (state / "modes").exists(),
              f"rc={run.returncode} {run.stderr.strip()[-200:]!r}; слепок {snap} есть={snap.is_file()}")
    finally:
        state.chmod(0o755)
        s.cleanup()
    s = Stand()
    try:
        first = s.mode(LIGHT)
        again = s.mode(LIGHT)
        check(B13, first.returncode == 0 and DISPATCHER_LINE in first.stdout
              and DISPATCHER_LINE not in again.stdout,
              f"rc={first.returncode}; первый вывод {first.stdout.strip()[-200:]!r}; "
              f"повтор {again.stdout.strip()[-120:]!r}")
    finally:
        s.cleanup()


def conf_values_text(raw: bytes) -> dict:
    sys.path.insert(0, str(ROOT / "scripts" / "lib"))
    import config
    return config.из_текста(raw.decode("utf-8"))


def _row_ok(row: str) -> bool:
    try:
        rec = json.loads(row)
    except ValueError:
        return False
    # писатель идёт через events.emit (ворота G1): поля смены — в конверте data
    data = rec.get("data") if isinstance(rec, dict) else None
    return isinstance(data, dict) and {"время", "откуда", "куда"} <= set(data)


# --- В: run-background.sh гасит по режиму ----------------------------------------------
def allowed(stand: Stand, pid: str) -> int:
    return subprocess.run(["bash", str(RUN_BG), "--разрешён", pid], env=stand.env(),
                          capture_output=True, text=True, timeout=60).returncode


def group_c():
    print("В) run-background.sh: список режима")
    data, why = modes_data()
    must = sorted(set((data or {}).get("обязательные_задания") or []))
    s = Stand()
    try:
        # Здесь судится режим. Свой ключ задания (`если_задан`) гасит его и без режима, а в образце
        # эти ключи пусты: стенд задаёт их все, иначе погашенное ключом читалось бы как погашенное режимом.
        for job in load_yaml(CONFIG / "process-library.yaml")["процессы"].values():
            if "если_задан" in job:
                s.set_conf(job["если_задан"], str(job.get("равно", "стенд")))
        s.set_conf("BACKGROUND_PROCESSES", "on")
        control = {pid: allowed(s, pid) for pid in ("check-builder", "nightly-gates", "backup")}
        check("В0 контроль стенда: без режима всё разрешено", set(control.values()) == {0}, f"{control}")
        s.set_conf("HARNESS_MODE", LIGHT)
        off = {pid: allowed(s, pid) for pid in sorted(LIGHT_OFF)}
        lit = [pid for pid, rc in off.items() if rc != 1]
        check("В1 экономный гасит фоновые с моделью (включая службу проверок nightly-gates)",
              not lit, f"не погашены (rc≠1): {lit}")
        on = {pid: allowed(s, pid) for pid in must}
        dark = [pid for pid, rc in on.items() if rc != 0]
        check("В2 экономный не гасит обязательные (список разбором modes.yaml)",
              bool(must) and not dark, why or (f"погашены: {dark}" if dark else "список пуст"))
        run = subprocess.run(["bash", str(RUN_BG), "check-builder", "--", "true"], env=s.env(),
                             capture_output=True, text=True, timeout=60)
        runs = s.root / "log" / "process-runs.jsonl"
        text = runs.read_text(encoding="utf-8") if runs.is_file() else ""
        check("В3 погашенный режимом запуск — process.skip с причиной режима",
              run.returncode == 0 and "process.skip" in text and LIGHT in text,
              f"rc={run.returncode}; журнал: {text.strip()[-200:]!r}")
        s.set_conf("HARNESS_MODE", HACKATHON)
        full = {pid: allowed(s, pid) for pid in ("check-builder", "nightly-gates", "nightly-mutations",
                                                  "release-train", "self-prompt-live")}
        check("В4 хакатон: ночные прогоны и мутации погашены, прочее (поезд, строитель) идёт",
              full == {"check-builder": 0, "nightly-gates": 1, "nightly-mutations": 1, "release-train": 0,
                       "self-prompt-live": 0}, f"{full}")
        s.set_conf("HARNESS_MODE", LIGHT)
        s.set_conf("BACKGROUND_PROCESSES", "off")
        check("В5 BACKGROUND_PROCESSES=off по-прежнему гасит не-исключения, исключения живут",
              allowed(s, "memory-commit") == 1 and allowed(s, "backup") == 0,
              f"memory-commit rc={allowed(s, 'memory-commit')}, backup rc={allowed(s, 'backup')}")
    finally:
        s.cleanup()


# --- Г: install-new.py не трогает ключи режима ----------------------------------------
INSTALL_SNIPPET = r"""
import importlib.util, json, sys
from pathlib import Path
spec = importlib.util.spec_from_file_location("install_new", sys.argv[1])
mod = importlib.util.module_from_spec(spec); spec.loader.exec_module(mod)
kind = sys.argv[2]
if kind == "live":
    edits = [e for e in mod.прочитать_живые_правки() if e.get("id") in sys.argv[5].split(",")]
    applied, refused = mod.применить_живые_правки(edits, Path(sys.argv[3]), Path(sys.argv[4]))
    print(json.dumps({"applied": applied, "refused": refused}, ensure_ascii=False))
else:
    conf, old, new = (Path(p).read_text(encoding="utf-8") for p in sys.argv[3:6])
    text, names = mod.обновить_значения(conf, old, new)
    print(json.dumps({"names": names, "text": text}, ensure_ascii=False))
"""


def install_new(stand: Stand, *args):
    return subprocess.run([sys.executable, "-c", INSTALL_SNIPPET, str(INSTALL_NEW), *args],
                          env=stand.env(), capture_output=True, text=True, timeout=120,
                          cwd=str(stand.root))


def group_d():
    print("Г) install-new.py уважает режим")
    data, why = modes_data()
    light = ((data or {}).get("режимы") or {}).get(LIGHT) or {}
    for mode, expect_applied in ((LIGHT, False), (HACKATHON, True)):
        s = Stand()
        try:
            s.set_conf("HARNESS_MODE", mode)
            models = s.cfg / "models.yaml"
            models.write_text("\n".join(l for l in models.read_text(encoding="utf-8").splitlines()
                                        if not l.strip().startswith("безопасность:")) + "\n", encoding="utf-8")
            journal = s.root / "log" / "install-new-доставлено.json"
            run = install_new(s, "live", str(s.root), str(journal), "модель-безопасность")
            inserted = dotted(load_yaml(models), "модели.безопасность")
            done = json.loads(journal.read_text(encoding="utf-8")) if journal.is_file() else {}
            if expect_applied:
                check("Г1 хакатон (ключей моделей нет): модель-безопасность вписывается и ложится в журнал",
                      inserted == "opus" and "модель-безопасность" in done,
                      f"rc={run.returncode} {run.stderr.strip()[-160:]}; безопасность={inserted!r}; журнал={list(done)}")
            else:
                check("Г2 экономный: правка ключа режима пропущена и НЕ ложится в журнал доставленных",
                      data is not None and "модели.безопасность" in (light.get("models.yaml") or {})
                      and inserted is None and "модель-безопасность" not in done
                      and "пропущено режимом" in (run.stdout + run.stderr),
                      why or f"rc={run.returncode}; безопасность={inserted!r}; журнал={list(done)}; "
                      f"вывод={(run.stdout + run.stderr).strip()[-160:]!r}")
        finally:
            s.cleanup()
    s = Stand()
    try:
        s.set_conf("HARNESS_MODE", LIGHT)
        s.set_conf("SECURITY_STEP_LIVE", "1")
        stub = s.root / "scripts" / "write-step.py"
        stub.parent.mkdir()
        trace = s.root / "write-step.trace"
        stub.write_text(f"import sys\nopen({str(trace)!r}, 'a').write(' '.join(sys.argv[1:]) + '\\n')\n",
                        encoding="utf-8")
        journal = s.root / "log" / "install-new-доставлено.json"
        run = install_new(s, "live", str(s.root), str(journal), "шаг-безопасность-2026-10")
        called = trace.read_text(encoding="utf-8") if trace.is_file() else ""
        done = json.loads(journal.read_text(encoding="utf-8")) if journal.is_file() else {}
        check("Г3 экономный: шаг-безопасность (write-step … включить) не зовётся и не ложится в журнал",
              "мелкая" not in called and "шаг-безопасность-2026-10" not in done,
              f"rc={run.returncode}; write-step звали: {called.strip()!r}; журнал={list(done)}")
    finally:
        s.cleanup()
    s = Stand()
    try:
        key = next(iter(light.get("harness.conf") or {}), "")
        value = str((light.get("harness.conf") or {}).get(key, ""))
        old = s.root / "old.conf"
        new = s.root / "new.conf"
        old.write_text(f'{key}="{value}"\n', encoding="utf-8")
        new.write_text(f'{key}="другое-умолчание"\n', encoding="utf-8")
        conf = s.root / "live.conf"
        conf.write_text(f'HARNESS_MODE="{LIGHT}"\n{key}="{value}"\n', encoding="utf-8")
        s.set_conf("HARNESS_MODE", LIGHT)
        run = install_new(s, "values", str(conf), str(old), str(new))
        try:
            out = json.loads(run.stdout)
        except ValueError:
            out = {"names": ["?"], "text": ""}
        check("Г4 экономный: обновить_значения не уводит ключ режима за новым образцом",
              bool(key) and key not in out["names"] and f'{key}="{value}"' in out["text"],
              why or f"ключ {key!r}: names={out['names']}; rc={run.returncode} {run.stderr.strip()[-120:]}")
    finally:
        s.cleanup()


# --- Д: выключатель разбора сообщений моделью -----------------------------------------
def dispatcher_function() -> str:
    lines = demon_parts.inline(ROOT, "scripts/tg-dispatcher.sh").splitlines()
    start = next(i for i, l in enumerate(lines) if l.startswith("razobrat_v_kartu()"))
    end = next(i for i in range(start, len(lines)) if lines[i] == "}")
    return "\n".join(lines[start:end + 1])


def map_called(stand: Stand, value) -> bool:
    here = stand.root / "bin"
    here.mkdir(exist_ok=True)
    trace = stand.root / "map.trace"
    trace.unlink(missing_ok=True)
    (here / "map-from-message.py").write_text(
        f"open({str(trace)!r}, 'a').write('позван\\n')\n", encoding="utf-8")
    (stand.root / "dev-map.yaml").write_text("задачи: []\n", encoding="utf-8")
    if value is None:
        lines = [l for l in stand.conf.read_text(encoding="utf-8").splitlines()
                 if not l.startswith("MAP_FROM_MESSAGE_ENABLED=")]
        stand.conf.write_text("\n".join(lines) + "\n", encoding="utf-8")
    else:
        stand.set_conf("MAP_FROM_MESSAGE_ENABLED", value)
    script = (f'set -u\nsource "{ROOT}/scripts/lib/config.sh"\nkonf_zagruzit\n'
              f'HERE="{here}"; PROJECT_DIR="{stand.root}"; INBOX="{stand.root}/inbox"; '
              f'LOG_DIR="{stand.root}/log"\nsay() {{ :; }}\n{dispatcher_function()}\n'
              'razobrat_v_kartu 1700000000.1\nwait\n')
    subprocess.run(["bash", "-c", script], env=stand.env(), capture_output=True, text=True, timeout=60)
    for _ in range(30):
        if trace.is_file():
            return True
        time.sleep(0.1)
    return False


def group_e():
    print("Д) MAP_FROM_MESSAGE_ENABLED в диспетчере")
    s = Stand()
    try:
        check("Д0 контроль: без ключа разбор зовётся", map_called(s, None))
        check("Д1 MAP_FROM_MESSAGE_ENABLED=1 — зовётся", map_called(s, "1"))
        check("Д2 MAP_FROM_MESSAGE_ENABLED=0 — не зовётся", not map_called(s, "0"),
              "map-from-message.py позван при выключенном ключе")
        sample = conf_values(CONFIG / "harness.conf")
        check("Д3 ключ в образце harness.conf = \"1\"", sample.get("MAP_FROM_MESSAGE_ENABLED") == "1",
              f"образец: {sample.get('MAP_FROM_MESSAGE_ENABLED')!r}")
        keys = load_yaml(CONFIG / "system-jobs.yaml").get("ключи") or {}
        check("Д4 ключ в system-jobs.yaml ключи: (доносит install-new)",
              "MAP_FROM_MESSAGE_ENABLED" in keys, "нет записи")
    finally:
        s.cleanup()


# --- ядро режимов (план 2026-12-01-harness-modes-standard, Task 1): Ж … Р ---------------
LIB = ROOT / "scripts" / "lib"
LIBRARY_JSON = CONFIG / "process-library.json"
# Метка «роли» механизма на стенде: по ней видно, что «зачем» строки взято из механизма.
ROLE_MARK = "роль-механизма-стенда"
ROLE_JOB = "check-builder"
SWITCH_FILES = ("harness.conf", "models.yaml", "pipeline.yaml")

# harness_modes дерева зовётся отдельным процессом в окружении стенда: picture() и gated()
# читают HARNESS_CONF и двери из окружения, а окружение пробы трогать нельзя.
CORE_SNIPPET = r"""
import json, sys
sys.path.insert(0, sys.argv[1])
import harness_modes as h
kind = sys.argv[2]
if kind == "picture":
    print(json.dumps(h.picture(*sys.argv[3:4]), ensure_ascii=False))
else:
    mode = sys.argv[3]
    data = h.load()
    print(json.dumps({i: [h.gated(i), h.allowed(i, mode, data)] for i in sys.argv[4:]},
                     ensure_ascii=False))
"""


def background_ids(path: Path = LIBRARY_JSON) -> list:
    """Вселенная «разрешено ли» — фоновые записи process-library.json (спека §3)."""
    records = json.loads(path.read_text(encoding="utf-8")).get("процессы") or []
    return [r["id"] for r in records if isinstance(r, dict) and r.get("класс") == "фоновый"]


def mode_entries(path: Path = MODES) -> dict:
    return (load_yaml(path).get("режимы") or {}) if path.is_file() else {}


class CoreStand(Stand):
    """Стенд ядра: свои копии process-library.json и mechanisms.yaml за дверями, подменный
    tg_send.sh корня (каждый вызов — строка base64 в файле): живой канал не задевается."""

    def __init__(self):
        super().__init__()
        shutil.copy(LIBRARY_JSON, self.cfg / "process-library.json")
        shutil.copy(CONFIG / "mechanisms.yaml", self.cfg / "mechanisms.yaml")
        self.sent = self.root / "tg-sent.b64"
        stub = self.root / "scripts" / "tg_send.sh"
        stub.parent.mkdir(exist_ok=True)
        stub.write_text(f'#!/usr/bin/env bash\nprintf "%s" "$*" | base64 -w0 >> "{self.sent}"\n'
                        f'echo >> "{self.sent}"\n', encoding="utf-8")
        stub.chmod(0o755)
        self.set_conf("BACKGROUND_PROCESSES", "on")
        self.drop_conf("HARNESS_MODE")
        self.drop_conf("MODE_EXTRA_JOBS")

    def env(self, **extra) -> dict:
        # Слой установки из образца указывает на живой /etc — на стенде его нет.
        env = super().env(**extra)
        env.setdefault("HARNESS_PROCESS_LIBRARY_JSON", str(self.cfg / "process-library.json"))
        env.setdefault("HARNESS_PROCESS_LIBRARY_LOCAL", str(self.root / "no-local-layer.json"))
        env.setdefault("HARNESS_USTROJSTVO", str(self.cfg / "mechanisms.yaml"))
        return env

    def drop_conf(self, key: str) -> None:
        lines = [l for l in self.conf.read_text(encoding="utf-8").splitlines()
                 if not l.startswith(f"{key}=")]
        self.conf.write_text("\n".join(lines) + "\n", encoding="utf-8")

    def conf_key(self, key: str):
        return conf_values(self.conf).get(key)

    def drop_snapshots(self) -> None:
        for sub in ("panel", "state"):
            shutil.rmtree(self.root / sub / "modes", ignore_errors=True)

    def messages(self) -> list:
        if not self.sent.is_file():
            return []
        return [base64.b64decode(line).decode("utf-8")
                for line in self.sent.read_text(encoding="utf-8").splitlines() if line.strip()]

    def core(self, *args):
        """(значение, причина): вызов harness_modes дерева в окружении стенда."""
        run = subprocess.run([sys.executable, "-c", CORE_SNIPPET, str(LIB), *args], env=self.env(),
                             capture_output=True, text=True, timeout=120, cwd=str(self.root))
        if run.returncode != 0:
            tail = [l for l in run.stderr.strip().splitlines() if l.strip()]
            return None, (tail[-1] if tail else f"rc={run.returncode}")
        try:
            return json.loads(run.stdout), ""
        except ValueError:
            return None, f"не JSON: {run.stdout.strip()[:160]!r}"

    def picture(self, mode: str = ""):
        return self.core("picture", *([mode] if mode else []))


def off_ids(pic) -> set:
    return {row.get("id") for row in (pic or {}).get("выключено") or []}


# --- Ж: одно «разрешено ли» ---------------------------------------------------------------
def group_zh():
    print("Ж) одно «разрешено ли»: gated ⇔ allowed, обёртка — тот же ответ")
    ids = background_ids()
    check("Ж0 вселенная — фоновые process-library.json (разбором, не пуста)", bool(ids),
          "фоновых записей нет")
    s = CoreStand()
    try:
        for mode in (LIGHT, USUAL, HACKATHON):
            s.set_conf("HARNESS_MODE", mode)
            answers, why = s.core("decide", mode, *ids)
            split = sorted(i for i, (gate, ok) in (answers or {}).items() if (gate == "") != bool(ok))
            check(f"Ж1 {mode}: gated(id) пусто ⇔ allowed(id) для каждого фонового",
                  bool(ids) and answers is not None and not split and set(answers) == set(ids),
                  why or f"расходятся: {split[:8]}")
            wrapper = {pid: allowed(s, pid) for pid in ("check-builder", "nightly-gates", "backup")}
            differ = sorted(pid for pid, rc in wrapper.items()
                            if answers is None or (rc == 0) != bool((answers.get(pid) or [None, None])[1]))
            check(f"Ж2 {mode}: run-background.sh --разрешён = allowed (check-builder, nightly-gates, backup)",
                  answers is not None and not differ, why or f"расходятся: {differ}; обёртка {wrapper}")
        pic, why = s.picture(HACKATHON)
        denied = set((mode_entries().get(HACKATHON) or {}).get("кроме_заданий") or []) & set(ids)
        check("Ж3 хакатон: picture()['выключено'] — ровно его «кроме_заданий» (ночные прогоны среди них)",
              pic is not None and {"nightly-gates", "nightly-mutations"} <= denied and off_ids(pic) == denied,
              why or f"выключено: {sorted(off_ids(pic))[:12]}; кроме_заданий: {sorted(denied)}")
    finally:
        s.cleanup()


# --- З: цель смены без слепка — образец по всем ключам, поверх запись -------------------
def all_mode_keys(entries: dict) -> list:
    seen = []
    for entry in entries.values():
        for name in SWITCH_FILES:
            for key in (entry or {}).get(name) or {}:
                if (name, key) not in seen:
                    seen.append((name, key))
    return seen


def file_value(name: str, key: str, conf: Path, cfg: Path):
    if name == "harness.conf":
        return conf_values(conf).get(key)
    return dotted(load_yaml(cfg / name), key)


def target_mismatches(s: CoreStand, mode: str) -> tuple:
    """(расхождения, ключи без цели): каждый ключ любого режима — запись режима, вне её — образец."""
    entries = mode_entries(s.cfg / "modes.yaml")
    entry = entries.get(mode) or {}
    bad, orphan = [], []
    for name, key in all_mode_keys(entries):
        own = entry.get(name) or {}
        want = own[key] if key in own else file_value(name, key, s.pkg_cfg / "harness.conf", s.pkg_cfg)
        if want is None:
            orphan.append(f"{name}:{key}")
            continue
        if name == "harness.conf":
            want = str(want)
        live = file_value(name, key, s.conf, s.cfg)
        if live != want:
            bad.append(f"{name} {key}={live!r}≠{want!r}")
    return bad, orphan


def group_z():
    print("З) цель смены: вход без слепка — образец по ВСЕМ ключам, поверх — запись режима")
    s = CoreStand()
    try:
        s.mode(LIGHT)
        (s.root / "panel" / "modes" / f"{USUAL}.json").unlink(missing_ok=True)
        run = s.mode(USUAL)
        bad, orphan = target_mismatches(s, USUAL)
        check("З1 экономный → обычный без слепка: ключи записи — как в записи, прочие — образец пакета",
              run.returncode == 0 and not bad, f"rc={run.returncode} {run.stderr.strip()[-160:]}; {bad[:6]}")
        check("З2 нет ключей без цели (ни в записи, ни в образце)", run.returncode == 0 and not orphan,
              f"rc={run.returncode}; без цели: {orphan[:8]}")
        sample = conf_values(s.pkg_cfg / "harness.conf")
        named = {k: (s.conf_key(k), sample.get(k)) for k in ("MODEL_CALLS_PER_DAY", "MAX_COMPACTS")}
        top = (dotted(load_yaml(s.cfg / "models.yaml"), "умолчание"),
               dotted(load_yaml(s.pkg_cfg / "models.yaml"), "умолчание"))
        check("З3 MODEL_CALLS_PER_DAY, MAX_COMPACTS и «умолчание» models.yaml — значения образца",
              run.returncode == 0 and all(live == want for live, want in named.values()) and top[0] == top[1],
              f"rc={run.returncode}; (живое, образец): {named}, умолчание {top}")
    finally:
        s.cleanup()


# --- И: печать без довода ------------------------------------------------------------------
def names_word(line: str, word: str) -> bool:
    return re.search(rf"(?<![\w-]){re.escape(word)}(?![\w-])", line) is not None


def group_i():
    print("И) harness-mode.py без довода: режим и строка на каждое выключенное")
    s = CoreStand()
    try:
        s.mode(LIGHT)
        before = s.conf.read_bytes()
        run = s.mode()
        pic, why = s.picture(LIGHT)
        off = sorted(off_ids(pic))
        lines = run.stdout.splitlines()
        rows = [l for l in lines[1:] if any(names_word(l, pid) for pid in off)]
        unnamed = [pid for pid in off if not any(names_word(l, pid) for l in lines[1:])]
        check("И1 первая строка «режим: экономный», код 0",
              run.returncode == 0 and lines[:1] == [f"режим: {LIGHT}"],
              f"rc={run.returncode}; {(run.stdout + run.stderr).strip()[-200:]!r}")
        check("И2 строк выключенного = len(picture()['выключено']), каждое id названо",
              pic is not None and bool(off) and len(rows) == len(off) and not unnamed,
              why or f"строк {len(rows)} из {len(off)}; не названы: {unnamed[:6]}")
        check("И3 печать ничего не пишет", s.conf.read_bytes() == before, "harness.conf изменён")
    finally:
        s.cleanup()


# --- К: подключить одно задание (§2ж) ----------------------------------------------------
def group_k():
    print("К) --подключить / MODE_EXTRA_JOBS: по одному, слепком, не переезжает")
    s = CoreStand()
    try:
        s.mode(LIGHT)
        before = allowed(s, "check-builder")
        run = s.mode("--подключить", "check-builder")
        after = allowed(s, "check-builder")
        check("К1 экономный: --подключить check-builder — разрешён (до — погашен)",
              before == 1 and run.returncode == 0 and after == 0,
              f"до rc={before}, после rc={after}; подключить rc={run.returncode} {run.stderr.strip()[-160:]}")
        s.mode(HACKATHON)
        s.mode(LIGHT)
        again = allowed(s, "check-builder")
        check("К2 экономный → хакатон → экономный: check-builder по-прежнему подключён", after == 0 and again == 0,
              f"rc={again}, MODE_EXTRA_JOBS={s.conf_key('MODE_EXTRA_JOBS')!r}")
        (s.root / "panel" / "modes" / f"{USUAL}.json").unlink(missing_ok=True)
        to_middle = s.mode(USUAL)
        check("К3 экономный → обычный без слепка: MODE_EXTRA_JOBS пуст",
              after == 0 and to_middle.returncode == 0 and s.conf_key("MODE_EXTRA_JOBS") == "",
              f"rc={to_middle.returncode} {to_middle.stderr.strip()[-120:]}; "
              f"MODE_EXTRA_JOBS={s.conf_key('MODE_EXTRA_JOBS')!r}")
        wrong = s.mode("--подключить", "нет-такого")
        check("К4 --подключить нет-такого — код 2", wrong.returncode == 2 and run.returncode == 0,
              f"rc={wrong.returncode}; известный id rc={run.returncode}")
    finally:
        s.cleanup()
    group_k_old_snapshot()


def group_k_old_snapshot():
    # Слепок, снятый до ключа подключённого: подключённое экономного не должно переехать с ним.
    s = CoreStand()
    try:
        s.mode(LIGHT)
        joined = s.mode("--подключить", "check-builder")
        entry = mode_entries(s.cfg / "modes.yaml").get(USUAL) or {}
        old = {name: {k: v for k, v in (entry.get(name) or {}).items() if k != "MODE_EXTRA_JOBS"}
               for name in SWITCH_FILES}
        snap = s.root / "panel" / "modes" / f"{USUAL}.json"
        snap.parent.mkdir(parents=True, exist_ok=True)
        snap.write_text(json.dumps(old, ensure_ascii=False), encoding="utf-8")
        run = s.mode(USUAL)
        check("К5 слепок старого вида без MODE_EXTRA_JOBS: подключённое не переезжает, ключ = \"\"",
              joined.returncode == 0 and run.returncode == 0 and s.conf_key("MODE_EXTRA_JOBS") == "",
              f"подключить rc={joined.returncode}; смена rc={run.returncode} {run.stderr.strip()[-120:]}; "
              f"MODE_EXTRA_JOBS={s.conf_key('MODE_EXTRA_JOBS')!r}")
    finally:
        s.cleanup()


# --- Л: живая карта вне режима (C3) ---------------------------------------------------------
def group_l():
    print("Л) живая карта работает в каждом режиме")
    carriers = sorted(m for m, e in mode_entries().items()
                      if "LIVE_MAP_ENABLED" in ((e or {}).get("harness.conf") or {}))
    check("Л1 ни одна запись режима не несёт LIVE_MAP_ENABLED", MODES.is_file() and not carriers,
          f"несут: {carriers}")
    s = CoreStand()
    try:
        s.set_conf("LIVE_MAP_ENABLED", "1")
        seen = []
        for mode in (HACKATHON, LIGHT, HACKATHON):
            s.drop_snapshots()
            run = s.mode(mode)
            seen.append((mode, run.returncode, s.conf_key("LIVE_MAP_ENABLED")))
        check("Л2 хакатон → экономный → хакатон без слепков: LIVE_MAP_ENABLED = \"1\" на каждом шаге",
              all(rc == 0 and value == "1" for _, rc, value in seen), f"(режим, rc, значение): {seen}")
        rcs = {}
        for mode in (HACKATHON, LIGHT, USUAL):
            s.set_conf("HARNESS_MODE", mode)
            rcs[mode] = allowed(s, "live-map")
        check("Л3 --разрешён live-map → 0 в каждом режиме", set(rcs.values()) == {0}, f"{rcs}")
        group_l_old_snapshot(s)
    finally:
        s.cleanup()


def group_l_old_snapshot(s: CoreStand) -> None:
    # Слепки среза 1 несут LIVE_MAP_ENABLED="0": ключа нет в all_keys, значит слепок его не возвращает.
    s.set_conf("LIVE_MAP_ENABLED", "1")
    s.drop_conf("HARNESS_MODE")

    def old_snapshot(mode: str) -> None:
        path = s.root / "panel" / "modes" / f"{mode}.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"harness.conf": {"SPEED_MODE": "slow", "LIVE_MAP_ENABLED": "0"},
                                    "models.yaml": {}, "pipeline.yaml": {}}), encoding="utf-8")
    old_snapshot(LIGHT)
    to_light = s.mode(LIGHT)
    kept_light = s.conf_key("LIVE_MAP_ENABLED")
    old_snapshot(HACKATHON)
    show = s.mode(HACKATHON, "--показать")
    to_full = s.mode(HACKATHON)
    check("Л4 слепок старого вида с LIVE_MAP_ENABLED=\"0\": вход в экономный и хакатон оставляет \"1\", --показать — код 0",
          to_light.returncode == 0 and to_full.returncode == 0 and show.returncode == 0
          and kept_light == "1" and s.conf_key("LIVE_MAP_ENABLED") == "1",
          f"rc: экономный {to_light.returncode}, показать {show.returncode}, хакатон {to_full.returncode}; "
          f"значение после экономного {kept_light!r}, после хакатона {s.conf_key('LIVE_MAP_ENABLED')!r}; "
          f"{show.stderr.strip()[-120:]}")


# --- М: обычный и «зачем» ---------------------------------------------------------------
def map_object_ids() -> set:
    return {o.get("id") for o in load_yaml(CONFIG / "live-map.yaml").get("объекты") or []}


def group_m():
    print("М) обычный: данные; смена opus; карта_серым; «зачем» правилом панели")
    entries = mode_entries()
    middle = entries.get(USUAL) or {}
    # Обычный без белого списка (решение управляющего): перенос полный → обычный не гасит на
    # копиях фоновые, которые полный пускал (release-train, master-gates, merge-queue-duty…).
    check("М1 обычный есть, не черновик и без белого списка заданий",
          bool(middle) and middle.get("статус") != "черновик" and "задания" not in middle
          and not middle.get("кроме_заданий"), f"запись: {str(middle)[:120]!r}")
    sys.path.insert(0, str(LIB))
    import harness_modes
    library = [r.get("id") for r in json.loads(LIBRARY_JSON.read_text(encoding="utf-8"))["процессы"]
               if r.get("класс") == "фоновый"]
    shut = sorted(j for j in library if j and not harness_modes.allowed(j, USUAL, load_yaml(MODES), set()))
    check("М2 обычный пускает каждое фоновое задание библиотеки",
          bool(library) and not shut, f"погашено: {shut[:8]}" if shut else "фоновых нет")
    sample = conf_values(CONFIG / "harness.conf")
    docs = {n: load_yaml(CONFIG / n) for n in ("models.yaml", "pipeline.yaml")}
    alien = [f"harness.conf:{k}" for k in middle.get("harness.conf") or {} if k not in sample]
    alien += [f"{n}:{k}" for n in docs for k in middle.get(n) or {} if dotted(docs[n], k) is None]
    check("М3 каждый ключ записи обычного есть в своём образце",
          bool(middle.get("harness.conf")) and not alien, f"нет в образце: {alien[:8]}")
    shifts = {m: ((e or {}).get("models.yaml") or {}).get("модели.смена")
              for m, e in entries.items() if m != HACKATHON}
    check("М4 модели.смена = opus в записи каждого режима с ключами (кроме хакатона)",
          bool(shifts) and set(shifts.values()) == {"opus"}, f"{shifts}")
    ids = map_object_ids()
    grey = {m: list((e or {}).get("карта_серым") or []) for m, e in entries.items()}
    stray = sorted({g for gs in grey.values() for g in gs} - ids)
    checks_grey = sorted(m for m, gs in grey.items() if "checks" in gs)
    light_has = "карта_серым" in (entries.get(LIGHT) or {})
    check("М5 карта_серым ⊆ объектов live-map.yaml, «checks» серым нет ни в одном режиме",
          bool(ids) and light_has and not stray and not checks_grey,
          f"чужие: {stray}; checks у {checks_grey}; у экономного поле есть: {light_has}")
    share = [m for m in (LIGHT, USUAL) if not (entries.get(m) or {}).get("доля_недели_pro")]
    check("М6 доля_недели_pro есть у экономного и обычного", not share, f"нет у: {share}")
    group_m_why()


def mark_role(text: str, paths: list) -> str:
    """Роль механизма первого из путей записи заменена меткой — текстом по якорю «- файл: <путь>»."""
    lines = text.splitlines(keepends=True)
    for path in paths:
        start = next((i for i, l in enumerate(lines) if l.rstrip() == f"- файл: {path}"), None)
        if start is None:
            continue
        for i in range(start + 1, len(lines)):
            if lines[i].startswith("- "):
                break
            if lines[i].startswith("  роль:"):
                end = i + 1
                # Продолжение многострочной роли — отступ 4 или пустая строка внутри кавычек.
                while end < len(lines) and (lines[end].startswith("    ") or not lines[end].strip()):
                    end += 1
                lines[i:end] = [f"  роль: {ROLE_MARK}\n"]
                return "".join(lines)
    return text


def group_m_why():
    # Стенд: у ROLE_JOB нет «зачем», а его механизм несёт помеченную «роль» — строка обязана взять её.
    s = CoreStand()
    try:
        path = s.cfg / "process-library.json"
        library = json.loads(path.read_text(encoding="utf-8"))
        record = next(r for r in library["процессы"] if r.get("id") == ROLE_JOB)
        record.pop("зачем", None)
        path.write_text(json.dumps(library, ensure_ascii=False), encoding="utf-8")
        mechanisms = s.cfg / "mechanisms.yaml"
        mechanisms.write_text(mark_role(mechanisms.read_text(encoding="utf-8"),
                                        [*(record.get("механизмы") or []), *(record.get("файлы") or [])]),
                              encoding="utf-8")
        roles = [m.get("роль") for m in load_yaml(mechanisms).get("механизмы") or [] if isinstance(m, dict)]
        landed = roles.count(ROLE_MARK) == 1
        pic, why = s.picture(LIGHT)
        rows = (pic or {}).get("выключено") or []
        empty = [r.get("id") for r in rows if not str(r.get("зачем") or "").strip()]
        mine = next((r for r in rows if r.get("id") == ROLE_JOB), {})
        check("М7 «зачем» каждой строки выключенного непусто; без поля — «роль» механизма",
              landed and bool(rows) and not empty and mine.get("зачем") == ROLE_MARK,
              why or f"пустые: {empty[:6]}; {ROLE_JOB}: {str(mine.get('зачем'))[:80]!r}; метка легла: {landed}")
    finally:
        s.cleanup()


# --- Н: единство разбора ------------------------------------------------------------------
def py_literals(path: Path, text: str) -> list:
    try:
        tokens = list(tokenize.generate_tokens(io.StringIO(text).readline))
    except (tokenize.TokenError, SyntaxError):
        return [f"{path.relative_to(ROOT)}: не разбирается"]
    kinds = {tokenize.STRING, getattr(tokenize, "FSTRING_USUAL", tokenize.STRING)}
    hits = []
    for tok in tokens:
        if tok.type not in kinds:
            continue
        body = re.sub(r"""^[rbufRBUF]*('''|\"\"\"|'|")""", "", tok.string)
        body = re.sub(r"""('''|\"\"\"|'|")$""", "", body)
        if body == "modes.yaml" or body.endswith("/modes.yaml"):
            hits.append(f"{path.relative_to(ROOT)}:{tok.start[0]}")
    return hits


def modes_literals(path: Path) -> list:
    """Места кода, где строка равна modes.yaml или кончается на /modes.yaml (не комментарий)."""
    text = path.read_text(encoding="utf-8", errors="replace")
    if path.suffix == ".py":
        return py_literals(path, text)
    hits = []
    for number, line in enumerate(text.splitlines(), 1):
        code = re.sub(r"(^|\s)#.*$", "", line)
        if re.search(r"(^|[\s\"'/=])modes\.yaml(?![\w.-])", code):
            hits.append(f"{path.relative_to(ROOT)}:{number}")
    return hits


def code_files() -> list:
    """.py и .sh под scripts/ и harness/, кроме проб (test_* в любом каталоге)."""
    found = []
    for top in ("scripts", "harness"):
        for dirpath, dirnames, filenames in os.walk(ROOT / top):
            dirnames[:] = [d for d in dirnames if d not in ("__pycache__", "node_modules")]
            found += [Path(dirpath) / f for f in filenames
                      if f.endswith((".py", ".sh")) and not f.startswith("test_")]
    return found


def drop_light_job(text: str, job: str) -> str:
    """Задание убрано из списка «задания» экономного — текстом, в пределах записи экономного."""
    lines = text.splitlines(keepends=True)
    start = next((i for i, l in enumerate(lines) if l.rstrip() == f"  {LIGHT}:"), None)
    if start is None:
        return text
    for i in range(start + 1, len(lines)):
        if re.match(r"^  \S", lines[i]):
            break
        if lines[i].startswith("    задания:") and "[" in lines[i]:
            item = re.escape(job)
            lines[i] = re.sub(rf"(?<=\[){item}, ?|, ?{item}(?=[,\]])|(?<=\[){item}(?=\])", "", lines[i], count=1)
            return "".join(lines)
        if lines[i].strip() == f"- {job}" and lines[i].startswith("      "):
            del lines[i]
            return "".join(lines)
    return text


def group_n():
    print("Н) единство: modes.yaml разбирает только harness_modes.py")
    files = code_files()
    owner = LIB / "harness_modes.py"
    strangers = [hit for f in files if f != owner for hit in modes_literals(f)]
    check("Н1 литерал modes.yaml — только в scripts/lib/harness_modes.py",
          len(files) > 50 and bool(modes_literals(owner)) and not strangers,
          f"ещё у: {strangers[:6]}; файлов кода {len(files)}")
    check("Н2 harness_modes.py не открывает process-library.json сам (только process_library.py)",
          "process-library.json" not in owner.read_text(encoding="utf-8"),
          "в harness_modes.py есть литерал process-library.json")
    job = "resource-report"
    s = CoreStand()
    try:
        s.set_conf("HARNESS_MODE", LIGHT)
        rc_before = allowed(s, job)
        pic_before, why_before = s.picture(LIGHT)
        path = s.cfg / "modes.yaml"
        count = len(mode_entries(path))
        path.write_text(drop_light_job(path.read_text(encoding="utf-8"), job), encoding="utf-8")
        mutated = mode_entries(path)
        landed = (len(mutated) == count and job not in ((mutated.get(LIGHT) or {}).get("задания") or [])
                  and job in ((mode_entries().get(LIGHT) or {}).get("задания") or []))
        rc_after = allowed(s, job)
        pic_after, why_after = s.picture(LIGHT)
        check("Н3 мутация копии modes.yaml (resource-report из экономного) меняет обёртку и picture() одинаково",
              landed and rc_before == 0 and rc_after == 1 and pic_before is not None and pic_after is not None
              and job not in off_ids(pic_before) and job in off_ids(pic_after),
              why_before or why_after or f"мутация легла: {landed}; обёртка {rc_before}→{rc_after}; "
              f"picture выключено {job in off_ids(pic_before)}→{job in off_ids(pic_after)}")
        answers, why = s.core("decide", LIGHT, job)
        check("Н4 после мутации gated и allowed оба гасят мутированное задание",
              landed and answers is not None and answers[job][0] != "" and answers[job][1] is False,
              why or f"{answers}; мутация легла: {landed}")
    finally:
        s.cleanup()
    group_n_library_door()


def group_n_library_door():
    # Записи нет в библиотеке проекта: увидеть её picture() может только через дверь стенда.
    s = CoreStand()
    try:
        path = s.cfg / "process-library.json"
        library = json.loads(path.read_text(encoding="utf-8"))
        library["процессы"].append({"id": "probe-only-job", "название": "запись стенда", "класс": "фоновый",
                                    "запуск": "крон", "зачем": "только на стенде", "файлы": []})
        path.write_text(json.dumps(library, ensure_ascii=False), encoding="utf-8")
        pic, why = s.picture(LIGHT)
        check("Н5 picture() берёт записи через process_library (дверь HARNESS_PROCESS_LIBRARY_JSON)",
              "probe-only-job" in off_ids(pic), why or "запись стенда не видна")
    finally:
        s.cleanup()


# --- О: весть о смене --------------------------------------------------------------------
def group_o():
    print("О) весть: одна на смену, ноль на повтор и --показать")
    s = CoreStand()
    try:
        s.set_conf("HARNESS_MODE", HACKATHON)
        run = s.mode(LIGHT)
        sent = s.messages()
        pic, why = s.picture(LIGHT)
        found = re.search(r"выключилось:\s*(\d+)", sent[0]) if len(sent) == 1 else None
        source, why_source = s.picture(HACKATHON)
        count = len(off_ids(pic) - off_ids(source))
        check("О1 хакатон → экономный: ровно одно сообщение «Режим: хакатон → экономный.»",
              run.returncode == 0 and len(sent) == 1 and sent[0].startswith(f"Режим: {HACKATHON} → {LIGHT}."),
              f"rc={run.returncode}; сообщений {len(sent)}: {[m[:80] for m in sent]}")
        check("О2 выключилось M = выключенное экономным минус выключенное хакатоном (картины)",
              pic is not None and source is not None and count > 0 and found is not None
              and int(found.group(1)) == count,
              why or why_source or f"в вести {found.group(1) if found else None}, в картине {count}")
        s.mode(LIGHT)
        s.mode(LIGHT, "--показать")
        check("О3 повтор экономного и --показать — ноль новых сообщений",
              len(sent) == 1 and len(s.messages()) == len(sent),
              f"после смены {len(sent)}, после повтора и показа {len(s.messages())}")
    finally:
        s.cleanup()


# --- П: команды установщика (F4) -------------------------------------------------------
def force_middle_draft(path: Path) -> bool:
    """Обычный на копии — черновик (вставка строки по якорю); True, если так и читается."""
    if (mode_entries(path).get(USUAL) or {}).get("статус") != "черновик":
        lines = path.read_text(encoding="utf-8").splitlines(keepends=True)
        at = next((i for i, l in enumerate(lines) if l.rstrip() == f"  {USUAL}:"), None)
        if at is not None:
            lines.insert(at + 1, "    статус: черновик\n")
            path.write_text("".join(lines), encoding="utf-8")
    return (mode_entries(path).get(USUAL) or {}).get("статус") == "черновик"


def group_p():
    print("П) harness_modes.py check-name / current — без дерева проекта")
    s = CoreStand()
    try:
        lib = s.root / "pkg" / "harness" / "scripts" / "lib"
        lib.mkdir(parents=True)
        for name in ("harness_modes.py", "config.py"):
            shutil.copy(LIB / name, lib / name)
        path = s.cfg / "modes.yaml"
        draft = force_middle_draft(path)

        def call(*args):
            return subprocess.run([sys.executable, "-I", str(lib / "harness_modes.py"), *args],
                                  env=s.env(HARNESS_MODES=str(path)), capture_output=True, text=True,
                                  timeout=60, cwd=str(s.root))
        runs = {name: call("check-name", name) for name in (LIGHT, "нет-такого", USUAL)}
        codes = {name: run.returncode for name, run in runs.items()}
        check("П1 check-name: экономный → 0, нет-такого → 2, обычный-черновик → 3",
              draft and codes == {LIGHT: 0, "нет-такого": 2, USUAL: 3},
              f"черновик на стенде: {draft}; коды {codes}; {runs[LIGHT].stderr.strip()[-120:]!r}")
        s.drop_conf("HARNESS_MODE")
        empty = call("current")
        s.set_conf("HARNESS_MODE", LIGHT)
        light = call("current")
        check("П2 current: без ключа — пустая строка, с HARNESS_MODE=\"экономный\" — «экономный»",
              empty.returncode == 0 and empty.stdout.strip() == "" and light.returncode == 0
              and light.stdout.strip() == LIGHT,
              f"без ключа rc={empty.returncode} {empty.stdout!r} {empty.stderr.strip()[-100:]!r}; "
              f"с ключом rc={light.returncode} {light.stdout!r}")
    finally:
        s.cleanup()


# --- Р: смена opus в каждом режиме (F1) ------------------------------------------------
def package_dir() -> Path:
    sys.path.insert(0, str(LIB))
    import config
    return Path(config.katalog_paketa())


def live_edit_values(path: Path) -> list:
    rows = (load_yaml(path).get("живые_правки") or []) if path.is_file() else []
    return [r.get("значение") for r in rows if isinstance(r, dict) and r.get("id") == "модель-смена"]


def shift_walk(s: CoreStand) -> list:
    """(шаг, rc, модели.смена) после каждого перехода и каждого входа без каталога слепков."""
    seen = []

    def step(name: str, mode: str, fresh: bool) -> None:
        if fresh:
            s.drop_snapshots()
        run = s.mode(mode)
        seen.append((name, run.returncode, dotted(load_yaml(s.cfg / "models.yaml"), "модели.смена")))
    s.mode(LIGHT)
    step("экономный → хакатон без слепка", HACKATHON, True)
    step("хакатон → обычный без слепка", USUAL, True)
    step("обычный → экономный", LIGHT, False)
    for mode in (HACKATHON, USUAL, LIGHT):
        step(f"вход в {mode} без слепков", mode, True)
    return seen


def stand_with_shift(pkg_models: Path, shift: str) -> tuple:
    """Стенд, чей образец models.yaml — копия образца пакета со сменой shift; (стенд, легло ли)."""
    s = CoreStand()
    sample = s.pkg_cfg / "models.yaml"
    text = re.sub(r"(?m)^(  смена:[ \t]*)\S+", r"\g<1>" + shift, pkg_models.read_text(encoding="utf-8"), count=1)
    sample.write_text(text, encoding="utf-8")
    return s, dotted(load_yaml(sample), "модели.смена") == shift


def group_r():
    print("Р) смена — opus в каждом режиме, включая хакатон без слепка")
    pkg = package_dir()
    pkg_models = pkg / "harness" / "config" / "models.yaml"
    sample = dotted(load_yaml(pkg_models), "модели.смена") if pkg_models.is_file() else None
    edits = {"проект": live_edit_values(CONFIG / "system-jobs.yaml"),
             "пакет": live_edit_values(pkg / "harness" / "config" / "system-jobs.yaml")}
    check("Р1 образец пакета models.yaml: модели.смена = opus", sample == "opus",
          f"{pkg_models}: смена={sample!r}")
    check("Р2 живая правка модель-смена = opus в проекте и пакете",
          all(v == ["opus"] for v in edits.values()), f"{edits}")
    if not pkg_models.is_file():
        check("Р3 переходы со сменой opus", False, f"нет образца {pkg_models}")
        return
    s, landed = stand_with_shift(pkg_models, "opus")
    try:
        seen = shift_walk(s)
        wrong = [x for x in seen if x[1] != 0 or x[2] != "opus"]
        check("Р3 образец стенда — копия пакета со сменой opus: после КАЖДОГО перехода модели.смена = opus",
              landed and bool(seen) and not wrong, f"образец лёг: {landed}; (шаг, rc, смена): {wrong[:4]}")
    finally:
        s.cleanup()
    s, landed = stand_with_shift(pkg_models, "sonnet")
    try:
        seen = shift_walk(s)
        check("Р4 контроль глаза: образец стенда «смена: sonnet» — после хакатона без слепка проба видит не-opus",
              landed and any(shift != "opus" for _, _, shift in seen), f"образец лёг: {landed}; {seen}")
    finally:
        s.cleanup()


# --- С: песочница службы панели -------------------------------------------------------------
# Служба панели живёт с ProtectHome=yes, и поднятый ею через sudo root видит пустой /home: пакет
# в /home/<агент>/starter для него отсутствует (FileNotFoundError, улика 05.12 19:42). Песочницы
# без root здесь не завести (systemd-run --user: нет шины; unshare -r: uid_map запрещён), поэтому
# стенд прячет каталог пакета переименованием: путь katalog_paketa() тот же, файлов за ним нет —
# ровно то, что видит процесс в песочнице. PANEL_STATE_DIR службе виден (ReadWritePaths).
INSTALL_MAIN_SNIPPET = r"""
import importlib.util, sys
spec = importlib.util.spec_from_file_location("install_new", sys.argv[1])
mod = importlib.util.module_from_spec(spec); spec.loader.exec_module(mod)
real_run = mod.subprocess.run
class Done:
    returncode = 0
    stdout = stderr = ""
mod.subprocess.run = lambda cmd, *a, **k: Done() if list(cmd[:1]) == ["crontab"] else real_run(cmd, *a, **k)
sys.exit(mod.main([]))
"""


def samples_file(s: CoreStand) -> Path:
    return s.root / "panel" / "образцы-режимов.json"


def hide_package(s: CoreStand) -> None:
    hidden = s.root / "pkg-за-песочницей"
    (s.root / "pkg").rename(hidden)
    s.pkg_cfg = hidden / "harness" / "config"


def save_samples(s: CoreStand):
    return subprocess.run([sys.executable, str(LIB / "harness_modes.py"), "save-samples"], env=s.env(),
                          capture_output=True, text=True, timeout=60, cwd=str(s.root))


def group_s():
    print("С) песочница службы панели: пакет в /home не виден")
    s = CoreStand()
    try:
        s.mode(LIGHT)
        saved = save_samples(s)
        hide_package(s)
        s.drop_snapshots()
        run = s.mode(USUAL)
        bad, orphan = target_mismatches(s, USUAL)
        check("С1 пакет скрыт, образцы сохранены — экономный → обычный без слепка: образцы пакета по всем ключам",
              saved.returncode == 0 and run.returncode == 0 and not bad and not orphan,
              f"save-samples rc={saved.returncode} {saved.stderr.strip()[-120:]}; смена rc={run.returncode} "
              f"{run.stderr.strip()[-200:]}; {bad[:4]} без цели {orphan[:4]}")
    finally:
        s.cleanup()
    s = CoreStand()
    try:
        s.mode(LIGHT)
        samples_file(s).unlink(missing_ok=True)
        hide_package(s)
        s.drop_snapshots()
        before = s.files()
        run = s.mode(USUAL)
        check("С2 пакет скрыт и образцов нет — отказ с путём к починке, файлы не тронуты",
              run.returncode != 0 and "save-samples" in run.stderr and "Traceback" not in run.stderr
              and s.files() == before,
              f"rc={run.returncode}; stderr={run.stderr.strip()[-200:]!r}; тронуты={s.files() != before}")
    finally:
        s.cleanup()
    s = CoreStand()
    try:
        # С живым crontab в PATH доустановка в самотесте отказывает до образцов режимов.
        stubs = machine_stubs.place(s.root / "машина")
        run = subprocess.run([sys.executable, "-c", INSTALL_MAIN_SNIPPET, str(INSTALL_NEW)],
                             env=s.env(PROJECT_DIR=str(s.root), PATH=f"{stubs}:{os.environ['PATH']}"),
                             capture_output=True, text=True, timeout=180, cwd=str(s.root))
        try:
            saved = json.loads(samples_file(s).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            saved = {}
        entries = mode_entries(s.cfg / "modes.yaml")
        wrong = [f"{name}:{key}" for name, key in all_mode_keys(entries)
                 if (saved.get(name) or {}).get(key, "нет") !=
                 file_value(name, key, s.pkg_cfg / "harness.conf", s.pkg_cfg)]
        check("С3 обновление (install-new.py) кладёт образцы ключей режимов в PANEL_STATE_DIR",
              bool(saved) and bool(entries) and not wrong,
              f"rc={run.returncode} {(run.stdout + run.stderr).strip()[-160:]!r}; расходятся: {wrong[:6]}")
    finally:
        s.cleanup()
    s = CoreStand()
    try:
        first = s.mode(LIGHT)
        lines = [l for l in s.conf.read_text(encoding="utf-8").splitlines() if l.startswith("HARNESS_MODE=")]
        shown = s.mode(LIGHT, "--показать")
        check("С4 конфиг без строки HARNESS_MODE: смена дописывает одну строку, затем расхождений 0",
              first.returncode == 0 and lines == [f'HARNESS_MODE="{LIGHT}"']
              and f"расхождений с режимом «{LIGHT}»: 0" in shown.stdout and "HARNESS_MODE:" not in shown.stdout,
              f"rc={first.returncode}; строки={lines}; показ={shown.stdout.strip()[-200:]!r}")
    finally:
        s.cleanup()


# --- Т: значения из каталога службы панели (бумага безопасности, находка S-3) --------------
def poisoned_switch(s: CoreStand, poison) -> tuple:
    """(rc, stderr, тронуты ли файлы, исполнилась ли подстановка при source конфига)."""
    before = s.files()
    run = s.mode(HACKATHON)
    subprocess.run(["bash", "-c", 'source "$1" >/dev/null 2>&1', "_", str(s.conf)],
                   env=s.env(), capture_output=True, timeout=60, cwd=str(s.root))
    return run.returncode, run.stderr, s.files() != before, poison.exists()


def group_t():
    print("Т) значение ключа из образцов/слепка: форма проверена до записи, подстановка не исполнится")
    for case, place in (("Т1 слепок modes/хакатон.json", "слепок"), ("Т2 образцы-режимов.json", "образцы")):
        s = CoreStand()
        try:
            s.mode(LIGHT)
            poison = s.root / "pwn"
            bad = {"harness.conf": {"CTX_ROTATE_PCT": f"$(touch {poison})"}}
            if place == "образцы":
                save_samples(s)
                saved = json.loads(samples_file(s).read_text(encoding="utf-8"))
                saved["harness.conf"].update(bad["harness.conf"])
                samples_file(s).write_text(json.dumps(saved, ensure_ascii=False), encoding="utf-8")
                hide_package(s)
                s.drop_snapshots()
            else:
                path = s.root / "panel" / "modes" / f"{HACKATHON}.json"
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(json.dumps(bad, ensure_ascii=False), encoding="utf-8")
            rc, err, touched, ran = poisoned_switch(s, poison)
            check(f"{case}: значение «$(touch …)» — отказ с именем ключа, файлы не тронуты, подстановки нет",
                  rc == 1 and "CTX_ROTATE_PCT" in err and "Traceback" not in err and not touched and not ran,
                  f"rc={rc}; тронуты={touched}; исполнилось={ran}; stderr={err.strip()[-200:]!r}")
        finally:
            s.cleanup()


def group_u():
    """Живую таблицу моделей обновление не переписывает: ключа, который знает режим, в ней может не быть."""
    print("У) таблица моделей копии старше режима: ключ дописан в раздел, а не отказ")
    s = CoreStand()
    try:
        path = s.cfg / "models.yaml"
        lines = path.read_text(encoding="utf-8").splitlines(keepends=True)
        old = [line for line in lines if not line.startswith("  разбор_обновлений:")]
        path.write_text("".join(old), encoding="utf-8")
        comments = comment_lines(path)
        run = s.mode(LIGHT)
        bad = mismatches(s, light_expected(s))
        check("У1 ключа режима нет в models.yaml копии — смена проходит, ключ в разделе «модели»",
              len(old) == len(lines) - 1 and run.returncode == 0 and not bad,
              f"убрано строк {len(lines) - len(old)}; rc={run.returncode} {run.stderr.strip()[-160:]}; {bad[:4]}")
        check("У2 прибавилась одна строка, комментарии целы",
              comment_lines(path) == comments
              and len(path.read_text(encoding="utf-8").splitlines()) == len(old) + 1,
              f"строк было {len(old)}, стало {len(path.read_text(encoding='utf-8').splitlines())}")
    finally:
        s.cleanup()


GROUPS = {"А": group_a, "Б": group_b, "В": group_c, "Г": group_d, "Д": group_e,
          "Ж": group_zh, "З": group_z, "И": group_i, "К": group_k, "Л": group_l, "М": group_m,
          "Н": group_n, "О": group_o, "П": group_p, "Р": group_r, "С": group_s,
          "Т": group_t, "У": group_u}


def main(argv) -> int:
    chosen = argv or list(GROUPS)
    unknown = [g for g in chosen if g not in GROUPS]
    if unknown:
        print(f"неизвестные группы: {unknown}; есть {list(GROUPS)}", file=sys.stderr)
        return 2
    for name in chosen:
        GROUPS[name]()
    failed = [n for n, ok in results if not ok]
    print(f"ИТОГ режимов: {len(results) - len(failed)} ок, {len(failed)} провал из {len(results)}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
