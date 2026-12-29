#!/usr/bin/env python3
"""Проба установщика: root не доверяет путям, которые меняет агент (С1, блокеры R2 и R3).

Две части. Перебор: из текста USTANOVIT.sh разбором берутся все места, где root пишет, меняет
права или исполняет по пути агента; каждое либо идёт от агента, либо названо в SAFE с причиной.
Второй перебор — значения: каждая переменная, которая попадает в файл root, названа в ROOT_VALUES
с источником и проверкой. Пустой перебор — провал. Стенды: ссылки и подмены агента на своём
временном каталоге; «файл root» в стенде доступен на запись, только пока не работает подставной
sudo. Шаги 1б, 9б и 12 идут целиком на враждебном слое установки: судится итоговый текст sudoers.

Двери: USTANOVIT_UNDER_TEST, ROOT_ACT_PATCH (как у test_root_act.py), PANEL_UNIT_UNDER_TEST,
PROCESS_LIBRARY_UNDER_TEST.

    python3 scripts/test_installer_agent_paths.py [--list]
"""
from __future__ import annotations

import getpass
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import yaml

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import test_root_act as shared  # noqa: E402

check = shared.check
PANEL_UNIT = Path(os.environ.get("PANEL_UNIT_UNDER_TEST") or HERE / "panel-unit.sh")
LIBRARY = Path(os.environ.get("PROCESS_LIBRARY_UNDER_TEST") or HERE / "lib/process_library.py")
USER = getpass.getuser()

# Команды, которые кладут файл root, и переменные, которые в него попадают: (источник, чем проверено).
ROOT_SINK = re.compile(r"записать_файл |записать_sudoers |выдать_sudoers |положить_корневую_копию |install [^|;]*(?:/etc/|/usr/local/|\$key)"
                       r"|>\s*'?(?:/etc/|\$rb_tmp|\$rights_tmp)|\bsed -i\b.*\$CONF|\bcp .* /etc/")
PASSPORT = ("install.conf, файл root, либо ответ человека", "пишет только root; пути судит путь_годен")
PACKAGE = ("пакет установщика", "root-акт сверил подпись выпуска")
OWN = ("сам установщик", "постоянная строка или mktemp root")
ROOT_VALUES = {
    **dict.fromkeys(("PROJECT_NAME", "PROJECT_DIR", "PRODUCT_PATH", "AGENT_USER", "SECRETS_DIR", "TG_TOKEN_FILE", "TG_CHAT_ID",
                     "AUTONOMY", "OWNER_TZ", "HARNESS_MODE", "STATE_DIR", "HEARTBEAT_DIR", "LOG_DIR", "RELEASE_SIGNERS_FILE",
                     "TG_CHANNEL_VARIANT", "CC_VERSION"), PASSPORT),
    **dict.fromkeys(("HARNESS_SRC", "SUDOERS_SHABLON", "sample"), PACKAGE),
    **dict.fromkeys(("CONF", "step", "key", "cron_file", "rb_tmp", "rights_tmp", "oom_dropin"), OWN),
    "V": ("install.conf либо npm view от root", "файлов агента не читает"),
    "checks_rules": ("process-library.json пакета", "--package-only и образец id в package_check_ids"),
    "own_units": ("пакет и package_check_ids", "то же; остальные имена — из текста установщика и panel/*.in"),
    "unit": ("checks-units: пакет, потолки — harness.conf агента", "--package-only; id — package_check_ids; потолок — образец"),
    "cron_body": ("cron-lines: пакет", "--package-only; строки исполняет агент"),
}
# Команды, которые сами читают harness.conf агента и кладут прочитанное в файл root.
ROOT_READS = {
    r"s/^SWAPPINESS_MAX=\\\"\\?\\([0-9]*\\).*/\\1/p": "дальше идут только цифры",
    "правило_перезагрузки '$AGENT_USER'": "из файла берётся да или нет; сам ключ лежит в файле агента — известный остаток, у него своя карточка",
}

# Пути, где агент хозяин каталога или самого имени. /tmp — общий: имя там займёт любой.
AGENT_PATH = re.compile(
    r"/home/\$\{?AGENT_USER|\$\{?(?:PROJECT_DIR|PRODUCT_PATH|LOG_DIR|HEARTBEAT_DIR|SECRETS_DIR|TG_TOKEN_FILE)\b"
    r"|/usr/local/bin/bun|\$\{?STATE_DIR\}?(?=[/\"'\s]|$)|/var/lib/harness/panel-state|/etc/harness/agent\b|/etc/harness/harness\.conf|/var/backups/harness|/tmp/")
AGENT_RUN = re.compile(r"^(?:sudo -u|запуск_от_агента|от_агента)\s")
WRITERS = r"chown|chmod|cp|mv|ln|install|mkdir|touch|tee|rm|tar|truncate|dd|rsync"
RUNNERS = r"bash|sh|python3|node|source|\.|git|npx|npm"
VERB = re.compile(rf"^(?:(?:{WRITERS}|{RUNNERS})\s|sed -i)")
SAFE = (   # (команда, причина); команды agent_dir узнаются по "$dir"
    (r"^chown -hR? ", "-h: владелец меняется у самой ссылки, не у её цели"),
    (r"^install -d .* /etc/harness/agent$", "имя лежит в /etc/harness, его меняет только root"),
    (r"^mv -T /etc/harness/harness\.conf ", "rename заменяет имя, по ссылке не идёт"),
    (r"^ln -s agent/harness\.conf /etc/harness/harness\.conf$", "имя лежит в /etc/harness"),
    (r"^(?:mkdir -p|chmod \"\$mode\") \"\$dir\"?$", "agent_dir: only_root_above отказал бы на пути агента"),
    (r"^python3 -I \"\$HARNESS_SRC/scripts/lib/process_library\.py\" (?:--package-only )?checks-units", "пути агента — только текст юнитов"),
    (r"^install -m 0644 \"\$sample\" \"\$conf\"?$", "place_harness_conf: ветка без ссылки, имя в /etc/harness"),
    (r"^ln -sf /home/\$AGENT_USER/\.bun/bin/bun /usr/local/bin/bun$", "создаётся имя в /usr/local/bin; исполняет его агент"),
)


