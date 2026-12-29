#!/usr/bin/env bash
# USTANOVIT.sh — установщик харнеса одним скриптом (шаги 0–9 из 01-SPEC-УСТАНОВКА.md).
#
# Что делает: под root проходит спеку установки целиком — install.conf, пользователь
#   agent + каталоги + sudoers, apt-пакеты + node, Claude Code с фиксацией версии,
#   юнит harness-agent, секреты, settings.json + переменные качества, раскладка
#   харнеса (razlozhit-harnes.sh от agent, с доставкой UNIFIED), harness.conf,
#   канал Telegram (вариант Б — свой диспетчер, дефолт и единственный
#   поддерживаемый: юнит harness-dispatcher; вариант А — telegram-плагин,
#   ЭКСПЕРИМЕНТ после приёмки: bun + .env плагина),
#   crontab демонов точно по таблице §9 и прогон каждого демона в `env -i`.
#   Каждый шаг: заголовок → команды → проверка из 01-SPEC; провал проверки —
#   стоп с именем шага и командой диагностики. Прогоны демонов не прерывают
#   установку — провалы собираются в сводку в конце.
# Принцип владельца: всё, что можно сделать кодом, — код; человеку остаётся
#   только физически неавтоматизируемое (OAuth-вход, сопряжение бота, первый
#   промпт) — список печатается в конце блоком «ОСТАЛОСЬ РУКАМИ».
# Запуск: sudo bash USTANOVIT.sh   (из каталога пакета: рядом harness/,
#   рядом или уровнем выше — UNIFIED/)
#   --dry-run : печатает каждый шаг и команды, ничего не исполняет (root не нужен)
#   --resume  : пропускает шаги с отметкой о выполнении; и без него скрипт
#               идемпотентен — повторный запуск не ломает живое
# Интерактив: все вопросы — ОДНИМ блоком в начале (имя проекта, каталоги,
#   chat_id, токен, вариант канала); если /etc/harness/install.conf уже
#   заполнен — значения берутся оттуда, вопросы пропускаются.
# Чем проверяется: bash -n и полный прогон --dry-run (печатает все шаги, exit 0).
#   Живой смоук в изоляции невозможен (apt, systemd, сеть) — установка
#   ДОКАЗЫВАЕТСЯ прогоном на чистом VPS по ЧЕК-ЛИСТ-ПРИЁМКИ.md, раздел А.

set -Eeuo pipefail

# Свежий VPS в первые минуты держит замок apt (cloud-init, unattended-upgrades):
# голый apt-get падал «Could not get lock», и установка вставала на ровном месте.
# Функция перекрывает имя во всех командах скрипта (в том числе внутри делай/eval),
# а гейт стека (check-stack-registry.py) читает пакеты и из apt-get install, и из apt_поставить.
# needrestart (Ubuntu 24.04) спрашивает про перезапуск служб даже при noninteractive;
# без терминала в переднем плане такой вопрос останавливает apt навсегда.
export DEBIAN_FRONTEND=noninteractive NEEDRESTART_MODE=a
APT_LOCK_WAIT=600
apt-get() { command apt-get -o "DPkg::Lock::Timeout=$APT_LOCK_WAIT" "$@"; }

дождаться_cloud_init() { # cloud-init первой загрузки держит apt; ждём его конца, но не дольше предела
  command -v cloud-init >/dev/null 2>&1 || return 0
  timeout "${CLOUD_INIT_WAIT:-600}" cloud-init status --wait >/dev/null 2>&1 || true
}

# ---------------------------------------------------------------- обвязка ----

# trap ERR: set -e не имеет права ронять установку молча. Любая упавшая
# команда печатает имя текущего шага, саму команду и подсказку про --resume.
CURRENT_STEP="до шагов"
CURRENT_CMD=""
trap 'rc=$?;
  cmd="$BASH_COMMAND"
  case "$cmd" in eval*) cmd="${CURRENT_CMD:-$cmd}" ;; esac
  printf "\nОШИБКА на шаге «%s» (код %s), упавшая команда:\n  %s\nПочини причину и запусти снова: %s\n" \
    "$CURRENT_STEP" "$rc" "$cmd" "${RESUME_CMD:-sudo bash USTANOVIT.sh --resume}" >&2
  FAILED_LIST+=("ОШИБКА на шаге «$CURRENT_STEP» (код $rc): $cmd — установка прервана, дальше не шла")' ERR

DRY=0
RESUME=0
SELFTEST=0
for arg in "$@"; do
  case "$arg" in
    --dry-run) DRY=1 ;;
    --resume)  RESUME=1 ;;
    --selftest) SELFTEST=1 ;;
    *) echo "неизвестный флаг: $arg (допустимы --dry-run, --resume, --selftest)" >&2
       # Ловушка с итоговой строкой ставится ниже, а ждущий фоном ждёт её и здесь.
       echo "ИТОГ ПРОГОНА УСТАНОВЩИКА: код 2, отказов 1"; exit 2 ;;
  esac
done

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SELF="$SCRIPT_DIR/$(basename "${BASH_SOURCE[0]}")"
# Чем повторить прогон: root-акт передаёт свою команду, его каталог с установщиком временный.
RESUME_CMD="${HARNESS_ROOT_ACT:-sudo bash $SELF --resume}"
# Установщик лежит в /root/starter/..., агент этот каталог не читает, а git и
# python агента при старте смотрят на текущий каталог («failed to stat …
# Permission denied» ронял самопроверку раскладчика). Все команды от агента
# идут из каталога, который читает каждый.
cd /
HARNESS_SRC="$SCRIPT_DIR/harness"
# Что должно стоять на машине, названо одним списком: harness/config/prerequisites.txt.
# shellcheck source=harness/scripts/lib/prerequisites.sh
[[ ! -r "$HARNESS_SRC/scripts/lib/prerequisites.sh" ]] || source "$HARNESS_SRC/scripts/lib/prerequisites.sh"
CONF="${HARNESS_INSTALL_CONF:-/etc/harness/install.conf}"
STAMP_DIR=/var/lib/harness/install-steps
# Журналы, которые пишет сам root: LOG_DIR принадлежит агенту, и ссылка на месте журнала
# увела бы запись root в чужой файл.
ROOT_LOG_DIR=/usr/local/lib/harness/log

# ── Проверка ответов-путей: значение проверяется ТАМ, ГДЕ ВХОДИТ ─────────────
# Улика 11.08.2026, живая установка: на вопрос «каталог кода» пришло
# «СТАРТОВ/var/www/проект» (склеенная вставка в терминал). Установщик
# принял ответ без единой проверки, и кривой путь доехал до systemd:
#   mkdir -p создал каталог ОТНОСИТЕЛЬНО текущего — успешно;
#   chown прошёл — успешно;
#   проверка шага 1 «каталоги принадлежат агенту» ПОЗЕЛЕНЕЛА (из того же cwd);
#   и только systemd отбил юнит общим словом «bad unit file setting».
# Три зелёные проверки на кривом значении — потому что каждая проверяла ФАКТ
# (каталог есть, владелец тот), а не СВОЙСТВО (путь абсолютный).
#
# Отсюда два правила, и оба здесь кодом:
#   1. ответ проверяется в момент ввода, с внятной причиной отказа;
#   2. значение проверяется ЕЩЁ РАЗ при каждом запуске, до первого шага, —
#      потому что при --resume вопросы не задаются вовсе, а конфиг мог быть
#      поправлен руками (в том числе неверно).
путь_годен() { # $1 = путь; печатает причину отказа в stdout, rc=1 при отказе
  local p="$1"
  [[ -n "$p" ]]                  || { printf 'путь пуст\n'; return 1; }
  [[ "$p" == /* ]]               || { printf 'путь должен быть АБСОЛЮТНЫМ (начинаться со «/»): «%s». Именно на этом установка встала 11.08: относительный путь дошёл до systemd\n' "$p"; return 1; }
  [[ "$p" != "/" ]]              || { printf 'корень «/» каталогом проекта быть не может\n'; return 1; }
  [[ "$p" != *[[:space:]]* ]]    || { printf 'в пути есть пробел или таб — это почти всегда склеенная вставка: «%s»\n' "$p"; return 1; }
  [[ "$p" != *..* ]]             || { printf 'в пути есть «..» — путь должен быть прямым: «%s»\n' "$p"; return 1; }
  case "$p" in
    *'$'*|*'`'*|*'"'*|*"'"*|*'|'*|*';'*|*'&'*)
      printf 'в пути есть символ оболочки ($ ` " '"'"' | ; &) — так путь не пишут: «%s»\n' "$p"; return 1 ;;
    *,*)
      # Запятая расщепляет запись Cmnd в sudoers на две: файл остаётся
      # синтаксически верным (visudo -c зелёный), а право уходит не туда —
      # панель молча теряет возможность переключать ключи (ревью спеки
      # установки панели 13.09.2026, S-08).
      printf 'в пути есть запятая — она расщепит правило sudoers панели: «%s»\n' "$p"; return 1 ;;
  esac
  return 0
}

нормализовать_путь() { # хвостовые слэши прочь: /opt/x/ и /opt/x — один каталог
  local p="$1"
  while [[ "$p" == */ && "$p" != "/" ]]; do p="${p%/}"; done
  printf '%s\n' "$p"
}

узнать_chat_id() { # $1 = токен бота → chat_id на stdout, пусто если не вышло
  # Человек всё равно должен написать боту, чтобы канал заработал. Раз так —
  # пусть пишет один раз, а число возьмёт код: переписанный руками chat_id
  # это лишний вопрос и целый класс ошибок (указание владельца 13.09.2026).
  local token="$1" tick id update
  # Функцию зовут в $(…): всё, что не chat_id, обязано идти в stderr, иначе подсказки
  # попадут в значение TG_CHAT_ID. Кириллица в имени переменной bash 5.2 не принимает.
  скажи "" >&2
  скажи "  Напишите вашему боту в Telegram любое сообщение — я возьму ваш" >&2
  скажи "  chat_id из него сам. Жду до 120 секунд (Ctrl+C — ввести числом)." >&2
  for ((tick = 0; tick < 24; tick++)); do
    id=$(curl -s --max-time 10 "${TG_API_BASE:-https://api.telegram.org}/bot${token}/getUpdates" 2>/dev/null \
         | python3 -c '
import json, sys
try:
    д = json.load(sys.stdin)
except Exception:
    sys.exit(0)
for о in reversed(д.get("result") or []):
    ч = (о.get("message") or о.get("edited_message") or {}).get("chat") or {}
    if ч.get("id"):
        print(ч["id"], о["update_id"]); break
' 2>/dev/null)
    read -r id update <<<"$id" || true
    if [[ "$id" =~ ^-?[0-9]+$ ]]; then
      printf '%s\n' "$update" > "$ROOT_LOG_DIR/сообщение-chat-id" || true
      скажи "  chat_id получен из вашего сообщения: $id" >&2
      printf '%s\n' "$id"
      return 0
    fi
    sleep 5
  done
  скажи "  сообщения не дождался — спрошу число" >&2
  return 1
}

проверить_токен() { # $1 = токен → rc 0 принят Telegram, 1 отвергнут (ok:false), 2 ответа нет или он не JSON
  # Неверный токен молча доезжал до шага 7 и там давал стоп после двух минут ожидания.
  # Адрес с токеном идёт через stdin curl, а не в argv (argv виден в ps).
  local out
  out=$(printf 'url = "%s/bot%s/getMe"\n' "${TG_API_BASE:-https://api.telegram.org}" "$1" | curl -s --max-time 15 -K - 2>/dev/null) || return 2
  python3 -c '
import json, sys
try:
    д = json.loads(sys.stdin.read())
except Exception:
    sys.exit(2)
sys.exit(0 if д.get("ok") is True else 1)
' <<<"$out"
}

вебхук_бота() { # $1 = токен → URL вебхука на stdout, пусто если его нет или ответа нет
  # Вебхук и getUpdates взаимно исключают друг друга: бот с вебхуком диспетчеру не отдаёт сообщений.
  printf 'url = "%s/bot%s/getWebhookInfo"\n' "${TG_API_BASE:-https://api.telegram.org}" "$1" \
    | curl -s --max-time 15 -K - 2>/dev/null \
    | python3 -c '
import json, sys
try:
    print((json.load(sys.stdin).get("result") or {}).get("url") or "")
except Exception:
    pass
' 2>/dev/null || true
}

диспетчер_жил() { # на этой машине диспетчер уже стартовал: очередь бота — его
  compgen -G "$LOG_DIR/tg-dispatcher.log*" >/dev/null || [[ -e "$LOG_DIR/tg_offset" ]] \
    || systemctl is-active --quiet harness-dispatcher
}

отметить_начало() { # начало ПЕРВОЙ установки — один раз; «нет» — неизвестно, старые сообщения не трогаем
  # Часы — Telegram: по ним же стоит date у сообщений, а часы новой машины могут спешить.
  local file="$ROOT_LOG_DIR/начало-установки" header stamp=нет
  if (( DRY )) || [[ -e "$file" ]]; then return 0; fi
  if ! compgen -G "$STAMP_DIR/*.done" >/dev/null && [[ ! -e "$HARNESS_ROOT/harness.conf" ]] && ! диспетчер_жил; then
    header=$(curl -s --max-time 10 -o /dev/null -D - "${TG_API_BASE:-https://api.telegram.org}/" 2>/dev/null \
      | tr -d '\r' | sed -n 's/^[Dd]ate: //p' | tail -n 1) || header=""
    [[ -z "$header" ]] || stamp=$(date -d "$header" +%s 2>/dev/null) || stamp=нет
  fi
  mkdir -p "$ROOT_LOG_DIR"
  printf '%s\n' "$stamp" > "$file"
}

спросить_бота() { # $1 = метод Bot API → ответ на stdout; rc 1 — нет токена, сети или ok:true (409 — токен занят)
  local token out
  token="$(read_saved_token)" || return 1
  out=$(printf 'url = "%s/bot%s/%s"\n' "${TG_API_BASE:-https://api.telegram.org}" "$token" "$1" \
    | curl -s --max-time 15 -K - 2>/dev/null) || return 1
  jq -e '.ok == true' >/dev/null 2>&1 <<<"$out" || return 1
  printf '%s\n' "$out"
}

забыть_старые_сообщения() { # до первого запуска диспетчера: /start, отправленный до установки, агенту не пересылается
  # Отмечается только начало очереди: сообщения старше установки и то, что дало chat_id. На первом
  # ином — стоп: лишний /start лучше потерянного слова владельца. offset=-1 не годится — забывает всю очередь.
  local start chat menu queue last count
  [[ "${INSTALL_CHANNEL_CHECK:-1}" != "0" ]] || return 0
  start="$(cat "$ROOT_LOG_DIR/начало-установки" 2>/dev/null)" || return 0
  [[ "$start" =~ ^[0-9]+$ ]] || return 0
  if диспетчер_жил; then return 0; fi
  chat="$(cat "$ROOT_LOG_DIR/сообщение-chat-id" 2>/dev/null)" || chat=""
  if menu="$(спросить_бота getMyCommands)"; then
    # Меню боту ставит диспетчер при старте: есть меню — бот служил копии на другой машине.
    jq -e '.result == []' >/dev/null 2>&1 <<<"$menu" || return 0
    if queue="$(спросить_бота getUpdates)"; then
      read -r last count < <(python3 -c '
import json, sys
начало, чат = int(sys.argv[1]), sys.argv[2]
последнее, число = "", 0
for о in json.load(sys.stdin)["result"]:
    даты = [т.get("edit_date") or т["date"] for т in о.values() if isinstance(т, dict) and "date" in т]
    if str(о["update_id"]) != чат and not (даты and max(даты) < начало):
        break
    последнее, число = о["update_id"], число + 1
print(последнее, число)
' "$start" "$chat" <<<"$queue") || true
      [[ "$last" =~ ^[0-9]+$ && "$count" =~ ^[0-9]+$ ]] || return 0   # старых нет: python напечатал одно число
      if спросить_бота "getUpdates?offset=$((last + 1))&limit=1" >/dev/null; then
        скажи "  старые сообщения боту отмечены прочитанными: $count"
        return 0
      fi
    fi
  fi
  скажи "  ВНИМАНИЕ: бот не ответил (нет сети или токен занят другим потребителем) — агент может получить старый /start"
}

спросить_токен() { # читает токен в BOT_TOKEN, пока Telegram его не примет (нет связи — берём как есть)
  local rc
  while :; do
    read -r -s -p "  токен бота от BotFather (вставьте, ввод скрыт): " BOT_TOKEN; echo
    [[ -n "$BOT_TOKEN" ]] || { скажи "      токен пустой — без него канала не будет"; continue; }
    [[ "${INSTALL_CHANNEL_CHECK:-1}" = "0" ]] && return 0
    rc=0
    проверить_токен "$BOT_TOKEN" || rc=$?
    case $rc in
      0) return 0 ;;
      2) скажи "      Telegram не ответил — токен не проверен, беру как есть"; return 0 ;;
      *) скажи "      Telegram отверг этот токен (getMe) — проверьте, что вставили его целиком, и введите снова" ;;
    esac
  done
}

предупредить_о_вебхуке() { # $1 = токен: бот с вебхуком занят, диспетчер сообщений не получит
  local url
  [[ "${INSTALL_CHANNEL_CHECK:-1}" = "0" ]] && return 0
  url="$(вебхук_бота "$1")"
  [[ -n "$url" ]] || return 0
  скажи "  ВНИМАНИЕ: у бота стоит вебхук ($url) — бот занят другим потребителем, getUpdates диспетчера не получит ничего."
  MANUAL_LIST+=("у бота стоит вебхук — снимите его (curl -s \"$TG_API/bot<токен>/deleteWebhook\") или возьмите другого бота, иначе входящие не дойдут")
}

спросить_путь() { # $1 = текст вопроса, $2 = значение по умолчанию; печатает путь
  local prompt="$1" default="$2" ans reason
  while :; do
    read -r -p "  $prompt [$default]: " ans
    ans="$(нормализовать_путь "${ans:-$default}")"
    if reason=$(путь_годен "$ans"); then printf '%s\n' "$ans"; return 0; fi
    printf '      %s\n' "$reason" >&2
    printf '      введите заново (пример: %s)\n' "$default" >&2
  done
}

сверить_пути_конфига() { # rc=1 + перечень: вызывается ДО первого шага, каждый запуск
  local bad=0 name value reason
  for name in PROJECT_DIR SECRETS_DIR LOG_DIR HEARTBEAT_DIR; do
    value="${!name:-}"
    if ! reason=$(путь_годен "$value"); then
      printf '  %s: %s\n' "$name" "$reason"
      bad=1
    fi
  done
  return "$bad"
}

проверить_юнит() { # $1 = имя шага, $2 = путь к unit-файлу
  # systemd-analyze verify ДО enable: иначе systemd отвечает общим
  # «has a bad unit file setting», и причину приходится искать в журнале.
  # Пропуск с адресом, а не молчание: на машине без systemd-analyze проверка
  # честно объявляется пропущенной.
  local step="$1" unit="$2" out
  if (( DRY )); then printf '  + systemd-analyze verify %s\n' "$unit"; return 0; fi
  if ! command -v systemd-analyze >/dev/null 2>&1; then
    printf '  ПРОПУСК: systemd-analyze нет — юнит не выверен до включения\n'
    printf '     адрес: apt-get install -y systemd; затем %s\n' "$RESUME_CMD"
    return 0
  fi
  printf '  проверка: systemd-analyze verify %s\n' "$unit"
  # verify пишет замечания в stderr и при этом часто возвращает 0 —
  # смотрим на ТЕКСТ, а не только на код: иначе проверка врёт зелёным.
  # Только про НАШ файл: verify тянет зависимости и жалуется на посторонние
  # юниты машины (улика 12.08.2026 — вечное «pure-ftpd: PIDFile ... legacy
  # directory»). Без отбора установка вставала бы из-за чужого юнита.
  out=$(systemd-analyze verify "$unit" 2>&1 | grep -F "$unit:" || true)
  if [[ -n "$out" ]]; then
    printf '%s\n' "$out" | sed 's/^/    | /'
    стоп "$step" "systemd забраковал юнит ДО включения (текст выше)" \
      "systemd-analyze verify $unit; grep -n 'WorkingDirectory\|ExecStart' $unit"
  fi
  printf '  OK: юнит выверен systemd до включения\n'
  CHECKED_LIST+=("$step: systemd-analyze verify $unit — без замечаний")
}

# сводка для финала
DONE_LIST=()      # что поставлено
CHECKED_LIST=()   # что проверено
FAILED_LIST=()    # что упало (не остановив установку)
# Строки, которые ШАГИ добавляют в блок «ОСТАЛОСЬ РУКАМИ». Подсказка, сказанная
# только в поток установки, теряется вместе с прокруткой: владелец её не
# перечитывает (ревью спеки панели 13.09.2026, S-14).
MANUAL_LIST=()

заголовок() { printf '\n==================== %s ====================\n' "$*"; }
скажи()     { printf '%s\n' "$*"; }

