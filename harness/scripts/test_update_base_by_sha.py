#!/usr/bin/env python3
"""Проба: основа «красных до» выбирается по sha итога ворот, а не по времени (спека §3, Ф3).

Улика: у копии sample-27 основы не нашлось ни 24.11 10:16, ни 26.11 00:12 при ночном
`gates.sh --всё` в 06:00 — и обновлятор гнал полный gates.sh ДО раскладки (часы). Итог ворот
связан с прогоном только зазором по времени (≤ 5 мин от последней проверки до строки итога),
sha не сверяется, причина отказа основы не печатается.

Контракт — «контракт-ф3.md» в каталоге задачи. Две половины:

- Г: `gates.sh` пишет в строку `ворота-итог.jsonl` поле "прогон" — тот же GATES_RUN, что
  у проверок прогона в gates-timing.jsonl. Стенд дешёвый: копия scripts/ и harness/ в
  своём git-репозитории, свой LOG_DIR, основной путь — `--только 'предел runner'`
  (одна проверка `bash -n`), путь хакатона — одна проверка `true`.
- С: боевой `поставить()` на стенде (публичный репозиторий, клон-пакет, проект копии —
  свой git-репозиторий с коммитами, свои журналы). `проверить` подменён: помнит каждый зов,
  `только` (набор S или None — полный прогон) и был ли зов до раскладки.

Двери мутаций: UPDATE_UNDER_TEST — путь к копии update.py; UPDATE_BASE_PROBE_GATES_SRC —
корень дерева, чей gates.sh судится (копия проекта).

    python3 scripts/test_update_base_by_sha.py
Код возврата: 0 — все случаи прошли, 1 — есть упавший.
"""
import contextlib
import importlib.util
import io
import json
import os
import pwd
import re
import shutil
import subprocess
import sys
import tempfile
from collections import Counter
from datetime import datetime, timedelta
from pathlib import Path

import yaml

