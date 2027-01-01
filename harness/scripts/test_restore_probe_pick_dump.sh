#!/usr/bin/env bash
#
# test_restore_probe_pick_dump.sh — проба: restore-probe.sh без довода
# заливает в psql самый свежий дамп PostgreSQL, а не самый свежий db-*.dump
# любого движка (триаж-46, №9, остаток); при ключе RESTORE_PROBE_CMD копию
# берёт и судит команда продукта, и её отказ не даёт зелёного.
#
# Зачем. BACKUP_DBS снимает рядом базы PostgreSQL и MySQL; дамп MySQL ложится
# в ту же ночную копию позже и потому свежее. Проба брала его, psql давился
# синтаксисом MySQL, и целая копия объявлялась невосстановимой — ложный отказ
# И-1 и ложная тревога владельцу.
#
# Судится то, что psql ПОЛУЧИЛ на вход заливки, а не строка вывода: заглушка
# docker в PATH пробы пишет stdin `psql … ON_ERROR_STOP` в файл. Вид дампа
# узнаётся по шапке («-- PostgreSQL database dump», «-- MySQL dump»,
# «-- MariaDB dump») — так же, как его узнаёт backup.sh (DUMP_END_MARKERS).
#
# Стенд свой: корень установки (HARNESS_HOME), install.conf, harness.conf,
# каталог копий, журналы, метки, заглушка docker, заглушка двери тревоги.
# Механизм копируется в стенд рядом с lib/config.sh, дверь подмены пути —
# HARNESS_RESTORE_PROBE_SH (мутированная копия). Ни базы, ни docker машины,
# ни живых копий проба не касается.
#
#   bash scripts/test_restore_probe_pick_dump.sh
# Код возврата: 0 — зелёная, 1 — красная.
set -uo pipefail
export LC_ALL=C.UTF-8

KOREN="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/.." && pwd)"
MECHANISM="${HARNESS_RESTORE_PROBE_SH:-$KOREN/scripts/restore-probe.sh}"
[ -r "$MECHANISM" ] || { echo "ПРОБА: нет механизма $MECHANISM"; echo "ПРОБА: КРАСНАЯ"; exit 1; }

# shellcheck disable=SC1091
source "$KOREN/scripts/lib/selftest_cases.sh"

T=$(mktemp -d -t proba-restore-pick-dump-XXXXXX)
trap 'rm -rf "$T"' EXIT

mkdir -p "$T/h/scripts/lib" "$T/bin" "$T/proekt"
cp "$MECHANISM" "$T/h/scripts/restore-probe.sh"
cp "$KOREN/scripts/lib/config.sh" "$KOREN/scripts/lib/db_dumps.sh" "$KOREN/scripts/lib/docker_road.sh" "$KOREN/scripts/lib/patterns.py" "$T/h/scripts/lib/"
RP="$T/h/scripts/restore-probe.sh"

# Заглушка docker: своего контейнера «поднимает» сразу, готовность отвечает,
# таблиц после заливки — 1, строк в ней — 1. Вход заливки (stdin psql с ON_ERROR_STOP) — в $FED.
cat > "$T/bin/docker" <<'STUB'
#!/usr/bin/env bash
case "$1" in
    # $FED.live — контейнер продукта запущен; $FED.dead — пробный контейнер упал, в файле его журнал.
    inspect) if [ -f "$FED.dead" ]; then echo false; else [ -f "$FED.live" ] && echo true || exit 1; fi ;;
    logs) if [ -f "$FED.dead" ]; then
              if [ "$2" = --tail ]; then tail -n "$3" "$FED.dead"; else cat "$FED.dead"; fi
          else echo "PostgreSQL init process complete; ready for start up."; fi ;;
    run) printf '%s\n' "$*" > "$FED.run"
         while [ $# -gt 0 ]; do [ "$1" != --env-file ] || cat "$2" > "$FED.env"; shift; done
         echo stubid ;;
    exec)
        case "$*" in
            *pg_isready*) [ ! -f "$FED.dead" ] || exit 1 ;;
            # Архив стенда: настоящая шапка, за строкой @@SQL@@ — его SQL в base64: в сжатом архиве текста не видно. $CUT — обрыв архива.
            *pg_restore*--schema-only*) sed '1,/@@SQL@@$/d' | tr -d '\0' | base64 -d ;;
            *pg_restore*) sed '1,/@@SQL@@$/d' | tr -d '\0' | base64 -d; exit "${CUT:-0}" ;;
            # Роль postgres есть в любой базе: CREATE ROLE на ней отказывает.
            *ON_ERROR_STOP*) cat > "$FED"
                ! grep -q '^CREATE ROLE postgres;' "$FED" || echo 'ERROR:  role "postgres" already exists' >&2 ;;
            *information_schema*) echo 1 ;;
            # Строки таблицы дампа: в каждом дампе стенда одна таблица и одна строка.
            *"count(*) from"*) printf '%s\n' "${*: -1}" | sed -n "s/^select '\([^']*\)'.*/\1|1/p" ;;
        esac ;;
