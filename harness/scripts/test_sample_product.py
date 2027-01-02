#!/usr/bin/env python3
"""Проба П16: продукт-образец типовой копии (6г) — его deploy.sh проходит целиком, в стенде.

Откуда. Разбор выкатов 12.12 (docs/РАЗБОР-ВЫКАТОВ-2026-12-12.md §4 П16, §5.2): 6г ставит выпуск
процессом копии, но выкат продукта судит только `--план` и `--проверка` — сборка до ворот.
Шаги после ворот (служба, health, откат) у копии идут впервые на её машине.

Пути пробы:
  (а0) безопасность прогона: docker стенда — тот, что видит судья (здесь заглушка), а не
       /usr/bin/docker; python3 стенда — свой (двойник ворот выката: ворота машины судят
       согласие по /etc/harness и просили бы кнопку у владельца). Иначе (а) не идёт вовсе;
  (а)  6г на образце: строки итога несут журнал выката стенда — сборка, health и откат
       (второй выкат с мёртвым health откатывается на образ первого); новых красных нет;
  (б)  у образца свой каталог (продукт в стенде), compose-файл, свой compose project
       (`-p <имя образца>` в команде служб), свой порт (опубликован в compose, на него
       смотрит health, сейчас свободен); SECRETS_DIR нет, путей машины в ключах продукта нет;
  (в)  MERGE_QUEUE_DUTY_ENABLED в стенде образца "1", в образце пакета — пусто;
  (д)  два стенда 6г разом (поезд и постоянный прогон ворот на одной машине) не делят compose
       project и образы: у каждого прогона свои;
  (е)  обрыв стенда SIGTERM посреди полного выката — `docker compose -p <стенд> down` всё равно идёт,
       а добитый следом SIGKILL стенд свои контейнеры всё равно снимает;
  (ж)  старт стенда убирает остатки чужих стендов typical-toy-<pid>-*, чей процесс мёртв, а живые
       не трогает;
  (г)  доустановка (install-new.py, её зовёт update.py) не меняет DEPLOY_NEEDS_OWNER,
       DEPLOY_CONSENT_STANDING, PUBLISH_NEEDS_OWNER: ни сменой умолчания в образце, ни
       дописыванием отсутствующего ключа открытым значением (ключа нет = дверь закрыта).

Какая поломка оставит пробу зелёной: судья, что пишет «сборка/health/откат» словами, а не из
журнала стенда, — нет строки «журнал выката»; выкат без второго прохода — нет «откат»; стенд с
живым docker — (а0) красная и (а) не идёт; compose project по умолчанию (имя каталога) — нет
`-p`; порт, на который health не смотрит, — (б) красная; ключ дежурного во всех копиях —
(в) красная по образцу пакета; обновление умолчания ключа согласия — (г) красная.

Двери живости: SAMPLE_PRODUCT_JUDGE — путь check-typical-copy.py (копия под мутацией);
SAMPLE_PRODUCT_INSTALL_NEW — путь install-new.py; SAMPLE_PRODUCT_RELEASE — дерево выпуска
(умолчание — копия каталога пакета).

Прогон (только фоном, минуты: стенд ставит выпуск): python3 scripts/test_sample_product.py
Последняя строка: `ОБРАЗЕЦ ПРОДУКТА: путей N, неудач F`.
"""
import importlib.util
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE / "lib"))
import config  # noqa: E402

