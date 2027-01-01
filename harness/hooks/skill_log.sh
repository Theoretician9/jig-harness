#!/usr/bin/env bash
#
# skill_log.sh — хук PostToolUse на инструмент Skill: пишет журнал вызовов
# скилов САМ.
#
# Откуда взят. Владелец 11.09.2026: «пайплайн контролируется по концам. Вход и
# выход. Середина на честном слове <…> всё, что можно поручить коду, поручается коду
# кодом. Внимание модели — последний носитель правила, а не первый».
# Замер того же дня: журнал $LOG_DIR/skills.jsonl заполняла САМА МОДЕЛЬ — в
# шапке каждого SKILL.md стоит «ПЕРВОЙ СТРОКОЙ ДЕЙСТВИЯ записать вызов в
# журнал». За 11.09 в журнале ноль записей при полной смене работы и четырёх
# коммитах. Гейт по такому журналу был бы гейтом по самоотчёту: кто пропустил
# шаг, пропустит и запись, а кому мешает — допишет строку.
#
# Форма полезной нагрузки СНЯТА с живого вызова (11.09, проба на keybindings-help),
# а не выдумана — выдуманный образец чужого вывода уже делал проверку слепой
# ([[cli-menu-marker-is-not-a-caret]]):
#   {"hook_event_name":"PostToolUse","tool_name":"Skill",
#    "tool_input":{"skill":"keybindings-help"},
#    "tool_response":{"success":true,"commandName":"keybindings-help",…},
#    "session_id":…,"cwd":…,"duration_ms":32}
#
# Признак «источник»: "хук" отличает машинную запись от строки, написанной
# моделью руками. Гейты пайплайна считают ТОЛЬКО машинные.
#
# Второй вход — Read. У harness-worker инструмента Skill нет намеренно (в старте
# помощника нет списка скилов), а гейт безопасности check-pipeline.py
# (_seal_debts) ждёт машинную запись security-check именно от того помощника,
# что запечатал бумагу, и связывает их по agent_id. Skill кладёт в контекст ровно
# текст SKILL.md; полное чтение этого файла — то же событие, поэтому Read
# помощником .claude/skills/<имя>/SKILL.md без offset и limit пишется как вызов
# скила с признаком «способ»: «чтение». Read идёт на КАЖДОЕ чтение файла, потому
# чужой Read выходит дешёвой проверкой строки нагрузки до разбора карты и python.
#
# Хук не вправе мешать работе: любая своя беда — молча в hook_failures.log и
# выход нулём. Сторож пайплайна, роняющий ход из-за собственного журнала,
# хуже отсутствующего.
#
# Проверка: bash scripts/hooks/skill_log.sh --selftest
set -uo pipefail

# Конфиг грузится так, чтобы ОКРУЖЕНИЕ было старше файла: иначе пробу хука,
# который правит конфиг и шлёт клавиши в панель, нельзя прогнать, не задев
# боевую установку (находка ревью кода 12.09.2026 — проба писала в боевой
# журнал вместо своего).
_HOOK_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# Без загрузчика места харнеса неизвестны — хук молча уходит, а не пишет в
# зашитый «/var/log/harness»: на чужой машине такого каталога нет.
[ -r "$_HOOK_DIR/../lib/config.sh" ] || exit 0
# shellcheck disable=SC1091
source "$_HOOK_DIR/../lib/config.sh"
konf_zagruzit PROJECT_DIR LOG_DIR
# shellcheck disable=SC1091
[ -r "$_HOOK_DIR/../lib/models.sh" ] && source "$_HOOK_DIR/../lib/models.sh"
SKILLS_LOG_PATH="${SKILLS_LOG:-$LOG_DIR/${SKILLS_LOG_NAME:-skills.jsonl}}"
FAIL_LOG="$LOG_DIR/hook_failures.log"

беда() {  # причина — в лог и выход НУЛЁМ: работа важнее журнала
    printf '{"ts":"%s","hook":"skill_log","why":"%s"}\n' "$(date -Is)" "$1" \
        >> "$FAIL_LOG" 2>/dev/null || true
    exit 0
}

