#!/usr/bin/env python3
"""Гейт: у одной формы — один судья. Копия формы в другом файле — красный.

СЛУЧАЙ (Ф2 ревизии харнеса, §4.3, 28.09.2026). Пять форм жили двумя копиями:
отрицание владельца и граница слова в его сообщении (`deploy_guard.py` и
`spec_approval.py`), имя записи памяти, не-латиница в имени файла, источник
задачи `inbox:<метка>`, заголовок релизного коммита. Копии совпадали дословно —
и это худший вид дубля: он выглядит согласованным, пока кто-нибудь не поправит
ОДНУ из них. С отрицанием цена прямая: добавленное в один список слово «не
сейчас» второй механизм не увидит и засчитает сообщение согласием на выкат.

Судим не «похожесть кода», а КОНКРЕТНЫЕ литералы: их перечисляет сам общий
судья (`ОХРАНЯЕМЫЕ_ЛИТЕРАЛЫ` в `scripts/lib/patterns.py`), потому что список
форм — его дело, а не знание гейта о чужом файле.

Так же судится обёртка git в пробах: функция с *доводами, которая зовёт git сама, —
копия общего стенда (scripts/lib/stand.py) под любым именем. Своя остаётся, если
комментарий прямо над ней называет stand.py и говорит, чем он не подошёл.

    python3 scripts/check-one-judge.py
    python3 scripts/check-one-judge.py --selftest
Код возврата: 0 — у каждой формы один судья, 1 — копия найдена, 77 — обёртка git
только в собственных пробах копии харнеса.
"""
from __future__ import annotations

import ast
import contextlib
import io
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "lib"))
from roots import project_root  # noqa: E402

КОРЕНЬ = project_root(Path(__file__).resolve().parent.parent)
import config                                     # noqa: E402
import layout_manifest                            # noqa: E402
import patterns as формы                          # noqa: E402

# Судье литералы положены, и гейту — в его собственном самотесте (там они
# образцы больного случая, а не вторая реализация). Список форм гейт не держит:
# он читает его из данных модуля-судьи.
СВОИ = ("scripts/lib/patterns.py", "scripts/check-one-judge.py")
# Жёлтый код ворот (scripts/lib/gates_check.sh): находка видна, обновление не откатывает.
YELLOW = 77
ОСМАТРИВАЕМ = ("scripts", "harness/demons", "harness/panel")


def файлы(корень: Path) -> list[Path]:
    итог = []
    for каталог in ОСМАТРИВАЕМ:
        основа = корень / каталог
        if not основа.is_dir():
            continue
        итог += [п for п in основа.rglob("*")
                 if п.suffix in (".py", ".sh") and "__pycache__" not in п.parts]
    return sorted(итог)


def копии(корень: Path = КОРЕНЬ,
          литералы: dict[str, str] | None = None) -> list[tuple[str, str, str]]:
    """[(файл, имя формы, литерал)] — где форма написана второй раз."""
    литералы = литералы if литералы is not None else формы.ОХРАНЯЕМЫЕ_ЛИТЕРАЛЫ
    найдено = []
    for путь in файлы(корень):
        свой = str(путь.relative_to(корень))
        if свой in СВОИ:
            continue
        try:
            текст = путь.read_text(encoding="utf-8", errors="replace")
        except OSError:
            # «Не прочли» и «чисто» — разные ответы: закрытый файл не должен
            # выглядеть отсутствием копии ([[unreadable-source-turns-check-green]]).
            найдено.append((свой, "файл не прочитан", ""))
            continue
        for имя, литерал in литералы.items():
            if литерал and литерал in текст:
                найдено.append((свой, имя, литерал))
    return найдено


def may_wrap_git(text: str) -> bool:
    """Дешёвый отсев: разбор всех проб стоит воротам полминуты, а обёртка пишет имя *доводов рядом с "git"."""
    varargs = set(re.findall(r"\*(\w+)", text))
    return bool(varargs) and bool(re.search(
        r"""[\[(]\s*["']git["'][\s\S]{0,400}?(?:\*|list\(|\+ *)(?:%s)\b""" % "|".join(varargs), text))


def calls_git_with(node: ast.AST, vararg: str) -> bool:
    """Собирает ли узел команду ["git", …] с доводами *vararg."""
    for part in ast.walk(node):
        if not isinstance(part, (ast.List, ast.Tuple, ast.BinOp)):
            continue
        head = part.left if isinstance(part, ast.BinOp) else part
        if (isinstance(head, (ast.List, ast.Tuple)) and head.elts
                and isinstance(head.elts[0], ast.Constant) and head.elts[0].value == "git"
                and any(isinstance(name, ast.Name) and name.id == vararg for name in ast.walk(part))):
            return True
    return False


