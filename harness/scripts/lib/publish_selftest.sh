#!/usr/bin/env bash
# shellcheck shell=bash
# Часть scripts/publish.sh — самотест: порядок случаев, отказы без настройки, история, дворы проб и двери замков 1 и 3.
# Случаи делят счёт ok, каталог дворов T и помощников proba_*: порядок в selftest_all — часть договора.

selftest_all() { # код выхода двери: 0 — зелёный
    ok=1
    # Ход поезда ниже идёт в этом же процессе, а паспорт машины уже загружен: с её RUNNER_KINDS
    # выбор ушёл бы на настоящий runner с sha двора. Стенды двери читают свой паспорт.
    RUNNER_KINDS=""
    RELEASE_DIR=0   # папку версии включает свой случай, а не настройка машины
    # Имя файла замка знает один модуль; пробы ниже берут его отсюда.
    MERGE_QUEUE_LOCK_NAME="$(basename "$(python3 -I "$SCRIPTS_REAL/lib/queue_lock.py" path .)")"
    selftest_refusals
    selftest_history
    selftest_yards
    selftest_gates_waiver
    selftest_statuses_waiver
    selftest_queue_lock
    selftest_seals
    selftest_release
    selftest_release_folder
    selftest_typical
    selftest_push_refusals
    selftest_cut_push
    selftest_check_mode
    selftest_live_run
    selftest_train_yard
    selftest_train_choice
    selftest_train_slice
    selftest_slice_consent
    selftest_train_locks
    selftest_train_journal
    selftest_whole_train_yard
    selftest_whole_train

    # Под pipefail текст из printf трубой в grep -q — ложно красная проверка: grep
    # выходит на первом совпадении, printf ловит SIGPIPE, труба — 141 (8 из 3000
    # в воротах поезда без вины кода). Текст — через <<<.
    TRUBA=$(grep -nE 'printf [^|]*[|] *grep -[a-zA-Z]*q' "$SCRIPTS_REAL"/lib/publish_selftest*.sh || true)
    if [ -z "$TRUBA" ]; then
        echo "  ок    проверки самотеста кормят grep -q через <<<, не трубой — нет ложных 141 под pipefail"
    else echo "  ПЛОХО проверки самотеста кормят grep -q трубой (SIGPIPE → 141): $(head -3 <<< "$TRUBA" | tr '\n' ' ')"; ok=0; fi

    PUTEJ=$(cat "$SCRIPTS_REAL"/lib/publish_selftest*.sh | grep -c '^\s*echo "  ок    ' || true)
    [ "$ok" = 1 ] && { echo "САМОТЕСТ ПРОЙДЕН: $PUTEJ путей, первым — больной случай"; exit 0; }
    echo "САМОТЕСТ ПРОВАЛЕН"; exit 1
}

