#!/usr/bin/env python3
"""Сборщик личности: системный промпт класса запуска (спека личности и политики §4.3).

    self-prompt.py --класс <класс> --в <файл>
    self-prompt.py --карточки --в <каталог>     собрать карточки помощников
    self-prompt.py --карточки --проверить       сверить каталог карточек со сборкой
    self-prompt.py --selftest

Наборы текста и классы — в harness/config/launch-policy.yaml. Слой 1 читается
из эталона (SELF_ETALON_DIR, по умолчанию /etc/harness/self): его держит дверь
согласия, а не копия харнеса. Слой 2 (instance.yaml, документы копии) — всегда
из дерева. Набор «текст» — строка самой политики; набор с «нет» при отсутствии
файла даёт эту строку вместо отказа. Набор с «без_комментариев» — данные YAML без
комментариев: потолок судит их.

Коды: 0 — собрано из эталона; 3 — эталона нет, слой 1 взят из дерева (файл
собран); 1 — отказ (файл НЕ создаётся, причина в stderr).

Карточка помощника = шапка из политики (раздел «карточки») + собранный текст класса
+ последняя строка «отпечаток: <метка сборки>»: системный промпт помощника — её тело.
Сверка карточек читает каталог SELF_CARDS_DIR (по умолчанию .claude/agents дерева) и
ничего в нём не чинит.

Двери (для проб): SELF_ETALON_DIR, SELF_TREE_DIR (корень дерева), LAUNCH_POLICY,
SELF_CARDS_DIR.
"""
import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

import yaml

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE / "lib"))
import broken_yaml  # noqa: E402
import config  # noqa: E402
import live_config  # noqa: E402
from token_estimate import tokens  # noqa: E402
from roots import project_root  # noqa: E402

OK, REFUSED, DEGRADED = 0, 1, 3
SELF_PREFIX = "harness/self/"
DEFAULT_ETALON = config.корень_машины() + "/self"


class Refusal(Exception):
    """Отказ сборки: сообщение уходит в stderr, файл не создаётся."""


def load_policy(path: Path) -> dict:
    try:
        policy = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as err:
        raise Refusal(f"политика запуска {path} не прочитана: {err}")
    if not isinstance(policy, dict) or not policy.get("классы") or not policy.get("наборы"):
        raise Refusal(f"в политике {path} нет разделов «классы» и «наборы»")
    return policy


def with_memory_dir(text: str) -> str:
    """Каталог памяти у каждой копии свой (MEMORY_DIR_NAME): документы копии
    (направление, стратегия) политика называет через него."""
    memory = config.конфиг(config.путь_harness_conf()).get("MEMORY_DIR_NAME") or "память"
    return text.replace("${MEMORY_DIR_NAME}", memory.strip())


def source_path(spec: dict, etalon: Path, tree: Path, etalon_present: bool) -> Path:
    rel = with_memory_dir(spec["из"])
    if spec.get("слой") == 1 and etalon_present:
        # Эталон хранит harness/self/<x> как <эталон>/<x>.
        return etalon / rel.removeprefix(SELF_PREFIX)
    return live_config.own_place(tree / rel)


# Значение-блок (| или >) после «ключ:» или «- »: его строки — данные целиком.
BLOCK_SCALAR = re.compile(r"(?:^|[:-]\s)\s*[|>][-+0-9]*$")


def yaml_line_data(line: str) -> str:
    """Строка YAML без хвостового комментария. Комментарий в YAML — «#» после
    пробела и только вне кавычек: «#» внутри "…" и '…' — данные."""
    quote, prev, i = None, " ", 0
    while i < len(line):
        ch = line[i]
        if quote == '"' and ch == "\\":
            i += 2
            continue
        if quote:
            quote = None if ch == quote else quote
        elif ch in "\"'" and prev in " \t[{,:-":
            quote = ch
        elif ch == "#" and prev in " \t":
            return line[:i].rstrip()
        prev, i = ch, i + 1
    return line.rstrip()


