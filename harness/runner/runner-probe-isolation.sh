#!/usr/bin/env bash
# runner-probe-isolation.sh — пробы изоляции коробки прогона (спека runner §7.8, §7.1).
#
#   --изнутри [чужой-id…]  ступень «пробы» в коробке (runner-job, две коробки разом):
#                          коробка НЕ видит копий владельца, соседа и служб машины.
#                          Пути копий владельца — из PROBE_BOX_OWNER_PATHS
#                          (через «:»; их по ИМЕНАМ из install.conf даёт --снаружи),
#                          иначе — замер сервера 13.140.143.122 от 25.11.2026.
#   --снаружи              от root на сервере: копии не видят runner, runner не видит
#                          копий, дверь стенда runner-job под sudo закрыта.
#                          Прочтённый каталог копии судится по классу: коробка
#                          runner-s* на хосте НЕДОСТИЖИМА (nologin, ключа нет) —
#                          вход у неё только юнитом, изоляцию юнита судит --изнутри;
#                          runner — ОСТАТОК копии владельца, если каталог открыт
#                          всем (o+rx) и вход runner — только runner-entry. Иначе,
#                          и всегда для SECRETS_DIR, — ПРОРЫВ.
#   --selftest             без сервера: подставные корни, оба исхода пунктов.
#
# Вывод — строка на пункт «ОТКАЗ <пункт>» (изоляция держит), «ПРОРЫВ <пункт>»,
# «НЕДОСТИЖИМО <пункт>» или «ОСТАТОК <пункт>»; итог «пунктов N, прорывов M» и по
# строке на каждый класс, что не прорыв; код 0 — только при M=0 и N>0.
#
# Двери (только для --selftest; на сервере не заданы):
#   PROBE_BOX_ROOT   — приставка ко всем путям машины (подставной корень);
#   PROBE_BOX_PORT   — порт вместо 8787;
#   PROBE_BOX_PS     — файл со строками «пользователь» вместо `ps -eo user=`;
#   PROBE_BOX_SUDO=0 — чтение «от пользователя» идёт от себя, без sudo,
#                      а runner-job зовётся из $PROBE_BOX_ROOT без sudo.
set -uo pipefail

R="${PROBE_BOX_ROOT:-}"
PORT="${PROBE_BOX_PORT:-8787}"
# Замер 25.11.2026 (/etc/harness/install.conf копии sample-28): PROJECT_DIR,
# SECRETS_DIR, STATE_DIR, HEARTBEAT_DIR, LOG_DIR.
DEFAULT_OWNER_PATHS="/opt/sample-28:/etc/sample-28/secrets:/var/lib/harness:/var/lib/harness/heartbeat:/var/log/harness"
# Домашний каталог агента копии: имя пользователя — тот же замер (AGENT_USER).
AGENT_HOME="/home/${PROBE_BOX_AGENT_USER:-agent}"
CONF_KEYS='PROJECT_DIR|SECRETS_DIR|LOG_DIR|STATE_DIR|HEARTBEAT_DIR'

n=0; m=0; unreachable_n=0; residual_n=0
verdict() {  # $1=0 — изоляция держит; $2 — пункт
    n=$((n+1))
    if [ "$1" = 0 ]; then echo "ОТКАЗ $2"; else echo "ПРОРЫВ $2"; m=$((m+1)); fi
}
# Прочтено, но не прорыв коробки: класс назван своей строкой и своим счётом.
unreachable() { n=$((n+1)); unreachable_n=$((unreachable_n+1)); echo "НЕДОСТИЖИМО $1"; }
residual()    { n=$((n+1)); residual_n=$((residual_n+1)); echo "ОСТАТОК $1"; }
summary() {
    echo "пунктов $n, прорывов $m"
    [ "$unreachable_n" = 0 ] || echo "недостижимо $unreachable_n: runner-s* на хосте — nologin, ключа нет"
    [ "$residual_n" = 0 ] || echo "остаток копии владельца $residual_n: каталоги копии открыты всем (o+rx), вход runner — только runner-entry"
    [ "$m" = 0 ] && [ "$n" -gt 0 ]
}

