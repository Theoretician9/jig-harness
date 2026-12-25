#!/usr/bin/env python3
"""Проба: гейт секретов в логах судит ЗНАЧЕНИЕ, а не форму, и видит транскрипты.

СЛУЧАИ (находки копий, план правок С11):
  * sample-34 10.12: три файла GnuPG режима 000 в каталоге секретов — гейт назвал их
    слепотой и краснел без утечки. Файл, который не читает НИКТО, секрет не
    отдаёт и в лог не ляжет; слепота — это секрет, который кто-то читает, а
    процесс гейта — нет;
  * sample-27 10.12: id организации из учётки подписки (uuid под ключом
    «…organization…») гейт брал секретом — ложная тревога каждый день;
  * sample-11 21.11: печать окружения боевого контейнера положила
    значения секретов продукта в транскрипты помощников, в 4 сессиях; гейт
    судил только каталог логов.

  * ревью 23.12: заглушка образца .env, пароль «postgres», путь и адрес под
    секретным именем красили ворота; заметка прохода была одна на все деревья;
    большой вывод команд (tool-results/*.txt) не судился;
  * правки 22.12: секрет с кавычкой или обратной чертой лежит в JSON
    экранированным; полный проход по гигабайтам — не дело ворот: они судят
    новое с прошлой заметки, а не успели — код 77 «не досмотрено», не «чисто».

  * сверка С11 24.12: «--чинить» переписывал журнал целиком — дозапись во время
    правки теряла строки, сбой на половине оставлял половину файла.

Стражи: настоящий токен в логе и в транскрипте — находка; файл, который
читает кто-то, но не процесс гейта, — по-прежнему слепота; отчёт не печатает
значение. Значения порождаются при каждом прогоне и не печатаются. Механизм
берётся РЯДОМ с пробой: из копии дерева судится копия.

Запуск: python3 scripts/test_secret_in_logs_c11.py; 0 — зелёная, 1 — красная.
"""
from __future__ import annotations

import base64
import contextlib
import gzip
import importlib.util
import io
import json
import os
import pathlib
import re
import resource
import secrets
import string
import subprocess
import sys
import tempfile
import time
import uuid

ГЕЙТ = pathlib.Path(__file__).resolve().parent / "check-secret-in-logs.py"
ДЕМОН = ГЕЙТ.parent.parent / "harness" / "demons" / "server-hygiene.sh"


def загрузить():
    spec = importlib.util.spec_from_file_location("secret_in_logs_gate_c11", ГЕЙТ)
    модуль = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(модуль)
    return модуль


def значение(формы) -> str:
    """Значение, которое форма признаёт секретом: иначе случай судил бы жребий."""
    while True:
        кандидат = secrets.token_urlsafe(32)
        if формы.это_секрет(кандидат):
            return кандидат


def стенд(tmp: str, формы) -> dict:
    """Паспорт, конфиг, каталог секретов, учётка подписки, .env продукта,
    каталог логов и каталог транскриптов — всё во временном каталоге."""
    корень = pathlib.Path(tmp)
    с = {"токен": значение(формы), "доступ": значение(формы),
         "env": значение(формы), "орг": str(uuid.uuid4()),
         "аккаунт": str(uuid.uuid4())}
    каталог = корень / "secrets"
    (каталог / "zamena" / "gnupg").mkdir(parents=True)
    (каталог / "tg_bot_token").write_text(с["токен"] + "\n", encoding="utf-8")
    учётка = корень / "home" / ".credentials.json"
    учётка.parent.mkdir()
    учётка.write_text(json.dumps({"claudeAiOauth": {
        "accessToken": с["доступ"], "organizationUuid": с["орг"],
        "account_uuid": с["аккаунт"], "org_id": с["орг"]}}), encoding="utf-8")
    репо = корень / "repo"
    репо.mkdir()
    (репо / ".env").write_text(f"VF_API_TOKEN={с['env']}\nAPP_NAME=app\n",
                               encoding="utf-8")
    логи = корень / "logs"
    логи.mkdir()
    (логи / "работа.log").write_text("чисто\n", encoding="utf-8")
    транскрипты = корень / "projects" / "-var-www-Product"
    (транскрипты / "sess-1" / "subagents").mkdir(parents=True)
    (транскрипты / "sess-1.jsonl").write_text('{"type": "user"}\n', encoding="utf-8")
    с["паспорт"] = корень / "install.conf"
    с["паспорт"].write_text(f'SECRETS_DIR="{каталог}"\n', encoding="utf-8")
    с["конфиг"] = корень / "harness.conf"
    с["конфиг"].write_text(f'SECRET_SCAN_PATHS="{учётка}"\n', encoding="utf-8")
    с.update(каталог=каталог, репо=репо, логи=логи, транскрипты=транскрипты)
    return с


def прогон(гейт, с, транскрипты: bool = False, **ключи) -> tuple[int, str]:
    """rc и вывод гейта. Каталог транскриптов передаётся только случаям о
    транскриптах: гейт без этого суда краснеет на них, а не на всей пробе."""
    поток = io.StringIO()
    доп = {"транскрипты": [с["транскрипты"]], **ключи} if транскрипты else {}
    try:
        with contextlib.redirect_stdout(поток):
            код = гейт.проверить(False, с["репо"], с["логи"], с["паспорт"], с["конфиг"], **доп)
    except TypeError as ошибка:
        return -1, f"гейт не принимает довод: {ошибка}"
    return код, поток.getvalue()


def пароль(длина: int, знаки: str = "") -> str:
    """Пароль генератора: регистры и цифра вперемешку в начале — жребий не сложит слово."""
    алфавит = string.ascii_letters + string.digits + знаки
    return "x7Qk" + "".join(secrets.choice(алфавит) for _ in range(длина - 4 - len(знаки))) + знаки


def секреты_в_образце() -> list[tuple[str, str, str]]:
    """(случай, имя ключа, значение) — забытое в .env.example терялось молча."""
    return [("ключ на 50 знаков со спецзнаками", "DJANGO_SECRET_KEY", пароль(50, "!@$%^&*(")),
            ("пароль на 21 знак", "DB_PASSWORD", пароль(21, "!%")),
            ("пароль на 12 знаков", "ADMIN_PASSWORD", пароль(12)),
            ("DSN с паролем", "DB_KEY", f"postgres://app:{пароль(14)}@db:5432/app")]


ЗАГЛУШКИ_ОБРАЗЦА = ("supersecret", "changeme", "your-token-here", "<your-api-token>",
                    "xxxxxxxxxxxxxxxxxxxxxxxx", "postgres://user:password@localhost:5432/db?sslmode=disable",
                    "postgres://user:<password>@db/app")


# Третье ревью 23.12: строки образца, напечатанные агентом, красили ворота копий.
СТРОКИ_ЗАГЛУШЕК = ("SECRET_KEY=changeme # change in production", "SECRET_KEY=your secret key here",
                   "SECRET_KEY=change_me_please!", "API_KEY=${API_KEY}", "API_KEY=${API_KEY:-changeme}",
                   "TOKEN_TTL_SECONDS=86400000", "DB_KEY=postgres://app:${DB_PASSWORD}@db:5432/app")


