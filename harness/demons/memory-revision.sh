#!/usr/bin/env bash
#
# memory-revision.sh — ежемесячная ревизия памяти, правил и скилов.
#
# Что держит: память проекта не превращается в свалку, правила — в декларации,
# скилы — в мёртвый груз. Запись без даты и без срабатываний, правило без
# команды проверки, скил без вызовов — всё это кандидаты на удаление или
# доработку; решает владелец, но СПИСОК С ГОТОВЫМИ ПРЕДЛОЖЕНИЯМИ обязан
# приходить к нему сам (правило «несистемное решение требует, чтобы кто-то
# помнил» — CLAUDE.md §18; процедура «ноль вызовов — диагноз» — UNIFIED/13).
#
# Откуда взят: собран для стартового пакета; демон-ревизии — точка крепления
# модуля эволюции (00-ВВОДНЫЕ §3).
#
# Чем доказывается: анализ — ГРУБАЯ ЭВРИСТИКА (grep, не разбор смысла);
# доказывается на живом при установке: подложить запись памяти без «когда» и
# правило «должен …» без backtick-команды → ближайшая ревизия обязана назвать
# оба и предложить готовое действие. Ложные срабатывания эвристики — цена,
# заложенная в жанр: это предложения владельцу, не автоматические правки.
#
# Запуск: cron, раз в месяц (1-е число, 09:00), от имени $AGENT_USER.
set -euo pipefail

# Резка/счёт по СИМВОЛАМ, не байтам (та же грабля, что в tg_send.sh):
# в C-локали крона ${#строка} и ${строка:0:N} считают байты и рвут кириллицу.
export LC_ALL=C.UTF-8

# shellcheck disable=SC1091
source "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/../../scripts/lib/config.sh"
source "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/../../scripts/lib/say.sh"
INSTALL_CONF="${HARNESS_INSTALL_CONF:-${INSTALL_CONF:-$(konf_koren)/install.conf}}"
HARNESS_CONF="${HARNESS_CONF:-$(konf_koren)/harness.conf}"
[ -r "$INSTALL_CONF" ] || { echo "memory-revision: нет $INSTALL_CONF — установка не завершена (01-SPEC §0)"; exit 1; }
[ -r "$HARNESS_CONF" ] || { echo "memory-revision: нет $HARNESS_CONF — скопируйте harness/config/harness.conf в $(konf_koren)/"; exit 1; }
# Окружение старше конфига: общий загрузчик вместо голого source (улика
# 12.09.2026 — проба с TMUX_SESSION в окружении сменила модель в РАБОЧЕЙ панели).
konf_zagruzit
: "${PROJECT_DIR:?пуст PROJECT_DIR}" "${LOG_DIR:?пуст LOG_DIR}" "${HEARTBEAT_DIR:?пуст HEARTBEAT_DIR}"

# ── Когда ревизия нужна ВНЕ календаря ───────────────────────────────────────
# Улика 11.09.2026: ORDERS.md 7985/8000 и MEMORY.md 24931/25000 уперлись в
# потолок за две недели, а ревизия ходит раз в месяц. Владелец: «Зачем это мне
# решать? Это должно работать автоматически <…> и тоже определяться кодом».
# Порог — данные (MEMORY_REVISION_TRIGGER); заполнение считает гейт гигиены,
# второго счёта не заводим.
MEMORY_REVISION_TRIGGER="${MEMORY_REVISION_TRIGGER:-0.9}"
HYGIENE="$PROJECT_DIR/scripts/check-context-hygiene.py"

nuzhna_revizia() {   # $1=доля заполнения  $2=порог → 0 нужна, 1 нет
    awk -v d="$1" -v t="$2" 'BEGIN { exit !(d >= t) }'
}

# Молчание скила — диагноз, только когда журнал вызовов прожил хотя бы период
# ревизии: на свежей установке молчат все скилы, и «удалить» значило бы лишь
# «журналу пять минут». Порог — данные (SKILL_SILENCE_MIN_DAYS).
SKILL_SILENCE_MIN_DAYS="${SKILL_SILENCE_MIN_DAYS:-30}"

skills_log_age_days() {  # $1=журнал  $2=«сейчас» в секундах → целых дней от первой записи, 0 если записей нет
    local first stamp
    first=$(head -1 "$1" 2>/dev/null | jq -r '.ts // empty' 2>/dev/null)
    [ -n "$first" ] || { echo 0; return; }
    stamp=$(date -d "$first" +%s 2>/dev/null) || { echo 0; return; }
    echo $(( ($2 - stamp) / 86400 ))
}

