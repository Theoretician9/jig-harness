"""Часть scripts/hooks/guard_bash.py: значения переменных команды, каталог каждого её звена и вложенные в неё команды.

Отдельно не импортируется: точка входа исполняет её в своём пространстве имён по кортежу PARTS.
"""

_ПЕРЕМЕННАЯ = re.compile(r"\$(?:\{([A-Za-z_]\w*)\}|([A-Za-z_]\w*))")
# ${имя}, ${имя:-слово}, ${имя:?…}, ${имя:+слово}, ${имя%образец}, ${имя#образец}; прочие формы недоказуемы.
_EXPANSION = re.compile(r"\$(?:\{(?P<braced>[A-Za-z_]\w*)(?:(?P<op>:?[-?=+]|%%?|##?)(?P<word>[^{}]*))?\}"
                        r"|(?P<plain>[A-Za-z_]\w*))")
_UNSET = object()           # имя заведомо не задано: ${имя:-слово} даёт слово
_MAX_WORD = 20_000          # знаков в слове после подстановки
_MAX_READINGS = 200         # прочтений одного звена: цикл по сотням имён судится первыми
# Значения переменных команды, внутри которой идёт вложенная (bash -c "…$B…"): ведёт nested_values.
OUTER_VALUES: dict[str, list] = {}
_ОБЪЯВЛЕНИЯ = frozenset({"export", "readonly", "declare", "local", "typeset"})
# `D=$(mktemp -d)` кладёт каталог во временный. С шаблоном — только при -t/--tmpdir:
# иначе шаблон ляжет в текущий каталог.
_MKTEMP = re.compile(r"(?<![\w$])([A-Za-z_]\w*)=([\"']?)\$\(\s*mktemp"
                     r"((?:\s+(?:-[dqtu]+|--directory|--quiet|--dry-run|--tmpdir))*)"
                     r"(\s+[^\s)/$`]+)?\s*\)\2")


def _значения_в_команде(cmd: str, звенья: list[dict]) -> dict[str, list]:
    """Все значения, которые команда даёт переменным: присваивание, export, mktemp, слова цикла for.

    None среди значений — неизвестное: имя читают read, mapfile, printf -v или цикл без списка. Порядок
    не судится: цикл возвращает исполнение назад, и верить можно только худшему из значений.
    """
    из_mktemp = {m.group(1): os.path.join(tempfile.gettempdir(), "mktemp")
                 for m in _MKTEMP.finditer(heredoc_вырезан(cmd))
                 if not m.group(4) or re.search(r"\s-[dqu]*t|--tmpdir", m.group(3))}
    пары = [*из_mktemp.items(), *((имя, з) for имя, все in OUTER_VALUES.items() for з in все)]
    for звено in звенья:
        argv = звено["argv"]
        if not argv:
            пары += звено["env"].items()
        elif argv[0] in _ОБЪЯВЛЕНИЯ:
            пары += [tuple(а.split("=", 1)) for а in argv[1:] if _ПРИСВАИВАНИЕ.match(а)]
        elif argv[0] in ("for", "select") and len(argv) > 1:
            пары += [(argv[1], слово) for слово in argv[3:]] if argv[2:3] == ["in"] else [(argv[1], None)]
        elif argv[0] in ("read", "mapfile", "readarray", "unset") or argv[:2] == ["printf", "-v"]:
            пары += [(а, None) for а in argv[1:] if а.isidentifier()]
    значения: dict[str, list] = {}
    for имя, значение in пары:
        if имя in из_mktemp and значение == "$":     # тот же mktemp, разобранный звеном
            continue
        if значение not in значения.setdefault(имя, []):
            значения[имя].append(значение)
    # Подключённый файл или eval дают значение любому имени, приставка к вызову (`X=… функция`) — своему.
    любому = any(_sets_unseen_names(звено["argv"]) for звено in звенья)
    приставки = {имя for звено in звенья if звено["argv"] for имя in звено["env"]}
    названы = [m["braced"] or m["plain"] for m in _EXPANSION.finditer(cmd)] if любому or приставки else []
    # Имя проекта docker compose берёт из окружения сам: в тексте его не видно.
    for имя in [*названы, "COMPOSE_PROJECT_NAME"] if любому else названы:
        if (любому or имя in приставки) and имя not in значения and имя not in os.environ and not имя.startswith("__"):
            значения[имя] = [None]
    return значения


