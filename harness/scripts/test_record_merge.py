#!/usr/bin/env python3
"""Проба слияния реестров по записям (scripts/lib/record_merge.py): очередь слияния сводит им соседей по пачке.

Откуда взята. Две стороны дописывают разные записи в одно место, git видит конфликт строк. Прежний суд — число
узлов YAML — принимал две правки одной строки блока `|` и двух версий одного комментария.

Что доказывает:
  * у1 разные записи в одно место — обе дословно, комментарии и соседний раздел целы;
  * у2 одну запись правят обе стороны (строка блока `|`, комментарий внутри, комментарий между записями, поле) — отказ;
  * у3 одно имя заведено с разным текстом — отказ; с одинаковым — одна запись;
  * у4 удаление против добавления соседа — удалена; удаление против правки — отказ;
  * у5 нечитаемая сторона — отказ;
  * у6 реестр механизмов — по полю «файл»;
  * у7 спор соседей после чистого сведения git: одна запись в разных строках, потерянная и повторённая запись;
    правка той же записи самим master — не спор;
  * у9 запись переходит из `без_мутаций` в `пробы`, сосед дописал рядом — запись в новом разделе, не в старом;
  * у10 карта и архив — по карточкам: удаление соседа против правки сводится, удалённая против правленой — отказ,
    вложенный `- id:` — часть карточки, разные поля одной карточки — обе правки, одно поле — отказ, разные карточки в одном месте — обе, перенос в другое направление не теряется,
    повтор id в архиве цел;
  * у11 карточка в обоих файлах сразу или ни в одном названа; закрытая одной стороной и правленая другой — тоже;
  * у12 карточка, попавшая под чужое направление, повтор id против правки, повтор вложенного ключа — отказ;
  * у8 на настоящих реестрах разбор видит столько же записей, сколько YAML, и собирает текст обратно без потерь.

Дверь мутаций: HARNESS_RECORD_MERGE — путь модуля (мутировать КОПИЮ).
Прогон: python3 scripts/test_record_merge.py
"""
from __future__ import annotations

import importlib.util
import os
import sys
from pathlib import Path

import yaml

HERE = Path(__file__).resolve().parent
MODULE = Path(os.environ.get("HARNESS_RECORD_MERGE") or HERE / "lib" / "record_merge.py")
MUTATIONS, MECHANISMS = "harness/config/probe-mutations.yaml", "harness/config/mechanisms.yaml"
BASE = """# шапка реестра
пробы:
  a.py:
    # пояснение внутри
    команда: |
      первая
      run --старое
    корни: 1
  # пояснение между записями
  b.py:
    механизм: x
без_мутаций:
  c.py: "своих мутаций нет"
"""
CARDS, ARCHIVE = "dev-map.yaml", "docs/dev-map-archive.yaml"
MECHANISMS_BASE = "механизмы:\n- файл: a\n  имя: первый\n- файл: b\n  имя: второй\n"

checked = failed = 0


def check(name: str, expected, actual) -> None:
    global checked, failed
    checked += 1
    if expected != actual:
        failed += 1
    print(f"  ок    {name}" if expected == actual else f"  ПЛОХО {name}: ждали «{expected}», вышло «{actual}»")


def load_module():
    spec = importlib.util.spec_from_file_location("record_merge_probe", MODULE)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


rm = load_module()


def merged(base: str, ours: str, theirs: str, path: str = MUTATIONS) -> tuple:
    try:
        return "слито", rm.merge(path, base, ours, theirs)
    except rm.Conflict as conflict:
        return "отказ", conflict.ids


def record(name: str) -> str:
    return f"  # зачем {name}\n  {name}.py:\n    механизм: x\n    мутация:\n    - 's@{name}@@'\n"


def adding(*names: str) -> str:
    return BASE.replace("без_мутаций:\n", "".join(map(record, names)) + "без_мутаций:\n")


def case_added_side_by_side() -> None:
    verdict, text = merged(BASE, adding("n1"), adding("n2"))
    check("у1: слито", "слито", verdict)
    check("у1: обе записи с комментариями ровно раз, прочее на месте", adding("n1", "n2"), text)


