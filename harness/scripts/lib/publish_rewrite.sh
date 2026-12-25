#!/usr/bin/env bash
# shellcheck shell=bash
# Часть scripts/publish.sh — дверь переписи публичной истории.
# Только функции: доводы, замки хода, самотест и порядок стадий — в точке входа, она же подключает файл.

# Ссылки репозитория, ветки и теги: «sha ref», отсортированно. Теги — sha
# самого объекта тега, не пересечённый: аренда сверяется именно с ним.
ssylki_kopii() { # $1=репозиторий
    git -C "$1" for-each-ref --format='%(objectname) %(refname)' refs/heads refs/tags | sort
}

# Ссылки публичного удалённого по адресу; HEAD и «^{}» отбрасываются.
ssylki_udalyonnogo() { # $1=адрес → «sha ref»; код 1, если спросить не удалось
    local otvet
    otvet=$(git ls-remote "$1" 'refs/heads/*' 'refs/tags/*' 2>/dev/null) || return 1
    printf '%s\n' "$otvet" | awk 'NF == 2 && $2 !~ /\^\{\}$/ {print $1, $2}' | sort
}

# Бэкап годен, если verify проходит и из него реально разворачивается
# репозиторий: verify судит заголовок и обрезанный пакет не замечает.
proverit_bekap() { # $1=файл $2=рабочий каталог
    [ -f "$1" ] || { say "ОТКАЗ: бэкап (bundle) не найден: $1"; return 1; }
    git init -q "$2/verify" && git -C "$2/verify" bundle verify "$1" >/dev/null 2>&1 \
        || { say "ОТКАЗ: бэкап (bundle) не проходит git bundle verify: $1"; return 1; }
    git clone -q --bare "$1" "$2/clone" >/dev/null 2>&1 && git -C "$2/clone" fsck --no-dangling >/dev/null 2>&1 \
        || { say "ОТКАЗ: бэкап (bundle) не разворачивается в репозиторий — пакет внутри повреждён: $1"; return 1; }
}

# Прежняя публичная история обязана лежать в бэкапе целиком: откат из него —
# единственный путь назад.
bekap_pokryvaet() { # $1=файл $2=«sha ref» удалённого
    local golovy stroka
    golovy=$(git bundle list-heads "$1" 2>/dev/null)
    while IFS= read -r stroka; do
        grep -qxF "$stroka" <<< "$golovy" || {
            say "ОТКАЗ: в бэкапе (bundle) нет ссылки «${stroka#* }» с её нынешним sha — бэкап устарел"
            return 1; }
    done <<< "$2"
}

# Ссылки удалённого и копии должны совпадать ПО ИМЕНАМ: лишнее у удалённого
# (чужая работа) или у копии (тег, которого люди не видели) — решение человека.
sverit_imena_ssylok() { # $1=«sha ref» удалённого $2=«sha ref» копии
    local tam u_nas lishnee
    tam=$(printf '%s\n' "$1" | cut -d' ' -f2 | LC_ALL=C sort); u_nas=$(printf '%s\n' "$2" | cut -d' ' -f2 | LC_ALL=C sort)
    lishnee=$(LC_ALL=C comm -23 <(printf '%s\n' "$tam") <(printf '%s\n' "$u_nas") | paste -sd' ')
    [ -z "$lishnee" ] || { say "ОТКАЗ: на удалённом есть ссылки, которых нет в копии: $lishnee"; return 1; }
    lishnee=$(LC_ALL=C comm -13 <(printf '%s\n' "$tam") <(printf '%s\n' "$u_nas") | paste -sd' ')
    [ -z "$lishnee" ] || { say "ОТКАЗ: в копии есть ссылки, которых нет на удалённом: $lishnee"; return 1; }
}

