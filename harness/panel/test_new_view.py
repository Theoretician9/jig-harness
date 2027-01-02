#!/usr/bin/env python3
"""Новый вид панели: вход, статика, данные обзора и запрет на файлы стороннего вида.

  1 — ключ PANEL_UI_DIR пуст, каталога нет или в нём нет index.html: ни одного нового адреса,
      прежние страницы и заголовки те же;
  2 — ключ задан: каждый новый адрес без входа отвечает 401 без данных и без текста вида;
  3 — из каталога вида не выйти: `..`, кодированные пути, ссылки, чужие расширения;
  4 — пропуск зрителя: только по подписи Telegram, сам себя не продлевает, прав панели не даёт;
  5 — обзор: битые и пустые снимки — «нет данных», а не ноль и не 500; почта, адрес сервера и
      имя учётной записи наружу не идут;
  7 — постановка версии: файлы сверены с описью и её отпечатком, каталог закрыт от записи группой;
  8 — снимок снимает настоящий сборщик (scripts/live-map.py) на стенде занятой, спокойной и новой копии:
      каждое поле, которое читает вид (harness/config/panel-view-fields.txt), в ответах есть;
  6 — файлов стороннего вида нет ни в репозитории, ни в пакете (отпечатки архива и слова лицензии).

Служба поднимается на свободном порту во временном каталоге. NEW_VIEW_SHOTS=<каталог> — сложить туда
ответы стенда: по ним проверяет себя сам вид, его код лежит отдельно.

Прогон:
    python3 harness/panel/test_new_view.py
"""
import base64
import contextlib
import grp
import hashlib
import http.client
import io
import json
import os
import re
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
# Дверь NEW_VIEW_CODE_DIR — каталог проверяемой службы: живость пробы доказывается на копии кода.
sys.path.insert(0, os.environ.get("NEW_VIEW_CODE_DIR") or str(HERE))
os.environ["PANEL_TG_SEND"] = ""

total = failures = 0


def judge(ok: bool, text: str) -> None:
    global total, failures
    total += 1
    failures += 0 if ok else 1
    print(("ок  · " if ok else "ПЛОХО · ") + text)


def finish():
    print(f"НОВЫЙ ВИД ПАНЕЛИ: путей {total}, неудач {failures}")
    sys.exit(1 if failures else 0)


# ── 6: файлов стороннего вида нет ────────────────────────────────────────────
PRINTS = [line.split() for line in
          (ROOT / "harness/config/panel-view-fingerprints.txt").read_text(encoding="utf-8").splitlines()
          if line and not line.startswith("#")]
FIELDS = ROOT / "harness/config/panel-view-fields.txt"
HASHES, SIZES = {row[0] for row in PRINTS}, {int(row[1]) for row in PRINTS}
LICENSE_WORDS = b"CodeXr" + b" UI License"      # из двух кусков: проба не должна найти сама себя
SOURCE_KINDS = {".js", ".jsx", ".mjs", ".css", ".html", ".md", ".svg", ".json"}


def foreign_files(paths) -> list:
    found = []
    for path in paths:
        try:
            if not path.is_file() or path.is_symlink():
                continue
            body = path.read_bytes() if path.stat().st_size in SIZES or path.suffix in SOURCE_KINDS else b""
        except OSError:
            continue
        if hashlib.sha256(body).hexdigest() in HASHES or LICENSE_WORDS in body:
            found.append(str(path))
    return found


judge(len(HASHES) >= 60, f"отпечатков архива: {len(HASHES)}")
tracked = subprocess.run(["git", "-c", "core.quotepath=false", "-C", str(ROOT), "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
                         capture_output=True, text=True).stdout.split("\0")
tracked = [ROOT / name for name in tracked if name]
if tracked:                                     # в распакованном пакете git нет: там судит обход ниже
    judge(not (bad := foreign_files(tracked)), f"в репозитории файлов стороннего вида нет ({len(tracked)} просмотрено): {bad[:3]}")
package = Path(os.environ.get("HARNESS_STARTER") or Path.home() / "starter" / "STARTER-PACKAGE")
if package.is_dir():
    inside = [Path(place) / name for place, folders, names in os.walk(package)
              if ".git" not in Path(place).parts for name in names]
    judge(not (bad := foreign_files(inside)), f"в пакете файлов стороннего вида нет ({len(inside)} просмотрено): {bad[:3]}")
with tempfile.TemporaryDirectory() as tmp:
    planted = Path(tmp) / "x.css"
    planted.write_bytes(b"/* " + LICENSE_WORDS + b" */")
    judge(foreign_files([planted]) == [str(planted)], "изменённый файл с пометкой лицензии пойман")

try:
    import server
    import vid
    import new_view
    import overview
except Exception as error:   # службы или нового вида нет — это ответ, а не трассировка
    judge(False, f"нового вида нет: {error}")
    finish()

from cryptography.hazmat.primitives import serialization  # noqa: E402
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey  # noqa: E402

KEY, BOT_ID = Ed25519PrivateKey.generate(), "777000111"
PUBKEY = KEY.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw).hex()
MARK = "ПРОБА-ВИДА-7731"
OUTSIDE = "СНАРУЖИ-КАТАЛОГА-4410"
MAILBOX, HOST, ACCOUNT = "proba@example.org", "203.0.113.77", "proba-uchetka"
OWNER = "100000001"


def init_data(user_id: int) -> str:
    """Данные запуска, подписанные так, как их подписывает Telegram (схема — tg_web_app.py)."""
    fields = {"auth_date": str(int(time.time())), "user": json.dumps({"id": user_id})}
    check = f"{BOT_ID}:WebAppData\n" + "\n".join(f"{k}={v}" for k, v in sorted(fields.items()))
    signature = base64.urlsafe_b64encode(KEY.sign(check.encode())).decode().rstrip("=")
    return urllib.parse.urlencode({**fields, "signature": signature})


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def get(path, headers=None, method="GET", body=None):
    server.ЧАСТОТА_ЧТЕНИЯ.следы.clear()
    conn = http.client.HTTPConnection("127.0.0.1", PORT, timeout=60)
    try:
        conn.request(method, path, body=body, headers=headers or {})
        answer = conn.getresponse()
        return answer.status, {k.lower(): v for k, v in answer.getheaders()}, answer.read().decode("utf-8", "replace")
    finally:
        conn.close()


def seal(folder: Path) -> str:
    """Опись сборки, как её кладёт сборщик вида; возврат — её отпечаток."""
    rows = [f"{hashlib.sha256(p.read_bytes()).hexdigest()}  {p.relative_to(folder).as_posix()}\n"
            for p in sorted(folder.rglob("*")) if p.is_file() and p.name != "SHA256SUMS"]
    write(folder / "SHA256SUMS", "".join(rows))
    return hashlib.sha256((folder / "SHA256SUMS").read_bytes()).hexdigest()


