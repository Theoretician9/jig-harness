#!/usr/bin/env bash
# shellcheck shell=bash
# Часть scripts/publish.sh — отправка: снятие следа оборванной отправки, push с повтором, сборка и публикация.
# Только функции: доводы, замки хода и порядок стадий — в точке входа, она же подключает файл.

# «Вышедшее» — опубликованное. Оборванная отправка оставляет в сборке неотправленный след:
# коммит впереди публичной ветки, подписанный тег на нём и на диске CHANGELOG с его секцией
# (сборщик его не сносит). След судился бы как прошлый выпуск: 6в отказывал «запись уже
# выходила», подпись — «тег стоит на другом коммите», журнал оставлял бы секцию старого среза.
# Сборка встаёт на опубликованный коммит — все судьи ниже читают HEAD, и HEAD = вышедшее.
# Тег следа судится отдельно от HEAD: вернувший HEAD руками тег оставляет.
drop_unpushed_trail() { # $1=сборка (после fetch) → 0; 1 — след не снят
    local sborka="$1" opubl golova odobr
    opubl=$(git -C "$sborka" rev-parse --verify -q "$PUBLIC_REMOTE/$PUBLIC_BRANCH^{commit}") || return 0
    drop_unpushed_tags "$sborka" "$opubl" || return 1
    golova=$(git -C "$sborka" rev-parse --verify -q HEAD) || return 0
    [ "$golova" != "$opubl" ] || return 0
    # Расхождение — не след, его судит отказ «только вперёд» перед отправкой.
    git -C "$sborka" merge-base --is-ancestor "$opubl" "$golova" || return 0
    # След — то, что было в сборке при согласии (5-е поле предмета, вершина сборки). Коммит,
    # появившийся позже, — чужой: не снимается, сверка перед отправкой откажет на нём.
    if [ -n "${PREDMET_ZAMKA:-}" ]; then
        read -r _ _ _ _ odobr _ <<< "$PREDMET_ZAMKA"
        [ "$golova" = "$odobr" ] || return 0
    fi
    say "след оборванной отправки: HEAD сборки ${golova:0:12} впереди опубликованного ${opubl:0:12} — сборка встаёт на опубликованное"
    git -C "$sborka" reset -q --soft "$opubl" || return 1
    if git -C "$sborka" cat-file -e "$opubl:CHANGELOG.md" 2>/dev/null; then
        git -C "$sborka" show "$opubl:CHANGELOG.md" > "$sborka/CHANGELOG.md" || return 1
    fi
}

# Местный тег выпуска вне опубликованной ветки и без пары у удалённого — след: подпись
# отказала бы «тег стоит на другом коммите». Тег, который есть у удалённого, не трогается;
# удалённый молчит — не снимается ничего (отправка тогда всё равно не пройдёт).
drop_unpushed_tags() { # $1=сборка $2=опубликованный коммит → 0; 1 — тег не снят
    local sborka="$1" opubl="$2" sled teg
    sled=$(python3 -I "$SCRIPTS_REAL/lib/release_tags.py" unpushed "$sborka" "$PUBLIC_REMOTE" "$opubl") || return 1
    for teg in $sled; do
        say "  неотправленный тег $teg ($(git -C "$sborka" rev-parse "$teg")) снят — след оборванной отправки"
        git -C "$sborka" tag -d "$teg" >/dev/null || return 1
    done
}

# ── Замки 4-6 и публикация собранного дерева ────────────────────────────────
# Наружу уезжает не пакет, а СБОРКА: инструмент без нашей мастерской. Порядок
# замков — единственное, что здесь своё; сборка, поиск секретов и поиск следов
# зовутся готовыми.
# [--сухо] — прогнать замки 4-6 и выйти, ничего не отправляя;
# [--заметки] — собрать и судить только замок 6в (до кнопки: замки 5-6г тяжелее)
# [--чек-лист] — замки 5, 6, 6в, 6б без остановки на первом отказе, находки — в CHECKLIST_FINDINGS
# Сетевой обрыв — не отказ публикации: 22.12 github оборвал ssh на push после 45 минут
# пройденных замков, а через минуту тот же push проходил. Отказ по существу (rejected,
# non-fast-forward, нет прав) повтором не лечится — он уходит наружу с первой попытки.
push_retry() { # $1=каталог сборки $2…=доводы git push → код последней попытки
    local dir="$1" out rc try=1 pause
    local network='hung up|closed by remote host|Connection (reset|refused|timed out|closed)|timed out|Could not resolve host|Network is unreachable|early EOF|unexpected disconnect|Broken pipe'
    shift
    for pause in 20 60 ""; do
        out=$(git -C "$dir" push "$@" 2>&1); rc=$?
        [ -z "$out" ] || say "$out"
        say "push: попытка $try — код $rc"
        [ "$rc" != 0 ] || return 0
        { [ -n "$pause" ] && grep -qE "$network" <<< "$out"; } || return "$rc"
        say "push: сетевой отказ — повтор через $pause с"
        sleep "$pause"
        try=$((try + 1))
    done
}

