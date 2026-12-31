#!/usr/bin/env python3
"""Проба: очередь слияния сама переносит ветку, отказанную конфликтом (код 1), на текущий master.

Откуда взята. Замер за 12 ч: 45 итогов очереди, слито 16, конфликт — 19 (42 %). Брошенную ветку
смена переносила руками: rebase в `rb-<суффикс>` и повторная подача. Теперь это делает очередь.

Что доказывает (на стенде scripts/test_merge_queue.py: свой git-проект, пакет, LOG_DIR):
  * т1 чисто добавочный конфликт в реестре из списка — ветка переносится в rb-<суффикс>, заявка
    встаёт снова, оба вклада в master, исходная ветка не тронута, в итоге «перенесено → rb-…»;
  * т2 конфликт в обычном файле — rb-ветки и дерева нет, смене тревога с веткой и файлом;
  * т3 rb-ветку повторно не переносят (предохранитель от цикла): тревога, второй rb- нет;
  * т4 выключатель MERGE_QUEUE_CONFLICT_REBASE=0 — как раньше: ни переноса, ни тревоги;
  * т5 обе стороны правят одну строку реестра — число записей не сходится, отказ и тревога;
  * т5б обе стороны заменили один элемент списка — то же;
  * т6 реестр вне списка — не трогается, тревога;
  * т7 rb-ветка уже есть — не затирается, тревога;
  * т8 master унёс карточку в архив, ветка правит соседнюю — перенос сводит карту по карточкам;
  * т9 ветка правит саму унесённую карточку — отказ и тревога.

Дверь мутаций: HARNESS_MERGE_QUEUE — путь механизма (мутировать КОПИЮ).
Прогон: python3 scripts/test_merge_queue_conflict_rebase.py [--случай <часть имени>]
"""
from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_merge_queue as mq  # noqa: E402

# Карта: два других реестра очередь сводит ещё в цепочке, до переноса их конфликт не доходит.
REGISTRY = "dev-map.yaml"
LISTED_BASE = mq.STAND_MAP + "механизмы:\n- файл: a\n- файл: b\n"


def items(text: str) -> list:
    return [row["файл"] for row in yaml.safe_load(text)["механизмы"]]


def alarms(s: mq.Stand) -> list:
    folder = s.logs / "merge-queue" / "тревоги"
    return [json.loads(p.read_text(encoding="utf-8")) for p in sorted(folder.glob("*.json"))] if folder.is_dir() else []


def alarm_text(s: mq.Stand) -> str:
    return json.dumps(alarms(s), ensure_ascii=False)


def rb_branches(s: mq.Stand) -> list:
    return mq.git(s.proj, "branch", "--list", "rb-*", "--format=%(refname:short)").split()


def conflict_stand(tmp: Path, name: str, rel: str, base: str, master_text: str, branch_text: str) -> tuple:
    """Стенд: ветка и master по-разному правят один файл в одном месте. → (стенд, ветка, вершина ветки)."""
    s = mq.Stand(tmp / name)
    mq.commit_files(s.proj, {rel: base}, "общий файл")
    branch, wt = s.tree(name)
    tip = s.change(wt, rel, branch_text, "ветка правит")
    mq.commit_files(s.proj, {rel: master_text}, "master правит")
    if rel.startswith("harness/"):
        # Пакет уже несёт правку master, как после обычного слияния: иначе код 7 «пакет разошёлся».
        mq.commit_files(s.pkg, {rel: master_text}, "правка master в пакете")
    return s, branch, tip


def case_added_registry_moved(tmp: Path) -> None:
    # Поломка: код 1 как раньше, ветка брошена; перенос без повторной заявки (вклад не влит);
    # исходная ветка сдвинута; в итоге нет следа переноса.
    print("т1) добавочный конфликт реестра — перенос в rb-ветку и слияние")
    s, branch, tip = conflict_stand(tmp, "t1", REGISTRY, LISTED_BASE,
                                    LISTED_BASE + "- файл: m\n", LISTED_BASE + "- файл: h\n")
    code, data, out = s.queue(branch, "--json")
    target = "rb-" + branch.removeprefix("worktree-agent-")
    # Ждущего итога у rb-заявки нет: её, как заявки без живой подачи, доводит дежурный.
    (s.base / "beats").mkdir()
    duty_code, _, _ = s.queue("--дослужить", HEARTBEAT_DIR=str(s.base / "beats"))
    mq.check("т1: дежурный довёл заявку (код 0)", 0, duty_code)
    mq.check("т1: итог — конфликт (код 1), ветка помощника своё отказана", 1, code)
    mq.check("т1: итог называет перенос", target, data.get("перенесено"))
    mq.check("т1: в выводе «перенесено → rb-…»", True, f"перенесено → {target}" in out)
    mq.check("т1: исходная ветка не тронута", tip, s.sha(branch))
    mq.check("т1: оба вклада в master, записей 4", ["a", "b", "h", "m"], sorted(items(s.read(REGISTRY))))
    mq.check("т1: тревог нет", [], alarms(s))


