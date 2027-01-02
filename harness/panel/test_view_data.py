#!/usr/bin/env python3
"""Вторая часть нового вида: данные прежних страниц ответом JSON и запись прежними дверями.

  вход       — без входа, с поддельным входом и по пропуску зрителя ни один адрес данных не отдаёт;
  страницы   — без заголовка Accept те же адреса отвечают прежними страницами;
  доска      — все задачи сжато, задача целиком, бумага только своя; битый снимок — беда словами;
  память     — поиск, запись, чужое имя; правка и набор — JSON со знаком записи, отказ с причиной;
  устройство — группы частями, поиск, счёт сходится с реестром;
  процессы   — числа те же, что на прежней странице; сбой одного блока остальных не роняет;
  переписка  — серверы, ждущие ответа, лента порциями, поиск, письмо под маской; чужой номер и путь — отказ;
  настройки  — версия формата, имя копии, разделы управления названы только вошедшему;
  поля       — каждое поле, которое читает вид (harness/config/panel-manage-fields.txt), в ответах есть.

Служба поднимается на свободном порту во временном каталоге. VIEW_DATA_SHOTS=<каталог> — сложить туда
ответы стенда: по ним проверяет себя сам вид, его код лежит отдельно.

Прогон:
    python3 harness/panel/test_view_data.py [--случай <имя>]
Стенд для глаз и снимков — своя копия настроек, памяти и состояния, кнопки живую систему не меняют:
    VIEW_DATA_UI=<сборка вида> VIEW_DATA_FROM=<каталог снимков> python3 harness/panel/test_view_data.py --стенд <порт> <пустой каталог>
"""
import http.client
import json
import os
import shutil
import socket
import sys
import tempfile
import threading
import time
import urllib.parse
from datetime import datetime, timedelta
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
# Дверь VIEW_DATA_CODE_DIR — каталог проверяемой службы: живость пробы доказывается на копии кода.
sys.path.insert(0, os.environ.get("VIEW_DATA_CODE_DIR") or str(HERE))
CONFIG = next(p for p in (ROOT / "harness/config", HERE.parent / "config") if (p / "switches.yaml").exists())
FIELDS = CONFIG / "panel-manage-fields.txt"
COUNT = {"в_очереди": 1, "в_работе": 2, "на_проверке": 3, "беклог": 4}
OWNER, SECRET, OUTSIDE = "100000001", "SEKRET-7731", "СНАРУЖИ-4410"  # не-секрет: метки утечки для пробы
JSON = {"Accept": "application/json"}
CASES = {}
total = failures = 0


def judge(ok: bool, text: str) -> None:
    global total, failures
    total += 1
    failures += 0 if ok else 1
    print(("ок  · " if ok else "ПЛОХО · ") + text)


def case(name: str):
    def keep(function):
        CASES[name] = function
        return function
    return keep


def write(path: Path, text) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text if isinstance(text, str) else json.dumps(text, ensure_ascii=False), encoding="utf-8")
    return path


def field_paths(node, prefix="") -> set:
    """Все поля ответа путями: `задачи[].id`."""
    if isinstance(node, list):
        return set().union(*(field_paths(item, prefix + "[]") for item in node))
    if not isinstance(node, dict):
        return set()
    here = {f"{prefix}.{key}".lstrip(".") for key in node}
    return here.union(*(field_paths(value, f"{prefix}.{key}".lstrip(".")) for key, value in node.items()))


def moment(**ago) -> str:
    return (datetime.now().astimezone() - timedelta(**ago)).isoformat(timespec="seconds")


SYSTEMCTL = """#!/usr/bin/env python3
import json, sys
args = sys.argv[1:]
if "list-units" in args:
    print("[]")
elif "list-timers" in args:
    print(json.dumps([{"unit": "harness-nightly-gates.timer", "next": %d}]))
elif args[:1] == ["show"]:
    props = args[args.index("-p") + 1].split(",") if "-p" in args else ["LoadState", "ActiveState", "SubState"]
    known = {"LoadState": "loaded", "ActiveState": "active", "SubState": "running", "Result": "success", "ExecMainStatus": "0",
             "UnitFileState": "enabled", "CPUQuotaPerSecUSec": "2s", "MemoryHigh": "2147483648", "MemoryMax": "2684354560",
             "MemoryCurrent": "1675640832"}
    units = [a for a in args[1:] if not a.startswith("-") and a != ",".join(props)]
    print("\\n\\n".join("\\n".join(f"{p}={known.get(p, '')}" for p in props) for _ in units))
else:
    print("running")
"""


MODE_SWITCH = """import os, re, sys
path = os.environ["HARNESS_CONF"]
text = open(path, encoding="utf-8").read()
open(path, "w", encoding="utf-8").write(re.sub("HARNESS_MODE=.*", f'HARNESS_MODE="{sys.argv[1]}"', text))
"""


def cost_row(ident: str, **fields) -> dict:
    return {"id": ident, "ядро_ч": 0.5, "доля_ёмкости_проц": 5.0, "память_пик_мб": 200, "запусков": 10, "в_работе_ч": 1.0,
            "доля_запусков_проц": 4.0, "пропусков": 0, "токены": 0, "доля_токенов_проц": 0.0,
            "точность": {"сервер": "точно", "запуски": "точно", "токены": "≈"}, "cmdline": SECRET, **fields}