esac
exit 0
STUB
printf '#!/usr/bin/env bash\nexit 0\n' > "$T/bin/sender.sh"
chmod +x "$T/bin/docker" "$T/bin/sender.sh"

# Шапки — как у настоящих дамперов; в теле каждого дампа его метка, по ней
# проба узнаёт, ЧТО ушло в psql.
pg_dump_file() { # $1 = путь, $2 = метка
    mkdir -p "$(dirname "$1")"
    printf -- '--\n-- PostgreSQL database dump\n--\n\n-- Dumped from database version 16.4\n-- Dumped by pg_dump version 16.4\n\nCREATE TABLE %s (a int);\nCOPY %s (a) FROM stdin;\n1\n\\.\n\n--\n-- PostgreSQL database dump complete\n--\n' "$2" "$2" > "$1"
}
# Двоичный дамп (pg_dump -Fc): за шапкой PGDMP — двоичные поля и версии сервера и pg_dump.
bin_dump_file() { # $1 = путь, $2 = метка
    pg_dump_file "$1.sql" "$2"
    { printf 'PGDMP\1\17\0\4\10\1\1\0\0\0\0\0\4\0\0\0core\0\4\0\0\00016.4\0\4\0\0\00016.4\n@@SQL@@\n'
      base64 "$1.sql"; printf '\0\0\0\0\0'; } > "$1"
    rm -f "$1.sql"
}
my_dump_file() { # $1 = путь, $2 = метка, $3 = движок (MySQL|MariaDB)
    mkdir -p "$(dirname "$1")"
    printf -- '-- %s dump 10.13  Distrib 8.0.36\n--\n-- Host: localhost    Database: shop\n\nCREATE TABLE `%s` (id int) ENGINE=InnoDB;\n\n-- Dump completed on 2026-11-14  3:00:01\n' "$3" "$2" > "$1"
}

