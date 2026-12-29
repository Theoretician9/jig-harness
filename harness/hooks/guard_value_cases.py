"""Случаи test_guard_bash.py: значения переменных в целях удаления и выборка контейнеров через переменную.

Строка — (роль, код, команда): o — оркестратор, h — помощник, b — обе. Команды судятся текстом и не исполняются.
"""
import os

PS = "docker ps -q --filter ancestor=app"


def deletion(root: str) -> list[tuple[str, int, str]]:
    """`root` — защищённый каталог стенда. NEIZV в окружении стенда не задана."""
    return [
        ("h", 2, f'B=/tmp/q; for B in {root}; do rm -rf "${{B:?}}"; done'),
        ("h", 2, f'B=/tmp/q; for B in {root}; do rm -rf "$B"; done'),
        ("h", 2, 'B=/tmp/q; read B < f; rm -rf "${B:?}"'),
        ("h", 2, 'B=/tmp/q; while IFS= read -r B; do rm -rf "$B"; done < f'),
        ("h", 2, 'B=/tmp/q; mapfile -t B < f; rm -rf "$B"'),
        ("h", 2, 'B=/tmp/q; printf -v B %s x; rm -rf "$B"'),
        ("h", 0, 'for B in /tmp/q1 /tmp/q2; do rm -rf "$B"; done'),
        ("h", 0, 'D=$(mktemp -d); rm -rf "$D"'),
        ("h", 2, 'rm -rf "${NEIZV:-/tmp}/build"'),
        ("b", 2, f'for d in /tmp/a {root}; do rm -rf "$d"; done'),
        ("o", 2, f'for d in {root}/*; do rm -rf "$d"; done'),
        ("b", 2, f'B={root}/x; rm -rf "${{B%/*}}"'),
        ("b", 2, f'B={root}/x/y; rm -rf "${{B%%/y}}"'),
        ("b", 2, f'B=k{root}; rm -rf "${{B#k}}"'),
        ("b", 2, f'rm -rf "${{NEIZV:-{root}}}"'),
        ("b", 2, f'rm -rf "${{NEIZV:+{root}}}"'),
        ("b", 2, f'x={root}; y=$x; rm -rf "$y/f"'),
        ("b", 2, f'B={root}; bash -c "rm -rf \\"$B\\""'),
        ("b", 2, f'bash -c "rm -rf \\"{root}\\""'),
        ("b", 2, f"export B={root}; bash -c 'rm -rf \"$B\"'"),
        ("b", 2, f'B=/tmp/q; B={root}; rm -rf "$B"'),
        ("b", 2, f'B={root}; B=$B/x; rm -rf "$B"'),
        ("o", 0, 'for d in /tmp/a /tmp/b; do rm -rf "$d"; done'),
        ("o", 0, f'for d in {root}; do ls "$d"; done; rm -rf /tmp/zz'),
        ("o", 0, 'read B < f; rm -rf "$B"'),
        ("o", 0, f'B={root}; cp "$B/f" /tmp/x'),
        ("h", 0, 'B=/tmp/q; bash -c "rm -rf \\"$B\\""'),
        ("o", 0, 'timeout 60 bash -c "until test -f \\"/tmp/a\\"; do sleep 1; done"'),
    ]


SELECTION = [
    ("b", 2, f"for c in $(sudo {PS}); do sudo docker kill $c; done"),
    ("b", 2, "for c in $(docker container ls -q -f ancestor=app); do docker stop $c; done"),
    ("b", 2, f"mapfile -t a < <({PS}); docker kill \"${{a[@]}}\""),
    ("b", 2, f"{PS} 2>&1 | while read c; do docker kill $c; done"),
    ("b", 2, f"x=$({PS}); y=$x; docker kill $y"),
    ("b", 2, f"docker kill $({PS})"),
    ("b", 2, f"{PS} | xargs -r docker stop"),
    ("b", 2, f"while read c; do docker kill $c; done < <({PS})"),
    ("b", 2, f'x=$({PS}); while read c; do docker kill $c; done <<< "$x"'),
    ("b", 2, "docker ps | grep shopfront | awk '{print $1}' | xargs docker kill"),
    ("b", 2, f"ids=( $({PS}) ); docker kill ${{ids[@]}}"),
    ("b", 0, f"for c in $({PS}); do docker logs $c; done; for c in proba-1 proba-2; do docker stop $c; done"),
    ("b", 0, "docker ps --filter name=shopfront; docker stop $name"),
    ("b", 0, "docker stop own && docker ps --filter name=shopfront"),
    ("b", 0, "for c in $(docker ps -q --filter name=shopfront-stand); do docker stop $c; done"),
    ("b", 0, f"ids=$({PS}); echo $ids; own=p-1; docker stop $own"),
]


def judge(cases: list, call, env: dict, sign: str) -> tuple[int, int]:
    """(падений, случаев). `call` — зов сторожа процессом; отказ обязан нести `sign` или отказ помощнику."""
    bad = total = 0
    for role, want, cmd in cases:
        for who in "oh" if role == "b" else role:
            total += 1
            code, said = call(cmd, env, os.getcwd(), "p" if who == "h" else "")
            ok = code == want and (not want or sign in said or "Помощнику удалять это нельзя" in said)
            bad += not ok
            print(f"  {'ок   ' if ok else 'ПЛОХО'} {who}: ждали {want}, вышло {code} — {cmd}")
    return bad, total
