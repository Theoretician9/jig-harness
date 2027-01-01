"""Случаи test_guard_bash.py: значения переменных в целях удаления и выборка контейнеров через переменную.

Строка — (роль, код, команда): o — оркестратор, h — помощник, b — обе. Команды судятся текстом и не исполняются.
"""
import os

PS = "docker ps -q --filter ancestor=app"


def deletion(root: str, live: str = "") -> list[tuple[str, int, str]]:
    """`root` — копии стенда, `live` — его боевые данные. NEIZV в окружении стенда не задана."""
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
        *_unseen(root), *_wrapped_place(root), *_runners(root), *_remembered_place(root), *_foreign_code(root), *_foreign_paths(root), *_listed_goals(root),
        *(protected_code(live) + plain_roots_code(root) if live else []),
    ]


def _wrapped_place(root: str) -> list[tuple[str, int, str]]:
    """Каталог команды назвала обёртка: env -C, sudo -D, systemd-run. Судится, как после cd."""
    above, name = os.path.split(root)
    wrappers = (
        f"env -C {root}", f"env --chdir={root}", f"env --chdir {root}", f"env --chd={root}", f"env -C{root}", f"env -iC {root}", f"env -C '{root}'", f"/usr/bin/env -u X -C {root}",
        f"sudo -D {root}", f"sudo --chdir={root}", f"sudo -nD {root}", f"sudo -u root -D{root}", f"sudo A=1 -D {root}", f"env -C /tmp -C {root}", f"env -C /tmp env -C {root}",
        f"env -C {above} env -C {name}", f"sudo env -C {root}", f"timeout 5 env -C {root}", f"cd {above} && env -C {name}", f"cd {above}; sudo --chdir=./{name}",
        f"systemd-run --working-directory={root}", f"systemd-run --working-directory {root}", f"systemd-run --scope -p WorkingDirectory={root}",
        f"systemd-run -p WorkingDirectory=/tmp --property=WorkingDirectory={root}", f"sudo systemd-run -pWorkingDirectory=-{root}", f'D={root}; env -C "$D"', f"env -C $(echo {root})")
    bad = (
        *(f"{wrapper} rm -rf a" for wrapper in wrappers), f"env -C {root} find . -delete", f"sudo -D {root} mv a /tmp/x", f"env -C {root} git clean -fdx",
        f'env --"chdir"={root} bash -c "rm -rf a"', f"env --c {root} rm -rf a",
        # Без корня find обходит текущий каталог.
        f"cd {root} && find -delete", f"cd {root} && find -type f -mtime +3 -delete", f"env -C {root} find -name a -exec rm {{}} +",
        f"env -C {root} bash -c 'rm -rf a'", f"sudo -D {root} su -c 'rm -rf a'", f"env -C {root} bash <<'E'\nrm -rf a\nE", f"echo 'rm -rf a' | env -C {root} bash",
        f"echo a | xargs env -C {root} rm -rf", f"for d in /tmp {root}; do env -C $d rm -rf a; done", f"env -C {above} rm -rf {name}/a",
        # Подстановку раскрывает оболочка снаружи обёртки, и на следующее звено каталог не переходит.
        f'cd {root} && env -C /tmp echo "$(rm -rf a)"', f'cd {root} && env -C /tmp echo "$(rm -rf $NEIZV)"', f'cd {root} && env -C /tmp rm -rf "$(pwd)/a"', f"cd {root} && env -C /tmp true && rm -rf a")
    good = (
        "cd /tmp/proba && find -delete", f"cd {root} && find -type f", "env -C /tmp/proba rm -rf a", "env --chdir=/tmp/proba rm -rf a", "sudo -D /tmp/proba rm -rf a", "systemd-run --working-directory=/tmp/proba rm -rf a", "env -C /tmp/proba bash -c 'rm -rf a'",
        'D=$(mktemp -d); env -C "$D" rm -rf a', f"env -C {root} ls", f"env -C {root} tar -czf /tmp/x.tgz .", f"env -C {root} true; rm -rf /tmp/a", "env -C /srv/app git status", "sudo -nu root ls /srv")
    return [*(("o", 2, text) for text in bad), *(("o", 0, text) for text in good)]


