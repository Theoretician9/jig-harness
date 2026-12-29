#!/usr/bin/env python3
"""Самотест гейта check-secret-in-logs.py: больные случаи на подставных каталогах.

На живой системе гейт зелёный всегда, поэтому репозиторий, логи, паспорт и каталог секретов
здесь свои. Транскрипты сессий гейту не отдаются.

    python3 scripts/test_check_secret_in_logs.py        так же зовёт check-secret-in-logs.py --selftest
Дверь мутаций: SECRET_IN_LOGS_UNDER_TEST — судимый файл (по умолчанию — сосед).
Код: 0 — все случаи прошли, 1 — есть упавший.
"""
from __future__ import annotations

import contextlib
import gzip
import importlib.util
import io
import os
import secrets
import sys
import tempfile
from pathlib import Path
from typing import NamedTuple

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE / "lib"))
from selftest_cases import Cases  # noqa: E402

SUBJECT = Path(os.environ.get("SECRET_IN_LOGS_UNDER_TEST") or HERE / "check-secret-in-logs.py").resolve()


def load_subject():
    spec = importlib.util.spec_from_file_location("secret_in_logs_under_test", SUBJECT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


gate = load_subject()
# Пропуск панели порождается: выписанный литералом он однажды окажется живым именем файла (И-3).
PASS = secrets.token_urlsafe(32)
BOT_SECRET = "ZZHtokenStendaDlinnyj"   # не-секрет: стенд
BOT_LINE = f"+ TOKEN=8861234567:{BOT_SECRET}\n"
PRODUCT_PASSWORD = "пароль-прода-длинный"   # не-секрет: стенд


class Bench(NamedTuple):
    root: Path
    passport: Path
    conf: Path
    logs: Path
    repo: Path

    def judge(self, mend: bool = False) -> int:
        """Код гейта; боевой каталог транскриптов он не открывает."""
        return gate.проверить(mend, self.repo, self.logs, self.passport, self.conf, транскрипты=[])


@contextlib.contextmanager
def harness_bench(line: str = ""):
    """Каталог секретов и паспорт с составом и форматами живой машины; значения выдуманы.

    Однострочный токен бота, пропуск панели ИМЕНЕМ файла, креды «имя: пароль», JSON приборов,
    копия .env и файл сессий панели. Часть значений (часовой пояс, адрес, путь, имя источника)
    законно лежит в логах: на них гейт краснеть не должен.
    """
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        store, logs, repo = root / "secrets", root / "logs", root / "repo"
        for made in (store / "панель-токены", logs, repo):
            made.mkdir(parents=True)
        for name, text in {
            "tg_bot_token": f"8861234567:{BOT_SECRET}\n",
            f"панель-токены/{PASS}": '{"ts": 1.0}',
            "продукт-креды.txt": "admin: _Q8MYrj_EOYD_yge\nдиспетчер: Wp9JOuJFbB9blo-U\n",
            "симулятор-приборов-5435.json": '{"sim:ТК25.03.04": "c64aa1f2d3e4b5a69788d0c1e2f3a4b5"}',
            "2гис-ключ.txt": "2gis_key=a45f8e2b9c7d1e3f4a5b6c7d8e9f0a1b # ключ картографии\n",
            "продукт-env-до-снятия.bak": "POSTGRES_PASSWORD=6d9parolBazyDlinnyj\n"
                                         "MAP_ONLY_SOURCES_LONG=yubileyny-rajon-karta\n"
                                         "TZ=Asia/Qostanay\n"
                                         # Адрес из документационного диапазона RFC 5737: живой адрес
                                         # установки уехал бы в публичную сборку.
                                         "PUBLIC_URL=https://203-0-113-7.sslip.io\n"
                                         # Путь латиницей: с кириллицей значение отсеяла бы форма, и
                                         # признак «абсолютный путь — не секрет» остался бы непроверен.
                                         "DEMO_CREDS_FILE=/var/lib/harness/secrets/produkt-kredy-2026.txt\n"
                                         "MAP_ONLY_SOURCES=BMK-Юбилейн\n",
            "панель-сессии.json": '{"JHtsZZAXJJ6ke4BvjNuSKD9jEwRBCVI": {"ts": 1.0, "откуда": "127.0.0.1"}}',
        }.items():
            (store / name).write_text(text, encoding="utf-8")
        (store / "продукт-release.jks").write_bytes(b"\x00\x01binary\x00keystore")
        outside, account = root / "tg-token-вне-каталога", root / "credentials.json"
        outside.write_text("7770000000:ZZBtokenIzPasporta\n", encoding="utf-8")
        account.write_text('{"accessToken": "sk-ant-oat01-PodpiskaDlinnyjTokenGoda42"}', encoding="utf-8")
        passport, conf = root / "install.conf", root / "harness.conf"
        passport.write_text(f'SECRETS_DIR="{store}"\nTG_TOKEN_FILE="{outside}"\nTG_CHAT_ID="100000001"\n',
                            encoding="utf-8")
        conf.write_text(f'SECRET_SCAN_PATHS="{account}"\n', encoding="utf-8")
        if line:
            (logs / "работа.log").write_text(line, encoding="utf-8")
        yield Bench(root, passport, conf, logs, repo)


def product_run(folder: str, password: str, logged: str) -> tuple[Path, Path]:
    """Репозиторий с .env продукта и журнал выката с одной строкой."""
    repo, logs = Path(folder) / "repo", Path(folder) / "logs"
    (repo / "app").mkdir(parents=True)
    logs.mkdir()
    (repo / "app" / ".env").write_text(f"POSTGRES_PASSWORD={password}\nAPP_NAME=app\n", encoding="utf-8")
    (logs / "deploy.log").write_text(f"шаг сборки: {logged}\n", encoding="utf-8")
    return repo, logs


def product_cases(cases: Cases) -> None:
    """Больной случай — make печатает рецепт целиком, и пароль боевой базы ложится в логи."""
    leaked = f"psql {PRODUCT_PASSWORD}@db"
    for password, logged, code, name in (
            (PRODUCT_PASSWORD, leaked, 1, "БОЛЬНОЙ СЛУЧАЙ: пароль из .env лежит в логе — отказ"),
            (PRODUCT_PASSWORD, "psql <СКРЫТО>@db", 0, "тот же пароль затёрт — чисто"),
            ("app123", "psql app123@db", 0, "короткое значение — не пароль, гейт не краснеет впустую")):
        with tempfile.TemporaryDirectory() as folder:
            cases.check(name, code, gate.проверить(False, *product_run(folder, password, logged), транскрипты=[]))
    with tempfile.TemporaryDirectory() as folder:
        repo, logs = product_run(folder, PRODUCT_PASSWORD, leaked)
        gate.проверить(True, repo, logs, транскрипты=[])
        text = (logs / "deploy.log").read_text(encoding="utf-8")
        cases.check("«--чинить» затирает значение в файле, а не только отчитывается", (False, True),
                    (PRODUCT_PASSWORD in text, gate.ЗАМЕНА in text))
        cases.check("после починки гейт зелёный", 0, gate.проверить(False, repo, logs, транскрипты=[]))
    with tempfile.TemporaryDirectory() as folder:
        cases.check("каталога логов нет — проверять нечего, но и не отказ", 0,
                    gate.проверить(False, Path(folder), Path(folder) / "нет-таких-логов", транскрипты=[]))


def line_cases(cases: Cases) -> None:
    """Одна строка лога против каталога секретов. Больной случай — `bash -x` печатает токен бота."""
    for name, code, line in (
            ("БОЛЬНОЙ СЛУЧАЙ: токен бота из каталога секретов лежит в логе", 1,
             f"+ API=https://api.telegram.org/bot8861234567:{BOT_SECRET}"),
            ("пропуск панели — ИМЯ файла в панель-токены — в логе", 1, f"вход по ссылке /vhod?t={PASS}"),
            ("пароль из файла кред (формат «имя: пароль»)", 1, "curl -u admin:_Q8MYrj_EOYD_yge"),
            ("токен по пути из паспорта, вне каталога секретов", 1, "bot7770000000:ZZBtokenIzPasporta/getUpdates"),
            ("случайная строка из файла секретов, чьё имя ничего не говорит", 1,
             "прибор ответил c64aa1f2d3e4b5a69788d0c1e2f3a4b5"),
            ("сессия панели — ключ в JSON секретного файла", 1, "сессия JHtsZZAXJJ6ke4BvjNuSKD9jEwRBCVI обменяна"),
            # Эти значения каталога секретов лежат в логах законно: гейт, краснеющий на них, отключили бы.
            ("не краснеет впустую: адрес показа (PUBLIC_URL)", 0, "PUBLIC_URL=https://203-0-113-7.sslip.io"),
            ("не краснеет впустую: абсолютный путь (DEMO_CREDS_FILE)", 0,
             "creds=/var/lib/harness/secrets/produkt-kredy-2026.txt"),
            ("не краснеет впустую: часовой пояс", 0, "TZ=Asia/Qostanay"),
            ("не краснеет впустую: адрес петли", 0, "откуда 127.0.0.1"),
            ("не краснеет впустую: имя источника карты", 0, "источник BMK-Юбилейн"),
            ("не краснеет впустую: длинное словарное имя источника", 0, "источники: yubileyny-rajon-karta"),
            ("не краснеет впустую: номер чата владельца", 0, "чат 100000001"),
            # На строке ключа и значение, и комментарий: целиком она в лог не ляжет, а значение — легко.
            ("ключ, за которым на строке идёт комментарий", 1,
             "2gis запрос ключом a45f8e2b9c7d1e3f4a5b6c7d8e9f0a1b"),
            # Одни строчные — имя района, ветки или файла, а не секрет.
            ("длинное словарное значение из файла секретов — не секрет", 0,
             "источники карты: yubileyny-rajon-karta"),
            ("секрет по пути из SECRET_SCAN_PATHS (учётка подписки)", 1,
             "+ TOKEN=sk-ant-oat01-PodpiskaDlinnyjTokenGoda42")):
        with harness_bench(line + "\n") as bench:
            cases.check(name, code, bench.judge())
    # Под root «~» увело бы поиск в /root и оставило учётку без присмотра.
    cases.check("«~» разворачивается в дом АГЕНТА из паспорта", "/home/агент",
                gate._дом_агента({"AGENT_USER": "агент"}))


def source_cases(cases: Cases) -> None:
    """Откуда гейт берёт искомое — и откуда брать не должен."""
    # Хранилище секретов канала лежит под LOG_DIR, но это не журнал: `--чинить` затёр бы его само.
    with harness_bench() as bench:
        store = bench.logs / gate.формы.КАТАЛОГ_СЕКРЕТОВ_КАНАЛА
        store.mkdir(parents=True)
        (store / "1.5").write_text("c64aa1f2d3e4b5a69788d0c1e2f3a4b5\n", encoding="utf-8")
        cases.check("значение в хранилище секретов канала — не утечка в лог", 0, bench.judge())
        # В журнале мимо приёма — утечка, даже пока ключ не переложен в каталог секретов.
        sent = "f3b1c2d4e5a6978899aabbccddeeff0011223344"
        (store / "2.5").write_text(sent + "\n", encoding="utf-8")
        (bench.logs / "tg-skipped-9.json").write_text(f'{{"text": "{sent}"}}', encoding="utf-8")
        cases.check("БОЛЬНОЙ СЛУЧАЙ: значение из хранилища канала в журнале — находка", 1, bench.judge())
    # Датированная копия проходит форму, и `--чинить` затёр бы её имя в законных строках журнала.
    with harness_bench("ротация: сохранил kopiya-kredov-2026-09-13\n") as bench:
        (bench.root / "secrets" / "kopiya-kredov-2026-09-13").write_text("admin: Zz9KdfPQrsTuvWx1\n", encoding="utf-8")
        cases.check("имя файла с секретом ВНУТРИ искомым не становится", 0, bench.judge())
    # Файл, названный в паспорте под НЕсекретным ключом, — чужой.
    with harness_bench("видно stroka-obychnogo-fajla-2026\n") as bench:
        plain = bench.root / "obychnyj.log"
        plain.write_text("stroka-obychnogo-fajla-2026\n", encoding="utf-8")
        with bench.passport.open("a", encoding="utf-8") as fh:
            fh.write(f'LOG_SAMPLE="{plain}"\n')
        cases.check("файл паспорта БЕЗ секретного имени ключа в искомые не попал", 0, bench.judge())
    with harness_bench("чисто\n") as bench:
        bench.passport.write_text(f'SECRETS_DIR="{bench.root}/нет-такого"\n', encoding="utf-8")
        bench.conf.unlink()
        cases.check("каталога секретов нет (чистая установка) — не отказ", 0, bench.judge())


def log_file_cases(cases: Cases) -> None:
    """Формы файла лога: имя, архив, ссылка, двоичный хвост, чужие права."""
    with harness_bench() as bench:
        (bench.logs / PASS).write_text("копия пропуска\n", encoding="utf-8")
        cases.check("секрет в ИМЕНИ файла лога, а не внутри", 1, bench.judge())
    with harness_bench() as bench:
        archive = bench.logs / "старое.log.gz"
        archive.write_bytes(gzip.compress(BOT_LINE.encode()))
        cases.check("секрет в сжатой ротации .gz", 1, bench.judge())
        bench.judge(mend=True)
        inside = gzip.decompress(archive.read_bytes()).decode()
        cases.check("«--чинить» затирает внутри архива, архив остаётся читаемым", (False, True),
                    (BOT_SECRET in inside, gate.ЗАМЕНА in inside))
    # Разыменование ссылки на ЗАПИСИ уничтожило бы сам секрет.
    with harness_bench() as bench:
        token = bench.root / "secrets" / "tg_bot_token"
        (bench.logs / "ссылка.log").symlink_to(token)
        bench.judge(mend=True)
        cases.check("ссылка в логах не разыменована: файл секрета цел", True,
                    BOT_SECRET in token.read_text(encoding="utf-8"))
    # Чтение с errors="ignore" и обратная запись урезали бы файл молча.
    with harness_bench() as bench:
        mixed = bench.logs / "смешанный.log"
        mixed.write_bytes(BOT_LINE.encode() + b"\xff\xfe binary tail \x80\n")
        bench.judge(mend=True)
        data = mixed.read_bytes()
        cases.check("«--чинить» не уничтожает двоичные байты лога", (True, False),
                    (b"\xff\xfe" in data, BOT_SECRET.encode() in data))
    # Падение посреди работы оставило бы часть файлов затёртой, а часть — нет.
    with harness_bench() as bench:
        closed = bench.logs / "чужой.log"
        closed.write_text(BOT_LINE, encoding="utf-8")
        closed.chmod(0o444)
        cases.check("лог без права записи: отказ с именем файла, а не падение", 1, bench.judge(mend=True))
    with harness_bench(BOT_LINE) as bench:
        bench.judge(mend=True)
        text = (bench.logs / "работа.log").read_text(encoding="utf-8")
        cases.check("«--чинить» затирает токен бота в логе", (False, True), (BOT_SECRET in text, gate.ЗАМЕНА in text))


def blind_cases(cases: Cases) -> None:
    """Гейт, который не смог прочитать искомое, отказывает: «секретов нет» значило бы «я не искал»."""
    with harness_bench(BOT_LINE) as bench:
        bench.passport.chmod(0o000)
        cases.check("паспорт закрыт для чтения — отказ, а не тишина", 1, bench.judge())
    # Режим 0o040 — файл читает кто-то, но не гейт; 000 не читает никто, и это не слепота.
    with harness_bench("чисто\n") as bench:
        (bench.root / "secrets" / "tg_bot_token").chmod(0o040)
        said = io.StringIO()
        with contextlib.redirect_stdout(said):
            code = bench.judge()
        cases.check("нечитаемый файл секретов — отказ", 1, code)
        cases.check("нечитаемый файл назван по имени", True, "tg_bot_token" in said.getvalue())
    with harness_bench("чисто\n") as bench:
        store = bench.root / "secrets"
        store.chmod(0o000)
        try:
            cases.check("каталог секретов закрыт для чтения — отказ, а не тишина", 1, bench.judge())
        finally:
            store.chmod(0o700)
    # Отчёт гейта уезжает в журнал ворот.
    with harness_bench(BOT_LINE) as bench:
        said = io.StringIO()
        with contextlib.redirect_stdout(said):
            bench.judge()
        cases.check("отчёт гейта НЕ печатает значение секрета", False, BOT_SECRET in said.getvalue())


def main() -> int:
    # Имя не в UTF-8 строгий вывод роняет, и самотест обрывается на первом таком файле.
    sys.stdout.reconfigure(errors="replace")
    cases = Cases()
    for section in (product_cases, line_cases, source_cases, log_file_cases, blind_cases):
        section(cases)
    print(f"SELFTEST: зелёный ({cases.paths} путей; больные случаи первыми: пароль прода в логе, "
          "токен бота в трассировке диспетчера)" if cases.ok else f"SELFTEST: КРАСНЫЙ (путей {cases.paths})")
    return 0 if cases.ok else 1


if __name__ == "__main__":
    sys.exit(main())
