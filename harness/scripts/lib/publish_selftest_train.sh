#!/usr/bin/env bash
# shellcheck shell=bash
# Часть scripts/publish.sh — самотест поезда: согласие на срез, замки, журнал и ход целиком.
# Счёт, дворы и порядок — в publish_selftest.sh.

selftest_slice_consent() {
    # Согласие — на СРЕЗ пакета: пакет ушёл вперёд после кнопки, а публикуется срез, не HEAD.
    proba_dvor "$T/срез"
    proba_publ "$T/срез" > /dev/null 2>&1
    mkdir -p "$T/срез/пакет/harness/demons"
    printf 'срез\n' > "$T/срез/пакет/harness/demons/srez.sh"
    proba_zapis "$T/срез" "Выпуск 0.2.0: срез"
    git -C "$T/срез/пакет" add -A && git -C "$T/срез/пакет" -c user.name=t -c user.email=t@t commit -qm "срез"
    SREZ=$(git -C "$T/срез/пакет" rev-parse HEAD)
    PREDMET_SREZA=$(python3 -I - "$SCRIPTS_REAL/lib" "$T/срез/пакет" "$T/срез/сборка" "$SREZ" <<'PY'
import sys
sys.path.insert(0, sys.argv[1])
import door_subjects
print(door_subjects.publish_subject(sys.argv[2], sys.argv[3], "jig", "master", sys.argv[4]))
PY
)
    printf 'после\n' > "$T/срез/пакет/posle-sreza.txt"
    git -C "$T/срез/пакет" add -A && git -C "$T/срез/пакет" -c user.name=t -c user.email=t@t commit -qm "после среза"
    OUT=$( ( PACKAGE_DIR="$T/срез/пакет"; CLEANUP_DIRS=(); LOG_DIR="$T/срез"
             TRAIN_STATE="проверка"; TRAIN_GATES="зелёные"; TRAIN_SLICE_PACKAGE="$SREZ"; train_record "$LOG_DIR" 0
             train_package_view "$SREZ" || exit 1
             PAKET_SHA="$SREZ" PREDMET_ZAMKA="$PREDMET_SREZA" proba_publ "$T/срез"; rc=$?
             rm -rf "$PACKAGE_VIEW"; exit "$rc" ) 2>&1 ); RC=$?
    OPUBL=$(git -C "$T/срез/удалённый.git" -c core.quotepath=false ls-tree -r --name-only master 2>/dev/null)
    SOOBSH=$(git -C "$T/срез/удалённый.git" log -1 --format=%s master 2>/dev/null)
    if [ "$RC" = 0 ] && [ -n "$PREDMET_SREZA" ] && grep -qx 'harness/demons/srez.sh' <<< "$OPUBL" \
       && ! grep -q 'posle-sreza.txt' <<< "$OPUBL" \
       && grep -q "$(git -C "$T/срез/пакет" rev-parse --short "$SREZ")" <<< "$SOOBSH"; then
        echo "  ок    БОЛЬНОЙ СЛУЧАЙ: поезд — согласие на срез переживает сдвиг пакета, опубликован срез, а не HEAD"
    else echo "  ПЛОХО поезд: согласие на срез: код $RC, «$SOOBSH», $(printf '%s' "$OUT" | tail -3 | tr '\n' ' ')"; ok=0; fi

    # Прошлый выпуск: без записи поезда — коммит проекта по времени тега; с записью — по записи.
    proba_proshlyj() { # $1=каталог журнала → «тег проект связь»
        ( PROJECT_DIR="$PD/проект"; PUBLIC_BUILD_DIR="$T/срез/сборка"; PUBLIC_REMOTE=jig; PUBLIC_BRANCH=master
          train_previous_release "$1" && echo "$TRAIN_PREV_TAG $TRAIN_PREV_PROJECT $TRAIN_PREV_LINK" )
    }
    TEG_SREZA=$(git -C "$T/срез/сборка" describe --tags --abbrev=0 jig/master 2>/dev/null)
    mkdir -p "$T/журнал-поезда"
    PO_VREMENI=$(proba_proshlyj "$T/журнал-поезда")
    ( TRAIN_STATE="выпущен"; RELEASE_TAG="$TEG_SREZA"; TRAIN_SLICE_PROJECT="$S1"; TRAIN_SLICE_PACKAGE="$SREZ"
      train_record "$T/журнал-поезда" 0 )
    PO_ZAPISI=$(proba_proshlyj "$T/журнал-поезда")
    if [ -n "$TEG_SREZA" ] && [ "$PO_VREMENI" = "$TEG_SREZA $S3 связь по времени" ] \
       && [ "$PO_ZAPISI" = "$TEG_SREZA $S1 запись" ]; then
        echo "  ок    поезд — прошлый выпуск: по записи release-train.jsonl, без неё — по времени тега с пометкой"
    else echo "  ПЛОХО поезд: прошлый выпуск: по времени «$PO_VREMENI», по записи «$PO_ZAPISI» (тег «$TEG_SREZA»)"; ok=0; fi
}

