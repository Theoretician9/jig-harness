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
SOURCE_GATE = stand.SOURCE / "scripts" / "pre-commit-gate.sh"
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


def dirty_map():
    return git("status", "--porcelain", "--", "dev-map.yaml").stdout.strip()


def journal(name):
    path = LOG_DIR / "devmap" / name
    return path.read_text(encoding="utf-8").split() if path.is_file() else []


def night(papers, foreign=None, lose_note=False, status="test", spoil=lambda text: text,
          uncommitted=""):
    """Ночь демона: коммит без трейлера, модель закрывает hr.bad и дописывает hr.note. (код, вывод, sha).
    status — куда модель ведёт hr.bad, spoil — порча готовой карты модели,
    uncommitted — карточка соседа, которая лежит в рабочей карте без коммита."""
    put("docs/spec-REVIEW.md", papers)
    put("docs/spec-CODE-REVIEW.md", papers)
    land("правка без трейлера")
    sha = git("rev-parse", "--short=10", "HEAD").stdout.strip()
    text = (REPO / "dev-map.yaml").read_text(encoding="utf-8")
    put("dev-map.yaml", text + uncommitted)
    head, bad, note = re.split(r"(?m)^(?=      - id: )", text)
    item = f'          - {{ label: "Коммит {sha}", done: true }}\n'
    for_card = "" if "checklist:" in bad else "        checklist:\n"
    MODEL_MAP.write_text(spoil(head + bad.replace("status: plan", f"status: {status}") + for_card + item
                               + ("" if lose_note else note + for_card + item)), encoding="utf-8")
    if foreign:
        put(foreign, "сосед готовит коммит\n")
        git("add", foreign)
    env = {**stand.ENV, "PROJECT_DIR": str(REPO), "HEARTBEAT_DIR": str(WORK / "hb"), "HELPER_WORKTREE": "1",
           "GIT_AUTHOR_NAME": "p", "GIT_AUTHOR_EMAIL": "p@p", "GIT_COMMITTER_NAME": "p", "GIT_COMMITTER_EMAIL": "p@p"}
    done = subprocess.run(["bash", str(DEMON), "30"], cwd=WORK, env=env, capture_output=True, text=True, timeout=300)
    return done.returncode, done.stdout + done.stderr, sha


def second_checklist(text):
    """Как модель 27.12: новый `checklist:` под заголовком, прежний остался ниже по карточке."""
    head, *blocks = re.split(r"(?m)^(?=      - id: )", text)
    for block in blocks:
        *kept, item = block.rstrip("\n").split("\n")
        kept.insert(3, "        checklist:\n" + item)
        head += "\n".join(kept) + "\n"
    return head


def broken_note(text):
    """Дубль, который не свести: второе поле title у hr.note."""
    return text.replace('        title: "Задача hr.note"\n', '        title: "Задача hr.note"\n        title: "Вторая"\n')


