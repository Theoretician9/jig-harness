#!/usr/bin/env bash
# Проба-контракт: быстрые ворота хакатона (gates.sh --хакатон) и выкат в режиме.
#
# Исполнитель D. Файлы: scripts/gates.sh, harness/config/gates-hackathon.yaml
# (новый), scripts/deploy.sh. Спека: docs/specs/2026-10-28-режим-хакатон.md
# (строка «Ворота» и «Выкат» таблицы; И-2, И-3 не снимаются).
#
# КОНТРАКТ gates.sh --хакатон:
#   * Состав — ДАННЫЕ: harness/config/gates-hackathon.yaml, форма
#         checks:
#           - name: секреты
#             cmd: bash scripts/check-secrets.sh "$ROOT"
#     cmd исполняется из корня дерева (ROOT, как у прочих проверок) через
#     функцию «проверка» (lib/gates_check.sh): проверка "<name>" bash -c "<cmd>".
#   * Обязательные имена и чем они судят (подстрока cmd):
#       секреты        — check-secrets.sh
#       сторож команд  — test_guard_bash.py
#       имена файлов   — check-file-names.py
#       схема карты    — pre-commit-gate.sh --devmap-only
#       синтаксис      — .py/.sh, изменённые против HEAD (индекс и рабочее
#                        дерево): битый файл — красный
#   * Идут ТОЛЬКО проверки файла: строки «ок · / ПЛОХО · / жёлтый · <имя>» в
#     выводе — ровно имена из yaml, каждая один раз. Замысел — прогон ≤ 180 с на свободной машине: дольше — сигнал
#     «СРОК» в выводе, а не красная (нагрузку соседей проба не судит); красная —
#     зависший прогон, предел HANG_SECS.
#   * Итог в $LOG_DIR/ворота-итог.jsonl с "режим":"хакатон" (не «обычный»:
#     быстрый прогон не годится за полный). Код выхода — число красных.
#   * Список checks пуст (checks: []), ключа нет или файл не читается —
#     ОТКАЗ: код ≠ 0, ни одной строки проверки, в выводе слово «отказ».
#     Строка итога в ворота-итог.jsonl при отказе либо не пишется, либо несёт
#     красных > 0 — «зелёных 0, красных 0» за прогон не годится.
#   * «имена файлов» и «синтаксис» на ПУСТОМ наборе изменений (в выкате дерево
#     чистое и индекс пуст) — не доказательство: последней строкой вывода
#     проверка печатает «изменений нет» (её видно в строке «ок · <имя> — …»).
#     На непустом наборе этих слов в строке нет (например «проверено
#     файлов: N»): иначе «изменений нет» печаталось бы всегда и ничего не
#     различало.
#
# КОНТРАКТ deploy.sh (спека эталонного выката §5.4, Г3):
#   * Выкат продукта не судит харнес: ни hackathon.py (карта харнеса), ни
#     gates.sh (ворота харнеса) он не зовёт — ни в режиме хакатона, ни вне его.
#     Красные ворота харнеса выкат продукта не останавливают: это ворота другой
#     части. Проверки продукта в режиме — набор продукта, не ворота харнеса.
#   * Откат на :previous при мёртвом health и живой смоук — как были.
#
# Стенд свой: копия отслеживаемых файлов scripts/ и harness/ в tmp-репозитории,
# своя карта-образец, LOG_DIR стенда; для выката — паспорт, harness.conf,
# подставной docker и заглушки hackathon.py/gates.sh, как в
# scripts/test_deploy_product.sh. Боевые карта, журналы ворот и выкат не
# трогаются. Секрет для посева собирается в момент прогона, в тексте пробы его нет.
# Дверь мутаций: HACKATHON_PROBE_SRC — корень судимого дерева (копия проекта).
set -uo pipefail
export LC_ALL=C.UTF-8

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SRC="$(cd "${HACKATHON_PROBE_SRC:-$HERE/..}" && pwd)"
# shellcheck disable=SC1091
source "$HERE/lib/selftest_cases.sh"
. "$HERE/lib/probe_stand.sh"

