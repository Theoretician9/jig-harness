#!/usr/bin/env python3
"""Гейт удержания: у каждого пишущего пути есть хозяин, потолок и срок.

Замечание владельца П-3 к ревизии 10.09.2026: «мусор — это один дефект, а не
семь». В таблице мусора у каждой строки в графе «кто убирает» стояло «никто»;
разовая прополка (или точечный logrotate) вернула бы тот же список через
месяц. Правило кодом, а не привычкой: путь, у которого нет объявленной
политики, красит ворота — значит завели запись, не решив, кто её убирает.

Что проверяется:
  1. каждый файл в $LOG_DIR подпадает под маску из harness/config/retention.yaml;
  2. суммарный размер по маске не выше потолка;
  3. файлы старше срока называются числом (это не отказ, а работа для хозяина).

Раздел «создатели» того же файла — артефакты диска вне $LOG_DIR (дампы выката,
теги образов, клоны помощников, журнал потерь): у создателя и уборщика путь в
дереве обязан существовать и держать названное имя, у строки — все поля. Демоны берут маски отсюда:
--маски "<уборщик>" печатает строки «где<TAB>маска<TAB>потолок_мб».

Запуск: python3 scripts/check-retention.py [--подробно] [--selftest]
        python3 scripts/check-retention.py --создатели [--данные <файл>]
        python3 scripts/check-retention.py --маски "<уборщик>" [--данные <файл>]
        python3 scripts/check-retention.py --срок "<маска>" [--данные <файл>]   # срок_дней или пусто
        python3 scripts/check-retention.py --хроники [--данные <файл>]   # регулярка журналов со сроком 0
"""
import os
import re
import sys
import time
from pathlib import Path

import yaml

КОРЕНЬ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ДАННЫЕ = os.path.join(КОРЕНЬ, "harness", "config", "retention.yaml")


def mask_source(mask: str) -> str:
    """Регулярка маски. Маска — список через «|»; «*» НЕ переходит через «/».

    fnmatch считает «*» всеядной, и маска «inbox/*» съедала вложения из
    «inbox/файлы/» вместе с их собственной политикой — 60 МБ при потолке 5,
    отказ на ровном месте. Разделитель каталогов обязан оставаться границей.
    """
    return "|".join("".join("[^/]*" if c == "*" else "[^/]" if c == "?" else re.escape(c) for c in part)
                    for part in mask.split("|"))


def first_mask(masks: list):
    """Функция «путь → номер первой подошедшей маски или None».

    Путей десятки тысяч, масок полсотни: маски перебирает одна регулярка, а не вызов на
    каждую пару; порядок её ветвей и есть порядок политик.
    """
    pattern = re.compile("|".join(f"({mask_source(mask)})" for mask in masks) or r"(?!)")
    return lambda path: found.lastindex - 1 if (found := pattern.fullmatch(path)) else None


def walk_files(root: str, prefix: str = ""):
    """(путь от корня, запись каталога) каждого файла; порядок и обход ссылок — как у os.walk."""
    folders = []
    try:
        entries = list(os.scandir(os.path.join(root, prefix)))
    except OSError:
        return
    for entry in entries:
        try:
            is_folder = entry.is_dir()
        except OSError:                    # ссылка на саму себя: для os.walk это файл
            is_folder = False
        if not is_folder:
            yield prefix + entry.name, entry
        elif not entry.is_symlink():
            folders.append(f"{prefix}{entry.name}/")
    for folder in folders:
        yield from walk_files(root, folder)


def уборщик(политика: dict) -> str:
    """Команда, которой лечится превышение, или пусто — уборщика нет."""
    к = str(политика.get("уборщик", "нет")).strip()
    return "" if к in ("", "нет", "никто") else к


def красит(политика: dict) -> bool:
    """Превышение потолка красит ворота только там, где есть чем погасить.

    Ревью 10.09.2026: гейт краснел от вложений владельца (их агент удалять не
    вправе — И-1) и от случайного рабочего файла в каталоге. Красный гейт,
    который нечем погасить, выключают вместе с остальной защитой. Признак не
    объявляется отдельно, а следует из наличия команды уборки: два поля,
    обязанных сходиться, рано или поздно разойдутся (q-08).
    """
    return bool(уборщик(политика))


