#!/usr/bin/env python3
"""Пробы единого плана работ в порядке прибора очереди (`work-queue.py`).

Дефект 09.12.2026: смене работу выдаёт `--порядок`, а единый план 03.12
(ПЛАН.md стратегии 03.12 с прополкой) в порядок не
вписан — 442 plan-карточки шли порядком строк файла. Два источника «что
дальше». Стратегия владельца: «план — шаг за шагом до пустой карты».

Контракт (раздел `план_работ` в harness/config/queue.yaml):
  1. карточка фазы плана идёт раньше любой карточки хвоста того же яруса,
     при любой важности и свежести хвоста;
  2. фаза k раньше фазы k+1 при любой важности; внутри фазы — прежний вес;
  3. слово владельца, провал проверки и тревога сторожа — выше плана;
  4. закрытая и беклог-карточка плана в порядок не входит (план работу не
     воскрешает); «почему» называет фазу;
  5. без раздела — прежний порядок по весу;
  6. живая карта и живой queue.yaml (копии): первые 10 мест без сигналов
     выше плана — первая фаза, номера фаз не убывают.

Модуль берётся из WQ_SCRIPT (дверь для копии под мутацией), по умолчанию —
соседний `work-queue.py`. Живая карта копируется во временный каталог.

Прогон:
    python3 scripts/test_work_queue_plan.py
Последняя строка: «ПЛАН-ПОРЯДОК: случаев N, провалов M»; код 0 — все зелёные.
"""
import importlib.util
import os
import shutil
import sys
import tempfile
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = Path(os.environ.get("WQ_SCRIPT") or ROOT / "scripts" / "work-queue.py")
LINE = "h"
FIRST_N = 10


def load_module():
    sys.path.insert(0, str(SCRIPT.parent / "lib"))
    spec = importlib.util.spec_from_file_location("work_queue_plan", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


wq = load_module()


def settings(plan=None) -> dict:
    наст = dict(wq.НАСТРОЙКИ_ПО_УМОЛЧАНИЮ)
    наст["классы"] = {"шаг": 12, "по_умолчанию": 5, "слова": {1: ["токен"]}}
    if plan is not None:
        наст["план_работ"] = plan
    return наст


def order(cards, plan=None, attention=None, alarms=None) -> list[dict]:
    data = {"queue": [], "lines": [{"id": LINE, "tasks": cards}]}
    return wq.порядок(data, LINE, settings(plan), attention or {}, alarms or {},
                      внешние={})


def ids(places) -> list[str]:
    return [м["id"] for м in places]


PLAN = [{"фаза": "П0 поезд", "задачи": ["hr.p0"]},
        {"фаза": "Ф1 тормоза", "задачи": ["hr.f1", "hr.f1-closed", "hr.f1-backlog"]}]


def case_plan_beats_tail():
    got = ids(order([{"id": "hr.tail", "status": "plan", "title": "токен в журнале"},
                     {"id": "hr.p0", "status": "plan", "title": "поезд"}], PLAN))
    assert got == ["hr.p0", "hr.tail"], got


def case_phase_order():
    got = ids(order([{"id": "hr.f1", "status": "plan", "title": "токен"},
                     {"id": "hr.tail", "status": "plan", "title": "хвост"},
                     {"id": "hr.p0", "status": "plan", "title": "поезд"}], PLAN))
    assert got == ["hr.p0", "hr.f1", "hr.tail"], got


def case_signals_above_plan():
    cards = [{"id": "hr.p0", "status": "plan", "title": "поезд"},
             {"id": "hr.fail", "status": "test", "провал_проверки": "x", "title": "f"},
             {"id": "hr.alarm", "status": "plan", "title": "a"},
             {"id": "hr.word", "status": "plan", "title": "w", "источник": "inbox:1.5"}]
    got = ids(order(cards, PLAN, attention={"1.5": "срочно"}, alarms={"hr.alarm": "k:"}))
    assert got[-1] == "hr.p0" and set(got[:3]) == {"hr.fail", "hr.alarm", "hr.word"}, got


def case_closed_not_revived():
    places = order([{"id": "hr.f1-closed", "status": "done"},
                    {"id": "hr.f1-backlog", "status": "беклог"},
                    {"id": "hr.f1", "status": "plan", "title": "f"}], PLAN)
    assert ids(places) == ["hr.f1"], ids(places)
    assert "план: Ф1 тормоза" in places[0]["почему"], places[0]["почему"]


def case_no_plan_by_weight():
    got = ids(order([{"id": "hr.p0", "status": "plan", "title": "поезд"},
                     {"id": "hr.tail", "status": "plan", "title": "токен"}]))
    assert got == ["hr.tail", "hr.p0"], got


def case_live_copy():
    stand = Path(tempfile.mkdtemp(prefix="test-wq-plan-"))
    try:
        shutil.copy2(ROOT / "dev-map.yaml", stand / "dev-map.yaml")
        shutil.copy2(ROOT / "harness" / "config" / "queue.yaml", stand / "queue.yaml")
        data = yaml.safe_load((stand / "dev-map.yaml").read_text(encoding="utf-8"))
        наст = wq.настройки(stand / "queue.yaml")
        plan = наст.get("план_работ") or []
        assert len(plan) >= 2, f"в queue.yaml фаз плана {len(plan)}"
        phase = {ид: n for n, ф in enumerate(plan, 1) for ид in ф.get("задачи") or []}
        places = wq.порядок(data, "", наст, {}, {}, без_потолка=True, внешние={})
        signals = ("внимание владельца", "провалила проверку", "тревога сторожа")
        open_places = [м for м in places if м["ярус"] == wq.ЯРУС_ОТКРЫТОЙ
                       and not any(с in м["почему"] for с in signals)]
        assert open_places, "открытых мест нет"
        first = open_places[:FIRST_N]
        assert all(phase.get(м["id"]) == 1 for м in first), \
            [(м["id"], phase.get(м["id"])) for м in first]
        seq = [phase.get(м["id"], len(plan) + 1) for м in open_places]
        assert seq == sorted(seq), "номера фаз убывают в порядке"
        assert seq[-1] == len(plan) + 1, "хвоста после плана нет"
    finally:
        shutil.rmtree(stand, ignore_errors=True)


CASES = [case_plan_beats_tail, case_phase_order, case_signals_above_plan,
         case_closed_not_revived, case_no_plan_by_weight, case_live_copy]


def main() -> int:
    failed = 0
    for case in CASES:
        try:
            case()
            print(f"  ок    {case.__name__}")
        except Exception as exc:          # проба докладывает любую поломку прибора
            failed += 1
            print(f"  ПЛОХО {case.__name__}: {type(exc).__name__}: {exc}")
    print(f"ПЛАН-ПОРЯДОК: случаев {len(CASES)}, провалов {failed}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
