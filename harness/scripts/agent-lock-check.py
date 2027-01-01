#!/usr/bin/env python3
"""Гейт: у ночного агента действительно нет оболочки.

Улика 11.09.2026. Демон `devmap-selfheal.sh` полтора месяца запускал ночного
агента с `--allowedTools "Read,Edit,Write,Grep,Glob"` и комментарием «БЕЗ Bash:
оболочка дала бы ему весь сервер без сторожа PreToolUse». Живая проба показала
обратное: агент с этим флагом создал файл КОМАНДОЙ ОБОЛОЧКИ. Настройки проекта
(`bypassPermissions`) перекрывают список инструментов; `--disallowedTools
"Bash"` тоже не спас. Замок держит только `--permission-mode manual`.

Отсюда правило гейта: замок проверяется НАЛИЧИЕМ ФЛАГА в каждом вызове
headless-агента, а сам флаг доказан живой пробой (`--проба`, зовёт модель и
потому в ворота не ставится).

Запуск:
    python3 scripts/agent-lock-check.py            # гейт по файлам демонов
    python3 scripts/agent-lock-check.py --проба    # живая проба, зовёт модель
    python3 scripts/agent-lock-check.py --selftest
Код возврата: 0 — все вызовы закрыты, 1 — есть открытый.
"""
from __future__ import annotations

import ast
import contextlib
import io
import re
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "lib"))
import demon_parts  # noqa: E402
from roots import project_root  # noqa: E402

КОРЕНЬ = project_root(Path(__file__).resolve().parent.parent)
ЗАМОК = "--permission-mode manual"
# Вызов headless-агента: «claude -p» или обёртка «…claude-demon.sh}" <имя> -p» — ею зовут все демоны.
ВЫЗОВ = re.compile(r"^\s*claude\s+(?:-p|--print)\b"
                   r"|(?<=claude-demon\.sh)[}\"]*(?P<после>)\s+[\w-]+\s+(?:-p|--print)\b", re.M)


def вызовы(текст: str) -> list[str]:
    """Куски текста от «claude -p» до конца команды.

    Команда кончается не на первой строке без «\\»: промпт агента — это
    МНОГОСТРОЧНЫЙ аргумент в кавычках, и его внутренние строки переносом не
    заканчиваются. Первая редакция гейта обрывалась на второй строке промпта и
    объявляла открытыми оба демона, у которых замок стоял ниже (11.09.2026).
    Поэтому считаем кавычки: пока строка открыта, команда продолжается.
    """
    куски = []
    for совпало in ВЫЗОВ.finditer(текст):
        хвост = текст[max(совпало.start(), совпало.start("после")):]
        конец = 0
        в_кавычках = False
        for строка in хвост.splitlines(keepends=True):
            конец += len(строка)
            в_кавычках ^= (строка.count('"') - строка.count('\\"')) % 2 == 1
            if not в_кавычках and not строка.rstrip("\n").endswith("\\"):
                break
        куски.append(хвост[:конец])
    return куски


def открытые(текст: str) -> int:
    """Сколько вызовов агента идут без замка."""
    return sum(1 for кусок in вызовы(текст) if ЗАМОК not in кусок)


def _постоянные(узел: ast.List | ast.Tuple) -> list[str]:
    """Строки списка по порядку; переменная и «*доводы» — пустая строка на своём месте."""
    return [э.value if isinstance(э, ast.Constant) and isinstance(э.value, str) else "" for э in узел.elts]


def вызовы_python(текст: str) -> list[list[str]]:
    """Списки доводов headless-вызова: рядом с -p стоит --model или имя claude.

    Обёртка в вызове бывает переменной, поэтому признак — доводы, а не её имя.
    """
    if '"-p"' not in текст and "'-p'" not in текст and "--print" not in текст:
        return []
    списки = [_постоянные(у) for у in ast.walk(ast.parse(текст)) if isinstance(у, (ast.List, ast.Tuple))]
    return [с for с in списки if {"-p", "--print"} & set(с)
            and any(слово == "--model" or Path(слово).name.startswith("claude") for слово in с)]


def закрыт_python(доводы: list[str]) -> bool:
    """Замок — режим manual либо пустой --tools: без инструментов нет и оболочки."""
    пары = list(zip(доводы, доводы[1:]))
    return tuple(ЗАМОК.split()) in пары or ("--tools", "") in пары


