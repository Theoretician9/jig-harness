#!/usr/bin/env bash
#
# test_door_checks_concurrent.sh — проба одновременности наборов двери проверок
# (scripts/lib/door_checks.sh: dchk_run, dchk_remote_*, dchk_api_live_limits).
#
# Зачем. Тяжёлый набор второго сервера, стоящий в очереди за местными, держит второй сервер
# пустым, а выкат — на сумму обоих видов вместо самого долгого.
#
# Контракт, который проба ждёт от библиотеки:
#   а. наборы из STACK_REMOTE_API_SUITES стартуют СРАЗУ, параллельно местным;
#      итог ворот — когда готовы оба вида, success — только если зелёны все;
#   б. первый красный местный останавливает набор на втором сервере (cancel задания);
#   в. первый красный на втором сервере останавливает идущий местный набор и не пускает
#      следующие; остановленный набор в записке не числится (итог failure, не error);
#   г. пределы набора на втором сервере — по живому бюджету памяти второго сервера (status.memory_budget.free):
#      ядер = min(cpus набора, бюджет / (memory_g/cpus)), память = ядра × (memory_g/cpus);
#      число ядер уходит шагам в env DCHK_WORKERS; без memory_budget — данные набора как есть.
#
# docker и клиент API — ПОДСТАВНЫЕ: шаг пишет «start|end <набор> <время>» в times,
# спит столько секунд, сколько в файле <набор>.sleep, красный при файле <набор>.red.
# Местный шаг идёт подставным docker exec, шаг второго сервера — заглушкой клиента (sh -c в
# группе процессов; cancel убивает группу).
#
#   bash scripts/test_door_checks_concurrent.sh        (фоном; ~1 мин)
#   HARNESS_DOOR_CHECKS_LIB=<копия> — испытуемая библиотека (мутация копии).
# Одновременность включает STACK_REMOTE_API_CONCURRENT=1 (случаи а–г5); е — ключ 0, прежний порядок.
# Код: 0 — неудач нет, 1 — есть. Итог: «DOOR-CHECKS-CONCURRENT: случаев N, неудач M».
set -uo pipefail
export LC_ALL=C.UTF-8

HERE="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")" && pwd)"
LIB="${HARNESS_DOOR_CHECKS_LIB:-$HERE/lib/door_checks.sh}"
SCPY="${HARNESS_SERVER_CHECKS_PY:-$(dirname "$LIB")/server_checks.py}"
source "$HERE/lib/selftest_cases.sh"

T=$(mktemp -d -t door-conc-proba.XXXXXX)
SIDS=()
cleanup() {
    local sid
    for sid in ${SIDS[@]+"${SIDS[@]}"}; do pkill -KILL -s "$sid" 2>/dev/null; done
    [ -n "${PROBA_KEEP:-}" ] || rm -rf "$T"
}
trap cleanup EXIT

mkdir -p "$T/bin"
cat > "$T/bin/docker" <<'SH'
#!/usr/bin/env bash
printf '%s\n' "$*" >> "$FAKE_STATE/docker.log"
# Родитель — первым: снятый первым sleep дал бы sh дописать «end», как доработавшему.
kill_tree() {
    local kid kids
    kids=$(pgrep -P "$1")
    kill -TERM "$1" 2>/dev/null
    for kid in $kids; do kill_tree "$kid"; done
}
case "$1" in
    exec)
        shift
        while [ $# -gt 0 ]; do case "$1" in -w|-e) shift 2 ;; *) break ;; esac; done
        printf '%s\n' "$$" >> "$FAKE_STATE/$1.pids"
        cd "$FAKE_STATE" && exec sh -c "${*: -1}"
        ;;
    rm)
        shift
        for c in "$@"; do
            [ "$c" != -f ] && [ -f "$FAKE_STATE/$c.pids" ] || continue
            while read -r p; do kill_tree "$p"; done < "$FAKE_STATE/$c.pids"
            : > "$FAKE_STATE/$c.pids"
        done
        ;;
    run) echo "подставной-контейнер" ;;
    image) [ "$2" = inspect ] && echo "sha256:proba" ;;
