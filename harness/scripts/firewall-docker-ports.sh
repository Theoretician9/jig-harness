#!/usr/bin/env bash
# Закрыть снаружи порты, опубликованные контейнерами docker, кроме названных.
#
# СЛУЧАЙ (03.10.2026). На машине кроме нашего продукта живёт второй проект
# владельца: его postgres (5433) и redis (6380) опубликованы контейнерами на
# 0.0.0.0, redis отвечал PONG БЕЗ ПАРОЛЯ. ufw их не закрывает и закрыть НЕ
# МОЖЕТ: docker кладёт DNAT в таблицу nat, пакет идёт через FORWARD мимо INPUT,
# где стоят правила ufw. Единственное место, где такой пакет судится, — цепочка
# DOCKER-USER: docker создаёт её пустой и больше не трогает.
#
# Почему не список запрещённых. Четыре правила «--dport N -j DROP» закрывают
# четыре порта и молчат о пятом: любой новый контейнер со строкой `ports:`
# снова торчит в интернет. Поэтому названо РАЗРЕШЁННОЕ (ключ
# DOCKER_PORTS_ALLOWED в harness.conf — данные; элемент «порт», «порт/tcp»,
# «порт/udp» или то же с адресом контейнера впереди), а остальное закрыто.
#
# Правило «обратные пакеты» стоит ПЕРВЫМ, и это не украшение: без него глухой
# DROP на входящем интерфейсе рубит ОТВЕТЫ на исходящие соединения контейнеров
# — они приходят с того же eth0 и идут тем же FORWARD. Контейнеры остались бы
# без интернета, а причина выглядела бы как поломка сети.
#
# Запуск:
#   firewall-docker-ports.sh              # поставить правила (нужен root)
#   firewall-docker-ports.sh --показать   # напечатать правила, ничего не менять
#   firewall-docker-ports.sh --проверить  # стоят ли правила: rc=0 да, rc=1 нет
#   firewall-docker-ports.sh --закрепить   # юнит, который ставит их при старте
#   firewall-docker-ports.sh --selftest   # пробы на подставных данных
set -euo pipefail

SAM="$(readlink -f "${BASH_SOURCE[0]}")"
ZDES="$(dirname "$SAM")"
# shellcheck source=/dev/null
source "$ZDES/lib/config.sh"

CEPOCHKA="DOCKER-USER"

# Правила ядра читает и пишет только root. Демон осмотра бежит от агента, и
# без этой строки он получал бы «iptables: command not found» (бинарник лежит
# в /usr/sbin, которого нет в PATH обычного пользователя) и объявлял бы запор
# неизвестным КАЖДОЕ утро — а краснящий зря сторож отключают.
POD_ROOT=""
[ "$(id -u)" = "0" ] || POD_ROOT="sudo -n"

# Право спрашивается первым: отказ самой команде sudo шлёт тревогой хозяину машины.
est_pravo() {  # $@ = команда
    [ -z "$POD_ROOT" ] || $POD_ROOT -l "$@" >/dev/null 2>&1
}

# Внешний интерфейс берётся у ядра, а не вшивается: на чужой машине он не eth0
# (гейт check-host-independence.py). Переменная окружения — только для проб.
vneshnij_interfejs() {
    [ -n "${FIREWALL_IFACE:-}" ] && { printf '%s' "$FIREWALL_IFACE"; return 0; }
    ip -o route show default 2>/dev/null | awk '{print $5; exit}'
}

# Адрес одного контейнера → «4 10.9.0.5/32» или «6 fd00::5/128» в записи ядра. Сеть, имя,
# адрес с зоной, 0.0.0.0/[::] и [::ffff:…] (ядро печатает его иначе) — отказ. Адрес шестой версии — только в скобках.
container_address() {  # $1 = адрес, как он стоит перед «:порт»
    python3 -c '
import ipaddress, sys
raw = sys.argv[1]
bracketed = raw[:1] + raw[-1:] == "[]"
ip = ipaddress.ip_address(raw[1:-1] if bracketed else raw)
if (ip.version == 6) != bracketed or "%" in raw or ip.is_unspecified or ip.version == 6 and ip.ipv4_mapped:
    sys.exit(1)
print(ip.version, f"{ip}/{ip.max_prefixlen}")' "$1" 2>/dev/null
}

