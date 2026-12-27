#!/usr/bin/env python3
"""Страницы Releases: release-page.py и сценарий GitHub Actions, который его зовёт.

Стенд — свой git-репозиторий с тегами и подставной gh в PATH: он помнит страницы в файле, вторую
страницу тому же тегу не даёт (как GitHub) и помнит, какая помечена последней. Настоящего GitHub
проба не касается. Шаг сценария исполняется как есть — текстом из его yaml.

    python3 scripts/test_release_page.py      # 0 — неудач 0, 1 — красная
"""
from __future__ import annotations

import importlib.util
import json
import os
import re
import subprocess
import sys
import tempfile
import traceback
from functools import partial
from pathlib import Path

import yaml

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE / "lib"))
from stand import git_run  # noqa: E402

SCRIPT = HERE / "release-page.py"
WORKFLOW = "release-page.yaml"
NASTY = "- Кавычки \"две\" и 'одна', $(touch pwned), `touch pwned`, ${HOME} \\ и %s"
GH = r'''#!/usr/bin/env python3
import json, os, subprocess, sys
state, args = os.environ["GH_STATE"], sys.argv[1:]
pages = json.load(open(state))
if args[0] == "api":
    if os.environ.get("GH_REFUSES") == "api":
        sys.exit("HTTP 502")
    print("\n".join(page["tag"] for page in pages))
elif args[:2] == ["repo", "clone"]:
    sys.exit(subprocess.run(["git", "clone", os.environ["STAND_REPO"], args[3], *args[5:]]).returncode)
elif args[:2] == ["release", "create"]:
    tag, opts = args[2], args[3:]
    if tag in [page["tag"] for page in pages] or tag == os.environ.get("GH_REFUSES"):
        sys.exit("HTTP 422: already_exists")
    latest = "--latest=true" in opts or not any(o.startswith("--latest") for o in opts)
    for page in pages if latest else []:
        page["latest"] = False
    pages.append({"tag": tag, "title": opts[opts.index("--title") + 1], "latest": latest,
                  "verify": "--verify-tag" in opts, "body": sys.stdin.read()})
    json.dump(pages, open(state, "w"))
else:
    sys.exit(f"gh: незнакомый вызов {args}")
'''

failures: list[str] = []
passed = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global passed
    if ok:
        passed += 1
        print(f"ok {name}")
    else:
        failures.append(name)
        print(f"ПЛОХО {name}: {detail}")


def entry(version: str, line: str = "- Стало лучше.") -> str:
    return f"## 2026-12-27 — Выпуск {version} — название\n\n### Исправлено\n\n{line}"


class Stand:
    def __init__(self, root: Path):
        self.root, self.repo, self.state = root, root / "public", root / "pages.json"
        self.repo.mkdir()
        (root / "bin").mkdir()
        (root / "bin" / "gh").write_text(GH)
        (root / "bin" / "gh").chmod(0o755)
        self.state.write_text("[]")
        self.env = dict(os.environ, PATH=f"{root / 'bin'}:{os.environ['PATH']}", GH_STATE=str(self.state),
                        STAND_REPO=str(self.repo), GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_NOSYSTEM="1")
        self.git = partial(git_run, self.repo, env=self.env, inherit_env=False,
                           config=("user.name=stand", "user.email=stand@example.invalid"))
        self.git("init", "-q", "-b", "main")
        self.notes: list[str] = []

    def release(self, version: str, note: str | None) -> None:
        if note:
            self.notes.insert(0, note)
        (self.repo / "ЧТО-НОВОГО.md").write_text("# Что нового\n\n" + "\n\n".join(self.notes) + "\n")
        (self.repo / "VERSION").write_text(version + "\n")
        self.git("add", "-A")
        self.git("commit", "-q", "-m", version)
        self.git("tag", "-a", f"v{version}", "-m", version)

    def run(self, **extra: str) -> subprocess.CompletedProcess:
        return subprocess.run([sys.executable, "-I", str(SCRIPT), str(self.repo), "3"], env={**self.env, **extra},
                              cwd=self.root, capture_output=True, text=True, timeout=120)

    def pages(self) -> dict[str, dict]:
        return {page["tag"]: page for page in json.loads(self.state.read_text())}

    def ready(self, *tags: str) -> None:
        self.state.write_text(json.dumps([{"tag": tag, "title": "готовая", "latest": tag == tags[-1],
                                           "verify": True, "body": "не трогать"} for tag in tags]))


