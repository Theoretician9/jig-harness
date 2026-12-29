#!/usr/bin/env python3
"""Гейт: новый код зовёт docker только через scripts/lib/docker_road.sh.

Группа docker равна root, и убрать из неё агента можно, лишь когда все вызовы идут одной дорогой.
Нынешние прямые места сочтены по файлам в harness/config/docker-calls.yaml. Счёт только убывает:
больше отметки — красный, меньше — красный с просьбой опустить отметку, иначе запас пустит новое место.

Место — вызов команды docker, запись её имени в переменную, `sg docker` и обращение к docker.sock.
Команда внутри строки (trap, bash -c, шаблон) тоже место; сообщение вида
«docker compose не ответил» узнаётся по русскому слову следом. Не видны: имя, собранное
по частям, и команды из harness.conf — их судит дверь, а не этот гейт.

Прогон: python3 scripts/check-docker-calls.py [--список]
"""
import ast
import os
import re
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts" / "lib"))
import layout_manifest  # noqa: E402

TREES = ("scripts", "harness")
BASELINE = "harness/config/docker-calls.yaml"
ROAD = "scripts/lib/docker_road.sh"
# Пробы подменяют docker заглушкой, сторожа и этот гейт держат его команды как образцы.
NOT_CALLERS = re.compile(r"(^|/)test_[^/]*$|^scripts/(hooks|lib)/guard_[^/]*$|(^|/)(fixtures|node_modules)/"
                         r"|^scripts/lib/docker_road\.(sh|py)$|^scripts/check-docker-calls\.py$")
SUBCOMMANDS = frozenset(
    "attach build builder buildx commit compose container context cp create diff events exec export "
    "history image images import info inspect kill load login logs manifest network pause plugin port ps "
    "pull push rename restart rm rmi run save search start stats stop swarm system tag top unpause update "
    "version volume wait".split())
_GAP = r"(?:[ \t]|\\\n)+"
CALL = re.compile(
    rf"(?<![\w.-])docker{_GAP}(?:-\S+{_GAP}(?:[^\s-]\S*{_GAP})??)*?(?:{'|'.join(sorted(SUBCOMMANDS))})(?![\w-])(?!(?:[ \t]+[a-z]+)?[ \t]+[«а-яёА-ЯЁ])"
    rf"|(?<![\w.-])docker{_GAP}(?:[\"']?\$|--version)"
    rf"|(?<![\w./-])docker-compose{_GAP}[\w$\"'-]"
    rf"|\bsg{_GAP}docker\b"
    r"|\w=([\"']?)(?:/usr/(?:local/)?bin/)?docker\1(?=[\s;)]|$)"
    r"|:-(?:/usr/(?:local/)?bin/)?docker\}"
    r"|\bdocker\.sock\b", re.M)
COMMENT = re.compile(r"^[ \t]*#.*$", re.M)
RUNNERS = re.compile(r"(?:^|_)(?:run|call|popen|output|exec\w*|spawn\w*)$", re.I)


def shell_places(text):
    """Номера строк с вызовом, по одному на вхождение."""
    code = COMMENT.sub("", text)
    return [code.count("\n", 0, match.start()) + 1 for match in CALL.finditer(code)]


def is_docker(node):
    return isinstance(node, ast.Constant) and isinstance(node.value, str) and os.path.basename(node.value) == "docker"


def is_command(elements):
    """Список доводов, где docker — команда: за ним подкоманда, флаг или не литерал. Перечень слов — нет."""
    for at, node in enumerate(elements):
        if is_docker(node):
            after = elements[at + 1] if at + 1 < len(elements) else None
            if not isinstance(after, ast.Constant):
                return at == 0 or after is not None
            return str(after.value) in SUBCOMMANDS or str(after.value).startswith("-")
    return False


