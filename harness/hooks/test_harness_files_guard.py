#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Проба сторожа файлов харнеса у копии (scripts/hooks/harness_files_guard.py).

Стенд (свой mktemp) — проект с описью раскладки .layout-manifest: scripts/x.py,
scripts/hooks/h.py, harness/self/instance.yaml и harness/self/core.json в описи; слой копии — настоящий
harness/config/copy-layer.yaml, положенный в стенд. Конфиг установки — свой файл
через HARNESS_CONF; ключ EVOLUTION_ROLE из окружения снят.

  копия (EVOLUTION_ROLE=copy): Write scripts/x.py — отказ, в тексте три двери
    (только для чтения; находка строителю в HarnessEvolution; слой копии — сперва
    ближайшее место: место слоя в том же каталоге, иначе новый файл рядом вне описи;
    правка самого файла уходит строителю патчем, раскладка её удерживает);
    Bash: sed -i, перенаправление, cp, mv, python write_text в файл описи — отказ;
    память/, STATE.md, .tasks/, instance.yaml (в описи, но в слое), новый файл
    вне описи, журнал вне проекта, чтение файла харнеса — проходят.
  хозяин (EVOLUTION_ROLE=host): те же записи в файлы описи — проходят.
  файлы сторожа команд: проходит одна правка — после которой файл побайтно равен последнему
    коммиту, и со следом в журнале; любая другая — отказ с отличиями. git молчит или след не
    записан — отказ.
  слой: каждая маска — путь, который раскладка не снимает (ярус ≠ 0 в layout_manifest).