def latest(pages: dict) -> list[str]:
    return [tag for tag, page in pages.items() if page["latest"]]


def case_new_tag(st: Stand) -> None:
    st.release("0.9.0", entry("0.9.0"))
    st.ready("v0.9.0")
    before = st.pages()["v0.9.0"]
    st.release("0.10.0", entry("0.10.0", "- Новое."))
    done, pages = st.run(), st.pages()
    page = pages.get("v0.10.0", {})
    check("новый тег: страница с номером и записью своего выпуска",
          done.returncode == 0 and (page.get("title"), page.get("body"), page.get("verify"))
          == ("Выпуск 0.10.0", entry("0.10.0", "- Новое."), True), f"код {done.returncode} {done.stderr[-200:]}, {page!r}")
    check("новый тег: последним помечен он", latest(pages) == ["v0.10.0"], f"{latest(pages)}")
    check("новый тег: готовая страница та же", {**before, "latest": False} == pages["v0.9.0"], f"{pages['v0.9.0']!r}")


def case_backfill(st: Stand) -> None:
    # 0.10.0 новее 0.9.0 по номеру, хотя по алфавиту раньше; тег не выпуска страницы не получает.
    for version in ("0.2.0", "0.9.0", "0.10.0"):
        st.release(version, entry(version))
    st.git("tag", "v-backup")
    done, pages = st.run(), st.pages()
    check("прошлые: страницы у всех тегов выпусков и только у них",
          done.returncode == 0 and set(pages) == {"v0.2.0", "v0.9.0", "v0.10.0"},
          f"код {done.returncode} {done.stderr[-200:]}, {sorted(pages)}")
    check("прошлые: у каждого своя запись",
          bool(pages) and all(page["body"] == entry(tag[1:]) for tag, page in pages.items()), f"{pages!r}")
    check("прошлые: последний — новейший по номеру", latest(pages) == ["v0.10.0"], f"{latest(pages)}")


def case_old_gap(st: Stand) -> None:
    for version in ("0.1.0", "0.2.0"):
        st.release(version, entry(version))
    st.ready("v0.2.0")
    st.run()
    pages = st.pages()
    check("пропуск в прошлом: заведён, последний остался прежним",
          set(pages) == {"v0.1.0", "v0.2.0"} and latest(pages) == ["v0.2.0"], f"{pages!r}")


def case_repeat(st: Stand) -> None:
    for version in ("0.1.0", "0.2.0"):
        st.release(version, entry(version))
    st.run()
    before = st.state.read_text()
    done = st.run()
    check("повтор: код 0, ничего не изменилось",
          done.returncode == 0 and len(json.loads(before)) == 2 and st.state.read_text() == before,
          f"код {done.returncode} {done.stderr[-200:]}")


def case_no_entry(st: Stand) -> None:
    st.git("commit", "-q", "--allow-empty", "-m", "без файла")
    st.git("tag", "v0.1.0")
    st.release("0.2.0", None)
    done, pages = st.run(), st.pages()
    check("нет записи или файла: страница со строкой о CHANGELOG, код 0",
          done.returncode == 0 and len(pages) == 2 and all("CHANGELOG.md" in p["body"] for p in pages.values())
          and pages["v0.2.0"]["title"] == "Выпуск 0.2.0", f"код {done.returncode} {done.stderr[-200:]}, {pages!r}")


def case_nasty_notes(st: Stand) -> None:
    st.release("0.1.0", entry("0.1.0", NASTY))
    st.run()
    body = st.pages().get("v0.1.0", {}).get("body")
    check("кавычки, $() и обратные кавычки: текст дошёл буквально, ничего не исполнено",
          body == entry("0.1.0", NASTY) and not list(st.root.rglob("pwned")), f"{body!r}, {list(st.root.rglob('pwned'))}")


def case_gh_refuses(st: Stand) -> None:
    for version in ("0.1.0", "0.2.0"):
        st.release(version, entry(version))
    done = st.run(GH_REFUSES="api")
    check("gh отказал в перечне: код 1, ничего не создано",
          done.returncode == 1 and "ОТКАЗ" in done.stderr and not st.pages(), f"код {done.returncode} {done.stderr[-200:]}")
    done = st.run(GH_REFUSES="v0.2.0")
    check("gh отказал одному: код 1, тег назван, страница более старого создана",
          done.returncode == 1 and "ОТКАЗ: страница v0.2.0" in done.stderr and set(st.pages()) == {"v0.1.0"},
          f"код {done.returncode} {done.stderr[-200:]}, {sorted(st.pages())}")


