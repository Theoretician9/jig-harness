#!/usr/bin/env python3
"""Проба кнопки режима на панели (план docs/plans/2026-12-01-harness-modes-standard.md, Task 7
и «Чего НЕ вводить»; спека задачи режимов §2б «Панель», §6.3).

Контракт, который проба держит:
  • строки HARNESS_MODE в harness/config/switches.yaml нет, и write-key.py по этому ключу
    отказывает: всякий ключ реестра пишет write-key.py, и имя режима записалось бы без
    ключей режима и слепка;
  • кнопка панели (POST /rezhim) зовёт scripts/harness-mode.py <режим> фоном — со слепком
    уходящего режима, ключами режима и журналом, а не одной строкой HARNESS_MODE=;
  • смена режима даёт ОДНУ весть владельцу копии с именем нового режима; повтор
    того же режима — ни одной, даже если ключи режима пришлось выровнять;
  • переход в более тяжёлый режим (§6.3; порядок экономный, обычный, хакатон — спека
    docs/specs/2026-12-18-one-mode-switch.md) — только вторым нажатием «да»: первое отвечает вопросом с оценкой доли
    недели Pro и ничего не запускает; вход в хакатон — тоже с «да»; в более лёгкий и в равный — сразу;
  • текущий режим и кнопки готовых режимов видны на главной странице, кнопка текущего выключена;
  • возврат в прежний режим с панели берёт его слепок («вернуть слепок»): ручная
    правка, сделанная в экономном, переживает экономный → обычный → экономный, нажатый кнопками;
  • неизвестный режим и режим со «статус: черновик» кнопка не ставит: отказ 422, файлы целы.

Стенд — КОПИЯ дерева во временном каталоге (scripts/write-key.py, scripts/harness-mode.py,
scripts/lib, harness/panel, harness/config): писатель и переключатель ищут корень вверх от
себя, и копия не даёт им тронуть живые models.yaml/pipeline.yaml. В копии
scripts/tg_send.sh — подменный отправитель стенда: дописывает текст в файл стенда.
Живой канал, /etc/harness, /var/lib/harness, /var/log/harness не трогаются.

    python3 scripts/test_panel_mode.py
"""
import importlib
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
CONFIG = ROOT / "harness" / "config"
SWITCHES = CONFIG / "switches.yaml"
MODES = CONFIG / "modes.yaml"
KEY = "HARNESS_MODE"
LIGHT, NORMAL, HACKATHON = "экономный", "обычный", "хакатон"
CHAT = "100000001"

results = []


def check(name: str, ok: bool, detail: str = "") -> None:
    results.append((name, bool(ok)))
    print(f"  {'ок   ' if ok else 'ПРОВАЛ'} {name}" + ("" if ok else f" — {detail}"))


def load_yaml(path: Path) -> dict:
    return yaml.safe_load(path.read_text(encoding="utf-8")) or {}


def mode_names() -> list:
    return list((load_yaml(MODES).get("режимы") or {}).keys())


def draft_modes() -> list:
    return [name for name, entry in (load_yaml(MODES).get("режимы") or {}).items()
            if (entry or {}).get("статус") == "черновик"]


def switch_row(path: Path):
    rows = load_yaml(path).get("переключатели") or []
    return next((row for row in rows if row.get("ключ") == KEY), None)


def conf_value(path: Path, key: str):
    found = None
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip().startswith(f"{key}="):
            found = line.split("=", 1)[1].split("#", 1)[0].strip().strip('"\'')
    return found


def free_port() -> int:
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    return port


def request(url, data=None, headers=None, form=False):
    """form — как браузер (обычная форма), иначе JSON, как наши вызовы из кода."""
    body = None
    if data is not None:
        body = urllib.parse.urlencode(data).encode() if form else json.dumps(data).encode()
    req = urllib.request.Request(url, data=body, headers=headers or {})
    if body is not None:
        req.add_header("Content-Type", "application/x-www-form-urlencoded" if form else "application/json")
    try:
        with urllib.request.urlopen(req, timeout=90) as answer:
            return answer.status, answer.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as error:
        return error.code, error.read().decode("utf-8", "replace")


