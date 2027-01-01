#!/usr/bin/env python3
"""Сторож модулей: покрытие механизмов, режимы, зависимости и контракты — по данным.

Владелец 08.12.2026 (память/owner-orders-08-12-verbatim.md): харнес делится на
согласованные модули, у модуля — уровни, режим установки — набор модулей и их
уровней. Деление — данные `harness/config/modules.yaml`, а не текст документа:
текст расходится с реестром молча, данные судит этот сторож.

Отнесение механизма: явный список `механизмы:` модуля (по полю `файл`) важнее
списка `элементы:` (по полю `элемент` реестра). Так модуль забирает механизм
из чужого элемента, не переписывая реестр архитектуры.

Претензии (код 1):
  • покрытие — механизм без модуля или в двух модулях; id модуля повторён;
    элемент или файл модуля, которых нет в реестрах; элемент архитектуры без
    модуля или в двух модулях;
  • режимы — режим без уровня модуля или с неописанным уровнем; модуль «никогда
    не выключается» выключен; модуль, который `требует` другой модуль не ниже
    уровня, стоит в режиме, где тот ниже;
  • задания — задание, которое режим `modes.yaml` пускает (без белого списка — вся
    библиотека фоновых, кроме «кроме_заданий»), лежит в модуле с «выкл» или ни в каком модуле;
    режим `modes.yaml` без записи в модулях;
  • контракты — сторона, писатель или владелец схемы не модуль; владелец схемы
    «*»; статус не «есть»/«план»; журнал не из реестра журналов или его
    писатель лежит не в модуле-писателе.
Пустой реестр механизмов — тоже провал: «отнесено 0 из 0» ничего не доказывает.

    python3 scripts/check-module-coverage.py [--mechanisms P] [--modules P] [--architecture P]
                                             [--journals P] [--modes-config P] [--library P]
    python3 scripts/check-module-coverage.py --contracts   ← таблица контрактов markdown
Код: 0 — чисто, 1 — претензии поимённо, 2 — файл не читается.
"""
import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "lib"))
from roots import project_root  # noqa: E402

КОРЕНЬ = project_root(Path(__file__).resolve().parent.parent)
import architecture                                     # noqa: E402
import harness_modes                                    # noqa: E402

УРОВНИ = ("выкл", "минимум", "средний", "максимум")
СТАТУСЫ = ("есть", "план")
КОНФИГ = КОРЕНЬ / "harness" / "config"


def assign(mechanisms: list, modules: list) -> tuple:
    """{файл: [id модулей]} и претензии к неизвестным файлам модулей."""
    by_element, by_file, claims = {}, {}, []
    known = {m.get("файл") for m in mechanisms}
    for module in modules:
        for element in module.get("элементы") or []:
            by_element.setdefault(element, []).append(module["id"])
        for path in module.get("механизмы") or []:
            if path not in known:
                claims.append(f"модуль {module['id']}: механизма {path} нет в реестре")
            by_file.setdefault(path, []).append(module["id"])
    return {m.get("файл"): by_file.get(m.get("файл")) or by_element.get(m.get("элемент")) or []
            for m in mechanisms}, claims


def id_claims(ids: list) -> list:
    return [f"id {x} у двух модулей" for x in sorted({x for x in ids if ids.count(x) > 1})]


def element_claims(modules: list, registry: dict) -> list:
    known = architecture.element_ids(registry)
    listed = [e for m in modules for e in (m.get("элементы") or [])]
    claims = [f"элемента {e} нет в реестре архитектуры" for e in listed if e not in known]
    claims += [f"элемент {e} архитектуры не отнесён ни к одному модулю"
               for e in sorted(known) if "." in e and e not in listed]
    claims += [f"элемент {e} отнесён к двум модулям"
               for e in sorted({e for e in listed if listed.count(e) > 1})]
    return claims