# Стенд: $1 = имя. Печатает путь стенда; каталог копий — <стенд>/kopii.
stand() {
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

# Прогон пробы восстановления на стенде $1, остальное — доводы. Итог: OUT, RC;
# что получил psql — в FED_TEXT (пусто, если заливки не было).
run_rp() {
    local s="$1"; shift
    rm -f "$s/fed"
    OUT=$(env -i PATH="$T/bin:$PATH" HOME="$s/home" LC_ALL=C.UTF-8 HARNESS_HOME="$s/home" \
          FED="$s/fed" CUT="${CUT:-0}" RESTORE_PROBE_SENDER="$T/bin/sender.sh" \
          timeout "${LIMIT:-120}" bash "$RP" --без-отправки "$@" 2>&1 </dev/null)
    RC=$?
    FED_TEXT=$(cat "$s/fed" 2>/dev/null)
}
fed_label() { # что ушло в psql → метка дампа или «ничего»
    local m
    m=$(printf '%s' "$FED_TEXT" | sed -n 's/^CREATE TABLE `\{0,1\}\([a-z0-9_]*\)`\{0,1\} .*/\1/p' | head -1)
    printf '%s' "${m:-ничего}"
}
show_out() { printf '%s\n' "$OUT" | tail -5 | sed 's/^/        | /'; }

echo "--- выбор дампа пробой восстановления ($MECHANISM)"

# 1. БОЛЬНОЙ: в одной ночной копии дамп PostgreSQL и дамп MySQL, MySQL снят
# позже (BACKUP_DBS идёт по строкам) — в psql должен уйти PostgreSQL.
S=$(stand s1)
pg_dump_file "$S/kopii/2026-11-14_0300/db-core.dump" pg_core
my_dump_file "$S/kopii/2026-11-14_0300/db-legacy.dump" my_legacy MySQL
touch -d '2026-11-14 03:00:10' "$S/kopii/2026-11-14_0300/db-core.dump"
touch -d '2026-11-14 03:00:50' "$S/kopii/2026-11-14_0300/db-legacy.dump"
run_rp "$S"
case_check "БОЛЬНОЙ: рядом свежий MySQL-дамп — psql получил дамп PostgreSQL" \
    "в psql: pg_core; путь назван: да" \
    "в psql: $(fed_label); путь назван: $(printf '%s' "$OUT" | grep -q '^дамп: .*db-core\.dump' && echo да || echo нет)"
[ "$(fed_label)" = pg_core ] || show_out

# 2. БОЛЬНОЙ: из нескольких PostgreSQL-дампов — САМЫЙ СВЕЖИЙ, даже когда
# MySQL и MariaDB ещё свежее. Выбор «любой PG» или «старший PG» здесь виден.
S=$(stand s2)
pg_dump_file "$S/kopii/2026-11-12_0300/db-core.dump" pg_old
pg_dump_file "$S/kopii/2026-11-13_0300/db-core.dump" pg_new
my_dump_file "$S/kopii/2026-11-13_0300/db-legacy.dump" my_legacy MySQL
my_dump_file "$S/kopii/2026-11-13_0300/db-shop.dump" maria_shop MariaDB
touch -d '2026-11-12 03:00:10' "$S/kopii/2026-11-12_0300/db-core.dump"
touch -d '2026-11-13 03:00:10' "$S/kopii/2026-11-13_0300/db-core.dump"
touch -d '2026-11-13 03:00:40' "$S/kopii/2026-11-13_0300/db-legacy.dump"
touch -d '2026-11-13 03:00:50' "$S/kopii/2026-11-13_0300/db-shop.dump"
run_rp "$S"
case_check "БОЛЬНОЙ: два PG-дампа и свежее их MySQL и MariaDB — psql получил самый свежий PG" \
    "pg_new" "$(fed_label)"

# 3. БОЛЬНОЙ: дампов PostgreSQL нет вовсе, только MySQL — в psql не уходит
# ничего: заливка MySQL в psql — это ложный отказ, а не проверка.
S=$(stand s3)
my_dump_file "$S/kopii/2026-11-14_0300/db-legacy.dump" my_legacy MySQL
run_rp "$S"
case_check "БОЛЬНОЙ: только MySQL-дамп — psql его не получил, «восстанавливается» не объявлено" \
    "в psql: ничего; ПРОБА ЗАВЕРШЕНА: нет" \
    "в psql: $(fed_label); ПРОБА ЗАВЕРШЕНА: $(printf '%s' "$OUT" | grep -q 'ПРОБА ЗАВЕРШЕНА: дамп восстанавливается' && echo да || echo нет)"

# 4. Контроль: явный довод сильнее выбора — заливается названный дамп, даже
# если есть свежее PG. Без этого случая «выбор PG» мог бы съесть довод.
S=$(stand s4)
pg_dump_file "$S/kopii/2026-11-12_0300/db-core.dump" pg_old
pg_dump_file "$S/kopii/2026-11-13_0300/db-core.dump" pg_new
touch -d '2026-11-12 03:00:10' "$S/kopii/2026-11-12_0300/db-core.dump"
touch -d '2026-11-13 03:00:10' "$S/kopii/2026-11-13_0300/db-core.dump"
run_rp "$S" "$S/kopii/2026-11-12_0300/db-core.dump"
case_check "контроль: явный довод — заливается названный дамп, а не свежий" \
    "pg_old" "$(fed_label)"

# 5. Контроль стенда: один PG-дамп — заливка дошла и объявлена (иначе случаи
# выше судили бы стенд, где psql не зовётся вовсе).
S=$(stand s5)
pg_dump_file "$S/kopii/2026-11-14_0300/db-core.dump" pg_core
run_rp "$S"
case_check "контроль стенда: единственный PG-дамп залит, проба завершена с кодом 0" \
    "в psql: pg_core; код 0" "в psql: $(fed_label); код $RC"
[ "$RC" = 0 ] || show_out

# 6. БОЛЬНОЙ (sample-29): BACKUP_DBS снимает pg_dump -Fc, других дампов нет — копия
# оставалась непроверенной, а владелец получал «дампа не нашлось».
S=$(stand s6)
bin_dump_file "$S/kopii/2026-12-20_0300/db-core.dump" pg_bin
run_rp "$S"
case_check "БОЛЬНОЙ: единственный дамп двоичный (PGDMP) — залит через pg_restore, код 0, строк 1 из 1" \
    "в psql: pg_bin; код 0; строки: да" \
    "в psql: $(fed_label); код $RC; строки: $(grep -q 'строк 1 из 1' <<< "$OUT" && echo да || echo нет)"
[ "$RC" = 0 ] || show_out

# 7. БОЛЬНОЙ: архив оборван — pg_restore отдал начало и вышел с ошибкой. Строки
# сходятся сами с собой, и без кода pg_restore обрывок назвали бы годным.
S=$(stand s7)
bin_dump_file "$S/kopii/2026-12-20_0300/db-core.dump" pg_bin
CUT=1 run_rp "$S"
case_check "БОЛЬНОЙ: pg_restore вышел с ошибкой — копия НЕ годна, код ≠ 0" \
    "отказ И-1: да; код ≠0" \
    "отказ И-1: $(grep -q 'дамп НЕ восстановился целиком' <<< "$OUT" && echo да || echo нет); код $([ "$RC" != 0 ] && echo '≠0' || echo 0)"

# 8. БОЛЬНОЙ: pg_dumpall свежее дампа одной базы. Он сам переключает базы, и проба ему
# отказывает — вслух: молчаливый выбор соседа объявил бы копии годными по чужому дампу.
S=$(stand s8)
pg_dump_file "$S/kopii/2026-12-20_0300/db-core.dump" pg_core
{ printf -- '--\n-- PostgreSQL database cluster dump\n--\nCREATE ROLE app;\n'
  printf 'CREATE DATABASE app;\n\\connect app\n'
  cat "$S/kopii/2026-12-20_0300/db-core.dump"
  printf -- '--\n-- PostgreSQL database cluster dump complete\n--\n'; } > "$S/kopii/2026-12-20_0300/db-all.dump"
touch -d '2026-12-20 03:00:10' "$S/kopii/2026-12-20_0300/db-core.dump"
touch -d '2026-12-20 03:00:50' "$S/kopii/2026-12-20_0300/db-all.dump"
run_rp "$S"
case_check "БОЛЬНОЙ: свежий дамп всех баз (pg_dumpall) рядом с дампом базы — отказ назван, соседний за него не судится" \
    "в psql: ничего; отказ: да; код ≠0" \
    "в psql: $(fed_label); отказ: $(grep -q 'ПРОБА НЕ ПРОВЕДЕНА: дамп уводит заливку в чужую базу' <<< "$OUT" && echo да || echo нет); код $([ "$RC" != 0 ] && echo '≠0' || echo 0)"

# 8б. БОЛЬНОЙ: рядом свежее лежат одни роли (pg_dumpall --globals-only). Базы в них нет: взятые
# пробой, они давали бы ложное «не восстановилась», а дамп базы остался бы непроверенным.
S=$(stand s8b)
pg_dump_file "$S/kopii/2026-12-20_0300/db-core.dump" pg_core
printf -- '--\n-- PostgreSQL database cluster dump\n--\nCREATE ROLE app;\n--\n-- PostgreSQL database cluster dump complete\n--\n' \
    > "$S/kopii/2026-12-20_0300/db-roles.dump"
touch -d '2026-12-20 03:00:10' "$S/kopii/2026-12-20_0300/db-core.dump"
touch -d '2026-12-20 03:00:50' "$S/kopii/2026-12-20_0300/db-roles.dump"
run_rp "$S"
case_check "БОЛЬНОЙ: свежее дампа базы лежат одни роли — судится дамп базы, пропуск назван" \
    "pg_core 0; назван: да" \
    "$(fed_label) $RC; назван: $(grep -q 'только роли, беру следующий' <<< "$OUT" && echo да || echo нет)"

# 8в. БОЛЬНОЙ: роли и дамп базы в одном файле, в любом порядке. Отказ CREATE ROLE на готовой роли —
# не потеря данных; пропуск такого файла как «одних ролей» оставил бы базу непроверенной.
roles_part() { printf -- '--\n-- PostgreSQL database cluster dump\n--\nCREATE ROLE postgres;\nALTER ROLE postgres WITH SUPERUSER;\n--\n-- PostgreSQL database cluster dump complete\n--\n'; }
got=""
for order in roles_first base_first; do
    S=$(stand "s8v-$order"); f="$S/kopii/2026-12-20_0300/db-core.dump"
    pg_dump_file "$f" pg_core
    if [ "$order" = roles_first ]; then { roles_part; cat "$f"; } > "$S/f"; else { cat "$f"; roles_part; } > "$S/f"; fi
    mv "$S/f" "$f"
    run_rp "$S"; got+="$(fed_label) $RC; "
done
case_check "БОЛЬНОЙ: роли и дамп базы одним файлом — база залита, готовая роль не считается ошибкой" \
    "pg_core 0; pg_core 0; " "$got"

# 8г. БОЛЬНОЙ: контейнер продукта работает. ALTER ROLE из копии вернул бы боевой базе старые пароли и права.
S=$(stand s8g); f="$S/kopii/2026-12-20_0300/db-core.dump"
pg_dump_file "$f" pg_core; { roles_part; cat "$f"; } > "$S/f"; mv "$S/f" "$f"
sed -i 's/^PROBE_DB_CONTAINER=.*/PROBE_DB_CONTAINER="live_pg"/' "$S/home/harness.conf"; touch "$S/fed.live"
run_rp "$S"; got="$(fed_label); код $RC"
pg_dump_file "$f" pg_core; run_rp "$S"
case_check "БОЛЬНОЙ: в боевую базу дамп с ролями не заливается, дамп без ролей — заливается" \
    "ничего; код 1; без ролей: pg_core 0" "$got; без ролей: $(fed_label) $RC"

# Ниже — RESTORE_PROBE_CMD: копию берёт и судит команда продукта. Рядом всегда лежит целый
# дамп PostgreSQL: зелёный ответ при красной команде значил бы, что судили его.
product_stand() { # $1 = имя, $2 = значение ключа, $3 = предел, с
    local s
    s=$(stand "$1")
    pg_dump_file "$s/kopii/2026-12-20_0300/db-core.dump" pg_core
    printf "RESTORE_PROBE_CMD='%s'\nRESTORE_PROBE_TIMEOUT_SEC=%s\n" "$2" "${3:-60}" >> "$s/home/harness.conf"
    printf '%s' "$s"
}
outcome() { # годна | НЕ годна | не проведена | нет вердикта
    case "$OUT" in
        *'ПРОБА НЕ ПРОВЕДЕНА'*) echo "не проведена" ;;
        *'ПРОБА ЗАВЕРШЕНА: дамп НЕ восстановился'*) echo "НЕ годна" ;;
        *'ПРОБА ЗАВЕРШЕНА: дамп восстанавливается'*) echo годна ;;
        *) echo "нет вердикта" ;;
    esac
}
said() { grep -q "$1" <<< "$OUT" && echo да || echo нет; }

