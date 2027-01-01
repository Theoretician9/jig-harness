#!/usr/bin/env bash
#
# pre-commit-gate.sh — единственный источник истины по гейтам коммита.
#
# Откуда взят: UNIFIED/templates/pre-commit-gate.sh — СЕМЯ первой установки, а
# не живой код: оно отстало и не обновляется (замер 27.09.2026).
# Что изменено: тесты backend/frontend и тиры T1–T3 убраны — продукта на чистом
# сервере нет, гейтить нечего; вместо них быстрый набор под харнес: секреты по
# staged, гигиена контекста, синтаксис .sh/.py, схема dev-map.yaml; добавлен
# журнал прогона в $LOG_DIR/gates.jsonl (его читает evolution-collector). Линтеры
# кода продукта подключатся данными (PRODUCT_LINT_CMD в harness.conf) — пока
# ключ пуст, хук говорит об этом вслух, а не молчит. Тесты стека вернутся из
# шаблона с первой задачей продукта, улики там.
#
# Правки ревью 09.08.2026:
#   К-4 — все проверки staged-файлов гоняются по содержимому ИНДЕКСА
#   (git show :файл во временную копию), не рабочего дерева: коммитится
#   индекс; чистый диск при битом staged раньше давал ложный зелёный.
#   Б-3 — схема dev-map несёт статусный гейт И-4: задача done обязана нести
#   tested_at (дата подтверждения владельцем) либо owner_testable: false
#   (внутреннее — сразу done, норма UNIFIED/07). Больной случай встроен:
#   pre-commit-gate.sh --selftest-devmap.
#
# Улика шаблона: рядом с хуком жили gates.yaml и policy.yaml, описывавшие то же
# самое ещё раз. Замер 08.08.2026: их не читал никто; объявленные там бюджеты
# не мерились ничем. Второй источник истины, который никто не читает, — это не
# документация, а ложь про устройство. Гейты живут здесь и только здесь.
#
# Установка: ln -sf "$PROJECT_DIR/scripts/pre-commit-gate.sh" .git/hooks/pre-commit
# Ненулевой код возврата отменяет коммит.
set -euo pipefail

# Путь берётся по РЕАЛЬНОМУ файлу (readlink -f): pre-commit подключён в
# .git/hooks симлинком, и dirname дал бы .git/hooks, где библиотеки нет.
# shellcheck disable=SC1091
source "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/lib/config.sh"
konf_zagruzit
# Паспорт машины, не окружение: ключи, что отключают гейты, читаются только отсюда.
# Присваивание безусловное — значение окружения не переживёт его.
PASSPORT_INSTALL_CONF=$(konf_dveri_puti "${BASH_SOURCE[0]}"; printf '%s' "$INSTALL_CONF")
GATES_LOG="$LOG_DIR/${GATES_LOG_NAME:-gates.jsonl}"
# Код гейтов на папке версии стоит за ссылкой: дерево, чьи данные судить, называет хук, а не окружение.
export HARNESS_CALLED_TREE="$PWD"
unset HARNESS_INDEX_SNAPSHOT
# Судил ли тяжёлую часть runner (pre-commit-runner.py) и какие гейты тогда идут здесь. Присваивание
# безусловное: `RUNNER_JUDGED=1 git commit` гейты не выключает.
RUNNER_JUDGED=0
RUNNER_HERE=""

# ── Валидатор схемы dev-map.yaml ────────────────────────────────────────────
# Один текст на боевой гейт и самотест: два экземпляра валидатора разъехались
# бы на первой правке. Кривой манифест — кривой дашборд у владельца.
DEVMAP_VALIDATOR=$(cat <<'PYEOF'
import os
import sys
from datetime import date
from pathlib import Path

try:
    import yaml
except ImportError:
    print("dev-map.yaml в коммите, а pyyaml не установлен — гейт не может проверить схему.")
    print("Поставь: sudo apt-get install -y python3-yaml")
    sys.exit(1)

# Дубль ключа yaml.safe_load берёт молча последним: так шесть пунктов
# чек-листа pr.движок исчезли из карты, оставшись в файле (20.08.2026).
дубли = []


def _mapping(loader, node, deep=False):
    видели = set()
    for ключ, _ in node.value:
        имя = loader.construct_object(ключ, deep=deep)
        if имя in видели:
            дубли.append(f"строка {ключ.start_mark.line + 1}: ключ «{имя}» задан дважды — YAML оставит только последний")
        видели.add(имя)
    return yaml.SafeLoader.construct_mapping(loader, node, deep=deep)


# Разбор libyaml: чистый питоновский на карте 1,6 МБ стоил две минуты под нагрузкой (22.12).
class Лоадер(getattr(yaml, "CSafeLoader", yaml.SafeLoader)):
    construct_mapping = _mapping


data = yaml.load(open(sys.argv[1], encoding="utf-8"), Лоадер)
errors = list(дубли)
# «принято» — доказано МАШИНОЙ: команда проверки из карточки отработала и дала
# ожидаемое. Владелец 11.09.2026: «Я не хочу лично все проверять, в этом и
# смысл, оставлять ему только то, чего машина проверить не может». Это не подмена его
# «done»: done по-прежнему ставится по его слову (И-4), а «принято» говорит
# ровно то, что есть, — доказательство машинное, и вот команда.
# «беклог» — то, что владелец велел не трогать без его слова
# (28.09.2026). Вывод из беклога стережёт гейт пайплайна.
# Список статусов, поля карточки и их типы — данные
# harness/config/devmap-schema.yaml: у карты одна схема, и судит её этот же
# валидатор. Архив карты (--архив) — история: там законны статусы снято/слито
# и старые формы полей, а правила работы (И-4, очередь, глубина) не судятся.
ARCHIVE = "--архив" in sys.argv[2:]
FILE_KIND = "архив" if ARCHIVE else "карта"
# Дубль ключа в архиве не судится: два старых дубля там (замер 16.11) — история,
# которую не перепишешь без решения, чей текст верен; новые карточки приезжают
# из живой карты, где дубль красный.
if ARCHIVE:
    errors.clear()
TYPES = {"строка": str, "логическое": bool, "число": (int, float), "дата": date,
         "словарь": dict, "список": list, "пусто": type(None)}


def find_config(name):
    """harness/config/<name> этого проекта: от каталога карты вверх, затем от cwd."""
    roots = list(Path(sys.argv[1]).resolve().parents) + [Path.cwd(), *Path.cwd().parents]
    return next((r / "harness" / "config" / name for r in roots
                 if (r / "harness" / "config" / name).exists()), None)


def load_schema():
    path = find_config("devmap-schema.yaml")
    if path is None:
        # Молчать нельзя: гейт, который перестал проверять, неотличим от
        # гейта, которому нечего сказать.
        print("[dev-map] ⚠ схема harness/config/devmap-schema.yaml не найдена — "
              "поля, типы и статусы не проверяю", file=sys.stderr)
        return None
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def as_list(value):
    return value if isinstance(value, list) else [value]


def type_name(value):
    # bool — подкласс int: логическое ищется раньше числа.
    return next(name for name, kind in TYPES.items() if isinstance(value, kind))


def check_value(value, spec, path, found):
    """Значение против описания поля схемы; находки — в found строками «путь: беда»."""
    allowed = list(as_list(spec.get("тип") or []))
    if ARCHIVE:
        allowed += as_list(spec.get("тип_в_архиве") or [])
    if allowed and type_name(value) not in allowed:
        found.append(f"{path}: тип {type_name(value)}, схема ждёт {'/'.join(allowed)}")
        return
    if isinstance(value, dict) and "поля" in spec:
        for key, sub in value.items():
            if key in spec["поля"]:
                check_value(sub, spec["поля"][key], f"{path}.{key}", found)
            else:
                found.append(f"{path}.{key}: подполя нет в схеме")
    if isinstance(value, list) and "элемент" in spec:
        for i, item in enumerate(value):
            check_value(item, spec["элемент"], f"{path}[{i}]", found)


SCHEMA = load_schema()
FIELDS = (SCHEMA or {}).get("поля") or {}
OBSOLETE = (SCHEMA or {}).get("устаревшие") or {}
SCHEMA_STATUSES = (SCHEMA or {}).get("статусы") or {}
STATUSES = {name for name, spec in SCHEMA_STATUSES.items() if FILE_KIND in (spec.get("где") or [])}
obsolete_cards = {}
unknown_fields = []
# Поле вне схемы и устаревшее сверх предела красят карту только при
# DEVMAP_SCHEMA_STRICT=1 (harness.conf): карты копий схема не разбирала, и
# обновление пакета не должно вставать поперёк их коммитов. Тип и статус
# судились и раньше — они красные всегда.
STRICT = os.environ.get("DEVMAP_SCHEMA_STRICT") == "1"


def check_card_schema(task, tid):
    """Карточка против схемы: поля и их типы. Без схемы — ничего."""
    if SCHEMA is None:
        return []
    found = []
    for field, value in task.items():
        if field in FIELDS:
            check_value(value, FIELDS[field], field, found)
        elif field in OBSOLETE:
            obsolete_cards.setdefault(field, []).append(tid)
        else:
            unknown_fields.append(f"задача {tid}: поле «{field}» вне схемы (harness/config/devmap-schema.yaml)")
    return [f"задача {tid}: {line}" for line in found]


def check_obsolete_ceiling():
    """Устаревшее поле в живой карте — не больше карточек, чем записано в схеме."""
    if ARCHIVE:
        return []
    found = []
    for field, ids in obsolete_cards.items():
        ceiling = ((OBSOLETE[field] or {}).get("карточек") or {}).get("карта", 0)
        if len(ids) > ceiling:
            found.append(f"устаревшее поле «{field}» на {len(ids)} карточках при пределе {ceiling} — "
                         f"новых не заводить: {', '.join(ids[ceiling:])}")
    return found

# Глубина задачи: уровень — цена ошибки, характер — чем работа является.
# Списки берутся из пульта владельца (harness/config/pipeline.yaml), а не
# вшиты сюда: иначе у факта снова окажется два судьи (находка ревью C-7).
УРОВНИ = {"мелкая", "обычная", "крупная", "хакатон"}


def _характеры():
    """Список характеров из пульта владельца.

    Валидатор приходит сюда СТРОКОЙ (python3 -c), и `__file__` в нём нет:
    корень ищется от пути карты, который передан аргументом, а при разборе
    временной копии (pre-commit кладёт её в $STAGE_TMP) — от текущего
    каталога. Не нашли пульт — список пуст, и характер не судится: молчать
    честнее, чем краснеть на каждой карточке из-за своего же промаха.
    """
    кандидаты = []
    if len(sys.argv) > 1:
        кандидаты.extend(Path(sys.argv[1]).resolve().parents)
    кандидаты.append(Path.cwd())
    кандидаты.extend(Path.cwd().parents)
    for корень in кандидаты:
        пульт = корень / "harness" / "config" / "pipeline.yaml"
        if пульт.exists():
            try:
                import yaml as _y
                дано = _y.safe_load(пульт.read_text(encoding="utf-8"))
                return set((дано or {}).get("характеры") or {})
            except (OSError, ValueError):
                return set()
    # Пульта не нашли — проверка характера отключается. Молчать об этом
    # нельзя: гейт, который перестал проверять, неотличим от гейта, которому
    # нечего сказать (ревью кода 13.09, I-2).
    print("[dev-map] ⚠ пульт harness/config/pipeline.yaml не найден — "
          "значения поля «характер» не проверяю", file=sys.stderr)
    return set()


ХАРАКТЕРЫ = _характеры()

if not isinstance(data, dict):
    print("манифест не словарь"); sys.exit(1)
for field in ("version", "lines") if ARCHIVE else ("version", "lines", "layers", "queue"):
    if field not in data:
        errors.append(f"нет обязательного поля верхнего уровня: {field}")

status_by_id = {}
for line in data.get("lines") or []:
    for f in ("id", "tasks") if ARCHIVE else ("id", "layer", "name", "tasks"):
        if f not in line:
            errors.append(f"направление {line.get('id', '?')}: нет поля {f}")
    for t in line.get("tasks") or []:
        tid = t.get("id", "?")
        for f in ("id", "status", "title", "summary"):
            if f not in t:
                errors.append(f"задача {tid}: нет поля {f}")
        st = t.get("status")
        if SCHEMA is not None and st not in STATUSES:
            hint = f"; «{st}» — поле карточки, не статус: причину пиши в поле {st}, статус оставь plan или wip" if st in FIELDS else ""
            errors.append(f"задача {tid}: статус «{st}» вне {sorted(STATUSES)} ({FILE_KIND}, схема статусов){hint}")
        status_by_id[tid] = st
        errors += check_card_schema(t, tid)
        if ARCHIVE:
            continue
        # И-4: done — только после подтверждения владельца. tested_at — дата
        # подтверждения; owner_testable: false — внутренняя работа, владельцу
        # нечего щупать, сразу done — норма (UNIFIED/07).
        if st == "done" and not t.get("tested_at") and t.get("owner_testable") is not False:
            errors.append(f"задача {tid}: done без tested_at: подтверждение владельца не зафиксировано (И-4)")
        # «принято» без названной команды — то же самое «поверь на слово»,
        # от которого статус и заводился. Команда обязана быть в карточке.
        if st == "принято":
            проверка = t.get("проверка") or {}
            if not (isinstance(проверка, dict) and проверка.get("команда")):
                errors.append(f"задача {tid}: принято без поля проверка.команда — "
                              f"машинное доказательство обязано называть команду")
            if not t.get("принято_когда"):
                errors.append(f"задача {tid}: принято без принято_когда")
        # Глубина задачи: поле назначается при взятии в работу и судится здесь.
        # Форма — {уровень, характер, кем, когда}; неизвестное значение красит
        # карту, иначе опечатка живёт молча (проверено 13.09: карточка с
        # «уровень: несуществующий» проходила валидатор с кодом 0).
        глубина = t.get("глубина")
        if глубина is not None:
            if not isinstance(глубина, dict):
                errors.append(f"задача {tid}: глубина должна быть словарём "
                              f"{{уровень, характер, кем, когда}}")
            else:
                уровень_ = глубина.get("уровень")
                характер_ = глубина.get("характер")
                if уровень_ not in УРОВНИ:
                    errors.append(f"задача {tid}: глубина.уровень «{уровень_}» "
                                  f"вне {sorted(УРОВНИ)}")
                if ХАРАКТЕРЫ and характер_ not in ХАРАКТЕРЫ:
                    errors.append(f"задача {tid}: глубина.характер «{характер_}» "
                                  f"вне {sorted(ХАРАКТЕРЫ)} (пульт: harness/config/pipeline.yaml)")
                if not глубина.get("кем"):
                    errors.append(f"задача {tid}: глубина без «кем» — кто назначил")
                if not глубина.get("когда"):
                    errors.append(f"задача {tid}: глубина без «когда»")
        # done:true в чек-листе обязан иметь done_at и summary (правило из шаблона карты)
        for item in t.get("checklist") or []:
            if item.get("done") and not (item.get("done_at") and item.get("summary")):
                errors.append(f"задача {tid}: пункт чек-листа done без done_at/summary")

soft_findings = unknown_fields + check_obsolete_ceiling()
if STRICT:
    errors += soft_findings
else:
    for line in soft_findings:
        print(f"[dev-map] ⚠ {line} (DEVMAP_SCHEMA_STRICT=0 — предупреждение, не красный)")

# queue — только живое: задача в done/test из очереди удаляется при той же правке
for qid in data.get("queue") or []:
    st = status_by_id.get(qid)
    if st is None:
        errors.append(f"queue ссылается на несуществующую задачу: {qid}")
    elif st in ("done", "test"):
        errors.append(f"queue держит закрытую задачу {qid} (статус {st}) — удали из очереди")

if errors:
    for e in errors:
        print(f"[dev-map] ✗ {e}")
    sys.exit(1)
print("[dev-map] схема в порядке")
PYEOF
)

