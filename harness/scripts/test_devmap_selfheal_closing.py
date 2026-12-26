#!/usr/bin/env python3
"""Проба: карточка, которой закрытие не положено, не срывает ночной коммит карты.

БОЛЬНОЙ СЛУЧАЙ: самопочинка карты перевела карточку plan → test, гейт закрытия в
pre-commit отказал, и вместе с одной карточкой не легла вся ночная правка.
Правило: демон спрашивает ту же функцию гейта до коммита, негодную карточку
оставляет в plan и называет причину один раз, остальное коммитит.

Стенд: свой git с копией scripts/, настоящий гейт пайплайна в хуке pre-commit,
подставная модель кладёт готовую карту. Модель, сеть и боевые журналы не зовутся.

Дверь мутации: DEVMAP_COMMIT_PROBE_SRC — корень дерева, откуда берётся код.
"""
import re
import shutil
import subprocess
import sys

import test_devmap_commit_no_trailer as stand
from selftest_cases import Cases

REPO, WORK, LOG_DIR = stand.REPO, stand.WORK, stand.LOG_DIR
DEMON = REPO / "harness" / "demons" / "devmap-selfheal.sh"
MODEL_MAP = WORK / "model-map.yaml"
REFUSED, ACCEPTED = "hr.bad\nВердикт: не сливать\n", "hr.bad\nВердикт: сливать\n"
REASON = "осталась в plan"
cases = Cases()
git = stand.git


def put(path, text):
    target = REPO / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8")


def build():
    stand.build_stand()
    stand.CONF.write_text(stand.CONF.read_text(encoding="utf-8").replace('HARNESS_MODE="хакатон"\n', ""),
                          encoding="utf-8")
    (WORK / "install.conf").write_text(f'PROJECT_NAME="t"\nPROJECT_DIR="{REPO}"\nLOG_DIR="{LOG_DIR}"\n'
                                       f'HEARTBEAT_DIR="{WORK}/hb"\n', encoding="utf-8")
    put("harness/demons/devmap-selfheal.sh",
        (stand.SOURCE / "harness/demons/devmap-selfheal.sh").read_text(encoding="utf-8"))
    shutil.copy(stand.SOURCE / "harness/config/security-check-list.yaml", REPO / "harness/config")
    # Порог «крупная» занижен: бумаги ревью спрашивают только с крупной работы.
    settings = (REPO / "harness/config/pipeline.yaml").read_text(encoding="utf-8")
    put("harness/config/pipeline.yaml", re.sub(r"(?m)^(  П2: ).*", r"\g<1>3", settings, count=1))
    put("scripts/pre-commit-gate.sh", "exit 0\n")       # валидатор переноса карточек
    put("scripts/lib/models.sh", "model_dlya() { printf haiku; }\nmodel_imya_dopustimo() { return 0; }\n")
    put("scripts/claude-demon.sh", 'dir=$(printf "%s\\n" "$@" | sed -n "s@.*Edit(/\\(/.*\\)/\\*\\*).*@\\1@p" | head -1)\n'
                                   f'cp "{MODEL_MAP}" "$dir/dev-map.yaml"\n')
    hook = REPO / ".git/hooks/pre-commit"
    hook.write_text(f'#!/bin/sh\nexec "{sys.executable}" scripts/check-pipeline.py\n', encoding="utf-8")
    hook.chmod(0o755)
    put("dev-map.yaml", stand.map_text(stand.card("hr.bad", "plan", "крупная"), stand.card("hr.note", "plan", "мелкая")))
    for name in ("план.md", "pretask.yaml"):
        put(f".tasks/hr.bad/{name}", "образец\n")
    land("стенд")           # в работу карточки — только её файлы: код стенда задел бы класс безопасности
    for number in range(12):
        put(f"code{number}.py", "x = 1\n" * 1500)
    land("работа\n\nDev-Map: hr.bad")


def land(message):
    git("add", "-A")
    done = git("commit", "--no-verify", "--allow-empty", "-qm", message)
    assert done.returncode == 0, done.stderr


def in_head():
    """{id: (статус, текст карточки)} карты в HEAD."""
    cards = re.split(r"(?m)^      - id: ", git("show", "HEAD:dev-map.yaml").stdout)[1:]
    return {text.split("\n", 1)[0]: (re.search(r"status: (\S+)", text)[1], text) for text in cards}


def rejected():
    """Копии отвергнутой карты в журналах демона, старые первыми."""
    return sorted(path.name for path in (LOG_DIR / "devmap").glob("rejected-*.yaml"))


