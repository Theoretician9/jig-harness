#!/usr/bin/env bash
# Лимит подписки — владельцу СРАЗУ, а не на ближайшем обходе сторожа.
#
# Владелец 13.09.2026: «Ну вот опять мы сейчас упёрлись в лимит а я никаких
# сообщений об этом не вижу, почему это сразу не ловится как только появляется
# сообщение о лимите? Как сделать срабатывание мгновенным?»
#
# Замер той же ночи: сообщение дошло за 5 минут (его слова: «Сообщение пришло
# через 5 минут»), и это не задержка порога — порог доказанного лимита
# LIMIT_SAY_MIN=3 минуты, — а ожидание обхода: session-warden ходит раз в
# десять минут, и в худшем случае владелец узнаёт через 13.
#
# Этот сторож ходит РАЗ В МИНУТУ и делает ровно одно: смотрит, есть ли в
# журнале сессии свежий отказ 429. Больше ничего: тяжёлые ветки (ротация,
# пульс, приёмка) остаются у session-warden, иначе ежеминутный обход стоил бы
# как десятиминутный.
#
# Метка LIMIT_STATE — ОБЩАЯ с session-warden: у факта «о лимите владельцу
# сказано» один судья, и два сторожа не пишут владельцу дважды.
set -euo pipefail
export LC_ALL=C.UTF-8

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck disable=SC1091
source "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/../../scripts/lib/config.sh"
# Нажатия в панель агента — общей дверью (scripts/lib/pane.sh): те же семь
# строк уже лежали двумя копиями у сторожа сессий и диспетчера канала.
source "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/../../scripts/lib/pane.sh"
konf_zagruzit

# Каталог проекта — из паспорта установки: умолчание с чужим путём молча
# уводит установку нового владельца в несуществующий каталог.
PROJECT_DIR="${PROJECT_DIR:?пуст PROJECT_DIR — не прочитан паспорт установки}"
HEARTBEAT_DIR="${HEARTBEAT_DIR:-$LOG_DIR/heartbeat}"
SERVICE_LOCKS_SUBDIR="${SERVICE_LOCKS_SUBDIR:-services}"
WATCH_LOG="$LOG_DIR/limit-watch.log"

# shellcheck disable=SC2034,SC1091
SAY_LOG="$WATCH_LOG"
. "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/../../scripts/lib/say.sh"

python3() {  # файл .py или «-» с текстом на входе — общему интерпретатору, остальное — настоящему
    local kind=file source="" rc out err
    if [ "${1:-}" = - ]; then kind=source; IFS= read -r -d '' source || true; fi
    if [ -z "${PYTHON_HOST_PID:-}" ] || [ -n "${PYTHONPATH:-}" ] || { [ "$kind" = file ] && [[ "${1:-}" != *.py ]]; } \
       || ! kill -0 "$PYTHON_HOST_PID" 2>/dev/null; then
        if [ "$kind" = source ]; then command python3 "$@" <<<"$source"; else command python3 "$@"; fi
        return
    fi
    # Свои копии дескрипторов: на время printf первый из них указывает на трубу запросов, и
    # поспешивший интерпретатор ответил бы в неё, а не спросившему.
    exec {out}>&1 {err}>&2
    [ "$kind" = file ] || set -- "$@" "$source"
    printf '%s\0' "$BASHPID" "$out" "$err" "$kind" "$#" "$@" >&"$PYTHON_ASK"
    # Интерпретатор умер, не ответив, — код отказа, а не 1: единица у двери значит «текущий аккаунт
    # свободен», у метки — «о лимите уже сказано», и сторож смолчал бы о лимите.
    IFS= read -r rc <&"$PYTHON_SAY" || rc=125
    exec {out}>&- {err}>&-
    return "$rc"
}

# Молчащий выход пишет причину в файл КАЖДЫЙ обход (mtime — «сторож шёл»), а в журнал —
# только при смене причины: «лога нет» не отличает «не шёл» от «шёл и не видел лимита»
# от «читал чужой журнал», а строка каждую минуту — шум. say файл не стирает: падающий
# судья пишет say каждый обход, и стирание множило бы строку «молчу» тем же шумом.
REASON_FILE="$LOG_DIR/limit-watch.причина"
molchu() {  # $1 = причина (постоянный текст без чисел), [$2 = транскрипт, о котором речь]
    local prev entry="-"
    prev=$(cat "$REASON_FILE" 2>/dev/null || true)
    printf '%s\n' "$1" >"$REASON_FILE"
    [ "$prev" = "$1" ] && return 0
    [ -n "${2:-}" ] && entry=$(python3 "$PROJECT_DIR/scripts/stall-in-log.py" --entrypoint "$2" 2>/dev/null || echo нет)
    printf '%s  молчу: %s (транскрипт %s, entrypoint %s)\n' "$(date '+%Y-%m-%d %H:%M:%S')" \
        "$1" "$(basename "${2:--}" .jsonl)" "$entry" >>"$WATCH_LOG"
}

# Автопереход на другой аккаунт (account-switch.py): зовётся ТОЛЬКО когда
# аккаунты заведены, иначе установки без них гоняли бы дверь каждую минуту.
# Код — в AUTO_RC, пусто — дверь не звана; строка в журнал — всегда, когда звана.
# Вывод двери режется до одной строки: журнал читает человек, а не разбор.
auto_perehod() {  # [$@ = доводы перехода заранее: --заранее --процент P --окно W --сброс N]
    AUTO_RC=""
    [ -f "$PROFILES" ] || return 0
    local out
    AUTO_RC=0
    out=$(python3 "$PROJECT_DIR/scripts/account-switch.py" --авто --от смена "$@" 2>&1) || AUTO_RC=$?
    say "авто: дверь автоперехода ответила кодом $AUTO_RC: $(printf '%s' "$out" | tr '\n' ' ' | head -c 300)"
    case "$AUTO_RC" in
        1|2|4) zapomnit_verdikt "$AUTO_RC" ;;
    esac
}

# Вердикт двери: «<unix вердикта> <код> <сброс|0>». Дверь судит живым вызовом ключом, а обход
# ходит раз в минуту: при том же старом 429 в транскрипте без памяти она звалась бы каждую минуту
# часами. Помнят три вердикта — «текущий свободен» (1), «все в лимите, час не назван» (2, на
# LIMIT_POLL_MIN минут) и «все в лимите» (4, до часа сброса).
VERDIKT_FILE="$LOG_DIR/лимит-подписки.авто"

