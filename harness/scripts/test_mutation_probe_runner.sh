#!/usr/bin/env bash
#
# test_mutation_probe_runner.sh — проба части 1 переноса тяжёлых прогонов на второй
# сервер: mutation-probe.sh отдаёт свой прогон клиенту runner (`remote-run.py мутации`),
# когда «мутации» в RUNNER_KINDS и REMOTE_RUNNER задан, и разбирает коды клиента
# 0 / 10 / 11.
#
# Клиент подменный (дверь MUTPROBE_REMOTE_CLIENT): пишет свои доводы в журнал вызовов
# и кладёт в --итог-в то, что кладёт настоящий runner-run (ступени.jsonl и
# вывод-<имя>.log). Прибор настоящий; паспорт, LOG_DIR, TMPDIR — свои во временном
# каталоге. Таблицы — дерева (HARNESS_INVARIANTS не задан: стенд с чужими таблицами
# на runner не уезжает), а отбор `--механизм` назван несуществующим файлом: местный
# путь тогда дёшев и узнаётся по строке «записей для механизма нет».
# Дверь для мутаций: MUTATION_PROBE_UNDER_TEST.
set -uo pipefail
export LC_ALL=C.UTF-8

HERE="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")" && pwd)"
PROBE="${MUTATION_PROBE_UNDER_TEST:-$HERE/mutation-probe.sh}"
[ -f "$PROBE" ] || { echo "ПРОБА КРАСНАЯ: механизма нет ($PROBE)"; exit 1; }
TREE="$(cd "$(dirname "$PROBE")/.." && pwd)"

MARK="mprun-$$-$RANDOM"
T="$(mktemp -d "/tmp/$MARK.XXXX")"
trap 'rm -rf "$T"' EXIT
mkdir -p "$T/tmp" "$T/home"
: > "$T/install.conf"
NOMECH="scripts/no-such-mechanism-$MARK.sh"
LOCAL_LINE="записей для механизма нет: $NOMECH"

# Подменный клиент: режим — FAKE_MODE (ok | down | limit | nostep), журнал — FAKE_CALLS.
cat > "$T/fake-remote-run.py" <<'FAKE'
import json, os, pathlib, sys
argv = sys.argv[1:]
with open(os.environ["FAKE_CALLS"], "a", encoding="utf-8") as fh:
    fh.write(json.dumps(argv, ensure_ascii=False) + "\n")
mode = os.environ.get("FAKE_MODE", "ok")
if mode == "down":
    print("runner недоступен: подменный клиент закрыт — прогон локально", file=sys.stderr)
    sys.exit(10)
def arg(name):
    return argv[argv.index(name) + 1] if name in argv else ""
stages = json.loads(arg("--ступени") or "[]")
out = pathlib.Path(arg("--итог-в"))
out.mkdir(parents=True, exist_ok=True)
name = stages[0]["имя"] if stages and isinstance(stages[0], dict) else "пробы"
# Кэш коробки едет в итог (runner-collect, BOX_JOURNALS): строка зелёной мутации.
if mode in ("ok", "limit"):
    (out / "mutations-cache.tsv").write_text(f"ключ-коробки-{mode}\t1796400000\tудалённая-1\t\n",
                                             encoding="utf-8")
if mode == "limit":
    (out / f"вывод-{name}.log").write_text("  ок    мутация поймана: удалённая-1\n", encoding="utf-8")
    print(json.dumps({"машина": "runner", "исход": "предел", "ступени": [], "причина": "не дошли"},
                     ensure_ascii=False))
    sys.exit(11)
steps = [] if mode == "nostep" else [{"имя": name, "код": 1, "секунд": 3.0}]
(out / "ступени.jsonl").write_text("".join(json.dumps(s, ensure_ascii=False) + "\n" for s in steps),
                                   encoding="utf-8")
if mode != "nostep":
    (out / f"вывод-{name}.log").write_text(
        "  ок    мутация поймана: удалённая-1\n"
        "  ПЛОХО дыра: удалённая-2\n"
        "2026-12-03 03:00:00  === мутационная проба: покраснели как надо 7, дыр 1, из кэша 0 ===\n",
        encoding="utf-8")
(out / "итог.json").write_text(json.dumps({"исход": "готов", "ступени": steps}, ensure_ascii=False),
                               encoding="utf-8")
