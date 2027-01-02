#!/usr/bin/env python3
"""disk-report.py — решение тревоги «диск занят» и опись «где лежит место».

Ничего не удаляет. Метка `$HEARTBEAT_DIR/disk-alert` — JSON {"процент": N, "когда": "<ISO с поясом>"};
её пишет только `--отправлено`, и только после того, как канал принял весть: недоставленная весть
обязана повториться.

    --тревога --занято N --освобождено МБ   первая строка решения, код 0 — шлём весть (текст ниже),
                                            код 3 — молчим; код 4 — владельцу сказать нечего, работа
                                            смене (карточку заводит уборка); другой код — поломка
    --отправлено --занято N                 весть ушла: записать метку
    --кнопки                                просьбы кнопок на советы, показанные в этой вести
    --исполнить                             удалить то, на что нажато «Да», и сказать, сколько освободилось
    --рост                                  код 0 — диск кончится за двое суток, код 3 — нет
    --замер                                 запомнить занятое место: по замерам считается рост
    --опись                                 строки «класс<TAB>МБ<TAB>чьё<TAB>решение» и итог
    --крупнейшее                            одна строка: TOP_ROWS крупнейших мест (уборке по давлению)
    --предел-с N                            предел du описи, с (умолчание DU_LIMIT_S)

Весть сама ничего не меряет: чьё место и что советовать, она берёт из готовой описи
scripts/disk-owners.py. Ключ --опись меряет только известные места — раздел «опись» tmp-sweep.yaml и создатели retention.yaml —
du под nice/ionice и общим пределом; всё прочее — одной строкой «прочее»: занятое по df минус
измеренное. Обход `/` через du вешал слабый сервер (load 52, проверка здоровья без ответа).
«Убирается само» — только место с уборщиком: выключенный выключатель места даёт «ждёт слова».
"""
from __future__ import annotations

import datetime as dt
import glob
import itertools
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path
from typing import NamedTuple

sys.path.insert(0, str(Path(__file__).resolve().parent / "lib"))
import config  # noqa: E402
import copy_layer  # noqa: E402
import delete_list  # noqa: E402
import disk_owners  # noqa: E402
import docker_road  # noqa: E402
import door_subjects  # noqa: E402
import neighbor  # noqa: E402
import owner_word  # noqa: E402
import yaml  # noqa: E402

GROW_PP = 3
DEFAULT_MAX_PCT = "85"
DEFAULT_REPEAT_H = "24"
MARK_NAME = "disk-alert"
# Предел du описи, с: сверх него место называется «не измерено», а тревога уходит без него.
DU_LIMIT_S = 120.0
# Список контейнеров нужен вести при 95 %: docker, не ответивший за это время, её не держит.
DOCKER_LIMIT_S = 10.0
PRIORITY = ("nice", "-n", "19", "ionice", "-c", "3")
STAND_CLASS = "стенды харнеса в /var/tmp"
STAND_SWITCH = "VAR_TMP_SWEEP_ENABLED"
TOP_ROWS = 3
OFFER_ROWS = 5
KEPT_ROWS = 2
STOP_ROWS = 3
# Меньше владельцу не называется: 0,0 ГБ — не новость.
SHOWN_KB = 512 * 1024
CRITICAL_PCT = 95
# О них весть говорит отдельными строками, в «не трогаю» их нет.
HINTED = (disk_owners.UNKNOWN, disk_owners.CACHES, disk_owners.DRAFTS, disk_owners.SESSIONS, "журналы сессий", "временное",
          "docker")
SOON_DAYS = 2
# После «Нет» тот же совет не повторяется месяц.
REFUSED_KEEP = 30 * disk_owners.DAY
DATABASE_IMAGE = re.compile(r"postgres|mysql|maria|mongo|redis|valkey|clickhouse|elastic|influx|minio|qdrant|rabbit|kafka", re.I)
OTHER = "прочее (не знаю чьё)"
# Мягкий потолок канала из TONE.md: сторож принимает и больше, но владелец читает короткое.
TEXT_LIMIT = 700
WAITING = "ждёт слова"
NOT_VISIBLE = "под правом агента: чужое не видно"
EXIT_SILENT = 3
EXIT_TASK = 4
EXIT_USAGE = 2


