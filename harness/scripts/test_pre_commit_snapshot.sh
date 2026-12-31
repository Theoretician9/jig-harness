#!/usr/bin/env bash
# Проба: pre-commit судит СОСТАВ коммита (снимок индекса), а не рабочее дерево.
#
# Откуда взята. Рабочее дерево общее для всех исполнителей, а гейты, обходящие
# диск (check-event-writers.py — os.walk, check-external-callers.py — файлы по
# пути), судили чужие незакоммиченные файлы. 02.11.2026 демон «память в гит»
# шесть раз подряд получил «GATE FAIL: писатели_журналов» из-за чужого файла
# вне git, которого в его коммите не было.
#
# Стенд: клон проекта в mktemp, своя установка (HARNESS_INSTALL_CONF: PROJECT_DIR,
# LOG_DIR, STATE_DIR — стенд), свои crontab/systemctl/sudo на PATH: внешние
# вызовы судят только строки стенда, боевые расписания и службы не участвуют.
# Хук — живой pre-commit стенда, коммиты — настоящие `git commit`.
#
# Каждому «не краснит» дан парный «краснит»: снимок, который ничего не судит,
# прошёл бы все «не краснит», а гейт по диску — все «краснит» с диском.
# Поэтому есть случаи, где индекс и диск РАСХОДЯТСЯ в обе стороны.
#
# Пакет стенда — свой репозиторий $T/pkg, его называет HARNESS_STARTER (тот же
# искатель пакета, что ведёт поезд на срез). На время каждого коммита стенд кладёт в
# него двойников файлов харнеса из индекса: package_sync зелёный по построению,
# как библиотека_процессов. После коммита пакет пуст: гейты, обходящие пакет
# (check-config-loading.py), иначе судили бы двойника отвергнутого коммита. С живым пакетом стенд краснел на собственных файлах
# (stray_writer.py, probe_clean.py — в живом пакете их нет и быть не должно).
#
# Коммит с полным набором гейтов идёт минуты, а коммитов здесь четыре десятка: целиком пробу никто бы
# не звал. Раздел гонит только гейты, о которых он (gates_only), дверью самого
# хука — ключом PRE_COMMIT_HERE_ONLY паспорта СТЕНДА; у живого коммита паспорт свой, и дверь его не
# касается. Полным набором идут контроль, свалка чужого мусора и оба прошедших коммита отката.
#
#   bash scripts/test_pre_commit_snapshot.sh [--узкие | --полные] [--шард i/N | --раздел имя] [--список]
# Обе половины шардами гонит очередь слияния, когда задет сам хук или его гейты; врозь они потому, что
# полный раздел идёт минуты и занимает шард один. Раздел — для записи мутации. Каждый начинает с
# базового коммита стенда и от соседей не зависит.
#
# Двери мутаций: PRE_COMMIT_GATE_UNDER_TEST — хук, EVENT_WRITERS_UNDER_TEST и
# EXTERNAL_CALLERS_UNDER_TEST — гейты; копии кладутся в стенд вместо боевых.
set -uo pipefail
export LC_ALL=C.UTF-8

# Порядок — это деление: раздел номер k идёт в шард k % N + 1. Узкие стоят тройками, чтобы три шарда
# вышли равными по времени: самые долгие — stray, imports и journals.
FULL_SECTIONS=(control litter rollback_clean rollback_registry)
NARROW_SECTIONS=(stray imports journals
                 map callers map_writers
                 function_order config_loading product_name
                 hygiene debt seeds
                 snapshot_failure owner_waits)
SECTIONS=("${FULL_SECTIONS[@]}" "${NARROW_SECTIONS[@]}")
case "${1:-}" in
    --узкие) SECTIONS=("${NARROW_SECTIONS[@]}"); shift ;;
    --полные) SECTIONS=("${FULL_SECTIONS[@]}"); shift ;;
esac
RUN=("${SECTIONS[@]}")
case "${1:-}" in
    --шард)
        [[ "${2:-}" =~ ^([0-9]+)/([0-9]+)$ ]] && [ "${BASH_REMATCH[1]}" -ge 1 ] \
            && [ "${BASH_REMATCH[1]}" -le "${BASH_REMATCH[2]}" ] \
            || { echo "--шард ${2:-}: нужен вид i/N, 1 <= i <= N" >&2; exit 2; }
        RUN=()
        for k in "${!SECTIONS[@]}"; do
            [ $(( k % BASH_REMATCH[2] + 1 )) != "${BASH_REMATCH[1]}" ] || RUN+=("${SECTIONS[k]}")
        done
        shift 2 ;;
    --раздел)
        [[ -n "${2:-}" && " ${SECTIONS[*]} " == *" $2 "* ]] || { echo "--раздел ${2:-}: такого раздела нет" >&2; exit 2; }
        RUN=("$2"); shift 2 ;;
esac
[ "${#RUN[@]}" -gt 0 ] || { echo "в этом шарде нет ни одного раздела" >&2; exit 2; }
case "${1:-}" in ''|--список) ;; *) echo "довод $1 неизвестен или стоит не на месте" >&2; exit 2 ;; esac
[ "${1:-}" != --список ] || { printf '%s\n' "${RUN[@]}"; exit 0; }

HERE="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")" && pwd)"
GATE="${PRE_COMMIT_GATE_UNDER_TEST:-$HERE/pre-commit-gate.sh}"
WRITERS="${EVENT_WRITERS_UNDER_TEST:-$HERE/check-event-writers.py}"
CALLERS="${EXTERNAL_CALLERS_UNDER_TEST:-$HERE/check-external-callers.py}"