FAKE_SEND = """#!/bin/bash
# подменный отправитель стенда: весть — строкой в файл, наружу ничего
[ "${1:-}" = --несмотря-на-лимит ] && shift
[ "${1:-}" = --статус ] && exit 0
printf '%s\\n' "$*" | tr '\\n' ' ' >> "$(dirname "$0")/../sent.log"
printf '\\n' >> "$(dirname "$0")/../sent.log"
"""


class Stand:
    """Копия дерева + свой паспорт, состояние, журналы и подменный отправитель."""

    def __init__(self):
        self.root = Path(tempfile.mkdtemp(prefix="panel-mode-probe-"))
        skip = shutil.ignore_patterns("__pycache__", "test_*", "*.pyc")
        (self.root / "scripts").mkdir()
        shutil.copytree(ROOT / "scripts" / "lib", self.root / "scripts" / "lib", ignore=skip)
        for name in ("write-key.py", "harness-mode.py"):
            if (ROOT / "scripts" / name).is_file():
                shutil.copy(ROOT / "scripts" / name, self.root / "scripts" / name)
        shutil.copytree(ROOT / "harness" / "panel", self.root / "harness" / "panel", ignore=skip)
        self.cfg = self.root / "harness" / "config"
        self.cfg.mkdir()
        self.etc, self.pkg = self.root / "etc", self.root / "pkg" / "harness" / "config"
        self.etc.mkdir()
        self.pkg.mkdir(parents=True)
        for name in ("switches.yaml", "modes.yaml", "models.yaml", "pipeline.yaml",
                     "process-library.yaml", "process-library.json", "system-jobs.yaml"):
            if (CONFIG / name).is_file():
                shutil.copy(CONFIG / name, self.cfg / name)
                shutil.copy(CONFIG / name, self.pkg / name)
        shutil.copy(CONFIG / "harness.conf", self.etc / "harness.conf")
        shutil.copy(CONFIG / "harness.conf", self.pkg / "harness.conf")
        # Образец зовёт новый вид по полному пути машины: там, где он поставлен, главную стенда
        # занял бы он, а кнопки режима судятся на прежнем виде.
        with open(self.conf, "a", encoding="utf-8") as conf:
            conf.write('PANEL_UI_DIR=""\n')
        (self.etc / "install.conf").write_text(
            f'PROJECT_DIR="{self.root}"\nPROJECT_NAME="panel-mode-probe"\nTG_CHAT_ID="{CHAT}"\n',
            encoding="utf-8")
        sender = self.root / "scripts" / "tg_send.sh"
        sender.write_text(FAKE_SEND, encoding="utf-8")
        sender.chmod(0o755)
        for sub in ("state", "log", "hb", "panel", "secrets"):
            (self.root / sub).mkdir()
        (self.root / "secrets").chmod(0o700)

    @property
    def conf(self) -> Path:
        return self.etc / "harness.conf"

    def env(self) -> dict:
        return {
            "HARNESS_HOME": str(self.etc), "HARNESS_CONF": str(self.conf),
            "HARNESS_INSTALL_CONF": str(self.etc / "install.conf"),
            "STATE_DIR": str(self.root / "state"), "LOG_DIR": str(self.root / "log"),
            "HARNESS_LOG_DIR": str(self.root / "log"), "HARNESS_RUNS_DIR": str(self.root / "log"),
            "HEARTBEAT_DIR": str(self.root / "hb"), "PANEL_STATE_DIR": str(self.root / "panel"),
            "PANEL_STATE_DIR_LOGS": str(self.root / "log"),
            "SECRETS_DIR": str(self.root / "secrets"), "PANEL_SECRETS_DIR": str(self.root / "secrets"),
            "HARNESS_STARTER": str(self.root / "pkg"),
            "HARNESS_MODES": str(self.cfg / "modes.yaml"),
            "HARNESS_PERECLUCHATELI": str(self.cfg / "switches.yaml"),
            "HARNESS_PROCESS_LIBRARY": str(self.cfg / "process-library.yaml"),
            "HARNESS_PROCESS_LIBRARY_JSON": str(self.cfg / "process-library.json"),
            "HARNESS_PROCESS_LIBRARY_LOCAL": str(self.root / "нет-слоя.json"),
            "PANEL_NO_SUDO": "1", "HARNESS_SELFTEST": "1",
        }

    def sent(self) -> list:
        log = self.root / "sent.log"
        return [l for l in log.read_text(encoding="utf-8").splitlines() if l.strip()] if log.is_file() else []

    def snapshot(self, mode: str) -> Path:
        return self.root / "panel" / "modes" / f"{mode}.json"

    def cleanup(self):
        shutil.rmtree(self.root, ignore_errors=True)


