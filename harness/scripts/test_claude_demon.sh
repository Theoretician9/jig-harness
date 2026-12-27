#!/usr/bin/env bash
# Пробы обёртки вызова модели демонами: отказ по лимиту обязан быть ВИДЕН.
#
# СЛУЧАЙ 13.09.2026. Три демона получили от claude «You've hit your weekly
# limit · resets Sep 16, 6pm» и отчитались обычной неудачей: devmap-selfheal
# «починка НЕ удалась (код 1) — попробую в следующий раз», ton-watch «агент
# тона вернул 1 — повторим завтра», check-builder «агент строителя вернул
# 1». Карта не чинилась двое суток, и никто не сказал ни слова: сторож
# limit-watch судит по отказам 429 в журнале СМЕНЫ, а headless-прогон демона в
# этот журнал не пишет вовсе.
#
# Проба создаёт своё условие: подставная команда `claude` в PATH печатает то,
# что печатает настоящая, и возвращает тот же код. Сети здесь нет.
#
#   bash scripts/test_claude_demon.sh
# Код возврата: 0 — все пути прошли, 1 — есть упавший.
set -uo pipefail
export LC_ALL=C.UTF-8

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
OBERTKA="$HERE/claude-demon.sh"
# Обёртка берёт носитель и судью из PROJECT_DIR (окружение старше паспорта):
# проба судит своё дерево, а не дерево паспорта.
export PROJECT_DIR="$(dirname "$HERE")"
source "$HERE/lib/selftest_cases.sh"

STAND="$(mktemp -d)"
trap 'rm -rf "$STAND"' EXIT
mkdir -p "$STAND/bin" "$STAND/log" "$STAND/heartbeat"

# Подставной канал: вместо отправки владельцу — строка в файл. Так видно, что
# сказано и СКОЛЬКО раз.
cat > "$STAND/bin/tg_send.sh" <<'SEND'
#!/usr/bin/env bash
printf '%s\n' "$*" >> "$TG_VYHOD"
SEND
chmod +x "$STAND/bin/tg_send.sh"

# Подставная модель: что печатает, задаётся файлом сценария.
cat > "$STAND/bin/claude" <<'CLAUDE'
#!/usr/bin/env bash
cat "$CLAUDE_SCENARIJ"
exit "${CLAUDE_KOD:-0}"
CLAUDE
chmod +x "$STAND/bin/claude"

export PATH="$STAND/bin:$PATH"
export LOG_DIR="$STAND/log" HEARTBEAT_DIR="$STAND/heartbeat"
export TG_SEND="$STAND/bin/tg_send.sh" TG_VYHOD="$STAND/сказано.txt"
: > "$TG_VYHOD"

# Аккаунты — свои. При отказе по лимиту обёртка зовёт дверь автоперехода
# account-switch.py --авто, если в каталоге аккаунтов лежит profiles.json; без
# строки ниже каталог — боевой ($STATE_DIR/account паспорта), и 18.11.2026 19:49
# прогон ворот записал в боевой state.json ложный лимит и начал переход.
# Дверь — HARNESS_ACCOUNT_DIR (её читают и обёртка, и accounts.py); STATE_DIR —
# чтобы и прочее под корнем состояния было своим.
export HARNESS_ACCOUNT_DIR="$STAND/account" STATE_DIR="$STAND/state"
mkdir -p "$HARNESS_ACCOUNT_DIR" "$STATE_DIR"

# Сторож стенда: каталог аккаунтов судится тем же разбором конфига, что у
# обёртки. Вне стенда — дальше не играть: любой случай лимита дошёл бы до боевой двери.
echo "── стенд: каталог аккаунтов обёртки — свой ──"
AKK_DVOR="$(bash -c 'source "$1/lib/config.sh"; konf_zagruzit; printf %s "${HARNESS_ACCOUNT_DIR:-$(agent_state_path account)}"' _ "$HERE")"
AKK_SVOJ="$(case "$AKK_DVOR" in "$STAND"/*) echo да ;; *) echo нет ;; esac)"
case_check "каталог аккаунтов обёртки лежит в стенде" да "$AKK_SVOJ"
[ "$AKK_SVOJ" = да ] || { echo "СТЕНД: обёртка дошла бы до боевых аккаунтов — дальше не играю" >&2; exit 1; }

