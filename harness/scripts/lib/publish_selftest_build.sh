#!/usr/bin/env bash
# shellcheck shell=bash
# Часть scripts/publish.sh — самотест: сборка, замки 4–6г, выпуск, обрыв отправки и ход до кнопки.
# Счёт, дворы и порядок — в publish_selftest.sh.

selftest_seals() {
    # СУХОЙ ПРОГОН: замки 4-6 обязаны выполниться, а коммита и отправки быть не
    # должно. Прежде «--проверка» печатала «публиковать можно», не выполнив ни
    # одного замка: владелец видел зелёное и тратил согласие впустую (ревью
    # кода 12.09.2026, №5).
    proba_dvor "$T/сухо"
    BYLO_SUHO=$(kommitov "$T/сухо/удалённый.git")
    OUT=$( (PACKAGE_DIR="$T/сухо/пакет" PUBLIC_BUILD_DIR="$T/сухо/сборка" \
            PUBLIC_REMOTE=jig PUBLIC_BRANCH=master \
            PUBLIC_COMMIT_NAME="проба-харнес" PUBLIC_COMMIT_EMAIL="proba@harness.local" \
            PUBLIC_PASPORT="$T/сухо/паспорт.conf" PROJECT_DIR="$PROJECT_DIR" \
            опубликовать_сборку --сухо 2>&1) ); RC=$?
    STALO_SUHO=$(kommitov "$T/сухо/удалённый.git")
    if [ "$RC" = 0 ] && grep -q 'замок 6' <<< "$OUT" \
       && grep -q 'сухой прогон' <<< "$OUT" && [ "$BYLO_SUHO" = "$STALO_SUHO" ]; then
        echo "  ок    сухой прогон: замки 4-6 выполнены, ничего не отправлено"
    else
        echo "  ПЛОХО сухой прогон: код $RC, коммитов $BYLO_SUHO→$STALO_SUHO: $(printf '%s' "$OUT" | tail -2 | tr '\n' ' ')"; ok=0
    fi

    # БОЛЬНОЙ: след установки в коде сборки — отказ ДО push.
    proba_dvor "$T/чистота"
    printf 'ПУТЬ = "%s"\n' "$PROJECT_DIR" > "$T/чистота/пакет/harness/след.py"
    git -C "$T/чистота/пакет" add -A
    git -C "$T/чистота/пакет" -c user.name=t -c user.email=t@t commit -qm след
    BYLO=$(kommitov "$T/чистота/удалённый.git")
    OUT=$(proba_publ "$T/чистота"); RC=$?
    if [ "$RC" != 0 ] && grep -q 'образец=PROJECT_DIR' <<< "$OUT" \
       && [ "$(kommitov "$T/чистота/удалённый.git")" = "$BYLO" ]; then
        echo "  ок    БОЛЬНОЙ СЛУЧАЙ: след установки — отказ, push не звался"
    else
        echo "  ПЛОХО след установки не остановил публикацию: код $RC, ${OUT:0:100}"; ok=0
    fi

    # БОЛЬНОЙ: похожее на токен в сборке — отказ замком секретов ДО коммита.
    proba_dvor "$T/секрет"
    PREFIKS="12345678"
    OBRAZEC='TOKEN = "%s:AA%s"'   # не-секрет: образец формы, собирается из кусков
    printf "$OBRAZEC\n" "$PREFIKS" "$(printf 'a%.0s' $(seq 33))" \
        > "$T/секрет/пакет/harness/тайна.py"
    git -C "$T/секрет/пакет" add -A
    git -C "$T/секрет/пакет" -c user.name=t -c user.email=t@t commit -qm тайна
    OUT=$(proba_publ "$T/секрет"); RC=$?
    # Проба требует ПРИЧИНУ отказа, а не просто ненулевой код: «команды нет»
    # (127) выглядит как успешная защита и зеленит пробу впустую.
    if [ "$RC" != 0 ] && grep -qi 'секрет' <<< "$OUT" \
       && [ "$(kommitov "$T/секрет/удалённый.git")" = "0" ]; then
        echo "  ок    БОЛЬНОЙ СЛУЧАЙ: похожее на секрет — отказ, ничего не уехало"
    else
        echo "  ПЛОХО секрет в сборке не остановил публикацию: код $RC, ${OUT:0:100}"; ok=0
    fi
}