def case_same_record() -> None:
    for label, old, first, second in (
            ("строка блока |", "run --старое", "run --a", "run --b"),
            ("комментарий внутри записи", "# пояснение внутри", "# от первой", "# от второй"),
            ("поле", "корни: 1", "корни: 2", "корни: 3"),
            ("блок | и поле одной записи", "", "", "")):
        ours, theirs = BASE.replace(old, first), BASE.replace(old, second)
        if not old:
            ours, theirs = BASE.replace("run --старое", "run --a"), BASE.replace("корни: 1", "корни: 2")
        check(f"у2: {label} — отказ с именем записи", ("отказ", ["пробы/a.py"]), merged(BASE, ours, theirs))
    old = "# пояснение между записями"
    check("у2: комментарий между записями — отказ", "отказ",
          merged(BASE, BASE.replace(old, "# от первой"), BASE.replace(old, "# от второй"))[0])


def case_same_name_added() -> None:
    other = adding("n1").replace("s@n1@@", "s@иное@@")
    check("у3: одно имя, разный текст — отказ", ("отказ", ["пробы/n1.py"]), merged(BASE, adding("n1"), other))
    check("у3: одинаковая запись — одна", ("слито", adding("n1")), merged(BASE, adding("n1"), adding("n1")))


def case_deleted() -> None:
    gone = BASE.replace("  b.py:\n    механизм: x\n", "")
    verdict, text = merged(BASE, gone, adding("n1"))
    check("у4: удалённая не воскресла, добавленная есть", ("слито", False, True),
          (verdict, "b.py" in text, "n1.py" in (yaml.safe_load(text)["пробы"] if verdict == "слито" else ())))
    check("у4: удаление против правки — отказ", ("отказ", ["пробы/b.py"]),
          merged(BASE, gone, BASE.replace("  b.py:\n    механизм: x\n", "  b.py:\n    механизм: y\n")))


def case_broken_side() -> None:
    check("у5: нечитаемая сторона — отказ", "отказ", merged(BASE, adding("n1"), BASE + "  - [\n")[0])


def case_mechanisms() -> None:
    ours, theirs = MECHANISMS_BASE + "- файл: c\n  имя: x\n", MECHANISMS_BASE + "- файл: d\n  имя: x\n"
    verdict, text = merged(MECHANISMS_BASE, ours, theirs, MECHANISMS)
    check("у6: разные «файл» — все четыре", ("слито", ["a", "b", "c", "d"]),
          (verdict, [row["файл"] for row in yaml.safe_load(text)["механизмы"]] if verdict == "слито" else text))
    check("у6: один «файл» правят обе — отказ", ("отказ", ["a"]),
          merged(MECHANISMS_BASE, MECHANISMS_BASE.replace("первый", "раз"), MECHANISMS_BASE.replace("первый", "один"),
                 MECHANISMS))


def raced(master: str, top: str, own: str, result: str) -> list:
    return rm.raced_records(MUTATIONS, BASE, master, top, own, result)


def case_raced_after_clean_merge() -> None:
    comment, field = BASE.replace("# пояснение внутри", "# от соседа"), BASE.replace("корни: 1", "корни: 2")
    both = comment.replace("корни: 1", "корни: 2")
    check("у7: сосед и ветка правят одну запись — спор", ["пробы/a.py"], raced(BASE, comment, field, both))
    check("у7: ту же запись правил сам master — не спор", [], raced(comment, comment, field, both))
    top, own = comment.replace("run --старое", "run --a"), field
    check("у7: запись правили и master, и сосед, и ветка — спор", ["пробы/a.py"],
          raced(comment, top, own, top.replace("корни: 1", "корни: 2")))
    check("у7: разные записи — не спор", [], raced(BASE, adding("n1"), adding("n2"), adding("n1", "n2")))
    check("у7: запись соседа потеряна", ["пробы/n1.py"], raced(BASE, adding("n1"), adding("n2"), adding("n2")))
    check("у7: запись ветки потеряна", ["пробы/n2.py"], raced(BASE, adding("n1"), adding("n2"), adding("n1")))
    check("у7: запись повторена", ["пробы/n1.py"], raced(BASE, adding("n1"), adding("n2"), adding("n1", "n2", "n1")))


