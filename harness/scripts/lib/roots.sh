# shellcheck shell=bash
# Два корня харнеса: где лежит код и где данные проекта. Зачем их два и что где лежит — roots.py;
# здесь та же пара для bash, сверяет их scripts/test_roots.py.
#
#   code_root               корень кода: scripts/, harness/, UNIFIED/
#   project_root [старый]   корень данных; довод — прежний корень, который файл считает сам

code_root() {
    (cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/../.." && pwd -P)
}

_own_worktree() { # $1 каталог, $2 проект
    [ -f "$1/.git" ] && [[ "$(<"$1/.git")" == "gitdir: $2/.git/worktrees/"* ]]
}

# Дерево со своими данными, из которого позвали сценарий: рабочая папка git или снимок индекса.
_called_tree() { # $1 проект; код 1 — главное дерево
    local called folder named="${HARNESS_CALLED_TREE:-}" snapshot="${HARNESS_INDEX_SNAPSHOT:-}"
    called="$(realpath -sm -- "$0")"
    folder="$(dirname "$called")"
    while [ "$folder" != / ] && [ "$folder" != "$1" ]; do      # выше проекта его данных нет
        if [ "$folder" = "$snapshot" ] || [ -f "$folder/.git" ]; then
            [ "$folder" = "$snapshot" ] || _own_worktree "$folder" "$1" || return 1
            printf '%s\n' "$folder"
            return 0
        fi
        folder="$(dirname "$folder")"
    done
    [[ "$called" != "$1/"* || "$called" == "$1/.harness/"* ]] || return 1
    # Код самого дерева не спрашивается, почему — roots.py.
    [ -n "$named" ] && { [ "$named" = "$snapshot" ] || _own_worktree "$named" "$1"; } || return 1
    printf '%s\n' "$named"
}

project_root() {
    local code="${1:-}" versions harness_dir project
    [ -n "$code" ] || code="$(code_root)"
    versions="$(dirname "$code")"
    harness_dir="$(dirname "$versions")"
    if [ "${versions##*/}" != versions ] || [ "${harness_dir##*/}" != .harness ] \
            || [ ! -e "$harness_dir/current" ]; then
        printf '%s\n' "$code"
        return 0
    fi
    project="$(dirname "$harness_dir")"
    _called_tree "$project" || printf '%s\n' "$project"
}

# Соседей зовут по настоящему пути: дерево им передаёт окружение, как и в roots.py.
if [[ "$(code_root)" == */.harness/versions/* ]]; then
    HARNESS_CALLED_TREE="$(project_root)"
    export HARNESS_CALLED_TREE
fi
