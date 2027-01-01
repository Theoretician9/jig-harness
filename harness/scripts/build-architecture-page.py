#!/usr/bin/env python3
"""Собирает списки процессов и механизмов страницы docs/АРХИТЕКТУРА-МОДУЛЕЙ.html из данных.

Списки вносились руками, и каждый новый механизм оставлял страницу позади: 11–23.12 набралось
118, а очередь слияния прощала красную сверку как «красна и на master». Теперь страница —
собранный документ (`собирает:` в mechanisms.yaml): очередь пересобирает её после rebase, как
остальные.

Собираются списки у модулей и в группе «не разложено», их счёт и вывод check-module-coverage.py.
Схема, контракты, режимы и тексты модулей написаны руками — сборка их не трогает. Место каждой
записи решает `expected` сверки (check-architecture-html-coverage.py): второго правила нет.

    python3 scripts/build-architecture-page.py [--проверить] [--html P]
Код: 0 — собрана (или сходится), 1 — разошлась с данными, 2 — данные не читаются.
Страницы нет (копия: в пакет она не едет) — собирать нечего, код 0.
"""
import argparse
import importlib.util
import json
import re
import subprocess
import sys
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent / "lib"))
from roots import project_root  # noqa: E402

ROOT = project_root(Path(__file__).resolve().parent.parent)
import yaml_fast  # noqa: E402
CONFIG = ROOT / "harness" / "config"
PAGE = ROOT / "docs" / "АРХИТЕКТУРА-МОДУЛЕЙ.html"
DATA = re.compile(r"(?<=const D=)\{.*?\}(?=;\n)", re.S)
DESCRIPTION_LIMIT = 120
# Разметка написана руками, сборка её не трогает: метки конфликта в ней видит только сверка.
CONFLICT_MARK = re.compile(r"^(?:<{7}|>{7})(?: |$)", re.M)


def load_coverage():
    path = ROOT / "scripts" / "check-architecture-html-coverage.py"
    spec = importlib.util.spec_from_file_location("architecture_html_coverage", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def short(text: str) -> str:
    line = " ".join((text or "").split())
    return line if len(line) <= DESCRIPTION_LIMIT else line[:DESCRIPTION_LIMIT - 1].rstrip() + "…"


def process_entry(process: dict) -> dict:
    entry = {"id": process["id"], "n": process["название"], "d": short(process.get("зачем"))}
    status = str(process.get("статус") or "")
    return entry | ({"s": status} if status.startswith("снят") else {})


def mechanism_entry(mechanism: dict) -> dict:
    return {"f": mechanism["файл"], "n": " ".join(mechanism["имя"].split()), "d": short(mechanism.get("роль"))}


def build(html: str) -> str:
    coverage = load_coverage()
    library = json.loads((CONFIG / "process-library.json").read_text(encoding="utf-8"))["процессы"]
    mechanisms = yaml_fast.load((CONFIG / "mechanisms.yaml").read_text(encoding="utf-8"))["механизмы"]
    modules = yaml_fast.load((CONFIG / "modules.yaml").read_text(encoding="utf-8"))["модули"]
    process_place, mechanism_place = coverage.expected(library, mechanisms, modules)
    data = coverage.page_data(html)
    places = {m["id"]: m for m in data["modules"]} | {coverage.НЕ_РАЗЛОЖЕНО: data["unplaced"]}
    for place in places.values():
        place["procs"], place["mechs"] = [], []
    for process in library:
        places[process_place[process["id"]]]["procs"].append(process_entry(process))
    for mechanism in mechanisms:
        places[mechanism_place[mechanism["файл"]]]["mechs"].append(mechanism_entry(mechanism))
    data.pop("sha", None)  # коммит своих данных сборка не знает: он появится после неё
    data["recon"] = {"procs": len(library), "mechs": len(mechanisms)}
    data["check"] = subprocess.run([sys.executable, str(ROOT / "scripts" / "check-module-coverage.py")],
                                   cwd=ROOT, capture_output=True, text=True, timeout=120).stdout.strip()
    # «</» в тексте механизма закрыл бы <script> страницы; «<\/» в JSON — та же строка.
    text = json.dumps(data, ensure_ascii=False).replace("</", "<\\/")
    return DATA.sub(lambda _: text, html, count=1)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--проверить", dest="verify", action="store_true")
    parser.add_argument("--html", type=Path, default=PAGE)
    args = parser.parse_args()
    page = args.html
    if not page.is_file():
        print(f"{page.name}: страницы нет, собирать нечего")
        return 0
    html = page.read_text(encoding="utf-8")
    try:
        built = build(html)
    except (OSError, ValueError, KeyError, yaml.YAMLError) as error:
        print(f"{page.name} не собрана: {type(error).__name__}: {error}", file=sys.stderr)
        return 2
    if args.verify and (mark := CONFLICT_MARK.search(html)):
        line = html.count("\n", 0, mark.start()) + 1
        print(f"{page.name}:{line}: метка конфликта слияния — снять руками, сборка разметку не пишет", file=sys.stderr)
        return 1
    if args.verify:
        if built == html:
            return 0
        print(f"{page.name} разошлась с данными: python3 scripts/build-architecture-page.py", file=sys.stderr)
        return 1
    page.write_text(built, encoding="utf-8")
    print(f"{page.name} собрана")
    return 0


if __name__ == "__main__":
    sys.exit(main())
