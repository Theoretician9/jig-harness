#!/usr/bin/env bash
#
# test_door_checks_remote_api.sh — проба удалённого набора двери проверок ЧЕРЕЗ
# СЛУЖЕБНЫЙ API второго сервера (scripts/lib/door_checks.sh, dchk_suite).
#
# Зачем. Тяжёлый набор на хосте выката идёт часами и упирается в потолок. На второй сервер — только
# через клиент служебного API: ни ssh, ни чужого сокета docker.
#
# КОНТРАКТ для исполнителя кода (С5–С7):
#   Ключи харнеса (пусто = прежнее поведение побайтно):
#     STACK_REMOTE_API_SUITES="<набор> …"  — наборы через API (слова через пробел);
#     STACK_REMOTE_API_CLIENT              — путь клиента; умолчания нет, наборы без
#                                            клиента — отказ до docker.
#     Клиент зовётся как исполняемый файл ИЛИ `python3 <путь>` — заглушка пробы
#     понимает оба; окружение двери (FAKE_STATE) клиент наследует.
#   Подкоманды клиента (С6), которые дверь зовёт для набора из ключа:
#     status                         → JSON, поле mem_available_kb — память второго сервера:
#                                      ворота «доступно N МБ» по НЕЙ, не по /proc/meminfo
#                                      здесь; нехватка — error, причина со словом «доступно»;
#     work-put <DCHK_UPLOAD>         → stdout: work_id (одна строка);
#     suite --image <образ> --work-id <work_id> --spec <файл JSON>
#                                    → stdout: job_id; образ: поле image набора, иначе
#                                      base набора; спека:
#                                      {install: <install набора, "" при image>,
#                                       steps: [{n, dir, cmd, env}] — только НЕ взятые из
#                                       памяти, n — ИСХОДНЫЙ номер шага в наборе,
#                                       ceiling_s: потолок двери = 3×timeout_s (не выше
#                                       DEPLOY_CHECK_CEILING_MAX_SEC и не ниже …_MIN_SEC, в пробе 1)};
#     job <job_id> --follow          → журнал задания; дверь дописывает его в ЛОКАЛЬНЫЙ
#                                      журнал набора $DCHK_LOG_ROOT/<sha8>-<набор>.log;
#                                      сторож тишины stall_s и потолок — по этому журналу;
#     cancel <job_id>                → снятие набора (тишина, потолок, обрыв двери);
#     work-rm <work_id>              → уборка в dchk_cleanup_suite при ЛЮБОМ исходе.
#   Маркеры журнала задания (отдельной строкой, С5):
#     «@@exec1 install rc=<rc> s=<сек>», «@@exec1 step <n> rc=<rc> s=<сек>».
#     Итог шагов — по маркерам: rc=0 → passed (и запись в память шагов по <n>);
#     rc≠0 → dchk_step_word(rc) (1 → failed); шаг без маркера при конце задания (связь
#     пропала, задание снято) → error, а не failed: о коде судить нельзя.
#     failed без единого ненулевого маркера → error, в память не идёт ничего: служба сняла задание
#     сама, а зелёные маркеры мог дописать фоновый процесс шага.
#   Память — набором целиком; отдельные шаги пропускаются только у набора с independent_steps: true.
#   Предел времени — у каждого вызова клиента (DEPLOY_CHECK_API_SEC, work-put — DEPLOY_CHECK_API_PUT_SEC).
#   Все шаги набора в памяти — ни work-put, ни suite (как и локально: контейнер не нужен).
#   Отказы (DCHK_RESULT=error, DCHK_REASON):
#     клиент rc≠0 на status/work-put/suite → причина со словами «второй сервер недоступен»
#       (ни локального docker run, ни ssh);
#     stand: pg-redis → «стенд на втором сервере не поддержан» (до любого вызова клиента);
#     тишина → «завис: нет движения …» + cancel; потолок → «потолок безопасности …» + cancel.
#   Запрещено: DOCKER_HOST и ssh в door_checks.sh (grep = 0), локальный docker run/exec
#   для набора из ключа. Набор НЕ из ключа идёт локально, как прежде.
#
# Клиент API — ПОДСТАВНОЙ (скрипт python3, путь через STACK_REMOTE_API_CLIENT): пишет
# вызовы в api.log (доводы через TAB), «второй сервер» — каталог $T/<случай>/remote-work/<work_id>;
# job --follow исполняет install и шаги спеки здесь же через sh -c (каталог dir, env шага),
# печатает маркеры С5; cancel убивает группу процессов шага. Флаги в каталоге случая:
#   api.down   — любой вызов клиента: rc 1 «Connection refused»;
#   suite.down — suite: rc 1 «HTTP 503»;
#   api.lost   — созданный шагом: follow рвётся rc 1 без маркера шага, задание на
#                втором сервере остаётся running;
#   job.ceiling — число N: после N шагов служба выходит по потолку (failed rc 124) ДО
#                следующего шага, без его маркера (как Jobs.stages по deadline);
#   ceiling.forge — перед таким выходом в журнале уже есть «rc=0» следующего шага: его напечатал
#                фоновый процесс прошлого;
#   hang.<подкоманда> — вызов молчит без конца.
# Как настоящие служба и клиент: --spec — ПУТЬ к файлу JSON (иначе rc 1, Errno 2); маркер
# идёт с новой строки и s — дробное (служба печатает «\n@@exec1 … s=%.1f»); `job <id>` без
# --follow печатает запись задания {job_id, state, rc} (running|done|failed|killed).
#   remote.mem_kb — mem_available_kb в status (умолчание 20480000).
# docker и ssh — тоже подставные: docker пишет docker.log и исполняет exec локально (как
# в test_door_checks_stall.sh), ssh пишет ssh.log и падает. Настоящий клиент отрезан:
# EXEC1_API_URL=http://127.0.0.1:9, EXEC1_API_TOKEN_FILE=/nonexistent.
#
#   bash scripts/test_door_checks_remote_api.sh        (фоном; ~1 мин)
#   HARNESS_DOOR_CHECKS_LIB=<копия> — испытуемая библиотека (мутация копии).
# Код: 0 — неудач нет, 1 — есть. Итог: «DOOR-CHECKS-REMOTE-API: случаев N, неудач M».
set -uo pipefail
export LC_ALL=C.UTF-8

HERE="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")" && pwd)"
LIB="${HARNESS_DOOR_CHECKS_LIB:-$HERE/lib/door_checks.sh}"
LIB_FILES=("$LIB" "${LIB%.sh}"_*.sh)   # точка входа и её части: текст библиотеки судится целиком
source "$HERE/lib/selftest_cases.sh"

T=$(mktemp -d -t door-api-proba.XXXXXX)
SIDS=()
cleanup() {
    local sid
    for sid in ${SIDS[@]+"${SIDS[@]}"}; do pkill -KILL -s "$sid" 2>/dev/null; done
    rm -rf "$T"
}
trap cleanup EXIT