# Печатает правила цепочки по порядку: хвост команды после «-A DOCKER-USER».
# Чистая функция — её и судит самотест; постановка отделена от решения.
# Элемент списка: «порт» (tcp), «порт/tcp», «порт/udp» или то же с адресом
# контейнера: «10.9.0.5:443», «[fd00::5]:443/udp». Всё остальное —
# отказ ДО постановки, со словами о том, какой элемент не разобран.
#
# Зачем адрес. Цепочка видит пакет ПОСЛЕ DNAT: порт в правиле — порт контейнера, а не
# хоста. «443» без адреса открывает и чужой контейнер с внутренним 443, на каком бы порту
# хоста он ни был опубликован. Правило с адресом живёт только в своей семье; порядок
# «-d … -i …» — тот, каким его печатает ядро.
pravila() {  # $1 = интерфейс, $2 = разрешённые порты через запятую, $3 = семья адресов (4|6)
    local iface="$1" spisok="${2:-}" family="${3:-4}" port proto elem address match
    [ -n "$iface" ] || { echo "не определён внешний интерфейс — закрывать нечего" >&2; return 1; }
    printf -- '-i %s -m conntrack --ctstate RELATED,ESTABLISHED -j RETURN\n' "$iface"
    # Разбор через read, а не «for ... in $(…)»: значение с пробелом рвётся молча.
    while IFS= read -r elem; do
        [ -n "$elem" ] || continue
        port="${elem##*:}"; proto=tcp; address=""; match=""
        if [ "$port" != "$elem" ]; then
            address=$(container_address "${elem%:*}") || {
                echo "DOCKER_PORTS_ALLOWED: «$elem» — адрес контейнера не разобран" >&2; return 1; }
            match="-d ${address#* } "
        fi
        [ "${port%%/*}" = "$port" ] || proto="${port#*/}"
        port="${port%%/*}"
        case "$proto" in tcp|udp) ;; *)
            echo "DOCKER_PORTS_ALLOWED: «$elem» — протокол должен быть tcp или udp" >&2; return 1 ;;
        esac
        # Ведущий ноль iptables читает восьмеричным: «0443» открыл бы порт 291.
        if ! [[ "$port" =~ ^[1-9][0-9]{0,4}$ ]] || [ "$port" -gt 65535 ]; then
            echo "DOCKER_PORTS_ALLOWED: «$elem» — порт должен быть числом 1..65535" >&2; return 1
        fi
        [ -z "$address" ] || [ "${address%% *}" = "$family" ] || continue
        printf -- '%s-i %s -p %s --dport %s -j RETURN\n' "$match" "$iface" "$proto" "$port"
    done < <(printf '%s\n' "$spisok" | tr ',' '\n' | tr -d ' ')
    printf -- '-i %s -j DROP\n' "$iface"
    printf -- '-j RETURN\n'
}

# Текст юнита — функцией: его судит самотест.
#
# Юнит идёт ДО docker: тот при старте сразу поднимает контейнеры с политикой перезапуска, и
# запор, вставший после него, оставлял бы порты открытыми на это время. Готовую цепочку
# DOCKER-USER docker не чистит, а только подключает.
#
# Упавший запор docker не держит: сайт важнее, а порты открыты до удачного повтора через 5 с.
# Повтор нужен старту машины — без маршрута наружу интерфейс не определить. Срок обязателен:
# у oneshot его нет вовсе, и зависший запор не пустил бы docker никогда.
unit_text() {
    cat <<UNIT_KONEC
[Unit]
Description=Закрыть снаружи порты контейнеров docker (цепочка DOCKER-USER)
After=network-online.target
Wants=network-online.target
Before=docker.service
PartOf=docker.service

[Service]
Type=oneshot
RemainAfterExit=yes
TimeoutStartSec=60
Restart=on-failure
RestartSec=5
ExecStart=$SAM

[Install]
WantedBy=multi-user.target docker.service
UNIT_KONEC
}

