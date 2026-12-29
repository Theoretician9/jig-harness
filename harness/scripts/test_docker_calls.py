#!/usr/bin/env python3
"""Проба дороги к docker: новый прямой вызов краснеет, сама дорога поведения docker не меняет.

Настоящий docker не зовётся: в PATH дороги — только заглушка из временного каталога.
Двери мутаций: DOCKER_CALLS_GATE — гейт, DOCKER_ROAD_FILE — дорога.

    python3 scripts/test_docker_calls.py
"""
import contextlib
import importlib.util
import io
import os
import pwd
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE / "lib"))
import layout_manifest  # noqa: E402
from selftest_cases import Cases  # noqa: E402

GATE = Path(os.environ.get("DOCKER_CALLS_GATE") or HERE / "check-docker-calls.py")
ROAD = Path(os.environ.get("DOCKER_ROAD_FILE") or HERE / "lib" / "docker_road.sh")

SHELL = [
    ("docker ps -aq\n", 1, "простой вызов"),
    ("if true; then\n    docker rm -f x; docker rmi y\nfi\n", 2, "отступ и два вызова в строке"),
    ("timeout 10 docker exec c true\nsudo -n -u u docker compose up -d\n", 2, "под timeout и sudo"),
    ("x=$(docker --context other ps)\n", 1, "ключ с отдельным значением перед подкомандой"),
    ("docker \\\n    run --rm alpine\n", 1, "подкоманда на следующей строке"),
    ("trap 'docker rm -f c' EXIT\n", 1, "команда внутри строки trap"),
    ("/usr/bin/docker run x\n", 1, "полный путь"),
    ("D=docker\n\"$D\" run x\n", 1, "имя в переменной"),
    ("D=${D:-docker}\n", 1, "имя умолчанием переменной"),
    ("docker \"$@\"\n", 1, "доводы целиком из переменной"),
    ("docker-compose -f x up\n", 1, "старый docker-compose"),
    ("sg docker -c 'id'\n", 1, "вход в группу"),
    ("curl --unix-socket /var/run/docker.sock http://x/\n", 1, "сокет мимо клиента"),
    ("# docker ps\n    # docker rm x\n", 0, "комментарий"),
    ("say \"docker compose config не ответил\"\n", 0, "сообщение по-русски"),
    ("docker ps\nпроверка x\n", 1, "русское имя следующей командой"),
    ("command -v docker >/dev/null\nif [ \"$t\" = docker ]; then :; fi\n", 0, "вопрос о наличии и сравнение слова"),
    ("GROUPS_OFF='docker sudo agent'\n", 0, "перечень групп"),
    ("/bin/sh scripts/lib/docker_road.sh ps -aq\n", 0, "вызов дорогой"),
    ("prod_docker compose ps\n", 0, "чужая функция с docker в имени"),
]
PYTHON = [
    ("import subprocess\nsubprocess.run(['docker', 'ps'])\n", 1, "список доводов"),
    ("run(('docker', *args))\n", 1, "доводы раскрытием"),
    ("run(['sudo', '-n', 'docker', 'rm', x])\n", 1, "docker не первым словом"),
    ("run('docker', ['inspect'])\n", 1, "имя первым доводом"),
    ("D = os.environ.get('D') or 'docker'\n", 1, "имя умолчанием"),
    ("NAME = 'docker'\n", 1, "имя в переменной"),
    ("os.system(f'docker rm -f {x}')\n", 1, "команда строкой"),
    ("run(['/usr/bin/docker', 'ps'])\n", 1, "полный путь"),
    ('"""Зовёт docker ps."""\n', 0, "описание модуля"),
    ("KINDS = ('docker', 'http')\n", 0, "перечень слов"),
    ("shutil.which('docker')\n", 0, "вопрос о наличии"),
    ("run([*DOCKER, 'ps'])\n", 0, "вызов дорогой"),
]