zapomnit_verdikt() {
    local sbros
    sbros=$(python3 "$PROJECT_DIR/scripts/limit_mark.py" --сброс-стоящей 2>/dev/null) || sbros=""
    [ -n "$sbros" ] && [ "$sbros" -gt 0 ] 2>/dev/null || sbros=$(printf '%s' "$LIMIT_JUDGE" | cut -f2)
    printf '%s %s %s\n' "$(date +%s)" "$1" "${sbros:-0}" >"$VERDIKT_FILE"
}

# 0 — вердикт ещё в силе, дверь звать незачем. Новый 429 новее вердикта или час сброса его снимают.
verdikt_derzhit() {
    local kogda kod sbros
    read -r kogda kod sbros 2>/dev/null <"$VERDIKT_FILE" || return 1
    case "$kod" in
        1) python3 "$PROJECT_DIR/scripts/limit-in-log.py" --действует "$TRANSCRIPT" --после "$kogda" \
               >/dev/null 2>&1 && return 1
           # Отказ помощника новее вердикта снимает его так же, как отказ главной.
           [ -n "${HELPER_LIMIT_MIN:-}" ] && [ $(( $(date +%s) - HELPER_LIMIT_MIN * 60 )) -gt "$kogda" ] && return 1
           return 0 ;;
        # Код 2 — все в лимите, час не назван: опрос идёт раз в LIMIT_POLL_MIN минут, а не каждый
        # обход (решение В-4, исключение из слова 16.11 — память/owner-orders-16-11-verbatim.md:30;
        # опрос — живой вызов haiku, на каждый обход он был бы 240 вызовов в час).
        2) [ $(( $(date +%s) - kogda )) -lt $(( ${LIMIT_POLL_MIN:-15} * 60 )) ] ;;
        4) [ "${sbros:-0}" -gt "$(date +%s)" ] ;;
        *) return 1 ;;
    esac
}

# 0 — профиль запуска стоит в недельном окне (seven_day), и его сброс позже $1 (метка —
# пятичасовой сброс): будить на пятичасовой час смену, которой недельный лимит не даёт работать,
# значило бы пинок в живой лимит. Читает state.json дверью accounts.py, не разбором JSON.
weekly_window_holds() {
    PYTHONPATH="$PROJECT_DIR/scripts/lib" python3 - "$1" <<'PY' 2>/dev/null
import sys
import accounts
стат = accounts.состояние() or {}
лим = (стат.get("лимиты") or {}).get(стат.get("запуск")) or {}
sys.exit(0 if лим.get("окно") == "seven_day" and int(лим.get("сброс") or 0) > int(sys.argv[1]) else 1)
PY
}

# Свой лок: ежеминутный обход не должен ни ждать десятиминутного, ни мешать
# ему. Занят своим же прошлым запуском — молча уступаем, через минуту придёт
# следующий.
mkdir -p "$LOG_DIR/locks/$SERVICE_LOCKS_SUBDIR" "$HEARTBEAT_DIR"
exec 9>>"$LOG_DIR/locks/$SERVICE_LOCKS_SUBDIR/limit-watch.lock"
flock -n 9 || { molchu "лок занят прошлым обходом"; exit 0; }

# Вопросов судьям за обход десяток, а запуск интерпретатора дороже ответа. Интерпретатор один:
# на вопрос он отвечает своей копией (fork), и судья исполняется как из командной строки — свои
# доводы, вывод, код возврата. Вывод идёт прямо в дескрипторы спросившей оболочки.
PYTHON_HOST=$(cat <<'PY'
import importlib.machinery, os, select, sys, traceback, types
# Стандартные модули судей — заранее и один раз: копия получает их загруженными.
import contextlib, copy, dataclasses, datetime, fcntl, hashlib, json, pathlib, re, tempfile, time, zoneinfo


def run(words, source):
    sys.argv = words
    main = sys.modules["__main__"] = types.ModuleType("__main__")
    if source is None:
        main.__file__ = words[0]
        sys.path.insert(0, os.path.dirname(os.path.realpath(words[0])))
        code = importlib.machinery.SourceFileLoader("__main__", words[0]).get_code("__main__")
    else:
        code = compile(source, "<stdin>", "exec")
    exec(code, main.__dict__)


def answer(shell, out, err, words, source):
    """Ребёнок: дескрипторы спросившего, чистый stdin; код — как у отдельного запуска."""
    code = 1
    try:
        os.dup2(os.open(os.devnull, os.O_RDONLY), 0)
        for fd, asked in ((1, out), (2, err)):
            try:
                target = os.open(f"/proc/{shell}/fd/{asked}", os.O_WRONLY | os.O_APPEND)
            except OSError:      # закрытый дескриптор или сокет: писать некуда
                target = os.open(os.devnull, os.O_WRONLY)
            os.dup2(target, fd)
        run(words, source)
        code = 0
    except SystemExit as stop:
        code = stop.code if isinstance(stop.code, int) else int(stop.code is not None)
    except BaseException:
        traceback.print_exc()
    finally:
        try:
            sys.stdout.flush()
            sys.stderr.flush()
        finally:
            os._exit(code & 255)


asks, parent, buffer = sys.stdin.fileno(), os.getppid(), b""


def word():
    """Следующее слово запроса; сторож умер или закончил — выход."""
    global buffer
    while b"\0" not in buffer:
        # Свой конец трубы может держать и потомок сторожа, поэтому живость судится по родителю.
        while not select.select([asks], [], [], 1)[0]:
            if os.getppid() != parent:
                sys.exit()
        chunk = os.read(asks, 1 << 16)
        if not chunk:
            sys.exit()
        buffer += chunk
    found, _, buffer = buffer.partition(b"\0")
    return os.fsdecode(found)


while (shell := word()) != "quit":
    out, err, kind = word(), word(), word()
    words = [word() for _ in range(int(word()))]
    source = words.pop() if kind == "source" else None
    child = os.fork()
    if not child:
        answer(shell, out, err, words, source)
    print(os.waitstatus_to_exitcode(os.waitpid(child, 0)[1]) & 255, flush=True)
PY
)
# Код — окружением, а не доводом: писатель тревог читает доводы предков как пути и на длинном падает.
coproc PYTHON { PYTHON_HOST="$PYTHON_HOST" exec python3 -c 'import os; exec(os.environ.pop("PYTHON_HOST"))' 9>&-; }
# Подоболочкам дескрипторы сопроцесса не достаются — им нужны свои номера.
exec {PYTHON_ASK}>&"${PYTHON[1]}" {PYTHON_SAY}<&"${PYTHON[0]}"
PYTHON_HOST_PID=$PYTHON_PID
# Дождаться обязательно: иначе процессор интерпретатора не попадёт в учёт обхода.
finish_python() {
    ! kill -0 "$PYTHON_HOST_PID" 2>/dev/null || printf 'quit\0' >&"$PYTHON_ASK" || true
    wait "$PYTHON_HOST_PID" 2>/dev/null || true
}
trap finish_python EXIT

