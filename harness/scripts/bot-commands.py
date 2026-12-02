#!/usr/bin/env python3
"""Команды бота: кнопки в меню Telegram ставит КОД по данным.

Владелец 13.09.2026: «надо сделать вызов панели кнопкой прям в меню бота,
сейчас кстати перестало работать». Меню было пустым — `getMyCommands` отдавал
`[]`, — а команды приходилось угадывать словом и латиницей: слово «панель»
уходило в чат как обычное сообщение.

Два решения:

* **Список — ДАННЫЕ** (`harness/config/bot-commands.yaml`). Добавить кнопку —
  строка в файле, а не правка бота.
* **Сверка, а не надежда.** `--проверить` спрашивает Telegram, что у него
  стоит, и сравнивает с данными. Поставить один раз и надеяться нельзя: меню
  живёт на стороне Telegram, его может затереть другой клиент или сброс бота.

Прогон:
    python3 scripts/bot-commands.py --поставить
    python3 scripts/bot-commands.py --проверить   # гейт: 0 — совпадает
    python3 scripts/bot-commands.py --показать
    python3 scripts/bot-commands.py --selftest
Код возврата: 0 — совпадает/поставлено, 1 — расхождение, 2 — спросить нечем.
"""
import json
import os
import re
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent / "lib"))
import config as конф                                     # noqa: E402

КОРЕНЬ = Path(__file__).resolve().parent.parent
ДАННЫЕ = КОРЕНЬ / "harness" / "config" / "bot-commands.yaml"
API = os.environ.get("TG_API_BASE", "https://api.telegram.org")


class Отказ(Exception):
    """Спросить нечем: нет данных, нет токена, сеть молчит."""