# Источник клона — дерево проекта. В пакете скрипт лежит в harness/scripts/,
# и раскладка там другая: тогда клонируется проект из паспорта установки.
SRC="$(git -C "$HERE" rev-parse --show-toplevel 2>/dev/null)"
if [ ! -f "$SRC/scripts/pre-commit-gate.sh" ]; then
    # shellcheck disable=SC1091
    source "$HERE/lib/config.sh"
    SRC="$(konf_iz_fajla PROJECT_DIR)"
fi
[ -f "$SRC/scripts/pre-commit-gate.sh" ] || { echo "ПЛОХО: нет дерева проекта для клона ($SRC)"; echo "ИТОГ: путей 1, неудач 1"; exit 1; }

T="$(mktemp -d -t proba-precommit-snapshot-XXXXXX)"
trap 'rm -rf "$T"' EXIT
S="$T/repo"

fails=0; total=0
case_check() {  # имя, условие (код 0 — прошло)
    total=$((total + 1))
    if [ "$2" = 0 ]; then echo "  ок    $1"; else echo "  ПЛОХО $1"; fails=$((fails + 1)); fi
}

# inbox обязателен: без него хук под pipefail выходит кодом 1 уже после
# «все гейты пройдены» (find по несуществующему каталогу).
mkdir -p "$T/log/inbox" "$T/state" "$T/secrets" "$T/bin"
stand_passport() {  # [гейты, которые хук НЕ гонит]
    cat > "$T/install.conf" <<EOF
PROJECT_DIR="$S"
LOG_DIR="$T/log"
STATE_DIR="$T/state"
SECRETS_DIR="$T/secrets"
PRE_COMMIT_HERE_ONLY="$*"
EOF
}
stand_passport
export HARNESS_INSTALL_CONF="$T/install.conf"
# Список негонимых гейтов хук берёт из паспорта двери, а не из HARNESS_INSTALL_CONF.
export HARNESS_DOOR_STAND_HOME="$T"
# Место тяжёлого пула держит тот, кто зовёт пробу: коммит стенда своего не ждёт и на runner не едет.
export HEAVY_SLOT_HELD=1
unset PROJECT_DIR LOG_DIR STATE_DIR SECRETS_DIR HEARTBEAT_DIR PANEL_STATE_DIR INSTALL_CONF GIT_INDEX_FILE \
      HARNESS_COMMIT_MAP_ONLY HARNESS_LAYOUT_COMMIT HARNESS_LAYOUT_ROLLBACK

# Подставные внешние вызывающие. crontab и список юнитов отдают строки стенда:
# их выводит stand_sources из библиотеки процессов клона, так что гейт
# библиотека_процессов зелёный по построению, а живой crontab не участвует.
# systemctl показывает работающую службу, только если стенд положил её путь в $T/stale.
cat > "$T/bin/crontab" <<EOF
#!/usr/bin/env bash
[ "\${1:-}" = "-l" ] && cat "$T/crontab.lines"
EOF
cat > "$T/bin/systemctl" <<EOF
#!/usr/bin/env bash
case "\$1" in
    list-unit-files) cat "$T/units.lines" ;;
    list-units) [ ! -s "$T/stale" ] || echo "harness-proba.service loaded active running proba" ;;
    show) [ -s "$T/stale" ] || exit 0
          echo "ActiveState=active"
          echo "ActiveEnterTimestamp=\$(date -d '-1 hour' '+%a %Y-%m-%d %H:%M:%S %Z')"
          echo "SubState=\$(cat "$T/substate" 2>/dev/null || echo running)"
          echo "ExecStart={ path=\$(cat "$T/stale") ; argv[]=\$(cat "$T/stale") ; }" ;;
esac
exit 0
EOF
printf '#!/usr/bin/env bash\nexit 1\n' > "$T/bin/sudo"
chmod +x "$T/bin/"*
export PATH="$T/bin:$PATH"

# Источники запуска стенда — из библиотеки процессов клона: строка крона на каждую
# крон-запись (путь — на клон), юниты служб и «состояние_из», git-хуки записей git-<хук>.
# Файл, который зовёт cron в случаях пробы (ext_target.sh), вносится в библиотеку
# клона своей записью: иначе он «без записи» и гейт библиотеки краснит каждый коммит.
stand_sources() {  # клон, каталог стенда
    python3 - "$1" "$2" <<'PY'
import json, sys
from pathlib import Path
import yaml
root, stand = Path(sys.argv[1]), Path(sys.argv[2])
lib = root / "harness/config/process-library.json"
sched = root / "harness/config/process-library.yaml"
data = json.loads(lib.read_text(encoding="utf-8"))
data["процессы"].append({"id": "proba-ext-target", "название": "цель крона стенда пробы",
                         "запуск": "крон", "статус": "работает", "файлы": ["scripts/ext_target.sh"]})
lib.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
text = sched.read_text(encoding="utf-8")
lines = text.splitlines(keepends=True)
heads = [i for i, line in enumerate(lines) if line.startswith("процессы:")]
assert len(heads) == 1, "в process-library.yaml нет единственного раздела «процессы:»"
lines.insert(heads[0] + 1, "  proba-ext-target:\n    запуск: крон\n    расписание: '*/5 * * * *'\n"
             "    команда: scripts/ext_target.sh\n")
text = "".join(lines)
assert "proba-ext-target" in (yaml.safe_load(text).get("процессы") or {})
sched.write_text(text, encoding="utf-8")
cron, units, hooks = [], [], []
for rec in data["процессы"]:
    if str(rec.get("статус", "")).startswith("снят"):
        continue
    own = [f for f in rec.get("файлы", []) if not f.startswith("/")]
    if rec.get("запуск") == "крон" and own:
        cron.append(f"*/5 * * * * {root}/{own[0]}")
    units += rec.get("юниты") or ([f"harness-{rec['id']}.service"] if rec.get("запуск") == "служба" else [])
    units += (rec.get("состояние_из") or {}).get("systemd") or []
    if rec.get("запуск") == "хук" and rec["id"].startswith("git-") and own:
        hooks.append(f"{rec['id'][4:]} {own[0]}")
assert cron and units and hooks, "библиотека клона не дала крона, юнитов или хуков"
(stand / "crontab.lines").write_text("\n".join(cron) + "\n", encoding="utf-8")
(stand / "units.lines").write_text("".join(f"{u} enabled enabled\n" for u in dict.fromkeys(units)), encoding="utf-8")
(stand / "hooks.lines").write_text("\n".join(hooks) + "\n", encoding="utf-8")
PY
}

