#!/usr/bin/env bash
# Механический слепок смены — стенд скрипта shift-snapshot.py (спека перехода
# при лимите без модели, §5; §9: С-1 в части слепка, С-7).
#
# Что держат пробы. Смена упёрлась в лимит аккаунта и передачу написать не
# может: сторож снимает слепок кодом, без хода модели. Беды, которые здесь
# ловятся: поле слепка пропущено, когда данных нет (преемник не отличит
# «пусто» от «забыли»); слепок падает на занятом git, пустом inbox или без
# транскрипта — то есть ровно тогда, когда он нужен; в слепок попало значение
# переменной окружения или содержимое секрета; хвост смены взят не тот (не
# последние три текста, не обрезан); в канал попало уже разобранное из
# обработано/; падение без причины — сторожу нечего сказать преемнику.
#
# Контракт скрипта (его судит эта проба):
#   python3 shift-snapshot.py --reason <текст> --sid <sid> --role <роль>
#                             --tmux <имя> --transcripts <каталог транскриптов>
#   Каталоги проекта и журналов — из конфига (окружение старше файла):
#   PROJECT_DIR, LOG_DIR. Файл — $PROJECT_DIR/docs/handover/SNAPSHOT-<YYYY-MM-DD>-<HHMMSS>.md,
#   его путь — единственная строка stdout, код 0. Не снят — код ≠ 0, причина
#   одной строкой в stderr, stdout пуст.
#   Семь полей — заголовки «## 1. Шапка», «## 2. Git», «## 3. Работа»,
#   «## 4. Канал», «## 5. Помощники», «## 6. Хвост смены», «## 7. Ссылки»;
#   под каждым хотя бы одна непустая строка, нет данных — строка «нет».
#
# Стенд свой: временный каталог, свой git-репозиторий и worktree, свои LOG_DIR,
# транскрипты, SECRETS_DIR и фиктивный ключ, сгенерированный на прогон. Боевые
# ключи, журналы и дерево проекта не трогаются.
#
# Дверь мутаций: SHIFT_SNAPSHOT_UNDER_TEST — путь к испорченной копии скрипта.
# Дверь предела обхода worktree: WORKTREE_SCAN_SEC в окружении скрипта (секунды).
#
#   bash scripts/test_shift_snapshot.sh
# Код возврата: 0 — все случаи прошли, 1 — есть упавший, 2 — стенд не встал.
set -uo pipefail
export LC_ALL=C.UTF-8 PYTHONDONTWRITEBYTECODE=1

HERE="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")" && pwd)"
source "$HERE/lib/selftest_cases.sh"
SNAP="${SHIFT_SNAPSHOT_UNDER_TEST:-$HERE/shift-snapshot.py}"
SECRETS_CHECK="$HERE/check-secrets.sh"
[ -f "$SECRETS_CHECK" ] || { echo "ПРОБА СЛОМАНА: check-secrets.sh нет рядом с пробой"; exit 2; }

S=$(mktemp -d "${TMPDIR:-/tmp}/shift-snapshot-XXXXXX")
trap 'rm -rf "$S"' EXIT
# Ключ — свой на каждый прогон: зашитый в пробу ключ сам стал бы «секретом в git»
# и мог совпасть со строкой слепка случайно, а не по утечке.
FAKE_KEY="sk-ant-api03-$(head -c 24 /dev/urandom | od -An -tx1 | tr -d ' \n')"
[ "${#FAKE_KEY}" -ge 60 ] || { echo "ПРОБА СЛОМАНА: ключ стенда не сгенерирован"; exit 2; }

