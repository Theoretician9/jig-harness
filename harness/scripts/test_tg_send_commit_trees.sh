#!/usr/bin/env bash
# Проба: хеш, названный словом «коммит», сверяется с деревом харнеса, с
# деревом продукта (ключ PRODUCT_REPO в harness.conf) и с деревом пакета
# (konf_katalog_paketa: статус-отчёт называет коммит пакета). Хеш проходит,
# если он коммит хотя бы в одном; отказ называет все деревья; пустой ключ —
# одно дерево; пакет без .git — не дерево.
#
# Стенд свой: паспорт, harness.conf, LOG_DIR, подставной curl, три git-репозитория.
# Пакет стенда задан STARTER_DIR в harness.conf стенда, окружение его не несёт:
# иначе проба судила бы живой пакет машины.
# Боевой канал не трогается, ключ в паспорте сгенерирован здесь.
# tg_send.sh берётся из "$HERE": при подмене «из-копии» проба судит копию.
set -uo pipefail
export LC_ALL=C.UTF-8
# Чужой git не наследуется: под pre-commit GIT_DIR и GIT_INDEX_FILE указывают на
# проект — make_repo коммитил бы стенд в него, а сторож искал бы хеши не в деревьях стенда.
unset GIT_DIR GIT_INDEX_FILE GIT_WORK_TREE GIT_COMMON_DIR GIT_OBJECT_DIRECTORY \
      GIT_ALTERNATE_OBJECT_DIRECTORIES GIT_PREFIX

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
source "$HERE/lib/selftest_cases.sh"

STAND=$(mktemp -d)
trap 'rm -rf "$STAND"' EXIT

HARNESS_TREE="$STAND/harnes"
PRODUCT_TREE="$STAND/produkt"
PACKAGE_TREE="$STAND/paket"
mkdir -p "$HARNESS_TREE/scripts/lib" "$PRODUCT_TREE" "$PACKAGE_TREE" "$STAND/zhurnal" "$STAND/bin" "$STAND/sekrety"

# Без check-secret-in-logs.py дверь прячет в журнале и хеши: чужая маска стенду не предмет.
for f in tg_send.sh check-secret-in-logs.py limit_mark.py check-channel-messages.py language-level.py; do
    cp "$HERE/$f" "$HARNESS_TREE/scripts/"
done
# yaml_fast.py и neighbor.py импортирует маска. Отсутствие файла не глушится: стенд без него судит запасную маску.
cp "$HERE/lib/config.sh" "$HERE/lib/config.py" "$HERE/lib/patterns.py" "$HERE/lib/yaml_fast.py" "$HERE/lib/neighbor.py" \
   "$HARNESS_TREE/scripts/lib/" || { echo "ПРОБА КРАСНАЯ: стенд не собран"; exit 1; }

# Чужие хуки и глобальный конфиг git стенду не нужны.
stand_git() { GIT_CONFIG_GLOBAL=/dev/null GIT_CONFIG_NOSYSTEM=1 \
              git -c user.name=x -c user.email=x@x "$@"; }
make_repo() {  # $1 = каталог; печатает короткий хеш его коммита
    stand_git -C "$1" init -q
    printf '%s\n' "$1" > "$1/metka.txt"
    stand_git -C "$1" add metka.txt
    stand_git -C "$1" commit -q -m proba
    stand_git -C "$1" rev-parse --short=12 HEAD
}
HARNESS_HASH=$(make_repo "$HARNESS_TREE")
PRODUCT_HASH=$(make_repo "$PRODUCT_TREE")
PACKAGE_HASH=$(make_repo "$PACKAGE_TREE")
# Пакет-worktree: .git в нём — файл (gitfile), коммиты те же, что у пакета.
PACKAGE_WORKTREE="$STAND/paket-wt"
stand_git -C "$PACKAGE_TREE" worktree add -q --detach "$PACKAGE_WORKTREE" HEAD

is_commit_in() {  # $1 = дерево, $2 = хеш
    stand_git -C "$1" cat-file -e "${2}^{commit}" 2>/dev/null
}
# Выдуманный хеш: случайный и проверенно чужой обоим деревьям.
while :; do
    FAKE_HASH=$(python3 -c 'import secrets; print(secrets.token_hex(6))')
    is_commit_in "$HARNESS_TREE" "$FAKE_HASH" || is_commit_in "$PRODUCT_TREE" "$FAKE_HASH" \
        || is_commit_in "$PACKAGE_TREE" "$FAKE_HASH" || break
done

