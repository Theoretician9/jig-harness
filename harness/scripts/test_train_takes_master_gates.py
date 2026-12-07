#!/usr/bin/env python3
"""Пробы «поезд берёт зелёный итог постоянного прогона» — до кода (Ф3.4, спека §5.3).

Поезд судит срез сам: ядро, выбор по диапазону «прошлый выпуск..срез» (десятки минут), живое.
Демон постоянного прогона (Ф3.3, harness/demons/master-gates.sh) судит тот же срез тем же судьёй
(scripts/judge-slice.sh) заранее и пишет итог строкой $LOG_DIR/постоянный-прогон.jsonl. Договор,
который судят пробы (`publish.sh --поезд` и `--проверка --поезд`):

* годная строка — ПОСЛЕДНЯЯ из тех, где код 0, красных 0, покрыто true, тот же
  `прошлый_sha_проекта`, тот же `судья`, `ts` не старше `согласие.срок_среза_ч` release-train.yaml,
  `sha_проекта` — предок master проекта не дальше `окно_срезов` коммитов, `sha_пакета` — в истории
  пакета (и равен доводу `--поезд <sha пакета>`, если довод назван), и каждое имя `в_карантине`
  прикрыто годной записью карантина живого проекта СЕЙЧАС;
* `судья` = sha256 байтов judge-slice.sh, за ними publish.sh — тех, что лежат рядом с publish.sh
  хода (SCRIPTS_REAL): иная версия судьи — иная строка;
* годная строка есть — срез = её пара sha; выбор среза не идёт (select-checks.py --поезд не
  зовётся), замок 1 печатает «замок 1 · взят итог постоянного прогона <sha8> от <ts>, ворота не
  гоняю», запись хода «ворота зелёные» несёт её пару и `секунды.выбор` = 0; живая выборка идёт
  всё равно (её итог — о машине сейчас);
* годной строки нет (файла нет, строка красная, не покрыта, о другом выпуске, судье, пакете,
  старая, далёкая, карантин снят) — поезд как сейчас: срез = HEAD master, свой выбор;
* ключ TRAIN_TAKE_MASTER_GATES — только из паспорта (harness.conf), умолчание 0: окружение не
  включает приём строки, пропускающий ворота.

Стенд — двор test_publish_check_list.py (Yard: пакет, удалённый, проект с картой, журнал поезда,
КОПИЯ publish.sh); выбор и ворота проекта — его заглушки, вызовы — в «живое-звали».
Дверь мутации — PUBLISH_UNDER_TEST (копия publish.sh).

Прогон (только фоном, через пул): bash scripts/heavy-slot.sh -- python3 scripts/test_train_takes_master_gates.py [префикс случая…]
Итог: «ПОЕЗД БЕРЁТ ИТОГ: случаев N, неудач M», код 0/1.
"""
import hashlib
import json
import subprocess
import sys
import tempfile
from datetime import date, datetime, timedelta
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from test_publish_check_list import CARD_DONE, CARD_QUAR, Yard, git, write  # noqa: E402

ROWS = "постоянный-прогон.jsonl"
TAKEN = "взят итог постоянного прогона"
QUAR_GATE = "старая красная"


def now_iso(hours_ago: float = 0) -> str:
    return (datetime.now().astimezone() - timedelta(hours=hours_ago)).isoformat(timespec="seconds")


