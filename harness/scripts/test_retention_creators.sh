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
#   (б2) дверь снимает теги сверх последних выпусков: пустой ключ — 3, 0 — ничего, повтор одного
#       sha — один выпуск, «был живым» и прошлый выпуск остаются (откат возможен); образ под
#       DOCKER_SWEEP_PROTECT цел по правилу уборщика docker, не назвал он защищённых — не снято ничего;
#   (д) гейт удержания судит раздел «создатели»: создатель и уборщик — файлы дерева, и
#       названное имя в файле есть; уборщика ищут и в частях точки входа;
#   (е) журнал снимка ворот в каталоге, который называет gates-snapshot.sh, попадает под
#       свою политику: его размер посчитан, хозяин есть;
#   (е) шаг 1 монтирует каталог docker, только если есть контейнер без предела журнала, и
#       подрезает только его журнал; чужие не трогает; монтировать не дали или docker
#       не ответил — сказано словами, а не «подрезано 0» и не «без предела нет»;
#   (ж) шаг 8в оставляет две новейшие ЦЕЛЫЕ копии перед обновлением; недоснятая, обрезанная
#       и копия из будущего в счёт не идут; чужие имена, файлы и ссылки целы; число негодно —
#       не снято ничего; недоснятая копия под именем копии не лежит.
#   (з) шаги 8г и 8д по умолчанию выключены и не удаляют ничего; включены — новейшие копии
#       настроек и всё моложе суток остаются, чужое имя цело, негодное число не снимает ничего.
#
# Боевое не трогается: демон идёт под заглушками docker и df на конфиге стенда,
# каталоги и журнал — во временном каталоге пробы.
#
#   bash scripts/test_retention_creators.sh      # 0 — зелёная, 1 — красная
set -uo pipefail
export LC_ALL=C.UTF-8

KOREN="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/.." && pwd)"
DISK="${HARNESS_DISK_CLEANUP:-$KOREN/harness/demons/disk-cleanup.sh}"
READER="${HARNESS_CHECK_RETENTION:-$KOREN/scripts/check-retention.py}"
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
        LOG_DIR=$2 BACKUP_DIR=$2/b DEPLOY_SHA=0a1b2c3d4e5f60718293a4b5c6d7e8f901234567 DEPLOY_LOG=$2/door.log
        name_release_tag
        snapshot_db() { :; }
        STACK_DB_DUMP_CMD=x BACKUP_DBS=""
        dump_before_migrations; echo "A:${DB_DUMPS[*]}"
        unset STACK_DB_DUMP_CMD; BACKUP_DBS="alfa=true" FAKE_BACKUP=$2/fake-backup.sh
        backup_script() { printf "%s\n" "$FAKE_BACKUP"; }
        printf "mkdir -p \"\$2\"; : > \"\$2/db-alfa.dump\"\n" > "$FAKE_BACKUP"
        dump_before_migrations; echo "B:${DB_DUMPS[*]}"' _ "$KOREN" "$T" 2>/dev/null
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
[ -n "$DOOR_TAG_MASK" ] && grep -qF -- "grep -xE '$DOOR_TAG_MASK'" "$KOREN/scripts/lib/door_stages_build.sh" && DOOR_SAME=да
case_check "(б): маска тегов выката в реестре — та, что у prune_release_tags двери (grep -xE)" "да" "$DOOR_SAME"
case_check "(б): маска тегов выката ловит тег, который ставит дверь (DEPLOY_SHA[0:12])" \
    "да" "$(est '[ -n "$DOOR_TAG_MASK" ] && printf "0a1b2c3d4e5f\n" | grep -qxE "$DOOR_TAG_MASK"')"

