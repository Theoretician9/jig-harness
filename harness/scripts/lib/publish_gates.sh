#!/usr/bin/env bash
# shellcheck shell=bash
# Часть scripts/publish.sh — замок 1: ворота зелёные, слово владельца на пропуск, переиспользование итога ворот.
# Только функции: доводы, замки хода, самотест и порядок стадий — в точке входа, она же подключает файл.

proverit_zapis_propuska() { # $1=каталог журнала
    python3 -I - "$1/publish-gates-waiver.json" "$PRAVO_NA_PROPUSK_MAX" <<'PY'
import json, sys, time
from pathlib import Path
путь, потолок = Path(sys.argv[1]), int(sys.argv[2])
if not путь.is_file():
    sys.exit(3)
try:
    з = json.loads(путь.read_text(encoding="utf-8"))
    поля = [str(з.get(k) or "").strip() for k in ("слово", "id_входящего", "причина")]
    выдана, до = int(з["выдана"]), int(з["до"])
except (OSError, ValueError, KeyError, TypeError, AttributeError) as беда:
    print(f"запись о пропуске ворот нечитаема: {беда}", file=sys.stderr); sys.exit(1)
if not all(поля):
    print("в записи о пропуске пусты слово, id входящего или причина", file=sys.stderr); sys.exit(1)
if not 0 < до - выдана <= потолок:
    print(f"срок записи о пропуске вне 0..{потолок} с", file=sys.stderr); sys.exit(1)
if до < time.time():
    срок = time.strftime("%Y-%m-%d %H:%M", time.localtime(до))
    print(f"пропуск ворот просрочен (до {срок}) — как нет пропуска", file=sys.stderr); sys.exit(3)
print(поля[0])
PY
}

# Та же запись снимает и замок 3 (статусы задач): слово «без прогона полного»
# владелец сказал про выпуск целиком. Честность держится оглаской: журнал
# публикации и список непроверенных в канал владельцу, статус done не ставится.
# $1=каталог журнала, $2=список непроверенных; 0 — пропуск по записи, иначе 1.
# Владельцу непроверенное называют названиями задач, не номерами карточек: разбор один,
# в release_draft.py, им же пользуется поезд (release-train.py).
# Разбор названий упал — владельцу уходят номера карточек (первое слово строки): пустой хвост
# вести о непроверенном был бы молчаливой публикацией (И-4).
nazvaniya_neproverennyh() { # stdin=строки «id (статус …)» → «N — название; … и ещё K»
    local ids
    ids=$(cat)
    # -I не пускает каталог скрипта в путь: lib вставлен явно, чтобы release_draft нашёл release_notes.
    printf '%s\n' "$ids" | python3 -I -c 'import sys; sys.path.insert(0, sys.argv[1]); import release_draft
sys.exit(release_draft.main([sys.argv[0], "waiting", *sys.argv[2:]]))' "$SCRIPTS_REAL/lib" "$PROJECT_DIR/dev-map.yaml" \
        "$PROJECT_DIR/docs/dev-map-archive.yaml" 10 2>/dev/null \
        || printf '%s\n' "$ids" | awk 'NF {printf "%s%s", sep, $1; sep=", "} END {print ""}'
}

propustit_statusy_po_slovu() {
    local katalog="$1" spisok="$2" slovo
    slovo=$(proverit_zapis_propuska "$katalog" 2>/dev/null) || return 1
    printf '%s статусы пропущены по слову владельца «%s»; непроверенных: %s\n' \
        "$(date -Is)" "$slovo" "$(printf '%s\n' "$spisok" | grep -c .)" >> "$katalog/publish.log"
    say "замок 3 · статусы пропущены по слову владельца «$slovo»; уезжает непроверенное — $(printf '%s\n' "$spisok" | grep -c .) задач(и):"
    printf '%s\n' "$spisok" | sed 's/^/  • /'
    [ "$CHECK_ONLY" = 1 ] && return 0
    HARNESS_SENDER=scripts/publish.sh bash "$SCRIPTS_REAL/tg_send.sh" "Публикую по твоему слову «$slovo». В публичную ветку уезжает непроверенное тобой: $(printf '%s\n' "$spisok" | nazvaniya_neproverennyh)" --вид ответ >/dev/null 2>&1 || true
}

