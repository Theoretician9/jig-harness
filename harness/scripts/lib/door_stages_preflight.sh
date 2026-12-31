# shellcheck shell=bash
# door_stages_preflight.sh — часть этапов выката (door_stages.sh): суд ключей и команд стека до выката.
# Сама не запускается: её подключает door_stages.sh.

# ── Предусловия, исполнитель шагов, тестовый этап, шаги прода (фаза 3б) ──────

# Имена шагов под потолком (STACK_STEP_TIMEOUTS). Ключ с неизвестным именем отказывает: опечатка
# «biuld=1800» иначе молча оставила бы сборку на потолке по умолчанию. Умолчание одно на все шаги:
# честная сборка образа укладывается, а зависший шаг с локом в руке не должен висеть часами.
DOOR_STEP_NAMES="pull build scan busy migrate release frontend proxy smoke rollback"
DOOR_STEP_DEFAULT_SEC=1800
declare -A DOOR_LIMIT=()
DOOR_OUT=""        # хвост вывода последнего шага
DOOR_WHY=""        # причина провала последнего шага словами
DEPLOY_CAVEATS=""  # необязательные шаги, упавшие при живом стеке — слова итога
PUBLIC_SIDE_OK=1   # 0 — упал прокси, фронт или смоук: люди могут не увидеть нового, объявлять рано
TESTS_NOTE=""      # что случилось с тестовым этапом — слова итога
SCAN_NOTE=""       # скан пропущен — слова итога (выкат без скана не выглядит сканированным)
ROLLED_TO=""       # к какой версии вернул откат (ставит restore_images)

door_limit_of() { printf '%s' "${DOOR_LIMIT[$1]:-$DOOR_STEP_DEFAULT_SEC}"; }

door_limits_parse() {
    local pair name sec
    DOOR_LIMIT=()
    for pair in ${STACK_STEP_TIMEOUTS:-}; do
        name=${pair%%=*}; sec=${pair#*=}
        case " $DOOR_STEP_NAMES " in
            *" $name "*) ;;
            *) say "ОШИБКА: STACK_STEP_TIMEOUTS: неизвестный шаг «$name» (известны: $DOOR_STEP_NAMES) — выкат отменён до ворот"; return 1 ;;
        esac
        [[ $sec =~ ^[1-9][0-9]*$ ]] \
            || { say "ОШИБКА: STACK_STEP_TIMEOUTS: у шага $name нужно положительное число секунд, а не «$sec» — выкат отменён до ворот"; return 1; }
        DOOR_LIMIT[$name]=$sec
    done
}

# Шаги прода идут `sudo -n -u STACK_RUN_AS`: от root строка конфига исполнялась бы с
# чужими правами, от агента — без разделения. Пусто — шаги от агента, копии без отдельного
# пользователя не ломаются. Отказ ДО тестов: ветка не должна успеть собраться и пройти тесты
# под ключом, который всё равно откажет.
door_run_as_ok() {
    local user=${STACK_RUN_AS:-} uid
    [ -n "$user" ] || return 0
    uid=$(id -u "$user" 2>/dev/null) \
        || { say "ОШИБКА: STACK_RUN_AS «$user» в $HARNESS_CONF — такого пользователя нет — выкат отменён до тестов"; return 1; }
    if [ "$uid" = 0 ] || [ "$user" = root ] || [ "$user" = "$(id -un)" ]; then
        say "ОШИБКА: STACK_RUN_AS «$user» в $HARNESS_CONF — root или пользователь агента; нужен отдельный пользователь продукта или пустой ключ — выкат отменён до тестов"
        return 1
    fi
    # Каждый шаг прода идёт `sudo -n -u`: пользователь, под которого sudo не пускает, ронял бы
    # выкат после тестов и тега, а не до них.
    sudo -n -u "$user" true >/dev/null 2>&1 </dev/null \
        || { say "ОШИБКА: STACK_RUN_AS «$user» в $HARNESS_CONF — «sudo -n -u $user true» не прошёл (нужно право sudo без пароля на этого пользователя) — выкат отменён до тестов"; return 1; }
}

