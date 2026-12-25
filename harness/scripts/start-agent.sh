#!/usr/bin/env bash
#
# start-agent.sh — поднять tmux-сессию С АГЕНТОМ ВНУТРИ.
#
# Откуда взят: написан 11.08.2026 по улике владельца «сессия перезагрузилась,
# но автозапуска не произошло».
#
# Что было: юнит harness-agent исполнял `tmux new-session -d -s agent` — это
# создаёт сессию с ОБОЛОЧКОЙ. Systemd рапортовал active, tmux жил, а агента в
# панели не было вовсе; работа стояла до тех пор, пока session-warden не
# заметит «в панели не claude» (AGENT_DEAD_MIN=15 мин, cron раз в 10 мин) и не
# поднимет его сам. То есть после каждой перезагрузки сервера — от 15 до 25
# минут мёртвого агента, и это считалось нормой, потому что юнит зелёный.
#
# Команда запуска берётся ТОЛЬКО из AGENT_START_CMD в harness.conf — тем же
# ключом её берёт session-warden при ротации и при подъёме выпавшего агента.
# Вписать её в юнит значило бы завести второй источник истины: после смены
# ключа в конфиге сервер поднимался бы одной командой, а сторож — другой.
#
# Идемпотентен: сессия уже есть — не трогает (в ней может работать агент).
# Чем доказывается: --selftest поднимает СВОЮ одноразовую сессию и проверяет,
# что в панели оказалась заданная команда, а не оболочка.
set -euo pipefail

source "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/lib/config.sh"
INSTALL_CONF="${HARNESS_INSTALL_CONF:-$(konf_koren)/install.conf}"
HARNESS_CONF="${HARNESS_CONF:-$(konf_koren)/harness.conf}"
# Конфиги грузятся так, чтобы ОКРУЖЕНИЕ было старше файла: иначе проба с
# подставным путём судит БОЕВУЮ установку (улика 12.09.2026 — команда смены
# модели ушла в рабочую панель агента).
# shellcheck disable=SC1091
# Путь берётся по РЕАЛЬНОМУ файлу (readlink -f): pre-commit подключён в
# .git/hooks симлинком, и dirname дал бы .git/hooks, где библиотеки нет.
# Поймано первым же коммитом после правки, 12.09.2026.
konf_zagruzit PROJECT_DIR LOG_DIR TMUX_SESSION SECRETS_DIR AGENT_START_CMD CTX_WINDOW_TOKENS
source "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/lib/agent_pane_log.sh"
source "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/lib/pane.sh"

TMUX_SESSION="${TMUX_SESSION:-agent}"
AGENT_START_CMD="${AGENT_START_CMD:-claude --dangerously-skip-permissions}"
# Вход — только по подписке владельца: носитель чужого ключа срывается у самой
# команды (komanda_agenta, улика 10.10.2026 — его помнил сервер tmux).
AGENT_START_CMD="$(komanda_agenta "$AGENT_START_CMD")"
# Окно компакта задаёт режим через CTX_WINDOW_TOKENS; ключа нет — остаётся литерал юнита.
[ -z "${CTX_WINDOW_TOKENS:-}" ] || AGENT_START_CMD="CLAUDE_CODE_AUTO_COMPACT_WINDOW=$CTX_WINDOW_TOKENS $AGENT_START_CMD"
PROJECT_DIR="${PROJECT_DIR:-$HOME}"

raised=0

# Команда агента — дверью окна (pane.sh): в открытый вопрос она не вводится. В живом окне — под
# общим локом нажатий (pane_command). В только что созданном — без лока (pane_command_locked):
# делить окно не с кем, а отказ лока оставил бы пустую оболочку, которую повтор сочтёт поднятой.
# Имя окна точное, «=имя:»: голое находит по префиксу и дорабатывающую «<имя>-old-<epoch>».
enter_start_command() {  # дверь, сессия, команда
    TMUX_SESSION="=$2:" "$1" keys "$3" Enter \
        || { echo "команда запуска в сессию '$2' не подана: $PANE_REFUSAL" >&2; return 1; }
    [ -z "${LOG_DIR:-}" ] || agent_started_mark "$LOG_DIR"
}

