#!/usr/bin/env python3
"""Проба пути задачи: этапы судят факты, процент не завышен, сдвиги плана записаны один раз и с временем.

Git — настоящий, на своём репозитории. Прогон: python3 scripts/test_task_path.py [--случай имя]
Последняя строка: «ПУТЬ ЗАДАЧИ: путей N, неудач M».
"""
import json
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE / "lib"))
import task_path as tp  # noqa: E402
import task_path_history as th  # noqa: E402
from stand import git_with  # noqa: E402

paths = failures = 0
ALL = ("спека", "ревью_спеки", "план", "контракт", "код", "ревью_кода", "безопасность")


def check(good, name, seen="") -> None:
    global paths, failures
    paths += 1
    failures += not good
    print(f"ок  · {name}" if good else f"ПЛОХО · {name}: {str(seen)[:500]}")


def steps(passed=(), asked=ALL) -> list:
    return [{"шаг": stage, "есть": stage in passed if stage in asked else None, "путь": None} for stage in (*ALL, "мутации")]


def states(path: dict) -> dict:
    return {row["ключ"]: row["состояние"] for row in path["этапы"]}


# ── счёт ─────────────────────────────────────────────────────────────────────────


def case_order() -> None:
    """Каждый пройденный этап двигает процент; конец пути — только у закрытой."""
    wip, seen = {"status": "wip"}, []
    for passed, work in (((), tp.Work()), (ALL[:1], tp.Work()), (ALL[:2], tp.Work()), (ALL[:4], tp.Work()), (ALL[:4], tp.Work(in_branch=1)),
                         (ALL, tp.Work(in_branch=1)), (ALL, tp.Work(merged=1)), (ALL, tp.Work(merged=1, shipped=1))):
        seen.append(tp.task_path(wip, steps(passed), work))
    check([path["процент"] for path in seen] == [0, 10, 20, 40, 50, 70, 80, 90], "описание, код, слияние, выпуск — каждый этап прибавляет", [p["процент"] for p in seen])
    check([path["сейчас"] for path in seen] == ["спека", "ревью_спеки", "план", "код", "ревью_кода", "слияние", "выпуск", "проверено"], "«сейчас» — следующий этап", [p["сейчас"] for p in seen])
    for status in ("test", "wip"):
        path = tp.task_path({"status": status}, steps(ALL), tp.Work(9, 9))
        check(path["доля"] < 1 and path["сейчас"] == "проверено", f"{status}: пройдено всё, кроме проверки, — не единица", path)
    for status in ("done", "принято"):
        path = tp.task_path({"status": status}, [], tp.Work())
        check((path["доля"], path["процент"], path["сейчас"]) == (1, 100, None) and set(states(path).values()) == {"пройден"}, f"{status} — ровно единица", path)


def case_asked() -> None:
    """Считаются только положенные этапы, а отметка без кода этапом кода не становится."""
    path = tp.task_path({"status": "wip"}, steps(ALL, ("код", "безопасность")), tp.Work(1, 1))
    check(list(states(path)) == ["код", "безопасность", "слияние", "выпуск", "проверено"] and path["процент"] == 80, "не положенное в счёт не идёт", path)
    path = tp.task_path({"status": "plan"}, steps(("безопасность", "ревью_кода")), tp.Work())
    check(path["процент"] == 0, "нечего проверять — проверка безопасности не пройдена", path)
    path = tp.task_path({"status": "wip"}, steps(()), tp.Work(1, 1))
    check((states(path)["спека"], states(path)["ревью_кода"], path["сейчас"]) == ("пропущен", "пропущен", "проверено"), "слито без бумаг — они названы пропущенными", states(path))
    check("выпуск" not in states(tp.task_path({"status": "wip"}, [], tp.Work(1), releases=False)), "выпуски выключены — такого этапа нет")
    path = tp.task_path({"status": "test"}, steps((), ("код", "безопасность")), tp.Work())
    check(list(states(path)) == ["код", "проверено"] and path["процент"] == 50, "сдана без кода: сливать и выпускать нечего", path)
    light = {"шаги": steps(("код",)), "уровень_по_коммитам": "обычная", "уровень_объявлен": "обычная"}
    asked = lambda task: [step["шаг"] for step in tp.board_steps(task) if step["есть"] is False]  # noqa: E731
    check(asked(light) == ["ревью_кода", "безопасность"], "цена кода мала — бумаг до кода гейт не спросит", asked(light))
    check(len(asked({**light, "уровень_объявлен": "хакатон"})) == len(asked({**light, "уровень_по_коммитам": "крупная"})) == 6, "хакатону и крупной — спросит")
    check(len(asked({**light, "шаги": steps()})) == 7, "кода ещё нет — цена ничего не значит")


