#!/usr/bin/env python3
"""Пробы «поезд берёт итог типовой копии (6г) из постоянного прогона» — до кода (Ф4, спека §5.4).

Замок 6г (~35 мин, на runner или здесь) судит пару «прошлый публичный выпуск → сборка из пакета».
Демон постоянного прогона (harness/demons/master-gates.sh) гонит его заранее, после зелёного
покрытого итога, и пишет в ТУ ЖЕ строку $LOG_DIR/постоянный-прогон.jsonl поле
`типовая_копия: {код, ключ, вывод}`. Договор, который судят пробы:

Поезд (`publish.sh --проверка --поезд`, замок 6г в чек-листе, в фоне на runner и в бою/сухом):
* перед судьёй 6г lock_typical_copy ищет строку постоянного прогона: `типовая_копия.код` = 0,
  `sha_пакета` — тот, из которого собрана сборка (метка .публичная-сборка «пакет: <sha>»),
  `прошлый_выпуск` — тег прошлого выпуска (train_journal.py previous, тот же, что у демона),
  `типовая_копия.ключ` = ключ этой пары, который печатает судья 6г
  (`<судья> --ключ --старое <прошлое> --новое <сборка>`, дверь TYPICAL_COPY_CHECK), `ts` не
  старше `согласие.срок_среза_ч`; ключ паспорта TRAIN_TAKE_MASTER_GATES=1 (тот же откат одним ключом);
* годная — судья 6г и клиент runner не зовутся, печатается
  «замок 6г · взят итог постоянного прогона <sha8 проекта строки> от <ts>»;
* нет годной (другой sha пакета, другой прошлый тег, код ≠ 0, поля нет, другой ключ, ключ 0) —
  6г идёт как сейчас; ключ, с которым сверялась строка, — ключ той же пары, которую затем судит
  судья 6г (--старое и --новое у зова --ключ и у полного зова одни).

Случай б) «другой sha пакета» — две строки, обе годны воротам: ранняя несёт годный итог 6г пакета
P0, поздняя (ещё без 6г: демон его не догнал) — о пакете P1. Поезд берёт срез поздней, сборка — из P1,
а итог 6г P0 к ней не относится. Одна строка «итог 6г о P0» тут не годится: если строку взяли
ворота, срез = её пара, сборка — из P0, и итог правомерно берётся (договор §5.3 + §5.4); случай
проверял бы не сверку пакета, а то, что поезд не берёт срез строки. Две строки — тот же предмет
(сверка sha пакета сборки с sha_пакета строки) в жизненном виде: демон пишет 6г через ~35 мин
после строки, и поезд между ними видит ровно это. Ключ заглушки постоянный — нарочно: красноту
даёт только сверка пакета, не ключ (у ключа свои случаи г3 и г6).

Демон (`master-gates.sh`, дверь MASTER_GATES_TYPICAL, умолчание `publish.sh --типовая-копия`):
* после строки с код 0, красных 0, покрыто true зовёт `bash <дверь> --типовая-копия <sha пакета>`
  через пул тяжёлых (HEAVY_SLOT_HELD=1); вывод несёт строку «замок 6г · ключ <ключ>», код — код судьи;
* дописывает в ТУ ЖЕ строку (строк не прибавляется) `типовая_копия: {код, ключ, вывод}`;
* красная или не покрытая строка — 6г не зовётся, поля нет;
* 6г зовётся, только пока выпуск его ещё не судил и машина не нужна поезду: master всё ещё S (прочитан
  снова после судьи — иначе 6г судит пакет к ушедшему master), последняя строка с `типовая_копия` того же
  `прошлый_выпуск` — о другом sha пакета (тот же пакет уже судился: вердикт 6г — о паре «прошлый выпуск →
  сборка пакета», от master он не зависит), метка выпуска не встала, пока шёл судья (release_mark_owner
  — снова перед 6г);
* процессорное время 6г входит в `секунды.цпу` той же строки — и при итоге 6г, и без итога: бюджет
  MASTER_GATES_CPU_H считает всю работу демона, а не только судью;
* код 6г вне 0/1 (10 — runner недоступен, 11 — потолок runner, обрыв) — итога нет, поля нет. Сторона
  publish.sh: `--типовая-копия` при потолке runner (remote-run.py код 11) выходит НЕ кодом 1, а своим
  (11): код 1 — «новая красная», и демон записал бы потолок красным вердиктом 6г.

Почему ключ, а не только «sha пакета + прошлый тег» (ответ разведки 12.12): сборка поезда несёт
VERSION, CHANGELOG.md и ЧТО-НОВОГО.md поезда, которых у демона нет, а вердикт 6г зависит ещё от
версий копий сети (старое дерево — самая старая версия у копий), карантина хозяина, байтов судьи
и образа игрушки (check-typical-copy.py:verdict_key). Ключ считает сам судья — второй копии нет.

Стенды: поезд — двор test_train_takes_master_gates.Stand (копия publish.sh, дверь
PUBLISH_UNDER_TEST), его судья 6г подменён заглушкой с --ключ; демон — стенд
test_master_gates.Stand (дверь MASTER_GATES_UNDER_TEST).

Какая поломка оставит пробу зелёной (мутации — probe-mutations.yaml, записи этой пробы):
* ключ, посчитанный не той командой судьи, что судит (другой файл судьи, другие --карантин/--копии
  у --ключ, чем у полного зова), — заглушка печатает ключ из файла, сверяются только --старое и
  --новое; ловит это проба формулы ключа (test_typical_copy.py --ключ) лишь для деревьев;
* сверка пакета по слишком короткому префиксу sha — пробные sha различаются с первых знаков;
* демон гонит 6г на sha пакета, отличном от строки, в обход заглушки publish.sh — заглушка не
  собирает сборку; это судит test_master_gates.py (вид пакета на sha);
* отказ поезда при сбое typical_taken (вместо «гнать 6г как сейчас») — у пробы нет случая сбоя
  ключа: заглушка --ключ всегда отвечает;
* сверка master (д7) «S — предок master» вместо равенства — стенд уводит master потомком S, такая сверка
  пропустит 6г зря, но проба это поймает; не поймает сверку, прочитанную ДО судьи (под замком очереди) и
  сравнённую сама с собой — её держит мутация «сверка до судьи»;
* сверка пакета (д8) по любой строке с типовая_копия, а не по последней того же выпуска, — в стенде одна
  такая строка; случай «ранняя строка о том же пакете, поздняя — о другом» не судится;
* метка выпуска (д9), вставшая во время самого 6г, — не судится (6г не прерывается, дослуживает);
* цпу 6г (д10): заглушка жжёт 1,5 с, судья стенда — сотые, порог 1,2 с; «цпу 6г прибавлено дважды»
  или «цпу 6г посчитано стеной» оставят д10 зелёным (порог снизу; у счётного цикла стена ≈ цпу);
* код 11 (ж): судится только путь runner в typical_verdict; иной код не-вердикта check-typical-copy.py
  пробой не перечислен;
* вердикт хода, взятый сухим боем по ЧУЖОМУ ключу (сверка памяти хода не по ключу), — ключ заглушки
  постоянный, у всех сборок хода он один; это судит test_typical_once_per_run.py.

Прогон (только фоном, через пул): bash scripts/heavy-slot.sh -- python3 scripts/test_train_takes_typical_copy.py [префикс случая…]
Итог: «ПОЕЗД БЕРЁТ 6Г: случаев N, неудач M», код 0/1.
"""
import json
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import test_master_gates as mg  # noqa: E402
from test_publish_check_list import git, write  # noqa: E402
from test_train_takes_master_gates import Stand, now_iso  # noqa: E402

