#!/usr/bin/env python3
"""disk-report.py — решение тревоги «диск занят» и опись «где лежит место».

Ничего не удаляет. Метка `$HEARTBEAT_DIR/disk-alert` — JSON {"процент": N, "когда": "<ISO с поясом>"};
её пишет только `--отправлено`, и только после того, как канал принял весть: недоставленная весть
обязана повториться.

    --тревога --занято N --освобождено МБ   первая строка решения, код 0 — шлём весть (текст ниже),
                                            код 3 — молчим; другой код — поломка
    --отправлено --занято N                 весть ушла: записать метку
    --опись                                 строки «класс<TAB>МБ<TAB>чьё<TAB>решение» и итог
    --предел-с N                            предел du описи, с (умолчание DU_LIMIT_S)

Опись меряет только известные места — раздел «опись» tmp-sweep.yaml и создатели retention.yaml —
одним `du -s` под nice/ionice и пределом; всё прочее — одной строкой «прочее»: занятое по df минус
измеренное. Обход `/` через du вешал слабый сервер (load 52, проверка здоровья без ответа).
«Убирается само» — только место с уборщиком: выключенный выключатель места даёт «ждёт слова».
"""
from __future__ import annotations

import datetime as dt
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import NamedTuple

sys.path.insert(0, str(Path(__file__).resolve().parent / "lib"))
import config  # noqa: E402
import yaml  # noqa: E402

GROW_PP = 3
DEFAULT_MAX_PCT = "85"
DEFAULT_REPEAT_H = "24"
MARK_NAME = "disk-alert"
# Предел du описи, с: сверх него место называется «не измерено», а тревога уходит без него.
DU_LIMIT_S = 120.0
PRIORITY = ("nice", "-n", "19", "ionice", "-c", "3")
OTHER = "прочее (не знаю чьё)"
# Мягкий потолок канала из TONE.md: сторож принимает и больше, но владелец читает короткое.
TEXT_LIMIT = 700
WAITING = "ждёт слова"
NOT_VISIBLE = "под правом агента: чужое не видно"
EXIT_SILENT = 3
EXIT_USAGE = 2


class Mark(NamedTuple):
    pct: int
    when: float


class Unreadable:
    """Метка есть, но прочесть её нельзя: для решения это «метки нет», для отчёта — отдельная причина."""


class Decision(NamedTuple):
    kind: str
    reason: str


class Row(NamedTuple):
    klass: str
    mb: int
    whose: str
    decision: str


def read_mark(path):
    try:
        raw = Path(path).read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    except OSError:
        return Unreadable()
    try:
        data = json.loads(raw)
        pct = data["процент"]
        when = dt.datetime.fromisoformat(data["когда"])
    except (ValueError, KeyError, TypeError):
        return Unreadable()
    if not isinstance(pct, int) or isinstance(pct, bool) or when.tzinfo is None:
        return Unreadable()
    return Mark(pct, when.timestamp())


BELOW = {
    "нет": Decision("ниже порога", ""),
    "нечитаема": Decision("перевзвод", "метка снята"),
    "есть": Decision("перевзвод", "метка снята"),
}
ABOVE_WITHOUT_MARK = {
    "нет": Decision("весть", "метки нет"),
    "нечитаема": Decision("весть", "метка нечитаема"),
}


def decide(pct, mark, now, max_pct, repeat_h, grow_pp=GROW_PP) -> Decision:
    mark_kind = "нет" if mark is None else "нечитаема" if isinstance(mark, Unreadable) else "есть"
    if pct < max_pct:
        return BELOW[mark_kind]
    if mark_kind != "есть":
        return ABOVE_WITHOUT_MARK[mark_kind]
    if now - mark.when >= repeat_h * 3600:
        return Decision("весть", f"прошло {repeat_h:g} ч")
    if pct - mark.pct >= grow_pp:
        return Decision("весть", f"рост на {pct - mark.pct} п.п.")
    return Decision("молчу", "")


