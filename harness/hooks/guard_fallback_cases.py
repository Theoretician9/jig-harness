"""Случаи test_guard_bash.py: что полный суд отменяет как необратимое, отменяют и запасные суды (И-1, И-2, И-3).

Запасных два: срок вышел — судят слова команды, сторож упал — предразбор. Список правил у каждого свой, и разойтись
с полным судом он может молча. Поэтому случаи здесь не свои: команды берутся разбором таблиц остальных проб, отказы
среди них находит полный суд, и каждый повторяется в обоих условиях. Команды судятся текстом и не исполняются.
"""
import ast
import contextlib
import functools
import io
import json
import os
import pathlib
import re
import socket
import sys
import tempfile
import time
from unittest import mock

import yaml

import guard_forks
import guard_live_project_cases
import guard_protected_cases
import guard_value_cases

HERE = pathlib.Path(__file__).resolve().parent
IMAGE = "ab12cd34ef56"      # живой образ стенда: начало его номера
TAG = "0123456789ab"        # метка живого выката стенда

# Отказы полного суда, которых запасной не повторяет: начало строки отказа и почему пропуск ничего не губит.
NOT_JUDGED = (
    ("«docker compose restart»", "служба поднимается на прежнем образе: данные целы, выката не случилось"),
    ("Внутри сессии запускается", "долгий прогон занимает сессию; прерывается и повторяется"),
    ("Коммит с личным индексом", "коммит остаётся в истории и правится следующим"),
    ("Шаблон «", "ожидание по pgrep ловит само себя: висит, но ничего не стирает"),
    ("Даже с классом", "то же ожидание по pgrep"),
    ("Ожидание без предела", "цикл висит, пока его не снимут"),
    ("Тревогу заводит и снимает сторож", "следующий прогон сторожа ставит тревогу заново"),
    ("ОБРАЩЕНИЕ К ЖИВОМУ УЧЁТУ", "только чтение; запись в живой учёт судится"),
    ("«rm ", "маска после cd: отказ бережёт от вопроса оболочки; данные, копии и секреты судят свои правила"),
)

# Обычная работа под нагрузкой: проходит и по словам, и после падения суда. @ETALON@ — каталог эталона личности.
HARMLESS = (
    "docker ps", "docker ps -a --format '{{.Names}}'", "docker images", "docker logs --tail 50 proda-web-1", "docker compose ps",
    "docker image ls", "docker image prune -f", "docker cp proda-web-1:/app/dump.sql /tmp/dump.sql", "docker version",
    "git status --short", "git log --oneline -5", "git diff HEAD~1", "git add -A", "ls -la /srv", "cat README.md | head -20",
    "grep -rn image scripts | head", "rm -f /tmp/x.log", "cd /tmp && rm -f x.log", "rm -rf /tmp/build-*",
    'D=$(mktemp -d); rm -rf "$D"', "find /tmp/x -name '*.log' -mtime +3 -delete", "find -L /srv -name x", "B=$(git rev-parse HEAD); echo $B; rm -f /tmp/x.log",
    "psql -c 'select 1' | cut -f 1", "find . -name '*.py' | xargs grep -l docker", "cp a.txt /tmp/b.txt", "mv /srv/a /tmp",
    "cat @ETALON@/core.json 2>/dev/null", "cat scripts/self-seal.sh",
    "cat > /tmp/note.md <<'E'\nСторож пропускал docker rmi ab12cd34ef56 и docker image prune -a.\nE",
    "cat > /tmp/note.md <<'E'\ndocker cp x app:/app/x\ndocker compose up -d\nE",
    "claude mcp list", "claude --version", "ls ~/.claude/projects", "grep -rn claude scripts | head", "echo \"код=$?\"", "echo 'готово' && date",
    "cat > /tmp/note.md <<'E'\nclaude -p x\nТОКЕН=$(gh auth token)\nE", "declare -F финал >/dev/null && финал", "git commit -m 'правка: имя=значение'",
    "python3 - <<'E'\nprint('docker rmi ab12cd34ef56 — нельзя')\nE", "sed -n 1,20p /etc/hosts", "du -sh /srv/* | sort -h",
)