# ── (б2) сколько тегов выката оставляет дверь ──────────────────────────────
# Функция двери зовётся сама; docker — заглушка в PATH (её видит и docker-sweep.py): восемь
# тегов, снятые печатает. У образа тега 2 есть второе имя «keep-me».
DOOR_LIB="${HARNESS_DOOR_STAGES:-$KOREN/scripts/lib/door_stages.sh}"
mkdir -p "$T/door/bin"
cat > "$T/door/bin/docker" <<'SH'
#!/usr/bin/env bash
case "$1 $2 ${3:-}" in
    "image ls app") printf "%012d\n" 1 2 3 4 5 6 7 8; printf "latest\nprevious\n" ;;
    "image ls --no-trunc")
        [ -z "${IMAGES_FAIL:-}" ] || { echo "нет ответа docker" >&2; exit 1; }
        for n in 1 2 3 4 5 6 7 8; do printf '{"ID": "sha256:%d", "Repository": "app", "Tag": "%012d"}\n' "$n" "$n"; done
        printf '{"ID": "sha256:2", "Repository": "other", "Tag": "keep-me"}\n' ;;
    "image rm "*) printf "%s\n" "${3##*:}" >&3 ;;
    *) echo "заглушка docker: незнакомый вызов $*" >&2; exit 1 ;;
