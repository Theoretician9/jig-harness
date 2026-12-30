"""Часть scripts/hooks/guard_bash.py: тома docker — данные продукта вне файловых путей (И-1).

Отдельно не импортируется: точка входа исполняет её в своём пространстве имён по кортежу PARTS.
"""
import errno

_COMPOSE_FILES = ("compose.yaml", "compose.yml", "docker-compose.yaml", "docker-compose.yml",
                  "compose.override.yaml", "compose.override.yml", "docker-compose.override.yaml", "docker-compose.override.yml")
_DELETE_REASON = re.compile(r"""HARNESS_DATA_DELETE_WHY=(?:'([^']*)'|"([^"$`\\]*)")[ \t]+""")


def _volumes_flag(доводы: list[str]) -> bool:
    """-v, --volumes и слитные короткие (-fsv); «--volumes=false» — ключ выключен."""
    for довод in доводы:
        имя, _, значение = довод.partition("=")
        if (имя == "--volumes" or re.fullmatch(r"-\w*v\w*", имя)) and значение.lower() not in ("false", "f", "0"):
            return True
    return False


def _after_options(words: list[str]):
    """Остатки слов после ведущих ключей во всех прочтениях: у ключа без «=» следующее слово может быть его доводом."""
    starts = {0}
    for i, word in enumerate(words):
        if i in starts and word.startswith("-"):
            starts |= {i + 1} if "=" in word else {i + 1, i + 2}
        elif i in starts:
            yield words[i:]


def _wipes_volumes(argv: list[str]) -> str | None:
    """Действие звена, которое стирает тома docker, при любых общих ключах между словами; None — такого нет."""
    program = os.path.basename(argv[0]) if argv else ""
    if program not in ("docker", "docker-compose") or argv[-1] == "--help" and "--" not in argv:
        return None
    for noun, *rest in ([["compose", *argv[1:]]] if program == "docker-compose" else _after_options(argv[1:])):
        for verb, *args in _after_options(rest):
            if noun == "compose" and verb in ("down", "rm") and _volumes_flag(args):
                return f"docker compose {verb} -v"
            if noun == "volume" and verb in ("rm", "remove", "prune"):
                return f"docker volume {verb}"
            if noun == "container" and verb in ("rm", "remove") and _volumes_flag(args):
                return "docker container rm -v"
            if noun == "system" and verb == "prune" and _volumes_flag(args):
                return "docker system prune --volumes"
        if noun == "rm" and _volumes_flag(rest):
            return "docker rm -v"
    return None


def _docker_elsewhere() -> str | None:
    """Чем окружение уводит docker с этой машины или с названного проекта; None — ничем."""
    for name in sorted(os.environ):
        if name.startswith(("DOCKER_", "COMPOSE_")) and os.environ[name]:
            return f"в окружении стоит {name}"
    config = os.path.expanduser("~/.docker/config.json")
    try:
        context = json.loads(_regular_text(config)).get("currentContext") or "default"
    except FileNotFoundError:
        return None
    except (OSError, ValueError, AttributeError):
        return f"{config} не прочитан: машина назначения не доказана"
    return None if context == "default" else f"docker настроен на контекст «{context}», а не на эту машину"


def _regular_text(path: str, errors: str = "strict", limit: int = -1) -> str:
    """Текст файла compose, .env или настроек docker. Канал, устройство и гнездо — OSError без открытия:
    открытие канала ждёт писателя дольше любого срока сторожа."""
    if os.path.exists(path) and not os.path.isfile(path):
        raise OSError(errno.EINVAL, "не обычный файл", path)
    with open(path, encoding="utf-8", errors=errors) as fh:
        return fh.read(limit)


def _compose_strays(project: str, place: str) -> str | None:
    """Чем файлы рядом уводят `compose -p <project> down -v` к томам не этого проекта; None — ничем.

    compose сам ищет свой файл здесь и выше, а том с прямым `name:` стирает по этому имени."""
    try:
        import yaml_fast
        while True:
            env_file = os.path.join(place, ".env")
            if os.path.lexists(env_file):
                if re.search(r"\b(?:COMPOSE|DOCKER)_\w+\s*[=:]", _regular_text(env_file)):
                    return f"{env_file} задаёт COMPOSE_… или DOCKER_…"
            files = [path for name in _COMPOSE_FILES if os.path.lexists(path := os.path.join(place, name))]
            for path in files:
                spec = yaml_fast.load_compose(_regular_text(path)) or {}
                names = [volume["name"] for volume in (spec.get("volumes") or {}).values() if volume and "name" in volume]
                if "include" in spec or not all(str(name).startswith(f"{project}_") for name in names):
                    return f"{path} называет тома прямым именем или через include"
            if files or place == os.path.dirname(place):
                return None
            place = os.path.dirname(place)
    except Exception as failure:      # не прочитан или разобран не так — чужой том не исключён
        return f"файлы compose рядом не прочитаны ({getattr(failure, 'filename', None) or type(failure).__name__})"