TAKEN = "замок 6г · взят итог постоянного прогона"
RUN_VERDICT = "замок 6г · вердикт этого хода по ключу"
KEY = "k1typical"

# Судья 6г двора: как у Yard, плюс --ключ — печатает ключ из файла «типовая-ключ» двора.
JUDGE = (
    "import pathlib, sys\nd = pathlib.Path(%r)\n"
    "(d / 'звали').open('a').write('типовая ' + ' '.join(sys.argv[1:]) + '\\n')\n"
    "if '--ключ' in sys.argv:\n"
    "    print((d / 'типовая-ключ').read_text().strip() if (d / 'типовая-ключ').exists() else %r)\n"
    "    sys.exit(0)\n"
    "if '--повтор-красных' in sys.argv:\n"
    "    print('типовая копия: красных прошлого отказа нет')\n"
    "    sys.exit(0)\n"
    "if '--из-кэша' in sys.argv: sys.exit(3)\n"
    "rc = int((d / 'типовая-код').read_text()) if (d / 'типовая-код').exists() else 0\n"
    "print('типовая копия: новая красная «библиотека процессов»' if rc else 'типовая копия: новых красных нет')\n"
    "sys.exit(rc)\n")


# Судья случая «е»: --ключ считает настоящая формула деревьев check-typical-copy.py (tree_digest и
# TRAIN_WRITTEN) по деревьям, которые ему дали, — сквозной случай сверяет сборки демона и поезда, а
# не ключ из файла.
TREE_KEY_JUDGE = (
    "import hashlib, importlib.util, pathlib, sys\nd = pathlib.Path(%r)\n"
    "(d / 'звали').open('a').write('типовая ' + ' '.join(sys.argv[1:]) + '\\n')\n"
    "if '--ключ' in sys.argv:\n"
    "    spec = importlib.util.spec_from_file_location('ctc', %r)\n"
    "    m = importlib.util.module_from_spec(spec)\n"
    "    spec.loader.exec_module(m)\n"
    "    tree = lambda flag: pathlib.Path(sys.argv[sys.argv.index(flag) + 1])\n"
    "    print(hashlib.sha256((m.tree_digest(tree('--старое')) + m.tree_digest(tree('--новое'), m.TRAIN_WRITTEN))"
    ".encode()).hexdigest())\n"
    "    sys.exit(0)\n"
    "if '--повтор-красных' in sys.argv:\n"
    "    print('типовая копия: красных прошлого отказа нет')\n"
    "    sys.exit(0)\n"
    "print('типовая копия: новых красных нет')\n")
