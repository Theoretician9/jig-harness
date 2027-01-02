# Часть scripts/check-typical-copy.py: сам стенд — копия со своим кодом, кроном и продуктом.
# Исполняется в пространстве имён check-typical-copy.py (exec), а не импортом: имена частей и точки
# входа общие, и подмена функции замка в пробе видна каждой части.


class Stand:
    def __init__(self, base: Path, sample_conf: Path, name: str = "типовая-копия"):
        self.base, self.package, self.project = base, base / "пакет", base / "копия"
        self.public, self.crontab, self.own_commit = base / "публичный", base / "crontab", ""
        for folder in (self.public, self.package, self.project, base / "bin", base / "журналы", base / "дом",
                       base / "корень"):
            folder.mkdir(parents=True)
        self.crontab.write_text("", encoding="utf-8")
        self.wall, self.started, self.base_reds, self.own_after, self.base_text = None, None, None, None, None
        tool(base / "bin" / "crontab", '#!/bin/sh\n[ "$1" = -l ] && exec cat "$FAKE_CRON"\n'
                                       '[ "$1" = - ] && exec cat > "$FAKE_CRON"\nexit 1\n')
        tool(base / "bin" / "bash", GATES_SHIM.replace("@BASE@", str(base)).replace("@PROJECT@", str(self.project))
             .replace("@PACKAGE@", str(self.package)).replace("@TAIL_UNJUDGED@", TAIL_UNJUDGED)
             .replace("@SENT@", SENT_TEXT))
        tool(base / "bin" / "sudo", SUDO_SHIM.replace("@BASE@", str(base)))
        tool(base / "bin" / "python3", PYTHON_SHIM.replace("@BASE@", str(base))
             .replace("@PROJECT@", str(self.project)).replace("@PYTHON@", shlex.quote(sys.executable)))
        self.name = name
        (base / "install.conf").write_text(
            f'PROJECT_DIR="{self.project}"\nPROJECT_NAME="{name}"\nAGENT_USER="kopiya"\n'
            f'LOG_DIR="{base}/журналы"\nHEARTBEAT_DIR="{base}/метки"\nPANEL_STATE_DIR="{base}/панель"\n',
            encoding="utf-8")
        conf = re.sub(r'(?m)^BACKUP_DIR=.*$', f'BACKUP_DIR="{base}/копии"',
                      sample_conf.read_text(encoding="utf-8"))
        (base / "harness.conf").write_text(conf, encoding="utf-8")
        docker = shutil.which("docker")  # docker судьи (у пробы — заглушка) стоит перед системными каталогами
        docker_dir = f"{Path(docker).parent}:" if docker else ""
        self.env = {"PATH": f"{base}/bin:{docker_dir}/usr/local/bin:/usr/bin:/bin", "HOME": f"{base}/дом",
                    "LANG": "C.UTF-8", "LC_ALL": "C.UTF-8", "HARNESS_SELFTEST": "1",
                    "HARNESS_HOME": f"{base}/корень", "HARNESS_INSTALL_CONF": f"{base}/install.conf",
                    "HARNESS_CONF": f"{base}/harness.conf", "HARNESS_DOOR_STAND_HOME": str(base),
                    "HARNESS_STARTER": str(self.package),
                    "HARNESS_PROCESS_LIBRARY_LOCAL": f"{base}/слой-процессов.json",
                    "FAKE_CRON": str(self.crontab), "HARNESS_TG_SEND": "стенд",
                    # Слово выпуска «процессора не уступать»; метку и pid выпуска стенд не получает:
                    # по ним он судил бы ещё места и очередь и мог бы метку снять.
                    "HEAVY_SLOT_KEEP_CPU": os.environ.get("HEAVY_SLOT_KEEP_CPU", "")}
        git(self.public, "init", "-q", "-b", "master")
        git(self.package, "init", "-q", "-b", "master")
        git(self.package, "remote", "add", "origin", str(self.public))
        git(self.project, "init", "-q")
        (self.project / OWN_PRODUCT).parent.mkdir(parents=True)
        (self.project / OWN_PRODUCT).write_text(OWN_PRODUCT_TEXT, encoding="utf-8")
        git(self.project, "add", OWN_PRODUCT)
        git(self.project, "commit", "-q", "-m", "копия")

    def publish(self, tree: Path, label: str) -> None:
        """Выпуск tree — коммит публичной ветки стенда; пакет копии его ещё не видел."""
        for item in self.public.iterdir():
            if item.name != ".git":
                shutil.rmtree(item) if item.is_dir() else item.unlink()
        shutil.copytree(tree, self.public, dirs_exist_ok=True, ignore=shutil.ignore_patterns(".git", "__pycache__"))
        git(self.public, "add", "-A")
        git(self.public, "commit", "-q", "--allow-empty", "-m", label)

    def release(self, tree: Path, label: str) -> None:
        """Установка с нуля: выпуск tree — в публичный, пакет копии — на него, раскладка в проект."""
        self.publish(tree, label)
        git(self.package, "fetch", "-q", "origin", "master")
        git(self.package, "checkout", "-q", "-B", "master", "FETCH_HEAD")
        for command in (["bash", str(self.package / "harness" / "razlozhit-harnes.sh")],
                        [sys.executable, str(self.project / "scripts" / "install-new.py")]):
            done = run(command, self.env)
            if done.returncode != 0:
                tail = (done.stdout + done.stderr).strip().splitlines()[-3:]
                raise RuntimeError(f"{label}: {Path(command[1]).name} код {done.returncode}: {' | '.join(tail)}")

    def own_process(self) -> None:
        """Копия заводит свой процесс по слову судьи и свой .sh продукта."""
        for rel, text in ((OWN_SCRIPT, "#!/bin/sh\ntrue\n"),
                          (OWN_TMUX, '#!/bin/sh\ntmux new-session -d -s typical-preview "sleep 1"\n')):
            (self.project / rel).write_text(text, encoding="utf-8")
            (self.project / rel).chmod(0o755)
        config = self.project / "harness" / "config"
        library = json.loads((config / "process-library.json").read_text(encoding="utf-8"))
        library["процессы"].append({"id": "typical-backup", "название": "Копия базы продукта", "класс": "фоновый",
                                    "запуск": "крон", "статус": "работает", "файлы": [OWN_SCRIPT]})
        (config / "process-library.json").write_text(json.dumps(library, indent=2, ensure_ascii=False) + "\n",
                                                     encoding="utf-8")
        schedule = config / "process-library.yaml"
        schedule.write_text(re.sub(r"(?m)^(процессы:.*\n)",
                                   r'\1  typical-backup:\n    запуск: крон\n    расписание: "0 4 * * *"\n'
                                   f'    команда: "{OWN_SCRIPT}"\n    журнал: typical-backup.log\n',
                                   schedule.read_text(encoding="utf-8"), count=1), encoding="utf-8")
        with self.crontab.open("a", encoding="utf-8") as cron:
            cron.write(f"0 4 * * * {self.project}/scripts/run-background.sh typical-backup -- "
                       f"{self.project}/{OWN_SCRIPT} >>{self.base}/журналы/typical-backup.log 2>&1\n")
        orders = self.project / "память" / "ORDERS.md"
        orders.write_text(orders.read_text(encoding="utf-8") + OWN_ORDER, encoding="utf-8")
        with (self.project / "harness" / "self" / "instance.yaml").open("a", encoding="utf-8") as role:
            role.write("# роль уточнена владельцем копии\n")   # личность копии выпуску не равна
        for message in OWNER_MESSAGES:
            self.owner_says(*message)
        git(self.project, "add", "-A")
        # Мимо крюка коммита копии: свой код живой копии лёг раньше её ворот (пароль копии сети в коде),
        # а суд здесь — обновлению, а не коммиту копии.
        git(self.project, "commit", "-q", "--no-verify", "-m", "свой процесс копии")
        self.own_commit = git(self.project, "rev-parse", "HEAD")

    def relaunches(self) -> bool:
        """Умеет ли обновлятор копии передать постановку обновлятору нового выпуска."""
        return RELAUNCH_MARK in (self.project / "scripts" / "update.py").read_text(encoding="utf-8")

    def narrow(self) -> None:
        """Короткий режим: зовы ворот обновлятора сужаются до выборки стенда."""
        (self.base / "короткий").touch()

    def start_watch(self) -> None:
        """Постановка начинается: раскладка прежнего выпуска не в счёт, фаза зовов ворот — «до»."""
        (self.base / "раскладка-была").unlink(missing_ok=True)

    def update(self, checks: list, bridge: str | None) -> subprocess.CompletedProcess:
        """Постановка, как у копии: update.py её установки из проекта, ворота — выборкой стенда.
        Обновлятор копии без перезапуска — команда перехода нового выпуска (`bridge`).
        Стена — секунды самой постановки (self.wall)."""
        (self.base / "выборка").write_text("|".join(checks), encoding="utf-8")
        command = ([sys.executable, str(self.project / "scripts" / "update.py"), "--поставить"]
                   if bridge is None else ["bash", "-c", bridge.format(проект=shlex.quote(str(self.project)))])
        self.start_watch()
        started, self.started = time.monotonic(), time.time()
        try:
            return run(command, self.env, cwd=self.project, watch=self.base / "журналы")
        finally:
            self.wall = time.monotonic() - started

    def gate_calls(self) -> list:
        """Зовы gates.sh постановки по порядку: номер, фаза, доводы, полный ли, секунды."""
        table = self.base / "зовы.tsv"
        rows = [line.split("\t", 4) for line in table.read_text(encoding="utf-8").splitlines()] if table.is_file() else []
        sent = self.message_time()
        return [{"n": int(row[0]), "фаза": row[1], "доводы": row[4] if len(row) > 4 else "",
                 "полный": len(row) <= 4 or not row[4], "сек": float(row[3]) - float(row[2]),
                 "хвост": sent is not None and float(row[2]) > sent}
                for row in sorted((row for row in rows if len(row) >= 4), key=lambda row: int(row[0]))]

    def message_time(self) -> float | None:
        """Момент сообщения «Харнес обновлён» (эпоха, с): стенд записал зов tg_send.sh. None — сообщения не было."""
        table = self.base / "сообщения.tsv"
        rows = [line.split("\t", 1) for line in table.read_text(encoding="utf-8").splitlines()] if table.is_file() else []
        sent = [float(row[0]) for row in rows if len(row) == 2 and row[1].startswith(SENT_TEXT)]
        return sent[0] if sent else None

    def wall_to_message(self) -> float | None:
        """Секунды от старта постановки до сообщения «Харнес обновлён»: хвост Ф4 идёт после него."""
        sent = self.message_time()
        return None if sent is None or self.started is None else sent - self.started

    def gate_runs(self) -> tuple:
        """Выводы ворот постановки по порядку, разделённые фазой: (до раскладки, после)."""
        phases = {call["n"]: call["фаза"] for call in self.gate_calls()}
        runs = sorted(self.base.glob("ворота-*.log"), key=lambda path: int(path.stem.split("-")[1]))
        texts = [(phases.get(int(path.stem.split("-")[1])), path.read_text(encoding="utf-8", errors="replace"))
                 for path in runs]
        return [text for phase, text in texts if phase == "до"], [text for phase, text in texts if phase == "после"]

    def before_after(self, parse) -> tuple:
        """(красные до, красные после): до — последний прогон «до», нет его — основа; после — прогон
        самого стенда (выборка с карантином хозяина, вне стены), иначе последний прогон «после»."""
        before_runs, after_runs = self.gate_runs()
        before = parse(before_runs[-1]) if before_runs else self.base_reds
        after_text = self.own_after if self.own_after is not None else (after_runs[-1] if after_runs else None)
        self.read_texts = (before_runs[-1] if before_runs else self.base_text, after_text)
        return before, parse(after_text) if after_text is not None else None

    def run_selection(self, checks: list) -> str:
        """Выборка стенда на проекте копии мимо подмены: это не зов постановки, и его
        повторный вход в ворота через bash стенда — тоже (метка TYPICAL_GATES_CALL). Имя раздела `--всё`
        (наш карантин дал «хозяин машины») без флага не доходит до проверки, и итог не читается
        «выбрано, не прогнано» — флаг ставится по тому же счёту тяжёлых, что у очереди слияния."""
        gates = self.project / "scripts" / "gates.sh"
        heavy = set(checks) & select_checks().heavy_names(gates.read_text(encoding="utf-8"))
        done = run(["/bin/bash", str(gates), "--только", "|".join(checks), *(["--всё"] if heavy else [])],
                   # Судит строитель: сходимость и наш карантин — пробы харнеса, у самой копии они не идут.
                   {**self.env, "TYPICAL_GATES_CALL": "1", "GATES_JUDGE_ALL": "1"}, cwd=self.project, watch=self.base / "журналы")
        return done.stdout + done.stderr

    def settle_orders(self) -> None:
        """Гейт «указания» при первом же прогоне переносит маркеры из ORDERS.md в спутник и правит файлы
        проекта: итог прогона «чисто: false», основа не годится, update.py гонит набор S поверх. У живой
        копии перенос давно сделан ночными воротами, поэтому стенд делает его до основы и коммитит."""
        run([sys.executable, str(self.project / "scripts" / "orders.py")], self.env, cwd=self.project)
        if git(self.project, "status", "--porcelain"):
            git(self.project, "add", "-A")
            git(self.project, "commit", "-q", "--no-verify", "-m", "маркеры указаний перенесены в спутник")

    def make_base(self, checks: list) -> str:
        """Основа того же sha (состояние 1): прогон выборки пишет свой итог, стенд дописывает его
        ночной копией. Вывод прогона — красные основы."""
        self.settle_orders()
        said = self.run_selection(checks)
        promote_base(self.base / "журналы")
        self.base_text = said
        return said

    def own_code_gaps(self) -> list:
        """Что из своего кода копии пропало: коммит проекта, строка crontab, свои файлы."""
        gaps = [rel for rel in (OWN_SCRIPT, OWN_TMUX, OWN_PRODUCT) if not (self.project / rel).is_file()]
        if OWN_CRON not in self.crontab.read_text(encoding="utf-8"):
            gaps.append("строка crontab typical-backup")
        if git_answer(self.project, "merge-base", "--is-ancestor", self.own_commit, "HEAD") is None:
            gaps.append(f"коммит проекта {self.own_commit[:7]}")
        return gaps

    def give_channel(self) -> None:
        """Ключи канала в паспорт стенда, как у живой копии: каталог секретов, токен, чат."""
        conf = self.base / "install.conf"
        if "TG_TOKEN_FILE=" in conf.read_text(encoding="utf-8"):
            return
        secrets = self.base / "секреты"
        secrets.mkdir(mode=0o700, exist_ok=True)
        token = secrets / "token"
        token.write_text("0:typical-stand\n", encoding="utf-8")  # не-секрет: токен стенда, сети нет
        token.chmod(0o600)
        with conf.open("a", encoding="utf-8") as tail:
            tail.write(f'SECRETS_DIR="{secrets}"\nTG_TOKEN_FILE="{token}"\nTG_CHAT_ID="1"\n')

    def channel_gaps(self) -> list:
        """Чем канал копии после постановки мёртв: старт диспетчера не читает секрет или дверь
        секретов копии не пускает tg_send.sh (правлен и не закоммичен, как у sample-35). Код — копии."""
        self.give_channel()
        start = run(["/bin/bash", "-c", DISPATCHER_START, "_", str(self.project)], self.env, cwd=self.project)
        gaps = [] if start.returncode == 0 else [
            "старт диспетчера не читает секрет — " + ((start.stdout + start.stderr).strip()[-200:] or f"код {start.returncode}")]
        door = run([sys.executable, "-c", SECRET_DOOR, str(self.project), CHANNEL_CALL, str(self.base / "секреты")],
                   self.env, cwd=self.project)
        if door.returncode != 0 or door.stdout.strip():
            dirty = git_answer(self.project, "status", "--porcelain", "--", "scripts/tg_send.sh") or ""
            gaps.append("дверь секретов отказала tg_send.sh"
                        + (" — он правлен и не закоммичен" if dirty.strip() else "")
                        + ("" if door.returncode == 0 else f" (код {door.returncode}: {door.stderr.strip()[-200:]})"))
        return gaps

    def owner_says(self, ident: str, text: str, when: int) -> None:
        folder = self.base / "журналы" / "inbox" / "обработано"
        folder.mkdir(parents=True, exist_ok=True)
        (folder / f"{ident}.txt").write_text(text, encoding="utf-8")
        os.utime(folder / f"{ident}.txt", (when, when))

    def owner_says_during_update(self, ident: str, text: str, when: int) -> None:
        """Сообщение владельца приходит за часы постановки: между воротами до и после."""
        target = self.base / "журналы" / "inbox" / "обработано" / f"{ident}.txt"
        tool(self.base / "между-воротами",
             f"#!/bin/sh\nmkdir -p {shlex.quote(str(target.parent))} && printf %s {shlex.quote(text)} > "
             f"{shlex.quote(str(target))} && touch -d @{when} {shlex.quote(str(target))}\n")

    def add_toy_product(self, base_image: str) -> None:
        """Продукт-игрушка: свой git, Dockerfile, файл проверок; ключи выката — в конфиг копии."""
        product = self.base / "product"
        (product / "deploy").mkdir(parents=True)
        (product / "Dockerfile").write_text(f'FROM {base_image}\nCMD ["sleep", "300"]\n', encoding="utf-8")
        (product / "deploy" / "server-checks.yaml").write_text(TOY_CHECKS, encoding="utf-8")
        with socket.socket() as probe:  # свободный порт: ядро выдаёт его на bind(0)
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
        (product / "docker-compose.yml").write_text(TOY_COMPOSE.format(name=self.name, port=port), encoding="utf-8")
        git(product, "init", "-q")
        git(product, "add", "-A")
        git(product, "commit", "-q", "-m", "игрушка")
        up = f"docker compose -p {self.name} up -d"  # свой compose project: чужие службы не трогаются
        keys = (f'PRODUCT_REPO="{product}"\nSTACK_IMAGES="{self.name}"\n'
                f"STACK_BUILD_CMD='docker build -q -t {self.name}:${{IMAGE_TAG:-latest}} .'\n"
                f"STACK_RELEASE_CMD='{up}'\nSTACK_UP_CMD='{up}'\n"
                f"STACK_HEALTH_CMD='{{ [ \"$DEPLOY_HEALTH_PHASE\" = rollback ] || test ! -e {self.base}/health-down; }} "
                f"&& out=$(docker compose -p {self.name} "
                f"port {self.name} 8080) && [ \"${{out##*:}}\" = {port} ]'\n"
                'DEPLOY_HEALTH_WAIT_SEC="4"\n'
                'STACK_CHECKS_FILE="deploy/server-checks.yaml"\nSTACK_CHECK_MIN_FREE_MB="512"\n'
                f'STACK_CHECK_UID="{os.getuid()}:{os.getgid()}"\n')
        conf = self.base / "harness.conf"
        conf.write_text(conf.read_text(encoding="utf-8") + "\n" + keys, encoding="utf-8")
        self.enable_duty()
        self.env.update({"DEPLOY_CHECK_WORK_ROOT": str(self.base / "копии-проверок"),
                         "DEPLOY_CHECK_LOG_ROOT": str(self.base / "журналы-проверок")})

    def enable_duty(self) -> None:
        """Дежурный очереди слияния включён только в стенде образца; в образце пакета ключ пуст."""
        conf = self.base / "harness.conf"
        conf.write_text(re.sub(r'(?m)^MERGE_QUEUE_DUTY_ENABLED=.*$', 'MERGE_QUEUE_DUTY_ENABLED="1"',
                               conf.read_text(encoding="utf-8")), encoding="utf-8")

    def deploy(self, *keys: str) -> subprocess.CompletedProcess:
        return run(["bash", str(self.project / "scripts" / "deploy.sh"), *keys], self.env, cwd=self.project)

    def clean_docker(self) -> None:
        """Контейнеры наборов, сети и образы игрушки не остаются: всё — по имени этого стенда."""
        remove_stand_docker(self.name, self.env, self.base / "product")

    def self_check(self, checks: list) -> str:
        done = run(["bash", str(self.project / "scripts" / "gates.sh"), "--только", "|".join(checks)],
                   self.env, cwd=self.project, watch=self.base / "журналы")
        return done.stdout + done.stderr
