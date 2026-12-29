#!/usr/bin/env bash
# Проба: установка от обычного пользователя без root и без sudo (К-1, К-8 спеки установки
# без root). Слово владельца 10.12:
# «харнес должен ставиться и работать полностью без необходимости в рут».
#
# Судит scripts/install-user.sh: доходит до финала с кодом 0; каждый шаг, которому нужен root,
# выключен строкой «без root: …»; ни одной записи вне временного HOME; владельцу не
# называется ни одна команда sudo; без tmux — отказ с его именем. И хук в USTANOVIT.sh:
# без root и без sudo установщик передаёт работу install-user.sh.
#
# Условие проба создаёт сама: свой каталог, подставной пакет (раскладчик, библиотека
# расписаний) и подставные sudo/systemctl/loginctl/curl/crontab/tmux; сеть, /etc и живой
# crontab не трогаются. PATH собран из ссылок на системные программы БЕЗ подменяемых —
# иначе живой tmux или sudo проскочили бы мимо подставы.
# Двери мутаций: INSTALL_USER_UNDER_TEST, PREREQUISITES_LIST_UNDER_TEST, USTANOVIT_UNDER_TEST.
set -u
here=$(cd "$(dirname "$0")/.." && pwd)
src=${INSTALL_USER_UNDER_TEST:-$here/scripts/install-user.sh}
fail=0; total=0
ok()  { total=$((total+1)); echo "OK: $1"; }
bad() { total=$((total+1)); fail=$((fail+1)); echo "FAIL: $1"; }
check() { if eval "$2"; then ok "$1"; else bad "$1"; fi; }

T=$(mktemp -d -t proba-install-user-XXXXXX)
trap 'chmod -R u+w "$T" 2>/dev/null; rm -rf "$T"' EXIT

# ── системные программы без подменяемых ──────────────────────────────────────
SUBST="sudo systemctl loginctl curl crontab tmux claude"
mkdir -p "$T/sys"
for d in /usr/local/bin /usr/bin /bin; do
  for f in "$d"/*; do
    n=${f##*/}
    case " $SUBST " in *" $n "*) continue ;; esac
    [ -e "$T/sys/$n" ] || ln -s "$f" "$T/sys/$n"
  done
done

# ── подставы ────────────────────────────────────────────────────────────────
mkdir -p "$T/stub" "$T/calls"
mk() { printf '#!/bin/bash\n%s\n' "$2" > "$T/stub/$1"; chmod +x "$T/stub/$1"; }
mk sudo 'echo "sudo $*" >> "$CALLS/sudo"; exit 1'
mk systemctl 'echo "systemctl $*" >> "$CALLS/systemctl"; [ "$1" = --user ] && [ "${STUB_USER_SYSTEMD:-1}" = 1 ]'
mk loginctl 'echo "loginctl $*" >> "$CALLS/loginctl"; [ "${STUB_LINGER:-1}" = 1 ]'
# Родной установщик Claude Code: скрипт, который кладёт claude в ~/.local/bin.
mk curl 'echo "curl $*" >> "$CALLS/curl"
cat <<"EOS"
v=${1:-latest}; mkdir -p "$HOME/.local/bin"
printf "#!/bin/sh\necho \"%s (Claude Code)\"\n" "${v#latest}9.9.9" > "$HOME/.local/bin/claude"
chmod +x "$HOME/.local/bin/claude"
EOS'
mk crontab 'echo "crontab $*" >> "$CALLS/crontab"
case "$1" in -l) [ -f "$CRONTAB_STORE" ] && cat "$CRONTAB_STORE" || { echo "no crontab" >&2; exit 1; } ;;
  -) [ -z "${CRONTAB_DENIED:-}" ] || { echo "not allowed" >&2; exit 1; }; cat > "$CRONTAB_STORE" ;; *) exit 2 ;; esac'
mk tmux 'echo "tmux $*" >> "$CALLS/tmux"; exit 0'

