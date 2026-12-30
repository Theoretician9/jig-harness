#!/usr/bin/env python3
"""Проба: гейт секретов в логах берёт значения из ВСЕХ файлов окружения
продукта, а не по списку из четырёх имён ключей.

СЛУЧАЙ (находка копии sample-35, 22.11.2026). `пароли()` брал из .env под корнем
продукта только ключи прошитого списка КЛЮЧИ (пароль базы, два имени токена
бота, «секретный ключ»). У продукта копии секреты лежали в файлах окружения
ВНЕ корня кода (их называет env_file в compose), и секретных значений там 28.
Шесть журналов пролежали с 18–23 боевыми ключами каждый; гейт нашёл три из
шести, а `--чинить` отчитался «затёрто» при 443 оставшихся вхождениях.

КОНТРАКТ:
  * значение ключа с секретным именем вне прежних четырёх — находка;
  * файл окружения, названный env_file в compose вне корня, — источник;
  * значение, секретное по ФОРМЕ, — находка при любом имени ключа;
  * открытое значение под открытым именем — не находка (гейт не красит всё);
  * строка-пояснение «# …» в файле окружения — не значение;
  * прежнее имя (POSTGRES_PASSWORD) по-прежнему ловится;
  * env_file из compose есть, но нечитаем — отказ, а не молчаливая зелень;
  * после `--чинить` повторная проверка зелёная и значений в журнале нет;
  * итог называет, сколько значений из скольких файлов окружения проверено.

Значения порождаются при каждом прогоне и не печатаются. Механизм берётся
РЯДОМ с пробой: из копии дерева судится копия.

Запуск: python3 scripts/test_secret_in_logs_env_sources.py; 0 — зелёная, 1 — красная.
"""
from __future__ import annotations

import contextlib
import importlib.util
import io
import os
import pathlib
import re
import secrets
import sys
import tempfile

ГЕЙТ = pathlib.Path(__file__).resolve().parent / "check-secret-in-logs.py"


def загрузить():
    spec = importlib.util.spec_from_file_location("secret_in_logs_gate_env", ГЕЙТ)
    модуль = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(модуль)
    return модуль


def значение(формы) -> str:
    while True:
        кандидат = secrets.token_urlsafe(24)
        if формы.это_секрет(кандидат):
            return кандидат


def стенд(tmp: str) -> dict:
    """Корень продукта с compose, файл окружения ВНЕ корня, пустой каталог
    секретов харнеса и каталог журналов."""
    к = pathlib.Path(tmp)
    с = {"корень": к / "product", "вне": к / "env-outside", "логи": к / "logs"}
    for путь in с.values():
        путь.mkdir()
    (к / "secrets").mkdir()
    с["паспорт"] = к / "install.conf"
    с["паспорт"].write_text(f'SECRETS_DIR="{к / "secrets"}"\n', encoding="utf-8")
    с["конфиг"] = к / "harness.conf"
    с["конфиг"].write_text("", encoding="utf-8")
    (с["корень"] / "docker-compose.yml").write_text(
        "services:\n  app:\n    image: x\n    env_file:\n      - ../env-outside/app.env\n",
        encoding="utf-8")
    return с


def прогон(гейт, с, чинить: bool = False) -> tuple[int, str]:
    поток = io.StringIO()
    with contextlib.redirect_stdout(поток):
        код = гейт.проверить(чинить, с["корень"], с["логи"], с["паспорт"], с["конфиг"])
    return код, поток.getvalue()