# Место профилей решается один раз за обход. Отказ (agent-state подменён или открыт группе панели)
# — не «профилей нет»: PROFILES пуст, автоперехода и вести о числе аккаунтов нет, суд о лимите идёт.
# Метка — причина, о которой карточка уже заведена; не принял писатель тревог — повтор обходом позже.
PROFILES=""
resolve_profiles() {
    local dir mark="$LOG_DIR/limit-watch.отказ-состояния"
    if dir="${HARNESS_ACCOUNT_DIR:-}"; [ -n "$dir" ] || dir=$(agent_state_path account 2>&1); then
        PROFILES="$dir/profiles.json"
        [ -e "$mark" ] || return 0
        python3 "$PROJECT_DIR/scripts/alert-task.py" --resolve limit-watch:agent-state </dev/null >/dev/null 2>&1 && rm -f "$mark"
        return 0
    fi
    [ "$(cat "$mark" 2>/dev/null)" = "$dir" ] && return 0
    say "профили аккаунтов не прочитаны, автоперехода нет: $dir"
    python3 "$PROJECT_DIR/scripts/alert-task.py" --key limit-watch:agent-state --watcher limit-watch \
        --title "Каталог состояния агента отказан: автопереход при лимите не работает" \
        --text "$dir. Проверить, кто сменил каталог или его права, и вернуть его агенту с правами 0700." \
        </dev/null >/dev/null 2>&1 && printf '%s\n' "$dir" >"$mark"
    return 0
}
resolve_profiles

# Копия с одним аккаунтом не имеет, куда перейти при лимите: владелец должен знать, что
# автоперехода нет. Говорим один раз на число; метка — то число, о котором уже сказано,
# и пишется только после доставки (отказ канала повторит весть на следующем обходе).
accounts_note() {
    # Нет файла профилей — их 0: заводит его дверь аккаунтов при первой записи.
    [ -n "$PROFILES" ] || return 0
    local mark="$LOG_DIR/limit-watch.аккаунтов" n=0
    [ -f "$PROFILES" ] && n=$(python3 -c 'import json,sys; print(len(json.load(open(sys.argv[1])).get("профили") or []))' "$PROFILES" 2>/dev/null || echo 0)
    if [ "$n" -ge 2 ]; then rm -f "$mark"; return 0; fi
    [ "$(cat "$mark" 2>/dev/null)" = "$n" ] && return 0
    # Висящий канал (curl у tg_send ждёт до 30 с) не должен откладывать суд о лимите ниже.
    if HARNESS_SENDER=harness/demons/limit-watch.sh timeout 10 bash "$PROJECT_DIR/scripts/tg_send.sh" "Автопереход при лимите выключен: заведено аккаунтов — $n (нужно 2, чтобы при лимите работа шла на другом)" --вид авария >/dev/null 2>&1; then
        echo "$n" >"$mark"
    else
        say "о числе аккаунтов сказать не удалось"
    fi
}
accounts_note

# Транскрипт СМЕНЫ — тем же разрешателем, что у session-warden: каталог
# проекта в ~/.claude/projects, свежайший .jsonl с entrypoint cli.
PROJECTS_DIR="${CLAUDE_PROJECTS_DIR:-$HOME/.claude/projects}"
PROJECT_TRANSCRIPTS=""
for enc in "${PROJECT_DIR//\//-}" "$(printf '%s' "$PROJECT_DIR" | sed 's/[^a-zA-Z0-9]/-/g')"; do
    if [ -d "$PROJECTS_DIR/$enc" ]; then PROJECT_TRANSCRIPTS="$PROJECTS_DIR/$enc"; break; fi
done
[ -n "$PROJECT_TRANSCRIPTS" ] || { molchu "каталога транскриптов проекта нет"; : >"$HEARTBEAT_DIR/limit-watch"; exit 0; }

TRANSCRIPT=$(python3 "$PROJECT_DIR/scripts/stall-in-log.py" --shift-path "$PROJECT_TRANSCRIPTS" 2>/dev/null) || TRANSCRIPT=""
if [ -z "$TRANSCRIPT" ]; then
    # Для строки — свежайший файл каталога: он и есть тот «чужой журнал», который сторож судил бы без разрешателя.
    FRESHEST=$(find "$PROJECT_TRANSCRIPTS" -mindepth 1 -maxdepth 1 -name '*.jsonl' -type f \
               -printf '%T@ %p\n' 2>/dev/null | sort -nr | head -1 | cut -d' ' -f2- || true)
    molchu "смены в каталоге нет" "$FRESHEST"
    : >"$HEARTBEAT_DIR/limit-watch"; exit 0
fi

# Свежие транскрипты помощников: их отказ — тот же факт лимита (суд — ниже).
LIMIT_FRESH_MIN="${LIMIT_FRESH_MIN:-5}"
mapfile -d '' -t FRESH_HELPERS < <(find "${TRANSCRIPT%.jsonl}/subagents" -maxdepth 1 -name '*.jsonl' -type f \
    -mmin "-$LIMIT_FRESH_MIN" -print0 2>/dev/null)