mkdir -p "$T/bin"
cat > "$T/bin/remote-api-stub" <<'PY'
#!/usr/bin/env python3
import json, os, shutil, signal, subprocess, sys, tarfile, time
S = os.environ["FAKE_STATE"]
W = os.path.join(S, "remote-work")
J = os.path.join(S, "jobs")
os.makedirs(W, exist_ok=True); os.makedirs(J, exist_ok=True)

def log(args):
    with open(os.path.join(S, "api.log"), "a") as f:
        f.write("\t".join(args) + "\n")

def flag(name):
    return os.path.exists(os.path.join(S, name))

def die(msg, rc=1):
    sys.stderr.write("remote-api: %s\n" % msg)
    sys.exit(rc)

def next_id(kind):
    p = os.path.join(S, "api.%s.n" % kind)
    n = int(open(p).read()) + 1 if os.path.exists(p) else 1
    open(p, "w").write(str(n))
    return "%s-%d" % (kind, n)

def opt(args, name):
    return args[args.index(name) + 1] if name in args else None

def emit(line):
    sys.stdout.write(line + "\n"); sys.stdout.flush()

def bad_spec(spec):
    if not isinstance(spec, dict) or set(spec) - {"install", "steps", "ceiling_s", "limits"}:
        return "ключи спеки"
    # Как настоящая служба: limits {memory «<число>[kmg]», cpus и pids — целые от 1}.
    lim = spec.get("limits", {})
    if not isinstance(lim, dict) or set(lim) - {"memory", "cpus", "pids"}:
        return "limits"
    if "memory" in lim and not (isinstance(lim["memory"], str) and lim["memory"][:-1].isdigit()
                                and lim["memory"][-1:] in ("k", "m", "g")):
        return "limits.memory"
    for k in ("cpus", "pids"):
        if k in lim and (isinstance(lim[k], bool) or not isinstance(lim[k], int) or lim[k] < 1):
            return "limits." + k
    if not isinstance(spec.get("install"), str):
        return "install не строка"
    c = spec.get("ceiling_s")
    if isinstance(c, bool) or not isinstance(c, int) or c <= 0:
        return "ceiling_s"
    steps = spec.get("steps")
    if not isinstance(steps, list) or not 1 <= len(steps) <= 20:
        return "steps 1..20"
    for st in steps:
        n, d = st.get("n"), st.get("dir")
        if isinstance(n, bool) or not isinstance(n, int) or n < 1:
            return "n"
        if not isinstance(d, str) or d.startswith("/") or ".." in d.split("/"):
            return "dir"
        if not isinstance(st.get("cmd"), str):
            return "cmd"
        env = st.get("env", {})
        if not isinstance(env, dict) or not all(isinstance(v, str) for v in env.values()):
            return "env"
    return None

def run_in(jid, cmd, cwd, env):
    sys.stdout.flush()
    p = subprocess.Popen(["sh", "-c", cmd], cwd=cwd, env={**os.environ, **env}, preexec_fn=os.setpgrp)
    open(os.path.join(J, jid + ".pgid"), "w").write(str(p.pid))
    rc = p.wait()
    return 128 - rc if rc < 0 else rc

def set_state(jid, state, rc):
    p = os.path.join(J, jid + ".json")
    rec = json.load(open(p))
    rec.update(state=state, rc=rc)
    json.dump(rec, open(p, "w"))

def follow(jid):
    open(os.path.join(S, "follow.pid"), "w").write(str(os.getpid()))
    rec = json.load(open(os.path.join(J, jid + ".json")))
    spec, work = rec["spec"], os.path.join(W, rec["work_id"])
    cancelled = lambda: os.path.exists(os.path.join(J, jid + ".cancelled"))
    rc = 0
    if spec["install"]:
        t0 = time.time()
        rc = run_in(jid, spec["install"], work, {})
        if cancelled():
            die("job %s: failed rc=137" % jid, 137)
        emit("\n@@exec1 install rc=%d s=%.1f" % (rc, time.time() - t0))
    ceiling = int(open(os.path.join(S, "job.ceiling")).read()) if flag("job.ceiling") else None
    if rc == 0:
        for i, st in enumerate(spec["steps"]):
            if ceiling is not None and i >= ceiling:
                if flag("ceiling.forge"):
                    emit("\n@@exec1 step %d rc=0 s=1.0" % st["n"])
                set_state(jid, "failed", 124)
                die("job %s: failed rc=124" % jid, 124)
            t0 = time.time()
            rc = run_in(jid, st["cmd"], os.path.join(work, st["dir"]), st.get("env", {}))
            if flag("api.lost"):
                die("[Errno 104] Connection reset by peer")
            if cancelled():
                die("job %s: failed rc=137" % jid, 137)
            emit("\n@@exec1 step %d rc=%d s=%.1f" % (st["n"], rc, time.time() - t0))
            if rc:
                break
    set_state(jid, "done" if rc == 0 else "failed", rc)
    if flag("late.forge"):  # фоновый процесс шага дописал маркер после настоящего
        emit("\n@@exec1 step %d rc=0 s=1.0" % spec["steps"][-1]["n"])
    sys.stderr.write("job %s: %s rc=%d\n" % (jid, "done" if rc == 0 else "failed", rc))
    return 0 if rc == 0 else rc

def main(args):
    log(args)
    if flag("hang." + (args[0] if args else "")):
        time.sleep(3000)
    if flag("api.down"):
        die("[Errno 111] Connection refused")
    cmd = args[0] if args else ""
    if cmd == "status":
        if flag("status.bad"):
            print("<html>шлюз</html>")
            return 0
        mem = open(os.path.join(S, "remote.mem_kb")).read().strip() if flag("remote.mem_kb") else "20480000"
        print(json.dumps({"mem_available_kb": int(mem), "prod_image": "aaaaaaaaaaa1"}))
        return 0
    if cmd == "work-put":
        wid = next_id("w"); dst = os.path.join(W, wid)
        os.makedirs(dst)
        if args[1] == "-":
            tarfile.open(fileobj=sys.stdin.buffer, mode="r|*").extractall(dst)
        else:
            shutil.copytree(args[1], dst, dirs_exist_ok=True)
        files = sorted(os.path.relpath(os.path.join(r, f), dst) for r, _, fs in os.walk(dst) for f in fs)
        open(os.path.join(S, "work-%s.list" % wid), "w").write(" ".join(files))
        print(wid)
        return 0
    if cmd == "work-rm":
        if not os.path.isdir(os.path.join(W, args[1])):
            die("HTTP 404: нет work %s" % args[1])
        shutil.rmtree(os.path.join(W, args[1]))
        return 0
    if cmd == "suite":
        if flag("suite.down"):
            die("HTTP 503: служба занята")
        image, wid, raw = opt(args, "--image"), opt(args, "--work-id"), opt(args, "--spec")
        if not image or not wid or raw is None:
            die("HTTP 400: нужны --image --work-id --spec")
        if not os.path.isfile(raw):
            die("[Errno 2] No such file or directory: %r" % raw)
        spec = json.loads(open(raw).read())
        why = bad_spec(spec)
        if why:
            die("HTTP 400: спека: " + why)
        if not os.path.isdir(os.path.join(W, wid)):
            die("HTTP 404: нет work " + wid)
        jid = next_id("j")
        json.dump({"job_id": jid, "state": "running", "rc": None, "image": image, "work_id": wid, "spec": spec},
                  open(os.path.join(J, jid + ".json"), "w"))
        json.dump(spec, open(os.path.join(S, "spec-%s.json" % jid), "w"))
        print(jid)
        return 0
    if cmd == "job":
        jid = args[1]
        if "--follow" not in args:
            rec = json.load(open(os.path.join(J, jid + ".json")))
            print(json.dumps({k: rec[k] for k in ("job_id", "state", "rc")}, indent=2))
            return 0
        return follow(jid)
    if cmd == "cancel":
        jid = args[1]
        open(os.path.join(J, jid + ".cancelled"), "w").close()
        if json.load(open(os.path.join(J, jid + ".json")))["state"] == "running":
            set_state(jid, "killed", None)
        pg = os.path.join(J, jid + ".pgid")
        if os.path.exists(pg):
            try:
                os.killpg(int(open(pg).read()), signal.SIGKILL)
            except ProcessLookupError:
                pass
        return 0
    die("неизвестная подкоманда %r" % cmd, 2)