selftest_release() {
    # Здоровый: чистый пакет — коммит своим автором, удалённый вырос на один.
    proba_dvor "$T/здоровый"
    OUT=$(proba_publ "$T/здоровый"); RC=$?
    SOOBSH=$(git -C "$T/здоровый/сборка" log -1 --format=%s 2>/dev/null)
    AVTOR=$(git -C "$T/здоровый/сборка" log -1 --format=%ae 2>/dev/null)
    HESH_PAKETA=$(git -C "$T/здоровый/пакет" rev-parse --short HEAD)
    if [ "$RC" = 0 ] && [ "$(kommitov "$T/здоровый/удалённый.git")" = "1" ] \
       && grep -q "^версия от" <<< "$SOOBSH" \
       && grep -q "$HESH_PAKETA" <<< "$SOOBSH" \
       && [ "$AVTOR" = "proba@harness.local" ]; then
        echo "  ок    здоровый: сборка опубликована, автор и хэш пакета в коммите"
    else
        echo "  ПЛОХО здоровая публикация не прошла: код $RC, «$SOOBSH», автор $AVTOR"; ok=0
    fi

    # Релиз по стандарту: у опубликованного есть НОМЕР, МЕТКА и ЗАМЕТКИ.
    # Проверяется удалённый, а не локальная сборка: тег, не уехавший наружу,
    # для человека не существует.
    TEGI=$(git -C "$T/здоровый/удалённый.git" tag -l 'v*' | tr '\n' ' ')
    VERS=$(tr -d '[:space:]' < "$T/здоровый/сборка/VERSION" 2>/dev/null)
    ZHURNAL=$(cat "$T/здоровый/сборка/CHANGELOG.md" 2>/dev/null)
    if [ -n "$VERS" ] && grep -q "v$VERS" <<< "$TEGI" \
       && grep -q "## \[$VERS\]" <<< "$ZHURNAL" \
       && grep -q "$HESH_PAKETA" <<< "$ZHURNAL"; then
        echo "  ок    релиз: версия $VERS, тег на удалённом, журнал с хэшем пакета"
    else
        echo "  ПЛОХО релиз без метки: VERSION «$VERS», теги «$TEGI», журнала знаков ${#ZHURNAL}"; ok=0
    fi

    # ВТОРОЙ РЕЛИЗ тем же путём: номер растёт, журнал НАКАПЛИВАЕТ секции.
    # Условие создаётся боевым способом — новый файл-механизм в пакете, и весь
    # путь идёт целиком, вместе со сборщиком. Он зовёт `rsync -a --delete`, а
    # VERSION и CHANGELOG.md лежат в сборке, но не в пакете: без починки
    # 12.09.2026 журнал обнулялся на каждой публикации и история версий
    # исчезала, оставляя одну секцию.
    mkdir -p "$T/здоровый/пакет/harness/demons"
    printf '#!/bin/sh\necho второй демон присмотра\n' \
        > "$T/здоровый/пакет/harness/demons/новый.sh"
    proba_zapis "$T/здоровый" "Выпуск 0.2.0: второй"
    git -C "$T/здоровый/пакет" add -A
    git -C "$T/здоровый/пакет" -c user.name=t -c user.email=t@t commit -qm "новый демон"
    OUT=$(proba_publ "$T/здоровый"); RC=$?
    VERS2=$(tr -d '[:space:]' < "$T/здоровый/сборка/VERSION" 2>/dev/null)
    TEGI2=$(git -C "$T/здоровый/удалённый.git" tag -l 'v*' | tr '\n' ' ')
    SEKCIJ=$(grep -c '^## \[' "$T/здоровый/сборка/CHANGELOG.md" 2>/dev/null || echo 0)
    if [ "$RC" = 0 ] && [ "$VERS2" = "0.2.0" ] && [ "$SEKCIJ" = "2" ] \
       && grep -q "v0.1.0" <<< "$TEGI2" \
       && grep -q "v0.2.0" <<< "$TEGI2"; then
        echo "  ок    второй релиз: новый механизм дал минор $VERS2, тегов 2, секций в журнале 2"
    else
        echo "  ПЛОХО второй релиз: код $RC, версия «$VERS2», теги «$TEGI2», секций $SEKCIJ"; ok=0
    fi
    TEGI="$TEGI2"
    # Страница тега говорит с человеком: в теле — запись «Что нового» своего выпуска, и только она.
    TELO1=$(git -C "$T/здоровый/удалённый.git" cat-file tag v0.1.0 2>/dev/null)
    TELO2=$(git -C "$T/здоровый/удалённый.git" cat-file tag v0.2.0 2>/dev/null)
    if grep -q '^## .*Выпуск 0.1.0: первый' <<< "$TELO1" && grep -q '^## .*Выпуск 0.2.0: второй' <<< "$TELO2" \
       && ! grep -q 'Выпуск 0.1.0' <<< "$TELO2"; then
        echo "  ок    тег на удалённом несёт запись «Что нового» своего выпуска"
    else
        echo "  ПЛОХО в теге нет записи своего выпуска: «$(head -8 <<< "$TELO2" | tail -3 | tr '\n' ' ')»"; ok=0
    fi
    # БОЛЬНОЙ: заметки со строкой описи — тег прежнего вида, выпуск вышел, в журнале строка.
    proba_dvor "$T/опись-в-заметках"
    sed -i 's/^- Сессия больше не обрывается\.$/&\n- манифест-sha256: чужая опись/' "$T/опись-в-заметках/пакет/ЧТО-НОВОГО.md"
    git -C "$T/опись-в-заметках/пакет" -c user.name=t -c user.email=t@t commit -qam заметки
    OUT=$(proba_publ "$T/опись-в-заметках"); RC=$?
    TELO1=$(git -C "$T/опись-в-заметках/удалённый.git" cat-file tag v0.1.0 2>/dev/null)
    if [ "$RC" = 0 ] && grep -q '^манифест-sha256:$' <<< "$TELO1" && ! grep -q 'Выпуск 0.1.0' <<< "$TELO1" \
       && grep -q 'без «Что нового»' <<< "$OUT"; then
        echo "  ок    БОЛЬНОЙ СЛУЧАЙ: строка описи в заметках — тег прежнего вида, причина в журнале"
    else
        echo "  ПЛОХО строка описи в заметках: код $RC, ${OUT: -200}"; ok=0
    fi
    # Бой судит 6г тем же деревом, что чек-лист: с VERSION и CHANGELOG этого выпуска. Иначе
    # ключ кэша вердикта расходится, и полный стенд строится второй раз после ворот (10.12: 18–37 мин).
    if grep -q 'новое VERSION: 0.2.0' "$T/здоровый/typical-args" 2>/dev/null; then
        echo "  ок    6г боя судит дерево с VERSION выпуска — то же, что чек-лист: кэш вердикта годен"
    else
        echo "  ПЛОХО 6г боя судит дерево без VERSION выпуска: $(grep -o 'новое VERSION: .*' "$T/здоровый/typical-args" 2>/dev/null)"; ok=0
    fi
}

