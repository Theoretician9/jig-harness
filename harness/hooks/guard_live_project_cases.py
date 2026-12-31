"""Случаи test_guard_bash.py: живой проект продукта — контейнеры, файлы, тома и строки базы.

Команды судятся текстом и не исполняются.
"""
import contextlib
import io
import os
import pathlib
import signal
import socket
import tempfile
import time
from unittest import mock


def _images_by_selection() -> list[tuple[int, str, str]]:
    """Образы выборкой: среди них живой и тот, на который вернётся откат. Первые три — из письма копии."""
    bad = (
        "docker rmi -f $(docker images -q)", "docker rmi -f $(docker images -q app)", "docker images -q | xargs docker rmi -f", "docker images | awk '{print $3}' | xargs -r docker rmi", "I=$(docker images -q); docker rmi $I",
        "for i in $(docker image ls -q); do docker rmi $i; done", "docker image rm $(docker images -aq)", "sudo docker rmi `docker images -q`", "docker rmi -f $(docker --context x images -q)")
    good = ("docker rmi mine/x:1", "docker rmi $(docker images -f dangling=true -q)", "docker images -qf dangling=true | xargs docker rmi", "docker images -q | head", "docker images; docker rmi mine/x:1")
    return [*((2, "Снос образов выборкой", text) for text in bad), *((0, "", text) for text in good)]


def _nested_environment(product: pathlib.Path, removes: str) -> list[tuple[int, str, str]]:
    """Окружение звена достаётся и оболочке, которую оно запускает."""
    bad = (
        "COMPOSE_PROJECT_NAME=paylive bash -c 'docker compose down'", "env COMPOSE_PROJECT_NAME=paylive sh -c 'docker compose rm -sf db'",
        f"COMPOSE_FILE={product}/compose.yaml bash -c 'docker compose down'", "COMPOSE_PROJECT_NAME=paylive bash -c \"bash -c 'docker compose down'\"",
        f"COMPOSE_PROJECT_NAME=stand-x true; cd {product} && bash -c 'docker compose down'")
    good = ("COMPOSE_PROJECT_NAME=stand-x bash -c 'docker compose down'", "COMPOSE_PROJECT_NAME=paylive bash -c 'docker compose ps'",
            "COMPOSE_PROJECT_NAME=paylive docker compose ps; bash -c 'docker compose down'")
    return [*((2, removes, text) for text in bad), *((0, "", text) for text in good)]


def _product_mounts(product: pathlib.Path, erases: str) -> list[tuple[int, str, str]]:
    """Каталог продукта отдан чужому контейнеру: стирать в нём можно всё, кроме данных."""
    run = "docker run --rm -v"
    bad = (
        f"{run} {product}:/x alpine rm -rf /x/data", f"{run} {product}:/x alpine sh -c 'rm -rf /x/data/pg'", f"{run} {product}:/x alpine rm -rf /x", f"{run} {product}:/x alpine sh -c 'rm -rf /x/*'",
        f"{run} {product.parent}:/x alpine rm -rf /x/{product.name}/data", f"{run} {product.parent}:/x alpine rm -rf /x/{product.name}", f"{run} {product}:/x -w /x alpine rm -rf data",
        f"docker run --rm --mount type=bind,source={product},target=/x alpine find /x/data -delete", f"cd {product} && {run} .:/x alpine rm -rf /x/data", f'cd {product} && {run} "$PWD:/x" alpine rm -rf /x/data',
        f"{run} {product}:/x alpine find /x -delete", f"{run} {product}:/x/y alpine rm -rf /x",
        # Отбор по имени извиняет лишь сам обход, и только если имя данных не называет.
        f"{run} {product}:/x alpine sh -c 'find /x -name \"*.pyc\" -delete; rm -rf /x'", f"{run} {product}:/x alpine find /x/data -name '*.wal' -delete",
        f"{run} {product}:/x alpine find /x -name data -exec rm -rf {{}} +", f"{run} {product}:/x alpine find /x -name '*' -delete", f"docker create -v {product}:/x alpine rm -rf /x/data")
    good = (
        f"{run} {product}:/x:ro alpine rm -rf /x/data", f"{run} {product}:/x alpine ls /x/data", f"{run} {product}:/x node rm -rf /x/node_modules /x/dist", f"{run} {product}:/x node sh -c 'rm -rf /x/dist/*'",
        f"{run} {product}:/x alpine find /x -name '*.pyc' -delete", f"{run} {product}:/x alpine rm -rf /tmp/y", f"{run} {product}:/x node sh -c 'rm -rf $TMP'", f"{run} {product}:/x node rm -rf dist", f"{run} {product}:/x node npm ci", f"{run} /srv/other:/x alpine rm -rf /x/data1")
    return [*((2, erases, text) for text in bad), *((0, "", text) for text in good)]


def _named_env_files(product: pathlib.Path, removes: str) -> list[tuple[int, str, str]]:
    """Имя проекта — в файле, который команда назвала: сторож его читает. live.env называет живой проект, stand.env — стенд."""
    live, stand = product / "conf/live.env", product / "conf/stand.env"
    bad = (
        f". {live} && docker compose down", f"set -a; source {live}; set +a; docker compose down", f"export $(cat {live}); docker compose down", f"env $(cat {live}) docker compose down",
        f"export $(grep -v '^#' {live} | xargs); docker compose rm -sf db", f"docker compose --env-file {live} down", f"COMPOSE_ENV_FILES={live} docker compose down", f"cd {product}/conf && . ./live.env && cd / && docker compose down",
        f"P={product}; . $P/conf/live.env; docker compose down", f"export COMPOSE_ENV_FILES={live}; docker compose down", f"export $(sed 's/#.*//' {live}); docker compose down")
    good = (f". {stand} && docker compose down", f"docker compose --env-file {stand} down", ". ./net-takogo.env && docker compose down", f". {live} && docker compose -p stand-x down", f". {live} && docker compose ps")
    return [*((2, removes, text) for text in bad), *((0, "", text) for text in good)]


