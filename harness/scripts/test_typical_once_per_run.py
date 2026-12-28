#!/usr/bin/env python3
"""Пробы «6г — один вердикт на ключ» (П9 шаг 3, docs/РАЗБОР-ВЫКАТОВ-2026-12-12.md §4 П9) — до кода.

Ход поезда зовёт замок 6г (lock_typical_copy) дважды на одну и ту же сборку: фоном рядом с воротами
(typical_background_start, на сборке чек-листа) и в бою или сухом прогоне (опубликовать_сборку, на
своей сборке из того же среза пакета). Здешний судья check-typical-copy.py прячет второй стенд за
своим кэшем вердиктов (ключ — verdict_key), но этот кэш живёт ВНУТРИ судьи: клиент runner
(RUNNER_KINDS=типовая, remote-run.py типовая) кэша не имеет и строит стенд на runner второй раз —
до 90 мин стены хода; так же тень (RUNNER_SHADOW). Договор, который судят пробы:

* вердикт 6г один на ключ пары «прошлый выпуск → сборка», и держит его publish.sh, а не судья:
  перед судьёй или клиентом runner ключ считает сам судья (`<судья> --ключ --старое … --новое …`,
  дверь TYPICAL_COPY_CHECK; тот же довод, что у Ф4 typical_key), годный вердикт того же ключа
  (код 0 или 1) — берётся, судья и runner не зовутся;
* сборка сменилась (пакет ушёл, другое дерево) — ключ иной, стенд строится заново: кэш не переносит
  вердикт на другое дерево;
* красный вердикт внутри ОДНОГО хода не судится второй раз: красный фон отказывает ход до сухого боя;
  следующий ход на той же сборке строит стенд заново и однажды — красный не берётся из кэша
  (договор 2ad44428d: случайная красная держала поезд «из кэша» до смены ключа).

Срез проекта в ключ не входит нарочно: вердикт 6г — о дереве сборки, а сборка — из среза пакета;
новый срез проекта с той же сборкой судье и сейчас отдаёт вердикт из кэша судьи.

Стенд — двор test_publish_check_list.Yard (пакет, удалённый, проект, журнал, КОПИЯ publish.sh,
дверь PUBLISH_UNDER_TEST); ход — `publish.sh --проверка --поезд`: он доходит и до фона 6г, и до
сухого боя, где зовётся тот же lock_typical_copy, что в бою. Судья 6г двора подменён: --ключ
считает настоящую формулу деревьев (tree_digest check-typical-copy.py), полный зов пишет строку
«типовая --старое …» и ключ своих деревьев в «звали»; клиент runner — заглушка двора («runner …»).

Какая поломка оставит пробу зелёной: запись вердикта, взятая по ключу, который считает не судья
(своя формула в publish.sh), — заглушка и publish.sh совпадут на деревьях, но разойдутся с
настоящим verdict_key по карантину и копиям; судит это мутация «ключ мимо судьи» при коде.

Прогон (только фоном, через пул): bash scripts/heavy-slot.sh -- python3 scripts/test_typical_once_per_run.py [префикс случая…]
Итог: «6Г ОДИН РАЗ НА КЛЮЧ: случаев N, неудач M», код 0/1.
"""
import re
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from test_publish_check_list import Yard, green_core, write  # noqa: E402