# ── подставной пакет ────────────────────────────────────────────────────────
pkg="$T/pkg/harness"
mkdir -p "$pkg/config" "$pkg/scripts/lib"
printf 'BACKUP_DIR="/var/backups/harness"\n' > "$pkg/config/harness.conf"
echo 'jobs: []' > "$pkg/config/system-jobs.yaml"
cp "$here/scripts/lib/config.sh" "$pkg/scripts/lib/config.sh"   # загрузчик конфига — настоящий
cp "$here/scripts/lib/prerequisites.sh" "$here/scripts/lib/schedule_guard.py" "$here"/scripts/lib/layout_*.sh "$pkg/scripts/lib/"
for d in "$here/harness/config" "$here/config"; do [ ! -f "$d/prerequisites.txt" ] || cp "$d/prerequisites.txt" "$pkg/config/"; done
[ -z "${PREREQUISITES_LIST_UNDER_TEST:-}" ] || cp "$PREREQUISITES_LIST_UNDER_TEST" "$pkg/config/prerequisites.txt"
cp "$here/scripts/lib/install_mark.sh" "$here/scripts/lib/claude_consent.py" "$pkg/scripts/lib/"
cat > "$pkg/scripts/lib/process_library.py" <<'EOF'
import sys
if sys.argv[1] == "cron-lines":
    reg, proj, log = sys.argv[2:5]
    print(f"*/10 * * * *  {proj}/scripts/run-background.sh demo -- {proj}/harness/demons/demo.sh >>{log}/demo.log 2>&1")
EOF
# Раскладчик пакета под не-root называет владельцу «sudo cp …»: установка без root
# не вправе пропустить эту строку к человеку.
cat > "$pkg/razlozhit-harnes.sh" <<'EOF'
#!/bin/bash
set -eu
. "${HARNESS_INSTALL_CONF:?}"
mkdir -p "$PROJECT_DIR/scripts" "$PROJECT_DIR/harness/demons"
printf '#!/bin/bash\necho start >> "$CALLS/start-agent"\n' > "$PROJECT_DIR/scripts/start-agent.sh"
printf '#!/bin/bash\necho dispatcher\n' > "$PROJECT_DIR/scripts/tg-dispatcher.sh"
chmod +x "$PROJECT_DIR/scripts/"*.sh
echo "$HARNESS_CONF" > "$CALLS/razlozhit-conf"
echo "ВНИМАНИЕ: нет прав на запись в /etc/harness — выполните: sudo cp '$0' /etc/harness/harness.conf"
EOF
# Нет файла — судим пустой: проба красная по каждому свойству, а не одним «нет файла».
if [ -f "$src" ]; then cp "$src" "$pkg/scripts/install-user.sh"; else : > "$pkg/scripts/install-user.sh"; fi

# ── прогон ──────────────────────────────────────────────────────────────────
run() {  # $1 = имя стенда; дальше — окружение VAR=знач; печатает код в $T/$1.rc
  local name=$1; shift
  local H="$T/$name/home"
  mkdir -p "$H" "$T/$name/tmp" "$T/$name/calls"
  touch "$T/$name/before"
  ( cd "$H" && env -i HOME="$H" USER=proba LOGNAME=proba TMPDIR="$T/$name/tmp" \
      PATH="$T/stub:$T/sys" CALLS="$T/$name/calls" CRONTAB_STORE="$T/$name/crontab" \
      PROJECT_NAME=proba TG_CHAT_ID=42 BOT_TOKEN=123:abc "$@" \
      bash "$pkg/scripts/install-user.sh" > "$T/$name/out" 2>&1; echo $? > "$T/$name/rc" )
}
[ -f "$src" ] || bad "нет $src"

# А. linger и user-systemd есть: агент — user-юнитом.
run linger STUB_LINGER=1
H="$T/linger/home"; O="$T/linger/out"
check "А: код 0" '[ "$(cat $T/linger/rc)" = 0 ]'
for what in панель docker ufw swappiness sudoers reboot; do
  check "А: «без root:» про $what" 'grep -q "^без root:.*$what" "$O"'