# Один стенд = свой проект (git), журналы, транскрипты, секреты.
# $1 = имя стенда. Каталоги: $S/$1/{project,wt,log,projects/stand,secrets}.
make_stand() {
    local B="$S/$1" P="$S/$1/project"
    mkdir -p "$P/docs/handover" "$B/log/inbox/обработано" "$B/projects/stand" "$B/secrets"
    git -C "$P" init -q -b main
    git -C "$P" config user.email stand@example.invalid
    git -C "$P" config user.name stand
    printf 'ключ читается из SECRETS_DIR\n' > "$P/config.txt"
    printf '# Состояние стенда\n' > "$P/STATE.md"
    printf '# Передача стенда\n' > "$P/docs/handover/SESSION-HANDOFF-2026-11-25.md"
    cat > "$P/dev-map.yaml" <<'MAP'
version: 1
lines:
  - id: hr
    tasks:
      - id: hr.stand-a
        status: wip
        title: "Задача стенда в работе"
      - id: hr.stand-b
        status: plan
        title: "Задача стенда в плане"
MAP
    git -C "$P" add -A && git -C "$P" commit -q -m "Коммит стенда: начало"
    # Передача старше последнего коммита — поле 7 обязано это пометить.
    touch -d '2 days ago' "$P/docs/handover/SESSION-HANDOFF-2026-11-25.md"
    # Незакоммиченное: правка учтённого файла (с ключом внутри) и новый файл.
    printf 'api_key=%s\n' "$FAKE_KEY" >> "$P/config.txt"
    printf 'черновик\n' > "$P/draft-stand.md"
    git -C "$P" worktree add -q -b side-stand "$B/wt" 2>/dev/null
    printf 'правка в worktree\n' > "$B/wt/wt-dirty-stand.md"
    # Секрет: имя и содержимое файла в SECRETS_DIR, значение переменной окружения.
    printf '%s\n' "$FAKE_KEY" > "$B/secrets/anthropic-key-stand"
    cat > "$B/harness.conf" <<CONF
PROJECT_DIR="$P"
LOG_DIR="$B/log"
SECRETS_DIR="$B/secrets"
CLAUDE_PROJECTS_DIR="$B/projects"
HELPER_FRESH_MIN=20
HELPER_HUNG_MIN=120
CONF
}

# Транскрипт смены: помощник фоном стоит в лимите, четыре текста ассистента,
# последний длиннее 600 знаков; в третьем — ключ стенда: смена процитировала
# вывод команды, а хвост — живой текст модели, слепок его не выбирает.
write_transcript() {  # $1 = каталог транскриптов
    python3 - "$1" "$FAKE_KEY" <<'PY'
import datetime, json, os, sys, time
folder, key = sys.argv[1], sys.argv[2]
now = time.time()
sid, helper = "shift-0001", "a0123456789abcdef"
def ts(ago):
    return datetime.datetime.fromtimestamp(now - ago, datetime.timezone.utc).isoformat().replace("+00:00", "Z")
def rec(kind, ago, **extra):
    r = {"type": kind, "timestamp": ts(ago), "sessionId": sid, "entrypoint": "cli", "cwd": "/stand"}
    r.update(extra)
    return r
def text(ago, body):
    return rec("assistant", ago, message={"role": "assistant", "content": [{"type": "text", "text": body}]})
lines = [
    rec("user", 10900, message={"role": "user", "content": "задача стенда"}),
    rec("assistant", 10800, message={"role": "assistant", "content": [
        {"type": "tool_use", "id": "toolu_stand_" + helper, "name": "Agent",
         "input": {"description": "проба-помощник", "prompt": "задание стенда", "run_in_background": True}}]}),
    rec("user", 10800, message={"role": "user", "content": [
        {"type": "tool_result", "tool_use_id": "toolu_stand_" + helper, "content": "Async agent launched successfully."}]},
        toolUseResult={"status": "async_launched", "agentId": helper, "description": "проба-помощник"}),
    text(400, "ХВОСТ-1 первый текст смены"),
    text(300, "ХВОСТ-2 второй текст смены"),
    text(200, "ХВОСТ-3 третий текст смены, в выводе ANTHROPIC_API_KEY=" + key),
    text(100, "ХВОСТ-4 " + "ж" * 700 + " КОНЕЦ-ЗА-600"),
]
with open(os.path.join(folder, sid + ".jsonl"), "w", encoding="utf-8") as f:
    f.writelines(json.dumps(r, ensure_ascii=False) + "\n" for r in lines)
sub = os.path.join(folder, sid, "subagents")
os.makedirs(sub, exist_ok=True)
hp = os.path.join(sub, "agent-" + helper + ".jsonl")
with open(hp, "w", encoding="utf-8") as f:
    for r in (rec("assistant", 360, agentId=helper, isSidechain=True,
                  message={"role": "assistant", "content": [{"type": "text", "text": "Шаг сделан."}]}),
              rec("assistant", 300, agentId=helper, isSidechain=True, error="rate_limit",
                  isApiErrorMessage=True, apiErrorStatus=429, resetsAt=int(now) + 7200,
                  message={"model": "<synthetic>", "content": [{"type": "text", "text": "API Error: Rate limit reached"}]})):
        f.write(json.dumps(r, ensure_ascii=False) + "\n")
with open(hp[:-len(".jsonl")] + ".meta.json", "w", encoding="utf-8") as f:
    json.dump({"description": "проба-помощник"}, f, ensure_ascii=False)
PY
}