esac
exit 0
SH
cat > "$T/bin/remote-api-stub" <<'PY'
#!/usr/bin/env python3
import json, os, shutil, signal, subprocess, sys
S = os.environ["FAKE_STATE"]
J = os.path.join(S, "jobs"); W = os.path.join(S, "remote-work")
os.makedirs(J, exist_ok=True); os.makedirs(W, exist_ok=True)
args = sys.argv[1:]
with open(os.path.join(S, "api.log"), "a") as f:
    f.write("\t".join(args) + "\n")
cmd = args[0]
rec_path = lambda jid: os.path.join(J, jid + ".json")
if cmd == "status":
    st = {"mem_available_kb": 20480000}
    budget = os.path.join(S, "remote.budget_mb")
    if os.path.exists(budget):
        st["memory_budget"] = {"free": int(open(budget).read()) * 1048576}
    print(json.dumps(st))
elif cmd == "work-put":
    shutil.copytree(args[1], os.path.join(W, "w1"), dirs_exist_ok=True); print("w1")
elif cmd == "work-rm":
    shutil.rmtree(os.path.join(W, args[1]), ignore_errors=True)
elif cmd == "suite":
    spec = json.load(open(args[args.index("--spec") + 1]))
    json.dump(spec, open(os.path.join(S, "spec.json"), "w"))
    json.dump({"job_id": "j1", "state": "running", "rc": None, "spec": spec}, open(rec_path("j1"), "w"))
    print("j1")
elif cmd == "job" and "--follow" not in args:
    r = json.load(open(rec_path(args[1]))); print(json.dumps({k: r[k] for k in ("job_id", "state", "rc")}))
elif cmd == "job":
    r = json.load(open(rec_path(args[1]))); rc = 0
    print("\n@@exec1 install rc=0 s=0.1", flush=True)
    for st in r["spec"]["steps"]:
        sys.stdout.flush()
        p = subprocess.Popen(["sh", "-c", st["cmd"]], env={**os.environ, **st.get("env", {})}, preexec_fn=os.setpgrp)
        open(os.path.join(J, "pgid"), "w").write(str(p.pid))
        rc = p.wait()
        if os.path.exists(os.path.join(J, "cancelled")):
            sys.exit(137)
        print("\n@@exec1 step %d rc=%d s=1.0" % (st["n"], rc), flush=True)
        if rc:
            break
    r.update(state="done" if rc == 0 else "failed", rc=rc); json.dump(r, open(rec_path(args[1]), "w"))
    sys.exit(rc)
elif cmd == "cancel":
    open(os.path.join(J, "cancelled"), "w").close()
    r = json.load(open(rec_path(args[1]))); r.update(state="killed"); json.dump(r, open(rec_path(args[1]), "w"))
    try:
        os.killpg(int(open(os.path.join(J, "pgid")).read()), signal.SIGKILL)
    except (OSError, ValueError):
        pass
PY
chmod +x "$T/bin/docker" "$T/bin/remote-api-stub"
printf 'MemTotal:       65536000 kB\nMemAvailable:   20480000 kB\n' > "$T/meminfo"

GIT_ID=(-c user.email=proba@stend -c user.name=proba)
# <набор>.after — слова строки times, которой шаг ждёт (не дольше 300 с): порядок наборов держит
# событие, а не секунды, иначе под нагрузкой хоста проба судила бы машину.
STEP='echo "start @N@ $(date +%s.%N)" >> "$FAKE_STATE/times"; if [ -f "$FAKE_STATE/@N@.after" ]; then i=0; until grep -q "^$(cat "$FAKE_STATE/@N@.after") " "$FAKE_STATE/times" || [ $i -ge 300 ]; do sleep 1; i=$((i+1)); done; fi; sleep "$(cat "$FAKE_STATE/@N@.sleep" 2>/dev/null || echo 0)"; echo "end @N@ $(date +%s.%N) w=${DCHK_WORKERS:-}" >> "$FAKE_STATE/times"; [ ! -f "$FAKE_STATE/@N@.red" ] || { echo красный; exit 1; }'