Какая поломка оставит пробу зелёной? «Признак хозяина не читается, всегда копия» —
краснеет хозяин. «Всегда хозяин» — краснеют отказы. «Слой не читается» — краснеет
instance.yaml. «Bash не разбирается» — краснеет sed -i. Отказ без двери — краснеет
текст. Двери проб: HARNESS_FILES_GUARD_UNDER_TEST (копия хука для мутации).
Итог: «итог: N случаев, плохо M», код 0/1.
"""
from __future__ import annotations

import atexit
import fnmatch
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
import zipfile
from pathlib import Path

import yaml

HERE = Path(__file__).resolve().parent
HOOK = Path(os.environ.get("HARNESS_FILES_GUARD_UNDER_TEST") or HERE / "harness_files_guard.py")
SETTINGS = next((p for p in (HERE.parent.parent / ".claude" / "settings.json", HERE / "project-settings.json")
                 if p.is_file()), None)
# Срок git судит один случай; в остальных он под нагрузкой подменял бы вердикт.
PATIENCE = 300
PROJECT = HERE.parent.parent
LAYER = PROJECT / "harness" / "config" / "copy-layer.yaml"
sys.path.insert(0, str(HERE.parent / "lib"))
import layout_manifest  # noqa: E402

STAND = Path(tempfile.mkdtemp(prefix="harness-files-guard-"))
atexit.register(shutil.rmtree, STAND, ignore_errors=True)
ROOT = STAND / "proj"
LAID = ["scripts/x.py", "scripts/hooks/h.py", "scripts/lib/l.py", "harness/self/instance.yaml", "harness/self/core.json"]
for rel in LAID + ["память/MEMORY.md", "STATE.md"]:
    (ROOT / rel).parent.mkdir(parents=True, exist_ok=True)
    (ROOT / rel).write_text("x\n", encoding="utf-8")
(ROOT / "harness" / "config").mkdir(parents=True, exist_ok=True)
shutil.copy(LAYER, ROOT / "harness" / "config" / "copy-layer.yaml")
TRACE = STAND / "log" / "guard_exceptions.log"
TRACE.parent.mkdir()
rows = "".join(f"{'0' * 40}\tscripts\t{rel}\n" for rel in sorted(LAID))
(ROOT / ".layout-manifest").write_text(
    f"# layout-manifest 2\n# пакет -\n{rows}# оставлено\n", encoding="utf-8")
CONF = {role: STAND / f"harness-{role}.conf" for role in ("copy", "host")}
for role, path in CONF.items():
    path.write_text(f'EVOLUTION_ROLE="{role}"\n', encoding="utf-8")
X = str(ROOT / "scripts" / "x.py")
LAYER_PLACES = [p["место"] for p in yaml.safe_load(LAYER.read_text(encoding="utf-8"))["места"]]
DOOR_WORDS = ["только для чтения", "HarnessEvolution", "находки/<сервер>/<ГГГГ-ММ-ДД>-<суть>.md",
              "python3 scripts/evolution-net.py --находка <файл>",
              "python3 scripts/evolution-net.py --отправить <sha>", "README",
              "это файл харнеса", "Своё — в слой: новый файл вне описи: scripts/<своё>.py",
              "строителю патчем", "раскладка её удержит"] + LAYER_PLACES
INSTANCE_PLACE = next(p for p in LAYER_PLACES if p.startswith("harness/self/instance.yaml"))

checked = failed = 0
PATIENT = None


def check(name: str, ok: bool, details: str = "") -> None:
    global checked, failed
    checked += 1
    if ok:
        print(f"  ок    {name}")
    else:
        failed += 1
        print(f"  ПЛОХО {name} — {details[:400]}")


def patient_hook() -> Path:
    """Копия хука рядом с его соседями, где git ждут сколько нужно."""
    hooks = STAND / "patient" / "hooks"
    hooks.mkdir(parents=True)
    (hooks.parent / "lib").symlink_to(HERE.parent / "lib")
    shutil.copy(HERE / "orders_write_guard.py", hooks)
    text, count = re.subn(r"(?m)^GIT_TIMEOUT_SEC = \d+$", f"GIT_TIMEOUT_SEC = {PATIENCE}", HOOK.read_text(encoding="utf-8"))
    if count != 1:
        raise SystemExit(f"предел git найден {count} раз, ждали один")
    (hooks / "harness_files_guard.py").write_text(text, encoding="utf-8")
    return hooks / "harness_files_guard.py"


def run(payload: dict, role: str = "copy", hook: Path | None = None):
    env = {k: v for k, v in os.environ.items() if k not in ("EVOLUTION_ROLE", "HARNESS_HOME")}
    env.update({"HARNESS_FILES_GUARD_ROOT": str(ROOT), "HARNESS_CONF": str(CONF[role]),
                "LOG_DIR": str(TRACE.parent), "CLAUDE_PROJECT_DIR": str(ROOT), "PYTHONDONTWRITEBYTECODE": "1"})
    p = subprocess.run([sys.executable, str(hook or PATIENT)], env=env, capture_output=True, text=True,
                       input=json.dumps(payload, ensure_ascii=False), timeout=PATIENCE)
    return p.returncode, p.stderr


def tool(name: str, **inp) -> dict:
    return {"session_id": "s", "hook_event_name": "PreToolUse", "cwd": str(ROOT),
            "tool_name": name, "tool_input": inp}


def write(rel: str) -> dict:
    return tool("Write", file_path=str(ROOT / rel), content="y")


def bash(cmd: str) -> dict:
    return tool("Bash", command=cmd)


def denied(name: str, payload: dict, words=("только для чтения",)) -> None:
    rc, err = run(payload)
    missing = [w for w in words if w not in err]
    check(f"копия, отказ: {name}", rc == 2 and not missing, f"код {rc}, нет слов {missing}: {err}")


def passed(name: str, payload: dict, role: str = "copy") -> None:
    rc, err = run(payload, role)
    check(f"{'хозяин' if role == 'host' else 'копия'}, проходит: {name}", rc == 0, f"код {rc}: {err}")


PATIENT = patient_hook()
print("копия: файлы описи только для чтения")
denied("Write scripts/x.py, текст трёх дверей", write("scripts/x.py"), DOOR_WORDS)
denied("Write harness/self/core.json: ближайшее место слоя — рядом в harness/self/",
       write("harness/self/core.json"), ["это файл харнеса", f"Своё — в слой: {INSTANCE_PLACE}"])
denied("Edit scripts/hooks/h.py", tool("Edit", file_path=str(ROOT / "scripts/hooks/h.py"),
                                       old_string="x", new_string="y"))
denied("Bash sed -i scripts/x.py", bash("sed -i 's/x/y/' scripts/x.py"))
denied("Bash перенаправление в файл харнеса", bash(f"echo y > {X}"))
denied("Bash cp поверх файла харнеса", bash("cp /etc/hostname scripts/x.py"))
denied("Bash cd и mv", bash("cd scripts && mv x.py y.py"))
denied("Bash python write_text", bash(f"python3 -c \"import pathlib; pathlib.Path('{X}').write_text('y')\""))
# Опись — указатель второй двери сторожа секретов: её строка вместе с коммитом пакета пускает
# скрипт к секретам, поэтому копия её не правит; пишет её только дверь укладки.
MANIFEST_WORDS = (".layout-manifest", "scripts/layout-door.py")
denied("Write .layout-manifest, текст называет дверь укладки", write(".layout-manifest"), MANIFEST_WORDS)
SHELTER = "scripts/.updater-" + "0" * 40
denied("Write части сторожа в запас укладки", write(f"{SHELTER}/guard_data.py"), ("scripts/layout-door.py",))
denied("Bash cp -r каталога в запас укладки", bash(f"cp -r /tmp/lib {SHELTER}"), ("scripts/layout-door.py",))
denied("Bash echo >> .layout-manifest", bash("echo x >> .layout-manifest"), MANIFEST_WORDS)

print("копия: файл сторожа восстанавливается к последнему коммиту, и только к нему")
WHOLE = "x\ny\nz\n"
GUARDS = ("scripts/hooks/h.py", "scripts/lib/l.py")


def edit(rel: str, old: str, new: str, **more) -> dict:
    return tool("Edit", file_path=str(ROOT / rel), old_string=old, new_string=new, **more)


def put(rel: str, text: str) -> None:
    (ROOT / rel).write_text(text, encoding="utf-8")


def trace() -> list:
    return TRACE.read_text(encoding="utf-8").splitlines() if TRACE.is_file() else []


for rel in GUARDS:
    put(rel, WHOLE)
for command in (["init", "-q"], ["add", "-A"], ["-c", "user.name=p", "-c", "user.email=p@p", "commit", "-qm", "стенд"]):
    subprocess.run(["git", "-C", str(ROOT), *command], check=True, timeout=60)
for rel in GUARDS:
    denied(f"целый файл не правится: Edit {rel}", edit(rel, "y", "y2"))
    put(rel, "x\nпорча\nz\n")
    passed(f"Edit возвращает к коммиту: {rel}", edit(rel, "порча", "y"))
    passed(f"Write возвращает к коммиту: {rel}", tool("Write", file_path=str(ROOT / rel), content=WHOLE))
    check(f"след восстановления в журнале: {rel}", sum(f"{ROOT / rel}:" in line for line in trace()) == 2, str(trace()))
    denied(f"правка вместо восстановления: {rel}", edit(rel, "порча", "y; ослабить()"),
           ("побайтно равен последнему коммиту", "-порча", "+y", "обновление харнеса"))
    denied(f"Write на байт больше: {rel}", tool("Write", file_path=str(ROOT / rel), content=WHOLE + "\n"))
    denied(f"Bash тем же содержимым: {rel}", bash(f"printf 'x' > {ROOT / rel}"))
    check(f"отказы следа не пишут: {rel}", sum(f"{ROOT / rel}:" in line for line in trace()) == 2, str(trace()))
put(GUARDS[0], "порча\nпорча\nz\n")
denied("Edit с неединственным текстом", edit(GUARDS[0], "порча", "x"))
(ROOT / GUARDS[0]).unlink()
passed("Write возвращает удалённый файл", tool("Write", file_path=str(ROOT / GUARDS[0]), content=WHOLE))
put(GUARDS[0], "x\nпорча\nz\n")
put("scripts/x.py", "порча\n")
denied("не файл сторожа восстановлением не открыт", tool("Write", file_path=X, content="x\n"))
put("scripts/x.py", "x\n")
slow = STAND / "bin"
slow.mkdir()
(slow / "git").write_text("#!/bin/sh\nexec sleep 100\n", encoding="utf-8")
(slow / "git").chmod(0o755)
started, path_before = time.monotonic(), os.environ["PATH"]
os.environ["PATH"] = f"{slow}:{path_before}"
rc, err = run(edit(GUARDS[0], "порча", "y"), hook=HOOK)
os.environ["PATH"] = path_before
check("git молчит — отказ со словом «повтори»", rc == 2 and "Повтори тот же вызов" in err, f"код {rc}: {err}")
check("git молчит — отказ не ждёт его 100 с", time.monotonic() - started < 80, f"{time.monotonic() - started:.1f} с")
if SETTINGS:
    limits = [h["timeout"] for g in json.loads(SETTINGS.read_text(encoding="utf-8"))["hooks"]["PreToolUse"]
              for h in g["hooks"] if "harness_files_guard.py" in h["command"]]
    wait = int(re.search(r"(?m)^GIT_TIMEOUT_SEC = (\d+)", HOOK.read_text(encoding="utf-8")).group(1))
    check("предел git короче предела хука хотя бы на 6 с", bool(limits) and wait + 6 <= min(limits), f"{wait} и {limits}")
TRACE.unlink()
TRACE.mkdir()
denied("след не записан — дверь закрыта", edit(GUARDS[0], "порча", "y"), ("след в журнал не записан",))
TRACE.rmdir()
put(GUARDS[0], WHOLE)

print("копия: слой и своё пишутся")
for rel in ("память/MEMORY.md", "STATE.md", ".tasks/t/a.md", "harness/self/instance.yaml",
            "scripts/own-new.py"):
    passed(f"Write {rel}", write(rel))
passed("Bash перенаправление в журнал вне проекта", bash(f"echo y > {STAND}/журнал.log"))
passed("Bash sed -i в памяти", bash("sed -i 's/x/y/' память/MEMORY.md"))
passed("Bash чтение файла харнеса", bash(f"cat {X} | grep x"))

print("папка версии: хук и файлы харнеса стоят за ссылками")
VERSIONED = STAND / "versioned"
VERSION = VERSIONED / ".harness" / "versions" / "v1"
(VERSION / "scripts").mkdir(parents=True)
shutil.copytree(HERE, VERSION / "scripts" / "hooks", ignore=shutil.ignore_patterns("__pycache__", "test_*"))
shutil.copytree(HERE.parent / "lib", VERSION / "scripts" / "lib", ignore=shutil.ignore_patterns("__pycache__"))
shutil.copy(HOOK, VERSION / "scripts" / "hooks" / "harness_files_guard.py")
shutil.copytree(ROOT / "harness", VERSION / "harness")
(VERSION / "scripts" / "x.py").write_text("x\n", encoding="utf-8")
(VERSIONED / ".harness" / "current").symlink_to("versions/v1")
WORKTREE = VERSIONED / ".claude" / "worktrees" / "w1"
WORKTREE.mkdir(parents=True)
(WORKTREE / ".git").write_text(f"gitdir: {VERSIONED}/.git/worktrees/w1\n", encoding="utf-8")
for tree in (VERSIONED, WORKTREE):
    for file in filter(Path.is_file, sorted(VERSION.rglob("*"))):
        place = tree / file.relative_to(VERSION)
        place.parent.mkdir(parents=True, exist_ok=True)
        place.symlink_to(VERSIONED / ".harness" / "current" / file.relative_to(VERSION))
    (tree / "harness/self/instance.yaml").unlink()
    for rel in ("harness/self/instance.yaml", "STATE.md", "scripts/own.py", ".claude/settings.json"):
        (tree / rel).parent.mkdir(parents=True, exist_ok=True)
        (tree / rel).write_text("x\n", encoding="utf-8")
    # Опись осталась от раскладки: снятого выпуском scripts/dropped.py в папке версии уже нет.
    (tree / ".layout-manifest").write_text("# layout-manifest 2\n# пакет -\n" + "".join(
        f"{'0' * 40}\tвсё\t{rel}\n" for rel in sorted([".claude/settings.json", "scripts/dropped.py", *LAID]))
        + "# оставлено\n", encoding="utf-8")


def linked(tree: Path, payload: dict, role: str = "copy"):
    """Хук зовут по пути проекта, как в settings.json; корень он находит сам."""
    env = {k: v for k, v in os.environ.items() if k not in ("EVOLUTION_ROLE", "HARNESS_HOME", "HARNESS_FILES_GUARD_ROOT")}
    env.update({"HARNESS_CONF": str(CONF[role]), "LOG_DIR": str(TRACE.parent), "PYTHONDONTWRITEBYTECODE": "1"})
    p = subprocess.run([sys.executable, str(tree / "scripts/hooks/harness_files_guard.py")], env=env, cwd=tree,
                       capture_output=True, text=True, input=json.dumps({**payload, "cwd": str(tree)}), timeout=PATIENCE)
    return p.returncode, p.stderr


def there(tree: Path, rel: str) -> dict:
    return tool("Write", file_path=str(tree / rel), content="y")


os.link(VERSION / "scripts/hooks/guard_bash.py", VERSIONED / "scripts/twin.py")
(VERSIONED / "scripts/x.py").unlink()       # ссылку сняли прошлой командой
for tree in (VERSIONED, WORKTREE):
    for name, payload in (("Write файла за ссылкой", there(tree, "scripts/hooks/guard_bash.py")),
                          ("Write scripts/x.py", there(tree, "scripts/x.py")),
                          ("Bash sed -i файла за ссылкой", bash("sed -i 's/x/y/' harness/self/core.json")),
                          ("Write в саму папку версии", there(VERSIONED, ".harness/versions/v1/scripts/new.py")),
                          ("Write через жёсткую ссылку", there(VERSIONED, "scripts/twin.py")),
                          ("Bash ln поверх ссылки харнеса", bash("ln -sf /tmp/own.py scripts/hooks/guard_bash.py")),
                          ("Bash ln поверх current", bash(f"ln -sfn versions/v2 {VERSIONED}/.harness/current")),
                          ("Bash поверх состояния переключателя", bash(f"cp /tmp/x {VERSIONED}/.harness/switch.json"))):
        rc, err = linked(tree, payload)
        check(f"папка версии, {tree.name}, отказ: {name}", rc == 2 and "только для чтения" in err
              and "Своё — в слой" in err and "HarnessEvolution" in err, f"код {rc}: {err}")
    rc, err = linked(tree, there(tree, ".claude/settings.json"))
    check(f"папка версии, {tree.name}, отказ: файл раскладки вне папки", rc == 2, f"код {rc}: {err}")
    for rel in ("STATE.md", "scripts/own.py", "scripts/own-new.py", "scripts/dropped.py", "harness/self/instance.yaml"):
        rc, err = linked(tree, there(tree, rel))
        check(f"папка версии, {tree.name}, проходит: Write {rel}", rc == 0 and not err, f"код {rc}: {err}")
print("папка версии: перенос в каталог, где имя файла видно только из источника")
for command in ("mv /tmp/own/guard_bash.py scripts/hooks/", "cp /tmp/own/guard_bash.py scripts/hooks",
                "cd scripts/hooks && mv /tmp/guard_bash.py .", "mv -t scripts/hooks /tmp/a.py",
                "install --target-directory=scripts/lib /tmp/a.py", "bash -c 'mv /tmp/a.py scripts/hooks/'",
                "sudo mv /tmp/a.py scripts/hooks/", "mv /tmp/x.py scripts/", "cp -r /tmp/own/. scripts/",
                "cp /tmp/own/*.py scripts/", "mv --target-directory scripts/hooks /tmp/a.py", "mv -tscripts/hooks /tmp/a.py",
                "mv -vt scripts/hooks /tmp/a.py", "rsync -a /tmp/own/ scripts/", "cp -rT /tmp/own scripts"):
    rc, err = linked(VERSIONED, bash(command))
    check(f"папка версии, отказ: {command}", rc == 2 and "только для чтения" in err, f"код {rc}: {err}")
for tree, other in ((VERSIONED, WORKTREE), (WORKTREE, VERSIONED)):
    for folder, name in (("scripts/hooks", "a.py"), ("scripts", "x.py")):
        rc, err = linked(tree, bash(f"mv /tmp/{name} {other}/{folder}/"))
        check(f"папка версии, отказ из {tree.name}: mv {name} в {other.name}/{folder}/", rc == 2, f"код {rc}: {err}")
for command in ("mv /tmp/own.py scripts/", "mv scripts/own.py /tmp/", "cp scripts/hooks/guard_bash.py /tmp/", "ls scripts/hooks/",
                "rsync -a scripts/ /tmp/copy/", "mv -t /tmp scripts/own.py"):
    rc, err = linked(VERSIONED, bash(command))
    check(f"папка версии, проходит: {command}", rc == 0 and not err, f"код {rc}: {err}")
print("папка версии: дерево целиком, архив и git")
OWN = STAND / "own"
for rel in ("scripts/hooks/guard_bash.py", "docs/a.md"):
    (OWN / rel).parent.mkdir(parents=True, exist_ok=True)
    (OWN / rel).write_text("y\n", encoding="utf-8")
for command in (f"cd {OWN} && cp --parents scripts/hooks/guard_bash.py {VERSIONED}", f"cd {OWN} && rsync -aR scripts/x.py {VERSIONED}",
                f"rsync -a --relative {OWN}/./scripts/x.py .", f"cp -r {OWN}/scripts .", f"rsync -a {OWN}/scripts {VERSIONED}/",
                f"cp -r {OWN}/. .", f"rsync -a {OWN}/ .", f"cp -r {OWN}/* .", f"cp -rT {OWN} .",
                "mv scripts /tmp/old", "mv .harness /tmp/old", "rm -rf harness", "sudo mv harness/self /tmp/",
                "tar -xf /tmp/a.tar", f"tar xzf /tmp/a.tgz -C {VERSIONED}", "tar -xf /tmp/a.tar --directory=scripts",
                "unzip /tmp/a.zip", "unzip -o /tmp/a.zip -d scripts/hooks", "git checkout HEAD~1 -- scripts/hooks/guard_bash.py",
                "git checkout HEAD~1 -- .", "git restore --source=HEAD~1 scripts", f"git -C {VERSIONED} checkout HEAD~1 scripts/hooks"):
    rc, err = linked(VERSIONED, bash(command))
    check(f"папка версии, отказ: {command.replace(str(STAND), '')}", rc == 2 and "только для чтения" in err, f"код {rc}: {err}")
rc, err = linked(VERSIONED, bash(f"cp -r {OWN}/scripts {WORKTREE}"))
check("папка версии, отказ: дерево в рабочую папку помощника", rc == 2, f"код {rc}: {err}")
for command in (f"cp -r {OWN}/docs .", f"cp {OWN}/docs/* .", f"cp -r {OWN}/docs/. docs/", "mv docs /tmp/", "cp --parents scripts/own.py /tmp",
                "rsync -aR scripts /tmp/copy", "tar -xf /tmp/a.tar -C /tmp/x", "tar -cf /tmp/a.tar scripts", "tar -tf /tmp/a.tar",
                "tar xf /tmp/a.tar -C docs", "unzip /tmp/a.zip -d /tmp/x", "unzip -l /tmp/a.zip", "git checkout -b topic",
                "git checkout master", "git checkout HEAD -- docs/a.md", "git checkout -- scripts/own.py", "rm scripts/own.py"):
    rc, err = linked(VERSIONED, bash(command))
    check(f"папка версии, проходит: {command.replace(str(STAND), '')}", rc == 0 and not err, f"код {rc}: {err}")
print("папка версии: обычная работа копии не встаёт, а обёртка команды её не прячет")
for name, inner in (("own", "docs/a.md"), ("ours", "scripts/hooks/guard_bash.py")):
    with tarfile.open(STAND / f"{name}.tgz", "w:gz") as packed:
        packed.add(OWN / inner, inner)
        packed.add(OWN / inner, f"top/{inner}")
    with zipfile.ZipFile(STAND / f"{name}.zip", "w") as packed:
        packed.write(OWN / inner, inner)
(VERSIONED / "vendor/lib").mkdir(parents=True)
(VERSIONED / "vendor/lib/.git").write_text("gitdir: ../../.git/modules/vendor/lib\n", encoding="utf-8")
for command in ("which tar unzip", "command -v unzip", "sudo apt-get install -y tar unzip rsync", "grep -rn rm scripts",
                "grep -rn tar docs/index.md", "echo rm scripts", "rg cp scripts harness", "npm rm scripts",
                "docker exec app rm -rf scripts", "ssh host tar xf a.tar", "git restore --staged .", "git restore -S scripts",
                "git checkout -b harness", "git commit -m 'rm scripts' -- docs", f"tar -xzf {STAND}/own.tgz",
                f"tar xzf {STAND}/own.tgz --strip-components=1", f"unzip -q {STAND}/own.zip", "rm -rf vendor/lib/scripts",
                f"rsync -a --exclude node_modules {OWN}/docs .", "bash scripts/own.sh cp scripts harness"):
    rc, err = linked(VERSIONED, bash(command))
    check(f"папка версии, обычное: {command.replace(str(STAND), '')}", rc == 0 and not err, f"код {rc}: {err}")
for command in (f"tar -xzf {STAND}/ours.tgz", f"tar xzf {STAND}/ours.tgz --strip-components=1", f"unzip {STAND}/ours.zip",
                "curl -s https://example.invalid/a.tgz | tar xz", "sudo -u agent rm -rf scripts", "timeout 5 rm -rf scripts",
                "A=1 rm -rf scripts", "if true; then rm -rf scripts; fi", "echo scripts | xargs -I% mv scripts /tmp/%",
                "bash scripts/heavy-slot.sh -- rm -rf scripts", "bash -lc 'rm -rf scripts'", "eval 'rm -rf scripts'",
                "find /tmp/own -name '*.py' -exec cp {} scripts/hooks/ +", "git restore -SW ."):
    rc, err = linked(VERSIONED, bash(command))
    check(f"папка версии, отказ за обёрткой: {command.replace(str(STAND), '')}", rc == 2 and "только для чтения" in err, f"код {rc}: {err}")
rc, err = linked(WORKTREE, bash(f"rm -rf {VERSIONED}/harness"))
check("папка версии, отказ: из рабочей папки помощника по главному дереву", rc == 2, f"код {rc}: {err}")
rc, err = linked(VERSIONED, there(VERSIONED, "scripts/hooks/guard_bash.py"), "host")
check("папка версии, хозяин пишет", rc == 0, f"код {rc}: {err}")

print("хозяин пишет как раньше")
passed("Write scripts/x.py", write("scripts/x.py"), "host")
passed("Bash sed -i scripts/x.py", bash("sed -i 's/x/y/' scripts/x.py"), "host")

print("слой копии: раскладка этих мест не снимает")
masks = [p["маска"] for p in yaml.safe_load(LAYER.read_text(encoding="utf-8"))["места"] if p.get("маска")]
check("в слое есть маски", bool(masks), "пустой список")
for mask in masks:
    sample = mask.replace("*", "x")
    check(f"{mask}: ярус раскладки ≠ 0", fnmatch.fnmatchcase(sample, mask)
          and layout_manifest.forbidden_tier(sample) != 0, f"ярус {layout_manifest.forbidden_tier(sample)}")

check("файл харнеса стенда не тронут", Path(X).read_text(encoding="utf-8") == "x\n")
print(f"итог: {checked} случаев, плохо {failed}")
sys.exit(1 if failed else 0)
