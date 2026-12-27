#!/usr/bin/env bash
# Проба: повтор установщика довозит root-копии панели, раскладка не падает на чужом файле.
#
# Откуда взята (письма копий, С1 часть C, 20.12.2026).
# (1) sample-35: /usr/local/lib/harness/lib/config.sh ставил только шаг 10, а --resume пропускает
#     его по штампу — root-скрипты панели читали конфиг библиотекой первой установки.
#     Копию обязан довозить шаг без штампа, и только при расхождении содержимого.
# (2) sample-11: раскладчик делал `chmod +x scripts/*.sh …` одной командой под set -e;
#     файл владельца root chmod не берёт даже с готовым +x, раскладка падала, обновление
#     откатывалось. Чужой файл с +x — без отказа, без +x — назван строкой (путь, владелец),
#     прочие получают +x.
#
# Стенд свой: копии установщика и раскладчика во временном каталоге; install и cmp стенда
# переводят /usr/local/… в корень стенда; «чужие» файлы — символьные ссылки на файлы root
# (chmod идёт по ссылке и получает настоящий отказ). Шаг, функция и блок chmod достаются
# РАЗБОРОМ копий; пустое извлечение — провал.
#
# Двери. USTANOVIT_UNDER_TEST, RAZLOZHIT_UNDER_TEST — судимые файлы (умолчание — пакетные).
# ROOT_COPIES_PATCH, LAYOUT_CHMOD_PATCH — заплаты, которые проба прикладывает к КОПИЯМ, пока
# правки в пакете нет (пакет правит оркестратор); пустое значение — судить без заплаты (красная).
# Когда правка в пакете уже есть, заплата не прикладывается.
set -u
root=$(cd "$(dirname "$0")/.." && pwd)
here=$root
# Проба лежит и в пакете (harness/scripts), и в проекте (scripts/): в проекте рядом
# установщика нет, путь к пакету берётся у конфига.
[ -f "$here/../USTANOVIT.sh" ] || here="$(python3 -c "import sys; sys.path.insert(0, '$root/scripts/lib'); import config; print(config.katalog_paketa() / 'harness')" 2>/dev/null || true)"
inst_src=${USTANOVIT_UNDER_TEST:-$here/../USTANOVIT.sh}
lay_src=${RAZLOZHIT_UNDER_TEST:-$here/razlozhit-harnes.sh}
[ -f "$inst_src" ] || { echo "SKIP: установщик $inst_src не найден"; exit 77; }
[ -f "$lay_src" ] || { echo "FAIL: раскладчика $lay_src нет"; echo "ЕСТЬ КРАСНЫЕ"; exit 1; }
inst_patch=${ROOT_COPIES_PATCH-$(ls "$root"/.tasks/*/USTANOVIT-resume-root-lib.patch 2>/dev/null | head -1)}
lay_patch=${LAYOUT_CHMOD_PATCH-$(ls "$root"/.tasks/*/razlozhit-chmod-foreign.patch 2>/dev/null | head -1)}
fail=0
ok() { echo "ok:   $1"; }
bad() { echo "FAIL: $1"; fail=1; }

tmp=$(mktemp -d "${TMPDIR:-/tmp}/harness-run-XXXXXX"); trap 'rm -rf "$tmp"' EXIT
mkdir -p "$tmp/pkg/harness"
inst=$tmp/pkg/USTANOVIT.sh; lay=$tmp/pkg/harness/razlozhit-harnes.sh
cp "$inst_src" "$inst"
# Раскладчик разрезан на части: судится его текст вместе с частями СВОЕГО дерева — рядом с пакетной
# точкой входа лежат прежние части, и правка в проекте проходила бы мимо пробы.
source "$root/scripts/lib/test_helpers.sh"
mkdir -p "$tmp/entry/scripts"; ln -s "$root/scripts/lib" "$tmp/entry/scripts/lib"
cp "$lay_src" "$tmp/entry/razlozhit-harnes.sh"
demon_text "$tmp/entry/razlozhit-harnes.sh" > "$lay"