def comment_above(lines: list[str], lineno: int) -> str:
    start = lineno - 1
    while start and lines[start - 1].lstrip().startswith("#"):
        start -= 1
    return "\n".join(lines[start:lineno - 1])


def git_wrappers(root: Path = КОРЕНЬ) -> tuple[int, list[str]]:
    """(сколько проб прочитано, места обёрток git без названной причины)."""
    probes = [path for path in файлы(root) if path.name.startswith("test_") and path.suffix == ".py"]
    found = []
    for path in probes:
        text = path.read_text(encoding="utf-8")
        if not may_wrap_git(text):
            continue
        lines = text.split("\n")
        for node in ast.walk(ast.parse(text)):
            signature = getattr(node, "args", None)  # def, async def и lambda; у вызова args — список
            if (isinstance(signature, ast.arguments) and signature.vararg
                    and calls_git_with(node, signature.vararg.arg)
                    and "stand.py" not in comment_above(lines, node.lineno)):
                found.append(f"{path.relative_to(root)}:{node.lineno}")
    return len(probes), found


def проверить(корень: Path = КОРЕНЬ, dev: bool | None = None) -> int:
    """Красный — находка в файле харнеса; обёртка git только в собственных пробах копии — жёлтый:
    файл вне описи раскладки — её продукт, новое правило обновления его краснить не вправе."""
    probes, places = git_wrappers(корень)
    if dev is None:
        dev = config.конфиг(config.путь_harness_conf()).get("HARNESS_DEV_GATES") == "1"
    laid = None if dev else layout_manifest.laid_paths(корень)
    wrappers = [place for place in places if laid is None or place.rpartition(":")[0] in laid]
    copy_own = [place for place in places if place not in wrappers]
    if copy_own:
        print(f"[один судья] своя обёртка git в пробах копии (их нет в описи раскладки): {len(copy_own)} — "
              "чинить копии, обновление харнеса они не откатывают")
        for place in copy_own:
            print(f"  ! {place}")
    if wrappers or not probes:
        print(f"[один судья] СВОЯ ОБЁРТКА GIT: {len(wrappers)}, проб прочитано {probes}")
        for place in wrappers:
            print(f"  ✗ {place}")
        print("  Общая — git, git_with, git_run_with из scripts/lib/stand.py; не подходит — "
              "комментарий над своей: чем не подошёл stand.py.")
        return 1
    найдено = копии(корень)
    if найдено:
        print(f"[один судья] КОПИЯ ФОРМЫ: {len(найдено)}")
        for файл, имя, литерал in найдено:
            print(f"  ✗ {файл}: {имя} — {литерал[:60]!r}")
        print("  Формы живут в scripts/lib/patterns.py: импортируй оттуда, "
              "иначе правка одной копии разойдётся с другой.")
        return 1
    if copy_own:
        return YELLOW
    print(f"[один судья] чисто: {len(формы.ОХРАНЯЕМЫЕ_ЛИТЕРАЛЫ)} форм — "
          f"по одному судье у каждой; проб {probes}, своих обёрток git без причины нет")
    return 0


