#!/usr/bin/env python3
"""Гейт коммита: долг кода не растёт.

Судит только изменённые файлы кода, индекс против HEAD: длину файла и функции — против
отметки с запасом, новые копии служебных функций, новые русские имена функций, новые места,
где данные проекта ищут от своего места (own_place.py).
Отметки (docs/code-debt.yaml) гейт опускает сам и кладёт в тот же коммит.

    check-code-debt.py [--stage]     --stage — отметки можно положить в коммит
"""
import os
import re
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "lib"))
from code_debt import (  # noqa: E402
    HARNESS_PATHS, MARKS, Limits, dump_marks, functions, lowered, measured, parse_marks, sizes)
import layout_manifest  # noqa: E402
from own_place import own_places  # noqa: E402
from stand import git, git_run  # noqa: E402

STAND = "scripts/lib/stand.py (git, git_run, git_with)"
SHARED = {
    "say": "scripts/lib/say.sh",
    "yes_no": "scripts/lib/test_helpers.sh",
    "wait_for": "scripts/lib/test_helpers.sh",
    "pane_cmd": "scripts/lib/pane.sh",
    **dict.fromkeys(("git", "_git", "гит", "_гит", "git_out", "git_run", "run_git"), STAND),
}
CYRILLIC = re.compile(r"[А-Яа-яЁё]")


class Change:
    """Файл кода до и после. returned — отметки того коммита, где это содержимое уже лежало; None — не возврат.
    laid — содержимое HEAD положило обновление копии."""

    def __init__(self, old_path, old_text, new_path, new_text, new_blob, laid):
        self.old_path, self.new_path, self.new_blob = old_path, new_path, new_blob
        self.returned, self.laid = None, laid
        self.old_functions = functions(old_path, old_text)
        self.new_functions = functions(new_path, new_text)
        self.old = sizes(old_path, old_text, self.old_functions)
        self.new = sizes(new_path, new_text, self.new_functions)
        self.new_places = own_places(new_path, new_text)
        self.old_places = own_places(old_path, old_text) if self.new_places else []    # сравнивать не с чем

    def key_before(self, key):
        return self.old_path + key[len(self.new_path):]


def blobs(ids):
    """{id: текст} одним вызовом git."""
    ids = sorted({i for i in ids if set(i) != {"0"}})
    raw = git_run(None, "cat-file", "--batch", input="\n".join(ids) + "\n", text=False).stdout if ids else b""
    result, at = {}, 0
    for blob in ids:
        head_end = raw.index(b"\n", at)
        size = int(raw[at:head_end].split()[2])
        result[blob] = raw[head_end + 1:head_end + 1 + size].decode("utf-8", "replace")
        at = head_end + size + 2
    return result


def laid_blobs():
    """{путь: содержимое} из описи раскладки, она лежит в главном дереве проекта; None — описи нет."""
    common = Path(git(None, "rev-parse", "--path-format=absolute", "--git-common-dir"))
    try:
        manifest = layout_manifest.parse_bytes((common.parent / layout_manifest.MANIFEST_NAME).read_bytes())
    except OSError:
        return None
    if isinstance(manifest, layout_manifest.ManifestBroken):
        return None
    return {path: blob for path, (blob, _) in manifest.body.items()}


def read_changes(is_code):
    fields = git(None, "diff", "--cached", "--raw", "-z", "-M", "--no-abbrev", "HEAD", strip=False).split("\0")
    rows, at = [], 0
    while fields[at].startswith(":"):
        _, _, old, new, status = fields[at].split(" ")
        renamed = status[0] in "RC"
        first, last = fields[at + 1], fields[at + 1 + renamed]
        at += 2 + renamed
        if is_code(first) or is_code(last):
            rows.append((first, old, last, new))
    texts = blobs(blob for _, old, _, new in rows for blob in (old, new))
    laid = laid_blobs()      # без описи (коробка runner) укладку от роста не отличить: верим длине HEAD
    return [Change(first, texts.get(old, ""), last, texts.get(new, ""), new, laid is None or laid.get(first) == old)
            for first, old, last, new in rows]