на_выходе() { # последняя строка вывода — одна на любой исход: её ждёт тот, кто запустил установку фоном
  local rc=$?
  trap '' TERM INT   # второй сигнал не должен отнять строку
  (( SELFTEST )) && return 0
  (( rc == 0 || ${#FAILED_LIST[@]} )) || FAILED_LIST+=("установка прервана: код $rc, место — «$CURRENT_STEP»")
  if declare -F финал >/dev/null; then финал || true; fi   # до опроса сводить нечего
  скажи ""
  скажи "ИТОГ ПРОГОНА УСТАНОВЩИКА: код $rc, отказов ${#FAILED_LIST[@]}"
}
# Без ловушек сигнала `$?` на выходе — код прошлой удачной команды, и оборванная установка назвалась бы успешной.
# HUP глушится лишь после опроса: обрыв SSH на вопросе иначе дал бы «код 0».
trap 'на_выходе' EXIT
trap 'exit 143' TERM
trap 'exit 130' INT
trap 'exit 129' HUP

стоп() { # стоп "имя шага" "что не так" "команда диагностики"
  printf '\nСТОП на шаге «%s»: %s\n' "$1" "$2" >&2
  printf 'Диагностика: %s\n' "$3" >&2
  printf 'После починки перезапустите: %s\n' "$RESUME_CMD" >&2
  # Сводка идёт ловушкой EXIT и без этой строки печатала «Упавших шагов нет»
  # после стопа (первая установка 13.10.2026: шаг 9 встал, владелец увидел «всё хорошо»).
  FAILED_LIST+=("СТОП на шаге «$1»: $2 — установка прервана, дальше не шла")
  exit 1
}

# Долгая команда шага без единой строки в логе неотличима от зависшей:
# раз в STEP_PULSE_SEC секунд пока команда жива пишем, что она идёт.
STEP_PULSE_SEC="${STEP_PULSE_SEC:-60}"
PULSE_PID=""
пульс_старт() { # $1 = команда для подписи
  (
    local t0=$SECONDS
    while sleep "$STEP_PULSE_SEC" && kill -0 "$$" 2>/dev/null; do
      printf '  … %s: идёт «%.60s», %d мин\n' "$CURRENT_STEP" "$1" $(( (SECONDS - t0) / 60 ))
    done
  ) </dev/null &
  PULSE_PID=$!
}
пульс_стоп() {
  [[ -n "$PULSE_PID" ]] || return 0
  kill "$PULSE_PID" 2>/dev/null || true
  wait "$PULSE_PID" 2>/dev/null || true
  PULSE_PID=""
}

# Прозвища продукта по умолчанию: гейт чистоты харнеса судит только
# PRODUCT_ALIASES, не имя каталога (у копии каталог «html» — слово разметки).
# Копии, где имя каталога и есть имя продукта, без этого потеряли бы проверку
# молча. Заданные прозвища и пустое имя файл не меняют; повтор безвреден.
# $1 — harness.conf (может быть ссылкой: правится цель), $2 — имя продукта.
default_product_aliases() {
  local conf="$1" name="$2"
  [ -n "$name" ] || return 0
  if grep -q '^PRODUCT_ALIASES=""$' "$conf"; then
    sed -i --follow-symlinks "s|^PRODUCT_ALIASES=\"\"\$|PRODUCT_ALIASES=\"$name\"|" "$conf"
  elif ! grep -q '^PRODUCT_ALIASES=' "$conf"; then
    printf 'PRODUCT_ALIASES="%s"\n' "$name" >> "$conf"
  fi
}

# Единственная дверь всех команд шагов: ввод закрыт, чтобы ни apt, ни чужая
# обёртка не вставали на чтении терминала, как бы ни был запущен установщик.
# Пульс останавливает финал, если команда упала и set -e вышел из функции.
# Код команды отдаётся после пульса: в «if делай …» set -e молчит, и без rc
# функция отдавала код пульс_стоп (0) — отказ pip шёл в «сделано».
делай() { # печатает команду; в живом режиме исполняет (eval — ради пайпов/редиректов)
  printf '  + %s\n' "$1"
  CURRENT_CMD="$1"   # для trap ERR: печатать саму команду, а не «eval "$1"»
  if (( ! DRY )); then
    пульс_старт "$1"
    eval "$1" </dev/null
    local rc=$?
    пульс_стоп
    return "$rc"
  fi
}

делай_тихо() { # исполняет без печати команды (для команд с секретами печатаем легенду)
  printf '  + %s\n' "$1"
  CURRENT_CMD="$1 (реальная команда скрыта — секрет)"
  if (( ! DRY )); then
    пульс_старт "$1"
    eval "$2" </dev/null
    local rc=$?
    пульс_стоп
    return "$rc"
  fi
}

проверка() { # проверка "имя шага" "описание" "команда-проверка" "команда диагностики"
  printf '  проверка: %s\n' "$3"
  if (( DRY )); then return 0; fi
  # Проверка идёт и минуты (самопроверка раскладчика): без пульса она неотличима от зависшей, а
  # провал без вывода заставлял гонять её заново, чтобы узнать причину.
  local out rc=0; out="$(mktemp)"
  пульс_старт "$2"
  eval "$3" >"$out" 2>&1 </dev/null || rc=$?
  пульс_стоп
  if (( rc == 0 )); then
    rm -f "$out"
    printf '  OK: %s\n' "$2"
    CHECKED_LIST+=("$1: $2")
  else
    вывод_провала "$out" >&2
    rm -f "$out"
    стоп "$1" "провалена проверка: $2" "$4"
  fi
}

вывод_провала() { # $1=файл вывода: строки «ПЛОХО», затем хвост; длинные ключи скрыты — журнал установки читают
  local hide='s/[A-Za-z0-9_:-]{32,}/<скрыто>/g'
  [[ -s "$1" ]] || { printf '  вывода у проверки нет\n'; return 0; }
  if grep -q 'ПЛОХО' "$1"; then
    printf '  строк «ПЛОХО»: %s\n' "$(grep -c 'ПЛОХО' "$1")"
    grep -m 40 'ПЛОХО' "$1" | sed -E "$hide; s/^ */    /"
  fi
  printf '  конец вывода:\n'
  tail -n 15 "$1" | sed -E "$hide; s/^/    /"
}

записать_sudoers() { # записать_sudoers путь  (содержимое — stdin): через временный файл и visudo -cf
  # Битый файл в sudoers.d ломает sudo целиком, а не одно правило, поэтому в
  # /etc/sudoers.d он попадает только проверенным.
  local path="$1" content tmp
  content="$(cat)"
  printf '  + записать файл %s (права 440, владелец root:root, после visudo -cf):\n' "$path"
  printf '%s\n' "$content" | sed 's/^/    | /'
  (( DRY )) && return 0
  tmp="$(mktemp)"
  printf '%s\n' "$content" > "$tmp"
  visudo -cf "$tmp" >/dev/null || { rm -f "$tmp"; стоп "$CURRENT_STEP" "sudoers $path не прошёл visudo -cf — в sudoers.d не положен" "visudo -cf <файл>"; }
  install -o root -g root -m 0440 "$tmp" "$path"
  rm -f "$tmp"
}

дополнить_settings_json() { # $1=путь: дописывает наши ключи, остальное (enabledPlugins и пр.) не трогает
  # Перезапись файла целиком стирала enabledPlugins: плагины шага 8 после
  # обновления оставались установленными, но выключенными.
  python3 -I - "$1" <<'PY'
import json, shutil, sys
путь = sys.argv[1]
try:
    д = json.load(open(путь, encoding="utf-8"))
    if not isinstance(д, dict):
        raise ValueError("не объект")
except FileNotFoundError:
    д = {}
except ValueError:
    shutil.copy2(путь, путь + ".bak-broken")  # чужое не теряем: битый файл остаётся рядом
    д = {}
д["language"] = "russian"
разрешения = д.get("permissions")
if not isinstance(разрешения, dict):
    разрешения = {}
разрешения["defaultMode"] = "bypassPermissions"
д["permissions"] = разрешения
with open(путь, "w", encoding="utf-8") as f:
    json.dump(д, f, ensure_ascii=False, indent=2)
    f.write("\n")
PY
}

add_quality_exports() { # $1=профиль оболочки: дописать переменные качества, которых в нём нет
  local v
  for v in CLAUDE_CODE_DISABLE_ADAPTIVE_THINKING=1 CLAUDE_CODE_AUTO_COMPACT_WINDOW=800000 DISABLE_AUTOUPDATER=1; do
    grep -q "${v%%=*}" "$1" 2>/dev/null || echo "export $v" >> "$1"
  done
}

ос_поддерживается() { # $1=файл os-release → rc 0 для Ubuntu 22.04 и 24.04
  ( # подоболочка: os-release кладёт в окружение свои ID и VERSION_ID
    # shellcheck source=/dev/null
    . "$1" 2>/dev/null || exit 1
    [[ "${ID:-}" == ubuntu && ( "${VERSION_ID:-}" == 22.04 || "${VERSION_ID:-}" == 24.04 ) ]]
  )
}

проверить_ос_установки() { # не Ubuntu 22.04/24.04: громко, и дальше — только по слову человека
  local os_file="${1:-/etc/os-release}" answer
  ос_поддерживается "$os_file" && return 0
  скажи "ВНИМАНИЕ: установщик проверен на Ubuntu 22.04 и 24.04, а здесь: $(. "$os_file" 2>/dev/null; printf '%s' "${PRETTY_NAME:-неизвестная система}")." >&2
  скажи "         На другой системе возможны отсутствие sudo и пакета docker-compose-v2, иная версия python." >&2
  (( DRY )) && return 0
  if [[ -t 0 ]]; then
    read -r -p "  Продолжить на свой риск? [y/N] " answer
    [[ "$answer" =~ ^[YyДд] ]] && return 0
    скажи "остановлено по вашему слову" >&2; exit 1
  fi
  скажи "ввод не терминал — спросить некого: остановлено, система не из проверенных (Ubuntu 22.04/24.04)" >&2
  exit 1
}

журнал_агента() { # $1 = журнал в каталоге агента: заводит и пишет его агент
  # Файл, заведённый root-ом, агенту закрыт — ротация (su agent) и демоны падают на
  # «Permission denied»; прежние root-овые возвращает шаг 1б.
  делай "sudo -u $AGENT_USER touch '$1'"
}

записать_файл() { # записать_файл путь права владелец  (содержимое — stdin)
  local path="$1" mode="$2" owner="$3" content
  content="$(cat)"
  printf '  + записать файл %s (права %s, владелец %s):\n' "$path" "$mode" "$owner"
  printf '%s\n' "$content" | sed 's/^/    | /'
  if (( ! DRY )); then
    mkdir -p "$(dirname "$path")"
    printf '%s\n' "$content" > "$path"
    chmod "$mode" "$path"
    chown "$owner" "$path"
  fi
}

отметить() { (( DRY )) || { mkdir -p "$STAMP_DIR"; touch "$STAMP_DIR/$1.done"; }; }

# ── root и пути агента ──────────────────────────────────────────────────────
# Имя в своём каталоге агент подменит ссылкой в любой миг между проверкой и действием,
# поэтому root там не пишет и прав не меняет: действует агент. Судит это перебором
# scripts/test_installer_agent_paths.py.

only_root_above() { # $1=путь: ни один каталог над ним агенту не принадлежит и не доступен на запись
  local start step
  for start in "$(dirname "$1")" "$(readlink -m "$(dirname "$1")")"; do
    step="$start"
    while :; do
      if [[ -e "$step" || -L "$step" ]]; then
        [[ "$(stat -c %U "$step")" != "$AGENT_USER" ]] || return 1
        ! запуск_от_агента "$AGENT_USER" test -w "$step" || return 1
      fi
      [[ "$step" != / ]] || break
      step="$(dirname "$step")"
    done
  done
}

agent_dir() { # $1=каталог агента, $2=права (пусто — не менять), $3=группа (пусто — своя)
  local dir="$1" mode="${2:-}" group="${3:-$AGENT_USER}"
  запуск_от_агента "$AGENT_USER" sh -c 'mkdir -p "$1" && [ -O "$1" ] && chgrp "$3" "$1" && { [ -z "$2" ] || chmod "$2" "$1"; }' \
    _ "$dir" "$mode" "$group" 2>/dev/null && return 0
  only_root_above "$dir" || { скажи "  ОТКАЗ: $dir — не каталог агента, а имя в каталоге агента: root по нему не идёт" >&2; return 1; }
  # Имя держит каталог root, подменить его агент не может. Права без $2 остаются прежними.
  mkdir -p "$dir" && chown -h "$AGENT_USER:$group" "$dir" && { [[ -z "$mode" ]] || chmod "$mode" "$dir"; }
}

send_to_agent() { # $1=каталог, который читает root, $2=каталог агента: читает root, пишет агент
  запуск_от_агента "$AGENT_USER" mkdir -p "$2" \
    && tar -C "$1" -cf - . | запуск_от_агента "$AGENT_USER" tar -C "$2" -xpf -
}

place_harness_conf() { # $1=образец, $2=harness.conf: живой не затирается
  local sample="$1" conf="$2"
  if [[ -L "$conf" ]]; then # ссылка ведёт в каталог агента: пропавший файл возвращает он сам
    запуск_от_агента "$AGENT_USER" sh -c '[ -e "$1" ] || { umask 022; cat > "$1"; }' _ "$conf" < "$sample"
  elif [[ -f "$conf" ]]; then
    скажи "harness.conf уже живой — не трогаю"
  else
    install -m 0644 "$sample" "$conf"
  fi
}

read_saved_token() { # токен из файла → stdout; rc 1 — файла нет или в нём не токен
  # Файл пишет агент, а curl -K читает настройки: лишняя строка стала бы его ключом output под root.
  local token
  if id -u "$AGENT_USER" >/dev/null 2>&1; then
    token="$(запуск_от_агента "$AGENT_USER" cat "$TG_TOKEN_FILE" 2>/dev/null)" || return 1
  else
    token="$(cat "$TG_TOKEN_FILE" 2>/dev/null)" || return 1
  fi
  [[ "$token" =~ ^[A-Za-z0-9:_-]+$ ]] || return 1
  printf '%s' "$token"
}

release_key_allowed() { # пускает ли список выпуска эту копию; решение одно на чистую установку и --resume
  # Любой сбой судьи — отказ: неверно закреплённый ключ хуже отсутствующего.
  local why
  why="$(python3 -I "$HARNESS_SRC/scripts/lib/release_key_pin.py" --allowed "$HARNESS_SRC/config/release-signers" "$PROJECT_NAME" 2>&1)" && return 0
  скажи "  ключ выпуска не закреплён: ${why##*$'\n'}"
  return 1
}
pin_release_key() { # ключ проверки выпусков — root-ом и только при чистой установке
  # Живой копии ключ из пакета не ставится: пакет там правит агент, и доверие к ключу
  # равнялось бы доверию к агенту.
  local sample="$HARNESS_SRC/config/release-signers" key="$HARNESS_ROOT/release-signers"
  [[ -z "${HARNESS_ROOT_ACT:-}" && -z "$RELEASE_SIGNERS_FILE" && ! -e "$HARNESS_ROOT/harness.conf" && ! -L "$HARNESS_ROOT/harness.conf" ]] || return 0
  ! compgen -G "$STAMP_DIR/*.done" >/dev/null || return 0
  [[ -f "$key" || -f "$sample" ]] || { скажи "  в пакете нет ключа выпуска ($sample) — подпись обновлений проверяться не будет"; return 0; }
  release_key_allowed || return 0
  [[ -f "$key" ]] || делай "install -D -o root -g root -m 0644 '$sample' '$key'"
  RELEASE_SIGNERS_FILE="$key"
}
pin_release_key_on_resume() { # живая копия: этот же прогон закроет право панели, и ключ класть станет нечем
  # Паспорт дописывает не шаг 0: на --resume он пропущен по отметке. Строка — только когда лежащий ключ
  # прочёл и сверил агент: с нечитаемым или чужим ключом копия отвергла бы все выпуски.
  local sample="$HARNESS_SRC/config/release-signers" key="$HARNESS_ROOT/release-signers" lib="$HARNESS_SRC/scripts/lib"
  local finger tag commit step signers
  (( RESUME )) && [[ -z "$RELEASE_SIGNERS_FILE" && -f "$sample" ]] || return 0
  # Под root-act файл не кладётся: выпуск уже сверен лежащим, а оборваться могла лишь строка паспорта.
  [[ -z "${HARNESS_ROOT_ACT:-}" || -f "$key" ]] || return 0
  release_key_allowed || return 0
  finger="$(python3 -I "$lib/release_key_pin.py" --fingerprint "$sample")" || return 0
  tag="v$(cat "$SCRIPT_DIR/VERSION" 2>/dev/null)" || true
  commit="$(запуск_от_агента "$AGENT_USER" git -C "$SCRIPT_DIR" rev-parse -q --verify "refs/tags/$tag^{commit}" 2>/dev/null)" || commit=""
  for step in key passport; do
    signers="$sample"; [[ "$step" = key ]] || signers="$key"
    if [[ -n "${HARNESS_ROOT_ACT:-}" ]]; then   # репозитория рядом нет, подпись сверил root-act: агенту осталось прочесть ключ
      [[ "$step" = key ]] || запуск_от_агента "$AGENT_USER" test -r "$key"
    else
      запуск_от_агента "$AGENT_USER" python3 -I "$lib/release_signature.py" --verify "$SCRIPT_DIR" "$tag" "$commit" "$signers"
    fi || { скажи "  ключ выпуска не закреплён: агент не сверил $signers с выпуском $tag"; return 0; }
    делай "python3 -I '$lib/release_key_pin.py' $step '$finger'" || { скажи "  ключ выпуска не закреплён"; return 0; }
  done
  RELEASE_SIGNERS_FILE="$key"
}
уже_сделан() { (( RESUME )) && [[ -f "$STAMP_DIR/$1.done" ]]; }

идёт_установка() { # метка для run-background.sh: пока этот процесс жив, демоны не пишут владельцу и не обновляют харнес
  скажи "  + метка «идёт установка» в $STATE_DIR (pid $$): фоновые процессы идут тихо"
  (( DRY )) && return 0
  # shellcheck source=/dev/null
  source "$HARNESS_SRC/scripts/lib/install_mark.sh"
  # STATE_DIR на части машин — каталог агента: метку там ставит он сам, root — только в каталоге root.
  # Без метки установка идёт дальше: ссылкой на её месте агент не должен останавливать root-акт.
  { if only_root_above "$STATE_DIR/$INSTALL_MARK_NAME"; then install_mark_set "$STATE_DIR" "$$" "$PROJECT_DIR"
    else запуск_от_агента "$AGENT_USER" bash -c "$(declare -f install_proc install_mark_set); INSTALL_MARK_NAME='$INSTALL_MARK_NAME'; install_mark_set \"\$@\"" _ "$STATE_DIR" "$$" "$PROJECT_DIR"
    fi; } || скажи "  метка не поставлена — демоны могут написать владельцу посреди установки"
}

завести_готовые_ключи() { # ACCOUNT_KEY_FILES: файлы с ключами `claude setup-token` через пробел; пусто — владелец войдёт сам
  # Ключ даёт владелец при установке, поэтому организация дописывается в эталон сразу; её
  # называет живой вызов. Путь к ключу не печатается: имя файла само бывает секретом.
  # Новый ключ ждёт проверки во временном файле: на место его ставит дверь, прежний не затирается.
  # Каталог секретов принадлежит агенту: root читает только файл владельца, пишет и удаляет агент.
  local file name temp out rc number=0 door="$PROJECT_DIR/scripts/account-switch.py"
  READY_KEYS=0
  # Обрыв посреди живого вызова не оставляет ключа во временном файле. HUP установщик глушит раньше.
  trap 'запуск_от_агента "$AGENT_USER" rm -f -- "$SECRETS_DIR"/.account-key-*.new; exit 143' TERM
  trap 'запуск_от_агента "$AGENT_USER" rm -f -- "$SECRETS_DIR"/.account-key-*.new; exit 130' INT
  for file in ${ACCOUNT_KEY_FILES:-}; do
    number=$((number + 1)); name="key-$number"; temp=".account-key-$number.new"
    скажи "  + готовый ключ $number → профиль $name (account-switch.py --профиль-добавить --орг-владельца)"
    (( DRY )) && continue
    if ! запуск_от_агента "$AGENT_USER" sh -c 'umask 077; rm -f -- "$1"; cat > "$1" || { rm -f -- "$1"; exit 1; }' \
           _ "$SECRETS_DIR/$temp" 2>/dev/null < "$file"; then
      FAILED_LIST+=("готовый ключ $number: файл не прочитан — проверьте ACCOUNT_KEY_FILES"); continue
    fi
    rc=0
    out=$(sudo -H -u "$AGENT_USER" python3 "$door" --профиль-добавить "$name" --подпись "Ключ $number" \
            --ключ "account-key-$number" --ключ-из "$temp" --орг-владельца 2>&1) || rc=$?
    запуск_от_агента "$AGENT_USER" rm -f -- "$SECRETS_DIR/$temp"
    if (( rc == 0 )) && [[ "$out" == *"ключ возвращён"* ]]; then
      READY_KEYS=1; DONE_LIST+=("профиль $name: пропавший ключ возвращён")
    elif (( rc == 0 )); then
      (( READY_KEYS )) || sudo -H -u "$AGENT_USER" python3 "$door" --запуск "$name" >/dev/null 2>&1 \
        || { FAILED_LIST+=("профиль $name заведён, но запуском не стал: account-switch.py --запуск $name"); continue; }
      READY_KEYS=1; DONE_LIST+=("аккаунт по готовому ключу: профиль $name")
    elif [[ "$out" == *"уже заведён"* ]]; then
      READY_KEYS=1
      [[ "$out" != *"с другим ключом"* ]] \
        || FAILED_LIST+=("готовый ключ $number не принят: профиль $name уже заведён с другим ключом, прежний не тронут; новый передайте в списке после прежнего")
    else
      FAILED_LIST+=("готовый ключ $number не принят: $out")
    fi
  done
  trap 'exit 143' TERM
  trap 'exit 130' INT
}

# ── первый коммит каркаса и заготовка журнала пакета ────────────────────────
# Без репозитория и первого коммита три гейта красны, а ручной первый коммит на
# свежей установке стоил пяти кругов pre-commit: хук судит импорт 677 файлов как
# разработку. Поэтому коммит делает установщик, дверью, которая у пайплайна уже
# есть (HARNESS_PIPELINE_FORCE + причина, строка остаётся в журнале обходов), —
# второй двери не заводим. Запуск от агента: репозиторий и хуки принадлежат ему.
# AS_AGENT — дверь стенда: пустое значение = без sudo (пробе нужен не root).
APT_UPDATE="DEBIAN_FRONTEND=noninteractive apt-get update"

apt_поставить() { # пакеты шага 2 и зависимости других шагов ставятся одним способом
  DEBIAN_FRONTEND=noninteractive apt-get install -y "$@"
}

положить_пакет() { # $1=откуда, $2=куда, $3=метка: отличающаяся старая копия отодвигается целиком
  # Слияние поверх старой копии оставляло файлы, убранные новой версией, и гейт имён
  # останавливал первый коммит. Старое не удаляется: оно уходит рядом в .bak-<метка>.
  local src="$1" dst="$2" stamp="$3" s_head d_head
  # Источник старше копии агента: откат версии хуже, чем ничего не делать.
  s_head="$(git -C "$src" rev-parse HEAD 2>/dev/null)" \
    && d_head="$(запуск_от_агента "$AGENT_USER" git -C "$dst" rev-parse HEAD 2>/dev/null)" && [ "$s_head" != "$d_head" ] \
    && запуск_от_агента "$AGENT_USER" git -C "$dst" merge-base --is-ancestor "$s_head" "$d_head" 2>/dev/null \
    && { скажи "  копия агента новее источника — не трогаю: $dst"; return 0; }
  # Источник читает root (/root агенту закрыт), остальное в своём каталоге делает агент.
  send_to_agent "$src" "$dst.new-$stamp" || return 1
  # __pycache__ и *.pyc рождаются при каждом запуске и не считаются отличием.
  запуск_от_агента "$AGENT_USER" bash -c '
    set -e
    dst="$1"; new="$2"; old="$3"
    if [ -n "$(ls -A "$dst" 2>/dev/null)" ]; then
      if diff -rq -x .git -x __pycache__ -x "*.pyc" "$new" "$dst" >/dev/null 2>&1; then
        cp -a "$new/." "$dst/"; rm -rf "$new"; exit 0
      fi
      mv -T "$dst" "$old"
    fi
    mv -T "$new" "$dst"' _ "$dst" "$dst.new-$stamp" "$dst.bak-$stamp"
}

записать_версию_пакета() { # $1=пользователь агента, $2=каталог пакета, $3=файл версии (как у update.py)
  # Формат тот же, что у update.py:записать_версию; без git-коммита писать нечего.
  local commit
  # git от агента: под root он исполнил бы команды из .git/config, который пишет агент.
  commit="$(запуск_от_агента "$1" git -C "$2" rev-parse HEAD 2>/dev/null)" || { скажи "  пакет без git — версия не записана"; return 0; }
  запуск_от_агента "$1" python3 -I -c '
import json, os, sys, time
f, c = sys.argv[1], sys.argv[2]
tmp = f + ".tmp"
open(tmp, "w", encoding="utf-8").write(json.dumps({"коммит": c, "дата": time.strftime("%Y-%m-%d %H:%M:%S")}, ensure_ascii=False))
os.replace(tmp, f)' "$3" "$commit"
}

запуск_от_агента() { # $1=пользователь агента, дальше команда
  local user="$1"; shift
  if [[ -v AS_AGENT ]]; then ${AS_AGENT:+$AS_AGENT} "$@"; else sudo -u "$user" "$@"; fi
}

от_агента() { # $1=функция этого файла, дальше доводы: исполняет её пользователь агента
  # Файлы агента правит он сам: root пошёл бы по его ссылке и переписал чужой файл.
  запуск_от_агента "$AGENT_USER" bash -c "$(declare -f "$1"); \"\$@\"" _ "$@"
}

append_login_org() { # $1=harness.conf, $2=uuid организации: дописать к списку, если его там нет
  local conf="$1" org="$2" old
  old="$(sed -n 's|^LOGIN_EXPECTED_ORG="\(.*\)"$|\1|p' "$conf" | tail -1)"
  case " $old " in *" $org "*) return 0 ;; esac
  if grep -q '^LOGIN_EXPECTED_ORG=' "$conf"; then
    sed -i --follow-symlinks "s|^LOGIN_EXPECTED_ORG=.*|LOGIN_EXPECTED_ORG=\"${old:+$old }$org\"|" "$conf"
  else
    printf 'LOGIN_EXPECTED_ORG="%s"\n' "$org" >> "$conf"
  fi
}

set_product_path() { # $1=harness.conf, $2=путь продукта
  sed -i --follow-symlinks "s|^PRODUCT_PATH=\"\"\$|PRODUCT_PATH=\"$2\"|" "$1"
}

личность_коммитов() { # $1=пользователь, $2=каталог репозитория: имя и почта, если не заданы
  [[ -n "$(запуск_от_агента "$1" git -C "$2" config user.email || true)" ]] \
    || запуск_от_агента "$1" git -C "$2" config user.email "harness-agent@localhost"
  [[ -n "$(запуск_от_агента "$1" git -C "$2" config user.name || true)" ]] \
    || запуск_от_агента "$1" git -C "$2" config user.name "harness-agent"
}

зафиксировать_пакет() { # $1=пользователь, $2=каталог пакета: гейт package_sync краснеет на грязном пакете
  запуск_от_агента "$1" test -d "$2/.git" || запуск_от_агента "$1" git -C "$2" init -q
  личность_коммитов "$1" "$2"
  запуск_от_агента "$1" git -C "$2" add -A
  # add -A берёт всё подряд: число файлов — вслух, секрет — отказ (судья тот же, что у хука).
  скажи "  в коммит пакета: $(запуск_от_агента "$1" git -C "$2" diff --cached --name-only | wc -l) файл(ов)"
  if ! (cd "$2" && запуск_от_агента "$1" bash "$2/harness/scripts/check-secrets.sh" --staged "$2" >&2); then
    запуск_от_агента "$1" git -C "$2" reset -q
    скажи "  в пакете есть похожее на секрет — коммит пакета не сделан"; return 1
  fi
  запуск_от_агента "$1" git -C "$2" diff --cached --quiet \
    || запуск_от_агента "$1" git -C "$2" commit -q -m "Пакет как установлен (установщик)"
}

раскладка_была() { # дошла ли раскладка до конца; опись пишется раньше, след «начат» отличает обрыв после неё
  [[ -f "$STAMP_DIR/шаг_7а.done" ]] || { [[ -f "$PROJECT_DIR/.layout-manifest" && ! -f "$STAMP_DIR/шаг_7а.начат" ]]; }
}

версия_копии() { # $1=каталог пакета, дальше — чем запускать git: «0.19.9 (0123abcd)»
  local dir="$1" name sha; shift
  name="$(grep -m1 -oE 'Выпуск [0-9.]+[0-9]' "$dir/ЧТО-НОВОГО.md" 2>/dev/null || true)"
  sha="$("$@" git -C "$dir" rev-parse --short=8 HEAD 2>/dev/null || true)"
  printf '%s (%s)' "${name:-версия без номера}" "${sha:-без git}"
}

отложить_прерванную() { # $1=запущенный пакет, $2=копия агента, $3=метка: чужую версию от прерванной попытки — в .bak
  local src="$1" dst="$2" stamp="$3" running standing conf
  # Запуск из самой копии и root-акт обновления (копию ведёт оно) версию не выбирают.
  [[ -z "${HARNESS_ROOT_ACT:-}" && "$(cd "$src" && pwd)" != "$dst" && -n "$(ls -A "$dst" 2>/dev/null)" ]] || return 0
  running="$(версия_копии "$src")"; standing="$(версия_копии "$dst" запуск_от_агента "$AGENT_USER")"
  [[ "$running" != "$standing" ]] || return 0
  скажи "  запущен пакет: $running, стоит копия: $standing"
  if раскладка_была; then return 0; fi
  # Откатывать нечего: первая раскладка не завершалась, и судить надо запущенную версию.
  # Каталог копий прерванная попытка могла оставить за root — двигает его агент.
  chown -h "$AGENT_USER" "$(dirname "$dst")"
  запуск_от_агента "$AGENT_USER" mv -T "$dst" "$dst.bak-$stamp" || return 1
  скажи "  прошлая установка не дошла до конца — ставлю запущенный, прежняя копия в $dst.bak-$stamp"
  # Образец harness.conf от той же попытки, никем не правленный: свой положит шаг 7-а.
  conf="$(dirname "$CONF")/harness.conf"
  if запуск_от_агента "$AGENT_USER" cmp -s "$conf" "$dst.bak-$stamp/harness/config/harness.conf"; then rm -f "$conf"; fi
}

журнал_пакета_заготовка() { # печатает заготовку docs/ИЗМЕНЕНИЯ-ПАКЕТА.md с записью за сегодня
  cat <<EOF
# ИЗМЕНЕНИЯ-ПАКЕТА — журнал правок пакета (живёт в ПРОЕКТЕ)

Каждая правка харнеса даёт здесь строку со статусом доказанности — иначе гейт
\`scripts/compare-with-package.py\` не пропустит коммит. Строка ищется по дате
«| ДД.ММ |», поэтому в день правки нужна строка с сегодняшней датой.

Статусы: «доказано здесь» · «доказано селфтестом» · «ждёт чистого VPS».

| дата | что | статус |
|---|---|---|
| $(date +%d.%m) | установка: каркас разложен установщиком, первый коммит сделан им же | доказано селфтестом (раскладчик) |
EOF
}

первый_коммит_каркаса() { # $1=каталог проекта, $2=пользователь агента
  local dir="$1" user="$2" msg
  if запуск_от_агента "$user" git -C "$dir" rev-parse -q --verify HEAD >/dev/null 2>&1; then
    скажи "  первый коммит уже есть — не трогаю"; return 0
  fi
  [[ -L "$dir/.git/hooks/pre-commit" ]] \
    || { скажи "  pre-commit не подключён раскладчиком — первый коммит не делаю"; return 1; }
  личность_коммитов "$user" "$dir"
  if [[ ! -f "$dir/docs/ИЗМЕНЕНИЯ-ПАКЕТА.md" ]]; then
    запуск_от_агента "$user" mkdir -p "$dir/docs"
    журнал_пакета_заготовка | запуск_от_агента "$user" tee "$dir/docs/ИЗМЕНЕНИЯ-ПАКЕТА.md" >/dev/null
  fi
  запуск_от_агента "$user" git -C "$dir" add -A
  msg="$(mktemp)"; chmod 644 "$msg"
  printf 'Первый коммит каркаса харнеса (установщик)\n\nКаркас разложен razlozhit-harnes.sh; коммит сделан установщиком через\nчестную дверь пайплайна, а не разработкой.\n' > "$msg"
  local rc=0
  запуск_от_агента "$user" env HARNESS_PIPELINE_FORCE=1 \
    HARNESS_PIPELINE_WHY="первый коммит каркаса: делает установщик" \
    git -C "$dir" commit -q -F "$msg" || rc=$?
  rm -f "$msg"
  return "$rc"
}

# ── узкий sudoers агента на ЧТЕНИЕ для диагностики ──────────────────────────
# Без root агент не видит ни фаервол, ни журнал юнита, ни слушающие порты, и
# диагностика встаёт на «нужен владелец». Правила — точные строки с полными
# путями (command -v), без звёздочек: любая лишняя опция была бы дверью на
# запись (journalctl --rotate, ufw allow). Юниты и длины журнала перечислены.
JOURNAL_UNITS=(harness-agent harness-dispatcher harness-panel harness-firewall harness-sentinel-boot nginx php8.3-fpm docker)
JOURNAL_LENGTHS=(50 200)

правила_чтения_sudoers() { # $1=пользователь агента → содержимое файла sudoers на stdout
  local user="$1" jc ss ufw unit n rules=()
  jc="$(command -v journalctl)" || { echo "нет journalctl" >&2; return 1; }
  ss="$(command -v ss)" || { echo "нет ss" >&2; return 1; }
  ufw="$(command -v ufw || true)"
  # ufw ставится не нами: нет его — нет и правил на него, это не отказ установки.
  if [[ -n "$ufw" ]]; then rules+=("$ufw status" "$ufw status verbose" "$ufw status numbered"); fi
  rules+=("$ss -ltnp")
  for unit in "${JOURNAL_UNITS[@]}"; do
    for n in "${JOURNAL_LENGTHS[@]}"; do rules+=("$jc -u $unit --no-pager -n $n"); done
  done
  printf '# Диагностика агента: только чтение, точные команды без подстановок.\n'
  local IFS=,
  printf '%s ALL=(root) NOPASSWD: %s\n' "$user" "${rules[*]/#/ }"
}

# ── установка без sudo владельца: что агенту нужно от root, делает установщик ──
# Всё ниже — функции без побочных эффектов на /etc (печатают правила на stdout
# или работают с тем, что им передали), чтобы стенд без root мог их судить.

package_check_ids() { # id службы потока проверок, по одному в строке; rc 1 — списка нет или в нём не id
  # Эти id становятся правилами sudo, юнитами root и командами шагов: запятая дала бы агенту ALL,
  # точка с запятой — команду root. Слой установки пишет агент, поэтому только библиотека пакета.
  local ids
  # Точка в конце: иначе $(…) срезал бы хвостовые переводы строк, и пустой id прошёл бы невидимым.
  ids="$(python3 -I "$HARNESS_SRC/scripts/lib/process_library.py" --package-only checks-ids && echo .)" || return 1
  ids="${ids%$'\n.'}"
  ! LC_ALL=C grep -qvxE '[a-z0-9][a-z0-9-]*' <<<"$ids" || { echo "в списке службы проверок не id: ${ids@Q}" >&2; return 1; }
  printf '%s\n' "$ids"
}

свои_юниты() { # $1=установщик $2=каталог harness пакета, дальше id службы проверок → имена юнитов по одному
  # Список собирается из пакета, а не пишется звёздочкой: «harness-*» в sudoers
  # отдал бы агенту и чужой юнит с таким же началом имени.
  local installer="$1" pkg="$2" id f; shift 2
  {
    grep -o 'записать_файл /etc/systemd/system/harness-[a-z-]*\.\(service\|timer\)' "$installer" | sed 's|.*/||'
    for f in "$pkg"/panel/harness-*.service.in; do [[ -e "$f" ]] && basename "$f" .in; done
    for id in "$@"; do printf 'harness-%s.service\nharness-%s.timer\n' "$id" "$id"; done
  } | sort -u | grep . # пусто — провал: правило без юнитов молча ничего не даст
}

правила_юнитов_sudoers() { # $1=пользователь, дальше имена юнитов → файл sudoers на stdout
  local user="$1" sc unit action rules=(); shift
  sc="$(command -v systemctl)" || { echo "нет systemctl" >&2; return 1; }
  for unit in "$@"; do
    for action in restart start stop status; do rules+=("$sc $action $unit"); done
  done
  printf '# Управление своими юнитами харнеса: точные имена, без подстановок.\n'
  local IFS=,
  printf '%s ALL=(root) NOPASSWD: %s\n' "$user" "${rules[*]/#/ }"
}

правило_перезагрузки() { # $1=пользователь $2=harness.conf → строка sudoers на stdout, если владелец включил ключ
  # Перезагрузку сервера агент решает сам только в окне ротации — это ключ
  # владельца; без ключа права на reboot нет вовсе.
  local user="$1" conf="$2" rb
  grep -qE '^AUTO_REBOOT_IN_ROTATION="?1"?[[:space:]]*(#.*)?$' "$conf" 2>/dev/null || return 0
  rb="$(command -v reboot)" || { echo "нет reboot" >&2; return 1; }
  printf '# Перезагрузка в окне ротации: включена ключом AUTO_REBOOT_IN_ROTATION=1.\n'
  # Пустые кавычки — «только без аргументов»: голое имя разрешило бы `reboot -f -f`
  # (перезагрузка без остановки служб и синхронизации дисков).
  printf '%s ALL=(root) NOPASSWD: %s ""\n' "$user" "$rb"
}

подсети_docker() { # IPv4-подсети всех bridge-сетей docker, по одной в строке; нет docker — пусто и rc 2
  # Фактические подсети, а не весь 172.16/12: на хостингах с внутренней сетью или
  # VPN в этом диапазоне (VPC 172.31/16) широкое правило отрезало бы свой же SSH,
  # а пулы вне диапазона оно не закрывало.
  command -v docker >/dev/null || return 2
  local ids
  ids="$(docker network ls --filter driver=bridge -q)" || return 2
  [[ -n "$ids" ]] || return 0
  # shellcheck disable=SC2086
  docker network inspect -f '{{range .IPAM.Config}}{{println .Subnet}}{{end}}' $ids | grep -E '^[0-9]+\.[0-9.]+/[0-9]+$' | sort -u
}

закрыть_ssh_из_docker() { # rc 0 — закрыто или уже было, rc 2 — нет ufw или он не активен, rc 3 — нет docker или у него нет сетей
  local ufw status subnets subnet rc=0
  ufw="$(command -v ufw || true)"
  if [[ -z "$ufw" ]]; then скажи "ufw не установлен: 22/tcp из docker-сетей не закрыт"; return 2; fi
  status="$("$ufw" status)"
  if ! grep -q '^Status: active' <<<"$status"; then скажи "ufw не активен: 22/tcp из docker-сетей не закрыт"; return 2; fi
  subnets="$(подсети_docker)" || { скажи "docker не установлен или не отвечает: закрывать нечего"; return 3; }
  [[ -n "$subnets" ]] || { скажи "у docker нет сетей с подсетью: закрывать нечего"; return 3; }
  while read -r subnet; do
    if awk -v s="$subnet" '$1 ~ /^22(\/tcp)?$/ && $2 == "DENY" && $3 == s {f=1} END {exit !f}' <<<"$status"; then
      скажи "правило «deny 22/tcp из $subnet» уже есть"
    else
      "$ufw" insert 1 deny proto tcp from "$subnet" to any port 22 || rc=1
    fi
  done <<<"$subnets"
  return $rc
}

включить_таймеры() { # имена юнитов → enable --now для каждого *.timer
  local unit rc=0
  for unit in "$@"; do
    [[ "$unit" == *.timer ]] || continue
    systemctl enable --now "$unit" || rc=1
  done
  return $rc
}

все_таймеры_включены() { # имена юнитов → rc 1 и перечень невключённых, если хоть один *.timer не enabled
  local unit bad=()
  for unit in "$@"; do
    [[ "$unit" == *.timer ]] || continue
    systemctl is-enabled --quiet "$unit" || bad+=("$unit")
  done
  (( ${#bad[@]} == 0 )) || { printf 'не включены: %s\n' "${bad[*]}"; return 1; }
}

копия_прав_для_гейта() { # $1=каталог sudoers.d → читаемая копия выданных правил на stdout
  # /etc/sudoers.d закрыт 0750, и гейт «внешние вызовы» не видит правил;
  # копию читает он, а не сами файлы.
  local f
  for f in "$1"/*; do
    [[ -f "$f" ]] || continue
    printf '# файл: %s\n' "$f"; cat "$f"
  done
}

# ── сверка со спекой (П-1 ревью №2): спека и установщик расходятся молча ────
# Классовая починка: crontab шага 9 сверяется НЕ с собственной копией таблицы,
# а с таблицей §9 самой спеки — она лежит рядом с установщиком. Функции
# самодостаточны (printf, не скажи): их гоняет изолированный тест.

стройки_crontab() { # $1=реестр $2=PROJECT_DIR $3=LOG_DIR → строки crontab
  # Таблица расписаний — ДАННЫЕ. Вшитая копия отстала молча: в heredoc шага 9
  # было десять демонов против семнадцати в реестре, и на чистой машине семь
  # демонов не приезжали вовсе — установка падала на собственной же сверке
  # (сухой прогон 13.09.2026).
  # Форма строки (обёртка run-background.sh, перенаправление) живёт в одном месте —
  # scripts/lib/process_library.py: её же пишет доустановка. Библиотека лежит
  # рядом с реестром: harness/config → harness/scripts/lib.
  python3 -I "$(dirname "$1")/../scripts/lib/process_library.py" --package-only cron-lines "$1" "$2" "$3"
}

службы_проверок() { # $1 = реестр → id заданий, которые гонит служба systemd, а не крон
  # Те же id, по которым cron-lines не пишет им строк: сверка crontab не вправе их ждать.
  python3 -I "$(dirname "$1")/../scripts/lib/process_library.py" --package-only checks-ids
}

демоны_из_спеки() { # путь к system-jobs.yaml [имена заданий, которых не считать] → имена демонов, по одному в строке
  # Состав системы — ДАННЫЕ, а не проза. Прежде список вынимался awk-ом из §9
  # спеки установки, и спека отстала молча: 10 имён против 13 в данных
  # (замер 11.09.2026 — не было update-watch, memory-commit и
  # memory-revision-порог). Сверка с отставшим списком — это сверка ни с чем.
  # СРАВНИВАЕМ РАВНОЕ С РАВНЫМ: из реестра берётся ИМЯ СКРИПТА (из поля
  # «команда»), а не имя ЗАДАНИЯ. Одно задание может звать чужой скрипт с
  # доводом — `disk-pressure` исполняется `disk-cleanup.sh --по-давлению`, — и
  # сверка по имени задания искала в crontab скрипт, которого не существует:
  # установка с нуля вставала с «в crontab НЕТ демонов: disk-pressure» (замер
  # 13.10.2026), то есть на ровном месте, у каждого нового человека.
  python3 -c '
import re, sys, yaml
д = yaml.safe_load(open(sys.argv[1], encoding="utf-8")) or {}
for з in (д.get("задания") or []):
    имя = з.get("имя") or ""
    if not имя or имя in sys.argv[2:]:
        continue
    найдено = re.search(r"([A-Za-z0-9_-]+)\.(?:sh|py)", з.get("команда") or "")
    print(найдено.group(1) if найдено else имя)
' "$@" 2>/dev/null | sort -u
}

выключенные_демоны() { # $1=system-jobs.yaml, $2=harness.conf → имена скриптов, у которых все задания выключены своим ключом
  # Решает job_gated_off — та же функция, что у доустановки и сторожа меток.
  python3 -I -c '
import sys, yaml
sys.path.insert(0, sys.argv[3])
import config
values = config.из_файла(sys.argv[2])
state = {}
for job in (yaml.safe_load(open(sys.argv[1], encoding="utf-8")) or {}).get("задания") or []:
    state.setdefault(config.job_mark(job), []).append(config.job_gated_off(job, values))
print("\n".join(name for name, off in state.items() if all(off)))
' "$1" "$2" "$(dirname "$1")/../scripts/lib"
}
команда_скрипта() { # $1 = реестр, $2 = имя скрипта → его команда целиком (путь от корня проекта + аргументы)
  # Команда целиком, а не одно первое слово: демон с обязательным доводом
  # (speed_mode.py --замер) без него выходит 1, и проверка запускаемости
  # объявляла бы падением то, что cron запускает исправно. Путь — из поля
  # «команда», а не «harness/demons/<имя>.sh»: сторож срока входа и проба
  # восстановления живут в scripts/, и вшитый каталог гонял бы
  # несуществующий файл.
  python3 -c '
import re, sys, yaml
for з in (yaml.safe_load(open(sys.argv[1], encoding="utf-8")) or {}).get("задания") or []:
    команда = (з.get("команда") or "").strip()
    первое = команда.split()[:1]
    if первое and re.sub(r"\.(sh|py)$", "", первое[0].rsplit("/", 1)[-1]) == sys.argv[2]:
        print(команда); break
' "$1" "$2"
}

сверить_демонов_со_спекой() { # $1 = реестр; строки crontab — на stdin
  # rc=1 — расхождение; rc=2 — сверить НЕЧЕМ (нет python3 с yaml). Два разных
  # исхода: на ЧИСТОЙ машине питон появляется только на шаге 2, и сухой прогон
  # до установки падал «сверка невозможна» — то есть СТОП там, где человек
  # всего лишь смотрит, что установщик собирается делать (живой прогон в
  # контейнере ubuntu:24.04, 12.09.2026). Плюс прежний текст врал про «блок §9
  # спеки»: список давно берётся из данных, а не из прозы.
  local spec="$1" spec_names cron_names missing extra
  if ! python3 -c 'import yaml' >/dev/null 2>&1; then
    printf '  сверить нечем: нет python3 с модулем yaml (ставится шагом 2) — сверка отложена\n'
    return 2
  fi
  spec_names=$(демоны_из_спеки "$spec" $(службы_проверок "$spec"))
  if [[ -z "$spec_names" ]]; then
    printf '  реестр %s не дал ни одного имени задания — сверка невозможна\n' "$spec"
    return 1
  fi
  cron_names=$(grep -oE '/[A-Za-z0-9_-]+\.(sh|py)([[:space:]]|$)' | sed -E 's|^/||; s#\.(sh|py)[[:space:]]*$##' | grep -vx 'run-background' | sort -u)
  missing=$(comm -23 <(printf '%s\n' "$spec_names") <(printf '%s\n' "$cron_names"))
  extra=$(comm -13 <(printf '%s\n' "$spec_names") <(printf '%s\n' "$cron_names"))
  if [[ -n "$missing" || -n "$extra" ]]; then
    [[ -n "$missing" ]] && printf '  РАСХОЖДЕНИЕ со спекой §9 — в crontab НЕТ демонов: %s\n' "$(printf '%s' "$missing" | tr '\n' ' ')"
    [[ -n "$extra"   ]] && printf '  РАСХОЖДЕНИЕ со спекой §9 — в crontab ЛИШНИЕ демоны: %s\n' "$(printf '%s' "$extra" | tr '\n' ' ')"
    return 1
  fi
  return 0
}

# ------------------------------------------------------- селфтест проверок ----
# Проверяется то, что доказуемо без сервера: разбор ответов-путей. Живая часть
# (apt, systemd, OAuth) доказывается прогоном по ЧЕК-ЛИСТ-ПРИЁМКИ.md, раздел А.
if (( SELFTEST )); then
  ok_flag=1
  проба_пути() { # $1 = ожидание (годен|плохо), $2 = путь, $3 = имя случая
    local want="$1" p="$2" name="$3" rc=0
    путь_годен "$p" >/dev/null || rc=1
    if [[ "$want" == годен && $rc -eq 0 ]] || [[ "$want" == плохо && $rc -eq 1 ]]; then
      printf '  ок    %s\n' "$name"
    else
      printf '  ПЛОХО %s (путь «%s»)\n' "$name" "$p"; ok_flag=0
    fi
  }
  # БОЛЬНЫЕ СЛУЧАИ — первым делом тот, на котором установка встала живьём
  проба_пути плохо 'СТАРТОВ/var/www/проект' 'улика 11.08: склеенная вставка, путь относительный'
  проба_пути плохо 'var/www/app'        'относительный путь'
  проба_пути плохо ''                   'пустой ответ'
  проба_пути плохо '/'                  'корень как каталог проекта'
  проба_пути плохо '/opt/my app'        'пробел в пути'
  проба_пути плохо '/opt/../etc'        '«..» в пути'
  проба_пути плохо '/opt/$HOME/x'       'подстановка оболочки в пути'
  проба_пути плохо '/opt/x;rm -rf /'    'точка с запятой в пути'
  # ЗДОРОВЫЕ
  проба_пути годен '/opt/myproject'                'обычный абсолютный путь'
  проба_пути годен '/var/www/проект'               'то, что имелось в виду живьём'
  проба_пути годен '/etc/myproject/secrets'        'каталог секретов'
  проба_пути годен '/home/хозяин/проект-по-русски' 'кириллица в пути законна (в пакете есть harness/)'
  # нормализация хвостовых слэшей
  [[ "$(нормализовать_путь '/opt/x///')" == '/opt/x' ]] \
    && printf '  ок    хвостовые слэши срезаны\n' \
    || { printf '  ПЛОХО хвостовые слэши не срезаны\n'; ok_flag=0; }
  [[ "$(нормализовать_путь '/')" == '/' ]] \
    && printf '  ок    корень нормализацией не съеден\n' \
    || { printf '  ПЛОХО корень съеден нормализацией\n'; ok_flag=0; }
  # сверка конфига: кривое значение ловится ДО первого шага
  PROJECT_DIR='СТАРТОВ/var/www/x' SECRETS_DIR=/etc/x LOG_DIR=/var/log/x HEARTBEAT_DIR=/var/lib/x \
    сверить_пути_конфига >/dev/null && { printf '  ПЛОХО кривой PROJECT_DIR в конфиге не пойман\n'; ok_flag=0; } \
    || printf '  ок    кривой путь в конфиге ловится до первого шага\n'
  PROJECT_DIR=/opt/x SECRETS_DIR=/etc/x LOG_DIR=/var/log/x HEARTBEAT_DIR=/var/lib/x \
    сверить_пути_конфига >/dev/null && printf '  ок    здоровый конфиг проходит\n' \
    || { printf '  ПЛОХО здоровый конфиг забракован\n'; ok_flag=0; }
  # БОЛЬНОЙ СЛУЧАЙ 13.10.2026: задание с .py в данных пакета, а сверка шага 9
  # знала только .sh — установка вставала стопом. Расписание, построенное из
  # данных САМОГО пакета, обязано проходить свою же сверку.
  if python3 -c 'import yaml' 2>/dev/null; then
    стройки_crontab "$SCRIPT_DIR/harness/config/system-jobs.yaml" /opt/x /var/log/x \
      | сверить_демонов_со_спекой "$SCRIPT_DIR/harness/config/system-jobs.yaml" >/dev/null \
      && printf '  ок    расписание из данных пакета проходит сверку шага 9\n' \
      || { printf '  ПЛОХО расписание из данных пакета не проходит сверку шага 9 — установка встанет\n'; ok_flag=0; }
  fi
  # БОЛЬНОЙ СЛУЧАЙ 10.11.2026: apt под playwright читал терминал и вставал навсегда.
  # Команда шага, читающая stdin, обязана получить EOF, а не ждать; ввод держит
  # открытым fifo, поэтому незакрытый ввод виснет и проба убивает его по пределу.
  st_dir="$(mktemp -d /tmp/ustanovit-selftest-stdin.XXXXXX)"
  mkfifo "$st_dir/in"; exec 7<>"$st_dir/in"
  ( делай 'cat >/dev/null' ) >/dev/null <&7 & st_pid=$!
  for _ in 1 2 3 4 5 6 7 8 9 10; do kill -0 "$st_pid" 2>/dev/null || break; sleep 0.5; done
  if kill -0 "$st_pid" 2>/dev/null; then
    kill "$st_pid" 2>/dev/null; printf '  ПЛОХО команда шага читает stdin и виснет (ввод не закрыт)\n'; ok_flag=0
  else
    printf '  ок    команда шага не висит на stdin\n'
  fi
  exec 7<&-; rm -rf "$st_dir"
  # пульс: долгая команда обязана подавать голос в лог
  st_out="$(STEP_PULSE_SEC=1 делай 'sleep 2.5')"
  [[ "$st_out" == *"идёт"* ]] \
    && printf '  ок    долгая команда шага пишет пульс\n' \
    || { printf '  ПЛОХО долгая команда шага молчит без пульса\n'; ok_flag=0; }
  (( ok_flag )) && { echo "SELFTEST: зелёный (17 путей, включая улику живой установки 11.08 и стоп шага 9 13.10)"; exit 0; }
  exit 1
fi

# ------------------------------------------------------------ предпосылки ----

if (( ! DRY )) && [[ "$(id -u)" != "0" ]]; then
  # Прав нет вовсе — установка под своим пользователем. Может быть sudo (и с паролем) — человек его
  # забыл: урезанная установка молча была бы не той, которую он ждёт.
  user_door="$HARNESS_SRC/scripts/install-user.sh"
  if [[ -f "$user_door" && ! " $(id -nG) " =~ \ (sudo|wheel|admin)\  ]] && ! sudo -n true 2>/dev/null; then
    HARNESS_SRC="$HARNESS_SRC" exec bash "$user_door" "$@"
  fi
  скажи "нужен root: запустите  sudo bash $SELF" >&2
  скажи "без root — под своим пользователем, без панели и служб машины:  bash $user_door" >&2
  exit 1
fi
[[ -d "$HARNESS_SRC" ]] || { скажи "рядом со скриптом нет каталога harness/ — запускайте из каталога STARTER-PACKAGE" >&2; exit 1; }
[[ -f "$HARNESS_SRC/razlozhit-harnes.sh" ]] || { скажи "нет $HARNESS_SRC/razlozhit-harnes.sh — пакет неполный" >&2; exit 1; }
# Дальше непрочитанный список читался бы как «не стоит», а судья без файла — как «command not found».
{ declare -F prerequisites_rows && prerequisites_rows все; } >/dev/null \
  || { скажи "нет судьи или списка предпосылок ($HARNESS_SRC/scripts/lib/prerequisites.sh, $HARNESS_SRC/config/prerequisites.txt) либо список негоден — пакет неполный" >&2; exit 1; }
# shellcheck source=harness/scripts/lib/layout_parts.sh
if ! source "$HARNESS_SRC/scripts/lib/layout_parts.sh" || ! layout_parts_load "$HARNESS_SRC"; then
  скажи "часть раскладчика ${LAYOUT_PART_BROKEN:-$HARNESS_SRC/scripts/lib/layout_parts.sh} не прочиталась — пакет неполный" >&2
  exit 1
fi

# ГЛАВЫ ИЩУТСЯ В ДВУХ РАСКЛАДКАХ. В пакете `UNIFIED/` лежит рядом с ним, а в
# публичной сборке она уехала в `sluzhebnoe/UNIFIED` (данные
# harness/config/публичная-сборка.yaml, ключ «перенести»): 1,1 МБ глав в корне
# читаются человеком как груз. Установщик о новой раскладке не знал — и
# установка владельца 13.10.2026 умерла здесь же, на первом шаге, со словами
# «каталог UNIFIED не найден». Раскладчик и генератор скилов обе раскладки
# знали, а первый, кого запускает человек, — нет.
#
# СПИСОК ОДИН: он же печатается в отказе. Два списка одного и того же
# расходятся молча, и расходится тот, который реже читают.
UNIFIED_CANDIDATES=(
  "$SCRIPT_DIR/UNIFIED" "$SCRIPT_DIR/sluzhebnoe/UNIFIED"
  "$SCRIPT_DIR/../UNIFIED" "$SCRIPT_DIR/../sluzhebnoe/UNIFIED"
  "$SCRIPT_DIR/../../UNIFIED" "$SCRIPT_DIR/../../sluzhebnoe/UNIFIED"
)
UNIFIED_SRC=""
for cand in "${UNIFIED_CANDIDATES[@]}"; do
  [[ -d "$cand" ]] && UNIFIED_SRC="$(cd "$cand" && pwd)" && break
done
[[ -n "$UNIFIED_SRC" ]] || { скажи "каталог UNIFIED не найден (искал: ${UNIFIED_CANDIDATES[*]}) — доставка глав обязательна (01-SPEC §7-а)" >&2; exit 1; }

# ------------------------------------------- опрос: все вопросы одним блоком ----

# Заданное в окружении (`PROJECT_DIR=/srv/x sudo -E bash …`) не обнуляется и
# побеждает install.conf: подсказка опроса и УСТАНОВИ-МЕНЯ обещают именно это.
ENV_PROJECT_DIR="${PROJECT_DIR:-}"; ENV_SECRETS_DIR="${SECRETS_DIR:-}"
ENV_AGENT_USER="${AGENT_USER:-}"; ENV_PRODUCT_PATH="${PRODUCT_PATH:-}"
PROJECT_NAME=""; PROJECT_DIR=""; SECRETS_DIR=""; TG_CHAT_ID=""; BOT_TOKEN=""
AGENT_USER="agent"; AUTONOMY="semi"; OWNER_TZ=""; PRODUCT_PATH=""; RELEASE_SIGNERS_FILE=""
# Режим харнеса: ответ владельца (пусто = обычный). Применяется ПОСЛЕДНИМ шагом, а
# источник правды после установки — HARNESS_MODE в harness.conf, не этот ключ.
HARNESS_MODE=""
# Места — ОТ КОРНЯ установки, а не зашитыми путями: корень задаётся
# HARNESS_HOME, и на машине без права писать в /etc он лежит в доме
# пользователя. Зашитые «/var/log/harness» ставили харнес ровно на одну машину
# (владелец 21.09: «чтобы люди могли его ставить на любую машину»).
HARNESS_ROOT="$(dirname "$CONF")"
STATE_DIR="${STATE_DIR:-$([ "$HARNESS_ROOT" = /etc/harness ] && echo /var/lib/harness || echo "$HARNESS_ROOT/state")}"
LOG_DIR="${LOG_DIR:-$([ "$HARNESS_ROOT" = /etc/harness ] && echo /var/log/harness || echo "$HARNESS_ROOT/log")}"
HEARTBEAT_DIR="${HEARTBEAT_DIR:-$STATE_DIR/heartbeat}"
# Канал: Б (свой диспетчер) — дефолт и единственный поддерживаемый;
# А (telegram-плагин) — эксперимент, включать только после приёмки (решение владельца).
TG_TOKEN_FILE=""; CC_VERSION=""; TG_CHANNEL_VARIANT="B"
# Адрес API канала — ОДНА форма и переменная, как у диспетчера (TG_API_BASE).
# Зашитый адрес делал живую пробу установки невозможной: без настоящего бота шаг
# канала останавливал установку, и шаги 8–9 (crontab демонов) не выполнялись
# вовсе — проба 28.09.2026 в контейнере это и показала.
TG_API="${TG_API_BASE:-https://api.telegram.org}"

if [[ -r "$CONF" ]]; then
  # shellcheck source=/dev/null
  source "$CONF"
fi
PROJECT_DIR="${ENV_PROJECT_DIR:-$PROJECT_DIR}"; SECRETS_DIR="${ENV_SECRETS_DIR:-$SECRETS_DIR}"
AGENT_USER="${ENV_AGENT_USER:-$AGENT_USER}"; PRODUCT_PATH="${ENV_PRODUCT_PATH:-$PRODUCT_PATH}"

спросить_режим() { # 4/4: режим харнеса → HARNESS_MODE; повтор, пока ответ не из списка
  local answer
  скажи "  4/4 режим харнеса: хакатон / обычный (Max) / экономный (Pro)"
  скажи "      подписка Pro → экономный, Max → обычный, хакатон — самый быстрый, без мутаций; Enter — обычный"
  while :; do
    read -r -p "  режим харнеса [обычный]: " answer
    answer="${answer:-обычный}"
    case "$answer" in
      хакатон|обычный|экономный) HARNESS_MODE="$answer"; return 0 ;;
    esac
    скажи "      только: хакатон, обычный, экономный"
  done
}

опрос() {
  заголовок "ОПРОС (единственный интерактив; дальше скрипт идёт без остановок)"
  if [[ -n "${PROJECT_NAME:-}" && -n "${PROJECT_DIR:-}" && -n "${SECRETS_DIR:-}" && -n "${TG_CHAT_ID:-}" ]]; then
    скажи "  $CONF уже заполнен — вопросы пропущены, значения оттуда:"
    скажи "  PROJECT_NAME=$PROJECT_NAME PROJECT_DIR=$PROJECT_DIR SECRETS_DIR=$SECRETS_DIR TG_CHAT_ID=$TG_CHAT_ID вариант канала=$TG_CHANNEL_VARIANT"
    TG_TOKEN_FILE="${TG_TOKEN_FILE:-$SECRETS_DIR/tg_bot_token}"
    OWNER_TZ="${OWNER_TZ:-Etc/UTC}"
    if [[ ! -s "${TG_TOKEN_FILE}" ]]; then
      if (( DRY )); then
        скажи "  (dry-run: токен бота был бы запрошен — файл $TG_TOKEN_FILE пуст)"
      else
        спросить_токен
      fi
    elif (( ! DRY )) && [[ "${INSTALL_CHANNEL_CHECK:-1}" != "0" ]]; then
      # --resume с неверным токеном в файле: переспросить, а не отправлять править секрет руками.
      local saved_rc=0
      local saved_token
      { saved_token="$(read_saved_token)" && проверить_токен "$saved_token"; } || saved_rc=$?
      if (( saved_rc == 1 )); then
        скажи "  Telegram отверг токен из $TG_TOKEN_FILE (getMe)."
        [[ -t 0 ]] || { скажи "  вопрос задать некому (ввод не терминал): запишите верный токен в $TG_TOKEN_FILE и повторите"; exit 1; }
        спросить_токен
        rm -f "$STAMP_DIR/шаг_5.done"   # шаг 5 перепишет файл токена
      fi
    fi
    if (( ! DRY )); then
      предупредить_о_вебхуке "${BOT_TOKEN:-$(read_saved_token || true)}"
    fi
    return 0
  fi
  if (( DRY )); then
    PROJECT_NAME="${PROJECT_NAME:-myproject}"
    PROJECT_DIR="${PROJECT_DIR:-/opt/$PROJECT_NAME}"
    SECRETS_DIR="${SECRETS_DIR:-/etc/$PROJECT_NAME/secrets}"
    TG_CHAT_ID="${TG_CHAT_ID:-100000001}"
    BOT_TOKEN="demo"
    OWNER_TZ="${OWNER_TZ:-Etc/UTC}"
    TG_TOKEN_FILE="$SECRETS_DIR/tg_bot_token"
    скажи "  (dry-run: конфига нет, вопросы не задаю — подставлены демо-значения)"
    скажи "  PROJECT_NAME=$PROJECT_NAME PROJECT_DIR=$PROJECT_DIR SECRETS_DIR=$SECRETS_DIR TG_CHAT_ID=$TG_CHAT_ID вариант канала=$TG_CHANNEL_VARIANT режим: ${HARNESS_MODE:-обычный}"
    return 0
  fi
  # Ревизия вопросов (указание владельца 13.09.2026: «лишние вопросы… надо
  # упростить»). Вопрос остаётся, только если ответ НЕЛЬЗЯ вывести:
  #   • каталоги кода и секретов выводятся из имени проекта — их можно задать
  #     заранее в install.conf или переменными окружения, но спрашивать незачем;
  #   • chat_id владельца узнаёт САМ бот из первого сообщения — человек всё
  #     равно должен ему написать, а переписывать число руками он не должен;
  #   • вариант канала один поддерживаемый (Б); эксперимент включается
  #     переменной TG_CHANNEL_VARIANT=A, а не вопросом каждому ставящему.
  while :; do
    read -r -p "  1/4 имя проекта латиницей (напр. myproject): " PROJECT_NAME
    [[ "$PROJECT_NAME" =~ ^[A-Za-z0-9_-]+$ ]] && break
    скажи "      только латиница/цифры/дефис/подчёркивание"
  done
  PROJECT_DIR="$(нормализовать_путь "${PROJECT_DIR:-/opt/$PROJECT_NAME}")"
  SECRETS_DIR="$(нормализовать_путь "${SECRETS_DIR:-/etc/$PROJECT_NAME/secrets}")"
  скажи "      каталог кода: $PROJECT_DIR · секреты: $SECRETS_DIR"
  скажи "      (другие пути — переменными PROJECT_DIR и SECRETS_DIR перед запуском)"
  # Продукт (его репозиторий) лежит отдельно от каталога харнеса, и агенту нужна запись туда.
  # Необязательный: пусто — продукта на этой машине нет.
  local why reason
  while :; do
    read -r -p "      каталог кода ПРОДУКТА, если он уже лежит на машине (абсолютный путь; пусто — продукта нет) [${PRODUCT_PATH:-пусто}]: " why
    why="${why:-$PRODUCT_PATH}"
    [[ -z "$why" ]] && { PRODUCT_PATH=""; break; }
    if reason="$(путь_годен "$why")"; then PRODUCT_PATH="$(нормализовать_путь "$why")"; break; fi
    скажи "      $reason"
  done
  скажи "  2/4 токен бота"
  спросить_токен
  предупредить_о_вебхуке "$BOT_TOKEN"
  TG_CHANNEL_VARIANT="${TG_CHANNEL_VARIANT:-B}"
  [[ "$TG_CHANNEL_VARIANT" = "A" ]] && скажи "      вариант канала А — эксперимент, механика подтверждений слабее"
  # chat_id: спрашивать число у человека незачем — бот узнаёт его сам из
  # первого сообщения. Не дождались — тогда спрашиваем, как раньше.
  TG_CHAT_ID="$(узнать_chat_id "$BOT_TOKEN")" || TG_CHAT_ID=""
  if [[ -z "$TG_CHAT_ID" ]]; then
    while :; do
      read -r -p "  chat_id владельца числом; для бота в группе — id группы вида -100… (узнать: @userinfobot или getUpdates, поле chat.id): " TG_CHAT_ID
      [[ "$TG_CHAT_ID" =~ ^-?[0-9]+$ ]] && break
      скажи "      chat_id — это число"
    done
  fi
  # Пояс ВЛАДЕЛЬЦА, не датацентра: по нему считаются расписания демонов, иначе
  # «ночные» работы идут у него днём (улика 12.08.2026 — сервер в UTC, владелец
  # на +5: «утренняя» сводка приходила в 13:00, ночной бэкап — в 9 утра).
  # Подтянуть неоткуда: по адресу сервера определяется пояс датацентра, а пояс
  # собеседника мессенджер не отдаёт. Значит — спросить, как остальный паспорт.
  while :; do
    local tz_default; tz_default="$(readlink -f /etc/localtime 2>/dev/null | sed 's|^/usr/share/zoneinfo/||')"
    [[ -f "/usr/share/zoneinfo/${tz_default:-}" ]] || tz_default="Etc/UTC"
    read -r -p "  3/4 часовой пояс ВЛАДЕЛЬЦА (напр. Asia/Yekaterinburg; список: timedatectl list-timezones) [$tz_default]: " OWNER_TZ
    OWNER_TZ="${OWNER_TZ:-$tz_default}"
    [[ -f "/usr/share/zoneinfo/$OWNER_TZ" ]] && break
    скажи "      такого пояса нет в /usr/share/zoneinfo — проверьте написание"
  done
  спросить_режим
  TG_TOKEN_FILE="$SECRETS_DIR/tg_bot_token"
  скажи ""
  скажи "  принято: PROJECT_NAME=$PROJECT_NAME PROJECT_DIR=$PROJECT_DIR SECRETS_DIR=$SECRETS_DIR"
  скажи "           TG_CHAT_ID=$TG_CHAT_ID TG_TOKEN_FILE=$TG_TOKEN_FILE вариант канала=$TG_CHANNEL_VARIANT"
  скажи "  дальше вопросов не будет."
}

# --------------------------------------------------------------- шаги 0–9 ----

шаг_0() { # install.conf — единое место значений (01-SPEC §0)
  local step="шаг 0 — install.conf"; CURRENT_STEP="$step"
  уже_сделан шаг_0 && { скажи "[$step] пропуск (--resume)"; return 0; }
  заголовок "$step"
  записать_файл "$CONF" 644 root:root <<EOF
# Паспорт установки. Заполняется при установке, см. 00-ВВОДНЫЕ.md (§5).
PROJECT_NAME="$PROJECT_NAME"       # имя проекта латиницей
PROJECT_DIR="$PROJECT_DIR"         # каталог кода
PRODUCT_PATH="$PRODUCT_PATH"       # каталог кода ПРОДУКТА (необязательный; пусто — продукта на машине нет)
AGENT_USER="$AGENT_USER"           # системный пользователь агента
CC_VERSION="$CC_VERSION"           # версия Claude Code, фиксируется на шаге 3
SECRETS_DIR="$SECRETS_DIR"         # ВНЕ вебрута и репо
TG_TOKEN_FILE="$TG_TOKEN_FILE"     # файл с токеном бота
TG_CHAT_ID="$TG_CHAT_ID"           # chat_id владельца
TG_GROUP_SPEAKERS=""                # необязательно: from.id собеседников группы через запятую (партнёр владельца); пусто — слушаем только владельца
AUTONOMY="$AUTONOMY"               # semi | full — режим из 00-ВВОДНЫЕ §1.2; данные, не код
OWNER_TZ="$OWNER_TZ"               # часовой пояс ВЛАДЕЛЬЦА: по нему живёт сервер и расписания демонов
HARNESS_MODE="$HARNESS_MODE"       # ответ о режиме (хакатон | обычный | экономный; пусто — обычный); для --resume, источник режима — harness.conf
STATE_DIR="$STATE_DIR"             # корень состояния: под ним heartbeat, panel-state, secrets
HEARTBEAT_DIR="$HEARTBEAT_DIR"
LOG_DIR="$LOG_DIR"
RELEASE_SIGNERS_FILE="$RELEASE_SIGNERS_FILE"  # ключ проверки подписи выпусков, файл root; пусто — подпись не проверяется
TG_CHANNEL_VARIANT="$TG_CHANNEL_VARIANT"  # A — telegram-плагин | B — свой диспетчер (01-SPEC §7)
EOF
  # Проверка смотрит на СВОЙСТВО, а не только на факт «непусто»: пустой и
  # относительный путь одинаково не годятся, и второе уже стоило установки.
  проверка "$step" "конфиг читается, все пути абсолютны" \
    "bash -n $CONF && source $CONF && [ -n \"\$PROJECT_NAME\" ] && [ -n \"\$TG_CHAT_ID\" ] && case \"\$PROJECT_DIR\$SECRETS_DIR\$LOG_DIR\$HEARTBEAT_DIR\" in *' '*) false ;; esac && [ \"\${PROJECT_DIR:0:1}\" = / ] && [ \"\${SECRETS_DIR:0:1}\" = / ] && [ \"\${LOG_DIR:0:1}\" = / ] && [ \"\${HEARTBEAT_DIR:0:1}\" = / ] && echo OK" \
    "bash -n $CONF; grep -n 'DIR' $CONF"
  # Время сервера — по поясу ВЛАДЕЛЬЦА, а не датацентра: расписания демонов
  # считаются по времени машины, и на сервере в UTC «утренняя» сводка приходит
  # владельцу из UTC+5 в 13:00 (улика 12.08.2026). cron читает пояс при старте —
  # без перезапуска расписания остались бы в прежнем.
  # timedatectl есть не везде: в контейнере (и на части VPS) служба timedated
  # недоступна, и установка падала на часовом поясе целиком — живой прогон
  # 13.09.2026 в чистой машине. Запасной путь — тот же, каким пояс ставит сам
  # timedatectl: символьная ссылка /etc/localtime и /etc/timezone.
  # База поясов бывает не установлена (минимальный образ): без неё пояс
  # «ставится» битой ссылкой, и это видно только по времени в журналах через
  # сутки. Живой прогон 13.09.2026: /etc/localtime вёл в несуществующий файл.
  делай "prerequisite_present часовой-пояс || { apt-get update -qq && apt-get install -y -qq \$(prerequisite_packages часовой-пояс); }"
  if [[ "$OWNER_TZ" != "$(timedatectl show -p Timezone --value 2>/dev/null)" ]]; then
    делай "timedatectl set-timezone '$OWNER_TZ' 2>/dev/null || { ln -sf '/usr/share/zoneinfo/$OWNER_TZ' /etc/localtime && printf '%s\\n' '$OWNER_TZ' > /etc/timezone; }"
    делай "systemctl restart cron 2>/dev/null || systemctl restart crond 2>/dev/null || true"
  fi
  # Судим по ФАКТУ — по ссылке /etc/localtime, которую и переставляет сам
  # timedatectl. Его «show» отвечает из своего кэша и врал про UTC при уже
  # верной ссылке (живой прогон 13.09.2026): служба — не факт.
  проверка "$step" "системное время идёт по поясу владельца" \
    "[ \"\$(readlink -f /etc/localtime)\" = \"/usr/share/zoneinfo/$OWNER_TZ\" ]" \
    "readlink -f /etc/localtime; timedatectl 2>/dev/null; grep -n OWNER_TZ $CONF"
  DONE_LIST+=("install.conf: $CONF (644)")
  DONE_LIST+=("часовой пояс сервера: $OWNER_TZ (пояс владельца)")
  отметить шаг_0
}

шаг_1б() { # sudoers агента и печать эталона: БЕЗ штампа, на каждом прогоне до шага 7-а
  # Раньше жили в шаге 1 и при `--resume` по штампу не доезжали до машины, обновлённой
  # с 0.9.2: раскладка не могла напечатать эталон личности через это правило.
  local step="шаг 1б — sudoers и печать эталона"; CURRENT_STEP="$step"
  # Возврат файлов входа: `sudo claude` рядом делает их root-овыми, и агент
  # теряет вход. Строка обязана совпадать с команда_возврата() в
  # scripts/check-login-expiry.py буква в букву — иначе sudo откажет.
  # Узкие права агента на таймеры потока проверок: id — из библиотеки процессов
  # (записи с признаком «служба-проверок»), правила поштучно, без подстановочных знаков.
  # Двери библиотеки (HARNESS_PROCESS_LIBRARY*) доходят до python как есть.
  # Список службы проверок читает python3 (библиотека процессов), а шаг 2 с его
  # установкой ещё впереди: на чистой машине здесь было бы «command not found».
  # Шаг идёт на каждом прогоне: при --resume python3 с yaml уже стоит, и без сети
  # apt-get update ждал бы замок и ронял шаг.
  делай "prerequisite_present python3 yaml || { apt-get update && apt-get install -y \$(prerequisite_packages python3) \$(prerequisite_packages yaml); }"
  local checks_ids checks_id checks_action checks_rules="/usr/bin/systemctl daemon-reload"
  checks_ids="$(package_check_ids)" \
    || стоп "$step" "нет годного списка службы потока проверок" "python3 -I '$HARNESS_SRC/scripts/lib/process_library.py' --package-only checks-ids"
  for checks_id in $checks_ids; do
    for checks_action in enable disable start stop "enable --now" "disable --now"; do
      checks_rules+=", /usr/bin/systemctl $checks_action harness-$checks_id.timer"
    done
  done
  # Дверь запуска под потолок среза: корневая обёртка с зашитым пользователем
  # и ОДНА строка sudoers на неё (подстановочный знак безопасен: команду обёртка
  # запускает только от агента, в срезе harness-checks.slice).
  sed "s|@AGENT_USER@|$AGENT_USER|g" "$HARNESS_SRC/scripts/checks-slice-wrapper.sh" \
    | записать_файл /usr/local/sbin/harness-run-in-checks 755 root:root
  записать_sudoers /etc/sudoers.d/50-agent <<EOF
$AGENT_USER ALL=(root) NOPASSWD: /usr/bin/systemctl restart harness-agent, /usr/bin/systemctl status harness-agent, /usr/bin/systemctl restart harness-dispatcher.service, /usr/bin/systemctl restart harness-panel.service
$AGENT_USER ALL=(root) NOPASSWD: /usr/bin/chown -hR $AGENT_USER\:$AGENT_USER /home/$AGENT_USER/.claude /home/$AGENT_USER/.claude.json
$AGENT_USER ALL=(root) NOPASSWD: $checks_rules
$AGENT_USER ALL=(root) NOPASSWD: /usr/local/sbin/harness-run-in-checks *
$AGENT_USER ALL=(root) NOPASSWD: /usr/local/lib/harness/self-seal
$AGENT_USER ALL=(root) NOPASSWD: /usr/local/lib/harness/tmp-sweep-holders --держатели
Defaults!/usr/local/lib/harness/read-root-logs env_reset
$AGENT_USER ALL=(root) NOPASSWD: /usr/local/lib/harness/read-root-logs *
EOF
  # Печать эталона личности: root-скрипт ставится root-владельцем, чтобы агент не мог
  # подменить то, что зовёт sudo. Правило sudoers выше — без доводов и без env_keep.
  # Так же — читатель держателей уборки /tmp: чужие /proc/<pid>/fd видит только
  # root, а дерево проекта пишет агент, поэтому под sudo идёт копия вне дерева.
  делай "install -d -o root -g root -m 0755 /usr/local/lib/harness"
  делай "install -o root -g root -m 0755 '$HARNESS_SRC/scripts/self-seal.sh' /usr/local/lib/harness/self-seal"
  делай "install -o root -g root -m 0755 '$HARNESS_SRC/scripts/tmp-sweep.py' /usr/local/lib/harness/tmp-sweep-holders"
  # Следующий root-акт идёт через эту дверь: она сверяет подпись выпуска до того, как root
  # исполнит хоть строку из него. Правила sudoers на неё нет: зовёт её хозяин, не агент.
  делай "install -o root -g root -m 0755 '$HARNESS_SRC/scripts/root-act.py' /usr/local/lib/harness/root-act"
  делай "install -D -o root -g root -m 0644 '$HARNESS_SRC/scripts/lib/release_signature.py' /usr/local/lib/harness/lib/release_signature.py"
  # Журналы root:adm (auth.log, nginx, fail2ban) — дверью со своим списком, а не группой adm:
  # группа открыла бы агенту все журналы машины. Звёздочка правила безопасна: довод дверь
  # сверяет со списком, путь и команду из него не берёт (sample-35 security-visibility).
  делай "install -o root -g root -m 0755 '$HARNESS_SRC/scripts/read-root-logs.py' /usr/local/lib/harness/read-root-logs"
  # Журналы, которые прежняя установка завела root-ом (юнит с StandardOutput=append,
  # tee установщика), агенту закрыты: демон падает «Permission denied». Свой журнал
  # установки (install.log, 640) остаётся root-овым — в нём весь вывод установки.
  делай "[ ! -d '$LOG_DIR' ] || find '$LOG_DIR' -maxdepth 1 -name '*.log' ! -name install.log -user root -exec chown -h $AGENT_USER:$AGENT_USER {} +"
  # Каталог аккаунтов смены живёт здесь, а не в шаге 1: копии до 11.11 ставились без
  # него, шаг 1 при --resume пропускается по штампу, а STATE_DIR принадлежит root —
  # агент сам каталог не заведёт, и профиль аккаунта не добавить.
  делай "agent_dir '$STATE_DIR/account' 750"
  проверка "$step" "sudoers корректен (visudo -cf)" \
    "visudo -cf /etc/sudoers.d/50-agent" \
    "visudo -cf /etc/sudoers.d/50-agent"
}

шаг_1() { # пользователь, права, служебные каталоги (01-SPEC §1)
  local step="шаг 1 — пользователь и каталоги"; CURRENT_STEP="$step"
  уже_сделан шаг_1 && { скажи "[$step] пропуск (--resume)"; return 0; }
  заголовок "$step"
  делай "id -u $AGENT_USER >/dev/null 2>&1 || adduser --disabled-password --gecos '' $AGENT_USER"
  # Журнал юнитов агент читает группой. Она выдаётся здесь, ДО первого запуска агента
  # и перезапуска шага 10: группы процесс берёт при старте.
  делай "getent group systemd-journal >/dev/null && usermod -aG systemd-journal $AGENT_USER || true"
  # panel-state — часть каркаса состояния, а не собственность шага 10: задание
  # build-board пишет в него снимок доски и проверяется ШАГОМ 9, то есть ДО
  # панели. Без каталога оно падало «No such file or directory» и объявлялось
  # находкой установки (замер 14.10.2026, проба установки с нуля). Шаг 10
  # доводит права до 2770 agent:harness-panel своим install -d.
  # PROJECT_DIR может быть живым репозиторием продукта: рекурсивный chown на каждом
  # прогоне менял владельца bind-томов compose (postgres, www-data) и ронял базу.
  # Владелец назначается только самому каталогу и только когда мы его создали.
  делай "[ -d '$PROJECT_DIR' ] || agent_dir '$PROJECT_DIR'"
  local own_dir
  for own_dir in "$LOG_DIR" "$HEARTBEAT_DIR" "$STATE_DIR/panel-state" /var/backups/harness; do делай "agent_dir '$own_dir'"; done
  делай "chown -hR $AGENT_USER:$AGENT_USER '$LOG_DIR' '$HEARTBEAT_DIR' '$STATE_DIR/panel-state' /var/backups/harness"
  # Подкаталог состояния сети эволюции: STATE_DIR принадлежит root, а agent пишет
  # только в свой подкаталог. Имя — ключ образца harness.conf (на шаге 1 живой
  # конфиг ещё не разложен, образец лежит в пакете).
  local evo_sub; evo_sub=$(sed -n 's/^EVOLUTION_STATE_SUBDIR="\{0,1\}\([A-Za-z0-9_-]*\).*/\1/p' "$SCRIPT_DIR/harness/config/harness.conf")
  [[ -n "$evo_sub" ]] || { echo "нет EVOLUTION_STATE_SUBDIR в образце harness.conf" >&2; return 1; }
  делай "agent_dir '$STATE_DIR/$evo_sub'"
  проверка "$step" "пользователь агента отвечает" \
    "[ \"\$(sudo -u $AGENT_USER whoami)\" = '$AGENT_USER' ]" \
    "sudo -u $AGENT_USER whoami; id $AGENT_USER"
  проверка "$step" "служебные каталоги принадлежат агенту, в каталог проекта он пишет" \
    "[ \"\$(stat -c '%U' '$LOG_DIR' '$HEARTBEAT_DIR' /var/backups/harness | sort -u)\" = '$AGENT_USER' ] && prerequisite_present журналы метки копии проект" \
    "stat -c '%U %n' '$PROJECT_DIR' '$LOG_DIR' '$HEARTBEAT_DIR' /var/backups/harness"
  if [[ -n "$PRODUCT_PATH" ]]; then
    # Продукт чужой для агента: владельца и группы мы не меняем, только говорим, что поправить.
    if (( DRY )) || sudo -u "$AGENT_USER" test -w "$PRODUCT_PATH" 2>/dev/null; then
      DONE_LIST+=("каталог продукта $PRODUCT_PATH: агент пишет в него")
    else
      MANUAL_LIST+=("агент не пишет в каталог продукта $PRODUCT_PATH (владелец: $(stat -c %U:%G "$PRODUCT_PATH" 2>/dev/null || echo 'каталога нет')) — sudo usermod -aG <группа каталога> $AGENT_USER; sudo chmod -R g+rwX '$PRODUCT_PATH'; затем sudo systemctl restart harness-agent")
    fi
  fi
  DONE_LIST+=("пользователь $AGENT_USER, каталоги, sudoers (systemctl агента, диспетчера и панели; таймеры потока проверок; возврат своих файлов входа), /var/backups/harness")
  отметить шаг_1
}

предпосылки_на_месте() { # $1 = пакеты | права | все: печатает недостающее; 1 — нет обязательного
  local missing
  missing="$(prerequisites_missing "$1")" || return 1
  [[ -z "$missing" ]] || cut -f1,3 <<<"$missing"
  [[ $'\n'"$missing" != *$'\nобязательное\t'* ]]
}

поставить_для_опроса() { # чем опрос проверяет ответы и чем ходит шаг 1: шаг 2 с пакетами ещё впереди
  # На минимальной Ubuntu нет ни базы поясов (отвергался бы любой ответ), ни curl, ни sudo.
  # Пояс ещё не назван, а без него судья строку о базе поясов не судит — судим по UTC.
  local packages
  packages="$(OWNER_TZ="${OWNER_TZ:-Etc/UTC}" prerequisites_missing пакеты \
    | awk -F'\t' '$2 ~ /^(curl|python3|часовой-пояс|sudo)$/ { printf "%s%s", sep, $4; sep = " " }')"
  [[ -z "$packages" ]] || делай "$APT_UPDATE && apt_поставить $packages"
}

рисует_svg() { # печатает ли convert картинку из SVG: сводка и статус владельцу
  prerequisite_present картинки
}

кодер_svg() { # имя пакета с кодером SVG в этом выпуске ОС — из рекомендаций самого imagemagick
  local bin; bin="$(LC_ALL=C apt-cache depends imagemagick 2>/dev/null | sed -n 's/.*Depends: \(imagemagick-[^ ]*\)$/\1/p' | head -n 1)" || true
  [[ -z "$bin" ]] || LC_ALL=C apt-cache depends "$bin" 2>/dev/null | sed -n 's/.*Recommends: \(libmagickcore-[^ ]*-extra\)$/\1/p' | head -n 1 || true
}

поставить_рисование() { # не каркас: без него сводка уходит текстом, поэтому отказ установку не рвёт
  if (( ! DRY )) && рисует_svg; then return 0; fi
  # Рисует SVG кодер из рекомендаций imagemagick. Там, где imagemagick уже стоит без них,
  # apt их не доставляет — поэтому кодер назван ещё и своим именем.
  делай "$APT_UPDATE && apt_поставить --install-recommends \$(prerequisite_packages картинки) \$(кодер_svg)" || true
  if (( DRY )) || рисует_svg; then
    DONE_LIST+=("imagemagick с кодером SVG: сводка и статус картинкой")
  else
    MANUAL_LIST+=("картинка сводки: convert не рисует SVG — sudo apt-get install --install-recommends imagemagick $(кодер_svg)")
  fi
}

шаг_2() { # базовые пакеты + node (01-SPEC §2)
  local step="шаг 2 — apt-пакеты и node"; CURRENT_STEP="$step"
  if уже_сделан шаг_2; then
    # Отметка говорит, что шаг прошёл когда-то: node или библиотеки браузера могли пропасть позже.
    local missing
    if missing="$(предпосылки_на_месте пакеты)"; then
      поставить_рисование; скажи "[$step] пропуск (--resume)"; return 0
    fi
    скажи "[$step] отметка шага есть, но на машине не хватает: ${missing//$'\n'/; } — шаг идёт снова"
  fi
  заголовок "$step"
  делай "$APT_UPDATE"
  local packages; packages="$(prerequisites_packages)"
  делай "apt_поставить $packages"
  делай "if command -v node >/dev/null 2>&1 && [ \"\$(node --version | sed 's/v//' | cut -d. -f1)\" -ge 20 ]; then echo 'node уже >=20 — nodesource пропущен'; else curl -fsSL https://deb.nodesource.com/setup_22.x | bash - && DEBIAN_FRONTEND=noninteractive apt-get install -y nodejs; fi"
  # Браузер расширения playwright (базовый набор) скачивает агент без root, а
  # его системные библиотеки (libatk, libgbm, libasound…) — только root: без
  # них chromium не стартует, и живой смоук фронта агенту недоступен.
  делай "npx -y playwright install-deps chromium"
  поставить_рисование
  проверка "$step" "предпосылки на месте: пакеты и программы списка" \
    "предпосылки_на_месте пакеты" \
    "bash '$HARNESS_SRC/scripts/lib/prerequisites.sh'"
  DONE_LIST+=("apt: $packages; node LTS; библиотеки браузера playwright")
  отметить шаг_2
}

режим_судить() { # $1 = имя режима → 0 есть, 2 нет такого, 3 черновик; читает, поэтому и в --dry-run
  local checker="$SCRIPT_DIR/harness/scripts/lib/harness_modes.py" modes="$SCRIPT_DIR/harness/config/modes.yaml"
  printf '  + HARNESS_MODES=%s python3 -I %s check-name %s\n' "$modes" "$checker" "$1"
  HARNESS_MODES="$modes" python3 -I "$checker" check-name "$1"
}

шаг_2б() { # docker + compose для агента: продукт живёт на compose, без root агенту их не поставить
  # Группа docker = права root для агента; принято, пока продукт на compose.
  # Своя отметка: машина, установленная до шага, получает docker и при --resume.
  # Отказ не обрывает установку, но идёт в итог громко и без отметки шага.
  local step="шаг 2б — docker"; CURRENT_STEP="$step"
  # Имя режима судится до шагов, что меняют машину: неверное имя не должно стоить установки.
  local mode_rc=0
  if [[ -n "$HARNESS_MODE" ]]; then
    режим_судить "$HARNESS_MODE" || mode_rc=$?
    case "$mode_rc" in
      0) ;;
      2) стоп "$step" "режим $HARNESS_MODE: нет такого в harness/config/modes.yaml" "python3 -I $HARNESS_SRC/scripts/lib/harness_modes.py check-name $HARNESS_MODE" ;;
      3) стоп "$step" "режим $HARNESS_MODE: черновик — ставить нельзя" "python3 -I $HARNESS_SRC/scripts/lib/harness_modes.py check-name $HARNESS_MODE" ;;
      *) стоп "$step" "режим $HARNESS_MODE: имя не удалось проверить (код $mode_rc)" "python3 -I $HARNESS_SRC/scripts/lib/harness_modes.py check-name $HARNESS_MODE" ;;
    esac
  fi
  уже_сделан шаг_2б && { скажи "[$step] пропуск (--resume)"; return 0; }
  заголовок "$step"
  local cmd="bash '$HARNESS_SRC/scripts/install-docker.sh' '$AGENT_USER'"
  printf '  + %s\n' "$cmd"
  if (( DRY )); then return 0; fi
  # Строки итога шаг пишет файлом: перезапуск агента ради группы владелец
  # должен увидеть в сводке, а не в прокрутке.
  local summary line
  summary=$(mktemp)
  if bash "$HARNESS_SRC/scripts/install-docker.sh" "$AGENT_USER" "$summary"; then
    CHECKED_LIST+=("$step: docker compose version и docker info отвечают от имени $AGENT_USER")
    DONE_LIST+=("docker.io + docker-compose-v2, служба docker, $AGENT_USER в группе docker")
    while IFS= read -r line; do DONE_LIST+=("$line"); done < "$summary"
    rm -f "$summary"
    отметить шаг_2б
  else
    while IFS= read -r line; do FAILED_LIST+=("docker: $line"); done < "$summary"
    rm -f "$summary"
    FAILED_LIST+=("docker не поставлен (причина — строка «ОТКАЗ docker» выше): продукт на compose не поднимется; после починки — $RESUME_CMD")
  fi
}

шаг_2в() { # venv с faster-whisper для голосовых: scripts/transcribe_voice.py ищет его в STATE_DIR/voice/venv
  # av 15+ ломает faster-whisper 1.2.x (на новом сервере встала av 19), поэтому потолок закреплён.
  # --only-binary=av: под Python 3.12 у новейшей av<15 (14.4.0) колеса нет, pip собирал её из
  # исходников и падал; с флагом берётся готовое колесо (14.2.0).
  # Модель small качается здесь, вне предела памяти: иначе её качает первая
  # расшифровка под ulimit -v обработчика и падает (находка sample-35 10.11.2026).
  # Голосовые — не основа: отказ pip идёт в итог громко, без отметки шага (повтор
  # доставит venv), но установку не обрывает. Всё от имени агента: диспетчер и
  # расшифровка живут им, venv от root агенту не прочесть и не обновить.
  local step="шаг 2в — голосовые (venv faster-whisper)"; CURRENT_STEP="$step"
  уже_сделан шаг_2в && { скажи "[$step] пропуск (--resume)"; return 0; }
  заголовок "$step"
  local venv="$STATE_DIR/voice/venv"
  # STATE_DIR создан root (шаг 2 отдаёт агенту только panel-state): без этой
  # строки venv агента не может создать voice/.
  if делай "agent_dir '$STATE_DIR/voice'" \
     && делай "sudo -u '$AGENT_USER' python3 -m venv '$venv'" \
     && делай "sudo -u '$AGENT_USER' '$venv/bin/pip' install --only-binary=av faster-whisper 'av<15'" \
     && делай "sudo -u '$AGENT_USER' -H '$venv/bin/python' -c 'from faster_whisper import download_model; download_model(\"small\")'"; then
    DONE_LIST+=("голосовые: venv с faster-whisper и моделью small в $venv от имени $AGENT_USER")
    отметить шаг_2в
  else
    FAILED_LIST+=("голосовые: не вышло создать venv $venv, поставить в него faster-whisper через pip или скачать модель whisper — проверьте сеть, доступ к pypi и huggingface.co и пакет python3-venv; первое голосовое владельца не расшифруется; после починки — $RESUME_CMD")
  fi
}

шаг_3() { # Claude Code: версия зафиксирована (01-SPEC §3); OAuth-вход — руками, в финале
  local step="шаг 3 — Claude Code"; CURRENT_STEP="$step"
  уже_сделан шаг_3 && { скажи "[$step] пропуск (--resume)"; return 0; }
  заголовок "$step"
  if (( DRY )); then
    скажи "  + V=\$(npm view @anthropic-ai/claude-code version)  # актуальная на момент установки"
    скажи "  + sed -i 's/^CC_VERSION=.*/CC_VERSION=\"\$V\"/' $CONF  # фиксация в конфиг"
    скажи "  + npm install -g \"@anthropic-ai/claude-code@\$V\""
    скажи "  проверка: [ \"\$(claude --version | grep -o '[0-9][0-9.]*' | head -1)\" = \"\$V\" ]"
  else
    local V
    if [[ -n "${CC_VERSION:-}" ]]; then
      V="$CC_VERSION"
      скажи "  + CC_VERSION уже зафиксирована в конфиге: $V — ставится строго она"
    else
      # npm view зовётся РОВНО один раз: два вызова могли бы вернуть разные
      # версии (гонка с публикацией) — зафиксировали бы не то, что поставили.
      скажи "  + V=\$(npm view @anthropic-ai/claude-code version)"
      CURRENT_CMD="npm view @anthropic-ai/claude-code version"
      V=$(npm view @anthropic-ai/claude-code version)
      скажи "    версия: $V"
      CC_VERSION="$V"
    fi
    делай "sed -i 's/^CC_VERSION=.*/CC_VERSION=\"$V\"/' $CONF"
    делай "npm install -g '@anthropic-ai/claude-code@$V'"
    проверка "$step" "claude --version = CC_VERSION ($V)" \
      "[ \"\$(claude --version | grep -o '[0-9][0-9.]*' | head -1)\" = '$V' ]" \
      "claude --version; grep CC_VERSION $CONF"
    DONE_LIST+=("Claude Code $V (версия зафиксирована в install.conf)")
  fi
  скажи "  ВНИМАНИЕ: OAuth-вход по подписке — физически ручной шаг; команда в блоке «ОСТАЛОСЬ РУКАМИ»."
  отметить шаг_3
}

шаг_4() { # юнит harness-agent (01-SPEC §4; Environment качества — по §6)
  local step="шаг 4 — юнит harness-agent"; CURRENT_STEP="$step"
  уже_сделан шаг_4 && { скажи "[$step] пропуск (--resume)"; return 0; }
  заголовок "$step"
  записать_файл /etc/systemd/system/harness-agent.service 644 root:root <<EOF
[Unit]
Description=Harness agent tmux session
Wants=network-online.target
After=network-online.target
StartLimitIntervalSec=0

[Service]
Type=forking
User=$AGENT_USER
Environment=HOME=/home/$AGENT_USER
Environment=PATH=/usr/local/bin:/usr/bin:/bin
Environment=CLAUDE_CODE_DISABLE_ADAPTIVE_THINKING=1
Environment=CLAUDE_CODE_AUTO_COMPACT_WINDOW=800000
Environment=DISABLE_AUTOUPDATER=1
WorkingDirectory=$PROJECT_DIR
ExecStart=$PROJECT_DIR/scripts/start-agent.sh
ExecStop=$PROJECT_DIR/scripts/start-agent.sh --stop
Restart=always
RestartSec=10

[Install]
WantedBy=multi-user.target
EOF
  # always, не on-failure (улика 11.08.2026): агент выходит с кодом 0 — и при
  # ротации, и когда сессия завершилась сама. Для systemd это успех, и юнит
  # оставался лежать; сессия не возвращалась, пока её не поднимут руками.
  # StartLimitIntervalSec=0 — чтобы серия быстрых падений не заблокировала юнит
  # насовсем: заблокированный автоподъём хуже частого.
  проверить_юнит "$step" /etc/systemd/system/harness-agent.service
  # ЗДЕСЬ юнит только ставится и включается. Запускать его нечем: скрипт,
  # который он зовёт, приезжает раскладкой на шаге 7 — на ЧИСТОЙ машине
  # «enable --now» давал 203/EXEC и установка вставала (живой прогон
  # 13.09.2026). На машине, где харнес уже лежит, это было незаметно.
  делай "systemctl daemon-reload && systemctl enable harness-agent"
  проверка "$step" "юнит harness-agent включён в автозапуск" \
    "[ \"\$(systemctl is-enabled harness-agent)\" = enabled ]" \
    "systemctl is-enabled harness-agent; systemctl cat harness-agent"
  # ── Сторож систем: второй носитель присмотра, независимый от cron ─────────
  # Улика 11.08.2026 (владелец): «tmux слетал полностью; надо, чтобы при любом
  # падении и после перезагрузки точно произошёл запуск и проверка всех систем».
  # Юнита harness-agent для этого мало: он поднимает сессию, но не отвечает на
  # вопрос «а присмотр-то бежит?». Демоны присмотра живут в cron — умер cron,
  # и молчат разом и сторож сессий, и утренняя сводка, которая о нём рассказала
  # бы. Sentinel живёт на systemd-таймере: два носителя не отказывают одинаково.
  записать_файл /etc/systemd/system/harness-sentinel.service 644 root:root <<EOF
[Unit]
Description=Harness sentinel: юниты живы, cron бежит

[Service]
Type=oneshot
User=$AGENT_USER
Environment=HOME=/home/$AGENT_USER
Environment=PATH=/usr/local/bin:/usr/bin:/bin
WorkingDirectory=$PROJECT_DIR
ExecStart=$PROJECT_DIR/scripts/run-background.sh sentinel -- $PROJECT_DIR/harness/demons/sentinel.sh
EOF
  записать_файл /etc/systemd/system/harness-sentinel-boot.service 644 root:root <<EOF
[Unit]
Description=Harness sentinel: подъём агента и проверка всех систем после загрузки
Wants=network-online.target docker.service nginx.service php8.3-fpm.service harness-panel.service harness-firewall.service
After=network-online.target harness-agent.service harness-dispatcher.service docker.service nginx.service php8.3-fpm.service harness-panel.service harness-firewall.service

[Service]
Type=oneshot
User=$AGENT_USER
Environment=HOME=/home/$AGENT_USER
Environment=PATH=/usr/local/bin:/usr/bin:/bin
WorkingDirectory=$PROJECT_DIR
ExecStart=$PROJECT_DIR/harness/demons/sentinel.sh --boot
TimeoutStartSec=900

[Install]
WantedBy=multi-user.target
EOF
  проверить_юнит "$step" /etc/systemd/system/harness-sentinel.service
  проверить_юнит "$step" /etc/systemd/system/harness-sentinel-boot.service
  делай "systemctl daemon-reload && systemctl enable harness-sentinel-boot.service"
  # Самотест сторожа — ПОСЛЕ раскладки: здесь его файла ещё нет, и на чистой
  # машине проверка валила установку (живой прогон 13.09.2026). Юниты можно
  # ставить заранее, а судить о коде — только когда код приехал.
  скажи "  (тестовый reboot из §4 — обязателен при приёмке: после него harness-sentinel-boot присылает владельцу отчёт о проверке систем)"
  DONE_LIST+=("systemd-юнит harness-agent (tmux, автозапуск, Restart=always)")
  DONE_LIST+=("sentinel: таймер каждые 5 минут + проверка всех систем после загрузки")
  отметить шаг_4
}

шаг_5() { # секреты (01-SPEC §5)
  local step="шаг 5 — секреты"; CURRENT_STEP="$step"
  # Дыра resume: штамп есть, а файла токена нет или он пуст (например, стёрли
  # при починке) — пропускать нельзя, иначе канал не соберётся. Снимаем штамп
  # и перезаписываем шаг.
  if уже_сделан шаг_5 && [[ ! -s "$TG_TOKEN_FILE" ]]; then
    скажи "[$step] штамп стоит, но $TG_TOKEN_FILE пуст/отсутствует — снимаю штамп и переписываю шаг"
    rm -f "$STAMP_DIR/шаг_5.done"
  fi
  уже_сделан шаг_5 && { скажи "[$step] пропуск (--resume)"; return 0; }
  заголовок "$step"
  делай "agent_dir '$SECRETS_DIR' 700"
  if [[ -n "$BOT_TOKEN" ]]; then
    делай_тихо "токен из опроса пишет агент в $TG_TOKEN_FILE, права 600 (значение скрыто)" \
      "{ [ ! -e '$TG_TOKEN_FILE' ] || chown -h $AGENT_USER:$AGENT_USER '$TG_TOKEN_FILE'; } && printf '%s' \"\$BOT_TOKEN\" | запуск_от_агента $AGENT_USER sh -c 'umask 077; cat > \"\$1\" && chmod 600 \"\$1\"' _ '$TG_TOKEN_FILE'"
  else
    скажи "  + токен не вводился — используется уже лежащий $TG_TOKEN_FILE"
    делай "chown -h $AGENT_USER:$AGENT_USER '$TG_TOKEN_FILE' && запуск_от_агента $AGENT_USER chmod 600 '$TG_TOKEN_FILE'"
  fi
  проверка "$step" "каталог секретов 700 $AGENT_USER" \
    "[ \"\$(stat -c '%a %U' '$SECRETS_DIR')\" = '700 $AGENT_USER' ]" \
    "stat -c '%a %U' '$SECRETS_DIR'"
  проверка "$step" "файл токена: 600 и непуст" \
    "[ \"\$(stat -c '%a' '$TG_TOKEN_FILE')\" = '600' ] && [ -s '$TG_TOKEN_FILE' ]" \
    "stat -c '%a %U' '$TG_TOKEN_FILE'; wc -c '$TG_TOKEN_FILE'"
  скажи "  (check-secrets.sh с больным случаем — после раскладки, его гоняет агент по 03-ЗАДАНИЮ)"
  DONE_LIST+=("секреты: $SECRETS_DIR (700), токен бота в $TG_TOKEN_FILE (600)")
  отметить шаг_5
}

шаг_6() { # конфигурация Claude Code (01-SPEC §6)
  local step="шаг 6 — settings.json и переменные качества"; CURRENT_STEP="$step"
  уже_сделан шаг_6 && { скажи "[$step] пропуск (--resume)"; return 0; }
  заголовок "$step"
  # Дом правит агент; прежние прогоны и «sudo claude» могли оставить там root-ово — сперва вернуть.
  делай "sudo -u $AGENT_USER mkdir -p /home/$AGENT_USER/.claude && chown -hR $AGENT_USER:$AGENT_USER /home/$AGENT_USER/.claude"
  делай "от_агента дополнить_settings_json '/home/$AGENT_USER/.claude/settings.json'"
  # Каждая переменная дописывается ОТДЕЛЬНО и только если её ещё нет: общий
  # guard по первой из них на уже установленной машине либо дублировал все
  # три, либо молча пропускал новую (так DISABLE_AUTOUPDATER и не приехал бы
  # к тем, у кого харнес стоял до 11.08).
  делай "[ ! -e /home/$AGENT_USER/.profile ] || chown -h $AGENT_USER:$AGENT_USER /home/$AGENT_USER/.profile"
  делай "от_агента add_quality_exports /home/$AGENT_USER/.profile"
  проверка "$step" "settings.json — валидный JSON с bypassPermissions" \
    "python3 -c \"import json;d=json.load(open('/home/$AGENT_USER/.claude/settings.json'));assert d['permissions']['defaultMode']=='bypassPermissions'\"" \
    "cat /home/$AGENT_USER/.claude/settings.json"
  проверка "$step" "переменные качества в ~/.profile агента" \
    "grep -q CLAUDE_CODE_DISABLE_ADAPTIVE_THINKING /home/$AGENT_USER/.profile && grep -q CLAUDE_CODE_AUTO_COMPACT_WINDOW /home/$AGENT_USER/.profile && grep -q DISABLE_AUTOUPDATER /home/$AGENT_USER/.profile" \
    "tail -5 /home/$AGENT_USER/.profile"
  проверка "$step" "те же переменные строками Environment= в юните агента" \
    "grep -q CLAUDE_CODE_DISABLE_ADAPTIVE_THINKING /etc/systemd/system/harness-agent.service && grep -q CLAUDE_CODE_AUTO_COMPACT_WINDOW /etc/systemd/system/harness-agent.service && grep -q DISABLE_AUTOUPDATER /etc/systemd/system/harness-agent.service" \
    "grep Environment /etc/systemd/system/harness-agent.service"
  скажи "  (проверка действием — headless-проба записи файла — требует OAuth-входа: команда в «ОСТАЛОСЬ РУКАМИ»)"
  DONE_LIST+=("settings.json (bypassPermissions, russian) + переменные качества в ~/.profile и юнитах")
  отметить шаг_6
}

шаг_7а() { # доставка и раскладка харнеса (01-SPEC §7-а)
  local step="шаг 7-а — раскладка харнеса"; CURRENT_STEP="$step"
  # Пропуска по отметке у шага нет: раскладка идемпотентна и идёт на каждом прогоне, иначе
  # `--resume` поверх отметок 0.9.x оставлял бы старый каркас.
  заголовок "$step"
  делай "отложить_прерванную '$SCRIPT_DIR' '/home/$AGENT_USER/starter/STARTER-PACKAGE' '$(date +%Y%m%d-%H%M%S)-прервана'"
  local starter="/home/$AGENT_USER/starter"
  local pkg_dst="$starter/STARTER-PACKAGE"
  if [[ -n "${HARNESS_ROOT_ACT:-}" ]]; then
    # Выпуск выложен root-актом из этого же пакета: пакет с его git ведёт обновление копии.
    скажи "  + пакет $pkg_dst ведёт обновление — копирование пропущено"
  elif [[ "$(cd "$SCRIPT_DIR" && pwd)" != "$pkg_dst" ]]; then
    # Правки агента в его копии пакета не теряются: перед затиранием копия рядом.
    делай "[ ! -e '$starter' ] || chown -hR $AGENT_USER:$AGENT_USER '$starter'"
    делай "положить_пакет '$SCRIPT_DIR' '$pkg_dst' '$(date +%Y%m%d-%H%M%S)'"
    делай "send_to_agent '$UNIFIED_SRC' '$starter/UNIFIED'"
  else
    скажи "  + пакет уже лежит в $pkg_dst — копирование пропущено"
  fi
  делай "записать_версию_пакета '$AGENT_USER' '$pkg_dst' '$STATE_DIR/panel-state/версия-харнеса'"
  # harness.conf — раскладчик от agent не имеет прав на /etc; докладываем под root, живой не затираем.
  # Стоит ДО самотеста раскладчика: раскладка поверх живого проекта берёт каталог
  # копий из ключа BACKUP_DIR, и без живого конфига самотест целится в пустоту.
  делай "place_harness_conf '$HARNESS_SRC/config/harness.conf' /etc/harness/harness.conf"
  проверка "$step" "/etc/harness/harness.conf существует и читается" \
    "sudo -u $AGENT_USER bash -n /etc/harness/harness.conf" \
    "ls -l /etc/harness/; bash -n /etc/harness/harness.conf"
  local rollout="$pkg_dst/harness/razlozhit-harnes.sh"
  # scp с Windows теряет exec-бит — возвращаем его до вызова (сам вызов идёт
  # через bash, но селфтест раскладчика перезапускает себя, и бит нужен живым).
  делай "sudo -u $AGENT_USER chmod +x '$rollout'"
  проверка "$step" "самопроверка раскладчика зелёная" \
    "sudo -u $AGENT_USER bash '$rollout' --selftest" \
    "sudo -u $AGENT_USER bash '$rollout' --selftest"
  делай "раскладка_была || { mkdir -p '$STAMP_DIR' && touch '$STAMP_DIR/шаг_7а.начат'; }"
  # Репозиторий нужен ДО раскладки: она подключает pre-commit симлинком только
  # когда .git уже есть, и без этого агенту оставался ручной git init.
  делай "[ -d '$PROJECT_DIR/.git' ] || sudo -u $AGENT_USER git -C '$PROJECT_DIR' init -q"
  делай "agent_dir '$LOG_DIR'"
  журнал_агента "$LOG_DIR/install-rollout.log"
  делай "sudo -u $AGENT_USER bash '$rollout' | sudo -u $AGENT_USER tee '$LOG_DIR/install-rollout.log'"
  # Раскладчик говорит «эталон не напечатан» только в свой журнал; без этой строки
  # в сводке владелец узнал бы о пропавшем правиле sudo лишь из журнала.
  if (( ! DRY )) && grep -q 'эталон личности не напечатан' "$LOG_DIR/install-rollout.log" 2>/dev/null; then
    FAILED_LIST+=("эталон личности не напечатан — добавьте правило sudoers: $AGENT_USER ALL=(root) NOPASSWD: /usr/local/lib/harness/self-seal — и повторите раскладку")
  fi
  проверка "$step" "вывод раскладки: «UNIFIED доставлен» и «раскладка завершена»" \
    "grep -q 'UNIFIED доставлен' '$LOG_DIR/install-rollout.log' && grep -q 'раскладка завершена' '$LOG_DIR/install-rollout.log'" \
    "cat '$LOG_DIR/install-rollout.log'"
  проверка "$step" "каркас на месте: хуки, скрипты, демоны, скилы" \
    "[ -f '$PROJECT_DIR/scripts/hooks/guard_bash.py' ] && [ -f '$PROJECT_DIR/scripts/tg_send.sh' ] && [ -f '$PROJECT_DIR/harness/demons/heartbeat-watch.sh' ] && [ -d '$PROJECT_DIR/harness/skills' ]" \
    "ls '$PROJECT_DIR/scripts' '$PROJECT_DIR/harness/demons'"
  # Диспетчер заводит этот каталог сам, но в варианте А он выключен.
  делай "запуск_от_агента $AGENT_USER mkdir -p '$LOG_DIR/inbox/обработано'"
  # harness.conf пишет агент сам (решение владельца 13.10.2026): ключи при
  # обновлениях, эталон аккаунта, переименования меток — без root-шага руками.
  # Файл живёт в каталоге агента, а в /etc/harness — root-овая ссылка на него:
  # каталог /etc/harness агенту не отдаётся, иначе он мог бы подменить и
  # install.conf с AUTONOMY.
  делай "install -d -o $AGENT_USER -g $AGENT_USER -m 755 /etc/harness/agent"
  делай "[ -L /etc/harness/harness.conf ] || { mv -T /etc/harness/harness.conf /etc/harness/agent/harness.conf && ln -s agent/harness.conf /etc/harness/harness.conf; }"
  делай "chown -h $AGENT_USER:$AGENT_USER /etc/harness/agent/harness.conf"
  [[ -z "$PRODUCT_PATH" ]] || делай "от_агента default_product_aliases /etc/harness/harness.conf '$(basename "$PRODUCT_PATH")'"
  проверка "$step" "harness.conf принадлежит агенту, /etc/harness — root" \
    "[ -L /etc/harness/harness.conf ] && sudo -u $AGENT_USER test -w /etc/harness/agent/harness.conf && [ \"\$(stat -c %U /etc/harness /etc/harness/install.conf | sort -u)\" = root ]" \
    "ls -la /etc/harness /etc/harness/agent"
  [[ -z "$PRODUCT_PATH" ]] || делай "от_агента set_product_path /etc/harness/harness.conf '$PRODUCT_PATH'"
  # Заготовка STACK_* из compose продукта — закомментированная: первый выкат не
  # начинается с пустой секции, а включает её тот, кто сверил (находка копии sample-35).
  [[ -z "$PRODUCT_PATH" ]] || делай "sudo -u $AGENT_USER python3 -I '$pkg_dst/harness/scripts/stack-template.py' '$PRODUCT_PATH' --в /etc/harness/harness.conf || true"
  # Раскладчик идёт от agent, и в /etc/logrotate.d и /etc/sysctl.d ему не
  # писать: эти две строки владелец первой установки 13.10.2026 получил отдельным
  # root-скриптом («мне как пользователю лишние действия»). Установщик — root,
  # он и кладёт.
  делай "cp '$HARNESS_SRC/config/logrotate-harness' /etc/logrotate.d/harness && chmod 644 /etc/logrotate.d/harness"
  проверка "$step" "ротация логов харнеса принята logrotate" \
    "logrotate -d /etc/logrotate.d/harness >/dev/null 2>&1" \
    "logrotate -d /etc/logrotate.d/harness"
  # unattended-upgrade зовёт needrestart, тот перезапускает службы с устаревшими
  # библиотеками — и harness-agent.service посреди смены: смена, помощники и
  # фоновые прогоны гибнут разом. Службы харнеса харнес
  # перезапускает сам — ротацией с причиной needrestart. Кавычки heredoc держат $nrconf.
  записать_файл /etc/needrestart/conf.d/harness.conf 644 root:root <<'EOF'
$nrconf{override_rc}{qr(^harness-.*\.service$)} = 0;
EOF
  # Порог гигиены сервера — SWAPPINESS_MAX в harness.conf; ставим ровно его.
  делай "echo \"vm.swappiness=\$(sed -n 's/^SWAPPINESS_MAX=\\\"\\?\\([0-9]*\\).*/\\1/p' /etc/harness/harness.conf)\" > /etc/sysctl.d/60-harness-swappiness.conf && sysctl -q -p /etc/sysctl.d/60-harness-swappiness.conf"
  проверка "$step" "vm.swappiness не выше порога гигиены" \
    "[ \"\$(sysctl -n vm.swappiness)\" -le \"\$(sed -n 's/^SWAPPINESS_MAX=\\\"\\?\\([0-9]*\\).*/\\1/p' /etc/harness/harness.conf)\" ]" \
    "sysctl vm.swappiness; grep SWAPPINESS_MAX /etc/harness/harness.conf"
  # Вход агента: носитель ОДИН — подписка владельца из `/login`. Переменная
  # CLAUDE_CODE_OAUTH_TOKEN стоит в порядке выбора учётки ВЫШЕ подписки, и
  # второй ключ, подставляемый ею всем оболочкам и демонам, 19 суток молча
  # уводил работу на ЧУЖУЮ организацию (улика 10.10.2026, подробности — в
  # scripts/check-login-expiry.py). Поэтому носителя переменной больше нет.
  # Вместо него ставится ЭТАЛОН аккаунта — и ставится замером: организацию
  # называет сам ответ api.anthropic.com, рука её не вписывает.
  # ВХОДА НА ЧИСТОЙ МАШИНЕ ЕЩЁ НЕТ, И ЭТО ЗАКОННО. OAuth-вход — пункт «а» блока
  # «ОСТАЛОСЬ РУКАМИ», то есть шаг ПОСЛЕ установки: спрашивать аккаунт здесь —
  # значит требовать то, чего по порядку работ быть не может. Замер 13.10.2026:
  # установщик умирал на этом шаге с кодом 2 («ключа подписки нет»), и ВСЁ
  # дальнейшее — канал, расписание сторожей — не выполнялось вовсе; у нового
  # человека установка умерла бы так же.
  #
  # Поэтому эталон аккаунта пишется, КОГДА ЕГО ЕСТЬ ЧЕМ ИЗМЕРИТЬ, а иначе шаг
  # уходит в «осталось руками» — ровно той командой, которой его закрыть.
  # Эталон ДОПИСЫВАЕТСЯ, а не затирается: у владельца аккаунтов два (его слово
  # 12.10.2026), ключ держит СПИСОК, и `sed` по всей строке стёр бы второй —
  # снятая ложная тревога вернулась бы на новом сервере (ревью кода 13.10.2026,
  # критическое). Повтор установки список тоже не портит: уже названный аккаунт
  # второй раз не дописывается.
  # Вывод даёт скрипт, который правит агент: дальше идёт только uuid, остальное — «входа нет».
  local org uuid='[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}'
  org="$( (( DRY )) || sudo -u "$AGENT_USER" python3 "$PROJECT_DIR/scripts/check-login-expiry.py" --аккаунт-подписки 2>/dev/null || true)"
  if [[ "$org" =~ ^$uuid$ ]]; then
    делай "от_агента append_login_org /etc/harness/harness.conf '$org'"
  else
    скажи "  входа в модель ещё нет — эталон аккаунта запишется после входа (строка в блоке ОСТАЛОСЬ РУКАМИ)"
  fi
  # Проверка судит ДВА законных исхода, а не один: аккаунт записан ЗАМЕРОМ, либо
  # входа нет вовсе. Третьего («записан рукой») она по-прежнему не принимает.
  # Ключ хранит СПИСОК: шаг выше дописывает к нему каждый новый аккаунт, а у
  # владельца их два (его слово 12.10.2026), и читатель `ожидаемые_орг` берёт
  # набор. Образец на ОДИН uuid останавливал бы установку на верном конфиге —
  # ровно там, где шаг сам же этот список и записал (замер 14.10.2026).
  проверка "$step" "аккаунт владельца записан замером либо входа ещё нет" \
    "grep -qE '^LOGIN_EXPECTED_ORG=\"[0-9a-f-]{36}([ ,]+[0-9a-f-]{36})*\"' /etc/harness/harness.conf || ! sudo -u $AGENT_USER python3 '$PROJECT_DIR/scripts/check-login-expiry.py' --аккаунт-подписки >/dev/null 2>&1" \
    "grep -n LOGIN_EXPECTED_ORG /etc/harness/harness.conf; sudo -u $AGENT_USER python3 '$PROJECT_DIR/scripts/check-login-expiry.py' --аккаунт-подписки"
  if ! sudo -u "$AGENT_USER" python3 "$PROJECT_DIR/scripts/check-login-expiry.py" --аккаунт-подписки >/dev/null 2>&1; then
    # Руками это больше не делается: сторож входа (cron, каждые 15 мин) сам
    # пишет эталон замером, когда список пуст, — конфиг принадлежит агенту.
    скажи "  эталон аккаунта запишет сторож входа сам после OAuth-входа (check-login-expiry.py, каждые 15 мин)"
  fi
  проверка "$step" "pre-commit подключён к репозиторию проекта" \
    "[ -L '$PROJECT_DIR/.git/hooks/pre-commit' ] && [ -x '$PROJECT_DIR/.git/hooks/pre-commit' ]" \
    "ls -l '$PROJECT_DIR/.git/hooks/'"
  # Теперь скрипт запуска на месте — можно поднимать агента. Юнит поставлен
  # шагом 4 и ждал именно этого: на чистой машине он стартовал в пустоту
  # (203/EXEC) и валил установку (живой прогон 13.09.2026).
  # Самотест сторожа систем — здесь, где его файл уже разложен (шаг 4 ставит
  # юниты, но судить о коде до раскладки нечем).
  проверка "$step" "решения сторожа систем доказаны больными случаями" \
    "sudo -u $AGENT_USER bash $PROJECT_DIR/harness/demons/sentinel.sh --selftest" \
    "sudo -u $AGENT_USER bash $PROJECT_DIR/harness/demons/sentinel.sh --selftest"
  завести_готовые_ключи
  # Окна «Trust this folder?» и «Bypass Permissions» по умолчанию отвечают «No, exit», и первая
  # смена стояла бы на них: согласие — запуск этой установки. Только каталог проекта.
  local onboarded=""; (( READY_KEYS )) && onboarded=" --знаком"
  делай "sudo -H -u $AGENT_USER python3 -I '$PROJECT_DIR/scripts/lib/claude_consent.py' --дом '/home/$AGENT_USER' --проект '$PROJECT_DIR'$onboarded"
  делай "systemctl start harness-agent || true"
  проверка "$step" "harness-agent активен" \
    "[ \"\$(systemctl is-active harness-agent)\" = active ]" \
    "systemctl status harness-agent; journalctl -u harness-agent -n 30"
  проверка "$step" "tmux-сессия agent существует" \
    "sudo -u $AGENT_USER tmux ls | grep -q '^agent'" \
    "sudo -u $AGENT_USER tmux ls"
  DONE_LIST+=("харнес разложен в $PROJECT_DIR (+UNIFIED, +harness.conf в /etc/harness)")
  DONE_LIST+=("git init проекта, pre-commit подключён раскладчиком")
  DONE_LIST+=("harness-agent поднят: tmux-сессия agent живёт")
  отметить шаг_7а
}

шаг_7() { # канал связи Telegram (01-SPEC §7); Б — поддерживаемый дефолт, А — эксперимент
  local step="шаг 7 — канал Telegram (вариант $TG_CHANNEL_VARIANT)"; CURRENT_STEP="$step"
  уже_сделан шаг_7 && { скажи "[$step] пропуск (--resume)"; return 0; }
  заголовок "$step"
  if [[ "$TG_CHANNEL_VARIANT" == "A" ]]; then
    скажи "  вариант А (ЭКСПЕРИМЕНТ, механика подтверждений слабее — поддерживается только Б):"
    скажи "  официальный telegram-плагин; getUpdates владеет ТОЛЬКО плагин."
    делай "[ -x /usr/local/bin/bun ] && echo 'bun уже стоит' || { curl -fsSL https://bun.sh/install | sudo -u $AGENT_USER bash; ln -sf /home/$AGENT_USER/.bun/bin/bun /usr/local/bin/bun; }"
    делай "chown -hR $AGENT_USER:$AGENT_USER /home/$AGENT_USER/.claude && sudo -u $AGENT_USER mkdir -p /home/$AGENT_USER/.claude/channels/telegram"
    делай_тихо "TELEGRAM_BOT_TOKEN из $TG_TOKEN_FILE пишет агент в /home/$AGENT_USER/.claude/channels/telegram/.env, права 600 (значение скрыто)" \
      "read_saved_token | запуск_от_агента $AGENT_USER sh -c 'umask 077; { printf TELEGRAM_BOT_TOKEN=; cat; echo; } > \"\$1\" && chmod 600 \"\$1\"' _ /home/$AGENT_USER/.claude/channels/telegram/.env"
    делай "systemctl disable --now harness-dispatcher 2>/dev/null || true  # при варианте А юнит диспетчера НЕ работает"
    проверка "$step" "bun доступен по /usr/local/bin (плагины не читают ~/.bashrc)" \
      "sudo -u $AGENT_USER /usr/local/bin/bun --version" \
      "ls -l /usr/local/bin/bun; sudo -u $AGENT_USER /home/$AGENT_USER/.bun/bin/bun --version"
    проверка "$step" ".env плагина: формат TELEGRAM_BOT_TOKEN=..., права 600" \
      "grep -q '^TELEGRAM_BOT_TOKEN=.' /home/$AGENT_USER/.claude/channels/telegram/.env && [ \"\$(stat -c '%a' /home/$AGENT_USER/.claude/channels/telegram/.env)\" = '600' ]" \
      "stat -c '%a %U' /home/$AGENT_USER/.claude/channels/telegram/.env"
    проверка "$step" "юнит диспетчера не активен (единственный потребитель getUpdates — плагин)" \
      "[ \"\$(systemctl is-active harness-dispatcher 2>/dev/null || echo inactive)\" != active ]" \
      "systemctl status harness-dispatcher"
    DONE_LIST+=("канал вариант А (ЭКСПЕРИМЕНТ): bun + симлинк, .env плагина (600); диспетчер выключен")
  else
    скажи "  вариант Б (поддерживаемый): свой диспетчер tg-dispatcher.sh, юнит из 01-SPEC §4."
    скажи "  скрипт разложен шагом 7-а в $PROJECT_DIR/scripts/ — юнит ставится и включается сейчас."
    записать_файл /etc/systemd/system/harness-dispatcher.service 644 root:root <<EOF
[Unit]
Description=Harness Telegram dispatcher (single getUpdates consumer)
Wants=network-online.target
After=network-online.target

[Service]
User=$AGENT_USER
Environment=HOME=/home/$AGENT_USER
# Тот же каталог, что у службы панели: внутренние вызовы
# доказываются общим ключом.
Environment=PANEL_SECRETS_DIR=/var/lib/harness/panel-state
Environment=PATH=/usr/local/bin:/usr/bin:/bin
Environment=CLAUDE_CODE_DISABLE_ADAPTIVE_THINKING=1
Environment=CLAUDE_CODE_AUTO_COMPACT_WINDOW=800000
Environment=DISABLE_AUTOUPDATER=1
ExecStart=$PROJECT_DIR/scripts/tg-dispatcher.sh
Restart=always
RestartSec=10

[Install]
WantedBy=multi-user.target
EOF
    проверить_юнит "$step" /etc/systemd/system/harness-dispatcher.service
    забыть_старые_сообщения
    делай "systemctl daemon-reload && systemctl enable --now harness-dispatcher"
    проверка "$step" "harness-dispatcher активен" \
      "[ \"\$(systemctl is-active harness-dispatcher)\" = active ]" \
      "systemctl status harness-dispatcher; journalctl -u harness-dispatcher -n 30"
    DONE_LIST+=("канал вариант Б: юнит harness-dispatcher (единственный getUpdates-поток)")
  fi
  # Стенд без выхода в Telegram (живая проба установки в контейнере): живая
  # отправка невозможна по построению — внешней службы там нет. Раньше установка
  # на этом СТОПе кончалась, и шаги расписания демонов не выполнялись вовсе, то
  # есть проба не могла проверить самое важное (замер 28.09.2026). Дверь узкая и
  # ГРОМКАЯ: шаг не попадает в список проверенного, а требование проверить канал
  # руками уходит в «ОСТАЛОСЬ РУКАМИ».
  if [[ "${INSTALL_CHANNEL_CHECK:-1}" = "0" ]]; then
    скажи "  ВНИМАНИЕ: живая отправка в канал ПРОПУЩЕНА (INSTALL_CHANNEL_CHECK=0)."
    скажи "            Это режим стенда: на настоящей машине так ставить нельзя —"
    скажи "            канал остаётся НЕ проверенным, и владелец не узнает о беде."
    MANUAL_LIST+=("проверить канал живой отправкой: доставка НЕ подтверждена API (шаг пропущен режимом стенда)")
    return 0
  fi
  # общая для обоих вариантов проверка отправки: успех ТОЛЬКО при ok:true + message_id
  скажи "  + проба отправки: curl sendMessage (токен в команде скрыт), успех только при ok:true и message_id"
  if (( ! DRY )); then
    local token sent_id otvet
    token="$(read_saved_token)" || стоп "$step" "в $TG_TOKEN_FILE нет токена бота" "stat -c '%a %U %s' $TG_TOKEN_FILE"
    # URL с токеном уходит через stdin (curl -K -), а не в argv: argv виден в ps.
    otvet=$(printf 'url = "%s/bot%s/sendMessage"\n' "$TG_API" "$token" \
      | curl -s --max-time 20 -K - \
        -d chat_id="$TG_CHAT_ID" -d text="Канал установлен. Ответьте РЕПЛАЕМ на это сообщение словом: дошло") || otvet=""
    # «chat not found» — не поломка, а порядок: бот не может написать первым,
    # пока владелец не нажал Start. 13.10.2026 (первая установка) этот ответ рвал установку
    # стопом, и шаги 8–10 — расписание сторожей и панель — не выполнились вовсе.
    if ! sent_id=$(jq -e '.result.message_id' <<< "$otvet"); then
      if jq -e '.description | test("chat not found")' <<< "$otvet" >/dev/null 2>&1; then
        MANUAL_LIST=("ПЕРВЫМ: открой своего бота в Telegram и нажми Start — пока этого нет, бот не может написать первым; затем: $RESUME_CMD (перепроверит канал)" "${MANUAL_LIST[@]}")
        скажи "  бот ещё не может писать: владелец не нажал Start (chat not found) — иду дальше, канал перепроверит --resume"
        return 0
      fi
      стоп "$step" "отправка НЕ подтверждена API (нет ok:true/message_id): $(jq -r '.description // "ответа нет"' <<< "$otvet")" \
           "TOKEN=\$(sudo cat $TG_TOKEN_FILE); curl -s \"$TG_API/bot\$TOKEN/sendMessage\" -d chat_id=$TG_CHAT_ID -d text=проба | jq ."
    fi
    CHECKED_LIST+=("$step: доставка подтверждена API, message_id=$sent_id")
    скажи "  OK: message_id=$sent_id — сообщение владельцу ушло; вторая половина проверки (реплай «дошло») — в «ОСТАЛОСЬ РУКАМИ»"
    SENT_ID="$sent_id"
  else
    скажи "  проверка: jq -e '.result.message_id' в ответе sendMessage непуст"
  fi
  отметить шаг_7
}

шаг_8() { # базовый набор расширений (01-SPEC §8): ставится САМ, кодом
  local step="шаг 8 — базовый набор расширений"; CURRENT_STEP="$step"
  уже_сделан шаг_8 && { скажи "[$step] пропуск (--resume)"; return 0; }
  заголовок "$step"
  # Владелец 12.09.2026: «есть вещи которые сразу надо подключать по умолчанию
  # <…> у нас должен быть сразу набор установленный» и «Команды установки/
  # удаления плагинов и скилов не для человека, а для демонов и хуков».
  # Поэтому набор не печатается советом, а ставится: список — данные
  # (harness/config/extensions.yaml), установка — scripts/extensions.py.
  скажи "  набор берётся из данных: $PROJECT_DIR/harness/config/extensions.yaml"
  # П-13: совет про --channels уместен ТОЛЬКО при варианте А — в финале
  # варианта Б такой команды нет, печатать её значит путать владельца.
  if [[ "$TG_CHANNEL_VARIANT" == "A" ]]; then
    скажи "  telegram-плагин (вариант А) активируется флагом --channels при запуске агента — команда в «ОСТАЛОСЬ РУКАМИ»;"
  fi
  # Ставится ОТ ИМЕНИ АГЕНТА: плагины живут в его ~/.claude, а шаг идёт под root.
  # Расширения — необязательная часть (GitHub/маркетплейс бывают недоступны): сбой одного
  # плагина не должен ронять шаги 9–12 (crontab, панель, права). Он идёт в сводку.
  if делай "sudo -u $AGENT_USER python3 '$PROJECT_DIR/scripts/extensions.py' поставить-базовый" \
     && делай "sudo -u $AGENT_USER python3 '$PROJECT_DIR/scripts/extensions.py' состояние"; then
    CHECKED_LIST+=("$step: базовый набор расширений на месте")
  else
    FAILED_LIST+=("расширения: базовый набор поставлен не весь (вывод выше) — установка шла дальше; после починки сети: sudo -u $AGENT_USER python3 '$PROJECT_DIR/scripts/extensions.py' поставить-базовый")
    DONE_LIST+=("базовый набор расширений: НЕ завершён (см. сводку)")
    return 0
  fi
  проверка "$step" "скилы и шаблоны разложены (дисциплина пайплайна)" \
    "[ -d '$PROJECT_DIR/harness/skills' ] && [ -d '$PROJECT_DIR/harness/шаблоны-задач' ]" \
    "ls '$PROJECT_DIR/harness'"
  DONE_LIST+=("базовый набор расширений (данные: harness/config/extensions.yaml)")
  отметить шаг_8
}

шаг_9() { # crontab демонов, сверка со спекой (01-SPEC §9); прогоны — шаг 13
  local step="шаг 9 — crontab демонов"; CURRENT_STEP="$step"
  уже_сделан шаг_9 && { скажи "[$step] пропуск (--resume)"; return 0; }
  заголовок "$step"
  local D="$PROJECT_DIR/harness/demons"
  проверка "$step" "демоны разложены (иначе cron — тихий отказ)" \
    "[ -d '$D' ]" \
    "ls '$PROJECT_DIR/harness' 2>/dev/null || echo 'раскладка не выполнена (шаг 7-а)'"
  local cron_file=/tmp/harness-crontab
  (( DRY )) || cron_file="$(mktemp)"
  local spec_zadanij="$SCRIPT_DIR/harness/config/system-jobs.yaml"
  local cron_body; cron_body=$(стройки_crontab "$spec_zadanij" "$PROJECT_DIR" "$LOG_DIR")
  [ -n "$cron_body" ] || стоп "$step" "реестр системных заданий не дал ни строки: $spec_zadanij"
  записать_файл "$cron_file" 644 root:root <<EOF
$cron_body
EOF
  # Расписание хранится по пользователю, а не по HOME: самотест писал бы в живое.
  (( DRY )) || [[ "${HARNESS_SELFTEST:-0}" != 1 ]] || стоп "$step" "живой crontab не тронут: идёт самотест (HARNESS_SELFTEST=1)"
  делай "crontab -u $AGENT_USER - < '$cron_file'  # мы под root — ставим сразу, точно по таблице §9"
  проверка "$step" "crontab -l совпадает с таблицей §9" \
    "diff <(crontab -l -u $AGENT_USER) '$cron_file'" \
    "diff <(crontab -l -u $AGENT_USER) '$cron_file'; crontab -l -u $AGENT_USER"
  делай "rm -f '$cron_file'"
  # Набор прогонов — из того же реестра, что и расписания: две копии
  # одного списка разъезжаются молча, и разъехались (13.09.2026).
  local demons=(); mapfile -t demons < <(демоны_из_спеки "$SCRIPT_DIR/harness/config/system-jobs.yaml")
  # П-1б (классовая починка): набор демонов сверяется с таблицей §9 САМОЙ
  # спеки, не с собственной копией — установщик лежит рядом со спекой.
  # В dry-run crontab не ставится — сверяется массив прогонов (тот же набор,
  # которым живёт шаг); расхождение установщика со спекой ловится и без root.
  local spec_md="$SCRIPT_DIR/harness/config/system-jobs.yaml"
  if [[ -f "$spec_md" ]]; then
    скажи "  сверка набора демонов с реестром системных заданий: $spec_md"
    local sverka_rc=0
    if (( DRY )); then
      printf '%s\n' "$cron_body" | сверить_демонов_со_спекой "$spec_md" || sverka_rc=$?
    else
      crontab -l -u "$AGENT_USER" | сверить_демонов_со_спекой "$spec_md" || sverka_rc=$?
    fi
    if (( sverka_rc == 2 )); then
      # Сверять нечем. В сухом прогоне это нормально (python3 ставится шагом 2),
      # в боевом — уже поздно: шаг 2 прошёл, значит сломан он.
      if (( DRY )); then
        скажи "  сверка отложена до боевого прогона: python3-yaml ставится шагом 2"
      else
        стоп "$step" "нет python3 с yaml после шага 2 — сверить набор демонов нечем" \
          "python3 -c 'import yaml'; dpkg -l python3-yaml"
      fi
    elif (( sverka_rc )); then
      стоп "$step" "набор демонов crontab расходится с реестром системных заданий (перечень выше)" \
        "crontab -l -u $AGENT_USER; cat '$spec_md'"
    fi
    (( sverka_rc == 2 )) || скажи "  OK: набор демонов совпадает с реестром (${#demons[@]} демонов)"
    (( DRY )) || CHECKED_LIST+=("$step: набор демонов crontab = реестру system-jobs.yaml")
  else
    скажи "  сверка с реестром пропущена: файла нет рядом ($spec_md)"
  fi
  DONE_LIST+=("crontab $AGENT_USER: ${#demons[@]} демонов точно по таблице §9 (набор сверен со спекой)")
  отметить шаг_9
}

# Прогон идёт ПОСЛЕ первого коммита (шаг 11): devmap-selfheal и tokens-collector
# читают HEAD и git-личность, и на машине без них падали с кодом 128.
шаг_13() { # прогон каждого демона в env -i (образец §9)
  local step="шаг 13 — прогоны демонов в env -i"; CURRENT_STEP="$step"
  уже_сделан шаг_13 && { скажи "[$step] пропуск (--resume)"; return 0; }
  заголовок "$step"
  local spec_md="$SCRIPT_DIR/harness/config/system-jobs.yaml"
  local demons=(); mapfile -t demons < <(демоны_из_спеки "$spec_md")
  скажи ""
  скажи "  прогон каждого демона в чистом окружении (как его увидит cron), образец §9:"
  # Тяжёлым демонам при ПРОВЕРКЕ подставляется лёгкая работа: цель шага —
  # «демон запускается в чистом окружении cron», а не «прогнать всё, что он
  # делает по ночам». Замер 28.09.2026 (живая проба установки в контейнере):
  # nightly-gates внутри установки гонял полный набор ворот и один съедал
  # больше получаса — установка выглядела повисшей. Список — ДАННЫЕ этой
  # функции: строка «демон=переменная=значение».
  # Тяжёлые демоны — только на запускаемость: полный прогон ревизии проекта зовёт
  # модель по всем областям харнеса и держит лок карты десятки минут (установка
  # первая установка 13.10.2026 встала на нём). Полный прогон — по расписанию.
  local -a LIGHT_RUN=("nightly-gates=NIGHTLY_GATES_PROBE_ONLY=1" "nightly-mutations=NIGHTLY_MUTATIONS_PROBE_ONLY=1" "project-revision=REVIZIA_ENABLED=0")
  local d rc light pair off="" failed_before=${#FAILED_LIST[@]}
  (( DRY )) || off="$(выключенные_демоны "$spec_md" "$HARNESS_ROOT/harness.conf")" \
    || стоп "$step" "не прочитано, какие задания выключены своим ключом" "python3 -c 'import yaml'; ls -l '$spec_md' '$HARNESS_ROOT/harness.conf'"
  # Демоны здесь идут до входа владельца, и их rc≠0 в рабочем журнале запусков
  # сторож меток принял бы за падение (ложные карточки на копии sample-35 10.11.2026).
  local runs_dir="$LOG_DIR/install-demon-probe-runs"
  делай "agent_dir '$runs_dir'"
  журнал_агента "$LOG_DIR/install-demon-probe.log"
  for d in "${demons[@]}"; do
    if grep -qxF -- "$d" <<<"$off"; then скажи "  $d: выключено своим ключом в harness.conf — не проверяется"; continue; fi
    light=""
    for pair in "${LIGHT_RUN[@]}"; do
      [[ "${pair%%=*}" = "$d" ]] && light="${pair#*=}"
    done
    local script; script="$PROJECT_DIR/$(команда_скрипта "$spec_md" "$d")"
    # Через обёртку, как в crontab: при выключенном ключе прогон — это process.skip, exit 0.
    script="$PROJECT_DIR/scripts/run-background.sh $d -- $script"
    скажи "  + sudo -u $AGENT_USER env -i HOME=/home/$AGENT_USER PATH=/usr/local/bin:/usr/bin:/bin HARNESS_RUNS_DIR=$runs_dir /bin/sh -c '$script'; echo exit=\$?"
    if (( ! DRY )); then
      rc=0
      sudo -u "$AGENT_USER" env -i HOME="/home/$AGENT_USER" PATH=/usr/local/bin:/usr/bin:/bin \
        HARNESS_RUNS_DIR="$runs_dir" ${light:+"$light"} \
        /bin/sh -c 'exec >>"$1" 2>&1; exec /bin/sh -c "$2"' _ "$LOG_DIR/install-demon-probe.log" "$script" || rc=$?
      [[ -n "$light" ]] && скажи "    (проверка запускаемости: $light — полный прогон этого демона идёт по расписанию)"
      if (( rc == 0 )); then
        скажи "    exit=0 — $d зелёный"
        CHECKED_LIST+=("$step: $d в env -i, exit=0")
      elif [[ "$d" = check-login-expiry && $rc -eq 2 && ! -f "/home/$AGENT_USER/.claude/.credentials.json" ]]; then
        # Код 2 здесь — «входа ещё нет»: до `claude login` владельца он не лечится.
        скажи "    exit=2 — $d ждёт входа владельца (не отказ)"
        MANUAL_LIST+=("демон $d: зеленеет после входа владельца в claude (claude login под $AGENT_USER)")
      else
        скажи "    exit=$rc — $d УПАЛ (не прерываемся, свод в конце; лог: $LOG_DIR/install-demon-probe.log)"
        # Причина — в отчёт, а не только в журнал: на стенде журнал остаётся
        # внутри контейнера, и читать его нечем (замер 14.10.2026).
        sudo -u "$AGENT_USER" tail -3 "$LOG_DIR/install-demon-probe.log" 2>/dev/null \
            | sed 's/^/      причина: /' || true
        FAILED_LIST+=("демон $d: exit=$rc в env -i — смотреть $LOG_DIR/install-demon-probe.log и $script")
      fi
    fi
  done
  скажи "  (метки heartbeat: ls -l $HEARTBEAT_DIR — успешные демоны обновили свои; полная сверка — после первых суток)"
  DONE_LIST+=("${#demons[@]} демонов прогнаны в env -i (после первого коммита каркаса)")
  # Отметка — только без отказов: иначе --resume пропустил бы шаг и ответил «упавших шагов нет».
  if (( ${#FAILED_LIST[@]} == failed_before )); then отметить шаг_13; fi
}

шаг_9б() { # служба потока проверок: срез с потолком, пары service+timer, таймеры включены (спека hr.process-dispatcher §Г.1)
  local step="шаг 9б — служба потока проверок"; CURRENT_STEP="$step"
  # Без пропуска по штампу, как шаги 1б и 12: юниты — порождение данных (потолки
  # harness.conf, расписание process-library.yaml), и --resume — единственная дверь,
  # которой новый потолок или расписание доезжает до поставленной машины.
  # Перезапись теми же байтами, daemon-reload и включение таймеров повторимы.
  заголовок "$step"
  # Потолки — ключи harness.conf: живой конфиг, если в нём они уже есть, иначе образец пакета
  # (живой, поставленный до этого шага, ключей не имеет, и его мы не переписываем).
  local conf="${HARNESS_CONF:-}"
  if [[ -z "$conf" ]]; then
    conf="$HARNESS_SRC/config/harness.conf"
    grep -qs '^CHECKS_CPU_QUOTA=' /etc/harness/harness.conf && conf=/etc/harness/harness.conf
  fi
  # Имена юнитов — из тех же id: список судится до того, как первый юнит ляжет в /etc.
  local checks_ids
  checks_ids="$(package_check_ids)" \
    || стоп "$step" "нет годного списка службы потока проверок" "python3 -I '$HARNESS_SRC/scripts/lib/process_library.py' --package-only checks-ids"
  local units_dir unit unit_files=()
  units_dir="$(mktemp -d)"
  HARNESS_CONF="$conf" python3 -I "$HARNESS_SRC/scripts/lib/process_library.py" --package-only checks-units \
      "$units_dir" "$PROJECT_DIR" "$LOG_DIR" "$AGENT_USER" \
    || стоп "$step" "юниты службы потока проверок не порождены" \
         "HARNESS_CONF='$conf' python3 -I '$HARNESS_SRC/scripts/lib/process_library.py' --package-only checks-units /tmp/x '$PROJECT_DIR' '$LOG_DIR' '$AGENT_USER'"
  for unit in "$units_dir"/*; do
    записать_файл "/etc/systemd/system/$(basename "$unit")" 644 root:root < "$unit"
    unit_files+=("/etc/systemd/system/$(basename "$unit")")
  done
  rm -rf "$units_dir"
  for unit in "${unit_files[@]}"; do
    проверить_юнит "$step" "$unit"
  done
  записать_файл /etc/systemd/system/harness-sentinel.timer 644 root:root <<EOF
[Unit]
Description=Harness sentinel каждые 5 минут

[Timer]
OnCalendar=*:0/5
AccuracySec=30s
Persistent=true

[Install]
WantedBy=timers.target
EOF
  unit_files+=(/etc/systemd/system/harness-sentinel.timer)
  проверить_юнит "$step" /etc/systemd/system/harness-sentinel.timer
  # Умолчание systemd (stop) гасит всю службу, когда ядро убило по памяти одного её потомка: одна
  # проверка уносила смену с помощниками. Добавка по префиксу имени действует на все службы harness-*
  # и без их перезапуска; имя — переменной, чтобы сборщик своих юнитов не принял его за юнит.
  local oom_dropin=harness-.service.d/oom.conf
  записать_файл "/etc/systemd/system/$oom_dropin" 644 root:root <<'EOF'
[Service]
OOMPolicy=continue
EOF
  делай "systemctl daemon-reload"
  проверка "$step" "нехватка памяти у одного потомка не гасит службу агента" \
    "[ \"\$(systemctl show harness-agent -p OOMPolicy --value)\" = continue ]" \
    "systemctl show harness-agent -p OOMPolicy -p DropInPaths"
  # Лежащие выключенными таймеры после перезагрузки не запускались ни разу: включает установщик.
  local checks_id timer_units=()
  for checks_id in $checks_ids; do timer_units+=("harness-$checks_id.timer"); done
  timer_units+=(harness-sentinel.timer)
  делай "включить_таймеры ${timer_units[*]}"
  проверка "$step" "все таймеры харнеса включены (is-enabled)" \
    "все_таймеры_включены ${timer_units[*]}" \
    "все_таймеры_включены ${timer_units[*]}; systemctl list-unit-files 'harness-*.timer'"
  DONE_LIST+=("служба потока проверок: срез harness-checks.slice и ${#unit_files[@]} юнитов; все таймеры харнеса включены")
  отметить шаг_9б
}

# ------------------------------------------------------------------ финал ----

шаг_11() { # первый коммит каркаса — ПОСЛЕДНИМ: гейты судят расписание и юниты, которых до шага 9 нет
  local step="шаг 11 — первый коммит каркаса"; CURRENT_STEP="$step"
  уже_сделан шаг_11 && { скажи "[$step] пропуск (--resume)"; return 0; }
  заголовок "$step"
  # Красный гейт установку не обрывает: все провалы хук печатает списком выше, а
  # сводка называет их. Отметка шага — только при успехе, иначе --resume не повторит.
  делай "зафиксировать_пакет '$AGENT_USER' '/home/$AGENT_USER/starter/STARTER-PACKAGE' && первый_коммит_каркаса '$PROJECT_DIR' '$AGENT_USER' && DONE_LIST+=('первый коммит каркаса сделан установщиком через честную дверь пайплайна; docs/ИЗМЕНЕНИЯ-ПАКЕТА.md — заготовкой') && отметить шаг_11 || FAILED_LIST+=('шаг 11: первый коммит каркаса не сделан (причины выше); после починки: sudo bash USTANOVIT.sh --resume')"
}

осталось_руками() {
  заголовок "ОСТАЛОСЬ РУКАМИ (только физически неавтоматизируемое)"
  local AGENT_DEAD_HINT=15 agent_cmd
  # Команду запуска считает та же функция, что кладёт её сторожу (носитель личности,
  # без чужого входа): набранная руками шла бы мимо неё.
  agent_cmd=$(PROJECT_DIR="$PROJECT_DIR" HARNESS_CONF="$HARNESS_SRC/config/harness.conf" HARNESS_INSTALL_CONF=/dev/null \
    bash -c '. "$1/scripts/lib/config.sh"; konf_zagruzit AGENT_START_CMD; komanda_agenta "${AGENT_START_CMD:-claude --dangerously-skip-permissions}"' \
    _ "$HARNESS_SRC" 2>/dev/null) || agent_cmd=""
  [[ -n "$agent_cmd" ]] || agent_cmd="bash $PROJECT_DIR/scripts/start-agent.sh --команда   # напечатает команду запуска"
  if [[ -r "$HARNESS_SRC/config/harness.conf" ]]; then
    AGENT_DEAD_HINT=$(sed -n 's/^[[:space:]]*AGENT_DEAD_MIN=\([0-9]*\).*/\1/p' \
                      "$HARNESS_SRC/config/harness.conf" | tail -n1)
    AGENT_DEAD_HINT="${AGENT_DEAD_HINT:-15}"
  fi
  скажи ""
  скажи "ЭТОТ БЛОК СОХРАНЁН ФАЙЛОМ: $ROOT_LOG_DIR/ОСТАЛОСЬ-РУКАМИ.txt — закрыли"
  скажи "терминал, потеряли прокрутку: откройте файл, там ровно этот текст."
  скажи ""
  скажи "ГДЕ ВВОДИТЬ. Всё ниже — команды ВАШЕЙ оболочки, кроме отмеченного"
  скажи "«ВНУТРИ tmux» и «ВНУТРИ Claude Code». В самого агента вы вводите ровно"
  скажи "один текст — первый промпт (пункт в); дальше только Telegram."
  скажи ""
  скажи "ВЫХОД ИЗ СЕССИИ АГЕНТА — Ctrl+B, отпустить, затем D (агент продолжает)."
  скажи "Ctrl+C дважды или /exit ЗАКРЫВАЮТ агента: tmux останется, работать будет"
  скажи "некому. Сторож session-warden заметит это за ~${AGENT_DEAD_HINT} мин, поднимет сам и"
  скажи "напишет в Telegram — но проще не ронять."
  скажи ""
  скажи "а) OAuth-вход (подписка Max) — ДЕЛАЙТЕ СРАЗУ В СЕССИИ АГЕНТА,"
  скажи "   тогда та же сессия и авторизуется, и останется работать:"
  скажи ""
  скажи "   sudo -u $AGENT_USER -H bash $PROJECT_DIR/scripts/start-agent.sh   # поднимет сессию agent с агентом"
  скажи "   sudo -u $AGENT_USER -H tmux attach -t agent"
  скажи "   # Если в сессии вместо экрана входа оболочка — ВНУТРИ tmux:"
  скажи "   cd $PROJECT_DIR && $agent_cmd"
  скажи "   # Только так: голый claude стартует без личности (ядро, стандарты, роль)."
  скажи ""
  скажи "   Появится ссылка — откройте её В БРАУЗЕРЕ НА СВОЁМ КОМПЬЮТЕРЕ, войдите в"
  скажи "   аккаунт и вставьте код обратно."
  скажи "   Есть готовый ключ (claude setup-token) — вместо входа повторите установку с ним:"
  скажи "   sudo ACCOUNT_KEY_FILES=/путь/к/файлу-с-ключом bash $SELF --resume"
  скажи "   Подключайтесь НОРМАЛЬНЫМ SSH-клиентом, НЕ браузерным терминалом:"
  скажи "   браузерные ломают длинную строку кода переносами → «OAuth error: Invalid code»."
  скажи "   Вход сохраняется в /home/$AGENT_USER/.claude/ — повторно не потребуется."
  скажи "   Команда запуска — ровно та, которой сторож поднимает агента после"
  скажи "   ротации (AGENT_START_CMD в harness.conf): без флага после первой"
  скажи "   ротации она сменилась бы у вас под руками."
  скажи "   claude запускайте только от $AGENT_USER (sudo -u $AGENT_USER -H …): от root он"
  скажи "   пишет в тот же каталог, и агент теряет вход."
  скажи ""
  скажи "   НЕ закрывайте Claude Code. Отключитесь: Ctrl+B, затем D."
  скажи ""
  скажи "   Проверка входа действием — в ВАШЕЙ оболочке (01-SPEC §3 и §6):"
  скажи ""
  скажи "   sudo -u $AGENT_USER -H bash -c 'cd ~ && claude -p \"ответь одним словом: работаю\" --output-format text'"
  скажи "   sudo -u $AGENT_USER -H bash -c 'cd ~ && claude -p \"создай файл /tmp/probe_perm.txt со словом ok и скажи готово\" --output-format text' && cat /tmp/probe_perm.txt"
  скажи ""
  if [[ "$TG_CHANNEL_VARIANT" == "A" ]]; then
    скажи "б) Запуск агента с каналом и сопряжение бота (вариант А — ЭКСПЕРИМЕНТ,"
    скажи "   механика подтверждений слабее; поддерживаемый путь — вариант Б):"
    скажи ""
    скажи "   sudo -u $AGENT_USER -H tmux attach -t agent"
    скажи "   # внутри tmux (флаг --channels нужен ПРИ КАЖДОМ запуске; личность даёт носитель):"
    скажи "   cd $PROJECT_DIR && $agent_cmd --channels plugin:telegram@claude-plugins-official"
    скажи ""
    скажи "   Затем в Telegram напишите боту ДВА сообщения — 6-символьный код придёт"
    скажи "   в ответ на ВТОРОЕ. В сессии Claude Code выполните:"
    скажи ""
    скажи "   /telegram:access pair КОД-ИЗ-ВТОРОГО-СООБЩЕНИЯ"
    скажи "   /telegram:access policy allowlist   # обязательно"
    скажи ""
    скажи "   Отключиться от tmux: Ctrl+B, затем D — агент продолжит работать."
  else
    скажи "б) Двусторонняя проверка канала (вариант Б, через ДИСПЕТЧЕР):"
    скажи ""
    скажи "   Ответьте В TELEGRAM «дошло» на пробное сообщение бота, затем:"
    скажи ""
    скажи "   ls -t $LOG_DIR/inbox/ | head -1        # файл входящего появился"
    скажи "   cat \"$LOG_DIR/inbox/\$(ls -t $LOG_DIR/inbox/ | head -1)\"   # текст «дошло»"
    скажи "   # РУЧНОЙ getUpdates НЕ ВЫЗЫВАТЬ: диспетчер — единственный потребитель;"
    скажи "   # ручной вызов украдёт апдейт и вгонит юнит в 409-паузу на 300 с."
  fi
  скажи ""
  скажи "в) Первый промпт агенту — ЕДИНСТВЕННОЕ, что вводится ВНУТРИ Claude Code"
  скажи "   (фаза 3 ИНСТРУКЦИЯ-ВЛАДЕЛЬЦУ; при варианте А можно прямо в Telegram):"
  скажи ""
  скажи "   sudo -u $AGENT_USER -H tmux attach -t agent    # claude уже там после пункта а"
  скажи ""
  скажи "   Вставьте в чат агента этот текст:"
  скажи ""
  скажи "   Прочитай $PROJECT_DIR/harness/config/mechanisms.yaml и файл"
  скажи "   /home/$AGENT_USER/starter/STARTER-PACKAGE/razrabotka/03-ЗАДАНИЕ-НОВОМУ-АГЕНТУ.md — и выполняй его"
  скажи "   по порядку, начиная с раздела 2. Отчитывайся в Telegram по каждому блоку."
  скажи ""
  скажи "   Затем Ctrl+B, затем D. С этого момента руль у агента; следите по Telegram."
  скажи ""
  скажи "г) Убедиться, что агент жив (в ВАШЕЙ оболочке, в любой момент):"
  скажи ""
  скажи "   systemctl is-active harness-agent"
  скажи "   sudo -u $AGENT_USER -H tmux ls"
  скажи "   sudo -u $AGENT_USER -H tmux display-message -p -t agent '#{pane_current_command}'"
  скажи ""
  скажи "   Последняя должна печатать claude или node. Печатает bash — агент выпал"
  скажи "   в оболочку: подключитесь и запустите «bash $PROJECT_DIR/scripts/start-agent.sh --в-панель»,"
  скажи "   либо подождите — сторож поднимет сам и напишет вам."
  # Подсказки, добавленные шагами (запасной код панели, вывод наружу), печатались
  # в сводке — а файлом сохраняется только ЭТОТ блок, и подсказка оставалась в
  # прокрутке терминала, которую владелец не перечитывает (ревью кода F-09).
  if (( ${#MANUAL_LIST[@]} )); then
    скажи ""
    скажи "ОТ ШАГОВ УСТАНОВКИ:"
    local stroka   # ИМЯ ЛАТИНИЦЕЙ: bash кириллические не берёт (улика тут же)
    for stroka in "${MANUAL_LIST[@]}"; do скажи "   • $stroka"; done
  fi
}

сводка() {
  заголовок "ИТОГОВАЯ СВОДКА"
  скажи ""
  if (( DRY )); then скажи "Было бы поставлено (dry-run, ничего не исполнялось):"; else скажи "Поставлено:"; fi
  if ((${#DONE_LIST[@]})); then printf '  - %s\n' "${DONE_LIST[@]}"; fi
  скажи ""
  скажи "Проверено (каждая проверка — из 01-SPEC):"
  if ((${#CHECKED_LIST[@]})); then printf '  - %s\n' "${CHECKED_LIST[@]}"; else скажи "  (dry-run: проверки напечатаны, не исполнялись)"; fi
  скажи ""
  if ((${#FAILED_LIST[@]})); then
    скажи "УПАЛО (установка не прервана, чинить до приёмки):"
    printf '  - %s\n' "${FAILED_LIST[@]}"
    скажи "  Демоны, зовущие claude, зеленеют только ПОСЛЕ OAuth-входа — перепрогнать образцом §9."
  else
    скажи "Упавших шагов нет."
  fi
  скажи ""
  # Не вопрос при установке, а строка: режим меняется в любой день. harness.conf пишет агент — только чтение.
  local update_mode
  update_mode="$(sed -n 's/^UPDATE_MODE="\{0,1\}\([a-z]*\).*/\1/p' "$HARNESS_ROOT/harness.conf" 2>/dev/null | tail -n 1)" || true
  скажи "Обновления харнеса: режим ${update_mode:-auto} (auto — ставит сам, ask — спрашивает в Telegram, manual — только сообщает). Сменить: sudo -u $AGENT_USER python3 $PROJECT_DIR/scripts/write-key.py UPDATE_MODE ask"
  скажи ""
  скажи "Дальше: блок «ОСТАЛОСЬ РУКАМИ» выше, затем razrabotka/ЧЕК-ЛИСТ-ПРИЁМКИ.md (раздел А) и razrabotka/03-ЗАДАНИЕ-НОВОМУ-АГЕНТУ.md."
  скажи ""
  скажи "Крупные наборы (возможности) НЕ ставятся при установке — только по условию:"
  скажи "   sudo -u $AGENT_USER bash $PROJECT_DIR/scripts/capability.sh список"
  скажи "   (в комплекте «мобильная-разработка»: ставится, когда в задаче появилось приложение)"
}

положить_корневую_копию() { # $1=источник $2=цель $3=права: ставит, только если содержимое расходится
  cmp -s "$1" "$2" && return 0
  делай "install -D -o root -g root -m $3 '$1' '$2'"
}

корневые_копии_панели() { # root-копии вне дерева агента: шаг 10 ставит, шаг 12 довозит на --resume
  # Источник — пакет, а не проект: проект правит агент, и подмена стала бы root-кодом даже
  # тогда, когда сам пакет сверен с подписью (root-act).
  положить_корневую_копию "$HARNESS_SRC/panel/panel-expose-root.sh" /usr/local/lib/harness/panel-expose-root.sh 0755
  положить_корневую_копию "$HARNESS_SRC/scripts/lib/config.sh" /usr/local/lib/harness/lib/config.sh 0644
  положить_корневую_копию "$HARNESS_SRC/panel/nginx-panel.conf.in" /usr/local/lib/harness/nginx-panel.conf.in 0644
}

шаг_10() { # панель владельца: пользователь, права, служба, вход (01-SPEC §10)
  local step="шаг 10 — панель владельца"; CURRENT_STEP="$step"
  уже_сделан шаг_10 && { скажи "[$step] пропуск (--resume)"; return 0; }
  заголовок "$step"
  # Зачем шаг вообще есть. Замер 13.09.2026 на чистой установке: службы панели
  # нет, пользователя нет, каталога состояния нет, sudoers нет — всё это на
  # рабочей машине было заведено РУКАМИ, и у нового владельца панели не
  # возникало вовсе. Панель — единственное окно владельца в харнес кроме
  # канала, и «поставит потом» тут значит «не поставит никто».
  local PANEL_STATE="/var/lib/harness/panel-state"
  local SUDOERS_SHABLON="$HARNESS_SRC/panel/sudoers-paneli.in"

  # 1. Группа ОТДЕЛЬНО от пользователя: `useradd --system` заводит группу лишь
  # при USERGROUPS_ENAB yes, а юнит вшито требует Group=harness-panel и падает
  # с 216/GROUP (ревью спеки 13.09.2026, S-10).
  делай "getent group harness-panel >/dev/null || groupadd --system harness-panel"
  делай "getent passwd harness-panel >/dev/null || useradd --system -g harness-panel --no-create-home --shell /usr/sbin/nologin harness-panel"
  проверка "$step" "пользователь и группа harness-panel заведены" \
    "getent passwd harness-panel >/dev/null && getent group harness-panel >/dev/null && [ \"\$(id -gn harness-panel)\" = harness-panel ]" \
    "getent passwd harness-panel; getent group harness-panel; id harness-panel"

  # 2. АГЕНТ в группе панели. Без этого диспетчер не прочитает внутренний ключ
  # (служба пишет его 0640 своей группой), /vnutr/token ответит 404, и команда
  # «панель» МОЛЧА не выдаст ссылку — панель есть, войти нельзя (S-01).
  local panel_group_new=0
  id -nG "$AGENT_USER" 2>/dev/null | grep -qw harness-panel || panel_group_new=1
  делай "id -nG $AGENT_USER | grep -qw harness-panel || usermod -aG harness-panel $AGENT_USER"
  проверка "$step" "$AGENT_USER состоит в группе harness-panel (иначе ссылка входа не выдаётся)" \
    "prerequisite_present группа-панели" \
    "id -nG $AGENT_USER"
  # Дополнительные группы процесс берёт при СТАРТЕ: диспетчер поднят шагом 7 и
  # без перезапуска останется без группы панели — ссылка молча не выдастся
  # (ревью кода 13.09.2026, F-08).
  # Перезапуск убивает tmux-сессию агента вместе с работающей сменой, поэтому он идёт
  # только если группа выдана ИМЕННО сейчас: у агента, уже состоящего в группе, процессы её имеют.
  if (( panel_group_new )); then
    делай "systemctl try-restart harness-dispatcher.service harness-agent.service"
  else
    скажи "  $AGENT_USER уже в группе harness-panel — перезапуск диспетчера и агента не нужен"
  fi

  # 3. Общий каталог состояния: setgid, чтобы файлы двух писателей (служба и
  # диспетчер) наследовали одну группу.
  делай "agent_dir '$PANEL_STATE' 2770 harness-panel"
  проверка "$step" "каталог состояния 2770 $AGENT_USER:harness-panel" \
    "[ \"\$(stat -c '%a %U %G' '$PANEL_STATE')\" = '2770 $AGENT_USER harness-panel' ]" \
    "stat -c '%a %U %G' '$PANEL_STATE'"

  # 4. Права службы. visudo -c проверяет СИНТАКСИС; смысл проверяется отдельно
  # (S-08), а права файла — обязательны: sudo молча игнорирует файл в
  # sudoers.d, если он не 0440 root:root, и visudo этого не видит (S-09).
  проверка "$step" "шаблон прав панели на месте" \
    "[ -f '$SUDOERS_SHABLON' ]" "ls -la '$HARNESS_SRC/panel'"
  выдать_sudoers "$step" harness-panel "sed -e 's|@PROJECT_DIR@|$PROJECT_DIR|g' -e 's|@AGENT_USER@|$AGENT_USER|g' '$SUDOERS_SHABLON'"
  проверка "$step" "право выдано ПО СМЫСЛУ: три скрипта видны в sudo -l" \
    "sudo -n -l -U harness-panel | grep -q '$PROJECT_DIR/scripts/write-key.py'" \
    "sudo -n -l -U harness-panel"

  # 4б. Root-скрипт вывода панели наружу — ВНЕ дерева агента. Право запускать
  # от root файл из каталога, куда агент пишет, равно полным правам (ревью
  # кода 13.09.2026, F-03), поэтому копия кладётся сюда, root:root.
  делай "install -d -o root -g root -m 0755 /usr/local/lib/harness"
  корневые_копии_панели
  проверка "$step" "скрипт вывода наружу лежит вне дерева агента (root:root)" \
    "[ \"\$(stat -c '%U %a' /usr/local/lib/harness/panel-expose-root.sh)\" = 'root 755' ]" \
    "ls -la /usr/local/lib/harness"

  # 5. Порт свободен ДО запуска: чужой процесс на нём отвечает 200, а юнит с
  # Restart=always крутится в отказе — проверка «панель отвечает» зеленела бы
  # при мёртвой панели (S-03).
  local PANEL_PORT
  PANEL_PORT=$(grep -o -- '--порт [0-9]\+' "$HARNESS_SRC/panel/harness-panel.service.in" | grep -o '[0-9]\+' | head -1 || true)
  PANEL_PORT="${PANEL_PORT:-8787}"
  # Проверка питоном, а не `ss`: iproute2 на чистой машине нет (живая проба в
  # контейнере 13.09.2026), а python3 ставится шагом 2 и есть всегда. Порт,
  # занятый НАШЕЙ службой, — это норма повторного прогона.
  проверка "$step" "порт $PANEL_PORT свободен или занят самой панелью" \
    "systemctl is-active --quiet harness-panel || python3 -c \"import socket,sys; s=socket.socket(); sys.exit(1 if s.connect_ex(('127.0.0.1',$PANEL_PORT))==0 else 0)\"" \
    "python3 '$PROJECT_DIR/scripts/who-is-on-port.py' $PANEL_PORT; systemctl status harness-panel --no-pager | head -5"

  # 6. Юнит собирается из шаблона по паспорту; enable + restart, а не
  # `enable --now`: активный юнит он не перезапускает, и работал бы старый
  # процесс со старым путём (S-07).
  # ПОД ROOT, а не от имени агента: сборщик внутри зовёт `sudo install` и
  # `systemctl daemon-reload`, а у агента на чистой машине прав NOPASSWD на
  # них нет — живая проба в контейнере 13.09.2026 встала именно здесь.
  # HARNESS_CONF пуст намеренно: harness.conf пишет агент, и под root его строк быть не должно.
  делай "HARNESS_CONF=/dev/null PANEL_UNIT_TEMPLATE='$HARNESS_SRC/panel/harness-panel.service.in' bash '$HARNESS_SRC/scripts/panel-unit.sh'"
  делай "systemctl enable harness-panel"
  делай "systemctl restart harness-panel"
  проверка "$step" "служба harness-panel активна" \
    "systemctl is-active --quiet harness-panel" \
    "systemctl status harness-panel --no-pager -l | tail -20; journalctl -u harness-panel -n 30 --no-pager"

  # 7. Запасной вход. Страница входа обещает словами «код, выданный при
  # установке», а не выдавал его никто: без канала панель была бы недостижима
  # навсегда (S-06). Код показывается ОДИН раз.
  local ZAPASNOJ=""
  if (( DRY )); then
    скажи "  + sudo -u $AGENT_USER python3 $PROJECT_DIR/harness/panel/login.py --запасной-код"
  else
    # Повторный прогон шага (он идемпотентен и потому обычен) НЕ перевыпускает
    # код: CLI отвечает отказом и кодом 4, а новый отменил бы тот, который
    # владелец уже сохранил при первой установке (ревью кода 13.09.2026, F-21).
    # `|| true` обязателен: под `set -Eeuo pipefail` код 4 из подстановки
    # срабатывает как ошибка, trap ERR обрывает установку, и ветка «прежний
    # действует» недостижима — шаг 10 не отмечается, и --resume падает там же
    # (ревью безопасности 13.09.2026, F-sec-03).
    ZAPASNOJ=$( { sudo -u "$AGENT_USER" python3 "$PROJECT_DIR/harness/panel/login.py" --запасной-код || true; } 2>/dev/null | head -1)
    if [ -z "$ZAPASNOJ" ]; then
      скажи "  запасной код уже был выдан прежним прогоном — прежний действует, новый не выпускаю"
      MANUAL_LIST+=("Запасной код входа в панель выдан при первой установке — действует он, нового не было")
    fi
    if [ -n "$ZAPASNOJ" ]; then
      # Код уходит В КАНАЛ, а не в файл установки: файл лежит в каталоге логов
      # с правами 644, и запасной вход в панель стал бы читаемым для любой
      # учётки машины. Владелец видит только канал — туда и шлём.
      if sudo -u "$AGENT_USER" bash "$PROJECT_DIR/scripts/tg_send.sh" \
           "Запасной код входа в панель (показывается один раз, храните его): $ZAPASNOJ" >/dev/null 2>&1; then
        MANUAL_LIST+=("Запасной код входа в панель отправлен вам в Telegram — сохраните его")
      else
        # Канал ещё не живой: код нужен владельцу сейчас, и другого носителя
        # нет. Говорим прямо, что он показан здесь один раз.
        скажи ""
        скажи "  ЗАПАСНОЙ КОД ВХОДА В ПАНЕЛЬ (канал не ответил, показан ОДИН раз): $ZAPASNOJ"
        MANUAL_LIST+=("Запасной код входа в панель показан выше в выводе установки — канал его не принял")
      fi
    fi
  fi

  # 8. Живая проверка — ВХОДОМ, а не страницей. `curl /` отдаёт 200 гостю даже
  # когда войти невозможно (S-02). Ответ панели доказывает разом: юнит жив,
  # внутренний ключ читается диспетчером, chat_id совпал. «Не выведена
  # наружу» — законный ответ на этом шаге: рубеж ставится командой владельца.
  проверка "$step" "панель отвечает диспетчеру и узнаёт владельца" \
    "timeout 20 bash -c 'until sudo -u $AGENT_USER python3 \"$PROJECT_DIR/harness/panel/client.py\" --ссылка \"$TG_CHAT_ID\" 2>&1 | grep -qE \"/vhod\\?t=|не выведена наружу\"; do sleep 1; done'" \
    "sudo -u $AGENT_USER python3 '$PROJECT_DIR/harness/panel/client.py' --ссылка '$TG_CHAT_ID'; journalctl -u harness-panel -n 30 --no-pager"

  DONE_LIST+=("панель владельца: служба harness-panel, каталог состояния, права, запасной код")
  grep -q '^PANEL_TUNNEL="\?1' /etc/harness/harness.conf 2>/dev/null \
    || MANUAL_LIST+=("Панель закрыта из интернета. Открыть адресом trycloudflare — попросите агента в Telegram или: sudo -u $AGENT_USER python3 $PROJECT_DIR/scripts/write-key.py PANEL_TUNNEL 1; закрыть — то же с 0")
  отметить шаг_10
}

# ----------------------------------------------------------------- прогон ----

(( DRY )) && заголовок "РЕЖИМ --dry-run: команды печатаются, НИЧЕГО не исполняется"
[[ -n "${TMUX:-}${STY:-}" ]] || скажи "Совет: запускайте установку в tmux или screen — обрыв SSH не убьёт её посреди apt."
отметить_начало
проверить_ос_установки
поставить_для_опроса
опрос

# Пути проверяются ПОСЛЕ опроса и ДО первого шага — на каждом запуске, включая
# --resume (там вопросов нет вовсе, а конфиг мог быть поправлен руками неверно).
if ! сверить_пути_конфига; then
  стоп "проверка значений до шагов" \
    "путь из $CONF не годится (причина выше) — ни один шаг не начинался" \
    "grep -n 'PROJECT_DIR\|SECRETS_DIR\|LOG_DIR\|HEARTBEAT_DIR' $CONF"
fi
# Обрыв SSH шлёт SIGHUP и убивал установку посреди apt (dpkg оставался
# «interrupted»). Сигнал глушится после опроса, весь вывод дублируется в файл:
# закрытое окно не стирает ответ на «что произошло».
if (( ! DRY )); then
  trap '' HUP
  mkdir -p "$ROOT_LOG_DIR"
  INSTALL_LOG="$ROOT_LOG_DIR/install.log"
  touch "$INSTALL_LOG"; chmod 640 "$INSTALL_LOG"
  # Ctrl+C приходит всей группе: без ловушки tee умер бы раньше итоговой строки.
  exec > >(trap '' TERM INT; exec tee -a "$INSTALL_LOG") 2>&1
  скажи "полный вывод установки пишется в $INSTALL_LOG"
  дождаться_cloud_init
fi
# Блок «ОСТАЛОСЬ РУКАМИ» — единственная в установке инструкция ЧЕЛОВЕКУ, и до
# сих пор она жила только в прокрутке терминала: закрыл окно — искать негде.
# tee кладёт её файлом; путь назван внутри самого блока (иначе владелец не
# узнает, что файл есть). Отказ записи не валит установку, но и не молчит:
# pipefail сделал бы упавший tee провалом всего прогона на последнем шаге.
MANUAL_FILE="$ROOT_LOG_DIR/ОСТАЛОСЬ-РУКАМИ.txt"
финал() {
  # Идёт и при СТОПЕ на шаге. Провал проверки звал `стоп` → exit, и владелец
  # оставался без файла подсказок и без сводки — то есть без ответа на вопрос
  # «что уже стоит, а что упало» ровно тогда, когда он нужнее всего (ревью
  # кода 13.09.2026, F-10). Запасной код панели жил в этом же блоке.
  (( FINAL_DONE )) && return 0
  FINAL_DONE=1
  пульс_стоп
  if (( DRY )); then
    осталось_руками
  elif ! осталось_руками | tee "$MANUAL_FILE"; then
    скажи "ВНИМАНИЕ: блок «ОСТАЛОСЬ РУКАМИ» не записан в $MANUAL_FILE — сохраните его из прокрутки терминала"
  fi
  сводка
}
FINAL_DONE=0

выдать_sudoers() { # $1=шаг $2=имя файла в sudoers.d $3=команда, печатающая содержимое
  # Файл сперва собирается и проверяется во временном месте: битый файл в
  # sudoers.d ломает sudo целиком, а не одно правило.
  local step="$1" name="$2" gen="$3" tmp="/tmp/harness-$2.sudoers"
  (( DRY )) || tmp="$(mktemp)"
  делай "$gen > '$tmp'"
  проверка "$step" "sudoers $name корректен до установки (visudo -cf)" \
    "visudo -cf '$tmp'" "visudo -cf '$tmp'; cat '$tmp'"
  делай "install -o root -g root -m 0440 '$tmp' /etc/sudoers.d/$name"
  делай "rm -f '$tmp'"
  проверка "$step" "sudoers $name установлен и корректен" \
    "visudo -cf /etc/sudoers.d/$name" "visudo -cf /etc/sudoers.d/$name"
}

# Без отметки .done НАМЕРЕННО: права агента растут от версии к версии пакета
# (новые юниты, ключ AUTO_REBOOT_IN_ROTATION), и `--resume` на уже стоящей машине
# обязан их довыдать; шаг 1 с отметкой этого не сделал бы. Всё здесь идемпотентно.
шаг_12() { # права агента: диагностика, свои юниты, журналы, ufw, reboot по ключу, копия прав для гейта
  local step="шаг 12 — права агента и копия прав для гейта"; CURRENT_STEP="$step"
  заголовок "$step"
  local checks_ids own_units=()
  # Шаг 2 при --resume пропускается, а список предпосылок растёт с выпусками: недостающее ставится здесь.
  local packages; packages="$(prerequisites_missing_packages)"
  [[ -z "$packages" ]] || делай "$APT_UPDATE && apt_поставить $packages"
  checks_ids="$(package_check_ids)" \
    || стоп "$step" "нет годного списка службы потока проверок" "python3 -I '$HARNESS_SRC/scripts/lib/process_library.py' --package-only checks-ids"
  mapfile -t own_units < <(свои_юниты "$SCRIPT_DIR/USTANOVIT.sh" "$HARNESS_SRC" $checks_ids)
  (( ${#own_units[@]} )) || стоп "$step" "не собран список своих юнитов харнеса" "ls '$HARNESS_SRC/panel'"
  выдать_sudoers "$step" harness-agent-readonly "правила_чтения_sudoers '$AGENT_USER'"
  выдать_sudoers "$step" harness-agent-units "правила_юнитов_sudoers '$AGENT_USER' ${own_units[*]}"
  # Права панели растут с выпусками (новые кнопки — новые строки шаблона), а шаг 10 при --resume
  # пропускается по отметке: без этой строки обновление их не довезёт. Шаблон и подстановки — те же, что в шаге 10.
  выдать_sudoers "$step" harness-panel "sed -e 's|@PROJECT_DIR@|$PROJECT_DIR|g' -e 's|@AGENT_USER@|$AGENT_USER|g' '$HARNESS_SRC/panel/sudoers-paneli.in'"
  # Root-скрипты панели читают конфиг копией библиотеки из /usr/local/lib/harness: шаг 10 при --resume
  # пропускается по отметке, и без этой строки копия оставалась бы версией первой установки.
  корневые_копии_панели
  # Журнал читается группой, а не sudo. Группа adm не нужна: она открывает auth.log и syslog.
  # Шаг 1 уже выдал её до запуска агента; здесь — для машин, которых этот шаг не видел. Живой агент
  # получает группу только с новым запуском: сам его не перезапускаем (оборвали бы смену).
  if ! prerequisite_present группа-журнала; then
    делай "usermod -aG systemd-journal $AGENT_USER"
    MANUAL_LIST+=("агент получил группу systemd-journal, но живой процесс её не имеет до перезапуска — в удобный момент: sudo systemctl restart harness-agent")
  fi
  # Docker-сети не должны ходить на SSH хоста; нет ufw или docker — строка в сводку, не отказ.
  if (( DRY )); then
    скажи "  + закрыть_ssh_из_docker (ufw deny 22/tcp из фактических подсетей docker, если ufw активен)"
  else
    local ssh_rc=0
    закрыть_ssh_из_docker || ssh_rc=$?
    case $ssh_rc in
      0) DONE_LIST+=("22/tcp закрыт для подсетей docker-сетей (ufw)") ;;
      2) MANUAL_LIST+=("22/tcp из docker-сетей не закрыт: ufw не установлен или не включён. Когда включите ufw (сперва убедитесь, что правило для SSH есть, иначе потеряете доступ) — повторите: $RESUME_CMD; шаг 12 закроет порт") ;;
      3) MANUAL_LIST+=("22/tcp из docker-сетей не закрыт: docker не установлен или не отвечает (закрывать нечего). После установки docker и появления его сетей — повторите: $RESUME_CMD; шаг 12 закроет порт") ;;
      *) стоп "$step" "ufw не принял правило закрытия 22/tcp для подсетей docker" "ufw status numbered" ;;
    esac
  fi
  local rb_tmp=/tmp/harness-agent-reboot.sudoers
  (( DRY )) || rb_tmp="$(mktemp)"
  делай "правило_перезагрузки '$AGENT_USER' /etc/harness/harness.conf > '$rb_tmp'"
  if (( DRY )) || [[ -s "$rb_tmp" ]]; then
    проверка "$step" "sudoers на перезагрузку корректен до установки (visudo -cf)" \
      "visudo -cf '$rb_tmp'" "visudo -cf '$rb_tmp'; cat '$rb_tmp'"
    делай "install -o root -g root -m 0440 '$rb_tmp' /etc/sudoers.d/harness-agent-reboot"
    DONE_LIST+=("право на reboot (без аргументов) выдано: AUTO_REBOOT_IN_ROTATION=1")
  else
    # Ключ выключен (или снят): права на перезагрузку быть не должно.
    делай "rm -f /etc/sudoers.d/harness-agent-reboot"
  fi
  делай "rm -f '$rb_tmp'"
  # Копия лежит в каталоге root, а не в /etc/harness/agent (он агентский): запись root-ом
  # в чужой каталог идёт по симлинку, а подмену копии агентом гейт принял бы на веру.
  # install заменяет файл, а не пишет сквозь ссылку.
  local rights_tmp=/tmp/harness-sudo-rights.txt
  (( DRY )) || rights_tmp="$(mktemp)"
  делай "копия_прав_для_гейта /etc/sudoers.d > '$rights_tmp'"
  делай "install -o root -g root -m 0644 '$rights_tmp' /etc/harness/sudo-rights.txt"
  делай "rm -f '$rights_tmp'"
  проверка "$step" "копия прав для гейта принадлежит root и читается агентом" \
    "[ \"\$(stat -c %U /etc/harness/sudo-rights.txt)\" = root ] && sudo -u $AGENT_USER test -r /etc/harness/sudo-rights.txt" \
    "ls -l /etc/harness/sudo-rights.txt"
  # Тот же список каждый день судит осмотр машины: чего он хватится завтра, то названо уже в итоге.
  if (( ! DRY )); then
    local shortage level words
    shortage="$(prerequisites_missing все)"
    while IFS=$'\t' read -r level _ words _; do
      [[ "$level" != обязательное ]] || FAILED_LIST+=("$words")
    done <<<"$shortage"
  fi
}

шаг_14() { # режим харнеса — ПОСЛЕДНИМ: всё остальное уже стоит; кнопка владельца после установки сильнее ответа
  local step="шаг 14 — режим харнеса"; CURRENT_STEP="$step"
  заголовок "$step"
  # Читает harness.conf корня установки; запись ключа — только через harness-mode.py (одна правда).
  local current
  current="$(HARNESS_CONF="$HARNESS_ROOT/harness.conf" python3 -I "$HARNESS_SRC/scripts/lib/harness_modes.py" current 2>/dev/null || true)"
  if [[ -n "$current" ]]; then
    скажи "режим: $current — выбран после установки, не трогаю"
  elif [[ -n "$HARNESS_MODE" ]]; then
    делай "sudo -u $AGENT_USER python3 $PROJECT_DIR/scripts/harness-mode.py $HARNESS_MODE"
    DONE_LIST+=("режим харнеса: $HARNESS_MODE (harness-mode.py)")
  else
    скажи "режим: обычный"
  fi
}

# Повтор: перезапуск агента, назначенный прошлым прогоном, ждёт метку — ставим её до шагов.
if [[ -d "$STATE_DIR" ]] && id -u "$AGENT_USER" >/dev/null 2>&1; then идёт_установка; fi
pin_release_key_on_resume   # до шага 0 и до замены прав панели
pin_release_key   # до шага 0: он пишет путь ключа в паспорт
шаг_0
шаг_1
идёт_установка
шаг_1б
шаг_2
шаг_2б
шаг_2в
шаг_3
шаг_4
шаг_5
шаг_6
шаг_7а
шаг_7
шаг_8
шаг_9
шаг_9б
шаг_10
шаг_11
шаг_12
шаг_13
шаг_14
# Код выхода — итог, а не «дошли до конца»: упавший шаг не прячется за нулём. Список отказов
# живёт только в этом прогоне, поэтому при --resume прошлый отказ, который теперь прошёл, в него не попадает.
(( ${#FAILED_LIST[@]} == 0 )) && exit 0
exit 1