done
check "А: в выводе нет команды sudo владельцу" '! grep -Eq "(^|[^[:alnum:]_-])sudo[[:space:]]" "$O"'
check "А: sudo не звался" '[ ! -s "$T/linger/calls/sudo" ]'
check "А: systemctl — только --user" '[ -s "$T/linger/calls/systemctl" ] && ! grep -qv "^systemctl --user" "$T/linger/calls/systemctl"'
check "А: Claude Code в ~/.local/bin" '[ -x "$H/.local/bin/claude" ]'
check "А: конфиг под ~/.harness" '[ -f "$H/.harness/install.conf" ] && [ -f "$H/.harness/harness.conf" ]'
check "А: раскладчик читал конфиг из ~/.harness" '[ "$(cat $T/linger/calls/razlozhit-conf 2>/dev/null)" = "$H/.harness/harness.conf" ]'
check "А: install.conf — пути под HOME" '( . "$H/.harness/install.conf"; case "$PROJECT_DIR$SECRETS_DIR$LOG_DIR$STATE_DIR" in *"$H"*) [ "${PROJECT_DIR#$H/}" != "$PROJECT_DIR" ] && [ "${SECRETS_DIR#$H/}" != "$SECRETS_DIR" ] && [ "${LOG_DIR#$H/}" != "$LOG_DIR" ];; *) false;; esac )'
check "А: секреты 700, токен 600" '( . "$H/.harness/install.conf"; [ "$(stat -c %a "$SECRETS_DIR")" = 700 ] && [ "$(stat -c %a "$TG_TOKEN_FILE")" = 600 ] && [ -s "$TG_TOKEN_FILE" ] )'
check "А: токен не напечатан" '! grep -q "123:abc" "$O"'
check "А: проект разложен под HOME" '( . "$H/.harness/install.conf"; [ -x "$PROJECT_DIR/scripts/start-agent.sh" ] )'
check "А: crontab пользователя несёт демонов и HARNESS_HOME" 'grep -q "demo.sh" "$T/linger/crontab" && grep -q "^HARNESS_HOME=$H/.harness" "$T/linger/crontab"'
check "А: доверие Claude Code — только каталогу проекта" 'python3 -c "import json,sys; d=json.load(open(sys.argv[1])); sys.exit(list(d[\"projects\"]) != [sys.argv[2]])" "$H/.claude.json" "$(. "$H/.harness/install.conf"; readlink -f "$PROJECT_DIR")"'
check "А: метка «идёт установка» записана" '[ -s "$H/.harness/state/install-running" ]'
check "А: убитая по памяти проверка не гасит юнит агента" 'grep -qx "OOMPolicy=continue" "$H/.config/systemd/user/harness-agent.service" 2>/dev/null'
check "А: user-юнит агента" 'grep -q "start-agent.sh" "$H/.config/systemd/user/harness-agent.service" 2>/dev/null'
check "А: linger просился у loginctl" 'grep -q "enable-linger proba" "$T/linger/calls/loginctl"'
check "А: итог списком в конце" 'tail -n 30 "$O" | grep -q "без root:"'
check "А: итог называет режим обновлений и команду смены" 'tail -n 30 "$O" | grep "режим auto " | grep -q "write-key.py UPDATE_MODE"'
check "А: ни одной записи вне HOME" '[ -z "$(cd "$T/linger" && find . -newer before ! -path "./home*" ! -path "./calls*" ! -path ./crontab ! -path ./out ! -path ./rc ! -path . ! -path ./tmp -print)" ] && [ -z "$(ls -A "$T/linger/tmp")" ]'

# Б. linger не дали: tmux-сессия и @reboot в crontab.
run nolinger STUB_LINGER=0
O="$T/nolinger/out"
check "Б: код 0" '[ "$(cat $T/nolinger/rc)" = 0 ]'
check "Б: агент поднят сразу (start-agent.sh)" '[ -s "$T/nolinger/calls/start-agent" ]'
check "Б: @reboot в crontab" 'grep -q "^@reboot .*start-agent.sh" "$T/nolinger/crontab"'
check "Б: «без root:» про user-юнит" 'grep -q "^без root:.*linger" "$O"'
check "Б: user-юнита нет" '[ ! -e "$T/nolinger/home/.config/systemd/user/harness-agent.service" ]'