# Печатает те из транскриптов, где судье лимита есть что судить. Судья читает хвост в четыре
# мегабайта каждую минуту, а отказов в нём почти никогда нет: помнится место, до которого он
# признал журнал чистым, и ему показывают только дописанное. Нашёл хоть что-то — место не
# сдвигается, и судит он сам, весь хвост. Не прочлась память, сменился судья или файл — заново.
limit_suspects() {  # $1 = файл памяти, $2 = судья лимита, $3 = транскрипт смены, дальше — помощники
    python3 - "$@" <<'PY'
import hashlib, importlib.machinery, importlib.util, json, os, sys
memory_path, judge_path, shift, *helpers = sys.argv[1:]
try:
    sys.path.insert(0, os.path.join(os.path.dirname(judge_path), "lib"))
    import append_reader
    loader = importlib.machinery.SourceFileLoader("limit_in_log", judge_path)
    judge = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
    loader.exec_module(judge)
    edition = hashlib.sha256(open(judge_path, "rb").read()).hexdigest() + f" {judge.ХВОСТ_БАЙТ}"
except Exception:
    print(shift, *helpers, sep="\n")      # стенд без библиотек или негодный судья: пусть судит сам
    sys.exit()
try:
    memory = json.load(open(memory_path, encoding="utf-8"))
    known = memory["marks"] if memory["edition"] == edition else {}
except (OSError, ValueError, KeyError, TypeError):
    known = {}


def clean(path, fresh):
    """Судья не нашёл в дописанном ни отказа, ни — у смены — заметки о лимите."""
    # Больше своего хвоста судья не смотрит: отказ, ушедший из хвоста, журнал не пачкает.
    added = b"\n".join([*fresh.lines, fresh.tail])[-judge.ХВОСТ_БАЙТ:]
    size = len(added)
    with os.fdopen(os.memfd_create("limit"), "wb") as part:
        part.write(added)
        part.flush()
        seen = f"/proc/self/fd/{part.fileno()}"
        return judge.минут_с_отказа(seen, size) is None and (
            path != shift or not judge._сигналы_журнала(seen, float("inf"), size)[0])


marks = {}
for path in (shift, *helpers):
    try:
        fresh = append_reader.appended(path, known.get(path))
        if clean(path, fresh):
            marks[path] = fresh.mark
            continue
    except Exception:
        pass                               # негодный транскрипт: отказ называет сам судья
    if path in known:
        marks[path] = known[path]
    print(path)
try:
    draft = f"{memory_path}.{os.getpid()}"
    json.dump({"edition": edition, "marks": marks}, open(draft, "w", encoding="utf-8"))
    os.replace(draft, memory_path)
except OSError:
    pass
PY
}
SUSPECTS=("$TRANSCRIPT" ${FRESH_HELPERS[@]+"${FRESH_HELPERS[@]}"})
# Упавший отбор — не «все чисты»: судятся все.
if FOUND=$(limit_suspects "$LOG_DIR/limit-watch.чисто.json" "$PROJECT_DIR/scripts/limit-in-log.py" "${SUSPECTS[@]}" 2>/dev/null); then
    mapfile -t SUSPECTS <<<"$FOUND"
fi
suspect() { local path; for path in ${SUSPECTS[@]+"${SUSPECTS[@]}"}; do [ "$path" != "$1" ] || return 0; done; return 1; }

# Имя метки знает ОДИН судья (scripts/limit_mark.py) — здесь его нет вовсе:
# имя, собранное в трёх местах, разъезжается молча (ревью 27.09, F-lim-05).
MARK="python3 $PROJECT_DIR/scripts/limit_mark.py"

# Факт берётся общим судьёй — тем же, что зовёт session-warden (limit_active):
# «<1>\t<сброс>\t<подъём>\t<был отказ 429>» либо пусто, когда лимит не держится.
# Чистый журнал без метки лимитом быть не может; метка — тоже признак, и с ней судят всегда.
LIMIT_JUDGE="" MARK_STANDS=0
if $MARK --стоит-ли; then MARK_STANDS=1; fi
if [ "$MARK_STANDS" -eq 1 ] || suspect "$TRANSCRIPT"; then
    LIMIT_JUDGE=$(python3 "$PROJECT_DIR/scripts/limit-in-log.py" --действует "$TRANSCRIPT" --метка --с-отказом 2>/dev/null) || LIMIT_JUDGE=""
fi
: >"$HEARTBEAT_DIR/limit-watch"

# Пауза владельца гасит и этот прибор: он шлёт владельцу «работа встала» и
# «работа возобновилась», а на паузе стоять — норма, а не беда.
if python3 "$PROJECT_DIR/scripts/pause.py" --идёт-ли 2>/dev/null; then
    molchu "пауза владельца" "$TRANSCRIPT"
    exit 0
fi

# Вход сменили ПОСЛЕ метки лимита — метка говорила про старый аккаунт. Её снимает
# только ответ смены, а смену к ответу будит толчок, закрытый самой меткой
# (09.11.2026): круг разрывается здесь, молча — владелец сам сменил вход.
if [ "$MARK_STANDS" -eq 1 ] && $MARK --снять-после-входа --транскрипт "$TRANSCRIPT"; then
    say "вход сменили после метки лимита — метку снял"
    exit 0
fi
# Работа — тем же судьёй, что у десятиминутного сторожа (stall-in-log.py
# --работа): последний успешный ответ главной ИЛИ живого помощника. Прежде тут
# стоял mtime транскрипта, потом ответ одной главной: файл обновляет любая
# строка — отказ 429, пинок, — а главная, пока помощники работают, молчит.
# Улики: 26.09.2026 «простой 0 мин» при стоящей работе; 25.10.2026 лимит
# обновился, помощник работал, а сторож считал смену молчащей.
#
# Судья не ответил (код 1: успешных ответов нет вовсе) — работа НЕ доказана:
# ставим заведомо большое число вместо тихого нуля, который означал бы «только
# что работала». Любой иной код (отказ реестра, сбой прибора) — судим по главной,
# как сторож сессий.
LIMIT_SAY_MIN="${LIMIT_SAY_MIN:-3}"
JUDGE_RC=0
JUDGE_OUT=$(python3 "$PROJECT_DIR/scripts/stall-in-log.py" --работа "$TRANSCRIPT" 2>"$LOG_DIR/limit-watch.judge.err") || JUDGE_RC=$?
if [ "$JUDGE_RC" -ne 0 ]; then
    # Любой отказ судьи (реестр — код 3, сбой прибора — трассировка) судится по
    # главной, как у сторожа сессий: иначе падающий судья держит метку вечно.
    say "судья работы не ответил (код $JUDGE_RC): $(head -c 300 "$LOG_DIR/limit-watch.judge.err") — сужу по главной сессии"
    WORK_AGE_MIN=$(python3 "$PROJECT_DIR/scripts/stall-in-log.py" "$TRANSCRIPT" 2>/dev/null || true)