def case_parts() -> None:
    """Чек-лист не прибавляет: он говорит, на какую часть работы пройден этап."""
    full = tp.Work(4, 4)
    half = tp.task_path({"status": "wip"}, steps(ALL), full, tp.part_done({"status": "wip"}, 2, 4))
    check({row["ключ"]: row["доля"] for row in half["этапы"]}["слияние"] == 0.5 and half["процент"] == 65, "два шага из четырёх — половина этапов кода", half)
    check(states(half)["слияние"] == "частью" and half["сейчас"] == "код", "этап пройден для части работы", states(half))
    check(half["доля"] < tp.task_path({"status": "wip"}, steps(ALL), full)["доля"], "чек-лист только удерживает")
    check([tp.part_done({"status": status}, done, total) for status, done, total in (("wip", 0, 5), ("wip", 5, 5), ("wip", 0, 0), ("test", 1, 5))] == [0.2, 1, 1, 1],
          "код есть — тронута хотя бы одна часть; сданную судил гейт")
    path = tp.task_path({"status": "wip"}, steps(ALL), tp.Work(3, 1, 1, "b"))
    found = {row["ключ"]: row["доля"] for row in path["этапы"]}
    check((found["слияние"], found["выпуск"]) == (0.75, 0.25), "слито три правки из четырёх, вышла одна", found)


def case_draft() -> None:
    """Работа в ветке видна и помечена; имя бумаги узнаётся и по пути гейта, и по обычаю."""
    work = tp.Work(0, 0, 1, "b", (".tasks/hr.a/план.md", "docs/specs/x.md", "docs/specs/x-REVIEW.md", "docs/specs/x-CODE-REVIEW.md"))
    path = tp.task_path({"status": "wip"}, steps(), work)
    marked = {row["ключ"] for row in path["этапы"] if row["в_ветке"]}
    check(marked == {"спека", "ревью_спеки", "план", "код", "ревью_кода"} and path["ветка"] == "b", "бумаги и код ветки — с пометкой", marked)
    path = tp.task_path({"status": "wip"}, steps(ALL), work._replace(merged=1))
    check(not any(row["в_ветке"] for row in path["этапы"]), "принятое гейтом и слитое пометки не несёт", path)
    named = [{"шаг": "контракт", "есть": False, "путь": "/srv/p/docs/specs/other.md"}]
    check(tp.paper_stage("docs/specs/other.md", named) == "контракт", "путь, названный гейтом, старше обычного имени")


# ── git ──────────────────────────────────────────────────────────────────────────


class Repo:
    def __init__(self, root: Path):
        self.root, self.run, self.clock = root, git_with(config=("user.name=a", "user.email=a@a")), 1_700_000_000
        self.git("init", "-q", "-b", "master")
        self.commit("a.txt", "")

    def git(self, *args) -> str:
        return self.run(self.root, *args)

    def commit(self, name: str, task: str) -> str:
        self.clock += 60
        target = self.root / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(str(self.clock), encoding="utf-8")
        self.git("add", "-A")
        self.git("commit", "-q", f"--date=@{self.clock}", "-m", name + (f"\n\nDev-Map: {task}" if task else ""))
        return self.tip()

    def tip(self) -> str:
        return self.git("rev-parse", "HEAD").strip()