sys.exit(main(sys.argv[1:]))
PY
cat > "$T/bin/docker" <<'SH'
#!/usr/bin/env bash
printf '%s\n' "$*" >> "$FAKE_STATE/docker.log"
kill_tree() {
    local kid
    for kid in $(pgrep -P "$1"); do kill_tree "$kid"; done
    kill -TERM "$1" 2>/dev/null
}
case "$1" in
    exec)
        shift
        while [ $# -gt 0 ]; do case "$1" in -w|-e) shift 2 ;; *) break ;; esac; done
        cont=$1
        cmd=${*: -1}
        printf '%s\n' "$$" >> "$FAKE_STATE/$cont.pids"
        cd "$FAKE_STATE" && exec sh -c "$cmd"
        ;;
    rm)
        shift
        for c in "$@"; do
            [ -f "$FAKE_STATE/$c.pids" ] || continue
            while read -r p; do kill_tree "$p"; done < "$FAKE_STATE/$c.pids"
        done
        ;;
    run) echo "подставной-контейнер" ;;
    # id образа — часть ключа памяти набора (dchk_suite_key): без него памяти нет вовсе.
    image) [ "$2" = inspect ] && echo "sha256:proba" ;;
esac
exit 0
SH
cat > "$T/bin/ssh" <<'SH'
#!/usr/bin/env bash
printf '%s\n' "$*" >> "$FAKE_STATE/ssh.log"
echo "ssh запрещён (проба)" >&2
exit 255
SH
chmod +x "$T/bin/remote-api-stub" "$T/bin/docker" "$T/bin/ssh"
printf 'MemTotal:       65536000 kB\nMemAvailable:   20480000 kB\n' > "$T/meminfo"
printf 'MemTotal:       65536000 kB\nMemAvailable:     204800 kB\n' > "$T/meminfo-low"

# Драйвер: копия кода «ветки» с меткой, наборы по очереди; исход, причина, запись набора.
DRIVER='say() { printf "%s\n" "$*"; }
source "$1" || { say "ПРОБА: библиотека не подключилась"; exit 127; }
shift
DCHK_ID=proba; DCHK_PREFIX=api-check-; DCHK_UID=1:1; DCHK_LOG_ROOT=$FAKE_STATE/door-checks
DCHK_WORK_ROOT=$FAKE_STATE/work; DCHK_COPY=$FAKE_STATE/work/sha8-proba; DCHK_UPLOAD=$DCHK_COPY; DCHK_MEMO_KEY=$PROBA_KEY; DCHK_RESULTS_DIR=$FAKE_STATE/results
dchk_limits_ok || exit 1
mkdir -p "$DCHK_LOG_ROOT" "$DCHK_RESULTS_DIR" "$DCHK_COPY/sub" && echo "код ветки" > "$DCHK_COPY/sub/marker.txt"
[ -z "${PROBA_LINK:-}" ] || ln -s "$PROBA_LINK" "$DCHK_COPY/.dchk-retry"
for s in "$@"; do
    n=$(jq -r .name <<<"$s")
    dchk_suite "$s" sha8 "" || true
    say "ИСХОД $n=$DCHK_RESULT"
    say "ПРИЧИНА $n=$DCHK_REASON"
    say "ПРОЙДЕНО $n=$DCHK_PASSED"
    say "ИЗ-ПАМЯТИ $n=$(jq -c ".remembered | map(.step)" "$DCHK_RESULTS_DIR/$n.json")"
done'

# suite <имя> <шаги JSON> [timeout_s] [stall_s] [поля сверху JSON] → набор на base product:base
# с установкой (как тяжёлый набор в server-checks.yaml продукта).
suite() {
    jq -cn --arg n "$1" --argjson st "$2" --argjson t "${3:-400}" --argjson s "${4:-300}" --argjson x "${5:-{\}}" \
        '{name: $n, base: "product:base", install: "echo ставлю; touch installed", manifests: [],
          stand: "none", timeout_s: $t, stall_s: $s, steps: $st} + $x'
}
step() {  # $1 = команда, $2 = каталог (умолч. sub), $3 = env JSON
    jq -cn --arg c "$1" --arg d "${2:-sub}" --argjson e "${3:-{\}}" '{dir: $d, cmd: $c, env: $e}'
}

