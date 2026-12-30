#!/usr/bin/env python3
"""К какому содержимому относится «Да» на удаление: когда задан вопрос и менялась ли цель после него.

Один суд у двери protected-delete.py и у сторожа команд (guard_data.py). Открыта ли кнопка, судит
owner_word.судить_кнопкой; менялось ли на диске — delete_list.drift.
"""
from __future__ import annotations

from pathlib import Path

import delete_list
import owner_word


def asked_at(folder: Path, goal: str, nonce: str) -> float:
    """Когда задан вопрос, под которым нажата кнопка; 0 — такой просьбы в журнале нет.

    Просьб на один предмет бывает две, и нажать можно под старой: время последней просьбы выдало бы
    перемены между ними за увиденные владельцем.
    """
    rows = map(owner_word.плоская_запись, owner_word._строки_журнала(folder / owner_word.ЖУРНАЛ_ЗАПРОСОВ, "журнал просьб"))
    return min((owner_word._moment(row) for row in rows if row and row["событие"] == "запрос"
                and nonce and row.get("nonce") == nonce and row.get("цель") == goal), default=0.0)


def changed_since_asked(paths: list[str], shown: float, linked: dict[tuple[int, int], tuple[int, int]]) -> str:
    """Почему «Да» на вопрос, заданный в shown, не о том, что сейчас на диске; пусто — о том самом.

    Один суд у двери protected-delete.py и у сторожа команд. Имени непрочитанного файла в ответе нет:
    в секретах оно бывает ключом.
    """
    if not shown:
        return "просьбы, под которой нажато «Да», в журнале нет — спроси заново (--спросить)"
    try:
        return next(filter(None, (delete_list.drift(path, shown, linked) for path in paths)), "")
    except OSError as err:
        # Новое «Да» закрытого не откроет: сверить и стереть его может только дверь под root.
        road = (". «Да» в силе, сверит и удалит дверь под root: sudo python3 scripts/protected-delete.py <полный путь цели>"
                if isinstance(err, PermissionError) else "")
        return f"цель не прочитана: {err.strerror}{road}"
