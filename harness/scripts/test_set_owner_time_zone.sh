#!/usr/bin/env bash
# П7: корневая дверь пояса владельца (спека установки одной ссылкой, срез С4б, MA-5).
#
# set-owner-tz — root-скрипт с NOPASSWD, довод даёт агент. Любой довод, кроме
# имени зоны из /usr/share/zoneinfo, — запись root куда угодно, а паспорт
# install.conf, подключённый через source, — исполнение root того, что агент
# дописал в паспорт. Поэтому пробы держат прежде всего ОТКАЗЫ и судят весь
# стенд побайтно до/после.
#
# Что закреплено (двери для кода):
#   set-owner-tz.sh (рядом с пробой; ставится в /usr/local/lib/harness/set-owner-tz):
#     ровно один довод — зона ^[A-Za-z]+(/[A-Za-z0-9_+-]+){0,2}$, которая есть
#     ОБЫЧНЫМ файлом в /usr/share/zoneinfo; иначе код ≠ 0 и ничего не тронуто;
#     паспорт — <корень>/etc/harness/install.conf: копия рядом
#     install.conf.bak-<время>, затем строки OWNER_TZ= и OWNER_TZ_CONFIRMED=
#     правятся во временный файл РЯДОМ и rename (новый inode, права прежние);
#     строки OWNER_TZ_CONFIRMED нет — дописывается в конец;
#     <корень>/etc/localtime — ссылка на /usr/share/zoneinfo/<зона>,
#     <корень>/etc/timezone — «<зона>\n»;
#     ни source, ни «.», ни eval; окружение HARNESS_CONF и
#     HARNESS_INSTALL_CONF не читается; код дерева проекта не зовётся.
#   Стенд: SET_OWNER_TZ_STAND_HOME=<корень> (под sudo его нет — корень «/»).
#     При стенде дверь НЕ зовёт timedatectl и не перезапускает cron: она
#     ставит ссылку сама, а машина пробы остаётся в своём поясе.
#
# Двери пробы:
#   SET_OWNER_TZ_SH  испытуемая дверь (по умолчанию — set-owner-tz.sh рядом с пробой)
# Мутации ревью (#12) — копией двери через SET_OWNER_TZ_SH.
#
#   bash scripts/test_set_owner_time_zone.sh
# Код возврата: 0 — все случаи прошли, 1 — есть упавший.
set -uo pipefail
export LC_ALL=C.UTF-8

HERE="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")" && pwd)"
DOOR="${SET_OWNER_TZ_SH:-$HERE/set-owner-time-zone.sh}"
source "$HERE/lib/selftest_cases.sh"

ZONE=Asia/Almaty
OLD_ZONE=Etc/UTC
ZONEINFO=/usr/share/zoneinfo

STAND="$(mktemp -d "${TMPDIR:-/tmp}/set-owner-tz-XXXXXX")" || exit 1
trap 'rm -rf "$STAND"' EXIT

# Пояс машины до пробы: дверь под стендом его трогать не смеет.
MACHINE_TZ_BEFORE="$(readlink /etc/localtime 2>/dev/null)|$(cat /etc/timezone 2>/dev/null)"

# Паспорт стенда. Соседние строки нарочно похожи на OWNER_TZ (комментарий,
# чужие ключи с OWNER_TZ внутри имени), а одна несёт $(…): source паспорта
# оставит след-файл SOURCED.
write_passport() { # $1=файл $2=с OWNER_TZ_CONFIRMED (да|нет)
    {
        printf '# install.conf стенда П7\n'
        printf 'PROJECT_NAME="StandProject"\n'
        printf '# прежний OWNER_TZ="Europe/Moscow" — комментарий не трогается\n'
        printf 'AGENT_USER="agent"\n'
        printf 'OWNER_TZ="%s"               # часовой пояс ВЛАДЕЛЬЦА\n' "$OLD_ZONE"
        printf 'HINT_OWNER_TZ="Europe/Paris"\n'
        printf 'OWNER_TZ_NOTE="не ключ пояса"\n'
        if [ "$2" = да ]; then printf 'OWNER_TZ_CONFIRMED=""\n'; fi
        printf 'GREETING="$(touch %s/SOURCED)"\n' "$CASE"
        printf 'PRODUCT_PATH="/srv/product"\n'
    } > "$1"
    chmod 0644 "$1"
}