{
    printf 'TG_CHAT_ID="100500"\n'                       # не-секрет: выдуманный чат стенда
    printf 'TG_TOKEN_FILE="%s"\n' "$STAND/klyuch"        # не-секрет: путь, а не значение
    printf 'PROJECT_DIR="%s"\n' "$HARNESS_TREE"
    printf 'LOG_DIR="%s"\n' "$STAND/zhurnal"
    printf 'SECRETS_DIR="%s"\n' "$STAND/sekrety"
    printf 'TMUX_SESSION="proba-kommitov"\n'
    printf 'AGENT_START_CMD="true"\n'
} > "$STAND/install.conf"
python3 -c "import secrets,io,sys; io.open(sys.argv[1],'w').write('11'+secrets.token_hex(16)+'\n')" "$STAND/klyuch"
NO_PACKAGE="$STAND/net-paketa"   # каталога нет: пакет не найден — не дерево
printf 'PRODUCT_REPO="%s"\nSTARTER_DIR="%s"\n' "$PRODUCT_TREE" "$PACKAGE_TREE" > "$STAND/harness-with-product.conf"
printf 'PRODUCT_REPO=""\nSTARTER_DIR="%s"\n' "$NO_PACKAGE" > "$STAND/harness-no-product.conf"
printf 'PRODUCT_REPO="%s"\nSTARTER_DIR="%s"\n' "$PRODUCT_TREE" "$NO_PACKAGE" > "$STAND/harness-no-package.conf"
printf 'PRODUCT_REPO="%s"\nSTARTER_DIR="%s"\n' "$PRODUCT_TREE" "$PACKAGE_WORKTREE" > "$STAND/harness-package-worktree.conf"

# Stdin вычитывается, как у настоящего «curl -K -»: если заглушка выходит раньше,
# чем дверь допишет конфиг, printf получает SIGPIPE, и под pipefail
# доставка становится отказом при уже позванном транспорте.
cat > "$STAND/bin/curl" <<'CURL'
#!/usr/bin/env bash
cat > /dev/null
printf 'vyzvan\n' >> "$STAND_CURL_LOG"
for arg in "$@"; do case "$arg" in text=*) printf '%s\n' "${arg#text=}" > "$STAND_TEXT_LOG" ;; esac; done
printf '{"ok":true,"result":{"message_id":1}}'
CURL
chmod +x "$STAND/bin/curl"

CURL_LOG="$STAND/zhurnal/curl.log"
TEXT_LOG="$STAND/zhurnal/curl-text.log"
FAIL_LOG="$STAND/zhurnal/tg_failures.log"
OUT_LOG="$STAND/zhurnal/tg_out.jsonl"
OUTPUT="$STAND/vyvod.txt"

stand_env() {  # $1 = harness.conf стенда, дальше команда
    local conf="$1"; shift
    env -u CLAUDE_CODE_SESSION_ID -u HARNESS_REPORT -u HARNESS_TG_FORCE -u PRODUCT_REPO \
        -u HARNESS_STARTER -u STARTER_DIR \
        PATH="$STAND/bin:$PATH" STAND_CURL_LOG="$CURL_LOG" STAND_TEXT_LOG="$TEXT_LOG" \
        HARNESS_HOME="$STAND" LOG_DIR="$STAND/zhurnal" PROJECT_DIR="$HARNESS_TREE" \
        HARNESS_INSTALL_CONF="$STAND/install.conf" HARNESS_CONF="$conf" \
        HEARTBEAT_DIR="$STAND/zhurnal/heartbeat" CLAUDE_PROJECTS_DIR="$STAND/net" \
        "$@"
}

lines_in() { [ -f "$1" ] && wc -l < "$1" | tr -d ' ' || echo 0; }

# Отправка: печатает код возврата; вывод — в $OUTPUT, новая строка отказа — в $STAND/otkaz.txt.
send() {  # $1 = harness.conf, $2 = текст
    local rc=0 before
    : > "$CURL_LOG"; : > "$TEXT_LOG"
    lines_in "$OUT_LOG" > "$STAND/out-before"
    before=$(lines_in "$FAIL_LOG")
    stand_env "$1" bash "$HARNESS_TREE/scripts/tg_send.sh" "$2" > "$OUTPUT" 2>&1 || rc=$?
    { tail -n +"$((before + 1))" "$FAIL_LOG" 2>/dev/null; cat "$OUTPUT"; } > "$STAND/otkaz.txt"
    printf '%s\n' "$rc"
}
# Под нагрузкой маска не укладывается в свой предел, и запасная прячет хеш: в журнале он или есть,
# или скрыт, а владельцу весть уходит слово в слово.
masked_hash() { sed -E 's/коммит [^ ]+/коммит <СКРЫТО>/' <<< "$1"; }
delivered_text() {  # $1 = текст; «да», если curl позван один раз с этим текстом и в tg_out легла одна новая строка о нём
    [ "$(lines_in "$CURL_LOG")" = 1 ] && [ "$(cat "$TEXT_LOG")" = "$1" ] \
        && [ "$(lines_in "$OUT_LOG")" = "$(($(cat "$STAND/out-before") + 1))" ] \
        && tail -1 "$OUT_LOG" | jq -e --arg t "$1" --arg m "$(masked_hash "$1")" '.text == $t or .text == $m' >/dev/null 2>&1 \
        && echo да || echo "нет: curl позван $(lines_in "$CURL_LOG") раз, журнал: $(tail -1 "$OUT_LOG" 2>/dev/null || echo «файла нет»)"
}
refusal_says() {  # $@ = слова; «да», если отказ содержит каждое
    local w
    for w in "$@"; do grep -qF -- "$w" "$STAND/otkaz.txt" || { echo нет; return; }; done
    echo да
}