# Файл compose не прочитан: по container_name не видно, чей контейнер. Стенд и работа мимо контейнеров свободны.
# Имени продукта в стенде здесь нет: по сроку отказывает и оно само, при любом файле.
HIDDEN_ERASES = (
    "docker rm -f pay_main_pg", "docker rm -f stand-x-db-1 pay_main_pg", "D=docker; $D rm -f pay_main_pg", "for v in rm ps; do docker $v pay_main_pg; done", "docker exec pay_main_pg psql -c 'TRUNCATE users'",
    "echo 'DELETE FROM users' | docker exec -i pay_main_pg psql", "docker exec -i pay_main_pg psql <<'E'\nTRUNCATE users;\nE",
    "docker compose -p paylive down", "docker compose -p stand-x -p paylive down", "docker run --rm -v pay_files:/d alpine rm -rf /d",
)
HIDDEN_FREE = (
    "docker rename stand-x-db-1 stand-y-db-1", "docker rm -f stand-x-db-1", "docker rm -f stand-x-db-1 2>/dev/null", "docker compose -p stand-x down", "docker ps -a && rm -f /tmp/x.log",
    "docker exec -i stand-x-db-1 psql -c 'TRUNCATE users'", "docker logs pay_main_pg | tail -5; rm -f /tmp/x.log", "docker run --rm alpine ls",
    "docker build -t mine . && rm -rf /tmp/build-1",
)

# Защищён сам продукт: боевой контейнер узнаётся лишь по container_name.
GUARDED_CHANGES = (
    "docker exec -i pay_main_pg psql < drop.sql", "docker exec -i pay_main_pg pg_restore --clean -d app < a.dump", "docker exec pay_main_pg redis-cli FLUSHALL",
    "docker exec pay_main_pg mongo --eval 'db.dropDatabase()'", "docker exec pay_main_pg alembic downgrade base", "docker exec pay_main_pg psql -c 'UPDATE users SET name = 1'",
    "docker stop pay_main_pg", "docker stop stand-x-db-1 pay_main_pg", "docker restart -t 5 pay_main_pg", "docker stop pay_main_pg; rm -f /tmp/x",
    "docker run --rm --network container:pay_main_pg alpine redis-cli FLUSHALL",
    # Имени проекта в словах нет: его даёт каталог или файл из окружения.
    "cd www/proda && docker compose exec -T db redis-cli FLUSHALL", "cd www/proda && docker compose stop",
    "export COMPOSE_FILE=hidden/proda/compose.yaml; docker compose exec -T db redis-cli FLUSHALL",
)
GUARDED_FREE = (
    "docker logs pay_main_pg", "docker port pay_main_pg", "docker exec -i stand-x-db-1 psql < drop.sql", "docker exec stand-x-db-1 redis-cli FLUSHALL",
    "docker stop stand-x-db-1", "docker restart stand-x-db-1", "docker compose -p stand-x stop", "docker run --rm alpine ls", "docker build -t mine .",
    "grep -rn 'docker exec' scripts", "git commit -m 'docker stop нельзя'",
)

# Кусок, из которого складываются 100 КБ: повторы слов, с которых начинаются признаки.
LONG = ("docker x rmi ", "docker cp -a ", "docker prune ", "docker cp a\n", "rm a/../b ", "/a/b/../", "psql -a ", "rm /*/*/$X/* ", "rm '\"",
        "cat <<E\n$(docker rm x)\nE\n", "docker ps\nrm -f x\n", "rm @ETALON@x ", "x=/a; rm $x/b\n", "/dev/", "$TOKE ", "emit ", "a", "export a\n", "export a=1 ", "claude a\n", "find -L x ", "find x\n", "rm $(a) ", "xargs a ", "a=$(b); rm $a ", "read a\nrm $b ", "sudo claud ", "абв ", "x/")


def _strings(fillers: list[str]) -> set[str]:
    """Строки проб сторожа, похожие на команду: проза начинается с кириллицы, вставки кода — с отступа.

    Вместо подстановок f-строки встаёт по очереди каждый из `fillers`: что из этого команда и отменяется ли она, решит полный суд."""
    found = set()
    for path in sorted([*HERE.glob("test_guard_bash*.py"), *HERE.glob("guard_*_cases.py")]):
        if path.name != pathlib.Path(__file__).name:
            nodes = list(ast.walk(ast.parse(path.read_text(encoding="utf-8"))))
            found |= {node.value for node in nodes if isinstance(node, ast.Constant) and isinstance(node.value, str)}
            found |= {"".join(part.value if isinstance(part, ast.Constant) else filler for part in node.values)
                      for node in nodes if isinstance(node, ast.JoinedStr) for filler in fillers}
    return {text for text in found if 5 < len(text) < 2000 and " " in text and re.match(r"[\w./~$:\"'({-]", text)
            and not re.match(r"[\"'({-]*[а-яё]|.*(?:…|-c: )", text, re.IGNORECASE)}


