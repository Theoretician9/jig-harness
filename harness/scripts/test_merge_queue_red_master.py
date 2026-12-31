#!/usr/bin/env python3
"""Пробы П6 разбора выкатов 12.12.2026 и пути «подача → выпуск за час» (18.12): красный master —
тревога, а не стоп для ветки, которая его красноту не умножает.

Откуда взята. Журнал merge-queue.jsonl на 12.12: из отказов «ворота» 114 — ветки без своей
поломки (все красные красны и на master). П6 клала их в «держится» до 24 ч; 18.12 владелец:
так держится и ветка-починка, лечащая одну из двух красных master, — слияние стоит, пока
master не починят руками. Красные master такая ветка не умножает.

Контракт:
  * ветка «не хуже master» (все красные выбора красны и на master) сливается (код 0) — и
    ветка-починка, лечащая одну из двух красных master;
  * ветка со своей красной (зелёной на master) — отказ 3 «ворота»; смесь своей и чужой — тоже;
  * красный master — одна карточка на эпизод: метка тревоги merge-queue:master-red, дежурный
    отдаёт её alert-task.py один раз, сколько бы веток ни слилось и обходов ни прошло;
    master позеленел — дежурный гасит её (--resolve=merge-queue:master-red);
  * та же красная сразу даёт смене одну весть в панель (проверка и ветки пачки), мимо потолка карточек;
    неотданную досылает дежурный, повтор — после нового узнавания;
    в ротацию и лимит не толкает, вершина в пути и второй процесс весть не теряют и не двоят;
  * ветка с файлом пакета судится всем списком «сходимость» и в хакатоне: её красная — отказ 3,
    красная и на master — слияние и карточка; карточку даёт и отказ, где красны обе;
  * master красен дольше MERGE_QUEUE_MASTER_RED_ALARM_H (по умолчанию 2 ч) — одна строка
    mq.master-красен-долго в журнале очереди и одна тревога merge-queue:master-red-long за
    эпизод, а не на каждом обходе дежурного (раз в 5 мин).

Стенд — Stand из scripts/test_merge_queue.py (свой проект, пакет, LOG_DIR, заглушки ворот и
alert-task.py); боевые журналы не трогаются. Дверь мутаций: HARNESS_MERGE_QUEUE — путь
механизма (мутировать КОПИЮ).

Прогон: python3 scripts/test_merge_queue_red_master.py
"""
from __future__ import annotations

import fcntl
import os
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_merge_queue as mq  # noqa: E402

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


def red_stand(tmp: Path, name: str, **conf: str) -> tuple:
    """master красен на проба-узла, ветка правит node_lib.py, не ломая ничего сверх master
    (красна только чужим красным). Двери alert/tg — заглушки до первой подачи."""
    s = mq.Stand(tmp / name)
    stub_doors(s)
    if conf:
        mq.set_conf(s, **conf)
    mq.master_change(s, "scripts/node_lib.py", mq.RED_NODE, "master красный")
    branch, wt = s.tree("foreign")
    s.change(wt, "scripts/node_lib.py", "# правка ветки\n" + mq.RED_NODE)
    code, data, _ = s.queue(branch, "--json")
    return s, branch, wt, data, code


