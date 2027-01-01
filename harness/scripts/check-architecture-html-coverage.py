#!/usr/bin/env python3
"""Сверка страницы docs/АРХИТЕКТУРА-МОДУЛЕЙ.html с библиотекой процессов и реестром механизмов.

Вопрос владельца: «на карте всё есть, что есть в библиотеке?». Ответ держит код:
каждый процесс harness/config/process-library.json и каждый механизм
harness/config/mechanisms.yaml стоит во встроенных данных страницы ровно в одном
месте — у модуля или в группе «не разложено». Сверка идёт и по принадлежности: модуль
механизма берётся из harness/config/modules.yaml (та же `assign`, что у сторожа модулей),
модуль процесса — по модулю его файлов (больше всего файлов; поровну — тот, чей файл
в списке «файлы» первый). Процесс без единого файла в реестре — «не разложено», не выдумка.

    python3 scripts/check-architecture-html-coverage.py [--html P] [--library P]
                                                        [--mechanisms P] [--modules P]
Код: 0 — совпало, 1 — расхождения поимённо, 2 — файл не читается.
"""
import argparse
import importlib.util
import json
import re
import sys
from collections import Counter
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent / "lib"))
from roots import project_root  # noqa: E402

КОРЕНЬ = project_root(Path(__file__).resolve().parent.parent)
import yaml_fast  # noqa: E402
НЕ_РАЗЛОЖЕНО = "unplaced"


def _load_assign():
    spec = importlib.util.spec_from_file_location("check_module_coverage", КОРЕНЬ / "scripts" / "check-module-coverage.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.assign


def process_owner(files: list, mechanism_owner: dict) -> str:
    """Модуль процесса по модулям его файлов; нет ни одного файла в реестре — «не разложено»."""
    owners = [mechanism_owner[f] for f in files if mechanism_owner.get(f)]
    if not owners:
        return НЕ_РАЗЛОЖЕНО
    votes = Counter(owners)
    top = max(votes.values())
    return next(o for o in owners if votes[o] == top)


def expected(library: list, mechanisms: list, modules: list) -> tuple:
    """({id процесса: модуль}, {файл механизма: модуль})."""
    assigned, _ = _load_assign()(mechanisms, modules)
    mech_owner = {f: (ids[0] if ids else None) for f, ids in assigned.items()}
    proc_owner = {p["id"]: process_owner((p.get("механизмы") or []) + (p.get("файлы") or []), mech_owner)
                  for p in library}
    return proc_owner, {f: o or НЕ_РАЗЛОЖЕНО for f, o in mech_owner.items()}


def page_data(html: str) -> dict:
    found = re.search(r"const D=(\{.*?\});\n", html, re.S)
    if not found:
        raise ValueError("во встроенном скрипте нет данных страницы «const D=»")
    return json.loads(found.group(1))


def page_placement(data: dict) -> tuple:
    """({id процесса: [места]}, {файл механизма: [места]}); место — id модуля или «unplaced»."""
    procs, mechs = {}, {}
    groups = [(m["id"], m.get("procs") or [], m.get("mechs") or []) for m in data["modules"]]
    groups.append((НЕ_РАЗЛОЖЕНО, (data.get("unplaced") or {}).get("procs") or [],
                   (data.get("unplaced") or {}).get("mechs") or []))
    for place, plist, mlist in groups:
        for p in plist:
            procs.setdefault(p["id"], []).append(place)
        for m in mlist:
            mechs.setdefault(m["f"], []).append(place)
    return procs, mechs


def claims_for(kind: str, want: dict, got: dict) -> list:
    claims = []
    for key, place in sorted(want.items()):
        places = got.get(key) or []
        if not places:
            claims.append(f"{kind} {key}: есть в библиотеке, на странице нет")
        elif len(places) > 1:
            claims.append(f"{kind} {key}: на странице {len(places)} раза ({', '.join(places)}), нужен один")
        elif places[0] != place:
            claims.append(f"{kind} {key}: на странице в «{places[0]}», по данным — «{place}»")
    claims += [f"{kind} {key}: есть на странице, в библиотеке нет" for key in sorted(set(got) - set(want))]
    return claims


def main() -> int:
    ap = argparse.ArgumentParser()
    config = КОРЕНЬ / "harness" / "config"
    ap.add_argument("--html", default=str(КОРЕНЬ / "docs" / "АРХИТЕКТУРА-МОДУЛЕЙ.html"))
    ap.add_argument("--library", default=str(config / "process-library.json"))
    ap.add_argument("--mechanisms", default=str(config / "mechanisms.yaml"))
    ap.add_argument("--modules", default=str(config / "modules.yaml"))
    args = ap.parse_args()
    try:
        library = json.loads(Path(args.library).read_text(encoding="utf-8"))["процессы"]
        mechanisms = yaml_fast.load(Path(args.mechanisms).read_text(encoding="utf-8"))["механизмы"]
        modules = yaml_fast.load(Path(args.modules).read_text(encoding="utf-8"))["модули"]
        data = page_data(Path(args.html).read_text(encoding="utf-8"))
    except (OSError, ValueError, KeyError, yaml.YAMLError) as err:
        print(f"не читается: {err}", file=sys.stderr)
        return 2
    if not library or not mechanisms:
        print("пустая библиотека или реестр: сверка ничего не доказывает")
        return 1
    want_p, want_m = expected(library, mechanisms, modules)
    got_p, got_m = page_placement(data)
    claims = claims_for("процесс", want_p, got_p) + claims_for("механизм", want_m, got_m)
    ok_p = sum(1 for k, v in want_p.items() if got_p.get(k) == [v])
    ok_m = sum(1 for k, v in want_m.items() if got_m.get(k) == [v])
    unplaced = sorted(k for k, v in want_p.items() if v == НЕ_РАЗЛОЖЕНО)
    for line in claims:
        print(line)
    print(f"процессов {ok_p}/{len(want_p)}, механизмов {ok_m}/{len(want_m)}"
          f"; не разложено процессов {len(unplaced)}: {', '.join(unplaced) or '—'}")
    return 1 if claims else 0


if __name__ == "__main__":
    sys.exit(main())