def _sets_unseen_names(argv: list[str]) -> bool:
    """Даёт ли звено значения именам, которых в нём не видно: source, eval, getopts, `export $(cat .env)`."""
    return argv[:1] in ([["."], ["source"], ["eval"], ["getopts"]]) or argv[:1] != [] and argv[0] in _ОБЪЯВЛЕНИЯ and any(
        re.search(r"[$`]", word) and not _ПРИСВАИВАНИЕ.match(word) for word in argv[1:])


class nested_values:
    """Пока судится вложенная команда, переменные внешней видны ей: "$B" раскроет ещё внешняя оболочка."""

    def __init__(self, cmd: str, place: str | None = ""):
        cmd = _plain_text(cmd)
        links = _with_remembered_place(cmd, _звенья(cmd), place)
        self.values = _значения_в_команде(cmd, links)
        # Проект compose, поставленный перед самой оболочкой (`COMPOSE_FILE=… bash -c "…"`): под своим ключом он не
        # раскрывает $имя и не заменяет export — лишь добавляет окружение, которое судит _compose_given.
        for link in links:
            if link["argv"] and os.path.basename(link["argv"][0]) not in _DOCKER_LIKE:
                for name in _NAMES_PROJECT & link["env"].keys():
                    self.values.setdefault(name + "=", []).append(link["env"][name])

    def __enter__(self):
        self.swap()

    def __exit__(self, *_):
        self.swap()

    def swap(self):
        global OUTER_VALUES
        OUTER_VALUES, self.values = self.values, OUTER_VALUES


def _readings(words: list[str], values: dict[str, list]) -> list[dict]:
    """Прочтения звена: каждое даёт каждому названному в нём имени одно из его значений."""
    choices, queue = {}, list(words)
    while queue:
        for m in _EXPANSION.finditer(queue.pop() or ""):
            name, known = m["braced"] or m["plain"], values.get(m["braced"] or m["plain"])
            if (known or [None]) == [None] and name not in os.environ and re.fullmatch(":?[-=+]", m["op"] or ""):
                choices[name] = [None, _UNSET]
            elif known and name not in choices:
                choices[name] = known
                queue += known
    return [dict(zip(choices, picked)) for picked in itertools.islice(itertools.product(*choices.values()), _MAX_READINGS)]


def _trimmed(value: str, op: str, pattern: str) -> str:
    """${имя%образец} и ${имя#образец}: удвоенный знак снимает самое длинное совпадение."""
    cuts = range(len(value) + 1)
    if op[0] == "%":
        found = [value[:i] for i in cuts if fnmatch.fnmatchcase(value[i:], pattern)]
        return min(found, key=len, default=value) if len(op) == 2 else max(found, key=len, default=value)
    found = [value[i:] for i in cuts if fnmatch.fnmatchcase(value[:i], pattern)]
    return min(found, key=len, default=value) if len(op) == 2 else max(found, key=len, default=value)


def _подставить(токен: str, значения: dict) -> str:
    """Значения переменных (команды, затем окружения); неизвестная остаётся `$имя`."""
    def value(m: re.Match) -> str:
        name, op = m["braced"] or m["plain"], m["op"] or ""
        known = значения[name] if name in значения else os.environ.get(name)
        if op.endswith("+"):
            return "" if known is _UNSET or known == "" and op == ":+" else m["word"]
        if op.endswith(("-", "=")) and (known is _UNSET or known == "" and op[0] == ":"):
            return m["word"]
        if known is None or known is _UNSET:
            return m[0]
        return _trimmed(known, op, m["word"]) if op[:1] in ("%", "#") and op and "$" not in known else known

    for _ in range(5):
        новый = _EXPANSION.sub(value, токен)
        # Значение, которое называет само себя («T=$T/a:$T/b»), растёт в разы за проход: путь такой длины — не путь.
        if новый == токен or len(новый) > _MAX_WORD:
            break
        токен = новый
    return токен