# Набор; порядок без истории — по timeout_s: местные loc1, loc2, затем vf (тяжёлый).
suite_yaml() {  # $1 имя, $2 timeout_s, $3 образ (base), $4 шаг (умолчание — STEP)
    local step=${4:-$STEP}
    cat <<YAML
  - name: $1
    base: $3
    install: "true"
    manifests: []
    memory_g: 6
    cpus: 6
    steps:
      - cmd: '${step//@N@/$1}'
    timeout_s: $2
YAML
}

new_repo() {  # $1 каталог, $2 шаг vf (умолчание — STEP)
    mkdir -p "$1/deploy"
    { echo "suites:"; suite_yaml loc1 60 proba:base; suite_yaml loc2 70 proba:base; suite_yaml vf 100 product:base "${2:-}"; } > "$1/deploy/checks.yaml"
    git -C "$1" init -q -b main
    git -C "$1" add -A
    git "${GIT_ID[@]}" -C "$1" commit -qm начало
}
REPO="$T/repo"; new_repo "$REPO"
SHA=$(git -C "$REPO" rev-parse HEAD)
# Набор, чьи шаги DCHK_WORKERS не читают: делиться по ядрам он не умеет, урезать ему память нельзя.
REPO_FIXED="$T/repo-fixed"; new_repo "$REPO_FIXED" "${STEP//\$\{DCHK_WORKERS:-\}/-}"
SHA_FIXED=$(git -C "$REPO_FIXED" rev-parse HEAD)

# run_case <случай> [<файл>=<текст> …]: dchk_run в своём каталоге состояния. OUT — вывод,
# WALL — секунд стены, TIMES — строки times.
run_case() {
    local name=$1 st="$T/$1" kv t0 sid
    shift
    mkdir -p "$st/log"
    for kv in "$@"; do printf '%s' "${kv#*=}" > "$st/${kv%%=*}"; done
    t0=$(date +%s)
    setsid env -i PATH="$T/bin:/usr/local/bin:/usr/bin:/bin" LC_ALL=C.UTF-8 HOME="$st" \
        FAKE_STATE="$st" PROJECT_NAME=proba PRODUCT_REPO="${CASE_REPO:-$REPO}" LOG_DIR="$st/log" HARNESS_LOG_DIR="$st/log" \
        STACK_CHECKS_FILE=deploy/checks.yaml STACK_CHECK_MIN_FREE_MB=1024 STACK_CHECK_UID=1:1 \
        STACK_REMOTE_API_SUITES=vf STACK_REMOTE_API_CLIENT="$T/bin/remote-api-stub" \
        STACK_REMOTE_API_CONCURRENT="${CASE_CONCURRENT:-1}" \
        DEPLOY_CHECK_MEMINFO="$T/meminfo" DEPLOY_CHECK_RUN_ID="r-$name" DEPLOY_CHECK_STALL_POLL_SEC=1 \
        DEPLOY_CHECK_WORK_ROOT="$st/work" DEPLOY_CHECK_LOG_ROOT="$st/log/door-checks" \
        HARNESS_SERVER_CHECKS_PY="$SCPY" HARNESS_TASK=- \
        timeout -k 2 900 bash -c 'say() { printf "%s\n" "$*"; }
            source "$1" || { say "ПРОБА: библиотека не подключилась"; exit 127; }
            door_checks_run "$2" main' proba "$LIB" "${CASE_SHA:-$SHA}" > "$st/out" 2>&1 &
    sid=$!
    SIDS+=("$sid")
    wait "$sid"
    RC=$?
    WALL=$(($(date +%s) - t0))
    sleep 1  # дать снятым sh дописать (или не дописать) times
    pkill -KILL -s "$sid" 2>/dev/null
    ST=$st
    OUT=$(cat "$st/out")
    TIMES=$(cat "$st/times" 2>/dev/null)
    printf '    [%s] стена %s с; times: %s\n' "${ST##*/}" "$WALL" "$(awk '{printf "%s %s; ", $1, $2}' <<<"$TIMES")"
}
at() { awk -v e="$1" -v n="$2" '$1 == e && $2 == n {print $3; exit}' <<<"$TIMES"; }
had() { [ -n "$(at "$1" "$2")" ] && echo да || echo нет; }
before() { awk -v a="$1" -v b="$2" 'BEGIN {exit !(a != "" && b != "" && a < b)}' && echo да || echo нет; }
tests_word() { sed -nE 's/.*тесты ветки main по [0-9a-f]+: ([a-z]+).*/\1/p' <<<"$OUT" | tail -1; }
note_suites() { tail -1 "$ST/log/deploy-checks.jsonl" | jq -c '[(.data // .).suites[]? | .name] | sort'; }
yn() { "$@" >/dev/null 2>&1 && echo да || echo нет; }