DEMON_KEY = "замок 6г · ключ "

# Судья случая «з»: к зову дописывает метку пакета сборки «--новое» (.публичная-сборка «пакет: <sha>») —
# дерево сборки стирается после 6г, а судить надо, из какого среза пакета она собрана.
PACKAGE_JUDGE = (
    "import pathlib, sys\nd = pathlib.Path(%r)\n"
    "new = pathlib.Path(sys.argv[sys.argv.index('--новое') + 1]) if '--новое' in sys.argv else None\n"
    "mark = (new / '.публичная-сборка').read_text() if new and (new / '.публичная-сборка').is_file() else ''\n"
    "pkg = next((l[len('пакет: '):] for l in mark.splitlines() if l.startswith('пакет: ')), 'нет')\n"
    "(d / 'звали').open('a').write('типовая ' + ' '.join(sys.argv[1:]) + ' пакет-сборки ' + pkg + '\\n')\n"
    "if '--ключ' in sys.argv:\n"
    "    print('k1typical')\n"
    "    sys.exit(0)\n"
    "print('типовая копия: красных прошлого отказа нет' if '--повтор-красных' in sys.argv else 'типовая копия: новых красных нет')\n")


class TrainStand(Stand):
    """Строка демона — о HEAD пакета: из него собирают и чек-лист, и сухой ход (срез = строка)."""

    def __init__(self, root: Path, key: str = "1", runner: bool = False):
        super().__init__(root, key=key)
        y = self.y
        write(y.stand / "scripts/check-typical-copy.py", JUDGE % (str(y.d), KEY))
        if runner:
            with (y.stand / "harness.conf").open("a", encoding="utf-8") as conf:
                conf.write('RUNNER_KINDS="типовая"\n')
        self.package_head = git(y.package, "rev-parse", "HEAD")
        self.package_before = git(y.package, "rev-parse", "HEAD~1")

    def typical_row(self, typical: dict | None = None, **over) -> dict:
        row = self.row(sha_пакета=self.package_head, **over)
        if typical is not None:
            row["типовая_копия"] = typical
        return row

    def calls(self) -> list:
        f = self.y.d / "звали"
        return f.read_text(encoding="utf-8").splitlines() if f.exists() else []

    def full_judge_calls(self) -> list:
        """Зовы стенда 6г: судья без --ключ и --повтор-красных, клиент runner."""
        return [c for c in self.calls() if c.startswith("типовая --старое") or c.startswith("runner ")]

    def key_calls(self) -> list:
        return [c for c in self.calls() if c.startswith("типовая --ключ")]


def pair(call: str) -> tuple:
    words = call.split()
    value = lambda flag: words[words.index(flag) + 1] if flag in words[:-1] else None  # noqa: E731
    return value("--старое"), value("--новое")


GOOD = {"код": 0, "ключ": KEY, "вывод": "типовая копия: новых красных нет (демон)"}


def assert_taken(st: TrainStand, out: str) -> None:
    line = f"{TAKEN} {st.slice_project[:8]} от {st.ts}"
    assert line in out, f"нет строки «{line}»:\n{out[-3000:]}"
    assert not st.full_judge_calls(), f"строка 6г годна, а стенд 6г звали: {st.full_judge_calls()}\n{out[-2000:]}"


def assert_judged(st: TrainStand, out: str, why: str) -> None:
    assert TAKEN not in out, f"{why}: итог 6г взят, а строка не годна:\n{out[-3000:]}"
    assert st.full_judge_calls(), f"{why}: стенд 6г не звали (как сейчас должны):\n{st.calls()}\n{out[-2000:]}"
    full = [c for c in st.full_judge_calls() if c.startswith("типовая --старое")]
    assert len(full) == 1, f"{why}: вердикт 6г один на ключ за ход, а стенд строили {len(full)} раз: {full}\n{out[-2000:]}"
    # Сухой бой считает ключ своей сборки и берёт вердикт хода по нему: такая пара не судится, но
    # каждая обязана прийти со строкой взятого вердикта — иначе ключ посчитан мимо судимой пары. Зелёный
    # 6г выводит наружу лишь последнюю строку судьи: строка вердикта хода — в живом журнале 6г.
    live = st.y.log / "release-train-typical.log"
    said = out + (live.read_text(encoding="utf-8") if live.is_file() else "")
    judged = {pair(c) for c in full}
    unjudged = {pair(c) for c in st.key_calls()} - judged
    assert len(unjudged) <= said.count(RUN_VERDICT), \
        f"{why}: ключ посчитан не от пары, которую судит 6г, и вердикт хода не взят: {unjudged}\nсудили: {judged}"


