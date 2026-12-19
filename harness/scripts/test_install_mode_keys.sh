#!/usr/bin/env bash
# Проба: установщик ставит режим харнеса последним шагом и не плодит второй источник имени.
#
# Спека режимов §2а, §2е, §4 п. 7–8, §6.4 (флаги F5, F7, F8 контракта). Установщик
# (USTANOVIT.sh) живёт только в пакете; проба — в проекте, установщик находит, как
# test_installer_resume_seal.sh: USTANOVIT_UNDER_TEST, иначе config.katalog_paketa().
#
# Правила суда (F7, F8):
#   * строка шагов — строка вывода `--dry-run`, начинающаяся «  + » (её печатает `делай`);
#     заголовок — «==== … ====». Прочие строки (проверки, сводки, ОС, пояс) не сравниваются;
#   * эталон — установщик пакета коммита fcf41041 (`git show`), гоняется на ТОМ ЖЕ стенде
#     с тем же install.conf в одном прогоне: машинозависимые строки совпадают сами;
#     маска — путь стенда → <СТЕНД>; сверх неё — метка времени раскладки и номер процесса
#     во временном имени: они разные и в двух прогонах одного установщика.
#
# Случаи:
#   Э  без HARNESS_MODE — строки = эталон плюс блок последнего шага (заголовок и «режим: обычный»);
#   Л  HARNESS_MODE=экономный — docker ставится, ПОСЛЕДНЯЯ строка шагов — harness-mode.py экономный,
#      сверх эталона только суд имени (check-name) и последний шаг; ручного сверх эталона нет;
#   С  суд имени: нет-такого и обычный-черновик (modes.yaml стенда) — код ≠ 0, причина,
#      ни одной строки шагов после check-name, check-name — после заголовка шага 2;
#   В  --resume: режим, выбранный после установки (harness.conf), не откатывается к install.conf;
#   П  одна правда: после последнего шага (подменный harness-mode.py) konf_iz_fajla = current,
#      и после нажатия кнопки тоже;
#   О  вопрос (§6.4, F5): функция спросить_режим из текста установщика с подставным stdin
#      (pty полного прогона невозможен: без --dry-run нужен root, в --dry-run без конфига
#      вопросов нет); --dry-run без конфига — строка демо-значений несёт «режим: обычный».
#
# Ничего не ставит: только `--dry-run` со стендовым HARNESS_INSTALL_CONF под `env -i`, без root.
# Дверь мутаций: USTANOVIT_UNDER_TEST — установщик, который судит проба.
set -u
here=$(cd "$(dirname "$0")/.." && pwd)
if [ -f "$here/../USTANOVIT.sh" ]; then
  pkg=$(cd "$here/.." && pwd)        # проба в пакете: harness/scripts
else
  pkg=$(python3 -c "import sys; sys.path.insert(0, sys.argv[1]); import config; print(config.katalog_paketa())" "$here/scripts/lib" 2>/dev/null)
fi
src=${USTANOVIT_UNDER_TEST:-$pkg/USTANOVIT.sh}
[ -f "$src" ] || { echo "FAIL: установщик $src не найден — судить нечего"; exit 1; }
ETALON_COMMIT=8a0f56a9
fail=0; total=0
ok()  { total=$((total + 1)); echo "ok:   $1"; }
bad() { total=$((total + 1)); echo "FAIL: $1"; fail=$((fail + 1)); }
broken() { echo "FAIL: $1 (проба сломана)"; echo "итого случаев $total, неудач $((fail + 1))"; exit 1; }
t=$(mktemp -d "${TMPDIR:-/tmp}/harness-mode-install-XXXXXX"); trap 'rm -rf "$t"' EXIT
user=$(id -un)