# Дешёвая примета: cd или ключ каталога у обёртки. Лишнее совпадение стоит только разбора.
_МЕНЯЕТ_КАТАЛОГ = re.compile(r"\b(?:cd|pushd|popd)\b|\s-\w*[CD]|\s--[\"'\\]*[cw]|" + _СВОЙСТВО_КАТАЛОГА)


_REMEMBERS_PLACE = re.compile(r"=[^\s;&|]*\$\{?(?:OLD)?PWD\b")
_PLACE_NAME = re.compile(r"\$(?:\{(OLDPWD|PWD)(?::?[-?=+%#][^{}]*|%%[^{}]*|##[^{}]*)?\}|(OLDPWD|PWD)\b)")


def _with_remembered_place(cmd: str, links: list[dict], place: str | None) -> list[dict]:
    """Звенья, где `D=$PWD` уже хранит каталог в миг присваивания: после следующего cd имя ведёт туда же."""
    if not _REMEMBERS_PLACE.search(cmd):
        return links
    kept = [dict(link) for link in links]
    for seen, *_ in _звенья_на_местах(cmd, place, помнит=False):
        now = {"PWD": seen["снаружи"][0], "OLDPWD": seen["прежний"]}

        def value(text: str) -> str:
            return _PLACE_NAME.sub(lambda name: _подставить(name[0], now) if now[name[1] or name[2]] else "${__place}", text)

        link = kept[seen["номер"]]
        if not link["argv"]:
            link["env"] = {name: value(text) for name, text in link["env"].items()}
        elif link["argv"][0] in _ОБЪЯВЛЕНИЯ:
            link["argv"] = [value(word) if _ПРИСВАИВАНИЕ.match(word) else word for word in link["argv"]]
    return kept


def _звенья_на_местах(cmd: str, место: str | None = "", помнит: bool = True) -> list[tuple[dict, list[str], dict, str | None, bool, str | None]]:
    """Звенья с подставленными значениями: (звено, argv, env, каталог, был ли cd, каталог вложенной команды).

    У имени несколько значений — звено идёт столько же раз, с каждым из них («повтор» — не первый раз):
    правило, которое судит звенья подряд, так судит и худшее.
    `место` — каталог, где начинается команда: "" — место сессии, None — не доказан.
    Каталог обёртки (env -C) — место одного звена, «снаружи» — место до неё: там оболочка раскрывает подстановки
    и открывает файлы перенаправлений.
    Вложенную команду судим от прежнего места, если cd мог и не сработать: каталога нет на диске либо cd
    стоял под условием, а цепочка && от него уже оборвалась.
    """
    звенья, итог, прежний = _звенья(cmd), [], None
    звенья = _with_remembered_place(cmd, звенья, место) if помнит else звенья
    значения = _значения_в_команде(cmd, звенья)
    if "CLAUDE_PROJECT_DIR" not in os.environ and (проект := read_conf().get("PROJECT_DIR", "")):
        значения.setdefault("CLAUDE_PROJECT_DIR", [проект])
    место = (МЕСТО_СЕССИИ or os.getcwd()) if место == "" else место
    оболочки = _ПоОболочкам((место, False, место))
    условное, стопка = False, []         # стопка — каталоги, в которые вернёт popd
    for порядок, звено in enumerate(звенья):
        оболочки.перейти(звено["переход"])
        каталог, после_cd, вложенной = оболочки.место
        if условное and звено["переход"] != "&&":
            вложенной, условное = место, False
        слова = [*звено["argv"], *звено["пишет"], *звено["env"].values(), *звено["каталоги"]]
        # $PWD ведёт сама оболочка: у хука в окружении стоит его собственный.
        прочтения = [{**п, "PWD": каталог, "OLDPWD": прежний} for п in _readings(слова, значения)]
        # Куда ведёт cd с несколькими значениями — не доказано: слово остаётся переменной.
        argv = [_подставить(а, прочтения[0]) for а in звено["argv"]] if len(прочтения) == 1 else звено["argv"]
        if argv[:1] in (["cd"], ["pushd"], ["popd"]):
            новый = прежний if argv[1:] == ["-"] else стопка.pop() if argv == ["popd"] and стопка else _каталог_после_cd(argv, каталог)
            стопка += [каталог] if argv[0] == "pushd" and len(argv) > 1 else []
            каталог, прежний, после_cd, условное = новый, каталог, True, звено["условное"]
            вложенной = каталог if каталог is None or _каталог_будет(каталог) else место
        оболочки.место = каталог, после_cd, вложенной
        for номер, здесь in enumerate(прочтения):
            пишет, место_звена = [_подставить(т, здесь) for т in звено["пишет"]], оболочки.место
            if звено["каталоги"]:
                пишет = [os.path.join(каталог or os.getcwd(), os.path.expanduser(т)) if т[:1] not in ("$", "`") else т for т in пишет]
                внутри = functools.reduce(lambda где, слово: _каталог_после_cd(["cd", _подставить(слово, здесь)], где), звено["каталоги"], каталог)
                место_звена = внутри, True, внутри
            итог.append(({**звено, "пишет": пишет, "повтор": номер > 0, "снаружи": оболочки.место, "номер": порядок, "прежний": прежний},
                         _road_as_docker([_подставить(а, здесь) for а in звено["argv"]]),
                         {и: _подставить(з, здесь) for и, з in звено["env"].items()}, *место_звена))
    return итог