selftest_typical() {
    # БОЛЬНОЙ (замок 6г): типовая чистая копия нашла новую красную — выпуск не уходит,
    # в отказе имя проверки и причина; судье дан прошлый выпуск с удалённого.
    printf 'ещё механизм\n' > "$T/здоровый/пакет/harness/demons/третий.sh"
    proba_zapis "$T/здоровый" "Выпуск 0.3.0: с красной копии"
    git -C "$T/здоровый/пакет" add -A
    git -C "$T/здоровый/пакет" -c user.name=t -c user.email=t@t commit -qm "красная копии"
    BYLO=$(kommitov "$T/здоровый/удалённый.git")
    echo 1 > "$T/здоровый/typical-rc"
    OUT=$(proba_publ "$T/здоровый"); RC=$?
    rm -f "$T/здоровый/typical-rc"
    if [ "$RC" != 0 ] && grep -q 'типовая чистая копия' <<< "$OUT" \
       && grep -q 'новая красная «изоляция tmux»: свой файл копии' <<< "$OUT" \
       && grep -q 'VERSION' "$T/здоровый/typical-args" \
       && [ "$(kommitov "$T/здоровый/удалённый.git")" = "$BYLO" ]; then
        echo "  ок    БОЛЬНОЙ СЛУЧАЙ: новая красная типовой копии — отказ с именем и причиной, push не звался"
    else
        echo "  ПЛОХО красная типовой копии не остановила выпуск: код $RC, $(cut -c1-120 "$T/здоровый/typical-args" 2>/dev/null), ${OUT: -160}"; ok=0
    fi

    # ДВЕРЬ ЗАМКА 6г: годная запись о пропуске снимает и типовую копию (слово владельца
    # 02.12.2026 «сначала опубликуй»), просроченная — нет: судья зван и отказал.
    proba_dvor "$T/слово6г"; proba_publ "$T/слово6г" >/dev/null
    printf 'ещё\n' > "$T/слово6г/пакет/ещё.txt"; proba_zapis "$T/слово6г" "Выпуск 0.1.1: по слову"
    git -C "$T/слово6г/пакет" add -A; git -C "$T/слово6г/пакет" -c user.name=t -c user.email=t@t commit -qm ещё
    echo 1 > "$T/слово6г/typical-rc"; rm -f "$T/слово6г/typical-args"
    zapis_propuska -7200 -60 > "$T/слово6г/publish-gates-waiver.json"
    OUT=$(proba_publ "$T/слово6г"); RC=$?
    if [ "$RC" != 0 ] && [ -f "$T/слово6г/typical-args" ]; then
        echo "  ок    замок 6г: просроченная запись о пропуске — судья зван, отказ"
    else echo "  ПЛОХО просроченная запись сняла 6г: код $RC, ${OUT: -120}"; ok=0; fi
    rm -f "$T/слово6г/typical-args"; zapis_propuska -60 3600 > "$T/слово6г/publish-gates-waiver.json"
    OUT=$(proba_publ "$T/слово6г"); RC=$?
    if [ "$RC" = 0 ] && [ ! -f "$T/слово6г/typical-args" ] \
       && grep -q 'замок 6г · пропущен по слову владельца «без прогона полного»' <<< "$OUT" \
       && grep -q 'типовая копия (6г) пропущена по слову' "$T/слово6г/publish.log"; then
        echo "  ок    замок 6г: годная запись о пропуске — судья не зван, выпуск ушёл, след в журнале"
    else echo "  ПЛОХО годная запись не сняла 6г: код $RC, ${OUT: -160}"; ok=0; fi
}