print(json.dumps({"машина": "runner", "исход": "готов", "ступени": steps}, ensure_ascii=False))
sys.exit(0)
FAKE

total=0; failed=0
check() {  # $1 = имя случая, $2 = 0/1 (1 — выполнено), $3 = подробность при неудаче
    total=$((total + 1))
    if [ "$2" = 1 ]; then printf '  ок    %s\n' "$1"
    else printf '  ПЛОХО %s: %s\n' "$1" "$3"; failed=$((failed + 1)); fi
}
has() { grep -qF -- "$1" "$2" 2>/dev/null && echo 1 || echo 0; }
hasnt() { grep -qF -- "$1" "$2" 2>/dev/null && echo 0 || echo 1; }
calls() { local n; n=$(grep -c . "$1/calls" 2>/dev/null); echo "${n:-0}"; }
tail_of() { tail -5 "$1" 2>/dev/null | tr '\n' '|'; }

# Прогон прибора: $1 = каталог случая, $2 = RUNNER_KINDS, $3 = REMOTE_RUNNER, дальше
# KEY=VAL окружения, затем «--» и доводы прибора. Окружение старше файла паспорта,
# поэтому живые ключи runner и двери таблиц сняты.
run_case() {
    local dir="$1" kinds="$2" remote="$3"; shift 3
    local -a extra=() args=()
    while [ $# -gt 0 ] && [ "$1" != "--" ]; do extra+=("$1"); shift; done
    [ "${1:-}" = "--" ] && shift
    args=("$@")
    mkdir -p "$dir/log"; : > "$dir/calls"
    printf 'REMOTE_RUNNER="%s"\nRUNNER_KINDS="%s"\n' "$remote" "$kinds" > "$dir/harness.conf"
    env -u RUNNER_KINDS -u REMOTE_RUNNER -u MUTPROBE_REMOTE_TRIED -u HARNESS_INVARIANTS \
        -u HARNESS_PROBE_MUTATIONS -u HARNESS_MUTPROBE_DEPTH -u HARNESS_MUTPROBE_SELFTEST_INNER \
        -u MUTATION_DEADLINE_TS -u MECH_FILTER -u MUT_ONLY_LINES -u MUTATION_REMOTE_CEILING_S \
        HARNESS_HOME="$T/home" HARNESS_INSTALL_CONF="$T/install.conf" HARNESS_CONF="$dir/harness.conf" \
        LOG_DIR="$dir/log" TMPDIR="$T/tmp" HARNESS_IN_CHECKS_SLICE=1 MUT_CACHE_DAYS=0 \
        HARNESS_CHECKS_SLICE_CGROUP_FILE="$T/no-cgroup" QUEUE_CALLS="$dir/queue" \
        MUTPROBE_REMOTE_CLIENT="$T/fake-remote-run.py" FAKE_CALLS="$dir/calls" "${extra[@]}" \
        timeout 120 bash "${CASE_PROBE:-$PROBE}" "${args[@]}" > "$dir/out" 2>&1 < /dev/null
    RC=$?
}

# Разбор доводов первого вызова клиента: печатает «вид|дерево|итог-в задан|ступеней|имя|потолок|команда».
first_call() {
    python3 - "$1/calls" <<'PY'
import json, sys
try:
    argv = json.loads(open(sys.argv[1], encoding="utf-8").readline())
except (OSError, ValueError):
    print("нет вызова"); sys.exit()
def arg(n):
    return argv[argv.index(n) + 1] if n in argv else ""
try:
    stages = json.loads(arg("--ступени") or "null")
except ValueError:
    stages = None
st = stages[0] if isinstance(stages, list) and stages and isinstance(stages[0], dict) else {}
print("|".join([argv[0] if argv else "", arg("--дерево"), "да" if arg("--итог-в") else "нет",
                str(len(stages) if isinstance(stages, list) else -1), str(st.get("имя")),
                str(st.get("потолок_с")), json.dumps(st.get("команда"), ensure_ascii=False)]))
PY
}

# ── (а) вид включён, клиент вернул 0 ────────────────────────────────────────
A="$T/a"
mkdir -p "$A/log"; printf 'старый-ключ\t1796400000\tместная\t\n' > "$A/log/mutations-cache.tsv"
run_case "$A" "мутации пробы" "runner@example.invalid" FAKE_MODE=ok -- --механизм "$NOMECH"
IFS='|' read -r kind tree outset nstages sname ceil cmd <<< "$(first_call "$A")"
check "а БОЛЬНОЙ: клиент позван ровно раз, видом «мутации»" \
      "$([ "$(calls "$A")" = 1 ] && [ "$kind" = мутации ] && echo 1 || echo 0)" \
      "вызовов $(calls "$A"), вид «$kind», хвост: $(tail_of "$A/out")"
check "а --дерево — дерево прибора, --итог-в задан" \
      "$([ "$tree" = "$TREE" ] && [ "$outset" = да ] && echo 1 || echo 0)" "дерево «$tree», итог-в: $outset"
check "а ступень одна, имя «пробы» (runner-run гонит её команду как есть)" \
      "$([ "$nstages" = 1 ] && [ "$sname" = пробы ] && echo 1 || echo 0)" "ступеней $nstages, имя «$sname»"
check "а команда ступени: mutation-probe.sh с доводами, метка среза и метка «runner уже пробован»" \
      "$(printf '%s' "$cmd" | python3 -c '
import json, sys
c = json.load(sys.stdin) or []
ok = ("scripts/mutation-probe.sh" in c and "--механизм" in c and sys.argv[1] in c
      and "HARNESS_IN_CHECKS_SLICE=1" in c and "MUTPROBE_REMOTE_TRIED=1" in c
      and not any(str(w).startswith(sys.argv[2]) for w in c))
print(1 if ok else 0)' "$NOMECH" "$TREE" 2>/dev/null || echo 0)" "команда $cmd"
check "а потолок ступени — целое 1…86400" \
      "$([[ "$ceil" =~ ^[0-9]+$ ]] && [ "$ceil" -ge 1 ] && [ "$ceil" -le 86400 ] && echo 1 || echo 0)" "потолок «$ceil»"
check "а БОЛЬНОЙ: локальный прогон НЕ шёл" "$(hasnt "$LOCAL_LINE" "$A/out")" "хвост: $(tail_of "$A/out")"
check "а БОЛЬНОЙ: вывод runner в выводе прибора (итог для демона и приёмки)" \
      "$(has '=== мутационная проба: покраснели как надо 7, дыр 1, из кэша 0 ===' "$A/out")" "хвост: $(tail_of "$A/out")"
check "а итог runner дописан в свой мутации.log" \
      "$(has '=== мутационная проба: покраснели как надо 7, дыр 1, из кэша 0 ===' "$A/log/мутации.log")" \
      "журнал: $(tail_of "$A/log/мутации.log")"
# Без этого кэш, набранный на runner, пропадал с итогом: второй заход той же задачи
# снова гонял всё («из кэша 0», заходы 05.12 00:21 и 01:49).
check "а БОЛЬНОЙ: кэш коробки дописан в местный кэш, старые строки целы" \
      "$([ "$(has 'ключ-коробки-ok' "$A/log/mutations-cache.tsv")" = 1 ] \
         && [ "$(has 'старый-ключ' "$A/log/mutations-cache.tsv")" = 1 ] && echo 1 || echo 0)" \
      "кэш: $(tail_of "$A/log/mutations-cache.tsv")"
check "а код прибора — код ступени runner (1)" "$([ "$RC" = 1 ] && echo 1 || echo 0)" "код $RC"
check "а строка «на runner» видна" "$(has 'на runner' "$A/out")" "хвост: $(tail_of "$A/out")"

# Срок мягкой остановки уходит в потолок: не дольше срока плюс предел запуска и минута запаса.
A3="$T/a3"
now=$(date +%s)
run_case "$A3" "мутации" "runner@example.invalid" FAKE_MODE=ok MUTATION_DEADLINE_TS=$((now + 600)) \
    MUTATION_RUN_TIMEOUT_S=180 -- --механизм "$NOMECH"
IFS='|' read -r _ _ _ _ _ ceil3 _ <<< "$(first_call "$A3")"
check "а потолок при сроке через 600 с — от 600 до 600+180+60+30" \
      "$([[ "$ceil3" =~ ^[0-9]+$ ]] && [ "$ceil3" -ge 590 ] && [ "$ceil3" -le 870 ] && echo 1 || echo 0)" \
      "потолок «$ceil3», вызовов $(calls "$A3")"

# ── (б) код 10 — локальный путь со строкой о падении ───────────────────────
B="$T/b"
run_case "$B" "мутации пробы" "runner@example.invalid" FAKE_MODE=down -- --механизм "$NOMECH"
check "б клиент позван" "$([ "$(calls "$B")" = 1 ] && echo 1 || echo 0)" "вызовов $(calls "$B")"
check "б БОЛЬНОЙ: локальный путь пройден" "$(has "$LOCAL_LINE" "$B/out")" "код $RC, хвост: $(tail_of "$B/out")"
check "б БОЛЬНОЙ: строка о падении видна" "$(has 'runner недоступен' "$B/out")" "хвост: $(tail_of "$B/out")"
check "б код — местного пути (2, пустой отбор)" "$([ "$RC" = 2 ] && echo 1 || echo 0)" "код $RC"

# ── (в) код 11 — предел, без локального перегона ───────────────────────────
C="$T/c"
run_case "$C" "мутации пробы" "runner@example.invalid" FAKE_MODE=limit -- --механизм "$NOMECH"
check "в клиент позван" "$([ "$(calls "$C")" = 1 ] && echo 1 || echo 0)" "вызовов $(calls "$C")"
check "в БОЛЬНОЙ: локально НЕ перегнано" "$(hasnt "$LOCAL_LINE" "$C/out")" "хвост: $(tail_of "$C/out")"
check "в БОЛЬНОЙ: исход «предел» назван" "$(has 'предел' "$C/out")" "хвост: $(tail_of "$C/out")"
check "в вывод runner до предела показан" "$(has 'удалённая-1' "$C/out")" "хвост: $(tail_of "$C/out")"
check "в кэш коробки до предела дописан в местный" "$(has 'ключ-коробки-limit' "$C/log/mutations-cache.tsv")" \
      "кэш: $(tail_of "$C/log/mutations-cache.tsv")"
check "в код 124 (демон судит его как упор в предел)" "$([ "$RC" = 124 ] && echo 1 || echo 0)" "код $RC"

# ── (г) вид выключен — клиент не зовётся ────────────────────────────────────
G="$T/g"
run_case "$G" "пробы" "runner@example.invalid" FAKE_MODE=ok -- --механизм "$NOMECH"
check "г БОЛЬНОЙ: без «мутации» в RUNNER_KINDS клиент не позван" "$([ "$(calls "$G")" = 0 ] && echo 1 || echo 0)" \
      "вызовов $(calls "$G")"
check "г прежний путь: локальный отбор, код 2, без строки «на runner»" \
      "$([ "$(has "$LOCAL_LINE" "$G/out")" = 1 ] && [ "$RC" = 2 ] && [ "$(hasnt 'на runner' "$G/out")" = 1 ] && echo 1 || echo 0)" \
      "код $RC, хвост: $(tail_of "$G/out")"
G2="$T/g2"
run_case "$G2" "мутации пробы" "" FAKE_MODE=ok -- --механизм "$NOMECH"
check "г REMOTE_RUNNER пуст — клиент не позван" "$([ "$(calls "$G2")" = 0 ] && echo 1 || echo 0)" "вызовов $(calls "$G2")"

# ── (д) прочие случаи без клиента ───────────────────────────────────────────
D="$T/d"
mkdir -p "$D"; printf 'инварианты: []\n' > "$D/таблица.yaml"
run_case "$D" "мутации" "runner@example.invalid" FAKE_MODE=ok HARNESS_INVARIANTS="$D/таблица.yaml" \
    -- --механизм "$NOMECH"
check "д таблицы стенда (HARNESS_INVARIANTS) — клиент не позван: чужие пути на runner не уедут" \
      "$([ "$(calls "$D")" = 0 ] && echo 1 || echo 0)" "вызовов $(calls "$D")"
E="$T/e"
run_case "$E" "мутации" "runner@example.invalid" FAKE_MODE=ok MUTPROBE_REMOTE_TRIED=1 -- --механизм "$NOMECH"
check "д МЕТКА MUTPROBE_REMOTE_TRIED=1 (повтор в срезе после падения, коробка) — клиент не позван" \
      "$([ "$(calls "$E")" = 0 ] && [ "$(has "$LOCAL_LINE" "$E/out")" = 1 ] && echo 1 || echo 0)" \
      "вызовов $(calls "$E"), хвост: $(tail_of "$E/out")"
S="$T/s"
run_case "$S" "мутации" "runner@example.invalid" FAKE_MODE=ok -- --сверить-тексты
check "д --сверить-тексты дёшев — клиент не позван" "$([ "$(calls "$S")" = 0 ] && echo 1 || echo 0)" "вызовов $(calls "$S")"

# ── (е) код 0, но ступени нет — итог неполный, локальный путь ──────────────
N="$T/n"
run_case "$N" "мутации" "runner@example.invalid" FAKE_MODE=nostep -- --механизм "$NOMECH"
check "е БОЛЬНОЙ: «готов» без ступени — не зелёный, локальный путь" "$(has "$LOCAL_LINE" "$N/out")" \
      "код $RC, хвост: $(tail_of "$N/out")"
check "е причина «итог runner неполный» видна" "$(has 'итог runner неполный' "$N/out")" "хвост: $(tail_of "$N/out")"

# ── (ж) вход без метки среза: runner ДО очереди, падение несёт метку в очередь ──
# Мини-дерево с копией прибора: очередь (scripts/lib/batch_queue.py) подменена записью
# того, с какой меткой MUTPROBE_REMOTE_TRIED её позвали. Без метки коробка в срезе
# пошла бы на runner второй раз; ветка runner после очереди держала бы место очереди.
QT="$T/qtree"
mkdir -p "$QT/scripts"
cp -r "$(dirname "$PROBE")/lib" "$QT/scripts/lib"
cp "$PROBE" "$QT/scripts/mutation-probe.sh"
: > "$T/no-cgroup"
cat > "$QT/scripts/lib/batch_queue.py" <<'QUEUE'
import os
with open(os.environ["QUEUE_CALLS"], "a", encoding="utf-8") as fh:
    fh.write("MUTPROBE_REMOTE_TRIED=" + os.environ.get("MUTPROBE_REMOTE_TRIED", "") + "\n")
QUEUE
queued() { local n; n=$(grep -c . "$1/queue" 2>/dev/null); echo "${n:-0}"; }
QD="$T/qd"
CASE_PROBE="$QT/scripts/mutation-probe.sh" run_case "$QD" "мутации" "runner@example.invalid" FAKE_MODE=down \
    HARNESS_IN_CHECKS_SLICE= -- --механизм "$NOMECH"
check "ж БОЛЬНОЙ: без метки среза runner позван ДО очереди" "$([ "$(calls "$QD")" = 1 ] && echo 1 || echo 0)" \
      "вызовов $(calls "$QD"), в очередь $(queued "$QD"), хвост: $(tail_of "$QD/out")"
check "ж БОЛЬНОЙ: после кода 10 очередь получила метку MUTPROBE_REMOTE_TRIED=1" \
      "$([ "$(queued "$QD")" = 1 ] && [ "$(has 'MUTPROBE_REMOTE_TRIED=1' "$QD/queue")" = 1 ] && echo 1 || echo 0)" \
      "очередь: $(tail_of "$QD/queue")"
QO="$T/qo"
CASE_PROBE="$QT/scripts/mutation-probe.sh" run_case "$QO" "мутации" "runner@example.invalid" FAKE_MODE=ok \
    HARNESS_IN_CHECKS_SLICE= -- --механизм "$NOMECH"
check "ж прогон на runner прошёл — место очереди не взято, код ступени" \
      "$([ "$(calls "$QO")" = 1 ] && [ "$(queued "$QO")" = 0 ] && [ "$RC" = 1 ] && echo 1 || echo 0)" \
      "вызовов $(calls "$QO"), в очередь $(queued "$QO"), код $RC"

# ── (з) потолок: ключ паспорта и зажим 1…86400 ────────────────────────────
ceil_of() { local c; IFS='|' read -r _ _ _ _ _ c _ <<< "$(first_call "$1")"; echo "$c"; }
Z1="$T/z1"
run_case "$Z1" "мутации" "runner@example.invalid" FAKE_MODE=ok MUTATION_REMOTE_CEILING_S=777 -- --механизм "$NOMECH"
check "з потолок — ключ MUTATION_REMOTE_CEILING_S (777)" "$([ "$(ceil_of "$Z1")" = 777 ] && echo 1 || echo 0)" \
      "потолок «$(ceil_of "$Z1")»"
Z2="$T/z2"
run_case "$Z2" "мутации" "runner@example.invalid" FAKE_MODE=ok MUTATION_REMOTE_CEILING_S=999999 -- --механизм "$NOMECH"
check "з потолок выше суток зажат в 86400" "$([ "$(ceil_of "$Z2")" = 86400 ] && echo 1 || echo 0)" \
      "потолок «$(ceil_of "$Z2")»"
Z3="$T/z3"
run_case "$Z3" "мутации" "runner@example.invalid" FAKE_MODE=ok MUTATION_DEADLINE_TS=$(( $(date +%s) - 100000 )) \
    -- --механизм "$NOMECH"
check "з срок давно прошёл — потолок зажат в 1, не отрицательный" "$([ "$(ceil_of "$Z3")" = 1 ] && echo 1 || echo 0)" \
      "потолок «$(ceil_of "$Z3")»"

# ── (и) таблица проб стенда и вложенный запуск — без клиента ──────────────
I="$T/i"
mkdir -p "$I"; printf 'пробы: {}\n' > "$I/пробы.yaml"
run_case "$I" "мутации" "runner@example.invalid" FAKE_MODE=ok HARNESS_PROBE_MUTATIONS="$I/пробы.yaml" \
    -- --механизм "$NOMECH"
check "и таблица проб стенда (HARNESS_PROBE_MUTATIONS) — клиент не позван" \
      "$([ "$(calls "$I")" = 0 ] && echo 1 || echo 0)" "вызовов $(calls "$I")"
K="$T/k"
run_case "$K" "мутации" "runner@example.invalid" FAKE_MODE=ok HARNESS_MUTPROBE_DEPTH=1 \
    HARNESS_MUTPROBE_SELFTEST_INNER=1 -- --механизм "$NOMECH"
check "и вложенный запуск (глубина 1) — клиент не позван" "$([ "$(calls "$K")" = 0 ] && echo 1 || echo 0)" \
      "вызовов $(calls "$K"), хвост: $(tail_of "$K/out")"

# ── (к) срок ожидания местного заявителя в очереди тяжёлых прогонов ─────────
# Копия дерева без среза и без runner; очередь — запись своих доводов (срок, команда).
QW="$T/qwait"
mkdir -p "$QW/scripts"
cp -r "$(dirname "$PROBE")/lib" "$QW/scripts/lib"
cp "$PROBE" "$QW/scripts/mutation-probe.sh"
cat > "$QW/scripts/lib/batch_queue.py" <<'QUEUE'
import json, os, sys
with open(os.environ["QUEUE_CALLS"], "a", encoding="utf-8") as fh:
    fh.write(json.dumps(sys.argv[1:], ensure_ascii=False) + "\n")
QUEUE

# $1 = каталог случая, дальше KEY=VAL окружения. Доводы прибора — дешёвый отбор механизма.
run_wait_case() {
    local dir="$1"; shift
    mkdir -p "$dir/log"; : > "$dir/queue"
    printf 'REMOTE_RUNNER=""\nRUNNER_KINDS=""\n' > "$dir/harness.conf"
    env -u RUNNER_KINDS -u REMOTE_RUNNER -u MUTPROBE_REMOTE_TRIED -u HARNESS_INVARIANTS \
        -u HARNESS_PROBE_MUTATIONS -u HARNESS_MUTPROBE_DEPTH -u HARNESS_MUTPROBE_SELFTEST_INNER \
        -u MUTATION_DEADLINE_TS -u MUTATION_RUN_TIMEOUT_S -u MUTATION_REMOTE_CEILING_S \
        HARNESS_HOME="$T/home" HARNESS_INSTALL_CONF="$T/install.conf" HARNESS_CONF="$dir/harness.conf" \
        LOG_DIR="$dir/log" TMPDIR="$T/tmp" HARNESS_IN_CHECKS_SLICE= \
        HARNESS_CHECKS_SLICE_CGROUP_FILE="$T/no-cgroup" QUEUE_CALLS="$dir/queue" "$@" \
        timeout 60 bash "$QW/scripts/mutation-probe.sh" --механизм "$NOMECH" \
        > "$dir/out" 2>&1 < /dev/null
}

# Разбор доводов очереди: «вызовов|--ждать или пусто|--ждать до «--» (да/нет)|команда после «--»».
wait_args() {
    python3 - "$1/queue" <<'PY'
import json, sys
rows = [json.loads(l) for l in open(sys.argv[1], encoding="utf-8") if l.strip()]
argv = rows[0] if rows else []
split = argv.index("--") if "--" in argv else len(argv)
head, cmd = argv[:split], argv[split + 1:]
wait = head[head.index("--ждать") + 1] if "--ждать" in head else ""
print("|".join([str(len(rows)), wait, "да" if "--ждать" in head else "нет", " ".join(cmd[-4:])]))
PY
}
num_in() { awk -v v="$1" -v lo="$2" -v hi="$3" 'BEGIN { exit !(v ~ /^[0-9]+(\.[0-9]+)?$/ && v + 0 >= lo && v + 0 <= hi) }'; }

# (к1) БОЛЬНОЙ: демон дал срок через час — заявитель ждёт итога не меньше срока и не
# больше срока плюс предел запуска (180 с) и минута.
K1="$T/k1"; dl=$(( $(date +%s) + 3600 ))
run_wait_case "$K1" MUTATION_DEADLINE_TS="$dl"
IFS='|' read -r n wait before cmd <<< "$(wait_args "$K1")"
check "к1 заявка подана ровно раз (стенд дошёл до двери очереди)" "$([ "$n" = 1 ] && echo 1 || echo 0)" \
      "вызовов $n, вывод: $(tail_of "$K1/out")"
check "к1 БОЛЬНОЙ: срок демона через 3600 с → --ждать в [3590, 3930]" \
      "$(num_in "$wait" 3590 3930 && echo 1 || echo 0)" "--ждать «$wait»"
check "к1 БОЛЬНОЙ: --ждать — довод очереди (до «--»), не команды" "$([ "$before" = да ] && echo 1 || echo 0)" \
      "доводы: $(head -1 "$K1/queue")"
check "к1 команда после «--» — прибор в двери среза с доводами" \
      "$(case "$cmd" in *"mutation-probe.sh --механизм $NOMECH") echo 1 ;; *) echo 0 ;; esac)" "команда «$cmd»"

# (к2) БОЛЬНОЙ: срок уже прошёл — ждать не дольше запаса, а не 300 мин и не отрицательное.
K2="$T/k2"
run_wait_case "$K2" MUTATION_DEADLINE_TS=$(( $(date +%s) - 100000 ))
IFS='|' read -r n wait _ _ <<< "$(wait_args "$K2")"
check "к2 БОЛЬНОЙ: срок прошёл → --ждать в [1, 330], не умолчание очереди" \
      "$(num_in "$wait" 1 330 && echo 1 || echo 0)" "вызовов $n, --ждать «$wait»"

# (к3) Предел запуска из паспорта входит в срок: 1000 с → срок + 1000 + 60.
K3="$T/k3"; dl=$(( $(date +%s) + 3600 ))
run_wait_case "$K3" MUTATION_DEADLINE_TS="$dl" MUTATION_RUN_TIMEOUT_S=1000
IFS='|' read -r n wait _ _ <<< "$(wait_args "$K3")"
check "к3 БОЛЬНОЙ: MUTATION_RUN_TIMEOUT_S=1000 → --ждать в [4590, 4700]" \
      "$(num_in "$wait" 4590 4700 && echo 1 || echo 0)" "вызовов $n, --ждать «$wait»"

# (к4, к5) Стражи: ручной запуск без срока и мусор в сроке — умолчание очереди, прибор не падает.
K4="$T/k4"
run_wait_case "$K4"
IFS='|' read -r n wait before _ <<< "$(wait_args "$K4")"
check "к4 без MUTATION_DEADLINE_TS — --ждать не подан, заявка подана" \
      "$([ "$n" = 1 ] && [ "$before" = нет ] && echo 1 || echo 0)" "вызовов $n, --ждать «$wait»"
K5="$T/k5"
run_wait_case "$K5" MUTATION_DEADLINE_TS=abc
IFS='|' read -r n wait before _ <<< "$(wait_args "$K5")"
check "к5 MUTATION_DEADLINE_TS=abc — заявка подана без --ждать" \
      "$([ "$n" = 1 ] && [ "$before" = нет ] && echo 1 || echo 0)" "вызовов $n, --ждать «$wait»"

if [ "$failed" = 0 ]; then echo "ПРОБА ЗЕЛЁНАЯ: $total путей"; exit 0; fi
echo "ПРОБА КРАСНАЯ: неудач $failed из $total"; exit 1
