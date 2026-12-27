# shellcheck shell=bash
# Часть раскладчика пакета: самотест, случаи фв: снятие по описи, журнал «снят», замок на весь прогон.
# Подключает layout_parts.sh; сама по себе не запускается.

layout_selftest_removal() {
  # ══ Ф-в: снятие по описи, журнал «снят», замок на весь прогон — фв-а…фв-и ══
  # Стенд каждого случая — копия проекта после пакета A ($A1) со своим
  # harness.conf и своим LOG_DIR (install.conf стенда: <стенд>/log). Порог —
  # "100" строкой в harness.conf стенда (кроме фв-и): снятие ждётся. Опись и
  # журнал судит помощник probe_tool.py своим разбором, не модулем описи.
  cat > "$FB/probe_tool.py" <<'PY'
import fcntl, hashlib, os, sys, time
from pathlib import Path

def blob(path):
    data = path.read_bytes()
    return hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()

def sections(project):
    path = Path(project) / ".layout-manifest"
    lines = path.read_text(encoding="utf-8").split("\n") if path.is_file() else []
    cut = lines.index("# оставлено") if "# оставлено" in lines else len(lines)
    return lines[2:cut], lines[cut + 1:]

def body_paths(project):
    return {f[2] for f in (line.split("\t") for line in sections(project)[0]) if len(f) == 3}

def tree(project):
    """(путь, blob) файлов в корнях укладки — первых компонентах путей тела описи."""
    root = Path(project)
    for top in sorted({p.split("/", 1)[0] for p in body_paths(project) if "/" in p}):
        for dirpath, dirs, files in os.walk(root / top):
            # __pycache__ рождают питоновские шаги после двери, не снятие.
            dirs[:] = [d for d in dirs if d != "__pycache__"]
            for name in files:
                path = Path(dirpath) / name
                mark = "->" + os.readlink(path) if path.is_symlink() else blob(path)
                yield str(path.relative_to(root)), mark

def pairs(project):
    for rel, mark in sorted(tree(project)):
        print(f"{rel}\t{mark}")

def outside(project):
    listed = body_paths(project)
    for rel, mark in sorted(tree(project)):
        if rel not in listed:
            print(f"{rel}\t{mark}")

def kept(project):
    for line in sections(project)[1]:
        if line:
            print(line)

def journal(path, rel, want_blob):
    """Беды строками: «снят <blob> - <путь>» до «готово», итог считает снятие."""
    j = Path(path)
    if not j.is_file():
        print(f"журнала {j} нет")
        return
    rows = [l.split("\t") for l in j.read_text(encoding="utf-8").splitlines() if l and not l.startswith("#")]
    at = [i for i, r in enumerate(rows) if r == ["снят", want_blob, "-", rel]]
    done = [i for i, r in enumerate(rows) if r == ["готово", "-", "-", rel]]
    if not at:
        print(f"в журнале нет «снят {want_blob[:12]}… - {rel}»")
    if not done:
        print(f"в журнале нет «готово - - {rel}»")
    if at and done and not any(d > at[0] for d in done):
        print(f"«готово» {rel} раньше «снят» — строка после действия")
    acts = sum(1 for r in rows if r[0] in ("перекрыт", "положен-новый", "снят"))
    last = rows[-1] if rows else [""]
    if last[0] != "итог" or len(last) != 4:
        print(f"последняя строка журнала не «итог»: {last}")
    elif last[3] != str(acts):
        print(f"итог {last[3]}, а строк перекрыт+положен-новый+снят {acts}")

def holder(lock, ready, release):
    """Держит flock на файле, пока не появится release (не дольше 30 с)."""
    Path(lock).parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(lock, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o644)
    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    Path(ready + ".tmp").write_text(str(os.getpid()), encoding="utf-8")
    os.replace(ready + ".tmp", ready)
    for _ in range(300):
        if Path(release).exists():
            return
        time.sleep(0.1)

{"pairs": pairs, "outside": outside, "kept": kept, "journal": journal,
 "holder": holder}[sys.argv[1]](*sys.argv[2:])
PY
  probe_tool() { python3 -B "$FB/probe_tool.py" "$@"; }
  set_conf_key() {  # $1=harness.conf стенда $2=ключ $3=значение|--drop → беды строками
    local file="$1" key="$2" n
    sed -i "/^$key=/d" "$file"
    [[ "$3" == --drop ]] || printf '%s="%s"\n' "$key" "$3" >> "$file"
    n=$(grep -c "^$key=" "$file" || true)
    if [[ "$3" == --drop ]]; then
      [[ "$n" == 0 ]] || printf 'стенд: строка %s осталась в %s (%s)\n' "$key" "$file" "$n"
    else
      [[ "$n" == 1 ]] || printf 'стенд: строк %s в %s — %s (ждали 1)\n' "$key" "$file" "$n"
    fi
    return 0
  }
  archive_list() {  # $1=стенд → каталоги архивов стенда, по строке
    { find "$1/копии/раскладка" -mindepth 1 -maxdepth 1 -type d 2>/dev/null || true; } | LC_ALL=C sort
  }
  new_archive() {  # $1=список архивов «до» $2=стенд → архивы, появившиеся после
    LC_ALL=C comm -13 <(printf '%s\n' "$1" | LC_ALL=C sort) <(archive_list "$2")
  }
  archive_files() {  # $1=каталог архива → пути в его files/, по строке
    [[ -d "$1/files" ]] || return 0
    { find "$1/files" -type f -printf '%P\n' || true; } | LC_ALL=C sort
  }
  wait_file() {  # $1=файл $2=предел в десятых секунды → 0, когда файл непуст
    local i
    for ((i = 0; i < $2; i++)); do [[ -s "$1" ]] && return 0; sleep 0.1; done
    return 1
  }
  seconds_since() {  # $1=метка date +%s.%N → прошло секунд, одна цифра после точки
    awk -v a="$1" -v b="$(date +%s.%N)" 'BEGIN { printf "%.1f", b - a }'
  }
  # Держатель назван В СТРОКЕ маркера (update.py отдаёт владельцу только её) и только
  # он: раскладчик, не закрывший свой дескриптор, назвал бы держателем себя и расспрос.
  holder_in_marker() {  # $1=вывод $2=pid держателя → беда строкой
    local marker named
    marker=$(grep -m1 -F 'РАСКЛАДКА НЕ НАЧАТА: идёт другая раскладка' <<<"$1" || true)
    named=$(sed -n 's/.*держатель \([0-9][0-9, ]*\).*/\1/p' <<<"$marker" \
              | tr -cs '0-9' '\n' | sed '/^$/d' | LC_ALL=C sort -u | tr '\n' ' ' || true)
    [[ "$named" == "$2 " ]] || printf 'строка маркера называет держателей «%s» (ждали ровно %s): %s\n' \
      "${named% }" "$2" "${marker:-строки маркера нет}"
    return 0
  }
  kept_part() {  # $1=строка сводки → часть «оставлено …» до «; уже не было»
    sed -n 's/.*; \(оставлено [^;]*\);.*/\1/p' <<<"$1"
  }
  # R — пакет A без scripts/old.sh: единственное отличие от A — снятие, так что
  # архив нужен только ради него (фв-г, фв-д).
  mkdir -p "$FB/R"
  cp -a "$FB/A/harness" "$FB/R/harness"
  if [[ -d "$FB/A/UNIFIED" ]]; then cp -a "$FB/A/UNIFIED" "$FB/R/UNIFIED"; fi
  rm -f "$FB/R/harness/scripts/old.sh"

  # фв-а) A → B: old.sh перенесён в files/ архива с прежними blob и режимом, в
  #   проекте его нет, журнал «снят» ДО «готово», итог считает снятие; чужой
  #   scripts/own-local.sh вне описи цел. Ловит: mv → rm (копии нет); «снят»
  #   после переноса; снятие вне итога; снят файл вне описи. Зелёным оставит:
  #   обрыв между строкой «снят» и переносом — судит фв-г′).
  part_slot; ( ok_flag=1
  C=$(fb_stand fv-a "$A1/proj"); P="$C/proj"; bad=(${A1_BAD[@]+"${A1_BAD[@]}"})
  collect < <(set_conf_key "$C/harness.conf" LAYOUT_REMOVE_MAX_PERCENT 100)
  printf '#!/bin/sh\n# свой скрипт этой установки, вне описи\n' > "$P/scripts/own-local.sh"
  own_blob=$(git hash-object "$P/scripts/own-local.sh")
  old_mode=$(stat -c %a "$P/scripts/old.sh" 2>/dev/null || echo нет)
  before=$(archive_list "$C")
  rc=0; out=$(run_pkg "$FB/B/harness" "$C" 2>&1) || rc=$?
  [[ $rc -eq 0 ]] || bad+=("код $rc (ждали 0): $(tail -2 <<<"$out" | tr '\n' ' ')")
  [[ ! -e "$P/scripts/old.sh" ]] || bad+=("scripts/old.sh остался в проекте")
  [[ "$(git hash-object "$P/scripts/own-local.sh" 2>/dev/null || true)" == "$own_blob" ]] \
    || bad+=("чужой scripts/own-local.sh вне описи изменён или снят")
  arch=$(new_archive "$before" "$C")
  n_arch=$(grep -c . <<<"$arch" || true)
  if [[ "$n_arch" != 1 ]]; then
    bad+=("новых архивов $n_arch (ждали 1)")
  else
    copy="$arch/files/scripts/old.sh"
    if [[ -f "$copy" ]]; then
      [[ "$(git hash-object "$copy")" == "$OLD_BLOB" ]] || bad+=("blob files/scripts/old.sh не равен прежнему")
      [[ "$(stat -c %a "$copy")" == "$old_mode" ]] || bad+=("режим files/scripts/old.sh $(stat -c %a "$copy") (был $old_mode)")
    else
      bad+=("files/scripts/old.sh в архиве нет — файл снят без копии")
    fi
    collect < <(probe_tool journal "$arch/journal.tsv" scripts/old.sh "$OLD_BLOB")
  fi
  collect < <(expect_texts "$out" "снято 1: scripts/old.sh")
  case_result "фв-а)" "A → B: old.sh в files/ архива (blob, режим), в проекте нет, «снят» до «готово», итог с ним; чужой файл цел" ${bad[@]+"${bad[@]}"}
  part_end ) > "$PART_OUT" 2>&1 &

  # фв-б) остальные состояния пути из «лишнего» — по стенду на каждое («снят» —
  #   фв-а, «правлен здесь» — фв-в).
  # б1) ссылки в описи: ln.sh → файл вне проекта; sub → каталог вне проекта;
  #   sub2 → scripts/real ВНУТРИ проекта. Пакет A: лишнее — только они. Ловит:
  #   снят суд realpath родителя (перенос sub/x.sh унёс бы файл вне проекта);
  #   «внутри проекта» вместо «равен» (перенос sub2/x.sh унёс бы scripts/real/x.sh).
  #   Зелёным оставит: fifo/каталог на месте пути описи — судят M и D40.
  part_slot; ( ok_flag=1
  C=$(fb_stand fv-b1 "$A1/proj"); P="$C/proj"; bad=(${A1_BAD[@]+"${A1_BAD[@]}"})
  collect < <(set_conf_key "$C/harness.conf" LAYOUT_REMOVE_MAX_PERCENT 100)
  printf 'цель вне проекта\n' > "$C/цель-вне"
  ln -s "$C/цель-вне" "$P/scripts/ln.sh"
  mkdir -p "$C/вне" "$P/scripts/real"
  printf '#!/bin/sh\necho вне\n' > "$C/вне/x.sh"
  ln -s "$C/вне" "$P/scripts/sub"
  printf '#!/bin/sh\necho real\n' > "$P/scripts/real/x.sh"
  ln -s real "$P/scripts/sub2"
  links=(scripts/ln.sh scripts/sub/x.sh scripts/sub2/x.sh)
  python3 -B "$FB/manifest.py" add "$P" scripts/ln.sh scripts scripts/sub/x.sh scripts scripts/sub2/x.sh scripts \
    || bad+=("стенд: строки ссылок в опись не дописаны")
  sums_before=$(git hash-object "$C/цель-вне" "$C/вне/x.sh" "$P/scripts/real/x.sh" | tr '\n' ' ')
  targets_before=$(readlink "$P/scripts/ln.sh" "$P/scripts/sub" "$P/scripts/sub2" | tr '\n' ' ')
  rc=0; out=$(run_pkg "$FB/A/harness" "$C" 2>&1) || rc=$?
  [[ $rc -eq 0 ]] || bad+=("код $rc (ждали 0): $(tail -2 <<<"$out" | tr '\n' ' ')")
  [[ "$(git hash-object "$C/цель-вне" "$C/вне/x.sh" "$P/scripts/real/x.sh" 2>/dev/null | tr '\n' ' ')" == "$sums_before" ]] \
    || bad+=("цели ссылок или scripts/real/x.sh изменились либо исчезли")
  [[ "$(readlink "$P/scripts/ln.sh" "$P/scripts/sub" "$P/scripts/sub2" 2>/dev/null | tr '\n' ' ')" == "$targets_before" ]] \
    || bad+=("ссылки scripts/ln.sh, scripts/sub, scripts/sub2 не на месте")
  line=$(summary_line "$out")
  grep -qE '^опись: в описи [0-9]+; снято 0;' <<<"$line" || bad+=("нет «опись: в описи N; снято 0;»: $(cut -c1-300 <<<"$line")")
  kept_now=$(kept_part "$line")
  [[ "$kept_now" == "оставлено 3:"* ]] || bad+=("в сводке не «оставлено 3: …»: «$kept_now»")
  probe_tool kept "$P" > "$C/оставлено"
  for rel in "${links[@]}"; do
    grep -qF "$rel" <<<"$kept_now" || bad+=("$rel не назван в «оставлено» сводки")
    grep -qF "$rel" "$C/оставлено" || bad+=("$rel нет в секции «# оставлено» описи")
  done
  archived=$(find "$C/копии/раскладка" -path '*/files/scripts/*' \( -name ln.sh -o -path '*/files/scripts/sub*' -o -path '*/files/scripts/real/*' \) 2>/dev/null | head -3 || true)
  [[ -z "$archived" ]] || bad+=("в архиве путь ссылки или её цели: $(tr '\n' ' ' <<<"$archived")")
  case_result "фв-б)" "1 ссылки: ln.sh, sub (вне), sub2 (внутри) не тронуты, цели побайтно прежние, «оставлено 3» в сводке и описи" ${bad[@]+"${bad[@]}"}
  part_end ) > "$PART_OUT" 2>&1 &

  # б2) уже нет: old.sh удалён из проекта до раскладки B. Ловит: исчезнувший
  #   путь выбывает молча (нет числа «уже не было» в сводке); засчитан в «снято».
  #   Зелёным оставит: путь, исчезнувший МЕЖДУ ходом 1 и переносом, — решение (д), D40.
  part_slot; ( ok_flag=1
  C=$(fb_stand fv-b2 "$A1/proj"); P="$C/proj"; bad=(${A1_BAD[@]+"${A1_BAD[@]}"})
  collect < <(set_conf_key "$C/harness.conf" LAYOUT_REMOVE_MAX_PERCENT 100)
  rm -f "$P/scripts/old.sh"
  rc=0; out=$(run_pkg "$FB/B/harness" "$C" 2>&1) || rc=$?
  [[ $rc -eq 0 ]] || bad+=("код $rc (ждали 0): $(tail -2 <<<"$out" | tr '\n' ' ')")
  collect < <(expect_texts "$out" "уже не было: scripts/old.sh")
  line=$(summary_line "$out")
  grep -qE '^опись: в описи [0-9]+; снято 0;.*; уже не было 1( |;|$)' <<<"$line" \
    || bad+=("нет «опись: … снято 0; … уже не было 1»: $(cut -c1-300 <<<"$line")")
  if grep -q "^scripts/old.sh"$'\t' <(manifest_body "$P"); then bad+=("исчезнувший scripts/old.sh остался в теле описи"); fi
  case_result "фв-б)" "2 уже нет: «уже не было: scripts/old.sh», в сводке «уже не было 1», снято 0, вне тела" ${bad[@]+"${bad[@]}"}
  part_end ) > "$PART_OUT" 2>&1 &

  # б3) не снимается: scripts/hooks/guard_bash.py убран из пакета (Ag), ярус 2
  #   запретного. Ловит: запретное снимается переносом. Зелёным оставит: ярус 1
  #   (STATE.md, память/) — его строки вон из тела ещё в Ф-б, судит фб-е и M8.
  part_slot; ( ok_flag=1
  C=$(fb_stand fv-b3 "$A1/proj"); P="$C/proj"; bad=(${A1_BAD[@]+"${A1_BAD[@]}"})
  collect < <(set_conf_key "$C/harness.conf" LAYOUT_REMOVE_MAX_PERCENT 100)
  g_blob=$(git hash-object "$P/scripts/hooks/guard_bash.py" 2>/dev/null || echo нет)
  rc=0; out=$(run_pkg "$FB/Ag/harness" "$C" 2>&1) || rc=$?
  [[ $rc -eq 0 ]] || bad+=("код $rc (ждали 0): $(tail -2 <<<"$out" | tr '\n' ' ')")
  collect < <(expect_texts "$out" "не снимается: scripts/hooks/guard_bash.py")
  grep -qE '^опись: в описи [0-9]+; снято 0;' <<<"$(summary_line "$out")" || bad+=("нет «опись: в описи N; снято 0;»: $(summary_line "$out" | cut -c1-300)")
  [[ "$(git hash-object "$P/scripts/hooks/guard_bash.py" 2>/dev/null || true)" == "$g_blob" ]] || bad+=("scripts/hooks/guard_bash.py снят или изменён")
  [[ -z "$(find "$C/копии/раскладка" -path '*/files/scripts/hooks/guard_bash.py' 2>/dev/null || true)" ]] || bad+=("guard_bash.py лёг в архив — снятие было")
  case_result "фв-б)" "3 не снимается: guard_bash.py убран из пакета — назван, на месте, снято 0" ${bad[@]+"${bad[@]}"}
  part_end ) > "$PART_OUT" 2>&1 &

  # фв-в) old.sh правлен здесь на 1 байт → на месте, «оставлено 1: scripts/old.sh»
  #   в сводке и в секции описи; вторая раскладка B снова его называет. Ловит:
  #   сверка blob выкинута (правленое снято); «оставлено» не пишется в опись —
  #   вторая сводка молчит. Зелёным оставит: правка, откаченная к blob описи, —
  #   судит M17 (R1-11).
  part_slot; ( ok_flag=1
  C=$(fb_stand fv-v "$A1/proj"); P="$C/proj"; bad=(${A1_BAD[@]+"${A1_BAD[@]}"})
  collect < <(set_conf_key "$C/harness.conf" LAYOUT_REMOVE_MAX_PERCENT 100)
  printf 'x' >> "$P/scripts/old.sh"
  edited=$(git hash-object "$P/scripts/old.sh")
  for n in 1 2; do
    rc=0; out=$(run_pkg "$FB/B/harness" "$C" 2>&1) || rc=$?
    [[ $rc -eq 0 ]] || bad+=("прогон $n: код $rc (ждали 0): $(tail -2 <<<"$out" | tr '\n' ' ')")
    line=$(summary_line "$out")
    grep -qE '^опись: в описи [0-9]+; снято 0;' <<<"$line" || bad+=("прогон $n: нет «снято 0»: $(cut -c1-300 <<<"$line")")
    [[ "$(kept_part "$line")" == "оставлено 1: scripts/old.sh" ]] || bad+=("прогон $n: в сводке «$(kept_part "$line")», ждали «оставлено 1: scripts/old.sh»")
    [[ "$(git hash-object "$P/scripts/old.sh" 2>/dev/null || true)" == "$edited" ]] || bad+=("прогон $n: правленый scripts/old.sh снят или изменён")
    probe_tool kept "$P" | grep -qF scripts/old.sh || bad+=("прогон $n: scripts/old.sh нет в секции «# оставлено» описи")
  done
  case_result "фв-в)" "правка old.sh на 1 байт: на месте, «оставлено 1: scripts/old.sh» в сводке и описи, дважды" ${bad[@]+"${bad[@]}"}
  part_end ) > "$PART_OUT" 2>&1 &

  # фв-г) нет места: R (A без old.sh), журнал архива → /dev/full → код 3,
  #   «No space left on device», old.sh на месте, опись побайтно прежняя; пара —
  #   тот же стенд с годным архивом снимает old.sh. Ловит: снятие без журнала
  #   (архив не открывается ради снятия); беда журнала проглочена. Зелёным
  #   оставит: короткая запись журнала — судит D4 двери.
  part_slot; ( ok_flag=1
  C=$(fb_stand fv-g "$A1/proj"); P="$C/proj"; bad=(${A1_BAD[@]+"${A1_BAD[@]}"})
  collect < <(set_conf_key "$C/harness.conf" LAYOUT_REMOVE_MAX_PERCENT 100)
  mkdir -p "$C/копии/раскладка/г"
  ln -s /dev/full "$C/копии/раскладка/г/journal.tsv"
  man_sum=$(sha256sum < "$P/.layout-manifest" 2>/dev/null || echo нет)
  project_snapshot "$P" > "$C/до"
  rc=0; out=$(run_pkg "$FB/R/harness" "$C" HARNESS_LAYOUT_ARCHIVE="$C/копии/раскладка/г" 2>&1) || rc=$?
  project_snapshot "$P" > "$C/после"
  [[ $rc -eq 3 ]] || bad+=("код $rc (ждали 3)")
  collect < <(expect_texts "$out" "РАСКЛАДКА НЕ НАЧАТА" "No space left on device")
  collect < <(forbid_texts "$out" "раскладка завершена")
  collect < <(snapshot_diff "$C/до" "$C/после")
  [[ "$(sha256sum < "$P/.layout-manifest" 2>/dev/null || echo нет)" == "$man_sum" ]] || bad+=("опись изменилась")
  [[ -f "$P/scripts/old.sh" ]] || bad+=("scripts/old.sh снят при недоступном журнале")
  rc=0; out=$(run_pkg "$FB/R/harness" "$C" HARNESS_LAYOUT_ARCHIVE="$C/копии/раскладка/г2" 2>&1) || rc=$?
  [[ $rc -eq 0 ]] || bad+=("пара с годным архивом: код $rc (ждали 0)")
  [[ ! -e "$P/scripts/old.sh" && -f "$C/копии/раскладка/г2/files/scripts/old.sh" ]] \
    || bad+=("пара с годным архивом: old.sh не перенесён в г2/files/ — случай судил бы пустое")
  case_result "фв-г)" "журнал на /dev/full при снятии → код 3, ENOSPC назван, old.sh и опись прежние; пара снимает" ${bad[@]+"${bad[@]}"}
  part_end ) > "$PART_OUT" 2>&1 &

  # фв-г′) обрыв: B5 снимает 5, HARNESS_LAYOUT_KILL_AFTER_WRITE=1 — укладывать
  #   нечего, первая запись — первое снятие. Каждый исчезнувший путь назван «снят»
  #   и лежит в files/ с прежним blob; исчез ровно один. Ловит: строка «снят»
  #   после переноса; перенос до открытия журнала. Зелёным оставит: убийство
  #   между os.replace и unlink при разных ФС — судит D35.
  part_slot; ( ok_flag=1
  C=$(fb_stand fv-g2 "$A1/proj"); P="$C/proj"; bad=(${A1_BAD[@]+"${A1_BAD[@]}"})
  collect < <(set_conf_key "$C/harness.conf" LAYOUT_REMOVE_MAX_PERCENT 100)
  project_snapshot "$P" > "$C/до"
  rc=0; out=$(run_pkg "$FB/B5/harness" "$C" HARNESS_LAYOUT_ARCHIVE="$C/копии/раскладка/гк" \
                HARNESS_LAYOUT_KILL_AFTER_WRITE=1 2>&1) || rc=$?
  project_snapshot "$P" > "$C/после"
  [[ $rc -eq 137 ]] || bad+=("код $rc (ждали 137 — SIGKILL пробной двери на первом снятии)")
  collect < <(python3 -B - "$C/до" "$C/после" "$C/копии/раскладка/гк" "${five[@]}" <<'PY'
import hashlib, sys
from pathlib import Path
def files(snap):
    out = {}
    for line in Path(snap).read_text(encoding="utf-8").splitlines():
        path, kind, _ino, _mode, blob = line.split("\t")
        if kind == "f":
            out[path] = blob
    return out
before, after, archive, five = files(sys.argv[1]), files(sys.argv[2]), Path(sys.argv[3]), sys.argv[4:]
gone = sorted(set(before) - set(after))
if len(gone) != 1:
    print(f"исчезло путей {len(gone)} (ждали 1 — обрыв на первом снятии): {gone[:5]}")
if set(gone) - set(five):
    print(f"исчезли пути вне пяти убранных из пакета: {sorted(set(gone) - set(five))[:3]}")
journal = archive / "journal.tsv"
rows = [l.split("\t") for l in journal.read_text(encoding="utf-8").splitlines()
        if l and not l.startswith("#")] if journal.is_file() else []
if not journal.is_file():
    print(f"журнала {journal} нет")
named = {r[3] for r in rows if len(r) == 4 and r[0] == "снят"}
for rel in gone:
    if rel not in named:
        print(f"{rel} исчез из проекта без строки «снят»")
    copy = archive / "files" / rel
    if not copy.is_file():
        print(f"{rel} исчез, а files/{rel} нет — файл потерян")
        continue
    data = copy.read_bytes()
    if hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest() != before[rel]:
        print(f"files/{rel}: blob не равен прежнему")
if any(r[0] == "итог" for r in rows):
    print("в журнале оборванного прогона есть «итог»")
PY
)
  case_result "фв-г′)" "обрыв на первом снятии: исчез один путь, у него «снят» и копия в files/ с прежним blob" ${bad[@]+"${bad[@]}"}
  part_end ) > "$PART_OUT" 2>&1 &

  # фв-д) BACKUP_DIR внутри обычного файла, R снимает old.sh → код 3, «архив
  #   недоступен» с причиной ОС, проект прежний; пара — годный каталог копий
  #   снимает. Ловит: снятие без архива; беда архива ради снятия не в ходе 1
  #   (половина укладки до отказа). Зелёным оставит: архив пропал между ходом 1
  #   и переносом — окно секунд, D34.
  part_slot; ( ok_flag=1
  C=$(fb_stand fv-d "$A1/proj"); P="$C/proj"; bad=(${A1_BAD[@]+"${A1_BAD[@]}"})
  : > "$C/файл"
  make_stand_conf "$C/harness.conf" "$C/файл/копии"
  collect < <(set_conf_key "$C/harness.conf" LAYOUT_REMOVE_MAX_PERCENT 100)
  project_snapshot "$P" > "$C/до"
  rc=0; out=$(run_pkg "$FB/R/harness" "$C" 2>&1) || rc=$?
  project_snapshot "$P" > "$C/после"
  [[ $rc -eq 3 ]] || bad+=("код $rc (ждали 3)")
  collect < <(expect_texts "$out" "РАСКЛАДКА НЕ НАЧАТА" "архив недоступен" "Not a directory" "scripts/old.sh")
  collect < <(snapshot_diff "$C/до" "$C/после")
  make_stand_conf "$C/harness.conf" "$C/копии"
  collect < <(set_conf_key "$C/harness.conf" LAYOUT_REMOVE_MAX_PERCENT 100)
  rc=0; out=$(run_pkg "$FB/R/harness" "$C" 2>&1) || rc=$?
  [[ $rc -eq 0 && ! -e "$P/scripts/old.sh" ]] || bad+=("пара с годным каталогом копий: код $rc, old.sh $([[ -e "$P/scripts/old.sh" ]] && echo на месте || echo снят) (ждали 0 и снят)")
  case_result "фв-д)" "BACKUP_DIR внутри файла при снятии → код 3, «архив недоступен: … Not a directory», проект прежний; пара снимает" ${bad[@]+"${bad[@]}"}
  part_end ) > "$PART_OUT" 2>&1 &

  # фв-е) порождённые: файлы корней укладки ВНЕ описи (скилы генератора,
  #   .установлено, *.lock) до и после раскладки B — то же множество (путь, blob),
  #   и оно непусто; снятие при этом было. Ловит: снятие по «нет в плане» вместо
  #   «есть в описи»; rmdir/перенос задевает соседей. Зелёным оставит: порождённый
  #   файл, чей путь совпал со строкой описи, — такой путь опись не отличит.
  part_slot; ( ok_flag=1
  C=$(fb_stand fv-e "$A1/proj"); P="$C/proj"; bad=(${A1_BAD[@]+"${A1_BAD[@]}"})
  collect < <(set_conf_key "$C/harness.conf" LAYOUT_REMOVE_MAX_PERCENT 100)
  : > "$P/harness/vozmozhnosti/mobilnaya-razrabotka/.установлено"
  printf 'занят\n' > "$P/scripts/hooks/state.lock"
  # Метка включает скилы возможности: генератор добавит их на ПЕРВОЙ раскладке
  # после метки. Добавленное до снимка «до» — не дело снятия.
  rc=0; out=$(run_pkg "$FB/A/harness" "$C" 2>&1) || rc=$?
  [[ $rc -eq 0 ]] || bad+=("стенд: раскладка A после метки — код $rc")
  probe_tool outside "$P" > "$C/вне-до"
  for want in harness/vozmozhnosti/mobilnaya-razrabotka/.установлено scripts/hooks/state.lock; do
    grep -q "^$want"$'\t' "$C/вне-до" || bad+=("стенд: $want не среди файлов вне описи — множество не то")
  done
  grep -q '^harness/skills/' "$C/вне-до" || bad+=("стенд: скилов генератора нет среди файлов вне описи — пустое множество не доказательство")
  rc=0; out=$(run_pkg "$FB/B/harness" "$C" 2>&1) || rc=$?
  [[ $rc -eq 0 ]] || bad+=("код $rc (ждали 0): $(tail -2 <<<"$out" | tr '\n' ' ')")
  [[ ! -e "$P/scripts/old.sh" ]] || bad+=("снятия не было (old.sh на месте) — сохранность порождённых не судима")
  probe_tool outside "$P" > "$C/вне-после"
  n_diff=$(diff "$C/вне-до" "$C/вне-после" | grep -c '^[<>]' || true)
  (( n_diff == 0 )) || bad+=("множество вне описи изменилось ($n_diff строк): $(diff "$C/вне-до" "$C/вне-после" | grep '^[<>]' | head -3 | cut -f1 | tr '\n' ' ' || true)")
  case_result "фв-е)" "порождённые вне описи ($(wc -l < "$C/вне-до") файлов: скилы, .установлено, state.lock) до и после снятия равны" ${bad[@]+"${bad[@]}"}
  part_end ) > "$PART_OUT" 2>&1 &

  # фв-ж) замок на весь прогон и пропуск update.lock. Стенды — свой LOG_DIR
  #   (<стенд>/log из install.conf стенда), ключ ожидания строкой harness.conf.
  # 4 (первым: остальные части опираются на «свой LOG_DIR»). LOG_DIR и
  #   LAYOUT_LOCK_WAIT_SEC окружения вызывающего (как у смены) не доходят до
  #   стенда; после раскладки layout.lock стенда есть и свободен; update.lock
  #   проверкой не создан. Ловит: LOG_DIR= снят из run_pkg/run_stand (стенд взял
  #   бы живой locks/); замок с -o или утёкший в долгоживущее; проверка
  #   update.lock открывает с O_CREAT. Зелёным оставит: утечка в процесс, который
  #   переживает раскладку на секунды (не насовсем), — судит часть 5.
  part_slot; ( ok_flag=1
  C=$(fb_stand fv-zh4 "$A1/proj"); P="$C/proj"; bad=(${A1_BAD[@]+"${A1_BAD[@]}"})
  collect < <(set_conf_key "$C/harness.conf" LAYOUT_LOCK_WAIT_SEC 5)
  rc=0; out=$(LOG_DIR="$C/чужой-log" LAYOUT_LOCK_WAIT_SEC=abc run_pkg "$FB/A/harness" "$C" 2>&1) || rc=$?
  [[ $rc -eq 0 ]] || bad+=("код $rc (ждали 0): $(tail -2 <<<"$out" | tr '\n' ' ')")
  [[ ! -e "$C/чужой-log" ]] || bad+=("LOG_DIR вызывающего дошёл до стенда: создан $C/чужой-log")
  collect < <(forbid_texts "$out" "не число: abc")
  lockf="$C/log/locks/layout.lock"
  if [[ -f "$lockf" ]]; then
    frc=0; flock -n "$lockf" true || frc=$?
    [[ $frc -eq 0 ]] || bad+=("после выхода раскладчика flock -n $lockf → $frc: замок утёк")
  else
    bad+=("замка $lockf нет — раскладка шла без своего замка")
  fi
  [[ ! -e "$C/log/locks/update.lock" ]] || bad+=("проверка update.lock создала файл $C/log/locks/update.lock")
  C2=$(new_case fv-zh4s)
  rc=0; out=$(LOG_DIR="$C2/чужой-log" run_stand "$C2/install.conf" "$C2/harness.conf" 2>&1) || rc=$?
  [[ $rc -eq 0 ]] || bad+=("run_stand: код $rc (ждали 0)")
  [[ ! -e "$C2/чужой-log" ]] || bad+=("run_stand: LOG_DIR вызывающего дошёл до стенда")
  [[ -f "$C2/log/locks/layout.lock" ]] || bad+=("run_stand: замка $C2/log/locks/layout.lock нет")
  case_result "фв-ж)" "4: свой LOG_DIR стенда (окружение не доходит), layout.lock свободен после раскладки, update.lock не создан" ${bad[@]+"${bad[@]}"}
  part_end ) > "$PART_OUT" 2>&1 &


  # 2. Держатель update.lock — предок: НЕИЗМЕНЁННЫЙ update.py пакета импортирован
  #   как есть, внутри его _замок_постановки() две раскладки subprocess.run
  #   (как _разложить_пакет) → обе код 0, каждая называет предка-держателя. Ловит:
  #   отказ любому держателю; пропуск по переменной окружения. Зелёным оставит:
  #   держатель в другом пространстве pid (контейнер) — «не найден», L7.
  part_slot; ( ok_flag=1
  C=$(fb_stand fv-zh2 "$A1/proj"); P="$C/proj"; bad=(${A1_BAD[@]+"${A1_BAD[@]}"})
  out=$(env HARNESS_INSTALL_CONF="$C/install.conf" HARNESS_CONF="$C/harness.conf" LOG_DIR="$C/log" \
          BACKUP_DIR= LAYOUT_LOCK_WAIT_SEC= LAYOUT_REMOVE_MAX_PERCENT= \
          python3 -B - "$HERE/scripts/update.py" "$FB/A/harness" 2>&1 <<'PY'
import importlib.util, os, subprocess, sys
update_py, package = sys.argv[1:3]
spec = importlib.util.spec_from_file_location("update_under_probe", update_py)
update = importlib.util.module_from_spec(spec)
spec.loader.exec_module(update)
child_env = dict(os.environ, HARNESS_SELFTEST="1")
with update._замок_постановки() as taken:
    print(f"замок постановки взят: {taken}; держатель {os.getpid()}")
    for n in (1, 2):
        done = subprocess.run(["bash", os.path.join(package, "razlozhit-harnes.sh")], env=child_env,
                              capture_output=True, text=True, timeout=900)
        print(f"раскладка {n}: код {done.returncode}")
        print(done.stdout + done.stderr)
PY
) || bad+=("python-стенд упал: $(tail -2 <<<"$out" | tr '\n' ' ')")
  taken_line=$(grep -m1 '^замок постановки взят: ' <<<"$out" || true)
  [[ "$taken_line" == "замок постановки взят: True; держатель "* ]] || bad+=("стенд: update.py не взял замок постановки: «${taken_line:-нет строки}»")
  upd_pid=${taken_line##* }
  for n in 1 2; do
    grep -qxF "раскладка $n: код 0" <<<"$out" || bad+=("раскладка $n под замком постановки: $(grep "^раскладка $n: код" <<<"$out" || echo нет строки)")
  done
  n_pass=$(grep -cF "замок обновления держит предок $upd_pid — раскладка идёт" <<<"$out" || true)
  [[ "$n_pass" == 2 ]] || bad+=("строк «замок обновления держит предок $upd_pid — раскладка идёт» $n_pass (ждали 2)")
  [[ -f "$C/log/locks/update.lock" ]] || bad+=("стенд: update.lock стенда не создан — update.py брал замок не в стенде")
  case_result "фв-ж)" "2: update.lock держит неизменённый update.py (предок) → две раскладки код 0, предок назван" ${bad[@]+"${bad[@]}"}

  # 3. Тот же update.lock держит процесс-не-предок → «идёт обновление харнеса»,
  #   код 3, держатель назван, проект прежний. Ловит: пропуск любому держателю;
  #   «держатель не найден» читается как «свободно». Зелёным оставит: держатель-
  #   предок через двойной fork вне цепочки PPid — сегодня у update.py такого нет.
  bad=(${A1_BAD[@]+"${A1_BAD[@]}"})
  probe_tool holder "$C/log/locks/update.lock" "$C/держу-обн" "$C/отпусти-обн" > "$C/держатель-обн.out" 2>&1 & holder_job=$!
  if wait_file "$C/держу-обн" 100; then
    hpid=$(cat "$C/держу-обн")
    project_snapshot "$P" > "$C/до"
    rc=0; out=$(run_pkg "$FB/B/harness" "$C" 2>&1) || rc=$?
    project_snapshot "$P" > "$C/после"
    [[ $rc -eq 3 ]] || bad+=("код $rc (ждали 3)")
    collect < <(expect_texts "$out" "РАСКЛАДКА НЕ НАЧАТА: идёт обновление харнеса" "держатель $hpid")
    collect < <(snapshot_diff "$C/до" "$C/после")
  else
    bad+=("стенд: держатель update.lock не встал за 10 с: $(tail -1 "$C/держатель-обн.out" 2>/dev/null || true)")
  fi
  : > "$C/отпусти-обн"; wait "$holder_job" || true
  case_result "фв-ж)" "3: update.lock держит не предок → код 3, «идёт обновление харнеса», держатель назван, проект прежний" ${bad[@]+"${bad[@]}"}
  part_end ) > "$PART_OUT" 2>&1 &

  # 5. Убийство держателя (R2-10): копия пакета, где BUILD-SKILLS.py — заглушка
  #   (метка «начал <pid> <ppid>», ждёт «отпусти» ≤ 30 с). SIGKILL bash
  #   раскладчика (= ppid заглушки, проверено по cmdline) → пока заглушка жива,
  #   flock -n не удаётся и вторая раскладка отказывает, называя pid заглушки
  #   (решение ж: зависший генератор); после выхода заглушки flock -n удаётся.
  #   Ловит: замок с -o / дескриптор закрыт для генератора ({fd}>&-); pid
  #   держателя из /proc/locks (там pid мёртвого flock). Зелёным оставит:
  #   генератор, запущенный через sudo (closefrom), — у нас его нет.
  part_slot; ( ok_flag=1
  C=$(fb_stand fv-zh5 "$A1/proj"); P="$C/proj"; bad=(${A1_BAD[@]+"${A1_BAD[@]}"})
  collect < <(set_conf_key "$C/harness.conf" LAYOUT_LOCK_WAIT_SEC 2)
  K="$FB/K"; mkdir -p "$K" "$C/заглушка"
  cp -a "$FB/A/harness" "$K/harness"
  if [[ -d "$FB/A/UNIFIED" ]]; then cp -a "$FB/A/UNIFIED" "$K/UNIFIED"; fi
  cat > "$K/harness/BUILD-SKILLS.py" <<PY
import os, time
from pathlib import Path
marks = Path("$C/заглушка")
(marks / "начал.tmp").write_text(f"{os.getpid()} {os.getppid()}\n", encoding="utf-8")
os.replace(marks / "начал.tmp", marks / "начал")
for _ in range(300):
    if (marks / "отпусти").exists():
        break
    time.sleep(0.1)
PY
  lockf="$C/log/locks/layout.lock"
  spid=""
  run_pkg "$K/harness" "$C" > "$C/раскладка.out" 2>&1 & layout_job=$!
  if wait_file "$C/заглушка/начал" 600; then
    read -r spid sppid < "$C/заглушка/начал" || true
    if [[ ! "$spid" =~ ^[0-9]+$ || ! "$sppid" =~ ^[0-9]+$ ]]; then
      bad+=("стенд: метка заглушки не «<pid> <ppid>»: $(cat "$C/заглушка/начал")"); spid=""
    elif [[ "$(tr '\0' ' ' < "/proc/$sppid/cmdline" 2>/dev/null || true)" != *"$K/harness/razlozhit-harnes.sh"* ]]; then
      bad+=("стенд: родитель заглушки $sppid не bash раскладчика — убивать некого")
    else
      kill -9 "$sppid" 2>/dev/null || true
      wait "$layout_job" 2>/dev/null || true
      if [[ ! -f "$lockf" ]]; then
        # Без файла flock -n отказывает «не открыть» (66) — это не «занят».
        bad+=("замка $lockf нет — раскладка шла без своего замка")
      elif kill -0 "$spid" 2>/dev/null; then
        frc=0; flock -n "$lockf" true 2>/dev/null || frc=$?
        [[ $frc -eq 1 ]] || bad+=("bash раскладчика убит, генератор жив, а flock -n → $frc (ждали 1 — занят): замок умер с bash")
        rc=0; out=$(run_pkg "$FB/A/harness" "$C" 2>&1) || rc=$?
        [[ $rc -eq 3 ]] || bad+=("вторая раскладка при живом генераторе: код $rc (ждали 3)")
        collect < <(expect_texts "$out" "идёт другая раскладка")
        collect < <(holder_in_marker "$out" "$spid")
      else
        bad+=("стенд: заглушка умерла раньше суда — замок не судим")
      fi
    fi
  else
    bad+=("стенд: заглушка генератора не встала за 60 с: $(tail -2 "$C/раскладка.out" 2>/dev/null | tr '\n' ' ' || true)")
  fi
  : > "$C/заглушка/отпусти"
  if [[ -n "$spid" ]]; then
    for ((i = 0; i < 300; i++)); do kill -0 "$spid" 2>/dev/null || break; sleep 0.1; done
    if kill -0 "$spid" 2>/dev/null; then
      bad+=("заглушка $spid не вышла за 30 с после «отпусти»")
    else
      frc=0; flock -n "$lockf" true || frc=$?
      [[ $frc -eq 0 ]] || bad+=("генератор вышел, а flock -n $lockf → $frc")
    fi
  fi
  wait "$layout_job" 2>/dev/null || true
  case_result "фв-ж)" "5: SIGKILL bash раскладчика → замок держит живой генератор (в строке маркера второй раскладки — он один), после его выхода свободен" ${bad[@]+"${bad[@]}"}
  part_end ) > "$PART_OUT" 2>&1 &

  # фв-з) A → B → A: второй A снимает ровно scripts/new.sh (files/ его архива —
  #   один путь), множество (путь, blob) корней укладки равно множеству после
  #   первого A. Ловит: снятое не возвращается укладкой; снято лишнее на обратном
  #   ходе. Зелёным оставит: режим файла (множество — пары путь/blob) — судит фв-а.
  part_slot; ( ok_flag=1
  C=$(fb_stand fv-z "$A1/proj"); P="$C/proj"; bad=(${A1_BAD[@]+"${A1_BAD[@]}"})
  collect < <(set_conf_key "$C/harness.conf" LAYOUT_REMOVE_MAX_PERCENT 100)
  probe_tool pairs "$P" > "$C/пары-A"
  [[ -s "$C/пары-A" ]] || bad+=("стенд: множество пар после A пусто — сравнивать нечего")
  rc=0; out=$(run_pkg "$FB/B/harness" "$C" 2>&1) || rc=$?
  [[ $rc -eq 0 ]] || bad+=("B: код $rc (ждали 0)")
  [[ -f "$P/scripts/new.sh" ]] || bad+=("стенд: после B нет scripts/new.sh — обратный ход судить не по чему")
  before=$(archive_list "$C")
  rc=0; out=$(run_pkg "$FB/A/harness" "$C" 2>&1) || rc=$?
  [[ $rc -eq 0 ]] || bad+=("второй A: код $rc (ждали 0): $(tail -2 <<<"$out" | tr '\n' ' ')")
  collect < <(expect_texts "$out" "снято 1: scripts/new.sh")
  arch=$(new_archive "$before" "$C")
  if [[ $(grep -c . <<<"$arch" || true) == 1 ]]; then
    got=$(archive_files "$arch" | tr '\n' ' ')
    [[ "$got" == "scripts/new.sh " ]] || bad+=("files/ архива второго A: «$got» (ждали только scripts/new.sh)")
  else
    bad+=("архивов второго A: $(grep -c . <<<"$arch" || true) (ждали 1)")
  fi
  probe_tool pairs "$P" > "$C/пары-A2"
  n_diff=$(diff "$C/пары-A" "$C/пары-A2" | grep -c '^[<>]' || true)
  (( n_diff == 0 )) || bad+=("пары после A → B → A ≠ после A ($n_diff строк): $(diff "$C/пары-A" "$C/пары-A2" | grep '^[<>]' | head -3 | cut -f1 | tr '\n' ' ' || true)")
  case_result "фв-з)" "A → B → A: второй A снял только scripts/new.sh, пары корней укладки равны первому A" ${bad[@]+"${bad[@]}"}
  part_end ) > "$PART_OUT" 2>&1 &

  # фв-и) порог — половина доли 5 из N, B5 убирает 5 → снято 0, отложено 5 (порог 5), файлы на месте;
  #   повтор с --снять-сверх-порога проба снимает РОВНО эти 5 (files/ его архива),
  #   причина в журнале и выводе; без ключа порога — отложено 5, «не задан», код 0.
  #   Ловит: отложенные выпадают из тела (повтор снимать нечего); довод не
  #   передан двери; нет ключа = снимать. Зелёным оставит: «>» вместо «>=» на
  #   границе порога — судит M6.
  part_slot; ( ok_flag=1
  C=$(fb_stand fv-i "$A1/proj"); P="$C/proj"; bad=(${A1_BAD[@]+"${A1_BAD[@]}"})
  n_prior=$(manifest_body "$P" | wc -l)
  pct=$(half_share_percent "$n_prior")
  collect < <(set_conf_key "$C/harness.conf" LAYOUT_REMOVE_MAX_PERCENT "$pct")
  five_sorted=$(printf '%s\n' "${five[@]}" | LC_ALL=C sort | tr '\n' ' ')
  rc=0; out=$(run_pkg "$FB/B5/harness" "$C" 2>&1) || rc=$?
  [[ $rc -eq 0 ]] || bad+=("малый порог: код $rc (ждали 0)")
  collect < <(expect_texts "$out" "порог: снять 5 из $n_prior (" "LAYOUT_REMOVE_MAX_PERCENT=$pct" "отложено 5 (порог 5)")
  grep -qE '^опись: в описи [0-9]+; снято 0;' <<<"$(summary_line "$out")" || bad+=("малый порог: нет «снято 0»: $(summary_line "$out" | cut -c1-300)")
  for rel in "${five[@]}"; do [[ -f "$P/$rel" ]] || bad+=("малый порог: $rel снят при отложенном снятии"); done
  before=$(archive_list "$C")
  rc=0; out=$(run_pkg "$FB/B5/harness" "$C" -- --снять-сверх-порога проба 2>&1) || rc=$?
  [[ $rc -eq 0 ]] || bad+=("--снять-сверх-порога проба: код $rc (ждали 0): $(tail -2 <<<"$out" | tr '\n' ' ')")
  collect < <(expect_texts "$out" "снято 5" "снято сверх порога по доводу: проба")
  arch=$(new_archive "$before" "$C")
  if [[ $(grep -c . <<<"$arch" || true) == 1 ]]; then
    got=$(archive_files "$arch" | tr '\n' ' ')
    [[ "$got" == "$five_sorted" ]] || bad+=("files/ архива снятия сверх порога: «$got», ждали «$five_sorted»")
    grep -qxF "# снять сверх порога: проба" "$arch/journal.tsv" 2>/dev/null || bad+=("в журнале нет «# снять сверх порога: проба»")
  else
    bad+=("архивов снятия сверх порога: $(grep -c . <<<"$arch" || true) (ждали 1)")
  fi
  for rel in "${five[@]}"; do [[ ! -e "$P/$rel" ]] || bad+=("--снять-сверх-порога: $rel на месте"); done
  C2=$(fb_stand fv-i2 "$A1/proj"); P2="$C2/proj"
  collect < <(set_conf_key "$C2/harness.conf" LAYOUT_REMOVE_MAX_PERCENT --drop)
  rc=0; out=$(run_pkg "$FB/B5/harness" "$C2" 2>&1) || rc=$?
  [[ $rc -eq 0 ]] || bad+=("без ключа: код $rc (ждали 0)")
  collect < <(expect_texts "$out" "ключ LAYOUT_REMOVE_MAX_PERCENT не задан — отложено 5")
  grep -qE '^опись: в описи [0-9]+; снято 0;.*; отложено 5' <<<"$(summary_line "$out")" || bad+=("без ключа: нет «снято 0 … отложено 5»: $(summary_line "$out" | cut -c1-300)")
  for rel in "${five[@]}"; do [[ -f "$P2/$rel" ]] || bad+=("без ключа: $rel снят"); done
  case_result "фв-и)" "порог $pct %: отложено 5, файлы на месте; --снять-сверх-порога снял ровно 5; без ключа — отложено 5, код 0" ${bad[@]+"${bad[@]}"}
  part_end ) > "$PART_OUT" 2>&1 &

  # фв-и) довод: --снять-сверх-порога без значения, с пустым и с переводом
  #   строки → код 3, проект прежний; первые два — до замка (layout.lock не
  #   создан). Ловит: $2 под set -u (код 1, update.py откатывает); довод молча
  #   выпадает (dict(zip)); причина с \n ломает строку журнала. Зелёным оставит:
  #   причина с \t — тот же суд двери, D36.
  part_slot; ( ok_flag=1
  C=$(fb_stand fv-i3 "$A1/proj"); P="$C/proj"; bad=(${A1_BAD[@]+"${A1_BAD[@]}"})
  collect < <(set_conf_key "$C/harness.conf" LAYOUT_REMOVE_MAX_PERCENT 100)
  project_snapshot "$P" > "$C/до"
  for variant in нет пусто строки; do
    case "$variant" in
      нет)    lift=(--снять-сверх-порога) ;;
      пусто)  lift=(--снять-сверх-порога "") ;;
      строки) lift=(--снять-сверх-порога $'первая\nвторая') ;;
    esac
    rc=0; out=$(run_pkg "$FB/B/harness" "$C" -- "${lift[@]}" 2>&1) || rc=$?
    [[ $rc -eq 3 ]] || bad+=("довод «$variant»: код $rc (ждали 3)")
    collect < <(expect_texts "$out" "РАСКЛАДКА НЕ НАЧАТА")
    if [[ "$variant" != строки ]]; then
      collect < <(expect_texts "$out" "РАСКЛАДКА НЕ НАЧАТА: --снять-сверх-порога без причины")
      [[ ! -e "$C/log/locks/layout.lock" ]] || bad+=("довод «$variant»: layout.lock создан — отказ не до замка")
    fi
  done
  project_snapshot "$P" > "$C/после"
  collect < <(snapshot_diff "$C/до" "$C/после")
  case_result "фв-и)" "довод --снять-сверх-порога без значения / пустой / с переводом строки → код 3, проект прежний" ${bad[@]+"${bad[@]}"}
  part_end ) > "$PART_OUT" 2>&1 &
}
