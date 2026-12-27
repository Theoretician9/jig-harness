#!/usr/bin/env bash
# Раскладчик харнеса на сервер. Откуда взят: написан для этого пакета (этап 3 плана №1).
# Что делает: копирует каталог harness/ в $PROJECT_DIR по конвенциям путей пакета:
#   hooks/   -> $PROJECT_DIR/scripts/hooks/   (объявление: .claude/settings.json репо)
#   scripts/ -> $PROJECT_DIR/scripts/
#   demons/  -> $PROJECT_DIR/harness/demons/   (их ждёт crontab из 01-SPEC-УСТАНОВКА §9)
#   config/harness.conf -> /etc/harness/harness.conf (если ещё нет — не затирает живой)
#   CLAUDE.md, STATE.md, память/, dev-map.yaml, шаблоны-задач/, skills/ -> $PROJECT_DIR/
#   self/core.json -> $PROJECT_DIR/harness/self/ (всегда); self/instance.yaml — только если у цели его нет
# Идемпотентен: повторный запуск обновляет код, НЕ трогает живые данные
# (STATE.md, память/, dev-map.yaml копируются только если их ещё нет — они живут у агента).
# Чем проверяется: --selftest раскладывает во временный каталог и сверяет дерево.
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

# Этапы раскладки и случаи самотеста — частями, scripts/lib/layout_*.sh; здесь — порядок хода, стенд самотеста,
# доводы, замок, права и дверь. Код 3 обновлятор понимает как «не начата»: прежнюю версию поверх не кладёт.
# shellcheck source=scripts/lib/layout_parts.sh
if ! source "$HERE/scripts/lib/layout_parts.sh" || ! layout_parts_load "$HERE"; then
  echo "РАСКЛАДКА НЕ НАЧАТА: пакет неполный — часть раскладчика ${LAYOUT_PART_BROKEN:-$HERE/scripts/lib/layout_parts.sh} не прочиталась; доставьте пакет заново" >&2
  exit 3
fi

CONF="${HARNESS_INSTALL_CONF:-/etc/harness/install.conf}"

# Файлы пакета, которых раскладка сознательно не кладёт «по имени» в одноимённый
# каталог проекта. Единственный список: и копирование (config/, hooks/), и
# проверка раскладки --selftest читают его, а не маски расширений — маска
# молча теряла файлы нового типа (process-library.json, *.jsonl в hooks/).
LAYOUT_NOT_LAID=(
  config/harness.conf         # кладётся отдельной строкой ниже: образец затирает прежний
  config/logrotate-harness    # его место — /etc/harness, не проект
  hooks/project-settings.json # кладётся как .claude/settings.json
)
not_laid() {  # $1=путь относительно пакета → 0, если в списке исключений
  local x
  for x in "${LAYOUT_NOT_LAID[@]}"; do [[ "$x" == "$1" ]] && return 0; done
  return 1
}

if [[ "${1:-}" == "--selftest" ]]; then
  T=$(mktemp -d -t proba-razlozhit-XXXXXX)
  # Стенд весит гигабайты: обрыв по timeout (SIGTERM) или любой ранний exit не смеет его
  # оставлять. TERM/INT переводим в exit, иначе bash умрёт, не дойдя до EXIT-ловушки.
  # timeout шлёт TERM дважды (ребёнку и группе): второй сигнал в разгар уборки прервал бы
  # её на полпути, поэтому уборка сначала глушит TERM/INT.
  # chmod: стенд содержит каталоги без права записи, rm без него отказывает.
  trap 'trap "" TERM INT; ! declare -F parts_stop >/dev/null || parts_stop; trap "" TERM INT; chmod -R u+w "$T" ${OUTSIDE:+"$OUTSIDE"} 2>/dev/null || true; rm -rf "$T" ${OUTSIDE:+"$OUTSIDE"}' EXIT
  trap 'trap "" TERM INT; exit 143' TERM INT
  # временный конфиг — больной случай: раскладка не должна требовать sudo и сети
  cat > "$T/install.conf" <<EOF
