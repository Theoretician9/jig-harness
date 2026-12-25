#!/usr/bin/env python3
"""Переносит поля проверки из рабочей копии строителя в свежую карту.

Агент строителя правит КОПИЮ карты: живую всё это время пишут другие. Сюда приходят
снимок до агента, копия после него и список задач порции. Из копии берутся только три
поля и только у задач порции: что бы агент ни сделал с остальным — заменил title,
удалил соседа, сломал YAML чужой карточки, — в живую карту это не попадёт.

Лок карты держит вызывающий (harness/demons/check-builder.sh), замену — cards.update_map.

    apply-check-fields.py --до <снимок> --после <копия> --карта <живая> --валидатор <файл> --задачи <id>…

Печатает «пропущено: <id> — <почему>» и последней строкой «перенесено: N».
Код возврата: 0 — карта записана, 4 — её отверг валидатор (причина последней строкой),
1 — перенос отменён; при 1 и 4 живая карта прежняя.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent / "lib"))
import cards  # noqa: E402

INVALID_RC = 4
CHECK_FIELDS = ("проверка", "проверить_владельцу", "как_проверить")
# По этим полям задача попала в порцию: сменилось любое — ответ агента о другой карточке.
JUDGED_FIELDS = ("status",) + CHECK_FIELDS


def card_of(text: str, task_id: str) -> dict | None:
    """Карточка словарём; None — её нет или она не читается."""
    found = cards.блок(text, task_id)
    if found is None:
        return None
    try:
        return cards.parse_map(found[0])[0]
    except (yaml.YAMLError, KeyError):
        return None


def bad_shape(name: str, value) -> str | None:
    if name != "проверка":
        return None if isinstance(value, str) and value.strip() else f"{name}: нужна непустая строка"
    if not isinstance(value, dict) or not isinstance(value.get("команда"), str) or not value.get("ждём"):
        return "проверка: нужны «команда» и «ждём»"
    return None


def set_field(block: str, name: str, value) -> str:
    """Блок карточки с полем `name`: прежнее значение вместе с подполями уходит, соседи целы."""
    lines = block.splitlines(keepends=True)
    indent = cards._field_indent(lines)
    start = next((n for n, line in enumerate(lines) if line.startswith(f"{indent}{name}:")), None)
    if start is not None:
        end = start + 1
        while end < len(lines) and (not lines[end].strip() or lines[end].startswith(indent + " ")):
            end += 1
        while not lines[end - 1].strip():      # пустые строки за полем — не его
            end -= 1
        del lines[start:end]
    cards._insert_field(lines, indent, f"{name}: {cards._flow(value)}")
    return "".join(lines)


def with_fields(block: str, fresh: dict, fields: dict) -> str:
    for name, value in fields.items():
        block = set_field(block, name, value)
    if cards.parse_map(block)[0] != {**fresh, **fields}:
        raise ValueError("вставка задела чужие поля")
    return block


def transfer(before: str, after: str, live: str, task_ids: list) -> tuple[str, int, list]:
    """(текст карты, сколько карточек перенесено, причины пропусков)."""
    moved, skipped = 0, []
    for task_id in task_ids:
        was, answer, fresh = (card_of(text, task_id) for text in (before, after, live))
        if was is None or answer is None:
            skipped.append(f"{task_id} — в копии агента карточки нет или она не читается")
            continue
        fields = {name: answer[name] for name in CHECK_FIELDS
                  if answer.get(name) is not None and answer[name] != was.get(name)}
        if not fields:
            skipped.append(f"{task_id} — агент способа проверки не дал")
            continue
        wrong = [reason for name, value in fields.items() if (reason := bad_shape(name, value))]
        if wrong:
            skipped.append(f"{task_id} — {'; '.join(wrong)}")
            continue
        if fresh is None:
            skipped.append(f"{task_id} — в живой карте карточки уже нет")
            continue
        changed = [name for name in JUDGED_FIELDS if fresh.get(name) != was.get(name)]
        if changed:
            skipped.append(f"{task_id} — сменилось, пока работал агент: {', '.join(changed)}")
            continue
        block, start, end = cards.блок(live, task_id)
        try:
            new_block = with_fields(block, fresh, fields)
        except (ValueError, TypeError, yaml.YAMLError) as error:     # одна странная карточка — не вся порция
            skipped.append(f"{task_id} — поля не вписались: {str(error).splitlines()[0]}")
            continue
        live = live[:start] + new_block + live[end:]
        moved += 1
    return live, moved, skipped


def main() -> int:
    parser = argparse.ArgumentParser()
    # Не циклом: какой довод — карта, check-map-writers.py читает из самого вызова.
    parser.add_argument("--до", dest="before", type=Path, required=True)
    parser.add_argument("--после", dest="after", type=Path, required=True)
    parser.add_argument("--карта", dest="live", type=Path, required=True)
    parser.add_argument("--валидатор", dest="gate", type=Path, required=True)
    parser.add_argument("--задачи", dest="tasks", nargs="+", required=True)
    args = parser.parse_args()
    before, after = (path.read_text(encoding="utf-8") for path in (args.before, args.after))
    report: list = []

    def build(live: str) -> str:
        text, moved, skipped = transfer(before, after, live, args.tasks)
        report[:] = [f"пропущено: {reason}" for reason in skipped] + [f"перенесено: {moved}"]
        return text

    try:
        cards.update_map(args.live, build, args.gate)
    except cards.MapInvalid as error:
        print(error)
        return INVALID_RC
    print("\n".join(report))
    return 0


if __name__ == "__main__":
    sys.exit(main())
