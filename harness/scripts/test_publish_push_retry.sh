#!/usr/bin/env bash
# Проба: отправка ветки публикации переживает сетевой обрыв и не повторяет отказ по существу.
#
# Откуда взята. Ход поезда 22.12 06:2x прошёл все замки (ворота 45/45, 6г, сборка v0.23.8),
# а на push github оборвал ssh: «Connection to github.com closed by remote host. fatal: the
# remote end hung up upon initial contact» → «ОТКАЗ: push в master не прошёл». Через минуту
# ssh работал; 45 минут хода сгорели из-за одного обрыва.
#
# Контракт (push_retry <каталог> <доводы git push>):
#   * сетевой отказ (hung up, closed by remote host, timeout…) — повтор, всего 3 попытки,
#     паузы 20 и 60 с; каждая попытка — строка «push: попытка N — код K»;
#   * отказ по существу (rejected, non-fast-forward) — сразу наружу, без повтора и паузы;
#   * опубликовать_сборку отправляет ветку только через push_retry.
#
# Функции publish.sh берутся РАЗБОРОМ исходника, не копируются; пустое извлечение — провал.
# Двор свой: подставной git первым в PATH отвечает по сценарию, sleep подменён записью паузы.
# Дверь мутаций: PUBLISH_SH — путь publish.sh (мутировать КОПИЮ).
set -uo pipefail
export LC_ALL=C.UTF-8
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SRC="${PUBLISH_SH:-$HERE/publish.sh}"
# shellcheck disable=SC1091
source "$HERE/lib/selftest_cases.sh"
# Функции двери лежат частями в lib/publish_*.sh: текст берётся вместе с ними (копия дерева — со своими).
# shellcheck disable=SC1091
source "$HERE/lib/test_helpers.sh"
T=$(mktemp -d -t proba-publish-push-retry-XXXXXX)
trap 'rm -rf "$T"' EXIT

shell_library <(demon_text "$SRC") > "$T/lib.sh"
for f in push_retry опубликовать_сборку say; do
    grep -q "^$f() *{" "$T/lib.sh" || { echo "FAIL: функция $f не найдена в $SRC"; exit 1; }
done
# shellcheck disable=SC1091
source "$T/lib.sh"

# Подставной git: N-й вызов отвечает N-й строкой сценария «код|вывод».
mkdir -p "$T/bin"
cat > "$T/bin/git" <<'SH'
#!/bin/sh
n=$(( $(cat "$STAND/count" 2>/dev/null || echo 0) + 1 )); echo "$n" > "$STAND/count"
echo "$*" >> "$STAND/calls"
line=$(sed -n "${n}p" "$STAND/scenario")
[ -n "$line" ] || { echo "сценарий исчерпан" >&2; exit 99; }
printf '%s\n' "${line#*|}" >&2
exit "${line%%|*}"
SH
chmod +x "$T/bin/git"
sleep() { echo "$1" >> "$STAND/sleeps"; }

run() {  # $1 = имя стенда, stdin = сценарий → OUT, RC
    STAND="$T/$1"; export STAND; mkdir -p "$STAND"; cat > "$STAND/scenario"
    OUT=$(PATH="$T/bin:$PATH" push_retry "$STAND" --quiet origin HEAD:master 2>&1); RC=$?
}
count() { cat "$STAND/count" 2>/dev/null || echo 0; }
sleeps() { cat "$STAND/sleeps" 2>/dev/null | tr '\n' ' ' | sed 's/ $//'; }
has() { grep -qF -- "$1" <<< "$OUT" && echo да || echo нет; }

echo "── 1. обрыв, затем успех: публикация идёт ──"
run обрыв <<'S'
128|Connection to github.com closed by remote host.
0|
S
case_check "код 0" "0" "$RC"
case_check "две попытки git push" "2" "$(count)"
case_check "пауза перед второй — 20 с" "20" "$(sleeps)"
case_check "строка первой попытки в журнале" "да" "$(has 'push: попытка 1 — код 128')"
case_check "строка второй попытки в журнале" "да" "$(has 'push: попытка 2 — код 0')"
case_check "вывод git виден в журнале" "да" "$(has 'closed by remote host')"
case_check "git зван с каталогом и доводами" "да" \
    "$(grep -qxF -- "-C $STAND push --quiet origin HEAD:master" "$STAND/calls" && echo да || echo нет)"

echo "── 2. hung up на первой, успех на второй ──"
run hungup <<'S'
128|fatal: the remote end hung up upon initial contact
0|
S
case_check "hung up: код 0 после повтора" "0" "$RC"
case_check "hung up: две попытки" "2" "$(count)"

echo "── 3. rejected: отказ сразу, без повтора ──"
run rejected <<'S'
1| ! [rejected]        HEAD -> master (non-fast-forward)
0|
S
case_check "rejected: код не 0" "да" "$([ "$RC" != 0 ] && echo да || echo нет)"
case_check "rejected: одна попытка" "1" "$(count)"
case_check "rejected: паузы не было" "" "$(sleeps)"

echo "── 4. сеть лежит все три попытки: отказ после 3, паузы 20 и 60 ──"
run lezhit <<'S'
128|ssh: connect to host github.com port 22: Connection timed out
128|fatal: the remote end hung up unexpectedly
128|Connection reset by peer
0|
S
case_check "лежит: код не 0" "да" "$([ "$RC" != 0 ] && echo да || echo нет)"
case_check "лежит: ровно три попытки" "3" "$(count)"
case_check "лежит: паузы 20 и 60" "20 60" "$(sleeps)"
case_check "лежит: строка третьей попытки" "да" "$(has 'push: попытка 3 — код 128')"

echo "── 5. опубликовать_сборку отправляет ветку через push_retry ──"
TELO=$(sed -n '/^опубликовать_сборку() *{/,/^}$/p' "$T/lib.sh")
case_check "отправка ветки зовёт push_retry" "1" \
    "$(grep -cE 'push_retry "\$sborka" .*"HEAD:\$PUBLIC_BRANCH"' <<< "$TELO")"
case_check "голого git push в теле нет" "0" "$(grep -cE 'git -C "\$sborka" push' <<< "$TELO")"

[ "$CASES_PATHS" -gt 0 ] || { echo "FAIL: ни одного случая"; exit 1; }
echo "SELFTEST: $([ "$CASES_FAILED" = 0 ] && echo зелёный || echo КРАСНЫЙ) ($CASES_PATHS проверок, неудач $CASES_FAILED)"
[ "$CASES_FAILED" = 0 ]
