#!/usr/bin/env python3
"""Проба досыльщика ключей в живые YAML-настройки (Г3б).

Откуда взято. Копия харнеса (отчёт 10.11.2026): раскладка пропускает живые
pipeline.yaml / queue.yaml / … целиком («настройки владельца, не трогаю»), а
новый код ждёт новых ключей (queue.yaml: предел_порядка_сек, pipeline.yaml:
помощники). Спека — в карточке задачи.

Проба гоняет модуль scripts/lib/live_settings.py напрямую, без раскладки: стенд —
свой временный каталог, пакет — свой git-репозиторий с двумя версиями файла.

Прогон:
    python3 scripts/test_live_settings.py
Код возврата: 0 — все случаи прошли, 1 — есть упавший.
"""
import contextlib
import importlib.util
import io
import os
import shutil
import sys
import tempfile
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent / "lib"))
from stand import git  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
MODULE = ROOT / "scripts" / "lib" / "live_settings.py"

# Пакет «прошлый» и «новый»: в новом есть верхний ключ помощники (с комментарием
# над ним) и вложенный шаги.хакатон.
PACKAGE_OLD = """\
# Веса очереди.
веса:
  срочно: 3
шаги:
  мелкая: [тесты]
"""
PACKAGE_NEW = """\
# Веса очереди.
веса:
  срочно: 3
шаги:
  мелкая: [тесты]
  хакатон: [спека, тесты]

# Помощники: потолок запусков на задачу.
помощники:
  мелкая: {всего: 2}
"""
RECORDS_OLD = "версия: 1\nпроверено:\n  scripts/x.py: {увидели: да}\n"
RECORDS_NEW = "версия: 1\nпроверено: {}\nотложено: {}\n"

# Хозяин стенда: имена, которых нет ни в одном тексте пробы, кроме случая (5б).
OWNER_PROJECT = "Хозяйский-Проект"
OWNER_USER = "жилец-стенда"

failures = 0
cases = 0


def report(name: str, troubles: list) -> None:
    global failures, cases
    cases += 1
    if troubles:
        failures += 1
        print(f"  ПЛОХО {name}: {'; '.join(troubles)}")
    else:
        print(f"  ок    {name}")


def load_module():
    if not MODULE.is_file():
        return None
    spec = importlib.util.spec_from_file_location("live_settings", MODULE)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def package_stand(stand: Path, rel: str, versions: list) -> Path:
    """Git-пакет, где файл rel прошёл через versions по коммиту на версию; путь к файлу."""
    repo = stand / "pkg"
    (repo / "harness" / "config").mkdir(parents=True)
    git(repo, "init", "-q")
    git(repo, "config", "user.email", "proba@stand")
    git(repo, "config", "user.name", "proba")
    path = repo / "harness" / "config" / rel
    for number, text in enumerate(versions):
        path.write_text(text, encoding="utf-8")
        git(repo, "add", "-A")
        git(repo, "commit", "-q", "-m", f"v{number}")
    return path


def live_stand(stand: Path, rel: str, text: str) -> Path:
    path = stand / "proj" / "harness" / "config" / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def settle(module, live: Path, package: Path, records: bool = False) -> str:
    return "\n".join(module.settle(live, package, module.package_blobs(package), records=records))


def case_unedited_replaced(module, stand: Path) -> list:
    """(1) живой = прошлый пакетный → после раскладки побайтно новый пакетный."""
    package = package_stand(stand, "pipeline.yaml", [PACKAGE_OLD, PACKAGE_NEW])
    live = live_stand(stand, "pipeline.yaml", PACKAGE_OLD)
    said = settle(module, live, package)
    troubles = []
    if live.read_bytes() != package.read_bytes():
        troubles.append("живой не равен новому пакетному")
    if "заменён (не правился)" not in said:
        troubles.append(f"итог не назвал замену: {said!r}")
    return troubles


