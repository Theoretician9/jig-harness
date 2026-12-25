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
* строка берётся ТОЛЬКО о точной паре среза хода (срез проекта, срез пакета — полные sha;
  спека РАЗБОР-ВЫКАТОВ-2026-12-12.md §4 П1 «Условие безопасности», §5.2): срез хода — пара журнала
  поезда для довода пакета, иначе (HEAD master, довод или HEAD пакета). Строка о предке среза
  (проект или пакет не равен) срез не переносит — поезд судит свой срез полными воротами;
* годная строка есть — срез хода остаётся её парой; выбор среза не идёт (select-checks.py --поезд не
  зовётся), замок 1 печатает «замок 1 · взят итог постоянного прогона <sha8> от <ts>, ворота не
  гоняю», запись хода «ворота зелёные» несёт её пару и `секунды.выбор` = 0; живая выборка идёт
  всё равно (её итог — о машине сейчас);
* годной строки нет (файла нет, строка красная, не покрыта, о другом выпуске, судье, пакете,
  старая, далёкая, карантин снят, не та пара) — поезд как сейчас: свой срез, свой выбор;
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


def door_bytes(scripts: Path) -> bytes:
    return (scripts / "judge-slice.sh").read_bytes() + (scripts / "publish.sh").read_bytes()


def door_parts(scripts: Path) -> list:
    return sorted((scripts / "lib").glob("publish_*.sh"))


class Stand:
    """Двор с зелёным ядром, согласием поезда и ключом. Пара old_* — предок: master и пакет ушли от
    неё на коммит. Строка по умолчанию — о точной паре среза хода без довода (HEAD master, HEAD пакета)."""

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
        self.old_project = git(y.project, "rev-parse", "HEAD")
        self.old_package = git(y.package, "rev-parse", "HEAD")
        self.judge = hashlib.sha256(door_bytes(y.stand / "scripts")
                                    + b"".join(p.read_bytes() for p in door_parts(y.stand / "scripts"))).hexdigest()
        git(y.project, "commit", "-q", "--allow-empty", "-m", "после строки")
        y.package_commit("harness/STATE.md", "состояние после строки\n", "пакет после строки")
        self.head = self.slice_project = git(y.project, "rev-parse", "HEAD")
        self.slice_package = git(y.package, "rev-parse", "HEAD")
        self.ts = ""

    def pair_in_journal(self, project: str, package: str) -> None:
        """Пара среза в журнале поезда (её пишет release-train.py до зова): довод пакета даёт срез проекта."""
        row = {"v": 1, "ts": now_iso(), "src": "scripts/release-train.py", "event": "train.cut", "outcome": "ok",
               "data": {"срез_проекта": project, "срез_пакета": package, "без_метки": False}}
        with (self.y.log / "release-train.jsonl").open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")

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


def assert_taken(st: Stand, out: str, sha: str | None = None, ts: str | None = None,
                 package: str | None = None) -> None:
    sha, ts, package = sha or st.slice_project, ts or st.ts, package or st.slice_package
    line = f"замок 1 · {TAKEN} {sha[:8]} от {ts}, ворота не гоняю"
    assert line in out, f"нет строки «{line}»:\n{out}"
    assert not st.slice_selections(), f"строка годна, а выбор среза шёл:\n{st.y.live_called()}"
    assert "замок 1 · живое судится на машине" in out[out.find(TAKEN):], \
        f"при взятой строке живая выборка не шла после неё:\n{out}"
    row = st.gates_row()
    assert (row.get("срез_проекта"), row.get("срез_пакета")) == (sha, package), \
        f"срез хода — не пара строки ({sha[:8]}, {package[:8]}): {row}\n{out}"
    assert (row.get("секунды") or {}).get("выбор") == 0, f"секунды.выбор ≠ 0 при взятой строке: {row}"


def assert_own_run(st: Stand, out: str, why: str, cut: str | None = None) -> None:
    assert TAKEN not in out, f"{why}: строка взята, а не годна:\n{out}"
    assert st.slice_selections(), f"{why}: свой выбор среза не шёл (как сейчас):\n{st.y.live_called()}\n{out}"
    cut = cut or st.head
    assert f"срез: проект {cut}" in out, f"{why}: срез не свой {cut[:8]} — перенесён на строку:\n{out}"


def case_good_row(root):
    st = Stand(root)
    st.put(st.row())
    _, out = st.run()
    assert_taken(st, out)