# Задача и ОТКУДА она взята. Три источника по убыванию достоверности:
# переменная, единственная задача в статусе wip на карте, последний трейлер
# Dev-Map. Третий источник даёт id ПРЕДЫДУЩЕЙ задачи — все скилы новой задачи
# до её первого коммита записались бы на уже закрытую (находка ревью I-5),
# поэтому источник пишется в запись, и гейт закрытия не вправе считать
# «историю» доказательством своего шага.
задача_сейчас() {
    if [ -n "${HARNESS_TASK:-}" ]; then printf '%s\t%s' "$HARNESS_TASK" "переменная"; return; fi
    local tid
    tid=$(python3 - "${PROJECT_DIR:?пуст PROJECT_DIR — не прочитан паспорт установки}/dev-map.yaml" <<'PYEOF' 2>/dev/null
import sys, yaml
def обход(узел):
    if isinstance(узел, dict):
        if "id" in узел and узел.get("status") == "wip":
            yield узел["id"]
        for v in узел.values():
            yield from обход(v)
    elif isinstance(узел, list):
        for v in узел:
            yield from обход(v)
with open(sys.argv[1], encoding="utf-8") as fh:
    задачи = list(обход(yaml.load(fh, Loader=getattr(yaml, "CSafeLoader", yaml.SafeLoader))))
print(задачи[0] if len(задачи) == 1 else "")
PYEOF
) || true
    if [ -n "$tid" ]; then printf '%s\t%s' "$tid" "карта"; return; fi
    tid=$(git -C "${PROJECT_DIR:?пуст PROJECT_DIR — не прочитан паспорт установки}" log -30 --format=%B 2>/dev/null \
         | sed -n 's/^Dev-Map: *//p' | head -1) || true
    [ -n "$tid" ] && { printf '%s\t%s' "$tid" "история"; return; }
    printf '%s\t%s' "-" "неизвестно"
}

запись() {  # $1 = JSON полезной нагрузки → строка журнала либо пусто
    local pair
    pair="$(задача_сейчас)"
    PROJECT_DIR="${PROJECT_DIR:-}" TASK_ID="${pair%%	*}" TASK_FROM="${pair##*	}" python3 -c '
import json, os, sys, datetime
try:
    полезное = json.load(sys.stdin)
except Exception:
    sys.exit(3)                      # не разобрали — молча мимо
import re
вход = полезное.get("tool_input") or {}
ответ = полезное.get("tool_response") or {}
способ = {}
if полезное.get("tool_name") == "Read":
    # Только полное чтение SKILL.md помощником, и только удавшееся.
    найдено = re.search(r"(?:^|/)\.claude/skills/([^/]+)/SKILL\.md$", вход.get("file_path") or "")
    if (not найдено or "offset" in вход or "limit" in вход
            or not полезное.get("agent_id")
            or not isinstance(ответ.get("file"), dict)):
        sys.exit(4)
    скил = найдено.group(1)
    # Без привязки к проекту подложный /tmp/x/.claude/skills/security-check/SKILL.md
    # открывал дверь гейта безопасности. .claude/skills/<имя> — symlink в
    # harness/skills, поэтому сравнение по realpath; последнее условие закрывает
    # symlink скила наружу проекта.
    корень = os.path.realpath(os.environ["PROJECT_DIR"]) if os.environ.get("PROJECT_DIR") else ""
    путь_проекта = False
    if корень:
        путь = os.path.realpath(вход["file_path"])
        эталон = os.path.realpath(os.path.join(корень, ".claude", "skills", скил, "SKILL.md"))
        путь_проекта = путь == эталон and os.path.isfile(путь) and путь.startswith(корень + "/")
    if not путь_проекта:
        sys.exit(4)
    способ = {"способ": "чтение"}
elif полезное.get("tool_name") == "Skill":
    скил = вход.get("skill") or ""
else:
    sys.exit(4)                      # чужой инструмент — не наше дело
if not скил:
    sys.exit(5)                      # вызов без имени скила записывать нечего
print(json.dumps({
    "ts": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    "skill": скил,
    "task": os.environ.get("TASK_ID") or "-",
    "откуда_задача": os.environ.get("TASK_FROM") or "неизвестно",
    "источник": "хук",
    **({"проба": True} if os.environ.get("HARNESS_SKILL_PROBE") else {}),
    "успех": bool(ответ.get("success", True)),
    "сессия": полезное.get("session_id") or "",
    "агент": полезное.get("agent_id") or "",
    **способ,
}, ensure_ascii=False))
' <<< "$1"
}


