#!/usr/bin/env bash
#
# test_backup_product_db.sh — проба: ночной backup.sh снимает базу продукта и
# при пустом BACKUP_DBS, а двоичный дамп (pg_dump -Fc) не зовёт оборванным.
#
# Зачем. Находка копии sample-35: продукт работал, BACKUP_DBS был пуст, и демон 12
# суток писал «продукт ещё не начат» — ночная копия была без базы, а метка
# присмотра стояла. Команда дампа у копии уже была названа данными установки:
# STACK_DB_DUMP_CMD (дамп перед миграциями) или служба postgres в compose
# продукта (её же называет заготовка scripts/stack-template.py). Та команда
# снимает pg_dump -Fc, а проверка дочитанности знала только текстовые маркеры
# конца и объявляла целый двоичный дамп оборванным.
#
# Стенд целиком свой во временном каталоге: install.conf, harness.conf, корень
# установки (HARNESS_HOME), LOG_DIR, BACKUP_DIR, HEARTBEAT_DIR, проект, каталог
# продукта с compose, заглушки crontab и docker в PATH. «Базы» — файлы стенда.
# Механизм копируется в стенд рядом с config.sh, say.sh, stack-template.py и его yaml_fast.py;
# дверь подмены — HARNESS_BACKUP_SH (путь мутированной копии). Боевых копий,
# баз и docker машины проба не касается.
#
#   bash scripts/test_backup_product_db.sh
# Код возврата: 0 — зелёная, 1 — красная.
set -uo pipefail
export LC_ALL=C.UTF-8

KOREN="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/.." && pwd)"
MECHANISM="${HARNESS_BACKUP_SH:-$KOREN/harness/demons/backup.sh}"
[ -r "$MECHANISM" ] || { echo "ПРОБА: нет механизма $MECHANISM"; echo "ПРОБА: КРАСНАЯ"; exit 1; }

# shellcheck disable=SC1091
source "$KOREN/scripts/lib/selftest_cases.sh"

T=$(mktemp -d -t proba-backup-product-db-XXXXXX)
trap 'rm -rf "$T"' EXIT

mkdir -p "$T/h/harness/demons" "$T/h/harness/config" "$T/h/scripts/lib" "$T/bin" "$T/src"
cp "$MECHANISM" "$T/h/harness/demons/backup.sh"
cp "$KOREN/scripts/lib/config.sh" "$KOREN/scripts/lib/say.sh" "$KOREN/scripts/lib/copy_seal.py" "$KOREN/scripts/lib/db_dumps.sh" "$KOREN/scripts/lib/yaml_fast.py" "$T/h/scripts/lib/"
cp "$KOREN/scripts/stack-template.py" "$KOREN/scripts/check-retention.py" "$T/h/scripts/"
# Маски дампов выката backup.sh берёт из реестра: без него прогон неудачен.
cp "$KOREN/harness/config/retention.yaml" "$T/h/harness/config/"
BS="$T/h/harness/demons/backup.sh"

printf '#!/usr/bin/env bash\necho "# расписание стенда"\n' > "$T/bin/crontab"
# Заглушка docker: `docker compose … exec -T <служба> …` печатает дамп службы
# из $DOCKER_DUMPS/<служба>.dump и пишет свой вызов в $DOCKER_CALLS.
cat > "$T/bin/docker" <<'STUB'
#!/usr/bin/env bash
printf '%s\n' "$*" >> "$DOCKER_CALLS"
prev=""
for a in "$@"; do
    if [ "$prev" = "-T" ]; then cat "$DOCKER_DUMPS/$a.dump"; exit; fi
    prev=$a
done
exit 1
STUB
chmod +x "$T/bin/crontab" "$T/bin/docker"

printf -- '--\n-- PostgreSQL database dump\n--\nCREATE TABLE x();\nCOPY x FROM stdin;\n1\n\\.\n--\n-- PostgreSQL database dump complete\n--\n' \
    > "$T/src/pg.dump"
# Двоичный дамп pg_dump -Fc: шапка PGDMP, блок данных кончается нулевой длиной
# куска (WriteInt(0): байт знака и четыре байта нуля).
printf 'PGDMP\001\016\000\004\010\001\001\001\000\000\000\001zzz\001\003\000\000\000abc\000\000\000\000\000' \
    > "$T/src/bin.dump"
# Тот же дамп, оборванный посреди куска данных.
printf 'PGDMP\001\016\000\004\010\001\001\001\000\000\000\001zzz\001\003\000\000\000ab' > "$T/src/bin-cut.dump"

