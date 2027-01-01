#!/usr/bin/env python3
"""Гейт: кто пишет карту разработки — берёт ОБЩИЙ лок карты и пишет одной дверью.

Откуда взят. Замер 12.09.2026 (ревью спеки ежемесячной ревизии, I-10):
`dev-map.yaml` пишут пять сторон — живой агент, `devmap-selfheal`, приёмка,
`check-builder` и `task-closer`, — а общий `dev-map.lock` брали двое.
`task-closer` не брал лока вовсе и писал атомарной заменой: атомарность спасает
от полуфайла, но не от гонки — пока демон читал карту, агент дописал карточку,
и замена стёрла её целиком. `devmap-selfheal` брал СВОЙ лок, то есть защищался
только от второго себя, а карту коммитил такой, какой застанет.

Что ловим. Две беды, каждая сама по себе:
  * скрипт пишет в `dev-map.yaml` (сам или дверью), но не берёт `dev-map.lock`;
  * скрипт пишет карту мимо двери `cards.write_map` (`cards.py --записать-карту` в bash):
    читатели лок не берут и видят половину файла, записанного на месте
    (ScannerError в live-map.log, 21.12.2026).
Писателей называет разбор кода (ast у python, в том числе внутри bash), а не список.
Правка карты инструментом агента (`Edit`) и самим git отсюда не видна.

Файл, разрезанный на части (scripts/lib/demon_parts.py), судится целиком: имя карты
присвоено у точки входа, а запись стоит в части. Находка называет файл самой части.

Чего НЕ ловим: чтение карты (гейты, приборы, дашборд) — читателям лок не нужен,
их десятки, и требовать лок от них значило бы красить здоровый код.

Прогон: python3 scripts/check-map-writers.py [--selftest]
"""
import ast
import functools
import io
import os
import re
import sys
from pathlib import Path

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "lib"))
from roots import project_root  # noqa: E402

