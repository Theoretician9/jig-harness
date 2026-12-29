#!/usr/bin/env bash
# install-docker.sh — шаг установки: docker и docker compose для агента. Только root.
#
# Зачем: продукт запускается docker compose, а поставить docker без root агент
# не может — без этого шага владельцу остаётся root-команда руками.
# Цена: группа docker равна правам root для агента (сокет демона пускает
#   смонтировать / в контейнер); принято, пока продукт живёт на compose.
# Не лечит: docker-ce из репозитория Docker без compose-плагина — apt упрётся
#   в конфликт с containerd.io; отказ тогда называет, что поставить вместо.
#
# Идемпотентен: стоит — apt не зовётся, агент в группе — usermod не зовётся,
# живой tmux-сервер агента уже с группой — агент не перезапускается.
# Установка идёт изнутри агента — перезапуск назначается своим юнитом systemd (restart_later).
# Проверка шага — от имени агента (`docker compose version`, `docker info`) и
# по группам ЖИВОГО tmux-сервера агента: группы процесс берёт при старте, и
# `sudo -u` зеленел бы при агенте, у которого docker отвечает permission denied.
#
# Запуск: bash install-docker.sh <пользователь-агента> [файл-итога]
#   файл-итога — сюда дописываются строки для сводки установки.
# Код возврата: 0 — docker работает у агента, 1 — отказ (строка «ОТКАЗ docker»),
#   2 — не назван пользователь.
# Пробы: bash scripts/test_install_docker.sh
set -uo pipefail

AGENT_USER="${1:-}"
SUMMARY_FILE="${2:-/dev/null}"
AGENT_UNIT=harness-agent.service
# Корень /proc подменяется только пробой: группы сервера стенд пишет в свой файл.
PROC_DIR="${INSTALL_DOCKER_PROC_DIR:-/proc}"
[ -n "$AGENT_USER" ] || { echo "ОТКАЗ docker: не назван пользователь агента (bash $0 <пользователь>)" >&2; exit 2; }

# Причина отказа уходит и в итог установки: строка в прокрутке до владельца не доходит.
fail() { printf 'ОТКАЗ docker: %s\n' "$1" >&2; printf '%s\n' "$1" >> "$SUMMARY_FILE"; exit 1; }
in_docker_group() { id -nG "$AGENT_USER" | tr ' ' '\n' | grep -qx docker; }

docker_ce_hint() {
    dpkg-query -W -f='${Status}' docker-ce 2>/dev/null | grep -q 'ok installed' || return 0
    echo "  подсказка: стоит docker-ce из репозитория Docker — docker.io с ним конфликтует;" >&2
    echo "  поставьте compose-плагин: apt-get install -y docker-compose-plugin, затем повторите установку" >&2
}

# rc 0 — у живого tmux-сервера агента есть группа docker; rc 1 — нет;
# rc 2 — сервера нет вовсе.
server_has_docker_group() {
    local pid gid
    pid=$(sudo -u "$AGENT_USER" tmux display-message -p '#{pid}' 2>/dev/null) || return 2
    [ -n "$pid" ] || return 2
    gid=$(getent group docker | cut -d: -f3)
    [ -n "$gid" ] || return 1
    grep '^Groups:' "$PROC_DIR/$pid/status" 2>/dev/null | tr ' \t' '\n\n' | grep -qx "$gid"
}

# Новый tmux-сервер агента, уже с группой docker. Причина отказа — в RESTART_WHY.
# Остановка юнита убивает сервер в его cgroup; сервер вне её — только kill-server.
restart_agent() {
    systemctl stop "$AGENT_UNIT" || { RESTART_WHY="systemctl stop $AGENT_UNIT не прошёл"; return 1; }
    sudo -u "$AGENT_USER" tmux kill-server 2>/dev/null || true
    systemctl start "$AGENT_UNIT" || { RESTART_WHY="systemctl start $AGENT_UNIT не прошёл: journalctl -u $AGENT_UNIT -n 30"; return 1; }
    for _ in 1 2 3 4 5 6 7 8 9 10; do
        server_has_docker_group && return 0
        sleep 3
    done
    RESTART_WHY="агент перезапущен, а у его нового tmux-сервера группы docker нет: tmux display-message -p '#{pid}'; grep Groups /proc/<pid>/status"
    return 1
}

# ── Перезапуск, назначенный изнутри агента ──────────────────────────────────
ALERT_KEY=install-docker:agent-restart
restart_alert() {
    sudo -u "$AGENT_USER" python3 "$PROJECT_DIR/scripts/alert-task.py" "$@" \
        || echo "карточка не записана (код $?): alert-task.py $1" >&2
}
restart_refused() {
    printf 'ОТКАЗ docker: %s\n' "$1" >&2
    restart_alert --key "$ALERT_KEY" --watcher install-docker \
        --title "Агент не получил группу docker: назначенный перезапуск не удался" \
        --text "$1. После починки: sudo systemd-run /bin/bash $0 — перезапустит агента, проверит и погасит тревогу"
    exit 1
}

