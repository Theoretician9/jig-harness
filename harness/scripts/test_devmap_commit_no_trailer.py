#!/usr/bin/env python3
"""Проба: служебный коммит карты при активном хакатоне встаёт без трейлера Dev-Map.

Зачем. Демон devmap-selfheal.sh 24.11 и 18.12.2026 04:26 не закоммитил карту:
стадия commit-msg (check-pipeline.py, _trailer_present_or_door) требовала
трейлер Dev-Map у ЛЮБОГО коммита, пока режим хакатон активен. Трейлер нужен суду
хакатона, чтобы узнать, чью работу судить; коммит, в котором только карта (и её
архив), только память или только передача смены (docs/handover/), работы
карточки не несёт — судить нечего, а трейлер демон ставить не вправе (зашитый
трейлер сорвал публикацию 14.10). Передача 18.12 12:48 шла через дверь.

Стенд свой: временный git, копия scripts/ и конфигов, свой harness.conf со
сроком хакатона, хук commit-msg — симлинк, как в бою. Коммит — живой `git commit`.
Контроль: коммит с файлом работы без трейлера по-прежнему отказан — правило не
размыто.

Дверь мутации: DEVMAP_COMMIT_PROBE_SRC — корень дерева, откуда брать scripts/
и harness/config (мутант — КОПИЯ, не живой файл).
"""
import datetime as dt
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
SOURCE = Path(os.environ.get("DEVMAP_COMMIT_PROBE_SRC") or HERE.parent).resolve()
sys.path.insert(0, str(HERE / "lib"))
from config import из_текста                              # noqa: E402
from selftest_cases import Cases                          # noqa: E402

WORK = Path(tempfile.mkdtemp(prefix="devmap-commit-probe-"))
REPO = WORK / "repo"
CONF = WORK / "harness.conf"
LOG_DIR = WORK / "log"
DEMON_MESSAGE = "devmap: пропуски заведены в карту (selfheal)\n"
REFUSAL = "нет трейлера Dev-Map"
TODAY = dt.date.today().isoformat()
cases = Cases()


def sandbox_env():
    env = {k: v for k, v in os.environ.items()
           if k not in ("HARNESS_PIPELINE_FORCE", "HARNESS_PIPELINE_WHY", "GIT_INDEX_FILE",
                        "AUTOMATION_LEVEL", "GIT_DIR", "GIT_WORK_TREE")}
    env.update({"HARNESS_HOME": str(WORK / "home"),
                "HARNESS_INSTALL_CONF": str(WORK / "install.conf"),
                "HARNESS_CONF": str(CONF), "LOG_DIR": str(LOG_DIR),
                "HARNESS_LOG_DIR": str(LOG_DIR), "HARNESS_DOSKA": str(WORK / "doska.json"),
                "HARNESS_JUDGE_CACHE": str(WORK / "judge-cache"), "PANEL_NO_SUDO": "1",
                "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1",
                "GIT_CEILING_DIRECTORIES": str(WORK)})
    return env


ENV = sandbox_env()


def git(*args):
    return subprocess.run(["git", "-C", str(REPO), "-c", "user.name=proba", "-c", "user.email=p@p",
                           *args], capture_output=True, text=True, timeout=120, env=ENV)


def card(task_id, status, level):
    return "\n".join([f"      - id: {task_id}", f"        status: {status}",
                      f'        title: "Задача {task_id}"', f'        summary: "образец {task_id}"',
                      f"        глубина: {{ уровень: {level}, характер: разработка, кем: смена, "
                      f'когда: "{TODAY}" }}',
                      f'        when: {{ started: "{TODAY}" }}', '        spec: "docs/spec.md"'])


def map_text(*cards_text):
    return ("version: 1\nqueue: []\nlayers:\n  - { id: infra, label: \"Инфра\", color: \"#5aa06a\" }\n"
            "lines:\n  - id: core\n    layer: infra\n    name: \"Ядро\"\n    tasks:\n"
            + "\n".join(cards_text) + "\n")


