#!/usr/bin/env bash
# shellcheck shell=bash
# Общий стенд проб: паспорт, журналы, панель, состояние и git — свои, машина не читается.
#
#   . "$HERE/lib/probe_stand.sh"
#   stand_init "$(mktemp -d -t proba-<имя>-XXXXXX)" || exit 1
#   stand_copy_door "$HERE/deploy.sh" "$HERE/check-secrets.sh"   # → $PROBE_STAND/scripts/
#   stand_wait 10 test -s "$PROBE_STAND/log/deploy.log"
#
# Зачем один. Каждая из девяти проб двери собирала стенд руками: install.conf с LOG_DIR,
# копия двери, четыре переменные. Копии, которые пишут свои пробы, этот образец не видели и
# звали живой deploy.sh — он писал в боевой deploy.log и брал боевой замок дерева (находка
# sample-11 15.12). Ограда двери (konf_dver_ograda) теперь отказывает такой пробе и
# называет этот файл.
#
# После stand_init: PROBE_STAND — корень; в нём project/ (PROJECT_DIR), log/ (LOG_DIR),
# state/ (под ним и прочие места — умолчания загрузчика), panel/, bin/ (впереди PATH —
# подставки), scripts/ (копии дверей), install.conf и harness.conf (копия образца; проба
# может переписать его своим).

# Метка HARNESS_PROBE_RUN говорит двери «я проба», а HARNESS_DOOR_STAND_HOME называет паспорт,
# которому копия двери вне дерева проекта поверит.
stand_init() {  # $1 = каталог стенда (обычно mktemp -d)
    local root sample
    mkdir -p "${1:?stand_init: нет каталога стенда}" || return 1
    root="$(readlink -f "$1")"
    mkdir -p "$root"/{project,log,state,panel,bin,scripts} || return 1
    sample="$(_stand_sample_conf)" || { echo "stand_init: нет образца harness.conf рядом с lib/" >&2; return 1; }
    cp "$sample" "$root/harness.conf" || return 1
    cat > "$root/install.conf" <<CONF
PROJECT_NAME="proba"
PROJECT_DIR="$root/project"
LOG_DIR="$root/log"
STATE_DIR="$root/state"
PANEL_STATE_DIR="$root/panel"
TMUX_SESSION="proba-net-takoj"
AGENT_START_CMD="true"
CONF
    _stand_locale || return 1
    export PROBE_STAND="$root" HARNESS_PROBE_RUN="$root"
    export HARNESS_HOME="$root" HARNESS_DOOR_STAND_HOME="$root"
    export HARNESS_INSTALL_CONF="$root/install.conf" INSTALL_CONF="$root/install.conf"
    export HARNESS_CONF="$root/harness.conf" HARNESS_LOG_DIR="$root/log" LOG_DIR="$root/log"
    export STATE_DIR="$root/state" HARNESS_PANEL_STATE="$root/panel"
    # git машины (глобальный и системный конфиг) меняет вывод и поиск — стенд их не читает.
    export GIT_CONFIG_GLOBAL=/dev/null GIT_CONFIG_NOSYSTEM=1
    export GIT_AUTHOR_NAME="проба" GIT_AUTHOR_EMAIL="proba@stend"
    export GIT_COMMITTER_NAME="проба" GIT_COMMITTER_EMAIL="proba@stend"
    export PATH="$root/bin:$PATH"
}

# Образец лежит рядом с lib/: в проекте — harness/config, в пакете — config.
_stand_sample_conf() {
    local lib dir
    lib="$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")"
    for dir in "$lib/../../harness/config" "$lib/../../config"; do
        [ -r "$dir/harness.conf" ] && { readlink -f "$dir/harness.conf"; return 0; }
    done
    return 1
}

# Кириллица в grep -i и в именах git слепнет без UTF-8-локали; нет её на машине — отказ стенда,
# а не проба, тихо судящая в C.
_stand_locale() {
    local name
    name=$(locale -a 2>/dev/null | grep -iE '^(C|en_US)\.utf-?8$' | sort | head -1)
    [ -n "$name" ] || name=$(locale -a 2>/dev/null | grep -iE '\.utf-?8$' | head -1)
    [ -n "$name" ] || { echo "stand_init: на машине нет UTF-8-локали (locale -a)" >&2; return 1; }
    export LC_ALL="$name"
}

