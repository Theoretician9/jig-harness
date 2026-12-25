#!/usr/bin/env python3
"""Проба: установка с нуля идёт тихо и не решает за владельца.

Отчёт копии sample-11 22.12 (clean-install-full-report): прогоны демонов при установке
слали владельцу сводки и сами обновили харнес до конца установки; смена встала на окнах
согласия Claude Code; прибор заговорил с владельцем; запасной код панели лёг в журнал открытым;
sentinel после долгой установки кричал «cron не запускает демонов» (harness 21.12); готовый
ключ не принимался, пока организация не вписана руками.

Стенд свой: паспорт, конфиг, журналы, HOME и Bot API — во временном каталоге; установщика
изображает процесс sleep. Настоящие канал, туннель, /etc и домашний каталог не трогаются.

    python3 scripts/test_clean_install_quiet.py [часть имени случая]
Код возврата: 0 — все случаи прошли, 1 — есть упавший.
"""
import argparse
import hashlib
import importlib.util
import json
import os
import re
import secrets
import signal
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
DEMONS = ROOT / "harness" / "demons"
CODE = "ABCDE-FGH23-JKLMN-PQRST-UVW45"
ORG = "11111111-1111-4111-8111-111111111111"
OTHER_ORG = "22222222-2222-4222-8222-222222222222"
UPDATE_CORE = '''import sys
from pathlib import Path
with open(Path(__file__).with_name("called"), "a", encoding="utf-8") as fh:
    fh.write(" ".join(sys.argv[1:]) + "\\n")
sys.exit(3 if sys.argv[1:] == ["--сверить"] else 0)
'''


class BotApi(BaseHTTPRequestHandler):
    sent = []

    def do_POST(self):
        self.sent.append(self.rfile.read(int(self.headers.get("Content-Length") or 0)).decode())
        body = b'{"ok": true, "result": {"message_id": 1}}'
        self.send_response(200)
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


class Stand:
    """Временный корень установки; процессы-установщики гаснут вместе с ним."""

    def __init__(self, folder: str, api: str, project: Path = ROOT):
        self.dir, self.log, self.state = Path(folder), Path(folder, "log"), Path(folder, "state")
        for path in (self.log, self.state / "heartbeat", self.state / "panel-state", self.state / "secrets"):
            path.mkdir(parents=True)
        self.token = self.state / "secrets" / "bot"
        self.token.write_text("11" + secrets.token_hex(16))
        self.conf = self.dir / "harness.conf"
        self.conf.write_text('BACKGROUND_PROCESSES="on"\nUPDATE_MODE="auto"\nPANEL_TUNNEL="1"\nPANEL_URL=""\n')
        (self.dir / "install.conf").write_text(
            f'PROJECT_DIR="{project}"\nLOG_DIR="{self.log}"\nSTATE_DIR="{self.state}"\n'
            f'TG_CHAT_ID="100500"\nTG_TOKEN_FILE="{self.token}"\n')
        # Окружение с нуля: ключи машины (каталоги, канал, режим) в стенд не попадают.
        self.env = {k: os.environ[k] for k in ("PATH", "TMPDIR") if k in os.environ}
        self.env["LC_ALL"] = "C.UTF-8"
        self.env.update(HARNESS_HOME=str(self.dir), HARNESS_INSTALL_CONF=str(self.dir / "install.conf"),
                        HARNESS_CONF=str(self.conf), TG_API_BASE=api, HOME=str(self.dir / "home"),
                        HARNESS_CHANNEL_KINDS=str(ROOT / "harness" / "config" / "channel-kinds.yaml"))
        self.installer = None

    def run(self, *command, **env):
        return subprocess.run([str(c) for c in command], env={**self.env, **env}, cwd=self.dir,
                              stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=300)

    def background(self, *command):
        return self.run("bash", HERE / "run-background.sh", "proba", "--", *command)

    def mark(self):
        """Метка живого установщика — той же функцией, что у установщиков."""
        self.installer = subprocess.Popen(["sleep", "120"])
        self.run("bash", "-c", '. "$1"; install_mark_set "$2" "$3" "$4"', "_", HERE / "lib" / "install_mark.sh",
                 self.state, self.installer.pid, self.dir / "project")

    def close(self):
        if self.installer:
            self.installer.kill()  # KILL снимает и остановленного
            self.installer.wait()

    def journal(self, name):
        path = self.log / name
        return path.read_text(encoding="utf-8") if path.is_file() else ""


CASES = []


def case(name):
    def add(fn):
        CASES.append((name, fn))
        return fn
    return add


SHOW = 'printf "%s|%s" "${HARNESS_INSTALLING:-нет}" "${HARNESS_CHANNEL_MUTE:-нет}"'