apply() { # $1 — заплата, $2 — признак «правка уже в файле» (grep -E), $3 — файл
  if grep -qE "$2" "$3"; then ok "правка уже в $(basename "$3") — заплата не нужна"
  elif [ -n "$1" ]; then
    if patch -s -p1 -d "$tmp/pkg" -i "$1" >"$tmp/patch.out" 2>&1; then ok "заплата $(basename "$1") приложена к копии"
    else bad "заплата $1 не легла на копию: $(head -c 300 "$tmp/patch.out")"; fi
  else echo "info: заплата к $(basename "$3") не прикладывается (дверь пуста)"; fi
}
apply "$inst_patch" 'cmp -s "\$1" "\$2"' "$inst"
apply "$lay_patch" 'chmod \+x "\$f"' "$lay"

# ---- (1) root-копия библиотеки на --resume ----
lib_dst=/usr/local/lib/harness/lib/config.sh
# Разбор: функции установщика, тела, кто кого зовёт; шаги, которые прогон вызывает.
python3 - "$inst" "$lib_dst" > "$tmp/parse" <<'EOF'
import re, sys
text = open(sys.argv[1], encoding="utf-8").read().splitlines()
target = sys.argv[2]
bodies, name = {}, None
for line in text:
    m = re.match(r"^([^\s#=()]+)\(\) \{", line)
    if m and name is None:
        name, buf = m.group(1), [line]
        if line.rstrip().endswith("}") and line.count("{") == line.count("}"):
            bodies[name], name = "\n".join(buf), None
        continue
    if name is not None:
        buf.append(line)
        if line == "}":
            bodies[name], name = "\n".join(buf), None
called = {l.strip() for l in text if re.fullmatch(r"шаг_[^\s]+", l.strip())}
def calls(body, fn):
    return re.search(r"(^|[\s;&|(])" + re.escape(fn) + r"($|[\s;&|)])", body.split("\n", 1)[1] if "\n" in body else "") is not None
holders = {n for n, b in bodies.items() if target in b}
reach = set(holders)
for _ in range(4):
    reach |= {n for n, b in bodies.items() if any(calls(b, h) for h in reach)}
helpers = sorted(h for h in holders if not h.startswith("шаг_"))
for n in sorted(reach):
    if n.startswith("шаг_") and n in called:
        print("STEP", n, "stamped" if f"уже_сделан {n}" in bodies[n] else "unstamped")
for h in helpers:
    print("HELPER", h)
EOF
steps=$(grep -c '^STEP ' "$tmp/parse")
[ "$steps" -gt 0 ] || bad "ни один вызываемый шаг не ставит $lib_dst (разбор пуст)"
if grep -q '^STEP .* unstamped$' "$tmp/parse"; then ok "$lib_dst ставит шаг без штампа: $(awk '/unstamped$/ {print $2}' "$tmp/parse" | tr '\n' ' ')"
else bad "$lib_dst ставят только шаги со штампом ($(awk '/^STEP/ {print $2}' "$tmp/parse" | tr '\n' ' ')) — --resume их пропускает"; fi

helper=$(awk '/^HELPER/ {print $2; exit}' "$tmp/parse")
if [ -z "$helper" ]; then
  bad "копию $lib_dst ставит тело шага, а не функция — повтор без штампа не судится"
else
  # Тело функции и функций, которые она зовёт (одна ступень вглубь — по разбору копии).
  python3 - "$inst" "$helper" > "$tmp/funcs.sh" <<'EOF'
import re, sys
text = open(sys.argv[1], encoding="utf-8").read().splitlines()
bodies, name = {}, None
for line in text:
    m = re.match(r"^([^\s#=()]+)\(\) \{", line)
    if m and name is None:
        name, buf = m.group(1), [line]; continue
    if name is not None:
        buf.append(line)
        if line == "}": bodies[name], name = "\n".join(buf), None
