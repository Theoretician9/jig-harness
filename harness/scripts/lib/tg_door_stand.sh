# shellcheck shell=bash
# Общий стенд проб двери канала (подключается через source): паспорт, ключ, копия двери, подставной curl.
# Копии этих кусков расходились от пробы к пробе. Своё у пробы — harness.conf, судья лимита, сборщик статуса.
# Подключают: test_tg_send_commit_trees.sh, test_tg_send_door_codes.sh, test_tg_send_route.sh,
# test_tg_send_status_text.sh. Сюда ходят только пробы: боевой канал стенд не трогает.

lines_in() { [ -f "$1" ] && wc -l < "$1" | tr -d ' ' || echo 0; }

# Ключ бота стенда генерируется: записанный в пробу рано или поздно оказался бы настоящим.
tg_door_stand_key() {  # $1 = файл ключа
    python3 -c "import secrets,io,sys; io.open(sys.argv[1],'w').write('11'+secrets.token_hex(16)+'\n')" "$1"
}

tg_door_stand_passport() {  # $1 = файл, $2 = чат, $3 = проект, $4 = ключ, $5 = LOG_DIR, $6 = tmux, дальше свои строки
    printf '%s\n' "TG_CHAT_ID=\"$2\"" "TG_TOKEN_FILE=\"$4\"" "PROJECT_DIR=\"$3\"" "LOG_DIR=\"$5\"" \
        "TMUX_SESSION=\"$6\"" 'AGENT_START_CMD="true"' "${@:7}" > "$1"
}

# Отсутствие файла не глушится: стенд без соседа двери судил бы её запасной путь.
tg_door_stand_copy() {  # $1 = каталог scripts проекта стенда, дальше файлы от scripts/ сверх самой двери
    local target="$1" from file
    shift
    from="$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/.."
    mkdir -p "$target/lib"
    for file in tg_send.sh check-channel-messages.py language-level.py lib/config.sh lib/config.py lib/patterns.py "$@"; do
        cp "$from/$file" "$target/$file" || { echo "ПРОБА КРАСНАЯ: стенд не собран, нет $file"; exit 1; }
    done
}

# Строка журнала STAND_CURL_LOG на вызов — reply_markup или «-»; тексты — в STAND_TEXT_LOG, если задан.
# STAND_CURL_MODE=down — связи нет (код 7, как у curl). Stdin читается до конца, как у `curl -K -`: дверь
# пишет в него адрес под pipefail, и заглушка, вышедшая раньше, роняла бы её printf в EPIPE.
tg_door_stand_curl() {  # $1 = каталог, который проба ставит первым в PATH
    mkdir -p "$1"
    cat > "$1/curl" <<'CURL'
#!/usr/bin/env bash
cat > /dev/null
markup="-"
for arg in "$@"; do
    case "$arg" in
        reply_markup=*) markup="${arg#reply_markup=}" ;;
        text=*) [ -z "${STAND_TEXT_LOG:-}" ] || printf '%s\n' "${arg#text=}" >> "$STAND_TEXT_LOG" ;;
    esac
done
printf '%s\n' "$markup" >> "$STAND_CURL_LOG"
if [ "${STAND_CURL_MODE:-ok}" = down ]; then
    echo "curl: (7) Failed to connect to api.telegram.org port 443" >&2; exit 7
fi
printf '{"ok":true,"result":{"message_id":1}}'
CURL
    chmod +x "$1/curl"
}