# Модель обёртка зовёт через носитель claude-run.sh --класс демон
# (§4.4). Носитель настоящий; его сборщик и писатель
# сигналов — подставные двери: проба не собирает живую личность и не шлёт
# владельцу сигнал об отсутствии эталона. SBORKA_KOD≠0 — сборка не удалась.
cat > "$STAND/bin/self-prompt.py" <<'SBORKA'
import os, sys
a = sys.argv[1:]
with open(os.environ["SBORKA_SLED"], "a", encoding="utf-8") as fh:
    fh.write(a[a.index("--класс") + 1] + "\n")
if os.environ.get("SBORKA_KOD", "0") != "0":
    sys.exit(int(os.environ["SBORKA_KOD"]))
out = a[a.index("--в") + 1]
os.makedirs(os.path.dirname(out), exist_ok=True)
with open(out, "w", encoding="utf-8") as fh:
    fh.write("Метка сборки: проба-демон-a1b2c3\nличность\n")
SBORKA
cat > "$STAND/bin/alert-task.py" <<'SIGNAL'
import os, sys
with open(os.environ["SIGNALY"], "a", encoding="utf-8") as fh:
    fh.write(" ".join(sys.argv[1:]) + "\n")
SIGNAL
export SELF_PROMPT_PY="$STAND/bin/self-prompt.py" HARNESS_ALERT_TASK="$STAND/bin/alert-task.py"
export SBORKA_SLED="$STAND/сборка.txt" SIGNALY="$STAND/сигналы.txt"
: > "$SBORKA_SLED"

echo "── БОЛЬНОЙ СЛУЧАЙ: недельный лимит ──"
printf "You've hit your weekly limit · resets Sep 16, 6pm (Asia/Qostanay)\n" > "$STAND/лимит.txt"
export CLAUDE_SCENARIJ="$STAND/лимит.txt" CLAUDE_KOD=1
VYVOD=$(bash "$OBERTKA" проба-демон -p "задание" 2>&1); KOD=$?
case_check "отказ по лимиту — свой код 77, а не общий 1" 77 "$KOD"
case_check "владельцу сказано один раз" 1 "$(grep -c . "$TG_VYHOD")"
case_check "в сообщении названа дата сброса" "да" "$(grep -q 'Sep 16' "$TG_VYHOD" && echo да || echo нет)"
# Пояс — часть времени: без него «6pm» читается неверно. Живой прогон
# 13.09.2026 показал обрезку по скобке: «resets Sep 16, 6pm (Asia/Qostanay».
case_check "пояс из скобок не потерян" "да" "$(grep -q 'Asia/Qostanay)' "$TG_VYHOD" && echo да || echo нет)"
case_check "в сообщении назван демон" "да" "$(grep -q 'проба-демон' "$TG_VYHOD" && echo да || echo нет)"
# В стенде profiles.json нет: дверь, званная здесь, — дверь чужого каталога аккаунтов.
case_check "лимит на стенде: дверь автоперехода не звана" 0 \
     "$(grep -c 'дверь автоперехода ответила' "$LOG_DIR/claude-demon.log")"

# Отказ каталога состояния агента (открыт группе панели) читался как «профилей нет»: переход молча
# не звался, причина оставалась в stderr демона. Свой LOG_DIR: счёт повторов соседних случаев не тронут.
echo "── лимит при отказанном каталоге состояния: причина в журнале ──"
OTKAZ_KOREN="$STAND/koren"; OTKAZ_LOG="$STAND/log-otkaz"
mkdir -p "$OTKAZ_KOREN/panel-state/agent-state/account" "$OTKAZ_LOG"
printf '{"профили": [{"имя": "alpha"}, {"имя": "beta"}]}\n' > "$OTKAZ_KOREN/panel-state/agent-state/account/profiles.json"
chmod 770 "$OTKAZ_KOREN/panel-state/agent-state"; chmod 555 "$OTKAZ_KOREN"
env -u HARNESS_ACCOUNT_DIR STATE_DIR="$OTKAZ_KOREN" PANEL_STATE_DIR="$OTKAZ_KOREN/panel-state" LOG_DIR="$OTKAZ_LOG" \
    TG_VYHOD="$STAND/сказано-отказ.txt" bash "$OBERTKA" проба-демон -p "задание" >/dev/null 2>&1; KOD=$?
