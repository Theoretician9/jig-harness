#!/usr/bin/env bash
# shellcheck shell=bash
# Часть сторожа сессий (harness/demons/session-warden.sh) — процесс агента: найти, поднять, понять, будить ли.
# Кто в панели и не двое ли их (nest_guard, check_two_agents), подъём (start_agent), кнопка
# ревизии, а также будить ли молчащую смену, пульс, причина простоя и «поезд стоит».

knopka_revizii() {  # $1 = файл-флага, $2 = путь демона ревизии
    # Кнопка панели «ревизия сейчас» — ФЛАГ, а не ключ конфига. Ключ читает
    # месячный cron, а сбрасывать его пришлось бы демону, то есть второму
    # писателю /etc/harness/harness.conf (спека ревизии, C-5). Флаг кладёт
    # панель, снимает сторож — и обещание «в ближайшую проверку» правдиво.
    [ -f "$1" ] || return 0
    # Выключатель фоновых: погашенный запуск не должен съесть кнопку молча.
    # HARNESS_SCRIPTS, а не PROJECT_DIR: самотест зовёт её до загрузки паспорта.
    local gate=0
    "$HARNESS_SCRIPTS/run-background.sh" --разрешён project-revision || gate=$?
    if [ "$gate" -eq 1 ]; then
        say "кнопка ревизии: ревизия отложена выключателем — флаг остаётся"
        return 0
    fi
    rm -f "$1"
    if [ ! -x "$2" ] && [ ! -f "$2" ]; then
        say "кнопка ревизии: демона нет ($2) — флаг снят, запускать нечего"
        return 1
    fi
    say "кнопка ревизии: запускаю $2 --сейчас"
    setsid nohup "$HARNESS_SCRIPTS/run-background.sh" project-revision -- bash "$2" --сейчас >> "$LOG_DIR/project-revision.log" 2>&1 < /dev/null &
    return 0
}

# Кто в панели. Отдельным словом «мертва» — панель, переживившая свой процесс
# (remain-on-exit): опыт 13.08.2026 показал, что `pane_current_command` у неё
# продолжает показывать ПРЕЖНЮЮ команду, то есть «claude» уже после выхода
# агента. Всякий, кто спросит «агент на месте?», получил бы ответ про мертвеца.

# Судья по дереву процессов (scripts/lib/agent_processes.py). Из проб путь к
# проекту подменяется, поэтому библиотека берётся от PROJECT_DIR, как tg_send.sh.
agent_proc() {
    TMUX_SESSION="$TMUX_SESSION" AGENT_USER="${AGENT_USER:-}" \
        python3 "$PROJECT_DIR/scripts/lib/agent_processes.py" "$@"
}

# Тревога не чаще раза в период: метка $LOG_DIR/<ключ>.told хранит время
# последней УСПЕШНОЙ отправки. Не ушла — метки нет, и следующий круг повторит.
# $1 ключ, $2 текст, $3 задача для tg_send.
alarm_once() {
    local stamp="$LOG_DIR/$1.told" period="${NEST_ALARM_PERIOD_SEC:-3600}" age
    if [ -f "$stamp" ]; then
        age=$(( $(date +%s) - $(stat -c '%Y' "$stamp") ))
        [ "$age" -lt "$period" ] && return 0
    fi
    mkdir -p "$LOG_DIR"
    if tg_send "$2" --несмотря-на-лимит --вид авария --task "$3"; then
        date +%s > "$stamp"
    else
        say "тревога «$1» не ушла — повторю в следующем круге"
    fi
    return 0
}

# Совет «systemctl restart» — только если живого агента нет: при lost/orphan
# перезапуск юнита убил бы живую смену, а тревогу о них уже послал nest_guard.
refusal_hint() {
    [ -z "${NEST_REFUSAL:-}" ] || return 0
    tg_send "Сессии агента нет, и поднять её командой «$AGENT_START_CMD» не удалось. Нужны ваши руки: sudo -u $AGENT_USER -H systemctl restart harness-agent" --вид авария --несмотря-на-лимит --task session-warden:no-agent \
        || say "и сигнал не ушёл"
}