def logical_lines(text: str):
    """(номер, функция, строка) без комментариев и тел heredoc; переносы «\\» склеены."""
    function, closing, pending, start = "", None, "", 0
    for number, line in enumerate(text.splitlines(), 1):
        if closing is not None:
            if line.strip() == closing:
                closing = None
            continue
        opened = re.match(r"^([^\s#=()]+)\(\) \{", line)
        if opened:
            function = opened[1]
        if not pending and line.lstrip().startswith("#"):
            continue
        start = start if pending else number
        pending += line.rstrip("\\") if line.endswith("\\") else line
        if line.endswith("\\"):
            continue
        if re.search(r"\b(?:sh|bash) -c '[^']*$", pending):   # тело sh -c идёт дальше
            pending += "\n"
            continue
        yield start, function, pending
        here = re.search(r"<<-?\s*['\"]?(\w+)['\"]?", pending)
        closing, pending = (here[1] if here else None), ""
        if line == "}" or (opened and line.endswith("}")):
            function = ""


def segments(line: str):
    """Простые команды строки: внутренность «делай "…"» — такие же команды."""
    checked = re.match(r'\s*проверка "\$step" "(?:[^"\\]|\\.)*"\s+"((?:[^"\\]|\\.)*)"', line)
    line = checked[1] if checked else line   # четвёртый довод — совет человеку, его не исполняют
    line = line.replace('\\"', '"').replace("\\$", "$")
    # Тело sh -c у агентской команды исполняет агент.
    line = re.sub(r"((?:sudo -u|запуск_от_агента)\s+\S+\s+(?:env\s.*?)?(?:sh|bash) -c) '[^']*'", r"\1 BODY", line)
    line = re.sub(r"^\s*[^\s=()]+\(\) \{", "", line)
    prints = re.match(r"\s*(?:printf|echo)\b", line) and not re.search(r"[^<&\d-]>>?\s*[\"']?[/$]", line)   # печать в файл — запись
    if prints or re.match(r"\s*(?:скажи|стоп|заголовок|проверка|\"[^\"]*\"$|MANUAL_LIST|FAILED_LIST|DONE_LIST)", line):
        return
    for part in re.split(r"&&|\|\||;|\||[{}]|\$\(|\)(?=\s|$)|\b(?:then|do|else)\b", line):
        part = part.strip()
        while True:
            shorter = re.sub(r"^(?:if|elif|while|!|\(|делай_тихо|делай|[A-Z_]+=(?:'[^']*'|\"[^\"]*\"|[^\s'\"]*)(?=\s))\s*", "", part)
            shorter = re.sub(r"^\"(?=\S)", "", shorter)
            if shorter == part:
                break
            part = shorter
        if part:
            yield part


def tainted_names(lines: list) -> dict[str, set]:
    """Переменные и параметры функций, несущие путь агента: «» — общие, иначе по функции."""
    names: dict[str, set] = {"": set()}
    fresh = {(function, m[1]) for _, function, line in lines for m in [re.search(r"\b(\w+)=\"\$\(mktemp", line)] if m}
    functions = {function for _, function, _ in lines if function}

    def dirty(function: str, value: str) -> bool:
        held = names[""] | names.get(function, set())
        return bool(AGENT_PATH.search(value) or any(re.search(rf"\$\{{?{re.escape(n)}(?!\w)", value) for n in held))

    while True:
        before = sum(map(len, names.values()))
        for _, function, line in lines:
            for name, value in re.findall(r"(?:^|[\s;(])(\w+)=(\"[^\"]*\"|\S+)", line):
                known = AGENT_PATH.search("$" + name) or (function, name) in fresh or value.startswith(('"$(', "$("))
                if not known and dirty(function, value):
                    names.setdefault(function, set()).add(name)
            # Под only_root_above путь — каталога root; тело через declare -f исполняет агент.
            guarded = re.search(r"\bif only_root_above [^;]*; then |запуск_от_агента \S+ bash -c \"\$\(declare -f ", line)
            for part in () if guarded else segments(line):
                word, _, rest = part.partition(" ")
                if word in functions:
                    for index, value in enumerate(re.findall(r"\"[^\"]*\"|'[^']*'|\S+", rest), 1):
                        if dirty(function, value):
                            names.setdefault(word, set()).add(str(index))
        if sum(map(len, names.values())) == before:
            return names


def agent_path_sites(text: str) -> list[tuple[int, str, str]]:
    lines = list(logical_lines(text))
    names = tainted_names(lines)
    found = []
    for number, function, line in lines:
        held = names[""] | names.get(function, set())
        touched = lambda value: bool(AGENT_PATH.search(value) or any(  # noqa: E731
            re.search(rf"\$\{{?{re.escape(n)}(?!\w)", value) for n in held))
        for part in segments(line):
            written = [target for target in re.findall(r"(?<![<&\d-])\d?>>?\s*([\"']?[/$][^\s\"']*)", part) if touched(target)]
            word = part.split()[0]   # само имя команды — файл агента
            started = bool(re.match(r"[\"']?(?:/|\$\{?\w+\}?/)[^=]*$", word)) and touched(word)
            if written or started or (touched(part) and (VERB.match(part) or AGENT_RUN.match(part))):
                found.append((number, function, ("[>] " if written else "") + part.rstrip('"').strip()))
    return found