JUDGE = Path(os.environ.get("SAMPLE_PRODUCT_JUDGE") or HERE / "check-typical-copy.py")
INSTALL_NEW = Path(os.environ.get("SAMPLE_PRODUCT_INSTALL_NEW") or HERE / "install-new.py")
SAMPLE_CONF = HERE.parent / "harness" / "config" / "harness.conf"
CONSENT_CLOSED = {"DEPLOY_NEEDS_OWNER": "1", "DEPLOY_CONSENT_STANDING": "0", "PUBLISH_NEEDS_OWNER": "1"}
CONSENT_OPEN = {"DEPLOY_NEEDS_OWNER": "0", "DEPLOY_CONSENT_STANDING": "1", "PUBLISH_NEEDS_OWNER": "0"}
PRODUCT_KEY = re.compile(r"^(PRODUCT_\w+|STACK_\w+|BACKUP_DIR|SECRETS_DIR|LOG_DIR)$")
# docker пробы: живого docker нет. Образы — строки реестра; сборка и ретег их пишут, inspect читает.
DOCKER_STUB = """#!/bin/bash
reg="@DIR@/образы"; ids="@DIR@/ид"; touch "$reg" "$ids"
printf '%s\\n' "$*" >> "@DIR@/docker.log"
idof() { case "$1" in sha256:*) echo "$1" ;; *) awk -v r="$1" '$1 == r { v = $2 } END { print v }' "$ids" ;; esac; }
case "$1" in
  image) case "$2" in
           inspect) ref="${@: -1}"; grep -qxF -- "$ref" "$reg" || exit 1
                    [ "$3" = --format ] && idof "$ref"; exit 0 ;;
           rm) grep -vxF -- "$3" "$reg" > "$reg.new"; mv "$reg.new" "$reg"; exit 0 ;;
         esac; exit 0 ;;
  build) tag=""; while [ $# -gt 0 ]; do [ "$1" = -t ] && tag=$2; shift; done
         [ -n "$tag" ] || exit 0
         id="sha256:$(printf '%s%s' "$tag" "$(date +%s%N)" | sha256sum | cut -c1-64)"
         printf '%s\\n%s\\n' "$tag" "$id" >> "$reg"; echo "$tag $id" >> "$ids"; exit 0 ;;
  tag) grep -qxF -- "$2" "$reg" || exit 1
       echo "$3" >> "$reg"; echo "$3 $(idof "$2")" >> "$ids"; exit 0 ;;
  version|info) echo "docker пробы"; exit 0 ;;
  compose) proj=$(printf '%s\\n' "$@" | awk 'prev == "-p" { print; exit } { prev = $0 }')
           case " $* " in
             *" up "*) touch "@DIR@/служба-$proj" ;;
             *" down "*) rm -f "@DIR@/служба-$proj" ;;
             *" port "*) [ -e "@DIR@/служба-$proj" ] || exit 1  # как compose: служба не поднята — порта нет
                         awk -F'[":]' '/:8080"/ { print $2 ":" $3 }' docker-compose.yml ;;
           esac; exit 0 ;;
  ps|images|network) left="@DIR@/остатки"; [ -s "$left" ] || exit 0  # остатки чужих стендов: имя на строку
           want=${@: -1}; want=${want#name=}
           case " $* " in
             *" --format "*) cat "$left" ;;
             *" -q "*|*" -aq "*) awk -v w="$want" -v k="$1" 'index($0, w) == 1 { print k "-" $0 }' "$left" ;;
           esac; exit 0 ;;
  *) exit 0 ;;
esac
"""

TOY_PREFIX = "typical-toy"
checks, failures = 0, 0


def report(ok: bool, text: str, detail: str = "") -> None:
    global checks, failures
    checks += 1
    failures += 0 if ok else 1
    print(f"{'OK  ' if ok else 'FAIL'} {text}" + ("" if ok else f"\n     {detail[-600:]}"), flush=True)