want, seen = [sys.argv[2]], []
while want:
    n = want.pop()
    if n in seen or n.startswith("шаг_") or n not in bodies: continue
    seen.append(n)
    want += [m for m in bodies if m != n and re.search(r"(^|\s)" + re.escape(m) + r"(\s|$)", bodies[n].split("\n", 1)[1])]
print("\n\n".join(bodies[n] for n in seen))
EOF
  mkdir -p "$tmp/bin" "$tmp/proj/scripts/lib" "$tmp/proj/harness"
  mkdir "$tmp/proj/panel"; ln -s ../panel "$tmp/proj/harness/panel"
  # install и cmp стенда: /usr/local/… — в корень стенда; доводы install — в журнал.
  cat > "$tmp/bin/install" <<'EOF'
#!/bin/bash
echo "$*" >> "$STAND/install.log"
for a; do s=$d; d=$a; done
mkdir -p "$(dirname "$STAND/root$d")" && cp "$s" "$STAND/root$d"
EOF
  cat > "$tmp/bin/cmp" <<'EOF'
#!/bin/bash
args=(); for a; do case $a in /usr/local/*) a=$STAND/root$a ;; esac; args+=("$a"); done
exec /usr/bin/cmp "${args[@]}"
EOF
  chmod +x "$tmp/bin/install" "$tmp/bin/cmp"
  echo 'HARNESS_LIB_VERSION=new' > "$tmp/proj/scripts/lib/config.sh"
  echo '#!/bin/sh' > "$tmp/proj/harness/panel/panel-expose-root.sh"
  echo 'server {}' > "$tmp/proj/harness/panel/nginx-panel.conf.in"
  run_helper() {
    rm -f "$tmp/install.log"
    STAND="$tmp" PATH="$tmp/bin:/usr/bin:/bin" bash -c '
      DRY=0; PROJECT_DIR="$1"; HARNESS_SRC="$1"  # источник root-копий: проект, а с заплатой root-act — пакет
      скажи() { printf "%s\n" "$*"; }
      делай() { eval "$1"; }
      eval "$2"
      "$3"' _ "$tmp/proj" "$(cat "$tmp/funcs.sh")" "$helper" > "$tmp/helper.out" 2>&1
    echo $? > "$tmp/rc"
  }
  stand_lib=$tmp/root$lib_dst
  mkdir -p "$(dirname "$stand_lib")"
  echo 'HARNESS_LIB_VERSION=old' > "$stand_lib"
  run_helper
  if [ "$(cat "$tmp/rc")" = 0 ] && cmp -s "$tmp/proj/scripts/lib/config.sh" "$stand_lib"; then
    ok "устаревшая копия $lib_dst заменена пакетной ($helper)"
  else bad "копия $lib_dst не заменена: rc=$(cat "$tmp/rc") «$(head -c 300 "$tmp/helper.out")»"; fi
  if grep -qE -- "-o root -g root -m 0644 .*/scripts/lib/config\.sh $lib_dst$" "$tmp/install.log" 2>/dev/null; then
    ok "копия ставится install 0644 root:root"
  else bad "install копии не тот: $(cat "$tmp/install.log" 2>/dev/null)"; fi
  run_helper
  if [ "$(cat "$tmp/rc")" = 0 ] && ! grep -q "$lib_dst" "$tmp/install.log" 2>/dev/null; then
    ok "равная копия не переставляется (сверка содержимого)"
  else bad "равную копию ставит заново или отказ: rc=$(cat "$tmp/rc") $(cat "$tmp/install.log" 2>/dev/null)"; fi
fi