@case("метка: установщик жив — фоновый процесс знает об установке, канал заглушён")
def mark_live(s):
    s.mark()
    return "1|идёт установка", s.background("bash", "-c", SHOW).stdout


@case("метка: установщик умер — фоновый процесс идёт как обычно")
def mark_dead(s):
    s.mark()
    s.close()
    return "нет|нет", s.background("bash", "-c", SHOW).stdout


@case("метка: pid занял другой процесс (время старта иное) — фоновый процесс идёт как обычно")
def mark_reused(s):
    s.mark()
    path = s.state / "install-running"
    pid, started, *rest = path.read_text().split()
    path.write_text(" ".join([pid, str(int(started) + 1), *rest]) + "\n")
    return "нет|нет", s.background("bash", "-c", SHOW).stdout


@case("метка: файла нет — фоновый процесс идёт как обычно")
def mark_absent(s):
    return "нет|нет", s.background("bash", "-c", SHOW).stdout


def mark_aged(s, minutes, **conf):
    """Метка живого установщика, поставленная minutes назад."""
    s.mark()
    with s.conf.open("a") as fh:
        fh.writelines(f'{key}="{value}"\n' for key, value in conf.items())
    past = time.time() - minutes * 60
    os.utime(s.state / "install-running", (past, past))
    return s.background("bash", "-c", SHOW).stdout


@case("метка: установщик остановлен (Ctrl-Z) — фоновый процесс идёт как обычно")
def mark_stopped(s):
    s.mark()
    s.installer.send_signal(signal.SIGSTOP)
    os.waitpid(s.installer.pid, os.WUNTRACED)
    return "нет|нет", s.background("bash", "-c", SHOW).stdout


@case("метка: установщик — неубранный зомби, фоновый процесс идёт как обычно")
def mark_zombie(s):
    s.mark()
    s.installer.kill()
    os.waitid(os.P_PID, s.installer.pid, os.WEXITED | os.WNOWAIT)
    return "нет|нет", s.background("bash", "-c", SHOW).stdout


@case("метка: зависший установщик глушит не дольше предела по умолчанию")
def mark_hung(s):
    return "нет|нет", mark_aged(s, 181)


@case("метка: долгая установка в пределах срока остаётся тихой")
def mark_long(s):
    return "1|идёт установка", mark_aged(s, 175)


@case("метка: предел берётся из INSTALL_QUIET_MAX_MIN")
def mark_limit_key(s):
    return "нет|нет", mark_aged(s, 11, INSTALL_QUIET_MAX_MIN=10)


@case("метка: предел не число — берётся умолчание, фоновый процесс идёт и молчит")
def mark_limit_garbage(s):
    s.mark()
    got = []
    for value in ("abc", "180 мин", "08"):
        with s.conf.open("a") as fh:
            fh.write(f'INSTALL_QUIET_MAX_MIN="{value}"\n')
        done = s.background("bash", "-c", SHOW)
        got.append((done.returncode, done.stdout))
    return [(0, "1|идёт установка")] * 3, got


def resend_round(s):
    """Настоящий цикл досыла из sentinel.sh, запущенный обёрткой фоновых процессов."""
    text = (DEMONS / "sentinel.sh").read_text(encoding="utf-8")
    loop = re.search(r'^QUEUE="\$LOG_DIR/.*?^fi$', text, re.M | re.S).group(0)
    script = f'set -euo pipefail; PROJECT_DIR="{ROOT}"; LOG_DIR="{s.log}"; say() {{ echo "$*"; }}\n{loop}\n'
    return s.background("bash", "-c", script)


def queue(s):
    return [json.loads(line)["текст"] for line in s.journal("панель-недоставленное.jsonl").splitlines()]


@case("досыл: под меткой очередь цела, после снятия метки весть уходит один раз")
def resend_survives(s):
    (s.log / "панель-недоставленное.jsonl").write_text('{"ts": "x", "текст": "Вход запасным кодом"}\n')
    BotApi.sent.clear()
    s.mark()
    code = s.background("bash", HERE / "tg_send.sh", "--досыл", "Вход запасным кодом").returncode
    resend_round(s)
    muted = (code, len(BotApi.sent), queue(s))
    s.close()
    resend_round(s)
    resend_round(s)
    return ((3, 0, ["Вход запасным кодом"]), 1, []), (muted, len(BotApi.sent), queue(s))


ALARM = "Диск занят на 97%"


def was_live(s):
    """Копия работала до установки: владельцу уже уходили вести."""
    (s.log / "tg_out.jsonl").write_text('{"ts": "2026-01-01T00:00:00+00:00", "text": "прежняя весть"}\n')