else
    # Без exit: awk, закрывший трубу раньше printf, ронял обход по set -e и pipefail.
    WORK_AGE_MIN=$(printf '%s\n' "$JUDGE_OUT" | awk -F'\t' '$1 == "работа_мин" { print $2 }')
fi
[ -n "$WORK_AGE_MIN" ] || WORK_AGE_MIN=10080

# Лимит держится, пока впереди названный срок (судья); без срока — прежнее
# правило: отказ моложе LIMIT_FRESH_MIN. Работу помощника после старого отказа
# без срока судья главной не видит, и «держится» по нему гасило бы возобновление.
LIMIT_MIN=""
if suspect "$TRANSCRIPT"; then LIMIT_MIN=$(python3 "$PROJECT_DIR/scripts/limit-in-log.py" "$TRANSCRIPT" 2>/dev/null || true); fi
SVEZHIJ_OTKAZ=0
[ -n "$LIMIT_MIN" ] && [ "$LIMIT_MIN" -le "$LIMIT_FRESH_MIN" ] && SVEZHIJ_OTKAZ=1
OTKAZ_BYL=$SVEZHIJ_OTKAZ
# Помощники смены идут тем же аккаунтом, а главная, пока ждёт их, молчит: отказ 429
# помощника — тот же факт лимита. Судятся только транскрипты, тронутые за окно свежести,
# и все одним запуском судьи: помощников за смену десятки.
HELPER_LIMIT_MIN=""
SUSPECT_HELPERS=()
for path in ${FRESH_HELPERS[@]+"${FRESH_HELPERS[@]}"}; do if suspect "$path"; then SUSPECT_HELPERS+=("$path"); fi; done
if [ "${#SUSPECT_HELPERS[@]}" -gt 0 ]; then
    HELPER_LIMIT_MIN=$(python3 "$PROJECT_DIR/scripts/limit-in-log.py" --свежайший "${SUSPECT_HELPERS[@]}" 2>/dev/null) || HELPER_LIMIT_MIN=""
fi
if [ -n "$HELPER_LIMIT_MIN" ] && [ "$HELPER_LIMIT_MIN" -le "$LIMIT_FRESH_MIN" ]; then
    SVEZHIJ_OTKAZ=1; OTKAZ_BYL=1
    if [ -z "$LIMIT_MIN" ] || [ "$HELPER_LIMIT_MIN" -lt "$LIMIT_MIN" ]; then LIMIT_MIN=$HELPER_LIMIT_MIN; fi
fi
if [ -n "$(printf '%s' "$LIMIT_JUDGE" | cut -f2)" ]; then
    SVEZHIJ_OTKAZ=1
    [ "$(printf '%s' "$LIMIT_JUDGE" | cut -f4)" = 1 ] && OTKAZ_BYL=1
fi

# ── возобновление: тоже СРАЗУ, а не на ближайшем десятиминутном обходе ──────
# Симметрия обязательна: сказать «работа встала» за минуту и молчать десять
# минут о том, что она пошла, — значит держать владельца в тревоге дольше,
# чем длился простой. Метка общая, поэтому дважды о возобновлении не скажут:
# кто первый её снял, тот и говорит.
#
# НО свежесть транскрипта сама по себе возобновлением НЕ является: пока сессия
# стоит в лимите, каждая её попытка дописывает в журнал запись об ОТКАЗЕ и
# обновляет mtime файла. 13.09.2026 это дало владельцу цикл сообщений
# «встала → возобновилась → встала» с простоем «0 мин», и он написал: «Не
# верно определяет что работа вознобновилась и шлёт мне эти сообщения пока
# она стоит… Зачем мне этот спам». Тот же класс, что и
# [[api-failures-counted-as-work]]: отказ выглядит работой, только смотрели
# тогда на записи, а здесь — на время файла.
#
# Поэтому возобновление требует ДВУХ условий: журнал свеж И свежего отказа в
# нём нет.
if $MARK --стоит-ли && [ "$WORK_AGE_MIN" -lt "$LIMIT_SAY_MIN" ] \
   && [ "$SVEZHIJ_OTKAZ" -eq 0 ]; then
    # Метку читает, снимает и облекает в слова ОДИН судья — limit_mark.py.
    # 27.09.2026 знание о её двух полях жило в двух демонах, и этот писал одно
    # поле вместо двух: повод терялся, а читатель по отсутствующему полю
    # утверждал «признака лимита не было» сразу после «упёрся в лимит».
    SNYATO=$(python3 "$PROJECT_DIR/scripts/limit_mark.py" --снять --транскрипт "$TRANSCRIPT" 2>/dev/null) || SNYATO=""
    # Пусто — метки не было или судья не ответил. Своей вести здесь нет и быть
    # не должно: четвёртая формулировка вне судьи — это четвёртый источник
    # правды (ревью 27.09, F-lim-07), а «возобновилась» без метки — дубль с
    # ложным «0 мин» (F-lim-03).
    if [ -z "$SNYATO" ]; then
        say "метку снять не вышло или её не было — о возобновлении молчу"
        exit 0
    fi
    # Лимит снят: ночной devmap-selfheal, упёршийся в него, оставил флаг — заходим
    # ещё раз сейчас, а не через сутки. Флаг снимается ДО запуска: иначе следующий обход дал бы
    # второй прогон. 9>&- — дескриптор лока сторожа демону не отдаётся.
    RETRY_FLAG="$LOG_DIR/devmap/retry-after-limit"
    if [ -e "$RETRY_FLAG" ]; then
        rm -f "$RETRY_FLAG"
        say "лимит снят — повторный заход devmap-selfheal"
        setsid nohup "$PROJECT_DIR/scripts/run-background.sh" devmap-selfheal -- bash "$PROJECT_DIR/harness/demons/devmap-selfheal.sh" \
            >>"$LOG_DIR/devmap-selfheal.log" 2>&1 9>&- </dev/null &
    fi
    DOWN_MIN=$(printf '%s' "$SNYATO" | cut -f1)
    POVOD=$(printf '%s' "$SNYATO" | cut -f2)
    VEST=$(printf '%s' "$SNYATO" | cut -f3)
    # Пустая весть — метка устарела (её ставила уже другая смена) или смена
    # стояла у приглашения без работы (повод blocked): не новость владельцу.
    if [ -z "$VEST" ]; then
        say "весть пуста (простой ${DOWN_MIN:-?} мин, повод ${POVOD:-неизвестен}) — снял молча, владельцу не пишу"
        exit 0
    fi
    say "работа пошла снова (простой ${DOWN_MIN:-?} мин, повод ${POVOD:-неизвестен}) — говорю владельцу"
    # Снятие лимита весть о нём уже обещала — под капот; о немоте и отказе доступа
    # владельцу била тревога, и отбой обязан дойти туда же.
    VEST_KIND=авария
    [ "$POVOD" != limit ] || VEST_KIND=служебное
    HARNESS_SENDER=harness/demons/limit-watch.sh bash "$PROJECT_DIR/scripts/tg_send.sh" --несмотря-на-лимит \
        "$VEST Продолжаю с того места, где остановился." --вид "$VEST_KIND" \
        >/dev/null 2>&1 || say "о возобновлении сказать не удалось"
    exit 0