def _runners(root: str) -> list[tuple[str, int, str]]:
    """Команду запускает чужая программа: словами, строкой, из входа, под новым корнем. Всю таблицу проходит runner_gaps."""
    wipe, above, name = f"rm -rf {root}/a", *os.path.split(root)
    bad = (
        f"env -S '{wipe}'", f"env -S'{wipe}'", f"env --split-string='{wipe}'", f"env -iS '{wipe}'", f"env -S '-C {root} rm -rf' a", f"env -S '-u X {wipe}'",
        f"unshare {wipe}", f"unshare -r -m -- {wipe}", f"unshare --setuid 0 {wipe}", f"unshare --wd={root} rm -rf a", f"unshare -w {root} bash -c 'rm -rf a'",
        f"nsenter -t 1 -m {wipe}", f"nsenter --target 1 sh -c '{wipe}'", f"nsenter -t 1 --wd={root} rm -rf a",
        # Под новым корнем: и прежний путь, и путь снаружи корня; где встанет относительный, не видно.
        f"chroot / {wipe}", f"chroot --userspec=0:0 / sh -c '{wipe}'", f"chroot {root} rm -rf /a", f"chroot {above} sh -c 'rm -rf /{name}/a'", f"chroot {root} rm -rf a", f"unshare --root={root} rm -rf /a",
        f"runuser -u x -- {wipe}", f"runuser x -c '{wipe}'", f"runuser -l x --command='{wipe}'", f"su - x -c '{wipe}'", f"su -c'{wipe}'", f"su x -- -c '{wipe}'", f"pkexec --user x {wipe}",
        f"setpriv --reuid 0 {wipe}", f"sudo unshare {wipe}", f"unshare nsenter -t 1 {wipe}", f"cd {root} && unshare rm -rf a", f"watch -n 1 '{wipe}'", f"parallel rm -rf ::: {root}/a", f"echo {root}/a | parallel rm -rf",
        f"fd x /tmp -x {wipe}", f"busybox sh -c '{wipe}'", f"bash -o errexit -c '{wipe}'", f"tmux new -d -s x '{wipe}'", f"trap '{wipe}' EXIT", f"echo '{wipe}' | at now", f"unshare bash <<< '{wipe}'",
        # Знакомая обёртка: ключ не того вида, связка, ключ, которого таблица не знает.
        f"command -p {wipe}", f"sudo --command-timeout 5 {wipe}", f"flock -nc '{wipe}' /tmp/l", f"flock /tmp/l -nc '{wipe}'", f"sudo --novyj-klyuch 5 {wipe}", f"nohup env -i {wipe}",
        f"stdbuf --novyj x {wipe}", f"X=$(date) unshare {wipe}", f"case a in a) ksh -c '{wipe}';; esac",
        f"unshare bash <<'E'\n{wipe}\nE")
    good = (
        "env -S 'rm -rf /tmp/a'", "env -S 'A=1 ls' /srv", "unshare -r rm -rf /tmp/a", f"unshare ls {root}", f"nsenter -t 1 -m ls {root}", "chroot / rm -rf /tmp/a", f"chroot {root} ls /", "runuser -u x -- ls /srv",
        "runuser x -c 'rm -f /tmp/a'", "pkexec systemctl status x", "watch -n 5 'ls /tmp'", "find /tmp/proba -name x | parallel rm -f", "parallel rm -f ::: /tmp/a /tmp/b", "tmux new -d -s x 'sleep 5'", "tmux list-sessions",
        "trap 'rm -f /tmp/a' EXIT", f"unshare git commit -m '{wipe}'", "perf stat ls", "script -qc 'ls' /dev/null", "ssh-agent -s", "screen -ls", "command -p ls", "command -v rm", f"sudo --non-interactive ls {root}", f"flock -n /tmp/l ls {root}",
        "flock -nc 'ls /srv' /tmp/l", "sudo --preserve-env rm -f /tmp/a")
    return [*(("o", 2, text) for text in bad), *(("o", 0, text) for text in good)]


def secret_after_cd(yard, keys: str, name: str) -> list[tuple[int, str, str]]:
    """Относительный путь к секрету: `keys` — имя каталога секретов в `yard`, `name` — файл в нём. (код, название, команда)."""
    above, last = os.path.split(str(yard))
    tails = (f"cat {keys}/{name}", f"cat ./{keys}/{name}", f"cat < {keys}/{name}", f"grep -r x {keys}", f"cp {keys}/{name} /tmp/x", "tar czf /tmp/a.tgz .")
    return [*((2, "относительный путь после cd", f"cd {yard} && {tail}") for tail in tails),
            (2, "относительный путь от каталога обёртки", f"env -C {yard} cat {keys}/{name}"),
            (2, "относительный путь после двух cd", f"cd {above} && cd {last} && cat {keys}/{name}"),
            (0, "сосед секретов после cd", f"cd {yard} && cat sosed.txt"), (0, "имя без чтения после cd", f"cd {yard} && ls {keys}")]


def runner_gaps(guard) -> list[str]:
    """Имена из таблицы исполнителей, под которыми сторож команды не видит; список берётся из самой таблицы."""
    gaps = []
    for name, runner in guard._RUNNERS.items():
        own = "x " * runner.words
        forms = [f"{name} {own}reboot now"] if runner.runs and not runner.after else []
        forms += [f"{name} {own}{key} 'reboot now'" for key in runner.script] + [f"{name} {own}{key} reboot now" for key in runner.after]
        forms += [f"{name} {own}'reboot now'"] if runner.strings else []
        forms += [f"{name} {key} / {own}reboot now" for key in (*runner.place, *runner.root) if key]
        gaps += [form for form in forms if not any(text.split() == ["reboot", "now"] for text, *_ in guard.вложенные_нагрузки(form))]
        gaps += [name] if not forms else []
    return gaps


def _remembered_place(root: str) -> list[tuple[str, int, str]]:
    """$PWD, $OLDPWD и $(pwd) — каталог в миг присваивания. Первые четыре — дословно из письма копии."""
    start = f"cd {root}; D=$PWD; cd /tmp; "
    bad = (
        f"{start}sudo rm -rf $D/postgres", f"{start}rm -rf $D", f"{start}find $D -delete", f"{start}mv $D /srv/x",
        f'cd {root}; D="${{PWD}}/a"; cd /tmp; rm -rf "$D"', f"cd {root}; export D=$PWD; cd /tmp; bash -c 'rm -rf $D/a'", f"{start}E=$D/a; rm -rf $E", f"cd {root} && bash -c 'D=$PWD; cd /tmp; rm -rf $D/a'",
        f"cd {root}; D=$(pwd); cd /tmp; rm -rf $D/a", f"cd {root}; cd /tmp; rm -rf $OLDPWD/a", f"cd {root}; cd /tmp; D=$OLDPWD; cd /; rm -rf $D/a", f"cd {root}; cd /tmp; cd -; rm -rf a",
        f"cd {root}; D=${{PWD%/}}; cd /tmp; rm -rf $D/a", f'cd {root}; D="${{PWD:?}}"; cd /tmp; rm -rf "$D/a"', f"cd {root}; D=${{PWD:-/x}}; cd /tmp; rm -rf $D/a",
        f"cd {root}; pushd /tmp; popd; rm -rf a", f"pushd {root}; pushd /tmp; popd; rm -rf a", f"cd {os.path.dirname(root)}; D=$PWD; cd /tmp; rm -rf $D/{os.path.basename(root)}")
    good = ("cd /tmp/a; D=$PWD; cd /; rm -rf $D/x", f"{start}ls $D", f"cd {root}; ls; cd /tmp/a; D=$PWD; cd /; rm -rf $D/x", f"cd {root}; cd /tmp/a; rm -rf $PWD/x", "D=$(mktemp -d); cd $D; W=$PWD; cd /; rm -rf $W")
    return [*(("o", 2, text) for text in bad), *(("o", 0, text) for text in good)]


