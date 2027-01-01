#!/usr/bin/env python3
"""Разбор файла проверок продукта и записка тестов для двери выката.

CLI (подкоманды — данные, не идентификаторы):
  наборы <файл> [--только "<имена>"]      -> JSON-массив наборов в порядке файла
  по-длительности <журнал>                -> stdin JSON-массив наборов, stdout он же
                                             по возрастанию длительности из журнала
  хэш-образа <файл> <набор> <корень>      -> sha256(install + манифесты)[:12]
  хэш-файла <файл>                        -> sha256 файла вместе со своими наборами копии
  записка <журнал> <sha> <хэш файла> <только> -> "путь\\tts" или пусто
  записка-собрать                         -> stdin JSON, stdout data записки
  службы <файл.sh>...                     -> общий отсортированный список SERVICES
  записи-повтора <каталог>                -> по строке JSON на запись плагина повтора; принятые из
                                             каталога снимаются
Любой отказ: код 1, слова в stderr, пустой stdout.

Необязательные поля набора в файле проверок продукта (нет поля — ключ harness.conf или прежнее поведение):
  memory_g, cpus, pids, stall_s   пределы контейнера и тишины; старше ключей STACK_CHECK_*, но не выше
                                  потолка машины (STACK_CHECK_MEMORY_MAX, STACK_CHECK_PIDS_MAX)
  paths: [путь, …]                входы набора: память зелёных шагов судит их и manifests, а не всё
                                  дерево коммита
  independent_steps: true         шаги не опираются на след прежних: зелёные берутся из памяти по одному,
                                  а не только набором целиком
  retry_failed, flaky_runs        порог повтора упавших; сколько запусков подряд флейк терпим (3)
  шаг.parts: {collect, chunk, max_parallel, memory, solo, retry_max}
                                  шаг частями: collect печатает тест-файлы, cmd получает PART_FILES,
                                  solo — повтор одного упавшего теста с RETRY_ID, retry_max — сколько
                                  упавших повторять (без поля 0 — ни одного); со стендом нельзя.
                                  Повтор спасает часть, только если cmd — один pytest без порога покрытия
                                  («cd x && pytest …» годится): код 1 линтера, второго pytest или
                                  --cov-fail-under в той же команде он закрасил бы, и там retry_max — 0
"""
import hashlib
import itertools
import json
import os
import re
import stat
import sys
from pathlib import Path

import yaml

SERVICES_RE = re.compile(r'^\s*SERVICES="([^"]*)"', re.M)
STANDS = ("none", "pg-redis")
SUITE_KEYS = ("name", "base", "install", "manifests", "steps")
PARTS_KEYS = ("collect", "chunk", "max_parallel", "memory", "solo", "retry_max")
OWN_CHECKS = "door-checks.local.yaml"  # свои наборы копии в каталоге её слоя
PARTS_RETRY_MAX = 0  # повтор красит красное зелёным: включает его автор набора
PARTS_MEMORY = re.compile(r"^[0-9]+[kmg]$")
# Подготовка (cd, export), переменные и обёртки запуска, затем pytest и его доводы без знаков оболочки.
LONE_PYTEST = re.compile(
    r"(?:(?:cd|export)\s[^;|&\n`(]*&&\s*)*(?:\w+=[^\s;|&`(]*\s+)*"
    r"(?:(?:exec|env|timeout\s+\S+|(?:uv|poetry|pipenv|pdm)\s+run)\s+)*(?:\S*python[0-9.]*\s+-m\s+)?"
    r"(?:[^\s;|&`(]*/)?(?:pytest|py\.test)(?:\s[^;|&\n]*)?")
RETRY_RECORD_BYTES = 1 << 20
RETRY_RECORDS = 1000  # записей за шаг: одна на процесс pytest; больше — уже не записи плагина


class Refusal(Exception):
    pass


def is_int(value, low):
    return isinstance(value, int) and not isinstance(value, bool) and value >= low


def is_tree_paths(value):
    # Путь вне дерева или не строка сделал бы ключ памяти набора несравнимым с кодом, который он читает.
    return isinstance(value, list) and all(
        isinstance(p, str) and p and not p.startswith("/") and ".." not in Path(p).parts for p in value)