esac
SH
chmod +x "$T/door/bin/docker"
releases() { # номера выпусков по порядку → журнал итогов стенда
    : > "$T/door/deploy-results.jsonl"
    for n; do
        printf '{"data": {"итог": "выкачено", "тег": "t%s", "sha": "%012d"}}\n' "$n" "$n" >> "$T/door/deploy-results.jsonl"
    done
}
pruned() { # $1 = ключ, $2 = текущий выпуск, $3 = «был живым», $4 = DOCKER_SWEEP_PROTECT → номера снятых из тегов 1..8
    printf '{"тег": "t", "sha": "%012d"}\n' "$3" > "$T/door/live.json"
    PATH="$T/door/bin:$PATH" bash -c '
        source "$1"
        say() { printf "%s\n" "$*" > "$HARNESS_LOG_DIR/said"; }
        SCRIPT_DIR=$5 DOCKER_SWEEP_PROTECT=$6
        HARNESS_LOG_DIR=$2 DEPLOY_LIVE_FILE=$2/live.json STACK_IMAGES=app
        STACK_KEEP_RELEASE_TAGS=$3 IMAGE_SHA12=$(printf "%012d" "$4")
        prune_release_tags' _ "$DOOR_LIB" "$T/door" "$1" "$2" "$KOREN/scripts" "${4:-}" 3>&1 >/dev/null | sed 's/^0*//' | paste -sd' '
}
releases 1 2 3 4 5 6 7
case_check "БОЛЬНОЙ (б2): ключ пуст — остались текущий, три прошлых и «был живым»" "2 3 4" "$(pruned "" 8 1)"
case_check "(б2): ключ 0 — не снято ничего" "" "$(pruned 0 8 1)"
releases 5 6 7 7 7
case_check "БОЛЬНОЙ (б2): выпуск 7 выкачен трижды — прошлые 5 и 6 целы, откат возможен" "1 2 3 4" "$(pruned 3 8 7)"
releases 5 6 7
case_check "БОЛЬНОЙ (б2): тег 3 под DOCKER_SWEEP_PROTECT цел" "1 2 4" "$(pruned 3 8 7 "^app:0+3$")"
case_check "БОЛЬНОЙ (б2): под защитой второе имя образа — его тег 2 цел" "1 3 4" "$(pruned 3 8 7 "keep-me")"
case_check "БОЛЬНОЙ (б2): негодная регулярка защиты — не снято ничего" "" "$(pruned 3 8 7 "[")"
case_check "(б2): негодная регулярка названа с ключом" "да" "$(est 'grep -q "DOCKER_SWEEP_PROTECT.*теги не тронуты" "$T/door/said"')"
case_check "БОЛЬНОЙ (б2): docker не назвал образы под защитой — не снято ничего" "" "$(IMAGES_FAIL=1 pruned 3 8 7 "keep-me")"
releases 6 7 8
case_check "(б2): текущий выпуск в счёт прошлых не идёт" "1 2 3 4 5" "$(pruned 2 8 7)"
releases
case_check "(б2): журнал итогов пуст — не снято ничего" "" "$(pruned "" 8 1)"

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
STACK_KEEP_RELEASE_TAGS="0"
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
removed_tags() { printf '%s\n' "$OUT" | sed -n 's/.*\[пробный запуск\] .*docker[^ ]* rmi //p' | sort | tr '\n' ' '; }
run_disk "$REGISTRY"
case_check "БОЛЬНОЙ (в): шаг 4 снял бы 2 старых датированных тега, свежие 2, :sha12 и :latest не тронуты" \
    "app/web:20261101_1200_aaa1 app/web:20261102_1200_aaa2 " "$(removed_tags)"
case_check "БОЛЬНОЙ (в): теги :sha12 названы — их снимает дверь, а STACK_KEEP_RELEASE_TAGS=0" \
    "да" "$(est 'printf "%s" "$OUT" | grep -q "STACK_KEEP_RELEASE_TAGS=0"')"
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
# $1 = поле, $2 = значение: живой реестр, где у первой записи поле подменено → код и вывод гейта
judge_field() {
    python3 - "$REGISTRY" "$T/podmena.yaml" "$1" "$2" <<'PY'
import sys, yaml
data = yaml.safe_load(open(sys.argv[1], encoding="utf-8"))
data["создатели"][0][sys.argv[3]] = sys.argv[4]
open(sys.argv[2], "w", encoding="utf-8").write(yaml.safe_dump(data, allow_unicode=True))
PY
    timeout 30 python3 "$READER" --создатели --данные "$T/podmena.yaml" 2>&1; echo "код $?"
}
MOVED=$(judge_field создатель "scripts/lib/door_checks.sh: dchk_stand_up (сеть)")
case_check "БОЛЬНОЙ (д): функция создателя уехала в часть → красный, часть названа" "да" \
    "$(est 'grep -q "dchk_stand_up.*door_checks_stand\.sh" <<< "$MOVED" && grep -qx "код 1" <<< "$MOVED"')"
CALLED=$(judge_field создатель "scripts/lib/door_checks_run.sh: dchk_stand_up")
case_check "БОЛЬНОЙ (д): файл функцию только зовёт, а не держит → красный" "код 1" "$(tail -n 1 <<< "$CALLED")"
case_check "(д): уборщик назван точкой входа, функция в её части — код 0" "код 0" \
    "$(judge_field уборщик "scripts/lib/door_stages.sh: prune_release_tags" | tail -n 1)"
GONE=$(judge_field уборщик "scripts/lib/door_stages.sh: net_takoj_funkcii")
case_check "БОЛЬНОЙ (д): функции уборщика нет ни в точке входа, ни в частях → красный" "код 1" "$(tail -n 1 <<< "$GONE")"
# Потеря записи оставляет артефакт без уборщика. Новая запись законна: сверяется, что не пропала ни одна.
LOST=$(python3 - "$REGISTRY" <<'PY'
import sys, yaml
known = """временные-каталоги-проб дамп-выката-одной-командой дампы-выката журнал-потерь клоны-помощников
копии-перед-обновлением копии-проверок-выката папки-выпусков сети-пробы-проверок-выката сети-пробы-среды
сети-проверок-выката сети-типовой-копии стенды-границ-ворот стенды-снимков-ворот стенды-сторожа-команд
стенды-уборки-tmp теги-выката теги-отката-продукта""".split()
present = {c.get("имя") for c in yaml.safe_load(open(sys.argv[1], encoding="utf-8")).get("создатели") or []}
print("пропали: " + " ".join(sorted(set(known) - present)))
PY
)
case_check "БОЛЬНОЙ (д): из реестра не пропал ни один известный создатель" "пропали: " "$LOST"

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
# Заглушка docker: контейнеры — строки «id имя предел проект», `run` исполняет переданный сценарий
# на каталоге стенда вместо /c, PROBA_MOUNT=нет — монтировать не дали, =мёртв — docker молчит,
# =info или =inspect — отказал только этот вопрос.
mkdir -p "$T/bin-logs"
cat > "$T/bin-logs/docker" <<'SH'
#!/usr/bin/env bash
[ "$PROBA_MOUNT" != мёртв ] || { echo "Cannot connect to the Docker daemon" >&2; exit 1; }
[ "$PROBA_MOUNT" != "${1:-}" ] || exit 1
case "${1:-}" in
    info) echo "$PROBA_ROOT" ;;
    ps) cut -d' ' -f1 "$PROBA_CONTAINERS" ;;
    inspect) awk '$3 == "-" {print $1, $2, $4}' "$PROBA_CONTAINERS" ;;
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
make_logs() { # $@ = строки «id имя предел проект»; у каждого журнал 3 МБ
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
          PROBA_MOUNT="$2" DOCKER_SWEEP_OWN="$SHOP_OWN" PROBA_IMAGES=/dev/null bash "$DISK" ${3:+"$3"} 2>&1)
    find "$T/docker-root" -name '*-json.log' -printf '%f:%s ' | tr ' ' '\n' | sort | grep . \
        | sed 's/-json.log//; s/3145728/цел/' | tr '\n' ' '
    echo "монтирований $(grep -c '^run ' "$T/runs")"
}
echo 'LOG_TRUNCATE_MB="2"' >> "$T/harness.conf"
echo 'PRODUCT_DIR="shop"' >> "$T/install.conf"
SHOP_OWN='^shop$'
make_logs "aaa web 10m shop" "bbb baza 5m shop"
case_check "БОЛЬНОЙ (е): у всех контейнеров предел — каталог docker не монтируется вовсе" \
    "aaa:цел bbb:цел монтирований 0" "$(run_logs 2 да)"
