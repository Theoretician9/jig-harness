#!/usr/bin/env python3
"""test_remote_run_typical.py — договор вида «типовая» клиента runner (замок 6г на втором сервере).

Клиент — scripts/remote-run.py типовая, тело коробки — scripts/typical-sandbox.py.

Договор:
    remote-run.py типовая --старое <каталог> --новое <git сборки> [--копии <каталог>] [--потолок-с N]
    0/1/2 — код судьи с runner, его вывод — в stdout; 10 — дверь закрыта или runner недоступен
    (вызывающий судит здесь); 11 — потолок вышел (здесь не перегонять).
Стороне runner ничего не ставится: задание — вида «пробы», одна ступень «пробы» с командой
`python3 scripts/typical-sandbox.py`. Приёмник runner (pre-receive из runner-setup.sh) берёт только пять
имён ссылок, поэтому деревья едут одной ссылкой «база» — коммитом-носителем: его родители — версии, а
ссылки.json называет их:
    старое                — коммит из каталога прошлого выпуска;
    сборка/head           — снимок файлов сборки, родитель — её HEAD; файлы равны HEAD — сам HEAD; сборка/tags/<метка>, сборка/remotes/<удалённый>/<ветка>;
    копии                 — выжимка страниц копий: только поле «версия_харнеса» фронтматтера (И-3);
                            без --копии — EVOLUTION_DIR/серверы паспорта, как у судьи здесь.
Судья здесь идёт по файлам сборки, и выпуск до публикации лежит в них без коммита: одного HEAD мало —
судился бы прошлый выпуск. Тело называет судимое дерево строкой «судится дерево <sha>»; не то, что у файлов сборки, — 10.
Игнорируемое (.gitignore) не едет: в выпуск оно не входит.
Игрушке нужен docker, на runner его нет: тело зовёт судью с `--игрушка нет`, её судит publish.sh здесь.

Стенд клиента — стенд test_remote_run.py (свой каталог, подставной ssh, настоящие вход и runner-job
в стендовой двери), тело прогона — FAKE_BODY с кодом и выводом ступени из сценария.
Тело коробки судится на том, что отправил клиент: project.git стенда, свой файл задания, подставной судья.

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


def install_hook(st) -> None:
    """Настоящий приёмник runner в project.git стенда: без него проба зелена на ссылках, которых runner не берёт."""
    text = (ROOT / "harness" / "runner" / "runner-setup.sh").read_text(encoding="utf-8")
    body = text.split("\nHOOK='", 1)[1].split("\nexit 0'", 1)[0] + "\nexit 0\n"
    hook = st.server / "repo" / "project.git" / "hooks" / "pre-receive"
    hook.parent.mkdir(exist_ok=True)
    hook.write_text(body.replace("/usr/local/bin/runner-entry", str(st.server / "code" / "runner-entry")),
                    encoding="utf-8")
    hook.chmod(0o755)


def make_build(root: Path) -> tuple[Path, str]:
    """Git сборки: два выпуска, метка v0.1.0 на первом, ссылка публичной ветки на втором."""
    build = root / "сборка"
    build.mkdir()
    git(build, "init", "-q", "-b", "master")
    for number in (1, 2):
        (build / "VERSION").write_text(f"0.{number}.0\n", encoding="utf-8")
        git(build, "add", "-A")
        git(build, "commit", "-q", "-m", f"выпуск {number}")
        if number == 1:
            git(build, "tag", "v0.1.0")
    head = git(build, "rev-parse", "HEAD")
    git(build, "update-ref", "refs/remotes/public/main", head)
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


def files_tree(build: Path) -> str:
    """Дерево git файлов сборки: своя копия с пустым индексом, сама сборка не трогается."""
    with tempfile.TemporaryDirectory(prefix="proba-tree-") as tmp:
        copy = Path(tmp) / "копия"
        shutil.copytree(build, copy, ignore=shutil.ignore_patterns(".git"))
        git(copy, "init", "-q")
        git(copy, "add", "-A")
        return git(copy, "write-tree")


def judged(build: Path, said: str) -> str:
    """Вывод ступени: строка тела о судимом дереве и слова судьи."""
    return f"типовая копия: судится дерево {files_tree(build)}\n{said}"


def refs_of(st, run_id: str) -> dict:
    """Версии прогона из ссылки.json коммита-носителя: имя → sha."""
    said = show(st, f"refs/runs/{run_id}/база:ссылки.json")
    return json.loads(said) if said.startswith("{") else {}


def show(st, ref: str) -> str:
    done = subprocess.run(["git", "show", ref], cwd=st.server / "repo" / "project.git",
                          capture_output=True, text=True)
    return done.stdout if done.returncode == 0 else f"нет: {done.stderr.strip()[:80]}"


def note_refs(st, run_id: str) -> list[str]:
    """Версии прогона, в дереве которых есть текст страницы копии сверх версии."""
    refs = refs_of(st, run_id)
    if not refs:
        return ["версий прогона нет — судить нечего"]
    return [name for name, sha in refs.items()
            if subprocess.run(["git", "grep", "-q", PAGE_NOTE, sha],
                              cwd=st.server / "repo" / "project.git", capture_output=True).returncode == 0]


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
    install_hook(st)
    old, build, pages, head = make_inputs(root)
    trr.set_body(st, код=0, вывод=judged(build, "типовая копия: встал, новых красных нет\n"))
    done = typical(st, old, build, pages)
    run_id = last_run_id(st)
    job = trr.received(st, run_id)
    check("(т2) задание вида «пробы», ступень — тело коробки, потолок 60",
          ("пробы", STEP, {"пробы": 60}), (job.get("вид"), job.get("ступени"), job.get("потолки_с")))

    # (т3) деревья — ссылками прогона в project.git.
    refs = refs_of(st, run_id)
    check("(т3) старое — коммит из каталога: harness/VERSION прошлого выпуска",
          "старое\n", show(st, f"{refs.get('старое')}:harness/VERSION"))
    check("(т3) сборка: HEAD, метка и публичная ветка под своими именами",
          (head, True, head),
          (refs.get("сборка/head"), "сборка/tags/v0.1.0" in refs, refs.get("сборка/remotes/public/main")))

    # (т4) страницы копий: уезжает только версия (И-3).
    check("(т4) копии: только «версия_харнеса» фронтматтера",
          "---\nверсия_харнеса: 0.1.0\n---\n", show(st, f"{refs.get('копии')}:copy-a.md"))
    check("(т4) текста страницы копии нет ни в одной ссылке прогона", [], note_refs(st, run_id))

    sandbox_cases(check, root, st, run_id, head)

    # (т5) код судьи 0 — код клиента 0, вывод судьи — в stdout.
    check("(т5) код судьи 0 — 0, строка судьи в stdout",
          (0, True), (done.returncode, "типовая копия: встал, новых красных нет" in done.stdout))

    # (т6) код судьи 1 — 1 и его строка: не 0 «итог получен», как у видов пробы/мутации.
    trr.set_body(st, код=1, вывод=judged(build, "типовая копия: новая красная «x»: вывод\n"))
    done = typical(st, old, build, pages)
    check("(т6) код судьи 1 — 1, строка новой красной в stdout",
          (1, True), (done.returncode, "новая красная «x»" in done.stdout))

    # (т7) код судьи 2 («стенд не собрался») — 2, не 10: решение об откате — у вызывающего.
    trr.set_body(st, код=2, вывод=judged(build, "типовая копия: стенд не собрался — нет tmux\n"))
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

    # (т10) publish.sh каталог копий не называет: версии копий всё равно едут, старейшая — старое дерево.
    network = root / "сеть"
    shutil.copytree(pages, network / "серверы")
    root, st = trr.with_server(conf_extra=f'EVOLUTION_DIR="{network}"\n')
    roots.append(root)
    install_hook(st)
    old, build, _, _ = make_inputs(root)
    trr.set_body(st, код=0, вывод="")
    st.run("типовая", "--старое", str(old), "--новое", str(build), "--потолок-с", "60")
    check("(т10) без --копии — страницы EVOLUTION_DIR паспорта", "---\nверсия_харнеса: 0.1.0\n---\n",
          show(st, f"{refs_of(st, last_run_id(st)).get('копии')}:copy-a.md"))

    uncommitted_cases(check, roots)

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
from pathlib import Path
args = dict(zip(sys.argv[1::2], sys.argv[2::2]))
def refs(repo):
    out = subprocess.run(["git", "-C", repo, "for-each-ref", "--format=%(refname)"], capture_output=True, text=True)
    return sorted(out.stdout.split())
seen = {"старое": open(args["--старое"] + "/harness/VERSION", encoding="utf-8").read(),
        "ссылки_новое": refs(args["--новое"]),
        "head_новое": subprocess.run(["git", "-C", args["--новое"], "rev-parse", "HEAD"],
                                     capture_output=True, text=True).stdout.strip(),
        "файлы_новое": {str(p.relative_to(args["--новое"])): p.read_text(encoding="utf-8")
                        for p in sorted(Path(args["--новое"]).rglob("*"))
                        if p.is_file() and ".git" not in p.relative_to(args["--новое"]).parts},
        "игрушка": args.get("--игрушка"),
        "копии": open(args["--копии"] + "/copy-a.md", encoding="utf-8").read()}
print("судья: " + json.dumps(seen, ensure_ascii=False))
sys.exit(2)  # не 1: падение тела трассировкой тоже даёт 1
'''


def run_sandbox(root: Path, st, run_id: str) -> tuple[subprocess.CompletedProcess, dict]:
    """Тело коробки на версиях прогона, отправленных клиентом → (процесс, что увидел судья)."""
    job = root / "задание.json"
    job.write_text(json.dumps({"id": run_id}), encoding="utf-8")
    judge = root / "judge.py"
    judge.write_text(FAKE_JUDGE, encoding="utf-8")
    env = dict(os.environ, TYPICAL_SANDBOX_JOB=str(job), TYPICAL_SANDBOX_JUDGE=str(judge), TMPDIR=str(root),
               TYPICAL_SANDBOX_REPO=str(st.server / "repo" / "project.git"))
    done = subprocess.run([sys.executable, str(SANDBOX)], env=env, capture_output=True, text=True, timeout=60)
    line = next((s for s in done.stdout.splitlines() if s.startswith("судья: ")), "")
    return done, json.loads(line[len("судья: "):]) if line else {}


def build_state(build: Path) -> tuple:
    """Что клиент не смеет менять: байты индекса, ссылки, список объектов."""
    objects = sorted(str(p.relative_to(build)) for p in (build / ".git" / "objects").rglob("*"))
    return (build / ".git" / "index").read_bytes(), git(build, "for-each-ref"), git(build, "rev-parse", "HEAD"), objects


def uncommitted_cases(check, roots: list) -> None:
    """(т11)–(т12) Выпуск до публикации: новое — в файлах и индексе сборки, HEAD — прошлый выпуск."""
    root, st = trr.with_server()
    roots.append(root)
    install_hook(st)
    old, build, pages, _ = make_inputs(root)
    for name, text in (("сторож.py", "старый\n"), ("снят.py", "снят\n"), (".gitignore", "*.pyc\n")):
        (build / name).write_text(text, encoding="utf-8")
    git(build, "add", "-A")
    git(build, "commit", "-q", "-m", "прошлый выпуск")
    head = git(build, "rev-parse", "HEAD")
    (build / "сторож.py").write_text("новый\n", encoding="utf-8")
    (build / "проба.py").write_text("новая\n", encoding="utf-8")
    (build / "снят.py").unlink()
    git(build, "add", "-A")
    (build / "VERSION").write_text("0.3.0\n", encoding="utf-8")  # publish.sh пишет её после индекса
    (build / "мусор.pyc").write_text("байткод\n", encoding="utf-8")
    before = build_state(build)
    trr.set_body(st, код=0, вывод=judged(build, "типовая копия: встал\n"))
    done = typical(st, old, build, pages)
    check("(т11) сборка без коммита — вердикт получен", 0, done.returncode)
    run_id = last_run_id(st)
    boxed, seen = run_sandbox(root, st, run_id)
    check("(т11) судится новое: правка, новый файл, снятый файл, VERSION после индекса; игнорируемое не едет",
          {".gitignore": "*.pyc\n", "VERSION": "0.3.0\n", "проба.py": "новая\n", "сторож.py": "новый\n"},
          seen.get("файлы_новое"))
    check("(т11) родитель снимка — HEAD сборки", head,
          git(st.server / "repo" / "project.git", "rev-parse", f"{refs_of(st, run_id).get('сборка/head')}^"))
    check("(т11) индекс, ссылки и объекты сборки не тронуты", True, before == build_state(build))
    check("(т11) тело называет судимое дерево", True,
          f"типовая копия: судится дерево {files_tree(build)}" in boxed.stdout.splitlines())

    # (т12) судилось не то, что в файлах сборки, или тело дерева не назвало — не вердикт.
    stale = git(build, "rev-parse", "HEAD^{tree}")
    for name, said in (("другое дерево", f"типовая копия: судится дерево {stale}\nтиповая копия: встал\n"),
                       ("дерево не названо", "типовая копия: встал\n")):
        trr.set_body(st, код=0, вывод=said)
        told, reason, code = trr.fallback_reason(st, typical(st, old, build, pages))
        check(f"(т12) {name} — 10, причина «итог runner неполный»",
              (True, True, 10), (told, "итог runner неполный" in (reason or ""), code))


def sandbox_cases(check, root: Path, st, run_id: str, head: str) -> None:
    """Тело коробки: версии прогона, отправленные клиентом → деревья → судья; код судьи — код тела."""
    done, seen = run_sandbox(root, st, run_id)
    check("(к1) код судьи — код тела коробки", 2, done.returncode)
    check("(к2) старое — дерево коммита «старое»", "старое\n", seen.get("старое"))
    check("(к3) новое — клон сборки: HEAD, метка и публичная ветка под родными именами",
          (head, ["refs/remotes/public/main", "refs/tags/v0.1.0"]),
          (seen.get("head_новое"), [r for r in seen.get("ссылки_новое", []) if not r.startswith("refs/heads/")]))
    check("(к4) копии — выжимка страниц", "---\nверсия_харнеса: 0.1.0\n---\n", seen.get("копии"))
    check("(к5) игрушку на runner не судят: docker там нет", "нет", seen.get("игрушка"))
    done, _ = run_sandbox(root, st, "нет-такого-прогона")
    check("(к6) версий нет — код 3, а не «новая красная» 1", 3, done.returncode)


def main() -> int:
    cases = Cases()
    roots: list[Path] = []
    try:
        client_cases(cases.check, roots)
    finally:
        for root in roots:
            shutil.rmtree(root, ignore_errors=True)
    print(f"test_remote_run_typical: {'зелёный' if cases.ok else 'КРАСНЫЙ'} ({cases.paths} случаев, "
          f"ПЛОХО {cases.failures})")
    return 0 if cases.ok else 1


if __name__ == "__main__":
    sys.exit(main())
