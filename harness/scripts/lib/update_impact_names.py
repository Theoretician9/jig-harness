# Часть scripts/update_impact.py: имена нашего кода из дерева и пункты записей, которые их задевают.
# Исполняется в пространстве имён update_impact.py (exec), а не импортом: имена частей и точки
# входа общие, порядок частей — кортеж PARTS точки входа.

# ── наши имена: строятся разбором дерева на каждом прогоне (§3.3) ────────────
class Names(NamedTuple):
    patterns: dict                  # имя → образец совпадения
    files: dict                     # имя → ["путь:строка", …]
    unparsed: Optional[int] = None  # файлов, которые разбор не прочёл (только у вида «модули»)


FLAG = re.compile(r"(?<![\w-])--[A-Za-z][\w-]*")
GREP_LINE = re.compile(r"^(.*?):(\d+):(.*)$")


def git_lines(project, *args):
    done = subprocess.run(["git", "-c", "core.quotepath=off", "-C", str(project), *args],
                          capture_output=True, text=True, timeout=sf.TIMEOUT_SEC)
    if done.returncode not in (0, 1):                  # у grep код 1 — «ничего не нашлось»
        raise RuntimeError(f"git {args[0]}: {done.stderr.strip()[:120]}")
    return done.stdout.splitlines()


def grep_code(project, word, rules):
    excluded = [f":(exclude){path}" for path in rules.settings["имена"]["не_наш_код"]]
    for raw in git_lines(project, "grep", "-n", "-I", "-F", "-e", word, "--", ".", *excluded):
        found = GREP_LINE.match(raw)
        yield found.group(1), found.group(2), found.group(3)


def name_regex(name):
    """§3.3: в обратных кавычках или по границам, с учётом регистра; короче 5 знаков — только в кавычках."""
    quoted = "`" + re.escape(name) + "`"
    if len(name) < 5:
        return re.compile(quoted)
    return re.compile(f"{quoted}|(?<![\\w-]){re.escape(name)}(?![\\w-])")


def module_regex(name):
    """У модуля свои образцы (§3.3): голое слово модуля — не повод, нужна форма пути или оборота."""
    escaped = re.escape(name)
    return re.compile(rf"Lib/{escaped}(/|\.py)|\A\s*(?:[-*]\s+)?{escaped}:|\bin {escaped}\b|\b{escaped} module\b")


def hook_events(project, settings_path):
    """События из ключа hooks файла настроек; строка — где событие названо в файле."""
    if not settings_path:
        return {}
    text = (project / settings_path).read_text(encoding="utf-8")
    lines = text.splitlines()
    events = json.loads(text).get("hooks") or {}
    return {event: [f"{settings_path}:{next(n for n, line in enumerate(lines, 1) if f'{chr(34)}{event}{chr(34)}' in line)}"]
            for event in events}


def flag_names(project, rule, rules):
    command = re.compile(rf"(?<!\w){re.escape(rule['команда'])}(?!\w)")
    files = {}
    for path, number, line in grep_code(project, rule["команда"], rules):
        if command.search(line):
            for flag in set(FLAG.findall(line)):
                files.setdefault(flag, []).append(f"{path}:{number}")
    files.update(hook_events(project, rule.get("хуки")))
    return Names({name: name_regex(name) for name in files}, files)


def imported_modules(node):
    if isinstance(node, ast.Import):
        return [alias.name.split(".")[0] for alias in node.names]
    if isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
        return [node.module.split(".")[0]]
    return []


def parse_python(project):
    """Деревья всех наших *.py и число файлов, которые не разобрались."""
    trees, unparsed = [], 0
    for path in git_lines(project, "ls-files", "--", "*.py"):
        try:
            trees.append((path, ast.parse((project / path).read_text(encoding="utf-8"))))
        except (SyntaxError, ValueError, OSError):     # UnicodeDecodeError — это ValueError
            unparsed += 1
    return trees, unparsed


def stdlib_imports(tree):
    return [(module, node.lineno) for node in ast.walk(tree) for module in imported_modules(node)
            if module in sys.stdlib_module_names]


def used_attributes(tree, module):
    """Что наш код берёт у модуля: `module.имя` и `from module import имя`."""
    taken = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and node.value.id == module:
            taken.append((node.attr, node.lineno))
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and (node.module or "").split(".")[0] == module:
            taken.extend((alias.name, node.lineno) for alias in node.names)
    return taken


def module_names(project, rule, rules):
    """Ключ «модуль» — имена, которые наш код берёт у этого стороннего модуля; без ключа — стандартные модули, которые он импортирует."""
    module = rule.get("модуль")
    trees, unparsed = parse_python(project)
    files = {}
    for path, tree in trees:
        for name, line in (used_attributes(tree, module) if module else stdlib_imports(tree)):
            files.setdefault(name, []).append(f"{path}:{line}")
    make_pattern = name_regex if module else module_regex
    return Names({name: make_pattern(name) for name in files}, files, unparsed)


NAME_BUILDERS = {"флаги": flag_names, "модули": module_names}


class Hit(NamedTuple):
    name: str
    version: str
    item: Item
    breaking: bool                  # в ЭТОМ ЖЕ пункте есть ломающее слово


def find_hits(entries, names, rules):
    return [Hit(name, entry.version, item, breaking_item(rules, item.text))
            for entry in entries for item in split_items(entry.text)
            for name, pattern in names.patterns.items() if pattern.search(item.text)]


def affected_record(hit, names, rules):
    files, limit = names.files[hit.name], rules.settings["имена"]["файлов_на_имя"]
    return {"имя": hit.name, "запись": hit.version, "пункт": hit.item.number, "ломающий": hit.breaking,
            "наши_файлы": files[:limit], "ещё_файлов": max(0, len(files) - limit)}
