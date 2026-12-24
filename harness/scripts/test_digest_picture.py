#!/usr/bin/env python3
"""Проба художника сводки (scripts/digest-picture.py): digest.json → картинка владельцу.

Владелец получает сводку одной картинкой в DIGEST_TIMES вне QUIET_HOURS и по /puls
(спека «служебное — под капот» §6, §11 п. 9–11). Проба судит художника
целиком на стенде: свой каталог, свой harness.conf, digest.json в формате, который
пишет report-digest.py (§5.2, с его null у источников, которых нет), подставная дверь
канала (DIGEST_TG_SEND) — пишет доводы и копирует картинку, подставной писатель
карточек (DIGEST_ALERT_TASK), часы — DIGEST_NOW (ISO без пояса = местное время машины).
Живой канал не трогается: дверь подставная, а TG_API_BASE ведёт в закрытый порт —
на случай, если художник её обойдёт.

SVG судится через render_svg(digest) самого художника, PNG — тем, что ушло в дверь.
Цвет блока — заливка первого <rect> внутри <g class="block">, шестнадцатеричная.

Дверь для мутаций: DIGEST_PICTURE_UNDER_TEST (путь к художнику-копии).

    python3 scripts/test_digest_picture.py
Код возврата: 0 — зелёная, 1 — красная.
"""
from __future__ import annotations

import datetime as dt
import importlib.util
import json
import os
import re
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE / "lib"))
from selftest_cases import Cases  # noqa: E402

ARTIST = Path(os.environ.get("DIGEST_PICTURE_UNDER_TEST") or HERE / "digest-picture.py")
SENDER = "scripts/digest-picture.py"
TITLES = ("Сделано", "Идёт", "Ждёт тебя", "Аварии")
HEALTH_WORDS = ("диск", "нагрузка", "лимит", "ворота", "демоны")
CEILING = 400               # потолок статуса стенда: сводка текстом обязана в него влезть
SVG_NS = "{http://www.w3.org/2000/svg}"
# Ключи, которые художник обязан брать из harness.conf стенда, а не из окружения прогона.
FOREIGN_ENV = ("DIGEST_TIMES", "QUIET_HOURS", "DIGEST_STALE_MIN", "TG_CHAT_ID", "HARNESS_SENDER",
               "DIGEST_NOW", "PANEL_STATE_DIR", "LOG_DIR", "PROJECT_DIR", "STATUS_STRUCT_MAX_CHARS",
               "HARNESS_ALERT_TASK", "CLAUDE_CODE_SESSION_ID", "HARNESS_REPORT")

cases = Cases()


# ───────────────────────── стенд ─────────────────────────

