#!/usr/bin/env python3
"""Пробы П6 разбора выкатов 12.12.2026: красный master — стоп линии, чужое красное не даёт
ветке отказа.

Откуда взята. Журнал merge-queue.jsonl на 12.12: из отказов «ворота» 114 — держимые заявки
(все красные красны и на master), но итог у них тот же код 3 «ворота», что у своей красной;
помощник и оркестратор читают отказ и чинят ветку, которая не ломала ничего. Замер П5:
с 08.12 такие отказы стоили слиятелю 16,1 ч (+4,4 ч смешанных). Красный master при этом
карточки не получает, и сколько он красен, не видит никто.

Контракт:
  * держимая заявка (все красные выбора красны и на master) получает итог 11 «держится», а не
    3 «ворота» — на всех трёх путях: суд пачки (settle_guilty), держание без ворот при заборе
    (hold_still_red), подача помощником держимой ветки (submit);
  * держимая не сливается, пока master красен по её красным; master позеленел — повторный суд
    и слияние (код 0);
  * ветка со своей красной (зелёной на master) — отказ 3 «ворота», как сейчас; не держится;
  * красный master — одна карточка на эпизод: метка тревоги merge-queue:master-red, дежурный
    отдаёт её alert-task.py один раз, сколько бы веток ни держалось и обходов ни прошло;
    master позеленел — дежурный гасит её (--resolve=merge-queue:master-red);
  * master красен дольше MERGE_QUEUE_MASTER_RED_ALARM_H (по умолчанию 2 ч) — одна строка
    mq.master-красен-долго в журнале очереди и одна тревога merge-queue:master-red-long за
    эпизод, а не на каждом обходе дежурного (раз в 5 мин).
Допуск известного красного (learn_master / master_red_names) пробы не расширяют: «держится»
только там, где сегодня держится.

Стенд — Stand из scripts/test_merge_queue.py (свой проект, пакет, LOG_DIR, заглушки ворот и
alert-task.py); боевые журналы не трогаются. Дверь мутаций: HARNESS_MERGE_QUEUE — путь
механизма (мутировать КОПИЮ).

Прогон: python3 scripts/test_merge_queue_red_master.py
"""
from __future__ import annotations

import os
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_merge_queue as mq  # noqa: E402

HELD_CODE, HELD_RESULT = 11, "держится"
CARD_KEY = "merge-queue:master-red"
LONG_KEY = "merge-queue:master-red-long"
LONG_EVENT = "mq.master-красен-долго"
# Порог тревоги в часах на стенде: ~1 с, чтобы проба не ждала двух часов.
SHORT_ALARM_H = "0.0003"


def stub_doors(s: mq.Stand) -> None:
    """Заглушки alert-task.py и tg_send.sh в проекте стенда: живые двери стенд не зовёт."""
    mq.Stand.write(s.proj, "scripts/alert-task.py", mq.STUB_ALERT)
    mq.Stand.write(s.proj, "scripts/tg_send.sh", mq.STUB_TG)


def alert_calls(s: mq.Stand) -> list:
    path = s.logs / "alert-calls.jsonl"
    return [mq.json.loads(x) for x in path.read_text(encoding="utf-8").splitlines()] \
        if path.exists() else []


def raised(s: mq.Stand, key: str) -> int:
    return sum(1 for call in alert_calls(s) if f"--key={key}" in call)


def resolved(s: mq.Stand, key: str) -> int:
    return sum(1 for call in alert_calls(s) if f"--resolve={key}" in call)


def duty(s: mq.Stand, **extra: str) -> int:
    return s.queue("--дослужить", **extra)[0]


def events_named(s: mq.Stand, event: str) -> list:
    return [r for r in s.rows() if r.get("event") == event]


def held_stand(tmp: Path, name: str, **conf: str) -> tuple:
    """master красен на проба-узла, ветка правит node_lib.py, не ломая ничего сверх master
    (красна только чужим красным). Двери alert/tg — заглушки до первой подачи."""
    s = mq.Stand(tmp / name)
    stub_doors(s)
    if conf:
        mq.set_conf(s, **conf)
    mq.master_change(s, "scripts/node_lib.py", mq.RED_NODE, "master красный")
    branch, wt = s.tree("held")
    s.change(wt, "scripts/node_lib.py", "# правка ветки\n" + mq.RED_NODE)
    code, data, _ = s.queue(branch, "--json")
    return s, branch, wt, data, code


def case_foreign_red_held_not_refused(tmp: Path) -> None:
    """п6-а: ветка без своей поломки на красном master — итог «держится» (11), не «ворота» (3)."""
    # Поломка: settle_guilty отдаёт код blame() (3) и держимой — помощник читает «ворота»
    # и чинит чужое (сегодня так); итог 11, но заявка не легла в держатся/ — ветку никто
    # не доведёт; «держится» без красны_на_master — не видно, чьё красное.
    print("п6-а) чужое красное — итог «держится», не «ворота»")
    s, branch, wt, data, code = held_stand(tmp, "п6а")
    mq.check("п6-а: код 11, итог «держится»", (HELD_CODE, HELD_RESULT), (code, data.get("итог")))
    mq.check("п6-а: красны_на_master [проба-узла], держится", (["проба-узла"], True),
             (data.get("красны_на_master"), data.get("держится")))
    mq.check("п6-а: заявка в держатся/, ветка не влита, дерево на месте",
             ([branch], False, True), (mq.held_names(s), mq.in_master(s, s.sha(branch)), wt.exists()))
    mq.check("п6-а: строки mq.ворота у ветки нет, есть mq.держится",
             (0, 1), (len(mq.rows_of(s, branch, "mq.ворота")), len(mq.rows_of(s, branch, "mq.держится"))))