def самотест() -> int:
    import tempfile
    путей = неудач = 0

    def проба(имя: str, ждём, факт):
        nonlocal путей, неудач
        путей += 1
        if факт == ждём:
            print(f"  ок    {имя}")
        else:
            неудач += 1
            print(f"  ПЛОХО {имя}: ждали «{ждём}», вышло «{факт}»")

    with tempfile.TemporaryDirectory() as врем:
        стенд = Path(врем)
        (стенд / "scripts" / "lib").mkdir(parents=True)
        (стенд / "scripts" / "lib" / "patterns.py").write_text(
            'ФОРМА = "inbox:([0-9.]+)"\n', encoding="utf-8")
        # БОЛЬНОЙ СЛУЧАЙ: механизм написал форму у себя вместо импорта.
        (стенд / "scripts" / "свой-разбор.py").write_text(
            'import re\nМОЁ = re.compile(r"inbox:([0-9.]+)")\n', encoding="utf-8")
        свои = {"источник задачи": "inbox:([0-9.]+)"}
        найдено = копии(стенд, свои)
        проба("БОЛЬНОЙ СЛУЧАЙ: копия формы названа с файлом",
              [("scripts/свой-разбор.py", "источник задачи")],
              [(ф, и) for ф, и, _ in найдено])
        # Судье своя форма позволена.
        проба("судья не считается копией себя", 0,
              len([ф for ф, _, _ in найдено if ф == "scripts/lib/patterns.py"]))
        # Импорт вместо копии — чисто.
        (стенд / "scripts" / "свой-разбор.py").write_text(
            "import patterns as формы\nМОЁ = формы.ФОРМА\n", encoding="utf-8")
        проба("импорт вместо копии — чисто", [], копии(стенд, свои))
        # Пустой литерал не ищется: иначе он совпал бы с каждым файлом.
        проба("пустая форма никого не красит", [], копии(стенд, {"пусто": ""}))
        # БОЛЬНОЙ СЛУЧАЙ: форма согласия, написанная в оболочке, — граница слова
        # (в двух записях: внутри '' и внутри "" с экраном), вид «выкат» и признак
        # отправки. Судится ДАННЫМИ судьи: форма, которую он не охраняет, вернётся.
        for образец in ("""grep -qE '[ ,.;:!?()"-]да'""",
                        'grep -qE "[ ,.;:!?()\\"-]${o}"',
                        'case "$l" in *выкат*) K=deploy ;; esac',
                        "grep -qE 'гит|git|пуш|push|отправ'"):
            (стенд / "scripts" / "свой-разбор.py").write_text(образец + "\n", encoding="utf-8")
            проба(f"БОЛЬНОЙ СЛУЧАЙ: судья охраняет форму диспетчера {образец!r}", True,
                  bool(копии(стенд)))

        probe = стенд / "scripts" / "test_стенд.py"
        wrapper = ('def любое(where, *rest):\n'
                   '    return subprocess.run(["git", "-C", where, *rest])\n')
        judged = {}
        for name, text in {
                "копия": wrapper,
                "сложением": 'def g(*rest):\n    return run(["git"] + list(rest))\n',
                "скобки в подписи": 'def g(r, c=(), *rest):\n    return run(["git", "-C", r, *rest])\n',
                "async": 'async def g(*rest):\n    return await run(["git", *rest])\n',
                "lambda": 'g = lambda *rest: run(["git", *rest])\n',
                "с причиной": "# Не stand.py: отказ нужен как AssertionError.\n" + wrapper,
                "причина без stand.py": "# Своя.\n" + wrapper,
                "разовый вызов": 'def once(where):\n    run(["git", "-C", where, "init"])\n',
        }.items():
            probe.write_text(text, encoding="utf-8")
            judged[name] = len(git_wrappers(стенд)[1])
        проба("БОЛЬНОЙ СЛУЧАЙ: обёртка git под любым именем названа, с причиной — нет",
              {"копия": 1, "сложением": 1, "скобки в подписи": 1, "async": 1, "lambda": 1,
               "с причиной": 0, "причина без stand.py": 1, "разовый вызов": 0}, judged)

    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        (root / "scripts").mkdir()
        laid, own = root / "scripts" / "test_laid.py", root / "scripts" / "test_own_product.py"
        laid.write_text("", encoding="utf-8")
        own.write_text(wrapper, encoding="utf-8")
        manifest = root / layout_manifest.MANIFEST_NAME
        manifest.write_text(f"# layout-manifest 2\n# пакет -\n{'0' * 40}\tscripts\tscripts/test_laid.py\n# оставлено\n",
                            encoding="utf-8")

        def verdict(dev: bool) -> tuple[int, bool]:
            with contextlib.redirect_stdout(io.StringIO()) as said:
                code = проверить(root, dev=dev)
            return code, "scripts/test_own_product.py:1" in said.getvalue()

        проба("БОЛЬНОЙ СЛУЧАЙ: своя проба копии — жёлтый, место названо", (YELLOW, True), verdict(dev=False))
        проба("установка разработки: та же проба — красный", (1, True), verdict(dev=True))
        laid.write_text(wrapper, encoding="utf-8")
        проба("копия: обёртка в пробе харнеса — красный, своя тоже названа", (1, True), verdict(dev=False))
        laid.write_text("", encoding="utf-8")
        manifest.unlink()
        проба("копия без описи: чей файл, не знать — красный", (1, True), verdict(dev=False))

    print(f"SELFTEST: {'зелёный' if not неудач else 'КРАСНЫЙ'} ({путей} путей; "
          "больной первый — «форма написана второй раз»)")
    return 1 if неудач else 0


if __name__ == "__main__":
    sys.exit(самотест() if "--selftest" in sys.argv else проверить())