class Stand:
    def __init__(self, root: Path):
        self.root = root
        self.panel = root / "panel"
        self.log = root / "log"
        self.sent = root / "sent"
        for d in (self.panel, self.log, self.sent, root / "project"):
            d.mkdir(parents=True)
        self.door_log = root / "door.jsonl"
        self.writer_log = root / "writer.jsonl"
        self.door_rc = root / "door.rc"
        self.state = self.panel / "digest-picture.state.json"
        (root / "install.conf").write_text(
            f'PROJECT_DIR="{root}/project"\nLOG_DIR="{self.log}"\nPANEL_STATE_DIR="{self.panel}"\n'
            f'TG_CHAT_ID="100500"\nTG_TOKEN_FILE="{root}/net-klyucha"\n', encoding="utf-8")
        self.door = self._fake("door", f"""
import json, os, shutil, sys
args = sys.argv[1:]
log, sent, rc_file = {str(self.door_log)!r}, {str(self.sent)!r}, {str(self.door_rc)!r}
n = sum(1 for _ in open(log, encoding="utf-8")) if os.path.exists(log) else 0
copy = None
if "--photo" in args and args.index("--photo") + 1 < len(args):
    src = args[args.index("--photo") + 1]
    if os.path.isfile(src):
        copy = os.path.join(sent, f"{{n}}.png")
        shutil.copyfile(src, copy)
with open(log, "a", encoding="utf-8") as fh:
    fh.write(json.dumps({{"argv": args, "sender": os.environ.get("HARNESS_SENDER"),
                         "chat": os.environ.get("TG_CHAT_ID"), "copy": copy}}, ensure_ascii=False) + "\\n")
sys.exit(int(open(rc_file).read().strip()) if os.path.exists(rc_file) else 0)
""")
        self.writer = self._fake("writer", f"""
import json, sys
with open({str(self.writer_log)!r}, "a", encoding="utf-8") as fh:
    fh.write(json.dumps(sys.argv[1:], ensure_ascii=False) + "\\n")
""")
        self.no_convert_bin = root / "bin-bez-convert"
        self.broken_convert_bin = root / "bin-convert-padaet"

    def _fake(self, name, body):
        """Исполняемая обёртка bash → python: художник может звать её и как файл, и через bash."""
        (self.root / f"{name}.py").write_text(body, encoding="utf-8")
        script = self.root / f"{name}.sh"
        script.write_text(f'#!/usr/bin/env bash\nexec "{sys.executable}" "{self.root}/{name}.py" "$@"\n',
                          encoding="utf-8")
        script.chmod(0o755)
        return script

    def conf(self, times="09:00 21:00", quiet="00-08", stale="30"):
        (self.root / "harness.conf").write_text(
            f'DIGEST_TIMES="{times}"\nQUIET_HOURS="{quiet}"\nDIGEST_STALE_MIN={stale}\n'
            f'STATUS_STRUCT_MAX_CHARS="{CEILING}"\n', encoding="utf-8")

    def digest(self, data):
        (self.panel / "digest.json").write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")

    def path_without_convert(self):
        """PATH, где есть всё из /usr/bin и /usr/local/bin, кроме convert и magick."""
        if not self.no_convert_bin.exists():
            self.no_convert_bin.mkdir()
            for d in ("/usr/local/bin", "/usr/bin"):
                for entry in Path(d).iterdir():
                    target = self.no_convert_bin / entry.name
                    if entry.name in ("convert", "magick", "convert-im6.q16") or target.exists():
                        continue
                    target.symlink_to(entry)
        return str(self.no_convert_bin)

    def path_broken_convert(self):
        """PATH, где convert есть, но падает: «convert упал» (§6.3 п. 3)."""
        if not self.broken_convert_bin.exists():
            self.broken_convert_bin.mkdir()
            shim = self.broken_convert_bin / "convert"
            shim.write_text("#!/bin/sh\necho 'convert: стенд: упал нарочно' >&2\nexit 1\n", encoding="utf-8")
            shim.chmod(0o755)
        return f"{self.broken_convert_bin}:{os.environ.get('PATH', '/usr/bin:/bin')}"

    def run(self, *args, now, door_rc=0, path=None, chat=None):
        """Художник один раз. → (код, новые зовы двери, новые зовы писателя, stderr)."""
        self.door_rc.write_text(str(door_rc))
        door_before, writer_before = lines(self.door_log), lines(self.writer_log)
        env = {k: v for k, v in os.environ.items() if k not in FOREIGN_ENV}
        env.update({
            "HARNESS_HOME": str(self.root), "HARNESS_INSTALL_CONF": str(self.root / "install.conf"),
            "HARNESS_CONF": str(self.root / "harness.conf"), "PANEL_STATE_DIR": str(self.panel),
            "LOG_DIR": str(self.log), "DIGEST_TG_SEND": str(self.door), "DIGEST_ALERT_TASK": str(self.writer),
            "DIGEST_NOW": now, "TG_API_BASE": "http://127.0.0.1:9",
        })
        if path:
            env["PATH"] = path
        if chat:
            env["TG_CHAT_ID"] = chat
        if not ARTIST.is_file():
            return "нет художника", [], [], f"нет файла {ARTIST}"
        done = subprocess.run([sys.executable, str(ARTIST), *args], env=env, capture_output=True,
                              text=True, timeout=120, stdin=subprocess.DEVNULL)
        return (done.returncode, read_jsonl(self.door_log)[door_before:],
                read_jsonl(self.writer_log)[writer_before:], done.stderr.strip()[-300:])


