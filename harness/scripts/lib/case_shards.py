"""Деление пробы на шарды ворот (harness/config/check-shards.yaml): доводы `--шард i/N` и `--список`.

Единица деления — то, что нельзя разрезать: случай или цепочка разделов на общем стенде. Веса — секунды
замера; устаревший вес только перекашивает доли, единица из набора не выпадает.
"""
import sys


def shard_of(units: list, seconds: list, spec: str) -> list:
    """Доля `i/N`: единицы от долгих к коротким ложатся в самый лёгкий шард — части кончаются вместе.
    Довод вне 1…N или не «i/N» — ValueError."""
    left, sep, right = spec.partition("/")
    if not (sep and left.isdigit() and right.isdigit() and 1 <= int(left) <= int(right)):
        raise ValueError(spec)
    loads, mine = [0.0] * int(right), set()
    for index in sorted(range(len(units)), key=lambda i: -seconds[i]):
        lightest = loads.index(min(loads))
        loads[lightest] += seconds[index]
        if lightest + 1 == int(left):
            mine.add(index)
    return [unit for index, unit in enumerate(units) if index in mine]


def take_shard(argv: list, units: list, seconds: list) -> tuple:
    """(доводы без `--шард` и `--список`, единицы своего шарда, просят ли список). Негодный шард — выход кодом 2."""
    rest = [arg for arg in argv if arg != "--список"]
    if "--шард" in rest:
        at = rest.index("--шард")
        spec = "".join(rest[at + 1:at + 2])
        del rest[at:at + 2]
        try:
            units = shard_of(units, seconds, spec)
        except ValueError:
            print(f"--шард {spec}: нужен вид i/N, 1 <= i <= N", file=sys.stderr)
            sys.exit(2)
    return rest, units, "--список" in argv
