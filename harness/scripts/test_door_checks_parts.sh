#!/usr/bin/env bash
#
# test_door_checks_parts.sh — проба ЧАСТЕЙ, ФЛЕЙКА, ПАМЯТИ, ДИСКА и ОЧЕРЕДИ двери проверок
# (scripts/lib/door_checks.sh + scripts/lib/server_checks.py), местный и удалённый (API) режим.
#
# Зачем. Потолок времени, память, диск и флейк роняют выкат, ничего не говоря о коде. Одна логика
# частей, повтора и диска здесь (docker) и на втором сервере (служба); транспорт разный.
#
# КОНТРАКТ для исполнителя кода
#   server-checks.yaml, шаг: необязательный ключ parts {collect: str (по строке на тест-файл),
#     chunk: int ≥ 1, max_parallel: int ≥ 1, memory: ^[0-9]+[kmg]$ (строчная единица), solo: str
#     (соло-повтор, env RETRY_ID), retry_max: int ≥ 0, умолч. 0 — соло нет}. server_checks.py «наборы»
#     пропускает parts в JSON шага (retry_max дописан умолчанием); лишний ключ, пустые collect/solo,
#     негодные chunk/max_parallel/memory/retry_max, parts в наборе со stand: pg-redis — отказ rc 1,
#     в причине слово «parts». Шаг БЕЗ parts — JSON шага ровно {dir, cmd, env}, как прежде.
#   Местный режим, шаг с parts (после install и отрыва сети; у набора с image — без install):
#     docker commit <контейнер набора> <ref>, ОДИН раз на набор, до первой части; ref = строчными
#       «<DCHK_PREFIX><DCHK_ID>-<набор>:parts» (PROJECT_NAME бывает с заглавными, docker их в ref
#       не берёт); образ удаляется (docker rmi -f / image rm -f) при ЛЮБОМ исходе набора;
#     collect — docker exec -w /w/<dir> <env шага> <контейнер набора> sh -c <collect>; stdout —
#       список файлов (пустые строки мимо); rc ≠ 0 или 0 файлов → error, частей нет;
#     N = ceil(файлов/chunk); часть k — docker run НА ПЕРЕДНЕМ ПЛАНЕ (без -d, без --rm) --name
#       «<DCHK_PREFIX><DCHK_ID>-…» (уникально; префикс — чтобы уборка сирот их видела) --init
#       --network none --memory M --memory-swap M --pids-limit 512 --user <DCHK_UID>
#       -v <копия>:/w -w /w/<dir> -e PART_FILES=<через пробел> -e PART_K -e PART_N <env шага>
#       <ref> sh -c <cmd>; вывод — в журнал набора (сторож тишины и потолок — прежние); одновременно
#       ≤ max_parallel; после конца — docker inspect (State.OOMKilled) и docker rm -f;
#     пик — <DEPLOY_CHECK_CGROUP_ROOT, умолч. /sys/fs/cgroup>/system.slice/docker-<полный id>.scope/
#       memory.peak (байты; id — docker inspect --format '{{.Id}}'), читается, ПОКА часть жива: scope
#       исчезает с её концом (опрос не реже 1 раза в с); нет файла → peak_mb -1;
#     С9: красная часть без OOM и с кодом 1 → id из строк «FAILED <id>» / «ERROR <id>» её вывода (до
#       пробела, без повторов); 1..retry_max → каждый id соло: docker run (те же пределы, без PART_*)
#       -e RETRY_ID=<id> <ref> sh -c <solo>; все соло зелёные → часть зелёная, набор passed, флейк;
#       соло красный → failed; 0 id или больше retry_max → failed без соло; OOM → error, причина
#       (id — только когда соло по ним докажет всю часть: сводка «short test summary info» одна,
#       строки «!!! … !!!» — ошибка сбора, -x — нет, строк FAILED и ERROR столько, сколько упавших в
#       итоговых строках «N failed, M errors in T s»; иначе соло нет и часть красная)
#       «OOM части <k> (пик <X> из <Y> МБ)», без соло.
#     Команда части — не один pytest или с порогом покрытия → разбор ставит retry_max 0 (соло нет) и говорит об этом.
#     Часть с OOM и кодом 0 — тоже error: ядро убило потомка команды; в память такой шаг не идёт. Соло с
#       OOM — не зелёное. Флейк части судится на хронический (flaky_runs) до записи в память.
#   Удалённый режим (STACK_REMOTE_API_SUITES): parts уходит в спеку шага как есть (суть — служба);
#     дверь разбирает маркеры службы «@@exec1 part <n>.<k>/<N> rc= s= peak_mb= limit_mb= oom=»,
#     «@@exec1 solo <n>.<k> <id> rc=», «@@exec1 flaky <id>», «@@exec1 refused disk free_gb= need_gb=»
#     → те же записка, события и слова, что местно; refused → error «диск на втором сервере: свободно X ГБ,
#     нужно Y»; маркер part с oom=1 → error «OOM части <k> (пик X из Y МБ)». Здешний диск для набора
#     через API не мерится (его мерит служба).
#   Записка (запись набора в data.suites[]): у набора с частями сверх прежних полей
#     parts: [{step, k, peak_mb, limit_mb, s, rc, oom}] (по части на элемент; oom — bool или 0/1)
#     и flaky: [{step, k, nodeid, count_7d}]; набор с флейком — passed, записка success. Набор без
#     частей — запись РОВНО прежняя {name, result, passed, skipped, seconds, log, remembered}.
#   События (harness_event, журнал deploy-parts → ${HARNESS_LOG_DIR:-$LOG_DIR}/deploy-parts.jsonl):
#     deploy.flake ok {suite, step, k, nodeid, count_7d, sha}: count_7d — строк deploy.flake того же
#       suite+nodeid за 7 дней в этом файле, вместе с только что записанной;
#     deploy.mem-near-limit ok {suite, step, k, peak_mb, limit_mb}: peak ≥ доли предела, доля —
#       DEPLOY_CHECK_MEM_NEAR_SHARE (данные, умолч. 0.85).
#   РЕЕСТР ФЛЕЙКОВ ВЫКАТА — файл ${HARNESS_LOG_DIR:-$LOG_DIR}/deploy-parts.jsonl (журнал deploy-parts),
#     по образцу флейков ворот: gate.flake лежит строкой в СВОЁМ журнале прогона ворот
#     (gates-timing.jsonl), а счёт «N раз за 7 дней» считается окном по этому журналу
#     (_gates_flake_count в scripts/lib/gates_check.sh; механизм mechanisms.yaml ~4440). Не в
#     deploy-checks.jsonl: в реестре журналов (harness/config/journals.yaml) у него event_from:
#     deploy.checks — всякая строка там читается запиской, а checks_verdict (door_stages.sh:1206)
#     берёт последнюю строку с data.sha и прочёл бы флейк с sha как «error». Второго файла-счётчика
#     нет: счёт и событие — одна строка, рассинхрону неоткуда взяться. Запись журнала deploy-parts в
#     journals.yaml (writers: door_checks.sh, event_from: field:event) — за исполнителем кода.
#   Диск (С11): ключ STACK_CHECK_MIN_FREE_GB (пусто — не мерить, побайтно прежнее). До старта
#     набора (до docker run) свободно = 4-й столбец «df -Pk <корень>», корень — docker info --format
#     '{{.DockerRootDir}}'; мало → «docker builder prune -f» (только кэш сборки, И-1; ни -a, ни иных
#     prune) → перемер → мало → error «диск: свободно X ГБ, нужно Y», docker run не звался.
#   Очередь (С12): на время прогона наборов door_checks_run держит метку выпуска lib/release_mark.sh
#     (путь — release_mark_path: HARNESS_RELEASE_MARK или $LOG_DIR/heavy-slots/release.mark), и
#     heavy-slot.sh не выдаёт мест новым заявкам; метка снимается по концу и по INT/TERM. Чужую ЖИВУЮ
#     метку (выпуск харнеса) дверь не трогает и не перезаписывает.
#   Ключ пуст / parts нет — docker.log без commit/rmi/info/builder, df не зовётся, deploy-parts.jsonl
#     нет (старые test_door_checks_{remote_api,stall,memo}.sh зелёные).
#
# Заглушки: docker ПОДСТАВНОЙ (python): каждый вызов — JSON-строкой в docker.log; run -d — контейнер
# файлом ctr/<имя>.json с томом /w; exec и run на переднем плане исполняют sh -c ЗДЕСЬ в каталоге
# тома (/w/<dir> → копия кода) с env -e; часть (env PART_K) держит memory.peak в cgroup/system.slice/
# docker-<id>.scope, пока идёт (MiB из peak.<k>, умолч. 100), oom.<k> → печатает FAILED, rc 137,
# State.OOMKilled; oom0.<k> (oom0.solo) → State.OOMKilled при своём коде команды; commit (ref только строчными), rmi, inspect, info (DockerRootDir), builder prune,
# ps -a (-q, --filter name=<regex>, --format имён).
# df ПОДСТАВНОЙ: свободно из df-kb (после prune — df-kb-pruned), иначе 500 ГБ; вызовы — df.log.
# Клиент API ПОДСТАВНОЙ (как в test_door_checks_remote_api.sh): шаг с parts — печатает готовый
# вывод службы из parts-<n>.out; refused.disk — отказ по диску. Метка выпуска и пул — НАСТОЯЩИЕ
# <каталог scripts харнеса>/{lib/release_mark.sh,heavy-slot.sh} на LOG_DIR случая (только чтение).
# События пишет боевой events.py (HARNESS_EVENTS_LIB; копии переноса недостаёт patterns.py) — в
# HARNESS_LOG_DIR случая.
#
#   bash scripts/test_door_checks_parts.sh        (фоном; ~2 мин)
#   HARNESS_DOOR_CHECKS_LIB=<копия>, HARNESS_SERVER_CHECKS_PY=<копия> — испытуемые (мутация копии).
# Код: 0 — неудач нет, 1 — есть. Итог: «DOOR-CHECKS-PARTS: случаев N, неудач M».
set -uo pipefail
export LC_ALL=C.UTF-8

