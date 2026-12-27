#!/usr/bin/env bash
# Установка харнеса от обычного пользователя: без root и без sudo (К-1 и К-8 спеки
# установки без root). Слово владельца 10.12:
# «харнес должен ставиться и работать полностью без необходимости в рут».
#
# Зовёт USTANOVIT.sh, когда он запущен не от root, `sudo -n true` падает и пользователь не в группе
# sudo; иначе USTANOVIT.sh называет обе двери. Шаги — те же, что
# у USTANOVIT.sh (шаг_0…шаг_14); каждый либо сделан под $HOME, либо выключен строкой
# «без root: <что>». СТОП нет: шаг, которому нужен root, не роняет установку — человек без
# root не может его починить, и отказ значил бы «харнес не ставится» (К-8). Единственный
# отказ — нет нужной программы: без неё не работает ничего, и поставить её может только тот,
# у кого root.
#
# Пишет только под $HOME и в каталог проекта. Конфиг — в корне HARNESS_HOME (~/.harness):
# его читает scripts/lib/config.sh (konf_koren); демонам и юнитам корень передаётся
# переменной HARNESS_HOME — на машине, где /etc/harness есть, без неё они читали бы чужой.
#
# Окружение (все необязательны): PROJECT_NAME, PROJECT_DIR, HARNESS_HOME, TG_CHAT_ID,
# BOT_TOKEN (токен бота; не печатается), CC_VERSION, OWNER_TZ, HARNESS_SRC (каталог harness/
# пакета; по умолчанию — над этим скриптом).
# Проба: scripts/test_install_user.sh.
set -uo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
HARNESS_SRC="${HARNESS_SRC:-$(cd "$HERE/.." && pwd)}"
for arg in "$@"; do
  case "$arg" in
    --resume) ;;   # каждый шаг и так идемпотентен
    *) echo "неизвестный флаг: $arg (допустим --resume)" >&2; exit 2 ;;
  esac
done

DONE=(); OFF=(); FAILED=(); MANUAL=()
сделано()   { DONE+=("$1"); echo "  сделано: $1"; }
выключено() { OFF+=("$1"); echo "без root: $1"; }
не_вышло()  { FAILED+=("$1"); echo "  НЕ СДЕЛАНО: $1" >&2; }
шаг()       { echo; echo "== $1"; }

# ── полнота пакета ───────────────────────────────────────────────────────────
# shellcheck source=lib/layout_parts.sh
if ! source "$HERE/lib/layout_parts.sh" || ! layout_parts_load "$HARNESS_SRC"; then
  echo "ОТКАЗ: пакет неполный — часть раскладчика ${LAYOUT_PART_BROKEN:-$HERE/lib/layout_parts.sh} не прочиталась; доставьте пакет заново" >&2
  exit 1
fi

# ── живая ли это машина ─────────────────────────────────────────────────────
# Расписание, linger и tmux живут по пользователю, а не по HOME: из подставного дома установка меняла бы живое.
if ! refused="$(python3 -I "$HERE/lib/schedule_guard.py" --установка)"; then
  echo "ОТКАЗ: ${refused:-судья живых команд не ответил}" >&2
  exit 1
fi

# ── а) предусловия ───────────────────────────────────────────────────────────
# Что нужно без root — строки «все» общего списка harness/config/prerequisites.txt.
шаг "предусловия"
export PREREQUISITES_WHERE=своя
# shellcheck source=lib/prerequisites.sh
if ! source "$HERE/lib/prerequisites.sh" || ! missing="$(prerequisites_missing все)"; then
  echo "ОТКАЗ: нет судьи или списка предпосылок ($HERE/lib/prerequisites.sh, $HARNESS_SRC/config/prerequisites.txt) либо список негоден — пакет неполный" >&2
  exit 1
fi
if [[ -n "$missing" ]]; then
  echo "ОТКАЗ: нет нужного на машине:" >&2
  awk -F'\t' '{ print "  " $3 ($4 == "-" ? "" : " — пакет " $4) }' <<<"$missing" >&2
  echo "       Поставить может администратор машины; затем запустите установку снова." >&2
  exit 1
fi
сделано "предусловия на месте"