def assert_gates_taken(st: TrainStand, out: str, ts: str) -> None:
    line = f"замок 1 · взят итог постоянного прогона {st.slice_project[:8]} от {ts}, ворота не гоняю"
    assert line in out, f"стенд: строку не взяли ворота — «{line}» нет:\n{out[-3000:]}"


def case_demon_build_is_train_build(root):
    # Сквозной: настоящий publish.sh --типовая-копия (путь демона) печатает ключ, и поезд на том же
    # пакете с этим ключом берёт итог. Иной файл сборки демона (не VERSION, CHANGELOG, ЧТО-НОВОГО
    # корня) — ключи разные, приём не сработал бы никогда.
    st = TrainStand(root)
    write(st.y.stand / "scripts/check-typical-copy.py",
          TREE_KEY_JUDGE % (str(st.y.d), str(HERE / "check-typical-copy.py")))
    rc, out, _ = st.y.run("--типовая-копия", st.package_head)
    keys = [line[len(DEMON_KEY):] for line in out.splitlines() if line.startswith(DEMON_KEY)]
    assert rc == 0 and len(keys) == 1, f"путь демона: код {rc}, ключей {keys}:\n{out[-3000:]}"
    judged = [c for c in st.calls() if c.startswith("типовая --старое")]
    assert len(judged) == 1, f"путь демона: судья 6г звали {len(judged)} раз: {st.calls()}\n{out[-2000:]}"
    (st.y.d / "звали").unlink()
    st.put(st.typical_row({"код": 0, "ключ": keys[0], "вывод": "типовая копия: новых красных нет (демон)"}))
    _, out = st.run()
    assert_taken(st, out)


# ── поезд ─────────────────────────────────────────────────────────────────────────────────────
def case_good(root):
    st = TrainStand(root)
    st.put(st.typical_row(GOOD))
    _, out = st.run()
    assert_taken(st, out)


def case_good_runner(root):
    # Бой поезда гонит 6г фоном на runner (typical_background_start): годная строка — runner не зовётся.
    st = TrainStand(root, runner=True)
    st.put(st.typical_row(GOOD))
    _, out = st.run()
    assert_taken(st, out)


def case_other_package(root):
    # Ранняя строка — годный 6г пакета P0; поздняя — о P1, 6г ещё нет. Ворота берут позднюю, сборка из P1.
    st = TrainStand(root)
    st.put(st.typical_row(GOOD, ts=now_iso(2)) | {"sha_пакета": st.package_before},
           st.typical_row(None, ts=now_iso(1)))
    _, out = st.run()
    assert_gates_taken(st, out, st.ts)
    assert_judged(st, out, "итог 6г о другом sha пакета, чем сборка поезда")
    assert st.key_calls(), f"ключ 6г не считали — сверка пакета не дошла до ключа:\n{st.calls()}"


def case_other_tag(root):
    st = TrainStand(root)
    st.put(st.typical_row(GOOD, прошлый_выпуск="v0.0.9"))
    _, out = st.run()
    assert_judged(st, out, "строка о другом прошлом публичном теге")


def case_red_typical(root):
    st = TrainStand(root)
    st.put(st.typical_row(GOOD | {"код": 1, "вывод": "типовая копия: новая красная «x»"}))
    _, out = st.run()
    assert_judged(st, out, "типовая_копия.код 1")


def case_no_field(root):
    st = TrainStand(root)
    st.put(st.typical_row(None))
    _, out = st.run()
    assert_judged(st, out, "поля типовая_копия нет")


def case_other_key(root):
    # Тот же пакет и тег, но иное, от чего зависит вердикт (версии копий, карантин, судья): ключ другой.
    st = TrainStand(root)
    write(st.y.d / "типовая-ключ", "k2other\n")
    st.put(st.typical_row(GOOD))
    _, out = st.run()
    assert_judged(st, out, "ключ судьи 6г не тот, что в строке")
    assert st.key_calls(), f"ключ 6г не считали:\n{st.calls()}"


def case_gates_taken_other_key(root):
    # Строку взяли ворота (срез — её пара), но 6г в ней посчитан при ином ключе (иные версии копий,
    # карантин, судья): срез тот же, а итог 6г — о другом входе.
    st = TrainStand(root)
    st.put(st.typical_row(GOOD | {"ключ": "k0before"}))
    _, out = st.run()
    assert_gates_taken(st, out, st.ts)
    assert_judged(st, out, "строка ворот взята, ключ её 6г не тот")
    assert st.key_calls(), f"ключ 6г не считали:\n{st.calls()}"


