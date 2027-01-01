"""Запуски сторожа для test_guard_bash.py: загрузка одна на окружение, процесс — свой у каждого случая.

Сторож на каждом вызове заново собирает исходники и регулярки — около секунды процессора, а сам суд
занимает миллисекунды. Заготовка — отдельный python, который исполняет тот же файл с теми же доводами и
окружением и останавливается на чтении stdin. Каждый случай — её fork: со своим stdin, выводом и каталогом он
дочитывает вызов и доходит до настоящего кода выхода. Состояние между случаями не течёт: суд идёт в потомке.

Чего fork не видит — поломку старта — судит запуск с нуля: им идёт первый случай каждого окружения и первый
случай каждого нового кода выхода. Разошлись — исключение: код возврата часть случаев сочла бы пропуском.

Части пробы (spread) идут рядом, каждая — своим процессом: стенды у них свои, а окружение и подмены в модуле
сторожа, которые часть меняет у себя, соседям не видны.
"""
import atexit
import json
import os
import pathlib
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import traceback

# Заготовка держит память загруженного сторожа, а случаи одного окружения идут подряд.
KEPT = 4
# Рядом идут очередь слияния и выпуск: пробе — не больше половины ядер.
WORKERS = max(1, min(4, len(os.sched_getaffinity(0)) // 2))
# Сроки суда в пробе — с запасом: под нагрузкой сторож по сроку и отказывает, и пропускает, и случай судил
# бы загрузку машины, а не правило. Сами сроки судит группа «срок».
PATIENCE_S = 1800
_MACHINE_IS_YARD = """import sys
sys.path.insert(0, {lib!r})
import config
del sys.path[0]
read, machine = config.из_файла, config.корень_машины() + "/"
config.из_файла = lambda path: read(str(path).replace(machine, config.корень() + "/", 1) if str(path).startswith(machine) else path)
"""
_SERVER = "import sys; sys.path[0] = sys.argv.pop(1); import guard_forks; guard_forks.serve()"
_seen: dict[tuple, set[int]] = {}
_templates: dict[tuple, "Template"] = {}


def own_settings(yard: str) -> None:
    """Настройки, паспорт и слой запретов пробы и всех её процессов — из yard, а не машины.

    С PROTECTED_* живой копии случаи «свободно» законно становились отказом, и обновление копии откатывалось.
    Случаю нужен ключ — он даёт свой файл. Настройки, по которым судят право, HARNESS_HOME нарочно не слушают:
    их чтение процессам пробы переводит на yard sitecustomize."""
    for name in ("HARNESS_CONF", "HARNESS_INSTALL_CONF", "HARNESS_COPY_LAYER_DIR", "HARNESS_LOG_DIR", "LOG_DIR", "STATE_DIR"):
        os.environ.pop(name, None)
    start, home = pathlib.Path(yard, "python"), pathlib.Path(yard)
    start.mkdir()
    lib = str(pathlib.Path(__file__).resolve().parent.parent / "lib")
    (start / "sitecustomize.py").write_text(_MACHINE_IS_YARD.format(lib=lib), encoding="utf-8")
    (home / "install.conf").write_text(f'LOG_DIR="{yard}/log"\n', encoding="utf-8")
    os.environ.update(HARNESS_HOME=yard, PYTHONPATH=os.pathsep.join(filter(None, (str(start), os.environ.get("PYTHONPATH")))))
    exec((start / "sitecustomize.py").read_text(encoding="utf-8"), {})


def make_patient(judge) -> None:
    for limit in ("СРОК_СУДА_СЕК", "ПРЕДЕЛ_ВОРОТ_СЕК"):
        if hasattr(judge, limit):       # у ворот выката своих сроков нет
            setattr(judge, limit, PATIENCE_S)


class _Calls:
    """stdin заготовки: чтение возвращается только в потомке, со входом его случая."""

    def read(self) -> str:
        requests, replies = os.fdopen(os.dup(0), encoding="utf-8"), os.fdopen(os.dup(1), "w", encoding="utf-8")
        for line in requests:
            call = json.loads(line)
            files = [os.memfd_create(name) for name in ("in", "out", "err")]
            os.write(files[0], call["input"].encode())
            os.lseek(files[0], 0, os.SEEK_SET)
            child = os.fork()
            if not child:
                for number, file in enumerate(files):
                    os.dup2(file, number)
                    os.close(file)
                os.close(requests.fileno())
                os.close(replies.fileno())
                os.chdir(call["cwd"])
                sys.stdin = open(0, encoding="utf-8", closefd=False)
                return sys.stdin.read()
            code = os.waitstatus_to_exitcode(os.waitpid(child, 0)[1])
            said = []
            for file in files:
                os.lseek(file, 0, os.SEEK_SET)
                with os.fdopen(file, encoding="utf-8", errors="replace") as text:
                    said.append(text.read())
            print(json.dumps([code, *said[1:]]), file=replies, flush=True)
        os._exit(0)


def serve() -> None:
    """Тело заготовки: файл из доводов исполняется как __main__, до чтения stdin.

    Вход guard_entry.py (его довод — файл сторожа) читает stdin раньше, чем грузит сторожа, и каждый потомок
    грузил бы его сам. Поэтому сторожа грузит заготовка — функцией самого входа, а main() получает готового."""
    main = sys.modules["__main__"]
    path = sys.argv[1]
    del sys.argv[0]
    sys.path[0] = os.path.dirname(os.path.abspath(path))
    main.__file__ = path
    sys.stdin = _Calls()
    with open(path, "rb") as source:
        code = compile(source.read(), path, "exec")
    if len(sys.argv) == 1:
        exec(code, main.__dict__)
        return
    main.__name__ = "guard_entry"
    exec(code, main.__dict__)
    judge = main.load(os.path.realpath(sys.argv[1]))
    main.load = lambda path: judge
    sys.exit(main.main())


class Template:
    def __init__(self, argv: list[str], env: dict):
        here = str(pathlib.Path(__file__).resolve().parent)
        self.process = subprocess.Popen([argv[0], "-c", _SERVER, here, *argv[1:]], stdin=subprocess.PIPE,
                                        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
                                        encoding="utf-8", env=env, process_group=0)

    def run(self, given: str, cwd: str) -> tuple[int, str, str] | None:
        """None — заготовка до чтения stdin не дошла: такой сторож судится только запуском с нуля."""
        try:
            print(json.dumps({"input": given, "cwd": cwd}), file=self.process.stdin, flush=True)
            answer = self.process.stdout.readline()
        except BrokenPipeError:
            return None
        return tuple(json.loads(answer)) if answer else None

    def close(self) -> None:
        os.killpg(self.process.pid, signal.SIGKILL)     # вместе с зависшим случаем: он пережил бы заготовку
        self.process.wait()


def _key(argv: list[str], env: dict) -> tuple:
    """Всё, что сторож читает при загрузке, а проба меняет между случаями: окружение, файлы сторожа и настроек."""
    read = [*argv[1:], env.get("HARNESS_INSTALL_CONF", ""), env.get("HARNESS_CONF", "")]
    texts = [path.read_bytes() if path.is_file() else None for path in map(pathlib.Path, read)]
    return tuple(argv), tuple(sorted(env.items())), *texts


def _drop_oldest(keep: int) -> None:
    while len(_templates) > keep:
        _templates.pop(next(iter(_templates))).close()


atexit.register(_drop_oldest, 0)


def run(argv: list[str], given: str, env: dict | None = None, cwd: str | None = None) -> subprocess.CompletedProcess:
    """Как subprocess.run(argv, input=given, text=True, capture_output=True, env=env, cwd=cwd)."""
    def cold() -> subprocess.CompletedProcess:
        return subprocess.run(argv, input=given, capture_output=True, text=True, env=env, cwd=cwd)

    full = dict(os.environ) if env is None else env
    if full.get("HARNESS_GUARD_NOLOG") != "1":
        return cold()       # вызов пишет журналы: повтор ради сверки удвоил бы след, который судит проба
    key = _key(argv, full)
    if key not in _seen:
        done = cold()
        _seen[key] = {done.returncode}
        return done
    if key not in _templates:
        _drop_oldest(KEPT - 1)
        _templates[key] = Template(argv, full)
    answer = _templates[key].run(given, cwd or os.getcwd())
    if answer is None:
        return cold()
    code, out, err = answer
    if code in _seen[key]:
        return subprocess.CompletedProcess(argv, code, out, err)
    done = cold()
    _seen[key].add(done.returncode)
    if done.returncode == code:
        return done
    raise RuntimeError(f"запуск с нуля дал код {done.returncode}, fork заготовки — {code}: {given[:200]}")


def _part(part, out, err, answer) -> None:
    """Потомок: часть целиком, итог — в answer. Выход мимо atexit: двор пробы убирает родитель."""
    code = 1
    _templates.clear()      # заготовки родителя — его: общий канал смешал бы ответы двух частей
    try:
        os.dup2(out.fileno(), 1)
        os.dup2(err.fileno(), 2)
        json.dump(part(), answer)
        answer.flush()
        code = 0
    except BaseException:
        traceback.print_exc()
    finally:
        _drop_oldest(0)
        sys.stdout.flush()
        sys.stderr.flush()
        os._exit(code)


def spread(parts):
    """Ответ каждой части по порядку списка, её вывод — перед ответом; None — часть оборвалась и названа ПЛОХО."""
    waiting, running, done, spent = list(enumerate(parts)), {}, {}, {}
    shown = 0
    sys.stdout.flush()
    sys.stderr.flush()
    try:
        while shown < len(parts):
            while waiting and len(running) < WORKERS:
                number, part = waiting.pop(0)
                files = [tempfile.TemporaryFile("w+", encoding="utf-8", errors="replace") for _ in range(3)]
                began, child = time.monotonic(), os.fork()
                if not child:
                    _part(part, *files)
                running[child] = number, began, files
            child, status = os.wait()
            number, began, files = running.pop(child)
            spent[number], done[number] = time.monotonic() - began, (status, files)
            while shown in done:
                status, (out, err, answer) = done.pop(shown)
                for file, target in ((err, sys.stderr), (out, sys.stdout)):
                    file.seek(0)
                    target.write(file.read())
                    target.flush()
                shown += 1
                answer.seek(0)
                said = answer.read()
                if status or not said:
                    print(f"  ПЛОХО часть {shown} пробы оборвалась, итога нет (статус {status})")
                yield None if status or not said else json.loads(said)
    finally:
        for child in running:
            os.kill(child, signal.SIGTERM)
    slowest = sorted(spent.items(), key=lambda row: -row[1])[:8]
    print("\nдолгие части: " + ", ".join(f"{number + 1} — {seconds:.0f} с" for number, seconds in slowest))


def run_parts(parts) -> tuple[int, int]:
    """(неудач, путей) всех частей; часть без итога — неудача, а не тишина."""
    bad = total = 0
    for answer in spread(parts):
        part_bad, part_total = answer or (1, 0)
        bad, total = bad + part_bad, total + part_total
    return bad, total


def check_slow_git() -> tuple[int, int]:
    """(неудач, путей). Под нагрузкой git status отвечает дольше 5 с: свой закоммиченный сценарий, который знает
    путь секретов, остаётся своим, а не чтением секрета. Срок суда с запасом, как у прочих случаев."""
    here = pathlib.Path(__file__).resolve().parent
    call = {"tool_name": "Bash", "agent_id": "a-proba", "tool_input": {"command": "python3 scripts/remote-run.py готов"}}
    with tempfile.TemporaryDirectory(prefix="slow-git-") as folder:
        stub = pathlib.Path(folder, "git")
        stub.write_text(f'#!/bin/sh\ncase "$*" in *status*) sleep 6 ;; esac\nexec {shutil.which("git")} "$@"\n', encoding="utf-8")
        stub.chmod(0o755)
        done = run(["python3", str(here / "guard_entry.py"), str(here / "guard_bash.py"), "100"], json.dumps(call),
                   {**os.environ, "PATH": f"{folder}:{os.environ['PATH']}"})
    ok = done.returncode == 40
    print(f"  {'ок ' if ok else 'ПЛОХО'} git молчит 6 с, свой сценарий пропущен (код входа {done.returncode}): {'' if ok else done.stderr[:300]!r}")
    return int(not ok), 1


def check_failed_git() -> tuple[int, int]:
    """(неудач, путей). git не ответил до срока суда или упал на status: незакоммиченный сценарий, который знает
    каталог секретов, — отказ, а не пропуск: пустой ответ упавшего git не значит «файл не изменён»."""
    here, bad = pathlib.Path(__file__).resolve().parent, 0
    call = {"tool_name": "Bash", "tool_input": {"command": "python3 scripts/own.py"}}
    cases = (("git молчит дольше срока суда", "*rev-parse*) exec sleep 100", "12", "не успел рассудить"),
             ("git status упал", "*status*) exit 128", "100", "Чтение файла секрета"))
    with tempfile.TemporaryDirectory(prefix="slow-git-") as folder:
        tree, stub, passport = (pathlib.Path(folder, name) for name in ("tree", "git", "install.conf"))
        (tree / "scripts").mkdir(parents=True)
        own = tree / "scripts/own.py"
        own.write_text("print(1)\n", encoding="utf-8")
        for step in (["init", "-q"], ["add", "-A"], ["-c", "user.name=p", "-c", "user.email=p@localhost", "commit", "-qm", "p"]):
            subprocess.run(["git", "-C", str(tree), *step], check=True, capture_output=True)
        own.write_text(f"print(open('{folder}/klyuchi/k').read())\n", encoding="utf-8")
        passport.write_text(f'LOG_DIR="{folder}/log"\nSECRETS_DIR="{folder}/klyuchi"\nPROJECT_DIR="{tree}"\n', encoding="utf-8")
        env = {**os.environ, "PATH": f"{folder}:{os.environ['PATH']}", "HARNESS_INSTALL_CONF": str(passport), "HARNESS_GUARD_NOLOG": "1"}
        for name, answer, limit, word in cases:
            stub.write_text(f'#!/bin/sh\ncase "$*" in {answer} ;; esac\nexec {shutil.which("git")} "$@"\n', encoding="utf-8")
            stub.chmod(0o755)
            done = subprocess.run(["python3", str(here / "guard_entry.py"), str(here / "guard_bash.py"), limit], cwd=tree,
                                  input=json.dumps(call), env=env, capture_output=True, text=True, timeout=200)
            ok = done.returncode == 42 and word in done.stderr
            bad += not ok
            print(f"  {'ок ' if ok else 'ПЛОХО'} {name}: чтение секрета не пропущено (код входа {done.returncode}): {'' if ok else done.stderr[:300]!r}")
    return bad, len(cases)
