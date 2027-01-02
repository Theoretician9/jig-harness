# Часть scripts/remote-run.py: вид «типовая»: деревья сборки и вердикт замка.
# Исполняется в пространстве имён remote-run.py (exec), а не импортом: имена частей и точки
# входа общие, и подмена функции клиента в пробе видна каждой части.


# ---- вид «типовая»: замок 6г на runner — задание вида «пробы», ступень — тело коробки ----

TYPICAL_STAGE = "пробы"
TYPICAL_BODY = ["python3", "scripts/typical-sandbox.py"]
TYPICAL_CEILING_SEC = 5400
TYPICAL_JUDGE_CODES = (0, 1, 2)
TREES_REPO = "деревья.git"
JUDGED_TREE = re.compile(r"^типовая копия: судится дерево ([0-9a-f]+)$", re.MULTILINE)  # пишет typical-sandbox.py
FRONTMATTER = re.compile(r"\A---\n(.*?)\n---\n", re.DOTALL)
HARNESS_VERSION = re.compile(r"^версия_харнеса:[ \t]*(.+)$", re.MULTILINE)


def commit_folder(folder: Path, repo: Path, index: Path) -> str:
    """Коммит файлов каталога (прошлый выпуск, выжимка копий): каталог не репозиторий. Свой индекс на
    каталог — иначе файлы первого попали бы во второй."""
    env = clean_git_env(GIT_DIR=str(repo), GIT_WORK_TREE=str(folder), GIT_INDEX_FILE=str(index), **SNAPSHOT_IDENTITY)
    git_out(folder, "add", "-A", ".", env=env)
    return git_out(folder, "commit-tree", git_out(folder, "write-tree", env=env), "-m", folder.name, env=env)


def copies_digest(pages: Path, dest: Path) -> None:
    """Из страниц копий уезжает только «версия_харнеса»: адреса и заметки копий на runner не нужны (И-3)."""
    dest.mkdir()
    for page in sorted(pages.rglob("*.md")):
        head = FRONTMATTER.match(page.read_text(encoding="utf-8"))
        version = HARNESS_VERSION.search(head.group(1)) if head else None
        if version:
            target = dest / page.relative_to(pages)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(f"---\nверсия_харнеса: {version.group(1).strip()}\n---\n", encoding="utf-8")


def build_env(repo: Path, index: Path) -> dict:
    """Git сборки со своим индексом, а новые объекты — в repo: сборку опубликуют, следов в ней не остаётся."""
    return clean_git_env(GIT_OBJECT_DIRECTORY=str(repo / "objects"), GIT_INDEX_FILE=str(index), **SNAPSHOT_IDENTITY)


def build_tree(build: Path, repo: Path, index: Path) -> str:
    """Дерево git из файлов сборки: их судит судья здесь, а HEAD до публикации — ещё прошлый выпуск.

    Состав — как у коммита публикации (`git add -A` поверх её индекса): игнорируемое не едет."""
    shutil.copy2(build / git_out(build, "rev-parse", "--git-path", "index"), index)
    env = build_env(repo, index)
    git_out(build, "add", "-A", env=env)
    return git_out(build, "write-tree", env=env)


def build_commit(build: Path, repo: Path, index: Path) -> str:
    """HEAD сборки, если её файлы ему равны; иначе — снимок файлов с родителем HEAD."""
    tree = build_tree(build, repo, index)
    if tree == git_out(build, "rev-parse", "HEAD^{tree}"):
        return git_out(build, "rev-parse", "HEAD")
    return git_out(build, "commit-tree", tree, "-p", "HEAD", "-m", "снимок сборки для runner",
                   env=build_env(repo, index))


def build_refs(build: Path, head: str) -> dict[str, str]:
    """head, метки и ветки удалённых сборки → имя ссылки прогона; локальные ветки судье не нужны."""
    refs = {"сборка/head": head}
    for line in git_out(build, "for-each-ref", "--format=%(refname) %(objectname)").splitlines():
        name, sha = line.split()
        for prefix, tail in (("refs/tags/", "сборка/tags/"), ("refs/remotes/", "сборка/remotes/")):
            if name.startswith(prefix):
                refs[tail + name[len(prefix):]] = sha
    return refs