def case_newest_only(st: Stand) -> None:
    for minor in range(1, 6):
        st.release(f"0.{minor}.0", entry(f"0.{minor}.0"))
    st.ready("v0.4.0")
    st.run()
    check("предел: недостающие — только у последних трёх", set(st.pages()) == {"v0.3.0", "v0.4.0", "v0.5.0"},
          f"{sorted(st.pages())}")


def case_broken_clone(st: Stand) -> None:
    (st.repo / ".git" / "HEAD").unlink()
    done = st.run()
    check("клон не читается: код 1, а не «тегов 0»", done.returncode == 1 and "ОТКАЗ" in done.stderr,
          f"код {done.returncode} {done.stdout[-200:]}")


def workflow_file() -> Path | None:
    """В проекте и пакете — данные сборки; в публичной сборке и у копии — .github пакета."""
    spec = importlib.util.spec_from_file_location("compare_with_package", HERE / "compare-with-package.py")
    compare = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(compare)
    package, _ = compare.найти_пакет()
    places = [HERE.parent / "harness/config" / WORKFLOW, HERE.parent / "config" / WORKFLOW]
    places += [root / ".github/workflows" / WORKFLOW for root in (HERE.parent.parent, package) if root]
    return next((place for place in places if place.is_file()), None)


def case_workflow(st: Stand) -> None:
    found = workflow_file()
    check("сценарий: файл найден", found is not None, "ни в данных сборки, ни в .github пакета")
    if found is None:
        return
    flow = yaml.safe_load(found.read_text(encoding="utf-8"))
    job, = flow["jobs"].values()
    # yaml 1.1 читает ключ on как True.
    check("сценарий: только push тега v*", flow.get("on", flow.get(True)) == {"push": {"tags": ["v*"]}}, f"{flow!r}")
    check("сценарий: права только contents: write",
          flow.get("permissions") == {"contents": "write"} and "permissions" not in job, f"{flow.get('permissions')!r}")
    steps = job["steps"]
    check("сценарий: чужих actions нет, в оболочку ничего не подставлено",
          all("uses" not in step and "${{" not in step["run"] for step in steps), f"{steps!r}")
    # Имя тега — данные: такое git принимает, и вставка в текст команды его исполнила бы.
    hostile = "v1$(touch${IFS}pwned)"
    (st.repo / "harness/scripts/lib").mkdir(parents=True)
    for name in ("release-page.py", "lib/release_notes.py", "lib/release_tags.py", "lib/patterns.py"):
        (st.repo / "harness/scripts" / name).write_bytes((HERE / name).read_bytes())
    for minor in range(1, 13):
        st.release(f"0.{minor}.0", entry(f"0.{minor}.0"))
    st.ready(*(f"v0.{minor}.0" for minor in range(5, 13)))
    st.git("tag", hostile)
    plain = {name: str(value) for name, value in job["env"].items() if "${{" not in str(value)}
    given = {**plain, "GITHUB_REF_NAME": hostile, "GITHUB_REPOSITORY": "owner/repo", "GH_REPO": "owner/repo"}
    context = {"github.ref_name": hostile, "github.repository": "owner/repo"}
    for step in steps:
        text = re.sub(r"\$\{\{\s*([\w.]+)\s*\}\}", lambda m: context.get(m[1], ""), step["run"])
        done = subprocess.run(["bash", "-e", "-c", text], cwd=st.root, env={**st.env, **given},
                              capture_output=True, text=True, timeout=120)
        check("сценарий: шаг исполнен, страницы у последних десяти, имя тега не исполнено",
              done.returncode == 0 and set(st.pages()) == {f"v0.{minor}.0" for minor in range(3, 13)} and not list(st.root.rglob("pwned")),
              f"код {done.returncode} {done.stderr[-300:]}, {sorted(st.pages())}, {list(st.root.rglob('pwned'))}")


CASES = [case_new_tag, case_backfill, case_old_gap, case_repeat, case_no_entry, case_nasty_notes,
         case_gh_refuses, case_newest_only, case_broken_clone, case_workflow]


def main() -> int:
    for case in CASES:
        with tempfile.TemporaryDirectory(prefix="release-page-") as raw:
            try:
                case(Stand(Path(raw)))
            except Exception:
                check(case.__name__, False, traceback.format_exc(limit=3).strip().splitlines()[-1])
    print(f"ИТОГ: случаев {len(CASES)}, проверок {passed + len(failures)}, неудач {len(failures)}")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