def lines(path: Path) -> int:
    return len(read_jsonl(path))


def read_jsonl(path: Path) -> list:
    if not path.exists():
        return []
    return [json.loads(l) for l in path.read_text(encoding="utf-8").splitlines() if l.strip()]


# ───────────────────────── что ушло ─────────────────────────

VALUE_FLAGS = {"--вид", "--kind", "--caption", "--подпись", "--photo", "--фото", "--file", "--task", "--задача"}


def text_of(call) -> str | None:
    """Позиционный довод двери (текст вести) или None."""
    args, i = call["argv"], 0
    while i < len(args):
        if args[i] in VALUE_FLAGS:
            i += 2
            continue
        if not args[i].startswith("--"):
            return args[i]
        i += 1
    return None


def value_of(call, flag):
    args = call["argv"]
    return args[args.index(flag) + 1] if flag in args and args.index(flag) + 1 < len(args) else None


def writer_keys(calls, mode):
    """Ключи писателя в режиме --key или --resolve (обе записи: «--key k» и «--key=k»)."""
    keys = []
    for argv in calls:
        for i, a in enumerate(argv):
            if a == mode and i + 1 < len(argv):
                keys.append(argv[i + 1])
            elif a.startswith(mode + "="):
                keys.append(a.split("=", 1)[1])
    return keys


def file_kind(path) -> str:
    if not path or not Path(path).exists():
        return "«картинки нет»"
    return subprocess.run(["file", "-b", path], capture_output=True, text=True).stdout.strip()


# ───────────────────────── SVG ─────────────────────────

def load_artist():
    spec = importlib.util.spec_from_file_location("digest_picture_under_test", ARTIST)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def svg_of(digest):
    """(корень SVG, исходный текст) или (None, причина)."""
    try:
        text = load_artist().render_svg(digest)
        return ET.fromstring(text), text
    except Exception as error:  # проба называет любую поломку художника, а не падает сама
        return None, f"{type(error).__name__}: {error}"


def classes(el):
    return (el.get("class") or "").split()


def blocks(root):
    return [g for g in root.iter(SVG_NS + "g") if "block" in classes(g)] + \
           [g for g in root.iter("g") if "block" in classes(g)]


def health_circles(root):
    return [c for tag in (SVG_NS + "circle", "circle") for c in root.iter(tag) if "health" in classes(c)]


def text_in(el):
    return " ".join(" ".join(el.itertext()).split())


def block_named(root, title):
    found = [b for b in blocks(root) if title in text_in(b)]
    return found[0] if len(found) == 1 else None


def fill_of(block):
    rects = [r for tag in (SVG_NS + "rect", "rect") for r in block.iter(tag)]
    if not rects:
        return None
    fill = rects[0].get("fill") or ""
    if not fill:
        m = re.search(r"fill\s*:\s*([^;]+)", rects[0].get("style") or "")
        fill = m.group(1).strip() if m else ""
    m = re.fullmatch(r"#([0-9a-fA-F]{3}|[0-9a-fA-F]{6})", fill)
    if not m:
        return None
    h = m.group(1)
    h = "".join(c * 2 for c in h) if len(h) == 3 else h
    return tuple(int(h[i:i + 2], 16) for i in (0, 2, 4))


def tone(block) -> str:
    """серый / красный / иной / «нет заливки» — по заливке первого rect блока."""
    if block is None:
        return "«блока нет»"
    rgb = fill_of(block)
    if rgb is None:
        return "«нет заливки #hex»"
    r, g, b = rgb
    if max(rgb) - min(rgb) <= 24:
        return "серый"
    if r >= g + 40 and r >= b + 40:
        return "красный"
    return "иной"


# ───────────────────────── образцы ─────────────────────────