def carrier_commit(repo: Path, versions: dict[str, str]) -> str:
    """Коммит-носитель: родители — все версии прогона, ссылки.json называет их. Приёмник runner берёт пять
    имён ссылок, и своя ссылка на каждую версию отвергалась бы; его правка — root на runner."""
    names = subprocess.run(["git", "--git-dir", str(repo), "hash-object", "-w", "--stdin"], check=True, text=True,
                           input=json.dumps(versions, ensure_ascii=False), capture_output=True, env=clean_git_env())
    tree = subprocess.run(["git", "--git-dir", str(repo), "mktree"], check=True, text=True, capture_output=True,
                          input=f"100644 blob {names.stdout.strip()}\tссылки.json\n", env=clean_git_env())
    parents = [part for sha in dict.fromkeys(versions.values()) for part in ("-p", sha)]
    return git_out(repo, "commit-tree", tree.stdout.strip(), *parents, "-m", "версии прогона",
                   env=clean_git_env(**SNAPSHOT_IDENTITY))


def send_trees(d: Door, args: dict, scratch: Path, run_id: str) -> None:
    refuse_redirects(args["новое"])
    repo = scratch / TREES_REPO
    git_out(scratch, "init", "-q", "--bare", str(repo))
    objects = git_out(args["новое"], "rev-parse", "--path-format=absolute", "--git-path", "objects")
    (repo / "objects" / "info" / "alternates").write_text(f"{objects}\n", encoding="utf-8")
    versions = {"старое": commit_folder(args["старое"], repo, scratch / "индекс-старое")}
    pages = args["копии"] or Path(os.path.expanduser(d.values.get("EVOLUTION_DIR") or "/нет-сети")) / "серверы"
    if pages.is_dir():
        copies_digest(pages, scratch / "копии")
        versions["копии"] = commit_folder(scratch / "копии", repo, scratch / "индекс-копии")
    head = build_commit(args["новое"], repo, scratch / "индекс-сборка")
    versions |= {name: git_out(repo, "rev-parse", f"{sha}^{{commit}}")
                 for name, sha in build_refs(args["новое"], head).items()}
    # «база» виду «пробы» не нужна: на её имя, уже занятое HEAD, носитель ложится заменой («+»).
    push_refs(d, repo, "project", {f"refs/runs/{run_id}/база": f"+{carrier_commit(repo, versions)}"})


def typical_verdict(summary: dict, out_dir: Path, build: Path, scratch: Path) -> int:
    """Код ступени — код судьи, вывод судьи — в stdout. Код вне 0/1/2 или суд не над файлами сборки —
    итог неполный: судить здесь."""
    step = next((s for s in summary.get("ступени", []) if s.get("имя") == TYPICAL_STAGE), {})
    if step.get("код") not in TYPICAL_JUDGE_CODES:
        raise Unavailable(f"итог runner неполный: код ступени {TYPICAL_STAGE} {step.get('код')!r}")
    log = out_dir / f"вывод-{TYPICAL_STAGE}.log"
    said = log.read_text(encoding="utf-8") if log.is_file() else ""
    judged = JUDGED_TREE.search(said)
    expected = build_tree(build, scratch / TREES_REPO, scratch / "индекс-сверка")
    if not judged or judged.group(1) != expected:
        raise Unavailable(f"итог runner неполный: судилось дерево {judged.group(1)[:12] if judged else 'без имени'}, "
                          f"а в сборке {expected[:12]}")
    sys.stdout.write(said)
    return step["код"]


def cmd_typical(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="remote-run.py типовая")
    parser.add_argument("--старое", required=True, type=Path)
    parser.add_argument("--новое", required=True, type=Path)
    parser.add_argument("--копии", type=Path)
    parser.add_argument("--потолок-с", type=int, default=TYPICAL_CEILING_SEC)
    args = vars(parser.parse_args(argv))

    def action(d: Door) -> int:
        with tempfile.TemporaryDirectory(prefix="mq-runner-typical-") as tmp:
            scratch = Path(tmp)
            head = git_out(d.project, "rev-parse", "HEAD")
            stage = {"имя": TYPICAL_STAGE, "команда": TYPICAL_BODY, "потолок_с": args["потолок_с"]}
            req = Request("пробы", None, head, "", head, [stage], scratch / "итог")
            return run(d, req, lambda run_id: send_trees(d, args, scratch, run_id),
                       lambda summary, out_dir: typical_verdict(summary, out_dir, args["новое"], scratch))

    return with_door(action)
