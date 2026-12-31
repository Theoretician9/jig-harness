#!/usr/bin/env python3
"""Досылка ключей в живые YAML-настройки при раскладке (Г3б).

Раскладка не затирает pipeline.yaml, queue.yaml и прочие живые файлы, но новый
код ждёт новых ключей. Судья «правил ли владелец файл» — история пакета в git:
если blob живого файла когда-либо лежал в пакете, владелец его не менял и
файл заменяется пакетным. Правленый файл получает недостающие ключи текстом
пакета: верхние — в конец, вложенные — на своё место в разделе. Значения,
комментарии и порядок владельца целы. Ключ, который был в истории живого файла
в git проекта и пропал, убран владельцем: он называется, но не возвращается.
Снятый откатом (файл вернулся к своей прежней версии или коммит — откат) таким
не считается: иначе следующее обновление оставило бы копию без ключа навсегда.
Вернувшийся к прежней версии мог вычеркнуть и владелец — возврат назван в итоге.
Вложенный ключ раздела, записанного в одну строку, только называется.

Файл записей (records=True) не пишется никогда: его ведёт живой механизм, а
прошлые пакетные версии несли записи установки (И-1).

CLI: live_settings.py <пакетный> <живой> [--записи] — печатает строки итога.
"""
import copy
import hashlib
import importlib.util
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))
import config  # noqa: E402

SCRIPTS = Path(__file__).resolve().parent.parent
PUBLIC_BUILD = SCRIPTS.parent / "harness" / "config" / "public-build.yaml"

# libyaml: шесть живых настроек читаются на каждой раскладке, записи живой проверки — сотни КБ.
LOADER = getattr(yaml, "CSafeLoader", yaml.SafeLoader)


def versions(path: Path) -> list:
    """[(blob, тема коммита)] файла в его git, новые первыми; не git или git упал — пусто."""
    try:
        done = subprocess.run(
            ["git", "-C", str(path.parent), "log", "--format=%x00%s", "--raw", "--no-abbrev",
             "--", path.name],
            capture_output=True, text=True, check=True)
    except (OSError, subprocess.CalledProcessError):
        return []
    found = []
    for commit in done.stdout.split("\0")[1:]:
        subject, *lines = commit.splitlines()
        for line in lines:
            fields = line.split("\t")[0].split()
            if line.startswith(":") and len(fields) >= 4 and set(fields[3]) != {"0"}:
                found.append((fields[3], subject))
    return found


def package_blobs(package: Path) -> set:
    """Blob'ы всех версий файла в git пакета."""
    return {blob for blob, _ in versions(package)}


def blob_of(data: bytes) -> str:
    return hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()


def key_spans(text: str, mapping: yaml.MappingNode) -> dict:
    """Ключ блочного словаря → (первая, за последней) строки: комментарии над ключом, ключ, тело."""
    lines = text.split("\n")
    column = mapping.start_mark.column
    starts = []
    for key, _ in mapping.value:
        index = key.start_mark.line
        while index > 0 and lines[index - 1].startswith(" " * column + "#"):
            index -= 1
        starts.append(index)
    at_end = mapping.end_mark.index >= len(text)
    ends = starts[1:] + [len(lines) if at_end else mapping.end_mark.line]
    spans = {}
    for (key, _), start, end in zip(mapping.value, starts, ends):
        # Комментарий левее раздела стоит уже над следующим разделом.
        while end > start and (not lines[end - 1].strip() or (
                lines[end - 1].lstrip().startswith("#") and not lines[end - 1].startswith(" " * column))):
            end -= 1
        spans[key.value] = (start, end)
    return spans


def section(text: str, path: tuple) -> yaml.MappingNode:
    """Узел раздела по пути; ValueError, если его нет или он записан в одну строку."""
    node = yaml.compose(text)
    for name in (*path, None):
        if not isinstance(node, yaml.MappingNode) or node.flow_style:
            raise ValueError("раздел не блочный словарь" if path else "верхний уровень не блочный словарь")
        if name is None:
            return node
        node = next((value for key, value in node.value if key.value == str(name)), None)


def key_block(text: str, path: tuple) -> list:
    """Строки ключа вместе с комментариями над ним."""
    spans = key_spans(text, section(text, path[:-1]))
    if str(path[-1]) not in spans:
        raise ValueError(f"ключ {dotted(path)} в тексте не найден")
    start, end = spans[str(path[-1])]
    return text.split("\n")[start:end]