# Подкоманды compose, которые поднимают службы. Остальные подкоманды (список замкнут) ставят границу:
# слово «run» после `build` — довод сборки, а не подкоманда.
COMPOSE_RAISING="up start restart run"
COMPOSE_OTHER="build pull push down stop kill create config ps logs exec cp images ls pause unpause port rm top version watch events"
# Флаги compose со значением: «--profile build» — имя профиля, не подкоманда.
COMPOSE_VALUE_FLAGS="-f --file -p --project-name --profile --env-file --project-directory"

# Поднимает ли команда $1 службы через compose: судится по словам каждого простого вызова
# (границы — ; & |). `npm run build` — не compose, `run` здесь только подкоманда compose.
compose_raises_services() {
    local line word words in_compose skip
    while IFS= read -r line; do
        read -ra words <<<"$line"
        in_compose=0
        skip=0
        for word in ${words[@]+"${words[@]}"}; do
            if [ "$in_compose" = 0 ]; then
                case $word in compose|docker-compose|*/docker-compose) in_compose=1 ;; esac
                continue
            fi
            if [ "$skip" = 1 ]; then skip=0; continue; fi
            case " $COMPOSE_VALUE_FLAGS " in *" $word "*) skip=1; continue ;; esac
            case " $COMPOSE_RAISING " in *" $word "*) return 0 ;; esac
            case " $COMPOSE_OTHER " in *" $word "*) break ;; esac
        done
    done < <(tr ';&|' '\n' <<<"$1")
    return 1
}

# Р-1: сборка идёт ДО «Да» (§5.1). Её команда с compose up/start/restart/run поднимает прод без
# одобрения — есть STACK_RELEASE_CMD или нет: подъём живёт только в нём, после миграций.
door_build_keeps_prod_ok() {
    local key
    for key in STACK_BUILD_CMD STACK_BUILD_NOCACHE_CMD; do
        if compose_raises_services "${!key:-}"; then
            say "ОШИБКА: $key в $HARNESS_CONF поднимает службы (compose $COMPOSE_RAISING) — сборка идёт до «Да» и обновила бы прод без одобрения; оставь в $key только сборку образов, а подъём служб вынеси в STACK_RELEASE_CMD — выкат отменён до сборки"
            return 1
        fi
    done
}

# Числовые ключи судятся до сборки: «4s» обрывала арифметику health_ok, и мёртвая живость
# выходила «выкачено» кодом 0; «4G» молча ломала порог памяти тестов.
door_numbers_ok() {
    local key
    for key in DEPLOY_HEALTH_WAIT_SEC DEPLOY_HEALTH_ONCE_SEC STACK_CHECK_MIN_FREE_MB STACK_BUILD_MIN_FREE_MB STACK_KEEP_RELEASE_TAGS STACK_BUSY_WAIT_SEC; do
        [[ ${!key:-0} =~ ^(0|[1-9][0-9]*)$ ]] \
            || { say "ОШИБКА: $key в $HARNESS_CONF — нужно целое число без знака и единиц, а не «${!key}» — выкат отменён до сборки"; return 1; }
    done
}

# Ключи тестового этапа судятся тут же: отказ после сборки образа стоил бы минут.
door_checks_keys_ok() { [ -z "${STACK_CHECKS_FILE:-}" ] || dchk_keys_ok; }

# Политика скана — ключ-перечисление: опечатка («critical») не должна молча стать «не судить».
SCAN_POLICIES="warn critical-fixable"
door_scan_policy_ok() {
    local policy=${STACK_SCAN_POLICY:-critical-fixable}
    case " $SCAN_POLICIES " in
        *" $policy "*) return 0 ;;
    esac
    say "ОШИБКА: STACK_SCAN_POLICY «$policy» в $HARNESS_CONF — допустимо: $SCAN_POLICIES — выкат отменён до сборки"
    return 1
}