selftest_train_locks() {
    # Замок очереди у поезда — только на срез: ворота судят срез, и слияния в это время идут.
    proba_posadka() { # $1=предел ожидания замка, с [$2=каталог журнала поезда] [$3=sha пакета из довода] [$4=проект] → вывод и rc
        ( PROJECT_DIR="$PD/проект"; PACKAGE_DIR="$T/срез/пакет"; PUBLIC_BUILD_DIR="$T/срез/сборка"
          PUBLIC_REMOTE=jig; PUBLIC_BRANCH=master; CLEANUP_DIRS=(); TRAIN_SLICE_PROJECT=""
          PROJECT_DIR="${4:-$PROJECT_DIR}"; HARNESS_RELEASE_MARK="$T/метка-выпуска"
          train_board "${2:-$T/журнал-поезда}" "${3:-}" "$1" 2>&1; echo "rc=$?"
          release_train_lock; rm -rf "${CLEANUP_DIRS[@]}" )
    }
    printf '%s\n' "$T/журнал-поезда/$MERGE_QUEUE_LOCK_NAME" > "$PD/очередь-путь"
    printf '%s\n' "$T/журнал-поезда/release-train.lock" > "$PD/поезд-путь"
    rm -f "$PD/звали"
    OUT=$(proba_posadka 5)
    rm -f "$PD/поезд-путь"
    if grep -qx 'очередь во время ворот: 0' "$PD/звали" 2>/dev/null && grep -q 'замок очереди слияния взят' <<< "$OUT" \
       && grep -q "срез: проект $S3" <<< "$OUT"; then
        echo "  ок    БОЛЬНОЙ СЛУЧАЙ: поезд — замок очереди взят на срез и отпущен: во время ворот очередь берёт замок"
    else echo "  ПЛОХО поезд: замок очереди во время ворот: $(tr '\n' ' ' < "$PD/звали" 2>/dev/null) | $(printf '%s' "$OUT" | tail -3 | tr '\n' ' ')"; ok=0; fi
    if grep -qx 'поезд во время ворот: 1' "$PD/звали" 2>/dev/null; then
        echo "  ок    БОЛЬНОЙ СЛУЧАЙ: поезд — замок поезда держится и во время ворот"
    else echo "  ПЛОХО поезд: замок поезда во время ворот не держится: $(tr '\n' ' ' < "$PD/звали" 2>/dev/null)"; ok=0; fi
    # Взаимная блокировка 30.11: слиятель держит замок и ждёт место пула, а метка выпуска мест
    # не даёт. Пока поезд ждёт замок, метки нет; взял — метка есть.
    rm -f "$PD/звали" "$T/метка-выпуска"
    # Держатель судит метку, когда поезд УЖЕ ждёт (знак «выпуск ждёт»), а не через секунды сна:
    # под нагрузкой поезд начинал ход раньше, чем фоновый flock брал замок. 600 с — страховка.
    rm -f "$T/держит"
    flock -x "$T/журнал-поезда/$MERGE_QUEUE_LOCK_NAME" bash -c 'touch "$1/держит"; n=0
        while [ ! -s "$1/журнал-поезда/merge-queue/выпуск-ждёт" ] && [ $n -lt 6000 ]; do sleep 0.1; n=$((n + 1)); done
        HARNESS_RELEASE_MARK="$1/метка-выпуска"
        . "$2/lib/release_mark.sh"; release_mark_owner > /dev/null && echo есть > "$1/метка-при-ожидании" || echo нет > "$1/метка-при-ожидании"' _ "$T" "$SCRIPTS_REAL" &
    HOLDER_PID=$!
    until [ -e "$T/держит" ] || ! kill -0 "$HOLDER_PID" 2>/dev/null; do sleep 0.1; done
    OUT=$(proba_posadka 600)
    wait "$HOLDER_PID"
    if [ "$(cat "$T/метка-при-ожидании" 2>/dev/null)" = нет ] && [ -s "$T/метка-выпуска" ] \
       && grep -q 'замок очереди слияния взят' <<< "$OUT"; then
        echo "  ок    БОЛЬНОЙ СЛУЧАЙ: поезд ждёт замок очереди без метки выпуска — слиятель получает место, метка после замка"
    else echo "  ПЛОХО поезд: метка выпуска при ожидании замка «$(cat "$T/метка-при-ожидании" 2>/dev/null)», после — $([ -s "$T/метка-выпуска" ] && echo есть || echo нет)"; ok=0; fi
    rm -f "$PD/звали"
    hold_lock "$T/журнал-поезда/$MERGE_QUEUE_LOCK_NAME" "$T"
    OUT=$(proba_posadka 1)
    release_held "$T"
    if grep -q 'rc=1' <<< "$OUT" && grep -q 'очередь слияния занята' <<< "$OUT" \
       && ! grep -q 'срез: проект' <<< "$OUT" && ! grep -q '^ядро' "$PD/звали" 2>/dev/null; then
        echo "  ок    БОЛЬНОЙ СЛУЧАЙ: поезд — очередь сливает: срез не режется, пока пара проект/пакет движется"
    else echo "  ПЛОХО поезд: срез при занятой очереди: $(printf '%s' "$OUT" | tail -3 | tr '\n' ' ')"; ok=0; fi
    rm -f "$PD/очередь-путь"

    # Второй ход поезда при идущем первом — отказ сразу: ни среза, ни замка очереди, ни ворот,
    # и дерево среза первого хода цело: подметание идёт только под замком поезда.
    mkdir -p "$T/журнал-замок"
    ZHIVOE="$PD/проект/.claude/worktrees/release-train-живое"
    git -C "$PD/проект" worktree add -q --detach "$ZHIVOE" HEAD > /dev/null 2>&1
    hold_lock "$T/журнал-замок/release-train.lock" "$T"
    rm -f "$PD/звали"
    OUT=$(proba_posadka 5 "$T/журнал-замок")
    release_held "$T"
    if grep -q 'rc=1' <<< "$OUT" && grep -q 'поезд уже идёт' <<< "$OUT" \
       && ! grep -q 'срез: проект' <<< "$OUT" && ! grep -q 'замок очереди слияния взят' <<< "$OUT" \
       && ! grep -q '^ядро' "$PD/звали" 2>/dev/null && [ -e "$ZHIVOE/.git" ]; then
        echo "  ок    БОЛЬНОЙ СЛУЧАЙ: поезд — второй ход при идущем первом: отказ «поезд уже идёт» до среза, дерево первого хода цело"
    else echo "  ПЛОХО поезд: второй ход при занятом замке поезда (дерево первого хода: $([ -e "$ZHIVOE/.git" ] && echo цело || echo СНЯТО)): $(printf '%s' "$OUT" | tail -3 | tr '\n' ' ')"; ok=0; fi
    git -C "$PD/проект" worktree remove --force "$ZHIVOE" > /dev/null 2>&1

    # Ход, убитый KILL, оставляет дерево среза — и зарегистрированным, и с регистрацией без
    # каталога: следующий ход под замком поезда снимает оба. Чужое рядом цело: дерево помощника
    # с незакоммиченной работой и обычный каталог под именем release-train-* с файлом (И-1).
    OSTAVLENO="$PD/проект/.claude/worktrees/release-train-ostavleno"
    USHLO="$PD/проект/.claude/worktrees/release-train-ushlo"
    CHUZHOE="$PD/проект/.claude/worktrees/agent-чужое"
    NE_DEREVO="$PD/проект/.claude/worktrees/release-train-не-дерево"
    git -C "$PD/проект" worktree add -q --detach "$OSTAVLENO" HEAD > /dev/null 2>&1
    git -C "$PD/проект" worktree add -q --detach "$USHLO" HEAD > /dev/null 2>&1
    git -C "$PD/проект" worktree add -q --detach "$CHUZHOE" HEAD > /dev/null 2>&1
    printf 'работа помощника\n' > "$CHUZHOE/незакоммиченное.txt"
    mkdir -p "$NE_DEREVO" && printf 'данные\n' > "$NE_DEREVO/файл.txt"
    rm -rf "$USHLO"
    DO_HODA=$(git -C "$PD/проект" worktree list --porcelain | grep -c '^worktree ')
    mkdir -p "$T/журнал-сироты"
    OUT=$(proba_posadka 5 "$T/журнал-сироты")
    DEREVYA=$(git -C "$PD/проект" worktree list --porcelain | grep -c '^worktree ')
    if [ "$DO_HODA" = 4 ] && [ ! -e "$OSTAVLENO" ] && [ "$DEREVYA" = 2 ] \
       && [ "$(ls -A "$PD/проект/.claude/worktrees" | sort | tr '\n' ' ')" = "agent-чужое release-train-не-дерево " ] \
       && [ -f "$CHUZHOE/незакоммиченное.txt" ] && [ -f "$NE_DEREVO/файл.txt" ]; then
        echo "  ок    БОЛЬНОЙ СЛУЧАЙ: поезд — дерево среза, оставленное убитым ходом, снято следующим ходом; чужое дерево и каталог с файлом целы"
    else echo "  ПЛОХО поезд: подметание деревьев (до хода $DO_HODA, после $DEREVYA): $(ls -A "$PD/проект/.claude/worktrees" | tr '\n' ' ') | $(printf '%s' "$OUT" | tail -2 | tr '\n' ' ')"; ok=0; fi
    git -C "$PD/проект" worktree remove --force "$CHUZHOE" > /dev/null 2>&1
    rm -rf "$NE_DEREVO"
}