make_logs "aaa web 10m shop" "ccc staryj - shop"
case_check "БОЛЬНОЙ И-1 (е): подрезан только журнал контейнера без предела" \
    "aaa:цел ccc:0 монтирований 1" "$(run_logs 2 да)"
case_check "(е): контейнер без предела назван" "да" "$(run_logs 2 да >/dev/null; est 'grep -q "1\..*staryj" <<< "$OUT"')"
make_logs "ccc staryj - shop"
seq -f '{"log":"строка %07g","stream":"stdout"}' 60000 > "$T/docker-root/containers/ccc/ccc-json.log"
run_logs 2 да > /dev/null
TRIMMED="$T/docker-root/containers/ccc/ccc-json.log"
case_check "БОЛЬНОЙ (е): у своего журнала остаётся хвост до 1 МБ целыми строками, последняя на месте" "да да да" \
    "$(est '[ "$(stat -c %s "$TRIMMED")" -le 1048576 ] && [ "$(stat -c %s "$TRIMMED")" -gt 1000000 ]') $(est '[[ "$(head -1 "$TRIMMED")" == "{"*"}" ]]') $(est '[[ "$(tail -1 "$TRIMMED")" == *"строка 0060000"* ]]')"
# Docker дописывает журнал и во время подрезки: возврат хвоста кусками рвал бы его строки.
TORN=0
for _ in 1 2 3 4 5 6; do
    make_logs "ccc staryj - shop"
    seq -f '{"log":"строка %07g","stream":"stdout"}' 60000 > "$TRIMMED"
    python3 -c '
import os, sys
fd = os.open(sys.argv[1], os.O_WRONLY | os.O_APPEND)
while True:
    os.write(fd, b"{\"log\":\"live\"}\n")' "$TRIMMED" & WRITER=$!
    run_logs 2 да > /dev/null
    kill "$WRITER"; wait "$WRITER" 2>/dev/null
    TORN=$((TORN + $(grep -avcE '^\{"log":"(live"|строка [0-9]{7}","stream":"stdout")\}$' "$TRIMMED")))
done
case_check "БОЛЬНОЙ (е): docker пишет в журнал во время подрезки — рваных строк нет" "0" "$TORN"
# То же без гонки: чтение застало строку недописанной, остаток лёг до обнуления и стёрт им.
# Писатель — подставной truncate; следующая строка docker не должна склеиться с обрывком.
cat > "$T/bin-logs/truncate" <<'SH'
#!/usr/bin/env bash
printf '":"live"}\n' >> "${!#}"
exec /usr/bin/truncate "$@"
SH
chmod +x "$T/bin-logs/truncate"
make_logs "ccc staryj - shop"
{ seq -f '{"log":"строка %07g","stream":"stdout"}' 60000; printf '{"log'; } > "$TRIMMED"
run_logs 2 да > /dev/null
echo '{"log":"live"}' >> "$TRIMMED"
rm "$T/bin-logs/truncate"
case_check "БОЛЬНОЙ (е): строка застигнута недописанной — обрывка в журнале нет, целые на месте" \
    '0 {"log":"строка 0060000","stream":"stdout"} {"log":"live"}' \
    "$(grep -avcE '^\{"log":"(live"|строка [0-9]{7}","stream":"stdout")\}$' "$TRIMMED") $(tail -2 "$TRIMMED" | paste -sd' ')"