# ---- (2) chmod раскладчика на чужом файле ----
# Блок — от условия отката до его fi; в нём обязаны быть все три маски.
awk '/^if \[\[ \$\{#ROLLBACK_ARGS\[@\]\} -eq 0 \]\]; then$/ {on=1} on {print} on && /^fi$/ {exit}' "$lay" > "$tmp/chmod.sh"
for mask in 'scripts/\*\.sh' 'scripts/hooks/\*\.sh' 'harness/demons/\*\.sh'; do
  grep -q "chmod" "$tmp/chmod.sh" && grep -q "$mask" "$tmp/chmod.sh" \
    || { bad "блок chmod раскладчика с маской ${mask//\\/} не извлечён"; echo "ЕСТЬ КРАСНЫЕ"; exit 1; }
done
ok "блок chmod раскладчика извлечён ($(wc -l < "$tmp/chmod.sh") строк)"
root_x=$(for f in /usr/bin/env /bin/sh /usr/bin/true; do [ -x "$f" ] && [ "$(stat -L -c %U "$f")" = root ] && { echo "$f"; break; }; done)
root_nox=$(for f in /etc/hostname /etc/passwd /etc/hosts; do [ -f "$f" ] && [ ! -x "$f" ] && [ "$(stat -L -c %U "$f")" = root ] && { echo "$f"; break; }; done)
if [ "$(id -u)" = 0 ] || [ -z "$root_x" ] || [ -z "$root_nox" ]; then
  echo "SKIP: стенду нужен не-root и файлы root с +x и без (uid=$(id -u))"; [ "$fail" = 0 ] && exit 77; echo "ЕСТЬ КРАСНЫЕ"; exit 1
fi
P=$tmp/lay; mkdir -p "$P/scripts/hooks" "$P/harness/demons"
# Порядок имён: чужие файлы идут ДО своих — прочие обязаны получить +x и после отказа.
ln -s "$root_x" "$P/scripts/a-foreign-x.sh"
ln -s "$root_nox" "$P/scripts/b-foreign-nox.sh"
for f in scripts/c-own.sh scripts/hooks/own.sh harness/demons/own.sh; do printf '#!/bin/sh\n' > "$P/$f"; chmod 644 "$P/$f"; done
out=$(PROJECT_DIR="$P" bash -c 'set -euo pipefail; ROLLBACK_ARGS=(); eval "$1"; echo "блок пройден"' _ "$(cat "$tmp/chmod.sh")" 2>&1)
rc=$?
if [ "$rc" = 0 ] && grep -q "блок пройден" <<<"$out"; then ok "чужие файлы не валят раскладку под set -e"
else bad "раскладка падает на чужом файле: rc=$rc «$(head -c 300 <<<"$out")»"; fi
own_x=1; for f in scripts/c-own.sh scripts/hooks/own.sh harness/demons/own.sh; do [ -x "$P/$f" ] || own_x=0; done
[ "$own_x" = 1 ] && ok "свои файлы без +x получили +x (и после чужого)" || bad "свои файлы остались без +x"
# Владелец — отдельным словом вне пути: строка chmod с одним путём владельца не называет.
if grep -F "$P/scripts/b-foreign-nox.sh" <<<"$out" | sed "s|$P/scripts/b-foreign-nox.sh||g" | grep -qw root; then ok "чужой файл без +x назван строкой с владельцем"
else bad "чужой файл без +x не назван (путь и владелец): «$(head -c 300 <<<"$out")»"; fi
# Хвост вывода упавшей раскладки уходит в отчёт обновления: просьбы сделать что-то под root там быть не должно.
if grep -qiE "нужен root|chmod \+x '" <<<"$out"; then bad "строка о чужом файле просит root: «$(head -c 300 <<<"$out")»"
else ok "строка о чужом файле root-команды не просит"; fi
if grep -q "a-foreign-x.sh" <<<"$out"; then bad "чужой файл с +x назван как отказ: $(grep a-foreign-x.sh <<<"$out")"
else ok "чужой файл с +x — без отказа и без строки"; fi

[ "$fail" = 0 ] && echo "ВСЁ ЗЕЛЁНОЕ" || echo "ЕСТЬ КРАСНЫЕ"
exit "$fail"