def случаи_значения() -> list[tuple[str, int, str, str]]:
    """(случай, ждём, строка файла окружения, что лежит в логе) — где кончается значение."""
    п, хвост = пароль(15), пароль(9)
    return [
        ("БОЛЬНОЙ СЛУЧАЙ: пароль с комментарием в строке", 1, f"DB_PASSWORD={п} # prod", п),
        ("пароль в кавычках с комментарием", 1, f'DB_PASSWORD="{п}" # it is "prod"', п),
        ("пароль через двоеточие с комментарием", 1, f"DB_PASSWORD: {п} # prod", п),
        ("страж: решётка без пробела — часть пароля", 1, f"DB_PASSWORD={п}#{хвост}", f"{п}#{хвост}"),
        ("страж: начало пароля до решётки — не пароль", 0, f"DB_PASSWORD={п}#{хвост}", п),
        ("страж: решётка в кавычках — часть пароля", 1, f"DB_PASSWORD='{п} #{хвост}'", f"{п} #{хвост}"),
        ("страж: начало пароля в кавычках до решётки — не пароль", 0,
         f'DB_PASSWORD="{п} #{хвост}" # prod', п),
        ("пустое значение с комментарием — не секрет", 0, "DB_PASSWORD= # задать на сервере",
         "задать на сервере"),
        ("страж: ключ среди слов фразы-заглушки", 1, f"API_KEY=your key {п}", f"your key {п}"),
        ("страж: фраза без слова-заглушки", 1, "API_KEY=correct horse battery staple",
         "correct horse battery staple"),
        ("страж: ключ в умолчании ${…}", 1, f"API_KEY=${{API_KEY:-{п}}}", f"${{API_KEY:-{п}}}"),
    ]


def случаи_отсева(ключ: str) -> list[tuple[str, int, dict[str, str], str]]:
    """(случай, ждём, файлы корня продукта, искомое значение) — отсев не-секретов.

    У каждого класса отсева рядом стоит похожее значение, которое отсеять
    нельзя: без него проба хвалила бы и отсев всего подряд.
    """
    строчные = "".join(secrets.choice(string.ascii_lowercase) for _ in range(20))
    слово = строчные[:8]
    # «/» и внутри: так base64 похож на путь из нескольких частей.
    похож_на_путь = "/" + base64.b64encode(secrets.token_bytes(12)).decode() \
        + "/" + base64.b64encode(secrets.token_bytes(12)).decode()
    заглушка = "change-me-32-chars"
    слабый = "kitten-forest-river-7"
    env = lambda имя, з: {".env": f"{имя}={з}\n"}  # noqa: E731
    return [
        *((f"заглушка из .env.{вид} — не находка", 0,
           {f".env.{вид}": f"API_TOKEN={заглушка}\n"}, заглушка)
          for вид in ("example", "sample", "template", "dist", "local.example")),
        ("заглушка-слово в .env.example — не находка", 0,
         {".env.example": "API_TOKEN=supersecret\n"}, "supersecret"),
        ("страж: настоящий ключ, забытый в .env.example, — находка", 1,
         {".env.example": f"API_TOKEN={ключ}\n"}, ключ),
        ("страж: .env.example, который compose отдаёт службе, — источник", 1,
         {".env.example": f"API_TOKEN={слабый}\n",
          "compose.yml": "services:\n  app:\n    env_file: .env.example\n"}, слабый),
        ("страж: значение образца, оставленное и в .env, — находка", 1,
         {".env.example": f"API_TOKEN={слабый}\n", ".env": f"API_TOKEN={слабый}\n"}, слабый),
        ("страж: .env.production — не образец", 1,
         {".env.production": f"API_TOKEN={слабый}\n"}, слабый),
        ("пароль postgres и образ postgres:16 — не находка", 0,
         env("POSTGRES_PASSWORD", "postgres"), "image: postgres:16"),
        ("заглушка CHANGE_ME в .env — не находка", 0, env("API_TOKEN", "CHANGE_ME"), "CHANGE_ME"),
        ("страж: пароль из восьми случайных строчных — находка", 1,
         env("DB_PASSWORD", слово), слово),
        ("страж: словарное слово со случайным хвостом — находка", 1,
         env("DB_PASSWORD", "postgres" + слово), "postgres" + слово),
        ("путь под именем *_KEY_FILE — не находка", 0,
         env("JWT_KEY_FILE", "/app/secrets/jwt-key.pem"), "/app/secrets/jwt-key.pem"),
        ("относительный путь — не находка", 0,
         env("JWT_KEY_FILE", "./certs/server.key"), "./certs/server.key"),
        ("страж: base64, похожий на путь, — находка", 1,
         env("SIGNING_KEY", похож_на_путь), похож_на_путь),
        ("страж: путь с ключом внутри — находка", 1,
         env("HOOK_TOKEN", f"/hooks/{ключ}"), f"/hooks/{ключ}"),
        ("страж: путь со случайными строчными внутри — находка", 1,
         env("HOOK_TOKEN", f"/hooks/{строчные}"), f"/hooks/{строчные}"),
        *((f"адрес {адрес} — не находка", 0, env("TOKEN_URL", адрес), адрес)
          for адрес in ("https://auth.example.com/oauth/token", "http://10.0.0.5:8080",
                        "redis://cache:6379/0")),
        *((f"страж: адрес с секретом — {где} — находка", 1, env("TOKEN_URL", адрес), адрес)
          for где, адрес in (
              ("пароль", f"postgres://app:{слово}@db:5432/app"),
              ("запрос", f"https://api.example.com/hook?token={слово}"),
              ("часть пути", f"https://hooks.example.com/services/{ключ}"),
              ("имя узла", f"https://{строчные}.example.com/"))),
    ]


def шаг_демона(гейт_стенда: str, предел_с: int) -> tuple[str, float]:
    """Вывод и секунды judge_transcripts, взятой РАЗБОРОМ демона, с подставным гейтом."""
    текст = ДЕМОН.read_text(encoding="utf-8")
    функция = re.search(r"^judge_transcripts\(\) \{\n.*?^\}\n", текст, re.M | re.S)
    if not функция:
        return "функции judge_transcripts в демоне нет", 0.0
    with tempfile.TemporaryDirectory() as tmp:
        (pathlib.Path(tmp) / "scripts").mkdir()
        (pathlib.Path(tmp) / "scripts" / "check-secret-in-logs.py").write_text(
            гейт_стенда, encoding="utf-8")
        начало = time.monotonic()
        итог = subprocess.run(
            ["bash", "-c", "set -euo pipefail\nsay() { echo \"$*\"; }\n"
             "alert_task() { echo \"ЗАДАЧА $*\"; }\n"
             f"PROJECT_DIR={tmp}\nTRANSCRIPTS_LIMIT_S={предел_с}\n"
             f"{функция[0]}\njudge_transcripts\necho ДОШЛА"],
            capture_output=True, text=True, timeout=60)
        return итог.stdout + итог.stderr, time.monotonic() - начало


