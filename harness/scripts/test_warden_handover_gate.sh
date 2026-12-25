#!/usr/bin/env bash
# Проба: смена сессии невозможна, пока передача дел не написана.
#
# Откуда взята. Владелец 18.10.2026 прислал беду с ДРУГОГО своего сервера:
# «Лимит подписки. И смена сессии. Но без полноценной передачи, потому, что
# возник лимит и модель не может сделать передачу. Соответственно ротация
# сессии надо чтобы была невозможна если передача не состоялась».
#
# Что делало это возможным. rotate_clear подаёт в панель поручение регламента
# («перепиши STATE.md, допиши передачу, отчитайся») и ждёт двух признаков:
# ход завершён И панель молчит. Под лимитом ход не НАЧИНАЕТСЯ вовсе, и оба
# признака читаются так же, как после честно отработанного регламента.
# Молчание смены под лимитом и молчание смены, доделавшей дела, для сторожа
# выглядели одинаково — после чего он подавал «/clear».
#
# Судятся две двери, обе из ЖИВЫХ файлов (пути берутся из окружения, иначе
# испорченная мутацией копия до пробы не доходит — [[probe-loads-the-live-mechanism]]):
#   1. ротация_разрешена — чистая функция сторожа, решающая «менять ли сессию»;
#   2. handover-check.sh --после <миг> — судья «передача обновлена ПОСЛЕ мига».
#
# Имена переменных ЛАТИНИЦЕЙ: bash не берёт кириллические идентификаторы
# ([[cyrillic-in-bash-names]]).
set -uo pipefail
export LC_ALL=C.UTF-8

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
source "$HERE/lib/selftest_cases.sh"

WARDEN="${HARNESS_SESSION_WARDEN:-$HERE/../harness/demons/session-warden.sh}"
HANDOVER_CHECK="${HARNESS_HANDOVER_CHECK:-$HERE/handover-check.sh}"
STAND=$(mktemp -d)
trap 'rm -rf "$STAND"' EXIT

# ── дверь 1: чистая функция сторожа ────────────────────────────────────────
FUNC="$STAND/reshenie.sh"
. "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/lib/test_helpers.sh"
WARDEN_TEXT="$STAND/warden-text.sh"; warden_text "$WARDEN" > "$WARDEN_TEXT"
sed -n '/^ротация_разрешена() {$/,/^}$/p' "$WARDEN_TEXT" > "$FUNC"
case_check "решающая функция вынута из файла сторожа" \
    "да" "$([ -s "$FUNC" ] && echo да || echo нет)"

reshenie() {  # $1=передача свежа $2=лимит держится $3=принуждение $4=причина; печатает текст
    bash -c 'set -uo pipefail; source "$1"; ротация_разрешена "$2" "$3" "$4" "$5"' \
        _ "$FUNC" "$1" "$2" "$3" "${4:-}" 2>&1
}

# Слово И код возврата одной строкой «слово;код»: вызывающий в сторожe смотрит
# на КОД, журнал печатает СЛОВО, и мутация, разведшая их, обязана краснить.
verdikt() {  # те же доводы; печатает «да;0» или «нет;1»
    local out rc=0
    out=$(reshenie "$@") || rc=$?
    printf '%s;%s\n' "${out%%:*}" "$rc"
}

echo "── БОЛЬНОЙ СЛУЧАЙ 18.10.2026: передачи нет, а сессию меняют ──"
case_check "передача НЕ обновлялась после поручения — ротации нет" \
    "нет;1" "$(verdikt 0 0 0)"
OTKAZ_PEREDACHA=$(reshenie 0 0 0)
case_check "отказ называет причину словом «передача»" \
    "да" "$(grep -qi "передач" <<< "$OTKAZ_PEREDACHA" && echo да || echo нет)"
# Лимит объясняет, ПОЧЕМУ передачи нет, а не запрещает смену при её наличии:
# подавленная ротация доводит окно до автосжатия (улика сторожа 11.08.2026).
case_check "передачи нет и держится лимит — ротации нет" \
    "нет;1" "$(verdikt 0 1 0)"
