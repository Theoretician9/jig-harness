#!/usr/bin/env bash
# test_retention_creators.sh — проба реестра создателей артефактов диска
# (harness/config/retention.yaml, раздел «создатели»): маску ставит создатель,
# уборщик читает её из реестра, а не держит свою копию.
#
#   (а) имена, которые создаёт САМ создатель (door_stages.sh: dump_before_migrations
#       в обоих видах), подходят под строку реестра уборщика backup.sh;
#   (б) маска тегов выката в реестре — та же, что у уборщика двери prune_release_tags;
#   (в) шаг 4 disk-cleanup.sh снимает датированные теги по маске реестра, а не своей;
#       теги :sha12 называет и не трогает (их снимает дверь);
#   (г) журнал потерь сворачивается: строки lost и ack — как есть, повторы mangled —
#       одной строкой с числом; шаг 8б disk-cleanup.sh берёт потолок из реестра;
#   (д) гейт удержания судит раздел «создатели»: создатель и уборщик — файлы дерева;
#   (е) журнал снимка ворот в каталоге, который называет gates-snapshot.sh, попадает под
#       свою политику: его размер посчитан, хозяин есть;
#   (е) шаг 1 монтирует каталог docker, только если есть контейнер без предела журнала, и
#       обнуляет только его журнал; монтировать не дали или docker
#       не ответил — сказано словами, а не «обнулено 0» и не «без предела нет».
#
# Боевое не трогается: демон идёт под заглушками docker и df на конфиге стенда,
# каталоги и журнал — во временном каталоге пробы.
#
#   bash scripts/test_retention_creators.sh      # 0 — зелёная, 1 — красная
set -uo pipefail
export LC_ALL=C.UTF-8

KOREN="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/.." && pwd)"
DISK="${HARNESS_DISK_CLEANUP:-$KOREN/harness/demons/disk-cleanup.sh}"
READER="$KOREN/scripts/check-retention.py"
REGISTRY="${HARNESS_RETENTION_YAML:-$KOREN/harness/config/retention.yaml}"
BACKUP_CLEANER="harness/demons/backup.sh: ротация_перед_выкатом"
# shellcheck disable=SC1091
source "$KOREN/scripts/lib/selftest_cases.sh"

T=$(mktemp -d -t proba-retention-creators-XXXXXX)
trap 'rm -rf "$T"' EXIT
est() { if eval "$1"; then echo да; else echo нет; fi; }