selftest_refusals() {
    # БОЛЬНОЙ СЛУЧАЙ первым: несуществующая ветка обязана дать отказ, а не
    # молчаливый успех — «опубликовано» без публикации хуже, чем отказ.
    # Пустые переменные окружения проба создать НЕ может: скрипт читает
    # harness.conf и перезаписывает их. Условие создаётся пустым конфигом —
    # иначе проба судит машину, а не код (она молча падала до 11.09.2026).
    # Паспорт задан, а ветки пусты: условие пробы — ИМЕННО незаданные ветки.
    # Прежде проба подавала пустой конфиг целиком, и после снятия умолчания
    # пути скрипт честно отказывал раньше — про PROJECT_DIR (12.09.2026).
    # Дверь берёт паспорт рядом с СОБОЙ, а не из окружения: стенд кладёт КОПИЮ двери в
    # свой каталог, и паспорт стенда ей даёт HARNESS_DOOR_STAND_HOME (как у drop-database.sh).
    STEND=$(mktemp -d); mkdir -p "$STEND/scripts"
    cp "$SCRIPTS_REAL/publish.sh" "$STEND/scripts/publish.sh"
    ln -s "$SCRIPTS_REAL/lib" "$STEND/scripts/lib"
    ln -s "$SCRIPTS_REAL/judge-slice.sh" "$STEND/scripts/judge-slice.sh"
    PUSTOJ_KONFIG="$STEND/install.conf"
    printf 'PROJECT_DIR="%s"\nPUBLIC_BRANCH=""\n' "$(mktemp -d)" > "$PUSTOJ_KONFIG"
    OUT=$(HARNESS_DOOR_STAND_HOME="$STEND" bash "$STEND/scripts/publish.sh" --проверка 2>&1); RC=$?
    if [ "$RC" = 2 ] && grep -q "PUBLIC_BRANCH" <<< "$OUT"; then
        echo "  ок    БОЛЬНОЙ СЛУЧАЙ: ветки не заданы — отказ с внятной причиной"
    else
        echo "  ПЛОХО ветки не заданы: код $RC, ответ: ${OUT:0:120}"; ok=0
    fi
    # БОЛЬНОЙ СЛУЧАЙ: часть самотеста пуста — чтение её не ловит, и --selftest уходил в боевой ход.
    # Ветки в паспорте стенда пусты: и сломанная дверь дальше «не настроено» не пройдёт.
    rm "$STEND/scripts/lib"; cp -r "$SCRIPTS_REAL/lib" "$STEND/scripts/lib"
    : > "$STEND/scripts/lib/publish_selftest.sh"
    OUT=$(HARNESS_DOOR_STAND_HOME="$STEND" bash "$STEND/scripts/publish.sh" --selftest 2>&1); RC=$?
    if [ "$RC" = 1 ] && grep -q 'selftest_all не довела до выхода' <<< "$OUT" && ! grep -q 'не настроено' <<< "$OUT"; then
        echo "  ок    БОЛЬНОЙ СЛУЧАЙ: часть самотеста пуста — отказ, а не боевой ход"
    else
        echo "  ПЛОХО пустая часть самотеста: код $RC, ответ: ${OUT:0:120}"; ok=0
    fi
    # БОЛЬНОЙ СЛУЧАЙ: паспорта нет вовсе. Прежде здесь стоял наш путь
    # умолчанием — скрипт брался публиковать ЧУЖУЮ установку как свою.
    : > "$PUSTOJ_KONFIG"
    OUT=$(HARNESS_DOOR_STAND_HOME="$STEND" bash "$STEND/scripts/publish.sh" --проверка 2>&1); RC=$?
    rm -rf "$STEND"
    if [ "$RC" != 0 ] && grep -q "PROJECT_DIR" <<< "$OUT"; then
        echo "  ок    БОЛЬНОЙ СЛУЧАЙ: без паспорта отказ вслух, а не чужой каталог"
    else
        echo "  ПЛОХО без паспорта: код $RC, ответ: ${OUT:0:120}"; ok=0
    fi
}

