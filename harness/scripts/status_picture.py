#!/usr/bin/env python3
"""Статус владельцу картинкой по ЗАДАЧАМ карты: что сделано, что делается, что дальше.

Слово владельца 30.11: «Статус картинкой мне же был нужен конкретно по задачам, а не перекрашенная
живая карта. Что сделал, что сделано, что будешь делать». Три блока из dev-map.yaml:

    Сделано   — карточки test/done/принято, сданные за сутки: дата when.done/when.tested не раньше
                вчерашней или коммит с «Dev-Map: <id>» за сутки в --git
    Делается  — карточки wip; кто делает — из status-report.py --json (поле doing[].who), идущие первыми
    Дальше    — порядок work-queue.py (тот же вызов, что у --порядок, без потолка), без начатых и сданных

Строка — название простыми словами: без id карточек и латинских терминов. До ROWS_MAX строк на блок,
остаток — «и ещё N». Рисунок — SVG -> PNG встроенным MSVG ImageMagick (Pillow и браузера на машине нет).

    status_picture.py --карта F [--git DIR] [--статус-json F|-] [--сейчас ISO] --данные   блоки JSON
    status_picture.py --карта F [--git DIR] [--статус-json F|-] [--сейчас ISO] --png OUT  PNG; подпись в stdout

Коды: 0 — готово; 2 — карта не читается; 3 — PNG не нарисован.
"""
import argparse
import importlib.util
import json
import re
import subprocess
import sys
from datetime import datetime, timedelta
from pathlib import Path
from xml.sax.saxutils import escape

import yaml

HERE = Path(__file__).resolve().parent
YAML_LOADER = getattr(yaml, "CSafeLoader", yaml.SafeLoader)
ROWS_MAX = 12
WINDOW = timedelta(hours=24)
FINISHED = ("test", "done", "принято")
TITLE_MAX = 46
CARD_ID = re.compile(r"\b(?:hr|pr|pb)\.[\w.-]*\w(?:#\d+)?")
CYRILLIC = re.compile(r"[а-яё]", re.IGNORECASE)
LATIN_TOKEN = re.compile(r"\S*[A-Za-z]\S*")
TITLE_SPLITS = (" — ", ": ")
TRAILER = re.compile(r"^Dev-Map:\s*(\S+)\s*$", re.MULTILINE)
DATE_FIELDS = (("when", "done"), ("when", "tested"), (None, "tested_at"), (None, "принято_когда"))
NOBODY = "сейчас никто не делает"
NOTE_OF_STATUS = {"test": "ждёт твоей проверки", "done": "проверено", "принято": "принято"}
GENERIC_NOTES = (NOBODY, *NOTE_OF_STATUS.values())
GIT_TIMEOUT = 30

# Рисунок: ширина под экран телефона, крупный шрифт — читается без увеличения.
WIDTH = 720
PAD = 24
FONT = "DejaVu Sans"
HEAD_SIZE, ROW_SIZE, NOTE_SIZE = 30, 25, 20
ROW_STEP, NOTE_STEP, HEAD_STEP, BLOCK_GAP = 36, 28, 52, 18
BLOCKS = (("done", "Сделано", "#2e7d32"), ("doing", "Делается", "#1565c0"), ("next", "Дальше", "#6a4c93"))
EMPTY = {"done": "за сутки ничего не сдано", "doing": "ничего не начато", "next": "очередь пуста"}


def plain_title(card: dict) -> str:
    """Название строки: «коротко» или заголовок до « — »/«: », без id и латиницы, по границе слова."""
    title = str(card.get("коротко") or card.get("title") or "").strip()
    if not CYRILLIC.search(title):      # заголовок из одной латиницы: суть — в русской сводке
        title = str(card.get("summary") or title).strip().split(". ", 1)[0].rstrip(".")
    if len(title) > TITLE_MAX:
        sep = next((s for s in TITLE_SPLITS if s in title), "")
        title = title.split(sep, 1)[0] if sep else title
    title = CARD_ID.sub("", title)
    russian = re.sub(r"\s+", " ", LATIN_TOKEN.sub("", title)).strip(" :,-—")
    # Латиница была сутью («Режим modes.yaml») — без неё остаётся обрубок; тогда лучше как есть.
    title = russian if len(russian.split()) >= 2 else re.sub(r"\s+", " ", title).strip()
    return clip(title[:1].upper() + title[1:])