КОРЕНЬ = Path(__file__).resolve().parent.parent
SUBJECT = Path(os.environ.get("UPDATE_UNDER_TEST") or КОРЕНЬ / "scripts" / "update.py")
GATES_SRC = Path(os.environ.get("UPDATE_BASE_PROBE_GATES_SRC") or КОРЕНЬ)
СЛУЖЕБНЫЙ = "память/.tasks-triaged"
НЕ_S = "проба: проверка вне набора S"
ДЕШЁВАЯ = "предел runner"   # gates.sh: `bash -n harness/runner/runner-probe-limit.sh`
ПРОГОН = re.compile(r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d[+-]\d\d:\d\d \d+$")


def гит(*доводы, где):
    готово = subprocess.run(["git", "-c", "user.name=проба", "-c", "user.email=p@p", *доводы],
                            cwd=где, capture_output=True, text=True, timeout=60,
                            env={**os.environ, "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1"})
    if готово.returncode != 0:
        raise RuntimeError(f"git {' '.join(доводы)}: {готово.stderr.strip()}")
    return готово.stdout.strip()


def записать(корень: Path, путь: str, текст: str, дописать: bool = False) -> None:
    файл = корень / путь
    файл.parent.mkdir(parents=True, exist_ok=True)
    with open(файл, "a" if дописать else "w", encoding="utf-8") as f:
        f.write(текст)


def набор_s() -> set:
    """S по спеке §4.1 — из файлов установки, чей update.py судится."""
    конфиг = SUBJECT.resolve().parent.parent / "harness" / "config"
    главные = (yaml.safe_load((конфиг / "update-rollback.yaml").read_text(encoding="utf-8")) or {}).get("главные") or []
    предмет = (yaml.safe_load((конфиг / "copy-subject-checks.yaml").read_text(encoding="utf-8")) or {}).get("проверки") or []
    return {з["имя"] for з in главные}, {з["имя"] for з in главные} | {з["имя"] for з in предмет}


# --- Г: gates.sh пишет "прогон" -------------------------------------------------------------

def стенд_ворот(корень: Path) -> Path:
    дерево = корень / "tree"
    дерево.mkdir(parents=True)
    файлы = subprocess.run(["git", "-c", "core.quotepath=false", "ls-files", "-z", "--cached", "--others", "--exclude-standard",
                            "--", "scripts", "harness", ".gitignore"], cwd=GATES_SRC,
                           capture_output=True, timeout=60)
    # Копия дерева прибора мутаций — не репозиторий: там берутся каталоги целиком.
    список = (файлы.stdout if файлы.returncode == 0 else
              b"".join(f"{п}\0".encode() for п in ("scripts", "harness") if (GATES_SRC / п).is_dir()))
    subprocess.run(["tar", "--null", "--exclude=__pycache__", "-T", "-", "-cf", str(корень / "t.tar")],
                   cwd=GATES_SRC, input=список, check=True, timeout=120)
    subprocess.run(["tar", "-xf", str(корень / "t.tar"), "-C", str(дерево)], check=True, timeout=120)
    записать(дерево, "harness/config/gates-hackathon.yaml", "checks:\n  - name: стенд\n    cmd: 'true'\n")
    (дерево / "harness" / "config" / "gates-quarantine.yaml").unlink(missing_ok=True)
    гит("init", "-q", где=дерево)
    записать(дерево, ".git/info/exclude", "__pycache__/\n*.pyc\n", дописать=True)
    гит("add", "-A", где=дерево)
    гит("commit", "-qm", "стенд ворот", где=дерево)
    return дерево


def прогнать_ворота_стенда(дерево: Path, журналы: Path, *доводы) -> tuple:
    """→ (последняя строка итога | None, run-ы проверок этого прогона, хвост вывода)."""
    итог_файл, сроки = журналы / "ворота-итог.jsonl", журналы / "gates-timing.jsonl"
    до = len(сроки.read_text(encoding="utf-8").splitlines()) if сроки.exists() else 0
    env = {k: v for k, v in os.environ.items() if k not in ("GATES_TIMING_DIR", "GATES_RUN")}
    готово = subprocess.run(["bash", str(дерево / "scripts" / "gates.sh"), *доводы], cwd=дерево,
                            capture_output=True, text=True, timeout=600, stdin=subprocess.DEVNULL,
                            env={**env, "LOG_DIR": str(журналы), "GIT_CONFIG_GLOBAL": "/dev/null",
                                 "PYTHONDONTWRITEBYTECODE": "1"})
    строки = итог_файл.read_text(encoding="utf-8").splitlines() if итог_файл.exists() else []
    итог = json.loads(строки[-1]) if строки else None
    runs = []
    if сроки.exists():
        for с in сроки.read_text(encoding="utf-8").splitlines()[до:]:
            with contextlib.suppress(ValueError):
                з = json.loads(с)
                if з.get("event") == "gate.check":
                    runs.append((з.get("data") or {}).get("run"))
    return итог, runs, (готово.stdout + готово.stderr).strip().splitlines()[-3:]


def случаи_ворот(case) -> None:
    корень = Path(tempfile.mkdtemp(prefix="o-base-sha-gates-"))
    try:
        дерево = стенд_ворот(корень)
        for метка, доводы in (("основной путь (--только)", ("--только", ДЕШЁВАЯ)),
                              ("путь хакатона", ("--хакатон",))):
            журналы = корень / f"log-{len(доводы)}"
            журналы.mkdir()
            итог, runs, хвост = прогнать_ворота_стенда(дерево, журналы, *доводы)
            прогон = (итог or {}).get("прогон")
            case(f"Г {метка}: строка итога несёт \"прогон\" вида «<время начала> <pid>»",
                 isinstance(прогон, str) and bool(ПРОГОН.match(прогон)), (прогон, хвост))
            case(f"Г {метка}: \"прогон\" итога = run проверок этого прогона в gates-timing.jsonl",
                 bool(runs) and set(runs) == {прогон}, (прогон, sorted(set(runs)), хвост))
    finally:
        shutil.rmtree(корень, ignore_errors=True)


# --- С: выбор основы в поставить() ----------------------------------------------------------

def стенд(корень: Path):
    """Публичный репозиторий A→B, пакет на A; проект копии — свой репозиторий, коммит C1."""
    удалённый, исток, пакет, проект = (корень / "публичный.git", корень / "исток",
                                       корень / "пакет", корень / "проект")
    гит("init", "-q", "--bare", "-b", "master", str(удалённый), где=корень)
    гит("clone", "-q", str(удалённый), str(исток), где=корень)
    записать(исток, "harness/правило.txt", "версия A\n")
    гит("add", "-A", где=исток)
    гит("commit", "-q", "-m", "версия A", где=исток)
    гит("push", "-q", "origin", "master", где=исток)
    гит("clone", "-q", str(удалённый), str(пакет), где=корень)
    a = гит("rev-parse", "HEAD", где=пакет)
    записать(исток, "harness/правило.txt", "версия B\n")
    гит("add", "-A", где=исток)
    гит("commit", "-q", "-m", "версия B", где=исток)
    гит("push", "-q", "origin", "master", где=исток)
    проект.mkdir()
    гит("init", "-q", где=проект)
    записать(проект, "код.txt", "код 1\n")
    записать(проект, СЛУЖЕБНЫЙ, "отметка 0\n")
    гит("add", "-A", где=проект)
    гит("commit", "-q", "-m", "C1", где=проект)
    return пакет, a, проект, гит("rev-parse", "HEAD", где=проект)


def сдвинуть(проект: Path, путь: str) -> str:
    записать(проект, путь, f"строка {datetime.now().timestamp()}\n", дописать=True)
    гит("add", "-A", где=проект)
    гит("commit", "-q", "-m", f"правка {путь}", где=проект)
    return гит("rev-parse", "HEAD", где=проект)


def окружение(корень: Path, пакет: Path, проект: Path) -> Path:
    журналы = корень / "журналы"
    (журналы / "locks").mkdir(parents=True, exist_ok=True)
    паспорт, конф = корень / "install.conf", корень / "harness.conf"
    паспорт.write_text(
        f'PROJECT_DIR="{проект}"\nPROJECT_NAME="стенд"\n'
        f'AGENT_USER="{pwd.getpwuid(os.getuid()).pw_name}"\nLOG_DIR="{журналы}"\n'
        f'HEARTBEAT_DIR="{корень / "hb"}"\nSTATE_DIR="{корень / "state"}"\n', encoding="utf-8")
    конф.write_text(f'BACKUP_DIR="{корень / "копии"}"\nPUBLIC_BRANCH="master"\n'
                    f'PUBLIC_REMOTE="origin"\nSTARTER_DIR="{пакет}"\n'
                    f'DAEMON_OWNED_PATHS="{СЛУЖЕБНЫЙ}"\n', encoding="utf-8")
    двери = корень / "двери"
    двери.mkdir(exist_ok=True)
    for имя in ("alert-task", "finding", "tg"):
        (двери / имя).write_text("#!/bin/sh\necho aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa\n", encoding="utf-8")
        (двери / имя).chmod(0o755)
    for ключ in ("PROJECT_DIR", "PROJECT_NAME", "LOG_DIR", "BACKUP_DIR", "STATE_DIR",
                 "HEARTBEAT_DIR", "STARTER_DIR", "PUBLIC_BRANCH", "PUBLIC_REMOTE"):
        os.environ[ключ] = ""
    os.environ.update({
        "HARNESS_SELFTEST": "1", "HARNESS_INSTALL_CONF": str(паспорт), "HARNESS_CONF": str(конф),
        "HARNESS_STARTER": str(пакет), "HARNESS_PUBLIC_BRANCH": "master",
        "HARNESS_PUBLIC_REMOTE": "origin", "HARNESS_VERSION_FILE": str(корень / "версия"),
        "HARNESS_BACKUP_DIR": str(корень / "копии-старой-двери"),
        "HARNESS_ALERT_TASK": str(двери / "alert-task"),
        "HARNESS_EVOLUTION_FINDING": str(двери / "finding"),
        "HARNESS_GATES_QUARANTINE": str(двери / "gates-quarantine.yaml"),
        "HARNESS_TG_SEND": str(двери / "tg")})
    return журналы


def строки_основы(sha: str, *, красные=(), возраст=timedelta(hours=1), зазор=timedelta(seconds=30),
                  с_прогоном=True, id_проверок=None, режим="всё", pid=4242) -> tuple:
    """(записи gates-timing, строка итога) законченного полного прогона на sha."""
    конец = datetime.now().astimezone().replace(microsecond=0) - возраст
    начало = конец - timedelta(minutes=20)
    прогон = f"{начало.isoformat(timespec='seconds')} {pid}"
    run = id_проверок or прогон
    проверки = [{"v": 1, "ts": (начало + timedelta(seconds=5)).isoformat(timespec="seconds"),
                 "event": "gate.check", "outcome": "ok", "data": {"name": "зелёная", "run": run, "secs": 1}}]
    проверки += [{"v": 1, "ts": конец.isoformat(timespec="seconds"), "event": "gate.check",
                  "outcome": "fail", "data": {"name": имя, "run": run, "secs": 1}} for имя in красные]
    if not красные:
        проверки[0]["ts"] = конец.isoformat(timespec="seconds")
    итог = {"ts": (конец + зазор).isoformat(timespec="seconds"), "режим": режим, "зелёных": 1,
            "красных": len(красные), "sha": sha, "чисто": True, "код": len(красные)}
    if с_прогоном:
        итог["прогон"] = прогон
    return проверки, итог


def положить(журналы: Path, *основы, сырые_итоги: str = "") -> None:
    проверки = [з for п, _ in основы for з in п]
    итоги = sorted((и for _, и in основы), key=lambda и: и["ts"])
    (журналы / "gates-timing.jsonl").write_text(
        "".join(json.dumps(з, ensure_ascii=False) + "\n" for з in проверки), encoding="utf-8")
    (журналы / "ворота-итог.jsonl").write_text(
        сырые_итоги + "".join(json.dumps(и, ensure_ascii=False) + "\n" for и in итоги), encoding="utf-8")


class Ворота:
    """Подмена `проверить`: зов до раскладки отвечает `до`, после — `после`."""

    def __init__(self, до, после):
        self.до, self.после, self.разложено, self.зовы = до, после, False, []

    def __call__(self, только=None):
        self.зовы.append(("после" if self.разложено else "до", None if только is None else frozenset(только)))
        ответ = self.после if self.разложено else self.до
        return None if ответ is None else Counter(ответ)

    def до_раскладки(self) -> list:
        return [т for когда, т in self.зовы if когда == "до"]


def загрузить():
    sys.path.insert(0, str(SUBJECT.resolve().parent / "lib"))
    спец = importlib.util.spec_from_file_location("update_base_by_sha", SUBJECT)
    модуль = importlib.util.module_from_spec(спец)
    спец.loader.exec_module(модуль)
    return модуль


def прогон(подготовить, до=(), после=()) -> dict:
    """подготовить(журналы, проект, c1) → dict меток стенда; затем боевой поставить()."""
    корень = Path(tempfile.mkdtemp(prefix="o-base-sha-"))
    try:
        пакет, a, проект, c1 = стенд(корень)
        журналы = окружение(корень, пакет, проект)
        метки = подготовить(журналы, проект, c1) or {}
        модуль = загрузить()
        ворота = Ворота(Counter(до) if до is not None else None, Counter(после))

        def разложить(archive=None, rollback_of=None, **_):
            if rollback_of is None:
                ворота.разложено = True
            return True, []

        вывод, сказанное = io.StringIO(), []
        with contextlib.redirect_stdout(вывод):
            try:
                ответ = модуль.поставить(
                    разложить=разложить, перезапустить=lambda: True, проверить=ворота,
                    сказать=lambda текст, *_a, **_k: сказанное.append(текст),
                    спросить=lambda *_a, **_k: 1, сверить_корень=lambda: [])
            except Exception as беда:  # проба судит, а не падает
                ответ = {"исключение": f"{type(беда).__name__}: {беда}"}
        return {"ответ": ответ, "вывод": вывод.getvalue(), "ворота": ворота, "метки": метки,
                "до": a, "после": гит("rev-parse", "HEAD", где=пакет), "сказанное": сказанное}
    finally:
        shutil.rmtree(корень, ignore_errors=True)


def строка_основы(вывод: str) -> str:
    return next((с for с in вывод.splitlines() if "основ" in с), "")


def дата(итог: dict) -> str:
    return f"{datetime.fromisoformat(итог['ts']):%Y-%m-%d %H:%M}"


def main() -> int:
    if not SUBJECT.is_file():
        print(f"ПРОБА СЛОМАНА: нет {SUBJECT}")
        return 1
    главные, S = набор_s()
    if not главные or S == главные:
        print(f"ПРОБА СЛОМАНА: набор S не разобран (главных {len(главные)}, S {len(S)})")
        return 1
    G1 = sorted(главные)[0]
    failed = total = 0
    полных_до = []

    def case(name, ok, got):
        nonlocal failed, total
        total += 1
        failed += not ok
        print(f"  {'ок  ' if ok else 'ПЛОХО'} {name}" + ("" if ok else f": получили {got!r}"))

    def судить_без_до(метка, итог_прогона, sha, итог_строки, n):
        """Состояния 1–2: до раскладки ни одного зова; строка — ровно новая."""
        зовы = итог_прогона["ворота"].до_раскладки()
        полных_до.extend(т for т in зовы if т is None)
        case(f"{метка}: до раскладки ворота не звались (ни полный, ни S)", зовы == [],
             (зовы, итог_прогона["ответ"].get("беда"), итог_прогона["ответ"].get("исключение")))
        ждём = (f"[обновление] основа — ночные ворота {дата(итог_строки)} на {sha[:7]}: "
                f"красных {n}; ворота до не гоняю")
        case(f"{метка}: строка основы — «основа — ночные ворота <дата> на <sha7>: красных N; ворота до не гоняю»",
             ждём in итог_прогона["вывод"].splitlines(), (ждём, строка_основы(итог_прогона["вывод"])))

    def судить_s(метка, итог_прогона, причина=None):
        """Состояния 3–5: до раскладки ровно один зов — набор S; полного нет."""
        зовы = итог_прогона["ворота"].до_раскладки()
        полных_до.extend(т for т in зовы if т is None)
        case(f"{метка}: до раскладки ровно один зов — набор S (update-rollback ∪ copy-subject), полного нет",
             зовы == [frozenset(S)],
             ([None if т is None else len(т) for т in зовы], итог_прогона["ответ"].get("исключение")))
        if причина:
            строка = строка_основы(итог_прогона["вывод"])
            case(f"{метка}: печатается причина отказа основы «{причина}» и «набор S»",
                 причина in строка and "набор S" in строка, строка)

    # --- Состояние 1: итог на HEAD, дерево чисто -----------------------------------------
    def с1(журналы, проект, c1):
        основа = строки_основы(c1, красные=(НЕ_S, G1))
        положить(журналы, основа)
        return {"итог": основа[1], "sha": c1}
    р = прогон(с1, до=(), после={НЕ_S: 1, G1: 1})
    судить_без_до("С1 итог на HEAD, новое поле", р, р["метки"]["sha"], р["метки"]["итог"], 2)
    case("С1: основа — красные того прогона: прежние красные после — поставлено",
         р["ответ"].get("поставлено") is True, (р["ответ"].get("беда"), р["ответ"].get("исключение")))

    def с1_старое(журналы, проект, c1):
        основа = строки_основы(c1, красные=(НЕ_S,), с_прогоном=False, зазор=timedelta(minutes=2))
        положить(журналы, основа)
        return {"итог": основа[1], "sha": c1}
    р = прогон(с1_старое, после={НЕ_S: 1})
    судить_без_до("С1 старая строка без \"прогон\", зазор 2 мин", р, р["метки"]["sha"], р["метки"]["итог"], 1)

    def с1_долгий_хвост(журналы, проект, c1):
        # Кандидат (а) §3.1: хвост --всё после последней проверки дольше 5 мин.
        основа = строки_основы(c1, красные=(НЕ_S,), зазор=timedelta(hours=6), возраст=timedelta(hours=7))
        положить(журналы, основа)
        return {"итог": основа[1], "sha": c1}
    р = прогон(с1_долгий_хвост, после={НЕ_S: 1})
    судить_без_до("С1 связь по id: итог через 6 ч после последней проверки", р,
                  р["метки"]["sha"], р["метки"]["итог"], 1)

    def с1_своя_после(журналы, проект, c1):
        # Свежайшая строка — ворота ПОСЛЕ прошлой постановки: их проверки в update-gates-timing,
        # прогона в журнале нет. Основа — более ранний ночной прогон.
        ночь = строки_основы(c1, красные=(НЕ_S,), возраст=timedelta(hours=5), pid=1111)
        своя = строки_основы(c1, возраст=timedelta(minutes=30), pid=2222, режим="обычный")
        положить(журналы, ночь, (своя[0][:0], своя[1]))
        return {"итог": ночь[1], "sha": c1}
    р = прогон(с1_своя_после, после={НЕ_S: 1})
    судить_без_до("С1 свежайшая строка без прогона в журнале — основа: прежняя ночная", р,
                  р["метки"]["sha"], р["метки"]["итог"], 1)

    def с1_две_годные(журналы, проект, c1):
        # Обе строки годны: основа — свежайшая, а не первая в журнале.
        старая = строки_основы(c1, красные=(НЕ_S,), возраст=timedelta(hours=30), pid=3333)
        свежая = строки_основы(c1, красные=(НЕ_S,), возраст=timedelta(hours=2), pid=4444)
        положить(журналы, старая, свежая)
        return {"итог": свежая[1], "sha": c1}
    р = прогон(с1_две_годные, после={НЕ_S: 1})
    судить_без_до("С1 две годные строки — основа: свежайшая", р, р["метки"]["sha"], р["метки"]["итог"], 1)

    def с1_без_ключа(журналы, проект, c1):
        # Судья служебности без DAEMON_OWNED_PATHS отвечает «не служебна» и пустой разнице.
        конф = журналы.parent / "harness.conf"
        конф.write_text("".join(с for с in конф.read_text(encoding="utf-8").splitlines(True)
                                if not с.startswith("DAEMON_OWNED_PATHS=")), encoding="utf-8")
        основа = строки_основы(c1, красные=(НЕ_S,))
        положить(журналы, основа)
        return {"итог": основа[1], "sha": c1}
    р = прогон(с1_без_ключа, после={НЕ_S: 1})
    судить_без_до("С1 итог на HEAD, дерево чисто, ключа DAEMON_OWNED_PATHS нет", р,
                  р["метки"]["sha"], р["метки"]["итог"], 1)

    # --- Состояние 2: итог на предке, разница служебная ----------------------------------
    def с2(журналы, проект, c1):
        основа = строки_основы(c1, красные=(НЕ_S,))
        сдвинуть(проект, СЛУЖЕБНЫЙ)
        записать(проект, СЛУЖЕБНЫЙ, "отметка без коммита\n", дописать=True)
        положить(журналы, основа)
        return {"итог": основа[1], "sha": c1}
    р = прогон(с2, после={НЕ_S: 1})
    судить_без_до("С2 итог на предке, разница — строки служебной отметки", р,
                  р["метки"]["sha"], р["метки"]["итог"], 1)

    # --- Состояние 3: итог на предке, разница не служебная -------------------------------
    def с3(журналы, проект, c1):
        основа = строки_основы(c1, красные=(НЕ_S, G1))
        сдвинуть(проект, "код.txt")
        положить(журналы, основа)
        return {"итог": основа[1], "sha": c1}
    р = прогон(с3, до=(), после={НЕ_S: 1, G1: 1})
    судить_s("С3 итог на предке, правка кода", р)
    строка = строка_основы(р["вывод"])
    case("С3: строка называет основу предка «основа — ночные ворота <дата> на <sha7 предка>» и «набор S»",
         строка.startswith(f"[обновление] основа — ночные ворота {дата(р['метки']['итог'])} на {р['метки']['sha'][:7]}")
         and "набор S" in строка and "ворота до не гоняю" not in строка, строка)
    case(f"С3: исход S заменяет то же имя основы — {G1} зелёна в S, красна после → откат",
         р["ответ"].get("поставлено") is False and G1 in str(р["ответ"].get("беда")) and р["после"] == р["до"],
         (р["ответ"].get("поставлено"), str(р["ответ"].get("беда"))[:200]))
    р = прогон(с3, до=(), после={НЕ_S: 1})
    case("С3: имя вне S остаётся из основы предка — не новое, не в карантине",
         р["ответ"].get("поставлено") is True and НЕ_S not in (р["ответ"].get("прочие новые красные") or {}),
         (р["ответ"].get("поставлено"), р["ответ"].get("прочие новые красные"), р["ответ"].get("беда")))
    полных_до.extend(т for т in р["ворота"].до_раскладки() if т is None)

    def с3_грязно(журналы, проект, c1):
        основа = строки_основы(c1)
        записать(проект, "новый-код.txt", "не закоммичено\n")
        положить(журналы, основа)
    судить_s("С3 итог на HEAD, неслужебный файл не закоммичен", прогон(с3_грязно))

    def с3_грязные_ворота(журналы, проект, c1):
        # Ворота шли по грязному дереву, правку с тех пор убрали: их красная G1 — не красная c1.
        основа = строки_основы(c1, красные=(G1,))
        основа[1]["чисто"] = False
        положить(журналы, основа)
    р = прогон(с3_грязные_ворота, до=(), после={G1: 1})
    судить_s("С3 итог на HEAD с \"чисто\": false, дерево сейчас чисто", р)
    case(f"С3 \"чисто\": false: красная {G1} основы не прячет новую — откат",
         р["ответ"].get("поставлено") is False and G1 in str(р["ответ"].get("беда")),
         (р["ответ"].get("поставлено"), str(р["ответ"].get("беда"))[:200]))

    # --- Состояние 4: итога нет / старше 7 суток / битый / sha вне линии -----------------
    р = прогон(lambda ж, п, c: None, до={G1: 1}, после={G1: 1})
    судить_s("С4 журнала итога нет", р, "нет итога")
    case(f"С4: основа — исход S: {G1} красна в S и после — поставлено",
         р["ответ"].get("поставлено") is True, (р["ответ"].get("беда"), р["ответ"].get("исключение")))

    def с4_битый(журналы, проект, c1):
        выборка = строки_основы(c1, режим="выборка")
        положить(журналы, выборка, сырые_итоги="{битая строка\nне json\n")
    судить_s("С4 в итоге только битые строки и выборка", прогон(с4_битый), "нет итога")

    def с4_старый(журналы, проект, c1):
        положить(журналы, строки_основы(c1, возраст=timedelta(days=8)))
    судить_s("С4 итог старше 7 суток", прогон(с4_старый), "старше 7 суток")

    def с4_вне_линии(журналы, проект, c1):
        дерево = гит("rev-parse", f"{c1}^{{tree}}", где=проект)
        сбоку = гит("commit-tree", дерево, "-p", c1, "-m", "боковая ветка", где=проект)
        положить(журналы, строки_основы(сбоку))
    судить_s("С4 sha итога не предок HEAD", прогон(с4_вне_линии), "sha вне линии HEAD")

    # --- Состояние 5: итог есть, прогон не найден ----------------------------------------
    def с5(журналы, проект, c1):
        # Чужой прогон кончился за 30 с до итога: связь по времени нашла бы его.
        положить(журналы, строки_основы(c1, id_проверок="2026-01-01T00:00:00+05:00 9"))
    судить_s("С5 \"прогон\" итога не найден в журнале (а по времени рядом есть чужой)", прогон(с5),
             "прогон не найден")

    def с5_старое(журналы, проект, c1):
        положить(журналы, строки_основы(c1, с_прогоном=False, зазор=timedelta(minutes=10)))
    судить_s("С5 старая строка без \"прогон\", зазор 10 мин", прогон(с5_старое), "прогон не найден")

    # --- Отказ S и свод --------------------------------------------------------------------
    р = прогон(lambda ж, п, c: None, до=None)
    case("S до раскладки не дал итога — отказ, пакет не тронут",
         р["ответ"].get("поставлено") is False and р["после"] == р["до"]
         and not р["ворота"].разложено, (р["ответ"].get("беда"), р["ворота"].зовы))
    полных_до.extend(т for т in р["ворота"].до_раскладки() if т is None)
    case("Свод: полный gates.sh до раскладки не звался ни в одном состоянии", полных_до == [],
         f"полных зовов до раскладки: {len(полных_до)}")

    случаи_ворот(case)

    print(f"ИТОГ: {total - failed}/{total}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