# Прогон скрипта на стенде: stdout → $B/out, stderr → $B/err, код → $B/rc, секунды → $B/elapsed.
run_snapshot() {  # $1 = имя стенда
    local B="$S/$1" t0
    t0=$(date +%s)
    # CASE_PATH и CASE_SCAN_SEC — условия случая предела обхода (пусто — как прежде).
    env -i PATH="${CASE_PATH:-$PATH}" HOME="$B" LC_ALL=C.UTF-8 PYTHONDONTWRITEBYTECODE=1 \
        ${CASE_SCAN_SEC:+WORKTREE_SCAN_SEC=$CASE_SCAN_SEC} \
        HARNESS_CONF="$B/harness.conf" HARNESS_INSTALL_CONF="$B/harness.conf" \
        PROJECT_DIR="$B/project" LOG_DIR="$B/log" SECRETS_DIR="$B/secrets" \
        CLAUDE_PROJECTS_DIR="$B/projects" HELPER_FRESH_MIN=20 HELPER_HUNG_MIN=120 \
        ANTHROPIC_API_KEY="$FAKE_KEY" CLAUDE_CODE_OAUTH_TOKEN="$FAKE_KEY" \
        timeout -k 5 60 python3 "$SNAP" --reason "аккаунт alpha в лимите до 18:00, переход на beta" \
            --sid shift-0001 --role оркестратор --tmux proba-tmux --transcripts "$B/projects/stand" \
        > "$B/out" 2> "$B/err" < /dev/null
    echo $? > "$B/rc"
    echo $(( $(date +%s) - t0 )) > "$B/elapsed"
}

snapshot_file() {  # $1 = имя стенда → путь из stdout, если это файл слепка стенда
    local B="$S/$1" path
    [ "$(wc -l < "$B/out")" = 1 ] || return 0
    path=$(cat "$B/out")
    [[ "$path" =~ ^$B/project/docs/handover/SNAPSHOT-[0-9]{4}-[0-9]{2}-[0-9]{2}-[0-9]{6}\.md$ ]] && [ -f "$path" ] \
        && printf '%s' "$path"
}
# Тело поля N: строки между «## N. <имя>» и следующим заголовком «## ».
field() {  # $1 = файл, $2 = номер поля
    awk -v n="$2" '/^## [0-9]+\. /{on = ($2 == n".")} on && !/^## /' "$1" 2>/dev/null
}
field_names() {  # $1 = файл → имена полей через «|»
    grep -E '^## [0-9]+\. ' "$1" 2>/dev/null | sed 's/^## //' | paste -sd'|'
}
FIELDS="1. Шапка|2. Git|3. Работа|4. Канал|5. Помощники|6. Хвост смены|7. Ссылки"
fields_filled() {  # $1 = файл → да, если под каждым из семи полей есть непустая строка
    local n
    for n in 1 2 3 4 5 6 7; do
        [ -n "$(field "$1" "$n" | tr -d '[:space:]')" ] || { echo "нет (поле $n пусто)"; return; }
    done
    echo да
}
# Без слепка «нет» отрицательной проверки было бы пустой победой — отвечаем «слепка нет».
has() {  # $1 = текст поля, $2 = образец (фиксированная строка) → да|нет|слепка нет
    [ -n "$F" ] || { echo 'слепка нет'; return; }
    grep -qF -- "$2" <<< "$1" && echo да || echo нет
}