def write(path: Path, text) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text if isinstance(text, str) else json.dumps(text, ensure_ascii=False), encoding="utf-8")


SCRIPTS = next(p for p in (ROOT / "scripts", HERE.parent / "scripts") if (p / "test_branch_flow.py").exists())
ANSWERS = {"obzor": "/puls/obzor", "vetki": "/puls/vetki", "plan": "/puls/vetki/plan",
           "istoria": "/puls/vetki/istoria", "ranshe": "/puls/vetki/ranshe", "sdvigi": "/puls/vetki/sdvigi", "scena": "/puls/scena"}
PLAN = """карточки: cards.tsv
начало: 2026-12-01
шаги:
  У1: {что: "Поиск быстрее", даёт: "Письма найдутся сразу", готово: "ответ за секунду", печать: "0"}
  У2: {что: "Поиск по дате", даёт: "Старое найдётся", готово: "дата понята", печать: "0"}
этапы:
  - имя: "Порядок"
    номер: 0
    срок: 2026-12-02
    даёт: "Меньше ошибок"
    пункты:
      - {номер: 1, имя: "Очередь", даёт: "Ветки не стоят", откуда: "слова владельца", срок: 2026-12-02, карточки: [hr.one, hr.two, hr.done, hr.letter], новые: ["hr.evo-*"], счёт_писем: true, ждёт: "места"}
      - {номер: 2, имя: "Код", срок: 2099-01-01, карточки: [hr.code], файлы: {список: marks.yaml, кроме: "test_*", было: 3}}
  - {имя: "Скорость", номер: 1, срок: 2099-01-02, даёт: "Быстрее", шаги: [У1, У2]}
  - {имя: "Потом", номер: 2, срок: 2099-01-03, даёт: "Дальше", шаги: [У1]}
"""
CARDS = [("hr.one", "wip", "Поиск находит письма быстрее"), ("hr.two", "test", "Почта уходит сразу"), ("hr.done", "done", "Доска не мигает"),
         ("hr.code", "plan", "Длинные файлы короче"), ("hr.step", "plan", "Быстрый поиск"), ("hr.evo-new", "plan", "Письмо о сбое"),
         ("hr.letter", "plan", "Находка от kopiya: 2026-12-30-pismo.md"), ("hr.evo-raw", "plan", "Находка от kopiya: 2026-12-30-sboj.md"),
         ("hr.evo-fixed", "test", "Сбой исправлен")]
# Шаги открытой задачи и письмо, чья правка до сервера не доехала; заведено до начала плана — в его пункты не входит.
MORE = {"hr.one": 'checklist: [{label: "Поиск по теме", done: true}, {label: "Поиск по дате", done: false}]',
        "hr.evo-fixed": 'источник: "evolution:находки/kopiya/2026-11-30-sboj.md@1"'}


def field_paths(node, prefix="") -> set:
    """Все поля ответа путями: `выпуск.шаги[].имя`."""
    if isinstance(node, list):
        return set().union(*(field_paths(item, prefix + "[]") for item in node))
    if not isinstance(node, dict):
        return set()
    here = {f"{prefix}.{key}".lstrip(".") for key in node}
    return here.union(*(field_paths(value, f"{prefix}.{key}".lstrip(".")) for key, value in node.items()))


def feed_flow(stand, busy: bool) -> None:
    """Журналы, очередь и ветки копии: занятой — идут пачка, выпуск и установка; спокойной — выпуск не вышел."""
    base = stand.git("rev-parse", "HEAD")
    (stand.repo / "dev-plan.yaml").write_text(PLAN, encoding="utf-8")
    (stand.repo / "cards.tsv").write_text("id\tшаг\nhr.step\tУ1\n", encoding="utf-8")
    (stand.repo / "marks.yaml").write_text("scripts/a.py: 3000\n", encoding="utf-8")
    stand.train("day", 3 * 86400, решение="выпуск", состояние=2, тег="v0.9.0", срез_проекта=base)
    stand.train("day", 9000, решение="выпуск", состояние=2, тег="v1.0.0", срез_проекта=base)
    stand.commit("Поиск", "hr.one")
    stand.commit("Сбой", "hr.evo-fixed")
    for name, task in (("b1", "hr.one"), ("b2", "hr.two"), ("b3", "hr.evo-new"), ("b4", ""), ("b5", ""), ("b6", "")):
        stand.branch(name, f"Правка {name}: быстрый путь", task)
    stand.merge("слито", 4 * 86400, ветка="old", итог="слито")
    stand.merge("слито", 7000, ветка="b6", итог="слито")
    for ago in (900, 800):
        stand.merge("ворота", ago, ветка="b4", итог="ворота", причина="красные", красные=["сторож"])
    stand.request("готовы", "b5", причина="сообщение коммита без задачи")
    if busy:
        stand.row("deploy-results.jsonl", "deploy.result", 600, "error", тег="deploy-1", итог="откат")
        stand.pack("b1", "b2")
        stand.request("заявки", "b3", первой=True)
        stand.train("cut", 300, срез_проекта=stand.git("rev-parse", "HEAD"))
        stand.train("stage", 190, стадия="ворота", фаза="начало")
        (stand.log / "locks").mkdir()
        for name in ("release-train-day.lock", "merge-queue.lock", "locks/deploy.lock"):
            stand.lock(name)
        return
    stand.git("tag", "deploy-1")                     # отметка есть, а чем кончилась установка, не записано
    stand.request("держатся", "b3")
    stand.train("cut", 300, срез_проекта=stand.git("rev-parse", "HEAD"))
    stand.train("stage", 190, стадия="ворота", фаза="начало")
    stand.train("stage", 100, стадия="ворота", фаза="конец", код=1)
    stand.train("day", 90, решение="не поехал", состояние=3, причина="прошлого зелёного среза нет", красные="сторож")
    stand.train("skip", 30, причина="пропуск: срез не изменился")


def mark_papers(panel: Path, passed: bool) -> None:
    """Снимок доски с отметками гейта: по ним путь задачи узнаёт принятые бумаги."""
    steps = [{"шаг": "спека", "есть": passed, "путь": None}, {"шаг": "код", "есть": True, "путь": None}, {"шаг": "ревью_кода", "есть": False, "путь": None}]
    write(panel / "board.json", {"снято": moment(0), "беда": None, "задачи": [{"id": key, "статус": status, "шаги": steps} for key, status, _ in CARDS]})


