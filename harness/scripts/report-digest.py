#!/usr/bin/env python3
"""report-digest.py — разборщик отчётов под капотом: карточки косяков, digest.json.

Зачем. Служебное ушло под капот (журнал under-hood.jsonl), и теперь его читает только этот
разборщик. Раз в 10 минут, без модели, он:
  * строку с ключом задачи вида «карточка» (owner-senders.yaml model_task) отдаёт писателю тревог;
  * одинаковые служебные от одного источника (не меньше DIGEST_REPEAT_MAX за сутки) заводит
    карточкой-повтором;
  * весть с признаком беды (channel-kinds.yaml, признаки_беды) пересылает владельцу дверью
    канала аварией «найдено под капотом» и заводит карточку: вид размечен неверно;
  * собирает $PANEL_STATE_DIR/digest.json (и суточный архив в $LOG_DIR) для картинки статуса.

Журнал читается от смещения ($PANEL_STATE_DIR/report-digest.offset): строка, по которой
писатель тревог или дверь отказали, смещение не двигает — следующий проход повторит её.
Строки старше суток только считаются: ни карточек, ни пересылки по ним.

    report-digest.py            один проход
    report-digest.py --замер N  таблица «вид → в чат / под капот» за N суток; журнал под капотом
                                и digest.json не трогает; в чат в среднем больше одного
                                служебного или отчёта в сутки — карточка report-digest:leak
Коды: 0 проход дошёл · 1 --замер: писатель тревог отказал · 2 данные не читаются.
"""
import datetime as dt
import json
import os
import re
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE / "lib"))
sys.path.insert(0, str(HERE))
import yaml  # noqa: E402
import channel_kinds  # noqa: E402
import config  # noqa: E402
import copy_layer  # noqa: E402
import events  # noqa: E402
import yaml_fast  # noqa: E402

WINDOW_H = 24
REPEAT_MAX_DEFAULT = 5          # запас на случай копии, чьему harness.conf ключ ещё не доехал
# Писатель тревог ответил «сделано, повторять нечего»: 0 заведена/повтор, 4 отложено (лок карты
# занят, зов лёг в его очередь), 5 потолок открытых карточек сторожа (повтор того же не поможет).
WRITER_DONE = (0, 4, 5)
# Дверь ответила «сделано»: 0 ушло или придержано лимитом с досылом; 4 — отказ правил переписки,
# этот текст не пройдёт никогда, а беда уже лежит карточкой — повтор только встал бы на строке.
DOOR_DONE = (0, 4)
# Владельцу — начало вести: полный текст лежит в карточке, а простыня длиннее потолка правил
# переписки получила бы отказ двери.
FORWARD_TEXT_MAX = 600
SUBPROCESS_TIMEOUT = 60
CHAT_ROUTE, HOOD_ROUTE = "чат", "капот"
# Ключи своих карточек — только литералами в зовах писателя ниже: гейт отправителей
# (check-owner-senders.py) ищет их в тексте файла и требует к каждому --resolve.


class DataUnreadable(Exception):
    """Таблица видов или owner-senders не читаются — это поломка данных, код 2."""


def env_or_conf(key, default):
    return os.environ.get(key) or config.из_файла(config.путь_harness_conf()).get(key) or default


def now():
    return dt.datetime.now().astimezone()


def parse_ts(text):
    stamp = dt.datetime.fromisoformat(text)
    return stamp if stamp.tzinfo else stamp.astimezone()


def hood_path():
    return Path(events.log_dir()) / "under-hood.jsonl"


def panel_path(name):
    return Path(config.panel_state_dir()) / name