def mode_claims(data: dict, ids: list) -> list:
    never_off = {m["id"] for m in data["модули"] if m.get("никогда_не_выключается")}
    described = {m["id"]: set(m.get("уровни") or {}) for m in data["модули"]}
    claims = []
    for mode, levels in (data.get("режимы_установки") or {}).items():
        for module_id in ids:
            level = (levels or {}).get(module_id)
            if level not in УРОВНИ:
                claims.append(f"режим {mode}: у модуля {module_id} уровень {level!r} не из {УРОВНИ}")
            elif level == "выкл" and module_id in never_off:
                claims.append(f"режим {mode}: модуль {module_id} никогда не выключается, а стоит «выкл»")
            elif level != "выкл" and level not in described[module_id]:
                claims.append(f"режим {mode}: у модуля {module_id} уровень {level} не описан")
        claims += [f"режим {mode}: модуля {x} нет" for x in (levels or {}) if x not in ids]
    return claims


def requirement_claims(data: dict, ids: list) -> list:
    """Модуль не «выкл» требует зависимость не ниже названного уровня в том же режиме."""
    claims = []
    for module in data["модули"]:
        for need in module.get("требует") or []:
            dep, floor = need.get("модуль"), need.get("уровень")
            if dep not in ids or floor not in УРОВНИ:
                claims.append(f"модуль {module['id']} требует {dep} {floor}: нет такого модуля или уровня")
                continue
            for mode, levels in (data.get("режимы_установки") or {}).items():
                own, got = (levels or {}).get(module["id"]), (levels or {}).get(dep)
                if own in УРОВНИ[1:] and got in УРОВНИ and УРОВНИ.index(got) < УРОВНИ.index(floor):
                    claims.append(f"режим {mode}: модуль {module['id']} требует {dep} не ниже "
                                  f"«{floor}», а стоит «{got}» ({need.get('почему', '')})")
    return claims


def mode_jobs(modes_config: dict, library: list) -> dict:
    """{режим: задания, которые он пускает}. Без ключа «задания» режим пускает всю
    библиотеку фоновых, кроме «кроме_заданий», — так решает scripts/lib/harness_modes.allowed."""
    background = [p["id"] for p in library
                  if p.get("класс") == "фоновый" and not str(p.get("статус", "")).startswith("снят")]
    always = list(modes_config.get("обязательные_задания") or [])
    jobs = {}
    for mode, entry in (modes_config.get("режимы") or {}).items():
        entry = entry or {}
        if "задания" not in entry:
            jobs[mode] = [j for j in background if j not in (entry.get("кроме_заданий") or [])]
            continue
        jobs[mode] = always + [str(j) for j in entry.get("задания") or [] if not str(j).startswith("+")]
        jobs[mode] += list(entry.get("службы_проверок") or [])
    return jobs


def job_claims(data: dict, owners: dict, modes_config: dict, library: list) -> list:
    files = {p["id"]: (p.get("файлы") or [None])[0] for p in library}
    levels = data.get("режимы_установки") or {}
    claims = []
    for mode, jobs in mode_jobs(modes_config, library).items():
        if mode not in levels:
            claims.append(f"режим {mode} из modes.yaml: в модулях его нет")
            continue
        for job in jobs:
            if job not in files:
                claims.append(f"режим {mode}: задания {job} нет в библиотеке процессов")
                continue
            module = (owners.get(files[job]) or [None])[0]
            if module is None:
                claims.append(f"режим {mode}: задание {job} ({files[job]}) не лежит ни в одном модуле")
            elif levels[mode].get(module) == "выкл":
                claims.append(f"режим {mode}: задание {job} пускается, а его модуль {module} — «выкл»")
    return claims


def sides(value) -> list:
    return value if isinstance(value, list) else [value]


def contract_claims(data: dict, ids: list, owners: dict, journals: dict) -> list:
    claims = []
    for number, contract in enumerate(data.get("контракты") or [], 1):
        for side in ("от", "кому", "писатель", "владелец_схемы"):
            for value in sides(contract.get(side)):
                if value != "*" and not str(value).startswith("внешний:") and value not in ids:
                    claims.append(f"контракт {number}: {side} {value} — модуля нет")
        if contract.get("владелец_схемы") not in ids:
            claims.append(f"контракт {number}: владелец_схемы {contract.get('владелец_схемы')!r} — "
                          "должен быть один модуль")
        if contract.get("статус") not in СТАТУСЫ:
            claims.append(f"контракт {number}: статус {contract.get('статус')!r} не из {СТАТУСЫ}")
        claims += journal_claims(number, contract, owners, journals)
    return claims