def verdict(command: str) -> str:
    """Причина, почему место безопасно; пусто — root идёт по пути агента."""
    if command.startswith("[>] "):
        return ""
    if AGENT_RUN.match(command):
        return "исполняет агент"
    return next((why for form, why in SAFE if re.search(form, command.replace("'", ""))), "")


def case_every_site(text: str, show: bool) -> None:
    sites = agent_path_sites(text)
    if show:
        for number, function, command in sites:
            print(f"  {number:5} {function:28} {verdict(command) or 'ОПАСНО'} :: {command[:150]}")
    joined = "\n".join(command for *_, command in sites)
    anchors = ("harness.conf", "TG_TOKEN_FILE", "LOG_DIR", "/.claude", "STATE_DIR")
    check("разбор нашёл места с путями агента", len(sites) >= 20 and all(a in joined for a in anchors),
          f"мест {len(sites)}, нет {[a for a in anchors if a not in joined]}")
    bad = [f"{number} {function}: {command[:110]}" for number, function, command in sites if not verdict(command)]
    check("root не пишет, не меняет права и не исполняет по пути агента", bool(sites) and not bad,
          f"{len(bad)} мест:\n    " + "\n    ".join(bad))


def shell_files(text: str, package: Path) -> list[tuple[str, str, str]]:
    """(как взят, имя, текст) файлов пакета, которые установщик под root подключает или исполняет."""
    found = []
    for _, _, line in logical_lines(text):
        for how, name in re.findall(r"(?:^|[\s;'\"])(source|\.|bash)\s+['\"]?\$HARNESS_SRC/([\w./-]+\.sh)", line):
            places = (package / "harness" / name, HERE.parent / name, HERE.parent / "harness" / name)
            body = next((place.read_text(encoding="utf-8") for place in places if place.is_file()), "")
            if (kind := "исполнен" if how == "bash" else "подключён", name, body) not in found:
                found.append((kind, name, body))
    return found


def case_shell_files(text: str, package: Path, show: bool) -> None:
    """Запись по пути агента бывает и в файле, который установщик подключает: метка install_mark.sh."""
    files = shell_files(text, package)
    names = [name for _, name, _ in files]
    lost = [name for _, name, body in files if not body]
    asked = [line for _, _, line in logical_lines(text) if re.search(r"(?:^|[\s;])(?:source|\.)\s+[^\s;]*\$(?!CONF\b|1\b)", line)
             and not any(name in line for name in names)]
    check("файлы, которые установщик подключает и исполняет, найдены", len(files) >= 2 and not lost and not asked,
          f"{names}; нет {lost}; не разобрано {asked}")
    for how, name, body in files:
        # Подключённый файл судится вместе с установщиком: путь агента приходит в него доводом.
        sites = agent_path_sites(text + "\n" + body if how == "подключён" else body)
        inside = shared.shell_functions(body)
        if how == "подключён":
            sites = [site for site in sites if site[1] in inside]
        if show:
            for number, function, command in sites:
                print(f"  {name} {function:20} {verdict(command) or 'ОПАСНО'} :: {command[:150]}")
        bad = [f"{function}: {command[:110]}" for _, function, command in sites if not verdict(command)]
        check(f"{how} под root {name}: по пути агента root не пишет и не исполняет", not bad, str(bad))


def root_value_sites(text: str) -> list[tuple[int, str, str, set]]:
    """(номер, функция, команда, переменные) мест, где root кладёт файл: с телом heredoc."""
    raw, found = text.splitlines(), []
    for number, function, line in logical_lines(text):
        # Определения писателей и свои_юниты, где имя писателя — образец grep, сами ничего нового не кладут.
        if not ROOT_SINK.search(line) or function in ("записать_файл", "записать_sudoers", "выдать_sudoers", "свои_юниты"):
            continue
        body = ""
        here = re.search(r"<<(['\"]?)(\w+)", line)
        if here and not here[1]:
            rest = raw[number:]
            body = "\n".join(rest[:rest.index(here[2])])
        found.append((number, function, line.strip(), set(re.findall(r"\$\{?([A-Za-z_]\w*)", line + "\n" + body))))
    return found


def case_root_values(text: str, show: bool) -> None:
    sites = root_value_sites(text)
    if show:
        for number, function, command, names in sites:
            print(f"  {number:5} {function:20} {' '.join(sorted(names)) or '—'} :: {command[:110]}")
        for name, (source, proof) in ROOT_VALUES.items():
            print(f"        {name}: {source}; {proof}")
    seen = set().union(*(names for *_, names in sites))
    anchors = ("/etc/sudoers.d/50-agent", "harness-agent-units", '"$unit"', "60-harness-swappiness", "harness-agent.service")
    joined = "\n".join(command for _, _, command, _ in sites)
    lost = [a for a in anchors if a not in joined]
    check("разбор нашёл места, где root кладёт файлы", len(sites) >= 20 and not lost, f"мест {len(sites)}, нет {lost}")
    strange = {name: [number for number, _, _, names in sites if name in names] for name in sorted(seen - ROOT_VALUES.keys())}
    check("у каждого значения в файле root названы источник и проверка", bool(seen) and not strange, str(strange))
    inline = [(number, command) for number, _, command, _ in sites if re.search(r"/etc/harness/(?:agent/\w|harness\.conf)", command)]
    unproved = [site for site in inline if not any(form in site[1] for form in ROOT_READS)]
    check("harness.conf агента в файл root идёт только разобранными местами", len(inline) >= 2 and not unproved, str(unproved))
    calls = [line.strip() for _, _, line in logical_lines(text) for _ in re.findall(r'python3 -I "[^\n]*?process_library\.py" ', line)]
    open_calls = [line for line in calls if not re.search(r'process_library\.py" --package-only ', line)]
    check("root зовёт библиотеку процессов только с --package-only", len(calls) >= 4 and not open_calls,
          f"вызовов {len(calls)}; без флага: {open_calls}")