run nocron CRONTAB_DENIED=1
check "Б: crontab не принят — «не сделано», а не «сделано»" '[ "$(cat $T/nocron/rc)" = 1 ] && grep -q "НЕ СДЕЛАНО: crontab" "$T/nocron/out" && ! grep -q "сделано: crontab" "$T/nocron/out"'

# Ж. подставной дом или самотест с командами машины: расписание, linger и tmux живут по пользователю.
# Отказ обязан прийти раньше первого зова любой из них.
# За системную судья здесь принимает подставу (SYSTEM_DIRS копии), живая команда в PATH стенда не попадает.
cp "$pkg/scripts/lib/schedule_guard.py" "$T/away-guard.py"
sed -i 's|^SYSTEM_DIRS = .*|SYSTEM_DIRS = ("/",)|' "$pkg/scripts/lib/schedule_guard.py"
untouched() {  # $1 = стенд, $2 = слово причины
  check "Ж: $1 — код 1, причина названа" '[ "$(cat $T/'"$1"'/rc)" = 1 ] && grep -q "^ОТКАЗ: .*'"$2"'" "$T/'"$1"'/out"'
  check "Ж: $1 — crontab, systemctl, loginctl и tmux не звались" '[ -z "$(cd "$T/'"$1"'/calls" && ls crontab systemctl loginctl tmux start-agent 2>/dev/null)" ] && [ ! -e "$T/'"$1"'/crontab" ]'
  check "Ж: $1 — ничего не заведено" '[ -z "$(ls -A "$T/'"$1"'/home")" ]'
}
run foreign_home; untouched foreign_home "не дом пользователя"
run selftest HARNESS_SELFTEST=1; untouched selftest "идёт самотест"
cp "$T/away-guard.py" "$pkg/scripts/lib/schedule_guard.py"

# В. повтор на стенде А: crontab не двоится.
( cd "$T/linger/home" && env -i HOME="$T/linger/home" USER=proba LOGNAME=proba TMPDIR="$T/linger/tmp" \
    PATH="$T/stub:$T/sys" CALLS="$T/linger/calls" CRONTAB_STORE="$T/linger/crontab" \
    PROJECT_NAME=proba TG_CHAT_ID=42 bash "$pkg/scripts/install-user.sh" --resume > "$T/linger/out2" 2>&1 )
rc2=$?
check "В: повтор — код 0, демоны в crontab один раз" '[ "$rc2" = 0 ] && [ "$(grep -c demo.sh "$T/linger/crontab")" = 1 ]'

# Г. нет нужного — отказ до раскладки, с именем пакета. Без jq итог был «диспетчер поднят»,
# а сообщения владельца не доходили; без yaml раскладка падала на полпути.
refuses() {  # $1 = стенд, $2 = пакет
  check "Г: $1 — код не 0" '[ "$(cat $T/'"$1"'/rc)" != 0 ]'
  check "Г: $1 — отказ называет пакет $2" 'grep -q "пакет '"$2"'$" "$T/'"$1"'/out"'
  check "Г: $1 — ничего не разложено" '[ ! -e "$T/'"$1"'/home/.harness" ] && [ ! -e "$T/'"$1"'/calls/razlozhit-conf" ]'
}
mkdir "$T/away" "$T/no-yaml"
mv "$T/sys/jq" "$T/away/"; run nojq; mv "$T/away/jq" "$T/sys/"
refuses nojq jq
echo 'raise ImportError("случай пробы")' > "$T/no-yaml/yaml.py"
run noyaml PYTHONPATH="$T/no-yaml"
refuses noyaml python3-yaml
mv "$T/stub/crontab" "$T/away/"; run nocrontab; mv "$T/away/crontab" "$T/stub/"
refuses nocrontab cron
mv "$pkg/scripts/lib/prerequisites.sh" "$T/away/"; run nojudge; mv "$T/away/prerequisites.sh" "$pkg/scripts/lib/"
mv "$pkg/config/prerequisites.txt" "$T/away/"; run nolist; mv "$T/away/prerequisites.txt" "$pkg/config/"
for stand in nojudge nolist; do
  check "Г: $stand — отказ называет судью и список" '[ "$(cat $T/$stand/rc)" = 1 ] && grep -q "^ОТКАЗ: нет судьи или списка предпосылок" "$T/$stand/out"'
  check "Г: $stand — без «command not found», ничего не разложено" '! grep -q "command not found" "$T/$stand/out" && [ -z "$(ls -A "$T/$stand/home")" ]'