# Тело юнита. Установкой считается ЛЮБАЯ с живой меткой install_mark.sh: повтор (--resume) шаг docker
# пропускает по отметке и ожидания не снял бы. Минута тишины — агенту прочесть свод; за неё
# установка могла начаться снова, поэтому метка судится ещё раз прямо перед действием.
restart_when_idle() {
    local since=$SECONDS
    while :; do
        while install_running "$STATE_DIR"; do
            [ $((SECONDS - since)) -lt "$WAIT_MAX_SEC" ] \
                || restart_refused "установка идёт дольше $WAIT_MAX_SEC с, агент не перезапущен"
            sleep 10
        done
        sleep 60
        install_running "$STATE_DIR" || break
    done
    restart_agent || restart_refused "$RESTART_WHY"
    systemctl is-active --quiet "$AGENT_UNIT" || restart_refused "$AGENT_UNIT после перезапуска не active"
    sudo -u "$AGENT_USER" docker info >/dev/null 2>&1 \
        || restart_refused "после перезапуска docker info от имени $AGENT_USER не отвечает"
    restart_alert --resolve "$ALERT_KEY"
    echo "OK: агент перезапущен, active, docker ему отвечает"
}

# Юнит — вне cgroup агента, иначе stop убил бы и его. Тело — файлом в каталоге root, а не ссылкой
# на пакет: пакет правит агент, и root исполнил бы его правку. Прежнее ожидание снимается —
# второй юнит с тем же именем systemd не заведёт. rc 1 — назначить нельзя, причина в RESTART_WHY.
restart_later() {
    local unit=harness-agent-docker-group dir="${INSTALL_DOCKER_RUN_DIR:-/run}" lib STATE_DIR="" PROJECT_DIR="" name
    lib="${INSTALL_DOCKER_LIB_DIR:-$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/lib}"
    # shellcheck source=lib/config.sh
    source "$lib/config.sh"
    # shellcheck source=lib/install_mark.sh
    source "$lib/install_mark.sh"
    STATE_DIR=$(konf_iz_fajla STATE_DIR); PROJECT_DIR=$(konf_iz_fajla PROJECT_DIR)
    # Установщик без метки: юнит не узнал бы о повторе и оборвал бы его.
    install_running "$STATE_DIR" || { RESTART_WHY="метки «идёт установка» в $STATE_DIR нет"; return 1; }
    # shellcheck disable=SC2034  # уходит в файл юнита именем, ниже
    # Глушение каналов имеет свой предел в минутах; ожидание перезапуска судит WAIT_MAX_SEC.
    local INSTALL_QUIET_MAX_MIN=999999 WAIT_MAX_SEC="${INSTALL_DOCKER_WAIT_SEC:-21600}"
    systemctl stop "$unit.service" 2>/dev/null || true
    {
        echo 'set -uo pipefail'
        for name in AGENT_USER AGENT_UNIT PROC_DIR STATE_DIR PROJECT_DIR ALERT_KEY WAIT_MAX_SEC \
                    INSTALL_MARK_NAME INSTALL_QUIET_DEFAULT_MIN INSTALL_QUIET_MAX_MIN; do
            printf '%s=%q\n' "$name" "${!name}"
        done
        declare -f install_proc install_running server_has_docker_group restart_agent \
            restart_alert restart_refused restart_when_idle
        echo 'restart_when_idle'
    } > "$dir/$unit.sh" || { RESTART_WHY="не записан $dir/$unit.sh"; return 1; }
    systemd-run --quiet --collect --unit="$unit" /bin/bash "$dir/$unit.sh" \
        || { RESTART_WHY="systemd-run отказал"; return 1; }
}

# Замок apt на свежем VPS держат cloud-init и unattended-upgrades: ждём его, а не падаем.
apt-get() { command apt-get -o DPkg::Lock::Timeout=600 "$@"; }
export DEBIAN_FRONTEND=noninteractive