STAND=$(mktemp -d -t proba-hackathon-gates-XXXXXX)
DECOY=""
trap '[ -n "$DECOY" ] && kill "$DECOY" 2>/dev/null; rm -rf "$STAND"' EXIT
TODAY=$(date +%F)

# ── часть 1: состав быстрых ворот — разбором yaml ────────────────────────────
echo "── 1. состав harness/config/gates-hackathon.yaml ──"
SPEC="$SRC/harness/config/gates-hackathon.yaml"
python3 - "$SPEC" > "$STAND/spec.tsv" 2>"$STAND/spec.err" <<'PY'
import sys, yaml
data = yaml.safe_load(open(sys.argv[1], encoding="utf-8")) or {}
for item in data.get("checks") or []:
    print(f"{item.get('name', '')}\t{item.get('cmd', '')}")
PY
NAMES=$(cut -f1 "$STAND/spec.tsv" | sed '/^$/d')
case_check "yaml разобран, проверок > 0" "да" "$([ -n "$NAMES" ] && echo да || echo нет)"
cmd_of() { awk -F'\t' -v n="$1" '$1 == n { print $2 }' "$STAND/spec.tsv"; }
for pair in "секреты|check-secrets.sh" "сторож команд|test_guard_bash.py" \
            "имена файлов|check-file-names.py" "схема карты|pre-commit-gate.sh --devmap-only" \
            "синтаксис|"; do
    name="${pair%%|*}"; needle="${pair#*|}"
    cmd="$(cmd_of "$name")"
    case_check "проверка «$name» есть${needle:+ и зовёт $needle}" "да" \
        "$([ -n "$cmd" ] && printf '%s' "$cmd" | grep -qF -- "$needle" && echo да || echo нет)"
done

# ── стенд ворот: копия отслеживаемых файлов, своя карта, свой git ────────────
TREE="$STAND/tree"
mkdir -p "$TREE" "$STAND/log"
if git -C "$SRC" rev-parse --git-dir >/dev/null 2>&1; then
    # Отслеживаемые и новые неигнорируемые: исполнитель гоняет пробу до коммита.
    (cd "$SRC" && git ls-files -z --cached --others --exclude-standard -- scripts harness .gitignore .claude/settings.json \
        | tar --null -T - -cf -) | tar -xf - -C "$TREE"
else
    cp -r "$SRC/scripts" "$SRC/harness" "$TREE/"
    mkdir -p "$TREE/.claude"
    cp "$SRC/.claude/settings.json" "$TREE/.claude/"
fi
cat > "$TREE/dev-map.yaml" <<EOF
version: 1
queue: []
layers:
  - { id: infra, label: "Инфра", color: "#5aa06a" }
lines:
  - id: core
    layer: infra
    name: "Ядро"
    tasks:
      - id: hr.proba
        status: wip
        title: "Карта стенда"
        summary: "образец пробы быстрых ворот"
        глубина: { уровень: обычная, характер: починка, кем: смена, когда: "$TODAY" }
EOF
stand_git() { GIT_CONFIG_GLOBAL=/dev/null GIT_CONFIG_NOSYSTEM=1 \
              git -C "$TREE" -c user.name=proba -c user.email=p@p "$@"; }
# Сторож команд стенда — заглушка: его тысячи случаев судит своя проверка полных ворот, а здесь
# их стена мерила бы нагрузку машины (на занятой — дольше любого предела зависания). Судится то,
# что портят сами быстрые ворота: их ROOT подменял бы сторожу $ROOT судимой команды.
cat > "$TREE/scripts/hooks/test_guard_bash.py" <<'PY'
import os, sys
if "ROOT" in os.environ:
    sys.exit("ПЛОХО корень ворот доехал до сторожа команд")
