#!/usr/bin/env python3
"""Пробы единого плана работ в порядке прибора очереди (`work-queue.py`).

Дефект 09.12.2026: смене работу выдаёт `--порядок`, а единый план 03.12
(ПЛАН.md стратегии 03.12 с прополкой) в порядок не
вписан — 442 plan-карточки шли порядком строк файла. Два источника «что
дальше». Стратегия владельца: «план — шаг за шагом до пустой карты».

Контракт (раздел `план_работ` в work-plan.yaml в корне проекта — данные ЭТОЙ
установки, как dev-map.yaml; в пакет и публичную сборку не едет):
  1. карточка фазы плана идёт раньше любой карточки хвоста того же яруса,
     при любой важности и свежести хвоста;
  2. фаза k раньше фазы k+1 при любой важности; внутри фазы — прежний вес;
  3. слово владельца, провал проверки и тревога сторожа — выше плана;
  4. закрытая и беклог-карточка плана в порядок не входит (план работу не
     воскрешает); «почему» называет фазу;
  5. без раздела — прежний порядок по весу;
  6. живая карта и живой план (копии): первые 10 мест без сигналов
     выше плана — первая фаза, номера фаз не убывают;
  7. план не едет в пакет: work-plan.yaml не отображается в пакет, в
     queue.yaml (файл пакета) нет ни раздела плана, ни id карточек карты;
     раздел `план_работ`, оставшийся в queue.yaml копии, порядок не читает;
  8. живой `work-queue.py dev-map.yaml --порядок` называет фазу плана;
  9. карточка вне списков плана (дефект 19.12: 264 из 563 открытых вне плана,
     письма серверов вне плана 159 из 214) получает фазу по модулю своего
     `элемент` (поле `модули` фазы), иначе — фазу «входящие»; хвоста нет;
 10. живая карта: каждая открытая (wip/plan) карточка — в фазе плана; в плане
     нет id, которого нет ни в карте, ни в архиве карты;
 11. письмо сети — отчёт установки с итогом «встало» (поле итога И имя «-ok») —
     заводится беклогом с причиной, а не работой; иной итог — работа.

Модуль берётся из WQ_SCRIPT (дверь для копии под мутацией), по умолчанию —
соседний `work-queue.py`; сеть серверов — из EVO_SCRIPT, по умолчанию
`evolution-net.py`. Живая карта копируется во временный каталог.

Прогон:
    python3 scripts/test_work_queue_plan.py
Последняя строка: «ПЛАН-ПОРЯДОК: случаев N, провалов M, пропусков K»; код 0 — провалов нет.
Пропуск — живой случай без данных установки (нет плана, пустая карта): «нечего судить».
Дверь WORK_QUEUE_ROOT — корень живых данных (dev-map.yaml, work-plan.yaml, docs/).
"""
import importlib.util
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
# Живые карта и план — данные ЭТОЙ установки: у копии плана может не быть вовсе (находка
# sample-28: проба краснела на чужом плане). Дверь WORK_QUEUE_ROOT — корень этих данных.
DATA = Path(os.environ.get("WORK_QUEUE_ROOT") or ROOT)
SCRIPT = Path(os.environ.get("WQ_SCRIPT") or ROOT / "scripts" / "work-queue.py")
EVO = Path(os.environ.get("EVO_SCRIPT") or ROOT / "scripts" / "evolution-net.py")
LINE = "h"
FIRST_N = 10


def load_module(path: Path = SCRIPT, name: str = "work_queue_plan"):
    sys.path.insert(0, str(path.parent / "lib"))
    spec = importlib.util.spec_from_file_location(name, path)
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


class Skip(Exception):
    """Судить нечего: данных установки, о которых случай, нет — ни зелёное, ни красное."""


def live_plan() -> list:
    """Фазы живого плана установки; плана нет — Skip словами, а не красное."""
    path = DATA / "work-plan.yaml"
    plan = (wq.настройки(ROOT / "harness" / "config" / "queue.yaml", path).get("план_работ") or []
            if path.is_file() else [])
    if not plan:
        raise Skip("нечего судить: плана нет")
    return plan


