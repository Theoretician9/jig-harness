#!/usr/bin/env bash
#
# sentinel.sh — сторож систем: подъём после любого падения и проверка при старте.
#
# Что держит: правило владельца 11.08.2026 — «если сессия завершилась и не
# перезапустилась, или tmux слетел целиком, или сервер перезагрузился, должен
# точно произойти запуск и проверка всех систем».
#
# Почему отдельный носитель, а не ещё одна строка в session-warden: тот бежит
# из cron, и cron — единственная точка отказа всей механики присмотра. Умер
# cron — некому запустить и сторожа сессий, а узнать об этом можно было только
# из утренней сводки, которую тоже запускает cron. Sentinel живёт на systemd:
# два независимых носителя не отказывают одинаково.
#
# Три роли, три вызова:
#   sentinel.sh            — прогон по таймеру: юниты живы? cron бежит?
#   sentinel.sh --boot     — после загрузки: дождаться агента, проверить всё,
#                            доложить владельцу одним сообщением
#   sentinel.sh --selftest — больные случаи решений (без сервера и systemd)
#
# Чем доказывается: селфтест на чистых функциях (первым — больной случай) и
# живой тестовый ребут (раздел А чек-листа приёмки).
set -uo pipefail

# Пишем и в journald (юнит), и в файл рядом с логами прочих демонов: владельцу
# в сообщениях назван именно файл, а путь в отчёте обязан существовать.
say() {
    local line; line="$(date '+%Y-%m-%d %H:%M:%S')  $*"
    printf '%s\n' "$line"
    [ -n "${LOG_DIR:-}" ] && [ -d "${LOG_DIR:-}" ] && printf '%s\n' "$line" >> "$LOG_DIR/sentinel.log" 2>/dev/null
    return 0
}

# ── Решения — чистыми функциями, чтобы гонять их без systemd и без сервера ──

# Метка heartbeat протухла = демона никто не запускает. Печатает: ок | чинить
решение_по_метке() { # $1=возраст метки в минутах (-1 = метки нет)  $2=порог  $3=окно в минутах
    # Улика 01.09.2026: сервер перезагрузился, метка была 32 мин при пороге 25 —
    # сторож объявил «cron не запускает демонов», отправил владельцу ложную
    # тревогу и вышел с кодом 1 (юнит harness-sentinel-boot повис в failed).
    # Простой выключенного сервера — не вина cron: считается только то время,
    # когда cron МОГ бежать (окно — см. окно_cron_мин).
    # Отсутствие метки — не частный случай, а бесконечный возраст: окно режет
    # и его, иначе первые минуты после ребута или раскладки, когда метки ещё
    # неоткуда взяться, читались как остановка присмотра (ревью 10.09, ops-15).
    local age="$1" limit="$2" window="$3"
    { [ "$age" -lt 0 ] || [ "$age" -gt "$window" ]; } && age="$window"
    [ "$age" -ge "$limit" ] && printf 'чинить\n' || printf 'ок\n'
}

# Состояние юнита. Печатает: ок | поднять
решение_по_юниту() { # $1=вывод systemctl is-active
    case "$1" in
        active) printf 'ок\n' ;;
        *)      printf 'поднять\n' ;;
    esac
}

# Из вывода systemd-analyze verify — только замечания про НАШ файл. verify
# тянет зависимости и жалуется на чужие юниты системы (на этой машине —
# вечное «pure-ftpd: PIDFile ... legacy directory»); без отбора сторож кричал
# бы всегда и научил бы себя не слушать. Печатает пусто = юнит здоров.
замечания_по_юниту() { # $1=путь файла юнита  $2=вывод verify
    printf '%s\n' "$2" | grep -F "$1:" || true
}