# Схема карты + долг «до продакшна» хакатона. Правила долга живут в одном
# месте — hackathon.py; гейт только зовёт его и показывает вывод как есть.
devmap_check() {  # путь [--архив]: архив — история, долг хакатона судит только живую карту
    DEVMAP_SCHEMA_STRICT="${DEVMAP_SCHEMA_STRICT:-0}" python3 -c "$DEVMAP_VALIDATOR" "$@" || return 1
    [ "${2:-}" = "--архив" ] && return 0
    python3 "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/hackathon.py" --проверить-карту "$1"
}

# Валидатор схемы на ОТДЕЛЬНОМ файле: им пользуются демоны, чьи агенты правят
# карту. Одного yaml.safe_load им мало — дубль ключа он берёт молча последним,
# и 11.09.2026 такой дубль остановил ВСЕ коммиты, включая сохранение памяти с
# панели владельца. Валидатор здесь один на всех: второй экземпляр разъехался
# бы на первой правке.
if [ "${1:-}" = "--devmap-only" ]; then
    [ -n "${2:-}" ] || { echo "--devmap-only: нужен путь к карте" >&2; exit 2; }
    devmap_check "$2" ${3:+"$3"}
    exit $?
fi

# Прогон гейтов — в общий пул тяжёлых прогонов (scripts/heavy-slot.sh). Сверка одной
# карты выше идёт мимо: её зовут демоны, и она дешевле очереди. Ждём не дольше
# HEAVY_SLOT_COMMIT_WAIT_S: хук идёт под замком коммита своего дерева и под index.lock.
# Стенд пробы, куда скопирован один хук без обёртки, идёт как прежде.
# Какой путь у коммита: карта, черновик (оба лёгкие) или полный.
# Карта — коммит одних записей писателей карты (HARNESS_COMMIT_MAP_ONLY=1: очередь слияния и
# lib/cards.py): полный набор шёл 8–10 мин, писатели за это время снова пачкали карту, и пачка 17.12
# трижды коммитила карту и сгорела по повторам. Ключ без индекса из одних этих файлов не действует:
# код им гейты не обходит. Удалённые пути тоже судятся — фильтра d здесь нет.
# Черновик — ветка worktree-agent-* в своём дереве помощника: ту же ветку до слияния целиком судит
# очередь (этот же файл на её вершине), а полный набор на каждом коммите стоил 80 минут на 12
# коммитов (22.12). Основное дерево, HEAD без ветки (дерево очереди) и иные имена — полный путь.
MAP_ONLY_PATHS='^(dev-map\.yaml|docs/dev-map-archive\.yaml|docs/dev-map-подробности\.yaml|\.tasks/[^/]+/журнал\.md)$'
commit_path() {
    local staged branch
    if [ "${HARNESS_COMMIT_MAP_ONLY:-}" = 1 ]; then
        # --no-renames: перенос git сводит к новому имени, и удалённый файл не был бы виден.
        staged=$(git -c core.quotepath=false diff --cached --name-only --no-renames)
        if [ -n "$staged" ] && ! printf '%s\n' "$staged" | grep -qvE "$MAP_ONLY_PATHS"; then
            echo карта; return
        fi
    fi
    branch=$(git symbolic-ref -q --short HEAD 2>/dev/null) || true
    if [[ "$branch" == worktree-agent-* ]] && [ "$(git rev-parse --path-format=absolute --git-dir)" \
            != "$(git rev-parse --path-format=absolute --git-common-dir)" ]; then
        echo черновик; return
    fi
    echo полный
}
COMMIT_PATH=$(commit_path)
# Коммит укладки (HARNESS_LAYOUT_COMMIT = архив прогона от update.py) судит только секреты:
# обновление со старой версии кладёт ~770 файлов, полный набор на них шёл дольше предела
# update.py, и укладка оставалась грязной (поезд, шаг 6г, 18.12). Каждый путь — blob описи
# копии или «снят» журнала архива; чужой или правленный путь снимает режим.
LAYOUT_COMMIT=0
if [ -n "${HARNESS_LAYOUT_COMMIT:-}" ]; then
    layout_word=$(python3 "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/lib/layout_journal.py" \
        --коммит-укладки "$HARNESS_LAYOUT_COMMIT" 2>&1) || true
    echo "[pre-commit] $layout_word"
    [ "$layout_word" = "коммит укладки $HARNESS_LAYOUT_COMMIT" ] && LAYOUT_COMMIT=1
fi
# Коммит отката, вернувший ровно прежнее содержимое, упирался в тот же предел: файлы возвращались,
# а коммита не было. Правленный после отката путь судят полные гейты.
if [ -n "${HARNESS_LAYOUT_ROLLBACK:-}" ]; then
    layout_word=$(python3 "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/lib/layout_journal.py" \
        --возврат-отката "$HARNESS_LAYOUT_ROLLBACK" 2>&1) || true
    echo "[pre-commit] $layout_word"
    [ "$layout_word" = "возврат отката укладки $HARNESS_LAYOUT_ROLLBACK" ] && LAYOUT_COMMIT=1
fi
# Переезд на папку версии и возврат с неё (HARNESS_RELEASE_COMMIT от release_commit.py) — сотни ссылок:
# сверено, что каждая ведёт в .harness/current или повторяет коммит до переезда.
if [ -n "${HARNESS_RELEASE_COMMIT:-}" ]; then
    layout_word=$(python3 "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/lib/release_commit.py" \
        --судить "$HARNESS_RELEASE_COMMIT" 2>&1) || true
    echo "[pre-commit] $layout_word"
    [ "$layout_word" = "коммит папки версии $HARNESS_RELEASE_COMMIT" ] && LAYOUT_COMMIT=1
fi