def case_live_copy():
    if len(live_plan()) < 2:
        raise Skip("нечего судить: в плане одна фаза — порядку фаз не с чем сравниться")
    stand = Path(tempfile.mkdtemp(prefix="test-wq-plan-"))
    try:
        shutil.copy2(DATA / "dev-map.yaml", stand / "dev-map.yaml")
        shutil.copy2(ROOT / "harness" / "config" / "queue.yaml", stand / "queue.yaml")
        shutil.copy2(DATA / "work-plan.yaml", stand / "work-plan.yaml")
        data = yaml.safe_load((stand / "dev-map.yaml").read_text(encoding="utf-8"))
        наст = wq.настройки(stand / "queue.yaml", stand / "work-plan.yaml")
        plan = наст.get("план_работ") or []
        # Фаза — та же, что ставит порядок: строка плана, модуль, иначе «Входящие».
        # Карточка, заведённая после раскладки плана, в списке `задачи` не названа,
        # но в плане стоит (дефект 19.12: проба считала её хвостом и краснела).
        cards = {t.get("id"): t for line in data.get("lines") or [] for t in line.get("tasks") or []}
        def phase(ид):
            return wq.фаза_карточки(cards.get(ид, {"id": ид}), наст)[0]
        places = wq.порядок(data, "", наст, {}, {}, без_потолка=True, внешние={})
        signals = ("внимание владельца", "провалила проверку", "тревога сторожа")
        open_places = [м for м in places if м["ярус"] == wq.ЯРУС_ОТКРЫТОЙ
                       and not any(с in м["почему"] for с in signals)]
        assert open_places, "открытых мест нет"
        first = open_places[:FIRST_N]
        assert all(phase(м["id"]) == 1 for м in first), \
            [(м["id"], phase(м["id"])) for м in first]
        seq = [phase(м["id"]) for м in open_places]
        assert seq == sorted(seq), "номера фаз убывают в порядке"
        assert seq[-1] <= len(plan), "хвост вне плана есть"
    finally:
        shutil.rmtree(stand, ignore_errors=True)


def case_plan_not_in_package():
    compare_path = ROOT / "scripts" / "compare-with-package.py"
    spec = importlib.util.spec_from_file_location("compare_plan", compare_path)
    compare = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(compare)
    assert compare.место_в_пакете("work-plan.yaml") is None, "work-plan.yaml едет в пакет"
    text = (ROOT / "harness" / "config" / "queue.yaml").read_text(encoding="utf-8")
    assert "план_работ" not in (yaml.safe_load(text) or {}), "в queue.yaml раздел план_работ"
    data = yaml.safe_load((DATA / "dev-map.yaml").read_text(encoding="utf-8")) or {}
    card_ids = {t.get("id") for line in data.get("lines") or [] for t in line.get("tasks") or []} - {None}
    if not card_ids:
        raise Skip("нечего судить: в карте установки нет карточек")
    found = sorted(set(re.findall(r"hr\.[\w.-]+", text)) & card_ids)
    assert not found, f"в queue.yaml id карточек: {found[:3]}"


def case_queue_plan_ignored():
    stand = Path(tempfile.mkdtemp(prefix="test-wq-plan-"))
    try:
        (stand / "queue.yaml").write_text(yaml.safe_dump({"план_работ": PLAN}, allow_unicode=True),
                                          encoding="utf-8")
        наст = wq.настройки(stand / "queue.yaml")
        assert not wq.фазы_плана(наст), "план прочитан из queue.yaml"
        (stand / "work-plan.yaml").write_text(yaml.safe_dump({"план_работ": PLAN}, allow_unicode=True),
                                              encoding="utf-8")
        наст = wq.настройки(stand / "queue.yaml", stand / "work-plan.yaml")
        assert wq.фазы_плана(наст).get("hr.f1") == (2, "Ф1 тормоза"), wq.фазы_плана(наст)
    finally:
        shutil.rmtree(stand, ignore_errors=True)


def case_live_order_names_phase():
    # Живой прибор, а не копия двери: копия читает work-plan.yaml рядом с собой, а в
    # дерево копии мутационного прибора план не кладётся — чистая копия была бы красной.
    # Живой прибор читает план своего дерева: при двери на чужие данные судить его нечем.
    first = live_plan()[0]["фаза"]
    if DATA != ROOT:
        raise Skip("нечего судить: живой прибор читает план своего дерева, а не двери WORK_QUEUE_ROOT")
    live = ROOT / "scripts" / "work-queue.py"
    done = subprocess.run([sys.executable, str(live), str(ROOT / "dev-map.yaml"), "--порядок"],
                          capture_output=True, text=True, timeout=120)
    assert done.returncode == 0, done.stderr[-300:]
    assert f"план: {first}" in done.stdout, done.stdout[-400:]


INBOX_PLAN = [{"фаза": "П0 поезд", "задачи": ["hr.p0"]},
              {"фаза": "Входящие, разобрать", "входящие": True, "задачи": []},
              {"фаза": "Ш5+ выпуск", "модули": ["release"], "задачи": []}]


def case_default_phase():
    places = order([{"id": "hr.rel", "status": "plan", "title": "токен", "элемент": "release.deploy"},
                    {"id": "hr.evo-x", "status": "plan", "title": "токен"},
                    {"id": "hr.p0", "status": "plan", "title": "поезд"}], INBOX_PLAN)
    assert ids(places) == ["hr.p0", "hr.evo-x", "hr.rel"], ids(places)
    why = {м["id"]: м["почему"] for м in places}
    assert "план: Входящие, разобрать" in why["hr.evo-x"], why["hr.evo-x"]
    assert "план: Ш5+ выпуск" in why["hr.rel"], why["hr.rel"]
    наст = settings(INBOX_PLAN)
    assert wq.фаза_карточки({"id": "hr.n", "элемент": "network"}, наст) == (2, "Входящие, разобрать")
    assert wq.фаза_карточки({"id": "hr.n"}, settings()) == (1, ""), "без плана — хвост"