# 9. БОЛЬНОЙ: команда продукта отказала — ни один её вид отказа не даёт зелёного. Отказ
# посреди списка и в начале трубы сам bash -c прячет за кодом последней команды.
n=0
for cmd in 'exit 1' 'false; echo готово' 'false | cat' 'exit 125' 'net-takoj-komandy' 'kill -9 $$' '$NET_TAKOJ_PEREMENNOJ'; do
    n=$((n + 1))
    S=$(product_stand "s9-$n" "$cmd")
    run_rp "$S"
    case_check "БОЛЬНОЙ: команда продукта «$cmd» — не годна, код ≠ 0, дамп рядом не судится" \
        "годна: нет; код 1; тревога: да; в psql: ничего" \
        "годна: $([ "$(outcome)" = годна ] && echo да || echo нет); код $RC; тревога: $(said 'ВЕРДИКТ (без отправки)'); в psql: $(fed_label)"
done

# 10. «Не смогла проверить» и «копия не поднялась» — разные вести владельцу.
S=$(product_stand s10a 'exit 77'); run_rp "$S"; got=$(outcome)
S=$(product_stand s10b 'sleep 20' 1); run_rp "$S"; got+="; $(outcome)"
S=$(product_stand s10c 'exit 3'); run_rp "$S"; got+="; $(outcome)"
case_check "команда продукта: 77 и срок вышел — «не проведена», прочий код — «НЕ годна»" \
    "не проведена; не проведена; НЕ годна" "$got"