def case_held_resubmit_and_take_stay_held(tmp: Path) -> None:
    """п6-б: красны только пробы, красные и на master, — ветка держится и не сливается ни при
    подаче помощником, ни при заборе слиятелем; оба пути дают «держится» (11), не «ворота»."""
    # Поломка: submit бросает QueueStop(3) для держимой — подача помощника читает «ворота»;
    # hold_still_red зовёт finish(…, 3) — итог в итоги/ «ворота»; любой путь сливает держимую
    # при красном master (условие безопасности П6 нарушено).
    print("п6-б) держимая при красном master — «держится» на подаче и на заборе, не слита")
    s, branch, _, _, _ = held_stand(tmp, "п6б")
    code, data, _ = s.queue(branch, "--json")
    mq.check("п6-б: повторная подача помощником — код 11, итог «держится»",
             (HELD_CODE, HELD_RESULT, True), (code, data.get("итог"), data.get("держится")))
    mq.check("п6-б: после подачи — держится, не влита", ([branch], False),
             (mq.held_names(s), mq.in_master(s, s.sha(branch))))
    # Заявка вернулась в заявки/ при красном master (как после requeue): слиятель берёт её
    # в пачку триггера и кладёт назад без ворот.
    name = mq.mq_names(s, mq.HELD)[0]
    os.rename(mq.mq_dir(s, mq.HELD) / name, mq.mq_dir(s, "заявки") / name)
    (mq.mq_dir(s, "итоги") / name).unlink(missing_ok=True)
    mq.check("п6-б: триггер слит", 0, mq.trigger(s, "p6b-trigger"))
    report = mq.read_json(mq.mq_dir(s, "итоги") / name).get("отчёт") or {} \
        if (mq.mq_dir(s, "итоги") / name).exists() else {}
    mq.check("п6-б: забор слиятелем — итог 11 «держится», без ворот",
             (HELD_CODE, HELD_RESULT, True), (report.get("код"), report.get("итог"), report.get("без_ворот")))
    mq.check("п6-б: после забора — держится, не влита", ([branch], False),
             (mq.held_names(s), mq.in_master(s, s.sha(branch))))


def case_green_master_rejudged_merged(tmp: Path) -> None:
    """п6-в: master позеленел — держимая проходит повторный суд и сливается; карточка красного
    master гасится дежурным."""
    # Поломка: держимая сливается без повторного суда (ворота не гнались после починки) или
    # не возвращается вовсе; после зелёного master тревога merge-queue:master-red не гасится.
    print("п6-в) master позеленел — повторный суд, слияние, карточка гасится")
    s, branch, _, data, code = held_stand(tmp, "п6в")
    mq.check("п6-в: сначала держится (11)", (HELD_CODE, [branch]), (code, mq.held_names(s)))
    runs_before = len([x for x in s.gates_sh_log() if x.startswith("только=")])
    mq.master_change(s, "scripts/probe_node.py", mq.FIXED_PROBE, "master: проба-узла починена")
    mq.check("п6-в: триггер слит", 0, mq.trigger(s, "p6v-trigger"))
    runs_after = [x for x in s.gates_sh_log() if x.startswith("только=")][runs_before:]
    mq.check("п6-в: держимая влита, одна строка mq.слито, держатся/ пуст", (True, 1, []),
             (s.read("scripts/node_lib.py").startswith("# правка ветки"),
              len(mq.rows_of(s, branch, "mq.слито")), mq.held_names(s)))
    mq.check("п6-в: повторный суд — выбор с проба-узла гнан после починки", True,
             any("проба-узла" in x for x in runs_after))
    mq.check("п6-в: дежурный — код 0", 0, duty(s))
    mq.check("п6-в: тревога красного master погашена дежурным", True, resolved(s, CARD_KEY) >= 1)