HERE="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")" && pwd)"
LIB="${HARNESS_DOOR_CHECKS_LIB:-$HERE/lib/door_checks.sh}"
SCPY="${HARNESS_SERVER_CHECKS_PY:-$HERE/lib/server_checks.py}"
LIVE="$HERE"
EVENTS_LIB="${PARTS_EVENTS_LIB:-$LIVE/lib/events.py}"
source "$HERE/lib/selftest_cases.sh"

T=$(mktemp -d -t door-parts-proba.XXXXXX)
SIDS=()
cleanup() {
    local sid
    for sid in ${SIDS[@]+"${SIDS[@]}"}; do pkill -KILL -s "$sid" 2>/dev/null; done
    rm -rf "$T"
}
trap cleanup EXIT
mkdir -p "$T/bin"

cat > "$T/bin/docker" <<'PY'
#!/usr/bin/env python3
import hashlib, json, os, re, shutil, signal, subprocess, sys, time
S = os.environ["FAKE_STATE"]
CTR = os.path.join(S, "ctr")
a = sys.argv[1:]
with open(os.path.join(S, "docker.log"), "a") as f:
    f.write(json.dumps({"argv": a, "t": time.time()}, ensure_ascii=False) + "\n")
cmd = a[0] if a else ""

def jload(name, default):
    try:
        with open(os.path.join(S, name)) as f:
            return json.load(f)
    except (OSError, ValueError):
        return default

def jsave(name, obj):
    p = os.path.join(S, name)
    with open(p + ".tmp", "w") as f:
        json.dump(obj, f)
    os.replace(p + ".tmp", p)

def images():
    return jload("images.json", ["proba:base", "proba:img"])

def find_ctr(tok):
    if not os.path.isdir(CTR):
        return None
    for fn in os.listdir(CTR):
        try:
            c = json.load(open(os.path.join(CTR, fn)))
        except (OSError, ValueError):
            continue
        if tok in (c["name"], c["id"]):
            return c
    return None

def save_ctr(c):
    os.makedirs(CTR, exist_ok=True)
    jsave(os.path.join("ctr", c["name"] + ".json"), c)

def trace(*words):
    with open(os.path.join(S, "parts.trace"), "a") as f:
        f.write(" ".join(str(w) for w in words) + "\n")

def run_split(args):
    noval = {"--rm", "-d", "--detach", "--init", "-i", "-t", "--read-only", "--privileged"}
    o, i = {}, 1
    while i < len(args) and args[i].startswith("-"):
        x = args[i]
        if x.startswith("--") and "=" in x:
            k, v = x.split("=", 1); i += 1
        elif x in noval:
            k, v = x, None; i += 1
        else:
            k, v = x, args[i + 1]; i += 2
        o.setdefault(k, []).append(v)
    return o, i

def host_path(mounts, p):
    for to, host in mounts.items():
        if p == to or p.startswith(to + "/"):
            return host + p[len(to):]
    return S

def kill_tree(pid):
    kids = subprocess.run(["pgrep", "-P", str(pid)], capture_output=True, text=True).stdout.split()
    for k in kids:
        kill_tree(int(k))
    try:
        os.kill(pid, signal.SIGKILL)
    except ProcessLookupError:
        pass

def render(fmt, obj):
    def one(m):
        expr = m.group(1).strip()
        js = expr.startswith("json ")
        v = obj
        for part in (expr[5:] if js else expr).strip().lstrip(".").split("."):
            if part:
                v = v.get(part) if isinstance(v, dict) else None
        if js:
            return json.dumps(v)
        if isinstance(v, bool):
            return "true" if v else "false"
        return "" if v is None else str(v)
    return re.sub(r"\{\{(.*?)\}\}", one, fmt)

def fmt_of(args):
    for i, x in enumerate(args):
        if x in ("-f", "--format") and i + 1 < len(args):
            return args[i + 1]
        if x.startswith("--format="):
            return x.split("=", 1)[1]
    return None

if cmd == "run":
    o, i = run_split(a)
    image, rest = a[i], a[i + 1:]
    name = o.get("--name", ["noname-%d" % os.getpid()])[0]
    if image not in images():
        sys.stderr.write("Unable to find image '%s' locally\n" % image)
        sys.exit(125)
    mounts = {}
    for v in o.get("-v", []) + o.get("--volume", []):
        host, _, to = v.partition(":")
        mounts[to.split(":")[0]] = host
    env = dict(e.split("=", 1) for e in o.get("-e", []) + o.get("--env", []))
    cid = hashlib.sha256(name.encode()).hexdigest()
    c = {"name": name, "id": cid, "mounts": mounts, "state": "running", "pids": [], "oom": False, "exit": None,
         "image": image}
    if find_ctr(name):
        sys.stderr.write("Conflict. The container name %s is already in use\n" % name)
        sys.exit(125)
    save_ctr(c)
    if "-d" in o or "--detach" in o:
        print(cid)
        sys.exit(0)
    k, rid = env.get("PART_K"), env.get("RETRY_ID")
    trace("start", name, k or "-", rid or "-", time.time())
    scope = os.path.join(S, "cgroup", "system.slice", "docker-%s.scope" % cid)
    oom = k is not None and os.path.exists(os.path.join(S, "oom.%s" % k))
    oom0 = os.path.exists(os.path.join(S, "oom0.%s" % (k or "solo")))
    if k is not None:
        os.makedirs(scope, exist_ok=True)
        try:
            mb = int(open(os.path.join(S, "peak.%s" % k)).read())
        except (OSError, ValueError):
            mb = 100
        with open(os.path.join(scope, "memory.peak"), "w") as f:
            f.write("%d\n" % (mb * 1024 * 1024))
    if oom:
        print("=== short test summary info ===\nFAILED tests/test_oom.py::test_big - MemoryError", flush=True)
        time.sleep(40)  # пик части должен успеть сняться
        rc = 137
    else:
        p = subprocess.Popen(rest, cwd=host_path(mounts, o.get("-w", ["/"])[0]), env={**os.environ, **env},
                             start_new_session=True)
        c["pids"] = [p.pid]
        save_ctr(c)
        rc = None
        while p.poll() is None:
            if find_ctr(name) is None:
                kill_tree(p.pid)
                p.wait()
                rc = 137
                break
            time.sleep(0.05)
        rc = p.returncode if rc is None else rc
        rc = 128 - rc if rc < 0 else rc
    shutil.rmtree(scope, ignore_errors=True)
    trace("end", name, k or "-", rid or "-", time.time())
    cur = find_ctr(name)
    if cur is not None:
        cur.update(state="exited", exit=rc, oom=oom or oom0)
        save_ctr(cur)
    sys.exit(rc)
if cmd == "exec":
    i, wd, env = 1, "/w", {}
    while i < len(a) and a[i].startswith("-"):
        if a[i] in ("-w", "--workdir"):
            wd = a[i + 1]; i += 2
        elif a[i] in ("-e", "--env"):
            kk, _, vv = a[i + 1].partition("="); env[kk] = vv; i += 2
        elif a[i] in ("-u", "--user"):
            i += 2
        else:
            i += 1
    c = find_ctr(a[i])
    if c is None or c["state"] != "running":
        sys.stderr.write("Error response from daemon: No such container: %s\n" % a[i])
        sys.exit(1)
    c["pids"].append(os.getpid())
    save_ctr(c)
    os.chdir(host_path(c["mounts"], wd))
    os.execvpe(a[i + 1], a[i + 1:], {**os.environ, **env})
if cmd == "rm":
    for n in [x for x in a[1:] if not x.startswith("-")]:
        c = find_ctr(n)
        if c is None:
            continue
        for pid in c.get("pids", []):
            kill_tree(pid)
        os.remove(os.path.join(CTR, c["name"] + ".json"))
        print(n)
    sys.exit(0)
if cmd == "commit":
    pos = [x for x in a[1:] if not x.startswith("-")]
    c = find_ctr(pos[0]) if pos else None
    if c is None:
        sys.stderr.write("Error response from daemon: No such container\n")
        sys.exit(1)
    ref = pos[1] if len(pos) > 1 else ""
    if not re.fullmatch(r"[a-z0-9][a-z0-9._/-]*(:[A-Za-z0-9_][A-Za-z0-9_.-]{0,127})?", ref):
        sys.stderr.write("invalid reference format: repository name (%s) must be lowercase\n" % ref)
        sys.exit(1)
    ref = ref if ":" in ref else ref + ":latest"
    jsave("images.json", images() + [ref])
    print("sha256:" + hashlib.sha256(ref.encode()).hexdigest())
    sys.exit(0)