def данные(путь=ДАННЫЕ) -> list:
    try:
        дано = yaml.safe_load(Path(путь).read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as беда:
        raise Отказ(f"данные команд не прочитаны ({путь}): {беда}") from беда
    команды = (дано or {}).get("команды") or []
    if not команды:
        raise Отказ(f"в {путь} нет ни одной команды")
    return команды


def harness_is_off() -> bool:
    """Выключен или файл состояния битый — меню то же: только «включить»."""
    каталог = os.environ.get("HARNESS_SWITCH_STATE_DIR") or конф.panel_state_dir()
    return (Path(каталог) / "harness-off.json").exists()


def menu_for_state(команды: list) -> list:
    """Набор меню по состоянию харнеса: `при_выключенном: только` стоит лишь выключенным."""
    выключен = harness_is_off()
    return [к for к in команды if (к.get("при_выключенном") == "только") == выключен]


def токен() -> str:
    """Токен бота — из секретов вне репозитория (И-3)."""
    из_окружения = os.environ.get("TG_TOKEN_FILE")
    путь = Path(из_окружения) if из_окружения else None
    if путь is None:
        каталог = Path(конф.secrets_dir())
        путь = каталог / "tg_bot_token"
    try:
        return путь.read_text(encoding="utf-8").strip()
    except OSError as беда:
        raise Отказ(f"токен бота не прочитан ({путь}): {беда}") from беда


def _позвать(метод: str, тело: dict | None = None) -> dict:
    адрес = f"{API}/bot{токен()}/{метод}"
    данные_запроса = None
    if тело is not None:
        данные_запроса = json.dumps(тело, ensure_ascii=False).encode("utf-8")
    запрос = urllib.request.Request(
        адрес, data=данные_запроса,
        headers={"Content-Type": "application/json"} if тело else {})
    try:
        with urllib.request.urlopen(запрос, timeout=20) as ответ:
            return json.loads(ответ.read().decode("utf-8"))
    except (urllib.error.URLError, OSError, ValueError) as беда:
        raise Отказ(f"Telegram не ответил на {метод}: {беда}") from беда


def в_телеграме() -> list:
    ответ = _позвать("getMyCommands")
    if not ответ.get("ok"):
        raise Отказ(f"getMyCommands отказал: {ответ}")
    return ответ.get("result") or []


def как_надо(команды: list) -> list:
    return [{"command": str(к["имя"]), "description": str(к["описание"])}
            for к in команды]


def расхождения(команды: list, стоит: list) -> list:
    надо = как_надо(команды)
    если_надо = {к["command"]: к["description"] for к in надо}
    если_стоит = {к.get("command"): k.get("description")
                  for к in стоит for k in [к]}
    беды = []
    for имя, описание in если_надо.items():
        if имя not in если_стоит:
            беды.append(f"/{имя}: кнопки нет в меню бота")
        elif если_стоит[имя] != описание:
            беды.append(f"/{имя}: подпись «{если_стоит[имя]}» вместо «{описание}»")
    for имя in если_стоит:
        if имя not in если_надо:
            беды.append(f"/{имя}: лишняя кнопка, её нет в данных")
    return беды


def поставить(команды: list) -> dict:
    ответ = _позвать("setMyCommands", {"commands": как_надо(команды)})
    if not ответ.get("ok"):
        raise Отказ(f"setMyCommands отказал: {ответ}")
    return ответ


def слова_команд(команды: list) -> dict:
    """Слово владельца → имя команды. Кнопка и слово ведут в одно место."""
    итог = {}
    for к in команды:
        итог[str(к["имя"]).lower()] = str(к["имя"])
        for слово in к.get("слова") or []:
            итог[str(слово).lower()] = str(к["имя"])
    return итог


def начала(к: dict) -> list:
    """Все формы вызова одной команды: имя и слова владельца."""
    return [str(к["имя"]).lower()] + [str(с).lower() for с in к.get("слова") or []]


def разобрать(команды: list, слово: str) -> tuple:
    """Сообщение владельца → (имя команды, аргумент). Не команда → ("", "").

    Точное совпадение решает всё, кроме одного случая: команда принимает
    АРГУМЕНТ («панель наружу my.example.com»). Тогда сообщение делится на
    начало-команду и хвост, и хвост обязан целиком совпасть с формой
    аргумента из данных. Разбор «по префиксу» без этого условия превратил бы
    в команду и рассказ «панель упала, посмотри».
    """
    # «/pause@бот» из группы и меню Telegram: суффикс адресует бота, команды не меняет.
    слово = re.sub(r"^/([a-z0-9_]+)@[a-z0-9_]+(?=\s|$)", r"/\1", слово.strip().lower()).lstrip("/")
    прямо = слова_команд(команды).get(слово)
    if прямо:
        return прямо, ""
    for к in команды:
        форма = к.get("аргумент")
        if not форма:
            continue
        for начало in начала(к):
            if not слово.startswith(начало + " "):
                continue
            хвост = слово[len(начало):].strip()
            if re.fullmatch(str(форма), хвост):
                return str(к["имя"]), хвост
    return "", ""


def _selftest() -> int:
    проба = КОРЕНЬ / "scripts" / "test_bot_commands.py"
    if not проба.exists():
        print(f"[команды бота] пробы нет: {проба}")
        return 1
    return subprocess.run([sys.executable, str(проба)], timeout=300).returncode


def главная(argv: list) -> int:
    if "--selftest" in argv:
        return _selftest()
    try:
        команды = данные()
        # Слова разбираются по ВСЕМ командам (диспетчер на выключенном принимает «включить»),
        # а меню — только по тем, что стоят в текущем состоянии.
        меню = menu_for_state(команды)
        if "--какая" in argv:
            # Слово владельца → имя команды. Зовёт диспетчер на каждое
            # сообщение: список форм живёт в данных, и повторять его в коде
            # бота значит завести вторую правду (правило «у факта один судья»).
            имя, аргумент = разобрать(команды, argv[argv.index("--какая") + 1])
            # Две строки: имя команды и её аргумент. Форма аргумента живёт в
            # данных — диспетчер второй раз её не описывает (у факта один судья).
            print(имя)
            print(аргумент)
            return 0 if имя else 1
        if "--слова" in argv:
            # Формы вызова одной команды, по строке. Нужен ПРОБАМ: самотест
            # диспетчера держал свою копию списка и судил её, а не данные —
            # разойдясь, они дали бы зелёный самотест при мёртвом канале
            # (ревизия 01.10.2026).
            имя_команды = argv[argv.index("--слова") + 1]
            для_команды = [к for к in команды if к.get("имя") == имя_команды]
            if not для_команды:
                print(f"bot-commands: команды «{имя_команды}» в данных нет", file=sys.stderr)
                return 2
            for слово in для_команды[0].get("слова", []):
                print(слово)
            return 0
        if "--показать" in argv:
            for к in как_надо(меню):
                print(f"/{к['command']} — {к['description']}")
            return 0
        if "--поставить" in argv:
            поставить(меню)
            беды = расхождения(меню, в_телеграме())
            if беды:
                print("[команды бота] поставлены, но Telegram отдаёт другое:")
                for б in беды:
                    print("   ", б)
                return 1
            print(f"[команды бота] в меню {len(меню)} кнопок, все на месте")
            return 0
        беды = расхождения(меню, в_телеграме())
    except Отказ as беда:
        print(f"[команды бота] {беда}", file=sys.stderr)
        return 2
    if беды:
        print(f"[команды бота] МЕНЮ РАЗОШЛОСЬ С ДАННЫМИ: {len(беды)}")
        for б in беды:
            print("   ", б)
        print("Починка: python3 scripts/bot-commands.py --поставить")
        return 1
    print(f"[команды бота] чисто: в меню {len(меню)} кнопок, как в данных")
    return 0


if __name__ == "__main__":
    sys.exit(главная(sys.argv[1:]))
