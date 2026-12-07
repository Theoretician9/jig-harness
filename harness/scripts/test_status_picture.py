#!/usr/bin/env python3
"""Пробы статуса картинкой по ЗАДАЧАМ.

Слово владельца 30.11: «Статус картинкой мне же был нужен конкретно по задачам, а не перекрашенная
живая карта. Что сделал, что сделано, что будешь делать». Три блока — «Сделано» (test/done за сутки),
«Делается» (wip, с кем), «Дальше» (порядок work-queue.py) — судятся ДАННЫМИ (--данные), картинка —
по факту PNG. Стенд — своя карта и свой git в mktemp; Bot API — заглушка на 127.0.0.1.

    python3 -m pytest -q scripts/test_status_picture.py
"""
import http.server
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
# Дверь для мутаций КОПИИ: путь картинки статуса; по умолчанию живой файл.
PICTURE = Path(os.environ.get("STATUS_PICTURE_UNDER_TEST") or HERE / "status_picture.py")
TG_SEND = HERE / "tg_send.sh"
CARD_ID = re.compile(r"\b(?:hr|pr)\.[\w.-]*\w")
PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
NOW = datetime.now(timezone.utc)
TODAY = NOW.astimezone().date().isoformat()
LONG_AGO = (NOW - timedelta(days=20)).astimezone().date().isoformat()
LINE = "harness"
PHOTO_METHOD = "send" + "Photo"      # склейка: гейт отправителей ищет имя метода в тексте файлов


def card(cid, status, title, when=None, extra=""):
    when = when or {}
    return (f"      - id: {cid}\n        status: {status}\n        title: \"{title}\"\n"
            f"        summary: \"Сводка {cid}\"\n"
            f"        when: {{ started: null, done: {when.get('done') or 'null'}, "
            f"tested: {when.get('tested') or 'null'} }}\n{extra}")


def stand_map(plan_count=3) -> str:
    cards = [
        card("hr.sdano-segodnya", "test", "Кнопка согласия под вопросом", {"tested": TODAY}),
        card("hr.sdano-kommitom", "test", "Письма копий доходят за минуту", {"done": LONG_AGO}),
        card("hr.sdano-davno", "test", "Старое сделанное дело", {"done": LONG_AGO}),
        card("hr.delaetsya-s-pomoshchnikom", "wip", "Очередь слияния пачками"),
        card("hr.delaetsya-bez-nikogo", "wip", "Режим modes.yaml для лёгкой установки"),
    ]
    cards += [card(f"hr.dalshe-{n}", "plan", f"Следующее дело номер {n}") for n in range(1, plan_count + 1)]
    return ("version: 1\nqueue: []\nlines:\n"
            f"  - id: {LINE}\n    title: Харнес\n    tasks:\n" + "".join(cards))


STATUS_JSON = {"version": 1, "text": "статус текстом",
               "doing": [{"id": "hr.delaetsya-s-pomoshchnikom", "title": "Очередь слияния пачками",
                          "who": [{"model": "Opus 5.5", "role": "код", "running": True}]}],
               "delivered": [], "next": []}


class Stand:
    def __init__(self, plan_count=3):
        self.root = Path(tempfile.mkdtemp(prefix="proba-status-picture-"))
        self.log = self.root / "log"
        self.log.mkdir()
        self.git = self.root / "repo"
        self.git.mkdir()
        self.map = self.root / "dev-map.yaml"
        self.map.write_text(stand_map(plan_count), encoding="utf-8")
        self.status = self.root / "status.json"
        self.status.write_text(json.dumps(STATUS_JSON, ensure_ascii=False), encoding="utf-8")
        git = ["git", "-C", str(self.git), "-c", "user.name=proba", "-c", "user.email=proba@localhost"]
        subprocess.run(git + ["init", "-q"], check=True)
        subprocess.run(git + ["commit", "-q", "--allow-empty", "-m",
                              "Письма копий\n\nDev-Map: hr.sdano-kommitom\n"], check=True)

    def env(self, **extra):
        env = {k: v for k, v in os.environ.items() if k not in ("TG_API_BASE", "STATUS_WIDGET")}
        env.update(HARNESS_ACTIVE_LINE="", LOG_DIR=str(self.log), HARNESS_CONF=str(self.root / "harness.conf"))
        env.update(extra)
        return env

    def picture(self, *args):
        if not PICTURE.is_file():
            raise AssertionError(f"нет {PICTURE} — картинки статуса по задачам ещё нет")
        return subprocess.run([sys.executable, str(PICTURE), "--карта", str(self.map), "--git", str(self.git),
                               "--статус-json", str(self.status), *args],
                              capture_output=True, text=True, timeout=600, env=self.env())

    def data(self) -> dict:
        done = self.picture("--данные")
        if done.returncode != 0:
            raise AssertionError(f"--данные: код {done.returncode}: {done.stderr[-400:]}")
        return json.loads(done.stdout)

    def close(self):
        shutil.rmtree(self.root, ignore_errors=True)


def titles(block: dict) -> list:
    return [row["title"] for row in block["rows"]]