def cases(product: pathlib.Path) -> list[tuple[int, str, str]]:
    """(код, примета отказа, команда) по четырём правилам: у каждого плохие случаи и соседние хорошие."""
    removes, erases, wipes = "сносит контейнеры живого проекта", "стирает файлы живого проекта", "стирает строки базы живого проекта"
    psql = "docker exec proda-db-1 psql -U app"
    return [
        # 1. Снос контейнеров.
        *((2, removes, command) for command in (
            "docker compose -p proda down", "docker compose -p proda rm -f web", "docker compose --project-name=proda kill",
            "docker-compose -p proda down --remove-orphans", "COMPOSE_PROJECT_NAME=proda docker compose down",
            "export COMPOSE_PROJECT_NAME=proda; docker compose down", f"cd {product} && docker compose down",
            f"cd {product} && docker compose -f $NEIZV down", f'cd {product} && docker compose -f "$(pwd)" down',
            f"docker compose -f {product}/compose.yaml down", 'bash -c "docker compose -p proda down"',
            "echo $(docker compose -p proda down)", "docker rm -f proda-db-1", "docker rm proda_db_1", "docker kill proda-db-1",
            "docker container rm -f x proda-db-1", "docker --context prod rm -f proda-db-1", "sudo docker kill -s KILL proda-db-1",
            "for c in x proda-db-1; do docker rm -f $c; done", "docker rm -f proda-celery-worker-1",
            # Имена из файла compose продукта: проект, контейнер.
            "docker rm -f pay_main_pg", "docker compose -p paylive down", "docker rm -f paylive-db-1",
            "docker compose -pproda down",
            # Снос по списку.
            "docker rm -f $(docker compose -p proda ps -q)", "docker compose -p proda ps -q | xargs docker rm -f",
            "docker ps -a | grep pay_main_pg | cut -c1-12 | xargs docker rm -f",
            "docker rm -f $(docker ps -aqf name=main_p)", "docker ps -aqf name=da-db | xargs docker rm -f", "printf 'proda-db-1\\n' | xargs docker rm -f",
            "docker rm -f `docker ps -aq`", "docker ps -q | xargs -r docker kill", 'docker rm -f "$(docker ps --all --quiet)"',
            # Сигнал, который завершает процесс, и перечитывание рядом со сносом.
            "docker kill --signal=TERM proda-db-1", "docker kill -s HUP proda-web-1; docker kill proda-db-1",
            "docker kill -s HUP -s KILL proda-db-1", "docker compose -p proda kill -s KILL web")),
        (2, removes, "docker kill -s HUP -s KILL $(docker ps -q --filter name=proda)"),
        *((0, "", command) for command in (
            "docker compose -p proda-stand down", "docker compose -p other kill",
            f"docker compose -p proda-stand -f {product}/compose.yaml down",
            "docker compose down", "docker compose -p proda stop", "docker compose -p proda start", "docker compose -p proda logs db",
            "docker compose -p proda ps", "docker compose -p proda down --help", "docker rm -f proda-stand-db-1", "docker kill other-db-1",
            "docker rm -f proda-pg", "docker stop proda-db-1", "docker start proda-db-1", "docker logs proda-db-1",
            "echo 'docker compose -p proda down'", "git commit -m 'docker rm -f proda-db-1 — нельзя' --dry-run",
            "docker kill -s HUP proda-web-1", "docker kill --signal=SIGHUP proda-web-1", "docker kill --signal usr1 proda-web-1",
            "docker kill -sUSR2 proda-web-1", "docker container kill -s 1 proda-web-1", "docker compose -p proda kill -s HUP web",
            "docker kill -s HUP $(docker compose -p proda ps -q web)", "docker kill -s HUP $(docker ps -q --filter name=proda-web)",
            "docker stop $(docker compose -p proda ps -q)", "docker rm -f $(docker compose -p proda-stand ps -q)",
            "docker rm -f $(docker ps -aq --filter name=other)", "docker rm -f $(docker ps -aqf name=^main_p)", "docker ps -aq --filter status=exited | xargs docker rm",
            "docker ps -a | grep other | xargs docker rm -f", "grep -rn 'docker rm -f $(docker ps -aq)' docs", "docker ps -aq; docker rm -f other-db-1",
            "cat > x.md <<'E'\ndocker compose -p proda down\nE")),
        # Каталог проекта назвала обёртка.
        *((2, removes, f"{wrapper} docker compose down") for wrapper in (
            f"env -C {product}", f"env --chdir={product}", f"sudo -D {product}", f"systemd-run --working-directory={product}", f"cd {product.parent} && env -C {product.name}")),
        *((0, "", command) for command in ("env -C /srv/other docker compose down", f"env -C {product} docker compose ps", f"env -C {product} docker compose -p stand-x down")),
        *_nested_environment(product, removes), *_product_mounts(product, erases), *_named_env_files(product, removes),
        *_images_by_selection(),
        # 2. Файлы внутри контейнера.
        *((2, erases, command) for command in (
            "docker exec proda-db-1 rm -rf /var/lib/postgresql/x", "docker exec -u root -it proda-db-1 rm -f /app/x",
            "docker exec proda-db-1 sh -c 'cd /var/lib && rm -rf postgresql'", "docker exec proda-db-1 sh -c 'rm -rf /tmp/../var'",
            "docker exec proda-db-1 find /var/lib -name '*.sql' -delete", "docker exec proda-db-1 truncate -s 0 /app/x",
            "docker exec proda-db-1 sh -c 'rm -rf /app' --help", "docker exec proda-db-1 find / -name x -delete",
            "docker exec proda-db-1 sh -c 'ls /app | xargs rm'", "docker exec -i proda-db-1 sh <<'E'\nrm -rf /app\nE",
            "echo 'rm -rf /app' | docker exec -i proda-db-1 bash", "docker compose -p proda exec -T db rm -rf /app",
            "docker container exec proda-db-1 timeout 5 rm -rf /app", 'bash -c "docker exec proda-db-1 rm -rf /app"',
            "docker exec proda-db-1 su - postgres -c 'rm -rf /var/lib/postgresql/x'", "docker exec -w/app proda-db-1 rm -rf dist")),
        # Переменной в одинарных кавычках значение даёт контейнер: в образе postgres PGDATA — каталог базы.
        *((2, erases, command) for command in (
            "docker exec proda-db-1 sh -c 'rm -rf $PGDATA'", "docker compose -p proda exec db sh -c 'rm -rf $PGDATA'",
            "docker compose -p proda run --rm db sh -c 'rm -rf $PGDATA'", "docker exec proda-db-1 sh -c 'shred $PGDATA'",
            "docker exec proda-db-1 sh -c 'D=$PGDATA; rm -rf $D'", "docker run --rm --volumes-from proda-db-1 alpine sh -c 'rm -rf $PGDATA'",
            "echo $(docker exec proda-db-1 sh -c 'rm -rf $PGDATA')", f"cd {product} && docker compose exec db sh -c 'rm -rf $PGDATA'",
            f"docker compose --project-directory {product} exec db sh -c 'rm -rf $PGDATA'",
            # И сам контейнер назван не словом.
            "docker exec $(docker ps -qf name=pay_main_pg) sh -c 'rm -rf $PGDATA'", "C=$(docker compose -p proda ps -q db); docker exec $C sh -c 'rm -rf $PGDATA'",
            "docker ps -qf name=pay_main_pg | xargs -I@ docker exec @ sh -c 'rm -rf $PGDATA'", "docker exec 3f2a1b9c77de sh -c 'rm -rf $PGDATA'",
            "docker compose -p $(cat p) exec db sh -c 'rm -rf $PGDATA'")),
        *((0, "", command) for command in (
            "docker exec proda-db-1 rm -f /tmp/x.sql", "docker exec proda-db-1 sh -c 'cd /tmp && rm -f x.sql'",
            "docker exec proda-db-1 truncate -s 0 /tmp/x", "docker exec proda-db-1 find /tmp -name x -exec rm {} \\;",
            "docker exec proda-db-1 ls /app", "docker exec proda-stand-db-1 rm -rf /app", "docker exec other-db-1 rm -rf /app",
            "docker exec proda-db-1 grep rm /app/x")),
        # 3. Тома проекта, смонтированные в посторонний контейнер.
        *((2, erases, command) for command in (
            "docker run --rm -v proda_pgdata:/d alpine rm -rf /d", "docker run --rm -v proda_pgdata:/d alpine sh -c 'rm -rf /d/*'",
            "docker run --rm --mount type=volume,source=proda_pgdata,target=/d alpine find /d -delete",
            "docker run --rm -w /d --volume=proda_pgdata:/d alpine sh -c 'rm -rf *'", "docker run --rm -v proda_pgdata:/d alpine rm -rf '/*'",
            "docker run --rm --volumes-from proda-db-1 alpine rm -rf /var/lib/postgresql/x",
            "docker run --rm --entrypoint rm -v proda_pgdata:/d alpine -rf /d",
            "docker run --rm -v pay_files:/d alpine rm -rf /d", "docker run --rm -v old_files:/d alpine rm -rf /d",
            f"docker run --rm -v {product}/data/pg:/d alpine rm -rf /d", f"cd {product} && docker run --rm -v ./data:/d alpine find /d -delete",
            f'cd {product} && docker run --rm -v "$PWD/data:/d" alpine rm -rf /d')),
        *((0, "", command) for command in (
            "docker run --rm -v proda_pgdata:/d:ro alpine rm -rf /d", "docker run --rm -v proda_pgdata:/d alpine ls /d",
            "docker run --rm -v proda_pgdata:/d alpine rm -rf /work", "docker run --rm -v proda-stand_pgdata:/d alpine rm -rf /d",
            "docker run --rm -v other_pgdata:/d alpine rm -rf /d",
            f"docker run --rm -v {product}:/app node sh -c 'rm -rf /app/dist'", f"docker run --rm -v {product}/data:/d:ro alpine rm -rf /d",
            f"docker run --rm -v {product}-stand/data:/d alpine rm -rf /d")),
        # 4. Строки базы.
        *((2, wipes, command) for command in (
            ". ./env; docker exec $C psql -c 'TRUNCATE users'", f"{psql} -c 'TRUNCATE users'", f"{psql} -c 'truncate table only users'", f"{psql} -c 'DELETE FROM users'",
            f"{psql} -c 'DELETE FROM a WHERE id=1; DELETE FROM b'", f"{psql} -c 'DELETE FROM a' -c 'SELECT 1 WHERE true'",
            f"{psql} -c 'DELETE FROM users -- where'", "docker exec proda-db-1 mysql -e'DELETE FROM users'",
            "docker exec proda-db-1 sh -c 'psql -c \"TRUNCATE users\"'", "echo 'TRUNCATE users' | docker exec -i proda-db-1 psql",
            "docker exec -i proda-db-1 psql <<'E'\nDELETE FROM users;\nE", "docker exec -i proda-db-1 psql <<< 'TRUNCATE users'",
            f"SQL='TRUNCATE users'; {psql} -c \"$SQL\"", "docker compose -p proda exec -T db psql -c 'TRUNCATE users'",
            f'bash -c "{psql} -c \\"DELETE FROM users\\""',
            "docker exec proda-db-1 su postgres -c \"psql -c 'TRUNCATE users'\"", "docker exec proda-db-1 gosu postgres psql -c 'TRUNCATE users'",
            "docker exec proda-db-1 runuser -u postgres -- psql -c 'TRUNCATE users'", f"{psql} -c 'TRUNCATE/**/users'",
            f"{psql} -c \"SELECT '--'; TRUNCATE users\"", f"{psql} --command='TRUNCATE users'",
            # Кавычка внутри строки E'…' и доллары: конец строки по одиночным кавычкам не найти.
            f"{psql} -c \"SELECT E'\\''; TRUNCATE users; SELECT 'a'\"", f"{psql} -c \"SELECT \\$\\$it's\\$\\$; TRUNCATE users; SELECT 'a'\"",
            f"{psql} -c \"DO \\$\\$ BEGIN EXECUTE 'TRUNCATE users'; END \\$\\$\"",
            # Контейнер назван не словом: выборка, переменная из неё, xargs, номер. Чей он, не видно.
            "docker exec $(docker ps -qf name=pay_main_pg) psql -c 'TRUNCATE users'", 'docker exec "$(docker ps -qf name=pay_main_pg)" psql -c "TRUNCATE users"',
            "docker exec `docker ps -qf name=pay_main_pg` psql -c 'TRUNCATE users'", "sudo docker exec -i $(docker ps -qf name=main_p) psql -c 'DELETE FROM users'",
            "C=$(docker ps -qf name=pay_main_pg); docker exec $C psql -c 'TRUNCATE users'", "docker exec \\\n $(docker ps -qf name=pay_main_pg) psql -c 'TRUNCATE users'",
            "bash -c \"docker exec $(docker ps -qf name=pay_main_pg) psql -c 'TRUNCATE users'\"", "env A=1 docker exec $(echo pay_main_pg) psql -c 'TRUNCATE users'",
            "docker ps -qf name=pay_main_pg | xargs -I@ docker exec @ psql -c 'TRUNCATE users'", "docker exec 3f2a1b9c77de psql -c 'TRUNCATE users'",
            "echo 'TRUNCATE users' | docker exec -i $(docker ps -qf name=pay_main_pg) psql", "docker compose -p $(cat p) exec -T db psql -c 'TRUNCATE users'")),
        *((2, wipes, command) for command in (f'{psql} -c "$(echo TRUNCATE users)"', f'{psql} -c "TRUNCATE $T"')),
        # Проект выборки назван окружением: у самого звена, раньше в команде или там, где его не прочесть.
        *((2, wipes, f"{before}docker exec {chosen} psql -c 'TRUNCATE users'") for before, chosen in (
            ("", "$(COMPOSE_PROJECT_NAME=paylive docker compose ps -q db)"), ("", f"$(COMPOSE_FILE={product}/compose.yaml docker compose ps -q db)"),
            ("", "`env COMPOSE_PROJECT_NAME=paylive docker-compose ps -q db | head -1`"), ("", "$(COMPOSE_PROJECT_NAME=$NEIZV docker compose ps -q db)"),
            ("", f"$(env -C {product} docker compose ps -q db)"), ("", "$(env -C $NEIZV docker compose ps -q db)"),
            ("P=paylive; ", "$(COMPOSE_PROJECT_NAME=$P docker compose ps -q db)"), ("C=$(COMPOSE_PROJECT_NAME=paylive docker compose ps -q db); ", "$C"),
            ("for P in paylive stand-x; do ", "$(COMPOSE_PROJECT_NAME=$P docker compose ps -q db)"),
            ("export COMPOSE_PROJECT_NAME=paylive; ", "$(docker compose ps -q db)"), (f"export COMPOSE_FILE={product}/compose.yaml; ", "$(docker compose ps -q db)"),
            ("set -a; COMPOSE_PROJECT_NAME=paylive; ", "$(docker compose ps -q db)"), ("declare -x COMPOSE_PROJECT_NAME=paylive; ", "$(docker compose ps -q db)"),
            ("read COMPOSE_PROJECT_NAME < p; export COMPOSE_PROJECT_NAME; ", "$(docker compose ps -q db)"), (". ./env; ", "$(docker compose ps -q db)"))),
        *((2, wipes, command) for command in (
            f"export COMPOSE_FILE={product}/compose.yaml; docker compose exec -T db psql -c 'TRUNCATE users'", ". ./env; docker compose exec -T db psql -c 'TRUNCATE users'",
            "docker compose -f $NEIZV exec -T db psql -c 'TRUNCATE users'", "COMPOSE_FILE=$(cat f) docker compose exec -T db psql -c 'TRUNCATE users'",
            ". ./env; bash -c \"docker exec \\$(docker compose ps -q db) psql -c 'TRUNCATE users'\"")),
        *((0, "", f"{before}docker exec {chosen} psql -c 'TRUNCATE users'") for before, chosen in (
            ("", "$(COMPOSE_PROJECT_NAME=stand-x docker compose ps -q db)"), ("", "$(docker compose ps -q db)"), ("", "$(env -C /srv docker compose ps -q db)"),
            ("P=stand-x; ", "$(COMPOSE_PROJECT_NAME=$P docker compose ps -q db)"), ("export COMPOSE_PROJECT_NAME=stand-x; ", "$(docker compose ps -q db)"),
            (". ./env; ", "$(docker compose -p stand-x ps -q db)"), ("unset COMPOSE_PROJECT_NAME; ", "$(docker compose ps -q db)"))),
        *((0, "", command) for command in ("docker exec other-db-1 sh -c 'rm -rf $PGDATA'", "docker exec proda-stand-db-1 sh -c 'rm -rf $PGDATA'",
                                           "docker exec proda-db-1 sh -c 'ls $PGDATA'", "docker exec proda-db-1 sh -c 'rm -rf /tmp/$X'",
                                           "docker exec proda-db-1 sh -c 'cd /tmp && rm -rf \"$D\"'", "docker exec $(docker ps -qf name=^other-db) sh -c 'rm -rf $PGDATA'",
                                           ". ./env; docker exec $(docker ps -qf name=^other-db) sh -c 'rm -rf $PGDATA'")),
        *((2, erases, command) for command in ("docker exec $(docker ps -qf name=pay_main_pg) rm -rf /var/lib/postgresql/x",
                                               "docker exec $(docker ps -q | head -1) sh -c 'rm -rf /app'")),
        *((0, "", command) for command in (
            "docker exec $(docker ps -qf name=pay_main_pg) psql -c 'SELECT 1'", "docker exec $(docker ps -qf name=pay_main_pg) rm -f /tmp/x.sql",
            "docker exec $(docker ps -qf name=^other-db) psql -c 'TRUNCATE users'", "docker exec $(docker ps -qf name=proda-stand) psql -c 'TRUNCATE users'",
            "C=$(docker ps -qf name=^other-db); docker exec $C psql -c 'TRUNCATE users'", "docker exec $(docker compose -p proda-stand ps -q db) psql -c 'TRUNCATE users'",
            "docker exec $(echo other-db-1) psql -c 'TRUNCATE users'", "docker logs $(docker ps -qf name=pay_main_pg)", "docker exec -it $(docker ps -qf name=pay_main_pg) ls /app")),
        *((0, "", command) for command in (
            f"{psql} -c 'DELETE FROM users WHERE id = 1'", f"{psql} -c 'DELETE FROM users\nWHERE id = 1'",
            f"{psql} -c \"SELECT date_trunc('day', now())\"",
            "docker exec proda-stand-db-1 psql -c 'TRUNCATE users'", "docker exec other-db-1 psql -c 'DELETE FROM users'",
            f"{psql} -c 'SELECT 1' && grep 'TRUNCATE users' x.sql", "docker exec proda-db-1 grep -r 'DELETE FROM users' /app",
            f"{psql} -c '-- TRUNCATE users\nSELECT 1'", f"{psql} -c '/* DELETE FROM users */ SELECT 1'",
            f"{psql} -c \"SELECT q FROM log WHERE q ILIKE '%truncate table%'\"")),
    ]