text_for() { printf 'Готово, коммит %s. Проба прошла, 5 случаев.' "$1"; }
# Строка статус-отчёта (scripts/status-report.py), которую сторож отвергал.
status_text_for() { printf 'Статус. харнес: коммит %s, обновлён 12.12 06:01.' "$1"; }

echo "── условие стенда: тексты проходят правила переписки, хеши настоящие ──"
for h in "$HARNESS_HASH" "$PRODUCT_HASH" "$PACKAGE_HASH" "$FAKE_HASH"; do
    rc=0
    text_for "$h" | stand_env "$STAND/harness-with-product.conf" \
        python3 "$HARNESS_TREE/scripts/check-channel-messages.py" >/dev/null 2>&1 || rc=$?
    case_check "текст с хешем $h проходит check-channel-messages" "0" "$rc"
done
rc=0
status_text_for "$PACKAGE_HASH" | stand_env "$STAND/harness-with-product.conf" \
    python3 "$HARNESS_TREE/scripts/check-channel-messages.py" >/dev/null 2>&1 || rc=$?
case_check "строка статуса с хешем пакета проходит check-channel-messages" "0" "$rc"
case_check "коммит пакета есть только в дереве пакета" "нет-нет-да" \
    "$(is_commit_in "$HARNESS_TREE" "$PACKAGE_HASH" && echo да || echo нет)-$(is_commit_in "$PRODUCT_TREE" "$PACKAGE_HASH" && echo да || echo нет)-$(is_commit_in "$PACKAGE_TREE" "$PACKAGE_HASH" && echo да || echo нет)"
case_check "коммит харнеса есть только в дереве харнеса" "да-нет" \
    "$(is_commit_in "$HARNESS_TREE" "$HARNESS_HASH" && echo да || echo нет)-$(is_commit_in "$PRODUCT_TREE" "$HARNESS_HASH" && echo да || echo нет)"
case_check "коммит продукта есть только в дереве продукта" "нет-да" \
    "$(is_commit_in "$HARNESS_TREE" "$PRODUCT_HASH" && echo да || echo нет)-$(is_commit_in "$PRODUCT_TREE" "$PRODUCT_HASH" && echo да || echo нет)"

# Упавшую маску дверь молча заменяет запасной, и та прячет хеши: причину называет этот случай.
mask_output=$(printf '{"text":"коммит %s"}\n' "$HARNESS_HASH" | stand_env "$STAND/harness-with-product.conf" \
    python3 "$HARNESS_TREE/scripts/check-secret-in-logs.py" --маска 2>"$STAND/maska.err") || mask_output=""
case_check "маска стенда отвечает (check-secret-in-logs.py --маска)" "да" \
    "$([ -n "$mask_output" ] && echo да || echo "нет: $(tail -1 "$STAND/maska.err")")"

echo "── (1) БОЛЬНОЙ СЛУЧАЙ: коммит продукта при заданном PRODUCT_REPO уходит ──"
T=$(text_for "$PRODUCT_HASH")
case_check "код 0" "0" "$(send "$STAND/harness-with-product.conf" "$T")"
case_check "сообщение доставлено (curl позван, строка в tg_out.jsonl)" "да" "$(delivered_text "$T")"
case_check "отказа «которого нет» не было" "нет" "$(refusal_says "которого нет")"

echo "── (2) коммит харнеса уходит ──"
T=$(text_for "$HARNESS_HASH")
case_check "код 0" "0" "$(send "$STAND/harness-with-product.conf" "$T")"
case_check "сообщение доставлено (curl позван, строка в tg_out.jsonl)" "да" "$(delivered_text "$T")"

echo "── (3) выдуманный хеш — отказ правила о коммите ──"
T=$(text_for "$FAKE_HASH")
case_check "код 1" "1" "$(send "$STAND/harness-with-product.conf" "$T")"
case_check "отказ говорит «которого нет» и называет хеш" "да" "$(refusal_says "которого нет" "$FAKE_HASH")"
case_check "транспорт не позван" "0" "$(lines_in "$CURL_LOG")"

