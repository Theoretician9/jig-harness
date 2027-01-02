# Часть scripts/check-typical-copy.py: сроки, тексты и подставные программы стенда.
# Исполняется в пространстве имён check-typical-copy.py (exec), а не импортом: имена частей и точки
# входа общие, и подмена функции замка в пробе видна каждой части.


def conf_keys() -> dict:
    return config.конфиг(config.путь_harness_conf())


def update_timeout() -> int:
    raw = conf_keys().get("TYPICAL_COPY_TIMEOUT_SEC", "")
    return int(raw) if str(raw).strip().isdigit() and int(raw) > 0 else DEFAULT_UPDATE_TIMEOUT


def hang_seconds() -> float:
    raw = conf_keys().get("TYPICAL_COPY_HANG_MIN", "")
    return 60 * (int(raw) if str(raw).strip().isdigit() and int(raw) > 0 else DEFAULT_HANG_MIN)


def depth_of(keys: dict) -> str:
    value = str(keys.get("TYPICAL_COPY_DEPTH", "")).strip()
    return value if value in DEPTHS else DEPTHS[0]


UPDATE_LINE = "[обновление]"
RELAYED_LINES = 30
SENT_TEXT = "Харнес обновлён"  # начало сообщения update.py об успешной постановке
TAIL_UNJUDGED = "хвост-без-основы"  # метка в каталоге стенда: основы нет, хвост после сообщения не гонять
VERDICTS_DIR = "typical-copy-verdicts"  # кэш вердиктов под LOG_DIR: ключ входа → код и вывод
UNREAD_LINE = "типовая копия: итог самопроверки не прочитан — "
UNRUN_REASON = "выбрано, не прогнано:"
WALL_LIMIT = 900  # цель обновления: стена постановки не дольше 15 минут
VERSION_FIELD = "версия_харнеса"
RELEASE_NUMBER = re.compile(r"\b(\d+\.\d+\.\d+)\b")
HEX = re.compile(r"\b([0-9a-f]{7,40})\b")
FOREIGN_TEXT_CAP = 120  # текст страницы копии — чужой: в вывод замка не длиннее строки
# bash стенда. Зов gates.sh без доводов (так зовёт update.py полную проверку) идёт выборкой стенда:
# полный набор харнеса на стенде шёл бы часами. Зов с доводами (`--только S`) — как есть: стенд
# мерит обновлятор, а не подменяет его выбор. Каждый зов — в ворота-N.log и строкой в зовы.tsv
# (номер, фаза, начало, конец, доводы). Фаза — «до», пока раскладки пакета не было, и «после».
# Первая раскладка постановки (ровно один довод — путь; зов с --откат и раскладки самотестов
# из чужих пакетов не в счёт) сперва зовёт крюк «между-воротами», затем идёт как есть.
# Сообщение владельцу update.py шлёт зовом `bash <проект>/scripts/tg_send.sh <текст>`: стенд его не
# отправляет, а записывает время и начало текста в сообщения.tsv (код 1: «не отправлено», как раньше
# при пустом HARNESS_TG_SEND). Момент «Харнес обновлён» — граница «до сообщения» меры времени.
# Зов gates.sh изнутри ворот — не зов постановки: gates.sh входит в пул тяжёлых прогонов,
# зовя себя заново через `bash` из PATH, и сам гоняет `gates.sh --selftest`; без метки
# TYPICAL_GATES_CALL у потомков каждый прогон считался бы дважды (замер 30.11: 6 зовов вместо 2).
# Маска — только tg_send.sh самой копии: стенды проб (test_tg_send_door_codes.sh и др.) зовут
# tg_send.sh СВОЕГО стенда, и под широкую маску `*scripts/tg_send.sh` они получали бы код 1.
# Зов ворот проекта копии после «Харнес обновлён» без основы стенд не гоняет (метка TAIL_UNJUDGED):
# без основы update.py хвост не судит («судит ночной прогон»), постановку он не меняет, а «после»
# замка — своя выборка стенда. Замер 03.12: хвост 358 проверок — 5260 с из 5823 с замка 6г.
# Ворота чужих стендов (пробы в выборке) идут как есть: маска — gates.sh самой копии.
# Короткий режим (метка «короткий» в каталоге стенда): зов ворот копии с `--только X` идёт как
# X ∩ выборка — набор S обновлятора повторял бы ворота поезда; пусто — зов не гоняется, итог пуст.
GATES_SHIM = """#!/bin/bash
if [ "$1" = "@PROJECT@/scripts/tg_send.sh" ]; then
    printf '%s\\t%s\\n' "$(date +%s.%N)" "${2:0:80}" >> "@BASE@/сообщения.tsv"
    exit 1
fi
if [[ "$1" == *scripts/gates.sh ]] && [ -z "${TYPICAL_GATES_CALL:-}" ]; then
    export TYPICAL_GATES_CALL=1
    n=$(( $(ls "@BASE@"/ворота-*.log 2>/dev/null | wc -l) + 1 ))
    phase=до; [ -e "@BASE@/раскладка-была" ] && phase=после
    started=$(date +%s.%N)
    if [ "$1" = "@PROJECT@/scripts/gates.sh" ] && [ -e "@BASE@/@TAIL_UNJUDGED@" ] \\
        && cut -f2 "@BASE@/сообщения.tsv" 2>/dev/null | grep -q "^@SENT@"; then
        echo "типовая копия: хвост после сообщения без основы не гоняется — update.py его не судит" \\
            | tee "@BASE@/ворота-$n.log"
        rc=1
    elif [[ "$1" == "@PROJECT@/scripts/gates.sh" && "${2:-}" == --только && -e "@BASE@/короткий" ]]; then
        keep=$(tr '|' '\\n' <<< "$3" | grep -Fxf <(tr '|' '\\n' < "@BASE@/выборка") | paste -sd'|' -)
        if [ -z "$keep" ]; then
            printf '%s\\n' "типовая копия: короткий режим — в зове нет проверок предмета копии, не гоняется" \\
                "=== итог: 0 зелёных, 0 красных ===" | tee "@BASE@/ворота-$n.log"
            rc=0
        else
            /bin/bash "$1" --только "$keep" "${@:4}" 2>&1 | tee "@BASE@/ворота-$n.log"
            rc=${PIPESTATUS[0]}
        fi
    elif [ "$#" = 1 ]; then
        /bin/bash "$1" --только "$(cat "@BASE@/выборка")" 2>&1 | tee "@BASE@/ворота-$n.log"
        rc=${PIPESTATUS[0]}
    else
        /bin/bash "$@" 2>&1 | tee "@BASE@/ворота-$n.log"
        rc=${PIPESTATUS[0]}
    fi
    printf '%s\t%s\t%s\t%s\t%s\n' "$n" "$phase" "$started" "$(date +%s.%N)" "${*:2}" >> "@BASE@/зовы.tsv"
    exit "$rc"
fi
if [ "$#" = 1 ] && [ "$1" = "@PACKAGE@/harness/razlozhit-harnes.sh" ] && [ ! -e "@BASE@/раскладка-была" ]; then
    [ -x "@BASE@/между-воротами" ] && "@BASE@/между-воротами"
    touch "@BASE@/раскладка-была"
fi
exec /bin/bash "$@"
"""
# sudo стенда: update.py перезапускает службы через `sudo -n systemctl` — у нас это НАШИ службы.
# Перезапуск записан и «удался», прочее — отказ, как у копии без прав.
SUDO_SHIM = """#!/bin/sh
echo "$*" >> "@BASE@/sudo.log"
[ "$1" = -n ] && [ "$2" = systemctl ] && exit 0
exit 1
"""
TOY_NAME = "typical-toy"  # латиница: имя образа и контейнеров стенда, docker кириллицу не принимает
TOY_BASE = "alpine:3.20"
TOY_RED = "выкат продукта-игрушки"
TOY_LINE = "типовая копия с продуктом-игрушкой: "
TOY_CHECKS = ("suites:\n  - name: na-artefakte\n    image: артефакт\n    base: alpine:3.20\n"
              "    install: 'true'\n    manifests: []\n    timeout_s: 60\n    steps:\n      - cmd: 'true'\n")