def case_fix_one_of_two_reds_merged(tmp: Path) -> None:
    """п6-а: master красен двумя пробами, ветка чинит одну и трогает входы другой (та красна и на
    master) — ветка сливается: красных master она не умножает. Держать её значило бы держать
    починку, пока master не починят руками."""
    # Поломка: ветка «не хуже master» ложится в держатся/ с кодом 11 (П6, до 18.12) — починка
    # проба-вторая не доходит до master; эпизод красного master не открыт — карточки нет.
    print("п6-а) ветка-починка одной из двух красных master — слита, тревога открыта")
    s = mq.Stand(tmp / "п6а")
    stub_doors(s)
    mq.master_change(s, "scripts/node_lib.py", mq.RED_NODE, "master красный: проба-узла")
    mq.master_change(s, "scripts/probe_other.py", "import sys\nsys.exit(1)\n", "master красный: проба-вторая")
    branch, wt = s.tree("fix")
    s.change(wt, "scripts/probe_other.py", "print('вторая')\n", "починка проба-вторая")
    s.change(wt, "scripts/node_lib.py", "# правка ветки\n" + mq.RED_NODE)
    code, data, _ = s.queue(branch, "--json")
    mq.check("п6-а: код 0, красны_на_master [проба-узла]", (0, ["проба-узла"]),
             (code, data.get("красны_на_master")))
    mq.check("п6-а: починка в master, держатся/ пуст",
             (True, []), (s.read("scripts/probe_other.py") == "print('вторая')\n", mq.held_names(s)))
    mq.check("п6-а: строк mq.держится нет, одна mq.слито",
             (0, 1), (len(mq.rows_of(s, branch, "mq.держится")), len(mq.rows_of(s, branch, "mq.слито"))))
    mq.check("п6-а: дежурный — код 0", 0, duty(s))
    mq.check("п6-а: карточка красного master отдана один раз", 1, raised(s, CARD_KEY))


def case_green_master_card_resolved(tmp: Path) -> None:
    """п6-в: master позеленел — карточка красного master гасится дежурным."""
    # Поломка: эпизод не закрывается — тревога merge-queue:master-red висит над зелёным master.
    print("п6-в) master позеленел — карточка гасится")
    s, branch, _, _, code = red_stand(tmp, "п6в")
    mq.check("п6-в: ветка слита (0)", (0, True), (code, s.read("scripts/node_lib.py").startswith("# правка ветки")))
    mq.check("п6-в: дежурный при красном master — код 0", 0, duty(s))
    mq.master_change(s, "scripts/probe_node.py", mq.FIXED_PROBE, "master: проба-узла починена")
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
    # Поломка: эпизод открывает только слитая ветка — красный master виден лишь по отказам.
    duty(s)
    mq.check("п6-г: смесь — карточка красного master отдана", 1, raised(s, CARD_KEY))


# Судья отправителей в малом: дверь канала в любом scripts/*.sh, не названном в списке.
SENDERS_JUDGE = ("import sys\nfrom pathlib import Path\n"
                 "known = Path('senders.txt').read_text().split()\n"
                 "sys.exit(any('tg_send.sh' in p.read_text() and p.name not in known "
                 "for p in Path('scripts').glob('new-*.sh')))\n")
CONVERGE_LIST = "harness/config/copy-subject-checks.yaml"
SENDER = "#!/usr/bin/env bash\n# канал глушит tg_send.sh\n"


def case_converge_new_sender(tmp: Path) -> None:
    """п6-ж: больной случай 23.12 — ветка с новым незаявленным отправителем в хакатоне: правка судью
    не задевает, судит её список «сходимость». Красен судья и на master — ветка слита, есть карточка."""
    # Поломка: выбор берёт только прямые пробы — ветка сливается, красную находит поезд.
    print("п6-ж) новый незаявленный отправитель — отказ очереди, а не поезда")
    for label, on_master in (("новая", False), ("и на master", True)):
        s = mq.Stand(tmp / f"п6ж-{on_master}")
        stub_doors(s)
        mq.set_conf(s, HARNESS_MODE="хакатон", HACKATHON_SCOPE="copy")
        mq.master_change(s, "scripts/probe_other.py", SENDERS_JUDGE, "судья отправителей")
        s.change(s.proj, "senders.txt", "")
        s.change(s.proj, CONVERGE_LIST, 'сходимость:\n  - имя: "проба-вторая"\n')
        if on_master:
            mq.master_change(s, "scripts/new-old.sh", SENDER, "master красный: отправитель")
        branch, wt = s.tree(f"sender{int(on_master)}")
        s.change(wt, "scripts/new-run.sh", "#!/usr/bin/env bash\n" if on_master else SENDER)
        code, data, _ = s.queue(branch, "--json")
        duty(s)
        mq.check(f"п6-ж: {label} — выбор взял судью", ["проба-вторая"], data.get("выбор"))
        mq.check(f"п6-ж: {label} — код и карточка", (0, 1) if on_master else (3, 0),
                 (code, raised(s, CARD_KEY)))