def case_key_off(root):
    st = TrainStand(root, key="0")
    st.put(st.typical_row(GOOD))
    _, out = st.run()
    assert_judged(st, out, "TRAIN_TAKE_MASTER_GATES=0")


def case_stale(root):
    st = TrainStand(root)
    st.put(st.typical_row(GOOD, ts=now_iso(25)))
    _, out = st.run()
    assert_judged(st, out, "строка старше срок_среза_ч (24)")


def case_checklist_builds_slice(root):
    # Поезд со срезом в доводе (пара из журнала), а пакет ушёл от среза вперёд. Фоновый 6г чек-листа обязан
    # судить сборку из СРЕЗА — ту, что повезёт бой: сборка из HEAD — другой ключ кэша вердикта, и бой
    # строил полный стенд второй раз (16.12: чек-лист собрал 94618828, срез 19dbb60f, «6г-бой» 2987 с).
    st = TrainStand(root, key="0")
    write(st.y.stand / "scripts/check-typical-copy.py", PACKAGE_JUDGE % str(st.y.d))
    st.pair_in_journal(st.old_project, st.old_package)
    _, out = st.run(st.old_package)
    # Чек-лист судит сборку полным зовом, сухой бой — ключом своей сборки и вердиктом хода (одна сборка
    # среза — один ключ, стенд второй раз не строится); оба зова несут метку пакета своей сборки.
    judged = [c for c in st.calls() if c.startswith("типовая --старое")]
    builds = {pair(c)[1] for c in st.calls() if "--новое" in c}
    assert len(judged) == 1 and len(builds) >= 2, \
        f"стенд: 6г чек-листа и ключ сухого хода — ждали 1 стенд и 2 сборки: {st.calls()}\n{out[-3000:]}"
    # Метка сборки несёт короткий sha пакета: сверка — префиксом, как у typical_taken.
    built = [c.rsplit(" пакет-сборки ", 1)[-1].strip() for c in st.calls() if "--новое" in c]
    other = [b for b in built if b == "нет" or not st.old_package.startswith(b)]
    assert not other, (f"6г судил сборку не из среза {st.old_package[:8]} (HEAD пакета {st.package_head[:8]}): "
                       f"пакеты сборок {other}\n{out[-3000:]}")


# ── демон ─────────────────────────────────────────────────────────────────────────────────────
STUB_TYPICAL = r'''#!/usr/bin/env bash
printf '%s\n' "$(python3 -I -c 'import json, os, sys; print(json.dumps({"доводы": sys.argv[1:], "HEAVY_SLOT_HELD": os.environ.get("HEAVY_SLOT_HELD", "")}, ensure_ascii=False))' "$@")" >> "$STAND/типовая.log"
[ -e "$STAND/типовая-без-ключа" ] || echo "замок 6г · ключ $(cat "$STAND/типовая-ключ" 2>/dev/null || echo k1typical)"
[ -e "$STAND/жечь-6г" ] && python3 -I -c 'import time
t = time.process_time()
while time.process_time() - t < 1.5: pass'
rc=$(cat "$STAND/типовая-код" 2>/dev/null || echo 0)
[ "$rc" = 0 ] && echo "типовая копия: новых красных нет (стенд демона)" || echo "типовая копия: новая красная «x»"
exit "$rc"
'''


# Судья демона в обёртке: после заглушки судьи — «после-судьи.sh» стенда, если он есть. Так стенд
# меняет мир (master, метку выпуска) ровно между судьёй и 6г.
JUDGE_THEN = r'''#!/usr/bin/env bash
bash "$STAND/stub/judge-slice.sh" "$@"; rc=$?
[ -f "$STAND/после-судьи.sh" ] && bash "$STAND/после-судьи.sh" >> "$STAND/после-судьи.log" 2>&1
exit "$rc"
'''


def demon_stand(root: Path) -> mg.Stand:
    st = mg.Stand(root)
    mg.write(root / "stub/typical.sh", STUB_TYPICAL, 0o755)
    mg.write(root / "stub/judge-then.sh", JUDGE_THEN, 0o755)
    return st


def demon_run(st: mg.Stand) -> tuple[int, str]:
    code, out, _ = st.run(MASTER_GATES_TYPICAL=str(st.base / "stub/typical.sh"),
                          MASTER_GATES_JUDGE=str(st.base / "stub/judge-then.sh"))
    return code, out


