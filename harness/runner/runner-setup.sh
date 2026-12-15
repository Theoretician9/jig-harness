#!/usr/bin/env bash
# runner-setup.sh — установщик стороны runner на втором сервере (спека §7.1–7.7).
#
#   bash runner-setup.sh [--key <файл .pub>] [--update-key <файл .pub>]    от root на сервере
#   DESTDIR=<корень> bash runner-setup.sh       стенд без root: только файлы и манифест
#   bash runner-setup.sh --selftest             прогон на временном DESTDIR, идемпотентность
#
# Идемпотентен и только добавляет: чужое не удаляет и не переписывает (fstab, passwd,
# group — дописанные строки runner*; прочее — свои файлы). Код берёт из RUNNER_SRC
# (по умолчанию каталог самого скрипта), runner.yaml — из $RUNNER_SRC/../config.
#
# Один список (reg) служит и манифесту стенда, и chown/chmod на сервере: манифест
# $DESTDIR/.runner-setup-manifest не может врать про то, что делает сервер.
# Ключ клиента ставит не установка, а отдельный довод --key (§7.2); ключ обновления службы панели —
# довод --update-key: строка в runner_keys/root с принудительной командой runner-update (S-01).
set -euo pipefail

DESTDIR="${DESTDIR:-}"
SELF_DIR=$(dirname "$(readlink -f "$0")")
RUNNER_SRC="${RUNNER_SRC:-$SELF_DIR}"
KEY_FILE=""
UPDATE_KEY_FILE=""
LIVE=1; [ -n "$DESTDIR" ] && LIVE=0

FSTAB_LINE='/var/lib/runner.img /srv/runner ext4 loop,nofail,x-systemd.device-timeout=10s 0 2'
SUDO_LINE='runner ALL=(root) NOPASSWD: /usr/local/sbin/runner-job'
IMAGE=/var/lib/runner.img
IMAGE_SIZE=100G
# Коробка на каждое место runner.yaml (места.всего): runner-job занимает место N и ставит
# коробку runner-sN — места больше коробок, и задание падает на getpwnam (11.12, 10 мест, 6 коробок).
boxes_of() {
    python3 -c 'import sys, yaml
n = yaml.safe_load(open(sys.argv[1], encoding="utf-8"))["места"]["всего"]
print(" ".join(f"runner-s{i}" for i in range(1, n + 1)))' "$1"
}
FORBIDDEN_GROUPS='docker sudo agent harness-panel'

say() { echo "runner-setup: $*"; }
die() { echo "runner-setup: ОШИБКА: $*" >&2; exit 1; }
P() { printf '%s%s' "$DESTDIR" "$1"; }

# ---------- список путь → владелец → права (он же манифест) ----------
MP=(); MO=(); MM=()
reg() {  # путь на сервере, владелец:группа, права
    local p=$1 o=$2 m=$3 i
    for i in "${MP[@]:-}"; do [ "$i" = "$p" ] && die "путь дважды в списке: $p"; done
    [ -e "$(P "$p")" ] || die "нет пути, который ставим в список: $p"
    MP+=("$p"); MO+=("$o"); MM+=("$m")
    chmod "$m" "$(P "$p")"
    [ "$LIVE" = 1 ] && chown "$o" "$p"
    return 0
}
MU=()  # строки «user\tимя\tгруппы»
reg_user() { MU+=("user	$1	$2"); }

write_manifest() {
    [ "$LIVE" = 1 ] && return 0
    local i f; f=$(P /.runner-setup-manifest)
    {
        for i in "${!MP[@]}"; do printf '%s\t%s\t%s\n' "${MP[$i]}" "${MO[$i]}" "${MM[$i]}"; done
        for i in "${MU[@]:-}"; do [ -n "$i" ] && printf '%s\n' "$i"; done
    } > "$f.new"
    mv "$f.new" "$f"
}