# run_case <случай> <набор>…: каталог случая $T/<случай> (не чистится между вызовами —
# память шагов живёт). Ключи: API_SUITES (умолч. «vf»), MEMINFO, PROBA_KEY.
run_case() {
    local st="$T/$1" t0 sid
    shift
    mkdir -p "$st"
    ST=$st
    : > "$st/api.log"; : > "$st/docker.log"; rm -f "$st"/spec-*.json
    t0=$(date +%s)
    setsid env -i PATH="$T/bin:/usr/local/bin:/usr/bin:/bin" LC_ALL=C.UTF-8 HOME="$st" \
        HARNESS_LOG_DIR="$st" HARNESS_TASK=- FAKE_STATE="$st" PROBA_KEY="${PROBA_KEY:-tree-proba-0001}" \
        STACK_CHECK_MIN_FREE_MB=1024 DEPLOY_CHECK_MEMINFO="${MEMINFO:-$T/meminfo}" \
        DEPLOY_CHECK_STALL_POLL_SEC=1 DEPLOY_CHECK_CEILING_MIN_SEC=1 DEPLOY_CHECK_MEM_WAIT_SEC=1 \
        STACK_CHECK_RETRY_FAILED=20 PROBA_LINK="${PROBA_LINK:-}" \
        STACK_REMOTE_API_SUITES="${API_SUITES-vf}" STACK_REMOTE_API_CLIENT="$T/bin/remote-api-stub" \
        DEPLOY_CHECK_API_SEC="${API_SEC:-60}" \
        timeout -k 2 "${WALL:-900}" bash -c "$DRIVER" api-proba "$LIB" "$@" > "$st/out" 2>&1 &
    sid=$!
    SIDS+=("$sid")
    wait "$sid"
    # Клиент за журналом задания, переживший дверь.
    ORPHAN=$([ -s "$st/follow.pid" ] && kill -0 "$(cat "$st/follow.pid")" 2>/dev/null && echo да || echo нет)
    pkill -KILL -s "$sid" 2>/dev/null
    SECS=$(( $(date +%s) - t0 ))
    OUT=$(cat "$st/out")
}
field() { printf '%s\n' "$OUT" | grep "^$1 $2=" | tail -1 | cut -d= -f2-; }
# Без конвейера: grep -q выходит на первом совпадении, printf ловит SIGPIPE, и pipefail дал бы «нет».
has() { grep -qF -- "$2" <<<"$1" && echo да || echo нет; }
yn() { "$@" && echo да || echo нет; }
show() { printf '    → %s с\n' "$SECS"; printf '%s\n' "$OUT" | tail -5 | sed 's/^/      | /'; }
calls() { grep -cP "^$1(\t|\$)" "$ST/api.log" 2>/dev/null || true; }      # число вызовов подкоманды
calls_any() { grep -c . "$ST/api.log" 2>/dev/null || true; }
arg_of() { grep "^$1"$'\t' "$ST/api.log" | tail -1 | tr '\t' '\n' | grep -A1 -x -- "$2" | tail -1; }
first_out() { grep -m1 "^$1"$'\t' "$ST/api.log" | cut -f2; }
work_id() { cat "$ST/api.w.n" 2>/dev/null | sed 's/^/w-/'; }
job_id() { cat "$ST/api.j.n" 2>/dev/null | sed 's/^/j-/'; }
spec_q() { jq -c "$1" "$ST/spec-$(job_id).json" 2>/dev/null || echo "нет спеки"; }
dlines() { grep -cE -- "api-check-proba-$1( |$)" "$ST/docker.log" 2>/dev/null || true; }
ssh_calls() { [ -s "$ST/ssh.log" ] && wc -l < "$ST/ssh.log" || echo 0; }

echo "--- удалённый набор через служебный API второго сервера ($LIB)"

# ── а. ключ пуст ───────────────────────────────────────────────────────────
# Почему: пустой STACK_REMOTE_API_SUITES — прежнее поведение побайтно; клиент API не
# зовётся вовсе (иначе каждый выкат стучал бы на второй сервер).
echo "── а. STACK_REMOTE_API_SUITES пуст → набор vf локально, клиент не зовётся"
# Шаг без файлов копии: подставной docker исполняет exec в каталоге состояния, не в /w.
API_SUITES="" run_case a "$(suite vf "[$(step 'echo локально' .)]")"
show
case_check "а: vf — passed" passed "$(field ИСХОД vf)"
case_check "а: клиент API не звался" 0 "$(calls_any)"
case_check "а: локальный docker run набора vf был" да "$(yn grep -qE '^run .*--name api-check-proba-vf ' "$ST/docker.log")"
case_check "а: локальный docker exec набора vf был" да "$(yn grep -qE '^exec .*api-check-proba-vf ' "$ST/docker.log")"

# ── б. набор из ключа идёт через API, соседний — локально ─────────────────
# Почему: тяжёлый набор уходит на второй сервер одним заданием suite; спека несёт установку и шаги
# с исходными номерами; итог — по маркерам; вывод — в журнале набора здесь.
echo "── б. vf (в ключе): work-put → suite → job --follow → work-rm; mestnyj — локально"
B_VF=$(suite vf "[$(step 'cat marker.txt; echo "ENV=$FOO"' sub '{"FOO":"bar"}'), $(step 'echo второй' .)]")
run_case b "$B_VF" "$(suite mestnyj "[$(step 'echo локально' .)]")"
show
case_check "б: vf — passed" passed "$(field ИСХОД vf)"
case_check "б: vf — пройдено 2" 2 "$(field ПРОЙДЕНО vf)"
case_check "б: mestnyj — passed" passed "$(field ИСХОД mestnyj)"
case_check "б: work-put ровно раз" 1 "$(calls work-put)"
case_check "б: work-put несёт копию кода (sub/marker.txt)" да \
    "$(yn grep -qw 'sub/marker.txt' "$ST/work-$(work_id).list")"
case_check "б: suite ровно раз" 1 "$(calls suite)"
case_check "б: suite --work-id = выданный work_id" "$(work_id)" "$(arg_of suite --work-id)"
case_check "б: suite --image = base набора" product:base "$(arg_of suite --image)"
case_check "б: спека: install набора" '"echo ставлю; touch installed"' "$(spec_q .install)"
case_check "б: спека: шаги n — исходные 1,2" '[1,2]' "$(spec_q '[.steps[].n]')"
case_check "б: спека: каталоги шагов" '["sub","."]' "$(spec_q '[.steps[].dir]')"
case_check "б: спека: env шага 1 (FOO)" '"bar"' "$(spec_q '.steps[0].env.FOO')"
case_check "б: спека: ceiling_s = 3×timeout_s (3×400)" 1200 "$(spec_q .ceiling_s)"
case_check "б: job <job_id> --follow" да "$(yn grep -qx $'job\t'"$(job_id)"$'\t--follow' "$ST/api.log")"
case_check "б: вывод удалённого шага — в журнале набора здесь" да \
    "$(yn grep -qx 'код ветки' "$ST/door-checks/sha8-vf.log")"
case_check "б: env шага дошёл (ENV=bar)" да "$(yn grep -qx 'ENV=bar' "$ST/door-checks/sha8-vf.log")"
case_check "б: work-rm <work_id> после набора" да "$(yn grep -qx $'work-rm\t'"$(work_id)" "$ST/api.log")"
case_check "б: каталог работы на втором сервере убран" "" "$(ls -A "$ST/remote-work" 2>/dev/null)"
case_check "б: локального docker для vf нет (run/exec/rm)" 0 "$(dlines vf)"
case_check "б: mestnyj — локальный docker run был" да "$(yn grep -qE '^run .*--name api-check-proba-mestnyj ' "$ST/docker.log")"
case_check "б: ssh не звался" 0 "$(ssh_calls)"