# Гнезда tmux нет — это не всегда «агента нет». Сокет бывает удалён при живом
# сервере (отчёт другого сервера, 29.10.2026): подъём по has-session поднял
# второй сервер со второй сменой. Здесь судится по дереву процессов.
# Коды: 0 — гнездо есть или возвращено (start_agent кончен), 1 — отказ с
# тревогой владельцу, 2 — агента нет вовсе, поднимать штатно.
# NEST_REFUSAL нужен вызывающему: при живом агенте совет «systemctl restart»
# вреден — перезапуск юнита убил бы живую смену.
nest_guard() {
    local verdict waited=0
    NEST_REFUSAL=""
    verdict=$(agent_proc status 2>/dev/null) || true
    case "${verdict%%$'\n'*}" in
        ok) rm -f "$LOG_DIR/nest-lost.told" "$LOG_DIR/nest-orphan.told"; return 0 ;;
        lost)
            say "сокет tmux '$TMUX_SESSION' пропал, а сервер с агентом жив — возвращаю сокет сигналом USR1, второй сервер не поднимаю"
            agent_proc restore-nest >/dev/null 2>&1 || true
            while :; do
                if tmux has-session -t "=$TMUX_SESSION" 2>/dev/null; then
                    say "сокет tmux вернулся"
                    return 0
                fi
                [ "$waited" -lt "${NEST_RESTORE_WAIT_SEC:-10}" ] || break
                sleep 1; waited=$((waited + 1))
            done
            NEST_REFUSAL="lost"
            alarm_once nest-lost "Гнездо tmux '$TMUX_SESSION' пропало, а сервер tmux с агентом жив. Сигнал возврата сокета не помог за ${waited}с. Вторую смену не поднимаю — она писала бы в то же дерево. Нужны ваши руки: найти сервер (pgrep -a 'tmux: server') и вернуть сокет (kill -USR1 <pid>), перезапуск юнита убьёт живую смену." \
                session-warden:nest-lost
            return 1 ;;
        orphan)
            NEST_REFUSAL="orphan"
            say "tmux-сервера нет, но агент (claude) жив вне tmux — вторую смену не поднимаю"
            alarm_once nest-orphan "Сервера tmux нет, но процесс агента claude жив вне tmux. Вторую смену не поднимаю — она работала бы параллельно с живой. Нужны ваши руки: посмотреть, кто это (pgrep -a claude), и закрыть лишнее." \
                session-warden:nest-orphan
            return 1 ;;
    esac
    return 2
}

# Два основных агента сразу — две смены пишут в одно дерево. Тревога только
# когда ТОТ ЖЕ состав pid'ов держится два круга подряд и не короче
# TWO_AGENTS_CONFIRM_SEC: короткоживущий второй (каждый круг новый pid) — не
# смена. Порог 540, а не 600: круги cron расходятся на секунды. Смена состава
# сбрасывает since. Метка .told хранит, о каком составе уже сказано.
# Законная дорабатывающая смена (флаг) уже исключена судьёй two-agents.
check_two_agents() {
    local state="$LOG_DIR/two-agents.state" pids rc=0 since="" since_epoch="" now fresh=1
    pids=$(agent_proc two-agents 2>/dev/null) || rc=$?
    case "$rc" in
        0)
            # Условие ушло — снимаем по журналу тревог, а не по метке .told:
            # метка живёт в LOG_DIR и теряется, журнал — нет.
            if declare -F alert_task >/dev/null; then
                alert_task --resolve session-warden:two-agents
            fi
            rm -f "$state" "$state.told"; return 0 ;;
        1) ;;
        *) return 0 ;;
    esac
    mkdir -p "$LOG_DIR"
    now=$(date +%s)
    if [ "$(sed -n 's/^pids=//p' "$state" 2>/dev/null | head -1)" = "$pids" ]; then
        since=$(sed -n 's/^since=//p' "$state" | head -1)
        since_epoch=$(sed -n 's/^since_epoch=//p' "$state" | head -1)
        [ -z "$since_epoch" ] || fresh=0
    fi
    [ -n "$since_epoch" ] || { since_epoch=$now; since=$(date -d "@$now" '+%Y-%m-%dT%H:%M:%S'); }
    printf 'count=%s\npids=%s\nsince=%s\nsince_epoch=%s\nupdated=%s\n' \
        "$(wc -w <<<"$pids")" "$pids" "$since" "$since_epoch" "$(date '+%Y-%m-%dT%H:%M:%S')" > "$state"
    [ "$fresh" = 0 ] && [ $((now - since_epoch)) -ge "${TWO_AGENTS_CONFIRM_SEC:-540}" ] || return 0
    [ "$(cat "$state.told" 2>/dev/null)" = "$pids" ] && return 0
    # Выключатель данными (harness.conf): ложная тревога будит владельца.
    [ "${TWO_AGENTS_ALARM:-1}" != 0 ] || { say "тревога «два агента» выключена: TWO_AGENTS_ALARM=0"; return 0; }
    if tg_send "Работают два агента: pids $pids. Оставить одну смену: bash scripts/one-shift.sh" \
        --вид авария --несмотря-на-лимит --task session-warden:two-agents; then
        printf '%s' "$pids" > "$state.told"
    else
        say "тревога о двух агентах не ушла — повторю в следующем круге"
    fi
    return 0
}