# Ворота выката машины судят согласие по /etc/harness и просили бы кнопку у владельца: стенд зовёт двойник.
PYTHON_SHIM = """#!/bin/bash
if [ "$1" = -I ] && [ "$2" = "@PROJECT@/scripts/deploy_guard.py" ]; then
    echo "ворота стенда: двойник" | tee -a "@BASE@/журналы/ворота-стенда.log"
    exit 0
fi
exec @PYTHON@ "$@"
"""
TOY_COMPOSE = 'services:\n  {name}:\n    image: {name}:${{IMAGE_TAG:-latest}}\n    labels:\n      harness.stand: typical-toy\n    ports:\n      - "127.0.0.1:{port}:8080"\n'
OWN_SCRIPT = "scripts/typical-backup.sh"
OWN_TMUX = "scripts/typical-preview.sh"
# Свой код продукта копии: пароль в адресе базы, разбитый на два литерала (находка копии сети 10.11.2026).
OWN_PRODUCT = "app/settings.py"
OWN_PRODUCT_TEXT = 'DATABASE_URL = ("postgresql://typical:Typical2026pass"\n                "@db:5432/typical")\n'  # не-секрет: пароль стенда, судья обязан найти его в коде копии
# Сообщения владельца копии: занесённое указание, не указание и — за часы обновления — новое.
OWNER_MESSAGES = (("1794000000.1", "я тебе говорил искать по карте", 1794000000),
                  ("1794000100.2", "ок, спасибо", 1794000100))