# Машина занята выше PRE_COMMIT_RUNNER_LOAD (нагрузка на ядро, harness.conf) — тяжёлая часть коммита
# идёт на runner тем же клиентом, что ворота очереди, вместо ожидания места здесь. Зелёный — здесь идут
# только гейты runner.yaml → здесь_pre_commit и лёгкие проверки без имени гейта; красный — коммит
# остановлен; иначе — здешний путь, как прежде. Под местом (HEAVY_SLOT_HELD: ворота, очередь) и в
# коробке (REMOTE_RUNNER пуст) не зовётся.
PRE_COMMIT_RUNNER="$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/pre-commit-runner.py"
# --здесь — зов очереди слияния, чей pre-commit судит runner: только гейты, которых коробка не гонит.
if [ "${1:-}" = "--здесь" ]; then
    COMMIT_PATH=здесь
    RUNNER_JUDGED=1; RUNNER_HERE=$(python3 "$PRE_COMMIT_RUNNER" --здесь)
fi
if [ $# = 0 ] && [ -z "${HEAVY_SLOT_HELD:-}" ] && [ -n "${PRE_COMMIT_RUNNER_LOAD:-}" ] && [ -n "${REMOTE_RUNNER:-}" ] \
   && [ "$COMMIT_PATH" = полный ] && [ "$LAYOUT_COMMIT" = 0 ] && [ -f "$PRE_COMMIT_RUNNER" ]; then
    runner_rc=0
    python3 "$PRE_COMMIT_RUNNER" --порог "$PRE_COMMIT_RUNNER_LOAD" --потолок "${GATES_RUN_TIMEOUT_SEC:-5400}" \
        || runner_rc=$?
    case "$runner_rc" in
        0) RUNNER_JUDGED=1; RUNNER_HERE=$(python3 "$PRE_COMMIT_RUNNER" --здесь) ;;
        1) echo "[pre-commit] КОММИТ ОСТАНОВЛЕН: pre-commit на runner красный (вывод выше)" >&2; exit 1 ;;
    esac
fi
HEAVY_SLOT="$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/heavy-slot.sh"
[ "$RUNNER_JUDGED" = 1 ] || [ -n "${HEAVY_SLOT_HELD:-}" ] || [ ! -f "$HEAVY_SLOT" ] || [ "$COMMIT_PATH" != полный ] || [ "$LAYOUT_COMMIT" = 1 ] \
    || exec bash "$HEAVY_SLOT" --не-дольше "${HEAVY_SLOT_COMMIT_WAIT_S:-120}" \
        -- bash "$(readlink -f "${BASH_SOURCE[0]}")" "$@"

# ── Самотест статусного гейта И-4 (Б-3): больной и здоровый случай ──────────
if [ "${1:-}" = "--selftest-devmap" ]; then
    T=$(mktemp -d)
    trap 'rm -rf "$T"' EXIT
    # Больная фикстура: done без tested_at при owner_testable: true — красный.
    cat > "$T/sick.yaml" <<'EOF'
version: 1
queue: []
layers:
  - { id: infra, label: "Инфра", color: "#5aa06a" }
lines:
  - id: core
    layer: infra
    name: "Ядро"
    tasks:
      - id: t.done
        status: done
        owner_testable: true
        title: "Закрыта без подтверждения"
        summary: "обязана дать красный по И-4"
EOF
    if OUT=$(python3 -c "$DEVMAP_VALIDATOR" "$T/sick.yaml" 2>&1); then
        echo "САМОТЕСТ ПРОВАЛЕН: done без tested_at прошёл гейт (И-4 не держится)"
        echo "$OUT"; exit 1
    fi
    echo "$OUT" | grep -q 'done без tested_at' \
        || { echo "САМОТЕСТ ПРОВАЛЕН: красный не про И-4:"; echo "$OUT"; exit 1; }
    # БОЛЬНОЙ СЛУЧАЙ: «принято» без названной команды — то же «поверь на
    # слово», от которого статус и заводился (владелец 11.09.2026).
    cat > "$T/принято-без-команды.yaml" <<'EOF'
version: 1
queue: []
layers:
  - { id: infra, label: "Инфра", color: "#5aa06a" }
lines:
  - id: core
    layer: infra
    name: "Ядро"
    tasks:
      - id: t.принято
        status: принято
        принято_когда: "2026-09-11"
        title: "Закрыта машиной, но чем — неизвестно"
        summary: "обязана дать красный"
EOF
    if OUT=$(python3 -c "$DEVMAP_VALIDATOR" "$T/принято-без-команды.yaml" 2>&1); then
        echo "САМОТЕСТ ПРОВАЛЕН: «принято» без команды прошло гейт"
        echo "$OUT"; exit 1
    fi
    echo "$OUT" | grep -q 'принято без поля проверка.команда' \
        || { echo "САМОТЕСТ ПРОВАЛЕН: красный не про машинное доказательство:"; echo "$OUT"; exit 1; }
    # БОЛЬНОЙ СЛУЧАЙ ревью (I4): оба образца несли принято_когда, поэтому
    # проверку его наличия можно было удалить целиком — самотест оставался
    # зелёным. Третий образец: команда есть, даты нет.
    cat > "$T/принято-без-даты.yaml" <<'EOF'
version: 1
queue: []
layers:
  - { id: infra, label: "Инфра", color: "#5aa06a" }
lines:
  - id: core
    layer: infra
    name: "Ядро"
    tasks:
      - id: t.принято
        status: принято
        проверка:
          команда: "echo ЗЕЛЁНЫЙ"
          ждём: "ЗЕЛЁНЫЙ"
        title: "Команда есть, даты нет"
        summary: "обязана дать красный"
EOF
    if OUT=$(python3 -c "$DEVMAP_VALIDATOR" "$T/принято-без-даты.yaml" 2>&1); then
        echo "САМОТЕСТ ПРОВАЛЕН: «принято» без даты прошло гейт"
        echo "$OUT"; exit 1
    fi
    echo "$OUT" | grep -q 'принято без принято_когда' \
        || { echo "САМОТЕСТ ПРОВАЛЕН: красный не про дату приёмки:"; echo "$OUT"; exit 1; }

    # Здоровая: «принято» с командой и датой — зелёный.
    cat > "$T/принято-ок.yaml" <<'EOF'
version: 1
queue: []
layers:
  - { id: infra, label: "Инфра", color: "#5aa06a" }
lines:
  - id: core
    layer: infra
    name: "Ядро"
    tasks:
      - id: t.принято
        status: принято
        принято_когда: "2026-09-11"
        проверка:
          команда: "echo ЗЕЛЁНЫЙ"
          ждём: "ЗЕЛЁНЫЙ"
        title: "Закрыта машиной, команда названа"
        summary: "обязана пройти гейт"
EOF
    python3 -c "$DEVMAP_VALIDATOR" "$T/принято-ок.yaml" >/dev/null \
        || { echo "САМОТЕСТ ПРОВАЛЕН: «принято» с командой не прошло"; exit 1; }

    # Здоровая фикстура: тот же done, но с датой подтверждения — зелёный.
    cat > "$T/ok.yaml" <<'EOF'
version: 1
queue: []
layers:
  - { id: infra, label: "Инфра", color: "#5aa06a" }
lines:
  - id: core
    layer: infra
    name: "Ядро"
    tasks:
      - id: t.done
        status: done
        owner_testable: true
        tested_at: "2026-08-09"
        title: "Закрыта после подтверждения"
        summary: "обязана пройти гейт"
EOF
    python3 -c "$DEVMAP_VALIDATOR" "$T/ok.yaml" >/dev/null \
        || { echo "САМОТЕСТ ПРОВАЛЕН: done с tested_at покраснел, а не должен"; exit 1; }
    # Больная фикстура: ключ checklist задан дважды — YAML молча оставит
    # последний, дашборд потеряет пункты. Случай пережит 20.08.2026 (pr.движок).
    cat > "$T/dup.yaml" <<'EOF'
version: 1
queue: []
layers:
  - { id: infra, label: "Инфра", color: "#5aa06a" }
lines:
  - id: core
    layer: infra
    name: "Ядро"
    tasks:
      - id: t.dup
        status: plan
        title: "Два чек-листа в одной задаче"
        summary: "обязана дать красный: первый список исчезает молча"
        checklist:
          - { label: "Этап 1", done: false }
        volume: { loc: 1, complexity: 1, tokens_k: 1, estimated: true }
        checklist:
          - { label: "Этап 2", done: false }
EOF
    if OUT=$(python3 -c "$DEVMAP_VALIDATOR" "$T/dup.yaml" 2>&1); then
        echo "САМОТЕСТ ПРОВАЛЕН: дубль ключа прошёл гейт (пункты карты теряются молча)"
        echo "$OUT"; exit 1
    fi
    echo "$OUT" | grep -q 'задан дважды' \
        || { echo "САМОТЕСТ ПРОВАЛЕН: красный не про дубль ключа:"; echo "$OUT"; exit 1; }
    # БОЛЬНОЙ СЛУЧАЙ 13.09.2026: поле «глубина» проверялось, но проба на него
    # не была написана вовсе — критерий приёмки фазы 1 держался на слове
    # (ревью кода, I-1). Регресс в этой логике самотест не покрасил бы.
    cat > "$T/глубина-битая.yaml" <<'EOF'
version: 1
queue: []
layers:
  - { id: infra, label: "Инфра", color: "#5aa06a" }
lines:
  - id: core
    layer: infra
    name: "Ядро"
    tasks:
      - id: t.глубина
        status: plan
        title: "Глубина с выдуманными значениями"
        summary: "обязана дать красный"
        глубина: { уровень: несуществующий, характер: выдуманный, кем: смена, когда: "2026-09-13" }
EOF
    if OUT=$(python3 -c "$DEVMAP_VALIDATOR" "$T/глубина-битая.yaml" 2>&1); then
        echo "САМОТЕСТ ПРОВАЛЕН: выдуманные уровень и характер прошли гейт"
        echo "$OUT"; exit 1
    fi
    echo "$OUT" | grep -q 'глубина.уровень'         || { echo "САМОТЕСТ ПРОВАЛЕН: красный не про уровень глубины:"; echo "$OUT"; exit 1; }
    cat > "$T/глубина-верная.yaml" <<'EOF'
version: 1
queue: []
layers:
  - { id: infra, label: "Инфра", color: "#5aa06a" }
lines:
  - id: core
    layer: infra
    name: "Ядро"
    tasks:
      - id: t.глубина
        status: plan
        title: "Глубина по правилам"
        summary: "обязана пройти"
        глубина: { уровень: обычная, характер: починка, кем: смена, когда: "2026-09-13" }
EOF
    OUT=$(python3 -c "$DEVMAP_VALIDATOR" "$T/глубина-верная.yaml" 2>&1)         || { echo "САМОТЕСТ ПРОВАЛЕН: верная глубина не прошла:"; echo "$OUT"; exit 1; }
    echo "САМОТЕСТ ПРОЙДЕН: done без tested_at — красный с текстом И-4, done с tested_at — зелёный, «принято» без команды — красный, без даты — красный, с обоими — зелёный, дубль ключа — красный, глубина с выдуманными значениями — красный, верная — зелёная"
    exit 0
fi