# Папка версии (RELEASE_DIR=1): выпуск везёт опись, равную своим файлам, а служба молча не меняется.
selftest_release_folder() {
    local dvor="$T/папка" unit="harness/panel/proba.service.in" tag moved inventory
    proba_dvor "$dvor"
    mkdir -p "$dvor/пакет/harness/panel"
    printf '[Service]\nExecStart=/bin/true\n' > "$dvor/пакет/$unit"
    git -C "$dvor/пакет" add -A
    git -C "$dvor/пакет" -c user.name=t -c user.email=t@t commit -qm служба
    OUT=$(RELEASE_DIR=1; proba_publ "$dvor"); RC=$?
    tag=$(git -C "$dvor/удалённый.git" rev-parse -q --verify 'v0.1.0^{commit}')
    # Судья описи зовётся и при упавшем выпуске: проба путей двери ждёт его зова на заглушках сборки.
    python3 -I "$SCRIPTS_REAL/lib/release_inventory.py" --check "$dvor/удалённый.git" "$tag" > /dev/null; inventory=$?
    if [ "$RC$inventory" = 00 ] && git -C "$dvor/удалённый.git" cat-file -e "$tag:harness/release-folder.sha256" 2>/dev/null; then
        echo "  ок    папка версии: выпуск на удалённом везёт опись, равную его файлам"
    else
        echo "  ПЛОХО папка версии: код $RC, описи в выпуске нет или она не сошлась: $(tail -2 <<< "$OUT" | tr '\n' ' ')"; ok=0
    fi

    printf '[Service]\nExecStart=/bin/false\n' > "$dvor/пакет/$unit"
    proba_zapis "$dvor" "Выпуск 0.1.1: служба"
    git -C "$dvor/пакет" add -A
    git -C "$dvor/пакет" -c user.name=t -c user.email=t@t commit -qm "другая служба"
    OUT=$(RELEASE_DIR=1; proba_publ "$dvor"); RC=$?
    moved=$(kommitov "$dvor/удалённый.git")
    if [ "$RC" != 0 ] && [ "$moved" = 1 ] && grep -q "меняет службы или права: $unit" <<< "$OUT"; then
        echo "  ок    БОЛЬНОЙ СЛУЧАЙ: выпуск меняет службу — отказ с именем файла, наружу не уехало"
    else
        echo "  ПЛОХО выпуск с другой службой: код $RC, коммитов $moved: $(tail -2 <<< "$OUT" | tr '\n' ' ')"; ok=0
    fi
}