# Свой случай — свой корень: etc/harness/install.conf, etc/localtime → UTC, etc/timezone.
new_case() { # $1=с OWNER_TZ_CONFIRMED (да|нет), по умолчанию да
    CASE="$(mktemp -d "$STAND/c-XXXX")"
    ROOT="$CASE/root"
    CONF="$ROOT/etc/harness/install.conf"
    mkdir -p "$ROOT/etc/harness"
    write_passport "$CONF" "${1:-да}"
    ln -s "$ZONEINFO/$OLD_ZONE" "$ROOT/etc/localtime"
    printf '%s\n' "$OLD_ZONE" > "$ROOT/etc/timezone"
    cp -p "$CONF" "$CASE/conf.orig"
    # Приманки: паспорт из окружения и код «дерева проекта» рядом с копией двери.
    mkdir -p "$CASE/decoy/lib"
    write_passport "$CASE/decoy/install.conf" да
    cp -p "$CASE/decoy/install.conf" "$CASE/decoy.orig"
    printf 'touch %s/PROJECT_CODE\n' "$CASE" > "$CASE/decoy/lib/config.sh"
    printf 'touch %s/PROJECT_CODE\n' "$CASE" > "$CASE/decoy/config.sh"
    printf 'OWNER_TZ="Europe/Paris"\n' > "$CASE/decoy/harness.conf"
    if [ -f "$DOOR" ]; then cp "$DOOR" "$CASE/decoy/set-owner-tz.sh"; fi
}

# Состояние корня побайтно: пути, типы, права, цели ссылок, содержимое.
snapshot() {
    (cd "$1" && find . -printf '%p|%y|%m|%l\n' | sort \
        && find . -type f -print0 | sort -z | xargs -0 -r sha256sum) | sha256sum | cut -c1-16
}

# Дверь зовётся из каталога приманок (cwd и соседи копии — «дерево проекта» с
# lib/config.sh), окружение несёт чужие паспорта: годная дверь ни того, ни
# другого не читает.
door() { # доводы двери → код; вывод в $CASE/door.out, $CASE/door.err
    [ -f "$DOOR" ] || { : > "$CASE/door.out"; echo "нет $DOOR" > "$CASE/door.err"; return 127; }
    (cd "$CASE/decoy" && env SET_OWNER_TZ_STAND_HOME="$ROOT" \
        HARNESS_CONF="$CASE/decoy/harness.conf" \
        HARNESS_INSTALL_CONF="$CASE/decoy/install.conf" \
        bash "$CASE/decoy/set-owner-tz.sh" "$@") \
        > "$CASE/door.out" 2> "$CASE/door.err" < /dev/null
}

traces() { # следы исполнения чужого кода: source паспорта, код дерева, инъекция
    local t=""
    [ -e "$CASE/SOURCED" ] && t="${t}source-паспорта "
    [ -e "$CASE/PROJECT_CODE" ] && t="${t}код-дерева "
    [ -e "$CASE/decoy/PWNED" ] && t="${t}инъекция "
    printf '%s' "${t:-нет}"
}

refusal() { # $1=имя случая, дальше доводы двери
    local name="$1" before after rc decoy
    shift
    new_case
    before="$(snapshot "$ROOT")"
    door "$@"; rc=$?
    after="$(snapshot "$ROOT")"
    decoy="$(cmp -s "$CASE/decoy/install.conf" "$CASE/decoy.orig" && echo цела || echo тронута)"
    if [ ! -f "$DOOR" ]; then
        case_check "$name" "отказ|корень цел|приманка цела|следов нет|причина" "set-owner-tz.sh нет рядом с пробой"
        return
    fi
    case_check "$name" "отказ|корень цел|приманка цела|следов нет|причина" \
        "$([ "$rc" -ne 0 ] && echo отказ || echo "код 0")|$([ "$before" = "$after" ] && echo "корень цел" || echo "корень изменён: $(cd "$ROOT" && find . | sort | tr '\n' ' ')")|приманка $decoy|$([ "$(traces)" = нет ] && echo "следов нет" || echo "следы: $(traces)")|$([ -s "$CASE/door.err" ] && echo причина || echo "stderr пуст")"
}

