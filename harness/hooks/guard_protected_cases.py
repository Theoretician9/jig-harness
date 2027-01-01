"""Случаи test_guard_bash.py: строгий режим PROTECTED_PROJECTS — боевой проект docker только смотрят.

Команды судятся текстом и не исполняются. Случаи копии — в guard_protected_corpus.yaml, свои — ниже.
"""
import contextlib
import io
import os
import pathlib
import statistics
import tempfile
import time
from unittest import mock

import yaml

SIGN = "PROTECTED_PROJECTS"


def _files(yard: pathlib.Path) -> dict[str, str]:
    """Файлы стенда: боевой compose, свои compose с боевыми путями внутри, env-файлы."""
    data, etc = yard / "srv/shop-data", yard / "conf/shop-etc"
    required = "name: ${PROJECT:?}\nservices: {}\n"
    bad = {
        "short": f"services: {{x: {{volumes: ['{data}:/x']}}}}",
        "long": "services: {x: {volumes: [{type: bind, source: ../srv/shop-data, target: /x}]}}",
        "driver": f"volumes: {{v: {{driver_opts: {{type: none, o: bind, device: '{data}'}}}}}}",
        "secret": f"secrets: {{s: {{file: '{etc}/keys/kek'}}}}", "envfile": f"services: {{x: {{env_file: '{etc}/env/api.env'}}}}",
        "privileged": "services: {x: {privileged: true}}", "pid": "services: {x: {pid: host}}",
        "from": "services: {x: {volumes_from: ['container:shop-postgres-1']}}", "include": "include: [other.yaml]",
        "extends": "services: {x: {extends: {file: o.yaml, service: y}}}", "network": "networks: {n: {external: true, name: shop}}",
        "volume": "volumes: {v: {external: true, name: shop_pg}}", "strange": "services: [x, y]"}
    return {
        "live/compose.yaml": "name: shop\nservices: {}\n", "live/default.yaml": "name: ${PROJECT:-shop}\nservices: {}\n",
        "live/required.yaml": required, "required/compose.yaml": required, "live/site.env": "PROJECT=shop\n",
        "live/unnamed.yaml": "services: {}\n", "live/names.env": "COMPOSE_PROJECT_NAME=shop\n",
        "dotenv/compose.yaml": "services: {}\n", "dotenv/.env": "COMPOSE_PROJECT_NAME=shop\n",
        "own/compose.yaml": "name: mine\nservices: {x: {volumes: !override ['./x:/x', 'cache:/c'], ports: !reset [], env_file: .env}}\nvolumes: {cache: {}}\n",
        "own/from.yaml": "name: mine\nservices: {x: {volumes_from: ['container:main_pg']}}\n",
        "live/root-live.env": f"ROOT={yard}/srv\n", "live/root-empty.env": "ROOT=\n", "live/root-stand.env": f"ROOT='{yard}/stand'  # свой\n",
        "live/volumes.yaml": "x-a: &a\n  volumes:\n    - {type: bind, source: '${ROOT}/shop-data/postgres', target: /x}\n"
                             "services:\n  postgres:\n    <<: *a\n",
        "product/compose.yaml": "name: shop\nservices: {db: {container_name: main_pg}}\n",
        **{f"bad/{name}.yaml": f"name: mine\n{text}\n" for name, text in bad.items()},
        "work/scripts/deploy_guard.py": "import sys\nsys.exit(0)\n"}      # ворота выката: «свободно»


