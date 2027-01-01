#!/usr/bin/env bash
#
# model-for.sh — какой моделью делать эту работу.
#
# Откуда взят. Владелец 12.09.2026: «автоматическое изменение моделей в
# зависимости от задач, например можно переключать на фейбл чтобы писать спеки
# для сложных задач или для каких то исследований».
#
# До этого модель выбиралась дважды за жизнь установки: AGENT_START_CMD — для
# смены, DEMON_MODEL — для ВСЕХ ночных вызовов разом. Ни один выбор не был
# связан с тем, что именно делается: сверка тем коммитов и разбор аварии шли
# на одной модели.
#
# Таблица «вид работы → модель» — данные (harness/config/models.yaml). Здесь
# только чтение и подстраховка. Неизвестный или пустой вид — ОТКАЗ (код 1,
# список видов в stderr): молчаливое умолчание прятало опечатку в имени вида, и
# вызов шёл на haiku, никому не видный. Решать, что делать с отказом, обязан
# вызывающий, а не эта таблица.
#
#   model-for.sh спека         → fable
#   model-for.sh ревью_кода <карточка>  → в опыте sonnet (MODEL_SONNET_TRIAL=1) модель
#                                по половине карточки, иначе таблица
#   model-for.sh дежурный      → haiku
#   model-for.sh что-то-новое  → отказ: код 1, stdout пуст, виды таблицы в stderr
#   model-for.sh --таблица     показать таблицу целиком
#   model-for.sh --selftest    самотест
#
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# Конфиги грузятся так, чтобы ОКРУЖЕНИЕ было старше файла: иначе проба,
# задавшая PROJECT_DIR или LOG_DIR, играет на боевом (улика 12.09.2026 —
# «/model» ушла в рабочую панель агента).
# shellcheck disable=SC1091
# Путь берётся по РЕАЛЬНОМУ файлу (readlink -f): pre-commit подключён в
# .git/hooks симлинком, и dirname дал бы .git/hooks, где библиотеки нет.
# Поймано первым же коммитом после правки, 12.09.2026.
source "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/lib/config.sh"
konf_zagruzit PROJECT_DIR LOG_DIR DEMON_MODEL MODEL_SONNET_TRIAL
# Библиотека имён обязательна: без неё проверка имени молча исчезает и ЛЮБАЯ
# модель из таблицы подменяется умолчанием — проба ревью кода 12.09.2026 дала
# «haiku, rc=0» там, где ждали «fable», и жалобу никто не увидел (демоны зовут
# с 2>/dev/null). Падать громко лучше, чем тихо отдавать не то.
# shellcheck disable=SC1091
source "$HERE/lib/models.sh"

PROJECT_DIR="${PROJECT_DIR:-$(cd "$HERE/.." && pwd)}"
MODELS_CONF="${MODELS_CONF:-$PROJECT_DIR/harness/config/models.yaml}"
# Умолчание живёт ЗДЕСЬ, а не только в файле данных: на свежей установке файла
# ещё нет, а демоны уже зовут — и пустая строка уронила бы им вызов.
FALLBACK="haiku"

таблица() {
    [ -r "$MODELS_CONF" ] || { echo "таблицы нет: $MODELS_CONF"; return 0; }
    MODELS_CONF="$MODELS_CONF" LIB_DIR="$HERE/lib" python3 - <<'PY'
import os, sys
sys.path.insert(0, os.environ["LIB_DIR"])
import live_config
try:
    d = live_config.load("models", os.environ["MODELS_CONF"])
except Exception as e:
    # Битый YAML — внятная строка, а не трейсбек на тридцать строк: эту команду
    # зовёт владелец и демон без вида работы (находка ревью кода 12.09.2026).
    print(f"таблица моделей не читается: {e.__class__.__name__}", file=sys.stderr)
    raise SystemExit(1)
for вид, модель in (d.get("модели") or {}).items():
    print(f"{вид:16} {модель}")
print(f"{'(умолчание)':16} {d.get('умолчание') or 'haiku'}")

PY
}

