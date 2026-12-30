#!/usr/bin/env python3
"""Самотест сторожа входа check-login-expiry.py: сроки, аккаунт, идущая смена, доступ, эталон.

Модель и Anthropic не зовутся, вход и конфиг машины не читаются: всё на своих значениях и
во временных каталогах. Образец ключа аккаунтов берётся из установщика пакета.

    python3 scripts/test_check_login_expiry.py        так же зовёт check-login-expiry.py --selftest
Дверь мутаций: LOGIN_EXPIRY_UNDER_TEST — судимый файл (по умолчанию — сосед).
Код: 0 — все случаи прошли, 1 — есть упавший.
"""
from __future__ import annotations

import contextlib
import datetime
import importlib.util
import io
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE / "lib"))
from config import katalog_paketa  # noqa: E402
from selftest_cases import Cases  # noqa: E402

SUBJECT = Path(os.environ.get("LOGIN_EXPIRY_UNDER_TEST") or HERE / "check-login-expiry.py").resolve()


def load_subject():
    spec = importlib.util.spec_from_file_location("login_expiry_under_test", SUBJECT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


login = load_subject()
FIRST = "feaf1d3b-0019-4bf8-944d-69d4e645731f"
SECOND = "5534b44f-51f5-424c-ae17-55043cac3e12"
# У владельца два аккаунта, оба законны: эталон — набор. И одна организация — набор, а не строка:
# по строке «not in» искал бы подстроку, а боевой путь даёт набор из конфига.
OWN = (FIRST, SECOND)
ONLY_FIRST = (FIRST,)
ALIEN = "00000000-dead-4000-8000-000000000000"
ALPHA = {"имя": "alpha", "орг": FIRST}


def judged(cases: Cases, rows, judge) -> None:
    """Строки (доводы судьи, код, имя случая): вердикт судьи — (код, строка)."""
    for args, code, name in rows:
        cases.check(name, code, judge(*args)[0])


def term_cases(cases: Cases) -> None:
    now = datetime.datetime(2026, 9, 11, 6, 0)

    def hours(access: int, refresh: int) -> tuple:
        return now + datetime.timedelta(hours=access), now + datetime.timedelta(hours=refresh)

    judged(cases, [
        ((hours(8, 1), now), 1, "БОЛЬНОЙ СЛУЧАЙ: доступ ещё жив 8 ч, а обновляющий ключ кончается через час"),
        ((hours(8, 30), now), 0, "оба срока далеко — молчим"),
        ((hours(-1, -1), now), 1, "срок уже прошёл — это тревога, а не молчание"),
        ((hours(1, 6), now), 1, "ровно на пороге — предупреждаем"),
        ((None, now), 2, "файла или полей нет — отказ, а не выдуманный запас"),
    ], login.вердикт)
    judged(cases, [
        ((None,), 0, "БОЛЬНОЙ СЛУЧАЙ: входа /login нет, в обороте ключ профиля — не тревога"),
        ((hours(-1, -1),), 0, "БОЛЬНОЙ СЛУЧАЙ: /login истёк, работа на ключе профиля — не тревога"),
        ((hours(8, 1),), 0, "/login истекает через час, работа на ключе профиля — не тревога"),
    ], lambda pair: login.вердикт(pair, now, профиль=ALPHA))
    line = login.вердикт(hours(-1, -1), now, профиль=ALPHA)[1]
    cases.check("истёкший /login при ключе профиля назван предупреждением, профиль — по имени", (True,) * 3,
                ("ПРЕДУПРЕЖДЕНИЕ" in line, "ВХОД ИСТЁК" in line, "ключе профиля alpha" in line))
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "вход.json"
        path.write_text(json.dumps({"claudeAiOauth": {
            "accessToken": "СЕКРЕТ-ТОКЕН", "refreshToken": "СЕКРЕТ-КЛЮЧ",
            "expiresAt": 1789117626756, "refreshTokenExpiresAt": 1789121442756}}), encoding="utf-8")
        line = login.вердикт(login.сроки(str(path)))[1]
    cases.check("БОЛЬНОЙ СЛУЧАЙ: значения токенов в выводе нет", False, "СЕКРЕТ" in line)


def carrier_cases(cases: Cases) -> None:
    """main целиком на подставных носителях: истёкший /login красен, пока на нём кто-то работает."""
    past = (datetime.datetime.now() - datetime.timedelta(hours=1),) * 2
    refused = (1, "Your organization has disabled Claude subscription access")
    profile = ("ключ профиля запуска alpha", "ключ-профиля")
    for carrier, shift, answer, want, name in (
            (profile, "ключ-профиля", (0, "жив"), 0, "БОЛЬНОЙ СЛУЧАЙ: запуск и смена на ключе профиля — код 0"),
            (profile, None, (0, "жив"), 0, "смены в панели нет, запуск на ключе профиля — код 0"),
            (profile, "", (0, "жив"), 1, "запуск на профиле, а идущая смена вошла по /login — красный"),
            (profile, "ключ-профиля", refused, 1, "ключ профиля отвергнут — красный держит [доступ]"),
            ((login.ОТКУДА_ПОДПИСКА, "ключ-входа"), "", (0, "жив"), 1, "профиля нет — красный")):
        subject = load_subject()
        fakes = {
            "чужие_файлы": lambda: [], "ключ_в_обороте": lambda: carrier, "сроки": lambda: past,
            "профиль_носителя": lambda key: ALPHA if key == "ключ-профиля" else None,
            "орг_ключа": lambda key, owner: (FIRST, ""), "ожидаемые_орг": lambda: OWN,
            "записать_историю": lambda pair: None, "записать_эталон": lambda org: False,
            "проба_свежа": lambda: None, "позвать_модель": lambda: answer, "запомнить_пробу": lambda code: None,
            "процесс_смены": lambda: None if shift is None else "1", "ключ_процесса": lambda pid: shift,
            "вход_после_старта": lambda pid: False, "оболочки_панелей": lambda: [], "отметиться": lambda: None}
        for attribute, fake in fakes.items():
            getattr(subject, attribute)  # переименованное в сторожа не должно уйти в живой вызов молча
            setattr(subject, attribute, fake)
        with mock.patch.object(sys, "argv", [str(SUBJECT)]), contextlib.redirect_stdout(io.StringIO()):
            code = subject.main()
        cases.check(f"/login истёк: {name}", want, code)


def account_cases(cases: Cases) -> None:
    """Больной случай — ключ принят, вызов отвечает, а подписка чужая: организации нет в наборе."""
    variable, key = f"переменная {login.ПЕРЕМЕННАЯ} из", "ключ профиля запуска alpha"
    judged(cases, [
        ((f"{variable} {login.КОНФИГ_ДЕМОНОВ}", ALIEN, ONLY_FIRST), 1,
         "БОЛЬНОЙ СЛУЧАЙ 10.10: носитель-переменная уводит работу на чужую подписку"),
        ((login.ОТКУДА_ПОДПИСКА, FIRST, OWN), 0, "один носитель и первый аккаунт владельца — молчим"),
        ((login.ОТКУДА_ПОДПИСКА, SECOND, OWN), 0,
         "БОЛЬНОЙ СЛУЧАЙ 12.10: ВТОРОЙ аккаунт владельца — тоже его, тревоги быть не должно"),
        ((f"{variable} профиля оболочки", FIRST, OWN), 0,
         "аккаунт тот, но носителей два — говорим, красным не красим"),
        ((login.ОТКУДА_ПОДПИСКА, "", OWN, "вызов не состоялся: таймаут"), 2,
         "организацию узнать не удалось — отказ прибора, а не выдуманный запас"),
        ((login.ОТКУДА_ПОДПИСКА, FIRST, ()), 2, "эталона в конфиге нет — сверять не с чем"),
        ((None, "", OWN), 2, "входить нечем — ни переменной, ни ключа подписки"),
        ((key, FIRST, OWN, "", ALPHA), 0, "ключ профиля запуска, организация совпала с профилем — аккаунт тот"),
        ((key, SECOND, OWN, "", ALPHA), 1, "ключ профиля запуска, но организация не профиля — красный"),
        ((key, "", OWN, "вызов не состоялся: таймаут", ALPHA), 2,
         "ключ профиля не принят или вызов не вышел — отказ прибора"),
    ], login.вердикт_аккаунта)


def pane_cases(cases: Cases) -> None:
    """Носитель в оболочке панели назван словами, но не красный: подъём смены его срывает."""
    for carriers, word, name in (
            ([("111", "ключ")], "ЖИВ носитель",
             "БОЛЬНОЙ СЛУЧАЙ 13.10: носитель жив в оболочке панели — сказано словами"),
            ([("111", "")], "носителя нет", "чистая оболочка — носителя нет"),
            ([("111", None)], "не прочитать", "БОЛЬНОЙ СЛУЧАЙ: окружение не прочитать — это не «чисто»"),
            ([("111", None), ("222", "ключ")], "ЖИВ носитель", "грязная оболочка перевешивает непрочитанную")):
        code, line = login.вердикт_оболочки(carriers)
        cases.check(name, (0, True), (code, word in line))


def shift_cases(cases: Cases) -> None:
    """Больной случай — носители на путях подъёма чисты, а агент вошёл чужим ключом из памяти tmux."""
    judged(cases, [
        (("ключ-из-окружения-процесса", ALIEN, OWN), 1,
         "БОЛЬНОЙ СЛУЧАЙ 10.10: идущая смена вошла чужим ключом — лечится ротацией"),
        (("", "", OWN), 0, "носителя в окружении смены нет — вход по подписке"),
        (("ключ", FIRST, OWN), 1, "носитель не из профиля, аккаунт владельца — красный (§7)"),
        (("ключ", SECOND, OWN), 1, "носитель не из профиля, аккаунт ВТОРОЙ владельца — тоже красный"),
        (("ключ", FIRST, OWN, "", ALPHA), 0, "ключ профиля, организация совпала с профилем — законно"),
        (("ключ", SECOND, OWN, "", ALPHA), 1, "ключ профиля, но организация не профиля — красный"),
        (("ключ", ALIEN, OWN, "", {"имя": "alpha", "орг": ALIEN}), 1,
         "профиль с организацией вне набора владельца — красный"),
        ((None, "", OWN), 2, "окружение процесса не прочитать — отказ прибора, не чистота"),
        (("ключ", "", OWN, "вызов не состоялся: таймаут"), 2,
         "носитель есть, организацию не узнать — отказ прибора"),
        (("ключ", ALIEN, ()), 2, "эталона в конфиге нет — сверять не с чем"),
    ], login.вердикт_смены)
    for comm, cmdline, want, name in (
            ("claude", b"claude\0--x", True, "программа claude — агент"),
            ("bash", b"bash\0/p/bin/claude\0--x", True, "скрипт claude за интерпретатором — агент"),
            ("bash", b"bash\0/p/scripts/claude-run.sh\0", False, "носитель claude-run.sh — ещё не агент"),
            ("sleep", b"sleep\0claude", False, "чужой процесс со словом claude в доводах — не агент")):
        cases.check(f"это_агент: {name}", want, login.это_агент(comm, cmdline))
    cases.check("БОЛЬНОЙ СЛУЧАЙ: ключ смены в выводе не печатается", False,
                "СЕКРЕТ" in login.вердикт_смены("СЕКРЕТ-ТОКЕН-СМЕНЫ", ALIEN, ONLY_FIRST)[1])


READY = "готов"


def child_key(env: dict):
    """Ключ из окружения живого процесса с НАЗВАННЫМ окружением; None и при неготовом ребёнке.

    /proc/<pid>/environ меняется только после exec, а Popen возвращается после fork: чтение сразу
    после запуска — гонка, красная и на верном коде. Готовность говорит сам ребёнок словом: имя
    программы в comm её не доказывает.
    """
    child = subprocess.Popen(["sh", "-c", f"echo {READY}; sleep 5"], env=env, stdout=subprocess.PIPE, text=True)
    try:
        return login.ключ_процесса(str(child.pid)) if child.stdout.readline().strip() == READY else None
    finally:
        child.kill()
        child.wait()


def environment_cases(cases: Cases) -> None:
    """На своих процессах: в /proc лежит окружение запуска, переменная, поставленная позже, туда не попадает."""
    clean = {k: v for k, v in os.environ.items() if k != login.ПЕРЕМЕННАЯ}
    cases.check("носитель в окружении процесса читается", "проба-носителя",
                child_key({**clean, login.ПЕРЕМЕННАЯ: "проба-носителя"}))
    cases.check("носителя в окружении нет — пусто, а не выдумка", "", child_key(clean))
    cases.check("процесса нет — None, а не выдуманная чистота", None, login.ключ_процесса("999999999"))


def access_cases(cases: Cases) -> None:
    """Больной случай — ключ «годен до» далёкой даты, а модель на него не отвечает."""
    disabled = "Your organization has disabled Claude subscription access"
    signed_out = "Not logged in · Please run /login"
    judged(cases, [
        ((1, f"{disabled} for Claude Code"), 1,
         "БОЛЬНОЙ СЛУЧАЙ 15.09: ключ отвергнут — красный, и текст отказа в строке"),
        ((0, "Жив."), 0, "модель ответила — доступ живой"),
        ((login.КОД_ЛИМИТА, "You've hit your weekly limit"), 0,
         "лимит доступа не опровергает — красным не красим"),
        ((1, ""), 1, "отказ без текста — всё равно красный, а не молчание"),
        ((1, "\n\n  Error: connect ETIMEDOUT\n"), 1, "первая НЕПУСТАЯ строка отказа попадает в вердикт"),
        ((1, signed_out, False), 0,
         "БОЛЬНОЙ СЛУЧАЙ первой установки: файла входа нет — «вход ещё не выполнен», не тревога"),
        ((1, signed_out, True), 1,
         "файл входа есть, а claude его не принял — по-прежнему «доступ не работает»"),
        ((1, "Error: connect ETIMEDOUT", False), 1, "файла входа нет, но отказ другой — красный, мягко не гасим"),
    ], login.вердикт_доступа)
    cases.check("БОЛЬНОЙ СЛУЧАЙ: причина отказа названа словами отказа", True,
                "disabled Claude subscription access" in login.вердикт_доступа(1, disabled)[1])


def freshness_cases(cases: Cases) -> None:
    """Красная проба не держится: починку ждут сразу."""
    now = datetime.datetime(2026, 9, 21, 12, 0)

    def ago(hours: int, code: int) -> str:
        return json.dumps({"ts": (now - datetime.timedelta(hours=hours)).isoformat(), "код": code})

    with tempfile.TemporaryDirectory() as folder:
        nest = Path(folder) / "проба.json"
        for text, fresh, name in (
                (ago(1, 1), False, "БОЛЬНОЙ СЛУЧАЙ: прошлая проба КРАСНАЯ — зовём снова, не ждём период"),
                (ago(1, 0), True, "зелёная проба час назад — держим период, модель не зовём"),
                (ago(9, 0), False, "зелёной пробе девять часов — период вышел, зовём снова"),
                ('{"код": 0}', False, "запись без времени — не выдумываем свежесть"),
                ("не json", False, "файл испорчен — зовём, а не считаем живым")):
            nest.write_text(text, encoding="utf-8")
            cases.check(name, fresh, login.проба_свежа(str(nest), 6, now) is not None)
        nest.unlink()
        cases.check("пробы не было — зовём, а не выдумываем запас", None, login.проба_свежа(str(nest), 6, now))


def pulse_cases(cases: Cases) -> None:
    with tempfile.TemporaryDirectory() as folder:
        nest = Path(folder) / "heartbeat"
        login.отметиться(str(nest))
        cases.check("БОЛЬНОЙ СЛУЧАЙ: прогон оставляет метку пульса", True, (nest / login.ИМЯ_МЕТКИ).exists())
        blocked = Path(folder) / "файл-а-не-каталог"
        blocked.touch()
        cases.check("каталог метки недоступен — сторож не падает", None, login.отметиться(str(blocked / "внутрь")))


def expected_cases(cases: Cases) -> None:
    """Пустой эталон заполняется замером, непустой — никогда: аккаунтов два, решает владелец."""
    with tempfile.TemporaryDirectory() as folder:
        os.environ["PANEL_NO_SUDO"] = "1"
        conf = Path(folder) / "harness.conf"
        conf.write_text('A="1"\nLOGIN_EXPECTED_ORG=""\nB="2"\n', encoding="utf-8")
        cases.check("БОЛЬНОЙ СЛУЧАЙ: пустой эталон записан замером, соседи целы", (True, ("орг-1",), True),
                    (login.записать_эталон("орг-1", str(conf)), login.ожидаемые_орг(str(conf)),
                     'B="2"' in conf.read_text(encoding="utf-8")))
        cases.check("БОЛЬНОЙ СЛУЧАЙ: стоящий эталон не перезаписан чужой организацией", (False, ("орг-1",)),
                    (login.записать_эталон("чужая", str(conf)), login.ожидаемые_орг(str(conf))))
        del os.environ["PANEL_NO_SUDO"]


def home_cases(cases: Cases) -> None:
    """Чужого владельца без root не создать: «чужой» здесь — любой uid, кроме заданного."""
    with tempfile.TemporaryDirectory() as folder:
        home, entry = Path(folder) / ".claude", os.path.join(folder, ".claude.json")
        (home / "projects").mkdir(parents=True)
        (home / ".credentials.json").write_text("{}", encoding="utf-8")
        roots = [str(home), entry]
        cases.check("свои файлы — чужих нет", [], login.чужие_файлы(roots))
        cases.check("БОЛЬНОЙ СЛУЧАЙ: чужой владелец найден у каталога и всего внутри", 3,
                    len(login.чужие_файлы(roots, uid=os.getuid() + 1)))
    cases.check("вернуть не вышло — отказ с причиной, а не молчание", 2,
                login.вердикт_дома(roots[:1], (False, "sudo: a password is required"))[0])
    cases.check("возвращено — смена дышит", 0, login.вердикт_дома(roots[:1], (True, ""))[0])
    cases.check("отказ команды возврата назван", False, login.вернуть_дом(["false"])[0])
    cases.check("команда совпадает со строкой sudoers буква в букву",
                ["sudo", "-n", "/usr/bin/chown", "-hR", "agent:agent", "/h/.claude"],
                login.команда_возврата(["/h/.claude"], "agent"))


def installer_cases(cases: Cases) -> None:
    """Образец установщика и читатель — две реализации одного правила: что принимает образец,
    то и читается набором. Иначе установка встаёт на верном конфиге с двумя аккаунтами."""
    # Где лежит пакет, знает katalog_paketa: окружение поезда ведёт его на срез.
    installer = katalog_paketa() / "USTANOVIT.sh"
    if not installer.is_file():
        cases.check(f"установщик не найден ({installer}) — согласие образца и читателя НЕ проверено", True, False)
        return
    found = re.search(r"grep -qE '\^LOGIN_EXPECTED_ORG=([^']+)'",
                      installer.read_text(encoding="utf-8", errors="replace"))
    cases.check("образец ключа аккаунтов найден в установщике", True, bool(found))
    if not found:
        return
    rule = re.compile("^LOGIN_EXPECTED_ORG=" + found.group(1).replace('\\"', '"'))
    for value, want, name in (
            (FIRST, True, "один аккаунт"),
            (f"{FIRST} {SECOND}", True, "БОЛЬНОЙ: два аккаунта через пробел — так пишет сам шаг установки"),
            (f"{FIRST},{SECOND}", True, "два через запятую"),
            ("", False, "пустой ключ не принят")):
        cases.check(f"образец и читатель согласны: {name}", (want, want),
                    (bool(rule.match(f'LOGIN_EXPECTED_ORG="{value}"')), bool(login.орг_из_значения(value))))


def address_cases(cases: Cases) -> None:
    """Переменная адреса — дверь проб: в бою ключ на чужой хост не уходит. Без сети."""
    real = login.ОРГ_АДРЕС
    for given, want, name in (
            ("https://proba.example/v1", "https://proba.example/v1", "https:// принят"),
            ("http://127.0.0.1:9/x", "http://127.0.0.1:9/x", "http://127.0.0.1 принят"),
            ("http://localhost:9/x", "http://localhost:9/x", "http://localhost принят"),
            ("http://evil.example/x", real, "http:// на чужой хост -> боевой адрес"),
            ("http://127.0.0.1.evil.example/x", real, "http://127.0.0.1.evil... -> боевой адрес"),
            ("http://localhost@evil.example/x", real, "http://localhost@evil... -> боевой адрес"),
            ("file:///etc/passwd", real, "чужая схема -> боевой адрес"),
            ("", real, "пусто -> боевой адрес"),
            (None, real, "не задано -> боевой адрес")):
        cases.check(f"адрес: {name}", want, login.адрес_организации(given))


def limit_cases(cases: Cases) -> None:
    """Статус лимита — только из заголовка, а не из кода ответа."""
    head, org = login.ЛИМИТ_ШАПКА, {"anthropic-organization-id": "О"}
    for code, headers, want, name in (
            (429, {**org, head + "status": "rejected", head + "representative-claim": "seven_day",
                   head + "reset": "1790000000", "retry-after": "60"},
             ("rejected", "seven_day", 1790000000, 60, None, None),
             "429 и rejected: статус, окно, сброс и повтор из заголовков"),
            (200, {**org, head + "status": "allowed_warning", head + "5h-utilization": "0.99",
                   head + "7d-utilization": "0.3"},
             ("allowed_warning", "", None, None, 0.99, 0.3), "200 и allowed_warning: статус не «allowed» по коду"),
            (200, org, ("", "", None, None, None, None),
             "ответ без заголовков лимита: статус пуст, организация названа")):
        got = login.разобрать_доступ(code, headers)
        cases.check(f"доступ: {name}", (code, "О", *want), (got["код"], got["орг"], *(
            got[field] for field in ("статус", "окно", "сброс", "повтор", "ут5", "ут7"))))


def main() -> int:
    cases = Cases()
    for section in (term_cases, carrier_cases, account_cases, pane_cases, shift_cases, environment_cases, access_cases,
                    freshness_cases, pulse_cases, expected_cases, installer_cases, home_cases, address_cases):
        section(cases)
    # Код 79 судит своя проба; здесь она зовётся, чтобы сторож не правился мимо неё.
    exit79 = subprocess.run([sys.executable, str(HERE / "test_login_expiry_exit79.py")],
                            capture_output=True, text=True, timeout=60)
    cases.check("ветка кода 79 (test_login_expiry_exit79.py)", 0, exit79.returncode)
    limit_cases(cases)
    print(f"САМОТЕСТ {'ПРОЙДЕН' if cases.ok else 'ПРОВАЛЕН'}: {cases.paths} путей, среди них больной случай 10.10 — "
          "вызов отвечает, а подписка чужая")
    return 0 if cases.ok else 1


if __name__ == "__main__":
    sys.exit(main())