# iptables -S сам дописывает «-m tcp»/«-m udp» перед --dport; намеченный текст
# его не содержит, и без сглаживания сверка краснела бы на любом разрешении.
snyat_modul_protokola() { sed -E 's/ -m (tcp|udp) / /'; }

# Правила цепочки, как они стоят, тем же текстом, что намеченные. Не прочитал — rc≠0 и слова отказа.
standing_rules() {  # $1 = iptables|ip6tables
    local out
    # shellcheck disable=SC2086
    out="$($POD_ROOT "$1" -S "$CEPOCHKA" 2>&1)" || { printf '%s' "$out"; return 1; }
    sed "/^-N /d;s|^-A $CEPOCHKA ||" <<< "$out" | snyat_modul_protokola
}

# Цепочка семьи $1 заменяется правилами $2 одной операцией ядра: строка «:ЦЕПОЧКА» при --noflush
# создаёт или чистит только её. Отвергнутый список не меняет ничего.
load_chain() {  # $1 = iptables|ip6tables, $2 = правила
    # shellcheck disable=SC2086
    printf '*filter\n:%s - [0:0]\n%s\nCOMMIT\n' "$CEPOCHKA" "$(sed "s|^|-A $CEPOCHKA |" <<< "$2")" \
        | $POD_ROOT "$1-restore" --noflush
}

# Постановка в одну семью адресов. Те же правила не переставляются: юнит при отказе одной семьи
# повторяет постановку каждые 5 с. Список отвергнут — остаются прежние правила; нет и их
# (запрета в цепочке нет) — ставится закрытый минимум.
postavit_semju() {  # $1 = iptables|ip6tables, $2 = правила, $3 = закрытый минимум
    local standing=""
    ! est_pravo "$1" -S "$CEPOCHKA" || standing="$(standing_rules "$1")" || standing=""
    [ "$standing" != "$2" ] || return 0
    load_chain "$1" "$2" && return 0
    if grep -q -- '-j DROP$' <<< "$standing"; then echo "$1: список не встал — остаются прежние правила" >&2
    else echo "$1: список не встал — ставлю закрытый минимум" >&2; load_chain "$1" "$3" || true; fi
    return 1
}