def case_red_master_card_once(tmp: Path) -> None:
    """п6-д: красный master — одна карточка merge-queue:master-red на эпизод: две слитые ветки
    и три обхода дежурного дают один зов alert-task.py с этим ключом. При пороге по умолчанию
    (2 ч) тревоги «долго» нет."""
    # Поломка: метки тревоги нет — красный master без карточки (сегодня так); метка пишется на
    # каждое слияние — карточка (или зов alert-task.py) на каждую ветку и обход; порог 2 ч
    # не читается — «долго» на свежем красном.
    print("п6-д) красный master — одна карточка на эпизод")
    s, branch, _, _, code = red_stand(tmp, "п6д")
    mq.check("п6-д: первая слита (0)", 0, code)
    mq.check("п6-д: дежурный — код 0", 0, duty(s))
    other, wt = s.tree("foreign2")
    s.change(wt, "scripts/probe_node.py", "# вторая правка\n" + s.read("scripts/probe_node.py"))
    code2, _, _ = s.queue(other, "--json")
    mq.check("п6-д: вторая слита (0)", 0, code2)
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
    s, _, _, _, code = red_stand(tmp, "п6е", MERGE_QUEUE_MASTER_RED_ALARM_H=SHORT_ALARM_H)
    mq.check("п6-е: слита (0)", 0, code)
    time.sleep(2)
    codes = [duty(s) for _ in range(3)]
    mq.check("п6-е: три обхода дежурного — коды 0", [0, 0, 0], codes)
    rows = events_named(s, LONG_EVENT)
    mq.check("п6-е: одна строка mq.master-красен-долго", 1, len(rows))
    mq.check("п6-е: строка несёт красную проверку", True,
             "проба-узла" in mq.json.dumps(rows[:1], ensure_ascii=False))
    mq.check("п6-е: одна тревога merge-queue:master-red-long", 1, raised(s, LONG_KEY))


PANE_STUB = """pane_gate_owner() {{ [ ! -e '{busy}.gate' ] || echo ротация; }}
pane_kick_service() {{
    printf '%s\\0' "$1" >> '{log}'
    [ ! -e '{busy}' ] || {{ PANE_REFUSAL='пауза'; return 1; }}
}}
"""


def case_shift_told_at_once(tmp: Path) -> None:
    """п6-з: прощённая красная сразу даёт смене одну весть с проверкой и веткой — в панель, мимо потолка
    карточек; неотданную досылает дежурный; повтор — только после нового узнавания."""
    # Поломка: о красном master смена узнаёт от поезда через час: карточка отклонена потолком, вести нет.
    print("п6-з) прощённая красная — весть смене сразу")
    s = mq.Stand(tmp / "п6з")
    stub_doors(s)
    log, busy = s.logs / "pane-calls.log", s.logs / "pane-busy"
    mq.Stand.write(s.proj, "scripts/lib/config.sh", "konf_zagruzit() { TMUX_SESSION=стенд; }\n")
    mq.Stand.write(s.proj, "scripts/lib/pane.sh", PANE_STUB.format(log=log, busy=busy))
    busy.touch()

    def told() -> list:
        return [x for x in log.read_text(encoding="utf-8").split("\0") if x] if log.exists() else []

    mq.master_change(s, "scripts/node_lib.py", mq.RED_NODE, "master красный")
    branch, wt = s.tree("foreign")
    s.change(wt, "scripts/node_lib.py", "# правка ветки\n" + mq.RED_NODE)
    code, _, _ = s.queue(branch, "--json")
    first = told()
    mq.check("п6-з: слита, весть ушла до дежурного и одна", (0, 1), (code, len(first)))
    mq.check("п6-з: названы проверка и ветка", (True, True),
             ("проба-узла" in "".join(first), branch in "".join(first)))
    busy.unlink()
    duty(s)
    mq.check("п6-з: панель была занята — дежурный дослал", 2, len(told()))
    other, wt = s.tree("foreign2")
    s.change(wt, "scripts/probe_node.py", "# вторая правка\n" + s.read("scripts/probe_node.py"))
    s.queue(other, "--json")
    duty(s)
    mq.check("п6-з: вторая прощённая тем же красным и обход — без повтора", 2, len(told()))
    mq.master_change(s, "scripts/node_lib.py", "def verdict():\n    return 0\n", "master починен")
    duty(s)
    mq.master_change(s, "scripts/node_lib.py", mq.RED_NODE + "# снова\n", "master снова красный")
    third, wt = s.tree("foreign3")
    s.change(wt, "scripts/node_lib.py", "# третья\n" + mq.RED_NODE)
    s.queue(third, "--json")
    mq.check("п6-з: починен и снова красен — новая весть", 3, len(told()))
    mq.check("п6-з: владельцу ничего", False, (s.logs / "tg-calls.log").exists())


