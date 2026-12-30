"""Случаи пробы сторожа: запись во входящие и журнал согласий, когда путь стоит в переменной."""
import os
import pathlib
import tempfile


def check(run, guard) -> tuple[int, int]:
    """Путь ко входящим и журналу согласий в переменной судится как написанный буквально.

    Отметка прочитанного через переменную свободна, только когда каждое её значение известно и
    называет .txt прямо во входящих; неизвестное значение рядом с этими каталогами — отказ,
    а вдали от них новых отказов не даёт. Команды подаются судье текстом и не исполняются.
    """
    with tempfile.TemporaryDirectory(prefix="проба-согласий-переменной-") as yard:
        logs = pathlib.Path(yard, "log")
        inbox, done = logs / "inbox", logs / "inbox" / "обработано"
        done.mkdir(parents=True)
        for f in (inbox / "a.txt", inbox / "b.txt", done / "old.txt"):
            f.write_text("да", encoding="utf-8")
        log = logs / "confirmations.jsonl"
        log.write_text("{}\n", encoding="utf-8")
        install, harness = pathlib.Path(yard, "install.conf"), pathlib.Path(yard, "harness.conf")
        install.write_text(f'LOG_DIR="{logs}"\nAUTONOMY="semi"\n', encoding="utf-8")
        harness.write_text("", encoding="utf-8")
        env = dict(os.environ, HARNESS_INSTALL_CONF=str(install), HARNESS_CONF=str(harness))
        for name in ("D", "L", "J", "T", "C", "A", "f", "OUT", "NO_SUCH_VALUE"):
            env.pop(name, None)
        many = " ".join(f"{inbox}/{n}.txt" for n in range(guard._MAX_READINGS))
        writes = [
            "cp /tmp/x $D/n.txt", "echo x > $D/n.txt", "echo x >> ${D}/n.txt", 'cp /tmp/x "$D"/n.txt',
            "cp /tmp/x $D", "mv /tmp/x $D/обработано/", "mv $D/a.txt /tmp/", "rm $D/a.txt", "rm -r $D",
            "printf x | tee $D/n.txt", "dd if=/tmp/x of=$D/n.txt", "install -m 644 /tmp/x $D/n.txt",
            "ln -s /tmp/x $D/n.txt", "rsync /tmp/x $D/", "truncate -s0 $D/a.txt", "sed -i s/a/b/ $D/a.txt",
            "cd $D && cp /tmp/x n.txt", 'cd "$D"; echo x > n.txt', "(cd $D; rm a.txt)",
            "cd $D; cd /tmp; cd -; cp /tmp/x n.txt", "T=$D/n.txt; cp /tmp/x $T", 'bash -c "cp /tmp/x $D/n.txt"',
        ]
        cases = [(2, f"D=<входящие>; {w}", f"D={inbox}; {w}") for w in writes]
        cases += [
            (2, "export D", f"export D={inbox}; cp /tmp/x $D/n.txt"),
            (2, "D=… && cp", f"D={inbox} && cp /tmp/x $D/n.txt"),
            (2, "каталог журналов в переменной", f"L={logs}; cp /tmp/x $L/inbox/n.txt"),
            (2, "журнал согласий: имя целиком в переменной", f"J={log}; cp /tmp/x $J"),
            (2, "журнал согласий: rm через переменную", f"J={log}; rm $J"),
            (2, "одно из двух значений — входящие", f"D=/tmp; D={inbox}; cp /tmp/x $D/n.txt"),
            (2, "цикл по каталогам, cd и относительный путь",
             f"for d in /tmp {inbox}; do cd $d; cp /tmp/x n.txt; done"),
            (2, "значений больше, чем читает разбор", f"for f in {many} {inbox}/n.txt; do cp /tmp/x $f; done"),
            (2, "входящие за пределом прочитанных значений",
             f"for d in {' '.join(f'/tmp/{n}' for n in range(guard._MAX_READINGS))} {inbox}; do cp /tmp/x $d/n.txt; done"),
            (2, "то же перенаправлением",
             f"for d in {' '.join(f'/tmp/{n}' for n in range(guard._MAX_READINGS))} {inbox}; do echo x > $d/n.txt; done"),
            (2, "команда в переменной", f"C=cp; $C /tmp/x {inbox}/n.txt"),
            (2, "обёртка в переменной", f"C=sudo; $C cp /tmp/x {inbox}/n.txt"),
            (2, "слова команды в одной переменной", f'C="cp /tmp/x"; $C {inbox}/n.txt'),
            (2, "доводы в одной переменной", f'A="/tmp/x {inbox}/n.txt"; cp $A'),
            (2, "неизвестное имя во входящих", f"read -r f; cp /tmp/x {inbox}/$f"),
            (2, "неизвестный корень перед inbox/", 'cp /tmp/x "$(dirname /tmp/y)/inbox/n.txt"'),
            (2, "неизвестное имя: rm из входящих", f"read -r f; rm {inbox}/$f"),
            (2, "имена в фигурных скобках", f"cp /tmp/a /tmp/b {inbox}/{{n.txt,m.txt}}"),
        ]
        whole = [
            f"cp -t {inbox} /tmp/x", f"cp -t{inbox} /tmp/x", f"cp -vt {inbox} /tmp/x", f"mv -t {inbox} /tmp/x",
            f"install -m 644 -t {inbox} /tmp/x", f"ln -s -t {done} /tmp/x", f"cp --target-directory={inbox} /tmp/x",
            f"cp --target-directory {inbox} /tmp/x", f"cp --targ={inbox} /tmp/x", f"D={inbox}; cp -t $D /tmp/x",
            f"cp /tmp/x {inbox}/n.txt -S .bak", f"cp -S -t/tmp /tmp/x {inbox}/n.txt", f"cp -- -t/tmp /tmp/x {inbox}/n.txt",
            f"install --strip -t {inbox} /tmp/x", f"mv -t /tmp/y {inbox}/a.txt", f"mv {inbox} /tmp/y",
            f"D={inbox}; mv $D /tmp/y", f"mv -t /tmp/y {inbox}", f"mv {logs} /tmp/y", f"rm -rf {logs}",
            f"D={inbox}; eval D=/tmp; cd $D && mv -tобработано {inbox}/a.txt",
        ]
        cases += [(2, f"цель флагом или каталог целиком: {cmd.replace(str(logs), '<журналы>')}", cmd) for cmd in whole]
        marks = [
            ("маска прямо в mv", f"mv {inbox}/*.txt {done}/"),
            ("mv -t", f"mv -t {done} {inbox}/a.txt"),
            ("mv -t и файл в переменной", f"f={inbox}/a.txt; mv -t {done}/ $f"),
            ("mv $f", f"f={inbox}/a.txt; mv $f {done}/"),
            ('mv "$f"', f'f={inbox}/a.txt; mv "$f" {done}/'),
            ("mv ${f} и каталог в переменной", f"D={inbox}; f=$D/a.txt; mv ${{f}} $D/обработано/"),
            ("mv $D/a.txt", f"D={inbox}; mv $D/a.txt $D/обработано/a.txt"),
            ("export f", f"export f={inbox}/a.txt && mv $f {done}/"),
            ("cd $D и относительные пути", f"D={inbox}; cd $D && mv a.txt обработано/"),
            ("цикл по именам", f"for f in a b; do mv {inbox}/$f.txt {done}/; done"),
            ("два значения, оба во входящих", f"f={inbox}/a.txt; mv $f {done}/; f={inbox}/b.txt; mv $f {done}/"),
        ]
        cases += [(0, f"отметка прочитанного: {name}", cmd) for name, cmd in marks]
        forged = [
            ("второе значение мимо входящих", f"f={inbox}/a.txt; f=/tmp/x.txt; mv $f {done}/"),
            ("цикл с чужим файлом", f"for f in {inbox}/a.txt /tmp/x.txt; do mv $f {done}/; done"),
            ("уход через ..", f"f=../../x; mv {inbox}/$f.txt {done}/"),
            ("$(…)", f"f=$(ls /tmp/*.txt); mv $f {done}/"),
            ("read", f"f={inbox}/a.txt; read -r f; mv $f {done}/"),
            ("read, имя внутри пути", f"read -r f; mv {inbox}/$f.txt {done}/"),
            ("eval", f"f={inbox}/a.txt; eval f=/tmp/x.txt; mv $f {done}/"),
            ("source", f"f={inbox}/a.txt; . /tmp/s.sh; mv $f {done}/"),
            ("printf -vf", f"f={inbox}/a.txt; printf -vf /tmp/x.txt; mv $f {done}/"),
            ("declare -n", f"f={inbox}/a.txt; declare -n r=f; r=/tmp/x.txt; mv $f {done}/"),
            ("f+=", f"f={inbox}/a.txt; f+=/../../x.txt; mv $f {done}/"),
            ("f[0]=", f"f={inbox}/a.txt; f[0]=/tmp/x.txt; mv $f {done}/"),
            ("маска в значении", f'f="{inbox}/*.txt"; mv $f {done}/'),
            ("пробел в значении", f'f="/tmp/x.txt /../../../../../../../..{inbox}/a.txt"; mv $f {done}/'),
            ("eval перед cd через переменную", f"D={inbox}; eval D=/tmp; cd $D && mv a.txt {done}/"),
            ("свой IFS", f"IFS=x; f=/tmp/x/../..{inbox}/a.txt; mv $f {done}/"),
            ("имя с долларом в одинарных кавычках", f"f={inbox}/a.txt; mv '$f' {done}/n.txt"),
            ("экранированный доллар", f"f={inbox}/a.txt; mv \\$f {done}/n.txt"),
            ("переменная без значения", f"mv $NO_SUCH_VALUE {done}/"),
            ("присвоение перед самой mv её доводов не меняет", f"f={inbox}/a.txt mv $f {done}/"),
            ("значений больше, чем читает разбор", f"for f in {many} /tmp/x.txt; do mv $f {done}/; done"),
        ]
        cases += [(2, f"подлог отметки: {name}", cmd) for name, cmd in forged]
        cases += [(0, f"вдали от журналов: {cmd}", cmd) for cmd in (
            "cp /tmp/x $D/n.txt", "D=$(mktemp -d); cp /tmp/x $D/n.txt; rm $D/n.txt", "read -r f; mv $f /tmp/y/",
            'D=/tmp/y; cp /tmp/x "$D"/n.txt; cd $D && echo x > n.txt', "for f in a b; do mv $f.txt /tmp/y/; done",
            "D=$(mktemp -d); mkdir $D/inbox; cp /tmp/x $D/inbox/n.txt",
            'D=$(mktemp -d -p /tmp/y); echo x > $D/inbox/n.txt; E="$(mktemp -d /tmp/y/XXXX)"; rm $E/inbox/n.txt',
            "echo x > $OUT", "eval f=/tmp/x; tee $f", "cd $D && cp a.txt b.txt")]
        cases += [
            (0, "чтение через переменную", f"D={inbox}; cat $D/a.txt; grep да $D/*.txt"),
            (0, "копия наружу", f"D={inbox}; cp $D/a.txt /tmp/y.txt"),
            (0, "копия наружу, цель флагом", f"cp -t /tmp/y {inbox}/a.txt"),
            (0, "rsync -t — время файлов, не цель", f"rsync -t {inbox}/a.txt /tmp/y"),
            (0, "очистка прочитанного", f"D={done}; rm $D/old.txt"),
            (0, "очистка прочитанного с неизвестным именем", f"read -r f; rm {done}/$f"),
            (0, "другой журнал в LOG_DIR", f"L={logs}; echo x >> $L/other.log"),
            (0, "неизвестный журнал в LOG_DIR", f"read -r n; echo x >> {logs}/$n.log"),
            (0, "путь в тексте сообщения", f'M="cp /tmp/x {inbox}/n.txt"; echo "$M"'),
        ]
        bad = 0
        for want, name, cmd in cases:
            got = run(cmd, env=env)
            bad += got != want
            print(f"  {'ок ' if got == want else 'ПЛОХО'} ждали={want} получили={got}  согласия через переменную: {name}")
        return bad, len(cases)