# --- 1. ручки режима в реестре нет ---------------------------------------------------------
def registry_row():
    print("1) режим не ручка switches.yaml (план 2026-12-01 «Чего НЕ вводить»)")
    names = mode_names()
    check("Р0 имена режимов разобраны из modes.yaml", len(names) >= 3, f"разбор дал {names}")
    check(f"Р1 строки {KEY} в switches.yaml нет: второго писателя имени режима не заводим",
          switch_row(SWITCHES) is None, f"ключ {KEY} есть в «переключатели»")


# --- 2. write-key.py режим не пишет ---------------------------------------------------------
def writer_door():
    print("2) write-key.py HARNESS_MODE — отказ")
    s = Stand()
    try:
        env = dict(os.environ, **s.env())
        before = s.conf.read_bytes()
        run = subprocess.run([sys.executable, str(s.root / "scripts" / "write-key.py"), KEY, LIGHT],
                             env=env, capture_output=True, text=True, timeout=120)
        check("П1 write-key.py HARNESS_MODE экономный: код ≠ 0", run.returncode != 0,
              f"rc={run.returncode} {(run.stderr or run.stdout).strip()[-200:]!r}")
        check("П2 harness.conf после отказа цел, слепка и журнала смены нет",
              s.conf.read_bytes() == before and not s.snapshot(NORMAL).exists()
              and not (s.root / "log" / "mode-changes.jsonl").exists(),
              f"конфиг изменён={s.conf.read_bytes() != before}; слепок={s.snapshot(NORMAL).exists()}")
    finally:
        s.cleanup()


# --- 3. кнопка панели -------------------------------------------------------------------
class Panel:
    """Служба панели стенда в этом процессе, на свободном порту, с пропуском и знаком."""

    def __init__(self, stand: Stand):
        os.environ.update(stand.env())
        sys.path.insert(0, str(stand.root / "harness" / "panel"))
        for name in ("server", "state", "settings", "confirmation", "login", "vid", "tg_web_app", "config"):
            sys.modules.pop(name, None)
        self.server = importlib.import_module("server")
        self.calls, self.procs = [], []
        real_popen = self.server.subprocess.Popen

        def spy(argv, *args, **kwargs):
            self.calls.append([str(a) for a in argv])
            proc = real_popen(argv, *args, **kwargs)
            self.procs.append(proc)
            return proc
        self.server.subprocess.Popen = spy
        self.server.ЗАПРОСОВ_В_МИНУТУ = 100000
        self.server.Панель.log_message = lambda self_, f, *a: None
        port = free_port()
        self.service = self.server.собрать(порт=port)
        threading.Thread(target=self.service.serve_forever, daemon=True).start()
        time.sleep(0.3)
        self.base = f"http://127.0.0.1:{port}"
        own = {"Origin": self.base, "Sec-Fetch-Site": "same-origin"}
        token = self.server.вход().выдать_токен(CHAT)
        ticket = self.server.вход().обменять(token, "127.0.0.1")
        self.headers = dict(own, Cookie=f"panel={ticket}")
        self.ready = bool(ticket)
        code, body = request(f"{self.base}/nastrojki", headers=self.headers)
        self.csrf = json.loads(body).get("csrf") if code == 200 else None

    def press(self, value: str, yes: bool = False, form: bool = False):
        """Нажать кнопку режима (yes — второе нажатие «да» §6.3) и дождаться фоновой смены
        (harness-mode.py), которую она запустила."""
        data = {"режим": value, "csrf": self.csrf, **({"да": "1"} if yes else {})}
        code, body = request(f"{self.base}/rezhim", headers=self.headers, data=data, form=form)
        for proc in self.procs:
            proc.wait(timeout=120)
        return code, body

    def switches(self) -> int:
        """Сколько раз панель запускала harness-mode.py."""
        return sum(1 for c in self.calls if any(a.endswith("harness-mode.py") for a in c))

    def page(self) -> str:
        return request(f"{self.base}/", headers=self.headers)[1]

    def stop(self):
        self.service.shutdown()