def case_moved_between_sections() -> None:
    # Поломка: id записи — один ключ без раздела; правленая запись встаёт на место базы, в без_мутаций,
    # с телом мутаций, и счёт записей обоих разделов вместе сходится.
    moved = adding("c").replace('  c.py: "своих мутаций нет"\n', "")
    neighbour = BASE + '  d.py: "и тут нет"\n'
    for label, ours, theirs in (("сосед — наша сторона", neighbour, moved), ("сосед — чужая", moved, neighbour)):
        verdict, text = merged(BASE, ours, theirs)
        doc = yaml.safe_load(text) if verdict == "слито" else {}
        check(f"у9: перенос в пробы против соседа ({label}) — c.py в пробах, в без_мутаций c.py нет, d.py есть",
              ("слито", True, False, True),
              (verdict, "c.py" in (doc.get("пробы") or {}), "c.py" in (doc.get("без_мутаций") or {}),
               "d.py" in (doc.get("без_мутаций") or {})))
    check("у9: перенос и сосед после чистого сведения git — не спор", [],
          raced(BASE, neighbour, moved, moved + '  d.py: "и тут нет"\n'))


def card(name: str, status: str = "plan") -> str:
    return (f"      - id: {name}\n        status: {status}\n        checklist:\n"
            f"          - id: {name}.step\n            text: шаг\n")


def board(*cards: str, second: str = "z") -> str:
    return ("version: 1\nlayers:\n  - { id: infra }\nlines:\n  - id: l1\n    tasks:\n" + "".join(cards)
            + "  - id: l2\n    tasks:\n" + "".join(map(card, second)))


def case_cards() -> None:
    base = board(card("a"), card("b"), card("c"))
    edited = board(card("a", "wip"), card("b"), card("c"))
    gone, touched = board(card("a"), card("c")), board(card("a"), card("b", "wip"), card("c"))
    for label, ours, theirs in (("удаляет наша", gone, edited), ("удаляет чужая", edited, gone)):
        check(f"у10: удаление соседа против правки ({label}) — сведено",
              ("слито", board(card("a", "wip"), card("c"))), merged(base, ours, theirs, CARDS))
    check("у10: удалённая против правленой — отказ с именем", ("отказ", ["l1/b"]), merged(base, gone, touched, CARDS))
    check("у10: правленая против удалённой — отказ с именем", ("отказ", ["l1/b"]), merged(base, touched, gone, CARDS))
    check("у10: вложенный id — часть карточки, а не своя запись", ["l1/a", "l1/b", "l1/c", "l2/z"],
          [item.key[1] for item in rm.split_records(CARDS, base) if item.record])
    check("у10: разные поля одной карточки — обе правки", ("слито", touched.replace("- id: b.step", "- id: b.other")),
          merged(base, touched, base.replace("- id: b.step", "- id: b.other"), CARDS))
    check("у10: одно поле по-разному — отказ", ("отказ", ["l1/b"]),
          merged(base, touched, board(card("a"), card("b", "test"), card("c")), CARDS))
    first = base.replace("- id: b\n", "- id: b\n        spec: раз\n")
    second = base.replace("- id: b.step\n            text: шаг\n", "- id: b.step\n            text: шаг\n        spec: два\n")
    check("у10: одно новое поле в разных местах карточки — отказ", ("отказ", ["l1/b"]), merged(base, first, second, CARDS))
    for path in (CARDS, ARCHIVE):
        check(f"у10: разные карточки в одном месте — обе ({path})",
              ("слито", board(card("a"), card("n"), card("m"))),
              merged(board(card("a")), board(card("a"), card("n")), board(card("a"), card("m")), path))
    moved = board(card("a"), card("c"), second="bz")
    check("у10: карточка перенесена в другое направление — там и осталась",
          ("слито", board(card("a", "wip"), card("c"), second="bz")), merged(base, moved, edited, CARDS))
    twice = board(card("a"), card("a", "done"), card("b"))
    check("у10: повтор id в базе — оба текста целы", ("слито", twice.replace(card("b"), card("b", "wip"))),
          merged(twice, twice, twice.replace(card("b"), card("b", "wip")), ARCHIVE))
    crooked = board(card("a")).replace(card("z"), "    - id: z\n")
    check("у10: карточка на чужом отступе — отказ, а не пропуск", "отказ",
          merged(board(card("a")), crooked, board(card("a", "wip")), CARDS)[0])