# Ручка владельца из канала (model.sh --демоны) старше таблицы для ДЕЖУРНЫХ
# видов: команда, которой он пользуется, обязана продолжать работать.
для_вида() {  # вид работы → имя модели
    local kind="${1:-}" handle="${DEMON_MODEL:-}" model="" rc=0
    if [ -r "$MODELS_CONF" ]; then
        model=$(MODELS_CONF="$MODELS_CONF" VID="$kind" CARD="${2:-}" TRIAL="${MODEL_SONNET_TRIAL:-0}" HOOKS_DIR="$HERE/hooks" LIB_DIR="$HERE/lib" LOG_DIR="${LOG_DIR:-}" python3 - <<'PY'
import os, sys
sys.path.insert(0, os.environ["LIB_DIR"])
import live_config
try:
    d = live_config.load("models", os.environ["MODELS_CONF"])
except Exception:
    raise SystemExit
вид = os.environ.get("VID", "")
таблица = d.get("модели") or {}
взято = таблица.get(вид)
if not взято:
    # Код 3 отличает отказ «вида нет» от битой таблицы (та идёт в умолчание).
    print(f"model-for: вид «{вид}» не из таблицы; допустимые виды: "
          + ", ".join(таблица), file=sys.stderr)
    raise SystemExit(3)
if os.environ.get("TRIAL") == "1" and os.environ.get("CARD"):
    опыт = d.get("опыт_sonnet") or {}
    if вид in (опыт.get("виды") or []) and опыт.get("модель"):
        import hashlib
        карточка = os.environ["CARD"]
        if int(hashlib.sha256(карточка.encode("utf-8")).hexdigest(), 16) % 2 == 0:
            взято = опыт["модель"]
            половина = "sonnet"
        else:
            половина = "opus"
        # Назначение — строка журнала; пишет единственный писатель model-guard.jsonl
        # (журнал() сторожа моделей): ворота писателей не терпят второго.
        sys.path.insert(0, os.environ["HOOKS_DIR"])
        import model_guard
        model_guard.журнал({"исход": "опыт: назначено", "вид": вид, "карточка": карточка,
                            "половина": половина, "модель": взято})
print(взято)
PY
) || rc=$?
    if [ "$rc" = 3 ]; then
        printf '%s [model-dlya] вид «%s»: не из таблицы, отказ\n' "$(date -Iseconds)" "$kind" \
            >> "$LOG_DIR/model-dlya.log" 2>/dev/null || true
        return 1
    fi
    fi
    # Ручка владельца — АВАРИЙНОЕ переопределение, а не главный источник: ключ
    # DEMON_MODEL задан на каждой установке, и «ключ старше таблицы» означало бы,
    # что таблицу не спросят никогда (находка ревью C-2). Пока ключ непуст,
    # дежурные виды идут по нему — команда «model.sh --демоны» работает как была.
    case "$kind" in
        дежурный|поиск|замер_речи)
            [ -n "$handle" ] && model="$handle" ;;
    esac
    if [ -z "$model" ] || ! model_imya_dopustimo "$model"; then
        printf '%s [model-dlya] вид «%s»: ответ «%s» не годится, беру %s\n' \
            "$(date -Iseconds)" "$kind" "$model" "$FALLBACK" \
            >> "$LOG_DIR/model-dlya.log" 2>/dev/null || true
        model="$FALLBACK"
    fi
    printf '%s' "$model"
}

# Каждый шаг пайплайна обязан иметь строку в таблице: шаг без модели уходит в
# умолчание, то есть тесты до кода и контракт пишет самая дешёвая модель — и
# никто этого не видит. Требование ОДНО, а не «либо-либо»: проверка, у которой
# верны оба исхода, не проверяет ничего.
шаги_покрыты() {  # 0 — все шаги покрыты, 1 — нет
    MODELS_CONF="${MODELS_CONF}" \
    PIPELINE_CONF="${PIPELINE_CONF:-$PROJECT_DIR/harness/config/pipeline.yaml}" \
    python3 "$HERE/model-steps.py"
}