# Клон несёт десятки тысяч неупакованных объектов проекта, а его gc.auto=0 не несёт: без ключа каждый
# коммит стенда пускал бы фоном полную переупаковку — она забирает ядра у шардов и пишет в уже удаляемый стенд.
git -c advice.detachedHead=false clone -q -c gc.auto=0 "$SRC" "$S" || { echo "ПЛОХО: клон не создан"; echo "ИТОГ: путей 1, неудач 1"; exit 1; }
g() { git -C "$S" -c user.name=proba -c user.email=proba@stend -c core.quotepath=false "$@"; }
# Свой harness.conf стенда: копия шаблона из клона с выдуманным именем продукта.
# Живой /etc/harness/harness.conf пробу не судит: на свежей копии у шаблона
# PRODUCT_DIR и PRODUCT_ALIASES пусты, и раздел 12 краснел без всякой поломки.
# HARNESS_CONF читают и хук стенда, и гейты, и сама проба.
g show HEAD:harness/config/harness.conf | sed 's/^PRODUCT_ALIASES=.*/PRODUCT_ALIASES="probeprodukt"/' > "$T/harness.conf"
grep -q '^PRODUCT_ALIASES="probeprodukt"$' "$T/harness.conf" || { echo "ПЛОХО: в шаблоне нет PRODUCT_ALIASES"; echo "ИТОГ: путей 1, неудач 1"; exit 1; }
# Архив отката дверь берёт только из каталога копий.
echo "BACKUP_DIR=\"$T/копии\"" >> "$T/harness.conf"
export HARNESS_CONF="$T/harness.conf"
# Свой слой процессов копии пробу не судит: крона для его записей в стенде нет — гейт красил бы каждый коммит.
export HARNESS_PROCESS_LIBRARY_LOCAL="$T/нет-слоя.json"
cp "$GATE" "$S/scripts/pre-commit-gate.sh"
cp "$WRITERS" "$S/scripts/check-event-writers.py"
cp "$CALLERS" "$S/scripts/check-external-callers.py"
cp -r "$HERE/lib/." "$S/scripts/lib/"
rm -rf "$S/scripts/lib/__pycache__"
printf '#!/usr/bin/env bash\necho цель\n' > "$S/scripts/ext_target.sh"
chmod +x "$S/scripts/ext_target.sh"
echo "заметка 0" > "$S/probe-note.txt"
# Отслеживаемые файлы для случаев «чужая неиндексированная правка»: импорты и харнес_не_чист.
printf 'x = 1\n' > "$S/scripts/probe_import.py"
printf 'x = 1\n' > "$S/scripts/probe_clean.py"
stand_sources "$S" "$T" || { echo "ПЛОХО: источники стенда не выведены из библиотеки"; echo "ИТОГ: путей 1, неудач 1"; exit 1; }
# Запись стенда в библиотеке процессов сдвигает страницу архитектуры: без пересборки её гейт красил бы
# каждый коммит, задевший реестр, и коммит отката в разделе 12в.
python3 "$S/scripts/build-architecture-page.py" > /dev/null || { echo "ПЛОХО: страница архитектуры стенда не собрана"; echo "ИТОГ: путей 1, неудач 1"; exit 1; }
# Строка журнала правок пакета за сегодня: без неё package_sync краснел бы в день,
# когда в дереве проекта ещё нет записи за число прогона.
printf '| %s | стенд пробы | доказано здесь |\n' "$(date +%d.%m)" >> "$S/docs/ИЗМЕНЕНИЯ-ПАКЕТА.md"
g add -A && g commit -q --no-verify -m "стенд" || { echo "ПЛОХО: коммит стенда"; echo "ИТОГ: путей 1, неудач 1"; exit 1; }
# Git-хуки — те, что называет библиотека (записи git-<хук>), симлинками, как в живом проекте.
while read -r hook file; do
    ln -sf "../../$file" "$S/.git/hooks/$hook"
done < "$T/hooks.lines"
[ -x "$S/.git/hooks/pre-commit" ] || { echo "ПЛОХО: библиотека клона не назвала хук pre-commit"; echo "ИТОГ: путей 1, неудач 1"; exit 1; }
BASE_REV="$(g rev-parse HEAD)"

PKG="$T/pkg"
pg() { git -C "$PKG" -c user.name=proba -c user.email=proba@stend "$@"; }
git init -q "$PKG" && pg commit -q --allow-empty -m "пакет стенда" \
    || { echo "ПЛОХО: пакет стенда не создан"; echo "ИТОГ: путей 1, неудач 1"; exit 1; }