selftest_train_journal() {
    # Журнал поезда не охраняется: его значения — только коммиты проекта, иначе отказ до git и до bash -c.
    VNEDRENO="$T/внедрено"
    HEAD_PAKETA=$(git -C "$T/срез/пакет" rev-parse HEAD)
    proba_podlog() { # $1=каталог журнала $2=json строки журнала $3=sha пакета из довода → вывод посадки
        mkdir -p "$1" && printf '{"v": 1, "event": "train.step", "data": %s}\n' "$2" > "$1/release-train.jsonl"
        rm -f "$PD/звали"
        proba_posadka 5 "$1" "$3"
    }
    for PODLOG in "{\"срез_пакета\": \"$HEAD_PAKETA\", \"срез_проекта\": \"--output=$VNEDRENO\"}|$HEAD_PAKETA|срез проекта «--output=…»" \
                  "{\"состояние\": \"выпущен\", \"тег\": \"$TEG_SREZA\", \"срез_проекта\": \"x;touch $VNEDRENO;\"}||прошлый выпуск «x;touch …;»" \
                  "{\"состояние\": \"выпущен\", \"тег\": \"$TEG_SREZA\", \"срез_проекта\": \"$(printf '0%.0s' {1..40})\"}||прошлый выпуск — 40 нулей, не коммит" \
                  "{\"состояние\": \"выпущен\", \"тег\": \"$TEG_SREZA\", \"срез_проекта\": \"HEAD\"}||прошлый выпуск — имя ссылки, а не sha"; do
        IFS='|' read -r STROKA DOVOD CHTO <<< "$PODLOG"
        OUT=$(proba_podlog "$T/журнал-подлог-$RANDOM" "$STROKA" "$DOVOD")
        if grep -q 'rc=1' <<< "$OUT" && grep -q 'не коммит проекта' <<< "$OUT" \
           && [ ! -e "$VNEDRENO" ] && ! grep -q '^ядро' "$PD/звали" 2>/dev/null; then
            echo "  ок    БОЛЬНОЙ СЛУЧАЙ: поезд — подлог журнала ($CHTO): отказ, команда не исполнена"
        else echo "  ПЛОХО поезд: подлог журнала ($CHTO): $([ -e "$VNEDRENO" ] && echo 'ВНЕДРЕНО') $(printf '%s' "$OUT" | tail -3 | tr '\n' ' ')"; ok=0; fi
        rm -f "$VNEDRENO"
    done

    # Вердикт ворот виден двери в ТОМ ЖЕ ходе: пакет ушёл за время ворот, а кнопка просится на срез.
    mkdir -p "$T/журнал-в2"
    # Прошлый выпуск — до починки old-red.sh: диапазон задевает только её, и ворота зелёные.
    printf '{"v": 1, "event": "train.step", "data": {"состояние": "выпущен", "тег": "%s", "срез_проекта": "%s"}}\n' "$TEG_SREZA" \
        "$(git -C "$PK/проект" rev-parse HEAD~1)" > "$T/журнал-в2/release-train.jsonl"
    git -C "$T/срез/пакет" -c user.name=t -c user.email=t@t commit --allow-empty -qm "срез хода"
    SREZ_HODA=$(git -C "$T/срез/пакет" rev-parse HEAD)
    printf 'git -C "%s" -c user.name=q -c user.email=q@q commit --allow-empty -qm "слияние во время ворот"\n' "$T/срез/пакет" > "$PK/во-время-ядра"
    OUT=$(proba_posadka 5 "$T/журнал-в2" "" "$PK/проект")
    rm -f "$PK/во-время-ядра"
    PREDMET_HODA=$(python3 -I - "$SCRIPTS_REAL/lib" "$T/срез/пакет" "$T/срез/сборка" "$SREZ_HODA" "$T/журнал-в2/release-train.jsonl" 2>&1 <<'PY'
import sys
sys.path.insert(0, sys.argv[1])
import door_subjects
print(door_subjects.publish_subject(sys.argv[2], sys.argv[3], "jig", "master", sys.argv[4], sys.argv[5]))
PY
)
    if grep -q 'rc=0' <<< "$OUT" && [ "${PREDMET_HODA%% *}" = "$SREZ_HODA" ] \
       && [ "$(git -C "$T/срез/пакет" rev-parse HEAD)" != "$SREZ_HODA" ]; then
        echo "  ок    БОЛЬНОЙ СЛУЧАЙ: поезд — пакет ушёл за время ворот: кнопка в том же ходе просится на срез"
    else echo "  ПЛОХО поезд: дверь не видит зелёных ворот хода: «${PREDMET_HODA:0:160}» $(printf '%s' "$OUT" | tail -3 | tr '\n' ' ')"; ok=0; fi

    # Каждый ход поезда оставляет строку в release-train.jsonl — и оборванный отказом.
    mkdir -p "$T/журнал-хода"
    ( CLEANUP_DIRS=(); TRAIN=1; LOG_DIR="$T/журнал-хода"; TRAIN_STATE="красное ядро"
      TRAIN_SLICE_PROJECT="$S2"; TRAIN_SLICE_PACKAGE="$SREZ"; TRAIN_PREV_TAG="v0.1.0"; TRAIN_PREV_PROJECT="$S0"
      TRAIN_GATES="красный выбор"; TRAIN_RED=1; TRAIN_RED_NAMES="новая красная"; TRAIN_QUARANTINED=1; TRAIN_QUARANTINED_NAMES="старая красная"
      TRAIN_LIVE_QUARANTINED_NAMES="живая красная"
      trap cleanup_on_exit EXIT; exit 1 ) > /dev/null 2>&1
    python3 -I - "$T/журнал-хода/release-train.jsonl" "$S2" "$SREZ" "$S0" <<'PY'
import json, sys
try:
    строка = json.loads(open(sys.argv[1], encoding="utf-8").read().splitlines()[-1])
    з = строка["data"]
except (OSError, ValueError, IndexError, KeyError, TypeError):
    sys.exit(1)
# Строка — событие events.emit: поля хода в data, время и исход в корне.
годна = (строка.get("event") == "train.step" and строка.get("outcome") == "refused" and bool(строка.get("ts"))
         and з.get("состояние") == "красное ядро" and з.get("код") == 1 and з.get("срез_проекта") == sys.argv[2]
         and з.get("срез_пакета") == sys.argv[3] and з.get("прошлый_тег") == "v0.1.0"
         and з.get("прошлый_sha_проекта") == sys.argv[4] and "секунды" in з
         and з.get("ворота") == "красный выбор" and з.get("красных") == 1
         and з.get("красные") == "новая красная" and з.get("в_карантине") == 1
         and з.get("в_карантине_имена") == "старая красная, живая красная")
sys.exit(0 if годна else 1)
PY
    if [ $? = 0 ]; then
        echo "  ок    поезд — ход, оборванный отказом, записан в release-train.jsonl: состояние, код, срезы, прошлый выпуск"
    else echo "  ПЛОХО поезд: строки хода нет или она неполна: $(tail -1 "$T/журнал-хода/release-train.jsonl" 2>/dev/null | cut -c1-200)"; ok=0; fi
}