def demon_green(st: mg.Stand, rel: str) -> str:
    """Прогон демона на новом коммите master с зелёным судьёй; строка обязана выйти зелёной и покрытой."""
    cut = st.commit(rel)
    st.verdicts("  ок · альфа — 0 с\n  ок · бета — 0 с\n")
    _, out = demon_run(st)
    rows = [r for r in st.rows() if r.get("sha_проекта") == cut]
    assert rows and (rows[-1].get("код"), rows[-1].get("покрыто")) == (0, True), \
        f"стенд: строка {cut[:8]} не зелёная покрытая: {rows}\n{out}"
    return out


def case_demon_green(root):
    st = demon_stand(root)
    st.commit("scripts/a.sh")
    st.verdicts("  ок · альфа — 0 с\n")
    code, out = demon_run(st)
    rows, calls = st.rows(), st.lines("типовая.log")
    assert len(rows) == 1, f"строк {len(rows)}, ждали одну (типовая_копия — в ТУ ЖЕ строку):\n{rows}\n{out}"
    row = rows[0]
    assert (row.get("код"), row.get("покрыто")) == (0, True), f"стенд: строка не зелёная покрытая: {row}\n{out}"
    assert len(calls) == 1, f"6г после зелёной покрытой строки звали {len(calls)} раз:\n{out}"
    assert calls[0]["доводы"] == ["--типовая-копия", st.pkg_head], f"доводы 6г: {calls[0]}"
    assert calls[0]["HEAVY_SLOT_HELD"] == "1", f"6г не через пул тяжёлых: {calls[0]}"
    typical = row.get("типовая_копия") or {}
    assert (typical.get("код"), typical.get("ключ")) == (0, KEY), f"типовая_копия строки: {typical}\n{out}"
    assert "новых красных нет" in str(typical.get("вывод")), f"вывод 6г не в строке: {typical}"


def case_demon_typical_red(root):
    st = demon_stand(root)
    st.commit("scripts/a.sh")
    st.verdicts("  ок · альфа — 0 с\n")
    write(st.base / "типовая-код", "1")
    demon_run(st)
    typical = (st.rows() or [{}])[-1].get("типовая_копия") or {}
    assert typical.get("код") == 1, f"красный итог 6г не записан кодом 1: {typical}"


def case_demon_no_verdict(root):
    # Код 10 (runner недоступен) или обрыв — итога 6г нет: поля нет, поезд погонит 6г сам.
    st = demon_stand(root)
    st.commit("scripts/a.sh")
    st.verdicts("  ок · альфа — 0 с\n")
    write(st.base / "типовая-код", "10")
    code, out = demon_run(st)
    rows = st.rows()
    assert st.lines("типовая.log"), f"стенд: 6г не звали:\n{out}"
    assert rows and "типовая_копия" not in rows[-1], f"код 10 записан как итог 6г: {rows[-1:]}\n{out}"


def case_demon_no_key(root):
    # Судья не назвал ключ: итог не с чем сверять поезду — поля нет.
    st = demon_stand(root)
    st.commit("scripts/a.sh")
    st.verdicts("  ок · альфа — 0 с\n")
    write(st.base / "типовая-без-ключа", "")
    code, out = demon_run(st)
    rows = st.rows()
    assert st.lines("типовая.log"), f"стенд: 6г не звали:\n{out}"
    assert rows and "типовая_копия" not in rows[-1], f"итог без ключа записан: {rows[-1:]}\n{out}"


def case_demon_red(root):
    st = demon_stand(root)
    st.commit("scripts/a.sh")
    st.verdicts("  ПЛОХО · альфа (код 1)\n", code=1)
    code, out = demon_run(st)
    rows = st.rows()
    assert rows and rows[-1].get("код") == 1, f"стенд: строка не красная: {rows}\n{out}"
    assert not st.lines("типовая.log"), f"после красной строки 6г звали:\n{out}"
    assert "типовая_копия" not in rows[-1], f"у красной строки есть типовая_копия: {rows[-1]}"


def case_demon_not_covered(root):
    # Зелёный судья, но выбор «прошлый..S» не покрыт (альфа задета после зелёного — пример К5).
    st = demon_stand(root)
    st.commit("scripts/a.sh")
    st.verdicts("  ок · альфа — 0 с\n")
    demon_run(st)
    (st.base / "типовая.log").unlink(missing_ok=True)
    st.commit("scripts/a.sh")
    st.commit("scripts/b.sh")
    st.verdicts("  ок · бета — 0 с\n")
    demon_run(st)
    row = st.rows()[-1]
    assert (row.get("код"), row.get("покрыто")) == (0, False), f"стенд: строка не «зелёная непокрытая»: {row}"
    assert not st.lines("типовая.log"), "после непокрытой строки 6г звали"