if cmd == "rmi" or (cmd == "image" and a[1:2] in (["rm"], ["remove"])):
    have, rc = images(), 0
    for r in [x for x in a[(1 if cmd == "rmi" else 2):] if not x.startswith("-")]:
        r = r if r in have or ":" in r else r + ":latest"
        if r in have:
            have.remove(r)
        else:
            rc = 1
    jsave("images.json", have)
    sys.exit(rc)
if cmd == "inspect" or (cmd == "image" and a[1:2] == ["inspect"]) or (cmd == "container" and a[1:2] == ["inspect"]):
    names = [x for x in a[(1 if cmd == "inspect" else 2):] if not x.startswith("-") and x != fmt_of(a)]
    out = []
    for n in names:
        c = find_ctr(n)
        if c is not None:
            out.append({"Id": c["id"], "Name": "/" + c["name"], "State": {"Running": c["state"] == "running",
                        "OOMKilled": bool(c["oom"]), "ExitCode": c["exit"] or 0}})
        elif n in images():
            out.append({"Id": "sha256:" + hashlib.sha256(n.encode()).hexdigest(), "RepoTags": [n]})
        else:
            sys.stderr.write("Error: No such object: %s\n" % n)
            sys.exit(1)
    f = fmt_of(a)
    print("\n".join(render(f, x) for x in out) if f else json.dumps(out))
    sys.exit(0)
if cmd == "info":
    obj = {"DockerRootDir": os.path.join(S, "docker-root")}
    f = fmt_of(a)
    print(render(f, obj) if f else json.dumps(obj))
    sys.exit(0)
if cmd == "ps":
    # ps -a [-q] [--filter name=<regex>] [--format '{{.Names}}']: имя у docker с «/» в начале.
    pat = next((v[5:] for k, v in zip(a, a[1:]) if k == "--filter" and v.startswith("name=")), None)
    rows = []
    for fn in sorted(os.listdir(CTR)) if os.path.isdir(CTR) else []:
        try:
            c = json.load(open(os.path.join(CTR, fn)))
        except (OSError, ValueError):
            continue
        if pat is None or re.search(pat, "/" + c["name"]):
            quiet = any(x == "--quiet" or (x[:1] == "-" and x[1:2] != "-" and "q" in x) for x in a)
            rows.append(c["id"] if quiet else c["name"])
    print("\n".join(rows))
    sys.exit(0)
if cmd == "builder" and a[1:2] == ["prune"]:
    open(os.path.join(S, "pruned"), "w").close()
    print("Total reclaimed space: 17.5GB")
    sys.exit(0)
sys.exit(0)
PY

cat > "$T/bin/df" <<'SH'
#!/usr/bin/env bash
printf '%s\n' "$*" >> "$FAKE_STATE/df.log"
kb=524288000
[ -f "$FAKE_STATE/df-kb" ] && kb=$(cat "$FAKE_STATE/df-kb")
[ -f "$FAKE_STATE/pruned" ] && [ -f "$FAKE_STATE/df-kb-pruned" ] && kb=$(cat "$FAKE_STATE/df-kb-pruned")
echo "Filesystem 1024-blocks Used Available Capacity Mounted on"
echo "/dev/md2 $((kb * 2)) $kb $kb 50% /"
SH

cat > "$T/bin/remote-api-stub" <<'PY'
#!/usr/bin/env python3
import json, os, re, shutil, subprocess, sys, time
S = os.environ["FAKE_STATE"]
W, J = os.path.join(S, "remote-work"), os.path.join(S, "jobs")
os.makedirs(W, exist_ok=True); os.makedirs(J, exist_ok=True)
with open(os.path.join(S, "api.log"), "a") as f:
    f.write("\t".join(sys.argv[1:]) + "\n")
# Была ли метка выпуска двери, пока шло задание (метка — только для местных наборов).
if os.path.exists(os.path.join(S, "log", "heavy-slots", "release.mark")):
    open(os.path.join(S, "mark.seen"), "w").close()
a = sys.argv[1:]
cmd = a[0] if a else ""

def flag(n):
    return os.path.exists(os.path.join(S, n))

def nid(kind):
    p = os.path.join(S, "api.%s.n" % kind)
    n = int(open(p).read()) + 1 if os.path.exists(p) else 1
    open(p, "w").write(str(n))
    return "%s-%d" % (kind, n)

def opt(name):
    return a[a.index(name) + 1] if name in a else None

def emit(line):
    sys.stdout.write(line + "\n"); sys.stdout.flush()

def state(jid, st, rc):
    p = os.path.join(J, jid + ".json")
    rec = json.load(open(p)); rec.update(state=st, rc=rc); json.dump(rec, open(p, "w"))

if cmd == "status":
    print(json.dumps({"mem_available_kb": 20480000}))
    sys.exit(0)
if cmd == "work-put":
    wid = nid("w")
    shutil.copytree(a[1], os.path.join(W, wid))
    print(wid)
    sys.exit(0)
if cmd == "work-rm":
    shutil.rmtree(os.path.join(W, a[1]), ignore_errors=True)
    sys.exit(0)
if cmd == "suite":
    spec = json.load(open(opt("--spec")))
    jid = nid("j")
    json.dump({"job_id": jid, "state": "running", "rc": None, "work_id": opt("--work-id"), "spec": spec},
              open(os.path.join(J, jid + ".json"), "w"))
    json.dump(spec, open(os.path.join(S, "spec-%s.json" % jid), "w"), ensure_ascii=False)
    print(jid)
    sys.exit(0)
if cmd == "cancel":
    state(a[1], "killed", None)
    sys.exit(0)
if cmd == "job" and "--follow" not in a:
    rec = json.load(open(os.path.join(J, a[1] + ".json")))
    print(json.dumps({k: rec[k] for k in ("job_id", "state", "rc")}))
    sys.exit(0)
if cmd == "job":
    jid = a[1]
    rec = json.load(open(os.path.join(J, jid + ".json")))
    spec, work = rec["spec"], os.path.join(W, rec["work_id"])
    if flag("refused.disk"):
        emit("\n@@exec1 refused disk free_gb=3.2 need_gb=20")
        state(jid, "failed", 75)
        sys.exit(75)
    rc = 0
    if spec["install"]:
        rc = subprocess.run(["sh", "-c", spec["install"]], cwd=work).returncode
        emit("\n@@exec1 install rc=%d s=0.1" % rc)
    for st in spec["steps"] if rc == 0 else []:
        if "parts" in st:
            out = open(os.path.join(S, "parts-%d.out" % st["n"])).read()
            sys.stdout.write("\n" + out); sys.stdout.flush()
            rc = int(re.findall(r"^@@exec1 step %d rc=(\d+)" % st["n"], out, re.M)[-1])
        else:
            rc = subprocess.run(["sh", "-c", st["cmd"]], cwd=os.path.join(work, st["dir"]),
                                env={**os.environ, **st.get("env", {})}).returncode
            emit("\n@@exec1 step %d rc=%d s=0.1" % (st["n"], rc))
        if rc:
            break
    state(jid, "done" if rc == 0 else "failed", rc)
    sys.exit(rc)
sys.stderr.write("неизвестная подкоманда %r\n" % cmd)
sys.exit(2)
PY
chmod +x "$T/bin/docker" "$T/bin/df" "$T/bin/remote-api-stub"
printf 'MemTotal:       65536000 kB\nMemAvailable:   20480000 kB\n' > "$T/meminfo"

# ── стенд случая ───────────────────────────────────────────────────────────
# Код ветки: w/tests/test_01..07.py и server-checks.yaml; набор vf на proba:base с установкой.
# Шаг части пишет «k|N|файлы» в parts.got и спит part.sleep секунд (3); файл с флагом red.<имя> — строка FAILED и rc 1; итоговая строка — как у pytest.
PART_CMD='echo "часть $PART_K/$PART_N: $PART_FILES"; echo "$PART_K|$PART_N|$PART_FILES|$K" >> "$FAKE_STATE/parts.got"; sleep "$(cat "$FAKE_STATE/part.sleep" 2>/dev/null || echo 3)"; echo "=== short test summary info ==="; red=0; for f in $PART_FILES; do if [ -e "$FAKE_STATE/red.${f##*/}" ]; then echo "FAILED $f::test_x - assert 0"; red=$((red + 1)); fi; done; echo "$red failed, 1 passed in 0.10s"; [ "$red" = 0 ]'
SOLO_CMD='echo "соло $RETRY_ID"; echo "$RETRY_ID" >> "$FAKE_STATE/solo.got"; [ ! -e "$FAKE_STATE/solo-red" ]'
# parts_yaml [max_parallel] [retry_max] [chunk]
parts_yaml() {
    jq -cn --arg c "ls tests/test_*.py" --arg s "$SOLO_CMD" --argjson p "${1:-2}" --argjson r "${2:-5}" --argjson k "${3:-2}" \
        '{collect: $c, chunk: $k, max_parallel: $p, memory: "3g", solo: $s, retry_max: $r}'
}
# checks_yaml <JSON шагов> [поля набора JSON] → server-checks.yaml (JSON — тоже YAML)
checks_yaml() {
    jq -n --argjson st "$1" --argjson x "${2:-{\}}" \
        '{suites: [{name: "vf", base: "proba:base", install: "echo ставлю", manifests: [], stand: "none",
          timeout_s: 60, stall_s: 300, steps: $st} + $x]}'
}
# Команда части — один вызов pytest (подставного: он исполняет PART_BODY): иначе разбор снимет повтор.
printf '#!/bin/sh\nexec sh -c "$PART_BODY"\n' > "$T/bin/pytest"
chmod +x "$T/bin/pytest"
parts_step() {  # $1 = parts, $2 = команда части
    jq -cn --arg c "${2:-pytest \$PART_FILES}" --arg b "$PART_CMD" --argjson p "$1" '[{dir: "w", cmd: $c, env: {K: "v", PART_BODY: $b}, parts: $p}]'
}
plain_step() { jq -cn --arg c "$1" '[{dir: "w", cmd: $c, env: {}}]'; }