def parse_parts(parts, suite):
    # Опечатка в parts (chunk 0, «3G») иначе молча гнала бы набор одним куском или роняла docker.
    where = f"набор {suite}: parts"
    if not isinstance(parts, dict):
        raise Refusal(f"{where} — нужен словарь")
    extra = sorted(set(parts) - set(PARTS_KEYS))
    if extra:
        raise Refusal(f"{where}: лишний ключ {' '.join(extra)}")
    for key in ("collect", "solo"):
        if not isinstance(parts.get(key), str) or not parts[key].strip():
            raise Refusal(f"{where}: {key} — нужна непустая команда")
    for key, low in (("chunk", 1), ("max_parallel", 1), ("retry_max", 0)):
        # retry_max не обязателен: умолчание дописывается ниже.
        if (key in parts or key != "retry_max") and not is_int(parts.get(key), low):
            raise Refusal(f"{where}: {key} {parts.get(key)!r} — нужно целое не меньше {low}")
    if not isinstance(parts.get("memory"), str) or not PARTS_MEMORY.match(parts["memory"]):
        raise Refusal(f"{where}: memory {parts.get('memory')!r} — вида 3g (строчная единица k, m или g)")
    return {**parts, "retry_max": parts.get("retry_max", PARTS_RETRY_MAX)}


def is_lone_pytest(cmd, env):
    # Код 1 обязан значить «упали тесты из сводки» и ничто другое, поэтому команда целиком — один вызов
    # pytest; до него — только cd и export. Любой сосед (линтер, второй pytest, скрипт, что гонит pytest сам)
    # дал бы свой код 1 или не дал бы дойти до красного теста. Знак в кавычках (-k "a|b") — тоже отказ:
    # лишнее красное, не зелёное.
    text = re.sub(r"[0-9]*>&[0-9]", "", str(cmd).strip())
    return bool(LONE_PYTEST.fullmatch(text)) and "--cov-fail-under" not in f"{cmd} {env.get('PYTEST_ADDOPTS', '')}"


def parse_step(step, suite):
    # Шаг без cmd стал бы пустым docker run, который «проходит».
    if not isinstance(step, dict) or not step.get("cmd"):
        raise Refusal(f"набор {suite}: шаг без cmd")
    env = step.get("env") or {}
    if not isinstance(env, dict):
        raise Refusal(f"набор {suite}: env шага — нужен словарь")
    # Дверь читает env построчно: хвост после перевода строки стал бы отдельным «-e ИМЯ» без значения,
    # и docker взял бы его из окружения двери.
    for key, value in env.items():
        if "\n" in str(key) or "\n" in str(value):
            raise Refusal(f"набор {suite}: env шага, {str(key)!r}: перевод строки не поддержан")
    parsed = {"dir": step.get("dir", "."), "cmd": step["cmd"], "env": env}
    if "parts" in step:
        parsed["parts"] = parse_parts(step["parts"], suite)
        if parsed["parts"]["retry_max"] and not is_lone_pytest(step["cmd"], env):
            print(f"набор {suite}: parts: cmd — не один pytest без порога покрытия, повтора упавших не будет", file=sys.stderr)
            parsed["parts"]["retry_max"] = 0
            parsed["retry_off"] = True  # дверь скажет о потерянном повторе у красного набора
    return parsed


