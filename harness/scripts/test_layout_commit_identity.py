#!/usr/bin/env python3
"""Коммит укладки проходит у копии без имени git и судит секреты только по своим путям.

Откуда. Поезд 17.12.2026 19:04, стадия 6г: после `update.py --поставить` канал типовой
копии мёртв — «дверь секретов отказала tg_send.sh — он правлен и не закоммичен». Стенд,
сохранённый повтором, назвал причину в находке «Коммит укладки … не удался»: «код 128:
Author identity unknown». У пользователя копии нет user.name/user.email (их не ставит
установщик), git commit отказывает, 768 файлов укладки остаются вне HEAD, и дверь секретов
и сторож команд режут tg_send.sh и deploy.sh — так же 16–17.12 умолк канал копии sample-34.
Гипотеза «pre-commit судит секреты по всему дереву копии» проверена и ложна:
pre-commit-gate.sh зовёт `check-secrets.sh --staged`, а он судит только staged-пути;
случаи ниже держат и это.

Стенд — свой каталог (mktemp): HOME пустой, системный и глобальный конфиг git отключены,
проект копии — свой git с её данными (адрес базы с паролем: закоммичен и правлен вне
коммита), хук pre-commit — настоящий check-secrets.sh --staged, обёртка коммита — настоящая.
Укладка — новый scripts/tg_send.sh и опись с его blob.

Какая поломка оставит пробу зелёной: имя по умолчанию, перекрывающее имя копии (случай
«имя копии сохранено» это ловит), или отказ коммита, который не выходит в failure.

Дверь живости: TEST_LAYOUT_IDENTITY_UPDATE — путь к судимой копии update.py
(по умолчанию — рядом с пробой); обёртка и check-secrets.sh — тоже рядом с пробой.

    python3 scripts/test_layout_commit_identity.py      # 0 — падений 0, 1 — красная
"""
from __future__ import annotations

import hashlib
import importlib.util
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE / "lib"))
from selftest_cases import Cases  # noqa: E402

for key in ("GIT_DIR", "GIT_INDEX_FILE", "GIT_WORK_TREE", "GIT_OBJECT_DIRECTORY", "GIT_COMMON_DIR",
            "HARNESS_COMMIT_LOCK_HELD", "PROJECT_DIR", "STATE_DIR", "HARNESS_STARTER",
            "GIT_AUTHOR_NAME", "GIT_AUTHOR_EMAIL", "GIT_COMMITTER_NAME", "GIT_COMMITTER_EMAIL",
            "EMAIL"):
    os.environ.pop(key, None)

STAND = Path(tempfile.mkdtemp(prefix="proba-layout-identity-"))
HOME = STAND / "дом"
HOME.mkdir()
(STAND / "журналы" / "locks").mkdir(parents=True)
(STAND / "harness.conf").write_text("", encoding="utf-8")
(STAND / "секреты").mkdir(mode=0o700)
(STAND / "install.conf").write_text(f'SECRETS_DIR="{STAND / "секреты"}"\n', encoding="utf-8")
# Копия без имени git: ни глобального, ни системного конфига, а hostname не даёт имени.
os.environ.update(HOME=str(HOME), GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=str(HOME / "нет"),
                  XDG_CONFIG_HOME=str(HOME / "нет"), HARNESS_HOME=str(STAND),
                  HARNESS_INSTALL_CONF=str(STAND / "install.conf"),
                  HARNESS_CONF=str(STAND / "harness.conf"), LOG_DIR=str(STAND / "журналы"),
                  HARNESS_SELFTEST="1", HARNESS_COMMIT_LOCK_WAIT="30")

UPDATE = Path(os.environ.get("TEST_LAYOUT_IDENTITY_UPDATE") or HERE / "update.py")
spec = importlib.util.spec_from_file_location("update_under_probe", UPDATE)
update = importlib.util.module_from_spec(spec)
spec.loader.exec_module(update)

