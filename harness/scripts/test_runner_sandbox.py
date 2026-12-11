#!/usr/bin/env python3
"""test_runner_sandbox.py — проба коробки runner: HOME и SHELL коробки, уборка runner-job, сборщик без run/<id>.

Дефекты найдены разбором тени (10.12): на runner красны «сторож команд» и «хакатон: ворота», а
уборка соседнего старта снесла итог прогона, который сборщик только что положил.

Случаи и поломка, которая оставит их ЗЕЛЁНЫМИ (дыра, названная заранее):
  (д) HOME коробки: у runner-sN в passwd HOME=/nonexistent, и TemporaryDirectory(dir=~) в пробах
      падает FileNotFoundError. Ступень runner-run на стенде (RUNNER_STAND_ROOT, HOME=/nonexistent)
      видит HOME внутри рабочего каталога коробки (run/<id>/w, не в w/project — грязнил бы дерево
      ворот), каталог есть и в него пишется.
      Зелёной оставит: HOME, поставленный только стенду (дверь RUNNER_STAND_ROOT), а не юниту, —
      проба судит тело runner-run, а не строку systemd-run.
      Там же SHELL: у runner-sN в passwd /usr/sbin/nologin, systemd кладёт его в SHELL юнита, а tmux
      исполняет команду панели через $SHELL -c — панель умирает сразу, и свой сервер пробы не живёт
      («no server running», красны «потеря сокета» и «аккаунт: переключение смены», 11.12).
      Ступень при SHELL=/usr/sbin/nologin получает оболочку, что исполняет -c.
      Зелёной оставит: SHELL, поставленный только при пустом SHELL окружения, — стенд даёт nologin.
  (у) уборка runner-job (sweep): возраст — по mtime итога results/<id>, а не по эпохе в id; id с
      загруженным юнитом не трогается. Итог со старым id и свежим mtime (сборщик только что
      переименовал его) переживает уборку вместе с run/<id>; итог со старым mtime снимается (сторож
      против «не убирать ничего»); id, чей юнит загружен (подставной systemctl), не тронут.
      Зелёной оставит: уборка, что судит mtime run/<id> вместо итога, — у свежего прогона они
      оба свежие.
  (с) runner-collect: run/<id> снят между rename итога и rmtree(run) (уборка соседа, случай
      10.12 06:30) — код 0, итог на месте, jobs/<id> снят.
      Зелёной оставит: сборщик, что глотает любое исключение целиком, — итог проверяется отдельно.

Без root и без systemd: стенды — свои временные каталоги, systemctl — подставной в PATH.

Дверь под мутацию копии: HARNESS_RUNNER_DIR (каталог кода runner, по умолчанию harness/runner рядом).

    python3 scripts/test_runner_sandbox.py
Код возврата: 0 — все случаи ок, 1 — есть ПЛОХО.
"""
from __future__ import annotations

import importlib.machinery
import importlib.util
import io
import json
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import time
from contextlib import redirect_stderr
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPTS / "lib"))
sys.dont_write_bytecode = True
from selftest_cases import Cases  # noqa: E402

RUNNER_DIR = Path(os.environ.get("HARNESS_RUNNER_DIR") or SCRIPTS.parent / "harness" / "runner")
DAY_NS = 86400 * 10**9


def load(name: str):
    loader = importlib.machinery.SourceFileLoader(name.replace("-", "_") + "_sandbox", str(RUNNER_DIR / name))
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
    loader.exec_module(module)
    return module


def stand_env(stand: Path, **extra: str) -> dict:
    env = {k: v for k, v in os.environ.items() if k != "SUDO_USER" and not k.startswith("RUNNER_")}
    env.update(RUNNER_STAND_ROOT=str(stand), **extra)
    return env


# ---- (д) HOME коробки ----

def home_cases(check, tmp: Path) -> None:
    run_id = "box-1-1"
    run = tmp / "run" / run_id
    for name in ("etc-harness", "w/project", "out"):
        (run / name).mkdir(parents=True)
    script = 'echo "HOME=$HOME"; touch "$HOME/проба-записи"; "$SHELL" -c "echo SHELL-c-исполнен"'
    job = {"ступени": [{"имя": "пробы", "команда": ["sh", "-c", script]}], "потолки_с": {"пробы": 30}}
    (run / "etc-harness" / "задание.json").write_text(json.dumps(job, ensure_ascii=False), encoding="utf-8")
    done = subprocess.run([sys.executable, str(RUNNER_DIR / "runner-run"), run_id], capture_output=True,
                          text=True, timeout=60, env=stand_env(tmp, HOME="/nonexistent", SHELL="/usr/sbin/nologin"))
    log = run / "out" / "вывод-пробы.log"
    text = log.read_text(encoding="utf-8") if log.is_file() else ""
    seen = next((line[5:] for line in text.splitlines() if line.startswith("HOME=")), "")
    home = Path(seen).resolve() if seen.startswith("/") else None
    w = (run / "w").resolve()
    inside = home is not None and w in home.parents and (w / "project") not in (home, *home.parents)
    check("(д) runner-run: ступень прошла (код 0)", 0, done.returncode)
    check("(д) HOME ступени — внутри run/<id>/w, не в w/project", (True, seen), (inside, seen))
    check("(д) HOME создан и записываем", (True, True),
          (bool(home and home.is_dir()), bool(home and (home / "проба-записи").is_file())))
    check("(д) SHELL ступени исполняет -c при nologin в passwd (tmux поднимает панель через $SHELL)",
          True, "SHELL-c-исполнен" in text.splitlines())


# ---- (у) уборка runner-job ----