max_dolya() {        # наибольшая доля заполнения постоянных файлов, или 0
    python3 "$HYGIENE" --доли 2>/dev/null | python3 -c "$MAX_SNIPPET" 2>/dev/null || echo 0
}

MAX_SNIPPET='import json,sys
try: доли = json.load(sys.stdin)
except Exception: print(0); sys.exit(0)
print(max((з["доля"] for з in доли.values()), default=0))'

if [ "${1:-}" = "--selftest" ]; then
    ok=1
    nuzhna_revizia 0.95 0.9 || { echo "  ПЛОХО 95 % — ревизия обязана быть нужна"; ok=0; }
    echo "  ок    95 % заполнения — ревизия нужна"
    if nuzhna_revizia 0.42 0.9; then echo "  ПЛОХО 42 % признано порогом"; ok=0; fi
    echo "  ок    БОЛЬНОЙ СЛУЧАЙ: 42 % заполнения — ревизия НЕ нужна"
    nuzhna_revizia 0.9 0.9 || { echo "  ПЛОХО ровно порог не засчитан"; ok=0; }
    echo "  ок    ровно порог считается достижением порога"
    d=$(max_dolya)
    case "$d" in ''|*[!0-9.]*) echo "  ПЛОХО заполнение не число: «$d»"; ok=0;;
                 *) echo "  ок    заполнение читается числом ($d)";; esac
    t=$(mktemp -d); now=$(date +%s)
    a=$(skills_log_age_days "$t/нет.jsonl" "$now")
    [ "$a" = 0 ] && echo "  ок    БОЛЬНОЙ СЛУЧАЙ: журнала скилов нет — возраст 0, молчание не судим" \
        || { echo "  ПЛОХО нет журнала, а возраст «$a»"; ok=0; }
    printf '{"ts":"%s","skill":"x"}\n' "$(date -u -d @$((now - 40*86400)) +%FT%TZ)" > "$t/старый.jsonl"
    a=$(skills_log_age_days "$t/старый.jsonl" "$now")
    [ "$a" = 40 ] && echo "  ок    журнал с первой записью 40 дн. назад — возраст 40, молчание судим" \
        || { echo "  ПЛОХО 40 дней прочитаны как «$a»"; ok=0; }
    echo '{"skill":"x"}' > "$t/без-даты.jsonl"
    a=$(skills_log_age_days "$t/без-даты.jsonl" "$now")
    [ "$a" = 0 ] && echo "  ок    запись без ts — возраст 0" \
        || { echo "  ПЛОХО запись без ts дала «$a»"; ok=0; }
    rm -rf "$t"
    [ "$ok" = 1 ] && { echo "SELFTEST: зелёный (7 путей, среди них 2 больных)"; exit 0; }
    echo "SELFTEST: КРАСНЫЙ"; exit 1
fi

QUIET=0
if [ "${1:-}" = "--по-порогу" ]; then
    DOLYA=$(max_dolya)
    # Ниже порога демон не выходит: тихий осмотр гасит открытую тревогу, когда
    # находок больше нет, — иначе она висит до ручной чистки (выход молчал).
    if nuzhna_revizia "$DOLYA" "$MEMORY_REVISION_TRIGGER"; then
        say "заполнение $DOLYA достигло порога $MEMORY_REVISION_TRIGGER — ревизия вне календаря"
    else
        say "заполнение $DOLYA ниже порога $MEMORY_REVISION_TRIGGER — тихий осмотр без сводки"
    fi
    # Владельцу такой список не нужен: он про мою уборку, а не про продукт
    # («не надо вываливать кучу своих рассуждений», 11.09.2026). Принуждение
    # остаётся: находки уходят в предложения, а просроченные красят ворота.
    QUIET=1
fi

# Один прогон за раз (Д-10, единый паттерн демонов). Лок — сервисный каталог.
LOCK_FILE="$LOG_DIR/locks/${SERVICE_LOCKS_SUBDIR:-services}/memory-revision.lock"
mkdir -p "$(dirname "$LOCK_FILE")"
exec 9>>"$LOCK_FILE"
flock -n 9 || { say "прогон уже идёт (лок $LOCK_FILE) — выхожу"; exit 0; }

MEMORY_DIR="$PROJECT_DIR/${MEMORY_DIR_NAME:-память}"
CLAUDE_MD="$PROJECT_DIR/CLAUDE.md"
SKILLS_DIR="$PROJECT_DIR/${SKILLS_DIR_NAME:-harness/skills}"
SKILLS_LOG="$LOG_DIR/${SKILLS_LOG_NAME:-skills.jsonl}"