def case_cards_across_files() -> None:
    def side(on_map: str, in_archive: str) -> dict:
        return {CARDS: board(*map(card, on_map)), ARCHIVE: board(*map(card, in_archive), second="y")}

    base, ours, theirs = side("abc", "x"), side("ac", "xb"), side("abcn", "x")
    for label, expected, result in (("верный итог", [], side("acn", "xb")),
                                    ("и в карте, и в архиве", ["b"], side("abcn", "xb")),
                                    ("пропала из обоих", ["b"], side("acn", "x")),
                                    ("новая карточка стороны пропала", ["n"], side("ac", "xb"))):
        check(f"у11: {label}", expected, rm.cards_adrift(base, ours, theirs, result))


def case_card_closed_over_edit() -> None:
    # Поломка: вердикт приёмки ложится на карточку, которую ветка тем временем переписала.
    def side(status: str, step: str) -> dict:
        return {CARDS: board(card("a", status).replace("шаг", step), card("b")), ARCHIVE: board(card("x"))}

    base, edited = side("test", "шаг"), side("test", "иной")
    for label, expected, ours, theirs in (
            ("закрыла наша", ["a"], side("принято", "шаг"), edited), ("закрыла чужая", ["a"], edited, side("принято", "шаг")),
            ("закрыта без правки", [], side("принято", "шаг"), base), ("статус не закрыт", [], side("wip", "шаг"), edited)):
        check(f"у11: {label}", expected, rm.closed_over_edit(base, ours, theirs, ("done", "принято")))


def case_card_misplaced() -> None:
    base = board(card("a"), card("b"))
    second = "  - id: l2\n"
    added = board(card("a"), card("b"), card("x"))
    for label, ours in (("новое направление", base.replace(second, "  - id: l9\n    tasks:\n" + card("n") + second)),
                        ("правленая шапка направления", base.replace(second, second + "    title: иная\n"))):
        check(f"у12: {label} против карточки в конец списка — отказ", "отказ", merged(base, ours, added, CARDS)[0])
        wrong = ours.replace(card("n"), card("n") + card("x")) if "l9" in ours else ours.replace(card("z"), card("x") + card("z"))
        sides = [{CARDS: text, ARCHIVE: board(card("y"))} for text in (base, ours, added, wrong)]
        check(f"у12: {label} — карточка под чужим направлением названа", ["x"], rm.cards_adrift(*sides))
    old = card("a") + "        итог: старый\n"
    newer = old.replace("status: plan", "status: done")
    check("у12: повтор id вставлен выше правленой карточки — отказ, а не правка чужого текста", "отказ",
          merged(board(old), board(old.replace("старый", "верный")), board(newer, old), ARCHIVE)[0])
    nested = card("a") + "        when:\n          started: 1\n          mid: 1\n          end: 1\n"
    check("у12: один вложенный ключ в разных местах — отказ", ("отказ", ["l1/a"]),
          merged(board(nested), board(nested.replace("started: 1\n", "started: 1\n          done: 2\n")),
                 board(nested.replace("end: 1\n", "end: 1\n          done: 3\n")), CARDS))


def case_live_registries() -> None:
    for path in (MUTATIONS, MECHANISMS, CARDS, ARCHIVE):
        file = HERE.parent / path
        if path == ARCHIVE and not file.is_file():
            continue   # у новой копии архива карты ещё нет
        text = file.read_text(encoding="utf-8")
        doc = yaml.load(text, Loader=getattr(yaml, "CSafeLoader", yaml.SafeLoader))
        items = rm.split_records(path, text)
        found = sum(item.record for item in items)
        # Карта у каждой копии своя, и пустая законна; реестры едут с пакетом и пустыми не бывают.
        check(f"у8: {Path(path).name}: записей столько же, сколько видит YAML", (True, rm.count_records(path, doc)),
              (found > 0 or path in (CARDS, ARCHIVE), found))
        check(f"у8: {Path(path).name}: текст собирается обратно", True, "".join(item.text for item in items) == text)


CASES = (case_added_side_by_side, case_same_record, case_same_name_added, case_deleted, case_broken_side,
         case_mechanisms, case_raced_after_clean_merge, case_moved_between_sections, case_cards,
         case_cards_across_files, case_card_closed_over_edit, case_card_misplaced, case_live_registries)


def main() -> int:
    for case in CASES:
        try:
            case()
        except Exception as error:  # noqa: BLE001 — упавший случай красный, набор идёт дальше
            check(f"{case.__name__}: дошёл до конца", "да", repr(error))
    print(f"SELFTEST: {'зелёный' if not failed else 'КРАСНЫЙ'} ({checked} проверок, {len(CASES)} случаев, неудач {failed})")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