fi

# ── подъём РОВНО в момент обновления ───────────────────────────────────────
# Владелец 17.10.2026: «дернуть он должен ровно в тот момент когда лимит
# обновится, чтобы работа началась прям сразу. Ну пусть там с задержкой в 10
# секунд, на всякий случай, вдруг там рассинхрон будет небольшой».
#
# Раньше смену будил только десятиминутный session-warden, и его пинок приходил
# когда угодно в пределах десяти минут после обновления. Час обновления лежит В
# МЕТКЕ числом, поэтому ждать обхода незачем: ежеминутный сторож досыпает до
# этой секунды сам.
#
# ПИНОК ОДИН НА ОДИН СБРОС, и это не кулдаун по времени. Час приходит из ЧУЖОГО
# поля (resetsAt печатает CLI), и ревью 17.10.2026 замерило цену ошибки в нём:
# час в прошлом давал пинок каждые десять минут в ЖИВОЙ лимит — тридцать за
# окно, каждый ценой полного шага агента, — и писал в журнал «лимит обновился»
# про сброс суточной давности. Поэтому в метке пинка лежит САМО ЧИСЛО сброса:
# тот же сброс второй раз не будит, а новый сброс (новый лимит) будит снова.
# Предохранитель от часа «завтра» остаётся у десятиминутного сторожа: у него
# есть LIMIT_KICK_MAX_MIN, который будит смену в любом случае.
LIMIT_KICK_DELAY_SEC="${LIMIT_KICK_DELAY_SEC:-10}"
LIMIT_SAY_MIN="${LIMIT_SAY_MIN:-3}"
if $MARK --стоит-ли; then
    SBROS_STOYASHCHEJ=$(python3 "$PROJECT_DIR/scripts/limit_mark.py" --сброс-стоящей 2>/dev/null) || SBROS_STOYASHCHEJ=""
    KICK_DONE="$LOG_DIR/лимит-подписки.пинок-сброса"
    SBROS_RAZBUZHEN=$(cat "$KICK_DONE" 2>/dev/null || true)
    if [ -n "$SBROS_STOYASHCHEJ" ] && [ "$SBROS_RAZBUZHEN" != "$SBROS_STOYASHCHEJ" ]; then
        SEJCHAS=$(date +%s)
        ZHDAT=$(( SBROS_STOYASHCHEJ + LIMIT_KICK_DELAY_SEC - SEJCHAS ))
        if [ "$ZHDAT" -gt 70 ]; then
            : # до обновления далеко — панель не трогаем: пинок стоит полного шага агента
        elif [ "$WORK_AGE_MIN" -lt "$LIMIT_SAY_MIN" ]; then
            # Смена уже пишет в журнал — будить нечего, и пинок перебил бы её ход.
            say "сброс прошёл, но смена работает (последний ответ ${WORK_AGE_MIN} мин назад) — не бужу"
            printf '%s' "$SBROS_STOYASHCHEJ" > "$KICK_DONE"
        else
            if weekly_window_holds "$SBROS_STOYASHCHEJ"; then
                say "окно seven_day держит дольше — на пятичасовой сброс не бужу"
                printf '%s' "$SBROS_STOYASHCHEJ" > "$KICK_DONE"
            else
                # Доспать до самой секунды обновления: обход приходит в начале
                # минуты, а сброс может быть в её середине.
                [ "$ZHDAT" -gt 0 ] && sleep "$ZHDAT"
                printf '%s' "$SBROS_STOYASHCHEJ" > "$KICK_DONE"
                # Сначала дверь: текущий аккаунт мог не освободиться, и пинок в
                # живой лимит стоит полного шага агента. Код 1 (текущий свободен),
                # 2 и сбой двери — прежний пинок; остальные коды будить не велят.
                auto_perehod
                case "$AUTO_RC" in
                    0|4|5|6)
                        say "авто: пинка нет — переход или лимит ведёт дверь (код $AUTO_RC)"
                        exit 0 ;;
                esac
                date +%s > "$LOG_DIR/лимит-подписки.пинок"   # общая метка кулдауна сторожей
                # Пинок НЕ поручает говорить владельцу: о возобновлении скажет тот,
                # кто снимет метку, а первое слово смены дверь всё равно придержит,
                # пока метка стоит (ревью 17.10.2026).
                if pane_kick_service "[сторож лимита] Лимит подписки обновился — продолжай текущий шаг с того места, где он оборвался: сверься с STATE.md и docs/handover/ и проверь \$LOG_DIR/inbox/."; then
                    say "пинок отдан: сброс $SBROS_STOYASHCHEJ, ждали ${ZHDAT}с, смена молчала ${WORK_AGE_MIN} мин"
                else
                    say "пора будить (сброс $SBROS_STOYASHCHEJ), но пинок не отдан: ${PANE_REFUSAL:-причина не названа}"
                fi
            fi
        fi
    fi
fi

