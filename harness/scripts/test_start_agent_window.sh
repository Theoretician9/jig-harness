#!/usr/bin/env bash
# Проба: окно компакта агента берётся из CTX_WINDOW_TOKENS файла harness.conf (спека режимов §2а).
#
# Режим меняет CTX_WINDOW_TOKENS в harness.conf, а юнит harness-agent держит
# CLAUDE_CODE_AUTO_COMPACT_WINDOW=800000 литералом — смена режима до агента не доходила
# бы. Носитель — start-agent.sh: ключ задан — команда запуска идёт с префиксом
# `CLAUDE_CODE_AUTO_COMPACT_WINDOW=<n> `; ключа нет — без префикса (запасное — литерал юнита).
#
# Как видна команда: подменный tmux на PATH стенда (has-session → 1, send-keys пишет
# команду в файл); флага «напечатай команду» ради пробы нет. Запуск под `env -i` — окно
# обязано прийти из ФАЙЛА, а не из окружения сессии, где его выставил юнит.
# Дверь мутаций: START_AGENT_UNDER_TEST — копия start-agent.sh (рядом с ней — lib/).
set -u
here=$(cd "$(dirname "$0")/.." && pwd)
subject=${START_AGENT_UNDER_TEST:-$here/scripts/start-agent.sh}
[ -f "$subject" ] || { echo "FAIL: нет $subject — судить нечего"; exit 1; }
fail=0; total=0
ok()  { total=$((total + 1)); echo "ok:   $1"; }
bad() { total=$((total + 1)); echo "FAIL: $1"; fail=$((fail + 1)); }
t=$(mktemp -d "${TMPDIR:-/tmp}/harness-window-XXXXXX"); trap 'rm -rf "$t"' EXIT
PREFIX="CLAUDE_CODE_AUTO_COMPACT_WINDOW"

mkdir -p "$t/bin" "$t/etc" "$t/log" "$t/proj" "$t/home"
cat > "$t/bin/tmux" <<STUB
#!/usr/bin/env bash
printf '%s\n' "\$1" >> "$t/tmux-calls"
case "\$1" in
  has-session) exit 1 ;;
  display-message) echo 1 ;;
  send-keys)
    shift
    while [ \$# -gt 0 ]; do
      case "\$1" in -t) shift 2 ;; *) printf '%s' "\$1" > "$t/send-keys"; break ;; esac
    done ;;
esac
exit 0
STUB
chmod +x "$t/bin/tmux"
printf 'PROJECT_DIR="%s"\nLOG_DIR="%s"\nTMUX_SESSION="stend-agent"\n' "$t/proj" "$t/log" > "$t/etc/install.conf"

# $1 — строки harness.conf стенда; итог — sent (команда, введённая в панель) и launch_rc
launch() {
  printf '%s' "$1" > "$t/etc/harness.conf"
  rm -f "$t/send-keys" "$t/tmux-calls"
  env -i PATH="$t/bin:/usr/local/bin:/usr/bin:/bin" HOME="$t/home" HARNESS_HOME="$t/etc" \
    HARNESS_INSTALL_CONF="$t/etc/install.conf" HARNESS_CONF="$t/etc/harness.conf" KICK_CMD=true \
    bash "$subject" > "$t/out" 2>&1
  launch_rc=$?
  sent=$(cat "$t/send-keys" 2>/dev/null)
}

launch 'AGENT_DEAD_MIN=15
'; plain=$sent
[ "$launch_rc" = 0 ] && grep -qx has-session "$t/tmux-calls" 2>/dev/null && [ -n "$plain" ] \
  && ok "стенд: start-agent.sh спросил подменный tmux и ввёл команду в панель" \
  || { bad "стенд: подменный tmux не позван или команды нет (код $launch_rc): $(tail -2 "$t/out" | tr '\n' ' ')"; echo "итого случаев $total, неудач $fail"; exit 1; }
case "$plain" in
  *"$PREFIX"*) bad "без CTX_WINDOW_TOKENS команда несёт $PREFIX — запасное должно остаться литералом юнита: $plain" ;;
  *) ok "без CTX_WINDOW_TOKENS — команда без префикса окна" ;;
esac

launch 'AGENT_DEAD_MIN=15
CTX_WINDOW_TOKENS="200000"   # не-секрет: окно в токенах
'; windowed=$sent
[ "$windowed" = "$PREFIX=200000 $plain" ] \
  && ok "окно 200000 из CTX_WINDOW_TOKENS файла (окружение пусто, env -i) — команда = префикс окна + прежняя команда" \
  || bad "окно 200000 из CTX_WINDOW_TOKENS файла — ждали «префикс окна 200000 + прежняя команда», ввод: ${windowed:-нет ввода}"

echo "итого случаев $total, неудач $fail"
[ "$fail" = 0 ]