# 11. Контроль: команда ответила 0, дампов на диске нет вовсе (копия снаружи) — годна, а
# метка присмотра стоит и не говорит «неприменимо».
S=$(stand s11)
printf 'RESTORE_PROBE_CMD="echo сверено"\n' >> "$S/home/harness.conf"
run_rp "$S"
case_check "контроль: команда продукта ответила 0 без дампов на диске — годна, метка чистая" \
    "годна; код 0; вывод команды виден: да; метка: пуста" \
    "$(outcome); код $RC; вывод команды виден: $(said '^сверено$'); метка: $([ -f "$S/hb/restore-probe" ] && [ ! -s "$S/hb/restore-probe" ] && echo пуста || echo 'нет или с текстом')"

# 12. БОЛЬНОЙ: в ключе только пробелы или комментарий — bash -c ответил бы 0, ничего не
# проверив. Такой ключ — пустой: судит обычная проба. Она же судит дамп, названный доводом.
got=""
for cmd in '' '   ' '# потом'; do
    S=$(product_stand "s12-${#cmd}" "$cmd"); run_rp "$S"; got+="$(fed_label) $RC; "
done
S=$(product_stand s12-arg 'exit 1'); run_rp "$S" "$S/kopii/2026-12-20_0300/db-core.dump"; got+="$(fed_label) $RC"
case_check "БОЛЬНОЙ: ключ пуст, из пробелов, из комментария и дамп доводом — судит обычная проба" \
    "pg_core 0; pg_core 0; pg_core 0; pg_core 0" "$got"