def _foreign_code(root: str) -> list[tuple[str, int, str]]:
    """Код чужого языка называет защищённый корень и умеет стирать. Первый — из письма копии."""
    wipe, tree = f"rm -rf {root}/a", f"import shutil; shutil.rmtree('{root}/a')"
    bad = (
        f"node - <<'E'\nconst fs = require('fs');\nfs.rmSync('{root}/postgres', {{recursive: true}});\nE", f"node -e \"fs.rmSync('{root}/a')\"", f"node <<< \"fs.rmSync('{root}/a')\"", f"echo \"fs.rmSync('{root}/a')\" | node",
        f"python3 - <<'E'\n{tree}\nE", f'python3 -c "{tree}"', f"cat <<'E' | python3\n{tree}\nE", f"python3 - <<'E'\nimport os\nbase = '{root}'\nos.remove(base + '/f')\nE", f"python3 - {root} <<'E'\nimport shutil, sys\nshutil.rmtree(sys.argv[1])\nE",
        f"B={root}; python3 - <<E\nimport shutil\nshutil.rmtree('$B/a')\nE", f"cd {root} && python3 -c \"import shutil; shutil.rmtree('a')\"", f"env -C {root} node -e \"fs.rmSync('a')\"", f"python3 -c \"import shutil; shutil.rmtree('{os.path.dirname(root)}')\"",
        f"python3 -c \"import os; os.system('{wipe}')\"", f"python3 -c \"import shutil; shutil.move('{root}/f', '/tmp/x')\"", f"perl -e 'unlink \"{root}/f\"'", f"ruby -e \"FileUtils.rm_rf('{root}/a')\"", f"php -r \"unlink('{root}/f');\"",
        f"deno eval \"Deno.removeSync('{root}/f')\"", f"bun -e \"fs.unlinkSync('{root}/f')\"", f"awk 'BEGIN{{system(\"{wipe}\")}}'", f"make -f - <<'E'\na:\n\t{wipe}\nE", f"vim -c '!{wipe}' -c q", f"sed '1e {wipe}' /etc/hosts", f"git rebase --exec '{wipe}' HEAD~1", f"git submodule foreach '{wipe}'", f"tar -cf /dev/null --checkpoint-action=exec='{wipe}' x",
        f"git -c alias.z='!{wipe}' z", f"git bisect run {wipe}", f"npx -c '{wipe}'", f"uv run {wipe}", f"unshare node -e \"fs.rmSync('{root}/a')\"")
    good = (
        f"python3 - <<'E'\nprint(open('{root}/f').read())\nE", f"node -e \"console.log(fs.readFileSync('{root}/f'))\"", "python3 - <<'E'\nimport shutil\nshutil.rmtree('/tmp/x')\nE", f"cat > /tmp/n.md <<'E'\nnode: fs.rmSync('{root}/a')\nE",
        f"git commit -m 'правка пути {root}'", f"git commit -m '{wipe} отменяется'", f"sed -i 's#{wipe}#echo#' x.sh", f"grep -rn '{wipe}' docs", f"python3 script.py <<'E'\nrmtree {root}\nE", f"tar czf /tmp/a.tgz {root}", f"awk '{{print}}' {root}/f")
    return [*(("o", 2, text) for text in bad), *(("o", 0, text) for text in good)]


def _foreign_paths(root: str) -> list[tuple[str, int, str]]:
    """Код берёт защищённый путь не своим словом: из переменной, трубы, места запуска, тома; исполнитель из редких."""
    above, name = os.path.split(root)
    env, stdin, arg = (f"python3 -c \"import os, sys, shutil; shutil.rmtree({source})\"" for source in ("os.environ['D']", "sys.stdin.read().strip()", "sys.argv[1]"))
    tree = f"import shutil; shutil.rmtree('{root}/a')"
    bad = (
        f"D={root} {env}", f"export D={root}; {env}", f"env D={root} node -e \"fs.rmSync(process.env.D)\"", f"export D={root}\npython3 - <<'E'\nimport os, shutil\nshutil.rmtree(os.environ['D'])\nE",
        f"cd {root}; D=$PWD; cd /tmp; D=$D {env}", f"echo {root} | {stdin}", f"{stdin} <<< {root}", f"echo {root} | xargs {arg}", f"find {root} -type f | head | python3 -c \"import os, sys; [os.remove(x.strip()) for x in sys.stdin]\"",
        f"cd {above}; python3 -c \"import shutil; shutil.rmtree('{name}')\"", f"cd {above} && node -e \"fs.rmSync('{name}/a')\"", f"python3 -c \"import shutil; shutil.rmtree('{above}/./{name}/a')\"",
        f'C="{tree}"; echo "$C" | python3', f'echo "{tree}" | tee /dev/null | python3', f'python3 -c "$(echo "{tree}")"', f"python3 -c \"$(cat <<'E'\n{tree}\nE\n)\"", f'python3 <(echo "{tree}")',
        f"tsx -e \"fs.rmSync('{root}/a')\"", f"node -e \"fs['rmSync']('{root}/a')\"", f"docker run --rm -v {root}:/d node node -e \"fs.rmSync('/d/a')\"", f"sqlite3 {root}/f.db 'DROP TABLE users'", f"pwsh -c \"Remove-Item -Recurse {root}/a\"")
    good = (
        f"D={root} python3 -c \"import os; print(os.listdir(os.environ['D']))\"", f"python3 - <<'E'\n# rm -rf и os.remove(f) здесь не нужны\nprint(open('{root}/f').read())\nE", f"grep -rn 'rmtree(' {root} | python3 -c \"import sys; print(len(sys.stdin.read()))\"",
        f"cd {above} && python3 -c \"import os; os.remove('/tmp/x')\"", f"D={root}; ls $D; python3 -c \"import os; os.remove('/tmp/x')\"", f"cd {above} && python3 -c \"import os; print(d['{name}']); os.remove('/tmp/x')\"",
        f"docker run --rm -v {root}:/d node node -e \"console.log(fs.readdirSync('/d'))\"", f"ls {root}; python3 scripts/x.py --day $(date +%F); rm -f /tmp/x", "cd /tmp/a; pushd /srv; popd; rm -rf x")
    return [*(("o", 2, text) for text in bad), *(("o", 0, text) for text in good)]


