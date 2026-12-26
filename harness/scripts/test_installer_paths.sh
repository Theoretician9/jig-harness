#!/usr/bin/env bash
# Проба: пути установщика на обновлении (Д-10, Д-11 и запись версии, повтор 10.11.2026).
#
# Д-10: копия пакета у агента сливалась с новым пакетом, и файлы, убранные новой версией,
#   оставались и шли в первый коммит. Теперь отличающаяся копия отодвигается в .bak-<метка>.
# Д-11: шаг 12 требует ss, а шаг 2 при --resume пропущен: шаг 12 обязан поставить iproute2 сам.
# Версия: путь через установщик не писал версию, и update.py --версия говорил «ещё не записана».
# Функции достаются ПАРСИНГОМ установщика; пустое извлечение — провал.
# Дверь мутаций: USTANOVIT_UNDER_TEST — установщик, который судит проба.
set -u
here=$(cd "$(dirname "$0")/.." && pwd)
src=${USTANOVIT_UNDER_TEST:-$here/../USTANOVIT.sh}
[ -f "$src" ] || { echo "SKIP: установщик $src не найден (проба живёт в пакете)"; exit 77; }
fail=0
ok()  { echo "ok:   $1"; }
bad() { echo "FAIL: $1"; fail=1; }
extract() { awk -v f="$1" 'index($0, f "() {")==1 {on=1} on {print} on && /^}$/ {exit}' "$src"; }
tmp=$(mktemp -d); trap 'rm -rf "$tmp"' EXIT

# ── Д-10: положить_пакет ──
fns=""
for f in положить_пакет записать_версию_пакета запуск_от_агента шаг_12; do
  body=$(extract "$f")
  [ -n "$body" ] || { echo "FAIL: функция $f не найдена в установщике"; exit 1; }
  fns+="$body"$'\n'
done
# С заплатой С1 пакет кладёт агент (send_to_agent); стенд — сам себе агент, без sudo.
fns+="$(extract send_to_agent)"$'\n'"$(extract agent_dir)"$'\n'"$(extract only_root_above)"
# Судья предпосылок подключён, как в установщике: шаги 2 и 12 зовут его функции.
judge_line=". '$here/scripts/lib/prerequisites.sh'"
printf '%s\n' "$judge_line" "$fns" > "$tmp/lib.sh"
export AS_AGENT= AGENT_USER="$(id -un)"

new="$tmp/new"; dst="$tmp/home/STARTER-PACKAGE"
mkdir -p "$new/harness" "$dst/scripts"
echo new > "$new/a.txt"; echo fresh > "$new/harness/fresh.txt"
echo old > "$dst/a.txt"; echo gone > "$dst/scripts/test_ustanovit_units.sh"
bash -c ". '$tmp/lib.sh'; положить_пакет '$new' '$dst' T1" >/dev/null 2>&1
[ ! -e "$dst/scripts/test_ustanovit_units.sh" ] && ok "убранного новой версией файла в копии агента нет" || bad "убранного новой версией файла в копии агента нет"
[ -f "$dst.bak-T1/scripts/test_ustanovit_units.sh" ] && ok "старая копия лежит в .bak-метка" || bad "старой копии в .bak нет"
[ "$(cat "$dst/a.txt" 2>/dev/null)" = new ] && [ -f "$dst/harness/fresh.txt" ] && ok "новый пакет на месте" || bad "новый пакет не лёг"

bash -c ". '$tmp/lib.sh'; положить_пакет '$new' '$dst' T2" >/dev/null 2>&1
[ ! -e "$dst.bak-T2" ] && ok "одинаковая копия: лишнего .bak нет" || bad "одинаковая копия отодвинута"

rm -rf "$dst"
bash -c ". '$tmp/lib.sh'; положить_пакет '$new' '$dst' T3" >/dev/null 2>&1
[ ! -e "$dst.bak-T3" ] && [ -f "$dst/a.txt" ] && ok "пустое место: .bak нет, пакет лёг" || bad "пустое место: неверный исход"

body7=$(extract шаг_7а)
grep -q "положить_пакет '" <<<"$body7" && ! grep -q "cp -a '\$SCRIPT_DIR/\.'" <<<"$body7" \
  && ok "шаг 7-а кладёт пакет через положить_пакет, не слиянием" || bad "шаг 7-а сливает пакет поверх старой копии"