def index_files(is_code):
    """[(путь, текст)] файлов кода индекса."""
    rows = [row.split("\t") for row in git(None, "ls-files", "-s", "-z", strip=False).split("\0") if row]
    ids = {path: meta.split()[1] for meta, path in rows if is_code(path)}
    texts = blobs(ids.values())
    return [(path, texts[blob]) for path, blob in ids.items()]


def blob_text(name):
    done = git_run(None, "cat-file", "blob", name, check=False)
    return done.stdout if done.returncode == 0 else None


def generated(paths):
    """Собранные и чужие файлы — по пометке .gitattributes в индексе."""
    if not paths:
        return set()
    fields = git(None, "check-attr", "--cached", "-z", "--stdin", "linguist-generated", "linguist-vendored",
                 input="\0".join(paths) + "\0", strip=False).split("\0")
    return {path for path, value in zip(fields[::3], fields[2::3]) if value in ("set", "true")}


# ── Правила ─────────────────────────────────────────────────────────────────

def judge_sizes(changes, marks, limits):
    """(нарушения, отметки после коммита). Функция сравнивается с собой в том же файле; переехавшая —
    с функцией того же имени, которой в прежнем файле не стало, и каждая такая покрывает одну новую."""
    debts, left = {}, {}
    for change in changes:
        for key, before in change.old.items():
            if key in marks or before > limits.of(key):
                mark = marks.get(key, before)
                # Длину решил пакет. Ветку после rebase на выросший master очередь судит по отметке master.
                if change.laid and before > mark + limits.reserve(mark):
                    mark = before
                debts[key] = (lowered(mark, before, key, limits), before)
                name = key[len(change.old_path):]
                if name and change.new_path + name not in change.new:
                    left.setdefault(name, []).append(debts[key])
    touched = {path for change in changes for path in (change.old_path, change.new_path)}
    after = {key: mark for key, mark in marks.items() if key.split("::")[0] not in touched}
    found = []
    for change in changes:
        for key, now in change.new.items():
            if change.returned is not None:
                if now > limits.of(key):
                    after[key] = change.returned.get(key, now)
                continue
            donors = left.get(key[len(change.new_path):]) or []
            debt = debts.get(change.key_before(key))
            if debt is None and key not in change.old and now > limits.of(key) and donors:
                debt = donors.pop(donors.index(max(donors)))
            mark, before = debt or (0, 0)
            allowed = max(limits.of(key), before, mark + limits.reserve(mark) if mark else 0)
            if now > allowed:
                found.append((key, now, allowed, mark, change.old.get(change.key_before(key), 0)))
            keep = lowered(mark or now, now, key, limits)
            if keep:
                after[key] = keep
    return found, after


def growth(changes, wanted):
    """{имя: файл} имён, чьих определений в коммите стало больше. wanted(путь, имя, верхний)."""
    count, place = Counter(), {}
    for change in changes:
        count.subtract(name for name, _, top in change.old_functions if wanted(change.old_path, name, top))
        for name, _, top in change.new_functions if change.returned is None else ():
            if wanted(change.new_path, name, top):
                count[name] += 1
                place.setdefault(name, change.new_path)
    return {name: place[name] for name, more in count.items() if more > 0}


def is_shared_copy(path, name, top):
    return top and name in SHARED and path.startswith(HARNESS_PATHS) and not path.startswith("scripts/lib/")


def size_refusal(key, now, allowed, mark, before):
    path, _, name = key.partition("::")
    subject = f"{path}: функция {name}" if name else path
    history = f" (было {before}, отметка {mark})" if mark else ""
    advice = ("Вынеси шаг в отдельную функцию." if name else
              "Вынеси часть в новый файл. Файл собирает программа — пометь linguist-generated в .gitattributes.")
    return f"{subject} — {now} строк, можно {allowed}{history}. {advice}"