selftest_history() {
    # БОЛЬНОЙ СЛУЧАЙ 2: сегодняшние задачи лежат в статусе test — замок обязан
    # их назвать. Прежняя редакция читала историю ПАКЕТА, где трейлеров нет, и
    # молча отвечала «всё проверено».
    # Смысл пробы — ЧТЕНИЕ ИСТОРИИ: замок обязан брать id задач из истории
    # ПРОЕКТА (там трейлеры Dev-Map), а не пакета, где их ноль. Прежняя
    # редакция судила по тому, остались ли в живой карте непроверенные
    # задачи, — и 14.09.2026 покраснела ровно потому, что их закрыли: проба
    # совпадала с состоянием машины вместо того, чтобы создавать своё условие.
    # Проба СТРОИТ свою историю: репозиторий, два коммита, трейлер в одном.
    # Прежняя редакция считала трейлеры за сутки в ЖИВОЙ истории машины и
    # 21.09.2026 покраснела на исправном коде — с 14.09 коммитов не было.
    ISTORIYA_DVOR=$(mktemp -d)
    (
        cd "$ISTORIYA_DVOR" || exit 1
        git init -q . && git config user.email проба@проба && git config user.name проба
        echo первый > a.txt && git add a.txt
        git commit -q -m "без трейлера"
        echo второй > b.txt && git add b.txt
        printf 'с трейлером\n\nDev-Map: hr.проба-чтения-истории\n' | git commit -q -F -
    ) >/dev/null 2>&1
    NASHLI=$(PROJECT_DIR="$ISTORIYA_DVOR" ids_iz_istorii "")
    if [ "$NASHLI" = "hr.проба-чтения-истории" ]; then
        echo "  ок    БОЛЬНОЙ СЛУЧАЙ: трейлер из истории ПРОЕКТА прочитан (своё условие, не живая машина)"
    else
        echo "  ПЛОХО замок не читает трейлер Dev-Map из истории: вышло «$NASHLI»"; ok=0
    fi
    # Коммит без трейлера в тот же счёт не идёт: иначе «прочитали» нельзя
    # отличить от «нашли что попало».
    if [ "$(PROJECT_DIR="$ISTORIYA_DVOR" ids_iz_istorii "" | grep -c .)" = 1 ]; then
        echo "  ок    коммит без трейлера в счёт не идёт"
    else
        echo "  ПЛОХО коммит без трейлера попал в счёт"; ok=0
    fi
    # Поезд судит замок 3 до СРЕЗА проекта: задача, влитая после среза, едет следующим поездом.
    DO_SREZA=$(git -C "$ISTORIYA_DVOR" rev-parse HEAD~1)
    printf 'lines: []\n' > "$ISTORIYA_DVOR/dev-map.yaml"
    if [ -z "$(PROJECT_DIR="$ISTORIYA_DVOR" TRAIN_SLICE_PROJECT="$DO_SREZA" непроверенные_с "")" ] \
       && [ -n "$(PROJECT_DIR="$ISTORIYA_DVOR" TRAIN_SLICE_PROJECT="" непроверенные_с "")" ]; then
        echo "  ок    БОЛЬНОЙ СЛУЧАЙ: поезд — замок 3 читает трейлеры до среза проекта, не до HEAD"
    else
        echo "  ПЛОХО поезд: замок 3 судит трейлер, влитый после среза проекта"; ok=0
    fi
    # ОТКАЗ git ≠ пустая история: замок, прочитавший отказ как чистоту, выпустил
    # бы наружу непроверенное.
    PROJECT_DIR="$ISTORIYA_DVOR/нет-такого" ids_iz_istorii "" >/dev/null 2>&1
    if [ $? = 2 ]; then
        echo "  ок    БОЛЬНОЙ СЛУЧАЙ: git отказал — код 2, а не пустота"
    else
        echo "  ПЛОХО отказ git прочитан как пустая история"; ok=0
    fi
    OTKAZ_VYVOD=$(PROJECT_DIR="$ISTORIYA_DVOR/нет-такого" непроверенные_с "")
    if [ "$OTKAZ_VYVOD" = "ОТКАЗ-ИСТОРИИ" ]; then
        echo "  ок    отказ доходит до читателя словом, а не молчанием"
    else
        echo "  ПЛОХО отказ истории не дошёл до читателя: «$OTKAZ_VYVOD»"; ok=0
    fi
    rm -rf "$ISTORIYA_DVOR"
    # БОЛЬНОЙ СЛУЧАЙ 3: разбор статусов витрины судится своим самотестом —
    # тем же файлом, который зовёт замок, а не его копией здесь.
    if python3 -I "$SCRIPTS_REAL/vitrina_status.py" --selftest | tail -1 \
       | grep -q "САМОТЕСТ ПРОЙДЕН"; then
        echo "  ок    разбор статусов витрины: «принято» не держит, «test» держит"
    else
        echo "  ПЛОХО самотест разбора статусов витрины не прошёл"; ok=0
    fi
    # БОЛЬНОЙ СЛУЧАЙ 4: разбор названий упал — владельцу всё равно уходят номера карточек, а не
    # пустой хвост «…тобой, » (весть «публикую по твоему слову» без списка непроверенного — И-4).
    NAZV_DVOR=$(mktemp -d); mkdir -p "$NAZV_DVOR/lib"
    printf 'raise SystemExit(1)\n' > "$NAZV_DVOR/lib/release_draft.py"
    NAZV_VYVOD=$(printf 'hr.x (статус test)\n' | SCRIPTS_REAL="$NAZV_DVOR" PROJECT_DIR="$NAZV_DVOR" nazvaniya_neproverennyh 2>/dev/null || true)
    if grep -q 'hr.x' <<< "$NAZV_VYVOD"; then
        echo "  ок    разбор названий упал — владельцу уходят номера карточек, хвост не пуст"
    else
        echo "  ПЛОХО разбор названий упал, а хвост вести пуст: «$NAZV_VYVOD»"; ok=0
    fi
    rm -rf "$NAZV_DVOR"
    # Далёкое будущее: задач нет — и замок обязан молчать, а не выдумывать.
    if [ -z "$(непроверенные_с "$(date -d '1 day' +%Y-%m-%dT%H:%M:%S)")" ]; then
        echo "  ок    задач после момента нет — замок молчит"
    else
        echo "  ПЛОХО замок нашёл задачи в будущем"; ok=0
    fi
}

