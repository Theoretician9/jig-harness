#!/usr/bin/env python3
"""test_remote_run_typical.py — договор вида «типовая» клиента runner (замок 6г на втором сервере).

Клиент — scripts/remote-run.py типовая, тело коробки — scripts/typical-sandbox.py.

Договор:
    remote-run.py типовая --старое <каталог> --новое <git сборки> [--копии <каталог>] [--потолок-с N]
    0/1/2 — код судьи с runner, его вывод — в stdout; 10 — дверь закрыта или runner недоступен
    (вызывающий судит здесь); 11 — потолок вышел (здесь не перегонять).
Стороне runner ничего не ставится: задание — вида «пробы», одна ступень «пробы» с командой
`python3 scripts/typical-sandbox.py`; деревья — ссылки refs/runs/<id>/… в project.git:
    старое                — коммит из каталога прошлого выпуска;
    сборка/head           — HEAD сборки; сборка/tags/<метка>, сборка/remotes/<удалённый>/<ветка>;
    копии                 — выжимка страниц копий: только поле «версия_харнеса» фронтматтера (И-3).

Стенд клиента — стенд test_remote_run.py (свой каталог, подставной ssh, настоящие вход и runner-job
в стендовой двери), тело прогона — FAKE_BODY с кодом и выводом ступени из сценария.
Тело коробки судится отдельно: свой голый репозиторий, свой файл задания, подставной судья.

Двери: HARNESS_REMOTE_RUN — копия клиента под мутацией, HARNESS_TYPICAL_SANDBOX — копия тела коробки.

    python3 scripts/test_remote_run_typical.py
Код возврата: 0 — все случаи ок, 1 — есть ПЛОХО.
"""
from __future__ import annotations

import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = Path(os.environ.get("HARNESS_SCRIPTS") or ROOT / "scripts")
sys.path.insert(0, str(SCRIPTS / "lib"))
from selftest_cases import Cases  # noqa: E402

SANDBOX = Path(os.environ.get("HARNESS_TYPICAL_SANDBOX") or SCRIPTS / "typical-sandbox.py")
PAGE_NOTE = "заметка-страницы-42"
STEP = [{"имя": "пробы", "команда": ["python3", "scripts/typical-sandbox.py"]}]


