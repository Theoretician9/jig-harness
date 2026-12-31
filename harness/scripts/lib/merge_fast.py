"""Быстрый путь очереди слияния в хакатоне: чистые функции, без git.

Очередь (scripts/merge-queue.py) делит пачку на быстрые заявки и прочие; здесь — только
правила деления и выбор «прямых» проверок ветки. Спека хакатона (С3).
"""

# Правила select-checks, по которым проверка связана с файлом ветки напрямую (сам файл проверки,
# её самотест, её входы, предмет её двери подмены, файл её стенда, каталог её обхода), а не через цепочку читателей.
DIRECT_LABELS = ("файл проверки", "самотест", "входы проб", "предмет двери", "кладёт в стенд", "судит обходом")


def direct_names(rendered: str) -> list[str]:
    """Имена из вывода select-checks.py без --имена (`<имя> ← <правило> ← <файл>`) с прямым
    правилом: порядок первого появления, без дублей; строки другой формы пропускаются."""
    names: list[str] = []
    for line in rendered.splitlines():
        parts = [part.strip() for part in line.split(" ← ")]
        if len(parts) == 3 and parts[0] and parts[1] in DIRECT_LABELS and parts[0] not in names:
            names.append(parts[0])
    return names


def split_pack(pack, paths_of, judge):
    """(быстрые, остальные) с сохранением порядка. Быстрая — пути заявки непусты и judge их
    принял: ветка без правок идёт прежним путём, чтобы не пройти мимо ворот."""
    fast, rest = [], []
    for entry in pack:
        paths = paths_of(entry)
        (fast if paths and judge(paths) else rest).append(entry)
    return fast, rest