make_logs "ccc staryj - shop" "ddd sosed - chuzhoj"
case_check "БОЛЬНОЙ И-1 (е): журнал чужого контейнера без предела цел" \
    "ccc:0 ddd:цел монтирований 1" "$(run_logs 2 да)"
make_logs "ccc staryj - shop" "eee shop-stand-api - shop-stand" "ddd workshop-api - workshop"
case_check "(е): DOCKER_SWEEP_OWN пуст — свои по имени продукта, чужой с похожим именем цел" \
    "ccc:0 ddd:цел eee:0 монтирований 1" "$(SHOP_OWN="" run_logs 2 да)"
make_logs "ddd sosed - chuzhoj"
case_check "(е): без предела только чужой — каталог docker не монтируется" "ddd:цел монтирований 0" "$(run_logs 2 да)"
run_logs 2 да > /dev/null
case_check "БОЛЬНОЙ (е): чужой журнал крупнее порога назван именем и размером" "да" \
    "$(est 'grep -q "1\..*чужой журнал sosed — 3 МБ" <<< "$OUT"')"
run_logs 20 да > /dev/null
case_check "(е): чужой журнал мельче порога не назван" "нет" "$(est 'grep -q "чужой журнал" <<< "$OUT"')"
rm "$T/docker-root/containers/ddd/ddd-json.log"
run_logs 2 да > /dev/null
case_check "(е): размер чужих не узнать — так и сказано" "да" "$(est 'grep -q "размер чужих журналов не узнать" <<< "$OUT"')"
run_logs 2 да > /dev/null
case_check "(е): число пропущенных чужих названо" "да" "$(est 'grep -q "1\..*чужих без предела 1 " <<< "$OUT"')"
make_logs "ccc staryj - shop"
run_logs 2 мёртв > /dev/null
case_check "БОЛЬНОЙ (е): docker не ответил — «НЕ проверены» с причиной, а не «без предела нет»" "да нет" \
    "$(est 'grep -q "1\..*НЕ проверены.*Cannot connect" <<< "$OUT"') $(est 'grep -q "1\..*без предела нет" <<< "$OUT"')"
run_logs 2 inspect > /dev/null
case_check "БОЛЬНОЙ (е): docker не описал контейнеры — «НЕ проверены», а не «без предела нет»" "да нет" \
    "$(est 'grep -q "1\..*НЕ проверены" <<< "$OUT"') $(est 'grep -q "1\..*без предела нет" <<< "$OUT"')"
case_check "БОЛЬНОЙ (е): docker не назвал свой каталог — место не угадывается, монтирования нет" \
    "ccc:цел монтирований 0" "$(run_logs 2 info)"
make_logs "ccc staryj - shop"
case_check "(е): журнал мельче порога цел" "ccc:цел монтирований 1" "$(run_logs 20 да)"
make_logs "ccc staryj - shop"
case_check "(е): сухой ход каталог не монтирует" "ccc:цел монтирований 0" "$(run_logs 2 да --dry-run)"
make_logs "ccc staryj - shop"
case_check "(е): LOG_TRUNCATE_MB=0 — подрезка выключена, монтирования нет" "ccc:цел монтирований 0" "$(run_logs 0 да)"
make_logs "ccc staryj - shop"
run_logs 2 нет > /dev/null
case_check "БОЛЬНОЙ (е): монтировать не дали — «НЕ подрезаны» с причиной, а не «подрезано 0»" "да нет" \
    "$(est 'grep -q "1\..*НЕ подрезаны.*authorization denied" <<< "$OUT"') $(est 'grep -q "1\..*подрезано 0" <<< "$OUT"')"