PROJECT_DIR="$T/proj"
PROJECT_NAME="стенд"
AGENT_USER="$(id -un)"
LOG_DIR="$T/log"
HEARTBEAT_DIR="$T/hb"
EOF
  # Стенд harness.conf: образец пакета, где каталог копий — внутри $T. Без него
  # вложенный вызов читал бы живой /etc/harness/harness.conf, и архив
  # самотеста лёг бы в живой каталог копий (R2-02). Строка ключа ровно одна:
  # иначе неясно, какую из них подменили.
  make_stand_conf() {  # $1=файл стенда, $2=значение BACKUP_DIR или --no-key
    local sample="$HERE/config/harness.conf" lines
    if [[ "$2" == --no-key ]]; then
      grep -v '^BACKUP_DIR=' "$sample" > "$1" || true
      return 0
    fi
    lines=$(grep -c '^BACKUP_DIR=' "$sample" || true)
    [[ "$lines" == 1 ]] || { echo "SELFTEST: стенд harness.conf не собран (строк BACKUP_DIR в образце: $lines)"; exit 1; }
    sed "s|^BACKUP_DIR=.*|BACKUP_DIR=\"$2\"|" "$sample" > "$1"
  }
  make_stand_conf "$T/harness.conf" "$T/копии"
  # Ключи стенда — только из его файлов. Окружение старше конфига (scripts/lib/config.sh):
  # ключ, унаследованный от вызывающего, уводит мимо стенда и вложенную раскладку, и скрипты
  # стенда. Улика — замок 6г 15.11.2026: с PROJECT_DIR самопроверки копии в окружении
  # раскладка стенда легла в проект копии и затёрла её запись в process-library.json.
  # Перечень — те же строки КЛЮЧ=, что читает загрузчик: список по имени забыл бы новый ключ.
  # shellcheck disable=SC2046
  unset $(sed -n 's/^[[:space:]]*\([A-Z][A-Z0-9_]*\)=.*/\1/p' "$T/install.conf" "$T/harness.conf" | sort -u)
  # Места, которых файлы стенда не называют (STATE_DIR и секреты), загрузчик выводит от корня
  # установки. Корень тоже свой: без него стенд шёл в /etc/harness/state — агенту отказ, а root
  # завёл бы там каталог на живой машине.
  export HARNESS_HOME="$T/дом"
  unset STATE_DIR PANEL_STATE_DIR SECRETS_DIR
  # bash "$0", не "$0": после scp с Windows exec-бита может не быть,
  # и прямой перезапуск падал бы «Permission denied».
  # HARNESS_SELFTEST=1 — селфтест НИКОГДА не трогает /etc (П-11): без флага
  # прогон под root на машине без /etc/harness/harness.conf клал туда боевой
  # конфиг прямо из теста. Доказательство — ls /etc/harness до/после селфтеста.
  # Каждый вложенный вызов идёт ЗДЕСЬ: BACKUP_DIR=, LOG_DIR= и
  # LAYOUT_LOCK_WAIT_SEC= пустыми — окружение смены не перебивает каталог копий,
  # замки и ожидание стенда (пустое значит «не задано»). С LOG_DIR из окружения
  # стенд брал бы ЖИВОЙ <LOG_DIR>/locks: живой layout.lock и живой update.lock.
  # Слой библиотеки процессов — свой у стенда: образец harness.conf называет слой живой машины.
  run_stand() {  # $1=install.conf $2=harness.conf, дальше VAR=знач
    env HARNESS_SELFTEST=1 HARNESS_INSTALL_CONF="$1" HARNESS_CONF="$2" BACKUP_DIR= LOG_DIR= \
      LAYOUT_LOCK_WAIT_SEC= HARNESS_PROCESS_LIBRARY_LOCAL="$(dirname "$1")/слой-процессов.json" "${@:3}" bash "$0"
  }
  # Файл проекта — прежняя версия пакета: опись помнит ровно те байты, что на диске, и дверь
  # вправе его перекрыть. Без этого подмена после описи — правка копии, дверь её удерживает
  # (hold_copy_edits); удержание судит случай а2.
  as_previous_release() {  # $1=проект $2=путь; описи нет — перекрытию ничего не мешает
    [[ -f "$1/.layout-manifest" ]] || return 0
    python3 - "$1" "$2" <<'PY' || { echo "SELFTEST: в описи стенда нет строки $2 — прежняя версия не воспроизведена"; exit 1; }
import hashlib, sys
from pathlib import Path
project, rel = Path(sys.argv[1]), sys.argv[2]
data, manifest = (project / rel).read_bytes(), project / ".layout-manifest"
rows = manifest.read_text(encoding="utf-8").split("\n")
found = [i for i, row in enumerate(rows) if row.split("\t")[2:] == [rel]]
if len(found) != 1:
    sys.exit(1)
_, middle, path = rows[found[0]].split("\t")
rows[found[0]] = "\t".join((hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest(), middle, path))
manifest.write_text("\n".join(rows), encoding="utf-8")
PY
  }
  # Случаи идут частями рядом: каждый раскладывает свой стенд, подряд это 45 минут, а установщик
  # ждёт их на шаге 7-а. Часть — подоболочка: её вывод печатается в конце по порядку, её ok_flag —
  # в файле итога; нет итога — часть оборвалась, это красное. Переменные части наружу не выходят.
  # Байткод в пакете чистит каждая раскладка: рядом с копией пакета он ронял бы cp — не заводим его.
  export PYTHONDONTWRITEBYTECODE=1
  find "$HERE" -name '__pycache__' -type d -exec rm -rf {} + 2>/dev/null || true
  PARTS="${HARNESS_SELFTEST_PARTS:-$(nproc 2>/dev/null || echo 2)}"
  [[ "$PARTS" =~ ^[1-9][0-9]*$ ]] || PARTS=2
  PART_N=0; ok_flag=1
  mkdir -p "$T/parts"
  part_slot() {  # ждёт места и называет файл вывода следующей части
    while (( $(jobs -rp | wc -l) >= PARTS )); do wait -n || true; done
    PART_N=$((PART_N + 1)); PART_OUT="$T/parts/$(printf '%03d' "$PART_N")"
  }
  parts_stop() {  # обрыв: части не должны дописывать стенд, который убирает ловушка
    local pid
    for pid in $(jobs -p); do
      pkill -TERM -P "$pid" 2>/dev/null || true
      kill "$pid" 2>/dev/null || true
    done
    wait
  }
  part_end() { printf '%s\n' "$ok_flag" > "$PART_OUT.итог"; }
  parts_collect() {
    local n file verdict
    wait
    for ((n = 1; n <= PART_N; n++)); do
      file="$T/parts/$(printf '%03d' "$n")"
      cat "$file"
      verdict=$(cat "$file.итог" 2>/dev/null || echo нет)
      [[ "$verdict" == 1 ]] || ok_flag=0
      [[ "$verdict" != нет ]] || echo "  ПЛОХО часть $n самотеста оборвалась: $(tail -1 "$file")"
    done
  }
  layout_selftest_first

  layout_selftest_door

  layout_selftest_manifest

  layout_selftest_removal

  layout_selftest_rollback

  layout_selftest_history

  parts_collect

  # фв-ж) 1 — после остальных: он сравнивает времена отказа с точностью до секунды.
  # 1. Проба держит layout.lock сама → с ключом "2" раскладка ждёт ≥ 2 с и
  #   отказывает «идёт другая раскладка (ждал 2 с)», называет замок и pid
  #   держателя (решение ж); без строки ключа — отказ сразу, ключ назван. Проект
  #   и опись прежние. Ловит: замок не берётся; flock -w → -n (отказ < 2 с);
  #   умолчание-число без ключа; держатель не в строке маркера (update.py берёт
  #   только её, R1-09); свой дескриптор не закрыт до расспроса — назван и сам
  #   раскладчик (R1-10). Зелёным оставит: держатель назван по
  #   /proc/locks — у держателя-генератора (часть 5) там pid уже мёртвого flock.
  C=$(fb_stand fv-zh1 "$A1/proj"); P="$C/proj"; bad=(${A1_BAD[@]+"${A1_BAD[@]}"})
  collect < <(set_conf_key "$C/harness.conf" LAYOUT_REMOVE_MAX_PERCENT 100)
  collect < <(set_conf_key "$C/harness.conf" LAYOUT_LOCK_WAIT_SEC 2)
  lockf="$C/log/locks/layout.lock"
  probe_tool holder "$lockf" "$C/держу" "$C/отпусти" > "$C/держатель.out" 2>&1 & holder_job=$!
  if wait_file "$C/держу" 100; then
    hpid=$(cat "$C/держу")
    project_snapshot "$P" > "$C/до"
    t0=$(date +%s.%N); rc=0; out=$(run_pkg "$FB/B/harness" "$C" 2>&1) || rc=$?; waited=$(seconds_since "$t0")
    [[ $rc -eq 3 ]] || bad+=("ключ 2: код $rc (ждали 3)")
    awk -v w="$waited" 'BEGIN { exit !(w >= 2) }' || bad+=("ключ 2: отказ через $waited с (ждали ≥ 2)")
    collect < <(expect_texts "$out" "РАСКЛАДКА НЕ НАЧАТА: идёт другая раскладка (ждал 2 с" "$lockf")
    collect < <(holder_in_marker "$out" "$hpid")
    # «Сразу» судится против базы — тот же отказ с ключом 0 до и после: время до замка
    # (bash, config.sh, konf_zagruzit) растёт с нагрузкой машины, а абсолютный порог
    # мигал под прогоном ворот. Умолчание-число без ключа (≥ 1 с) база не прячет.
    # Один замер промахивается и против базы: всплеск нагрузки попадает в него, а не в неё. Умолчание-число
    # задержит каждый из трёх, всплеск — нет.
    for round in 1 2 3; do
      collect < <(set_conf_key "$C/harness.conf" LAYOUT_LOCK_WAIT_SEC 0)
      t0=$(date +%s.%N); rc=0; run_pkg "$FB/B/harness" "$C" > /dev/null 2>&1 || rc=$?; base=$(seconds_since "$t0")
      [[ $rc -eq 3 ]] || bad+=("база (ключ 0): код $rc (ждали 3)")
      collect < <(set_conf_key "$C/harness.conf" LAYOUT_LOCK_WAIT_SEC --drop)
      t0=$(date +%s.%N); rc=0; out=$(run_pkg "$FB/B/harness" "$C" 2>&1) || rc=$?; waited=$(seconds_since "$t0")
      [[ $rc -eq 3 ]] || bad+=("без ключа: код $rc (ждали 3)")
      echo "  замер фв-ж 1, раз $round: без ключа $waited с, база (ключ 0) $base с"
      awk -v w="$waited" -v b="$base" 'BEGIN { exit !(w - b < 1) }' && break
      [[ $round -lt 3 ]] || bad+=("без ключа: все три отказа дольше базы на 1 с и больше (последний $waited с при базе $base с)")
    done
    project_snapshot "$P" > "$C/после"
    collect < <(expect_texts "$out" "ключ LAYOUT_LOCK_WAIT_SEC не задан — без ожидания" "идёт другая раскладка")
    collect < <(snapshot_diff "$C/до" "$C/после")
  else
    bad+=("стенд: держатель layout.lock не встал за 10 с: $(tail -1 "$C/держатель.out" 2>/dev/null || true)")
  fi
  : > "$C/отпусти"; wait "$holder_job" || true
  case_result "фв-ж)" "1: layout.lock держит проба → ключ 2: ждал ≥ 2 с, код 3, в строке маркера держатель — он один; без ключа — сразу (против базы ключа 0), ключ назван; проект прежний" ${bad[@]+"${bad[@]}"}

  chmod -R u+w "$T" 2>/dev/null || true
  rm -rf "$T"
  [[ $ok_flag -eq 1 ]] && echo "SELFTEST: зелёный" || exit 1
  exit 0
