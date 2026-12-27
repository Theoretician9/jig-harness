#!/usr/bin/env python3
"""Значения, снятые по указаниям владельца, не вернулись: ни в этом дереве, ни в пакете.

Судится только хозяин харнеса (EVOLUTION_ROLE=host): у копии эти числа — её выбор.
Пакет судится отдельно: models.yaml и pipeline.yaml очередь слияния в него не носит, и
прежний предел уходил новым установкам, когда здесь он был давно снят.

    python3 scripts/test_owner_order_values.py
"""
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts" / "lib"))
import config  # noqa: E402

QUIET_RULE = "stay silent: write only a result, a problem or a question"
PULSE_RULE = "a pulse matters more than volume"
failed = 0


def check(name: str, expected, got) -> None:
    global failed
    if expected == got:
        print(f"  ок    {name}")
        return
    failed += 1
    print(f"  ПЛОХО {name}: ждали {expected!r}, получили {got!r}")


def judge_quiet_rule(tree: Path, label: str, name: str) -> None:
    text = " ".join((tree / name).read_text(encoding="utf-8").split())
    check(f"{label}: {name} — без новостей молчать", (True, False), (QUIET_RULE in text, PULSE_RULE in text))


def judge(tree: Path, label: str) -> None:
    settings = tree / "harness" / "config"

    def data(name: str) -> dict:
        return yaml.safe_load((settings / name).read_text(encoding="utf-8"))

    check(f"{label}: расчёту плана запуска дано 12 с", 12, data("helper-roles.yaml")["вывод_роли"]["таймаут_плана_с"])
    check(f"{label}: у opus нет предела строк кода", None, data("models.yaml")["мелкая_правка"].get("предел_строк"))
    levels = data("pipeline.yaml")["помощники"]
    for level in ("обычная", "хакатон"):
        check(f"{label}: уровень «{level}» без потолка помощников", 0, levels[level]["всего"])
    schedule = [job["расписание"] for job in data("system-jobs.yaml")["задания"] if job["имя"] == "session-warden"]
    check(f"{label}: сторож сессий ходит раз в 15 минут", ["*/15 * * * *"], schedule)
    period = config.из_файла(str(settings / "harness.conf")).get("WARDEN_PERIOD_MIN")
    check(f"{label}: WARDEN_PERIOD_MIN — 15", "15", period)
    for name in ("harness/CLAUDE.md", "harness/шаблоны-задач/CLAUDE-EN.md.in"):
        judge_quiet_rule(tree, label, name)


def main() -> int:
    role = config.конфиг(config.путь_harness_conf()).get("EVOLUTION_ROLE")
    if role != "host":
        print(f"не судится: установка не хозяин харнеса (EVOLUTION_ROLE={role or 'нет'}), числа — её выбор")
        return 0
    judge(ROOT, "дерево")
    package = config.katalog_paketa()
    if package.is_dir():
        judge(package, "пакет")
        # Корневой CLAUDE.md пакета не собирает никто, и он едет в сборку; в дереве это живой файл проекта.
        judge_quiet_rule(package, "пакет", "CLAUDE.md")
    else:
        print(f"  пакета нет ({package}): судилось только дерево")
    print(f"SELFTEST: {'КРАСНЫЙ' if failed else 'зелёный'} (неудач {failed})")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