def dotted(path: tuple) -> str:
    return ".".join(map(str, path))


def missing_paths(source: dict, receiver: dict, prefix: tuple = ()) -> list:
    """Пути ключей, что есть в источнике и нет в получателе; списки не разбираются."""
    paths = []
    for key, value in source.items():
        if key not in receiver:
            paths.append((*prefix, key))
        elif isinstance(value, dict) and receiver[key] is None:
            paths += [(*prefix, key, name) for name in value]
        elif isinstance(value, dict) and isinstance(receiver[key], dict):
            paths += missing_paths(value, receiver[key], (*prefix, key))
    return paths


def holds(data, path: tuple) -> bool:
    for name in path:
        if not isinstance(data, dict) or name not in data:
            return False
        data = data[name]
    return True


def with_nested(text: str, source_text: str, path: tuple) -> str:
    """Вложенный ключ источника встаёт за тем же соседом, что и там; соседа нет — в конец раздела."""
    block = key_block(source_text, path)
    source, receiver = section(source_text, path[:-1]), section(text, path[:-1])
    spans = key_spans(text, receiver)
    names = [key.value for key, _ in source.value]
    before = [name for name in names[:names.index(str(path[-1]))] if name in spans]
    _, place = spans[before[-1]] if before else max(spans.values())
    old, new = " " * source.start_mark.column, " " * receiver.start_mark.column
    lines = text.split("\n")
    lines[place:place] = [new + line.removeprefix(old) if line.strip() else line for line in block]
    return "\n".join(lines)


def with_top(text: str, source_text: str, path: tuple) -> str:
    section(text, ())
    return text.rstrip("\n") + "\n\n" + "\n".join(key_block(source_text, path)) + "\n"


def with_keys(text: str, source_text: str, paths: list) -> tuple:
    """(текст с дописанными ключами, дописанные пути, {недописанный путь: причина}).

    Каждая вставка читается заново: меняется ровно один ключ, иначе она отменяется."""
    source = yaml.load(source_text, Loader=LOADER)
    added, refused = [], {}
    for path in paths:
        try:
            section(text, path[:-1])
            expected = yaml.load(text, Loader=LOADER) or {}
            value, place = source, expected
            for name in path[:-1]:
                value, place = value[name], place[name]
            place[path[-1]] = copy.deepcopy(value[path[-1]])
            candidate = (with_nested if path[1:] else with_top)(text, source_text, path)
            if yaml.load(candidate, Loader=LOADER) != expected:
                raise ValueError("вставка меняет другие значения")
        except yaml.YAMLError as error:
            refused[path] = f"вставка не читается как YAML ({type(error).__name__})"
        except ValueError as error:
            refused[path] = str(error)
        else:
            text = candidate
            added.append(path)
    return text, added, refused


def appended_from(before: str, after: str, release: str) -> bool:
    """`after` — ровно то, что досылка этого выпуска делает из `before`: чужая строка рядом с
    дописанным ключом — уже правка владельца, даже если прежние строки целы."""
    try:
        old, new, source = (yaml.load(text, Loader=LOADER) for text in (before, after, release))
    except yaml.YAMLError:
        return False
    if not all(isinstance(data, dict) for data in (old, new, source)):
        return False
    added = [path for path in missing_paths(source, old) if holds(new, path)]
    return bool(added) and with_keys(before, release, added)[0] == after