# Шаг целиком: машину заменяют заглушки, а то, что он кладёт и исполняет, ложится в каталог $OUT.
STEP_STUBS = """
SCRIPT_DIR="$HARNESS_SRC/.."; PROJECT_DIR=/srv/stand; LOG_DIR=/srv/stand/log; PRODUCT_PATH=; RESUME_CMD=x; CONF=c
DONE_LIST=(); MANUAL_LIST=(); CHECKED_LIST=(); FAILED_LIST=()
заголовок() { :; }; проверка() { :; }; проверить_юнит() { :; }; отметить() { :; }; уже_сделан() { return 1; }
корневые_копии_панели() { :; }; закрыть_ssh_из_docker() { return 2; }
стоп() { echo "СТОП $2" >&2; exit 1; }
делай() { printf '%s\\n' "$1" >> "$OUT/commands"; }
записать_файл() { cat > "$OUT/$(basename "$1")"; }
записать_sudoers() { cat >> "$OUT/sudoers"; }
выдать_sudoers() { eval "$3" >> "$OUT/sudoers"; }
"""


class Yard:
    """Каталог стенда: дом агента, /etc/harness и файл root, закрытый подставному sudo."""

    def __init__(self, root: Path, text: str, package: Path):
        self.root, self.text, self.bodies, self.package = root, text, shared.shell_functions(text), package
        self.home, self.etc, self.victim = root / "home", root / "etc", root / "victim"
        for folder in (self.home, self.etc, root / "src/config"):
            folder.mkdir(parents=True)
        (root / "src/config/harness.conf").write_text('PRODUCT_ALIASES=""\n')
        self.victim.write_text('{"root": 1}\n')
        self.victim.chmod(0o600)
        # Группу с именем агента на машине заводит adduser установщика; у запустившего пробу её может
        # не быть (коробка runner), и тогда стенд ставит его настоящую группу.
        self.tools = root / "tools"
        self.tools.mkdir()
        (self.tools / "chgrp").write_text(
            f'#!/bin/sh\n[ "$1" != \'{USER}\' ] || {{ shift; set -- "$(id -g)" "$@"; }}\nexec /usr/bin/chgrp "$@"\n')
        (self.tools / "chgrp").chmod(0o755)

    def step_lines(self, step: str, form: str) -> str:
        found = re.findall(rf"^ +делай [^\n]*(?:{form})[^\n]*$", self.bodies.get(step, ""), re.M)
        return "\n".join(found)

    def run(self, code: str, before: str = "", **env: str) -> subprocess.CompletedProcess:
        helpers = "\n".join(body for name, body in self.bodies.items()
                            if not name.startswith("шаг_") and name not in ("делай", "делай_тихо", "скажи"))
        code = code.replace("/home/$AGENT_USER", str(self.home)).replace("/etc/harness", str(self.etc))
        script = f"""{helpers}
DRY=0; AGENT_USER='{USER}'; HARNESS_SRC='{self.root}/src'; STATE_DIR='{self.root}/state'
скажи() {{ :; }}; делай() {{ eval "$1"; }}; делай_тихо() {{ eval "$2"; }}
chown() {{ echo "$*" >> '{self.root}/chown.log'; }}
install() {{ local a=(); while (( $# )); do case "$1" in -o|-g) shift 2 ;; *) a+=("$1"); shift ;; esac; done; command install "${{a[@]}}"; }}
sudo() {{ shift 2; chmod 400 '{self.victim}'; "$@"; local rc=$?; chmod 600 '{self.victim}'; return $rc; }}
{before}
{code}
"""
        return subprocess.run(["bash", "-uc", script], capture_output=True, text=True, timeout=60,
                              stdin=subprocess.DEVNULL, env={"PATH": f"{self.tools}:/usr/bin:/bin", "HOME": str(self.home), **env})

    def step(self, name: str, before: str = "", **env: str) -> tuple[subprocess.CompletedProcess, dict[str, str]]:
        """Шаг установщика целиком → (процесс, {имя файла: текст}) того, что он положил и исполнил."""
        out = Path(tempfile.mkdtemp(dir=self.root))
        done = self.run(f"{self.bodies[name]}\n{name}", before=STEP_STUBS + before,
                        OUT=str(out), HARNESS_HOME=str(self.etc), **env)
        return done, {path.name: re.sub(r"/tmp/tmp\.\w+", "<mktemp>", path.read_text()) for path in out.iterdir()}

    def victim_intact(self) -> bool:
        return self.victim.read_text() == '{"root": 1}\n' and self.victim.stat().st_mode & 0o777 == 0o600

    def followed(self) -> list[str]:
        log = self.root / "chown.log"
        return [line for line in (log.read_text().splitlines() if log.exists() else []) if not line.startswith("-h")]