class Stand:
    """Двор с зелёным ядром, согласием поезда и ключом; строка демона — о срезе S/P, master и пакет
    ушли от него на коммит, чтобы «срез = строка» отличался от «срез = HEAD»."""

    def __init__(self, root: Path, key: str = "1", quarantine: bool = False):
        y = self.y = Yard(root)
        write(y.project / "harness/config/release-train.yaml",
              "ядро_потолок_мин: 1\nвыбор: { потолок_мин: 1 }\nядро:\n  - { имя: пусто, команда: 'true' }\n"
              "согласие: { срок_среза_ч: 24 }\nокно_срезов: 20\n")
        if quarantine:
            today = date.today()
            write(y.project / "harness/config/gates-quarantine.yaml",
                  f'карантин:\n  - гейт: "{QUAR_GATE}"\n    карточка: {CARD_QUAR}\n'
                  f'    заведено: "{(today - timedelta(days=1)).isoformat()}"\n'
                  f'    срок: "{(today + timedelta(days=3)).isoformat()}"\n    причина: "проба"\n')
        git(y.project, "add", "-A")
        git(y.project, "commit", "-qm", f"ядро\n\nDev-Map: {CARD_DONE}")
        y.train_consent()
        if key is not None:
            with (y.stand / "harness.conf").open("a", encoding="utf-8") as conf:
                conf.write(f'TRAIN_TAKE_MASTER_GATES="{key}"\n')
        self.slice_project = git(y.project, "rev-parse", "HEAD")
        self.slice_package = git(y.package, "rev-parse", "HEAD")
        self.judge = hashlib.sha256((y.stand / "scripts/judge-slice.sh").read_bytes()
                                    + (y.stand / "scripts/publish.sh").read_bytes()).hexdigest()
        git(y.project, "commit", "-q", "--allow-empty", "-m", "после строки")
        y.package_commit("harness/STATE.md", "состояние после строки\n", "пакет после строки")
        self.head = git(y.project, "rev-parse", "HEAD")
        self.ts = ""

    def row(self, **over) -> dict:
        row = {"ts": now_iso(1), "sha_проекта": self.slice_project, "sha_пакета": self.slice_package,
               "прошлый_выпуск": "v0.1.0", "прошлый_sha_проекта": self.y.prev_release,
               "судимый_с": self.y.prev_release, "судья": self.judge, "выбрано": 1, "красных": 0,
               "красные": [], "зелёные": ["правленая"], "в_карантине": [], "живое_на_машине": 0,
               "покрыто": True, "код": 0, "секунды": {"ядро": 9, "выбор": 310, "цпу": 640}}
        row.update(over)
        return row

    def put(self, *rows) -> None:
        with (self.y.log / ROWS).open("a", encoding="utf-8") as fh:
            for row in rows:
                fh.write((row if isinstance(row, str) else json.dumps(row, ensure_ascii=False)) + "\n")
                if isinstance(row, dict) and "ts" in row:
                    self.ts = row["ts"]

    def run(self, *args: str, extra_env: dict | None = None) -> tuple[int, str]:
        rc, out, _ = self.y.run("--проверка", "--поезд", *args, extra_env=extra_env)
        return rc, out

    def slice_selections(self) -> list:
        return [s for s in self.y.live_called().splitlines() if s.startswith("выбор ") and "--поезд" in s]

    def gates_row(self) -> dict:
        path = self.y.log / "release-train.jsonl"
        steps = [json.loads(s) for s in path.read_text(encoding="utf-8").splitlines()] if path.exists() else []
        green = [s["data"] for s in steps if s.get("event") == "train.step"
                 and s.get("data", {}).get("состояние") == "ворота зелёные"]
        return green[-1] if green else {}


def assert_taken(st: Stand, out: str, sha: str | None = None, ts: str | None = None) -> None:
    sha, ts = sha or st.slice_project, ts or st.ts
    line = f"замок 1 · {TAKEN} {sha[:8]} от {ts}, ворота не гоняю"
    assert line in out, f"нет строки «{line}»:\n{out}"
    assert not st.slice_selections(), f"строка годна, а выбор среза шёл:\n{st.y.live_called()}"
    assert "замок 1 · живое судится на машине" in out[out.find(TAKEN):], \
        f"при взятой строке живая выборка не шла после неё:\n{out}"
    row = st.gates_row()
    assert (row.get("срез_проекта"), row.get("срез_пакета")) == (sha, st.slice_package), \
        f"срез хода — не пара строки ({sha[:8]}, {st.slice_package[:8]}): {row}\n{out}"
    assert (row.get("секунды") or {}).get("выбор") == 0, f"секунды.выбор ≠ 0 при взятой строке: {row}"