def case_urgent_stays_urgent(tmp: Path) -> None:
    # Поломка: срочная после переноса встаёт обычной заявкой и ждёт всю очередь.
    print("т1с) срочная, перенесённая после конфликта, остаётся срочной")
    for name, keys, want in (("t1s", ("--первой",), True), ("t1n", (), False)):
        s, branch, _ = conflict_stand(tmp, name, REGISTRY, LISTED_BASE,
                                      LISTED_BASE + "- файл: m\n", LISTED_BASE + "- файл: h\n")
        s.queue(branch, *keys, "--json")
        queued = [mq.read_json(mq.mq_dir(s, "заявки") / item) for item in mq.mq_names(s, "заявки")]
        mq.check(f"т1с: {name} — заявка rb-ветки, срочность прежняя", [("rb-" + branch.removeprefix("worktree-agent-"), want)],
                 [(item["ветка"], item["первой"]) for item in queued])


def case_plain_conflict_alarm(tmp: Path) -> None:
    # Поломка: чужой файл «объединён» молча; перенос не удался, а смене тихо.
    print("т2) конфликт в обычном файле — перенос не трогается, тревога")
    s, branch, tip = conflict_stand(tmp, "t2", "c.txt", "общий\n", "master\n", "помощник\n")
    code, data, out = s.queue(branch, "--json")
    mq.check("т2: код 1", 1, code)
    mq.check("т2: rb-веток нет", [], rb_branches(s))
    mq.check("т2: итог не называет перенос", None, data.get("перенесено"))
    mq.check("т2: одна тревога с веткой и файлом", (1, True, True),
             (len(alarms(s)), branch in alarm_text(s), "c.txt" in alarm_text(s)))
    mq.check("т2: ветка помощника не тронута", tip, s.sha(branch))


def case_rb_branch_not_repeated(tmp: Path) -> None:
    # Поломка: rb-ветка с конфликтом порождает rb-rb-…, цикл.
    print("т3) rb-ветку повторно не переносят")
    s = mq.Stand(tmp / "t3")
    mq.commit_files(s.proj, {REGISTRY: LISTED_BASE}, "общий файл")
    where = s.proj / ".claude/worktrees/agent-rbzz"
    mq.git(s.proj, "worktree", "add", "-q", "-b", "rb-zz", str(where), "master")
    s.change(where, REGISTRY, LISTED_BASE + "- файл: h\n", "ветка правит")
    mq.commit_files(s.proj, {REGISTRY: LISTED_BASE + "- файл: m\n"}, "master правит")
    code, data, out = s.queue("rb-zz", "--json")
    mq.check("т3: код 1", 1, code)
    mq.check("т3: других rb-веток не появилось", ["rb-zz"], rb_branches(s))
    mq.check("т3: тревога одна и называет ветку", (1, True), (len(alarms(s)), "rb-zz" in alarm_text(s)))


def case_switch_off(tmp: Path) -> None:
    # Поломка: ключ не читается — перенос идёт при «0».
    print("т4) MERGE_QUEUE_CONFLICT_REBASE=0 — как раньше")
    s, branch, _ = conflict_stand(tmp, "t4", REGISTRY, LISTED_BASE,
                                  LISTED_BASE + "- файл: m\n", LISTED_BASE + "- файл: h\n")
    with s.conf.open("a", encoding="utf-8") as fh:
        fh.write('MERGE_QUEUE_CONFLICT_REBASE="0"\n')
    code, data, _ = s.queue(branch, "--json")
    mq.check("т4: код 1", 1, code)
    mq.check("т4: ни rb-ветки, ни тревоги", ([], []), (rb_branches(s), alarms(s)))
    mq.check("т4: в master только вклад master", ["a", "b", "m"], items(s.read(REGISTRY)))


def case_changed_same_line(tmp: Path) -> None:
    # Поломка: объединение берёт обе строки одной записи; yaml их проглатывает (последний ключ
    # побеждает), и вклад одной стороны пропадает молча — отличает только счёт записей.
    print("т5) обе стороны правят одну строку — счёт записей не сходится")
    base = mq.STAND_MAP + "механизмы:\n- файл: a\n  вид: 1\n"
    s, branch, _ = conflict_stand(tmp, "t5", REGISTRY, base,
                                  base.replace("вид: 1", "вид: 2"), base.replace("вид: 1", "вид: 3"))
    code, data, _ = s.queue(branch, "--json")
    mq.check("т5: код 1, rb-веток нет", (1, []), (code, rb_branches(s)))
    mq.check("т5: тревога одна", 1, len(alarms(s)))