# Гейт чистоты по ИСТОРИИ копии. Сам гейт на историю отвечает кодом 0 и лишь
# предупреждает (убрать её можно только перезаписью — то есть этой дверью), а
# здесь перепись и есть то, что должно убрать следы: дверь считает находки сама.
# Свежесть метки не судим: дерево копии уже опубликовано и сверено с деревом
# сборки, а метка называет пакет, из которого оно собрано; пересобрать нельзя.
proverit_chistotu_kopii() { # $1=копия $2=паспорт
    local vyvod rc=0
    vyvod=$(python3 -I "$SCRIPTS_REAL/check-public-clean.py" "$1" \
                --пакет "$PACKAGE_DIR" --проект "$PROJECT_DIR" --паспорт "$2" \
                --свежесть-не-судить 2>&1) || rc=$?
    if [ "$rc" != 0 ] || grep -q '⚠ история' <<< "$vyvod"; then
        say "ОТКАЗ: в копии остались следы установки (гейт чистоты, код $rc)"
        printf '%s\n' "$vyvod" | sed 's/^/  /'
        return 1
    fi
}

vzyat_soglasie_dveri() { # $1=копия
    local otvet
    otvet=$(HARNESS_LOG_DIR="$LOG_DIR" python3 -I "$SCRIPTS_REAL/deploy_guard.py" --действие перепись \
                --только-согласие --просить --перепись "$1" 2>&1) || {
        say "ОТКАЗ: $otvet"
        return 1; }
    # Предмет, по которому открыта дверь; перед force-push он пересчитывается.
    PREDMET_PEREPISI=$(printf '%s\n' "$otvet" | sed -n 's/^предмет: //p' | tail -1)
    [ -n "$PREDMET_PEREPISI" ] || { say "ОТКАЗ: ворота не назвали предмет переписи"; return 1; }
}

# Сборка переводится на новую историю: fetch берёт ветку и теги v*, ветка
# переставляется под проверкой старого sha, индекс сбрасывается.
perevesti_sborku() { # $1=адрес $2=новый sha ветки
    local sborka="$PUBLIC_BUILD_DIR" star
    star=$(git -C "$sborka" rev-parse "refs/heads/$PUBLIC_BRANCH") || return 1
    git -C "$sborka" remote set-url "$PUBLIC_REMOTE" "$1" 2>/dev/null \
        || git -C "$sborka" remote add "$PUBLIC_REMOTE" "$1" || return 1
    git -C "$sborka" fetch -q "$PUBLIC_REMOTE" \
            "+refs/heads/$PUBLIC_BRANCH:refs/remotes/$PUBLIC_REMOTE/$PUBLIC_BRANCH" '+refs/tags/v*:refs/tags/v*' \
        && git -C "$sborka" update-ref "refs/heads/$PUBLIC_BRANCH" "$2" "$star" \
        && git -C "$sborka" reset -q
}

