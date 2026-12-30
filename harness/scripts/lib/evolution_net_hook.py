# Часть scripts/evolution-net.py: крючок письма — файл копии, который зовут после доставки и после отправки.
# Исполняется в пространстве имён evolution-net.py (exec), а не импортом: имена частей и точки
# входа общие, и подмена функции или константы в пробе видна каждой части.

# ── крючок письма (EVOLUTION_LETTER_HOOK) ───────────────────────────────────
#
# Доводы крючка: доставка — `--letter <файл входящего> --from <подписант> --ref <путь>@<sha>`,
# отправка — `--delivered <номер> --ref <путь>@<sha>` на каждую строку «Заказ: <номер>» письма.
# Тело пишет чужая машина, поэтому дальше файла входящего оно не идёт. Письмо важнее крючка:
# любая его беда — строка журнала, а не код тика или двери.

HOOK_LIMIT_S = 60     # один вызов
HOOK_TICK_S = 120     # после них новый вызов не начинается: тик держит замок, и новые письма ждут его конца
HOOK_ENV = ("PATH", "HOME", "LANG", "LC_ALL")
ORDER_LINE = re.compile(r"^Заказ: (ord-\d{8}-\d{4})[ \t\r]*$", re.ASCII | re.MULTILINE)


def hook_refusal(path: str) -> str:
    """Почему файл звать нельзя; пусто — можно. Каталоги пути судятся вместе с файлом: кто пишет
    в каталог, тот подменит и файл. Липкий каталог (/tmp) чужое подменить не даёт."""
    file = Path(path)
    if not file.is_absolute() or os.path.realpath(path) != path:
        return "нужен полный путь без ссылок и «..»"
    if not file.is_file() or not os.access(file, os.X_OK):
        return "файла нет, или он не обычный исполняемый"
    for place in (file, *file.parents):
        info = place.lstat()
        if info.st_uid not in (0, os.geteuid()):
            return f"владелец {place} — не root и не пользователь харнеса"
        sticky = stat.S_ISDIR(info.st_mode) and info.st_mode & stat.S_ISVTX
        if info.st_mode & (stat.S_IWGRP | stat.S_IWOTH) and not sticky:
            return f"писать может не только владелец: {place}"
    return ""


def run_hook(hook: str, args: list) -> int:
    """Код крючка. Своя группа процессов: по пределу или по исключению уходят и его потомки."""
    env = {name: os.environ[name] for name in HOOK_ENV if name in os.environ}
    with subprocess.Popen([hook, *args], env=env, cwd="/", stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                          stderr=subprocess.DEVNULL, start_new_session=True) as proc:
        try:
            return proc.wait(timeout=HOOK_LIMIT_S)
        except BaseException:
            os.killpg(proc.pid, signal.SIGKILL)
            raise


def call_letter_hook(cfg: Settings, args: list) -> None:
    try:
        why = hook_refusal(cfg.letter_hook)
        if why:
            why = f"не позван: {why}"
        else:
            code = run_hook(cfg.letter_hook, args)
            why = f"код {code}" if code else ""
    except subprocess.TimeoutExpired:
        why = f"снят: не кончил за {HOOK_LIMIT_S} с"
    except (OSError, ValueError) as error:
        why = f"не запустился: {type(error).__name__}: {error}"
    if why:
        log_line(cfg, f"крючок письма {args[-1]}: {why}")


def call_hooks(cfg: Settings, queue: list, save=lambda: None) -> None:
    """Вызовы очереди по порядку, пока не вышло время; несделанное остаётся в ней. Вызов
    вычеркнут и сохранён до запуска: оборванный тик не позовёт крючок второй раз."""
    deadline = time.monotonic() + HOOK_TICK_S
    while cfg.letter_hook and queue and time.monotonic() < deadline:
        args = queue.pop(0)
        save()
        call_letter_hook(cfg, args)


def hook_sent(cfg: Settings, sha: str) -> None:
    """Ушедшие письма коммита: крючок узнаёт номер каждого сданного заказа."""
    if not cfg.letter_hook:
        return
    queue = []
    for change in raw_changes(cfg.clone, f"{sha}^", sha):
        parts = change.path.split("/")
        if change.status == "A" and len(parts) == 3 and parts[0] == "почта" and MAIL_FORM.fullmatch(parts[2]):
            text = blob_bytes(cfg.clone, change.new_blob).decode(errors="replace")
            queue += [["--delivered", order, "--ref", f"{change.path}@{sha}"]
                      for order in dict.fromkeys(ORDER_LINE.findall(text))]
    call_hooks(cfg, queue)
    if queue:
        log_line(cfg, f"крючок письма: время вышло, не позван о заказах: {', '.join(args[1] for args in queue)}")
