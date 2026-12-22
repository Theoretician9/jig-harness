#!/usr/bin/env python3
"""Проба: дверь автоперехода судит аккаунт смены и его лимит ЖИВЫМ ответом, а не записью.

Инцидент 10.12.2026 12:54: смена упёрлась в недельный лимит аккаунта X — её
ключ окружения (CLAUDE_CODE_OAUTH_TOKEN, старше /login). Файл входа /login к тому
времени был переписан входом sample-34 после старта смены, и дверь (account-switch.py
--авто) приняла новизну файла за «/login внутри сессии»: живой вызов ключом /login
ответил «allowed», дверь записала откуда=sample-34, статусы {sample-34: allowed} и вернула 1 —
30 минут простоя до кнопки владельца.

Случаи:
  И   — инцидент: ключ окружения X в лимите, файл входа переписан другим (свободным)
        аккаунтом → смена названа X, переход на свободный профиль.
  В   — обратный: ключ окружения свободен, а «/login» в сессии вошёл аккаунтом,
        которому живой ответ отказал → смена названа по организации входа.
  З   — записи «лимиты» старше суток (ACCOUNT_LIMIT_FRESH_HOURS) не доказывают ни
        «свободен», ни «в лимите»: кандидат с такой записью опрашивается живьём, и
        его запись заменяется свежим замером.
  О   — подписка аккаунта смены отказала в доступе (403, неоплата): --в-лимите = 0,
        --авто переходит на следующий свободный.
  Н   — кандидату подписка отказала (403 с организацией, неоплата): целью не станет, и
        «все в лимите» он не прячет — это не «судить нечем». 403 без организации — сеть, «неясно».
  А   — аварийная ручка владельца (--аварийно <имя>): выбор с пометкой «аварийно»,
        по которой сторож меняет сессию без передачи дел.

Стенд свой: временный каталог, свой сервер tmux (-L), подставной `claude` в панели
(держит в окружении фиктивный ключ), подставной API на 127.0.0.1 (дверь
ANTHROPIC_ORG_URL), подставные сторож и канал. Боевые ключи, state и канал не
трогаются. Дверь мутаций: ACCOUNT_SWITCH_UNDER_TEST — путь к копии двери.

    python3 scripts/test_account_auto_live_limit.py
Код возврата: 0 — все случаи прошли, 1 — есть упавший.
"""
import datetime
import hashlib
import http.server
import json
import os
import secrets
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
DOOR = Path(os.environ.get("ACCOUNT_SWITCH_UNDER_TEST") or HERE / "account-switch.py")
SESSION = "acct-live-proba"
DAY = 86400

провалы: list = []
всего = 0


def check(имя: str, ожидалось, получено) -> None:
    global всего
    всего += 1
    if ожидалось == получено:
        print(f"  ОК    {имя}")
    else:
        провалы.append(имя)
        print(f"  ПРОВАЛ {имя}\n        ожидалось: {ожидалось!r}\n        получено:  {получено!r}")


def sha(ключ: str) -> str:
    return hashlib.sha256(ключ.encode()).hexdigest()


def iso(сдвиг_с: float = 0) -> str:
    return (datetime.datetime.now().astimezone() + datetime.timedelta(seconds=сдвиг_с)).isoformat(timespec="seconds")


class Api:
    """Подставной API: Bearer → ответ из карты (организация и заголовки лимита)."""
    ШАПКИ = (("status", "статус"), ("representative-claim", "окно"), ("reset", "сброс"),
             ("5h-utilization", "ут5"), ("7d-utilization", "ут7"))

    def __init__(self):
        self.карта: dict = {}
        self.вызовы: list = []
        api = self

        class H(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                self.rfile.read(int(self.headers.get("Content-Length") or 0))
                ключ = (self.headers.get("Authorization") or "").removeprefix("Bearer ").strip()
                a = api.карта.get(sha(ключ), {})
                api.вызовы.append(sha(ключ))
                код = int(a.get("код") or (200 if a.get("орг") else 401))
                self.send_response(код)
                if a.get("орг"):
                    self.send_header("anthropic-organization-id", a["орг"])
                for имя, поле in Api.ШАПКИ:
                    if a.get(поле) not in (None, ""):
                        self.send_header(f"anthropic-ratelimit-unified-{имя}", str(a[поле]))
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(b"{}")

            def log_message(self, *_):
                pass
        self.сервер = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.сервер.serve_forever, daemon=True).start()

    @property
    def адрес(self) -> str:
        return f"http://127.0.0.1:{self.сервер.server_address[1]}/v1/messages"