# ── самотест: правила судятся текстом, железо не трогается ─────────────────
if [ "${1:-}" = "--selftest" ]; then
    ok=1
    proba() {  # $1 = имя, $2 = ждём, $3 = вышло
        if [ "$2" = "$3" ]; then printf '  ок    %s\n' "$1"
        else printf '  ПЛОХО %s: ждали «%s», вышло «%s»\n' "$1" "$2" "$3"; ok=0; fi
    }

    P=$(pravila "proba0" "8080, 9000")
    proba "обратные пакеты судятся ПЕРВЫМ правилом" "да" \
          "$(printf '%s\n' "$P" | head -1 | grep -q 'ESTABLISHED -j RETURN' && echo да || echo нет)"
    proba "разрешённых портов столько, сколько названо" "2" \
          "$(printf '%s\n' "$P" | grep -c -- '--dport')"
    # Пробел ПЕРЕД портом в списке — обычная человеческая запись. Судится
    # точным текстом правила: иначе проба зеленеет от пробела перед «-j».
    proba "пробел в списке портов обрезан" "1" \
          "$(printf '%s\n' "$P" | grep -c -- '--dport 9000 -j RETURN' || true)"
    # БОЛЬНОЙ: разрешение обязано стоять ВЫШЕ запрета, иначе оно мертво.
    proba "БОЛЬНОЙ: разрешение выше запрета" "да" \
          "$( [ "$(printf '%s\n' "$P" | grep -n -- '--dport 8080' | cut -d: -f1)" \
               -lt "$(printf '%s\n' "$P" | grep -n -- '-j DROP' | cut -d: -f1)" ] && echo да || echo нет)"

    PUSTO=$(pravila "proba0" "")
    # БОЛЬНОЙ: пустой список — закрыто ВСЁ, а не открыто всё. Умолчание
    # «ничего не разрешено» — единственное безопасное.
    proba "БОЛЬНОЙ: пустой список разрешённых — запрет остаётся" "1" \
          "$(printf '%s\n' "$PUSTO" | grep -c -- '-j DROP')"
    proba "БОЛЬНОЙ: пустой список — ни одного разрешённого порта" "0" \
          "$(printf '%s\n' "$PUSTO" | grep -c -- '--dport' || true)"
    # БОЛЬНОЙ: запрет привязан к ВХОДЯЩЕМУ интерфейсу. Глухой «-j DROP» без
    # «-i» убил бы и разговор контейнеров между собой.
    proba "БОЛЬНОЙ: запрет только на внешнем интерфейсе" "да" \
          "$(printf '%s\n' "$PUSTO" | grep -- '-j DROP' | grep -q '^-i proba0 ' && echo да || echo нет)"
    # БОЛЬНОЙ: нет интерфейса — отказ СЛОВОМ, а не пустые правила. Пустой
    # вывод был бы принят постановкой за «закрывать нечего».
    PRICHINA=$(pravila "" "80" 2>&1 >/dev/null || true)
    proba "БОЛЬНОЙ: нет интерфейса — отказ назван словом" "да" \
          "$(printf '%s' "$PRICHINA" | grep -q 'не определён внешний интерфейс' && echo да || echo нет)"

    # udp: разбор протокола. Без суффикса — tcp, как было.
    PU=$(pravila "proba0" "8080,15637/udp,9000/tcp")
    proba "udp: порт с /udp ставится как -p udp" "1" \
          "$(printf '%s\n' "$PU" | grep -c -- '-p udp --dport 15637 -j RETURN' || true)"
    proba "udp: порт без суффикса остаётся tcp" "1" \
          "$(printf '%s\n' "$PU" | grep -c -- '-p tcp --dport 8080 -j RETURN' || true)"
    proba "udp: /tcp равен умолчанию" "1" \
          "$(printf '%s\n' "$PU" | grep -c -- '-p tcp --dport 9000 -j RETURN' || true)"
    proba "udp: в правиле не осталось «/»" "0" \
          "$(printf '%s\n' "$PU" | grep -c -- '/' || true)"
    # БОЛЬНОЙ: мусор отвергается ДО постановки, молча не принимается.
    for MUSOR in "15637/sctp" "abc" "70000/udp" "0" "80/" "0443" "99999999999999999999"; do
        proba "БОЛЬНОЙ: мусор «$MUSOR» — отказ" "отказ" \
              "$(pravila proba0 "$MUSOR" >/dev/null 2>&1 && echo принято || echo отказ)"
    done
    proba "БОЛЬНОЙ: отказ назван словом" "да" \
          "$( { pravila proba0 "15637/sctp" 2>&1 >/dev/null || true; } | grep -q 'tcp или udp' && echo да || echo нет)"
    # Без адреса правила обязаны остаться прежними — буква в букву, в обеих семьях.
    proba "адрес: список без адресов даёт прежние правила" \
          "$(printf -- '-i proba0 %s\n' '-m conntrack --ctstate RELATED,ESTABLISHED -j RETURN' \
             '-p tcp --dport 8080 -j RETURN' '-p udp --dport 15637 -j RETURN' '-p tcp --dport 9000 -j RETURN' '-j DROP'
             echo '-j RETURN')" \
          "$( [ "$PU" = "$(pravila proba0 "8080,15637/udp,9000/tcp" 6)" ] && printf '%s' "$PU" || echo 'семьи разошлись')"
    ADDRESSED="10.9.0.5:443, [fd00:0::5]:443/udp"
    # БОЛЬНОЙ: порт в правиле — порт контейнера, и без адреса он открыт у каждого контейнера.
    proba "БОЛЬНОЙ: адрес: правило v4 — только этому контейнеру" "-d 10.9.0.5/32 -i proba0 -p tcp --dport 443 -j RETURN" \
          "$(pravila proba0 "$ADDRESSED" 4 2>/dev/null | grep -- --dport)"
    proba "БОЛЬНОЙ: адрес: правило v6 — только в своей семье, запись адреса — как у ядра" "-d fd00::5/128 -i proba0 -p udp --dport 443 -j RETURN" \
          "$(pravila proba0 "$ADDRESSED" 6 2>/dev/null | grep -- --dport)"
    for MUSOR in "10.9.0.0/24:443" "web:443" "10.9.0.5:" ":443" "10.9.0.5" "fd00::5:443" "[fd00::5]" \
                 "[10.9.0.5]:443" "10.9.0.5:443/sctp" "10.9.0.999:443" "[fe80::1%eth0]:443" "0.0.0.0:443" "[::]:443" "[::ffff:10.9.0.5]:443"; do
        proba "БОЛЬНОЙ: адрес: мусор «$MUSOR» — отказ в обеих семьях" "отказ отказ" \
              "$(pravila proba0 "$MUSOR" 4 >/dev/null 2>&1 && echo принято || echo отказ) $(pravila proba0 "$MUSOR" 6 >/dev/null 2>&1 && echo принято || echo отказ)"
    done
    # Юнит: запор встаёт до docker, упавший — повторяется и docker не держит.
    UNIT_DIR=$(mktemp -d); unit_text > "$UNIT_DIR/harness-firewall.service"
    for LINE in "Before=docker.service" "WantedBy=multi-user.target docker.service" "PartOf=docker.service" \
                "Restart=on-failure" "TimeoutStartSec=60"; do
        proba "БОЛЬНОЙ: юнит: строка «$LINE»" "1" "$(grep -cxF "$LINE" "$UNIT_DIR/harness-firewall.service" || true)"
    done
    proba "БОЛЬНОЙ: юнит: упавший запор не гасит docker и сам его не ждёт" "0" \
          "$(grep -cE '^(Requires|RequiredBy|BindsTo|After=docker\.service)' "$UNIT_DIR/harness-firewall.service" || true)"
    # Цикл ищет сам systemd на подставном docker.service: файлы во временном каталоге, машина не тронута.
    if command -v systemd-analyze >/dev/null; then
        printf '[Unit]\nAfter=network-online.target\nWants=network-online.target\n[Service]\nExecStart=/bin/true\n' > "$UNIT_DIR/docker.service"
        mkdir "$UNIT_DIR/docker.service.wants"; ln -s ../harness-firewall.service "$UNIT_DIR/docker.service.wants/"
        cycles() { SYSTEMD_UNIT_PATH="$UNIT_DIR:" systemd-analyze verify "$UNIT_DIR/docker.service" 2>&1 | grep -c 'ordering cycle' || true; }
        proba "юнит: цикла порядка с docker нет" "0" "$(cycles)"
        sed -i 's/^Before=docker.service$/&\nAfter=docker.service/' "$UNIT_DIR/harness-firewall.service"
        proba "юнит: проверка цикла жива — нарочный цикл найден" "да" "$([ "$(cycles)" -gt 0 ] && echo да || echo нет)"
    else
        echo "  пропуск юнит: systemd-analyze нет — цикл порядка не проверен"
    fi
    rm -r "$UNIT_DIR"
    # БОЛЬНОЙ: то, что iptables -S напечатает для udp, сверка обязана признать своим.
    proba "БОЛЬНОЙ: вывод iptables -S с «-m udp» равен намеченному" "$(printf '%s\n' "$PU" | grep 15637)" \
          "$(echo '-i proba0 -p udp -m udp --dport 15637 -j RETURN' | snyat_modul_protokola)"
    # БОЛЬНОЙ: без права sudo сама команда не зовётся ни сверкой, ни постановкой.
    DVOR=$(mktemp -d); trap 'rm -rf "$DVOR"' EXIT
    printf '#!/bin/sh\necho 1000\n' > "$DVOR/id"
    printf '#!/bin/sh\nprintf "%%s\\n" "$*" >> "%s/calls"\nexit 1\n' "$DVOR" > "$DVOR/sudo"
    chmod +x "$DVOR/id" "$DVOR/sudo"
    for DOVOD in --проверить ""; do
        : > "$DVOR/calls"; KOD=0
        SLOVA=$(PATH="$DVOR:$PATH" FIREWALL_IFACE=proba0 bash "$SAM" $DOVOD 2>&1) || KOD=$?
        proba "БОЛЬНОЙ: нет права sudo (${DOVOD:-постановка}) — спрошено право, команда не звана" "1 0" \
              "$(grep -c '^-n -l ' "$DVOR/calls" || true) $(grep -vc '^-n -l ' "$DVOR/calls" || true)"
        proba "нет права (${DOVOD:-постановка}) — код и слова" "$([ -n "$DOVOD" ] && echo '77 не проверено' || echo '1 нет права sudo')" \
              "$KOD $(grep -o 'не проверено\|нет права sudo' <<< "$SLOVA" | head -1)"
    done
    # БОЛЬНОЙ: юнит ставит запор от root — вопрос о праве не смеет его остановить.
    printf '#!/bin/sh\necho 0\n' > "$DVOR/id"
    printf '#!/bin/sh\n{ printf "%%s\\n" "$*"; [ "$1" != --noflush ] || cat; } >> "%s/calls"\n' "$DVOR" \
        | tee "$DVOR/iptables" "$DVOR/ip6tables" "$DVOR/iptables-restore" > "$DVOR/ip6tables-restore"
    chmod +x "$DVOR"/ip*; : > "$DVOR/calls"; KOD=0
    PATH="$DVOR:$PATH" FIREWALL_IFACE=proba0 bash "$SAM" >/dev/null 2>&1 || KOD=$?
    proba "БОЛЬНОЙ: от root запор встаёт в обеих семьях, sudo не зван" "0 2 0" \
          "$KOD $(grep -c -- '-j DROP' "$DVOR/calls" || true) $(grep -c '^-n ' "$DVOR/calls" || true)"
    # Полный ход от «root» на подставных iptables с памятью: цепочка каждой семьи — свой файл.
    # Семья из BROKEN отказывает всегда, как ip6tables на машине без шестой версии.
    printf '#!/bin/sh\necho 0\n' > "$DVOR/id"
    cat > "$DVOR/iptables" <<'FAKE_KONEC'