def case_git(root: Path) -> None:
    repo, kept = Repo(root), {}
    first = repo.commit("src/a.py", "hr.a")
    repo.commit(".tasks/hr.p/план.md", "hr.p")
    repo.commit("harness/skills/x.md", "hr.rule")
    second = repo.commit("src/b.py", "hr.a")
    repo.git("checkout", "-q", "-b", "work", "master")
    repo.commit("src/c.py", "hr.b")
    repo.commit("docs/specs/b.md", "hr.b")
    repo.git("checkout", "-q", "master")
    handed = {"status": "test", "summary": f"Исправлено {second[:9]}, а {'0' * 9} — чужое"}
    named = tp.named_commits({"hr.old": handed, "hr.open": {**handed, "status": "wip"}})

    def look(tips=True):
        git = tp.GitWork(root, kept)
        git.learn(repo.tip(), first, {"hr.a", "hr.b"}, git.fresh_tips() if tips else None, named)
        return git
    git = look()
    check(git.sound and git.of("hr.a")[:3] == (2, 1, 0), "в master две правки, в выпуске одна", git.of("hr.a"))
    check(git.of("hr.p").merged == 0 and git.of("hr.rule").merged == 1, "одна бумага — не код, правила и скилы — код")
    check(git.of("hr.b") == (0, 0, 1, "work", ("docs/specs/b.md",)), "ветка: код и бумага видны до слияния", git.of("hr.b"))
    check((git.of("hr.old").merged, git.of("hr.open").merged) == (1, 0), "коммит, названный в сданной карточке, — её код; в открытой — нет")
    repo.git("branch", "copy", "work")
    repo.commit("src/other.py", "")
    repo.git("rebase", "-q", "master", "work")
    repo.git("checkout", "-q", "master")
    check(look().of("hr.b").in_branch == 1, "перенесённая копия ветки правку не удваивает")
    repo.git("merge", "-q", "--ff-only", "work")
    repo.git("branch", "-D", "work")
    git = look()
    check(git.of("hr.b")[:4] == (1, 0, 0, None), "слита — в ветке её больше нет, хотя старая копия ветки цела", git.of("hr.b"))
    calls, known_tips = [], git.fresh_tips()
    git = tp.GitWork(root, kept)
    asked, git.git = git.git, lambda *args, **more: (calls.append(args[0]), asked(*args, **more))[1]
    git.learn(repo.tip(), first, {"hr.a"}, known_tips, named)
    check(not calls, "ничего не сменилось — git не зовётся", calls)
    kept["вершина"] = "0" * 40
    check(not look(False).sound, "git не ответил — факты не полны, а не «коммитов нет»")
    fresh, kept_batch = tp.GitWork(root, {}), tp.BATCH
    tp.BATCH = 1
    fresh.learn(repo.tip(), first, {"hr.a"})
    early = fresh.sound
    for _ in range(5):
        fresh.learn(repo.tip(), first, {"hr.a"})
    tp.BATCH = kept_batch
    check((early, fresh.sound, fresh.of("hr.a").merged) == (False, True, 2), "история читается частями, и до конца факты не полны", (early, fresh.sound))


# ── сдвиги ───────────────────────────────────────────────────────────────────────


def broken_history(root: Path, path) -> None:
    """Запись оборвалась или испорчена посередине — теряется одна строка, а не вкладка; часы назад возврат не запирают."""
    file, good = root / "broken.jsonl", json.dumps({"ts": 5.0, "проценты": [], "задачи": []}) + "\n"
    for name, damage, whole in (("обрыв в конце", good[:20], [5.0]), ("к обрыву приклеена следующая", good[:20] + good + good, [5.0, 5.0]),
                                ("чужое посередине", '[1]\n{"ts": 6}\n\x00}\n' + good, [5.0, 5.0])):
        file.write_text(good + damage, encoding="utf-8")
        kept = {}
        try:
            changes = th.Changes(file, kept)
            read = [row["ts"] for row in changes.rows]
            changes.note(10.0, {"a": path()}, {})
            changes.note(20.0, {"a": path("спека")}, {})
            again = [row["ts"] for row in th.Changes(file, kept).rows]
        except (ValueError, KeyError, TypeError) as err:
            read, again = repr(err), []
        check((read, again) == (whole, [*whole, 20.0]), f"{name}: целые строки прочитаны, новая к обрыву не приклеилась", (read, again))
    kept = {}
    changes = th.Changes(root / "clock.jsonl", kept)
    changes.note(1e6, {"a": path("спека")}, {})
    changes.note(1e6 + 9e5, {"a": path()}, {})
    changes.note(1e6 + 60, {"a": path()}, {})
    check(changes.note(1e6 + 60 + th.HOLD_S, {"a": path()}, {}), "часы ушли назад — возврат записан через 15 минут, а не через дни", kept["держатся"])