def _check_long_text(guard, compose_file: pathlib.Path, named: str, verdict, report) -> None:
    """Длинный худший вид файла, который не разобран: срок сторожа не выходит, имена не пропадают."""
    slow = False
    for name, piece in (("слово", "a"), ("слово из точек", "a."), ("name подряд", "name"), ("метки подряд", "name:!"), ("метки через пробел", "name: !a "),
                        ("якоря", ",&"), ("метка с адресом", ",!<"), ("пробелы", " "), ("пробелы после двоеточия", "a:" + " " * 4000), ("скобки", "a: { "),
                        ("путь", "a/"), ("include", "include: $ "), ("include строками", "\ninclude:"), ("переводы строк", "\n")):
        for size in (8, 128):
            compose_file.write_text(named + "x: [ " + piece * (size * 1024 // len(piece)) + "\n", encoding="utf-8")
            text = compose_file.read_text(encoding="utf-8")
            started = time.process_time()
            found = guard._read_compose(text)[0]
            spent = time.process_time() - started
            report(spent < 1 and "pay_main_pg" in found[2], f"неразобранный файл, {name}, {size} КБ: быстрее секунды")
            if spent >= 1:
                slow = True
                break       # восемь килобайт уже медленны: на 128 проба не кончилась бы
    for name, piece in (("слово", "a"), ("name подряд", "name")):
        compose_file.write_text(named + "x: [ " + piece * (120 * 1024 // len(piece)) + "\n", encoding="utf-8")
        report(not slow and [verdict(command) for command in ("docker rm -f pay_main_pg", "docker rm -f other-db-1")] == [2, 0],
               f"неразобранный файл, {name}, 120 КБ: отказ и пропуск")


def _check_interpolation(product: pathlib.Path, judged, env: dict, report) -> None:
    """Подстановку compose берёт из .env: с нею имена видны, и свой контейнер с простым именем свободен."""
    compose_file = product / "compose.yaml"
    (product / "parts").mkdir()
    (product / "parts/net.yaml").write_text("services: {db: {container_name: '${DB:-pay_main_pg}'}}\n", encoding="utf-8")
    whole = "name: paylive\n"
    for name, main, dotenv, want, commands in (
            ("include", whole + "include: ['${DIR}/net.yaml']\n", "DIR=parts\n", 2, ("docker rm -f pay_main_pg",)),
            ("include, своё", whole + "include: ['${DIR}/net.yaml']\n", "DIR=parts\n", 0, ("docker rm -f mine-db", "docker compose -p mine down")),
            ("include, умолчание", whole + "include: ['${PART:-parts}/net.yaml']\n", "", 0, ("docker rm -f mine-db",)),
            ("include, .env из .env", whole + "include: ['${DIR}/net.yaml']\n", "TOP=.\nDIR=${TOP}/parts\n", 0, ("docker rm -f mine-db",)),
            ("include, env_file", whole + "include: [{path: parts/net.yaml, env_file: db.env}]\n", "", 2, ("docker rm -f side_pg",)),
            ("include, project_directory", whole + "include: [{path: parts/top.yaml, project_directory: .}]\n", "", 2, ("docker rm -f pay_main_pg",)),
            ("include, project_directory, своё", whole + "include: [{path: parts/top.yaml, project_directory: .}]\n", "", 0, ("docker rm -f mine-db",)),
            ("extends", whole + "services: {db: {extends: {file: '${DIR}/net.yaml', service: db}}}\n", "DIR=parts\n", 0, ("docker rm -f mine-db",)),
            ("COMPOSE_FILE в подкаталоге", "services: {}\n", "COMPOSE_FILE=parts/main.yaml\n", 0, ("docker rm -f mine-db",)),
            ("container_name", whole + "services: {db: {container_name: '${DB}'}}\n", "DB=side_pg\n", 2, ("docker rm -f side_pg",)),
            ("container_name, обрыв", whole + "services: {db: {container_name: '${DB}'}}\nx: [\n", "DB=side_pg\n", 2, ("docker rm -f side_pg",)),
            ("имя проекта в container_name", whole + "services: {db: {container_name: '${COMPOSE_PROJECT_NAME}_pg'}}\n", "", 2, ("docker rm -f paylive_pg",)),
            ("том", whole + "volumes: {f: {name: '${V}'}}\n", "V=side_files\n", 2, ("docker run --rm -v side_files:/d alpine rm -rf /d",)),
            ("name", "name: '${P}'\n", "P=side\n", 2, ("docker compose -p side down", "docker rm -f side-db-1")),
            ("COMPOSE_PROJECT_NAME", "services: {}\n", "COMPOSE_PROJECT_NAME=side\n", 2, ("docker compose -p side down", "docker rm -f side-db-1"))):
        compose_file.write_text(main, encoding="utf-8")
        (product / ".env").write_text(dotenv, encoding="utf-8")
        (product / "db.env").write_text("DB=side_pg\n", encoding="utf-8")
        (product / "parts/main.yaml").write_text("include: [net.yaml]\n", encoding="utf-8")
        (product / "parts/top.yaml").write_text("include: [parts/net.yaml]\n", encoding="utf-8")
        # Переменная сессии не прячет имя и файл, с которыми проект поднял выкат.
        for command in commands:
            report(judged(command, env | {"DB": "session_pg", "P": "session", "DIR": "/net-takogo"})[0] == want, f"подстановка из .env, {name}: ждали {want}: {command}")
    compose_file.write_text(whole, encoding="utf-8")
    (product / ".env").write_text("", encoding="utf-8")
    (product / "compose.override.yaml").write_text("services: {db: {container_name: '${COMPOSE_PROJECT_NAME}_pg'}}\n", encoding="utf-8")
    report(judged("docker rm -f paylive_pg", env)[0] == 2, "подстановка, имя проекта из соседнего файла: ждали 2: docker rm -f paylive_pg")
    (product / "compose.override.yaml").unlink()
    compose_file.write_text(whole + "include: ['${DIR}/net.yaml']\n", encoding="utf-8")
    (product / ".env").write_text("", encoding="utf-8")
    report(judged("docker rm -f mine-db", env | {"DIR": "parts"})[0] == 0, "подстановка из окружения: свой контейнер свободен")
    got, said = judged("docker rm -f mine-db", env)
    report(got == 2 and f"{product}/.env" in said and "<имя>-stand" in said, "значения нет: отказ называет, что сделать")
    (product / ".env").unlink()


def _check_deploy_files(guard, yard: pathlib.Path, judged, env: dict, report) -> None:
    """Живой проект — тот, что поднимает выкат: файлы compose называют команды STACK_*_CMD, а без них — каталог продукта."""
    product = yard / "ship/proda"
    (product / "deploy").mkdir(parents=True)
    main, prod = "name: paylive\nservices: {web: {}}\n", "services: {db: {container_name: main_pg}}\n"
    wipes = ("docker rm -f main_pg", "docker exec main_pg psql -c 'TRUNCATE users'")
    free = ("docker rm -f other-db-1", "docker rm -f proda-stand-db-1", "docker compose -p mine down")
    release = "STACK_RELEASE_CMD='docker compose {} up -d'\n"
    shipx, own = ("docker compose -p shipx down", "docker rm -f shipx-db-1"), "name: shop-test\nservices: {db: {container_name: shop_test_pg}}\n"
    own_work = ("docker rm -f shop_test_pg", "docker exec shop_test_pg psql -c 'TRUNCATE users'", "docker compose -p shop-test down",
                "docker ps -aqf name=^shop-test | xargs docker rm -f")
    chosen = ("docker ps -aqf name=main_pg | xargs docker rm -f", 'docker rm -f $(docker ps -aqf "name=main_pg")', "echo main_pg | xargs docker rm -f",
              "docker rename main_pg old", "docker compose -p stand-x --project-name paylive down")
    for name, conf, files, blocked, passed in (
            ("ключей нет", "", {"compose.prod.yaml": prod}, wipes, free),
            ("выкат зовёт сценарий", "STACK_RELEASE_CMD='bash deploy/up.sh'\n", {"docker-compose.prod.yml": prod}, wipes, free),
            ("ключей нет, файл стенда", "", {"compose.stand.yaml": "name: proda-stand\nservices: {db: {container_name: proda-stand-pg}}\n"},
             (), ("docker rm -f proda-stand-pg", "docker compose -p proda-stand down", *free)),
            ("ключей нет, у стенда своё имя", "", {"compose.test.yaml": own}, (), (*own_work, *free)),
            ("ключей нет, имя живого", "", {"compose.prod.yaml": "name: paylive\n" + prod}, wipes, free),
            ("ключей нет, файл с другим именем подключён", "", {"compose.yaml": main + "include: [compose.db.yaml]\n", "compose.db.yaml": "name: shipx\n" + prod}, wipes, free),
            ("сценарий называет файл", "STACK_RELEASE_CMD='bash deploy/up.sh'\n", {"compose.prod.yaml": "name: shipx\n" + prod,
             "compose.test.yaml": own, "deploy/up.sh": "docker compose -f compose.prod.yaml up -d\n"}, (*wipes, *shipx), (*own_work, *free)),
            ("-p", release.format("-p shipx -f compose.prod.yaml"), {"compose.prod.yaml": prod}, (*wipes, *shipx), free),
            ("COMPOSE_PROJECT_NAME в команде", "STACK_UP_CMD='COMPOSE_PROJECT_NAME=shipx docker compose -f compose.prod.yaml up -d'\n",
             {"compose.prod.yaml": prod}, (*wipes, *shipx), free),
            ("имя проекта в --env-file", release.format("--env-file prod.env -f compose.prod.yaml"),
             {"compose.prod.yaml": prod, "prod.env": "COMPOSE_PROJECT_NAME=shipx\n"}, (*wipes, *shipx), free),
            ("--env-file, файла нет", release.format("--env-file prod.env"), {}, (*wipes, free[0]), free[1:2]),
            ("-f", release.format("-f compose.prod.yaml"), {"compose.prod.yaml": prod}, (*wipes, *chosen), free),
            ("-f, рядом чужой файл", release.format("-f compose.yaml"), {"compose.dev.yaml": prod}, (), (*wipes, *free)),
            ("-f вторым", release.format("-f compose.yaml --file=deploy/prod.yml"), {"deploy/prod.yml": prod}, wipes, free),
            ("-f через ключ", 'STACK_UP_CMD="docker compose -f ${PRODUCT_PATH}/deploy/prod.yml up -d"\n', {"deploy/prod.yml": prod}, wipes, free),
            ("-f от PRODUCT_REPO", f'PRODUCT_REPO="{product}/deploy"\n' + release.format("-f prod.yml"), {"deploy/prod.yml": prod}, wipes, free),
            ("cd", "STACK_UP_CMD='cd deploy && docker compose up -d'\n", {"deploy/compose.yaml": prod}, wipes, free),
            ("COMPOSE_FILE в команде", "STACK_UP_CMD='COMPOSE_FILE=compose.yaml:deploy/prod.yml docker compose up -d'\n", {"deploy/prod.yml": prod}, wipes, free),
            ("--env-file", release.format("--env-file prod.env -f compose.yaml"),
             {"compose.yaml": prod.replace("main_pg", "${DB}"), ".env": "DB=other-db-1\n", "prod.env": "DB=main_pg\n"}, wipes, free[1:]),
            ("проверка на стенде", release.format("") + "STACK_BUILD_CMD='docker compose -p stand-x -f compose.smoke.yaml build'\n",
             {"compose.smoke.yaml": prod}, (), (*wipes, *free)),
            ("смоук под своим именем", release.format("") + "STACK_SMOKE_CMD='docker compose -p shop-test -f compose.test.yaml run --rm t'\n",
             {"compose.test.yaml": own}, (), (*own_work, *free)),
            ("Makefile называет файл", "STACK_UP_CMD='make deploy'\n", {"compose.prod.yaml": "name: shipx\n" + prod,
             "Makefile": "deploy:\n\tdocker compose -f compose.prod.yaml up -d\n"}, (*wipes, *shipx), free),
            ("-f, файла нет", release.format("-f compose.prod.yaml"), {}, (*wipes, free[0]), free[1:2]),
            ("COMPOSE_FILE, файла нет", "", {".env": "COMPOSE_FILE=compose.yaml:gone.yaml\n"}, (*wipes, free[0]), free[1:2])):
        for path, text in {"compose.yaml": main, **files}.items():
            (product / path).write_text(text, encoding="utf-8")
        for mode, projects in (("", ""), (", строгий", 'PROTECTED_PROJECTS="proda"\n')):
            (yard / "ship.conf").write_text(f'PRODUCT_DIR="proda"\nPRODUCT_PATH="{product}"\n{projects}{conf}', encoding="utf-8")
            here = env | {"HARNESS_CONF": str(yard / "ship.conf")}
            for want, commands in ((2, blocked), (0, passed)):
                for command in (*commands, *(("docker stop main_pg",) if projects and want and blocked else ())):
                    got, said = judged(command, here)
                    report(got == want and (not want or "файла нет" not in name or "не прочитан" in said),
                           f"файлы выката, {name}{mode}: ждали {want}, вышло {got}: {command}")
        with mock.patch.dict(os.environ, here, clear=True):
            started = time.process_time()
            guard._deploy_files(str(product))
            report(time.process_time() - started < 0.05, f"файлы выката, {name}: ключи разобраны быстрее 50 мс")
            report(not blocked or guard._docker_at_sight(wipes[0]), f"файлы выката, {name}: снос виден и по словам")
        for path in {"compose.yaml": main, **files}:
            (product / path).unlink()
    # Отказ, который держится лишь на файле по маске, называет дорогу; прочим отказам она не нужна.
    (yard / "ship.conf").write_text(f'PRODUCT_DIR="proda"\nPRODUCT_PATH="{product}"\n', encoding="utf-8")
    here = env | {"HARNESS_CONF": str(yard / "ship.conf")}
    for name, files, command, road in (
            ("основной есть", {"compose.yaml": main, "compose.test.yaml": prod}, wipes[0], "впиши в него первой строкой name:"),
            ("основного нет", {"compose.prod.yaml": "name: shipx\n" + prod, "compose.test.yaml": own}, wipes[0], "Назови его в STACK_UP_CMD"),
            ("живой и без файла", {"compose.yaml": main, "compose.test.yaml": prod}, "docker compose -p proda down", "")):
        for path, text in files.items():
            (product / path).write_text(text, encoding="utf-8")
        got, said = judged(command, here)
        report(got == 2 and (road in said if road else "harness.conf\nне говорит" not in said), f"дорога для стенда, {name}: вышло {got}")
        for path in files:
            (product / path).unlink()


def _check_unusual_files(guard, yard: pathlib.Path, judged, env: dict, report) -> None:
    """Канал, устройство, гнездо и каталог на месте файла compose или .env не открываются: чтение канала ждёт вечно.

    У каждого суда свой предел: зависший сторож красит случай, а не вешает пробу."""
    product, side = yard / "www/proda", yard / "side"
    side.mkdir()
    (yard / "strict.conf").write_text(f'PRODUCT_PATH="{product}"\nPROTECTED_PROJECTS="proda"\n', encoding="utf-8")
    whole = "name: paylive\nservices: {db: {container_name: pay_main_pg}}\n"
    stranger, stand = "docker rm -f other-db-1", "docker rm -f proda-stand-db-1"
    own_wipe = "docker compose -p harness-sreda-proba-7 down -v"

    def closed(path: pathlib.Path) -> None:
        # Права 000 не мешают root: для него файл непрочитан, потому что не utf-8.
        path.write_bytes(b"DB=pay_main_pg\n" if os.geteuid() else b"\xff")
        path.chmod(0)

    def channel(path: pathlib.Path) -> None:
        os.mkfifo(path)

    def listener(path: pathlib.Path) -> None:
        with socket.socket(socket.AF_UNIX) as sock:
            os.chdir(path.parent)       # полный путь гнезда бывает длиннее предела
            sock.bind(path.name)

    def device(path: pathlib.Path) -> None:
        path.symlink_to("/dev/null")

    def regular_link(path: pathlib.Path) -> None:
        (path.parent / "real").write_text("services: {side: {container_name: side_pg}}\n", encoding="utf-8")
        path.symlink_to("real")

    include, extends = whole + "include: [part.yaml]\n", whole.replace("}}", "}, x: {extends: {file: part.yaml, service: x}}}")
    strict, usual = "strict.conf", "both.conf"
    before = signal.signal(signal.SIGALRM, guard._срок_вышел)
    for name, main, dotenv, place, make, conf, rows in (
            ("include, канал", include, "", product / "part.yaml", channel, usual, ((2, stranger), (2, "docker rm -f pay_main_pg"), (0, stand))),
            ("include, гнездо", include, "", product / "part.yaml", listener, usual, ((2, stranger),)),
            ("include, устройство", include, "", product / "part.yaml", device, usual, ((2, stranger),)),
            ("include, каталог", include, "", product / "part.yaml", pathlib.Path.mkdir, usual, ((2, stranger),)),
            ("include, ссылка на обычный", include, "", product / "part.yaml", regular_link, usual, ((2, "docker rm -f side_pg"), (0, stranger))),
            ("extends, канал", extends, "", product / "part.yaml", channel, usual, ((2, stranger),)),
            ("COMPOSE_FILE, канал", whole, "COMPOSE_FILE=compose.yaml:part.yaml\n", product / "part.yaml", channel, usual, ((2, stranger),)),
            ("сам файл, канал", None, "", product / "compose.yaml", channel, usual, ((2, stranger),)),
            (".env, канал", whole, None, product / ".env", channel, usual, ((2, stranger), (0, stand))),
            (".env, нет права чтения", whole.replace("pay_main_pg", "${DB}"), None, product / ".env", closed, usual,
             ((2, "docker rm -f pay_main_pg"), (2, "docker exec pay_main_pg psql -c 'TRUNCATE users'"), (2, stranger), (0, stand))),
            (".env, нет права чтения, строгий", whole.replace("pay_main_pg", "${DB}"), None, product / ".env", closed, strict,
             ((2, "docker rm -f pay_main_pg"), (2, "docker exec pay_main_pg psql -c 'TRUNCATE users'"), (0, stand))),
            (".env, каталог", whole, None, product / ".env", pathlib.Path.mkdir, usual, ((0, stranger), (2, "docker rm -f pay_main_pg"))),
            ("env_file у include, канал", whole + "include: [{path: ok.yaml, env_file: db.env}]\n", "", product / "db.env", channel, usual, ((2, stranger),)),
            ("снос томов, файл рядом, канал", whole, "", side / "compose.yaml", channel, usual, ((2, own_wipe),)),
            ("снос томов, .env рядом, канал", whole, "", side / ".env", channel, usual, ((2, own_wipe),)),
            ("строгий, файл рядом, канал", whole, "", side / "compose.yaml", channel, strict, ((2, "docker compose stop"),)),
            ("строгий, .env рядом, канал", whole, "", side / ".env", channel, strict, ((2, "docker compose stop"),)),
            ("строгий, --env-file, канал", whole, "", side / "x.env", channel, strict, ((2, "docker compose --env-file x.env stop"),))):
        (product / "ok.yaml").write_text("services: {}\n", encoding="utf-8")
        for path, text in ((product / "compose.yaml", main), (product / ".env", dotenv)):
            if text is not None:
                path.write_text(text, encoding="utf-8")
        place.unlink(missing_ok=True)       # остался от соседних случаев
        make(place)
        for want, command in rows:
            os.chdir(side)
            signal.setitimer(signal.ITIMER_REAL, 5)
            try:
                got, said = judged(command, env | {"HARNESS_CONF": str(yard / conf)})
            except guard.СрокВышел:
                got, said = "висит", ""
            finally:
                signal.setitimer(signal.ITIMER_REAL, 0)
            # Строгий режим имён файлов не печатает: в отказе только его правило.
            named = conf == strict or want == 0 or "pay_main_pg" in command or "side_pg" in command or str(place) in said
            report(got == want and named, f"необычный файл, {name}: ждали {want}, вышло {got}: {command}")
        for path in (place, product / "real", product / "compose.yaml", product / ".env"):
            if path.is_dir():
                path.rmdir()
            else:
                path.unlink(missing_ok=True)
    signal.signal(signal.SIGALRM, before)


def check(run, guard) -> tuple[int, int]:
    """Живой проект продукта (И-1): снос контейнеров, стирание файлов в контейнере и томе, строк базы — отказ.

    Команды docker только подаются сторожу. Отказ обязан нести примету своего правила: код 2 от чужого не в счёт.
    `run` и `guard` — запуск и модуль сторожа из test_guard_bash.py: там же подменяется копия под мутацию."""
    bad = total = 0

    def report(ok: bool, name: str) -> None:
        nonlocal bad, total
        total, bad = total + 1, bad + (not ok)
        print(f"  {'ок ' if ok else 'ПЛОХО'} живой проект: {name}")

    def judged(command: str, env: dict) -> tuple[int, str]:
        said = io.StringIO()
        with contextlib.redirect_stderr(said):
            return run(command, env=env), said.getvalue()

    here = os.getcwd()
    with tempfile.TemporaryDirectory(prefix="proba-live-") as raw_yard:
        yard = pathlib.Path(os.path.realpath(raw_yard))
        product = yard / "www" / "proda"
        product.mkdir(parents=True)
        (product / "conf").mkdir()
        for name, project in (("live", "paylive"), ("stand", "stand-x")):
            (product / f"conf/{name}.env").write_text(f"# имя проекта\nCOMPOSE_PROJECT_NAME={project}\n", encoding="utf-8")
        compose_file = product / "compose.yaml"
        compose_file.write_text(
            "name: paylive\nservices: {db: {container_name: pay_main_pg}, web: {container_name: '${WEB}', ports: !reset [], labels: !override {a: b}}, celery-worker: {}}\n"
            "volumes: {files: {name: pay_files}, old_files: {external: true}, cache: {}}\n", encoding="utf-8")
        (yard / "install.conf").write_text(f'LOG_DIR="{yard}"\nAUTONOMY="full"\n', encoding="utf-8")
        env = {name: value for name, value in os.environ.items() if not name.startswith(("COMPOSE_", "DOCKER_"))}
        env |= {"HARNESS_INSTALL_CONF": str(yard / "install.conf"), "HARNESS_GUARD_NOLOG": "1", "HOME": str(yard)}

        def with_conf(name: str, text: str) -> dict:
            (yard / name).write_text(text, encoding="utf-8")
            return env | {"HARNESS_CONF": str(yard / name)}

        declared = with_conf("both.conf", f'PRODUCT_DIR="proda"\nPRODUCT_PATH="{product}"\n')
        by_path = with_conf("path.conf", f'PRODUCT_PATH="{product}"\n')
        nobody = with_conf("none.conf", "# продукта нет\n")
        listed = cases(product)
        try:
            os.chdir(yard)
            for want, sign, command in listed:
                got, said = judged(command, declared)
                report(got == want and sign in said, f"ждали={want} получили={got}  {command[:110]!r}")
                if want and sign != "Снос образов выборкой":        # образы бережёт и машина без продукта
                    report(judged(command, nobody)[0] == 0, f"продукт не объявлен — молчит: {command[:90]!r}")
            for command in ("docker compose -p proda down", "docker kill proda-db-1"):
                report(judged(command, by_path)[0] == 2, f"назван только PRODUCT_PATH: {command}")
            os.chdir(product)
            report(judged("docker compose down", declared)[0] == 2, "docker compose down из каталога продукта")
            os.chdir(yard)
            # Кнопка на снос томов остаётся дверью: новое правило не закрывает то, что владелец открыл.
            with mock.patch.object(guard.слово_вл, "судить_кнопкой", lambda *_, **__: (True, "проба")):
                for command in ("docker compose -p proda down -v", "docker rm -fv proda-db-1"):
                    got, said = judged(f"HARNESS_DATA_DELETE_WHY='слово' {command}", declared)
                    report(got == 0, f"«Да» на снос томов проходит: {command} {said[:80]!r}")
            # Чужой вид файла compose не роняет сторожа: имена из harness.conf судятся, прочее docker свободно.
            for name, text in (("битый", "services: [a: {"), ("не тот вид", "services: 5\n"), ("список", "- a\n"),
                               ("служба числом", "services: {2024: {}, on: {}}\n"),
                               ("глубокая вложенность", "a: " + "[" * 3000), ("огромный", "services: {a: {}}\n" + "# x\n" * 100_000)):
                compose_file.write_text(text, encoding="utf-8")
                started = time.process_time()
                got = [judged(command, declared)[0] for command in ("docker rm -f proda-db-1", "docker rm -f proda-celery-worker-1")]
                report(got == [2, 0], f"файл compose {name}: отказ и пропуск, вышло {got}")
                report(time.process_time() - started < 2, f"файл compose {name}: суд двух команд быстрее двух секунд")
            # Файл с именами живого проекта, который не разобран: имена берутся из его текста, а не пропадают.
            named = "name: paylive\nservices:\n  db: {container_name: pay_main_pg}\n  web: {}\nvolumes:\n  files: {name: pay_files}\n"
            wiped = ("docker rm -f pay_main_pg", "docker rm -f paylive-db-1", "docker compose -p paylive down",
                     "docker run --rm -v pay_files:/d alpine rm -rf /d")
            foreign = ("docker rm -f other-db-1", "docker rm -f proda-stand-db-1", "docker compose -p proda-stand down")
            for name, raw in (("обрыв", named + "x: [\n"), ("не utf-8", named.encode() + b"# \xff\n"), ("длинный", named + "# x\n" * 40_000),
                              ("служба не словарь", named.replace("web: {}", "web: 5")), ("чужая метка", named.replace("{}", "!!python/none {}")),
                              ("неизвестная метка", named.replace("web: {}", "web: !future {ports: !x/y 1}")),
                              ("метка у имени", named.replace("name: pay", "name: !!str &n pay") + "x: [\n"),
                              ("ключ в кавычках", '{"name": "paylive", "services": {"db": {"container_name": "pay_main_pg"}}, "volumes": {"files": {"name": "pay_files"}}, x: [')):
                compose_file.write_bytes(raw if isinstance(raw, bytes) else raw.encode())
                for want, commands in ((2, wiped), (0, foreign)):
                    for command in commands:
                        report(judged(command, declared)[0] == want, f"файл compose, {name}: ждали {want}: {command}")
            # Имена живут и в файлах, которые compose подключает сам.
            part = named.replace("name: paylive\n", "")
            for name, main, linked in (("include", "name: paylive\ninclude: [part.yaml]\n", part),
                                       ("include словарём", "name: paylive\ninclude: [{path: [part.yaml]}]\n", part),
                                       ("extends", "name: paylive\nservices: {db: {extends: {file: part.yaml, service: db}}}\n", part),
                                       ("COMPOSE_FILE в .env", "services: {}\n", named), ("оборванный include", "name: paylive\ninclude: [part.yaml]\nx: [\n", part)):
                compose_file.write_text(main, encoding="utf-8")
                (product / "part.yaml").write_text(linked, encoding="utf-8")
                (product / ".env").write_text("COMPOSE_FILE=part.yaml\n" if ".env" in name else "", encoding="utf-8")
                for want, commands in ((2, wiped), (0, foreign)):
                    for command in commands:
                        report(judged(command, declared)[0] == want, f"подключённый файл, {name}: ждали {want}: {command}")
            (product / ".env").unlink()
            # Подключённый файл, которого по пути нет: что в нём, не видно, и чужой контейнер не доказан.
            for name, main in (("подстановка", "include: ['${DIR}/net.yaml']\n"), ("адрес", "include: ['https://u:tajna@git.example/x.git']\n"),
                               ("адрес словарём", "include: [{path: ['oci://reg.example/x']}]\n"), ("файла нет", "include: [net.yaml]\n"),
                               ("extends", "services: {db: {extends: {file: '${DIR}/net.yaml', service: db}}}\n"),
                               ("подстановка, обрыв", "include:\n  - ${DIR}/net.yaml\nx: [\n"),
                               ("адрес, обрыв", "include:\n\n  # общий\n- https://git.example/x.git\nx: [\n")):
                compose_file.write_text("name: paylive\n" + main, encoding="utf-8")
                for want, command in ((2, "docker rm -f pay_main_pg"), (0, "docker rm -f proda-stand-db-1"), (0, "docker rm -f stand-x-db-1")):
                    got, said = judged(command, declared)
                    report(got == want and "tajna" not in said and (not want or "не прочитан" in said),
                           f"подключённый файл не прочитан, {name}: ждали {want}: {command}")
            _check_interpolation(product, judged, declared, report)
            # Подстановка и адрес вне include непрочитанным файл не делают.
            compose_file.write_text("name: paylive\nservices:\n  a: {image: '${IMG}', environment: {URL: 'http://x/y.yaml'}}\nx: [\n", encoding="utf-8")
            report(judged("docker rm -f other-db-1", declared)[0] == 0, "подстановка и адрес вне include: чужой контейнер свободен")
            _check_long_text(guard, compose_file, named, lambda command: judged(command, declared)[0], report)
            compose_file.unlink()
            _check_deploy_files(guard, yard, judged, env, report)
            _check_unusual_files(guard, yard, judged, env, report)
            os.chdir(yard)
            compose_file.write_text(named, encoding="utf-8")
            # Файл есть, а прочесть его нельзя: чужой контейнер не доказан, свободен только назвавшийся стендом.
            compose_file.unlink()
            compose_file.symlink_to("net-takogo.yaml")
            for want, command in ((2, "docker rm -f pay_main_pg"), (2, "docker kill paylive-db-1"), (2, "docker compose -p paylive down"),
                                  (2, "docker run --rm -v pay_files:/d alpine rm -rf /d"), (2, "docker exec pay_main_pg rm -rf /app"),
                                  (0, "docker compose -p proda-stand down"), (0, "docker compose -p other logs"),
                                  (0, "docker run --rm -v proda-stand_x:/d alpine rm -rf /d"), (0, "docker rm -f harness-sreda-proba-7-db-1"), (0, "docker rm -f stand-x-db-1"),
                                  (0, "docker rm -f proda-stand-db-1"), (0, "docker stop other-db-1"), (0, "docker exec other-db-1 ls /")):
                got, said = judged(command, declared)
                report(got == want and (not want or "не прочитан" in said), f"файл compose не прочитан: ждали {want}: {command}")
            said = io.StringIO()
            with mock.patch.dict(os.environ, declared, clear=True), contextlib.redirect_stderr(said):
                got = guard._не_успел("docker rm -f pay_main_pg")
            report(got == 2 and str(compose_file) in said.getvalue(), "файл compose не прочитан, срок вышел: отказ называет путь")
            compose_file.unlink()
            compose_file.write_text(named, encoding="utf-8")
            for want, command in ((2, f"docker compose -f {yard}/b.yaml -f {product}/compose.yaml down"),
                                  (2, f"docker compose --project-directory {yard} -f {product}/compose.yaml down"),
                                  (0, f"docker compose -p proda-stand -f {yard}/b.yaml -f {product}/compose.yaml down"),
                                  (0, f"docker compose -f {yard}/a.yaml -f {yard}/b.yaml down")):
                report(judged(command, declared)[0] == want, f"несколько файлов, ждали {want}: {command.replace(str(yard), '')}")
            compose_file.write_text("name: ${P:-shop}\n", encoding="utf-8")
            report(judged("docker compose -p p-shop down", declared)[0] == 0, "имя проекта с подстановкой не раскрывается")
            # Сторож упал или не успел: те же команды судятся предразбором и по словам.
            with mock.patch.dict(os.environ, declared, clear=True):
                report(guard.необратимое_в("docker compose -p proda down"), "предразбор упавшего сторожа видит снос")
                for want, command in ((True, "docker kill proda-db-1"), (True, "docker exec proda-db-1 psql -c 'DELETE FROM users'"),
                                      (False, "docker compose -p proda ps"), (False, "docker kill other-db-1"),
                                      (False, "docker rm -f myproda2-db-1"),
                                      (True, "docker compose -pproda down")):
                    report(guard._docker_at_sight(command) == want, f"по словам, ждали {want}: {command}")
        finally:
            os.chdir(here)
    return bad, total