def case_owner_edit_kept(module, stand: Path) -> list:
    """(2) правка владельца + нет верхнего ключа → ключ дописан с комментарием, правка цела."""
    package = package_stand(stand, "pipeline.yaml", [PACKAGE_OLD, PACKAGE_NEW])
    owner = PACKAGE_OLD.replace("срочно: 3", "срочно: 7  # владелец 12.11")
    live = live_stand(stand, "pipeline.yaml", owner)
    before = yaml.safe_load(owner)
    said = settle(module, live, package)
    text = live.read_text(encoding="utf-8")
    troubles = []
    try:
        after = yaml.safe_load(text)
    except yaml.YAMLError as error:
        return [f"после досылки файл не читается: {error}"]
    if not isinstance(after, dict):
        return [f"после досылки не словарь: {after!r}"]
    if len(after) != len(before) + 1:
        troubles.append(f"верхних ключей до {len(before)}, после {len(after)} (ждали +1)")
    if after.get("помощники") != {"мелкая": {"всего": 2}}:
        troubles.append(f"помощники не дописаны значением пакета: {after.get('помощники')!r}")
    if after.get("веса") != {"срочно": 7}:
        troubles.append(f"правка владельца потеряна: веса = {after.get('веса')!r}")
    if not owner_lines_kept(owner, text):
        troubles.append("строка владельца потеряна или переставлена")
    if "# владелец 12.11" not in text or "# Помощники: потолок запусков на задачу." not in text:
        troubles.append("комментарий владельца или блока пакета потерян")
    if "дописано" not in said or "помощники" not in said:
        troubles.append(f"итог не назвал дописанный ключ: {said!r}")
    again = settle(module, live, package)
    if live.read_text(encoding="utf-8") != text or "дописано" in again:
        troubles.append(f"повтор не пуст: {again!r}")
    return troubles


def owner_lines_kept(owner: str, text: str) -> bool:
    """Все строки владельца стоят в тексте в прежнем порядке; между ними только добавленное."""
    rest = iter(text.splitlines())
    return all(line in rest for line in owner.splitlines())


NESTED_OLD = """\
модели:
  # Основная смена.
  смена: opus
  код: sonnet
  поиск: haiku

# Нижний раздел.
умолчание: haiku
"""
NESTED_NEW = NESTED_OLD.replace("  код: sonnet\n", """\
  # Чужой текст судит сильная модель.
  разбор:
    журналов: opus
    писем: sonnet
  код: sonnet
""").replace("  поиск: haiku\n", "  поиск: haiku\n  замер: haiku\n")
NESTED_OWNER = NESTED_OLD.replace("код: sonnet", "код: opus  # владелец 12.11")


def case_nested_added(module, stand: Path) -> list:
    """(3) вложенные ключи дописаны на место из пакета; значения, комментарии и порядок владельца целы."""
    package = package_stand(stand, "models.yaml", [NESTED_OLD, NESTED_NEW])
    live = live_stand(stand, "models.yaml", NESTED_OWNER)
    said = settle(module, live, package)
    text = live.read_text(encoding="utf-8")
    want = NESTED_NEW.replace("код: sonnet", "код: opus  # владелец 12.11")
    troubles = []
    if text != want:
        troubles.append(f"текст не равен пакетному с правкой владельца: {text!r}")
    if not owner_lines_kept(NESTED_OWNER, text):
        troubles.append("строка владельца потеряна или переставлена")
    if "модели.разбор" not in said or "модели.замер" not in said:
        troubles.append(f"дописанные вложенные не названы: {said!r}")
    if "дописано" in settle(module, live, package) or live.read_text(encoding="utf-8") != text:
        troubles.append("повтор не пуст")
    return troubles


def case_nested_other_indent(module, stand: Path) -> list:
    """(3а) отступ раздела у владельца другой, конца строки в файле нет → ключ лёг его отступом."""
    owner = "модели:\n    смена: opus\n    код: opus\n    поиск: haiku"
    package = package_stand(stand, "models.yaml", [NESTED_OLD, NESTED_NEW])
    live = live_stand(stand, "models.yaml", owner)
    settle(module, live, package)
    after = yaml.safe_load(live.read_text(encoding="utf-8"))
    want = {**yaml.safe_load(NESTED_NEW)["модели"], "код": "opus"}
    return [] if after == {"модели": want, "умолчание": "haiku"} else [f"получилось {after!r}"]