class Стенд:
    def __init__(self, корень: Path, api: Api):
        self.S, self.api = корень, api
        for d in ("bin", "home", "log", "state", "secrets", "acc", "out", "panel", "tmux", "tmux-bin"):
            (корень / d).mkdir()
        self.сокет = f"acct-live-{os.getpid()}"
        self.tmux = shutil.which("tmux")
        обёртка = корень / "tmux-bin" / "tmux"
        обёртка.write_text(f'#!/bin/sh\nexec "{self.tmux}" -L "{self.сокет}" "$@"\n')
        обёртка.chmod(0o755)
        # Подставной claude: только держит своё окружение, пока цел стенд.
        claude = корень / "bin" / "claude"
        claude.write_text('#!/bin/sh\nwhile [ -e "$0" ]; do sleep 1; done\n')
        claude.chmod(0o755)
        сторож = корень / "bin" / "warden.sh"
        сторож.write_text(f'#!/bin/sh\nprintf "%s\\n" "$*" >> "{корень}/out/warden.log"\n')
        канал = корень / "bin" / "tg_send.sh"
        канал.write_text(f'#!/bin/sh\nprintf "%s\\n" "$*" >> "{корень}/out/tg.log"\n')
        (корень / "home" / "install.conf").write_text("")
        self.ключи = {имя: f"proba-klyuch-{имя}-{secrets.token_hex(8)}"
                      for имя in ("iat", "sample-34", "old", "spare", "vhod")}
        self.орг = {имя: f"0rg-{имя}-{secrets.token_hex(4)}" for имя in ("iat", "sample-34", "old", "spare")}
        (корень / "home" / "harness.conf").write_text(
            f'TMUX_SESSION="{SESSION}"\nLOGIN_EXPECTED_ORG="{" ".join(self.орг.values())}"\n'
            'ACCOUNT_LIMIT_FRESH_HOURS="24"\n')
        профили = []
        for имя in ("iat", "sample-34", "old", "spare"):
            файл = корень / "secrets" / f"claude-oauth-{имя}"
            файл.write_text(self.ключи[имя])
            файл.chmod(0o600)
            профили.append({"имя": имя, "подпись": имя.upper(), "орг": self.орг[имя], "почта": "",
                            "ключ": файл.name, "отпечаток": sha(self.ключи[имя])[:8]})
        (корень / "acc" / "profiles.json").write_text(json.dumps({"профили": профили}, ensure_ascii=False))
        self.env = {k: v for k, v in os.environ.items()
                    if k not in ("TMUX", "TMUX_PANE", "CLAUDE_CODE_OAUTH_TOKEN", "PROJECT_DIR", "INSTALL_CONF")}
        self.env.update({
            "LC_ALL": "C.UTF-8", "HOME": str(корень / "home"),
            "HARNESS_HOME": str(корень / "home"), "HARNESS_CONF": str(корень / "home" / "harness.conf"),
            "HARNESS_INSTALL_CONF": str(корень / "home" / "install.conf"),
            "LOG_DIR": str(корень / "log"), "STATE_DIR": str(корень / "state"),
            "SECRETS_DIR": str(корень / "secrets"), "HARNESS_ACCOUNT_DIR": str(корень / "acc"),
            "CLAUDE_CREDENTIALS": str(корень / "home" / "credentials.json"),
            "ANTHROPIC_ORG_URL": api.адрес, "LOGIN_ORG_TIMEOUT": "5",
            "TG_SEND": str(канал), "ACCOUNT_WARDEN": str(сторож),
            "HARNESS_PANEL_STATE": str(корень / "panel"), "TMUX_TMPDIR": str(корень / "tmux"),
            "PATH": f"{корень / 'tmux-bin'}:{os.environ.get('PATH', '/usr/bin:/bin')}",
        })

    def смена(self, ключ_окружения: str, ключ_входа: str) -> None:
        """Панель со «сменой» на ключе окружения; затем файл входа переписан ПОСЛЕ её старта."""
        subprocess.run(["tmux", "kill-session", "-t", SESSION], env=self.env, capture_output=True, check=False)
        subprocess.run(["tmux", "new-session", "-d", "-s", SESSION, "-e",
                        f"CLAUDE_CODE_OAUTH_TOKEN={ключ_окружения}", str(self.S / "bin" / "claude")],
                       env=self.env, check=True)
        for _ in range(50):
            pid = subprocess.run(["tmux", "list-panes", "-t", SESSION, "-F", "#{pane_pid}"], env=self.env,
                                 capture_output=True, text=True, check=False).stdout.strip()
            if pid.isdigit() and ключ_окружения.encode() in Path(f"/proc/{pid}/environ").read_bytes():
                break
            time.sleep(0.1)
        else:
            raise SystemExit("стенд: смена в панели не поднялась с ключом окружения")
        вход = self.S / "home" / "credentials.json"
        вход.write_text(json.dumps({"claudeAiOauth": {"accessToken": ключ_входа}}))
        будущее = time.time() + 5
        os.utime(вход, (будущее, будущее))

    def состояние(self, лимиты: dict) -> None:
        (self.S / "acc" / "state.json").write_text(json.dumps(
            {"запуск": "iat", "идёт": "iat", "переключения": [], "лимиты": лимиты}, ensure_ascii=False))
        for журнал in ("warden.log", "tg.log"):
            (self.S / "out" / журнал).write_text("")
        self.api.вызовы.clear()

    def дверь(self, *доводы: str) -> tuple:
        р = subprocess.run([sys.executable, str(DOOR), *(доводы or ("--авто", "--от", "смена"))], env=self.env,
                           capture_output=True, text=True, timeout=120, cwd=str(self.S / "out"))
        return р.returncode, р.stdout.strip(), р.stderr.strip()

    def state(self) -> dict:
        return json.loads((self.S / "acc" / "state.json").read_text())

    def будили(self) -> list:
        return (self.S / "out" / "warden.log").read_text().splitlines()

    def снести(self) -> None:
        subprocess.run([self.tmux, "-L", self.сокет, "kill-server"], capture_output=True, check=False)