def case_own_red_refused(tmp: Path) -> None:
    """п6-г: своя красная (зелёная на master) — отказ 3 «ворота», как сейчас, не держится;
    смесь своей и чужой — тоже отказ."""
    # Поломка: «держится» при непустом пересечении вместо «все красные красны на master» —
    # ветка со своей поломкой лежит в держатся/ и сливается после зелёного master (допуск
    # известного красного расширен); итог «держится» для своей красной.
    print("п6-г) своя красная — отказ «ворота», не держится")
    s = mq.Stand(tmp / "п6г")
    stub_doors(s)
    branch, wt = s.tree("own")
    s.change(wt, "scripts/node_lib.py", "# своя поломка\n" + mq.RED_NODE)
    code, data, _ = s.queue(branch, "--json")
    mq.check("п6-г: своя — код 3 «ворота», красны_на_master [], не держится",
             (3, "ворота", [], None, []),
             (code, data.get("итог"), data.get("красны_на_master") or [], data.get("держится"),
              mq.held_names(s)))

    s = mq.Stand(tmp / "п6г-смесь")
    stub_doors(s)
    mq.master_change(s, "scripts/node_lib.py", mq.RED_NODE, "master красный")
    branch, wt = s.tree("mixed")
    s.change(wt, "scripts/node_lib.py", "# правка\n" + mq.RED_NODE)
    s.change(wt, "scripts/probe_other.py", "import sys\nsys.exit(1)\n")
    code, data, _ = s.queue(branch, "--json")
    mq.check("п6-г: смесь — код 3 «ворота», не держится, не влита",
             (3, "ворота", None, [], False),
             (code, data.get("итог"), data.get("держится"), mq.held_names(s),
              mq.in_master(s, s.sha(branch))))


def case_red_master_card_once(tmp: Path) -> None:
    """п6-д: красный master — одна карточка merge-queue:master-red на эпизод: две держимые ветки
    и три обхода дежурного дают один зов alert-task.py с этим ключом. При пороге по умолчанию
    (2 ч) тревоги «долго» нет."""
    # Поломка: метки тревоги нет — красный master без карточки (сегодня так); метка пишется на
    # каждое держание — карточка (или зов alert-task.py) на каждую ветку и обход; порог 2 ч
    # не читается — «долго» на свежем красном.
    print("п6-д) красный master — одна карточка на эпизод")
    s, branch, _, _, code = held_stand(tmp, "п6д")
    mq.check("п6-д: первая держится (11)", HELD_CODE, code)
    mq.check("п6-д: дежурный — код 0", 0, duty(s))
    other, wt = s.tree("held2")
    s.change(wt, "scripts/node_lib.py", "# вторая правка\n" + mq.RED_NODE)
    code2, _, _ = s.queue(other, "--json")
    mq.check("п6-д: вторая держится (11)", HELD_CODE, code2)
    duty(s)
    duty(s)
    mq.check("п6-д: зов alert-task.py с ключом merge-queue:master-red — один", 1, raised(s, CARD_KEY))
    card = next((c for c in alert_calls(s) if f"--key={CARD_KEY}" in c), [])
    mq.check("п6-д: карточка называет красную проверку", True, "проба-узла" in " ".join(card))
    mq.check("п6-д: порог 2 ч не прошёл — тревоги «долго» и строки события нет",
             (0, 0), (raised(s, LONG_KEY), len(events_named(s, LONG_EVENT))))


def case_red_master_long_alarm_once(tmp: Path) -> None:
    """п6-е: master красен дольше MERGE_QUEUE_MASTER_RED_ALARM_H — одна строка
    mq.master-красен-долго и одна тревога merge-queue:master-red-long за эпизод, не на
    каждом обходе дежурного."""
    # Поломка: срока красного master не считают — тревоги нет; тревога на каждом обходе (раз в
    # 5 мин) — строк и зовов по числу обходов; ключ порога не читается из harness.conf.
    print("п6-е) master красен дольше порога — одна тревога за эпизод")
    s, _, _, _, code = held_stand(tmp, "п6е", MERGE_QUEUE_MASTER_RED_ALARM_H=SHORT_ALARM_H)
    mq.check("п6-е: держится (11)", HELD_CODE, code)
    time.sleep(2)
    codes = [duty(s) for _ in range(3)]
    mq.check("п6-е: три обхода дежурного — коды 0", [0, 0, 0], codes)
    rows = events_named(s, LONG_EVENT)
    mq.check("п6-е: одна строка mq.master-красен-долго", 1, len(rows))
    mq.check("п6-е: строка несёт красную проверку", True,
             "проба-узла" in mq.json.dumps(rows[:1], ensure_ascii=False))
    mq.check("п6-е: одна тревога merge-queue:master-red-long", 1, raised(s, LONG_KEY))


CASES = [case_foreign_red_held_not_refused, case_held_resubmit_and_take_stay_held,
         case_green_master_rejudged_merged, case_own_red_refused,
         case_red_master_card_once, case_red_master_long_alarm_once]


def main() -> int:
    only = os.environ.get("MQ_TEST_ONLY", "")
    cases = [c for c in CASES if only in c.__name__]
    if not cases:
        print(f"MQ_TEST_ONLY={only!r}: ни одного случая — провал")
        return 1
    with tempfile.TemporaryDirectory() as raw:
        for case in cases:
            try:
                case(Path(raw))
            except Exception as exc:  # noqa: BLE001 — падение случая = провал, не падение пробы
                mq.checked += 1
                mq.failed += 1
                print(f"  ПЛОХО {case.__name__}: исключение {type(exc).__name__}: {exc}")
    print(f"SELFTEST: {'зелёный' if not mq.failed else 'КРАСНЫЙ'} ({mq.checked} проверок, "
          f"{len(cases)} случаев, неудач {mq.failed})")
    return 1 if mq.failed else 0


if __name__ == "__main__":
    sys.exit(main())