class Mark(NamedTuple):
    pct: int
    when: float
    level: int = 0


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
        level = int(data.get("срочность", 0))
    except (ValueError, KeyError, TypeError):
        return Unreadable()
    if not isinstance(pct, int) or isinstance(pct, bool) or when.tzinfo is None:
        return Unreadable()
    return Mark(pct, when.timestamp(), level)


BELOW = {
    "нет": Decision("ниже порога", ""),
    "нечитаема": Decision("перевзвод", "метка снята"),
    "есть": Decision("перевзвод", "метка снята"),
}
ABOVE_WITHOUT_MARK = {
    "нет": Decision("весть", "метки нет"),
    "нечитаема": Decision("весть", "метка нечитаема"),
}


def decide(pct, mark, now, max_pct, repeat_h, grow_pp=GROW_PP, level=0) -> Decision:
    mark_kind = "нет" if mark is None else "нечитаема" if isinstance(mark, Unreadable) else "есть"
    if pct < max_pct:
        return BELOW[mark_kind]
    if mark_kind != "есть":
        return ABOVE_WITHOUT_MARK[mark_kind]
    if now - mark.when >= repeat_h * 3600:
        return Decision("весть", f"прошло {repeat_h:g} ч")
    if pct - mark.pct >= grow_pp:
        return Decision("весть", f"рост на {pct - mark.pct} п.п.")
    if level > mark.level:
        return Decision("весть", "срочность выросла")
    return Decision("молчу", "")


def urgency(pct: int, days: float | None) -> int:
    """0 — обычная теснота, 1 — места на двое суток и меньше, 2 — диск вот-вот встанет."""
    if pct >= CRITICAL_PCT:
        return 2
    return int(days is not None and days <= SOON_DAYS)


def du_places(places: list, limit: float) -> tuple:
    """КБ по местам, примечание о праве, места без замера и места, обойдённые за limit не целиком.

    У обойдённого не целиком размер — сумма готовых подкаталогов: нижняя граница честнее, чем молчание, при
    котором разросшийся /tmp уходил в «прочее». stdbuf — чтобы готовые строки не пропали в буфере снятого du.

    Место — отдельный du не дольше трети предела: одно огромное иначе уносит с собой измеренное, а
    вложенное в уже названное du вовсе не печатает — тома docker считались бы образами. Под
    `sudo -n` видно чужое; без права опись честно говорит, что видит меньше. `timeout` стоит внутри
    sudo, чтобы предел снимал сам du, а не только sudo над ним."""
    deadline = time.monotonic() + limit
    prefix, note, sizes, late = ("sudo", "-n"), "", {}, []
    partial: list = []

    def measure(place: str) -> subprocess.CompletedProcess:
        share = max(0.1, min(deadline - time.monotonic(), limit / 3))
        return subprocess.run([*prefix, *PRIORITY, "timeout", "-k", "5", f"{share:g}", "stdbuf", "-oL",
                               "du", "-d1", "-x", "-k", place],
                              capture_output=True, text=True, timeout=share + 30)

    for place in places:
        if time.monotonic() >= deadline:
            late.append(place)
            continue
        proc = measure(place)
        if prefix and proc.returncode and proc.stderr.startswith("sudo:"):
            prefix, note = (), NOT_VISIBLE
            proc = measure(place)
        rows = {path: int(kb) for kb, _, path in (line.partition("\t") for line in proc.stdout.splitlines())
                if kb.isdigit()}
        done = sum(kb for path, kb in rows.items() if os.path.dirname(path) == place)
        if place in rows:
            sizes[place] = rows[place]
        elif proc.returncode == 124 and done:
            sizes[place] = done
            partial.append(place)
        elif proc.returncode == 124:
            late.append(place)
    return sizes, note, late, partial