def case_nested_flow_named(module, stand: Path) -> list:
    """(3б) раздел владельца записан в одну строку → вложенный ключ назван, файл не тронут."""
    package = package_stand(stand, "models.yaml", [NESTED_OLD, NESTED_NEW])
    owner = "модели: {смена: opus, код: opus, поиск: haiku}\nумолчание: haiku\n"
    live = live_stand(stand, "models.yaml", owner)
    said = settle(module, live, package)
    troubles = [] if live.read_text(encoding="utf-8") == owner else ["поточный раздел переписан"]
    if "вложенные без ключа" not in said or "модели.замер" not in said:
        troubles.append(f"недописанный ключ не назван: {said!r}")
    return troubles


def case_removed_not_revived(module, stand: Path) -> list:
    """(3в) ключ был в истории живого файла и убран → не возвращён и назван; новый рядом дописан."""
    package = package_stand(stand, "models.yaml", [NESTED_OLD, NESTED_NEW])
    live = live_stand(stand, "models.yaml", NESTED_OWNER)
    had = NESTED_OWNER.replace("  поиск: haiku\n", "  поиск: haiku\n  замер: opus\n")
    committed_versions(stand, live, [(had, "v0"), (NESTED_OWNER, "v1")])
    said = settle(module, live, package)
    models = yaml.safe_load(live.read_text(encoding="utf-8"))["модели"]
    troubles = []
    if "замер" in models:
        troubles.append("убранный ключ воскрешён")
    if "разбор" not in models:
        troubles.append("новый ключ не дописан")
    if "убраны раньше, не возвращаю: модели.замер" not in said:
        troubles.append(f"убранный не назван: {said!r}")
    return troubles


def committed_versions(stand: Path, live: Path, versions: list) -> None:
    """Живой файл прошёл через versions, по коммиту на (текст, тема)."""
    project = stand / "proj"
    git(project, "init", "-q")
    git(project, "config", "user.email", "proba@stand")
    git(project, "config", "user.name", "proba")
    for text, subject in versions:
        live.write_text(text, encoding="utf-8")
        git(project, "add", "-A")
        git(project, "commit", "-q", "-m", subject)


def case_rollback_is_not_removal(module, stand: Path) -> list:
    """(3г) ключ дописан обновлением и снят откатом → следующее обновление дописывает его снова:
    возврат закоммичен, возврат только на диске, возврат коммитом Revert поверх новой правки."""
    package = package_stand(stand, "models.yaml", [NESTED_OLD, NESTED_NEW])
    laid = NESTED_NEW.replace("код: sonnet", "код: opus  # владелец 12.11")
    edited = NESTED_OWNER.replace("смена: opus", "смена: sonnet")
    troubles = []
    for name, versions, on_disk in (
            ("закоммичен", [(NESTED_OWNER, "до"), (laid, "настройки"), (NESTED_OWNER, "вернул файл")], NESTED_OWNER),
            ("на диске", [(NESTED_OWNER, "до"), (laid, "настройки")], NESTED_OWNER),
            ("Revert", [(NESTED_OWNER, "до"), (laid, "настройки"), (edited, 'Revert "настройки"')], edited),
            ("дверь обновления", [(NESTED_OWNER, "до"), (laid, "настройки"),
                                  (edited, "Откат укладки 1a2b3c4 → 5d6e7f8")], edited)):
        place = stand / name
        live = live_stand(place, "models.yaml", NESTED_OWNER)
        committed_versions(place, live, versions)
        live.write_text(on_disk, encoding="utf-8")
        said = settle(module, live, package)
        models = yaml.safe_load(live.read_text(encoding="utf-8"))["модели"]
        if "разбор" not in models or "замер" not in models:
            troubles.append(f"{name}: ключ после отката не вернулся: {said!r}")
    return troubles


