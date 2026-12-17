#!/usr/bin/env bash
# Проба П2: паспорт установки пишет TG_OWNER_ID — from.id владельца.
#
# Откуда взята. Шаг 0 писал install.conf heredoc'ом без TG_OWNER_ID: бот в группе
# не знал, кто владелец, и диспетчер отвечал группе «Не знаю твой id»
# (спека «Установка одной ссылкой без рук», срез С1).
#
# Контракт, который судится:
#   • паспорт строит функция `паспорт_установки`, шаг 0 зовёт её;
#   • её текст проходит `bash -n` и `source`; TG_OWNER_ID = from.id,
#     TG_CHAT_ID = chat.id (личка: оба равны; группа: chat.id отрицательный,
#     владелец — from.id); все ключи эталона на месте;
#   • во ВСЁМ файле копии нет записи в $CONF (heredoc, `>`/`>>`, tee,
#     записать_файл) вне `паспорт_установки` — паспорт не пишется мимо функции.
# Функция пишет в $CONF (через записать_файл, его проба подменяет записью в файл
# стенда) или печатает текст в stdout — судится то, что непусто, файл первым.
#
# Эталон ключей — разбор heredoc шага 0 пакета be8b917b (05.12.2026), сохранён
# здесь: новый ключ паспорта добавляется в эталон вместе с правкой установщика.
#
# Двери. USTANOVIT_UNDER_TEST — установщик, который судит проба (умолчание —
# пакетный). ONELINK_PATCH_DIR — каталог патчей среза (умолчание — каталог задачи);
# к копии прикладывается патч 01, если признака «уже в пакете» (`паспорт_установки()`)
# в копии нет. Пустое значение — судить копию без патча (до кода проба красная).
set -u
export LC_ALL=C.UTF-8
root=$(cd "$(dirname "$0")/.." && pwd)
here=$root
# Проба лежит и в пакете (harness/scripts), и в проекте (scripts/): в проекте рядом
# установщика нет, путь к пакету берётся у конфига.
[ -f "$here/../USTANOVIT.sh" ] || here="$(python3 -c "import sys; sys.path.insert(0, '$root/scripts/lib'); import config; print(config.katalog_paketa() / 'harness')" 2>/dev/null || true)"
src=${USTANOVIT_UNDER_TEST:-$here/../USTANOVIT.sh}
[ -f "$src" ] || { echo "SKIP: установщик $src не найден"; exit 77; }
# Умолчание — каталог задачи, где лежит патч 01: имя карточки в коде не держится,
# патч ищется по имени файла.
if [ "${ONELINK_PATCH_DIR+set}" = set ]; then patch_dir=$ONELINK_PATCH_DIR
else patch_dir=$(dirname "$(ls "$root"/.tasks/*/USTANOVIT-onelink-01-*.patch 2>/dev/null | head -1)" 2>/dev/null)
     [ "$patch_dir" = . ] && patch_dir="$root/.tasks"; fi

# Ключи heredoc шага 0 пакета be8b917b.
KEYS_BE8B917B="PROJECT_NAME PROJECT_DIR PRODUCT_PATH AGENT_USER CC_VERSION SECRETS_DIR
TG_TOKEN_FILE TG_CHAT_ID TG_GROUP_SPEAKERS AUTONOMY OWNER_TZ STATE_DIR HEARTBEAT_DIR
LOG_DIR TG_CHANNEL_VARIANT"
# Ключи, значение которых паспорт берёт из переменной установщика (TG_GROUP_SPEAKERS
# пишется пустым литералом).
FROM_VARS="PROJECT_NAME PROJECT_DIR PRODUCT_PATH AGENT_USER CC_VERSION SECRETS_DIR
TG_TOKEN_FILE AUTONOMY OWNER_TZ STATE_DIR HEARTBEAT_DIR LOG_DIR TG_CHANNEL_VARIANT"

fail=0
ok() { echo "ok:   $1"; }
bad() { echo "FAIL: $1"; fail=1; }

tmp=$(mktemp -d "${TMPDIR:-/tmp}/harness-run-XXXXXX"); trap 'rm -rf "$tmp"' EXIT
inst=$tmp/USTANOVIT.sh
cp "$src" "$inst"

# Патч 01 среза С1: признак «уже в пакете» — функция паспорт_установки.
if grep -q '^паспорт_установки() {' "$inst"; then
  ok "патч 01 уже в установщике — не прикладывается"
elif [ -z "$patch_dir" ]; then
  echo "info: патчи не прикладываются (ONELINK_PATCH_DIR пуст)"
else
  p01=$(ls "$patch_dir"/USTANOVIT-onelink-01-*.patch 2>/dev/null | head -1)
  if [ -z "$p01" ]; then
    echo "info: патча 01 в $patch_dir нет — судится копия без патча"
  elif patch -s -p1 -d "$tmp" -i "$p01" >"$tmp/patch.out" 2>&1; then
    ok "патч $(basename "$p01") приложен к копии"
  else
    bad "патч $p01 не лёг на копию: $(head -c 300 "$tmp/patch.out")"
  fi