def shared_refusal(name, path):
    ready = "вызывай git -C <каталог>" if SHARED[name] == STAND and path.endswith(".sh") \
        else f"готовая — {SHARED[name]}, подключи её"
    return f"{path}: ещё одна {name}(): {ready}."


def place_refusals(changes):
    """Файлы, где данных проекта от своего места стало больше: прежние случаи — долг, он только убывает."""
    for change in changes:
        before, now = len(change.old_places), len(change.new_places)
        if change.returned is None and now > before:
            old = Counter(text for _, text in change.old_places)
            line, text = next((row for row in change.new_places if not old[row[1]]), change.new_places[-1])
            yield (f"{change.new_path}:{line}: данные проекта от своего места: {text[:90]} (случаев {now}, было {before}). "
                   "Возьми корень через project_root(<прежний корень>) из scripts/lib/roots.py или roots.sh.")


def judge(changes, marks, limits):
    """(отказы, предупреждения, отметки после коммита)."""
    long, after = judge_sizes(changes, marks, limits)
    refusals = [size_refusal(*row) for row in long]
    refusals += [shared_refusal(name, path) for name, path in growth(changes, is_shared_copy).items()]
    refusals += place_refusals(changes)
    warnings = []
    for name, path in growth(changes, lambda _path, name, _top: CYRILLIC.search(name)).items():
        text = f"{path}: новое русское имя функции {name}. Назови по-английски."
        (refusals if path.startswith(HARNESS_PATHS) else warnings).append(text)
    return refusals, warnings, after


def past_ids():
    """id всего, что лежит в истории HEAD. Один проход на все файлы: поиск по истории на каждый стоит столько же."""
    return set(git(None, "rev-list", "--objects", "--no-object-names", "HEAD").split())


def mark_returned(changes):
    """Помечает файлы, чьё содержимое уже было в истории этого пути, отметками того времени: с длиной
    вместо отметки каждый круг «вырасти, сократить, вернуть» прибавлял бы запас."""
    past = past_ids()
    for change in changes:
        if change.new_blob not in past:         # новое содержимое или файл удалён
            continue
        # Найденный коммит это содержимое либо положил, либо убрал: тогда оно лежало у родителя.
        commit = git(None, "log", "-1", "--format=%H", f"--find-object={change.new_blob}", "HEAD", "--", change.new_path)
        for where in (commit, f"{commit}^") if commit else ():
            held = git_run(None, "rev-parse", "-q", "--verify", f"{where}:{change.new_path}", check=False)
            if held.stdout.strip() == change.new_blob:
                change.returned = parse_marks(blob_text(f"{where}:{MARKS}") or "")
    return any(change.returned is not None for change in changes)


def adopted(head, index):
    """Отметки HEAD и те строки индекса, которых там нет, но число не больше длины в HEAD: полный список
    сборщика у копии, чей первый коммит завёл отметки только своих файлов."""
    lengths, result = {}, dict(head)
    for key in index.keys() - head.keys():
        path = key.split("::")[0]
        if path not in lengths:
            text = blob_text(f"HEAD:{path}") or ""
            lengths[path] = sizes(path, text, functions(path, text))
        if index[key] <= lengths[path].get(key, 0):
            result[key] = index[key]
    return result


def hand_edits(head, index, after, limits):
    """Отметки, которые поднял или убрал не гейт."""
    texts = [f"{MARKS}: отметка {key} поднята до {mark}, можно {max(after.get(key, 0), head.get(key, 0))}. "
             "Опусти: python3 scripts/build-code-debt.py"
             for key, mark in index.items() if mark > max(after.get(key, 0), head.get(key, 0))]
    for key in head.keys() & after.keys() - index.keys():
        path = key.split("::")[0]
        text = blob_text(f":{path}")       # файла уже нет или он в пределе — строка ушла законно
        if text is not None and sizes(path, text, functions(path, text)).get(key, 0) > limits.of(key):
            texts.append(f"{MARKS}: пропала отметка {key}: {head[key]}. Верни строку.")
    return texts