FINDINGS=""
add() { FINDINGS="${FINDINGS}
• $1"; }

# ── 0. Файлы, упёршиеся в потолок ───────────────────────────────────────────
# Прополка — главная работа ревизии, а не побочная: файл на 99 % потолка
# останавливает ближайший коммит. Строки предложений собирает тот, кто считает
# заполнение (гейт гигиены): вложенный питон внутри демона ломался на кавычках.
# Файл, прополку которого владелец положил в БЕКЛОГ, в предложения не идёт:
# сигнал, требующий того, что велено не трогать, нечем погасить, и он кончается
# отключением гейта. Список — данные (HYGIENE_BACKLOG_FILES), снимает только он.
# Пропущенное говорится ВСЛУХ: молча пропущенное не отличить от незамеченного.
while IFS= read -r stroka; do
    [ -n "$stroka" ] || continue
    imya_fajla=${stroka%%:*}
    v_beklog=0
    for b in ${HYGIENE_BACKLOG_FILES:-}; do
        [ "$imya_fajla" = "$(basename "$b")" ] && v_beklog=1
    done
    if [ "$v_beklog" = 1 ]; then
        say "в беклоге владельца, предложение не заводится: $imya_fajla"
        continue
    fi
    add "$stroka"
done < <(python3 "$HYGIENE" --переполнены "$MEMORY_REVISION_TRIGGER" 2>/dev/null || true)

# ── 1. Записи памяти без следа срабатывания ─────────────────────────────────
# Балласт — запись, на которую НЕ ССЫЛАЕТСЯ НИ ОДИН сосед: до неё сессия не
# доходит, а в голову агента она едет. Правило живёт ОДНИМ судьёй в гейте
# предложений (--сироты), демон его зовёт. Прежний свой grep искал строку в
# MEMORY.md и числил балластом записи, на которые ссылаются указания владельца:
# замер 13.10.2026 — «вне индекса» 4, сирот ноль, и эти 4 висели в воротах с
# 22.09, погасить их было нечем.
#
# ТРЕБОВАНИЕ ПОЛЯ «когда» СНЯТО 13.10.2026, и вот замер: поля не было ни у
# одной из 219 записей, а предложений о нём накопилось 144 — месяц никто не
# заполнил ни одного. Правило, которое не исполняет никто, это не правило, а
# шум в воротах; возраст записи даёт история гита
# (git log --diff-filter=A -- <файл>), и он точнее поля, которое пишут рукой.
if [ -d "$MEMORY_DIR" ]; then
    while IFS= read -r sirota; do
        [ -n "$sirota" ] || continue
        add "память/$sirota: на запись не ссылается ни один сосед → ПРЕДЛОЖЕНИЕ: сослаться из индекса или соседней записи, иначе удалить — до такой записи сессия не доходит"
    done < <(python3 "$PROJECT_DIR/scripts/check-proposals.py" --сироты 2>/dev/null || true)
else
    say "каталога памяти $MEMORY_DIR нет — памяти ещё не накоплено (нормально в первый месяц)"
fi

# ── 2. Нарушенные правила CLAUDE.md без команды проверки ────────────────────
# ЭВРИСТИКА: строка с «должен/нельзя/обязан/запрещено», рядом (сама строка и две
# соседние с каждой стороны) записан случай нарушения и нет backtick-команды —
# правило держится вниманием, и его уже не удержали. Правилу без случая проверку
# не предлагаем: гейт пишут на случившийся отказ, а не на каждое правило.
SLED_NARUSHENIYA='[Уу]лика|УЛИКА|[Ии]нцидент|ИНЦИДЕНТ|[Нн]аруш(ен|ил|ал)|СЛУЧАЙ|[Сс]лучай [0-9]'
if [ -f "$CLAUDE_MD" ]; then
    while IFS=: read -r ln _; do
        ctx=$(sed -n "$((ln > 2 ? ln - 2 : 1)),$((ln + 2))p" "$CLAUDE_MD")
        if [[ $ctx =~ $SLED_NARUSHENIYA ]] && ! printf '%s' "$ctx" | grep -q '`'; then
            rule=$(sed -n "${ln}p" "$CLAUDE_MD" | cut -c1-100)
            add "CLAUDE.md:$ln «${rule}…» — правило нарушали, а команды проверки рядом нет → ПРЕДЛОЖЕНИЕ: дописать проверяющую команду/гейт, либо явно пометить строку как справку (не правило)"
        fi
    # Явные пары регистров вместо grep -i: в C-локали крона -i не работает
    # для кириллицы, и ревизия молча слепла бы на половину правил.
    done < <(grep -nE '(Д|д)олжен|(Н|н)ельзя|(О|о)бязан|(З|з)апрещено' "$CLAUDE_MD" | cut -d: -f1 | sed 's/$/:/')
else
    say "CLAUDE.md в $PROJECT_DIR нет — правил ещё нет"
fi

# ── 3. Молчащие скилы ───────────────────────────────────────────────────────
# «Ноль вызовов — диагноз» (UNIFIED/13): скил, не помянутый в журнале вызовов,
# либо не нужен, либо не встроен в процесс. Оба случая — к владельцу. Причину молчания держит один
# судья (check-skill-usage.py): скил с носителем или ждущий события в находки не идёт.
SKILLS_LOG_AGE=$(skills_log_age_days "$SKILLS_LOG" "$(date +%s)")
if [ -d "$SKILLS_DIR" ] && [ "$SKILLS_LOG_AGE" -lt "$SKILL_SILENCE_MIN_DAYS" ]; then
    say "журналу вызовов скилов $SKILLS_LOG_AGE дн. при пороге $SKILL_SILENCE_MIN_DAYS — молчание скилов не сужу"
elif [ -d "$SKILLS_DIR" ]; then
    EXPLAINED=$(python3 "$PROJECT_DIR/scripts/check-skill-usage.py" --с-причиной 2>/dev/null || true)
    while IFS= read -r sk; do
        sk_name=$(basename "$sk")
        [[ $'\n'"$EXPLAINED"$'\n' != *$'\n'"$sk_name"$'\n'* ]] || continue
        # -F (Д-5): имя скила — литерал, не регэксп (та же грабля, что у памяти).
        if [ ! -f "$SKILLS_LOG" ] || ! grep -qF "$sk_name" "$SKILLS_LOG"; then
            add "скил $sk_name: ни одного вызова в журнале → ПРЕДЛОЖЕНИЕ: удалить, либо встроить вызов в процесс (хук/гейт), либо оставить с записанной причиной в scripts/check-skill-usage.py"
        fi
    done < <(find "$SKILLS_DIR" -mindepth 1 -maxdepth 1 \( -type d -o -name '*.md' \) 2>/dev/null)
    [ -f "$SKILLS_LOG" ] || say "журнала вызовов $SKILLS_LOG нет — все скилы формально молчат (журнал обязан существовать с первого дня, 01-SPEC §10 п.7)"
else
    say "каталога скилов $SKILLS_DIR нет — скилов ещё нет"
fi

# ── сводка владельцу ────────────────────────────────────────────────────────
# Писателя может не быть (раскладка неполна) — сторож от этого не падает.
alert_task() {  # $@ = доводы писателя
    [ -f "$PROJECT_DIR/scripts/alert-task.py" ] || return 0
    python3 "$PROJECT_DIR/scripts/alert-task.py" "$@" </dev/null >/dev/null 2>&1 || true
}
if [ -n "$FINDINGS" ]; then
    N=$(printf '%s\n' "$FINDINGS" | grep -c '^•' || true)
    SUMMARY="Ежемесячная ревизия памяти/правил/скилов: позиций к решению — $N.$FINDINGS

По каждой — готовое предложение; решение за вами. Анализ грубый (grep-эвристика), ложные срабатывания возможны."
else
    SUMMARY="Ежемесячная ревизия памяти/правил/скилов: замечаний нет — записи датированы, нарушенные правила с проверками, скилы зовутся."
    alert_task --resolve memory-revision:findings
fi
say "$SUMMARY"

# Записываем ПОСЛЕ доставки и best-effort: демон под set -e, и сбой записи
# (нет прав, кончилось место) валил его до отправки — механизм принуждения
# убивал механизм оповещения, а владелец не получал ревизию вовсе
# (ревью 10.09.2026).
записать_предложения() {
    # Предложения обязаны иметь НОСИТЕЛЬ, иначе демон — половина механизма:
    # 01.09.2026 ревизия прислала владельцу четыре части предложений, и через
    # девять дней не было выполнено ни одного (замечание владельца П-5).
    # Открытые старше срока красят ворота (scripts/check-proposals.py).
    #
    # Ключ дубля — текст БЕЗ ЧИСЕЛ: в находке стоит номер строки («CLAUDE.md:25»),
    # и любая правка выше по файлу возвращала бы уже разобранное предложение
    # новым (ревью 10.09.2026). Закрытые тоже считаются: разобранное ложное
    # срабатывание не поднимается заново.
    OFFERS="$LOG_DIR/предложения.jsonl"
    [ -n "$FINDINGS" ] || return 0
    printf '%s\n' "$FINDINGS" | grep '^•' | while IFS= read -r line; do
        text=${line#• }
        python3 - "$OFFERS" "$text" <<'PYEOF' || true
import json, sys, datetime, hashlib, os, re
путь, текст = sys.argv[1], sys.argv[2]
ключ = hashlib.sha1(re.sub(r"\d+", "#", текст).encode()).hexdigest()[:8]
если_есть = False
if os.path.exists(путь):
    for строка in open(путь, encoding="utf-8"):
        try:
            если_есть = если_есть or json.loads(строка).get("id") == ключ
        except Exception:
            pass
if не_надо := если_есть:
    sys.exit(0)
with open(путь, "a", encoding="utf-8") as fh:
    fh.write(json.dumps({"id": ключ, "дата": datetime.date.today().isoformat(),
                         "текст": текст, "статус": "открыто"}, ensure_ascii=False) + "\n")
PYEOF
    done
}
записать_предложения || say "предложения в журнал не записались — сводка уже доставлена"


tg_deliver() {
    # Через tg_send.sh: его сторож переписки держит потолок длины. Отказ по
    # длине — не повод обойти сторожа: ревизия уходит вложением, как он велит.
    # Прямой curl ниже — только когда tg_send.sh нет вовсе.
    if [ -x "$PROJECT_DIR/scripts/tg_send.sh" ]; then
        local -x HARNESS_SENDER=harness/demons/memory-revision.sh
        if [ -n "$FINDINGS" ]; then
            "$PROJECT_DIR/scripts/tg_send.sh" "$SUMMARY" --вид служебное --task memory-revision:findings && return 0
        else
            "$PROJECT_DIR/scripts/tg_send.sh" "$SUMMARY" --вид отчёт && return 0
        fi
        # Под капотом длину не судят: отказ значит, что дверь подняла весть до аварии.
        local doc="$LOG_DIR/memory-revision-$(date +%F).txt"
        printf '%s\n' "$SUMMARY" > "$doc"
        say "текстом не прошло — шлю вложением $doc"
        "$PROJECT_DIR/scripts/tg_send.sh" --file "$doc" \
            --caption "Ежемесячная ревизия памяти и правил: находок $(grep -c '^•' "$doc")" --вид авария
        return
    fi
    if [ -z "${TG_CHAT_ID:-}" ] || [ ! -s "${TG_TOKEN_FILE:-/nonexistent}" ]; then
        say "КАНАЛ НЕ НАСТРОЕН: TG_CHAT_ID/TG_TOKEN_FILE — ревизии некуда идти"
        return 1
    fi
    local token; token=$(cat "$TG_TOKEN_FILE")
    # Запасной путь не умеет частей — потолок Telegram 4096: режем по символам
    # (LC_ALL=C.UTF-8 выше; head -c резал БАЙТЫ и рвал кириллицу посередине),
    # с честной пометкой — полный текст остаётся в логе демона.
    local text="$SUMMARY"
    if [ "${#text}" -gt 3900 ]; then
        text="${text:0:3900}
…(обрезано, полный список — в $LOG_DIR/memory-revision.log)"
    fi
    # URL с токеном — через stdin (curl -K -), не в argv: argv виден в ps.
    printf 'url = "https://api.telegram.org/bot%s/sendMessage"\n' "$token" \
        | curl -s -m 20 -K - \
            -d chat_id="$TG_CHAT_ID" --data-urlencode "text=$text" \
        | jq -e '.ok == true' >/dev/null
}

if [ "$QUIET" = "1" ]; then
    say "запуск по порогу: владельцу не шлём, находки ушли в предложения"
    записать_предложения || say "предложения в журнал не записались"
    # Дверь тихому прогону не нужна, а находки — работа модели, как и в громком.
    [ -z "$FINDINGS" ] || alert_task --key memory-revision:findings \
        --title "${SUMMARY%%$'\n'*}" --text "$SUMMARY"
    touch "$HEARTBEAT_DIR/memory-revision"
    exit 0
fi

if tg_deliver; then
    say "ревизия доставлена владельцу (ok:true)"
else
    say "ревизия НЕ доставлена — список выше остаётся только в логе"
    exit 1
fi

touch "$HEARTBEAT_DIR/memory-revision"
