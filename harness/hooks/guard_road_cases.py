"""Случаи test_guard_bash.py: дорога к docker (docker_road.sh) судится как docker — тот же код и та же причина (И-1, И-2).

Команды судятся текстом и не исполняются.
"""
import ast
import contextlib
import io
import pathlib
import re
import tempfile

HERE = pathlib.Path(__file__).resolve().parent
# docker как программа со словом за ней; `grep docker` и docker-compose дорогой не заменить.
DOCKER_CALL = re.compile(r"(?<![\w./-])docker(?=\s+[\w-])")
ROAD = "scripts/lib/docker_road.sh"
# Как зовут дорогу и та же команда прямо: обёртка меняет причину отказа, поэтому она у обеих одна. %s — доводы.
FORMS = [*((f"{road} %s", "docker %s") for road in (
    f"/bin/sh /opt/kopiya/{ROAD}", f"bash -x {ROAD}", f"dash {ROAD}", f"bash -euo pipefail {ROAD} --limit 30", ROAD, f"./{ROAD}",
    f'sh "$HOME/{ROAD}"', 'sh "$(dirname "$0")/lib/docker_road.sh"', f'sh "`pwd`/{ROAD}"')),
    *((f"{wrap} sh {ROAD} --limit 5 %s{end}", f"{wrap} docker %s{end}") for wrap, end in (
        ("env A=1", ""), ("timeout 60", ""), ("setsid nohup", ""), ("sudo -u app", ""),
        ("true; if", "; then :; fi"), ("case x in x)", ";; esac"))),
    *((f"{source} {ROAD} %s", "bash -c 'docker %s'") for source in ("source", ".")),
    # Путь к дороге длинный, и его кладут в имя: переменную, массив, функцию.
    *((f"{named} %s", "true; docker %s") for named in (
        f"R={ROAD}; sh $R", f'R="$(git rev-parse --show-toplevel)/{ROAD}"; timeout 60 sh "${{R}}" --limit 50', f'export R=$PWD/{ROAD}\n"$R"',
        f"D='sh {ROAD}'; $D", f'D=(sh {ROAD}); "${{D[@]}}"', f'dk() {{ sh {ROAD} "$@"; }}; dk',
        f'R={ROAD}\nfunction dk {{ env A="${{A}}" sh "$R" "$@" 2>&1; }}\ndk'))]
# Первое судят по звеньям, остальные — регулярками по тексту.
DENIED = ("volume rm x", "compose restart api", "rmi app-api:previous", "cp /tmp/x api:/app/x")
REFUSED = (f"bash -c 'sh {ROAD} volume rm x'", f"for r in {ROAD}; do sh $r volume rm x; done",
           f"R={ROAD}; sh $R exec db psql -c 'DROP DATABASE x'", f"R={ROAD}; sh $R volume ls -q | xargs sh $R volume rm",
           f">/tmp/x sh {ROAD} volume rm x", f"echo x | xargs sh {ROAD} volume rm", f"find . -exec sh {ROAD} volume rm {{}} +",
           f"sh {ROAD} \\\n volume rm x", f"2>/dev/null sh {ROAD} exec app env")
FREE = (f"sh {ROAD} ps -aq", f"sh {ROAD} logs app", f"sh {ROAD} build .", f"sh {ROAD} --limit 9 ps", f"sh {ROAD} --which",
        f"cat {ROAD}", "grep docker_road.sh -rn scripts", f"grep -n 'volume rm' {ROAD}", f"bash -n {ROAD}",
        f"echo 'sh {ROAD} volume rm x'", f"git log -- {ROAD}",
        f"R={ROAD}; sh $R ps -aq; cat $R; grep 'volume rm' $R", f'dk() {{ sh {ROAD} "$@"; }}; dk logs app')


def docker_commands() -> list[str]:
    """Команды с docker из случаев сторожа: разбором файлов, чтобы новый случай попал сюда сам."""
    trees = [ast.parse((HERE / name).read_text(encoding="utf-8")) for name in ("test_guard_bash.py", "guard_value_cases.py")]
    return sorted({node.value for tree in trees for node in ast.walk(tree) if isinstance(node, ast.Constant)
                   and isinstance(node.value, str) and DOCKER_CALL.search(node.value)})


def check(guard, run, rules) -> tuple[int, int]:
    """(падений, случаев). `run` — суд команды, `rules` — среда стенда со своими ключами."""
    bad = total = 0

    def report(ok: bool, name: str) -> None:
        nonlocal bad, total
        total, bad = total + 1, bad + (not ok)
        print(f"  {'ок ' if ok else 'ПЛОХО'} дорога к docker: {name}")

    def verdict(command: str) -> tuple[int, str]:
        with contextlib.redirect_stderr(io.StringIO()) as said:
            return run(command, env=env), said.getvalue()

    with tempfile.TemporaryDirectory(prefix="проба-дороги-") as yard:
        env = rules(yard, 'PRODUCT_DIR="shopfront"\nPRODUCT_ALIASES="shopfront"\n') | {"HARNESS_GUARD_NOLOG": "1"}
        denied = 0
        for command in docker_commands():
            direct, road = verdict(command), verdict(DOCKER_CALL.sub(f"sh {ROAD}", command))
            denied += direct[0] == 2
            report(road == direct, f"прямой={direct[0]} дорогой={road[0]}  {command[:100]!r}")
        report(denied > 100, f"отказанных команд docker в случаях сторожа: {denied}")
        for words in DENIED:
            for road, direct in FORMS:
                got, want = verdict(road % words), verdict(direct % words)
                report(got == want and want[0] == 2, f"ждали=2 прямой={want[0]} дорогой={got[0]}  {road % words!r}")
        for want, commands in ((2, REFUSED), (0, FREE)):
            for command in commands:
                got = verdict(command)[0]
                report(got == want, f"ждали={want} получили={got}  {command!r}")
        report(guard._без_продолжений(f"rm {ROAD}") == f"rm {ROAD}", "файл дороги как цель другой команды остаётся файлом")
        report(guard._необратимое_на_вид(f"sh {ROAD} exec app env"), "срок вышел: по словам дорога — тоже docker")
    return bad, total