# ── стенд: пакет-ферма ссылок, свой modes.yaml (обычный — черновик), свои штампы ──
mkdir -p "$t/pkg/harness/config" "$t/stamps" "$t/etc/secrets" "$t/etc0" "$t/proj" "$t/stub"
for e in "$pkg/harness"/* "$pkg/harness"/.[!.]*; do
  [ -e "$e" ] || continue
  [ "$(basename "$e")" = config ] || ln -s "$e" "$t/pkg/harness/$(basename "$e")"
done
for e in "$pkg/harness/config"/* "$pkg/harness/config"/.[!.]*; do
  [ -e "$e" ] || continue
  [ "$(basename "$e")" = modes.yaml ] || ln -s "$e" "$t/pkg/harness/config/$(basename "$e")"
done
for u in "$pkg/UNIFIED" "$pkg/sluzhebnoe/UNIFIED"; do
  [ -d "$u" ] && { ln -s "$u" "$t/pkg/UNIFIED"; break; }
done
[ -e "$t/pkg/UNIFIED" ] || broken "UNIFIED рядом с пакетом $pkg не найден"
ln -s "$t/pkg/harness/scripts" "$t/proj/scripts"
# Обычный — черновик ТОЛЬКО на стенде: правка текстом по якорю, счёт режимов до и после.
python3 - "$pkg/harness/config/modes.yaml" "$t/pkg/harness/config/modes.yaml" <<'PY' || broken "modes.yaml стенда не собран"
import sys, yaml
text = open(sys.argv[1], encoding="utf-8").read()
before = yaml.safe_load(text)["режимы"]
if (before.get("обычный") or {}).get("статус") != "черновик":
    anchor = "\n  обычный:\n"
    assert text.count(anchor) == 1, "якорь «  обычный:» не найден"
    text = text.replace(anchor, anchor + "    статус: черновик\n")
after = yaml.safe_load(text)["режимы"]
assert sorted(after) == sorted(before) and after["обычный"]["статус"] == "черновик", "режимы стенда не те"
open(sys.argv[2], "w", encoding="utf-8").write(text)
PY
git -C "$pkg" show "$ETALON_COMMIT:USTANOVIT.sh" > "$t/etalon.sh" 2>/dev/null && [ -s "$t/etalon.sh" ] \
  || broken "эталон $ETALON_COMMIT:USTANOVIT.sh в $pkg не прочитан"

conf() { # $1 — каталог корня стенда, $2 — строка HARNESS_MODE (может быть пустой)
  {
    printf 'PROJECT_NAME="stendproj"\nPROJECT_DIR="%s"\nSECRETS_DIR="%s"\n' "$t/proj" "$t/etc/secrets"
    printf 'TG_CHAT_ID="100000001"\nTG_TOKEN_FILE="%s"\nAGENT_USER="%s"\nOWNER_TZ="Etc/UTC"\n' "$t/etc/secrets/stend-tok" "$user"
    [ -z "$2" ] || printf '%s\n' "$2"
  } > "$1/install.conf"
}
put() { # $1 — исходник установщика → $t/pkg/USTANOVIT.sh со штампами стенда
  sed "s|^STAMP_DIR=/var/lib/harness/install-steps\$|STAMP_DIR=$t/stamps|" "$1" > "$t/pkg/USTANOVIT.sh"
  [ "$(grep -c "^STAMP_DIR=$t/stamps\$" "$t/pkg/USTANOVIT.sh")" = 1 ] \
    || broken "строка STAMP_DIR в $1 не найдена — штампы стенда не подставить"
}
dry() { # $1 — исходник, $2 — вывод, $3 — каталог install.conf, дальше флаги → код в rc
  put "$1"
  (cd / && env -i PATH=/usr/local/bin:/usr/bin:/bin HOME="$HOME" LANG=C.UTF-8 \
    HARNESS_INSTALL_CONF="$3/install.conf" timeout 600 bash "$t/pkg/USTANOVIT.sh" --dry-run "${@:4}" > "$2" 2>&1)
  rc=$?
}
# Судья: строки вывода → ok:/FAIL:; разбор и сравнение — одно место.
JUDGE=$(cat <<'PY'
import difflib, re, sys
STEP, HEAD = re.compile(r"^  \+ "), re.compile(r"^=+ .* =+$")
mode, stand, user = sys.argv[1], sys.argv[2], sys.argv[3]
args = sys.argv[4:]
# Сверх пути стенда маскируется только то, что меняется от прогона к прогону на одной
# машине: метка времени раскладки и номер процесса во временном имени (замер 01.12).
RUN_STAMP, RUN_PID = re.compile(r"\b\d{8}-\d{6}\b"), re.compile(r"(/tmp/[\w.-]+\.)\d+\b")
def mask(line):
    line = line.rstrip("\n").replace(stand, "<СТЕНД>").replace("tg_bot_token", "<файл-токена>")
    return RUN_PID.sub(r"\1<PID>", RUN_STAMP.sub("<ВРЕМЯ>", line))
def load(path):
    with open(path, encoding="utf-8", errors="replace") as fh:
        return [mask(l) for l in fh]
def seq(lines): return [l for l in lines if STEP.match(l) or HEAD.match(l)]
def steps(lines): return [l for l in lines if STEP.match(l)]
def say(good, text): print(("ok: " if good else "FAIL: ") + text)
def first(lines, rx, start=0):
    return next((i for i in range(start, len(lines)) if re.search(rx, lines[i])), None)
def block(lines, title):
    i = first(lines, r"^=+ " + title)
    if i is None: return []
    j = first(lines, r"^=+ .* =+$", i + 1)
    return lines[i:j]
def inserted(ref, got):
    """→ (правки, кроме вставок; [(индекс в got, строка)] вставленных)."""
    ops = difflib.SequenceMatcher(None, ref, got, autojunk=False).get_opcodes()
    other = [(op, ref[i1:i2][:2], got[j1:j2][:2]) for op, i1, i2, j1, j2 in ops if op not in ("equal", "insert")]
    ins = [(j, got[j]) for op, i1, i2, j1, j2 in ops if op == "insert" for j in range(j1, j2)]
    return other, ins
LAST = re.compile(r"^  \+ sudo -u " + re.escape(user)
                  + r" python3 '?<СТЕНД>/proj/scripts/harness-mode\.py'? '?(\S+?)'?$")
CHECK = lambda name: r"harness_modes\.py'? check-name '?" + re.escape(name) + r"\b"

if mode == "etalon":
    ref, got = load(args[0]), load(args[1])
    rs, gs = seq(ref), seq(got)
    say(len(steps(ref)) >= 100 and first(rs, "ОСТАЛОСЬ РУКАМИ") is not None,
        f"Э) эталон разобран: строк шагов {len(steps(ref))}, блок «ОСТАЛОСЬ РУКАМИ» есть")
    other, ins = inserted(rs, gs)
    say(not other, "Э) без HARNESS_MODE строки шагов и заголовки эталона не изменены и не убраны"
        + ("" if not other else f": {other[:3]}"))
    heads = [(j, l) for j, l in ins if HEAD.match(l)]
    extra = [l for _, l in ins if STEP.match(l)]
    at_end = len(heads) == 1 and heads[0][0] + 1 < len(gs) and "ОСТАЛОСЬ РУКАМИ" in gs[heads[0][0] + 1]
    say(at_end and not extra, "Э) сверх эталона — ровно заголовок последнего шага, в конце (перед «ОСТАЛОСЬ РУКАМИ»)"
        + ("" if at_end and not extra else f"; вставлено: {[l for _, l in ins][:4]}"))
    said = block(got, re.escape(heads[0][1].strip("= ").strip())) if len(heads) == 1 else []
    say(any(re.match(r"^\s*режим: обычный\.?\s*$", l) for l in said),
        "Э) в блоке последнего шага строка «режим: обычный»")
    say(not [l for l in steps(got) if "harness-mode.py" in l], "Э) строк шагов с harness-mode.py нет")

elif mode == "light":
    ref, got = load(args[0]), load(args[1])
    gst = steps(got)
    say(any("install-docker.sh" in l for l in gst), "Л) строка шагов с install-docker.sh есть")
    m = LAST.match(gst[-1]) if gst else None
    say(bool(m) and m.group(1) == "экономный",
        f"Л) последняя строка шагов — «  + sudo -u {user} python3 <PROJECT_DIR>/scripts/harness-mode.py экономный»"
        + ("" if m else f"; последняя: {gst[-1] if gst else 'нет строк шагов'}"))
    other, ins = inserted(seq(ref), seq(got))
    heads = [l for _, l in ins if HEAD.match(l)]
    extra = [l for _, l in ins if STEP.match(l)]
    unknown = [l for l in extra if not (LAST.match(l) or re.search(CHECK("экономный"), l))]
    lasts = [l for l in extra if LAST.match(l)]
    say(not other and len(heads) == 1 and not unknown and len(lasts) == 1,
        "Л) сверх эталона — только суд имени и последний шаг (с его заголовком)"
        + ("" if not other and len(heads) == 1 and not unknown and len(lasts) == 1
           else f"; правки {other[:2]}, заголовков {len(heads)}, лишние {unknown[:3]}, последних {len(lasts)}"))
    h2, cn = first(got, r"^=+ шаг 2 — "), first(got, CHECK("экономный"))
    say(h2 is not None and cn is not None and cn > h2,
        f"Л) суд имени (check-name экономный) — после заголовка шага 2 (строки: шаг 2 {h2}, check-name {cn})")
    hand_ref, hand_got = block(ref, "ОСТАЛОСЬ РУКАМИ"), block(got, "ОСТАЛОСЬ РУКАМИ")
    diff = [l for l in difflib.unified_diff(hand_ref, hand_got, lineterm="", n=0) if l[:1] in "+-" and l[:3] not in ("+++", "---")]
    say(bool(hand_ref) and not diff,
        "Л) «ОСТАЛОСЬ РУКАМИ» = эталону: ручного сверх входа Claude и файла токена бота нет"
        + ("" if not diff else f"; разница: {diff[:3]}"))

elif mode == "refuse":
    got, name, word = load(args[0]), args[1], args[2]
    say(any("режим" in l and name in l and word in l for l in got),
        f"С) {name}: причина «режим {name}: … {word}» сказана")
    h2, cn = first(got, r"^=+ шаг 2 — "), first(got, CHECK(name))
    say(cn is not None and h2 is not None and cn > h2,
        f"С) {name}: строка check-name есть и стоит после заголовка шага 2 (строки: шаг 2 {h2}, check-name {cn})")
    after = [l for l in steps(got[cn + 1:])] if cn is not None else ["нет check-name"]
    say(not after, f"С) {name}: после check-name ни одной строки шагов" + ("" if not after else f"; есть: {after[:2]}"))

elif mode == "resume-kept":
    got = load(args[0])
    say(not [l for l in got if "harness-mode.py экономный" in l],
        "В) --resume, harness.conf «обычный», install.conf «экономный»: строки harness-mode.py экономный нет")
    say(any("режим: обычный — выбран после установки, не трогаю" in l for l in got),
        "В) --resume: сказано «режим: обычный — выбран после установки, не трогаю»")

elif mode == "resume-first":
    got = load(args[0])
    gst = steps(got)
    m = LAST.match(gst[-1]) if gst else None
    say(bool(m) and m.group(1) == "экономный",
        "В) --resume, в harness.conf ключа нет (первая установка): последняя строка шагов — harness-mode.py экономный")

elif mode == "demo":
    got = load(args[0])
    i = first(got, r"dry-run: конфига нет")
    j = first(got, r"PROJECT_NAME=", i) if i is not None else None
    say(j is not None and "режим: обычный" in got[j],
        "О) --dry-run без конфига: строка демо-значений несёт «режим: обычный»"
        + ("" if j is not None and "режим: обычный" in got[j] else f"; строка: {got[j] if j is not None else 'нет'}"))
PY
)
judge() { # режим судьи и его доводы → ok/FAIL пробы
  local line
  while IFS= read -r line; do
    case "$line" in
      "ok: "*) ok "${line#ok: }" ;;
      "FAIL: "*) bad "${line#FAIL: }" ;;
      *) echo "  $line" ;;
    esac
  done < <(python3 -c "$JUDGE" "$1" "$t" "$user" "${@:2}" 2>&1)
}

# ── Э: без HARNESS_MODE — эталон плюс блок последнего шага ──
conf "$t/etc" ""
dry "$t/etalon.sh" "$t/ref-plain.out" "$t/etc"; [ "$rc" = 0 ] || broken "эталон без HARNESS_MODE: код $rc ($(tail -2 "$t/ref-plain.out" | tr '\n' ' '))"
dry "$src" "$t/plain.out" "$t/etc"
[ "$rc" = 0 ] && ok "Э) --dry-run без HARNESS_MODE: код 0" || bad "Э) --dry-run без HARNESS_MODE: код $rc"
judge etalon "$t/ref-plain.out" "$t/plain.out"

# ── Л: HARNESS_MODE=экономный ──
conf "$t/etc" "HARNESS_MODE=экономный"
dry "$t/etalon.sh" "$t/ref-light.out" "$t/etc"; [ "$rc" = 0 ] || broken "эталон с HARNESS_MODE=экономный: код $rc"
dry "$src" "$t/light.out" "$t/etc"
[ "$rc" = 0 ] && ok "Л) --dry-run с HARNESS_MODE=экономный: код 0" || bad "Л) --dry-run с HARNESS_MODE=экономный: код $rc"
judge light "$t/ref-light.out" "$t/light.out"

# ── С: суд имени ──
for pair in "нет-такого:нет такого" "обычный:черновик"; do
  name=${pair%%:*}; word=${pair#*:}
  conf "$t/etc" "HARNESS_MODE=$name"
  dry "$src" "$t/refuse.out" "$t/etc"
  [ "$rc" != 0 ] && ok "С) HARNESS_MODE=$name: код $rc ≠ 0" || bad "С) HARNESS_MODE=$name: код 0 — имя не судится"
  judge refuse "$t/refuse.out" "$name" "$word"
done

# ── В: --resume не откатывает кнопку ──
conf "$t/etc" "HARNESS_MODE=экономный"
printf 'AGENT_DEAD_MIN=15\nHARNESS_MODE="обычный"\n' > "$t/etc/harness.conf"
dry "$src" "$t/resume-kept.out" "$t/etc" --resume
judge resume-kept "$t/resume-kept.out"
printf 'AGENT_DEAD_MIN=15\n' > "$t/etc/harness.conf"
dry "$src" "$t/resume-first.out" "$t/etc" --resume
judge resume-first "$t/resume-first.out"

# ── П: одна правда после установки — шелл и питон видят один режим ──
# Подменный harness-mode.py пишет ключ так, как настоящий: в harness.conf корня.
cat > "$t/stub/harness-mode.py" <<'PY'
import re, sys
path, mode = sys.argv[1], sys.argv[2]
text = open(path, encoding="utf-8").read()
text = re.sub(r"(?m)^HARNESS_MODE=.*\n", "", text) + f'HARNESS_MODE="{mode}"\n'
open(path, "w", encoding="utf-8").write(text)
PY
last=$(grep '^  + ' "$t/light.out" | tail -1)
applied_re="/scripts/harness-mode\.py'? '?([^ ']+)'?\$"
applied=""; [[ $last =~ $applied_re ]] && applied=${BASH_REMATCH[1]}
one_truth() { # $1 — подпись; судит konf_iz_fajla HARNESS_MODE = harness_modes.py current
  local shell_mode py_mode
  shell_mode=$(env -i PATH=/usr/bin:/bin HARNESS_INSTALL_CONF="$t/etc/install.conf" HARNESS_CONF="$t/etc/harness.conf" \
    bash -c '. "$1/scripts/lib/config.sh"; konf_iz_fajla HARNESS_MODE' _ "$here" 2>&1)
  py_mode=$(env -i PATH=/usr/bin:/bin HARNESS_INSTALL_CONF="$t/etc/install.conf" HARNESS_CONF="$t/etc/harness.conf" \
    python3 "$here/scripts/lib/harness_modes.py" current 2>&1 | tail -1)
  [ -n "$shell_mode" ] && [ "$shell_mode" = "$py_mode" ] && [ "$py_mode" = "$2" ] \
    && ok "П) $1: konf_iz_fajla HARNESS_MODE = harness_modes.py current = $2" \
    || bad "П) $1: konf_iz_fajla «$shell_mode», current «$py_mode», ждали «$2»"
}
if [ -n "$applied" ]; then
  printf 'AGENT_DEAD_MIN=15\n' > "$t/etc/harness.conf"
  python3 "$t/stub/harness-mode.py" "$t/etc/harness.conf" "$applied"
  one_truth "после последнего шага установки ($applied)" экономный
  python3 "$t/stub/harness-mode.py" "$t/etc/harness.conf" обычный
  one_truth "после кнопки «обычный» (install.conf по-прежнему «экономный»)" обычный
else
  bad "П) последний шаг не применяет режим (последняя строка шагов: ${last:-нет}) — одну правду судить не на чем"
fi

# ── О: вопрос установщика — функция из текста с подставным stdin ──
cut_at=$(grep -n '^шаг_0$' "$t/pkg/USTANOVIT.sh" | head -1 | cut -d: -f1)
[ -n "$cut_at" ] || broken "главная последовательность установщика (строка «шаг_0») не найдена"
put "$src"; head -n $((cut_at - 1)) "$t/pkg/USTANOVIT.sh" > "$t/pkg/lib.sh"
cat > "$t/ask.sh" <<'RUN'
# $1 — тело установщика без главной последовательности, $2 — файл подсказок read
lib=$1; prompts=$2
set -- --dry-run
. "$lib"
set +eEu; trap - ERR EXIT
DRY=0
declare -F спросить_режим >/dev/null || { echo "НЕТ ФУНКЦИИ спросить_режим"; exit 3; }
read() { printf '%s\n' "$*" >> "$prompts"; builtin read "$@"; }
HARNESS_MODE=""
спросить_режим
echo "ИТОГ_РЕЖИМ=[$HARNESS_MODE]"
RUN
ask() { # $1 — подставной stdin → asked (вывод) и prompts_n (вызовов read)
  : > "$t/prompts"
  asked=$(printf '%b' "$1" | (cd / && env -i PATH=/usr/local/bin:/usr/bin:/bin HOME="$HOME" LANG=C.UTF-8 \
    HARNESS_INSTALL_CONF="$t/etc/install.conf" timeout 30 bash "$t/ask.sh" "$t/pkg/lib.sh" "$t/prompts" 2>&1))
  prompts_n=$(wc -l < "$t/prompts" 2>/dev/null || echo 0)
}
conf "$t/etc" ""
ask '\n'
case "$asked" in
  *"ИТОГ_РЕЖИМ=[обычный]"*|*"ИТОГ_РЕЖИМ=[]"*) ok "О) ввод «» → обычный" ;;
  *) bad "О) ввод «» → ждали обычный: $(tail -1 <<<"$asked")" ;;
esac
hint="$asked
$(cat "$t/prompts" 2>/dev/null)"
case "$hint" in
  *"Pro → экономный"*) ok "О) подсказка вопроса содержит «Pro → экономный»" ;;
  *) bad "О) в подсказке вопроса нет «Pro → экономный»" ;;
esac
ask 'экономный\n'
case "$asked" in
  *"ИТОГ_РЕЖИМ=[экономный]"*) ok "О) ввод «экономный» → экономный" ;;
  *) bad "О) ввод «экономный» → $(tail -1 <<<"$asked")" ;;
esac
ask 'нет-такого\nэкономный\n'
case "$asked" in
  *"ИТОГ_РЕЖИМ=[экономный]"*) [ "$prompts_n" -ge 2 ] \
      && ok "О) ввод «нет-такого» — вопрос повторён (read $prompts_n раз), затем экономный" \
      || bad "О) ввод «нет-такого»: вопрос не повторён (read $prompts_n раз)" ;;
  *) bad "О) ввод «нет-такого», затем «экономный» → $(tail -1 <<<"$asked")" ;;
esac
dry "$src" "$t/demo.out" "$t/etc0"
judge demo "$t/demo.out"

echo "итого случаев $total, неудач $fail"
[ "$fail" = 0 ]