# ── Д-13: отличие только в __pycache__ не отодвигает копию ──
rm -rf "$dst"; mkdir -p "$dst"; cp -a "$new/." "$dst/"; mkdir -p "$dst/harness/__pycache__"; echo x > "$dst/harness/__pycache__/m.cpython-312.pyc"; echo y > "$dst/z.pyc"
bash -c ". '$tmp/lib.sh'; положить_пакет '$new' '$dst' T4" >/dev/null 2>&1
[ ! -e "$dst.bak-T4" ] && ok "отличие только в __pycache__: .bak нет" || bad "__pycache__ вызвал .bak"

# ── Д-12: источник старше копии агента ──
g() { git -C "$1" -c user.email=a@b -c user.name=n "${@:2}"; }
rm -rf "$tmp/s" "$tmp/d"; mkdir "$tmp/s"; g "$tmp/s" init -q; echo 1 > "$tmp/s/f"; g "$tmp/s" add -A; g "$tmp/s" commit -qm 1
cp -a "$tmp/s" "$tmp/d"; echo 2 > "$tmp/d/f"; g "$tmp/d" commit -qam 2
out=$(bash -c ". '$tmp/lib.sh'; скажи() { printf '%s\n' \"\$*\"; }; положить_пакет '$tmp/s' '$tmp/d' T5" 2>&1)
[ ! -e "$tmp/d.bak-T5" ] && [ "$(cat "$tmp/d/f")" = 2 ] && ok "источник старше копии: копия не тронута, .bak нет" || bad "источник старше копии: копию откатило"
grep -q "$tmp/d" <<<"$out" && ok "источник старше копии: строка с путём к копии" || bad "нет строки о более новой копии: $out"
# обратное: источник новее — копия обновляется
rm -rf "$tmp/d"; cp -a "$tmp/s" "$tmp/d"; echo 3 > "$tmp/s/f"; g "$tmp/s" commit -qam 3
bash -c ". '$tmp/lib.sh'; положить_пакет '$tmp/s' '$tmp/d' T6" >/dev/null 2>&1
[ -e "$tmp/d.bak-T6" ] && [ "$(cat "$tmp/d/f")" = 3 ] && ok "источник новее копии: копия заменена" || bad "источник новее копии не принят"

# ── прерванная попытка: копия новее источника, а раскладка не дошла до конца (sample-11 22.12) ──
: > "$tmp/lay.sh"
for f in раскладка_была версия_копии отложить_прерванную; do
  body=$(extract "$f"); [ -n "$body" ] || { echo "FAIL: функция $f не найдена в установщике"; exit 1; }
  printf '%s\n' "$body" >> "$tmp/lay.sh"