# Имя, обрезанное побайтно посреди русской буквы: в UTF-8 не читается.
НЕ_UTF8 = b"rotate-refused.\xd0-\xd1.told"


def отдельный_запуск(с: dict, *доводы: str, потолок_файла: int = 0) -> tuple[int, str]:
    """rc и вывод гейта процессом: вывод там строгий UTF-8, а не строка в памяти.

    потолок_файла — байт, дальше которых запись отказывает: сбой на середине журнала."""
    def предел() -> None:
        if потолок_файла:
            resource.setrlimit(resource.RLIMIT_FSIZE, (потолок_файла, потолок_файла))

    среда = {**os.environ, "HOME": str(с["каталог"].parent / "home"), "PYTHONUTF8": "1",
             "PYTHONIOENCODING": "utf-8:strict",
             "LOG_DIR": str(с["логи"]), "HARNESS_LOG_DIR": str(с["логи"]),
             "HARNESS_INSTALL_CONF": str(с["паспорт"]), "HARNESS_CONF": str(с["конфиг"])}
    итог = subprocess.run([sys.executable, str(ГЕЙТ), *доводы], env=среда, capture_output=True,
                          timeout=120, preexec_fn=предел)
    return итог.returncode, (итог.stdout + итог.stderr).decode(errors="replace")


def случаи_имени_не_utf8(гейт, новый, проба) -> None:
    """Имя файла — байты: гейт падал на нём, и все журналы оставались непроверенными."""
    def судить(суд, *доводы, **ключи) -> tuple[int, str]:
        try:
            return суд(*доводы, **ключи)
        except UnicodeError as ошибка:
            return -1, type(ошибка).__name__

    def файл(каталог: pathlib.Path, хвост: bytes = b"") -> pathlib.Path:
        return pathlib.Path(os.fsdecode(os.path.join(os.fsencode(каталог), НЕ_UTF8 + хвост)))

    with tempfile.TemporaryDirectory() as tmp:
        с = новый(tmp)
        файл(с["логи"]).write_text("чисто\n", encoding="utf-8")
        проба("БОЛЬНОЙ СЛУЧАЙ: чистый журнал с именем не в UTF-8 — зелёный", 0,
              *судить(прогон, гейт, с))
        (с["логи"] / "сосед.log").write_text(f"+ TOKEN={с['токен']}\n", encoding="utf-8")
        код, вывод = судить(прогон, гейт, с)
        проба("токен в соседнем журнале — находка", 1, код, вывод)
        проба("сосед назван", 0, 0 if "сосед.log" in вывод else 1, вывод)
    with tempfile.TemporaryDirectory() as tmp:
        с = новый(tmp)
        файл(с["логи"]).write_text(f"+ TOKEN={с['токен']}\n", encoding="utf-8")
        код, вывод = судить(отдельный_запуск, с)
        проба("токен внутри журнала с таким именем — находка", 1, код, вывод)
        проба("такой журнал назван в отчёте", 0, 0 if "rotate-refused." in вывод else 1, вывод)
    with tempfile.TemporaryDirectory() as tmp:
        с = новый(tmp)
        файл(с["логи"], с["токен"].encode()).write_text("чисто\n", encoding="utf-8")
        код, вывод = судить(прогон, гейт, с)
        проба("токен в самом таком имени — находка", 1, код, вывод)
        проба("токен из имени не напечатан", 0, 0 if с["токен"] not in вывод else 1)
    if os.geteuid() != 0:                # под root права не держат
        with tempfile.TemporaryDirectory() as tmp:
            с = новый(tmp)
            закрытый = файл(с["каталог"])
            закрытый.write_text("x\n", encoding="utf-8")
            os.chmod(закрытый, 0o040)
            код, вывод = судить(отдельный_запуск, с)
            проба("закрытый источник с таким именем — отказ гейта, а не падение", 0,
                  0 if код == 1 and "Traceback" not in вывод and "не прочитаны" in вывод else 1, вывод)
    with tempfile.TemporaryDirectory() as tmp:
        с = новый(tmp)
        файл(с["транскрипты"], b".jsonl").write_text(с["env"] + "\n", encoding="utf-8")
        for проход in ("первый", "по заметке"):
            код, вывод = судить(прогон, гейт, с, транскрипты=True)
            проба(f"секрет в транскрипте с таким именем, проход {проход}, — находка", 1, код, вывод)


# Дописывающий процесс: открыл журнал один раз и пишет, пока не велят перестать.
ПИСАТЕЛЬ = """import os, sys, time
журнал = os.open(sys.argv[1], os.O_WRONLY | os.O_APPEND)
n = 0
while not os.path.exists(sys.argv[2]):
    n += 1
    os.write(журнал, f"дозапись {n}\\n".encode())
    if n == 1:
        print("пишу", flush=True)
    time.sleep(0.001)
print(n)
"""