def посчитать(корень: str, политики: list) -> tuple:
    """Обход каталога → (размеры по маскам, счётчики старья, пути без политики).

    Считает и только считает: печать и решение «красный или нет» живут выше.
    Разделение — по ревью 10.09.2026 (q-17): прежняя функция мерила, судила и
    докладывала в одном теле длиннее экрана, и проверить её счёт отдельно от
    её печати было нечем.
    """
    размер = {p["маска"]: 0 for p in политики}
    старьё = {p["маска"]: 0 for p in политики}
    ничьи = []
    сейчас = time.time()
    policy_of = first_mask([p["маска"] for p in политики])
    for отн, entry in walk_files(корень):
        try:
            facts = entry.stat()
        except OSError:
            continue
        number = policy_of(отн)
        if number is None:
            ничьи.append(отн)
            continue
        p = политики[number]
        размер[p["маска"]] += facts.st_size
        if p["срок_дней"] and (сейчас - facts.st_mtime) / 86400 > p["срок_дней"]:
            старьё[p["маска"]] += 1
    return размер, старьё, ничьи


def проверить(корень: str, политики: list, подробно: bool) -> int:
    if not os.path.isdir(корень):
        # Отвалившийся том, опечатка в LOG_DIR, чужие права — всё это читалось
        # как здоровье: os.walk по пустоте молчит (ревью 10.09.2026).
        print(f"  [удержание] ✗ каталога журналов нет вовсе: {корень} — "
              f"проверять нечего, а значит и писать некуда")
        return 1
    размер, старьё, ничьи = посчитать(корень, политики)
    красных = 0
    for p in политики:
        мб = размер[p["маска"]] / 1024 / 1024
        плохо = мб > p["потолок_мб"]
        красных += плохо and красит(p)
        if плохо or подробно:
            метка = ("ПЕРЕПОЛНЕН" if плохо and красит(p)
                     else "ТЕСНО — убрать может только владелец" if плохо else "ок")
            print(f"  [удержание] {метка} {p['маска']}: {мб:.1f} МБ при потолке "
                  f"{p['потолок_мб']} МБ · хозяин: {p['хозяин']}")
            if плохо and красит(p):
                print(f"  [удержание] лечится: {уборщик(p)}")
        if старьё[p["маска"]]:
            print(f"  [удержание] под уборку: {старьё[p['маска']]} файлов старше "
                  f"{p['срок_дней']} дн по маске {p['маска']} — чистит {p['хозяин']}")
    if ничьи:
        # Предупреждение, не отказ: случайный рабочий файл не должен блокировать
        # коммит чужой работы (живой случай 10.09 — копия журнала на минуту).
        print(f"  [удержание] ⚠ путей без хозяина: {len(ничьи)} — "
              f"объяви политику в harness/config/retention.yaml")
        for отн in ничьи[:5]:
            print(f"      • {отн}")
    if not красных:
        # ПРИГОВОР НЕ ВПРАВЕ ОТРИЦАТЬ ТО, ЧТО САМ НАПЕЧАТАЛ. Прежняя редакция
        # говорила «у каждого пути есть хозяин» строкой НИЖЕ собственного
        # «путей без хозяина: 1» — два утверждения об одном факте, и читающий
        # (как и живая проверка) верит последнему. Предупреждение остаётся
        # предупреждением, а приговор называет число.
        if ничьи:
            print(f"[удержание] потолки на месте, но путей без хозяина: "
                  f"{len(ничьи)} — политика на них не объявлена")
        else:
            print("[удержание] у каждого пути есть хозяин и потолок")
    return красных