def write_atomic(path, text):
    """Через временный файл рядом: читатель (картинка статуса) не увидит половину JSON."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


# ───────────────────────── чтение журналов ─────────────────────────

def read_offset(offset_file, stat):
    """(inode, байт) → байт, с которого читать. Другой inode или файл короче — ротация: с нуля."""
    try:
        inode, pos = offset_file.read_text(encoding="utf-8").split()
        pos = int(pos)
    except (OSError, ValueError):
        return 0
    return pos if int(inode) == stat.st_ino and pos <= stat.st_size else 0


def parse_hood_line(raw):
    """Строка журнала под капотом → словарь или None, если не строка события (битая)."""
    try:
        obj = json.loads(raw)
    except ValueError:
        return None
    if not (isinstance(obj, dict) and isinstance(obj.get("data"), dict) and isinstance(obj.get("ts"), str)):
        return None
    try:
        parse_ts(obj["ts"])
    except ValueError:
        return None
    return obj


def read_new_rows(hood, offset_file):
    """(строки, битых, конец) от смещения. У строки — её начало и конец в байтах.

    Недописанный хвост без перевода строки не читается: его допишет пишущий, и тогда он
    станет строкой, а не битой."""
    try:
        stat = hood.stat()
    except OSError:
        return [], 0, 0
    start = read_offset(offset_file, stat)
    with hood.open("rb") as fh:
        fh.seek(start)
        chunk = fh.read()
    rows, broken, pos = [], 0, start
    for raw in chunk.splitlines(keepends=True):
        if not raw.endswith(b"\n"):
            break
        obj = parse_hood_line(raw.decode("utf-8", "replace"))
        if obj is None:
            broken += 1
        else:
            rows.append({"obj": obj, "start": pos, "end": pos + len(raw)})
        pos += len(raw)
    return rows, broken, pos


def read_window(path, hours):
    """Строки журнала за последние hours часов по их ts (битые и без ts — мимо)."""
    since = now() - dt.timedelta(hours=hours)
    found = []
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return found
    for raw in lines:
        try:
            obj = json.loads(raw)
            if parse_ts(obj["ts"]) >= since:
                found.append(obj)
        except (ValueError, KeyError, TypeError):
            continue
    return found


# ───────────────────────── данные: таблицы ─────────────────────────

def senders_path():
    return os.environ.get("HARNESS_OWNER_SENDERS") or str(
        config.корень_дерева(__file__) / "harness" / "config" / "owner-senders.yaml")


def card_keys(senders):
    """(точные ключи, префиксы) вида card из model_task; «*» на конце — префикс."""
    exact, prefixes = set(), []
    for entries in (senders.get("model_task") or {}).values():
        for entry in entries or []:
            key = entry.get("key") if entry.get("kind") == "card" else None
            if not key:
                continue
            if key.endswith("*"):
                prefixes.append(key[:-1])
            else:
                exact.add(key)
    return exact, prefixes


def is_card_key(key, exact, prefixes):
    return key in exact or any(key.startswith(p) for p in prefixes)


def load_tables():
    """(таблица видов, признаки беды, ключи-карточки). DataUnreadable — данные негодны."""
    try:
        kinds = channel_kinds.load()
        signs = [w.lower() for w in channel_kinds.alarm_signs(kinds)]
        senders = copy_layer.load_registry("owner-senders", senders_path())
    except (ValueError, OSError, yaml.YAMLError) as exc:
        raise DataUnreadable(str(exc)) from exc
    return kinds, signs, card_keys(senders)


# ───────────────────────── зовы: писатель тревог и дверь ─────────────────────────

def alert_command():
    writer = os.environ.get("HARNESS_ALERT_TASK")
    return [writer] if writer else [sys.executable, str(HERE / "alert-task.py")]


def call_writer(*args):
    done = subprocess.run([*alert_command(), *args], capture_output=True, text=True,
                          timeout=SUBPROCESS_TIMEOUT, stdin=subprocess.DEVNULL)
    return done.returncode


def raise_card(key_args, title, text):
    """Код писателя тревог. Повтор ключа — строка его журнала, не новая карточка.

    key_args — ["--key", ключ]: свои ключи пишутся целой строкой «--key ключ».split()."""
    return call_writer(*key_args, "--title", title[:110], "--text", text)


def src_slug(src):
    """harness/demons/speed_mode.py → speed-mode. Ключ тревоги не знает «/» и «_»."""
    base = Path(src).stem.lower() if src and src != "?" else ""
    return re.sub(r"[^a-z0-9.-]+", "-", base).strip("-") or "unknown"


def is_alarm(text, signs):
    low = text.lower()
    return any(sign in low for sign in signs)


def forward_alarm(src, text):
    """Весть владельцу: вид «авария» с пометкой, что нашли под капотом. Код двери."""
    if len(text) > FORWARD_TEXT_MAX:
        text = text[:FORWARD_TEXT_MAX] + "…"
    done = subprocess.run(["bash", str(HERE / "tg_send.sh"), "--вид", "авария",
                           f"найдено под капотом ({src}): {text}"],
                          capture_output=True, text=True, timeout=SUBPROCESS_TIMEOUT,
                          stdin=subprocess.DEVNULL, env={**os.environ, "HARNESS_SENDER": "scripts/report-digest.py"})
    return done.returncode


# ───────────────────────── проход ─────────────────────────

class Hidden:
    """Найденная беда за сутки: состояние живёт между проходами, иначе счёт не восстановить."""

    def __init__(self):
        self.path = panel_path("report-digest.state.json")
        since = now() - dt.timedelta(hours=WINDOW_H)
        try:
            saved = json.loads(self.path.read_text(encoding="utf-8")).get("hidden") or []
        except (OSError, ValueError):
            saved = []
        self.rows = [r for r in saved if parse_ts(r["ts"]) >= since]

    def add(self, src, forwarded):
        self.rows.append({"ts": now().isoformat(timespec="seconds"), "src": src, "переслано": forwarded})

    def save(self):
        write_atomic(self.path, json.dumps({"hidden": self.rows}, ensure_ascii=False))

    def counts(self):
        return {"найдено": len(self.rows), "переслано": sum(1 for r in self.rows if r["переслано"])}


def handle_alarm(src, text, hidden):
    """Карточка раньше пересылки: карточка идемпотентна, а пересылку при повторе не вернуть."""
    slug = src_slug(src)
    card = raise_card(f"--key report-digest:hidden-alarm:{slug}".split(),
                      f"Беда под капотом ({src}): вид размечен неверно", text)
    if card not in WRITER_DONE:
        return False
    sent = forward_alarm(src, text)
    if sent not in DOOR_DONE:
        return False
    hidden.add(src, forwarded=sent == 0)
    return True


def handle_row(obj, tables, hidden):
    """True — строка обработана; False — отказ писателя или двери, проход встаёт на ней."""
    _kinds, signs, (exact, prefixes) = tables
    if parse_ts(obj["ts"]) < now() - dt.timedelta(hours=WINDOW_H):
        # Дверь звала писателя ещё при отправке. Первый проход после включения (журнал копился
        # неделями) иначе переслал бы владельцу все старые беды и поднял бы снятые карточки.
        return True
    data, src = obj["data"], obj.get("src", "?")
    text, key = str(data.get("text", "")), data.get("task_key")
    if key and is_card_key(key, exact, prefixes):
        # Звонящий уже разметил весть как работу модели: владельцу её не пересылаем.
        return raise_card(["--key", key], f"Под капотом ({src}): {text[:80]}", text) in WRITER_DONE
    if is_alarm(text, signs):
        return handle_alarm(src, text, hidden)
    return True


def process(rows, tables, hidden):
    """Байт, с которого начать следующий проход, если встали на отказе; иначе None."""
    for row in rows:
        if not handle_row(row["obj"], tables, hidden):
            return row["start"]
    return None


def repeat_signature(text):
    """Цифры — «#»: время и счёты в тексте иначе делают каждую повторную весть «новой»."""
    return re.sub(r"\d+", "#", text)


