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
DATA, EDITED_DATA, OWN_DOC = "docs/built-data.yaml", "docs/edited-data.yaml", "docs/own.md"
SKILL_LINK, OWN_LINK = ".claude/skills/new", ".claude/skills/own"
# Сборщик стенда: скилы — в названный каталог, документ — сверкой, как настоящие.
STAND_BUILDER = """import sys
from pathlib import Path
if "--в" in sys.argv:
    for name in ("built", "edited", "new"):
        target = Path(sys.argv[-1]) / name / "SKILL.md"
        target.parent.mkdir(parents=True)
        target.write_text("скил из главы\\n", encoding="utf-8")
elif "--проверить" in sys.argv:
    document = Path(__file__).resolve().parent.parent / "docs" / (Path(__file__).stem + ".yaml")
    sys.exit(document.read_text(encoding="utf-8") != "собрано\\n")
"""
REGISTRY, DEBT = "harness/config/mechanisms.yaml", "docs/code-debt.yaml"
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


def base_package(probe, name: str) -> Path:
    return probe.STAND / f"настройки-{name}" / "пакет"


def door(probe, project: Path, archive: Path, *paths: str) -> int:
    """Код двери хука на коммит из этих путей; индекс после суда чист."""
    probe.git(project, "add", "-A", "--", *paths)
    judged = subprocess.run([sys.executable, str(probe.HERE / "lib" / "layout_journal.py"), "--коммит-укладки",
                             str(archive)], cwd=project, capture_output=True, text=True)
    probe.git(project, "reset", "-q")
    return judged.returncode if not judged.stderr else judged.stderr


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


def built_cases(probe) -> None:
    """Собранное после укладки (отметки длины кода, скилы) у копии в её коммит не
    вошло, и ворота по снимку не нашли файла. Журнала, что положил эти файлы, у копии уже нет."""
    print("— Ф1-ц. собранное после укладки и равное выпуску — в коммите, своё копии — нет")
    project, archive = settings_stand(probe, "сборка")
    builders = ("scripts/built-data.py", "scripts/edited-data.py", "harness/BUILD-SKILLS.py")
    registry = "механизмы:\n" + "".join(f"- файл: scripts/{Path(rel).stem}.py\n  собирает: {rel}\n"
                                        for rel in (DATA, EDITED_DATA))
    release(probe, base_package(probe, "сборка"), REGISTRY, registry)
    probe.commit_quietly(project, {**{rel: STAND_BUILDER for rel in builders}, REGISTRY: registry})
    lay_settings(probe, project, archive, {})
    laid = {DATA: "собрано\n", SKILL: "скил из главы\n", NEW_SKILL: "скил из главы\n", SETTINGS["audit"]: "audit: 2\n"}
    edits = {EDITED_DATA: "правка копии\n", EDITED_SKILL: "скил правка\n", OWN_DOC: "своё\n", SETTINGS["queue"]: "queue: 7\n"}
    for rel, text in {**laid, **edits}.items():
        probe.write(project, rel, text)
    (project / SKILL_LINK).parent.mkdir(parents=True)
    (project / SKILL_LINK).symlink_to("../../harness/skills/new")
    (project / OWN_LINK).symlink_to("../../product/skill")
    done = probe.update.commit_layout(project, project / ".layout-manifest", archive, "Укладка")
    probe.check("ц) в коммите новый файл данных, скилы, ссылка и настройка выпуска",
                (True, "", sorted([*probe.SELECTED, *laid, SKILL_LINK])), (done.ok, done.failure, probe.head_paths(project)))
    probe.check("ц) правки и свои файлы копии грязны", sorted([*edits, OWN_LINK]),
                sorted(probe.dirty(project, sorted([*laid, *edits, ".claude"]))))
    probe.git(project, "reset", "-q", "HEAD^")
    for rel, want in ((DATA, 0), (SKILL, 0), (SKILL_LINK, 0), (SETTINGS["audit"], 0), (EDITED_DATA, 1), (EDITED_SKILL, 1),
                      (OWN_LINK, 1), (SETTINGS["queue"], 1)):
        probe.git(project, "add", rel)
        judged = subprocess.run([sys.executable, str(probe.HERE / "lib" / "layout_journal.py"), "--коммит-укладки",
                                 str(archive)], cwd=project, capture_output=True, text=True)
        probe.check(f"ц2) дверь коммита укладки, {rel}", (want, ""), (judged.returncode, judged.stderr))
        probe.git(project, "reset", "-q")