done
mkdir -p "$tmp/pr" "$tmp/etc" "$tmp/stamps"
stand_pair() { # источник (3) старше копии (4); у копии образец harness.conf, он же лежит живым
  rm -rf "$tmp/d" "$tmp"/d.bak-* "$tmp"/stamps/* "$tmp/pr/.layout-manifest"; cp -a "$tmp/s" "$tmp/d"; echo 4 > "$tmp/d/f"
  mkdir -p "$tmp/d/harness/config"; echo 'KEY="4"' > "$tmp/d/harness/config/harness.conf"
  g "$tmp/d" add -A; g "$tmp/d" commit -qm 4; echo "${1:-KEY=\"4\"}" > "$tmp/etc/harness.conf"
}
lay_attempt() { # $1=метка: оба действия шага 7-а подряд
  AS_AGENT= AGENT_USER="$(id -un)" bash -c "set -Eeuo pipefail; . '$tmp/lib.sh'; . '$tmp/lay.sh'; скажи() { printf '%s\n' \"\$*\"; }
    PROJECT_DIR='$tmp/pr' STAMP_DIR='$tmp/stamps' CONF='$tmp/etc/install.conf'
    отложить_прерванную '$tmp/s' '$tmp/d' $1; положить_пакет '$tmp/s' '$tmp/d' $1" 2>&1
}
stand_pair; out=$(lay_attempt P1)
s_sha=$(git -C "$tmp/s" rev-parse --short=8 HEAD); d_sha=$(git -C "$tmp/d.bak-P1" rev-parse --short=8 HEAD 2>/dev/null)
[ "$(cat "$tmp/d/f")" = 3 ] && [ -e "$tmp/d.bak-P1/f" ] && ok "прерванная попытка: стоит запущенный источник, прежняя копия в .bak" || bad "прерванная попытка: судится чужая версия: $out"
[ ! -e "$tmp/etc/harness.conf" ] && ok "прерванная попытка: нетронутый образец harness.conf снят" || bad "прерванная попытка: образец чужой версии остался живым"
[ -n "$d_sha" ] && grep "запущен" <<<"$out" | grep "$s_sha" | grep -q "стоит.*$d_sha" && ok "прерванная попытка: названы обе версии" || bad "версии «запущен X, стоит Y» не названы: $out"
stand_pair 'KEY="правлен"'; lay_attempt P2 >/dev/null
[ -e "$tmp/etc/harness.conf" ] && ok "прерванная попытка: правленый harness.conf цел" || bad "прерванная попытка: правленый harness.conf потерян"
stand_pair; : > "$tmp/pr/.layout-manifest"; out=$(lay_attempt P3)
[ "$(cat "$tmp/d/f")" = 4 ] && [ -e "$tmp/etc/harness.conf" ] && ok "раскладка уже была: более новая копия и harness.conf не тронуты" || bad "живая установка откачена старым источником"
grep "запущен" <<<"$out" | grep -q "$s_sha" && ok "раскладка уже была: версии тоже названы" || bad "раскладка уже была, а версии не названы: $out"
stand_pair; : > "$tmp/stamps/шаг_7а.done"; lay_attempt P4 >/dev/null
[ "$(cat "$tmp/d/f")" = 4 ] && ok "шаг 7-а отмечен (установка старше описи): копия не тронута" || bad "установка старше описи откачена"
# опись пишется раньше конца раскладки: обрыв между ними — всё ещё прерванная попытка
stand_pair; : > "$tmp/pr/.layout-manifest"; : > "$tmp/stamps/шаг_7а.начат"; lay_attempt P5 >/dev/null
[ "$(cat "$tmp/d/f")" = 3 ] && ok "обрыв после описи: ставится запущенный источник" || bad "обрыв после описи: принят за законченную раскладку"
stand_pair; : > "$tmp/pr/.layout-manifest"; : > "$tmp/stamps/шаг_7а.начат"; : > "$tmp/stamps/шаг_7а.done"; lay_attempt P6 >/dev/null
[ "$(cat "$tmp/d/f")" = 4 ] && ok "шаг 7-а дошёл до конца: след начала копию не откатывает" || bad "законченная установка откачена по следу начала"
# сам шаг: прерванную откладывает до укладки, след начала ставит до раскладчика
line_of() { grep -nF -- "$1" <<<"$body7" | head -1 | cut -d: -f1; }
n_put=$(line_of 'отложить_прерванную '); n_lay=$(line_of 'положить_пакет '); n_mark=$(line_of 'шаг_7а.начат'); n_run=$(line_of "bash '\$rollout' |")
[ -n "$n_put" ] && [ -n "$n_run" ] && [ "$n_put" -lt "$n_lay" ] && [ "${n_mark:-99999}" -lt "$n_run" ] \
  && ok "шаг 7-а: порядок «отложить, положить, след начала, раскладка»" || bad "шаг 7-а: порядок неверен (${n_put:-нет} ${n_lay:-нет} ${n_mark:-нет} ${n_run:-нет})"
grep -q "запуск_от_агента.*mkdir -p '\$LOG_DIR/inbox/обработано'" <<<"$body7" \
  && ok "п. 12: каталог обработано/ ставит шаг 7-а — и там, где диспетчер выключен" || bad "п. 12: в варианте А каталог обработано/ не создаёт никто"

# ── проверка шага: причина провала и пульс ──
printf '%s\n' "$judge_line" > "$tmp/check.sh"
for f in проверка вывод_провала стоп пульс_старт пульс_стоп рисует_svg кодер_svg поставить_рисование; do
  body=$(extract "$f"); [ -n "$body" ] || { echo "FAIL: функция $f не найдена в установщике"; exit 1; }
  printf '%s\n' "$body" >> "$tmp/check.sh"
done
check_run() { # $1=команда проверки → вывод и код
  STEP_PULSE_SEC=1 bash -c "set -Eeuo pipefail; . '$tmp/check.sh'; DRY=0 CURRENT_STEP=шаг PULSE_PID='' SELF=x STEP_PULSE_SEC=1
    CHECKED_LIST=(); FAILED_LIST=(); проверка 'шаг' 'самопроверка' \"\$1\" 'диагностика'; echo \"дальше \${#CHECKED_LIST[@]}\"" _ "$1" 2>&1
}
long_key="1234567890:$(printf 'A%.0s' {1..35})"   # вид токена бота, собран на месте
rc=0; out=$(check_run "echo '  ПЛОХО а) случай'; seq 1 30; echo 'хвост $long_key'; exit_code() { return 1; }; exit_code") || rc=$?
[ "$rc" = 1 ] && grep -q 'ПЛОХО а) случай' <<<"$out" && grep -q 'хвост' <<<"$out" && grep -q 'СТОП на шаге' <<<"$out" \
  && ok "провал проверки: строка «ПЛОХО», хвост и СТОП" || bad "провал проверки без причины (код $rc): $out"
grep -v 'проверка:' <<<"$out" | grep -qF "$long_key" && bad "токен из вывода проверки напечатан" || ok "длинный ключ в выводе проверки скрыт"
rc=0; out=$(check_run "echo шум; sleep 3") || rc=$?
[ "$rc" = 0 ] && grep -q 'идёт «самопроверка»' <<<"$out" && grep -q 'дальше 1' <<<"$out" && ! grep -q '^ *шум$' <<<"$out" \
  && ok "долгая проверка: пульс есть, вывод зелёной не печатается" || bad "долгая проверка молчит или шумит (код $rc): $out"

# самопроверка сторожа — той же проверкой: команда берётся из шага 7-а как есть
sentinel_check=$(awk '/решения сторожа систем доказаны/ {on=3} on-- > 0' <<<"$body7")
[ -n "$sentinel_check" ] || { echo "FAIL: проверка сторожа в шаге 7-а не найдена"; exit 1; }
mkdir -p "$tmp/sp/harness/demons"
sentinel_run() { # $1=тело сторожа стенда
  printf '%s\n' "$1" > "$tmp/sp/harness/demons/sentinel.sh"
  bash -c "set -Eeuo pipefail; . '$tmp/check.sh'; sudo() { shift 2; \"\$@\"; }; step=шаг AGENT_USER=x PROJECT_DIR='$tmp/sp'
    DRY=0 CURRENT_STEP=шаг PULSE_PID='' SELF=x STEP_PULSE_SEC=60 CHECKED_LIST=() FAILED_LIST=()
    $sentinel_check
    echo 'дальше'" 2>&1
}
rc=0; out=$(sentinel_run 'echo "  ПЛОХО порог метки"; echo "SELFTEST: КРАСНЫЙ"; exit 1') || rc=$?
[ "$rc" = 1 ] && grep -v 'проверка:' <<<"$out" | grep -q 'ПЛОХО порог метки' && ok "красный сторож: причина видна" || bad "красный сторож молчит (код $rc): $out"
rc=0; out=$(sentinel_run 'echo "SELFTEST: зелёный (7 путей)"') || rc=$?
[ "$rc" = 0 ] && grep -q '^дальше' <<<"$out" && ok "зелёный сторож принят" || bad "зелёный сторож не принят (код $rc): $out"

# ── картинка сводки: convert без кодера SVG не годится ──
draw_run() { # $1=что умеет convert до, $2=после установки, $3=код apt, $4=вызов
  AS_AGENT= bash -c "set -Eeuo pipefail; . '$tmp/check.sh'; DRY=0 APT_UPDATE=: DONE_LIST=() MANUAL_LIST=(); have='$1'
    convert() { [ \"\$have\" != нет ] || return 127; echo \"\$have\"; }
    command() { if [ \"\$1\" = -v ] && [ \"\$2\" = convert ]; then [ \"\$have\" != нет ]; else builtin command \"\$@\"; fi; }
    apt-cache() { case \"\$2\" in imagemagick) echo '  Depends: imagemagick-6.q16' ;; imagemagick-6.q16) printf '  Depends: libc6\n  Recommends: libmagickcore-6.q16-7-extra\n' ;; esac; }
    apt_поставить() { echo \"+ \$*\"; [ ${3:-0} = 0 ] || return ${3:-0}; have='$2'; }
    делай() { eval \"\$1\"; }; уже_сделан() { return 0; }; предпосылки_на_месте() { :; }; скажи() { :; }
    ${4:-поставить_рисование}; echo \"готово \${#DONE_LIST[@]} руками \${#MANUAL_LIST[@]}\"; echo \"совет \${MANUAL_LIST[*]:-}\"" 2>&1
}
out=$(draw_run "PNG" "MSVG SVG")
grep -q '^+ .*--install-recommends imagemagick' <<<"$out" && grep -q 'готово 1 руками 0' <<<"$out" && ok "convert без MSVG: кодер ставится" || bad "convert без кодера принят за годный: $out"
# рекомендации уже стоящего пакета apt не доставляет — кодер назван своим именем
grep -q '^+ .* libmagickcore-6.q16-7-extra' <<<"$out" && ok "convert уже стоит без кодера: кодер назван именем этого выпуска" || bad "стоящему convert кодер не приедет: $out"
if [ -n "$(apt-cache policy imagemagick 2>/dev/null | grep -v 'none' | grep -E 'Candidate|Кандидат')" ]; then
  names=$(grep '^+' <<<"$out" | tr ' ' '\n' | grep '^[a-z]' | grep -v -- '-extra$'; extract поставить_рисование | grep -oE '[a-z0-9.-]+-extra' | sort -u)
  none=""; for n in $names; do apt-cache policy "$n" 2>/dev/null | grep -E 'Candidate|Кандидат' | grep -qv none || none+=" $n"; done
  [ -n "$names" ] && [ -z "$none" ] && ok "имена пакетов есть у apt этой машины" || bad "у apt нет пакета:$none"
else
  echo "пропуск: у apt нет списков пакетов — имена не сверены"
fi
out=$(draw_run "MSVG" "MSVG"); grep -q '^+' <<<"$out" && bad "годный convert ставится заново: $out" || ok "годный convert: apt не зовётся"
out=$(draw_run нет нет); grep -q 'готово 0 руками 1' <<<"$out" && ok "кодер не встал: строка владельцу, установка идёт" || bad "отказ кодера не назван: $out"
out=$(draw_run нет нет 100); grep -q 'готово 0 руками 1' <<<"$out" && grep -q 'совет .*--install-recommends imagemagick' <<<"$out" \
  && ok "отказ apt: установка идёт, совет той же рабочей командой" || bad "отказ apt рвёт установку или совет негоден: $out"
extract шаг_2 >> "$tmp/check.sh"
out=$(draw_run PNG MSVG 0 шаг_2); grep -q '^+' <<<"$out" && ok "--resume: шаг 2 пропущен, кодер всё равно ставится" || bad "--resume: кодер не приедет: $out"

# ── Д-11: шаг 12 сам ставит iproute2, если нет ss ──
run12() { # $1 = код «command -v ss»; печатает команды, которые шаг велел исполнить
  FAKE_SS_RC=$1 bash -c "
    . '$tmp/lib.sh'
    command() { if [ \"\$1\" = -v ] && [ \"\$2\" = ss ]; then return \$FAKE_SS_RC; fi; builtin command \"\$@\"; }
    заголовок() { :; }; скажи() { :; }; выдать_sudoers() { :; }; свои_юниты() { echo unit; }
    python3() { echo id; }; стоп() { echo \"СТОП: \$2\"; exit 1; }
    делай() { echo \"+ \$1\"; }
    APT_UPDATE=apt-update; DRY=1; AGENT_USER=agent; HARNESS_SRC=/x; SCRIPT_DIR=/x
    DONE_LIST=(); MANUAL_LIST=(); FAILED_LIST=()
    шаг_12" 2>&1
}
out=$(run12 1)
grep -q 'apt_поставить iproute2' <<<"$out" && ok "шаг 12 без ss ставит iproute2" || bad "шаг 12 без ss не ставит iproute2: $out"
out=$(run12 0)
grep -q 'iproute2' <<<"$out" && bad "шаг 12 с ss ставит лишнее" || ok "шаг 12 с ss ничего не ставит"
grep -q 'apt_поставить' <(extract шаг_2 | sed -n 1,20p; grep -m1 'apt_поставить git' "$src") && ok "шаг 2 ставит той же функцией" || bad "шаг 2 ставит не той функцией"

# ── версия пишется в формате update.py ──
repo="$tmp/repo"; mkdir -p "$repo"
git -C "$repo" init -q && git -C "$repo" -c user.email=a@b -c user.name=n commit -q --allow-empty -m x
head=$(git -C "$repo" rev-parse HEAD)
vf="$tmp/state/версия-харнеса"; mkdir -p "$tmp/state"
AS_AGENT= bash -c ". '$tmp/lib.sh'; скажи() { :; }; записать_версию_пакета agent '$repo' '$vf'" >/dev/null 2>&1
got=$(python3 -c "import json,sys; print(json.load(open(sys.argv[1], encoding='utf-8')).get('коммит',''))" "$vf" 2>/dev/null)
[ -n "$got" ] && [ "$got" = "$head" ] && ok "версия записана: коммит пакета" || bad "версия не записана или чужая ($got)"
upd="$here/scripts/update.py"
if [ -f "$upd" ]; then
  v=$(HARNESS_VERSION_FILE="$vf" python3 "$upd" --версия 2>&1)
  grep -q "$head" <<<"$v" && ok "update.py --версия видит записанное" || bad "update.py --версия не видит: $v"
fi
# ── Д-14: шаг 7-а пишет версию той копии, что осталась у агента ──
# Клон /root старше копии агента: положить_пакет копию не трогает (Д-12), и запись
# версии обязана назвать коммит копии, а не клона. Шаг 7-а идёт как есть до записи
# версии; /home/user/starter подменён каталогом пробы, root не нужен.
body7=$(extract шаг_7а)
[ -n "$body7" ] || { echo "FAIL: функция шаг_7а не найдена в установщике"; exit 1; }
printf '%s\n' "$body7" > "$tmp/step7.sh"
rm -rf "$tmp/s" "$tmp/starter"; mkdir -p "$tmp/s" "$tmp/starter" "$tmp/unified" "$tmp/state7/panel-state"
g "$tmp/s" init -q; echo 1 > "$tmp/s/f"; g "$tmp/s" add -A; g "$tmp/s" commit -qm 1
cp -a "$tmp/s" "$tmp/starter/STARTER-PACKAGE"; echo 2 > "$tmp/starter/STARTER-PACKAGE/f"
g "$tmp/starter/STARTER-PACKAGE" commit -qam 2
copy_head=$(git -C "$tmp/starter/STARTER-PACKAGE" rev-parse HEAD)
clone_head=$(git -C "$tmp/s" rev-parse HEAD)
vf7="$tmp/state7/panel-state/версия-харнеса"
out=$(AS_AGENT= bash -c "
  . '$tmp/lib.sh'; . '$tmp/step7.sh'
  заголовок() { :; }; скажи() { :; }; проверка() { :; }
  делай() {
    local c=\${1//\/home\/agent\/starter/$tmp/starter}
    case \$c in *harness.conf*) exit 0 ;; chown*) return 0 ;; esac
    eval \"\$c\"
  }
  AGENT_USER=agent; SCRIPT_DIR='$tmp/s'; STATE_DIR='$tmp/state7'; UNIFIED_SRC='$tmp/unified'
  шаг_7а" 2>&1)
[ "$(cat "$tmp/starter/STARTER-PACKAGE/f")" = 2 ] && [ ! -e "$vf7.tmp" ] \
  && ok "условие Д-14: копия агента новее клона и не тронута" || bad "условие Д-14 не создано: $out"
got=$(python3 -c "import json,sys; print(json.load(open(sys.argv[1], encoding='utf-8')).get('коммит',''))" "$vf7" 2>/dev/null)
[ -n "$got" ] && [ "$got" = "$copy_head" ] \
  && ok "Д-14: записана версия копии агента" \
  || bad "Д-14: записана не версия копии агента (записано ${got:-—}, копия $copy_head, клон $clone_head)"

[ "$fail" = 0 ] && echo "ИТОГ: зелёный" || echo "ИТОГ: КРАСНЫЙ"
exit $fail