def _каталог_будет(каталог: str) -> bool:
    """Есть ли каталог на диске; `mktemp -d` из самой команды создаст свой."""
    return os.path.isdir(каталог) or _внутри(каталог, os.path.join(tempfile.gettempdir(), "mktemp"))


def _место_после(начало: str, место: str | None, подстановка: bool = False) -> str | None:
    """Каталог вложенной команды по началу до неё, последнее звено начала — её запуск; без cd разбор не нужен.

    Подстановку раскрывает внешняя оболочка: каталог обёртки последнего звена на неё не действует."""
    звенья = []
    if _МЕНЯЕТ_КАТАЛОГ.search(начало):
        # Начало обрывается и внутри «"$(»: с незакрытой кавычкой разбора нет, пара дописывается.
        звенья = _звенья_на_местах(начало, место) or _звенья_на_местах(начало + '"', место)
    return (звенья[-1][0]["снаружи"][2] if подстановка else звенья[-1][5]) if звенья else место


def _каталог_после_cd(argv: list[str], каталог: str | None) -> str | None:
    """Куда ведёт cd/pushd; None — не доказано (переменная, `cd -`, cd без довода, popd)."""
    доводы = [а for а in argv[1:] if а not in ("-L", "-P", "--")]
    if argv[0] == "popd" or len(доводы) != 1 or доводы[0] == "-" or re.search(r"[$`]", доводы[0]):
        return None
    if каталог is None and not доводы[0].startswith(("/", "~")):
        return None
    return _реальный_путь(доводы[0], каталог or "/")


# ── Вложенные команды и место, где они пойдут ───────────────────────────────

def _вход_оболочки(звено: dict) -> str | None:
    """Текст, который bash/sh без -c и скрипта читает со входа: here-string или echo/printf в трубе."""
    argv = звено["argv"]
    if not _читает_вход(argv):
        return None
    if звено["строка_на_вход"] is not None:
        return звено["строка_на_вход"]
    источник = звено["из_трубы"]
    if источник and os.path.basename(источник[0]) in ("echo", "printf"):
        return _текст_печати(источник)
    return None


def нагрузки_исполнителей(cmd: str, место: str | None = "") -> list[tuple[str, bool, str | None]]:
    """Команды, которые звенья запускают строкой или чужим процессом: (текст, место_взято, каталог).

    heavy-slot.sh --, xargs, find -exec, systemd-run, watch, script -c, flock -c, source, а также
    bash/sh со входом из echo/printf, here-string или heredoc. Звено их не видит как
    своё: судит рекурсия check(). место_взято — нагрузка идёт под общим пулом тяжёлых прогонов.
    """
    итог = [(тело, False, _место_после(cmd.partition(тело)[0], место)) for тело in тела_для_оболочки(cmd) if тело]
    for звено, слова, *_, каталог in _звенья_на_местах(cmd, место):
        итог += _runner_commands(звено["argv"], слова, каталог) if not звено["доводы_прежней"] else []
        if звено["повтор"]:         # то же звено с другим значением переменной: нагрузка та же
            continue
        итог += [(команда, False, каталог) for команда in звено["нагрузки"]]
        if not звено["argv"]:
            continue
        if звено["переход"] == "&" and звено["пишет"] and _ФОН_И_ВЫВОД.search(cmd):
            # «true &>f rm …» в sh — фон и `>f rm …`: регулярки команду за перенаправлением не видят.
            итог.append((shlex.join(звено["argv"]), False, каталог))
        имя, доводы = _исполнитель(звено["argv"])
        if имя not in _RUNNERS:
            итог += [(нагрузка, имя == _ОБЁРТКА_МЕСТА, каталог) for нагрузка in _payloads(имя, доводы) if нагрузка]
        вход = _вход_оболочки(звено)
        if вход:
            итог.append((вход, False, каталог))
    return итог