selftest_yards() {
    # ── пути публикации СБОРКИ: подставной пакет и подставной удалённый ──
    # Улика «push не звался» — состояние удалённого репозитория, а не
    # подставной git в PATH: подставной git сломал бы и саму сборку, и проба
    # судила бы свою заглушку вместо кода (правило смены 12.09.2026).
    T=$(mktemp -d)
    proba_dvor() {  # готовит подставные пакет, удалённый и конфиги; печатает каталог
        local dvor="$1"
        mkdir -p "$dvor/пакет/harness/config" "$dvor/пакет/harness/память" \
                 "$dvor/пакет/harness/шаблоны-задач" "$dvor/сборка"
        printf '# харнес\n@STATE.md\n' > "$dvor/пакет/harness/CLAUDE.md"
        printf 'состояние\n' > "$dvor/пакет/harness/STATE.md"
        printf '# ТОН\nзамер речи\n' > "$dvor/пакет/harness/память/TONE.md"
        printf '# ТОН\n\n<!-- потолки: мягкий=700 жёсткий=1500 -->\n' \
            > "$dvor/пакет/harness/шаблоны-задач/ТОН-заготовка.md"
        printf 'исключить: []\nзаменить_шаблоном:\n  harness/память/TONE.md: harness/шаблоны-задач/ТОН-заготовка.md\nобезличить_ключи: [PROJECT_DIR]\nоставить: [harness/CLAUDE.md]\n' \
            > "$dvor/пакет/harness/config/public-build.yaml"
        : > "$dvor/пакет/ЧТО-НОВОГО.md"
        proba_zapis "$dvor" "${2:-Выпуск 0.1.0: первый}"
        git -C "$dvor/пакет" init -q -b master
        git -C "$dvor/пакет" add -A
        git -C "$dvor/пакет" -c user.name=t -c user.email=t@t commit -qm проба
        git init -q --bare "$dvor/удалённый.git"
        git -C "$dvor/пакет" remote add jig "$dvor/удалённый.git"
        printf 'PROJECT_DIR="%s"\nAGENT_USER="подставной"\nLOG_DIR="%s"\nPROJECT_NAME="Подставной"\nTG_CHAT_ID="100000001"\nPRODUCT_DIR="tovar"\n' \
            "$PROJECT_DIR" "$dvor" > "$dvor/паспорт.conf"
        # Подпись тега (П10): у двора свой ключ, паспорт его называет; настоящего ключа проба не касается.
        ssh-keygen -q -t ed25519 -N "" -C proba -f "$dvor/ключ-выпуска" < /dev/null
        printf 'RELEASE_SIGNING_KEY_FILE="%s"\n' "$dvor/ключ-выпуска" >> "$dvor/паспорт.conf"
        printf 'PUBLIC_REMOTE="jig"\nPUBLIC_BRANCH="master"\nPUBLIC_BUILD_DIR="%s"\nPUBLIC_COMMIT_NAME="проба-харнес"\nPUBLIC_COMMIT_EMAIL="proba@harness.local"\n' \
            "$dvor/сборка" > "$dvor/харнес.conf"
        # Подставной судья типовой копии (замок 6г): код — из файла typical-rc двора,
        # доводы — в typical-args; настоящий стенд весит гигабайт и идёт своей пробой.
        printf '#!/usr/bin/env python3\nimport sys, pathlib\nd = pathlib.Path(%s)\n"--повтор-красных" in sys.argv and sys.exit(print("типовая копия: красных прошлого отказа нет (подставной)"))\n(d / "typical-args").write_text(" ".join(sys.argv[1:]) + " | прошлое: " + ",".join(sorted(p.name for p in pathlib.Path(sys.argv[2]).iterdir())) + " | новое VERSION: " + ((pathlib.Path(sys.argv[4]) / "VERSION").read_text().strip() if (pathlib.Path(sys.argv[4]) / "VERSION").is_file() else "нет"))\nrc =int((d / "typical-rc").read_text()) if (d / "typical-rc").exists() else 0\nprint("типовая копия: новая красная «изоляция tmux»: свой файл копии" if rc else "типовая копия: новых красных нет (подставной)")\nsys.exit(rc)\n' \
            "'$dvor'" > "$dvor/typical-stub.py"
    }
    proba_zapis() {  # $1=двор $2=название: новая запись простым языком СВЕРХУ заметок
        local fajl="$1/пакет/ЧТО-НОВОГО.md" staroe
        staroe=$(cat "$fajl")
        printf '# Что нового\n\n## 2026-10-24 — %s\n\n### Исправлено\n\n- Сессия больше не обрывается.\n\n### Что изменилось для вас\n\n- Ничего делать не нужно.\n\n%s\n' \
            "$2" "${staroe#\# Что нового}" > "$fajl"
    }
    proba_publ() {  # запускает публикацию сборки в подставном дворе
        # ПОДОБОЛОЧКА: присваивания перед вызовом ФУНКЦИИ остаются в оболочке
        # после возврата, и дворы протекали друг в друга — проба, забывшая
        # задать переменную, зеленела на наследстве соседней.
        local dvor="$1"
        (
            PACKAGE_DIR="$dvor/пакет" PUBLIC_BUILD_DIR="$dvor/сборка" \
            PUBLIC_REMOTE=jig PUBLIC_BRANCH=master \
            PUBLIC_COMMIT_NAME="проба-харнес" PUBLIC_COMMIT_EMAIL="proba@harness.local" \
            PUBLIC_PASPORT="$dvor/паспорт.conf" TYPICAL_COPY_CHECK="$dvor/typical-stub.py" \
            HARNESS_INSTALL_CONF="$dvor/паспорт.conf" \
            LOG_DIR="$dvor" PROJECT_DIR="$PROJECT_DIR" опубликовать_сборку 2>&1
        )
    }
    kommitov() { git -C "$1" rev-list --count master 2>/dev/null || echo 0; }
}