# ── (з) копии настроек перед правкой ────────────────────────────────────────
cp "$REGISTRY" "$T/proj/harness/config/retention.yaml"
CONF_COPIES="$T/log/панель-копии"
conf_left() { # $1 = сколько держать, $2… = доводы демона → оставшиеся имена
    local keep=$1; shift
    OUT=$(env -i PATH="$T/bin-df:$T/bin:/usr/local/bin:/usr/bin:/bin" HOME="$T/root" LC_ALL=C.UTF-8 \
          HARNESS_HOME="$T/root" HARNESS_INSTALL_CONF="$T/install.conf" HARNESS_CONF="$T/harness.conf" \
          CONF_COPIES_KEEP="$keep" PROBA_IMAGES="$T/images.txt" bash "$DISK" "$@" 2>&1)
    find "$CONF_COPIES" -mindepth 1 -maxdepth 1 -printf '%f\n' | LC_ALL=C sort | tr '\n' ' '
}
make_conf_copies() {
    rm -rf "${CONF_COPIES:?}"; mkdir -p "$CONF_COPIES"
    local name
    for name in "$@"; do echo x > "$CONF_COPIES/$name"; done
}
sorted_names() { printf '%s\n' "$@" | LC_ALL=C sort | tr '\n' ' '; }
FRESH_COPY="harness.conf.$(date +%Y%m%d-%H%M%S)"
touch "$T/log/stop-reminder.new.seen" "$T/log/stop-reminder.old.seen"
touch -d '20 days ago' "$T/log/stop-reminder.old.seen"
CONF_ALL=(harness.conf.20260101-000001 harness.conf.20260101-000002 harness.conf.20260101-000003
    models.yaml.20250101-000001 harness.conf.руками harness.conf.20260101-000001-владелец)
make_conf_copies "${CONF_ALL[@]}"
case_check "(з): сухой ход копий настроек не снимает" "$(sorted_names "${CONF_ALL[@]}")" "$(conf_left 2 --dry-run)"
case_check "БОЛЬНОЙ (з): лишняя по счёту ушла; чужое имя и редкий файл целы" \
    "$(sorted_names "${CONF_ALL[@]:1}")" "$(conf_left 2)"
marks_left() { find "$T/log" -maxdepth 1 -name 'stop-reminder*' -printf '%f\n' | LC_ALL=C sort | tr '\n' ' '; }
case_check "БОЛЬНОЙ И-1 (з): срок меток в реестре пакета 0 — старая метка цела" \
    "stop-reminder.new.seen stop-reminder.old.seen " "$(marks_left)"
sed -i '/маска: "stop-reminder/,/срок_дней/s/срок_дней: 0/срок_дней: 14/' "$T/proj/harness/config/retention.yaml"
conf_left 2 > /dev/null
case_check "(з): срок включён — метка старше него ушла, свежая цела" "stop-reminder.new.seen " "$(marks_left)"
make_conf_copies harness.conf.20260101-000001 "$FRESH_COPY" "harness.conf.$(date -d '-1 hour' +%Y%m%d-%H%M%S)"
case_check "(з): моложе суток остаётся и сверх числа" "2" "$(conf_left 1 | wc -w)"
make_conf_copies "${CONF_ALL[@]}"
case_check "БОЛЬНОЙ И-1 (з): в образце настроек уборка копий выключена" "0" \
    "$(sed -n 's/^CONF_COPIES_KEEP=//p' "$KOREN/harness/config/harness.conf")"
for BAD_KEEP in "" 0 много; do
    case_check "БОЛЬНОЙ И-1 (з): CONF_COPIES_KEEP=«$BAD_KEEP» — не снято ничего" \
        "$(sorted_names "${CONF_ALL[@]}")" "$(conf_left "$BAD_KEEP")"
done