if [ "${1:-}" = "--selftest" ]; then
    ok_flag=1
    проба() { # $1=ожидание $2=функция $3..=аргументы  (последний — имя случая)
        local want="$1" fn="$2" name="${!#}" got
        got=$("$fn" "${@:3:$#-3}")
        if [ "$got" = "$want" ]; then printf '  ок    %s\n' "$name"
        else printf '  ПЛОХО %s: ждали «%s», получили «%s»\n' "$name" "$want" "$got"; ok_flag=0; fi
    }
    # БОЛЬНОЙ СЛУЧАЙ: cron перестал запускать сторожа сессий. До этого сторожа
    # такое состояние не замечал никто: и присмотр, и утренняя сводка, которая
    # могла бы о нём рассказать, запускаются тем же самым cron.
    проба чинить решение_по_метке 30 25 1000 "метка сторожа сессий протухла (30 ≥ 25) — cron не бежит, чиним"
    проба чинить решение_по_метке -1 25 1000 "метки нет вовсе — демон не запускался ни разу"
    проба ок     решение_по_метке 12 25 1000 "метка свежая (12 < 25) — cron жив, не вмешиваемся"
    проба ок     решение_по_метке 24 25 1000 "порог не достигнут (24 < 25) — граница принадлежит здоровью"
    # БОЛЬНОЙ СЛУЧАЙ 01.09.2026: сервер только что загрузился, простой — не вина cron.
    проба ок     решение_по_метке 32 25 1    "после ребута (аптайм 1 мин) метка 32 мин — cron ещё не мог бежать"
    проба чинить решение_по_метке 40 25 30   "аптайм 30 ≥ порога: cron успел бы, а метка стоит — чиним"
    # БОЛЬНОЙ СЛУЧАЙ ревью 10.09.2026 (ops-15): метки нет и взяться ей неоткуда —
    # харнес разложен минуту назад, cron тикает раз в десять. Прежняя редакция
    # звала это остановкой присмотра: отсутствие метки било мимо окна.
    проба ок     решение_по_метке -1 25 1    "метки нет, но и окно 1 мин — раскладка свежее первого тика cron"
    проба чинить решение_по_метке -1 25 26   "метки нет, а окно 26 мин переросло порог — присмотр правда стоит"
    # БОЛЬНОЙ СЛУЧАЙ 04–10.09.2026: 59 ложных тревог подряд. Метка успеха
    # стоит всю ротацию (лок), cron при этом жив — теперь о cron судит метка
    # ЗАПУСКА, а о зависании прогона — своя проба с порогом WARDEN_STUCK_MIN.
    проба ок     решение_по_метке 38 60 1000 "ротация держала лок 38 мин — прогон идёт, тревоги нет"
    проба чинить решение_по_метке 61 60 1000 "прогон не завершается больше часа — лок держит мертвец, говорим"
    # БОЛЬНОЙ СЛУЧАЙ 10.09.2026 (мутационная проба по замечанию владельца М-2):
    # порог WARDEN_STUCK_MIN подняли до 999999 — самотест остался ЗЕЛЁНЫМ, потому
    # что пороги он получал аргументами и боевого значения не видел вовсе.
    # Проверка читает СВОЙ ЖЕ исходник: сигнал с невозможным порогом не сигнал.
    дефолт_порога() { # $1 = имя переменной → её значение по умолчанию из этого файла
        sed -n "s/^$1=\"\${$1:-\([0-9]*\)}\"/\1/p" "$0" | head -1
    }
    в_пределах() { # $1=имя $2=мин $3=макс $4=имя случая
        local v; v=$(дефолт_порога "$1")
        if [ -n "$v" ] && [ "$v" -ge "$2" ] && [ "$v" -le "$3" ]; then
            printf '  ок    %s\n' "$4"
        else
            printf '  ПЛОХО %s: %s = «%s», ждали число в [%s..%s]\n' "$4" "$1" "${v:-нет}" "$2" "$3"
            ok_flag=0
        fi
    }
    в_пределах CRON_STALE_MIN 10 60 "боевой порог метки cron осмыслен (10–60 мин)"
    в_пределах WARDEN_STUCK_MIN 40 240 "боевой порог зависшего прогона осмыслен (40–240 мин)"
    if [ "$(дефолт_порога WARDEN_STUCK_MIN)" -gt "$(дефолт_порога CRON_STALE_MIN)" ] 2>/dev/null; then
        printf '  ок    порог зависания выше порога cron — иначе первый сигнал глушил бы второй\n'
    else
        printf '  ПЛОХО пороги перепутаны: зависание должно ловиться позже, чем стоящий cron\n'; ok_flag=0
    fi
    проба поднять решение_по_юниту inactive "юнит остановлен — поднять"
    проба поднять решение_по_юниту failed   "юнит упал — поднять"
    проба поднять решение_по_юниту activating "юнит завис в запуске — поднять (следующий прогон увидит active)"
    проба ок      решение_по_юниту active   "юнит работает — не трогаем"
    # БОЛЬНОЙ СЛУЧАЙ 12.08.2026: StartLimitIntervalSec стоял в секции [Service]
    # юнита harness-agent. systemd такой ключ молча игнорирует — «не сдавайся
    # после серии падений» не действовало, лимит оставался дефолтным 10s/5.
    alien="/etc/systemd/system/pure-ftpd.service:11: PIDFile= references a path below legacy directory /var/run/"
    mine="/etc/systemd/system/harness-agent.service:19: Unknown key name 'StartLimitIntervalSec' in section 'Service', ignoring."
    проба "$mine" замечания_по_юниту /etc/systemd/system/harness-agent.service \
        "$mine"$'\n'"$alien" "ключ в неверной секции — замечание про наш юнит найдено среди чужого шума"
    проба "" замечания_по_юниту /etc/systemd/system/harness-agent.service "$alien" \
        "жалоба на чужой юнит системы — не наша беда, молчим"
    проба "" замечания_по_юниту /etc/systemd/system/harness-agent.service "" \
        "verify промолчал — юнит здоров"
    (( ok_flag )) && { echo "SELFTEST: зелёный (7 путей по метке cron + 2 по метке успеха + 3 пути боевых порогов + 4 по юниту + 3 по выверке, первым — больной случай «cron не бежит»)"; exit 0; }
    echo "SELFTEST: КРАСНЫЙ"; exit 1
fi

# shellcheck disable=SC1091
source "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/../../scripts/lib/config.sh"
# shellcheck disable=SC1091
source "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/../../scripts/lib/repeat_alarm.sh"
INSTALL_CONF="${HARNESS_INSTALL_CONF:-$(konf_koren)/install.conf}"
HARNESS_CONF="${HARNESS_CONF:-$(konf_koren)/harness.conf}"
[ -r "$INSTALL_CONF" ] || { say "нет $INSTALL_CONF — установка не завершена, присматривать не за чем"; exit 1; }
# Окружение старше конфига: общий загрузчик вместо голого source (улика
# 12.09.2026 — проба с TMUX_SESSION в окружении сменила модель в РАБОЧЕЙ панели).
konf_zagruzit

# Ворота выключателя харнеса (harness-switch.py): файл есть — агента не поднимать.
# Юнит загрузки зовёт sentinel БЕЗ run-background.sh, и после перезагрузки
# выключенный харнес иначе получил бы агента обратно. Файл битый — тоже закрыто.
if [ -e "${HARNESS_SWITCH_STATE_DIR:-$PANEL_STATE_DIR}/harness-off.json" ]; then
    say "харнес выключен — присмотр не работает, агента не поднимаю"
    exit 0
fi

TMUX_SESSION="${TMUX_SESSION:-agent}"
AGENT_START_CMD="${AGENT_START_CMD:-claude --dangerously-skip-permissions}"
# Сторож сессий бежит раз в 15 минут; 40 — два периода с запасом на долгую ротацию.
CRON_STALE_MIN="${CRON_STALE_MIN:-40}"
# Сторож сессий держит лок весь свой прогон: ротация — до 24 мин, досмотр
# позднего выхода — до 30. Наблюдаемый максимум возраста метки успеха при
# ЗДОРОВОЙ работе — 38 мин (замер по sentinel.log за 04–10.09.2026); 60 —
# выше него и выше досмотра.
WARDEN_STUCK_MIN="${WARDEN_STUCK_MIN:-60}"
BOOT_WAIT_SEC="${BOOT_WAIT_SEC:-180}"
SENTINEL_COOLDOWN_MIN="${SENTINEL_COOLDOWN_MIN:-120}"
UNITS="${SENTINEL_UNITS:-harness-agent harness-dispatcher}"