def plan_ids(plan) -> list:
    return [ид for ф in plan for ид in ф.get("задачи") or []]


def case_live_every_open_card_in_plan():
    live_plan()
    stand = Path(tempfile.mkdtemp(prefix="test-wq-plan-"))
    try:
        for name in ("dev-map.yaml", "work-plan.yaml"):
            shutil.copy2(DATA / name, stand / name)
        archive_path = DATA / "docs" / "dev-map-archive.yaml"
        archive = (yaml.safe_load(archive_path.read_text(encoding="utf-8")) or {}) if archive_path.is_file() else {}
        data = yaml.safe_load((stand / "dev-map.yaml").read_text(encoding="utf-8")) or {}
        наст = wq.настройки(stand / "queue.yaml", stand / "work-plan.yaml")
        cards = [t for line in data.get("lines") or [] for t in line.get("tasks") or []]
        opened = [t for t in cards if t.get("status") in ("wip", "plan")]
        outside = [t["id"] for t in opened if not wq.фаза_карточки(t, наст)[1]]
        assert not outside, f"вне плана {len(outside)} из {len(opened)}: {outside[:3]}"
        known = {t.get("id") for t in cards} | {t.get("id") for line in archive.get("lines") or []
                                                for t in line.get("tasks") or []}
        listed = plan_ids(наст.get("план_работ") or [])
        orphans = [ид for ид in listed if ид not in known]
        assert not orphans, f"id плана без карточки: {orphans[:3]}"
    finally:
        shutil.rmtree(stand, ignore_errors=True)


REPORT = "находки/sample-35/2026-12-18-update-c2bcb38-report-055730-ok.md"


def install_report(verdict: str, trouble: str = "null", reds: str = "", committed: str = "", tail: str = "") -> bytes:
    """reds и committed — значения полей «новые красные» и «ок» коммита укладки, tail — строки хвоста; пусто — поля нет."""
    return (f"# Отчёт установки: a → b, {verdict}\n\n```yaml\nотчёт-установки: 1\n"
            f"итог: {verdict}\nбеда: {trouble}\n" + (f"новые красные: {reds}\n" if reds else "")
            + (f"коммит укладки:\n  ок: {committed}\n" if committed else "") + tail + "```\n").encode()


def case_clean_install_report_backlog():
    evo = load_module(EVO, "evolution_net_plan")
    status, why = evo.card_status(REPORT, install_report("встало"))
    assert status == "беклог" and why, (status, why)
    for path, body in ((REPORT, install_report("частично")),
                       (REPORT.replace("-ok.md", "-rollback.md"), install_report("встало")),
                       (REPORT.replace("report", "reds"), install_report("встало"))):
        assert evo.card_status(path, body) == ("plan", ""), (path, evo.card_status(path, body))
    # Красные хвоста неизвестной давности и root-часть — не новая работа: о них копия пишет отдельно.
    status, reason = evo.card_status(REPORT, install_report("частично", reds="[]", committed="true"))
    assert status == "беклог" and "новых красных" in reason, (status, reason)
    for body in (install_report("частично", reds="\n- ворота выката", committed="true"),
                 install_report("частично", reds="[]", committed="false"),
                 install_report("частично", trouble="диск полон", reds="[]", committed="true"),
                 install_report("откат", reds="[]", committed="true"),
                 # Хвост без полного вердикта: новые красные не найдены, потому что их не досмотрели.
                 install_report("частично", reds="[]", committed="true", tail="хвост: нет итога\n"),
                 install_report("частично", reds="[]", committed="true", tail="хвост: выбор не получен\n"),
                 install_report("частично", reds="[]", committed="true", tail="хвост: без основы\n'хвост: не успели': проба\n")):
        assert evo.card_status(REPORT, body) == ("plan", ""), (body.decode(), evo.card_status(REPORT, body))
    card = yaml.safe_load("lines:\n  - id: h\n    tasks:\n"
                          + evo.render_card("hr.evo-x", "evolution:" + REPORT, "? от sample-35: x", "с",
                                            "беклог", why))
    task = card["lines"][0]["tasks"][0]
    assert task["status"] == "беклог" and task["closed_reason"] == why, task


CASES = [case_plan_beats_tail, case_phase_order, case_signals_above_plan,
         case_closed_not_revived, case_no_plan_by_weight, case_live_copy,
         case_plan_not_in_package, case_queue_plan_ignored, case_live_order_names_phase,
         case_default_phase, case_live_every_open_card_in_plan, case_clean_install_report_backlog]


def main() -> int:
    failed = skipped = 0
    for case in CASES:
        try:
            case()
            print(f"  ок    {case.__name__}")
        except Skip as why:
            skipped += 1
            print(f"  пропуск {case.__name__}: {why}")
        except Exception as exc:          # проба докладывает любую поломку прибора
            failed += 1
            print(f"  ПЛОХО {case.__name__}: {type(exc).__name__}: {exc}")
    print(f"ПЛАН-ПОРЯДОК: случаев {len(CASES)}, провалов {failed}, пропусков {skipped}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