OTKAZ_LIMIT=$(reshenie 0 1 0)
case_check "отказ по лимиту называет причиной лимит, а не передачу" \
    "да" "$(grep -qi "лимит" <<< "$OTKAZ_LIMIT" && echo да || echo нет)"
case_check "передача есть, но держится лимит — меняем: терять уже нечего" \
    "да;0" "$(verdikt 1 1 0)"

echo "── ЗДОРОВАЯ ПОЛОВИНА: работа смены не остановлена ──"
case_check "передача написана, лимита нет — ротация идёт" \
    "да;0" "$(verdikt 1 0 0)"

echo "── ЗАКОННАЯ ДВЕРЬ: принуждение с названной причиной ──"
case_check "принуждение БЕЗ причины — отказ (дверь без причины не дверь)" \
    "нет;1" "$(verdikt 0 0 1 "")"
case_check "принуждение С причиной — ротация идёт" \
    "да;0" "$(verdikt 0 0 1 "смена модели по слову владельца")"
case_check "принуждение не отменяет лимит: писать передачу всё равно нечем" \
    "нет;1" "$(verdikt 0 1 1 "смена модели")"

# ── дверь ВСТАВЛЕНА в разрушительный путь, а не просто написана ────────────
# Находка ревью F1-gen-06: прежняя редакция пробы судила только чистую функцию,
# и удаление ЗОВА двери из rotate_clear/rotate_full оставляло пробу зелёной —
# «функция написана» и «функция позвана» разные факты
# ([[a-port-written-but-never-wired]]).
telo() {  # $1 = имя функции сторожа; печатает её тело
    sed -n "/^$1() {\$/,/^}\$/p" "$WARDEN_TEXT"
}

dver_vyshe() {  # $1 = тело функции, $2 = образец разрушительной строки
    local dver razrush
    dver=$(grep -n 'дверь_ротации' <<< "$1" | head -1 | cut -d: -f1 || true)
    razrush=$(grep -n -- "$2" <<< "$1" | head -1 | cut -d: -f1 || true)
    if [ -n "$dver" ] && [ -n "$razrush" ] && [ "$dver" -lt "$razrush" ]; then
        echo да
    else
        echo "нет (дверь: ${dver:-нет}, разрушение: ${razrush:-нет})"
    fi
}

TELO_CLEAR=$(telo rotate_clear)
TELO_FULL=$(telo rotate_full)
case_check "тела обоих путей ротации вынуты из файла сторожа" \
    "да;да" "$([ -n "$TELO_CLEAR" ] && echo -n "да" || echo -n "нет");$([ -n "$TELO_FULL" ] && echo да || echo нет)"
case_check "быстрый путь: дверь спрошена ДО «/clear»" \
    "да" "$(dver_vyshe "$TELO_CLEAR" 'agent_rotation_prompt "/clear"')"
case_check "тяжёлый путь: дверь спрошена ДО подачи выхода в панель" \
    "да" "$(dver_vyshe "$TELO_FULL" '"$send_fn" "$PROMPT"')"

# ── метка «об отказе сказано»: имя файла — буквы, а не обрывки байтов ───────
# В кроне локаль C: побайтовая замена рвала кириллицу, и имя rotate-refused.* было не UTF-8.
metka_otkaza() {  # печатает имена меток после отказа двери в локали крона
    ( set +u; source "$FUNC"; eval "$(sed -n '/^дверь_ротации() {/,/^}/p' "$WARDEN_TEXT")"
      LOG_DIR="$STAND/log-metka"; rm -rf "$LOG_DIR"; mkdir -p "$LOG_DIR"; SESSION_ID=smena
      миг_начала_сессии() { echo 0; }; отказов_подряд() { echo 0; }; лимит_сейчас() { echo 0; }
      передача_после() { echo 0; }; откат_без_передачи() { return 1; }; подавлен_кулдауном() { return 1; }
      say() { :; }; jlog() { :; }; tg_send() { return 0; }
      export LC_ALL=C
      дверь_ротации 0
      python3 -c 'import os, sys; print(*(n.decode("utf-8", "replace") for n in os.listdir(os.fsencode(sys.argv[1]))))' "$LOG_DIR" ) 2>/dev/null
}
case_check "БОЛЬНОЙ СЛУЧАЙ: имя метки отказа — целые русские слова" \
    "rotate-refused.передача-дел.told" "$(PYTHONUTF8=1 metka_otkaza)"