def stamp(now: str, minutes_ago: int) -> str:
    return (dt.datetime.fromisoformat(now).astimezone() - dt.timedelta(minutes=minutes_ago)).isoformat(timespec="seconds")


def sample(now: str, minutes_ago=5, **over):
    """digest.json в том виде, как его пишет report-digest.py (build_digest)."""
    data = {
        "ts": stamp(now, minutes_ago), "v": 1, "окно_ч": 24,
        "сделано": [{"id": "hr.knopka", "title": "Кнопка перезагрузки в панели"},
                    {"id": "hr.slijatel", "title": "Пачка слиятеля в воротах"},
                    {"id": "hr.peresylki", "title": "Отправитель пересылок найден"}],
        "идёт": [{"id": "hr.svodka", "этап": "код"}, {"id": "hr.nabljudenie", "этап": "ревью"}],
        "ждёт_владельца": [{"id": None, "вопрос": "Выкатить пачку слиятеля", "кнопка": None}],
        "аварии": [{"ключ": "heartbeat-watch:dead:backup", "с": stamp(now, 120), "открыта": True}],
        "здоровье": {"диск_проц": None, "нагрузка": 1.4, "лимит": "нет", "ворота": "зелёные",
                     "мёртвых_демонов": 1, "токены_сутки_k": None},
        "канал": {"в_чат": {"ответ": 4, "вопрос": 1, "авария": 1, "сводка": 2},
                  "под_капот": {"служебное": 31, "отчёт": 6}, "квитанции": 9,
                  "hidden_alarm": {"найдено": 0, "переслано": 0}},
        "битых": 0,
    }
    data.update(over)
    return data


def empty_sample(now: str, limit="да"):
    data = sample(now, сделано=[], идёт=[], ждёт_владельца=[], аварии=[])
    data["здоровье"] = dict(data["здоровье"], лимит=limit, мёртвых_демонов=0)
    return data


def long_sample(now: str):
    """Столько длинных названий, что перечень целиком переваливает потолок статуса стенда."""
    done = [{"id": f"hr.zadacha-{i}", "title": f"Длинное название закрытой задачи номер {i} про канал и сводку"}
            for i in range(12)]
    return sample(now, сделано=done)


# ───────────────────────── случаи ─────────────────────────

def case_1_picture(stand: Stand):
    print("— 1. п. 9: картинка из образца: PNG, четыре блока, пять кружков, без легенды")
    now = "2026-12-08T12:00:00"
    stand.conf()
    digest = sample(now)
    stand.digest(digest)
    rc, door, writer, err = stand.run("--по-запросу", now=now)
    cases.check("1: художник отработал, дверь позвана один раз", "0 1",
                f"{rc} {len(door)}" + ("" if rc == 0 else f" ({err})"))
    call = door[0] if door else {"argv": [], "copy": None}
    cases.check("1: в дверь ушла картинка (--photo) — PNG 1080 x 1350", "PNG image data, 1080 x 1350",
                ", ".join(file_kind(call.get("copy")).split(", ")[:2]))
    cases.check("1: удачная отрисовка снимает карточку digest-picture:render", True,
                "digest-picture:render" in writer_keys(writer, "--resolve"))
    root, text = svg_of(digest)
    if root is None:
        cases.check("1: render_svg(digest) даёт разбираемый SVG", "SVG", text)
        return
    cases.check("1: в SVG ровно четыре <g class=\"block\">", 4, len(blocks(root)))
    cases.check("1: в SVG ровно пять <circle class=\"health\">", 5, len(health_circles(root)))
    cases.check("1: каждое название блока — словом и ровно в одном блоке", list(TITLES),
                [t for t in TITLES if block_named(root, t) is not None])
    all_text = text_in(root)
    cases.check("1: каждый кружок здоровья подписан словом", list(HEALTH_WORDS),
                [w for w in HEALTH_WORDS if w in all_text])
    cases.check("1: легенды нет", False, "легенд" in text.lower())
    done = block_named(root, "Сделано")
    cases.check("1: «Сделано» — число и последнее название", True,
                done is not None and "3" in text_in(done) and "Кнопка перезагрузки" in text_in(done))
    waits = block_named(root, "Ждёт тебя")
    cases.check("1: «Ждёт тебя» — число решений и название", True,
                waits is not None and "1" in text_in(waits) and "Выкатить пачку слиятеля" in text_in(waits))
    cases.check("1: «Аварии» с открытой аварией — красный", "красный", tone(block_named(root, "Аварии")))