print("корень ворот до сторожа не доехал")
PY
stand_git init -q
stand_git add -A
stand_git commit -qm "стенд быстрых ворот"

# Паспорт стенда ворот: корень проекта — его дерево, а не проект машины.
mkdir -p "$STAND/gates-secrets"
cat > "$STAND/install-gates.conf" <<CONF
PROJECT_NAME="proba"
PROJECT_DIR="$TREE"
LOG_DIR="$STAND/log"
SECRETS_DIR="$STAND/gates-secrets"
TMUX_SESSION="net-takoj"
AGENT_START_CMD="true"
AUTONOMY="semi"
HEARTBEAT_DIR="$STAND/log/hb"
CONF

GATES_OUT=""
GATES_RC=0
GATES_SECS=0
HANG_SECS=1800
run_gates() {
    local started=$SECONDS
    # Без флага gates.sh пошёл бы ПОЛНЫМ прогоном на полчаса — пробе это запрещено.
    if ! grep -qF -- '--хакатон' "$TREE/scripts/gates.sh"; then
        GATES_OUT="gates.sh не знает флага --хакатон — прогон не начат"
        GATES_RC=99; GATES_SECS=999
        return
    fi
    # Место тяжёлого прогона держит сама проба, а чужие стенды в /tmp метут ворота машины:
    # иначе счёт секунд мерил бы очередь и мусор машины, а не быстрые ворота.
    GATES_OUT=$(cd "$TREE" && LOG_DIR="$STAND/log" GIT_CONFIG_GLOBAL=/dev/null \
                HARNESS_INSTALL_CONF="$STAND/install-gates.conf" HEAVY_SLOT_HELD=1 GATES_STAND_PREFIX="$STAND/none-" \
                timeout "$HANG_SECS" bash "$TREE/scripts/gates.sh" --хакатон 2>&1)
    GATES_RC=$?
    GATES_SECS=$((SECONDS - started))
}
ran_names() {  # имена проверок из строк вывода, по одной, в порядке прогона
    printf '%s\n' "$GATES_OUT" | python3 -c '
import re, sys
for line in sys.stdin:
    hit = re.match(r"^  (ок|ПЛОХО|жёлтый) · (.+?)(?: \(код \d+\))?(?: — .*| \(обкатка.*)?$", line.rstrip("\n"))
    if hit:
        print(hit.group(2))'
}
status_of() { printf '%s\n' "$GATES_OUT" | grep -E "^  (ок|ПЛОХО|жёлтый) · $1( |$)" | awk '{print $1}' | head -1; }
says_no_changes() {  # строка «ок · <имя> — …» несёт «изменений нет»?
    text_has "$GATES_OUT" -E "^  ок · $1 — .*изменений нет" && echo да || echo нет
}

echo "── 1а. разбор строк отчёта: имя без кода и хвоста ──"
GATES_OUT=$'  ок · секреты — чисто\n  ПЛОХО · синтаксис (код 1) — scripts/x.py\n  ПЛОХО · имена файлов (код 1)\n  жёлтый · схема карты'
case_check "ran_names: имя без «(код 1)» и без хвоста" "секреты|синтаксис|имена файлов|схема карты|" "$(ran_names | tr '\n' '|')"

red_lines() {  # строки провалов внутренних проверок: их журнал умирает со стендом
    [ "$GATES_RC" = 0 ] || printf '%s\n' "$GATES_OUT" | grep -aE 'ПЛОХО|FAIL|Traceback|Error:' | head -40
}
slow_signal() {  # $1 — секунд; дольше замысла — строка сигнала, счёт красных не трогает
    [ "$1" -le 180 ] || printf '  СРОК быстрые ворота шли %s с при замысле 180, нагрузка %s\n' "$1" "$(cut -d' ' -f1-3 /proc/loadavg)"
}