def disguise_cases(probe) -> None:
    """Чужое, которое сборщик или история выпусков «подтверждают»: в коммит укладки не идёт."""
    print("— Ф1-ч. чужое под видом собранного и выпущенного — не в коммите, дверь его не признаёт")
    project, archive = settings_stand(probe, "чужое")
    package = base_package(probe, "чужое")
    page, gone, mine = "docs/page.html", "docs/gone.md", "docs/my-plan.md"
    old_link, own_link = ".claude/skills/old", ".claude/skills/own"
    always_fresh = '"--проверить"\n'
    registry = ("механизмы:\n- файл: scripts/page.py\n  собирает: docs/page.html\n  собирает_частично: true\n"
                "- файл: scripts/fresh.py\n  собирает: [docs/gone.md, docs/code-debt.yaml]\n")
    release(probe, package, REGISTRY, registry)
    # Сборщик прежней версии ключа «--в» не знает и пишет в живые скилы.
    old_builder = ("from pathlib import Path\nfor skill in Path(__file__).parent.glob('skills/*/SKILL.md'):\n"
                   "    skill.write_text('пересобран')\n")
    probe.commit_quietly(project, {
        REGISTRY: registry, "scripts/page.py": always_fresh, "scripts/fresh.py": always_fresh,
        "harness/BUILD-SKILLS.py": old_builder, page: "страница\n", gone: "документ\n", DEBT: "src/a.py: 2000\n",
        SETTINGS["audit"]: "audit: 2\n"})
    (project / old_link).parent.mkdir(parents=True)
    (project / old_link).symlink_to("../../harness/skills/old")
    (project / own_link).symlink_to("../../product/skill")
    probe.git(project, "add", "-A", ".claude/skills")
    probe.git(project, "commit", "-q", "-m", "ссылки")
    lay_settings(probe, project, archive, {})
    edits = {page: "страница, правленная руками\n", mine: "план копии\n", DEBT: "src/a.py: 2000\nsrc/new.py: 5000\n",
             REGISTRY: registry + "- файл: scripts/fresh.py\n  собирает: docs/my-plan.md\n",
             SKILL: "скил правка\n", SETTINGS["queue"]: "queue: 0\nновый: 5\n", SETTINGS["audit"]: "audit: 1\n"}
    for rel, text in edits.items():
        probe.write(project, rel, text)
    for rel in (gone, old_link, own_link):
        (project / rel).unlink()
    done = probe.update.commit_layout(project, project / ".layout-manifest", archive, "Укладка")
    probe.check("ч) в коммите — укладка и снятая ею ссылка на ушедший скил", (True, "", sorted([*probe.SELECTED, old_link])),
                (done.ok, done.failure, probe.head_paths(project)))
    probe.check("ч) сборщик прежней версии не тронул правку скила", edits[SKILL], (project / SKILL).read_text(encoding="utf-8"))
    probe.git(project, "reset", "-q", "HEAD^")
    for name, rel, want in (("ссылка на ушедший скил", old_link, 0), ("своя ссылка копии", own_link, 1),
                            ("страница, собираемая частично", page, 1), ("удалённый копией документ", gone, 1),
                            ("документ, вписанный копией в свой реестр", mine, 1), ("отметка долга, вписанная руками", DEBT, 1),
                            ("настройка, возвращённая копией к выпуску", SETTINGS["queue"], 1),
                            ("настройка, возвращённая к старому выпуску", SETTINGS["audit"], 1)):
        probe.check(f"ч2) дверь: {name}", want, door(probe, project, archive, rel))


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

        print("— Ф1-ф2. журнал укладки дверь не признаёт: в коммите опись и равное выпуску, прочее названо")
        probe.update.layout_journal.layout_commit_refusal = lambda *_: "не из укладки"
        project, archive = settings_stand(probe, "дверь")
        lay_settings(probe, project, archive, laid)
        done = probe.update.commit_layout(project, project / ".layout-manifest", archive, "Укладка")
        probe.check("ф2) коммит укладки лёг с одной настройкой — равной выпуску", (True, sorted([*probe.SELECTED, SETTINGS["audit"]])), (done.ok, probe.head_paths(project)))
        probe.check("ф2) итог называет незакоммиченное", len(laid) - 1,
              probe.update._layout_commit_summary(done)["незакоммичено"])
        words = probe.update._layout_commit_words(done, "b" * 40, archive)
        probe.check("ф2) слова владельцу: число и что не закоммичено", True,
              "не закоммичены" in words and SETTINGS["pipeline"] in words or words)

        print("— Ф1-ф3. следующая укладка догоняет настройки, оставленные прошлой")
        probe.update.layout_journal.layout_commit_refusal = judge
        # Дописанное прежним выпуском узнаётся и после следующего, где у ключа другое значение.
        release(probe, probe.STAND / "настройки-дверь" / "пакет", SETTINGS["pipeline"], "pipeline: 0\nновый: 6\n")
        following = archive.with_name("дверь-20261230-020304-1")
        lay_settings(probe, project, following, {SKILL: "скил v3\n"})
        done = probe.update.commit_layout(project, project / ".layout-manifest", following, "Укладка 2")
        probe.check("ф3) догнаны все, по цепочке укладок", (True, []), (done.ok, probe.dirty(project, sorted(laid))))
        built_cases(probe)
        disguise_cases(probe)
    finally:
        probe.update.layout_journal.layout_commit_refusal = judge
        os.environ.pop("HARNESS_STARTER", None) if starter is None else os.environ.update(HARNESS_STARTER=starter)