# Судья 6г: --ключ — настоящая формула деревьев; полный зов — строка «типовая --старое …» и
# «ключ-полного <ключ>» в «звали»; код — из «типовая-код» двора.
JUDGE = (
    "import hashlib, importlib.util, pathlib, sys\nd = pathlib.Path(%r)\n"
    "spec = importlib.util.spec_from_file_location('ctc', %r)\n"
    "m = importlib.util.module_from_spec(spec)\nspec.loader.exec_module(m)\n"
    "def key():\n"
    "    tree = lambda flag: pathlib.Path(sys.argv[sys.argv.index(flag) + 1])\n"
    "    skip = getattr(m, 'TRAIN_WRITTEN', frozenset())\n"
    "    new = m.tree_digest(tree('--новое'), skip) if skip else m.tree_digest(tree('--новое'))\n"
    "    return hashlib.sha256((m.tree_digest(tree('--старое')) + new).encode()).hexdigest()[:16]\n"
    "calls = (d / 'звали').open('a')\n"
    "if '--ключ' in sys.argv:\n"
    "    calls.write('ключ-спрошен\\n')\n"
    "    print(key())\n"
    "    sys.exit(0)\n"
    "store = lambda: d / ('кэш-' + key())\n"
    "if '--из-кэша' in sys.argv:\n"
    "    sys.exit(0 if store().exists() else 3)\n"
    "if '--запомнить' in sys.argv:\n"
    "    if '0' in sys.argv: store().write_text(sys.stdin.read())\n"
    "    sys.exit(0)\n"
    "if '--повтор-красных' in sys.argv:\n"
    "    calls.write('типовая --повтор-красных\\n')\n"
    "    print('типовая копия: красных прошлого отказа нет')\n"
    "    sys.exit(0)\n"
    "calls.write('типовая ' + ' '.join(sys.argv[1:]) + '\\n' + 'ключ-полного ' + key() + '\\n')\n"
    "rc = int((d / 'типовая-код').read_text()) if (d / 'типовая-код').exists() else 0\n"
    "print('типовая копия: новая красная «библиотека процессов»' if rc else 'типовая копия: новых красных нет')\n"
    "sys.exit(rc)\n")

FULL = re.compile(r"^типовая --старое ", re.M)
RUNNER = re.compile(r"^runner типовая ", re.M)
FULL_KEY = re.compile(r"^ключ-полного (\S+)$", re.M)


class Stand:
    """Двор с зелёным ядром и согласием поезда; судья 6г — JUDGE."""

    def __init__(self, root: Path):
        y = self.y = Yard(root)
        green_core(y)
        y.train_consent()
        write(y.stand / "scripts/check-typical-copy.py", JUDGE % (str(y.d), str(HERE / "check-typical-copy.py")))
        self.seen = 0

    def move(self) -> tuple[int, str, str]:
        """Ход `--проверка --поезд` → (код, вывод, «звали» только этого хода)."""
        rc, out, _ = self.y.run("--проверка", "--поезд")
        called = self.y.called()
        mine, self.seen = called[self.seen:], len(called)
        return rc, out, mine


def full_calls(called: str) -> int:
    return len(FULL.findall(called))


def assert_reached_battle(rc: int, out: str) -> None:
    assert rc == 0 and "сухой прогон: замки 4, 5 и 6 пройдены" in out, \
        f"ход не дошёл до сухого боя (код {rc}) — пробе нечего судить:\n{out[-3000:]}"


def case_local_once(root):
    # Фон 6г и сухой бой — одна сборка среза: стенд один на ход.
    st = Stand(root)
    rc, out, called = st.move()
    assert_reached_battle(rc, out)
    keys = FULL_KEY.findall(called)
    assert len(set(keys)) == 1, f"фон и бой судили разные деревья (ключи {keys}) — один вердикт невозможен:\n{called}"
    assert full_calls(called) == 1, f"стенд 6г строился {full_calls(called)} раз за ход при одном ключе:\n{called}"
    assert "ключ-спрошен" in called, f"ключ 6г не спрошен у судьи (--ключ):\n{called}"


def case_runner_once(root):
    # Бой на runner: кэша у клиента runner нет — второй зов строит стенд на runner заново.
    st = Stand(root)
    st.y.runner(kinds="типовая", code=0)
    rc, out, called = st.move()
    assert_reached_battle(rc, out)
    n = len(RUNNER.findall(called))
    assert n == 1, f"стенд 6г на runner строился {n} раз за ход при одном ключе:\n{called}"
    assert full_calls(called) == 0, f"при бое на runner строился здешний стенд:\n{called}"