echo "--- одновременность наборов двери ($LIB)"

# ── а. оба вида сразу ──────────────────────────────────────────────────────
# Почему: стартуя сразу, ворота кончаются по самому долгому виду, а не по сумме.
# loc1 ждёт старта vf, vf — конца loc2: итог, не дождавшийся второго сервера, тут виден.
echo "── а. loc1 ждёт старта vf, vf — конца loc2, все зелёные → vf стартует до конца loc1; итог ждёт оба; success"
run_case a loc1.after="start vf" vf.after="end loc2" vf.sleep=2
case_check "а: vf стартовал до конца loc1" да "$(before "$(at start vf)" "$(at end loc1)")"
case_check "а: loc2 исполнен" да "$(had end loc2)"
case_check "а: vf доработал" да "$(had end vf)"
case_check "а: тесты success" success "$(tests_word)"
case_check "а: в записке все три набора" '["loc1","loc2","vf"]' "$(note_suites)"
case_check "а: vf шёл рядом с loc2" да "$(before "$(at start vf)" "$(at end loc2)")"
case_check "а: vf кончился позже местных (итог его ждал)" да "$(before "$(at end loc2)" "$(at end vf)")"

# ── б. красный местный останавливает второй сервер ─────────────────────────────────
echo "── б. loc1 красный после старта vf, vf тянет 800 с → vf снят cancel, loc2 не стартует, итог failure"
run_case b loc1.after="start vf" loc1.red=1 vf.sleep=800
case_check "б: vf стартовал" да "$(had start vf)"
case_check "б: vf не доработал (снят)" нет "$(had end vf)"
case_check "б: задание на втором сервере снято cancel" да "$(yn grep -q '^cancel' "$ST/api.log")"
case_check "б: loc2 не стартовал" нет "$(had start loc2)"
case_check "б: тесты failure" failure "$(tests_word)"
case_check "б: код ворот красный" да "$(yn test "$RC" -ne 0)"
case_check "б: в записке только красный loc1" '["loc1"]' "$(note_suites)"

# ── в. красный на втором сервере останавливает местный ──────────────────────────────
echo "── в. vf красный после старта loc1, loc1 тянет 800 с → loc1 снят, loc2 не стартует, итог failure"
run_case c vf.after="start loc1" vf.red=1 loc1.sleep=800
case_check "в: loc1 стартовал" да "$(had start loc1)"
case_check "в: loc1 не доработал (снят)" нет "$(had end loc1)"
case_check "в: loc2 не стартовал" нет "$(had start loc2)"
case_check "в: тесты failure (не error)" failure "$(tests_word)"
case_check "в: код ворот красный" да "$(yn test "$RC" -ne 0)"
case_check "в: в записке только красный vf" '["vf"]' "$(note_suites)"