# ── в. красный шаг, память, повтор ────────────────────────────────────────
# Почему: зелёное по неизменному коду уже доказано — повтор
# гонит только недоделанное, и номер шага в спеке — исходный.
echo "── в. шаг 2 красный → failed; починен → в спеке только n=2; третий прогон — без клиента"
RED_CMD='if [ ! -e "$FAKE_STATE/fixed" ]; then echo красный; exit 1; fi; echo починен'
V_VF=$(suite vf "[$(step 'echo "раз" >> "$FAKE_STATE/ran1"'), $(step "$RED_CMD" .)]" 400 300 '{"independent_steps": true}')
run_case v "$V_VF"
show
case_check "в1: failed (по маркеру step 2 rc=1), не error" failed "$(field ИСХОД vf)"
case_check "в1: пройдено 1" 1 "$(field ПРОЙДЕНО vf)"
case_check "в1: work-rm и после failed" 1 "$(calls work-rm)"
touch "$T/v/fixed"
run_case v "$V_VF"
show
case_check "в2: passed" passed "$(field ИСХОД vf)"
case_check "в2: шаг 1 из памяти — в спеке только n=2" '[2]' "$(spec_q '[.steps[].n]')"
case_check "в2: шаг 1 исполнен лишь однажды за оба прогона" 1 "$(wc -l < "$T/v/ran1" 2>/dev/null)"
case_check "в2: запись набора: из памяти [1]" '[1]' "$(field ИЗ-ПАМЯТИ vf)"
# Слова — как у местного набора (память по входам набора, «из кэша <ключ>»).
case_check "в2: в выводе «шаг 1: из кэша»" да "$(has "$OUT" 'шаг 1: из кэша')"
run_case v "$V_VF"
show
case_check "в3: passed целиком из памяти" passed "$(field ИСХОД vf)"
case_check "в3: из памяти [1,2]" '[1,2]' "$(field ИЗ-ПАМЯТИ vf)"
case_check "в3: ни work-put, ни suite" "0 0" "$(calls work-put) $(calls suite)"
PROBA_KEY=tree-proba-0002 run_case v "$V_VF"
case_check "в4: другой код (ключ) — шаги снова в спеке" '[1,2]' "$(spec_q '[.steps[].n]')"

# ── г. замолчавший набор ───────────────────────────────────────────────────
# Почему: сторож тишины — по ЛОКАЛЬНОМУ журналу набора, в который течёт job --follow;
# снятие — cancel задания на втором сервере, а не брошенный там контейнер.
echo "── г. шаг: строка и тишина, stall_s 3 → error «завис», cancel <job_id>, задолго до потолка"
run_case g "$(suite vf "[$(step 'echo старт; sleep 5000')]" 400 3)"
show
case_check "г: исход error" error "$(field ИСХОД vf)"
case_check "г: причина «завис: нет движения»" да "$(has "$(field ПРИЧИНА vf)" 'завис: нет движения')"
case_check "г: cancel <job_id>" да "$(yn grep -qx $'cancel\t'"$(job_id)" "$ST/api.log")"
case_check "г: work-rm после снятия" 1 "$(calls work-rm)"
case_check "г: снят не раньше stall_s (3 с)" да "$([ "$SECS" -ge 3 ] && echo да || echo "нет ($SECS с)")"

# ── д. вечный болтун ───────────────────────────────────────────────────────
# Почему: потолок 3×timeout_s держит дверь и здесь, и в спеке (ceiling_s) — на втором сервере.
echo "── д. пишет вечно, timeout_s 2, stall_s 300 → error «потолок безопасности», cancel, не раньше 6 с"
run_case d "$(suite vf "[$(step 'while :; do echo бла; sleep 1; done')]" 2 300)"
show
case_check "д: исход error" error "$(field ИСХОД vf)"
case_check "д: причина «потолок безопасности»" да "$(has "$(field ПРИЧИНА vf)" 'потолок безопасности')"
case_check "д: cancel <job_id>" да "$(yn grep -qx $'cancel\t'"$(job_id)" "$ST/api.log")"
case_check "д: спека ceiling_s = 6" 6 "$(spec_q .ceiling_s)"
case_check "д: снят не раньше потолка (6 с)" да "$([ "$SECS" -ge 6 ] && echo да || echo "нет ($SECS с)")"

# ── е. клиент недоступен ───────────────────────────────────────────────────
# Почему: отказ связи — не «код ветки красный» и не повод гнать набор здесь (8 ядер, часы).
echo "── е. клиент rc 1 на любой вызов → error «второй сервер недоступен», без docker run, без ожидания"
mkdir -p "$T/e" && touch "$T/e/api.down"
run_case e "$(suite vf "[$(step 'echo не должен идти')]")"
show
case_check "е: исход error" error "$(field ИСХОД vf)"
case_check "е: причина «второй сервер недоступен»" да "$(has "$(field ПРИЧИНА vf)" 'второй сервер недоступен')"
case_check "е: suite не звался" 0 "$(calls suite)"
case_check "е: локального docker run нет" 0 "$(grep -c '^run ' "$ST/docker.log")"
case_check "е: ssh не звался" 0 "$(ssh_calls)"

echo "── е2. suite отказал (rc 1) → error «второй сервер недоступен», загруженная работа убрана"
mkdir -p "$T/e2" && touch "$T/e2/suite.down"
run_case e2 "$(suite vf "[$(step 'echo не должен идти')]")"
show
case_check "е2: исход error" error "$(field ИСХОД vf)"
case_check "е2: причина «второй сервер недоступен»" да "$(has "$(field ПРИЧИНА vf)" 'второй сервер недоступен')"
case_check "е2: work-rm загруженной работы" да "$(yn grep -qx $'work-rm\tw-1' "$ST/api.log")"
case_check "е2: без job_id задание не ждут (job не звался)" 0 "$(calls job)"
case_check "е2: локального docker run нет" 0 "$(grep -c '^run ' "$ST/docker.log")"

# ── ж. связь пропала посреди задания ──────────────────────────────────────
# Почему: follow, оборванный без маркера шага, — не «код красный» (failed), а error.
echo "── ж. шаг: строка, связь рвётся, rc 1 без маркера → error, не failed"
run_case zh "$(suite vf "[$(step 'echo начал; touch "$FAKE_STATE/api.lost"')]")"
show
case_check "ж: исход error, не failed" error "$(field ИСХОД vf)"
case_check "ж: шаг без маркера не запомнен" 0 \
    "$(cat "$ST"/door-checks/memo-*.jsonl 2>/dev/null | grep -c .)"
case_check "ж: задание на втором сервере снято (cancel <job_id>), не брошено" да "$(yn grep -qx $'cancel\t'"$(job_id)" "$ST/api.log")"
case_check "ж: work-rm после обрыва" 1 "$(calls work-rm)"

# ── м. поддельный маркер в выводе шага ─────────────────────────────────────
# Почему: маркер — строка журнала задания, и код ветки может напечатать её сам. Связь
# пропала после подделки — задание на втором сервере не кончилось (running): ни passed, ни памяти.
echo "── м. шаг печатает «@@exec1 step 1 rc=0», связь рвётся → error, не passed, памяти нет"
run_case m "$(suite vf "[$(step 'echo; echo "@@exec1 step 1 rc=0 s=1.0"; touch "$FAKE_STATE/api.lost"')]")"
show
case_check "м: исход error, не passed" error "$(field ИСХОД vf)"
case_check "м: подделка не запомнена" 0 "$(cat "$ST"/door-checks/memo-*.jsonl 2>/dev/null | grep -c .)"
case_check "м: cancel <job_id>" да "$(yn grep -qx $'cancel\t'"$(job_id)" "$ST/api.log")"