def case_demon_master_moved(root):
    # master ушёл, пока шёл судья: строка о S пишется, 6г — нет; следующий ход судит новый S.
    st = demon_stand(root)
    write(st.base / "после-судьи.sh",
          'git -c user.name=t -c user.email=t@t -C "$PROJECT_DIR" commit -q --allow-empty -m "ушёл"\n')
    cut = st.commit("scripts/a.sh")
    st.verdicts("  ок · альфа — 0 с\n")
    _, out = demon_run(st)
    rows = st.rows()
    assert mg.git(st.proj, "rev-parse", "master") != cut, f"стенд: master не ушёл:\n{st.text('после-судьи.log')}"
    assert rows and rows[-1].get("sha_проекта") == cut and (rows[-1].get("код"), rows[-1].get("покрыто")) == (0, True), \
        f"стенд: строка о S не зелёная покрытая: {rows}\n{out}"
    assert not st.lines("типовая.log"), f"master ушёл от S за время судьи, а 6г звали:\n{out}"
    assert "типовая_копия" not in rows[-1], f"master ушёл, а типовая_копия записана: {rows[-1]}"


def case_demon_same_package(root):
    # Пакет не сдвинулся с прошлого 6г того же выпуска — вердикт тот же, второй 6г — пустые 35 мин пула.
    st = demon_stand(root)
    demon_green(st, "scripts/a.sh")
    assert len(st.lines("типовая.log")) == 1, "стенд: первый 6г не звали"
    out = demon_green(st, "scripts/b.sh")
    calls = st.lines("типовая.log")
    assert len(calls) == 1, \
        f"пакет тот же ({st.pkg_head[:8]}), 6г того же выпуска уже есть, а 6г звали снова:\n{calls}\n{out}"
    # Пакет сдвинулся — 6г снова нужен (поломка «больше не гнать никогда» красит здесь).
    write(st.pkg / "README", "пакет 2\n")
    mg.git(st.pkg, "commit", "-qam", "пакет 2")
    pkg2 = mg.git(st.pkg, "rev-parse", "HEAD")
    out = demon_green(st, "scripts/a.sh")
    calls = st.lines("типовая.log")
    assert len(calls) == 2 and calls[-1]["доводы"] == ["--типовая-копия", pkg2], \
        f"пакет сдвинулся ({pkg2[:8]}), а 6г на нём не звали: {calls}\n{out}"
    assert (st.rows()[-1].get("типовая_копия") or {}).get("код") == 0, f"итог 6г нового пакета не записан: {st.rows()[-1]}"


def case_demon_release_mark_after_judge(root):
    # Выпуск встал, пока шёл судья: 6г — ещё 35 мин тяжёлого пула против ворот выпуска.
    st = demon_stand(root)
    holder = subprocess.Popen(["sleep", "120"])
    try:
        write(st.base / "метка-после", f"{holder.pid} {mg.proc_start(holder.pid)}\n")
        write(st.base / "после-судьи.sh", 'cp "$STAND/метка-после" "$STAND/метка-выпуска"\n')
        cut = st.commit("scripts/a.sh")
        st.verdicts("  ок · альфа — 0 с\n")
        _, out = demon_run(st)
    finally:
        holder.kill()
        holder.wait()
    rows = st.rows()
    assert (st.base / "метка-выпуска").is_file(), f"стенд: метка не встала:\n{st.text('после-судьи.log')}"
    assert rows and rows[-1].get("sha_проекта") == cut, f"стенд: строки о S нет: {rows}\n{out}"
    assert not st.lines("типовая.log"), f"метка выпуска встала после судьи, а 6г звали:\n{out}"


def demon_cpu(root: Path, code: str) -> tuple:
    st = demon_stand(root)
    write(st.base / "жечь-6г", "")
    write(st.base / "типовая-код", code)
    st.commit("scripts/a.sh")
    st.verdicts("  ок · альфа — 0 с\n")
    _, out = demon_run(st)
    rows = st.rows()
    assert st.lines("типовая.log"), f"стенд: 6г не звали:\n{out}"
    return ((rows or [{}])[-1].get("секунды") or {}).get("цпу"), rows, out


def case_demon_cpu(root):
    # Заглушка 6г жжёт 1,5 с процессора, судья стенда — сотые: порог 1,2 с различает их.
    cpu, rows, out = demon_cpu(root, "0")
    assert isinstance(cpu, (int, float)) and cpu >= 1.2, \
        f"цпу 6г (1,5 с) не вошло в секунды.цпу строки: {cpu}\n{rows[-1:]}\n{out}"


def case_demon_cpu_no_verdict(root):
    # Без итога 6г (код 10) машину он всё равно занял — цпу в бюджет.
    cpu, rows, out = demon_cpu(root, "10")
    assert rows and "типовая_копия" not in rows[-1], f"стенд: код 10 записан итогом: {rows[-1:]}"
    assert isinstance(cpu, (int, float)) and cpu >= 1.2, \
        f"цпу 6г без итога (1,5 с) не вошло в секунды.цпу строки: {cpu}\n{rows[-1:]}\n{out}"