# Самотест третьего состояния стоит здесь, а не наверху: он ЗОВЁТ гейт(),
# а функция определена строкой выше. Проверка обязана создавать своё условие,
# а не совпадать с машиной.
# Журнал прогона: SHA + вердикт, и на успех, и на провал. Пишется jq —
# ручная склейка JSON ломается на первой кавычке (улика session-warden).
# secs — стена хука (SECONDS его оболочки); tree — дерево индекса, который он судил
# (с учётом GIT_INDEX_FILE): очередь слияния по нему узнаёт уже проверенное дерево.
# base — полный HEAD, против которого судили: пара (tree, base = master) у очереди —
# тот же предмет, что у неё самой (в дереве очереди HEAD = master). Неполный путь дерева не
# называет: его зелёная строка иначе сняла бы суд очереди с гейтов, которых никто не гнал.
journal() {  # вердикт, имя-гейта
    local tree=""
    [ "${COMMIT_PATH:-полный}" != полный ] || tree=$(git write-tree 2>/dev/null || true)
    mkdir -p "$LOG_DIR" 2>/dev/null || true
    jq -cn --arg ts "$(date -Is)" --arg sha "$HEAD_SHA" --arg v "$1" --arg g "${2:-}" \
        --arg n "$(printf '%s' "$CHANGED" | grep -c . || true)" \
        --argjson secs "$SECONDS" --arg tree "$tree" \
        --arg base "$(git rev-parse HEAD 2>/dev/null || true)" \
        '{ts:$ts, gate:"pre-commit", head:$sha, staged:($n|tonumber), verdict:$v, failed:$g, secs:$secs, tree:$tree, base:$base}' \
        >> "$GATES_LOG" 2>/dev/null || echo "[pre-commit] журнал $GATES_LOG недоступен (гейт не затронут)"
}

# Провалы копятся и печатаются списком в конце: остановка на первом заставляла
# чинить по одному и перезапускать весь хук (на свежей установке — пять кругов
# по ~8 минут). Возврат нулевой нарочно: `проверка || fail` под set -e иначе
# оборвал бы хук на первом же красном.
GATE_FAILURES=()
GATE_REASONS=()
# Причина — первые строки вывода гейта: в них находки, ниже — пояснения. Итог печатает
# её снова, потому что очередь слияния хранит только хвост вывода, а гейт шёл раньше.
fail() {  # имя [вывод гейта]
    echo "[pre-commit] GATE FAIL: $1" >&2
    GATE_FAILURES+=("$1")
    [ -n "${2:-}" ] && GATE_REASONS+=("[$1] $(printf '%s\n' "$2" | grep -v '^[[:space:]]*$' | head -6)")
    return 0
}

map_gates() {  # прополка, 3в и 4: пропажа задач и схема карты и архива — в полном и лёгком пути
    # Карта грузится в контекст каждой сессии; длинный summary читают один раз при
    # разборе задачи, а платят за него на каждом шаге. Строка гейта одна: precheck.py
    # берёт команду из хука и на двух строках отказывается работать.
    if grep -qx "dev-map.yaml" <<< "$CHANGED"; then
        гейт "прополка_карты" python3 "$SNAP_DIR/scripts/weed-the-map.py" --проверить
    fi
    # ── 3в. Задача не исчезает из карты молча ───────────────────────────────
    # 09.09.2026 жадное регулярное выражение при сжатии поля progress съело 88
    # задач. YAML остался валидным, все ворота — зелёными, пропажу поймала
    # только ручная проверка числа id. Перенос в архив законен, бесследная
    # пропажа — потеря данных (И-1).
    python3 "$SCRIPT_DIR/check-map-keeps-tasks.py" <<< "$CHANGED" || fail "карта_теряет_задачи"

    # ── 4. Схема dev-map.yaml, если карта в коммите ─────────────────────────────
    # Проверяются: схема карточки (поля, типы, статусы — данные
    # harness/config/devmap-schema.yaml), обязательные поля, статусный гейт И-4
    # (done только с tested_at либо owner_testable: false), queue без закрытых
    # задач. Содержимое — из индекса (К-4), как и весь остальной staged.
    if echo "$CHANGED" | grep -qx "dev-map.yaml"; then
        git -c core.quotepath=false show ":dev-map.yaml" > "$STAGE_TMP/dev-map.yaml" \
            || fail "index_read:dev-map.yaml"
        devmap_check "$STAGE_TMP/dev-map.yaml" || fail "devmap_schema"
    fi
    # Архив — по той же схеме полей и статусов (harness/config/devmap-schema.yaml):
    # карточка уезжает туда целиком, и незнакомое поле или опечатка статуса иначе
    # жили бы в истории молча.
    if echo "$CHANGED" | grep -qx "docs/dev-map-archive.yaml"; then
        git -c core.quotepath=false show ":docs/dev-map-archive.yaml" > "$STAGE_TMP/dev-map-archive.yaml" \
            || fail "index_read:docs/dev-map-archive.yaml"
        devmap_check "$STAGE_TMP/dev-map-archive.yaml" --архив || fail "devmap_archive_schema"
    fi
}

syntax_gate() {  # 3: синтаксис staged-скриптов по содержимому индекса (К-4)
    while IFS= read -r f; do
        [ -z "$f" ] && continue
        case "$f" in
            *.sh)
                SC=$(staged_copy "$f") || { fail "index_read:$f"; continue; }
                if command -v shellcheck >/dev/null 2>&1; then
                    shellcheck -S error "$SC" || fail "shellcheck:$f"
                else
                    # Честно вслух: bash -n ловит только синтаксис, не стиль.
                    echo "[pre-commit] shellcheck не установлен — только bash -n для $f"
                    bash -n "$SC" || fail "bash_syntax:$f"
                fi
                ;;
            *.py)
                SC=$(staged_copy "$f") || { fail "index_read:$f"; continue; }
                python3 -m py_compile "$SC" || fail "py_syntax:$f"
                ;;
        esac
    done <<< "$CHANGED"
}

comment_history_gate() {  # запуск python стоит дороже самого суда: сперва дешёвый отсев по дифу
    # Не grep -q: он закрыл бы трубу раньше git, и pipefail выдал бы находку за чистоту.
    # Буквы перечислены парами: в локали C флаг -i кириллицы не знает.
    if git diff --cached -U0 --no-color --no-ext-diff HEAD -- ':!*.md' ':!*.yaml' ':!*.html' ':!*.json' 2>/dev/null \
        | grep -aiE '^\+.*([0-9]\.[01][0-9]|20[0-9][0-9]-|inbox:|[a-z]\.[a-z0-9]+-|(Б|б)ыл|(Р|р)аньше|(П|п)режде)' >/dev/null
    then
        гейт "история_в_комментариях" python3 "$SCRIPT_DIR/check-comment-history.py"
    fi
}

code_debt_gate() {  # зовётся последним: при красном соседе коммита нет и отметки не трогаются
    local stage=()
    [ "${#GATE_FAILURES[@]}" -gt 0 ] || stage=(--stage)
    гейт "долг_кода" python3 "$SCRIPT_DIR/check-code-debt.py" ${stage[@]+"${stage[@]}"}
}

file_names_gate() {  # 3в: имена НОВЫХ файлов кода — латиницей (задача владельца 11.09)
    # Судятся только добавляемые файлы: перевод 601 существующего трогает прод и
    # идёт отдельной задачей hr.имена-файлов-латиницей. Здесь — стоп росту.
    # Статусы A и R: git mv отдаёт R, и без него переименование в латиницу или
    # ОБРАТНО в кириллицу прошло бы мимо гейта (находка I-3 ревью спеки 11.09).
    local added
    added=$(git -c core.quotepath=false diff --cached --name-only --diff-filter=AR)
    гейт "имена_файлов" bash -c 'python3 "$0" <<< "$1"' \
        "$SCRIPT_DIR/check-file-names.py" "$added"
}

подвести() {  # печатает все провалы прогона, ненулевой код при хотя бы одном
    [ "${#GATE_FAILURES[@]}" -eq 0 ] && return 0
    journal fail "$(IFS=,; echo "${GATE_FAILURES[*]}")"
    echo "[pre-commit] КОММИТ ОСТАНОВЛЕН: красных гейтов ${#GATE_FAILURES[@]}:" >&2
    printf '  - %s\n' "${GATE_FAILURES[@]}" >&2
    [ "${#GATE_REASONS[@]}" -gt 0 ] && printf '%s\n' "${GATE_REASONS[@]}" >&2
    exit 1
}

# Третье состояние гейта — жёлтое: находки показываются целиком, коммит идёт.
# Носитель — код возврата 77 (тот же, что в воротах). Без него обкатываемый
# гейт обязан выходить нулём и молчать, а краснящий зря — отключают
# (улика 10.09.2026: четыре находки нового гейта оказались ложными).
YELLOW_CODE=77
# PRE_COMMIT_HERE_ONLY — имена гейтов, которые судит только машина-хозяин: его ставит паспорт
# задания коробки runner (runner.yaml → здесь_pre_commit), у машины ключа нет. Такой гейт в
# коробке судил бы её пустой crontab и диск, и красный pre-commit останавливал бы выбор.
here_only_gates() {  # ключ — только из install.conf паспорта: `KEY=… git commit` не выключает гейты
    sed -n "s/^[[:space:]]*PRE_COMMIT_HERE_ONLY=[\"']\{0,1\}\([^\"'#]*\).*/\1/p" \
        "$PASSPORT_INSTALL_CONF" 2>/dev/null | tail -1
}
гейт() {  # имя, команда... — красный валит коммит, жёлтый только показывает
    local name="$1"; shift
    local out rc=0
    if [ "$RUNNER_JUDGED" = 1 ] && [[ " $RUNNER_HERE " != *" $name "* ]]; then
        echo "[pre-commit] гейт $name судил runner"
        return 0
    fi
    case " $(here_only_gates) " in
        *" $name "*) echo "[pre-commit] гейт $name судит машина-хозяин (PRE_COMMIT_HERE_ONLY), здесь не идёт"
                     return 0 ;;
    esac
    # Код берётся через `|| rc=$?`, а не отдельной строкой: под set -euo
    # присваивание out=$(…) с ненулевым кодом убивает хук ДО того, как
    # что-то напечатано, и жёлтый гейт останавливает коммит молча.
    out=$("$@" 2>&1) || rc=$?
    if [ "$rc" = 0 ]; then
        printf '%s\n' "$out"
        return 0
    fi
    printf '%s\n' "$out"
    if [ "$rc" = "$YELLOW_CODE" ]; then
        echo "[pre-commit] жёлтый гейт $name: находки выше, коммит не остановлен"
        journal yellow "$name"
        return 0
    fi
    # Карантин копии (gates-quarantine.py): известная неглавная красная после обновления
    # не должна вставать поперёк каждого коммита на срок записи.
    # Гейты бумаг трубы (порядок работы, не красная обновления) карантином не гасятся вовсе.
    local quarantined qrc=0
    case " пайплайн безопасность тесты_до_кода " in
        *" $name "*) echo "карантин не действует на $name: гейт трубы pre-commit" >&2
                     fail "$name" "$out"; return 0 ;;
    esac
    quarantined=$(python3 "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/gates-quarantine.py" \
            --гейт "$name" --карантин "${PROJECT_DIR:-$PWD}/harness/config/gates-quarantine.yaml" \
            --карта "${PROJECT_DIR:-$PWD}/dev-map.yaml" 2>/dev/null) || qrc=$?
    [ -n "$quarantined" ] && printf '%s\n' "$quarantined"
    if [ "$qrc" = 0 ]; then
        echo "[pre-commit] под карантином $name: коммит не остановлен"
        journal yellow "$name"
        return 0
    fi
    fail "$name" "$out"
}