selftest_whole_train_yard() {
    # ── Поезд целиком: `--проверка --поезд` на стенде до замка 3 (ревью ф.2 К-2, И-6, И-7; F4) ──
    # Двор: пакет выпущен v0.1.0 и ушёл вперёд записью 0.2.0; проект — двор ворот поезда, прошлый
    # выпуск — его HEAD, после него один коммит с трейлером непроверенной задачи (только документ:
    # выбор пуст, ядро зелёное). Судья замка 2 — НАСТОЯЩИЙ deploy_guard.py (DEPLOY_GUARD_UNDER_TEST —
    # дверь мутаций) с носителем двора: журнал входящих, согласие поезда и журнал поезда — в LOG_DIR
    # двора, расписание — ручки харнес-конфига двора; кнопку стенд не просит.
    read -r -d '' SUDYA_POEZDA <<'PY' || true
import datetime, importlib.util, json, os, pathlib, sys
стенд = pathlib.Path(__file__).resolve().parents[1]
настоящие = (стенд / "scripts" / "lib").resolve().parent
sys.path.insert(0, str(настоящие / "lib"))
import owner_word
from bot_api_stub import BotApi, bot_api_field, write_token
паспорт = owner_word.конф.из_файла(str(стенд / "install.conf"))
ручки = owner_word.конф.из_файла(str(стенд / "harness.conf"))
двор = pathlib.Path(паспорт["LOG_DIR"])
# Слово владельца годно, если его подтвердил Telegram (F8). Telegram стенда — подставной Bot API в
# процессе судьи; в нём каждое входящее двора: подложных строк этот самотест не судит.
telegram = BotApi()
for строка in (двор / "inbox.jsonl").read_text(encoding="utf-8").splitlines():
    if строка.strip():
        вход = json.loads(строка)
        telegram.put(паспорт["TG_CHAT_ID"], вход["message_id"], вход["text"],
                     datetime.datetime.fromisoformat(вход["ts"]).timestamp())
паспорт = {**паспорт, "TG_TOKEN_FILE": str(write_token(двор)), "TG_VERIFY_CHAT_ID": "-1007770001"}
owner_word.носитель = lambda: owner_word.Носитель(папка=двор, uid=None, паспорт=паспорт, граница=двор,
                                                  окно_мин=60, срок_кнопки_мин=15, ручки=ручки,
                                                  **bot_api_field(owner_word.Носитель, telegram.url))
owner_word.попросить_кнопку = lambda *a, **k: (1, "кнопку стенд не просит")
спец = importlib.util.spec_from_file_location(
    "deploy_guard", os.environ.get("DEPLOY_GUARD_UNDER_TEST") or str(настоящие / "deploy_guard.py"))
g = importlib.util.module_from_spec(спец)
спец.loader.exec_module(g)
sys.exit(g.main())
PY
    # Основание замка 2 ворота называют строкой «основание: согласие поезда» (F10): подставной
    # судья открывает замок именно согласием поезда.
    read -r -d '' SUDYA_DA <<'PY' || true
print("согласие есть (подставной судья)")
print("основание: согласие поезда")
PY
    proba_poezd_celikom() { # $1=двор [$2=ещё строка журнала входящих] → двор поезда целиком: пакет, сборка, удалённый, проект, журнал, расписание
        local d="$1" prev teg
        proba_dvor "$d"
        proba_publ "$d" > /dev/null 2>&1
        mkdir -p "$d/пакет/harness/demons"
        printf 'поезд\n' > "$d/пакет/harness/demons/poezd.sh"
        proba_zapis "$d" "Выпуск 0.2.0: поезд"
        git -C "$d/пакет" add -A && git -C "$d/пакет" -c user.name=t -c user.email=t@t commit -qm "поезд"
        proba_poezd_dvor "$d"
        prev=$(git -C "$d/проект" rev-parse HEAD)
        # Чек-лист выпуска идёт первым шагом хода: карта с карточкой (иначе 6б «нет ни одной
        # карточки»), задача трейлера в ней — test, и замок 3 судит её как непроверенную.
        printf 'version: 1\nmilestones:\n  - id: ms.поезд\nlines:\n  - id: ln.поезд\n    tasks:\n      - id: hr.поезд-непроверенная\n        status: test\n        title: непроверенная\n' \
            > "$d/проект/dev-map.yaml"
        printf 'ещё\n' >> "$d/проект/docs/readme.md"
        git -C "$d/проект" add -A
        printf 'документ поезда\n\nDev-Map: hr.поезд-непроверенная\n' \
            | GIT_COMMITTER_DATE="$(date -d '+1 min' -Is)" git -C "$d/проект" -c user.name=t -c user.email=t@t commit -q -F -
        teg=$(git -C "$d/сборка" describe --tags --abbrev=0 jig/master 2>/dev/null)
        printf '{"v": 1, "ts": "%s", "src": "scripts/publish.sh", "event": "train.step", "outcome": "ok", "data": {"состояние": "выпущен", "тег": "%s", "срез_проекта": "%s"}}\n' \
            "$(date -d '-2 day' -Is)" "$teg" "$prev" > "$d/release-train.jsonl"
        printf 'PROJECT_DIR="%s"\nAGENT_USER="подставной"\nLOG_DIR="%s"\nPROJECT_NAME="Подставной"\nTG_CHAT_ID="100000001"\nPRODUCT_DIR="tovar"\n' \
            "$d/проект" "$d" > "$d/паспорт.conf"
        # Окно расписания — AT две минуты назад (сразу за полночью — 00:00): годно при любом окне от 2 минут.
        local at; at=$(date -d '-2 min' +%H:%M); [ "$(date -d '-2 min' +%F)" = "$(date +%F)" ] || at="00:00"
        printf 'RELEASE_TRAIN_AT="%s"\nRELEASE_TRAIN_NOTICE_MIN="60"\nTYPICAL_COPY_CHECK="%s"\nPUBLIC_PASPORT="%s"\n' \
            "$at" "$d/typical-stub.py" "$d/паспорт.conf" >> "$d/харнес.conf"
        # Слово владельца: согласие на поезд сутки назад, в журнале входящих с message_id.
        printf '{"ts": "%s", "message_id": "5001", "text": "согласен на поезд выпусков"}\n%s\n' \
            "$(date -d '-1 day' -Is)" "${2:-}" > "$d/inbox.jsonl"
        proba_soglasie_poezda "$d" 5001 "согласен на поезд выпусков"
        # Судьи чек-листа рядом с дверью стенда — тем же набором, что у test_publish_check_list.py.
        mkdir -p "$d/стенд/scripts"
        local f
        for f in vitrina_status.py check-public-clean.py gates-quarantine.py service-only-diff.py; do
            ln -s "$SCRIPTS_REAL/$f" "$d/стенд/scripts/$f"
        done
        cp "$SCRIPTS_REAL/check-secrets.sh" "$d/стенд/scripts/check-secrets.sh"
    }
    proba_soglasie_poezda() { # $1=двор $2=id входящего $3=цитата
        printf '{"v": 1, "источник": "inbox", "id_входящего": "%s", "цитата": "%s"}\n' "$2" "$3" \
            > "$1/release-train-consent.json"
    }
    proba_poezd_hod() { # $1=двор $2=тело судьи → вывод `--проверка --поезд` и rc
        proba_stend "$1" "$2" --проверка --поезд
    }
    ZAMOK2_EST='замок 2 · согласие владельца на публикацию есть'
}

