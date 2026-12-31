#!/usr/bin/env python3
"""Проба `work-queue.py <карта> --запустить`: что отдать помощникам сейчас без общих файлов.

Замер 24.12.2026: живых помощников в среднем 5–6, двух и меньше — 38 % времени: смена не знала,
что можно запустить, не столкнувшись файлами.

Контракт:
  1. две задачи с одним файлом вместе не предлагаются; отказ называет, с кем и каким файлом;
  2. файл идущего (и возобновлённого) помощника — правленый, закоммиченный, новый и заявленный, — ветки в
     очереди и свежей неслитой ветки занят; законченного и зависшего помощника — нет; помощник, что ещё
     ничего не записал, держит файлы своей карточки;
  3. общие файлы пересечением не считаются;
  4. поле `файлы` старше оценки; оценка так и названа: коммиты и текст, письмо копии. Нет ни того, ни
     другого — «файлы не известны», родня не в счёт; путь в «Карточка заведена КОДОМ (…)» — не файл;
  5. порядок — группы `приоритет` work-plan.yaml, прямое слово владельца выше их; `пауза` (по id, по слову
     заголовка, по id с признаком в описании) не предлагается;
  6. не предлагается и то, что ведут: зависимость, пачка, зонтик, ветка в очереди, сведённая карточка,
     свежая неслитая ветка; слитая другим sha не держит; старая ветка названа, задача — ниже прочих;
     письмо без разбора — «сперва разбор»; отчёт об обновлении — не задача; код вышел, а остались
     бумаги или живая проверка — «осталось закрыть»;
  7. запас назван числом; меньше порога — названы карточки, которым не хватает одного шага;
  8. план, журналы и деревья не меняются, пишется только память истории; испорченная и отставшая
     память ответа не меняет.

Стенд — временный каталог: копия кода, свой репозиторий, карта, журналы и транскрипты. Двери для
копии под мутацией: WORK_QUEUE_SCRIPT, PARALLEL_TASKS_LIB.

    python3 scripts/test_work_queue_disjoint.py
Последняя строка: «ЗАПАС ЗАДАЧ: случаев N, неудач M».
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import yaml

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE / "lib"))
from stand import git_with, host_isolated_env  # noqa: E402

SCRIPT = Path(os.environ.get("WORK_QUEUE_SCRIPT") or HERE / "work-queue.py")
LIB = Path(os.environ.get("PARALLEL_TASKS_LIB") or HERE / "lib" / "parallel_tasks.py")
git = git_with(env={"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
                    "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"})
SESSION = "s-1"
def days_ago(days: float) -> dict:
    return {"date": (dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=days)).isoformat(timespec="seconds")}


# Свежий коммит master сам занимает карточку (судья скорости), поэтому слитое — позавчерашнее.
OLD = days_ago(2)
FILES = ["shared.py", "own.py", "live.py", "resumed.py", "finished.py", "queued.py", "silent.py", "history.py",
         "kin.py", "letter.py", "author.py", "text.py", "paused.py", "wait.py", "fold.py", "branch.py",
         "merged.py", "late.py", "first.py", "fresh.py", "old.py", "committed.py", "claimed.py", "hung.py",
         "closing.py", "retest.py", "added.py", "free.py"]
HELPERS = {"a1": ("t.running", "идущий", "live.py"), "a2": ("t.resumed", "возобновлённый", "resumed.py"),
           "a3": ("t.done", "законченный", "finished.py"), "a4": ("t.silent", "молчащий", None),
           "a5": ("t.committer", "закоммитивший", None), "a6": ("t.hung", "зависший", "hung.py")}
MERGED = "t.close-idle, t.close-rest, t.close-items, t.rest-code, t.rest-item"


def card(task_id: str, files=None, **fields) -> dict:
    body = {"id": task_id, "status": "plan", "title": task_id, "summary": "суть", **fields}
    return {**body, "файлы": files} if files else body


CARDS = [
    card("t.late", ["scripts/late.py"]),
    card("t.shared-1", ["scripts/shared.py", "scripts/own.py"]),
    card("t.shared-2", ["scripts/shared.py"]),
    card("t.running", пачка="п"), card("t.resumed"), card("t.done"), card("t.silent", ["scripts/silent.py"]),
    card("t.on-live", ["scripts/live.py"]), card("t.on-resumed", ["scripts/resumed.py"]),
    card("t.on-finished", ["scripts/finished.py"]), card("t.on-silent", ["scripts/silent.py"]),
    card("t.on-queued", ["scripts/queued.py"]),
    card("t.registry-1", ["dev-map.yaml", "docs/x.md"]), card("t.registry-2", ["dev-map.yaml"]),
    card("t.no-files"),
    card("t.history"), card("t.declared-over-history", ["scripts/new-file.py"]),
    card("t.kin", слито_из=["t.kin-old"]),
    card("t.letter", источник="evolution:находки/copy/2026-12-01-x.md@abc"),
    card("t.author", summary="Карточка заведена КОДОМ (scripts/author.py) в момент приёма."),
    card("t.text", summary="Чинить scripts/text.py."),
    card("t.paused", ["scripts/paused.py"], title="Вендор-агностик: свой харнес"),
    card("t.waits", ["scripts/wait.py"], зависит_от="t.no-files"),
    card("t.two-steps", зависит_от="t.no-files"),
    card("t.folded", ["scripts/fold.py"], summary="Письмо. → t.no-files"),
    card("t.unmerged", ["scripts/branch.py"]), card("t.unmerged-2d", ["scripts/free-1.py"]),
    card("t.on-fresh", ["scripts/fresh.py"]), card("t.first-old-branch", ["scripts/free-2.py"]),
    card("t.on-old", ["scripts/old.py"]), card("t.queued-card", ["scripts/free-3.py"]),
    card("t.on-committed", ["scripts/committed.py"]), card("t.on-new", ["scripts/brand-new.py"]),
    card("t.on-claimed", ["scripts/claimed.py"]), card("t.on-hung", ["scripts/hung.py"]),
    card("t.committer"), card("t.hung"),
    card("t.running-mate", ["scripts/free-4.py"], пачка="п"),
    card("t.umbrella", ["scripts/free-5.py"]), card("t.child", ["scripts/free-6.py"], spec=".tasks/t.umbrella/a.md"),
    card("t.builder", ["scripts/free-7.py"], исполнитель="строитель"),
    card("t.raw", ["scripts/free-8.py"], title="? от copy: x", источник="evolution:находки/copy/a.md@abc"),
    card("t.raw-fix", ["scripts/free-24.py"], title="фикс от copy: y", источник="evolution:находки/copy/b.md@abc"),
    card("t.not-letter", ["scripts/free-25.py"], title="Отчёт от смены: чинить"),
    card("t.copy-update-1234567-edits-patch-050000-ok", ["scripts/free-9.py"], title="патч от copy: update-1234567-edits-patch-050000-ok",
         источник="evolution:находки/copy/c.md@abc"),
    card("t.partly-raw", ["scripts/free-10.py"], status="wip",
         summary="Закрыты два. Остаток: прочие дефекты записи не разобраны."),
    card("t.copy-update-fa2a769-report-050000-ok", ["scripts/free-11.py"],
         title="? от copy: update-fa2a769-report-050000-ok", источник="evolution:находки/copy/d.md@abc"),
    card("t.close-idle", status="wip"),
    card("t.close-rest", status="wip", checklist=[{"label": "Старый пункт кода", "done": False}],
         summary="Вышло. ОСТАТОК: бумага безопасности не принята; живая проверка у копии. Рядом — t.no-files."),
    card("t.close-items", status="wip", checklist=[{"label": "Код", "done": True},
                                                   {"label": "Независимое ревью кода", "done": False}]),
    card("t.rest-code", ["scripts/free-12.py"], status="wip", summary="ОСТАТОК: часть B не написана; живая проверка."),
    card("t.rest-item", ["scripts/free-13.py"], status="wip", checklist=[{"label": "Часть B", "done": False}]),
    card("t.not-merged", ["scripts/free-14.py"], status="wip"),
    card("t.close-said", status="wip", summary="ОСТАТОК: кода нет; гейт ждёт бумаг."),
    card("t.frozen", ["scripts/free-15.py"]),
    card("t.a-debt", ["scripts/free-16.py"], summary="Довести: мутации копий."),
    card("t.b-debt", ["scripts/free-17.py"], summary="Два пробела выбора проверок."),
    card("t.retest", ["scripts/free-18.py"], status="test", провал_проверки="2026-12-01: код 1"),
    card("t.retest-path", ["scripts/free-19.py"], status="test", провал_проверки="2026-12-01: код 1",
         проверка={"команда": "python3 scripts/retest.py"}),
    card("t.real-fail", ["scripts/free-20.py"], status="test", провал_проверки="2026-12-01: код 1",
         проверка={"команда": "python3 scripts/first.py"}),
    card("t.owner-word", ["scripts/free-21.py"], источник="inbox:1700000000.000001"),
    card("t.added-later"), card("t.recent", ["scripts/free-22.py"]), card("t.claimed-card", ["scripts/free-23.py"]),
    card("t.merged", ["scripts/merged.py"]),
    card("t.first", ["scripts/first.py"]),
]
PLAN = {"план_работ": [{"фаза": "все", "входящие": True, "задачи": []}],
        "приоритет": [{"имя": "первые", "карточки": ["t.first*"]}],
        "пауза": [{"почему": "пауза владельца", "слова": ["вендор-агностик"]},
                  {"почему": "пауза по имени", "карточки": ["t.frozen*"]},
                  {"почему": "мутации по запросу", "карточки": ["t.*-debt"], "признак": ["мутаци"]}]}


def row(event: str, call: str, minutes: float, task: str = "-", **data) -> str:
    stamp = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(minutes=minutes)).isoformat(timespec="seconds")
    return json.dumps({"v": 1, "ts": stamp, "src": "стенд", "event": event, "outcome": "ok", "task": task,
                       "session": SESSION, "data": {"вызов": call, **data}}, ensure_ascii=False)


def commit(repo: Path, name: str, message: str, text: str, **when) -> None:
    (repo / name).write_text(text, encoding="utf-8")
    git(repo, "add", "-A", "--", name)
    git(repo, "commit", "-q", "-m", message, **when)


def build_code(root: Path) -> None:
    (root / "scripts").mkdir(parents=True)
    shutil.copytree(HERE / "lib", root / "scripts" / "lib", ignore=shutil.ignore_patterns("__pycache__"))
    shutil.copy(SCRIPT, root / "scripts" / "work-queue.py")
    shutil.copy(LIB, root / "scripts" / "lib" / "parallel_tasks.py")
    shutil.copy(HERE / "stall-in-log.py", root / "scripts")
    for name in ("harness/demons/speed_mode.py", "harness/config/speed-modes.yaml", "harness/config/queue.yaml"):
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(HERE.parent / name, root / name)
    (root / "work-plan.yaml").write_text(yaml.safe_dump(PLAN, allow_unicode=True), encoding="utf-8")


def build_repo(repo: Path) -> None:
    (repo / "scripts").mkdir(parents=True)
    git(repo, "init", "-q", "-b", "master")
    (repo / ".gitignore").write_text(".claude/\n", encoding="utf-8")
    for name in FILES:
        (repo / "scripts" / name).write_text("v1\n", encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "начало", **days_ago(10))
    git(repo, "branch", "merged-branch")
    commit(repo, "scripts/history.py", "работа\n\nDev-Map: t.history, t.declared-over-history", "v2\n", **OLD)
    commit(repo, "scripts/kin.py", "родня\n\nDev-Map: t.kin-old", "v2\n", **OLD)
    commit(repo, "scripts/merged.py", "слитое\n\nDev-Map: t.merged", "v2\n", **OLD)
    commit(repo, "scripts/closing.py", f"код\n\nDev-Map: {MERGED}", "v2\n", **OLD)
    commit(repo, "scripts/retest.py", "починка пробы\n\nDev-Map: t.retest", "v2\n", **OLD)
    commit(repo, "scripts/recent.py", "только что\n\nDev-Map: t.recent", "v1\n")
    for branch, name, message, when in (
            ("queued-branch", "queued.py", "в очереди\n\nDev-Map: t.queued-card", {}),
            ("fresh-branch", "fresh.py", "готово\n\nDev-Map: t.unmerged", {}),
            ("ripe-branch", "free.py", "ждёт ревью\n\nDev-Map: t.unmerged-2d", days_ago(2.5)),
            ("old-branch", "old.py", "брошено\n\nDev-Map: t.first-old-branch", days_ago(5.1))):
        git(repo, "checkout", "-q", "-b", branch, "master")
        commit(repo, f"scripts/{name}", message, "v3\n", **when)
    # Тот же заголовок, другой sha: так ветку оставляет перенос очередью.
    git(repo, "checkout", "-q", "merged-branch")
    commit(repo, "scripts/merged.py", "слитое\n\nDev-Map: t.merged", "v2\n")
    git(repo, "checkout", "-q", "master")


def build(top: Path) -> dict:
    root, repo, logs = top / "code", top / "proj", top / "log"
    build_code(root)
    build_repo(repo)
    transcripts = top / "claude" / re.sub(r"[^a-zA-Z0-9]", "-", str(repo)) / SESSION / "subagents"
    transcripts.mkdir(parents=True)
    calls = []
    for agent, (task_id, title, name) in HELPERS.items():
        tree = repo / ".claude" / "worktrees" / f"agent-{agent}"
        git(repo, "worktree", "add", "-q", "--detach", str(tree), "master")
        if name:
            (tree / "scripts" / name).write_text("правка\n", encoding="utf-8")
        transcript = transcripts / f"agent-{agent}.jsonl"
        transcript.write_text("{}\n", encoding="utf-8")
        # Кончивший (a3) и зависший (a6) больше не пишут.
        quiet = {"a3": 20 * 60, "a6": 7200}.get(agent, 0)
        os.utime(transcript, (time.time() - quiet,) * 2)
        (transcripts / f"agent-{agent}.meta.json").write_text(
            json.dumps({"toolUseId": f"call-{agent}", "description": title}), encoding="utf-8")
        calls.append(row("agent.launch", f"call-{agent}", 50, описание=title, часть=f"Часть: {task_id}#1"))
    commit(repo / ".claude" / "worktrees" / "agent-a5", "scripts/committed.py", "в своём дереве", "v3\n")
    (repo / ".claude" / "worktrees" / "agent-a1" / "scripts" / "brand-new.py").write_text("x\n", encoding="utf-8")
    calls += [row("agent.finish", "call-a2", 30), row("agent.finish", "call-a3", 20),
              row("agent.resume", "call-a2", 10)]
    (logs / "merge-queue" / "заявки").mkdir(parents=True)
    (logs / "вызовы-агентов.jsonl").write_text("\n".join(calls) + "\n", encoding="utf-8")
    (logs / "merge-queue" / "заявки" / "1.json").write_text(json.dumps({"ветка": "queued-branch"}), encoding="utf-8")
    (logs / "merge-queue" / "заявки" / "2.json").write_text(json.dumps({"ветка": "lost-branch"}), encoding="utf-8")
    (logs / "заявки-на-файлы.jsonl").write_text(
        row("file.claim", "-", 5, путь=f"{repo}/scripts/claimed.py", агент="a5") + "\n"
        + row("file.claim", "-", 5, "t.claimed-card", путь="/tmp/x", агент="-") + "\n", encoding="utf-8")
    (logs / "внимание.jsonl").write_text(json.dumps(
        {"id": "1700000000.000001", "слово": "прямо сейчас", "метка": time.time()}) + "\n", encoding="utf-8")
    (logs / "priyomka").mkdir()
    for name in ("t.retest", "t.retest-path", "t.real-fail"):
        failed = logs / "priyomka" / f"{name}.вывод"
        failed.write_text("упало\n", encoding="utf-8")
        os.utime(failed, (time.time() - 3 * 86400,) * 2)
    letter = top / "net" / "находки" / "copy" / "2026-12-01-x.md"
    letter.parent.mkdir(parents=True)
    letter.write_text("Красна scripts/letter.py, а scripts/no-such.py у нас нет.\n", encoding="utf-8")
    conf = top / "harness.conf"
    conf.write_text(f'EVOLUTION_DIR="{top / "net"}"\nACTIVE_LINE="h"\n', encoding="utf-8")
    env = dict(host_isolated_env(), PROJECT_DIR=str(repo), LOG_DIR=str(logs), HARNESS_LOG_DIR=str(logs),
               HARNESS_CONF=str(conf), HARNESS_ACTIVE_LINE="h", CLAUDE_PROJECTS_DIR=str(top / "claude"),
               PYTHONDONTWRITEBYTECODE="1")
    return {"top": top, "root": root, "env": env, "memory": logs / "parallel-tasks" / "history.json"}


def ask(stand: dict, cards: list, *flags: str) -> str:
    path = stand["top"] / "dev-map.yaml"
    path.write_text(yaml.safe_dump({"queue": [], "lines": [{"id": "h", "tasks": cards}]},
                                   allow_unicode=True, sort_keys=False), encoding="utf-8")
    done = subprocess.run([sys.executable, str(stand["root"] / "scripts" / "work-queue.py"), str(path),
                           "--запустить", *flags], capture_output=True, text=True, env=stand["env"], timeout=120)
    return done.stdout + done.stderr


def offered(text: str) -> dict:
    """id → строка файлов предложения, в порядке вывода."""
    return dict(re.findall(r"^  \d+\. (\S+) — .*\n     почему: .*\n     файлы (.*)$", text, re.M))


def noted(text: str, task_id: str) -> str:
    """Предложение целиком: от строки задачи до следующей."""
    found = re.search(rf"^  \d+\. {re.escape(task_id)} — .*\n(?:     .*\n)*", text, re.M)
    return found[0] if found else ""


def refused(text: str) -> dict:
    kinds, kind = {}, ""
    for line in text.partition("не готовы:")[2].partition("запас мал:")[0].splitlines():
        head, item = re.match(r"  (\S.*): \d+$", line), re.match(r"    (\S+) — (.*)", line)
        if head:
            kind = head[1]
        elif item:
            kinds[item[1]] = f"{kind}: {item[2]}"
    return kinds


def snapshot(stand: dict) -> str:
    digest = hashlib.sha256()
    for folder in ("log", "proj", "code", "claude"):
        for path in sorted(p for p in (stand["top"] / folder).rglob("*") if p.is_file() and p.parent != stand["memory"].parent):
            digest.update(str(path).encode() + path.read_bytes())
    return digest.hexdigest()


CASES = FAILURES = 0


def check(name: str, ok: bool, got="") -> None:
    global CASES, FAILURES
    CASES += 1
    FAILURES += not ok
    print(f"  {'ок   ' if ok else 'ПЛОХО'} {name}" + ("" if ok else f" — вышло: {str(got)[:400]}"))


def main() -> int:
    with tempfile.TemporaryDirectory(prefix="wq-disjoint-") as tmp:
        stand = build(Path(tmp).resolve())
        text = ask(stand, CARDS, "90", "--все")
        yes, no = offered(text), refused(text)

        def says(task_id: str, *words: str) -> None:
            got = no.get(task_id, "")
            check(f"{task_id} не предложена: {', '.join(words)}",
                  task_id not in yes and all(w in got for w in words), got or text[-300:])

        check("команда отвечает «запустить сейчас»", text.startswith("запустить сейчас:"), text)
        check("первая из двух с общим файлом предложена", "t.shared-1" in yes, text)
        says("t.shared-2", "пересекается", "t.shared-1", "scripts/shared.py")
        says("t.on-live", "пересекается", "помощник «идущий»", "scripts/live.py")
        says("t.on-resumed", "пересекается", "помощник «возобновлённый»")
        says("t.on-silent", "пересекается", "помощник «молчащий»")
        says("t.on-queued", "пересекается", "ветка очереди queued-branch")
        check("файл законченного помощника свободен", "t.on-finished" in yes, no)
        says("t.running", "уже ведётся", "помощник «идущий»")
        check("общие файлы не пересечение: обе задачи предложены", {"t.registry-1", "t.registry-2"} <= set(yes), no)
        for task_id in ("t.no-files", "t.author", "t.kin"):
            says(task_id, "файлы не известны", "одну")
        says("t.on-committed", "пересекается", "помощник «закоммитивший»", "scripts/committed.py")
        says("t.on-claimed", "пересекается", "помощник «закоммитивший»", "scripts/claimed.py")
        says("t.on-new", "пересекается", "помощник «идущий»", "scripts/brand-new.py")
        check("файл зависшего помощника свободен", "t.on-hung" in yes, no.get("t.on-hung"))
        says("t.on-fresh", "пересекается", "неслитая ветка fresh-branch", "scripts/fresh.py")
        says("t.unmerged-2d", "уже ведётся", "неслитая ветка ripe-branch")
        check("старая ветка названа с возрастом",
              "есть старая ветка old-branch, 5 суток" in noted(text, "t.first-old-branch"), noted(text, "t.first-old-branch"))
        check("задача со старой веткой — ниже прочих", list(yes)[-1:] == ["t.first-old-branch"], list(yes))
        check("файлы старой ветки свободны", "t.on-old" in yes, no.get("t.on-old"))
        says("t.queued-card", "уже ведётся", "в очереди слияния")
        says("t.recent", "уже ведётся", "свежий коммит")
        says("t.claimed-card", "уже ведётся", "свежая заявка")
        says("t.running-mate", "уже ведётся", "пачку")
        says("t.umbrella", "уже ведётся", "зонтик")
        says("t.builder", "уже ведётся", "строитель")
        check("непрочитанная ветка очереди названа", "не прочитано" in text and "lost-branch" in text, text[:300])
        for task_id in ("t.raw", "t.raw-fix", "t.copy-update-1234567-edits-patch-050000-ok", "t.partly-raw"):
            says(task_id, "сперва разбор")
        check("отчёт об обновлении — не задача", "t.copy-update-fa2a769-report-050000-ok" not in yes
              and "отчёт" in no.get("t.copy-update-fa2a769-report-050000-ok", ""), no)
        for task_id in ("t.close-idle", "t.close-rest", "t.close-items", "t.close-said"):
            says(task_id, "осталось закрыть")
        check("остаток кода и неслитое — работа", {"t.rest-code", "t.rest-item", "t.not-merged", "t.not-letter"} <= set(yes), no)
        says("t.frozen", "отложена владельцем", "пауза по имени")
        says("t.a-debt", "отложена владельцем", "мутации по запросу")
        check("долг без признака мутаций предложен", "t.b-debt" in yes, no.get("t.b-debt"))
        says("t.retest", "ждёт", "повтор приёмки")
        says("t.retest-path", "ждёт", "повтор приёмки")
        check("провал без починки — работа", "t.real-fail" in yes, no.get("t.real-fail"))
        check("файлы из поля так и названы", yes.get("t.declared-over-history") == "(карточка): scripts/new-file.py",
              yes.get("t.declared-over-history"))
        for task_id, source, name in (("t.history", "коммиты и текст карточки", "history.py"),
                                      ("t.text", "коммиты и текст карточки", "text.py"),
                                      ("t.letter", "письмо копии", "letter.py")):
            check(f"оценка названа оценкой: {task_id}", yes.get(task_id) == f"(оценка: {source}): scripts/{name}",
                  yes.get(task_id))
        check("слово владельца, за ним группа приоритета", list(yes)[:2] == ["t.owner-word", "t.first"], list(yes))
        says("t.paused", "отложена владельцем", "пауза владельца")
        says("t.waits", "ждёт", "t.no-files")
        says("t.folded", "уже ведётся", "сведена в t.no-files")
        says("t.unmerged", "уже ведётся", "неслитая ветка fresh-branch")
        check("ветка, слитая другим sha, не держит", "t.merged" in yes, no.get("t.merged"))
        check("запас назван числом", f"из запаса {len(yes)} " in text.splitlines()[0], text.splitlines()[0])
        check("запас не мал — карточек «одного шага» нет", bool(yes) and "запас мал" not in text, text)
        check("заголовок не обещает больше оценки", "по оценке" in text.splitlines()[0], text.splitlines()[0])
        two = offered(ask(stand, CARDS, "2"))
        check("просили две — названы две", len(two) == 2, two)

        check("память истории записана", stand["memory"].is_file())
        says("t.added-later", "файлы не известны")
        commit(stand["top"] / "proj", "scripts/added.py", "позже\n\nDev-Map: t.added-later", "v2\n", **OLD)
        later = ask(stand, CARDS, "90", "--все")
        check("новый коммит виден поверх памяти", "scripts/added.py" in offered(later).get("t.added-later", ""),
              refused(later).get("t.added-later"))
        if stand["memory"].is_file():
            stand["memory"].write_text("{не json", encoding="utf-8")
        check("испорченная память ответа не меняет", bool(offered(later)) and ask(stand, CARDS, "90", "--все") == later)

        few = [c for c in CARDS if c["id"] in ("t.first", "t.no-files", "t.two-steps", "t.waits", "t.running")]
        before = snapshot(stand)
        text = ask(stand, few)
        near = text.partition("запас мал:")[2]
        check("малый запас назван числом и порогом", near.startswith(" 1, нужно не меньше 10"), text)
        check("одного шага не хватает: без файлов и ждущая", "t.no-files — назвать файлы" in near
              and "t.waits — снять ожидание" in near, near)
        check("у кого не хватает двух шагов или кого уже ведут — не названы",
              bool(near) and "t.two-steps" not in near and "t.running" not in near, near)
        check("журналы, деревья и план не тронуты", bool(near) and before == snapshot(stand))
    print(f"ЗАПАС ЗАДАЧ: случаев {CASES}, неудач {FAILURES}")
    return 1 if FAILURES else 0


if __name__ == "__main__":
    sys.exit(main())