def case_home_files(yard: Yard) -> None:
    lines = yard.step_lines("шаг_6", r"\.profile|\.claude")
    check("шаг 6: строки правки дома найдены", ".profile" in lines and "settings.json" in lines, lines)
    yard.run(lines)
    yard.run(lines)
    profile = (yard.home / ".profile").read_text() if (yard.home / ".profile").exists() else ""
    check("шаг 6: три переменные дописаны и не двоятся",
          len(re.findall(r"^export ", profile, re.M)) == 3 and "DISABLE_AUTOUPDATER=1" in profile, profile)
    for name in (".profile", ".claude/settings.json"):
        target = yard.home / name
        target.unlink(missing_ok=True)
        target.symlink_to(yard.victim)
        done = yard.run(lines)
        check(f"шаг 6: ~/{name} — ссылка на файл root, файл цел", yard.victim_intact(),
              yard.victim.read_text() + done.stderr)
        yard.victim.write_text('{"root": 1}\n')
        target.unlink()
    check("шаг 6: chown не идёт по ссылке", not yard.followed(), str(yard.followed()))


def case_conf_race(yard: Yard) -> None:
    """Агент подменяет harness.conf ссылкой в любой миг шага; свой файл он создаёт с начала шага
    или за команду до подмены (полный квадрат пар шёл дольше десяти минут)."""
    lines = yard.step_lines("шаг_7а", r"уже живой|place_harness_conf|/etc/harness/agent")
    check("шаг 7-а: строки harness.conf найдены", "/etc/harness/agent" in lines and "harness.conf" in lines, lines)
    done = yard.run(lines)
    live = yard.etc / "harness.conf"
    check("шаг 7-а: чистая машина — файл у агента, в /etc/harness ссылка",
          live.is_symlink() and live.read_text() == 'PRODUCT_ALIASES=""\n', done.stderr)
    real = yard.etc / "agent/harness.conf"
    trap = (f"step=0; set -T; trap 'step=$((step+1)); [ $step != \"$MAKE\" ] || echo x > {real}; "
            f"[ $step != \"$SWAP\" ] || ln -sfn {yard.victim} {real}; echo $step > {yard.root}/count' DEBUG")

    def attack(make: int, swap: int) -> bool:
        real.unlink(missing_ok=True)
        yard.run(lines, before=trap, MAKE=str(make), SWAP=str(swap))
        intact = yard.victim_intact()
        yard.victim.write_text('{"root": 1}\n')
        yard.victim.chmod(0o600)
        return intact

    attack(0, 0)
    check("шаг 7-а: пропавший harness.conf возвращён образцом", real.is_file() and not real.is_symlink()
          and real.read_text() == 'PRODUCT_ALIASES=""\n', "")
    # Файла по ссылке ещё нет: запись root завела бы его в каталоге root.
    shelf = yard.root / "root-shelf"
    shelf.mkdir()
    real.unlink()
    real.symlink_to(shelf / "new")
    yard.run(lines, before=f"sudo() {{ shift 2; chmod 555 '{shelf}'; \"$@\"; local rc=$?; chmod 755 '{shelf}'; return $rc; }}")
    check("шаг 7-а: harness.conf ведёт на новое имя в каталоге root — файл не заведён", not list(shelf.iterdir()),
          str(list(shelf.iterdir())))
    total = int((yard.root / "count").read_text())
    pairs = [(make, swap) for swap in range(1, total + 1) for make in {0, swap - 1}]
    lost = [pair for pair in pairs if not attack(*pair)]
    check(f"шаг 7-а: подмена harness.conf в любой момент не меняет файл root (пар {len(pairs)})",
          len(pairs) >= 3 and not lost, f"утрачено на {lost[:5]}")


def case_agent_dirs(yard: Yard) -> None:
    """STATE_DIR на части машин принадлежит агенту: имя в нём он подменит ссылкой на каталог root."""
    lines = yard.step_lines("шаг_1б", r"STATE_DIR/account")
    state, foreign = yard.root / "state", yard.root / "root-dir"
    state.mkdir()
    foreign.mkdir(mode=0o755)
    done = yard.run(lines)
    check("шаг 1б: каталог аккаунтов заведён, 750", (state / "account").is_dir()
          and (state / "account").stat().st_mode & 0o777 == 0o750, done.stderr)
    (state / "account").rmdir()
    (state / "account").symlink_to(foreign)
    # Чужой каталог агенту не подчиняется: chmod от него — отказ.
    (yard.root / "bin").mkdir()
    (yard.root / "bin/chmod").write_text("#!/bin/sh\nexit 1\n")
    (yard.root / "bin/chmod").chmod(0o755)
    refuse = f"sudo() {{ shift 2; PATH='{yard.root}/bin':$PATH \"$@\"; }}"
    done = yard.run(lines, before=refuse)
    check("шаг 1б: имя-ссылка на каталог root — отказ, каталог цел",
          done.returncode != 0 and foreign.stat().st_mode & 0o777 == 0o755,
          f"код {done.returncode}, права {foreign.stat().st_mode & 0o777:o} {done.stderr}")
    above = yard.run(f"only_root_above /usr/local/stand/secrets && ! only_root_above '{yard.home}/x/secrets'")
    check("only_root_above: /usr/local — да, дом агента — нет", above.returncode == 0, above.stderr)