# Полные ворота идут десятки минут; если последняя ПОЛНАЯ строка итога (режим
# «обычный» или «всё») снята на этом же sha чистого дерева, а дерево чисто и сейчас,
# второй прогон ничего не проверит нового. Правило то же, что у самих ворот: они
# выходят кодом суда карантина, красные под записью карантина ими приняты —
# принимает и замок. Строки хакатона и выборки полную не заслоняют; строка без
# «код» (старый формат) права не даёт.
# Строка на sha-предке HEAD годна, если с неё и в рабочем дереве легли только
# служебные отметки — добавленные строки в классе DAEMON_OWNED_PATHS под память/
# (судья service-only-diff.py): их пишут демоны, коды и проверки они не меняют.
# Печатает время итога; 0 — итог годен.
gates_summary_reusable() { # $1=каталог журнала
    local summary="$1/ворота-итог.jsonl" head found sha ts
    [ -s "$summary" ] || return 1
    head=$(git -C "$PROJECT_DIR" rev-parse HEAD 2>/dev/null) || return 1
    found=$(python3 -I - "$summary" "$head" "$PROJECT_DIR" <<'PY'
import json, subprocess, sys
try:
    lines = open(sys.argv[1], encoding="utf-8").read().splitlines()
except OSError:
    sys.exit(1)
head, project = sys.argv[2], sys.argv[3]


def on_head_line(sha):
    return sha == head or subprocess.run(
        ["git", "-C", project, "merge-base", "--is-ancestor", sha, head],
        capture_output=True).returncode == 0


rows = []
for line in lines:
    try:
        row = json.loads(line)
    except ValueError:
        continue
    if isinstance(row, dict) and row.get("режим") in ("обычный", "всё") and row.get("sha"):
        rows.append(row)
last = next((row for row in reversed(rows) if on_head_line(str(row["sha"]))), None)
if last is None or not (last.get("код") == 0 and last.get("новых") == 0
                        and last.get("чисто") is True):
    sys.exit(1)
print(f'{last["sha"]}\t{last.get("ts", "?")}')
PY
) || return 1
    sha=${found%%$'\t'*}; ts=${found#*$'\t'}
    if [ "$sha" != "$head" ] || [ -n "$(git -C "$PROJECT_DIR" status --porcelain 2>/dev/null)" ]; then
        (cd "$PROJECT_DIR" && python3 -I "$SCRIPTS_REAL/service-only-diff.py" "$sha" --под память/ \
            >/dev/null 2>&1) || return 1
    fi
    printf 'итог от %s\n' "$ts"
}

# Путь «по слову» не гоняет check-secrets.sh сам: скан секретов в составе быстрых
# ворот держат данные gates-hackathon.yaml рядом со скриптами ворот. Нет файла или
# нет проверки, чей cmd зовёт check-secrets.sh, — публиковать без скана нельзя.
hackathon_gates_scan_secrets() { # $1=каталог скриптов ворот
    python3 -I - "$1/../harness/config/gates-hackathon.yaml" <<'PY'
import sys
try:
    import yaml
    checks = yaml.safe_load(open(sys.argv[1], encoding="utf-8")).get("checks") or []
    found = any(isinstance(c, dict) and "check-secrets.sh" in str(c.get("cmd", ""))
                for c in checks)
except (OSError, ValueError, AttributeError, ImportError):
    found = False
sys.exit(0 if found else 1)
PY
}

zamok_vorot() { # $1=каталог журнала [$2=каталог скриптов ворот] → 0 пустить, 1 отказ
    local katalog="$1" skripty="${2:-$SCRIPTS_REAL}" slovo rc itog err_file waiver_err
    # Свои файлы хода, не общие в /tmp: самотесты соседних ворот идут параллельно и
    # переписывали друг другу причину отказа и хвост ворот между записью и чтением.
    local gates_log="$katalog/publish-gates.log"
    err_file=$(mktemp -t publish-waiver-XXXXXX) || { say "ОТКАЗ: временный файл замка 1 не создан"; return 1; }
    slovo=$(proverit_zapis_propuska "$katalog" 2>"$err_file"); rc=$?
    waiver_err=$(cat "$err_file"); rm -f "$err_file"
    if [ "$rc" = 3 ]; then
        [ -n "$waiver_err" ] && say "замок 1 · $waiver_err"
        if itog=$(gates_summary_reusable "$katalog"); then
            say "замок 1 · ворота не гоняю: взят зелёный полный итог того же sha ($itog)"; return 0
        fi
        bash "$skripty/gates.sh" > "$gates_log" 2>&1 || {
            say "ОТКАЗ: ворота красные — публиковать нельзя. Хвост:"
            tail -5 "$gates_log"; return 1; }
        say "замок 1 · ворота зелёные"; return 0
    fi
    if [ "$rc" != 0 ]; then
        say "ОТКАЗ: $waiver_err"; return 1
    fi
    if ! hackathon_gates_scan_secrets "$skripty"; then
        say "ОТКАЗ: в составе быстрых ворот (gates-hackathon.yaml) нет проверки секретов — по слову публиковать нельзя"
        return 1
    fi
    if ! { bash "$skripty/gates.sh" --хакатон \
           && python3 -I "$skripty/build-public.py" --selftest; } \
           > "$gates_log" 2>&1; then
        say "ОТКАЗ: быстрые ворота красные — публиковать нельзя. Хвост:"
        tail -5 "$gates_log"; return 1
    fi
    printf '%s ворота пропущены по слову владельца «%s»; быстрое подмножество зелёное\n' \
        "$(date -Is)" "$slovo" >> "$katalog/publish.log"
    say "замок 1 · ворота пропущены по слову владельца «$slovo»; быстрое подмножество зелёное"
}