# Без предела журнал контейнера растёт, пока не кончится диск. Docker читает файл при старте,
# поэтому он ставится до пакета; готовый файл — чужая настройка, его не трогаем. Не трогаем и
# docker, который уже стоит: предел подействовал бы только после перезапуска, а службе с ключом
# --log-driver в команде это же поле в файле не даёт подняться.
limit_container_logs() {
    local dir="${INSTALL_DOCKER_ETC_DIR:-/etc/docker}"
    if docker --version >/dev/null 2>&1; then
        echo "  docker уже стоит — предел журналов контейнеров не ставлю: впиши log-opts max-size в $dir/daemon.json и перезапусти docker сам"
        return
    fi
    if [ -e "$dir/daemon.json" ]; then
        echo "  $dir/daemon.json уже есть — предел журналов контейнеров проверь в нём сам (log-opts max-size)"
        return
    fi
    mkdir -p "$dir" && printf '%s\n' '{"log-driver": "json-file", "log-opts": {"max-size": "20m", "max-file": "3"}}' \
        > "$dir/daemon.json" || { echo "  предел журналов контейнеров не записан в $dir/daemon.json" >&2; return; }
    echo "  + $dir/daemon.json: предел журнала контейнера 3 файла по 20 МБ — docker возьмёт его при первом старте"
}

if docker compose version >/dev/null 2>&1; then
    echo "  docker и compose уже стоят — apt пропущен"
else
    limit_container_logs
    echo "  + apt-get install -y docker.io docker-compose-v2"
    apt-get update -qq \
        || fail "apt-get update не прошёл (вывод выше)"
    if ! apt-get install -y docker.io docker-compose-v2; then
        docker_ce_hint
        fail "apt-get install docker.io docker-compose-v2 не прошёл (вывод выше)"
    fi
fi

# Копия, перешедшая на дверь, группу агента сняла: повторная установка её не возвращает.
ROAD=$(/bin/sh "${INSTALL_DOCKER_LIB_DIR:-$(dirname "$(readlink -f "$0")")/lib}/docker_road.sh" --which) \
    || fail "дорога к docker не известна (причина выше) — группу docker не меняю"
if [ "$ROAD" = door ]; then
    echo "  HARNESS_DOCKER_ROAD=door: $AGENT_USER в группу docker не вношу"
elif in_docker_group; then
    echo "  $AGENT_USER уже в группе docker"
else
    echo "  + usermod -aG docker $AGENT_USER"
    usermod -aG docker "$AGENT_USER" || fail "usermod -aG docker $AGENT_USER не прошёл"
    in_docker_group || fail "usermod прошёл, а $AGENT_USER в группе docker нет: getent group docker"
fi

echo "  + systemctl enable --now docker"
systemctl enable --now docker || fail "systemctl enable --now docker не прошёл"
systemctl is-enabled --quiet docker && systemctl is-active --quiet docker \
    || fail "служба docker не enabled+active: systemctl status docker --no-pager"
if [ "$ROAD" = door ]; then echo "  OK: docker поднят, агент ходит к нему через дверь"; exit 0; fi

sudo -u "$AGENT_USER" docker compose version >/dev/null 2>&1 \
    || fail "docker compose version от имени $AGENT_USER не отвечает"
sudo -u "$AGENT_USER" docker info >/dev/null 2>&1 \
    || fail "docker info от имени $AGENT_USER не отвечает: id -nG $AGENT_USER; systemctl status docker"
echo "  OK: docker compose version и docker info от имени $AGENT_USER отвечают"

# Живой агент получает группу только с НОВЫМ tmux-сервером. Решает сам сервер,
# а не состояние юнита: сервер, поднятый сторожем из cron, живёт и при
# неактивном юните. Остановка юнита убивает сервер в его cgroup; сервер вне
# её — только kill-server, поэтому он явно, до старта.
server_has_docker_group; rc=$?
case "$rc" in
    0) echo "  tmux-сервер агента уже с группой docker — перезапуск не нужен" ;;
    2) echo "  tmux-сервера агента нет — новый поднимется уже с группой docker" ;;
    *)
        # Установщик, запущенный из tmux агента, сидит в cgroup его юнита:
        # stop убил бы и его — без сводки и с остановленным агентом.
        if grep -q "$AGENT_UNIT" "$PROC_DIR/self/cgroup" 2>/dev/null; then
            restart_later || fail "перезапусти агента вне его tmux: sudo systemctl restart $AGENT_UNIT (установка запущена изнутри агента — перезапуск оборвал бы её саму, а назначить его нельзя: $RESTART_WHY)"
            echo "  OK: docker стоит; перезапуск агента назначен на минуту после конца установки"
            echo "docker стоит, перезапуск агента назначен: через минуту после конца установки, прервёт его работу. Не удастся — придёт карточка, подробности: journalctl -u harness-agent-docker-group" >> "$SUMMARY_FILE"
            exit 0
        fi
        echo "  + systemctl stop $AGENT_UNIT; tmux kill-server от $AGENT_USER; systemctl start $AGENT_UNIT"
        restart_agent || fail "$RESTART_WHY"
        echo "  OK: агент перезапущен, у нового tmux-сервера группа docker"
        echo "агент перезапущен, чтобы получить группу docker" >> "$SUMMARY_FILE"
        ;;
esac
