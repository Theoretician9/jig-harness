#!/usr/bin/env bash
# shellcheck shell=bash
# Часть scripts/mutation-probe.sh — один зов пробы: своя сессия, каталоги журналов и временных файлов,
# предел времени, ранний стоп на «ПЛОХО», уборка на выходе.

# Прибор кончается и по TERM: проба идёт в своей сессии, сигнала не видит, и живая она
# создала бы убранный каталог заново.
cleanup_run() {
    [ -z "$PROBE_PID" ] || kill_group "$PROBE_PID"
    rm -rf "$TMP" ${STAND:+"$STAND"}
}

# Копия механизма проверяется ЕГО ЖЕ доказательством из инвариантов.yaml: путь
# оригинала в команде подменяется путём копии. Где тест берёт файл не из
# аргументов, а из окружения (guard_bash), имя переменной названо в данных
# полем «мутация_подмена» — запуск «сам себя с --selftest» покраснел бы от
# синтаксической ошибки, а не от пойманной мутации, и это ложное доказательство.
#
# Команда разбирается в МАССИВ слов, без eval: первая редакция звала
# eval "${runner//%s/$copy}", и путь с пробелом (TMPDIR) рвался по словам —
# bash отвечал rc=127, а проба печатала «ок, мутация поймана». Пять строк «ок»
# при нулевой проверке — ровно та ложная зелень, ради которой инструмент и
# написан (ревью 10.09.2026).
прогнать() { # $1=команда доказательства (с путём копии) $2=подмена или «-» $3=копия $4=1 — стоп на «ПЛОХО»
    local -a words; read -ra words <<< "$1"
    # «Нет подмены» разбирается ЗДЕСЬ, а не у читателя данных: иначе всякий
    # другой вызывающий (самотест) обязан помнить про прочерк — и не помнит.
    local subst="$2"; [ "$subst" = "-" ] && subst=""
    # Свой пустой каталог журналов на КАЖДЫЙ зов: проба наследовала LOG_DIR прибора
    # (боевой /var/log/harness), и следы испорченного кода ложились в боевые журналы;
    # общий каталог чистого и испорченного прогонов отдавал бы мутанту метки чистого.
    local logs; logs=$(mktemp -d "$TMP/журналы-XXXXXX")
    # Каталог журналов — паспортом, а не переменной: загрузчик ставит окружение старше
    # файла, и стенд, назвавший LOG_DIR в своём harness.conf, писал бы в каталог прибора.
    { grep -v '^[[:space:]]*LOG_DIR=' "$PASSPORT_INSTALL_CONF" 2>/dev/null
      printf 'LOG_DIR="%s"\n' "$logs"; } > "$logs.install.conf"
    # Свой TMPDIR на КАЖДЫЙ зов: голые mktemp проб (стенд 0,3–0,4 ГБ) иначе копятся до конца прогона.
    local call_tmp; call_tmp=$(mktemp -d "$TMP/harness-run-XXXXXX"); chmod 0755 "$call_tmp"
    # PYTHONDONTWRITEBYTECODE: свежий .pyc, написанный ЧИСТЫМ прогоном, гасит
    # мутацию той же байтовой длины (см. `корень_в_копию`). PYTHONUNBUFFERED: в файл
    # питон пишет блоками, и строка «ПЛОХО» лежала бы в буфере до конца пробы.
    # HEAVY_SLOT_HELD: прибор уже держит место пула, как разработчик под heavy-slot.sh.
    local -a vars=(PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 TMPDIR="$call_tmp" HARNESS_INSTALL_CONF="$logs.install.conf"
                   HEAVY_SLOT_HELD=1 HARNESS_MUTPROBE_DEPTH=$((MUTPROBE_DEPTH+1)))
    [ -n "$subst" ] && vars+=("$subst=$3")
    # Своя сессия и группа (setsid снаружи timeout): стоп снимает пробу вместе с
    # детьми, а не одного лидера. Вывод — в файл, а не в канал: ребёнок пробы,
    # держащий stdout, не даёт каналу конца, а файл читается и при живом ребёнке.
    local out="$logs.вывод" rc
    setsid timeout -k 10 "$MUTATION_RUN_TIMEOUT_S" env -u MUT_ONLY_LINES -u LOG_DIR "${vars[@]}" "${words[@]}" \
        > "$out" 2>&1 < /dev/null &
    local pid=$!
    PROBE_PID=$pid
    if [ "${4:-0}" = 1 ] && wait_for_bad_line "$pid" "$out"; then
        kill_group "$pid"; rc=1
    else
        wait "$pid"; rc=$?
    fi
    PROBE_PID=""
    PROBE_SAID_BAD=0; grep -qE "$BAD_LINE" "$out" && PROBE_SAID_BAD=1
    rm -rf "$logs" "$out" "$logs.install.conf" "$call_tmp"
    return "$rc"
}

# Ранний стоп мутанта (спека шага 2, М1; так делают Stryker и PIT): проба, сказавшая
# «ПЛОХО», уже красная, и досиживать её до конца — ЦП без нового вердикта.
BAD_LINE='^[[:space:]]*ПЛОХО'
wait_for_bad_line() { # $1=лидер группы $2=файл вывода; 0 — «ПЛОХО» пришло, пока проба жива
    while kill -0 "$1" 2>/dev/null; do
        grep -qE "$BAD_LINE" "$2" && return 0
        sleep 0.2
    done
    return 1
}

kill_group() { # $1=лидер группы; TERM, 10 с на уборку, затем KILL
    local n=0
    kill -TERM -- "-$1" 2>/dev/null
    while kill -0 -- "-$1" 2>/dev/null && [ "$n" -lt 50 ]; do sleep 0.2; n=$((n+1)); done
    kill -KILL -- "-$1" 2>/dev/null
    wait "$1" 2>/dev/null
}

# Обрыв пробы, которая подняла что-то вне своей группы (контейнер, сервер tmux,
# юнит systemd), оставит хвост: такие пробы названы в MUT_BAIL_SKIP и идут целиком.
bail_skipped() { # $1=доказательство $2=путь пробы
    local word pat; local -a words pats
    read -ra words <<< "$1"; read -ra pats <<< "$MUT_BAIL_SKIP"
    for word in "${words[@]}" "$2"; do
        while [[ "$word" == */./* ]]; do word="${word//\/.\//\/}"; done
        for pat in "${pats[@]}"; do
            # shellcheck disable=SC2053 # шаблон — нарочно глоб из конфига
            [[ "$word" == $pat ]] && return 0
        done
    done
    return 1
}

# Код 124/137 у `timeout` — зависание, а не «красная проба»: смешать их значило
# бы засчитать повисшую пробу как пойманную мутацию.
RC_TIMEOUT=124
прогнать_rc() { # как `прогнать`, но 137 (добито -k) сведено к 124
    прогнать "$@"; local rc=$?
    [ "$rc" = 137 ] && rc=$RC_TIMEOUT
    return "$rc"
}