tg_send() {  # $1 = текст владельцу, дальше доводы двери (--вид, --task <ключ>)
    local -x HARNESS_SENDER=harness/demons/sentinel.sh
    if [ -x "$PROJECT_DIR/scripts/tg_send.sh" ]; then
        "$PROJECT_DIR/scripts/tg_send.sh" "$@" >/dev/null && return 0
    fi
    say "сообщение владельцу НЕ ушло: $*"
    return 1
}

# Сигнал с кулдауном по виду беды: чинить можно каждые 5 минут, говорить — нет.
# Ключ «поднял сам» свой: строка под капотом не вправе заглушить аварию той же беды.
сказать_раз() { # $1=ключ беды  $2=текст  дальше — ключи двери
    local stamp="$LOG_DIR/sentinel.$1.told" age
    if [ -f "$stamp" ]; then
        age=$(( ( $(date +%s) - $(stat -c '%Y' "$stamp") ) / 60 ))
        [ "$age" -lt "$SENTINEL_COOLDOWN_MIN" ] && return 0
    fi
    tg_send "$2" "${@:3}" && date +%s > "$stamp"
}

# Текст вести без секретов — тем же маскировщиком, что у журналов канала. Не ответил —
# что прятать, неизвестно, и текст в журнал не ложится.
текст_для_журнала() { # $1=текст
    local masked
    masked=$(jq -Rsc '{text: .}' <<< "$1" \
        | LOG_DIR="$LOG_DIR" timeout 20 python3 "$PROJECT_DIR/scripts/check-secret-in-logs.py" --маска 2>/dev/null \
        | jq -r .text)
    printf '%s' "${masked:-<текст скрыт: маска не ответила>}"
}

возраст_метки() { # $1=имя демона → минуты, или -1
    local f="$HEARTBEAT_DIR/$1"
    [ -f "$f" ] || { echo -1; return 0; }
    echo $(( ( $(date +%s) - $(stat -c '%Y' "$f") ) / 60 ))
}
аптайм_мин() { awk '{print int($1/60)}' /proc/uptime; }

# Сколько минут cron ВООБЩЕ мог запускать демонов: не дольше, чем работает
# машина, и не дольше, чем разложен харнес. Второе — улика ревью 10.09.2026
# (ops-15): сразу после раскладки меток ещё нет, cron тикает раз в 15 минут, а
# sentinel по boot-юниту успевает объявить только что поставленный присмотр
# стоящим.
#
# Возраст раскладки берётся по ВРЕМЕНИ СОЗДАНИЯ каталога установки, а не по
# mtime паспорта: замер 10.09.2026 — install.conf правился 50 минут назад и
# пересоздавался сегодня же, тогда как харнес стоит с 11.08. Окно по правкам
# конфига обнулялось бы при каждой из них и глушило настоящую тревогу на
# CRON_STALE_MIN минут — сторож, который выключается редактированием.
# Нет btime (файловая система без него) — это слагаемое пропускается.
#
# Каталог установки рождается в её начале, а crontab и таймер sentinel — в конце, и
# установка дольше CRON_STALE_MIN сама выглядела стоящим cron. Поэтому окно не больше
# возраста включения таймера, а пока установка идёт, оно нулевое.
окно_cron_мин() {
    local window born age
    [ "${HARNESS_INSTALLING:-0}" != 1 ] || { echo 0; return 0; }
    window=$(аптайм_мин)
    born=$(stat -c '%W' "$(dirname "$INSTALL_CONF")" 2>/dev/null || echo 0)
    if [[ "$born" =~ ^[0-9]+$ ]] && [ "$born" -gt 0 ]; then
        age=$(( ( $(date +%s) - born ) / 60 ))
        [ "$age" -ge "$window" ] || window=$age
    fi
    age=$(таймер_включён_мин)
    [ -z "$age" ] || [ "$age" -ge "$window" ] || window=$age
    printf '%s\n' "$window"
}

# Сколько минут включён таймер этого сторожа; пусто — таймера нет или он не включён.
# Имя берётся от своей службы: у установки с другим префиксом юнит зовётся иначе.
таймер_включён_мин() {
    local timer since
    timer=$(sed -n 's|.*/\([^/]*-sentinel\)\.service$|\1.timer|p' /proc/self/cgroup 2>/dev/null | head -1)
    since=$(systemctl show "${timer:-harness-sentinel.timer}" -p ActiveEnterTimestampMonotonic --value 2>/dev/null || true)
    [[ "$since" =~ ^[0-9]+$ ]] && [ "$since" -gt 0 ] || return 0
    awk -v since="$since" '{print int(($1 - since / 1000000) / 60)}' /proc/uptime
}

состояние_юнита() { systemctl is-active "$1" 2>/dev/null || true; }

# Юнит-файлы харнеса глазами самого systemd. Гейт установщика бежит один раз,
# а юниты правятся руками и после установки — тогда неверная строка живёт
# молча: «active» она не ломает, видна только строкой в журнале при reload.
выверка_юнитов() { # печатает замечания; пусто = все выверены
    command -v systemd-analyze >/dev/null 2>&1 || return 0
    local unit path
    for unit in $UNITS; do
        path=$(systemctl show "$unit" -p FragmentPath --value 2>/dev/null)
        [ -n "$path" ] && [ -r "$path" ] || continue
        замечания_по_юниту "$path" "$(systemd-analyze verify "$path" 2>&1 || true)"
    done
}

в_панели() { tmux display-message -p -t "$TMUX_SESSION" '#{pane_current_command}' 2>/dev/null || echo "нет-сессии"; }

# Метка «перезагрузка начата» лежит там же, где флаги панели: туда пишет агент.
REBOOT_MARK="${HARNESS_PANEL_STATE:-$PANEL_STATE_DIR}/reboot-started.json"
BOOT_CHECK_TRACE_DIR="${BOOT_CHECK_TRACE_DIR:-${LIVE_CHECK_TRACE_ROOT:-$LOG_DIR/живая-проверка}/hr.reboot-in-rotation-window/живьём}"
# Выше суммы пределов перечня: обёртка не должна убить именно красный случай.
REBOOT_CHECK_TIMEOUT_SEC="${REBOOT_CHECK_TIMEOUT_SEC:-600}"