# ── ожидание передачи при живых помощниках ──────────────────────────────────
# Счётчики помощников перерисовывают панель: простой панели 0, а смена давно молчит.
# Живое тело обновить_роль до двери передачи; паузы, tmux и панель подменены.
echo "── ОЖИДАНИЕ ПЕРЕДАЧИ: конец хода виден по транскрипту, панель перерисовывается ──"
# Порог простоя и возраст записей — в тысячах секунд: цикл ожидания сам идёт минуту и больше на
# занятой машине, и запись «моложе порога» успевала состариться.
ozhidanie() {  # $1 = сколько секунд молчит транскрипт, $2 = метка конца хода старше последней записи на столько сек («нет» — метки сессии нет); печатает «ход» | «срок»
    ( set +u
      source "$FUNC"
      for fn in обновить_роль handover_idle finishing_transcript_idle последняя_запись_транскрипта turn_duration_epoch \
                ход_завершён_после ход_завершён_сессии выход_из_ротации; do
          eval "$(sed -n "/^$fn() {/,/^}/p" "$WARDEN_TEXT")"
      done
      SHIFT_TRANSCRIPT="$STAND/smena.jsonl"; SHIFT_SESSION_ID=smena; HARNESS_SCRIPTS="$STAND/net"
      LOG_DIR="$STAND/log-ozhidanie"; rm -rf "$LOG_DIR"; mkdir -p "$LOG_DIR"
      last=$(( $(/usr/bin/date +%s) - $1 ))
      # Поручение подано за 50 минут до последней записи: «date +%s» самого обновить_роль отвечает этим мигом.
      date() { if [ "$*" = +%s ] && [ "${FUNCNAME[1]}" = обновить_роль ]; then echo $(( last - 3000 )); else /usr/bin/date "$@"; fi; }
      printf '{"type":"assistant","timestamp":"%s"}\n' "$(/usr/bin/date -u -d "@$last" +%Y-%m-%dT%H:%M:%SZ)" > "$SHIFT_TRANSCRIPT"
      # Общая метка свежая всегда: её пишет любая сессия, и судить по ней нельзя.
      echo "$last" > "$LOG_DIR/turn-end.stamp"
      [ "$2" = нет ] || echo $(( last - $2 )) > "$LOG_DIR/turn-end.smena.stamp"
      sleep() { :; }; jlog() { :; }; tg_send() { :; }; rotation_flag_put() { :; }; снять_вопрос_аварийно() { :; }
      флаг_роли_путь() { echo "$STAND/flag"; }; жив_tmux() { return 0; }; agent_prompt() { return 0; }
      дверь_ротации() { [ "$1" = 0 ]; }; handover_on_rotation() { echo модель; }; shift_key_limited() { return 1; }
      простой_панели() { echo 0; }; say() { echo "$*"; }
      ROTATE_IDLE_SEC=12000 ROTATE_FINISH_TIMEOUT_SEC=900
      обновить_роль proba оркестратор контекст 2>/dev/null \
          | sed -n 's/^агент закончил ход.*/ход/p; s/^срок 900с вышел.*/срок/p' )
}
case_check "БОЛЬНОЙ СЛУЧАЙ 22.12: ход закончен, транскрипт молчит дольше порога — преемник сразу" "ход" "$(ozhidanie 30000 0)"
case_check "транскрипт молчит меньше порога — ждём дальше, решает срок" "срок" "$(ozhidanie 2000 0)"
case_check "ход не закончен, молчит долгий инструмент — решает срок" "срок" "$(ozhidanie 30000 нет)"
case_check "ход возобновился после метки, инструмент молчит, панель живая — ждём, решает срок" "срок" "$(ozhidanie 30000 600)"