# ── упреждение по проценту окна (спека §7, решение В-1) ─────────────────────
# Строка состояния пишет снимок лимитов ключа смены. Окно дошло до LIMIT_PREPARE_PCT —
# каждой смене один раз на сброс говорят обновить STATE.md и передачу, пока она может писать, а
# дверь заранее выбирает кандидата (--готовность: ни запуска, ни перехода, ни вести).
# Переход заранее (--авто --заранее) — с LIMIT_SWITCH_AHEAD_PCT; 101 его выключает.
# Снимок старше десяти минут или старше старта смены несёт проценты прежнего ключа.
# Запись чужой сессии — тоже: дорабатывающая на прежнем аккаунте пишет в тот же файл.
# Строка метки — «<resets_at> <sid>»: преемник на том же окне о подготовленном переходе не
# знает. Строки всех смен окна, а не последней: старая смена, дорабатывая, снова становится
# свежейшей, и одна строка толкала бы обеих по очереди каждый обход.
PREPARE_MARK="$LOG_DIR/лимит-подписки.упреждение"
PREPARE_WHY="$LOG_DIR/limit-watch.упреждение-причина"

# Печатает «<ts снимка>\t<старт смены>\t<свой 1|0>\t<процент>\t<окно>\t<resets_at>»; процент, окно и
# сброс пусты, когда ни одно окно не дошло до порога. «Свой» — запись под sid транскрипта
# смены; есть лишь чужие — «0 0 0». Нет файла, он битый или прежнего формата — вывода нет.
prepare_snapshot() {  # $1 = файл снимка, $2 = транскрипт смены, $3 = порог
    python3 - "$1" "$2" "$3" <<'PY' 2>/dev/null
import datetime, json, os, sys
снимок, транскрипт, порог = sys.argv[1], sys.argv[2], float(sys.argv[3])
сессии = json.load(open(снимок, encoding="utf-8"))["sessions"]
данные = сессии.get(os.path.basename(транскрипт).removesuffix(".jsonl"))
if данные is None:
    print(0, 0, 0, sep="\t")
    sys.exit()
окна = []
for ключ, метка in (("five_hour", "5ч"), ("seven_day", "7д")):
    ячейка = (данные.get("rate_limits") or {}).get(ключ) or {}
    if ячейка.get("used_percentage") is not None and ячейка.get("resets_at"):
        окна.append((float(ячейка["used_percentage"]), метка, int(ячейка["resets_at"])))
старт = 0
for строка in open(транскрипт, encoding="utf-8"):
    try:
        отметка = json.loads(строка).get("timestamp")
    except ValueError:
        continue
    if отметка:
        старт = int(datetime.datetime.fromisoformat(отметка.replace("Z", "+00:00")).timestamp())
        break
процент, метка, сброс = max(окна, default=(0.0, "", 0))
if процент < порог:
    процент, метка, сброс = "", "", ""
else:
    процент = f"{процент:g}"
print(int(данные["ts"]), старт, 1, процент, метка, сброс, sep="\t")
PY
}

prepare_why() {  # $1 = причина или пусто (чисто): строка в журнал — при смене причины
    local prev
    prev=$(cat "$PREPARE_WHY" 2>/dev/null || true)
    printf '%s\n' "$1" >"$PREPARE_WHY"
    [ -n "$1" ] && [ "$prev" != "$1" ] && say "упреждение: $1"
    return 0
}

# Текст толчка о переходе: $1 = код двери, $2 = её stdout. Кандидата без профилей и при отказе двери нет.
prepare_text() {
    local first
    first=$(printf '%s' "$2" | head -1)
    case "$1" in
        0) printf 'переход подготовлен на %s; при отказе 429 харнес переведёт сам, владельца не спрашивать' "$first" ;;
        4) printf '%s' "$first" ;;
        none) printf 'другого аккаунта нет — переход не подготовлен' ;;
        *) printf 'переход не подготовлен (дверь: код %s)' "$1" ;;
    esac
}

prepare_ahead() {
    local snap line SNAP_TS SHIFT_START OWN PCT WINDOW RESET told told_line left out="" rc=none errf
    snap="${HARNESS_PANEL_STATE:-$PANEL_STATE_DIR}/лимиты-подписки.json"
    line=$(prepare_snapshot "$snap" "$TRANSCRIPT" "${LIMIT_PREPARE_PCT:-90}") || line=""
    IFS=$'\t' read -r SNAP_TS SHIFT_START OWN PCT WINDOW RESET <<<"$line" || true
    if [ "$OWN" = 0 ]; then
        prepare_why "снимок не этой смены"
        return 0
    fi
    if [ -z "$SNAP_TS" ] || [ $(( $(date +%s) - SNAP_TS )) -gt 600 ] || ! [ "$SNAP_TS" -ge "$SHIFT_START" ]; then
        prepare_why "снимка лимитов нет или он старый"
        return 0
    fi
    prepare_why ""
    [ -n "$PCT" ] || return 0
    switch_ahead
    told=$(grep "^$RESET " "$PREPARE_MARK" 2>/dev/null || true)
    told_line="$RESET $(basename "$TRANSCRIPT" .jsonl)"
    grep -qxF -- "$told_line" <<<"$told" && return 0
    if [ -f "$PROFILES" ]; then
        # stdout двери — кандидат; stderr отдельно, только в журнал: предупреждение библиотеки не имя.
        errf=$(mktemp)
        rc=0
        out=$(python3 "$PROJECT_DIR/scripts/account-switch.py" --готовность --процент "$PCT" --окно "$WINDOW" --сброс "$RESET" 2>"$errf") || rc=$?
        case "$rc" in 0|4) ;; *) say "упреждение: дверь готовности ответила кодом $rc: $(printf '%s %s' "$out" "$(cat "$errf")" | tr '\n' ' ' | head -c 300)" ;; esac
        rm -f "$errf"
    fi
    left=$(( RESET - $(date +%s) )); [ "$left" -gt 0 ] || left=0
    left="$(( left / 3600 )) ч $(( left % 3600 / 60 )) мин"
    # Метка — после отданного толчка: отказ панели повторится следующим обходом.
    if pane_kick_service "[сторож лимита] окно аккаунта $PCT %, до сброса $left: обнови STATE.md и передачу сейчас, пока можешь писать; $(prepare_text "$rc" "$out")"; then
        printf '%s\n' ${told:+"$told"} "$told_line" >"$PREPARE_MARK"
        say "упреждение: окно $WINDOW $PCT %, сброс $RESET, смене сказано (дверь: код $rc)"
    else
        say "упреждение: окно $WINDOW $PCT %, толчок не отдан: ${PANE_REFUSAL:-причина не названа}"
    fi
}

