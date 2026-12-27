# shellcheck shell=bash
# Часть раскладчика пакета: самотест, случаи фг: откат по журналу прямого прогона.
# Подключает layout_parts.sh; сама по себе не запускается.

layout_selftest_rollback() {
  # ══ Ф-г: откат по журналу прямого прогона (--откат <архив>) — фг-а…фг-д ══
  # Архивы называет проба, как update.py: прямой «стенд-<дата>-<время>-<pid>»,
  # откатный — он же с «-откат» (иначе дверь отвергнет имя). «Множество» —
  # (путь, blob, режим) обычных файлов корней укладки без яруса 1 описи (скилы,
  # .установлено, *.layout-tmp, живые настройки); остатки *.layout-tmp считаются
  # отдельно. Судит помощник fg_tool.py своим разбором, не модулем журнала.
  cat > "$FB/fg_tool.py" <<'PY'
import hashlib, os, stat, sys
from pathlib import Path

ROOTS = ("scripts", "harness", "UNIFIED")

def blob(path):
    data = path.read_bytes()
    return hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()

def walk(project):
    root = Path(project)
    for top in ROOTS:
        for dirpath, dirs, files in os.walk(root / top):
            dirs[:] = [d for d in dirs if d != "__pycache__"]
            for name in files:
                path = Path(dirpath) / name
                if not stat.S_ISREG(os.lstat(path).st_mode):
                    continue
                yield str(path.relative_to(root)), path

def triples(project, *live):
    skip = {f"harness/config/{name}" for name in live}
    for rel, path in sorted(walk(project)):
        if (rel.startswith("harness/skills/") or rel in skip or rel.endswith(".layout-tmp")
                or path.name == ".установлено"):
            continue
        print(f"{rel}\t{blob(path)}\t{stat.S_IMODE(os.lstat(path).st_mode):o}")

def remnants(project):
    print(sum(1 for rel, _ in walk(project) if rel.endswith(".layout-tmp")))

{"triples": triples, "remnants": remnants}[sys.argv[1]](*sys.argv[2:])
PY
  fg_set() { python3 -B "$FB/fg_tool.py" triples "$1" $LIVE_NAMES; }
  fg_set_diff() {  # $1, $2 = множества, $3 = что сравнивали → беда строкой
    local n
    [[ -s "$1" ]] || { printf '%s: множество «до» пусто — сравнивать нечего\n' "$3"; return 0; }
    n=$(diff "$1" "$2" | grep -c '^[<>]' || true)
    (( n == 0 )) || printf '%s: множества различны (%s строк): %s\n' "$3" "$n" \
      "$(diff "$1" "$2" | grep '^[<>]' | head -4 | tr '\n\t' '; ' || true)"
    return 0
  }
  # Шапка журнала отката: «# прогон <pid> откат план=<N> перекрыть=<M> по=<архив прямого>».
  rollback_header() {  # $1=архив отката $2=архив прямого → беда строкой
    local head
    head=$(head -1 "$1/journal.tsv" 2>/dev/null || true)
    [[ "$head" =~ ^#\ прогон\ [0-9]+\ откат\ план=[0-9]+\ перекрыть=[0-9]+\ по=(.*)$ \
       && "${BASH_REMATCH[1]}" == *"$(basename "$2")" ]] \
      || printf 'шапка журнала отката «%s» (ждали «# прогон <pid> откат … по=…%s»)\n' \
           "${head:-журнала $1/journal.tsv нет}" "$(basename "$2")"
    return 0
  }
  B_NEW_BLOB=$(git hash-object "$FB/B/harness/scripts/new.sh")
  # Стенд Ф-г: копия проекта после A и свой deploy.sh (X ≠ пакета) — проект «до
  # обновления». Порог 100 пишет каждый случай сам (беды ключа — в его bad).
  fg_stand() {  # $1=имя → каталог стенда
    local c
    c=$(fb_stand "$1" "$A1/proj")
    foreign_deploy "$c/proj"
    printf '%s\n' "$c"
  }

  # фг-а) A → B (архив прямого задан) → A с --откат <архив прямого> (свой архив
  #   «…-откат»): множество = «до обновления» (свой deploy.sh X возвращён с
  #   режимом 700, old.sh лёг укладкой A), new.sh в files/ архива ОТКАТА с blob B,
  #   шапка «откат … по=», строка «откат по журналу …: снято 1, возвращено 1».
  #   Ловит: --откат не дошёл до двери (обычная раскладка снимет new.sh по описи,
  #   но X потерян); возврат без режима; снятое ушло не в архив отката.
  #   Зелёным оставит: возврат, пишущий поверх правки после обновления, — здесь
  #   правки нет, судит D-случай двери.
  part_slot; ( ok_flag=1
  C=$(fg_stand fg-a); P="$C/proj"; bad=(${A1_BAD[@]+"${A1_BAD[@]}"})
  collect < <(set_conf_key "$C/harness.conf" LAYOUT_REMOVE_MAX_PERCENT 100)
  FWD="$C/копии/раскладка/стенд-20261024-000000-1"; RB="$FWD-откат"
  fg_set "$P" > "$C/множество-до"
  rc=0; out=$(run_pkg "$FB/B/harness" "$C" HARNESS_LAYOUT_ARCHIVE="$FWD" 2>&1) || rc=$?
  [[ $rc -eq 0 ]] || bad+=("прямой B: код $rc (ждали 0): $(tail -2 <<<"$out" | tr '\n' ' ')")
  [[ -f "$P/scripts/new.sh" ]] || bad+=("стенд: после B нет scripts/new.sh — откат судить не по чему")
  [[ -f "$FWD/files/scripts/deploy.sh" ]] || bad+=("стенд: свой deploy.sh не лёг копией в архив прямого — возвращать нечего")
  rc=0; out=$(run_pkg "$FB/A/harness" "$C" HARNESS_LAYOUT_ARCHIVE="$RB" -- --откат "$FWD" 2>&1) || rc=$?
  [[ $rc -eq 0 ]] || bad+=("откат A: код $rc (ждали 0): $(tail -2 <<<"$out" | tr '\n' ' ')")
  fg_set "$P" > "$C/множество-после"
  collect < <(fg_set_diff "$C/множество-до" "$C/множество-после" "до обновления против после отката")
  [[ -f "$RB/files/scripts/new.sh" && "$(git hash-object "$RB/files/scripts/new.sh")" == "$B_NEW_BLOB" ]] \
    || bad+=("в files/ архива отката нет scripts/new.sh с blob B: $(archive_files "$RB" | head -3 | tr '\n' ' ')")
  collect < <(rollback_header "$RB" "$FWD")
  line=$(grep -m1 -F 'откат по журналу ' <<<"$out" || true)
  [[ "$line" == *"$(basename "$FWD")"* ]] || bad+=("строка «откат по журналу» не называет архив прямого: «${line:-строки нет}»")
  collect < <(expect_texts "$line" "снято 1, возвращено 1, оставлено 0" "строк без «готово» 0")
  case_result "фг-а)" "1: A → B → A --откат: множество = до обновления (свой deploy.sh с режимом), new.sh в архиве отката, шапка «откат», «снято 1, возвращено 1»" ${bad[@]+"${bad[@]}"}
  part_end ) > "$PART_OUT" 2>&1 &

  # 2. Остаток .new.sh.layout-tmp (обрыв между записью временного и replace у
  #   файла ∉ A — его не перекроет укладка A) → откат его называет, содержимое не
  #   потеряно (в проекте или в files/ архива отката — решение (в) смены),
  #   множество без остатков = до обновления. Ловит: откат не судит остатки вне
  #   плана A (остаток живёт вечно, никто не назовёт); остаток стёрт rm.
  #   Зелёным оставит: остаток у файла плана A — его судит Ф-а к).
  part_slot; ( ok_flag=1
  C=$(fg_stand fg-a2); P="$C/proj"; bad=(${A1_BAD[@]+"${A1_BAD[@]}"})
  collect < <(set_conf_key "$C/harness.conf" LAYOUT_REMOVE_MAX_PERCENT 100)
  FWD="$C/копии/раскладка/стенд-20261024-000000-2"; RB="$FWD-откат"
  fg_set "$P" > "$C/множество-до"
  rc=0; out=$(run_pkg "$FB/B/harness" "$C" HARNESS_LAYOUT_ARCHIVE="$FWD" 2>&1) || rc=$?
  [[ $rc -eq 0 ]] || bad+=("прямой B: код $rc (ждали 0)")
  echo "обрывок прямого прогона" > "$P/scripts/.new.sh.layout-tmp"
  tmp_blob=$(git hash-object "$P/scripts/.new.sh.layout-tmp")
  rc=0; out=$(run_pkg "$FB/A/harness" "$C" HARNESS_LAYOUT_ARCHIVE="$RB" -- --откат "$FWD" 2>&1) || rc=$?
  [[ $rc -eq 0 ]] || bad+=("откат A: код $rc (ждали 0): $(tail -2 <<<"$out" | tr '\n' ' ')")
  collect < <(expect_texts "$out" "остаток оборванной раскладки" "scripts/.new.sh.layout-tmp")
  kept_tmp=0
  for f in "$P/scripts/.new.sh.layout-tmp" "$RB/files/scripts/.new.sh.layout-tmp"; do
    [[ -f "$f" && "$(git hash-object "$f")" == "$tmp_blob" ]] && kept_tmp=1
  done
  (( kept_tmp )) || bad+=("остаток scripts/.new.sh.layout-tmp пропал: ни в проекте, ни в files/ архива отката")
  fg_set "$P" > "$C/множество-после"
  collect < <(fg_set_diff "$C/множество-до" "$C/множество-после" "без остатков: до обновления против после отката")
  case_result "фг-а)" "2: остаток .new.sh.layout-tmp вне плана A — откат называет его, содержимое цело, множество = до обновления" ${bad[@]+"${bad[@]}"}
  part_end ) > "$PART_OUT" 2>&1 &

  # фг-б) доводы отката: --откат без пути и с пустым → код 3 «довод --откат без
  #   пути» ДО замка (layout.lock не создан); --откат <архив> вместе с
  #   --снять-сверх-порога → код 3 (решение (и)), проект и журнал прямого прежние,
  #   архива отката нет; пара — тот же --откат без порога: код 0, шапка «откат».
  #   Ловит: $2 под set -u (код 1 → update.py откатывает откат); довод молча
  #   выпадает и идёт обычная раскладка; порог действует в откате. Зелёным
  #   оставит: отказ комбинации не тем словом — текст отказа договором не задан.
  part_slot; ( ok_flag=1
  C=$(fg_stand fg-b); P="$C/proj"; bad=(${A1_BAD[@]+"${A1_BAD[@]}"})
  collect < <(set_conf_key "$C/harness.conf" LAYOUT_REMOVE_MAX_PERCENT 100)
  FWD="$C/копии/раскладка/стенд-20261024-000000-3"; RB="$FWD-откат"
  project_snapshot "$P" > "$C/до"
  for variant in нет пусто; do
    case "$variant" in
      нет)   rb_args=("--откат") ;;
      пусто) rb_args=(--откат "") ;;
    esac
    rc=0; out=$(run_pkg "$FB/A/harness" "$C" -- "${rb_args[@]}" 2>&1) || rc=$?
    [[ $rc -eq 3 ]] || bad+=("довод «$variant»: код $rc (ждали 3)")
    collect < <(expect_texts "$out" "РАСКЛАДКА НЕ НАЧАТА: откат по журналу: довод --откат без пути")
    [[ ! -e "$C/log/locks/layout.lock" ]] || bad+=("довод «$variant»: layout.lock создан — отказ не до замка")
  done
  project_snapshot "$P" > "$C/после"
  collect < <(snapshot_diff "$C/до" "$C/после")
  rc=0; out=$(run_pkg "$FB/B/harness" "$C" HARNESS_LAYOUT_ARCHIVE="$FWD" 2>&1) || rc=$?
  [[ $rc -eq 0 ]] || bad+=("прямой B: код $rc (ждали 0)")
  cp "$FWD/journal.tsv" "$C/журнал-прямого" 2>/dev/null || bad+=("стенд: журнала прямого $FWD/journal.tsv нет")
  project_snapshot "$P" > "$C/до-комбинации"
  rc=0; out=$(run_pkg "$FB/A/harness" "$C" HARNESS_LAYOUT_ARCHIVE="$RB" -- --откат "$FWD" --снять-сверх-порога проба 2>&1) || rc=$?
  [[ $rc -eq 3 ]] || bad+=("--откат вместе с --снять-сверх-порога: код $rc (ждали 3)")
  collect < <(expect_texts "$out" "РАСКЛАДКА НЕ НАЧАТА")
  project_snapshot "$P" > "$C/после-комбинации"
  collect < <(snapshot_diff "$C/до-комбинации" "$C/после-комбинации")
  cmp -s "$C/журнал-прямого" "$FWD/journal.tsv" || bad+=("отказ комбинации тронул журнал прямого прогона")
  [[ ! -e "$RB" ]] || bad+=("отказ комбинации создал архив отката $RB")
  rc=0; out=$(run_pkg "$FB/A/harness" "$C" HARNESS_LAYOUT_ARCHIVE="$RB" -- --откат "$FWD" 2>&1) || rc=$?
  [[ $rc -eq 0 ]] || bad+=("пара (--откат без порога): код $rc (ждали 0)")
  collect < <(rollback_header "$RB" "$FWD")
  case_result "фг-б)" "--откат без пути / пустой → код 3 до замка; с --снять-сверх-порога → код 3, ничего не тронуто; пара без порога — откат" ${bad[@]+"${bad[@]}"}
  part_end ) > "$PART_OUT" 2>&1 &

  # фг-в) читатель оборванных через раскладчик: в копии/раскладка стенда журнал
  #   «стенд-20200101-000000-1» без «итог» (одно действие без «готово») и чужой
  #   «стенд-x-20200101-000000-1» без «итог» → обычная раскладка (код 0) называет
  #   только первый «1 строк без «готово»» и дописывает ему «разобран»; следующая
  #   раскладка его уже не называет. Ловит: раскладчик не доводит читателя
  #   (дверь не зовёт его вне отката); имя маской «стенд-*»; «разобран» не
  #   дописан (называет каждый прогон). Зелёным оставит: «разобран» при коде 3 —
  #   судит D-случай двери.
  part_slot; ( ok_flag=1
  C=$(fb_stand fg-v "$A1/proj"); P="$C/proj"; bad=(${A1_BAD[@]+"${A1_BAD[@]}"})
  ORPH="$C/копии/раскладка/стенд-20200101-000000-1"; ALIEN="$C/копии/раскладка/стенд-x-20200101-000000-1"
  mkdir -p "$ORPH" "$ALIEN"
  for j in "$ORPH" "$ALIEN"; do
    printf '# прогон 1 раскладка план=1 перекрыть=0\nположен-новый\t-\t%s\tscripts/x.sh\n' "$B_NEW_BLOB" > "$j/journal.tsv"
  done
  cp "$ALIEN/journal.tsv" "$C/чужой-до"
  rc=0; out=$(run_pkg "$FB/A/harness" "$C" 2>&1) || rc=$?
  [[ $rc -eq 0 ]] || bad+=("раскладка 2: код $rc (ждали 0): $(tail -2 <<<"$out" | tr '\n' ' ')")
  line=$(grep -m1 -F "оборванная раскладка " <<<"$out" | grep -F "$(basename "$ORPH")" || true)
  [[ -n "$line" ]] || bad+=("раскладка 2 не назвала оборванный $(basename "$ORPH")")
  collect < <(expect_texts "$line" "1 строк без «готово»")
  grep -qF "$(basename "$ALIEN")" <<<"$out" && bad+=("раскладка 2 назвала чужой журнал $(basename "$ALIEN") — имя судится маской")
  grep -q $'^разобран\t-\t-\t' "$ORPH/journal.tsv" || bad+=("в журнал оборванного не дописан «разобран»")
  cmp -s "$C/чужой-до" "$ALIEN/journal.tsv" || bad+=("чужой журнал $(basename "$ALIEN") изменён")
  rc=0; out=$(run_pkg "$FB/A/harness" "$C" 2>&1) || rc=$?
  [[ $rc -eq 0 ]] || bad+=("раскладка 3: код $rc (ждали 0)")
  collect < <(forbid_texts "$out" "оборванная раскладка")
  case_result "фг-в)" "журнал без «итог» назван раскладкой 2 и разобран, раскладкой 3 — нет; чужое имя «стенд-x-…» не тронуто" ${bad[@]+"${bad[@]}"}
  part_end ) > "$PART_OUT" 2>&1 &

  # фг-г) фиксация ПРЕЖНЕГО раскладчика (пакет Ф-в, коммит 11d7deb, из истории
  #   пакета): --откат X он молча выбрасывает → код 0, «откат по журналу» нет,
  #   журнал архива «-откат» — шапка не «откат». Основа текста «не умеет»
  #   (решение (д)): update.py узнаёт старый раскладчик по шапке. Случай
  #   зелёный по построению — судит СТАРЫЙ код, не новый. Зелёным оставит:
  #   всё — это фиксация, а не проверка.
  OLD_COMMIT=11d7deb
  part_slot; ( ok_flag=1
  if git -C "$HERE/.." cat-file -e "$OLD_COMMIT^{commit}" 2>/dev/null; then
    C=$(fg_stand fg-g); P="$C/proj"; bad=(${A1_BAD[@]+"${A1_BAD[@]}"})
    collect < <(set_conf_key "$C/harness.conf" LAYOUT_REMOVE_MAX_PERCENT 100)
    FWD="$C/копии/раскладка/стенд-20261024-000000-4"; RB="$FWD-откат"
    OLDP="$FB/old-fv"; mkdir -p "$OLDP"
    git -C "$HERE/.." archive "$OLD_COMMIT" harness | tar -x -C "$OLDP" || bad+=("стенд: пакет Ф-в из $OLD_COMMIT не собран")
    if [[ -d "$FB/A/UNIFIED" ]]; then cp -a "$FB/A/UNIFIED" "$OLDP/UNIFIED"; fi
    rc=0; out=$(run_pkg "$FB/B/harness" "$C" HARNESS_LAYOUT_ARCHIVE="$FWD" 2>&1) || rc=$?
    [[ $rc -eq 0 ]] || bad+=("прямой B: код $rc (ждали 0)")
    rc=0; out=$(run_pkg "$OLDP/harness" "$C" HARNESS_LAYOUT_ARCHIVE="$RB" -- --откат "$FWD" 2>&1) || rc=$?
    [[ $rc -eq 0 ]] || bad+=("прежний раскладчик с --откат: код $rc (ждали 0): $(tail -2 <<<"$out" | tr '\n' ' ')")
    collect < <(forbid_texts "$out" "откат по журналу")
    head1=$(head -1 "$RB/journal.tsv" 2>/dev/null || true)
    [[ "$head1" != *" откат "* ]] || bad+=("шапка журнала прежнего раскладчика «$head1» — режим «откат» у старого кода")
    if [[ -e "$P/scripts/new.sh" ]]; then fg_new=на-месте; else fg_new=снят; fi
    echo "  замер фг-г: прежний раскладчик, new.sh $fg_new, шапка «${head1:-журнала нет}»"
    case_result "фг-г)" "прежний раскладчик (Ф-в $OLD_COMMIT) с --откат: код 0, «откат по журналу» нет, шапка не «откат» (фиксация старого кода)" ${bad[@]+"${bad[@]}"}
  else
    echo "  ПРОПУЩЕН фг-г) коммита Ф-в $OLD_COMMIT нет в истории рядом с пакетом ($HERE/..) — прежний раскладчик не собрать (фиксация, не проверка)"
  fi
  part_end ) > "$PART_OUT" 2>&1 &

  # фг-д) 1. Незнакомый довод «--откатт X» → код 3 «незнакомый довод» до замка,
  #   проект прежний (R1-15 Ф-в, решение (и2)). Ловит: «*) shift» — опечатка
  #   даёт обычную раскладку, update.py увидит это лишь по шапке. Зелёным
  #   оставит: незнакомое ЗНАЧЕНИЕ знакомого довода — судят фг-б и D-случаи.
  part_slot; ( ok_flag=1
  C=$(fg_stand fg-d1); P="$C/proj"; bad=(${A1_BAD[@]+"${A1_BAD[@]}"})
  collect < <(set_conf_key "$C/harness.conf" LAYOUT_REMOVE_MAX_PERCENT 100)
  project_snapshot "$P" > "$C/до"
  rc=0; out=$(run_pkg "$FB/A/harness" "$C" -- --откатт "$C/копии/раскладка/стенд-20261024-000000-5" 2>&1) || rc=$?
  project_snapshot "$P" > "$C/после"
  [[ $rc -eq 3 ]] || bad+=("код $rc (ждали 3)")
  collect < <(expect_texts "$out" "РАСКЛАДКА НЕ НАЧАТА" "незнакомый довод" "--откатт")
  [[ ! -e "$C/log/locks/layout.lock" ]] || bad+=("layout.lock создан — отказ не до замка")
  collect < <(snapshot_diff "$C/до" "$C/после")
  case_result "фг-д)" "1: незнакомый довод «--откатт» → код 3 до замка, довод назван, проект прежний" ${bad[@]+"${bad[@]}"}
  part_end ) > "$PART_OUT" 2>&1 &

  # 2. Замок держится и в откате: layout.lock держит проба → откат (ключ
  #   ожидания 1) → код 3 «идёт другая раскладка», проект, журнал прямого
  #   побайтно прежние, архива отката нет; после отпуска тот же откат — код 0,
  #   шапка «откат». Ловит: откат читает/пишет журнал прямого (разобран) до
  #   замка; откат обходит замок. Зелёным оставит: окно между отпуском замка и
  #   чтением журнала — судить нечем без шпиона.
  part_slot; ( ok_flag=1
  C=$(fg_stand fg-d2); P="$C/proj"; bad=(${A1_BAD[@]+"${A1_BAD[@]}"})
  collect < <(set_conf_key "$C/harness.conf" LAYOUT_REMOVE_MAX_PERCENT 100)
  collect < <(set_conf_key "$C/harness.conf" LAYOUT_LOCK_WAIT_SEC 1)
  FWD="$C/копии/раскладка/стенд-20261024-000000-6"; RB="$FWD-откат"
  rc=0; out=$(run_pkg "$FB/B/harness" "$C" HARNESS_LAYOUT_ARCHIVE="$FWD" 2>&1) || rc=$?
  [[ $rc -eq 0 ]] || bad+=("прямой B: код $rc (ждали 0)")
  cp "$FWD/journal.tsv" "$C/журнал-прямого" 2>/dev/null || bad+=("стенд: журнала прямого $FWD/journal.tsv нет")
  lockf="$C/log/locks/layout.lock"
  probe_tool holder "$lockf" "$C/держу" "$C/отпусти" > "$C/держатель.out" 2>&1 & holder_job=$!
  if wait_file "$C/держу" 100; then
    project_snapshot "$P" > "$C/до"
    rc=0; out=$(run_pkg "$FB/A/harness" "$C" HARNESS_LAYOUT_ARCHIVE="$RB" -- --откат "$FWD" 2>&1) || rc=$?
    project_snapshot "$P" > "$C/после"
    [[ $rc -eq 3 ]] || bad+=("откат при чужом замке: код $rc (ждали 3)")
    collect < <(expect_texts "$out" "РАСКЛАДКА НЕ НАЧАТА: идёт другая раскладка")
    collect < <(snapshot_diff "$C/до" "$C/после")
    cmp -s "$C/журнал-прямого" "$FWD/journal.tsv" || bad+=("откат при чужом замке тронул журнал прямого прогона")
    [[ ! -e "$RB" ]] || bad+=("откат при чужом замке создал архив отката $RB")
  else
    bad+=("стенд: держатель layout.lock не встал за 10 с: $(tail -1 "$C/держатель.out" 2>/dev/null || true)")
  fi
  : > "$C/отпусти"; wait "$holder_job" || true
  rc=0; out=$(run_pkg "$FB/A/harness" "$C" HARNESS_LAYOUT_ARCHIVE="$RB" -- --откат "$FWD" 2>&1) || rc=$?
  [[ $rc -eq 0 ]] || bad+=("откат после отпуска замка: код $rc (ждали 0)")
  collect < <(rollback_header "$RB" "$FWD")
  case_result "фг-д)" "2: layout.lock держит проба → откат код 3, журнал прямого и проект прежние, архива отката нет; после отпуска — откат с шапкой «откат»" ${bad[@]+"${bad[@]}"}
  part_end ) > "$PART_OUT" 2>&1 &
}