# ── значения установки ──────────────────────────────────────────────────────
export HARNESS_HOME="${HARNESS_HOME:-$HOME/.harness}"
INSTALL_CONF="$HARNESS_HOME/install.conf"
USER="${USER:-$(id -un)}"
# Повтор берёт прежние значения (новый прогон не разводит проект по двум каталогам); места
# журналов, состояния и секретов — умолчания загрузчика от корня HARNESS_HOME.
# shellcheck source=lib/config.sh
source "$HERE/lib/config.sh"
konf_zagruzit
PROJECT_NAME="${PROJECT_NAME:-harness}"
PROJECT_DIR="${PROJECT_DIR:-$HOME/$PROJECT_NAME}"
TG_TOKEN_FILE="${TG_TOKEN_FILE:-$SECRETS_DIR/tg_bot_token}"
TG_CHAT_ID="${TG_CHAT_ID:-}"
OWNER_TZ="${OWNER_TZ:-$(cat /etc/timezone 2>/dev/null || echo UTC)}"
CC_VERSION="${CC_VERSION:-}"
export PATH="$HOME/.local/bin:$PATH"

# ── б) Claude Code — родным установщиком в ~/.local ──────────────────────────
шаг "Claude Code в ~/.local (без npm -g)"
cc_now="$(claude --version 2>/dev/null | grep -o '[0-9][0-9.]*' | head -1 || true)"
if [[ -n "$cc_now" && ( -z "$CC_VERSION" || "$cc_now" == "$CC_VERSION" ) ]]; then
  сделано "Claude Code $cc_now уже стоит"
  CC_VERSION="$cc_now"
elif curl -fsSL https://claude.ai/install.sh | bash -s -- "${CC_VERSION:-latest}"; then
  cc_now="$(claude --version 2>/dev/null | grep -o '[0-9][0-9.]*' | head -1 || true)"
  if [[ -n "$cc_now" ]]; then
    CC_VERSION="$cc_now"
    сделано "Claude Code $cc_now в ~/.local/bin (версия зафиксирована в install.conf)"
  else
    не_вышло "Claude Code: установщик прошёл, а claude --version молчит — повторите установку"
  fi
else
  не_вышло "Claude Code: родной установщик упал — curl -fsSL https://claude.ai/install.sh | bash"
fi
MANUAL+=("вход в Claude Code по подписке — руками: tmux attach -t agent")

# ── в) конфиг и каталоги под $HOME ───────────────────────────────────────────
шаг "конфиг и каталоги в $HARNESS_HOME"
( umask 077; mkdir -p "$HARNESS_HOME" "$STATE_DIR" "$LOG_DIR" "$HEARTBEAT_DIR" "$SECRETS_DIR" )
chmod 700 "$HARNESS_HOME" "$STATE_DIR" "$LOG_DIR" "$SECRETS_DIR"
( umask 077; cat > "$INSTALL_CONF" <<EOF
# Паспорт установки без root (scripts/install-user.sh). Поля — как у USTANOVIT.sh, шаг 0.
PROJECT_NAME="$PROJECT_NAME"
PROJECT_DIR="$PROJECT_DIR"
PRODUCT_PATH=""
AGENT_USER="$(id -un)"
CC_VERSION="$CC_VERSION"
SECRETS_DIR="$SECRETS_DIR"
TG_TOKEN_FILE="$TG_TOKEN_FILE"
TG_CHAT_ID="$TG_CHAT_ID"
TG_GROUP_SPEAKERS=""
AUTONOMY="semi"
OWNER_TZ="$OWNER_TZ"
HARNESS_MODE=""
STATE_DIR="$STATE_DIR"
HEARTBEAT_DIR="$HEARTBEAT_DIR"
LOG_DIR="$LOG_DIR"
TG_CHANNEL_VARIANT="B"
EOF
)
[[ -f "$HARNESS_HOME/harness.conf" ]] || cp "$HARNESS_SRC/config/harness.conf" "$HARNESS_HOME/harness.conf"
сделано "install.conf и harness.conf в $HARNESS_HOME; журналы, состояние, секреты — каталоги 700"
выключено "часовой пояс сервера (timedatectl, /etc/localtime) — демоны живут по времени машины, пояс владельца: $OWNER_TZ"

# Пока этот процесс жив, фоновые процессы идут тихо (scripts/lib/install_mark.sh).
# shellcheck source=lib/install_mark.sh
source "$HERE/lib/install_mark.sh"
install_mark_set "$STATE_DIR" "$$" "$PROJECT_DIR" || не_вышло "метка «идёт установка» в $STATE_DIR — демоны могут написать владельцу раньше конца"