def case_returned_is_named(module, stand: Path) -> list:
    """(3ж) владелец вычеркнул ровно дописанное → ключ вернулся, и итог говорит об этом и об обходе;
    обход из итога — вычеркнуть вместе с другой правкой — работает; известный откат так не назван."""
    package = package_stand(stand, "models.yaml", [NESTED_OLD, NESTED_NEW])
    laid = NESTED_NEW.replace("код: sonnet", "код: opus  # владелец 12.11")
    edited = NESTED_OWNER.replace("смена: opus", "смена: sonnet")
    words = "убирали раньше, вернул: модели.разбор, модели.замер"
    troubles = []
    for name, now, subject, returned, named in (
            ("вычеркнул дописанное", NESTED_OWNER, "настройки мои", True, True),
            ("вычеркнул с другой правкой", edited, "настройки мои", False, False),
            ("откат обновления", edited, "Откат укладки 1a2b3c4 → 5d6e7f8", True, False)):
        place = stand / name
        live = live_stand(place, "models.yaml", NESTED_OWNER)
        committed_versions(place, live, [(NESTED_OWNER, "до"), (laid, "настройки"), (now, subject)])
        said = settle(module, live, package)
        if ("замер" in yaml.safe_load(live.read_text(encoding="utf-8"))["модели"]) != returned:
            troubles.append(f"{name}: ключ {'не вернулся' if returned else 'вернулся'}: {said!r}")
        if (words in said) != named:
            troubles.append(f"{name}: итог {'молчит о возврате' if named else 'назвал возврат зря'}: {said!r}")
    return troubles


def case_owner_subject_is_not_rollback(module, stand: Path) -> list:
    """(3з) тема «Откат …» у коммита самого владельца его решения не отменяет."""
    package = package_stand(stand, "models.yaml", [NESTED_OLD, NESTED_NEW])
    laid = NESTED_NEW.replace("код: sonnet", "код: opus  # владелец 12.11")
    edited = NESTED_OWNER.replace("смена: opus", "смена: sonnet")
    troubles = []
    for subject in ("Откат моих настроек", "Откат укладки руками", "Revert настроек"):
        place = stand / subject
        live = live_stand(place, "models.yaml", NESTED_OWNER)
        committed_versions(place, live, [(NESTED_OWNER, "до"), (laid, "настройки"), (edited, subject)])
        said = settle(module, live, package)
        if live.read_text(encoding="utf-8") != edited:
            troubles.append(f"«{subject}»: убранный ключ вернулся: {said!r}")
    return troubles


def case_insert_changes_one_key(module, stand: Path) -> list:
    """(3д) раздел задвоен или кончается блоком «|+» → вставка задела бы другое, файл не тронут."""
    package = package_stand(stand, "models.yaml", [NESTED_OLD, NESTED_NEW])
    troubles = []
    for name, owner in (
            ("дубль раздела", NESTED_OWNER + "модели:\n  смена: haiku\n  код: haiku\n  поиск: opus\n"),
            ("блок «|+»", "модели:\n  смена: opus\n  код: opus\n  поиск: |+\n    слово\n\n\nумолчание: haiku\n")):
        live = live_stand(stand / name, "models.yaml", owner)
        before = yaml.safe_load(owner)
        said = settle(module, live, package)
        after = yaml.safe_load(live.read_text(encoding="utf-8"))
        if any(after["модели"].get(key) != value for key, value in before["модели"].items()):
            troubles.append(f"{name}: значение владельца изменилось: {after!r}")
        if "вложенные без ключа" not in said or "модели.замер" not in said:
            troubles.append(f"{name}: отменённая вставка не названа: {said!r}")
    return troubles


def case_empty_section_named(module, stand: Path) -> list:
    """(3е) раздел владельца без значения → недостающие ключи названы, файл не тронут."""
    package = package_stand(stand, "models.yaml", [NESTED_OLD, NESTED_NEW])
    owner = "модели:\nумолчание: haiku\n"
    live = live_stand(stand, "models.yaml", owner)
    said = settle(module, live, package)
    troubles = [] if live.read_text(encoding="utf-8") == owner else ["файл изменён"]
    if "вложенные без ключа" not in said or "модели" not in said:
        troubles.append(f"пустой раздел не назван: {said!r}")
    return troubles


def case_broken_untouched(module, stand: Path) -> list:
    """(4) вставка ломает YAML (живой — поточная запись) → файл не тронут, причина названа."""
    package = package_stand(stand, "pipeline.yaml", [PACKAGE_OLD, PACKAGE_NEW])
    owner = "{веса: {срочно: 7}, шаги: {мелкая: [тесты]}}\n"
    live = live_stand(stand, "pipeline.yaml", owner)
    said = settle(module, live, package)
    troubles = []
    if live.read_text(encoding="utf-8") != owner:
        troubles.append("файл изменён, хотя результат вставки не читается")
    if "не тронут" not in said:
        troubles.append(f"итог не сказал «не тронут»: {said!r}")
    leftovers = [p.name for p in live.parent.iterdir() if p.name != live.name]
    if leftovers:
        troubles.append(f"рядом остались временные файлы: {leftovers}")
    return troubles