def main() -> int:
    гейт = загрузить()
    формы = гейт.формы
    упало = 0
    путей = 0

    def проба(имя: str, ждём: int, получили: int, вывод: str = "") -> None:
        nonlocal упало, путей
        путей += 1
        if ждём == получили:
            print(f"  ок    {имя}")
            return
        упало += 1
        первая = next((с for с in вывод.splitlines() if с.strip()), "")
        print(f"  ПЛОХО {имя}: ждали {ждём}, получили {получили}"
              + (f" — {первая}" if первая else ""))

    def случай(имя: str, ждём: int, корневой: str, внешний: str, журнал) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            с = стенд(tmp)
            знач = {"а": значение(формы), "б": значение(формы)}
            (с["корень"] / ".env").write_text(корневой.format(**знач), encoding="utf-8")
            (с["вне"] / "app.env").write_text(внешний.format(**знач), encoding="utf-8")
            (с["логи"] / "run.log").write_text(журнал(знач), encoding="utf-8")
            проба(имя, ждём, *прогон(гейт, с))

    чистый_внешний = "APP_NAME=myapplication-long\n"
    случай("БОЛЬНОЙ: ключ STRIPE_API_KEY (не из четырёх) в журнале — находка", 1,
           "STRIPE_API_KEY={а}\n", чистый_внешний, lambda з: f"настройки: {з['а']}\n")
    случай("БОЛЬНОЙ: env_file из compose вне корня — источник", 1,
           "APP_NAME=x\n", "SESSION_SECRET={б}\n", lambda з: f"сессия {з['б']}\n")
    случай("значение секретно по форме при открытом имени — находка", 1,
           "WEBHOOK_HMAC={а}\n", чистый_внешний, lambda з: f"подпись {з['а']}\n")
    случай("прежнее имя POSTGRES_PASSWORD — находка", 1,
           "POSTGRES_PASSWORD=пароль-прода-длинный\n", чистый_внешний,
           lambda з: "psql пароль-прода-длинный@db\n")
    случай("открытое значение под открытым именем — не находка", 0,
           "APP_NAME=myapplication-long\nLOG_LEVEL=information\n", чистый_внешний,
           lambda з: "старт myapplication-long, уровень information\n")
    случай("строка-пояснение «#» в файле окружения — не значение", 0,
           "# SECRET_KEY=пояснение-про-формат-файла\nAPI_TOKEN={а}\n", чистый_внешний,
           lambda з: "см. пояснение-про-формат-файла\n")

    with tempfile.TemporaryDirectory() as tmp:
        с = стенд(tmp)
        з = значение(формы)
        (с["корень"] / ".env").write_text(f"PAYMENT_PRIVATE_KEY={з}\n", encoding="utf-8")
        (с["вне"] / "app.env").write_text(чистый_внешний, encoding="utf-8")
        журнал = с["логи"] / "run.log"
        журнал.write_text(f"ключ {з}\n", encoding="utf-8")
        прогон(гейт, с, чинить=True)
        проба("после --чинить значения в журнале нет", 0,
              0 if з not in журнал.read_text(encoding="utf-8") else 1)
        код, вывод = прогон(гейт, с)
        проба("после --чинить повторная проверка зелёная", 0, код, вывод)
        проба("итог называет «проверено значений: N из M файлов окружения»", 0,
              0 if re.search(r"проверено значений: \d+ из \d+ файл", вывод) else 1, вывод)

    # Ревью П7: метки compose (!reset, !override) — законный compose, не слепота;
    # битый compose — отказ, который называет файл и что делать.
    with tempfile.TemporaryDirectory() as tmp:
        с = стенд(tmp)
        compose = с["корень"] / "docker-compose.yml"
        compose.write_text(compose.read_text(encoding="utf-8")
                           + "    ports: !reset []\n    labels: !override {a: b}\n", encoding="utf-8")
        (с["вне"] / "app.env").write_text(f"SESSION_SECRET={значение(формы)}\n", encoding="utf-8")
        (с["логи"] / "run.log").write_text("чисто\n", encoding="utf-8")
        проба("compose с метками !reset/!override — разобран, чисто", 0, *прогон(гейт, с))
        compose.write_text(compose.read_text(encoding="utf-8").replace("env_file:", "env_file: !override", 1),
                           encoding="utf-8")
        (с["логи"] / "run.log").write_text((с["вне"] / "app.env").read_text(encoding="utf-8"), encoding="utf-8")
        проба("env_file под !override — его секрет в журнале найден", 1, *прогон(гейт, с))
        compose.write_text("services: [\n", encoding="utf-8")
        код, вывод = прогон(гейт, с)
        проба("битый compose — отказ называет файл и «docker compose config»", 1,
              код if str(compose) in вывод and "docker compose config" in вывод else 0, вывод)

    # Ревью П7: файл журнала несёт секрет ИМЕНЕМ — в выводе гейта имени со значением нет.
    with tempfile.TemporaryDirectory() as tmp:
        с = стенд(tmp)
        з = значение(формы)
        (с["корень"] / ".env").write_text(f"API_TOKEN={з}\n", encoding="utf-8")
        (с["вне"] / "app.env").write_text(чистый_внешний, encoding="utf-8")
        (с["логи"] / f"run-{з}.log").write_text(f"ключ {з}\n", encoding="utf-8")
        for чинить in (False, True):
            код, вывод = прогон(гейт, с, чинить=чинить)
            проба(f"имя-секрет журнала: красный без значения в выводе (чинить={чинить})", 1,
                  код if з not in вывод else 0, вывод.replace(з, "<з>"))

    # Каталог «.envs/» (раскладка cookiecutter) — не файл окружения: rglob(".env*")
    # его находит, и чтение каталога было бы ложной «слепотой» — отказом гейта.
    with tempfile.TemporaryDirectory() as tmp:
        с = стенд(tmp)
        (с["корень"] / ".envs" / ".production").mkdir(parents=True)
        (с["вне"] / "app.env").write_text(f"SESSION_SECRET={значение(формы)}\n", encoding="utf-8")
        (с["логи"] / "run.log").write_text("чисто\n", encoding="utf-8")
        проба("каталог .envs/ под корнем — не слепота, чисто", 0, *прогон(гейт, с))

    if os.geteuid() != 0:
        with tempfile.TemporaryDirectory() as tmp:
            с = стенд(tmp)
            закрытый = с["вне"] / "app.env"
            закрытый.write_text(f"SESSION_SECRET={значение(формы)}\n", encoding="utf-8")
            закрытый.chmod(0)
            (с["логи"] / "run.log").write_text("чисто\n", encoding="utf-8")
            проба("env_file из compose нечитаем — отказ, не зелень", 1, *прогон(гейт, с))
            закрытый.chmod(0o600)
    else:
        print("  пропуск: запуск от root — нечитаемый файл читаем, случай не судится")

    print(f"{'ЗЕЛЁНАЯ' if not упало else 'КРАСНАЯ'}: путей {путей}, упало {упало}")
    return 1 if упало else 0


if __name__ == "__main__":
    sys.exit(main())