echo "── (4) PRODUCT_REPO пуст — коммит продукта отказывается, как прежде ──"
T=$(text_for "$PRODUCT_HASH")
case_check "код 1" "1" "$(send "$STAND/harness-no-product.conf" "$T")"
case_check "отказ говорит «которого нет» и называет хеш" "да" "$(refusal_says "которого нет" "$PRODUCT_HASH")"
case_check "второй корень не выдуман: путь продукта в отказе не назван" "нет" "$(refusal_says "$PRODUCT_TREE")"
case_check "транспорт не позван" "0" "$(lines_in "$CURL_LOG")"

echo "── (5) отказ при заданном PRODUCT_REPO называет оба дерева ──"
T=$(text_for "$FAKE_HASH")
case_check "код 1" "1" "$(send "$STAND/harness-with-product.conf" "$T")"
case_check "это отказ правила о коммите («которого нет»)" "да" "$(refusal_says "которого нет")"
case_check "отказ называет дерево харнеса" "да" "$(refusal_says "$HARNESS_TREE")"
case_check "отказ называет дерево продукта" "да" "$(refusal_says "$PRODUCT_TREE")"

echo "── (6) БОЛЬНОЙ СЛУЧАЙ: строка статуса «харнес: коммит <хеш пакета>» уходит ──"
T=$(status_text_for "$PACKAGE_HASH")
case_check "(6) код 0" "0" "$(send "$STAND/harness-with-product.conf" "$T")"
case_check "(6) сообщение доставлено (curl позван, строка в tg_out.jsonl)" "да" "$(delivered_text "$T")"
case_check "(6) отказа «которого нет» не было" "нет" "$(refusal_says "которого нет")"

echo "── (7) пакета нет (STARTER_DIR на несуществующий каталог) — хеш пакета отказ ──"
T=$(status_text_for "$PACKAGE_HASH")
case_check "(7) код 1" "1" "$(send "$STAND/harness-no-package.conf" "$T")"
case_check "(7) отказ говорит «которого нет» и называет хеш" "да" "$(refusal_says "которого нет" "$PACKAGE_HASH")"
case_check "(7) несуществующий пакет деревом не назван" "нет" "$(refusal_says "$NO_PACKAGE")"
case_check "(7) транспорт не позван" "0" "$(lines_in "$CURL_LOG")"

echo "── (8) выдуманный хеш при заданном пакете — отказ, пакет назван ──"
T=$(status_text_for "$FAKE_HASH")
case_check "(8) код 1" "1" "$(send "$STAND/harness-with-product.conf" "$T")"
case_check "(8) отказ говорит «которого нет» и называет хеш" "да" "$(refusal_says "которого нет" "$FAKE_HASH")"
case_check "(8) отказ называет дерево пакета" "да" "$(refusal_says "$PACKAGE_TREE")"
case_check "(8) транспорт не позван" "0" "$(lines_in "$CURL_LOG")"

echo "── (9) пакет — worktree (.git — файл): строка статуса с хешем пакета уходит ──"
case_check "(9) условие: .git пакета-worktree — файл" "да" "$([ -f "$PACKAGE_WORKTREE/.git" ] && echo да || echo нет)"
T=$(status_text_for "$PACKAGE_HASH")
case_check "(9) код 0" "0" "$(send "$STAND/harness-package-worktree.conf" "$T")"
case_check "(9) сообщение доставлено" "да" "$(delivered_text "$T")"

echo "── (10) БОЛЬНОЙ СЛУЧАЙ: маска не уложилась в предел — весть ушла, хеш скрыт только в журнале ──"
sed -i 's/timeout 20 python3 -c/timeout 0.01 python3 -c/' "$HARNESS_TREE/scripts/tg_send.sh"
case_check "(10) условие: предел маски в копии двери занижен" "1" \
    "$(grep -c 'timeout 0.01 python3 -c' "$HARNESS_TREE/scripts/tg_send.sh")"
T=$(text_for "$PRODUCT_HASH")
case_check "(10) код 0" "0" "$(send "$STAND/harness-with-product.conf" "$T")"
case_check "(10) владельцу ушёл полный текст" "$T" "$(cat "$TEXT_LOG")"
case_check "(10) в журнале вместо хеша <СКРЫТО>" "$(masked_hash "$T")" "$(tail -1 "$OUT_LOG" | jq -r .text)"
case_check "(10) сообщение доставлено" "да" "$(delivered_text "$T")"

if [ "$CASES_FAILED" -eq 0 ]; then
    printf '\nПРОБА ЗЕЛЁНАЯ: случаев %d\n' "$CASES_PATHS"; exit 0
fi
printf '\nПРОБА КРАСНАЯ: неудач %d из %d\n' "$CASES_FAILED" "$CASES_PATHS"; exit 1
