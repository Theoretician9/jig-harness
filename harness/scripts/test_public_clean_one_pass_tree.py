#!/usr/bin/env python3
"""Проба: судья чистоты судит дерево одним проходом по файлу, а находки — прежние.

Случай 22.12.2026: скан следов занимал около 180 с и шёл дважды за выпуск. Почти всё
время — регулярка из 1206 id и 37 образцов по каждой из 509 тыс. строк чистой сборки.
Договор пробы:

1. чистая строка узорами не судится: число зовов узоров меньше числа чистых строк;
2. неизменная между коммитами версия файла читается в истории один раз;
3. список находок «файл:строка» на следах каждого рода равен ответу прежнего способа
   «каждый узор по каждой строке» — он написан здесь и судью не зовёт;
4. каждый след из таблицы PLANTED действительно назван: равенство двух слепых — не ответ;
5. git не уложился в предел — «судить нечем», и значений образцов в отказе нет;
6. второй суд того же хода (`--память`) читает узорами только изменённые файлы, а след, добавленный
   между двумя судами в любой файл или коммит, пойман; другие образцы, чужая или битая память — суд целиком.

Дверь мутаций: PUBLIC_CLEAN_UNDER_TEST — путь к копии check-public-clean.py.

    python3 scripts/test_public_clean_one_pass_tree.py
Код возврата: 0 — все случаи прошли, 1 — есть упавший.
"""
import importlib.util
import inspect
import os
import re
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
JUDGE = Path(os.environ.get("PUBLIC_CLEAN_UNDER_TEST") or HERE / "check-public-clean.py")
sys.path.insert(0, str(HERE / "lib"))
from stand import git_with, host_isolated_env  # noqa: E402

CLEAN_LINES = 3000
CARD = "zz.stend-odin"
CARDS = {CARD, "zz.stend-odin-dva", "zz.stend-odin.tri", "zz.drugaya", "zz.со знаком+"}
SAMPLES = [("/srv/podstavnoj", "PROJECT_DIR"), ("podstavnoj-shop", "запретное слово"),
           ("987654321", "TG_CHAT_ID"), ("Продукт", "PRODUCT_ALIASES"), ("Kiosk", "PROJECT_NAME"),
           ("οροσ", "PRODUCT_ALIASES"), ("oro", "имя копии сети oro")]
# файл → (текст, ожидаемые «строка: находка»). Файл с пустым ожиданием — сосед без следа.
# Отсев судит файл целиком, поэтому у каждого рода следа свой файл: в общем один прикрыл бы другой.
PLANTED = {
    "id/точный.md": (f"первая\nспека {CARD} §3\n", [f"2: карточка={CARD}"]),
    "id/конец-фразы.md": (f"см. {CARD}.\n({CARD})\n", [f"1: карточка={CARD}", f"2: карточка={CARD}"]),
    "id/файл.md": (f"путь .tasks/{CARD}/план.md\n", [f"1: карточка={CARD}"]),
    "id/с-расширением.md": (f"см {CARD}.yaml\n", [f"1: карточка={CARD}"]),
    "id/длиннее-в-карте.md": ("zz.stend-odin-dva\nzz.stend-odin.tri\n",
                              ["1: карточка=zz.stend-odin-dva", "2: карточка=zz.stend-odin.tri"]),
    "id/два-в-строке.md": (f"zz.drugaya, {CARD}, zz.drugaya\n",
                           ["1: карточка=zz.drugaya", f"1: карточка={CARD}"]),
    "id/длиннее-чужой.md": (f"{CARD}-chuzhoy x{CARD} .{CARD} {CARD}я\n", []),
    "id/знак.md": ("текст zz.со знаком+ дальше\n", ["1: карточка=zz.со знаком+"]),
    "id/разделитель.md": (f"а\x0c{CARD}\u2028{CARD}\n", [f"2: карточка={CARD}", f"3: карточка={CARD}"]),
    "имя/регистр.md": ("наш ПРОДУКТ здесь\nпродукты\n",
                       ["1: образец=PRODUCT_ALIASES", "2: образец=PRODUCT_ALIASES"]),
    # Знаки, которые re.I равняет с латиницей, а lower() — нет.
    "имя/чужой-регистр.md": ("K\u0131osk\nkio\u017fk\nK\u0130OSK\n",
                             [f"{n}: образец=PROJECT_NAME" for n in (1, 2, 3)]),
    "имя/кельвин.md": ("\u212aiosk\n", ["1: образец=PROJECT_NAME"]),
    "имя/сигма.md": ("ΟΡΟΣ\n", ["1: образец=PRODUCT_ALIASES"]),
    "путь/длинный-первым.py": ('P = "/srv/podstavnoj/oro"\n', ["1: образец=PROJECT_DIR"]),
    "секрет/чат.conf": ("CHAT=987654321\n", ["1: образец=TG_CHAT_ID"]),
    "секрет/слово.conf": ("shop: PODSTAVNOJ-SHOP\n", ["1: образец=запретное слово"]),
    "копия/слово.md": ("пишет oro; порог\noro\n",
                       ["1: образец=имя копии сети oro", "2: образец=имя копии сети oro"]),
    "копия/внутри.md": ("coroner здоров\n", []),
    "Каталог кириллицей/имя с пробелом.txt": (f"987654321 {CARD}\n",
                                              ["1: образец=TG_CHAT_ID", f"1: карточка={CARD}"]),
}