#!/usr/bin/env bash
me=$(basename "$0"); chain="$STATE_DIR/$me"
[ "${me%-restore}" != "$BROKEN" ] || exit 3
case "$1" in
    -N) [ ! -f "$chain" ] || exit 1; : > "$chain" ;;
    -F) : > "$chain"; echo "$me" >> "$STATE_DIR/flushes" ;;
    -A) echo "$*" >> "$chain" ;;
    -S) [ -f "$chain" ] || exit 1; echo "-N $2"; cat "$chain" ;;
    --noflush)
        rules=$(cat); chain="${chain%-restore}"
        [[ "$rules" != *"${REJECT:-нет}"* ]] || exit 1
        [[ "$rules" == "*filter"*":DOCKER-USER - [0:0]"*"COMMIT" ]] || exit 2
        sed -n '/^-A /p' <<< "$rules" > "$chain.new"; mv "$chain.new" "$chain"; echo "${me%-restore}" >> "$STATE_DIR/flushes" ;;
esac
[ ! -f "$chain" ] || grep -q -- '-j DROP' "$chain" || echo "$me $1" >> "$STATE_DIR/open"
FAKE_KONEC
    for NAME in ip6tables iptables-restore ip6tables-restore; do cp "$DVOR/iptables" "$DVOR/$NAME"; done
    chmod +x "$DVOR"/ip*
    full_run() {  # $1 = сломанная семья, $2 = каталог состояния, $3 = список → код
        mkdir -p "$DVOR/$2"; local rc=0
        PATH="$DVOR:$PATH" BROKEN="$1" STATE_DIR="$DVOR/$2" FIREWALL_IFACE=proba0 DOCKER_PORTS_ALLOWED="$3" \
            bash "$SAM" >/dev/null 2>&1 || rc=$?
        printf '%s' "$rc"
    }
    flushes() { grep -cx "$2" "$DVOR/$1/flushes" 2>/dev/null || true; }
    KODY="$(full_run ip6tables v4 8080) $(full_run ip6tables v4 8080)"
    proba "БОЛЬНОЙ: повтор при отказе ip6tables не чистит стоящую цепочку v4" "1 1; чисток 1; запрет 1" \
          "$KODY; чисток $(flushes v4 iptables); запрет $(grep -c -- '-j DROP' "$DVOR/v4/iptables")"
    full_run ip6tables v4 9000 >/dev/null
    proba "сменённый список ставится заново" "чисток 2; порт 9000 1; порт 8080 0" \
          "чисток $(flushes v4 iptables); порт 9000 $(grep -c 'dport 9000' "$DVOR/v4/iptables"); порт 8080 $(grep -c 'dport 8080' "$DVOR/v4/iptables" || true)"
    proba "БОЛЬНОЙ: смена списка — цепочка ни на миг не стоит без запрета" "нет" \
          "$([ -f "$DVOR/v4/open" ] && echo да || echo нет)"
    KODY="$(REJECT="dport 7000" full_run ip6tables v4 7000)"
    proba "БОЛЬНОЙ: ядро отвергло новый список — отказ, прежние правила стоят" "1; порт 9000 1; запрет 1" \
          "$KODY; порт 9000 $(grep -c 'dport 9000' "$DVOR/v4/iptables" || true); запрет $(grep -c -- '-j DROP' "$DVOR/v4/iptables" || true)"
    KODY="$(REJECT="dport 7000" full_run ip6tables fresh 7000)"
    proba "БОЛЬНОЙ: ядро отвергло список на пустой машине — отказ, стоит закрытый минимум" "1; запрет 1" \
          "$KODY; запрет $(grep -c -- '-j DROP' "$DVOR/fresh/iptables" 2>/dev/null || true)"
    KODY="$(full_run iptables v6 8080)"
    proba "БОЛЬНОЙ: отказ iptables не отменяет постановку v6" "1; запрет 1" \
          "$KODY; запрет $(grep -c -- '-j DROP' "$DVOR/v6/ip6tables" 2>/dev/null || true)"

    [ "$ok" = 1 ] && { echo "самотест: всё зелено"; exit 0; }
    echo "самотест: есть красное"; exit 1