selftest_gates_waiver() {
    # ДВЕРЬ ЗАМКА 1: пропуск полного прогона по слову владельца. Двор — подставной
    # проект с заглушками ворот: проба судит выбор прогона, а не сами ворота.
    proba_vorota() { # $1=двор $2=запись (json или пусто) → печатает вывод замка
        local d="$1"
        mkdir -p "$d/проект/scripts" "$d/проект/harness/config" "$d/лог"
        # Быстрая дверь открывается, только если скан секретов в составе быстрых ворот.
        printf 'checks:\n  - name: секреты\n    cmd: bash scripts/check-secrets.sh "$ROOT"\n' \
            > "$d/проект/harness/config/gates-hackathon.yaml"
        printf '#!/bin/sh\necho "gates $*" >> "%s/звали"\n' "$d" > "$d/проект/scripts/gates.sh"
        printf '#!/bin/sh\necho "secrets" >> "%s/звали"\n' "$d" > "$d/проект/scripts/check-secrets.sh"
        printf 'open("%s/звали","a").write("build\\n")\n' "$d" > "$d/проект/scripts/build-public.py"
        [ -n "$2" ] && printf '%s' "$2" > "$d/лог/publish-gates-waiver.json"
        ( PROJECT_DIR="$d/проект" zamok_vorot "$d/лог" "$d/проект/scripts" 2>&1 ); echo "rc=$?"
    }
    zapis_propuska() { # $1=выдана-смещение $2=до-смещение (сек от сейчас)
        local n; n=$(date +%s)
        printf '{"слово":"без прогона полного","id_входящего":"1793351076.532892567","причина":"проба","выдана":%s,"до":%s}' \
            "$((n+$1))" "$((n+$2))"
    }
    OUT=$(proba_vorota "$T/в1" ""); if grep -q 'rc=0' <<< "$OUT" \
       && grep -qx 'gates ' "$T/в1/звали" && ! grep -q -- 'хакатон' "$T/в1/звали"; then
        echo "  ок    ворота без записи о пропуске — полный прогон, как раньше"
    else echo "  ПЛОХО без записи не полный прогон: ${OUT:0:150}"; ok=0; fi
    OUT=$(proba_vorota "$T/в2" "$(zapis_propuska -60 3600)"); if grep -q 'rc=0' <<< "$OUT" \
       && grep -q 'gates --хакатон' "$T/в2/звали" && ! grep -q secrets "$T/в2/звали" \
       && grep -q build "$T/в2/звали" && grep -q 'ворота пропущены по слову владельца «без прогона полного»' "$T/в2/лог/publish.log"; then
        echo "  ок    запись о пропуске — быстрое подмножество и строка в журнале публикации"
    else echo "  ПЛОХО запись о пропуске не открыла быструю дверь: ${OUT:0:150}"; ok=0; fi
    # Просроченная запись — записи нет: полный прогон, как без неё, а не отказ.
    OUT=$(proba_vorota "$T/в3" "$(zapis_propuska -7200 -60)"); if grep -q 'rc=0' <<< "$OUT" \
       && grep -q 'пропуск ворот просрочен (до .*) — как нет пропуска' <<< "$OUT" \
       && ! grep -q 'ОТКАЗ' <<< "$OUT" \
       && grep -qx 'gates ' "$T/в3/звали" && ! grep -q -- 'хакатон' "$T/в3/звали"; then
        echo "  ок    БОЛЬНОЙ СЛУЧАЙ: просроченная запись о пропуске — полный прогон, не отказ"
    else echo "  ПЛОХО просроченная запись: ${OUT:0:150}"; ok=0; fi
    OUT=$(proba_vorota "$T/в4" "$(zapis_propuska -60 999999)"); if grep -q 'rc=1' <<< "$OUT" \
       && grep -q 'срок' <<< "$OUT" && [ ! -e "$T/в4/звали" ]; then
        echo "  ок    БОЛЬНОЙ СЛУЧАЙ: запись без конечного срока (дольше 6 часов) — не дверь"
    else echo "  ПЛОХО запись без срока пропущена: ${OUT:0:150}"; ok=0; fi
    OUT=$(proba_vorota "$T/в5" '{"слово":"","id_входящего":"1","причина":"x","выдана":1,"до":2}'); if grep -q 'rc=1' <<< "$OUT"; then
        echo "  ок    запись без цитаты владельца — не дверь"
    else echo "  ПЛОХО запись без цитаты пропущена: ${OUT:0:150}"; ok=0; fi
}

