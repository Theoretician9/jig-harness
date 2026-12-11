#!/usr/bin/env python3
"""Обновление само дописывает новые ключи образца harness.conf в конфиг копии и пишет о них в отчёт.

Дефект (выпуск 10.12): «Что нового» сказало человеку «проверьте, что параметр порога
переключения при лимите есть в файле настроек». Владелец: «Пользователь не должен
проверять, что файл есть». Ключ — забота обновления: дописать из образца и назвать
в отчёте установки хозяину.

Решение о закомментированном ключе: `# KEY=…` в конфиге копии — слово владельца
(«выключил, держит умолчание кода»), ключ считается стоящим и не дописывается.
Так же судит гейт ключей образца (check-sample-config-keys.py) закомментированный
ключ образца.

Поломки, которые проба ловит: дописывать без комментария образца; переписывать файл
(yaml.dump, сортировка) вместо вставки в конец; дописывать закомментированный ключ;
дописывать дважды; терять симлинк или права; ронять обновление на отказе записи;
не нести имена ключей в отчёт установки.

    python3 scripts/test_update_config_keys.py      # 0 — падений 0
"""
import importlib.util
import os
import re
import stat
import sys
import tempfile
from pathlib import Path

import yaml

HERE = Path(__file__).resolve().parent
SUBJECT = Path(os.environ.get("CONFIG_BACKFILL_UNDER_TEST") or HERE / "lib" / "config_backfill.py")
UPDATE = Path(os.environ.get("UPDATE_UNDER_TEST") or HERE / "update.py")

failures, paths = 0, 0


def check(name: str, want, got) -> None:
    global failures, paths
    paths += 1
    if want == got:
        print(f"  ок    {name}")
    else:
        failures += 1
        print(f"  ПЛОХО {name}: ждали {want!r}, вышло {got!r}")


def load(path: Path, name: str):
    sys.path.insert(0, str(HERE / "lib"))
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


SAMPLE = """# Образец харнеса.
OLD_KEY="1"

# Порог переключения при лимите, процент окна.
# 101 — переход заранее выключен.
LIMIT_SWITCH_AHEAD_PCT=101
# Ключ, который владелец копии закомментировал.
QUIET_KEY="1"
NEW_PLAIN="x y"
"""

LIVE = """# Конфиг копии: свой порядок и свои комментарии.
OLD_KEY="5"   # значение владельца
# QUIET_KEY="1"  выключено владельцем
LOCAL_ONLY=1
"""


def stand(tmp: Path) -> tuple:
    """Корень проекта с образцом и живой конфиг симлинком в каталог агента (как /etc/harness)."""
    root = tmp / "proj"
    (root / "harness" / "config").mkdir(parents=True)
    (root / "harness" / "config" / "harness.conf").write_text(SAMPLE, encoding="utf-8")
    agent = tmp / "etc" / "agent"
    agent.mkdir(parents=True)
    real = agent / "harness.conf"
    real.write_text(LIVE, encoding="utf-8")
    os.chmod(real, 0o640)
    link = tmp / "etc" / "harness.conf"
    link.symlink_to("agent/harness.conf")
    return root, link, real


def text_cases(cb) -> None:
    new, added = cb.backfill_text(LIVE, SAMPLE)
    check("1 дописаны только новые ключи образца, в его порядке", ["LIMIT_SWITCH_AHEAD_PCT", "NEW_PLAIN"], added)
    check("1 конфиг копии сохранён байт-в-байт в начале", True, new.startswith(LIVE))
    block = "# Порог переключения при лимите, процент окна.\n# 101 — переход заранее выключен.\nLIMIT_SWITCH_AHEAD_PCT=101\n"
    check("1 ключ едет со своим комментарием образца", True, block in new[len(LIVE):])
    check("1 значение образца, значения копии не тронуты", ('5', '101', 'x y', '1'),
          tuple(cb.assigned(new).get(k) for k in ("OLD_KEY", "LIMIT_SWITCH_AHEAD_PCT", "NEW_PLAIN", "LOCAL_ONLY")))
    check("2 закомментированный владельцем ключ не дописан", False, "QUIET_KEY" in cb.assigned(new))
    again, added_again = cb.backfill_text(new, SAMPLE)
    check("3 повторный прогон ничего не меняет", (new, []), (again, added_again))
    full = SAMPLE
    check("3 конфиг, где всё есть, не тронут", (LIVE + full, []),
          cb.backfill_text(LIVE + full, SAMPLE))