# ── г) раскладка харнеса в проект ────────────────────────────────────────────
шаг "раскладка харнеса в $PROJECT_DIR"
mkdir -p "$PROJECT_DIR"
# Раскладчик под не-root называет владельцу root-команды (sudo cp в /etc/harness, logrotate,
# self-seal). Здесь эти части выключены: строка уходит в «без root:», команда root — нет.
lay_out="$(HARNESS_HOME="$HARNESS_HOME" HARNESS_INSTALL_CONF="$INSTALL_CONF" \
  HARNESS_CONF="$HARNESS_HOME/harness.conf" bash "$HARNESS_SRC/razlozhit-harnes.sh" 2>&1)"
lay_rc=$?
while IFS= read -r line; do
  if [[ "$line" == *sudo\ * ]]; then
    выключено "раскладчик: ${line%%выполните*}"
  else
    printf '%s\n' "$line"
  fi
done <<<"$lay_out"
if (( lay_rc )); then
  не_вышло "раскладка (код $lay_rc): bash $HARNESS_SRC/razlozhit-harnes.sh"
else
  сделано "харнес разложен в $PROJECT_DIR"
fi

# ── д) секреты и канал Telegram ──────────────────────────────────────────────
шаг "секреты и канал Telegram"
if [[ -n "${BOT_TOKEN:-}" ]]; then
  ( umask 077; printf '%s' "$BOT_TOKEN" > "$TG_TOKEN_FILE" )
  chmod 600 "$TG_TOKEN_FILE"
fi
CHANNEL=0
if [[ -s "$TG_TOKEN_FILE" && -n "$TG_CHAT_ID" ]]; then
  CHANNEL=1
  сделано "токен бота в каталоге секретов (файл 600)"
  MANUAL+=("проверить канал: написать боту в Telegram и дождаться ответа")
else
  не_вышло "канал Telegram: нет токена (BOT_TOKEN) или TG_CHAT_ID — задайте их и повторите с --resume"
fi

# Окна «Trust this folder?» и «Bypass Permissions» по умолчанию отвечают «No, exit».
шаг "согласия Claude Code для $PROJECT_DIR"
if python3 -I "$HERE/lib/claude_consent.py" --дом "$HOME" --проект "$PROJECT_DIR"; then
  сделано "доверие каталогу проекта и режим Bypass Permissions — смена не встанет на окнах"
else
  не_вышло "согласия Claude Code: первая смена встанет на окне — ответьте в нём сами"
fi

# ── ж) автостарт: user-юнит при linger, иначе tmux и @reboot ──────────────────
шаг "автостарт агента"
REBOOT_LINES=()
USER_SYSTEMD=0
if systemctl --user show-environment >/dev/null 2>&1 && loginctl enable-linger "$USER" >/dev/null 2>&1; then
  USER_SYSTEMD=1
fi
user_unit() {  # $1 = имя, $2 = описание, $3 = команда, $4 = Type
  local dir="$HOME/.config/systemd/user"
  mkdir -p "$dir"
  cat > "$dir/$1.service" <<EOF
[Unit]
Description=$2

[Service]
Type=$4
Environment=HARNESS_HOME=$HARNESS_HOME
Environment=PATH=$HOME/.local/bin:/usr/local/bin:/usr/bin:/bin
Environment=DISABLE_AUTOUPDATER=1
ExecStart=$3
Restart=always
RestartSec=10
# Ядро убило одну проверку по памяти — смена и помощники живут дальше.
OOMPolicy=continue

[Install]
WantedBy=default.target
EOF
  systemctl --user daemon-reload && systemctl --user enable --now "$1.service" >/dev/null 2>&1
}
by_cron() {  # $1 = имя, $2 = команда, $3 = fg|bg: запуск сейчас и строка @reboot
  # start-agent.sh сам уходит в tmux и возвращается (Type=forking) — его ждём;
  # диспетчер живёт вечно — ему фон.
  REBOOT_LINES+=("@reboot $2 >>$LOG_DIR/$1.log 2>&1")
  if [[ "$3" == fg ]]; then
    HARNESS_HOME="$HARNESS_HOME" "$2" >>"$LOG_DIR/$1.log" 2>&1 < /dev/null
  else
    HARNESS_HOME="$HARNESS_HOME" setsid nohup "$2" >>"$LOG_DIR/$1.log" 2>&1 < /dev/null &
  fi
}
start_agent="$PROJECT_DIR/scripts/start-agent.sh"
if (( USER_SYSTEMD )); then
  if user_unit harness-agent "Harness agent tmux session" "$start_agent" forking; then
    сделано "user-юнит harness-agent (~/.config/systemd/user, linger включён)"
  else
    не_вышло "user-юнит harness-agent не поднялся: systemctl --user status harness-agent"
  fi