# ── г. пределы на втором сервере по живому бюджету ──────────────────────────────────
# Почему: число потоков набора на втором сервере —
# от того, что там свободно сейчас (бюджет считает служба), а не числом в файле.
echo "── г. бюджет второго сервера 3 ГБ при memory_g 6 / cpus 6 → limits 3 ядра, 3072m, DCHK_WORKERS=3"
run_case d remote.budget_mb=3072
case_check "г: тесты success" success "$(tests_word)"
case_check "г: limits по бюджету" '{"cpus":3,"memory":"3072m"}' "$(jq -c '.limits | {cpus, memory}' "$ST/spec.json")"
case_check "г: шагу DCHK_WORKERS=3" '"3"' "$(jq -c '.steps[0].env.DCHK_WORKERS' "$ST/spec.json")"
case_check "г: шаг видел w=3" да "$(yn grep -q '^end vf .* w=3$' "$ST/times")"
echo "── г2. бюджет 40 ГБ → не выше данных набора (6 ядер, 6144m)"
run_case d2 remote.budget_mb=40960
case_check "г2: limits — данные набора" '{"cpus":6,"memory":"6144m"}' "$(jq -c '.limits | {cpus, memory}' "$ST/spec.json")"
case_check "г2: DCHK_WORKERS=6" '"6"' "$(jq -c '.steps[0].env.DCHK_WORKERS' "$ST/spec.json")"
echo "── г3. бюджета нет в status (прежняя служба) → данные набора, DCHK_WORKERS=6"
run_case d3
case_check "г3: limits — данные набора" '{"cpus":6,"memory":"6144m"}' "$(jq -c '.limits | {cpus, memory}' "$ST/spec.json")"
case_check "г3: DCHK_WORKERS=6" '"6"' "$(jq -c '.steps[0].env.DCHK_WORKERS' "$ST/spec.json")"
echo "── г4. бюджет 512 МБ (меньше ядра) → 1 ядро, память ядра, DCHK_WORKERS=1"
run_case d4 remote.budget_mb=512
case_check "г4: limits — одно ядро" '{"cpus":1,"memory":"1024m"}' "$(jq -c '.limits | {cpus, memory}' "$ST/spec.json")"
# Почему: тяжёлый набор делит себя на TEST_CHUNKS частей числом из данных; урезанная по бюджету
# память при прежнем числе частей — OOM посреди набора, ложный красный. Такому набору — данные
# как есть, а нехватку бюджета ждёт сама служба второго сервера (очередь памяти).
echo "── г5. бюджет 3 ГБ, шаги vf DCHK_WORKERS не читают → limits — данные набора (6, 6144m)"
CASE_REPO=$REPO_FIXED CASE_SHA=$SHA_FIXED run_case d5 remote.budget_mb=3072
case_check "г5: шаг vf без DCHK_WORKERS" нет "$(grep -q DCHK_WORKERS <<<"$(jq -r '.steps[0].cmd' "$ST/spec.json")" && echo да || echo нет)"
case_check "г5: limits — данные набора" '{"cpus":6,"memory":"6144m"}' "$(jq -c '.limits | {cpus, memory}' "$ST/spec.json")"

# ── е. ключ выключен — прежний порядок ─────────────────────────────────────
# Почему: включение — ключом харнеса (0 — прежний порядок); копия без ключа
# не должна получить одновременность молча.
echo "── е. STACK_REMOTE_API_CONCURRENT=0 → vf в общей очереди после loc2; итог success"
CASE_CONCURRENT=0 run_case e loc1.sleep=1 loc2.sleep=1 vf.sleep=1
case_check "е: vf стартовал после конца loc2" да "$(before "$(at end loc2)" "$(at start vf)")"
case_check "е: тесты success" success "$(tests_word)"
case_check "е: код ворот 0" 0 "$RC"

echo "DOOR-CHECKS-CONCURRENT: случаев $CASES_PATHS, неудач $CASES_FAILED"
[ "$CASES_FAILED" = 0 ]
