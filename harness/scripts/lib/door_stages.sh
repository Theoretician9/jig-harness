#!/usr/bin/env bash
#
# door_stages.sh — этапы выката продукта функциями. Подключается из deploy.sh
# (`source`) сразу после `say`; сам ничего не выполняет, только определяет функции.
#
# Что читает (задано deploy.sh до подключения этапов или к моменту вызова):
#   say, harness_event (lib/events.sh), DEPLOY_LOG, LOG_DIR, HARNESS_LOG_DIR, SCRIPT_DIR,
#   PRODUCT_TREE, DEPLOY_SELF, DEPLOY_SHA, TAG, RELEASE_OK, ключи STACK_* (в том числе
#   STACK_REMOTE, STACK_BRANCH), HARNESS_CONF, TREE_DIRTY и BACKUP_DIR, BACKUP_DBS, DB_ADMIN_USER, DEPLOY_HEALTH_WAIT_SEC.
# Что ставит ГЛОБАЛЬНО (не local — по ним идут следующие этапы и итоговая строка):
#   TAG (tag_and_release), ROLLBACK_READY (snapshot_images), NOCACHE и NOCACHE_SERVICES (need_nocache),
#   DB_DUMPS (dump_before_migrations: массив путей; его видит name_db_restore), IMAGE_SHA12 (stage_build;
#   его видит promote_images), IMAGE_IDS (stage_build: id собранных образов, их пишет
#   record_result), SUBJ_TIP и SUBJ_MAIN (door_subject; SUBJ_MAIN видят door_ff_ok,
#   door_unmoved и door_push), TREE_ORIG (door_subject: куда вернуть дерево продукта),
#   RESULT_DONE (record_result: итог выката записан один раз), RESULT_ARMED (tag_and_release),
#   IMAGES_PROMOTED (promote_images ставит, restore_images снимает; по нему door_on_exit откатывает),
#   STAGE_US и STAGE_MARK (stage_done: время этапов S X B T D G K R P M), RANGE_BASE (secrets_base),
#   SUITES_NOTE (stage_tests: «N из M»).
# Окружение между вызовами: DEPLOY_UNDER_SG=1 ставит ensure_docker перед перезапуском
# под `sg docker` и тем отсекает второй перезапуск. Ключи скрипта (`"$@"`) deploy.sh
# отдаёт в ensure_docker доводами: перезапуск зовёт тот же скрипт с теми же ключами.
# DUMP_MIN — порог «дамп состоялся» (snapshot_db), байт.
#
# Отказ этапа — явный `exit 1`, а не return: вызов `if этап; then` отключил бы
# `set -e` внутри функции, и отказ прошёл бы молча. Исключение — этапы, чей отказ
# решает вызывающий (restore_images, door_unmoved, door_push): они возвращают код. Каталог — каталог
# продукта (deploy.sh делает `cd "$PRODUCT_TREE"` до первого этапа): git без -C судит его.
#
# Порядок вызовов задаёт deploy.sh и менять его нельзя; ворота, загрузка ключей и
# сверка секретов остаются в deploy.sh дословно — их судят по тексту того файла.

# Тестовый этап (door_checks_cached, door_checks_noted) живёт в соседней библиотеке.
# shellcheck disable=SC1091
source "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/door_checks.sh"
source "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/db_dumps.sh"

# Порог «дамп состоялся» замерен, а не придуман: pg_dump -Fc прода —
# 38 363 428 байт, только схема стенда — 92 657, дамп без единой таблицы — 0.
# 1024 отделяет ноль и обрывок от любого настоящего дампа с запасом в 90 раз.
DUMP_MIN=1024

# Разбор вывода сканера (этап D/I); путь переопределяется пробой — копия модуля для мутации.
SCAN_VERDICT_PY="${SCAN_VERDICT_PY:-$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/scan_verdict.py}"

# Функции — частями door_stages_*.sh, в порядке определения; здесь — ключи и состояние. Все части читаются разом:
# прочитанная посреди выката могла бы прийти уже из новой версии харнеса. Нет части — source роняет дверь (set -e).
# SCRIPTS_REAL ставит door_checks.sh.
# shellcheck disable=SC1091
source "$SCRIPTS_REAL/lib/door_stages_subject.sh"
# shellcheck disable=SC1091
source "$SCRIPTS_REAL/lib/door_stages_journal.sh"
# shellcheck disable=SC1091
source "$SCRIPTS_REAL/lib/door_stages_build.sh"
# shellcheck disable=SC1091
source "$SCRIPTS_REAL/lib/door_stages_rollback.sh"
# shellcheck disable=SC1091
source "$SCRIPTS_REAL/lib/door_stages_preflight.sh"
# shellcheck disable=SC1091
source "$SCRIPTS_REAL/lib/door_stages_run.sh"
door_parts_whole stages_subject stages_journal stages_build stages_rollback stages_preflight stages_run