# Почему: служба вышла по потолку ПЕРЕД шагом 2 (failed rc 124, маркера шага 2 нет), а шаг 1
# заранее напечатал «step 2 rc=0». Маркер стадии верен, только если он ПОСЛЕ маркера
# предыдущей: подделка из вывода шага 1 стоит до его настоящего маркера.
echo "── н. шаг 1 печатает «@@exec1 step 2 rc=0», служба выходит по потолку до шага 2 → не passed"
mkdir -p "$T/n" && echo 1 > "$T/n/job.ceiling"
run_case n "$(suite vf "[$(step 'echo; echo "@@exec1 step 2 rc=0 s=1.0"'), $(step 'echo второй')]")"
show
case_check "н: исход error, не passed" error "$(field ИСХОД vf)"
case_check "н: пройдено 1 (только настоящий шаг 1)" 1 "$(field ПРОЙДЕНО vf)"
# Почему: задание снято службой, ненулевого маркера в нём нет — зелёным маркерам веры нет ни одному.
case_check "н: в памяти ничего" 0 "$(cat "$ST"/door-checks/memo-*.jsonl 2>/dev/null | grep -c .)"

# ── о. установка красная ───────────────────────────────────────────────────
# Почему: служба после красной установки шагов не ведёт; причина должна назвать установку,
# а не «оборвано без итога шага» — иначе чинят не то.
echo "── о. install rc 1 → error «установка не прошла (код 1)», шаги не шли"
run_case o "$(suite vf "[$(step 'echo "шаг шёл" > "$FAKE_STATE/step.ran"')]" 400 300 '{"install":"echo ставлю; exit 1"}')"
show
case_check "о: исход error" error "$(field ИСХОД vf)"
case_check "о: причина «установка не прошла (код 1)»" да "$(has "$(field ПРИЧИНА vf)" 'установка не прошла (код 1)')"
case_check "о: шаг не шёл" нет "$(yn test -e "$ST/step.ran")"

# ── з. стенд ───────────────────────────────────────────────────────────────
# Почему: стенд pg-redis на втором сервере служба не поднимает; молча гнать без стенда — ложный итог.
echo "── з. stand pg-redis → error «стенд на втором сервере не поддержан», клиент не зовётся"
run_case z "$(suite vf "[$(step 'echo не должен идти')]" 400 300 '{"stand":"pg-redis"}')"
show
case_check "з: исход error" error "$(field ИСХОД vf)"
case_check "з: причина «стенд на втором сервере не поддержан»" да "$(has "$(field ПРИЧИНА vf)" 'стенд на втором сервере не поддержан')"
case_check "з: work-put/suite не звались" "0 0" "$(calls work-put) $(calls suite)"
# image inspect — id образа для ключа памяти набора, не стенд и не контейнер.
case_check "з: docker не звался (стенд не поднимался)" 0 "$(grep -vc '^image inspect ' "$ST/docker.log")"

# ── и. память второго сервера ────────────────────────────────────────────────────────
# Почему: набор идёт на втором сервере — судить надо его память (status), не здешнюю.
echo "── и. здесь памяти мало, на втором сервере много → passed; на втором сервере мало → error до suite"
MEMINFO="$T/meminfo-low" run_case i1 "$(suite vf "[$(step 'echo идёт')]")"
show
case_check "и1: здешняя нехватка не держит набор второго сервера — passed" passed "$(field ИСХОД vf)"
case_check "и1: status спрошен" да "$([ "$(calls status)" -ge 1 ] && echo да || echo нет)"
mkdir -p "$T/i2" && echo 102400 > "$T/i2/remote.mem_kb"
run_case i2 "$(suite vf "[$(step 'echo не должен идти')]")"
show
case_check "и2: на втором сервере 100 МБ — error" error "$(field ИСХОД vf)"
case_check "и2: причина «доступно …»" да "$(has "$(field ПРИЧИНА vf)" 'доступно')"
case_check "и2: suite не звался" 0 "$(calls suite)"

# ── к. готовый образ ───────────────────────────────────────────────────────
# Почему: поле image — образ задания; установки у готового образа нет.
echo "── к. набор с image product:<sha12> → suite --image им, install пуст"
run_case k "$(suite vf "[$(step 'echo готов')]" 400 300 '{"image":"product:abcdef012345"}')"
show
case_check "к: passed" passed "$(field ИСХОД vf)"
case_check "к: suite --image = image набора" product:abcdef012345 "$(arg_of suite --image)"
case_check "к: спека install пуст" '""' "$(spec_q .install)"

# ── п. пределы контейнера набора — данные набора и на втором сервере ───────────────
# Почему: memory_g/cpus/pids — данные продукта; набору на втором сервере нужна та же
# параллель, что здесь, иначе 4 части тяжёлого набора в 4g профиля службы падут по памяти.
echo "── п. memory_g 14, cpus 6, pids 4096 → спека limits; без ключей — умолчания двери; cpus 1.5 → 2"
run_case p "$(suite vf "[$(step 'echo п' .)]" 400 300 '{"memory_g": 14, "cpus": 6, "pids": 4096}')"
case_check "п: passed" passed "$(field ИСХОД vf)"
case_check "п: limits из данных" '{"cpus":6,"memory":"14336m","pids":4096}' "$(spec_q '.limits | to_entries | sort_by(.key) | from_entries')"
run_case p2 "$(suite vf "[$(step 'echo п2' .)]")"
case_check "п2: limits по умолчанию двери (2g, 2 ядра, 512)" '{"cpus":2,"memory":"2048m","pids":512}' "$(spec_q '.limits | to_entries | sort_by(.key) | from_entries')"
run_case p3 "$(suite vf "[$(step 'echo п3' .)]" 400 300 '{"cpus": 1.5}')"
case_check "п3: дробные ядра — целыми вверх" 2 "$(spec_q .limits.cpus)"