# ── (ж) копии перед обновлением ────────────────────────────────────────────
# Имя даёт сам создатель; mtime копии — от исходного каталога (copytree), поэтому свежая
# копия стенда нарочно со старым mtime.
CREATED=$(env -i PATH="/usr/local/bin:/usr/bin:/bin" HOME="$T/root" LC_ALL=C.UTF-8 \
          HARNESS_HOME="$T/root" HARNESS_INSTALL_CONF="$T/install.conf" HARNESS_CONF="$T/harness.conf" \
          timeout 60 python3 - "$KOREN/scripts" "$T/sozdatel" <<'PY' 2>&1 | tail -1
import sys
from pathlib import Path
sys.path[:0] = [sys.argv[1], sys.argv[1] + "/lib"]
import update
yard = Path(sys.argv[2])
(yard / "src").mkdir(parents=True)
(yard / "src/VERSION").write_text("1")
update.каталог_копий = lambda: yard / "b"
print(update._снять_копию(yard / "src"))
PY
)
# Диск кончился посреди копии: часть файлов уже легла.
BROKEN=$(env -i PATH="/usr/local/bin:/usr/bin:/bin" HOME="$T/root" LC_ALL=C.UTF-8 \
         HARNESS_HOME="$T/root" HARNESS_INSTALL_CONF="$T/install.conf" HARNESS_CONF="$T/harness.conf" \
         timeout 60 python3 - "$KOREN/scripts" "$T/obryv" <<'PY' 2>&1 | tail -1
import os, shutil, sys
from pathlib import Path
sys.path[:0] = [sys.argv[1], sys.argv[1] + "/lib"]
import update
yard = Path(sys.argv[2])
(yard / "src").mkdir(parents=True)
update.каталог_копий = lambda: yard / "b"
seen = []
def no_space(source, target, **_):
    Path(target).mkdir(parents=True)
    (Path(target) / "half").write_text("x")
    seen.extend(os.listdir(yard / "b"))
    raise OSError(28, "No space left on device")
shutil.copytree = no_space
print(update._снять_копию(yard / "src"), all(n.endswith(".part") for n in seen), len(seen), os.listdir(yard / "b"))
PY
)
case_check "БОЛЬНОЙ И-1 (ж): сбой посреди копии — копии нет, обрывок именем копии не назван и убран" "None True 1 []" "$BROKEN"
case_check "(ж): имя, которое даёт сам создатель копии, подходит под строку реестра шага 8в" \
    "да" "$(fits_cleaner "$CREATED" "harness/demons/disk-cleanup.sh: шаг 8в" "$T/sozdatel/b")"

days_ago() { date -d "-$1 days" +%Y%m%d-%H%M%S; }
SEALER="$KOREN/scripts/lib/copy_seal.py"
COPIES="$T/kopii"
A="обновление-$(days_ago 1)" B="обновление-$(days_ago 5)" C="обновление-$(days_ago 6)" D="обновление-$(days_ago 40)"
FUTURE="обновление-$(date -d '+400 days' +%Y%m%d-%H%M%S)"
case_check "(ж): копия, снятая самим создателем, — с печатью" "да" "$(est '[ -s "$CREATED/.copy-seal" ]')"
make_copies() { # $@ = имена каталогов; «имя!» — без печати
    rm -rf "${COPIES:?}"; mkdir -p "$COPIES" "$T/chuzhoe"
    local name
    for name in "$@"; do
        mkdir -p "$COPIES/${name%!}"; echo x > "$COPIES/${name%!}/f"
        [[ "$name" == *! ]] || python3 "$SEALER" seal "$COPIES/$name"
    done
    echo x > "$T/chuzhoe/f"
}
run_copies() { # $1 = сколько держать, $2… = доводы демона → что осталось в каталоге копий
    local keep=$1; shift
    OUT=$(env -i PATH="$T/bin-df:$T/bin:/usr/local/bin:/usr/bin:/bin" HOME="$T/root" LC_ALL=C.UTF-8 \
          HARNESS_HOME="$T/root" HARNESS_INSTALL_CONF="$T/install.conf" HARNESS_CONF="$T/harness.conf" \
          BACKUP_DIR="$COPIES" BACKUP_UPDATE_KEEP="$keep" PROBA_IMAGES="$T/images.txt" bash "$DISK" "$@" 2>&1)
    find "$COPIES" -mindepth 1 -maxdepth 1 -printf '%f\n' | sort | tr '\n' ' '
}
cp "$REGISTRY" "$T/proj/harness/config/retention.yaml"
listed() { printf '%s\n' "$@" | sort | tr '\n' ' '; }
make_copies "$A" "$B" "$C" "$D"
case_check "(ж): сухой ход называет две лишние и не снимает ничего" "$(listed "$A" "$B" "$C" "$D")да" \
    "$(run_copies 2 --dry-run)$(run_copies 2 --dry-run >/dev/null; est '[ "$(grep -c "8в.*убрал бы обновление-" <<< "$OUT")" = 2 ]')"
OTHERS=(обновление-руками обновление-20200101 2020-01-01_0400 перед-выкатом-deploy-20200101-000000)
make_copies "$A" "$B" "$C" "$D!" "${OTHERS[@]}"
touch -d '2020-01-01' "$COPIES/$A" "$COPIES/$B"
echo x > "$COPIES/обновление-20200102-000000"
ln -s "$T/chuzhoe" "$COPIES/обновление-20200103-000000"
case_check "БОЛЬНОЙ И-1 (ж): остались две новейшие целые; чужие имена, файл и ссылка целы" \
    "$(listed "$A" "$B" "${OTHERS[@]}" обновление-20200102-000000 обновление-20200103-000000)" "$(run_copies 2)"
