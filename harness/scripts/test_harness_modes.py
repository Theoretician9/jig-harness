#!/usr/bin/env python3
"""Проба режимов харнеса, срез 1 (спека задачи режимов §3, §7;
план docs/plans/2026-11-26-harness-modes.md, Task 1, 4, 5, 6).

Форма записи режима в harness/config/modes.yaml (её держит случай А):
    обязательные_задания: [id, …]
    режимы:
      полный: {смысл: …}
      лёгкий:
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

    python3 scripts/test_harness_modes.py [имя-группы …]   # А Б В Г Д
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
CONFIG = ROOT / "harness" / "config"
MODES = CONFIG / "modes.yaml"
MODE_PY = ROOT / "scripts" / "harness-mode.py"
RUN_BG = ROOT / "scripts" / "run-background.sh"
INSTALL_NEW = ROOT / "scripts" / "install-new.py"
DISPATCHER = ROOT / "scripts" / "tg-dispatcher.sh"

LIGHT = "лёгкий"
FULL = "полный"
MODELS = {"opus", "sonnet", "haiku", "fable"}
# Должно жить в любом режиме (спека §2 «во всех режимах», ревью Р-4).
MUST_LIVE = {"backup", "restore-probe", "memory-commit", "update-watch", "session-warden",
             "sentinel", "limit-watch", "check-login-expiry", "heavy-queue", "claude-mem-fix",
             "process-dispatcher"}
# Фоновые с моделью и службы проверок: в лёгком погашены (спека §2, ревью Р-3, Р-5).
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
    check("А1 modes.yaml читается, есть режимы полный и лёгкий и непустые обязательные_задания",
          data is not None and {FULL, LIGHT} <= set((data.get("режимы") or {}).keys())
          and bool(data.get("обязательные_задания")), why or "нет режима или обязательных")
    if data is None:
        for name in ("А2 id списков — из вселенной process-library.yaml + вложенные",
                     "А3 обязательные включают всё, что должно жить",
                     "А4 лёгкий гасит фоновые с моделью и службы проверок",
                     "А5 ключи лёгкого есть в образцах, модели из перечня",
                     "А6 лёгкий НЕ ставит смене sonnet: модели.смена = opus",
                     "А7 лёгкий: разбор сообщений моделью выкл, помощников 0, ступеней мелкой нет"):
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
    check("А4 лёгкий гасит фоновые с моделью и службы проверок",
          not leaked and light.get("службы_проверок") == [], f"в списке лёгкого: {leaked}, "
          f"службы_проверок={light.get('службы_проверок')!r}")
    sample = conf_values(CONFIG / "harness.conf")
    bad_keys = sorted(k for k in (light.get("harness.conf") or {}) if k not in sample)
    models_cfg = load_yaml(CONFIG / "models.yaml")
    bad_models = sorted(f"{k}={v}" for k, v in (light.get("models.yaml") or {}).items()
                        if str(v) not in MODELS or dotted(models_cfg, k) is None)
    pipeline_cfg = load_yaml(CONFIG / "pipeline.yaml")
    bad_pipe = sorted(k for k in (light.get("pipeline.yaml") or {}) if dotted(pipeline_cfg, k) is None)
    check("А5 ключи лёгкого есть в образцах, модели из перечня",
          bool(light.get("harness.conf")) and bool(light.get("models.yaml"))
          and not bad_keys and not bad_models and not bad_pipe,
          f"harness.conf: {bad_keys}, models.yaml: {bad_models}, pipeline.yaml: {bad_pipe}")
    shift = (light.get("models.yaml") or {}).get("модели.смена")
    check("А6 лёгкий НЕ ставит смене sonnet: модели.смена = opus", shift == "opus",
          f"модели.смена={shift!r} (слово владельца 26.11 17:0x)")
    pipe = light.get("pipeline.yaml") or {}
    helpers = pipe.get("помощники.мелкая") or {}
    check("А7 лёгкий: разбор сообщений моделью выкл, помощников 0, ступеней мелкой нет",
          str((light.get("harness.conf") or {}).get("MAP_FROM_MESSAGE_ENABLED")) == "0"
          and helpers.get("всего") == 0 and pipe.get("шаги.мелкая") == [],
          f"MAP_FROM_MESSAGE_ENABLED={(light.get('harness.conf') or {}).get('MAP_FROM_MESSAGE_ENABLED')!r}, "
          f"помощники.мелкая={helpers!r}, шаги.мелкая={pipe.get('шаги.мелкая')!r}")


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
        for name in ("Б1 лёгкий пишет ключи режима и HARNESS_MODE", "Б2 комментарии целы, yaml читается",
                     "Б3 смена после лёгкого — opus", "Б4 повтор — 0 изменений", "Б5 неизвестный режим — код 2",
                     "Б6 --показать называет расхождения", "Б7 слепок уходящего полного записан",
                     "Б8 полный → лёгкий → полный: файлы равны исходным",
                     "Б9 ручная правка в лёгком переживает лёгкий → полный → лёгкий",
                     "Б10 полный без слепка — значения образца пакета", "Б11 журнал смены режима",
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
        check("Б1 лёгкий пишет ключи режима и HARNESS_MODE",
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
        check("Б3 смена после лёгкого — opus", shift == "opus", f"модели.смена={shift!r}")
        once = s.files()
        again = s.mode(LIGHT)
        check("Б4 повтор — 0 изменений", again.returncode == 0 and s.files() == once,
              f"rc={again.returncode}; изменились: {[n for n in once if once[n] != s.files()[n]]}")
        wrong = s.mode("нет-такого")
        check("Б5 неизвестный режим — код 2", wrong.returncode == 2, f"rc={wrong.returncode}")
        s.set_conf("SPEED_MODE", "ultra")
        show = s.mode(LIGHT, "--показать")
        check("Б6 --показать называет расхождения",
              show.returncode == 0 and "SPEED_MODE" in show.stdout and conf_values(s.conf).get("SPEED_MODE") == "ultra",
              f"rc={show.returncode}, вывод: {show.stdout.strip()[:200]!r}")
        s.mode(LIGHT)
        snap = s.root / "panel" / "modes" / f"{FULL}.json"
        try:
            snap_data = json.loads(snap.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            snap_data = None
        check("Б7 слепок уходящего полного записан",
              isinstance(snap_data, dict) and "SPEED_MODE" in json.dumps(snap_data, ensure_ascii=False)
              and "модели.смена" in json.dumps(snap_data, ensure_ascii=False),
              f"{snap}: {str(snap_data)[:160]!r}")
        back = s.mode(FULL)
        now = s.files()
        diff = [n for n in before if n != "harness.conf" and before[n] != now[n]]
        conf_before = {k: v for k, v in conf_values_text(before["harness.conf"]).items() if k != "HARNESS_MODE"}
        conf_now = {k: v for k, v in conf_values(s.conf).items() if k != "HARNESS_MODE"}
        conf_diff = sorted(k for k in set(conf_before) | set(conf_now) if conf_before.get(k) != conf_now.get(k))
        check("Б8 полный → лёгкий → полный: файлы равны исходным",
              back.returncode == 0 and not diff and not conf_diff,
              f"rc={back.returncode}; разные файлы {diff}; ключи harness.conf {conf_diff[:6]}")
        s.mode(LIGHT)
        s.set_conf("CTX_ROTATE_PCT", "55")
        s.mode(FULL)
        s.mode(LIGHT)
        check("Б9 ручная правка в лёгком переживает лёгкий → полный → лёгкий",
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
        back = s.mode(FULL)
        pkg_models = (s.pkg_cfg / "models.yaml").read_bytes()
        pkg_pipe = (s.pkg_cfg / "pipeline.yaml").read_bytes()
        conf_now = conf_values(s.conf)
        pkg_conf = conf_values(s.pkg_cfg / "harness.conf")
        keys = list((light_expected(s).get("harness.conf") or {}).keys())
        wrong = [k for k in keys if conf_now.get(k) != pkg_conf.get(k)]
        check("Б10 полный без слепка — значения образца пакета",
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
        snap = s.root / "panel" / "modes" / f"{FULL}.json"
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
        s.set_conf("BACKGROUND_PROCESSES", "on")
        control = {pid: allowed(s, pid) for pid in ("check-builder", "nightly-gates", "backup")}
        check("В0 контроль стенда: без режима всё разрешено", set(control.values()) == {0}, f"{control}")
        s.set_conf("HARNESS_MODE", LIGHT)
        off = {pid: allowed(s, pid) for pid in sorted(LIGHT_OFF)}
        lit = [pid for pid, rc in off.items() if rc != 1]
        check("В1 лёгкий гасит фоновые с моделью (включая службу проверок nightly-gates)",
              not lit, f"не погашены (rc≠1): {lit}")
        on = {pid: allowed(s, pid) for pid in must}
        dark = [pid for pid, rc in on.items() if rc != 0]
        check("В2 лёгкий не гасит обязательные (список разбором modes.yaml)",
              bool(must) and not dark, why or (f"погашены: {dark}" if dark else "список пуст"))
        run = subprocess.run(["bash", str(RUN_BG), "check-builder", "--", "true"], env=s.env(),
                             capture_output=True, text=True, timeout=60)
        runs = s.root / "log" / "process-runs.jsonl"
        text = runs.read_text(encoding="utf-8") if runs.is_file() else ""
        check("В3 погашенный режимом запуск — process.skip с причиной режима",
              run.returncode == 0 and "process.skip" in text and LIGHT in text,
              f"rc={run.returncode}; журнал: {text.strip()[-200:]!r}")
        s.set_conf("HARNESS_MODE", FULL)
        full = {pid: allowed(s, pid) for pid in ("check-builder", "nightly-gates", "self-prompt-live")}
        check("В4 полный — как сейчас", set(full.values()) == {0}, f"{full}")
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
    for mode, expect_applied in ((LIGHT, False), (FULL, True)):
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
                check("Г1 полный: модель-безопасность вписывается и ложится в журнал (как сейчас)",
                      inserted == "opus" and "модель-безопасность" in done,
                      f"rc={run.returncode} {run.stderr.strip()[-160:]}; безопасность={inserted!r}; журнал={list(done)}")
            else:
                check("Г2 лёгкий: правка ключа режима пропущена и НЕ ложится в журнал доставленных",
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
        check("Г3 лёгкий: шаг-безопасность (write-step … включить) не зовётся и не ложится в журнал",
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
        check("Г4 лёгкий: обновить_значения не уводит ключ режима за новым образцом",
              bool(key) and key not in out["names"] and f'{key}="{value}"' in out["text"],
              why or f"ключ {key!r}: names={out['names']}; rc={run.returncode} {run.stderr.strip()[-120:]}")
    finally:
        s.cleanup()


# --- Д: выключатель разбора сообщений моделью -----------------------------------------
def dispatcher_function() -> str:
    lines = DISPATCHER.read_text(encoding="utf-8").splitlines()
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


GROUPS = {"А": group_a, "Б": group_b, "В": group_c, "Г": group_d, "Д": group_e}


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
