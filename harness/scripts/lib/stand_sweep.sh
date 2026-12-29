#!/bin/bash
# Уборка процессов стендов проб. Подключается через source, побочных эффектов нет.
# Ожидается: у каждого стенда есть файл $T/owner с pid прогона, а в окружении
# процессов стенда — значение с путём стенда (PATH, PROBA_STAND и т.п.).

# Процессы стенда находятся по окружению: командная строка диспетчера метки не несёт.
sweep_stand() {  # $@ = каталоги стендов со слешем; печатает число убитых
    local f pid n=0 k pat=()
    [ $# -gt 0 ] || { echo 0; return; }
    for f in "$@"; do pat+=(-e "=$f"); done
    # Диспетчер живёт, пока проход до него не дошёл, и порождает потомков уже после
    # снимка /proc: проходы повторяются, пока очередной не убьёт никого.
    while :; do
        k=0
        for f in /proc/[0-9]*/environ; do
            pid="${f#/proc/}"; pid="${pid%/environ}"
            [ "$pid" = "$$" ] && continue
            grep -qaF "${pat[@]}" "$f" 2>/dev/null && kill -KILL "$pid" 2>/dev/null && k=$((k+1))
        done
        n=$((n + k)); [ "$k" -gt 0 ] || break
    done
    echo "$n"
}

# Стенды прогонов, убитых KILL-ом (ловушка не сработала). Живой хозяин — это
# параллельный прогон той же пробы: его стенд не трогаем. Каталог без owner —
# не стенд с хозяином (чужая проба под общим префиксом ворот): не трогаем.
sweep_dead_stands() {  # $1 = префикс каталогов, например /tmp/proba-pane-lock-
    local d owner left dead=()
    for d in "$1"*/; do
        [ -f "$d/owner" ] || continue
        owner=$(cat "$d/owner" 2>/dev/null)
        [ -n "$owner" ] && kill -0 "$owner" 2>/dev/null && continue
        dead+=("$d")
    done
    [ ${#dead[@]} -gt 0 ] || return 0
    left=$(sweep_stand "${dead[@]}")
    if [ "$left" -gt 0 ]; then
        echo "убрано процессов от прерванных прогонов: $left"
    fi
}

# Метка хозяина каталога прогона ворот. Время запуска отличает его от процесса, которому достался тот
# же pid; пространство pid — от ворот в контейнере с общим /tmp: их процессов отсюда не видно.
mark_run_owner() {  # $1 = каталог прогона; хозяин — сами ворота ($$), а не подоболочка
    local stat
    stat=$(cat "/proc/$$/stat")
    # shellcheck disable=SC2086  # поля stat через пробел; счёт — после имени процесса в скобках
    set -- "$1" ${stat##*) }
    echo "$$ ${21} $(readlink "/proc/$$/ns/pid")" > "$1/.gates-owner"
}

# Каталоги ворот, убитых KILL-ом. Судит и удаляет tmp-sweep.py: хозяин мёртв, никто не держит.
sweep_dead_runs() {  # $1 = где лежат каталоги прогонов
    compgen -G "$1/harness-run-*/.gates-owner" > /dev/null || return 0
    TMPDIR="$1" python3 "$(dirname "${BASH_SOURCE[0]}")/../tmp-sweep.py" --мёртвые-прогоны
}
