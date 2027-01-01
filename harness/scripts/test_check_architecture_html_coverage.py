#!/usr/bin/env python3
"""Проба сверки страницы архитектуры с библиотекой — `scripts/check-architecture-html-coverage.py`.

Каждый больной случай — копия живой страницы с ОДНОЙ поломкой в её данных; красный
засчитывается при коде 1 И названном предмете. Первый случай — живая страница: зелёная.
Страница в пакет не едет: у копии без неё судить нечего. У копии со своей страницей суд идёт
как у разработки (sample-11 23.12: проба поймала настоящее отставание).

    python3 scripts/test_check_architecture_html_coverage.py
Сборщик страницы (build-architecture-page.py) судится там же: отставшую копию он называет и
возвращает к живой странице, без страницы молчит.
Дверь: CHECK_ARCH_HTML_SRC — путь судимого сторожа (для мутаций копии).
Код: 0 — все случаи прошли, 1 — есть неудача.
"""
import copy
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

ЗДЕСЬ = Path(__file__).resolve().parent
sys.path.insert(0, str(ЗДЕСЬ / "lib"))
import config  # noqa: E402
КОРЕНЬ = ЗДЕСЬ.parent
СТОРОЖ = Path(os.environ.get("CHECK_ARCH_HTML_SRC") or ЗДЕСЬ / "check-architecture-html-coverage.py")
СТРАНИЦА = КОРЕНЬ / "docs" / "АРХИТЕКТУРА-МОДУЛЕЙ.html"
СБОРЩИК = ЗДЕСЬ / "build-architecture-page.py"
ДАННЫЕ = re.compile(r"const D=(\{.*?\});\n", re.S)


def run(html_text: str, tmp: Path) -> tuple:
    page = tmp / "page.html"
    page.write_text(html_text, encoding="utf-8")
    done = subprocess.run([sys.executable, str(СТОРОЖ), "--html", str(page)],
                          capture_output=True, text=True, cwd=КОРЕНЬ, timeout=120)
    return done.returncode, done.stdout + done.stderr


def with_data(html: str, change) -> str:
    data = json.loads(ДАННЫЕ.search(html).group(1))
    change(data)
    return ДАННЫЕ.sub(lambda _: "const D=" + json.dumps(data, ensure_ascii=False) + ";\n", html, count=1)


def drop_process(data):
    next(m for m in data["modules"] if m["procs"])["procs"].pop(0)


def drop_mechanism(data):
    next(m for m in data["modules"] if m["mechs"])["mechs"].pop(0)


def twice_mechanism(data):
    donors = [m for m in data["modules"] if m["mechs"]]
    donors[1]["mechs"].append(copy.deepcopy(donors[0]["mechs"][0]))


def moved_process(data):
    donors = [m for m in data["modules"] if m["procs"]]
    donors[1]["procs"].append(donors[0]["procs"].pop(0))


def stray_process(data):
    data["modules"][0]["procs"].append({"id": "ghost-process", "n": "", "d": ""})


СЛУЧАИ = [
    ("живая страница зелёная", lambda h: h, 0, "процессов"),
    ("процесс убран из данных", lambda h: with_data(h, drop_process), 1, "на странице нет"),
    ("механизм убран из данных", lambda h: with_data(h, drop_mechanism), 1, "на странице нет"),
    ("механизм у двух модулей", lambda h: with_data(h, twice_mechanism), 1, "раза"),
    ("процесс в чужом модуле", lambda h: with_data(h, moved_process), 1, "по данным"),
    ("лишний процесс", lambda h: with_data(h, stray_process), 1, "в библиотеке нет"),
    ("страница без данных", lambda h: h.replace("const D=", "const E="), 2, "не читается"),
]


ПРАВО_НЕ_СУДИТЬ = [
    ("страницы нет, копия — не судится", False, False, True),
    ("страницы нет, разработка — судится и краснеет", False, True, False),
    ("страница есть, копия — судится", True, False, False),
    ("страница есть, разработка — судится", True, True, False),
]


def build_page(page: Path, *args: str) -> int:
    return subprocess.run([sys.executable, str(СБОРЩИК), "--html", str(page), *args],
                          capture_output=True, cwd=КОРЕНЬ, timeout=120).returncode


def builder_cases(html: str, tmp: Path) -> list:
    """[(имя, прошёл)]: отставшая страница названа, собрана в точности в живую, без страницы — тишина."""
    page = tmp / "stale.html"
    page.write_text(with_data(html, drop_mechanism), encoding="utf-8")
    # Данные страницы верны, метки — в разметке: строку данных сверка видела, остальное нет.
    marked = tmp / "marked.html"
    marked.write_text(html + "<<<<<<< HEAD\n<p>а</p>\n=======\n<p>б</p>\n>>>>>>> ветка\n", encoding="utf-8")
    return [("сборщик: отставшая страница — код 1", build_page(page, "--проверить") == 1),
            ("сборщик: пересобранная равна живой",
             build_page(page) == 0 and page.read_text(encoding="utf-8") == html),
            ("сборщик: метки конфликта в ручной части — код 1", build_page(marked, "--проверить") == 1),
            ("сборщик: страницы нет — код 0", build_page(tmp / "нет.html") == 0)]


def nothing_to_judge(page: Path, dev: bool) -> bool:
    return not page.is_file() and not dev


def dev_install() -> bool:
    return config.конфиг(config.путь_harness_conf()).get("HARNESS_DEV_GATES") == "1"


def main() -> int:
    if nothing_to_judge(СТРАНИЦА, dev_install()):
        print(f"не судится: {СТРАНИЦА.name} у этой копии нет, в пакет страница не едет")
        return 0
    html = СТРАНИЦА.read_text(encoding="utf-8")
    bad = 0
    for name, page_exists, dev, want in ПРАВО_НЕ_СУДИТЬ:
        ok = nothing_to_judge(СТРАНИЦА if page_exists else СТРАНИЦА.with_suffix(".нет"), dev) == want
        print(("ok   " if ok else "FAIL ") + name)
        bad += not ok
    with tempfile.TemporaryDirectory() as raw:
        for name, change, want_code, want_word in СЛУЧАИ:
            code, out = run(change(html), Path(raw))
            ok = code == want_code and want_word in out
            print(("ok   " if ok else "FAIL ") + name + ("" if ok else f" (код {code}, вывод: {out[-300:]})"))
            bad += not ok
        built = builder_cases(html, Path(raw))
        for name, ok in built:
            print(("ok   " if ok else "FAIL ") + name)
            bad += not ok
    print(f"случаев {len(СЛУЧАИ) + len(ПРАВО_НЕ_СУДИТЬ) + len(built)}, неудач {bad}")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
