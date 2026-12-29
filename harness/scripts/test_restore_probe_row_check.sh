#!/usr/bin/env bash
#
# test_restore_probe_row_check.sh — проба: restore-probe.sh судит копию по
# СТРОКАМ данных, а не по числу таблиц.
#
# Зачем. Находка копии sample-28: проба звала дамп годным, если после заливки в
# базе была хоть одна таблица. Дамп с пустыми блоками COPY (схема есть, данных
# нет) и заливка, потерявшая строки, проходили как «восстанавливается» —
# И-1 держался на числе таблиц.
#
# Судится вердикт пробы против того, что лежит в дампе: число строк каждого
# блока COPY считает сама проба разбором дампа стенда, а заглушка docker
# отвечает на запрос строк по тому, что psql ПОЛУЧИЛ на вход заливки, за
# вычетом $LOSE строк в каждой таблице (потеря при заливке).
#
# Стенд свой: корень установки (HARNESS_HOME), install.conf, harness.conf,
# каталог копий, журналы, метки, заглушка docker, заглушка двери тревоги.
# Механизм копируется в стенд рядом с lib/config.sh; дверь подмены —
# HARNESS_RESTORE_PROBE_SH (путь мутированной копии). Ни базы, ни docker машины,
# ни живых копий проба не касается.
#
#   bash scripts/test_restore_probe_row_check.sh
# Код возврата: 0 — зелёная, 1 — красная.
set -uo pipefail
export LC_ALL=C.UTF-8

KOREN="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/.." && pwd)"
MECHANISM="${HARNESS_RESTORE_PROBE_SH:-$KOREN/scripts/restore-probe.sh}"
[ -r "$MECHANISM" ] || { echo "ПРОБА: нет механизма $MECHANISM"; echo "ПРОБА: КРАСНАЯ"; exit 1; }

# shellcheck disable=SC1091
source "$KOREN/scripts/lib/selftest_cases.sh"

T=$(mktemp -d -t proba-restore-row-check-XXXXXX)
trap 'rm -rf "$T"' EXIT

mkdir -p "$T/h/scripts/lib" "$T/bin" "$T/proekt"
cp "$MECHANISM" "$T/h/scripts/restore-probe.sh"
cp "$KOREN/scripts/lib/config.sh" "$KOREN/scripts/lib/db_dumps.sh" "$KOREN/scripts/lib/docker_road.sh" "$T/h/scripts/lib/"
RP="$T/h/scripts/restore-probe.sh"

# Строки блоков COPY дампа: «таблица<TAB>строк». Тем же разбором заглушка
# отвечает на запрос строк, а проба считает ожидание — список не вписан руками.
cat > "$T/bin/copy-rows" <<'AWK'
#!/usr/bin/env bash
awk '!inb && /^COPY ("([^"]|"")+"|[a-z0-9_.])+ +(\(.*\) )?FROM stdin;$/ {
         t = substr($0, 6); match(t, /^("([^"]|"")+"|[a-z0-9_.])+/); t = substr(t, 1, RLENGTH); n = 0; inb = 1; next }
     inb && $0 == "\\." { print t "\t" n; inb = 0; next }
     inb { n++ }' "$1"
AWK
# Заглушка docker: свой контейнер «поднимает» сразу, заливку пишет в $FED;
# на запрос строк «select '<имя>' || '|' || count(*) from <имя> …» отвечает
# строками $FED за вычетом $LOSE; на запрос таблиц — числом блоков COPY.
cat > "$T/bin/docker" <<'STUB'
#!/usr/bin/env bash
case "$1" in
    inspect) exit 1 ;;
    logs) echo "PostgreSQL init process complete; ready for start up." ;;
    run) echo stubid ;;
    exec)
        case "$*" in
            *ON_ERROR_STOP*) cat > "$FED" ;;
            *information_schema*) copy-rows "$FED" | wc -l ;;
            *"count(*) from"*)
                sql="${*: -1}"; printf '%s\n' "$sql" > "$FED.sql"
                while IFS=$'\t' read -r t n; do
                    case "$sql" in *"from $t "*|*"from $t") ;; *) continue ;; esac
                    n=$((n - ${LOSE:-0})); [ "$n" -lt 0 ] && n=0
                    printf '%s|%s\n' "$t" "$n"
                done < <(copy-rows "$FED") ;;
        esac ;;