# Итог перезагрузки в окне ротации говорит один носитель — boot_check.py; здесь
# только зов и перевод его вывода в слова для владельца. Результат — в
# BOOT_OUT, BOOT_RC (5 = докладывать нечего) и BOOT_TRACE.
# Имя следа с датой и временем: общая обёртка пишет по одному файлу на имя, и
# два прогона иначе затёрли бы друг друга.
проверка_после_перезагрузки() { # $1 = пусто | --поздно
    # Без метки (питание, паника) сравнивать ядру не с чем — зовём как руками, без --метка.
    local stamp has_mark=""; stamp=$(date +%Y%m%d-%H%M%S)
    [ ! -f "$REBOOT_MARK" ] || has_mark=1
    BOOT_TRACE="$BOOT_CHECK_TRACE_DIR/scripts-boot_check.py-$stamp.log"
    [ "${BOOT_TRACE:0:1}" = "/" ] || BOOT_TRACE="$PROJECT_DIR/$BOOT_TRACE"
    BOOT_OUT=$(cd "$PROJECT_DIR" && HARNESS_LIVE_CHECK_TRACE_DIR="$BOOT_CHECK_TRACE_DIR" \
               HARNESS_LIVE_CHECK_TIMEOUT="$REBOOT_CHECK_TIMEOUT_SEC" \
               scripts/live-check.sh "scripts/boot_check.py-$stamp" -- \
               python3 scripts/boot_check.py ${has_mark:+--метка "$REBOOT_MARK"} ${1:+"$1"})
    BOOT_RC=$?
}

# Весть владельцу: итог словами, ниже только красное и непроверенное ИМЕНАМИ.
# Двери (команды терминала) сюда не попадают — они уходят в карточку.
весть_о_перезагрузке() {
    local last head counts skipped
    last=$(printf '%s\n' "$BOOT_OUT" | tail -1)
    case "$BOOT_RC:$last" in
        0:поднялся:*)
            counts=$(printf '%s' "$last" | sed -E 's/^поднялся: ок ([0-9]+ из [0-9]+).*/\1/')
            skipped=$(printf '%s' "$last" | sed -nE 's/.*; не проверено [0-9]+: (.*)/\1/p')
            head="Сервер перезагружен при смене сессии: всё поднялось, ${counts}${skipped:+, не проверено: $skipped}." ;;
        1:"НЕ ПОДНЯЛСЯ:"*)
            head="Сервер перезагружен при смене сессии, но не всё поднялось: ${last##*: }." ;;
        1:"перезагрузка не состоялась"*)
            head="Перезагрузку при смене сессии не провёл: сервер так и не перезагрузился${last#перезагрузка не состоялась}. Сервер работает как прежде." ;;
        *)
            head="Сервер перезагружен при смене сессии, но проверка подъёма не дала итога (код $BOOT_RC). Подробности в следе: $BOOT_TRACE" ;;
    esac
    printf '%s\n' "$head"
    printf '%s\n' "$BOOT_OUT" | sed -nE \
        -e 's/^([^:]+): КРАСНЫЙ — .*/\1: не поднялось/p' \
        -e 's/^([^:]+): не проверено — .*/\1: не проверено/p'
}

REBOOT_TOLD_STAMP="$LOG_DIR/sentinel.reboot-mark.told"
время_метки() { python3 -c 'import json,sys; print(json.load(open(sys.argv[1], encoding="utf-8")).get("с", ""))' "$REBOOT_MARK" 2>/dev/null || true; }
метка_уже_доложена() {
    local at; at=$(время_метки)
    [ -n "$at" ] && [ "$(cat "$REBOOT_TOLD_STAMP" 2>/dev/null)" = "$at" ]
}
запомнить_доклад_по_метке() { время_метки > "$REBOOT_TOLD_STAMP" 2>/dev/null || true; }

# $1 = красное ли в прежнем докладе (1|0), $2 = его красные строки и протухшие метки.
# Красное — карточка с дверями; весть уходит без --task, иначе карточка
# получила бы текст без дверей.
доложить_перезагрузку() {
    local text first red="$1" kind=служебное
    text=$(весть_о_перезагрузке)
    first=${text%%$'\n'*}
    [ -n "$2" ] && text="$text
$2"
    [ "$BOOT_RC" -ne 0 ] && { red=1; RC=1; }
    say "boot_check (код $BOOT_RC): $BOOT_OUT"
    if [ "$red" = 1 ]; then
        kind=авария
        if [ -f "$PROJECT_DIR/scripts/alert-task.py" ]; then
            python3 "$PROJECT_DIR/scripts/alert-task.py" --key sentinel:start-red --title "$first" \
                --text "$BOOT_OUT; след: $BOOT_TRACE" </dev/null >/dev/null 2>&1 || say "карточка sentinel:start-red: код $?"
        fi
    elif [ -f "$PROJECT_DIR/scripts/alert-task.py" ]; then
        python3 "$PROJECT_DIR/scripts/alert-task.py" --resolve sentinel:start-red </dev/null >/dev/null 2>&1 || true
    fi
    # Зелёный итог — под капот: весть о перезагрузке обещает владельцу только красное.
    tg_send "$text" --несмотря-на-лимит --вид "$kind" || RC=1
}

mkdir -p "$LOG_DIR" "$HEARTBEAT_DIR"
RC=0

