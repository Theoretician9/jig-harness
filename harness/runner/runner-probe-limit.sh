#!/usr/bin/env bash
# runner-probe-limit.sh — проба итога «предел» (спека runner §7.5, §3.2): коробка,
# снятая RuntimeMaxSec, всё равно получает results/<id>/итог.json с исходом «предел».
#
#   --live   от root на сервере с установленным runner (systemd-run, runner-s1).
#
# Только живьём: SERVICE_RESULT=timeout ставит systemd, цепочка стенда runner-job
# даёт лишь success/exit-code. Свойства коробки — из unit_command runner-job
# (PROBE_LIMIT_JOB, иначе соседний, иначе установленный), чтобы проба судила сам
# механизм; ExecStartPre снят (сбор не зависит от подготовки), ExecStart — сон
# дольше предела, RuntimeMaxSec=3, /srv/runner — свой корень в /tmp. Корень стенда
# прячется от коробки так же, как /srv/runner: /tmp коробки — её run/<id>/tmp.
# Стенд остаётся в /tmp (путь печатается): проба ничего не удаляет.
#
# Код 0 — итог есть, исход «предел»; 1 — нет; 2 — не те доводы.
set -uo pipefail

[ "${1:-}" = --live ] && [ $# = 1 ] || { echo "runner-probe-limit: ждали --live" >&2; exit 2; }

HERE=$(dirname "$(readlink -f "$0")")
JOB="${PROBE_LIMIT_JOB:-$HERE/runner-job}"
[ -f "$JOB" ] || JOB=/usr/local/sbin/runner-job
ID="probe-limit-$$-$(date +%s)"
ROOT=$(mktemp -d /tmp/runner-probe-limit.XXXXXX)
chmod 755 "$ROOT"
mkdir -p "$ROOT"/{jobs,results,slots,conf,repo} "$ROOT/run/$ID"/{w,log,state,tmp,shm,out,etc-harness}
echo "RUNNER_RESULT_MAX_MB: 1" > "$ROOT/conf/runner.yaml"
cat > "$ROOT/jobs/$ID" <<EOF
{"id": "$ID", "вид": "ворота", "основа": "0", "предмет": "0", "база": "0", "пакет": "0",
 "паспорт": {"sha": "0"}, "ступени": [], "потолки_с": {"сон": 1}, "среда": {}}
EOF
echo "$ID" > "$ROOT/slots/s1"

mapfile -t CMD < <(python3 - "$JOB" "$ID" "$ROOT" "$ROOT/jobs/$ID" <<'PY'
import importlib.machinery, importlib.util, json, sys
path, run_id, root, job_path = sys.argv[1:]
loader = importlib.machinery.SourceFileLoader("runner_job", path)
module = importlib.util.module_from_spec(importlib.util.spec_from_loader("runner_job", loader))
loader.exec_module(module)
job = json.load(open(job_path, encoding="utf-8"))
command = module.unit_command(run_id, 1, job)[:-2]  # без «runner-run <id>»
for arg in command:
    if arg.startswith("--property=ExecStartPre="):
        continue
    if arg.startswith("--property=RuntimeMaxSec="):
        arg = "--property=RuntimeMaxSec=3"
    print(arg.replace("/srv/runner", root))
print(f"--setenv=RUNNER_STAND_ROOT={root}")
print("/bin/sleep")
print("30")
PY
)
[ "${#CMD[@]}" -gt 3 ] || { echo "ПРОБА КРАСНАЯ: команда юнита не собрана из $JOB"; exit 1; }

echo "стенд: $ROOT  юнит: runner-$ID  runner-job: $JOB"
t0=$(date +%s.%N)
"${CMD[@]}" || { echo "ПРОБА КРАСНАЯ: systemd-run отказал"; exit 1; }
VERDICT="$ROOT/results/$ID/итог.json"
for _ in $(seq 1 40); do [ -f "$VERDICT" ] && break; sleep 0.5; done
outcome=$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["исход"])' "$VERDICT" 2>/dev/null)
echo "итог через $(python3 -c "import time; print(round(time.time()-$t0, 1))") с, исход «${outcome:-нет итога}»"
if [ "$outcome" = предел ]; then echo "ПРОБА ЗЕЛЁНАЯ"; exit 0; fi
journalctl -u "runner-$ID" --no-pager -n 5 -o cat 2>/dev/null | sed 's/^/  журнал: /'
echo "ПРОБА КРАСНАЯ: нет итога «предел»"
exit 1