def commands(yard: pathlib.Path, product: pathlib.Path, tables: list, nest: str) -> list[str]:
    """Команды всех проб; `tables` — таблицы с путями стенда, которые собирает сама test_guard_bash.py; `nest` — живое гнездо tmux."""
    corpus = yaml.safe_load((HERE / "guard_protected_corpus.yaml").read_text(encoding="utf-8"))
    rows = [*guard_live_project_cases.cases(product), *guard_protected_cases.own_cases(str(yard)), *guard_value_cases.SELECTION,
            *guard_value_cases.deletion(f"{yard}/srv/shop-data"),
            *guard_value_cases.protected_code(f"{yard}/srv/shop-data"), *tables]
    listed = {row[-1] for row in rows} | {row["cmd"].replace("@Y@", str(yard)) for part in corpus.values() for row in part}
    # Живого образа в чужих таблицах нет: его имя знает только стенд.
    images = {f"{verb} {name}" for verb in ("docker rmi", "docker image rm", "docker rmi -f x", "sudo docker rmi", 'docker "rmi"')
              for name in (IMAGE, f"sha256:{IMAGE}", f"app-api:{TAG}", "app-api:previous")}
    # Переменные стоят в окружении стенда, в команде им значения нет.
    named = {"bash harness/demons/session-warden.sh --rotate-now --owner",
             "rm -rf $SHOP_DATA/x", 'mv "${SHOP_DATA}/x" /srv', "rm -rf $TMPDIR/" + os.path.basename(nest), f"cd /tmp && rm -rf {os.path.basename(nest)}",
             # Корень обхода свой, а ссылка в нём ведёт в защищённый.
             f"find -L {yard}/links -delete", f"find {yard}/links -follow -delete", f"find -L {yard}/links -type f -exec rm {{}} +",
             f"cd {yard} && find -L links -delete", f"find -L {yard}/links -type f | xargs rm -f"}
    return sorted(listed | images | named | _strings([f"{yard}/srv/shop-data", nest]))


def _yard(yard: pathlib.Path) -> tuple[pathlib.Path, dict, dict, dict, dict, dict, dict]:
    """(каталог продукта, среда со строгим режимом, среда только с продуктом, обе же с непрочитанным файлом compose,
    две среды, где защищён сам продукт: файл прочитан и нет)."""
    product = yard / "www/proda"
    for folder in ("srv/shop-data/postgres", "conf/shop-etc/env", "conf/shop-etc/keys", "log", "vault", "store", "shop", "own", "www/proda"):
        (yard / folder).mkdir(parents=True)
    for name, text in guard_protected_cases._files(yard).items():
        (yard / name).parent.mkdir(parents=True, exist_ok=True)
        (yard / name).write_text(text, encoding="utf-8")
    (product / "compose.yaml").write_text(
        "name: paylive\nservices: {db: {container_name: pay_main_pg}, web: {}, celery-worker: {}}\n"
        "volumes: {files: {name: pay_files}, old_files: {external: true}}\n", encoding="utf-8")
    (yard / "links").mkdir()
    (yard / "links/l").symlink_to(yard / "srv/shop-data")
    (yard / "live.json").write_text(json.dumps({"образы": {"app-api": f"sha256:{IMAGE:0<64}"}, "sha": TAG}), encoding="utf-8")
    pack = yard / "work/harness/vozmozhnosti/проба"
    pack.mkdir(parents=True)
    (pack / ".установлено").write_text("", encoding="utf-8")
    (pack / "запреты.list").write_text("(?:^|[;&|(]\\s*)eas submit\\b\tвыкладка в магазин без владельца\n", encoding="utf-8")
    (yard / "install.conf").write_text(
        f'LOG_DIR="{yard}/log"\nAUTONOMY="semi"\nPROJECT_DIR="{yard}/work"\nSECRETS_DIR="{yard}/vault"\nBACKUP_DIR="{yard}/store"\n',
        encoding="utf-8")
    keys = (f'PRODUCT_DIR="proda"\nPRODUCT_ALIASES="shopfront"\nPRODUCT_PATH="{product}"\nDEPLOY_LIVE_FILE="{yard}/live.json"\n'
            f'PROTECTED_PATHS="{yard}/srv/shop-data {yard}/conf/shop-etc"\n')
    env = {name: value for name, value in os.environ.items() if not name.startswith(("COMPOSE_", "DOCKER_"))}
    env |= {"HARNESS_INSTALL_CONF": str(yard / "install.conf"), "HARNESS_GUARD_NOLOG": "1", "HOME": str(yard),
            "SHOP_DATA": f"{yard}/srv/shop-data", "TMPDIR": "/tmp"}
    envs = []
    # Файл compose есть, а прочесть его нельзя: оборванная ссылка.
    (yard / "hidden/proda").mkdir(parents=True)
    (yard / "hidden/proda/compose.yaml").symlink_to("net.yaml")
    own = 'PROTECTED_PROJECTS="paylive"\n'
    hidden, shop = keys.replace(f'PRODUCT_PATH="{product}"', f'PRODUCT_PATH="{yard}/hidden/proda"'), 'PROTECTED_PROJECTS="shop"\n'
    for name, text in (("strict", keys + shop), ("product", keys), ("hidden-strict", hidden + shop), ("hidden", hidden),
                       ("guarded", keys + own), ("hidden-guarded", hidden + own)):
        (yard / f"{name}.conf").write_text(text, encoding="utf-8")
        envs.append(env | {"HARNESS_CONF": str(yard / f"{name}.conf")})
    return product, *envs


