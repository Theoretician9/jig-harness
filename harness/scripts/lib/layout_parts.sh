# shellcheck shell=bash
# Загрузчик частей раскладчика пакета (razlozhit-harnes.sh): все этапы раскладки и случаи самотеста.
#
# Зовут раскладчик — до доводов, замка и первой записи — и обе двери установки (USTANOVIT.sh,
# install-user.sh) — до первого действия: сам раскладчик без части откажет, но к его ходу установщик уже
# завёл бы пользователя, пакеты и конфиги. Части читаются все разом: недовезённая или подменённая на ходу
# не скажется на середине раскладки. В каждой части — этап под именем её файла.

layout_parts_load() {  # $1 = каталог harness пакета → 0; часть не прочиталась — 1 и её путь в LAYOUT_PART_BROKEN
    local HERE="$1" part stage
    for part in \
        "$HERE/scripts/lib/layout_plan.sh" \
        "$HERE/scripts/lib/layout_finish.sh" \
        "$HERE/scripts/lib/layout_selftest_first.sh" \
        "$HERE/scripts/lib/layout_selftest_door.sh" \
        "$HERE/scripts/lib/layout_selftest_manifest.sh" \
        "$HERE/scripts/lib/layout_selftest_removal.sh" \
        "$HERE/scripts/lib/layout_selftest_rollback.sh" \
        "$HERE/scripts/lib/layout_selftest_history.sh"
    do
        # Обрезанная между функциями часть читается без ошибки: её этап обязан быть.
        stage="$(basename "$part" .sh)"
        # shellcheck disable=SC1090
        source "$part" && declare -F "$stage" >/dev/null || { LAYOUT_PART_BROKEN="$part"; return 1; }
    done
}