def assert_own_run(st: Stand, out: str, why: str) -> None:
    assert TAKEN not in out, f"{why}: строка взята, а не годна:\n{out}"
    assert st.slice_selections(), f"{why}: свой выбор среза не шёл (как сейчас):\n{st.y.live_called()}\n{out}"
    assert f"срез: проект {st.head}" in out, f"{why}: срез не HEAD master (как сейчас):\n{out}"


def case_good_row(root):
    st = Stand(root)
    st.put(st.row())
    _, out = st.run()
    assert_taken(st, out)


def case_good_row_quarantine(root):
    # Имя в_карантине прикрыто годной записью и сейчас — строка годна.
    st = Stand(root, quarantine=True)
    st.put(st.row(в_карантине=[QUAR_GATE]))
    _, out = st.run()
    assert_taken(st, out)


def case_last_green_wins(root):
    # Последняя ГОДНАЯ: поздняя красная строка и отказ бюджета не заслоняют раннюю зелёную,
    # а ранняя зелёная, переписанная поздней зелёной, не берётся.
    st = Stand(root)
    older = st.row(ts=now_iso(3), sha_проекта=st.y.prev_release)
    st.put(older, st.row(ts=now_iso(2)))
    good_ts = st.ts
    st.put(st.row(ts=now_iso(1), sha_проекта=st.head, код=1, красных=1, красные=["правленая"], покрыто=False),
           {"ts": now_iso(0.5), "отказ": "бюджет"}, "не json")
    _, out = st.run()
    assert_taken(st, out, ts=good_ts)


def case_no_file(root):
    st = Stand(root)
    _, out = st.run()
    assert_own_run(st, out, "файла строк нет")


def case_red(root):
    st = Stand(root)
    st.put(st.row(код=1, красных=1, красные=["правленая"], покрыто=False))
    _, out = st.run()
    assert_own_run(st, out, "строка красная")


def case_not_covered(root):
    st = Stand(root)
    st.put(st.row(покрыто=False))
    _, out = st.run()
    assert_own_run(st, out, "покрыто false")


def case_not_reached(root):
    st = Stand(root)
    st.put(st.row(код=2, покрыто=False))
    _, out = st.run()
    assert_own_run(st, out, "судья не дошёл (код 2)")


def case_quarantine_gone(root):
    # Запись карантина снята после строки: «красная под карантином» сейчас не прикрыта.
    st = Stand(root, quarantine=True)
    st.put(st.row(в_карантине=[QUAR_GATE]))
    write(st.y.project / "harness/config/gates-quarantine.yaml", "карантин: []\n")
    git(st.y.project, "commit", "-qam", "карантин снят")
    st.head = git(st.y.project, "rev-parse", "HEAD")
    _, out = st.run()
    assert_own_run(st, out, "запись карантина снята после строки")


def case_package_unknown(root):
    st = Stand(root)
    st.put(st.row(sha_пакета="0" * 40))
    _, out = st.run()
    assert_own_run(st, out, "sha пакета строки нет в истории пакета")


def case_package_argument(root):
    # Довод --поезд <sha пакета> (после кнопки) — предмет согласия: строка о другом sha пакета не годна.
    st = Stand(root)
    st.put(st.row())
    arg = git(st.y.package, "rev-parse", "HEAD")
    _, out = st.run(arg)
    assert TAKEN not in out, f"довод пакета {arg[:8]}, а взята строка о {st.slice_package[:8]}:\n{out}"
    assert st.slice_selections(), f"довод пакета: свой выбор среза не шёл:\n{st.y.live_called()}\n{out}"


def case_other_judge(root):
    st = Stand(root)
    st.put(st.row(судья="f" * 64))
    _, out = st.run()
    assert_own_run(st, out, "строка другого судьи")


def case_other_release(root):
    st = Stand(root)
    st.put(st.row(прошлый_sha_проекта=st.slice_project, прошлый_выпуск="v0.0.9"))
    _, out = st.run()
    assert_own_run(st, out, "строка о другом прошлом выпуске")