if [ "${1:-}" = "--selftest-runner" ]; then
    # Проба test_pre_commit_runner.py зовёт режим с RUNNER_JUDGED=1 в окружении: значение не дожило.
    [ "$RUNNER_JUDGED" = 0 ] \
        || { echo "САМОТЕСТ ПРОВАЛЕН: RUNNER_JUDGED из окружения дожил до гейтов"; exit 1; }
    T=$(mktemp -d)
    trap 'rm -rf "$T"' EXIT
    GATES_LOG="$T/gates.jsonl"
    CHANGED=""
    HEAD_SHA="selftest-runner-$$"
    RUNNER_JUDGED=1 RUNNER_HERE="проба-здесь"
    RC_THERE=0
    ( гейт "проба-там" bash -c 'exit 2' >/dev/null 2>&1; подвести >/dev/null 2>&1 ) || RC_THERE=$?
    [ "$RC_THERE" = 0 ] \
        || { echo "САМОТЕСТ ПРОВАЛЕН: гейт, который судил runner, перегнан здесь и свалил коммит"; exit 1; }
    RC_HERE=0
    ( гейт "проба-здесь" bash -c 'exit 2' >/dev/null 2>&1; подвести >/dev/null 2>&1 ) || RC_HERE=$?
    [ "$RC_HERE" = 1 ] \
        || { echo "САМОТЕСТ ПРОВАЛЕН: гейт «здесь» после runner не остановил коммит (код $RC_HERE)"; exit 1; }
    # Очередь слияния хранит хвост вывода: причина красного гейта обязана стоять в итоге,
    # а не только там, где гейт шёл (25.12.2026 итог назвал «кириллица_в_именах» без строки).
    SUMMARY=$( ( RUNNER_JUDGED=0; GATE_FAILURES=()
                 гейт "проба-причина" bash -c 'echo "a.sh:3: ПРИЧИНА-ПРОБЫ"; seq 50; exit 2' >/dev/null 2>&1
                 подвести ) 2>&1 >/dev/null || true)
    [[ "$SUMMARY" == *"ПРИЧИНА-ПРОБЫ"* ]] \
        || { echo "САМОТЕСТ ПРОВАЛЕН: итог красного гейта без строки причины: $SUMMARY"; exit 1; }
    echo "САМОТЕСТ ПРОЙДЕН: 4 пути (окружение не включает runner, судимое runner не перегоняется, «здесь» валит, причина в итоге)"
    exit 0
fi

# Самотест пути коммита. Стенд — свой репозиторий с этим хуком; обёртка тяжёлого места в нём
# подменена заглушкой, которая оставляет метку и отказывает: метка есть — коммит пошёл полным
# путём и встал в очередь тяжёлых, метки нет — лёгким.
if [ "${1:-}" = "--selftest-draft" ]; then
    ROOT_SRC="$(dirname "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")")"
    T=$(mktemp -d)
    trap 'rm -rf "$T"' EXIT
    R="$T/repo" W="$T/tree" MARK="$T/heavy" cases=0 bad=0
    mkdir -p "$T/log/inbox" "$T/state" "$R/scripts" "$R/harness"
    printf 'PROJECT_DIR="%s"\nLOG_DIR="%s"\nSTATE_DIR="%s"\n' "$R" "$T/log" "$T/state" > "$T/install.conf"
    cp -r "$ROOT_SRC/scripts/lib" "$R/scripts/lib"
    cp -r "$ROOT_SRC/harness/config" "$R/harness/config"
    for f in pre-commit-gate.sh check-secrets.sh check-file-names.py weed-the-map.py \
             check-map-keeps-tasks.py hackathon.py check-code-debt.py; do
        cp "$ROOT_SRC/scripts/$f" "$R/scripts/$f"
    done
    printf 'echo x >> "%s"\nexit 9\n' "$MARK" > "$R/scripts/heavy-slot.sh"
    cat > "$R/dev-map.yaml" <<'EOF'
version: 1
queue: []
layers:
  - { id: infra, label: "Инфра", color: "#5aa06a" }
lines:
  - id: core
    layer: infra
    name: "Ядро"
    tasks:
      - id: t.one
        status: plan
        title: "Первая"
        summary: "стенд"
EOF
    # HARNESS_DOOR_STAND_HOME: PRE_COMMIT_HERE_ONLY гейт берёт из паспорта двери, а не из
    # HARNESS_INSTALL_CONF; без стенда это паспорт машины, и в коробке runner он глушит пайплайн.
    clean() {  # команда… — без окружения вызывающего, с паспортом стенда
        env -u GIT_DIR -u GIT_INDEX_FILE -u GIT_WORK_TREE -u HEAVY_SLOT_HELD -u HARNESS_COMMIT_MAP_ONLY \
            -u HARNESS_LAYOUT_COMMIT -u HARNESS_LAYOUT_ROLLBACK -u HARNESS_RELEASE_COMMIT -u PROJECT_DIR -u LOG_DIR -u STATE_DIR \
            HARNESS_INSTALL_CONF="$T/install.conf" HARNESS_DOOR_STAND_HOME="$T" "$@"
    }
    sg() {  # каталог, довод git… — git стенда
        local where="$1"; shift
        clean git -C "$where" -c user.name=proba -c user.email=proba@stend "$@"
    }
    verdict() {  # имя, код — ноль значит прошло
        cases=$((cases + 1))
        [ "$2" = 0 ] && return 0
        bad=$((bad + 1)); echo "  ПЛОХО $1"; tail -5 <<< "$OUT" | sed 's/^/    /'
    }
    attempt() {  # каталог, файл, текст — коммит одного файла; OUT, RC и метка — свои на попытку
        rm -f "$MARK"; RC=0
        printf '%s' "$3" > "$1/$2"
        sg "$1" add -- "$2"
        OUT=$(sg "$1" commit -m "$2" 2>&1) || RC=$?
        sg "$1" reset -q; [ "$RC" = 0 ] || rm -f "$1/$2"
    }
    light() { [ ! -e "$MARK" ] && grep -q "лёгкий путь" <<< "$OUT"; }
    refused() { [ "$RC" != 0 ] && light && grep -q "GATE FAIL: $1" <<< "$OUT"; }
    full() { [ "$RC" != 0 ] && [ -e "$MARK" ]; }

    sg "$R" init -q -b master
    sg "$R" add -A
    sg "$R" commit -q -m "стенд"
    ln -s ../../scripts/pre-commit-gate.sh "$R/.git/hooks/pre-commit"
    sg "$R" worktree add -q -b worktree-agent-proba "$W" master

    started=$SECONDS
    attempt "$W" good.py $'print("ок")\n'
    took=$((SECONDS - started))
    verdict "ветка помощника: коммит кода лёг лёгким путём (код $RC)" "$([ "$RC" = 0 ] && light; echo $?)"
    verdict "ветка помощника: меньше минуты ($took с)" "$([ "$RC" = 0 ] && [ "$took" -lt 60 ]; echo $?)"
    # Очередь пропускает свой pre-commit по дереву зелёной строки: лёгкий путь дерева не называет.
    ROW=$(tail -1 "$T/log/gates.jsonl" 2>/dev/null || true)
    verdict "строка журнала: pass без дерева" \
        "$(jq -e '.verdict == "pass" and .tree == ""' <<< "${ROW:-null}" >/dev/null 2>&1; echo $?)"
    attempt "$W" conf.py $'DSN = "postgresql://admin:Zq8vLm2pXr7tKw4n@db.internal:5432/main"\n'  # не-секрет: выдумка стенда
    verdict "ветка помощника: секрет — отказ" "$(refused secrets; echo $?)"
    attempt "$W" файл.py $'print("имя")\n'
    verdict "ветка помощника: нелатинское имя файла кода — отказ" "$(refused имена_файлов; echo $?)"
    attempt "$W" broken.py $'def (:\n'
    verdict "ветка помощника: битый синтаксис — отказ" "$(refused py_syntax; echo $?)"
    attempt "$W" dev-map.yaml "$(sed 's/status: plan/status: done/' "$R/dev-map.yaml")"
    verdict "ветка помощника: битая карта — отказ" "$(refused devmap_schema; echo $?)"
    sg "$W" checkout -q HEAD -- dev-map.yaml
    LONG=$(printf 'я%.0s' {1..3000})
    attempt "$W" dev-map.yaml "$(sed "s/summary: \"стенд\"/summary: \"$LONG\"/" "$R/dev-map.yaml")"
    verdict "ветка помощника: summary сверх потолка — отказ прополки" "$(refused прополка_карты; echo $?)"
    sg "$W" checkout -q HEAD -- dev-map.yaml
    attempt "$W" dev-map.yaml "$(sed 's/Первая/Первая правка/' "$R/dev-map.yaml")"
    verdict "ветка помощника: здоровая карта легла лёгким путём (код $RC)" "$([ "$RC" = 0 ] && light; echo $?)"

    attempt "$R" good.py $'print("ок")\n'
    verdict "master — полный путь" "$(full; echo $?)"
    sg "$R" checkout -q -b worktree-agent-main
    attempt "$R" good.py $'print("ок")\n'
    verdict "основное дерево на ветке с именем помощника — полный путь" "$(full; echo $?)"
    sg "$W" checkout -q -b other
    attempt "$W" more.py $'print("ок")\n'
    verdict "иное имя ветки в своём дереве — полный путь" "$(full; echo $?)"
    sg "$W" checkout -q --detach
    attempt "$W" more.py $'print("ок")\n'
    verdict "дерево без ветки (так судит очередь) — полный путь" "$(full; echo $?)"

    # git сводит перенос к новому имени: конфиг, ставший журналом, уходил из master путём «карта».
    sg "$R" checkout -q master
    seq 1 40 | sed 's/^/rule: /' > "$R/harness/config/stand-rules.yaml"
    sg "$R" add -A; tree=$(sg "$R" write-tree)
    sg "$R" update-ref refs/heads/master "$(sg "$R" commit-tree "$tree" -p HEAD -m "правила")"
    mkdir -p "$R/.tasks/t.one"
    sg "$R" mv harness/config/stand-rules.yaml .tasks/t.one/журнал.md
    rm -f "$MARK"; RC=0
    OUT=$(cd "$R" && clean env HARNESS_COMMIT_MAP_ONLY=1 git -c user.name=proba -c user.email=proba@stend \
        commit -m "перенос" 2>&1) || RC=$?
    verdict "ключ карты: перенос конфига в журнал — полный путь" "$(full; echo $?)"

    # Пайплайн судит по журналам этой машины: очередь гонит его здесь (--здесь), коробка — нет.
    cp "$ROOT_SRC/scripts/pre-commit-runner.py" "$W/scripts/"
    printf 'open("%s", "w")\nraise SystemExit(1)\n' "$T/pipeline" > "$W/scripts/check-pipeline.py"
    OUT=$(cd "$W" && clean bash scripts/pre-commit-gate.sh --здесь 2>&1) || true
    verdict "--здесь: гейт пайплайн судит эта машина" \
        "$([ -e "$T/pipeline" ] && grep -q "GATE FAIL: пайплайн" <<< "$OUT"; echo $?)"
    rm -f "$T/pipeline"
    printf 'PRE_COMMIT_HERE_ONLY="%s"\n' "$(python3 "$W/scripts/pre-commit-runner.py" --здесь)" >> "$T/install.conf"
    OUT=$(cd "$W" && clean env HEAVY_SLOT_HELD=1 bash scripts/pre-commit-gate.sh 2>&1) || true
    verdict "коробка runner: гейт пайплайн не идёт" \
        "$([ ! -e "$T/pipeline" ] && grep -q "гейт пайплайн судит машина-хозяин" <<< "$OUT"; echo $?)"

    [ "$bad" = 0 ] || { echo "САМОТЕСТ ПРОВАЛЕН: проверок $cases, неудач $bad"; exit 1; }
    echo "САМОТЕСТ ПРОЙДЕН: проверок $cases, коммит ветки помощника $took с"
    exit 0