def du_places(places: list, limit: float) -> tuple:
    """КБ по местам, примечание о праве и места, которые du не успел за limit.

    Под `sudo -n` видно чужое; без права опись честно говорит, что видит меньше. `timeout`
    стоит внутри sudo, чтобы предел снимал сам du, а не только sudo над ним."""
    command = (*PRIORITY, "timeout", "-k", "5", f"{limit:g}", "du", "-s", "-x", "-k", *places)
    for prefix, note in ((("sudo", "-n"), ""), ((), NOT_VISIBLE)):
        proc = subprocess.run([*prefix, *command], capture_output=True, text=True, timeout=limit + 30)
        sizes = {}
        for line in proc.stdout.splitlines():
            kb, _, path = line.partition("\t")
            if kb.isdigit() and path in places:
                sizes[path] = int(kb)
        timed_out = proc.returncode == 124
        if sizes or timed_out:
            return sizes, note, [p for p in places if p not in sizes] if timed_out else []
    return {}, NOT_VISIBLE, []


def df_used_kb() -> int:
    words = subprocess.run(["df", "-k", "--output=used", "/"], capture_output=True, text=True,
                           timeout=30).stdout.split()
    return int(words[-1]) if words and words[-1].isdigit() else 0


def substitute(place: str, values: dict) -> str:
    for key, value in values.items():
        place = place.replace(f"${key}", value)
    return place


def survey_place(entry: dict, values: dict) -> tuple:
    """Место раздела «опись»: выключенный выключатель места превращает решение в «ждёт слова»."""
    switch = entry.get("выключатель")
    if switch and values.get(switch) != "1":
        return entry["путь"], entry["класс"], f"{entry['чьё']}; уборка выключена ({switch})", WAITING
    return entry["путь"], entry["класс"], entry["чьё"], entry["решение"]


def creator_places(registry: dict, values: dict) -> list:
    """Каталоги и файлы создателей retention.yaml: хозяин — уборщик из дерева харнеса, иначе «ждёт слова»."""
    places = []
    for entry in registry.get("создатели") or []:
        where = substitute(entry.get("где", ""), values)
        if not where.startswith("/") or "$" in where:
            continue
        cleaner = entry.get("уборщик", "")
        outside = cleaner.startswith(("вне харнеса", "нет"))
        places.append((where, entry["имя"], "вне харнеса" if outside else "харнес",
                       WAITING if outside else f"хозяин {cleaner.split(':')[0]}"))
    return places


def load_classes(settings: dict) -> list:
    """Известные места: раздел «опись» tmp-sweep.yaml и создатели retention.yaml; `$КЛЮЧ` в пути
    подставляется из настроек, место с пустым ключом пропускается, повтор пути — первый."""
    tree = config.корень_дерева() / "harness" / "config"
    survey = yaml.safe_load((tree / "tmp-sweep.yaml").read_text(encoding="utf-8"))["опись"]
    retention = yaml.safe_load((tree / "retention.yaml").read_text(encoding="utf-8")) or {}
    classes = {}
    for place, klass, whose, decision in [survey_place(e, settings) for e in survey] + creator_places(
            retention, settings):
        place = substitute(place, settings)
        if "$" not in place:
            classes.setdefault(place, (place, klass, whose, decision))
    return list(classes.values())


def inside(child: str, parent: str) -> bool:
    return child != parent and child.startswith(parent.rstrip("/") + "/")