def shoot(stand, root: Path, panel: Path) -> str:
    """Снимки настоящим сборщиком: первый без состояния вкладку не снимает, перед последним гейт принял бумагу.
    Возврат — чем кончился сбой."""
    rows = "".join(f'  - {{id: {key}, status: {status}, title: "{title}", заведено: "{"2026-11-30" if key == "hr.evo-fixed" else "2026-12-30"}", summary: "Суть"{", " + MORE[key] if key in MORE else ""}}}\n' for key, status, title in CARDS)
    write(stand.root / "dev-map.yaml", "tasks:\n" + rows)
    write(stand.root / "install.conf", f'PROJECT_NAME="proba-kopiya"\nLOG_DIR="{stand.log}"\nPROJECT_DIR="{stand.repo}"\nPANEL_STATE_DIR="{panel}"\n')
    write(stand.root / "harness.conf", 'RELEASE_TRAIN_AT="09:00"\nSTACK_BUILD_CMD="true"\n'
          f'EVOLUTION_DIR="{stand.root / "сеть"}"\nPUBLIC_BUILD_DIR="{stand.root / "сборка"}"\n')
    env = {**os.environ, "HARNESS_CONF": str(stand.root / "harness.conf"), "HARNESS_INSTALL_CONF": str(stand.root / "install.conf"),
           "LOG_DIR": str(stand.log), "HARNESS_LOG_DIR": str(stand.log), "HARNESS_EVENTS_STATE": str(stand.log / ".events"),
           "PROJECT_DIR": str(stand.repo), "HARNESS_DEVMAP": str(stand.root / "dev-map.yaml"), "LIVE_MAP_STATE_DIR": str(stand.root / "state")}
    for left in ("live-map-flow-changes.json", "live-map-scene.json"):
        (panel / left).unlink(missing_ok=True)
    write(panel / "agents" / "live.json", {"v": 1, "строки": [{"id": "a1", "вид": "помощник", "имя": "Чинит поиск", "задача": "hr.one",
                                                              "с": moment(600), "до": moment(5), "идёт": True}]})
    write(panel / "скорость.json", {"ts": moment(60), "добор": 0, "добор_почему": "начатых 9 при пределе 5", "к_взятию": []})
    for shot in range(4):                            # ветки обходит второй снимок вкладки
        mark_papers(panel, shot == 3)
        done = subprocess.run([sys.executable, str(SCRIPTS / "live-map.py"), "--один-снимок"], env=env, capture_output=True, text=True, timeout=120)
        if done.returncode:
            return done.stderr[-300:]
    return ""


LEGACY_POLICY = "default-src 'self'; style-src 'self' 'unsafe-inline'; frame-ancestors "
NEW = ["/puls/obzor", "/puls/karta", "/puls/propusk", "/puls/vid/index.html", "/puls/vid/assets/app-1.js", "/prezhnyaya"]

