#!/usr/bin/env python3
"""Проба ключей хранилища ответов git (`scripts/lib/git_store.py`).

Откуда взято. Тревога 01.12.2026: сборка доски 672 задач шла 375–419 с, из
них git ~300–340 с, а крон зовёт её раз в 5 минут. Хранилище отдаёт ответ git
прошлой сборки, пока ключ тот же. Цена ошибки ключа — доска, молча судящая
по старому файлу. Поэтому судится главное: любая смена того, от чего зависит
ответ (содержимое файла в дереве, индекс, новый коммит по файлу), даёт новый
ключ, и спрос по нему идёт к живому git; ответ, который от ключа не зависит
(часы, ссылки, несколько путей), не хранится вовсе.

Стенд — свой временный git-репозиторий и свой каталог хранилища.

Прогон:
    python3 scripts/test_git_store.py
Последняя строка: «ХРАНИЛИЩЕ GIT: путей N, неудач M»; код 0 — все пути зелёные.
"""
import importlib.util
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE / "lib"))
from stand import git_with  # noqa: E402

TMP = Path(tempfile.mkdtemp(prefix="test-git-store-"))
REPO = TMP / "repo"
REPO.mkdir()
paths = failures = 0


def check(condition: bool, good: str, bad: str) -> None:
    global paths, failures
    paths += 1
    if condition:
        print("ок  · " + good)
    else:
        failures += 1
        print("ПЛОХО · " + bad)


git = git_with(config=("user.name=p", "user.email=p@p"))


def write(name: str, text: str) -> None:
    (REPO / name).parent.mkdir(parents=True, exist_ok=True)
    (REPO / name).write_text(text, encoding="utf-8")


# Дверь для мутаций КОПИИ: путь хранилища; по умолчанию живой файл.
STORE_UNDER_TEST = os.environ.get("GIT_STORE_UNDER_TEST") or str(HERE / "lib" / "git_store.py")
spec = importlib.util.spec_from_file_location("git_store", STORE_UNDER_TEST)
store_module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(store_module)

git(REPO, "init", "-q")
write("a.txt", "один\nдва\n")
write("b.txt", "соседний\n")
git(REPO, "add", "-A")
git(REPO, "commit", "-qm", "база")
write("a.txt", "один\nдва\nтри\n")
git(REPO, "add", "-A")
git(REPO, "commit", "-qm", "правка a")
FIRST = git(REPO, "rev-list", "--max-parents=0", "HEAD")
KW = {"capture_output": True, "text": True}


def store():
    """Свежий экземпляр: каждая сборка видит историю и дерево заново."""
    return store_module.AnswerStore(TMP / "store", subprocess.run)


def ask(where, args: list) -> str | None:
    """Как обёртка сборки: ответ из хранилища, иначе живой git и запись."""
    key = where.key(args, KW)
    if key is None:
        return subprocess.run(args, **KW).stdout
    got = where.get(key, args)
    if got is None:
        got = subprocess.run(args, **KW)
        where.put(key, got, args, KW)
    return got.stdout


BLAME = ["git", "-C", str(REPO), "blame", "--line-porcelain", "--", "a.txt"]
LOG_P = ["git", "-C", str(REPO), "log", "-p", "-U0", "--reverse", "--format=COMMIT %H",
         f"{FIRST}^..HEAD", "--", "a.txt"]
DIFF_BASE = ["git", "-C", str(REPO), "diff", "-U0", f"{FIRST}^", "--", "a.txt"]
DIFF_WORK = ["git", "-C", str(REPO), "diff", "-U0", "HEAD", "--", "a.txt"]
FILE_CALLS = {"blame": BLAME, "log -p": LOG_P, "diff SHA^": DIFF_BASE, "diff HEAD": DIFF_WORK}

print("── ключ есть и стоит на месте ──")
base = {name: store().key(args, KW) for name, args in FILE_CALLS.items()}
check(all(base.values()), "у blame, `log -p`, `diff SHA^`, `diff HEAD` по одному файлу ключ есть",
      f"ключа нет: {[n for n, k in base.items() if not k]} — хранилище их не ускорит")