@case("авария живой копии: под меткой ждёт в очереди, после снятия метки доходит один раз")
def alarm_waits(s):
    was_live(s)
    BotApi.sent.clear()
    s.mark()
    code = s.background("bash", HERE / "tg_send.sh", ALARM, "--вид", "авария").returncode
    muted = (code, len(BotApi.sent), queue(s))
    s.close()
    resend_round(s)
    resend_round(s)
    return ((0, 0, [ALARM]), 1, []), (muted, sum("97" in body for body in BotApi.sent), queue(s))


@case("вопрос и ответ живой копии ждут установки так же, как авария; служебное остаётся под капотом")
def chat_kinds_wait(s):
    was_live(s)
    s.mark()
    texts = {kind: f"Поезд не ушёл: {kind}" for kind in ("вопрос", "ответ", "служебное")}
    codes = [s.background("bash", HERE / "tg_send.sh", text, "--вид", kind).returncode
             for kind, text in texts.items()]
    return ([0, 0, 0], [texts["вопрос"], texts["ответ"]]), (codes, queue(s))


@case("авария живой копии, которую просили не досылать: код 3, сказанной не считается")
def alarm_no_resend(s):
    was_live(s)
    s.mark()
    return (3, []), (s.background("bash", HERE / "tg_send.sh", "--не-досылать", ALARM, "--вид", "авария").returncode, queue(s))


@case("авария новой копии, которую просили не досылать: код 3, доставкой не считается")
def alarm_clean_no_resend(s):
    s.mark()
    return (3, []), (s.background("bash", HERE / "tg_send.sh", "--не-досылать", ALARM, "--вид", "авария").returncode, queue(s))


@case("авария живой копии без журнала отправок: копию узнают по описи раскладки, авария ждёт досыла")
def alarm_live_by_layout(s):
    (s.dir / "project").mkdir()
    (s.dir / "project" / ".layout-manifest").write_text("# layout-manifest 2\n")
    s.mark()
    return (0, [ALARM]), (s.background("bash", HERE / "tg_send.sh", ALARM, "--вид", "авария").returncode, queue(s))


@case("авария новой копии: в очередь не ложится, владельца после установки не догоняет")
def alarm_clean(s):
    s.mark()
    # Опись, положенная самой этой установкой, живой копию не делает.
    (s.dir / "project").mkdir()
    (s.dir / "project" / ".layout-manifest").write_text("# layout-manifest 2\n")
    return (0, []), (s.background("bash", HERE / "tg_send.sh", ALARM, "--вид", "авария").returncode, queue(s))


def hushed_with_card(s, writer_rc):
    """Служебная весть с ключом карточки при установке: (код, вызовов писателя, очередь досыла)."""
    project = s.dir / "door-project"
    (project / "scripts").mkdir(parents=True)
    for path in HERE.iterdir():
        if path.name != "alert-task.py":
            (project / "scripts" / path.name).symlink_to(path)
    calls = s.dir / "writer-calls"
    (project / "scripts" / "alert-task.py").write_text(
        f"import sys\nopen({str(calls)!r}, 'a').write('x')\nsys.exit({writer_rc})\n")
    s.mark()
    code = s.background("env", f"PROJECT_DIR={project}", "bash", HERE / "tg_send.sh", ALARM,
                        "--вид", "служебное", "--task", "stand:trouble").returncode
    return code, len(calls.read_text()) if calls.is_file() else 0, queue(s)


@case("служебное с ключом на живой копии при установке: карточка заведена, владельцу ничего")
def hushed_live(s):
    was_live(s)
    return (0, 1, []), hushed_with_card(s, 0)


@case("БОЛЬНОЙ: служебное с ключом, карточка не завелась — весть ждёт конца установки")
def hushed_live_no_card(s):
    was_live(s)
    return (0, 1, [ALARM]), hushed_with_card(s, 1)


@case("служебное с ключом на новой копии: ни карточки, ни очереди")
def hushed_clean(s):
    return (0, 0, []), hushed_with_card(s, 0)


@case("прибор на живой копии при установке: в очередь не ложится")
def alarm_instrument(s):
    was_live(s)
    s.mark()
    done = s.background("env", "HARNESS_CHANNEL_MUTE=класс прибор", "bash", HERE / "tg_send.sh", ALARM, "--вид", "авария")
    return (0, []), (done.returncode, queue(s))


@case("канал: при установке весть не уходит владельцу и остаётся под капотом")
def channel_muted(s):
    s.mark()
    BotApi.sent.clear()
    done = s.background("bash", HERE / "tg_send.sh", "Сводка за сутки: работ нет", "--вид", "авария")
    hood = "Сводка за сутки" in s.journal("under-hood.jsonl")
    return (0, 0, True), (done.returncode, len(BotApi.sent), hood)