echo "── 1б. имена красных и сигнал срока ──"
GATES_OUT=$'  ПЛОХО · сторож команд (код 1)\n         ПЛОХО ждали=2 получили=0  случай-образец\n         ок  ждали=2 получили=2  здоровый\n=== итог ==='
GATES_RC=1
case_check "red_lines: внутренний красный случай назван, здоровый — нет" "да-нет" \
    "$(text_has "$(red_lines)" -F случай-образец && echo да || echo нет)-$(text_has "$(red_lines)" -F здоровый && echo да || echo нет)"
GATES_RC=0
case_check "red_lines: зелёный прогон молчит" "" "$(red_lines)"
case_check "slow_signal: 180 с молчит, 314 с — сигнал с числом" "|да" \
    "$(slow_signal 180)|$(text_has "$(slow_signal 314)" -F 'СРОК быстрые ворота шли 314 с' && echo да || echo нет)"

echo "── 2. чистое дерево: идут ровно проверки yaml, зелёные ──"
run_gates
printf '%s\n' "$GATES_OUT" | tail -8 | sed 's/^/      /'
red_lines
slow_signal "$GATES_SECS"
case_check "код 0 на чистом дереве" "0" "$GATES_RC"
case_check "корень ворот до сторожа команд не доезжает" "ок-да" \
    "$(status_of 'сторож команд')-$(text_has "$GATES_OUT" -F 'корень ворот до сторожа не доехал' && echo да || echo нет)"
case_check "в выводе ровно проверки yaml, каждая один раз" \
    "$(printf '%s\n' "$NAMES" | sort | tr '\n' '|')" "$(ran_names | sort | tr '\n' '|')"
case_check "проверок в выводе не ноль" "да" "$([ -n "$(ran_names)" ] && echo да || echo нет)"
case_check "итог в ворота-итог.jsonl с режимом «хакатон»" "да" \
    "$(tail -1 "$STAND/log/ворота-итог.jsonl" 2>/dev/null | grep -qF '"режим":"хакатон"' && echo да || echo нет)"
case_check "чистое дерево: «имена файлов» говорит «изменений нет», а не молчаливое ок" "ок-да" \
    "$(status_of 'имена файлов')-$(says_no_changes 'имена файлов')"
case_check "чистое дерево: «синтаксис» говорит «изменений нет», а не молчаливое ок" "ок-да" \
    "$(status_of 'синтаксис')-$(says_no_changes 'синтаксис')"

echo "── 2б. непустой набор: здоровый новый .py — ок, и «изменений нет» не печатается ──"
printf 'print(1)\n' > "$TREE/scripts/seeded_ok.py"
stand_git add -A
run_gates
case_check "синтаксис: ок без «изменений нет»" "ок-нет" \
    "$(status_of 'синтаксис')-$(says_no_changes 'синтаксис')"
case_check "имена файлов: ок без «изменений нет»" "ок-нет" \
    "$(status_of 'имена файлов')-$(says_no_changes 'имена файлов')"
stand_git rm -q --cached -- scripts/seeded_ok.py
rm -f "$TREE/scripts/seeded_ok.py"

echo "── 3. БОЛЬНОЙ СЛУЧАЙ: посеяны секрет, битый .py и .sh, кириллическое имя кода ──"
KEY_NAME="api""_key"
KEY_VALUE="$(head -c 48 /dev/urandom | base64 | tr -dc 'A-Za-z0-9' | cut -c1-28)"
printf '%s = "%s"\n' "$KEY_NAME" "$KEY_VALUE" > "$TREE/scripts/seeded_config.py"
printf 'def broken(:\n' > "$TREE/scripts/seeded_broken.py"
printf 'if then fi (\n' > "$TREE/scripts/seeded_broken.sh"
printf 'print(1)\n' > "$TREE/scripts/проба-имени.py"
stand_git add -A
run_gates
case_check "код ненулевой, секреты — красная" "да-ПЛОХО" \
    "$([ "$GATES_RC" != 0 ] && echo да || echo нет)-$(status_of 'секреты')"