done
rm "$T/stub/tmux"
run notmux
check "Г: без tmux — код не 0" '[ "$(cat $T/notmux/rc)" != 0 ]'
check "Г: отказ называет tmux" 'grep -q "tmux" "$T/notmux/out"'
check "Г: ничего не разложено" '[ ! -e "$T/notmux/home/.harness/install.conf" ]'

# Д. текст: ни sudo, ни системного systemctl.
check "Д: в install-user.sh нет sudo" '! grep -v "^[[:space:]]*#" "$src" | grep -Eq "(^|[^[:alnum:]_-])sudo([[:space:]]|$)"'
check "Д: systemctl только с --user" '! grep -v "^[[:space:]]*#" "$src" | grep -E "systemctl" | grep -vq "systemctl --user"'

# Е. хук в USTANOVIT.sh: без root и без sudo — exec install-user.sh.
ust=${USTANOVIT_UNDER_TEST:-}
if [ -z "$ust" ]; then
  # Место пакета называет загрузчик: на втором сервере и в поезде оно не там, где на этой машине.
  for c in "$here/../USTANOVIT.sh" "$(. "$here/scripts/lib/config.sh"; konf_katalog_paketa)/USTANOVIT.sh"; do
    [ -f "$c" ] && { ust=$c; break; }
  done
fi
if [ -n "$ust" ]; then
  E="$T/ust"; mkdir -p "$E/harness/scripts"
  cp "$ust" "$E/USTANOVIT.sh"
  printf 'exit 0\n' > "$E/harness/razlozhit-harnes.sh"
  printf 'echo "ПУТЬ-ПОЛЬЗОВАТЕЛЯ $*"\n' > "$E/harness/scripts/install-user.sh"
  # Группы — свои у стенда: на машине пробы агент сам бывает в группе sudo.
  E_BIN=$(python3 "$here/scripts/lib/machine_stubs.py" "$E")
  printf '#!/bin/bash\n[ "$1" = -nG ] && { echo "$GROUPS_OF_USER"; exit; }\nexec "%s" "$@"\n' "$(readlink -f "$T/sys/id")" > "$E_BIN/id"
  chmod +x "$E_BIN/id"
  start() { env -i HOME="$T" PATH="$E_BIN:$T/sys" GROUPS_OF_USER="$1" bash "$E/USTANOVIT.sh" --resume 2>&1; }
  out=$(start "proba users")
  check "Е: без root и sudo — передано install-user.sh с доводами" 'grep -q "^ПУТЬ-ПОЛЬЗОВАТЕЛЯ --resume" <<<"$out"'
  check "Е: «нужен root» не печатается" '! grep -q "нужен root" <<<"$out"'
  # sudo с паролем: человек забыл sudo, и урезанная установка молча была бы не той, что он ждёт.
  for group in wheel admin sudo; do
    out=$(start "proba $group")
    check "Е: человек в группе $group — урезанная установка сама не идёт" '! grep -q "^ПУТЬ-ПОЛЬЗОВАТЕЛЯ" <<<"$out"'
  done
  check "Е: отказ называет обе двери" 'grep -q "sudo bash " <<<"$out" && grep -q "install-user.sh" <<<"$out"'
  # Право sudo бывает и без группы — строкой sudoers.
  printf '#!/bin/sh\nexit 0\n' > "$E_BIN/sudo"
  out=$(start "proba users")
  check "Е: sudo без пароля и без группы — урезанная установка сама не идёт" '! grep -q "^ПУТЬ-ПОЛЬЗОВАТЕЛЯ" <<<"$out" && grep -q "нужен root" <<<"$out"'
else
  echo "SKIP: Е — USTANOVIT.sh не найден (нет пакета рядом)"
fi

if [ "$fail" = 0 ]; then echo "ПРОБА ЗЕЛЁНАЯ: $total/$total"; exit 0; fi
echo "ПРОБА КРАСНАЯ: $((total-fail))/$total"; exit 1
