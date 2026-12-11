"""Новые ключи образца harness.conf — в конфиг копии, вставкой в конец, и их имена — в отчёт.

Зачем отдельно от доустановки. Доустановка (install-new.py) тоже дописывает ключи образца,
но её итог виден только в журнале постановки, а человеку «Что нового» советовало «проверьте,
что параметр есть» (10.12). Владелец: «Пользователь не должен проверять». Здесь — последнее
слово постановки: ключ, которого всё ещё нет, дописан, а имена ключей этого обновления едут
хозяину отчётом установки.

Покрыт только harness.conf: живые YAML-настройки досылает раскладчик (live_settings.py),
install.conf — root-файл, его не трогаем.

Закомментированный `# KEY=` в конфиге копии — слово владельца («держит умолчание кода»):
ключ считается стоящим.
"""
import re
from pathlib import Path

import config as конф_модуль
import panel_writer as писатель

ALERT_KEY = "update:config-backfill"
ASSIGNED = re.compile(r"\s*([A-Z][A-Z0-9_]*)\s*=")
COMMENTED = re.compile(r"\s*#\s*([A-Z][A-Z0-9_]*)=")


def assigned(text: str) -> dict:
    return конф_модуль.из_текста(text)


def present(text: str) -> set:
    """Ключи, которые конфиг ставит или владелец закомментировал."""
    return {m.group(1) for line in text.splitlines() if (m := ASSIGNED.match(line) or COMMENTED.match(line))}


def sample_blocks(sample: str) -> dict:
    """{ключ: текст блока}: присваивание образца с комментарием прямо над ним, в порядке образца."""
    blocks, comment = {}, []
    for line in sample.splitlines():
        if line.lstrip().startswith("#"):
            comment.append(line)
            continue
        m = ASSIGNED.match(line)
        if m:
            blocks[m.group(1)] = "\n".join([*comment, line]) + "\n"
        comment = []
    return blocks


def backfill_text(live: str, sample: str) -> tuple:
    """(конфиг, дописанные): недостающие ключи образца в конец; прежний текст — байт-в-байт."""
    blocks = sample_blocks(sample)
    missing = [key for key in blocks if key not in present(live)]
    if not missing:
        return live, []
    head = live if live.endswith("\n") or not live else live + "\n"
    return head + "\n" + "\n".join(blocks[key] for key in missing), missing


def _before_keys(archive) -> set | None:
    """Ключи конфига до доустановки этого прогона (снимок update.py); нет снимка — None."""
    snapshot = Path(archive) / "harness.conf.до" if archive else None
    if snapshot is None or not snapshot.is_file():
        return None
    return present(snapshot.read_text(encoding="utf-8"))


def after_install(root: Path, archive, alert) -> dict | None:
    """Дописать недостающее и назвать ключи этого обновления → строка отчёта или None.

    Отказ не валит постановку: беда в отчёт, тревога агенту через `alert(доводы)`."""
    live_path = Path(конф_модуль.путь_harness_conf())
    try:
        sample = (Path(root) / "harness" / "config" / "harness.conf").read_text(encoding="utf-8")
        live = live_path.read_text(encoding="utf-8")
    except OSError as error:
        return _refused(alert, f"не прочитан: {error}", [])
    new, added = backfill_text(live, sample)
    if added:
        try:
            писатель.записать_атомарно(live_path, new)
        except OSError as error:
            return _refused(alert, f"не записан {live_path}: {error}", added)
    alert(["--resolve", ALERT_KEY])
    before = _before_keys(archive)
    keys = [k for k in sample_blocks(sample) if k not in before] if before is not None else added
    return {"дописаны": keys} if keys else None


def _refused(alert, why: str, keys: list) -> dict:
    alert(["--key", ALERT_KEY, "--watcher", "update",
           "--title", "Обновление: новые ключи образца не дописаны в harness.conf",
           "--text", f"{why}. Ключи: {', '.join(keys) or 'не посчитаны'}. Код новой версии "
                     "возьмёт умолчания; дописать из harness/config/harness.conf проекта."])
    return {"беда": why, "не дописаны": keys}