def python_places(text):
    """Номера строк с вызовом, строка считается один раз."""
    tree = ast.parse(text)
    docstrings = {id(node.body[0].value) for node in ast.walk(tree)
                  if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef))
                  and node.body and isinstance(node.body[0], ast.Expr)}
    places = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.List, ast.Tuple)):
            found = is_command(node.elts)
        elif isinstance(node, ast.Call):
            name = getattr(node.func, "attr", None) or getattr(node.func, "id", "")
            found = bool(RUNNERS.search(name) and node.args and is_docker(node.args[0]))
        elif isinstance(node, ast.BoolOp):
            found = any(map(is_docker, node.values))
        elif isinstance(node, ast.Assign):
            found = is_docker(node.value)
        elif isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in docstrings:
            found = bool(CALL.search(COMMENT.sub("", node.value)))
        else:
            continue
        if found:
            places.add(node.lineno)
    return sorted(places)


def is_shell(path):
    if path.suffix:
        return path.suffix == ".sh"
    with open(path, "rb") as fh:
        first = fh.readline(80)
    return first.startswith(b"#!") and b"sh" in first


def places_in(path):
    if path.suffix != ".py" and not is_shell(path):
        return []
    text = path.read_text(encoding="utf-8", errors="replace")
    if "docker" not in text:     # разбор всего харнеса стоил бы минуты
        return []
    return python_places(text) if path.suffix == ".py" else shell_places(text)


def direct_calls(root):
    """{путь: номера строк} по всем сценариям харнеса."""
    found = {}
    for tree in TREES:
        for folder, folders, names in os.walk(root / tree):
            folders[:] = [name for name in folders if name not in ("node_modules", "__pycache__")]
            for name in names:
                path = Path(folder, name)
                relative = path.relative_to(root).as_posix()
                if NOT_CALLERS.search(relative) or not path.is_file():
                    continue
                places = places_in(path)
                if places:
                    found[relative] = places
    return found


class ManifestUnreadable(Exception):
    """Опись есть, но не читается: чей файл, не сказать, и судить копию как дерево строителя нельзя."""


def laid_files(root):
    """Пути описи раскладки или None — описи нет, это дерево строителя."""
    try:
        manifest = layout_manifest.parse_bytes((root / layout_manifest.MANIFEST_NAME).read_bytes())
    except FileNotFoundError:
        return None
    except OSError as error:
        raise ManifestUnreadable(error.strerror) from None
    if isinstance(manifest, layout_manifest.ManifestBroken):
        raise ManifestUnreadable(manifest.reason)
    return set(manifest.body)


def judge(found, allowed, laid):
    """Красные строки. У копии (laid — опись) свой сценарий не судится, а отметку опускает только строитель."""
    red = []
    for path in sorted(found.keys() | allowed.keys()):
        places, mark = found.get(path, []), allowed.get(path, 0)
        if len(places) > mark and (laid is None or path in laid):
            red.append(f"{path}: прямых вызовов docker {len(places)}, отметка {mark} — строки "
                       f"{', '.join(map(str, places))}; новый зови через {ROAD} (python — docker_road.py)")
        elif len(places) < mark and laid is None:
            red.append(f"{path}: прямых вызовов docker {len(places)}, отметка {mark} — опусти её в {BASELINE}")
    return red


def main():
    found = direct_calls(ROOT)
    if "--список" in sys.argv[1:]:
        for path, places in sorted(found.items()):
            print(f"  {path}: {len(places)}")
        return 0
    if not found:
        print("[дорога к docker] КРАСНЫЙ: не найдено ни одного вызова — разбор ослеп")
        return 1
    allowed = yaml.safe_load((ROOT / BASELINE).read_text(encoding="utf-8"))["мест_по_файлам"]
    try:
        red = judge(found, allowed, laid_files(ROOT))
    except ManifestUnreadable as error:
        print(f"[дорога к docker] ОТКАЗ: опись раскладки {layout_manifest.MANIFEST_NAME} не разобрана ({error}) — "
              "вызовы не судились")
        return 1
    for line in red:
        print(f"[дорога к docker] КРАСНЫЙ: {line}")
    if red:
        return 1
    print(f"[дорога к docker] чисто: прямых вызовов {sum(map(len, found.values()))} в {len(found)} файлах, новых нет")
    return 0


if __name__ == "__main__":
    sys.exit(main())