def run_postponed_cases():
    gate = REPO / "scripts/pre-commit-gate.sh"
    stub = gate.read_text(encoding="utf-8")
    judge = SOURCE_GATE.read_text(encoding="utf-8").split("<<'PYEOF'\n", 1)[1].split("\nPYEOF\n", 1)[0]
    judge = judge.split("data = yaml.load(", 1)[0]       # из валидатора нужен только суд дублей: схема стенда своя
    put("scripts/devmap-judge.py", judge + 'yaml.load(open(sys.argv[1], encoding="utf-8"), Лоадер)\n'
        'print("\\n".join("✗ " + line for line in дубли))\nsys.exit(bool(дубли))\n')
    gate.write_text(f'exec "{sys.executable}" "{REPO}/scripts/devmap-judge.py" "$2"\n', encoding="utf-8")

    code, out, sha = night(ACCEPTED, spoil=second_checklist)
    text = in_head()["hr.note"][1]
    cases.check("БОЛЬНОЙ 27.12: второй checklist модели сведён в прежний — пункт в HEAD, поле одно, код 0",
                (0, True, 1), (code, sha in text, text.count("checklist:")))
    cases.check("SHA во втором checklist виден сверке статусов — карточка закрыта", "test", in_head()["hr.bad"][0])
    back_to_plan("test")
    if not cases.ok:
        print(out[-2500:])

    code, out, sha = night(REFUSED, spoil=broken_note)
    head = in_head()
    cases.check("БОЛЬНОЙ 27.12: негодная карточка отложена одна — соседняя в HEAD, её самой в карте нет",
                (True, False, ""), (sha in head["hr.bad"][1], "Вторая" in head["hr.note"][1], dirty_map()))
    cases.check("отложенная названа с причиной валидатора", True, bool(re.search("не перенесено: hr.note — .*title", out)))
    cases.check("водораздел сдвинут на HEAD сверки", git("rev-parse", "HEAD~1").stdout.split(), journal("audit.cursor"))

    # Обе карточки негодны: коммита не держит ни одна, и он обязан вернуться следующей ночью.
    code, out, lost = night(REFUSED, spoil=lambda text: broken_note(text).replace(
        '        title: "Задача hr.bad"\n', '        title: "Задача hr.bad"\n        title: "Вторая"\n'))
    cases.check("все карточки негодны: коммит в списке отложенных, водораздел сдвинут", (True, git("rev-parse", "HEAD").stdout.split()),
                (lost in journal("postponed"), journal("audit.cursor")))
    code, out, sha = night(REFUSED, spoil=lambda text: re.sub(     # последний пункт каждой карточки — пункт этой ночи
        r'Коммит (?=\w+", done: true }\n(?! {10}-))', f"Коммит {lost}, ", text))
    cases.check("следующая ночь берёт отложенный коммит вместе с новым, список пуст",
                (0, True, True, []), (code, "мимо карты: 2 " in out, lost in in_head()["hr.note"][1], journal("postponed")))
    gate.write_text(stub, encoding="utf-8")


def run_refused_commit_cases():
    """Хук отказал уже после переноса: сосед успел закоммитить «не сливать»."""
    hook = REPO / ".git/hooks/pre-commit"
    was_hook, was_map = hook.read_text(encoding="utf-8"), (REPO / "dev-map.yaml").read_text(encoding="utf-8")
    neighbour = was_map.replace('summary: "образец hr.note"', 'summary: "правка соседа"')
    # Сосед правит рабочую карту, пока идёт хук: поверх уже перенесённой правки модели.
    hook.write_text('#!/bin/sh\nsed -i \'s/summary: "образец hr.note"/summary: "правка соседа"/\' dev-map.yaml\nexit 1\n',
                    encoding="utf-8")
    new_card = '      - id: hr.new\n        status: test\n        title: "Новая"\n'
    cursor = journal("audit.cursor")
    code, out, sha = night(ACCEPTED, spoil=lambda text: text + new_card)
    cases.check("БОЛЬНОЙ В2: хук отказал — правка модели из карты снята, правка соседа цела, водораздел на месте",
                (1, neighbour, cursor), (code, (REPO / "dev-map.yaml").read_text(encoding="utf-8"), journal("audit.cursor")))
    if not cases.ok:
        print(out[-2500:])
    put("dev-map.yaml", was_map)

    # Сосед правит тот же пункт — снять нечем: отказ назван, чужой текст не тронут.
    hook.write_text('#!/bin/sh\nsed -i "s/Новая/Соседская/" dev-map.yaml\nexit 1\n', encoding="utf-8")
    code, out, sha = night(ACCEPTED, spoil=lambda text: text + new_card)
    cases.check("сосед правил карточку модели — она остаётся и названа, прочее снято",
                (True, was_map.replace("    tasks:\n", "    tasks:\n" + new_card.replace("Новая", "Соседская"))),
                ("снята не вся" in out and "hr.new" in out, (REPO / "dev-map.yaml").read_text(encoding="utf-8")))
    hook.write_text(was_hook, encoding="utf-8")
    put("dev-map.yaml", was_map)

    # Обёртка коммитит, но отдаёт отказ: снятая из дерева правка откатила бы HEAD.
    wrapper = REPO / "scripts/git-commit-locked.sh"
    real = wrapper.read_text(encoding="utf-8")
    put("../real-wrapper.sh", real)
    wrapper.write_text(f'bash "{WORK}/real-wrapper.sh" "$@"; exit 3\n', encoding="utf-8")
    code, out, sha = night(REFUSED)
    cases.check("коммит встал, а обёртка отказала — карта в дереве = HEAD", (1, True, ""),
                (code, sha in in_head()["hr.note"][1], dirty_map()))
    wrapper.write_text(real, encoding="utf-8")

    # Карточку соседа модель дополнила в дереве, а в HEAD её нет.
    foreign = '      - id: hr.foreign\n        status: plan\n        title: "Чужая"\n'
    item = '        checklist:\n          - { label: "Пункт модели", done: true }\n'
    code, out, sha = night(REFUSED, uncommitted=foreign, spoil=lambda text: text + foreign + item)
    cases.check("БОЛЬНОЙ В3: карточки нет в HEAD — «в карте и в коммите» не сказано, она названа",
                (0, False, True), (code, "в карте и в коммите" in out, "hr.foreign" in out))
    put("dev-map.yaml", git("show", "HEAD:dev-map.yaml").stdout)