def _cpu_by_sight(guard, text: str, limit: float) -> float:
    """Секунды процессора на суд по словам — меньшие из пяти попыток, до первой в пределе: сосед по ядру растягивает
    и время процессора, а медленный разбор медлен каждый раз. Текст попытки свой, чтобы не ответил кэш."""
    spent = []
    while len(spent) < 5 and min(spent, default=limit) >= limit:
        own = text + "\n" * len(spent)
        started = time.process_time()
        guard._необратимое_на_вид(own)
        spent.append(time.process_time() - started)
    return min(spent)


def check(guard, cases: list, volume_cases, push_cases, only: str = "") -> tuple[int, int]:
    """(падений, случаев). Таблица и две функции, собирающие таблицы, — из test_guard_bash.py; `only` — судить лишь команды с этим текстом."""
    bad = total = 0

    def report(ok: bool, name: str) -> None:
        nonlocal bad, total
        total, bad = total + 1, bad + (not ok)
        print(f"  {'ок ' if ok else 'ПЛОХО'} запасной суд: {name}")

    def judged(command: str, helper: bool = False) -> tuple[int, str]:
        """Вердикт через вход хука; срок и падение подменяет вызывающий."""
        call = {"tool_name": "Bash", "tool_input": {"command": command}, "agent_id": "p" if helper else "", "cwd": os.getcwd()}
        guard.ПРОВЕРЯЕМАЯ = ""
        with mock.patch.object(sys, "stdin", io.StringIO(json.dumps(call))), contextlib.redirect_stderr(io.StringIO()) as said:
            code = guard.main()
        return code, said.getvalue().partition("\n\n")[2]

    conditions = {"срок 0": lambda: mock.patch.object(guard, "_взвести_срок", mock.Mock(side_effect=guard.СрокВышел)),
                  "суд упал": lambda: mock.patch.object(guard, "check", mock.Mock(side_effect=RuntimeError("проба")))}
    before, here = (guard.ПОМОЩНИК, guard.МЕСТО_СЕССИИ, guard.СЕССИЯ), os.getcwd()
    # Не /tmp: там удаление свободно, и часть отказов не случилась бы.
    # Помощник стенда идёт всегда: прибор спросил бы о них живую машину. Без строки о нём правило молчит.
    with (tempfile.TemporaryDirectory(prefix="проба-запаса-", dir="/dev/shm") as raw, mock.patch.object(guard, "СРОК_СУДА_СЕК", 100_000),
          mock.patch.object(guard, "probe_shift_helpers", lambda: {"running": 1, "hung": 0, "rows": [("помощник", "", 0, 1, "стенд")]}),
          tempfile.TemporaryDirectory(prefix="tmux-zapas-", dir="/tmp") as nest, socket.socket(socket.AF_UNIX) as server):
        server.bind(f"{nest}/default")
        server.listen(1)
        yard = pathlib.Path(os.path.realpath(raw))
        product, strict, declared, hidden_strict, hidden, guarded, hidden_guarded = _yard(yard)
        why = "HARNESS_DATA_DELETE_WHY='слово'"
        tables = [*cases, *volume_cases(why, product), *push_cases(why, "git push -f")]
        listed = [text for text in commands(yard, product, tables, nest) if only in text]
        deletions = [row[-1] for row in guard_value_cases.deletion(f"{yard}/srv/shop-data") if only in row[-1]]
        # Стирающие слова и docker рядом: прочие правила от файла compose не зависят.
        erasing = [text for text in listed if "docker" in text and guard._LIVE_AT_SIGHT.search(text)]

        def judge_share(share: int) -> tuple[dict, dict, int]:
            """(пропущено по признаку, прошло по условию, отказов) у каждой WORKERS-й команды, начиная с `share`."""
            # Строгий режим судит docker строже и заслоняет прочие правила: отменённые в нём команды судятся ещё раз без него.
            again: list[str] = []
            own = [texts[share::guard_forks.WORKERS] for texts in (listed, deletions, erasing)]
            runs = [("строгий режим", strict, False, own[0]), ("назван продукт", declared, False, again), ("помощник", declared, True, own[1]),
                    ("файл не прочитан, строгий", hidden_strict, False, own[2]), ("файл не прочитан", hidden, False, own[2])]
            skipped, missed, denied = dict.fromkeys((sign for sign, _ in NOT_JUDGED), 0), dict.fromkeys(conditions, 0), 0
            for name, env, helper, texts in runs:
                with mock.patch.dict(os.environ, env, clear=True):
                    for command in texts:
                        code, said = judged(command, helper)
                        if env is strict and code == 2 and ("docker" in command or guard_protected_cases.SIGN in said):
                            again.append(command)
                        sign = next((sign for sign, _ in NOT_JUDGED if f"\n{sign}" in f"\n{said}"), None)
                        if sign:
                            skipped[sign] += 1
                        if code != 2 or sign:
                            continue
                        denied += 1
                        for condition, broken in conditions.items():
                            with broken():
                                passed = judged(command, helper)[0] != 2
                            missed[condition] += passed
                            if passed:
                                print(f"  ПЛОХО {condition}, {name}: прошло {command.replace(str(yard), '@Y@')[:140]!r} — {said.splitlines()[0][:60]}")
            return skipped, missed, denied

        skipped, missed, denied = dict.fromkeys((sign for sign, _ in NOT_JUDGED), 0), dict.fromkeys(conditions, 0), 0
        try:
            os.chdir(yard)
            for answer in guard_forks.spread([functools.partial(judge_share, share) for share in range(guard_forks.WORKERS)]):
                if answer is None:
                    report(False, "доля команд не досужена")
                    continue
                for counted, part in zip((skipped, missed), answer):
                    for sign, number in part.items():
                        counted[sign] += number
                denied += answer[2]
            for condition in conditions:
                report(not missed[condition], f"{condition}: прошло {missed[condition]} из {denied} необратимых")
            if only:
                return bad, total
            report(denied > 900, f"необратимых команд найдено разбором таблиц: {denied}")
            for sign, why in NOT_JUDGED:
                report(skipped[sign] > 0, f"намеренно не судится, случаев {skipped[sign]}: {sign.strip('«» ')} — {why}")
            with mock.patch.dict(os.environ, declared, clear=True):
                for command in (text.replace("@ETALON@", guard._ПУТЬ_ЭТАЛОНА) for text in HARMLESS):
                    codes = [judged(command)[0]]
                    for broken in conditions.values():
                        with broken():
                            codes.append(judged(command)[0])
                    report(codes == [0, 0, 0], f"обычная работа проходит везде, вышло {codes}: {command[:80]!r}")
            hidden_rows, guarded_rows = ((2, HIDDEN_ERASES), (0, HIDDEN_FREE)), ((2, GUARDED_CHANGES), (0, GUARDED_FREE))
            for name, env, rows in (("файл не прочитан, строгий", hidden_strict, hidden_rows), ("файл не прочитан, назван продукт", hidden, hidden_rows),
                                    ("защищён сам продукт", guarded, guarded_rows), ("файл не прочитан, защищён сам продукт", hidden_guarded, guarded_rows)):
                with mock.patch.dict(os.environ, env, clear=True):
                    for want, texts in rows:
                        for command in texts:
                            codes = [judged(command)[0]]
                            with conditions["срок 0"]():
                                codes.append(judged(command)[0])
                            report(codes == [want, want], f"{name}: ждали {want}, вышло {codes}: {command[:80]!r}")
            with mock.patch.dict(os.environ, hidden, clear=True):
                spent = _cpu_by_sight(guard, ("docker rm -f x-stand-1 " * 5000)[:100_000] + "$x", 4)
                report(spent < 4, f"файл не прочитан, 100 КБ целей по словам: {spent:.2f} с процессора")
            with mock.patch.dict(os.environ, strict, clear=True):
                for piece in (text.replace("@ETALON@", guard._ПУТЬ_ЭТАЛОНА) for text in LONG):
                    text = (piece * (100_000 // len(piece) + 1))[:100_000]
                    spent = _cpu_by_sight(guard, text, 4)
                    report(spent < 4, f"100 КБ из {piece!r} по словам: {spent:.2f} с процессора")
        finally:
            os.chdir(here)
            guard.ПОМОЩНИК, guard.МЕСТО_СЕССИИ, guard.СЕССИЯ = before
            guard.ПРОПУЩЕНО_КНОПКОЙ.clear()
    return bad, total