case_check "синтаксис — красная (битые .py и .sh)" "ПЛОХО" "$(status_of 'синтаксис')"
case_check "синтаксис называет оба битых файла" "да" \
    "$(text_has "$GATES_OUT" -F seeded_broken.py && text_has "$GATES_OUT" -F seeded_broken.sh && echo да || echo нет)"
case_check "имена файлов — красная (кириллица в имени кода)" "ПЛОХО" "$(status_of 'имена файлов')"
# Итог в журнале обязан нести тех же красных, что и код выхода: «0» там прячет провал.
case_check "итог в ворота-итог.jsonl: красных = коду выхода (> 0)" "да" \
    "$(tail -1 "$STAND/log/ворота-итог.jsonl" 2>/dev/null | python3 -c '
import json, sys
rec = json.loads(sys.stdin.read() or "{}")
print("да" if rec.get("красных") == int(sys.argv[1]) > 0 else "нет")' "$GATES_RC")"
stand_git rm -q --cached -- scripts/seeded_config.py scripts/seeded_broken.py \
    scripts/seeded_broken.sh "scripts/проба-имени.py"
rm -f "$TREE/scripts/seeded_config.py" "$TREE/scripts/seeded_broken.py" \
      "$TREE/scripts/seeded_broken.sh" "$TREE/scripts/проба-имени.py"

echo "── 3а. БОЛЬНОЙ СЛУЧАЙ: состав пуст или нечитаем — отказ, а не «ноль красных» ──"
HK_YAML="$TREE/harness/config/gates-hackathon.yaml"
cp "$HK_YAML" "$STAND/gates-hackathon.keep"
for variant in "пустой список|checks: []" "нет ключа checks|# состав стёрт" "файла нет|"; do
    label="${variant%%|*}"; body="${variant#*|}"
    if [ -n "$body" ]; then printf '%s\n' "$body" > "$HK_YAML"; else rm -f "$HK_YAML"; fi
    before=$(wc -l < "$STAND/log/ворота-итог.jsonl" 2>/dev/null || echo 0)
    run_gates
    case_check "$label: код ≠ 0, проверок 0, слово «отказ»" "да|0|да" \
        "$([ "$GATES_RC" != 0 ] && echo да || echo нет)|$(ran_names | grep -c .)|$(text_has "$GATES_OUT" -F 'отказ' && echo да || echo нет)"
    case_check "$label: итог «красных 0» в журнал не лёг" "да" \
        "$(tail -n +"$((before + 1))" "$STAND/log/ворота-итог.jsonl" 2>/dev/null | python3 -c '
import json, sys
print("нет" if any(json.loads(l).get("красных", 0) == 0 for l in sys.stdin if l.strip()) else "да")')"
done
echo "── 3в. БОЛЬНОЙ СЛУЧАЙ: автовходы кэша быстрый прогон не считает ──"
# Команды быстрых ворот идут через bash -c и в кэш не ложатся, а разбор всего дерева ради ключа
# стоил больше минуты процессора на прогон. Свидетель пишет, какие разборы звали ворота.
printf 'checks:\n  - name: пустышка\n    cmd: "true"\n' > "$HK_YAML"
mv "$TREE/scripts/gates_cache.py" "$TREE/scripts/gates_cache_real.py"
cat > "$TREE/scripts/gates_cache.py" <<'PY'
import os, sys
with open(os.environ["CACHE_CALLS"], "a", encoding="utf-8") as fh:
    fh.write(sys.argv[1] + "\n")