def case_history(root: Path) -> None:
    kept, file = {}, root / "changes.jsonl"
    wip, now = {"status": "wip"}, 1_000_000.0
    path = lambda *passed, work=tp.Work(): tp.task_path(wip, steps(passed), work)  # noqa: E731
    changes = th.Changes(file, kept)
    changes.note(now, {"a": path("спека")}, {"Веха": 10, "Веха|Пункт": 10})
    check(changes.view(now, str) == {"отсчёт_с": now, "изменения": []}, "первый снимок — точка отсчёта, а не изменения", changes.view(now, str))
    check(not changes.note(now + 60, {"a": path("спека")}, {"Веха": 10, "Веха|Пункт": 10}) and not file.exists(), "ничего не сменилось — ничего не записано")
    changes.note(now + 120, {"a": path("спека", "ревью_спеки")}, {"Веха": 20, "Веха|Пункт": 20})
    row = changes.view(now + 120, lambda task: f"имя {task}")["изменения"][0]
    check(row == {"ts": now + 120, "проценты": [{"веха": "Веха", "пункт": None, "было": 10, "стало": 20}, {"веха": "Веха", "пункт": "Пункт", "было": 10, "стало": 20}],
                  "задачи": [{"id": "a", "имя": "имя a", "что": "вперёд", "было": {"этап": "ревью_спеки", "процент": 10}, "стало": {"этап": "план", "процент": 20}}]},
          "шаг вперёд записан сразу: было, стало, когда", row)
    back = ({"a": path("спека")}, {"Веха": 10, "Веха|Пункт": 20})
    check(not changes.note(now + 180, *back), "шаг назад на минуту — ещё не возврат")
    check(not changes.note(now + 240, {"a": path("спека", "ревью_спеки")}, {"Веха": 20, "Веха|Пункт": 20}) and not kept["держатся"], "вернулось само — забыто")
    changes.note(now + 300, *back)
    check(changes.note(now + 300 + th.HOLD_S, *back), "продержался — записан")
    row = changes.view(now + 2000, str)["изменения"][0]
    check((row["задачи"][0]["что"], row["проценты"][0]["стало"]) == ("возврат", 10), "возврат назван возвратом, процент меньше", row)
    again = th.Changes(file, kept)
    check(again.view(now + 2000, str) == changes.view(now + 2000, str) and len(file.read_text(encoding="utf-8").splitlines()) == 2, "новый процесс видит ту же историю")
    late = now + 120 + th.KEEP_S
    again.note(late, {"b": path()}, {"Веха": 11, "Веха|Пункт": 20})
    shown = again.view(late, str)
    check([row["ts"] for row in shown["изменения"]] == [late, now + 300 + th.HOLD_S] and len(file.read_text(encoding="utf-8").splitlines()) == 2, "старше 14 дней ушло и из файла", shown)
    check(shown["отсчёт_с"] == late - th.KEEP_S, "отсчёт не раньше, чем хранится", shown["отсчёт_с"])

    broken_history(root, path)

    mark = lambda found: th.mark_of(found)  # noqa: E731
    merged = path(*ALL, work=tp.Work(1, 1))
    for name, was, new, wanted in (
            ("к слитому добавилась правка", merged, path(*ALL, work=tp.Work(1, 1, 1, "b")), "новая работа"),
            ("закрытую открыли", tp.task_path({"status": "done"}, steps(ALL), tp.Work(1, 1)), merged, "возврат"),
            ("закрыли", merged, tp.task_path({"status": "done"}, steps(ALL), tp.Work(1, 1)), "вперёд"),
            ("спросили новые бумаги", tp.task_path(wip, steps(("спека",), ("спека",)), tp.Work()), path("спека"), "этапов стало больше")):
        check(th.kind_of(mark(was), mark(new)) == wanted, f"{name} — {wanted}", th.kind_of(mark(was), mark(new)))
    half = [mark(path(*ALL, work=tp.Work(many, many, 1, "b"))) for many in (100, 120)]
    check(half[0] != half[1] and th.Changes.same(*half), "доля сдвинулась меньше чем на процент — это не событие", half)
    check((th.kind_of(None, mark(merged)), th.kind_of(mark(merged), None)) == ("появилась", "ушла из плана"), "появилась и ушла")


CASES = {"order": case_order, "asked": case_asked, "parts": case_parts, "draft": case_draft, "git": case_git, "history": case_history}


def main() -> int:
    wanted = sys.argv[2:] if sys.argv[1:2] == ["--случай"] else list(CASES)
    for name in wanted:
        if name in ("git", "history"):
            with tempfile.TemporaryDirectory(prefix="test-task-path-") as tmp:
                CASES[name](Path(tmp))
        else:
            CASES[name]()
    print(f"ПУТЬ ЗАДАЧИ: путей {paths}, неудач {failures}")
    return 1 if failures or not paths else 0


if __name__ == "__main__":
    sys.exit(main())