again = {name: store().key(args, KW) for name, args in FILE_CALLS.items()}
check(again == base, "тот же файл, та же история — тот же ключ в новой сборке",
      "ключ плавает без смены входов — хранилище никогда не попадёт")

print("── смена входов — новый ключ, свежий ответ ──")


def without_clock(answer):
    """Blame незакоммиченной строки несёт текущую секунду: два честных ответа по разные стороны
    границы секунды различались бы — сравниваем без полей времени."""
    if not isinstance(answer, str):
        return answer
    return "\n".join(line for line in answer.splitlines()
                     if not line.startswith(("author-time ", "committer-time ")))


def changed(what: str, act, names=tuple(FILE_CALLS), answer_moves=True) -> None:
    global base
    old = {name: without_clock(ask(store(), FILE_CALLS[name])) for name in names}
    act()
    now = {name: store().key(FILE_CALLS[name], KW) for name in names}
    same = [name for name in names if now[name] == base[name]]
    check(not same, f"{what} — ключ новый у {', '.join(names)}",
          f"{what}, а ключ прежний у {same} — сборка отдаст старый ответ")
    live = {name: without_clock(subprocess.run(FILE_CALLS[name], **KW).stdout) for name in names}
    stored = {name: without_clock(ask(store(), FILE_CALLS[name])) for name in names}
    stale = [name for name in names if stored[name] != live[name]]
    check(not stale and (not answer_moves or any(old[n] != live[n] for n in names)),
          f"{what} — ответ через хранилище равен живому git",
          f"{what}: через хранилище старый ответ у {stale}")
    base.update(now)


changed("правка файла в рабочем дереве", lambda: write("a.txt", "один\nдва\nтри\nв работе\n"))
changed("правка попала в индекс", lambda: git(REPO, "add", "a.txt"), names=("blame",), answer_moves=False)
changed("новый коммит по файлу", lambda: git(REPO, "commit", "-qm", "ещё a"), names=("blame", "log -p", "diff SHA^"))

print("── чужой файл не сбивает ключ ──")
before = {name: store().key(args, KW) for name, args in FILE_CALLS.items()}
write("b.txt", "соседний\nправлен\n")
git(REPO, "add", "-A")
git(REPO, "commit", "-qm", "правка b")
kept = {name: store().key(args, KW) for name, args in FILE_CALLS.items()}
check(kept == before,
      "коммит по другому файлу ключи a.txt не меняет — хранилище попадает дальше",
      "коммит по другому файлу сменил ключи a.txt — после каждого коммита хранилище пусто")

print("── что не хранится ──")
root = ["git", "-C", str(REPO)]
head = git(REPO, "rev-parse", "HEAD")
NO_KEY = {
    "относительное время": root + ["log", "--format=%ar", "--", "a.txt"],
    "--since": root + ["log", "--since=1.day", "--", "a.txt"],
    "без пути": root + ["log", "--format=%H"],
    "два пути": root + ["log", "--format=%H", "--", "a.txt", "b.txt"],
    "каталог": root + ["log", "--format=%H", "--", "dir"],
    "имя ветки": root + ["log", "--format=%H", "master", "--", "a.txt"],
    "--follow": root + ["log", "--follow", "--format=%H", "--", "a.txt"],
    "--cached": root + ["diff", "--cached", "--", "a.txt"],
    "иная подкоманда": root + ["status", "--porcelain", "--", "a.txt"],
}
write("dir/c.txt", "в каталоге\n")
git(REPO, "add", "-A")
git(REPO, "commit", "-qm", "каталог")
leaked = [name for name, args in NO_KEY.items() if store().key(args, KW) is not None]
check(not leaked, f"ответы, не определённые ключом, мимо хранилища ({len(NO_KEY)} видов)",
      f"получили ключ: {leaked}")
check(store().key(root + ["log", "--format=%H", "--", "a.txt"], {"capture_output": True}) is None,
      "байтовый вызов (без text) мимо хранилища", "байтовый вызов получил ключ")