def tasks(root: Path) -> list:
    steps = [{"шаг": "спека", "путь": str(root / "проект/спека.md"), "есть": True, "почему": None},
             {"шаг": "ревью_спеки", "путь": str(root / "снаружи.md"), "есть": False, "почему": "нет вердикта"},
             {"шаг": "план", "путь": None, "есть": None, "почему": "не положен этой задаче"}]
    full = {"id": "hr.proba", "название": "Поиск находит письма <b>быстрее</b>", "статус": "wip", "колонка": "код",
            "пилюли": ["ждёт: места на проверке"], "уровень_объявлен": "обычная", "уровень_по_коммитам": "мелкая", "цена": 3,
            "шаги": steps, "источники": [{"id": "письмо:1", "строка": "письмо:1", "текст": "Найди письма быстрее"}],
            "журнал": "Решено: искать по словам. Сервер 203.0.113.77", "коммиты": [{"хеш": "abc1234", "тема": "Поиск", "дата": "2026-12-30T10:00"}],
            "скилы": [{"скил": "spec-writing", "ts": "2026-12-30T09:00:00Z", "откуда_задача": "история"}]}
    rest = [dict(full, id=f"hr.t{i}", название=f"Задача {i}", колонка=("очередь", "беклог", "живая проверка", "странная")[i % 4],
                 пилюли=[], коммиты=[], скилы=[], источники=[], журнал=None, цена=None) for i in range(45)]
    return [full, *rest]


LEAKS = {"ключ": "ghp_" + "a1B2" * 9, "адрес": "203.0.113.77", "адрес IPv6": "2001:db8::7", "почта": "dev@firma.example",
         "путь": "/etc/firma/token.txt", "сайт": "panel.firma-proba.ru", "ссылка": "https://firma.example/vhod?t=77",
         "вход без приметы": "JHt9ZZAX-J6ke4Bv_" + "q2LmNo8RsTu3Wx", "ключ облака": "AKIA" + "Q7RT" * 4, "ключ репозитория": "glpat-" + "a1B2c3D4e5F6g7H8i9J0",
         "строчный ключ": "k3j9x7q2m5p8w4z6" + "t1r0v3b7n9c2", "ключ за датой": "2026-12-31-" + "Q2w3E4r5T6y7U8i9" + "O0p1A2s3D4f5",
         "база": "postgres://root:S3cretPw@db:5432/x", "чужой домен": "panel.kunde.de", "путь к секрету": "secrets/bot.token", "ключ в корне": "/server.key"}  # не-секрет: образцы пробы
# Пароль узнаётся только по слову рядом: сам он — обычное слово.
NAMED_LEAKS = {"пароль: Kot-Vaska77": "Kot-Vaska77", "пароль Kot-Vaska78": "Kot-Vaska78", "DB_PASSWORD=qwErty12": "qwErty12", "Authorization: Bearer abcdef123456": "abcdef123456",
               "/vhod?t=Ab3dEf6hIj9k": "Ab3dEf6hIj9k"}  # не-секрет: образцы пробы
PRIVATE_KEY = "-----BEGIN OPENSSH PRIVATE KEY-----\nQyNTUx\n-----END OPENSSH PRIVATE KEY-----"  # не-секрет: образец пробы
PLAIN = ("токенов: 500000", "scripts/check-secrets.sh", "worktree-agent-a64430602fb917bfc", "токен не нужен", "harness/panel/letters.py")
LETTER_MAX = 16384          # EVOLUTION_MAX_ENTRY_BYTES: длиннее суд сети письмо не примет


def letters() -> list:
    """Сорок писем beta → alpha и по одному на каждый случай: ждущее, давнее, рассылка, чужой текст с утечками."""
    base = {"вид": "письмо", "от": "beta", "кому": "alpha", "ответ": "", "ждёт": None}
    rows = [{**base, "id": f"{i:016x}", "когда": 1_798_000_000 + i, "тема": f"Тема {i}", "текст": f"Текст письма {i}"} for i in range(40)]
    return rows + [
        {**base, "id": "a" * 16, "когда": 1_798_000_100, "от": "gamma", "кому": "beta", "ждёт": "сейчас", "тема": "Когда выпуск?", "текст": "слово " * 200 + "якорьпоиска " + "хвост " * 200},
        {**base, "id": "b" * 16, "когда": 1_798_000_101, "кому": "gamma", "ждёт": "давно", "тема": "Старый вопрос", "текст": "Ответьте"},
        {**base, "id": "c" * 16, "когда": 1_798_000_102, "вид": "рассылка", "от": "alpha", "кому": "все", "тема": "Вышла версия", "текст": "Обновитесь"},
        {**base, "id": "d" * 16, "когда": 1_798_000_103, "от": "gamma", "тема": f"<b>Ключ</b> {LEAKS['ключ']}",
         "текст": "<script>alert(1)</script>\n" + "\n".join(f"{name}: {value} конец" for name, value in LEAKS.items()) + "\n2026-12-29-project-krasnye-hvosta.md", "ответ": f"Смотрю {LEAKS['адрес']}"}]


