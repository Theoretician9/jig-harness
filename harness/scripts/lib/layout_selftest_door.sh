# shellcheck shell=bash
# Часть раскладчика пакета: самотест, случаи а–о и self: копия перед перезаписью, всё или ничего, личность.
# Помощники случаев (new_case, case_result, collect…), заданные здесь, зовут и следующие части.
# Подключает layout_parts.sh; сама по себе не запускается.

layout_selftest_door() {
  # ══ Ф-а: нет копии — нет перезаписи; одна дверь укладки; всё или ничего ══
  # (hr.layout-manifest-removes-stale, случаи а–м). Каждый случай — свой стенд
  # $T/cases/<имя>: копия разложенного проекта-основы, свой install.conf
  # (PROJECT_NAME="стенд") и свой harness.conf с каталогом копий ВНУТРИ стенда.
  # «Проект не тронут» — множество (путь, тип, inode, режим, blob) ВСЕГО проекта
  # до и после, не один файл.
  make_stand_install() {  # $1=каталог стенда, $2=каталог проекта
    cat > "$1/install.conf" <<EOF
PROJECT_DIR="$2"
PROJECT_NAME="стенд"
AGENT_USER="$(id -un)"
LOG_DIR="$1/log"
HEARTBEAT_DIR="$1/hb"
EOF
    # Копия уже разложенного проекта несёт карточки с путём ПРЕЖНЕГО проекта (личность
    # раскрывает ${PROJECT_DIR}): пересобрать под новый путь, иначе повтор раскладки
    # честно перепишет карточки, а проба «повтор пуст» судила бы путь стенда, не раскладку.
    if [[ -f "$2/scripts/self-prompt.py" && -d "$2/.claude/agents" ]]; then
      HARNESS_INSTALL_CONF="$1/install.conf" python3 "$2/scripts/self-prompt.py" --карточки \
        --в "$2/.claude/agents" >/dev/null 2>&1 || true
    fi
  }
  new_case() {  # $1=имя → печатает каталог стенда с копией проекта-основы
    local c="$T/cases/$1"
    mkdir -p "$c"
    cp -a "$T/base/proj" "$c/proj"
    make_stand_install "$c" "$c/proj"
    make_stand_conf "$c/harness.conf" "$c/копии"
    printf '%s\n' "$c"
  }
  project_snapshot() {  # $1=каталог проекта → строка на объект: путь тип inode режим blob
    python3 - "$1" <<'PY'
import hashlib, os, stat, sys
root = sys.argv[1]
rows = []
for top, dirs, files in os.walk(root):
    for name in dirs + files:
        path = os.path.join(top, name)
        st = os.lstat(path)
        if stat.S_ISREG(st.st_mode):
            with open(path, "rb") as fh:
                data = fh.read()
            kind, blob = "f", hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()
        elif stat.S_ISLNK(st.st_mode):
            kind, blob = "l", "->" + os.readlink(path)
        elif stat.S_ISDIR(st.st_mode):
            kind, blob = "d", "-"
        else:
            kind, blob = "o", "-"
        rows.append(f"{os.path.relpath(path, root)}\t{kind}\t{st.st_ino}\t{stat.S_IMODE(st.st_mode):o}\t{blob}")
print("\n".join(sorted(rows)))
PY
  }
  snapshot_diff() {  # $1, $2 = снимки → число различающихся строк и первые из них
    local n
    # Пустой снимок «до» равен пустому «после» — без проекта судить нечего.
    [[ -s "$1" ]] || { printf 'снимок проекта «до» пуст — множество не судилось\n'; return 0; }
    n=$(diff "$1" "$2" | grep -c '^[<>]' || true)
    (( n == 0 )) && return 0
    printf 'множество проекта изменилось (%s строк): %s\n' "$n" \
      "$(diff "$1" "$2" | grep '^[<>]' | head -3 | tr '\n\t' '; ' || true)"
  }
  count_archives() {  # $1=каталог «раскладка» → сколько архивов в нём
    { find "$1" -mindepth 1 -maxdepth 1 2>/dev/null || true; } | wc -l
  }
  case_result() {  # $1=метка, $2=что судим, дальше — беды; без бед — «ок»
    local label="$1" what="$2"; shift 2
    if (( $# == 0 )); then
      echo "  ок    $label $what"
    else
      local item
      for item in "$@"; do echo "  ПЛОХО $label $what: $item"; done
      ok_flag=0
    fi
  }
  expect_texts() {  # $1=вывод, дальше — подстроки, которые обязаны быть; печатает недостающие
    local text="$1" want; shift
    for want in "$@"; do
      grep -qF -- "$want" <<<"$text" || printf 'в выводе нет «%s»\n' "$want"
    done
  }
  forbid_texts() {  # $1=вывод, дальше — подстроки, которых быть не должно
    local text="$1" bad_word; shift
    for bad_word in "$@"; do
      grep -qF -- "$bad_word" <<<"$text" && printf 'в выводе есть «%s»\n' "$bad_word"
    done
    return 0
  }
  collect() {  # строки stdin → в массив bad
    local line
    while IFS= read -r line; do [[ -n "$line" ]] && bad+=("$line"); done
    return 0
  }
  PKG_DEPLOY_BLOB=$(git hash-object "$HERE/scripts/deploy.sh")
  edited_deploy() {  # $1=проект: scripts/deploy.sh подменён после описи, режим 700
    printf '#!/bin/sh\n# свой deploy.sh этой установки — его теряет перезапись без копии\n' > "$1/scripts/deploy.sh"
    chmod 700 "$1/scripts/deploy.sh"
  }
  foreign_deploy() {  # $1=проект: тот же чужой deploy.sh, но опись его знает — дверь перекрывает
    edited_deploy "$1"
    as_previous_release "$1" scripts/deploy.sh
  }

  mkdir -p "$T/base" "$T/cases"
  make_stand_install "$T/base" "$T/base/proj"
  make_stand_conf "$T/base/harness.conf" "$T/base/копии"
  run_stand "$T/base/install.conf" "$T/base/harness.conf" >/dev/null 2>&1 \
    || { echo "SELFTEST: раскладка проекта-основы для случаев а–л упала — случаи не судимы"; exit 1; }

  # Пересборку производных судят начало самотеста и случай е) (повтор пуст); остальным она не нужна.
  export HARNESS_LAYOUT_DERIVED=0

  # а) перекрытие с копией. Ловит: копия не снимается; копия без режима
  #    (644/755 вместо 700); журнал без шапки, без «готово» или без «итог».
  part_slot; ( ok_flag=1
  C=$(new_case a); P="$C/proj"; bad=()
  foreign_deploy "$P"
  was=$(git hash-object "$P/scripts/deploy.sh")
  rc=0; out=$(run_stand "$C/install.conf" "$C/harness.conf" 2>&1) || rc=$?
  [[ $rc -eq 0 ]] || bad+=("код $rc (ждали 0): $(tail -2 <<<"$out" | tr '\n' ' ')")
  [[ "$(git hash-object "$P/scripts/deploy.sh")" == "$PKG_DEPLOY_BLOB" ]] || bad+=("в проекте не пакетный scripts/deploy.sh")
  arch=$(find "$C/копии/раскладка" -mindepth 1 -maxdepth 1 -type d -name 'стенд-*' 2>/dev/null || true)
  n_arch=$(grep -c . <<<"$arch" || true)
  if [[ "$n_arch" != 1 ]]; then
    bad+=("архивов $C/копии/раскладка/стенд-*: $n_arch (ждали 1)")
  else
    copy="$arch/files/scripts/deploy.sh"
    if [[ -f "$copy" ]]; then
      [[ "$(git hash-object "$copy")" == "$was" ]] || bad+=("blob копии не равен прежнему")
      [[ "$(stat -c %a "$copy")" == 700 ]] || bad+=("режим копии $(stat -c %a "$copy") (ждали 700)")
    else
      bad+=("копии files/scripts/deploy.sh в архиве нет")
    fi
    j="$arch/journal.tsv"
    if [[ -f "$j" ]]; then
      grep -qE '^# прогон [0-9]+ [^ ]+ план=[0-9]+ перекрыть=1$' <(head -1 "$j") || bad+=("шапка журнала не «# прогон <pid> <режим> план=N перекрыть=1»: $(head -1 "$j")")
      grep -qxF "$(printf 'перекрыт\t%s\t%s\tscripts/deploy.sh' "$was" "$PKG_DEPLOY_BLOB")" "$j" || bad+=("в журнале нет «перекрыт <было> <стало> scripts/deploy.sh»")
      grep -qxF "$(printf 'готово\t-\t-\tscripts/deploy.sh')" "$j" || bad+=("в журнале нет «готово … scripts/deploy.sh»")
      grep -qE $'^итог\t-\t-\t[0-9]+$' <(tail -1 "$j") || bad+=("последняя строка журнала не «итог»: $(tail -1 "$j")")
      overlaps=$(grep -c $'^перекрыт\t' "$j" || true)
      [[ "$overlaps" == 1 ]] || bad+=("строк «перекрыт» $overlaps (ждали 1 — отличался один файл)")
    else
      bad+=("журнала $arch/journal.tsv нет")
    fi
  fi
  case_result "а)" "чужой scripts/deploy.sh (700) перекрыт пакетным, прежний — копией в архиве с blob и режимом, журнал полный" ${bad[@]+"${bad[@]}"}
  part_end ) > "$PART_OUT" 2>&1 &

  # а2) тот же файл подменён ПОСЛЕ описи — правка копии: удержан, а не перекрыт, и на втором
  #    прогоне тоже. Ловит: удержание выключено (правка затёрта); опись его не помнит.
  part_slot; ( ok_flag=1
  C=$(new_case a2); P="$C/proj"; bad=()
  edited_deploy "$P"
  was=$(git hash-object "$P/scripts/deploy.sh")
  for pass in 1 2; do
    rc=0; out=$(run_stand "$C/install.conf" "$C/harness.conf" 2>&1) || rc=$?
    [[ $rc -eq 0 ]] || bad+=("прогон $pass: код $rc (ждали 0): $(tail -2 <<<"$out" | tr '\n' ' ')")
    [[ "$(git hash-object "$P/scripts/deploy.sh")" == "$was" ]] || bad+=("прогон $pass: правка копии затёрта")
    collect < <(expect_texts "$out" "удержан: scripts/deploy.sh (правка копии" "удержано 1")
  done
  [[ "$(count_archives "$C/копии/раскладка")" == 0 ]] || bad+=("удержание сняло копию в архив — перекрывать было нечего")
  case_result "а2)" "scripts/deploy.sh подменён после описи → удержан два прогона подряд, архива нет" ${bad[@]+"${bad[@]}"}
  part_end ) > "$PART_OUT" 2>&1 &

  # а3) описи нет (установка старше её): судить правку не по чему — перекрыт, прежний в архиве.
  part_slot; ( ok_flag=1
  C=$(new_case a3); P="$C/proj"; bad=()
  edited_deploy "$P"
  rm -f "$P/.layout-manifest"
  was=$(git hash-object "$P/scripts/deploy.sh")
  rc=0; out=$(run_stand "$C/install.conf" "$C/harness.conf" 2>&1) || rc=$?
  [[ $rc -eq 0 ]] || bad+=("код $rc (ждали 0): $(tail -2 <<<"$out" | tr '\n' ' ')")
  [[ "$(git hash-object "$P/scripts/deploy.sh")" == "$PKG_DEPLOY_BLOB" ]] || bad+=("в проекте не пакетный scripts/deploy.sh")
  copy=$(find "$C/копии/раскладка" -path '*/files/scripts/deploy.sh' -type f 2>/dev/null | head -1 || true)
  [[ -n "$copy" && "$(git hash-object "$copy")" == "$was" ]] || bad+=("прежний scripts/deploy.sh не лёг копией в архив")
  case_result "а3)" "описи нет → чужой scripts/deploy.sh перекрыт, прежний — копией в архиве" ${bad[@]+"${bad[@]}"}
  part_end ) > "$PART_OUT" 2>&1 &

  # б) архив недоступен — всё или ничего. В проекте один изменённый и два
  #    удалённых файла пакета (полуразложить ЕСТЬ что) и метка .установлено.
  #    Ловит: новые файлы легли раньше первой беды; метка «снята» переносом и
  #    не вернулась; отказ кодом 1; строка «раскладка завершена» при отказе.
  part_slot; ( ok_flag=1
  C=$(new_case b); P="$C/proj"; bad=()
  : > "$C/файл"
  make_stand_conf "$C/harness.conf" "$C/файл/копии"
  foreign_deploy "$P"
  rm -f "$P/scripts/hooks/guard_bash.py" "$P/harness/demons/heartbeat-watch.sh"
  : > "$P/harness/vozmozhnosti/mobilnaya-razrabotka/.установлено"
  project_snapshot "$P" > "$C/до"
  rc=0; out=$(run_stand "$C/install.conf" "$C/harness.conf" 2>&1) || rc=$?
  project_snapshot "$P" > "$C/после"
  [[ $rc -eq 3 ]] || bad+=("код $rc (ждали 3)")
  collect < <(expect_texts "$out" "РАСКЛАДКА НЕ НАЧАТА" "копию снять некуда" "Not a directory")
  collect < <(forbid_texts "$out" "раскладка завершена" "дверь укладки:")
  collect < <(snapshot_diff "$C/до" "$C/после")
  make_stand_conf "$C/harness.conf" "$C/копии"
  rc=0; out=$(run_stand "$C/install.conf" "$C/harness.conf" 2>&1) || rc=$?
  [[ $rc -eq 0 ]] || bad+=("пара с годным BACKUP_DIR: код $rc (ждали 0)")
  case_result "б)" "BACKUP_DIR внутри обычного файла → код 3, проект не тронут; пара с годным ключом — код 0" ${bad[@]+"${bad[@]}"}
  part_end ) > "$PART_OUT" 2>&1 &

  # в) нет места: журнал архива — ссылка на /dev/full. Ловит: ошибка записи
  #    журнала проглочена; журнал открыт с O_NOFOLLOW (чужая причина — ELOOP).
  part_slot; ( ok_flag=1
  C=$(new_case v); P="$C/proj"; bad=()
  foreign_deploy "$P"
  mkdir -p "$C/копии/раскладка/в"
  ln -s /dev/full "$C/копии/раскладка/в/journal.tsv"
  project_snapshot "$P" > "$C/до"
  rc=0; out=$(run_stand "$C/install.conf" "$C/harness.conf" HARNESS_LAYOUT_ARCHIVE="$C/копии/раскладка/в" 2>&1) || rc=$?
  project_snapshot "$P" > "$C/после"
  [[ $rc -eq 3 ]] || bad+=("код $rc (ждали 3)")
  collect < <(expect_texts "$out" "РАСКЛАДКА НЕ НАЧАТА" "журнал не записан: No space left on device")
  collect < <(forbid_texts "$out" "раскладка завершена")
  collect < <(snapshot_diff "$C/до" "$C/после")
  rc=0; out=$(run_stand "$C/install.conf" "$C/harness.conf" HARNESS_LAYOUT_ARCHIVE="$C/копии/раскладка/в2" 2>&1) || rc=$?
  [[ $rc -eq 0 ]] || bad+=("пара без ссылки на /dev/full: код $rc (ждали 0)")
  case_result "в)" "журнал на /dev/full → код 3, «журнал не записан», проект не тронут; пара — код 0" ${bad[@]+"${bad[@]}"}
  part_end ) > "$PART_OUT" 2>&1 &

  # г) короткая запись журнала живёт в пробе двери (её случай D4): python под
  #    RLIMIT_FSIZE получает «записано 100 из 200» без исключения. Ловит: число
  #    записанных байт не сверяется.
  part_slot; ( ok_flag=1
  bad=()
  door_probe="$HERE/scripts/test_layout_door.py"
  if [[ -f "$door_probe" ]]; then
    door_out=$(env BACKUP_DIR= PYTHONDONTWRITEBYTECODE=1 python3 "$door_probe" 2>&1 || true)
    grep -qE '^  ок +D4( |$)' <<<"$door_out" \
      || bad+=("в выводе пробы двери нет «  ок    D4»: $(grep -E 'D4' <<<"$door_out" | head -1 || true)")
  else
    bad+=("пробы двери $door_probe нет")
  fi
  case_result "г)" "короткая запись журнала — случай D4 пробы двери зелёный" ${bad[@]+"${bad[@]}"}
  part_end ) > "$PART_OUT" 2>&1 &

  # д) обрыв на середине: SIGKILL после второй записи в проект. Ловит: строка
  #    журнала после os.replace (изменённый путь вне журнала); «положен-новый»
  #    не пишется при заданном архиве (R2-08). Сторож кладётся заново, и дверь
  #    оставляет до следующей укладки запас его частей: он судится отдельно —
  #    один каталог под хэшем сторожа пакета, в нём ровно scripts/lib пакета.
  part_slot; ( ok_flag=1
  C=$(new_case d); P="$C/proj"; bad=()
  foreign_deploy "$P"
  rm -f "$P/scripts/hooks/guard_bash.py" "$P/harness/demons/heartbeat-watch.sh"
  project_snapshot "$P" > "$C/до"
  rc=0; out=$(run_stand "$C/install.conf" "$C/harness.conf" HARNESS_LAYOUT_ARCHIVE="$C/копии/раскладка/д" \
                HARNESS_LAYOUT_KILL_AFTER_WRITE=2 2>&1) || rc=$?
  project_snapshot "$P" > "$C/после"
  [[ $rc -eq 137 ]] || bad+=("код $rc (ждали 137 — SIGKILL пробной двери)")
  collect < <(python3 -B - "$C/до" "$C/после" "$C/копии/раскладка/д" "$HERE" <<'PY'
import hashlib, sys
from pathlib import Path
package = Path(sys.argv[4])
sys.path.insert(0, str(package / "scripts/lib"))
import layout_manifest, layout_shelter
def files(snap):
    out = {}
    for line in Path(snap).read_text(encoding="utf-8").splitlines():
        path, kind, _ino, mode, blob = line.split("\t")
        if kind == "f":
            out[path] = (blob, mode)
    return out
before, after, archive = files(sys.argv[1]), files(sys.argv[2]), Path(sys.argv[3])
guard_blob = layout_manifest.git_blob(str(package / "hooks/guard_bash.py"))
shelter = f"scripts/{layout_shelter.PREFIX}{guard_blob}/"
# Строки снимка, а не files(): ссылка или каталог внутри запаса — тоже чужое.
objects = [line.split("\t") for line in Path(sys.argv[2]).read_text(encoding="utf-8").splitlines()]
kept = {r[0].removeprefix(shelter): r[4] for r in objects if r[0].startswith(shelter)}
modules = {m.name: layout_manifest.git_blob(str(m)) for m in (package / "scripts/lib").glob("*.py")}
wrong = sorted(n for n in kept.keys() | modules.keys() if kept.get(n) != modules.get(n))
if wrong or not modules:
    print(f"запас сторожа {shelter} не равен scripts/lib пакета (в запасе {len(kept)}, в пакете {len(modules)}): {wrong[:4]}")
changed = {p for p in before.keys() | after.keys() if before.get(p) != after.get(p) and not p.startswith(shelter)}
journal = archive / "journal.tsv"
if not journal.is_file():
    print(f"журнала {journal} нет")
    sys.exit()
rows = [line.split("\t") for line in journal.read_text(encoding="utf-8").splitlines()
        if line and not line.startswith("#")]
if any(r[0] == "итог" for r in rows):
    print("в журнале оборванного прогона есть «итог»")
named = {r[3] for r in rows if len(r) == 4 and r[0] in ("перекрыт", "положен-новый")}
if len(changed) != 2:
    print(f"изменённых путей {len(changed)} (ждали 2 — обрыв после второй записи): {sorted(changed)[:4]}")
outside = sorted(changed - named)
if outside:
    print(f"изменены вне журнала: {outside[:4]}")
overlapped = [r for r in rows if len(r) == 4 and r[0] == "перекрыт"]
if not any(r[3] in changed for r in overlapped):
    print("среди изменённых нет ни одной строки «перекрыт» — копия не судилась")
for r in overlapped:
    copy = archive / "files" / r[3]
    if not copy.is_file():
        print(f"копии files/{r[3]} нет")
        continue
    data = copy.read_bytes()
    blob = hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()
    if blob != r[1] or blob != before.get(r[3], ("-",))[0]:
        print(f"копия files/{r[3]}: blob {blob[:12]}, в журнале было {r[1][:12]}")
PY
)
  case_result "д)" "обрыв после 2-й записи: итога нет, каждый изменённый путь в журнале, копия перекрытого с blob-было" ${bad[@]+"${bad[@]}"}
  part_end ) > "$PART_OUT" 2>&1 &

  # е) повтор той же версии: ни один файл не переписан. План берётся у двери
  #    (HARNESS_LAYOUT_PLAN_OUT); пустой план — провал. Кроме файлов плана
  #    судится всё дерево вне harness/skills/ (его пересобирает генератор):
  #    укладка мимо двери (cp -rf UNIFIED, scripts/lib) ставит новый mtime
  #    файлам, которых в плане нет вовсе.
  part_slot; ( ok_flag=1
  unset HARNESS_LAYOUT_DERIVED
  C=$(new_case e); P="$C/proj"; bad=()
  mtime_snapshot() {  # $1=проект → путь inode mtime_ns обычных файлов
    python3 - "$1" <<'PY'
import os, stat, sys
root = sys.argv[1]
for top, _dirs, files in os.walk(root):
    for name in files:
        path = os.path.join(top, name)
        st = os.lstat(path)
        if stat.S_ISREG(st.st_mode):
            print(f"{os.path.relpath(path, root)}\t{st.st_ino}\t{st.st_mtime_ns}")
PY
  }
  mtime_snapshot "$P" > "$C/до"
  archives_before=$(count_archives "$C/копии/раскладка")
  sleep 1
  rc=0; out=$(run_stand "$C/install.conf" "$C/harness.conf" HARNESS_LAYOUT_PLAN_OUT="$C/план.tsv" 2>&1) || rc=$?
  mtime_snapshot "$P" > "$C/после"
  [[ $rc -eq 0 ]] || bad+=("код $rc (ждали 0)")
  archives_after=$(count_archives "$C/копии/раскладка")
  [[ "$archives_after" == "$archives_before" ]] || bad+=("архивов прибавилось $((archives_after - archives_before)) (ждали 0)")
  collect < <(python3 - "$C/план.tsv" "$C/до" "$C/после" "$HERE" "$P" <<'PY'
import os, sys
from pathlib import Path
plan_file, before_f, after_f, here, proj = map(Path, sys.argv[1:])
def load(f):
    out = {}
    for line in f.read_text(encoding="utf-8").splitlines():
        path, ino, mtime = line.split("\t")
        out[path] = (ino, mtime)
    return out
before, after = load(before_f), load(after_f)
if not plan_file.is_file():
    print(f"плана {plan_file} нет — дверь его не отдала (HARNESS_LAYOUT_PLAN_OUT)")
    records = []
else:
    records = [r.split("\t") for r in plan_file.read_text(encoding="utf-8").split("\0") if r]
if not records:
    print("план пуст — судить нечего, а пустое множество не доказательство")
bad_rec = [r for r in records if len(r) != 3]
if bad_rec:
    print(f"записей плана не из трёх полей: {len(bad_rec)}")
dests = {r[2]: r[0] for r in records if len(r) == 3}
for dest, group in sorted(dests.items()):
    if group == "skills":
        continue
    if dest not in before or before[dest] != after.get(dest):
        print(f"файл плана {dest} ({group}): mtime/inode {before.get(dest)} → {after.get(dest)}")
        break
# Множество из пакета-стенда: каждый файл harness/scripts/** обязан быть в плане.
if records:
    missing = []
    for top, dirs, files in os.walk(here / "scripts"):
        dirs[:] = [d for d in dirs if d != "__pycache__"]
        for name in files:
            rel = "scripts/" + str((Path(top) / name).relative_to(here / "scripts"))
            if rel not in dests:
                missing.append(rel)
    if missing:
        print(f"файлов пакета harness/scripts/ нет в плане: {len(missing)}, например {missing[:3]}")
skip = ("harness/skills/",)
moved = sorted(p for p in before.keys() & after.keys()
               if not p.startswith(skip) and "/__pycache__/" not in p
               and not p.endswith(".установлено") and before[p] != after[p])
if moved:
    print(f"переписаны повтором (вне harness/skills/): {len(moved)}, например {moved[:3]}")
PY
)
  case_result "е)" "повтор той же версии: mtime и inode прежние у файлов плана и всего дерева вне skills, архив +0" ${bad[@]+"${bad[@]}"}
  part_end ) > "$PART_OUT" 2>&1 &

  # ж) самотест целится в живое: каталог копий — второй mktemp вне $T. Ловит:
  #    снято правило стенда — самотест пишет архив вне стенда (на машине — в
  #    живой каталог копий). Живой каталог НЕ подставляется: признак тот же.
  C=$(new_case zh); P="$C/proj"; bad=()
  OUTSIDE=$(mktemp -d -t proba-razlozhit-outside-XXXXXX)
  part_slot; ( ok_flag=1
  make_stand_conf "$C/harness.conf" "$OUTSIDE"
  foreign_deploy "$P"
  project_snapshot "$P" > "$C/до"
  rc=0; out=$(run_stand "$C/install.conf" "$C/harness.conf" 2>&1) || rc=$?
  project_snapshot "$P" > "$C/после"
  [[ $rc -eq 3 ]] || bad+=("код $rc (ждали 3)")
  collect < <(expect_texts "$out" "самотест целится в живой каталог копий")
  collect < <(snapshot_diff "$C/до" "$C/после")
  outside_left=$(find "$OUTSIDE" -mindepth 1 | wc -l)
  [[ "$outside_left" == 0 ]] || bad+=("в каталоге вне стенда после прогона объектов: $outside_left (ждали 0)")
  rm -rf "$OUTSIDE"
  case_result "ж)" "BACKUP_DIR вне стенда → код 3, проект не тронут, каталог вне стенда пуст" ${bad[@]+"${bad[@]}"}
  part_end ) > "$PART_OUT" 2>&1 &

  # з) нет ключа. Ловит: умолчание пути (вторая дверь); ключ читается всегда —
  #    тогда пара (тот же конфиг БЕЗ ключа, пустой проект) отказывает.
  part_slot; ( ok_flag=1
  C=$(new_case z); P="$C/proj"; bad=()
  make_stand_conf "$C/harness.conf" --no-key
  foreign_deploy "$P"
  project_snapshot "$P" > "$C/до"
  rc=0; out=$(run_stand "$C/install.conf" "$C/harness.conf" 2>&1) || rc=$?
  project_snapshot "$P" > "$C/после"
  [[ $rc -eq 3 ]] || bad+=("код $rc (ждали 3)")
  collect < <(expect_texts "$out" "РАСКЛАДКА НЕ НАЧАТА" "ключ BACKUP_DIR пуст в $C/harness.conf")
  collect < <(snapshot_diff "$C/до" "$C/после")
  mkdir -p "$C/pair"
  make_stand_install "$C/pair" "$C/pair/proj"
  rc=0; out=$(run_stand "$C/pair/install.conf" "$C/harness.conf" 2>&1) || rc=$?
  [[ $rc -eq 0 ]] || bad+=("пара (пустой проект, конфиг без ключа): код $rc (ждали 0): $(tail -2 <<<"$out" | tr '\n' ' ')")
  [[ -f "$C/pair/proj/scripts/deploy.sh" ]] || bad+=("пара: пустой проект не разложен")
  stray=$(find "$C" \( -name копии -o -name раскладка \) 2>/dev/null | head -3 || true)
  [[ -z "$stray" ]] || bad+=("пара: архив создан, хотя перекрывать нечего: $stray")
  case_result "з)" "без ключа BACKUP_DIR → код 3 с путём конфига; пустой проект на том же конфиге — код 0, архива нет" ${bad[@]+"${bad[@]}"}
  part_end ) > "$PART_OUT" 2>&1 &

  # и) группа skills: её пересобирает генератор, копия не снимается. Ловит:
  #    skills с копией — архив на каждой раскладке (R2-17). Зелёный и до кода;
  #    живость даёт мутация «skills с копией». Равенство пакету судится, потому
  #    что замер 19.10: вывод BUILD-SKILLS.py побайтно равен harness/skills пакета.
  part_slot; ( ok_flag=1
  C=$(new_case i); P="$C/proj"; bad=()
  skill="$P/harness/skills/task-intake/SKILL.md"
  echo "# правка скила на сервере" >> "$skill"
  edited=$(git hash-object "$skill")
  archives_before=$(count_archives "$C/копии/раскладка")
  rc=0; out=$(run_stand "$C/install.conf" "$C/harness.conf" 2>&1) || rc=$?
  [[ $rc -eq 0 ]] || bad+=("код $rc (ждали 0)")
  [[ "$(git hash-object "$skill")" != "$edited" ]] || bad+=("правка скила пережила раскладку")
  cmp -s "$skill" "$HERE/skills/task-intake/SKILL.md" || bad+=("SKILL.md не равен пакету")
  archives_after=$(count_archives "$C/копии/раскладка")
  [[ "$archives_after" == "$archives_before" ]] || bad+=("архивов прибавилось $((archives_after - archives_before)) (ждали 0)")
  case_result "и)" "правленый harness/skills/task-intake/SKILL.md перекрыт без копии, архив +0" ${bad[@]+"${bad[@]}"}
  part_end ) > "$PART_OUT" 2>&1 &

  # к) остаток оборванной раскладки рядом с изменённым файлом — перезаписан
  #    своим временным и исчезает, и назван. Ловит: остаток не судится; убран rm.
  part_slot; ( ok_flag=1
  C=$(new_case k); P="$C/proj"; bad=()
  foreign_deploy "$P"
  echo "обрывок прошлой раскладки" > "$P/scripts/.deploy.sh.layout-tmp"
  rc=0; out=$(run_stand "$C/install.conf" "$C/harness.conf" 2>&1) || rc=$?
  [[ $rc -eq 0 ]] || bad+=("код $rc (ждали 0)")
  [[ ! -e "$P/scripts/.deploy.sh.layout-tmp" ]] || bad+=("остаток scripts/.deploy.sh.layout-tmp пережил раскладку")
  collect < <(expect_texts "$out" "остаток оборванной раскладки" "scripts/.deploy.sh.layout-tmp")
  case_result "к)" "остаток .deploy.sh.layout-tmp у изменённого файла назван и исчез" ${bad[@]+"${bad[@]}"}
  part_end ) > "$PART_OUT" 2>&1 &

  # л) каталог на месте файла плана. Ловит: тип назначения не судится —
  #    нынешний mv -f молча кладёт файл ВНУТРЬ каталога с кодом 0 (замер 19.10).
  part_slot; ( ok_flag=1
  C=$(new_case l); P="$C/proj"; bad=()
  rm -f "$P/scripts/deploy.sh"
  mkdir "$P/scripts/deploy.sh"
  project_snapshot "$P" > "$C/до"
  rc=0; out=$(run_stand "$C/install.conf" "$C/harness.conf" 2>&1) || rc=$?
  project_snapshot "$P" > "$C/после"
  [[ $rc -eq 3 ]] || bad+=("код $rc (ждали 3)")
  collect < <(expect_texts "$out" "РАСКЛАДКА НЕ НАЧАТА" "назначение не обычный файл:" "scripts/deploy.sh")
  collect < <(forbid_texts "$out" "раскладка завершена")
  collect < <(snapshot_diff "$C/до" "$C/после")
  case_result "л)" "каталог scripts/deploy.sh/ на месте файла → код 3, путь назван, проект не тронут" ${bad[@]+"${bad[@]}"}
  part_end ) > "$PART_OUT" 2>&1 &

  # н) чистая установка без своего CLAUDE.md, дверь отказывает: шаги мимо двери
  #    идут только после её успеха (спека §3.4). Ловит: «один раз»-укладка
  #    корневого CLAUDE.md во время сбора плана — «проект не тронут» лжёт.
  #    Случай б) этого не видит: его проект-основа уже несёт CLAUDE.md.
  part_slot; ( ok_flag=1
  C=$(new_case n); P="$C/proj"; bad=()
  rm -f "$P/CLAUDE.md"
  : > "$C/файл"
  make_stand_conf "$C/harness.conf" "$C/файл/копии"
  foreign_deploy "$P"
  project_snapshot "$P" > "$C/до"
  rc=0; out=$(run_stand "$C/install.conf" "$C/harness.conf" 2>&1) || rc=$?
  project_snapshot "$P" > "$C/после"
  [[ $rc -eq 3 ]] || bad+=("код $rc (ждали 3)")
  [[ ! -e "$P/CLAUDE.md" ]] || bad+=("корневой CLAUDE.md лёг при отказе двери")
  collect < <(expect_texts "$out" "РАСКЛАДКА НЕ НАЧАТА")
  collect < <(forbid_texts "$out" "CLAUDE.md создан")
  collect < <(snapshot_diff "$C/до" "$C/после")
  case_result "н)" "проект без CLAUDE.md, дверь отказала → код 3, CLAUDE.md не создан, проект не тронут" ${bad[@]+"${bad[@]}"}
  part_end ) > "$PART_OUT" 2>&1 &

  # о) пакет без каталога, который раскладка кладёт безусловно (skills-src):
  #    раскладка останавливается до двери, проект не тронут. Ловит: ошибка find
  #    в `< <(find …)` под set -e не видна — пустая группа и код 0, а пересборка
  #    скилов на сервере падает позже «нет файла пакета skills-src/…».
  part_slot; ( ok_flag=1
  C=$(new_case o); P="$C/proj"; bad=()
  mkdir -p "$C/пакет"
  cp -a "$HERE" "$C/пакет/harness"
  rm -rf "$C/пакет/harness/skills-src"
  foreign_deploy "$P"
  project_snapshot "$P" > "$C/до"
  rc=0
  out=$(env HARNESS_SELFTEST=1 HARNESS_INSTALL_CONF="$C/install.conf" HARNESS_CONF="$C/harness.conf" \
          BACKUP_DIR= LOG_DIR= LAYOUT_LOCK_WAIT_SEC= bash "$C/пакет/harness/razlozhit-harnes.sh" 2>&1) || rc=$?
  project_snapshot "$P" > "$C/после"
  [[ $rc -ne 0 ]] || bad+=("код 0 — раскладка прошла без каталога пакета skills-src")
  collect < <(expect_texts "$out" "$C/пакет/harness/skills-src")
  collect < <(forbid_texts "$out" "дверь укладки:" "раскладка завершена")
  collect < <(snapshot_diff "$C/до" "$C/после")
  case_result "о)" "в пакете нет skills-src → раскладка остановлена до двери, путь назван, проект не тронут" ${bad[@]+"${bad[@]}"}
  part_end ) > "$PART_OUT" 2>&1 &

  # ══ self: личность агента harness/self/ — случаи self-а…self-г ═════════════
  # core.json — общее ядро, затирается всегда; instance.yaml — роль этой копии,
  # живые данные: кладётся шаблоном пакета только когда у цели его нет.
  SELF_CORE="$HERE/self/core.json"
  SELF_INSTANCE="$HERE/self/instance.yaml"
  self_temps() {  # $1=проект → остатки временных файлов двери в harness/self/
    find "$1/harness/self" -maxdepth 1 -name '.*' \( -name '*-tmp' -o -name '*.tmp' \) -printf '%f\n' 2>/dev/null || true
  }

  # self-а) живой instance не затёрт. Ловит: instance.yaml кладётся безусловно;
  #   группа self не раскладывается (core.json остаётся испорченным).
  part_slot; ( ok_flag=1
  C=$(new_case self-a); P="$C/proj"; bad=()
  # mkdir: без группы self у основы каталога нет — подготовка не должна ронять самотест
  mkdir -p "$P/harness/self"
  printf 'МОЙ\n' > "$P/harness/self/instance.yaml"
  printf '\nиспорчено\n' >> "$P/harness/self/core.json"
  as_previous_release "$P" harness/self/core.json
  rc=0; out=$(run_stand "$C/install.conf" "$C/harness.conf" 2>&1) || rc=$?
  [[ $rc -eq 0 ]] || bad+=("код $rc (ждали 0): $(tail -2 <<<"$out" | tr '\n' ' ')")
  cmp -s "$P/harness/self/core.json" "$SELF_CORE" || bad+=("core.json не равен пакетному байт в байт")
  [[ "$(cat "$P/harness/self/instance.yaml" 2>/dev/null || echo нет файла)" == "МОЙ" ]] \
    || bad+=("instance.yaml не «МОЙ»: $(head -c 80 "$P/harness/self/instance.yaml" 2>/dev/null | tr '\n' ' ' || echo нет файла)")
  case_result "self-а)" "живой instance.yaml «МОЙ» цел, испорченный core.json заменён пакетным" ${bad[@]+"${bad[@]}"}
  part_end ) > "$PART_OUT" 2>&1 &

  # self-б) цель без harness/self/: оба файла появляются, равны пакетным.
  #   Ловит: группа self не раскладывается; instance.yaml не кладётся новой цели.
  part_slot; ( ok_flag=1
  C=$(new_case self-b); P="$C/proj"; bad=()
  rm -rf "$P/harness/self"
  rc=0; out=$(run_stand "$C/install.conf" "$C/harness.conf" 2>&1) || rc=$?
  [[ $rc -eq 0 ]] || bad+=("код $rc (ждали 0): $(tail -2 <<<"$out" | tr '\n' ' ')")
  cmp -s "$P/harness/self/core.json" "$SELF_CORE" || bad+=("core.json нет или не равен пакетному")
  cmp -s "$P/harness/self/instance.yaml" "$SELF_INSTANCE" || bad+=("instance.yaml нет или не равен шаблону пакета")
  case_result "self-б)" "цель без harness/self/ → core.json и instance.yaml появились, равны пакетным" ${bad[@]+"${bad[@]}"}
  part_end ) > "$PART_OUT" 2>&1 &

  # self-в) нетронутая копия шаблона instance.yaml переживает две повторные
  #   раскладки подряд. Ловит: существующий instance.yaml выпал из плана — опись
  #   видит прежнюю запись с тем же blob и снимает его («снято 1»), а следующая
  #   раскладка кладёт шаблон заново (потому и две подряд, и проверка после каждой).
  part_slot; ( ok_flag=1
  C=$(new_case self-c); P="$C/proj"; bad=()
  cmp -s "$P/harness/self/instance.yaml" "$SELF_INSTANCE" \
    || bad+=("у проекта-основы instance.yaml не равен шаблону — нетронутая копия не воспроизведена")
  for pass in 1 2; do
    rc=0; out=$(run_stand "$C/install.conf" "$C/harness.conf" 2>&1) || rc=$?
    [[ $rc -eq 0 ]] || bad+=("раскладка $pass: код $rc (ждали 0)")
    summary=$(grep -m1 '^опись: в описи ' <<<"$out" || true)
    grep -qE '^опись: в описи [0-9]+; снято 0;' <<<"$summary" \
      || bad+=("раскладка $pass: нет «снято 0»: ${summary:-строки описи нет}")
    cmp -s "$P/harness/self/instance.yaml" "$SELF_INSTANCE" \
      || bad+=("раскладка $pass: instance.yaml $( [[ -f "$P/harness/self/instance.yaml" ]] && echo изменён || echo снят )")
  done
  case_result "self-в)" "нетронутый шаблон instance.yaml: две раскладки подряд — «снято 0», файл на месте" ${bad[@]+"${bad[@]}"}
  part_end ) > "$PART_OUT" 2>&1 &

  # self-г) источник = цель (instance.yaml есть): байты, размер и права прежние,
  #   временных файлов рядом нет. Ловит: дверь пишет прямо в цель (усечение
  #   источника), теряет режим или бросает .layout-tmp.
  part_slot; ( ok_flag=1
  C=$(new_case self-d); P="$C/proj"; bad=()
  inst="$P/harness/self/instance.yaml"
  mkdir -p "$P/harness/self"
  printf 'роль: своя копия\nзаметки: живые\n' > "$inst"
  chmod 640 "$inst"
  st_before=$(stat -c '%s %a' "$inst"); blob_before=$(git hash-object "$inst")
  rc=0; out=$(run_stand "$C/install.conf" "$C/harness.conf" 2>&1) || rc=$?
  [[ $rc -eq 0 ]] || bad+=("код $rc (ждали 0): $(tail -2 <<<"$out" | tr '\n' ' ')")
  st_after=$(stat -c '%s %a' "$inst" 2>/dev/null || echo нет файла)
  [[ "$st_after" == "$st_before" ]] || bad+=("размер/права: $st_before → $st_after")
  [[ "$(git hash-object "$inst" 2>/dev/null || true)" == "$blob_before" ]] || bad+=("байты instance.yaml изменились")
  temps=$(self_temps "$P")
  [[ -z "$temps" ]] || bad+=("временные файлы в harness/self/: $(tr '\n' ' ' <<<"$temps")")
  case_result "self-г)" "источник = цель: instance.yaml побайтно и по правам прежний, временных рядом нет" ${bad[@]+"${bad[@]}"}
  part_end ) > "$PART_OUT" 2>&1 &

  # self-д) старый образец пакета на другом проекте → шаблон и .old-*; своя
  #   заполненная личность (в т.ч. с пробелами в имени) и имя установки — цел.
  #   Ловит: чужая личность остаётся навсегда; отложенный файл удаляется;
  #   заполненная личность отодвигается на каждой раскладке.
  part_slot; ( ok_flag=1
  C=$(new_case self-e); P="$C/proj"; bad=()
  mkdir -p "$P/harness/self"
  for sample in project project; do
    rm -f "$P"/harness/self/instance.yaml.old-*
    printf 'копия: %s\nроль: агент самого харнеса\n' "$sample" > "$P/harness/self/instance.yaml"
    rc=0; out=$(run_stand "$C/install.conf" "$C/harness.conf" 2>&1) || rc=$?
    [[ $rc -eq 0 ]] || bad+=("«$sample»: код $rc (ждали 0)")
    cmp -s "$P/harness/self/instance.yaml" "$SELF_INSTANCE" || bad+=("образец «$sample» не заменён шаблоном")
    grep -q '^роль: агент самого харнеса' "$P"/harness/self/instance.yaml.old-* 2>/dev/null \
      || bad+=("образец «$sample»: старый файл не отложен в instance.yaml.old-*")
  done
  for own in 'копия: Магазин цветов' 'копия: стенд'; do
    printf '%s\nроль: своя\n' "$own" > "$P/harness/self/instance.yaml"
    rc=0; out=$(run_stand "$C/install.conf" "$C/harness.conf" 2>&1) || rc=$?
    [[ "$(sed -n 2p "$P/harness/self/instance.yaml")" == "роль: своя" ]] || bad+=("«$own»: заполненная личность затронута")
  done
  case_result "self-д)" "старый образец на другом проекте → шаблон и .old-*; своя личность → файл цел" ${bad[@]+"${bad[@]}"}
  part_end ) > "$PART_OUT" 2>&1 &
}