def case_demon_ceiling(root):
    # Код 11 после строки ключа — итога нет, поля нет (поезд погонит 6г сам).
    st = demon_stand(root)
    st.commit("scripts/a.sh")
    st.verdicts("  ок · альфа — 0 с\n")
    write(st.base / "типовая-код", "11")
    _, out = demon_run(st)
    rows = st.rows()
    assert st.lines("типовая.log"), f"стенд: 6г не звали:\n{out}"
    assert rows and "типовая_копия" not in rows[-1], f"код 11 записан как итог 6г: {rows[-1:]}\n{out}"


def case_publish_ceiling_not_red(root):
    # Путь демона в publish.sh: runner вернул 11 (потолок). Код 1 — «новая красная», демон записал бы
    # его вердиктом 6г; потолок выходит своим кодом (не 0 и не 1), ключ при этом напечатан.
    st = TrainStand(root)
    st.y.runner(kinds="типовая", code=11)
    rc, out, _ = st.y.run("--типовая-копия", st.package_head)
    assert any(line.startswith(DEMON_KEY) for line in out.splitlines()), f"стенд: ключ 6г не напечатан:\n{out[-3000:]}"
    assert [c for c in st.calls() if c.startswith("runner ")], f"стенд: runner не звали:\n{st.calls()}"
    assert rc not in (0, 1), f"потолок runner (11) вышел кодом {rc} — демон запишет его итогом 6г:\n{out[-3000:]}"
    assert "потолок" in out, f"выход не называет потолок:\n{out[-3000:]}"


CASES = [
    ("а) годная строка — 6г не зовётся, «взят итог постоянного прогона»", case_good),
    ("а2) годная строка, 6г на runner фоном — runner не зовётся", case_good_runner),
    ("б) другой sha пакета — 6г гонится", case_other_package),
    ("в) другой прошлый публичный тег — 6г гонится", case_other_tag),
    ("г) типовая_копия.код 1 — 6г гонится", case_red_typical),
    ("г2) поля типовая_копия нет — 6г гонится", case_no_field),
    ("г3) другой ключ судьи 6г — 6г гонится", case_other_key),
    ("г4) ключ паспорта 0 — 6г гонится", case_key_off),
    ("г5) строка старше срок_среза_ч — 6г гонится", case_stale),
    ("г6) строка ворот взята, её 6г другого ключа — 6г гонится", case_gates_taken_other_key),
    ("д) демон: зелёная покрытая строка — 6г через пул, типовая_копия в ту же строку", case_demon_green),
    ("д2) демон: 6г красный — в строку код 1", case_demon_typical_red),
    ("д3) демон: красная строка — 6г не зовётся", case_demon_red),
    ("д5) демон: 6г без итога (код 10) — поля нет", case_demon_no_verdict),
    ("д6) демон: 6г не назвал ключ — поля нет", case_demon_no_key),
    ("д4) демон: зелёная непокрытая строка — 6г не зовётся", case_demon_not_covered),
    ("д5б) демон: 6г код 11 (потолок runner) — поля нет", case_demon_ceiling),
    ("д7) демон: master ушёл от S за время судьи — 6г не зовётся", case_demon_master_moved),
    ("д8) демон: пакет тот же, что у прошлого 6г выпуска, — 6г не зовётся; другой — зовётся", case_demon_same_package),
    ("д9) демон: метка выпуска встала после судьи — 6г не зовётся", case_demon_release_mark_after_judge),
    ("д10) демон: цпу 6г — в секунды.цпу строки", case_demon_cpu),
    ("д10б) демон: цпу 6г без итога (код 10) — в секунды.цпу строки", case_demon_cpu_no_verdict),
    ("е) сквозной: сборка publish.sh --типовая-копия — ключ поезда, итог взят", case_demon_build_is_train_build),
    ("ж) publish.sh --типовая-копия: потолок runner (11) — код не 0/1", case_publish_ceiling_not_red),
    ("з) срез в доводе, пакет ушёл вперёд — 6г чек-листа судит сборку из среза", case_checklist_builds_slice),
]


def main() -> int:
    failed = 0
    only = sys.argv[1:]
    cases = [c for c in CASES if not only or any(c[0].startswith(o) for o in only)]
    for title, case in cases:
        with tempfile.TemporaryDirectory(prefix="train-takes-typical-") as tmp:
            try:
                case(Path(tmp))
                print(f"  ок    {title}", flush=True)
            except (AssertionError, subprocess.TimeoutExpired, json.JSONDecodeError) as err:
                failed += 1
                print(f"  ПЛОХО {title}: {str(err)[-3000:]}", flush=True)
    print(f"ПОЕЗД БЕРЁТ 6Г: случаев {len(cases)}, неудач {failed}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