def load_gate():
    spec = importlib.util.spec_from_file_location("docker_calls_gate", GATE)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def judge_cases(gate, cases):
    for text, want, name in SHELL:
        cases.check(f"оболочка: {name}", want, len(gate.shell_places(text)))
    for text, want, name in PYTHON:
        cases.check(f"python: {name}", want, len(gate.python_places(text)))
    found = {"scripts/a.sh": [1, 2]}
    for allowed, laid, want, name in (
            ({"scripts/a.sh": 2}, None, 0, "мест по отметке — чисто"),
            ({"scripts/a.sh": 1}, None, 1, "место прибавилось — красный"),
            ({}, None, 1, "файла в отметках нет — красный"),
            ({"scripts/a.sh": 3}, None, 1, "мест меньше отметки — просит опустить"),
            ({"scripts/a.sh": 2, "scripts/gone.sh": 1}, None, 1, "файла не стало — просит снять отметку"),
            ({}, {"scripts/b.sh"}, 0, "копия: свой сценарий вне описи не судится"),
            ({}, {"scripts/a.sh"}, 1, "копия: разложенный файл судится"),
            ({"scripts/a.sh": 3}, {"scripts/a.sh"}, 0, "копия: отметку не опускает")):
        cases.check(f"отметка: {name}", want, len(gate.judge(found, allowed, laid)))


def tree_cases(gate, cases, stand):
    for name, text in (("scripts/new.sh", "docker ps\n"), ("harness/demons/no_suffix", "#!/bin/sh\ndocker ps\n"),
                       ("scripts/lib/new.py", "run(['docker', 'ps'])\n"), ("scripts/test_new.sh", "docker ps\n"),
                       ("scripts/lib/docker_road.sh", "exec docker \"$@\"\n"), ("scripts/guard_x.sh", "docker ps\n"),
                       ("scripts/lib/guard_x.py", "run(['docker', 'ps'])\n"), ("scripts/notes.md", "docker ps\n")):
        path = stand / "tree" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    cases.check("обход: новый сценарий, часть и файл без суффикса видны, проба, сторож и дорога — нет",
                ["harness/demons/no_suffix", "scripts/guard_x.sh", "scripts/lib/new.py", "scripts/new.sh"],
                sorted(gate.direct_calls(stand / "tree")))


def copy_verdict(gate, root):
    gate.ROOT, said = root, io.StringIO()
    with contextlib.redirect_stdout(said):
        code = gate.main()
    return code, said.getvalue()


def copy_cases(gate, cases, stand):
    """Копия: свой сценарий вне описи с прямым вызовом. Битая опись — отказ о ней, а не красный о сценарии."""
    root = stand / "copy"
    for name, text in (("scripts/own.sh", "docker ps\n"), (gate.BASELINE, "мест_по_файлам: {}\n")):
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    manifest = root / layout_manifest.MANIFEST_NAME
    for name, text, code, about_manifest, about_script in (
            ("описи нет — сценарий судится", None, 1, False, True),
            ("опись цела — свой сценарий не судится",
             layout_manifest.render(layout_manifest.Manifest("a" * 40, {}, {})), 0, False, False),
            ("опись битая — отказ называет опись, а не сценарий", "мусор\n", 1, True, False)):
        if text is not None:
            manifest.write_text(text, encoding="utf-8")
        got, said = copy_verdict(gate, root)
        cases.check(f"копия: {name}", (code, about_manifest, about_script),
                    (got, "опись раскладки" in said, "own.sh" in said))