real = os.path.join(os.path.dirname(os.path.abspath(__file__)), "gates_cache_real.py")
os.execv(sys.executable, [sys.executable, "-I", real, *sys.argv[1:]])
PY
: > "$STAND/cache-calls"
CACHE_CALLS="$STAND/cache-calls" GATES_AUTO_INPUTS=1 run_gates
case_check "прогон зелёный, свидетель жив: разбор входов позван" "0|ок|да" \
    "$GATES_RC|$(status_of 'пустышка')|$(grep -qx inputs "$STAND/cache-calls" && echo да || echo нет)"
case_check "автовходы не считались" "0" "$(grep -cx auto "$STAND/cache-calls")"
mv "$TREE/scripts/gates_cache_real.py" "$TREE/scripts/gates_cache.py"
cp "$STAND/gates-hackathon.keep" "$HK_YAML"

# ── часть 2: deploy.sh в режиме — стенд как у test_deploy_product.sh ─────────
HARNESS="$STAND/harnes"
PRODUCT="$STAND/produkt"
FAKEBIN="$STAND/bin"
COPY="$STAND/scripts-deploy"
mkdir -p "$HARNESS" "$PRODUCT" "$FAKEBIN" "$STAND/zhurnal" "$STAND/sekrety" "$COPY"
cat > "$STAND/install.conf" <<CONF
PROJECT_NAME="proba"
PROJECT_DIR="$HARNESS"
LOG_DIR="$STAND/zhurnal"
SECRETS_DIR="$STAND/sekrety"
TMUX_SESSION="net-takoj"
AGENT_START_CMD="true"
AUTONOMY="semi"
HEARTBEAT_DIR="$STAND/zhurnal/hb"
CONF
for repo in "$HARNESS" "$PRODUCT"; do
    printf 'стенд\n' > "$repo/README"
    git -C "$repo" init -q
    git -C "$repo" -c user.email="proba@stend" -c user.name="проба" add -A
    git -C "$repo" -c user.email="proba@stend" -c user.name="проба" commit -qm "стенд"
done
# Выкат сверяет id образа под :<sha12> после сборки: у каждой ссылки — свой id,
# иначе «сборка не дала образа» и выкат отменён до дампа. Какой образ куда
# ставится, судит test_deploy_artifact.sh; здесь — только порядок шагов.
cat > "$FAKEBIN/docker" <<'SH'
#!/usr/bin/env bash
printf '%s\n' "$*" >> "${DOCKER_JOURNAL:-/dev/null}"
if [ "${1:-}" = image ] && [ "${2:-}" = inspect ]; then
    for ref in "$@"; do :; done
    printf 'sha256:%s\n' "$(printf '%s' "$ref" | sha256sum | cut -c1-64)"
fi
exit 0
SH
chmod +x "$FAKEBIN/docker"

cp "$SRC/scripts/deploy.sh" "$SRC/scripts/check-secrets.sh" "$COPY/"
cp "$SRC/scripts/deploy_guard.py" "$COPY/deploy_guard_real.py"
stand_gate "$COPY/deploy_guard.py" "$COPY/deploy_guard_real.py" "$STAND/install.conf" "$STAND/harness.conf"
cp -r "$SRC/scripts/lib" "$COPY/"
printf 'import sys\nsys.exit(0)\n' > "$COPY/fix-claude-mem-project.py"
# Заглушки: режим и ворота отвечают тем, что велела проба, и пишут, как их звали.
cat > "$COPY/hackathon.py" <<'PY'
import os, sys
with open(os.environ["MODE_JOURNAL"], "a", encoding="utf-8") as fh:
    fh.write(" ".join(sys.argv[1:]) + "\n")
sys.exit(int(os.environ.get("STUB_MODE_RC", "1")))
PY
cat > "$COPY/gates.sh" <<'SH'
#!/usr/bin/env bash
printf 'vorota %s\n' "$*" >> "$ORDER_FILE"
exit "${STUB_GATES_RC:-0}"
SH