fi

konf_zagruzit DOCKER_PORTS_ALLOWED
# Умолчание ставится ПОСЛЕ загрузчика: поставленное выше, оно для него
# неотличимо от значения из файла, и ключ в конфиге становится мёртвым
# ([[default-above-loader-kills-setting]]).
RAZRESHENO="${DOCKER_PORTS_ALLOWED:-}"
IFACE="$(vneshnij_interfejs)"

declare -A RULES
RULES[iptables]="$(pravila "$IFACE" "$RAZRESHENO" 4)"
RULES[ip6tables]="$(pravila "$IFACE" "$RAZRESHENO" 6)"

# Разрешение без адреса законно, но шире, чем кажется. Слова — человеку, что смотрит или ставит
# правила; сверку читает демон, ей они лишние.
warn_without_address() {
    local ports
    ports=$(tr ',' '\n' <<< "${RAZRESHENO// /}" | sed '/:/d;/^$/d' | paste -sd' ')
    [ -z "$ports" ] || echo "порт без адреса открыт у любого контейнера: $ports (точнее — «адрес:порт»)" >&2
}

if [ "${1:-}" = "--показать" ]; then
    printf 'интерфейс: %s\nразрешено: %s\n\n' "$IFACE" "${RAZRESHENO:-—}"
    for semja in iptables ip6tables; do sed "s|^|$semja -A $CEPOCHKA |" <<< "${RULES[$semja]}"; done
    warn_without_address
    exit 0