def yaml_without_comments(text: str, name: str) -> str:
    """Данные YAML без комментариев. Комментарий — пояснение человеку, а потолок
    набора судит то, что нужно модели: иначе пояснения съедают место полей
    (instance.yaml копии sample-11 встал на 908 при потолке 900)."""
    out, block_indent = [], None
    for line in text.splitlines():
        indent = len(line) - len(line.lstrip(" "))
        if block_indent is not None and (not line.strip() or indent > block_indent):
            out.append(line)
            continue
        block_indent = None
        if line.lstrip().startswith("#"):
            continue
        data = yaml_line_data(line)
        if BLOCK_SCALAR.search(data):
            block_indent = indent
        out.append(data)
    stripped = "\n".join(out).strip("\n") + "\n"
    # Разбор строк — не полный YAML: расхождение данных — отказ, а не тихая порча личности.
    try:
        same = yaml.safe_load(stripped) == yaml.safe_load(text)
    except yaml.YAMLError as err:
        raise Refusal(f"набор {name}: YAML не разобран: {err}")
    if not same:
        raise Refusal(f"набор {name}: без комментариев данные YAML изменились — поправь файл")
    return stripped


def cut(text: str, spec: dict, name: str) -> str:
    if spec.get("без_комментариев"):
        text = yaml_without_comments(text, name)
    if "поля" in spec:
        try:
            data = json.loads(text)
            return json.dumps({k: data[k] for k in spec["поля"]}, ensure_ascii=False, indent=2) + "\n"
        except (ValueError, KeyError, TypeError) as err:
            raise Refusal(f"набор {name}: поля {spec['поля']} не выбраны: {err!r}")
    if "раздел" in spec:
        m = re.search(rf"^## {re.escape(spec['раздел'])}\n.*?(?=^## |\Z)", text, re.S | re.M)
        if not m:
            raise Refusal(f"набор {name}: нет раздела «{spec['раздел']}»")
        return m.group(0)
    return text


def piece_of(name: str, spec: dict, etalon: Path, tree: Path, etalon_present: bool) -> str:
    if "текст" in spec:
        return spec["текст"].rstrip("\n") + "\n"
    path = source_path(spec, etalon, tree, etalon_present)
    if "нет" in spec and not path.exists():
        # Документа копии ещё нет (новая установка): модель узнаёт об этом и
        # стартует, а не встаёт кодом 79 носителя.
        return with_memory_dir(spec["нет"]).rstrip("\n") + "\n"
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as err:
        raise Refusal(f"набор {name}: источник {path} не прочитан: {err}")
    place = broken_yaml.broken_place(text) if spec.get("без_комментариев") else None
    if place:
        raise Refusal(f"набор {name}: {path} не разбирается, {place}; instance.yaml чинит дверь: "
                      "scripts/self-set.py <поле> <его же значение>")
    piece = cut(text, spec, name)
    cost = tokens(piece)
    if "потолок" in spec and cost > spec["потолок"]:
        raise Refusal(f"набор {name}: {cost} токенов выше потолка {spec['потолок']}")
    return piece if piece.endswith("\n") else piece + "\n"


PASSPORT_KEYS = ("PROJECT_DIR", "AGENT_USER", "PROJECT_NAME")


def expand_passport(body: str) -> str:
    """Слой 1 обезличен (${PROJECT_DIR}): модель получает значения этой установки."""
    values = config.конфиг()
    for key in PASSPORT_KEYS:
        if values.get(key):
            body = body.replace("${" + key + "}", values[key].strip())
    return body


def build(cls: str, policy: dict, etalon: Path, tree: Path) -> tuple:
    classes = policy["классы"]
    if cls not in classes:
        raise Refusal(f"неизвестный класс «{cls}»; известны: {', '.join(classes)}")
    etalon_present = etalon.is_dir()
    pieces = []
    for name in classes[cls]:
        if name not in policy["наборы"]:
            raise Refusal(f"класс {cls}: набора «{name}» нет в политике")
        pieces.append(piece_of(name, policy["наборы"][name], etalon, tree, etalon_present))
    body = expand_passport("\n".join(pieces))
    tail = hashlib.sha256(body.encode("utf-8")).hexdigest()[:6]
    return f"Метка сборки: {cls}-{tail}\n{body}", etalon_present