DATA = "app/settings.py"
DATA_TEXT = 'DATABASE_URL = "postgresql://typical:Typical2026pass@db:5432/typical"\n'  # не-секрет: пароль стенда
DATA_EDIT = 'DATABASE_URL = "postgresql://typical:Other2027pass@db:5432/typical"\n'  # не-секрет: пароль стенда
CHANNEL = "scripts/tg_send.sh"
CHANNEL_OLD = "#!/bin/bash\necho старый канал\n"
CHANNEL_NEW = "#!/bin/bash\necho новый канал\n"
CHANNEL_SECRET = '#!/bin/bash\napi_key="AB12cd34ef56"\n'  # не-секрет: значение стенда
HOOK = f'#!/bin/bash\nexec bash "{HERE / "check-secrets.sh"}" --staged "$PWD" >&2\n'

cases = Cases()
check = cases.check


def git(root: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", str(root), "-c", "core.quotepath=false", *args],
                          capture_output=True, text=True, timeout=120)


def blob(text: str) -> str:
    data = text.encode("utf-8")
    return hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()


def write(root: Path, rel: str, text: str) -> None:
    (root / rel).parent.mkdir(parents=True, exist_ok=True)
    (root / rel).write_text(text, encoding="utf-8")


def make_copy(name: str, laid: str, own_ident: bool) -> Path:
    """Проект копии после раскладки: её данные с паролем в HEAD и правкой вне коммита,
    новый tg_send.sh на диске и опись с его blob."""
    root = STAND / name
    root.mkdir()
    git(root, "init", "-q", ".")
    if own_ident:
        git(root, "config", "user.name", "копия")
        git(root, "config", "user.email", "kopiya@stand")
    (root / "scripts").mkdir()
    shutil.copy2(HERE / "git-commit-locked.sh", root / "scripts" / "git-commit-locked.sh")
    write(root, DATA, DATA_TEXT)
    write(root, CHANNEL, CHANNEL_OLD)
    git(root, "add", "-A")
    git(root, "-c", "user.name=s", "-c", "user.email=s@s", "commit", "-q", "--no-verify", "-m", "копия")
    with open(root / ".git" / "info" / "exclude", "a", encoding="utf-8") as exclude:
        exclude.write("/.layout-manifest\n")
    hook = root / ".git" / "hooks" / "pre-commit"
    hook.write_text(HOOK, encoding="utf-8")
    hook.chmod(0o755)
    write(root, DATA, DATA_EDIT)
    write(root, CHANNEL, laid)
    write(root, ".layout-manifest",
          f"# layout-manifest 2\n# пакет {'c' * 40}\n{blob(laid)}\tharness\t{CHANNEL}\n# оставлено\n")
    (STAND / f"{name}-архив").mkdir()
    return root


def lay(name: str, laid: str, own_ident: bool = False) -> tuple:
    root = make_copy(name, laid, own_ident)
    result = update.commit_layout(root, root / ".layout-manifest", STAND / f"{name}-архив", "Укладка харнеса")
    status = git(root, "status", "--porcelain", "--", CHANNEL, DATA).stdout.split("\n")
    return root, result, sorted(line for line in status if line)


def main() -> int:
    try:
        root, result, status = lay("без-имени", CHANNEL_NEW)
        check("копия без имени git: коммит укладки прошёл", (True, ""), (result.ok, result.failure[:200]))
        check("копия без имени git: tg_send.sh в HEAD, данные копии вне коммита",
              [f" M {DATA}"], status)
        check("копия без имени git: в коммите только путь укладки", CHANNEL,
              git(root, "show", "--name-only", "--format=", "HEAD").stdout.strip())

        root, result, status = lay("своё-имя", CHANNEL_NEW, own_ident=True)
        check("имя копии сохранено: коммит укладки под её именем", (True, "копия <kopiya@stand>"),
              (result.ok, git(root, "log", "-1", "--format=%an <%ae>").stdout.strip()))

        root, result, status = lay("секрет-в-укладке", CHANNEL_SECRET)
        check("секрет в укладываемом файле: коммит отказан", False, result.ok)
        check("секрет в укладываемом файле: отказ назван секретом", True,
              "СЕКРЕТ?" in (result.failure or ""))
        check("секрет в укладываемом файле: tg_send.sh вне HEAD", f" M {CHANNEL}" in status, True)
    finally:
        shutil.rmtree(STAND, ignore_errors=True)
    if cases.ok:
        print(f"падений 0 из {cases.paths} случаев")
        return 0
    print(f"ПРОБА КРАСНАЯ: падений {cases.failures} из {cases.paths} случаев")
    return 1


if __name__ == "__main__":
    sys.exit(main())
