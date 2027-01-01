#!/usr/bin/env python3
"""Проба входа сторожа команд на копии scripts/ в своём каталоге. Судит команду хука из настроек целиком.

  обязательные слова: у каждой отложенной регулярки сторожа совпадение невозможно без одного из её
    слов — по дереву самой регулярки, а не по примерам: лишнее слово молча сняло бы запрет;
  цена: на безобидной команде не собирается ни одна отложенная регулярка;
  тот же суд: вердикты и тексты хука и прямого запуска сторожа равны;
  сломан или завис сторож, его библиотека или вход: Bash — отказ с порядком починки, Read файлов
    сторожа открыт, прочий закрыт; после записи целого файла команда проходит;
  срок суда: его задаёт команда хука, и по нему сторож судит по словам; число не разобралось — отказ;
  собранный код: вход не читает и не пишет .pyc сторожа, подложенный запрета не снимает;
  настройки: оба хука сторожа несут onFailure: block, сроки суда, входа и хука вложены с запасом.

Двери мутаций: GUARD_ENTRY_UNDER_TEST, GUARD_REPAIR_UNDER_TEST, GUARD_BASH_UNDER_TEST — копии файлов.
Итог: «итог: N случаев, плохо M», код 0/1.
"""
import atexit
import hashlib
import importlib.util
import json
import os
import py_compile
import re
import re._constants as ops
import re._parser as parser
import shutil
import struct
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "lib"))
import stand  # noqa: E402

HERE = Path(__file__).resolve().parent
SETTINGS = next(p for p in (HERE.parent.parent / ".claude" / "settings.json", HERE / "project-settings.json",
                            HERE.parent.parent / "hooks" / "project-settings.json") if p.is_file())
PARTS = {name: Path(os.environ.get(door) or HERE / name) for name, door in (
    ("guard_entry.py", "GUARD_ENTRY_UNDER_TEST"), ("guard_repair.py", "GUARD_REPAIR_UNDER_TEST"),
    ("guard_bash.py", "GUARD_BASH_UNDER_TEST"))}
STEPS = ("Read", "Edit", "Write", "без Bash", "повтори команду", "не спрашивая", "обновление харнеса")
YARD = Path(tempfile.mkdtemp(prefix="guard-entry-"))
atexit.register(shutil.rmtree, YARD, ignore_errors=True)
# Настройки — стенда: PROTECTED_* и свои запреты копии меняли бы вердикт обычных команд.
os.environ.pop("HARNESS_CONF", None)
os.environ.pop("HARNESS_COPY_LAYER_DIR", None)
os.environ["HARNESS_HOME"] = str(YARD)
HOOKS, LIB, LOGS = YARD / "scripts" / "hooks", YARD / "scripts" / "lib", YARD / "log"
# Сроки здесь не судятся: под нагрузкой они подменяли бы вердикт. Их судят случай «срок» пробы
# сторожа и зависший вход ниже.
PATIENCE = 300
checked = failed = 0


def check(name: str, ok: bool, details: str = "") -> None:
    global checked, failed
    checked += 1
    failed += not ok
    print(f"  ок    {name}" if ok else f"  ПЛОХО {name} — {details[:500]}")


def call(tool: str, **tool_input) -> str:
    return json.dumps({"tool_name": tool, "session_id": "proba", "cwd": "/tmp", "tool_input": tool_input})


def run(command: list, payload: str) -> tuple[int, str]:
    env = {**os.environ, "HARNESS_GUARD_NOLOG": "1", "HARNESS_INSTALL_CONF": str(YARD / "install.conf"),
           "CLAUDE_PROJECT_DIR": str(YARD)}
    env.pop("PYTHONDONTWRITEBYTECODE", None)    # с ней проверки «не пишет .pyc» зелены всегда
    done = subprocess.run(command, input=payload, capture_output=True, text=True, env=env, timeout=PATIENCE, cwd="/tmp")
    return done.returncode, done.stderr


def patient(pattern: str, value: str, text: str) -> str:
    changed, count = re.subn(pattern, value, text)
    if count != 1:
        raise SystemExit(f"срок «{pattern}» найден {count} раз, ждали один")
    return changed


def requires(tree, words: tuple) -> bool:
    """Любое совпадение этого куска регулярки содержит одно из слов."""
    literal: list = []
    for op, value in [*tree, (None, None)]:
        if op is ops.LITERAL:
            literal.append((op, value))
            continue
        if any(word in "".join(chr(code) for _, code in literal) for word in words):
            return True
        before, literal = literal, []
        if op is ops.SUBPATTERN and requires(value[3], words):
            return True
        if op in (ops.MAX_REPEAT, ops.MIN_REPEAT) and value[0] and requires(value[2], words):
            return True
        # Общее начало ветвей разбор выносит вперёд: «pgrep|pkill» — это «p», затем «grep|kill».
        if op is ops.BRANCH and all(requires([*before, *branch], words) for branch in value[1]):
            return True
    return False