# put <источник> <назначение на сервере>: записать, если байты отличаются
put() {
    local src=$1 dst; dst=$(P "$2")
    mkdir -p "$(dirname "$dst")"
    if ! cmp -s "$src" "$dst" 2>/dev/null; then
        cp "$src" "$dst.new.$$" && mv -f "$dst.new.$$" "$dst"
    fi
}
put_text() {  # put_text <назначение> <текст>
    local t; t=$(mktemp); printf '%s\n' "$2" > "$t"; put "$t" "$1"; rm -f "$t"
}

# ---------- пользователи и группы ----------
free_id() {  # первый свободный от 999 вниз среди uid и gid стенда
    local i=999
    while awk -F: -v i="$i" '$3==i{f=1} END{exit !f}' "$(P /etc/passwd)" "$(P /etc/group)"; do i=$((i-1)); done
    echo "$i"
}
have_group() { if [ "$LIVE" = 1 ]; then getent group "$1" >/dev/null; else grep -q "^$1:" "$(P /etc/group)"; fi; }
have_user()  { if [ "$LIVE" = 1 ]; then getent passwd "$1" >/dev/null; else grep -q "^$1:" "$(P /etc/passwd)"; fi; }
add_group() {
    have_group "$1" && return 0
    if [ "$LIVE" = 1 ]; then groupadd --system "$1"; else printf '%s:x:%s:\n' "$1" "$(free_id)" >> "$(P /etc/group)"; fi
}
gid_of() { if [ "$LIVE" = 1 ]; then getent group "$1" | cut -d: -f3; else awk -F: -v g="$1" '$1==g{print $3}' "$(P /etc/group)"; fi; }
add_user() {  # имя, основная группа, дом, оболочка
    if have_user "$1"; then
        # sshd запускает принудительную команду оболочкой пользователя: nologin её отвергает
        if [ "$LIVE" = 1 ] && [ "$(getent passwd "$1" | cut -d: -f7)" != "$4" ]; then usermod --shell "$4" "$1"; fi
        return 0
    fi
    if [ "$LIVE" = 1 ]; then
        useradd --system --gid "$2" --home-dir "$3" --no-create-home --shell "$4" "$1"
    else
        printf '%s:x:%s:%s::%s:%s\n' "$1" "$(free_id)" "$(gid_of "$2")" "$3" "$4" >> "$(P /etc/passwd)"
    fi
}
setup_users() {
    touch "$(P /etc/passwd)" "$(P /etc/group)"
    add_group runner; add_group runner-box
    add_user runner runner /srv/runner/home /bin/sh   # вход только принудительной командой (restrict)
    reg_user runner runner
    local b BOXES
    BOXES=$(boxes_of "$RUNNER_SRC/../config/runner.yaml") || die "нет числа места.всего в runner.yaml"
    [ -n "$BOXES" ] || die "места.всего в runner.yaml — ноль коробок"
    for b in $BOXES; do add_user "$b" runner-box /nonexistent /usr/sbin/nologin; reg_user "$b" runner-box; done
    if [ "$LIVE" = 1 ]; then  # проверка, не правка: чужую группу не снимаем
        local u g
        for u in runner $BOXES; do
            for g in $(id -nG "$u"); do
                case " $FORBIDDEN_GROUPS " in *" $g "*) die "$u в группе $g — решение владельца";; esac
            done
        done
    fi
}

# ---------- образ и fstab ----------
setup_image() {
    [ "$LIVE" = 1 ] || return 0
    mkdir -p /srv/runner
    if [ ! -e "$IMAGE" ]; then
        rm -f "$IMAGE.part"   # свой недоделанный хвост
        # без запасного truncate: разреженный образ съел бы диск соседа
        fallocate -l "$IMAGE_SIZE" "$IMAGE.part"
        chmod 600 "$IMAGE.part"
        mkfs.ext4 -F -q -L runner "$IMAGE.part"
        mv "$IMAGE.part" "$IMAGE"
    fi
    chmod 600 "$IMAGE"
}
setup_fstab() {
    local f; f=$(P /etc/fstab); touch "$f"
    if grep -qxF -- "$FSTAB_LINE" "$f"; then return 0; fi
    if grep -qE '(^|[[:space:]])(/srv/runner|/var/lib/runner\.img)([[:space:]]|$)' "$f"; then
        die "в fstab уже есть иная строка про runner — решение владельца"
    fi
    [ -s "$f" ] && [ -n "$(tail -c1 "$f")" ] && echo >> "$f"
    printf '%s\n' "$FSTAB_LINE" >> "$f"
    [ "$LIVE" = 1 ] && systemctl daemon-reload
    return 0
}
setup_mount() {
    [ "$LIVE" = 1 ] || return 0
    mountpoint -q /srv/runner || mount /srv/runner
    mountpoint -q /srv/runner || die "/srv/runner не смонтирован"
}