опубликовать_сборку() {
    local sborka="$PUBLIC_BUILD_DIR" paket="${PACKAGE_VIEW:-$PACKAGE_DIR}" itog hesh suho=0 rezhim="${1:-}"
    [ "$rezhim" = "--сухо" ] && suho=1
    # Собирается ровно тот коммит пакета, на который дано согласие (замок 2): HEAD,
    # прочитанный здесь заново, мог уйти вперёд за время замка 1. У поезда paket — вид на
    # срезе: его HEAD и есть срез, а сдвиг самого пакета после среза не мешает.
    local paket_sha="${PAKET_SHA:-$(git -C "$paket" rev-parse HEAD 2>/dev/null)}"
    # Прошлый выпуск — манифест в каталоге сборки: снять ДО сборки, она его заменит.
    local proshlyj="" ts=train_stage
    # Стадии боя пишет только боевой ход: заметки, чек-лист и сухой прогон — у них свои стадии выше.
    [ -z "$rezhim" ] || ts=:
    [ -f "$sborka/harness/self/MANIFEST.sha256" ] && proshlyj="$(LC_ALL=C sort "$sborka/harness/self/MANIFEST.sha256")"

    # Замок 4: собрать из УЧТЁННОГО состояния пакета.
    # Паспорт передаётся ЯВНО: без довода сборщик и гейт читают боевой
    # /etc/harness/install.conf, и самотест судил машину, а не код — «здоровая»
    # проба зеленела лишь потому, что настоящие имена не встретились в
    # подставном дереве (ревью кода 12.09.2026, №10).
    local pasport="${PUBLIC_PASPORT:-$KONF_DVERI_KOREN/install.conf}"
    local inventory=""
    [ "${RELEASE_DIR:-0}" != 1 ] || inventory=--опись-папки
    $ts сборка начало
    itog=$(python3 -I "$SCRIPTS_REAL/build-public.py" \
                   --пакет "$paket" --куда "$sborka" --паспорт "$pasport" \
                   --коммит "$paket_sha" ${inventory:+"$inventory"} 2>&1); local build_rc=$?
    $ts сборка конец "$build_rc"
    [ "$build_rc" = 0 ] || {
        say "ОТКАЗ: сборка не прошла — $itog"; return 1; }
    hesh=$(printf '%s' "$itog" | python3 -I -c 'import json,sys; print(json.load(sys.stdin)["пакет"])' 2>/dev/null)
    # Пустой хэш означает, что вывод сборщика не разобран: дальше он ушёл бы в
    # сообщение коммита строкой «пакет » — и публичная история перестала бы
    # отвечать, из какого состояния пакета собрана (ревью кода 12.09.2026, №12).
    [ -n "$hesh" ] || { say "ОТКАЗ: не разобран вывод сборщика, хэш пакета пуст"; return 1; }
    say "замок 4 · собрано: $itog"
    # Запись «Что нового» поезда — файл сборки: ложится до индекса, и все пути (бой, --заметки,
    # --сухо, --чек-лист) судят и публикуют именно её, а не файл пакета.
    if [ -n "${TRAIN_NOTES_FILE:-}" ]; then
        cp -- "$TRAIN_NOTES_FILE" "$sborka/ЧТО-НОВОГО.md" || { say "ОТКАЗ: заметки поезда не положены в сборку"; return 1; }
    fi
    # Новый манифест написал сборщик по собранному дереву.
    сказать_смену_слоя1 "$proshlyj" "$(LC_ALL=C sort "$sborka/harness/self/MANIFEST.sha256" 2>/dev/null)"

    # Своя история у сборки: публичная ветка ведётся здесь, а не в пакете.
    [ -d "$sborka/.git" ] || git -C "$sborka" init -q -b "$PUBLIC_BRANCH"
    # Удалённый настраивается КАЖДЫЙ раз, а не только при создании .git:
    # каталог сборки мог появиться раньше (проверка секретов, ручной осмотр),
    # и тогда публичной ветки в нём нет — замок 3 судил бы по пустоте.
    # Адрес берётся у ПАКЕТА и выверяется КАЖДЫЙ раз. Прежняя редакция
    # настраивала его лишь при отсутствии: сменив адрес публичного репозитория,
    # владелец продолжал бы отправлять по старому — молча. А пустая подстановка
    # (`remote add jig ""`) завершается успешно и навсегда закрывает починку:
    # `get-url` после неё отвечает 0 (ревью кода 12.09.2026, №6).
    local adres tekushchij
    adres=$(git -C "$paket" remote get-url "$PUBLIC_REMOTE" 2>/dev/null || true)
    [ -n "$adres" ] || { say "ОТКАЗ: у пакета нет удалённого «$PUBLIC_REMOTE» — публиковать некуда"; return 1; }
    tekushchij=$(git -C "$sborka" remote get-url "$PUBLIC_REMOTE" 2>/dev/null || true)
    if [ -z "$tekushchij" ]; then
        git -C "$sborka" remote add "$PUBLIC_REMOTE" "$adres"
    elif [ "$tekushchij" != "$adres" ]; then
        say "адрес публичного изменился: $tekushchij → $adres"
        git -C "$sborka" remote set-url "$PUBLIC_REMOTE" "$adres"
    fi
    git -C "$sborka" fetch --quiet "$PUBLIC_REMOTE" 2>/dev/null || true
    drop_unpushed_trail "$sborka" || { say "ОТКАЗ: след оборванной отправки не снят"; return 1; }
    git -C "$sborka" add -A
    [ "$rezhim" = "--заметки" ] && { judge_release_notes "$sborka" "$paket"; return; }

    if [ "$rezhim" = "--чек-лист" ]; then
        checklist_sborka_locks "$sborka" "$paket" "$pasport"; return 0
    fi

    # Замок 5 (И-3): у нового репозитория своих хуков нет, и сторож секретов
    # его не сторожит — зовём явно, по временному индексу.
    local vyvod
    $ts следы начало
    lock_secrets "$sborka" && anonymize_changelog "$sborka" && lock_clean "$sborka" "$paket" "$pasport" "сборке"
    local follow_rc=$?
    $ts следы конец "$follow_rc"
    [ "$follow_rc" = 0 ] || return 1

    judge_release_notes "$sborka" "$paket" || return 1
    lock_release_rights "$sborka" || return 1

    # Версия, VERSION и CHANGELOG — до 6г, как в чек-листе (checklist_sborka_locks): 6г судит то же
    # дерево, и ключ кэша вердикта совпадает. Иначе полный стенд строился второй раз после ворот.
    # CHANGELOG появляется ПОСЛЕ замка 6, поэтому судья чистоты зовётся второй раз
    # (замер 13.10.2026 — в заметки попадало 40 заголовков из 532).
    if ! git -C "$sborka" diff --cached --quiet; then
        release_version_write "$sborka" "$paket" || return 1
        lock_clean "$sborka" "$paket" "$pasport" "заметках релиза" || return 1
    fi

    $ts 6г-бой начало
    lock_typical_copy "$sborka"; local typical_rc=$?
    $ts 6г-бой конец "$typical_rc"
    [ "$typical_rc" = 0 ] || return 1

    # Сухой прогон доходит ровно досюда: замки 4-6 ПРОГНАНЫ, а ничего не
    # закоммичено и не отправлено. Прежде «--проверка» печатала «публиковать
    # можно», не выполнив ни одного из них: владелец видел зелёное, тратил
    # согласие (оно протухает за час) — и настоящий прогон падал на замке 6.
    if [ "$suho" = 1 ]; then
        say "сухой прогон: замки 4, 5 и 6 пройдены — публиковать можно"
        return 0
    fi

    # Состояние публичной ветки спрашивается у САМОГО удалённого (ls-remote),
    # а не у локальной копии ссылки: после упавшего push дерево не менялось,
    # индекс тих, а remote-tracking помнит прежнее — и прежняя редакция
    # отвечала «публиковать нечего» с кодом 0, хотя коммит так и не уехал
    # (ревью кода 12.09.2026, И-4: это ложь о состоянии публичной ветки).
    local tam
    tam=$(git -C "$sborka" ls-remote "$PUBLIC_REMOTE" \
          "refs/heads/$PUBLIC_BRANCH" 2>/dev/null | cut -f1)
    if git -C "$sborka" diff --cached --quiet \
       && [ -n "$tam" ] \
       && [ "$(git -C "$sborka" rev-parse HEAD 2>/dev/null)" = "$tam" ]; then
        say "публиковать нечего: опубликованное совпадает со сборкой"
        return 0
    fi
    # Нечего коммитить, но HEAD впереди удалённой — значит прошлый push не
    # прошёл: коммит не делаем, а отправку повторяем.
    if git -C "$sborka" diff --cached --quiet; then
        say "новых изменений нет, но прошлая отправка не прошла — повторяю отправку"
    else
        # Версия, VERSION и CHANGELOG записаны до 6г (см. выше) и едут этим коммитом.
        # Первая строка сообщения НЕ меняется: её разбирает update.py
        # (`бытие_из_своего_пакета`), и новый формат погасил бы извещение об
        # обновлении у всех, кто уже поставил харнес. Версия едет телом и тегом.
        # Индекс собран ДО замков — VERSION и CHANGELOG появились после него.
        git -C "$sborka" add -A
        git -C "$sborka" -c user.name="$PUBLIC_COMMIT_NAME" \
            -c user.email="$PUBLIC_COMMIT_EMAIL" \
            commit -q -m "версия от $(date +%F), пакет $hesh" \
                      -m "версия v$RELEASE_VERSION" || {
            say "ОТКАЗ: коммит сборки не прошёл"; return 1; }
    fi

    # Между замком 2 и пушем прошли минуты (замки 1, 3-6, версия): пакет, адрес,
    # вершина публичной ветки и коммиты сборки обязаны быть теми, что одобрил владелец.
    if [ "$(git -C "$paket" rev-parse HEAD 2>/dev/null)" != "$paket_sha" ]; then
        say "ОТКАЗ: пакет сдвинулся после согласия — не отправлено"; return 1
    fi
    if [ -n "${PREDMET_ZAMKA:-}" ] && ! vyvod=$(python3 -I "$SCRIPTS_REAL/lib/door_subjects.py" \
            сверить-публикацию "$PREDMET_ZAMKA" "$PACKAGE_DIR" "$sborka" "$PUBLIC_REMOTE" "$PUBLIC_BRANCH" \
            ${PACKAGE_VIEW:+"$paket_sha" "${LOG_DIR:-}/$TRAIN_JOURNAL"} 2>&1); then
        say "ОТКАЗ: предмет публикации изменился после согласия — не отправлено: $vyvod"; return 1
    fi

    # Только вперёд. Публичную историю переписывает владелец руками и по своему
    # слову: у тех, кто уже склонировал, обновление держится на ff-only, и
    # force сломал бы его навсегда.
    if git -C "$sborka" rev-parse --verify -q "$PUBLIC_REMOTE/$PUBLIC_BRANCH" >/dev/null; then
        if ! git -C "$sborka" merge-base --is-ancestor \
               "$PUBLIC_REMOTE/$PUBLIC_BRANCH" HEAD; then
            say "ОТКАЗ: расхождение с публичной веткой — в неё писали помимо сборки."
            say "Разбирает человек: force здесь запрещён, он ломает обновление у всех, кто склонировал."
            return 1
        fi
    fi
    # Номер берётся из VERSION публикуемого дерева, а не из ответа счётчика: на пути
    # «коммитить нечего, повторяю отправку» счётчик не звался вовсе, а тег прошлой
    # попытки всё равно надо дожать.
    local nomer teg push_rc
    nomer=$(tr -d '[:space:]' < "$sborka/VERSION" 2>/dev/null || true)
    # Тег подписывается локально ДО отправки ветки (П10): не вышла подпись — в публичный
    # репозиторий не уходит ничего, а копия неподписанный выпуск не примет.
    if [ -n "$nomer" ]; then
        $ts подпись-тега начало
        vyvod=$(RELEASE_TAG_MESSAGE="релиз v$nomer, пакет $hesh" \
                HARNESS_INSTALL_CONF="$pasport" PUBLIC_COMMIT_NAME="${PUBLIC_COMMIT_NAME:-}" PUBLIC_COMMIT_EMAIL="${PUBLIC_COMMIT_EMAIL:-}" \
                python3 -I "$SCRIPTS_REAL/lib/release_tag.py" --подписать "$sborka" "v$nomer" 2>&1)
        push_rc=$?
        $ts подпись-тега конец "$push_rc"
        if [ "$push_rc" != 0 ]; then
            say "$vyvod"
            say "ОТКАЗ: тег v$nomer не подписан — ничего не отправлено"
            return 1
        fi
        # Тег без «Что нового» выпуска не срывает: причину видно только здесь.
        [ -z "$vyvod" ] || say "$vyvod"
    fi
    $ts отправка-ветки начало
    # Ветка и тег — одной отправкой: копия с ключом, пришедшая между двумя, увидела бы выпуск без тега.
    push_retry "$sborka" --quiet "$PUBLIC_REMOTE" "HEAD:$PUBLIC_BRANCH" ${nomer:+--atomic "refs/tags/v$nomer"}; push_rc=$?
    $ts отправка-ветки конец "$push_rc"
    if [ "$push_rc" != 0 ]; then
        say "ОТКАЗ: push в $PUBLIC_BRANCH не прошёл — разберись руками"
        return 1
    fi
    # Судья тега у самого удалённого: HEAD — предок ветки, тег на том же коммите.
    if [ -z "$nomer" ]; then
        say "ВНИМАНИЕ: в сборке нет VERSION — релиз опубликован без тега"
    else
        teg="v$nomer"
        # Тег ставит и отправляет один судья: HEAD — предок ветки удалённого, VERSION == номер,
        # чужой тег не двигается, force нет.
        $ts отправка-тега начало
        vyvod=$(RELEASE_TAG_MESSAGE="релиз $teg, пакет $hesh" \
                HARNESS_INSTALL_CONF="$pasport" PUBLIC_COMMIT_NAME="${PUBLIC_COMMIT_NAME:-}" PUBLIC_COMMIT_EMAIL="${PUBLIC_COMMIT_EMAIL:-}" \
                python3 -I "$SCRIPTS_REAL/lib/release_tag.py" "$sborka" "$PUBLIC_REMOTE" "$PUBLIC_BRANCH" "$teg" 2>&1)
        push_rc=$?
        $ts отправка-тега конец "$push_rc"
        if [ "$push_rc" != 0 ]; then
            say "$vyvod"
            say "ОТКАЗ: тег $teg не поставлен — ветка опубликована, метки версии нет"
            return 1
        fi
        say "релиз помечен: $teg"
        RELEASE_TAG="$teg"
    fi
    say "опубликовано: $PUBLIC_BRANCH ← сборка из пакета $hesh"
    return 0
}