def case_records_never_replaced(module, stand: Path) -> list:
    """(г) live-check-state.yaml = прошлый пакетный С ЗАПИСЯМИ → не заменён, ключ назван, не дописан."""
    package = package_stand(stand, "live-check-state.yaml", [RECORDS_OLD, RECORDS_NEW])
    live = live_stand(stand, "live-check-state.yaml", RECORDS_OLD)
    said = settle(module, live, package, records=True)
    troubles = []
    if live.read_text(encoding="utf-8") != RECORDS_OLD:
        troubles.append("записи установки переписаны (И-1)")
    if "отложено" not in said:
        troubles.append(f"недостающий верхний ключ записей не назван: {said!r}")
    return troubles


HOST_PIPELINE = """\
шаги:
  мелкая: [тесты]

# Какой файл в коде судит шаг.
читатели_шагов:
  тесты: 1
"""
PACKAGE_PIPELINE = "шаги:\n  мелкая: [тесты, мутации]\n"


def case_package_gets_host_keys(module, stand: Path) -> list:
    """(5) пакетная версия получает верхний ключ хозяина без комментария, значения пакета целы."""
    module.DECLARED = {"читатели_шагов": {"тесты": 1}}
    text, missing = module.keys_appended(PACKAGE_PIPELINE, HOST_PIPELINE)
    data = yaml.safe_load(text)
    troubles = []
    if missing != ["читатели_шагов"]:
        troubles.append(f"названы не те ключи: {missing!r}")
    if data.get("шаги") != {"мелкая": ["тесты", "мутации"]}:
        troubles.append(f"значение пакета изменено: {data.get('шаги')!r}")
    if data.get("читатели_шагов") != {"тесты": 1}:
        troubles.append("раздел хозяина не дописан")
    if "# Какой файл в коде судит шаг." in text:
        troubles.append("комментарий хозяина ушёл в пакет")
    if module.keys_appended(text, HOST_PIPELINE)[1]:
        troubles.append("повтор снова дописывает")
    return troubles


def case_package_gets_nested_key(module, stand: Path) -> list:
    """(5а) ключ, заведённый у хозяина внутри раздела, доходит в пакет; значения пакета целы."""
    module.DECLARED = yaml.safe_load(NESTED_NEW)
    text, missing = module.keys_appended(NESTED_OWNER, NESTED_NEW)
    troubles = [] if missing == ["модели.разбор", "модели.замер"] else [f"названы не те ключи: {missing!r}"]
    want = NESTED_NEW.replace("код: sonnet", "код: opus  # владелец 12.11")
    if text != want.replace("  # Чужой текст судит сильная модель.\n", ""):
        troubles.append(f"текст пакета не тот: {text!r}")
    return troubles


def case_owner_traces_stay(module, stand: Path) -> list:
    """(5б) объявленный ключ со следом хозяина всё равно остаётся у хозяина, чистый сосед уходит."""
    secret = "ghp_" + "a1B2" * 9
    host = NESTED_OLD.replace("  поиск: haiku\n", f"""\
  поиск: haiku
  имя: {OWNER_PROJECT.lower()}-бот
  {OWNER_PROJECT.lower()}: 1
  {'pass' + 'word'}: 12345678
  каталог: /srv/чужое
  ключ: {secret}
  чистый: haiku
""") + f"верх: {OWNER_PROJECT}\n"
    module.DECLARED = yaml.safe_load(host)
    del module.DECLARED["модели"]["каталог"]  # чужой путь судья имён не знает: его держит список
    text, missing = module.keys_appended(NESTED_OLD, host)
    troubles = [] if missing == ["модели.чистый"] else [f"в пакет ушли: {missing!r}"]
    leaked = [trace for trace in (OWNER_PROJECT, OWNER_USER, "/srv/", secret) if trace.lower() in text.lower()]
    return troubles + ([f"следов хозяина в тексте пакета: {len(leaked)}"] if leaked else [])