def load_judge():
    """Замок публичной сборки, чьими образцами судится ключ хозяина; None — рядом его нет.

    Грузится при старте и виден среди модулей: очередь слияния зовёт досылку уже после сдвига
    master, и судья, пропавший или сменившийся на диске, рвал бы её до переноса в пакет."""
    path = SCRIPTS / "check-public-clean.py"
    if not path.is_file():
        return None
    spec = importlib.util.spec_from_file_location("live_settings_judge", path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def declared_keys() -> dict:
    """Ключи живых настроек, объявленные для пакета, с их значениями; данных нет — пусто."""
    try:
        data = yaml.load(PUBLIC_BUILD.read_text(encoding="utf-8"), Loader=LOADER)
    except OSError:
        return {}
    except yaml.YAMLError as error:
        print(f"{PUBLIC_BUILD.name} не читается ({type(error).__name__}): в пакет ключи не едут", file=sys.stderr)
        return {}
    return data.get("ключи_живых_настроек") or {}


JUDGE = load_judge()
DECLARED = declared_keys()


def declared_in(source: dict, declared: dict) -> dict:
    """Объявленное, что хозяин у себя завёл; значения — объявленные, не его."""
    found = {}
    for key, value in declared.items():
        if key not in source:
            continue
        if isinstance(value, dict) and isinstance(source[key], dict):
            value = declared_in(source[key], value)
            if not value:
                continue
        found[key] = value
    return found


def value_at(data: dict, path: tuple):
    for name in path:
        data = data[name]
    return data


def owner_names():
    """Регулярка имён и адресов хозяина; None — судить нечем: нет судьи, паспорта или ответа git."""
    if JUDGE is None:
        return None
    passport = {**config.из_файла(config.путь_install_conf()), **config.из_файла(config.путь_harness_conf())}
    if not JUDGE.паспорт_прочитан(passport) or not passport.get("PROJECT_DIR"):
        return None
    try:
        samples = JUDGE.образцы(passport, config.katalog_paketa(), Path(passport["PROJECT_DIR"]))
    except (JUDGE.ОтказGit, OSError):
        samples = None
    return samples and JUDGE.шаблон_слов(samples)


def refusal(block: str, names) -> str:
    """Почему объявленный ключ нельзя нести в пакет; пусто — можно."""
    if names is None:
        return "имён хозяина не узнать, судить нечем"
    if names.search(block):
        return "имя или адрес хозяина"
    with tempfile.TemporaryDirectory(prefix="live-keys-") as folder:
        Path(folder, "block.yaml").write_text(block + "\n", encoding="utf-8")
        judged = subprocess.run(["bash", str(SCRIPTS / "check-secrets.sh"), folder], capture_output=True)
    return "" if judged.returncode == 0 else "суд секретов не пропустил"


def keys_appended(receiver_text: str, source_text: str) -> tuple:
    """(текст получателя с дописанными ключами источника, их имена через точку).

    Обратный ход раскладки: очередь слияния доносит в ПАКЕТНУЮ версию живой
    настройки ключи, которые хозяин завёл у себя, — иначе раскладка не донесёт
    их копиям, а код пакета их читает. Пакет публичный, поэтому едет только
    объявленное в public-build.yaml, объявленным значением и без комментариев:
    по виду числа или имени ключа личное не узнать. Значения получателя не
    трогаются. Прочее остаётся у хозяина: ключ и причина — в stderr, значение — никогда."""
    receiver = yaml.load(receiver_text, Loader=LOADER) or {}
    source = yaml.load(source_text, Loader=LOADER) or {}
    if not missing_paths(source, receiver):
        return receiver_text, []
    wanted = declared_in(source, DECLARED)
    names = owner_names()
    refused, clean = {}, []
    # Соседи хозяина нужны источнику вставки: по ним ключ встаёт на своё место.
    placed = copy.deepcopy(source)
    for path in missing_paths(wanted, receiver):
        value = value_at(wanted, path)
        value_at(placed, path[:-1])[path[-1]] = value
        reason = refusal(yaml.safe_dump({path[-1]: value}, allow_unicode=True, sort_keys=False), names)
        if reason:
            refused[path] = reason
        else:
            clean.append(path)
    text, added, failed = with_keys(
        receiver_text, yaml.safe_dump(placed, allow_unicode=True, sort_keys=False), clean)
    refused.update(failed)
    for path in missing_paths(source, yaml.load(text, Loader=LOADER) or {}):
        refused.setdefault(path, f"не объявлен в {PUBLIC_BUILD.name}, раздел ключи_живых_настроек")
    for path, reason in refused.items():
        print(f"ключ хозяина {dotted(path)} в пакет не дописан: {reason}", file=sys.stderr)
    return text, [dotted(path) for path in added]


# Темы, которые пишет машина: коммит отката укладки (updater_layout_commit.py, finish-rollback.py)
# и git revert. Своё «Откат …» владельца — его решение, а не откат обновления.
ROLLBACK_SUBJECT = re.compile(r"Откат укладки \S+ → \S+\Z|Revert \"")


def removed_by_owner(live: Path, history: list, paths: list) -> tuple:
    """(убранные владельцем, убранные возвратом файла к своей прежней версии) пути.

    Второе — откат без своего коммита либо владелец, вычеркнувший ровно дописанное: не отличить.
    Снятое машинным откатом не попадает никуда."""
    states = [*reversed(history), (blob_of(live.read_bytes()), "")]
    removed, unsure, before, seen = set(), set(), None, set()
    for blob, subject in states:
        if blob == states[-1][0]:
            data = yaml.load(live.read_bytes(), Loader=LOADER)
        else:
            done = subprocess.run(["git", "-C", str(live.parent), "cat-file", "blob", blob], capture_output=True)
            try:
                data = yaml.load(done.stdout, Loader=LOADER)
            except yaml.YAMLError:
                continue
        for path in paths:
            if holds(data, path):
                removed.discard(path)
                unsure.discard(path)
            elif holds(before, path) and not ROLLBACK_SUBJECT.match(subject):
                (unsure if blob in seen else removed).add(path)
        before = data
        seen.add(blob)
    return removed, unsure


def write_atomically(path: Path, data: bytes) -> None:
    tmp = path.with_name(path.name + ".layout-tmp")
    try:
        tmp.write_bytes(data)
        shutil.copymode(path, tmp)
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def settle(live: Path, package: Path, known_blobs: set, records: bool = False) -> list:
    """Сверяет живой файл с пакетным; возвращает строки итога."""
    name = live.name
    head = f"  {name} — "
    live_bytes, package_bytes = live.read_bytes(), package.read_bytes()
    if live_bytes == package_bytes:
        return [head + ("записи установки, ключей хватает" if records else "совпадает с пакетом")]
    if not records and blob_of(live_bytes) in known_blobs:
        write_atomically(live, package_bytes)
        return [head + "заменён (не правился)"]
    try:
        live_data = yaml.load(live_bytes, Loader=LOADER)
        package_data = yaml.load(package_bytes, Loader=LOADER)
    except yaml.YAMLError as error:
        return [head + f"не тронут: не читается YAML ({type(error).__name__})"]
    if not isinstance(live_data, dict) or not isinstance(package_data, dict):
        return [head + "не тронут: верхний уровень не словарь"]
    missing = missing_paths(package_data, live_data)
    if records:
        top = [path for path in missing if not path[1:]]
        lines = [head + "записи установки, не пишу; " + (
            f"верхних ключей нет: {names_of(top)}" if top else "ключей хватает")]
        nested = [path for path in missing if path[1:]]
        return lines + ([head + f"вложенные без ключа: {names_of(nested)}"] if nested else [])
    if not missing:
        return [head + "своё, недостающих ключей нет"]
    history = versions(live)
    removed, unsure = removed_by_owner(live, history, missing)
    text, added, refused = with_keys(live_bytes.decode("utf-8"), package_bytes.decode("utf-8"),
                                     [path for path in missing if path not in removed])
    lines = []
    if added:
        write_atomically(live, text.encode("utf-8"))
        lines.append(head + f"дописано ключей {len(added)}: {names_of(added)}"
                     + ("" if history else " (истории файла в git нет: убранный ключ от нового не отличить)"))
        returned = [path for path in added if path in unsure]
        if returned:
            lines.append(head + f"убирали раньше, вернул: {names_of(returned)} (файл совпал с прежней версией, "
                         "так выглядит и откат); чтобы не возвращался — вычеркните вместе с любой другой правкой файла")
    if removed:
        lines.append(head + f"убраны раньше, не возвращаю: {names_of([p for p in missing if p in removed])}")
    top = [path for path in refused if not path[1:]]
    nested = [path for path in refused if path[1:]]
    if top:
        lines.append(head + ("" if added else "не тронут: ") + f"{refused[top[0]]}, недостаёт: {names_of(top)}")
    if nested:
        lines.append(head + f"вложенные без ключа: {names_of(nested)} ({refused[nested[0]]})")
    return lines


def names_of(paths: list) -> str:
    return ", ".join(map(dotted, paths))


def main(argv: list) -> int:
    args = [a for a in argv if a != "--записи"]
    if len(args) != 2:
        print("usage: live_settings.py <пакетный> <живой> [--записи]", file=sys.stderr)
        return 2
    package, live = Path(args[0]), Path(args[1])
    for line in settle(live, package, package_blobs(package), records="--записи" in argv):
        print(line)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