selftest() {
    local ok=1 tmp
    tmp=$(mktemp -d)
    случай() {  # $1=ждём $2=refusal_out $3=зачем
        if [ "$1" = "$2" ]; then
            echo "  ок    $3"
        else
            echo "  ПЛОХО $3: ждали «$1», refusal_out «$2»"; ok=0
        fi
    }
    cat > "$tmp/models.yaml" <<'YAML'
модели:
  спека: fable
  код: opus
  дежурный: haiku
  ревью_кода: opus
умолчание: haiku
опыт_sonnet:
  виды: [ревью_кода]
  модель: sonnet
YAML
    случай "fable" "$(MODELS_CONF=$tmp/models.yaml LOG_DIR=$tmp DEMON_MODEL= для_вида спека)" \
        "спека идёт на fable — слово владельца"
    случай "opus" "$(MODELS_CONF=$tmp/models.yaml LOG_DIR=$tmp DEMON_MODEL= для_вида код)" \
        "код идёт на opus"
    # БОЛЬНОЙ СЛУЧАЙ: вида нет в таблице — отказ, а не тихое умолчание. Код
    # снимается через «|| rc=$?»: голый вызов под set -e оборвал бы самотест.
    local rc=0 refusal_out=""
    refusal_out=$(MODELS_CONF=$tmp/models.yaml LOG_DIR=$tmp DEMON_MODEL= для_вида новое-дело 2>/dev/null) || rc=$?
    случай "1" "$rc" "БОЛЬНОЙ СЛУЧАЙ: неизвестный вид — отказ с кодом 1"
    случай "" "$refusal_out" "БОЛЬНОЙ СЛУЧАЙ: при отказе stdout пуст"
    случай "haiku" "$(MODELS_CONF=$tmp/нет.yaml LOG_DIR=$tmp DEMON_MODEL= для_вида спека)" \
        "БОЛЬНОЙ СЛУЧАЙ: таблицы нет вовсе — умолчание, а не отказ"
    printf 'модели:\n  спека: "не-модель"\nумолчание: haiku\n' > "$tmp/битая.yaml"
    случай "haiku" "$(MODELS_CONF=$tmp/битая.yaml LOG_DIR=$tmp DEMON_MODEL= для_вида спека)" \
        "БОЛЬНОЙ СЛУЧАЙ: недопустимое имя из таблицы не уезжает в claude"
    случай "sonnet" "$(MODELS_CONF=$tmp/models.yaml LOG_DIR=$tmp DEMON_MODEL=sonnet для_вида дежурный)" \
        "ручка владельца (model.sh --демоны) старше таблицы"
    случай "fable" "$(MODELS_CONF=$tmp/models.yaml LOG_DIR=$tmp DEMON_MODEL=sonnet для_вида спека)" \
        "и при этом не трогает спеку: ручка — про дежурное"
    printf 'модели:\n  спека: claude-fable-5-1\nумолчание: haiku\n' > "$tmp/полное.yaml"
    случай "claude-fable-5-1" "$(MODELS_CONF=$tmp/полное.yaml LOG_DIR=$tmp DEMON_MODEL= для_вида спека)" \
        "полное имя модели принимается наравне с коротким"
    # БОЛЬНОЙ СЛУЧАЙ (ревью C-7): шаг пайплайна без строки в таблице.
    # Код возврата снимается через «|| rc=$?»: под set -e голый вызов, вернувший
    # 1, обрывает ВЕСЬ самотест молча — грабля «падение под set -e молчит».
    printf 'шаги:\n  обычная: [тесты, спека]\n' > "$tmp/pipeline.yaml"
    rc=0; MODELS_CONF="$tmp/models.yaml" PIPELINE_CONF="$tmp/pipeline.yaml" шаги_покрыты 2>/dev/null || rc=$?
    случай "1" "$rc" "БОЛЬНОЙ СЛУЧАЙ: шаг «тесты» без модели — красный"
    printf 'шаги:\n  обычная: [спека, код]\n' > "$tmp/пайплайн2.yaml"
    rc=0; MODELS_CONF="$tmp/models.yaml" PIPELINE_CONF="$tmp/пайплайн2.yaml" шаги_покрыты 2>/dev/null || rc=$?
    случай "0" "$rc" "все шаги покрыты — зелёный"
    # Опыт sonnet: чётность sha256 id (hr.opyt-chet — чётная, hr.opyt-nechet — нет).
    случай "sonnet" "$(MODELS_CONF=$tmp/models.yaml LOG_DIR=$tmp DEMON_MODEL= MODEL_SONNET_TRIAL=1 для_вида ревью_кода hr.opyt-chet)" \
        "опыт вкл: ревью кода sonnet-половины → sonnet"
    случай "opus" "$(MODELS_CONF=$tmp/models.yaml LOG_DIR=$tmp DEMON_MODEL= MODEL_SONNET_TRIAL=1 для_вида ревью_кода hr.opyt-nechet)" \
        "опыт вкл: ревью кода opus-половины → таблица"
    случай "opus" "$(MODELS_CONF=$tmp/models.yaml LOG_DIR=$tmp DEMON_MODEL= MODEL_SONNET_TRIAL=0 для_вида ревью_кода hr.opyt-chet)" \
        "опыт выкл: всё как было"
    случай "opus" "$(MODELS_CONF=$tmp/models.yaml LOG_DIR=$tmp DEMON_MODEL= MODEL_SONNET_TRIAL=1 для_вида ревью_кода)" \
        "опыт вкл, карточки нет: прежний вызов"
    rm -rf "$tmp"
    (( ok )) && { echo "SELFTEST: зелёный (15 путей, среди них пять больных случаев)"; return 0; }
    echo "SELFTEST: КРАСНЫЙ"; return 1
}

case "${1-}" in
    --таблица)   таблица ;;
    --selftest)  selftest ;;
    *)           для_вида "${1-}" "${2-}" || exit 1; echo ;;
esac
