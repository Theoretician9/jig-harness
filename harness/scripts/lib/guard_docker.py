"""Часть scripts/hooks/guard_bash.py: ключи и подкоманда docker и docker compose (И-1, И-2).

Отдельно не импортируется: точка входа исполняет её в своём пространстве имён по кортежу PARTS.
"""


def _опции(доводы: list[str], с_доводом: frozenset) -> tuple[dict[str, list[str]], list[str]]:
    """Ведущие опции до первого слова: ({опция: [значения]}, остаток)."""
    опции: dict[str, list[str]] = {}
    i = 0
    while i < len(доводы) and доводы[i].startswith("-") and доводы[i] != "-":
        имя, равно, значение = доводы[i].partition("=")
        if имя[:2] in с_доводом and len(имя) > 2:       # короткий ключ слитно с доводом: -pproda
            имя, значение = доводы[i][:2], доводы[i][2:]
        elif not равно and имя in с_доводом and i + 1 < len(доводы):
            i += 1
            значение = доводы[i]
        # Длинный и короткий ключ compose — один ключ: действует последний из обоих.
        опции.setdefault({"--project-name": "-p", "--file": "-f"}.get(имя, имя), []).append(значение)
        i += 1
    return опции, доводы[i:]


def _compose(argv: list[str]) -> tuple[dict[str, list[str]], list[str]] | None:
    """docker compose / docker-compose: (опции compose, подкоманда с доводами); иначе None."""
    имя = os.path.basename(argv[0]) if argv else ""
    if имя == "docker-compose":
        return _опции(argv[1:], _COMPOSE_С_ДОВОДОМ)
    if имя != "docker":
        return None
    _, хвост = _опции(argv[1:], _DOCKER_С_ДОВОДОМ)
    return _опции(хвост[1:], _COMPOSE_С_ДОВОДОМ) if хвост[:1] == ["compose"] else None


def _внутри_exec(argv: list[str]) -> list[str]:
    """Команда, которую docker [compose] exec запустит в контейнере; не exec — сам argv."""
    разбор = _compose(argv)
    if разбор:
        доводы = разбор[1]
    elif argv and os.path.basename(argv[0]) == "docker":
        доводы = _опции(argv[1:], _DOCKER_С_ДОВОДОМ)[1]
    else:
        return argv
    if доводы[:1] != ["exec"]:
        return argv
    return _опции(доводы[1:], _EXEC_С_ДОВОДОМ)[1][1:]     # первое слово — контейнер или служба