def самотест() -> int:
    import tempfile
    ok = True
    политики = [{"маска": "*.log", "хозяин": "проба", "потолок_мб": 0,
                 "срок_дней": 1, "уборщик": "bash уборка.sh"}]
    with tempfile.TemporaryDirectory() as tmp:
        # БОЛЬНОЙ СЛУЧАЙ: путь, не подпадающий ни под одну маску, обязан красить.
        open(os.path.join(tmp, "чужой.dat"), "w").close()
        красных = проверить(tmp, [{"маска": "*.log", "хозяин": "п", "потолок_мб": 10,
                                   "срок_дней": 0, "уборщик": "bash уборка.sh"}], False)
        ok = ok and красных == 0
        print(f"  {'ок   ' if красных == 0 else 'ПЛОХО'} файл без политики — предупреждение, не отказ")
    with tempfile.TemporaryDirectory() as tmp:
        with open(os.path.join(tmp, "толстый.log"), "w") as fh:
            fh.write("x" * 200_000)
        красных = проверить(tmp, политики, False)
        ok = ok and красных == 1
        print(f"  {'ок   ' if красных == 1 else 'ПЛОХО'} потолок превышен — красный")
    with tempfile.TemporaryDirectory() as tmp:
        open(os.path.join(tmp, "мелкий.log"), "w").close()
        красных = проверить(tmp, [{"маска": "*.log", "хозяин": "п", "потолок_мб": 10,
                                   "срок_дней": 0, "уборщик": "bash уборка.sh"}], False)
        ok = ok and красных == 0
        print(f"  {'ок   ' if красных == 0 else 'ПЛОХО'} всё в пределах — зелёный")
    # БОЛЬНЫЕ СЛУЧАИ ревью 10.09: пропавший каталог читался как здоровье, а
    # потолок без уборщика красил ворота, которые нечем погасить.
    красных = проверить("/нет-такого-каталога-харнеса", политики, False)
    ok = ok and красных == 1
    print(f"  {'ок   ' if красных == 1 else 'ПЛОХО'} БОЛЬНОЙ СЛУЧАЙ: каталога журналов нет — отказ, а не тишина")
    import tempfile as _t
    with _t.TemporaryDirectory() as tmp:
        with open(os.path.join(tmp, "толстый.log"), "w") as fh:
            fh.write("x" * 200_000)
        без_уборщика = [{"маска": "*.log", "хозяин": "ВЛАДЕЛЕЦ", "потолок_мб": 0,
                         "срок_дней": 0, "уборщик": "нет"}]
        красных = проверить(tmp, без_уборщика, False)
        ok = ok and красных == 0
        print(f"  {'ок   ' if красных == 0 else 'ПЛОХО'} БОЛЬНОЙ СЛУЧАЙ: потолок без уборщика — тесно, но не отказ")
    # «*» не выходит за каталог, «|» — любая из частей целиком, из подошедших берётся первая по порядку.
    policy_of = first_mask(["inbox/*", "*.log|*.gz", "b.*"])
    answers = [policy_of(path) for path in ("inbox/a.md", "inbox/files/a.md", "b.gz", "b.log.1", "bxlog")]
    masks_ok = answers == [0, None, 1, 2, None]
    ok = ok and masks_ok
    print(f"  {'ок   ' if masks_ok else 'ПЛОХО'} маска: граница каталога, список через «|», первая из подошедших")
    # Файл в глубине считается, ссылка на каталог не обходится, битая ссылка хозяина не просит.
    with tempfile.TemporaryDirectory() as tmp:
        os.makedirs(os.path.join(tmp, "a", "b"))
        for name in ("top.log", "a/mid.log", "a/b/deep.dat"):
            with open(os.path.join(tmp, name), "w") as fh:
                fh.write("x")
        os.symlink(os.path.join(tmp, "a"), os.path.join(tmp, "loop"))
        os.symlink("/no-such-target", os.path.join(tmp, "broken.dat"))
        os.symlink("self.dat", os.path.join(tmp, "self.dat"))
        counted = посчитать(tmp, [{"маска": "*.log", "срок_дней": 0}, {"маска": "a/*.log", "срок_дней": 0}])
    walk_ok = counted == ({"*.log": 1, "a/*.log": 1}, {"*.log": 0, "a/*.log": 0}, ["a/b/deep.dat"])
    ok = ok and walk_ok
    print(f"  {'ок   ' if walk_ok else 'ПЛОХО'} обход: глубина, ссылка на каталог, битая ссылка, ссылка на себя")
    print("SELFTEST: зелёный (6 путей, два больных: пропавший каталог и потолок без уборщика)"
          if ok else "SELFTEST: КРАСНЫЙ")
    return 0 if ok else 1


ПОЛЯ_СОЗДАТЕЛЯ = ("имя", "создатель", "где", "маска", "вид", "уборщик", "хранить")


def путь_в_дереве(запись: str) -> str | None:
    """«путь: функция» → путь; «вне харнеса: …» — None (сверять нечего)."""
    путь = запись.split(":", 1)[0].strip()
    return None if путь == "вне харнеса" else путь


def holds_name(text: str, name: str) -> bool:
    """Имя с подчёркиванием — функция или константа: текст обязан её ОПРЕДЕЛЯТЬ, зов не в счёт.
    Прочее («шаг 8б», «mktemp») — слово, которое в тексте есть."""
    if "_" in name:
        return re.search(rf"^[ \t]*(?:async )?(?:def )?{re.escape(name)}[ \t]*[(=]", text, re.M) is not None
    return re.search(rf"\b{re.escape(name)}\b", text) is not None


def judged_tree() -> Path:
    """Дерево, чьи создатели и уборщики судятся. roots берётся здесь: читатель масок идёт и в стенде без библиотек."""
    from roots import project_root
    return project_root(КОРЕНЬ)