@case("канал: без установки та же весть уходит")
def channel_open(s):
    BotApi.sent.clear()
    done = s.background("bash", HERE / "tg_send.sh", "Сводка за сутки: работ нет", "--вид", "авария")
    return (0, 1), (done.returncode, len(BotApi.sent))


@case("канал: аварийная дверь тоже молчит, когда канал заглушён, и не говорит «доставлено»")
def emergency_muted(s):
    done = s.run("bash", HERE / "emergency-send.sh", "проба", HARNESS_CHANNEL_MUTE="проба",
                 PATH=fake_curl(s))
    return (3, False), (done.returncode, (s.dir / "curl-called").exists())


def fake_curl(s):
    tools = s.dir / "bin"
    tools.mkdir(exist_ok=True)
    (tools / "curl").write_text(f'#!/bin/sh\n: > "{s.dir}/curl-called"\nprintf \'{{"ok":true}}\'\n')
    (tools / "curl").chmod(0o755)
    return f"{tools}:{s.env['PATH']}"


def update_calls(folder, api, installing):
    project = Path(folder, "project")
    (project / "scripts").mkdir(parents=True)
    (project / "scripts" / "update.py").write_text(UPDATE_CORE, encoding="utf-8")
    (project / "scripts" / "tg_send.sh").write_text("#!/bin/sh\nexit 0\n")
    (project / "scripts" / "tg_send.sh").chmod(0o755)
    s = Stand(str(Path(folder, "root")), api, project)
    try:
        if installing:
            s.mark()
        s.background("bash", DEMONS / "update-watch.sh")
        return (project / "scripts" / "called").read_text(encoding="utf-8").split()
    finally:
        s.close()


@case("обновление: при установке и UPDATE_MODE=auto — только сверка")
def update_only_checks(s):
    return ["--сверить"], update_calls(s.dir / "u", s.env["TG_API_BASE"], True)


@case("обновление: без установки UPDATE_MODE=auto ставит, как раньше")
def update_installs(s):
    return ["--сверить", "--поставить"], update_calls(s.dir / "u", s.env["TG_API_BASE"], False)


@case("туннель: при установке не поднимается и при PANEL_TUNNEL=1")
def tunnel_waits(s):
    s.mark()
    binary = s.dir / "cloudflared"
    binary.write_text(f'#!/bin/sh\n: > "{s.dir}/tunnel-called"\n')
    binary.chmod(0o755)
    s.env.update(CLOUDFLARED_BIN=str(binary), PANEL_TUNNEL_METRICS="127.0.0.1:1", PANEL_TUNNEL_WAIT_SEC="1")
    done = s.background("bash", DEMONS / "panel-tunnel.sh")
    return (0, False), (done.returncode, (s.dir / "tunnel-called").exists())


def cron_window(s, armed_sec_ago, **env):
    """окно_cron_мин из sentinel.sh; аптайм стенда 1000 мин, каталог установки только что рождён."""
    text = (DEMONS / "sentinel.sh").read_text(encoding="utf-8")
    parts = [re.search(rf"^{name}\(\) \{{.*?^\}}$", text, re.M | re.S) for name in ("окно_cron_мин", "таймер_включён_мин")]
    uptime = float(Path("/proc/uptime").read_text().split()[0])
    since = int((uptime - armed_sec_ago) * 1e6) if armed_sec_ago is not None else 0
    script = "\n".join(
        [f'INSTALL_CONF="{s.dir}/install.conf"', "аптайм_мин() { echo 1000; }", "stat() { echo 1; }",
         f"systemctl() {{ echo {since}; }}"] + [m.group(0) for m in parts if m] + ["окно_cron_мин"])
    return s.run("bash", "-c", script, **env).stdout.strip()


@case("sentinel: установка шла дольше порога, таймер включён только что — окно от таймера")
def sentinel_after_install(s):
    return "2", cron_window(s, 150)


@case("sentinel: пока идёт установка, cron не судится")
def sentinel_installing(s):
    return "0", cron_window(s, 150000, HARNESS_INSTALLING="1")


@case("sentinel: таймера нет — окно прежнее, аптайм")
def sentinel_no_timer(s):
    return "1000", cron_window(s, None)


def consent(s, *extra, project=None):
    home = s.dir / "home"
    home.mkdir(exist_ok=True)
    project = project or s.dir / "project"
    Path(project).mkdir(exist_ok=True)
    done = s.run(sys.executable, HERE / "lib" / "claude_consent.py", "--дом", home, "--проект", project, *extra)
    return home, str(project), done.returncode