fi

# Сверка «правила стоят»: спрашивается МАШИНА, а не журнал установки, и обе
# семьи адресов — у контейнеров публикуются и [::]-слушатели.
if [ "${1:-}" = "--проверить" ]; then
    bedy=0
    for semja in iptables ip6tables; do
        if ! est_pravo "$semja" -S "$CEPOCHKA"; then
            printf '%s: не проверено — нет права sudo читать правила (%s -S %s); это НЕ «правил нет»\n' \
                   "$semja" "$semja" "$CEPOCHKA"
            exit 77
        fi
        # «Не прочитал» и «правил нет» — РАЗНЫЕ ответы. Без root iptables
        # отказывает, пустой вывод выглядел бы как «цепочка пуста», и сторож
        # поднял бы тревогу о дыре, которой нет ([[command-failure-read-as-empty]]).
        if ! stoit="$(standing_rules "$semja")"; then
            printf '%s: не смог прочитать правила (%s) — это НЕ «правил нет»\n' \
                   "$semja" "$(printf '%s' "$stoit" | head -1)"
            exit 77
        fi
        if [ "$stoit" != "${RULES[$semja]}" ]; then
            printf '%s: правила не совпадают с намеченными\n' "$semja"
            bedy=1
        fi
    done
    [ "$bedy" = 0 ] && echo "правила стоят в обеих семьях адресов"
    exit "$bedy"
