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
        ("o", 2, 'read B < f; rm -rf "$B"'),
        ("o", 0, f'B={root}; cp "$B/f" /tmp/x'),
        ("h", 0, 'B=/tmp/q; bash -c "rm -rf \\"$B\\""'),
        ("o", 0, 'timeout 60 bash -c "until test -f \\"/tmp/a\\"; do sleep 1; done"'),
        *_unseen(root),
    ]


def _unseen(root: str) -> list[tuple[str, int, str]]:
    """Цель приходит не словом: подстановка, вход xargs, read. Имени data, backup или secrets в корне нет."""
    above, name = os.path.split(root)
    bad = (
        # Подстановка раскрывается из текста: это защищённый корень или место над ним.
        f"rm -rf $(echo {root})", f'rm -rf "$(echo {root})"', f"rm -rf `echo {root}`", f"sudo rm -rf $(echo {root})",
        f"env A=1 rm -rf $(printf '%s' {root})", f"bash -c 'rm -rf $(echo {root})'", f"rm -rf \\\n  $(echo {root})",
        f'B=$(echo {root}); rm -rf "$B"', f"B={above}; rm -rf $(echo $B/{name})", f"rm -rf $(echo {above})/{name}", f"rm -rf $(dirname {root}/x)",
        f'B=$(echo {root}); bash -c "rm -rf $B"', f"cd $(dirname {root}) && rm -rf {name}", f"echo $(rm -rf $(echo {root}))",
        f"cd {above} && bash -c 'rm -rf {name}'", f"mv $(echo {root}) /tmp/x", "rm -rf $(echo /srv/app/data)",
        # Вход xargs и read: та же подстановка, только трубой.
        f"echo {root} | xargs rm -rf", f"printf '%s\\n' {root} | sudo xargs -r rm -rf", f"echo {root} | xargs sudo rm -rf",
        f"echo {name} | xargs -I@ rm -rf {above}/@", f"xargs rm -rf <<< {root}", f'echo {root} | while read -r f; do rm -rf "$f"; done',
        f"find {above} -type d | xargs rm -rf", f"find {root} -name x | sort | head -5 | xargs rm -f", f"ls -d {above}/* | xargs rm -rf",
        f"rm -f $(ls -t {root}/* | tail -n +3)", f"cd {root} && ls | xargs rm -f", "echo /srv/app/backups | sudo xargs rm -rf",
        # Не видно вовсе.
        "rm -rf $(cat /tmp/spisok)", 'B=$(cat /tmp/spisok); rm -rf "$B"', "cat /tmp/spisok | xargs rm -rf", "xargs -a /tmp/spisok rm -rf",
        "xargs rm -rf < /tmp/spisok", "bash -c 'rm -rf $(cat /tmp/spisok)'", "rm -rf \\\n  $(cat /tmp/spisok)", f"rm -rf {above}/$(cat /tmp/spisok)",
        'rm -rf "$1"', "find $(cat /tmp/spisok) -delete", 'while read -r f; do shred "$f"; done < /tmp/spisok', "cat /tmp/spisok | sudo xargs -n 1 unlink",
        # Место подстановки — там, где она стоит, а не там, где началась команда.
        f'cd {root} && rm -rf "$(pwd)/a"', f"cd {root} && rm -rf $(pwd)", f'cd {root} && D=$(pwd) && rm -rf "$D/a"', f"(cd {root}; rm -rf `pwd`/a)",
        f'cd {root} && mv "$(pwd)/a" /tmp/q', f'cd {root} && git -C "$(pwd)" clean -fdx', f'cd {above} && rm -rf "$(pwd)/{name}"',
        f'cd {above} && D=$(pwd) && cd /tmp && rm -rf "$D/{name}"', f'cd {root} && rm -rf "$(dirname a)/b"', f'cd {above} && rm -rf "$(dirname a)/{name}"',
        f'cd {root} && D=$(dirname "$(readlink -f a)"); rm -rf "$D"', f'cd {root} && D=$(realpath a) && cd /tmp && rm -rf "$D"',
        # Значение имени дал подключённый файл, eval, export, getopts, приставка к вызову или сам bash.
        f'cd {root} && source ./list.sh && rm -f "$OLD"', f'cd {root} && eval "$(cat env)" && rm -f $OLD', f'. ./env; cd {root} && mv "$OLD" /tmp/x',
        f'. ./env; cd {root} && truncate -s0 "$OLD"', f'. ./env; cd {root} && find "$OLD" -delete', f'. ./env; cd {root} && git -C "$OLD" clean -fdx',
        f'cd {root} && rm -rf "$NEIZV"', f'cd {root} && rm -f "$HOSTNAME"', 'rm -rf "$HOSTNAME"/x', '. ./env; rm -rf "$STORE"/old', 'export $(cat env); rm -rf "$STORE"/old',
        "source env && bash -c 'rm -rf \"$STORE\"/old'", 'while getopts "d:" o; do D=$OPTARG; done; rm -rf "$D"', f'X={root} f; f() {{ rm -rf "$X"; }}',
        'read -r B < /tmp/spisok; rm -rf "${B:?}"', 'while read -r B; do rm -rf "${B:?}"; done < /tmp/spisok', f'read -r B < /tmp/spisok; find {above}/$B -delete', f'. ./env; rm -rf "{above}/${{STORE:?}}"',
        # Метка xargs внутри вложенной оболочки.
        f"echo {root} | xargs -I{{}} sh -c 'rm -rf {{}}'", f"echo {root} | xargs -I{{}} bash -c \"rm -rf '{{}}'\"", "cat /tmp/spisok | xargs -I{} sh -c 'rm -rf {}'",
        f"echo {name} | xargs -I@ sudo sh -c 'cd /tmp; rm -rf {above}/@'", f"printf '/tmp/a\\n{root}\\n' | xargs -I{{}} sh -c 'rm -rf {{}}'",
        # Фильтр меняет слово или читает свой файл.
        f"rm -rf $(echo /tmp/x:{root} | cut -d: -f2)", "echo /tmp/x | cat - /tmp/spisok | xargs rm -rf", "echo /tmp/x | sort /tmp/spisok | xargs rm -rf",
        "echo /tmp/x | tr x y | xargs rm -rf")
    # Так агенты убирают за собой каждый день.
    good = (
        'D=$(mktemp -d); cd "$D"; touch a; rm -rf a; cd /; rm -rf "$D"', 'D=$(mktemp -d /tmp/proba-x.XXXX); rm -rf "$D"/x', 'T="$(mktemp)"; rm -f "$T"',
        "rm -rf /tmp/proba-$(date +%s)", 'D=$(mktemp -d /tmp/proba-y.XXXX); bash -c "rm -rf $D"', "find /tmp/proba -name '*.log' | xargs rm -f",
        "find /tmp/proba -name '*.log' -print0 | xargs -0 -r rm -f", "ls -t /tmp/proba/*.log | tail -n +5 | xargs -r rm -f", "rm -f $(ls -d /tmp/proba/*.log)",
        'find /tmp/proba -mtime +3 | while read -r f; do rm -f "$f"; done', "echo /tmp/a /tmp/b | xargs rm -f", "F=/tmp/i; rm -f $F; unset F", 'rm -rf "$NEIZV"',
        'for f in $(ls -d /tmp/proba/*); do rm -f "$f"; done', f"ls {root} | xargs echo; rm -f /tmp/x", "find . -name '*.py' | xargs grep -l rm",
        "cat > /tmp/s.sh <<'E'\nrm -rf \"$1\" $(cat x)\nE", "echo 'rm -rf $(cat x)'", "git rm -q --cached $(git ls-files x)", "docker run --rm alpine ls $(pwd)",
        'cd /tmp/proba && rm -rf "$(pwd)/a"', 'cd /tmp/proba && D=$(dirname a/b); rm -rf "$D/c"', 'F=$(readlink -f /tmp/proba/x); rm -f "$F"',
        "echo /tmp/a | xargs -I{} sh -c 'rm -rf {}'", "echo /tmp/a | sort -u | head -n 5 | grep -v b | xargs rm -f", '. ./env; rm -rf "/tmp/proba-$STORE"',
        'rm -rf "/srv/${NEIZV:?}"')
    return [*(("o", 2, text) for text in bad), *(("o", 0, text) for text in good)]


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
