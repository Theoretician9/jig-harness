#!/usr/bin/env bash
# Проба установщика runner (harness/runner/runner-setup.sh, спека runner §7.1–7.7)
# на стенде DESTDIR: свой временный корень, без root, без сервера.
#
# Дверь: RUNNER_SETUP=<путь к установщику> (по умолчанию harness/runner/runner-setup.sh
# рядом с пробой). Код стороны runner установщик берёт из RUNNER_SRC (проба даёт
# harness/runner/ дерева), иначе — из каталога самого установщика: так испорченная
# копия установщика в чужом каталоге ставит тот же код.
#
# ДОГОВОР РЕЖИМА DESTDIR (запуск `DESTDIR=<корень> bash runner-setup.sh`, не root):
#  * всё пишется под $DESTDIR (пути — как на сервере, с приставкой $DESTDIR);
#    useradd, mount, chown, systemctl, sshd reload НЕ зовутся; образ
#    /var/lib/runner.img не создаётся (ни одного файла больше 10 МБ, даже разреженного);
#  * пользователи и группы — ДОПИСАННЫМИ строками в $DESTDIR/etc/passwd и
#    $DESTDIR/etc/group (чужие строки байт-в-байт, новые — только в конце, имя runner*);
#  * $DESTDIR/.runner-setup-manifest — то, что на сервере сделали бы chown/chmod
#    и useradd. Строки через TAB, по одной на путь или пользователя:
#      <абсолютный путь на сервере>\t<владелец>:<группа>\t<права восьмерично, 3–4 цифры>
#      user\t<имя>\t<все группы через запятую, основная первой>
#    Путь в манифесте встречается один раз и существует под $DESTDIR.
#  * повторный прогон на том же DESTDIR не меняет ни байта, ни прав (sha256 дерева).
#
# Случаи и поломка, которая оставит случай ЗЕЛЁНЫМ (дыра пробы, названная заранее):
#  1 «установщик есть» — нет файла → КРАСНО. Зелёный при пустом файле-заглушке:
#    его ловят остальные случаи.
#  2 «самотест установщика» — --selftest код 0. Зелёный, если самотест пустой;
#    за это отвечает эта проба, не самотест.
#  3 «второй прогон без изменений» — sha256 и права дерева совпадают. Зелёный,
#    если установщик меняет только время (mtime не судится).
#  4 «fstab: строка runner одна и точная». Зелёный, если строка верна, а образа
#    на сервере нет — это судит проба сервера (T5 шаг 4).
#  5 «sudoers: одна строка». Зелёный, если visudo -cf не зовётся (в DESTDIR его
#    нет); это видно только на сервере.
#  6 «40-runner.conf» — Match User runner и четыре правила; у Match User root файлы ключей —
#    ответ подставного sshd -T плюс runner_keys (чужие ключи root не отваливаются). Зелёный при правилах
#    ВНЕ блока Match (вторая строка Match до них): порядок судится грубо — правило
#    после строки Match.
#  7 «runner.slice» — пять потолков. Зелёный при лишнем ключе, ослабляющем
#    потолок (например CPUQuota второй раз) — ловится, ключ считается один раз.
#  8 «раскладка §7.2–7.3» — права/владельцы в манифесте. Зелёный, если манифест
#    врёт про то, что делает chown на сервере: манифест и chown — один список
#    в установщике (договор), иначе проба судит бумагу.
#  9 «пользователи» — runner, runner-s1…N (N — места.всего из runner.yaml рядом с кодом),
#    runner-box, nologin, домашний каталог runner, не в docker/sudo/agent/harness-panel.
#    Зелёный при группе, дописанной в /etc/group строкой «docker2…» — ловится: чужая
#    группа по имени, не префиксу. Коробок меньше мест — runner-job занимает место без
#    пользователя (getpwnam runner-sN, 11.12): N берётся из данных, не из пробы.
# 10 «чужое цело» — чужие файлы байт-в-байт, fstab/passwd/group — прежние строки
#    префиксом, новые — только runner*; ни один чужой файл не удалён. Зелёный,
#    если установщик портит чужой файл, которого стенд не положил.
# 11 «код стороны runner» — шесть файлов (с runner-boot) байт-в-байт с RUNNER_SRC. Зелёный при
#    подмене прав (судит случай 8).
# 12 «образ не создан на стенде». Зелёный, если образ создаётся, но мал.
# 13 «pre-receive» — восемь потоков ссылок (с «вход»), код выхода. Зелёный, если хук верен на
#    стенде, но runner-entry на сервере не тот (путь подменён на стендовый).
# 14 «новые файлы — только из манифеста». Зелёный при лишнем файле внутри
#    repo/*.git (не судится: там пишет git).
# Не судимо на стенде (LIVE=0 их обходит): mkfs поверх образа, откат 40-runner.conf
# при провале sshd -t, visudo, chown — это проба сервера (T5 шаг 4).
set -uo pipefail
HERE=$(dirname "$(readlink -f "$0")")
SETUP="${RUNNER_SETUP:-$HERE/../harness/runner/runner-setup.sh}"
SRC="${RUNNER_SRC:-$HERE/../harness/runner}"
T=$(mktemp -d /tmp/proba-runner-setup-XXXXXX); trap 'rm -rf "$T"' EXIT
D="$T/root"
bad=0; n=0
check() { n=$((n+1)); if [ "$2" = "$3" ]; then echo "ок: $1"; else echo "КРАСНО: $1: ждали «$2», вышло «$3»"; bad=$((bad+1)); fi; }