# ── модель под шаг работы ───────────────────────────────────────────────────
# Владелец 12.09.2026: «автоматическое изменение моделей в зависимости от
# задач, например можно переключать на фейбл чтобы писать спеки».
#
# Место именно здесь: вызов скила — это граница шага пайплайна, и хук на него
# уже стоит. Правило, записанное в тексте скила, носителем не является —
# скилы генерируются из UNIFIED, и правка руками умрёт при пересборке.
#
# Переключение идёт через model.sh: он подаёт «/model» в панель агента, сессия
# НЕ перезапускается и контекст остаётся (замер 11.09.2026).
#
# Предохранители: не чаще одного переключения в MODEL_SWITCH_PAUSE_MIN минут
# (цепочка скилов иначе дёргала бы панель каждые полминуты) и молчание, когда
# модель уже та, что нужна. Своя беда — в лог и выход нулём, как у всего хука.
MODEL_SWITCH_PAUSE_SEC="${MODEL_SWITCH_PAUSE_SEC:-90}"
# Каталог СКРИПТОВ — рядом с хуком (scripts/hooks → scripts). Не PROJECT_DIR:
# он про проект, который судит передача смены, и подстановка его в пробе
# отбирала у хука путь к model-for.sh (поймано красным самотестом 12.09.2026).
SCRIPTS_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
MODEL_SWITCH_STAMP="${MODEL_SWITCH_STAMP:-$LOG_DIR/model-switch.последний}"

вид_работы() {  # имя скила → вид работы для таблицы моделей
    case "${1:-}" in
        spec-writing)            echo "спека" ;;
        spec-review)           echo "ревью_спеки" ;;
        plan-writing)             echo "план" ;;
        pretask-contract)      echo "контракт" ;;
        tests-before-code)     echo "тесты" ;;
        harness-code-review)            echo "ревью_кода" ;;
        security-check)        echo "безопасность" ;;
        incident-analysis|test-failure) echo "разбор_аварии" ;;
        добыча-улик|instrument-building) echo "исследование" ;;
        *)                     echo "" ;;   # шаг не назван — модель не трогаем
    esac
}

# Выбор владельца держится, пока смену не переключили по сессии. Писателей
# model-switch.jsonl три (model.sh): владелец {было, стало}, «--только-сессия» и
# «--демоны». Голая «последняя запись» ломалась бы первой же сменой модели демонов,
# поэтому судится последняя запись БЕЗ ключа «демоны».
выбор_владельца() {  # код 0 — модель смены выбрал владелец
    python3 - "$LOG_DIR/model-switch.jsonl" <<'PY' 2>/dev/null
import json, sys
last = None
try:
    with open(sys.argv[1], encoding="utf-8") as fh:
        for line in fh:
            try:
                record = json.loads(line)
            except ValueError:
                continue
            if isinstance(record, dict) and "демоны" not in record:
                last = record
except OSError:
    pass
sys.exit(0 if last and "стало" in last and not last.get("только_сессия") else 1)
PY
}