def panel_button():
    print("3) кнопка режима на панели")
    s = Stand()
    panel = None
    try:
        panel = Panel(s)
        check("К0 условие стенда: вход дал пропуск и знак записи", panel.ready and bool(panel.csrf),
              "пропуск или csrf не получены")
        code, body = panel.press(LIGHT)
        check("К1 кнопка «экономный» — ответ 2xx и HARNESS_MODE=экономный",
              code in (200, 202) and conf_value(s.conf, KEY) == LIGHT,
              f"ответ {code} {body[:160]!r}; {KEY}={conf_value(s.conf, KEY)!r}")
        runs = [c for c in panel.calls if any(a.endswith("harness-mode.py") for a in c) and LIGHT in c]
        check("К2 панель зовёт scripts/harness-mode.py <режим>, а не write-key.py",
              len(runs) == 1 and not any("write-key.py" in " ".join(c) for c in panel.calls),
              f"вызовы панели: {panel.calls[-3:]}")
        check("К3 смена прошла через harness-mode.py: слепок обычного снят", s.snapshot(NORMAL).is_file(),
              f"нет {s.snapshot(NORMAL)}")
        about = [m for m in s.sent() if LIGHT in m]
        check("К4 весть владельцу копии о смене — одна, с именем режима", len(about) == 1,
              f"вестей с «{LIGHT}»: {len(about)}; всё отправленное: {s.sent()[-3:]}")
        shown = panel.page()
        check("К5 текущий режим виден на главной странице: «Режим: экономный»",
              f"Режим: {LIGHT}" in shown, "подписи текущего режима на странице нет")
        check("К6 главная страница рисует кнопки режима: форма на /rezhim с каждым готовым режимом",
              'action="/rezhim"' in shown and all(f'name="режим" value="{m}"' in shown
                                                  for m in mode_names() if m not in draft_modes()),
              "формы кнопок режима на странице нет")
        current = [m for m in mode_names() if f'value="{m}"><button disabled>' in shown]
        check("К6б кнопка текущего режима нажатой не бывает: выключена ровно у «экономный»",
              current == [LIGHT], f"выключены кнопки: {current}")
        before = len(s.sent())
        code, _ = panel.press(LIGHT)
        check("К7 повтор того же режима — без новой вести", code in (200, 202) and len(s.sent()) == before,
              f"ответ {code}; вестей было {before}, стало {len(s.sent())}")
        code, _ = panel.press("нет-такого-режима")
        check("К7б неизвестный режим: 422, процесс смены не запущен",
              code == 422 and panel.switches() == 2, f"ответ {code}; запусков {panel.switches()}")
        lines = s.conf.read_text(encoding="utf-8").splitlines(keepends=True)
        s.conf.write_text("".join('MAX_COMPACTS="7"\n' if l.startswith("MAX_COMPACTS=") else l for l in lines),
                          encoding="utf-8")
        before = len(s.sent())
        code, _ = panel.press(LIGHT)
        check("К7в повтор режима, когда ключ режима сбит руками: ключ выровнен, вести нет (режим не сменился)",
              code in (200, 202) and conf_value(s.conf, "MAX_COMPACTS") != "7" and len(s.sent()) == before,
              f"ответ {code}; MAX_COMPACTS={conf_value(s.conf, 'MAX_COMPACTS')!r}; "
              f"вестей было {before}, стало {len(s.sent())}")
        drafts = draft_modes()
        if drafts:
            files = (s.conf.read_bytes(), (s.cfg / "models.yaml").read_bytes())
            code, body = panel.press(drafts[0])
            check(f"К8 режим-черновик «{drafts[0]}» кнопкой не ставится: 422, файлы целы",
                  code == 422 and (s.conf.read_bytes(), (s.cfg / "models.yaml").read_bytes()) == files
                  and panel.switches() == 3,
                  f"ответ {code} {body[:160]!r}")
        else:
            print("  (черновиков в modes.yaml нет — К8 не к чему)")
        heavier_cases(s, panel)
        conf_now = s.conf.read_text(encoding="utf-8")
        s.conf.write_text(conf_now.rstrip("\n") + '\nCTX_ROTATE_PCT="55"\n', encoding="utf-8")
        code_full, _ = panel.press(NORMAL, yes=True)
        code_light, _ = panel.press(LIGHT)
        check("К9 вернуть слепок кнопками: ручная правка в экономном переживает экономный → обычный → экономный",
              code_full in (200, 202) and code_light in (200, 202) and conf_value(s.conf, "CTX_ROTATE_PCT") == "55"
              and s.snapshot(LIGHT).is_file(),
              f"ответы {code_full}/{code_light}; CTX_ROTATE_PCT={conf_value(s.conf, 'CTX_ROTATE_PCT')!r}; "
              f"слепок экономного есть={s.snapshot(LIGHT).is_file()}")
    except Exception as error:  # noqa: BLE001 — проба называет причину, а не падает
        check("К? служба панели стенда", False, f"{type(error).__name__}: {error}"[:300])
    finally:
        if panel:
            panel.stop()
        s.cleanup()