def read(path):
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}


@case("согласия: доверие своему каталогу и Bypass Permissions проставлены, вход не пропущен")
def consent_set(s):
    home, project, rc = consent(s)
    state, settings = read(home / ".claude.json"), read(home / ".claude" / "settings.json")
    return ((0, {project: {"hasTrustDialogAccepted": True}}, True, False),
            (rc, state.get("projects"), settings.get("skipDangerousModePermissionPrompt"),
             "hasCompletedOnboarding" in state))


@case("согласия: чужое в файлах и права цели, повтор ничего не переписывает")
def consent_keeps(s):
    home = s.dir / "home"
    (home / ".claude").mkdir(parents=True)
    state = home / ".claude.json"
    state.write_text(json.dumps({"oauthAccount": {"a": 1}, "projects": {"/x": {"hasTrustDialogAccepted": False}}}))
    state.chmod(0o600)
    (home / ".claude" / "settings.json").write_text('{"enabledPlugins": {"p": true}}')
    consent(s)
    once = (state.stat().st_mtime_ns, state.stat().st_ino)
    consent(s)
    data = read(state)
    return ((True, {"a": 1}, False, {"p": True}, 0o600),
            (once == (state.stat().st_mtime_ns, state.stat().st_ino), data.get("oauthAccount"),
             data["projects"]["/x"]["hasTrustDialogAccepted"],
             read(home / ".claude" / "settings.json").get("enabledPlugins"), state.stat().st_mode & 0o777))


@case("согласия: домашний каталог проектом не признаётся")
def consent_refuses_home(s):
    home, _, rc = consent(s, project=s.dir / "home")
    return (1, False), (rc, (home / ".claude.json").exists())


@case("согласия: битый ~/.claude.json не затирается")
def consent_broken(s):
    home = s.dir / "home"
    home.mkdir()
    (home / ".claude.json").write_text("{битый")
    _, _, rc = consent(s)
    return (1, "{битый"), (rc, (home / ".claude.json").read_text())


@case("согласия: с готовым ключом пропущен и выбор темы")
def consent_onboarded(s):
    home, _, _ = consent(s, "--знаком")
    state = read(home / ".claude.json")
    return (True, "dark"), (state.get("hasCompletedOnboarding"), state.get("theme"))


def carrier(s, cls, folder):
    """Где и с каким каналом носитель запустил claude: (каталог, причина глушения)."""
    trace = s.dir / "trace"
    claude = s.dir / "claude"
    claude.write_text(f'#!/bin/sh\nprintf "%s\\n%s" "$PWD" "$HARNESS_CHANNEL_MUTE" > "{trace}"\n')
    claude.chmod(0o755)
    builder = s.dir / "builder.py"
    builder.write_text('import sys\nopen(sys.argv[sys.argv.index("--в") + 1], "w").write("Метка сборки: x\\n")\n')
    alert = s.dir / "alert.py"
    alert.write_text("")
    subprocess.run(["bash", str(HERE / "claude-run.sh"), "--класс", cls, "-p", "x"], cwd=folder,
                   env={**s.env, "CLAUDE_BIN": str(claude), "SELF_PROMPT_PY": str(builder),
                        "HARNESS_ALERT_TASK": str(alert), "CLAUDE_CODE_OAUTH_TOKEN": "x"},
                   stdin=subprocess.DEVNULL, capture_output=True, timeout=300)
    where, _, mute = trace.read_text().partition("\n")
    return where, mute


@case("прибор: из каталога харнеса уходит в пустой каталог, канал заглушён")
def instrument_leaves_project(s):
    where, mute = carrier(s, "прибор", ROOT / "scripts")
    return (str(s.log / "self-prompt" / "empty"), "класс прибор"), (where, mute)


@case("прибор: свой каталог вызывающего вне харнеса не меняется")
def instrument_keeps_own_dir(s):
    return (str(s.dir), "класс прибор"), carrier(s, "прибор", s.dir)


@case("смена и демоны: каталог и канал прежние")
def shift_untouched(s):
    return (str(ROOT / "scripts"), ""), carrier(s, "оркестратор", ROOT / "scripts")


@case("смена, поднятая сторожем во время установки, не наследует глушение канала")
def shift_not_muted(s):
    s.env.update(HARNESS_CHANNEL_MUTE="идёт установка", HARNESS_INSTALLING="1")
    return "", carrier(s, "оркестратор", s.dir)[1]