fi

# Закрепление. Правило живёт в памяти ядра и исчезает при перезагрузке вместе
# со всей таблицей. Поэтому носитель — юнит: PartOf=docker.service возвращает
# правила и после перезапуска самого docker, не только машины.
#
# Путь берётся у САМОГО файла (readlink -f), а не из паспорта: юнит с чужим
# путём systemd принимает молча и падает лишь при старте.
if [ "${1:-}" = "--закрепить" ]; then
    UNIT=/etc/systemd/system/harness-firewall.service
    VREMENNYJ=$(mktemp); trap 'rm -f "$VREMENNYJ"' EXIT
    unit_text > "$VREMENNYJ"
    if [ -f "$UNIT" ] && cmp -s "$VREMENNYJ" "$UNIT"; then
        echo "юнит уже стоит и совпадает: $UNIT"
    else
        sudo install -m 644 "$VREMENNYJ" "$UNIT"
        sudo systemctl daemon-reload
        echo "юнит поставлен: $UNIT"
    fi
    sudo systemctl enable harness-firewall.service >/dev/null
    # «Включён» спрашивается у systemd, а не у кода возврата install: строку в
    # неверной секции systemd принимает молча ([[a-setting-ignored-in-silence]]).
    printf 'systemd говорит: %s\n' "$(systemctl is-enabled harness-firewall.service)"
    exit 0
fi

# ── постановка ─────────────────────────────────────────────────────────────
# Цепочка принадлежит нам целиком: docker её создаёт и больше в неё не пишет,
# поэтому замена всей цепочки — не потеря чужого.
MINIMUM="$(pravila "$IFACE" "")"
# Отказ одной семьи не отменяет другую: на машине без шестой версии ip6tables отказывает всегда.
STATUS=0
for semja in iptables ip6tables; do
    est_pravo "$semja-restore" --noflush || { echo "$semja: нет права sudo менять правила — ничего не поставлено" >&2; exit 1; }
done
for semja in iptables ip6tables; do
    postavit_semju "$semja" "${RULES[$semja]}" "$MINIMUM" || STATUS=1
done
[ "$STATUS" = 0 ] || exit 1

warn_without_address
printf 'закрыто снаружи всё, кроме: %s (интерфейс %s)\n' "${RAZRESHENO:-ничего}" "$IFACE"
