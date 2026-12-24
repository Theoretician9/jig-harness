#!/usr/bin/env python3
"""Тонкий клиент панели для диспетчера: спросить службу, а не лезть в её файлы.

Почему так. Состояние панели (токены входа, сессии, ожидания подтверждений)
пишет ОДНА сторона — служба, под своим пользователем. Когда в те же файлы писал
ещё и диспетчер под своим, права молча расходились: файл создавался группой
пишущего, и вторая сторона его не читала. Живая улика 11.09.2026 — владелец
открыл присланную ссылку и увидел «устарела», хотя токен был свежий.

Поэтому диспетчер ничего не пишет, а зовёт службу по localhost. Эти маршруты
доступны только с самой машины (служба слушает 127.0.0.1 и отличает прямой
вызов от прошедшего через nginx), а снаружи закрыты в конфиге nginx.

Прогон:
    client.py --ссылка <chat_id>      → ссылка входа или причина отказа
    client.py --выйти <chat_id>       → отозвать все пропуска
    client.py --ответ "да 7391"       → отдать службе ответ владельца
    client.py --pin-release-key key|passport <отпечаток>
                                      → шаг доставки ключа выпуска; код 3 — у службы нет маршрута,
                                        4 — служба не ответила
"""
import json
import os
import sys
import urllib.error
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import settings                                      # noqa: E402

АДРЕС = os.environ.get("PANEL_LOCAL", "http://127.0.0.1:8787")


def внутренний_ключ() -> tuple[str, str]:
    """Общий секрет со службой: маршруты /vnutr/ доказываются им (F-sec-01).

    Возвращает (ключ, причина). Каталог — боевая константа: прежняя цепочка
    окружения (PANEL_SECRETS_DIR → SECRETS_DIR) уводила клиента к каталогу
    паспорта, ключа там нет, и владелец получал в чат «нет такой страницы»
    вместо причины (ревью безопасности 13.09.2026, F-sec-05).

    «Файла нет» и «нет прав» — разные ответы: второй означает, что процесс не
    в группе harness-panel, и это чинится, а не пересказывается 404-м.
    """
    файл_ключа = settings.СОСТОЯНИЕ_ПАНЕЛИ / "панель-внутренний-ключ"
    try:
        return файл_ключа.read_text(encoding="utf-8").strip(), ""
    except FileNotFoundError:
        return "", f"ключ панели не заведён: {файл_ключа} — служба ещё не стартовала"
    except PermissionError:
        return "", (f"ключ панели не прочитан: {файл_ключа} — нет прав. "
                    f"Процесс не в группе harness-panel: id -nG")
    except OSError as беда:
        return "", f"ключ панели не прочитан: {файл_ключа} — {беда}"


def позвать(путь: str, данные: dict, срок: int = 10) -> tuple[int, dict]:
    ключ, причина = внутренний_ключ()
    if not ключ:
        # В службу не идём вовсе: без ключа она ответит 404, и владелец
        # прочитает «нет такой страницы» вместо настоящей причины.
        return 0, {"беда": причина}
    запрос = urllib.request.Request(
        f"{АДРЕС}{путь}", data=json.dumps(данные).encode(),
        headers={"Content-Type": "application/json",
                 "X-Panel-Key": ключ}, method="POST")
    try:
        with urllib.request.urlopen(запрос, timeout=срок) as ответ:
            return ответ.status, json.loads(ответ.read().decode("utf-8"))
    except urllib.error.HTTPError as беда:
        try:
            return беда.code, json.loads(беда.read().decode("utf-8"))
        except ValueError:
            return беда.code, {}
    except OSError as беда:
        return 0, {"беда": f"служба панели не отвечает: {беда}"}


def main(argv: list[str]) -> int:
    if "--ссылка" in argv:
        код, ответ = позвать("/vnutr/token", {"chat_id": argv[argv.index("--ссылка") + 1]})
        print(ответ.get("ссылка") or ответ.get("беда") or "панель не ответила")
        return 0 if код == 200 else 2
    if "--выйти" in argv:
        код, ответ = позвать("/vnutr/vyjti", {"chat_id": argv[argv.index("--выйти") + 1]})
        print("все пропуска панели отозваны" if код == 200
              else ответ.get("беда", "не вышло"))
        return 0 if код == 200 else 2
    if "--ответ" in argv:
        код, ответ = позвать("/vnutr/otvet", {"текст": argv[argv.index("--ответ") + 1]})
        # Служба недоступна — это НЕ «ответ панели»: сообщение владельца должно
        # пойти своим обычным путём, а не пропасть.
        print(ответ.get("итог", "не ответ панели") if код == 200 else "не ответ панели")
        return 0
    if argv[:1] == ["--pin-release-key"] and len(argv) == 3:
        код, ответ = позвать("/vnutr/pin-release-key", {"step": argv[1], "finger": argv[2]}, срок=90)
        print(ответ.get("итог") or ответ.get("беда") or "панель не ответила")
        return {200: 0, 404: 3, 0: 4}.get(код, 1)
    print(__doc__)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