поднять() {  # имя сессии, рабочий каталог, команда
    # Точное имя: после ротации с преемником рядом живёт «<имя>-old-<epoch>», а голое
    # `-t agent` находит сессию по префиксу и принял бы дорабатывающую за агента.
    if tmux has-session -t "=$1" 2>/dev/null; then
        echo "сессия '$1' уже есть — не трогаю (в ней может работать агент)"
        return 0
    fi
    raised=1
    # Сессия поднимается С ОБОЛОЧКОЙ, а команда агента идёт в неё вводом.
    #
    # Улика 13.08.2026: владелец сидел в `tmux attach -t agent` и смотрел за
    # работой. Пришла ротация, агент вышел — а вместе с ним закрылась и сессия,
    # созданная командой (tmux убивает сессию, когда завершился её процесс, и
    # отсоединяет всех клиентов). Владельца выбросило в голый терминал посреди
    # смены; выглядело это как падение всего харнеса.
    #
    # С оболочкой выход агента возвращает панель к приглашению: сессия жива,
    # владелец остаётся внутри и видит, что происходит. Признак «агент ушёл»
    # при этом не теряется — session-warden различает оболочку в панели
    # отдельной веткой (смена_состоялась → «оболочка»), она была там всегда.
    # tmux-боевой: запуск агента: сессия agent на боевом сервере и есть цель скрипта
    tmux new-session -d -s "$1" -c "$2"
    # Запись панели включается ДО команды: выход агента сразу после ввода — как
    # раз тот случай, ради которого она нужна.
    [ -z "${LOG_DIR:-}" ] || pane_log_attach "$1" "$LOG_DIR"
    enter_start_command pane_command_locked "$1" "$3" || return 1
    echo "сессия '$1' поднята с оболочкой, агент запущен вводом: $3"
}

# Режимы для сессии, которая УЖЕ есть: без режима скрипт говорит «уже есть — не трогаю»,
# и подсказка «запусти start-agent.sh» там ничего не делает.
#   --команда   печатает команду запуска агента (с носителем личности) и выходит;
#   --в-панель  сессия есть и в панели оболочка — вводит в неё команду агента; в панели
#               уже работает не оболочка (агент, любая программа) — ничего не вводит.
if [ "${1:-}" = "--команда" ]; then
    printf '%s\n' "$AGENT_START_CMD"
    exit 0
fi
# Ворота выключателя харнеса (harness-switch.py): файл есть — сессию не поднимать.
# После перезагрузки harness-agent стоит в автозапуске и без этого поднял бы агента
# выключенному харнесу. Файл битый — тоже закрыто.
if [ "${1:-}" != "--selftest" ] && [ -e "${HARNESS_SWITCH_STATE_DIR:-$PANEL_STATE_DIR}/harness-off.json" ]; then
    echo "харнес выключен — сессию не поднимаю"
    exit 0
fi
if [ "${1:-}" = "--в-панель" ]; then
    if tmux has-session -t "=$TMUX_SESSION" 2>/dev/null; then
        pane_now=$(tmux display-message -p -t "=$TMUX_SESSION:" '#{pane_current_command}')
        case "$pane_now" in
            bash|sh|zsh|dash)
                enter_start_command pane_command "$TMUX_SESSION" "$AGENT_START_CMD" || exit 1
                echo "в панели сессии '$TMUX_SESSION' была оболочка — агент запущен вводом: $AGENT_START_CMD" ;;
            *) echo "в панели сессии '$TMUX_SESSION' работает «$pane_now», не оболочка — ничего не ввожу" ;;
        esac
        exit 0
    fi
fi

# Остановка юнита (ExecStop): гасит преемника и всех дорабатывающих, чужие сессии не трогает.
# Код всегда 0: отсутствие сессий агента — не провал остановки (systemd счёл бы его таким).
погасить_смены() {
    local sess
    while IFS= read -r sess; do
        if [ "$sess" = "$TMUX_SESSION" ] || [[ "$sess" =~ ^"$TMUX_SESSION"-old-[0-9]+$ ]]; then
            tmux kill-session -t "=$sess" 2>/dev/null || true
        fi
    done < <(tmux list-sessions -F '#{session_name}' 2>/dev/null || true)
    return 0
}
if [ "${1:-}" = "--stop" ]; then
    погасить_смены
    exit 0
fi