def parse_suite(raw):
    name = raw.get("name") if isinstance(raw, dict) else None
    if not name:
        raise Refusal("набор без name")
    # Имя — часть путей журнала, итога и спеки на хосте двери.
    if re.search(r"[/\\]|\.\.", str(name)) or not str(name).isprintable():
        raise Refusal(f"имя набора {name!r}: разделитель пути, «..» и управляющие знаки нельзя")
    for key in SUITE_KEYS:
        if key not in raw:
            raise Refusal(f"набор {name}: нет ключа {key}")
    # manifests входят в ключ памяти только вместе с paths; без paths ключ — всё дерево.
    if "paths" in raw and not is_tree_paths(raw["manifests"]):
        raise Refusal(f"набор {name}: manifests {raw['manifests']!r} — нужен список путей от корня дерева")
    if not raw["steps"]:
        raise Refusal(f"набор {name}: нет шагов")
    stand = raw.get("stand", "none")
    timeout_s = raw.get("timeout_s", 900)
    # Пределы без умолчаний: нет поля — предел даёт ключ harness.conf (DCHK_LIMITS двери);
    # умолчание, дописанное здесь, сделало бы ключ машины мёртвым.
    limits = {key: raw[key] for key in ("stall_s", "memory_g", "cpus", "pids") if key in raw}
    stall_s, memory_g, cpus, pids = (limits.get(key, 1) for key in ("stall_s", "memory_g", "cpus", "pids"))
    # Опечатка в stand тихо запустила бы набор без стенда; timeout_s не число
    # сломал бы предел прогона уже в двери.
    if stand not in STANDS:
        raise Refusal(f"набор {name}: stand {stand!r} не из {' '.join(STANDS)}")
    if isinstance(timeout_s, bool) or not isinstance(timeout_s, int) or timeout_s <= 0:
        raise Refusal(f"набор {name}: timeout_s {timeout_s!r} — нужно положительное целое")
    # stall_s — предел по зависанию (нет движения в журнале), timeout_s — потолок.
    if isinstance(stall_s, bool) or not isinstance(stall_s, int) or stall_s <= 0:
        raise Refusal(f"набор {name}: stall_s {stall_s!r} — нужно положительное целое")
    # Память и ядра контейнера — данные набора: тяжёлому набору нужна параллель.
    if isinstance(memory_g, bool) or not isinstance(memory_g, int) or memory_g <= 0:
        raise Refusal(f"набор {name}: memory_g {memory_g!r} — нужно положительное целое (ГБ)")
    if isinstance(cpus, bool) or not isinstance(cpus, (int, float)) or cpus <= 0:
        raise Refusal(f"набор {name}: cpus {cpus!r} — нужно положительное число")
    # Потолок процессов: потоки ffmpeg/chromium считаются в pids, параллельным частям нужно больше.
    if isinstance(pids, bool) or not isinstance(pids, int) or pids <= 0:
        raise Refusal(f"набор {name}: pids {pids!r} — нужно положительное целое")
    retry_failed = raw.get("retry_failed")
    # Порог повтора упавших внутри прогона: 0 — выключено; без ключа — порог двери.
    if retry_failed is not None and (isinstance(retry_failed, bool) or not isinstance(retry_failed, int) or retry_failed < 0):
        raise Refusal(f"набор {name}: retry_failed {retry_failed!r} — нужно целое не меньше 0")
    flaky_runs = raw.get("flaky_runs")
    paths = raw.get("paths")
    if paths is not None and (not paths or not is_tree_paths(paths)):
        raise Refusal(f"набор {name}: paths {paths!r} — нужен непустой список путей от корня дерева")
    if flaky_runs is not None and (isinstance(flaky_runs, bool) or not isinstance(flaky_runs, int) or flaky_runs < 0):
        raise Refusal(f"набор {name}: flaky_runs {flaky_runs!r} — нужно целое не меньше 0")
    independent = raw.get("independent_steps")
    if independent is not None and not isinstance(independent, bool):
        raise Refusal(f"набор {name}: independent_steps {independent!r} — нужно true или false")
    steps = [parse_step(s, name) for s in raw["steps"]]
    # Части идут из образа commit контейнера набора; у стенда pg-redis сеть стенда подключается к
    # контейнеру набора, а не к образу — части её не получили бы.
    if stand == "pg-redis" and any("parts" in s for s in steps):
        raise Refusal(f"набор {name}: parts не поддержан со стендом pg-redis")
    suite = {"name": name, "base": raw["base"], "install": raw["install"],
             "manifests": raw["manifests"], "stand": stand, "timeout_s": timeout_s, **limits,
             "steps": steps}
    # По image дверь решает, на каком образе идёт набор (артефакт этапа B или свой).
    if retry_failed is not None:
        suite["retry_failed"] = retry_failed
    if flaky_runs is not None:
        suite["flaky_runs"] = flaky_runs
    if paths is not None:
        suite["paths"] = paths
    if independent is not None:
        suite["independent_steps"] = independent
    if raw.get("image"):
        suite["image"] = raw["image"]
    return suite


def own_checks_file():
    """Файл своих наборов копии или None."""
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import copy_layer
    folder = copy_layer.layer_dir()
    path = Path(folder) / OWN_CHECKS if folder else None
    return path if path and path.exists() else None


def load_suites(path):
    own = own_checks_file()
    raw = read_suites(path) + (read_suites(own) if own else [])
    suites = [parse_suite(r) for r in raw]
    names = [s["name"] for s in suites]
    dups = sorted({n for n in names if names.count(n) > 1})
    if dups:
        raise Refusal(f"повтор имени набора: {' '.join(dups)}")
    # Контейнеры частей и соло зовутся «<набор>-p<k>» и «<набор>-s<k>-<i>»: такой сосед носил бы имя части.
    for suite in suites:
        taken = re.compile(re.escape(str(suite["name"])) + r"-(p[0-9]+|s[0-9]+-[0-9]+)")
        clash = [n for n in names if taken.fullmatch(str(n))]
        if clash and any("parts" in s for s in suite["steps"]):
            raise Refusal(f"имя набора {clash[0]} занято частями набора {suite['name']}")
    return suites