class Stand:
    """Своя копия всего, что панель читает и пишет: живых настроек, памяти и журналов стенд не касается."""

    def __init__(self, root: Path):
        self.root, self.panel, self.logs = root, root / "панель", root / "логи"
        self.memory, self.package, project = root / "память", root / "пакет", root / "проект"
        for folder in (self.panel, self.logs / "inbox" / "обработано", project, self.package / "harness/память", root / "сердце"):
            folder.mkdir(parents=True)
        write(project / "спека.md", "Спека пробы")
        write(root / "снаружи.md", OUTSIDE)
        write(self.memory / "ORDERS.md", "---\ndescription: Слова владельца\n---\nВсегда пиши коротко")
        write(self.memory / "TONE.md", "---\ndescription: Как говорить\n---\nПросто")
        write(root / "набор.txt", "# шапка\nTONE.md\n")
        shutil.copy2(self.memory / "TONE.md", self.package / "harness/память/TONE.md")
        for name in ("pipeline.yaml", "modes.yaml"):
            shutil.copy2(CONFIG / name, root / name)
        self.configure()
        write(root / "install.conf", f'PROJECT_NAME="proba-kopiya"\nTG_CHAT_ID="{OWNER}"\nLOG_DIR="{self.logs}"\n'
                                     f'PROJECT_DIR="{project}"\nSECRETS_DIR="{root / "секреты"}"\n')
        write(root / "systemctl", SYSTEMCTL % ((time.time() + 900) * 1_000_000)).chmod(0o755)
        write(root / "сердце/backup", "")
        write(self.logs / "ворота-итог.jsonl", {"зелёных": 90, "красных": 1})
        write(self.logs / "tokens-daily.json", {"шагов": 1200, "доля попаданий кэша": 0.934})
        write(self.logs / "update-watch.log", "2026-12-31 стоит последняя версия\n")
        write(root / "версия.json", {"коммит": "e23dfa198"})
        write(root / "карта.yaml", 'queue: []\nlines:\n  - id: h\n    tasks:\n      - {id: hr.proba, status: wip, title: "Поиск писем", when: {started: 2026-12-30}}\n')
        self.board()
        self.letters()
        self.view()
        os.environ.update(
            HARNESS_CONF=str(root / "harness.conf"), HARNESS_INSTALL_CONF=str(root / "install.conf"), LOG_DIR=str(self.logs),
            HARNESS_LOG_DIR=str(self.logs), PANEL_STATE_DIR=str(self.panel), PANEL_SECRETS_DIR=str(root / "секреты"),
            SECRETS_DIR=str(root / "секреты"), PROJECT_DIR=str(project), PANEL_BOARD=str(self.panel / "board.json"),
            PANEL_LIVE_MAP=str(self.panel / "live-map.json"), PANEL_DEVMAP=str(root / "карта.yaml"), PANEL_TG_SEND="", PANEL_NO_SUDO="1",
            HARNESS_PAMYAT=str(self.memory), HARNESS_STARTER=str(self.package), HARNESS_NABOR=str(root / "набор.txt"),
            HARNESS_PAJPLAJN=str(root / "pipeline.yaml"), HARNESS_VERSION_FILE=str(root / "версия.json"), PANEL_SYSTEMCTL=str(root / "systemctl"),
            PANEL_CGROUP_CHECKS=str(root / "нет-среза"), PROCESS_STATE_CGROUP=str(root / "нет-среза"), PROCESS_STATE_DOCKER="[]",
            HEARTBEAT_DIR=str(root / "сердце"), HEARTBEAT_PERIODS="backup:1440")

    def configure(self) -> None:
        write(self.root / "harness.conf",
              f'PUSH_NEEDS_OWNER=0\nCTX_ROTATE_PCT=60\nHARNESS_MODE="экономный"\nTG_BOT_TOKEN="{SECRET}"\n')

    def conf(self) -> str:
        return (self.root / "harness.conf").read_text(encoding="utf-8").replace('"', "")

    def board(self, **fields) -> None:
        write(self.panel / "board.json", {"снято": moment(), "направление": "harness", "архив": 7, "счёт": COUNT, "беда": None,
                                          "колонки": ["очередь", "код", "живая проверка", "беклог"], "задачи": tasks(self.root), **fields})

    def letters(self, rows=None, **fields) -> None:
        write(self.panel / "server-letters.json", {"я": "alpha", "серверы": ["alpha", "beta", "gamma", "quiet"], "старше": 0,
                                                   "письма": letters() if rows is None else rows, **fields})

    def view(self) -> None:
        rows = [cost_row("claude-session", ядро_ч=9.0, доля_ёмкости_проц=30.0, токены=5_000_000, доля_токенов_проц=80.0),
                cost_row("helpers", ядро_ч=3.0, доля_ёмкости_проц=12.0), cost_row("backup", пропусков=2),
                cost_row("ssh.service", запусков=None, токены=None), cost_row("nginx.service", запусков=None, токены=None),
                cost_row("sentinel", доля_ёмкости_проц=400.0), cost_row("cron.service: неразмечено", запусков=None)]
        write(self.logs / "process-dispatcher-view.json", {
            "снято": moment(minutes=2), "сверка": {"расхождение_токенов": 0, "без_метки_проц": 0.4}, "неразмечено": {"cron.service": 3.2},
            "окна": {"сейчас": {"покрытие_ч": 0.2, "строки": [dict(row, ядро_ч=0.1) for row in rows[:2]]},
                     "24ч": {"покрытие_ч": 21.5, "память_пик_мб": 9000, "отброшено_строк": 3, "строки": rows},
                     "7д": {"покрытие_ч": 100.0, "строки": rows[:3]}}})
        runs = [{"ts": moment(minutes=30 - i), "event": "process.end", "data": {"id": "nightly-gates", "rc": rc, "с": 40.0, "cpu_с": 12.5}}
                for i, rc in enumerate((1, 0))]
        write(self.logs / "process-runs.jsonl", "".join(json.dumps(run) + "\n" for run in runs))

    def serve(self, port: int = 0) -> None:
        import server
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", port))
            self.port = sock.getsockname()[1]
        self.server = server
        # Настоящий переключатель режима пишет в дерево проекта и шлёт весть в чат владельца: стенду он не годится.
        server.ПЕРЕКЛЮЧАТЕЛЬ_РЕЖИМА = write(self.root / "mode.py", MODE_SWITCH)
        service = server.собрать(порт=self.port)
        threading.Thread(target=service.serve_forever, daemon=True).start()
        door = server.вход()
        self.owner = {"Cookie": f"{server.ИМЯ_ПРОПУСКА}={door.обменять(door.выдать_токен(OWNER), '1.1.1.1')}"}

    def ask(self, path: str, headers=None, body=None):
        for counter in (self.server.ЧАСТОТА_ЧТЕНИЯ, *(own for own, _ in self.server.OWN_RATES.values())):
            counter.следы.clear()
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=90)
        try:
            conn.request("GET" if body is None else "POST", urllib.parse.quote(path, safe="/?=&%"), headers=headers or {},
                         body=None if body is None else body.encode())
            answer = conn.getresponse()
            return answer.status, {k.lower(): v for k, v in answer.getheaders()}, answer.read().decode("utf-8", "replace")
        finally:
            conn.close()

    def data(self, path: str):
        code, _, text = self.ask(path, {**self.owner, **JSON})
        try:
            return code, json.loads(text)
        except ValueError:
            return code, {}

    def send(self, path: str, session=None, **fields):
        headers = {**(session or self.owner), **JSON, "Content-Type": "application/json"}
        code, _, text = self.ask(path, headers, json.dumps(fields, ensure_ascii=False))
        try:
            return code, json.loads(text)
        except ValueError:
            return code, {"не JSON": text[:80]}

    def mark(self, session=None) -> str:
        return json.loads(self.ask("/nastrojki", session or self.owner)[2])["csrf"]