fi

if [ "${1:-}" = "--selftest-yellow" ]; then
    # Журналу гейта нужны список staged и SHA — в самотесте их нет. SHA с PID —
    # метка строк стенда: по ней проба ищет их в боевом журнале.
    LIVE_GATES_LOG="$GATES_LOG"
    T=$(mktemp -d)
    trap 'rm -rf "$T"' EXIT
    GATES_LOG="$T/gates.jsonl"  # дверь стенда: journal() пишет по GATES_LOG
    CHANGED=""
    HEAD_SHA="selftest-$$"
    OUT=$(гейт "проба-жёлтая" bash -c 'echo "находка обкатки"; exit 77' 2>&1)
    RC=$?
    printf '%s\n' "$OUT" | grep -q "находка обкатки" \
        || { echo "САМОТЕСТ ПРОВАЛЕН: находка жёлтого гейта не показана"; exit 1; }
    [ "$RC" = 0 ] \
        || { echo "САМОТЕСТ ПРОВАЛЕН: жёлтый гейт остановил коммит"; exit 1; }
    # БОЛЬНОЙ СЛУЧАЙ: красный обязан валить — иначе жёлтое состояние проглотит всё.
    RC_RED=0
    ( гейт "проба-красная" bash -c 'echo сломалось; exit 2' >/dev/null 2>&1; подвести >/dev/null 2>&1 ) || RC_RED=$?
    [ "$RC_RED" = 1 ] \
        || { echo "САМОТЕСТ ПРОВАЛЕН: красный гейт коммит не остановил (код $RC_RED)"; exit 1; }
    # БОЛЬНОЙ СЛУЧАЙ: боевой контекст. Коммит зовёт гейт ПРЯМО, а обе пробы
    # выше звали его внутри $(…) — в субоболочке. Разница смертельна: под
    # set -e присваивание out=$(…) с ненулевым кодом убивало весь хук молча,
    # и жёлтый гейт останавливал КАЖДЫЙ коммит без единой строки объяснения
    # (живой случай 12.09.2026: гейт пайплайна пожелтел — коммит не прошёл).
    гейт "проба-жёлтая-прямо" bash -c 'echo "прямая находка"; exit 77' >/dev/null 2>&1
    # БОЛЬНОЙ СЛУЧАЙ: стенд играл на боевом — каждый прогон оставлял в боевом
    # журнале три строки (жёлтая, красная, жёлтая-прямо) с деревом и base живого
    # коммита, а очередь слияния судит по ним дерево (замер 20.11: 939 строк).
    [ "$GATES_LOG" != "$LIVE_GATES_LOG" ] \
        || { echo "САМОТЕСТ ПРОВАЛЕН: журнал стенда — боевой $LIVE_GATES_LOG"; exit 1; }
    ! grep -qF "\"head\":\"$HEAD_SHA\"" "$LIVE_GATES_LOG" 2>/dev/null \
        || { echo "САМОТЕСТ ПРОВАЛЕН: строки стенда в боевом $LIVE_GATES_LOG"; exit 1; }
    [ "$(grep -cF "\"head\":\"$HEAD_SHA\"" "$GATES_LOG" 2>/dev/null || true)" = 3 ] \
        || { echo "САМОТЕСТ ПРОВАЛЕН: в журнале стенда $GATES_LOG нет трёх строк прогона"; exit 1; }
    # БОЛЬНОЙ СЛУЧАЙ: гейт из PRE_COMMIT_HERE_ONLY в коробке runner не идёт и не валит, а
    # соседний красный по-прежнему валит — список не выключает гейты целиком.
    PASSPORT_INSTALL_CONF="$T/install.conf"  # дверь стенда: паспорт стенда вместо паспорта машины
    # БОЛЬНОЙ СЛУЧАЙ: дверь обхода. Ключ в окружении коммита — не паспорт: он не действует,
    # гейт идёт и валит коммит.
    : > "$PASSPORT_INSTALL_CONF"
    RC_ENV=0
    OUT_ENV=$( (export PRE_COMMIT_HERE_ONLY="проба-здесь"
                 гейт "проба-здесь" bash -c 'echo "гейт зван"; exit 2'; подвести) 2>&1) || RC_ENV=$?
    [ "$RC_ENV" = 1 ] && printf '%s\n' "$OUT_ENV" | grep -q "гейт зван" \
        || { echo "САМОТЕСТ ПРОВАЛЕН: PRE_COMMIT_HERE_ONLY из окружения выключил гейт (код $RC_ENV)"; exit 1; }
    printf 'PRE_COMMIT_HERE_ONLY="проба-здесь проба-ещё"\n' > "$PASSPORT_INSTALL_CONF"
    RC_HERE=0
    OUT_HERE=$( (гейт "проба-здесь" bash -c 'echo "гейт зван"; exit 2'; подвести) 2>&1) || RC_HERE=$?
    [ "$RC_HERE" = 0 ] && printf '%s\n' "$OUT_HERE" | grep -q "судит машина-хозяин" \
        && ! printf '%s\n' "$OUT_HERE" | grep -q "гейт зван" \
        || { echo "САМОТЕСТ ПРОВАЛЕН: гейт из PRE_COMMIT_HERE_ONLY пошёл или свалил коммит (код $RC_HERE)"; exit 1; }
    printf 'PRE_COMMIT_HERE_ONLY="проба-здесь"\n' > "$PASSPORT_INSTALL_CONF"
    RC_NEAR=0
    ( гейт "проба-рядом" bash -c 'exit 2' >/dev/null 2>&1
      подвести >/dev/null 2>&1 ) || RC_NEAR=$?
    [ "$RC_NEAR" = 1 ] \
        || { echo "САМОТЕСТ ПРОВАЛЕН: красный гейт вне PRE_COMMIT_HERE_ONLY коммит не остановил (код $RC_NEAR)"; exit 1; }
    echo "САМОТЕСТ ПРОЙДЕН: 7 путей (жёлтый показан и пропущен, прямой вызов пережит, красный валит, журнал — стенда, PRE_COMMIT_HERE_ONLY паспорта не гонит своё и не глушит чужое, из окружения не действует)"
    exit 0
fi

# Самотест поля base: очередь слияния пропускает ворота только по строке, где base =
# текущий master (спека тяжёлых прогонов, раздел В). Ловит две поломки:
# base не пишется вовсе и base = `rev-parse master` вместо HEAD — поэтому HEAD стенда
# стоит на коммите ветки, не на master (ревью-3 спеки, п. 12). Свой репозиторий и свой
# журнал: боевой gates.jsonl не трогается.
if [ "${1:-}" = "--selftest-base" ]; then
    T=$(mktemp -d)
    trap 'rm -rf "$T"' EXIT
    GATES_LOG="$T/gates.jsonl"
    CHANGED=""
    cd "$T"
    git init -q -b master repo && cd repo
    git -c user.name=проба -c user.email=proba@stend commit -q --allow-empty -m "master"
    git checkout -q -b vetka
    git -c user.name=проба -c user.email=proba@stend commit -q --allow-empty -m "ветка"
    HEAD_SHA=$(git rev-parse --short HEAD)
    WANT=$(git rev-parse HEAD)
    MASTER_SHA=$(git rev-parse master)
    [ "$WANT" != "$MASTER_SHA" ] \
        || { echo "САМОТЕСТ ПРОВАЛЕН: стенд — HEAD совпал с master"; exit 1; }
    journal pass ""
    GOT=$(tail -1 "$GATES_LOG" 2>/dev/null | jq -r '.base // ""' 2>/dev/null || true)
    [ "$GOT" = "$WANT" ] \
        || { echo "САМОТЕСТ ПРОВАЛЕН: base в строке журнала «$GOT», а HEAD — $WANT (master — $MASTER_SHA)"; exit 1; }
    echo "САМОТЕСТ ПРОЙДЕН: base в строке журнала = полный HEAD ветки, не master"
    exit 0
fi

cd "$(git rev-parse --show-toplevel)"
SCRIPT_DIR="$(cd "$(dirname "$(readlink -f "$0")")" && pwd)"
# core.quotepath=false: кириллические имена («память/») иначе приходят
# экранированными и ломают дальнейшие git-команды по имени файла.
# --diff-filter=d: всё, кроме удалённых. Переименованный (R) и сменивший тип (T)
# файл несёт новое содержимое, и фильтр ACM пропускал его мимо проверок.
CHANGED=$(git -c core.quotepath=false diff --cached --name-only --diff-filter=d)
HEAD_SHA=$(git rev-parse --short HEAD 2>/dev/null || echo "initial")

# Временные копии staged-содержимого (К-4): проверяется то, что коммитится, —
# индекс, не рабочее дерево. Имя сохраняет расширение (shellcheck смотрит на него).
STAGE_TMP=$(mktemp -d)
trap 'rm -rf "$STAGE_TMP"' EXIT
staged_copy() {  # staged-файл → печатает путь копии содержимого ИЗ ИНДЕКСА
    local f="$1" out="$STAGE_TMP/${f//\//__}"
    git -c core.quotepath=false show ":$f" > "$out" || return 1
    printf '%s\n' "$out"
}