# repo <случай> <yaml>: git-репозиторий кода ветки; SHA — его HEAD. Повторный вызов — новый коммит.
repo() {
    local r="$T/$1/repo" i
    mkdir -p "$r/w/tests"
    for i in 1 2 3 4 5 6 7; do printf 'def test_x():\n    assert 1\n' > "$r/w/tests/test_0$i.py"; done
    printf '%s\n' "$2" > "$r/server-checks.yaml"
    date +%s%N > "$r/stamp"
    git -C "$r" init -q 2>/dev/null
    git -C "$r" add -A && git -C "$r" -c user.name=p -c user.email=p@p commit -qm "ветка" >/dev/null
    SHA=$(git -C "$r" rev-parse HEAD)
}

DRIVER='say() { printf "%s\n" "$*"; }
source "$1" || { say "ПРОБА: библиотека не подключилась"; exit 127; }
door_checks_run "$2" proba-vetka ""
say "КОД=$?"'

# start_case <случай>: дверь фоном в своей сессии (SIGINT по умолчанию — python ставит SIG_DFL до
# exec: bash иначе наследует игнор INT фонового задания и ловушка INT не встанет). -k 120: timeout, поймав
# сигнал, добивает дверь KILL через этот срок — короткий рвал бы уборку, которую случай и судит. Ключи окружением:
# MIN_GB (STACK_CHECK_MIN_FREE_GB), PARALLEL (STACK_CHECK_PARALLEL), API (STACK_REMOTE_API_SUITES).
start_case() {
    local st="$T/$1"
    ST=$st
    mkdir -p "$st/log" "$st/docker-root"
    : > "$st/docker.log"
    setsid python3 -c 'import os, signal, sys; signal.signal(signal.SIGINT, signal.SIG_DFL); os.execvp(sys.argv[1], sys.argv[1:])' \
        env -i PATH="$T/bin:/usr/local/bin:/usr/bin:/bin" LC_ALL=C.UTF-8 HOME="$st" FAKE_STATE="$st" \
        PROJECT_NAME=Parts PRODUCT_REPO="$st/repo" LOG_DIR="$st/log" HARNESS_LOG_DIR="$st/log" HARNESS_TASK=- \
        HARNESS_EVENTS_LIB="$EVENTS_LIB" HARNESS_SERVER_CHECKS_PY="$SCPY" \
        STACK_CHECKS_FILE=server-checks.yaml STACK_CHECK_MIN_FREE_MB=1024 STACK_CHECK_UID=1002:1002 \
        STACK_CHECK_MIN_FREE_GB="${MIN_GB:-}" STACK_CHECK_PARALLEL="${PARALLEL:-}" STACK_REMOTE_API_SUITES="${API:-}" \
        STACK_REMOTE_API_CLIENT="$T/bin/remote-api-stub" \
        DEPLOY_CHECK_RUN_ID=proba DEPLOY_CHECK_WORK_ROOT="$st/work" DEPLOY_CHECK_LOG_ROOT="$st/log/door-checks" \
        DEPLOY_CHECK_MEMINFO="$T/meminfo" DEPLOY_CHECK_STALL_POLL_SEC=1 DEPLOY_CHECK_MEM_WAIT_SEC=1 \
        DEPLOY_CHECK_CGROUP_ROOT="$st/cgroup" STACK_CHECK_RETRY_FAILED="${RETRY-20}" STACK_CHECK_HOLD_SLOTS="${HOLD-1}" \
        timeout -k 120 900 bash -c "$DRIVER" parts-proba "$LIB" "$SHA" > "$st/out" 2>&1 < /dev/null &
    CASE_SID=$!
    SIDS+=("$CASE_SID")
}
end_case() {
    local i
    wait "$CASE_SID"
    # После сигнала лидер (timeout) уходит раньше, чем ловушка двери в подоболочке доубирает своё:
    # не добивать сессию, пока она сама не опустеет (до 10 с).
    for i in $(seq 1 600); do pgrep -s "$CASE_SID" >/dev/null || break; sleep 0.1; done
    pkill -KILL -s "$CASE_SID" 2>/dev/null
    OUT=$(cat "$ST/out")
}
run_case() { start_case "$1"; end_case; }

show() { printf '%s\n' "$OUT" | tail -4 | sed 's/^/      | /'; }
has() { grep -qF -- "$2" <<<"$1" && echo да || echo нет; }
yn() { "$@" && echo да || echo нет; }
jqe() { jq -e "$@" >/dev/null 2>&1; }
note() { jq -c "select(.event == \"deploy.checks\") | .data | $1" "$ST/log/deploy-checks.jsonl" 2>/dev/null | tail -1; }
ev_count() { jq -c "select(.event == \"$1\")" "$ST/log/deploy-parts.jsonl" 2>/dev/null | grep -c . || true; }
ev_q() { jq -c "select(.event == \"$1\") | .data | $2" "$ST/log/deploy-parts.jsonl" 2>/dev/null | tail -1; }
dcalls() { jq -c "select(.argv[0] == \"$1\") | .argv" "$ST/docker.log" 2>/dev/null | grep -c . || true; }
part_runs() { jq -c 'select(.argv[0] == "run" and (.argv | index("-d") | not) and (.argv | map(select(startswith("PART_K="))) | length > 0)) | .argv' "$ST/docker.log"; }
solo_runs() { jq -c 'select(.argv[0] == "run" and (.argv | map(select(startswith("RETRY_ID="))) | length > 0)) | .argv' "$ST/docker.log"; }
peak_parallel() {
    python3 - "$ST/parts.trace" <<'PY'
import sys
moves = []
for line in open(sys.argv[1]) if __import__("os").path.exists(sys.argv[1]) else []:
    ev, name, k, rid, t = line.split()
    if k != "-" and rid == "-":
        moves.append((float(t), 1 if ev == "start" else -1))
now = peak = 0
for _, d in sorted(moves, key=lambda m: (m[0], m[1])):
    now += d
    peak = max(peak, now)
print(peak)
PY
}
images_left() { jq -c '[.[] | select(startswith("proba:") | not)]' "$ST/images.json" 2>/dev/null || echo '[]'; }
ctrs_left() { ls "$ST/ctr" 2>/dev/null | wc -l; }
REF=parts-check-proba-vf:parts

echo "--- части, флейк, память, диск, очередь двери проверок ($LIB)"

# ── с. схема parts в server_checks.py ─────────────────────────────────────
# Почему: опечатка в parts (chunk 0, «3G») иначе молча гонит набор одним куском или роняет docker.
echo "── с. server_checks.py: parts принимается и проверяется; шаг без parts — прежний JSON"
mkdir -p "$T/s"
nabory() { printf '%s\n' "$1" > "$T/s/f.yaml"; python3 "$SCPY" наборы "$T/s/f.yaml" 2>"$T/s/err"; }
GOOD=$(jq -c 'del(.retry_max)' <<<"$(parts_yaml)")
J=$(nabory "$(checks_yaml "$(jq -cn --argjson p "$GOOD" --arg c x '[{dir: "w", cmd: $c, parts: $p}, {dir: "w", cmd: $c}]')")")
case_check "с: годные parts — набор принят" да "$([ -n "$J" ] && echo да || echo "нет: $(cat "$T/s/err")")"
case_check "с: parts дошли в JSON шага, retry_max по умолчанию 0" \
    "$(jq -c '. + {retry_max: 0}' <<<"$GOOD" | jq -cS .)" "$(jq -cS '.[0].steps[0].parts' <<<"$J" 2>/dev/null)"
case_check "с: шаг без parts — ровно {cmd, dir, env}" '["cmd","dir","env"]' "$(jq -c '.[0].steps[1] | keys' <<<"$J" 2>/dev/null)"
for bad in 'chunk:0' 'chunk:"2"' 'max_parallel:0' 'memory:"3G"' 'memory:"3"' 'collect:""' 'solo:""' 'retry_max:-1' 'chunk:true' 'lishnij:1'; do
    P=$(jq -c ". + {${bad}}" <<<"$GOOD")
    out=$(nabory "$(checks_yaml "$(jq -cn --argjson p "$P" '[{dir: "w", cmd: "x", parts: $p}]')")"); rc=$?
    case_check "с: parts с $bad — отказ rc 1, причина со словом parts" "1 да" "$rc $(has "$(cat "$T/s/err")" parts)"
done
out=$(nabory "$(checks_yaml "$(jq -cn --argjson p "$GOOD" '[{dir: "w", cmd: "x", parts: $p}]')" '{"stand":"pg-redis"}')"); rc=$?
case_check "с: parts в наборе со стендом pg-redis — отказ" "1 да" "$rc $(has "$(cat "$T/s/err")" parts)"