# ---------- раскладка, репозитории, хук ----------
HOOK='#!/usr/bin/env bash
# pre-receive: принимает только refs/runs/<id>/{основа,предмет,база,пакет,вход} с верным id (§7.3).
# Регулярку id держит runner-entry; здесь она берётся оттуда, не копируется.
set -u
valid_id() {
    python3 -c "
import importlib.machinery as m, importlib.util as u, sys
sys.dont_write_bytecode = True
l = m.SourceFileLoader(\"e\", \"/usr/local/bin/runner-entry\")
e = u.module_from_spec(u.spec_from_loader(\"e\", l)); l.exec_module(e)
sys.exit(0 if e.valid_id(sys.argv[1]) else 1)" "$1"
}
while read -r old new ref; do
    case "$ref" in refs/runs/*/*) ;; *) echo "runner: ссылка $ref не принимается" >&2; exit 1;; esac
    rest=${ref#refs/runs/}; id=${rest%%/*}; kind=${rest#*/}
    case "$kind" in основа|предмет|база|пакет|вход) ;; *) echo "runner: ссылка $ref не принимается" >&2; exit 1;; esac
    valid_id "$id" || { echo "runner: id в $ref не по регулярке" >&2; exit 1; }
done
exit 0'

mkdirs() { local d; for d in "$@"; do mkdir -p "$(P "$d")"; done; }
bare_repo() {  # имя
    local g; g=$(P "/srv/runner/repo/$1.git")
    if [ ! -f "$g/HEAD" ]; then git init -q --bare --template= "$g"; fi
    [ "$(git config --file "$g/config" --get receive.fsckObjects || true)" = true ] || git config --file "$g/config" receive.fsckObjects true
    [ "$(git config --file "$g/config" --get core.hooksPath || true)" = /srv/runner/hooks ] || git config --file "$g/config" core.hooksPath /srv/runner/hooks
    [ "$LIVE" = 1 ] && chown -R runner:runner-box "$g"
    return 0
}
setup_layout() {
    mkdirs /srv/runner/home /srv/runner/repo /srv/runner/hooks /srv/runner/conf /srv/runner/jobs \
           /srv/runner/slots /srv/runner/run /srv/runner/results
    reg /srv/runner root:root 755
    reg /srv/runner/home root:root 755
    reg /srv/runner/repo root:root 755
    reg /srv/runner/hooks root:root 755
    reg /srv/runner/conf root:root 755
    bare_repo project; bare_repo package
    reg /srv/runner/repo/project.git runner:runner-box 750
    reg /srv/runner/repo/package.git runner:runner-box 750
    put_text /srv/runner/hooks/pre-receive "$HOOK"
    reg /srv/runner/hooks/pre-receive root:root 755
    local conf="$RUNNER_SRC/../config/runner.yaml"
    [ -f "$conf" ] || die "нет $conf"
    put "$conf" /srv/runner/conf/runner.yaml
    reg /srv/runner/conf/runner.yaml root:root 644
    reg /srv/runner/jobs root:runner 750
    reg /srv/runner/slots root:runner 750
    reg /srv/runner/results root:runner 750
    reg /srv/runner/run root:root 750
}