def own_cases(yard: str) -> list[tuple[int, str]]:
    """(код, команда): рабочие команды, которые строгий режим не вправе остановить, и обходы, которые обязан."""
    data = f"{yard}/srv/shop-data"
    return [
        *((0, command) for command in (
            # Смотреть боевое.
            "docker ps -a", "docker ps -q | xargs docker stats --no-stream", "docker logs -f shop-api-1 2>&1 | grep -i error",
            "docker compose -p shop ps -q", "docker port shop-api-1", "docker events --since 1h", "docker top shop-api-1",
            "docker inspect -f '{{.State.Status}}' shop-api-1", "docker logs $(docker ps -lq)", "watch -n1 'docker logs shop-api-1'",
            "tmux new -d 'docker logs -f shop-api-1'", "docker ps --format '{{.Names}}' | grep -c shop",
            # Своё: образы, стенды, контейнеры по имени.
            "docker pull alpine:3.20", "docker build -t mine/x:latest .", "docker images", "docker image prune -f", "docker builder prune -f",
            "docker run -d --name mine-db -e POSTGRES_PASSWORD=x -p 127.0.0.1:5433:5432 postgres:17", "docker stop mine-db && docker rm mine-db",
            "docker run --rm -v ./x:/x alpine ls", 'docker run --rm -v "$PWD"/own:/w -w /w node:22 npm ci', "docker cp mine-db:/tmp/x .",
            "docker compose -p stand-x exec -T db psql -c 'TRUNCATE a'", "N=mine-db; docker exec $N pg_isready", "docker rm -f mine-$i",
            "docker stop $(docker ps -q --filter name=^mine-) 2>/dev/null || true", "docker rm $(docker create alpine)",
            "docker rmi $(docker images -f dangling=true -q)", "docker network rm mine-net", "docker update --restart no mine-db",
            "docker stop $(COMPOSE_PROJECT_NAME=stand-x docker compose ps -q)", "docker compose -p stand-x run --rm api pytest -k shop", "cd own && docker compose down", "docker rm -f e-2-e-db", "docker rm -f db",
            "docker run --name shopping-1 alpine", "docker commit --change 'CMD [\"sh\"]' mine-1 mine/x:p", 'docker exec -it mine-1 bash -c "echo $(date)"', "docker exec mine-db sh -c 'rm -rf /tmp/x'",
            # Подстановка внешней команды во вложенной: свои выборки не путаются с чужими.
            'P=$(docker ps -q --filter name=^mine-); bash -c "echo $(date); docker stop $P"',
            'P=$(cat pid | head -1); case "$(ps -p "$P")" in *docker*) echo ok;; esac; for f in $(git ls-files); do cat "$(basename $f)"; done',
            # Рассказ о команде — не команда.
            "git commit -m 'docker stop shop-api-1 запрещён'", "echo 'docker exec shop-api-1 ls' >> notes.md",
            "cat > doc.md <<'E'\ndocker stop shop-db-1\nE", "python3 - <<'E'\nopen('d.md','w').write('docker stop shop-db-1')\nE",
            "cat > x.py <<'E'\nrun('bash -c \"docker stop $C\"')\nE",
            "python3 scripts/ask.py --почему 'docker stop shop-db-1'",
            "systemctl status docker", "sudo systemctl reload docker", "systemctl restart docker-gc",
            # Читать защищённый путь и отдавать его своему сценарию.
            f"ls {data}", f"du -sh {data}/*", f"cp {data}/a /tmp/b", f"cat {data}/a | head", f"tar -czf /tmp/b.tgz -C {data} .",
            f"bash scripts/backup.sh {data}", f"rsync -a {data}/ /tmp/copy/", f"sha256sum {data}/x > /tmp/sum",
            f"python3 -c \"print(open('{data}/x').read())\"", 'rm -rf "$TMPD"', 'rm -rf "$TMPD/x"', 'for f in *.log; do rm -f "$f"; done')),
        *((2, command) for command in (
            "docker stop shop", "docker compose -p shop start", "docker compose -p shop pull", "docker compose -p shop build",
            "docker compose -p shop kill -s HUP api", "docker kill -s HUP shop-api-1", "docker rm -f shop-celery-worker-1", "docker rm -f main_pg",
            "docker exec -i shop-db-1 psql < x.sql", "docker stop -t 10 shop-api-1", "docker -H unix:///x stop shop-api-1",
            "docker run --mount source=shop_pg,target=/x alpine ls", "docker service rm shop_api", "docker stack rm shop", "docker commit mine-1 shop/core:latest",
            "docker stop 'shop'-api-1", "docker stop shop\\-api-1", "(docker stop shop-api-1)", "if true; then docker stop shop-api-1; fi",
            "xargs -a /tmp/f docker stop", "docker stop $(cat /tmp/f)", "docker stop $(docker ps -lq)", "docker stop $(docker ps -q --filter name=^sho)",
            'C=$(docker ps -q); bash -c "docker stop $C"', 'C=$(docker ps -q); bash -c "X=$(docker run -d alpine); docker stop $C"',
            "find . -exec docker stop shop-api-1 \\;", 'bash -c "docker stop \\$(docker ps -q)"', "docker stop $(docker ps -q --filter name=postgres-)",
            "python3 -c \"import subprocess; subprocess.run(['docker','stop','shop-api-1'])\"", "docker compose --profile x -p shop up -d",
            f"docker compose -f {yard}/bad/volume.yaml up -d", f"docker compose -f {yard}/bad/strange.yaml up -d",
            f"docker cp mine-1:/x {data}/x", f"touch {data}/new", f"mkdir {data}/n", f"cd {data} && touch x", f"chmod 700 {data}",
            f"wget -O {data}/x http://x",
            # Проект выборки назван окружением, а не ключом.
            "docker stop $(COMPOSE_PROJECT_NAME=shop docker compose ps -q)", "COMPOSE_PROJECT_NAME=shop docker compose ps -q | xargs docker stop",
            "declare -x COMPOSE_PROJECT_NAME=shop; docker stop $(docker compose ps -q)", ". ./env; docker stop $(docker compose ps -q)",
            # Служба docker гасит все контейнеры машины; путь назван от каталога над защищённым.
            "systemctl stop docker", "sudo systemctl restart docker.service", "service docker restart",
            "cp a conf/shop-etc/b", "echo x > ./conf/shop-etc/a", "mv conf/shop-etc/env conf/old")),
    ]