ADDRESSES = ["/karta", "/karta/hr.proba", "/karta/hr.proba/fajl?n=0", "/pamyat", "/pamyat?имя=ORDERS.md", "/ustrojstvo", "/processy"]
LETTERS = ["/perepiska", "/perepiska?лента=1", "/perepiska?письмо=" + "d" * 16]          # прежней страницы у них нет
SAID = ("Когда выпуск", "gamma", "hr.proba", "Поиск находит", "Спека пробы", "Слова владельца", "claude-session", "csrf")


@case("вход")
def entry(stand: Stand) -> None:
    import new_view
    viewer = {"Cookie": f"{new_view.PASS_COOKIE}={new_view.issue_pass()}"}
    for path in [*ADDRESSES, *LETTERS, "/nastrojki", "/sostoyanie"]:
        for name, headers in (("без входа", {}), ("с поддельным входом", {"Cookie": "panel=x.y"}), ("по пропуску зрителя", viewer)):
            code, _, body = stand.ask(path, {**JSON, **headers})
            judge(code == 401 and not [word for word in SAID if word in body], f"{path} {name}: {code}")
        code, headers, body = stand.ask(path, {**JSON, **stand.owner})
        parsed = json.loads(body) if headers["content-type"].startswith("application/json") else {}
        judge(code == 200 and (parsed.get("v"), parsed.get("копия")) == (1, "proba-kopiya"), f"{path} со входом: {code}, JSON с версией и именем копии")
        judge(SECRET not in body and OUTSIDE not in body, f"{path}: ни ключа из настроек, ни командной строки процесса")
        judge((headers.get("cache-control"), headers.get("vary")) == ("no-store", "Accept"), f"{path}: не кешируется и со страницей не путается")


@case("страницы")
def pages(stand: Stand) -> None:
    browser = {"Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8"}
    for path in ADDRESSES:
        for name, headers in (("браузеру", browser), ("без Accept", {})):
            code, answer, body = stand.ask(path, {**stand.owner, **headers})
            judge(code == 200 and answer["content-type"].startswith("text/html") and "<h1>" in body, f"{path} {name}: прежняя страница, {code}")


@case("доска")
def board(stand: Stand) -> None:
    code, body = stand.data("/karta")
    judge(code == 200 and len(body["задачи"]) == 46 and body["колонки"] == ["очередь", "код", "живая проверка", "беклог"],
          "все задачи доски, колонки в порядке снимка")
    first = next(t for t in body["задачи"] if t["id"] == "hr.proba")
    judge(first == {"id": "hr.proba", "название": "Поиск находит письма <b>быстрее</b>", "колонка": "код", "пилюли": ["ждёт: места на проверке"],
                    "пройдены": ["спека"], "не_пройдены": ["ревью_спеки"]}, f"карточка сжата, журнал и слова списком не едут: {sorted(first)}")
    judge((body["устарел"], body["архив"], body["счёт"], body["направление"], body["беда"]) == (False, 7, COUNT, "harness", None), "время, архив, счёт, направление и беда")
    code, body = stand.data("/karta/hr.proba")
    judge(code == 200 and body["задача"]["журнал"] and body["задача"]["коммиты"] and body["комментарии"] == {"строки": []} and body["предел"] > 0,
          "задача целиком, с комментариями и пределом длины")
    judge([step["путь"] for step in body["задача"]["шаги"]] == [True, True, False], "есть ли бумага, сказано, а путь к файлу наружу не едет")
    judge("203.0.113.77" not in str(body) and "Решено: искать по словам. Сервер (адрес)" == body["задача"]["журнал"], "адрес сервера в тексте задачи закрыт")
    judge(stand.data("/karta/hr.proba/fajl?n=0")[1].get("текст") == "Спека пробы", "бумага задачи — текстом")
    for path, wanted in (("/karta/hr.proba/fajl?n=1", 403), ("/karta/hr.proba/fajl?n=2", 404), ("/karta/hr.proba/fajl?n=-1", 404),
                         ("/karta/hr.proba/fajl", 404), ("/karta/hr.net", 404), ("/karta/..%2F..%2Fetc", 404), ("/karta/hr.proba/zlo", 404),
                         ("/karta/hr.proba/fajl/x", 404)):
        code, body = stand.data(path)
        judge(code == wanted and bool(body.get("нет данных")) and OUTSIDE not in str(body), f"{path}: {code}, причина словами")
    for text in ("{обрыв", "[1]", '{"задачи": 7}'):
        write(stand.panel / "board.json", text)
        code, body = stand.data("/karta")
        judge(code == 503 and "снимок доски" in body.get("нет данных", ""), f"снимок {text!r}: {code}, беда словами, а не пустая доска")
    stand.board(снято="2026-12-01T00:00:00+05:00", беда="карта не прочитана")
    body = stand.data("/karta")[1]
    judge(body["устарел"] is True and body["беда"] == "карта не прочитана", "старая доска названа устаревшей, беда сказана")
    stand.board()
    code, _ = stand.send("/kommentarij", csrf=stand.mark(), id="hr.proba", текст="Сделай короче")
    rows = stand.data("/karta/hr.proba")[1]["комментарии"]["строки"]
    judge(code == 200 and [(r["текст"], r["доставка"]) for r in rows] == [("Сделай короче", None)], f"комментарий записан прежней дверью: {code}")