selftest_push_refusals() {
    # БОЛЬНОЙ: удалённый ушёл вперёд чужим коммитом — отказ без force.
    CHUZHOJ=$(mktemp -d)
    git clone -q "$T/здоровый/удалённый.git" "$CHUZHOJ/копия"
    printf 'чужое\n' > "$CHUZHOJ/копия/чужое.txt"
    git -C "$CHUZHOJ/копия" add -A
    git -C "$CHUZHOJ/копия" -c user.name=ч -c user.email=ч@ч commit -qm чужое
    git -C "$CHUZHOJ/копия" push -q origin master
    BYLO=$(kommitov "$T/здоровый/удалённый.git")
    printf 'ещё\n' > "$T/здоровый/пакет/новое.txt"
    proba_zapis "$T/здоровый" "Выпуск 0.3.0: третий"
    git -C "$T/здоровый/пакет" add -A
    git -C "$T/здоровый/пакет" -c user.name=t -c user.email=t@t commit -qm ещё
    OUT=$(proba_publ "$T/здоровый"); RC=$?
    # Тег — обещание версии. Ветка не уехала — тега быть не должно: иначе на
    # удалённом появилась бы метка на коммит, которого там нет.
    TEGI_POSLE=$(git -C "$T/здоровый/удалённый.git" tag -l 'v*' | tr '\n' ' ')
    if [ "$RC" != 0 ] && grep -qi 'расхожд' <<< "$OUT" \
       && [ "$(kommitov "$T/здоровый/удалённый.git")" = "$BYLO" ] \
       && [ "$TEGI_POSLE" = "$TEGI" ]; then
        echo "  ок    БОЛЬНОЙ СЛУЧАЙ: расхождение веток — отказ, история не переписана, тега нет"
    else
        echo "  ПЛОХО расхождение не остановило push: код $RC, ${OUT:0:100}"; ok=0
    fi
    rm -rf "$T" "$CHUZHOJ"

    # БОЛЬНОЙ: прошлая отправка не прошла (сеть, права, ff), дерево с тех пор
    # не менялось. Повтор обязан ОТПРАВИТЬ, а не сказать «публиковать нечего»:
    # прежняя редакция сверяла индекс с HEAD сборки и возвращала успех, хотя
    # коммит так и не уезжал (ревью кода 12.09.2026, И-4).
    # Условие создаётся ТАК, КАК ОНО БЫВАЕТ: падает сама отправка (нет прав на
    # удалённый), коммит и тег уже сделаны локально. Прежняя редакция пробы
    # сносила и пересоздавала удалённый ПОСЛЕ успешной публикации — тег при
    # этом существовал, номер рос, и проба зеленела, пока боевой путь стоял
    # намертво (ревью кода 12.09.2026, R-4).
    proba_dvor "$T/повтор"
    chmod -R a-w "$T/повтор/удалённый.git"
    OUT=$(proba_publ "$T/повтор"); RC=$?
    NET_TEGA=$(git -C "$T/повтор/удалённый.git" tag -l 'v*' | tr -d '[:space:]')
    if [ "$RC" != 0 ] && [ "$(kommitov "$T/повтор/удалённый.git")" = "0" ] && [ -z "$NET_TEGA" ]; then
        echo "  ок    БОЛЬНОЙ СЛУЧАЙ: отправка не прошла — отказ, наружу не уехало ничего"
    else
        echo "  ПЛОХО упавшая отправка не дала отказа: код $RC, ${OUT:0:100}"; ok=0
    fi
    # Права вернулись: повтор обязан ДОЖАТЬ тот же релиз — тем же номером.
    chmod -R u+w "$T/повтор/удалённый.git"
    OUT=$(proba_publ "$T/повтор"); RC=$?
    TEGI_POVTOR=$(git -C "$T/повтор/удалённый.git" tag -l 'v*' | tr '\n' ' ')
    VERS_POVTOR=$(tr -d '[:space:]' < "$T/повтор/сборка/VERSION" 2>/dev/null)
    if [ "$RC" = 0 ] && [ "$(kommitov "$T/повтор/удалённый.git")" -ge 1 ] \
       && grep -q "v$VERS_POVTOR" <<< "$TEGI_POVTOR"; then
        echo "  ок    БОЛЬНОЙ СЛУЧАЙ: повтор после упавшей отправки дожал релиз v$VERS_POVTOR"
    else
        echo "  ПЛОХО повтор не отправил: код $RC, коммитов $(kommitov "$T/повтор/удалённый.git"), теги «$TEGI_POVTOR», версия «$VERS_POVTOR», ${OUT:0:90}"; ok=0
    fi

    # БОЛЬНОЙ: публиковать нечего — в пакете с прошлого релиза ни одного
    # изменения. Второй прогон обязан промолчать, а не выпустить призрачный
    # релиз с новым номером и строкой «Изменений: 0» (ревью кода, R-3).
    proba_dvor "$T/призрак"
    proba_publ "$T/призрак" >/dev/null 2>&1
    TEGI_BYLO=$(git -C "$T/призрак/удалённый.git" tag -l 'v*' | tr '\n' ' ')
    BYLO=$(kommitov "$T/призрак/удалённый.git")
    OUT=$(proba_publ "$T/призрак"); RC=$?
    TEGI_STALO=$(git -C "$T/призрак/удалённый.git" tag -l 'v*' | tr '\n' ' ')
    if [ "$RC" = 0 ] && [ "$(kommitov "$T/призрак/удалённый.git")" = "$BYLO" ] \
       && [ "$TEGI_STALO" = "$TEGI_BYLO" ] \
       && grep -q 'публиковать нечего' <<< "$OUT"; then
        echo "  ок    БОЛЬНОЙ СЛУЧАЙ: изменений нет — второго релиза не выпущено (теги $TEGI_STALO)"
    else
        echo "  ПЛОХО призрачный релиз: код $RC, теги было «$TEGI_BYLO» стало «$TEGI_STALO», ${OUT:0:90}"; ok=0
    fi

    # БОЛЬНОЙ: в пакете есть что выпускать, а запись простым языком не
    # написана — сверху та же, что ушла прошлым релизом. Отказ замком 6в,
    # наружу второго коммита нет.
    proba_dvor "$T/беззаписи"
    proba_publ "$T/беззаписи" >/dev/null 2>&1
    BYLO=$(kommitov "$T/беззаписи/удалённый.git")
    printf 'ещё\n' > "$T/беззаписи/пакет/новое.txt"
    git -C "$T/беззаписи/пакет" add -A
    git -C "$T/беззаписи/пакет" -c user.name=t -c user.email=t@t commit -qm ещё
    OUT=$(proba_publ "$T/беззаписи"); RC=$?
    if [ "$RC" != 0 ] && [ "$BYLO" = 1 ] && grep -q 'уже выходила' <<< "$OUT" \
       && [ "$(kommitov "$T/беззаписи/удалённый.git")" = "$BYLO" ]; then
        echo "  ок    БОЛЬНОЙ СЛУЧАЙ: релиз без новой записи простым языком — отказ, наружу не уехало"
    else
        echo "  ПЛОХО релиз без записи не остановлен: код $RC, коммитов было $BYLO, ${OUT:0:120}"; ok=0
    fi
}