def read_suites(path):
    try:
        data = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    except OSError as exc:
        raise Refusal(f"файл проверок не прочитан: {path}: {exc}")
    except yaml.YAMLError as exc:
        # Текст ошибки YAML несёт строку файла, а отказ уходит в журнал выката.
        mark = getattr(exc, "problem_mark", None)
        raise Refusal(f"файл проверок не разобран: {path}" + (f", строка {mark.line + 1}" if mark else ""))
    # Пустой список — провал: ноль наборов не должен сойти за «всё зелено».
    raw = data.get("suites") if isinstance(data, dict) else None
    if not raw or not isinstance(raw, list):
        raise Refusal(f"в {path} нет наборов suites")
    return raw


def cmd_suites(args):
    only = []
    if "--только" in args:
        at = args.index("--только")
        only = args[at + 1].split() if at + 1 < len(args) else []
        args = args[:at]
    suites = load_suites(args[0])
    unknown = sorted(set(only) - {s["name"] for s in suites})
    if unknown:
        raise Refusal(f"неизвестные наборы в --только: {' '.join(unknown)}")
    chosen = [s for s in suites if not only or s["name"] in only]
    print(json.dumps(chosen, ensure_ascii=False))


def cmd_image_hash(args):
    path, name, root = args
    suite = next((s for s in load_suites(path) if s["name"] == name), None)
    if suite is None:
        raise Refusal(f"нет набора {name} в {path}")
    digest = hashlib.sha256(suite["install"].encode("utf-8"))
    for manifest in suite["manifests"]:
        try:
            digest.update((Path(root) / manifest).read_bytes())
        except OSError:
            raise Refusal(f"нет манифеста {manifest} в {root}")
    print(digest.hexdigest()[:12])


def cmd_file_hash(args):
    try:
        own = own_checks_file()
        print(hashlib.sha256(Path(args[0]).read_bytes() + (own.read_bytes() if own else b"")).hexdigest())
    except OSError as exc:
        raise Refusal(f"файл не прочитан: {exc}")


def journal_records(journal):
    # Журнала ещё нет (первый прогон) — не ошибка; оборванную строку пропускаем.
    path = Path(journal)
    if not path.is_file():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            yield json.loads(line)
        except ValueError:
            continue


def is_match(rec, sha, file_sha, only):
    data = rec.get("data") or {}
    return (rec.get("event") == "deploy.checks" and data.get("tests") == "success"
            and data.get("sha") == sha and data.get("checks_file_sha") == file_sha
            and set(data.get("only") or []) == only)


def cmd_note(args):
    journal, sha, file_sha, only = args
    found = [r for r in journal_records(journal) if is_match(r, sha, file_sha, set(only.split()))]
    if found:
        print(f"{journal}\t{found[-1]['ts']}")


def suite_seconds(journal):
    """Набор → длительности его полных прогонов, старые первыми. Набор с шагами из
    памяти не мерило: его секунды — не время кода."""
    seen = {}
    for rec in journal_records(journal):
        if rec.get("event") != "deploy.checks":
            continue
        for s in (rec.get("data") or {}).get("suites") or []:
            seconds = s.get("seconds")
            if s.get("result") in ("passed", "failed") and not s.get("remembered") and isinstance(seconds, int):
                seen.setdefault(s.get("name"), []).append(seconds)
    return seen


def cmd_by_duration(args):
    # Быстрые первыми: первый красный останавливает прогон, и тяжёлый набор за ним не
    # ждёт.
    # Мерило — худший из трёх последних полных прогонов: ранний красный тяжёлого не
    # делает его лёгким. Истории нет — timeout_s набора. sorted устойчив: при равенстве
    # остаётся порядок файла.
    suites = json.load(sys.stdin)
    history = suite_seconds(args[0])
    print(json.dumps(sorted(suites, key=lambda s: max(history.get(s["name"], [])[-3:], default=s["timeout_s"])),
                     ensure_ascii=False))