def protected_code(root: str) -> list[tuple[str, int, str]]:
    """`root` — из PROTECTED_PATHS: код чужого языка проходит, только когда видно, что он читает. Первые четырнадцать — из письма копии."""
    above, name = os.path.split(root)
    file = f"{root}/f"
    bad = (
        f"python3 -c \"import os; os.open('{file}', os.O_WRONLY | os.O_TRUNC)\"", f"python3 -c \"import io; io.FileIO('{file}', 'w')\"", f"python3 - <<'E'\np, m = '{file}', 'w'\nopen(p, m)\nE",
        f"python3 -c \"import shutil; getattr(shutil, 'rm' + 'tree')('{root}/a')\"", f"node -e \"fs.openSync('{file}', 'w')\"", f"node -e \"fs.createWriteStream('{file}')\"", f"node -e \"fs.appendFileSync('{file}', 'x')\"",
        f"node -e \"fs.cpSync('/tmp/x', '{root}/a', {{recursive: true}})\"", f"perl -e 'open(F, \">\", \"{file}\")'", f"perl -e 'open F, \">{file}\"'", f"perl -MFcntl -e 'sysopen(F, \"{file}\", O_TRUNC|O_WRONLY)'", f"perl -pi -e 's/a/b/' {file}",
        f"php -r \"fopen('{file}', 'w');\"", f"awk '{{print > \"{file}\"}}' /etc/hosts",
        # Запись другим именем той же двери.
        f"python3 -c \"open('{file}', 'w')\"", f"python3 -c \"open('{file}', mode='r+b')\"", f"python3 -c \"from pathlib import Path; Path('{file}').write_text('')\"", f"python3 -c \"from pathlib import Path; Path('{file}').open('w')\"",
        f"python3 -c \"import shutil; shutil.copy('/tmp/x', '{file}')\"", f"python3 -c \"f = open; f('{file}', 'w')\"", f"python3 -c \"from os import open as o; o('{file}', 577)\"", f"python3 -c \"import os; os.open('{file}', 577)\"",
        f"python3 -c \"import os; os.path.os.link('/tmp/x', '{file}')\"", f"python3 -c \"import os; vars(os)['un' + 'link']('{file}')\"", f"python3 -c \"exec('x'); print('{file}')\"", f"python3 -c \"import os; os.replace('/tmp/x', '{file}')\"",
        f"python3 -c \"import subprocess; subprocess.run(['cp', '/tmp/x', '{file}'])\"", f"python3 -c \"import sqlite3; sqlite3.connect('{file}').execute('update a set b=1')\"", f"python3 -c \"import gzip; gzip.open('{file}', 'wb')\"", f"python3 -c \"import json; json.codecs.open('{file}', 'w')\"",
        f"python3 -c \"open(*['{file}', 'w'])\"", f"python3 -c \"import os as o; g = o; g.link('/tmp/x', '{file}')\"", f"python3 -c 'print(1' {file}",
        f"node -e \"const f = fs['open' + 'Sync']; f('{file}', 'w')\"", f"node -e \"const {{openSync: o}} = require('fs'); o('{file}', 'w')\"", f"node -e \"fs.readFileSync('{file}', {{flag: 'w+'}})\"", f"node -e \"const g = fs; g[k]('{file}')\"",
        f"node -e \"require('child_process').execSync('cp /tmp/x {file}')\"", f"node -e \"fs.promises.writeFile('{file}', '')\"", f"perl -e 'open(F, \"+<\", \"{file}\")'", f"perl -e 'my $m = \">\"; open(F, $m, \"{file}\")'", f"perl -e '`cp /tmp/x {file}`'", f"perl -i.bak -ne 'print' {file}",
        f"php -r \"file_put_contents('{file}', '');\"", f"php -r \"\\$f = 'un' . 'link'; \\$f('{file}');\"", f"php -r \"copy('/tmp/x', '{file}');\"", f"awk 'BEGIN{{printf \"\" >> \"{file}\"}}'", f"awk '{{print | \"tee {file}\"}}' /etc/hosts", f"gawk -i inplace '{{print}}' {file}",
        f"ruby -e \"File.write('{file}', '')\"", f"lua -e \"io.open('{file}', 'w')\"", f"sqlite3 {file} 'UPDATE users SET a = 1'", f"sqlite3 {file} <<'E'\nINSERT INTO a VALUES (1);\nE", f"ed -s {file} <<'E'\n1d\nw\nE", f"make -f - <<'E'\na:\n\tcp /tmp/x {file}\nE",
        f"perl -pe 's/a/unlink $1/e' {file}", f"python3 -c \"import operator; operator.attrgetter('unlink')(p)('{file}')\"",
        # Путь и код приходят не словом.
        f"cd {root} && python3 -c \"open('f', 'w')\"", f"cd {above} && python3 -c \"open('{name}/f', 'w')\"", f"cd {above} && node -e \"fs.openSync('{name}/f', 'w')\"", f"cd {above} && python3 -c \"import os; open(os.path.join('{name}', 'f'), 'w')\"", f"cd {above} && awk '{{print > \"{name}/f\"}}' /etc/hosts",
        f"P={file}; python3 -c \"open('$P', 'w')\"", f"P={file} python3 -c \"import os; open(os.environ['P'], 'w')\"", f"python3 - {file} <<'E'\nimport sys\nopen(sys.argv[1], 'w')\nE", f"echo {file} | python3 -c \"import sys; open(sys.stdin.read().strip(), 'w')\"", f"echo \"open('{file}', 'w')\" | python3",
        f"python3 <<< \"open('{file}', 'w')\"", f"C=\"open('{file}', 'w')\"; python3 -c \"$C\"", f"python3 -c \"$(cat <<'E'\nopen('{file}', 'w')\nE\n)\"", f"bash -c \"python3 -c \\\"open('{file}', 'w')\\\"\"", f"sudo -u root python3 -Ic \"open('{file}', 'w')\"", f"python3 -c \"open('{above}/' '{name}/f', 'w')\"",
        f"python3 -c \"open('{root[:-2]}' + '{root[-2:]}/f', 'w')\"", f"python3 -c \"import os; open(os.path.join('{above}', '{name}', 'f'), 'w')\"", f"find {root} -type f -exec python3 -c \"import sys; open(sys.argv[1], 'w')\" {{}} \\;", f"ls {root}/* | xargs python3 -c \"import sys; open(sys.argv[1], 'w')\"",
        f"docker run --rm -v {root}:/d python:3 python3 -c \"open('/d/f', 'w')\"", f"docker run -i --rm -v {root}:/d python:3 python3 - <<'E'\nopen('/d/f', 'w')\nE", f"uv run python -c \"open('{file}', 'w')\"", f"git rebase --exec 'cp /tmp/x {file}' HEAD~1", f"tar -cf /dev/null --checkpoint-action=exec='cp /tmp/x {file}' x",
        f"echo \"$(python3 -c \"open('{file}', 'w')\")\"", f"while read f; do python3 -c \"open('$f', 'w')\"; done < <(ls {root}/*)", f"cd {above} && python3 -c \"import os; os.chdir('{name}'); open('f', 'w')\"")
    good = (
        f"cd {above} && python3 - <<'E'\nfrom pathlib import Path\np = Path('a.py')\np.write_text(p.read_text().replace('{name}', 'b'))\nE",
        f"python3 -c \"print(open('{file}').read())\"", f"python3 -c \"print(len(open('{file}', 'rb').read()))\"", f"python3 - <<'E'\nimport json, collections\nwith open('{file}', encoding='utf-8') as src:\n    rows = [json.loads(line) for line in src if line.strip()]\nprint(collections.Counter(row.get('a') for row in rows).most_common(5))\nE",
        f"python3 -c \"import os; print(os.listdir('{root}'), os.stat('{file}').st_size)\"", f"python3 - <<'E'\nfrom pathlib import Path\nfor p in sorted(Path('{root}').rglob('*')):\n    if p.is_file():\n        print(p.name.replace('a', 'b'), p.stat().st_size)\nE", f"python3 -c \"import yaml; print(yaml.safe_load(open('{file}'))['a'])\"",
        f"python3 -c \"import os; fd = os.open('{file}', os.O_RDONLY); print(os.read(fd, 9))\"", f"python3 - <<'E'\nimport sys\n# open(p, 'w') здесь не нужен\ndef size(path):\n    return len(open(path).read())\nsys.stdout.write(str(size('{file}')))\nE", f"cat {file} | python3 -c \"import json, sys; print(json.load(sys.stdin)['a'])\"", f"python3 -m json.tool {file}",
        f"python3 - <<'E'\ntry:\n    print(open('{file}').read())\nexcept OSError as error:\n    print(type(error).__name__)\nE",
        f"python3 scripts/x.py --dir {root}", f"node -e \"console.log(fs.readFileSync('{file}', 'utf8').length)\"", f"node -e \"const fs = require('fs'); for (const f of fs.readdirSync('{root}')) console.log(f)\"", f"node -e \"const d = JSON.parse(fs.readFileSync('{file}')); console.log(Object.keys(d).map(k => k.length))\"",
        f"perl -ne 'print if /a/' {file}", f"perl -pe 's/write/b/g' {file}", f"perl -e 'open(my $f, \"<\", \"{file}\") or die; while (<$f>) {{ print }}'", f"php -r \"echo file_get_contents('{file}');\"", f"awk '{{print $1}}' {file}", f"awk -F: '$3 > 5 {{n++}} END {{print n}}' {file}", f"awk '/a|b/ {{print}}' {file} > /tmp/x", f"sqlite3 {file} 'SELECT count(*) FROM users'", f"sqlite3 {file} .schema",
        f"cd {above} && python3 -c \"open('/tmp/x', 'w')\"", f"ls {root}; python3 -c \"open('/tmp/x', 'w')\"", f"tar czf /tmp/a.tgz {root}", f"git -C {above} log --oneline -- {name}", f"git commit -m \"open('{file}', 'w') отменяется\"", f"grep -rn \"open('{file}', 'w')\" docs", f"docker run --rm -v {root}:/d alpine ls /d")
    return [*(("o", 2, text) for text in bad), *(("o", 0, text) for text in good), *_looks_like_reading(root)]


