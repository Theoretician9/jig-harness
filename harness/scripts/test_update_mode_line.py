#!/usr/bin/env python3
"""Весть «Харнес обновлён до …» называет режим копии; откат и отказ режима не называют.

Спека режимов §2е, §4 п. 8 (флаг F2 контракта): после обновления владелец копии видит,
в каком режиме она стоит. Вывод install-new.py до владельца не доходит — update.py
забирает его capture_output и не пересылает, — поэтому судится не stdout, а то, что
`поставить()` СКАЗАЛ (`сказать=told.append`): носитель строки — весть update.py.

Договор, под который пишется код:
  * успех — ровно одно сказанное, начинающееся «Харнес обновлён до», и в нём
    «Режим: <имя>.»; имя — `harness_modes.current_mode()` из ФАЙЛА harness.conf
    (дверь пробы — HARNESS_CONF), пусто — «обычный» (один переключатель 18.12: «полный» снят);
  * окружению режим не хозяин: переменная HARNESS_MODE в окружении зова строку не меняет;
  * откат и отказ строки режима не несут: обновление не встало, режим не новость.

Перенос режима (один переключатель, решение владельца 18.12) — в раскладке постановки:
  * прямая раскладка `_разложить_пакет` переносит harness.conf и слепки режимов
    (`migrate_mode_conf`, `migrate_mode_snapshots`) после доустановки и ДО снимка
    «harness.conf.после»: откат по снимкам вернёт копии прежние строки режима;
  * раскладка отката не переносит: прежний код старые имена и ждёт.

Стенд — свой каталог (mktemp): публичный репозиторий и его клон-пакет (HARNESS_STARTER),
паспорт, конфиг, журналы, двери. Всё, что трогало бы живое (выкат, ротация, коммит
укладки, версия), подменено в процессе пробы.
Дверь мутаций: UPDATE_UNDER_TEST — путь к копии update.py в копии ДЕРЕВА: рядом с ней
lib/, а двумя уровнями выше — harness/config (update-rollback.yaml, набор S). Без него
стенд отказывает «набор S пуст» и краснеет не тем случаем — копия одного scripts/ мало.

    python3 scripts/test_update_mode_line.py      # 0 — падений 0, 1 — красная
"""
import importlib.util
import os
import pwd
import shutil
import subprocess
import sys
import tempfile
import types
from collections import Counter
from pathlib import Path

КОРЕНЬ = Path(__file__).resolve().parent.parent
SUBJECT = Path(os.environ.get("UPDATE_UNDER_TEST") or КОРЕНЬ / "scripts" / "update.py")
УСПЕХ = "Харнес обновлён до"
GROUP = "-1001234567"


def гит(*доводы, где):
    готово = subprocess.run(["git", *доводы], cwd=где, capture_output=True, text=True, timeout=60)
    if готово.returncode != 0:
        raise RuntimeError(f"git {' '.join(доводы)}: {готово.stderr.strip()}")
    return готово.stdout.strip()


def записать(корень: Path, путь: str, текст: str) -> None:
    файл = корень / путь
    файл.parent.mkdir(parents=True, exist_ok=True)
    файл.write_text(текст, encoding="utf-8")


def стенд(корень: Path) -> Path:
    """Публичный репозиторий: версия A в клоне-пакете, версия B — новое в публичном."""
    удалённый, исток, пакет = корень / "публичный.git", корень / "исток", корень / "пакет"
    гит("init", "-q", "--bare", "-b", "master", str(удалённый), где=корень)
    гит("clone", "-q", str(удалённый), str(исток), где=корень)
    гит("config", "user.email", "проба@харнес", где=исток)
    гит("config", "user.name", "проба", где=исток)
    записать(исток, "harness/README.md", "версия A\n")
    гит("add", "-A", где=исток)
    гит("commit", "-q", "-m", "версия A", где=исток)
    гит("push", "-q", "origin", "master", где=исток)
    гит("clone", "-q", str(удалённый), str(пакет), где=корень)
    гит("config", "user.email", "проба@харнес", где=пакет)
    гит("config", "user.name", "проба", где=пакет)
    записать(исток, "harness/README.md", "версия B\n")
    гит("add", "-A", где=исток)
    гит("commit", "-q", "-m", "версия B", где=исток)
    гит("push", "-q", "origin", "master", где=исток)
    return пакет