export HARNESS_STARTER="$PKG"
# Двойники файлов харнеса из индекса стенда — в пакет стенда, коммитом пакета
# (незакоммиченного двойника гейт отвергает).
# Карта путей — из compare-with-package.py клона: та же, по которой судит гейт.
pkg_mirror_index() {
    python3 - "$S" "$PKG" <<'PY'
import importlib.util, subprocess, sys
from pathlib import Path
root, pkg = Path(sys.argv[1]), Path(sys.argv[2])
spec = importlib.util.spec_from_file_location("cmp", root / "scripts/compare-with-package.py")
cmp = importlib.util.module_from_spec(spec); spec.loader.exec_module(cmp)
names = subprocess.run(["git", "-C", str(root), "diff", "--cached", "--name-only", "-z"],
                       capture_output=True, check=True).stdout.decode().split("\0")
for name in filter(None, names):
    twin = cmp.место_в_пакете(name)
    body = subprocess.run(["git", "-C", str(root), "show", f":{name}"], capture_output=True)
    if twin is None or body.returncode != 0:
        continue
    (pkg / twin).parent.mkdir(parents=True, exist_ok=True)
    (pkg / twin).write_bytes(body.stdout)
PY
    pg add -A && { pg diff --cached --quiet || pg commit -q -m "двойники"; }
}
pkg_clear() {
    pg rm -rq --ignore-unmatch -- . && { pg diff --cached --quiet || pg commit -q -m "пусто"; }
}

# Нарушитель — прямая дозапись в журнал мимо emit, файла нет ни в долге, ни в реестре.
STRAY="scripts/hooks/stray_writer.py"
stray_text() {
    printf '%s\n' '"""Чужой писатель журнала мимо emit."""' \
        'with open("/var/log/harness/stray-probe.jsonl", "a") as fh:' \
        '    fh.write("{}\n")'
}
CLEAN_TEXT='"""Тот же файл без записи в журнал."""'

# Имена гейтов — разбором хука: новый гейт сам попадает в список негонимых узкого раздела.
mapfile -t NAMED_GATES < <(grep -oE '^[[:space:]]*гейт "[^"$]+"' "$GATE" | cut -d'"' -f2 | grep -v '^проба-' | sort -u)
[ "${#NAMED_GATES[@]}" -gt 10 ] || { echo "ПЛОХО: разбор хука дал гейтов ${#NAMED_GATES[@]}"; echo "ИТОГ: путей 1, неудач 1"; exit 1; }
FULL=1
gates_only() {  # имена гейтов раздела; секреты, гигиена и имя продукта идут всегда
    local name skip=()
    for name in "$@"; do
        [[ " ${NAMED_GATES[*]} " == *" $name "* ]] || case_check "гейт $name есть в хуке" 1
    done
    for name in "${NAMED_GATES[@]}"; do
        [[ " $* " == *" $name "* ]] || skip+=("$name")
    done
    FULL=0
    stand_passport "${skip[@]}"
}
gates_all() { FULL=1; stand_passport; }

n=0
OUT=""; RC=0
# Коммит заметки. «-o» — режим демона памяти: git собирает ВРЕМЕННЫЙ индекс,
# и хук обязан судить его, а не общий .git/index.
commit_note() {  # [-o] — только заметка
    n=$((n + 1))
    echo "заметка $n" > "$S/probe-note.txt"
    if [ "${1:-}" = "-o" ]; then
        OUT="$(g commit -m "заметка $n" -o probe-note.txt 2>&1)"; RC=$?
    else
        g add probe-note.txt
        # Двойников в пакете судит package_sync: без него их не нужно.
        [ "$FULL" = 0 ] || pkg_mirror_index
        OUT="$(g commit -m "заметка $n" 2>&1)"; RC=$?
        [ "$FULL" = 0 ] || pkg_clear
    fi
}
passed() {  # коммит прошёл: код 0, хук дошёл до конца, HEAD — эта заметка
    [ "$RC" = 0 ] && grep -q 'все гейты пройдены' <<< "$OUT" \
        && [ "$(g log -1 --format=%s)" = "заметка $n" ]
}
failed_on() {  # $1 — гейт: коммит отменён именно им
    [ "$RC" != 0 ] && grep -qF "GATE FAIL: $1" <<< "$OUT" \
        && [ "$(g log -1 --format=%s)" != "заметка $n" ]
}
refused_with() {  # $1 — гейт, $2 — что хук сказал об архиве отката, [$3 — слова самого гейта]
    # Красный один и тот же и от чужого архива, и от своего без отката вовсе: судится причина.
    failed_on "$1" && grep -qxF "[pre-commit] $2" <<< "$OUT" && grep -qF -- "${3:-}" <<< "$OUT"
}
show_fail() {  # у неудачи — причина из вывода хука, иначе хвост вывода
    [ "$1" = 0 ] && return
    { grep -E 'GATE FAIL|КРАСНЫЙ|СЛОМАНЫ|работает на старом|отката' <<< "$OUT" || tail -4 <<< "$OUT"; } \
        | head -5 | sed 's/^/        /'
    echo "        (код $RC, HEAD: $(g log -1 --format=%s))"
}
check() {  # имя, условие
    case_check "$1" "$2"; show_fail "$2"
}
unstage_all() { g reset -q 2>/dev/null; }
# Дыра пропускает нарушителя в HEAD стенда; без отката следующий гейт
# краснел бы на чужом нарушении, а не на своём.
back_to_base() {  # пути — к виду базового коммита стенда, проскочившее откатить коммитом
    unstage_all
    local p
    for p in "$@"; do
        if g cat-file -e "$BASE_REV:$p" 2>/dev/null; then g show "$BASE_REV:$p" > "$S/$p"; else rm -f "$S/$p"; fi
        g add -A -- "$p" 2>/dev/null
    done
    g diff --cached --quiet || g commit -q --no-verify -m "стенд: откат пробы"
}
restore_target() {  # файл из HEAD вместе с битом исполнения, иначе git видит правку режима
    g show HEAD:scripts/ext_target.sh > "$S/scripts/ext_target.sh"
    chmod +x "$S/scripts/ext_target.sh"
}