def repeats(window_rows, threshold, fresh_srcs=None):
    """src → текст, у которых одинаковых служебных без ключа за сутки не меньше порога.

    fresh_srcs — судятся только они: иначе писатель получал бы «повтор» каждые 10 минут,
    пока строки не уйдут из окна. None — судятся все (для снятия карточек, см. resolve_quiet)."""
    counts = {}
    for obj in window_rows:
        data = obj.get("data") or {}
        if data.get("kind") != "служебное" or data.get("task_key"):
            continue
        if fresh_srcs is not None and obj.get("src") not in fresh_srcs:
            continue
        sig = (obj["src"], repeat_signature(str(data.get("text", ""))))
        counts[sig] = counts.get(sig, 0) + 1
    return {src: sig for (src, sig), n in counts.items() if n >= threshold}


def repeat_threshold():
    return int(env_or_conf("DIGEST_REPEAT_MAX", REPEAT_MAX_DEFAULT))


def raise_repeats(window_rows, fresh_srcs):
    threshold = repeat_threshold()
    for src, text in repeats(window_rows, threshold, fresh_srcs).items():
        # Отказ писателя здесь не держит смещение: строки уже разобраны, а чатящий источник
        # даст свежие строки, и следующий проход судит его снова.
        raise_card(f"--key report-digest:repeat:{src_slug(src)}".split(),
                   f"Повтор под капотом ({src}) ≥ {threshold} за сутки",
                   f"{src}: «{text[:150]}» — одинаковых вестей за сутки не меньше {threshold}")