def ответ(стенд: Стенд, имя: str, статус: str, сброс: int = 0, окно: str = "", ут: float = 0.0) -> dict:
    return {"орг": стенд.орг[имя], "статус": статус, "сброс": сброс or "", "окно": окно,
            "ут5": ут, "ут7": ут, "код": 429 if статус == "rejected" else 200}


def случай_инцидент(с: Стенд) -> None:
    print("── И: ключ окружения в лимите, файл входа переписан свободным аккаунтом (10.12 12:54)")
    сейчас = int(time.time())
    сброс_iat, сброс_old = сейчас + 3 * DAY, сейчас + 7200
    к = с.ключи
    с.api.карта = {
        sha(к["iat"]): ответ(с, "iat", "rejected", сброс_iat, "seven_day"),
        sha(к["vhod"]): ответ(с, "sample-34", "allowed", ут=0.2),     # /login переписан входом sample-34
        sha(к["sample-34"]): ответ(с, "sample-34", "allowed", ут=0.5),
        sha(к["old"]): ответ(с, "old", "rejected", сброс_old, "five_hour"),
        sha(к["spare"]): ответ(с, "spare", "allowed", ут=0.1),
    }
    с.состояние({
        # Записи трёхдневной давности: old «свободен» по записи (сброс прошёл), spare «в лимите».
        "old": {"сброс": сейчас - 3600, "окно": "five_hour", "когда": iso(-3 * DAY)},
        "spare": {"сброс": сейчас + 3 * DAY, "окно": "seven_day", "когда": iso(-3 * DAY)},
    })
    с.смена(к["iat"], к["vhod"])
    код, вывод, ошибки = с.дверь()
    стат = с.state()
    пер = стат.get("переключение") or {}
    лим = стат.get("лимиты") or {}
    check("И-1 дверь начала переход: код 0", 0, код)
    check("И-2 откуда — аккаунт ключа окружения (iat), а не аккаунт файла входа", "iat", пер.get("откуда"))
    check("И-3 ключ окружения судит живой вызов: iat опрошен", True, sha(к["iat"]) in с.api.вызовы)
    check("И-4 лимиты[iat] — сброс из живого ответа", сброс_iat, (лим.get("iat") or {}).get("сброс"))
    check("З-1 old: запись «сброс прошёл» трёхдневной давности не принята за «свободен» — опрошен, свежий замер",
          (True, сброс_old), (sha(к["old"]) in с.api.вызовы, (лим.get("old") or {}).get("сброс")))
    check("З-2 spare: запись «в лимите» трёхдневной давности не держит — опрошен живьём и выбран",
          (True, "spare", "spare"), (sha(к["spare"]) in с.api.вызовы, пер.get("куда"), вывод))
    check("З-3 лимиты[spare] заменены свежим замером «свободен» (сброс 0, когда — сейчас)",
          (0, True), ((лим.get("spare") or {}).get("сброс"),
                      abs(time.time() - datetime.datetime.fromisoformat(
                          (лим.get("spare") or {}).get("когда") or iso(-DAY)).timestamp()) < 120))
    check("И-5 запуск = цель, сторож разбужен один раз", ("spare", ["--account-switch"]),
          (стат.get("запуск"), с.будили()))
    if код != 0:
        print(f"        stderr двери: {ошибки[-300:]}")