@case("память")
def memory(stand: Stand) -> None:
    orders = stand.memory / "ORDERS.md"
    code, body = stand.data("/pamyat")
    judge(code == 200 and [(r["имя"], r["тема"], r["в наборе"]) for r in body["строки"]] ==
          [("ORDERS.md", "Слова владельца", False), ("TONE.md", "Как говорить", True)] and body["всего"] == 2, "список, темы и набор")
    judge([r["имя"] for r in stand.data("/pamyat?искать=коротко")[1]["строки"]] == ["ORDERS.md"], "поиск идёт по тексту записи")
    judge(stand.data("/pamyat?имя=ORDERS.md")[1]["текст"].endswith("Всегда пиши коротко"), "запись целиком")
    for name in ("../harness.conf", "нет.md", "/etc/passwd"):
        code, body = stand.data(f"/pamyat?имя={name}")
        judge(code == 404 and SECRET not in str(body) and bool(body.get("нет данных")), f"запись {name!r}: {code}")
    before = orders.read_text(encoding="utf-8")
    for name, extra in (("без знака", {}), ("с чужим знаком", {"csrf": "x"})):
        code, body = stand.send("/pamyat", имя="ORDERS.md", текст="зло", **extra)
        judge(code == 403 and bool(body.get("беда")), f"правка {name}: {code}")
    foreign = {**stand.owner, "Origin": "https://zlo.example"}
    judge(stand.send("/pamyat", foreign, csrf=stand.mark(), имя="ORDERS.md", текст="зло")[0] == 403, "правка с чужого сайта — 403")
    judge(stand.send("/pamyat", {"Cookie": "panel=x"}, имя="ORDERS.md", текст="зло")[0] == 401, "правка без входа — 401")
    judge(orders.read_text(encoding="utf-8") == before, "отказы записи не тронули")
    code, body = stand.send("/pamyat", csrf=stand.mark(), имя="ORDERS.md", текст="Новый текст")
    judge((code, body) == (200, {"готово": True}) and orders.read_text(encoding="utf-8") == "Новый текст", f"правка принята: {code} {body}")
    for name, text in (("ORDERS.md", " "), ("../x.md", "зло")):
        code, body = stand.send("/pamyat", csrf=stand.mark(), имя=name, текст=text)
        judge(code == 422 and bool(body.get("беда")), f"правка {name!r} текстом {text!r}: {code} {body}")
    code, body = stand.send("/nabor", csrf=stand.mark(), имя="ORDERS.md", действие="включить")
    judge((code, body) == (200, {"готово": True}) and stand.data("/pamyat")[1]["в наборе"] == 2, f"запись включена в набор: {code} {body}")
    code, body = stand.send("/nabor", csrf=stand.mark(), имя="НЕТ.md", действие="включить")
    judge(code == 422 and bool(body.get("беда")), f"отказ набора — с причиной: {code} {body}")
    form = {**stand.owner, "Content-Type": "application/x-www-form-urlencoded"}
    code, headers, _ = stand.ask("/nabor", form, urllib.parse.urlencode({"csrf": stand.mark(), "имя": "ORDERS.md", "действие": "исключить"}))
    judge(code == 200 and headers["content-type"].startswith("text/html"), f"прежняя форма получает страницу, как раньше: {code}")
    door = stand.server.вход()
    word = door.завести_запасной_код()
    door.войти_запасным(word, "2.2.2.2")
    door.сдвинуть_заявку(-stand.server.login.ЗАПАСНОЙ_ЖДЁТ_СЕК - 1)
    reserve = {"Cookie": f"{stand.server.ИМЯ_ПРОПУСКА}={door.войти_запасным(word, '2.2.2.2')['пропуск']}"}
    for path, fields in (("/pamyat", {"имя": "ORDERS.md", "текст": "x"}), ("/nabor", {"имя": "ORDERS.md", "действие": "включить"})):
        code, body = stand.send(path, reserve, csrf=stand.mark(reserve), **fields)
        judge(code == 403 and "запасным кодом" in body.get("беда", ""), f"{path} из запасного входа: {code}")


@case("устройство")
def mechanisms(stand: Stand) -> None:
    import state
    known = state.устройство()
    code, body = stand.data("/ustrojstvo")
    judge(code == 200 and body["всего"] == known["всего"] and
          {g["вид"]: g["число"] for g in body["группы"]} == {g["вид"]: len(g["строки"]) for g in known["группы"]},
          f"группы и счёт — как в реестре: {[(g['вид'], g['число']) for g in body['группы']]}")
    judge(all(0 < len(g["строки"]) <= 30 and g["имя"] for g in body["группы"]), "группа едет частью, у каждой имя словами")
    big = max(body["группы"], key=lambda g: g["число"])["вид"]
    names = []
    while part := stand.data(f"/ustrojstvo?вид={big}&с={len(names)}")[1]["группы"][0]["строки"]:
        names += [row["файл"] for row in part]
    judge(sorted(names) == sorted(r["файл"] for g in known["группы"] if g["вид"] == big for r in g["строки"]), f"частями получены все: {len(names)}")
    found = stand.data("/ustrojstvo?искать=backup")[1]["найдено"]
    judge(0 < found == state.устройство("backup")["найдено"] < known["всего"], f"поиск: {found}")
    for tail in ("вид=нет-такого", f"вид={big}&с=абв", f"вид={big}&с=-5"):
        judge(stand.data(f"/ustrojstvo?{tail}")[0] == 200, f"непонятный запрос {tail} страницу не роняет")