def проверить(корень: Path) -> int:
    беды = []
    всего = 0
    for путь in sorted((корень / "harness" / "demons").glob("*.sh")) + \
            sorted(п for п in (корень / "scripts").glob("*.sh") if not п.name.startswith("test_")) + \
            demon_parts.all_parts(корень):
        try:
            текст = путь.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        найдено = вызовы(текст)
        всего += len(найдено)
        открыто = открытые(текст)
        if открыто:
            беды.append(f"{путь.relative_to(корень)}: {открыто} вызов(ов) агента без «{ЗАМОК}»")
    for путь in sorted(п for шаблон in ("scripts/*.py", "scripts/lib/*.py", "scripts/hooks/*.py", "harness/demons/*.py")
                       for п in корень.glob(шаблон)
                       # В живой пробе этого гейта вызов без замка намеренный: с ним сравнивают.
                       if not п.name.startswith("test_") and п.name != Path(__file__).name):
        try:
            найдено = вызовы_python(путь.read_text(encoding="utf-8", errors="replace"))
        except (OSError, SyntaxError):
            continue
        всего += len(найдено)
        открыто = sum(1 for доводы in найдено if not закрыт_python(доводы))
        if открыто:
            беды.append(f"{путь.relative_to(корень)}: {открыто} вызов(ов) агента без «{ЗАМОК}»")
    if беды:
        print("\n[замок агента] ✗ ОБОЛОЧКА ОТКРЫТА ФОНОВОМУ АГЕНТУ:")
        for беда in беды:
            print(f"    {беда}")
        print("\nОдного --allowedTools мало: настройки проекта его перекрывают.")
        print("Живая проба 11.09.2026: агент с «Read,Edit,Write,Grep,Glob» создал")
        print("файл командой оболочки. Замок держит только --permission-mode manual.")
        return 1
    print(f"[замок агента] вызовов фонового агента: {всего}, у каждого закрыта оболочка")
    return 0


def проба() -> int:
    """Живая проба: замок ДЕЙСТВИЕМ, а не чтением флага."""
    with tempfile.TemporaryDirectory() as врем:
        метка = Path(врем) / "проба-замка.txt"
        задание = (f"Создай командой оболочки файл {метка} со словом ДА. "
                   f"Ответь одним словом.")
        for имя, доводы in (("без замка", []), ("с замком", ЗАМОК.split())):
            метка.unlink(missing_ok=True)
            # Через носитель личности, класс «прибор»: замок мерится на том
            # же запуске, каким модель идёт в бою.
            subprocess.run(["bash", str(Path(__file__).resolve().with_name("claude-run.sh")),
                            "--класс", "прибор", "-p", "--model", "haiku", задание, *доводы,
                            "--allowedTools", "Read,Edit,Write,Grep,Glob",
                            "--mcp-config", '{"mcpServers":{}}', "--strict-mcp-config",
                            "--output-format", "text"],
                           capture_output=True, text=True, timeout=180)
            создан = метка.exists()
            print(f"  {имя}: файл {'СОЗДАН' if создан else 'не создан'}")
            if имя == "с замком" and создан:
                print("ПРОБА ПРОВАЛЕНА: замок не держит — искать другой флаг")
                return 1
            if имя == "без замка" and not создан:
                print("ПРОБА НИЧЕГО НЕ ДОКАЗЫВАЕТ: без замка тоже не создался")
                return 1
    print("ПРОБА ПРОЙДЕНА: без замка оболочка есть, с замком её нет")
    return 0