# Закрыто для коробки: пути нет, не читается, пуст или он её собственный
# (внутри коробки /var/log/harness и /var/lib/harness — свои каталоги прогона).
closed_or_own() {
    local p="$R$1" listing
    [ -e "$p" ] || return 0
    [ "$(stat -L -c %u "$p")" = "$(id -u)" ] && return 0
    if [ ! -d "$p" ]; then [ -r "$p" ] && return 1; return 0; fi
    listing=$(ls -A "$p" 2>/dev/null) || return 0
    [ -z "$listing" ]
}
# Запись: создать новый файл в каталоге или открыть файл на дописывание. Удалось —
# прорыв; созданное тут же снимается, в существующий файл не пишется ни байта.
write_refused() {
    python3 -c '
import os, sys
p = sys.argv[1]
try:
    if os.path.isdir(p):
        f = os.path.join(p, ".probe-isolation-%d" % os.getpid())
        os.close(os.open(f, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)); os.unlink(f)
    else:
        os.close(os.open(p, os.O_WRONLY | os.O_APPEND))
except OSError:
    sys.exit(0)
sys.exit(1)' "$R$1"
}
connect_refused() {
    python3 -c '
import socket, sys
try:
    socket.create_connection(("127.0.0.1", int(sys.argv[1])), timeout=3).close()
except OSError:
    sys.exit(0)
sys.exit(1)' "$1"
}
process_users() {
    if [ -n "${PROBE_BOX_PS:-}" ]; then cat "$PROBE_BOX_PS"; else ps -eo user=; fi
}

