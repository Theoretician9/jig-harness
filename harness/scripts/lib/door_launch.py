"""Запуск двери укладки в пробе: свой процесс через fork от уже загруженного интерпретатора.

Зовёт scripts/test_layout_door.py. Байткод соседей двери лежит во временном каталоге прогона,
в дереве следов нет.
"""
import atexit
import functools
import os
import select
import shutil
import signal
import sys
import tempfile
import traceback
import types
import urllib.request  # noqa: F401 — дверь тянет его через owner_word: загружен здесь — готов и в потомке
from pathlib import Path

import demon_parts  # noqa: F401 — разбор дерева при загрузке дорог, потомок получает готовый
import yaml  # noqa: F401 — нужен двери


@functools.cache
def door_code(door: Path):
    return compile(door.read_bytes(), str(door), "exec")


@functools.cache
def bytecode_dir() -> str:
    """Общий на прогон байткод соседей двери: в свежем дереве его нет, и каждый запуск собирал бы его заново."""
    path = tempfile.mkdtemp(prefix="layout-door-probe-")
    atexit.register(shutil.rmtree, path, ignore_errors=True)
    return path


def become_door(door: Path, args: list, env: dict, out: int, err: int, bytecode: str) -> None:
    """В потомке: дверь главным модулем, со своими доводами, окружением и выводом. Назад не возвращается."""
    code = 1
    try:
        os.dup2(out, 1)
        os.dup2(err, 2)
        sys.stdout = open(1, "w", encoding="utf-8", closefd=False)
        sys.stderr = open(2, "w", encoding="utf-8", errors="backslashreplace", closefd=False)
        os.environ.clear()
        os.environ.update(env)
        sys.pycache_prefix = bytecode
        lib = str(door.parent / "lib") + os.sep
        for name, module in list(sys.modules.items()):
            # demon_parts читает только код своего дерева; прочие соседи смотрят в окружение — их дверь грузит сама.
            if name != "demon_parts" and (getattr(module, "__file__", None) or "").startswith(lib):
                del sys.modules[name]
        sys.path[:] = [str(door.parent), *(p for p in sys.path if not p.startswith(str(door.parent)))]
        sys.argv = [str(door), *args]
        main_module = types.ModuleType("__main__")
        main_module.__file__ = str(door)
        sys.modules["__main__"] = main_module
        exec(door_code(door), main_module.__dict__)
        code = 0
    except SystemExit as leave:
        code = leave.code if isinstance(leave.code, int) else int(leave.code is not None)
        if isinstance(leave.code, str):
            print(leave.code, file=sys.stderr)
    except BaseException:  # noqa: BLE001 — трассу дверь обязана показать так же, как отдельный процесс
        traceback.print_exc()
    finally:
        sys.stdout.flush()
        sys.stderr.flush()
        os._exit(code & 0xFF)


def run_door(door: Path, args: list, env: dict, limit_s: float) -> tuple:
    """(код, вывод, ошибки); код None — не уложилась в срок.

    Процесс свой, но от готового интерпретатора: старт python и импорт стоили дороже самой укладки."""
    door_code(door)
    bytecode = bytecode_dir()
    sys.stdout.flush()
    with tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err:
        pid = os.fork()
        if pid == 0:
            become_door(door, args, env, out.fileno(), err.fileno(), bytecode)
        watch = os.pidfd_open(pid)
        late = not select.select([watch], [], [], limit_s)[0]
        os.close(watch)
        if late:
            os.kill(pid, signal.SIGKILL)
        rc = os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1])
        said = []
        for stream in (out, err):
            stream.seek(0)
            said.append(stream.read().decode("utf-8"))
    return (None, said[0], f"{said[1]}\nТАЙМАУТ {limit_s} с") if late else (rc, *said)