# Агент вышел вскоре после ввода команды запуска — владельцу тревога с хвостом
# панели. Время выхода — по последней записи в журнал панели: сторож приходит
# раз в 15 минут и сам момент выхода не видит. Говорится один раз на метку
# запуска, и ДО повторного подъёма: он перезапишет метку.
early_exit_alarm() {
    local started="$LOG_DIR/$AGENT_STARTED_NAME" told="$LOG_DIR/agent-early-exit.told" file="$LOG_DIR/$AGENT_PANE_LOG_NAME"
    local at last tail_text
    [ -s "$started" ] && [ -s "$file" ] || return 0
    at=$(cat "$started" 2>/dev/null); [[ "$at" =~ ^[0-9]+$ ]] || return 0
    [ "$(cat "$told" 2>/dev/null)" = "$at" ] && return 0
    if tmux has-session -t "=$TMUX_SESSION" 2>/dev/null && pane_is_agent "$(pane_cmd)"; then return 0; fi
    last=$(stat -c '%Y' "$file")
    # Вывод должен быть ПОСЛЕ ввода команды: иначе это хвост прошлого запуска.
    [ "$last" -ge "$at" ] && [ $(( last - at )) -le "$AGENT_EARLY_EXIT_SEC" ] || return 0
    tail_text=$(pane_log_tail "$LOG_DIR" 15)
    if tg_send "Агент вышел через $(( last - at < 0 ? 0 : last - at )) с после запуска (порог ${AGENT_EARLY_EXIT_SEC} с) — он не удержался в панели. Последние строки панели:
${tail_text:-(журнал панели пуст)}" --вид авария --несмотря-на-лимит --task session-warden:early-exit; then
        printf '%s' "$at" > "$told"
    else
        say "тревога о раннем выходе агента не ушла — повторю в следующем круге"
    fi
    return 0
}

# Каталог, из которого запущен claude в панели; пусто — агента в панели нет.
# Берётся у самого процесса (/proc/<pid>/cwd): панель и оболочка могут стоять в
# одном каталоге, а claude — запущен из другого.
agent_cwd() {
    local queue pid first
    queue=$(tmux display-message -p -t "=$TMUX_SESSION:" '#{pane_pid}' 2>/dev/null) || return 0
    while [ -n "$queue" ]; do
        pid="${queue%% *}"; first="$queue"
        [ "$first" = "$pid" ] && queue="" || queue="${first#* }"
        case "$(cat "/proc/$pid/comm" 2>/dev/null)" in
            claude|node) readlink "/proc/$pid/cwd" 2>/dev/null; return 0 ;;
        esac
        queue="$queue $(pgrep -P "$pid" 2>/dev/null | tr '\n' ' ')"
        queue="${queue# }"
    done
    return 0
}