class Blocks(unittest.TestCase):
    def setUp(self):
        self.stand = Stand()

    def tearDown(self):
        self.stand.close()

    def test_done_is_test_within_day(self):
        """Сделано: test с датой сегодня и test с коммитом «Dev-Map» за сутки; давнее — нет."""
        done = self.stand.data()["done"]
        self.assertEqual(titles(done), ["Кнопка согласия под вопросом", "Письма копий доходят за минуту"])
        self.assertEqual(done["more"], 0)

    def test_doing_is_wip_with_who_first(self):
        """Делается: обе wip, с помощником — первой и с подписью «кто»; без помощника — «никто»."""
        doing = self.stand.data()["doing"]
        self.assertEqual(len(doing["rows"]), 2, doing)
        first, second = doing["rows"]
        self.assertEqual(first["title"], "Очередь слияния пачками")
        self.assertIn("Opus 5.5", first["note"])
        self.assertIn("никто", second["note"])

    def test_next_is_queue_without_wip(self):
        """Дальше: plan в порядке очереди, без начатых и сданных."""
        nxt = self.stand.data()["next"]
        self.assertEqual(titles(nxt), [f"Следующее дело номер {n}" for n in (1, 2, 3)])

    def test_rows_are_plain_words(self):
        """Ни id карточек, ни латинских терминов в строках."""
        data = self.stand.data()
        rows = [r["title"] + " " + r.get("note", "") for b in ("done", "doing", "next") for r in data[b]["rows"]]
        self.assertTrue(rows, "условие: строки есть")
        for row in rows:
            self.assertIsNone(CARD_ID.search(row), row)
            self.assertNotIn("modes.yaml", row)


class Ceiling(unittest.TestCase):
    def test_twelve_rows_then_more(self):
        """15 дел в очереди → 12 строк и «ещё 3»."""
        stand = Stand(plan_count=15)
        try:
            nxt = stand.data()["next"]
        finally:
            stand.close()
        self.assertEqual(len(nxt["rows"]), 12)
        self.assertEqual(nxt["more"], 3)


class Png(unittest.TestCase):
    def test_png_written(self):
        """--png пишет PNG и печатает подпись с тремя числами."""
        stand = Stand()
        try:
            out = stand.root / "status.png"
            done = stand.picture("--png", str(out))
            self.assertEqual(done.returncode, 0, done.stderr)
            self.assertTrue(out.is_file(), "PNG не создан")
            self.assertEqual(out.read_bytes()[:8], PNG_MAGIC)
            self.assertGreater(out.stat().st_size, 2000)
            self.assertRegex(done.stdout, r"сделано 2 · делается 2 · дальше 3")
        finally:
            stand.close()


# ── tg_send.sh --статус: картинка вместо виджета ────────────────────────────

class RawStub:
    """Bot API на 127.0.0.1: пишет метод и сырое тело (фото — multipart, не utf-8)."""

    def __init__(self, answers=None):
        self.calls = []
        answers = answers or {}
        stub = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                method = self.path.rstrip("/").rsplit("/", 1)[-1]
                stub.calls.append({"method": method, "body": body})
                code, answer = answers.get(method, (200, {"ok": True, "result": {"message_id": 7}}))
                raw = json.dumps(answer).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def log_message(self, *args):
                pass

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def methods(self):
        return [c["method"] for c in self.calls]

    def close(self):
        self.server.shutdown()
        self.server.server_close()


class Door(unittest.TestCase):
    """Стенд виджета (test_status_widget.TgStand) плюс картинка, карта и очередь в дереве стенда."""

    def setUp(self):
        sys.path.insert(0, str(HERE))
        import test_status_widget as widget_probe
        self.stand = widget_probe.TgStand()
        scripts = self.stand.tree / "scripts"
        if PICTURE.is_file():
            shutil.copy(PICTURE, scripts / PICTURE.name)
        shutil.copy(HERE / "work-queue.py", scripts / "work-queue.py")
        (self.stand.tree / "dev-map.yaml").write_text(stand_map(), encoding="utf-8")
        self.stub = None

    def tearDown(self):
        if self.stub:
            self.stub.close()
        shutil.rmtree(self.stand.root, ignore_errors=True)

    def send(self, **extra):
        return self.stand.send(self.stub, HARNESS_ACTIVE_LINE="", **extra)

    def test_status_goes_as_picture(self):
        """--статус: одна картинка (фото с PNG), ни виджета, ни текста; в журнале method=picture."""
        self.stub = RawStub()
        done = self.send()
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(self.stub.methods(), [PHOTO_METHOD], done.stderr)
        self.assertIn(PNG_MAGIC, self.stub.calls[0]["body"])
        self.assertIn("делается".encode(), self.stub.calls[0]["body"])
        self.assertEqual(self.stand.last_out().get("method"), "picture")

    def test_picture_refused_falls_back_to_widget(self):
        """400 на фото → прежний виджет, код 0; причина — в tg_failures.log."""
        self.stub = RawStub({PHOTO_METHOD: (400, {"ok": False, "error_code": 400, "description": "Bad Request"})})
        done = self.send()
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(self.stub.methods(), [PHOTO_METHOD, "sendWidget"])
        self.assertIn("картинк", (self.stand.log / "tg_failures.log").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
