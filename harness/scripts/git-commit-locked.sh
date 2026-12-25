#!/usr/bin/env bash
# Коммит помощника под замком и со сверкой сообщения.
#
# Зачем. `git commit -F` пишет текст в общий <git-dir>/COMMIT_EDITMSG, гонит хук
# commit-msg и ПЕРЕЧИТЫВАЕТ файл. При личном индексе (GIT_INDEX_FILE) и при
# `-- <пути>` index.lock у каждого коммитера свой, и сосед переписывает файл в чужом
# окне: сообщение уходит не тому коммиту (гонка общего файла сообщения, 11.2026).
# Здесь коммиты одного дерева идут по одному, а после коммита видно, то ли сообщение легло в
# историю, что подали.
#
# Вызов (из каталога репозитория или его подкаталога):
#   bash scripts/git-commit-locked.sh [--base <sha>] -F <файл> [-- <пути>]
#   bash scripts/git-commit-locked.sh -m <тема> [-m <тело>] [-- <пути>]
#   GIT_INDEX_FILE=<личный> bash scripts/git-commit-locked.sh -F - <<'EOF' … EOF
# Предел ожидания замка — ключ GIT_COMMIT_LOCK_WAIT_S (harness.conf), одному вызову —
# HARNESS_COMMIT_LOCK_WAIT. Он выше длительности pre-commit: 300 с были короче неё, и второй
# в очереди коммит терялся. Вызов Bash — фоном или с timeout 600000 (потолок переднего вызова):
# иначе очередь за долгим гейтом обернётся обрывом вызова.
#
# Коды: 0 — коммит и сверка в порядке; 2 — отказ ДО коммита (форма доводов);
# 5 — отказ под замком: индекс собран от ушедшего HEAD, коммит откатил бы чужие
# правки (--base <sha> — база индекса, без него HEAD до ожидания замка);
# 3 — расхождение: коммит сделан, сообщение в нём не то, что подано (история не
# трогается, только хеши и темы в stderr); 4 — замок занят дольше предела, коммита
# нет; 6 — git не обновил HEAD («cannot lock ref 'HEAD'»: писатель мимо замка сдвинул
# или держит HEAD за время хуков), коммита нет — пересобрать индекс от HEAD и повторить;
# иной код — код git commit как есть. При любом ненулевом коде последняя строка
# stderr — «коммита нет»: вызов через `| tail` теряет код (код трубы — код tail).
#
# Дверь мутаций: проба test_git_commit_locked.sh берёт обёртку из
# GIT_COMMIT_LOCKED_UNDER_TEST.
set -uo pipefail

refuse() { # $1 = форма, $2 = что делать
    printf 'git-commit-locked: отказ до коммита: %s — %s\n' "$1" "$2" >&2
    exit 2
}

args=()        # доводы git commit (с подставленным -F вместо -F -)
msg_file=""    # источник сообщения -F
msg_texts=()   # источник сообщения -m
tmp_msg=""

trap '[ -n "$tmp_msg" ] && rm -f "$tmp_msg"' EXIT

# Файл сообщения: `-` — stdin в свой временный файл (до замка).
take_file() { # $1 = значение -F
    [ -z "$msg_file" ] && [ "${#msg_texts[@]}" -eq 0 ] || refuse "второй источник сообщения" "нужен ровно один: -F или -m"
    # И файл — в свою копию сразу: путь общий у параллельных помощников (msg.txt),
    # сосед перезапишет его до чтения git; коммит идёт из копии, не из общего пути.
    tmp_msg=$(mktemp -t harness-commit-msg.XXXXXX)
    if [ "$1" = "-" ]; then
        cat > "$tmp_msg"
    else
        cat -- "$1" > "$tmp_msg" || refuse "-F $1" "файл сообщения не читается"
    fi
    msg_file=$tmp_msg
    args+=(-F "$msg_file")
}

take_text() { # $1 = значение -m
    [ -z "$msg_file" ] || refuse "второй источник сообщения" "нужен ровно один: -F или -m"
    msg_texts+=("$1")
    args+=(-m "$1")
}

check_cleanup() { # $1 = значение --cleanup
    case $1 in
        strip | default | whitespace) ;;
        *) refuse "--cleanup=$1" "очистка git отличалась бы от сверки; допустимы strip, default, whitespace" ;;
    esac
}