@case("процессы")
def processes(stand: Stand) -> None:
    import state
    import vid
    code, body = stand.data("/processy")
    old = vid.processes_page(state.processes())
    old_cost = old.partition('id="cost"')[2].partition('id="checks"')[0]
    library, cost, checks = body["библиотека"], body["расходы"], body["проверки"]
    judge(code == 200 and library["беда"] is None and 0 < len(library["записи"]) == old.count('class="карточка"'),
          f"карточек библиотеки — как на прежней странице: {len(library['записи'])}")
    day = cost["окна"][0]
    judge([w["имя"] for w in cost["окна"]] == ["24 ч", "7 сут"], "окна расходов названы")
    judge(0 < len(day["строки"]) == old_cost.count('data-label="Название"'), f"строк расходов — как на прежней странице: {len(day['строки'])}")
    rows = {row["id"]: row for row in day["строки"]}
    judge(rows["sentinel"]["сбой"] and not rows["helpers"]["сбой"] and day["сбой"] == [rows["sentinel"]["название"]], "невозможное число — сбой замера, а не 400 %")
    judge(rows["Системные службы сервера"]["члены"] == ["nginx.service", "ssh.service"], "службы вне библиотеки свёрнуты строкой")
    judge(rows["claude-session"]["ядра_сейчас"] == 30.0 and rows["backup"]["ядра_сейчас"] is None, "нет замера за 10 минут — null, а не ноль")
    judge((day["покрытие_ч"], day["часов"], day["отброшено"], day["пропусков"]) == (21.5, 24, 3, 2), "покрытие, отброшенное и пропуски")
    judge(all(row["название"] for row in day["строки"]) and all(row["состояние"] is None or row["состояние"]["слово"] for row in day["строки"]), "имя и состояние — словами")
    timer = next(t for t in checks["таймеры"] if t["id"] == "nightly-gates")
    judge([r["исход"]["тон"] for r in timer["прогоны"]] == ["green", "red"] and timer["следующий"], f"прогоны новые первыми: {timer['прогоны']}")
    judge(checks["срез"]["ядер_потолок"] == 2.0 and checks["беда"] is None, "действующий потолок службы проверок")
    os.rename(stand.logs / "process-dispatcher-view.json", stand.logs / "убрано")
    lost = stand.data("/processy")[1]
    os.rename(stand.logs / "убрано", stand.logs / "process-dispatcher-view.json")
    judge(lost["расходы"]["беда"] and lost["библиотека"]["записи"] and lost["проверки"]["таймеры"], "нет витрины — беда у расходов, остальное цело")