# Стенд отрезан от процессов машины, как в test_deploy_guard.py: занятость
# судится по владению (дерево проекта и продукта стенда), корень процессов для
# подсчёта смен — пустой. Без отреза выкат стенда отменял любой долгий claude
# машины (улика 15.11.2026: публикация 0.12.3 красная — демон-строитель жил
# 80 минут). Порог долготы 0, а приманка — своя, в «дереве машины» вне стенда:
# если отрез снимут, её увидят сразу, а не через две минуты и не только когда
# на машине кто-то случайно работает.
mkdir -p "$STAND/proc-pusto" "$STAND/mashina"
DECOY_DIR="$STAND/mashina"
bash -c 'cd "$1" && exec -a claude python3 -c "import time; time.sleep(3600)" демон.md' _ "$DECOY_DIR" &
DECOY=$!
sleep 1   # возраст приманки > 0 — при пороге 0 она «долгая»
DEAD_URL="http://127.0.0.1:9/nikogo"
conf() {  # $1 — строка ручки живости
    cat > "$STAND/harness.conf" <<CONF
PRODUCT_DIR="proba"
PRODUCT_REPO="$PRODUCT"
BACKUP_DIR="$STAND/kopii"
STACK_BUILD_CMD="echo sborka >> $STAND/poryadok"
STACK_DB_DUMP_CMD="echo damp >> $STAND/poryadok; head -c 4096 /dev/zero"
STACK_MIGRATE_CMD="echo migracii >> $STAND/poryadok"
STACK_RELEASE_CMD="echo peresozdanie >> $STAND/poryadok"
STACK_UP_CMD="echo otkat >> $STAND/poryadok"
STACK_IMAGES="proba-api"
DEVMAP_AUDIT_DAYS=0
DEPLOY_NEEDS_OWNER=0
$1
CONF
}
VYVOD=""
RC=0
deploy() {  # $1 — код заглушки режима, $2 — код заглушки ворот
    : > "$STAND/poryadok"; : > "$STAND/mode.log"; : > "$STAND/docker.log"
    # Свой sha на каждый выкат: повтор живого sha кончается «уже выкачено» (§5.3 п. 2) до сборки.
    git -C "$PRODUCT" -c user.email="proba@stend" -c user.name="проба" commit -q --allow-empty -m "выкат"
    sleep 1   # тег выката именуется по секунде
    VYVOD=$(PATH="$FAKEBIN:$PATH" DOCKER_JOURNAL="$STAND/docker.log" \
            ORDER_FILE="$STAND/poryadok" MODE_JOURNAL="$STAND/mode.log" \
            STUB_MODE_RC="$1" STUB_GATES_RC="$2" \
            HARNESS_INSTALL_CONF="$STAND/install.conf" HARNESS_CONF="$STAND/harness.conf" \
            HARNESS_DOOR_STAND_HOME="$STAND" \
            DEPLOY_BUSY_MIN_SEC=0 AGENT_PROC_ROOT="$STAND/proc-pusto" \
            timeout 300 bash "$COPY/deploy.sh" 2>&1)
    RC=$?
    printf '%s\n' "$VYVOD" | sed 's/^/      /' | tail -3
}
order() { tr '\n' ' ' < "$STAND/poryadok" | sed 's/ $//'; }
has() { text_has "$VYVOD" -F -- "$1" && echo да || echo нет; }

echo "── 3б. согласие судят ручки стенда, а не машины ──"
# Без --просить: ворота только отвечают, кнопку владельцу не шлют.
consent_rc() { HARNESS_LOG_DIR="$STAND/zhurnal" AGENT_PROC_ROOT="$STAND/proc-pusto" timeout 60 python3 "$COPY/deploy_guard.py" --только-согласие > /dev/null 2>&1; echo $?; }
conf 'DEPLOY_NEEDS_OWNER=1'
case_check "ручка стенда «спрашивать» — без кнопки отказ" "1" "$(consent_rc)"
conf 'DEPLOY_NEEDS_OWNER=0'
case_check "ручка стенда «не спрашивать» — пропуск" "0" "$(consent_rc)"