# Склеенные короткие флаги (-qF, -am, -sq): имя формы в отказ, если флаг опасен.
check_cluster() { # $1 = слово вида -xyz
    local rest=${1#-} ch
    case ${rest:0:1} in u | S) return ;; esac    # -u<режим>, -S<ключ>: значение приклеено
    while [ -n "$rest" ]; do
        ch=${rest:0:1}; rest=${rest:1}
        case $ch in
            F | m) refuse "$1" "разнеси флаги: -q -$ch" ;;
            s) refuse "$1" "-s (--signoff) дописывает трейлер: сверка солгала бы" ;;
            e) refuse "$1" "-e (--edit): помощник не интерактивен" ;;
            n) refuse "$1" "-n (--no-verify): ворота не обходятся" ;;
            t | c | C) refuse "$1" "сообщение — только -F или -m" ;;
        esac
    done
}

parse_args() {
    local a
    while [ $# -gt 0 ]; do
        a=$1; shift
        case $a in
            --) [ $# -gt 0 ] && paths=1; args+=("$a" "$@"); return ;;
            -i | --include) include=1; args+=("$a") ;;
            -F | --file)
                [ $# -gt 0 ] || refuse "$a" "нет значения"
                take_file "$1"; shift ;;
            --file=*) take_file "${a#--file=}" ;;
            -F?*) take_file "${a#-F}" ;;
            -m | --message)
                [ $# -gt 0 ] || refuse "$a" "нет значения"
                take_text "$1"; shift ;;
            --message=*) take_text "${a#--message=}" ;;
            -m?*) take_text "${a#-m}" ;;
            --cleanup)
                [ $# -gt 0 ] || refuse "$a" "нет значения"
                check_cleanup "$1"; args+=("$a" "$1"); shift ;;
            --cleanup=*) check_cleanup "${a#--cleanup=}"; args+=("$a") ;;
            -e | --edit) refuse "$a" "помощник не интерактивен: редактор повесил бы его" ;;
            -s | --signoff) refuse "$a" "дописывает трейлер: сверка солгала бы" ;;
            --trailer | --trailer=*) refuse "$a" "дописывает трейлер: сверка солгала бы" ;;
            -t | --template | --template=*) refuse "$a" "шаблон меняет сообщение: сверка солгала бы" ;;
            --fixup | --fixup=* | --squash | --squash=*) refuse "$a" "сообщение — только -F или -m" ;;
            -c | -C | -c?* | -C?* | --reuse-message | --reuse-message=* | --reedit-message | --reedit-message=*)
                refuse "$a" "сообщение — только -F или -m" ;;
            --amend) refuse "$a" "историю не правим" ;;
            -n | --no-verify) refuse "$a" "ворота не обходятся" ;;
            --author | --date | --pathspec-from-file)
                [ $# -gt 0 ] || refuse "$a" "нет значения"
                args+=("$a" "$1"); shift ;;
            --base)
                [ $# -gt 0 ] || refuse "$a" "нет значения"
                base=$1; shift ;;
            --base=*) base=${a#--base=} ;;
            --*) args+=("$a") ;;
            -?) args+=("$a") ;;
            -*) check_cluster "$a"; args+=("$a") ;;
            *) args+=("$a") ;;
        esac
    done
}

# База индекса, чей коммит сорвал ушедший HEAD: повтор той же команды без --base взял бы
# базой новый HEAD и откатил бы чужое. Метка верна, пока индекс не пересобран.
index_file=$(git rev-parse --path-format=absolute --git-path index)
index_sum() { sha256sum < "$index_file" 2>/dev/null; }
mark_stale_index() { [ -n "$base_given" ] || printf '%s\n%s\n' "$(index_sum)" "$base" > "$index_file.base"; }
stale_index_base() {
    [ -r "$index_file.base" ] && [ "$(sed -n 1p "$index_file.base")" = "$(index_sum)" ] \
        && sed -n 2p "$index_file.base"
}

base=""; paths=0; include=0
parse_args "$@"
base_given=$base   # назвал базу сам — назовёт и при повторе, метка не нужна
if [ -n "$base" ]; then
    base=$(git rev-parse -q --verify "$base^{commit}") || refuse "--base $base" "не коммит"
elif base=$(stale_index_base); then :
else
    base=$(git rev-parse -q --verify HEAD || true)
fi
[ -n "$msg_file" ] || [ "${#msg_texts[@]}" -gt 0 ] || refuse "нет -F и -m" "сообщение — только -F или -m"