chmod 755 "$OTKAZ_KOREN"
case_check "отказ каталога: код лимита прежний, дверь не звана" "77 0" \
     "$KOD $(grep -c 'дверь автоперехода ответила' "$OTKAZ_LOG/claude-demon.log")"
case_check "отказ каталога: журнал обёртки называет путь" да \
     "$(grep -qF "автоперехода нет: каталог состояния агента $OTKAZ_KOREN/panel-state/agent-state не агента" "$OTKAZ_LOG/claude-demon.log" && echo да || echo нет)"

echo "── тот же лимит второй раз: владельцу НЕ повторяем ──"
bash "$OBERTKA" проба-демон -p "задание" >/dev/null 2>&1
case_check "второе сообщение не ушло" 1 "$(grep -c . "$TG_VYHOD")"
case_check "второй демон тоже молчит" 1 "$(bash "$OBERTKA" другой-демон -p "z" >/dev/null 2>&1; grep -c . "$TG_VYHOD")"

echo "── здоровый вызов: вывод отдан как есть, кода 77 нет ──"
printf 'ответ модели\n' > "$STAND/ответ.txt"
export CLAUDE_SCENARIJ="$STAND/ответ.txt" CLAUDE_KOD=0
VYVOD=$(bash "$OBERTKA" проба-демон -p "задание" 2>/dev/null); KOD=$?
case_check "здоровый вызов: код 0" 0 "$KOD"
case_check "здоровый вызов: вывод модели отдан вызывающему" "ответ модели" "$VYVOD"
case_check "о снятии лимита сказано" "да" "$(grep -q 'снят\|сброс\|работают' "$TG_VYHOD" && echo да || echo нет)"

echo "── обычная неудача моделью: НЕ выдаётся за лимит ──"
printf 'что-то пошло не так\n' > "$STAND/беда.txt"
export CLAUDE_SCENARIJ="$STAND/беда.txt" CLAUDE_KOD=1
: > "$TG_VYHOD"
rm -f "$LOG_DIR/отказ-демонов.состояние" "$LOG_DIR/отказ-демонов.сказано"
VYVOD=$(bash "$OBERTKA" проба-демон -p "задание" 2>&1); KOD=$?
case_check "обычный отказ отдаёт код модели" 1 "$KOD"
case_check "о ПЕРВОМ обычном отказе владельцу не пишем" 0 "$(grep -c . "$TG_VYHOD")"

# БОЛЬНОЙ СЛУЧАЙ 15–21.09.2026: отказ «organization has disabled Claude
# subscription access» слова лимита не содержит, и шесть суток демоны молчали
# о нём в свой лог. Признак — не словарь текстов, а ПОВТОР.
echo "── БОЛЬНОЙ СЛУЧАЙ 15.09: отказ доступа повторяется ──"
printf 'Your organization has disabled Claude subscription access for Claude Code\n' \
    > "$STAND/доступ.txt"
export CLAUDE_SCENARIJ="$STAND/доступ.txt" CLAUDE_KOD=1
: > "$TG_VYHOD"
rm -f "$LOG_DIR/отказ-демонов.состояние" "$LOG_DIR/отказ-демонов.сказано"
bash "$OBERTKA" devmap-selfheal -p "z" >/dev/null 2>&1
case_check "первый отказ доступа: владельцу молчим" 0 "$(grep -c . "$TG_VYHOD")"
bash "$OBERTKA" ton-watch -p "z" >/dev/null 2>&1
case_check "тот же отказ у СОСЕДНЕГО демона — владельцу сказано" 1 "$(grep -c . "$TG_VYHOD")"
case_check "в сообщении названа причина отказа" "да" \
     "$(grep -q 'disabled Claude subscription access' "$TG_VYHOD" && echo да || echo нет)"
case_check "в сообщении назван демон" "да" "$(grep -q 'ton-watch' "$TG_VYHOD" && echo да || echo нет)"
bash "$OBERTKA" check-builder -p "z" >/dev/null 2>&1
case_check "третий тот же отказ — второго сообщения нет" 1 "$(grep -c . "$TG_VYHOD")"