# ── общее для разделов: имя продукта, журнал отката, карта с длинным summary ──
PURE="scripts/probe_clean.py"
# Имя продукта — из тех же данных, что читает гейт: литерал в харнесе сам
# был бы нарушением.
PRODUCT="$(python3 - "$S/scripts/check-harness-clean.py" "$T/harness.conf" <<'PY'
import importlib.util, sys
spec = importlib.util.spec_from_file_location("clean", sys.argv[1])
clean = importlib.util.module_from_spec(spec); spec.loader.exec_module(clean)
print((clean.имена_продукта(sys.argv[2]) or [""])[0])
PY
)"
ROLLBACK_ARCH="$T/копии/раскладка/стенд-20261209-101010-1-откат"
NOT_ROLLBACK="$T/копии/раскладка/стенд-20261209-101010-2"
mkdir -p "$ROLLBACK_ARCH" "$NOT_ROLLBACK"
rollback_journal() {  # каталог, режим, пути...
    local dir="$1" mode="$2" p; shift 2
    { printf '# прогон 7 %s план=%s перекрыть=0\n' "$mode" "$#"
      for p in "$@"; do
          printf 'возвращён\t-\t%s\t%s\nготово\t-\t-\t%s\n' "$(printf '%040d' 0)" "$p" "$p"
      done
      printf 'итог\t-\t-\t%s\n' "$#"; } > "$dir/journal.tsv"
}
long_summary_on_disk() {  # карточка длиннее потолка summary — только на диске
    python3 - "$S" <<'PY'
import importlib.util, re, sys
root = sys.argv[1]
spec = importlib.util.spec_from_file_location("weed", root + "/scripts/weed-the-map.py")
weed = importlib.util.module_from_spec(spec); spec.loader.exec_module(weed)
path = root + "/dev-map.yaml"
text = open(path, encoding="utf-8").read()
_, start, end = weed.карточки(text)[0]
block, k = re.subn(r'^(\s*summary:\s*")', lambda m: m.group(1) + "я" * 1300 + " ",
                   text[start:end], count=1, flags=re.M)
assert k == 1, "у первой карточки нет summary в кавычках"
open(path, "w", encoding="utf-8").write(text[:start] + block + text[end:])
PY
}

MAPW="scripts/probe_map_writer.sh"
CONF="scripts/probe_config.sh"
ORDER="scripts/probe_order.sh"
SEED="UNIFIED/templates/probe-seed.py"
CHAPTER="UNIFIED/03-ПАМЯТЬ.md"
ORPHAN="память/proba-orphan.md"
IMP="scripts/probe_import.py"
HANDOFF="docs/handover/SESSION-HANDOFF-2099-12-31.md"
map_writer_text() { printf '#!/usr/bin/env bash\nDEVMAP="$PROJECT_DIR/dev-map.yaml"\ncat x > "$DEVMAP"\n'; }
config_text() { printf '#!/usr/bin/env bash\nsource "$INSTALL_CONF"\n'; }
order_text() { printf '#!/usr/bin/env bash\necho "$(obrezat 80)"\nobrezat() {\n  cat\n}\n'; }
orphan_text() { printf -- '---\nname: proba\n---\nсирота\n'; }

section_control() {
    echo "── 0. контроль стенда: чистый коммит проходит, crontab стенда прочитан"
    commit_note -o
    check "чистый commit -o проходит все гейты" "$(passed; echo $?)"
    check "внешние_вызовы проверили строку стенда (счёт ≥ 1)" \
        "$(grep -qE 'зовут существующие файлы \([1-9][0-9]*\)' <<< "$OUT"; echo $?)"
    check "библиотека_процессов судила источники стенда — чисто" \
        "$(grep -qE 'check-process-library: чисто, записей [1-9]' <<< "$OUT"; echo $?)"
}

section_litter() {
    echo "── 0б. свалка: чужие нарушения всех разделов разом на диске, мой commit -o проходит полный набор"
    # Разделы ниже гонят каждый свой гейт; что чужой файл не краснит и соседний, судит этот коммит.
    stray_text > "$S/$STRAY"
    map_writer_text > "$S/$MAPW"
    config_text > "$S/$CONF"
    order_text > "$S/$ORDER"
    orphan_text > "$S/$ORPHAN"
    printf 'x = 1\n' > "$S/$SEED"
    echo "проба чужой правки главы" >> "$S/$CHAPTER"
    printf 'x = 1\nfrom .probe_missing import y\n' > "$S/$IMP"
    printf 'x = 2  # %s\n' "$PRODUCT" > "$S/$PURE"
    printf '# Передача\n\n- RUNNER_X не включать, ждать слова владельца.\n' > "$S/$HANDOFF"
    long_summary_on_disk
    rm -f "$S/scripts/ext_target.sh"
    case_check "стенд: на диске двенадцать чужих нарушений, в индексе ни одного" \
        "$([ "$(g status --porcelain -uall | grep -cE '^( [MD]|\?\?) ')" = 12 ] && g diff --cached --quiet; echo $?)"
    commit_note -o
    check "двенадцать чужих нарушений на диске, commit -o заметки — проходит все гейты" "$(passed; echo $?)"
}

section_stray() {
    echo "── 1. чужой мусор в рабочем дереве не краснит мой коммит"
    gates_only писатели_журналов реестр_журналов
    stray_text > "$S/$STRAY"
    commit_note -o
    check "неиндексированный $STRAY, commit -o заметки — проходит" "$(passed; echo $?)"
    commit_note
    check "неиндексированный $STRAY, add + commit заметки — проходит" "$(passed; echo $?)"
    # Чужой индекс: другой исполнитель добавил нарушителя в общий .git/index, а
    # commit -o берёт только заметку — нарушителя в моём коммите нет.
    g add "$STRAY"
    commit_note -o
    check "нарушитель в общем индексе, но не в commit -o — проходит" "$(passed; echo $?)"
    unstage_all
    rm -f "$S/$STRAY"
}