if [ "${1:-}" = "--selftest" ]; then
    command -v tmux >/dev/null 2>&1 || { echo "SELFTEST: нет tmux — поднимать нечем"; exit 1; }
    ok=1
    T=$(mktemp -d)
    S="запуск-selftest-$$"

    # БОЛЬНОЙ СЛУЧАЙ: как делал юнит до починки — сессия без команды.
    # В панели оболочка, агента нет, а systemd считает юнит поднятым.
    # tmux-боевой: долг: самотест на боевом сервере (имя с $$), перевести на свой
    tmux new-session -d -s "$S-старый"
    sleep 0.5
    before=$(tmux display-message -p -t "$S-старый" '#{pane_current_command}')
    tmux kill-session -t "$S-старый" 2>/dev/null || true
    case "$before" in
        bash|sh|zsh|dash) printf '  ок    БОЛЬНОЙ СЛУЧАЙ: `tmux new-session -d -s имя` даёт «%s» в панели — агента нет\n' "$before" ;;
        *) printf '  ПЛОХО больной случай не воспроизвёлся: в панели «%s», ждали оболочку\n' "$before"; ok=0 ;;
    esac

    # ЗДОРОВЫЙ: команда доезжает в панель. Вместо claude — заведомо живущий
    # процесс: селфтест обязан проверять МЕХАНИЗМ, а не наличие подписки.
    поднять "$S" "$T" "sleep 30" >/dev/null
    sleep 0.5
    after=$(tmux display-message -p -t "$S" '#{pane_current_command}')
    [ "$after" = "sleep" ] \
        && printf '  ок    команда запуска оказалась в панели («%s»), а не оболочка\n' "$after" \
        || { printf '  ПЛОХО в панели «%s», ждали «sleep»\n' "$after"; ok=0; }

    # БОЛЬНОЙ СЛУЧАЙ 13.08.2026: сессия, СОЗДАННАЯ КОМАНДОЙ, умирает вместе с
    # процессом — и выбрасывает всех приаттаченных клиентов. Так владельца
    # вынесло из tmux в момент ротации.
    # tmux-боевой: долг: самотест на боевом сервере (имя с $$), перевести на свой
    tmux new-session -d -s "$S-командой" -c "$T" "sleep 1"
    sleep 2
    if tmux has-session -t "$S-командой" 2>/dev/null; then
        printf '  ПЛОХО больной случай не воспроизвёлся: сессия, созданная командой, пережила её выход\n'; ok=0
        tmux kill-session -t "$S-командой" 2>/dev/null || true
    else
        printf '  ок    БОЛЬНОЙ СЛУЧАЙ: сессия, созданная командой, исчезла вместе с ней — клиентов бы выбросило\n'
    fi

    # ЗДОРОВЫЙ: наш способ — выход агента возвращает оболочку, сессия жива и
    # владелец в ней остаётся.
    поднять "$S-переживёт" "$T" "sleep 1" >/dev/null
    sleep 2
    if tmux has-session -t "$S-переживёт" 2>/dev/null; then
        pane_after=$(tmux display-message -p -t "$S-переживёт" '#{pane_current_command}')
        case "$pane_after" in
            bash|sh|zsh|dash) printf '  ок    выход агента вернул оболочку («%s»), сессия жива — владельца не выбрасывает\n' "$pane_after" ;;
            *) printf '  ПЛОХО сессия жива, но в панели «%s», ждали оболочку\n' "$pane_after"; ok=0 ;;
        esac
        tmux kill-session -t "$S-переживёт" 2>/dev/null || true
    else
        printf '  ПЛОХО сессия умерла вместе с агентом — владельца выбросит из tmux\n'; ok=0
    fi

    # ЗДОРОВЫЙ: рабочий каталог — тот, что заказан.
    pane_path=$(tmux display-message -p -t "$S" '#{pane_current_path}')
    [ "$pane_path" = "$T" ] \
        && printf '  ок    рабочий каталог панели — заданный\n' \
        || { printf '  ПЛОХО каталог панели «%s», ждали «%s»\n' "$pane_path" "$T"; ok=0; }

    # ЗДОРОВЫЙ: идемпотентность — повтор не убивает работающую сессию.
    поднять "$S" "$T" "sleep 30" | grep -q "уже есть" \
        && printf '  ок    повторный запуск не трогает живую сессию\n' \
        || { printf '  ПЛОХО повторный запуск не распознал живую сессию\n'; ok=0; }

    # БОЛЬНОЙ СЛУЧАЙ (12.08.2026): сессия поднята — и молчит. До правки скрипт
    # заканчивался на этом, а пинок отдавал только сторож; после «tmux слетел
    # целиком» юнит возвращал сессию за 10с, сторож заставал живого claude и
    # молчал — агент стоял у пустого приглашения при полностью исправном коде.
    printf 'TMUX_SESSION="%s-пинок"\nPROJECT_DIR="%s"\n' "$S" "$T" > "$T/install.conf"
    printf 'AGENT_START_CMD="sleep 30"\n' > "$T/harness.conf"
    вызвать_себя() {
        HARNESS_INSTALL_CONF="$T/install.conf" HARNESS_CONF="$T/harness.conf" \
            KICK_CMD="touch $T/пинок-заказан" bash "$0" >/dev/null 2>&1
        sleep 1
    }
    вызвать_себя
    [ -f "$T/пинок-заказан" ] \
        && printf '  ок    подъём НОВОЙ сессии заказывает пинок «подхвати работу»\n' \
        || { printf '  ПЛОХО сессия поднята, а пинок не заказан — агент останется у пустого приглашения\n'; ok=0; }

    # ЗДОРОВЫЙ: сессия уже была — никого не поднимали, значит и будить некого.
    rm -f "$T/пинок-заказан"
    вызвать_себя
    [ ! -f "$T/пинок-заказан" ] \
        && printf '  ок    повтор на живой сессии пинка НЕ заказывает\n' \
        || { printf '  ПЛОХО пинок ушёл в сессию, где уже кто-то работает\n'; ok=0; }
    tmux kill-session -t "$S-пинок" 2>/dev/null || true

    # ЗДОРОВЫЙ: --stop гасит сессию агента и дорабатывающих, соседей по префиксу не трогает, код 0.
    # Свой сервер стенда: --stop перебирает ВСЕ сессии сервера, а на боевом рядом живут
    # настоящие смены. Сокет — тот, что голый tmux возьмёт по TMUX_TMPDIR.
    stand_tmp="$T/tmux-stop"; stand_sock="$stand_tmp/tmux-$(id -u)/default"
    mkdir -p -m 700 "$stand_tmp/tmux-$(id -u)"
    printf 'TMUX_SESSION="%s-ст"\nPROJECT_DIR="%s"\n' "$S" "$T" > "$T/install.conf"
    for n in "$S-ст" "$S-ст-old-1795209000" "$S-стX"; do tmux -S "$stand_sock" new-session -d -s "$n" -c "$T" "sleep 60"; done
    env -u TMUX -u TMUX_PANE TMUX_TMPDIR="$stand_tmp" TMUX_SESSION="$S-ст" HARNESS_INSTALL_CONF="$T/install.conf" HARNESS_CONF="$T/harness.conf" bash "$0" --stop >/dev/null 2>&1; stop_rc=$?
    alive=""
    for n in "$S-ст" "$S-ст-old-1795209000" "$S-стX"; do tmux -S "$stand_sock" has-session -t "=$n" 2>/dev/null && alive="$alive $n"; done
    tmux -S "$stand_sock" kill-server 2>/dev/null || true
    [ "$stop_rc" = 0 ] && [ "$alive" = " $S-стX" ] \
        && printf '  ок    --stop гасит агента и его «-old-», соседа по префиксу не трогает, код 0\n' \
        || { printf '  ПЛОХО --stop: код %s, живы:%s\n' "$stop_rc" "$alive"; ok=0; }

    tmux kill-session -t "$S" 2>/dev/null || true
    rm -rf "$T"
    (( ok )) && { echo "SELFTEST: зелёный (9 путей, первый, третий и седьмой — больные случаи)"; exit 0; }
    echo "SELFTEST: КРАСНЫЙ"; exit 1
fi

поднять "$TMUX_SESSION" "$PROJECT_DIR" "$AGENT_START_CMD"

# Поднять процесс — не то же, что вернуть работу. Пока юнит перезапускался
# только по сбою, поручение свежей сессии отдавал сторож; с 11.08.2026 у
# harness-agent стоит Restart=always, и после «tmux слетел целиком» сессия
# возвращается за 10 секунд САМА (замерено пробой 12.08). Сторож приходит по
# расписанию через 10 минут, видит в панели живой claude и справедливо
# молчит — а тот стоит у пустого приглашения и не знает, что он на смене.
# Пинок отдаёт тот, кто поднял: механика — в одном месте (--kick), повтор
# гасится кулдауном внутри неё. Отвязанно и в фоне: ExecStart юнита обязан
# завершиться сразу, а пинок ждёт появления агента в панели.
KICK_CMD="${KICK_CMD:-$PROJECT_DIR/harness/demons/session-warden.sh --kick}"
if [ "$raised" = 1 ]; then
    setsid $KICK_CMD >/dev/null 2>&1 &
    echo "пинок «подхвати работу» заказан: $KICK_CMD"
fi