def окружение(корень: Path, пакет: Path, паспорт_ещё: str, режим_в_файле: str) -> None:
    """Паспорт и конфиг стенда; HARNESS_MODE окружения — приманка: режим судится по файлу."""
    журналы = корень / "журналы"
    (журналы / "locks").mkdir(parents=True, exist_ok=True)
    паспорт, конф = корень / "install.conf", корень / "harness.conf"
    паспорт.write_text(
        f'PROJECT_DIR="{корень / "проект"}"\nPROJECT_NAME="стенд"\n'
        f'AGENT_USER="{pwd.getpwuid(os.getuid()).pw_name}"\nLOG_DIR="{журналы}"\n'
        f'HEARTBEAT_DIR="{корень / "hb"}"\nSTATE_DIR="{корень / "state"}"\n{паспорт_ещё}',
        encoding="utf-8")
    конф.write_text(f'BACKUP_DIR="{корень / "копии"}"\nPUBLIC_BRANCH="master"\n'
                    f'PUBLIC_REMOTE="origin"\nSTARTER_DIR="{пакет}"\n{режим_в_файле}', encoding="utf-8")
    двери = корень / "двери"
    двери.mkdir(exist_ok=True)
    for имя in ("alert-task", "finding", "tg"):
        (двери / имя).write_text("#!/bin/sh\necho aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa\n", encoding="utf-8")
        (двери / имя).chmod(0o755)
    for ключ in ("PROJECT_DIR", "PROJECT_NAME", "LOG_DIR", "BACKUP_DIR", "STATE_DIR", "HEARTBEAT_DIR",
                 "STARTER_DIR", "PUBLIC_BRANCH", "PUBLIC_REMOTE", "TG_CHAT_ID", "TG_OWNER_ID", "HARNESS_MODES"):
        os.environ.pop(ключ, None)
    os.environ.update({
        "HARNESS_SELFTEST": "1", "HARNESS_INSTALL_CONF": str(паспорт), "HARNESS_CONF": str(конф),
        "HARNESS_STARTER": str(пакет), "HARNESS_PUBLIC_BRANCH": "master",
        "HARNESS_PUBLIC_REMOTE": "origin", "HARNESS_VERSION_FILE": str(корень / "версия"),
        "HARNESS_BACKUP_DIR": str(корень / "копии-старой-двери"),
        "HARNESS_ALERT_TASK": str(двери / "alert-task"),
        "HARNESS_EVOLUTION_FINDING": str(двери / "finding"),
        "HARNESS_GATES_QUARANTINE": str(двери / "gates-quarantine.yaml"),
        "HARNESS_TG_SEND": str(двери / "tg"),
        "PANEL_STATE_DIR": str(корень / "панель")})


def загрузить(корень: Path):
    sys.path.insert(0, str(SUBJECT.resolve().parent / "lib"))
    спец = importlib.util.spec_from_file_location(f"update_mode_line_{корень.name}", SUBJECT)
    модуль = importlib.util.module_from_spec(спец)
    спец.loader.exec_module(модуль)
    архив = корень / "копии" / "раскладка" / "прогон"
    # Живое не трогается: выкат, ротация, коммит укладки, версия и семена — двери стенда.
    модуль._занят_выкат = lambda: False
    модуль.замок_раскладки = lambda: ""
    модуль.cold_paths_check = lambda *_: ""
    модуль.clear_rotation_request = lambda: None
    модуль.commit_layout = lambda *_a, **_k: None
    модуль._commit_rollback = lambda *_a, **_k: ""
    модуль._orphan_report = lambda *_: ("", [])
    модуль._ask_about_seed = lambda *_: None
    модуль.записать_версию = lambda *_: None
    модуль._layout_archives = lambda: (архив, архив.with_name(архив.name + "-откат"))
    return модуль