def case_unknown_value_stays(module, stand: Path) -> list:
    """(5г) в пакет идут объявленные ключи; прочее — только именем, комментарии — никогда."""
    unknown = {"почта": "someone@example.org", "адрес": "192.0.2.7", "сайт": "shop.example.org",
               "диск": "/data/чужое", "дом": "~/чужое", "слово": "просто-текст",
               "список": "[opus, someone@example.org]", "вглубь": "{ок: 1, чужое: shop.example.org}",
               "спрятано": '"\\u0425озяйский"', "пусто": "null", '"shop.example.org"': "1"}
    known = {"порог": "15", "доля": "0.5", "включено": "true", "модель": "opus",
             "полное": "claude-opus-5", "раздел": "{смена: opus, предел: 3}"}
    host = NESTED_OLD.replace("  поиск: haiku\n", "  поиск: haiku\n" + "".join(
        f"  # Писать someone@example.org.\n  {key}: {value}  # shop.example.org\n"
        for key, value in {**unknown, **known}.items()))
    module.DECLARED = {"модели": {key: yaml.safe_load(value) for key, value in known.items()}}
    text, missing = module.keys_appended(NESTED_OLD, host)
    want = [f"модели.{key}" for key in known]
    troubles = [] if missing == want else [f"ушли {missing!r}, ждали {want!r}"]
    if "example.org" in text:
        troubles.append("комментарий или значение хозяина в тексте пакета")
    return troubles


def case_personal_never_leaves(module, stand: Path) -> list:
    """(5ж) личное числом, именем модели или именем ключа: необъявленное не едет и названо без
    значения, у объявленного ключа едет объявленное значение, а не значение хозяина."""
    phone, chat, token = "7" + "9" * 10, "-100" + "8" * 10, "a1b2c3d4" * 4
    undeclared = {"телефон": phone, "чат": chat, "судья": f"claude-opus-{phone}",
                  "иван_петров": "1", OWNER_USER: "1", token: "1"}
    host = NESTED_OLD.replace("  поиск: haiku\n", "  поиск: haiku\n" + "".join(
        f"  {key}: {value}\n" for key, value in undeclared.items()) + f"  разбор: claude-opus-{phone}\n"
        f"  пороги: {{строк: {phone}, иван_петров: 1}}\n") + f"верхний_телефон: {phone}\nпетров_иван: 1\n"
    module.DECLARED = {"модели": {"разбор": "opus", "пороги": {"строк": 3}, "нет_у_хозяина": 1}}
    said = io.StringIO()
    with contextlib.redirect_stderr(said):
        text, missing = module.keys_appended(NESTED_OLD, host)
    want = yaml.safe_load(NESTED_OLD)
    want["модели"].update({"разбор": "opus", "пороги": {"строк": 3}})
    troubles = [] if missing == ["модели.разбор", "модели.пороги"] else [f"ушли {missing!r}"]
    if yaml.safe_load(text) != want:
        troubles.append(f"в пакете не только объявленное: {text!r}")
    silent = [key for key in [*(f"модели.{key}" for key in undeclared), "модели.пороги.иван_петров",
                              "верхний_телефон", "петров_иван"] if f"{key} в пакет не дописан" not in said.getvalue()]
    if silent:
        troubles.append(f"не названы: {silent!r}")
    if phone in said.getvalue() or chat in said.getvalue():
        troubles.append("в выводе очереди значение хозяина")
    return troubles


def case_real_declaration_carried(module, stand: Path) -> list:
    """(5з) данные сборки объявляют ключ «экономного», и он едет в пакет."""
    host = NESTED_OLD.replace("  код: sonnet\n", "  разбор_обновлений: opus\n  код: sonnet\n")
    text, missing = module.keys_appended(NESTED_OLD, host)
    return [] if (text, missing) == (host, ["модели.разбор_обновлений"]) else [f"ушли {missing!r}: {text!r}"]


def case_silent_git_no_carry(module, stand: Path) -> list:
    """(5д) хранилище проекта есть, а git его не читает: образцов не хватает, судить нельзя."""
    project = Path(os.environ["HARNESS_INSTALL_CONF"]).parent / "проект"
    project.mkdir()
    module.DECLARED = {"порог": 15}
    (project / ".git").write_text("gitdir: /нет/такого\n", encoding="utf-8")
    try:
        text, missing = module.keys_appended(NESTED_OLD, NESTED_OLD + "порог: 15\n")
    finally:
        shutil.rmtree(project)
    return [] if (text, missing) == (NESTED_OLD, []) else [f"дописано при молчащем git: {missing!r}"]