echo "── другой отказ сбрасывает счёт: он не тот же самый ──"
export CLAUDE_SCENARIJ="$STAND/беда.txt" CLAUDE_KOD=1
bash "$OBERTKA" проба-демон -p "z" >/dev/null 2>&1
case_check "новый текст отказа — сообщения не добавил" 1 "$(grep -c . "$TG_VYHOD")"
case_check "подпись в состоянии сменилась" "да" \
     "$(grep -q 'что-то пошло не так' "$LOG_DIR/отказ-демонов.состояние" && echo да || echo нет)"

echo "── отказ прекратился: сказать об этом ОДИН раз ──"
export CLAUDE_SCENARIJ="$STAND/доступ.txt" CLAUDE_KOD=1
bash "$OBERTKA" проба-демон -p "z" >/dev/null 2>&1   # первый
bash "$OBERTKA" проба-демон -p "z" >/dev/null 2>&1   # повтор — сказано
SKAZANO_DO=$(grep -c . "$TG_VYHOD")
export CLAUDE_SCENARIJ="$STAND/ответ.txt" CLAUDE_KOD=0
bash "$OBERTKA" проба-демон -p "z" >/dev/null 2>&1
case_check "о прекращении сказано" "$((SKAZANO_DO + 1))" "$(grep -c . "$TG_VYHOD")"
case_check "сказано именно «прошло»" "да" "$(grep -q 'Прошло' "$TG_VYHOD" && echo да || echo нет)"
bash "$OBERTKA" проба-демон -p "z" >/dev/null 2>&1
case_check "второй здоровый вызов молчит" "$((SKAZANO_DO + 1))" "$(grep -c . "$TG_VYHOD")"

# Здоровый вызов после нашей возни обязан оставить стенд чистым для проб ниже.
export CLAUDE_SCENARIJ="$STAND/ответ.txt" CLAUDE_KOD=0
: > "$TG_VYHOD"

echo "── запрет из CLAUDE.md держится обёрткой ──"
export CLAUDE_SCENARIJ="$STAND/ответ.txt" CLAUDE_KOD=0
SLED="$STAND/аргументы.txt"
cat > "$STAND/bin/claude" <<'CLAUDE2'
#!/usr/bin/env bash
printf '%s\n' "$*" > "$SLED_ARG"
cat "$CLAUDE_SCENARIJ"
exit "${CLAUDE_KOD:-0}"
CLAUDE2
chmod +x "$STAND/bin/claude"
SLED_ARG="$SLED" bash "$OBERTKA" проба-демон -p "задание" >/dev/null 2>&1
case_check "--strict-mcp-config добавлен всегда (иначе обрывается канал владельца)" \
     "да" "$(grep -q -- '--strict-mcp-config' "$SLED" && echo да || echo нет)"

echo "── запись состояния идёт ПОД ЛОКОМ ──"
# Прямое доказательство вместо гонки «на удачу»: проба САМА держит тот же лок
# и смотрит, ждёт ли демон. Сценарий «три демона разом» оказался зелёным и без
# лока — разброс запуска (20 мс) больше окна между проверкой и записью, и
# такая проба доказывала очередь, а не замок.
export CLAUDE_SCENARIJ="$STAND/лимит.txt" CLAUDE_KOD=1
rm -f "$LOG_DIR/лимит-демонов.состояние"
: > "$TG_VYHOD"
mkdir -p "$LOG_DIR/locks"
exec 7>>"$LOG_DIR/locks/лимит-демонов.lock"
flock 7                                   # лок у пробы
bash "$OBERTKA" под-локом -p "задание" >/dev/null 2>&1 &
DEMON_PID=$!
sleep 1
case_check "пока лок держит проба — демон не пишет владельцу" 0 "$(grep -c . "$TG_VYHOD")"
flock -u 7                                # отпускаем
wait "$DEMON_PID" || true
case_check "лок отпущен — сообщение ушло" 1 "$(grep -c . "$TG_VYHOD")"
exec 7>&-

