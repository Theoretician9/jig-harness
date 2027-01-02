"""Что сдвинулось в плане и когда: строка на каждое изменение этапов, хранится 14 дней.

Вид помнит, когда человек заходил в прошлый раз, и берёт отсюда строки новее. Шаг вперёд пишется сразу, шаг назад —
если продержался HOLD_S: снимок доски отстаёт от слияния на минуты, и бумага, ушедшая из ветки в master, на это время
не видна ни там, ни там.
"""
from __future__ import annotations

import json
from pathlib import Path

KEEP_S = 14 * 86400
HOLD_S = 15 * 60
CLOSED = "закрыта"


def mark_of(path: dict) -> dict:
    return {"этап": path["сейчас"] or CLOSED, "процент": path["процент"], "доли": {row["ключ"]: row["доля"] for row in path["этапы"]}}


def kind_of(was: dict | None, now: dict | None) -> str:
    """Чем стало изменение: возврат — пройденный этап снова не пройден, новая работа — пройден уже не на всю задачу."""
    if was is None or now is None:
        return "появилась" if was is None else "ушла из плана"
    lost = [key for key, share in was["доли"].items() if share > now["доли"].get(key, share)]
    if was["этап"] == CLOSED or any(not now["доли"][key] for key in lost):
        return "возврат"
    if lost:
        return "новая работа"
    return "вперёд" if now["процент"] > was["процент"] or was["доли"].keys() == now["доли"].keys() else "этапов стало больше"


def percents(plan: dict) -> dict:
    """{«веха» или «веха / пункт»: процент} по виду плана."""
    stages = [stage for stage in (plan["прошлая"], plan["сейчас"], plan["дальше"], *plan["потом"]) if stage]
    return {"|".join(filter(None, (stage["имя"], part and part["имя"]))): (part or stage)["процент"]
            for stage in stages for part in (None, *stage["пункты"])}


def read_rows(path: Path) -> tuple:
    """(целые записи, есть ли негодное). Запись, оборванная или испорченная, теряется одна, а не вместе с вкладкой."""
    text = path.read_text(encoding="utf-8", errors="replace") if path.is_file() else ""
    rows, lines = [], text.split("\n")
    for line in lines[:-1]:
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict) and row.keys() >= {"ts", "проценты", "задачи"}:
            rows.append(row)
    return rows, len(rows) < len(lines) - 1 or bool(lines[-1])


class Changes:
    """kept — память между снимками: прошлые отметки и с какого времени держится шаг назад."""

    def __init__(self, path: Path, kept: dict):
        self.path, self.kept, self.shown = path, kept, False      # shown — снимок истории этим процессом уже отдан
        self.rows, self.torn = read_rows(path)      # torn — в файле есть негодное: дописать нельзя, только переписать

    def settled(self, name: str, back: bool, now: float) -> bool:
        """Шаг вперёд — сразу; шаг назад — когда продержался."""
        held = self.kept["держатся"]
        if not back:
            held.pop(name, None)
            return True
        held[name] = min(now, held.get(name, now))      # часы ушли назад — ждать заново, а не до прежнего времени
        return now - held[name] >= HOLD_S and held.pop(name) is not None

    @staticmethod
    def same(was: dict, new: dict) -> bool:
        """Для человека ничего не сменилось: этап и процент те же. Доли, сдвинувшиеся меньше процента, — не событие."""
        return (was["этап"], was["процент"]) == (new["этап"], new["процент"]) and kind_of(was, new) != "возврат"

    def moved(self, section: str, fresh: dict, back, now: float) -> list:
        """[(имя, было, стало)] установившихся изменений; отметки прошлого снимка двигаются вместе с ними."""
        last, found = self.kept[section], []
        for name in [*fresh, *(name for name in last if name not in fresh)]:
            was, new = last.get(name), fresh.get(name)
            if was and new and section == "задачи" and self.same(was, new):
                last[name] = new
                self.kept["держатся"].pop(f"{section}|{name}", None)
            elif was == new:
                self.kept["держатся"].pop(f"{section}|{name}", None)
            elif self.settled(f"{section}|{name}", back(was, new), now):
                found.append((name, was, new))
                last.pop(name, None)
                last.update({name: new} if new is not None else {})
        return found

    def note(self, now: float, paths: dict, shown: dict) -> bool:
        """Сравнить снимок с прошлым; True — появилась строка. Первый снимок — точка отсчёта, а не изменения."""
        marks = {task: mark_of(path) for task, path in paths.items()}
        if "с" not in self.kept:
            self.kept.update({"с": now, "задачи": marks, "проценты": shown, "держатся": {}})
            return True
        tasks = self.moved("задачи", marks, lambda was, new: kind_of(was, new) in ("возврат", "новая работа", "ушла из плана"), now)
        lines = self.moved("проценты", shown, lambda was, new: new is None or was is not None and new < was, now)
        if not tasks and not lines:
            return False
        brief = lambda mark: mark and {"этап": mark["этап"], "процент": mark["процент"]}  # noqa: E731
        row = {"ts": now, "проценты": [{"имя": name, "было": was, "стало": new} for name, was, new in lines],
               "задачи": [{"id": task, "что": kind_of(was, new), "было": brief(was), "стало": brief(new)} for task, was, new in tasks]}
        self.write(row, now)
        return True

    def write(self, row: dict, now: float) -> None:
        alive = [old for old in self.rows if now - old["ts"] < KEEP_S]
        whole = len(alive) == len(self.rows) and not self.torn
        self.rows = [*alive, row]
        text = "".join(json.dumps(item, ensure_ascii=False) + "\n" for item in ([row] if whole else self.rows))
        if whole:
            with open(self.path, "a", encoding="utf-8") as handle:
                handle.write(text)
            return
        fresh = self.path.with_suffix(".tmp")
        fresh.write_text(text, encoding="utf-8")
        fresh.replace(self.path)
        self.torn = False

    def view(self, now: float, names) -> dict:
        """names(id) → название задачи. Имя процента «веха|пункт» разделено на поля: вид его не разбирает."""
        def line(item: dict) -> dict:
            stage, _, point = item["имя"].partition("|")
            return {"веха": stage, "пункт": point or None, "было": item["было"], "стало": item["стало"]}
        return {"отсчёт_с": max(self.kept["с"], now - KEEP_S), "изменения": [
            {"ts": row["ts"], "проценты": [line(item) for item in row["проценты"]],
             "задачи": [{**task, "имя": names(task["id"])} for task in row["задачи"]]} for row in reversed(self.rows)]}