def check(run, guard) -> tuple[int, int]:
    """Строгий режим: вердикт каждого случая, молчание при пустом ключе, имя файла в отказе, срок суда, упавший сторож.

    `run` и `guard` — запуск и модуль сторожа из test_guard_bash.py: там же подменяется копия под мутацию."""
    bad = total = 0

    def report(ok: bool, name: str) -> None:
        nonlocal bad, total
        total, bad = total + 1, bad + (not ok)
        print(f"  {'ок ' if ok else 'ПЛОХО'} строгий режим: {name}")

    def judged(command: str, env: dict) -> tuple[int, str]:
        said = io.StringIO()
        with contextlib.redirect_stderr(said):
            return run(command, env=env), said.getvalue()

    corpus = yaml.safe_load(pathlib.Path(__file__).with_name("guard_protected_corpus.yaml").read_text(encoding="utf-8"))
    here = os.getcwd()
    with tempfile.TemporaryDirectory(prefix="proba-strict-") as raw:
        yard = pathlib.Path(os.path.realpath(raw))
        for folder in ("srv/shop-data/postgres", "conf/shop-etc/env", "conf/shop-etc/keys", "log", "shop", "required/deep"):
            (yard / folder).mkdir(parents=True)
        for name, text in _files(yard).items():
            (yard / name).parent.mkdir(parents=True, exist_ok=True)
            (yard / name).write_text(text, encoding="utf-8")
        (yard / "install.conf").write_text(f'PROJECT_DIR="{yard}/work"\nLOG_DIR="{yard}/log"\nAUTONOMY="semi"\n', encoding="utf-8")
        # /shop-data — туда ведёт пустой ROOT= стенда.
        paths = f'PROTECTED_PATHS="{yard}/srv/shop-data {yard}/conf/shop-etc /shop-data"\n'
        env = {name: value for name, value in os.environ.items() if not name.startswith(("COMPOSE_", "DOCKER_", "HARNESS_"))}
        env |= {"HARNESS_HOME": str(yard), "HARNESS_INSTALL_CONF": str(yard / "install.conf"), "HARNESS_GUARD_NOLOG": "1"}
        for name, text in (("strict", f'PRODUCT_PATH="{yard}/product"\nPROTECTED_PROJECTS="shop, other"\nPROTECTED_PROJECTS_OWN_VARS="OWN_DB"\n'), ("silent", "")):
            (yard / f"{name}.conf").write_text(paths + text, encoding="utf-8")
        strict, silent = ({**env, "HARNESS_CONF": str(yard / f"{name}.conf")} for name in ("strict", "silent"))
        listed = [(row.get("ours", row["want"]), row["cmd"].replace("@Y@", str(yard))) for rows in corpus.values() for row in rows]
        own = own_cases(str(yard))
        report(len(listed) >= 400 and {want for want, _ in listed} == {0, 2}, f"случаи копии прочитаны: {len(listed)}")
        try:
            os.chdir(yard)
            leaks = []
            for want, command in listed + own:
                got, said = judged(command, strict)
                report(got == want and "упал" not in said, f"ждали={want} получили={got}  {command.replace(str(yard), '@Y@')[:120]!r}")
                if SIGN in judged(command, silent)[1]:
                    leaks.append(command)
            report(not leaks, f"ключ пуст — правило молчит на {len(listed + own)} командах {leaks[:3]}")
            for command in ("docker rm -f shop-postgres-1", "docker compose -p shop up -d", f"echo x > {yard}/conf/shop-etc/env/new"):
                report(judged(command, silent)[0] == 0, f"ключ пуст — проходит: {command.replace(str(yard), '@Y@')}")
            report(judged("docker stop other-db-1", strict)[0] == 2, "второй проект списка через запятую тоже боевой")
            got, said = judged(f"echo x > {yard}/conf/shop-etc/keys/imya-klyucha-777", strict)
            report(got == 2 and "imya-klyucha-777" not in said, "отказ не печатает имя файла (И-3)")
            # Файл compose продукта не прочесть: контейнер, про который не видно, что он чужой, — невидимая цель.
            product_file = yard / "product/compose.yaml"
            readable = product_file.read_text(encoding="utf-8")
            hidden = ("docker stop main_pg", "docker restart main_pg", "docker restart -t 5 main_pg", "docker exec main_pg ls", "docker exec -it /main_pg sh",
                      "docker pause main_pg", "docker cp main_pg:/x .", "docker container stop main_pg", "docker stop mine-db-1 main_pg",
                      "docker run --rm --volumes-from main_pg alpine ls", "docker run --rm --network container:main_pg alpine id",
                      "docker stop $(docker ps -q --filter name=^main_pg$)", "echo main_pg | xargs docker stop", "N=main_pg; docker stop $N",
                      "bash -c 'docker stop main_pg'", "docker compose -f own/from.yaml up -d")
            foreign = ("docker stop mine-db-1", "docker restart mine_db_1", "docker exec mine-db-1 ls", "docker stop stand-x-db-1", "docker stop shop-stand-db-1",
                       "docker exec main-stand ls", "docker stop throwaway-pg", "docker compose -p mine stop", "docker compose -p stand-x exec db ls",
                       "docker stop $(docker ps -q --filter name=^stand-)", 'docker exec "$OWN_DB" ls', "docker stop $(docker run -d alpine)",
                       "docker logs main_pg", "docker network rm mine-net", "docker run --rm --name mine alpine ls", "docker ps -a", "docker start --help")
            for name, spoil in (("прочитан", None), ("оборванная ссылка", lambda: (product_file.unlink(), product_file.symlink_to("net.yaml"))),
                                ("include с подстановкой", lambda: (product_file.unlink(), product_file.write_text("name: shop\ninclude: ['${D}/a.yaml']\n", encoding="utf-8")))):
                if spoil:
                    spoil()
                for want, commands in ((2, hidden), (0, foreign)):
                    for command in commands:
                        got, said = judged(command, strict)
                        report(got == want and (not want or SIGN in said and (not spoil or "не прочитан" in said)),
                               f"файл compose, {name}: ждали {want}: {command}")
            # Имя из соседнего прочитанного файла боевое, хотя само оно похоже на чужое.
            product_file.unlink()
            product_file.symlink_to("net.yaml")
            (yard / "product/compose.override.yaml").write_text("services: {side: {container_name: side-db-1}}\n", encoding="utf-8")
            report(judged("docker stop side-db-1", strict)[0] == 2, "файл compose не прочитан, имя названо в соседнем: docker stop side-db-1")
            (yard / "product/compose.override.yaml").unlink()
            product_file.unlink()
            product_file.write_text(readable, encoding="utf-8")
            os.chdir(yard / "srv/shop-data")
            report(judged("touch x", strict)[0] == 2, "запись из каталога внутри защищённого пути")
            os.chdir(yard)
            with mock.patch.dict(os.environ, strict, clear=True):
                # Кнопка на снос томов и на путь остаётся дверью.
                with mock.patch.object(guard.слово_вл, "судить_кнопкой", lambda *_, **__: (True, "проба")), \
                        mock.patch.object(guard, "_changed_after_question", lambda _goal: ""):
                    for command in ("docker compose -p shop down -v", f"rm -rf {yard}/srv/shop-data/postgres"):
                        got, said = judged(f"HARNESS_DATA_DELETE_WHY='слово' {command}", strict)
                        report(got == 0, f"«Да» владельца проходит: {command.replace(str(yard), '@Y@')} {said[:90]!r}")
                guard.ПРОПУЩЕНО_КНОПКОЙ.clear()
                for want, command in ((True, "docker stop shop-api-1"), (True, "docker exec shop-api-1 ls"), (False, "docker logs shop-api-1"),
                                      (False, "docker stop mine-1")):
                    report(guard._docker_at_sight(command) == want, f"по словам, ждали {want}: {command}")
                report(guard.подъём_продукта_мимо_двери("docker compose -p shop up -d"), "подъём мимо двери узнаёт проект по ключу")
                report(guard.live_project_refusal("docker rm -f shop-api-1"), "правила живого продукта узнают проект по ключу")
                report(guard.необратимое_в("docker stop shop-api-1"), "предразбор упавшего сторожа видит остановку")
                spent = []
                for command in ("ls -la", "docker ps", "docker rm -f mine-1", "docker compose -p stand-x up -d", "docker logs shop-api-1"):
                    started = time.process_time()
                    guard.protected_refusal(command)
                    spent.append(time.process_time() - started)
                report(statistics.median(spent) < 0.05, f"обычная команда: +{statistics.median(spent) * 1000:.0f} мс, предел 50")
        finally:
            os.chdir(here)
    return bad, total
