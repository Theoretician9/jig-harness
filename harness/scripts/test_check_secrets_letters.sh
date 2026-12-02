#!/usr/bin/env bash
#
# test_check_secrets_letters.sh — проба: check-secrets.sh судит ЗНАЧЕНИЕ, а не
# имя, и не слепнет на каталоге ключей. Три находки копии sample-34 (21–22.11.2026):
#
#   А. присвоение: разметка «**sha**» после имени «…-secrets:» и выражение
#      справа («token = r[...][...]») — не литерал, не секрет (Х-2, Х-3);
#   Б. двоичный файл в каталоге ключей (связка GnuPG) ронял git grep строкой
#      с NUL, и гейт называл сбой «похоже на секрет в git»;
#   В. слово из строки-пояснения «# …» файла каталога ключей бралось «живым
#      ключом», а отказ не называл, из какого файла каталога пришло значение.
#
# Зелёные половины тех же случаев — чувствительность цела: пароль без кавычек
# через «=» и «:» красный; живой ключ рядом с двоичным файлом красный; значение
# после пояснений красное, отказ называет «файл:строка» источника без значения.
#
# Значения порождаются прогоном и в вывод пробы не печатаются (И-3).
# Дверь для мутаций: CHECK_SECRETS_SRC — путь судимого скрипта.
#   bash scripts/test_check_secrets_letters.sh
# Код возврата: 0 — зелёная, 1 — красная.
set -uo pipefail
export LC_ALL=C.UTF-8

ROOT="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/.." && pwd)"
SRC="${CHECK_SECRETS_SRC:-$ROOT/scripts/check-secrets.sh}"

T=$(mktemp -d /tmp/proba-sekrety-pisma-XXXXXX)
trap 'rm -rf "$T"' EXIT
# Раскладка пакета: скрипт в scripts/, конфиг источников — в config/ рядом.
# Каталог ключей назван в конфиге абсолютным путём: паспорт установки не нужен.
mkdir -p "$T/x/scripts" "$T/x/config" "$T/keys"
cp "$SRC" "$T/x/scripts/check-secrets.sh"
GATE="$T/x/scripts/check-secrets.sh"
printf -- '- вид: каталог\n  путь: %s\n' "$T/keys" > "$T/x/config/secret-sources.yaml"

znachenie() { printf 'v%s' "$(od -An -N10 -tx1 /dev/urandom | tr -d ' \n')"; }
novyj_repo() { rm -rf "$T/repo" "$T/keys"; mkdir "$T/repo" "$T/keys"; git -C "$T/repo" init -q; }
progon() { kod=0; vyvod=$(bash "$GATE" "$T/repo" 2>&1) || kod=$?; }

upalo=0; putej=0
proba() {  # $1 имя, $2 условие-истина (0/1)
    putej=$((putej + 1))
    if [ "$2" = 0 ]; then echo "  ок    $1"; else echo "  ПЛОХО $1"; upalo=$((upalo + 1)); fi
}
est() { printf %s "$vyvod" | grep -qF -- "$1"; }

# ── А. присвоение судит значение ────────────────────────────────────────────
novyj_repo
{
    # Маркер ниже — только для гейта по ЭТОМУ файлу: строки-стенды и есть
    # больные случаи; в стенд они пишутся без маркера.
    printf 'ПРИНЯТО — fsl-p7-secrets: **6eac1708**\n'  # не-секрет: стенд пробы
    printf 'secret, token = r["result"][KEYS[0]], r["result"][KEYS[1]]\n'  # не-секрет: стенд пробы
    printf 'password = supersecret123\n'  # не-секрет: стенд пробы
    printf 'api_key: abc123secretvalue\n'  # не-секрет: стенд пробы
} > "$T/repo/notes.md"
git -C "$T/repo" add notes.md
: > "$T/keys/pusto"
progon
est 'notes.md:1:'; proba "А БОЛЬНОЙ: «…-secrets: **sha**» — не секрет" "$((1 - $?))"
est 'notes.md:2:'; proba "А БОЛЬНОЙ: выражение r[...][...] справа — не секрет" "$((1 - $?))"
est 'notes.md:3:'; proba "А пароль без кавычек через = — красный" "$?"
est 'notes.md:4:'; proba "А ключ без кавычек через : — красный" "$?"