echo "── 4. режим включён: выкат продукта не зовёт ни hackathon.py, ни gates.sh — выкат ok ──"
conf 'STACK_HEALTH_CMD="true"'
# Условие создано: без отреза (дерево машины — наше) суд занятости видит приманку —
# иначе случаи ниже зеленели бы и без отреза, и мутация его снятия не краснела бы.
{ cat "$STAND/install.conf"; printf 'PROJECT_DIR="%s"\n' "$DECOY_DIR"; } > "$STAND/install-mashina.conf"
case_check "приманка «claude … демон.md» видна суду занятости без отреза" "да" \
    "$(HARNESS_INSTALL_CONF="$STAND/install-mashina.conf" HARNESS_CONF="$STAND/harness.conf" \
       HARNESS_LOG_DIR="$STAND/zhurnal" DEPLOY_BUSY_MIN_SEC=0 \
       python3 -I -c 'import sys; sys.path.insert(0, sys.argv[1]); import deploy_guard_real as g
print("да" if any(f"процесс {sys.argv[2]}:" in z for z in g.долгие_процессы()) else "нет")' \
       "$COPY" "$DECOY" 2>/dev/null | tail -1)"
deploy 0 0
case_check "режим не спрошен: журнал заглушки hackathon.py пуст" "" "$(cat "$STAND/mode.log")"
case_check "порядок без ворот харнеса: сборка → дамп → миграции → пересоздание; выкат ok, код 0" \
    "sborka damp migracii peresozdanie|0|да" "$(order)|$RC|$(has 'deploy ok')"
case_check "журнал docker стенда пишется: снимок образов звал image inspect" "да" \
    "$(grep -qF 'image inspect' "$STAND/docker.log" && echo да || echo нет)"

echo "── 5. БОЛЬНОЙ СЛУЧАЙ: режим включён, ворота харнеса красные — выкат продукта их не зовёт и идёт ──"
# Код ворот 7: позови выкат ворота харнеса, он оборвался бы на них (кодом 1 или 7).
deploy 0 7
case_check "код 0: красные ворота харнеса выкат продукта не остановили" "0" "$RC"
case_check "ворота харнеса не звались: сборка → дамп → миграции → пересоздание" \
    "sborka damp migracii peresozdanie" "$(order)"
case_check "в выводе выката нет «gates.sh» и «хакатон»" "нет|нет" "$(has 'gates.sh')|$(has 'хакатон')"

echo "── 6. в режиме откат и живой смоук остались: мёртвый health — откат на :previous ──"
conf "STACK_HEALTH_URL=\"$DEAD_URL\""
deploy 0 0
case_check "НЕИЗМЕННО (откат остался): код 1" "1" "$RC"
case_check "порядок без ворот: сборка → дамп → миграции → пересоздание → откат" \
    "sborka damp migracii peresozdanie otkat" "$(order)"
# Откат идёт на образ последнего живого выката (случай 4), а не на снимок :previous; какой именно
# образ, судит test_deploy_artifact.sh, здесь — что образы возвращены.
case_check "НЕИЗМЕННО (откат остался): образы возвращены в :latest" "да" "$(has 'возвращаю образы')"

echo "── 7. НЕИЗМЕННО: вне режима выкат как прежде, быстрые ворота не зовутся ──"
conf 'STACK_HEALTH_CMD="true"'
deploy 1 1
case_check "НЕИЗМЕННО: вне режима gates.sh не звался, выкат ok" \
    "sborka damp migracii peresozdanie|0" "$(order)|$RC"

if [ "$CASES_FAILED" -eq 0 ]; then
    printf '\nПРОБА ЗЕЛЁНАЯ: случаев %d\n' "$CASES_PATHS"; exit 0
fi
printf '\nПРОБА КРАСНАЯ: неудач %d из %d\n' "$CASES_FAILED" "$CASES_PATHS"; exit 1