def df_kb(column: str) -> int:
    words = subprocess.run(["df", "-k", f"--output={column}", "/"], capture_output=True, text=True,
                           timeout=30).stdout.replace("%", " ").split()
    return int(words[-1]) if words and words[-1].isdigit() else 0


def substitute(place: str, values: dict) -> str:
    for key, value in values.items():
        place = place.replace(f"${key}", value)
    return place


def survey_places(entry: dict, values: dict) -> list:
    """Места строки «опись»: маска в пути — по месту на каждую находку, выключенный выключатель
    места превращает решение в «ждёт слова»."""
    place = substitute(entry["путь"], values)
    whose, decision, switch = entry["чьё"], entry["решение"], entry.get("выключатель")
    if switch and values.get(switch) != "1":
        whose, decision = f"{whose}; уборка выключена ({switch})", WAITING
    found = sorted(glob.glob(place)) if "*" in place else [place]
    return [(path, entry["класс"], whose, decision) for path in found]


def stand_places(entry: dict, values: dict) -> list:
    """Объявленные стенды /var/tmp, что лежат сейчас: по месту на каждый, класс общий."""
    enabled = (values.get(STAND_SWITCH) or "1") == "1"
    whose = "харнес" if enabled else f"харнес; уборка выключена ({STAND_SWITCH})"
    decision = f"хозяин {entry['уборщик'].split(':')[0]}" if enabled else WAITING
    try:
        names = sorted(os.listdir(entry["где"]))
    except OSError:
        return []
    return [(f"{entry['где']}/{name}", STAND_CLASS, whose, decision)
            for name in names if re.fullmatch(entry["маска"], name)]


def creator_places(registry: dict, values: dict) -> list:
    """Каталоги и файлы создателей retention.yaml: хозяин — уборщик из дерева харнеса, иначе «ждёт слова»."""
    places = []
    for entry in registry.get("создатели") or []:
        if not isinstance(entry, dict):     # негодную запись называет гейт, опись идёт дальше
            continue
        if entry.get("вид") == "стенд":
            places += stand_places(entry, values)
            continue
        where = substitute(entry.get("где", ""), values)
        if not where.startswith("/") or "$" in where:
            continue
        cleaner = entry.get("уборщик", "")
        outside = cleaner.startswith(("вне харнеса", "нет"))
        places.append((where, entry["имя"], "вне харнеса" if outside else "харнес",
                       entry.get("решение") or (WAITING if outside else f"хозяин {cleaner.split(':')[0]}")))
    return places


def load_classes(settings: dict) -> list:
    """Известные места: раздел «опись» tmp-sweep.yaml и создатели retention.yaml; `$КЛЮЧ` в пути
    подставляется из настроек, место с пустым ключом пропускается, повтор пути — первый."""
    tree = config.корень_дерева() / "harness" / "config"
    data = copy_layer.load_registry("tmp-sweep")
    survey = [*data["опись"], *({"путь": place, "класс": owner, "чьё": "проект", "решение": WAITING}
                                # Корень диска — не место: du по нему обошёл бы всё.
                                for place, owner in disk_owners.own_places(data).items() if place != "/")]
    retention = yaml.safe_load((tree / "retention.yaml").read_text(encoding="utf-8")) or {}
    classes = {}
    for place, klass, whose, decision in [p for e in survey for p in survey_places(e, settings)] + creator_places(
            retention, settings):
        place = substitute(place, settings)
        if "$" not in place:
            classes.setdefault(place, (place, klass, whose, decision))
    # «Ждёт слова» — последним: клоны помощников и чужое в /var/tmp тянут минуты, и предел
    # кончается на них, а не на том, что уберётся само.
    return sorted(classes.values(), key=lambda c: c[3] == WAITING)


def inside(child: str, parent: str) -> bool:
    return child != parent and child.startswith(parent.rstrip("/") + "/")