# Прогоны до боевой сборки (заметки до кнопки, сухой) собирают в копии каталога сборки:
# общий PUBLIC_BUILD_DIR хранит манифест прошлого выпуска, по которому просьба кнопки
# (ask-consent.py) и боевая сборка называют смену личности/стандартов. Копия несёт и
# .git сборки: номер выпуска и прошлый выпуск для замка 6г считаются по нему.
build_in_scratch() { # $1=режим опубликовать_сборку → её код
    local kopiya rc
    kopiya=$(mktemp -d -t publish-scratch-build-XXXXXX) \
        || { say "ОТКАЗ: временный каталог сборки не создан"; return 1; }
    CLEANUP_DIRS+=("$kopiya")
    if [ -d "$PUBLIC_BUILD_DIR" ] && ! cp -a "$PUBLIC_BUILD_DIR/." "$kopiya/"; then
        say "ОТКАЗ: каталог сборки не скопирован во временный: $kopiya"; return 1
    fi
    PUBLIC_BUILD_DIR="$kopiya" опубликовать_сборку "$1"; rc=$?
    # Чек-лист судит типовую копию (6г) этой сборкой позже, после всех дешёвых замков.
    [ "$1" = "--чек-лист" ] || rm -rf "$kopiya"
    return "$rc"
}