selftest_cut_push() {
    # БОЛЬНОЙ: отправка выпуска оборвалась (22.12, v0.23.8): в сборке остались неотправленные
    # коммит, подписанный тег и секция CHANGELOG. Следующий ход с той же записью — не повтор:
    # «вышедшее» — опубликованное, запись не выходила, выпуск уезжает тем же номером одним
    # коммитом поверх опубликованного, и журнал называет и новое изменение пакета.
    proba_dvor "$T/оборвано"
    proba_publ "$T/оборвано" >/dev/null 2>&1
    printf 'ещё\n' > "$T/оборвано/пакет/новое.txt"
    proba_zapis "$T/оборвано" "Выпуск 0.1.1: второй"
    git -C "$T/оборвано/пакет" add -A
    git -C "$T/оборвано/пакет" -c user.name=t -c user.email=t@t commit -qm 'первое-до-обрыва'
    chmod -R a-w "$T/оборвано/удалённый.git"
    proba_publ "$T/оборвано" >/dev/null 2>&1
    chmod -R u+w "$T/оборвано/удалённый.git"
    SLED=$(git -C "$T/оборвано/сборка" rev-list --count master)
    printf 'ещё два\n' > "$T/оборвано/пакет/второе.txt"
    git -C "$T/оборвано/пакет" add -A
    git -C "$T/оборвано/пакет" -c user.name=t -c user.email=t@t commit -qm 'второе-после-обрыва'
    OUT=$(proba_publ "$T/оборвано"); RC=$?
    if [ "$RC" = 0 ] && [ "$SLED" = 2 ] && [ "$(kommitov "$T/оборвано/удалённый.git")" = 2 ] \
       && [ "$(git -C "$T/оборвано/удалённый.git" show master:VERSION 2>/dev/null)" = 0.1.1 ] \
       && [ "$(git -C "$T/оборвано/удалённый.git" rev-parse -q --verify 'v0.1.1^{commit}')" \
            = "$(git -C "$T/оборвано/удалённый.git" rev-parse master)" ] \
       && git -C "$T/оборвано/удалённый.git" show master:CHANGELOG.md | grep -q 'второе-после-обрыва'; then
        echo "  ок    БОЛЬНОЙ СЛУЧАЙ: след оборванной отправки снят — выпуск v0.1.1 уехал одним коммитом, тег на нём, журнал полный"
    else
        echo "  ПЛОХО оборванная отправка заперла выпуск: код $RC, след $SLED, коммитов $(kommitov "$T/оборвано/удалённый.git"), $(printf '%s' "$OUT" | grep -m2 'ОТКАЗ' | tr '\n' ' ')"; ok=0
    fi
    # Тот же обрыв, но HEAD сборки уже возвращён на опубликованное руками (22.12): остался лишь
    # местный тег v0.1.1, которого нет у удалённого. Он — след, а не выпуск: снимается, выпуск
    # уезжает. Опубликованный тег v0.1.0 остаётся на месте.
    proba_dvor "$T/тег"
    proba_publ "$T/тег" >/dev/null 2>&1
    V010=$(git -C "$T/тег/сборка" rev-parse v0.1.0)
    printf 'ещё\n' > "$T/тег/пакет/новое.txt"
    proba_zapis "$T/тег" "Выпуск 0.1.1: второй"
    git -C "$T/тег/пакет" add -A
    git -C "$T/тег/пакет" -c user.name=t -c user.email=t@t commit -qm 'первое-до-обрыва'
    chmod -R a-w "$T/тег/удалённый.git"
    proba_publ "$T/тег" >/dev/null 2>&1
    chmod -R u+w "$T/тег/удалённый.git"
    git -C "$T/тег/сборка" reset -q --soft jig/master
    MESTNYJ=$(git -C "$T/тег/сборка" tag -l v0.1.1)
    OUT=$(proba_publ "$T/тег"); RC=$?
    if [ "$RC" = 0 ] && [ "$MESTNYJ" = v0.1.1 ] \
       && [ "$(git -C "$T/тег/удалённый.git" rev-parse -q --verify 'v0.1.1^{commit}')" \
            = "$(git -C "$T/тег/удалённый.git" rev-parse master)" ] \
       && [ "$(git -C "$T/тег/сборка" rev-parse v0.1.0)" = "$V010" ]; then
        echo "  ок    БОЛЬНОЙ СЛУЧАЙ: местный неотправленный тег при HEAD на опубликованном — снят, выпуск v0.1.1 уехал, v0.1.0 цел"
    else
        echo "  ПЛОХО местный неотправленный тег запер выпуск: код $RC, тег «$MESTNYJ», $(printf '%s' "$OUT" | grep -m2 'ОТКАЗ\|тег' | tr '\n' ' ')"; ok=0
    fi
}