def case_2_no_alarms(stand: Stand):
    print("— 2. «Аварии» без аварий — серый и «нет»")
    now = "2026-12-08T12:00:00"
    root, text = svg_of(sample(now, аварии=[]))
    if root is None:
        cases.check("2: render_svg(digest) даёт разбираемый SVG", "SVG", text)
        return
    alarms = block_named(root, "Аварии")
    cases.check("2: блок «Аварии» серый", "серый", tone(alarms))
    cases.check("2: в блоке «Аварии» слово «нет»", True, alarms is not None and "нет" in text_in(alarms).split())


def case_3_all_empty(stand: Stand):
    print("— 3. §6.3 п. 1: всё пусто — картинка уходит, «Идёт» серый: «стоим» и причина")
    now = "2026-12-08T09:02:00"
    stand.conf()
    stand.state.unlink(missing_ok=True)
    digest = empty_sample(now, limit="да")
    stand.digest(digest)
    rc, door, writer, err = stand.run("--по-расписанию", now=now)
    cases.check("3: по расписанию пустая сводка ушла картинкой («нечего — тоже весть»)", "0 1 --photo",
                f"{rc} {len(door)} {'--photo' if door and '--photo' in door[0]['argv'] else 'без --photo'}"
                + ("" if rc == 0 else f" ({err})"))
    root, text = svg_of(digest)
    if root is None:
        cases.check("3: render_svg(digest) даёт разбираемый SVG", "SVG", text)
        return
    going = block_named(root, "Идёт")
    cases.check("3: «Идёт» серый", "серый", tone(going))
    cases.check("3: «Идёт» — «стоим» и причина «лимит» (здоровье.лимит == да)", True,
                going is not None and "стоим" in text_in(going) and "лимит" in text_in(going))


def case_4_stale(stand: Stand):
    print("— 4. §6.3 п. 2: digest.json старше DIGEST_STALE_MIN — «данные на ЧЧ:ММ» и карточка")
    now = "2026-12-08T12:00:00"
    stand.conf(stale="30")
    old = sample(now, minutes_ago=45)
    stand.digest(old)
    rc, door, writer, err = stand.run("--по-запросу", now=now)
    at = dt.datetime.fromisoformat(old["ts"]).astimezone().strftime("%H:%M")
    caption = value_of(door[0], "--caption") if door else None
    cases.check("4: старые данные — сводка всё равно ушла", "0 1", f"{rc} {len(door)}" + ("" if rc == 0 else f" ({err})"))
    cases.check(f"4: подпись несёт «данные на {at}»", True, bool(caption) and f"данные на {at}" in caption)
    cases.check("4: подпись — одна строка не длиннее 1000", True,
                bool(caption) and "\n" not in caption and len(caption) <= 1000)
    cases.check("4: заведена карточка digest-picture:stale", True, "digest-picture:stale" in writer_keys(writer, "--key"))

    stand.digest(sample(now, minutes_ago=5))
    rc, door, writer, err = stand.run("--по-запросу", now=now)
    caption = value_of(door[0], "--caption") if door else None
    cases.check("4: свежие данные — без пометки «данные на»", True, bool(caption) and "данные на" not in caption)
    cases.check("4: свежие данные снимают карточку (--resolve digest-picture:stale)", True,
                "digest-picture:stale" in writer_keys(writer, "--resolve"))

    stand.conf(stale="60")
    stand.digest(old)
    rc, door, writer, err = stand.run("--по-запросу", now=now)
    caption = value_of(door[0], "--caption") if door else None
    cases.check("4: порог из DIGEST_STALE_MIN (60): 45 мин — ещё свежие", True,
                bool(caption) and "данные на" not in caption and "digest-picture:stale" not in writer_keys(writer, "--key"))