# ── дверь 2: судья свежести передачи ОТНОСИТЕЛЬНО мига поручения ────────────
echo "── СУДЬЯ ПЕРЕДАЧИ: сравнение с мигом поручения, а не с порогом возраста ──"
PROEKT="$STAND/proekt"
mkdir -p "$PROEKT/docs/handover"
git -C "$PROEKT" init -q
git -C "$PROEKT" -c user.email=t@t -c user.name=t commit -q --allow-empty -m "работа смены"

# Печатает «код;свои ли слова». Второе поле обязательно: сломанный судья
# (копия без своих библиотек, нет конфига) тоже отвечает ненулевым кодом, и
# «не смог спросить» читалось бы как «отказал по делу»
# ([[unreadable-source-turns-check-green]]). Своё слово судьи — «handover:».
sudit() {  # $1 = миг поручения; печатает «код;да|нет»
    local rc=0 out
    out=$(PROJECT_DIR="$PROEKT" LOG_DIR="$STAND/log" bash "$HANDOVER_CHECK" --после "$1" 2>&1) || rc=$?
    printf '%s;%s\n' "$rc" "$(grep -q "handover:" <<< "$out" && echo да || echo нет)"
}

PORUCHENIE=$(date +%s)
case_check "передачи нет вовсе — отказ своими словами" "1;да" "$(sudit "$PORUCHENIE")"

# Передача ЕСТЬ и свежая по порогу возраста (минута назад), но написана ДО
# поручения — ровно случай владельца: порог сказал бы «свежо».
touch -d "@$((PORUCHENIE - 60))" "$PROEKT/docs/handover/SESSION-HANDOFF-2026-10-18.md"
case_check "передача написана ДО поручения — отказ (порог возраста сказал бы «свежо»)" \
    "1;да" "$(sudit "$PORUCHENIE")"

touch -d "@$((PORUCHENIE + 5))" "$PROEKT/docs/handover/SESSION-HANDOFF-2026-10-18.md"
case_check "передача дописана ПОСЛЕ поручения — пропускает" "0;да" "$(sudit "$PORUCHENIE")"

# ── повторное поручение той же ротации (находка sample-34 21.11) ──────────────────
# Быстрый путь подал регламент, смена дописала передачу, но панель не замолчала
# за срок — полный путь подал регламент ВТОРОЙ раз и судил передачу от второго:
# честная передача двухминутной давности «не написана», ротация отменена.
# Судятся живые тела rotate_clear и двери; дверь тяжёлого пути зовётся ровно тем
# доводом, что стоит в rotate_full. Часы подставные: sleep двигает их, не ждёт.
echo "── ПОВТОРНОЕ ПОРУЧЕНИЕ: быстрый путь не уложился, полный подал регламент снова ──"
DVER_FN=$(sed -n '/^дверь_ротации() {/,/^}/p' "$WARDEN_TEXT")
ARG_FULL=$(grep -o 'дверь_ротации "[^"]*"' <<< "$TELO_FULL" | head -1 | sed 's/^дверь_ротации //')
case_check "дверь и её довод в тяжёлом пути вынуты из файла сторожа" \
    "да;да" "$([ -n "$DVER_FN" ] && echo -n да || echo -n нет);$([ -n "$ARG_FULL" ] && echo да || echo нет)"