FSTAB_LINE='/var/lib/runner.img /srv/runner ext4 loop,nofail,x-systemd.device-timeout=10s 0 2'
SUDO_LINE='runner ALL=(root) NOPASSWD: /usr/local/sbin/runner-job'
CODE="usr/local/bin/runner-entry usr/local/sbin/runner-job usr/local/sbin/runner-collect usr/local/lib/runner/runner-prepare usr/local/lib/runner/runner-run usr/local/lib/runner/runner-boot"

# Чужое, положенное до установщика (как на сервере 13.140.143.122, замер 25.11).
seed() {
    mkdir -p "$D/etc/sudoers.d" "$D/etc/ssh/sshd_config.d" "$D/opt/sample-27" "$D/etc/sample-27/secrets"
    printf 'LABEL=cloudimg-rootfs\t/\text4\tdiscard,errors=remount-ro\t0 1\n' > "$D/etc/fstab"
    printf 'agent ALL=(root) NOPASSWD: /usr/local/sbin/harness-run-in-checks\n' > "$D/etc/sudoers.d/other"
    printf 'PasswordAuthentication no\n' > "$D/etc/ssh/sshd_config.d/50-cloud-init.conf"
    printf 'данные sample-27\n' > "$D/opt/sample-27/x"
    printf 'секрет\n' > "$D/etc/sample-27/secrets/k"
    printf '%s\n' 'root:x:0:0:root:/root:/bin/bash' 'ubuntu:x:1000:1000::/home/ubuntu:/bin/bash' \
        'agent:x:1001:1001::/home/user:/bin/bash' > "$D/etc/passwd"
    printf '%s\n' 'root:x:0:' 'sudo:x:27:ubuntu' 'docker:x:112:agent' 'agent:x:1001:' \
        'harness-panel:x:988:agent' 'ubuntu:x:1000:' > "$D/etc/group"
}
# Подставной sshd -T: у root на сервере свой файл ключей чужой копии — блок Match User root его сохраняет.
mkdir -p "$T/bin"
printf '#!/bin/sh\necho "authorizedkeysfile /etc/sample-27/keys/%%u .ssh/authorized_keys"\n' > "$T/bin/sshd"; chmod +x "$T/bin/sshd"
tree_hash() { (cd "$D" && find . -printf '%p %m %s\n' | LC_ALL=C sort && find . -type f -print0 | LC_ALL=C sort -z | xargs -0 sha256sum) | sha256sum | cut -c1-16; }
install_once() { PATH="$T/bin:$PATH" DESTDIR="$D" RUNNER_SRC="$SRC" bash "$SETUP" > "$T/setup.log" 2>&1; echo $?; }

# 1
if [ ! -f "$SETUP" ]; then
    check "установщик есть" "есть" "нет файла $SETUP"
    echo "ПРОБА КРАСНАЯ: $bad из $n (остальные 11 случаев не прогнаны: судить нечего)"; exit 1
fi
check "установщик есть" "есть" "есть"
# 2
# RUNNER_SRC — код дерева: копия установщика в чужом каталоге без него краснела бы здесь любой мутацией.
DESTDIR='' RUNNER_SRC="$SRC" bash "$SETUP" --selftest > "$T/selftest.log" 2>&1; check "самотест установщика" 0 "$?"