# Переход заранее: окно дошло до LIMIT_SWITCH_AHEAD_PCT — дверь переводит смену, не дожидаясь
# отказа 429. Зовётся до метки толчка: толчок отдаётся на меньшем проценте, и его метка не
# должна гасить переход. Вердикт «все в лимите» (2, 4) держит и здесь: иначе каждый обход —
# живые вызовы всех профилей. Вердикт 1 («текущий свободен») переходу заранее не указ.
# Умолчание 101 (выключено): слово владельца 04.12 — переход только по факту лимита, аккаунт
# выкачивается до конца; обновление не трогает harness.conf копий, поэтому выключено в коде.
switch_ahead() {
    awk -v p="$PCT" -v a="${LIMIT_SWITCH_AHEAD_PCT:-101}" 'BEGIN { exit !(p >= a) }' || return 0
    local kod=""
    read -r _ kod _ 2>/dev/null <"$VERDIKT_FILE" || true
    if [ "$kod" != 1 ] && verdikt_derzhit; then return 0; fi
    auto_perehod --заранее --процент "$PCT" --окно "$WINDOW" --сброс "$RESET"
}
prepare_ahead || true

# Лимит должен ДЕРЖАТЬСЯ и быть доказан отказом: прошедший лимит («был час
# назад», а смена уже работает) поднял бы тревогу на ровном месте — сигнал без
# различения здорового и больного состояния (память: signal-without-distinction).
# Лимит основного аккаунта никто не замечает, когда он прошёл: дверь --авто
# действует, только если ТЕКУЩИЙ в лимите. Возврат на основной — раз в 10 минут:
# дверь делает живой вызов основного, а ответ ей нужен только при успехе.
# Звана ли в обходе --авто, не важно: переход заранее зовёт её каждый обход, пока
# панель отказывает толчку, и пропуск ради неё не вернул бы смену никогда.
go_home() {
    local mark="$LOG_DIR/limit-watch.домой" now
    [ -f "$PROFILES" ] || return 0
    now=$(date +%s)
    [ $(( now - $(stat -c %Y "$mark" 2>/dev/null || echo 0) )) -ge 600 ] || return 0
    echo "$now" >"$mark"
    python3 "$PROJECT_DIR/scripts/account-switch.py" --домой >/dev/null 2>&1 || true
}

[ "$OTKAZ_BYL" -eq 1 ] || { go_home; molchu "отказа 429 в журнале смены нет" "$TRANSCRIPT"; exit 0; }

# Свежий отказ — повод перейти на другой аккаунт сразу: смена, что ещё «работает»
# одним ответом в минуту, упрётся в тот же отказ, а порог молчания в 3 минуты —
# это лишние минуты простоя. Вердикт двери гасит повтор.
if verdikt_derzhit; then
    say "авто: вердикт двери ещё в силе ($(cat "$VERDIKT_FILE")) — дверь не зову, метки и вести нет"
    exit 0
fi
auto_perehod
case "$AUTO_RC" in
    0|5|1) say "авто: метки и вести о лимите нет (код $AUTO_RC)"; exit 0 ;;
    4|6)   say "авто: метку и весть сделала дверь (код $AUTO_RC)"; exit 0 ;;
esac

# Весть владельцу — только если смена МОЛЧИТ: отказ субагента при живой работе смены — не остановка.
[ "$WORK_AGE_MIN" -ge "$LIMIT_SAY_MIN" ] || { molchu "отказ есть, смена работает" "$TRANSCRIPT"; exit 0; }
# if, а не «[ ... ] && exit 0»: под set -e ложное условие в конце команды
# роняет скрипт — и сообщение владельцу не ушло бы НИКОГДА, ровно в том
# случае, ради которого этот сторож написан (память: падение-под-set-e-молчит).
# Повод пишется ВМЕСТЕ со временем и тем же судьёй, что читает: здесь он
# доказан свежим отказом 429, и потерять его — значит потом сказать владельцу
# «признака лимита не было» (его снимок 27.09.2026).
# Отказ судьи НЕ гасится: метка не поставлена — значит завтра же этот сторож
# скажет владельцу то же самое, и так каждую минуту. Ревью 27.09 (F-lim-01)
# воспроизвело это стендом без судьи: два сообщения за два обхода.
# Час обновления берётся ЧИСЛОМ из журнала (его печатает сам CLI полем
# resetsAt) и кладётся В МЕТКУ: слова владельцу собирает её судья, поэтому у
# двух сторожей не может быть двух разных первых сообщений. 17.10.2026 первым
# проснулся этот, ежеминутный, и владелец получил сообщение БЕЗ времени.
SBROS_UNIX=$(printf '%s' "$LIMIT_JUDGE" | cut -f2)
POSTAVLENO=0
python3 "$PROJECT_DIR/scripts/limit_mark.py" --поставить limit ${SBROS_UNIX:+--сброс "$SBROS_UNIX"} || POSTAVLENO=$?
if [ "$POSTAVLENO" -eq 1 ]; then
    molchu "метка лимита уже стоит — о лимите сказано" "$TRANSCRIPT"
    exit 0        # метка уже стоит — о лимите сказано, повторять нечего
fi
if [ "$POSTAVLENO" -ne 0 ]; then
    say "метку лимита поставить не вышло (код $POSTAVLENO) — владельцу не пишу: иначе скажу то же самое через минуту"
    exit 1
fi
say "лимит доказан: отказ 429 ${LIMIT_MIN:-давно} мин назад, смена молчит ${WORK_AGE_MIN} мин, сброс ${SBROS_UNIX:-неизвестен} — говорю владельцу"
# Слова — у судьи метки: владельцу нужен час обновления, а не признак отказа.
# Ключ «--несмотря-на-лимит» обязателен: метка уже стоит, и дверь канала
# придержала бы ровно то единственное сообщение, которое владелец ждёт.
VEST_O_LIMITE=$(python3 "$PROJECT_DIR/scripts/limit_mark.py" --весть-о-лимите 2>/dev/null) \
    || VEST_O_LIMITE="Упёрся в лимит подписки. Продолжу сам, как только он обновится."
HARNESS_SENDER=harness/demons/limit-watch.sh bash "$PROJECT_DIR/scripts/tg_send.sh" --несмотря-на-лимит "$VEST_O_LIMITE" --вид авария \
    >/dev/null 2>&1 || say "о лимите сказать не удалось"