# Сверки списков служб с compose продукта. Один разбор на две сверки: `plan` (до сборки: расходятся
# ли выкат и подъём отката, остались ли службы того же кода вне выката) и `nets` (после выката:
# какие сети compose ждём у каждой названной службы). Конфиг compose — JSON
# (`docker compose config --format json`) на дескрипторе 3 (stdin занят текстом разбора), пустой —
# сверки по конфигу молчат.
#   plan <build> <release> <up> <not_deployed> → строки отказов, код 1 если они есть
#   nets <release>                              → строки «служба сеть»
#   globals <release>                           → ключи compose до `up` (-f, -p…), строка на слово
door_compose_tool() {
    python3 -I - "$@" <<'PY'
import json, re, shlex, sys

GLOBAL_VALUE = {"-f", "--file", "-p", "--project-name", "--profile", "--env-file", "--project-directory"}
VERB_VALUE = {
    "up": {"--scale", "-t", "--timeout", "--pull", "--attach", "--no-attach", "--exit-code-from", "--wait-timeout"},
    "build": {"--build-arg", "-m", "--memory", "--progress", "--ssh", "--secret", "--builder"},
}


def compose_calls(cmd):
    """Слова после `compose` в каждом compose-вызове команды cmd."""
    for line in re.split(r"[;&|\n]+", cmd or ""):
        try:
            words = shlex.split(line)
        except ValueError:
            continue
        for i, word in enumerate(words):
            if word in ("compose", "docker-compose") or word.endswith("/docker-compose"):
                yield words[i + 1:]
                break


def verb_services(cmd, verb):
    """Службы, названные после подкоманды verb в каждом compose-вызове команды cmd."""
    return [name for words in compose_calls(cmd) for name in after_verb(words, verb)]


def verb_at(words):
    i = 0
    while i < len(words) and words[i].startswith("-"):
        i += 2 if words[i] in GLOBAL_VALUE else 1
    return i


def up_globals(cmd):
    """Ключи compose (-f, -p, --profile…) первого вызова `up`: дверь читает тот проект, что выкат."""
    for words in compose_calls(cmd):
        i = verb_at(words)
        if words[i:i + 1] == ["up"]:
            return words[:i]
    return []


def after_verb(words, verb):
    i = verb_at(words)
    if i >= len(words) or words[i] != verb:
        return []
    out, skip = [], False
    for word in words[i + 1:]:
        if skip:
            skip = False
        elif word in VERB_VALUE[verb]:
            skip = True
        elif not word.startswith("-"):
            out.append(word)
    return out


def load_config():
    with open(3, encoding="utf-8", closefd=False) as fh:
        text = fh.read().strip()
    return json.loads(text) if text else {}


def build_key(spec):
    build = spec.get("build")
    if not isinstance(build, dict) or not build.get("context"):
        return None
    return (build["context"], build.get("dockerfile") or "Dockerfile")


def not_deployed(raw):
    names, problems = set(), []
    for line in (raw or "").splitlines():
        if not line.strip():
            continue
        name, _, why = line.partition(":")
        if not name.strip() or not why.strip():
            problems.append(f"ОШИБКА: STACK_NOT_DEPLOYED: строка «{line.strip()}» — нужно «<служба>: <почему>»")
        names.add(name.strip())
    return names, problems


def plan(build, release, up, raw_exceptions):
    problems = []
    released = verb_services(release, "up")
    raised = verb_services(up, "up")
    if released and raised and set(released) != set(raised):
        only_release = sorted(set(released) - set(raised))
        only_up = sorted(set(raised) - set(released))
        problems.append(
            "ОШИБКА: службы STACK_RELEASE_CMD и STACK_UP_CMD (подъём при откате) расходятся"
            + (f"; только в выкате: {' '.join(only_release)}" if only_release else "")
            + (f"; только в подъёме отката: {' '.join(only_up)}" if only_up else "")
            + " — откат поднял бы не тот набор; выровняй списки — выкат отменён до сборки")
    excused, bad = not_deployed(raw_exceptions)
    problems += bad
    services = load_config().get("services", {})
    if not services:
        return problems
    built = verb_services(build, "build") or [n for n, spec in services.items() if build_key(spec)]
    keys = {build_key(services[n]) for n in built if n in services} - {None}
    if released:
        for name, spec in services.items():
            if build_key(spec) in keys and name not in released and name not in excused:
                problems.append(
                    f"ОШИБКА: служба {name} собрана из того же кода (build {build_key(spec)[0]}, {build_key(spec)[1]}), "
                    f"что службы STACK_BUILD_CMD, но не названа в STACK_RELEASE_CMD — после «выкачено» она осталась бы "
                    f"на старом образе; добавь её в STACK_RELEASE_CMD или назови исключение: "
                    f"STACK_NOT_DEPLOYED=\"{name}: <почему>\" — выкат отменён до сборки")
    return problems


def nets(release):
    spec = load_config()
    project = spec.get("name", "")
    declared = spec.get("networks") or {}
    for name in verb_services(release, "up"):
        service = (spec.get("services") or {}).get(name)
        # network_mode (host, service:…) — сетей compose у службы нет, адреса ждать не в чем.
        if service is None or service.get("network_mode"):
            continue
        for key in (service.get("networks") or {"default": None}):
            print(name, (declared.get(key) or {}).get("name") or f"{project}_{key}")


if sys.argv[1] == "plan":
    found = plan(*sys.argv[2:6])
    print("\n".join(found))
    sys.exit(1 if found else 0)
if sys.argv[1] == "globals":
    print("\n".join(up_globals(sys.argv[2])))
    sys.exit(0)
nets(sys.argv[2])
PY
}