def case_judge_loaded_at_start(module, stand: Path) -> list:
    """(5е) очередь зовёт досылку после сдвига master: судья с диска там пропал или сменился."""
    scripts = stand / "scripts"
    shutil.copytree(ROOT / "scripts" / "lib", scripts / "lib", ignore=shutil.ignore_patterns("__pycache__"))
    for name in ("check-public-clean.py", "check-secrets.sh"):
        shutil.copy(ROOT / "scripts" / name, scripts / name)
    data = stand / "harness" / "config" / "public-build.yaml"
    data.parent.mkdir(parents=True)
    data.write_text("ключи_живых_настроек:\n  порог: 15\n", encoding="utf-8")
    spec = importlib.util.spec_from_file_location("live_settings_moved", scripts / "lib" / "live_settings.py")
    moved = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(moved)
    (scripts / "check-public-clean.py").unlink()
    data.unlink()
    host = NESTED_OLD + "порог: 15\n"
    troubles = [] if moved.keys_appended(NESTED_OLD, host)[1] == ["порог"] else ["загруженный судья не судит"]
    (scripts / "check-secrets.sh").unlink()
    if moved.keys_appended(NESTED_OLD, host) != (NESTED_OLD, []):
        troubles.append("судья секретов пропал, а ключ ушёл")
    if not any(str(getattr(item, "__file__", "")).endswith("check-public-clean.py") for item in sys.modules.values()):
        troubles.append("судьи нет среди загруженных модулей: очередь не узнает о его правке")
    return troubles


def case_no_passport_no_carry(module, stand: Path) -> list:
    """(5в) имён хозяина не узнать — судить нечем, и ключ в пакет не идёт."""
    passport = Path(os.environ["HARNESS_INSTALL_CONF"])
    kept = passport.read_text(encoding="utf-8")
    passport.write_text("", encoding="utf-8")
    module.DECLARED = yaml.safe_load(NESTED_NEW)
    try:
        text, missing = module.keys_appended(NESTED_OLD, NESTED_NEW)
    finally:
        passport.write_text(kept, encoding="utf-8")
    return [] if (text, missing) == (NESTED_OLD, []) else [f"дописано без паспорта: {missing!r}"]


def load_queue():
    spec = importlib.util.spec_from_file_location("merge_queue", ROOT / "scripts" / "merge-queue.py")
    queue = importlib.util.module_from_spec(spec)
    sys.modules["merge_queue"] = queue
    spec.loader.exec_module(queue)
    return queue


def case_queue_carries_host_keys(module, stand: Path) -> list:
    """(6) очередь слияния: пакетной pipeline.yaml недостаёт раздела вершины → он в переносе.
    Копия sample-27 на 0.15.0: раздел жил только у хозяина, и её пробы краснели."""
    from types import SimpleNamespace
    queue = load_queue()
    queue.live_settings.DECLARED = {"читатели_шагов": {"тесты": 1}}
    compare = queue._load("compare_with_package", ROOT / "scripts" / "compare-with-package.py")
    project = stand / "proj"
    live_stand(stand, "pipeline.yaml", HOST_PIPELINE)
    git(project, "init", "-q")
    git(project, "config", "user.email", "proba@stand")
    git(project, "config", "user.name", "proba")
    git(project, "add", "-A")
    git(project, "commit", "-q", "-m", "v0")
    package = stand / "pkg" / "harness" / "config" / "pipeline.yaml"
    package.parent.mkdir(parents=True)
    package.write_text(PACKAGE_PIPELINE, encoding="utf-8")
    ctx = SimpleNamespace(project=project, package=stand / "pkg")
    carried = queue.live_keys_carry(ctx, compare, "HEAD")
    troubles = []
    if [target for target, _ in carried] != [package]:
        troubles.append(f"в переносе не пакетная pipeline.yaml: {carried!r}")
    elif "читатели_шагов" not in (yaml.safe_load(carried[0][1]) or {}):
        troubles.append("раздел хозяина не в переносимом тексте")
    package.write_text(HOST_PIPELINE, encoding="utf-8")
    if queue.live_keys_carry(ctx, compare, "HEAD"):
        troubles.append("ключи сошлись, а перенос не пуст")
    return troubles