def case_saved_token(yard: Yard) -> None:
    """Файл токена пишет агент, а curl -K читает настройки: лишняя строка токена — команда curl под root."""
    token, sent = yard.root / "token", yard.root / "sent"
    stub = f"curl() {{ cat >> '{sent}'; echo '{{\"ok\": true, \"result\": {{}}}}'; }}"
    call = (f"PROJECT_NAME=p PROJECT_DIR=/p SECRETS_DIR=/s TG_CHAT_ID=1 TG_TOKEN_FILE='{token}' BOT_TOKEN= OWNER_TZ=UTC "
            f"CONF=c TG_CHANNEL_VARIANT=B STAMP_DIR='{yard.root}' TG_API=x HARNESS_MODE=; MANUAL_LIST=(); опрос")
    token.write_text("123:good_TOKEN-1")
    yard.run(call, before=stub)
    check("опрос: верный токен проверяется у Telegram", sent.exists() and "bot123:good_TOKEN-1/getMe" in sent.read_text())
    sent.unlink(missing_ok=True)
    hostile = '1:x"\noutput = "/etc/cron.d/x"\nurl = "file:///home/user/x'
    token.write_text(hostile)
    yard.run(call, before=stub)
    said = sent.read_text() if sent.exists() else ""
    check("опрос: строка настроек из файла токена до curl не доходит", "output" not in said, said)

    # Верный токен агент меняет сразу после проверки: каждое чтение файла судится заново.
    swap = yard.root / "hostile"
    swap.write_text(hostile)
    sent.unlink(missing_ok=True)
    token.write_text("123:good_TOKEN-1")
    yard.run(call, before=f"curl() {{ cat >> '{sent}'; cp '{swap}' '{token}'; echo '{{\"ok\": true, \"result\": {{}}}}'; }}")
    said = sent.read_text() if sent.exists() else ""
    check("опрос: файл токена подменён после getMe — в вызов вебхука строка настроек не дошла",
          "bot123:good_TOKEN-1/getMe" in said and "getWebhookInfo" in said and "output" not in said, said)

    def channel_step(text: str) -> tuple[int, str]:
        sent.unlink(missing_ok=True)
        token.write_text(text)
        done, _ = yard.step("шаг_7", before=f"TG_CHANNEL_VARIANT=B; TG_CHAT_ID=1; TG_API=x; TG_TOKEN_FILE='{token}'\n"
                            f"curl() {{ cat >> '{sent}'; echo '{{\"result\": {{\"message_id\": 7}}}}'; }}")
        return done.returncode, (sent.read_text() if sent.exists() else "") + done.stderr

    code, said = channel_step("123:good_TOKEN-1")
    check("шаг 7: верный токен доходит до sendMessage", code == 0 and "bot123:good_TOKEN-1/sendMessage" in said, f"{code} {said}")
    code, said = channel_step(hostile)
    check("шаг 7: строка настроек из файла токена — стоп, до curl не дошла", code != 0 and "output" not in said
          and "нет токена бота" in said, f"{code} {said}")


def stand_package(yard: Yard) -> None:
    """Пакет стенда: библиотека процессов, её данные и шаблоны, из которых шаги собирают права и юниты."""
    config = next(folder for folder in (HERE.parent / "harness/config", HERE.parent / "config") if folder.is_dir())
    source = yard.root / "src"
    for folder in ("scripts/lib", "panel"):
        (source / folder).mkdir(parents=True)
    shutil.copy(LIBRARY, source / "scripts/lib/process_library.py")
    shutil.copy(HERE / "lib/config.py", source / "scripts/lib/config.py")
    shutil.copy(HERE / "checks-slice-wrapper.sh", source / "scripts/checks-slice-wrapper.sh")
    for name in ("process-library.json", "process-library.yaml", "system-jobs.yaml", "harness.conf"):
        shutil.copy(config / name, source / "config" / name)
    for name in ("harness-panel.service.in", "sudoers-paneli.in"):
        shutil.copy(config.parent / "panel" / name, source / "panel" / name)
    (yard.root / "USTANOVIT.sh").write_text(yard.text)


def sudo_commands(text: str) -> list[str]:
    """Команды всех правил NOPASSWD: запятая делит их так же, как в sudoers."""
    rules = re.findall(r"^\S+\s+ALL=\([^)]*\) NOPASSWD: (.*)$", text, re.M)
    return [command.strip() for rule in rules for command in re.split(r"(?<!\\),", rule)]


def case_hostile_library(yard: Yard) -> None:
    """Слой установки пишет агент: запятая в его id дала бы ему NOPASSWD: ALL (N1)."""
    stand_package(yard)
    steps = ("шаг_1б", "шаг_12", "шаг_9б")
    layer = yard.etc / "agent/process-library.local.json"
    layer.parent.mkdir()
    injection = "x.timer,ALL,/bin/true"
    clean = {}
    for name in steps:
        done, clean[name] = yard.step(name)
        check(f"{name}: без слоя идёт до конца", done.returncode == 0 and bool(clean[name]), done.stderr)
    rules = clean["шаг_1б"].get("sudoers", "") + clean["шаг_12"].get("sudoers", "")
    commands = sudo_commands(rules)
    check("без слоя: права на таймеры службы проверок выданы, ALL среди команд нет",
          any("enable --now harness-nightly-gates.timer" in c for c in commands) and len(commands) > 60
          and all(c.startswith("/") for c in commands), str([c for c in commands if not c.startswith("/")]))
    check("без слоя: юниты службы проверок собраны", "harness-nightly-gates.timer" in clean["шаг_9б"], str(list(clean["шаг_9б"])))

    record = {"запуск": "служба-проверок"}
    layers = {"id с правилом sudo": json.dumps({"процессы": [{"id": injection, **record}]}),
              "честный id": json.dumps({"процессы": [{"id": "own-check", **record}]}),
              "запись пакета снята": json.dumps({"процессы": [{"id": "nightly-gates", "запуск": "крон"}]}),
              "битый файл": "{"}
    for kind, text in layers.items():
        layer.write_text(text)
        for name in steps:
            done, laid = yard.step(name)
            foreign = [c for c in sudo_commands(laid.get("sudoers", "")) if not c.startswith("/")]
            check(f"{name}: слой агента «{kind}» не читается, итог тот же", done.returncode == 0 and laid == clean[name]
                  and "слой установки" not in done.stderr, f"код {done.returncode}, чужое в sudoers {foreign} {done.stderr}")
    layer.unlink()

    # Образец id держит и тогда, когда негодный id пришёл из самой библиотеки пакета.
    base, plan = (yard.root / "src/config" / f"process-library.{kind}" for kind in ("json", "yaml"))
    records, schedule = json.loads(base.read_text()), yaml.safe_load(plan.read_text())
    for bad in (injection, "x ALL", "x\nALL", "../x", "-x", "X", "х", "x;id", "$(id)", ""):
        base.write_text(json.dumps({**records, "процессы": records["процессы"] + [{"id": bad, **record}]}))
        plan.write_text(yaml.dump({**schedule, "процессы": {**schedule["процессы"], bad: schedule["процессы"]["nightly-gates"]}},
                                  allow_unicode=True))
        for name in steps:
            done, laid = yard.step(name)
            placed = sorted(laid.keys() - {"commands", "harness-run-in-checks"})
            check(f"{name}: негодный id {bad!r} — отказ всего шага, прав и юнитов нет",
                  done.returncode != 0 and "СТОП" in done.stderr and not placed and "таймеры" not in laid.get("commands", ""),
                  f"код {done.returncode}, положено {placed} {done.stderr}")