def прогон(*, режим_в_файле: str = "", приманка: str = "", паспорт_ещё: str = "",
           раскладка_ок: bool = True) -> dict:
    """Одна постановка на свежем стенде → итог и сказанное."""
    корень = Path(tempfile.mkdtemp(prefix="o-update-mode-line-"))
    try:
        пакет = стенд(корень)
        окружение(корень, пакет, паспорт_ещё, режим_в_файле)
        if приманка:
            os.environ["HARNESS_MODE"] = приманка
        else:
            os.environ.pop("HARNESS_MODE", None)
        модуль = загрузить(корень)
        сказано: list = []

        def разложить(archive=None, rollback_of=None, **_):
            return (раскладка_ок or rollback_of is not None), []
        итог = модуль.поставить(разложить=разложить, перезапустить=lambda: True,
                                проверить=lambda **_: Counter(), сказать=сказано.append,
                                спросить=lambda *_a, **_k: 1, сверить_корень=lambda: [])
        return dict(итог, сказано=сказано)
    finally:
        os.environ.pop("HARNESS_MODE", None)
        shutil.rmtree(корень, ignore_errors=True)


def раскладка_с_переносом(*, откат: bool) -> dict:
    """Одна раскладка `_разложить_пакет` на стенде: раскладчик, сборщики, доустановка и
    расписание подменены — судится только перенос режима → конфиг, слепки, снимки архива."""
    корень = Path(tempfile.mkdtemp(prefix="o-update-mode-migrate-"))
    try:
        старый = ('HARNESS_MODE="полный"\nSPEED_MODE="medium"\n'
                  'HACKATHON_UNTIL="0"\n')
        окружение(корень, корень / "пакет", "", старый)
        слепки = корень / "панель" / "modes"
        слепки.mkdir(parents=True)
        (слепки / "лёгкий.json").write_text("{}", encoding="utf-8")
        архив = корень / "архив"
        архив.mkdir()
        модуль = загрузить(корень)
        модуль._launch_layout = lambda *_a, **_k: True
        модуль._напечатать_эталон = lambda: None
        модуль._пересобрать_карточки = lambda: False
        модуль.пересобрать_производные = lambda *_a, **_k: []
        модуль._crontab_сейчас = lambda: ""
        модуль._записать_юниты_до = lambda *_: None
        модуль._записать_шаги_после_двери = lambda *_: None
        модуль._снять_строки_новой_версии = lambda *_: ([], "")
        модуль._снять_строки_конфига_новой_версии = lambda *_: ([], "")
        модуль._снять_юниты_новой_версии = lambda *_: ([], "")
        # Доустановка (install-new.py) живая писала бы crontab: на стенде — пустой успех.
        модуль.subprocess = types.SimpleNamespace(
            run=lambda *a, **_k: subprocess.CompletedProcess(a, 0, "", ""),
            SubprocessError=subprocess.SubprocessError, CompletedProcess=subprocess.CompletedProcess)
        модуль._разложить_пакет(archive=архив, rollback_of=(корень / "прямой") if откат else None)

        def прочесть(путь):
            return путь.read_text(encoding="utf-8") if путь.is_file() else None
        return {"конфиг": прочесть(корень / "harness.conf"), "старый": старый,
                "слепки": sorted(п.name for п in слепки.iterdir()),
                "до": прочесть(архив / "harness.conf.до"), "после": прочесть(архив / "harness.conf.после")}
    finally:
        shutil.rmtree(корень, ignore_errors=True)