# ── 1. Юниты: упавший поднять, о падении сказать ────────────────────────────
# Подъём удался, но юнит падает снова и снова — перезапуск беду не лечит: порог за
# сутки идёт владельцу и карточкой, до порога — строка под капот.
доложить_подъём() { # $1 = юнит  $2 = прежнее состояние
    local verdict; verdict=$(repeat_verdict "unit-$1")
    say "$1 перезапущен (повторы за сутки: $verdict)"
    case "$verdict" in
        тихо*)
            сказать_раз "$1.поднят" "Юнит $1 был в состоянии «$2» — перезапустил сам." --вид служебное ;;
        тревога*)
            tg_send "Юнит $1 падает по кругу: за сутки поднимал его ${verdict#* } раз, сейчас он был в состоянии «$2». Перезапуск не помогает, ищу причину." \
                --вид авария --task "sentinel:unit-flapping:$1" && repeat_told "unit-$1" ;;
    esac
}
for unit in $UNITS; do
    state=$(состояние_юнита "$unit")
    [ -z "$state" ] && continue          # юнита нет в этой установке — не наша беда
    if repeat_over "unit-$unit" && [ -f "$PROJECT_DIR/scripts/alert-task.py" ]; then
        python3 "$PROJECT_DIR/scripts/alert-task.py" --resolve "sentinel:unit-flapping:$unit" </dev/null >/dev/null 2>&1 || true
    fi
    if [ "$(решение_по_юниту "$state")" = "поднять" ]; then
        say "юнит $unit в состоянии '$state' — поднимаю"
        if sudo -n systemctl restart "$unit" 2>/dev/null || systemctl restart "$unit" 2>/dev/null; then
            доложить_подъём "$unit" "$state"
        else
            say "$unit поднять НЕ удалось (нет прав или ошибка юнита)"
            сказать_раз "$unit" "Юнит $unit в состоянии «$state», перезапустить не смог. Нужны твои руки: sudo systemctl restart $unit" --вид авария
            RC=1
        fi
    fi
done

# ── 2. Cron бежит? Иначе весь присмотр стоит, и сказать об этом некому ──────
# Метка сторожа сессий — самый частый демон (15 мин), по ней и видно. Читается
# метка ЗАПУСКА, а не успеха: успех при живом cron отстаёт на всю ротацию (до
# 24 мин лок держит один прогон, остальные выходят «лок занят»), и слитый
# признак дал 59 ложных тревог подряд — см. session-warden.sh, метка запуска.
age=$(возраст_метки session-warden.запуск)
if [ "$(решение_по_метке "$age" "$CRON_STALE_MIN" "$(окно_cron_мин)")" = "чинить" ]; then
    say "метка session-warden: ${age} мин (порог $CRON_STALE_MIN) — cron не запускает демонов"
    cron_state=$(состояние_юнита cron)
    [ -z "$cron_state" ] && cron_state=$(состояние_юнита crond)
    # Отчёт называет ТОЛЬКО сделанное (И-4): первая же редакция писала «поднял
    # cron» и при живом cron — владелец прочитал бы настоящий случай неверно.
    ACTIONS=""
    if [ "$cron_state" != "active" ]; then
        say "служба cron в состоянии '${cron_state:-нет}' — поднимаю"
        if sudo -n systemctl restart cron 2>/dev/null || systemctl restart cron 2>/dev/null; then
            ACTIONS="поднял cron"
        else
            ACTIONS="поднять cron НЕ смог"
        fi
    fi
    # Независимо от cron: прогнать сторожа сессий сейчас же, своими руками.
    if [ -x "$PROJECT_DIR/harness/demons/session-warden.sh" ]; then
        say "запускаю session-warden сам, не дожидаясь cron"
        # Через обёртку: спасение из sentinel-boot при выключенном ключе не идёт (session-warden — исключение).
        SENTINEL_RESCUE=1 "$PROJECT_DIR/scripts/run-background.sh" session-warden -- "$PROJECT_DIR/harness/demons/session-warden.sh" >> "$LOG_DIR/session-warden.log" 2>&1 || true
        ACTIONS="${ACTIONS:+$ACTIONS, }запустил сторожа сессий сам"
    fi
    сказать_раз cron "Демоны присмотра стояли: метка сторожа сессий была ${age} мин при пороге ${CRON_STALE_MIN} (служба cron: ${cron_state:-нет}). Сделал: ${ACTIONS:-ничего, чинить было нечем}. Если повторится — смотри $LOG_DIR/sentinel.log." --вид авария
    RC=1
fi

# ── 2б. Сторож сессий ДОВОДИТ прогон до конца? ─────────────────────────────
# Второй вопрос второй меткой. Метка успеха стоит, пока лок держит живой
# прогон (ротация, досмотр выхода) — это норма до часа. Старше часа значит
# одно из двух: прогон завис или лок унаследовал чужой процесс и не отпустит
# никогда (улика 12.08.2026: tmux-сервер держал дескриптор, сторож был мёртв
# 40 минут и нашлось это случайно). Чинить отсюда нечего — пересоздаёт лок сам
# сторож при следующем прогоне; ценность блока в том, что молчание кончается.
stuck=$(возраст_метки session-warden)
if [ "$(решение_по_метке "$stuck" "$WARDEN_STUCK_MIN" "$(окно_cron_мин)")" = "чинить" ]; then
    say "метка успеха session-warden: ${stuck} мин (порог $WARDEN_STUCK_MIN) — прогон не доходит до конца"
    lock="$LOG_DIR/locks/${SERVICE_LOCKS_SUBDIR:-services}/session-warden.lock"
    holder=$(fuser "$lock" 2>/dev/null | tr -s ' ' '\n' | grep -m1 '[0-9]' || true)
    holder_cmd=$([ -n "$holder" ] && ps -o comm= -p "$holder" 2>/dev/null || echo "")
    say "лок $lock держит: ${holder:-никто}${holder_cmd:+ ($holder_cmd)}"
    сказать_раз warden_stuck "Сторож сессий не доводит прогон до конца: последний удачный был ${stuck} мин назад при пороге ${WARDEN_STUCK_MIN}. Лок держит ${holder:-никто}${holder_cmd:+ ($holder_cmd)}. Ротация сессий может не сработать — смотри $LOG_DIR/session-warden.log." --вид авария
    RC=1
fi

# ── 3. Юнит-файлы выверены systemd? Молчащая строка не работает ─────────────
# Улика 12.08.2026: StartLimitIntervalSec стоял в [Service] юнита harness-agent
# — systemd ключ игнорировал, лимит перезапусков оставался дефолтным (10s/5)
# вместо снятого. Юнит при этом «active», сторож доволен, беда видна только
# строкой «Unknown key name» в журнале, которую никто не читает.
UNIT_NOTES=$(выверка_юнитов)
if [ -n "$UNIT_NOTES" ]; then
    say "systemd забраковал юнит-файлы харнеса:"
    say "$UNIT_NOTES"
    сказать_раз verify "systemd забраковал строку в юните харнеса — она молча не работает:
$UNIT_NOTES
Чинить: поправить файл, затем systemctl daemon-reload. Подробности в $LOG_DIR/sentinel.log." --вид авария
    RC=1
fi

# ── 3б. Досыл того, что панель не смогла сказать при мёртвом канале ─────────
# Попытка запасного входа обязана дойти до владельца ДАЖЕ если в тот момент
# бот лежал: иначе единственный след чужого входа — строка в журнале, которую
# никто не читает.
QUEUE="$LOG_DIR/панель-недоставленное.jsonl"
if [ -s "$QUEUE" ]; then
    REST="$QUEUE.осталось"
    : > "$REST"
    while IFS= read -r line; do
        [ -n "$line" ] || continue
        msg=$(printf '%s' "$line" | python3 -c 'import json,sys; print(json.load(sys.stdin).get("текст",""))' 2>/dev/null || true)
        # Ключ «--досыл» говорит двери: это УЖЕ очередь, и при лимите второй
        # записи не делать — иначе каждый круг досыла множил бы строки.
        # Придержанное останется в очереди и уедет после обновления.
        if [ -n "$msg" ] && [ -x "$PROJECT_DIR/scripts/tg_send.sh" ]; then
            rc=0
            # В очередь ложится только шедшее в чат: служебное дверь пишет под капот раньше лимита.
            HARNESS_SENDER=harness/demons/sentinel.sh "$PROJECT_DIR/scripts/tg_send.sh" --досыл "$msg" --вид авария >/dev/null || rc=$?
            # 0 — доставлено или придержано с досылом; 4 — отказ правил переписки:
            # повтор дал бы тот же отказ, строку снимаем; прочее — держим в очереди.
            case "$rc" in
                0) continue ;;
                4) say "досыл: отказ правил переписки, строка снята: $(текст_для_журнала "$msg")"; continue ;;
            esac
        fi
        printf '%s\n' "$line" >> "$REST"
    done < "$QUEUE"
    mv "$REST" "$QUEUE"
    [ -s "$QUEUE" ] || rm -f "$QUEUE"
fi

# ── 3в. Донос отложенных тревог ─────────────────────────────────────────────
# Сторож, наткнувшийся на занятый лок карты, оставляет намерение в очереди
# (код 4) и может молчать часами — донос ждал бы его следующего зова. Писатель
# тревог упасть не вправе тихо и остановить сторожа тоже: код называем, идём дальше.
if [ -f "$PROJECT_DIR/scripts/alert-task.py" ]; then
    timeout 120 python3 "$PROJECT_DIR/scripts/alert-task.py" --drain >/dev/null 2>&1 \
        || say "донос тревог: код $?"
fi

# ── 3г. Журналы root:adm: перебор SSH идёт, а fail2ban никого не банит ──────
# Повод осмотра и конец беды судит root_logs.py; здесь — одна весть на эпизод, а между
# эпизодами — перерыв сказать_раз. Карточку модели ни перерыв, ни мёртвый канал не держат:
# писателя тревог зовём при каждом коде 10 (снятая карточка вернётся), а неушедшая весть
# ждёт в .untold до доставки или конца беды — журналы за это время могут смениться.
осмотреть_журналы_root() {
    local seen code=0 key=sentinel:fail2ban-idle text
    local told="$LOG_DIR/sentinel.fail2ban-idle.episode" untold="$LOG_DIR/sentinel.fail2ban-idle.untold"
    [ -f "$PROJECT_DIR/scripts/root_logs.py" ] || return 0
    seen=$(LOG_DIR="$LOG_DIR" timeout 300 python3 "$PROJECT_DIR/scripts/root_logs.py" --осмотр 2>&1) || code=$?
    [ -z "$seen" ] || say "журналы root: $seen"
    case "$code" in
        0) ;;
        10) text="Защита входа по SSH не срабатывает: $seen. Разбираюсь."
            python3 "$PROJECT_DIR/scripts/alert-task.py" --key "$key" --title "${text:0:110}" --text "$text" \
                </dev/null >/dev/null 2>&1 || say "карточка $key: код $?"
            [ -f "$told" ] || printf '%s' "$text" > "$untold" ;;
        11) rm -f "$told" "$untold"
            python3 "$PROJECT_DIR/scripts/alert-task.py" --resolve sentinel:fail2ban-idle </dev/null >/dev/null 2>&1 \
                || say "снятие $key: код $?" ;;
        *) say "журналы root: осмотр не дошёл до конца, код $code" ;;
    esac
    [ -s "$untold" ] || return 0
    if сказать_раз fail2ban-idle "$(cat "$untold")" --вид авария --task sentinel:fail2ban-idle; then
        mv "$untold" "$told"
    fi
}
осмотреть_журналы_root

# ── 3д. Резервная копия свежая? Судим сами копии, а не их расписание ────────
# Сняли демона копии вместе с меткой — сторож меток молчит: он судит только метки из списка.
# Здесь, потому что sentinel ходит таймером systemd: ни crontab, ни HEARTBEAT_PERIODS его не
# гасят. Напоминание раз в сутки; помета .told — только после кода 0 двери (доставлено или легло
# в очередь досыла). Копия снова свежая — пометы сняты, следующая беда скажет о себе сразу.
check_backup_age() {
    local text="" code=0 key=sentinel:backup-age
    local told="$LOG_DIR/sentinel.backup-age.told" open="$LOG_DIR/sentinel.backup-age-open.stamp"
    if [ "${BACKUP_AGE_WATCH:-1}" = 1 ]; then
        text=$(timeout 60 python3 "$PROJECT_DIR/scripts/lib/backup_age.py" --copies "${BACKUP_DIR:-}" \
               --mark "$HEARTBEAT_DIR/backup" --seen "$LOG_DIR/backup-age-seen.stamp" \
               --paths "${BACKUP_AGE_PATHS:-}" --max-hours "${BACKUP_AGE_MAX_HOURS:-}" 2>> "$LOG_DIR/sentinel.log") || code=$?
    fi
    case "$code" in
        0)  [ -f "$open" ] || return 0
            python3 "$PROJECT_DIR/scripts/alert-task.py" --resolve sentinel:backup-age </dev/null >/dev/null 2>&1 \
                || { say "снятие $key: код $?"; return 0; }
            rm -f "$told" "$open"
            return 0 ;;
        10) ;;
        # Осмотр не ответил (висит диск, нет python) — это тоже не «свежо».
        *)  text="Возраст резервной копии данных проверить не удалось (код $code), разбираюсь." ;;
    esac
    [ -f "$open" ] || say "$text"
    touch "$open"
    SENTINEL_COOLDOWN_MIN=1440 сказать_раз backup-age "$text" --вид авария --task sentinel:backup-age
}
check_backup_age