echo "── БОЛЬНОЙ СЛУЧАЙ: транскрипта нет, git занят (index.lock), inbox пуст ──"
make_stand sick || { echo "ПРОБА СЛОМАНА: стенд sick не встал"; exit 2; }
: > "$S/sick/project/.git/index.lock"
run_snapshot sick
F=$(snapshot_file sick)
case_check "больной: код 0 — слепок не падает" 0 "$(cat "$S/sick/rc")"
case_check "больной: stdout — путь SNAPSHOT-<дата>-<ЧЧММСС>.md в docs/handover проекта" да "$([ -n "$F" ] && echo да || echo "нет ($(head -c 200 "$S/sick/out"))")"
case_check "больной: все 7 полей §5.2 по порядку" "$FIELDS" "$(field_names "$F")"
case_check "больной: под каждым полем есть строка («нет», не пропуск)" да "$(fields_filled "$F")"
case_check "больной: git занят — «git: занят, повторено 3 раза»" да "$(has "$(field "$F" 2)" 'git: занят, повторено 3 раза')"
case_check "больной: поле 4 «Канал» при пустом inbox — «нет»" да "$(has "$(field "$F" 4)" 'нет')"
case_check "больной: поле 6 «Хвост смены» без транскрипта — «нет»" да "$(has "$(field "$F" 6)" 'нет')"
case_check "больной: три попытки git укладываются в 15 с" да "$([ -n "$F" ] && [ "$(cat "$S/sick/elapsed")" -le 15 ] && echo да || echo "нет (слепок: ${F:-нет}, $(cat "$S/sick/elapsed") с)")"
case_check "больной: index.lock стенда не тронут — слепок git не чинит" да "$([ -n "$F" ] && [ -e "$S/sick/project/.git/index.lock" ] && echo да || echo нет)"

