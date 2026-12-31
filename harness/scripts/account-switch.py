#!/usr/bin/env python3
"""Дверь записи профилей и запуска смены на аккаунте по ключу setup-token.

Единственное место, которое пишет profiles.json и state.json (под замком
`.lock`, tmp+rename). Каждая запись идёт после ЖИВОГО вызова ключом: смена,
поднятая на мёртвом ключе, не сможет даже откатить себя сама.

    --профиль-добавить <имя> --подпись S --орг O --ключ <файл в SECRETS_DIR> [--почта E]
                             --орг-владельца вместо --орг: ключ дал сам владелец (установка с готовыми
                             ключами) — организацию называет живой вызов, она дописывается в
                             LOGIN_EXPECTED_ORG. Только по его слову
                             --ключ-из <файл в SECRETS_DIR>: ключ ещё во временном файле; под имя --ключ он
                             встаёт после живого вызова, другой ключ под этим именем не затирается. Профиль
                             заведён, а его ключ пропал или пуст — принятый ключ той же организации возвращается
    --запуск <имя|login>     профиль, на котором поднимется СЛЕДУЮЩИЙ процесс смены
    --проверить              процесс смены несёт ключ профиля `запуск` и орг сошлась
    --сейчас                 одна строка «аккаунт: …»: смена с помощниками и демоны, без живого вызова
                             (код 3 и молчание — профили не заведены)
    --хочу <имя|login>       выбор владельца из бота: запись `запуск` и `переключение`, затем будит сторожа
                             (он дожидается тишины помощников и передачи дел, ротирует сам)
    --аварийно <имя|login>   тот же выбор с пометкой «аварийно»: сторож меняет сессию, не дожидаясь
                             передачи дел и помощников (передачу снимает кодом — слепок в docs/handover)
    --ждёт                   для сторожа: 0 + цель — ротировать; 3 — процесс уже на цели; 4 — после ротации
                             судить нечем, только итог; 1 — переключения нет
    --итог [--после-ротации] [--остановлено N]
                             для сторожа после подъёма: судит процесс, шлёт ОДНУ весть; неудача ручного → откат,
                             автоперехода → следующий кандидат
    --авто --от смена|демоны [--сухо]
                             аккаунт в лимите по ЖИВОМУ вызову → переход на свободный (зовут limit-watch и claude-demon)
    --авто --от смена --заранее --процент P --окно 5ч|7д --сброс N
                             для limit-watch: окно ключа смены дошло до LIMIT_SWITCH_AHEAD_PCT — переход без 429
    --готовность --процент P --окно 5ч|7д --сброс N
                             для limit-watch, когда окно ключа смены пересекло порог: выбирает кандидата заранее
                             и пишет state.json:готовность; без перехода, метки и вести. 0 — кандидат назван
                             (печатается имя), 4 — свободного нет или автопереход не сработает
    --в-лимите               для сторожа: живой вызов ключом смены, 0 — работать не может
                             (rejected или подписка отказала в доступе: 402/403, неоплата)

Печатает имя, отпечаток, организацию — ни ключа, ни пути файла ключа.
Коды: 0 — сделано, 1 — отказ или расхождение, 2 — проверить нечем (у --ждёт: 3 — подтвердить, не ротировать).
У --авто: 0 переход начат, 1 текущий не в лимите, 2 не время или судить нечем (в т. ч. все в лимите, а часа сброса
никто не назвал), 4 все в лимите, 5 переход уже идёт, 6 предел неудач.
Код 9 — дверь упала: 1 здесь значит «текущий не в лимите», упавшая дверь не вправе его изображать.
Ключ и имя файла ключа не попадают ни в вывод, ни в весть владельцу, ни в журнал двери.
"""
import argparse
import datetime
import functools
import hashlib
import importlib.util
import os
import subprocess
import sys
import time
from pathlib import Path

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "lib"))
import accounts  # noqa: E402
import events  # noqa: E402
from config import из_файла, путь_harness_conf, час_владельца  # noqa: E402