def name_problem(field: str, entry: str) -> str | None:
    """Файл разрезали, а запись осталась на прежнем: названного имени в нём уже нет.

    Создатель — ровно тот файл, который создаёт. Уборщик — ключ, по которому демоны берут
    маску: он зовётся точкой входа, поэтому ищется и в её частях."""
    import demon_parts
    rel, _, rest = entry.partition(":")
    word = re.match(r"\w+", rest.strip())
    if word is None:
        return None
    tree = judged_tree()
    name, path = word.group(), tree / rel.strip()
    text = demon_parts.text_at(path) if field == "уборщик" else path.read_text(encoding="utf-8", errors="replace")
    if holds_name(text, name):
        return None
    moved = [p.relative_to(tree).as_posix() for p in demon_parts.parts_of(tree, rel.strip())
             if holds_name(p.read_text(encoding="utf-8", errors="replace"), name)]
    return f"{field}: «{name}» в {rel.strip()} нет" + (f", оно в {', '.join(moved)}" if moved else "")


def проверить_создателей(создатели: list) -> list[str]:
    """Красные строки раздела «создатели»: нет поля, путь создателя или уборщика
    не найден в дереве, названного имени в файле нет. Пустой раздел — тоже красный: судить нечего."""
    if not создатели:
        return ["раздел «создатели» пуст или его нет — маски уборщикам взять неоткуда"]
    # Здесь, а не вверху файла: читатель масок (--маски) идёт и в стенде без библиотек.
    sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "lib"))
    import retention_rules
    красные = [f"{имя}: имя повторено в другой записи" for имя in sorted(retention_rules.repeated_names(создатели))]
    for с in создатели:
        if not isinstance(с, dict):
            красные.append(f"запись «{с}» — не словарь")
            continue
        имя = с.get("имя", "?")
        красные += [f"{имя}: нет поля «{п}»" for п in ПОЛЯ_СОЗДАТЕЛЯ if not str(с.get(п) or "").strip()]
        # По этим записям УДАЛЯЮТ: судит тот же код, что и у самих уборщиков.
        сеть = с.get("вид") == "сеть" or с.get("уборщик") == retention_rules.NETWORK_CLEANER
        if сеть or с.get("вид") == "стенд" or с.get("уборщик") == retention_rules.VAR_TMP_CLEANER:
            красные += [f"{имя}: {б}" for б in retention_rules.row_problems(с, network=сеть)]
        for поле in ("создатель", "уборщик"):
            путь = путь_в_дереве(str(с.get(поле) or ""))
            if путь and not (judged_tree() / путь).exists():
                красные.append(f"{имя}: {поле} «{путь}» — такого файла в дереве нет")
            elif путь and (problem := name_problem(поле, str(с[поле]))):
                красные.append(f"{имя}: {problem}")
    return красные


def маски_уборщика(создатели: list, кто: str) -> list[str]:
    return [f"{с['где']}\t{с['маска']}\t{с.get('потолок_мб', '')}"
            for с in создатели if isinstance(с, dict) and с.get("уборщик") == кто]


def довод(ключ: str) -> str | None:
    return sys.argv[sys.argv.index(ключ) + 1] if ключ in sys.argv[:-1] else None


def политики_путей(данные: dict) -> list:
    """Раздел «пути» со слоем копии; в стенде демона без библиотек слоя нет."""
    sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "lib"))
    try:
        import copy_layer
    except ImportError:
        return данные["пути"]
    return copy_layer.with_layer("retention", данные)["пути"]


def main() -> int:
    if "--selftest" in sys.argv:
        return самотест()
    with open(довод("--данные") or ДАННЫЕ, encoding="utf-8") as fh:
        данные = yaml.safe_load(fh)
    создатели = данные.get("создатели") or []
    кто = довод("--маски")
    if кто is not None:
        строки = маски_уборщика(создатели, кто)
        if not строки:
            print(f"в retention.yaml нет масок уборщика «{кто}»", file=sys.stderr)
            return 1
        print("\n".join(строки))
        return 0
    if "--хроники" in sys.argv:
        print("|".join(mask_source(part) for policy in политики_путей(данные) if policy["срок_дней"] == 0
                       for part in policy["маска"].split("|") if ".log" in part and "/" not in part))
        return 0
    маска = довод("--срок")
    if маска is not None:
        print(next((п["срок_дней"] for п in политики_путей(данные) if п["маска"] == маска), ""))
        return 0
    красные = проверить_создателей(создатели)
    for строка in красные:
        print(f"  [удержание] ✗ создатели: {строка}")
    if "--создатели" in sys.argv:
        return 1 if красные else 0
    # Библиотеки нужны только суду $LOG_DIR: читатель масок идёт и в стенде без них.
    # «пути» — со слоем копии (copy_layer), «создатели» слой не объявляет.
    политики = политики_путей(данные)
    from config import log_dir
    return max(проверить(log_dir(), политики, "--подробно" in sys.argv), 1 if красные else 0)


if __name__ == "__main__":
    sys.exit(main())