# Стенд: $1 = имя, $2 = BACKUP_DBS, $3 = STACK_DB_DUMP_CMD, $4 = compose продукта
# («нет» — PRODUCT_PATH пуст, «без-базы» — compose без postgres, «битый» — compose
# не разбирается, иначе путь дампа службы db). Печатает путь стенда.
stand() {
    local s="$T/$1" pp=""
    mkdir -p "$s/home" "$s/log" "$s/hb" "$s/proekt" "$s/dumps"
    ( cd "$s/proekt" && git init -q . && echo x > a.txt && git add -A \
      && git -c user.name=t -c user.email=t@t commit -qm проба ) >/dev/null 2>&1
    case "$4" in
        нет) ;;
        без-базы)
            pp="$s/produkt"; mkdir -p "$pp"
            printf 'services:\n  web:\n    image: nginx:1.27\n' > "$pp/compose.yaml" ;;
        битый)
            pp="$s/produkt"; mkdir -p "$pp"
            printf 'services:\n  db: [image: postgres:16\n' > "$pp/compose.yaml" ;;
        *)
            pp="$s/produkt"; mkdir -p "$pp"
            printf 'services:\n  web:\n    build: .\n  db:\n    image: postgres:16\n' > "$pp/compose.yaml"
            cp "$4" "$s/dumps/db.dump" ;;
    esac
    cat > "$s/install.conf" <<CONF
PROJECT_DIR="$s/proekt"
LOG_DIR="$s/log"
HEARTBEAT_DIR="$s/hb"
CONF
    cat > "$s/harness.conf" <<CONF
BACKUP_DIR="$s/backup"
BACKUP_KEEP_DAYS=14
SERVICE_LOCKS_SUBDIR="services"
BACKUP_DBS="$2"
STACK_DB_DUMP_CMD="$3"
PRODUCT_PATH="$pp"
CONF
    printf '%s' "$s"
}

run_bs() { # $1 = стенд → OUT, RC
    local s="$1"
    : > "$s/docker.calls"
    OUT=$(cd "$s" && env -i PATH="$T/bin:$PATH" HOME="$s/home" LC_ALL=C.UTF-8 \
          HARNESS_HOME="$s/home" HARNESS_INSTALL_CONF="$s/install.conf" \
          HARNESS_CONF="$s/harness.conf" PRODUCT_POWER_STATE="$s/power.json" \
          DOCKER_CALLS="$s/docker.calls" DOCKER_DUMPS="$s/dumps" \
          bash "$BS" 2>&1)
    RC=$?
}
night_dir() { find "$1/backup" -mindepth 1 -maxdepth 1 -type d -name '20[0-9][0-9]-*_*' 2>/dev/null | head -1; }
# Дампы ночной копии стенда $1: «имя:размер-совпал-с-источником» по списку файлов.
dumps_in() { # $1 = стенд → имена db-* файлов ночной копии через пробел
    local d; d=$(night_dir "$1")
    [ -n "$d" ] || { printf 'ночной копии нет'; return; }
    find "$d" -maxdepth 1 -name 'db-*' -printf '%f\n' | sort | tr '\n' ' ' | sed 's/ $//'
}
same() { cmp -s "$1" "$2" && echo да || echo нет; }
kod() { [ "$RC" != 0 ] && echo "≠0" || echo 0; }
hb() { [ -e "$1/hb/backup" ] && echo да || echo нет; }
show_out() { printf '%s\n' "$OUT" | tail -6 | sed 's/^/        | /'; }

echo "--- база продукта в ночной копии и вид дампа ($MECHANISM)"

# 1. БОЛЬНОЙ (sample-35): BACKUP_DBS пуст, команда дампа базы названа ключом
# STACK_DB_DUMP_CMD — ночная копия обязана нести дамп базы, а не «продукт не начат».
S=$(stand s1 "" "cat $T/src/pg.dump" нет)
run_bs "$S"
case_check "БОЛЬНОЙ: BACKUP_DBS пуст, STACK_DB_DUMP_CMD задан — в копии db-product.dump, код 0, метка" \
    "db-product.dump; тот же дамп: да; код 0; метка: да" \
    "$(dumps_in "$S"); тот же дамп: $(same "$(night_dir "$S")/db-product.dump" "$T/src/pg.dump"); код $(kod); метка: $(hb "$S")"
[ "$RC" = 0 ] || show_out
case_check "БОЛЬНОЙ: журнал не зовёт работающий продукт «ещё не начат» и называет источник команды" \
    "не начат: нет; источник: да" \
    "не начат: $(printf '%s' "$OUT" | grep -q 'не начат' && echo да || echo нет); источник: $(printf '%s' "$OUT" | grep -q 'STACK_DB_DUMP_CMD' && echo да || echo нет)"