ВХОД = "login"
ПОДПИСЬ_ВХОДА = "вход /login"
ОЖИДАНИЕ_ПРОЦЕССА_СЕК = 120
ШАГ_ОЖИДАНИЯ_СЕК = 2
ОКНО_НЕУДАЧ_МИН = 6 * 60
НЕУДАЧНЫЕ_ИСХОДЫ = ("не перешёл", "цель в лимите", "не подтверждён", "застрял")
# Подписка отказала в доступе (неоплата, отозванный доступ): ключ принят, но работать
# аккаунт не будет до руки человека — для перехода это то же, что лимит без срока.
КОДЫ_ОТКАЗА_ДОСТУПА = (402, 403)

# Что дверь запомнила о решении, пока шла: уходит одной строкой журнала в конце.
_след: dict = {}


class Опередили(Exception):
    """Между чтением state.json и записью другая дверь изменила `переключение`."""


@functools.cache
def _сторож():
    """check-login-expiry.py — тот же код, не копия: процесс смены, ключ процесса, организация."""
    spec = importlib.util.spec_from_file_location("check_login_expiry", os.path.join(HERE, "check-login-expiry.py"))
    модуль = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(модуль)
    return модуль


CRASH_RC = 9   # дверь упала

# Тело двери — части lib/account_switch_<имя>.py. Они исполняются здесь, в пространстве имён этого модуля:
# подмена функции или константы двери в пробе видна каждой части. Без части — код 9, а не 1: единица
# значит «текущий не в лимите», и пропажа прошла бы за спокойный ответ.
PARTS = ("state", "profiles", "choice", "verdict", "current", "auto", "ahead")
try:
    PART_TEXTS = {path: path.read_text(encoding="utf-8") for path in (
        Path(__file__).resolve().parent / "lib" / f"account_switch_{part}.py" for part in PARTS)}
except FileNotFoundError as gone:
    if __name__ != "__main__":
        raise
    print(f"account-switch.py: нет части {gone.filename}: раскладка не закончена, повтори позже", file=sys.stderr)
    sys.exit(CRASH_RC)
for _part, _text in PART_TEXTS.items():
    exec(compile(_text, str(_part), "exec"), globals())
del _part, _text


def отказ(текст: str) -> int:
    print(f"ОТКАЗ: {текст}", file=sys.stderr)
    return 1


def _отметить(**поля) -> None:
    _след.update({k: v for k, v in поля.items() if v not in ("", None)})


def журнал_двери(код: int) -> None:
    """Одна строка account-switch.jsonl на решение. Ни ключа, ни пути, ни имени файла ключа."""
    исход = _след.pop("исход", "") or ("ok" if код == 0 else "error" if код == 9 else "refused")
    events.emit("scripts/account-switch.py", "account.switch", исход, journal="account-switch",
                data={**_след, "код": код})


def весть(текст: str) -> None:
    """Одно сообщение владельцу. Недоставленное — в stderr: смена от него не зависит.

    Все вести двери — о выборе или переходе, и при стоящей метке лимита канал придержал бы
    любую кодом 3: дверь сочла бы это сбоем, а владелец остался бы без ответа на кнопку.
    """
    отправка = os.environ.get("TG_SEND") or os.path.join(HERE, "tg_send.sh")
    try:
        subprocess.run(["bash", отправка, "--несмотря-на-лимит", текст, "--вид", "ответ"], check=True,
                       stdout=subprocess.DEVNULL, env={**os.environ, "HARNESS_SENDER": "scripts/account-switch.py"})
    except (subprocess.CalledProcessError, OSError) as беда:
        print(f"весть не ушла: {беда}", file=sys.stderr)