echo "── второй демон в том же периоде молчит ──"
case_check "второй демон сообщения не добавил" 1 \
     "$(bash "$OBERTKA" второй-в-периоде -p "z" >/dev/null 2>&1; grep -c . "$TG_VYHOD")"

# БОЛЬНОЙ СЛУЧАЙ 23–26.09.2026: владелец стоял на паузе трое суток, а в канал
# ему шло «Лимит подписки…». Через эту обёртку модель зовут ВСЕ демоны, и слова
# «пауза» в ней не было вовсе. Стенд паузы — СВОЙ каталог состояния: боевой
# файл паузы проба трогать не смеет ([[the-probe-played-on-production]]).
echo "── БОЛЬНОЙ СЛУЧАЙ 26.09: на паузе модель не зовём и владельцу не пишем ──"
export HARNESS_PANEL_STATE="$STAND/panel-state"
mkdir -p "$HARNESS_PANEL_STATE"
export CLAUDE_SCENARIJ="$STAND/лимит.txt" CLAUDE_KOD=1
rm -f "$LOG_DIR/лимит-демонов.состояние" "$LOG_DIR/отказ-демонов.состояние" \
      "$LOG_DIR/отказ-демонов.сказано"
: > "$TG_VYHOD"
: > "$STAND/зов-модели.txt"
# Подставная модель отмечает КАЖДЫЙ свой запуск: «не писал владельцу» ещё не
# значит «не звал модель» — платим-то за зов.
cat > "$STAND/bin/claude" <<'CLAUDE2'
#!/usr/bin/env bash
printf 'зван\n' >> "$STAND_ZOV"
cat "$CLAUDE_SCENARIJ"
exit "${CLAUDE_KOD:-0}"
CLAUDE2
chmod +x "$STAND/bin/claude"
export STAND_ZOV="$STAND/зов-модели.txt"

printf '{"когда": %s, "почему": "проба", "кто": "владелец"}\n' "$(date +%s)" \
    > "$HARNESS_PANEL_STATE/пауза.json"
bash "$OBERTKA" на-паузе -p "задание" >/dev/null 2>&1; KOD=$?
case_check "на паузе обёртка отдаёт свой код 78, а не код модели" 78 "$KOD"
case_check "на паузе владельцу НЕ написано" 0 "$(grep -c . "$TG_VYHOD")"
case_check "на паузе модель НЕ звана" 0 "$(grep -c . "$STAND_ZOV")"

rm -f "$HARNESS_PANEL_STATE/пауза.json"
bash "$OBERTKA" без-паузы -p "задание" >/dev/null 2>&1; KOD=$?
case_check "пауза снята — модель зовётся снова" 1 "$(grep -c . "$STAND_ZOV")"
case_check "пауза снята — лимит снова доходит до владельца" 1 "$(grep -c . "$TG_VYHOD")"
case_check "пауза снята — код лимита прежний" 77 "$KOD"