def run_cases():
    code, out, sha = night(REFUSED, foreign="чужое.txt")
    head = in_head()
    cases.check("водораздел после удачной ночи — HEAD сверки", git("rev-parse", "HEAD~1").stdout.split(), journal("audit.cursor"))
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

    memory.rmdir()
    memory.with_suffix(".old").rename(memory)
    code, out, sha = night(ACCEPTED)
    cases.check("контроль: бумага принята — карточка ушла в test", (0, "test", 0),
                (code, in_head()["hr.bad"][0], out.count(REASON)))
    if not cases.ok:
        print(out[-2500:])

    back_to_plan("test")
    code, out, sha = night(REFUSED)
    cases.check("карточку приняли, потом вернули в plan: прежняя причина снова названа", (0, 1), (code, out.count(REASON)))
    code, out, sha = night(REFUSED, status="wip")
    cases.check("взятие в работу суд закрытия не держит: plan → wip при негодной бумаге", (0, "wip", 0),
                (code, in_head()["hr.bad"][0], out.count(REASON)))
    back_to_plan("wip")

    # Бумага «безопасность» называет места «файл:строка», и гейт читает их из индекса.
    gate = (REPO / "scripts/check-pipeline.py").read_text(encoding="utf-8")
    put("scripts/check-pipeline.py", gate + """
closing_debts = card_closing_debts
def card_closing_debts(*args):
    price, debts = closing_debts(*args)
    same = _git_out(КОРЕНЬ, "ls-files") == _git_out(КОРЕНЬ, "ls-tree", "-r", "--name-only", "HEAD")
    return price, debts + ([] if same else ["индекс суда не от HEAD"])
""")
    code, out, sha = night(ACCEPTED)
    cases.check("суд закрытия видит в индексе файлы HEAD", (0, "test"), (code, in_head()["hr.bad"][0]))
    put("scripts/check-pipeline.py", gate)
    back_to_plan("test")


def back_to_plan(status):
    put("dev-map.yaml", (REPO / "dev-map.yaml").read_text(encoding="utf-8").replace(f"status: {status}", "status: plan"))
    land("карточка снова в plan\n\nDev-Map: hr.bad")


def main():
    try:
        build()
        run_cases()
        run_postponed_cases()
        run_refused_commit_cases()
    finally:
        shutil.rmtree(WORK, ignore_errors=True)
    print(f"ПРОБА {'ЗЕЛЁНАЯ' if cases.ok else 'КРАСНАЯ'}: случаев {cases.paths}, неудач {cases.failures}")
    return 0 if cases.ok and cases.paths else 1


if __name__ == "__main__":
    sys.exit(main())