echo "── С-1: здоровая смена — git, worktree, карта, inbox, помощник в лимите, хвост ──"
make_stand ok || { echo "ПРОБА СЛОМАНА: стенд ok не встал"; exit 2; }
write_transcript "$S/ok/projects/stand"
# Владелец прислал ключ в канал: слепок ляжет в docs/handover и уйдёт в git с передачей.
printf 'Проверь лимит стенда, сообщение-в-инбоксе, ключ %s\n' "$FAKE_KEY" > "$S/ok/log/inbox/2026-11-26-0100-stand.txt"
printf 'разобранное-сообщение-стенда\n' > "$S/ok/log/inbox/обработано/2026-11-25-0900-old.txt"
run_snapshot ok
F=$(snapshot_file ok)
case_check "С-1: код 0" 0 "$(cat "$S/ok/rc")"
case_check "С-1: stdout — путь SNAPSHOT-<дата>-<ЧЧММСС>.md в docs/handover проекта" да "$([ -n "$F" ] && echo да || echo "нет ($(head -c 200 "$S/ok/out"))")"
case_check "С-1: все 7 полей §5.2 по порядку" "$FIELDS" "$(field_names "$F")"
case_check "С-1: под каждым полем есть строка («нет», не пропуск)" да "$(fields_filled "$F")"
H=$(field "$F" 1)
case_check "С-1: поле 1 — время RFC 3339 со смещением" да "$(grep -qE '[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(\.[0-9]+)?[+-][0-9]{2}:[0-9]{2}' <<< "$H" && echo да || echo нет)"
case_check "С-1: поле 1 — причина перехода" да "$(has "$H" 'аккаунт alpha в лимите до 18:00, переход на beta')"
case_check "С-1: поле 1 — sid, роль и tmux старой смены" да "$([ "$(has "$H" shift-0001)$(has "$H" оркестратор)$(has "$H" proba-tmux)" = дадада ] && echo да || echo нет)"
G=$(field "$F" 2)
case_check "С-1: поле 2 — ветка и HEAD (sha + тема)" да "$([ "$(has "$G" main)$(has "$G" "$(git -C "$S/ok/project" rev-parse --short HEAD)")$(has "$G" 'Коммит стенда: начало')" = дадада ] && echo да || echo нет)"
case_check "С-1: поле 2 — незакоммиченные пути проекта (правка и новый файл)" да "$([ "$(has "$G" config.txt)$(has "$G" draft-stand.md)" = дада ] && echo да || echo нет)"
case_check "С-1: поле 2 — worktree с незакоммиченным и его путь" да "$([ "$(has "$G" "$S/ok/wt")$(has "$G" wt-dirty-stand.md)" = дада ] && echo да || echo нет)"
W=$(field "$F" 3)
case_check "С-1: поле 3 — карточка wip (id + название)" да "$([ "$(has "$W" hr.stand-a)$(has "$W" 'Задача стенда в работе')" = дада ] && echo да || echo нет)"
case_check "С-1: поле 3 — карточка plan не взята" нет "$(has "$W" hr.stand-b)"
K=$(field "$F" 4)
case_check "С-1: поле 4 — сообщение inbox: имя файла и текст" да "$([ "$(has "$K" 2026-11-26-0100-stand.txt)$(has "$K" сообщение-в-инбоксе)" = дада ] && echo да || echo нет)"
case_check "С-7: ключ в сообщении inbox (поле 4) скрыт, сообщение осталось" да "$([ "$(has "$K" сообщение-в-инбоксе)$(has "$K" "$FAKE_KEY")" = данет ] && echo да || echo нет)"
case_check "С-1: поле 4 — сообщение из обработано/ не взято" нет "$(has "$K" разобранное-сообщение-стенда)"
A=$(field "$F" 5)
case_check "С-1: поле 5 — помощник: id и описание" да "$([ "$(has "$A" a0123456789abcdef)$(has "$A" проба-помощник)" = дада ] && echo да || echo нет)"
case_check "С-1: поле 5 — помощник стоит в лимите («в лимите: да»)" да "$(has "$A" 'в лимите: да')"
T6=$(field "$F" 6)
case_check "С-1: поле 6 — последние 3 текста ассистента" да "$([ "$(has "$T6" ХВОСТ-2)$(has "$T6" ХВОСТ-3)$(has "$T6" ХВОСТ-4)" = дадада ] && echo да || echo нет)"
case_check "С-7: ключ в тексте ассистента (поле 6) скрыт, текст остался" да "$([ "$(has "$T6" ХВОСТ-3)$(has "$T6" "$FAKE_KEY")" = данет ] && echo да || echo нет)"
case_check "С-1: поле 6 — четвёртый с конца текст не взят" нет "$(has "$T6" ХВОСТ-1)"
case_check "С-1: поле 6 — текст обрезан до 600 знаков" нет "$(has "$T6" КОНЕЦ-ЗА-600)"
L=$(field "$F" 7)
case_check "С-1: поле 7 — STATE.md и SESSION-HANDOFF названы" да "$([ "$(has "$L" STATE.md)$(has "$L" SESSION-HANDOFF-2026-11-25.md)" = дада ] && echo да || echo нет)"
case_check "С-1: поле 7 — передача старше последнего коммита помечена" да "$(has "$L" 'старше последнего коммита')"
case_check "С-1: слепок не закоммичен и не добавлен в индекс" нет "$([ -n "$F" ] || { echo 'слепка нет'; exit; }; git -C "$S/ok/project" ls-files --cached -- 'docs/handover/SNAPSHOT-*' | grep -q . && echo да || echo нет)"

echo "── С-7: секреты — ни значения переменной, ни содержимого файла, ни пути SECRETS_DIR ──"
mkdir -p "$S/scan-leak" "$S/scan"
# Сторож сам жив на этом стенде: утечка ключа в файл ловится (иначе «0 находок» ничего не значит).
printf 'ANTHROPIC_API_KEY=%s\n' "$FAKE_KEY" > "$S/scan-leak/leak.md"
leak_rc=0; bash "$SECRETS_CHECK" "$S/scan-leak" > /dev/null 2>&1 || leak_rc=$?
case_check "С-7: check-secrets.sh на стенде ловит подложенный ключ (сторож жив)" 1 "$leak_rc"
if [ -n "$F" ]; then cp "$F" "$S/scan/"; fi
scan_rc=0; bash "$SECRETS_CHECK" "$S/scan" > "$S/scan.out" 2>&1 || scan_rc=$?
[ -n "$F" ] || scan_rc='слепка нет'  # пустой каталог чист всегда — это не довод
case_check "С-7: слепок снят — есть что судить" да "$([ -n "$F" ] && echo да || echo нет)"
case_check "С-7: check-secrets.sh по слепку стенда — 0 находок" 0 "$scan_rc"
case_check "С-7: фиктивный ключ стенда в слепке не встречается" нет "$([ -n "$F" ] && grep -qF -- "$FAKE_KEY" "$F" && echo да || { [ -n "$F" ] && echo нет || echo 'слепка нет'; })"
case_check "С-7: путь и имя файла SECRETS_DIR в слепке не встречаются" нет "$([ -n "$F" ] && grep -qE -- "$S/ok/secrets|anthropic-key-stand" "$F" && echo да || { [ -n "$F" ] && echo нет || echo 'слепка нет'; })"