echo "── носитель: обёртка зовёт claude-run.sh --класс демон ──"
cat > "$STAND/bin/claude" <<'CLAUDE3'
#!/usr/bin/env bash
printf 'зван\n' >> "$STAND_ZOV"
printf '%s\n' "$@" > "$SLED_ARG"
printf '%s\n' "${HARNESS_DEMON-<нет>}" > "$SLED_ENV"
# Файл настроек живёт столько же, сколько вызов: содержимое и права снимаются здесь.
while [ $# -gt 0 ]; do
    if [ "$1" = --settings ]; then
        printf '%s\n%s\n' "$2" "$(stat -c %a "$2" 2>/dev/null || echo нет)" > "$SLED_NASTROJKI.put"
        cat "$2" > "$SLED_NASTROJKI" 2>/dev/null
    fi
    shift
done
cat "$CLAUDE_SCENARIJ"
exit "${CLAUDE_KOD:-0}"
CLAUDE3
chmod +x "$STAND/bin/claude"
export SLED_ARG="$STAND/аргументы.txt" SLED_ENV="$STAND/окружение.txt" SLED_NASTROJKI="$STAND/настройки.json"
: > "$SLED_NASTROJKI"; : > "$SLED_NASTROJKI.put"
export CLAUDE_SCENARIJ="$STAND/ответ.txt" CLAUDE_KOD=0
rm -f "$LOG_DIR/лимит-демонов.состояние" "$LOG_DIR/отказ-демонов.состояние" "$LOG_DIR/отказ-демонов.сказано"
: > "$SBORKA_SLED"; : > "$SLED_ARG"
env -u HARNESS_DEMON bash "$OBERTKA" проба-носителя -p "задание" >/dev/null 2>&1; KOD=$?
case_check "через носитель: код модели 0 отдан" 0 "$KOD"
case_check "носитель собрал личность класса «демон»" "демон" "$(tr '\n' ' ' < "$SBORKA_SLED" | sed 's/ $//')"
case_check "модель получила файл личности (--append-system-prompt-file)" "да" \
     "$(grep -qx -- '--append-system-prompt-file' "$SLED_ARG" && echo да || echo нет)"

# Агент демона работает из пустого каталога, .claude/settings.json проекта у него не
# грузится: сторож записи память/ORDERS.md держится только этими двумя звеньями
# обёртки (hr.orders-weed-legal-and-guarded). Без них демон снова перепишет файл.
case_check "модели передан --settings со сторожем ORDERS.md на Write/Edit/Bash, путь — живой файл" "да" \
     "$(python3 - "$SLED_NASTROJKI" <<'PY'
import json, os, sys
settings = json.loads(open(sys.argv[1], encoding="utf-8").read() or "{}")
ok = False
for entry in settings.get("hooks", {}).get("PreToolUse", []):
    tools = set(entry.get("matcher", "").split("|"))
    for h in entry.get("hooks", []):
        path = h.get("command", "").split()[-1]
        if (path.endswith("/scripts/hooks/orders_write_guard.py") and os.path.isfile(path)
                and {"Write", "Edit", "Bash"} <= tools):
            ok = True
print("да" if ok else "нет")
PY
)"
case_check "модель видит HARNESS_DEMON = имя демона (по нему сторож узнаёт демона)" "проба-носителя" \
     "$(cat "$SLED_ENV")"

# Read агента демона не ограничен путём, а прочитанное целиком ложится в журнал потока.
# Запрет ставит обёртка — одна на все фоновые вызовы; список путей — demon-read-deny.yaml.
echo "── секреты: запрет чтения у каждого фонового вызова, журнал потока закрыт ──"
SEKRETY="$STAND/sekrety"; mkdir -p "$SEKRETY"
POTOK="$LOG_DIR/demon-stream"
rights_of() { stat -c %a "$1" 2>/dev/null || echo нет; }
rules_of() {  # правила запрета и сторож чтения из --settings последнего вызова
    python3 - "$SLED_NASTROJKI" "$SEKRETY" <<'PY'
import json, os, sys
settings = json.loads(open(sys.argv[1], encoding="utf-8").read() or "{}")
deny = settings.get("permissions", {}).get("deny", [])
guard = any(h["command"].endswith("/scripts/hooks/demon_read_guard.py") and os.path.isfile(h["command"].split()[-1])
            and {"Read", "Grep", "Glob", "Bash"} <= set(e.get("matcher", "").split("|"))
            for e in settings.get("hooks", {}).get("PreToolUse", []) for h in e["hooks"])
print("правило" if f"Read(/{sys.argv[2]}/**)" in deny else "нет-правила", "сторож" if guard else "нет-сторожа")
PY
}
: > "$POTOK/секреты-старый.jsonl"; chmod 644 "$POTOK/секреты-старый.jsonl"
for imya in секреты-новый секреты-старый; do
    : > "$SLED_ARG"; : > "$SLED_NASTROJKI"; : > "$SLED_NASTROJKI.put"
    (umask 022; SECRETS_DIR="$SEKRETY" bash "$OBERTKA" "$imya" -p "задание" >/dev/null 2>&1)
    case_check "$imya: модели переданы правило запрета и сторож чтения" "правило сторож" "$(rules_of)"
    # Доводы процесса видит любой пользователь машины: путей секретов в них быть не должно.
    case_check "$imya: доводы модели записаны, пути секретов в них нет" "да 0" \
         "$(grep -qx -- '--settings' "$SLED_ARG" && echo да || echo нет) $(grep -cF "$SEKRETY" "$SLED_ARG")"
    case_check "$imya: файл настроек 0600 и после вызова убран" "600 убран" \
         "$(sed -n 2p "$SLED_NASTROJKI.put") $([ -e "$(sed -n 1p "$SLED_NASTROJKI.put")" ] && echo остался || echo убран)"
    case_check "$imya: журнал потока 0640" 640 "$(rights_of "$POTOK/$imya.jsonl")"