perepisat_istoriyu() { # $1=каталог копии $2=файл бэкапа
    local kopiya bekap adres pasport tam u_nas refy="" stroka sha ref novyj soobshchenie rabochij
    local -a arendy=() spisok=()
    kopiya=$(readlink -f "$1" 2>/dev/null); bekap=$(readlink -f "$2" 2>/dev/null)
    say "=== перепись публичной истории: копия → $PUBLIC_REMOTE/$PUBLIC_BRANCH ==="
    git -C "${kopiya:-/нет}" rev-parse --git-dir >/dev/null 2>&1 \
        || { say "ОТКАЗ: копии (репозитория) нет: $1"; return 1; }
    git -C "$kopiya" rev-parse -q --verify "refs/heads/$PUBLIC_BRANCH" >/dev/null \
        || { say "ОТКАЗ: в копии нет ветки «$PUBLIC_BRANCH»"; return 1; }
    [ -n "$bekap" ] || { say "ОТКАЗ: не указан бэкап (bundle): --бэкап <файл.bundle>"; return 1; }
    rabochij=$(mktemp -d)
    CLEANUP_DIRS+=("$rabochij")
    proverit_bekap "$bekap" "$rabochij" || return 1
    say "бэкап: $bekap, sha256 $(sha256sum "$bekap" | cut -d' ' -f1)"

    adres=$(git -C "$PACKAGE_DIR" remote get-url "$PUBLIC_REMOTE" 2>/dev/null || true)
    [ -n "$adres" ] || { say "ОТКАЗ: у пакета нет удалённого «$PUBLIC_REMOTE» — публиковать некуда"; return 1; }
    tam=$(ssylki_udalyonnogo "$adres") && [ -n "$tam" ] \
        || { say "ОТКАЗ: ссылок публичного удалённого прочитать не удалось (или их нет)"; return 1; }
    u_nas=$(ssylki_kopii "$kopiya")
    sverit_imena_ssylok "$tam" "$u_nas" || return 1
    bekap_pokryvaet "$bekap" "$tam" || return 1
    [ "$(git -C "$PUBLIC_BUILD_DIR" rev-parse "refs/heads/$PUBLIC_BRANCH" 2>/dev/null) refs/heads/$PUBLIC_BRANCH" \
        = "$(printf '%s\n' "$tam" | grep " refs/heads/$PUBLIC_BRANCH\$")" ] \
        || { say "ОТКАЗ: ветка сборки не равна ветке удалённого — в сборке неопубликованное"; return 1; }

    [ "$(git -C "$kopiya" rev-parse "refs/heads/$PUBLIC_BRANCH^{tree}")" \
        = "$(git -C "$PUBLIC_BUILD_DIR" rev-parse "refs/heads/$PUBLIC_BRANCH^{tree}" 2>/dev/null)" ] \
        || { say "ОТКАЗ: дерево ветки в копии не равно дереву локальной сборки — перепись меняет историю, не содержимое"; return 1; }
    # Паспорт передаётся явно, как в замке 6: иначе гейт читает боевой.
    pasport="${PUBLIC_PASPORT:-$KONF_DVERI_KOREN/install.conf}"
    proverit_chistotu_kopii "$kopiya" "$pasport" || return 1
    say "проверки пройдены: ссылки сверены, бэкап покрывает удалённый, дерево равно сборке, следов в истории нет"

    vzyat_soglasie_dveri "$kopiya" || return 1
    while read -r sha ref; do
        arendy+=("--force-with-lease=$ref:$sha")
    done <<< "$tam"
    # Без «+» в refspec: принудительность даёт ТОЛЬКО аренда. «+» отменил бы её проверку.
    while read -r sha ref; do
        spisok+=("$ref:$ref")
    done <<< "$u_nas"
    # Между «Да» и отправкой удалённый и копия обязаны остаться теми же, что на кнопке.
    soobshchenie=$(python3 -I "$SCRIPTS_REAL/lib/door_subjects.py" сверить-перепись "$PREDMET_PEREPISI" \
                       "$kopiya" "$PACKAGE_DIR" "$PUBLIC_REMOTE" "$PUBLIC_BRANCH" 2>&1) \
        || { say "ОТКАЗ: $soobshchenie"; return 1; }
    if ! git -C "$kopiya" push --atomic "${arendy[@]}" "$adres" "${spisok[@]}" 2>&1; then
        say "ОТКАЗ: атомарная отправка не прошла (удалённый ушёл вперёд или отверг) — ничего не изменено"
        return 1
    fi
    say "отправлено одной атомарной отправкой: ссылок $(printf '%s\n' "$u_nas" | grep -c .)"
    say "откат: бэкап $bekap; прежние ссылки удалённого:"
    printf '%s\n' "$tam" | sed 's/^/  /'
    say "откат: git clone --mirror $bekap <каталог> && git -C <каталог> push --mirror <адрес «$PUBLIC_REMOTE» из git remote get-url>"
    [ "$(ssylki_udalyonnogo "$adres")" = "$u_nas" ] \
        || { say "ОТКАЗ: после отправки ссылки удалённого не равны ссылкам копии — смотри откат выше"; return 1; }
    novyj=$(git -C "$kopiya" rev-parse "refs/heads/$PUBLIC_BRANCH")
    perevesti_sborku "$adres" "$novyj" \
        || { say "ОТКАЗ: удалённый переписан, но сборку перевести не удалось — смотри откат выше"; return 1; }
    say "переписано: удалённый == копия, сборка переведена на новую историю"
}