# Дверь пускает паспорт стенда только своей копии вне PROJECT_DIR машины: настоящее дерево на
# HARNESS_DOOR_STAND_HOME не смотрит. Копия берёт lib/ рядом с первым файлом.
stand_copy_door() {  # $@ = файлы двери (первый — сама дверь); копии ложатся в $PROBE_STAND/scripts
    [ -n "${PROBE_STAND:-}" ] || { echo "stand_copy_door: сначала stand_init" >&2; return 1; }
    cp "$@" "$PROBE_STAND/scripts/" || return 1
    cp -r "$(dirname "$(readlink -f "$1")")/lib" "$PROBE_STAND/scripts/"
}

# Порядок в пробе — событием: ждём условие с пределом, по пределу — код 1 и слово, а не пауза.
stand_wait() {  # $1 = предел, секунд; дальше — команда-условие
    local limit="$1" end
    shift
    end=$(( $(date +%s) + limit ))
    until "$@"; do
        [ "$(date +%s)" -lt "$end" ] || { echo "stand_wait: за $limit с не наступило: $*" >&2; return 1; }
        sleep 0.1
    done
}

# Ворота deploy_guard.py с носителем стенда. Согласие владельца они судят только по паспорту и
# ручкам машины (окружение не слушают), и выкат стенда решала бы машина: на свежей установке
# DEPLOY_NEEDS_OWNER=1 — «нет согласия владельца». Обёртка исполняет настоящие ворота в своём
# процессе, отдав их судье носитель стенда.
stand_gate() {  # $1=файл обёртки $2=настоящие ворота $3=паспорт стенда $4=ручки стенда
    # Путь обёртки бывает ссылкой на настоящие ворота (проект стенда из ссылок): открыть его
    # на запись значило бы переписать сами ворота, поэтому ссылка снимается до записи.
    rm -f "$1"
    python3 - "$1" "$(readlink -f "$2")" "$3" "$4" <<'PY'
import sys
out, real, passport, handles = sys.argv[1:5]
head = f"REAL, PASSPORT, HANDLES = {real!r}, {passport!r}, {handles!r}\n"
body = r'''
import dataclasses, importlib.util, pathlib, sys

def number(value, default):
    text = str(value or "").strip()
    return int(text) if text.isdigit() else default

def stand_carrier(judge, config):
    cls = getattr(judge, "Носитель", None)
    if cls is None or not dataclasses.is_dataclass(cls):
        raise LookupError("в судье нет dataclass Носитель")
    values, keys = config.из_файла(PASSPORT), config.из_файла(HANDLES)
    folder = pathlib.Path(values.get("LOG_DIR") or PASSPORT)
    known = {"папка": folder, "uid": None, "паспорт": values, "граница": folder,
             "окно_мин": number(keys.get("CONFIRM_MAX_AGE_MIN"), 60),
             "срок_кнопки_мин": number(keys.get("CONSENT_BUTTON_TTL_MIN"), None), "ручки": keys}
    fields = dataclasses.fields(cls)
    unknown = [f.name for f in fields if f.name not in known
               and f.default is dataclasses.MISSING and f.default_factory is dataclasses.MISSING]
    if unknown:
        raise LookupError(f"у Носитель обязательные поля, которых проба не знает: {unknown}")
    return cls(**{f.name: known[f.name] for f in fields if f.name in known})

sys.argv[0] = REAL
spec = importlib.util.spec_from_file_location("deploy_guard", REAL)
door = importlib.util.module_from_spec(spec)
spec.loader.exec_module(door)
try:
    carrier = stand_carrier(door.слово_вл, door.конф)
except LookupError as trouble:
    print(f"ОБЁРТКА ПРОБЫ: {trouble}")
    sys.exit(3)
door.слово_вл.носитель = lambda: carrier
sys.exit(door.main())
'''
with open(out, "w", encoding="utf-8") as fh:
    fh.write("# Обёртка пробы (носитель стенда): сгенерирована пробой, не править.\n" + head + body)
PY
}