def clip(text: str) -> str:
    if len(text) <= TITLE_MAX:
        return text
    head = text[:TITLE_MAX - 1]
    head = head[:head.rindex(" ")] if " " in head else head
    return head.rstrip(" ,;:—-") + "…"


def cards_of(dev_map: dict) -> list:
    return [t for line in dev_map.get("lines") or [] for t in line.get("tasks") or []]


def finished_lately(card: dict, since: datetime, committed: set) -> bool:
    if card.get("status") not in FINISHED:
        return False
    if card.get("id") in committed:
        return True
    cutoff = since.date().isoformat()
    for group, field in DATE_FIELDS:
        value = (card.get(group) or {}).get(field) if group else card.get(field)
        if value and str(value)[:10] >= cutoff:
            return True
    return False


def committed_ids(repo: str, since: datetime) -> set:
    """id из трейлеров «Dev-Map:» коммитов после since; нет репозитория — пусто."""
    if not repo:
        return set()
    try:
        done = subprocess.run(["git", "-C", repo, "log", f"--since={since.isoformat()}", "--format=%B"],
                              capture_output=True, text=True, timeout=GIT_TIMEOUT)
    except (subprocess.TimeoutExpired, OSError):
        return set()
    return set(TRAILER.findall(done.stdout)) if done.returncode == 0 else set()


def who_of(status: dict) -> dict:
    """id → «делает: Opus 5.5 (код)» из status-report.py --json по идущим запускам."""
    notes = {}
    for task in status.get("doing") or []:
        running = [f"{w.get('model')} ({w.get('role')})" for w in task.get("who") or [] if w.get("running")]
        if running:
            notes[task.get("id")] = "делает: " + ", ".join(running)
    return notes


def queue_ids(dev_map: dict) -> list:
    """Порядок work-queue.py тем же вызовом, что у --порядок, но без потолка строк."""
    spec = importlib.util.spec_from_file_location("work_queue", HERE / "work-queue.py")
    queue = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(queue)
    settings = queue.настройки()
    places = queue.порядок(dev_map, направление=queue.активное_направление(), настройки=settings,
                           внимание=queue.внимание_владельца(суток=settings["внимание_суток"]),
                           тревоги=queue.тревоги_сторожей(dev_map), без_потолка=True)
    return [place["id"] for place in places]


def merged(rows: list) -> list:
    """Одинаковые строки («Демон мёртв» трижды) — одна строка с « ×N»."""
    counts = {}
    for row in rows:
        key = (row["title"], row["note"])
        counts[key] = counts.get(key, 0) + 1
    return [{"title": title + (f" ×{n}" if n > 1 else ""), "note": note} for (title, note), n in counts.items()]


def block(rows: list) -> dict:
    rows = merged(rows)
    return {"rows": rows[:ROWS_MAX], "more": max(0, len(rows) - ROWS_MAX)}


def build(dev_map: dict, now: datetime, committed: set, status: dict, order: list) -> dict:
    cards = cards_of(dev_map)
    since = now - WINDOW
    done = [{"title": plain_title(c), "note": NOTE_OF_STATUS[c["status"]]}
            for c in cards if finished_lately(c, since, committed)]
    who = who_of(status)
    wip = [c for c in cards if c.get("status") == "wip"]
    wip.sort(key=lambda c: c.get("id") not in who)      # с помощником — первыми
    doing = [{"title": plain_title(c), "note": who.get(c.get("id"), NOBODY)} for c in wip]
    by_id = {c.get("id"): c for c in cards}
    upcoming = [{"title": plain_title(by_id[cid]), "note": ""} for cid in dict.fromkeys(order)
                if cid in by_id and by_id[cid].get("status") not in FINISHED + ("wip",)]
    return {"built_at": now.isoformat(timespec="minutes"),
            "done": block(done), "doing": block(doing), "next": block(upcoming)}


def caption(data: dict) -> str:
    count = lambda name: len(data[name]["rows"]) + data[name]["more"]
    return f"Статус по задачам: сделано {count('done')} · делается {count('doing')} · дальше {count('next')}"


def text(x: int, y: int, body: str, size: int, color: str, bold: bool = False) -> str:
    weight = ' font-weight="bold"' if bold else ""
    return (f'<text x="{x}" y="{y}" font-family="{FONT}" font-size="{size}" fill="{color}"{weight}>'
            f"{escape(body)}</text>")