done
# Урезка по потолку пишет файл заново: права не должны вернуться к umask.
head -c 5000 /dev/zero | tr '\0' 'x' > "$POTOK/секреты-старый.jsonl"; echo >> "$POTOK/секреты-старый.jsonl"
(umask 022; DEMON_STREAM_MAX_KB=1 bash "$OBERTKA" секреты-старый -p "задание" >/dev/null 2>&1)
case_check "журнал потока после урезки 0640" "640 урезан" \
     "$(rights_of "$POTOK/секреты-старый.jsonl") $([ "$(stat -c %s "$POTOK/секреты-старый.jsonl")" -lt 5000 ] && echo урезан || echo цел)"
# Ответ модели вызывающий кладёт в свой журнал перенаправлением, файл создан его umask.
# Журналы — разбором вызовов обёртки: «> "<журнал>" … 2>&1» в первой строке с 2>&1 после вызова.
# Вызов без такой строки (ответ в переменную) журнала не пишет.
ZHURNALY="$(python3 - "$HERE/.." <<'PY'
import pathlib, re, sys
root = pathlib.Path(sys.argv[1])
for f in sorted([*root.glob("harness/demons/*.sh"), *root.glob("scripts/*.sh")]):
    if f.name.startswith("test_"):
        continue
    lines = f.read_text(encoding="utf-8").splitlines()
    for i, line in enumerate(lines):
        if not re.search(r'claude-demon\.sh}?"? [\w-]+ -p\b', line) or line.lstrip().startswith("#"):
            continue
        end = next((tail for tail in lines[i:i + 120] if "2>&1" in tail), "")
        m = re.search(r'\s>>?\s*"([^"]+)"[^>]*2>&1', end)
        if m:
            print(f"{f.name}:{m.group(1)}")
PY
)"
case_check "журналы ответа фоновой модели найдены разбором вызовов" да "$([ -n "$ZHURNALY" ] && echo да || echo нет)"
OTVETY="$STAND/otvety"; mkdir -p "$OTVETY"
while IFS= read -r zh; do
    f="$OTVETY/$(printf '%s' "$zh" | tr -c 'A-Za-z0-9._-' '_')"
    : > "$f.staryj"; chmod 644 "$f.staryj"
    (umask 022; bash "$OBERTKA" otvet -p "задание" >>"$f.staryj" 2>&1)
    (umask 022; bash "$OBERTKA" otvet -p "задание" >"$f.novyj" 2>&1)
    case_check "журнал ответа $zh: прежний и новый файл 0640" "640 640" "$(rights_of "$f.staryj") $(rights_of "$f.novyj")"
done <<< "$ZHURNALY"
# Узкие права обёртка не расширяет: временный файл ответа (mktemp, 0600) остаётся 0600.
f="$(mktemp -p "$OTVETY")"; bash "$OBERTKA" otvet -p "задание" >"$f" 2>&1
case_check "файл ответа 0600 не расширен" 600 "$(rights_of "$f")"
# Список запрета не собрался — модель не звана: без него она читала бы всё.
: > "$STAND_ZOV"
DEMON_READ_GUARD="$STAND/нет-сторожа.py" bash "$OBERTKA" без-запрета -p "задание" >/dev/null 2>&1; KOD=$?
case_check "запрет не собран: модель не звана, код 1" "0 1" "$(grep -c . "$STAND_ZOV") $KOD"

# Приёмка передачи сторожем сессий: замер, которому хватает чтения. Из каталога проекта
# агент взял бы права проекта (bypassPermissions), поэтому каталог — пустой.
echo "── приёмка передачи: наименьшие права ──"
cat > "$STAND/bin/zov-demona.sh" <<'ZOV'
#!/usr/bin/env bash
{ pwd -P; ls -A | wc -l; printf '%s\n' "$@"; } > "$SLED_ARG"
echo "задача и шаг"
ZOV
: > "$SLED_ARG"
PRIEMKA="$(sed -n '/^приёмка_передачи() {/,/^}/p' "$HERE/lib/warden_successor.sh")"
CLAUDE_DEMON_SH="$STAND/bin/zov-demona.sh" bash -c '
    model_dlya() { echo haiku; }; jlog() { :; }; say() { :; }; tg_send() { :; }
    eval "$1"; приёмка_передачи s1' _ "$PRIEMKA"; KOD=$?