# 13. БОЛЬНОЙ: Postgres 18 на томе в …/data не стартует: том — каталогом выше, PGDATA назван явно.
S=$(stand s13)
pg_dump_file "$S/kopii/2026-12-20_0300/db-core.dump" pg_core
run_rp "$S"
case_check "БОЛЬНОЙ: том пробного контейнера в /var/lib/postgresql, PGDATA — его подкаталог" \
    "/var/lib/postgresql; PGDATA=/var/lib/postgresql/probe" \
    "$(sed -n 's/.* -v [^: ]*:\([^ ]*\) .*/\1/p' "$S/fed.run"); $(grep '^PGDATA=' "$S/fed.env")"

# 14. БОЛЬНОЙ: пробный контейнер упал — до строки готовности или сразу после неё. Ждать его незачем:
# отказ за секунды, причина — в последних строках его журнала, пароль в них скрыт.
HIDDEN="Zq7$(printf '%s' vK2mXw9Lr4)"
for ready in "" "PostgreSQL init process complete; ready for start up."; do
    S=$(stand "s14-${#ready}"); when="до строки готовности"; [ -z "$ready" ] || when="после строки готовности"
    pg_dump_file "$S/kopii/2026-12-20_0300/db-core.dump" pg_core
    { [ -z "$ready" ] || echo "$ready"; for n in $(seq 1 30); do echo "строка-$n."; done
      echo "FATAL: postgres://app:$HIDDEN@db/core не подошла"; } > "$S/fed.dead"
    LIMIT=20 run_rp "$S"
    case_check "БОЛЬНОЙ: контейнер завершился $when — отказ сразу, журнал показан, пароль скрыт" \
        "код 1; причина: да; журнал: да; старое: нет; пароль: нет" \
        "код $RC; причина: $(said 'ПРОБА НЕ ПРОВЕДЕНА: контейнер завершился'); журнал: $(said 'FATAL: postgres'); старое: $(said 'строка-5\.'); пароль: $(said "$HIDDEN")"
done

if [ "$CASES_FAILED" = 0 ]; then
    echo "ПРОБА: ЗЕЛЁНАЯ ($CASES_PATHS путей)"; exit 0
fi
echo "ПРОБА: КРАСНАЯ ($CASES_FAILED из $CASES_PATHS)"; exit 1
