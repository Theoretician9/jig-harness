# Часть scripts/check-typical-copy.py: продукт-игрушка в docker и уборка её остатков.
# Исполняется в пространстве имён check-typical-copy.py (exec), а не импортом: имена частей и точки
# входа общие, и подмена функции замка в пробе видна каждой части.


STAND_LABEL = "harness.stand=typical-toy"
STAND_NAME = re.compile(rf"^{TOY_NAME}-(\d+)-[a-z0-9_]+")


def remove_stand_docker(name: str, env: dict, product: Path) -> None:
    """Снять с docker всё, что принадлежит стенду name: контейнеры, сети, службы compose, образы. Только по имени."""
    for listing, remove in ((["ps", "-aq"], ["rm", "-f"]), (["network", "ls", "-q"], ["network", "rm"])):
        found = run(["docker", *listing, "--filter", f"name={name}"], env)
        ids = found.stdout.split() if found.returncode == 0 else []
        if ids:
            run(["docker", *remove, *ids], env)
    if product.is_dir():
        run(["docker", "compose", "-p", name, "down"], env, cwd=product)
    images = run(["docker", "images", "-q", name], env)
    if images.returncode == 0 and images.stdout.split():
        run(["docker", "rmi", "-f", *dict.fromkeys(images.stdout.split())], env)


def pid_dead(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return True
    except PermissionError:
        return False
    return False


def reap_dead_stands(env: dict) -> None:
    """Остатки чужих стендов, чей процесс умер (оборвали SIGKILL): по метке и по имени typical-toy-<pid>-*."""
    ps = run(["docker", "ps", "-a", "--filter", f"label={STAND_LABEL}",
              "--format", '{{.Label "com.docker.compose.project"}}'], env)
    images = run(["docker", "images", "--filter", f"reference={TOY_NAME}-*", "--format", "{{.Repository}}"], env)
    seen = (ps.stdout.split() if ps.returncode == 0 else []) + (images.stdout.split() if images.returncode == 0 else [])
    names = {m.group(0) for m in map(STAND_NAME.match, seen) if m and pid_dead(int(m.group(1)))}
    for name in sorted(names):
        remove_stand_docker(name, env, Path("/nonexistent"))


def toy_product_lines(new: Path, sample_conf: Path, base_image: str) -> list:
    """Вторая типовая копия: выкат продукта-игрушки на новом выпуске. Строки итога; провал — «новая красная»."""
    work = Path(tempfile.mkdtemp(prefix="proba-typical-copy-toy-"))
    stand = None
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))  # без этого finally (уборка docker) не идёт
    try:
        # Хвост mkdtemp бывает с «_» подряд или в конце — такое имя образа docker отвергает.
        stand = Stand(work, sample_conf, name=f"{TOY_NAME}-{os.getpid()}-{os.urandom(4).hex()}")
        if shutil.which("docker"):
            reap_dead_stands(stand.env)
        stand.enable_duty()
        stand.release(new, "новый выпуск")
        stand.add_toy_product(base_image)
        plan = stand.deploy("--план")
        said = plan.stdout + plan.stderr
        if plan.returncode != 0 or "сборка: docker build" not in said or "тесты (этап T)" not in said:
            return [f"типовая копия: новая красная «{TOY_RED}»: --план код {plan.returncode}: "
                    + said.strip()[-300:]]
        lines = [f"{TOY_LINE}--план код 0, цепочка названа"]
        if not docker_has(base_image):
            return lines + [f"{TOY_LINE}--проверка пропущено: нет docker/образа {base_image}"]
        check = stand.deploy("--проверка")
        said = check.stdout + check.stderr
        if check.returncode != 0 or "success" not in said:
            return lines + [f"типовая копия: новая красная «{TOY_RED}»: --проверка код {check.returncode}: "
                            + said.strip()[-300:]]
        return lines + [f"{TOY_LINE}--проверка: тесты success"] + full_deploys(stand)
    except (RuntimeError, OSError, subprocess.SubprocessError) as trouble:
        return [f"типовая копия: новая красная «{TOY_RED}»: стенд игрушки не собрался — {trouble}"]
    finally:
        if stand is not None and shutil.which("docker"):
            stand.clean_docker()
        shutil.rmtree(work, ignore_errors=True)