# Подходит ли путь $1 под строку реестра «где<TAB>маска» уборщика $2 при BACKUP_DIR=$3.
fits_cleaner() {
    local path=$1 cleaner=$2 backup_dir=$3 where mask _cap
    while IFS=$'\t' read -r where mask _cap; do
        where=${where//\$BACKUP_DIR/$backup_dir}
        # Маска реестра — шаблон find -name: сравнение шаблоном, без кавычек.
        # shellcheck disable=SC2053
        [ "$(dirname "$path")" = "$where" ] && [[ $(basename "$path") == $mask ]] && { echo да; return; }
    done < <(timeout 30 python3 "$READER" --маски "$cleaner" 2>/dev/null)
    echo нет
}

echo "--- реестр создателей артефактов диска ($REGISTRY)"

# ── (а) имена создателя дампов выката ──────────────────────────────────────
# Создатель зовётся сам: дверь в подоболочке, backup.sh подменён записью каталога.
creator_paths() { # → «A:<путь дампа одной командой>» и «B:<каталог --базы-в>»
    bash -c '
        source "$1/scripts/lib/door_stages.sh"
        say() { :; }
        BACKUP_DIR=$2/b DEPLOY_SHA=0a1b2c3d4e5f60718293a4b5c6d7e8f901234567 DEPLOY_LOG=$2/door.log
        name_release_tag
        snapshot_db() { :; }
        STACK_DB_DUMP_CMD=x BACKUP_DBS=""
        dump_before_migrations; echo "A:$DB_DUMP"
        unset STACK_DB_DUMP_CMD; BACKUP_DBS="alfa=true" FAKE_BACKUP=$2/fake-backup.sh
        backup_script() { printf "%s\n" "$FAKE_BACKUP"; }
        printf "mkdir -p \"\$2\"; : > \"\$2/db-alfa.dump\"\n" > "$FAKE_BACKUP"
        dump_before_migrations; echo "B:$DB_DUMP"' _ "$KOREN" "$T" 2>/dev/null
}
PATHS=$(creator_paths)
DUMP_A=$(printf '%s\n' "$PATHS" | sed -n 's/^A://p')
DUMP_B=$(printf '%s\n' "$PATHS" | sed -n 's/^B://p')
case_check "(а): создатель назвал оба пути дампа — пустой путь был бы провалом" \
    "A: да; B: да" "A: $(est '[ -n "$DUMP_A" ]'); B: $(est '[ -n "$DUMP_B" ]')"
case_check "БОЛЬНОЙ (а): каталог --базы-в двери подходит под строку реестра уборщика backup.sh" \
    "да" "$(fits_cleaner "$DUMP_B" "$BACKUP_CLEANER" "$T/b")"
case_check "БОЛЬНОЙ (а): каталог дампа одной командой (STACK_DB_DUMP_CMD) подходит под строку реестра уборщика backup.sh" \
    "да" "$(fits_cleaner "$(dirname "$DUMP_A")" "$BACKUP_CLEANER" "$T/b")"

# ── (б) теги выката: маска реестра = маска уборщика двери ──────────────────
DOOR_TAG_MASK=$(timeout 30 python3 "$READER" --маски "scripts/lib/door_stages.sh: prune_release_tags" 2>/dev/null | cut -f2)
DOOR_SAME=нет
[ -n "$DOOR_TAG_MASK" ] && grep -qF -- "grep -xE '$DOOR_TAG_MASK'" "$KOREN/scripts/lib/door_stages.sh" && DOOR_SAME=да
case_check "(б): маска тегов выката в реестре — та, что у prune_release_tags двери (grep -xE)" "да" "$DOOR_SAME"
case_check "(б): маска тегов выката ловит тег, который ставит дверь (DEPLOY_SHA[0:12])" \
    "да" "$(est '[ -n "$DOOR_TAG_MASK" ] && printf "0a1b2c3d4e5f\n" | grep -qxE "$DOOR_TAG_MASK"')"

# ── (в) шаг 4 disk-cleanup.sh — по маске реестра ───────────────────────────
mkdir -p "$T/bin" "$T/hb" "$T/log" "$T/root" "$T/proj/harness/config"
cp "$REGISTRY" "$T/proj/harness/config/retention.yaml"
# Шаг 8 читает журналы-улики из invariants.yaml: без него демон встаёт до шага 8б.
cp "$KOREN/harness/config/invariants.yaml" "$T/proj/harness/config/"
cat > "$T/install.conf" <<CONF
PROJECT_NAME="proba"
PROJECT_DIR="$T/proj"
AGENT_USER="proba"
SECRETS_DIR="$T"
TG_TOKEN_FILE=""
TG_CHAT_ID=""
HEARTBEAT_DIR="$T/hb"
LOG_DIR="$T/log"
CONF
cat > "$T/harness.conf" <<CONF
KEEP_ROLLBACK="2"
TMP_SWEEP_ENABLED="0"
DOCKER_SWEEP_ENABLED="0"
VAR_TMP_SWEEP_ENABLED="0"
STACK_KEEP_RELEASE_TAGS=""
CONF
# Заглушка docker: список образов — из файла стенда, остальное молчит.
cat > "$T/bin/docker" <<'SH'
#!/usr/bin/env bash
[ "${1:-}" = images ] && exec cat "$PROBA_IMAGES"
exit 0
SH
for tool in npm pip uv sudo du; do printf '#!/usr/bin/env bash\nexit 0\n' > "$T/bin/$tool"; done
printf '#!/usr/bin/env bash\nexit 1\n' > "$T/bin/pgrep"
chmod +x "$T/bin/"*
cat > "$T/images.txt" <<'IMG'
app/web:20261101_1200_aaa1
app/web:20261102_1200_aaa2
app/web:20261103_1200_aaa3
app/web:20261104_1200_aaa4
app/web:0a1b2c3d4e5f
app/web:1a1b2c3d4e5f
app/web:latest
IMG
run_disk() { # $1 = реестр стенда → вывод демона в OUT
    cp "$1" "$T/proj/harness/config/retention.yaml"
    OUT=$(env -i PATH="$T/bin:/usr/local/bin:/usr/bin:/bin" HOME="$T/root" LC_ALL=C.UTF-8 \
          HARNESS_HOME="$T/root" HARNESS_INSTALL_CONF="$T/install.conf" HARNESS_CONF="$T/harness.conf" \
          PROBA_IMAGES="$T/images.txt" bash "$DISK" --dry-run 2>&1)
}
removed_tags() { printf '%s\n' "$OUT" | sed -n 's/.*\[пробный запуск\] docker rmi //p' | sort | tr '\n' ' '; }
run_disk "$REGISTRY"
case_check "БОЛЬНОЙ (в): шаг 4 снял бы 2 старых датированных тега, свежие 2, :sha12 и :latest не тронуты" \
    "app/web:20261101_1200_aaa1 app/web:20261102_1200_aaa2 " "$(removed_tags)"
case_check "БОЛЬНОЙ (в): теги :sha12 названы — их снимает дверь, а STACK_KEEP_RELEASE_TAGS пуст" \
    "да" "$(est 'printf "%s" "$OUT" | grep -q "STACK_KEEP_RELEASE_TAGS"')"
# Реестр без маски шага 4: своя копия маски в демоне сняла бы те же 2 тега.
python3 - "$REGISTRY" "$T/bez-shaga4.yaml" <<'PY'
import sys, yaml
data = yaml.safe_load(open(sys.argv[1], encoding="utf-8"))
data["создатели"] = [c for c in data.get("создатели") or []
                     if c.get("уборщик") != "harness/demons/disk-cleanup.sh: шаг 4"]
open(sys.argv[2], "w", encoding="utf-8").write(yaml.safe_dump(data, allow_unicode=True))
PY
run_disk "$T/bez-shaga4.yaml"
case_check "БОЛЬНОЙ И-1 (в): в реестре нет маски шага 4 — не снято ничего, реестр назван" \
    "снято: ; реестр: да" "снято: $(removed_tags); реестр: $(est 'printf "%s" "$OUT" | grep -q "4\..*retention.yaml"')"

# ── (г) журнал потерь ──────────────────────────────────────────────────────
python3 - "$REGISTRY" "$T/potolok7.yaml" <<'PY'
import sys, yaml
data = yaml.safe_load(open(sys.argv[1], encoding="utf-8"))
for c in data.get("создатели") or []:
    if c.get("уборщик") == "harness/demons/disk-cleanup.sh: шаг 8б":
        c["потолок_мб"] = 7
open(sys.argv[2], "w", encoding="utf-8").write(yaml.safe_dump(data, allow_unicode=True))
PY
run_disk "$T/potolok7.yaml"
case_check "БОЛЬНОЙ (г): шаг 8б сворачивает журнал потерь с потолком из реестра (7 МБ стенда)" \
    "да" "$(est 'printf "%s" "$OUT" | grep -q "8б\..*--свернуть 7"')"

FOLD=$(env -i PATH="/usr/local/bin:/usr/bin:/bin" HOME="$T/root" LC_ALL=C.UTF-8 \
       HARNESS_HOME="$T/root" HARNESS_INSTALL_CONF="$T/install.conf" HARNESS_CONF="$T/harness.conf" \
       python3 - "$KOREN/scripts/lib" "$T/log/.events" <<'PY'
import json, os, sys
sys.path.insert(0, sys.argv[1])
import events
state = sys.argv[2]
os.makedirs(state, exist_ok=True)
path = os.path.join(state, "lost.jsonl")
rows = [{"ts": f"2026-12-01T00:{i % 60:02d}:00+05:00", "journal": "process-load",
         "src": "scripts/process-dispatcher.py", "reason": "secret", "kind": "mangled"} for i in range(500)]
rows += [{"ts": "2026-12-02T00:00:00+05:00", "journal": "a", "src": "s", "reason": "oserror", "kind": "lost"},
         {"ts": "2026-12-03T00:00:00+05:00", "journal": "-", "src": "scripts/events.py", "reason": "разбор", "kind": "ack"},
         {"ts": "2026-12-04T00:00:00+05:00", "journal": "b", "src": "s", "reason": "oserror", "kind": "lost"}]
rows += [{"ts": "2026-12-05T00:00:00+05:00", "journal": "x", "src": "s", "reason": "digest", "kind": "mangled"}] * 3
with open(path, "w", encoding="utf-8") as fh:
    fh.write("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows))
    fh.write("не json\n")
before = [r["journal"] for r in events.unacked_in(events.read_lost_rows())]
fold = getattr(events, "fold_lost", None)
if fold is None:
    print("свёртки нет"); sys.exit()
under = fold(10 ** 9)
fold(0)
after_rows = events.read_lost_rows()
after = [r["journal"] for r in events.unacked_in(after_rows)]
mangled = sorted((r["journal"], r.get("n")) for r in after_rows if r.get("kind") == "mangled")
lines = open(path, encoding="utf-8").read().splitlines()
print(f"ниже потолка: {'не тронут' if under is None else 'тронут'}; без разбора до {before} после {after}; "
      f"повторы {mangled}; строк {len(lines)}; нечитаемая: {'да' if 'не json' in lines else 'нет'}")
PY
)
case_check "БОЛЬНОЙ (г): свёртка — lost и ack как есть, повторы mangled одной строкой с n, нечитаемое сохранено" \
    "ниже потолка: не тронут; без разбора до ['b'] после ['b']; повторы [('process-load', 500), ('x', 3)]; строк 6; нечитаемая: да" \
    "$FOLD"

# ── (д) гейт удержания судит раздел «создатели» ────────────────────────────
python3 - "$REGISTRY" "$T/slomannyj.yaml" <<'PY'
import sys, yaml
data = yaml.safe_load(open(sys.argv[1], encoding="utf-8"))
data["создатели"] = (data.get("создатели") or [])[:1]
if data["создатели"]:
    data["создатели"][0]["уборщик"] = "scripts/нет-такого-уборщика.sh: шаг"
open(sys.argv[2], "w", encoding="utf-8").write(yaml.safe_dump(data, allow_unicode=True))
PY
GOOD=$(timeout 30 python3 "$READER" --создатели --данные "$REGISTRY" >/dev/null 2>&1; echo $?)
BAD=$(timeout 30 python3 "$READER" --создатели --данные "$T/slomannyj.yaml" 2>&1)
case_check "(д): раздел «создатели» живого реестра цел — код 0" "0" "$GOOD"
case_check "БОЛЬНОЙ (д): уборщик — несуществующий файл → красный, файл назван" \
    "да" "$(est 'printf "%s" "$BAD" | grep -q "нет-такого-уборщика"')"
NAMES=$(python3 - "$REGISTRY" <<'PY'
import sys, yaml
print(" ".join(sorted(c.get("имя", "?") for c in yaml.safe_load(open(sys.argv[1], encoding="utf-8")).get("создатели") or [])))
PY
)
case_check "БОЛЬНОЙ (д): в реестре все создатели: семь из находок С12, пять мест /var/tmp, четыре сети docker" \
    "временные-каталоги-проб дамп-выката-одной-командой дампы-выката журнал-потерь клоны-помощников копии-проверок-выката сети-пробы-проверок-выката сети-пробы-среды сети-проверок-выката сети-типовой-копии стенды-границ-ворот стенды-снимков-ворот стенды-сторожа-команд стенды-уборки-tmp теги-выката теги-отката-продукта" \
    "$NAMES"

# ── (е) журналы снимков ворот ──────────────────────────────────────────────
SNAP_DIR=$(sed -n 's@^RUN_LOGS="$LOG_DIR/\([^"]*\)"$@\1@p' "$KOREN/scripts/gates-snapshot.sh")
mkdir -p "$T/snap-log/${SNAP_DIR:-нет}"
head -c 3145728 /dev/zero > "$T/snap-log/${SNAP_DIR:-нет}/20261226_0800-1.log"
sed "s@^LOG_DIR=.*@LOG_DIR=\"$T/snap-log\"@" "$T/install.conf" > "$T/snap-install.conf"
SNAP=$(env -u LOG_DIR -u HARNESS_LOG_DIR HARNESS_INSTALL_CONF="$T/snap-install.conf" HARNESS_CONF="$T/harness.conf" \
       timeout 30 python3 "$READER" --подробно --данные "$REGISTRY" 2>&1)
case_check "БОЛЬНОЙ (е): журнал снимка ворот посчитан своей политикой (3.0 МБ), путей без хозяина нет" \
    "каталог: да; посчитан: да; без хозяина: нет" \
    "каталог: $(est '[ -n "$SNAP_DIR" ]'); посчитан: $(est 'grep -q " $SNAP_DIR.*: 3.0 МБ" <<< "$SNAP"'); без хозяина: $(est 'grep -q "путей без хозяина" <<< "$SNAP"')"

# ── (е) журналы контейнеров ────────────────────────────────────────────────
mkdir -p "$T/bin-df"
printf '#!/usr/bin/env bash\nprintf "Use%%%%\\n 10%%%%\\n"\n' > "$T/bin-df/df"
chmod +x "$T/bin-df/df"
# Заглушка docker: контейнеры — строки «id имя предел», `run` исполняет переданный сценарий
# на каталоге стенда вместо /c, PROBA_MOUNT=нет — монтировать не дали, =мёртв — docker молчит.
mkdir -p "$T/bin-logs"
cat > "$T/bin-logs/docker" <<'SH'
#!/usr/bin/env bash
[ "$PROBA_MOUNT" != мёртв ] || { echo "Cannot connect to the Docker daemon" >&2; exit 1; }
case "${1:-}" in
    info) echo "$PROBA_ROOT" ;;
    ps) cut -d' ' -f1 "$PROBA_CONTAINERS" ;;
    inspect) awk '$3 == "-" {print $1, "/" $2}' "$PROBA_CONTAINERS" ;;
    run)
        printf '%s\n' "$*" >> "$PROBA_RUNS"
        [ "$PROBA_MOUNT" = да ] || { echo "docker: Error response from daemon: authorization denied by plugin" >&2
            echo "Run 'docker run --help' for more information" >&2; exit 126; }
        while [ "$1" != -c ]; do shift; done
        script=${2//\/c\//$PROBA_ROOT/containers/}; shift 2
        exec sh -c "$script" "$@" ;;
esac
exit 0
SH
chmod +x "$T/bin-logs/docker"
make_logs() { # $@ = строки «id имя предел»; у каждого журнал 3 МБ
    rm -rf "${T:?}/docker-root"; : > "$T/runs"
    printf '%s\n' "$@" > "$T/containers"
    local id _rest
    while read -r id _rest; do
        [ -n "$id" ] || continue
        mkdir -p "$T/docker-root/containers/$id"
        head -c 3145728 /dev/zero > "$T/docker-root/containers/$id/$id-json.log"
    done < "$T/containers"
}
run_logs() { # $1 = порог МБ, $2 = монтирование да|нет|мёртв, $3 = довод демона → «id:размер …; монтирований N»
    OUT=$(env -i PATH="$T/bin-logs:$T/bin-df:$T/bin:/usr/local/bin:/usr/bin:/bin" HOME="$T/root" LC_ALL=C.UTF-8 \
          HARNESS_HOME="$T/root" HARNESS_INSTALL_CONF="$T/install.conf" HARNESS_CONF="$T/harness.conf" \
          LOG_TRUNCATE_MB="$1" PROBA_ROOT="$T/docker-root" PROBA_CONTAINERS="$T/containers" PROBA_RUNS="$T/runs" \
          PROBA_MOUNT="$2" PROBA_IMAGES=/dev/null bash "$DISK" ${3:+"$3"} 2>&1)
    find "$T/docker-root" -name '*-json.log' -printf '%f:%s ' | tr ' ' '\n' | sort | grep . \
        | sed 's/-json.log//; s/3145728/цел/' | tr '\n' ' '
    echo "монтирований $(grep -c '^run ' "$T/runs")"
}
echo 'LOG_TRUNCATE_MB="2"' >> "$T/harness.conf"
make_logs "aaa web 10m" "bbb baza 5m"
case_check "БОЛЬНОЙ (е): у всех контейнеров предел — каталог docker не монтируется вовсе" \
    "aaa:цел bbb:цел монтирований 0" "$(run_logs 2 да)"
make_logs "aaa web 10m" "ccc staryj -"
case_check "БОЛЬНОЙ И-1 (е): обнулён только журнал контейнера без предела" \
    "aaa:цел ccc:0 монтирований 1" "$(run_logs 2 да)"
case_check "(е): контейнер без предела назван" "да" "$(run_logs 2 да >/dev/null; est 'grep -q "1\..*staryj" <<< "$OUT"')"
make_logs "ccc staryj -"
run_logs 2 мёртв > /dev/null
case_check "БОЛЬНОЙ (е): docker не ответил — «НЕ проверены» с причиной, а не «без предела нет»" "да нет" \
    "$(est 'grep -q "1\..*НЕ проверены.*Cannot connect" <<< "$OUT"') $(est 'grep -q "1\..*без предела нет" <<< "$OUT"')"
make_logs "ccc staryj -"
case_check "(е): журнал мельче порога цел" "ccc:цел монтирований 1" "$(run_logs 20 да)"
make_logs "ccc staryj -"
case_check "(е): сухой ход каталог не монтирует" "ccc:цел монтирований 0" "$(run_logs 2 да --dry-run)"
make_logs "ccc staryj -"
case_check "(е): LOG_TRUNCATE_MB=0 — подрезка выключена, монтирования нет" "ccc:цел монтирований 0" "$(run_logs 0 да)"
make_logs "ccc staryj -"
run_logs 2 нет > /dev/null
case_check "БОЛЬНОЙ (е): монтировать не дали — «НЕ обнулены» с причиной, а не «обнулено 0»" "да нет" \
    "$(est 'grep -q "1\..*НЕ обнулены.*authorization denied" <<< "$OUT"') $(est 'grep -q "1\..*обнулено 0" <<< "$OUT"')"

if [ "$CASES_FAILED" = 0 ]; then
    echo "ПРОБА: ЗЕЛЁНАЯ ($CASES_PATHS путей)"; exit 0
fi
echo "ПРОБА: КРАСНАЯ ($CASES_FAILED из $CASES_PATHS)"; exit 1