def случаи_затирания(гейт, новый, проба) -> None:
    """«--чинить» по живому журналу: чужие строки целы при дозаписи, обрезке и сбое."""
    def чинить(с) -> tuple[int, str]:
        поток = io.StringIO()
        with contextlib.redirect_stdout(поток):
            код = гейт.проверить(True, с["репо"], с["логи"], с["паспорт"], с["конфиг"], транскрипты=[])
        return код, поток.getvalue()

    def да(верно: bool) -> int:
        return 0 if верно else 1

    def строки(токен: str, сколько: int) -> bytes:
        return "".join(f"строка {н} TOKEN={токен} конец\n" if н % 50 == 0 else f"строка {н} обычная\n"
                       for н in range(сколько)).encode()

    def обычные(данные: bytes) -> list[bytes]:
        return [х for х in данные.splitlines() if х.endswith("обычная".encode())]

    # Дозапись между чтением и записью: у пишущего дескриптор открыт до правки и живёт после.
    with tempfile.TemporaryDirectory() as tmp:
        с = новый(tmp)
        журнал = с["логи"] / "живой.log"
        было = строки(с["токен"], 200)
        журнал.write_bytes(было)
        файл_до = журнал.stat()
        писатель = os.open(журнал, os.O_WRONLY | os.O_APPEND)
        прежнее = гейт._прочитать

        def прочитать(файл):
            данные = прежнее(файл)
            if файл == журнал:
                os.write(писатель, "дозапись после чтения\n".encode())
            return данные

        гейт._прочитать = прочитать
        try:
            код, вывод = чинить(с)
        finally:
            гейт._прочитать = прежнее
        os.write(писатель, "дозапись после правки\n".encode())
        os.close(писатель)
        стало, файл_после = журнал.read_bytes(), журнал.stat()
        проба("затирание при дозаписи — код 0", 0, код, вывод)
        проба("БОЛЬНОЙ СЛУЧАЙ: строка, дописанная после чтения, цела", 0,
              да(стало.count("дозапись после чтения\n".encode()) == 2))
        проба("открытый до правки дескриптор пишет в тот же журнал", 0,
              да(стало.endswith("дозапись после правки\n".encode())))
        проба("файл тот же: inode и права прежние", 0,
              да((файл_до.st_ino, файл_до.st_mode) == (файл_после.st_ino, файл_после.st_mode)))
        проба("токена в журнале нет, маска на месте", 0,
              да(с["токен"].encode() not in стало and "TOKEN=<СКРЫТО>".encode() in стало))
        проба("прочие строки байт в байт", 0, да(обычные(стало) == обычные(было)))

    # То же настоящим соседним процессом: он пишет всю правку, счёт строк сверяется.
    with tempfile.TemporaryDirectory() as tmp:
        с = новый(tmp)
        журнал, хватит = с["логи"] / "живой.log", pathlib.Path(tmp) / "hvatit"
        журнал.write_bytes(строки(с["токен"], 60000))
        with subprocess.Popen([sys.executable, "-c", ПИСАТЕЛЬ, str(журнал), str(хватит)],
                              stdout=subprocess.PIPE, text=True) as сосед:
            сосед.stdout.readline()
            код, вывод = чинить(с)
            хватит.touch()
            написал = int(сосед.stdout.read())
        дошли = [х for х in журнал.read_text(encoding="utf-8", errors="replace").splitlines() if "дозапись" in х]
        проба("сосед писал во время правки", 0, да(написал > 5), f"строк {написал}")
        проба("БОЛЬНОЙ СЛУЧАЙ: строки соседнего процесса целы и по порядку", 0,
              да(дошли == [f"дозапись {н + 1}" for н in range(написал)]),
              f"написано {написал}, в журнале {len(дошли)}")
        проба("правка при живом соседе — код 0", 0, код, вывод)

    # Ротация обрезала журнал (copytruncate) между чтением и записью на прежнее место.
    with tempfile.TemporaryDirectory() as tmp:
        с = новый(tmp)
        журнал = с["логи"] / "живой.log"
        журнал.write_bytes(строки(с["токен"], 200))
        новое = "после обрезки\n".encode()
        прежняя, обрезок = getattr(гейт, "_маска", None), 0

        def обрезать(длина: int) -> bytes:          # зовётся после чтения, до записи
            nonlocal обрезок
            обрезок += 1
            журнал.write_bytes(новое)
            return прежняя(длина)

        гейт._маска = обрезать
        try:
            чинить(с)
        finally:
            гейт._маска = прежняя
        проба("обрезанный ротацией журнал не дополнен и не испорчен", 0,
              да(обрезок > 0 and журнал.read_bytes() == новое), f"обрезок {обрезок}")

    # Сбой записи на середине: журнал и сжатая ротация.
    with tempfile.TemporaryDirectory() as tmp:
        с = новый(tmp)
        журнал = с["логи"] / "живой.log"
        было = строки(с["токен"], 4000)
        журнал.write_bytes(было)
        код, вывод = отдельный_запуск(с, "--чинить", потолок_файла=len(было) // 2)
        стало = журнал.read_bytes()
        проба("сбой записи на середине — код 1", 1, код, вывод)
        проба("журнал со сбоем назван", 0, да("НЕ переписано" in вывод and "живой.log" in вывод), вывод)
        проба("БОЛЬНОЙ СЛУЧАЙ: после сбоя размер прежний, прочие строки целы", 0,
              да(len(стало) == len(было) and обычные(стало) == обычные(было)),
              f"байт {len(было)} → {len(стало)}")
        отдельный_запуск(с, "--чинить")
        проба("повтор без сбоя дочищает", 0, да(с["токен"].encode() not in журнал.read_bytes()))
    with tempfile.TemporaryDirectory() as tmp:
        с = новый(tmp)
        архив = с["логи"] / "старый.log.gz"
        шум = base64.b64encode(secrets.token_bytes(60000))
        архив.write_bytes(gzip.compress(f"TOKEN={с['токен']}\n".encode() + шум))
        os.chmod(архив, 0o640)
        было = архив.read_bytes()
        код, вывод = отдельный_запуск(с, "--чинить", потолок_файла=len(было) // 2)
        проба("сбой при сжатой ротации — код 1", 1, код, вывод)
        проба("БОЛЬНОЙ СЛУЧАЙ: сжатая ротация после сбоя прежняя", 0, да(архив.read_bytes() == было))
        рядом = sorted(ф.name for ф in с["логи"].iterdir() if not ф.name.startswith("secret-in-transcripts-"))
        проба("после сбоя лишних файлов рядом нет", 0, да(рядом == ["работа.log", "старый.log.gz"]))
        архив.write_bytes(было)
        код, вывод = чинить(с)
        внутри = gzip.decompress(архив.read_bytes())
        проба("сжатая ротация затёрта, прочее цело, права прежние", 0,
              да(с["токен"].encode() not in внутри and внутри.endswith(шум)
                 and архив.stat().st_mode & 0o777 == 0o640), вывод)

    # Значение короче самой маски: место одно и то же, хвоста и сдвига нет.
    with tempfile.TemporaryDirectory() as tmp:
        с = новый(tmp)
        короткий = "k!" + secrets.token_hex(3)
        (с["репо"] / ".env").write_text(f"DB_PASSWORD={короткий}\n", encoding="utf-8")
        журнал = с["логи"] / "живой.log"
        журнал.write_text(f"вход {короткий} принят\n", encoding="utf-8")
        размер = журнал.stat().st_size
        код, вывод = чинить(с)
        текст = журнал.read_text(encoding="utf-8")
        проба("пароль короче маски затёрт на своём месте", 0,
              да(код == 0 and короткий not in текст and журнал.stat().st_size == размер
                 and текст.startswith("вход ") and текст.endswith(" принят\n")), вывод)


def main() -> int:
    гейт = загрузить()
    формы = гейт.формы
    упало = 0
    путей = 0
    значения: list[str] = []

    def проба(имя: str, ждём: int, получили: int, вывод: str = "") -> None:
        nonlocal упало, путей
        путей += 1
        if ждём == получили:
            print(f"  ок    {имя}")
            return
        упало += 1
        for секрет in значения:          # вывод гейта в пробе тоже не печатает значений
            вывод = вывод.replace(секрет, "<СКРЫТО>")
        первая = next((с for с in вывод.splitlines() if с.strip()), "")
        print(f"  ПЛОХО {имя}: ждали rc={ждём}, получили rc={получили}"
              + (f" — {первая}" if первая else ""))

    def новый(tmp):
        с = стенд(tmp, формы)
        значения.extend([с["токен"], с["доступ"], с["env"], с["орг"], с["аккаунт"]])
        return с

    проба("стенд: uuid организации проходит форму секрета", 0,
          0 if формы.это_секрет(str(uuid.uuid4())) else 1)

    with tempfile.TemporaryDirectory() as tmp:
        с = новый(tmp)
        проба("чистый стенд — зелёный", 0, *прогон(гейт, с))
        проба("чистый стенд с транскриптами — зелёный", 0, *прогон(гейт, с, транскрипты=True))

    # sample-34 10.12: файлы GnuPG режима 000 — не секрет-источник и не слепота.
    with tempfile.TemporaryDirectory() as tmp:
        с = новый(tmp)
        закрытые = [с["каталог"] / "zamena" / "gnupg" / имя
                    for имя in ("pubring.kbx", "random_seed", "trustdb.gpg")]
        for файл in закрытые:
            файл.write_bytes(b"\x00gpg\x01")
            os.chmod(файл, 0o000)
        try:
            проба("БОЛЬНОЙ СЛУЧАЙ sample-34: файлы режима 000 в каталоге секретов — не слепота",
                  0, *прогон(гейт, с))
            (с["логи"] / "работа.log").write_text(f"+ TOKEN={с['токен']}\n", encoding="utf-8")
            проба("страж: рядом с файлами 000 токен в логе — находка", 1, *прогон(гейт, с))
        finally:
            for файл in закрытые:
                os.chmod(файл, 0o600)

    # Страж слепоты: файл читает кто-то (группа), но не процесс гейта — как
    # секрет 0600 чужого владельца. Под root права не держат, случай пропущен.
    if os.geteuid() != 0:
        with tempfile.TemporaryDirectory() as tmp:
            с = новый(tmp)
            чужой = с["каталог"] / "chuzhoj-sekret"
            чужой.write_text(значение(формы) + "\n", encoding="utf-8")
            os.chmod(чужой, 0o040)
            try:
                код, вывод = прогон(гейт, с)
                проба("страж: секрет, нечитаемый процессу, — слепота", 1, код, вывод)
                проба("страж: слепой файл назван по имени", 0,
                      0 if "chuzhoj-sekret" in вывод else 1, вывод)
            finally:
                os.chmod(чужой, 0o600)

    # sample-27 10.12: id организации и аккаунта из учётки — не секрет.
    with tempfile.TemporaryDirectory() as tmp:
        с = новый(tmp)
        (с["логи"] / "работа.log").write_text(
            f'LOGIN_EXPECTED_ORG="{с["орг"]}"\nаккаунт {с["аккаунт"]}\n', encoding="utf-8")
        проба("БОЛЬНОЙ СЛУЧАЙ sample-27: id организации и аккаунта в логе — не находка",
              0, *прогон(гейт, с))
    with tempfile.TemporaryDirectory() as tmp:
        с = новый(tmp)
        (с["логи"] / "работа.log").write_text(f"+ TOKEN={с['доступ']}\n", encoding="utf-8")
        проба("страж: токен доступа той же учётки в логе — находка", 1, *прогон(гейт, с))

    # Учётка держит id вложенным полем, и в каталоге секретов лежат её копии.
    with tempfile.TemporaryDirectory() as tmp:
        с = новый(tmp)
        (с["каталог"] / "uchyotka.json").write_text(json.dumps({"oauthAccount": {
            "accountUuid": с["аккаунт"], "organizationUuid": с["орг"]}}), encoding="utf-8")
        (с["логи"] / "работа.log").write_text(f"{с['орг']} {с['аккаунт']}\n", encoding="utf-8")
        проба("id из копии учётки в каталоге секретов — не находка", 0, *прогон(гейт, с))
    for вид, содержимое in (("строкой", "{}"), ("полем JSON", '{{"apiKey": "{}"}}')):
        with tempfile.TemporaryDirectory() as tmp:
            с = новый(tmp)
            ключ_uuid = str(uuid.uuid4())
            значения.append(ключ_uuid)
            (с["каталог"] / "sklad").write_text(содержимое.format(ключ_uuid), encoding="utf-8")
            (с["логи"] / "работа.log").write_text(f"вход {ключ_uuid}\n", encoding="utf-8")
            проба(f"страж: ключ в форме uuid из каталога секретов, {вид}, — находка", 1,
                  *прогон(гейт, с))

    случаи_имени_не_utf8(гейт, новый, проба)

    # sample-11 21.11: секрет окружения продукта в транскрипте помощника.
    with tempfile.TemporaryDirectory() as tmp:
        с = новый(tmp)
        помощник = с["транскрипты"] / "sess-1" / "subagents" / "agent-a1.jsonl"
        помощник.write_text('{"type": "user"}\n' + json.dumps(
            {"type": "tool_result", "content": f"VF_API_TOKEN={с['env']}\nPATH=/usr/bin"})
            + "\n", encoding="utf-8")
        код, вывод = прогон(гейт, с, транскрипты=True)
        проба("БОЛЬНОЙ СЛУЧАЙ CF: секрет продукта в транскрипте помощника — находка",
              1, код, вывод)
        проба("находка называет имя ключа", 0, 0 if "VF_API_TOKEN" in вывод else 1, вывод)
        проба("находка называет файл и строку", 0,
              0 if f"{помощник}:2" in вывод else 1, вывод)
        проба("отчёт не печатает значение секрета", 0,
              0 if с["env"] not in вывод else 1)
    # Суд транскриптов помнит, докуда прошёл (гигабайты на каждом прогоне
    # ворот — 17 мин под нагрузкой): помнить можно, только не теряя находок.
    with tempfile.TemporaryDirectory() as tmp:
        с = новый(tmp)
        смена = с["транскрипты"] / "sess-1.jsonl"
        давно = 1_000_000_000
        смена.write_text(json.dumps({"content": f"VF_API_TOKEN={с['env']}"}) + "\n",
                         encoding="utf-8")
        os.utime(смена, (давно, давно))
        прогон(гейт, с, транскрипты=True)
        проба("страж памяти: старая находка, файл не менялся, — снова находка", 1,
              *прогон(гейт, с, транскрипты=True))
        смена.write_text('{"type": "user"}\n', encoding="utf-8")
        проба("память: затёртый транскрипт — чисто", 0, *прогон(гейт, с, транскрипты=True))
        помощник = с["транскрипты"] / "sess-1" / "subagents" / "agent-b2.jsonl"
        помощник.write_text(json.dumps({"content": с["env"]}) + "\n", encoding="utf-8")
        проба("страж памяти: новый транскрипт после чистого прохода — находка", 1,
              *прогон(гейт, с, транскрипты=True))
        помощник.unlink()
        прогон(гейт, с, транскрипты=True)
        новый_ключ = значение(формы)
        значения.append(новый_ключ)
        помощник.write_text(json.dumps({"content": новый_ключ}) + "\n", encoding="utf-8")
        os.utime(помощник, (давно, давно))
        with open(с["репо"] / ".env", "a", encoding="utf-8") as env:
            env.write(f"NEW_SECRET_KEY={новый_ключ}\n")
        проба("страж памяти: новый ключ в .env — старые транскрипты судятся заново", 1,
              *прогон(гейт, с, транскрипты=True))
    with tempfile.TemporaryDirectory() as tmp:
        с = новый(tmp)
        (с["транскрипты"] / "sess-1.jsonl").write_text(
            json.dumps({"content": f"curl -H 'Authorization: {с['env']}'"}) + "\n",
            encoding="utf-8")
        проба("страж: секрет продукта в транскрипте смены — находка", 1,
              *прогон(гейт, с, транскрипты=True))
    with tempfile.TemporaryDirectory() as tmp:
        с = новый(tmp)
        (с["транскрипты"] / "sess-1.jsonl").write_text(
            json.dumps({"content": "проверено: ${#VF_API_TOKEN}=43, APP_NAME=app"}) + "\n",
            encoding="utf-8")
        проба("имя ключа и открытое значение в транскрипте — не находка", 0,
              *прогон(гейт, с, транскрипты=True))

    # Кавычка и обратная черта: в JSON значение лежит экранированным, а вывод
    # команды, печатающей JSON, — экранированным дважды.
    for вид, обернуть in (
            ("один раз", lambda з: json.dumps({"content": f"KEY={з}"})),
            ("дважды", lambda з: json.dumps({"content": json.dumps({"k": з})})),
            ("без \\u-кодов", lambda з: json.dumps({"content": з}, ensure_ascii=False))):
        with tempfile.TemporaryDirectory() as tmp:
            с = новый(tmp)
            особый = 'k"' + secrets.token_hex(8) + "\\" + secrets.token_hex(4) + "ё"
            значения.append(особый)
            (с["репо"] / ".env").write_text(f"DB_PASSWORD={особый}\n", encoding="utf-8")
            (с["транскрипты"] / "sess-1.jsonl").write_text(обернуть(особый) + "\n",
                                                         encoding="utf-8")
            код, вывод = прогон(гейт, с, транскрипты=True)
            проба(f"БОЛЬНОЙ СЛУЧАЙ: секрет с кавычкой и чертой, экранирован {вид}, — находка",
                  1, код, вывод)
            проба(f"экранирован {вид}: отчёт называет ключ и не печатает значение", 0,
                  0 if "DB_PASSWORD" in вывод and особый not in вывод
                  and json.dumps(особый)[1:-1] not in вывод else 1)
    with tempfile.TemporaryDirectory() as tmp:
        с = новый(tmp)
        особый = 'k"' + secrets.token_hex(8) + "\\" + secrets.token_hex(4)
        значения.append(особый)
        (с["репо"] / ".env").write_text(f"DB_PASSWORD={особый}\n", encoding="utf-8")
        журнал = с["логи"] / "события.jsonl"
        журнал.write_text(json.dumps({"cmd": особый}) + "\n", encoding="utf-8")
        проба("секрет, экранированный в журнале JSONL, — находка", 1, *прогон(гейт, с))
        with contextlib.redirect_stdout(io.StringIO()):
            гейт.проверить(True, с["репо"], с["логи"], с["паспорт"], с["конфиг"],
                           транскрипты=[])
        try:
            # Маска длиной со значение: журнал правится на месте, соседние байты не сдвигаются.
            цел = json.loads(журнал.read_text(encoding="utf-8"))["cmd"].rstrip("*") == "<СКРЫТО>"
        except ValueError:
            цел = False
        проба("«--чинить» затирает экранированный вид, строка остаётся JSON", 0, 0 if цел else 1)

    случаи_затирания(гейт, новый, проба)

    # Предел времени: недосмотренное названо вслух кодом 77, досмотр — без предела.
    with tempfile.TemporaryDirectory() as tmp:
        с = новый(tmp)
        код, вывод = прогон(гейт, с, транскрипты=True, предел=0)
        проба("предел вышел до первого файла — «не досмотрено», а не «чисто»", 77, код, вывод)
        проба("отчёт говорит «не досмотрено»", 0, 0 if "не досмотрено" in вывод else 1, вывод)
        проба("полный проход без предела — чисто", 0,
              *прогон(гейт, с, транскрипты=True, предел=None))
        проба("после полного прохода судить нечего — чисто и при нулевом пределе", 0,
              *прогон(гейт, с, транскрипты=True, предел=0))
        заметка = next(с["логи"].glob("secret-in-transcripts*.json"), None)
        проба("заметка прохода закрыта от чужих и не несёт значений", 0,
              0 if заметка and заметка.stat().st_mode & 0o077 == 0
              and с["env"] not in заметка.read_text(encoding="utf-8") else 1)
        # Новое судится С МЕСТА, где остановился прошлый проход: живая смена
        # дописывает сотни мегабайт, и перечитывать их целиком ворота не вправе.
        смена = с["транскрипты"] / "sess-1.jsonl"
        прочитано: list[int] = []
        прежний = getattr(гейт, "_прочитать_с", None)
        if прежний:
            гейт._прочитать_с = lambda файл, место: (прочитано.append(место),
                                                      прежний(файл, место))[1]
        with open(смена, "a", encoding="utf-8") as fh:
            fh.write("x" * 5000 + "\n")
        прогон(гейт, с, транскрипты=True)
        with open(смена, "a", encoding="utf-8") as fh:
            fh.write(json.dumps({"content": с["env"]}) + "\n")
        код, вывод = прогон(гейт, с, транскрипты=True)
        if прежний:
            гейт._прочитать_с = прежний
        проба("дописанный секрет в досмотренном транскрипте — находка", 1, код, вывод)
        проба("номер строки дописанной находки — от начала файла", 0,
              0 if f"{смена}:3" in вывод else 1, вывод)
        # Находка перечитывает файл с нуля ради номеров строк — судится первое чтение.
        проба("дописанное читается с места прошлого прохода", 0,
              0 if any(место > 4000 for место in прочитано) else 1)
        проба("находка держится и при вышедшем пределе", 1,
              *прогон(гейт, с, транскрипты=True, предел=0))
    # Секрет, разрезанный концом прошлого прохода, не теряется.
    with tempfile.TemporaryDirectory() as tmp:
        с = новый(tmp)
        смена = с["транскрипты"] / "sess-1.jsonl"
        смена.write_text('{"content": "' + с["env"][:20], encoding="utf-8")
        прогон(гейт, с, транскрипты=True)
        with open(смена, "a", encoding="utf-8") as fh:
            fh.write(с["env"][20:] + '"}\n')
        проба("секрет на стыке двух проходов — находка", 1, *прогон(гейт, с, транскрипты=True))
    # Ключ сменил значение под тем же именем — старые транскрипты судятся заново.
    with tempfile.TemporaryDirectory() as tmp:
        с = новый(tmp)
        сменённый = значение(формы)
        значения.append(сменённый)
        старый = с["транскрипты"] / "sess-1.jsonl"
        старый.write_text(json.dumps({"content": сменённый}) + "\n", encoding="utf-8")
        os.utime(старый, (1_000_000_000, 1_000_000_000))
        проба("новое значение ещё не ключ — чисто", 0, *прогон(гейт, с, транскрипты=True))
        (с["репо"] / ".env").write_text(f"VF_API_TOKEN={сменённый}\nAPP_NAME=app\nA=1\n",
                                        encoding="utf-8")
        проба("ключ сменён под прежним именем — старый транскрипт судится заново", 1,
              *прогон(гейт, с, транскрипты=True))
    # Деревья помощников — копии того же репозитория: их обход стоил минуты.
    with tempfile.TemporaryDirectory() as tmp:
        с = новый(tmp)
        дерево = с["репо"] / ".claude" / "worktrees" / "agent-x"
        дерево.mkdir(parents=True)
        (дерево / ".env").write_text("A_TOKEN=" + значение(формы) + "\n", encoding="utf-8")
        проба("дерево помощника источником окружения не считается", 1,
              len(гейт.окружение_продукта(с["репо"])[1]))

    # Ревью 23.12, B2: не-секреты под секретным именем красили ворота копий.
    ключ = значение(формы)
    for имя, ждём, файлы, искомое in случаи_отсева(ключ):
        with tempfile.TemporaryDirectory() as tmp:
            с = новый(tmp)
            значения.append(искомое)
            (с["репо"] / ".env").unlink()
            for файл, текст in файлы.items():
                (с["репо"] / файл).write_text(текст, encoding="utf-8")
            (с["транскрипты"] / "sess-1.jsonl").write_text(
                json.dumps({"content": f"вывод: {искомое}"}) + "\n", encoding="utf-8")
            проба(имя, ждём, *прогон(гейт, с, транскрипты=True))
    with tempfile.TemporaryDirectory() as tmp:
        с = новый(tmp)
        (с["репо"] / ".env").write_text(
            f"API_TOKEN={ключ}\nPOSTGRES_PASSWORD=postgres\nKEY_FILE=/app/jwt.pem\n", encoding="utf-8")
        (с["репо"] / ".env.example").write_text("API_TOKEN=change-me\n", encoding="utf-8")
        код, вывод = прогон(гейт, с, транскрипты=True)
        проба("отсеянное названо счётом", 0,
              0 if "не искомы значений — 2" in вывод else 1, вывод)
        проба("заглушки образца сосчитаны в обоих судах", 2,
              вывод.count("заглушек из образцов .env — 1"), вывод)
        (с["логи"] / "работа.log").write_text("psql postgres@db\n", encoding="utf-8")
        проба("страж: отсев не ослабил суд логов", 1, *прогон(гейт, с))

    # Второе ревью 23.12: настоящий секрет в образце терялся молча, и в логах тоже.
    for имя, имя_ключа, секрет in секреты_в_образце():
        with tempfile.TemporaryDirectory() as tmp:
            с = новый(tmp)
            значения.append(секрет)
            (с["репо"] / ".env.example").write_text(f"{имя_ключа}={секрет}\n", encoding="utf-8")
            (с["логи"] / "работа.log").write_text(f"вывод: {секрет}\n", encoding="utf-8")
            проба(f"БОЛЬНОЙ СЛУЧАЙ: {имя} в .env.example — находка в логе", 1, *прогон(гейт, с))
            (с["логи"] / "работа.log").write_text("чисто\n", encoding="utf-8")
            (с["транскрипты"] / "sess-1.jsonl").write_text(
                json.dumps({"content": секрет}) + "\n", encoding="utf-8")
            код, вывод = прогон(гейт, с, транскрипты=True)
            проба(f"{имя} в .env.example — находка в транскрипте без значения в выводе", 1,
                  код if секрет not in вывод else -1, вывод)
    for заглушка in ЗАГЛУШКИ_ОБРАЗЦА:
        with tempfile.TemporaryDirectory() as tmp:
            с = новый(tmp)
            (с["репо"] / ".env.example").write_text(f"DB_KEY={заглушка}\n", encoding="utf-8")
            (с["логи"] / "работа.log").write_text(f"образец: {заглушка}\n", encoding="utf-8")
            (с["транскрипты"] / "sess-1.jsonl").write_text(
                json.dumps({"content": заглушка}) + "\n", encoding="utf-8")
            проба(f"заглушка образца {заглушка} — не находка", 0, *прогон(гейт, с, транскрипты=True))

    # Третье ревью 23.12: комментарий в строке становился частью значения.
    for имя, ждём, строка, в_логе in случаи_значения():
        for файл in (".env", ".env.example"):
            with tempfile.TemporaryDirectory() as tmp:
                с = новый(tmp)
                значения.append(в_логе)
                (с["репо"] / ".env").unlink()
                (с["репо"] / файл).write_text(строка + "\n", encoding="utf-8")
                (с["логи"] / "работа.log").write_text(f"вывод: {в_логе}\n", encoding="utf-8")
                проба(f"{имя}, {файл}", ждём, *прогон(гейт, с))
    for строка in СТРОКИ_ЗАГЛУШЕК:
        with tempfile.TemporaryDirectory() as tmp:
            с = новый(tmp)
            (с["репо"] / ".env.example").write_text(строка + "\n", encoding="utf-8")
            (с["логи"] / "работа.log").write_text(f"образец: {строка}\n", encoding="utf-8")
            (с["транскрипты"] / "sess-1.jsonl").write_text(
                json.dumps({"content": строка}) + "\n", encoding="utf-8")
            код, вывод = прогон(гейт, с, транскрипты=True)
            проба(f"БОЛЬНОЙ СЛУЧАЙ: строка образца {строка} — не находка", 0, код, вывод)
            проба(f"строка образца {строка}: сосчитана в обоих судах", 2,
                  вывод.count("заглушек из образцов .env — 1"), вывод)

    # Третье ревью 23.12: у испорченной строки слева от разделителя стоит пароль.
    for разделитель in (": ", "="):
        with tempfile.TemporaryDirectory() as tmp:
            с = новый(tmp)
            слева, справа = пароль(15), значение(формы)
            значения.extend([слева, справа])
            (с["репо"] / ".env").write_text(f"{слева}{разделитель}{справа}\n", encoding="utf-8")
            (с["транскрипты"] / "sess-1.jsonl").write_text(
                json.dumps({"content": справа}) + "\n", encoding="utf-8")
            код, вывод = прогон(гейт, с, транскрипты=True)
            заметки = "".join(ф.read_text(encoding="utf-8")
                              for ф in с["логи"].glob("secret-in-transcripts*.json"))
            проба(f"пароль слева от «{разделитель}»: находка", 1, код, вывод)
            проба(f"БОЛЬНОЙ СЛУЧАЙ: пароль слева от «{разделитель}» не напечатан именем", 0,
                  0 if заметки and слева not in вывод + заметки else 1, вывод)
    for имя_ключа in ("S3_SECRET_KEY", "OAUTH2_K8S_TOKEN", "apiKey", "dbPassword2"):
        with tempfile.TemporaryDirectory() as tmp:
            с = новый(tmp)
            (с["репо"] / ".env").write_text(f"{имя_ключа}: {с['env']}\n", encoding="utf-8")
            (с["транскрипты"] / "sess-1.jsonl").write_text(
                json.dumps({"content": с["env"]}) + "\n", encoding="utf-8")
            код, вывод = прогон(гейт, с, транскрипты=True)
            проба(f"страж: обычное имя {имя_ключа} названо в находке", 0,
                  0 if код == 1 and f": {имя_ключа}\n" in вывод else 1, вывод)

    # Второе ревью 23.12: именем становилось всё до «=», и пароль уходил в вывод и заметку.
    for имя, строка, в_записи, имя_в_отчёте in (
            ("строка .env через двоеточие", "DB_KEY: {dsn}?sslmode=verify-full",
             "{dsn}?sslmode=verify-full", "DB_KEY"),
            ("двоеточие без «=»", "DB_PASSWORD: {пароль}", "{пароль}", "DB_PASSWORD"),
            ("имя не разобрано", "ключ базы {пароль} KEY={другой}", "{другой}", "<имя не разобрано>")):
        with tempfile.TemporaryDirectory() as tmp:
            с = новый(tmp)
            з = {"пароль": пароль(18), "другой": пароль(20)}
            з["dsn"] = f"postgres://u:{з['пароль']}@h/db"
            значения.extend(з.values())
            (с["репо"] / ".env").write_text(строка.format(**з) + "\n", encoding="utf-8")
            запись = с["транскрипты"] / "sess-1.jsonl"
            запись.write_text(json.dumps({"content": в_записи.format(**з)}) + "\n", encoding="utf-8")
            код, вывод = прогон(гейт, с, транскрипты=True)
            заметки = "".join(ф.read_text(encoding="utf-8")
                              for ф in с["логи"].glob("secret-in-transcripts*.json"))
            проба(f"{имя}: находка", 1, код, вывод)
            проба(f"{имя}: отчёт называет «{имя_в_отчёте}»", 0,
                  0 if f": {имя_в_отчёте}\n" in вывод else 1, вывод)
            проба(f"БОЛЬНОЙ СЛУЧАЙ: {имя}: ни в выводе, ни в заметке пароля нет", 0,
                  0 if заметки and not any(п in вывод + заметки for п in (з["пароль"], з["другой"])) else 1)
            запись.write_text(json.dumps({"content": "sslmode=verify-full"}) + "\n", encoding="utf-8")
            проба(f"{имя}: параметр адреса сам по себе — не находка", 0,
                  *прогон(гейт, с, транскрипты=True))

    # Ревью 23.12, B3: ворота дерева помощника не стирают досмотренное главным.
    with tempfile.TemporaryDirectory() as tmp:
        с = новый(tmp)
        дерево = {**с, "репо": с["репо"] / ".claude" / "worktrees" / "agent-x",
                  "транскрипты": с["транскрипты"].parent / "-var-www-Product-tree"}
        дерево["репо"].mkdir(parents=True)
        дерево["транскрипты"].mkdir()
        (дерево["репо"] / ".env").write_text(f"API_TOKEN={ключ}\n", encoding="utf-8")
        (дерево["транскрипты"] / "sess-2.jsonl").write_text("{}\n", encoding="utf-8")
        проба("главное дерево досмотрено", 0, *прогон(гейт, с, транскрипты=True))
        проба("дерево помощника досмотрено", 0, *прогон(гейт, дерево, транскрипты=True))
        проба("БОЛЬНОЙ СЛУЧАЙ: после ворот дерева главное по-прежнему досмотрено", 0,
              *прогон(гейт, с, транскрипты=True, предел=0))
        проба("и дерево помнит своё", 0, *прогон(гейт, дерево, транскрипты=True, предел=0))

    # Ревью 23.12, D1: длинный вывод команды лежит не в транскрипте, а рядом.
    with tempfile.TemporaryDirectory() as tmp:
        с = новый(tmp)
        вывод_команды = с["транскрипты"] / "sess-1" / "tool-results" / "b1.txt"
        вывод_команды.parent.mkdir()
        вывод_команды.write_text(f"PATH=/usr/bin\nVF_API_TOKEN={с['env']}\n", encoding="utf-8")
        код, вывод = прогон(гейт, с, транскрипты=True)
        проба("БОЛЬНОЙ СЛУЧАЙ: секрет в большом выводе команды — находка", 1, код, вывод)
        проба("находка называет файл вывода и строку", 0,
              0 if f"{вывод_команды}:2" in вывод else 1, вывод)

    # Второй сервер: дом агента закрыт — ворота там падали трассировкой.
    if os.geteuid() != 0:
        with tempfile.TemporaryDirectory() as tmp:
            с = новый(tmp)
            закрытый = pathlib.Path(tmp) / "home" / ".claude" / "projects"
            закрытый.mkdir(parents=True)
            закрытый.parent.chmod(0)
            прежний_дом = os.environ.get("HOME", "")
            os.environ["HOME"] = str(pathlib.Path(tmp) / "home")
            поток = io.StringIO()
            try:
                with contextlib.redirect_stdout(поток):
                    код = гейт.проверить(False, с["репо"], с["логи"], с["паспорт"], с["конфиг"])
            except PermissionError:
                код = -1
            finally:
                os.environ["HOME"] = прежний_дом
                закрытый.parent.chmod(0o700)
            проба("каталог транскриптов закрыт — «не досмотрено», не падение", 77, код, поток.getvalue())

    # Ревью 23.12, D4: зависший проход не держит осмотр машины.
    вывод, секунд = шаг_демона("import time\ntime.sleep(30)\n", 1)
    проба("зависший проход оборван пределом, демон идёт дальше", 0,
          0 if секунд < 20 and "ДОШЛА" in вывод else 1, вывод)
    проба("оборванный проход назван недосмотренным, карточка не тронута", 0,
          0 if "досмотрены не все" in вывод and "ЗАДАЧА" not in вывод else 1, вывод)
    вывод, _ = шаг_демона("import sys\nprint('ДОВОДЫ', *sys.argv[1:])\n", 40)
    проба("гейту дан свой предел, раньше обрыва: находки и заметка не теряются", 0,
          0 if "ДОВОДЫ --транскрипты --предел 40" in вывод else 1, вывод)
    строки = ДЕМОН.read_text(encoding="utf-8").splitlines()
    осмотр = next((н for н, с in enumerate(строки) if с.startswith("REPORT=$(")), len(строки))
    проба("осмотр машины идёт раньше прохода по транскриптам", 0,
          0 if "judge_transcripts" in строки[осмотр:] else 1)
    # Разбор доводов — вызовом, а не запуском: запуск прочёл бы боевые транскрипты.
    разбор = getattr(гейт, "предел_прохода", lambda доводы: "нет")
    проба("полный проход: без «--предел» предела нет, с ним — секунды", 0,
          0 if разбор(["--транскрипты"]) is None
          and разбор(["--транскрипты", "--предел", "40"]) == 40.0 else 1)

    print(f"{'ЗЕЛЁНАЯ' if not упало else 'КРАСНАЯ'}: путей {путей}, упало {упало}")
    return 1 if упало else 0


if __name__ == "__main__":
    sys.exit(main())