with tempfile.TemporaryDirectory() as tmp:
    root = Path(tmp)
    built, logs, panel = root / "вид", root / "логи", root / "панель"
    write(built / "index.html", f"<!doctype html><title>{MARK}</title>")
    write(built / "assets/app-1.js", f"// {MARK}")
    write(built / "notes.md", OUTSIDE)
    write(built / "assets/app-1.js.map", OUTSIDE)
    write(root / "secret.js", OUTSIDE)
    seal(built)
    (logs / "inbox" / "обработано").mkdir(parents=True)
    panel.mkdir()

    def configure(value) -> None:
        line = "" if value is None else f'PANEL_UI_DIR="{value}"\n'
        write(root / "harness.conf", f'TG_BOT_ID="{BOT_ID}"\nTG_WEBAPP_PUBKEY="{PUBKEY}"\n{line}')

    configure(None)
    write(root / "install.conf", f'PROJECT_NAME="proba-kopiya"\nTG_CHAT_ID="{OWNER}"\nLOG_DIR="{logs}"\nPROJECT_DIR="{root}"\n')
    os.environ.update(HARNESS_CONF=str(root / "harness.conf"), HARNESS_INSTALL_CONF=str(root / "install.conf"),
                      LOG_DIR=str(logs), PANEL_STATE_DIR=str(panel), PANEL_SECRETS_DIR=str(root / "секреты"),
                      SECRETS_DIR=str(root / "секреты"), PROJECT_DIR=str(root), PANEL_DEVMAP=str(root / "нет.yaml"),
                      PANEL_BOARD=str(panel / "board.json"), PANEL_LIVE_MAP=str(panel / "live-map.json"))
    PORT = free_port()
    service = server.собрать(порт=PORT)
    threading.Thread(target=service.serve_forever, daemon=True).start()
    entered = {"Cookie": f"{server.ИМЯ_ПРОПУСКА}={server.вход().обменять(server.вход().выдать_токен(OWNER), '1.1.1.1')}"}

    # ── 1: вида нет — панель прежняя ─────────────────────────────────────────
    unknown = get("/takoj-net", entered)
    for name, value in (("ключа нет", None), ("ключ пуст", ""), ("каталога нет", root / "пусто"),
                        ("нет index.html", logs), ("путь не от корня", "вид")):
        configure(value)
        answers = [get(path, entered) for path in NEW]
        judge(all((code, body) == (404, unknown[2]) for code, _, body in answers),
              f"{name}: новые адреса — 404, как любой чужой: {[a[0] for a in answers]}")
        code, headers, body = get("/puls", entered)
        judge((code, body) == (200, vid.live_map_page()) and headers["content-security-policy"] ==
              LEGACY_POLICY + "'self' https://web.telegram.org" and "/puls/app.js" in body, f"{name}: /puls прежний")
        code, _, body = get("/puls")
        judge((code, body) == (401, vid.live_map_login()) and "propusk" not in body, f"{name}: /puls без входа прежний")
        code, headers, body = get("/", entered)
        judge(code == 200 and MARK not in body and 'name="csrf"' in body and
              headers["content-security-policy"] == LEGACY_POLICY + "'none'", f"{name}: главная прежняя")

    broken = root / "поломки"
    for name in ("нет-index", "нет-описи", "опись-не-та", "лишний", "ссылка", "без-прав", "файл-без-прав"):
        write(broken / name / "a.js", "1")
        if name != "нет-index":
            write(broken / name / "index.html", MARK)
        seal(broken / name)
    (broken / "пустой").mkdir()
    (broken / "нет-описи/SHA256SUMS").unlink()
    write(broken / "опись-не-та/SHA256SUMS", "мусор")
    write(broken / "лишний/zlo.js", OUTSIDE)
    os.symlink(root / "secret.js", broken / "ссылка/link.js")
    os.symlink(root / "снесён", broken / "битая")
    (broken / "без-прав").chmod(0)
    (broken / "файл-без-прав/a.js").chmod(0)
    (broken / "закрыт/вид").mkdir(parents=True)
    (broken / "закрыт").chmod(0)
    for name in ("нет-index", "пустой", "нет-описи", "опись-не-та", "лишний", "ссылка", "битая", "без-прав", "файл-без-прав", "закрыт/вид"):
        if os.geteuid() == 0 and "прав" in name + "закрыт":
            continue                                 # для root прав нет: случай судит обычная учётка
        (panel / "панель.jsonl").unlink(missing_ok=True)
        configure(broken / name)
        try:
            codes = [get(path)[0] for path in ("/vhod?t=x", "/zapasnoj", "/", "/puls")] + [get("/", entered)[0], get("/puls/obzor", entered)[0]]
            same = get("/puls", entered)[2] == vid.live_map_page()
        except (OSError, http.client.HTTPException) as error:
            codes, same = [f"обрыв: {error}"], False
        trace = (panel / "панель.jsonl").read_text(encoding="utf-8") if (panel / "панель.jsonl").exists() else ""
        judge(codes == [200, 200, 200, 401, 200, 404] and same and trace.count("вид панели не принят") == 1,
              f"вид «{name}» не читается: панель прежняя, вход работает, в журнале одна строка: {codes}")
    for name in ("без-прав", "закрыт"):
        (broken / name).chmod(0o700)

    # ── 2: без входа — 401 и ни байта ────────────────────────────────────────
    os.symlink(built, root / "current")
    configure(root / "current")       # так вид стоит на копии: ссылка на каталог версии
    judge(get("/puls/vid/assets/app-1.js", entered)[0] == 200, "каталог, заданный ссылкой на версию, работает")
    configure(built)
    for path in NEW:
        code, _, body = get(path)
        judge(code == 401 and MARK not in body and "снято" not in body, f"{path} без входа: {code}")
        code, _, body = get(path, {"Cookie": "panel=x.y; panel_vid=z", "Authorization": "tma user=1&signature=x"})
        judge(code == 401 and MARK not in body and "снято" not in body, f"{path} с поддельным входом: {code}")
    code, _, body = get("/puls")
    judge(code == 401 and MARK not in body and "/puls/propusk.js" in body, f"/puls без входа: {code}, зовёт обмен подписи")
    code, _, body = get("/")
    judge(MARK not in body and body == vid.гость(), "главная без входа — прежняя страница гостя")
    code, headers, body = get("/puls/propusk.js")
    judge(code == 200 and body == new_view.SCRIPT and MARK not in body, "скрипт обмена открыт и данных не несёт")

    for path, ancestors in (("/", "'none'"), ("/puls", "'self' https://web.telegram.org")):
        code, headers, body = get(path, entered)
        policy = headers["content-security-policy"]
        judge(code == 200 and MARK in body, f"{path} со входом — новый вид: {code}")
        judge("script-src 'self';" in policy and "unsafe" not in policy and "default-src 'none'" in policy
              and policy.endswith("frame-ancestors " + ancestors), f"{path}: политика строгая, фрейм {ancestors}")
    fresh = [get(path, entered)[1]["cache-control"] for path in ("/", "/puls", "/puls/vid/index.html")]
    judge(fresh == ["no-store"] * 3, f"страница не кешируется, иначе откат не дошёл бы до владельца: {fresh}")
    code, headers, body = get("/puls/vid/assets/app-1.js", entered)
    judge(code == 200 and headers["content-type"].startswith("text/javascript") and "private" in headers["cache-control"]
          and headers["x-content-type-options"] == "nosniff", "скрипт вида: тип, частный кеш, nosniff")
    code, _, body = get("/prezhnyaya", entered)
    judge(code == 200 and 'name="csrf"' in body and MARK not in body and "Выйти" in body, "прежняя главная доступна по своему адресу")
    links = sorted(set(re.findall(r'href="(/[^"]+)"', body)))
    opened = {link: get(link, entered)[0] for link in links}
    judge(links == ["/karta", "/pamyat", "/processy", "/puls", "/ustrojstvo"] and set(opened.values()) == {200},
          f"с прежней главной открываются все её страницы: {opened}")
    code, _, body = get("/prezhnyaya?iz=telegram", entered)
    judge(code == 200 and "Выйти" not in body and 'action="/vyjti"' not in body and 'name="csrf"' in body,
          "из Telegram кнопки «Выйти» нет: подпись всё равно даст новый пропуск; остальное на месте")
    code, _, body = get("/puls/karta", entered)
    judge((code, body) == (200, vid.map_only_page()), "живая карта — своя страница без второй вкладки")

    # ── 3: выход из каталога ─────────────────────────────────────────────────
    for path in ("../secret.js", "..%2fsecret.js", "%2e%2e/secret.js", "assets/../../secret.js", "assets/%2e%2e/index.html",
                 "..%252fsecret.js", "/etc/passwd", "%2fetc%2fpasswd", "link.js", "dir/%D1%82%D0%B0%D0%B9%D0%BD%D0%B0.js", "notes.md", "assets/app-1.js.map", "assets", ".", "..", "index.html%00.js",
                 "assets\\..\\index.html"):
        code, _, body = get("/puls/vid/" + path, entered)
        judge(code == 404 and OUTSIDE not in body and "root:" not in body, f"вид/{path!r}: {code}")

    # ── 4: пропуск зрителя ───────────────────────────────────────────────────
    signed = {"Authorization": "tma " + init_data(int(OWNER))}
    guest = {"Cookie": get("/puls/propusk", signed)[1]["set-cookie"].split(";")[0]}
    code, _, body = get("/prezhnyaya?iz=telegram", guest)
    judge(code == 401 and "напишите боту слово" in body and 'name="csrf"' not in body,
          f"из Telegram без входа в панель прежняя главная не открыта, сказано, как войти: {code}")
    code, headers, body = get("/puls/propusk", signed)
    cookie = headers.get("set-cookie", "")
    judge(code == 200 and all(w in cookie for w in ("HttpOnly", "Secure", "SameSite=None", "Partitioned", "Path=/puls;")),
          f"подпись владельца меняется на пропуск: {code}")
    value = cookie.split(";")[0]
    judge(value.partition("=")[2] not in body, "пропуска нет в теле ответа")
    get("/puls/propusk", {"Authorization": "tma " + init_data(int(OWNER) + 7)})
    trace = "".join(path.read_text(encoding="utf-8") for path in panel.glob("панель.jsonl"))
    judge("пропуск зрителя выдан" in trace and "открыл не владелец" in trace, "выдача пропуска и отказ записаны в журнал панели")
    judge(value.partition("=")[2] not in trace and "signature" not in trace and signed["Authorization"][4:] not in trace,
          "ни пропуска, ни подписи в журнале нет")
    viewer = {"Cookie": value}
    for path in ("/puls", "/puls/vid/index.html", "/puls/obzor", "/puls/karta"):
        judge((code := get(path, viewer)[0]) == 200, f"зритель открывает {path}: {code}")
    judge(get("/puls/snimok", viewer)[0] == 503, "зритель читает снимок карты (его тут нет — 503)")
    code, headers, _ = get("/puls/propusk", viewer)
    judge(code == 401 and "set-cookie" not in headers, f"пропуск сам себя не продлевает: {code}")
    judge(get("/prezhnyaya", viewer)[0] == 401 and MARK not in get("/", viewer)[2], "зрителю закрыта прежняя главная")
    for path in ("/sostoyanie", "/nastrojki", "/pamyat", "/karta"):
        judge((code := get(path, viewer)[0]) == 401, f"зрителю закрыто {path}: {code}")
    form = {**viewer, "Content-Type": "application/x-www-form-urlencoded"}
    judge((code := get("/kljuch", form, "POST", "csrf=x")[0]) == 401, f"зритель не пишет настройки: {code}")
    stranger = {"Authorization": "tma " + init_data(int(OWNER) + 1)}
    judge(get("/puls/propusk", stranger)[0] == 401 and get("/puls/obzor", stranger)[0] == 401, "чужая подпись — 401")
    judge(get("/puls/obzor", signed)[0] == 200, "подпись владельца сама открывает обзор")
    for key in list(new_view._passes):
        new_view._passes[key] = time.time() - 1
    judge(get("/puls/obzor", viewer)[0] == 401, "истёкший пропуск — 401")
    viewer = {"Cookie": get("/puls/propusk", signed)[1]["set-cookie"].split(";")[0]}
    configure("")
    judge(get("/puls/snimok", viewer)[0] == 401, "вид выключен — пропуск зрителя не действует")
    configure(built)
    new_view.forget()
    judge(get("/puls/obzor", viewer)[0] == 401, "после «выйти» пропуск не действует")

    # Кнопка «Настройки и управление» из Telegram: после входа человек попадает туда, куда шёл.
    human = {"User-Agent": "Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) AppleWebKit/605.1.15 Safari/604.1"}

    def by_link(cookie="", tail=""):
        token = server.вход().выдать_токен(OWNER)
        code, headers, _ = get(f"/vhod?t={token}{tail}", {**human, "Cookie": cookie})
        return code, headers.get("location"), server.ИМЯ_ПРОПУСКА + "=" in headers.get("set-cookie", "")

    for going in ("/prezhnyaya?iz=telegram", "/prezhnyaya"):
        code, headers, _ = get(going)
        mark = headers.get("set-cookie", "")
        judge(code == 401 and all(word in mark for word in ("HttpOnly", "Secure", "SameSite=Lax", "Path=/;", "Max-Age=600")) and "/prezh" not in mark,
              f"{going} без входа: цель запомнена именем, а не адресом: {mark}")
        back = mark.split(";")[0]
        judge((found := by_link(back)) == (303, going, True), f"вход по ссылке возвращает на {going}: {found}")
        judge(by_link(back, "&dalee=/puls")[1] == "/puls", "названное в самой ссылке важнее запомненного")
        name = back.partition("=")[0]
        code, headers, _ = get("/vhod", {"Content-Type": "application/x-www-form-urlencoded", "Cookie": back}, "POST",
                               "t=" + server.вход().выдать_токен(OWNER))
        judge((code, headers.get("location")) == (303, going), f"вход формой возвращает туда же: {code} {headers.get('location')}")
        reserve = server.вход().завести_запасной_код()
        form = {"Content-Type": "application/x-www-form-urlencoded", "Cookie": back}
        body = urllib.parse.urlencode({"код": reserve})
        get("/zapasnoj", form, "POST", body)
        server.вход().сдвинуть_заявку(-server.login.ЗАПАСНОЙ_ЖДЁТ_СЕК - 1)
        server.ЧАСТОТА_ВХОДА.следы.clear()
        code, headers, _ = get("/zapasnoj", form, "POST", body)
        judge((code, headers.get("location")) == (303, going), f"запасной вход возвращает туда же: {code} {headers.get('location')}")
        server.ЧАСТОТА_ВХОДА.следы.clear()
    for value in ("https://zlo.example", "//zlo.example", "/pamyat", "/prezhnyaya", "%2Fprezhnyaya", ""):
        judge((found := by_link(f"{name}={value}")) == (303, "/", True), f"чужая цель {value!r} — на главную: {found}")
    judge(by_link("", "&dalee=/prezhnyaya")[1] == "/" and by_link("", "&dalee=//zlo.example")[1] == "/", "адрес из запроса вне списка — на главную")
    configure("")
    judge(by_link(back)[1] == "/", "вид сняли — запомненной страницы нет, вход ведёт на главную")
    configure(built)

    # ── 5: данные обзора ─────────────────────────────────────────────────────
    def summary():
        code, _, body = get("/puls/obzor", entered)
        return code, json.loads(body), body

    code, data, _ = summary()
    judge(code == 200 and data["беда"] and data["помощники"] is None and data["задачи"] is None and data["ждут_слова"] is None,
          "снимков нет: беда словами и None, а не нули")
    for name, text in (("не JSON", "{обрыв"), ("пустой", ""), ("не словарь", "[1]"), ("без полей", "{}"), ("число", "7"),
                       ("чужие типы", '{"снято":"2026-12-30T10:00:00+05:00","период_с":60,"объекты":[1,{"id":"machine","внутри":7}],"исполнители":{}}')):
        write(panel / "live-map.json", text)
        write(panel / "board.json", text)
        code, data, _ = summary()
        judge(code == 200 and data["нагрузка"] is None and data["задачи"] is None, f"снимки «{name}»: {code}, выдуманных чисел нет")
    write(panel / "account-status.json", {"accounts": [{"name": ACCOUNT, "label": ACCOUNT}]})
    title = f"<img src=x onerror=1> {MAILBOX} на {HOST} у {ACCOUNT}"
    write(panel / "live-map.json", {
        "снято": time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime()), "период_с": 60, "тайна": OUTSIDE,
        "объекты": [{"id": "machine", "строки": [], "внутри": {"нагрузка": 7.5, "ядер": 8, "места": {"занято": 1, "всего": 3},
                                                             "сторожа": {"живы": 3, "молчат": ["ночные"]}}},
                    {"id": "checks", "строки": ["за час 16 зелёных, 3 красных"], "внутри": {}},
                    {"id": "fuel", "строки": [f"аккаунт {ACCOUNT}"],
                     "внутри": {"доля": 85, "сброс": "2027-01-02T00:00:00+05:00", "аккаунты": [{"имя": ACCOUNT}]}}],
        "исполнители": [{"название": title, "этап": "работа", "с": "2026-12-30T10:00:00+05:00", "вызов": OUTSIDE}]})
    write(panel / "board.json", {"задачи": [
        {"id": "a", "название": f"Спека {MAILBOX} ghp_{'A1b2C3d4E5f6' * 3} /var/lib/x/klyuch-proba", "статус": "wip", "пилюли": ["ждёт твоего слова по спеке, отправлена 30.12"]},
        {"id": "b", "название": "Другая", "статус": "test", "пилюли": ["ждёт: места"]}]})
    code, data, body = summary()
    judge(data["нагрузка"] == {"занято": 7.5, "ядер": 8, "места": {"занято": 1, "всего": 3}} and data["молчат"] == ["служба без описания"]
          and data["проверки"] == {"зелёных": 16, "красных": 3} and data["лимит"]["доля"] == 85 and not data["устарел"],
          "числа обзора взяты из снимка карты")
    judge(data["задачи"] == {"wip": 1, "test": 1, "plan": 0, "беклог": 0} and len(data["ждут_слова"]) == 1,
          "задачи и ожидания слова взяты с доски")
    judge(not [w for w in (MAILBOX, HOST, ACCOUNT, OUTSIDE, "ghp_", "klyuch-proba") if w in body], "почты, ключа, адреса, учётной записи и лишних полей нет")
    judge((data["копия"], data["v"]) == ("proba-kopiya", 1) and data["снято"], "ответ несёт имя копии, версию формата и время снимка")
    judge(data["разделы"] == ["overview", "map"], f"раздел без данных не назван: {data['разделы']}")
    now_text = time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime())
    quiet = {"сейчас": {"слияние": None}, "выпуск": {"идёт": False, "последний": None, "отказ": None, "следующий": "Выпуски выключены"},
             "выкаты": {"идёт": False, "последний": None}, "пачка": None, "очередь": [], "готовы": [], "вернулись": []}
    for name, flow, plan, wanted in (
            ("копия без очереди, выпусков и плана", quiet, {"план": None}, ["overview", "map"]),
            ("копия со своими выкатами", {**quiet, "выкаты": {"последний": {"ts": 1}}}, {}, ["overview", "releases", "map"]),
            ("снимков нет", None, None, ["overview", "map"]),
            ("всё есть", {**quiet, "очередь": [{"ветка": "x"}], "выпуск": {"последний": {"тег": "v1"}}}, {"план": {"сейчас": {}}},
             ["overview", "plan", "branches", "releases", "map"]),
            ("оборванные снимки", '{"снято": "2026-', '{"план": {', ["overview", "plan", "branches", "releases", "map"]),
            ("не те данные", [1], [2], ["overview", "plan", "branches", "releases", "map"])):
        for file, part in (("live-map-flow.json", flow), ("live-map-flow-plan.json", plan)):
            (panel / file).unlink(missing_ok=True)
            if part is not None:
                write(panel / file, {"снято": now_text, "период_с": 60, **part} if isinstance(part, dict) else part)
        answer = summary()[1]
        judge(answer["разделы"] == wanted, f"разделы, {name}: {answer['разделы']}")
        broken = name in ("оборванные снимки", "не те данные")
        troubles = [(answer["источники"].get(key) or {}).get("беда") for key in ("ветки", "план")]
        judge([bool(text) for text in troubles] == [broken] * 2, f"{name}: беда {'названа' if broken else 'не выдумана'}: {troubles}")
    write(panel / "live-map-flow.json", {**quiet, "снято": "2026-12-01T00:00:00+00:00", "период_с": 60})
    judge((summary()[1]["источники"].get("ветки") or {}).get("устарел") is True, "старый снимок веток назван устаревшим")
    works = ({"описание": "чинит пробу", "название": "Задача"}, {"название": "понять"}, {"название": "-"}, {})
    judge([overview._work(row) for row in works] == ["Чинит пробу", "Понять", "Служебная работа", "Служебная работа"],
          "помощник назван описанием запуска")
    token, secret_path = "ghp_" + "A1b2C3d4E5f6" * 3, "/srv/proba/klyuchi/klyuch-proba"
    cleaned = overview._scrubber()(f"потому {token} и {secret_path} конец")
    judge(token not in cleaned and "klyuch-proba" not in cleaned and cleaned.endswith("конец"),
          f"ключ и путь файла в тексте скрыты: {cleaned}")
    hosts = ("203.0.113.77", "2001:db8::1", "fe80::1ff:fe23:4567:890a", "::ffff:203.0.113.77", "harness.203-0-113-77.sslip.io",
             "2001:DB8:0:0:8:800:200C:417A")
    left = [host for host in hosts if re.search(r"203.0.113.77|2001|fe80|ffff", overview._scrubber()(f"сервер {host}, порт"), re.I)]
    judge(not left, f"адрес сервера скрыт в любом виде: {left}")
    plain = "Снимок 2026-12-30 17:24:05, 10-15 минут, и/или v0.33.1, std::vector"
    judge(overview._scrubber()(plain) == plain, "время, дата, версия и дробь адресом не считаются")
    long_text = overview.shorten("слово " * 60)
    judge(long_text.endswith("слово…") and len(long_text) <= overview.TITLE_LIMIT + 1 and overview.shorten("слово") == "слово",
          "длинное название — по целому слову с многоточием")
    names, modes, seen = ["nightly-gates", "backup", "нет-такой"], overview.harness_modes, {}
    kept = modes.current_mode
    for mode in ("хакатон", ""):
        modes.current_mode = lambda mode=mode: mode
        seen[mode] = overview._silent(names, str)
    modes.current_mode = kept
    judge(seen["хакатон"] == ["Суточная копия данных", "служба без описания"] and len(seen[""]) == 3,
          f"выключенное режимом — не поломка, имена словами: {seen['хакатон']}")

    judge(data["просьбы"] is None and data["вопрос"] is None and data["источники"]["просьбы"]["беда"] and data["источники"]["вопрос"]["беда"],
          "журнала просьб нет — беда словами, а не «просьб нет»")
    judge(set(data["источники"]) == {"карта", "доска", "ветки", "план", "просьбы", "вопрос"} and
          all(set(row) == {"снято", "устарел", "беда"} for row in data["источники"].values()), "у каждого источника время, «устарел» и беда")

    def stale():
        found = summary()[1]
        return found["источники"]["карта"]["устарел"], found["источники"]["доска"]["устарел"], found["устарел"]

    card, board = (json.loads((panel / name).read_text(encoding="utf-8")) for name in ("live-map.json", "board.json"))
    moment = lambda ago: time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime(time.time() - ago))  # noqa: E731
    judge(stale() == (False, True, False), "доска без времени снимка — устаревшая, карта свежая")
    write(panel / "board.json", {**board, "снято": moment(60)})
    judge(stale() == (False, False, False), "свежие карта и доска устаревшими не названы")
    write(panel / "board.json", {**board, "снято": moment(3 * 86400), "беда": f"карта не прочитана: {MAILBOX}"})
    old = summary()[1]["источники"]["доска"]
    judge(stale() == (False, True, False) and "карта не прочитана" in old["беда"] and MAILBOX not in old["беда"] and old["снято"],
          "доска трёхдневной давности названа устаревшей, её беда сказана")
    write(panel / "live-map.json", {**card, "снято": moment(181)})
    judge(stale() == (True, True, True), "карта старше трёх своих периодов — устаревшая")
    write(panel / "live-map.json", {**card, "снято": moment(0)})
    write(panel / "board.json", {"снято": moment(0), "задачи": [{"id": "c", "статус": "plan"}] * 5})
    judge(summary()[1]["задачи"]["plan"] == 5, "доску переписали — числа новые")

    def stamp(ago):
        return time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime(time.time() - ago))

    def journal(name, rows):
        write(logs / name, "\n".join(json.dumps(row, ensure_ascii=False) for row in rows) + "\n{обрыв")

    asks = [("ждёт", "уборка-деревьев", 60), ("отвечена", "пуш", 60), ("старая", "пуш", 90000), ("не ушла", "пуш", 60), ("план", "спека", 60)]
    journal("consent-requests.jsonl", [{"ts": stamp(ago), "event": "consent.request", "data": {
        "nonce": key, "вид": kind, "цель": OUTSIDE, "почему": f"потому {key} {token} {secret_path}"}} for key, kind, ago in asks])
    journal("consent-buttons.jsonl", [{"event": "consent.sent", "data": {"nonce": key}} for key, _, _ in asks if key != "не ушла"]
            + [{"event": "consent.no", "data": {"nonce": "отвечена"}}])
    journal("tg_out.jsonl", [{"ts": stamp(30), "kind": "вопрос", "text": "Что выбрать?"}, {"ts": stamp(10), "kind": "ответ", "text": "x"}])
    write(logs / f"inbox/обработано/{time.time() - 100:.3f}.txt", "раньше вопроса")
    _, data, body = summary()
    judge([(a["что"], a["почему"]) for a in data["просьбы"]] == [("Согласие: уборка деревьев", "потому ждёт <СКРЫТО> (файл)")] and OUTSIDE not in body,
          f"названы только живые просьбы без ответа, предмет скрыт: {len(data['просьбы'])}")
    judge((data["вопрос"] or {}).get("что") == "Что выбрать?" and data["источники"]["вопрос"]["беда"] is None, "вопрос, после которого письма не было, ждёт ответа")
    if os.geteuid():                                 # для root закрытых файлов нет
        (logs / "tg_out.jsonl").chmod(0)
        overview._parsed.clear()
        closed = summary()[1]
        (logs / "tg_out.jsonl").chmod(0o600)
        judge(closed["вопрос"] is None and closed["источники"]["вопрос"]["беда"] and closed["источники"]["просьбы"]["беда"] is None,
              f"журнал закрыт — беда названа у своего источника: {closed['источники']['вопрос']['беда']}")
    write(logs / f"inbox/{time.time() - 5:.3f}.txt", "ответ")
    judge(summary()[1]["вопрос"] is None, "после письма владельца вопрос ждущим не считается")
    judge(data["помощники"][0]["название"].startswith("<img"), "чужой текст отдан как текст JSON: разметку из него не делают")

    # ── 8: ответы на снимке настоящего сборщика ──────────────────────────────
    sys.path.insert(0, str(SCRIPTS))
    import test_branch_flow
    wanted = [line.split(maxsplit=1) for line in FIELDS.read_text(encoding="utf-8").splitlines() if line and not line.startswith("#")]
    judge({name for name, _ in wanted} == set(ANSWERS), f"вид читает поля всех ответов: {len(wanted)}")
    seen, shots = {name: set() for name in ANSWERS}, os.environ.get("NEW_VIEW_SHOTS")
    viewer = {"Cookie": get("/puls/propusk", signed)[1]["set-cookie"].split(";")[0]}
    every, bodies = ["overview", "scene", "plan", "branches", "releases", "map"], {}
    for name, busy, sections in (("занятая", True, every), ("спокойная", False, every), ("новая", None, ["overview", "map"])):
        (root / name).mkdir()
        stand = test_branch_flow.Stand(root / name)
        if busy is not None:
            feed_flow(stand, busy)
        trouble = shoot(stand, root, panel)
        judge(not trouble, f"{name} копия: снимок снят настоящим сборщиком {trouble}")
        answers = {key: get(address, viewer) for key, address in ANSWERS.items()}
        if busy is None:                             # плана у копии нет — нет ни его сдвигов, ни сети проектов
            judge([answers.pop(key)[0] for key in ("sdvigi", "scena")] == [503, 503], f"{name}: плана нет — сдвигов и сети проектов нет, и это не пустой список")
        judge({code for code, _, _ in answers.values()} == {200}, f"{name}: зрителю отданы все ответы: {[a[0] for a in answers.values()]}")
        bodies[name] = {key: json.loads(body) for key, (_, _, body) in answers.items()}
        judge(all((body.get("v"), body.get("копия"), body.get("устарел")) == (1, "proba-kopiya", False) and body.get("снято") for body in bodies[name].values()),
              f"{name}: у каждого ответа версия, имя копии и время, снимок свежий: {[(b.get('v'), b.get('копия'), b.get('устарел')) for b in bodies[name].values()]}")
        judge(bodies[name]["obzor"]["разделы"] == sections, f"{name}: разделы — те, где есть данные: {bodies[name]['obzor']['разделы']}")
        judge(bodies[name]["vetki"]["выпуск"]["идёт"] == bool(busy) == bool(bodies[name]["vetki"]["пачка"]), f"{name}: стенд построен, как задуман")
        for key, body in bodies[name].items():
            seen[key] |= field_paths(body)
            if shots:
                write(Path(shots) / name / f"{key}.json", body)
    lost = [f"{name} {path}" for name, path in wanted if path not in seen.get(name, ())]
    judge(not lost, f"каждое поле, которое читает вид, сборщик отдаёт: {lost[:12]}")
    judge(bodies["занятая"]["plan"]["план"]["этапы_полны"] is True, "история и отметки гейта прочитаны — процент полный")
    moved = [(row["id"], row["что"], row["стало"]["этап"]) for change in bodies["занятая"]["sdvigi"]["изменения"] for row in change["задачи"]]
    judge(("hr.one", "вперёд", "код") in moved, f"гейт принял описание — задача сдвинулась на следующий этап: {moved}")
    failed = [row for row in bodies["занятая"]["istoria"]["история"] if row["вид"] == "выкат"]
    judge([row.get("успех") for row in failed] == [False], f"неудачная установка узнаётся полем, а не словами заголовка: {failed}")
    page = get("/puls/karta", viewer)[2]
    judge('src="/puls/app.js"' in page and "vetki" not in page, "карта в новом виде — без второй вкладки: её разделы у вида свои")
    judge(vid.live_map_page().count("data-tab=") == 2 and "/puls/vetki.js" in vid.live_map_page(), "прежняя страница карты — с обеими вкладками")
    service.shutdown()

    # ── 7: постановка версии ─────────────────────────────────────────────────
    try:
        import view_install
    except ImportError as error:
        judge(False, f"постановки версии нет: {error}")
        finish()
    release, place = root / "сборка", root / "панель/ui"

    def install(version, finger):
        said = io.StringIO()
        with contextlib.redirect_stdout(said), contextlib.redirect_stderr(said):
            code = view_install.main([str(release), version, finger, "--место", str(place)])
        return code, said.getvalue()

    def service_group(name, shown=place / "current"):
        write(root / "harness.conf", f'EVENTS_GROUP="{name}"\nPANEL_UI_DIR="{shown}"\n')

    # Группа службы должна отличаться от основной группы пробы, иначе потерянное наследование не видно.
    others = [group for group in os.getgroups() if group != os.getegid()]
    shared = others[0] if others else os.getegid()
    if not others:
        print("не проверено · у учётки пробы одна группа: наследование группы судится только по биту каталогов")
    os.chown(panel, -1, shared)
    panel.chmod(0o2770)
    service_group(grp.getgrgid(shared).gr_name)
    write(release / "index.html", "<!doctype html>1")
    write(release / "assets/a.js", "1")
    write(release / "assets/deep/b.js", "1")
    first = seal(release)
    old_mask = os.umask(0o002)
    group_name = grp.getgrgid(shared).gr_name
    for name, shown in (("служба читает вид из другого места", root / "другое/current"), ("ключ вида пуст", "")):
        service_group(group_name, shown)
        code, said = install("1.0.0", first)
        judge(code == 1 and "PANEL_UI_DIR" in said and not place.exists(), f"{name}: отказ, места не тронуто: {code} {said.strip()[:120]}")
    service_group(group_name)
    code, said = install("1.0.0", first)
    os.umask(old_mask)
    laid = [place, *(place / "1.0.0").rglob("*"), place / "1.0.0"]
    modes = sorted({(p.is_dir(), oct(p.lstat().st_mode & 0o7777)) for p in laid})
    judge(code == 0 and os.readlink(place / "current") == "1.0.0" and (place / "current/assets/a.js").read_text() == "1",
          f"версия поставлена: {code} {said.strip()}")
    judge(str(place / "current") in said, "сказано, куда поставлено")
    judge(modes == [(False, "0o640"), (True, "0o2750")], f"каталоги закрыты от записи группой и передают группу: {modes}")
    judge({p.lstat().st_gid for p in laid} == {shared}, f"вся версия — группы службы, вложенное тоже: {sorted({p.lstat().st_gid for p in laid})}, ждали {shared}")
    for name, spoil in (("чужой отпечаток описи", lambda: "0" * 64),
                        ("отпечаток пуст", lambda: ""),
                        ("файл подменён", lambda: (write(release / "assets/a.js", "зло"), first)[1]),
                        ("лишний файл", lambda: (write(release / "assets/a.js", "1"), write(release / "zlo.js", "1"), first)[2]),
                        ("файла нет", lambda: ((release / "zlo.js").unlink(), (release / "assets/a.js").unlink(), first)[2]),
                        ("ссылка вместо файла", lambda: (os.symlink(root / "secret.js", release / "assets/a.js"), first)[1])):
        code, said = install("1.0.1", spoil())
        judge(code == 1 and os.readlink(place / "current") == "1.0.0" and not (place / "1.0.1").exists()
              and sorted(p.name for p in place.iterdir()) == ["1.0.0", "current"], f"{name}: отказ, стоит прежняя: {said.strip()[:90]}")
    (release / "assets/a.js").unlink()
    write(release / "assets/a.js", "1")
    alien = next(group.gr_name for group in grp.getgrall() if group.gr_gid not in {*os.getgroups(), os.getegid()})
    for name, group in (("версию служба не прочтёт", alien), ("группы службы нет", "net-takoj-gruppy"), ("группа не названа", "")):
        service_group(group)
        for version in ("1.0.1", "1.0.0"):
            code, said = install(version, first)
            judge(code == 1 and "поставлен:" not in said.replace("не поставлен:", "") and os.readlink(place / "current") == "1.0.0"
                  and sorted(p.name for p in place.iterdir()) == ["1.0.0", "current"], f"{name}, {version}: отказ, стоит прежняя: {said.strip()[:120]}")
    service_group(grp.getgrgid(shared).gr_name)
    (place / "1.0.0/assets/deep").chmod(0o700)
    code, said = install("1.0.0", first)
    judge(code == 1 and "deep" in said, f"закрыт вложенный каталог стоящей версии: отказ: {said.strip()[:120]}")
    (place / "1.0.0/assets/deep").chmod(0o2750)
    (place / "0.9/старое").mkdir(parents=True)
    (place / "0.9").chmod(0o700)
    code, said = install("1.0.0", first)
    judge(code == 0, f"закрытая соседняя версия постановке не мешает: {code} {said.strip()[:90]}")
    (place / "0.9/старое").rmdir()
    (place / "0.9").rmdir()

    own = root / "свой-каталог"
    own.mkdir()
    own.chmod(0o755)
    os.symlink(own, root / "ui-ссылка")
    service_group(group_name, root / "ui-ссылка/current")
    said = io.StringIO()
    with contextlib.redirect_stdout(said), contextlib.redirect_stderr(said):
        code = view_install.main([str(release), "1.0.0", first, "--место", str(root / "ui-ссылка")])
    judge(code == 1 and own.stat().st_mode & 0o7777 == 0o755 and not list(own.iterdir()),
          f"место — ссылка: отказ, права цели прежние, в ней пусто: {code} {said.getvalue().strip()[:90]}")
    if os.geteuid():                                 # root владеет всем: чужого каталога для него здесь нет
        before = os.stat("/usr").st_mode
        service_group(group_name, "/usr/current")
        said = io.StringIO()
        with contextlib.redirect_stdout(said), contextlib.redirect_stderr(said):
            code = view_install.main([str(release), "1.0.0", first, "--место", "/usr"])
        judge(code == 1 and "чужой каталог" in said.getvalue() and os.stat("/usr").st_mode == before,
              f"место — чужой каталог: отказ назван, права прежние: {code} {said.getvalue().strip()[:90]}")
    service_group(group_name)
    write(release / "assets/a.js", "2")
    code, said = install("1.1.0", second := seal(release))
    judge(code == 0 and os.readlink(place / "current") == "1.1.0", f"новая версия поставлена: {code}")
    judge(install("../x", second)[0] == 1 and install("current", second)[0] == 1, "имя версии с путём и имя ссылки — отказ")
    write(release / "assets/a.js", "1")
    code, said = install("1.0.0", seal(release))
    judge(code == 0 and os.readlink(place / "current") == "1.0.0", f"откат — та же команда с прежней версией: {code} {said.strip()[:90]}")
    (place / "1.1.0/assets/a.js").chmod(0o640)
    write(place / "1.1.0/assets/a.js", "зло")
    write(release / "assets/a.js", "2")
    code, said = install("1.1.0", seal(release))
    judge(code == 1 and os.readlink(place / "current") == "1.0.0", f"стоящая версия испорчена — на неё не переключаем: {said.strip()[:90]}")

finish()