def night(papers, foreign=None, lose_note=False):
    """Ночь демона: коммит без трейлера, модель закрывает hr.bad и дописывает hr.note. (код, вывод, sha)."""
    put("docs/spec-REVIEW.md", papers)
    put("docs/spec-CODE-REVIEW.md", papers)
    land("правка без трейлера")
    sha = git("rev-parse", "--short=10", "HEAD").stdout.strip()
    text = (REPO / "dev-map.yaml").read_text(encoding="utf-8")
    head, bad, note = re.split(r"(?m)^(?=      - id: )", text)
    item = f'          - {{ label: "Коммит {sha}", done: true }}\n'
    for_card = "" if "checklist:" in bad else "        checklist:\n"
    MODEL_MAP.write_text(head + bad.replace("status: plan", "status: test") + for_card + item
                         + ("" if lose_note else note + for_card + item), encoding="utf-8")
    if foreign:
        put(foreign, "сосед готовит коммит\n")
        git("add", foreign)
    env = {**stand.ENV, "PROJECT_DIR": str(REPO), "HEARTBEAT_DIR": str(WORK / "hb"), "HELPER_WORKTREE": "1",
           "GIT_AUTHOR_NAME": "p", "GIT_AUTHOR_EMAIL": "p@p", "GIT_COMMITTER_NAME": "p", "GIT_COMMITTER_EMAIL": "p@p"}
    done = subprocess.run(["bash", str(DEMON), "30"], cwd=WORK, env=env, capture_output=True, text=True, timeout=300)
    return done.returncode, done.stdout + done.stderr, sha


def run_cases():
    code, out, sha = night(REFUSED, foreign="чужое.txt")
    head = in_head()
    cases.check("чужая правка в общем индексе цела и в коммит демона не попала", "чужое.txt",
                git("-c", "core.quotepath=false", "diff", "--cached", "--name-only").stdout.strip())
    cases.check("БОЛЬНОЙ СЛУЧАЙ: негодная карточка не срывает коммит — остальная карта в HEAD, код 0",
                (0, True), (code, sha in head["hr.note"][1]))
    cases.check("негодная карточка осталась в plan, её пункт с коммитом записан",
                ("plan", True), (head["hr.bad"][0], sha in head["hr.bad"][1]))
    named = [line for line in out.splitlines() if REASON in line]
    cases.check("журнал называет карточку и причину гейта",
                (1, True), (len(named), bool(named) and "hr.bad" in named[0] and "Вердикт: не сливать" in named[0]))
    if not cases.ok:
        print(out[-2500:])

    was = rejected()
    cases.check("первый отказ: правка модели сохранена одной копией", 1, len(was))
    code, out, sha = night(REFUSED)
    cases.check("В1: причина та же — новой копии карты нет", was, rejected())
    cases.check("следующая ночь, причина та же: коммит есть, второй записи нет",
                (0, True, "plan", 0), (code, sha in in_head()["hr.note"][1], in_head()["hr.bad"][0], out.count(REASON)))

    for day in range(1, 8):
        (LOG_DIR / f"devmap/rejected-202601{day:02}-000000.yaml").write_text("старая\n", encoding="utf-8")
    code, out, sha = night(REFUSED.replace("не сливать", "доработать"))
    cases.check("причина сменилась — новая запись", (0, 1), (code, out.count(REASON)))
    kept = rejected()
    cases.check("В1: копий остаётся пять, свежие целы", (5, True, True),
                (len(kept), was[0] in kept, "rejected-20260104-000000.yaml" not in kept))

    memory = LOG_DIR / "devmap" / "closing-refused"
    memory.rename(memory.with_suffix(".old"))
    memory.mkdir()
    code, out, sha = night(REFUSED)
    cases.check("М2: память отказов недоступна — коммит карты есть, причина названа",
                (0, True, 1), (code, sha in in_head()["hr.note"][1], out.count(REASON)))

    code, out, sha = night(REFUSED, lose_note=True)
    cases.check("М3: правка отвергнута целиком — причина закрытия всё равно в журнале", (1, 1), (code, out.count(REASON)))

    code, out, sha = night(ACCEPTED)
    cases.check("контроль: бумага принята — карточка ушла в test", (0, "test", 0),
                (code, in_head()["hr.bad"][0], out.count(REASON)))
    if not cases.ok:
        print(out[-2500:])


def main():
    try:
        build()
        run_cases()
    finally:
        shutil.rmtree(WORK, ignore_errors=True)
    print(f"ПРОБА {'ЗЕЛЁНАЯ' if cases.ok else 'КРАСНАЯ'}: случаев {cases.paths}, неудач {cases.failures}")
    return 0 if cases.ok and cases.paths else 1


if __name__ == "__main__":
    sys.exit(main())