def _links_with_substitutions(cmd: str, место: str | None = ""):
    """Звенья с подставленными значениями, в том числе внутри "$(…)" и `…`: (argv, env, каталог)."""
    for _, argv, env, каталог, *_ in _звенья_на_местах(cmd, место):
        yield argv, env, каталог
        if argv[:1] == ["eval"]:
            yield " ".join(argv[1:]).split(), env, каталог
    if re.search(r"`|\$\(", cmd):
        подстановки: list[tuple[int, int]] = []
        код = _без_комментариев(heredoc_вырезан(cmd))
        кавычки_погашены(код, подстановки)
        for начало, конец in подстановки:
            yield from _links_with_substitutions(код[начало:конец], _место_после(код[:начало], место))
        # Тело heredoc с маркером без кавычек оболочка раскрывает как строку в двойных.
        for открытие, тело in _heredoc_разобран(cmd)[1]:
            if re.search(r"`|\$\(", тело) and not _МАРКЕР_В_КАВЫЧКАХ.search(открытие):
                yield from _links_with_substitutions('"' + тело.replace('"', "") + '"', место)


def _subject_door(cmd: str, env: dict[str, str], предмет: str, действие: str) -> str | None:
    """Причина, по которой «Да» кнопкой дверь не открыло; None — открыло, след записан."""
    причина = env.get(_СЛОВО_ДВЕРИ_ДАННЫХ, "").strip()
    слово, беда = _кнопка_на_цель(bool(причина), предмет)
    if not слово:
        return беда or f"в команде нет причины {_СЛОВО_ДВЕРИ_ДАННЫХ}"
    log_fail_open("дверь: удаление данных", _в_след(
        f"{cmd}\n{предмет}", показать=f"{предмет} | {причина} | кнопка: {слово['файл']} | {действие}"))
    return None


def volume_wipe_refusal(cmd: str, вложенная: bool = False, место: str | None = "") -> str | None:
    """Отказ команде, которая стирает тома docker (И-1), или None.

    Узнаётся снос широко, а проходит узко. Без кнопки — только команда стенда ровно той формы, что ниже;
    с кнопкой — только та команда целиком и на той машине, что показаны владельцу. Команда с лишним
    ключом, второй командой рядом или на чужой машине стёрла бы не то, что названо."""
    if "docker" not in cmd:
        return None
    действие = next((д for argv, *_ in _links_with_substitutions(cmd, место) if (д := _wipes_volumes(argv))), None)
    if not действие:
        return None
    причина = _DELETE_REASON.match(cmd.strip())
    текст = re.sub(r"[ \t]+", " ", cmd.strip()[причина.end() if причина else 0:])
    форма = door_subjects.VOLUME_COMMAND.fullmatch(текст)
    просьба = ""
    if not форма or вложенная:
        беда = "команда не той формы, чтобы назвать владельцу все стираемые тома"
    else:
        проект = форма["project"]
        беда = _docker_elsewhere() or (_compose_strays(проект, МЕСТО_СЕССИИ or os.getcwd()) if проект else None)
        if not беда and not причина and проект and проект.startswith(door_subjects.PROBE_PREFIXES):
            return None
        if not беда:
            предмет = door_subjects.volume_subject(текст)
            беда = _subject_door(cmd, {_СЛОВО_ДВЕРИ_ДАННЫХ: (причина[1] or причина[2] or "") if причина else ""}, предмет, действие)
            if беда is None:
                return None
            просьба = f"\n  Кнопку просит оркестратор: python3 scripts/ask-consent.py --вид удаление --предмет-двери '{предмет}' --почему …"
    return (
        f"Кнопки «Да» нет: {беда}\n"
        f"«{действие}» стирает тома docker — инвариант И-1: в них базы и файлы продукта.\n"
        "Без -v (docker compose down) контейнеры снимаются, а данные остаются: для своего стенда это свободно.\n"
        f"Свободна и одна команда своего стенда: docker compose -p <{' или '.join(door_subjects.PROBE_PREFIXES)}…> down -v —\n"
        "без других ключей и команд рядом, из каталога, где файлы compose и .env не уводят её к чужим томам.\n"
        "Остальное решает владелец кнопкой на команду целиком, на этой машине, причина первой и ничего рядом:\n"
        "  HARNESS_DATA_DELETE_WHY='<его слово>' docker volume rm <том> …\n"
        "  HARNESS_DATA_DELETE_WHY='<его слово>' docker compose -p <проект> down -v\n"
        "  HARNESS_DATA_DELETE_WHY='<его слово>' docker rm -v <контейнер> …" + просьба)