def resolve_quiet(open_keys, window_rows, hidden, broken):
    """Карточки разборщика, чья причина ушла из окна суток, — «зелёные»: без этого карточка
    повтора или беды висела бы вечно, а вторая беда того же источника не вернула бы её."""
    repeating = {src_slug(src) for src in repeats(window_rows, repeat_threshold())}
    alarming = {src_slug(row["src"]) for row in hidden.rows}
    for key in open_keys:
        slug = key.rsplit(":", 1)[-1]
        if key.startswith("report-digest:repeat:") and slug not in repeating:
            call_writer(*f"--resolve report-digest:repeat:{slug}".split())
        elif key.startswith("report-digest:hidden-alarm:") and slug not in alarming:
            call_writer(*f"--resolve report-digest:hidden-alarm:{slug}".split())
        elif key == "report-digest:broken" and not broken:
            call_writer(*"--resolve report-digest:broken".split())


def save_offset(offset_file, hood, position):
    try:
        inode = hood.stat().st_ino
    except OSError:
        return
    write_atomic(offset_file, f"{inode} {position}\n")


# ───────────────────────── digest.json ─────────────────────────

def load_module(name, file):
    import importlib.util
    spec = importlib.util.spec_from_file_location(name, HERE / file)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def devmap_path():
    project = config.конфиг().get("PROJECT_DIR") or str(HERE.parent)
    return Path(os.environ.get("HARNESS_DEVMAP") or Path(project) / "dev-map.yaml")


def open_alerts():
    """Открытые ключи писателя тревог: [(ключ, с)]."""
    done = subprocess.run([*alert_command(), "--open"], capture_output=True, text=True,
                          timeout=SUBPROCESS_TIMEOUT, stdin=subprocess.DEVNULL, check=True)
    items = []
    for line in done.stdout.splitlines():
        parts = line.split("\t")
        if len(parts) >= 4:
            items.append((parts[0], parts[3].removeprefix("с ")))
    return items


def work_picture(dev_map):
    status_picture = load_module("status_picture", "status_picture.py")
    cards = status_picture.cards_of(dev_map)
    since = now() - dt.timedelta(hours=WINDOW_H)
    done = [{"id": c["id"], "title": c.get("title", "")}
            for c in cards if status_picture.finished_lately(c, since, set())]
    going = [{"id": c["id"], "этап": c.get("этап")} for c in cards if c.get("status") == "wip"]
    waiting = load_module("work_queue", "work-queue.py").ждёт_владельца(dev_map)
    asking = [{"id": None, "вопрос": name, "кнопка": None} for name in waiting["имена"]]
    return done, going, asking


def last_gates():
    path = Path(events.log_dir()) / "ворота-итог.jsonl"
    try:
        lines = [ln for ln in path.read_text(encoding="utf-8").splitlines() if ln.strip()]
        last = json.loads(lines[-1])
    except (OSError, IndexError, ValueError):
        return None
    return "зелёные" if last.get("чисто") is True else f"красные {last.get('красных', 0)}"


def machine_load():
    try:
        snapshot = json.loads(panel_path("live-map.json").read_text(encoding="utf-8"))
        return snapshot["машина"]["load1"]
    except (OSError, ValueError, KeyError):
        return None


def limit_holds():
    done = subprocess.run([sys.executable, str(HERE / "limit_mark.py"), "--лимит-держится"],
                          capture_output=True, text=True, timeout=SUBPROCESS_TIMEOUT, stdin=subprocess.DEVNULL)
    return "да" if done.returncode == 0 else "нет"


def count_by_kind(rows, kinds_of_route, kind_of):
    counts = dict.fromkeys(kinds_of_route, 0)
    for row in rows:
        kind = kind_of(row)
        if kind in counts:
            counts[kind] += 1
    return counts


def channel_counts(kinds, hood_rows, hidden):
    def kinds_by(route_name):
        return [k for k, spec in kinds["виды"].items() if spec["маршрут"] == route_name]
    out_rows = read_window(Path(events.log_dir()) / "tg_out.jsonl", WINDOW_H)
    ack_rows = read_window(Path(events.log_dir()) / "доставка.jsonl", WINDOW_H)
    return {"в_чат": count_by_kind(out_rows, kinds_by(CHAT_ROUTE), lambda r: r.get("kind")),
            "под_капот": count_by_kind(hood_rows, kinds_by(HOOD_ROUTE), lambda r: (r.get("data") or {}).get("kind")),
            "квитанции": sum(1 for r in ack_rows if r.get("event") == "delivery.ack"),
            "hidden_alarm": hidden.counts()}