OWNER_LATE = ("1794700000.3", "больше не перезапускай панель днём", 1794700000)
OWN_ORDER = "\n- искать дома по карте <!-- inbox:1794000000.1 -->\n"
OWN_CRON = "run-background.sh typical-backup -- "
# Договор перезапуска обновлятора (update.py МЕТКА_ПЕРЕЗАПУСКА, 14.11.2026). Обновлятор копии
# старше него сам ведёт постановку новой версии, и откатывает любая новая красная, — этого
# выпуск не исправит. Такой копии агент харнеса шлёт команду перехода (КОМАНДА_ПЕРЕХОДА
# нового выпуска); стенд ставит ею же, иначе каждый выпуск отказывал бы на данных копии.
# Канал копии после обновления — без сети (копия sample-35 16.12: укладка не закоммитилась, дверь секретов
# отказала каждому tg_send.sh, канал молчал ~10 ч). Ключи канала стенд получает только к суду: с ними
# доустановка и ворота стенда шли бы иначе, чем шли до сих пор.
CHANNEL_LINE = "типовая копия: канал копии после обновления: "
CHANNEL_CALL = "bash scripts/tg_send.sh проба"  # так канал зовёт сессия копии; дверь секретов судит эту команду
# Старт tg-dispatcher.sh копии: её загрузчик конфига, затем те же два отказа, что у диспетчера.
DISPATCHER_START = ('source "$1/scripts/lib/config.sh" && konf_zagruzit || exit 1\n'
                    '[ -n "${TG_CHAT_ID:-}" ] || { echo "в install.conf пуст TG_CHAT_ID"; exit 1; }\n'
                    '[ -n "${TG_TOKEN_FILE:-}" ] && [ -s "$TG_TOKEN_FILE" ] '
                    '|| { echo "TG_TOKEN_FILE пуст или файла нет"; exit 1; }\n')
SECRET_DOOR = ("import sys; sys.path.insert(0, sys.argv[1] + '/scripts/lib'); import secret_read; "
               "print(secret_read.bash_denial(sys.argv[2], [], sys.argv[3], sys.argv[1], sys.argv[1]) or '', end='')")
RELAUNCH_MARK = "HARNESS_UPDATE_RELAUNCHED"
BRIDGE_LINE = "типовая копия: обновлятор копии без перезапуска — ставит команда перехода нового выпуска"