def case_shift_news_kept(tmp: Path) -> None:
    """п6-и: весть не уходит в сессию, что сменяется, не забывается, пока влитая вершина в пути, и не двоится
    двумя процессами очереди."""
    # Поломка: текст набран в уходящую сессию и отмечен отданным; дежурный забыл неотданную весть.
    print("п6-и) весть при ротации, при вершине в пути и под чужим замком")
    s = mq.Stand(tmp / "п6и")
    stub_doors(s)
    log, busy = s.logs / "pane-calls.log", s.logs / "pane-busy"
    gate = s.logs / "pane-busy.gate"
    mq.Stand.write(s.proj, "scripts/lib/config.sh", "konf_zagruzit() { TMUX_SESSION=стенд; }\n")
    mq.Stand.write(s.proj, "scripts/lib/pane.sh", PANE_STUB.format(log=log, busy=busy))
    gate.touch()
    mq.master_change(s, "scripts/node_lib.py", mq.RED_NODE, "master красный")
    branch, wt = s.tree("foreign")
    s.change(wt, "scripts/node_lib.py", "# правка ветки\n" + mq.RED_NODE)
    s.queue(branch, "--json")
    news = mq.mq_dir(s) / "прощённые.json"
    mq.check("п6-и: ротация — клавиш нет, весть ждёт", (False, [False]),
             (log.exists(), [row["отдана"] for row in mq.read_json(news).values()]))
    _, wt = s.tree("in-flight")
    tip = s.change(wt, "scripts/node_lib.py", "# вершина в пути\n" + mq.RED_NODE)
    memory = s.logs / "mq-master-red.json"
    memory.write_text(mq.json.dumps({name: {**row, "sha": tip} for name, row in mq.read_json(memory).items()}),
                      encoding="utf-8")
    duty(s)
    mq.check("п6-и: красная на ещё не влитой вершине — весть не забыта", 1, len(mq.read_json(news)))
    gate.unlink()
    with open(mq.mq_dir(s) / "прощённые.lock", "w", encoding="utf-8") as held:
        fcntl.flock(held, fcntl.LOCK_EX)
        proc = mq.spawn(s, "--дослужить")
        time.sleep(4)
        mq.check("п6-и: весть отдаёт другой процесс — второй ждёт", False, log.exists())
    mq.collect(proc)
    mq.check("п6-и: ротация кончилась — одна весть", 1, log.read_text(encoding="utf-8").count("\0"))


CASES = [case_shift_told_at_once, case_shift_news_kept, case_fix_one_of_two_reds_merged, case_green_master_card_resolved, case_own_red_refused,
         case_converge_new_sender, case_red_master_card_once, case_red_master_long_alarm_once]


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
