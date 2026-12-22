#!/usr/bin/env python3
"""Сводка аккаунтов для коннектора виджета (MCP-маршрут панели /mcp).

    --записать          собрать сводку и положить в каталог панели (account-status.json)
    --показать          собрать и напечатать сводку (секретов в ней нет)
    --выпустить-ключ    завести секрет коннектора в SECRETS_DIR (есть — оставить), панели — его хэш;
                        печатает только путь файла секрета, не значение
    --адрес             напечатать адрес коннектора С СЕКРЕТОМ — для передачи владельцу в Cowork;
                        в журналы и отчёты этот вывод не класть

Раз в минуту сводку пишет live-map.py (scripts/lib/account_status.py → publish).
"""
import json
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "lib"))
import account_status  # noqa: E402


def main(argv):
    if argv == ["--записать"]:
        print(account_status.publish())
        return 0
    if argv == ["--показать"]:
        print(json.dumps(account_status.collect(), ensure_ascii=False, indent=1))
        return 0
    if argv == ["--выпустить-ключ"]:
        print(f"секрет коннектора: {account_status.issue_token()}")
        return 0
    if argv == ["--адрес"]:
        if not os.path.exists(account_status.token_path()):
            print("ОТКАЗ: секрета нет — сначала --выпустить-ключ", file=sys.stderr)
            return 1
        url = account_status.connector_url()
        if not url:
            print("ОТКАЗ: нет PANEL_URL в harness.conf — панель не выведена наружу (scripts/panel-expose.sh)",
                  file=sys.stderr)
            return 1
        print(url)
        return 0
    print(__doc__, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