fi

extract() { awk -v f="$1" 'index($0, f "() {")==1 {on=1} on {print} on && /^}$/ {exit}' "$inst"; }

# Запись в $CONF вне паспорт_установки — по всему файлу копии.
conf_write_re='(>>?|tee( -a)?)[[:space:]]*"?\$\{?CONF\b|[з]аписать_файл[[:space:]]+"?\$\{?CONF\b|\$\{?CONF\}?"?[[:space:]]*<<'
stray=$(awk 'index($0, "паспорт_установки() {")==1 {on=1} !on {print NR": "$0} on && /^}$/ {on=0}' "$inst" \
        | grep -E "^[0-9]+: .*($conf_write_re)" || true)
if [ -z "$stray" ]; then ok "записи в \$CONF вне паспорт_установки нет"
else bad "запись в \$CONF мимо паспорт_установки: $(printf '%s' "$stray" | head -3 | tr '\n' '|')"; fi

step0=$(extract шаг_0)
if [ -z "$step0" ]; then bad "шаг_0 в копии не найден"
elif grep -qE '(^|[[:space:];|&(])паспорт_установки([[:space:];|&)]|$)' <<<"$step0"; then ok "шаг_0 зовёт паспорт_установки"
else bad "шаг_0 не зовёт паспорт_установки"; fi

body=$(extract паспорт_установки)
[ -n "$body" ] || { echo "FAIL: функция паспорт_установки в копии не найдена"; echo "ЕСТЬ КРАСНЫЕ"; exit 1; }
printf '%s\n' "$body" > "$tmp/fn.sh"

# Один паспорт: $1 имя случая, $2 chat.id, $3 from.id.
passport() {
  local name=$1 chat=$2 owner=$3 d=$tmp/$1 text k v
  mkdir -p "$d"
  env -i PATH="$PATH" LC_ALL=C.UTF-8 FROM_VARS="$FROM_VARS" CONF="$d/install.conf" \
      TG_CHAT_ID="$chat" TG_OWNER_ID="$owner" bash -c '
    скажи() { printf "%s\n" "$*" >&2; }
    записать_файл() { cat > "$1"; }
    for k in $FROM_VARS; do printf -v "$k" "/стенд/%s" "$k"; done
    source "$1"
    паспорт_установки' _ "$tmp/fn.sh" > "$d/stdout" 2>"$d/err" < /dev/null
  echo $? > "$d/rc"
  if [ -s "$d/install.conf" ]; then text=$d/install.conf
  elif [ -s "$d/stdout" ]; then text=$d/stdout
  else bad "$name: паспорт пуст (rc $(cat "$d/rc"), stderr «$(head -c 200 "$d/err")»)"; return; fi
  if bash -n "$text" 2>"$d/syntax"; then ok "$name: текст паспорта проходит bash -n"
  else bad "$name: bash -n: $(head -c 200 "$d/syntax")"; return; fi
  env -i PATH="$PATH" bash -c 'source "$1" >/dev/null 2>&1 || exit 1
    shift; for k; do if [[ -v $k ]]; then printf "%s=%s\n" "$k" "${!k}"; else printf "%s НЕТ\n" "$k"; fi; done' \
    _ "$text" $KEYS_BE8B917B TG_OWNER_ID > "$d/vals" \
    || { bad "$name: source паспорта упал"; return; }
  ok "$name: паспорт читается source"
  get() { sed -n "s/^$1=//p" "$d/vals"; }
  [ "$(get TG_OWNER_ID)" = "$owner" ] && ok "$name: TG_OWNER_ID=$owner (from.id)" \
    || bad "$name: TG_OWNER_ID ждали $owner, в паспорте «$(grep '^TG_OWNER_ID' "$d/vals")»"
  [ "$(get TG_CHAT_ID)" = "$chat" ] && ok "$name: TG_CHAT_ID=$chat (chat.id)" \
    || bad "$name: TG_CHAT_ID ждали $chat, в паспорте «$(grep '^TG_CHAT_ID' "$d/vals")»"
  local missing="" wrong=""
  for k in $KEYS_BE8B917B; do grep -q "^$k НЕТ$" "$d/vals" && missing="$missing $k"; done
  for k in $FROM_VARS; do [ "$(get "$k")" = "/стенд/$k" ] || wrong="$wrong $k"; done
  [ -z "$missing" ] && ok "$name: все 15 ключей эталона be8b917b на месте" || bad "$name: нет ключей:$missing"
  [ -z "$wrong" ] && ok "$name: значения ключей — из переменных установщика" || bad "$name: значения не из переменных:$wrong"
}

passport личка 111 111
passport группа -100222 333

[ "$fail" = 0 ] && echo "ВСЁ ЗЕЛЁНОЕ" || echo "ЕСТЬ КРАСНЫЕ"
exit "$fail"