def load_stand_module():
    spec = importlib.util.spec_from_file_location("test_remote_run", SCRIPTS / "test_remote_run.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


trr = load_stand_module()
git = trr.git

# Тело прогона стенда: ступень берёт код и вывод из сценария body.json («код», «вывод»).
_CODE_FROM = '{"имя": step["имя"], "код": 0,'
_OUT_AT = 'temp.rename(root / "results" / run_id)'
assert _CODE_FROM in trr.FAKE_BODY and _OUT_AT in trr.FAKE_BODY, "FAKE_BODY стенда сменил форму"
TYPICAL_BODY = trr.FAKE_BODY.replace(_CODE_FROM, '{"имя": step["имя"], "код": scenario.get("код", 0),').replace(
    _OUT_AT, 'if outcome == "готов":\n    (temp / "вывод-пробы.log").write_text(scenario.get("вывод", ""), '
             'encoding="utf-8")\n' + _OUT_AT)
trr.SERVER_FILES = {**trr.RUNNER_FILES, "runner-run": TYPICAL_BODY.encode()}


def make_build(root: Path) -> tuple[Path, str]:
    """Git сборки: два выпуска, метка v0.1.0 на первом, ссылка публичной ветки на втором."""
    build = root / "сборка"
    build.mkdir()
    git("init", "-q", "-b", "master", cwd=build)
    for number in (1, 2):
        (build / "VERSION").write_text(f"0.{number}.0\n", encoding="utf-8")
        git("add", "-A", cwd=build)
        git("commit", "-q", "-m", f"выпуск {number}", cwd=build)
        if number == 1:
            git("tag", "v0.1.0", cwd=build)
    head = git("rev-parse", "HEAD", cwd=build)
    git("update-ref", "refs/remotes/public/main", head, cwd=build)
    return build, head


def make_inputs(root: Path) -> tuple[Path, Path, Path, str]:
    old = root / "старое"
    (old / "harness").mkdir(parents=True)
    (old / "harness" / "VERSION").write_text("старое\n", encoding="utf-8")
    pages = root / "копии"
    pages.mkdir()
    (pages / "copy-a.md").write_text(f"---\nверсия_харнеса: 0.1.0\nадрес: {PAGE_NOTE}\n---\nзаметки: {PAGE_NOTE}\n",
                                     encoding="utf-8")
    build, head = make_build(root)
    return old, build, pages, head


def typical(st, old: Path, build: Path, pages: Path, ceiling: str = "60") -> subprocess.CompletedProcess:
    return st.run("типовая", "--старое", str(old), "--новое", str(build), "--копии", str(pages),
                  "--потолок-с", ceiling)


def refs_of(st, run_id: str) -> dict:
    """refs/runs/<id>/… project.git стенда: хвост ссылки после id → sha."""
    if not run_id:
        return {}
    prefix = f"refs/runs/{run_id}/"
    lines = git("for-each-ref", "--format=%(refname) %(objectname)", prefix,
                cwd=st.server / "repo" / "project.git").splitlines()
    return {ref[len(prefix):]: sha for ref, sha in (line.split() for line in lines)}


def show(st, ref: str) -> str:
    done = subprocess.run(["git", "show", ref], cwd=st.server / "repo" / "project.git",
                          capture_output=True, text=True)
    return done.stdout if done.returncode == 0 else f"нет: {done.stderr.strip()[:80]}"


def note_refs(st, run_id: str) -> list[str]:
    """Ссылки прогона, в дереве которых есть текст страницы копии сверх версии."""
    repo = st.server / "repo" / "project.git"
    if not refs_of(st, run_id):
        return ["ссылок прогона нет — судить нечего"]
    return [tail for tail in refs_of(st, run_id)
            if subprocess.run(["git", "grep", "-q", PAGE_NOTE, f"refs/runs/{run_id}/{tail}"],
                              cwd=repo, capture_output=True).returncode == 0]


def last_run_id(st) -> str:
    ids = trr.verb_ids(st, "прогнать")
    return ids[-1] if ids else ""


def client_cases(check, roots: list) -> None:
    # (т1) дверь закрыта: код 10, ни одного ssh — publish.sh судит здесь, как сейчас.
    root, st = trr.with_stand(runner="")
    roots.append(root)
    old, build, pages, _ = make_inputs(root)
    done = typical(st, old, build, pages)
    check("(т1) дверь закрыта — код 10, ssh не звался", (10, []), (done.returncode, st.calls()))

    # (т2) задание: вид «пробы», одна ступень с телом коробки, потолок из довода; стороне runner ничего нового.
    root, st = trr.with_server()
    roots.append(root)
    old, build, pages, head = make_inputs(root)
    trr.set_body(st, код=0, вывод="типовая копия: встал, новых красных нет\n")
    done = typical(st, old, build, pages)
    run_id = last_run_id(st)
    job = trr.received(st, run_id)
    check("(т2) задание вида «пробы», ступень — тело коробки, потолок 60",
          ("пробы", STEP, {"пробы": 60}), (job.get("вид"), job.get("ступени"), job.get("потолки_с")))

    # (т3) деревья — ссылками прогона в project.git.
    refs = refs_of(st, run_id)
    check("(т3) старое — коммит из каталога: harness/VERSION прошлого выпуска",
          "старое\n", show(st, f"refs/runs/{run_id}/старое:harness/VERSION"))
    check("(т3) сборка: HEAD, метка и публичная ветка под своими именами",
          (head, True, head),
          (refs.get("сборка/head"), "сборка/tags/v0.1.0" in refs, refs.get("сборка/remotes/public/main")))

    # (т4) страницы копий: уезжает только версия (И-3).
    check("(т4) копии: только «версия_харнеса» фронтматтера",
          "---\nверсия_харнеса: 0.1.0\n---\n", show(st, f"refs/runs/{run_id}/копии:copy-a.md"))
    check("(т4) текста страницы копии нет ни в одной ссылке прогона", [], note_refs(st, run_id))

    # (т5) код судьи 0 — код клиента 0, вывод судьи — в stdout.
    check("(т5) код судьи 0 — 0, строка судьи в stdout",
          (0, True), (done.returncode, "типовая копия: встал, новых красных нет" in done.stdout))

    # (т6) код судьи 1 — 1 и его строка: не 0 «итог получен», как у видов пробы/мутации.
    trr.set_body(st, код=1, вывод="типовая копия: новая красная «x»: вывод\n")
    done = typical(st, old, build, pages)
    check("(т6) код судьи 1 — 1, строка новой красной в stdout",
          (1, True), (done.returncode, "новая красная «x»" in done.stdout))

    # (т7) код судьи 2 («стенд не собрался») — 2, не 10: решение об откате — у вызывающего.
    trr.set_body(st, код=2, вывод="типовая копия: стенд не собрался — нет tmux\n")
    done = typical(st, old, build, pages)
    check("(т7) код судьи 2 — 2", (2, True), (done.returncode, "стенд не собрался" in done.stdout))

    # (т7б) код ступени вне 0/1/2 (судья упал трассировкой) — итог неполный, 10: судить здесь.
    trr.set_body(st, код=3, вывод="Traceback\n")
    said, reason, code = trr.fallback_reason(st, typical(st, old, build, pages))
    check("(т7б) код ступени 3 — 10, причина «итог runner неполный»",
          (True, True, 10), (said, "итог runner неполный" in (reason or ""), code))

    # (т8) потолок: 11, здесь не перегонять.
    trr.set_body(st, sleep=5)
    done = typical(st, old, build, pages, ceiling="2")
    check("(т8) потолок вышел — код 11", 11, done.returncode)

    # (т9) runner недоступен: 10 и строка «прогон локально».
    root, st = trr.with_stand()
    roots.append(root)
    old, build, pages, _ = make_inputs(root)
    st.scenario(code=255, stderr="ssh: connect to host stand.example port 22: Connection refused\n")
    done = typical(st, old, build, pages)
    check("(т9) runner недоступен — 10 и строка «прогон локально»",
          (True, 10), trr.fallback_reason(st, done)[0::2])


FAKE_JUDGE = r'''#!/usr/bin/env python3
import json, subprocess, sys
args = dict(zip(sys.argv[1::2], sys.argv[2::2]))
def refs(repo):
    out = subprocess.run(["git", "-C", repo, "for-each-ref", "--format=%(refname)"], capture_output=True, text=True)
    return sorted(out.stdout.split())
seen = {"старое": open(args["--старое"] + "/harness/VERSION", encoding="utf-8").read(),
        "ссылки_новое": refs(args["--новое"]),
        "head_новое": subprocess.run(["git", "-C", args["--новое"], "rev-parse", "HEAD"],
                                     capture_output=True, text=True).stdout.strip(),
        "копии": open(args["--копии"] + "/copy-a.md", encoding="utf-8").read()}
print("судья: " + json.dumps(seen, ensure_ascii=False))
sys.exit(2)  # не 1: падение тела трассировкой тоже даёт 1
'''


def sandbox_cases(check, roots: list) -> None:
    """Тело коробки: ссылки прогона → деревья во временном каталоге → судья; код судьи — код тела."""
    root = Path(tempfile.mkdtemp(prefix="typical-sandbox-stand-"))
    roots.append(root)
    old, build, pages, head = make_inputs(root)
    repo = root / "repo" / "project.git"
    git("init", "-q", "--bare", str(repo), cwd=root)
    run_id = "stand-1-1"
    old_commit = _commit_dir(root, old)
    copies = root / "копии-выжимка"
    copies.mkdir()
    (copies / "copy-a.md").write_text("---\nверсия_харнеса: 0.1.0\n---\n", encoding="utf-8")
    copies_commit = _commit_dir(root, copies)
    for source, refs in ((root / "git-dir", {f"refs/runs/{run_id}/старое": old_commit,
                                             f"refs/runs/{run_id}/копии": copies_commit}),
                         (build, {f"refs/runs/{run_id}/сборка/head": head,
                                  f"refs/runs/{run_id}/сборка/tags/v0.1.0": git("rev-parse", "v0.1.0", cwd=build),
                                  f"refs/runs/{run_id}/сборка/remotes/public/main": head})):
        git("push", "-q", str(repo), *(f"{sha}:{ref}" for ref, sha in refs.items()), cwd=source)
    job = root / "задание.json"
    job.write_text(json.dumps({"id": run_id}), encoding="utf-8")
    judge = root / "judge.py"
    judge.write_text(FAKE_JUDGE, encoding="utf-8")
    env = dict(os.environ, TYPICAL_SANDBOX_JOB=str(job), TYPICAL_SANDBOX_REPO=str(repo), TYPICAL_SANDBOX_JUDGE=str(judge),
               TMPDIR=str(root))
    done = subprocess.run([sys.executable, str(SANDBOX)], env=env, capture_output=True, text=True, timeout=60)
    line = next((s for s in done.stdout.splitlines() if s.startswith("судья: ")), "")
    seen = json.loads(line[len("судья: "):]) if line else {}
    check("(к1) код судьи — код тела коробки", 2, done.returncode)
    check("(к2) старое — дерево коммита «старое»", "старое\n", seen.get("старое"))
    check("(к3) новое — клон сборки: HEAD, метка и публичная ветка под родными именами",
          (head, ["refs/remotes/public/main", "refs/tags/v0.1.0"]),
          (seen.get("head_новое"), [r for r in seen.get("ссылки_новое", []) if not r.startswith("refs/heads/")]))
    check("(к4) копии — выжимка страниц", "---\nверсия_харнеса: 0.1.0\n---\n", seen.get("копии"))


def _commit_dir(root: Path, folder: Path) -> str:
    """Коммит из каталога во вспомогательном git стенда (root/git-dir)."""
    gitdir = root / "git-dir"
    if not gitdir.exists():
        git("init", "-q", "-b", "master", str(gitdir), cwd=root)
    env_git = ["--git-dir", str(gitdir / ".git"), "--work-tree", str(folder)]
    git(*env_git, "add", "-A", ".", cwd=folder)
    tree = git(*env_git, "write-tree", cwd=folder)
    git(*env_git, "read-tree", "--empty", cwd=folder)
    return git(*env_git, "commit-tree", tree, "-m", folder.name, cwd=folder)


def main() -> int:
    cases = Cases()
    roots: list[Path] = []
    try:
        client_cases(cases.check, roots)
        sandbox_cases(cases.check, roots)
    finally:
        for root in roots:
            shutil.rmtree(root, ignore_errors=True)
    print(f"test_remote_run_typical: {'зелёный' if cases.ok else 'КРАСНЫЙ'} ({cases.paths} случаев, "
          f"ПЛОХО {cases.failures})")
    return 0 if cases.ok else 1


if __name__ == "__main__":
    sys.exit(main())