КОРЕНЬ = str(project_root(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
import demon_parts  # noqa: E402

КАТАЛОГИ = ('scripts', 'harness')
# Сам гейт, архиватор и прополка зовутся ЧЕЛОВЕКОМ или другим скриптом под
# локом; демоны и службы — те, кто пишет карту сам по себе. Прощение поимённое:
# на части точки входа оно не переходит, часть с записью берёт лок сама.
ПИШУТ_ПО_КОМАНДЕ = ('scripts/archive-map.py', 'scripts/weed-the-map.py',
                    'scripts/check-map-writers.py', 'scripts/revision-findings.py')

# Лок берут сами или библиотекой: `cards.map_lock(cards.lock_path())`.
ОБЩИЙ_ЛОК = ('dev-map.lock', '.map_lock(')
MAP_NAME = 'dev-map.yaml'
# Сама дверь: единственное место, где карта заменяется.
DOOR_FILE, DOOR_NAME = 'scripts/lib/cards.py', 'write_map'
DOOR_SIGNS = ('write_map(', '--записать-карту ')
# «Карты нет — положить» (раскладчик на чистой установке): ни читателей, ни чужой карточки ещё нет.
FIRST_MAP = re.compile(r'^\s*\[\[ -f ("[^"]*dev-map\.yaml")\s*\]\] \|\| cp "[^"]*" \1\s*$')

# ── python ──────────────────────────────────────────────────────────────────

# Имя, которое само называет карту: `map_path`, `cfg.map`, `devmap`, `КАРТА`.
MAP_WORD = re.compile(r'^(?:dev)?map$|^карт[аыуе]$|^karta$', re.IGNORECASE)
TEMP_SOURCES = {'TemporaryDirectory', 'mkdtemp', 'mkstemp', 'NamedTemporaryFile', 'gettempdir'}
# Обёртки пути: сам путь — последний довод (`Path(root, "dev-map.yaml")`).
PATH_CALLS = {'Path', 'str', 'realpath', 'abspath', 'fspath', 'join'}
PATH_METHODS = {'resolve', 'absolute', 'expanduser'}
REPLACERS = {'replace', 'rename', 'move', 'copy', 'copy2', 'copyfile'}


# Листья дерева: внутри нет ни присвоений, ни вызовов (половина узлов модуля).
LEAVES = (ast.Name, ast.Constant, ast.expr_context, ast.operator, ast.cmpop, ast.boolop, ast.unaryop,
          ast.arg, ast.alias, ast.Pass, ast.Import, ast.ImportFrom)


def names_map(name):
    return any(MAP_WORD.match(word) for word in name.split('_'))


def call_name(call):
    return getattr(call.func, 'attr', None) or getattr(call.func, 'id', '')


class PythonWriters:
    """Прямые записи карты в одном модуле.

    Путь прослеживается через присвоения и доводы функций этого модуля: писатель,
    которому карту передают под именем `путь`, виден по месту вызова. Карта,
    родившаяся во временном каталоге, — стенд самотеста, а не карта.
    """

    def __init__(self, tree, argv_maps=()):
        self.argv_maps = set(argv_maps)     # доводы запуска с картой: номер или имя флага
        self.flag_names = {str(flag).lstrip('-').replace('-', '_') for flag in argv_maps}
        self.values = {}      # (область, имя) → [(область значения, выражение)]
        self.calls = []       # (область, вызов)
        self.functions = {}   # имя → функция
        self.stands = {}      # (область, имя) → стенд ли; круг присвоений — не стенд
        self.collect(tree, None)
        for scope, call in self.calls:
            self.bind_arguments(scope, call)
            self.bind_flag(call)

    def collect(self, node, scope):
        for child in ast.iter_child_nodes(node):
            if isinstance(child, LEAVES):
                continue
            inner = scope
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                self.functions[child.name] = child
                inner = child
            elif isinstance(child, ast.Assign):
                for target in child.targets:
                    self.bind(scope, target, child.value)
            elif isinstance(child, (ast.AnnAssign, ast.NamedExpr)) and child.value:
                self.bind(scope, child.target, child.value)
            elif isinstance(child, ast.withitem) and child.optional_vars:
                self.bind(scope, child.optional_vars, child.context_expr)
            elif isinstance(child, ast.For):
                self.bind(scope, child.target, child.iter)
            elif isinstance(child, ast.Call):
                self.calls.append((scope, child))
            self.collect(child, inner)

    def bind(self, scope, target, value):
        if isinstance(target, ast.Name):
            self.values.setdefault((scope, target.id), []).append((scope, value))
        elif isinstance(target, ast.Tuple):
            paired = isinstance(value, ast.Tuple) and len(value.elts) == len(target.elts)
            for number, part in enumerate(target.elts):
                self.bind(scope, part, value.elts[number] if paired else value)

    def bind_arguments(self, scope, call):
        function = self.functions.get(getattr(call.func, 'id', ''))
        if function is None:
            return
        named = [(p.arg, a) for p, a in zip(function.args.args, call.args)]
        named += [(k.arg, k.value) for k in call.keywords if k.arg]
        for name, argument in named:
            self.values.setdefault((function, name), []).append((scope, argument))

    def bind_flag(self, call):
        """argparse с dest=: довод с картой лежит в args под этим именем, а не под именем флага."""
        if call_name(call) == 'add_argument' and any(self.names_argument(a) for a in call.args):
            self.flag_names |= {k.value.value for k in call.keywords
                                if k.arg == 'dest' and isinstance(k.value, ast.Constant)}

    def origins(self, scope, name):
        return self.values.get((scope, name)) or self.values.get((None, name)) or []

    def is_stand(self, scope, node):
        """Путь ведёт во временный каталог, откуда бы имя ни пришло."""
        return any(isinstance(part, ast.Call) and call_name(part) in TEMP_SOURCES
                   or isinstance(part, ast.Name) and self.stand_name(scope, part.id)
                   for part in ast.walk(node))

    def stand_name(self, scope, name):
        key = (scope, name)
        if key not in self.stands:
            self.stands[key] = False
            origins = self.origins(scope, name)
            self.stands[key] = bool(origins) and all(self.is_stand(s, v) for s, v in origins)
        return self.stands[key]

    def is_map(self, scope, node, seen=frozenset()):
        """Выражение — путь боевой карты."""
        def again(part, where=scope, known=seen):
            return self.is_map(where, part, known)

        if isinstance(node, ast.Constant):
            return isinstance(node.value, str) and node.value.endswith(MAP_NAME)
        if isinstance(node, ast.Name):
            if (scope, node.id) in seen:
                return names_map(node.id)
            origins = [(s, v) for s, v in self.origins(scope, node.id) if not self.is_stand(s, v)]
            if self.origins(scope, node.id) and not origins:
                return False
            deeper = seen | {(scope, node.id)}
            return names_map(node.id) or any(again(v, s, deeper) for s, v in origins)
        if isinstance(node, ast.Attribute):
            return names_map(node.attr) or node.attr in self.flag_names      # argparse: args.<флаг>
        if isinstance(node, ast.Subscript):
            return ast.unparse(node.value) == 'sys.argv' and self.names_argument(node.slice)
        if isinstance(node, ast.BinOp):
            return again(node.right)
        if isinstance(node, ast.JoinedStr):
            return bool(node.values) and again(node.values[-1])
        if isinstance(node, ast.FormattedValue):
            return again(node.value)
        if isinstance(node, ast.BoolOp):
            return any(again(v) for v in node.values)
        if isinstance(node, ast.IfExp):
            return again(node.body) or again(node.orelse)
        if isinstance(node, ast.Call):
            if call_name(node) in PATH_METHODS:
                return again(node.func.value)
            # Свой разбор доводов: `_довод("--после")` — путь, который bash отдал картой.
            if any(isinstance(a, ast.Constant) and self.names_argument(a) for a in node.args):
                return True
            return call_name(node) in PATH_CALLS and bool(node.args) and again(node.args[-1])
        return False

    def names_argument(self, node):
        return any(isinstance(part, ast.Constant) and part.value in self.argv_maps
                   for part in ast.walk(node))

    @staticmethod
    def target(call):
        """Куда пишет вызов: выражение пути или None."""
        name = call_name(call)
        receiver = getattr(call.func, 'value', None)
        if name in ('write_text', 'write_bytes'):
            return receiver
        if name == 'open':
            builtin = receiver is None or ast.unparse(receiver) in ('io', 'os')
            modes = call.args[1:] if builtin else call.args
            modes = modes[:1] + [k.value for k in call.keywords if k.arg == 'mode']
            writes = any(isinstance(m, ast.Constant) and set(str(m.value)) & set('wax+') for m in modes)
            return (call.args[0] if builtin and call.args else receiver) if writes else None
        if name in REPLACERS:
            if len(call.args) == 2 and receiver is not None and ast.unparse(receiver) in ('os', 'shutil'):
                return call.args[1]
            # Path.replace(куда): у str.replace доводов два.
            return call.args[0] if len(call.args) == 1 else None
        return None

    def writes(self, skip=''):
        for scope, call in self.calls:
            target = self.target(call)
            if target is None or (skip and getattr(scope, 'name', '') == skip):
                continue
            if self.is_map(scope, target) and not self.is_stand(scope, target):
                yield call.lineno


def python_writes(text, argv_maps=(), skip=''):
    return sorted(set(PythonWriters(ast.parse(text), argv_maps).writes(skip)))


# ── оболочка ────────────────────────────────────────────────────────────────

# Карта проекта, а не её копия: путь ведёт от PROJECT_DIR или корня репозитория.
# Временные копии (`> "$STAGE_TMP/dev-map.yaml"` в pre-commit) лок и дверь не касаются.
SHELL_ROOT = r'\$\{?(?:PROJECT_DIR|ROOT|KOREN)\}?'
SHELL_MAP_VARIABLE = re.compile(
    r'^\s*(?:local\s+|export\s+|readonly\s+)?([A-Za-z_]\w*)="?' + SHELL_ROOT + r'/dev-map\.yaml"?\s*(?:#.*)?$', re.M)
HEREDOC = re.compile(r"<<-?\s*[\"']?([A-Za-z_]\w*)[\"']?")
PYTHON_STDIN = re.compile(r'\bpython3?\s+-\s+([^<|;]*)')


def shell_map_target(text):
    """Регулярка «путь боевой карты» с переменными этого скрипта."""
    paths = [SHELL_ROOT + r'/dev-map\.yaml']
    paths += [r'\$\{?' + name + r'\}?' for name in set(SHELL_MAP_VARIABLE.findall(text))]
    return r'"?(?:' + '|'.join(paths) + r')"?(?![\w./])'


def shell_commands(text):
    """(номер первой строки, номер следующей, команда) — строки с `\\` в конце склеены."""
    lines, number = text.split('\n'), 0
    while number < len(lines):
        first, command = number + 1, lines[number]
        while command.endswith('\\') and number + 1 < len(lines):
            number += 1
            command = command[:-1] + ' ' + lines[number].lstrip()
        number += 1
        if not command.lstrip().startswith('#'):
            yield first, number, command


SCRIPT_CALL = re.compile(r'([\w-]+\.py)"?\s+([^;|&<>]*)')


def passed_maps(shell_texts):
    """{имя python-скрипта: доводы, которыми bash отдаёт ему карту} — номер или имя флага.

    Писатель, который знает карту только как `--после <файл>`, иначе не виден:
    revision-findings.py писал живую карту на месте (ревью 23.12.2026)."""
    found = {}
    for text in shell_texts:
        if MAP_NAME not in text:
            continue
        whole = re.compile('^' + shell_map_target(text) + '$')
        for _, _, command in shell_commands(text):
            for script, tail in SCRIPT_CALL.findall(command):
                arguments = WORDS.findall(tail)
                for number, argument in enumerate(arguments):
                    if whole.match(argument):
                        before = arguments[number - 1] if number else ''
                        found.setdefault(script, set()).add(before if before.startswith('--') else number + 1)
    return {script: frozenset(arguments) for script, arguments in found.items()}


SHELL_FUNCTION = re.compile(r'^([A-Za-z_]\w*)\(\)\s*\{.*?^\}', re.M | re.S)
WORDS = re.compile(r'"[^"]*"|\S+')


def python_arguments(text, line, words):
    """Наборы доводов python-heredoc в строке `line`: "$@" функции раскрыт по каждому её вызову."""
    if '"$@"' not in words:
        return [words]
    owner = next((f for f in SHELL_FUNCTION.finditer(text)
                  if text.count('\n', 0, f.start()) < line <= text.count('\n', 0, f.end()) + 1), None)
    if owner is None:
        return [words]
    at, call = words.index('"$@"'), re.compile(r'(?:^|[\s(!])' + owner[1] + r'[ \t]+([^;|&<>)\n]+)')
    return [words[:at] + WORDS.findall(passed) + words[at + 1:]
            for _, _, command in shell_commands(text) for passed in call.findall(command)]


def shell_writes(text):
    target = shell_map_target(text)
    whole = re.compile('^' + target + '$')
    forms = [re.compile(form) for form in (
        r'>\|?\s*' + target,                                                   # > "$DEVMAP", >>
        r'\b(?:cp|mv|install|ln|rsync)\s[^;&|<>]*\s' + target + r'\s*(?:$|[;&|<>)}])',   # последний довод
        r'\btee\s[^;&|]*' + target,
        r'\bsed\s[^;&|]*-\w*i[^;&|]*\s' + target,
    )]
    found, lines, body_end = [], text.split('\n'), 0
    for first, number, command in shell_commands(text):
        if first <= body_end:           # тело python-heredoc уже разобрано как python
            continue
        if any(form.search(command) for form in forms):
            found.append(first)
        called, heredoc = PYTHON_STDIN.search(command), HEREDOC.search(command)
        if not (called and heredoc):
            continue
        end = next((n for n in range(number, len(lines)) if lines[n].strip() == heredoc.group(1)), len(lines))
        maps = {n for words in python_arguments(text, first, WORDS.findall(called.group(1)))
                for n, argument in enumerate(words, 1) if whole.match(argument)}
        try:
            found += [number + line for line in python_writes('\n'.join(lines[number:end]), maps)]
        except SyntaxError:
            pass            # heredoc без кавычек: тело собирает оболочка, это не python
        body_end = end
    return found


# Разбирается только модуль, который называет файл карты или пишет в имя, похожее на
# карту: разбор всего дерева — 20 с на прогон ворот.
WRITES_NAMED_MAP = re.compile(r'(?:map|карт[аыуе]|КАРТА|DEVMAP)\w*\.(?:write_text|write_bytes|open)\('
                              r'|(?:open|replace|rename|move|copy\w*)\([^)\n]*(?:map|карт|КАРТ|DEVMAP)')


PART_MASKS = {**demon_parts.PARTS, **demon_parts.PY_PARTS, **demon_parts.PACKAGE_PARTS}


def owner_of(path):
    """Точка входа, если файл — её часть; иначе он сам. Доводы запуска получает она."""
    return next((entry for entry, mask in PART_MASKS.items() if Path(path).match(mask)), path)


def family_of(path, text):
    """((путь, текст), …) — точка входа и части с общим пространством имён; `text` стоит на месте своего файла."""
    entry, root = owner_of(path), Path(КОРЕНЬ)
    if entry not in PART_MASKS:
        return ((path, text),)

    def content(name):
        return text if name == path else (root / name).read_text(encoding='utf-8', errors='replace')

    # Точки входа раскладчика в проекте нет: она живёт в пакете.
    entries = [entry] if entry == path or (root / entry).is_file() else []
    if entry in demon_parts.PY_PARTS:
        parts = [name for e in entries for name in demon_parts.loaded_parts(e, content(e))]
    else:
        parts = [part.relative_to(root).as_posix() for part in demon_parts.parts_of(root, entry)]
    names = entries + parts
    # Файл под маской, которого точка входа не грузит, живёт в своём пространстве имён.
    return tuple((name, content(name)) for name in names) if path in names else ((path, text),)


@functools.lru_cache(maxsize=16)
def family_writes(family, passed):
    """{путь: номера строк с прямой записью} — тексты судятся склеенными, номера у каждого файла свои."""
    whole = '\n'.join(text for _, text in family)
    if not passed and MAP_NAME not in whole and not WRITES_NAMED_MAP.search(whole):
        return {}
    first = family[0][0]
    try:
        numbers = shell_writes(whole) if first.endswith('.sh') else python_writes(
            whole, passed, skip=DOOR_NAME if first == DOOR_FILE else '')
    except SyntaxError:
        numbers = shell_writes(whole)
    found, start = {}, 0
    for path, text in family:
        length = text.count('\n') + 1
        found[path] = [number - start for number in numbers if start < number <= start + length]
        start += length
    return found


@functools.lru_cache(maxsize=4)
def direct_writes(текст, путь='', passed=frozenset()):
    """[(номер, строка)] — записи боевой карты мимо двери."""
    # Пробы пишут карту СВОЕГО стенда: ни лок, ни дверь им не нужны.
    if os.path.basename(путь).startswith('test_'):
        return []
    numbers = family_writes(family_of(путь, текст), passed).get(путь, [])
    строки = текст.split('\n')
    return [(номер, строки[номер - 1].strip()[:80]) for номер in numbers if not FIRST_MAP.match(строки[номер - 1])]


def door_calls(текст, путь=''):
    if os.path.basename(путь).startswith('test_') or not any(sign in текст for sign in DOOR_SIGNS):
        return []
    return [(номер, строка.strip()[:80]) for номер, строка in enumerate(текст.split('\n'), 1)
            if any(sign in строка for sign in DOOR_SIGNS) and not строка.lstrip().startswith(('#', 'def '))]


def находки_в(текст, путь='', passed=frozenset()):
    """['причина'] — пишет карту, но общего лока не берёт."""
    if any(знак in текст for знак in ОБЩИЙ_ЛОК):
        return []
    пишет = direct_writes(текст, путь, passed) or door_calls(текст, путь)
    if not пишет:
        return []
    номер, строка = пишет[0]
    return ['строка %d пишет карту (%s), а dev-map.lock не берёт' % (номер, строка)]


def файлы_репозитория():
    for каталог in КАТАЛОГИ:
        основа = os.path.join(КОРЕНЬ, каталог)
        if not os.path.isdir(основа):
            continue
        for путь, каталоги, имена in os.walk(основа):
            каталоги[:] = [d for d in каталоги if d not in ('.git', '__pycache__')]
            for имя in sorted(имена):
                if имя.endswith(('.sh', '.py')):
                    yield os.path.join(путь, имя)


def самотест():
    случаи = [
        ('DEVMAP="$PROJECT_DIR/dev-map.yaml"\ncat x > "$DEVMAP"\n', 1,
         'БОЛЬНОЙ СЛУЧАЙ: ровно task-closer до починки — пишет карту без лока'),
        ('DEVMAP="$PROJECT_DIR/dev-map.yaml"\nexec 9>"$LOG/dev-map.lock"\ncat x > "$DEVMAP"\n', 0,
         'тот же демон с общим локом — здоров'),
        ('LOCK="$LOG/devmap-selfheal.lock"\nDEVMAP="$PROJECT_DIR/dev-map.yaml"\ncat y > "$DEVMAP"\n', 1,
         'БОЛЬНОЙ СЛУЧАЙ 2: свой лок вместо общего защищает только от себя'),
        ('DEVMAP="$PROJECT_DIR/dev-map.yaml"\ngit show :dev-map.yaml > "$STAGE_TMP/dev-map.yaml"\n', 0,
         'БОЛЬНОЙ СЛУЧАЙ 3: копия карты во временном каталоге — не карта (так краснел pre-commit)'),
        ('yaml.safe_load(open("dev-map.yaml"))\nprint(итог)\n', 0,
         'читатель карты — лок ему не нужен, читателей десятки'),
        ('нет тут ничего про карту\n', 0,
         'файл вообще не про карту'),
        ('"""dev-map.yaml"""\ndef w(map_path, t):\n    map_path.write_text(t)\n', 1,
         'БОЛЬНОЙ СЛУЧАЙ 4: библиотека пишет карту по аргументу без лока (Р-14)'),
        ('"""dev-map.yaml"""\ndef w(report_path, t):\n    report_path.write_text(t)\n', 0,
         'библиотека пишет по аргументу не карту, а отчёт — здорова'),
        ('[[ -f "$PROJECT_DIR/dev-map.yaml" ]] || cp "$HERE/dev-map.yaml" "$PROJECT_DIR/dev-map.yaml"\n', 0,
         'чистая установка: карты нет — кладётся первая'),
        ('cp "$HERE/dev-map.yaml" "$PROJECT_DIR/dev-map.yaml"\n', 1,
         'БОЛЬНОЙ СЛУЧАЙ 6: та же укладка без вопроса затирает карту копии'),
        ('[[ -f "$PROJECT_DIR/dev-map.yaml" ]] || cp "$HERE/dev-map.yaml" "$PROJECT_DIR/dev-map.yaml"; '
         'cp "$HERE/dev-map.yaml" "$PROJECT_DIR/dev-map.yaml"\n', 1,
         'БОЛЬНОЙ СЛУЧАЙ 7: за укладкой первой карты в той же строке вторая запись'),
        ('[[ -f "$HERE/нет/dev-map.yaml" ]] || cp "$HERE/dev-map.yaml" "$PROJECT_DIR/dev-map.yaml"\n', 1,
         'БОЛЬНОЙ СЛУЧАЙ 8: спрошен один файл, а пишется другой'),
    ]
    ok = True
    for текст, ждём, зачем in случаи:
        было = len(находки_в(текст))
        if было != ждём:
            ok = False
        print('  %s %s (находок %d, ждали %d)' % ('ок   ' if было == ждём else 'ПЛОХО', зачем, было, ждём))
    под_локом = 'DEVMAP="$PROJECT_DIR/dev-map.yaml"\nexec 9>"$LOG/dev-map.lock"\n'
    мимо_двери = [
        (под_локом + 'cat x > "$DEVMAP"\n', 1, 'БОЛЬНОЙ СЛУЧАЙ 5: лок взят, но карта пишется на месте'),
        (под_локом + 'python3 "$S/lib/cards.py" --записать-карту "$DEVMAP" < x\n', 0, 'тот же писатель через дверь — здоров'),
    ]
    for текст, ждём, зачем in мимо_двери:
        было = len(direct_writes(текст))
        ok = ok and было == ждём
        print('  %s %s (находок %d, ждали %d)' % ('ок   ' if было == ждём else 'ПЛОХО', зачем, было, ждём))
    print('САМОТЕСТ %s: %d путей, восемь из них больные случаи'
          % ('ПРОЙДЕН' if ok else 'ПРОВАЛЕН', len(случаи) + len(мимо_двери)))
    return 0 if ok else 1


def main():
    if '--selftest' in sys.argv:
        return самотест()
    без_лока = мимо_двери = 0
    тексты = {os.path.relpath(путь, КОРЕНЬ): io.open(путь, encoding='utf-8', errors='replace').read()
              for путь in файлы_репозитория()}
    passed_all = passed_maps(текст for путь, текст in тексты.items()
                             if путь.endswith('.sh') and not os.path.basename(путь).startswith('test_'))
    for относительный, текст in тексты.items():
        passed = passed_all.get(os.path.basename(owner_of(относительный)), frozenset())
        for номер, строка in direct_writes(текст, относительный, passed):
            мимо_двери += 1
            print('%s: строка %d пишет карту мимо двери (%s)' % (относительный, номер, строка))
        if относительный in ПИШУТ_ПО_КОМАНДЕ:
            continue
        for причина in находки_в(текст, относительный, passed):
            без_лока += 1
            print('%s: %s' % (относительный, причина))
    if мимо_двери:
        print('[писатели карты] КРАСНЫЙ: %d запис(ей) карты мимо двери — читатель увидит '
              'половину файла. Дверь: cards.write_map(карта, текст), в bash — '
              'python3 scripts/lib/cards.py --записать-карту <карта> < текст' % мимо_двери)
    if без_лока:
        print('[писатели карты] КРАСНЫЙ: %d писател(ей) карты без общего лока — '
              'пока один читает и заменяет файл, другой дописывает карточку, и она '
              'исчезает молча. Лок: $LOG_DIR/locks/services/dev-map.lock, '
              'дескриптор закрывать у потомков (9>&-)' % без_лока)
    if мимо_двери or без_лока:
        return 1
    print('[писатели карты] чисто: каждый писатель карты берёт общий лок и пишет дверью cards.write_map')
    return 0


if __name__ == '__main__':
    sys.exit(main())