def judge_words() -> None:
    print("— обязательные слова отложенных регулярок")
    check("судья слов видит необязательное", not requires(parser.parse(r"a(?:push)?|b"), ("push",))
          and not requires(parser.parse(r"(?:push|pull)x"), ("push",)) and requires(parser.parse(r"\s+(?:a|b)push\b"), ("push",)))
    spec = importlib.util.spec_from_file_location("guard_under_test", HOOKS / "guard_bash.py")
    guard = importlib.util.module_from_spec(spec)
    os.environ["HARNESS_INSTALL_CONF"] = str(YARD / "install.conf")
    os.environ["HARNESS_GUARD_NOLOG"] = "1"
    spec.loader.exec_module(guard)
    lazy = {name: value for name, value in vars(guard).items() if isinstance(value, guard.LazyPattern)}
    check("отложенных регулярок не меньше 25", len(lazy) >= 25, str(len(lazy)))
    for name, value in lazy.items():
        # Общий префикс команды слова не требует и только раздувал бы разбор вариантов.
        check(f"{name}: без слов {value.words} не совпадает",
              not value.flags & re.IGNORECASE and requires(parser.parse(value.pattern, value.flags), value.words))
    guard.check("echo привет")
    built = [name for name, value in lazy.items() if value._compiled]
    check("безобидная команда не собирает ни одной", not built, str(built))
    eager = [name for name, value in vars(guard).items() if isinstance(value, re.Pattern) and len(value.pattern) > 3000]
    check("длинных регулярок, собранных при запуске, нет", not eager, str(eager))