def road_cases(cases, stand):
    stub = stand / "bin" / "docker"
    stub.parent.mkdir()
    stub.write_text("#!/bin/sh\n[ \"$1\" != hang ] || { echo $$ > \"$PID_FILE\"; exec /bin/sleep 30; }\n"
                    "for a; do printf '<%s>' \"$a\"; done\n/bin/cat\necho беда >&2\nexit 7\n", encoding="utf-8")
    stub.chmod(0o755)
    env = {"PATH": str(stub.parent), "PID_FILE": str(stand / "pid")}
    done = subprocess.run(["/bin/sh", str(ROAD), "exec", "a b", "", "*", "$(id)"], input="вход", env=env,
                          capture_output=True, text=True, timeout=20)
    cases.check("дорога: доводы дословно, вход дошёл", "<exec><a b><><*><$(id)>вход", done.stdout)
    cases.check("дорога: код и поток ошибок docker", (7, "беда\n"), (done.returncode, done.stderr))
    foreign = subprocess.run(["/bin/sh", str(ROAD), "ps"], env={**env, "DOCKER_ROAD": "door"}, input="",
                             capture_output=True, text=True, timeout=20)
    cases.check("дорога: чужой ключ DOCKER_ROAD=door её не меняет", (7, "<ps>"), (foreign.returncode, foreign.stdout))
    absent = subprocess.run(["/bin/sh", str(ROAD), "ps"], env={"PATH": str(stand)}, capture_output=True, timeout=20)
    cases.check("дорога: docker нет — код 127", 127, absent.returncode)
    hung = subprocess.Popen(["/bin/sh", str(ROAD), "hang"], env=env)
    deadline = time.monotonic() + 10
    pid_file = stand / "pid"
    while not (pid_file.exists() and pid_file.read_text().strip()) and time.monotonic() < deadline:
        time.sleep(0.05)
    same = pid_file.exists() and pid_file.read_text().strip() == str(hung.pid)
    hung.send_signal(signal.SIGKILL)
    hung.wait(timeout=10)
    cases.check("дорога: прямая — docker занимает её процесс, предел времени снимает его самого", True, same)


def road_copy(stand, name, machine_root):
    """Копия дороги, для которой паспорт машины лежит в стенде: настоящий /etc/harness проба не меняет."""
    path = stand / name
    path.write_text(ROAD.read_text(encoding="utf-8").replace("root=/etc/harness\n", f"root={machine_root}\n"), encoding="utf-8")
    return path


def call_road(road, *args, **env):
    done = subprocess.run(["/bin/sh", str(road), *args], env=env, stdin=subprocess.DEVNULL, capture_output=True,
                          text=True, timeout=20)
    return done.returncode, done.stdout, done.stderr


def key_cases(cases, stand):
    stubs, machine, home = str(stand / "bin"), stand / "machine", stand / "passport"
    machine.mkdir()
    home.mkdir()
    road, conf = road_copy(stand, "road.sh", machine), home / "harness.conf"
    on_stand = {"PATH": stubs, "HARNESS_DOOR_STAND_HOME": str(home), "HARNESS_PROBE_RUN": "x"}
    cases.check("ключ: файла нет — direct, окружение его не назовёт", (7, "<ps>"),
                call_road(road, "ps", **on_stand, HARNESS_DOCKER_ROAD="door", DOCKER_ROAD="door")[:2])
    for text, want, name in (
            ('A=1\n', "direct", "ключа нет"), ('HARNESS_DOCKER_ROAD=""\n', "direct", "ключ пуст"),
            ('#HARNESS_DOCKER_ROAD=door\n', "direct", "ключ в комментарии"),
            ('HARNESS_DOCKER_ROAD="direct"\nHARNESS_DOCKER_ROAD="door"  # да\n', "door", "последнее присвоение старше"),
            ("  export HARNESS_DOCKER_ROAD='door'\n", "door", "export и одинарные кавычки")):
        conf.write_text(text, encoding="utf-8")
        cases.check(f"ключ: {name} — {want}", (0, want + "\n"), call_road(road, "--which", **on_stand)[:2])
    for value, sign in (("door", "не действием двери"), ("dor", "нужно direct или door")):
        conf.write_text(f"HARNESS_DOCKER_ROAD={value}\n", encoding="utf-8")
        code, out, err = call_road(road, "ps", **on_stand)
        cases.check(f"ключ: {value} — отказ словами, docker не позван", (3, "", True), (code, out, sign in err))
    conf.chmod(0)
    if not os.access(conf, os.R_OK):
        cases.check("ключ: файл не читается — отказ", 3, call_road(road, "ps", **on_stand)[0])
    (machine / "harness.conf").write_text("HARNESS_DOCKER_ROAD=door\n", encoding="utf-8")
    cases.check("машина на двери: проба с меткой идёт к своей заглушке", (7, "<ps>"),
                call_road(road, "ps", PATH=stubs, HARNESS_PROBE_RUN="x")[:2])
    cases.check("машина на двери: заглушка в PATH без метки — тоже", (7, "<ps>"), call_road(road, "ps", PATH=stubs)[:2])
    cases.check("машина на двери: без заглушки — отказ", 3, call_road(road, "ps", PATH="/nonexistent")[0])