# ── а. части: commit, collect, параллельно, пик, записка ─────────────────
# Почему: части по очереди в одном контейнере копят память; каждая часть — свой
# контейнер со своим --memory, пик каждой — в записку, близкий к пределу — сигнал.
echo "── а. 7 файлов, chunk 2, max_parallel 2 → 4 части по 2 одновременно, commit/rmi, пики, записка"
repo a "$(checks_yaml "$(parts_step "$(parts_yaml)")")"
echo 40 > "$T/a/part.sleep"  # пик снимается, пока часть жива: под нагрузкой хоста первая проба идёт десятки секунд
echo 2800 > "$T/a/peak.1"; echo 700 > "$T/a/peak.2"; echo 1500 > "$T/a/peak.3"
run_case a
show
case_check "а: код 0, записка success" "КОД=0 \"success\"" "$(grep '^КОД=' <<<"$OUT") $(note .tests)"
case_check "а: commit ровно один, ref строчными $REF" "1 $REF" \
    "$(dcalls commit) $(jq -r 'select(.argv[0] == "commit") | .argv[-1]' "$ST/docker.log" | head -1)"
case_check "а: commit контейнера набора (Parts-check-proba-vf)" да \
    "$(yn jqe 'select(.argv[0] == "commit") | .argv | index("Parts-check-proba-vf")' "$ST/docker.log")"