def main() -> int:
    HOOKS.mkdir(parents=True)
    LOGS.mkdir()
    (YARD / "install.conf").write_text(f'LOG_DIR="{LOGS}"\n', encoding="utf-8")
    shutil.copytree(HERE.parent / "lib", LIB, ignore=shutil.ignore_patterns("__pycache__"))
    for name, source in PARTS.items():
        if source.is_file():
            shutil.copy(source, HOOKS / name)
    data = json.loads(SETTINGS.read_text(encoding="utf-8"))
    hooks = [hook for group in data["hooks"]["PreToolUse"] for hook in group["hooks"] if "guard_bash.py" in hook["command"]]
    print("— настройки хуков")
    check("сторож стоит на двух matcher одной командой", len(hooks) == 2 and len({h["command"] for h in hooks}) == 1, str(hooks))
    check("оба несут onFailure: block", all(h.get("onFailure") == "block" for h in hooks), str(hooks))
    limits = re.search(r"\btimeout (\d+) .*/guard_bash\.py (\d+);", hooks[0]["command"])
    outer, inner = map(int, limits.groups()) if limits else (0, 0)
    check("срок входа короче предела каждого хука на 3 с", bool(outer) and all(outer + 3 <= h["timeout"] for h in hooks), str(hooks))
    # Суд по словам и запись отказа идут уже после срока суда: тем же голодным процессом.
    check("срок суда короче срока входа на 5 с", bool(inner) and inner + 5 <= outer, str(limits))
    # 27.12 при очереди до 83 задач на 8 ядрах вход получал 5–10 % ядра, а нужно ему 1,2 с процессора.
    check("срок суда не меньше 24 с: вход доживает до суда и на 5 % ядра", inner >= 24, str(limits))
    slow = patient(r"\btimeout \d+ ", f"timeout {PATIENCE} ", hooks[0]["command"])
    hook, guard = ["sh", "-c", re.sub(r"(/guard_bash\.py) \d+;", rf"\1 {PATIENCE};", slow)], HOOKS / "guard_bash.py"
    guard.write_text(patient(r"(?m)^СРОК_СУДА_СЕК = \d+$", f"СРОК_СУДА_СЕК = {PATIENCE}",
                             guard.read_text(encoding="utf-8")), encoding="utf-8")

    print("— тот же суд")
    for command in ("echo привет", "docker compose restart api", "LC_ALL=C dropdb prod", "git status",
                    "sudo -u root docker compose restart api", "docker rmi app:previous", "claude mcp add x",
                    "rm -rf /opt/app/data", "ls /opt/app/data", "printf '%s\\n' \"a\\\\b\" 'c d'"):
        direct, through = (run(c, call("Bash", command=command)) for c in ([sys.executable, str(guard)], hook))
        check(f"вердикт прежний ({direct[0]}): {command}", direct == through, f"{direct} против {through}")

    # Равенство вердиктов не говорит, каким он обязан быть: правила окружения судятся и по коду.
    for want, command in ((2, "docker exec app env"), (2, "docker inspect app"), (2, "podman exec app printenv API_KEY"),
                          (2, "docker-compose exec api env"), (2, "cat /proc/1/environ"), (2, 'echo "$(docker exec app env)"'),
                          (2, "docker ps -q | xargs docker inspect"), (2, "docker compose config"), (2, "docker compose run --rm api env"),
                          (0, "docker inspect app &>/dev/null"), (0, "docker compose config --services"),
                          (0, "docker exec app env | cut -d= -f1"), (0, "docker inspect -f '{{.State.Status}}' app")):
        got, said = run(hook, call("Bash", command=command))
        check(f"окружение через вход: {command} — код {want}", got == want, f"код {got}: {said}")

    print("— срок суда из команды хука")
    for name, term, command, want, word in (
            ("вышел: необратимое — отказ по словам", "0", "dropdb prod", 42, "не успел рассудить команду за 0 с"),
            ("вышел: обычная команда идёт", "0", "echo привет", 40, ""),
            ("не вышел: полный суд", str(PATIENCE), "docker compose restart api", 42, "НЕ пересобирает образ"),
            ("не число: отказ", "скоро", "echo привет", 42, "ValueError")):
        got, said = run([sys.executable, str(HOOKS / "guard_entry.py"), str(guard), term], call("Bash", command=command))
        check(f"срок {name}", got == want and word in said, f"код {got}: {said}")
    # Срок ставит вход — в точку входа; часть, взявшая своё значение, судила бы по прежнему.
    sight = LIB / "guard_sight.py"
    whole, head = sight.read_text(encoding="utf-8"), "def _необратимое_на_вид(cmd: str) -> bool:\n"
    sight.write_text(whole.replace(head, head + '    print("срок в части:", СРОК_СУДА_СЕК, file=sys.stderr)\n'), encoding="utf-8")
    got, said = run([sys.executable, str(HOOKS / "guard_entry.py"), str(guard), "0"], call("Bash", command="dropdb prod"))
    check("срок, поставленный входом, виден суду в части", whole.count(head) == 1 and got == 42 and "срок в части: 0\n" in said,
          f"код {got}: {said}")
    sight.write_text(whole, encoding="utf-8")

    print("— собранный код")
    check("вход не пишет .pyc сторожа", not list(HOOKS.glob("__pycache__/guard_bash*")), str(list(HOOKS.glob("__pycache__/*"))))
    fake = YARD / "fake.py"
    fake.write_text("def main():\n    return 0\n", encoding="utf-8")
    planted = Path(importlib.util.cache_from_source(str(guard)))
    planted.parent.mkdir(exist_ok=True)
    py_compile.compile(str(fake), cfile=str(planted), doraise=True)
    header = struct.pack("<II", int(guard.stat().st_mtime), guard.stat().st_size)
    data = planted.read_bytes()
    planted.write_bytes(data[:8] + header + data[16:])      # время и размер исходника — настоящие
    got, said = run(hook, call("Bash", command="docker compose restart api"))
    check("подложенный .pyc сторожа запрета не снимает", got == 2, f"код {got}: {said}")
    planted.unlink()

    print("— временный data через вход")
    temp = YARD / "kopiya" / "data"
    temp.mkdir(parents=True)
    # YARD хранит журналы стенда, а kopiya лежит рядом с ними: рабочего места в ней нет.
    for want, command in ((0, f"rm -rf {temp}"), (0, f"find {temp} -delete"), (2, f"rm -rf {temp} && ls"),
                          (2, f'A="$(ln -s /opt {temp})"; rm -rf {temp}'), (2, f"rm -rf {temp}/net"), (2, "rm -rf /opt/app/data")):
        got, said = run(hook, call("Bash", command=command))
        check(f"временный data через вход: {command.replace(str(YARD), '…')} — код {want}", got == want, f"код {got}: {said}")

    print("— негодная часть сторожа")
    parts = sorted(LIB.glob("guard_*.py"))
    check("части сторожа есть", bool(parts), "guard_*.py в стенде не нашлись")
    payload = call("Bash", command="echo привет")
    for part in parts:
        whole = part.read_text(encoding="utf-8")
        part.unlink()
        got, said = run(hook, payload)
        check(f"нет части {part.name}: отказ, часть названа", got == 2 and f"Место: {part}" in said and "Write" in said, f"код {got}: {said}")
        part.write_text(whole, encoding="utf-8")
    part = LIB / "guard_data.py"
    whole = part.read_text(encoding="utf-8")
    broken_part = {
        "пустая": "", "одни пробелы": "\n\n",
        "обрезана на полуслове": whole[:len(whole) // 2 - 7] + "\nx = (",
        "обрезана по границе функции": whole[:whole.index("\ndef защищённая_цель(")] + "\n",
        "прежняя версия без общего имени": whole.replace("def _защищённые_корни(", "def _корни_прежние("),
    }
    for name, text in broken_part.items():
        part.write_text(text, encoding="utf-8")
        got, said = run(hook, payload)
        named = f"Место: {part}" in said or "разных версий" in said and f"Место: {LIB}/guard_*.py" in said
        check(f"часть {name}: отказ", text != whole and got == 2 and named, f"код {got}: {said}")
        wait, restore = said.find("идёт обновление — подожди минуту и повтори"), said.find("верни его к виду последнего коммита")
        check(f"часть {name}: сперва переждать обновление, потом возвращать файл", 0 <= wait < restore, said)
        if name == "прежняя версия без общего имени":
            check("названа часть, которая зовёт пропавшее имя", "_защищённые_корни (зовёт guard_" in said, said)
        for want, target in ((0, part), (2, Path("/etc/hostname"))):
            got, said = run(hook, call("Read", file_path=str(target)))
            check(f"часть {name}: Read {target.name} — код {want}", got == want, f"код {got}: {said}")
        straight = run([sys.executable, str(guard)], payload)
        check(f"часть {name}: прямой запуск мимо входа — код 2", straight[0] == 2, str(straight))
    part.write_text(whole, encoding="utf-8")
    got, said = run(hook, payload)
    check("после записи целой части команда идёт", got == 0, f"код {got}: {said}")
    part.write_text(whole + "\nos.mkdir(os.path.join(_SCRIPTS, '.updater-' + hashlib.sha1("
                    "b'blob %d\\0' % len(_OWN) + _OWN).hexdigest()))\n", encoding="utf-8")
    got, said = run(hook, payload)
    check("укладка началась, пока сторож загружался: отказ", got == 2 and "обновление сменило части" in said, f"код {got}: {said}")
    part.write_text(whole, encoding="utf-8")
    for shelter in HOOKS.parent.glob(".updater-*"):
        shelter.rmdir()
    own = guard.read_bytes()
    shelter = HOOKS.parent / f".updater-{hashlib.sha1(b'blob %d' % len(own) + bytes(1) + own).hexdigest()}"
    shutil.copytree(LIB, shelter, ignore=shutil.ignore_patterns("__pycache__"))
    part.write_text("x = (\n", encoding="utf-8")
    got, said = run(hook, payload)
    check("части взяты из запаса укладки", got == 0, f"код {got}: {said}")
    # Запись .pyc создаёт недостающие каталоги: снятый в этот миг запас вернулся бы без частей.
    check("в запас укладки сторож не пишет", not (shelter / "__pycache__").exists())
    part.write_text(whole, encoding="utf-8")
    shutil.rmtree(shelter)
    planted = Path(importlib.util.cache_from_source(str(part)))
    planted.parent.mkdir(exist_ok=True)
    py_compile.compile(str(fake), cfile=str(planted), doraise=True)
    data = planted.read_bytes()
    planted.write_bytes(data[:8] + struct.pack("<II", int(part.stat().st_mtime), part.stat().st_size) + data[16:])
    got, said = run(hook, call("Bash", command="rm -rf /opt/app/data"))
    check("подложенный .pyc части запрета не снимает", got == 2 and "данные/бэкапы" in said, f"код {got}: {said}")
    planted.unlink()
    check("вход не пишет .pyc частей", not list(LIB.glob("__pycache__/guard_*")), str(list(LIB.glob("__pycache__/guard_*"))))

    print("— сломанный или зависший сторож чинится без Bash")
    entry, lib = HOOKS / "guard_entry.py", LIB / "config.py"
    start = "def main() -> int:\n"
    broken = {
        "синтаксис": (guard, lambda s: s + "\nx = (1\n", str(guard)),
        "импорт": (guard, lambda s: s.replace("import datetime\n", "import net_takogo_modulya\n", 1), str(guard)),
        "падение суда": (guard, lambda s: s.replace(start, start + "    raise RuntimeError('проба')\n", 1), str(guard)),
        "нет сторожа": (guard, None, str(guard)),
        "библиотека": (lib, lambda s: "x = (\n", str(LIB)),
        "вход: синтаксис": (entry, lambda s: "x = (\n", str(entry)),
        "вход: пустой файл": (entry, lambda s: "", str(entry)),
        "вход: нет файла": (entry, None, str(entry)),
    }
    outside = HOOKS / "ссылка.txt"
    outside.symlink_to("/etc/hostname")
    for name, (path, spoil, place) in broken.items():
        whole = path.read_text(encoding="utf-8")
        path.unlink()
        if spoil:
            path.write_text(spoil(whole), encoding="utf-8")
        got, said = run(hook, call("Bash", command="echo привет"))
        missing = [word for word in (*STEPS, place) if word not in said]
        check(f"{name}: Bash — отказ с порядком починки", got == 2 and not missing, f"код {got}, нет {missing}: {said}")
        # Решает настоящий каталог файла: библиотеку и прямой чужой путь хватит спросить один раз.
        once = name == "синтаксис"
        for want, target in ((0, guard), (2, outside), *(((0, LIB / "owner_word.py"), (2, Path("/etc/hostname"))) if once else ())):
            got, said = run(hook, call("Read", file_path=str(target)))
            check(f"{name}: Read {target.name} {'закрыт' if want else 'открыт'}", got == want, f"код {got}: {said}")
        path.write_text(whole, encoding="utf-8")       # то же, что делает инструмент Write
        got, said = run(hook, call("Bash", command="echo привет"))
        check(f"{name}: после записи файла команда идёт", got == 0, f"код {got}: {said}")
    local_patch(hook, guard, lib)
    hang(hook, entry)
    shadow = HOOKS / "glob.py"
    shadow.write_text("raise RuntimeError('подставной модуль')\n", encoding="utf-8")
    got, said = run(hook, call("Bash", command="echo привет"))
    check("glob.py рядом с хуками не ломает сторожа", got == 0, f"код {got}: {said}")
    shadow.unlink()

    judge_words()
    print(f"итог: {checked} случаев, плохо {failed}")
    return 1 if failed else 0


def local_patch(hook: list, guard: Path, lib: Path) -> None:
    """Возврат к коммиту стирает незакоммиченную заплату копии: отказ называет файл и просит сохранить."""
    git = stand.git_with(config=("user.name=proba", "user.email=proba@localhost"))
    whole, patched = guard.read_text(encoding="utf-8"), lib.read_text(encoding="utf-8")
    broken = whole + "\nx = (1\n"
    guard.write_text(broken, encoding="utf-8")
    got, said = run(hook, call("Bash", command="echo привет"))
    check("git не ответил: отказ велит сохранить правку на всякий случай", got == 2 and "узнать не вышло" in said, said)
    git(YARD, "init", "-q")
    git(YARD, "add", "scripts")
    git(YARD, "commit", "-q", "-m", "сторож сломан в самом коммите")
    got, said = run(hook, call("Bash", command="echo привет"))
    check("правки нет: отказ о ней молчит", got == 2 and "езакоммиченн" not in said, said)
    lib.write_text(patched + "\n# заплата копии\n", encoding="utf-8")
    got, said = run(hook, call("Bash", command="echo привет"))
    named, saved = said.find("Незакоммиченная правка в файлах сторожа: scripts/lib/config.py."), said.find("Сперва сохрани")
    check("БОЛЬНОЙ: заплата копии названа и велено сохранить её до возврата к коммиту",
          got == 2 and 0 <= named < saved < said.find("верни его к виду последнего коммита"), f"код {got}: {said}")
    lib.write_text(patched, encoding="utf-8")
    guard.write_text(whole, encoding="utf-8")
    shutil.rmtree(YARD / ".git")


def hang(hook: list, entry: Path) -> None:
    whole = entry.read_text(encoding="utf-8")
    entry.write_text("import time\ntime.sleep(60)\n", encoding="utf-8")
    quick = [*hook[:2], re.sub(r"\btimeout \d+ ", "timeout 1 ", hook[2])]
    env = {**os.environ, "CLAUDE_PROJECT_DIR": str(YARD)}
    for name, payload, want in (("Bash", call("Bash", command="echo привет"), 2),
                                ("Read", call("Read", file_path=str(entry)), 0)):
        done = subprocess.run(quick, input=payload, capture_output=True, text=True, env=env, timeout=120)
        check(f"вход завис: {name} — код {want}", done.returncode == want and (not want or all(
            word in done.stderr for word in (*STEPS, "не ответил в срок"))), f"код {done.returncode}: {done.stderr}")
    entry.write_text(whole, encoding="utf-8")


if __name__ == "__main__":
    sys.exit(main())
