#!/usr/bin/env bash
# Проба: журналы root:adm агент читает узкой root-дверью, а не группой adm (С1 часть D, вариант 3).
#
# Откуда взята. sample-34 (находка security-visibility, 12.12): агент не читал auth.log и журналы
# nginx (root:adm) — fail2ban за семь суток не забанил никого при ~870 попытках SSH в день,
# и никто этого не видел. Владелец 20.12 выбрал вариант 3: узкое правило sudoers по пункту,
# без общей root-двери и без группы adm (она открыла бы все журналы разом).
#
# А. Дверь (scripts/read-root-logs.py → /usr/local/lib/harness/read-root-logs, root:root):
#    читает только журналы своего списка; путь и команду из довода не берёт; ссылку не
#    разворачивает; окружение не читает (sudo env_reset, а двери в root-коде нет).
# Б. Потребитель (scripts/root_logs.py) различает три исхода тремя ключами тревоги:
#    нет двери ([ -x ]), нет права (sudo -n -l ≠ 0), дверь отказала (код ≠ 0, хвост stderr).
#    Во всех трёх — «видно меньше» и код 0: работа не падает.
# В. Установщик (шаг без штампа, идёт и при --resume) ставит root-копию двери и правило
#    с `Defaults!<дверь> env_reset`, правило проходит visudo -cf; группы adm не даёт.
# Г. Сверка root-части обновления знает дверь: копия без правила получает пробел.
#
# Стенд свой: временный каталог, журналы стенда, подставные sudo и писатель тревог; root,
# живой sudo и docker не нужны. Список журналов достаётся РАЗБОРОМ двери (--список);
# пустой — провал.
# Двери мутаций: ROOT_LOGS_DOOR_UNDER_TEST, ROOT_LOGS_UNDER_TEST, UPDATE_UNDER_TEST,
# USTANOVIT_UNDER_TEST; ROOT_LOGS_PATCH — заплата к КОПИИ установщика, пока правки в пакете
# нет (пустое значение — судить без заплаты).
set -u
root=$(cd "$(dirname "$0")/.." && pwd)
here=$root
# Проба лежит и в пакете (harness/scripts), и в проекте (scripts/): в проекте рядом
# установщика нет, путь к пакету берётся у конфига.
[ -f "$here/../USTANOVIT.sh" ] || here="$(python3 -c "import sys; sys.path.insert(0, '$root/scripts/lib'); import config; print(config.katalog_paketa() / 'harness')" 2>/dev/null || true)"
door_src=${ROOT_LOGS_DOOR_UNDER_TEST:-$root/scripts/read-root-logs.py}
reader=${ROOT_LOGS_UNDER_TEST:-$root/scripts/root_logs.py}
upd=${UPDATE_UNDER_TEST:-$root/scripts/update.py}
inst_src=${USTANOVIT_UNDER_TEST:-$here/../USTANOVIT.sh}
inst_patch=${ROOT_LOGS_PATCH-$(ls "$root"/.tasks/*/С1-D-USTANOVIT-root-logs.patch 2>/dev/null | head -1)}
DOOR_PATH=/usr/local/lib/harness/read-root-logs
fail=0
ok()  { echo "ok:   $1"; }
bad() { echo "FAIL: $1"; fail=1; }
t=$(mktemp -d "${TMPDIR:-/tmp}/harness-run-XXXXXX"); trap 'rm -rf "$t"' EXIT

# ── А: дверь ──
if [ ! -f "$door_src" ]; then
  bad "А: двери $door_src нет"
else
  # Копия двери смотрит в журналы стенда: /var/log/ в тексте копии → каталог стенда.
  mkdir -p "$t/var/log" "$t/secret"
  sed "s|/var/log/|$t/var/log/|g" "$door_src" > "$t/door"; chmod 755 "$t/door"
  if grep -q 'environ' "$door_src"; then bad "А0: root-дверь читает окружение — дверь в root-коде"
  else ok "А0: root-дверь окружения не читает"; fi
  mapfile -t names < <("$t/door" --список 2>/dev/null | awk '{print $1}')
  [ "${#names[@]}" -gt 0 ] && ok "А1: список журналов разобран: ${names[*]}" || bad "А1: --список пуст или дверь не запускается"
  grep -q '^auth$' < <(printf '%s\n' "${names[@]}") && ok "А1: в списке есть auth (находка sample-34)" || bad "А1: auth.log не в списке"
  for name in "${names[@]}"; do
    path=$("$t/door" --список | awk -v n="$name" '$1 == n {print $2}')
    case $path in "$t"/var/log/*) ;; *) bad "А1: путь $name вне /var/log: $path"; continue ;; esac
    mkdir -p "$(dirname "$path")"; seq 1 300 | sed "s/^/$name /" > "$path"
  done
  out=$("$t/door" auth 5); rc=$?
  [ "$rc" = 0 ] && [ "$(printf '%s\n' "$out" | wc -l)" = 5 ] && [ "$(tail -1 <<<"$out")" = "auth 300" ] && [ "$(head -1 <<<"$out")" = "auth 296" ] \
    && ok "А2: auth 5 — последние пять строк" || bad "А2: auth 5 → rc=$rc «$(head -c 200 <<<"$out")»"
  out=$("$t/door" auth); [ "$(printf '%s\n' "$out" | wc -l)" = 200 ] && ok "А2: без числа — 200 строк" || bad "А2: без числа — $(printf '%s\n' "$out" | wc -l) строк"
  echo "ТАЙНА-СТЕНДА" > "$t/secret/shadow"
  for args in "nope" "$t/secret/shadow" "../secret/shadow" "auth 0" "auth 5001" "auth 99999" "auth 5x" "auth 5 6" "auth -5" "" "--список лишнее"; do
    # shellcheck disable=SC2086
    out=$("$t/door" $args 2>&1); rc=$?
    if [ "$rc" = 2 ] && ! grep -q "ТАЙНА" <<<"$out"; then ok "А3: «$args» — отказ кодом 2"
    else bad "А3: «$args» — rc=$rc «$(head -c 200 <<<"$out")»"; fi
  done
  rm -f "$t/var/log/auth.log"; ln -s "$t/secret/shadow" "$t/var/log/auth.log"
  out=$("$t/door" auth 5 2>&1); rc=$?
  [ "$rc" != 0 ] && ! grep -q "ТАЙНА" <<<"$out" && ok "А4: журнал-ссылка не разворачивается (rc=$rc)" || bad "А4: ссылка прочитана: rc=$rc «$out»"
  rm -f "$t/var/log/auth.log"
  out=$("$t/door" auth 5 2>&1); rc=$?
  [ "$rc" = 3 ] && ok "А5: журнала нет на машине — код 3" || bad "А5: журнала нет — rc=$rc «$out»"
  # А6. Секреты журналов маскирует дверь (root-сторона), до вывода (И-3): текст уходит в
  # контекст модели. Строка — вид секрета | что обязано исчезнуть | что обязано остаться.
  cat > "$t/var/log/auth.log" <<'EOF'
sshd[1]: Invalid user Pa ss!w0rdA from 10.0.0.1 port 22
sshd[1]: Failed password for invalid user hunter2Secret!# from 10.0.0.1 port 22 ssh2
sshd[1]: Failed password for root from 10.0.0.1 port 22 ssh2
sshd[1]: Invalid user admin from 10.0.0.1 port 5
sshd[1]: Invalid user AVeryLongPasswordTypedIntoLoginField123 from 10.0.0.1 port 5
sshd[1]: Invalid user hunter2 from 10.0.0.2 port 7
sshd[1]: Failed password for invalid user s3cr3t from 10.0.0.3 port 9 ssh2
sudo: agent : TTY=pts/0 ; PWD=/ ; USER=root ; COMMAND=/usr/bin/mysql -pSuperSecret1 db
EOF
  path=$("$t/door" --список | awk '$1 == "nginx-access" {print $2}')
  cat > "$path" <<'EOF'
1.2.3.4 - - "GET /api?key=SEKRETKEY1&x=keepme HTTP/1.1" 200
1.2.3.4 - - "GET /cb?access_token=TOK2secret HTTP/1.1" 200
1.2.3.4 - - "POST /login?user=bob&password=PW3secret HTTP/1.1" 200
1.2.3.4 - - "GET /x?sig=SIG4secret&auth=AUTH5secret HTTP/1.1" 200
1.2.3.4 - - "POST /bot123456:AAH-secretTok6/sendMessage HTTP/1.1" 200
EOF
  masked=$("$t/door" auth 50; "$t/door" nginx-access 50)
  while IFS='|' read -r kind gone kept; do
    if grep -qF -- "$gone" <<<"$masked"; then bad "А6: $kind — «$gone» в выводе двери"
    elif ! grep -qF -- "$kept" <<<"$masked"; then bad "А6: $kind — нет «$kept» (маска съела лишнее)"
    else ok "А6: $kind — скрыто, «$kept» на месте"; fi
  done <<'EOF'
пароль в поле логина (invalid user)|Pa ss!w0rdA|Invalid user [скрыто] from 10.0.0.1
пароль в поле логина (failed password)|hunter2Secret|Failed password for invalid user [скрыто] from
длинный логин|AVeryLongPasswordTypedIntoLoginField123|Invalid user [скрыто] from 10.0.0.1 port 5
пароль строчными, похож на имя (invalid user)|hunter2|Invalid user [скрыто] from 10.0.0.2 port 7
пароль строчными, похож на имя (failed password)|s3cr3t|Failed password for invalid user [скрыто] from 10.0.0.3
имя существующего пользователя|for root|Failed password for [скрыто] from 10.0.0.1
имя, похожее на пароль|user admin|Invalid user [скрыто] from 10.0.0.1 port 5
доводы sudo|SuperSecret1|COMMAND=/usr/bin/mysql [скрыто]
?key=|SEKRETKEY1|x=keepme
?access_token=|TOK2secret|access_token=[скрыто]
&password=|PW3secret|user=bob
?sig=|SIG4secret|sig=[скрыто]
&auth=|AUTH5secret|auth=[скрыто]
/bot<id>:<токен>|AAH-secretTok6|/bot123456:[скрыто]/sendMessage
EOF
  # Значение в поле логина скрыто всегда: пароль бывает похож на имя. Видно, откуда и сколько попыток.
  tries=$(grep -c "from 10.0.0.1 port" <<<"$masked")
  [ "$tries" = 5 ] && ok "А6: попытки по адресу считаются — 5 с 10.0.0.1" || bad "А6: попыток с 10.0.0.1 — $tries, ждали 5"
  # А7. FIFO на месте журнала вешал root-процесс: дверь отказывает сразу, кодом 4.
  rm -f "$t/var/log/ufw.log"; mkfifo "$t/var/log/ufw.log"
  out=$(timeout 5 "$t/door" ufw 5 2>&1); rc=$?
  # Причина названа: без проверки вида FIFO отказывал бы случайно (seek), а устройство читалось бы.
  [ "$rc" = 4 ] && grep -q "не обычный файл" <<<"$out" && ok "А7: FIFO на месте журнала — отказ кодом 4 «не обычный файл», без зависания" || bad "А7: FIFO — rc=$rc «$out»"
fi

# ── Б: потребитель, три исхода ──
mkdir -p "$t/bin" "$t/b"
# sudo стенда: «-n -l …» отвечает кодом из SUDO_L_RC; «-n <дверь> …» исполняет дверь как есть.
cat > "$t/bin/sudo" <<'EOF'
#!/bin/bash
echo "$*" >> "$STAND/sudo.log"
[ "$1" = -n ] || exit 9
shift
if [ "$1" = -l ]; then exit "${SUDO_L_RC:-0}"; fi
exec "$@"
EOF
cat > "$t/bin/alert" <<'EOF'
#!/bin/bash
echo "$*" >> "$STAND/alert.log"
EOF
cat > "$t/b/door-ok" <<'EOF'
#!/bin/bash
echo "строка журнала $1 $2"
EOF
cat > "$t/b/door-refuses" <<'EOF'
#!/bin/bash
echo "начало длинного вывода" >&2; echo "хвост-отказа-двери" >&2; exit 1
EOF
chmod +x "$t/bin/sudo" "$t/bin/alert" "$t/b/door-ok" "$t/b/door-refuses"
read_case() { # $1 — дверь, $2 — код sudo -l → вывод в $t/out, код в $t/rc
  rm -f "$t/sudo.log" "$t/alert.log"
  STAND="$t" SUDO_L_RC="$2" HARNESS_ROOT_LOGS_DOOR="$1" HARNESS_ALERT_TASK="$t/bin/alert" PATH="$t/bin:$PATH" \
    timeout 60 python3 -I "$reader" auth 50 > "$t/out" 2>&1
  echo $? > "$t/rc"
}
raised() { grep -o -- '--key [^ ]*' "$t/alert.log" 2>/dev/null | awk '{print $2}' | sort -u | tr '\n' ' '; }
resolved() { grep -o -- '--resolve [^ ]*' "$t/alert.log" 2>/dev/null | awk '{print $2}' | sort -u | tr '\n' ' '; }
if [ ! -f "$reader" ]; then
  bad "Б: потребителя $reader нет"
else
  declare -A key
  read_case "$t/b/no-such-door" 0
  key[door]=$(raised)
  [ "$(cat "$t/rc")" = 0 ] && grep -q "видно меньше" "$t/out" && [ -n "${key[door]}" ] && [ ! -s "$t/sudo.log" ] \
    && ok "Б1: нет двери — «видно меньше», код 0, тревога ${key[door]}, sudo не зван" \
    || bad "Б1: нет двери — rc=$(cat "$t/rc") тревога «${key[door]}» sudo «$(cat "$t/sudo.log" 2>/dev/null)» «$(head -c 200 "$t/out")»"
  read_case "$t/b/door-ok" 1
  key[right]=$(raised)
  [ "$(cat "$t/rc")" = 0 ] && grep -q "видно меньше" "$t/out" && [ -n "${key[right]}" ] && ! grep -qv -- '^-n -l ' "$t/sudo.log" \
    && ok "Б2: нет права — «видно меньше», тревога ${key[right]}, дверь не звана" \
    || bad "Б2: нет права — rc=$(cat "$t/rc") тревога «${key[right]}» sudo «$(cat "$t/sudo.log" 2>/dev/null)» «$(head -c 200 "$t/out")»"
  read_case "$t/b/door-refuses" 0
  key[refused]=$(raised)
  [ "$(cat "$t/rc")" = 0 ] && grep -q "видно меньше" "$t/out" && grep -q "хвост-отказа-двери" "$t/out" && [ -n "${key[refused]}" ] \
    && grep -q "хвост-отказа-двери" "$t/alert.log" \
    && ok "Б3: дверь отказала — «видно меньше» с хвостом stderr, тревога ${key[refused]}" \
    || bad "Б3: дверь отказала — rc=$(cat "$t/rc") тревога «${key[refused]}» «$(head -c 200 "$t/out")»"
  distinct=$(printf '%s\n' ${key[door]} ${key[right]} ${key[refused]} | sort -u | grep -c .)
  [ "$distinct" = 3 ] && ok "Б4: три исхода — три разных ключа: ${key[door]}${key[right]}${key[refused]}" \
    || bad "Б4: ключей тревоги не три разных: «${key[door]}» «${key[right]}» «${key[refused]}»"
  read_case "$t/b/door-ok" 0
  [ "$(cat "$t/rc")" = 0 ] && grep -qx "строка журнала auth 50" "$t/out" && [ -z "$(raised)" ] \
    && grep -qx -- "-n -l $t/b/door-ok auth 50" "$t/sudo.log" && grep -qx -- "-n $t/b/door-ok auth 50" "$t/sudo.log" \
    && ok "Б5: право есть — журнал прочитан ровно разрешённой командой, тревог нет" \
    || bad "Б5: право есть — rc=$(cat "$t/rc") sudo «$(tr '\n' ';' < "$t/sudo.log" 2>/dev/null)» «$(head -c 200 "$t/out")»"
  all_keys=$(printf '%s\n' ${key[door]} ${key[right]} ${key[refused]} | sort -u | tr '\n' ' ')
  [ -n "${all_keys// }" ] && [ "$(resolved)" = "$all_keys" ] && ok "Б5: право есть — все три тревоги сняты" \
    || bad "Б5: сняты «$(resolved)», а ждали «$all_keys»"
  got=$(python3 -I -c "import ast,sys; t=ast.parse(open(sys.argv[1]).read()); print(next(n.value.value for n in t.body if isinstance(n, ast.Assign) and getattr(n.targets[0], 'id', '') == 'DOOR'))" "$reader" 2>/dev/null)
  [ "$got" = "$DOOR_PATH" ] && ok "Б6: потребитель зовёт $DOOR_PATH" || bad "Б6: DOOR потребителя «$got», а ставится $DOOR_PATH"
  # Б7. Журнал — не UTF-8 по договору (rsyslog не экранирует 8-битные байты, окно режет
  # по байту): потребитель не падает трассой и снимает тревоги.
  printf '#!/bin/bash\nprintf "Invalid user \\xff\\xfe x\\n"\n' > "$t/b/door-bytes"; chmod +x "$t/b/door-bytes"
  read_case "$t/b/door-bytes" 0
  [ "$(cat "$t/rc")" = 0 ] && grep -q "Invalid user" "$t/out" && ! grep -q "Traceback" "$t/out" && [ -n "$(resolved)" ] \
    && ok "Б7: байты не UTF-8 — журнал выведен, код 0, тревоги сняты" \
    || bad "Б7: байты не UTF-8 — rc=$(cat "$t/rc") «$(tail -c 200 "$t/out")»"
fi

# ── Г: сверка root-части обновления знает дверь ──
gaps=$(python3 -I - "$upd" "$root/scripts" "$DOOR_PATH" <<'PY' 2>&1
import importlib.util, sys
upd, scripts, door = sys.argv[1:]
sys.path.insert(0, scripts); sys.path.insert(0, scripts + "/lib")
spec = importlib.util.spec_from_file_location("update_under_test", upd)
m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)
print("дверь в сверке" if door in m.ROOT_DOORS else "двери нет в ROOT_DOORS")
PY
)
[ "$gaps" = "дверь в сверке" ] && ok "Г: копия без правила на $DOOR_PATH получает пробел root-части" || bad "Г: $gaps"

# ── В: установщик (сухой прогон копии: свежий и --resume со штампами) ──
if [ ! -f "$inst_src" ]; then
  echo "SKIP В: установщик $inst_src не найден (проба живёт в пакете)"
else
  mkdir -p "$t/pkg" "$t/stamps" "$t/etc"
  ln -s "$here" "$t/pkg/harness"
  for u in "$here/../UNIFIED" "$here/../sluzhebnoe/UNIFIED" "$here/../../UNIFIED"; do
    [ -d "$u" ] && { ln -s "$(cd "$u" && pwd)" "$t/pkg/UNIFIED"; break; }
  done
  sed "s|^STAMP_DIR=/var/lib/harness/install-steps\$|STAMP_DIR=$t/stamps|" "$inst_src" > "$t/pkg/USTANOVIT.sh"
  if grep -q 'read-root-logs' "$t/pkg/USTANOVIT.sh"; then ok "В: правка уже в установщике — заплата не нужна"
  elif [ -n "$inst_patch" ]; then
    patch -s -p1 -d "$t/pkg" -i "$inst_patch" > "$t/patch.out" 2>&1 \
      && ok "В: заплата $(basename "$inst_patch") приложена к копии" || bad "В: заплата не легла: $(head -c 300 "$t/patch.out")"
  else echo "info: заплата к установщику не прикладывается (дверь пуста)"; fi
  dry() { HARNESS_INSTALL_CONF="$t/etc/install.conf" timeout 300 bash "$t/pkg/USTANOVIT.sh" --dry-run "$@" 2>&1; }
  fresh=$(dry); rc=$?
  [ "$rc" = 0 ] && ok "В условие: свежий --dry-run, код 0" || bad "В условие: свежий --dry-run, код $rc"
  for s in $(awk '/^шаг_0$/ {on=1} on && /^шаг_[^ ]+$/ {print}' "$t/pkg/USTANOVIT.sh"); do touch "$t/stamps/$s.done"; done
  resumed=$(dry --resume); rc=$?
  [ "$rc" = 0 ] && ok "В условие: --resume со штампами, код 0" || bad "В условие: --resume, код $rc"
  for mode in fresh resumed; do
    out=${!mode}
    grep -qE -- "install (-D )?-o root -g root -m 0755 '[^']*/scripts/read-root-logs\.py' '?$DOOR_PATH'?\$" <<<"$out" \
      && ok "В1 ($mode): root-копия двери ставится root:root 0755" || bad "В1 ($mode): root-копии двери $DOOR_PATH нет"
    rules=$(awk -v d="$DOOR_PATH" 'index($0, "записать файл /etc/sudoers.d/")>0 {on=1; buf=""; next}
      on && !/^    \| / {if (buf ~ d) printf "%s", buf; on=0} on {sub(/^    \| /, ""); buf = buf $0 "\n"}' <<<"$out")
    grep -qx "Defaults!$DOOR_PATH env_reset" <<<"$rules" && ok "В2 ($mode): Defaults!дверь env_reset" || bad "В2 ($mode): нет Defaults!$DOOR_PATH env_reset"
    grep -qE "^[a-z_][a-z0-9_-]* ALL=\(root\) NOPASSWD: $DOOR_PATH( \*)?\$" <<<"$rules" \
      && ok "В2 ($mode): правило — только дверь" || bad "В2 ($mode): правила на дверь нет или оно шире: $(grep -F "$DOOR_PATH" <<<"$rules")"
    printf '%s' "$rules" > "$t/sudoers-$mode"
    if command -v visudo >/dev/null; then
      visudo -cf "$t/sudoers-$mode" >/dev/null 2>&1 && [ -s "$t/sudoers-$mode" ] \
        && ok "В3 ($mode): файл правила проходит visudo -cf" || bad "В3 ($mode): visudo -cf отказал: $(visudo -cf "$t/sudoers-$mode" 2>&1 | head -2)"
    else echo "SKIP В3: visudo нет"; fi
    grep -qE 'usermod [^|]*-aG[^|]*\badm\b' <<<"$out" && bad "В4 ($mode): агенту даётся группа adm" || ok "В4 ($mode): группы adm агенту нет"
  done
fi

[ "$fail" = 0 ] && echo "ВСЁ ЗЕЛЁНОЕ" || echo "ЕСТЬ КРАСНЫЕ"
exit "$fail"