def fake_systemctl(bin_dir: Path, loaded_id: str) -> None:
    """systemctl show -p LoadState runner-<id>.service: loaded только у loaded_id."""
    bin_dir.mkdir()
    path = bin_dir / "systemctl"
    path.write_text('#!/bin/sh\ncase "$*" in\n'
                    f'  *runner-{loaded_id}.service*) echo LoadState=loaded ;;\n'
                    '  *) echo LoadState=not-found ;;\nesac\n', encoding="utf-8")
    path.chmod(0o755)


def put_run(root: Path, run_id: str, age_sec: float) -> None:
    """results/<id>/итог.json и run/<id>/out с mtime «age_sec назад»."""
    stamp = time.time() - age_sec
    for where in (root / "results" / run_id, root / "run" / run_id / "out"):
        where.mkdir(parents=True)
    (root / "results" / run_id / "итог.json").write_text("{}", encoding="utf-8")
    for path in (root / "results" / run_id / "итог.json", root / "results" / run_id,
                 root / "run" / run_id / "out", root / "run" / run_id):
        os.utime(path, (stamp, stamp))


def sweep_cases(check, tmp: Path) -> None:
    job = load("runner-job")
    now_ns = time.time_ns()
    old_id = f"h-1-{now_ns - 2 * DAY_NS}"        # старый id, итог только что положен
    gone_id = f"h-2-{now_ns - 2 * DAY_NS}"       # старый id, итог старый
    loaded_id = f"h-3-{now_ns - 2 * DAY_NS}"     # старый id и итог, юнит загружен
    root = tmp / "srv"
    (root / "jobs").mkdir(parents=True)
    put_run(root, old_id, 0)
    put_run(root, gone_id, 2 * 86400)
    put_run(root, loaded_id, 2 * 86400)
    fake_systemctl(tmp / "bin", loaded_id)
    saved = os.environ["PATH"]
    os.environ["PATH"] = f"{tmp / 'bin'}:{saved}"
    try:
        job.sweep(root, now_ns)
    finally:
        os.environ["PATH"] = saved

    def kept(run_id: str) -> tuple[bool, bool]:
        return (root / "results" / run_id).is_dir(), (root / "run" / run_id).is_dir()

    check("(у) старый id, свежий итог: results/<id> и run/<id> пережили уборку", (True, True), kept(old_id))
    check("(у) старый id, старый итог: снят (уборка не выключена)", (False, False), kept(gone_id))
    check("(у) старый id, юнит загружен: не тронут", (True, True), kept(loaded_id))


# ---- (с) runner-collect без run/<id> ----

def collect_cases(check, tmp: Path) -> None:
    collect = load("runner-collect")
    run_id = "box-2-2"
    root = tmp / "srv"
    shas = {key: str(n) * 40 for n, key in enumerate(("основа", "предмет", "база", "пакет"), 1)}
    job = {"id": run_id, "вид": "ворота", **shas, "паспорт": {"sha": "5" * 64},
           "ступени": [{"имя": "pre-commit"}], "потолки_с": {"pre-commit": 900}}
    (root / "jobs").mkdir(parents=True)
    job_path = root / "jobs" / run_id
    job_path.write_text(json.dumps(job, ensure_ascii=False), encoding="utf-8")
    run = root / "run" / run_id
    (run / "out").mkdir(parents=True)
    (run / "out" / "ступени.jsonl").write_text('{"имя": "pre-commit", "код": 124}\n', encoding="utf-8")
    (root / "conf").mkdir()
    (root / "conf" / "runner.yaml").write_text("RUNNER_RESULT_MAX_MB: 1\n", encoding="utf-8")

    # Уборка соседа снимает run/<id> ровно между rename итога и rmtree(run): сборщик снимает
    # jobs/<id> последним перед rmtree, туда и встаёт подмена.
    real_unlink = pathlib.Path.unlink

    def unlink_then_sweep(self, *args, **kwargs):
        real_unlink(self, *args, **kwargs)
        if self == job_path:
            shutil.rmtree(run)

    saved_argv, saved_env = sys.argv, dict(os.environ)
    sys.argv = ["runner-collect", run_id]
    os.environ.update(RUNNER_STAND_ROOT=str(root), SERVICE_RESULT="timeout", EXIT_CODE="killed",
                      EXIT_STATUS="TERM")
    os.environ.pop("SUDO_USER", None)
    pathlib.Path.unlink = unlink_then_sweep
    err = io.StringIO()
    try:
        with redirect_stderr(err):
            code = collect.main()
    except Exception as why:
        code = f"исключение {type(why).__name__}"
    finally:
        pathlib.Path.unlink = real_unlink
        sys.argv = saved_argv
        os.environ.clear()
        os.environ.update(saved_env)
    result = root / "results" / run_id / "итог.json"
    verdict = json.loads(result.read_text(encoding="utf-8")).get("исход") if result.is_file() else None
    check("(с) run/<id> снят соседом: код 0", 0, code)
    check("(с) итог на месте, исход «предел», jobs/<id> снят", ("предел", False), (verdict, job_path.exists()))


def main() -> int:
    cases = Cases()
    for part in (home_cases, sweep_cases, collect_cases):
        with tempfile.TemporaryDirectory() as tmp:
            try:
                part(cases.check, Path(tmp))
            except Exception as why:  # поломка части — ПЛОХО, а не обрыв пробы
                cases.check(f"{part.__name__} без исключения", None, f"{type(why).__name__}: {why}")
    print(f"test_runner_sandbox: {'зелёный' if cases.ok else 'КРАСНЫЙ'} "
          f"(путей {cases.paths}, ПЛОХО {cases.failures})")
    return 0 if cases.ok else 1


if __name__ == "__main__":
    sys.exit(main())