@case("код панели: владельцу ушёл целиком, в tg_out.jsonl — маской")
def panel_code_masked(s):
    BotApi.sent.clear()
    s.run("bash", HERE / "tg_send.sh", f"Запасной код входа в панель: {CODE}", "--вид", "ответ")
    row = s.journal("tg_out.jsonl")
    return ((True, True, False),
            (any(CODE in body for body in BotApi.sent), "Запасной код входа в панель" in row, CODE in row))


@case("код панели: при заглушённом канале под капотом — тоже маской")
def panel_code_masked_hood(s):
    s.run("bash", HERE / "tg_send.sh", f"Запасной код входа в панель: {CODE.lower()}", HARNESS_CHANNEL_MUTE="проба")
    row = s.journal("under-hood.jsonl")
    return (True, False), ("Запасной код входа в панель" in row, CODE.lower() in row)


def account_door(s, expected=""):
    """account-switch.py с подставным живым вызовом.

    Ключ BAD… не принят, ELSE… — чужая организация, SIG<имя>… во время вызова шлёт сигнал
    установщику, прочие — организация ORG."""
    s.conf.write_text(f'A="1"\nLOGIN_EXPECTED_ORG="{expected}"\n')
    (s.dir / "account").mkdir()
    runner = s.dir / "door.py"
    runner.write_text(
        "import importlib.util, os, signal, sys\n"
        f"spec = importlib.util.spec_from_file_location('door', {str(HERE / 'account-switch.py')!r})\n"
        "door = importlib.util.module_from_spec(spec); spec.loader.exec_module(door)\n"
        "def access(key, *a, **k):\n"
        "    if key.startswith('SIG'):\n"
        "        os.kill(int(os.environ['INSTALLER']), getattr(signal, key.split('-')[0]))\n"
        f"    org = {{'BAD': '', 'ELSE': {OTHER_ORG!r}}}.get(key.split('-')[0], {ORG!r})\n"
        "    return {'орг': org, 'повод': 'HTTP 401', 'статус': 'allowed', 'код': 200}\n"
        "door._сторож().доступ = access\n"
        "sys.exit(door.главная())\n", encoding="utf-8")
    return runner


def add_profile(s, expected, *extra):
    """--профиль-добавить: (код, LOGIN_EXPECTED_ORG, профили)."""
    runner = account_door(s, expected)
    (s.state / "secrets" / "account-key-1").write_text(secrets.token_hex(16))
    done = s.run(sys.executable, runner, "--профиль-добавить", "key-1", "--подпись", "Ключ 1",
                 "--ключ", "account-key-1", *extra, HARNESS_ACCOUNT_DIR=str(s.dir / "account"), PANEL_NO_SUDO="1")
    found = re.search(r'^LOGIN_EXPECTED_ORG="(.*)"$', s.conf.read_text(), re.M)
    return done.returncode, found and found.group(1), len(read(s.dir / "account" / "profiles.json").get("профили", []))


@case("готовый ключ: список организаций пуст, слово владельца есть — профиль заведён, организация записана")
def key_first(s):
    return (0, ORG, 1), add_profile(s, "", "--орг-владельца")


@case("готовый ключ: вторая организация дописана к списку, первая цела")
def key_second(s):
    return (0, f"{OTHER_ORG} {ORG}", 1), add_profile(s, OTHER_ORG, "--орг-владельца")


@case("готовый ключ: без слова владельца чужая организация отвергнута, список не тронут")
def key_foreign(s):
    return (1, OTHER_ORG, 0), add_profile(s, OTHER_ORG, "--орг", ORG)


class Skip(Exception):
    """Предмета случая на этой машине нет."""


def installer_function():
    """завести_готовые_ключи: из заплаты задачи, без неё — из USTANOVIT.sh пакета.

    У копии каталога задачи нет, а пакет может лежать без установщика: тогда случай пропущен."""
    patches = sorted((ROOT / ".tasks").glob("*/USTANOVIT-clean-install.patch"))
    starter = Path(os.environ.get("HARNESS_STARTER") or "/home/user/starter/STARTER-PACKAGE")
    for path in (*patches, ROOT / "USTANOVIT.sh", starter / "USTANOVIT.sh"):
        if not path.is_file():
            continue
        text = path.read_text(encoding="utf-8")
        if path in patches:
            text = "\n".join(line[1:] for line in text.splitlines() if line.startswith("+"))
        found = re.search(r"^завести_готовые_ключи\(\) \{.*?^\}$", text, re.M | re.S)
        if found:
            return found.group(0)
    raise Skip("нет ни заплаты, ни USTANOVIT.sh с этой функцией")