def build_stand():
    LOG_DIR.mkdir()
    (WORK / "install.conf").write_text(f'LOG_DIR="{LOG_DIR}"\n', encoding="utf-8")
    guard_paths = из_текста((SOURCE / "harness" / "config" / "harness.conf")
                            .read_text(encoding="utf-8")).get("GUARD_PATHS", "").strip()
    until = (dt.datetime.now(dt.timezone.utc) + dt.timedelta(hours=3)).isoformat(timespec="seconds")
    CONF.write_text(f'GUARD_PATHS="{guard_paths}"\nAUTOMATION_LEVEL="full"\n'
                    f'HACKATHON_UNTIL="{until}"\n', encoding="utf-8")
    (REPO / "scripts" / "hooks").mkdir(parents=True)
    for source in [*(SOURCE / "scripts").glob("*.py"), *(SOURCE / "scripts").glob("*.sh")]:
        shutil.copy2(source, REPO / "scripts" / source.name)
    shutil.copytree(SOURCE / "scripts" / "lib", REPO / "scripts" / "lib",
                    ignore=shutil.ignore_patterns("__pycache__"))
    shutil.copy2(SOURCE / "scripts" / "hooks" / "guard_bash.py", REPO / "scripts" / "hooks")
    (REPO / "harness" / "config").mkdir(parents=True)
    for name in ("pipeline.yaml", "hackathon-forbidden.yaml"):
        if (SOURCE / "harness" / "config" / name).exists():
            shutil.copy2(SOURCE / "harness" / "config" / name, REPO / "harness" / "config")
    (REPO / "docs").mkdir()
    (REPO / "docs" / "x.md").write_text("файл работы\n", encoding="utf-8")
    (REPO / "docs" / "spec.md").write_text("спека\n", encoding="utf-8")
    (REPO / "docs" / "spec-REVIEW.md").write_text("ревью спеки\n", encoding="utf-8")
    (REPO / "docs" / "dev-map-archive.yaml").write_text("archived: []\n", encoding="utf-8")
    (REPO / "docs" / "handover").mkdir()
    (REPO / "docs" / "handover" / "SESSION-HANDOFF.md").write_text("# передача\n", encoding="utf-8")
    (REPO / "память").mkdir()
    (REPO / "память" / "MEMORY.md").write_text("# память\n", encoding="utf-8")
    # Как в бою 18.12: две карточки хакатона в работе, трейлер назвать некого.
    (REPO / "dev-map.yaml").write_text(
        map_text(card("hr.a", "wip", "хакатон"), card("hr.b", "wip", "хакатон")), encoding="utf-8")
    git("init", "-q")
    git("add", "-A")
    git("commit", "-qm", "стенд")
    hook = REPO / ".git" / "hooks" / "commit-msg"
    hook.symlink_to("../../scripts/commit-msg-gate.sh")


def commit(paths, message, case_name):
    """Живой git commit с хуком commit-msg: (встал ли коммит, вывод)."""
    serial = git("rev-list", "--count", "HEAD").stdout.strip()
    for path in paths:
        target = REPO / path
        if path == "dev-map.yaml":
            # Демон заводит пропуск в карту: новая карточка plan, переходов нет.
            text = target.read_text(encoding="utf-8")
            target.write_text(text + card(f"hr.gap-{serial}", "plan", "обычная") + "\n",
                              encoding="utf-8")
        else:
            with open(target, "a", encoding="utf-8") as handle:
                handle.write(f"# правка {case_name}\n")
        git("add", path)
    message_file = WORK / "message.txt"
    message_file.write_text(message, encoding="utf-8")
    head = git("rev-parse", "HEAD").stdout
    done = git("commit", "-q", "-F", str(message_file))
    landed = done.returncode == 0 and git("rev-parse", "HEAD").stdout != head
    if not landed:
        git("reset", "-q", "--hard", "HEAD")
    return landed, done.stdout + done.stderr


def run_cases():
    for paths in (["dev-map.yaml"], ["dev-map.yaml", "docs/dev-map-archive.yaml"],
                  ["память/MEMORY.md"], ["docs/handover/SESSION-HANDOFF.md"]):
        landed, out = commit(paths, DEMON_MESSAGE, "служебный")
        cases.check(f"БОЛЬНОЙ СЛУЧАЙ 18.12: хакатон активен, в коммите только {' + '.join(paths)}, "
                    "трейлера нет — коммит встал, отказа о трейлере нет",
                    (True, False), (landed, REFUSAL in out))
    landed, out = commit(["dev-map.yaml", "docs/x.md"], DEMON_MESSAGE, "работа")
    cases.check("контроль: карта + файл работы без трейлера — отказ с подсказкой Dev-Map: hr.a",
                (False, True, True), (landed, REFUSAL in out, "Dev-Map: hr.a" in out))
    landed, out = commit(["docs/x.md"], "правка\n\nDev-Map: hr.a\n", "с трейлером")
    cases.check("контроль: файл работы с трейлером — отказа о трейлере нет",
                False, REFUSAL in out)


def main():
    print(f"источник: {SOURCE}")
    try:
        build_stand()
        run_cases()
    except Exception as error:                            # noqa: BLE001
        cases.check("проба без исключения", "без исключения",
                    f"{type(error).__name__}: {str(error)[:200]}")
    finally:
        shutil.rmtree(WORK, ignore_errors=True)
    if cases.paths == 0:
        print("ПРОБА КРАСНАЯ: ни одного случая")
        return 1
    if cases.ok:
        print(f"\nПРОБА ЗЕЛЁНАЯ: случаев {cases.paths}")
        return 0
    print(f"\nПРОБА КРАСНАЯ: неудач {cases.failures} из {cases.paths}")
    return 1


if __name__ == "__main__":
    sys.exit(main())
