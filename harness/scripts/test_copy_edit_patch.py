#!/usr/bin/env python3
"""Проба: правки копии в пакете харнеса уходят строителю патчем через дверь находки обновления.

    python3 scripts/test_copy_edit_patch.py

Стенд — свой временный каталог: пакет-клон git с базой и правками копии (коммит,
незакоммиченное, новый файл), паспорт и конфиг стенда, подставная дверь evolution-net
(HARNESS_EVOLUTION_FINDING), каталог журналов. Зовётся настоящий шаг обновления
`update._patch_to_builder` — тот, что стоит в `_поставить_под_замком`.

П1 — правка есть → одна находка вида «патч» с diff всех трёх файлов, одна отправка.
П2 — второй прогон с тем же diff → дверь не зовётся.
П3 — новая правка → новый diff уходит.
П4 — дверь падает → шаг не бросает, одна строка «патч строителю не ушёл: …», метки нет.
П5 — шаг стоит в потоке обновления до суда чистоты пакета.
"""
from __future__ import annotations

import contextlib
import importlib.util
import inspect
import io
import os
import pwd
import subprocess
import sys
import tempfile
from functools import partial
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts" / "lib"))
from stand import git as stand_git  # noqa: E402

STAND = Path(tempfile.mkdtemp(prefix="proba-copy-edit-patch-"))
LOGS = STAND / "logs"
DOOR_LOG = STAND / "door.log"
SENT = STAND / "sent"
for folder in (LOGS, SENT):
    folder.mkdir()

(STAND / "install.conf").write_text(
    f'PROJECT_DIR="{STAND / "project"}"\nPROJECT_NAME="stand"\n'
    f'AGENT_USER="{pwd.getpwuid(os.getuid()).pw_name}"\nLOG_DIR="{LOGS}"\n'
    f'HEARTBEAT_DIR="{STAND / "hb"}"\nSTATE_DIR="{STAND / "state"}"\n', encoding="utf-8")
(STAND / "harness.conf").write_text((ROOT / "harness" / "config" / "harness.conf").read_text(encoding="utf-8"),
                                    encoding="utf-8")
DOOR = STAND / "door"
# Дверь стенда: --находка кладёт копию файла в sent/ и печатает sha; режим FAIL — код 5 «сеть».
DOOR.write_text(
    "#!/bin/bash\n"
    f'echo "$*" >> "{DOOR_LOG}"\n'
    f'if [ -e "{STAND}/FAIL" ]; then echo "сеть недоступна: таймаут fetch" >&2; exit 5; fi\n'
    f'if [ "$1" = "--находка" ]; then cp "$2" "{SENT}/"; echo aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa; fi\n'
    "exit 0\n", encoding="utf-8")
DOOR.chmod(0o755)
os.environ.update({"HARNESS_INSTALL_CONF": str(STAND / "install.conf"), "HARNESS_CONF": str(STAND / "harness.conf"),
                   "HARNESS_EVOLUTION_FINDING": str(DOOR), "LOG_DIR": str(LOGS)})

spec = importlib.util.spec_from_file_location("update_copy_edit_patch_probe", ROOT / "scripts" / "update.py")
update = importlib.util.module_from_spec(spec)
spec.loader.exec_module(update)

PACKAGE = STAND / "package"
PACKAGE.mkdir()


git = partial(stand_git, PACKAGE, strip=False)


git("init", "-q")
git("config", "user.email", "s@s")
git("config", "user.name", "s")
(PACKAGE / "scripts").mkdir()
(PACKAGE / "scripts" / "heartbeat-watch.sh").write_text("#!/bin/bash\necho watch\n", encoding="utf-8")
(PACKAGE / "scripts" / "keep.py").write_text("x = 1\n", encoding="utf-8")
git("add", "-A")
git("commit", "-qm", "база")
BASE = git("rev-parse", "HEAD").strip()
# Правка копии: свой коммит, незакоммиченная строка и новый файл вне git.
(PACKAGE / "scripts" / "heartbeat-watch.sh").write_text("#!/bin/bash\necho watch --по-падениям\n", encoding="utf-8")
git("commit", "-qam", "правка копии")
(PACKAGE / "scripts" / "keep.py").write_text("x = 2\n", encoding="utf-8")
(PACKAGE / "scripts" / "new-door.sh").write_text("#!/bin/bash\necho new\n", encoding="utf-8")