def load(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def docker_stub(where: Path) -> Path:
    stub = where / "docker-пробы"
    stub.mkdir()
    (stub / "docker").write_text(DOCKER_STUB.replace("@DIR@", str(stub)), encoding="utf-8")
    (stub / "docker").chmod(0o755)
    (stub / "образы").write_text("alpine:3.20\n", encoding="utf-8")
    return stub


def sample_stand(judge, work: Path):
    stand = judge.Stand(work / "стенд", SAMPLE_CONF, name=judge.TOY_NAME)
    stand.add_toy_product(judge.TOY_BASE)
    return stand


def under(path: str, root: Path) -> bool:
    return (os.path.realpath(path) + "/").startswith(os.path.realpath(root) + "/")


def port_free(port: int) -> bool:
    with socket.socket() as probe:
        try:
            probe.bind(("127.0.0.1", port))
        except OSError:
            return False
    return True


def own_place(stand) -> None:
    """(б): каталог, compose project, порт, секреты и пути машины."""
    conf = config.из_файла(str(stand.base / "harness.conf"))
    passport = config.из_файла(str(stand.base / "install.conf"))
    product = Path(conf.get("PRODUCT_REPO", ""))
    report(under(str(product), stand.base), "(б) продукт образца — в каталоге стенда", str(product))
    composes = [product / n for n in ("docker-compose.yml", "compose.yaml") if (product / n).is_file()]
    report(bool(composes), "(б) у образца есть compose-файл", f"в {product}: {sorted(p.name for p in product.iterdir())}")
    services = " ".join(conf.get(k, "") for k in ("STACK_RELEASE_CMD", "STACK_UP_CMD"))
    project = re.search(r"(?:-p|--project-name)\s+(\S+)", services)
    report(bool(project) and project.group(1).startswith(stand_name(stand)),
           "(б) свой compose project: `-p <имя образца>` в командах служб", f"STACK_RELEASE_CMD/UP: «{services}»")
    published = [int(p) for p in re.findall(r'["\']?(\d{4,5}):\d+', composes[0].read_text(encoding="utf-8"))] \
        if composes else []
    health = conf.get("STACK_HEALTH_CMD", "") + conf.get("STACK_HEALTH_URL", "")
    opened = [line for line in re.findall(r'"([^"\n]*:8080)"', composes[0].read_text(encoding="utf-8") if composes else "")
              if not line.startswith("127.0.0.1:")]
    report(bool(published) and not opened, "(б) порт образца опубликован только на 127.0.0.1", f"наружу: {opened}")
    report(bool(published) and all(str(p) in health and port_free(p) for p in published),
           "(б) свой порт: опубликован в compose, на него смотрит health, сейчас свободен",
           f"порты {published}, health «{health}»")
    secrets = [v for v in (passport.get("SECRETS_DIR"), conf.get("SECRETS_DIR")) if v]
    report(not secrets, "(б) SECRETS_DIR у образца нет", f"SECRETS_DIR={secrets}")
    foreign = [f"{k}={v}" for k, v in {**conf, **passport}.items() if PRODUCT_KEY.match(k)
               for path in re.findall(r"(?<![\w:])/[^\s'\"]+", v)
               if not under(path, stand.base) and not path.startswith(("/bin/", "/usr/", "/dev/null"))]
    report(not foreign, "(б) пути ключей продукта — только в стенде, данных машины нет", "; ".join(foreign))


def stand_name(stand) -> str:
    return config.из_файла(str(stand.base / "install.conf")).get("PROJECT_NAME", "?")


def duty_switch(stand) -> None:
    """(в): дежурный очереди включён только в образце."""
    value = config.из_файла(str(stand.base / "harness.conf")).get("MERGE_QUEUE_DUTY_ENABLED")
    report(value == "1", "(в) MERGE_QUEUE_DUTY_ENABLED в стенде образца = 1", f"стоит «{value}»")
    sample = config.из_файла(str(SAMPLE_CONF)).get("MERGE_QUEUE_DUTY_ENABLED")
    report(sample == "", "(в) MERGE_QUEUE_DUTY_ENABLED в образце пакета пуст (у копий выключен)",
           f"стоит «{sample}»")


def safe_to_deploy(stand, stub: Path) -> bool:
    """(а0): стенд не дотянется до живого docker и до ворот машины."""
    docker = shutil.which("docker", path=stand.env["PATH"])
    python = shutil.which("python3", path=stand.env["PATH"]) or ""
    report(docker == str(stub / "docker"), "(а0) docker стенда — docker судьи (заглушка), не живой",
           f"стенд берёт {docker}")
    report(under(python, stand.base), "(а0) python3 стенда — свой (двойник ворот выката), не машины",
           f"стенд берёт {python}")
    return docker == str(stub / "docker") and under(python, stand.base)


def deploy_steps(judge, work: Path) -> None:
    """(а): полный стенд образца — строки итога несут журнал выката стенда."""
    given = os.environ.get("SAMPLE_PRODUCT_RELEASE")
    release = Path(given) if given else None  # Path("") — это ".", каталог проекта, а не выпуск
    if release is None or not release.is_dir():
        release = work / "выпуск"
        shutil.copytree(config.katalog_paketa(), release, ignore=shutil.ignore_patterns(".git", "__pycache__"))
    lines = judge.toy_product_lines(release, SAMPLE_CONF, judge.TOY_BASE)
    said = "\n".join(lines)
    journal = [line for line in lines if "журнал выката" in line]
    report(bool(journal), "(а) 6г выносит журнал выката стенда строками итога", said)
    text = "\n".join(journal)
    for step, sign in (("сборка", "сборка: "), ("health", "health 200"), ("откат", "откат")):
        report(sign in text, f"(а) в журнале выката стенда — шаг «{step}»", text or said)
    report("новая красная" not in said, "(а) выкат образца без новых красных", said)


def consent_keys() -> None:
    """(г): ключи согласия не меняются доустановкой."""
    install = load(INSTALL_NEW, "sample_product_install_new")
    closed = "".join(f"{k}={v}\n" for k, v in CONSENT_CLOSED.items())
    opened = "".join(f"{k}={v}\n" for k, v in CONSENT_OPEN.items())
    live = "AUTONOMY=semi\n" + closed
    after, _names = install.обновить_значения(live, closed, opened)
    report(config.из_текста(after) == config.из_текста(live),
           "(г) смена умолчания ключей согласия в образце не меняет их у копии", after)
    added, _added, _extra = install.дополнить_из_образца("AUTONOMY=semi\n", opened)
    got = config.из_текста(added)
    opened_now = {k: got[k] for k in CONSENT_CLOSED if k in got and got[k] != CONSENT_CLOSED[k]}
    report(not opened_now, "(г) отсутствующий ключ согласия не дописывается открытым значением образца",
           f"дописано {opened_now}")


def owner_limits() -> None:
    """(г): предел, который хозяин копии мог назвать сам, не уходит за умолчанием образца."""
    install = load(INSTALL_NEW, "sample_product_install_limits")
    live = "AUTONOMY=semi\nATTACHMENT_MAX_MB=20\nOTHER_KEY=1\n"
    after, names = install.обновить_значения(live, live, live.replace("=20", "=50").replace("KEY=1", "KEY=2"))
    got = config.из_текста(after)
    report(got["ATTACHMENT_MAX_MB"] == "20" and names == ["OTHER_KEY"],
           "(г) новое умолчание предела вложения не меняет стоящие 20 МБ, соседний ключ меняется", after)


def stand_keys(judge, work: Path) -> tuple:
    """(compose project, образы) стенда игрушки, как их ставит 6г: судья ведёт стенд сам."""
    seen = []
    release, deploy = judge.Stand.release, judge.Stand.deploy

    def record(stand, *keys):
        conf = config.из_файла(str(stand.base / "harness.conf"))
        project = re.search(r"(?:-p|--project-name)\s+(\S+)", conf.get("STACK_UP_CMD", ""))
        seen.append((project.group(1) if project else "", conf.get("STACK_IMAGES", "")))
        return subprocess.CompletedProcess(["deploy.sh", *keys], 1, "", "")
    judge.Stand.release, judge.Stand.deploy = lambda *_: None, record
    try:
        judge.toy_product_lines(work, SAMPLE_CONF, judge.TOY_BASE)
    finally:
        judge.Stand.release, judge.Stand.deploy = release, deploy
    return seen[0] if seen else ("", "")


def parallel_stands(judge, work: Path) -> None:
    """(д): два стенда 6г разом (поезд и постоянный прогон ворот на одной машине) не делят docker.

    Общий `-p` — `up -d` второго пересоздаёт службу первого со своим портом, `down` одного гасит
    другого; общий образ — `rmi -f` уборки одного сносит образы и :previous другого посреди выката."""
    first, second = stand_keys(judge, work), stand_keys(judge, work)
    report(bool(first[0]) and first[0] != second[0],
           "(д) compose project стенда игрушки свой у каждого прогона (параллельные стенды не делят службу)",
           f"первый «{first[0]}», второй «{second[0]}»")
    report(bool(first[1]) and first[1] != second[1],
           "(д) образы стенда игрушки свои у каждого прогона (уборка одного не сносит образы другого)",
           f"первый «{first[1]}», второй «{second[1]}»")


TERM_RUN = """
import importlib.util, os, signal, subprocess, sys
from pathlib import Path
spec = importlib.util.spec_from_file_location("judge_term", sys.argv[1])
judge = importlib.util.module_from_spec(spec); sys.modules["judge_term"] = judge; spec.loader.exec_module(judge)
said = {"--план": "сборка: docker build · тесты (этап T)", "--проверка": "success"}
def deploy(stand, *keys):
    if not keys:
        if len(sys.argv) > 3:  # зовущий добивает раньше, чем finally дошёл до docker
            Path(sys.argv[3]).write_text(f"{stand.name}-app\\n", encoding="utf-8")
            judge.Stand.clean_docker = lambda _stand: os.kill(os.getpid(), signal.SIGKILL)
        os.kill(os.getpid(), signal.SIGTERM)  # предел времени зовущего: timeout(1), systemd stop
    return subprocess.CompletedProcess(["deploy.sh", *keys], 0, said[keys[0]], "")
judge.Stand.release, judge.Stand.deploy = (lambda *_: None), deploy
judge.toy_product_lines(Path(sys.argv[2]), Path(sys.argv[2]), judge.TOY_BASE)
"""


def cleanup_on_term(work: Path) -> None:
    """(е): обрыв 6г по пределу времени (SIGTERM) посреди полного выката — compose project стенда снесён.

    Иначе `up -d` оставляет живой контейнер с опубликованным портом на машине, образы typical-toy
    и сеть — до уборки следующего стенда."""
    where = work / "обрыв"
    where.mkdir()
    stub = docker_stub(where)
    # PYTHONPATH: копия судьи под мутацией лежит вне scripts/ и свой lib/ рядом не найдёт — без него
    # (е) краснела бы на любой копии ошибкой импорта, а не пойманной мутацией.
    env = {**os.environ, "PATH": f"{stub}:{os.environ.get('PATH', '/usr/bin:/bin')}", "TMPDIR": str(where),
           "PYTHONPATH": str(HERE / "lib")}
    done = subprocess.run([sys.executable, "-c", TERM_RUN, str(JUDGE), str(SAMPLE_CONF)], env=env,
                          capture_output=True, text=True, timeout=600, stdin=subprocess.DEVNULL)
    calls = (stub / "docker.log").read_text(encoding="utf-8") if (stub / "docker.log").exists() else ""
    report(re.search(r"(?m)^compose -p \S+ down", calls) is not None,
           "(е) обрыв стенда игрушки SIGTERM посреди выката — `docker compose -p <стенд> down` всё равно идёт",
           f"код {done.returncode}; зовы docker: {calls[-300:]!r}; {done.stderr[-200:]}")


def cleanup_on_kill(work: Path) -> None:
    """(е): SIGKILL через миг после SIGTERM (timeout -k): контейнеры стенда снимает отдельный процесс."""
    where = work / "добит"
    where.mkdir()
    stub = docker_stub(where)
    env = {**os.environ, "PATH": f"{stub}:{os.environ.get('PATH', '/usr/bin:/bin')}", "TMPDIR": str(where),
           "PYTHONPATH": str(HERE / "lib")}
    done = subprocess.Popen([sys.executable, "-c", TERM_RUN, str(JUDGE), str(SAMPLE_CONF), str(stub / "остатки")], env=env,
                            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    code = done.wait(timeout=600)
    removed, until = "", time.monotonic() + 30
    while not removed and time.monotonic() < until:
        calls = (stub / "docker.log").read_text(encoding="utf-8") if (stub / "docker.log").exists() else ""
        removed = next((line for line in calls.splitlines() if line.startswith("rm -f ")), "")
        time.sleep(0.2)
    report(code == -9 and f"{TOY_PREFIX}-{done.pid}-" in removed,
           "(е) стенд, добитый SIGKILL сразу после SIGTERM, контейнеры за собой снял", f"код {code}; снято: «{removed}»")


def reap_leftovers(judge, work: Path) -> None:
    """(ж): старт стенда убирает остатки чужих стендов, чей процесс умер (SIGKILL), и не трогает живые.

    Живой чужой стенд — параллельный прогон ворот или поезда: снести его службу и образы — уронить
    чужой выкат посреди пути."""
    where = work / "остатки"
    where.mkdir()
    stub = docker_stub(where)
    alive = subprocess.Popen(["sleep", "600"], stdin=subprocess.DEVNULL)
    dead = subprocess.Popen(["true"], stdin=subprocess.DEVNULL)
    dead.wait()
    live_name, dead_name = f"{judge.TOY_NAME}-{alive.pid}-x", f"{judge.TOY_NAME}-{dead.pid}-y"
    (stub / "остатки").write_text(f"{live_name}\n{dead_name}\n", encoding="utf-8")
    path = os.environ["PATH"]
    os.environ["PATH"] = f"{stub}:{path}"
    try:
        stand_keys(judge, where)
    finally:
        os.environ["PATH"] = path
        alive.kill()
        alive.wait()
    calls = (stub / "docker.log").read_text(encoding="utf-8").splitlines()
    removals = [c for c in calls if re.match(r"(rm|rmi|network rm|compose .* down)\b", c)]
    report(any(c.startswith("rm -f") and dead_name in c for c in removals)
           and any(c.startswith("rmi -f") and dead_name in c for c in removals),
           "(ж) старт стенда убирает контейнеры и образы чужого стенда с мёртвым процессом", "\n".join(calls))
    report(not [c for c in removals if live_name in c],
           "(ж) остатки чужого стенда с живым процессом не тронуты", "\n".join(removals))


def main() -> int:
    work = Path(tempfile.mkdtemp(prefix="proba-sample-product-", dir=os.environ.get("TMPDIR")))
    try:
        stub = docker_stub(work)
        os.environ["PATH"] = f"{stub}:{os.environ.get('PATH', '/usr/bin:/bin')}"
        judge = load(JUDGE, "sample_product_judge")
        consent_keys()
        owner_limits()
        stand = sample_stand(judge, work)
        own_place(stand)
        duty_switch(stand)
        if safe_to_deploy(stand, stub):
            deploy_steps(judge, work)
            parallel_stands(judge, work)
            cleanup_on_term(work)
            cleanup_on_kill(work)
            reap_leftovers(judge, work)
        else:
            report(False, "(а) выкат образца не судим: стенд дотянулся бы до живого docker или ворот машины")
    finally:
        shutil.rmtree(work, ignore_errors=True)
    print(f"ОБРАЗЕЦ ПРОДУКТА: путей {checks}, неудач {failures}")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