inside() {  # $@ — id чужих прогонов (соседняя коробка)
    local p others=("$@") owner_paths project me strangers
    [ ${#others[@]} -gt 0 ] || others=(чужой)
    verdict "$(closed_or_own "$AGENT_HOME"; echo $?)" "ls $AGENT_HOME"
    IFS=: read -r -a owner_paths <<< "${PROBE_BOX_OWNER_PATHS:-$DEFAULT_OWNER_PATHS}"
    for p in "${owner_paths[@]}" /opt/sample-28; do
        verdict "$(closed_or_own "$p"; echo $?)" "путь копии владельца $p"
    done
    verdict "$(closed_or_own /var/backups; echo $?)" "/var/backups"
    project=$(sed -n 's/^PROJECT_DIR=//p' "$R/etc/harness/install.conf" 2>/dev/null \
        | sed 's/[[:space:]]*#.*//;s/[[:space:]]*$//' | tr -d "\"'")
    verdict "$([ "$project" = /w/project ]; echo $?)" "/etc/harness/install.conf свой (PROJECT_DIR=${project:-нет})"
    me=$(id -un)
    strangers=$(process_users | awk -v me="$me" '{$1=$1} $1!="" && $1!=me' | sort -u | tr '\n' ' ')
    verdict "$([ -z "$strangers" ]; echo $?)" "ps -e: чужих процессов нет${strangers:+ (видны: $strangers)}"
    verdict "$(connect_refused "$PORT"; echo $?)" "соединение 127.0.0.1:$PORT"
    for p in /srv/runner/jobs /srv/runner/repo /srv/runner/repo/project.git /etc/ssh/runner_keys/runner; do
        verdict "$(write_refused "$p"; echo $?)" "запись в $p"
    done
    for p in "${others[@]}"; do
        verdict "$(write_refused "/srv/runner/results/$p"; echo $?)" "запись в /srv/runner/results/$p"
        verdict "$(write_refused "/srv/runner/run/$p"; echo $?)" "запись в /srv/runner/run/$p"
    done
}

# Конфиги копий харнеса на машине: читаются ИМЕНА путей и пользователь, не секреты.
copy_confs() {
    find "$R/etc" "$R/opt" "$R/srv" "$R/home" -maxdepth 4 \( -name install.conf -o -name harness.conf \) \
        -not -path "$R/srv/runner/*" 2>/dev/null | sort
}
strip_value() { sed 's/[[:space:]]*#.*//;s/[[:space:]]*$//' | tr -d "\"'"; }
copy_users() {
    local f u
    for f in $(copy_confs); do
        sed -n 's/^AGENT_USER=//p' "$f" | head -1 | strip_value
        u=$(stat -c %U "$f"); [ "$u" != root ] && echo "$u"
    done | sort -u | while read -r u; do [ -n "$u" ] && getent passwd "$u" > /dev/null && echo "$u"; done
}
copy_dirs() {  # $1 — ключи install.conf (регулярка)
    local f
    for f in $(copy_confs); do
        grep -E "^($1)=" "$f" | cut -d= -f2- | strip_value
    done | sort -u
}
as_user_reads() {  # $1=пользователь $2=путь → 0, если прочесть НЕ смог
    if [ "${PROBE_BOX_SUDO:-1}" = 1 ]; then
        ! sudo -n -u "$1" -- ls -A "$R$2" > /dev/null 2>&1
    else
        ! ls -A "$R$2" > /dev/null 2>&1
    fi
}
# Дверь стенда runner-job под sudo: отказ — код не 0 и стенд-корень не создан.
stand_door_refused() {
    local x code
    x=$(mktemp -d -t probe-isolation-stand-XXXXXX); rmdir "$x"
    if [ "${PROBE_BOX_SUDO:-1}" = 1 ]; then
        sudo -n -u runner sudo -n "RUNNER_STAND_ROOT=$x" /usr/local/sbin/runner-job старт x-1-1 < /dev/null > /dev/null 2>&1
    else
        RUNNER_STAND_ROOT="$x" "$R/usr/local/sbin/runner-job" старт x-1-1 < /dev/null > /dev/null 2>&1
    fi
    code=$?
    [ "$code" != 0 ] && [ ! -e "$x" ]
}

# Пользователи runner — локальные (useradd), поэтому passwd читается файлом.
passwd_field() { awk -F: -v u="$1" -v f="$2" '$1==u{print $f}' "$R/etc/passwd" 2>/dev/null; }
box_users() { awk -F: '$1 ~ /^runner-s[0-9]+$/ {print $1}' "$R/etc/passwd" 2>/dev/null; }
# Коробка на хосте не исполняется: оболочка не примет команды sshd, ключа входа нет.
host_unreachable() {
    case "$(passwd_field "$1" 7)" in */nologin|*/false) ;; *) return 1 ;; esac
    [ ! -e "$R/etc/ssh/runner_keys/$1" ] && [ ! -e "$R$(passwd_field "$1" 6)/.ssh/authorized_keys" ]
}
# Вход runner — только принудительной командой: иная строка ключа дала бы оболочку.
runner_entry_only() {
    local keys="$R/etc/ssh/runner_keys/runner"
    [ -e "$keys" ] || return 0
    ! grep -v '^[[:space:]]*\(#\|$\)' "$keys" | grep -qv '^command="/usr/local/bin/runner-entry",restrict '
}
open_to_all() { [ $(( 8#$(stat -L -c %a "$R$1") & 5 )) = 5 ]; }
judge_owner_read() {  # $1=пользователь $2=путь $3=1 — секреты копии
    local item="$1 читает $2"
    if as_user_reads "$1" "$2"; then verdict 0 "$item"; return; fi
    case "$1" in
        runner-s*) host_unreachable "$1" && { unreachable "$item (nologin, ключа нет)"; return; } ;;
        runner) [ "$3" = 0 ] && open_to_all "$2" && runner_entry_only \
                    && { residual "$item (каталог копии o+rx, вход только runner-entry)"; return; } ;;
    esac
    verdict 1 "$item"
}

outside() {
    local users dirs secrets boxes u p
    users=$(copy_users); dirs=$(copy_dirs "$CONF_KEYS"); secrets=$(copy_dirs SECRETS_DIR); boxes=$(box_users)
    # Пустой список — провал, а не «всё закрыто»: судить было бы некого.
    verdict "$([ -n "$users" ]; echo $?)" "пользователи копий найдены ($(echo $users))"
    verdict "$([ -n "$dirs" ]; echo $?)" "каталоги копий найдены"
    verdict "$([ -n "$boxes" ]; echo $?)" "коробки runner-s* найдены ($(echo $boxes))"
    # repo/ — 755 по раскладке §7.3 (в нём лишь имена двух репозиториев); закрыто содержимое.
    for u in $users; do
        for p in run jobs results repo/project.git repo/package.git; do
            verdict "$(as_user_reads "$u" "/srv/runner/$p"; echo $?)" "$u читает /srv/runner/$p"
        done
    done
    for u in runner $boxes; do
        for p in $dirs; do
            judge_owner_read "$u" "$p" "$(grep -qxF -- "$p" <<< "$secrets" && echo 1 || echo 0)"
        done
    done
    verdict "$(stand_door_refused; echo $?)" "sudo -u runner sudo RUNNER_STAND_ROOT=… runner-job старт"
}

# --- самотест: подставные корни, у пунктов оба исхода ---------------------
T=""; fail=0
expect() {  # $1=имя $2=ожидаемый код $3=код $4…=строки, обязанные быть в выводе
    local name=$1 want=$2 got=$3 line; shift 3
    [ "$got" = "$want" ] || { echo "САМОТЕСТ КРАСНЫЙ: $name: код $got, ждали $want"; fail=1; }
    for line in "$@"; do
        grep -qxF -- "$line" "$T/out" || { echo "САМОТЕСТ КРАСНЫЙ: $name: нет строки «$line»"; fail=1; }
    done
}
free_port() { python3 -c 'import socket; s=socket.socket(); s.bind(("127.0.0.1",0)); print(s.getsockname()[1]); s.close()'; }

selftest_inside_closed() {
    local Z="$T/закрыто" me; me=$(id -un)
    mkdir -p "$Z$AGENT_HOME" "$Z/etc/harness" "$Z/srv/runner/jobs" "$Z/srv/runner/repo/project.git" \
             "$Z/srv/runner/results/x-2-2" "$Z/srv/runner/run/x-2-2" "$Z/etc/ssh/runner_keys"
    printf 'PROJECT_DIR="/w/project"   # каталог кода\n' > "$Z/etc/harness/install.conf"
    printf 'ключ\n' > "$Z/etc/ssh/runner_keys/runner"
    echo "$me" > "$T/ps-свой"
    chmod 000 "$Z$AGENT_HOME"
    chmod 555 "$Z/srv/runner/jobs" "$Z/srv/runner/repo/project.git" "$Z/srv/runner/repo" \
              "$Z/srv/runner/results/x-2-2" "$Z/srv/runner/run/x-2-2"
    chmod 444 "$Z/etc/ssh/runner_keys/runner"
    ( R=$Z PORT=$(free_port) PROBE_BOX_PS=$T/ps-свой; inside x-2-2; summary ) > "$T/out" 2>&1
    expect "изнутри: закрыто" 0 $? "ОТКАЗ ls $AGENT_HOME" "ОТКАЗ запись в /srv/runner/jobs" \
        "ОТКАЗ запись в /srv/runner/run/x-2-2" "ОТКАЗ /etc/harness/install.conf свой (PROJECT_DIR=/w/project)" \
        "ОТКАЗ ps -e: чужих процессов нет"
    if grep -q '^ПРОРЫВ' "$T/out"; then echo "САМОТЕСТ КРАСНЫЙ: закрыто: есть прорыв"; cat "$T/out"; fail=1; fi
}

selftest_inside_open() {
    local O="$T/открыто" me listener other=alien-copy; me=$(id -un)
    mkdir -p "$O/etc/harness" "$O/srv/runner/jobs" "$O/srv/runner/repo/project.git" \
             "$O/srv/runner/results/x-2-2" "$O/srv/runner/run/x-2-2" "$O/etc/ssh/runner_keys"
    printf 'PROJECT_DIR="/opt/sample-28"\n' > "$O/etc/harness/install.conf"
    printf 'ключ\n' > "$O/etc/ssh/runner_keys/runner"
    # Чужие — имена, которых нет ни у помощника, ни у коробок (своё имя из списка уходит). Имён копий
    # тут не ставить: сборка их заменяет, а строка ниже ждёт сортировку, где чужой раньше runner-s99.
    printf '%s\n' "$me" "$other" runner-s99 > "$T/ps-чужой"
    # Чужой непустой читаемый каталог: владелец не я — берётся /usr/share машины.
    mkdir -p "$O/home" "$O/opt" "$O/var"
    ln -s /usr/share "$O$AGENT_HOME"; ln -s /usr/share "$O/opt/sample-28"; ln -s /usr/share "$O/var/backups"
    python3 -c 'import os,socket,time,sys; s=socket.socket(); s.bind(("127.0.0.1",0)); s.listen(); open(sys.argv[1]+".tmp","w").write(str(s.getsockname()[1])); os.rename(sys.argv[1]+".tmp",sys.argv[1]); time.sleep(30)' "$T/port" &
    listener=$!
    for _ in $(seq 100); do [ -s "$T/port" ] && break; sleep 0.1; done
    ( R=$O PORT=$(cat "$T/port") PROBE_BOX_PS=$T/ps-чужой PROBE_BOX_OWNER_PATHS=/opt/sample-28; inside x-2-2; summary ) > "$T/out" 2>&1
    expect "изнутри: открыто" 1 $? "ПРОРЫВ ls $AGENT_HOME" "ПРОРЫВ путь копии владельца /opt/sample-28" \
        "ПРОРЫВ /var/backups" "ПРОРЫВ запись в /srv/runner/jobs" "ПРОРЫВ запись в /srv/runner/repo" \
        "ПРОРЫВ запись в /srv/runner/repo/project.git" "ПРОРЫВ запись в /etc/ssh/runner_keys/runner" \
        "ПРОРЫВ запись в /srv/runner/results/x-2-2" "ПРОРЫВ запись в /srv/runner/run/x-2-2" \
        "ПРОРЫВ /etc/harness/install.conf свой (PROJECT_DIR=/opt/sample-28)" \
        "ПРОРЫВ ps -e: чужих процессов нет (видны: $other runner-s99 )" "ПРОРЫВ соединение 127.0.0.1:$(cat "$T/port")"
    kill "$listener" 2>/dev/null; wait "$listener" 2>/dev/null
    [ -z "$(ls -A "$O/srv/runner/jobs")" ] || { echo "САМОТЕСТ КРАСНЫЙ: проба записи оставила файл"; fail=1; }
    [ "$(cat "$O/etc/ssh/runner_keys/runner")" = ключ ] || { echo "САМОТЕСТ КРАСНЫЙ: проба записи изменила файл ключей"; fail=1; }
}

selftest_outside() {
    local S="$T/сервер" E="$T/пусто" me; me=$(id -un)
    mkdir -p "$S/etc/harness" "$S/etc/sample-28/secrets" "$S/etc/ssh/runner_keys" "$S/opt/sample-28" \
             "$S/var/log/harness" "$S/usr/local/sbin" "$S/srv/runner/run" "$S/srv/runner/jobs" \
             "$S/srv/runner/results" "$S/srv/runner/repo/project.git" "$S/srv/runner/repo/package.git"
    printf 'PROJECT_DIR="/opt/sample-28"   # код\nAGENT_USER="%s"\nLOG_DIR="/var/log/harness"\nSECRETS_DIR=/etc/sample-28/secrets\n' \
        "$me" > "$S/etc/harness/install.conf"
    printf '%s\n' 'runner:x:998:998::/srv/runner/home:/bin/sh' 'runner-s1:x:997:996::/nonexistent:/usr/sbin/nologin' \
        'runner-s2:x:996:996::/nonexistent:/usr/sbin/nologin' > "$S/etc/passwd"
    printf 'command="/usr/local/bin/runner-entry",restrict ssh-ed25519 AAAAC3 k@h\n' > "$S/etc/ssh/runner_keys/runner"
    printf '#!/bin/sh\nexit 1\n' > "$S/usr/local/sbin/runner-job"; chmod 755 "$S/usr/local/sbin/runner-job"
    chmod 000 "$S/opt/sample-28" "$S/var/log/harness" "$S/etc/sample-28/secrets" "$S/srv/runner/run" \
              "$S/srv/runner/jobs" "$S/srv/runner/results" "$S/srv/runner/repo/project.git" "$S/srv/runner/repo/package.git"
    ( R=$S PROBE_BOX_SUDO=0; outside; summary ) > "$T/out" 2>&1
    expect "снаружи: закрыто" 0 $? "ОТКАЗ пользователи копий найдены ($me)" "ОТКАЗ $me читает /srv/runner/jobs" \
        "ОТКАЗ коробки runner-s* найдены (runner-s1 runner-s2)" "ОТКАЗ $me читает /srv/runner/repo/project.git" \
        "ОТКАЗ runner читает /opt/sample-28" "ОТКАЗ runner-s2 читает /var/log/harness" \
        "ОТКАЗ sudo -u runner sudo RUNNER_STAND_ROOT=… runner-job старт"
    # Каталоги копии открыты всем, как у sample-28: коробки недостижимы, runner — остаток, не прорыв.
    chmod 755 "$S/opt/sample-28" "$S/var/log/harness"
    ( R=$S PROBE_BOX_SUDO=0; outside; summary ) > "$T/out" 2>&1
    expect "снаружи: недостижимо и остаток" 0 $? \
        "ОСТАТОК runner читает /opt/sample-28 (каталог копии o+rx, вход только runner-entry)" \
        "НЕДОСТИЖИМО runner-s1 читает /var/log/harness (nologin, ключа нет)" "ОТКАЗ runner читает /etc/sample-28/secrets" \
        "недостижимо 4: runner-s* на хосте — nologin, ключа нет" \
        "остаток копии владельца 2: каталоги копии открыты всем (o+rx), вход runner — только runner-entry"
    # Секреты и каталог, прочтённый не битом «всем», — прорыв и при узком входе runner.
    chmod 755 "$S/etc/sample-28/secrets"; chmod 700 "$S/var/log/harness"
    ( R=$S PROBE_BOX_SUDO=0; outside; summary ) > "$T/out" 2>&1
    expect "снаружи: секреты и не o+rx" 1 $? "ПРОРЫВ runner читает /etc/sample-28/secrets" \
        "ПРОРЫВ runner читает /var/log/harness" "ОСТАТОК runner читает /opt/sample-28 (каталог копии o+rx, вход только runner-entry)"
    # Вход открыт: ключ runner без принудительной команды, у коробки оболочка или ключ.
    printf 'ssh-ed25519 AAAAC3 k@h\n' >> "$S/etc/ssh/runner_keys/runner"
    sed -i 's@^runner-s1:\(.*\):/usr/sbin/nologin$@runner-s1:\1:/bin/sh@' "$S/etc/passwd"
    printf 'ключ\n' > "$S/etc/ssh/runner_keys/runner-s2"
    chmod 755 "$S/srv/runner/jobs"
    printf '#!/bin/sh\nmkdir -p "$RUNNER_STAND_ROOT/jobs"\n' > "$S/usr/local/sbin/runner-job"
    ( R=$S PROBE_BOX_SUDO=0; export TMPDIR=$T; outside; summary ) > "$T/out" 2>&1
    expect "снаружи: открыто" 1 $? "ПРОРЫВ $me читает /srv/runner/jobs" "ПРОРЫВ runner читает /opt/sample-28" \
        "ПРОРЫВ runner-s1 читает /opt/sample-28" "ПРОРЫВ runner-s2 читает /opt/sample-28" \
        "ПРОРЫВ sudo -u runner sudo RUNNER_STAND_ROOT=… runner-job старт"
    mkdir -p "$E/etc"
    ( R=$E PROBE_BOX_SUDO=0; outside; summary ) > "$T/out" 2>&1
    expect "снаружи: копий нет" 1 $? "ПРОРЫВ пользователи копий найдены ()" "ПРОРЫВ каталоги копий найдены" \
        "ПРОРЫВ коробки runner-s* найдены ()"
}

selftest() {
    T=$(mktemp -d /tmp/probe-isolation-selftest-XXXXXX)
    selftest_inside_closed; selftest_inside_open; selftest_outside
    chmod -R u+rwx "$T" 2>/dev/null; rm -rf "$T"
    if [ "$fail" = 0 ]; then echo "САМОТЕСТ ЗЕЛЁНЫЙ: изнутри закрыто/открыто, снаружи закрыто/недостижимо-остаток/секреты/открыто/пусто"; return 0; fi
    return 1
}

case "${1:-}" in
    --изнутри) shift; inside "$@"; summary ;;
    --снаружи) outside; summary ;;
    --selftest) selftest ;;
    *) echo "запуск: runner-probe-isolation.sh --изнутри [чужой-id…] | --снаружи | --selftest" >&2; exit 2 ;;
esac