@case("переписка")
def server_letters(stand: Stand) -> None:
    import letters as letters_module
    import overview
    code, body = stand.data("/perepiska")
    rows = {row["имя"]: row for row in body["серверы"]}
    judge(code == 200 and list(rows) == ["alpha", "gamma", "beta"] and body["я"] == "alpha", f"серверы: последний писавший первым, молчащий не назван: {list(rows)}")
    judge((rows["alpha"]["писем"], rows["beta"]["писем"], rows["gamma"]["писем"]) == (42, 42, 3), "писем у каждого — в обе стороны")
    judge([(rows[n]["ждут"], rows[n]["давно"]) for n in ("alpha", "beta", "gamma")] == [(0, 0), (1, 0), (0, 1)], "ждут ответа от получателя, давнее отдельно")
    judge(body["устарел"] is False and datetime.fromisoformat(body["снято"]).tzinfo is not None, "время снимка с поясом")
    code, feed = stand.data("/perepiska?лента=1&сервер=beta")
    judge(code == 200 and len(feed["лента"]) == 30 and feed["раньше"] == 13 and [r["id"] for r in feed["лента"]][-3:] == ["a" * 16, "b" * 16, "c" * 16],
          "порция — последние письма по порядку прихода, обе стороны и рассылка")
    older = stand.data(f"/perepiska?лента=1&сервер=beta&до={feed['лента'][0]['id']}")[1]
    judge(len(older["лента"]) == 13 and older["раньше"] == 0 and older["лента"][-1]["тема"] == "Тема 12", "следующая порция — без повтора и пропуска")
    judge([r["id"] for r in stand.data("/perepiska?лента=1&ждут=1")[1]["лента"]] == ["a" * 16, "b" * 16], "ждущие ответа — одним списком")
    found = stand.data("/perepiska?лента=1&искать=ЯкорьПоиска")[1]["лента"]
    judge([r["id"] for r in found] == ["a" * 16] and "якорьпоиска" in found[0]["начало"] and found[0]["целиком"] is False, "поиск по тексту, видно найденное место")
    judge(stand.data("/perepiska?лента=1&сервер=alpha&искать=якорьпоиска")[1]["лента"] == [], "поиск внутри одного сервера чужого не показывает")
    code, body = stand.data("/perepiska?письмо=" + "d" * 16)
    letter = body["письмо"]
    judge(code == 200 and letter["текст"].startswith("<script>alert(1)</script>") and letter["тема"].startswith("<b>Ключ</b>"), "письмо — текстом как есть, разметку не исполняет страница")
    seen = str(stand.data("/perepiska?лента=1")[1]) + str(body)
    for name, value in LEAKS.items():
        judge(value not in seen and f"{name}: {value}" not in seen, f"под маской: {name}")
        judge(stand.data(f"/perepiska?лента=1&искать={urllib.parse.quote(value, safe='')}")[1]["лента"] == [], f"поиск спрятанного не подтверждает: {name}")
    judge("2026-12-29-project-krasnye-hvosta.md" in letter["текст"], "имя письма с датой ключом не считается")
    judge(letter["текст"].count("конец") == len(LEAKS), "маска закрывает только своё, соседние слова целы")
    said = "\n".join([*NAMED_LEAKS, *PLAIN, PRIVATE_KEY])
    stand.letters([{**letters()[-1], "тема": "Пароли", "текст": said, "ответ": ""}])
    text = stand.data("/perepiska?письмо=" + "d" * 16)[1]["письмо"]["текст"]
    for line, value in {**NAMED_LEAKS, "частный ключ": "QyNTUx"}.items():
        judge(value not in text, f"под маской: {line.split(value)[0]}…")
    judge(all(word in text for word in PLAIN), f"обычные слова целы: {[word for word in PLAIN if word not in text]}")
    # Письмо пишет чужой сервер: текст, на котором образец маски идёт по кругу, остановил бы всю панель.
    for piece in ("a", "+=", "aA=", "aA1-", ":", "a::", "::1.", "1.", "-", "a@", "/a", "ghp_a1B2", "пароль ", "x://", "-----BEGIN "):
        started = time.thread_time()
        letters_module.cover((piece * LETTER_MAX)[:LETTER_MAX], overview.cleaner())
        spent = time.thread_time() - started
        judge(spent < 0.5, f"маска письма из «{piece}» — {spent:.2f} с")
    stand.letters()
    for tail in ("письмо=../board.json", "письмо=..%2F..%2Fetc%2Fpasswd", "письмо=server-letters.json", "лента=1&до=нет", "лента=1&сервер=../x"):
        code, body = stand.data(f"/perepiska?{tail}")
        judge(code == 404 and bool(body.get("нет данных")), f"{tail}: {code}, причина словами")
    judge(stand.ask("/perepiska", stand.owner, "{}")[0] == 404, "двери записи у переписки нет")
    path = stand.panel / "server-letters.json"
    os.utime(path, (time.time() - 3600,) * 2)
    judge(stand.data("/perepiska")[1]["устарел"] is True, "читатель сети молчит час — снимок назван старым")
    for text in ("{обрыв", "[1]", '{"письма": 7}'):
        write(path, text)
        code, body = stand.data("/perepiska")
        judge(code == 503 and bool(body.get("нет данных")), f"снимок {text!r}: {code}, беда словами")
    path.unlink()
    code, body = stand.data("/perepiska")
    judge(code == 200 and body["серверы"] == [] and "не состоит в сети" in body["почему"], "копия без писем: переписки нет, а не поломка")
    stand.letters()


@case("настройки")
def controls(stand: Stand) -> None:
    import overview
    code, body = stand.data("/nastrojki")
    judge(code == 200 and (body.get("v"), body.get("копия")) == (1, "proba-kopiya") and len(body["переключатели"]) > 20 and body["csrf"],
          "переключатели с версией и знаком записи")
    code, body = stand.data("/sostoyanie")
    judge(code == 200 and body.get("v") == 1 and body["режим"]["сейчас"] == "экономный" and body["шаги"]["уровни"] and body["сторожа"]["строки"],
          "состояние: режим, шаги, сторожа")
    judge((body["работа"]["название"], body["работа"]["начата"]) == ("Поиск писем", "2026-12-30"), f"идущая задача с датой без кавычек отдана: {body['работа']}")
    judge(all(datetime.fromisoformat(stand.data(path)[1]["снято"]).tzinfo for path in ("/nastrojki", "/sostoyanie")), "у настроек и состояния время снимка с датой и поясом")
    judge(body["обновления"]["устарело"] is False, "свежая проверка версии старой не названа")
    long_ago = time.time() - 5 * 86400
    os.utime(stand.logs / "update-watch.log", (long_ago, long_ago))
    judge(stand.data("/sostoyanie")[1]["обновления"]["устарело"] is True, "версию не проверяли пять дней — сказано, что устарело")
    write(stand.logs / "obnovlenie-watch.log", "2026-12-31 есть новая версия\n")
    judge(stand.data("/sostoyanie")[1]["обновления"]["состояние"] == "есть новая версия", "сверка раз в сутки пишет в свой журнал — панель читает и его")
    judge("управление" not in overview.collect(), "зрителю разделы управления не названы")
    named = overview.collect(True)["управление"]
    judge(named == ["board", "letters", "memory", "processes", "manager", "harness", "settings"], f"вошедшему названы все: {named}")
    os.rename(stand.panel / "board.json", stand.panel / "убрано")
    judge("board" not in overview.collect(True)["управление"], "доски у копии нет — раздела нет")
    write(stand.panel / "board.json", "{обрыв")
    judge("board" in overview.collect(True)["управление"], "доска битая — раздел остаётся и назовёт беду")
    os.rename(stand.panel / "убрано", stand.panel / "board.json")
    code, body = stand.send("/kljuch", csrf=stand.mark(), ключ="CTX_ROTATE_PCT", значение="70")
    judge(code == 200 and "CTX_ROTATE_PCT=70" in stand.conf(), f"безопасный ключ пишется сразу: {code} {body}")
    code, body = stand.send("/kljuch", csrf=stand.mark(), ключ="PUSH_NEEDS_OWNER", значение="1")
    judge(code == 409 and body.get("ждём") and "PUSH_NEEDS_OWNER=0" in stand.conf(), f"опасный ждёт слова в боте: {code}")
    code, body = stand.send("/rezhim", csrf=stand.mark(), режим="хакатон")
    judge(code == 409 and body.get("нужно_да") and bool(body.get("доля_недели_pro")), f"тяжёлый режим спрашивает: {code}")
    code, body = stand.send("/rezhim", csrf=stand.mark(), режим="хакатон", да="1")
    judge(code == 200 and stand.data("/sostoyanie")[1]["режим"]["сейчас"] == "хакатон", f"после «да» режим включён: {code} {body}")
    stand.configure()


