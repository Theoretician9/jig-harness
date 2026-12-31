#!/usr/bin/env python3
"""Проба цены отправки: обычное сообщение владельцу — не больше 2 с процессора.

Зачем. Разбор карты в мегабайты на каждое сообщение растягивает отправку на минуты, и
владелец спрашивает «почему мне не отвечаешь».

Стенд свой: паспорт, журналы, ключ, карта из 1500 карточек настоящего размера и
подставной Bot API на локальном порту; живой канал не тронут. Мерка — процессорное время
двери со всеми потомками, лучшее из нескольких: чужая нагрузка его только завышает.
Вторая половина — метка «хакатон» на той же карте: ускорение не меняет суд.

Прогон: python3 scripts/test_tg_send_price.py [--случай цена|метка]
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import parse_qs

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts" / "lib"))
from selftest_cases import Cases  # noqa: E402

CPU_LIMIT = 2.0
TRIES = 8
CARDS = 1500
MAP_BYTES = 2_700_000
MARK = "хакатон · работает, не продакшн"
PLAIN = "Проверка пути отправки: всё в порядке, работа идёт."


class Api(BaseHTTPRequestHandler):
    texts: list = []

    def do_POST(self):
        body = self.rfile.read(int(self.headers["Content-Length"])).decode()
        self.texts.append(parse_qs(body)["text"][0])
        answer = b'{"ok":true,"result":{"message_id":7}}'
        self.send_response(200)
        self.send_header("Content-Length", str(len(answer)))
        self.end_headers()
        self.wfile.write(answer)

    def log_message(self, *_):
        pass


def map_text(special: list) -> str:
    """Карта: особые карточки (id, статус, уровень) и обычные закрытые до полного размера."""
    filler = "Обычная карточка: что сделано, чем проверено и что осталось. "
    filler *= MAP_BYTES // CARDS // len(filler.encode()) + 1
    rows = [*special, *((f"hr.card-{n}", "done", "обычная") for n in range(CARDS - len(special)))]
    cards = "".join(
        f'      - id: {name}\n        status: {status}\n        title: "Задача {n}"\n'
        f"        summary: >-\n          {filler}\n"
        f"        глубина: {{ уровень: {level}, характер: починка, кем: смена }}\n"
        for n, (name, status, level) in enumerate(rows))
    return f'version: 1\nlines:\n  - id: core\n    name: "Ядро"\n    tasks:\n{cards}'


class Stand:
    def __init__(self, home: Path, port: int):
        self.home, self.project = home, home / "project"
        for folder in (self.project, home / "log", home / "secrets"):
            folder.mkdir()
        for name in ("scripts", "harness"):
            (self.project / name).symlink_to(ROOT / name)
        (home / "secrets" / "token").write_text("СТЕНДОВЫЙ-НЕ-ТОКЕН")
        (home / "harness.conf").write_text("")
        (home / "install.conf").write_text(
            f'TG_CHAT_ID="100500"\nTG_TOKEN_FILE="{home}/secrets/token"\nPROJECT_DIR="{self.project}"\n'
            f'LOG_DIR="{home}/log"\nSTATE_DIR="{home}/state"\nSECRETS_DIR="{home}/secrets"\n'
            'TMUX_SESSION="proba-ceny"\nAGENT_START_CMD="true"\n')
        self.env = {"PATH": os.environ["PATH"], "HOME": str(home), "HARNESS_HOME": str(home),
                    "HARNESS_INSTALL_CONF": str(home / "install.conf"),
                    "HARNESS_CONF": str(home / "harness.conf"), "TG_API_BASE": f"http://127.0.0.1:{port}"}

    def put_map(self, special: list) -> None:
        (self.project / "dev-map.yaml").write_text(map_text(special), encoding="utf-8")

    def send(self, text: str, shift: bool = True) -> tuple:
        """(код, что ушло, секунды процессора, stderr)."""
        Api.texts.clear()
        caller = {"CLAUDE_CODE_SESSION_ID": "proba"} if shift else {}
        with open(self.home / "err", "w+", encoding="utf-8") as err:
            door = subprocess.Popen(["bash", str(ROOT / "scripts" / "tg_send.sh"), "--вид", "ответ", text],
                                    env={**self.env, **caller}, stdout=subprocess.DEVNULL, stderr=err)
            _, status, used = os.wait4(door.pid, 0)
            door.returncode = os.waitstatus_to_exitcode(status)
            err.seek(0)
            return door.returncode, "\n".join(Api.texts), used.ru_utime + used.ru_stime, err.read()


TWO_IN_WORK = [("hr.fast", "wip", "хакатон"), ("hr.other", "wip", "обычная"), ("hr.closed", "done", "хакатон")]


def case_price(cases: Cases, stand: Stand) -> None:
    stand.put_map(TWO_IN_WORK)
    size = (stand.project / "dev-map.yaml").stat().st_size
    cases.check("условие: карта стенда настоящего размера", True, size >= MAP_BYTES)
    best = None
    for _ in range(TRIES):
        code, sent, cpu, _err = stand.send(PLAIN)
        if (code, sent) != (0, PLAIN):
            cases.check("обычное сообщение доставлено как есть", (0, PLAIN), (code, sent))
            return
        best = min(cpu, best or cpu)
        if best <= CPU_LIMIT or best > 3 * CPU_LIMIT:
            break
    cases.check(f"БОЛЬНОЙ СЛУЧАЙ: обычное сообщение — не больше {CPU_LIMIT} с процессора (вышло {best:.2f})",
                True, best <= CPU_LIMIT)
    row = json.loads((stand.home / "log" / "tg_out.jsonl").read_text(encoding="utf-8").splitlines()[-1])
    cases.check("журнал отправленного: текст и уровень языка на месте", (PLAIN, "обычный"),
                (row["text"], row["level"]))


def case_mark(cases: Cases, stand: Stand) -> None:
    def sent(text: str, shift: bool) -> str:
        code, got, _cpu, err = stand.send(text, shift)
        return got if code == 0 and "метка хакатона потеряна" not in err else f"код {code}: {err}"

    stand.put_map(TWO_IN_WORK)
    for name, text, shift, marked in (
            ("в тексте id хакатона — метка", "Готово по hr.fast: проверено.", False, True),
            ("id закрытого хакатона — без метки", "Готово по hr.closed: проверено.", False, False),
            ("id обычной карточки — без метки", "Готово по hr.other: проверено.", True, False)):
        cases.check(name, f"{MARK}\n{text}" if marked else text, sent(text, shift))
    stand.put_map([('"hr.fast"', "wip", "хакатон")])
    text = "Готово по hr.fast: проверено."
    cases.check("id в карте в кавычках — метка", f"{MARK}\n{text}", sent(text, False))
    cases.check("отчёт смены, в работе один хакатон, id не назван — метка", f"{MARK}\n{PLAIN}", sent(PLAIN, True))
    cases.check("та же карта, весть демона без id — без метки", PLAIN, sent(PLAIN, False))
    (stand.project / "dev-map.yaml").write_text("lines: [", encoding="utf-8")
    code, got, _cpu, err = stand.send(PLAIN, shift=False)
    cases.check("битая карта без единого id — весть ушла, потеря метки названа", (0, PLAIN, True),
                (code, got, "метка хакатона потеряна" in err))


def main() -> int:
    chosen = sys.argv[sys.argv.index("--случай") + 1] if "--случай" in sys.argv else ""
    known = {"цена": case_price, "метка": case_mark}
    if chosen and chosen not in known:
        print(f"нет случая «{chosen}»; есть: {', '.join(known)}", file=sys.stderr)
        return 2
    cases = Cases()
    server = HTTPServer(("127.0.0.1", 0), Api)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    for name in [chosen] if chosen else known:
        home = Path(tempfile.mkdtemp())
        try:
            known[name](cases, Stand(home, server.server_address[1]))
        finally:
            shutil.rmtree(home)
    print(f"ЦЕНА ОТПРАВКИ: случаев {cases.paths}, неудач {cases.failures}")
    return 0 if cases.ok else 1


if __name__ == "__main__":
    sys.exit(main())