def inventory(sizes: dict, classes: list, used_kb: int) -> list:
    """Строка места — его du без вложенных известных мест; «прочее» — занятое df минус верхние места."""
    measured = [c for c in classes if c[0] in sizes]
    places = [c[0] for c in measured]
    rows = []
    for place, klass, whose, decision in measured:
        nested = [p for p in places if inside(p, place) and not any(inside(p, q) and inside(q, place) for q in places)]
        rows.append(Row(klass, (sizes[place] - sum(sizes[p] for p in nested)) // 1024, whose, decision))
    top = [p for p in places if not any(inside(p, q) for q in places)]
    rest_mb = (used_kb - sum(sizes[p] for p in top)) // 1024
    if rest_mb > 0:
        rows.append(Row(OTHER, rest_mb, "чьё — не знаю", WAITING))
    return sorted(rows, key=lambda r: -r.mb)


def survey(cfg: dict) -> tuple:
    """(строки описи, примечание о праве, строка о не измеренном или пусто)."""
    limit = float(argument("--предел-с")) if "--предел-с" in sys.argv else DU_LIMIT_S
    classes = load_classes(cfg)
    sizes, note, late = du_places([c[0] for c in classes], limit)
    names = [klass for place, klass, *_ in classes if place in late]
    late_line = f"не измерено за {limit:g} с: {', '.join(names)}" if names else ""
    return inventory(sizes, classes, df_used_kb()), note, late_line


def gb(mb: float) -> str:
    return f"{mb / 1024:.1f}".replace(".", ",")


def _listing(rows) -> str:
    return ", ".join(f"{r.klass} {gb(r.mb)} ГБ" for r in rows)


def alert_text(pct, freed_mb, rows, repeat_h=24) -> str:
    rows = list(rows)

    def compose() -> str:
        own = [r for r in rows if r.decision != WAITING]
        waiting = [r for r in rows if r.decision == WAITING]
        lines = [f"Диск занят на {pct} %. Уборка убрала {gb(freed_mb)} ГБ."]
        if own:
            lines.append(f"Убирается само: {_listing(own)}.")
        if waiting:
            lines.append(f"Ждут твоего слова: {_listing(waiting)}.")
        lines.append(f"Повторю через {repeat_h:g} ч, раньше — если вырастет на {GROW_PP} %.")
        return "\n".join(lines)

    while len(compose()) > TEXT_LIMIT and rows:
        rows.remove(min(rows, key=lambda r: r.mb))
    return compose()


def argument(name: str) -> str:
    return sys.argv[sys.argv.index(name) + 1]


def settings() -> dict:
    """harness.conf (окружение старше файла) поверх паспорта установки."""
    return {**config.конфиг(config.путь_harness_conf()), **config.конфиг()}


def write_mark(path: Path, pct: int) -> None:
    now = dt.datetime.now(dt.timezone.utc).astimezone().isoformat(timespec="seconds")
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps({"процент": pct, "когда": now}, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)


def alarm(cfg: dict, mark_file: Path) -> int:
    pct, freed = int(argument("--занято")), int(argument("--освобождено"))
    # Умолчание ПОСЛЕ загрузчика: ключа в живом harness.conf может не быть до первого install-new.
    repeat_h = float(cfg.get("DISK_ALERT_REPEAT_H") or DEFAULT_REPEAT_H)
    max_pct = int(cfg.get("DISK_MAX_PCT") or DEFAULT_MAX_PCT)
    mark = read_mark(mark_file)
    verdict = decide(pct, mark, time.time(), max_pct, repeat_h)
    if verdict.kind == "перевзвод":
        mark_file.unlink(missing_ok=True)
    if verdict.kind == "молчу":
        at = dt.datetime.fromtimestamp(mark.when).strftime("%H:%M")
        print(f"молчу: тревога уже отправлена в {at} при {mark.pct} %")
    elif verdict.kind == "весть":
        rows, _, late_line = survey(cfg)
        print(f"весть: {verdict.reason}")
        print(alert_text(pct, freed, rows, repeat_h))
        if late_line:
            print(late_line[:1].upper() + late_line[1:] + ".")
        return 0
    else:
        print(f"{verdict.kind}: {verdict.reason}" if verdict.reason else verdict.kind)
    return EXIT_SILENT


def listing(cfg: dict) -> int:
    rows, note, late_line = survey(cfg)
    if note:
        print(note)
    if late_line:
        print(late_line)
    for r in rows:
        print(f"{r.klass}\t{r.mb}\t{r.whose}\t{r.decision}")
    print(f"опись: {len(rows)} классов, {sum(r.mb for r in rows)} МБ")
    return 0


def main() -> int:
    cfg = settings()
    mark_file = Path(config.heartbeat_dir()) / MARK_NAME
    if "--отправлено" in sys.argv:
        write_mark(mark_file, int(argument("--занято")))
        return 0
    if "--тревога" in sys.argv:
        return alarm(cfg, mark_file)
    if "--опись" in sys.argv:
        return listing(cfg)
    print("ключи: --тревога --занято N --освобождено МБ | --отправлено --занято N | --опись [--предел-с N]",
          file=sys.stderr)
    return EXIT_USAGE


if __name__ == "__main__":
    sys.exit(main())