def case_5_no_convert(stand: Stand):
    print("— 5. п. 10: convert недоступен или упал — сводка текстом ≤ потолка статуса и карточка")
    now = "2026-12-08T12:00:00"
    stand.conf()
    stand.digest(long_sample(now))
    for name, path in (("PATH без convert", stand.path_without_convert()),
                       ("convert упал", stand.path_broken_convert())):
        rc, door, writer, err = stand.run("--по-запросу", now=now, path=path)
        call = door[0] if door else {"argv": []}
        text = text_of(call) or ""
        cases.check(f"5 ({name}): дверь позвана один раз текстом, без --photo, код 0", "0 1 без --photo",
                    f"{rc} {len(door)} {'с --photo' if '--photo' in call['argv'] else 'без --photo'}"
                    + ("" if rc == 0 else f" ({err})"))
        cases.check(f"5 ({name}): вид — сводка", "сводка", value_of(call, "--вид"))
        cases.check(f"5 ({name}): текст непуст и не длиннее потолка статуса ({CEILING})", True,
                    0 < len(text) <= CEILING)
        cases.check(f"5 ({name}): в тексте сводки названы блоки «Сделано» и «Аварии»", True,
                    "Сделано" in text and "Аварии" in text)
        cases.check(f"5 ({name}): заведена карточка digest-picture:render", True,
                    "digest-picture:render" in writer_keys(writer, "--key"))
        if name == "convert упал":
            cases.check("5 (convert упал): причина convert — в карточке", True,
                        "стенд: упал нарочно" in json.dumps(writer, ensure_ascii=False))


def case_6_schedule(stand: Stand):
    print("— 6. --по-расписанию: слот 09:00 шлётся один раз; без доставки слот не съеден")
    stand.conf(times="09:00 21:00")
    stand.state.unlink(missing_ok=True)
    stand.digest(sample("2026-12-08T09:02:00"))
    rc, door, writer, err = stand.run("--по-расписанию", now="2026-12-08T09:02:00")
    cases.check("6: 09:02 — сводка ушла, код 0", "0 1", f"{rc} {len(door)}" + ("" if rc == 0 else f" ({err})"))
    cases.check("6: по расписанию — без --несмотря-на-лимит (лимит держит сводку)", "без ключа",
                "«зова нет»" if not door else
                "с ключом" if "--несмотря-на-лимит" in door[0]["argv"] else "без ключа")
    state = read_state(stand)
    cases.check("6: состояние — слот «2026-12-08 09:00» и отпечаток sha256", ("2026-12-08 09:00", 64),
                (state.get("слот"), len(state.get("отпечаток") or "")))
    rc, door, writer, err = stand.run("--по-расписанию", now="2026-12-08T09:07:00")
    cases.check("6: 09:07 — тот же слот, второй сводки нет, код 0", "0 0", f"{rc} {len(door)}")

    stand.state.unlink(missing_ok=True)
    rc, door, writer, err = stand.run("--по-расписанию", now="2026-12-08T09:02:00", door_rc=1)
    cases.check("6: дверь не доставила (код 1) — слот не записан", True,
                len(door) == 1 and read_state(stand).get("слот") != "2026-12-08 09:00")
    rc, door, writer, err = stand.run("--по-расписанию", now="2026-12-08T09:07:00")
    cases.check("6: 09:07 после недоставки — повтор ушёл", "0 1", f"{rc} {len(door)}")