def build_digest(kinds, hood_rows, hidden, broken):
    done, going, asking = work_picture(yaml_fast.load(devmap_path().read_text(encoding="utf-8")) or {})
    alerts = open_alerts()
    return {
        "ts": now().isoformat(timespec="seconds"), "v": 1, "окно_ч": WINDOW_H,
        "сделано": done, "идёт": going, "ждёт_владельца": asking,
        "аварии": [{"ключ": key, "с": since, "открыта": True} for key, since in alerts],
        # Источников диска и токенов за сутки у разборщика нет, а считать заново — против §5.2.
        "здоровье": {"диск_проц": None, "нагрузка": machine_load(), "лимит": limit_holds(),
                     "ворота": last_gates(),
                     "мёртвых_демонов": sum(1 for key, _ in alerts if key.startswith("heartbeat-watch:dead:")),
                     "токены_сутки_k": None},
        "канал": channel_counts(kinds, hood_rows, hidden),
        "битых": broken,
    }


def write_digest(digest):
    text = json.dumps(digest, ensure_ascii=False, indent=1)
    write_atomic(panel_path("digest.json"), text)
    write_atomic(Path(events.log_dir()) / f"digest-{now().date().isoformat()}.json", text)


# ───────────────────────── проходы верхнего уровня ─────────────────────────

def one_pass():
    try:
        tables = load_tables()
    except DataUnreadable as exc:
        print(f"report-digest: {exc}", file=sys.stderr)
        return 2
    hood, offset_file, hidden = hood_path(), panel_path("report-digest.offset"), Hidden()
    rows, broken, end = read_new_rows(hood, offset_file)
    stopped_at = process(rows, tables, hidden)
    # Смещение и состояние — до сборки digest.json: упавшая сборка не должна заставить
    # следующий проход переслать то же самое второй раз.
    save_offset(offset_file, hood, end if stopped_at is None else stopped_at)
    hidden.save()
    if broken:
        raise_card("--key report-digest:broken".split(), "Под капотом битые строки журнала",
                   f"В журнале под капотом за проход {broken} строк не по форме: писатель журнала сломан")
    window = read_window(hood, WINDOW_H)
    raise_repeats(window, {r["obj"].get("src") for r in rows})
    resolve_quiet([key for key, _ in open_alerts()], window, hidden, broken)
    write_digest(build_digest(tables[0], window, hidden, broken))
    return 0


def measure(days):
    """Таблица «вид → в чат / под капотом» за days суток и утечка служебного в чат."""
    try:
        kinds = channel_kinds.load()
    except ValueError as exc:
        print(f"report-digest: {exc}", file=sys.stderr)
        return 2
    hours = days * 24
    out_rows = read_window(Path(events.log_dir()) / "tg_out.jsonl", hours)
    hood_rows = read_window(hood_path(), hours)
    chat = {k: sum(1 for r in out_rows if r.get("kind") == k) for k in kinds["виды"]}
    hood = {k: sum(1 for r in hood_rows if (r.get("data") or {}).get("kind") == k) for k in kinds["виды"]}
    for kind in kinds["виды"]:
        print(f"{kind}\t{chat[kind]}\t{hood[kind]}")
    print("без вида\t{}\t{}".format(sum(1 for r in out_rows if not r.get("kind")),
                                   sum(1 for r in hood_rows if not (r.get("data") or {}).get("kind"))))
    leaked = chat["служебное"] + chat["отчёт"]
    if leaked / days <= 1:
        call_writer(*"--resolve report-digest:leak".split())
        return 0
    text = f"За {days} сут в чат ушло служебных и отчётов: {leaked} (в среднем {leaked / days:.1f} в сутки)"
    return 0 if raise_card("--key report-digest:leak".split(), "Служебное утекает в чат", text) in WRITER_DONE else 1


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if argv[:1] == ["--замер"] and len(argv) == 2 and argv[1].isdigit() and int(argv[1]) > 0:
        return measure(int(argv[1]))
    if argv:
        print(__doc__, file=sys.stderr)
        return 2
    return events.run("scripts/report-digest.py", one_pass, journal="report-digest",
                      name="report-digest", heartbeat="report-digest")


if __name__ == "__main__":
    sys.exit(main())