# ── 4. Обычный прогон на этом заканчивается ─────────────────────────────────
if [ "${1:-}" != "--boot" ]; then
    # --boot мог не стартовать или упасть: метка без доклада не должна молчать.
    # Метку, которую итог не снимает (каталог только на чтение), докладываем один
    # раз: помета лежит в LOG_DIR и названа временем метки, новая метка её не наследует.
    if [ -f "$REBOOT_MARK" ] && ! метка_уже_доложена; then
        проверка_после_перезагрузки --поздно
        if [ "$BOOT_RC" -ne 5 ]; then
            доложить_перезагрузку 0 ""
            [ ! -f "$REBOOT_MARK" ] || запомнить_доклад_по_метке
        fi
    fi
    # Залипшая sentinel:start-red: гасит только --boot, а в обычном круге его нет.
    # Гасим лишь по свежей зелёной проверке, иначе красное скрыли бы.
    # Метку ведёт только --boot и поздний путь выше: boot_check с --метка снимает её.
    OPEN_KEYS=""
    [ ! -f "$REBOOT_MARK" ] && [ -f "$PROJECT_DIR/scripts/alert-task.py" ] \
        && OPEN_KEYS=$(python3 "$PROJECT_DIR/scripts/alert-task.py" --open </dev/null 2>/dev/null || true)
    OPEN_KEYS=$(cut -f1 <<<"$OPEN_KEYS")
    if grep -qxF sentinel:start-red <<<"$OPEN_KEYS"; then
        проверка_после_перезагрузки
        if [ "$BOOT_RC" -eq 0 ]; then
            python3 "$PROJECT_DIR/scripts/alert-task.py" --resolve sentinel:start-red </dev/null >/dev/null 2>&1 || true
        fi
    fi
    touch "$HEARTBEAT_DIR/sentinel"
    exit "$RC"
fi

# ── 5. Режим загрузки: дождаться агента и проверить ВСЕ системы ─────────────
say "режим --boot: жду агента до ${BOOT_WAIT_SEC}с"
waited=0
while [ "$waited" -lt "$BOOT_WAIT_SEC" ]; do
    case "$(в_панели)" in claude|node) break ;; esac
    sleep 5; waited=$((waited + 5))
done
PANE=$(в_панели)
case "$PANE" in
    claude|node) AGENT_LINE="агент поднялся за ${waited}с (в панели: $PANE)" ;;
    нет-сессии)  AGENT_LINE="СЕССИИ НЕТ за ${BOOT_WAIT_SEC}с — поднимаю сам"
                 "$PROJECT_DIR/scripts/start-agent.sh" >> "$LOG_DIR/sentinel.log" 2>&1 \
                     && AGENT_LINE="сессии не было, поднял сам: $(в_панели)" || RC=1 ;;
    *)           AGENT_LINE="в панели '$PANE' — агента нет"; RC=1 ;;
esac
say "$AGENT_LINE"

# Сессию после перезагрузки поднимает юнит — и оставляет у пустого приглашения:
# пинок «подхвати работу» умеет только сторож сессий, а он в этот момент не
# при чём. Без этой строки после ребута агент жив и молчит, пока владелец не
# напишет первым, — то есть перезагрузка тихо останавливает работу.
case "$(в_панели)" in
    claude|node)
        if "$PROJECT_DIR/harness/demons/session-warden.sh" --kick >> "$LOG_DIR/sentinel.log" 2>&1; then
            AGENT_LINE="$AGENT_LINE; пинок «подхвати работу» отдан"
        else
            AGENT_LINE="$AGENT_LINE; ПИНОК НЕ ОТДАН — сессия стоит у пустого приглашения"
            RC=1
        fi ;;
esac

BOOT_MARKED=0
BOOT_LINE=""
# Плановую перезагрузку владельцу объявили заранее, и её зелёный итог — под капот.
# Метки нет — сервер упал сам (питание, ядро, хостер): об этом владелец узнаёт только
# отсюда, поэтому и при зелёном итоге — авария.
GREEN_KIND=авария
if [ -f "$REBOOT_MARK" ]; then
    GREEN_KIND=служебное
    проверка_после_перезагрузки
    [ "$BOOT_RC" -eq 5 ] || BOOT_MARKED=1
else
    # Внезапная перезагрузка: доклад прежний, к нему — итог подъёма систем.
    проверка_после_перезагрузки
    [ "$BOOT_RC" -eq 0 ] || RC=1
    BOOT_LINE="
подъём систем (boot_check, код $BOOT_RC): $(printf '%s\n' "$BOOT_OUT" | grep -E 'КРАСНЫЙ|^НЕ ПОДНЯЛСЯ' || printf '%s\n' "$BOOT_OUT" | tail -1)"
fi

проверка() { # $1=имя  $2=команда  → строка отчёта
    # В канал уходит последняя строка (владельцу нужен вердикт), но красный
    # вердикт без подробностей нечинибелен: полный вывод — в лог, рядом.
    local out
    if out=$(eval "$2" 2>&1); then printf '%s: ок — %s' "$1" "$(printf '%s' "$out" | tail -1)"
    else
        RC=1
        say "ПОДРОБНОСТИ КРАСНОГО «$1»:"
        printf '%s\n' "$out" >> "$LOG_DIR/sentinel.log" 2>/dev/null
        printf '%s: КРАСНЫЙ — %s (подробности в %s)' "$1" "$(printf '%s' "$out" | tail -1)" "$LOG_DIR/sentinel.log"
    fi
}