def heavier_cases(s: Stand, panel: Panel) -> None:
    """§6.3: из экономного в обычный — сперва вопрос с оценкой, смена только по «да»."""
    share = (load_yaml(MODES)["режимы"][NORMAL] or {}).get("доля_недели_pro", "")
    runs, files = panel.switches(), (s.conf.read_bytes(), (s.cfg / "models.yaml").read_bytes())
    code, body = panel.press(NORMAL)
    answer = json.loads(body) if body.startswith("{") else {}
    check("К10 из экономного кнопка «обычный» без «да»: 409 с вопросом, смена не запущена, файлы целы",
          code == 409 and answer.get("нужно_да") is True and panel.switches() == runs
          and (s.conf.read_bytes(), (s.cfg / "models.yaml").read_bytes()) == files,
          f"ответ {code} {body[:160]!r}; запусков было {runs}, стало {panel.switches()}")
    check("К11 вопрос несёт оценку доли недели Pro обычного из modes.yaml (непустую)",
          bool(share) and answer.get("доля_недели_pro") == share, f"в ответе {answer.get('доля_недели_pro')!r}, в modes.yaml {share!r}")
    code, page = panel.press(NORMAL, form=True)
    check("К12 браузеру — страница с кнопкой «да»: форма на /rezhim с режимом «обычный» и да=1, смены нет",
          code == 409 and 'action="/rezhim"' in page and f'name="режим" value="{NORMAL}"' in page
          and 'name="да" value="1"' in page and share in page and panel.switches() == runs,
          f"ответ {code}; запусков было {runs}, стало {panel.switches()}; страница {page[:200]!r}")
    code, _ = panel.press(NORMAL, yes=True)
    check("К13 второе нажатие «да» — смена идёт: HARNESS_MODE=обычный",
          code in (200, 202) and conf_value(s.conf, KEY) == NORMAL and panel.switches() == runs + 1,
          f"ответ {code}; {KEY}={conf_value(s.conf, KEY)!r}")
    code, _ = panel.press(LIGHT)
    check("К14 из обычного в экономный — сразу, без «да»", code in (200, 202) and conf_value(s.conf, KEY) == LIGHT,
          f"ответ {code}; {KEY}={conf_value(s.conf, KEY)!r}")
    runs = panel.switches()
    code, body = panel.press(HACKATHON)
    check("К15 вход в хакатон без «да» — 409 с вопросом, смены нет: он тяжелее обычного",
          code == 409 and body.startswith("{") and json.loads(body).get("нужно_да") is True
          and panel.switches() == runs and conf_value(s.conf, KEY) == LIGHT,
          f"ответ {code} {body[:160]!r}; {KEY}={conf_value(s.conf, KEY)!r}")
    code, _ = panel.press(HACKATHON, yes=True)
    check("К16 хакатон по «да» — HARNESS_MODE=хакатон", code in (200, 202) and conf_value(s.conf, KEY) == HACKATHON,
          f"ответ {code}; {KEY}={conf_value(s.conf, KEY)!r}")
    code, _ = panel.press(LIGHT)
    check("К17 из хакатона в экономный — сразу, без «да»", code in (200, 202) and conf_value(s.conf, KEY) == LIGHT,
          f"ответ {code}; {KEY}={conf_value(s.conf, KEY)!r}")