def file_cases(cb, tmp: Path) -> None:
    root, link, real = stand(tmp / "файл")
    os.environ["HARNESS_CONF"] = str(link)
    archive = tmp / "файл" / "архив"
    archive.mkdir()
    # Доустановка этого же прогона уже дописала NEW_PLAIN: снимок «до» его не знает.
    (archive / "harness.conf.до").write_text(LIVE, encoding="utf-8")
    real.write_text(LIVE + 'NEW_PLAIN="x y"\n', encoding="utf-8")
    alerts = []
    line = cb.after_install(root, archive, alerts.append)
    check("4 отчёт: ключи этого обновления — и дописанные доустановкой, и свои",
          {"дописаны": ["LIMIT_SWITCH_AHEAD_PCT", "NEW_PLAIN"]}, line)
    check("4 запись в настоящий файл, симлинк цел", (True, "101"),
          (link.is_symlink(), cb.assigned(real.read_text(encoding="utf-8")).get("LIMIT_SWITCH_AHEAD_PCT")))
    check("4 права файла копии прежние", 0o640, stat.S_IMODE(os.stat(real).st_mode))
    check("4 удача снимает тревогу", [["--resolve", "update:config-backfill"]], alerts)
    before = real.read_bytes()
    check("5 второй прогон: писать нечего", None, cb.after_install(root, None, lambda a: None))
    check("5 второй прогон файл не тронул", before, real.read_bytes())

    root, link, real = stand(tmp / "закрыт")
    os.environ["HARNESS_CONF"] = str(link)
    os.chmod(real, 0o440)
    os.chmod(real.parent, 0o550)
    alerts = []
    try:
        line = cb.after_install(root, None, alerts.append)
    except Exception as error:  # noqa: BLE001 — проба судит именно «не валит»
        line = {"исключение": repr(error)}
    finally:
        os.chmod(real.parent, 0o750)
    check("6 отказ записи не валит: беда в отчёте, ключи названы", (True, ["LIMIT_SWITCH_AHEAD_PCT", "NEW_PLAIN"]),
          (bool((line or {}).get("беда")), (line or {}).get("не дописаны")))
    check("6 отказ — тревога агенту под своим ключом", True,
          any("update:config-backfill" in a and "--key" in a for a in alerts))
    check("6 файл копии не тронут", LIVE, real.read_text(encoding="utf-8"))


def report_cases(tmp: Path) -> None:
    root, link, real = stand(tmp / "отчёт")
    os.environ["HARNESS_CONF"] = str(link)
    module = load(UPDATE, "update_under_config_keys")
    sent = []
    module._послать_находку = lambda текст, *a, **k: sent.append(текст) or ""
    module._перезапуститься_новой_версией = lambda argv: None
    module._сказать_владельцу = lambda текст: None
    module._позвать_писателя_тревог = lambda args: None
    module.КОРЕНЬ = root
    module.поставить = lambda **_: {"поставлено": True, "коммит": "a" * 40, "проверки": "красных 0",
                                     "архив раскладки": str(tmp / "отчёт" / "архив")}
    module.main(["--поставить"])
    block = re.search(r"```yaml\n(.*?)```", sent[0], re.S) if sent else None
    data = yaml.safe_load(block[1]) if block else {}
    check("7 постановка дописала ключ в конфиг копии", "101",
          module.конф_модуль.из_текста(real.read_text(encoding="utf-8")).get("LIMIT_SWITCH_AHEAD_PCT"))
    check("7 отчёт установки называет дописанные ключи",
          {"дописаны": ["LIMIT_SWITCH_AHEAD_PCT", "NEW_PLAIN"]}, data.get("ключи настроек"))


def main() -> int:
    with tempfile.TemporaryDirectory(prefix="update-config-keys-") as tmp:
        try:
            cb = load(SUBJECT, "config_backfill_under_test")
        except FileNotFoundError as error:
            check("0 модуль дописывания ключей есть", True, str(error))
            cb = None
        if cb:
            text_cases(cb)
            file_cases(cb, Path(tmp))
        report_cases(Path(tmp))
    print(f"update --ключи-образца: случаев {paths}, падений {failures}")
    return 0 if failures == 0 and paths else 1


if __name__ == "__main__":
    sys.exit(main())