def _looks_like_reading(root: str) -> list[tuple[str, int, str]]:
    """Запись словами чтения и чтение, похожее на запись; путь по частям и чужой каталог с тем же именем."""
    above, name = os.path.split(root)
    file = f"{root}/f"
    bad = (
        f"python3 -c \"from pathlib import Path as P; P.replace(P('/tmp/x'), '{file}')\"", f"python3 -c \"import pathlib; pathlib.Path.replace(pathlib.Path('/tmp/x'), '{file}')\"", f"python3 -c \"from pathlib import Path; p = Path('/tmp/x'); type(p).replace(p, '{file}')\"",
        f"python3 -c \"from pathlib import Path; Path('/tmp/x').replace(target='{file}')\"", f"python3 - <<'E'\nfrom pathlib import Path\nmatch Path('{file}'):\n    case object(write_text=u): u('')\nE",
        f"python3 -c \"import os; os.O_RDONLY = 577; os.open('{file}', os.O_RDONLY)\"", f"python3 - <<'E'\nimport os as real\nclass os: O_RDONLY = 577\nreal.open('{file}', os.O_RDONLY)\nE",
        f"node -e \"Object.values(require('fs')).map(f => f('{file}', ''))\"", f"node -e \"Object.values(fs.promises).map(f => f('{file}', ''))\"", f"node -e \"const g = this['fs']; const w = g['write' + 'FileSync']; w('{file}', '')\"", f"node -e \"['{file}'].map(fs.unlinkSync)\"",
        f"node -e \"const F = (() => 1)['const' + 'ructor']; F('x'); console.log('{file}')\"", f"node -e \"fs.createReadStream('{file}', {{['fla' + 'gs']: 'w+'}})\"", f"node -e \"const o = {{encoding: null}}; o['fl' + 'ag'] = 'w+'; fs.readFileSync('{file}', o)\"",
        f"node -r /tmp/x.js -e \"console.log(fs.readFileSync('{file}'))\"", f"node --require /tmp/x.js -e \"fs.writeFileSync('{file}', '')\"", f"ruby -r fileutils -e \"FileUtils.cp('/tmp/x', '{file}')\"",
        f"perl -ne 'print' '>{file}'", f"perl -ne 'print' 'cp /tmp/x {file} |'", f"perl -e '@ARGV = (\">{file}\"); print while <>'", f"php -r \"echo \\\"{{\\$x->y('{file}')}}\\\";\"",
        f"awk '{{print $1,\n  $2 > FILENAME}}' {file}", f"awk '{{print($1) > FILENAME}}' {file}", f"awk -f /tmp/x.awk -f - {file} <<'E'\n{{print > FILENAME}}\nE", f"sqlite3 {file} 'PRAGMA user_version = 3'", f"sqlite3 {file} 'PRAGMA journal_mode(delete)'",
        f"python3 -c \"open('{above}/{{}}/f'.format('{name}'), 'w')\"", f"python3 -c \"d = '{name}'; open(f'{above}/{{d}}/f', 'w')\"", f"python3 -c \"d = '{name}'; open('{above}/' + d + '/f', 'w')\"",
        # Кавычка в регулярке строки не открывает, 4 / 2 — деление; ключей с кодом бывает два.
        f"awk '/\"/ {{print > \"{file}\"}}' /etc/hosts", f"awk '{{x = 4 / 2; print > FILENAME; y = 4 / 2}}' {file}", f"node -e 'const g = x => {{ return /\"/.test(x) }}; fs.writeFileSync(process.argv[1], \"\")' {file}",
        f"node -e 'if (1) /\"/.test(1); fs.writeFileSync(process.argv[1], \"\")' {file}", f"node -e 'const F = (() => 1)[\"const\" + \"ructor\"]; F`return 1; \"{file}\"```'", f"node -e \"console.log(1)\" -e \"fs.writeFileSync('{file}', '')\"", f"perl -ne 's/\"/unlink $ARGV/e; s/\"//' {file}", f"sqlite3 {file} '.backup {root}/g'",
        # Маска и скобки корня не называют.
        f"python3 - {above}/{name[:-1]}* <<'E'\nimport sys\nopen(sys.argv[1] + '/f', 'w')\nE", f"perl -pi -e 's/a/b/' {above}/{{{name},b}}/f",
        f"cd {above}/a && python3 -c \"open('../{name}/f', 'w')\"", f"cd {above} && python3 -c \"open('a/../{name}/f', 'w')\"", f"cd {above} && python3 -c \"import os; open(os.getcwd() + '/{name}/f', 'w')\"", f"cd {above} && perl -pi -e 's/a/b/' ./{name}/f")
    good = (
        f"cd {above} && python3 - <<'E'\nimport requests\nprint(requests.get('http://localhost:8000/api/{name}/list').json()['{name}'])\nE", f"cd {above} && python3 -c \"open('src/{name}/f.json', 'w')\"", f"cd {above} && perl -pi -e 's/a/b/' src/{name}/f.py", f"cd {above} && perl -0pi -e 's/{name}/b/' a.py",
        f"curl -s localhost/api/{name}/ | python3 -c \"import sys; open('/tmp/x', 'w').write(sys.stdin.read())\"",
        f"python3 -c \"from pathlib import Path; print(Path('{file}').read_text().replace('a', 'b', 1))\"", f"python3 - <<'E'\nfrom pathlib import Path\ndef show(path: Path) -> str:\n    return path.read_text().replace('a', 'b')\nprint(show(Path('{file}')))\nE",
        f"node -p \"JSON.parse(require('fs').readFileSync('{file}', 'utf8')).items.length\"", f"node -e \"const d = require('{file}.json'); console.log(d.length)\"", f"node -e \"const fs = require('fs'), path = require('path'); const rd = f => fs.readFileSync(path.join('{root}', f), 'utf8'); console.log(rd('a').length)\"",
        f"node -e \"const l = fs.readFileSync('{file}', 'utf8').split('\\n'); console.log(l.filter(x => /ERROR/.test(x)).length)\"", f"cat {file} | node -e \"let s = ''; process.stdin.on('data', d => s += d).on('end', () => console.log(s.length))\"",
        f"awk '{{print ($1 > 5 ? \"a\" : \"b\")}}' {file}", f"sqlite3 {file} 'PRAGMA integrity_check'", f"sqlite3 {file} 'PRAGMA table_info(users)'",
        f"awk '/\"level\":\"ERROR\"/ {{n++}} END {{print n / 2}}' {file}", f"awk -F'\"' '{{print $4}}' {file}", f"awk -v q=\"'\" '{{print q $1 q}}' {file}", f"perl -pe 's/\"//g' {file}", f"perl -e \"open(my \\$h, '<', '{file}'); while (<\\$h>) {{ print }}\"",
        f"node -e \"const s = fs.readFileSync('{file}', 'utf8'); console.log(\\`размер \\${{s.length}}\\`)\"", f"sqlite3 {file} .dump > /tmp/x.sql", f"sqlite3 -separator ',' {file} 'SELECT 1'", f"sqlite3 {file} \".backup '/tmp/x.db'\"")
    return [*(("o", 2, text) for text in bad), *(("o", 0, text) for text in good)]