# Трейлер Dev-Map чужой задачи — признак чужого сообщения: отказ до коммита.
# HARNESS_TASK задан не у всех помощников (задачу им даёт метка «Часть:» в приказе,
# надёжного источника в среде у обёртки нет), поэтому без переменной проверки нет.
if [ -n "${HARNESS_TASK:-}" ]; then
    if [ -n "$msg_file" ]; then msg_all=$(cat "$msg_file"); else msg_all=$(printf '%s\n\n' "${msg_texts[@]}"); fi
    trailer=$(printf '%s\n' "$msg_all" | sed -n 's/^Dev-Map:[[:space:]]*//p' | tail -n 1)
    if [ -n "$trailer" ] && [ "$trailer" != "$HARNESS_TASK" ]; then
        refuse "Dev-Map: $trailer не совпадает с HARNESS_TASK=$HARNESS_TASK" "сообщение чужой задачи; пиши файл через mktemp или -F -"
    fi
fi

# Замок — на дерево (<git-dir>): COMMIT_EDITMSG, индекс и HEAD у каждого worktree свои,
# и коммиты разных деревьев в свои ветки друг другу не мешают. Замок на все деревья
# ставил 14 помощников в одну очередь за минутами pre-commit (19.11). У основного
# дерева git-dir = common-dir: его коммиты и слияния очереди по-прежнему по одному.
lock_dir=$(git rev-parse --path-format=absolute --git-dir) || exit $?
lock="$lock_dir/harness-commit.lock"

# Повторный вход: замок держит родитель, ребёнок ждал бы до предела. Сравнение по
# пути своего замка: переменную наследуют все потомки коммита, в том числе обёртка
# в чужом репозитории, и она не должна отказывать ложно.
if [ "${HARNESS_COMMIT_LOCK_HELD:-}" = "$lock" ]; then
    refuse "обёртка вызвана изнутри коммита" "замок уже держит родитель; вложенный коммит не нужен"
fi
export HARNESS_COMMIT_LOCK_HELD=$lock

conf_wait() {
    local lib; lib="$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/lib/config.sh"
    # shellcheck disable=SC1090
    [ -r "$lib" ] && ( . "$lib"; konf_iz_fajla GIT_COMMIT_LOCK_WAIT_S )
}
# Паспорт старше ключа или обёртка скопирована одна (стенд) — умолчание образца harness.conf.
wait_s=${HARNESS_COMMIT_LOCK_WAIT:-$(conf_wait)}
wait_s=${wait_s:-900}
exec 9>> "$lock"
# Держателя называем до ожидания: замок может держать помощник прежней смены, и молчащая
# очередь на пять минут читалась как зависший коммит.
flock -n 9 || printf 'git-commit-locked: замок коммита занят, жду до %s с; взял: %s\n' \
    "$wait_s" "$(cat "$lock.who" 2>/dev/null || echo 'не записан')" >&2
if ! flock -w "$wait_s" 9; then
    printf 'git-commit-locked: замок коммита занят %s с, коммита нет.\n' "$wait_s" >&2
    # Файл не очищается после снятия замка: держит взявший, только пока жив его процесс.
    if [ -r "$lock.who" ] && kill -0 "$(cut -d' ' -f1 "$lock.who")" 2>/dev/null; then
        printf 'замок держит: %s\n' "$(cat "$lock.who")" >&2
    elif [ -r "$lock.who" ]; then
        printf 'последний взявший замок (мог уже отпустить): %s\n' "$(cat "$lock.who")" >&2
    fi
    exit 4
fi
session=${CLAUDE_CODE_SESSION_ID:-нет}
printf '%s %s %s сессия %s\n' "$$" "$(date '+%F %T')" "$PWD" "${session:0:8}" > "$lock.who"
head_now=$(git rev-parse -q --verify HEAD || true)
if [ -n "$base" ] && [ "$head_now" != "$base" ] && { [ "$paths" = 0 ] || [ "$include" = 1 ]; }; then
    lost=$(comm -12 <(git -c core.quotepath=false diff --no-renames --name-only "$base" "$head_now" | sort) <(git -c core.quotepath=false diff --cached --no-renames --name-only "$head_now" | sort))
    if [ -n "$lost" ]; then
        printf 'git-commit-locked: отказ: индекс собран на %s, HEAD ушёл на %s; коммит откатил бы: %s — пересобери индекс от HEAD\n' "$base" "$head_now" "$(echo $lost)" >&2
        mark_stale_index
        exit 5
    fi
fi