# ── Отметки в коммит ────────────────────────────────────────────────────────

def stage(text):
    """Отметки — в индекс коммита; файл на диске — только если в нём нет чужой правки."""
    path = Path(git(None, "rev-parse", "--show-toplevel")) / MARKS
    if not path.exists() or path.read_text(encoding="utf-8") == blob_text(f":{MARKS}"):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    blob = git(None, "hash-object", "-w", "--stdin", input=text)
    git(None, "update-index", "--add", "--cacheinfo", f"100644,{blob},{MARKS}")


def deliver(marks, index, may_stage):
    """Довозит отметки до коммита. → код гейта."""
    index_file = os.environ.get("GIT_INDEX_FILE")     # ставит git, зовя хук; у прогона очереди её нет
    if index_file is None:
        if any(mark > marks.get(key, 0) for key, mark in index.items()):
            print(f"[долг кода] {MARKS} отстал: python3 scripts/build-code-debt.py и коммит этого файла")
            return 1
    elif may_stage and marks != index:
        if Path(index_file).name.startswith("next-index-"):
            # git commit -- пути: общий индекс после коммита вернул бы прежнюю отметку.
            path = Path(git(None, "rev-parse", "--show-toplevel")) / MARKS
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(dump_marks(marks), encoding="utf-8")
            print(f"[долг кода] отметки обновлены на диске. Добавь {MARKS} к путям коммита и повтори.")
            return 1
        stage(dump_marks(marks))
        print(f"[долг кода] отметки обновлены и едут в этом коммите: {MARKS}")
    return 0


def main():
    may_stage = "--stage" in sys.argv
    limits = Limits()
    if git_run(None, "rev-parse", "-q", "--verify", "HEAD", check=False).returncode:
        print("[долг кода] первый коммит: снимаю отметки со всего кода, это до минуты")
        return deliver(measured(index_files(limits.is_code), limits), {}, may_stage)
    if git_run(None, "rev-parse", "-q", "--verify", "MERGE_HEAD", check=False).returncode == 0:
        print("[долг кода] слияние: стороны судил их собственный коммит")
        return 0
    head_text, index_text = blob_text(f"HEAD:{MARKS}"), blob_text(f":{MARKS}")
    if head_text is not None and index_text is None:
        print(f"[долг кода] {MARKS} удалён. Верни файл: без него длина сравнивалась бы с самой собой.")
        return 1
    index = parse_marks(index_text or "")
    head = adopted(parse_marks(head_text), index) if head_text is not None else index
    changes = read_changes(limits.is_code)
    skipped = generated([change.new_path for change in changes])
    if skipped:
        print("[долг кода] не сужу собранные (linguist-generated):", ", ".join(sorted(skipped)))
        changes = [change for change in changes if change.new_path not in skipped]
    refusals, warnings, after = judge(changes, head, limits)
    if refusals and mark_returned(changes):
        refusals, warnings, after = judge(changes, head, limits)
    refusals += hand_edits(head, index, after, limits)
    if warnings:
        print("[долг кода] предупреждение, коммит не стоит:", *warnings, sep="\n    ")
    if refusals:
        print("[долг кода] стало хуже, чем было:", *refusals, sep="\n    ")
        return 1
    # Ниже прежней отметки строку опустил сборщик в этом же коммите — его число и остаётся.
    marks = {key: min(mark, index.get(key, mark)) if index.get(key, mark) < head.get(key, 0) else mark
             for key, mark in after.items()}
    code = deliver(marks, index, may_stage)
    if code == 0:
        print(f"[долг кода] чисто: файлов кода {len(changes)}")
    return code


if __name__ == "__main__":
    sys.exit(main())