# 0 — claude в панели запущен не из PROJECT_DIR (AGENT_CWD — где он стоит).
agent_cwd_wrong() {
    local cwd
    AGENT_CWD=""
    cwd=$(agent_cwd)
    [ -n "$cwd" ] || return 1
    # Подкаталог проекта — свой: claude поднимается по дереву к CLAUDE.md проекта.
    case "$cwd/" in "$(readlink -f "$PROJECT_DIR")"/*) return 1 ;; esac
    AGENT_CWD="$cwd"
    return 0
}

# Подъём агента после ротации (Б-4а). Команда запуска — только в оболочку:
# в чужой процесс (редактор, зависший claude) её слать так же опасно.
#
# Улика 11.08.2026 (проба ротации): с тех пор как юнит создаёт сессию КОМАНДОЙ
# (`tmux new-session … "$AGENT_START_CMD"`), выход агента закрывает и панель, и
# всю сессию. Слать команду запуска стало некуда: подъём начинается с самой
# сессии. Юнит её не вернёт — при штатном выходе rc=0, а у него Restart=on-failure.
# `8>&-` у каждого запуска, порождающего tmux-СЕРВЕР, — не украшение.
# Пережито 12.08.2026: лок сторожа взят дескриптором 8 (`exec 8>>` выше),
# затем сторож поднял агента, tmux-сервер унаследовал этот дескриптор и стал
# держать лок ВЕЧНО — он демон и не умирает. Девять плановых прогонов подряд
# вышли «лок занят»; сторож был мёртв 40 минут, а нашлось это случайно.
# Круг замкнутый: ротацию делает сторож, а первая же ротация его и убивает —
# сессия после неё дорастает до автокомпакта, ради избежания которого он есть.
# Улика: `/proc/42014/fd/8 -> …/session-warden.lock`, tmux запущен 13:36:23,
# ровно в момент ротации.
# Проверено пробой: `exec {FD}>>` НЕ спасает (bash не ставит close-on-exec —
# потомок видит дескриптор), спасает только явное закрытие при вызове.
start_agent() {
    local cmd waited=0 zapusk
    # Чем войдёт поднятая смена. Носитель чужого ключа срывается ЗДЕСЬ, у
    # самой отправки: поставленный на загрузке конфига, он обходится любым,
    # кто задаёт AGENT_START_CMD позже, — и проба судила бы не тот путь.
    zapusk="$(komanda_agenta "$AGENT_START_CMD")"
    # Подмена конфига живёт одной командой, а не в окружении tmux-сервера:
    # сервер — демон, он не умирает, и всё, что осело в его глобальном
    # окружении, наследует КАЖДАЯ будущая сессия агента. Улика 12.08.2026:
    # HARNESS_CONF со смоук-порогом «ротация при 1% окна» остался в глобале
    # после пробы ротации; поднятая сессия унаследовала его, и первый же
    # ручной прогон сторожа объявил ротацию на 26% окна.
    # Та же беда, но дороже: носитель чужого входа. Сервер tmux нёс его с
    # 30.09 (поднят, когда переменная стояла в профиле), и каждая созданная
    # им панель получала ЧУЖУЮ подписку — владелец 10.10: «при ротации
    # подключается аккаунт, в котором у меня закончился лимит». У команды
    # запуска носитель срывает komanda_agenta; здесь он снимается у сервера,
    # чтобы его не унаследовала панель, открытая руками.
    очистить_окружение_сервера
    if ! tmux has-session -t "=$TMUX_SESSION" 2>/dev/null; then
        local nest=0
        nest_guard || nest=$?
        case "$nest" in 0) return 0 ;; 1) return 1 ;; esac
    fi
    if ! tmux has-session -t "=$TMUX_SESSION" 2>/dev/null; then
        say "tmux-сессии '$TMUX_SESSION' нет — поднимаю её вместе с агентом"
        if [ -x "$PROJECT_DIR/scripts/start-agent.sh" ]; then
            "$PROJECT_DIR/scripts/start-agent.sh" 8>&- || return 1
            agent_started_mark "$LOG_DIR"
            while [ "$waited" -lt "$AGENT_START_TIMEOUT_SEC" ]; do
                sleep 5; waited=$((waited + 5))
                case "$(pane_cmd)" in claude|node) say "агент поднялся вместе с сессией за ${waited}с"; return 0 ;; esac
            done
            say "сессия поднята, но агента в панели нет за ${AGENT_START_TIMEOUT_SEC}с (там: $(pane_cmd))"
            return 1
        fi
        # Запасной путь — тот же подъём, что у преемника при ротации.
        поднять_сессию_с_агентом
        return $?
    fi
    pane_log_attach "$TMUX_SESSION" "$LOG_DIR"
    cmd=$(pane_cmd)
    case "$cmd" in
        claude|node) say "в панели уже claude/node — агент запущен без меня"; return 0 ;;
        # Мёртвой панели ввод не отдать: её оживляют respawn, а не send-keys.
        мертва)
            say "панель пережила выход агента (remain-on-exit) — оживляю её командой запуска"
            tmux respawn-pane -t "=$TMUX_SESSION:" -c "$PROJECT_DIR" "$zapusk" 8>&- || return 1
            agent_started_mark "$LOG_DIR" ;;
        bash|sh|zsh|dash)
            say "запускаю агента: $AGENT_START_CMD"
            # Строка оболочки очищается ДО команды. В ней мог остаться висячий
            # ввод: лестница ответов диалогу слала в панель цифры и Escape, а
            # readline держит Escape началом мета-последовательности и съедает
            # ПЕРВУЮ букву следующей команды. Улика 21.09.2026: подъём пришёл
            # как «laude --model claude-opus-5 …», «Command laude not found»,
            # агент не поднялся за 120с, работа стояла 27 минут.
            pane_command keys C-c || true
            sleep "${PANE_ENTER_DELAY:-0.7}"
            # cd в команде: оболочка панели могла остаться в чужом каталоге
            # (владелец запускал claude из ~), а claude берёт CLAUDE.md и
            # память из каталога, где он запущен.
            pane_command keys "cd '$PROJECT_DIR' && $zapusk" Enter \
                || { say "команда запуска не подана: $PANE_REFUSAL"; return 1; }
            agent_started_mark "$LOG_DIR" ;;
        *) say "в панели '$cmd' — не оболочка, команду запуска не шлю"; return 1 ;;
    esac
    while [ "$waited" -lt "$AGENT_START_TIMEOUT_SEC" ]; do
        sleep 5; waited=$((waited + 5))
        # Метку ставит ТОЛЬКО тяжёлый путь: по её возрасту решается, не пора ли
        # перезапустить процесс ради памяти, которую «/clear» не освобождает.
        case "$(pane_cmd)" in
            claude|node)
                say "агент поднялся за ${waited}с"
                full_restart_mark "$HEARTBEAT_DIR/.полный-перезапуск"
                return 0 ;;
        esac
    done
    say "агент НЕ поднялся за ${AGENT_START_TIMEOUT_SEC}с (в панели: $(pane_cmd))"
    return 1
}


# Будить ли смену, когда она молчит. Решение отдельной функцией, потому что
# проба обязана судить БОЕВОЙ код: переписанная у себя копия зеленела бы после
# любой правки боя ([[comparing-two-implementations-turns-tautological]]).
#
# СЛУЧАЙ 26.09.2026: смена стояла, ожидая слова владельца по шагу 3 спеки, и
# получила три пинка подряд «если лимит подписки обновился — продолжай». Лимита
# не было, продолжать было нечего, и каждый пинок стоил полного шага агента со
# всем накопленным контекстом. Ветка 6 этот довод уже знает («агента не
# трогаем — будить нечем»), а ветка лимита в прибор очереди не смотрела вовсе.
budit_smenu() {  # $1=число работ, $2=строка ждущих → 0 будить, 1 не будить
    local rabot="$1" zhdut="$2"
    # Прибор не ответил (пусто, не число) — будим: молчать из-за сломанного
    # прибора нельзя, это уже решено веткой 6 тем же доводом.
    [[ "$rabot" =~ ^[0-9]+$ ]] || return 0
    [ "$rabot" -gt 0 ] && return 0          # работа есть — будить есть зачем
    [ -n "$zhdut" ] && return 1             # всё ждёт владельца — будить нечем
    return 0                                # ни работы, ни ждущих — прежнее поведение
}

# «Работы нет, смена у приглашения»: делать самой нечего (wip без блокера —
# тоже работа; судья тот же, что у «будить ли смену»), ход закончен после
# последнего успешного ответа, и владелец не писал после последнего отчёта.
# Свежий транскрипт сам по себе работой не считается: его освежает и ответ на
# пинок сторожа. Мера и срок — в данных: слово владельца новее отчёта снимает
# состояние (смена работает над ответом), незаконченный ход — тоже (смена
# работает или зависла, и о зависании говорят как прежде).
blocked_idle() {  # $1=работ $2=ждущие $3=слово владельца $4=отчёт $5=конец хода $6=ответ (epoch) → 0 у приглашения
    budit_smenu "$1" "$2" && return 1
    [[ "$6" =~ ^[0-9]+$ ]] || return 1          # ответа не видно — судить нечем
    [ "${3:-0}" -gt "${4:-0}" ] && return 1     # владелец сказал после отчёта
    [ "${5:-0}" -ge "$6" ]                      # ход закончен после ответа
}

# Время последнего слова владельца: входящие лежат файлами в inbox/ и
# inbox/обработано/ и строкой в inbox.jsonl — берём время самого свежего.
owner_last_word_epoch() {
    local newest jsonl
    newest=$(find "$LOG_DIR/inbox" "$LOG_DIR/inbox/обработано" -maxdepth 1 -type f \
             -name '*.txt' -printf '%T@\n' 2>/dev/null | sort -nr | head -1 | cut -d. -f1 || true)
    jsonl=$(stat -c '%Y' "$LOG_DIR/inbox.jsonl" 2>/dev/null || true)
    [ "${jsonl:-0}" -gt "${newest:-0}" ] && newest="$jsonl"
    printf '%s\n' "${newest:-0}"
}

# Число из файла-метки (отчёт, конец хода); нет или мусор — 0.
epoch_from() {  # $1 = файл
    local v; v=$(cat "$1" 2>/dev/null || true)
    [[ "$v" =~ ^[0-9]+$ ]] && printf '%s\n' "$v" || printf '0\n'
}

# Время последнего успешного ответа — тот же судья, что немота (stall-in-log.py).
last_answer_epoch() {  # $1 = транскрипт → epoch (пусто — ответов нет)
    python3 - "$HARNESS_SCRIPTS/stall-in-log.py" "$1" 2>/dev/null <<'PY' || true
import datetime, importlib.util, sys
spec = importlib.util.spec_from_file_location("stall_in_log", sys.argv[1])
judge = importlib.util.module_from_spec(spec)
spec.loader.exec_module(judge)
mark = judge.последний_ответ(sys.argv[2])
if mark:
    print(int(datetime.datetime.fromisoformat(str(mark).replace("Z", "+00:00")).timestamp()))
PY
}

# Пульс отчётности: просить ли у смены статус. У приглашения отчитываться не о
# чем: пинок рождает ответ, ответ освежает транскрипт, и следующий обход снова
# видит «работа идёт» — круг без конца.
# Срабатывает, когда к следующему обходу отчёту станет больше порога: на обходе
# раз в WARDEN_PERIOD_MIN минут провал виден не раньше, чем через шаг.
pulse_verdict() {  # $1=мин с работы $2=мин без отчёта $3=у приглашения(0/1) → пинок|молчу
    if [ "$1" -ge "${SILENCE_MAX_MIN:-30}" ] \
       || [ $(( $2 + ${WARDEN_PERIOD_MIN:-15} )) -le "${PULSE_MAX_MIN:-30}" ] \
       || [ "$3" = 1 ]; then
        printf 'молчу\n'
    else
        printf 'пинок\n'
    fi
}

# Двинулось ли состояние смены с прошлого пинка пульса. Пустой старый отпечаток
# (первый пинок эпизода, файл удалён) — двинулось: лучше лишний пинок, чем немой пульс.
# Судит равенство отпечатков, а не свежесть транскрипта: ответ смены на сам пинок
# освежает транскрипт, но отпечаток не меняет.
pulse_moved() {  # $1=старый отпечаток $2=новый → 0 двинулось, 1 нет
    [ -z "$1" ] || [ "$1" != "$2" ]
}

# Метка конца хода отстала: ответ главной новее метки дольше порога, а смена
# при этом не в ходу (в транскрипте нет новой записи дольше порога тишины: долгий
# инструмент записей не даёт, но результат его пишется). Метку пишет один
# хук на одном исходе; отказ носителя слепит blocked_idle и возвращает петлю пинков.
turn_stamp_stale() {  # $1=ответ epoch $2=метка epoch $3=сейчас epoch $4=запись транскрипта epoch → 0 отстала
    [[ "$1" =~ ^[0-9]+$ ]] || return 1
    [ "$1" -gt "${2:-0}" ] || return 1
    [ $(( $3 - ${2:-0} )) -ge $(( ${TURN_STAMP_STALE_MIN:-240} * 60 )) ] || return 1
    [[ "$4" =~ ^[0-9]+$ ]] || return 1
    [ $(( $3 - $4 )) -ge $(( ${SILENCE_MAX_MIN:-30} * 60 )) ]
}

# Повод остановки для метки. Признак лимита старше всего: лимит — факт о том,
# что смена не может работать, даже если работы и нет.
stall_reason() {  # $1=признак лимита(0/1) $2=у приглашения(0/1) [$3=отказ доступа(0/1)] → access|limit|blocked|nemota
    # Отказ доступа первым: он не кончится сам, и сказать о нём владельцу нужно
    # другими словами — нужен вход или оплата, а не ожидание сброса.
    if [ "${3:-0}" = 1 ]; then printf 'access\n'
    elif [ "$1" = 1 ]; then printf 'limit\n'
    elif [ "$2" = 1 ]; then printf 'blocked\n'
    else printf 'nemota\n'
    fi
}

# Поезд стоит, если ход висит (cron пишет «уже идёт», а событий нет дольше
# порога, внутри стадии — дольше её обычной длины) или отказ старше порога так и не сменился новым срезом (train.cut)
# или выпуском (train.day с тегом).
# Смена сама этого не видит: журналы поезда она не читает, пока не скажут.
train_stall_text() {  # $1=журнал событий $2=текстовый журнал $3=сейчас epoch $4=порог мин $5=pid хода → текст, 0 — толкать
    [ -s "$1" ] || return 1
    local last_line=""
    [ -f "$2" ] && last_line=$(grep -v '^[[:space:]]*$' "$2" | tail -1)
    python3 - "$1" "$3" "$4" "$5" "$last_line" "$2" <<'PY'
import json, sys
from datetime import datetime
path, now, limit, pid, last_line, text_log = sys.argv[1], int(sys.argv[2]), int(sys.argv[3]), sys.argv[4], sys.argv[5], sys.argv[6]
rows = []
for line in open(path, encoding="utf-8"):
    try:
        rows.append(json.loads(line))
    except ValueError:
        pass
if not rows:
    sys.exit(1)

def age_min(row):
    return (now - datetime.fromisoformat(row["ts"]).timestamp()) // 60

def name(row):
    data = row.get("data") if isinstance(row.get("data"), dict) else {}
    why = data.get("причина") or data.get("состояние") or data.get("решение")
    when = row["ts"][11:16]
    return f'{row.get("event")} {row.get("outcome")} в {when}' + (f" ({why})" if why else "")

# Отказ с запасным путём ход не останавливает: без заметок модели поезд берёт
# черновик и едет дальше (живой случай 17.12 — ложное «стоит» после выпуска).
FALLBACK_REFUSALS = {"train.notes"}

def moved_on(row):
    """Ход пошёл дальше отказа: новый срез или ход, кончившийся выпуском (тег)."""
    data = row.get("data") if isinstance(row.get("data"), dict) else {}
    return row.get("event") == "train.cut" or (row.get("event") == "train.day" and bool(data.get("тег")))

def stage_of(row):
    """Имя стадии и поля события train.stage; у прочих событий имени нет."""
    data = row.get("data") if isinstance(row.get("data"), dict) else {}
    return (data.get("стадия") if row.get("event") == "train.stage" else None), data

def open_stages():
    """Стадия без конца → (номер строки начала, начало, последняя отметка). 6г и ворота идут рядом: последней строкой бывает конец
    одной, пока идёт другая. Снятый сигналом ход концов стадий не пишет: их закрывает его итог
    (train.step с кодом выхода; у «ворота зелёные» кода нет), а убитого без итога — новый срез."""
    opened = {}
    for i, row in enumerate(rows):
        stage, data = stage_of(row)
        finished = row.get("event") == "train.step" and data.get("код") is not None
        if finished or row.get("event") == "train.cut":
            opened.clear()
        elif stage and data.get("фаза") == "начало":
            opened[stage] = (i, row, row)
        elif stage in opened and data.get("фаза") == "идёт":
            opened[stage] = (*opened[stage][:2], row)
        elif stage:
            opened.pop(stage, None)
    return opened

def stage_left(stage, start, mark):
    """(сколько минут стадии ещё можно идти, слова о ней). Назвала предел сама — судим по нему и по
    свежести её отметок. Иначе событий внутри неё нет, и молчание меряет её же обычная длина:
    полуторная наибольшая из 10 последних удачных."""
    cap = stage_of(start)[1].get("предел_с")
    if cap:
        return (min(cap / 60 - age_min(start), limit - age_min(mark)),
                f"; стадия «{stage}» идёт {age_min(start):.0f} мин, предел {cap // 60:.0f} мин, "
                f"последняя отметка {age_min(mark):.0f} мин назад")
    ends = [d["секунды"] for s, d in map(stage_of, rows)
            if s == stage and d.get("фаза") == "конец" and d.get("код") == 0 and "секунды" in d][-10:]
    usual = f"обычно до {max(ends) // 60} мин" if ends else "обычная длина неизвестна"
    return (max(limit, 1.5 * max(ends, default=0) / 60) - age_min(start),
            f"; стадия «{stage}» идёт {age_min(start):.0f} мин, {usual}")

last = rows[-1]
# Ход жив, пока хоть одна его стадия в своём сроке; вне стадий молчание меряет общий порог.
opened = open_stages()
stage_min, stage_note = max((stage_left(s, start, mark) for s, (_, start, mark) in opened.items()), default=(0, ""))
hung = age_min(last) >= limit and stage_min <= 0
refused = [i for i, r in enumerate(rows)
           if r.get("outcome") == "refused" and r.get("event") not in FALLBACK_REFUSALS]
# Проверка красных прошлого хода идёт до нового среза: начата после отказа и в своём пределе — поезд работает.
retry_min, retry_note = max((stage_left(s, start, mark) for s, (i, start, mark) in opened.items()
                             if refused and i > refused[-1] and stage_of(start)[1].get("предел_с")), default=(0, ""))
look = f"Смотри: pstree -p {pid or '<pid хода>'}; tail {text_log}; tail -3 {path}."
if "уже идёт" in last_line and hung:
    print(f"Поезд стоит {age_min(last):.0f} мин: ход висит (cron: «ход поезда уже идёт»), последнее событие — {name(last)}{stage_note}. {look} Разбери, почему ход не кончается, и верни поезд в ход.")
elif refused and not any(moved_on(r) for r in rows[refused[-1]:]) \
        and age_min(rows[refused[-1]]) >= limit and retry_min <= 0:
    row = rows[refused[-1]]
    print(f"Поезд стоит {age_min(row):.0f} мин: отказ без нового среза — {name(row)}{retry_note}. {look} Почини причину отказа, чтобы следующий заход поехал.")
else:
    sys.exit(1)
PY
}