case_check "приёмка: принята, каталог вызова пуст и не проект" "0 0 чужой" \
     "$KOD $(sed -n 2p "$SLED_ARG") $(case "$(head -1 "$SLED_ARG")/" in "$(readlink -f "$PROJECT_DIR")"/*) echo проект ;; *) echo чужой ;; esac)"
case_check "приёмка: режим прав manual" manual "$(grep -A1 -x -- '--permission-mode' "$SLED_ARG" | tail -1)"
case_check "приёмка: разрешено только чтение" "Read,Grep,Glob" "$(grep -A1 -x -- '--allowedTools' "$SLED_ARG" | tail -1)"
case_check "приёмка: временный каталог убран" нет "$([ -d "$(head -1 "$SLED_ARG")" ] && echo есть || echo нет)"
case_check "приёмка: путь передачи в поручении абсолютный" да \
     "$(grep -qF "$PROJECT_DIR/docs/handover" "$SLED_ARG" && echo да || echo нет)"

# БОЛЬНОЙ СЛУЧАЙ Н-2 контракта: на коде 79 stdout
# пуст, и судья лимита уходит в «поток оборван» — владелец получил бы
# «Демоны не получают ответ модели» поверх сигнала носителя, а счёт
# повторяющихся отказов испортился бы. Ветка 79 обязана стоять ДО судьи.
echo "── БОЛЬНОЙ СЛУЧАЙ Н-2: носитель вернул 79 — личность не собрана ──"
rm -f "$LOG_DIR/лимит-демонов.состояние" "$LOG_DIR/отказ-демонов.состояние" "$LOG_DIR/отказ-демонов.сказано"
: > "$TG_VYHOD"; : > "$STAND_ZOV"; : > "$SBORKA_SLED"; : > "$LOG_DIR/claude-demon.log"
# Дважды подряд: второй одинаковый отказ — ровно то, на что обёртка пишет владельцу.
SBORKA_KOD=1 bash "$OBERTKA" без-личности -p "задание" >/dev/null 2>&1; KOD1=$?
SBORKA_KOD=1 bash "$OBERTKA" без-личности -p "задание" >/dev/null 2>&1; KOD=$?
case_check "79: сборка спрошена оба раза" 2 "$(grep -c . "$SBORKA_SLED")"
case_check "79: код отдан как есть, не 77/78/1 (оба вызова)" "79 79" "$KOD1 $KOD"
case_check "79: модель не звана" 0 "$(grep -c . "$STAND_ZOV")"
case_check "79: владельцу от обёртки ни слова (сигналит носитель)" 0 "$(grep -c . "$TG_VYHOD")"
case_check "79: в журнале обёртки «личность не собрана»" "да" \
     "$(grep -q 'личность не собрана' "$LOG_DIR/claude-demon.log" && echo да || echo нет)"
# Причина отказа носителя — в журнале обёртки, а не только в его stderr:
# без неё «носитель вернул 79» не разобрать, какой шаг сборки отказал.
case_check "79: в журнале обёртки причина носителя («сборщик вернул 1»)" "да" \
     "$(grep -q 'сборщик вернул 1' "$LOG_DIR/claude-demon.log" && echo да || echo нет)"
case_check "79: судья лимита не звался (нет «поток CLI оборван»)" "нет" \
     "$(grep -q 'поток CLI оборван' "$LOG_DIR/claude-demon.log" && echo да || echo нет)"
case_check "79: счёт повторяющихся отказов не тронут" "нет" \
     "$([ -e "$LOG_DIR/отказ-демонов.состояние" ] && echo да || echo нет)"

printf '\nитого путей %s, неудач %s\n' "$CASES_PATHS" "$CASES_FAILED"
[ "$CASES_FAILED" -eq 0 ]