def case_good_row_journal_pair(root):
    # Срез хода — пара журнала поезда (предок master): строка о точно ней взята, срез не HEAD.
    st = Stand(root)
    st.pair_in_journal(st.old_project, st.old_package)
    st.put(st.row(sha_проекта=st.old_project, sha_пакета=st.old_package))
    _, out = st.run(st.old_package)
    assert_taken(st, out, sha=st.old_project, package=st.old_package)


def case_ancestor_project(root):
    # Строка о предке master при том же пакете: срез проекта хода не равен — полные ворота, срез свой.
    st = Stand(root)
    st.put(st.row(sha_проекта=st.old_project))
    _, out = st.run()
    assert_own_run(st, out, "срез проекта строки — предок master, не срез хода")


def case_ancestor_package(root):
    # Строка о том же проекте, но о предке пакета: срез пакета хода не равен — полные ворота.
    st = Stand(root)
    st.put(st.row(sha_пакета=st.old_package))
    _, out = st.run()
    assert_own_run(st, out, "срез пакета строки — предок HEAD пакета, не срез хода")


def case_ancestor_pair(root):
    # Строка о паре-предке целиком (прежний перенос среза на строку): срез хода свой, полные ворота.
    st = Stand(root)
    st.put(st.row(sha_проекта=st.old_project, sha_пакета=st.old_package))
    _, out = st.run()
    assert_own_run(st, out, "пара строки — предок пары хода")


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
    write(st.y.project / "harness/config/gates-quarantine.yaml", "карантин: []\n")
    git(st.y.project, "commit", "-qam", "карантин снят")
    st.head = st.slice_project = git(st.y.project, "rev-parse", "HEAD")
    st.put(st.row(в_карантине=[QUAR_GATE]))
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
    arg = st.old_package
    _, out = st.run(arg)
    assert TAKEN not in out, f"довод пакета {arg[:8]}, а взята строка о {st.slice_package[:8]}:\n{out}"
    assert st.slice_selections(), f"довод пакета: свой выбор среза не шёл:\n{st.y.live_called()}\n{out}"


def case_other_judge(root):
    st = Stand(root)
    st.put(st.row(судья="f" * 64))
    _, out = st.run()
    assert_own_run(st, out, "строка другого судьи")


def case_door_part_unseen(root):
    # Отпечаток без частей двери: правка функции поезда в lib/publish_*.sh его не сдвинула бы,
    # и поезд взял бы итог, судимый прежней дверью.
    st = Stand(root)
    assert door_parts(st.y.stand / "scripts"), "частей двери на стенде нет — судить нечего"
    st.put(st.row(судья=hashlib.sha256(door_bytes(st.y.stand / "scripts")).hexdigest()))
    _, out = st.run()
    assert_own_run(st, out, "строка судьи, не видевшего частей двери")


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
    # Срез хода — пара журнала, строка о точно ней, но master ушёл дальше окна: свой прогон.
    st = Stand(root)
    st.pair_in_journal(st.old_project, st.old_package)
    st.put(st.row(sha_проекта=st.old_project, sha_пакета=st.old_package))
    for n in range(20):
        git(st.y.project, "commit", "-q", "--allow-empty", "-m", f"слияние {n}")
    st.head = git(st.y.project, "rev-parse", "HEAD")
    _, out = st.run(st.old_package)
    assert_own_run(st, out, "строка дальше окно_срезов (20) от HEAD", cut=st.old_project)


def case_not_ancestor(root):
    st = Stand(root)
    side = git(st.y.project, "commit-tree", "-p", st.y.prev_release, "-m", "чужая ветка",
               git(st.y.project, "rev-parse", "HEAD^{tree}"))
    st.pair_in_journal(side, st.old_package)
    st.put(st.row(sha_проекта=side, sha_пакета=st.old_package))
    _, out = st.run(st.old_package)
    assert_own_run(st, out, "sha проекта строки не предок master", cut=side)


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
    ("а) годная строка о точной паре среза — взята, выбора нет, «взят итог», секунды.выбор 0, живое идёт",
     case_good_row),
    ("а2) срез — пара журнала поезда, строка о точно ней — взята, срез не HEAD", case_good_row_journal_pair),
    ("у) строка о предке master (срез проекта не равен) — полные ворота", case_ancestor_project),
    ("ф) строка о предке пакета (срез пакета не равен) — полные ворота", case_ancestor_package),
    ("х) строка о паре-предке целиком — срез не переносится, полные ворота", case_ancestor_pair),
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
    ("л2) судья без частей двери (lib/publish_*.sh) — свой прогон", case_door_part_unseen),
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