def load(path: Path):
    spec = importlib.util.spec_from_file_location("public_clean_judge", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class CountedPattern:
    """Узор, который считает свои зовы."""
    calls = 0

    def __init__(self, pattern):
        self.inner, self.pattern = pattern, pattern.pattern

    def search(self, text):
        CountedPattern.calls += 1
        return self.inner.search(text)

    def findall(self, text):
        CountedPattern.calls += 1
        return self.inner.findall(text)


def reference(build: Path) -> list:
    """Прежний способ: каждый узор по каждой строке."""
    letter = r"[^\W_]"
    samples = [(re.compile(rf"(?<!{letter}){re.escape(value)}(?!{letter})" if name.startswith("имя копии")
                           else re.escape(value), re.I), name) for value, name in SAMPLES]
    card = re.compile(r"(?<![\w.-])(?:" + "|".join(
        re.escape(c) for c in sorted(CARDS, key=len, reverse=True)) + r")(?![\w-])")
    by_sample, by_card = [], []
    for path in sorted(build.rglob("*")):
        if not path.is_file():
            continue
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            where = f"{path.relative_to(build)}:{number}"
            by_sample += [f"{where}: образец={name}" for pattern, name in samples if pattern.search(line)][:1]
            by_card += [f"{where}: карточка={c}" for c in dict.fromkeys(card.findall(line))]
    return by_sample + by_card


def memory_cases(judge, case, tmp: Path) -> None:
    """Два суда одного хода: второй судит только разницу, и след между ними не проходит."""
    build, memory = tmp / "два-суда", tmp / "память.json"
    (build / "harness").mkdir(parents=True)
    texts = {"harness/a.py": "x = 1\n", "harness/b.py": "y = 2\n", "CHANGELOG.md": "# журнал\n"}
    for name, text in texts.items():
        (build / name).write_text(text, encoding="utf-8")
    git = git_with(config=("user.name=t", "user.email=t@t"))
    git(build, "init", "-q", "-b", "master")
    git(build, "add", "-A")
    git(build, "commit", "-qm", "выпуск")
    read, real_texts, history, real_history = [], judge.tree_texts, [], judge.найти_в_истории

    def spy_texts(where, files=None):
        for path, text in real_texts(where, files):
            read.append(str(path))
            yield path, text

    def court(samples=SAMPLES, cards=CARDS, with_history=True) -> list:
        read.clear()
        history.clear()
        return judge.проверить(build, samples, frozenset(cards), with_history, memory)

    judge.tree_texts = spy_texts
    judge.найти_в_истории = lambda *args: history.append(1) or real_history(*args)
    try:
        first = court()
        case(first == [] and set(read) == set(texts) and history == [1], f"первый суд — целиком: {sorted(set(read))}")
        (build / "CHANGELOG.md").write_text("# журнал\n## 0.1.1\n", encoding="utf-8")
        (build / "VERSION").write_text("0.1.1\n", encoding="utf-8")
        case(court() == [] and set(read) == {"CHANGELOG.md", "VERSION"} and not history,
             f"БОЛЬНОЙ СЛУЧАЙ: второй суд — только разница: {sorted(set(read))}, историй {len(history)}")
        for name in ("harness/a.py", "harness/новый.py", "CHANGELOG.md"):
            before = (build / name).read_text(encoding="utf-8") if (build / name).exists() else None
            stat = (build / name).stat() if before is not None else None
            (build / name).write_text("9876543\u200b21\n987654321\n", encoding="utf-8")
            if stat:
                os.utime(build / name, ns=(stat.st_atime_ns, stat.st_mtime_ns))
            case(court() == [f"{name}:2: образец=TG_CHAT_ID"] and court() != [],
                 f"след между двумя судами пойман, и повтор его не забыл: {name}")
            (build / name).write_text(before, encoding="utf-8") if before is not None else (build / name).unlink()
        case(court(samples=[*SAMPLES, ("x = 1", "запретное слово")], with_history=False) == ["harness/a.py:1: образец=запретное слово"],
             "новый образец — прежняя чистота не в счёт")
        (build / "harness" / "b.py").write_text("zz.novaya\n", encoding="utf-8")
        court()
        case(court(cards={*CARDS, "zz.novaya"}) == ["harness/b.py:1: карточка=zz.novaya"],
             "новая карточка — прежняя чистота не в счёт")
        court()
        (build / "harness" / "c.txt").write_text("987654321\n", encoding="utf-8")
        git(build, "add", "-A")
        git(build, "commit", "-qm", "след")
        (build / "harness" / "c.txt").unlink()
        case(any(f.startswith("история ") for f in court()), "след в новом коммите между судами назван")
        case(any(f.startswith("история ") for f in court()) and not history,
             "БОЛЬНОЙ СЛУЧАЙ: старый след истории назван и вторым судом, а история заново не судится")
        memory.write_text("{битая", encoding="utf-8")
        case(court(with_history=False) == [] and set(texts) <= set(read), "битая память — суд целиком")
        court(with_history=True)
        case(history == [1], "суд без истории чистоту истории не обещает")
    finally:
        judge.tree_texts, judge.найти_в_истории = real_texts, real_history


def main() -> int:
    judge = load(JUDGE)
    os.environ.update(host_isolated_env())
    failures = 0

    def case(ok: bool, text: str) -> None:
        nonlocal failures
        failures += not ok
        print(f"  {'ок   ' if ok else 'ПЛОХО'} {text}")

    def judged(build: Path) -> list:
        return judge.найти_в_дереве(build, SAMPLES) + judge.найти_карточки_в_дереве(build, CARDS)

    with tempfile.TemporaryDirectory(prefix="proba-tree-one-pass-") as tmp:
        clean = Path(tmp) / "чистая"
        clean.mkdir()
        (clean / "a.txt").write_text("обычная строка с точкой a.b\n" * CLEAN_LINES, encoding="utf-8")
        plain = judge.совпадение, judge.образец_карточек
        judge.совпадение = lambda *a: CountedPattern(plain[0](*a))
        judge.образец_карточек = lambda *a: CountedPattern(plain[1](*a))
        try:
            found = judged(clean)
        finally:
            judge.совпадение, judge.образец_карточек = plain
        case(found == [] and CountedPattern.calls < CLEAN_LINES,
             f"БОЛЬНОЙ СЛУЧАЙ: чистые строки узорами не судятся: зовов {CountedPattern.calls} "
             f"на {CLEAN_LINES} строк")

        build = Path(tmp) / "сборка"
        for name, (text, _) in PLANTED.items():
            (build / name).parent.mkdir(parents=True, exist_ok=True)
            (build / name).write_text(text, encoding="utf-8")
        found, expected = judged(build), reference(build)
        case(found == expected, f"находки равны прежнему способу: {len(found)} против {len(expected)}"
             + ("" if found == expected else f"; нет {sorted(set(expected) - set(found))[:4]}, "
                                             f"лишние {sorted(set(found) - set(expected))[:4]}"))
        for name, (_, lines) in PLANTED.items():
            got = [f.removeprefix(f"{name}:") for f in found if f.startswith(f"{name}:")]
            case(got == lines, f"след «{name}»: ждём {lines}, назвал {got}")

        repo = Path(tmp) / "история"
        repo.mkdir()
        git = git_with(config=("user.name=t", "user.email=t@t"))
        git(repo, "init", "-q", "-b", "master")
        (repo / "неизменный.txt").write_text("чат 987654321\n", encoding="utf-8")
        for n in range(4):
            (repo / "меняется.txt").write_text(f"{n}\n", encoding="utf-8")
            git(repo, "add", "-A")
            git(repo, "commit", "-qm", f"к{n}")
        named, real_git = [], judge._git

        def spy(where, *args, **kw):
            if "grep" in args:
                named.extend(a for a in args if ":" in a)
            return real_git(where, *args, **kw)

        judge._git = spy
        try:
            found = judge.найти_в_истории(repo, SAMPLES)
        finally:
            judge._git = real_git
        case(len(named) == 5, f"БОЛЬНОЙ СЛУЧАЙ: версия файла в истории читается один раз: "
                              f"названо версий {len(named)}, ждём 5 (1 неизменная и 4 разных)")
        case(sum("неизменный.txt: образец=TG_CHAT_ID" in f for f in found) == 4,
             f"след в неизменном файле назван в каждом из 4 коммитов: {len(found)}")

        # TimeoutExpired несёт всю команду, а в ней значения паспорта: трассировка ушла бы в журнал.
        try:
            judge._git(repo, "grep", "-e", "987654321", предел=0.0001)
            told = "предел не сработал"
        except Exception as error:   # noqa: BLE001 — судится вид отказа
            told = f"{type(error).__name__}: {error}"
        case(told.startswith("ОтказGit") and "987654321" not in told,
             f"предел времени git — «судить нечем» без значений образцов: {told.split(':')[0]}")

        if len(inspect.signature(judge.проверить).parameters) == 5:
            memory_cases(judge, case, Path(tmp))
        else:
            case(False, "БОЛЬНОЙ СЛУЧАЙ: второй суд хода судит всё дерево и всю историю заново")

    print(f"ПРОБА ПРОВАЛЕНА: неудач {failures}" if failures else "ПРОБА ПРОЙДЕНА")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