# ---------- код стороны runner ----------
setup_code() {
    local f n
    for n in runner-entry runner-job runner-collect runner-prepare runner-run runner-boot runner-update; do
        [ -f "$RUNNER_SRC/$n" ] || die "нет $RUNNER_SRC/$n"
    done
    mkdirs /usr/local/bin /usr/local/sbin /usr/local/lib/runner
    put "$RUNNER_SRC/runner-entry" /usr/local/bin/runner-entry
    put "$RUNNER_SRC/runner-job" /usr/local/sbin/runner-job
    put "$RUNNER_SRC/runner-collect" /usr/local/sbin/runner-collect
    put "$RUNNER_SRC/runner-update" /usr/local/sbin/runner-update
    # В lib/runner — весь набор: клиент хеширует harness/runner/*, вход — этот каталог (sha_якоря — по якорным файлам).
    for f in "$RUNNER_SRC"/*; do
        [ -f "$f" ] && [ ! -L "$f" ] && put "$f" "/usr/local/lib/runner/$(basename "$f")"
    done
    reg /usr/local/bin/runner-entry root:root 755
    reg /usr/local/sbin/runner-job root:root 755
    reg /usr/local/sbin/runner-collect root:root 755
    reg /usr/local/sbin/runner-update root:root 755
    reg /usr/local/lib/runner root:root 755
    for f in "$RUNNER_SRC"/*; do
        [ -f "$f" ] && [ ! -L "$f" ] && reg "/usr/local/lib/runner/$(basename "$f")" root:root 755
    done
    return 0
}

# ---------- ssh ----------
RUNNER_KEYS='/etc/ssh/runner_keys/%u'
# Файлы ключей root — действующие по sshd -T, не вшитые умолчания: на сервере живут чужие копии
# (sample-27) со своими путями, и Match их перекрыл бы. Свой путь из ответа убирается: второй
# прогон видит уже поставленный 40-runner.conf и иначе дописал бы его дважды.
root_keys_files() {
    local current
    current=$(sshd -T -C user=root,host=localhost,addr=127.0.0.1 | awk '$1=="authorizedkeysfile"{$1=""; print}') \
        || die "sshd -T не ответил: файлы ключей root неизвестны"
    current=$(printf '%s\n' $current | grep -vxF "$RUNNER_KEYS" | tr '\n' ' ')
    [ -n "$current" ] || die "sshd -T без authorizedkeysfile для root"
    printf '%s%s' "$current" "$RUNNER_KEYS"
}
sshd_conf() {  # файлы ключей root
    cat <<EOF
# runner (спека §7.2): ключ входа runner читается из каталога root; прочим — без изменений.
Match User runner
    AuthorizedKeysFile $RUNNER_KEYS
    DisableForwarding yes
    PermitTTY no
    PasswordAuthentication no

# Ключ обновления службы панели (S-01): root входит им только принудительной командой runner-update;
# прежние ключи root остаются: файлы — те, что sshd читал до этого блока.
Match User root
    AuthorizedKeysFile $1
EOF
}
setup_ssh() {
    mkdirs /etc/ssh/runner_keys /etc/ssh/sshd_config.d
    reg /etc/ssh/runner_keys root:root 755
    local dst; dst=$(P /etc/ssh/sshd_config.d/40-runner.conf)
    local root_keys; root_keys=$(root_keys_files)
    local want; want=$(mktemp); sshd_conf "$root_keys" > "$want"
    if ! cmp -s "$want" "$dst" 2>/dev/null; then
        if [ "$LIVE" = 1 ]; then
            # sshd -t читает конфиг целиком с Include, поэтому проверка — на месте, до reload;
            # при провале прежний файл (или его отсутствие) возвращается.
            local old=""; [ -e "$dst" ] && { old=$(mktemp); cp -p "$dst" "$old"; }
            install -m 644 -o root -g root "$want" "$dst"
            if ! sshd -t; then
                if [ -n "$old" ]; then cp -p "$old" "$dst"; else rm -f "$dst"; fi
                rm -f "$want" "$old"; die "sshd -t отверг 40-runner.conf, прежнее состояние возвращено"
            fi
            rm -f "$old"
            systemctl reload ssh 2>/dev/null || systemctl reload sshd
        else
            put "$want" /etc/ssh/sshd_config.d/40-runner.conf
        fi
    fi
    rm -f "$want"
    reg /etc/ssh/sshd_config.d/40-runner.conf root:root 644
    install_key "$KEY_FILE" runner /usr/local/bin/runner-entry
    install_key "$UPDATE_KEY_FILE" root /usr/local/sbin/runner-update
}
install_key() {  # файл ключа, пользователь, принудительная команда
    local file=$1 user=$2 command=$3
    [ -n "$file" ] || return 0
    [ -f "$file" ] || die "нет файла ключа $file"
    local type blob comment
    read -r type blob comment < "$file" || true
    case "$type" in ssh-ed25519|ssh-rsa|ecdsa-sha2-*) ;; *) die "в $file нет открытого ключа";; esac
    [[ "$blob" =~ ^[A-Za-z0-9+/=]+$ ]] || die "ключ в $file повреждён"
    [ "$(grep -c . "$file")" = 1 ] || die "в $file должна быть одна строка"
    put_text "/etc/ssh/runner_keys/$user" "command=\"$command\",restrict $type $blob ${comment:-}"
    reg "/etc/ssh/runner_keys/$user" root:root 644
}

# ---------- sudoers, slice ----------
setup_sudoers() {
    mkdirs /etc/sudoers.d
    local dst; dst=$(P /etc/sudoers.d/runner)
    local want; want=$(mktemp); printf '%s\n' "$SUDO_LINE" > "$want"
    if [ "$LIVE" = 1 ]; then
        visudo -cf "$want" >/dev/null || { rm -f "$want"; die "visudo отверг строку sudoers"; }
    fi
    cmp -s "$want" "$dst" 2>/dev/null || put "$want" /etc/sudoers.d/runner
    rm -f "$want"
    reg /etc/sudoers.d/runner root:root 440
}
SLICE='[Unit]
Description=Коробки прогонов runner (потолок, спека §7.6)

[Slice]
CPUQuota=600%
MemoryMax=16G
MemorySwapMax=0
TasksMax=8192
IOWeight=50'
setup_slice() {
    mkdirs /etc/systemd/system
    local dst; dst=$(P /etc/systemd/system/runner.slice) changed=0
    printf '%s\n' "$SLICE" | cmp -s - "$dst" 2>/dev/null || changed=1
    put_text /etc/systemd/system/runner.slice "$SLICE"
    reg /etc/systemd/system/runner.slice root:root 644
    if [ "$LIVE" = 1 ] && [ "$changed" = 1 ]; then systemctl daemon-reload; fi
    return 0
}

# ---------- needrestart ----------
# unattended-upgrades зовёт needrestart, тот перезапускает юниты с устаревшими библиотеками —
# и transient-коробки runner-* посреди прогона (живьём 26.11 06:34: libexpat1 → python3, четыре
# коробки сняты, сборщик отдал «готов» с пустыми ступенями). Коробки одноразовые: не трогать.
NEEDRESTART_CONF='# runner (спека §7.5): коробки прогонов runner-* одноразовые, needrestart их не перезапускает
$nrconf{override_rc}{qr(^runner-.*\.service$)} = 0;'
setup_needrestart() {
    mkdirs /etc/needrestart/conf.d
    put_text /etc/needrestart/conf.d/runner.conf "$NEEDRESTART_CONF"
    reg /etc/needrestart/conf.d/runner.conf root:root 644
}

install_all() {
    [ "$LIVE" = 0 ] || [ "$(id -u)" = 0 ] || die "на сервере — только от root"
    setup_users
    setup_image
    setup_fstab
    setup_mount
    setup_layout
    setup_code
    setup_ssh
    setup_sudoers
    setup_slice
    setup_needrestart
    write_manifest
    say "готово ($([ "$LIVE" = 1 ] && echo сервер || echo "стенд $DESTDIR"))"
}

# ---------- самотест ----------
tree_hash() { (cd "$1" && find . -printf '%p %m %s\n' | LC_ALL=C sort && find . -type f -print0 | LC_ALL=C sort -z | xargs -0 sha256sum) | sha256sum | cut -c1-16; }
selftest() {
    local T bad=0 h1 h2 D rc
    T=$(mktemp -d /tmp/runner-setup-selftest-XXXXXX); D="$T/root"
    chk() { if [ "$2" = "$3" ]; then echo "  ок    $1"; else echo "  ПЛОХО $1: ждали «$2», вышло «$3»"; bad=$((bad+1)); fi; }
    mkdir -p "$D/etc"
    printf 'LABEL=root / ext4 defaults 0 1\n' > "$D/etc/fstab"
    printf 'root:x:0:0:root:/root:/bin/bash\n' > "$D/etc/passwd"
    printf 'root:x:0:\n' > "$D/etc/group"
    printf 'ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAItest k@h\n' > "$T/k.pub"
    printf 'ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIupdate runner-update\n' > "$T/u.pub"
    # Подставной sshd -T: нестандартный файл ключей root (как у чужой копии на сервере) и уже
    # дописанный наш путь (второй прогон на сервере видит свой 40-runner.conf) — он не удваивается.
    mkdir -p "$T/bin"
    printf '#!/bin/sh\necho "port 22"\necho "authorizedkeysfile /etc/sample-27/keys/%%u .ssh/authorized_keys /etc/ssh/runner_keys/%%u"\n' > "$T/bin/sshd"
    chmod +x "$T/bin/sshd"
    for _ in 1 2; do
        PATH="$T/bin:$PATH" DESTDIR="$D" RUNNER_SRC="$RUNNER_SRC" bash "$0" --key "$T/k.pub" --update-key "$T/u.pub" > "$T/run.log" 2>&1; rc=$?
        chk "прогон: код" 0 "$rc"
        [ "$rc" = 0 ] || cat "$T/run.log"
        [ -z "${h1:-}" ] && h1=$(tree_hash "$D") || h2=$(tree_hash "$D")
    done
    chk "второй прогон без изменений" "$h1" "$h2"
    chk "fstab: строка с nofail, одна" 1 "$(grep -c 'nofail' "$D/etc/fstab")"
    chk "fstab: прежняя строка цела" 1 "$(grep -cx 'LABEL=root / ext4 defaults 0 1' "$D/etc/fstab")"
    chk "sudoers: одна строка" 1 "$(grep -vc '^[[:space:]]*\(#\|$\)' "$D/etc/sudoers.d/runner")"
    chk "ключ: строка с command и restrict" 1 "$(grep -c '^command="/usr/local/bin/runner-entry",restrict ssh-ed25519 ' "$D/etc/ssh/runner_keys/runner")"
    chk "ключ обновления: command=runner-update и restrict" 1 "$(grep -c '^command="/usr/local/sbin/runner-update",restrict ssh-ed25519 ' "$D/etc/ssh/runner_keys/root")"
    chk "вход обновления поставлен" 1 "$([ -x "$D/usr/local/sbin/runner-update" ] && echo 1 || echo 0)"
    chk "sshd: Match User root — действующие файлы root из sshd -T и runner_keys" "    AuthorizedKeysFile /etc/sample-27/keys/%u .ssh/authorized_keys /etc/ssh/runner_keys/%u" "$(sed -n '/^Match User root/,$p' "$D/etc/ssh/sshd_config.d/40-runner.conf" | grep AuthorizedKeysFile)"
    chk "образ не создан" "" "$(find "$D" -type f -size +10M)"
    rm -rf "$T"
    if [ "$bad" = 0 ]; then echo "SELFTEST runner-setup: зелёный"; return 0; fi
    echo "SELFTEST runner-setup: КРАСНЫЙ ($bad)"; return 1
}

while [ $# -gt 0 ]; do
    case "$1" in
        --selftest) selftest; exit $? ;;
        --key) [ $# -ge 2 ] || die "--key без файла"; KEY_FILE=$2; shift 2 ;;
        --update-key) [ $# -ge 2 ] || die "--update-key без файла"; UPDATE_KEY_FILE=$2; shift 2 ;;
        *) die "неизвестный довод: $1" ;;
    esac
done
install_all