fi

# Доводы раскладчика: снять отложенное порогом, откатить по журналу прямого
# прогона. Все отказы идут ДО замка и до чтения конфига: под set -u голый `$2`
# убил бы раскладчик кодом 1, а update.py откатывает по любому коду, кроме 3.
# Незнакомый довод тоже отказ: опечатка («--откатт») иначе молча дала бы
# обычную раскладку вместо отката.
LIFT_ARGS=()
ROLLBACK_ARGS=()
while (( $# )); do
  case "$1" in
    --снять-сверх-порога)
      if [[ -z "${2:-}" ]]; then
        echo "РАСКЛАДКА НЕ НАЧАТА: --снять-сверх-порога без причины" >&2
        exit 3
      fi
      LIFT_ARGS=(--lift-threshold "$2")
      shift 2 ;;
    --откат)
      if [[ -z "${2:-}" ]]; then
        echo "РАСКЛАДКА НЕ НАЧАТА: откат по журналу: довод --откат без пути" >&2
        exit 3
      fi
      ROLLBACK_ARGS=(--rollback-of "$2")
      shift 2 ;;
    *)
      echo "РАСКЛАДКА НЕ НАЧАТА: незнакомый довод: $1" >&2
      exit 3 ;;
  esac
done
# Порог снимает отложенное прямым прогоном; откат ничего не откладывает, и
# молча проигнорированный довод оставил бы владельца с мыслью, что он действует.
if (( ${#LIFT_ARGS[@]} && ${#ROLLBACK_ARGS[@]} )); then
  echo "РАСКЛАДКА НЕ НАЧАТА: довод --откат и --снять-сверх-порога несовместимы" >&2
  exit 3
fi

[[ -f "$CONF" ]] || { echo "нет конфига $CONF — сначала шаг 0 из 01-SPEC-УСТАНОВКА"; exit 1; }
# Окружение старше конфига — тем же загрузчиком, что и весь харнес. Здесь он
# берётся ИЗ ПАКЕТА: в проекте его ещё нет, раскладка сама его и кладёт.
INSTALL_CONF="$CONF"
# shellcheck disable=SC1091
source "$HERE/scripts/lib/config.sh"
konf_zagruzit
[[ -n "${PROJECT_DIR:-}" ]] || { echo "PROJECT_DIR пуст в $CONF"; exit 1; }

# ── замок раскладки — на ВЕСЬ прогон ────────────────────────────────────────
# Две раскладки разом читают одну опись и пишут один проект: вторая снимет то,
# что первая только что положила. Замок берётся ДО первого mkdir и держится
# дескриптором, который наследуют дверь и генераторы (BUILD-SKILLS.py и др.):
# если update.py убьёт bash по таймауту, а генератор ещё пишет, замок живёт,
# пока жив последний писатель. Поэтому без `flock -o` и без закрытия
# дескриптора для детей; отказ `exec` не глушится — причину ОС называет bash.
LOCK_DIR="$LOG_DIR/locks"
mkdir -p "$LOCK_DIR" || { echo "РАСКЛАДКА НЕ НАЧАТА: замок раскладки не открыт: $LOCK_DIR" >&2; exit 3; }
if ! exec {LAYOUT_LOCK_FD}>>"$LOCK_DIR/layout.lock"; then
  echo "РАСКЛАДКА НЕ НАЧАТА: замок раскладки не открыт: $LOCK_DIR/layout.lock" >&2
  exit 3
fi
LOCK_WAIT="${LAYOUT_LOCK_WAIT_SEC:-}"
if [[ "$LOCK_WAIT" =~ ^[0-9]+$ ]]; then
  LOCK_FLAGS=(-w "$LOCK_WAIT"); LOCK_WAITED="$LOCK_WAIT"
else
  LOCK_FLAGS=(-n); LOCK_WAITED=0
fi
if ! flock "${LOCK_FLAGS[@]}" "$LAYOUT_LOCK_FD"; then
  if [[ -z "$LOCK_WAIT" ]]; then
    echo "ключ LAYOUT_LOCK_WAIT_SEC не задан — без ожидания" >&2
  elif [[ ! "$LOCK_WAIT" =~ ^[0-9]+$ ]]; then
    echo "ключ LAYOUT_LOCK_WAIT_SEC не число: $LOCK_WAIT — без ожидания" >&2
  fi
  # Свой дескриптор закрыт до расспроса: иначе держателем назван был бы сам
  # раскладчик. pid берётся из /proc/*/fd, не из /proc/locks: там pid вышедшего
  # flock(1), а зависший генератор после убитого bash в списке не стоит вовсе.
  exec {LAYOUT_LOCK_FD}>&-
  # Держатель — в строке маркера: update.py отдаёт владельцу только её.
  HOLDER=$(python3 -B "$HERE/scripts/lib/layout_lock.py" --who-holds "$LOCK_DIR/layout.lock" 2>/dev/null) \
    || HOLDER="держатель не найден: расспрос замка не удался"
  echo "РАСКЛАДКА НЕ НАЧАТА: идёт другая раскладка (ждал $LOCK_WAITED с, $HOLDER): $LOCK_DIR/layout.lock" >&2
  exit 3
fi
# update.lock — замок обновления харнеса (update.py). Только чтение: пятого
# места записи раскладка не заводит. Держит предок — раскладка идёт, иначе нет.
python3 -B "$HERE/scripts/lib/layout_lock.py" --update-lock "$LOCK_DIR/update.lock" --layout-pid $$ \
  || exit $?

# Создание каталогов — не под set -e: их отказ это тот же отказ прав, и
# рассказать о нём должна проверка ниже, одним внятным сообщением, а не голое
# «mkdir: Permission denied» без подсказки, что делать.
mkdir -p "$PROJECT_DIR"/{scripts/hooks,harness/demons,.claude,docs/handover} 2>/dev/null || true

# ── права на запись — ДО первого копирования ────────────────────────────────
# Улика 11.08.2026: раскладка упала на cp посередине — часть каталогов
# принадлежала root после установки под sudo. Спас только set -e, но дерево
# осталось полуобновлённым: новые скрипты рядом со старыми, и никто не знает,
# какие из них какие. Полуобновлённое дерево хуже необновлённого, поэтому
# проверка идёт до первого cp: либо копируется всё, либо ни одного файла.
ближайший_существующий() { # каталог → он сам или ближайший существующий предок
  local d="$1"
  while [[ ! -d "$d" && "$d" != "/" ]]; do d=$(dirname "$d"); done
  printf '%s\n' "$d"
}
BLOCKED=()
for d in "$PROJECT_DIR" "$PROJECT_DIR/scripts" "$PROJECT_DIR/scripts/hooks" \
         "$PROJECT_DIR/harness" "$PROJECT_DIR/harness/demons" \
         "$PROJECT_DIR/.claude" "$PROJECT_DIR/docs/handover"; do
  # -w и -x оба: без бита x в каталог нельзя войти, и cp падает даже при -w.
  # Несозданный каталог — тот же отказ прав: mkdir выше уже пробовал.
  [[ -d "$d" && -w "$d" && -x "$d" ]] || BLOCKED+=("$(ближайший_существующий "$d")")
done
if (( ${#BLOCKED[@]} )); then
  # Каталоги схлопнулись до общих предков — чинить и показывать надо их.
  mapfile -t BLOCKED < <(printf '%s\n' "${BLOCKED[@]}" | sort -u)
  echo "РАСКЛАДКА НЕ НАЧАТА: нет права записи (ни один файл не скопирован)." >&2
  echo "Пользователь: $(id -un), каталоги:" >&2
  ls -ld "${BLOCKED[@]}" >&2
  echo >&2
  echo "Почините права и повторите — команда целиком:" >&2
  echo "  sudo chown -R $(id -un):$(id -gn) ${BLOCKED[*]}" >&2
  exit 3
fi
# ── свои записи библиотеки процессов — в слой установки ДО первой записи ────
# Пакетный process-library.json ложится поверх проектного; свои записи копии (нет ни
# в пакете, ни в прежней сборке из описи) уходят в слой установки (копия sample-35
# 14.11.2026 теряла их каждым обновлением). Слой не записан — отказ «не начата»:
# иначе своя запись пропала бы, и самопроверка откатила бы обновление «без записи:
# crontab» (копия sample-35 15.11.2026). Откат не отказывает: возврат прежней версии важнее.
if ! not_laid config/process-library.json; then
  prev_pkg=$(sed -n '2s/^# пакет \([0-9a-f]\{40\}\)$/\1/p' "$PROJECT_DIR/.layout-manifest" 2>/dev/null || true)
  baseline=-
  BASELINE_TMP=$(mktemp)
  if [[ -n "$prev_pkg" ]] && git -C "$HERE/.." show "$prev_pkg:harness/config/process-library.json" \
      > "$BASELINE_TMP" 2>/dev/null; then
    baseline="$BASELINE_TMP"
  fi
  carried_rc=0
  carried=$(python3 -B "$HERE/scripts/lib/process_library.py" carry-own \
      "$PROJECT_DIR/harness/config/process-library.json" "$HERE/config/process-library.json" "$baseline") \
    || carried_rc=$?
  rm -f "$BASELINE_TMP"
  if (( carried_rc )) && (( ${#ROLLBACK_ARGS[@]} == 0 )); then
    echo "РАСКЛАДКА НЕ НАЧАТА: ${carried:-перенос своих записей библиотеки процессов упал кодом $carried_rc (причина выше)}" >&2
    exit 3
  fi
  [[ -z "$carried" ]] || printf '%s\n' "$carried"
fi
# Раскладчик только СОБИРАЕТ план укладки; файлы в проект кладёт дверь
# (scripts/layout-door.py) одним вызовом: сначала предпроверка и копии
# перекрываемого, потом запись. Укладка файла прямо отсюда писала поверх чужого
# без копии, и «проект не тронут» при отказе было нечем доказать.
PLAN=$(mktemp)
MARKS=""
LIBTMP=$(mktemp -d)
# Обновление пишет и мимо двери: живые настройки сливаются до неё, CLAUDE.md, карточки и
# производные — после. Журнал отката обязан знать каждую запись (находка копии sample-35
# 14.11.2026: после отката остались дубль строки CLAUDE.md, ключ pipeline.yaml, новая
# карточка). Снимок дерева — до первой записи, разница — в тот же журнал тем же форматом
# строк: его читает откатчик любой версии (scripts/lib/layout_after.py).
AFTER_SNAP=""
record_after_door() {
  [[ -n "$AFTER_SNAP" && -f "$AFTER_SNAP" ]] || return 0
  python3 -B "$HERE/scripts/lib/layout_after.py" record "$PROJECT_DIR" "$HARNESS_LAYOUT_ARCHIVE" \
      --snapshot "$AFTER_SNAP" \
    || echo "ВНИМАНИЕ: шаги после двери не записаны в журнал отката — откат их не вернёт (причина выше)"
  AFTER_SNAP=""
}
trap 'record_after_door; rm -f "$PLAN"; rm -rf "$LIBTMP"; [[ -z "$MARKS" ]] || rm -rf "$MARKS"' EXIT
if [[ -n "${HARNESS_LAYOUT_ARCHIVE:-}" && ${#ROLLBACK_ARGS[@]} -eq 0 ]]; then
  AFTER_SNAP="$LIBTMP/до-раскладки.tsv"
  python3 -B "$HERE/scripts/lib/layout_after.py" snap "$PROJECT_DIR" "$AFTER_SNAP" \
    || { echo "ВНИМАНИЕ: снимок до раскладки не снят — шаги после двери откат не вернёт"; AFTER_SNAP=""; }
fi

layout_plan

# Дверь укладки: весь план одним вызовом. Код 3 — «РАСКЛАДКА НЕ НАЧАТА», проект
# не тронут; update.py по нему не раскладывает прежнюю версию поверх.
# Коммит пакета и корень истории идут двери, только если пакет сам корень
# репозитория: копия без своего .git внутри чужого дерева дала бы чужой коммит
# и чужую историю.
PACKAGE_COMMIT="-"
PKG_ROOT="-"
pkg_top=$(git -C "$HERE/.." rev-parse --show-toplevel 2>/dev/null) || pkg_top=""
if [[ -n "$pkg_top" && "$(realpath "$pkg_top")" == "$(realpath "$HERE/..")" ]]; then
  PKG_ROOT="$(realpath "$HERE/..")"
  PACKAGE_COMMIT=$(git -C "$HERE/.." rev-parse HEAD 2>/dev/null) || PACKAGE_COMMIT="-"
  [[ -n "$PACKAGE_COMMIT" ]] || PACKAGE_COMMIT="-"
fi
python3 "$HERE/scripts/layout-door.py" --plan "$PLAN" --project "$PROJECT_DIR" \
  --package-commit "$PACKAGE_COMMIT" --package-root "$PKG_ROOT" ${LIFT_ARGS[@]+"${LIFT_ARGS[@]}"} \
  ${ROLLBACK_ARGS[@]+"${ROLLBACK_ARGS[@]}"} || exit $?

layout_finish

# Эталон личности (слой 1) печатает root по только что разложенной выкладке пакета:
# манифест слоя 1 лежит только в пакете, в проект его не кладут.
# Правило sudo спрашивается отдельно (sudo -l), а не угадывается по выводу печати: в тот же
# поток sudo пишет и свои строки («unable to resolve host …»), и отказ self-seal за ними
# выглядел бы отсутствием правила. Нет правила (установка старее него) — предупреждение,
# раскладка цела; отказ самой печати — отказ раскладки.
# Самотест раскладывает во временный каталог и живой эталон печатать не должен.
# Дверь HARNESS_LAYOUT_SELF_SEAL: 1 — печатать (в самотесте — через sudo из PATH, подставным),
# 0 — не печатать; не задана — печатать, кроме самотеста.
if [[ "${HARNESS_LAYOUT_SELF_SEAL:-$([[ "${HARNESS_SELFTEST:-0}" == 1 ]] && echo 0 || echo 1)}" == 1 ]]; then
  if ! sudo -n -l /usr/local/lib/harness/self-seal >/dev/null 2>&1; then
    echo "ВНИМАНИЕ: эталон личности не напечатан — нет правила sudo на self-seal; добавьте правило и повторите раскладку"
  elif ! sudo -n /usr/local/lib/harness/self-seal "$(cd "$HERE/.." && pwd)" >/dev/null; then
    echo "ОТКАЗ: печать эталона личности (self-seal) не прошла — причина строкой выше" >&2
    exit 1
  fi
fi

# Карточки помощников (.claude/agents) — производное личности ЭТОГО проекта:
# слой 1 уже напечатан (выше), политика и instance проекта на месте. Карточка из пакета несёт
# личность машины разработки, и без пересборки сторож запуска помощников
# (agent_budget_guard) отказывает каждому типу. Код 3 — эталона нет, карточки собраны из дерева.
if [[ ${#ROLLBACK_ARGS[@]} -eq 0 ]]; then
  cards_rc=0
  python3 "$PROJECT_DIR/scripts/self-prompt.py" --карточки --в "$PROJECT_DIR/.claude/agents" \
    >/dev/null || cards_rc=$?
  case "$cards_rc" in
    0|3) echo "карточки помощников пересобраны из личности проекта" ;;
    *)   echo "ВНИМАНИЕ: карточки помощников не пересобраны (self-prompt.py код $cards_rc)" ;;
  esac
fi

record_after_door
echo "раскладка завершена: $PROJECT_DIR"
