# shellcheck shell=bash
# Часть раскладчика пакета: самотест, случаи фб: опись раскладки.
# Пакеты-копии $FB и помощники описи, собранные здесь, берут и следующие части.
# Подключает layout_parts.sh; сама по себе не запускается.

layout_selftest_manifest() {
  # ══ Ф-б: опись раскладки <проект>/.layout-manifest — случаи фб-а…фб-и ══════
  # Опись судится здесь своим разбором байт, не модулем описи: самотест не верит
  # тому, кого проверяет. Пакеты-копии A/B/… лежат в $FB; проект каждого случая —
  # свой. Порог LAYOUT_REMOVE_MAX_PERCENT окружения смены обнуляется (run_pkg).
  FB="$T/fb"
  mkdir -p "$FB"
  LIVE_NAMES=$(sed -n 's/^LIVE_SETTINGS="\([^"]*\)".*/\1/p' "$HERE/scripts/lib/layout_plan.sh" | head -1)
  cat > "$FB/manifest.py" <<'PY'
import hashlib, sys
from pathlib import Path

def blob(path):
    data = Path(path).read_bytes()
    return hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()

def sections(project):
    path = Path(project) / ".layout-manifest"
    if not path.is_file():
        return None
    lines = path.read_text(encoding="utf-8").split("\n")
    cut = lines.index("# оставлено") if "# оставлено" in lines else len(lines)
    return lines, cut

def body(project):
    """Тело описи строками «путь\\tblob\\tгруппа»; описи нет — ни строки."""
    found = sections(project)
    if found is None:
        return
    lines, cut = found
    for line in lines[2:cut]:
        fields = line.split("\t")
        if len(fields) == 3:
            print(f"{fields[2]}\t{fields[0]}\t{fields[1]}")

def expected(plan_out, project, *live):
    """Ожидаемое тело по плану двери: без группы skills и без имён LIVE_SETTINGS.
    Источник-слияние (замер библиотеки, settings) лежал во временном каталоге
    раскладчика и после неё удалён: его blob берётся у файла проекта, который
    дверь только что записала из него."""
    skip = {f"harness/config/{name}" for name in live}
    for record in Path(plan_out).read_bytes().decode("utf-8").split("\0"):
        if not record:
            continue
        group, src, dest = record.split("\t")
        if group != "skills" and dest not in skip:
            source = Path(src) if Path(src).exists() else Path(project) / dest
            print(f"{dest}\t{blob(source)}\t{group}")

def add(project, *pairs):
    """Дописать в тело строки (путь, группа) с blob файла проекта, тело — по пути."""
    found = sections(project)
    if found is None:
        sys.exit("описи нет — дописать нечего")
    lines, cut = found
    rows = [line for line in lines[2:cut] if line]
    rows += [f"{blob(Path(project) / rel)}\t{group}\t{rel}" for rel, group in zip(pairs[::2], pairs[1::2])]
    rows.sort(key=lambda line: line.split("\t")[2].encode("utf-8"))
    (Path(project) / ".layout-manifest").write_text("\n".join(lines[:2] + rows + lines[cut:]), encoding="utf-8")

{"body": body, "expected": expected, "add": add}[sys.argv[1]](*sys.argv[2:])
PY
  manifest_body() { python3 -B "$FB/manifest.py" body "$1" | LC_ALL=C sort; }
  # После «--» — доводы самого раскладчика (--снять-сверх-порога): до «--» всё
  # уходит в окружение, и довод без разделителя стал бы именем для env.
  run_pkg() {  # $1=каталог harness пакета-копии, $2=каталог стенда, дальше VAR=знач [-- доводы]
    local envs=() args=() after=0 item
    for item in "${@:3}"; do
      if (( after )); then args+=("$item")
      elif [[ "$item" == -- ]]; then after=1
      else envs+=("$item"); fi
    done
    env HARNESS_SELFTEST=1 HARNESS_INSTALL_CONF="$2/install.conf" HARNESS_CONF="$2/harness.conf" \
      BACKUP_DIR= LOG_DIR= LAYOUT_LOCK_WAIT_SEC= LAYOUT_REMOVE_MAX_PERCENT= ${envs[@]+"${envs[@]}"} \
      bash "$1/razlozhit-harnes.sh" ${args[@]+"${args[@]}"}
  }
  fb_stand() {  # $1=имя, $2=проект-образец или пусто → каталог стенда
    local c="$T/cases/$1"
    mkdir -p "$c"
    if [[ -n "${2:-}" ]]; then cp -a "$2" "$c/proj"; else mkdir -p "$c/proj"; fi
    make_stand_install "$c" "$c/proj"
    make_stand_conf "$c/harness.conf" "$c/копии"
    printf '%s\n' "$c"
  }
  summary_line() {  # $1=вывод → строка «опись: в описи …» или пусто
    grep -m1 '^опись: в описи ' <<<"$1" || true
  }
  # Пакеты-копии. A — пакет и scripts/old.sh; главы рядом (из проекта-основы:
  # второго искателя UNIFIED не заводим). B — A без old.sh, с scripts/new.sh.
  # B5 — A без old.sh и четырёх демонов. Ag — A без hooks/guard_bash.py.
  # NoU — A без глав рядом (ни один из кандидатов поиска не существует).
  mkdir -p "$FB/A" "$FB/B" "$FB/B5" "$FB/Ag" "$FB/NoU"
  cp -a "$HERE" "$FB/A/harness"
  printf '#!/bin/sh\necho старый скрипт пакета A\n' > "$FB/A/harness/scripts/old.sh"
  chmod 755 "$FB/A/harness/scripts/old.sh"
  OLD_BLOB=$(git hash-object "$FB/A/harness/scripts/old.sh")
  if [[ -d "$T/base/proj/UNIFIED" ]]; then cp -a "$T/base/proj/UNIFIED" "$FB/A/UNIFIED"; fi
  for k in B B5 Ag NoU; do cp -a "$FB/A/harness" "$FB/$k/harness"; done
  for k in B B5 Ag; do
    if [[ -d "$FB/A/UNIFIED" ]]; then cp -a "$FB/A/UNIFIED" "$FB/$k/UNIFIED"; fi
  done
  rm -f "$FB/B/harness/scripts/old.sh" "$FB/B5/harness/scripts/old.sh" "$FB/Ag/harness/hooks/guard_bash.py"
  printf '#!/bin/sh\necho новый скрипт пакета B\n' > "$FB/B/harness/scripts/new.sh"
  chmod 755 "$FB/B/harness/scripts/new.sh"
  mapfile -t FB_DEMONS < <(find "$FB/A/harness/demons" -maxdepth 1 -type f -name '*.sh' -printf '%f\n' | LC_ALL=C sort | head -4)
  for f in "${FB_DEMONS[@]}"; do rm -f "$FB/B5/harness/demons/$f"; done

  # фб-а) первая раскладка в пустой проект: тело описи = план двери без skills
  #   и без LIVE_SETTINGS, число строк — по плану стенда. Ловит: опись не
  #   пишется; skills или живые настройки в описи; лишняя/потерянная строка.
  #   Зелёным оставит: blob описи взят из ПРОЕКТА, а не из пакета (на первой
  #   раскладке они равны) — это судит M3/D23.
  part_slot; ( ok_flag=1
  C=$(fb_stand fb-a); P="$C/proj"; bad=()
  rc=0; out=$(run_pkg "$HERE" "$C" HARNESS_LAYOUT_PLAN_OUT="$C/план.tsv" 2>&1) || rc=$?
  [[ $rc -eq 0 ]] || bad+=("код $rc (ждали 0): $(tail -2 <<<"$out" | tr '\n' ' ')")
  if [[ -s "$C/план.tsv" ]]; then
    python3 -B "$FB/manifest.py" expected "$C/план.tsv" "$P" $LIVE_NAMES | LC_ALL=C sort > "$C/ждали"
    tr '\0' '\n' < "$C/план.tsv" | cut -f1,3 > "$C/назначения"
  else
    bad+=("плана двери $C/план.tsv нет — тело судить не с чем"); : > "$C/ждали"; : > "$C/назначения"
  fi
  manifest_body "$P" > "$C/тело"
  n_want=$(wc -l < "$C/ждали")
  [[ -f "$P/.layout-manifest" ]] || bad+=("описи $P/.layout-manifest нет")
  (( n_want > 0 )) || bad+=("ожидаемое тело пусто — пустое множество не доказательство")
  grep -q $'^skills\t' "$C/назначения" || bad+=("в плане стенда нет группы skills — её исключение не судится")
  [[ -n "$LIVE_NAMES" ]] || bad+=("LIVE_SETTINGS в $0 не найден")
  for name in $LIVE_NAMES; do
    grep -qxF "$(printf 'config\tharness/config/%s' "$name")" "$C/назначения" \
      || bad+=("harness/config/$name не шёл через дверь — исключение живой настройки не судится")
    if grep -q "^harness/config/$name"$'\t' "$C/тело"; then bad+=("живая настройка harness/config/$name в описи"); fi
  done
  n_diff=$(diff "$C/ждали" "$C/тело" | grep -c '^[<>]' || true)
  (( n_diff == 0 )) || bad+=("тело ≠ план без skills и LIVE_SETTINGS, различий $n_diff: $(diff "$C/ждали" "$C/тело" | grep '^[<>]' | head -3 | cut -f1 | tr '\n' ' ' || true)")
  [[ "$(head -1 "$P/.layout-manifest" 2>/dev/null || true)" == "# layout-manifest 2" ]] || bad+=("первая строка описи не «# layout-manifest 2»")
  grep -qE '^# пакет ([0-9a-f]{40}|-)$' <(sed -n 2p "$P/.layout-manifest" 2>/dev/null || true) || bad+=("вторая строка описи не «# пакет <коммит|->»")
  collect < <(expect_texts "$out" "опись заведена: $n_want " "лишнее начну считать со следующей раскладки")
  case_result "фб-а)" "первая раскладка: опись = план двери без skills и LIVE_SETTINGS ($n_want строк)" ${bad[@]+"${bad[@]}"}

  # фб-б) повтор той же версии: опись не переписана (R1-18). Ловит: опись
  #   пишется на каждой раскладке (новый inode/mtime). Зелёным оставит: опись
  #   переписана теми же байтами в тот же inode — судит D24 двери.
  bad=()
  st1=$(stat -c '%i %.9Y' "$P/.layout-manifest" 2>/dev/null || echo нет)
  [[ "$st1" != нет ]] || bad+=("описи после фб-а) нет — «не переписана» совпало бы с «не было»")
  rc=0; out=$(run_pkg "$HERE" "$C" 2>&1) || rc=$?
  st2=$(stat -c '%i %.9Y' "$P/.layout-manifest" 2>/dev/null || echo нет)
  [[ $rc -eq 0 ]] || bad+=("код $rc (ждали 0)")
  [[ "$st1" == "$st2" ]] || bad+=("inode/mtime описи: $st1 → $st2")
  case_result "фб-б)" "повтор той же версии: inode и mtime описи прежние" ${bad[@]+"${bad[@]}"}
  part_end ) > "$PART_OUT" 2>&1 &

  # Проект после раскладки пакетом A — образец для фб-г, фб-д, фб-е, фб-з.
  A1=$(fb_stand fb-A1)
  a1_rc=0; a1_out=$(run_pkg "$FB/A/harness" "$A1" 2>&1) || a1_rc=$?
  A1_BAD=()
  [[ $a1_rc -eq 0 ]] || A1_BAD+=("стенд: раскладка пакетом A — код $a1_rc: $(tail -2 <<<"$a1_out" | tr '\n' ' ')")
  manifest_body "$A1/proj" > "$A1/тело"
  grep -q "^scripts/old.sh"$'\t'"$OLD_BLOB"$'\t' "$A1/тело" \
    || A1_BAD+=("стенд: после пакета A в описи нет scripts/old.sh с его blob — снятие судить не по чему")

  # фб-в) A → B: old.sh убран из пакета, порог образца (25 %) его пропускает —
  #   в Ф-в он снят. Ловит: снято не то или больше одного пути; снятая строка
  #   осталась в теле описи (следующая раскладка назовёт её «уже не было»).
  #   Зелёным оставит: снятие без копии в архив — судит фв-а).
  part_slot; ( ok_flag=1
  C=$(fb_stand fb-v); P="$C/proj"; bad=()
  rc=0; out=$(run_pkg "$FB/A/harness" "$C" 2>&1) || rc=$?
  [[ $rc -eq 0 ]] || bad+=("прогон 1 (пакет A): код $rc")
  old_row=$(manifest_body "$P" | grep "^scripts/old.sh"$'\t' || true)
  [[ -n "$old_row" ]] || bad+=("после прогона 1 scripts/old.sh нет в описи — снятие судить не по чему")
  project_snapshot "$P" | cut -f1,2,4,5 > "$C/до"
  rc=0; out=$(run_pkg "$FB/B/harness" "$C" 2>&1) || rc=$?
  project_snapshot "$P" | cut -f1,2,4,5 > "$C/после"
  [[ $rc -eq 0 ]] || bad+=("прогон 2 (пакет B): код $rc: $(tail -2 <<<"$out" | tr '\n' ' ')")
  collect < <(expect_texts "$out" "снято 1: scripts/old.sh")
  changed=$(diff "$C/до" "$C/после" | grep '^[<>]' | cut -c3- | cut -f1 | LC_ALL=C sort -u \
            | grep -vxF -e scripts/new.sh -e scripts/old.sh -e .layout-manifest || true)
  [[ -z "$changed" ]] || bad+=("прогон 2 изменил пути кроме scripts/new.sh, scripts/old.sh и .layout-manifest: $(tr '\n' ' ' <<<"$changed" | cut -c1-300)")
  [[ ! -e "$P/scripts/old.sh" ]] || bad+=("scripts/old.sh на месте — снятия не было")
  manifest_body "$P" > "$C/тело-после"
  if grep -q "^scripts/old.sh"$'\t' "$C/тело-после"; then bad+=("снятый scripts/old.sh остался в теле описи"); fi
  case_result "фб-в)" "A → B: «снято 1: scripts/old.sh», old.sh снят и вне тела, проект кроме old.sh, new.sh и описи не тронут" ${bad[@]+"${bad[@]}"}
  part_end ) > "$PART_OUT" 2>&1 &

  # фб-г) A → пакет без глав рядом: строки UNIFIED/ не «снято», остаются в
  #   теле. Ловит: «источник не найден» читается как «убрали» (массовое
  #   снятие 43 глав). Зелёным оставит: ветки panel/vozmozhnosti/README/plugin
  #   без источника — копия пакета несёт их всегда (Р15).
  part_slot; ( ok_flag=1
  C=$(fb_stand fb-g "$A1/proj"); P="$C/proj"; bad=(${A1_BAD[@]+"${A1_BAD[@]}"})
  manifest_body "$P" | grep '^UNIFIED/' > "$C/главы-до" || true
  n_u=$(wc -l < "$C/главы-до")
  (( n_u > 0 )) || bad+=("после пакета A строк UNIFIED/ в описи 0 — случай зелен был бы без предохранителя (Р8)")
  rc=0; out=$(run_pkg "$FB/NoU/harness" "$C" 2>&1) || rc=$?
  [[ $rc -eq 0 ]] || bad+=("код $rc (ждали 0): $(tail -2 <<<"$out" | tr '\n' ' ')")
  grep -qF "каталог UNIFIED рядом с пакетом не найден" <<<"$out" || bad+=("стенд: пакет без глав их всё-таки нашёл — случай не судим")
  grep -qE '^опись: в описи [0-9]+; снято 0;' <<<"$(summary_line "$out")" || bad+=("нет «опись: в описи N; снято 0;»: $(summary_line "$out")")
  collect < <(expect_texts "$out" "группа unified: источник не найден — её $n_u ")
  manifest_body "$P" | grep '^UNIFIED/' > "$C/главы-после" || true
  cmp -s "$C/главы-до" "$C/главы-после" || bad+=("строки UNIFIED/ в теле изменились: было $n_u, стало $(wc -l < "$C/главы-после")")
  case_result "фб-г)" "пакет без UNIFIED: снято 0, $n_u строк UNIFIED/ в теле, группа названа" ${bad[@]+"${bad[@]}"}
  part_end ) > "$PART_OUT" 2>&1 &

  # Порог стенда — половина доли 5 снимаемых файлов в описи: 5 из N это 500/N %,
  # а целый «1 %» перестаёт быть меньше доли, когда тело описи дорастает до 500.
  half_share_percent() {  # $1=строк в теле описи → порог в процентах, строго меньше доли 5 из N
    awk -v n="$1" 'BEGIN { printf "%g", 250 / n }'
  }

  # фб-д) порог: половина доли 5 из N, B5 убирает 5 файлов (доля > порога).
  #   Ловит: порог не читается из harness.conf стенда; при пороге всё равно
  #   «снято»; отложенные выпадают из тела. Зелёным оставит: «>» вместо «>=»
  #   — судит M6 (граница 37,5).
  C=$(fb_stand fb-d "$A1/proj"); P="$C/proj"; bad=(${A1_BAD[@]+"${A1_BAD[@]}"})
  five=("scripts/old.sh")
  for f in "${FB_DEMONS[@]}"; do five+=("harness/demons/$f"); done
  part_slot; ( ok_flag=1
  manifest_body "$P" > "$C/тело-до"
  n_prior=$(wc -l < "$C/тело-до")
  pct=$(half_share_percent "$n_prior")
  sed -i '/^LAYOUT_REMOVE_MAX_PERCENT=/d' "$C/harness.conf"
  echo "LAYOUT_REMOVE_MAX_PERCENT=\"$pct\"" >> "$C/harness.conf"
  : > "$C/пять-до"
  for rel in "${five[@]}"; do grep "^$rel"$'\t' "$C/тело-до" >> "$C/пять-до" || true; done
  [[ ${#five[@]} -eq 5 && $(wc -l < "$C/пять-до") -eq 5 ]] || bad+=("стенд: из 5 убранных в описи $(wc -l < "$C/пять-до") — порог судить не по чему")
  rc=0; out=$(run_pkg "$FB/B5/harness" "$C" 2>&1) || rc=$?
  [[ $rc -eq 0 ]] || bad+=("код $rc (ждали 0): $(tail -2 <<<"$out" | tr '\n' ' ')")
  collect < <(expect_texts "$out" "порог: снять 5 из $n_prior (" "LAYOUT_REMOVE_MAX_PERCENT=$pct" "отложено")
  grep -qE '^опись: в описи [0-9]+; снято 0;' <<<"$(summary_line "$out")" || bad+=("нет «опись: в описи N; снято 0;»: $(summary_line "$out")")
  manifest_body "$P" > "$C/тело-после"
  while IFS= read -r row; do
    grep -qxF "$row" "$C/тело-после" || bad+=("отложенная строка выпала из тела: ${row%%$'\t'*}")
  done < "$C/пять-до"
  for rel in "${five[@]}"; do [[ -f "$P/$rel" ]] || bad+=("$rel снят с диска — снятия в Ф-б нет"); done
  case_result "фб-д)" "порог $pct % при 5 из $n_prior: снято 0, порог назван, 5 строк в теле" ${bad[@]+"${bad[@]}"}
  part_end ) > "$PART_OUT" 2>&1 &

  # фб-е) запретный список в прежней описи: ярус 1 (STATE.md, память/x.md,
  #   harness/config/pipeline.yaml) — «из описи вынут (не дело раскладки), файл не
  #   тронут», не «опись испорчена» (строку вписала прежняя версия пакета), вон из
  #   тела и с диска не снят; ярус 2
  #   (scripts/hooks/guard_bash.py, убран из пакета Ag) — «не снимается», в теле.
  #   Ловит: запретное попадает в «снято». Зелёным оставит: .claude/settings.json
  #   вне плана — его источник безусловен, без него раскладка даёт код 3; судит M8.
  part_slot; ( ok_flag=1
  C=$(fb_stand fb-e "$A1/proj"); P="$C/proj"; bad=(${A1_BAD[@]+"${A1_BAD[@]}"})
  mkdir -p "$P/память"; echo "запись памяти этой установки" > "$P/память/x.md"
  tier1=(STATE.md память/x.md harness/config/pipeline.yaml)
  for rel in "${tier1[@]}"; do [[ -f "$P/$rel" ]] || bad+=("стенд: нет $P/$rel"); done
  python3 -B "$FB/manifest.py" add "$P" STATE.md scripts память/x.md scripts harness/config/pipeline.yaml config \
    || bad+=("стенд: строки яруса 1 в опись не дописаны")
  grep -q '^scripts/hooks/guard_bash.py'$'\t' <(manifest_body "$P") || bad+=("стенд: scripts/hooks/guard_bash.py нет в описи после A")
  rc=0; out=$(run_pkg "$FB/Ag/harness" "$C" 2>&1) || rc=$?
  [[ $rc -eq 0 ]] || bad+=("код $rc (ждали 0): $(tail -2 <<<"$out" | tr '\n' ' ')")
  fb_e_line="из описи вынут (не дело раскладки), файл не тронут:"
  collect < <(expect_texts "$out" "$fb_e_line STATE.md" "$fb_e_line память/x.md" \
                "$fb_e_line harness/config/pipeline.yaml" "не снимается: scripts/hooks/guard_bash.py")
  collect < <(forbid_texts "$out" "опись испорчена")
  grep -qE '^опись: в описи [0-9]+; снято 0;' <<<"$(summary_line "$out")" || bad+=("в «снято» есть запретное: $(summary_line "$out")")
  manifest_body "$P" > "$C/тело-после"
  for rel in "${tier1[@]}"; do
    if grep -q "^$rel"$'\t' "$C/тело-после"; then bad+=("ярус 1 $rel остался в теле"); fi
    [[ -f "$P/$rel" ]] || bad+=("ярус 1 $rel снят с диска")
  done
  grep -q '^scripts/hooks/guard_bash.py'$'\t' "$C/тело-после" || bad+=("ярус 2 scripts/hooks/guard_bash.py выпал из тела")
  case_result "фб-е)" "ярус 1 назван «из описи вынут…файл не тронут», на диске и вне тела, ярус 2 «не снимается» и в теле, снято 0" ${bad[@]+"${bad[@]}"}
  part_end ) > "$PART_OUT" 2>&1 &

  # фб-ж) проект — worktree: строка /.layout-manifest ровно одна в exclude общего
  #   .git после двух раскладок, git status описи не видит. Пара — проект-подкаталог
  #   чужого репозитория: его exclude побайтно прежний. Ловит: запись в чужой
  #   репозиторий; вторая строка на повторе; путь exclude от worktree. Зелёным
  #   оставит: git < 2.31 без --path-format — здесь 2.43, судит ревью (Р9).
  C="$T/cases/fb-zh"; mkdir -p "$C"; bad=()
  stand_git() {
    env GIT_CONFIG_GLOBAL=/dev/null GIT_CONFIG_NOSYSTEM=1 GIT_AUTHOR_NAME=стенд GIT_AUTHOR_EMAIL=stand@example.invalid \
        GIT_COMMITTER_NAME=стенд GIT_COMMITTER_EMAIL=stand@example.invalid git "$@"
  }
  part_slot; ( ok_flag=1
  { stand_git init -q "$C/main" && stand_git -C "$C/main" commit -q --allow-empty -m стенд \
      && stand_git -C "$C/main" worktree add -q "$C/wt"; } >/dev/null 2>&1 || bad+=("стенд: worktree не собран")
  make_stand_install "$C" "$C/wt"
  make_stand_conf "$C/harness.conf" "$C/копии"
  rc=0; out1=$(run_pkg "$HERE" "$C" 2>&1) || rc=$?
  rc2=0; out2=$(run_pkg "$HERE" "$C" 2>&1) || rc2=$?
  [[ $rc -eq 0 && $rc2 -eq 0 ]] || bad+=("коды $rc/$rc2 (ждали 0/0)")
  excl=$(stand_git -C "$C/wt" rev-parse --path-format=absolute --git-path info/exclude 2>/dev/null || true)
  [[ "$excl" == "$C/main/.git/"* ]] || bad+=("стенд: exclude worktree не в общем .git: $excl")
  n_line=$(grep -cxF '/.layout-manifest' "$excl" 2>/dev/null || true)
  [[ "$n_line" == 1 ]] || bad+=("строк /.layout-manifest в $excl: ${n_line:-0} (ждали 1)")
  [[ -f "$C/wt/.layout-manifest" ]] || bad+=("описи в worktree нет — «status не видит» судить не по чему")
  n_seen=$(stand_git -C "$C/wt" status --porcelain --untracked-files=all 2>/dev/null | grep -c 'layout-manifest' || true)
  [[ "$n_seen" == 0 ]] || bad+=("git status worktree видит опись ($n_seen строк)")
  collect < <(expect_texts "$out1" "info/exclude: строка /.layout-manifest дописана в ")
  collect < <(expect_texts "$out2" "info/exclude: строка /.layout-manifest уже есть в ")
  stand_git init -q "$C/outer" >/dev/null 2>&1 || bad+=("стенд: чужой репозиторий не собран")
  mkdir -p "$C/outer/sub/proj" "$C/pair"
  ex_outer="$C/outer/.git/info/exclude"
  [[ -f "$ex_outer" ]] || { mkdir -p "$(dirname "$ex_outer")"; printf '# стенд\n' > "$ex_outer"; }
  sum_before=$(sha256sum < "$ex_outer")
  make_stand_install "$C/pair" "$C/outer/sub/proj"
  make_stand_conf "$C/pair/harness.conf" "$C/pair/копии"
  rc=0; out=$(run_pkg "$HERE" "$C/pair" 2>&1) || rc=$?
  [[ $rc -eq 0 ]] || bad+=("пара: код $rc (ждали 0)")
  [[ "$(sha256sum < "$ex_outer")" == "$sum_before" ]] || bad+=("пара: exclude чужого репозитория изменён")
  collect < <(expect_texts "$out" "info/exclude не тронут: проект не корень репозитория")
  case_result "фб-ж)" "worktree: одна строка в общем exclude, status описи не видит; подкаталог чужого репо — exclude не тронут" ${bad[@]+"${bad[@]}"}
  part_end ) > "$PART_OUT" 2>&1 &

  # фб-з) harness.conf стенда без строки ключа, лишнее есть: код 0, снятие
  #   отложено (решение Ф-в 3), old.sh на месте, «не задан». Ловит: нет ключа —
  #   раскладка падает, молчит о лишнем или снимает без порога. Зелёным оставит:
  #   ключ из окружения при отсутствии в файле — по правилу config.py окружение
  #   старше только ключа, стоящего в файле.
  part_slot; ( ok_flag=1
  C=$(fb_stand fb-z "$A1/proj"); P="$C/proj"; bad=(${A1_BAD[@]+"${A1_BAD[@]}"})
  sed -i '/^LAYOUT_REMOVE_MAX_PERCENT=/d' "$C/harness.conf"
  n_key=$(grep -c 'LAYOUT_REMOVE_MAX_PERCENT' "$C/harness.conf" || true)
  [[ "$n_key" == 0 ]] || bad+=("стенд: строка ключа осталась в $C/harness.conf ($n_key)")
  rc=0; out=$(run_pkg "$FB/B/harness" "$C" 2>&1) || rc=$?
  [[ $rc -eq 0 ]] || bad+=("код $rc (ждали 0): $(tail -2 <<<"$out" | tr '\n' ' ')")
  collect < <(expect_texts "$out" "ключ LAYOUT_REMOVE_MAX_PERCENT не задан — отложено 1")
  grep -qE '^опись: в описи [0-9]+; снято 0;.*; отложено 1' <<<"$(summary_line "$out")" \
    || bad+=("нет «опись: в описи N; снято 0; … отложено 1»: $(summary_line "$out" | cut -c1-300)")
  [[ "$(git hash-object "$P/scripts/old.sh" 2>/dev/null || true)" == "$OLD_BLOB" ]] || bad+=("scripts/old.sh снят без ключа порога")
  case_result "фб-з)" "без ключа порога: код 0, снято 0, отложено 1, old.sh на месте, «не задан — отложено 1»" ${bad[@]+"${bad[@]}"}
  part_end ) > "$PART_OUT" 2>&1 &

  # фб-и) запретный список модуля описи ↔ LIVE_SETTINGS раскладчика, в обе
  #   стороны. Ловит: новое имя в LIVE_SETTINGS без яруса 1 (ляжет в опись и
  #   станет «снято»). Зелёным оставит: маска fnmatch на harness/config/* —
  #   именами она не считается; судит M12.
  part_slot; ( ok_flag=1
  bad=()
  collect < <(python3 -B - "$HERE/scripts/lib/layout_manifest.py" "$LIVE_NAMES" <<'PY'
import importlib.util, sys
from pathlib import Path
path, live = Path(sys.argv[1]), set(sys.argv[2].split())
if not live:
    print("LIVE_SETTINGS раскладчика пуст или не найден")
if not path.is_file():
    print(f"нет модуля {path}")
    sys.exit()
try:
    spec = importlib.util.spec_from_file_location("layout_manifest", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
except Exception as error:      # a broken module is a red case, not a trace
    print(f"модуль не загрузился: {type(error).__name__}: {error}")
    sys.exit()
data = getattr(module, "FORBIDDEN_NOT_LISTED", None)
if data is None:
    print("в модуле нет FORBIDDEN_NOT_LISTED")
    sys.exit()
def strings(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for item in value.values():
            yield from strings(item)
    else:
        for item in value:
            yield from strings(item)
prefix = "harness/config/"
names = {s[len(prefix):] for s in strings(data)
         if s.startswith(prefix) and not any(c in s for c in "*?[") and "/" not in s[len(prefix):] and s != prefix}
if not names:
    print("в FORBIDDEN_NOT_LISTED нет ни одного имени harness/config/* — сверять не с чем")
for name in sorted(live - names):
    print(f"LIVE_SETTINGS {name} не в запретном — ляжет в опись")
for name in sorted(names - live):
    print(f"harness/config/{name} в запретном, но не в LIVE_SETTINGS — раскладка его затирает")
PY
)
  case_result "фб-и)" "FORBIDDEN_NOT_LISTED (harness/config/*) == LIVE_SETTINGS, оба непусты" ${bad[@]+"${bad[@]}"}
  part_end ) > "$PART_OUT" 2>&1 &

  # фб-к) info/exclude записать нельзя (ревью кода Ф-б R1-01): файлы уже легли,
  #   поэтому раскладка обязана дойти до конца кодом 0 и назвать отказ словом.
  #   Ловит: отказ записи под set -e роняет раскладчик кодом 1 (update.py
  #   откатывает обновление из-за строки игнора), шаги после двери не идут.
  #   Зелёным оставит: отказ git rev-parse — судит пара фб-ж.
  part_slot; ( ok_flag=1
  C="$T/cases/fb-k"; mkdir -p "$C"; bad=()
  stand_git init -q "$C/proj" >/dev/null 2>&1 || bad+=("стенд: репозиторий не собран")
  ex_k="$C/proj/.git/info/exclude"
  if [[ $(id -u) -eq 0 ]]; then
    # root пишет и в файл без права записи: отказ ставим формой — info не каталог.
    rm -rf "$C/proj/.git/info"; printf 'не каталог\n' > "$C/proj/.git/info"; ex_k="$C/proj/.git/info"
  else
    mkdir -p "$(dirname "$ex_k")"; [[ -f "$ex_k" ]] || printf '# стенд\n' > "$ex_k"
    chmod 444 "$ex_k"
  fi
  sum_k=$(sha256sum < "$ex_k" 2>/dev/null || echo нет)
  make_stand_install "$C" "$C/proj"
  make_stand_conf "$C/harness.conf" "$C/копии"
  rc=0; out=$(run_pkg "$HERE" "$C" 2>&1) || rc=$?
  [[ $rc -eq 0 ]] || bad+=("код $rc (ждали 0): $(tail -2 <<<"$out" | tr '\n' ' ')")
  collect < <(expect_texts "$out" "info/exclude не тронут" "раскладка завершена: ")
  [[ -f "$C/proj/.layout-manifest" ]] || bad+=("описи нет — дверь не дошла, случай не судит exclude")
  [[ -f "$C/proj/.gitignore" ]] || bad+=("шаг после exclude не выполнен: .gitignore проекта не создан")
  [[ "$(sha256sum < "$ex_k" 2>/dev/null || echo нет)" == "$sum_k" ]] || bad+=("exclude без права записи изменён")
  chmod u+w "$ex_k" 2>/dev/null || true
  case_result "фб-к)" "info/exclude не записать: код 0, «info/exclude не тронут», раскладка завершена" ${bad[@]+"${bad[@]}"}
  part_end ) > "$PART_OUT" 2>&1 &

  # фб-к2) хуки commit-msg (n-6 хакатона) и post-commit: без первого суд
  #   хакатона по трейлеру Dev-Map в проекте не действует, без второго общий
  #   индекс отстаёт после коммита личным индексом. Ловит: строка ln пропала,
  #   цель не та, цель неисполняема, хук роняет обычный коммит. pre-commit-гейт стенда не
  #   предмет и снимается со стенда перед коммитом.
  part_slot; ( ok_flag=1
  C=$(fb_stand fb-k2); P="$C/proj"; bad=()
  stand_git init -q "$P" >/dev/null 2>&1 || bad+=("стенд: репозиторий не собран")
  rc=0; out=$(run_pkg "$HERE" "$C" 2>&1) || rc=$?
  [[ $rc -eq 0 ]] || bad+=("код $rc (ждали 0): $(tail -2 <<<"$out" | tr '\n' ' ')")
  link=$(readlink "$P/.git/hooks/commit-msg" 2>/dev/null || echo нет)
  [[ "$link" == ../../scripts/commit-msg-gate.sh ]] || bad+=(".git/hooks/commit-msg → «$link», ждали ../../scripts/commit-msg-gate.sh")
  [[ -x "$P/.git/hooks/commit-msg" && -f "$(readlink -f "$P/.git/hooks/commit-msg")" ]] || bad+=("цель commit-msg нет или неисполняема")
  link_pc=$(readlink "$P/.git/hooks/post-commit" 2>/dev/null || echo нет)
  [[ "$link_pc" == ../../scripts/post-commit-heal-index.sh ]] || bad+=(".git/hooks/post-commit → «$link_pc», ждали ../../scripts/post-commit-heal-index.sh")
  [[ -x "$P/.git/hooks/post-commit" && -f "$(readlink -f "$P/.git/hooks/post-commit")" ]] || bad+=("цель post-commit нет или неисполняема")
  rm -f "$P/.git/hooks/pre-commit"
  printf 'обычная правка\n' > "$P/hook-probe.md"
  stand_git -C "$P" add hook-probe.md >/dev/null 2>&1
  rc=0; out=$(HARNESS_INSTALL_CONF="$C/install.conf" HARNESS_CONF="$C/harness.conf" \
    stand_git -C "$P" commit -q -m "обычный коммит" 2>&1) || rc=$?
  [[ $rc -eq 0 && "$link" != нет ]] || bad+=("обычный коммит через хук commit-msg: код $rc $(tail -2 <<<"$out" | tr '\n' ' ')")
  case_result "фб-к2)" "хуки commit-msg и post-commit — симлинки на свои скрипты, цели исполняемы, обычный коммит проходит" ${bad[@]+"${bad[@]}"}
  part_end ) > "$PART_OUT" 2>&1 &

  # фб-л) пакет без panel/, vozmozhnosti/, README-ПЛАГИН.md и .claude-plugin/
  #   (ревью кода Ф-б R1-04): строки четырёх групп «источник не найден», в теле,
  #   «снято 0». Ловит: назначение plan_absent каталога без «/» (точное
  #   совпадение вместо префикса — 20 файлов возможностей в «снято», порог 25 %
  #   их пропустит), ветка без plan_absent. Зелёным оставит: группа без строк в
  #   описи — стенд требует строк каждой группы больше нуля.
  part_slot; ( ok_flag=1
  C=$(fb_stand fb-l "$A1/proj"); P="$C/proj"; bad=(${A1_BAD[@]+"${A1_BAD[@]}"})
  NOX="$FB/NoX"; mkdir -p "$NOX"
  cp -a "$FB/A/harness" "$NOX/harness"
  if [[ -d "$FB/A/UNIFIED" ]]; then cp -a "$FB/A/UNIFIED" "$NOX/UNIFIED"; fi
  rm -rf "$NOX/harness/panel" "$NOX/harness/vozmozhnosti" "$NOX/harness/README-ПЛАГИН.md" "$NOX/harness/.claude-plugin"
  manifest_body "$P" > "$C/тело-до"
  for pre in harness/panel/ harness/vozmozhnosti/ "harness/README-ПЛАГИН.md"$'\t' harness/.claude-plugin/; do
    n_pre=$(grep -c "^$pre" "$C/тело-до" || true)
    (( n_pre > 0 )) || bad+=("стенд: строк ${pre%$'\t'} в описи после пакета A 0 — предохранитель не судится")
  done
  rc=0; out=$(run_pkg "$NOX/harness" "$C" 2>&1) || rc=$?
  [[ $rc -eq 0 ]] || bad+=("код $rc (ждали 0): $(tail -2 <<<"$out" | tr '\n' ' ')")
  grep -qE '^опись: в описи [0-9]+; снято 0;' <<<"$(summary_line "$out")" || bad+=("нет «опись: в описи N; снято 0;»: $(summary_line "$out" | cut -c1-300)")
  collect < <(expect_texts "$out" "группа panel: источник не найден" "группа vozmozhnosti: источник не найден" \
                "группа plugin: источник не найден")
  manifest_body "$P" > "$C/тело-после"
  while IFS= read -r row; do
    grep -qxF "$row" "$C/тело-после" || bad+=("строка группы без источника выпала из тела: ${row%%$'\t'*}")
  done < <(grep -E '^(harness/panel/|harness/vozmozhnosti/|harness/README-ПЛАГИН\.md'$'\t''|harness/\.claude-plugin/)' "$C/тело-до" || true)
  case_result "фб-л)" "пакет без panel, vozmozhnosti, README-ПЛАГИН.md, .claude-plugin: снято 0, строки в теле, группы названы" ${bad[@]+"${bad[@]}"}
  part_end ) > "$PART_OUT" 2>&1 &

  # фб-м) коммит пакета в шапке описи (ревью кода Ф-б R1-07): копия пакета — свой
  #   репозиторий с коммитом → «# пакет <его sha>»; пара — копия внутри чужого
  #   репозитория → «# пакет -». Ловит: коммит пакета не вычисляется (всегда «-»),
  #   довод --package-commit не передан, взят sha чужого репозитория (сверка
  #   toplevel снята). Зелёным оставит: HEAD пакета с незакоммиченной правкой —
  #   шапка называет коммит, не дерево (так и задумано).
  part_slot; ( ok_flag=1
  C=$(fb_stand fb-m); P="$C/proj"; bad=()
  G="$FB/G"; mkdir -p "$G"; cp -a "$HERE" "$G/harness"
  # Главы рядом, как у пакета A: без них пустой проект не соберёт скилы (код 1 стенда).
  if [[ -d "$FB/A/UNIFIED" ]]; then cp -a "$FB/A/UNIFIED" "$G/UNIFIED"; fi
  sha_g=""
  { stand_git init -q "$G" && stand_git -C "$G" add -A && stand_git -C "$G" commit -q -m стенд; } >/dev/null 2>&1 \
    && sha_g=$(stand_git -C "$G" rev-parse HEAD 2>/dev/null) || bad+=("стенд: репозиторий пакета-копии не собран")
  [[ "$sha_g" =~ ^[0-9a-f]{40}$ ]] || bad+=("стенд: sha пакета-копии не получен: «$sha_g»")
  rc=0; out=$(run_pkg "$G/harness" "$C" 2>&1) || rc=$?
  [[ $rc -eq 0 ]] || bad+=("код $rc (ждали 0): $(tail -2 <<<"$out" | tr '\n' ' ')")
  line2=$(sed -n 2p "$P/.layout-manifest" 2>/dev/null || true)
  [[ -n "$sha_g" && "$line2" == "# пакет $sha_g" ]] || bad+=("вторая строка описи «$line2», ждали «# пакет $sha_g»")
  C2=$(fb_stand fb-m2); O="$FB/outer-pkg"; mkdir -p "$O/pkg"; cp -a "$HERE" "$O/pkg/harness"
  if [[ -d "$FB/A/UNIFIED" ]]; then cp -a "$FB/A/UNIFIED" "$O/pkg/UNIFIED"; fi
  sha_o=""
  { stand_git init -q "$O" && stand_git -C "$O" add -A && stand_git -C "$O" commit -q -m чужой; } >/dev/null 2>&1 \
    && sha_o=$(stand_git -C "$O" rev-parse HEAD 2>/dev/null) || bad+=("пара: чужой репозиторий не собран")
  rc=0; out=$(run_pkg "$O/pkg/harness" "$C2" 2>&1) || rc=$?
  [[ $rc -eq 0 ]] || bad+=("пара: код $rc (ждали 0)")
  line2=$(sed -n 2p "$C2/proj/.layout-manifest" 2>/dev/null || true)
  [[ "$line2" == "# пакет -" ]] || bad+=("пара: пакет внутри чужого репозитория — вторая строка «$line2», ждали «# пакет -» (чужой sha ${sha_o:0:12})")
  case_result "фб-м)" "коммит пакета: свой репозиторий — «# пакет <sha>», внутри чужого — «# пакет -»" ${bad[@]+"${bad[@]}"}
  part_end ) > "$PART_OUT" 2>&1 &
}