def merge_classes(rows: list) -> list:
    """Один класс — одна строка: стендов в /var/tmp бывают сотни."""
    merged = {}
    for row in rows:
        key = (row.klass, row.whose, row.decision)
        merged[key] = merged.get(key, 0) + row.mb
    return [Row(klass, mb, whose, decision) for (klass, whose, decision), mb in merged.items()]


def inventory(sizes: dict, classes: list, used_kb: int) -> list:
    """Строка места — его du без вложенных известных мест; «прочее» — занятое df минус верхние места."""
    measured = [c for c in classes if c[0] in sizes]
    places = [c[0] for c in measured]
    rows = []
    for place, klass, whose, decision in measured:
        nested = [p for p in places if inside(p, place) and not any(inside(p, q) and inside(q, place) for q in places)]
        # Обойдённое не целиком бывает меньше своих вложенных.
        rows.append(Row(klass, max(0, sizes[place] - sum(sizes[p] for p in nested)) // 1024, whose, decision))
    rows = merge_classes(rows)
    top = [p for p in places if not any(inside(p, q) for q in places)]
    rest_mb = (used_kb - sum(sizes[p] for p in top)) // 1024
    if rest_mb > 0:
        rows.append(Row(OTHER, rest_mb, "чьё — не знаю", WAITING))
    return sorted(rows, key=lambda r: -r.mb)


def survey(cfg: dict) -> tuple:
    """(строки описи, примечание о праве, строка о не измеренном и измеренном не целиком или пусто)."""
    limit = float(argument("--предел-с")) if "--предел-с" in sys.argv else DU_LIMIT_S
    classes = load_classes({**cfg, **disk_owners.docker_places()})
    sizes, note, late, partial = du_places([c[0] for c in classes], limit)
    lines = []
    for word, missed in (("измерено не целиком", partial), ("не измерено", late)):
        names = dict.fromkeys(klass for place, klass, *_ in classes if place in missed)
        lines += [f"{word} за {limit:g} с: {', '.join(names)}"] if names else []
    return inventory(sizes, classes, df_kb("used")), note, "; ".join(lines)


def gb(mb: float) -> str:
    return f"{mb / 1024:.1f}".replace(".", ",")


def _listing(rows) -> str:
    return ", ".join(f"{r.klass} {gb(r.mb)} ГБ" for r in rows)


def kb_gb(kb: float) -> str:
    return f"{gb(kb / 1024)} ГБ"


def days_word(days: int) -> str:
    if days % 100 in range(11, 15) or days % 10 not in (1, 2, 3, 4):
        return "дней"
    return "день" if days % 10 == 1 else "дня"


def outlook(ahead: disk_owners.Forecast, free_kb: int) -> str:
    """Сколько свободно и на сколько этого хватит."""
    free = f"Свободно {kb_gb(free_kb)}" if free_kb else ""
    if ahead.per_day is None:
        rest = "рост пока неизвестен, замеров меньше суток"
    elif ahead.days is None or ahead.per_day < SHOWN_KB / 10:
        rest = "почти не растёт"
    elif ahead.days < 1:
        rest = f"при нынешнем росте хватит на {max(1, round(ahead.days * 24))} ч"
    else:
        days = int(ahead.days)
        rest = f"растёт на {kb_gb(ahead.per_day)} в сутки, хватит на {days} {days_word(days)}"
    return f"{free}, {rest}." if free else f"{rest[0].upper()}{rest[1:]}."


def age(changed: float, now: float) -> str:
    days = int((now - changed) // disk_owners.DAY)
    return f"не меняли {days} {days_word(days)}"


def offer_line(number: int, row: dict, now: float) -> str:
    facts = row.get("fact") or f"{age(row['changed'], now)}, {row['inside'].split('; ')[0] if 'баз' in row['inside'] else 'никто не берёт'}"
    return f"{number}. {row['name']} — {kb_gb(row['kb'])} — можно удалить: {facts}"


def advice(report: dict | None, offers: list, now: float) -> tuple[list, list]:
    """(главные строки, строки попроще — их снимает предел длины, последние первыми)."""
    if not report:
        return ["Чьё это место, пока не знаю: опись снимаю по частям, когда сервер свободен."], []
    if offers:
        main = ["Советую удалить, кнопка на каждое придёт следом:",
                *(offer_line(number, row, now) for number, row in enumerate(offers, 1))]
    else:
        reason = f" ({report['unproven']})" if report["unproven"] else ""
        main = [f"Удалять советовать нечего{reason}: крупного и заведомо лишнего нет."]
    extra = [f"{row['name']} — {kb_gb(row['kb'])} — {row['advice']}" for row in report["hints"]]
    if extra:
        extra[0] = f"Ещё крупное, без кнопки:\n{extra[0]}"
    kept = [f"{row['name']} {kb_gb(row['kb'])} ({row['why']})" for row in report["kept"][:KEPT_ROWS]]
    if kept:
        extra.append(f"Чьё — не знаю, но трогать не советую: {'; '.join(kept)}.")
    totals = sorted(((kb, owner) for owner, kb in report["totals"].items()
                     if owner not in HINTED and kb >= SHOWN_KB), reverse=True)
    if totals:
        extra.append(f"Не трогаю: {', '.join(f'{owner} {kb_gb(kb)}' for kb, owner in totals)}.")
    if report["unseen_kb"] >= SHOWN_KB:
        extra.append(f"Не видно: {kb_gb(report['unseen_kb'])}{'' if report['root'] else ', у меня нет прав root'}.")
    if report["copied_twice"]:
        extra.append("Базу, похоже, копируют дважды: и продукт, и харнес. Реши, нужны ли обе копии.")
    if report["tmp_kb"] >= SHOWN_KB:
        extra.append(f"Временные файлы — {kb_gb(report['tmp_kb'])}, их уборка выключена: скажи «включи уборку /tmp».")
    return main, [*extra, *([report["cache"]] if report["cache"] else [])]


def stop_line(names: list) -> str:
    listed = f", из контейнеров — {', '.join(names)}" if names else ""
    return f"Чтобы не встала база, предлагаю на время остановить сборки и ночные проверки{listed}. Сам не останавливаю."


def running_names() -> list:
    """Работающие контейнеры, кроме баз: первые STOP_ROWS. docker не ответил — пусто, весть важнее."""
    try:
        done = docker_road.run(("ps", "--format", "{{.Names}}\t{{.Image}}"), DOCKER_LIMIT_S)
    except (OSError, subprocess.TimeoutExpired):
        return []
    rows = [row.split("\t") for row in done.stdout.splitlines() if row.count("\t") == 1] if not done.returncode else []
    return [name for name, image in rows if not DATABASE_IMAGE.search(f"{name} {image}")][:STOP_ROWS]


def refused_lately(subject: str, now: float) -> bool:
    try:
        return owner_word.refused_since(subject, now - REFUSED_KEEP, itself=True) is not None
    except owner_word.НетНосителя:
        return False


def untouched(row: dict) -> bool:
    """То ли на диске, что мерила опись: ей до суток, а владелец решает по её словам. Не проверить — не то."""
    try:
        return not disk_owners.changed_since(row["places"], row["since"])
    except disk_owners.Unproven:
        return False


def fresh_offers(report: dict | None, now: float) -> list:
    """До OFFER_ROWS советов описи, которые ещё в силе: место на диске, не менялось, и «Нет» владельца не было."""
    alive = (row for row in (report or {}).get("offers", [])
             if all(map(os.path.lexists, row.get("paths") or [row["subject"]] * row["subject"].startswith("/")))
             and not refused_lately(row["subject"], now)
             and untouched(row))
    return list(itertools.islice(alive, OFFER_ROWS))


def alert_text(pct, freed_mb, report, offers, ahead, free_kb, now, repeat_h=24, stop="") -> tuple[str, list]:
    """(текст вести, советы, которые в неё вошли): не вошедшему в текст кнопка не положена."""
    offers = list(offers)
    freed = f"Уборка освободила {gb(freed_mb)} ГБ." if freed_mb * 1024 >= SHOWN_KB / 10 else "Уборка места не прибавила."
    head = [f"Диск занят на {pct} %. {outlook(ahead, free_kb)}", *([stop] if stop else []), freed]
    tail = f"Повторю через {repeat_h:g} ч, раньше — если вырастет на {GROW_PP} %."
    main, extra = advice(report, offers, now)

    def compose() -> str:
        return "\n".join([*head, *main, *extra, tail])

    while len(compose()) > TEXT_LIMIT and (extra or len(offers) > 1):
        if extra:
            extra.pop()
        else:
            offers.pop()
            main = advice(report, offers, now)[0]
    return compose(), offers


def ask_buttons(log: Path) -> int:
    """По просьбе на каждый показанный совет; повторный зов ничего не просит."""
    shown = disk_owners.read_json(log / disk_owners.OFFERS, {})
    rows = [] if shown.get("asked") else shown.get("rows", [])
    if rows:
        disk_owners.write_json(log / disk_owners.OFFERS, {**shown, "asked": True})
    asked = 0
    for row in rows:
        if "paths" in row:
            delete_list.save(log, row["paths"])
        code, answer = owner_word.попросить_кнопку("удаление", row["subject"], f"{gb(row['kb'] / 1024)} ГБ, {row['inside']}",
                                                   журнал_просьбы=log)
        asked += code == 0
        if code:
            print(f"кнопка на «{row['name']}» не ушла: {answer}")
    print(f"кнопки: {asked} из {len(rows)}")
    return 0


def delete_approved(log: Path) -> int:
    """Показанное владельцу и отмеченное его «Да» — через дверь удаления; без «Да» не трогается ничего.

    Том стирает сама смена: команда docker обязана пройти сторожа, а он судит команды сессии, не скрипта.
    """
    before, failed = df_kb("used"), 0
    for row in disk_owners.read_json(log / disk_owners.OFFERS, {}).get("rows", []):
        volume = door_subjects.VOLUME_SUBJECT.fullmatch(row["subject"])
        if volume and not untouched(row):
            print(f"не трогаю «{row['name']}»: в том писали после описи, либо его уже нет")
            continue
        if volume:
            print(f"«{row['name']}» — если «Да» нажато, отдельной командой (без него сторож откажет): "
                  f"HARNESS_DATA_DELETE_WHY='Да владельца кнопкой' {volume['command']}")
            continue
        if "paths" in row and not neighbor.модуль("disk-owners").still_extra(row["paths"]):
            print(f"не трогаю «{row['name']}»: целых копий новее уже меньше обещанного")
            continue
        # Список называется целиком, и с исчезнувшими: согласие лежит на хэше всего списка.
        paths = row.get("paths") or [row["subject"]]
        foreign = any(os.lstat(path).st_uid != os.getuid() for path in paths if os.path.lexists(path))
        door = [*(("sudo", "-n") if foreign else ()), sys.executable, "-I",
                str(Path(__file__).resolve().parent / "protected-delete.py"), *paths]
        # Сухой ход судит «Да», но новой кнопки не просит: владельца на то же второй раз не спрашивают.
        verdict = subprocess.run([*door, "--сухо"], capture_output=True, text=True)
        if verdict.returncode:
            print(f"не трогаю «{row['name']}»: {(verdict.stdout + verdict.stderr).strip()[:300]}")
            continue
        done = subprocess.run(door, capture_output=True, text=True)
        print((done.stdout + done.stderr).strip())
        failed += done.returncode != 0
    print(f"освобождено {gb(max(0, before - df_kb('used')) / 1024)} ГБ, занято {df_kb('pcent')} %")
    return int(failed > 0)


def argument(name: str) -> str:
    return sys.argv[sys.argv.index(name) + 1]


def settings() -> dict:
    """harness.conf (окружение старше файла) поверх паспорта установки."""
    return {**config.конфиг(config.путь_harness_conf()), **config.конфиг()}


def write_mark(path: Path, pct: int, level: int) -> None:
    now = dt.datetime.now(dt.timezone.utc).astimezone().isoformat(timespec="seconds")
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps({"процент": pct, "когда": now, "срочность": level}, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)


def outlook_now(log: Path, now: float) -> tuple[disk_owners.Forecast, int]:
    free = df_kb("avail")
    return disk_owners.forecast(disk_owners.read_json(log / disk_owners.HISTORY, []), now, df_kb("used"), free or None), free


def alarm(cfg: dict, mark_file: Path, log: Path) -> int:
    pct, freed = int(argument("--занято")), int(argument("--освобождено"))
    # Умолчание ПОСЛЕ загрузчика: ключа в живом harness.conf может не быть до первого install-new.
    repeat_h = float(cfg.get("DISK_ALERT_REPEAT_H") or DEFAULT_REPEAT_H)
    max_pct = int(cfg.get("DISK_MAX_PCT") or DEFAULT_MAX_PCT)
    mark = read_mark(mark_file)
    now = time.time()
    ahead, free = outlook_now(log, now)
    level = urgency(pct, ahead.days)
    verdict = decide(pct, mark, now, max_pct, repeat_h, level=level)
    if verdict.kind == "перевзвод":
        mark_file.unlink(missing_ok=True)
    if verdict.kind == "молчу":
        at = dt.datetime.fromtimestamp(mark.when).strftime("%H:%M")
        print(f"молчу: тревога уже отправлена в {at} при {mark.pct} %")
    elif verdict.kind == "весть":
        report = disk_owners.report_of(log)
        offers = fresh_offers(report, now)
        if not offers and level < 2:
            print(f"задача: {verdict.reason}, владельцу предложить нечего")
            return EXIT_TASK
        stop = stop_line(running_names()) if level == 2 else ""
        text, shown = alert_text(pct, freed, report, offers, ahead, free, now, repeat_h, stop)
        disk_owners.write_json(log / disk_owners.OFFERS, {"rows": shown, "asked": False})
        print(f"весть: {verdict.reason}")
        print(text)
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


def biggest(cfg: dict) -> int:
    rows, _, late_line = survey(cfg)
    print("; ".join([f"крупнее всего: {_listing(rows[:TOP_ROWS])}", *([late_line] if late_line else [])]))
    return 0


def main() -> int:
    cfg = settings()
    mark_file, log = Path(config.heartbeat_dir()) / MARK_NAME, Path(config.log_dir())
    if "--отправлено" in sys.argv:
        pct = int(argument("--занято"))
        write_mark(mark_file, pct, urgency(pct, outlook_now(log, time.time())[0].days))
        return 0
    if "--тревога" in sys.argv:
        return alarm(cfg, mark_file, log)
    if "--кнопки" in sys.argv:
        return ask_buttons(log)
    if "--исполнить" in sys.argv:
        return delete_approved(log)
    if "--рост" in sys.argv:
        ahead, free = outlook_now(log, time.time())
        print(outlook(ahead, free))
        return 0 if urgency(0, ahead.days) else EXIT_SILENT
    if "--замер" in sys.argv:
        disk_owners.add_sample(log, time.time(), df_kb("used"))
        return 0
    if "--опись" in sys.argv:
        return listing(cfg)
    if "--крупнейшее" in sys.argv:
        return biggest(cfg)
    print("ключи: --тревога --занято N --освобождено МБ | --отправлено --занято N | --кнопки | --исполнить | --рост | --замер | --опись [--предел-с N] | "
          "--крупнейшее [--предел-с N]",
          file=sys.stderr)
    return EXIT_USAGE


if __name__ == "__main__":
    sys.exit(main())
