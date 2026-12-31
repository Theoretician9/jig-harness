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
        *_unseen(root), *_wrapped_place(root), *_runners(root), *_remembered_place(root), *_foreign_code(root), *_foreign_paths(root),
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