def case_hostile_ceiling(yard: Yard) -> None:
    """Потолки среза root берёт из harness.conf агента и кладёт в свой юнит."""
    stand_package(yard)
    conf = yard.etc / "harness.conf"
    sample = (yard.root / "src/config/harness.conf").read_text()

    def ceiling(value: str, key: str = "CHECKS_MEMORY_MAX") -> tuple[subprocess.CompletedProcess, dict[str, str]]:
        conf.write_text(re.sub(rf"^{key}=.*$", lambda _: f"{key}={value}", sample, flags=re.M))
        return yard.step("шаг_9б")

    # Память среза ограничена долей ОЗУ машины: infinity доходит числом, а 1G меньше доли на любой машине.
    for good, wanted in (("1G", "1G"), ('"1.5G"', r"1\.5G"), ("80%", "80%"), ("infinity", r"\d+M")):
        done, laid = ceiling(good)
        check(f"шаг 9б: потолок {good} из harness.conf дошёл до среза", done.returncode == 0
              and re.search(rf"^MemoryMax={wanted}$", laid.get("harness-checks.slice", ""), re.M), done.stderr)
    for bad in ('"8G ExecStart=/bin/true"', '"8G\\"', "8G;id", "%h"):
        done, laid = ceiling(bad)
        check(f"шаг 9б: потолок {bad} — отказ, юнитов нет", done.returncode != 0 and not laid.keys() - {"commands"},
              f"код {done.returncode}, положено {sorted(laid)} {done.stderr}")
    # Процессорные потолки доля ОЗУ не судит: их держит только образец значения.
    for key in ("CHECKS_CPU_WEIGHT", "CHECKS_CPU_QUOTA"):
        done, laid = ceiling('"200% ExecStart=/bin/true"', key)
        check(f"шаг 9б: чужая строка в {key} — отказ, юнитов нет", done.returncode != 0 and not laid.keys() - {"commands"},
              f"код {done.returncode}, положено {sorted(laid)} {done.stderr}")


def case_install_mark(yard: Yard) -> None:
    """Метку «идёт установка» root ставил в STATE_DIR, а он на части копий принадлежит агенту."""
    body = yard.bodies.get("идёт_установка")
    if not body:
        print("  ЖДЁТ  метки «идёт установка» в установщике ещё нет (заплата С14)")
        return
    source = next((place for place in (yard.package / "harness/scripts/lib/install_mark.sh", HERE / "lib/install_mark.sh")
                   if place.is_file()), None)
    check("install_mark.sh найден", source is not None)
    if source is None:
        return
    (yard.root / "src/scripts/lib").mkdir(parents=True)
    shutil.copy(source, yard.root / "src/scripts/lib/install_mark.sh")
    state = yard.root / "state"
    state.mkdir()
    mark = state / "install-running"
    call = "PROJECT_DIR=/srv/stand; идёт_установка; echo \"pid=$$ код=$?\""

    def placed(done: subprocess.CompletedProcess) -> bool:
        pid = re.search(r"pid=(\d+)", done.stdout)
        return bool(pid) and mark.is_file() and mark.read_text().split()[:1] == [pid[1]]

    done = yard.run(call)
    check("метка в каталоге агента поставлена", placed(done), done.stdout + done.stderr)
    mark.unlink(missing_ok=True)
    mark.symlink_to(yard.victim)
    done = yard.run(call)
    check("метка: ссылка агента на файл root — файл цел, установка идёт дальше", yard.victim_intact() and "код=0" in done.stdout,
          yard.victim.read_text() + done.stdout + done.stderr)
    mark.unlink()
    done = yard.run(call, before="only_root_above() { :; }; sudo() { return 1; }")
    check("метку в каталоге root ставит root", placed(done), done.stdout + done.stderr)