def journal_claims(number: int, contract: dict, owners: dict, journals: dict) -> list:
    """Писатели журнала из реестра журналов обязаны лежать в модуле-писателе контракта."""
    name, writer = contract.get("журнал"), contract.get("писатель")
    if name is None:
        return []
    if name not in journals:
        return [f"контракт {number}: журнала {name} нет в реестре журналов"]
    if writer == "*":
        return []
    return [f"контракт {number}: журнал {name} пишет {path} — модуль "
            f"{', '.join(owners.get(path) or ['никакой'])}, а писатель контракта {writer}"
            for path in journals[name].get("writers") or [] if owners.get(path) != [writer]]


def contracts_table(data: dict) -> str:
    rows = ["| № | от → кому | данные | носитель | писатель | владелец схемы | статус |",
            "|---|---|---|---|---|---|---|"]
    for number, c in enumerate(data.get("контракты") or [], 1):
        to = ", ".join(sides(c["кому"]))
        state = c["статус"] + (f" ({c['задача']})" if c.get("задача") else "")
        rows.append(f"| {number} | {c['от']} → {to} | {c['данные']} | `{c['носитель']}` | "
                    f"{c['писатель']} | {c['владелец_схемы']} | {state} |")
    return "\n".join(rows)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--mechanisms", default=str(КОНФИГ / "mechanisms.yaml"))
    parser.add_argument("--modules", default=str(КОНФИГ / "modules.yaml"))
    parser.add_argument("--architecture", default=str(КОНФИГ / "architecture.yaml"))
    parser.add_argument("--journals", default=str(КОНФИГ / "journals.yaml"))
    parser.add_argument("--modes-config", default=str(harness_modes.modes_path(КОРЕНЬ)))
    parser.add_argument("--library", default=str(КОНФИГ / "process-library.json"))
    parser.add_argument("--contracts", action="store_true")
    args = parser.parse_args(argv)
    try:
        mechanisms = (architecture.load_yaml_fast(args.mechanisms) or {}).get("механизмы") or []
        data = architecture.load_yaml_fast(args.modules) or {}
        registry = architecture.load(args.architecture)
        journals = (architecture.load_yaml_fast(args.journals) or {}).get("journals") or {}
        modes_config = architecture.load_yaml_fast(args.modes_config) or {}
        library = (architecture.load_yaml_fast(args.library) or {}).get("процессы") or []
    except (OSError, architecture.RegistryError, AttributeError) as error:
        print(f"check-module-coverage: не читается: {error}")
        return 2
    if args.contracts:
        print(contracts_table(data))
        return 0
    if not mechanisms:
        print(f"check-module-coverage: реестр механизмов пуст ({args.mechanisms}) — судить нечего, провал")
        return 1
    modules = data.get("модули") or []
    ids = [m["id"] for m in modules]
    owners, claims = assign(mechanisms, modules)
    uncovered = sorted(f for f, o in owners.items() if not o)
    double = sorted(f for f, o in owners.items() if len(o) > 1)
    claims += [f"механизм {f} не отнесён ни к одному модулю" for f in uncovered]
    claims += [f"механизм {f} отнесён дважды: {', '.join(owners[f])}" for f in double]
    claims += id_claims(ids)
    claims += element_claims(modules, registry)
    claims += mode_claims(data, ids)
    claims += requirement_claims(data, ids)
    claims += job_claims(data, owners, modes_config, library)
    claims += contract_claims(data, ids, owners, journals)
    for claim in claims:
        print(f"  {claim}")
    assigned = sum(1 for o in owners.values() if len(o) == 1)
    print(f"модулей {len(ids)}, контрактов {len(data.get('контракты') or [])}, "
          f"режимов установки {len(data.get('режимы_установки') or {})}, претензий {len(claims)}")
    print(f"механизмов {len(mechanisms)}, отнесено {assigned}, непокрытых {len(uncovered)}, "
          f"дважды отнесённых {len(double)}")
    return 1 if claims else 0


if __name__ == "__main__":
    sys.exit(main())
