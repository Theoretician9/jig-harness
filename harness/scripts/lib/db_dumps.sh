#!/usr/bin/env bash
# shellcheck shell=bash
# Дампы баз: вид по шапке файла, дочитан ли до конца, чем восстановить, имена записей BACKUP_DBS.
# Один судья у ночной копии (harness/demons/backup.sh) и двери выката (door_stages.sh): разойдись
# они, обрывок, который ночь зовёт негодным, пустил бы миграцию.
#
# Подключение: . "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/db_dumps.sh"

# Вид узнаётся по шапке, а не по команде: команда бывает любой обёрткой. Новый движок — строка
# таблицы: вид<TAB>шапка<TAB>маркер конца. Дату в маркере MySQL снимает --skip-dump-date.
# pg_dumpall — первой строкой: внутри него лежат дампы баз со своими шапками и маркерами, и
# маркер одной базы признал бы целым вывод, оборванный после первой.
DUMP_KINDS=$'PostgreSQL-cluster\t^-- PostgreSQL database cluster dump\r?$\tPostgreSQL database cluster dump complete
PostgreSQL\t^-- PostgreSQL database dump$\tPostgreSQL database dump complete
MySQL\t^-- MySQL dump\t-- Dump completed
MariaDB\t^-- MariaDB dump\t-- Dump completed'
DEFAULT_END_MARKER='PostgreSQL database dump complete'

# В файле роли (pg_dumpall --globals-only), а следом дамп одной базы: у ролей свой маркер конца стоит
# раньше шапки базы. Конец такого файла даёт дамп базы, и маркера кластера в его хвосте нет.
database_after_cluster() { # $1 = файл дампа → rc 0, если за закрытым кластером начат дамп базы
    LC_ALL=C awk '/^-- PostgreSQL database cluster dump\r?$/ { closed = 0 }
                  /^-- PostgreSQL database cluster dump complete\r?$/ { closed = 1 }
                  closed && /^-- PostgreSQL database dump\r?$/ { found = 1; exit }
                  END { exit !found }' "$1"
}

# «вид<TAB>маркер конца» файла $1; вид не опознан — пусто. PGDMP — двоичный pg_dump -Fc.
dump_kind_row() {
    local kind head_re marker head_txt
    head_txt=$(head -c 4096 "$1" 2>/dev/null | tr -d '\0')
    [ "${head_txt:0:5}" != PGDMP ] || { printf 'PGDMP\t\n'; return; }
    while IFS=$'\t' read -r kind head_re marker; do
        if grep -aqE "$head_re" <<< "$head_txt"; then
            [ "$kind" != PostgreSQL-cluster ] || ! database_after_cluster "$1" || continue
            printf '%s\t%s\n' "$kind" "$marker"
            return
        fi
    done <<< "$DUMP_KINDS"
}

dump_kind() { # $1 = файл дампа → PGDMP | PostgreSQL-cluster | PostgreSQL | MySQL | MariaDB | пусто
    local row
    row=$(dump_kind_row "$1")
    printf '%s\n' "${row%%$'\t'*}"
}

# Двоичный дамп pg_dump -Fc текстового маркера конца не несёт. Каждый его блок данных pg_dump
# закрывает куском нулевой длины — WriteInt(0): байт знака и четыре байта нуля; последний элемент
# оглавления без данных тоже кончается нулями смещения. Целый файл кончается пятью нулевыми
# байтами, обрыв посреди куска данных — почти никогда.
binary_dump_complete() { # $1 = файл дампа -Fc → rc 0, если конец на месте
    [ "$(tail -c 5 "$1" | od -An -tx1 | tr -d ' \n')" = 0000000000 ]
}

# Последняя содержательная строка дампа. За маркером законны только пустые строки, одна рамка «--» и
# «\unrestrict» (pg_dump 17.6 и новее): вторая рамка — начало следующего, оборванного куска. Хвоста
# довольно: маркер стоит в конце, а дамп бывает в гигабайты.
last_dump_line() { # $1 = файл дампа
    tail -c 4096 "$1" 2>/dev/null | tr -d '\0\r' | LC_ALL=C awk '
        /^$/ || /^\\unrestrict / { next }
        /^--$/ { frames++; next }
        { last = $0; frames = 0 }
        END { if (frames < 2) print last }'
}

# Дамп дочитан до конца? Дампер завершает вывод своей строкой; её нет — кончилось место, упал
# контейнер, порвалась труба, а файл при этом не пуст. Вид не опознан — ждём маркер PostgreSQL:
# пустой маркер совпал бы с любым файлом и объявил обрыв целым.
dump_complete() { # $1 = файл дампа → rc 0, если конец на месте
    local row marker last
    [ -s "$1" ] || return 1
    row=$(dump_kind_row "$1")
    if [ "${row%%$'\t'*}" = PGDMP ]; then binary_dump_complete "$1"; return; fi
    marker=${row#*$'\t'}
    marker=${marker:-$DEFAULT_END_MARKER}
    last=$(last_dump_line "$1")
    # За дампом базы в том же файле бывают роли, и конец даёт маркер кластера.
    [ "${row%%$'\t'*}" != PostgreSQL ] || [ "$last" != "-- PostgreSQL database cluster dump complete" ] || return 0
    # Сверяется начало строки, а не слова в хвосте: те же слова бывают в данных оборванного дампа.
    [[ "$last" == "-- ${marker#-- }"* ]]
}

# Команда восстановления по виду дампа: pg_restore не читает текст, psql — двоичный дамп.
restore_command() { # $1 = файл дампа, $2 = пользователь базы, $3 = база
    case "$(dump_kind "$1")" in
        PGDMP) printf 'pg_restore -U %s -d %s --clean %s\n' "$2" "$3" "$1" ;;
        PostgreSQL) printf 'psql -U %s -d %s -v ON_ERROR_STOP=1 -f %s (в пустую базу: текстовый дамп прежних таблиц не снимает)\n' "$2" "$3" "$1" ;;
        # Без ON_ERROR_STOP: роль postgres в дампе кластера есть всегда, и CREATE ROLE на ней отказывает.
        PostgreSQL-cluster) printf 'psql -U %s -d postgres -f %s (дамп всех баз: базы и роли он создаёт сам)\n' "$2" "$1" ;;
        MySQL) printf 'mysql -u %s -p %s < %s\n' "$2" "$3" "$1" ;;
        MariaDB) printf 'mariadb -u %s -p %s < %s\n' "$2" "$3" "$1" ;;
        *) printf 'вид дампа не опознан — командой, обратной той, что его сняла: %s\n' "$1" ;;
    esac
}

# Записи BACKUP_DBS (строка = «имя=команда») строками «имя<TAB>команда». Имя идёт в журнал, на экран
# и в имя файла, а в записи без имени на его месте стоит команда, бывает — с паролем. Такая запись
# зовётся по номеру.
db_entries() { # $1 = список BACKUP_DBS
    local entry name number=0
    while read -r entry; do
        [ -n "$entry" ] || continue
        number=$((number + 1))
        name=${entry%%=*}
        [[ $entry == *=* && $name != *[[:space:]/:@]* && -n $name ]] || name="запись-$number"
        printf '%s\t%s\n' "$name" "${entry#*=}"
    done <<< "$1"
}