else
  выключено "user-юнит агента (нет systemd --user или linger не разрешён) — агент в tmux, автостарт строкой @reboot в crontab"
  if by_cron start-agent "$start_agent" fg; then
    сделано "агент поднят в tmux (scripts/start-agent.sh)"
  else
    не_вышло "агент не поднялся: $start_agent (журнал $LOG_DIR/start-agent.log)"
  fi
fi
if (( CHANNEL )); then
  dispatcher="$PROJECT_DIR/scripts/tg-dispatcher.sh"
  if (( USER_SYSTEMD )); then
    user_unit harness-dispatcher "Harness Telegram dispatcher" "$dispatcher" simple \
      && сделано "user-юнит harness-dispatcher" \
      || не_вышло "user-юнит harness-dispatcher не поднялся: systemctl --user status harness-dispatcher"
  else
    by_cron tg-dispatcher "$dispatcher" bg
    сделано "диспетчер Telegram поднят, автостарт строкой @reboot"
  fi
fi

# ── е) демоны — crontab пользователя ─────────────────────────────────────────
шаг "демоны: crontab пользователя"
MARK_BEGIN="# >>> harness (install-user.sh) — блок пишет установщик"
MARK_END="# <<< harness (install-user.sh)"
if cron_body="$(python3 -I "$HARNESS_SRC/scripts/lib/process_library.py" cron-lines \
      "$HARNESS_SRC/config/system-jobs.yaml" "$PROJECT_DIR" "$LOG_DIR")" && [[ -n "$cron_body" ]]; then
  # Блок между метками заменяется целиком: повтор не двоит строки, чужие строки целы.
  # HARNESS_HOME — последним блоком: строка окружения crontab действует на всё, что ниже.
  others="$(crontab -l 2>/dev/null | awk -v b="$MARK_BEGIN" -v e="$MARK_END" \
    '$0==b{skip=1;next} $0==e{skip=0;next} !skip')"
  if {
    [[ -n "$others" ]] && printf '%s\n' "$others"
    printf '%s\n' "$MARK_BEGIN" "HARNESS_HOME=$HARNESS_HOME" "$cron_body"
    (( ${#REBOOT_LINES[@]} )) && printf '%s\n' "${REBOOT_LINES[@]}"
    printf '%s\n' "$MARK_END"
  } | crontab -; then
    сделано "crontab пользователя: $(grep -c . <<<"$cron_body") строк демонов"
  else
    не_вышло "crontab не принял расписание (причина выше) — демоны не пойдут; после починки повторите с --resume"
  fi
else
  не_вышло "реестр системных заданий не дал строк crontab: $HARNESS_SRC/config/system-jobs.yaml"
fi
выключено "служба проверок (harness-checks.slice, systemd-юниты root) — её проверки не идут"

# ── з) то, что требует root ─────────────────────────────────────────────────
шаг "части, которым нужен root"
выключено "панель владельца (пользователь панели, служба, вход) — выключено"
выключено "docker (пакет и группа) — выключено"
выключено "ufw (межсетевой экран) — выключено"
выключено "swappiness (sysctl) — выключено"
выключено "sudoers (права агента и панели) — выключено"
выключено "reboot по ключу владельца — выключено"
выключено "logrotate в /etc/logrotate.d — выключено, журналы $LOG_DIR не ротируются"

# ── итог ────────────────────────────────────────────────────────────────────
echo
echo "ИТОГ установки без root (проект $PROJECT_DIR, конфиг $HARNESS_HOME)"
echo "Сделано:";   printf '  - %s\n' "${DONE[@]}"
echo "Выключено:"; printf 'без root: %s\n' "${OFF[@]}"
update_mode="$(sed -n 's/^UPDATE_MODE="\{0,1\}\([a-z]*\).*/\1/p' "$HARNESS_HOME/harness.conf" | tail -n 1)"
echo "Обновления харнеса: режим ${update_mode:-auto} (auto — ставит сам, ask — спрашивает в Telegram, manual — только сообщает). Сменить: HARNESS_HOME=$HARNESS_HOME python3 $PROJECT_DIR/scripts/write-key.py UPDATE_MODE ask"
(( ${#MANUAL[@]} )) && { echo "Осталось руками:"; printf '  - %s\n' "${MANUAL[@]}"; }
if (( ${#FAILED[@]} )); then
  echo "Не сделано:"; printf '  - %s\n' "${FAILED[@]}"
  exit 1
fi
exit 0