def case_changed_both_list_item(tmp: Path) -> None:
    # Поломка: счёт записей не сверяется. Обе стороны заменили один элемент списка: объединение
    # даёт оба новых, повторных ключей нет, лишь записей больше суммы добавленного.
    print("т5б) обе стороны заменили один элемент списка — счёт записей не сходится")
    base = mq.STAND_MAP + "механизмы:\n- a\n"
    s, branch, _ = conflict_stand(tmp, "t5b", REGISTRY, base, base.replace("- a\n", "- b\n"),
                                  base.replace("- a\n", "- c\n"))
    code, data, _ = s.queue(branch, "--json")
    mq.check("т5б: код 1, rb-веток нет", (1, []), (code, rb_branches(s)))
    mq.check("т5б: тревога одна", 1, len(alarms(s)))


def case_unlisted_registry(tmp: Path) -> None:
    # Поломка: любой yaml сливается объединением, не только реестры из списка.
    print("т6) yaml вне списка — не трогается")
    s, branch, _ = conflict_stand(tmp, "t6", "other.yaml", LISTED_BASE,
                                  LISTED_BASE + "- файл: m\n", LISTED_BASE + "- файл: h\n")
    code, data, _ = s.queue(branch, "--json")
    mq.check("т6: код 1, rb-веток нет", (1, []), (code, rb_branches(s)))
    mq.check("т6: тревога одна", 1, len(alarms(s)))


def case_rb_exists(tmp: Path) -> None:
    # Поломка: чужая rb-ветка затирается переносом или перенос идёт поверх неё.
    print("т7) rb-ветка уже есть — не затирается")
    s, branch, _ = conflict_stand(tmp, "t7", REGISTRY, LISTED_BASE,
                                  LISTED_BASE + "- файл: m\n", LISTED_BASE + "- файл: h\n")
    target = "rb-" + branch.removeprefix("worktree-agent-")
    mq.git(s.proj, "branch", target, "master")
    master = s.sha()
    code, data, _ = s.queue(branch, "--json")
    mq.check("т7: код 1", 1, code)
    mq.check("т7: чужая rb-ветка на месте", master, s.sha(target))
    mq.check("т7: тревога одна", 1, len(alarms(s)))


def archived_stand(tmp: Path, name: str, edited: str) -> tuple:
    """master уносит t2 из карты в архив, ветка переводит карточку edited в test. → (стенд, ветка)."""
    s = mq.Stand(tmp / name)
    mq.commit_files(s.proj, {REGISTRY: mq.MAP_TEXT, mq.ARCHIVE: mq.ARCHIVE_TEXT}, "карта и архив")
    branch, wt = s.tree(name)
    old, gone = f"- id: {edited}\n    status: plan", "  - id: t2\n    status: plan\n"
    assert old in mq.MAP_TEXT and gone in mq.MAP_TEXT
    s.change(wt, REGISTRY, mq.MAP_TEXT.replace(old, old.replace("plan", "test")), "ветка правит карточку")
    mq.commit_files(s.proj, {REGISTRY: mq.MAP_TEXT.replace(gone, ""),
                             mq.ARCHIVE: mq.ARCHIVE_TEXT + gone.replace("plan", "done")}, "перенос в архив")
    return s, branch


def case_neighbour_archived(tmp: Path) -> None:
    # Поломка: карта сводится строками — удаление рядом с правкой читается спором, ветка брошена.
    print("т8) сосед унесён в архив, ветка правит свою карточку — перенос")
    s, branch = archived_stand(tmp, "t8", "t1")
    _, data, _ = s.queue(branch, "--json")
    target = "rb-" + branch.removeprefix("worktree-agent-")
    mq.check("т8: итог называет перенос, тревог нет", (target, []), (data.get("перенесено"), alarms(s)))
    text = mq.git(s.proj, "show", f"{target}:{REGISTRY}")
    cards = {row["id"]: row["status"] for line in yaml.safe_load(text)["lines"] for row in line["tasks"]}
    mq.check("т8: правка ветки на месте, унесённой в карте нет", ("test", False), (cards.get("t1"), "t2" in cards))


def case_archived_card_edited(tmp: Path) -> None:
    # Поломка: правка унесённой карточки берётся молча — карточка и в карте, и в архиве.
    print("т9) ветка правит унесённую карточку — отказ")
    s, branch = archived_stand(tmp, "t9", "t2")
    code, _, _ = s.queue(branch, "--json")
    mq.check("т9: код 1, rb-веток нет, тревога одна", (1, [], 1), (code, rb_branches(s), len(alarms(s))))


CASES = (case_added_registry_moved, case_urgent_stays_urgent, case_plain_conflict_alarm, case_rb_branch_not_repeated,
         case_switch_off, case_changed_same_line, case_changed_both_list_item, case_unlisted_registry, case_rb_exists,
         case_neighbour_archived, case_archived_card_edited)


def main() -> int:
    only = sys.argv[2] if sys.argv[1:2] == ["--случай"] and len(sys.argv) == 3 else ""
    cases = [case for case in CASES if only in case.__name__]
    if not cases:
        print(f"--случай {only}: ни одного случая — провал")
        return 1
    if not mq.QUEUE.exists():
        print(f"нет {mq.QUEUE}: случаи идут, механизма нет — красные")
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