def root_cases(cases, stand):
    """Правило корня записано и в дороге, и в config.sh: ответы обязаны совпадать."""
    config = (HERE / "lib" / "config.sh").read_text(encoding="utf-8")
    owner_home = pwd.getpwuid(os.getuid()).pw_dir
    for name, machine in (("паспорт машины есть", stand / "machine"), ("паспорта машины нет", stand / "absent")):
        road = road_copy(stand, "root.sh", machine)
        door = stand / "config.sh"
        door.write_text(config.replace("/etc/harness", str(machine)), encoding="utf-8")
        for stand_home in ("", str(stand / "passport")):
            asked = subprocess.run(["bash", "-c", 'source "$1"; konf_dveri_puti "$2"; echo "$HARNESS_CONF"', "-",
                                    str(door), str(road)], capture_output=True, text=True, timeout=20,
                                   env={"PATH": os.environ["PATH"], "HOME": owner_home, "HARNESS_DOOR_STAND_HOME": stand_home})
            cases.check(f"корень: {name}, стенд «{'да' if stand_home else 'нет'}» — как у konf_dveri_puti",
                        asked.stdout, call_road(road, "--conf", HOME="/nonexistent", HARNESS_DOOR_STAND_HOME=stand_home)[1])


def limit_cases(cases, stand):
    """Дверь идёт от чужого пользователя: сигнал ей запрещён, и вызвавший обязан получить TimeoutExpired."""
    modules = {name: load_module(name) for name in ("docker-sweep", "boot_check", "persistent-tmp-sweep")}
    import docker_road
    import process_state
    stub = stand / "hang" / "docker"
    stub.parent.mkdir()
    stub.write_text("#!/bin/sh\nexec /bin/sleep 6\n", encoding="utf-8")
    stub.chmod(0o755)
    modules["boot_check"].STEP_SEC = modules["persistent-tmp-sweep"].DOCKER_LIMIT_S = process_state.CALL_TIMEOUT_S = 0.3
    docker_road.DOOR_GRACE_S = 0.5
    kill, path = os.kill, os.environ["PATH"]

    def forbidden(pid, sig):
        raise PermissionError(1, "Operation not permitted")

    def error_of(call):
        try:
            return call()
        except (subprocess.SubprocessError, OSError, process_state.SourceError) as error:
            return type(error).__name__

    calls = (("docker-sweep", lambda: modules["docker-sweep"].docker(0.3, "ps"), "TimeoutExpired"),
             ("boot_check", lambda: modules["boot_check"].check_docker({}, None), ("red", "docker ps вернул 124")),
             ("persistent-tmp-sweep", modules["persistent-tmp-sweep"].container_binds, None),
             ("process_state", lambda: process_state._docker_inspect(["x"]), "SourceError"))
    os.environ["PATH"] = f"{stub.parent}:{path}"
    try:
        for how, sender in (("прямая", kill), ("чужой процесс", forbidden)):
            os.kill = sender
            for name, call, want in calls:
                started = time.monotonic()
                got = error_of(call)
                cases.check(f"предел: {how} — {name} узнаёт о нём вовремя", (want, True), (got, time.monotonic() - started < 4))
    finally:
        os.kill, os.environ["PATH"] = kill, path


def load_module(name):
    spec = importlib.util.spec_from_file_location(name.replace("-", "_"), HERE / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def main():
    cases, gate = Cases(), load_gate()
    judge_cases(gate, cases)
    with tempfile.TemporaryDirectory(prefix="docker-calls-") as folder:
        tree_cases(gate, cases, Path(folder))
        copy_cases(gate, cases, Path(folder))
        road_cases(cases, Path(folder))
        key_cases(cases, Path(folder))
        root_cases(cases, Path(folder))
        limit_cases(cases, Path(folder))
    print(f"дорога к docker: случаев {cases.paths}, неудач {cases.failures}")
    return 0 if cases.ok else 1


if __name__ == "__main__":
    sys.exit(main())