check(store().key(root + ["show", "--format=%B", head], KW) is not None,
      "`show <полный sha>` без пути — ключ есть (коммит неизменен)", "`show <sha>` без ключа")
check(store().key(root + ["show", "HEAD"], KW) is None,
      "`show HEAD` без пути мимо хранилища: HEAD движется", "`show HEAD` получил ключ")

print("── blame названного коммита ──")
OLD_BLAME = root + ["blame", "--line-porcelain", FIRST, "--", "a.txt"]
old_key = store().key(OLD_BLAME, KW)
old_text = (REPO / "a.txt").read_text(encoding="utf-8")
write("a.txt", old_text + "правка в работе\n")
check(old_key is not None and store().key(OLD_BLAME, KW) == old_key != store().key(
    root + ["blame", "--line-porcelain", head, "--", "a.txt"], KW),
      "правка файла ключа не меняет, другой коммит — меняет", "ключ blame названного коммита зависит от дерева")
write("a.txt", old_text)

print("── blame по поданному содержимому ──")
STDIN_BLAME = root + ["blame", "--line-porcelain", "--contents", "-", "--", "a.txt"]
committed, edited = ({**KW, "input": (REPO / "a.txt").read_text(encoding="utf-8") + tail} for tail in ("", "чужая\n"))
keys = [store().key(STDIN_BLAME, kw) for kw in (committed, edited)]
check(all(keys) and keys[0] != keys[1], "ключ есть и несёт ввод", f"ключи двух разных вводов: {keys}")
where = store()
if all(keys):
    for key, kw in zip(keys, (committed, edited)):
        where.put(key, subprocess.run(STDIN_BLAME, **kw), STDIN_BLAME, kw)
    check(where.get(keys[0], STDIN_BLAME) is not None and where.get(keys[1], STDIN_BLAME) is None,
          "закоммиченное сохранено, строки вне коммита (время — текущее) нет", "сохранено не то")
check(store().key(root + ["log", "--format=%H", "--", "a.txt"], committed) is None,
      "ввод у другой подкоманды — мимо хранилища", "log с вводом получил ключ")
check(store().key(BLAME, dict(KW, input=None)) is not None,
      "пустой ввод (input=None) — не ввод: ответ хранится", "вызов с input=None идёт мимо хранилища живым git")

print("── файл сменился посреди сборки ──")
kept = (REPO / "a.txt").read_text(encoding="utf-8")
where = store()
where.key(DIFF_WORK[:4] + ["--numstat"] + DIFF_WORK[4:], KW)  # сборка уже запомнила содержимое файла
write("a.txt", kept + "мимолётная\n")
moved = ask(where, DIFF_WORK)
write("a.txt", kept)
clean = subprocess.run(DIFF_WORK, **KW).stdout
check(moved != clean and ask(store(), DIFF_WORK) == clean,
      "правка посреди сборки и её откат: следующая сборка отдаёт ответ чистого дерева",
      "ответ о правке посреди сборки лёг под ключ чистого файла")

print("── отказ git не хранится, лишнее убирается ──")
where = store()
missing = root + ["blame", "--line-porcelain", "--", "нет.txt"]
key = where.key(missing, KW)
if key is not None:
    where.put(key, subprocess.run(missing, **KW), missing, KW)
    check(where.get(key, missing) is None, "отказ git (код не 0) не сохранён",
          "отказ git сохранён — временная беда станет вечной")
fresh = store()
ask(fresh, BLAME)
gone = fresh.prune()
left = sorted(p.name for p in (TMP / "store").glob("*/*"))
check(gone > 0 and left == [fresh.key(BLAME, KW)],
      f"prune оставил только спрошенное этой сборкой (убрано {gone})",
      f"prune: убрано {gone}, осталось {len(left)}")

shutil.rmtree(TMP, ignore_errors=True)
print(f"ХРАНИЛИЩЕ GIT: путей {paths}, неудач {failures}")
sys.exit(1 if failures else 0)