T0=1800000000
# Часы — файл: «date» стоит в PATH стенда, а не функцией (её имя уже позвано выше).
mkdir -p "$STAND/bin"
printf '#!/bin/sh\n[ "$1" = +%%s ] && exec cat "%s/clock"\nexec /usr/bin/date "$@"\n' "$STAND" > "$STAND/bin/date"
chmod +x "$STAND/bin/date"
povtor() {  # $1 = передача относительно первого поручения (сек), $2 = был ли быстрый путь (1/0); печатает код двери
    ( set +u
      source "$FUNC"; eval "$TELO_CLEAR"; eval "$DVER_FN"
      HANDOVER_AT=$((T0 + $1)); echo "$T0" > "$STAND/clock"; PATH="$STAND/bin:$PATH"
      sleep() { echo $(( $(cat "$STAND/clock") + $1 )) > "$STAND/clock"; }
      tmux() { return 0; }; окно_в_токенах() { echo 1; }; agent_prompt() { return 0; }
      say() { :; }; jlog() { :; }; tg_send() { return 0; }; rotation_flag_put() { :; }
      rotation_helpers_gate() { return 0; }; простой_панели() { echo 0; }; ход_завершён_после() { echo 0; }
      миг_начала_сессии() { echo $((T0 - 7200)); }; отказов_подряд() { echo 0; }; лимит_сейчас() { echo 0; }
      откат_без_передачи() { return 1; }; подавлен_кулдауном() { return 0; }
      передача_после() { if [ "$HANDOVER_AT" -gt "$1" ]; then echo 1; else echo 0; fi; }
      LOG_DIR="$STAND/log"; mkdir -p "$LOG_DIR"
      ACCOUNT_ROTATION=0 ROTATE_WITHOUT_HANDOVER=0 TMUX_SESSION=agent SESSION_ID=proba REASON=proba TRANSCRIPT=/nonexistent
      if [ "$2" = 1 ]; then rotate_clear >/dev/null 2>&1; fi
      ordered_at=$(date +%s); sleep 180
      rc=0; eval "дверь_ротации $ARG_FULL" >/dev/null 2>&1 || rc=$?
      echo "$rc" )
}
case_check "БОЛЬНОЙ СЛУЧАЙ sample-34: передача после первого поручения, до второго — ротация идёт" "0" "$(povtor 60 1)"
case_check "передача старше ВСЕХ поручений ротации — отказ (запрет не ослаблен)" "2" "$(povtor -60 1)"
case_check "передача после второго поручения — ротация идёт" "0" "$(povtor 960 1)"
case_check "тяжёлый путь без быстрого: передача до его поручения — отказ, судится его поручение" "2" "$(povtor -60 0)"

# ── откат переключения аккаунта ─────────────────────────────────────────────
# Выше откат_без_передачи заглушён; здесь дверь зовёт настоящее тело: без него
# не судится, что дверь вообще спрашивает откат и чем открывает себя.
echo "── ОТКАТ АККАУНТА: свежая смена без помощников меняется без передачи ──"
OTKAT_FN=$(sed -n '/^откат_без_передачи() {/,/^}/p' "$WARDEN_TEXT")
case_check "откат_без_передачи вынут из файла сторожа" "да" "$([ -n "$OTKAT_FN" ] && echo да || echo нет)"
otkat_dver() {  # $1 = ACCOUNT_ROLLBACK (1/0), $2 = минут смене; печатает код двери
    ( set +u
      source "$FUNC"; eval "$DVER_FN"; eval "$OTKAT_FN"
      echo "$T0" > "$STAND/clock"; PATH="$STAND/bin:$PATH"
      say() { :; }; jlog() { :; }; tg_send() { return 0; }; подавлен_кулдауном() { return 0; }
      AGE_MIN="$2"; миг_начала_сессии() { echo $((T0 - AGE_MIN * 60)); }; отказов_подряд() { echo 0; }; лимит_сейчас() { echo 0; }
      передача_после() { echo 0; }
      LOG_DIR="$STAND/log"; mkdir -p "$LOG_DIR"
      ACCOUNT_ROTATION=0 ROTATE_WITHOUT_HANDOVER=0 ACCOUNT_ROLLBACK="$1" JUDGE_HELPERS=0 ACCOUNT_ROLLBACK_FRESH_MIN=15 SESSION_ID=proba
      rc=0; дверь_ротации "$T0" >/dev/null 2>&1 || rc=$?
      echo "$rc" )
}
case_check "откат свежей смены (5 мин) без помощников — дверь пускает без передачи" "0" "$(otkat_dver 1 5)"
case_check "не откат — без передачи отказ, как прежде" "2" "$(otkat_dver 0 5)"

printf '\nДВЕРЬ РОТАЦИИ: путей %d, неудач %d\n' "$CASES_PATHS" "$CASES_FAILED"
[ "$CASES_FAILED" -eq 0 ]