def owner_passport(root: Path) -> None:
    """Паспорт хозяина стенда: суд следов читает его, а не паспорт машины."""
    passport, conf = root / "install.conf", root / "harness.conf"
    passport.write_text(f'PROJECT_NAME="{OWNER_PROJECT}"\nPROJECT_DIR="{root}/проект"\n'
                        f'AGENT_USER="{OWNER_USER}"\n', encoding="utf-8")
    conf.write_text(f'STARTER_DIR="{root}/пакет"\n', encoding="utf-8")
    os.environ.update(HARNESS_INSTALL_CONF=str(passport), HARNESS_CONF=str(conf))
    os.environ.pop("HARNESS_STARTER", None)


def main() -> int:
    with tempfile.TemporaryDirectory(prefix="proba-live-passport-") as root:
        owner_passport(Path(root))
        return run_cases()


def run_cases() -> int:
    module = load_module()
    declared = getattr(module, "DECLARED", None)
    print("── Г3б: досылка ключей в живые YAML-настройки ──")
    for name, case in (
            ("(1) живой = прошлый пакетный → заменён новым побайтно", case_unedited_replaced),
            ("(2) правка владельца цела, верхний ключ дописан с комментарием, повтор пуст", case_owner_edit_kept),
            ("(3) вложенные ключи дописаны на своё место, строки владельца целы, повтор пуст", case_nested_added),
            ("(3а) отступ раздела у владельца другой — ключ лёг его отступом", case_nested_other_indent),
            ("(3б) раздел владельца в одну строку — ключ назван, файл не тронут", case_nested_flow_named),
            ("(3г) ключ, снятый откатом, следующим обновлением возвращается", case_rollback_is_not_removal),
            ("(3ж) вычеркнутый и возвращённый ключ назван в итоге, обход работает", case_returned_is_named),
            ("(3з) «Откат …» в теме коммита владельца не отменяет его решения", case_owner_subject_is_not_rollback),
            ("(3д) вставка, задевающая другое значение, отменена и названа", case_insert_changes_one_key),
            ("(3е) раздел без значения — недостающие ключи названы", case_empty_section_named),
            ("(3в) убранный из живого файла ключ не воскрешён, новый рядом дописан", case_removed_not_revived),
            ("(4) вставка ломает YAML → файл не тронут", case_broken_untouched),
            ("(г) записи установки не заменяются даже равные прошлому пакету", case_records_never_replaced),
            ("(5) пакетная версия получает раздел хозяина, значения пакета целы", case_package_gets_host_keys),
            ("(5а) вложенный ключ хозяина доходит в пакет, значения пакета целы", case_package_gets_nested_key),
            ("(5б) имя проекта, путь и секрет хозяина в пакет не уходят", case_owner_traces_stay),
            ("(5г) незнакомое значение и комментарий хозяина в пакет не уходят", case_unknown_value_stays),
            ("(5ж) личное числом или именем ключа в пакет не уходит, необъявленное названо", case_personal_never_leaves),
            ("(5з) объявленный в данных сборки ключ «экономного» едет в пакет", case_real_declaration_carried),
            ("(5д) git не ответил судье следов — в пакет не дописано ничего", case_silent_git_no_carry),
            ("(5е) судья следов загружен при старте: пропавший с диска файл хода не рвёт", case_judge_loaded_at_start),
            ("(5в) паспорт не прочитан — в пакет не дописано ничего", case_no_passport_no_carry),
            ("(6) очередь слияния переносит в пакет раздел, которого ему недостаёт", case_queue_carries_host_keys)):
        if module is None:
            report(name, [f"модуля нет: {MODULE}"])
            continue
        module.DECLARED = declared
        stand = Path(tempfile.mkdtemp(prefix="proba-live-settings-"))
        try:
            troubles = case(module, stand)
        except Exception as error:  # noqa: BLE001 — сбой случая и есть находка
            troubles = [f"исключение {type(error).__name__}: {error}"]
        finally:
            shutil.rmtree(stand, ignore_errors=True)
        report(name, troubles)
    print(f"ЖИВЫЕ НАСТРОЙКИ: случаев {cases}, неудач {failures}")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