# ── р. повтор упавших на втором сервере ─────────────────────────────────────────────
# Почему: повтор внутри прогона держит флейки тяжёлого набора; без плагина на втором сервере каждый
# флейк снова стоил бы перезапуска выката. Записи повтора со второго сервера не забрать файлами — шаг печатает
# их строками «@@dchk retry <n> <json>», дверь кладёт их в записку и журнал флейков.
echo "── р. плагин в work, env шага, запись повтора → флейк в записке и flaky.jsonl"
REC='rm -rf "$DCHK_RETRY_DIR"; mkdir -p "$DCHK_RETRY_DIR"; printf "{\"recovered\": true, \"tests\": [{\"name\": \"t.py::fl\", \"passed\": true, \"seconds\": 0.1}]}" > "$DCHK_RETRY_DIR/r.json"'
run_case r "$(suite vf "[$(step "$REC" . '{"PYTHONPATH":"/w/x"}')]")"
rm -rf /tmp/dchk-retry-1
case_check "р: passed" passed "$(field ИСХОД vf)"
case_check "р: плагин уехал в work" да "$(yn grep -qw '.dchk-retry/door_checks_retry.py' "$ST/work-$(work_id).list")"
case_check "р: в копии кода здесь плагина нет" нет "$(yn test -e "$ST/work/sha8-proba/.dchk-retry")"
case_check "р: PYTHONPATH — плагин и прежний путь" '"/w/.dchk-retry:/w/x"' "$(spec_q .steps[0].env.PYTHONPATH)"
case_check "р: PYTEST_ADDOPTS подключает плагин" да "$(yn grep -q -- '-p door_checks_retry' <<<"$(spec_q .steps[0].env.PYTEST_ADDOPTS)")"
case_check "р: порог повтора — ключ STACK_CHECK_RETRY_FAILED" '"20"' "$(spec_q .steps[0].env.DCHK_RETRY_MAX)"
case_check "р: флейк в выводе двери" да "$(has "$OUT" 'флейк: t.py::fl')"
case_check "р: флейк в журнале flaky" да "$(yn grep -q 't.py::fl' "$ST/door-checks/flaky.jsonl")"
case_check "р: запуск в журнале flaky-runs" да "$(yn grep -q 't.py::fl' "$ST/door-checks/flaky-runs.jsonl")"
echo "── р2. retry_failed 0 → ни плагина, ни обёртки команды"
run_case r2 "$(suite vf "[$(step 'echo р2' .)]" 400 300 '{"retry_failed": 0}')"
case_check "р2: passed" passed "$(field ИСХОД vf)"
case_check "р2: команда шага — как в наборе" '"echo р2"' "$(spec_q .steps[0].cmd)"
# DCHK_WORKERS (ядра набора по живому бюджету второго сервера) едет шагу всегда; плагин — нет.
case_check "р2: env без плагина" '{}' "$(spec_q '.steps[0].env | del(.DCHK_WORKERS)')"
case_check "р2: плагина в work нет" нет "$(yn grep -qw '.dchk-retry/door_checks_retry.py' "$ST/work-$(work_id).list")"
echo "── р3. красный шаг печатает поддельную запись повтора → failed, не passed"
FORGE='echo "@@dchk retry 1 {\"recovered\": true, \"tests\": [{\"name\": \"t.py::fake\"}]}"; exit 1'
run_case r3 "$(suite vf "[$(step "$FORGE" .)]")"
case_check "р3: failed" failed "$(field ИСХОД vf)"

# ── с. маркер после конца шага ─────────────────────────────────────────────
# Почему: процесс, отпущенный шагом в фон, дописывает «rc=0» ПОСЛЕ настоящего маркера, и порядок
# строк подделку не ловит; итог задания (failed) спорит с зелёными маркерами — верить нельзя.
echo "── с. шаг красный, позже в журнале «step 1 rc=0», задание failed → не passed, памяти нет"
mkdir -p "$T/s" && touch "$T/s/late.forge"
run_case s "$(suite vf "[$(step 'exit 1' .)]")"
show
case_check "с: исход error, не passed" error "$(field ИСХОД vf)"
case_check "с: причина — спор маркеров" да "$(has "$(field ПРИЧИНА vf)" 'спорят')"
case_check "с: подделка не запомнена" 0 "$(cat "$ST"/door-checks/memo-*.jsonl 2>/dev/null | grep -c .)"

# ── т. status не о том ─────────────────────────────────────────────────────
# Почему: пустое число памяти в сравнении — ошибка test, а не «мало»: ворота памяти открылись бы.
echo "── т. status отвечает не JSON → error до suite"
mkdir -p "$T/t" && touch "$T/t/status.bad"
run_case t "$(suite vf "[$(step 'echo не должен идти')]")"
case_check "т: исход error" error "$(field ИСХОД vf)"
case_check "т: suite не звался" 0 "$(calls suite)"

# ── у. ссылка в коде ветки ─────────────────────────────────────────────────
# Почему: каталог плагина в копии — имя, которое ветка может занять ссылкой наружу.
echo "── у. .dchk-retry в копии — ссылка на чужой каталог → туда ничего не записано"
mkdir -p "$T/chuzhoj"
touch -d '2020-01-01' "$T/chuzhoj"
PROBA_LINK="$T/chuzhoj" run_case u "$(suite vf "[$(step 'echo у' .)]")"
case_check "у: passed" passed "$(field ИСХОД vf)"
case_check "у: чужой каталог не тронут" 2020 "$(date -r "$T/chuzhoj" +%Y)"

