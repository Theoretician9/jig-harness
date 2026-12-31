"""Живые настройки и скилы в коммите укладки: случаи пробы test_update_layout_commit.py.

Стенд и обновлятор — её же (`probe`), она случаи и зовёт:

    python3 scripts/test_update_layout_commit.py settings_cases
"""
import os
import subprocess
import sys
from pathlib import Path

SETTINGS = {name: f"harness/config/{name}.yaml" for name in ("pipeline", "queue", "models", "audit")}
SKILL, EDITED_SKILL, NEW_SKILL = (f"harness/skills/{name}/SKILL.md" for name in ("built", "edited", "new"))
APPENDED = "\nновый: 5\n"     # так ключ выпуска дописывает live_settings.py


def settings_stand(probe, name: str) -> tuple:
    """Копия и пакет: pipeline, models и queue с пакетом разошлись, audit копия не правила.
    Архив — в каталоге копий паспорта: иначе дверь хука журнал не признаёт."""
    base = probe.STAND / f"настройки-{name}"
    project, package = base / "проект", base / "пакет"
    package.mkdir(parents=True)
    probe.git(package, "init", "-q", ".")
    probe.git(package, "config", "user.email", "проба@харнес")
    probe.git(package, "config", "user.name", "проба")
    for key in ("pipeline", "queue", "models"):
        probe.write(package, SETTINGS[key], f"{key}: 0\nновый: 5\n")
    for text in ("audit: 1\n", "audit: 2\n"):
        release(probe, package, SETTINGS["audit"], text)
    os.environ["HARNESS_STARTER"] = str(package)
    probe.make_project(project, probe.passing_hook(probe.STAND / f"хук-настройки-{name}"))
    probe.commit_quietly(project, {**{SETTINGS[key]: f"{key}: 1\nсвоё: да\n" for key in ("pipeline", "queue", "models")},
                             SETTINGS["audit"]: "audit: 1\n", SKILL: "скил v1\n", EDITED_SKILL: "скил v1\n"})
    return project, probe.STAND / "копии" / "раскладка" / f"{name}-20261230-010203-1"


def release(probe, package: Path, rel: str, text: str) -> None:
    probe.write(package, rel, text)
    probe.git(package, "add", "-A")
    probe.git(package, "commit", "-q", "-m", "выпуск")


def lay_settings(probe, project: Path, archive: Path, files: dict) -> None:
    """Укладка с настоящим снимком «до» и настоящей дозаписью журнала мимо двери."""
    after = [sys.executable, "-B", str(probe.HERE / "lib" / "layout_after.py")]
    archive.parent.mkdir(parents=True, exist_ok=True)
    snapshot = archive.with_name(archive.name + ".tsv")
    subprocess.run([*after, "snap", str(project), str(snapshot)], check=True, capture_output=True)
    probe.lay_forward(project, archive)
    for rel, text in files.items():
        probe.write(project, rel, text)
    subprocess.run([*after, "record", str(project), str(archive), "--snapshot", str(snapshot)],
                   check=True, capture_output=True)


def run(probe) -> None:
    """Живые настройки и скилы не входят в опись, коммит укладки их не брал и не называл."""
    judge, starter = probe.update.layout_journal.layout_commit_refusal, os.environ.get("HARNESS_STARTER")
    laid = {SETTINGS["pipeline"]: "pipeline: 1\nсвоё: да\n" + APPENDED, SETTINGS["audit"]: "audit: 2\n",
            SKILL: "скил v2\n", NEW_SKILL: "новый скил\n"}
    # queue копия правила до укладки, models — во время неё: строка дописана, прежние целы.
    edits = {SETTINGS["queue"]: "queue: 7\nсвоё: да\n" + APPENDED,
             SETTINGS["models"]: "models: 1\nсвоё: да\n" + APPENDED + "ещё: 1\n",
             EDITED_SKILL: "скил правка\n"}
    everything = sorted([*laid, *edits])
    try:
        print("— Ф1-ф. живые настройки и скилы: своё укладки в коммите, правка копии названа и цела")
        project, archive = settings_stand(probe, "отбор")
        probe.write(project, SETTINGS["queue"], "queue: 7\nсвоё: да\n")
        probe.write(project, EDITED_SKILL, edits[EDITED_SKILL])
        lay_settings(probe, project, archive, {**laid, **{SETTINGS[key]: edits[SETTINGS[key]] for key in ("queue", "models")}})
        done = probe.update.commit_layout(project, project / ".layout-manifest", archive, "Укладка")
        probe.check("ф) коммит удался", (True, ""), (done.ok, done.failure))
        probe.check("ф) в коммите: дописанный ключ, замена выпуском, пересобранный и новый скил",
              sorted([*probe.SELECTED, *laid]), probe.head_paths(project))
        probe.check("ф) правки копии до укладки и во время неё — не в коммите, грязны", sorted(edits), probe.dirty(project, everything))
        probe.check("ф) правки копии названы", sorted([*probe.EDITED, *edits]), sorted(done.edited))
        probe.check("ф) правки копии на диске целы", edits,
              {rel: (project / rel).read_text(encoding="utf-8") for rel in edits})

        print("— Ф1-ф2. дверь хука настроек не признаёт: укладка в коммите, настройки названы")
        probe.update.layout_journal.layout_commit_refusal = lambda *_: "не из укладки"
        project, archive = settings_stand(probe, "дверь")
        lay_settings(probe, project, archive, laid)
        done = probe.update.commit_layout(project, project / ".layout-manifest", archive, "Укладка")
        probe.check("ф2) коммит укладки лёг без настроек", (True, probe.SELECTED), (done.ok, probe.head_paths(project)))
        probe.check("ф2) итог называет незакоммиченное", len(laid),
              probe.update._layout_commit_summary(done)["незакоммичено"])
        words = probe.update._layout_commit_words(done, "b" * 40, archive)
        probe.check("ф2) слова владельцу: число и что не закоммичено", True,
              "не закоммичены" in words and SETTINGS["audit"] in words or words)

        print("— Ф1-ф3. следующая укладка догоняет настройки, оставленные прошлой")
        probe.update.layout_journal.layout_commit_refusal = judge
        # Дописанное прежним выпуском узнаётся и после следующего, где у ключа другое значение.
        release(probe, probe.STAND / "настройки-дверь" / "пакет", SETTINGS["pipeline"], "pipeline: 0\nновый: 6\n")
        following = archive.with_name("дверь-20261230-020304-1")
        lay_settings(probe, project, following, {SKILL: "скил v3\n"})
        done = probe.update.commit_layout(project, project / ".layout-manifest", following, "Укладка 2")
        probe.check("ф3) догнаны все, по цепочке укладок", (True, []), (done.ok, probe.dirty(project, sorted(laid))))
    finally:
        probe.update.layout_journal.layout_commit_refusal = judge
        os.environ.pop("HARNESS_STARTER", None) if starter is None else os.environ.update(HARNESS_STARTER=starter)