selftest_check_mode() {
    # ЗАМОК 6в В «--проверка»: заметки и номер выпуска судятся ДО кнопки — правка заметок
    # после «Да» сдвигает пакет и сжигает кнопку.
    # Стенд — копия двери со своим паспортом; судья согласия подставной и оставляет след.
    # Временное стенда — в своём TMPDIR: проба видит, убрано ли оно.
    proba_stend() { # $1=двор $2=тело deploy_guard.py, дальше — доводы двери → вывод и rc
        local d="$1" s="$1/стенд" telo="$2" f
        shift 2
        mkdir -p "$s/scripts" "$d/tmp"
        cp "$SCRIPTS_REAL/publish.sh" "$s/scripts/publish.sh"
        ln -s "$SCRIPTS_REAL/lib" "$s/scripts/lib"
        # Дверь подключает судью среза рядом с собой.
        ln -s "$SCRIPTS_REAL/judge-slice.sh" "$s/scripts/judge-slice.sh"
        for f in build-public.py version.py check-release-notes.py; do ln -s "$SCRIPTS_REAL/$f" "$s/scripts/$f"; done
        printf '%s\n' "$telo" > "$s/scripts/deploy_guard.py"
        { cat "$d/паспорт.conf"; printf 'STARTER_DIR="%s"\n' "$d/пакет"; } > "$s/install.conf"
        cp "$d/харнес.conf" "$s/harness.conf"
        TMPDIR="$d/tmp" HARNESS_DOOR_STAND_HOME="$s" bash "$s/scripts/publish.sh" "$@" 2>&1; echo "rc=$?"
    }
    read -r -d '' SUDYA_NET <<'PY' || true
import pathlib, sys
(pathlib.Path(__file__).resolve().parents[2] / "согласие-звали").touch()
print("согласия нет (подставной судья)")
sys.exit(1)
PY
    proba_proverki() { proba_stend "$1" "$SUDYA_NET" --проверка; }
    proba_dvor "$T/номер" "Выпуск 0.2.0: не тот номер"
    OUT=$(proba_proverki "$T/номер")
    # Чек-лист идёт первым шагом и спрашивает согласие без просьбы кнопки (судья стенда лишь
    # оставляет след) — след согласия здесь не судится, судится отказ до ворот с обоими номерами.
    if grep -q 'номер выпуска: v0.1.0' <<< "$OUT" && grep -q 'замок 6в — .*0\.2\.0.*v0\.1\.0' <<< "$OUT" \
       && ! grep -q 'rc=0' <<< "$OUT"; then
        echo "  ок    БОЛЬНОЙ СЛУЧАЙ: --проверка: запись называет не тот номер — красный 6в с обоими номерами, до кнопки"
    else echo "  ПЛОХО номер в заметках не сверен до кнопки: $(printf '%s' "$OUT" | tail -4 | tr '\n' ' ')"; ok=0; fi
    # Манифест прошлого выпуска в общем каталоге сборки — опора строки «меняются
    # личность/стандарты» в просьбе кнопки: ранний суд обязан его не тронуть.
    proba_manifest() { # $1=двор: кладёт манифест «прошлого выпуска» в каталог сборки с меткой
        mkdir -p "$1/сборка/harness/self"
        : > "$1/сборка/.публичная-сборка"
        printf 'прошлый выпуск  harness/self/core.json\n' > "$1/сборка/harness/self/MANIFEST.sha256"
        cp "$1/сборка/harness/self/MANIFEST.sha256" "$1/манифест-до"
    }
    sborka_ne_tronuta() { # $1=двор → 0, если в каталоге сборки только метка и манифест-до, временное убрано
        cmp -s "$1/сборка/harness/self/MANIFEST.sha256" "$1/манифест-до" \
            && [ "$(find "$1/сборка" -type f | wc -l)" = 2 ] && [ -z "$(ls -A "$1/tmp")" ]
    }
    proba_dvor "$T/проверка"
    proba_manifest "$T/проверка"
    OUT=$(proba_proverki "$T/проверка")
    if grep -q 'номер выпуска: v0.1.0' <<< "$OUT" \
       && grep -q 'замок 6в · заметки выпуска простым языком есть' <<< "$OUT" \
       && [ -e "$T/проверка/согласие-звали" ]; then
        echo "  ок    --проверка: заметки и номер судятся до кнопки, затем спрашивается согласие"
    else echo "  ПЛОХО --проверка не судит заметки до кнопки: $(printf '%s' "$OUT" | tail -4 | tr '\n' ' ')"; ok=0; fi
    if sborka_ne_tronuta "$T/проверка"; then
        echo "  ок    БОЛЬНОЙ СЛУЧАЙ: ранний суд заметок собирает во временном — манифест прошлого выпуска цел, временное убрано"
    else echo "  ПЛОХО ранний суд тронул общий каталог сборки или не убрал временное: $(find "$T/проверка/сборка" "$T/проверка/tmp" -maxdepth 3 | head -5 | tr '\n' ' ')"; ok=0; fi

    # Ранняя сборка упала — отказ сразу, с причиной, до кнопки.
    proba_dvor "$T/несборка"
    printf 'исключить: [\n' > "$T/несборка/пакет/harness/config/public-build.yaml"
    git -C "$T/несборка/пакет" -c user.name=t -c user.email=t@t commit -qam "сломанный конфиг сборки"
    OUT=$(proba_proverki "$T/несборка")
    if grep -q 'замок 4 (сборка) — сборка не прошла' <<< "$OUT" && grep -q 'rc=1' <<< "$OUT"; then
        echo "  ок    БОЛЬНОЙ СЛУЧАЙ: ранняя сборка упала — отказ с причиной до кнопки"
    else echo "  ПЛОХО упавшая ранняя сборка не отказала: $(printf '%s' "$OUT" | tail -3 | tr '\n' ' ')"; ok=0; fi
}