# Снимок индекса для гейтов, что обходят диск: рабочее дерево общее для всех
# исполнителей, и чужой неиндексированный файл не должен краснить мой коммит.
# checkout-index берёт $GIT_INDEX_FILE — при `commit -o` это временный индекс.
SNAP_DIR="$STAGE_TMP/snapshot"
take_snapshot() {
    mkdir -p "$SNAP_DIR"
    git checkout-index -a --prefix="$SNAP_DIR/" \
        || { fail "снимок_индекса"; подвести; }   # без снимка остальные гейты судили бы пустоту
    export HARNESS_INDEX_SNAPSHOT="$SNAP_DIR"
}
SNAP_GIT_DIR="$(git rev-parse --absolute-git-dir)"
# GIT_DIR нужен реестру журналов: базу долга он читает из HEAD, а снимок — не репозиторий.
# GIT_INDEX_FILE хук получает ОТНОСИТЕЛЬНЫМ (.git/index): из каталога снимка он
# указал бы в никуда и git ls-files вернул бы пусто — гейт судил бы ноль файлов.
SNAP_INDEX="$(realpath "${GIT_INDEX_FILE:-$SNAP_GIT_DIR/index}")"
на_снимке() {  # команда... — гейт с корнем проверки = снимок индекса
    GIT_DIR="$SNAP_GIT_DIR" GIT_INDEX_FILE="$SNAP_INDEX" "$@"
}

echo "[pre-commit] staged:"
echo "$CHANGED" | sed 's/^/  /'

if [ "$COMMIT_PATH" = карта ] || [ "$COMMIT_PATH" = черновик ]; then
    echo "[pre-commit] лёгкий путь ($COMMIT_PATH): секреты, имена, синтаксис, форма карты; прочее судит очередь слияния"
    "$SCRIPT_DIR/check-secrets.sh" --staged "$PWD" || fail "secrets"
    syntax_gate
    file_names_gate
    comment_history_gate
    if printf '%s\n' "$CHANGED" | grep -qx "dev-map.yaml"; then
        take_snapshot   # прополка в map_gates судит снимок индекса
    fi
    map_gates
    # Отметки едут с веткой: в очереди слияния класть их уже некуда.
    [ "$COMMIT_PATH" = карта ] || code_debt_gate
    подвести
    journal pass ""
    echo "[pre-commit] гейты лёгкого пути пройдены"
    exit 0
fi
if [ "$LAYOUT_COMMIT" = 1 ]; then
    echo "[pre-commit] коммит укладки или отката: пути — из описи и журнала, судит только дверь секретов"
    "$SCRIPT_DIR/check-secrets.sh" --staged "$PWD" || fail "secrets"
    подвести
    journal pass ""
    exit 0
fi
take_snapshot

# ── 1. Секреты по staged-содержимому ────────────────────────────────────────
"$SCRIPT_DIR/check-secrets.sh" --staged "$PWD" || fail "secrets"

# ── 2. Гигиена контекста: STATE.md, единственность памяти, @-include ────────
python3 "$SNAP_DIR/scripts/check-context-hygiene.py" --repo "$SNAP_DIR" || fail "context_hygiene"

# ── 2а. Ожидание владельца в текстах смены несёт основание ──────────────────
# Судья в воротах master: передача без основания, ушедшая мимо хука, краснила master,
# и очередь слияния отказывала любой ветке (09.12). Судится снимок индекса.
if printf '%s\n' "$CHANGED" | grep -qE '^(STATE\.md|docs/handover/SESSION-HANDOFF-[^/]*\.md)$'; then
    гейт "ожидания_владельца" python3 "$SNAP_DIR/scripts/check-owner-waits.py" --repo "$SNAP_DIR"
fi

# ── 2в. Писатель карты берёт общий лок ──────────────────────────────────────
гейт "писатели_карты" python3 "$SNAP_DIR/scripts/check-map-writers.py"

# ── 2г-0. Коммит отката укладки ─────────────────────────────────────────────
# Откат возвращает прежнее состояние, блокировать его нельзя. Признак — архив отката
# от update.py, чей журнал покрывает каждый путь коммита (не голая переменная).
# Судится слово, не код: прежний layout_journal.py без двери вышел бы нулём молча.
ROLLBACK_CONFIRMED=0
WRITERS_ARGS=()
if [ -n "${HARNESS_LAYOUT_ROLLBACK:-}" ]; then
    ROLLBACK_WORD=$(python3 "$SNAP_DIR/scripts/lib/layout_journal.py" --коммит-отката \
        "$HARNESS_LAYOUT_ROLLBACK" 2>&1) || true
    echo "[pre-commit] $ROLLBACK_WORD"
    if [ "$ROLLBACK_WORD" = "коммит отката укладки $HARNESS_LAYOUT_ROLLBACK" ]; then
        ROLLBACK_CONFIRMED=1
        WRITERS_ARGS=(--rollback "$HARNESS_LAYOUT_ROLLBACK")
    fi
fi

# ── 2г. Журналы: одна дверь записи, реестр ↔ код ────────────────────────────
# Прямая дозапись в журнал мимо emit и журнал без строки реестра краснят коммит;
# долг (journals.yaml) только сокращается. Диск и потери судит прогон ворот.
гейт "писатели_журналов" на_снимке python3 "$SNAP_DIR/scripts/check-event-writers.py" --root "$SNAP_DIR" \
    ${WRITERS_ARGS[@]+"${WRITERS_ARGS[@]}"}
гейт "реестр_журналов" на_снимке python3 "$SNAP_DIR/scripts/check-event-writers.py" --root "$SNAP_DIR" --registry

# ── 2г-1. Библиотека процессов ↔ источники запуска ──────────────────────────
# На КАЖДОМ коммите, не только при правке библиотеки: новый демон, хук или строка крона
# без записи ломают библиотеку, не трогая её файлов.
# --project-dir — боевой префикс: живой crontab пишет пути проекта, а не снимка. Код 3 судьи
# (источник недоступен) — не 77, гейт красный: пустой живой список не выдаётся за «чисто».
гейт "библиотека_процессов" на_снимке python3 "$SNAP_DIR/scripts/check-process-library.py" --root "$SNAP_DIR" --project-dir "${PROJECT_DIR:-$PWD}"

# ── 2д. system-jobs.yaml порождён из process-library.yaml ───────────────────
# Расписание правят в библиотеке; ручная правка блока или забытая перегенерация краснят коммит.
if printf '%s\n' "$CHANGED" | grep -qE '^(harness/config/(system-jobs|process-library)\.yaml|scripts/build-system-jobs\.py|scripts/lib/process_library\.py)$'; then
    гейт "сборка_system-jobs" python3 "$SNAP_DIR/scripts/build-system-jobs.py" --check
fi

# ── 2е. Живая проверка: записи доказаны следом ──────────────────────────────
# Судья идёт около 10 с, поэтому зовётся только когда в индексе есть её данные. Берётся из
# снимка индекса (К-4), а не с диска; документ не сверяет — его свежесть судят ворота.
# Код судьи кроме 0 и 1 (упал) гейт тоже краснит: тихий пропуск был бы «зелёным» без суда.
# Судья зовётся и при probe-mutations.yaml и invariants.yaml: их записи он читает. dev-map.yaml
# не включён: карта меняется почти в каждом коммите, а судья идёт ~10 с. Переменные путей
# снимаются, чтобы судья судил снимок индекса, а не окружение того, кто коммитит.
# HARNESS_LOG_DIR не снимается: по нему судья находит слова владельца для класса B2.
if printf '%s\n' "$CHANGED" | grep -qE '^harness/config/(live-check-[^/]*|mechanisms|probe-mutations|invariants)\.yaml$'; then
    гейт "живая_проверка" env -u HARNESS_MECHANISMS -u HARNESS_LIVE_CHECK_STATE \
        -u HARNESS_LIVE_CHECK_CLASSES -u HARNESS_LIVE_CHECK_DOC -u HARNESS_LIVE_CHECK_UNITS \
        -u HARNESS_DEVMAP -u HARNESS_PROBE_MUTATIONS -u HARNESS_INVARIANTS \
        python3 "${PRECOMMIT_LIVE_CHECK_JUDGE:-$SNAP_DIR/scripts/build-live-check-list.py}" --данные
fi

# ── 2ж. «Кто зовёт» и архитектура — по предмету коммита, база — HEAD ───────
# 12.12.2026 паспорт пробы без вызова и карточка вне реестра вошли в master: оба
# сторожа звались только воротами. Полный «кто зовёт» идёт минуты, поэтому здесь —
# механизмы и карточки коммита. Правка реестра частей судит карту целиком.
git show HEAD:harness/config/mechanisms.yaml > "$STAGE_TMP/mechanisms-head.yaml" 2>/dev/null || true
гейт "кто_зовёт" python3 "$SNAP_DIR/scripts/check-who-calls.py" --коммит "$STAGE_TMP/mechanisms-head.yaml" <<< "$CHANGED"
if printf '%s\n' "$CHANGED" | grep -qE '^(dev-map\.yaml|harness/config/(architecture|mechanisms)\.yaml)$'; then
    git show HEAD:dev-map.yaml > "$STAGE_TMP/dev-map-head.yaml" 2>/dev/null || true
    MAP_BASE="$STAGE_TMP/dev-map-head.yaml"
    printf '%s\n' "$CHANGED" | grep -qx 'harness/config/architecture.yaml' && MAP_BASE=""
    гейт "архитектура" env -u HARNESS_ARCHITECTURE -u HARNESS_USTROJSTVO -u HARNESS_DEVMAP \
        ARCHITECTURE_BASE_DEVMAP="$MAP_BASE" python3 "$SNAP_DIR/scripts/check-architecture.py"
fi

# ── 2з. Страница архитектуры собрана из данных этого же коммита ────────────
# Сверку звали только ворота: механизм без пересборки страницы проходил коммит и краснил ночь.
# Страницы в снимке нет (копия) — сборщик молчит с кодом 0.
if grep -qE '^(docs/АРХИТЕКТУРА-МОДУЛЕЙ\.html|harness/config/((mechanisms|modules|modes|architecture|journals|process-library)\.yaml|process-library\.json)|scripts/build-architecture-page\.py)$' <<< "$CHANGED"; then
    гейт "страница_архитектуры" python3 "$SNAP_DIR/scripts/build-architecture-page.py" --проверить
fi

syntax_gate

# ── 3б. Кириллические имена переменных в staged-скриптах ────────────────────
# bash такие имена НЕ берёт и печатает в ошибку САМО ЗНАЧЕНИЕ. Сторож команд
# держит это правило с 12.08.2026, но видит только НАБРАННЫЕ команды: файл,
# записанный редактором, шёл мимо. 09.09.2026 так дважды за вечер, и во второй
# раз в лог уехала строка подключения с паролем. Гейт закрывает второй путь.
гейт "кириллица_в_именах" python3 "$SCRIPT_DIR/check-cyrillic-in-names.py" <<< "$CHANGED"

file_names_gate
[ "$ROLLBACK_CONFIRMED" = 1 ] || comment_history_gate

# ── 3г. Середина пайплайна: у крупной задачи есть спека и ревью спеки ───────
# Первый пункт владельца 11.09: «Задачу крупного тира не коммитить без файла
# спеки, привязанного к её id». Уровень считает замер коммита, не моя заявка.
гейт "пайплайн" python3 "$SCRIPT_DIR/check-pipeline.py"
# Шаг «безопасность», часть 1: правила кода по индексу. Жёлтый: прогон
# отмечается только на коммитах с задетым классом, подъём — общими порогами.
гейт "безопасность" python3 "$SCRIPT_DIR/check-security.py" --staged