def svg(data: dict) -> str:
    parts, y = [], PAD + HEAD_SIZE
    clock = data["built_at"][11:16]
    parts.append(text(PAD, y, f"Статус по задачам · {clock}", HEAD_SIZE - 4, "#555555"))
    y += BLOCK_GAP
    for name, header, color in BLOCKS:
        rows = data[name]["rows"]
        parts.append(f'<rect x="{PAD}" y="{y}" width="{WIDTH - 2 * PAD}" height="{HEAD_STEP - 8}" '
                     f'rx="10" fill="{color}"/>')
        total = len(rows) + data[name]["more"]
        parts.append(text(PAD + 16, y + HEAD_SIZE + 2, f"{header} · {total}", HEAD_SIZE, "#ffffff", True))
        y += HEAD_STEP + ROW_STEP - 10
        shown = set()
        for row in rows or [{"title": EMPTY[name], "note": ""}]:
            parts.append(text(PAD + 8, y, f"• {row['title']}", ROW_SIZE, "#111111" if rows else "#888888"))
            note = row.get("note")
            if note in GENERIC_NOTES:       # общая подпись блока — один раз, не под каждой строкой
                note = "" if note in shown else note
                shown.add(row.get("note"))
            if note:
                y += NOTE_STEP
                parts.append(text(PAD + 34, y, note, NOTE_SIZE, "#666666"))
            y += ROW_STEP
        if data[name]["more"]:
            parts.append(text(PAD + 8, y, f"и ещё {data[name]['more']}", ROW_SIZE, "#888888"))
            y += ROW_STEP
        y += BLOCK_GAP
    height = y + PAD
    return (f'<svg xmlns="http://www.w3.org/2000/svg" width="{WIDTH}" height="{height}">'
            f'<rect width="{WIDTH}" height="{height}" fill="#ffffff"/>' + "".join(parts) + "</svg>")


def to_png(picture: str, out: Path) -> bool:
    """MSVG — встроенный рисовальщик ImageMagick 6: внешних делегатов не ищет."""
    try:
        done = subprocess.run(["convert", "msvg:-", f"png:{out}"], input=picture.encode("utf-8"),
                              capture_output=True, timeout=60)
    except (subprocess.TimeoutExpired, OSError) as error:
        print(f"status_picture: convert не запустился ({type(error).__name__})", file=sys.stderr)
        return False
    if done.returncode != 0 or not out.is_file():
        print(f"status_picture: convert, код {done.returncode}: {done.stderr.decode(errors='replace')[-300:]}",
              file=sys.stderr)
        return False
    return True


def read_status(source: str | None) -> dict:
    if not source:
        return {}
    raw = sys.stdin.read() if source == "-" else Path(source).read_text(encoding="utf-8")
    try:
        return json.loads(raw) or {}
    except ValueError:
        return {}       # без «кто делает» картинка всё равно нужна


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--карта", dest="map", required=True)
    parser.add_argument("--git", dest="git", default="")
    parser.add_argument("--статус-json", dest="status")
    parser.add_argument("--сейчас", dest="now")
    parser.add_argument("--данные", dest="as_data", action="store_true")
    parser.add_argument("--png", dest="png")
    args = parser.parse_args()
    now = datetime.fromisoformat(args.now) if args.now else datetime.now()
    now = now.astimezone()
    try:
        dev_map = yaml.load(Path(args.map).read_text(encoding="utf-8"), Loader=YAML_LOADER) or {}
    except (OSError, yaml.YAMLError) as error:
        print(f"status_picture: карта не читается ({type(error).__name__})", file=sys.stderr)
        return 2
    try:
        order = queue_ids(dev_map)
    except Exception as error:      # очередь — чужой прибор; без «Дальше» остальное всё равно нужно
        print(f"status_picture: очередь недоступна ({type(error).__name__}: {error})", file=sys.stderr)
        order = []
    data = build(dev_map, now, committed_ids(args.git, now - WINDOW), read_status(args.status), order)
    if args.as_data:
        print(json.dumps(data, ensure_ascii=False))
        return 0
    if args.png:
        if not to_png(svg(data), Path(args.png)):
            return 3
        print(caption(data))
    return 0


if __name__ == "__main__":
    sys.exit(main())