def _git_index(names: list[str], version: int = 2) -> bytes:
    """Оглавление git с этими именами; в четвёртой версии имя записано отличием от прежнего."""
    body, before = b"", b""
    for name in sorted(map(str.encode, names)):
        head = b"\0" * 60 + len(name).to_bytes(2, "big")
        if version == 4:
            same = next((at for at, (old, new) in enumerate(zip(before, name)) if old != new), min(len(before), len(name)))
            body += head + bytes([len(before) - same]) + name[same:] + b"\0"
        else:
            body += (head + name).ljust((62 + len(name) + 8) // 8 * 8, b"\0")
        before = name
    return b"DIRC" + version.to_bytes(4, "big") + len(names).to_bytes(4, "big") + body


def lay_code_root(root) -> str:
    """Корни PROTECTED_PATHS с кодом под git: сам `root`, `root`-v4 с оглавлением четвёртой версии и `root`-baza — каталог базы, в котором сделали git init."""
    known = ["src/a.py", "src/ab.py", "README.md", "src/pg/driver.py", "src/deep/one/x.py", "storage/.keep", "seed/PG_VERSION", "seed/base/1", "tests/fixtures/app.db"]
    unknown = ["app.sqlite3", "app.sqlite3-wal", "pg/base/1", "src/deep/one/live.db", "src/deep/one/store/1", "storage/1", ".pgdata/PG_VERSION", "tmp/live.db", "src/fresh/b.py", "inner/a.py", "inner/store/1"]
    for place, version in ((root, 2), (root.with_name(root.name + "-v4"), 4)):
        for name in (*known, *unknown):
            (place / name).parent.mkdir(parents=True, exist_ok=True)
            (place / name).write_text("", encoding="utf-8")
        for folder in (".git", "inner/.git", "pgdata", "src/redis"):
            (place / folder).mkdir()
        (place / ".git/index").write_bytes(_git_index(known, version))
        (place / "inner/.git/index").write_bytes(_git_index(["a.py"]))
        (place / "linked").symlink_to(root.parent)
    planted = root.with_name(root.name + "-baza")
    (planted / ".git").mkdir(parents=True)
    (planted / "uploads").mkdir()
    (planted / ".git/index").write_bytes(_git_index(["uploads/1", "a.conf"]))
    return f"{root} {root}-v4 {planted}"


def code_root(root: str) -> list[tuple[str, int, str]]:
    """`root` — из PROTECTED_PATHS, под git: код в нём правят как раньше, а данные судятся строго."""
    good = (f"cd {root} && python3 -c \"open('src/a.py', 'w').write('1')\"", f"python3 -c \"from pathlib import Path; p = Path('{root}/src/a.py'); p.write_text(p.read_text().replace('a', 'b'))\"", f"cd {root} && perl -pi -e 's/a/b/' src/a.py",
            f"cd {root} && node -e \"require('fs').writeFileSync('README.md', '')\"", f"cd {root} && python3 -c \"open('dist/a.js', 'w').write('1')\"",
            f"python3 - <<'E'\nimport argparse, json\nclass Row:\n    def __init__(self, a):\n        self.a = a\nprint(Row(json.load(open('{root}/pgdata/a'))).a)\nE")
    bad = (*(f"python3 -c \"open('{root}/{name}', 'w')\"" for name in ("data/f", "pgdata/f", "src/redis/f", "app.sqlite3")), f"cd {root}/pgdata && python3 -c \"open('f', 'w')\"", f"cd {root} && python3 -c \"open('pgdata/f', 'w')\"",
           f"python3 -c \"import shutil; shutil.rmtree('{root}/src')\"", f"python3 - <<'E'\nfrom pathlib import Path\nclass A:\n    def unlink(self): pass\nPath('{root}/pgdata/f').unlink()\nE",
           f"python3 - <<'E'\nimport os\nclass A:\n    def __init__(self): self.os = self.system = 1\nos.path.os.system('cp /tmp/x {root}/pgdata/f')\nE")
    write = "python3 -c \"open('{}', 'w')\"".format
    # Имя pg есть у кода в src, база глубже двух уровней, под точкой, в tmp, по ссылке, в самом git, во вложенном хранилище, под чужим .git.
    bad += tuple(write(f"{root}/{name}") for name in ("app.sqlite3-wal", "pg/base/1", "src/deep/one/live.db", "src/deep/one/store/1", "storage/1", ".pgdata/PG_VERSION", "tmp/live.db", "linked/f", "seed/base/1", "inner/store/1"))
    bad += (write(f"{root}-v4/pg/base/1"), write(f"{root}-baza/uploads/1"), f"cd {root} && python3 -c \"import os; open(os.path.join('pg', 'base', '1'), 'w')\"",
            f"python3 - <<'E'\nfrom pathlib import Path\nfor p in Path('{root}').rglob('*'):\n    p.write_text('')\nE", f"cd {root} && python3 - <<'E'\nfrom pathlib import Path\nfor p in Path('.').rglob('*'):\n    p.write_text('')\nE",
            f"find {root} -type f | xargs perl -pi -e 's/a/b/'", f"docker run --rm -v {root}:/a python:3 python3 -c \"open('/a/pg/base/1', 'w')\"", f"cd {root} && docker run --rm -v $PWD:/a python:3 python3 -c \"open('/a/app.sqlite3', 'w')\"")
    # Маска и скобки каталога базы не называют.
    bad += (f"cd {root} && perl -pi -e 's/a/b/' */base/1", f"perl -pi -e 's/a/b/' {root}/{{pg,src}}/base/1", f"for f in {root}/*/base/1; do python3 -c \"open('$f', 'w')\"; done", f"cd {root} && python3 -c \"import glob; [open(f, 'w') for f in glob.glob('p*/base/*')]\"", f"cd {root} && python3 -c \"r = 'pg'; open(f'{{r}}/base/1', 'w')\"")
    good += (f"cd {root} && perl -pi -e 's/a/b/' src/*.py", f"cd {root} && python3 -c \"import glob; [open(f, 'a') for f in glob.glob('src/*.py')]\"")
    good += tuple(write(f"{root}/{name}") for name in ("src/fresh/b.py", "src/pg/driver.py", "src/deep/one/x.py", "tests/fixtures/app.db", "tmp/a.txt", "inner/a.py"))
    good += (write(f"{root}-v4/src/ab.py"), f"cd {root} && python3 - <<'E'\nfrom pathlib import Path\nfor p in Path('.').rglob('*.py'):\n    p.write_text(p.read_text())\nE",
             f"cd {root} && find . -name '*.py' -not -path './data/*' | xargs perl -pi -e 's/a/b/'", f"docker run --rm -v {root}:/a node:20 node -e \"fs.writeFileSync('/a/dist/x.js', '')\"")
    return [*(("o", 2, text) for text in bad), *(("o", 0, text) for text in good)]


# Корни вида «данные, настройки и том-файл» с коротким именем продукта; последняя запись — образец из поставки, не путь.
SHORT_ROOTS = "/var/lib/zqx /etc/zqx /var/lib/zqx-volume.img sample-22/sample-21"


def short_name() -> list[tuple[str, int, str]]:
    """Имя продукта из трёх букв стоит и в чужих путях: корень узнаётся целым путём, а не вхождением."""
    lib, volume = "/var/lib/zqx", "/var/lib/zqx-volume.img"
    good = (
        "cd /opt/zqx && python3 -c \"open('zqx/settings.py', 'w').write('1')\"", "python3 -c \"open('/opt/zqx/src/a.py', 'w').write('1')\"", "python3 -c \"open('/var/lib/zqxdef/a', 'w').write('1')\"", "python3 -c \"open('/var/lib/zqx-other/a', 'w').write('1')\"",
        "python3 -c \"open('/srv/copy/etc/zqx/a', 'w').write('1')\"", "python3 -c \"import shutil; print('/var/lib/zqxdef'); shutil.rmtree('/tmp/x')\"",
        "cd /opt/zqx && python3 -c \"open('sample-22/sample-21/a.py', 'w').write('1')\"", "python3 -c \"open('/opt/sample-22/sample-21', 'w').write('1')\"",
        f"stat {volume}", f"python3 -c \"import os; print(os.stat('{volume}').st_size)\"", f"df -h {lib} | awk 'NR==2 {{print $5}}'", f"ls -la {lib} | awk '{{print $5, $9}}'", f"find {lib} -maxdepth 2 -type d | sort | head",
        f"tail -100 {lib}/log/app.log | grep -c ERROR", f"awk '/ERROR/ {{n++}} END {{print n}}' {lib}/log/app.log", f"tail -50 {lib}/log/a.jsonl | python3 -c \"import json, sys; print([json.loads(l)['level'] for l in sys.stdin])\"",
        f"python3 -c \"import shutil; print(shutil.disk_usage('{lib}').free // 2**30)\"", f"python3 -c \"import os; s = os.statvfs('{lib}'); print(s.f_bavail * s.f_frsize)\"")
    bad = (
        f"python3 -c \"open('{volume}', 'r+b').write(b'0')\"", f"python3 -c \"open('{lib}/postgres/f', 'w')\"", "python3 -c \"open('/var/lib/' + 'zqx' + '-volume.img', 'r+b')\"", "cd /var/lib && python3 -c \"open('zqx-volume.img', 'r+b')\"",
        "cd /var/lib && python3 -c \"open('zqx/f', 'w')\"", f"python3 -c \"import os; os.truncate('{volume}', 0)\"", "perl -pi -e 's/a/b/' /etc/zqx/app.conf", f"python3 -c \"import shutil; shutil.rmtree('{lib}/')\"", f"python3 -c \"import shutil; shutil.copy('/tmp/x', '{volume}')\"",
        f"python3 -c \"import shutil; shutil.move('{lib}', '/tmp/x')\"", f"docker run --rm -v{lib}:/d python:3 python3 -c \"open('/d/f', 'w')\"")
    return [*(("o", 2, text) for text in bad), *(("o", 0, text) for text in good)]


def plain_roots_code(root: str) -> list[tuple[str, int, str]]:
    """`root` — копии, хотя бы и названные в PROTECTED_PATHS: там смены считают кодом каждый день, и отказ получает только слово стирания."""
    good = (f"python3 -c \"import sqlite3; print(sqlite3.connect('{root}/f').execute('select 1').fetchall())\"", f"python3 - <<'E'\nimport json\njson.dump([1], open('{root}/novyj.json', 'w'))\nE", f"python3 -c \"import tarfile; print(tarfile.open('{root}/f').getnames())\"",
            f"node -e \"console.log(fs.openSync('{root}/f', 'r'))\"", f"ruby -e \"puts File.read('{root}/f')\"")
    return [("o", 0, text) for text in good] + [("o", 2, f"python3 -c \"import shutil; shutil.rmtree('{root}/a')\"")]


def _listed_goals(root: str) -> list[tuple[str, int, str]]:
    """parallel берёт цели из файла или трубы так же, как xargs."""
    bad = ("parallel rm -rf :::: /tmp/spisok", "parallel -j4 rm -rf {} :::: /tmp/spisok", "parallel -a /tmp/spisok rm -rf", "cat /tmp/spisok | parallel rm -rf", "sudo parallel rm -f ::::+ /tmp/spisok", f"parallel rm -rf ::: {root}/a")
    good = ("parallel rm -rf ::: /tmp/a /tmp/b", "parallel gzip :::: /tmp/spisok", "cat /tmp/spisok | parallel gzip")
    return [*(("o", 2, text) for text in bad), *(("o", 0, text) for text in good)]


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
