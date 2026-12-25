#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Сторож записи журналов-доказательств владельца инструментами записи.

PreToolUse на Write|Edit|NotebookEdit. Двери сторожа команд верят журналам $LOG_DIR
(inbox.jsonl, confirmations.jsonl, consent-buttons.jsonl…) и входящим $LOG_DIR/inbox/
как слову и кнопке владельца. Пишут их только диспетчер канала и двери согласия своим
процессом, поэтому запись из сессии — всегда подделка. Bash судит guard_bash.py;
этот хук закрывает Write, Edit, MultiEdit и NotebookEdit.

Список — данные: harness/config/owner-proof-journals.yaml. Путь сравнивается по
настоящему файлу (realpath): «..», относительный путь и симлинк решения не меняют.

Отказ — код 2, причина в stderr. Сбой самого хука — пропуск со строкой в stderr,
как у соседей: сломанный сторож не должен останавливать работу.
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent / "lib"))
import config  # noqa: E402
import yaml_fast  # noqa: E402
from orders_write_guard import FILE_TOOLS, write_targets  # noqa: E402

# Хук лежит в scripts/hooks/ проекта и в harness/hooks/ пакета: корень — на два выше в обоих.
REGISTRY = HERE.parent.parent / "harness" / "config" / "owner-proof-journals.yaml"
DENY = ("{path} — журнал-доказательство владельца: двери сторожа команд верят ему как слову "
        "или кнопке владельца, поэтому запись из сессии была бы подделкой. Пишут его только "
        "диспетчер канала и двери согласия своим процессом. Нужно согласие — кнопку просит "
        "оркестратор: python3 scripts/ask-consent.py. Прочитанное входящее переносится "
        "командой mv в inbox/обработано/. Список журналов: harness/config/owner-proof-journals.yaml.")


def protected(path: str, logs: str, registry: dict) -> bool:
    real = os.path.realpath(path)
    files = {os.path.join(logs, name) for name in registry.get("журналы") or []}
    dirs = [os.path.join(logs, name) for name in registry.get("каталоги") or []]
    return real in files or any(real == d or real.startswith(d + os.sep) for d in dirs)


def main() -> int:
    try:
        event = json.loads(sys.stdin.read())
        if event.get("tool_name") not in FILE_TOOLS:
            return 0
        logs = os.path.realpath(config.log_dir())
        registry = yaml_fast.load(REGISTRY.read_text(encoding="utf-8"))
        hits = [t for t in write_targets(event) if protected(t, logs, registry)]
    except Exception as error:  # noqa: BLE001 — сбой хука не запрещает работу
        print(f"owner_proof_write_guard: пропуск, хук не разобрал вход: {type(error).__name__}: {error}",
              file=sys.stderr)
        return 0
    if hits:
        print(DENY.format(path=hits[0]), file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    if sys.argv[1:2] == ["--help"]:
        print(__doc__)
        sys.exit(0)
    sys.exit(main())