# ── 3д. Тесты до кода: новый модуль приходит вместе с тестом ────────────────
# Второй пункт владельца 11.09. Пока жёлтый: правило новое, база ненулевая
# (75 коммитов истории), а краснящий с первого дня гейт отключают.
гейт "тесты_до_кода" python3 "$SCRIPT_DIR/check-tests-first.py"

# ── 3д2. Прополка без потерь: строка приказов уходит только в архив ────────
# Спека личности и политики §5.3. Хук судит индекс коммита против HEAD (--staged)
# на снимке: мерка HEAD~ и рабочего дерева винила коммит за потерю предыдущего и
# за чужую неиндексированную правку, а из worktree — смотрела в главное дерево.
гейт "прополка_без_потерь" на_снимке python3 "$SNAP_DIR/scripts/check-memory-weeding.py" --staged

# ── 3е. Импорт ведёт в существующий модуль ─────────────────────────────────
# Перевод имён файлов на латиницу оставил 171 импорт продукта указывать на
# исчезнувшее имя (формы «from .модуль import» и «from пакет.модуль import»).
# Линтер этого не видит — он проверяет имена, а не существование модуля.
гейт "семена" python3 "$SNAP_DIR/scripts/check-seed-templates.py"
гейт "импорты" на_снимке python3 "$SNAP_DIR/scripts/check-imports.py"

# ── 3е2. Конфиг читают общим загрузчиком, а не голым source ────────────────
# Голый `source` конфига делает файл СТАРШЕ окружения: проба, задающая ключ
# в окружении, играет на боевом. Так 12.09.2026 «/model fable» ушла в рабочую
# панель агента — сессия сменила модель посреди работы.
гейт "загрузка_конфига" python3 "$SNAP_DIR/scripts/check-config-loading.py"

# ── 3е3. Функция оболочки определена выше своего вызова ────────────────────
# bash читает файл сверху вниз: вызов выше определения уходит в PATH, печатает
# «command not found» и возвращает пусто. shellcheck такого правила не имеет.
гейт "функция_до_определения" python3 "$SNAP_DIR/scripts/check-function-before-definition.py"

# ── 3е-2. Скил не отстал от своей главы ─────────────────────────────────────
# Скил — дословная копия куска главы, а генератор зовут КОМАНДОЙ. Правка главы
# без перегенерации оставляет агента работать по устаревшему правилу, и он
# уверен, что прав. Гейт зовётся только когда в коммите есть глава или скил:
# сборка читает 860 КБ глав, и гонять её на каждом коммите незачем.
if printf '%s\n' "$CHANGED" | grep -qE '^(UNIFIED/|harness/skills/|harness/BUILD-SKILLS\.py)'; then
    гейт "скилы_от_глав" python3 "$SCRIPT_DIR/../harness/BUILD-SKILLS.py" --сверить
fi

# ── 3ж. Расписания и юниты зовут существующие файлы ─────────────────────────
# Переименование файла в репозитории ломает вызов в /etc/cron.d и systemd
# молча: гейты судят репозиторий, а расписания живут вне его.
гейт "внешние_вызовы" на_снимке python3 "$SNAP_DIR/scripts/check-external-callers.py"

# ── 3з0. Коммит отката укладки гейтами чистоты не судится ───────────────────
# Копия сети 09.12.2026 осталась на половине отката: его коммит упал на 3з и 3з2.
if [ "$ROLLBACK_CONFIRMED" = 1 ]; then
    echo "[pre-commit] гейты чистоты (харнес_не_чист, карточки_в_коммите) коммит отката не судят"
else
# ── 3з. Имя продукта не просачивается в харнес ──────────────────────────────
# Судится СПИСОК КОММИТА, а не всё дерево: гейт ворот проверяет целиком, а
# здесь важно не пустить новое вхождение (владелец 12.09.2026).
printf '%s\n' "$CHANGED" | python3 "$SNAP_DIR/scripts/check-harness-clean.py" --список \
    || fail "харнес_не_чист"

# ── 3з2. id карточки карты не входит в файл сборки ──────────────────────────
# Замок сборки ловит id только при публикации: чужой коммит вписал id в пробу
# после вычистки, и релиз 0.11.1 снова встал. Судятся только ДОБАВЛЕННЫЕ
# строки — уже лежащие не блокируют чужие коммиты.
гейт "карточки_в_коммите" python3 "$SNAP_DIR/scripts/check-commit-map-ids.py"
fi

map_gates

# ── 5. Линтеры кода продукта — данными, не кодом ────────────────────────────
# Гоняются, только когда тронут САМ продукт. Владелец 11.09.2026: «давай теперь
# разделим проект харнеса и продукт <…> чтобы продукт не мешал». Замер: линтер и
# тесты продукта шли на КАЖДОМ коммите харнеса — полторы-пять секунд и целый
# каталог зависимостей ради правки, которая продукта не касается.
# Каталог продукта — ДАННЫЕ (PRODUCT_DIR в harness.conf): у другого проекта он
# называется иначе, а «app» в коде харнеса — чужое имя в общем инструменте.
PRODUKT_TRONUT=0
if [ -n "${PRODUCT_DIR:-}" ]; then
    printf '%s\n' "$CHANGED" | grep -q "^${PRODUCT_DIR}/" && PRODUKT_TRONUT=1
else
    PRODUKT_TRONUT=1      # каталог не назван — судим как раньше, всё подряд
fi
if [ -n "${PRODUCT_LINT_CMD:-}" ] && [ "$PRODUKT_TRONUT" = 0 ]; then
    echo "[pre-commit] линтер продукта пропущен: файлов ${PRODUCT_DIR}/ в коммите нет"
elif [ -n "${PRODUCT_LINT_CMD:-}" ]; then
    # «Не смог проверить» и «нарушено» — разные ответы. Продукт выключен
    # 21.09.2026 по слову владельца, и его окружения (.venv, node_modules) на
    # сервере нет: линтер падал на «.venv/bin/ruff: No such file or directory»
    # и блокировал ЛЮБОЙ коммит, задевший файл продукта, — включая правку
    # комментария. Гейт, который нельзя пройти, обходят или отключают.
    # Судит СОСТОЯНИЕ, а не догадка: выключенным продукт считается по записи
    # выключателя (scripts/product-power.sh), она же поднимает его обратно.
    PRODUCT_POWER_STATE="${PRODUCT_POWER_STATE:-$PANEL_STATE_DIR/product-power.json}"
    PRODUKT_VYKLYUCHEN=0
    [ -s "$PRODUCT_POWER_STATE" ] && PRODUKT_VYKLYUCHEN=1
    if [ "$PRODUKT_VYKLYUCHEN" = 1 ]; then
        echo "[pre-commit] линтер продукта НЕ ПРОГНАН: продукт выключен, окружения нет"
        echo "    ($PRODUCT_POWER_STATE). Поднять: bash scripts/product-power.sh on"
        echo "    Изменения в ${PRODUCT_DIR}/ этим коммитом линтером НЕ проверены."
    else
        echo "[pre-commit] линтер продукта: $PRODUCT_LINT_CMD"
        bash -c "$PRODUCT_LINT_CMD" || fail "product_lint"
    fi
else
    # Не молча: пустой ключ — честная строка, чтобы отсутствие линтера было
    # видно в каждом прогоне, а не выяснилось через месяц.
    echo "[pre-commit] язык продукта не задан — линтер добавится с первой задачей (PRODUCT_LINT_CMD в harness.conf)"
fi

# ── 6. Гейты установленных возможностей — данными, не кодом ─────────────────
# Крупный набор (мобильная разработка и подобные) может принести свой гейт
# файлом гейты/*.py. Запускаются ТОЛЬКО у установленных возможностей: пока
# набора нет, ни одного лишнего гейта в коммите не появляется.
# Список staged-файлов уходит гейту на stdin — он сам решает, применим ли он.
CAPS_DIR="${PROJECT_DIR:-$PWD}/harness/vozmozhnosti"
caps_gates=0
if [ -d "$CAPS_DIR" ]; then
    for pack in "$CAPS_DIR"/*/; do
        [ -f "${pack}.установлено" ] || continue
        [ -d "${pack}gates" ] || continue
        for gate in "${pack}gates"/*.py; do
            [ -f "$gate" ] || continue
            caps_gates=$((caps_gates + 1))
            echo "[pre-commit] гейт возможности $(basename "$pack"): $(basename "$gate")"
            printf '%s\n' "$CHANGED" | python3 "$gate" || fail "$(basename "$pack")/$(basename "$gate" .py)"
        done
    done
fi
[ "$caps_gates" = 0 ] && echo "[pre-commit] установленных возможностей со своими гейтами нет"

# ── 6б. Манифест эталона в пакете сходится со слоем 1 ───────────────────────
# Раскладка печатает эталон личности из пакета (sudo self-seal <пакет>), а манифест
# пакета пишет только дверь согласия на публикацию: две правки ролей 13.11.2026
# оставили его старым, и печать отказала бы «sha256 не сошёлся». Судится пакет на
# диске — его и печатает раскладка; зовётся, когда коммит трогает слой 1.
if printf '%s\n' "$CHANGED" | grep -qE '^(harness/self/|scripts/check-self-manifest\.py$)'; then
    гейт "манифест_эталона" python3 "$SNAP_DIR/scripts/check-self-manifest.py"
fi

# ── 7. Пакет-источник не расходится с проектом ──────────────────────────────
# Раскладка копирует ПАКЕТ → ПРОЕКТ: правка, сделанная только в $PROJECT_DIR,
# умрёт при следующем razlozhit-harnes.sh — молча. Улика 11.08.2026: четыре
# починки приёмки синхронизированы агентом ПО ПАМЯТИ. Правило на внимании —
# правило без носителя, поэтому здесь код.
гейт "package_sync" python3 "$SCRIPT_DIR/compare-with-package.py" <<< "$CHANGED"

# ── 8. Долг кода не растёт ──────────────────────────────────────────────────
[ "$ROLLBACK_CONFIRMED" = 1 ] || code_debt_gate

подвести
journal pass ""
echo "[pre-commit] все гейты пройдены"
# Коммит — рубеж, на котором несрочное сообщение владельца ждёт прочтения
# (диспетчер шаг не прерывает). Напоминание держала память смены, и 13.10.2026
# сообщение пролежало 10 минут через три коммита. Коммит не валит — называет.
inbox_unread=$({ find "$LOG_DIR/inbox" -maxdepth 1 -type f -name '*.txt' 2>/dev/null || true; } | wc -l)
[ "$inbox_unread" -gt 0 ] \
  && echo "[pre-commit] ВХОДЯЩИЕ: $inbox_unread непрочитанных в $LOG_DIR/inbox — прочитай до следующего шага"
exit 0
