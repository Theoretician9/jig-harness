#!/usr/bin/env bash
# Проба: права панели довозит повтор установщика (--resume), а не только первая установка.
#
# Откуда взята. 03.12.2026 кнопка режима привезла строку harness-mode.py в
# harness/panel/sudoers-paneli.in. Права панели раскладывал только шаг 10, а он при
# --resume пропускается по штампу: обновление называет владельцу команду
# `sudo bash USTANOVIT.sh --resume`, и она прав панели не довозила — кнопка у
# обновлённой копии отвечала бы отказом прав. Права ставит шаг без штампа (шаг 12)
# тем же способом, что шаг 10: подстановка @PROJECT_DIR@/@AGENT_USER@, visudo -cf,
# install 0440 root:root; отказ visudo — не ставить и назвать.
#
# Стенд свой: копия установщика во временном каталоге, свой корень вместо /etc
# (подставной install кладёт файл в стенд), visudo — НАСТОЯЩИЙ (без root он судит
# файл, который может прочитать); нет visudo — судится текст, и вывод это называет.
# Шаг и строка достаются ПАРСИНГОМ копии; пустое извлечение — провал.
#
# Двери. USTANOVIT_UNDER_TEST — установщик, который судит проба (умолчание — пакетный).
# PANEL_RIGHTS_PATCH — патч, который проба прикладывает к КОПИИ, пока строки в пакете
# нет (пакет правит очередь); пустое значение — судить копию без патча (проба красная).
# Когда строка в пакете уже есть, патч не прикладывается.
# PANEL_TEMPLATE_UNDER_TEST — шаблон прав, который судит проба (умолчание — шаблон проекта).
set -u
root=$(cd "$(dirname "$0")/.." && pwd)
here=$root
# Проба лежит и в пакете (harness/scripts), и в проекте (scripts/): в проекте рядом
# установщика нет, путь к пакету берётся у конфига.
[ -f "$here/../USTANOVIT.sh" ] || here="$(python3 -c "import sys; sys.path.insert(0, '$root/scripts/lib'); import config; print(config.katalog_paketa() / 'harness')" 2>/dev/null || true)"
src=${USTANOVIT_UNDER_TEST:-$here/../USTANOVIT.sh}
[ -f "$src" ] || { echo "SKIP: установщик $src не найден"; exit 77; }
# Патч лежит в каталоге своей задачи; имя карточки в коде копии не держится — ищем по имени файла.
default_patch=$(ls "$root"/.tasks/*/USTANOVIT-panel-rights.patch 2>/dev/null | head -1)
patchf=${PANEL_RIGHTS_PATCH-$default_patch}
# Шаблон — из пакета установщика ($here): в пакете $root — уже каталог harness, и
# $root/harness/panel там нет.
template=$here/panel/sudoers-paneli.in
# В проекте судится шаблон проекта: пакет получает его позже, очередью слияния.
[ -f "$root/harness/panel/sudoers-paneli.in" ] && template=$root/harness/panel/sudoers-paneli.in
template=${PANEL_TEMPLATE_UNDER_TEST:-$template}
[ -f "$template" ] || { echo "FAIL: шаблона $template нет"; exit 1; }
fail=0
ok() { echo "ok:   $1"; }
bad() { echo "FAIL: $1"; fail=1; }

tmp=$(mktemp -d "${TMPDIR:-/tmp}/harness-run-XXXXXX"); trap 'rm -rf "$tmp"' EXIT
inst=$tmp/USTANOVIT.sh
cp "$src" "$inst"
want_re='^[[:space:]]*выдать_sudoers "\$step" harness-panel '
if grep -qE "$want_re" "$inst"; then
  ok "строка прав панели уже в установщике — патч не нужен"
elif [ -n "$patchf" ]; then
  if patch -s -p1 -d "$tmp" -i "$patchf" >"$tmp/patch.out" 2>&1; then ok "патч приложен к копии установщика"
  else bad "патч $patchf не лёг на копию: $(head -c 300 "$tmp/patch.out")"; fi
else
  echo "info: патч не прикладывается (PANEL_RIGHTS_PATCH пуст)"
fi
extract() { awk -v f="$1" 'index($0, f "() {")==1 {on=1} on {print} on && /^}$/ {exit}' "$inst"; }

# С заплатой С1 строк две: шаг 10 (по отметке) и шаг 12 (каждый прогон) — судится последняя.
line=$(grep -E "$want_re" "$inst" | tail -1)
[ -n "$line" ] || { echo "FAIL: строки «выдать_sudoers ... harness-panel» в установщике нет"; echo "ЕСТЬ КРАСНЫЕ"; exit 1; }
ok "права панели ставит выдать_sudoers"
fname=$(awk '/^[^ #][^ ]*\(\) \{/ {fn=$0} /^[[:space:]]*выдать_sudoers "\$step" harness-panel / {last=fn} END {print last}' "$inst")
fname=${fname%%()*}
body=$(extract "$fname")
[ -n "$body" ] || { echo "FAIL: тело шага «$fname» не извлечено"; echo "ЕСТЬ КРАСНЫЕ"; exit 1; }
if grep -q "уже_сделан $fname" <<<"$body"; then bad "права панели ставит $fname, а он пропускается на --resume"
else ok "права панели ставит $fname без пропуска на --resume"; fi
if grep -qE "^$fname\$" "$inst"; then ok "шаг $fname вызывается прогоном"; else bad "шаг $fname не вызывается прогоном"; fi

lib=$(extract выдать_sudoers)
[ -n "$lib" ] || { echo "FAIL: функция выдать_sudoers не найдена"; echo "ЕСТЬ КРАСНЫЕ"; exit 1; }
real_visudo=$(command -v visudo || ls /usr/sbin/visudo 2>/dev/null || true)
mkdir -p "$tmp/bin" "$tmp/proj/harness/panel" "$tmp/t"
# visudo стенда: путь /etc/… переводит в корень стенда; судит настоящий visudo,
# без него — код STAND_VISUDO.
cat > "$tmp/bin/visudo" <<'EOF'
#!/bin/sh
for a; do f=$a; done
case $f in /etc/*) f=$STAND/root$f ;; esac
[ -n "$REAL_VISUDO" ] && exec "$REAL_VISUDO" -cf "$f"
exit "${STAND_VISUDO:-0}"
EOF
# install стенда: доводы — в журнал, файл — в корень стенда.
cat > "$tmp/bin/install" <<'EOF'
#!/bin/sh
echo "$*" >> "$STAND/install.log"
for a; do s=$d; d=$a; done
mkdir -p "$(dirname "$STAND/root$d")" && cp "$s" "$STAND/root$d"
EOF
chmod +x "$tmp/bin/visudo" "$tmp/bin/install"
agent=standagent
run() { # $1 — код visudo стенда, если настоящего нет → вывод; итог прогона в $tmp/rc
  rm -rf "$tmp/install.log" "$tmp/root"
  STAND="$tmp" REAL_VISUDO="$real_visudo" STAND_VISUDO="$1" TMPDIR="$tmp/t" \
  PATH="$tmp/bin:/usr/bin:/bin" bash -c '
    DRY=0; PROJECT_DIR="$1"; HARNESS_SRC="$1/harness"; AGENT_USER="$2"; step="шаг стенда"
    скажи() { printf "%s\n" "$*"; }
    делай() { eval "$1"; }
    проверка() { eval "$3" >/dev/null 2>&1 || { echo "СТОП [$1]: $2"; exit 3; }; }
    eval "$3"
    eval "$4"' _ "$tmp/proj" "$agent" "$lib" "$line" 2>&1
  echo $? > "$tmp/rc"
}

cp "$template" "$tmp/proj/harness/panel/sudoers-paneli.in"
out=$(run 0)
installed=$tmp/root/etc/sudoers.d/harness-panel
want=$(sed -e "s|@PROJECT_DIR@|$tmp/proj|g" -e "s|@AGENT_USER@|$agent|g" "$template")
if [ "$(cat "$tmp/rc")" = 0 ] && [ -f "$installed" ]; then ok "прогон шага поставил sudoers-файл панели в корень стенда"
else bad "файл панели не поставлен: rc=$(cat "$tmp/rc") «$(head -c 300 <<<"$out")»"; fi
if [ "$(cat "$installed" 2>/dev/null)" = "$want" ]; then ok "поставлен шаблон с подстановкой паспорта"
else bad "поставлен не шаблон с подстановкой: $(head -c 300 "$installed" 2>/dev/null)"; fi
grep -qxF "harness-panel ALL=($agent) NOPASSWD: /usr/bin/python3 $tmp/proj/scripts/harness-mode.py *" "$installed" 2>/dev/null \
  && ok "право harness-panel на harness-mode.py есть, от агента" || bad "права harness-panel на harness-mode.py от агента нет"
# Скрипты проекта правит агент: под чужим пользователем они были бы его кодом с чужими
# правами. Право без «(…)» sudo исполняет от root, как «(ALL)» и «(root:…)», поэтому
# судится всякое право не от агента: каждый путь в нём — под /usr/local/lib/harness
# (root:root, агент туда не пишет). «/usr/bin/python3 <скрипт>» тоже не проходит:
# исполняется скрипт, а не python3.
not_agent=$(grep -vE '^[[:space:]]*(#|$)' "$installed" 2>/dev/null | grep -vE "^[^ ]+ ALL=\($agent\) " || true)
outside=$(grep -oE ' /[^ ]+' <<<"$not_agent" | grep -vE '^ /usr/local/lib/harness/' | head -1 || true)
[ -n "$not_agent" ] || bad "правило от root не найдено: разбор прав пуст"
[ -z "$outside" ] && ok "не от агента исполняется только /usr/local/lib/harness" \
  || bad "не от агента исполняется путь вне /usr/local/lib/harness:$outside"
grep -qE "^$agent ALL=\(root\) NOPASSWD: " "$installed" 2>/dev/null \
  && ok "право агента записано на пользователя паспорта ($agent)" || bad "право агента не на пользователя паспорта"
grep -q '@PROJECT_DIR@\|@AGENT_USER@' "$installed" 2>/dev/null && bad "подстановка не сделана"
if grep -qE -- "^-o root -g root -m 0440 .* /etc/sudoers\.d/harness-panel$" "$tmp/install.log" 2>/dev/null; then
  ok "ставится install 0440 root:root в /etc/sudoers.d/harness-panel"
else bad "install не тот: $(cat "$tmp/install.log" 2>/dev/null)"; fi
if [ -n "$real_visudo" ]; then
  if "$real_visudo" -cf "$installed" >/dev/null 2>&1; then ok "visudo -cf принимает поставленный файл ($real_visudo)"
  else bad "visudo -cf отвергает поставленный файл: $("$real_visudo" -cf "$installed" 2>&1 | head -3)"; fi
else
  echo "info: visudo нет — синтаксис sudoers не судится, судится только текст"
fi

# Битый шаблон: visudo обязан отказать до установки, файл не ставится, отказ назван.
sed 's|^harness-panel ALL=(@AGENT_USER@) |harness-panel ALL=(@AGENT_USER@ |' "$template" > "$tmp/proj/harness/panel/sudoers-paneli.in"
out=$(run 1)
if [ -e "$installed" ]; then bad "visudo отказал, а файл поставлен"; else ok "отказ visudo — файл не ставится"; fi
if [ "$(cat "$tmp/rc")" != 0 ] && grep -q 'harness-panel' <<<"$out"; then ok "отказ visudo назван (стоп с именем файла)"
else bad "отказ visudo не назван: rc=$(cat "$tmp/rc") «$out»"; fi

[ "$fail" = 0 ] && echo "ВСЁ ЗЕЛЁНОЕ" || echo "ЕСТЬ КРАСНЫЕ"
exit "$fail"