def verdict(payload):
    # success открывает выкат, поэтому любое слово кроме passed и failed (skipped,
    # timeout, опечатка) — «не отработало»: error важнее failure, о коде судить нельзя.
    results = [s["result"] for s in payload["suites"]]
    names = sorted(s["name"] for s in payload["suites"])
    if any(r not in ("passed", "failed") for r in results):
        return "error"
    if "failed" in results:
        return "failure"
    if names != sorted(payload["selected"]):
        return "error"
    return "success"


def cmd_note_collect(args):
    payload = json.load(sys.stdin)
    if not payload["selected"]:
        raise Refusal("не выбрано ни одного набора")
    keys = ("sha", "branch", "checks_file_sha", "only", "suites", "mem_min_mb", "load_max", "seconds")
    data = {k: payload[k] for k in keys}
    data["tests"] = verdict(payload)
    print(json.dumps(data, ensure_ascii=False))


def services_of(path):
    try:
        match = SERVICES_RE.search(Path(path).read_text(encoding="utf-8"))
    except OSError as exc:
        raise Refusal(f"файл не прочитан: {exc}")
    words = set(match.group(1).split()) if match else set()
    if not words:
        raise Refusal(f"в {path} нет непустой строки SERVICES=\"...\"")
    return words


def cmd_services(args):
    sets = {p: services_of(p) for p in args}
    first_path, first = next(iter(sets.items()))
    for path, words in sets.items():
        if words != first:
            diff = sorted(words ^ first)
            raise Refusal(f"списки служб разошлись: {path} против {first_path}: {' '.join(diff)}")
    print(" ".join(sorted(first)))


def read_record(name, folder):
    # Каталог делит с дверью код ветки, и подменить файл он может в любой миг: судится уже открытый.
    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=folder)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise Refusal("не обычный файл")
        if info.st_size > RETRY_RECORD_BYTES:
            raise Refusal(f"{info.st_size} байт при пределе {RETRY_RECORD_BYTES}")
        with os.fdopen(fd, "rb", closefd=False) as fh:
            return json.loads(fh.read(RETRY_RECORD_BYTES))
    finally:
        os.close(fd)


def printable(text, limit=1000):
    # Имя пишет код ветки: перевод строки в нём подделал бы строку журнала выката.
    return "".join(c if c.isprintable() else " " for c in str(text)[:limit])


def record_line(name, folder):
    """Запись → {"tests": […]} (пусто — повтор не вылечил) или {"skipped": «имя: причина»}."""
    try:
        record = read_record(name, folder)
        tests = [{"name": printable(t["name"]), "seconds": round(float(t.get("seconds", 0)), 2), "passed": True}
                 for t in record["tests"]]
        return {"tests": tests if record.get("recovered") is True else []}
    except Refusal as exc:
        reason = exc
    except OSError as exc:
        reason = exc.strerror
    except (ValueError, KeyError, TypeError, AttributeError, OverflowError, RecursionError):
        reason = "не запись плагина"
    return {"skipped": f"{printable(name)}: {reason}"}


def cmd_retry_records(args):
    # Всё — через дескриптор каталога: ни чтение, ни удаление за его пределы не выйдут, даже если сам
    # каталог или запись подменены ссылкой.
    try:
        folder = os.open(args[0], os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    except OSError as exc:
        raise Refusal(f"каталог записей повтора не открыт: {exc.strerror}")
    with os.scandir(folder) as entries:
        names = list(itertools.islice((e.name for e in entries if e.name.endswith(".json")), RETRY_RECORDS + 1))
    if len(names) > RETRY_RECORDS:
        print(json.dumps({"skipped": f"записей больше {RETRY_RECORDS}, лишние не читаны"}, ensure_ascii=False))
    for name in sorted(names[:RETRY_RECORDS]):
        print(json.dumps(record_line(name, folder), ensure_ascii=False))
        try:
            os.unlink(name, dir_fd=folder)
        except OSError:
            pass  # каталог с именем записи: его снимет уборка набора
    os.close(folder)


COMMANDS = {"наборы": cmd_suites, "хэш-образа": cmd_image_hash, "хэш-файла": cmd_file_hash,
            "по-длительности": cmd_by_duration, "записка": cmd_note, "записка-собрать": cmd_note_collect, "службы": cmd_services,
            "записи-повтора": cmd_retry_records}


def main(argv):
    if not argv or argv[0] not in COMMANDS:
        print(f"подкоманда одна из: {' '.join(COMMANDS)}", file=sys.stderr)
        return 1
    try:
        COMMANDS[argv[0]](argv[1:])
    except Refusal as exc:
        print(exc, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