L=$(jq -c '.argv' "$ST/docker.log")
order=$(python3 -c '
import json, sys
rows = [json.loads(x) for x in sys.stdin if x.strip()]
def at(p):
    return next((i for i, a in enumerate(rows) if p(a)), 10**9)
disc = at(lambda a: a[:2] == ["network", "disconnect"])
com = at(lambda a: a[:1] == ["commit"])
col = at(lambda a: a[:1] == ["exec"] and a[-1:] == ["ls tests/test_*.py"])
part = at(lambda a: a[:1] == ["run"] and any(x.startswith("PART_K=") for x in a))
print("да" if disc < com < part and col < part else "нет: disc %d commit %d collect %d part %d" % (disc, com, col, part))' <<<"$L")
case_check "а: порядок disconnect < commit < части, collect < части" да "$order"
case_check "а: collect — exec в контейнере набора, -w /w/w" да \
    "$(yn jqe 'select(.argv[0] == "exec" and .argv[-1] == "ls tests/test_*.py") | .argv | (index("Parts-check-proba-vf") and index("/w/w"))' "$ST/docker.log")"
case_check "а: частей 4 (ceil 7/2)" 4 "$(part_runs | grep -c .)"
case_check "а: одновременно ровно 2 (max_parallel)" 2 "$(peak_parallel)"
case_check "а: файлы частей — все 7 по разу, ≤ 2 в части, PART_N 4, env шага K" да "$(python3 -c '
import sys
rows = [l.strip().split("|") for l in open(sys.argv[1]) if l.strip()]
files = sorted(f for r in rows for f in r[2].split())
want = ["tests/test_0%d.py" % i for i in range(1, 8)]
ok = files == want and all(len(r[2].split()) <= 2 and r[1] == "4" and r[3] == "v" for r in rows) and sorted(r[0] for r in rows) == ["1", "2", "3", "4"]
print("да" if ok else "нет: %s" % rows)' "$ST/parts.got" 2>/dev/null || echo "нет: частей не было")"
argv_ok=$(part_runs | python3 -c '
import json, sys
bad = []
for line in sys.stdin:
    a = json.loads(line)
    img = a.index("'"$REF"'") if "'"$REF"'" in a else -1
    o = a[1:img]
    def val(k):
        return [o[i + 1] for i, x in enumerate(o) if x == k]
    name = (val("--name") or [""])[0]
    checks = {"образ": img > 0, "--network none": val("--network") == ["none"], "--memory 3g": val("--memory") == ["3g"],
              "--memory-swap 3g": val("--memory-swap") == ["3g"], "--user": val("--user") == ["1002:1002"],
              "--pids-limit 512": val("--pids-limit") == ["512"], "-w /w/w": val("-w") == ["/w/w"],
              "без -d/--rm/--privileged": not ({"-d", "--rm", "--privileged"} & set(o)),
              "имя с префиксом": name.startswith("Parts-check-proba-"),
              "sh -c шага": a[img + 1:img + 3] == ["sh", "-c"] and "PART_FILES" in a[-1]}
    bad += [k for k, v in checks.items() if not v]
print("да" if not bad else "нет: " + ", ".join(sorted(set(bad))))')
case_check "а: docker run части — образ commit, свои пределы, без сети" да "${argv_ok:-нет частей}"
case_check "а: образ набора удалён" "[]" "$(images_left)"
case_check "а: контейнеров не осталось" 0 "$(ctrs_left)"
case_check "а: записка: parts — 4 элемента с полями step,k,peak_mb,limit_mb,s,rc,oom" 4 \
    "$(note '[.suites[0].parts[]? | select(has("step") and has("k") and has("peak_mb") and has("limit_mb") and has("s") and has("rc") and has("oom"))] | length')"
case_check "а: записка: пики частей 1,2,3,4 = 2800,700,1500,100; предел 3072" '[[1,2800,3072],[2,700,3072],[3,1500,3072],[4,100,3072]]' \
    "$(note '[.suites[0].parts[]? | [.k, .peak_mb, .limit_mb]] | sort')"
case_check "а: событие deploy.mem-near-limit — одно, часть 1 (2800 ≥ 0,85×3072)" "1 [1,2800,3072]" \
    "$(ev_count deploy.mem-near-limit) $(ev_q deploy.mem-near-limit '[.k, .peak_mb, .limit_mb]')"

# ── а3. части — те же данные набора, что контейнер набора ─────────────────
# Почему: pids набора — данные продукта: части тяжёлого набора плодят потоки ffmpeg/chromium,
# умолчание 512 роняло fork. Плагин повтора подключён env шага (PYTHONPATH=/dchk), и без
# его каталога в контейнере части pytest не стартовал бы вовсе.
echo "── а3. pids 700 в наборе → --pids-limit 700 у частей; каталог плагина повтора смонтирован в /dchk"
repo a3 "$(checks_yaml "$(parts_step "$(parts_yaml)")" '{"pids": 700}')"
run_case a3
case_check "а3: код 0" "КОД=0" "$(grep '^КОД=' <<<"$OUT")"
case_check "а3: у всех частей --pids-limit 700" "700" "$(part_runs | jq -r '.[(index("--pids-limit") + 1)]' | sort -u | tr '\n' ' ' | sed 's/ $//')"
case_check "а3: у всех частей монтирован /dchk" да "$(part_runs | jq -e -s 'length > 0 and all(.[]; any(.[]; endswith(":/dchk:ro")) and any(.[]; endswith("/rec:/dchk/rec")))' >/dev/null && echo да || echo нет)"
case_check "а: флейков нет — deploy.flake нет, flaky пуст" "0 []" "$(ev_count deploy.flake) $(note '.suites[0].flaky // []')"

# ── а4. вывод соседней части без перевода строки ─────────────────────────
# Почему: pytest печатает точки в одну строку. Маркер кончившейся рядом части приклеивался к ним и
# пропадал: две зелёные части давали «маркеров 1 из 2», error.
echo "── а4. часть 1 печатает точки без перевода строки, пока кончается часть 2 → passed"
PART_CMD_KEEP=$PART_CMD
PART_CMD='if [ "$PART_K" = 1 ]; then printf .......; touch "$FAKE_STATE/dots"; while [ ! -e "$FAKE_STATE/two" ]; do sleep 0.1; done; sleep 6; echo; else while [ ! -e "$FAKE_STATE/dots" ]; do sleep 0.1; done; touch "$FAKE_STATE/two"; fi'
repo a4 "$(checks_yaml "$(parts_step "$(parts_yaml 2 5 4)")")"
PART_CMD=$PART_CMD_KEEP
run_case a4
show
case_check "а4: записка success, частей в ней 2" '"success" 2' "$(note .tests) $(note '.suites[0].parts | length')"

# ── б. флейк: соло зелёный → passed + реестр; повтор кода — счёт 2 ───────
# Почему: соло-зелёный тест не роняет выкат, но не прячется: событие и счёт.
echo "── б. в части красный test_03, соло зелёный → passed, deploy.flake, flaky в записке; второй коммит — счёт 2"
repo b "$(checks_yaml "$(parts_step "$(parts_yaml)")")"
touch "$T/b/red.test_03.py"
run_case b
show
case_check "б: код 0, записка success" "КОД=0 \"success\"" "$(grep '^КОД=' <<<"$OUT") $(note .tests)"
case_check "б: соло ровно по id tests/test_03.py::test_x" "tests/test_03.py::test_x" "$(cat "$ST/solo.got" 2>/dev/null | tr '\n' ' ' | sed 's/ $//')"
solo_ok=$(solo_runs | python3 -c '
import json, sys
rows = [json.loads(l) for l in sys.stdin if l.strip()]
ok = rows and all("'"$REF"'" in a and "--network" in a and a[a.index("--network") + 1] == "none"
                  and not any(x.startswith("PART_K=") for x in a) for a in rows)
print("да" if ok else "нет: %s" % rows)')
case_check "б: соло — docker run из образа commit, без сети, без PART_*" да "$solo_ok"
case_check "б: deploy.flake — одно, id и счёт 1" '1 ["vf","tests/test_03.py::test_x",1]' \
    "$(ev_count deploy.flake) $(ev_q deploy.flake '[.suite, .nodeid, .count_7d]')"
case_check "б: записка: flaky несёт id" '["tests/test_03.py::test_x"]' "$(note '[.suites[0].flaky[]?.nodeid]')"
case_check "б: набор passed" '"passed"' "$(note '.suites[0].result')"
repo b "$(checks_yaml "$(parts_step "$(parts_yaml)")")"
run_case b
case_check "б2: второй коммит — флейк снова, счёт за 7 дней 2" "2 2" "$(ev_count deploy.flake) $(ev_q deploy.flake .count_7d)"

echo "── б3. плагин повтора выключен, флейк части третий запуск подряд → запуск всё равно в журнале флейков"
repo b "$(checks_yaml "$(parts_step "$(parts_yaml)")")"
RETRY="" run_case b
case_check "б3: в журнале запусков три флейка" 3 "$(grep -c 'test_03.py' "$ST/log/door-checks/flaky-runs.jsonl" 2>/dev/null)"
# Почему: флейк, что повторяется каждый запуск, — дефект; зелёным он жил бы без конца.
case_check "б3: третий запуск подряд — failed, флейк назван хроническим" '"failed" да' \
    "$(note '.suites[0].result') $(has "$OUT" 'хронический флейк tests/test_03.py::test_x')"
case_check "б3: зелёное по нему не запомнено (в памяти два прежних)" 2 "$(cat "$ST"/log/door-checks/memo-*.jsonl 2>/dev/null | grep -c .)"

# ── в. соло красный → failed ──────────────────────────────────────────────
echo "── в. соло тоже красный → failed (код красный), флейка нет"
repo v "$(checks_yaml "$(parts_step "$(parts_yaml)")")"
touch "$T/v/red.test_03.py" "$T/v/solo-red"
run_case v
show
case_check "в: записка failure, набор failed" '"failure" "failed"' "$(note .tests) $(note '.suites[0].result')"
case_check "в: соло было" да "$(yn test -s "$ST/solo.got")"
case_check "в: deploy.flake нет" 0 "$(ev_count deploy.flake)"
case_check "в: образ набора удалён и после failed" "[]" "$(images_left)"

# ── в2. id только из сводки pytest ─────────────────────────────────────────
# Почему (И-2): «FAILED x» может напечатать сам тест; краш части без сводки с таким выводом, а соло
# зелёного x красило бы часть — настоящий красный спрятан.
echo "── в2. краш части (rc 139) без сводки, в выводе «FAILED <зелёный тест>» → failed, соло нет"
PART_CMD_KEEP=$PART_CMD
PART_CMD='echo "FAILED tests/test_05.py::test_x - напечатал тест"; echo "FAILED tests/test_06.py::test_x - и это"; exit 139'
repo v2 "$(checks_yaml "$(parts_step "$(parts_yaml)")")"
run_case v2
case_check "в2: набор failed" '"failed"' "$(note '.suites[0].result')"
case_check "в2: соло не было" 0 "$(solo_runs | grep -c .)"
case_check "в2: части были (проба не пуста)" 4 "$(part_runs | grep -c .)"
# Почему: вторая сводка — это и второй вызов pytest в той же команде, чьё красное в последней не названо.
echo "── в3. заголовков сводки два → failed, соло нет"
PART_CMD='h="=== short test summary info ==="; echo "FAILED tests/test_05.py::test_x - напечатал тест"; echo "$h"; echo "FAILED tests/test_06.py::test_x - и заголовок тоже"; echo "$h"; echo "FAILED tests/test_01.py::test_x - assert 0"; echo "1 failed in 0.10s"; exit 1'
repo v3 "$(checks_yaml "$(parts_step "$(parts_yaml 2 5 7)")")"
run_case v3
case_check "в3: набор failed, соло не было" '"failed" 0' "$(note '.suites[0].result') $(solo_runs | grep -c .)"
# Почему: код 2 pytest — прерывание (ошибка сбора): неисполненное соло не докажет.
echo "── в4. код части 2 при годной сводке → failed, соло нет"
PART_CMD='echo "=== short test summary info ==="; echo "FAILED tests/test_01.py::test_x - assert 0"; echo "1 failed in 0.10s"; exit 2'
repo v4 "$(checks_yaml "$(parts_step "$(parts_yaml 2 5 7)")")"
run_case v4
case_check "в4: набор failed, соло не было" '"failed" 0' "$(note '.suites[0].result') $(solo_runs | grep -c .)"
PART_CMD=$PART_CMD_KEEP

echo "── в5. какие выводы pytest дают соло: только прогон, дошедший до конца и названный целиком"
HEAD_LINE='=========================== short test summary info ============================'
ids_of() {  # $1.. = строки вывода части → id через пробел
    printf '%s\n' "$@" > "$T/s/part.out"
    bash -c 'say() { :; }; source "$1"; dchk_failed_ids "$2"' _ "$LIB" "$T/s/part.out" 2>&1 | tr '\n' ' ' | sed 's/ $//'
}
case_check "в5: одна сводка, числа сошлись" "a.py::t" "$(ids_of "$HEAD_LINE" 'FAILED a.py::t - assert 0' '1 failed, 3 passed in 0.12s')"
case_check "в5: итог в рамке и с часами" "a.py::t" "$(ids_of "$HEAD_LINE" 'FAILED a.py::t' '=================== 1 failed, 2 warnings in 75.02s (0:01:15) ===================')"
case_check "в5: FAILED и ERROR разных тестов" "a.py::t b.py::t" "$(ids_of "$HEAD_LINE" 'FAILED a.py::t' 'ERROR b.py::t' '1 failed, 1 error in 1.00s')"
case_check "в5: тест упал и на разборке — id один" "a.py::t" "$(ids_of "$HEAD_LINE" 'FAILED a.py::t' 'ERROR a.py::t' '1 failed, 1 error in 1.00s')"
case_check "в5: зелёный вызов pytest перед красным" "a.py::t" "$(ids_of '4 passed in 0.50s' "$HEAD_LINE" 'FAILED a.py::t' '1 failed in 0.12s')"
case_check "в5: -x — остальное не шло" "" "$(ids_of "$HEAD_LINE" 'FAILED a.py::t' '!!!!!!!!!!!!!!!!!!! stopping after 1 failures !!!!!!!!!!!!!!!!!!!' '1 failed in 0.12s')"
case_check "в5: ошибка сбора" "" "$(ids_of "$HEAD_LINE" 'ERROR b.py' '!!!!!!!!!!!! Interrupted: 1 error during collection !!!!!!!!!!!!' '1 error in 0.12s')"
case_check "в5: упавших больше, чем названо" "" "$(ids_of "$HEAD_LINE" 'FAILED a.py::t' '3 failed in 0.12s')"
case_check "в5: красный вызов pytest без сводки перед этим" "" "$(ids_of '2 failed in 0.50s' "$HEAD_LINE" 'FAILED a.py::t' '1 failed in 0.12s')"
case_check "в5: два красных вызова pytest, обе сводки целы" "" "$(ids_of "$HEAD_LINE" 'FAILED a.py::t' '1 failed in 0.12s' "$HEAD_LINE" 'FAILED b.py::t' '1 failed in 0.12s')"
case_check "в5: итоговой строки нет" "" "$(ids_of "$HEAD_LINE" 'FAILED a.py::t')"
case_check "в5: порог покрытия из конфига не взят" "" "$(ids_of 'FAIL Required test coverage of 90% not reached. Total coverage: 14.29%' "$HEAD_LINE" 'FAILED a.py::t' '1 failed in 0.12s')"
case_check "в5: то же словами pytest-cov 7" "" "$(ids_of 'ERROR: Coverage failure: total of 14 is less than fail-under=90' "$HEAD_LINE" 'FAILED a.py::t' '1 failed in 0.12s')"

# ── в6. в команде части не один pytest ────────────────────────────────────
# Почему: код 1 линтера рядом с флейком соло принимало за упавшие тесты, и дверь отвечала 0.
echo "── в6. линтер красный и флейк в одной команде → failed, соло нет"
repo v6 "$(checks_yaml "$(parts_step "$(parts_yaml 2 5 7)" 'rc=0; false || rc=1; pytest $PART_FILES || rc=1; exit $rc')")"
touch "$T/v6/red.test_01.py"
run_case v6
case_check "в6: набор failed, соло не было, причина названа" '"failed" 0 да' "$(note '.suites[0].result') $(solo_runs | grep -c .) $(has "$OUT" 'не один pytest')"
# Почему: слово разбора идёт в stderr мимо say, и в deploy.log у красного набора его нет.
SAID='повтора упавших тестов не было'
case_check "в6: дверь сказала у красного набора, что повтора не было" 1 "$(grep -cF "шаг 1: $SAID" <<<"$OUT")"

# ── г. красных больше retry_max — без соло ────────────────────────────────
# retry_max — на часть: chunk 7 кладёт все файлы в одну часть, и в её выводе три id.
echo "── г. три красных в одной части при retry_max 2 → failed без соло"
repo g "$(checks_yaml "$(parts_step "$(parts_yaml 2 2 7)")")"
touch "$T/g/red.test_01.py" "$T/g/red.test_04.py" "$T/g/red.test_06.py"
run_case g
case_check "г: набор failed" '"failed"' "$(note '.suites[0].result')"
case_check "г: соло не было" 0 "$(solo_runs | grep -c .)"
case_check "г: команда годна для повтора — слова «$SAID» нет" 0 "$(grep -cF "$SAID" <<<"$OUT")"
case_check "г: часть была одна (проба не пуста)" 1 "$(part_runs | grep -c .)"

# ── д. OOM части → error с пиком, без соло ────────────────────────────────
# Почему: OOM — не «код красный»: судить о коде нельзя; причина называет часть и пик.
echo "── д. часть 2 убита OOM → error «OOM части 2 (пик 3072 из 3072 МБ)», соло нет"
repo d "$(checks_yaml "$(parts_step "$(parts_yaml)")")"
touch "$T/d/oom.2"; echo 3072 > "$T/d/peak.2"
run_case d
show
case_check "д: записка error, набор error" '"error" "error"' "$(note .tests) $(note '.suites[0].result')"
case_check "д: причина «OOM части 2 (пик 3072 из 3072 МБ)»" да "$(has "$OUT" 'OOM части 2 (пик 3072 из 3072 МБ)')"
case_check "д: соло не было (хоть FAILED в выводе)" 0 "$(solo_runs | grep -c .)"
case_check "д: записка: у части 2 oom" да "$(grep -qE '^(true|1)$' <<<"$(note '[.suites[0].parts[]? | select(.k == 2) | .oom] | .[0]')" && echo да || echo нет)"
case_check "д: образ набора удалён, контейнеров нет" "[] 0" "$(images_left) $(ctrs_left)"

# Почему: ядро убило потомка, а команда части вернула 0. Записанный в память, такой шаг сделал бы
# повтор того же кода зелёным без единого прогона.
echo "── д2. часть 2: код 0 и OOM → error; повтор того же кода — снова прогон и error"
repo d2 "$(checks_yaml "$(parts_step "$(parts_yaml)")")"
touch "$T/d2/oom0.2"; echo 3072 > "$T/d2/peak.2"
run_case d2
case_check "д2: первый прогон — error, причина OOM" '"error" да' "$(note .tests) $(has "$OUT" 'OOM части 2')"
run_case d2
show
case_check "д2: повтор — error, из памяти ничего" '"error" 0' "$(note .tests) $(note '.suites[0].remembered | length')"
echo "── д3. соло: код 0 и OOM → часть красная, флейка нет"
repo d3 "$(checks_yaml "$(parts_step "$(parts_yaml)")")"
touch "$T/d3/red.test_03.py" "$T/d3/oom0.solo"
run_case d3
case_check "д3: соло было, набор failed, флейка нет" '1 "failed" 0' "$(solo_runs | grep -c .) $(note '.suites[0].result') $(ev_count deploy.flake)"

# ── е. диск: мало → builder prune → хватает ──────────────────────────────
# Почему: кэш сборки — первое, что можно снять без потери данных (И-1).
echo "── е. 5 ГБ при пороге 20 → builder prune -f → 30 ГБ → passed"
repo e "$(checks_yaml "$(plain_step 'echo шаг')")"
echo $((5 * 1048576)) > "$T/e/df-kb"; echo $((30 * 1048576)) > "$T/e/df-kb-pruned"
MIN_GB=20 run_case e
show
case_check "е: код 0" "КОД=0" "$(grep '^КОД=' <<<"$OUT")"
case_check "е: builder prune -f ровно раз" 1 "$(jq -c 'select(.argv[0:2] == ["builder","prune"] and ((.argv | index("-f")) or (.argv | index("--force"))))' "$ST/docker.log" | grep -c .)"
case_check "е: иных prune и -a нет" 0 "$(jq -c 'select((.argv | index("prune")) and (.argv[0] != "builder" or (.argv | index("-a")) or (.argv | index("--all"))))' "$ST/docker.log" | grep -c .)"
case_check "е: df мерил DockerRootDir дважды" 2 "$(grep -cF "$ST/docker-root" "$ST/df.log" 2>/dev/null || echo 0)"
case_check "е: prune до docker run" да "$(jq -sr 'map(.argv) | (map(.[0:2] == ["builder","prune"]) | index(true)) as $p | (map(.[0] == "run") | index(true)) as $r | if $p != null and $r != null and $p < $r then "да" else "нет" end' "$ST/docker.log")"

echo "── е2. 5 ГБ, после prune 6 → error «диск: свободно 6… ГБ, нужно 20», docker run не звался"
repo e2 "$(checks_yaml "$(plain_step 'echo шаг')")"
echo $((5 * 1048576)) > "$T/e2/df-kb"; echo $((6 * 1048576)) > "$T/e2/df-kb-pruned"
MIN_GB=20 run_case e2
show
case_check "е2: записка error" '"error"' "$(note .tests)"
case_check "е2: причина «диск: свободно 6»" да "$(has "$OUT" 'диск: свободно 6')"
case_check "е2: причина «нужно 20»" да "$(has "$OUT" 'нужно 20')"
case_check "е2: docker run не звался" 0 "$(dcalls run)"

# ── ж. побайтно прежнее: нет parts, ключи пусты ──────────────────────────
echo "── ж. шаг без parts, STACK_CHECK_MIN_FREE_GB пуст → ни commit/rmi/info/builder, ни df, запись набора прежняя"
repo zh "$(checks_yaml "$(plain_step 'echo шаг')")"
run_case zh
case_check "ж: код 0" "КОД=0" "$(grep '^КОД=' <<<"$OUT")"
case_check "ж: ни commit, rmi, info, builder" "0 0 0 0" "$(dcalls commit) $(dcalls rmi) $(dcalls info) $(dcalls builder)"
case_check "ж: df не звался" нет "$(yn test -s "$ST/df.log")"
# flaky — список флейков плагина повтора, он в записке и без частей.
case_check "ж: запись набора — прежние ключи" '["flaky","log","name","passed","remembered","result","seconds","skipped"]' "$(note '.suites[0] | keys')"
case_check "ж: deploy-parts.jsonl нет" нет "$(yn test -e "$ST/log/deploy-parts.jsonl")"

# ── з. очередь: метка выпуска на время наборов ───────────────────────────
# Почему: выкат и тяжёлые прогоны помощников — одна очередь: пока идут наборы, heavy-slot.sh не
# выдаёт новых мест (настоящий heavy-slot.sh на LOG_DIR случая). Метка снимается и по сигналу.
HS_STEP='touch "$FAKE_STATE/step.started"; while [ ! -e "$FAKE_STATE/go" ]; do sleep 0.2; done; echo дождался'
heavy_try() {  # $1 = случай, $2 = секунд → код heavy-slot.sh (124 — места не дал)
    local st="$T/$1"
    mkdir -p "$st/hs"
    printf 'LOG_DIR="%s"\n' "$st/log" > "$st/hs/install.conf"
    printf 'HEAVY_SLOTS=2\n' > "$st/hs/harness.conf"
    echo '0::/system.slice/proba.service' > "$st/hs/cgroup-off"
    rm -f "$st/slot.ran"
    env -i PATH=/usr/local/bin:/usr/bin:/bin HOME="$st" LC_ALL=C.UTF-8 LOG_DIR="$st/log" HARNESS_TASK=- \
        HARNESS_INSTALL_CONF="$st/hs/install.conf" HARNESS_CONF="$st/hs/harness.conf" \
        HARNESS_CHECKS_SLICE_CGROUP_FILE="$st/hs/cgroup-off" \
        timeout "$2" bash "$LIVE/heavy-slot.sh" -- touch "$st/slot.ran" 2>"$st/hs/err" </dev/null
}
wait_file() { local i; for i in $(seq 1 6000); do [ -e "$1" ] && return 0; sleep 0.1; done; return 1; }
MARK_OF() { printf '%s/log/heavy-slots/release.mark' "$T/$1"; }

echo "── з. пока набор идёт — метка выпуска жива, heavy-slot.sh места не даёт; по концу — снята, место есть"
repo z "$(checks_yaml "$(plain_step "$HS_STEP")")"
start_case z
wait_file "$T/z/step.started"
owner=$(env -u HARNESS_RELEASE_MARK LOG_DIR="$T/z/log" bash -c 'source "$1"; release_mark_owner' _ "$LIVE/lib/release_mark.sh" 2>/dev/null) || owner=""
case_check "з: во время набора метка выпуска жива" да "$([ -n "$owner" ] && echo да || echo нет)"
heavy_try z 20; rc=$?
case_check "з: heavy-slot.sh новой заявке места не дал (20 с)" "124 нет" "$rc $(yn test -e "$T/z/slot.ran")"
case_check "з: heavy-slot.sh назвал выпуск" да "$(has "$(cat "$T/z/hs/err")" 'идёт выпуск')"
touch "$T/z/go"
end_case
case_check "з: код 0" "КОД=0" "$(grep '^КОД=' <<<"$OUT")"
case_check "з: по концу метка снята" нет "$(yn test -e "$(MARK_OF z)")"
case_check "з: по концу снята и метка здешней работы" 0 "$(find "$T/z/log/heavy-slots" -name 'release.mark.local*' | wc -l)"
heavy_try z 90; rc=$?
case_check "з: после — место дано" "0 да" "$rc $(yn test -e "$T/z/slot.ran")"

echo "── з4. STACK_CHECK_HOLD_SLOTS пуст → метки выпуска нет, пул помощников прежний"
repo z4 "$(checks_yaml "$(plain_step "$HS_STEP")")"
HOLD="" start_case z4
wait_file "$T/z4/step.started"
case_check "з4: метки во время набора нет" нет "$(yn test -e "$(MARK_OF z4)")"
touch "$T/z4/go"
end_case
case_check "з4: код 0" "КОД=0" "$(grep '^КОД=' <<<"$OUT")"

for sig in TERM INT; do
    c=z-$sig
    echo "── $c. SIG$sig двери посреди набора → метка снята, контейнер набора убран"
    repo "$c" "$(checks_yaml "$(plain_step "$HS_STEP")")"
    start_case "$c"
    case_check "$c: набор начат" да "$(yn wait_file "$T/$c/step.started")"
    had=$(yn test -e "$(MARK_OF "$c")")
    kill -"$sig" -- "-$CASE_SID" 2>/dev/null
    end_case
    case_check "$c: метка была во время набора" да "$had"
    case_check "$c: метка снята после SIG$sig" нет "$(yn test -e "$(MARK_OF "$c")")"
    case_check "$c: контейнер набора убран" 0 "$(ctrs_left)"
done

echo "── з3. SIGTERM двери посреди частей → контейнеры частей и набора убраны, образ набора снят, метка снята"
PART_CMD_KEEP=$PART_CMD
PART_CMD='touch "$FAKE_STATE/step.started"; while [ ! -e "$FAKE_STATE/go" ]; do sleep 0.2; done'
repo z3 "$(checks_yaml "$(parts_step "$(parts_yaml)")")"
PART_CMD=$PART_CMD_KEEP
start_case z3
wait_file "$T/z3/step.started"
had=$(ls "$T/z3/ctr" 2>/dev/null | grep -c -- '-p[0-9]' || true)
kill -TERM -- "-$CASE_SID" 2>/dev/null
end_case
case_check "з3: части шли во время сигнала" да "$([ "${had:-0}" -ge 1 ] && echo да || echo нет)"
case_check "з3: контейнеров не осталось, образ набора снят" "0 []" "$(ctrs_left) $(images_left)"
case_check "з3: метка снята" нет "$(yn test -e "$(MARK_OF z3)")"

echo "── з2. чужая живая метка выпуска (выпуск харнеса) → дверь её не трогает"
repo z2 "$(checks_yaml "$(plain_step "$HS_STEP")")"
mkdir -p "$T/z2/log/heavy-slots"
setsid sleep 120 </dev/null >/dev/null 2>&1 &
FOREIGN=$!
SIDS+=("$FOREIGN")
fstart=$(bash -c 'source "$1"; release_pid_start "$2"' _ "$LIVE/lib/release_mark.sh" "$FOREIGN")
printf '%s %s\n' "$FOREIGN" "$fstart" > "$(MARK_OF z2)"
start_case z2
wait_file "$T/z2/step.started"
heavy_try z2 20; rc=$?
case_check "з2: идёт и выпуск, и местный набор двери — новой заявке места нет (20 с)" "124 нет" "$rc $(yn test -e "$T/z2/slot.ran")"
touch "$T/z2/go"
end_case
heavy_try z2 90; rc=$?
case_check "з2: набор кончился, выпуск идёт — место дано" "0 да" "$rc $(yn test -e "$T/z2/slot.ran")"
case_check "з2: код 0" "КОД=0" "$(grep '^КОД=' <<<"$OUT")"
case_check "з2: чужая метка цела" "$FOREIGN $fstart" "$(cat "$(MARK_OF z2)" 2>/dev/null)"
kill "$FOREIGN" 2>/dev/null

# ── и. удалённый режим (API) ─────────────────────────────────────────────
# Почему: одна логика — на втором сервере части и соло гонит служба, дверь судит её маркеры так же, как
# свои: те же записка, события и слова.
echo "── и. API: parts в спеке; маркеры part/solo/flaky → passed, deploy.flake, mem-near-limit, записка"
repo i "$(checks_yaml "$(parts_step "$(parts_yaml)")")"
cat > "$T/i/parts-1.out" <<'OUT'
часть 1
@@exec1 part 1.1/2 rc=0 s=3.0 peak_mb=2800 limit_mb=3072 oom=0
FAILED tests/test_03.py::test_x - assert 0
@@exec1 solo 1.2 tests/test_03.py::test_x rc=0
@@exec1 flaky tests/test_03.py::test_x
@@exec1 part 1.2/2 rc=0 s=3.0 peak_mb=500 limit_mb=3072 oom=0
@@exec1 step 1 rc=0 s=6.0
OUT
API=vf run_case i
show
case_check "и: код 0, записка success" "КОД=0 \"success\"" "$(grep '^КОД=' <<<"$OUT") $(note .tests)"
case_check "и: parts ушли в спеку шага как есть" "$(parts_yaml | jq -cS .)" "$(jq -cS '.steps[0].parts' "$T/i"/spec-j-1.json 2>/dev/null)"
case_check "и: локального docker run нет" 0 "$(dcalls run)"
# Почему: все наборы на втором сервере — здешние места помощников держать незачем.
case_check "и: метки выпуска не было (наборов здесь нет)" нет "$(yn test -e "$T/i/mark.seen")"
case_check "и: deploy.flake с id, счёт 1" '1 ["vf","tests/test_03.py::test_x",1]' \
    "$(ev_count deploy.flake) $(ev_q deploy.flake '[.suite, .nodeid, .count_7d]')"
case_check "и: deploy.mem-near-limit по части 1" '1 [1,2800,3072]' \
    "$(ev_count deploy.mem-near-limit) $(ev_q deploy.mem-near-limit '[.k, .peak_mb, .limit_mb]')"
case_check "и: записка: parts по маркерам" '[[1,2800,3072],[2,500,3072]]' "$(note '[.suites[0].parts[]? | [.k, .peak_mb, .limit_mb]] | sort')"
case_check "и: записка: flaky" '["tests/test_03.py::test_x"]' "$(note '[.suites[0].flaky[]?.nodeid]')"

echo "── и2. API: часть с oom=1 → error «OOM части 2 (пик 3072 из 3072 МБ)»"
repo i2 "$(checks_yaml "$(parts_step "$(parts_yaml)")")"
cat > "$T/i2/parts-1.out" <<'OUT'
@@exec1 part 1.1/2 rc=0 s=3.0 peak_mb=900 limit_mb=3072 oom=0
Killed
@@exec1 part 1.2/2 rc=137 s=3.0 peak_mb=3072 limit_mb=3072 oom=1
@@exec1 step 1 rc=137 s=6.0
OUT
API=vf run_case i2
show
case_check "и2: записка error" '"error"' "$(note .tests)"
case_check "и2: причина «OOM части 2 (пик 3072 из 3072 МБ)»" да "$(has "$OUT" 'OOM части 2 (пик 3072 из 3072 МБ)')"

echo "── и5. API: часть с rc=0 oom=1 при зелёном маркере шага → error и на повторе"
repo i5 "$(checks_yaml "$(parts_step "$(parts_yaml)")")"
cat > "$T/i5/parts-1.out" <<'OUT'
@@exec1 part 1.1/2 rc=0 s=3.0 peak_mb=900 limit_mb=3072 oom=0
@@exec1 part 1.2/2 rc=0 s=3.0 peak_mb=3072 limit_mb=3072 oom=1
@@exec1 step 1 rc=0 s=6.0
OUT
API=vf run_case i5
case_check "и5: первый прогон — error" '"error"' "$(note .tests)"
API=vf run_case i5
case_check "и5: повтор — error, из памяти ничего" '"error" 0' "$(note .tests) $(note '.suites[0].remembered | length')"

echo "── и3. API: служба отказала по диску (refused, rc 75) → error со словом «диск», нужно 20"
repo i3 "$(checks_yaml "$(parts_step "$(parts_yaml)")")"
touch "$T/i3/refused.disk"
API=vf run_case i3
show
case_check "и3: записка error" '"error"' "$(note .tests)"
case_check "и3: причина про диск второго сервера: «диск», «3.2», «20»" "да да да" \
    "$(has "$OUT" 'диск') $(has "$OUT" '3.2') $(has "$OUT" 'нужно 20')"

echo "── и4. API: здесь диска мало (1 ГБ при пороге 20) → набор второго сервера идёт, здесь prune нет"
repo i4 "$(checks_yaml "$(plain_step 'echo шаг')")"
echo 1048576 > "$T/i4/df-kb"
API=vf MIN_GB=20 run_case i4
case_check "и4: код 0" "КОД=0" "$(grep '^КОД=' <<<"$OUT")"
case_check "и4: здесь builder prune нет" 0 "$(dcalls builder)"

# ── к. наборы с частями разом ────────────────────────────────────────────
# Почему: уборка набора vf по началу имени «…-vf-» снесла бы контейнер идущего рядом vf-dva, а
# общий каталог частей смешал бы их вывод и пики.
echo "── к. vf (части) и vf-dva (долгий шаг) разом, STACK_CHECK_PARALLEL=2 → оба passed"
repo k "$(checks_yaml "$(parts_step "$(parts_yaml 2 5 4)")" | jq --argjson st "$(plain_step 'sleep 14; echo дошёл')" '.suites += [.suites[0] + {name: "vf-dva", steps: $st}]')"
PARALLEL=2 run_case k
show
case_check "к: оба passed, success" '"success" [["vf","passed"],["vf-dva","passed"]]' "$(note .tests) $(note '[.suites[] | [.name, .result]] | sort')"
case_check "к: шли разом (vf-dva кончился после частей vf)" да "$(yn grep -q '^дошёл$' "$ST/log/door-checks/${SHA:0:8}-vf-dva.log")"
case_check "к: контейнеров и образов нет" "0 []" "$(ctrs_left) $(images_left)"

echo "DOOR-CHECKS-PARTS: случаев $CASES_PATHS, неудач $CASES_FAILED"
[ "$CASES_FAILED" = 0 ]