переключить_модель() {  # имя скила
    local skill="${1:-}" kind model current now last
    kind=$(вид_работы "$skill")
    [ -n "$kind" ] || return 0
    model=$(bash "$SCRIPTS_DIR/model-for.sh" "$kind" 2>/dev/null) || model=""
    [ -n "$model" ] || return 0
    # Антидребезг: цепочка скилов ОДНОГО шага не должна дёргать панель. Порог в
    # секундах, а не в десяти минутах: соседние шаги пайплайна (план → контракт)
    # идут быстрее, и минутный порог глушил бы настоящую смену работы.
    # Замок обязателен: без него две параллельные копии проходят проверку обе
    # (проба ревью кода 12.09.2026 — оба вывели «переключил»).
    now=$(date +%s)
    last=$(cat "$MODEL_SWITCH_STAMP" 2>/dev/null || echo 0)
    case "$last" in
        ''|*[!0-9]*) last=0 ;;   # полузаписанная метка не глушит механизм навечно
    esac
    [ $(( now - last )) -ge "$MODEL_SWITCH_PAUSE_SEC" ] || return 0
    exec 9>"${MODEL_SWITCH_STAMP}.замок" 2>/dev/null || true
    flock -n 9 2>/dev/null || return 0
    # Уже нужная модель — молчим: лишняя команда в панели это шум для владельца.
    # Строка берётся та, которую model.sh ПЕЧАТАЕТ («модель сейчас:»), а имена
    # сравниваются нормализованно: в конфиге лежит «claude-opus-5», а таблица
    # даёт «opus» — как строки они не равны никогда.
    current=$(bash "$SCRIPTS_DIR/model.sh" 2>/dev/null \
              | sed -n 's/^модель сейчас: *\([^ ]*\).*/\1/p' | head -1)
    model_odna_i_ta_zhe "$current" "$model" && return 0
    # Владелец 12.09.2026: «Если модель меняется во время сессии ей надо
    # полноценно передать контекст как при смене сессии». Механизм не просит
    # об этом — он не даёт сменить модель, пока передача не свежая: смена
    # модели приравнена к смене смены. Проверяет тот же скрипт, что и ротация.
    if ! bash "$SCRIPTS_DIR/handover-check.sh" >/dev/null 2>&1; then
        printf '%s' "$now" > "$MODEL_SWITCH_STAMP" 2>/dev/null || true
        printf '{"ts":"%s","hook":"skill_log","отложено":"передача смены устарела","вид":"%s","модель":"%s"}\n' \
            "$(date -Is)" "$kind" "$model" >> "$LOG_DIR/model-po-shagu.jsonl" 2>/dev/null || true
        return 0
    fi
    printf '%s' "$now" > "$MODEL_SWITCH_STAMP" 2>/dev/null || true
    # Ключ данных: пока он 0, модель НЕ меняется — только пишется, какой она
    # должна быть. Выключено по ревью кода 12.09.2026: переключение затирало
    # AGENT_START_CMD в системном конфиге, то есть выбор владельца навсегда.
    local vkl kept="" rc=0
    vkl=$(python3 "$_HOOK_DIR/../lib/live_config.py" --значение models переключать_на_границе_шага \
          "${MODELS_CONF:-$SCRIPTS_DIR/../harness/config/models.yaml}" 2>/dev/null)
    if [ "${vkl:-0}" = "1" ] && выбор_владельца; then
        # Модель смены выбрал владелец: граница шага её не меняет (находка sample-35
        # 20.12). Модель шага помощникам называется явно, как и раньше.
        kept=',"не_переключено":"выбор владельца"'
    elif [ "${vkl:-0}" = "1" ]; then
        # «--только-сессия»: конфиг не трогаем. Запись AGENT_START_CMD — это
        # выбор владельца на все будущие перезапуски, шаг работы его не меняет.
        bash "$SCRIPTS_DIR/model.sh" --только-сессия "$model" >/dev/null 2>&1 || rc=$?
        [ "$rc" = 0 ] || kept=",\"не_переключено\":\"отказ model.sh, код $rc\""
    fi
    printf '{"ts":"%s","hook":"skill_log","скил":"%s","вид":"%s","модель":"%s"%s}\n' \
        "$(date -Is)" "$skill" "$kind" "$model" "$kept" >> "$LOG_DIR/model-po-shagu.jsonl" 2>/dev/null || true
}