section_journals() {
    echo "── 2. нарушитель в коммите краснит писатели_журналов"
    gates_only писатели_журналов
    stray_text > "$S/$STRAY"
    g add "$STRAY"
    commit_note
    check "нарушитель в индексе и на диске — GATE FAIL: писатели_журналов" "$(failed_on писатели_журналов; echo $?)"
    # Диск чист, индекс несёт нарушителя: коммитится индекс.
    echo "$CLEAN_TEXT" > "$S/$STRAY"
    commit_note
    check "нарушитель в индексе, на диске чистая правка — GATE FAIL: писатели_журналов" "$(failed_on писатели_журналов; echo $?)"
    # Обратное расхождение: в индексе чистый файл, на диске — нарушитель.
    g add "$STRAY"
    stray_text > "$S/$STRAY"
    commit_note
    check "в индексе чистый файл, на диске нарушитель — проходит" "$(passed; echo $?)"
    # Файл теперь в HEAD чистым; чужая неиндексированная правка делает его нарушителем.
    commit_note -o
    check "отслеживаемый файл испорчен неиндексированной правкой, commit -o — проходит" "$(passed; echo $?)"
    echo "$CLEAN_TEXT" > "$S/$STRAY"
}

section_callers() {
    echo "── 3. внешние вызовы: что зовёт cron, обязано быть в коммите"
    gates_only внешние_вызовы
    rm -f "$S/scripts/ext_target.sh"
    commit_note -o
    check "файл, который зовёт cron, удалён только с диска (чужое) — commit -o проходит" "$(passed; echo $?)"
    restore_target
    g rm -q scripts/ext_target.sh
    commit_note
    check "git rm файла, который зовёт cron — GATE FAIL: внешние_вызовы" "$(failed_on внешние_вызовы; echo $?)"
    unstage_all
    restore_target
    g rm -q --cached scripts/ext_target.sh
    commit_note
    check "git rm --cached (файл на диске остался) — GATE FAIL: внешние_вызовы" "$(failed_on внешние_вызовы; echo $?)"
    unstage_all
    # Служба на старом коде — состояние машины, и судится оно по-прежнему на
    # любом коммите: ослаблять это гейт не вправе.
    touch "$S/scripts/ext_target.sh"
    echo "$S/scripts/ext_target.sh" > "$T/stale"
    commit_note -o
    check "служба работает на коде старше правки — GATE FAIL: внешние_вызовы" "$(failed_on внешние_вызовы; echo $?)"
    check "причина названа: «работает на старом коде»" "$(grep -q 'работает на старом коде' <<< "$OUT"; echo $?)"
    # У отработавшей oneshot-службы процесса нет: новый файл не применён — долг root, а не старый код.
    echo exited > "$T/substate"
    commit_note -o
    check "oneshot отработал до правки файла — commit -o проходит" "$(passed; echo $?)"
    check "непринятое правило названо долгом с командой" "$(grep -q 'ДОЛГ.*sudo systemctl restart harness-proba.service' <<< "$OUT"; echo $?)"
    rm -f "$T/stale" "$T/substate"
}

section_debt() {
    echo "── 4. рост долга реестра в индексе судится против HEAD"
    gates_only писатели_журналов
    # База долга читается git-ом из HEAD, а снимок — не репозиторий: без GIT_DIR
    # база «не найдена», и рост долга проходит молча.
    DEBTOR="scripts/hooks/debt_writer.py"
    printf '%s\n' '"""Новый писатель, внесённый в долг вместо перевода на emit."""' \
        'with open("/var/log/harness/confirmations.jsonl", "a") as fh:' \
        '    fh.write("{}\n")' > "$S/$DEBTOR"
    sed -i "/^legacy_writers:/a\\  - {file: $DEBTOR, card: proba, journals: [confirmations]}" \
        "$S/harness/config/journals.yaml"
    g add "$DEBTOR" harness/config/journals.yaml
    commit_note
    check "писатель и строка долга в индексе — GATE FAIL: писатели_журналов" "$(failed_on писатели_журналов; echo $?)"
    check "причина названа: «вырос против HEAD»" "$(grep -q 'вырос против HEAD' <<< "$OUT"; echo $?)"
    unstage_all
    rm -f "$S/$DEBTOR"
    g show HEAD:harness/config/journals.yaml > "$S/harness/config/journals.yaml"
}

# Гейты 5–12: на каждый — (а) чужое неиндексированное нарушение и узкий
# commit -o проходит, (б) то же нарушение в индексе краснит именно этот гейт.
# Для импортов и харнес_не_чист ещё (в): битое в индексе при чистом диске —
# коммитится индекс, и он обязан краснить.

section_map() {
    echo "── 5. прополка_карты судит карту из коммита"
    gates_only прополка_карты
    # Карточка длиннее потолка summary — только на диске; в индексе — чистая правка карты:
    # без карты в коммите гейт не зовётся вовсе.
    echo "# правка карты пробой" >> "$S/dev-map.yaml"
    g add dev-map.yaml
    long_summary_on_disk
    commit_note
    check "чистая карта в индексе, длинный summary только на диске — проходит" "$(passed; echo $?)"
    g add dev-map.yaml
    commit_note
    check "длинный summary в индексе — GATE FAIL: прополка_карты" "$(failed_on прополка_карты; echo $?)"
    back_to_base dev-map.yaml
}