def install_keys(s, *keys):
    """завести_готовые_ключи на стенде: (READY_KEYS, отказы, вывод целиком).

    Каталог секретов открыт на запись, только пока команду исполняет агент: шаг, который root
    сделал сам, здесь не удаётся."""
    body = installer_function()
    files = []
    for number, key in enumerate(keys):
        files.append(s.dir / f"OWNER-FILE-{number}")
        files[-1].write_text(key + "\n")
    script = (f'DRY=0; AGENT_USER=$(id -un); SECRETS_DIR="{s.state}/secrets"; PROJECT_DIR="{ROOT}"\n'
              'FAILED_LIST=(); DONE_LIST=(); скажи() { echo "$*"; }\n'
              # HUP установщик глушит до первого шага (обрыв SSH)
              "export INSTALLER=$$; trap '' HUP\n"
              # sudo -H -u <агент> python3 <дверь> доводы → та же дверь с подставным вызовом
              f'sudo() {{ shift 5; as_agent python3 "{s.dir}/door.py" "$@"; }}\n'
              'запуск_от_агента() { shift; as_agent "$@"; }\n'
              # подоболочка: ловушка сигнала сработает уже при закрытом каталоге
              'as_agent() ( chmod 700 "$SECRETS_DIR"; "$@"; rc=$?; chmod 500 "$SECRETS_DIR"; exit $rc )\n'
              f'chmod 500 "$SECRETS_DIR"\n{body}\nзавести_готовые_ключи\n'
              'printf "ОТКАЗ %s\\n" "${FAILED_LIST[@]}"; echo "READY=$READY_KEYS"')
    done = s.run("bash", "-c", script, ACCOUNT_KEY_FILES=" ".join(map(str, files)),
                 HARNESS_ACCOUNT_DIR=str(s.dir / "account"), PANEL_NO_SUDO="1")
    (s.state / "secrets").chmod(0o700)
    out = done.stdout + done.stderr
    ready = re.search(r"READY=(\d)", out)
    return ready and ready.group(1), re.findall(r"^ОТКАЗ (.+)$", out, re.M), out


def key_files(s):
    return {path.name: (path.read_text().strip(), oct(path.stat().st_mode & 0o777))
            for path in sorted((s.state / "secrets").iterdir()) if "account-key" in path.name}


@case("ключ установщика: принят — лежит с правами 600, временного файла не осталось")
def keys_new(s):
    account_door(s)
    ready, refused, _ = install_keys(s, "GOOD-ONE")
    return ("1", [], {"account-key-1": ("GOOD-ONE", "0o600")}), (ready, refused, key_files(s))


@case("ключ установщика: повтор с тем же ключом ничего не меняет и отказом не считается")
def keys_same(s):
    account_door(s)
    install_keys(s, "GOOD-ONE")
    ready, refused, _ = install_keys(s, "GOOD-ONE")
    return ("1", [], {"account-key-1": ("GOOD-ONE", "0o600")}), (ready, refused, key_files(s))


@case("ключ установщика: повтор с другим ключом не трогает прежний и назван в отказах без значения и имени")
def keys_foreign(s):
    account_door(s)
    install_keys(s, "GOOD-ONE")
    _, refused, out = install_keys(s, "NEW-FOREIGN")
    return ((1, True, False, {"account-key-1": ("GOOD-ONE", "0o600")}),
            (len(refused), "другим ключом" in "".join(refused), "FOREIGN" in out or "OWNER-FILE" in out, key_files(s)))


@case("ключ установщика: файл ключа без профиля с другим содержимым не тронут")
def keys_orphan(s):
    account_door(s)
    (s.state / "secrets" / "account-key-1").write_text("OLD-KEY")
    (s.state / "secrets" / "account-key-1").chmod(0o600)
    ready, refused, _ = install_keys(s, "GOOD-ONE")
    return ("0", 1, {"account-key-1": ("OLD-KEY", "0o600")}), (ready, len(refused), key_files(s))


@case("ключ установщика: не принятый живым вызовом на место не ложится")
def keys_bad(s):
    account_door(s)
    ready, refused, _ = install_keys(s, "BAD-KEY")
    return ("0", 1, {}), (ready, len(refused), key_files(s))


def keys_lost(s, damage, key):
    """Профиль key-1 заведён, запуск — login, файл ключа испорчен damage, затем повтор с key."""
    account_door(s)
    install_keys(s, "GOOD-ONE")
    state = s.dir / "account" / "state.json"
    state.write_text(json.dumps({**read(state), "запуск": "login"}))
    damage(s.state / "secrets" / "account-key-1")
    ready, refused, _ = install_keys(s, key)
    mark = read(s.dir / "account" / "profiles.json")["профили"][0]["отпечаток"]
    return ready, len(refused), key_files(s), read(state)["запуск"], mark == hashlib.sha256(key.encode()).hexdigest()[:8]