seed
mkdir -p "$T/before"; cp -a "$D/." "$T/before/"
check "первый прогон: код" 0 "$(install_once)"
h1=$(tree_hash)
check "второй прогон: код" 0 "$(install_once)"
# 3
check "второй прогон без изменений" "$h1" "$(tree_hash)"

# 4
check "fstab: строка runner одна и точная" 1 "$(grep -cxF -- "$FSTAB_LINE" "$D/etc/fstab")"
check "fstab: иных строк о runner нет" 1 "$(grep -c 'runner' "$D/etc/fstab")"
# 5
check "sudoers: одна строка" "$SUDO_LINE" "$(grep -v '^[[:space:]]*\(#\|$\)' "$D/etc/sudoers.d/runner" 2>/dev/null)"
# needrestart после unattended-upgrades перезапускает юниты с устаревшими библиотеками —
# и transient-коробки runner-* посреди прогона (живьём 26.11 06:34: libexpat1 → python3,
# четыре коробки сняты). Один файл conf.d с override — коробки одноразовые, их не трогать.
check "needrestart: коробки runner-* не перезапускать" '$nrconf{override_rc}{qr(^runner-.*\.service$)} = 0;' "$(grep -v '^[[:space:]]*\(#\|$\)' "$D/etc/needrestart/conf.d/runner.conf" 2>/dev/null)"
# 6
C="$D/etc/ssh/sshd_config.d/40-runner.conf"
for rule in 'AuthorizedKeysFile /etc/ssh/runner_keys/%u' 'DisableForwarding yes' 'PermitTTY no' 'PasswordAuthentication no'; do
    got=$(awk -v r="$rule" '{$1=$1} $0=="Match User runner"{m=1; next} /^Match /{m=0} m && $0==r{c++} END{print c+0}' "$C" 2>/dev/null)
    check "40-runner.conf: «$rule» под Match User runner" 1 "${got:-0}"
done
check "40-runner.conf: файлы ключей root — из sshd -T и runner_keys" \
    "AuthorizedKeysFile /etc/sample-27/keys/%u .ssh/authorized_keys /etc/ssh/runner_keys/%u" \
    "$(awk '{$1=$1} $0=="Match User root"{m=1; next} /^Match /{m=0} m && /^AuthorizedKeysFile /' "$C" 2>/dev/null)"
check "40-runner.conf: Match User runner один" 1 "$(grep -c '^[[:space:]]*Match User runner[[:space:]]*$' "$C" 2>/dev/null || true)"
# 7
S="$D/etc/systemd/system/runner.slice"
for kv in CPUQuota=600% MemoryMax=16G MemorySwapMax=0 TasksMax=8192 IOWeight=50; do
    check "runner.slice: $kv" "$kv" "$(grep "^${kv%%=*}=" "$S" 2>/dev/null | tr '\n' ' ' | sed 's/ $//')"
done

# 8 Раскладка (§7.2, §7.3, §7.4, §7.6): путь → владелец:группа права.
M="$D/.runner-setup-manifest"
want_layout() { cat <<'L'
/srv/runner	root:root	755
/srv/runner/home	root:root	755
/srv/runner/repo/project.git	runner:runner-box	750
/srv/runner/repo/package.git	runner:runner-box	750
/srv/runner/hooks/pre-receive	root:root	755
/srv/runner/conf/runner.yaml	root:root	644
/srv/runner/jobs	root:runner	750
/srv/runner/slots	root:runner	750
/srv/runner/results	root:runner	750
/etc/ssh/runner_keys	root:root	755
/etc/ssh/sshd_config.d/40-runner.conf	root:root	644
/etc/sudoers.d/runner	root:root	440
/etc/systemd/system/runner.slice	root:root	644
/etc/needrestart/conf.d/runner.conf	root:root	644
/usr/local/bin/runner-entry	root:root	755
/usr/local/sbin/runner-job	root:root	755
/usr/local/sbin/runner-collect	root:root	755
/usr/local/lib/runner/runner-prepare	root:root	755
/usr/local/lib/runner/runner-run	root:root	755
/usr/local/lib/runner/runner-boot	root:root	755
L
}
while IFS=$'\t' read -r p own mode; do
    got=$(awk -F'\t' -v p="$p" '$1==p{print $2" "$3}' "$M" 2>/dev/null | tr '\n' '|' | sed 's/|$//')
    check "раскладка $p" "$own $mode" "$got"
    [ -e "$D$p" ] || check "раскладка $p под DESTDIR" "есть" "нет"