section_map_writers() {
    echo "── 6. писатели_карты судят коммит"
    gates_only писатели_карты
    # Запись в карту мимо общего лока.
    map_writer_text > "$S/$MAPW"
    commit_note -o
    check "неотслеживаемый $MAPW, commit -o — проходит" "$(passed; echo $?)"
    g add "$MAPW"
    commit_note
    check "$MAPW в индексе — GATE FAIL: писатели_карты" "$(failed_on писатели_карты; echo $?)"
    back_to_base "$MAPW"
}

section_config_loading() {
    echo "── 7. загрузка_конфига судит коммит"
    gates_only загрузка_конфига
    config_text > "$S/$CONF"
    commit_note -o
    check "неотслеживаемый $CONF, commit -o — проходит" "$(passed; echo $?)"
    g add "$CONF"
    commit_note
    check "$CONF в индексе — GATE FAIL: загрузка_конфига" "$(failed_on загрузка_конфига; echo $?)"
    back_to_base "$CONF"
}

section_function_order() {
    echo "── 8. функция_до_определения судит коммит"
    gates_only функция_до_определения
    order_text > "$S/$ORDER"
    commit_note -o
    check "неотслеживаемый $ORDER, commit -o — проходит" "$(passed; echo $?)"
    g add "$ORDER"
    commit_note
    check "$ORDER в индексе — GATE FAIL: функция_до_определения" "$(failed_on функция_до_определения; echo $?)"
    back_to_base "$ORDER"
}

section_seeds() {
    echo "── 9. семена судят коммит"
    gates_only семена
    printf 'x = 1\n' > "$S/$SEED"
    commit_note -o
    check "неотслеживаемый $SEED, commit -o — проходит" "$(passed; echo $?)"
    back_to_base "$SEED"
    # Чужая неиндексированная правка главы: выгрузка «одним файлом» отстаёт только на диске.
    echo "проба чужой правки главы" >> "$S/$CHAPTER"
    commit_note -o
    check "неиндексированная правка $CHAPTER, commit -o — проходит" "$(passed; echo $?)"
    back_to_base "$CHAPTER"
    printf 'x = 1\n' > "$S/$SEED"
    g add "$SEED"
    commit_note
    check "$SEED в индексе — GATE FAIL: семена" "$(failed_on семена; echo $?)"
    back_to_base "$SEED"
}

section_hygiene() {
    echo "── 10. context_hygiene судит коммит"
    gates_only
    orphan_text > "$S/$ORPHAN"
    commit_note -o
    check "неотслеживаемый $ORPHAN, commit -o — проходит" "$(passed; echo $?)"
    g add "$ORPHAN"
    commit_note
    check "$ORPHAN в индексе — GATE FAIL: context_hygiene" "$(failed_on context_hygiene; echo $?)"
    back_to_base "$ORPHAN"
}

section_imports() {
    echo "── 11. импорты судят коммит"
    gates_only импорты
    printf 'x = 1\nfrom .probe_missing import y\n' > "$S/$IMP"
    commit_note -o
    check "битый импорт в неиндексированной правке $IMP, commit -o — проходит" "$(passed; echo $?)"
    g add "$IMP"
    commit_note
    check "битый импорт в индексе — GATE FAIL: импорты" "$(failed_on импорты; echo $?)"
    printf 'x = 1\n' > "$S/$IMP"
    commit_note
    check "битый импорт в индексе, на диске чисто — GATE FAIL: импорты" "$(failed_on импорты; echo $?)"
    back_to_base "$IMP"
}

section_product_name() {
    echo "── 12. харнес_не_чист судит коммит"
    gates_only
    case_check "имя продукта задано в harness.conf" "$([ -n "$PRODUCT" ]; echo $?)"
    printf 'x = 2  # %s\n' "$PRODUCT" > "$S/$PURE"
    commit_note -o
    check "имя продукта в неиндексированной правке $PURE, commit -o — проходит" "$(passed; echo $?)"
    # Файл в коммите, но в индексе чистая версия: судить обязана она, а не диск.
    printf 'x = 2\n' > "$S/$PURE"
    g add "$PURE"
    printf 'x = 2  # %s\n' "$PRODUCT" > "$S/$PURE"
    commit_note
    check "в индексе чистый $PURE, на диске имя продукта — проходит" "$(passed; echo $?)"
    g add "$PURE"
    commit_note
    check "имя продукта в индексе — GATE FAIL: харнес_не_чист" "$(failed_on харнес_не_чист; echo $?)"
    printf 'x = 3\n' > "$S/$PURE"
    commit_note
    check "имя продукта в индексе, на диске чисто — GATE FAIL: харнес_не_чист" "$(failed_on харнес_не_чист; echo $?)"
}

section_rollback_clean() {
    echo "── 12б. коммит отката укладки гейты чистоты не судят — только весь в журнале отката"
    gates_only карточки_в_коммите
    # Откат возвращает прежнее, поэтому харнес_не_чист и карточки_в_коммите его коммит не
    # блокируют: копия осталась бы на половине отката. Признак — архив отката,
    # чей журнал покрывает каждый путь коммита; голое имя переменной гейт не выключает.
    printf 'x = 4  # %s\n' "$PRODUCT" > "$S/$PURE"
    g add "$PURE"
    export HARNESS_LAYOUT_ROLLBACK="$ROLLBACK_ARCH"
    rollback_journal "$ROLLBACK_ARCH" обновление "$PURE" probe-note.txt
    commit_note
    check "журнал не отката — GATE FAIL: харнес_не_чист" "$(refused_with харнес_не_чист "журнал отката в $ROLLBACK_ARCH не прочитан: нет журнала отката"; echo $?)"
    rollback_journal "$ROLLBACK_ARCH" откат probe-note.txt
    commit_note
    check "журнал отката без $PURE — GATE FAIL: харнес_не_чист" \
        "$(refused_with харнес_не_чист "пути коммита вне журнала отката: $PURE"; echo $?)"
    rollback_journal "$NOT_ROLLBACK" откат "$PURE" probe-note.txt
    HARNESS_LAYOUT_ROLLBACK="$NOT_ROLLBACK"
    commit_note
    check "архив не отката по имени — GATE FAIL: харнес_не_чист" \
        "$(refused_with харнес_не_чист "'$NOT_ROLLBACK' — не архив раскладки отката"; echo $?)"
    HARNESS_LAYOUT_ROLLBACK="$ROLLBACK_ARCH"
    rollback_journal "$ROLLBACK_ARCH" откат "$PURE" probe-note.txt
    gates_all
    commit_note
    check "коммит отката весь в журнале — проходит, гейты чистоты не судят" "$(passed; echo $?)"
    back_to_base "$PURE"
}