echo "── предел обхода worktree: 51 дерево, WORKTREE_SCAN_SEC=1 — слепок в срок, «проверено N из M» ──"
# На живой машине 787 worktree дали слепок 67 с при бюджете перехода 2 мин. Здесь
# git status в каждом дереве стенда медлит 0,2 с (подставной git впереди PATH):
# обход 51 дерева без предела — ≥ 10 с, с пределом 1 с — около секунды.
make_stand many || { echo "ПРОБА СЛОМАНА: стенд many не встал"; exit 2; }
for i in $(seq 1 50); do
    git -C "$S/many/project" worktree add -q -b "many-$i" "$S/many/wts/wt-$i" 2>/dev/null
done
WT_TOTAL=$(git -C "$S/many/project" worktree list --porcelain | grep -c '^worktree ')
[ "$WT_TOTAL" = 52 ] || { echo "ПРОБА СЛОМАНА: стенд many — деревьев $WT_TOTAL, ждали 52 (проект + 51)"; exit 2; }
mkdir -p "$S/slow-git"
cat > "$S/slow-git/git" <<SLOWGIT
#!/usr/bin/env bash
case " \$* " in *" status "*) case "\$*" in *"$S/many/w"*) sleep 0.2 ;; esac ;; esac
exec "$(command -v git)" "\$@"
SLOWGIT
chmod +x "$S/slow-git/git"
CASE_PATH="$S/slow-git:$PATH" CASE_SCAN_SEC=1 run_snapshot many
F=$(snapshot_file many)
G=$(field "$F" 2)
case_check "предел: код 0 и слепок снят" да "$([ "$(cat "$S/many/rc")" = 0 ] && [ -n "$F" ] && echo да || echo "нет (код $(cat "$S/many/rc"))")"
case_check "предел: строка «worktree: проверено N из 51», N < 51 — стенд медленнее предела" да "$(grep -qE 'worktree: проверено ([0-9]|[1-4][0-9]|50) из 51 ' <<< "$G" && echo да || echo "нет ($(grep -o 'worktree: проверено.*' <<< "$G" | head -1))")"
case_check "предел берётся из WORKTREE_SCAN_SEC окружения: «за 1 с»" да "$(grep -qE 'worktree: проверено [0-9]+ из 51 за 1 с' <<< "$G" && echo да || echo "нет ($(grep -o 'worktree: проверено.*' <<< "$G" | head -1))")"
case_check "предел: слепок не дольше предела + 3 с запаса (≤ 4 с)" да "$([ "$(cat "$S/many/elapsed")" -le 4 ] && echo да || echo "нет ($(cat "$S/many/elapsed") с)")"

echo "── падение: слепок записать некуда — код ≠ 0, причина одной строкой в stderr ──"
make_stand broken || { echo "ПРОБА СЛОМАНА: стенд broken не встал"; exit 2; }
rm -rf "$S/broken/project/docs/handover"; : > "$S/broken/project/docs/handover"
run_snapshot broken
case_check "падение: код ≠ 0" да "$([ "$(cat "$S/broken/rc")" != 0 ] && echo да || echo нет)"
case_check "падение: stdout пуст — сторож не примет мусор за путь" "" "$(cat "$S/broken/out")"
case_check "падение: причина — ровно одна непустая строка в stderr" 1 "$(grep -c . "$S/broken/err")"

if [ "$CASES_FAILED" -eq 0 ]; then
    echo "ПРОБА ЗЕЛЁНАЯ: механический слепок смены — путей $CASES_PATHS"
    exit 0
fi
echo "ПРОБА КРАСНАЯ: механический слепок смены — неудач $CASES_FAILED из $CASES_PATHS"
exit 1