REPORT="Сервер загрузился, проверяю системы.

агент: $AGENT_LINE"
for unit in $UNITS; do
    REPORT="$REPORT
юнит $unit: $(состояние_юнита "$unit")"
done
REPORT="$REPORT
cron: $(состояние_юнита cron)
юнит-файлы: ${UNIT_NOTES:-выверены systemd, замечаний нет}
$(проверка "сторож команд" "cd '$PROJECT_DIR' && python3 scripts/hooks/test_guard_bash.py")
$(проверка "секреты (И-3)" "cd '$PROJECT_DIR' && bash scripts/check-secrets.sh")
$(проверка "сторож сессий" "cd '$PROJECT_DIR' && bash harness/demons/session-warden.sh --selftest")
$(проверка "срок входа" "cd '$PROJECT_DIR' && python3 scripts/check-login-expiry.py")
диск: $(df -h / | awk 'NR==2 {print $4" свободно из "$2}')
память: $(free -h | awk 'NR==2 {print $7" доступно из "$2}')
последний коммит: $(cd "$PROJECT_DIR" && git log --oneline -1 2>/dev/null)$BOOT_LINE"

# Метки демонов: называем только протухшие — здоровые владельцу не новость.
# Порог у КАЖДОЙ метки свой — период из HEARTBEAT_PERIODS ×2, ровно как судит
# heartbeat-watch. Общие «1500 минут» здесь стояли своим правилом и врали в обе
# стороны: memory-revision ходит раз в месяц (44640 мин) и через сутки объявлялся
# бы протухшим ежедневно, а часовой task-closer мог опоздать в 24 раза незаметно
# (разбор кода 11.09.2026, пункт 9).
STALE=""
for f in "$HEARTBEAT_DIR"/*; do
    [ -f "$f" ] || continue
    n=$(basename "$f"); a=$(возраст_метки "$n")
    # Период метки из таблицы; метки вне таблицы (рабочие файлы демонов) не судим
    # вовсе — у них нет расписания, и «протухание» для них не определено.
    period=""
    for entry in ${HEARTBEAT_PERIODS:-}; do
        [ "${entry%%:*}" = "$n" ] && { period="${entry##*:}"; break; }
    done
    [ -n "$period" ] || continue
    [ "$a" -gt $((period * 2)) ] && STALE="$STALE $n(${a}м при периоде ${period})"
done
[ -n "$STALE" ] && REPORT="$REPORT
метки протухли (возраст больше периода ×2):$STALE"

say "$REPORT"
if [ "$BOOT_MARKED" = 1 ]; then
    # Из прежнего доклада в канал идёт только красное и протухшее: зелёное
    # повторяло бы перечень подъёма, оно остаётся в журнале выше.
    old_red=0
    { [ "$RC" -ne 0 ] || [[ "$REPORT" == *КРАСНЫЙ* ]]; } && old_red=1
    # Пункт, красный и в перечне подъёма, весть уже назвала — второй раз не повторяем.
    доложить_перезагрузку "$old_red" "$(printf '%s\n' "$REPORT" | grep -E 'КРАСНЫЙ|^метки протухли' \
        | grep -vFf <(printf '%s\n' "$BOOT_OUT" | grep -oE '^[^:]+: КРАСНЫЙ') || true)"
    touch "$HEARTBEAT_DIR/sentinel"
    exit "$RC"
fi
# Красное в докладе — работа модели. Проверки считаются в подоболочках, и их
# RC до сюда не доходит, поэтому красный вердикт ищется и в самом тексте.
# Писателя может не быть (раскладка неполна) — сторож от этого не падает.
KIND="$GREEN_KIND"
DOOR_ARGS=()
if [ "$RC" -ne 0 ] || [[ "$REPORT" == *КРАСНЫЙ* ]]; then
    KIND=авария
    DOOR_ARGS=(--task sentinel:start-red)
elif [ -f "$PROJECT_DIR/scripts/alert-task.py" ]; then
    python3 "$PROJECT_DIR/scripts/alert-task.py" --resolve sentinel:start-red </dev/null >/dev/null 2>&1 || true
fi
# Полный доклад длиннее потолка сторожа канала (2231 знак при 1200 — 05.12.2026,
# владелец не получил ничего): в канал идёт итог под потолок, полный — вложением.
REPORT_FILE="$LOG_DIR/sentinel-boot-$(date +%F).txt"
printf '%s\n' "$REPORT" > "$REPORT_FILE"
CEILING=$(cd "$PROJECT_DIR" && python3 scripts/check-channel-messages.py --потолок 2>/dev/null)
[[ "$CEILING" =~ ^[0-9]+$ ]] || CEILING=1200
# Один пункт судят и перечень подъёма, и сам доклад: считаем и называем его один раз.
item_names() { printf '%s\n' "$REPORT" | grep -E ": ($1)" | sed -E "s/: ($1).*//; s/^.*\): //" | awk '!seen[$0]++'; }
ITEMS=$(item_names 'ок|КРАСНЫЙ' | wc -l)
mapfile -t RED_NAMES < <(item_names КРАСНЫЙ)
CAPTION="Сервер загрузился: пунктов $ITEMS, красных ${#RED_NAMES[@]}"
if [ "${#RED_NAMES[@]}" -gt 0 ]; then
    shown=0; list=""
    for name in "${RED_NAMES[@]}"; do
        # резерв под хвост «… и ещё N» с запасом на трёхзначное число
        candidate="$CAPTION: ${list:+$list, }$name… и ещё 999"
        [ "${#candidate}" -le "$CEILING" ] || break
        list="${list:+$list, }$name"; shown=$((shown + 1))
    done
    left=$(( ${#RED_NAMES[@]} - shown ))
    CAPTION="$CAPTION: $list"
    [ "$left" -gt 0 ] && CAPTION="$CAPTION… и ещё $left"
fi
CAPTION="${CAPTION:0:$CEILING}"
tg_send --file "$REPORT_FILE" --caption "$CAPTION" --вид "$KIND" "${DOOR_ARGS[@]}" || RC=1
touch "$HEARTBEAT_DIR/sentinel"
exit "$RC"
