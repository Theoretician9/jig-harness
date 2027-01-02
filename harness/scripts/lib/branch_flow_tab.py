"""Файлы вкладки «План, ветки, выпуски»: чтение своего состояния, запись снимка, плана и истории.

Зовёт scripts/live-map.py. Что на вкладке — решает branch_flow.py; здесь — куда и когда писать:
история, план и состояние весят сотни килобайт и пишутся, только когда сменились.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import branch_flow
import branch_flow_facts as facts
import branch_flow_plan
import config
import events
import yaml_fast

SCRIPTS = Path(__file__).resolve().parent.parent
CONF = SCRIPTS.parent / "harness" / "config"
NO_TASK = ("", "-", None)
STALE_MIN_S = 90


def load_table(path) -> dict:
    return (yaml_fast.load(Path(path).read_text(encoding="utf-8")) or {}) if Path(path).exists() else {}


def write_atomic(path, text, mode):
    """Через временный файл и rename: читатель не увидит половину файла. Имя случайное, и файл
    создаётся заново (mkstemp: O_EXCL и O_NOFOLLOW): каталог панели пишут двое, и подложенная
    на предсказуемое имя ссылка увела бы запись в чужой файл."""
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as handle:
            os.fchmod(fd, mode)
            handle.write(text.encode())
        os.replace(tmp, path)
    except BaseException:
        os.unlink(tmp)
        raise


def launch_task(row):
    """Задача помощника; у ревьюера её нет, но есть строка «Часть: <задача>#n» поручения."""
    part = re.match(r"Часть: ([\w.-]+)", str((row.get("data") or {}).get("часть") or ""))
    return row["task"] if row.get("task") not in NO_TASK else part and part[1]


class FlowTab:
    """Вкладка «Ветки и выпуски»: свои файлы снимка и своё состояние, чтобы её беда и её вес не
    касались самой карты."""

    def __init__(self, folder, private, *, release_on, own_deploys):
        """folder — каталог состояния сборщика карты; private — имя → слово вместо него на странице."""
        self.state_path = folder / "live-map-flow.state.json"
        self.panel = Path(config.конфиг()["PANEL_STATE_DIR"])
        try:
            state = json.loads(self.state_path.read_text())
        except (OSError, ValueError):
            state = {}
        train = load_table(CONF / "release-train.yaml")
        own = config.конфиг(config.путь_harness_conf())
        self.flow = branch_flow.Flow(
            events.log_dir(), config.конфиг()["PROJECT_DIR"], state, load_table(os.environ.get("LIVE_MAP_FLOW_WORDS") or CONF / "live-map-flow.yaml"),
            branch_flow.make_scrub(private), release_wait_min=int(train.get("ждёт_очередь_мин") or 0),
            release_on=release_on, own_deploys=own_deploys,
            plan=branch_flow_plan.load(Path(config.конфиг()["PROJECT_DIR"])),
            letters=(os.path.expanduser(own.get("EVOLUTION_DIR") or ""), own.get("PUBLIC_BUILD_DIR") or ""))
        self.asks_path = folder / branch_flow.ASKS
        self.plain_path = folder / branch_flow.PLAIN
        self.plain_seen, self.asks = None, None
        self.past, self.past_seal, self.state_key, self.plan_text = None, None, None, None

    def write_past(self, past, head):
        """История пишется, лишь когда сменилась. Возврат — её печать: страница берёт историю заново по ней."""
        if past is not self.past:
            self.past_seal = hashlib.sha256(json.dumps(past, ensure_ascii=False).encode()).hexdigest()[:12]
            for name, part in (("history", past["недавно"]), ("older", past["раньше"])):
                write_atomic(self.panel / f"live-map-flow-{name}.json", json.dumps({**head, **part}, ensure_ascii=False), 0o640)
            self.past = past
        return self.past_seal

    def write_plan(self, plan, head):
        text = json.dumps(plan, ensure_ascii=False)
        if text != self.plan_text:
            write_atomic(self.panel / "live-map-flow-plan.json", json.dumps({**head, "план": plan}, ensure_ascii=False), 0o640)
            self.plan_text = text
        return hashlib.sha256(text.encode()).hexdigest()[:12]

    def read_plain(self):
        """Описания простыми словами — файл своего писателя; новые видны со следующего снимка."""
        try:
            seen = self.plain_path.stat().st_mtime_ns
            if seen != self.plain_seen:
                book = json.loads(self.plain_path.read_text(encoding="utf-8"))
                self.flow.plain, self.flow.delay = book.get("описания") or {}, book.get("почему")
                self.plain_seen = seen
        except (OSError, ValueError):
            pass      # писатель ещё не писал: на странице прежний заголовок с пометкой

    def start_writer(self):
        """Писатель описаний — отдельным процессом: модель отвечает секундами, снимок её не ждёт."""
        if self.asks:
            subprocess.Popen([sys.executable, str(SCRIPTS / "branch-descriptions.py")], stdin=subprocess.DEVNULL,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)

    def save_state(self):
        key = self.flow.state_key()
        if key != self.state_key:
            write_atomic(self.state_path, json.dumps(self.flow.state, ensure_ascii=False), 0o600)
            self.state_key = key

    def snap(self, period, now, tasks, launches):
        cpu = time.process_time()
        rows = [(launch_task(row), row) for row in launches.values()]
        helpers = {task: facts.epoch(row.get("с") or row["ts"]) for task, row in rows if task}
        reviews = {task for task, row in rows if task and (row.get("data") or {}).get("ревью")}
        self.read_plain()
        view, past = self.flow.step(now.timestamp(), tasks, helpers, reviews)
        # Сборщик живёт минуту, и следующий начинает с разбора карты задач: на занятой машине между
        # снимками проходит десяток секунд и больше. Порог короче минуты звал бы живое устаревшим.
        head = {"v": 1, "снято": now.isoformat(timespec="seconds"), "период_с": period, "порог_с": max(3 * period, STALE_MIN_S)}
        view["печать_истории"] = self.write_past(past, head)
        view["печать_плана"] = self.write_plan(self.flow.shown_plan, head)
        write_atomic(self.panel / "live-map-flow.json", json.dumps({**head, **view}, ensure_ascii=False), 0o640)
        self.save_state()
        asks = self.flow.asks()
        if asks != self.asks:
            write_atomic(self.asks_path, json.dumps(asks, ensure_ascii=False), 0o600)
            self.asks = asks
        return int((time.process_time() - cpu) * 1000)