selftest_whole_train() {
    # И-6, К-2: замок 2 поезда судит настоящий deploy_guard. Согласия допуск не судит (слово
    # владельца 03.12/04.12): годная, чужая и негодная запись открывают; «Стоп» и «останови поезд» — отказ.
    for SLUCHAJ in годное снятое чужой-id не-согласие стоп; do
        PC="$T/поезд-целиком-$SLUCHAJ"
        VHOD=""
        case "$SLUCHAJ" in
            не-согласие) VHOD=$(printf '{"ts": "%s", "message_id": "5003", "text": "привет, как дела с картой?"}' "$(date -d '-5 min' -Is)") ;;
            стоп) VHOD=$(printf '{"ts": "%s", "message_id": "5004", "text": "Стоп"}' "$(date -d '-1 min' -Is)") ;;
            снятое) VHOD=$(printf '{"ts": "%s", "message_id": "5005", "text": "останови поезд"}' "$(date -d '-10 min' -Is)") ;;
        esac
        proba_poezd_celikom "$PC" "$VHOD"
        case "$SLUCHAJ" in
            чужой-id) proba_soglasie_poezda "$PC" 9999 "согласен на поезд выпусков" ;;
            не-согласие) proba_soglasie_poezda "$PC" 5003 "п" ;;
        esac
        OUT=$(proba_poezd_hod "$PC" "$SUDYA_POEZDA")
        if [ "$SLUCHAJ" != снятое ] && [ "$SLUCHAJ" != стоп ]; then
            if grep -qF "$ZAMOK2_EST" <<< "$OUT"; then
                echo "  ок    БОЛЬНОЙ СЛУЧАЙ: поезд целиком — запись «$SLUCHAJ», «Стопа» нет: замок 2 открыт без кнопки"
            else echo "  ПЛОХО поезд целиком: запись «$SLUCHAJ» без «Стопа» не открыла замок 2: $(printf '%s' "$OUT" | grep -E 'ОТКАЗ|замок|согласи' | tail -4 | tr '\n' ' ')"; ok=0; fi
        elif ! grep -qF "$ZAMOK2_EST" <<< "$OUT" && grep -q '^ОТКАЗ:' <<< "$OUT" \
             && grep -q 'ворота не начаты' <<< "$OUT" && grep -q 'согласия поезда' <<< "$OUT" \
             && ! grep -q 'замок 1 · ворота поезда' <<< "$OUT"; then
            echo "  ок    БОЛЬНОЙ СЛУЧАЙ: поезд целиком — согласие «$SLUCHAJ»: чек-лист отказал по замку 3 до ворот"
        else echo "  ПЛОХО поезд целиком: согласие «$SLUCHAJ» не остановило поезд до ворот: $(printf '%s' "$OUT" | grep -E 'ОТКАЗ|замок|согласи' | tail -4 | tr '\n' ' ')"; ok=0; fi
    done
    # И-7: замок 3 поезда оглашает непроверенное и не говорит «все проверены»; итог — строка поезда с числом.
    PC="$T/поезд-целиком-замок3"
    proba_poezd_celikom "$PC"
    OUT=$(proba_poezd_hod "$PC" "$SUDYA_DA")
    ITOG3=$(printf '%s\n' "$OUT" | grep '^замок 3 ·' | tail -1)
    if grep -q 'hr.поезд-непроверенная' <<< "$OUT" \
       && ! grep -q 'все задачи диапазона проверены владельцем' <<< "$OUT" \
       && grep -q 'поезд' <<< "$ITOG3" && grep -qw '1' <<< "$ITOG3"; then
        echo "  ок    БОЛЬНОЙ СЛУЧАЙ: поезд целиком — замок 3 огласил непроверенное, «все проверены» не сказано, итог поезда с числом 1"
    else echo "  ПЛОХО поезд целиком: замок 3 (итог «$ITOG3»): $(printf '%s' "$OUT" | grep -E 'замок 3|•|ОТКАЗ' | tail -5 | tr '\n' ' ')"; ok=0; fi
    # F10: оглашение непроверенного держит ОСНОВАНИЕ замка 2, а не флаг --поезд. Допуск поезда
    # не дан (выключатель RELEASE_TRAIN_AT пуст — согласия допуск не судит), замок 2 открыт ручкой
    # (уровень «полный») — замок 3 отказывает до ворот, в чек-листе, и публичная ветка стоит.
    # Боевой ход, не проверка: улика — вершина удалённого.
    PC="$T/поезд-без-согласия"
    proba_poezd_celikom "$PC"
    printf 'AUTOMATION_LEVEL="full"\nRELEASE_TRAIN_AT=""\n' >> "$PC/харнес.conf"
    BYLO=$(git -C "$PC/удалённый.git" rev-parse --verify -q refs/heads/master)
    OUT=$(proba_stend "$PC" "$SUDYA_POEZDA" --поезд)
    STALO=$(git -C "$PC/удалённый.git" rev-parse --verify -q refs/heads/master)
    if grep -q '^ОТКАЗ:.*ворота не начаты' <<< "$OUT" \
       && grep -q 'без согласия поезда' <<< "$OUT" \
       && grep -q 'hr.поезд-непроверенная' <<< "$OUT" \
       && ! grep -q 'замок 3 · поезд: уезжает' <<< "$OUT" \
       && grep -qx 'rc=1' <<< "$OUT" && [ -n "$BYLO" ] && [ "$BYLO" = "$STALO" ]; then
        echo "  ок    БОЛЬНОЙ СЛУЧАЙ: поезд без согласия поезда, замок 2 открыт ручкой — замок 3 отказал, публичная ветка стоит"
    else echo "  ПЛОХО поезд без согласия поезда: непроверенное не остановлено (удалённый ${BYLO:0:8} → ${STALO:0:8}): $(printf '%s' "$OUT" | grep -E 'замок [23]|•|ОТКАЗ|rc=' | tail -6 | tr '\n' ' ')"; ok=0; fi
    # F10, контроль: годное согласие поезда у настоящего судьи — замок 3 оглашает непроверенное.
    PC="$T/поезд-согласие-замок3"
    proba_poezd_celikom "$PC"
    OUT=$(proba_poezd_hod "$PC" "$SUDYA_POEZDA")
    if grep -qF "$ZAMOK2_EST" <<< "$OUT" \
       && grep -q '^замок 3 · поезд: непроверенных 1' <<< "$OUT" \
       && ! grep -q '^ОТКАЗ' <<< "$OUT" && grep -qx 'rc=0' <<< "$OUT"; then
        echo "  ок    поезд целиком: годное согласие поезда у настоящего судьи — замок 3 оглашает непроверенное"
    else echo "  ПЛОХО поезд с годным согласием: замок 3 не огласил: $(printf '%s' "$OUT" | grep -E 'замок [23]|•|ОТКАЗ|rc=' | tail -6 | tr '\n' ' ')"; ok=0; fi
    rm -rf "$T"
}