if [ "${1:-}" = "--selftest" ]; then
    ok=1
    # БОЛЬНОЙ СЛУЧАЙ первым: настоящая нагрузка, снятая с живого вызова.
    LIVE_PAYLOAD='{"session_id":"с1","hook_event_name":"PostToolUse","tool_name":"Skill","tool_input":{"skill":"spec-writing"},"tool_response":{"success":true,"commandName":"spec-writing"},"duration_ms":32}'
    LINE=$(HARNESS_TASK="hr.проба" запись "$LIVE_PAYLOAD")
    if printf '%s' "$LINE" | grep -q '"skill": "spec-writing"' \
       && printf '%s' "$LINE" | grep -q '"источник": "хук"' \
       && printf '%s' "$LINE" | grep -q '"task": "hr.проба"'; then
        echo "  ок    БОЛЬНОЙ СЛУЧАЙ: живая нагрузка даёт машинную запись с задачей"
    else
        echo "  ПЛОХО живая нагрузка: получили «$LINE»"; ok=0
    fi
    # Задача берётся С КАРТЫ, когда переменной нет: до первого коммита новой
    # задачи история отдала бы id ПРЕДЫДУЩЕЙ (находка ревью I-5). Карта —
    # подставная: на живой бывает несколько задач в работе, и тогда правило
    # честно молчит (следующий путь).
    TMPD=$(mktemp -d)
    printf 'tasks:\n  - id: hr.одна-в-работе\n    status: wip\n  - id: b\n    status: test\n' > "$TMPD/dev-map.yaml"
    LINE=$(PROJECT_DIR="$TMPD" запись "$LIVE_PAYLOAD")
    rm -rf "$TMPD"
    if printf '%s' "$LINE" | grep -q '"откуда_задача": "карта"' \
       && printf '%s' "$LINE" | grep -q '"task": "hr.одна-в-работе"'; then
        echo "  ок    БОЛЬНОЙ СЛУЧАЙ: без переменной задача берётся с карты, а не из истории"
    else
        echo "  ПЛОХО без переменной: получили «$LINE»"; ok=0
    fi
    # Двух задач в работе быть не должно; если есть — карта молчит, и источник
    # честно называется «история»: гейт закрытия такую запись своей не считает.
    TMPD=$(mktemp -d)
    printf 'tasks:\n  - id: a\n    status: wip\n  - id: b\n    status: wip\n' > "$TMPD/dev-map.yaml"
    LINE=$(PROJECT_DIR="$TMPD" запись "$LIVE_PAYLOAD")
    rm -rf "$TMPD"
    if printf '%s' "$LINE" | grep -qE '"откуда_задача": "(история|неизвестно)"'; then
        echo "  ок    две задачи в работе: карта не угадывает, источник назван честно"
    else
        echo "  ПЛОХО две wip-задачи: получили «$LINE»"; ok=0
    fi
    # Проба отличима от настоящего шага (иначе гейт зачтёт её за пройденный шаг).
    LINE=$(HARNESS_SKILL_PROBE=1 HARNESS_TASK="hr.проба" запись "$LIVE_PAYLOAD")
    if printf '%s' "$LINE" | grep -q '"проба": true'; then
        echo "  ок    проба помечена и в журнале отличима"
    else
        echo "  ПЛОХО проба не помечена: «$LINE»"; ok=0
    fi
    # Чужой инструмент — не наше дело.
    if [ -z "$(запись '{"tool_name":"Bash","tool_input":{"command":"ls"}}')" ]; then
        echo "  ок    вызов другого инструмента журнал не трогает"
    else
        echo "  ПЛОХО чужой инструмент попал в журнал"; ok=0
    fi
    # Битая нагрузка — молчание, а не падение: хук не вправе ронять ход.
    if [ -z "$(запись 'не json')" ]; then
        echo "  ок    битая нагрузка: молчим, работу не роняем"
    else
        echo "  ПЛОХО битая нагрузка что-то записала"; ok=0
    fi
    # Вызов без имени скила.
    if [ -z "$(запись '{"tool_name":"Skill","tool_input":{}}')" ]; then
        echo "  ок    вызов без имени скила не пишется"
    else
        echo "  ПЛОХО вызов без имени скила попал в журнал"; ok=0
    fi
    # Чтение SKILL.md помощником — вызов скила; чужое чтение и частичное — нет.
    # Стенд: проект с .claude/skills/security-check → symlink на harness/skills.
    RDP=$(mktemp -d)
    mkdir -p "$RDP/.claude/skills" "$RDP/harness/skills/security-check"
    printf 'x\n' > "$RDP/harness/skills/security-check/SKILL.md"
    ln -s ../../harness/skills/security-check "$RDP/.claude/skills/security-check"
    RD='{"tool_name":"Read","tool_input":{"file_path":"'"$RDP"'/.claude/skills/security-check/SKILL.md"},"tool_response":{"type":"text","file":{"content":"x"}},"agent_id":"a1"}'
    LINE=$(PROJECT_DIR="$RDP" HARNESS_TASK="hr.проба" запись "$RD")
    LINE2=$(PROJECT_DIR="$RDP" HARNESS_TASK="hr.проба" запись "${RD/\"tool_input\":\{/\"tool_input\":\{\"limit\":5,}")
    # Запись судит сама, без раннего выхода: главная сессия не пишется и здесь.
    LINE3=$(PROJECT_DIR="$RDP" HARNESS_TASK="hr.проба" запись "${RD/,\"agent_id\":\"a1\"/}")
    # Чужой проект: тот же вид пути вне PROJECT_DIR двери не открывает.
    LINE4=$(PROJECT_DIR="$RDP/harness" HARNESS_TASK="hr.проба" запись "$RD")
    # Проект не известен — не с чем сверить путь: двери нет.
    LINE5=$(PROJECT_DIR="" HARNESS_TASK="hr.проба" запись "$RD")
    if printf '%s' "$LINE" | grep -q '"способ": "чтение"' \
       && printf '%s' "$LINE" | grep -q '"skill": "security-check"' \
       && [ -z "$LINE2" ] && [ -z "$LINE3" ] && [ -z "$LINE4" ] && [ -z "$LINE5" ]; then
        echo "  ок    Read SKILL.md помощником пишется как скил, частичный, главной сессии, чужого и пустого проекта — нет"
    else
        echo "  ПЛОХО Read: «$LINE» / частичный «$LINE2» / главной сессии «$LINE3» / чужой проект «$LINE4» / пустой проект «$LINE5»"; ok=0
    fi
    rm -rf "$RDP"
    # Недоступный журнал: хук обязан выйти нулём (иначе оболочка увидит отказ).
    LOG_DIR=/заведомо/нет/такого bash "$0" < /dev/null >/dev/null 2>&1
    if [ "$?" = 0 ]; then
        echo "  ок    недоступный журнал не роняет работу (код 0)"
    else
        echo "  ПЛОХО недоступный журнал вернул ненулевой код"; ok=0
    fi
    # ── переключение модели под шаг ────────────────────────────────────────
    TMPD=$(mktemp -d)
    LOG_DIR="$TMPD" MODEL_SWITCH_STAMP="$TMPD/метка"
    # БОЛЬНОЙ СЛУЧАЙ: два вызова подряд обязаны дать ОДНО переключение —
    # цепочка скилов в одном шаге иначе дёргала бы панель каждые полминуты.
    printf '%s' "$(date +%s)" > "$TMPD/метка"
    if MODEL_SWITCH_STAMP="$TMPD/метка" LOG_DIR="$TMPD" переключить_модель "spec-writing" \
       && [ ! -s "$TMPD/model-po-shagu.jsonl" ]; then
        echo "  ок    БОЛЬНОЙ СЛУЧАЙ: свежая метка — второго переключения нет (антидребезг)"
    else
        echo "  ПЛОХО антидребезг не сработал"; ok=0
    fi
    # Скил, которому шаг не назначен, модель не трогает.
    if [ -z "$(вид_работы "keybindings-help")" ]; then
        echo "  ок    скил вне пайплайна модель не переключает"
    else
        echo "  ПЛОХО скил вне пайплайна получил вид работы"; ok=0
    fi
    if [ "$(вид_работы "spec-writing")" = "спека" ] && [ "$(вид_работы "harness-code-review")" = "ревью_кода" ]; then
        echo "  ок    имя скила переводится в вид работы таблицы"
    else
        echo "  ПЛОХО перевод имени скила в вид работы"; ok=0
    fi
    if [ "$(вид_работы "security-check")" = "безопасность" ]; then
        echo "  ок    security-check переводится в вид работы «безопасность»"
    else
        echo "  ПЛОХО security-check не переведён в вид работы"; ok=0
    fi
    AGENT_LINE=$(HARNESS_TASK="hr.проба" запись '{"tool_name":"Skill","tool_input":{"skill":"security-check"},"tool_response":{"success":true},"agent_id":"a1b2","session_id":"с1"}')
    if printf '%s' "$AGENT_LINE" | grep -q '"агент": "a1b2"'; then
        echo "  ок    запись скила помощника несёт поле «агент»"
    else
        echo "  ПЛОХО поле «агент» не записано: «$AGENT_LINE»"; ok=0
    fi
    # БОЛЬНОЙ СЛУЧАЙ (владелец 12.09.2026): устаревшая передача смены обязана
    # ОТЛОЖИТЬ смену модели — «ей надо полноценно передать контекст как при
    # смене сессии». Подставляем проект без передачи, но с коммитом за сегодня.
    TMPD2=$(mktemp -d)
    git -C "$TMPD2" init -q 2>/dev/null
    git -C "$TMPD2" -c user.email=п@п -c user.name=п commit -q --allow-empty -m проба 2>/dev/null
    mkdir -p "$TMPD2/docs/handover"
    rm -f "$TMPD2/метка"
    if PROJECT_DIR="$TMPD2" LOG_DIR="$TMPD2" MODEL_SWITCH_STAMP="$TMPD2/метка" \
       MODEL_SWITCH_PAUSE_MIN=0 переключить_модель "spec-writing" \
       && grep -q "передача смены устарела" "$TMPD2/model-po-shagu.jsonl" 2>/dev/null; then
        echo "  ок    БОЛЬНОЙ СЛУЧАЙ: без свежей передачи модель не меняется"
    else
        echo "  ПЛОХО смена модели прошла без свежей передачи смены"; ok=0
    fi
    rm -rf "$TMPD2"
    # БОЛЬНОЙ СЛУЧАЙ: ключ данных обязан решать ДЕЙСТВИЕ, а не только запись в
    # журнал. До 16.10.2026 его единицу не судил никто: правило «ключ включён —
    # зовём model.sh» держалось чтением кода. Ловушка вместо настоящего
    # переключения: подставные соседи пишут вызов в файл, и пустой файл при
    # ключе 1 — такой же провал, как лишний вызов при ключе 0.
    TMPD3=$(mktemp -d)
    printf 'модели:\n  спека: sonnet\nумолчание: haiku\n' > "$TMPD3/стенд.yaml"
    printf '#!/usr/bin/env bash\necho sonnet\n' > "$TMPD3/model-for.sh"
    printf '#!/usr/bin/env bash\n[ "${1:-}" = "--только-сессия" ] && { printf "%%s\\n" "$*" >> "$TMPD3/вызовы"; exit 0; }\necho "модель сейчас: opus"\n' > "$TMPD3/model.sh"
    printf '#!/usr/bin/env bash\nexit 0\n' > "$TMPD3/handover-check.sh"
    chmod +x "$TMPD3"/*.sh
    for want in 1 0; do
        rm -f "$TMPD3/вызовы" "$TMPD3/метка"
        sed -i "s/^переключать_на_границе_шага:.*/переключать_на_границе_шага: $want/" "$TMPD3/стенд.yaml" 2>/dev/null \
            || printf 'переключать_на_границе_шага: %s\n' "$want" >> "$TMPD3/стенд.yaml"
        grep -q '^переключать_на_границе_шага:' "$TMPD3/стенд.yaml" \
            || printf 'переключать_на_границе_шага: %s\n' "$want" >> "$TMPD3/стенд.yaml"
        TMPD3="$TMPD3" SCRIPTS_DIR="$TMPD3" MODELS_CONF="$TMPD3/стенд.yaml" \
            LOG_DIR="$TMPD3" MODEL_SWITCH_STAMP="$TMPD3/метка" \
            переключить_модель "spec-writing" >/dev/null 2>&1
        got=$([ -s "$TMPD3/вызовы" ] && echo 1 || echo 0)
        if [ "$got" = "$want" ]; then
            echo "  ок    ключ $want — вызов переключения $( [ "$want" = 1 ] && echo "сделан" || echo "не сделан")"
        else
            echo "  ПЛОХО ключ $want, а вызовов в ловушке: $(cat "$TMPD3/вызовы" 2>/dev/null | wc -l)"; ok=0
        fi
    done
    # С9-B (sample-35-model-switch-needs-rotation, п. 2): модель, выбранную владельцем,
    # граница шага в живой смене не меняет. Писателей model-switch.jsonl три:
    # владелец {было, стало}, «--только-сессия» и «--демоны»; запись демонов выбор
    # владельца не стирает, переключение по сессии — стирает. Ключ стенда — 1.
    sed -i "s/^переключать_на_границе_шага:.*/переключать_на_границе_шага: 1/" "$TMPD3/стенд.yaml"
    OWNER='{"ts":"2026-12-20T10:00:00+05:00","было":"opus","стало":"fable"}'
    DEMONS='{"ts":"2026-12-20T10:01:00+05:00","демоны":"haiku"}'
    SESSION_ONLY='{"ts":"2026-12-20T10:01:00+05:00","стало":"sonnet","только_сессия":true}'
    for kase in "владелец|$OWNER|0" "нет записи владельца||1" \
                "владелец, за ним демоны|$OWNER\n$DEMONS|0" \
                "владелец, за ним только сессия|$OWNER\n$SESSION_ONLY|1"; do
        name=${kase%%|*}; rest=${kase#*|}; records=${rest%|*}; want=${rest##*|}
        rm -f "$TMPD3/вызовы" "$TMPD3/метка" "$TMPD3/model-switch.jsonl" "$TMPD3/model-po-shagu.jsonl"
        [ -z "$records" ] || printf '%b\n' "$records" > "$TMPD3/model-switch.jsonl"
        TMPD3="$TMPD3" SCRIPTS_DIR="$TMPD3" MODELS_CONF="$TMPD3/стенд.yaml" \
            LOG_DIR="$TMPD3" MODEL_SWITCH_STAMP="$TMPD3/метка" \
            переключить_модель "spec-review" >/dev/null 2>&1
        got=$([ -s "$TMPD3/вызовы" ] && echo 1 || echo 0)
        noted=$(grep -c '"не_переключено":"выбор владельца"' "$TMPD3/model-po-shagu.jsonl" 2>/dev/null)
        if [ "$got" = "$want" ] && [ "${noted:-0}" = "$(( 1 - want ))" ]; then
            echo "  ок    С9-B $name: переключение $( [ "$want" = 1 ] && echo "сделано" || echo "не сделано, в журнале «выбор владельца»")"
        else
            echo "  ПЛОХО С9-B $name: вызовов в ловушке $got (ждали $want), записей «выбор владельца» ${noted:-0}"; ok=0
        fi
    done
    # Отказ model.sh (код 3 — в окне чужой вопрос) — не смена: журнал называет его отказом.
    for code in 3 0; do
        rm -f "$TMPD3/метка" "$TMPD3/model-switch.jsonl" "$TMPD3/model-po-shagu.jsonl"
        printf '#!/usr/bin/env bash\n[ "${1:-}" = "--только-сессия" ] && exit %s\necho "модель сейчас: opus"\n' "$code" > "$TMPD3/model.sh"
        SCRIPTS_DIR="$TMPD3" MODELS_CONF="$TMPD3/стенд.yaml" LOG_DIR="$TMPD3" MODEL_SWITCH_STAMP="$TMPD3/метка" \
            переключить_модель "spec-review" >/dev/null 2>&1
        got=$(sed -n 's/.*"не_переключено":"\([^"]*\)".*/\1/p' "$TMPD3/model-po-shagu.jsonl" 2>/dev/null)
        want=$([ "$code" = 0 ] || echo "отказ model.sh, код $code")
        if [ "$got" = "$want" ] && [ -s "$TMPD3/model-po-shagu.jsonl" ]; then
            echo "  ок    model.sh вернул $code — в журнале «${want:-смена}»"
        else
            echo "  ПЛОХО model.sh вернул $code — в журнале «$got», ждали «$want»"; ok=0
        fi
    done
    rm -rf "$TMPD3"
    rm -rf "$TMPD"
    [ "$ok" = 1 ] && { echo "САМОТЕСТ ПРОЙДЕН: 23 пути, первым — больной случай"; exit 0; }
    echo "САМОТЕСТ ПРОВАЛЕН"; exit 1
fi

PAYLOAD=$(cat) || беда "нагрузку со stdin прочитать не удалось"
# Дешёвый ранний выход: Read — на каждое чтение файла, а разбор карты стоит
# секунды. Дальше идут только вызов Skill и Read помощником, у которого именно
# file_path кончается на /SKILL.md: голое «SKILL.md» встречается и в тексте
# прочитанного файла, а кавычки внутри текста экранированы, и [^"] за ключ не
# выйдет. Точный суд — в python записи.
READ_SKILL_PATH='"file_path": ?"[^"]*/SKILL\.md"'
READ_BY_HELPER='"agent_id": ?"[^"]'
case "$PAYLOAD" in
    *'"tool_name":"Skill"'*|*'"tool_name": "Skill"'*) ;;
    *) [[ $PAYLOAD =~ $READ_SKILL_PATH && $PAYLOAD =~ $READ_BY_HELPER ]] || exit 0 ;;
esac
LINE=$(запись "$PAYLOAD") || exit 0   # коды 3/4/5 — законные «не наше дело»
[ -n "$LINE" ] || exit 0
mkdir -p "$(dirname "$SKILLS_LOG_PATH")" 2>/dev/null || беда "каталог журнала не создать"
printf '%s\n' "$LINE" >> "$SKILLS_LOG_PATH" 2>/dev/null || беда "в журнал $SKILLS_LOG_PATH не пишется"
# Модель — ПОСЛЕ записи в журнал: журнал важнее, и своя беда тут не должна
# отнимать у гейтов пайплайна машинную запись о вызове скила.
# Скил ПОМОЩНИКА модель СМЕНЫ не переключает: помощник работает в своей модели,
# а переключение подаёт /model в панель оркестратора (agent_id есть только во
# входе помощника).
SKILL_OF_SHIFT=$(printf '%s' "$PAYLOAD" | python3 -c 'import sys,json;d=json.load(sys.stdin);print("" if d.get("agent_id") else (d.get("tool_input") or {}).get("skill") or "")' 2>/dev/null) || SKILL_OF_SHIFT=""
переключить_модель "$SKILL_OF_SHIFT" || true
exit 0