@case("ключ установщика: файл ключа профиля пропал — принятый ключ возвращён, запуск не переключён")
def keys_restored(s):
    return (("1", 0, {"account-key-1": ("GOOD-TWO", "0o600")}, "login", True),
            keys_lost(s, Path.unlink, "GOOD-TWO"))


@case("ключ установщика: файл ключа профиля пуст — принятый ключ возвращён")
def keys_restored_empty(s):
    return (("1", 0, {"account-key-1": ("GOOD-TWO", "0o600")}, "login", True),
            keys_lost(s, lambda path: path.write_text("\n"), "GOOD-TWO"))


@case("ключ установщика: файл пропал, а новый ключ чужой организации — отказ, «готово» не сказано")
def keys_restored_foreign_org(s):
    return ("0", 1, {}, "login", False), keys_lost(s, Path.unlink, "ELSE-KEY")


@case("ключ установщика: TERM, INT и HUP во время живого вызова временного файла не оставляют")
def keys_interrupted(s):
    account_door(s)
    left = []
    for name in ("SIGTERM", "SIGINT", "SIGHUP"):
        install_keys(s, f"{name}-KEY")
        left += [file for file in key_files(s) if file.endswith(".new")]
        (s.state / "secrets" / ".account-key-1.new").unlink(missing_ok=True)
    return [], left


def login_module(s):
    spec = importlib.util.spec_from_file_location("login_expiry", HERE / "check-login-expiry.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.СЛЕД_ВХОДА = str(s.dir / "login-trace.json")
    module.старт_процесса = lambda pid: 1000.0
    return module


def login_file(s, data, mtime):
    path = s.dir / "credentials.json"
    path.write_text(json.dumps(data))
    os.utime(path, (mtime, mtime))
    return str(path)


@case("вход: в файле только ключи плагина (mcpOAuth) — входа после старта не было")
def login_plugin_only(s):
    module = login_module(s)
    return False, module.вход_после_старта(1, login_file(s, {"mcpOAuth": {"a": 1}}, 2000))


@case("вход: плагин переписал файл, раздел claudeAiOauth прежний — входа после старта не было")
def login_plugin_write(s):
    module, login = login_module(s), {"accessToken": "a"}
    module.вход_после_старта(1, login_file(s, {"claudeAiOauth": login}, 500))
    return False, module.вход_после_старта(1, login_file(s, {"claudeAiOauth": login, "mcpOAuth": {}}, 2000))


@case("вход: раздел claudeAiOauth сменился после старта — замечено, и следующий прогон это помнит")
def login_changed(s):
    module = login_module(s)
    module.вход_после_старта(1, login_file(s, {"claudeAiOauth": {"accessToken": "a"}}, 500))
    path = login_file(s, {"claudeAiOauth": {"accessToken": "b"}}, 2000)
    return (True, True), (module.вход_после_старта(1, path), module.вход_после_старта(1, path))


@case("вход: /login нет, в обороте ключ профиля — срок входа не тревога; истёкший /login красный")
def login_profile_key(s):
    import datetime
    module, profile = login_module(s), {"имя": "alpha", "орг": ORG}
    now = datetime.datetime(2026, 12, 22)
    past = (now - datetime.timedelta(hours=1),) * 2
    return (0, 2, 1), (module.вердикт(None, now, профиль=profile)[0], module.вердикт(None, now)[0],
                       module.вердикт(past, now, профиль=profile)[0])


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("name", nargs="?", default="")
    wanted = parser.parse_args().name
    server = HTTPServer(("127.0.0.1", 0), BotApi)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    api, failed, total, skipped = f"http://127.0.0.1:{server.server_port}", 0, 0, 0
    for name, fn in CASES:
        if wanted not in name:
            continue
        total += 1
        with tempfile.TemporaryDirectory(prefix="proba-quiet-") as folder:
            stand = Stand(folder, api)
            try:
                want, got = fn(stand)
            except Skip as reason:
                skipped += 1
                print(f"  пропуск {name}: {reason}")
                continue
            except Exception as err:  # noqa: BLE001 — кода ещё нет: случай красный, не падение
                want, got = "без ошибки", f"{type(err).__name__}: {err}"
            finally:
                stand.close()
        ok = want == got
        failed += not ok
        print(f"  {'ок   ' if ok else 'ПЛОХО'} {name}" + ("" if ok else f": ждали {want!r}, получили {got!r}"))
    print(f"ИТОГ: {total - failed - skipped}/{total}" + (f", пропущено {skipped}" if skipped else ""))
    return 1 if failed or not total else 0


if __name__ == "__main__":
    sys.exit(main())