selftest_statuses_waiver() {
    # ДВЕРЬ ЗАМКА 3: та же запись пропускает статусы, владельцу уходит список.
    proba_statusy() { # $1=двор $2=запись → вывод и rc
        local d="$1"
        mkdir -p "$d/проект/scripts" "$d/лог"
        printf '#!/bin/sh\necho "$1" >> "%s/ушло"\n' "$d" > "$d/проект/scripts/tg_send.sh"
        ln -sfn "$SCRIPTS_REAL/lib" "$d/проект/scripts/lib"
        printf -- '- id: задача-а\n  title: Первая задача\n- id: задача-б\n  title: Вторая задача\n' > "$d/проект/dev-map.yaml"
        [ -n "$2" ] && printf '%s' "$2" > "$d/лог/publish-gates-waiver.json"
        ( PROJECT_DIR="$d/проект" SCRIPTS_REAL="$d/проект/scripts" CHECK_ONLY=0 propustit_statusy_po_slovu "$d/лог" $'задача-а (статус test)\nзадача-б (статус test)' 2>&1 ); echo "rc=$?"
    }
    OUT=$(proba_statusy "$T/с1" ""); if grep -q 'rc=1' <<< "$OUT" && [ ! -e "$T/с1/ушло" ]; then
        echo "  ок    БОЛЬНОЙ СЛУЧАЙ: статусы без записи о пропуске — замок 3 не снят"
    else echo "  ПЛОХО без записи статусы пропущены: ${OUT:0:150}"; ok=0; fi
    OUT=$(proba_statusy "$T/с2" "$(zapis_propuska -7200 -60)"); if grep -q 'rc=1' <<< "$OUT" && [ ! -e "$T/с2/ушло" ]; then
        echo "  ок    БОЛЬНОЙ СЛУЧАЙ: статусы с просроченной записью — замок 3 не снят"
    else echo "  ПЛОХО просроченная запись сняла статусы: ${OUT:0:150}"; ok=0; fi
    OUT=$(proba_statusy "$T/с3" "$(zapis_propuska -60 3600)"); if grep -q 'rc=0' <<< "$OUT" \
       && grep -q 'Первая задача; Вторая задача' "$T/с3/ушло" && grep -q 'статусы пропущены по слову владельца «без прогона полного»' "$T/с3/лог/publish.log"; then
        echo "  ок    запись о пропуске — статусы пропущены, список ушёл владельцу, строка в журнале"
    else echo "  ПЛОХО статусы по записи: ${OUT:0:150}"; ok=0; fi
}

