#!/bin/sh
# Единственная дорога харнеса к docker: доводы те же, код возврата и вывод — самого docker.
#
# Отдельная программа, а не функция: её зовут и оболочка, и python, и из-под timeout с sudo -u.
# Звать через /bin/sh — бит исполнения раскладка не обещает, из python — через docker_road.py:
#
#   /bin/sh scripts/lib/docker_road.sh [--limit <секунд>] ps -aq
#   /bin/sh scripts/lib/docker_road.sh --which          → direct | door
#   /bin/sh scripts/lib/docker_road.sh --conf           → файл, где искали ключ
#
# Дорогу выбирает HARNESS_DOCKER_ROAD в harness.conf: direct (и без ключа) — сам docker, door — дверь
# с закрытым списком действий. Доводы docker дверь не принимает, поэтому при door такой вызов отказан.
# --limit нужен двери: её процесс чужой, сигнал вызвавшего до него не дойдёт. При direct предел
# держит вызвавший, число не читается.
#
# Окружение ключ не называет: в нём лежит чужой DOCKER_ROAD копии и пути стендов. Программы — полным
# путём: PATH проб состоит из одних заглушек.
# Прямой вызов docker в новом месте не пускает scripts/check-docker-calls.py.

refuse() { echo "дорога к docker: $1 — docker не позван" >&2; exit 3; }

# Корень паспорта — правило konf_dveri_puti (config.sh), согласие держит проба. Дом берётся у владельца
# этого файла: под sudo -u и env -i переменная HOME чужая или пустая.
find_root() {
    self=$(/usr/bin/readlink -f "$0")
    root=/etc/harness
    if [ ! -d "$root" ]; then
        root=$(/usr/bin/getent passwd "$(/usr/bin/stat -c %u "$self")" | /usr/bin/cut -d: -f6)/.harness
    fi
    stand=
    [ -n "${HARNESS_DOOR_STAND_HOME:-}" ] || return 0
    project=$(/usr/bin/sed -n "s/^[[:space:]]*PROJECT_DIR=[\"']\{0,1\}\([^\"'#]*\).*/\1/p" "$root/install.conf" 2>/dev/null \
        | /usr/bin/tail -n 1)
    case "$self" in
        "${project%/}"/*) [ -z "$project" ] || return 0 ;;
    esac
    root=$HARNESS_DOOR_STAND_HOME
    stand=1
}

choose_road() {
    # Проба с заглушкой docker в PATH до двери машины не доходит: дверь пробуют на стенде.
    if [ -n "${HARNESS_PROBE_RUN:-}" ] && [ -z "$stand" ]; then road=direct; return 0; fi
    conf=$root/harness.conf
    if [ ! -e "$conf" ]; then road=direct; return 0; fi
    [ -r "$conf" ] || refuse "$conf не читается, дорога не известна"
    road=$(/usr/bin/sed -n "s/^[[:space:]]*\(export[[:space:]]\{1,\}\)\{0,1\}HARNESS_DOCKER_ROAD=//p" "$conf" \
        | /usr/bin/tail -n 1 | /usr/bin/sed "s/[[:space:]]*\(#.*\)\{0,1\}\$//; s/^\"\(.*\)\"\$/\1/; s/^'\(.*\)'\$/\1/")
    case "$road" in
        direct) ;;
        # docker не из системных каталогов — заглушка пробы, позванной без метки (env -i её снимает).
        door) [ -n "$stand" ] || case "$(command -v docker)" in
                  ""|/usr/*|/bin/*|/snap/*) ;;
                  *) road=direct ;;
              esac ;;
        "") road=direct ;;
        *) refuse "HARNESS_DOCKER_ROAD=«$road» в $conf — нужно direct или door" ;;
    esac
}

find_root
if [ "${1:-}" = --conf ]; then echo "$root/harness.conf"; exit 0; fi
choose_road
if [ "${1:-}" = --which ]; then echo "$road"; exit 0; fi
if [ "${1:-}" = --limit ]; then
    [ $# -gt 2 ] || refuse "у --limit нет числа или команды"
    shift 2
fi
[ "$road" = direct ] || refuse "HARNESS_DOCKER_ROAD=door, а место зовёт docker доводами, не действием двери"
exec docker "$@"
