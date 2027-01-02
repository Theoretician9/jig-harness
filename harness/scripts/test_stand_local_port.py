#!/usr/bin/env python3
"""Проба: ни один стенд и ни одна проба не открывает порт на всех адресах.

Порт стенда на 0.0.0.0 виден из сети те минуты, что идёт прогон: сторож продукта копии поднимает
по нему тревогу безопасности, а на машине без брандмауэра он и правда открыт. Стенду хватает петли.

Судится текст кода scripts/ и harness/: публикация порта в compose и `docker run -p` без адреса,
привязка к пустому адресу, 0.0.0.0 или ::, `http.server` без --bind 127.0.0.1. Строка-данные (пример
для судьи, команда поддельного /proc) портов не открывает — она названа в DATA с причиной.

Дверь мутаций: STAND_LOCAL_PORT_ROOT — корень судимого дерева.
Прогон: python3 scripts/test_stand_local_port.py   Код: 0 — все случаи зелёные.
"""
import os
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE / "lib"))
from selftest_cases import Cases  # noqa: E402

ROOT = Path(os.environ.get("STAND_LOCAL_PORT_ROOT") or HERE.parent)
PORT = r"(?:\d{2,5}|\$\{?\w+\}?|\{\w+\})"
OPENERS = {
    "порт compose без адреса": re.compile(rf"""(?:-\s+|ports:\s*\[\s*)\\?["']{PORT}:\d{{2,5}}(?:/tcp)?\\?["']"""),
    "docker run -p без адреса": re.compile(rf"""docker run\b.*\s(?:-p|--publish)[ =]["']?{PORT}:\d"""),
    "привязка ко всем адресам": re.compile(r"""(?:bind|Server|create_server)\(\s*\(\s*["'](?:0\.0\.0\.0|::)?["']\s*,|--bind[ =]["']?(?:0\.0\.0\.0|::)"""),
    "http.server без --bind 127.0.0.1": re.compile(r"-m http\.server\b(?!.*--bind[ =]127\.0\.0\.1)"),
}
# (файл, образец строки): почему эта строка порта не открывает.
DATA = {
    ("check-external-surface.py", r'хозяин=.*"python3 -m http\.server 9998"'): "команда хозяина сокета в поддельном /proc",
    ("test_shift_leftover_port.sh", r'"python3 -m http\.server (?:\{port\}|47\d{3}\b)'): "команда процесса в поддельном /proc",
    ("test_check_security.py", r'ports: \[\\"8080:80\\"\]|- \\"8081:80\\"'): "больной пример для судьи compose, стенд не поднимается",
}


def openers(name: str, text: str) -> list:
    """[(строка, вид)] — места, где порт открыт не только на петле."""
    found = []
    for number, line in enumerate(text.splitlines(), 1):
        if line.lstrip().startswith(("#", "//")):
            continue
        if any(file == name and re.search(sign, line) for file, sign in DATA):
            continue
        found += [(number, kind) for kind, sign in OPENERS.items() if sign.search(line)]
    return found


def code_files(root: Path) -> list:
    return [p for top in ("scripts", "harness") for p in sorted((root / top).rglob("*"))
            if p.suffix in (".py", ".sh", ".yml", ".yaml") and p.is_file()
            and p.name not in (Path(__file__).name, "probe-mutations.yaml")]


def main() -> int:
    c = Cases()
    for sick in ('      - "{port}:8080"', "    ports: ['8010:8000']", '- "${PORT}:80"', "docker run -d -p 8080:80 nginx",
                 's.bind(("0.0.0.0", 0))', "HTTPServer(('', port), H)", 'python3 -m http.server "$1" --bind 0.0.0.0',
                 "python3 -m http.server 9000"):
        c.check(f"БОЛЬНОЙ: «{sick}» — открыт на всех адресах", True, bool(openers("x.sh", sick)))
    for healthy in ('      - "127.0.0.1:{port}:8080"', "docker run -d -p 127.0.0.1:5433:5432 pg",
                    's.bind(("127.0.0.1", 0))', "python3 -m http.server 9000 --bind 127.0.0.1", "# http://x -m http.server 9"):
        c.check(f"здоровый: «{healthy}» — только петля", [], openers("x.sh", healthy))
    files = code_files(ROOT)
    c.check("дерево прочитано: файлов кода больше ста", True, len(files) > 100)
    bad = [f"{p.relative_to(ROOT)}:{number}: {kind}"
           for p in files for number, kind in openers(p.name, p.read_text(encoding="utf-8", errors="replace"))]
    c.check("в дереве ни один стенд не открывает порт на всех адресах", [], bad)
    print(f"{'ВСЁ ЗЕЛЁНОЕ' if c.ok else 'ЕСТЬ КРАСНЫЕ'}: путей {c.paths}, провалов {c.failures}, файлов {len(files)}")
    return 0 if c.ok else 1


if __name__ == "__main__":
    sys.exit(main())