def путь_сторожа() -> str:
    return os.environ.get("ACCOUNT_WARDEN") or os.path.normpath(
        os.path.join(HERE, "..", "harness", "demons", "session-warden.sh"))


def разбудить_сторожа() -> int:
    """Сторож сам отвяжется и дождётся тишины; здесь только толчок."""
    return subprocess.run(["bash", путь_сторожа(), "--account-switch"], stdout=subprocess.DEVNULL, check=False).returncode


def _с_журналом(вход: str, действие) -> int:
    _отметить(вход=вход)
    код = действие()
    if not _след.get("сухо"):
        журнал_двери(код)
    return код


def main() -> int:
    р = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    р.add_argument("--профиль-добавить", dest="профиль_добавить")
    р.add_argument("--подпись")
    р.add_argument("--орг")
    р.add_argument("--орг-владельца", dest="орг_владельца", action="store_true")
    р.add_argument("--ключ")
    р.add_argument("--ключ-из", dest="ключ_из")
    р.add_argument("--почта")
    р.add_argument("--запуск")
    р.add_argument("--проверить", action="store_true")
    р.add_argument("--сейчас", action="store_true")
    р.add_argument("--хочу")
    р.add_argument("--аварийно")
    р.add_argument("--домой", action="store_true")
    р.add_argument("--ждёт", action="store_true")
    р.add_argument("--итог", action="store_true")
    р.add_argument("--авто", action="store_true")
    р.add_argument("--от", choices=("смена", "демоны"), default="смена")
    р.add_argument("--сухо", action="store_true")
    р.add_argument("--заранее", action="store_true")
    р.add_argument("--в-лимите", dest="в_лимите", action="store_true")
    р.add_argument("--после-ротации", dest="после_ротации", action="store_true")
    р.add_argument("--остановлено", type=int, default=0)
    р.add_argument("--готовность", action="store_true")
    р.add_argument("--процент", type=float)
    р.add_argument("--окно", choices=("5ч", "7д"))
    р.add_argument("--сброс", type=int)
    арг = р.parse_args()
    try:
        accounts.каталог()
    except PermissionError as беда:  # agent-state подменён или открыт группе панели: отказ с путём
        return отказ(str(беда))
    if арг.профиль_добавить:
        return добавить(арг)
    if арг.запуск:
        return запуск(арг)
    if арг.проверить:
        return проверить(арг)
    if арг.сейчас:
        return сейчас(арг)
    if арг.хочу:
        return _с_журналом("хочу", lambda: хочу(арг.хочу))
    if арг.аварийно:
        return _с_журналом("аварийно", lambda: хочу(арг.аварийно, аварийно=True))
    if арг.домой:
        return _с_журналом("домой", lambda: домой(арг))
    if арг.ждёт:
        return ждёт(арг)
    if арг.итог:
        return _с_журналом("итог", lambda: итог(арг))
    if арг.авто:
        if арг.заранее and None in (арг.процент, арг.окно, арг.сброс):
            р.error("--заранее требует --процент, --окно и --сброс")
        return _с_журналом("авто", lambda: авто(арг.от, арг.сухо, арг if арг.заранее else None))
    if арг.готовность:
        return _с_журналом("готовность", lambda: готовность(арг))
    if арг.в_лимите:
        return _с_журналом("в-лимите", lambda: в_лимите(арг))
    р.print_usage(sys.stderr)
    return 2


def главная() -> int:
    """Любое необработанное исключение — код 9: код 1 значит «текущий не в лимите» и заглушил бы
    весть о лимите у вызывающего."""
    try:
        return main()
    except Exception as беда:  # noqa: BLE001
        print(f"ОТКАЗ: дверь упала ({type(беда).__name__})", file=sys.stderr)
        _отметить(причина=f"необработанное исключение {type(беда).__name__}")
        if _след.get("вход") and not _след.get("сухо"):
            журнал_двери(9)
        return 9


if __name__ == "__main__":
    sys.exit(главная())