done < <(want_layout)
# run/ — прогоны соседей: иным (agent, копии) ни читать, ни входить (§7.8 обратное).
check "раскладка /srv/runner/run закрыта для иных" 0 "$(awk -F'\t' '$1=="/srv/runner/run"{print substr($3, length($3))}' "$M" 2>/dev/null)"
check "манифест: путь один раз" "" "$(awk -F'\t' '$1!="user"{print $1}' "$M" 2>/dev/null | sort | uniq -d | tr '\n' ' ')"
# Ключ конфига git — разбором файла: проба сама git не зовёт.
git_key() {  # $1=файл $2=раздел $3=ключ → значения (каждое на строке)
    awk -v s="$2" -v k="$3" '
        /^[[:space:]]*\[/ { sec=tolower($0); gsub(/[][[:space:]]/, "", sec); next }
        sec==tolower(s) { line=$0; sub(/^[[:space:]]+/, "", line); split(line, kv, /[[:space:]]*=[[:space:]]*/)
                          if (tolower(kv[1])==tolower(k)) print kv[2] }' "$1" 2>/dev/null
}
# pre-receive — поведением, а не наличием: копия хука смотрит в runner-entry стенда.
ID=sample-19-4242-1763900000000000000
sed "s#/usr/local/bin/runner-entry#$D/usr/local/bin/runner-entry#" "$D/srv/runner/hooks/pre-receive" > "$T/hook"
# «вход» — коммит master, из которого runner-boot достаёт груз (план-вход-сам §2).
for case in "0 refs/runs/$ID/основа refs/runs/$ID/предмет refs/runs/$ID/база refs/runs/$ID/пакет" \
            "0 refs/runs/$ID/вход" "0 refs/runs/$ID/основа refs/runs/$ID/вход" \
            "1 refs/heads/main" "1 refs/runs/$ID/чужое" "1 refs/runs/$ID/x/основа" "1 refs/runs/bad_id/основа" \
            "1 refs/runs/$ID/основа refs/tags/v1"; do
    set -- $case; want=$1; shift
    printf '0000 1111 %s\n' "$@" | bash "$T/hook" 2>/dev/null; check "pre-receive: $*" "$want" "$?"
done
for r in project package; do
    G="$D/srv/runner/repo/$r.git/config"
    check "репозиторий $r: receive.fsckObjects" true "$(git_key "$G" receive fsckObjects)"
    check "репозиторий $r: core.hooksPath" /srv/runner/hooks "$(git_key "$G" core hooksPath)"
done

# 9 Пользователи (§7.1).
groups_of() { awk -F'\t' -v u="$1" '$1=="user" && $2==u{print $3}' "$M" 2>/dev/null; }
check "пользователь runner: основная группа runner" runner "$(groups_of runner | cut -d, -f1)"
# sshd запускает принудительную команду оболочкой входа: у runner она живая, у коробок — nologin.
check "пользователь runner: дом и оболочка" "/srv/runner/home:/bin/sh" \
    "$(awk -F: '$1=="runner"{print $6":"$7}' "$D/etc/passwd")"
check "группа runner-box есть" 1 "$(grep -c '^runner-box:' "$D/etc/group")"
SEATS=$(python3 -c 'import sys, yaml; print(yaml.safe_load(open(sys.argv[1], encoding="utf-8"))["места"]["всего"])' \
    "$SRC/../config/runner.yaml")
check "коробок в манифесте столько же, сколько мест" "$SEATS" "$(awk -F'\t' '$1=="user" && $2 ~ /^runner-s[0-9]+$/' "$M" | wc -l)"
# Число коробок — из данных, не константа под нынешние 10: стенд с тремя местами даёт три коробки.
mkdir -p "$T/three/config" "$T/three-root/etc"
cp -a "$SRC" "$T/three/runner"
sed 's/^\(  всего:\).*/\1 3/' "$SRC/../config/runner.yaml" > "$T/three/config/runner.yaml"
cp "$T/before/etc/passwd" "$T/before/etc/group" "$T/before/etc/fstab" "$T/three-root/etc/"
PATH="$T/bin:$PATH" DESTDIR="$T/three-root" RUNNER_SRC="$T/three/runner" bash "$SETUP" > "$T/three.log" 2>&1
check "три места — три коробки" "runner-s1 runner-s2 runner-s3" \
    "$(awk -F'\t' '$1=="user" && $2 ~ /^runner-s[0-9]+$/ {print $2}' "$T/three-root/.runner-setup-manifest" | tr '\n' ' ' | sed 's/ $//')"
for i in $(seq 1 "$SEATS"); do
    u="runner-s$i"
    check "$u: в runner-box" 1 "$(groups_of "$u" | tr , '\n' | grep -cx runner-box)"
    check "$u: nologin" /usr/sbin/nologin "$(awk -F: -v u="$u" '$1==u{print $7}' "$D/etc/passwd")"
done
for u in runner $(seq -f 'runner-s%g' 1 "$SEATS"); do
    bad_g=$(groups_of "$u" | tr , '\n' | grep -xE 'docker|sudo|agent|harness-panel' | tr '\n' ' ')
    in_file=$(awk -F: -v u="$u" '$1 ~ /^(docker|sudo|agent|harness-panel)$/ {n=split($4,a,","); for(i=1;i<=n;i++) if(a[i]==u) print $1}' "$D/etc/group" | tr '\n' ' ')
    check "$u: не в docker/sudo/agent/harness-panel" "" "$bad_g$in_file"
done
check "uid новых пользователей не совпадают с прежними" "" \
    "$(awk -F: '{print $3}' "$D/etc/passwd" | sort | uniq -d | tr '\n' ' ')"

# 10 Чужое цело.
for f in etc/sudoers.d/other etc/ssh/sshd_config.d/50-cloud-init.conf opt/sample-27/x etc/sample-27/secrets/k; do
    if cmp -s "$T/before/$f" "$D/$f"; then r=цел; else r=изменён; fi
    check "чужое: $f" цел "$r"
done
for f in etc/fstab etc/passwd etc/group; do
    size=$(stat -c %s "$T/before/$f")
    if head -c "$size" "$D/$f" | cmp -s - "$T/before/$f"; then r=префикс; else r=изменён; fi
    check "чужое: $f — прежние строки целы" префикс "$r"
done
check "чужое: в passwd дописаны только runner*" "" \
    "$(tail -n +"$(($(wc -l < "$T/before/etc/passwd") + 1))" "$D/etc/passwd" | grep -v '^runner\(-s[0-9]\+\)\?:' | tr '\n' ' ')"
check "чужое: в group дописаны только runner*" "" \
    "$(tail -n +"$(($(wc -l < "$T/before/etc/group") + 1))" "$D/etc/group" | grep -v '^runner\(-s[0-9]\+\|-box\)\?:' | tr '\n' ' ')"
check "чужое: ни один файл не удалён" "" \
    "$(cd "$T/before" && find . -type f | while read -r f; do [ -e "$D/$f" ] || printf '%s ' "$f"; done)"

# Новые файлы вне репозиториев — только из манифеста: лишний sudoers.d или sshd_config.d
# (вторая строка sudo мимо /etc/sudoers.d/runner) иначе прошёл бы зелёным.
check "новые файлы — только из манифеста" "" "$(cd "$D" && find . -type f -printf '%P\n' | while read -r f; do
    [ -e "$T/before/$f" ] && continue
    case "$f" in .runner-setup-manifest|srv/runner/repo/project.git/*|srv/runner/repo/package.git/*) continue;; esac
    awk -F'\t' -v p="/$f" '$1==p{f=1} END{exit !f}' "$M" || printf '%s ' "$f"
done)"

# 11 Код стороны runner — то, что лежит в RUNNER_SRC.
for c in $CODE; do
    if cmp -s "$SRC/$(basename "$c")" "$D/$c"; then r=равен; else r=иной; fi
    check "код: /$c" равен "$r"
done
# 12
check "образ не создан на стенде" "" "$(find "$D" -type f -size +10M -printf '%P ' )"

if [ "$bad" = 0 ]; then echo "ПРОБА ЗЕЛЁНАЯ: $n проверок"; exit 0; fi
echo "ПРОБА КРАСНАЯ: $bad из $n"; exit 1