FAKE_SUDO = """#!/bin/bash
# подменный sudo стенда: доводы — строкой в файл, отказ как у sudo -n без строки sudoers
printf '%s\\n' "$*" >> "$(dirname "$0")/../sudo.log"
echo "sudo: a password is required" >&2
exit 1
"""


def mode_events(s: Stand) -> list:
    """События «режим» журнала панели стенда (каталог журнала задаёт окружение стенда)."""
    rows = []
    for journal in s.root.rglob("панель.jsonl"):
        rows += [json.loads(l) for l in journal.read_text(encoding="utf-8").splitlines() if l.strip()]
    return [r for r in rows if r.get("событие") == "режим"]


def elevation():
    """Служба панели живёт под пользователем без права записи в harness.conf и harness/config
    (живой случай 03.12: нажатие молча падало PermissionError, панель отвечала «включается»).
    Договор соседей write-key/write-step: нет права — переисполниться через `sudo -n` своей
    строкой sudoers с доводом --под-sudo; ответ панели — по коду писателя."""
    print("4) нет права записи: подъём через sudo -n и ответ по исходу")
    s = Stand()
    panel, path = None, os.environ.get("PATH", "")
    try:
        panel = Panel(s)
        bin_dir = s.root / "bin"
        bin_dir.mkdir()
        (bin_dir / "sudo").write_text(FAKE_SUDO, encoding="utf-8")
        (bin_dir / "sudo").chmod(0o755)
        os.environ.pop("PANEL_NO_SUDO", None)
        os.environ["PATH"] = f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}"
        s.conf.chmod(0o444)
        before = s.conf.read_bytes()
        code, body = panel.press(LIGHT)
        log = s.root / "sudo.log"
        lines = log.read_text(encoding="utf-8").splitlines() if log.is_file() else []
        script = f"/usr/bin/python3 {s.root / 'scripts' / 'harness-mode.py'} {LIGHT} --под-sudo"
        check("С1 harness.conf без права записи: сперва спрошено право от агента, без него — прежнее правило",
              len(lines) == 2 and re.fullmatch(rf"-n -l -u \S+ {re.escape(script)}", lines[0]) is not None
              and lines[1] == f"-n {script}", f"вызовы sudo: {lines}")
        check("С2 sudo отказал — панель отвечает отказом с причиной, а не «включается»",
              code >= 400 and "password is required" in body and s.conf.read_bytes() == before,
              f"ответ {code} {body[:200]!r}")
        events = mode_events(s)
        check("С3 журнал панели пишет исход смены: событие «режим» с кодом писателя ≠ 0",
              bool(events) and events[-1].get("код") not in (None, 0),
              f"события «режим»: {events[-2:]}")
        foreign = s.root / "чужой"
        shutil.copytree(s.cfg, foreign / "harness" / "config")
        os.environ["PANEL_NO_SUDO"] = "1"
        s.conf.chmod(0o644)
        before = s.conf.read_bytes()
        run = subprocess.run([sys.executable, str(s.root / "scripts" / "harness-mode.py"), "--корень",
                              str(foreign), LIGHT, "--под-sudo"], capture_output=True, text=True, timeout=120)
        check("С4 под sudo довод --корень не принимается: строка sudoers `*` не отдаёт root чужое дерево",
              run.returncode == 2 and s.conf.read_bytes() == before,
              f"rc={run.returncode}; конфиг изменён={s.conf.read_bytes() != before}; {run.stderr[-200:]!r}")
    except Exception as error:  # noqa: BLE001 — проба называет причину, а не падает
        check("С? служба панели стенда", False, f"{type(error).__name__}: {error}"[:300])
    finally:
        if panel:
            panel.stop()
        os.environ["PANEL_NO_SUDO"], os.environ["PATH"] = "1", path
        s.cleanup()


GROUPS = {"реестр": registry_row, "писатель": writer_door, "кнопка": panel_button, "права": elevation}


def main(argv) -> int:
    for name in argv or list(GROUPS):
        GROUPS[name]()
    failed = [n for n, ok in results if not ok]
    print(f"ИТОГ кнопки режима: {len(results) - len(failed)} ок, {len(failed)} провал из {len(results)}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