case_check "(ж): то, на что вела ссылка, цело" "да" "$(est '[ -s "$T/chuzhoe/f" ]')"
make_copies "$A!" "$B" "$C" "$D"
case_check "БОЛЬНОЙ И-1 (ж): недоснятая новейшая не в счёт — две целые остались" "$(listed "$A" "$B" "$C")" "$(run_copies 2)"
make_copies "$A" "$B" "$C"; : > "$COPIES/$A/f"
case_check "БОЛЬНОЙ И-1 (ж): файл новейшей обрезан после печати — она не в счёт" "$(listed "$A" "$B" "$C")" "$(run_copies 2)"
make_copies "$A!" "$B" "$C"; : > "$COPIES/$A/f"; python3 "$SEALER" seal "$COPIES/$A"
case_check "БОЛЬНОЙ И-1 (ж): новейшая пуста, хоть и с печатью, — она не в счёт" "$(listed "$A" "$B" "$C")" "$(run_copies 2)"
make_copies "$A!" "$B!" "$C!" "$D"
case_check "БОЛЬНОЙ И-1 (ж): единственная целая старше всех недоснятых — остаётся" "$(listed "$A" "$B" "$C" "$D")" "$(run_copies 2)"
make_copies "$FUTURE" "$A" "$B"
case_check "БОЛЬНОЙ И-1 (ж): копия с датой из будущего права снять не даёт и сама цела" "$(listed "$FUTURE" "$A" "$B")" "$(run_copies 2)"
mkdir -p "$T/log/locks"
interrupted() { printf '{"не закончена": true, "копия": "%s"}' "$COPIES/$1" > "$COPIES/раскладка/x.не-закончена.json"; }
make_copies "$A" "$B" "$C" "$D"; mkdir "$COPIES/раскладка"; interrupted "$D"
case_check "БОЛЬНОЙ И-1 (ж): копию незаконченного обновления не снять, сколько бы новых ни было" \
    "$(listed "$A" "$B" "$D" раскладка)" "$(run_copies 2)"
make_copies "$A" "$B" "$C"; mkdir "$COPIES/раскладка"; echo '{обрыв' > "$COPIES/раскладка/x.не-закончена.json"
case_check "БОЛЬНОЙ И-1 (ж): запись обновления не читается — не снято ничего" "$(listed "$A" "$B" "$C" раскладка)" "$(run_copies 2)"
old_part() { mkdir "$COPIES/$B.part"; touch -d "2 hours ago" "$COPIES/$B.part"; }
make_copies "$A"; old_part
exec 8>>"$T/log/locks/update.lock"; flock 8
case_check "БОЛЬНОЙ И-1 (ж): обновление идёт — его недоснятая копия цела" "$(listed "$A" "$B.part")" "$(run_copies 2)"
exec 8>&-
case_check "(ж): обновление не идёт — брошенный обрывок убран" "$(listed "$A")" "$(run_copies 2)"
make_copies "$A"; mkdir "$COPIES/$B.part"
case_check "БОЛЬНОЙ И-1 (ж): обрывок, который пишут сейчас, цел и без замка" "$(listed "$A" "$B.part")" "$(run_copies 2)"
make_copies; old_part
case_check "(ж): готовой копии нет — обрывок остаётся" "$(listed "$B.part")" "$(run_copies 2)"
for BAD_KEEP in 0 1 x -5 99999999999999; do
    make_copies "$A" "$B" "$C" "$D"
    case_check "БОЛЬНОЙ И-1 (ж): BACKUP_UPDATE_KEEP=«$BAD_KEEP» — не снято ничего, следующие шаги прошли" \
        "$(listed "$A" "$B" "$C" "$D")да" "$(run_copies "$BAD_KEEP")$(run_copies "$BAD_KEEP" >/dev/null; est 'grep -q "10б\. " <<< "$OUT"')"
done

if [ "$CASES_FAILED" = 0 ]; then
    echo "ПРОБА: ЗЕЛЁНАЯ ($CASES_PATHS путей)"; exit 0
fi
echo "ПРОБА: КРАСНАЯ ($CASES_FAILED из $CASES_PATHS)"; exit 1