# Подано: сообщение после той же очистки, что у committed (см. ниже). Трейлер
# Pipeline-Door дописывает хук commit-msg, когда коммит прошёл дверью пайплайна
# (check-pipeline.py): он не расхождение, и сверка его не видит с обеих сторон.
clean_msg() { grep -v '^Pipeline-Door: ' | git stripspace --strip-comments; }
if [ -n "$msg_file" ]; then
    submitted=$(clean_msg < "$msg_file" 2>/dev/null)
else
    submitted=$(printf '%s\n\n' "${msg_texts[@]}" | clean_msg)
fi

before=$(git rev-parse -q --verify HEAD || true)

# stderr git — в файл через tee: «cannot lock ref» отличает бросок коммита из-за
# ушедшего HEAD от красного гейта, а вывод хуков при этом виден как прежде.
git_err=$(mktemp -t harness-commit-err.XXXXXX)
trap '[ -n "$tmp_msg" ] && rm -f "$tmp_msg"; rm -f "$git_err"' EXIT
{ git commit "${args[@]}" 9>&- 2>&1 1>&3 3>&- | tee "$git_err" >&2; } 3>&1
rc=${PIPESTATUS[0]}
# Последней строкой: помощники зовут обёртку через `| tail`, и код трубы — код tail
# (19.12 дважды «коммит есть» при «cannot lock ref»). Хвост обязан сказать сам.
# Текст судится только при ненулевом коде: git бросает коммит всегда с кодом 128, а
# та же строка в выводе хука при удачном коммите — не бросок.
if [ "$rc" -ne 0 ]; then
    if grep -q "cannot lock ref 'HEAD'" "$git_err"; then
        printf "git-commit-locked: коммита нет: git не обновил HEAD («cannot lock ref»; был %s, сейчас %s — писатель мимо замка) — пересобери индекс от HEAD и повтори\n" \
            "${before:-пусто}" "$(git rev-parse -q --verify HEAD || echo пусто)" >&2
        [ "$paths" = 1 ] && [ "$include" = 0 ] || mark_stale_index
        exit 6
    fi
    printf 'git-commit-locked: коммита нет: git commit вернул %s\n' "$rc" >&2
    exit "$rc"
fi

# Коммит личным индексом (GIT_INDEX_FILE) не трогает общий индекс дерева: там
# закоммиченные пути остаются старыми, git status врёт, и следующий коммит общим
# индексом откатил бы их (находка sample-34, 29.11). Сводим к HEAD ровно пути своего
# коммита, под тем же замком; чужие staged пути не трогаем.
sync_shared_index() { # $1 = свой коммит
    [ -n "${GIT_INDEX_FILE:-}" ] || return 0
    local shared top committed_paths
    shared=$(env -u GIT_INDEX_FILE git rev-parse --path-format=absolute --git-path index)
    [ "$(realpath -m -- "$GIT_INDEX_FILE")" != "$(realpath -m -- "$shared")" ] || return 0
    top=$(git rev-parse --show-toplevel)
    # Пустой список путей (пустой коммит) у reset значил бы «весь индекс» — выход.
    mapfile -d '' committed_paths < <(git -C "$top" diff-tree --root --no-commit-id --no-renames --name-only -r -z "$1")
    [ "${#committed_paths[@]}" -gt 0 ] || return 0
    GIT_LITERAL_PATHSPECS=1 env -u GIT_INDEX_FILE git -C "$top" reset -q HEAD -- "${committed_paths[@]}" \
        || printf 'git-commit-locked: коммит есть, общий индекс не сведён к HEAD — статус git может врать\n' >&2
}

# Кандидаты — всё, что легло после запомненного HEAD: мимо замка коммитят демон
# памяти и голый коммит в общий индекс, и один HEAD мог бы оказаться чужим.
if [ -n "$before" ]; then
    candidates=$(git rev-list "$before..HEAD")
else
    candidates=$(git rev-list HEAD)
fi

for c in $candidates; do
    committed=$(git log -1 --format=%B "$c" | clean_msg)
    [ "$committed" = "$submitted" ] && { sync_shared_index "$c"; exit 0; }
done

{
    printf 'git-commit-locked: расхождение: в историю легло не то сообщение, что подано.\n'
    printf 'подано (тема): %s\n' "$(head -n 1 <<< "$submitted")"
    for c in $candidates; do
        printf 'коммит %s (тема): %s\n' "$c" "$(git log -1 --format=%s "$c")"
    done
    printf 'история не тронута; сообщи оркестратору.\n'
} >&2
exit 3
