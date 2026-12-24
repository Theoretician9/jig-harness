#!/usr/bin/env python3
"""digest-picture.py — сводка владельцу одной картинкой из digest.json (report-digest.py).

  digest-picture.py --по-расписанию         крон каждые 5 мин; шлёт в слот DIGEST_TIMES вне
                                            QUIET_HOURS, если отпечаток digest.json (без ts)
                                            изменился с прошлой сводки; код 0
  digest-picture.py --по-запросу [--чат ID] /puls: шлёт всегда, мимо лимита; код двери

SVG собирается строкой, PNG — convert (ImageMagick 6, MSVG): Pillow и браузера на машине нет.
Отправка — только дверью tg_send.sh --photo … --вид сводка (гейт отправителей ловит прямой
sendPhoto). convert недоступен или упал — та же сводка текстом не длиннее потолка статуса и
карточка digest-picture:render. digest.json старше DIGEST_STALE_MIN — пометка «данные на ЧЧ:ММ»
и карточка digest-picture:stale.

Двери стенда: DIGEST_TG_SEND (дверь канала), DIGEST_ALERT_TASK или HARNESS_ALERT_TASK (писатель карточек),
DIGEST_NOW (часы, ISO; без пояса — местное время машины).
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from xml.sax.saxutils import escape

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE / "lib"))
import config  # noqa: E402
import events  # noqa: E402

SENDER = "scripts/digest-picture.py"
CAPTION_MAX = 1000
CONVERT_TIMEOUT_S = 30
DOOR_TIMEOUT_S = 180
WIDTH, HEIGHT = 1080, 1350
GREY = "#9e9e9e"
GREEN, BLUE, YELLOW, RED = "#2e7d32", "#1565c0", "#f9a825", "#c62828"
DOT = {"зелёный": "#43a047", "жёлтый": "#fbc02d", "красный": "#e53935", None: GREY}
LINES_PER_BLOCK = 3
LINE_CHARS = 24   # строка блока: 24 знака при 32 pt влезают в 510 px с запасом на широкие буквы


def env_or_conf(key, default):
    """Окружение, затем harness.conf, затем умолчание. Пустое значение — значение («тишины нет»)."""
    if key in os.environ:
        return os.environ[key]
    return config.из_файла(config.путь_harness_conf()).get(key, default)


def now():
    raw = os.environ.get("DIGEST_NOW")
    stamp = dt.datetime.fromisoformat(raw) if raw else dt.datetime.now()
    return stamp.astimezone()


def parse_ts(text):
    return dt.datetime.fromisoformat(text).astimezone()


def panel_path(name):
    return Path(config.panel_state_dir()) / name


# ───────────────────────── картинка ─────────────────────────

def short(text):
    text = str(text or "")
    return text if len(text) <= LINE_CHARS else text[:LINE_CHARS - 1] + "…"


def block_rows(digest):
    """[(название, цвет, число, строки)] — четыре блока сеткой 2×2."""
    done, going = digest.get("сделано") or [], digest.get("идёт") or []
    asking, alarms = digest.get("ждёт_владельца") or [], digest.get("аварии") or []
    if going:
        going_lines = [f"{g.get('id')} — {g.get('этап') or '?'}" for g in going]
        going_color = BLUE
    else:
        reason = "лимит" if (digest.get("здоровье") or {}).get("лимит") == "да" else "нет задач"
        going_lines, going_color = [f"стоим: {reason}"], GREY
    return [
        ("Сделано", GREEN, len(done), [d.get("title") or d.get("id") for d in done][-LINES_PER_BLOCK:]),
        ("Идёт", going_color, len(going), going_lines),
        ("Ждёт тебя", YELLOW, len(asking), [a.get("вопрос") for a in asking]),
        ("Аварии", RED if alarms else GREY, len(alarms), [a.get("ключ") for a in alarms] or ["нет"]),
    ]


def health_rows(digest):
    """[(слово, цвет)] — пять кружков; источника нет (null) — серый."""
    h = digest.get("здоровье") or {}

    def level(value, warn, bad):
        if value is None:
            return None
        return "красный" if value >= bad else "жёлтый" if value >= warn else "зелёный"
    gates = h.get("ворота")
    return [
        ("диск", level(h.get("диск_проц"), 80, 90)),
        ("нагрузка", level(h.get("нагрузка"), 4, 8)),
        ("лимит", "красный" if h.get("лимит") == "да" else "зелёный"),
        ("ворота", None if gates is None else "зелёный" if gates == "зелёные" else "красный"),
        ("демоны", level(h.get("мёртвых_демонов"), 1, 1)),
    ]


def render_svg(digest) -> str:
    parts = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{WIDTH}" height="{HEIGHT}" '
             f'font-family="DejaVu Sans"><rect width="{WIDTH}" height="{HEIGHT}" fill="#ffffff"/>']
    box_w, box_h, gap = 510, 520, 20
    for i, (title, color, count, lines) in enumerate(block_rows(digest)):
        x, y = gap + (i % 2) * (box_w + gap), gap + (i // 2) * (box_h + gap)
        body = "".join(f'<text x="{x + 24}" y="{y + 290 + n * 52}" font-size="32" fill="#ffffff">'
                       f'{escape(short(line))}</text>' for n, line in enumerate(lines[:LINES_PER_BLOCK]))
        parts.append(f'<g class="block"><rect x="{x}" y="{y}" width="{box_w}" height="{box_h}" rx="24" '
                     f'fill="{color}"/><text x="{x + 24}" y="{y + 64}" font-size="44" fill="#ffffff">'
                     f'{escape(title)}</text><text x="{x + 24}" y="{y + 200}" font-size="120" '
                     f'font-weight="bold" fill="#ffffff">{count}</text>{body}</g>')
    y = 2 * (box_h + gap) + gap + 90
    for i, (word, color) in enumerate(health_rows(digest)):
        cx = 108 + i * 216
        parts.append(f'<circle class="health" cx="{cx}" cy="{y}" r="44" fill="{DOT[color]}"/>'
                     f'<text x="{cx}" y="{y + 100}" font-size="32" text-anchor="middle">{word}</text>')
    parts.append("</svg>")
    return "".join(parts)


def to_png(svg_path, png_path) -> str:
    """Пусто — картинка есть; иначе причина словами."""
    if shutil.which("convert") is None:
        return "convert не стоит: пакет imagemagick"
    try:
        done = subprocess.run(["convert", str(svg_path), str(png_path)], capture_output=True,
                              timeout=CONVERT_TIMEOUT_S, stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        return f"convert не уложился в {CONVERT_TIMEOUT_S} с"
    if done.returncode == 0 and Path(png_path).is_file() and Path(png_path).stat().st_size > 0:
        return ""
    return f"convert, код {done.returncode}: {done.stderr.decode(errors='replace').strip()[-300:]}"


def caption(digest, stale_at) -> str:
    line = (f"Сводка: сделано {len(digest.get('сделано') or [])}, идёт {len(digest.get('идёт') or [])}, "
            f"ждёт тебя {len(digest.get('ждёт_владельца') or [])}, аварий {len(digest.get('аварии') or [])}")
    if stale_at:
        line += f" · данные на {stale_at}"
    return line[:CAPTION_MAX]


def text_summary(digest, stale_at, ceiling) -> str:
    """Та же сводка словами, не длиннее потолка статуса: названия режутся раньше заголовков."""
    rows = block_rows(digest)
    for keep in range(LINES_PER_BLOCK, -1, -1):
        lines = [caption(digest, stale_at)]
        lines += [f"{title} {count}" + (": " + "; ".join(short(x) for x in items[:keep]) if keep and items else "")
                  for title, _, count, items in rows]
        text = "\n".join(lines)
        if len(text) <= ceiling:
            return text
    return text[:ceiling]


# ───────────────────────── расписание ─────────────────────────

def in_quiet(moment, quiet) -> bool:
    if not quiet:
        return False
    start, end = (int(x) for x in quiet.split("-"))
    hour = moment.hour
    return start <= hour < end if start <= end else hour >= start or hour < end


def laid_out_at():
    """«ГГГГ-ММ-ДД ЧЧ:ММ» последней раскладки харнеса (опись .layout-manifest); описи нет — пусто."""
    try:
        stamp = (Path(config.конфиг()["PROJECT_DIR"]) / ".layout-manifest").stat().st_mtime
    except (OSError, KeyError):
        return ""
    return dt.datetime.fromtimestamp(stamp).strftime("%Y-%m-%d %H:%M")


def due(moment, times, quiet, state):
    """Слот «ГГГГ-ММ-ДД ЧЧ:ММ» — последний наступивший сегодня и ещё не отправленный; иначе None.
    Копия, не славшая сводку ни разу, слоты до своей раскладки не пропускала: их ещё не было."""
    if in_quiet(moment, quiet):
        return None
    passed = sorted(t for t in times.split() if t <= moment.strftime("%H:%M"))
    if not passed:
        return None
    slot = f"{moment.date().isoformat()} {passed[-1]}"
    if not state.get("слот") and slot < laid_out_at():
        return None
    return None if state.get("слот") == slot else slot


def fingerprint(digest) -> str:
    body = {k: v for k, v in digest.items() if k != "ts"}
    return hashlib.sha256(json.dumps(body, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def load_state():
    try:
        return json.loads(panel_path("digest-picture.state.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def save_state(slot, fp):
    path = panel_path("digest-picture.state.json")
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps({"слот": slot, "отпечаток": fp}, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)


# ───────────────────────── дверь и карточки ─────────────────────────

def writer(*args):
    command = os.environ.get("DIGEST_ALERT_TASK") or os.environ.get("HARNESS_ALERT_TASK")
    cmd = [command] if command else [sys.executable, str(HERE / "alert-task.py")]
    subprocess.run([*cmd, *args], capture_output=True, timeout=60, stdin=subprocess.DEVNULL)


def send(door_args, on_request, chat):
    door = os.environ.get("DIGEST_TG_SEND") or str(HERE / "tg_send.sh")
    env = {**os.environ, "HARNESS_SENDER": SENDER}
    if chat:
        env["TG_CHAT_ID"] = chat
    extra = ["--несмотря-на-лимит"] if on_request else []
    done = subprocess.run(["bash", door, *door_args, "--вид", "сводка", *extra], env=env,
                          timeout=DOOR_TIMEOUT_S, stdin=subprocess.DEVNULL)
    return done.returncode


def deliver(digest, on_request, chat) -> int:
    stale_min = int(env_or_conf("DIGEST_STALE_MIN", "30"))
    taken = parse_ts(digest["ts"])
    stale_at = taken.strftime("%H:%M") if now() - taken > dt.timedelta(minutes=stale_min) else None
    if stale_at:
        writer(*"--key digest-picture:stale".split(), "--title", f"Сводка на старых данных ({stale_at})",
               "--text", "digest.json не обновлялся: разборщик report-digest.py стоит?")
    else:
        writer(*"--resolve digest-picture:stale".split())
    with tempfile.TemporaryDirectory(prefix="digest-picture-") as tmp:
        svg, png = Path(tmp) / "svodka.svg", Path(tmp) / "svodka.png"
        svg.write_text(render_svg(digest), encoding="utf-8")
        trouble = to_png(svg, png)
        if not trouble:
            writer(*"--resolve digest-picture:render".split())
            return send(["--photo", str(png), "--caption", caption(digest, stale_at)], on_request, chat)
    writer(*"--key digest-picture:render".split(), "--title", "Сводка ушла текстом: картинка не нарисована",
           "--text", trouble)
    ceiling = config.status_ceiling(config.из_файла(config.путь_harness_conf()))
    return send([text_summary(digest, stale_at, ceiling)], on_request, chat)


def read_digest():
    """digest.json разборщика; нет или битый — None, карточка digest-picture:render."""
    try:
        digest = json.loads(panel_path("digest.json").read_text(encoding="utf-8"))
        parse_ts(digest["ts"])
        return digest
    except (OSError, ValueError, KeyError, TypeError):
        writer(*"--key digest-picture:render".split(), "--title", "Сводка не нарисована: digest.json нет или битый",
               "--text", "разборщик report-digest.py стоит или пишет не то")
        return None


def main(argv) -> int:
    if "--по-запросу" not in argv and "--по-расписанию" not in argv:
        print("нужен --по-расписанию или --по-запросу [--чат ID]", file=sys.stderr)
        return 2
    if "--по-запросу" in argv:
        digest = read_digest()
        chat = argv[argv.index("--чат") + 1] if "--чат" in argv else None
        return 1 if digest is None else deliver(digest, True, chat)
    # Срок — раньше чтения: у новой копии digest.json ещё не писали, а карточку снимает только
    # отрисовка. Цена: поломка digest.json видна к слоту, а не через пять минут.
    state = load_state()
    slot = due(now(), env_or_conf("DIGEST_TIMES", "09:00 21:00"), env_or_conf("QUIET_HOURS", "00-08"), state)
    if slot is None:
        return 0
    digest = read_digest()
    if digest is None:
        return 1
    fp = fingerprint(digest)
    if state.get("отпечаток") == fp:
        return 0
    if deliver(digest, False, None) == 0:
        save_state(slot, fp)
    return 0


if __name__ == "__main__":
    sys.exit(events.run(SENDER, lambda: main(sys.argv[1:]), journal="digest-picture",
                        name="digest-picture", heartbeat="digest-picture"))