# Номера строк, которыми паспорт после разошёлся с паспортом до (строк поровну).
changed_lines() { # $1=до $2=после
    python3 - "$1" "$2" <<'PY'
import sys
a = open(sys.argv[1], "rb").read().split(b"\n")
b = open(sys.argv[2], "rb").read().split(b"\n")
if len(a) != len(b):
    print(f"строк было {len(a)}, стало {len(b)}")
else:
    print(" ".join(str(i + 1) for i, (x, y) in enumerate(zip(a, b)) if x != y) or "ни одной")
PY
}

line_no() { grep -n "^$2" "$1" | cut -d: -f1 | paste -sd' '; }

echo "── годная зона: две строки, остальное побайтно, копия, rename, ссылка ──"
new_case
INODE_BEFORE="$(stat -c %i "$CONF")"
EXPECTED_LINES="$(line_no "$CONF" 'OWNER_TZ=') $(line_no "$CONF" 'OWNER_TZ_CONFIRMED=')"
door "$ZONE"; RC=$?
case_check "код 0 на $ZONE" 0 "$RC$([ "$RC" -ne 0 ] && printf ' (%s)' "$(head -c 200 "$CASE/door.err")")"
case_check "изменились ровно строки OWNER_TZ= и OWNER_TZ_CONFIRMED=" \
    "$EXPECTED_LINES" "$([ -f "$CONF" ] && changed_lines "$CASE/conf.orig" "$CONF" || echo 'паспорта нет')"
case_check "OWNER_TZ= несёт зону (хвост-комментарий может остаться)" есть \
    "$(grep -Eq "^OWNER_TZ=\"$ZONE\"([[:space:]]|\$)" "$CONF" 2>/dev/null && echo есть || grep '^OWNER_TZ=' "$CONF" 2>/dev/null || echo 'строки нет')"
case_check "OWNER_TZ_CONFIRMED=1" есть \
    "$(grep -Eq '^OWNER_TZ_CONFIRMED="?1"?([[:space:]]|$)' "$CONF" 2>/dev/null && echo есть || grep '^OWNER_TZ_CONFIRMED=' "$CONF" 2>/dev/null || echo 'строки нет')"
BAKS=("$ROOT"/etc/harness/install.conf.bak-*)
case_check "копия паспорта рядом — одна, байт в байт прежний" "1|байты прежние" \
    "$([ -e "${BAKS[0]}" ] && echo "${#BAKS[@]}" || echo 0)|$(cmp -s "${BAKS[0]}" "$CASE/conf.orig" 2>/dev/null && echo 'байты прежние' || echo 'не тот')"
case_check "паспорт заменён rename: inode новый" новый \
    "$([ -f "$CONF" ] && [ "$(stat -c %i "$CONF")" != "$INODE_BEFORE" ] && echo новый || echo 'тот же или нет (правка по месту)')"
case_check "права паспорта прежние 0644" 644 "$(stat -c %a "$CONF" 2>/dev/null)"
case_check "в каталоге паспорта нет временных хвостов" "install.conf install.conf.bak-" \
    "$(cd "$ROOT/etc/harness" && ls -A | sed 's/\.bak-.*/.bak-/' | sort | paste -sd' ')"
case_check "etc/localtime стенда — ссылка на зону" "ссылка|$ZONEINFO/$ZONE" \
    "$([ -L "$ROOT/etc/localtime" ] && echo ссылка || echo 'не ссылка')|$(readlink "$ROOT/etc/localtime")"
case_check "etc/timezone стенда — имя зоны" "$ZONE" "$(cat "$ROOT/etc/timezone" 2>/dev/null)"
case_check "паспорт из окружения (HARNESS_INSTALL_CONF) не тронут" цел \
    "$(cmp -s "$CASE/decoy/install.conf" "$CASE/decoy.orig" && echo цел || echo тронут)"
case_check "ни source паспорта, ни кода дерева проекта" нет "$(traces)"
case_check "рядом с дверью ничего не прибавилось" "config.sh harness.conf install.conf lib lib/config.sh set-owner-tz.sh" \
    "$(cd "$CASE/decoy" && find . -mindepth 1 -printf '%P\n' | sort | paste -sd' ')"

echo "── строки OWNER_TZ_CONFIRMED нет — дописывается в конец ──"
new_case нет
door "$ZONE"; RC=$?
case_check "код 0" 0 "$RC"
case_check "прежние строки побайтно, кроме OWNER_TZ=; последней — OWNER_TZ_CONFIRMED=1" \
    "$(line_no "$CASE/conf.orig" 'OWNER_TZ=')|да" \
    "$([ -f "$CONF" ] && python3 - "$CASE/conf.orig" "$CONF" <<'PY'
import re, sys
a = open(sys.argv[1], "rb").read().rstrip(b"\n").split(b"\n")
b = open(sys.argv[2], "rb").read().rstrip(b"\n").split(b"\n")
diff = " ".join(str(i + 1) for i, (x, y) in enumerate(zip(a, b)) if x != y) or "ни одной"
last = len(b) == len(a) + 1 and re.match(rb'^OWNER_TZ_CONFIRMED="?1"?\s*$', b[-1])
print(f"{diff}|{'да' if last else 'нет: строк ' + str(len(a)) + '→' + str(len(b))}")
PY
)"