selftest_live_run() {
    # БОЕВОЙ ХОД держит замок очереди, пока зовёт ворота: подставной судья согласия сам
    # пробует замок и оставляет потомка, переживающего публикацию. После выхода очередь
    # берёт замок сразу.
    read -r -d '' SUDYA_ZAMOK <<'PY' || true
import fcntl, pathlib, subprocess, sys
двор = pathlib.Path(__file__).resolve().parents[2]
(двор / "согласие-звали").touch()
сирота = subprocess.Popen(["sleep", "30"], start_new_session=True, close_fds=False,
                          stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
(двор / "сирота").write_text(str(сирота.pid))
with open(двор / "merge-queue.lock", "a") as замок:
    try:
        fcntl.flock(замок, fcntl.LOCK_EX | fcntl.LOCK_NB)
        print("замок очереди свободен (подставной судья)")
    except BlockingIOError:
        print("замок очереди держится (подставной судья)")
sys.exit(1)
PY
    proba_dvor "$T/боевой"
    proba_manifest "$T/боевой"
    OUT=$(proba_stend "$T/боевой" "$SUDYA_ZAMOK")
    AFTER_RUN=$(queue_takes_lock "$T/боевой" >/dev/null 2>&1; echo $?)
    kill "$(cat "$T/боевой/сирота" 2>/dev/null)" 2>/dev/null
    if grep -q 'замок очереди держится' <<< "$OUT" && [ "$AFTER_RUN" = 0 ]; then
        echo "  ок    боевой ход: ворота зовутся под замком очереди, после выхода замок свободен при живом потомке"
    else echo "  ПЛОХО боевой ход и замок очереди: take_lock после выхода $AFTER_RUN; $(printf '%s' "$OUT" | tail -3 | tr '\n' ' ')"; ok=0; fi
    if sborka_ne_tronuta "$T/боевой"; then
        echo "  ок    боевой ход до кнопки не трогает общий каталог сборки"
    else echo "  ПЛОХО боевой ход тронул каталог сборки до кнопки"; ok=0; fi

    # Предел ожидания очереди не целый — отказ «не настроено», а не синтаксическая ошибка bash.
    proba_dvor "$T/предел"
    printf 'MERGE_QUEUE_WAIT_MIN="0.5"\n' >> "$T/предел/харнес.conf"
    OUT=$(proba_stend "$T/предел" "$SUDYA_NET")
    if grep -q 'MERGE_QUEUE_WAIT_MIN=«0.5».*целое число минут' <<< "$OUT" && grep -q 'rc=2' <<< "$OUT" \
       && ! grep -qi 'syntax\|синтакс' <<< "$OUT" && [ ! -e "$T/предел/согласие-звали" ]; then
        echo "  ок    БОЛЬНОЙ СЛУЧАЙ: дробный предел ожидания очереди — понятный отказ, кнопку не просили"
    else echo "  ПЛОХО дробный предел очереди: $(printf '%s' "$OUT" | tail -3 | tr '\n' ' ')"; ok=0; fi
}
