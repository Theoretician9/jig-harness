"""Чтение растущего файла с места остановки — одна дверь для сторожей, что ходят раз в минуту.

Место — словарь для JSON: сколько прочитано и печать прочитанного (его начало и конец). Подменён,
усечён или переписан файл — печать не сходится, чтение начинается сначала, и звонящий обязан
забыть накопленное: оно про другой файл.
"""
from __future__ import annotations

import hashlib
from typing import NamedTuple

# Начало узнаёт файл, конец — правку на месте. Коротким конец быть не может: записи транскрипта
# кончаются постоянными полями, и время записи лежит за сотни байт до перевода строки.
SEAL_BYTES = 4096


class Appended(NamedTuple):
    lines: list         # целые строки после места, байтами, без перевода строки
    tail: bytes         # строка без перевода в конце: писатель мог её не дописать, в место не входит
    mark: dict          # место после последней целой строки
    restarted: bool     # места в файле больше нет, прочитано всё с начала


def appended(path, mark: dict | None) -> Appended:
    """Новое в файле после места. Файла нет или он не читается — OSError."""
    with open(path, "rb") as stream:
        start = mark["position"] if mark and _seal(stream, mark["position"]) == mark["seal"] else 0
        stream.seek(start)
        data = stream.read()
        end = data.rfind(b"\n") + 1
        position = start + end
        seal = _seal(stream, position)
    return Appended(data[:end].split(b"\n")[:-1], data[end:], {"position": position, "seal": seal}, start == 0)


def _seal(stream, position: int) -> str:
    """Печать первых position байт: их начало и конец."""
    stream.seek(0)
    head = stream.read(min(SEAL_BYTES, position))
    stream.seek(max(0, position - SEAL_BYTES))
    return hashlib.sha256(head + stream.read(position - stream.tell())).hexdigest()