def случай_вход_в_сессии(с: Стенд) -> None:
    print("── В: ключ окружения свободен, «/login» в сессии вошёл аккаунтом в лимите")
    сейчас = int(time.time())
    сброс = сейчас + 2 * DAY
    к = с.ключи
    с.api.карта = {
        sha(к["iat"]): ответ(с, "iat", "allowed", ут=0.3),
        sha(к["vhod"]): ответ(с, "old", "rejected", сброс, "seven_day"),   # /login в сессии — аккаунт old
        sha(к["sample-34"]): ответ(с, "sample-34", "allowed", ут=0.5),
        sha(к["old"]): ответ(с, "old", "rejected", сброс, "seven_day"),
        sha(к["spare"]): ответ(с, "spare", "allowed", ут=0.9),
    }
    с.состояние({})
    с.смена(к["iat"], к["vhod"])
    код, вывод, ошибки = с.дверь()
    пер = с.state().get("переключение") or {}
    check("В-1 дверь начала переход: код 0", 0, код)
    check("В-2 откуда — аккаунт, которому живой ответ отказал (old по организации входа)", "old", пер.get("откуда"))
    check("В-3 цель — свободный профиль, не old", True, bool(вывод) and вывод != "old" and пер.get("куда") == вывод)
    if код != 0:
        print(f"        stderr двери: {ошибки[-300:]}")


def случай_отказ_доступа(с: Стенд) -> None:
    print("── О: подписка аккаунта смены отказала в доступе (403, неоплата) — переход на следующий")
    к = с.ключи
    отказ = {"орг": с.орг["iat"], "статус": "", "код": 403}
    с.api.карта = {
        sha(к["iat"]): отказ,
        sha(к["vhod"]): отказ,
        sha(к["sample-34"]): ответ(с, "sample-34", "allowed", ут=0.2),
        sha(к["old"]): {"орг": "", "код": 403},
        sha(к["spare"]): ответ(с, "spare", "allowed", ут=0.9),
    }
    с.состояние({})
    с.смена(к["iat"], к["iat"])
    код_лимита, _, _ = с.дверь("--в-лимите")
    check("О-1 --в-лимите: ключ смены, которому подписка отказала, работать не может — код 0", 0, код_лимита)
    код, вывод, ошибки = с.дверь()
    стат = с.state()
    пер = стат.get("переключение") or {}
    check("О-2 --авто при отказе доступа начинает переход: код 0", 0, код)
    check("О-3 откуда iat, куда sample-34 (old отказан, spare загружен сильнее)", ("iat", "sample-34", "sample-34"),
          (пер.get("откуда"), пер.get("куда"), вывод))
    check("О-4 причина называет отказ доступа", True, "отказ" in (пер.get("причина") or ""))
    check("О-5 отказ — не лимит: записи лимита iat без часа сброса нет", None, (стат.get("лимиты") or {}).get("iat"))
    check("О-6 сторож разбужен", ["--account-switch"], с.будили())
    if код != 0:
        print(f"        stderr двери: {ошибки[-300:]}")