def read_state(stand: Stand) -> dict:
    try:
        return json.loads(stand.state.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def case_7_fingerprint(stand: Stand):
    print("— 7. §6.3 п. 5: второй слот с тем же содержимым (другой ts) не шлётся; изменилось — шлётся")
    stand.conf(times="09:00 21:00")
    stand.state.unlink(missing_ok=True)
    morning = sample("2026-12-08T09:02:00")
    stand.digest(morning)
    rc, door, *_ = stand.run("--по-расписанию", now="2026-12-08T09:02:00")
    cases.check("7: условие — утренняя сводка ушла", "0 1", f"{rc} {len(door)}")
    after_morning = stand.state.read_bytes() if stand.state.exists() else None

    stand.digest(dict(morning, ts=stamp("2026-12-08T21:02:00", 3)))
    rc, door, *_ = stand.run("--по-расписанию", now="2026-12-08T21:02:00")
    cases.check("7: 21:02, содержимое то же, ts новый — не слать", "0 0", f"{rc} {len(door)}")

    if after_morning is not None:
        stand.state.write_bytes(after_morning)
    changed = dict(morning, ts=stamp("2026-12-08T21:02:00", 3),
                   сделано=morning["сделано"] + [{"id": "hr.novaja", "title": "Новая закрытая задача"}])
    stand.digest(changed)
    rc, door, *_ = stand.run("--по-расписанию", now="2026-12-08T21:02:00")
    cases.check("7: 21:02, содержимое изменилось — слать", "0 1", f"{rc} {len(door)}")


def case_8_quiet(stand: Stand):
    print("— 8. QUIET_HOURS: ночью по расписанию сводка молчит")
    now = "2026-12-08T03:02:00"
    stand.digest(sample(now))
    stand.conf(times="03:00", quiet="")
    stand.state.unlink(missing_ok=True)
    rc, door, *_ = stand.run("--по-расписанию", now=now)
    cases.check("8: условие — без QUIET_HOURS слот 03:00 шлётся", "0 1", f"{rc} {len(door)}")
    stand.conf(times="03:00", quiet="00-08")
    stand.state.unlink(missing_ok=True)
    rc, door, *_ = stand.run("--по-расписанию", now=now)
    cases.check("8: QUIET_HOURS=00-08, 03:02 — не слать, код 0", "0 0", f"{rc} {len(door)}")


def case_9_on_request(stand: Stand):
    print("— 9. --по-запросу: ночью и с тем же отпечатком шлёт, мимо лимита; код — двери")
    now = "2026-12-08T03:00:00"
    stand.conf(times="09:00 21:00", quiet="00-08")
    digest = sample(now)
    stand.digest(digest)
    stand.state.unlink(missing_ok=True)
    rc, door, *_ = stand.run("--по-запросу", now=now)
    cases.check("9: 03:00 по запросу — ушло", "0 1", f"{rc} {len(door)}")
    cases.check("9: по запросу — с --несмотря-на-лимит (ответ на нажатие владельца)", True,
                bool(door) and "--несмотря-на-лимит" in door[0]["argv"])
    rc, door, *_ = stand.run("--по-запросу", now=now)
    cases.check("9: повтор с тем же отпечатком — всё равно ушло", "0 1", f"{rc} {len(door)}")
    rc, door, *_ = stand.run("--по-запросу", "--чат", "777000", now=now)
    cases.check("9: --чат 777000 — дверь зовётся с TG_CHAT_ID=777000", "777000", door[0]["chat"] if door else "«зова нет»")
    rc, door, *_ = stand.run("--по-запросу", now=now, door_rc=1)
    cases.check("9: дверь не доставила — код художника равен коду двери (1)", 1, rc)


def case_10_door_call(stand: Stand):
    print("— 10. зов двери: --вид сводка и HARNESS_SENDER")
    now = "2026-12-08T12:00:00"
    stand.conf()
    stand.digest(sample(now))
    rc, door, *_ = stand.run("--по-запросу", now=now)
    call = door[0] if door else {"argv": [], "sender": None}
    cases.check("10: --вид сводка", "сводка", value_of(call, "--вид"))
    cases.check("10: HARNESS_SENDER=scripts/digest-picture.py", SENDER, call.get("sender"))
    cases.check("10: подпись есть (--caption) и не короче 20 знаков (правило голого файла двери)", True,
                len(value_of(call, "--caption") or "") >= 20)


def case_11_no_digest(stand: Stand):
    print("— 11. новая копия: слот до установки не пропущен, слот после неё — пропущен")
    stand.conf(times="09:00 21:00", quiet="00-08")
    stand.state.unlink(missing_ok=True)
    (stand.panel / "digest.json").unlink(missing_ok=True)
    layout = stand.root / "project" / ".layout-manifest"
    layout.write_text("# layout-manifest 2\n", encoding="utf-8")
    born = dt.datetime.fromisoformat("2026-12-08T17:30:00").timestamp()
    os.utime(layout, (born, born))
    for clock in ("17:30", "17:50"):
        rc, door, writer, err = stand.run("--по-расписанию", now=f"2026-12-08T{clock}:00")
        cases.check(f"11: установка в 17:30, {clock}, digest.json нет — тихо, код 0", "0 0 0",
                    f"{rc} {len(door)} {len(writer)}")
    rc, door, writer, err = stand.run("--по-расписанию", now="2026-12-08T21:02:00")
    cases.check("11: слот 21:00 после установки пропущен — карточка, код 1", "1 0 True",
                f"{rc} {len(door)} {'digest-picture:render' in writer_keys(writer, '--key')}")
    # Обновление перекладывает опись: копия, которая сводку уже слала, судится по своему слоту.
    stand.state.write_text(json.dumps({"слот": "2026-12-07 21:00", "отпечаток": "x"}), encoding="utf-8")
    rc, door, writer, err = stand.run("--по-расписанию", now="2026-12-08T17:50:00")
    cases.check("11: у жившей копии слот 09:00 пропущен и после обновления в 17:30 — карточка", "1 True",
                f"{rc} {'digest-picture:render' in writer_keys(writer, '--key')}")
    layout.unlink()
    stand.state.unlink(missing_ok=True)


def case_12_convert_reasons(stand: Stand):
    print("— 12. отказ convert называет причину; таймаут — не успех")
    slow = stand.root / "bin-convert-visit"
    slow.mkdir()
    # Картинка на месте, а convert не закончил: успехом это считать нельзя.
    (slow / "convert").write_text("#!/bin/sh\necho x > \"$2\"\nexec sleep 20\n", encoding="utf-8")
    (slow / "convert").chmod(0o755)
    source = stand.root / "a.svg"
    source.write_text("<svg/>", encoding="utf-8")
    before = os.environ.get("PATH", "/usr/bin:/bin")
    try:
        artist = load_artist()
        artist.CONVERT_TIMEOUT_S = 1
        os.environ["PATH"] = f"{slow}:{before}"
        cases.check("12: таймаут convert — причина «не уложился»", True,
                    "не уложился" in str(artist.to_png(source, stand.root / "a.png")))
        os.environ["PATH"] = stand.path_without_convert()
        cases.check("12: convert нет — причина называет пакет imagemagick", True,
                    "imagemagick" in str(artist.to_png(source, stand.root / "b.png")))
    finally:
        os.environ["PATH"] = before


def main() -> int:
    with tempfile.TemporaryDirectory(prefix="proba-digest-picture-") as tmp:
        stand = Stand(Path(tmp))
        for case in (case_1_picture, case_2_no_alarms, case_3_all_empty, case_4_stale, case_5_no_convert,
                     case_6_schedule, case_7_fingerprint, case_8_quiet, case_9_on_request, case_10_door_call,
                     case_11_no_digest, case_12_convert_reasons):
            case(stand)
    if cases.ok:
        print(f"\nПРОБА ЗЕЛЁНАЯ: случаев {cases.paths}, падений 0")
        return 0
    print(f"\nПРОБА КРАСНАЯ: падений {cases.failures} из {cases.paths}")
    return 1


if __name__ == "__main__":
    sys.exit(main())