def _runner_commands(argv: list[str], seen: list[str], place: str | None) -> list[tuple[str, bool, str | None]]:
    """Команды исполнителя из _RUNNERS во всех местах, где они могут пойти. `seen` — те же слова со значениями переменных.

    Прежнее место судится всегда: ключ каталога бывает и ключом самой команды."""
    name = os.path.basename(argv[0]) if argv else ""
    if name not in _RUNNERS:
        return []
    known, found = _run_by(name, seen[1:]), []
    wheres = [place, *(_каталог_после_cd(["cd", folder], place) for folder in known.places)]
    for (text, _), (_, root) in zip(_run_by(name, argv[1:]).commands, known.commands):
        text = re.sub(r"\\([$`])", r"\1", text)
        if root is None:
            found += [(text, False, where) for where in wheres]
        else:                   # что лежит под новым корнем, не видно: и прежний путь, и путь снаружи корня
            found += [(text, False, None), (_under_root(text, root), False, _каталог_после_cd(["cd", root], place))]
    return found


_ФОН_И_ВЫВОД = re.compile(r"&\s*>")
_МАРКЕР_В_КАВЫЧКАХ = re.compile(r"<<-?\s*[\"'\\]")


def вложенные_нагрузки(cmd: str, место: str | None = "") -> list[tuple[str, bool, str | None, bool]]:
    """Все нагрузки команды, разбираемые как команды: (текст, место_взято, каталог, где пойдёт, рассказ).

    Рассказ — форма из тела heredoc с маркером в кавычках: оболочка его не раскрывает. Прежние правила
    судят и его, сброс git'ом — нет: иначе отказ получает запись текста о самом сбросе.
    """
    оболочки = []
    тела = "\n".join(тело for открытие, тело in _heredoc_разобран(cmd)[1] if _МАРКЕР_В_КАВЫЧКАХ.search(открытие))
    код = heredoc_вырезан(cmd) if тела else ""
    for правило in (SHELL_C, EVAL_C):
        for m in правило.finditer(cmd):
            raw = m.group(1)
            # В двойных кавычках внешняя оболочка снимает экран: \"$B\" внутренняя читает как "$B".
            текст = re.sub(r'\\(["\\$`])', r"\1", raw[1:-1]) if raw[:1] == '"' else raw.strip("'")
            оболочки.append((текст, False, _место_после(cmd[:m.start(1)], место),
                             raw in тела and raw not in код))
    # Пустая нагрузка («bash -s <<X» без тела) нечего судить, а check() режет по ней строку.
    исполнители = [(*нагрузка, False) for нагрузка in нагрузки_исполнителей(cmd, место)]
    # bash -c находят и регулярка, и таблица исполнителей: одно и то же судится один раз.
    известные = {(текст, где) for текст, _, где, рассказ in оболочки if not рассказ}
    исполнители = [нагрузка for нагрузка in dict.fromkeys(исполнители) if (нагрузка[0], нагрузка[2]) not in известные]
    return [нагрузка for нагрузка in оболочки + исполнители if нагрузка[0].strip()]


def nested_shell_payloads(cmd: str) -> list[str]:
    """Нагрузки bash -c '...' / sh -c "..." / eval "..." и исполнителей — разбираются как команды (В-2)."""
    return [текст for текст, *_ in вложенные_нагрузки(cmd)]