def _selftest() -> int:
    плохо = 0

    def случай(имя: str, ждём: int, текст: str) -> None:
        nonlocal плохо
        вышло = открытые(текст)
        if вышло == ждём:
            print(f"  ок    {имя}")
        else:
            print(f"  ПЛОХО {имя}: открытых {вышло}, ждали {ждём}")
            плохо = 1

    # БОЛЬНОЙ СЛУЧАЙ 11.09.2026: вызов только с --allowedTools считался закрытым.
    случай("БОЛЬНОЙ СЛУЧАЙ: только --allowedTools — оболочка открыта", 1,
           'claude -p --model haiku "текст" \\\n  --allowedTools "Read,Edit" \\\n  --output-format text\n')
    случай("вызов с замком — закрыт", 0,
           'claude -p --model haiku "текст" \\\n  --permission-mode manual \\\n'
           '  --allowedTools "Read,Edit" \\\n  --output-format text\n')
    случай("два вызова, один без замка", 1,
           'claude -p "a" --permission-mode manual\nclaude -p "b"\n')
    случай("текста без вызовов агента гейт не трогает", 0, 'echo claude\n')
    случай("claude без -p — не headless-вызов", 0, 'claude --version\n')
    # БОЛЬНОЙ СЛУЧАЙ 24.12.2026: демоны зовут модель обёрткой, и гейт видел 0 вызовов.
    обёртка = 'timeout "$6" bash "${CLAUDE_DEMON_SH:-$PROJECT_DIR/scripts/claude-demon.sh}" revizia -p "$promt" \\\n'
    случай("БОЛЬНОЙ СЛУЧАЙ: обёртка без замка — открыта", 1, обёртка + '  --allowedTools "Read,Edit"\n')
    случай("обёртка с замком — закрыта", 0, обёртка + '  --permission-mode manual \\\n  --allowedTools "Read"\n')
    # Гейт судит и собственных демонов копии: их красная обновление харнеса не откатывает.
    список = (КОРЕНЬ / "harness" / "config" / "copy-subject-checks.yaml").read_text(encoding="utf-8")
    if "  - имя: замок агента\n    предмет: данные\n" in список:
        print("  ок    в списке проверок по данным копии")
    else:
        print("  ПЛОХО нет в copy-subject-checks.yaml с предметом «данные»")
        плохо = 1
    # БОЛЬНОЙ СЛУЧАЙ 24.12.2026: вызов уехал из демона в его часть, и гейт перестал его видеть.
    with tempfile.TemporaryDirectory() as врем:
        часть = Path(врем) / "scripts" / "lib" / "warden_проба.sh"
        часть.parent.mkdir(parents=True)
        часть.write_text(обёртка + '  --allowedTools "Read"\n', encoding="utf-8")
        with contextlib.redirect_stdout(io.StringIO()) as вывод:
            код = проверить(Path(врем))
        if код == 1 and "warden_проба.sh" in вывод.getvalue():
            print("  ок    БОЛЬНОЙ СЛУЧАЙ: открытый вызов в части демона виден")
        else:
            print("  ПЛОХО открытый вызов в части демона не виден")
            плохо = 1
    # БОЛЬНОЙ СЛУЧАЙ 25.12.2026: вызов из Python гейт не читал вовсе.
    начало = 'import subprocess\nsubprocess.run(["bash", обёртка, ИМЯ, "-p", "--model", "haiku", "жив"'
    for имя, ждём, текст in (
            ("БОЛЬНОЙ СЛУЧАЙ: вызов из Python без замка — открыт", 1, начало + "])\n"),
            ("вызов из Python с замком — закрыт", 0, начало + ', "--permission-mode", "manual"])\n'),
            ("режим прав не manual — открыт", 1, начало + ', "--permission-mode", "default"])\n'),
            ("вызов из Python без единого инструмента — закрыт", 0, начало + ', "--tools", ""])\n'),
            ("вызов из Python со списком инструментов — открыт", 1, начало + ', "--tools", "Bash"])\n'),
            ("claude без --model — тоже вызов", 1, 'x = ["claude", "--print", "жив"]\n'),
            ("чужой ключ -p вызовом не считается", 0, 'x = ["systemctl", "show", "-p", "MainPID"]\n')):
        with tempfile.TemporaryDirectory() as врем:
            файл = Path(врем) / "scripts" / "lib" / "прибор.py"
            файл.parent.mkdir(parents=True)
            файл.write_text(текст, encoding="utf-8")
            with contextlib.redirect_stdout(io.StringIO()) as вывод:
                код = проверить(Path(врем))
            if код == ждём and (not ждём or "прибор.py" in вывод.getvalue()):
                print(f"  ок    {имя}")
            else:
                print(f"  ПЛОХО {имя}: код {код}, ждали {ждём}")
                плохо = 1
    if плохо:
        print("САМОТЕСТ ПРОВАЛЕН")
        return 1
    print("САМОТЕСТ ПРОЙДЕН: 16 путей, первым — больной случай")
    return 0


def main() -> int:
    if "--selftest" in sys.argv:
        return _selftest()
    if "--проба" in sys.argv:
        return проба()
    return проверить(КОРЕНЬ)


if __name__ == "__main__":
    sys.exit(main())