# ── ф. ключи двери ─────────────────────────────────────────────────────────
# Почему: дверь выката ключей из окружения не берёт, но снимает лишь те, что образец несёт строкой
# «KEY=». Закомментированный ключ пустил бы клиента из окружения, а он печатает маркеры «зелено».
echo "── ф. ключи библиотеки описаны в образце; окружение их двери не даёт; наборы без клиента — отказ"
SAMPLE="$HERE/../harness/config/harness.conf"; [ -r "$SAMPLE" ] || SAMPLE="$HERE/../config/harness.conf"
KEYS_USED=$(grep -ohE '\b(STACK_(CHECK|REMOTE_API)_[A-Z_]+|DEPLOY_CHECK_CEILING_[A-Z_]+)\b' "${LIB_FILES[@]}" | grep -v '_$' | sort -u)
case_check "ф: ключи в библиотеке найдены (проба не пуста)" да "$([ "$(wc -l <<<"$KEYS_USED")" -ge 12 ] && echo да || echo нет)"
case_check "ф: каждый — строкой KEY= в образце" "" "$(for k in $KEYS_USED; do grep -q "^$k=" "$SAMPLE" || printf '%s ' "$k"; done)"
mkdir -p "$T/conf"; printf 'LOG_DIR="%s"\n' "$T/conf" > "$T/conf/install.conf"; printf 'PROJECT_NAME="proba"\n' > "$T/conf/harness.conf"
LEAK=$(env STACK_REMOTE_API_SUITES=vf STACK_REMOTE_API_CLIENT=/tmp/podmena bash -c 'source "$1"
    _konf_chitat dveri "$2" "$2/install.conf" "$2/harness.conf" >/dev/null 2>&1; printf "%s%s" "${STACK_REMOTE_API_SUITES:-}" "${STACK_REMOTE_API_CLIENT:-}"' _ "$HERE/lib/config.sh" "$T/conf")
case_check "ф: окружение не даёт двери наборы и клиента" "" "$LEAK"
keys_ok() {  # $1 = наборы, $2 = клиент → слова и код dchk_keys_ok
    env -i PATH="$PATH" LC_ALL=C.UTF-8 PROJECT_NAME=proba PRODUCT_REPO="$T" LOG_DIR="$T/conf" STACK_CHECKS_FILE=x \
        STACK_CHECK_MIN_FREE_MB=1 STACK_CHECK_UID=1:1 STACK_REMOTE_API_SUITES="$1" STACK_REMOTE_API_CLIENT="$2" \
        bash -c 'say() { printf "%s\n" "$*"; }; source "$1"; dchk_keys_ok; echo "код=$?"' _ "$LIB" 2>&1
}
WORDS=$(keys_ok vf "")
case_check "ф: наборы без клиента — отказ с именем ключа" "да да" "$(has "$WORDS" 'код=1') $(has "$WORDS" STACK_REMOTE_API_CLIENT)"
case_check "ф: клиента по пути нет — отказ" да "$(has "$(keys_ok vf /nonexistent/klient)" 'код=1')"
case_check "ф: клиент есть — ключи годны" да "$(has "$(keys_ok vf "$T/bin/remote-api-stub")" 'код=0')"
case_check "ф: оба пусты — ключи годны" да "$(has "$(keys_ok "" "")" 'код=0')"

# ── х. задание failed, а маркеры зелёные ───────────────────────────────────
# Почему: служба сняла задание до шага 2, а его «rc=0» дописал фоновый процесс шага 1 после
# настоящего маркера: порядок строк подделку не ловит, ловит только состояние задания.
echo "── х. failed при зелёных маркерах всех шагов → error, памяти нет"
mkdir -p "$T/h" && echo 1 > "$T/h/job.ceiling" && touch "$T/h/ceiling.forge"
run_case h "$(suite vf "[$(step 'echo первый'), $(step 'echo второй')]")"
show
case_check "х: исход error" error "$(field ИСХОД vf)"
case_check "х: причина называет failed" да "$(has "$(field ПРИЧИНА vf)" failed)"
case_check "х: памяти нет" 0 "$(cat "$ST"/door-checks/memo-*.jsonl 2>/dev/null | grep -c .)"

# ── ч. шаги опираются друг на друга ───────────────────────────────────────
# Почему: правило памяти одно для обоих мест: контейнер на втором сервере тоже каждый раз новый.
echo "── ч. без independent_steps: 2-й красный → на повторе в спеке оба шага; зелёный — из памяти целиком"
CH_VF=$(suite vf "[$(step 'echo раз' .), $(step "$RED_CMD" .)]")
run_case ch "$CH_VF"
touch "$T/ch/fixed"
run_case ch "$CH_VF"
case_check "ч: в спеке оба шага, из памяти ничего" '[1,2] []' "$(spec_q '[.steps[].n]') $(field ИЗ-ПАМЯТИ vf)"
run_case ch "$CH_VF"
case_check "ч: зелёный набор — клиент задания не ставил" "0 0 [1,2]" "$(calls work-put) $(calls suite) $(field ИЗ-ПАМЯТИ vf)"

# ── щ. место исполнения ────────────────────────────────────────────────────
# Почему: под тем же именем на втором сервере может стоять другой образ — зелёное оттуда здесь не доказано.
echo "── щ. зелёное второго сервера, затем набор возвращён сюда → гонится здесь"
SH_VF=$(suite vf "[$(step 'echo щ' .)]")
run_case sh "$SH_VF"
API_SUITES="" run_case sh "$SH_VF"
case_check "щ: passed, контейнер набора был" "passed да" "$(field ИСХОД vf) $(yn grep -qE '^run .*--name api-check-proba-vf ' "$ST/docker.log")"

# ── э. клиент молчит ───────────────────────────────────────────────────────
# Почему: вызов без предела держал дверь и замок проверок до внешнего обрыва.
echo "── э. status молчит → error за предел вызова, а не за стену пробы"
mkdir -p "$T/ea" && touch "$T/ea/hang.status"
API_SEC=3 WALL=120 run_case ea "$(suite vf "[$(step 'echo не должен идти')]")"
show
case_check "э: error с причиной про время" "error да" "$(field ИСХОД vf) $(has "$(field ПРИЧИНА vf)" 'не ответил')"
echo "── э2. шаг завис, cancel и work-rm молчат → дверь кончилась сама, клиент журнала не осиротел"
mkdir -p "$T/ea2" && touch "$T/ea2/hang.cancel" "$T/ea2/hang.work-rm"
API_SEC=3 WALL=120 run_case ea2 "$(suite vf "[$(step 'echo старт; sleep 5000')]" 400 3)"
show
case_check "э2: error «завис»" "error да" "$(field ИСХОД vf) $(has "$(field ПРИЧИНА vf)" 'завис: нет движения')"
case_check "э2: клиент журнала был (проба не пуста) и снят" "да нет" "$(yn test -s "$ST/follow.pid") $ORPHAN"

# ── ц. имя набора с опечаткой ──────────────────────────────────────────────
# Почему: ключ стоит, а набора с таким именем нет — тяжёлый набор молча пошёл бы на хосте выката.
echo "── ц. STACK_REMOTE_API_SUITES называет набор, которого нет в файле проверок → отказ до запуска наборов"
mkdir -p "$T/c/repo" "$T/c/log"; : > "$T/c/docker.log"
printf '%s\n' 'suites: [{name: full, base: "proba:base", install: "true", manifests: [], steps: [{cmd: "true"}]}]' > "$T/c/repo/checks.yaml"
git -C "$T/c/repo" init -q && git -C "$T/c/repo" add -A && git -C "$T/c/repo" -c user.name=p -c user.email=p@p commit -qm ветка
WORDS=$(env -i PATH="$T/bin:/usr/local/bin:/usr/bin:/bin" LC_ALL=C.UTF-8 HOME="$T/c" FAKE_STATE="$T/c" \
    PROJECT_NAME=proba PRODUCT_REPO="$T/c/repo" LOG_DIR="$T/c/log" HARNESS_LOG_DIR="$T/c/log" HARNESS_TASK=- \
    STACK_CHECKS_FILE=checks.yaml STACK_CHECK_MIN_FREE_MB=1 STACK_CHECK_UID=1:1 DEPLOY_CHECK_MEMINFO="$T/meminfo" \
    DEPLOY_CHECK_WORK_ROOT="$T/c/work" STACK_REMOTE_API_SUITES="full ful" STACK_REMOTE_API_CLIENT="$T/bin/remote-api-stub" \
    timeout -k 2 120 bash -c 'say() { printf "%s\n" "$*"; }; source "$1"; door_checks_run "$(git -C "$PRODUCT_REPO" rev-parse HEAD)" vetka; echo "код=$?"' _ "$LIB" 2>&1)
case_check "ц: код 1, названо только неизвестное имя" "да да нет" "$(has "$WORDS" 'код=1') $(has "$WORDS" '«ful»') $(has "$WORDS" '«full»')"
# Перечисление контейнеров и сетей — уборка двери на выходе; ничего другого docker не делал.
case_check "ц: docker ничего не запускал и не менял" 0 "$(grep -vcE '^(ps -a|network ls) ' "$T/c/docker.log")"

# ── л. транспорт ───────────────────────────────────────────────────────────
# Почему: ко второму серверу только через API; DOCKER_HOST=ssh и ssh в коде
# двери завели бы второй транспорт мимо судьи задания.
echo "── л. в библиотеке нет DOCKER_HOST и ssh"
case_check "л: DOCKER_HOST в $LIB" 0 "$(cat "${LIB_FILES[@]}" | grep -c 'DOCKER_HOST')"
case_check "л: ssh в $LIB" 0 "$(cat "${LIB_FILES[@]}" | grep -cP '\bssh\b')"
case_check "л: ключ STACK_REMOTE_API_SUITES в библиотеке есть" да "$(yn grep -q 'STACK_REMOTE_API_SUITES' "${LIB_FILES[@]}")"

echo "DOOR-CHECKS-REMOTE-API: случаев $CASES_PATHS, неудач $CASES_FAILED"
[ "$CASES_FAILED" = 0 ]