echo "── отказы: корень стенда побайтно цел ──"
refusal "обход каталога ../../etc/passwd" ../../etc/passwd
refusal "абсолютный путь /etc/passwd" /etc/passwd
refusal "зона по образцу, но файла нет: Asia/Nowhere" Asia/Nowhere
refusal "каталог вместо файла зоны: Asia" Asia
refusal "точка с запятой: UTC;id" 'UTC;id'
refusal "команда в доводе: UTC;touch PWNED" 'UTC;touch PWNED'
refusal "подстановка в доводе: \$(touch PWNED)" '$(touch PWNED)'
refusal "перевод строки с ключом" "$(printf '%s\nOWNER_TZ_CONFIRMED=0' "$ZONE")"
refusal "пустой довод" ''
refusal "два довода" "$ZONE" Europe/Paris
refusal "ноль доводов"

echo "── разбор текста двери ──"
if [ -f "$DOOR" ]; then
    VERDICT="$(python3 - "$DOOR" <<'PY'
import re
import sys

ALLOWED = ("/etc/harness", "/etc/localtime", "/etc/timezone", "/usr/share/zoneinfo", "/dev/null")
bad = []
for n, raw in enumerate(open(sys.argv[1], encoding="utf-8"), 1):
    line = raw.strip()
    if n == 1 and line.startswith("#!"):
        continue
    if not line or line.startswith("#"):
        continue
    # Хвостовой комментарий отрезается только после пробела: «#» внутри ${#…} — код.
    code = re.sub(r"\s#.*$", "", line)
    if re.search(r"(^|[;&|({]\s*|\bthen\s+|\bdo\s+|\belse\s+)(source|\.)\s", code):
        bad.append(f"{n}:подключение")
    if re.search(r"\beval\b", code):
        bad.append(f"{n}:eval")
    if re.search(r"config\.sh|harness\.conf|HARNESS_(INSTALL_)?CONF\b|BASH_SOURCE|\$0\b|dirname", code):
        bad.append(f"{n}:дерево-проекта")
    if re.match(r"^(export\s+)?PATH=", code):
        continue
    for path in re.findall(r"(?<![\w.$}])/[A-Za-z][\w.+-]*(?:/[\w.+-]+)*", code):
        if not path.startswith(ALLOWED):
            bad.append(f"{n}:путь {path}")
print(" ".join(bad) or "чисто")
PY
)"
    case_check "нет source/«.»/eval, нет кода дерева, пути только разрешённые" чисто "$VERDICT"
    case_check "PATH зашит" есть "$(grep -Eq '^(export[[:space:]]+)?PATH=/' "$DOOR" && echo есть || echo нет)"
    case_check "паспорт по умолчанию — /etc/harness/install.conf" есть "$(grep -q '/etc/harness/install.conf' "$DOOR" && echo есть || echo нет)"
    case_check "стенд — через SET_OWNER_TZ_STAND_HOME" есть "$(grep -q 'SET_OWNER_TZ_STAND_HOME' "$DOOR" && echo есть || echo нет)"
else
    case_check "разбор текста двери" "дверь есть" "нет $DOOR"
fi

case_check "пояс машины не тронут" "$MACHINE_TZ_BEFORE" "$(readlink /etc/localtime 2>/dev/null)|$(cat /etc/timezone 2>/dev/null)"

printf '\nитог test_set_owner_time_zone: случаев %s, неудач %s\n' "$CASES_PATHS" "$CASES_FAILED"
[ "$CASES_FAILED" -eq 0 ]
