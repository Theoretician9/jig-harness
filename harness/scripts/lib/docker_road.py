"""Дорога к docker для python: один вызов docker_road.sh с пределом времени.

Предел держит этот модуль, а не subprocess.run: процесс двери идёт от другого пользователя, сигнал ему
ядро не пропустит, и subprocess.run дождался бы его конца и бросил PermissionError. Вызвавший в любом
случае ловит TimeoutExpired и получает её не позже предела с запасом DOOR_GRACE_S.
"""
import subprocess
from pathlib import Path

ROAD = ("/bin/sh", str(Path(__file__).resolve().parent / "docker_road.sh"))
# Дверь снимает своего клиента сама, по тому же пределу: запас — на её уборку.
DOOR_GRACE_S = 5


def run(args, timeout, env=None):
    """Как subprocess.run([docker, *args], capture_output=True, text=True); вход закрыт."""
    command = ["docker", *args]
    process = subprocess.Popen([*ROAD, "--limit", f"{timeout:g}", *args], stdin=subprocess.DEVNULL,
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env)
    try:
        out, err = process.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        stop(process)
        raise subprocess.TimeoutExpired(command, timeout) from None
    except BaseException:
        stop(process)
        raise
    return subprocess.CompletedProcess(command, process.returncode, out, err)


def stop(process):
    try:
        process.kill()
    except PermissionError:
        pass
    try:
        process.wait(timeout=DOOR_GRACE_S)
    except subprocess.TimeoutExpired:
        pass
    process.stdout.close()
    process.stderr.close()