def case_new_build_rejudged(root):
    # Пакет ушёл между ходами — сборка иная, ключ иной: стенд строится заново (не из кэша).
    st = Stand(root)
    rc, out, first = st.move()
    assert_reached_battle(rc, out)
    st.y.package_commit("harness/новое.md", "новое между ходами\n", "пакет ушёл")
    rc, out, second = st.move()
    assert_reached_battle(rc, out)
    k1, k2 = set(FULL_KEY.findall(first)), set(FULL_KEY.findall(second))
    assert full_calls(second) == 1 and k2 and not (k1 & k2), \
        f"новая сборка: стенд строился {full_calls(second)} раз, ключи {k1} → {k2}:\n{second}"
    assert full_calls(first) == 1, f"первый ход: стенд {full_calls(first)} раз:\n{first}"


def case_new_build_rejudged_runner(root):
    # То же на runner: сменилась сборка — runner зовётся снова.
    st = Stand(root)
    st.y.runner(kinds="типовая", code=0)
    st.move()
    st.y.package_commit("harness/новое.md", "новое между ходами\n", "пакет ушёл")
    rc, out, second = st.move()
    assert_reached_battle(rc, out)
    n = len(RUNNER.findall(second))
    assert n == 1, f"новая сборка: runner звался {n} раз (ждали 1 — заново, и однажды):\n{second}"


def case_red_once_then_rejudged_runner(root):
    # Красный на runner: в этом ходу стенд однажды (до сухого боя ход не доходит); следующий ход
    # на той же сборке — runner заново и однажды, красный из кэша не берётся (2ad44428d).
    st = Stand(root)
    st.y.runner(kinds="типовая", code=1)
    rc, out, first = st.move()
    assert rc != 0 and "на runner" in out, f"первый ход: красный runner не отказ (код {rc}):\n{out[-2000:]}"
    n = len(RUNNER.findall(first))
    assert n == 1, f"красный вердикт судился {n} раз за один ход:\n{first}"
    write(st.y.d / "runner-код", "0\n")
    rc, out, second = st.move()
    assert_reached_battle(rc, out)
    n = len(RUNNER.findall(second))
    assert n == 1, f"после красного ход на той же сборке: runner звался {n} раз (ждали 1 — заново, и однажды):\n{second}"


def case_red_once_then_rejudged_local(root):
    # То же здесь: красный судьи — однажды за ход; следующий ход — стенд заново и однажды.
    st = Stand(root)
    write(st.y.d / "типовая-код", "1\n")
    rc, out, first = st.move()
    assert rc != 0 and "библиотека процессов" in out, f"первый ход: красная 6г не отказ (код {rc}):\n{out[-2000:]}"
    assert full_calls(first) == 1, f"красный вердикт судился {full_calls(first)} раз за один ход:\n{first}"
    write(st.y.d / "типовая-код", "0\n")
    rc, out, second = st.move()
    assert_reached_battle(rc, out)
    assert full_calls(second) == 1, \
        f"после красного ход на той же сборке: стенд {full_calls(second)} раз (ждали 1 — заново, и однажды):\n{second}"


CASES = [
    ("а) здесь: фон и сухой бой одной сборки — стенд 6г однажды", case_local_once),
    ("б) runner: фон и сухой бой одной сборки — стенд на runner однажды", case_runner_once),
    ("в) здесь: сборка сменилась между ходами — стенд заново и однажды", case_new_build_rejudged),
    ("в2) runner: сборка сменилась между ходами — runner заново и однажды", case_new_build_rejudged_runner),
    ("г) runner: красный — однажды за ход; следующий ход — стенд заново и однажды", case_red_once_then_rejudged_runner),
    ("г2) здесь: красный — однажды за ход; следующий ход — стенд заново и однажды", case_red_once_then_rejudged_local),
]


def main() -> int:
    failed = 0
    only = sys.argv[1:]
    cases = [c for c in CASES if not only or any(c[0].startswith(o) for o in only)]
    for title, case in cases:
        with tempfile.TemporaryDirectory(prefix="typical-once-probe-") as tmp:
            try:
                case(Path(tmp))
                print(f"  ок    {title}", flush=True)
            except (AssertionError, subprocess.TimeoutExpired) as err:
                failed += 1
                print(f"  ПЛОХО {title}: {str(err)[-1500:]}", flush=True)
    print(f"6Г ОДИН РАЗ НА КЛЮЧ: случаев {len(cases)}, неудач {failed}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