# 2. БОЛЬНОЙ: ни BACKUP_DBS, ни STACK_DB_DUMP_CMD, но в compose продукта
# (PRODUCT_PATH) есть служба postgres — дамп снимается её командой из заготовки
# stack-template.py, двоичный, и он целый.
S=$(stand s2 "" "" "$T/src/bin.dump")
run_bs "$S"
case_check "БОЛЬНОЙ: база найдена по compose продукта — db-product.dump снят через службу db, код 0" \
    "db-product.dump; тот же дамп: да; вызов службы db: да; код 0" \
    "$(dumps_in "$S"); тот же дамп: $(same "$(night_dir "$S")/db-product.dump" "$T/src/bin.dump"); вызов службы db: $(grep -q "compose.yaml exec -T db " "$S/docker.calls" && echo да || echo нет); код $(kod)"
[ "$RC" = 0 ] || show_out

# 3. БОЛЬНОЙ: целый двоичный дамп pg_dump -Fc из BACKUP_DBS — бэкап, а не
# «.НЕПОЛНЫЙ»: маркера конца текстом у него нет и быть не может.
S=$(stand s3 "app=cat $T/src/bin.dump" "" нет)
run_bs "$S"
case_check "БОЛЬНОЙ: двоичный дамп -Fc целый — db-app.dump, не .НЕПОЛНЫЙ, код 0" \
    "db-app.dump; код 0" "$(dumps_in "$S"); код $(kod)"

# 4. БОЛЬНОЙ: двоичный дамп оборван посреди данных — .НЕПОЛНЫЙ и код ≠ 0.
S=$(stand s4 "app=cat $T/src/bin-cut.dump" "" нет)
run_bs "$S"
case_check "БОЛЬНОЙ: двоичный дамп -Fc оборван — db-app.dump.НЕПОЛНЫЙ, код ≠ 0, метки нет" \
    "db-app.dump.НЕПОЛНЫЙ; код ≠0; метка: нет" "$(dumps_in "$S"); код $(kod); метка: $(hb "$S")"

# 5. Контроль: BACKUP_DBS задан — он главнее данных установки, STACK_DB_DUMP_CMD
# и compose не зовутся (иначе одна база снималась бы дважды под двумя именами).
S=$(stand s5 "app=cat $T/src/pg.dump" "cat $T/src/bin.dump" "$T/src/bin.dump")
run_bs "$S"
case_check "контроль: BACKUP_DBS задан — только его базы, docker не зван" \
    "db-app.dump; вызовов docker: 0; код 0" \
    "$(dumps_in "$S"); вызовов docker: $(wc -l < "$S/docker.calls"); код $(kod)"

# 6. Контроль: продукт не задан вовсе — копия без базы, не неудача, и журнал
# говорит, что базы не найдено, а не молчит.
S=$(stand s6 "" "" нет)
run_bs "$S"
case_check "контроль: продукта нет — дампов нет, код 0, метка, причина названа" \
    "; код 0; метка: да; названо: да" \
    "$(dumps_in "$S"); код $(kod); метка: $(hb "$S"); названо: $(printf '%s' "$OUT" | grep -q 'базы продукта не найдено' && echo да || echo нет)"

# 7. Контроль: compose продукта без базы — дампов нет, не неудача, причина названа.
S=$(stand s7 "" "" без-базы)
run_bs "$S"
case_check "контроль: в compose продукта базы нет — дампов нет, код 0, причина названа" \
    "; код 0; названо: да" \
    "$(dumps_in "$S"); код $(kod); названо: $(printf '%s' "$OUT" | grep -q 'базы продукта не найдено' && echo да || echo нет)"

# 8. БОЛЬНОЙ: команда из STACK_DB_DUMP_CMD упала — это неудача ночи, а не тишина.
S=$(stand s8 "" "false" нет)
run_bs "$S"
case_check "БОЛЬНОЙ: найденная база не снялась — код ≠ 0, метки нет" \
    "код ≠0; метка: нет" "код $(kod); метка: $(hb "$S")"

# 9. БОЛЬНОЙ: compose не прочитан — есть ли в нём база, неизвестно. Ночь без её дампа
# не целая, и журнал не говорит «базы нет».
S=$(stand s9 "" "" битый)
run_bs "$S"
case_check "БОЛЬНОЙ: compose продукта не прочитан — код ≠ 0, метки нет, «не найдено» не сказано" \
    "код ≠0; метка: нет; причина: да; не найдено: нет" \
    "код $(kod); метка: $(hb "$S"); причина: $(grep -q 'compose .* не прочитан' <<< "$OUT" && echo да || echo нет); не найдено: $(grep -q 'базы продукта не найдено' <<< "$OUT" && echo да || echo нет)"

if [ "$CASES_FAILED" = 0 ]; then
    echo "ПРОБА: ЗЕЛЁНАЯ ($CASES_PATHS путей)"; exit 0
fi
echo "ПРОБА: КРАСНАЯ ($CASES_FAILED из $CASES_PATHS)"; exit 1