def case_stale(root):
    st = Stand(root)
    st.put(st.row(ts=now_iso(25)))
    _, out = st.run()
    assert_own_run(st, out, "строка старше срок_среза_ч (24)")


def case_far(root):
    st = Stand(root)
    st.put(st.row())
    for n in range(20):
        git(st.y.project, "commit", "-q", "--allow-empty", "-m", f"слияние {n}")
    st.head = git(st.y.project, "rev-parse", "HEAD")
    _, out = st.run()
    assert_own_run(st, out, "строка дальше окно_срезов (20) от HEAD")


def case_not_ancestor(root):
    st = Stand(root)
    side = git(st.y.project, "commit-tree", "-p", st.y.prev_release, "-m", "чужая ветка",
               git(st.y.project, "rev-parse", "HEAD^{tree}"))
    st.put(st.row(sha_проекта=side))
    _, out = st.run()
    assert_own_run(st, out, "sha проекта строки не предок master")


def case_key_off(root):
    st = Stand(root, key="0")
    st.put(st.row())
    _, out = st.run()
    assert_own_run(st, out, "TRAIN_TAKE_MASTER_GATES=0")


def case_key_default_off(root):
    # Ключа в паспорте нет — умолчание 0 (откат: годной строки «нет» — как сейчас).
    st = Stand(root, key=None)
    st.put(st.row())
    _, out = st.run()
    assert_own_run(st, out, "ключа в паспорте нет")


def case_key_not_from_env(root):
    st = Stand(root, key="0")
    st.put(st.row())
    _, out = st.run(extra_env={"TRAIN_TAKE_MASTER_GATES": "1"})
    assert_own_run(st, out, "ключ 1 только в окружении")


CASES = [
    ("а) годная строка — срез её, выбора нет, «взят итог», секунды.выбор 0, живое идёт", case_good_row),
    ("б) годная строка с карантином, прикрытым и сейчас — взята", case_good_row_quarantine),
    ("в) последняя ГОДНАЯ: поздняя красная, отказ бюджета и битая строка не заслоняют", case_last_green_wins),
    ("г) строк нет — как сейчас", case_no_file),
    ("д) строка красная — свой прогон", case_red),
    ("е) покрыто false — свой прогон", case_not_covered),
    ("ж) код 2 (не дошёл) — свой прогон", case_not_reached),
    ("з) запись карантина снята после строки — свой прогон", case_quarantine_gone),
    ("и) sha пакета строки не в истории пакета — свой прогон", case_package_unknown),
    ("к) довод --поезд <sha пакета> не тот, что в строке — свой прогон", case_package_argument),
    ("л) другой судья — свой прогон", case_other_judge),
    ("м) другой прошлый выпуск — свой прогон", case_other_release),
    ("н) старше срок_среза_ч — свой прогон", case_stale),
    ("о) дальше окно_срезов — свой прогон", case_far),
    ("п) sha проекта не предок master — свой прогон", case_not_ancestor),
    ("р) ключ 0 — свой прогон", case_key_off),
    ("с) ключа нет — умолчание 0, свой прогон", case_key_default_off),
    ("т) ключ только в окружении — свой прогон", case_key_not_from_env),
]


def main() -> int:
    failed = 0
    only = sys.argv[1:]
    cases = [c for c in CASES if not only or any(c[0].startswith(o) for o in only)]
    for title, case in cases:
        with tempfile.TemporaryDirectory(prefix="train-takes-master-gates-") as tmp:
            try:
                case(Path(tmp))
                print(f"  ок    {title}", flush=True)
            except (AssertionError, subprocess.TimeoutExpired) as err:
                failed += 1
                print(f"  ПЛОХО {title}: {str(err)[-3000:]}", flush=True)
    print(f"ПОЕЗД БЕРЁТ ИТОГ: случаев {len(cases)}, неудач {failed}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