# docker в каталоге продукта, от пользователя шагов прода — как идёт сам выкат.
prod_docker() {
    local runner=()
    [ -z "${STACK_RUN_AS:-}" ] || runner=(sudo -n -u "$STACK_RUN_AS")
    (cd "$(prod_dir)" && "${runner[@]+"${runner[@]}"}" docker "$@") </dev/null 6>&- 7>&- 8>&-
}

# compose с ключами вызова `up` из STACK_RELEASE_CMD: без них `config` и `ps` читали бы файл и
# проект по умолчанию, а не те, что выкатываются.
prod_compose() {
    local flags=()
    mapfile -t flags < <(door_compose_tool globals "${STACK_RELEASE_CMD:-}" | sed '/^$/d')
    prod_docker compose "${flags[@]+"${flags[@]}"}" "$@"
}

# Сверка служб ДО сборки: выкат и подъём отката называют один набор, а служба того же кода, что
# собирается, не остаётся без пересоздания молча (иначе «deploy ok» при старом образе). Compose
# не ответил (docker ещё не виден до ensure_docker) — сверка по конфигу пропущена вслух; выкат
# пройдёт её на втором заходе, после перезапуска под sg.
door_services_ok() {
    local cfg problems
    cfg=$(prod_compose config --format json 2>/dev/null) \
        || say "сверка служб с compose пропущена: docker compose config не ответил в $(prod_dir)"
    problems=$(door_compose_tool plan "${STACK_BUILD_CMD:-}" "${STACK_RELEASE_CMD:-}" "${STACK_UP_CMD:-}" "${STACK_NOT_DEPLOYED:-}" 3<<<"$cfg") && return 0
    printf '%s\n' "$problems"
    return 1
}

door_preflight() { door_numbers_ok && door_build_keeps_prod_ok && door_limits_parse && door_run_as_ok && door_checks_keys_ok && dchk_load_keys_ok && door_scan_policy_ok && door_services_ok; }

DOOR_PARTS_READ+=" stages_preflight"   # последняя строка части: её ждёт door_parts_whole