def card_texts(policy: dict, etalon: Path, tree: Path) -> tuple:
    """({тип: текст карточки}, эталон был). Все карточки собираются до первой записи:
    отказ любого класса не оставляет половину карточек новой, половину старой."""
    cards, present = {}, True
    for name, spec in (policy.get("карточки") or {}).items():
        text, present = build(spec["класс"], policy, etalon, tree)
        label, _, body = text.partition("\n")
        stamp = label.removeprefix("Метка сборки: ")
        cards[name] = f"---\n{spec['шапка']}\n---\n\n{body.strip(chr(10))}\n\nотпечаток: {stamp}\n"
    if not cards:
        raise Refusal("в политике нет раздела «карточки»")
    return cards, present


def stale_cards(cards: dict, folder: Path) -> list:
    """Имена карточек каталога, не равных сборке (нет файла, правка руками, чужой отпечаток)."""
    stale = []
    for name, text in cards.items():
        try:
            same = (folder / f"{name}.md").read_text(encoding="utf-8") == text
        except (OSError, UnicodeDecodeError):
            same = False
        if not same:
            stale.append(name)
    return stale


def write_atomic(target: Path, text: str) -> None:
    # Временный файл в каталоге цели: rename в пределах одной файловой системы
    # атомарен, параллельный читатель видит старый файл целиком или новый целиком.
    try:
        fd, tmp = tempfile.mkstemp(dir=target.parent, prefix=f".{target.name}.")
    except OSError as err:
        raise Refusal(f"каталог цели {target.parent} недоступен: {err}")
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(text.encode("utf-8"))
        os.chmod(tmp, 0o644)
        os.replace(tmp, target)
    except OSError as err:
        Path(tmp).unlink(missing_ok=True)
        raise Refusal(f"файл {target} не записан: {err}")


def run_cards(args, policy: dict, etalon: Path, tree: Path) -> int:
    cards, etalon_present = card_texts(policy, etalon, tree)
    if args.verify:
        folder = Path(os.environ.get("SELF_CARDS_DIR") or tree / ".claude" / "agents")
        stale = stale_cards(cards, folder)
        for name in stale:
            print(f"self-prompt: карточка {name} не равна сборке: пересобери "
                  f"(self-prompt.py --карточки --в {folder})", file=sys.stderr)
        return REFUSED if stale else OK
    Path(args.out).mkdir(parents=True, exist_ok=True)
    for name in stale_cards(cards, Path(args.out)):
        write_atomic(Path(args.out) / f"{name}.md", cards[name])
    return OK if etalon_present else DEGRADED


def main(argv: list) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--класс", dest="cls")
    parser.add_argument("--в", dest="out")
    parser.add_argument("--карточки", dest="cards", action="store_true")
    parser.add_argument("--проверить", dest="verify", action="store_true")
    parser.add_argument("--selftest", action="store_true")
    args = parser.parse_args(argv)
    if args.selftest:
        return subprocess.run([sys.executable, str(HERE / "test_self_prompt.py")]).returncode
    if args.cards:
        if not args.verify and not args.out:
            parser.error("нужны --в <каталог> или --проверить")
    elif not args.cls or not args.out:
        parser.error("нужны --класс и --в")
    etalon = Path(os.environ.get("SELF_ETALON_DIR") or DEFAULT_ETALON)
    tree = Path(os.environ.get("SELF_TREE_DIR") or project_root(HERE.parent))
    policy_path = Path(os.environ.get("LAUNCH_POLICY") or tree / "harness" / "config" / "launch-policy.yaml")
    try:
        if args.cards:
            return run_cards(args, load_policy(policy_path), etalon, tree)
        text, etalon_present = build(args.cls, load_policy(policy_path), etalon, tree)
        write_atomic(Path(args.out), text)
    except Refusal as err:
        print(f"self-prompt: отказ: {err}", file=sys.stderr)
        return REFUSED
    return OK if etalon_present else DEGRADED


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