def case_release_key(yard: Yard) -> None:
    """Ключ проверки выпуска ставит root только при чистой установке; живую копию не трогает."""
    (yard.root / "src/config/release-signers").write_text("stand-key\n")
    # Пускает ли список копию, решает судья пакета; сами отказы списка судит test_release_key_pin.py.
    (yard.root / "src/config/release-signers-copies").write_text("*\n")
    library = yard.root / "src/scripts/lib"
    library.mkdir(parents=True)
    for name in ("config.py", "release_key_pin.py"):
        shutil.copy(HERE / "lib" / name, library)
    key, stamps = yard.etc / "release-signers", yard.root / "steps"
    stamps.mkdir()
    call = (f"HARNESS_ROOT='{yard.etc}'; STAMP_DIR='{stamps}'; RELEASE_SIGNERS_FILE=; PROJECT_NAME=stand; "
            "pin_release_key; echo \"key=$RELEASE_SIGNERS_FILE\"")

    def pinned(**env: str) -> tuple[bool, str]:
        key.unlink(missing_ok=True)
        said = yard.run(call, **env).stdout
        return key.is_file() and key.read_text() == "stand-key\n", said

    laid, said = pinned()
    check("чистая установка: ключ лёг в каталог root, путь — в паспорт", laid and f"key={key}\n" in said, said)
    laid, said = pinned(HARNESS_ROOT_ACT="sudo x")
    check("root-акт ключа не кладёт", not laid and "key=\n" in said, said)
    (yard.etc / "harness.conf").write_text("")
    laid, said = pinned()
    check("живая копия (есть harness.conf): ключа установщик не кладёт", not laid and "key=\n" in said, said)
    (yard.etc / "harness.conf").unlink()
    (stamps / "шаг_1.done").touch()
    laid, said = pinned()
    check("живая копия (есть отметки шагов): ключа установщик не кладёт", not laid and "key=\n" in said, said)
    check("ключ закрепляется перед шагом 0, паспорт несёт его путь", re.search(r"^pin_release_key\b.*\nшаг_0$", yard.text, re.M)
          and 'RELEASE_SIGNERS_FILE="$RELEASE_SIGNERS_FILE"' in yard.text)
    package_key = HERE.parent / "harness/config/release-signers"
    package_key = package_key if package_key.exists() else HERE.parent / "config/release-signers"
    if not package_key.exists():   # класть его решает хозяин: гейт секретов не пускает строку из SECRETS_DIR
        print("  ЖДЁТ  ключа выпуска в пакете ещё нет (harness/config/release-signers) — новая копия встанет без него")
        return
    line = package_key.read_text().split()
    check("в пакете одна строка подписанта, открытый ключ", len(line) >= 4 and line[0] == "harness-release"
          and "ssh-ed25519" in line and "PRIVATE" not in " ".join(line), str(package_key))


def case_panel_unit(root: Path) -> None:
    """Сборщик юнита зовут под root: harness.conf агента он не исполняет и пути из него не берёт."""
    passport, conf, template = root / "install.conf", root / "harness.conf", root / "unit.in"
    marker = root / "executed"
    passport.write_text('PROJECT_DIR="/srv/stand"\n')
    template.write_text("WorkingDirectory=@PROJECT_DIR@\n")
    for name, hostile in (("команда в harness.conf", f"touch {marker}\n"),
                          ("PROJECT_DIR с командой sed", f'PROJECT_DIR="touch {marker}|e;s|a|b"\n')):
        conf.write_text(hostile)
        done = subprocess.run(["bash", str(PANEL_UNIT), "--показать"], capture_output=True, text=True, timeout=60,
                              stdin=subprocess.DEVNULL, env={"PATH": "/usr/bin:/bin", "HARNESS_INSTALL_CONF": str(passport),
                                                             "HARNESS_CONF": str(conf), "PANEL_UNIT_TEMPLATE": str(template)})
        check(f"panel-unit.sh: {name} не исполнена, путь из паспорта",
              not marker.exists() and done.stdout == "WorkingDirectory=/srv/stand\n", done.stdout + done.stderr)
        marker.unlink(missing_ok=True)


CASES = (case_home_files, case_conf_race, case_agent_dirs, case_saved_token, case_release_key, case_hostile_library,
         case_hostile_ceiling, case_install_mark)


# Заплаты, которые ложатся после заплаты С1: (файл, что уже должно быть в тексте, признак наложенной).
LATER_PATCHES = (("USTANOVIT-clean-install.patch", "agent_dir() {", "идёт_установка() {"),
                 ("USTANOVIT-install-mark.patch", "идёт_установка() {", '"$STATE_DIR/$INSTALL_MARK_NAME"'))


def with_later_patches(copy: Path) -> str:
    """Текст установщика, каким его сделают заплаты задач, пока их нет в пакете."""
    for name, needed, laid in LATER_PATCHES:
        text = copy.read_text(encoding="utf-8")
        for patch in sorted(HERE.parent.glob(f".tasks/*/{name}"))[:1] if needed in text and laid not in text else ():
            done = subprocess.run(["patch", "-s", "-p1", "-d", str(copy.parent), "-i", str(patch)], capture_output=True, text=True)
            check(f"заплата {name} легла на копию установщика", done.returncode == 0, done.stdout + done.stderr)
    return copy.read_text(encoding="utf-8")


def main() -> int:
    if os.getuid() == 0:
        print("SKIP: стенду нужен не-root")
        return 77
    with tempfile.TemporaryDirectory(prefix="harness-run-agent-paths-") as tmp:
        print("case_panel_unit")
        case_panel_unit(Path(tmp))
        source = shared.installer_source()
        if not source:
            print("  SKIP: установщика нет (пакета на машине нет)")
            return 1 if shared.failures else 0
        text = with_later_patches(shared.patched_copy(source, Path(tmp) / "pkg"))
        print("case_every_site")
        case_every_site(text, "--list" in sys.argv[1:])
        print("case_shell_files")
        case_shell_files(text, source.parent, "--list" in sys.argv[1:])
        print("case_root_values")
        case_root_values(text, "--list" in sys.argv[1:])
        for case in CASES:
            print(case.__name__)
            place = Path(tmp) / case.__name__
            place.mkdir()
            case(Yard(place, text, source.parent))
    print(f"AGENT-PATHS: случаев {shared.cases}, неудач {len(shared.failures)}")
    return 1 if shared.failures else 0


if __name__ == "__main__":
    sys.exit(main())