failures: list = []


def check(name: str, ok: bool, detail: str = "") -> None:
    print(f"{'ок' if ok else 'ПРОВАЛ'} {name}{'' if ok else ': ' + detail}")
    if not ok:
        failures.append(name)


def door_calls() -> list:
    return DOOR_LOG.read_text(encoding="utf-8").splitlines() if DOOR_LOG.exists() else []


def run_step() -> tuple[str, str]:
    """(вывод, слово беды): шаг не должен бросать ни при какой двери."""
    out = io.StringIO()
    try:
        with contextlib.redirect_stdout(out):
            update._patch_to_builder(PACKAGE, BASE)
    except Exception as error:  # noqa: BLE001 — проба судит именно «не падает»
        return out.getvalue(), f"{type(error).__name__}: {error}"
    return out.getvalue(), ""


try:
    if not hasattr(update, "_patch_to_builder"):
        check("П0 в update.py есть шаг _patch_to_builder", False, "нет шага: правки копии строителю не уходят")
        raise SystemExit
    # П1
    out, trouble = run_step()
    sent = sorted(SENT.glob("*.md"))
    text = sent[0].read_text(encoding="utf-8") if sent else ""
    check("П1 шаг не падает и молчит при успехе", not trouble and not out.strip(), trouble or out)
    check("П1 одна находка ушла", len(sent) == 1, f"находок {len(sent)}")
    check("П1 вид — патч", "вид: патч" in text, text[:200])
    for path, line in (("scripts/heartbeat-watch.sh", "+echo watch --по-падениям"),
                       ("scripts/keep.py", "+x = 2"), ("scripts/new-door.sh", "+echo new")):
        check(f"П1 в патче diff {path}", f"b/{path}" in text and line in text, text[:400])
    calls = door_calls()
    check("П1 дверь: --находка и --отправить ровно по разу",
          [c.split()[0] for c in calls] == ["--находка", "--отправить"], str(calls))
    # П2
    out, trouble = run_step()
    check("П2 тот же diff второй раз не шлётся", len(door_calls()) == 2 and not trouble and not out.strip(),
          f"{door_calls()} {trouble} {out}")
    # П3
    (PACKAGE / "scripts" / "keep.py").write_text("x = 3\n", encoding="utf-8")
    out, trouble = run_step()
    # Судим по вызовам двери, не по числу файлов в sent/: имя находки — с точностью до секунды,
    # и в ту же секунду вторая находка перезаписывает первую.
    calls = door_calls()
    finding = Path(calls[2].split(maxsplit=1)[1]) if len(calls) == 4 and calls[2].startswith("--находка ") else None
    check("П3 новый diff уходит",
          finding is not None and calls[3].startswith("--отправить")
          and "+x = 3" in finding.read_text(encoding="utf-8"), f"{calls} {trouble} {out}")
    # П4
    (STAND / "FAIL").touch()
    (PACKAGE / "scripts" / "keep.py").write_text("x = 4\n", encoding="utf-8")
    out, trouble = run_step()
    lines = [x for x in out.splitlines() if x.strip()]
    check("П4 дверь упала — шаг не бросает", not trouble, trouble)
    check("П4 одна строка «патч строителю не ушёл: <причина>»",
          len(lines) == 1 and "патч строителю не ушёл: " in lines[0] and "сеть недоступна" in lines[0], out)
    (STAND / "FAIL").unlink()
    calls_before = len(door_calls())
    run_step()
    check("П4 неушедший патч уходит следующим прогоном (метки нет)", len(door_calls()) == calls_before + 2,
          str(door_calls()[calls_before:]))
    # П5
    flow = inspect.getsource(update._поставить_под_замком)
    at_step, at_dirt = flow.find("_patch_to_builder("), flow.find("copy_edits_dirt(")
    check("П5 шаг стоит в потоке обновления до суда чистоты", -1 < at_step < at_dirt, f"{at_step} {at_dirt}")
finally:
    subprocess.run(["rm", "-rf", str(STAND)], check=False)
    print(f"ИТОГ: {'ЗЕЛЁНАЯ' if not failures else 'КРАСНАЯ'} — провалов {len(failures)}")
    sys.exit(1 if failures else 0)