SHOTS = {"nastrojki": "/nastrojki", "sostoyanie": "/sostoyanie", "karta": "/karta", "zadacha": "/karta/hr.proba", "bumaga": "/karta/hr.proba/fajl?n=0",
         "pamyat": "/pamyat", "zapis": "/pamyat?имя=ORDERS.md", "ustrojstvo": "/ustrojstvo", "processy": "/processy",
         "perepiska": "/perepiska", "lenta": "/perepiska?лента=1", "pismo": "/perepiska?письмо=" + "d" * 16}


@case("поля")
def fields_read(stand: Stand) -> None:
    stand.send("/kommentarij", csrf=stand.mark(), id="hr.proba", текст="Для списка полей")
    seen, shots = {}, os.environ.get("VIEW_DATA_SHOTS")
    for name, address in SHOTS.items():
        body = stand.data(address)[1]
        seen[name] = field_paths(body)
        if shots:
            write(Path(shots) / f"{name}.json", {**body, "csrf": "знак"} if "csrf" in body else body)
    wanted = [line.split(maxsplit=1) for line in FIELDS.read_text(encoding="utf-8").splitlines() if line and not line.startswith("#")]
    judge({name for name, _ in wanted} == set(SHOTS), f"вид читает поля всех ответов: {len(wanted)}")
    lost = [f"{name} {path}" for name, path in wanted if path not in seen.get(name, ())]
    judge(not lost, f"каждое поле, которое читает вид, служба отдаёт: {lost[:12]}")


SNAPSHOTS = {"панель": ("board.json", "live-map*.json", "server-letters.json"), "логи": ("process-dispatcher-view.json", "process-runs.jsonl", "tokens-daily.json", "tokens-totals.json", "account-usage.log")}


def show(port: int, root: Path) -> int:
    """Стенд для глаз: снимки берутся копией из VIEW_DATA_FROM, пропуск ложится в <каталог>/пропуск."""
    root.mkdir(parents=True)
    stand = Stand(root)
    for place, names in SNAPSHOTS.items() if os.environ.get("VIEW_DATA_FROM") else ():
        for found in (path for name in names for path in Path(os.environ["VIEW_DATA_FROM"]).glob(name)):
            shutil.copy2(found, root / place / found.name)
    for note in (ROOT / "память").glob("*.md"):
        shutil.copy2(note, stand.memory / note.name)
    write(root / "набор.txt", (CONFIG / "memory-set.txt").read_text(encoding="utf-8"))
    switches = {"DEPLOY_NEEDS_OWNER": 1, "PUBLISH_NEEDS_OWNER": 1, "MODULE_DEVELOPMENT": 1, "UPDATE_MODE": "ask", "PANEL_TUNNEL": 1,
                "AUTOMATION_LEVEL": "partial", "BACKGROUND_PROCESSES": "on", "LIVE_MAP_ENABLED": 1, "REVIZIA_ENABLED": 0, "SILENCE_MAX_MIN": 30,
                "ATTACHMENT_MAX_MB": 20, "LANG_LEVEL": "normal", "PANE_SEND_NOW": 0}
    write(root / "harness.conf", stand.conf() + "".join(f"{key}={value}\n" for key, value in switches.items()) + f'PANEL_UI_DIR="{os.environ["VIEW_DATA_UI"]}"\n')
    # Карта задач и состояние служб — настоящие, только на чтение: на выдуманных страница выглядит пустой.
    os.environ.update(PANEL_DEVMAP=str(ROOT / "dev-map.yaml"), PANEL_SYSTEMCTL="systemctl", HEARTBEAT_PERIODS="backup:1440 sentinel:5 update-watch:60")
    for door in ("PANEL_CGROUP_CHECKS", "PROCESS_STATE_CGROUP", "PROCESS_STATE_DOCKER"):
        del os.environ[door]
    for name, minutes in (("backup", 700), ("sentinel", 2), ("server-hygiene", 40), ("update-watch", 190)):
        touched = time.time() - minutes * 60
        os.utime(write(root / "сердце" / name, ""), (touched, touched))
    stand.serve(port)
    stand.server.ЗАПРОСОВ_В_МИНУТУ = 10_000          # снимки открывают десятки страниц подряд
    write(root / "пропуск", "").chmod(0o600)
    write(root / "пропуск", stand.owner["Cookie"].partition("=")[2])
    print(f"стенд: http://127.0.0.1:{port}", flush=True)
    threading.Event().wait()
    return 0


def main() -> int:
    if "--стенд" in sys.argv:
        port, root = sys.argv[sys.argv.index("--стенд") + 1:][:2]
        return show(int(port), Path(root))
    chosen = [sys.argv[sys.argv.index("--случай") + 1]] if "--случай" in sys.argv else list(CASES)
    if set(chosen) - set(CASES):
        print(f"нет случая {chosen}; есть: {', '.join(CASES)}")
        return 2
    with tempfile.TemporaryDirectory() as tmp:
        stand = Stand(Path(tmp))
        stand.serve()
        for name in chosen:
            try:
                CASES[name](stand)
            except Exception as error:          # noqa: BLE001 — сбой случая виден строкой и остальных не роняет
                judge(False, f"случай «{name}» оборвался: {type(error).__name__}: {error}")
    print(f"ДАННЫЕ ПРЕЖНИХ СТРАНИЦ: путей {total}, неудач {failures}")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