selftest_queue_lock() {
    # ЗАМОК ОЧЕРЕДИ СЛИЯНИЯ: пока публикация его держит, take_lock самой очереди
    # (merge-queue.py, не копия правила) не берёт его; занятый — ожидание и отказ вслух.
    queue_takes_lock() { # $1=каталог журнала → код take_lock очереди за 1 с: 0 взяла, 8 занято
        python3 -I - "$SCRIPTS_REAL/merge-queue.py" "$1" <<'PY'
import importlib.util, sys, types
from pathlib import Path
spec = importlib.util.spec_from_file_location("queue", sys.argv[1]); queue = importlib.util.module_from_spec(spec)
spec.loader.exec_module(queue)
try:
    queue.take_lock(types.SimpleNamespace(log_dir=Path(sys.argv[2]), wait_seconds=1))[0].close()
except queue.Stop as stop:
    sys.exit(stop.code)
PY
    }
    # Чужой держатель замка держит его до знака «отпусти», а не секунды сна: под нагрузкой
    # фоновый flock брал замок позже, чем проба начинала ход, или отпускал раньше её конца.
    hold_lock() { # $1=файл замка $2=каталог знаков → возврат, когда замок взят; pid в HOLDER_PID
        rm -f "$2/держит" "$2/отпусти"
        flock -x "$1" bash -c 'touch "$1/держит"; until [ -e "$1/отпусти" ]; do sleep 0.1; done' _ "$2" &
        HOLDER_PID=$!
        until [ -e "$2/держит" ]; do sleep 0.1; done
    }
    release_held() { touch "$1/отпусти"; wait "$HOLDER_PID"; } # $1=каталог знаков
    mkdir -p "$T/очередь"
    hold_lock "$T/очередь/merge-queue.lock" "$T/очередь"
    OUT=$( (take_merge_queue_lock "$T/очередь" 1; echo "rc=$?") 2>&1 )
    if grep -q 'rc=1' <<< "$OUT" && grep -q 'очередь слияния занята, жду' <<< "$OUT" \
       && grep -q 'ОТКАЗ' <<< "$OUT"; then
        echo "  ок    БОЛЬНОЙ СЛУЧАЙ: очередь сливает — публикация ждёт и отказывает вслух по пределу"
    else echo "  ПЛОХО занятая очередь: ${OUT:0:150}"; ok=0; fi
    release_held "$T/очередь"
    # Знак «выпуск ждёт» лежит, пока публикация ждёт замок, с её живым pid, и снят после взятия.
    hold_lock "$T/очередь/merge-queue.lock" "$T/очередь"
    ( take_merge_queue_lock "$T/очередь" 600; echo "rc=$?" > "$T/очередь/итог-знака" ) >/dev/null 2>&1 &
    WAITER_PID=$!
    # Знак ждём, пока ждущий жив: вышел без знака — это и есть поломка. Предел ждущего 600 с —
    # страховка от зависания, а не часы пробы.
    until [ -s "$T/очередь/merge-queue/выпуск-ждёт" ] || ! kill -0 "$WAITER_PID" 2>/dev/null; do sleep 0.1; done
    ZNAK=$(cat "$T/очередь/merge-queue/выпуск-ждёт" 2>/dev/null)
    if [ -n "$ZNAK" ] && kill -0 "${ZNAK%% *}" 2>/dev/null; then ZNAK_ZHIV=1; else ZNAK_ZHIV=0; fi
    release_held "$T/очередь"; wait "$WAITER_PID"
    if [ "$ZNAK_ZHIV" = 1 ] && [ ! -e "$T/очередь/merge-queue/выпуск-ждёт" ] \
       && grep -qx 'rc=0' "$T/очередь/итог-знака"; then
        echo "  ок    БОЛЬНОЙ СЛУЧАЙ: публикация ждёт замок — знак «выпуск ждёт» с живым pid, после взятия снят"
    else echo "  ПЛОХО знак ожидания выпуска: «$ZNAK» жив=$ZNAK_ZHIV; после — $(ls "$T/очередь/merge-queue" 2>&1)"; ok=0; fi
    OUT=$( (take_merge_queue_lock "$T/очередь" 60 && queue_takes_lock "$T/очередь"; echo "rc=$?") 2>&1 )
    AFTER_EXIT=$(queue_takes_lock "$T/очередь" >/dev/null 2>&1; echo $?)
    if grep -q 'rc=8' <<< "$OUT" && [ "$AFTER_EXIT" = 0 ]; then
        echo "  ок    публикация держит замок очереди слияния: очередь не сливает, после выхода замок свободен"
    else echo "  ПЛОХО замок очереди: пока держит публикация — ${OUT:0:120}; после выхода — код $AFTER_EXIT"; ok=0; fi
    # Осиротевший потомок публикации (setsid, переживает её) замка не держит: обработчик
    # выхода в подоболочке не стоит, отпускает только закрытая труба держателя.
    ( take_merge_queue_lock "$T/очередь" 5 && { setsid sleep 30 & echo "$!" > "$T/очередь/сирота"; } ) >/dev/null 2>&1
    AFTER_ORPHAN=$(queue_takes_lock "$T/очередь" >/dev/null 2>&1; echo $?)
    kill "$(cat "$T/очередь/сирота" 2>/dev/null)" 2>/dev/null
    if [ -s "$T/очередь/сирота" ] && [ "$AFTER_ORPHAN" = 0 ]; then
        echo "  ок    БОЛЬНОЙ СЛУЧАЙ: потомок пережил публикацию — очередь берёт замок сразу"
    else echo "  ПЛОХО осиротевший потомок держит очередь: код take_lock $AFTER_ORPHAN"; ok=0; fi
}