section_rollback_registry() {
    echo "── 12в. реестр журналов, возвращённый откатом, — не рост долга; одно имя переменной суд не снимает"
    gates_only писатели_журналов
    # Укладка переносит запись долга, коммит отката возвращает прежнюю. Упади он на
    # писатели_журналов — канал смены копии молчал бы, пока файлы отката расходятся с HEAD.
    JREG="harness/config/journals.yaml"
    sed -i '0,/^  - {file: .*card: .*journals: .*}$/{//d}' "$S/$JREG"
    g add "$JREG" && g commit -q --no-verify -m "стенд: укладка сняла запись долга"
    g show "$BASE_REV:$JREG" > "$S/$JREG"
    case_check "стенд: возвращённый реестр длиннее реестра HEAD ровно на строку" \
        "$([ "$(g diff --numstat -- "$JREG" | cut -f1,2)" = "$(printf '1\t0')" ]; echo $?)"
    g add "$JREG"
    rollback_journal "$ROLLBACK_ARCH" откат "$JREG" probe-note.txt
    # Архив признан хуком, а рост долга всё равно красный: судья сверил blob реестра с журналом отката.
    export HARNESS_LAYOUT_ROLLBACK="$ROLLBACK_ARCH"
    commit_note
    check "реестр не тот, что вернул откат (чужой blob) — GATE FAIL: писатели_журналов" \
        "$(refused_with писатели_журналов "коммит отката укладки $ROLLBACK_ARCH" "вырос против HEAD"; echo $?)"
    sed -i "s|0\{40\}\t$JREG|$(g hash-object "$S/$JREG")\t$JREG|" "$ROLLBACK_ARCH/journal.tsv"
    HARNESS_LAYOUT_ROLLBACK="$NOT_ROLLBACK"
    cp "$ROLLBACK_ARCH/journal.tsv" "$NOT_ROLLBACK/journal.tsv"
    commit_note
    check "имя переменной без архива отката — GATE FAIL: писатели_журналов" \
        "$(refused_with писатели_журналов "'$NOT_ROLLBACK' — не архив раскладки отката" "вырос против HEAD"; echo $?)"
    HARNESS_LAYOUT_ROLLBACK="$ROLLBACK_ARCH"
    gates_all
    commit_note
    check "реестр вернул подтверждённый откат — коммит проходит" "$(passed; echo $?)"
    unset HARNESS_LAYOUT_ROLLBACK
    back_to_base "$JREG"
}

section_owner_waits() {
    echo "── 14. ожидания_владельца судят передачу из коммита"
    gates_only ожидания_владельца
    # Передача с «ждать слова владельца» без основания, ушедшая на master мимо хука, краснит
    # ворота master, и очередь слияния отказывает любой ветке.
    printf '# Передача\n\n- RUNNER_X не включать, ждать слова владельца.\n' > "$S/$HANDOFF"
    g add "$HANDOFF"
    printf '# Передача\n\n- чисто\n' > "$S/$HANDOFF"
    commit_note
    check "ожидание без основания в индексе, на диске чисто — GATE FAIL: ожидания_владельца" "$(failed_on ожидания_владельца; echo $?)"
    printf '# Передача\n\n- RUNNER_X готов, ждать слова владельца на выкат.\n' > "$S/$HANDOFF"
    g add "$HANDOFF"
    commit_note
    check "ожидание с основанием (выкат) — проходит" "$(passed; echo $?)"
    back_to_base "$HANDOFF"
}

section_snapshot_failure() {
    echo "── 13. сбой снятия снимка краснит, а не судит неполный снимок"
    gates_only
    # Нехватка места моделируется пределом размера файла: большой файл уже в HEAD,
    # коммит несёт только заметку, а checkout-index -a пишет его в снимок и получает
    # EFBIG (SIGXFSZ проигнорирован — запись падает ошибкой, как при ENOSPC).
    head -c 12M /dev/zero > "$S/probe-big.bin"
    g add probe-big.bin && g commit -q --no-verify -m "большой файл"
    n=$((n + 1))
    echo "заметка $n" > "$S/probe-note.txt"
    OUT="$( (ulimit -f 8192; trap '' XFSZ; g commit -m "заметка $n" -o probe-note.txt) 2>&1)"; RC=$?
    check "снимок не снят целиком — GATE FAIL: снимок_индекса" "$(failed_on снимок_индекса; echo $?)"
}

for section in "${RUN[@]}"; do
    unset HARNESS_LAYOUT_ROLLBACK
    rm -f "$T/stale"
    g reset -q --hard "$BASE_REV" && g clean -fdq || { echo "ПЛОХО: стенд не вернулся к базе перед разделом $section"; exit 1; }
    gates_all
    started=$SECONDS
    "section_$section"
    echo "   раздел $section: $((SECONDS - started)) с"
done

echo "ИТОГ: путей $total, неудач $fails"
[ "$fails" = 0 ]