def случай_неоплаченный_кандидат(с: Стенд) -> None:
    print("── Н: неоплаченный кандидат — не свободен и не «неясно»")
    сброс = int(time.time()) + DAY
    к = с.ключи
    с.api.карта = {
        sha(к["iat"]): ответ(с, "iat", "rejected", сброс, "seven_day"),
        sha(к["sample-34"]): {"орг": с.орг["sample-34"], "статус": "", "код": 403},
        sha(к["old"]): ответ(с, "old", "rejected", сброс, "seven_day"),
        sha(к["spare"]): ответ(с, "spare", "rejected", сброс, "seven_day"),
    }
    с.состояние({})
    с.смена(к["iat"], к["iat"])
    код, _, ошибки = с.дверь()
    check("Н-1 перехода на неоплаченный нет", None, с.state().get("переключение"))
    check("Н-2 остальные в лимите — код 4 «все в лимите», а не 2 «судить нечем»", 4, код)
    код, _, _ = с.дверь("--хочу", "sample-34")
    check("Н-3 выбор неоплаченного владельцем отклонён: код 1, переключения нет", (1, None),
          (код, с.state().get("переключение")))
    if код not in (0, 1):
        print(f"        stderr двери: {ошибки[-300:]}")
    с.api.карта[sha(к["sample-34"])] = {"орг": "", "код": 403}
    с.состояние({})
    код, _, _ = с.дверь()
    check("Н-4 403 без организации (прокси, регион) — «неясно»: код 2, а не 4 с молчанием до сброса", 2, код)


def случай_аварийно(с: Стенд) -> None:
    print("── А: аварийная ручка владельца — переход без передачи дел")
    к = с.ключи
    с.api.карта = {
        sha(к["iat"]): ответ(с, "iat", "allowed", ут=0.3),
        sha(к["sample-34"]): ответ(с, "sample-34", "allowed", ут=0.2),
        sha(к["old"]): {"орг": "", "код": 403},
        sha(к["spare"]): ответ(с, "spare", "allowed", ут=0.1),
    }
    с.состояние({})
    с.смена(к["iat"], к["iat"])
    код, вывод, ошибки = с.дверь("--аварийно", "sample-34")
    стат = с.state()
    пер = стат.get("переключение") or {}
    check("А-1 --аварийно sample-34: код 0", 0, код)
    check("А-2 переключение iat → sample-34 с пометкой «аварийно»", ("iat", "sample-34", True),
          (пер.get("откуда"), пер.get("куда"), пер.get("аварийно")))
    check("А-3 запуск = sample-34, сторож разбужен один раз", ("sample-34", ["--account-switch"]), (стат.get("запуск"), с.будили()))
    check("А-4 журнал переключений: запись «аварийно»", "аварийно",
          ((стат.get("переключения") or [{}])[-1]).get("что"))
    с.состояние({})
    код, _, _ = с.дверь("--аварийно", "old")
    check("А-5 цель, которой подписка отказала, не принимается: код 1, переключения нет", (1, None),
          (код, с.state().get("переключение")))
    if код not in (0, 1):
        print(f"        stderr двери: {ошибки[-300:]}")


def main() -> int:
    if not DOOR.is_file():
        print(f"нет двери: {DOOR}")
        return 1
    if not shutil.which("tmux"):
        print("нет tmux — стенд не поднять")
        return 1
    api = Api()
    корень = Path(tempfile.mkdtemp(prefix="acct-live-"))
    с = Стенд(корень, api)
    try:
        случай_инцидент(с)
        случай_вход_в_сессии(с)
        случай_отказ_доступа(с)
        случай_неоплаченный_кандидат(с)
        случай_аварийно(с)
    finally:
        с.снести()
        api.сервер.shutdown()
        shutil.rmtree(корень, ignore_errors=True)
    print(f"итог: {всего - len(провалы)} из {всего}" + (f"; упали: {', '.join(провалы)}" if провалы else ""))
    return 1 if провалы or not всего else 0


if __name__ == "__main__":
    sys.exit(main())