# ── Б. двоичный файл в каталоге ключей ──────────────────────────────────────
novyj_repo; v=$(znachenie)
printf '%s\n' "$v" > "$T/keys/k"
{ printf 'abcdefghijklmnopqrstuv\000wxyz0123456789abcdef\n'; head -c 300 /dev/urandom; } > "$T/keys/pubring.kbx"
echo 'ничего' > "$T/repo/notes.txt"; git -C "$T/repo" add notes.txt
progon
proba "Б БОЛЬНОЙ: двоичный файл не роняет чистый репозиторий (код $kod)" "$([ "$kod" = 0 ]; echo $?)"
est 'двоичный, не судится'; proba "Б пропуск назван строкой «двоичный, не судится»" "$?"
est 'ПОХОЖЕ НА СЕКРЕТ'; proba "Б сбой не назван «похоже на секрет»" "$((1 - $?))"
printf 'пометка: %s\n' "$v" > "$T/repo/notes.txt"; git -C "$T/repo" add notes.txt
progon
{ [ "$kod" = 1 ] && est 'ЖИВОЙ КЛЮЧ В ФАЙЛЕ'; }; proba "Б живой ключ рядом с двоичным — красный (код $kod)" "$?"

# ── В. строка-пояснение в файле ключей ──────────────────────────────────────
novyj_repo; v=$(znachenie)
printf '# путь /opt/kakoj-nibud/katalog-sekretov\n  # ещё пояснение-длиннее-шестнадцати\nAPP_KEY=%s\n' "$v" > "$T/keys/app.env"
printf 'ключи лежат в /opt/kakoj-nibud/katalog-sekretov, см. пояснение-длиннее-шестнадцати\n' > "$T/repo/doc.md"
git -C "$T/repo" add doc.md
progon
proba "В БОЛЬНОЙ: слово из пояснения «#» — не живой ключ (код $kod)" "$([ "$kod" = 0 ]; echo $?)"
printf 'утекло: %s\n' "$v" >> "$T/repo/doc.md"; git -C "$T/repo" add doc.md
progon
proba "В значение после пояснений — красный (код $kod)" "$([ "$kod" = 1 ]; echo $?)"
est 'app.env:3'; proba "В отказ называет источник app.env:3" "$?"
est 'doc.md:2'; proba "В отказ называет место в репозитории doc.md:2" "$?"
est "$v"; proba "В значения в выводе нет" "$((1 - $?))"

# ── Ревью П7: «# KEY=значение» судится, имя файла-ключа не печатается ──
# Закомментированное присвоение несёт прежний ключ — он бывает ещё жив.
novyj_repo; v=$(znachenie)
printf '# OLD_TOKEN=%s\nX=1\n' "$v" > "$T/keys/app.env"  # не-секрет: стенд пробы
printf 'утекло: %s\n' "$v" > "$T/repo/doc.md"; git -C "$T/repo" add doc.md
progon
proba "Г «# KEY=значение» — красный (код $kod)" "$([ "$kod" = 1 ]; echo $?)"
# Имя файла-пропуска с расширением — тоже ключ (И-3).
novyj_repo; v=$(znachenie); imya="Ab$(znachenie)Q.json"
printf '{"k": "%s"}\n' "$v" > "$T/keys/$imya"
printf 'утекло: %s\n' "$v" > "$T/repo/doc.md"; git -C "$T/repo" add doc.md
progon
{ [ "$kod" = 1 ] && ! est "${imya%.json}"; }; proba "Г имя-ключ «….json» в отказе скрыто (код $kod)" "$?"

echo "$([ "$upalo" = 0 ] && echo ЗЕЛЁНАЯ || echo КРАСНАЯ): путей $putej, упало $upalo"
[ "$upalo" = 0 ]