def main() -> int:
    if not SUBJECT.is_file():
        print(f"ПРОБА СЛОМАНА: нет {SUBJECT}")
        return 1
    failed = total = 0

    def case(name, ok, got):
        nonlocal failed, total
        total += 1
        failed += not ok
        print(f"  {'ок  ' if ok else 'ПЛОХО'} {name}" + ("" if ok else f": получили {got!r}"))

    def успехи(итог):
        return [т for т in итог["сказано"] if str(т).startswith(УСПЕХ)]

    print("— Р1. harness.conf: HARNESS_MODE=\"экономный\" (в окружении приманка «хакатон»)")
    итог = прогон(режим_в_файле='HARNESS_MODE="экономный"\n', приманка="хакатон")
    case("Р1) стенд: обновление встало", итог.get("поставлено") is True, итог.get("беда"))
    вести = успехи(итог)
    case("Р1) ровно одна весть «Харнес обновлён до …»", len(вести) == 1, len(вести))
    case("Р1) в вести «Режим: экономный» — из файла, не из окружения",
         len(вести) == 1 and "Режим: экономный" in вести[0] and "хакатон" not in вести[0], вести)

    print("— Р2. harness.conf без HARNESS_MODE (в окружении приманка «экономный»)")
    итог = прогон(приманка="экономный")
    case("Р2) стенд: обновление встало", итог.get("поставлено") is True, итог.get("беда"))
    вести = успехи(итог)
    case("Р2) ровно одна весть «Харнес обновлён до …»", len(вести) == 1, len(вести))
    case("Р2) без ключа — «Режим: обычный», не снятое имя «полный»",
         len(вести) == 1 and "Режим: обычный" in вести[0] and "полный" not in вести[0]
         and "экономный" not in вести[0], вести)

    print("— Р3. откат: раскладка не удалась")
    итог = прогон(режим_в_файле='HARNESS_MODE="лёгкий"\n', раскладка_ок=False)
    case("Р3) стенд: откат состоялся, весть об откате сказана",
         итог.get("поставлено") is False and "откат" in итог
         and any("Обновление не прошло проверку" in str(т) for т in итог["сказано"]), итог.get("беда"))
    с_режимом = [т for т in итог["сказано"] if "Режим:" in str(т)]
    case("Р3) откат строку режима не несёт", not с_режимом, с_режимом)

    print("— Р4. отказ: канал-группа без TG_OWNER_ID")
    итог = прогон(режим_в_файле='HARNESS_MODE="лёгкий"\n', паспорт_ещё=f'TG_CHAT_ID="{GROUP}"\n')
    case("Р4) стенд: отказ сказан, обновление не встало",
         итог.get("поставлено") is False and any("TG_OWNER_ID" in str(т) for т in итог["сказано"]), итог.get("беда"))
    с_режимом = [т for т in итог["сказано"] if "Режим:" in str(т)]
    case("Р4) отказ строку режима не несёт", not с_режимом, с_режимом)

    print("— Р5. прямая раскладка переносит режим копии")
    итог = раскладка_с_переносом(откат=False)
    конфиг = итог["конфиг"] or ""
    case("Р5) harness.conf: HARNESS_MODE=\"обычный\", строк SPEED_MODE и HACKATHON_UNTIL нет",
         'HARNESS_MODE="обычный"' in конфиг and "SPEED_MODE" not in конфиг
         and "HACKATHON_UNTIL" not in конфиг and 'PUBLIC_BRANCH="master"' in конфиг, конфиг)
    case("Р5) слепок лёгкий.json перенесён в экономный.json", итог["слепки"] == ["экономный.json"],
         итог["слепки"])
    case("Р5) снимок «до» — прежний конфиг, «после» — перенесённый (откат вернёт старые строки)",
         итог["до"] is not None and итог["старый"] in итог["до"] and итог["после"] == итог["конфиг"],
         (итог["до"], итог["после"]))

    print("— Р6. раскладка отката режим не переносит")
    итог = раскладка_с_переносом(откат=True)
    case("Р6) harness.conf отката не тронут, слепок лёгкий.json на месте",
         итог["конфиг"] is not None and итог["конфиг"].endswith(итог["старый"])
         and итог["слепки"] == ["лёгкий.json"], (итог["конфиг"], итог["слепки"]))

    print(f"ИТОГ строки режима: {total - failed} ок, {failed} провал из {total}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