esac
exit 0
STUB
printf '#!/usr/bin/env bash\nexit 0\n' > "$T/bin/sender.sh"
chmod +x "$T/bin/docker" "$T/bin/sender.sh" "$T/bin/copy-rows"

# Дамп PostgreSQL: $1 = путь, дальше пары «таблица строк».
pg_dump_file() {
    local f="$1" t n i; shift
    mkdir -p "$(dirname "$f")"
    printf -- '--\n-- PostgreSQL database dump\n--\n\n-- Dumped by pg_dump version 16.4\n\n' > "$f"
    while [ $# -ge 2 ]; do
        t=$1; n=$2; shift 2
        printf 'CREATE TABLE %s (a int);\nCOPY %s (a) FROM stdin;\n' "$t" "$t" >> "$f"
        for ((i = 1; i <= n; i++)); do printf '%s\n' "$i" >> "$f"; done
        printf '\\.\n\n' >> "$f"
    done
    printf -- '--\n-- PostgreSQL database dump complete\n--\n' >> "$f"
}

stand() { # $1 = имя → путь стенда; копии — <стенд>/kopii
    local s="$T/$1"
    mkdir -p "$s/home" "$s/log" "$s/hb" "$s/kopii"
    cat > "$s/home/install.conf" <<CONF
PROJECT_DIR="$T/proekt"
LOG_DIR="$s/log"
HEARTBEAT_DIR="$s/hb"
CONF
    cat > "$s/home/harness.conf" <<CONF
BACKUP_DIR="$s/kopii"
BACKUP_DBS=""
DROPPABLE_DB_PREFIX="proba_"
PROBE_DB_CONTAINER=""
PROBE_DB_USER=""
PROBE_DB_IMAGE="harness-restore-selftest.invalid/pg:0"
PROBE_DB_IMAGE_TEMPLATE=""
CONF
    printf '%s' "$s"
}

run_rp() { # $1 = стенд, $2 = потеря строк на таблицу → OUT, RC
    local s="$1"
    OUT=$(env -i PATH="$T/bin:$PATH" HOME="$s/home" LC_ALL=C.UTF-8 HARNESS_HOME="$s/home" \
          FED="$s/fed" LOSE="$2" RESTORE_PROBE_SENDER="$T/bin/sender.sh" \
          timeout 120 bash "$RP" --без-отправки 2>&1 </dev/null)
    RC=$?
}
verdict() { # годна | НЕ годна | нет вердикта
    if printf '%s' "$OUT" | grep -q 'ПРОБА ЗАВЕРШЕНА: дамп восстанавливается'; then echo годна
    elif printf '%s' "$OUT" | grep -q 'ПРОБА ЗАВЕРШЕНА: дамп НЕ восстановился'; then echo "НЕ годна"
    else echo "нет вердикта"; fi
}
kod() { [ "$RC" != 0 ] && echo "≠0" || echo 0; }
rows_total() { "$T/bin/copy-rows" "$1" | awk -F'\t' '{s += $2} END {print s + 0}'; }
show_out() { printf '%s\n' "$OUT" | tail -6 | sed 's/^/        | /'; }

echo "--- проба восстановления судит строки ($MECHANISM)"

# 1. БОЛЬНОЙ (sample-28): схема есть, блок COPY пуст — таблица «поднялась»,
# данных нет. Такой дамп не годен.
S=$(stand s1)
D="$S/kopii/2026-12-20_0300/db-app.dump"
pg_dump_file "$D" public.t 0
case_check "разбор дампа стенда: блоков COPY 1, строк 0 (пустой список был бы провалом пробы)" \
    "1 0" "$("$T/bin/copy-rows" "$D" | wc -l) $(rows_total "$D")"
run_rp "$S" 0
case_check "БОЛЬНОЙ: пустой блок COPY — вердикт «НЕ годна», код ≠ 0" \
    "НЕ годна; код ≠0" "$(verdict); код $(kod)"

# 2. БОЛЬНОЙ: в дампе строки есть, заливка потеряла по одной в каждой таблице —
# таблицы на месте, строк меньше. Не годна.
S=$(stand s2)
D="$S/kopii/2026-12-20_0300/db-app.dump"
pg_dump_file "$D" public.t 3 public.u 2
run_rp "$S" 1
case_check "БОЛЬНОЙ: заливка потеряла строки (5 в дампе, 3 в базе) — «НЕ годна», код ≠ 0" \
    "НЕ годна; код ≠0" "$(verdict); код $(kod)"
case_check "БОЛЬНОЙ: журнал называет таблицу с недостачей и числа" \
    "да" "$(printf '%s' "$OUT" | grep -q 'public.t.*2.*3' && echo да || echo нет)"

# 3. Контроль: строк в базе столько же, сколько в дампе, — годна, код 0, и
# журнал называет строки из дампа.
S=$(stand s3)
D="$S/kopii/2026-12-20_0300/db-app.dump"
pg_dump_file "$D" public.t 3 public.u 2
WANT=$(rows_total "$D")
run_rp "$S" 0
case_check "контроль: все строки дампа на месте — «годна», код 0, строк $WANT названо" \
    "годна; код 0; строк $WANT: да" \
    "$(verdict); код $(kod); строк $WANT: $(printf '%s' "$OUT" | grep -q "строк $WANT из $WANT" && echo да || echo нет)"
[ "$RC" = 0 ] || show_out

# 4. Контроль: пустая таблица рядом с полной — законна (справочник ещё пуст);
# не годен лишь дамп, где строк нет ВОВСЕ.
S=$(stand s4)
D="$S/kopii/2026-12-20_0300/db-app.dump"
pg_dump_file "$D" public.t 4 public.empty 0
run_rp "$S" 0
case_check "контроль: одна таблица пуста, в другой 4 строки — «годна», код 0" \
    "годна; код 0" "$(verdict); код $(kod)"

# 5, 6. БОЛЬНОЙ (SEC-1): текст пользователя продукта, похожий на начало блока
# COPY, — данные, а не таблица: в запрос к базе он не попадает и счёт не ломает.
# 5 — строка внутри блока; 6 — строка многострочного INSERT (pg_dump --inserts).
HOSTILE='COPY (values(1)) t; select 1 as pwned; select 2 from pg_class FROM stdin;'
sql_verdict() { # $1 = стенд → что ушло в базу запросом строк
    [ -s "$1/fed.sql" ] || { echo "запроса не было"; return; }
    grep -q pwned "$1/fed.sql" && echo "чужой SQL" || echo чисто
}
S=$(stand s5)
D="$S/kopii/2026-12-20_0300/db-app.dump"
pg_dump_file "$D" public.t 3 'public."Мои ""b"""' 2
# Вторая строка — с годным именем таблицы: её от начала блока отличает только место.
sed -i "0,/^1\$/s//1\n$HOSTILE\nCOPY public.x (a) FROM stdin;/" "$D"
case_check "стенд: строка данных стоит внутри блока COPY" 1 "$(grep -cF "$HOSTILE" "$D")"
run_rp "$S" 0
case_check "БОЛЬНОЙ: строка данных «COPY … FROM stdin;» в блоке — запрос чист, «годна», строк 7 из 7" \
    "чисто; годна; да" \
    "$(sql_verdict "$S"); $(verdict); $(grep -q 'строк 7 из 7' <<< "$OUT" && echo да || echo нет)"

S=$(stand s6)
D="$S/kopii/2026-12-20_0300/db-app.dump"
pg_dump_file "$D" public.t 3
printf "INSERT INTO public.n VALUES ('письмо\n%s\nконец');\n" "$HOSTILE" >> "$D"
printf '\\.\n' >> "$D"
run_rp "$S" 0
case_check "БОЛЬНОЙ: та же строка в многострочном INSERT — запрос чист, «годна»" \
    "чисто; годна" "$(sql_verdict "$S"); $(verdict)"

if [ "$CASES_FAILED" = 0 ]; then
    echo "ПРОБА: ЗЕЛЁНАЯ ($CASES_PATHS путей)"; exit 0
fi
echo "ПРОБА: КРАСНАЯ ($CASES_FAILED из $CASES_PATHS)"; exit 1
