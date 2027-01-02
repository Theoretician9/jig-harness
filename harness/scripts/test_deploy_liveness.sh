#!/usr/bin/env bash
# Проба: живость выката и сверка служб выката с compose продукта (пачка P1 «выкат-дверь»,
# письма копий sample-35 и sample-11 21–22.11.2026).
#
# Что охраняет.
#   Ж-1  health_once без предела времени: команда живости, принявшая соединение и не
#        отвечающая, вешала дверь с замком дерева в руке (DEPLOY_HEALTH_WAIT_SEC считал
#        попытки, а не время). Контракт: DEPLOY_HEALTH_ONCE_SEC — потолок одной попытки.
#   Ж-2  Команда живости не знала фазы: строгая проверка схемы на откате давала «АВАРИЯ»
#        живому стеку. Контракт: health_ok экспортирует DEPLOY_HEALTH_PHASE =
#        release (без довода — главный вызов deploy.sh) | rollback | optional.
#   Ж-3  Подъём отката после обрыва (raise_restored_services) говорил «подняты», не спросив
#        живость. Контракт слов: «живость подтверждена» | «живость НЕ подтверждена».
#   Ж-4  Живость шла из каталога вызывающего, а шаги — из каталога продукта.
#   Ж-5  Списки служб STACK_RELEASE_CMD и STACK_UP_CMD расходятся молча: откат поднимает
#        не тот набор. Контракт: план (door_preflight) называет службу из разницы.
#   С-1  Службы, собранные из того же build-контекста, что служба STACK_BUILD_CMD, но
#        не названные в STACK_RELEASE_CMD, 11 суток не пересоздавались при «deploy ok».
#        Контракт: план называет такую службу (отказ или предупреждение — решение кода);
#        законное исключение — ключ STACK_NOT_DEPLOYED="<служба>: <почему>"; служба
#        только с image и служба другого контекста не называются.
#   С-2  Пересозданная служба осталась без адреса в сети compose, а живость по порту хоста
#        зелёная (sample-11). Контракт: release_services ставит RELEASE_OK=0 и
#        называет сеть, если у пересозданной службы нет IP в сети, объявленной в compose.
#   С10-C* Итог и откат (sample-11 10.12): строка итога укладывается в 16 КБ с id образов;
#        «стек на прошлой версии» — только когда идущие контейнеры всех образов на id отката,
#        иначе «откат частичный» и АВАРИЯ; упавшая STACK_ROLLBACK_CMD показывает вывод.
#   Ш-*  Примеры шаблона harness.conf: curl живости с пределом, миграции не `compose exec`
#        (старый контейнер), ключи живости и пересоздания — строками KEY="" в шаблоне.
#
# Стенд свой: каталог в tmp, копия scripts/ (дверь вне PROJECT_DIR машины, паспорт ей
# называет HARNESS_DOOR_STAND_HOME), подставной docker (python) через PATH. Живой docker
# и живой стек не трогаются. Функции двери судятся подключением копии lib/door_stages.sh;
# сверки плана — запуском `deploy.sh --план` (ни сборки, ни лока, ни ворот).
# Подставной docker понимает: `compose … config [--services|--format json]`,
# `compose … up|build|…`, `compose … ps [-q|--format json] [служба]`,
# `ps -q --filter label=com.docker.compose.service=<служба>`, `[container] inspect` без
# формата и с форматами {{json .NetworkSettings.Networks}}, {{json .NetworkSettings}},
# {{json .}}, `network inspect <сеть>` (без формата и {{json .Containers}}). Чужой формат —
# отказ словами «стенд: формат … не понят» в stderr, а не молчаливое «пусто».
#
#   bash scripts/test_deploy_liveness.sh        (только фоном)
# Итог: «ЖИВОСТЬ-ВЫКАТА: путей N, неудач M»; код 0 — неудач нет.
set -uo pipefail
export LC_ALL=C.UTF-8

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
TEMPLATE="$HERE/../harness/config/harness.conf"
paths=0
fails=0

itog() {  # $1=ждём $2=вышло $3=имя
    paths=$((paths + 1))
    if [ "$1" = "$2" ]; then printf '  ок    %s\n' "$3"
    else printf '  ПЛОХО %s: ждали «%s», вышло «%s»\n' "$3" "$1" "$2"; fails=$((fails + 1)); fi
}
# here-string, не конвейер: grep -q под pipefail давал SIGPIPE printf (как в соседях).
has() { grep -qF -- "$2" <<<"$1" && echo да || echo нет; }

STAND=$(mktemp -d -t proba-deploy-liveness-XXXXXX)
trap 'rm -rf "$STAND"' EXIT

HARNESS="$STAND/harnes"
PRODUCT="$STAND/produkt"
UNIT_TREE="$STAND/prod-unit"
ELSEWHERE="$STAND/drugoj"
FAKEBIN="$STAND/bin"
COPY="$STAND/scripts"
mkdir -p "$HARNESS" "$PRODUCT" "$UNIT_TREE" "$ELSEWHERE" "$FAKEBIN" "$STAND/zhurnal" "$STAND/sekrety" "$COPY"
cp "$HERE/deploy.sh" "$HERE/check-secrets.sh" "$COPY/"
cp -r "$HERE/lib" "$COPY/"

# ── подставной docker ────────────────────────────────────────────────────────
cat > "$FAKEBIN/docker" <<'PY'
#!/usr/bin/env python3
# Подставной docker пробы живости: compose читается из $DOCKER_COMPOSE_JSON (JSON — тоже YAML),
# адрес контейнера в его сети — $NET_IP (пусто — контейнер в сети без адреса, как у копии).
import json, os, sys

args = sys.argv[1:]
with open(os.environ.get("DOCKER_JOURNAL", "/dev/null"), "a", encoding="utf-8") as fh:
    fh.write(" ".join(args) + "\n")
VALUE_FLAGS = {"-f", "--file", "-p", "--project-name", "--profile", "--env-file", "--project-directory"}


def compose_file_flag():
    """`compose -f <файл>` до подкоманды: дверь обязана читать тот же файл, что выкат."""
    words = args[1:] if args[:1] == ["compose"] else []
    for i, w in enumerate(words[:-1]):
        if not w.startswith("-"):
            break
        if w in ("-f", "--file"):
            return words[i + 1]
    return ""


def compose():
    path = compose_file_flag() or os.environ.get("DOCKER_COMPOSE_JSON", "")
    if not path:
        return {"name": "html", "services": {}}
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def project():
    return compose().get("name", "html")


def service_of(ref):
    for svc in compose()["services"]:
        if ref in (f"cont-{svc}", f"{project()}-{svc}-1", svc):
            return svc
    return None


def networks_of(svc):
    spec = compose()
    declared = spec.get("networks", {})
    out = {}
    for net in (spec["services"][svc].get("networks") or {"default": None}):
        real = (declared.get(net) or {}).get("name", f"{project()}_{net}")
        out[real] = {"IPAddress": os.environ.get("NET_IP", "") or healed(real, svc), "Aliases": [svc]}
    return out


def healed(net, svc):
    """Адрес после `network connect`: $NET_HEAL_IP, если подключение записано в $NET_STATE."""
    state = os.environ.get("NET_STATE", "")
    if not state or not os.path.exists(state):
        return ""
    with open(state, encoding="utf-8") as fh:
        joined = f"{net} cont-{svc}" in fh.read().splitlines()
    return os.environ.get("NET_HEAL_IP", "") if joined else ""


def do_network_join(words):
    """`network connect [--alias A] <сеть> <контейнер>` пишет подключение в $NET_STATE."""
    plain = [w for i, w in enumerate(words) if not w.startswith("-") and words[i - 1] != "--alias"]
    if len(plain) == 2 and os.environ.get("NET_STATE"):
        with open(os.environ["NET_STATE"], "a", encoding="utf-8") as fh:
            fh.write(f"{plain[0]} {plain[1]}\n")


def container(svc):
    return {"Id": f"cont-{svc}", "Name": f"/{project()}-{svc}-1",
            "Config": {"Labels": {"com.docker.compose.service": svc,
                                  "com.docker.compose.project": project()}},
            "State": {"Running": True, "Status": "running"},
            "NetworkSettings": {"Networks": networks_of(svc)}}


def split_format(words):
    fmt, rest, i = "", [], 0
    while i < len(words):
        w = words[i]
        if w in ("--format", "-f"):
            fmt = words[i + 1]; i += 2; continue
        if w.startswith("--format="):
            fmt = w.split("=", 1)[1]
        elif w.startswith("-"):
            pass
        else:
            rest.append(w)
        i += 1
    return fmt, rest


def refuse_format(fmt):
    sys.stderr.write(f"стенд: формат «{fmt}» не понят подставным docker\n")
    sys.exit(2)


def do_inspect(words):
    fmt, refs = split_format(words)
    objs = []
    for ref in refs:
        svc = service_of(ref)
        if svc is None:
            sys.stderr.write(f"Error: No such object: {ref}\n"); sys.exit(1)
        objs.append(container(svc))
    if not fmt:
        print(json.dumps(objs)); return
    for obj in objs:
        if "json .NetworkSettings.Networks" in fmt:
            print(json.dumps(obj["NetworkSettings"]["Networks"]))
        elif "json .NetworkSettings" in fmt:
            print(json.dumps(obj["NetworkSettings"]))
        elif fmt.replace(" ", "") == "{{json.}}":
            print(json.dumps(obj))
        else:
            refuse_format(fmt)


def do_network_inspect(words):
    fmt, nets = split_format(words)
    out = []
    for net in nets:
        members = {}
        for svc in compose()["services"]:
            ip = networks_of(svc).get(net, {}).get("IPAddress")
            if ip:
                members[f"cont-{svc}"] = {"Name": f"{project()}-{svc}-1", "IPv4Address": ip + "/16"}
        out.append({"Name": net, "Containers": members})
    if not fmt:
        print(json.dumps(out))
    elif "json .Containers" in fmt:
        for n in out:
            print(json.dumps(n["Containers"]))
    else:
        refuse_format(fmt)


def do_compose(words):
    i = 0
    while i < len(words) and words[i].startswith("-"):
        i += 2 if words[i] in VALUE_FLAGS else 1
    sub, rest = (words[i], words[i + 1:]) if i < len(words) else ("", [])
    services = compose()["services"]
    if sub == "config":
        if os.environ.get("CONFIG_FAILS"):
            sys.stderr.write("стенд: compose config не отвечает\n"); sys.exit(1)
        if "--services" in rest:
            print("\n".join(services))
        else:
            print(json.dumps(compose(), ensure_ascii=False, indent=2))
    elif sub == "ps":
        fmt, named = split_format(rest)
        named = [s for s in named if s in services] or list(services)
        if "-q" in rest or "--quiet" in rest:
            print("\n".join(f"cont-{s}" for s in named))
        elif fmt == "json":
            for s in named:
                print(json.dumps({"ID": f"cont-{s}", "Service": s, "Name": f"{project()}-{s}-1",
                                  "Project": project(), "State": "running"}))
        else:
            print("NAME SERVICE STATUS")
            for s in named:
                print(f"{project()}-{s}-1 {s} running")


if not args:
    sys.exit(0)
if args[0] == "compose":
    do_compose(args[1:])
elif args[0] == "inspect":
    do_inspect(args[1:])
elif args[0] == "container" and args[1:2] == ["inspect"]:
    do_inspect(args[2:])
elif args[0] == "network" and args[1:2] == ["inspect"]:
    do_network_inspect(args[2:])
elif args[0] == "network" and args[1:2] == ["connect"]:
    do_network_join(args[2:])
elif args[0] == "ps":
    svc = next((a.split("=", 2)[2] for a in args if a.startswith("label=com.docker.compose.service=")), None)
    if svc in compose()["services"]:
        print(f"cont-{svc}")
sys.exit(0)
PY
chmod +x "$FAKEBIN/docker"
cat > "$FAKEBIN/sudo" <<'SH'
#!/usr/bin/env bash
echo "sudo стенда: шагам стенда не нужен" >&2
exit 1
SH
chmod +x "$FAKEBIN/sudo"

# ── compose стенда ───────────────────────────────────────────────────────────
# С-1: три службы одного контекста и Dockerfile; служба другого контекста; служба только с image.
cat > "$STAND/compose-same-code.json" <<JSON
{"name": "html",
 "services": {
  "app-api":    {"build": {"context": "$PRODUCT", "dockerfile": "Dockerfile"}, "ports": [{"target": 8000}]},
  "app-worker": {"build": {"context": "$PRODUCT", "dockerfile": "Dockerfile"}},
  "app-poller": {"build": {"context": "$PRODUCT", "dockerfile": "Dockerfile"}},
  "app-web":    {"build": {"context": "$PRODUCT/web", "dockerfile": "Dockerfile"}},
  "app-db":     {"image": "postgres:16"}}}
JSON
# Ж-5: три службы одного кода — сверка С-1 их не называет, когда все в выкате.
cat > "$STAND/compose-abc.json" <<JSON
{"name": "html",
 "services": {
  "svc-alpha": {"build": {"context": "$PRODUCT", "dockerfile": "Dockerfile"}},
  "svc-beta":  {"build": {"context": "$PRODUCT", "dockerfile": "Dockerfile"}},
  "svc-gamma": {"build": {"context": "$PRODUCT", "dockerfile": "Dockerfile"}}}}
JSON
# С-2: одна служба в объявленной сети backend (настоящее имя html_backend).
cat > "$STAND/compose-video.json" <<JSON
{"name": "html",
 "services": {"app-video": {"build": {"context": "$UNIT_TREE", "dockerfile": "Dockerfile"},
                            "networks": {"backend": null}}},
 "networks": {"backend": {"name": "html_backend"}}}
JSON

# ── функции двери: подключение копии библиотеки ──────────────────────────────
cat > "$STAND/prelude.sh" <<SH
set -u
DEPLOY_LOG="$STAND/zhurnal/deploy.log"
LOG_DIR="$STAND/zhurnal"
PRODUCT_TREE="$UNIT_TREE"
IMAGE_SHA12="abc123abc123"
RELEASE_OK=1
SERVICES_RELEASED=0
say() { printf '%s\n' "\$*"; }
source "$COPY/lib/door_stages.sh"
# Итог и откат образов — не предмет этих случаев: их судят соседние пробы выката.
record_result() { printf 'ИТОГ %s: %s\n' "\$1" "\$2"; }
restore_images() { ROLLED_TO=deploy-proshlyj; return 0; }
name_db_restore() { :; }
SH

OUT=""
RC=0
WALL=0
lib_run() {  # $1 — тело после подключения библиотеки, дальше — окружение VAR=знач
    local body=$1 t0=$SECONDS
    shift
    OUT=$(cd "$ELSEWHERE" && env PATH="$FAKEBIN:$PATH" DEPLOY_HEALTH_WAIT_SEC=2 \
          DOCKER_JOURNAL="$STAND/docker.log" "$@" \
          timeout -k 2 "${LIB_LIMIT:-30}" bash -c "source '$STAND/prelude.sh'; $body" 2>&1)
    RC=$?
    WALL=$((SECONDS - t0))
    printf '%s\n' "$OUT" | sed 's/^/      /' | tail -4
}

echo "── Ж-1. живость под потолком одной попытки ──"
# Команда живости висит 40 с; потолок попытки 2 с, ожидание 4 с → отказ за ~8 с. Без
# предела — внешний timeout 25 с, строки «health_ok=» нет.
LIB_LIMIT=25 lib_run 'health_ok; echo "health_ok=$?"' \
    STACK_HEALTH_CMD="sleep 40" DEPLOY_HEALTH_WAIT_SEC=4 DEPLOY_HEALTH_ONCE_SEC=2
itog "да" "$(has "$OUT" "health_ok=1")" "Ж-1 висящая команда живости: health_ok вернул 1 сам"
itog "да" "$([ "$WALL" -le 15 ] && echo да || echo нет)" "Ж-1 отказ живости не дольше 15 с (вышло $WALL с)"

# Потолок по часам: попытка 5 с при ожидании 4 с — после первой же попытки отказ (~5 с). Счёт
# попыток без часов дал бы две попытки с паузой — ~14 с.
LIB_LIMIT=25 lib_run 'health_ok; echo "health_ok=$?"' \
    STACK_HEALTH_CMD="sleep 40" DEPLOY_HEALTH_WAIT_SEC=4 DEPLOY_HEALTH_ONCE_SEC=5
itog "да" "$([ "$WALL" -le 10 ] && has "$OUT" "health_ok=1" || echo нет)" "Ж-1 потолок ожидания по часам: попытка дольше потолка — второй нет (вышло $WALL с)"

echo "── Ж-2. фаза живости: release | rollback | optional ──"
PHASE_IS='[ "${DEPLOY_HEALTH_PHASE:-}" = '
lib_run 'health_ok; echo "health_ok=$?"' STACK_HEALTH_CMD="$PHASE_IS release ]"
itog "да" "$(has "$OUT" "health_ok=0")" "Ж-2 главный вызов health_ok видит фазу release"
lib_run 'RELEASE_OK=0; rollback_flow' STACK_HEALTH_CMD="$PHASE_IS rollback ]" STACK_UP_CMD=""
itog "да" "$(has "$OUT" "откат жив")" "Ж-2 откат судится фазой rollback: «откат жив»"
itog "нет" "$(has "$OUT" "АВАРИЯ")" "Ж-2 живой откат не назван аварией"
lib_run 'optional_step smoke false смоук; echo "после шага"' STACK_HEALTH_CMD="$PHASE_IS optional ]"
itog "да" "$(has "$OUT" "стек жив")" "Ж-2 после упавшего необязательного шага — фаза optional: «стек жив»"
itog "нет" "$(has "$OUT" "иду в откат")" "Ж-2 живой стек после необязательного шага не уходит в откат"

# Причина упавшего шага — его собственная, а не последней попытки живости.
lib_run 'optional_step smoke "echo причина-шага; false" смоук' STACK_HEALTH_CMD=false
itog "да" "$(has "$OUT" "код 1: причина-шага")" "Ж-7 после живости оговорка называет причину упавшего шага"

echo "── Ж-8. живость после reload прокси ──"
# Reload прошёл, а стек за ним не отвечает (битый конфиг прокси, адрес пересозданной службы):
# без нового вопроса выкат назвал бы себя живым по ответу, данному ДО смены прокси.
lib_run 'reload_proxy; echo "после прокси"' STACK_PROXY_RELOAD_CMD=true STACK_HEALTH_CMD=false
itog "да" "$(has "$OUT" "иду в откат")" "Ж-8 reload прошёл, стек мёртв — откат"
itog "нет" "$(has "$OUT" "после прокси")" "Ж-8 мёртвый стек после reload: выкат дальше не идёт"
lib_run 'reload_proxy; echo "оговорки: $DEPLOY_CAVEATS"' STACK_PROXY_RELOAD_CMD=false STACK_HEALTH_CMD=false
itog "да" "$(has "$OUT" "иду в откат")" "Ж-8 reload упал, стек мёртв — откат, а не оговорка"
lib_run 'reload_proxy; echo "оговорки: $DEPLOY_CAVEATS."' STACK_PROXY_RELOAD_CMD=true STACK_HEALTH_CMD="$PHASE_IS optional ]"
itog "да" "$(has "$OUT" "оговорки: .")" "Ж-8 reload прошёл, стек жив (фаза optional) — без оговорок и отката"
lib_run 'reload_proxy; echo "оговорки: $DEPLOY_CAVEATS."' STACK_PROXY_RELOAD_CMD=false STACK_HEALTH_CMD=true
itog "да" "$(has "$OUT" "оговорки: reload прокси упал.")" "Ж-8 reload упал, стек жив — оговорка"
lib_run 'reload_proxy; echo "после прокси"' STACK_PROXY_RELOAD_CMD="" STACK_HEALTH_CMD=false
itog "да" "$(has "$OUT" "после прокси")" "Ж-8 прокси не задан — живость второй раз не спрашивается"

echo "── Ж-9. шаг, снятый KILL до потолка, потолком не назван ──"
lib_run 'door_step smoke "kill -KILL \$\$"; echo "причина: $DOOR_WHY"'
itog "нет" "$(has "$OUT" "потолок 1800 с")" "Ж-9 KILL на первой секунде — не «потолок 1800 с»"
itog "да" "$(has "$OUT" "снят KILL")" "Ж-9 причина названа: снят KILL"

echo "── Ж-3. подъём отката после обрыва спрашивает живость ──"
lib_run 'ROLLED_TO=deploy-proshlyj; raise_restored_services' STACK_UP_CMD=true STACK_HEALTH_CMD=false
itog "да" "$(has "$OUT" "живость НЕ подтверждена")" "Ж-3 мёртвый стек после подъёма: «живость НЕ подтверждена»"
lib_run 'ROLLED_TO=deploy-proshlyj; raise_restored_services' STACK_UP_CMD=true STACK_HEALTH_CMD="$PHASE_IS rollback ]"
itog "да" "$(has "$OUT" "живость подтверждена")" "Ж-3 живой стек (фаза rollback): «живость подтверждена»"
itog "нет" "$(has "$OUT" "НЕ подтверждена")" "Ж-3 живой стек не назван неподтверждённым"

echo "── Ж-4. живость идёт из каталога продукта, как шаги ──"
: > "$UNIT_TREE/marker-health"
lib_run 'health_ok; echo "health_ok=$?"' STACK_HEALTH_CMD="test -f marker-health"
itog "да" "$(has "$OUT" "health_ok=0")" "Ж-4 метка лежит в каталоге продукта, зовущий в другом — живо"

echo "── С-2. пересозданная служба без адреса в сети compose ──"
RELEASE_VIDEO="docker compose up -d --no-deps app-video"
lib_run 'release_services; echo "RELEASE_OK=$RELEASE_OK"' \
    STACK_RELEASE_CMD="$RELEASE_VIDEO" DOCKER_COMPOSE_JSON="$STAND/compose-video.json" NET_IP="172.19.0.5"
itog "да" "$(has "$OUT" "RELEASE_OK=1")" "С-2 условие: служба с адресом в html_backend — пересоздание принято"
lib_run 'release_services; echo "RELEASE_OK=$RELEASE_OK"' \
    STACK_RELEASE_CMD="$RELEASE_VIDEO" DOCKER_COMPOSE_JSON="$STAND/compose-video.json" NET_IP=""
itog "да" "$(has "$OUT" "RELEASE_OK=0")" "С-2 служба в сети без адреса — пересоздание не принято"
itog "да" "$(has "$OUT" "html_backend")" "С-2 отказ называет сеть html_backend"
# С-5: compose config не ответил — сверка сетей пропущена вслух, живой выкат не отменён.
lib_run 'release_services; echo "RELEASE_OK=$RELEASE_OK"' \
    STACK_RELEASE_CMD="$RELEASE_VIDEO" DOCKER_COMPOSE_JSON="$STAND/compose-video.json" NET_IP="" CONFIG_FAILS=1
itog "да" "$([ "$(has "$OUT" "RELEASE_OK=1")" = да ] && has "$OUT" "сверка сетей пропущена" || echo нет)" "С-5 compose config не ответил: «сверка сетей пропущена», пересоздание принято"
# С-3: служба без сетей compose (network_mode: host) — адреса в «html_default» нет и быть не должно.
cat > "$STAND/compose-host.json" <<JSON
{"name": "html",
 "services": {"app-video": {"build": {"context": "$UNIT_TREE", "dockerfile": "Dockerfile"},
                            "network_mode": "host"}}}
JSON
lib_run 'release_services; echo "RELEASE_OK=$RELEASE_OK"' \
    STACK_RELEASE_CMD="$RELEASE_VIDEO" DOCKER_COMPOSE_JSON="$STAND/compose-host.json" NET_IP=""
itog "да" "$(has "$OUT" "RELEASE_OK=1")" "С-3 служба с network_mode: host — сверка сетей не роняет выкат"
# С-4: выкат идёт с `-f <файл>`, где службы нет; сверка сетей читает тот же файл. Файл по
# умолчанию — служба в объявленной сети без адреса: прочти дверь его, и выкат откажет.
lib_run 'release_services; echo "RELEASE_OK=$RELEASE_OK"' \
    STACK_RELEASE_CMD="docker compose -f $STAND/compose-abc.json up -d --no-deps app-video" \
    DOCKER_COMPOSE_JSON="$STAND/compose-video.json" NET_IP=""
itog "да" "$(has "$OUT" "RELEASE_OK=1")" "С-4 сверка сетей читает compose-файл из -f STACK_RELEASE_CMD"
# С-6: compose поднял службу без адреса (sample-11, дважды за сутки). Дверь подключает её к
# сети сама — под именем службы, чтобы соседи нашли её по DNS — и судит адрес заново; откат лишь
# когда подключение не дало адреса (С-2).
: > "$STAND/docker.log"
: > "$STAND/net-state"
lib_run 'release_services; echo "RELEASE_OK=$RELEASE_OK"' \
    STACK_RELEASE_CMD="$RELEASE_VIDEO" DOCKER_COMPOSE_JSON="$STAND/compose-video.json" NET_IP="" \
    NET_STATE="$STAND/net-state" NET_HEAL_IP="172.19.0.9"
itog "да" "$(has "$OUT" "RELEASE_OK=1")" "С-6 служба без адреса подключена к сети заново — пересоздание принято"
itog "да" "$(has "$(cat "$STAND/docker.log")" "network connect --alias app-video html_backend cont-app-video")" \
    "С-6 подключение идёт под именем службы (--alias app-video) в сеть html_backend"
itog "да" "$(has "$OUT" "подключена к сети html_backend заново")" "С-6 подключение названо словами"

# ── С10-C. итог выката и отчёт отката ────────────────────────────────────────
# Улики sample-11 10.12: строка итога больше 16 КБ резалась писателем, и id образов отката
# пропадали; отчёт печатал «стек на прошлой версии», когда вернулись 6 служб из 41; вывод
# упавшей команды отката не был виден.
echo "── С10-C1. 200 коммитов с кириллицей — строка итога целиком, id образов на месте ──"
C1_REPO="$STAND/c1-repo"
C1_LOG="$STAND/c1-log"
mkdir -p "$C1_LOG"
git init -q "$C1_REPO"
C1_TREE=$(git -C "$C1_REPO" mktree </dev/null)
C1_TIP=""
C1_SUBJ="правка двери выката: длинная тема коммита кириллицей, чтобы байт было вдвое больше знаков"
for i in $(seq 1 200); do
    C1_TIP=$(git -C "$C1_REPO" -c user.email="proba@stend" -c user.name="проба" \
        commit-tree "$C1_TREE" ${C1_TIP:+-p "$C1_TIP"} -m "$C1_SUBJ $i")
done
C1_IMAGES=$(for i in $(seq 1 41); do printf 'sample-11-sluzhba-%02d ' "$i"; done)
C1_IDS=$(for i in $(seq 1 41); do printf 'sha256:%064d ' "$i"; done)
lib_run "source '$COPY/lib/events.sh'; source '$COPY/lib/door_stages.sh'; PRODUCT_TREE='$C1_REPO'; \
    DEPLOY_SHA='$C1_TIP'; TAG=deploy-c1; IMAGE_IDS='$C1_IDS'; record_result error 'ВЫКАТ ПРОВАЛЕН: проба C1'" \
    HARNESS_LOG_DIR="$C1_LOG" STACK_IMAGES="$C1_IMAGES"
C1_VERDICT=$(python3 -I - "$C1_LOG/deploy-results.jsonl" <<'PY'
import json, sys
line = open(sys.argv[1], "rb").read().splitlines()[-1]
data = json.loads(line).get("data", {})
commits = data.get("коммиты") or []
print("байт", len(line) + 1 <= 16384,
      "тег", data.get("тег") == "deploy-c1",
      "id", len(data.get("sha256") or []) == 41,
      "ещё", bool(commits) and commits[-1].startswith("и ещё "))
PY
)
itog "байт True тег True id True ещё True" "$C1_VERDICT" "С10-C1 строка итога ≤ 16384 байт: тег, 41 id образа и «и ещё N» на месте"
itog "нет" "$(has "$OUT" "итог выката не записан")" "С10-C1 строка легла — ошибки о записи итога нет"
# Каталог журнала — файл: писатель событий теряет строку, а код harness_event всё равно 0.
: > "$STAND/c1-ne-katalog"
lib_run "source '$COPY/lib/events.sh'; source '$COPY/lib/door_stages.sh'; PRODUCT_TREE='$C1_REPO'; \
    DEPLOY_SHA='$C1_TIP'; TAG=deploy-c1; IMAGE_IDS=''; record_result ok 'выкачено: проба C1'; echo \"после итога: \$?\"" \
    HARNESS_LOG_DIR="$STAND/c1-ne-katalog"
itog "да" "$(has "$OUT" "ОШИБКА: итог выката не записан")" "С10-C1 строка не легла: ошибка сказана вслух"
itog "да" "$(has "$OUT" "deploy-c1")" "С10-C1 ошибка называет тег выката"
itog "да" "$(has "$OUT" "после итога: 0")" "С10-C1 живой выкат из-за потерянной строки не обрывается"
# Прежние итоги на месте, а новый не лёг: чужая последняя строка за свою не сходит.
mkdir -p "$STAND/c1-staryj"
printf '{"data": {"тег": "deploy-c0"}}\n' > "$STAND/c1-staryj/deploy-results.jsonl"
lib_run "source '$COPY/lib/door_stages.sh'; harness_event() { return 0; }; PRODUCT_TREE='$C1_REPO'; \
    DEPLOY_SHA='$C1_TIP'; TAG=deploy-c1; IMAGE_IDS=''; record_result ok 'выкачено: проба C1'" \
    HARNESS_LOG_DIR="$STAND/c1-staryj"
itog "да" "$(has "$OUT" "ОШИБКА: итог выката не записан")" "С10-C1 последняя строка журнала — чужого тега: ошибка сказана"

echo "── С10-C2. откат сверяется с идущими контейнерами по id образа ──"
# Свой docker стенда отката: образы — «ссылка id» в $ROLL_DIR/images, идущие контейнеры
# проекта — «контейнер образ-из-compose id» в $ROLL_DIR/containers.
FAKEBIN_ROLL="$STAND/bin-roll"
ROLL_DIR="$STAND/roll"
mkdir -p "$FAKEBIN_ROLL" "$ROLL_DIR"
cat > "$FAKEBIN_ROLL/docker" <<'SH'
#!/usr/bin/env bash
printf '%s\n' "$*" >> "${DOCKER_JOURNAL:-/dev/null}"
case "$*" in
    compose*" ps -q"*) awk '{ print $1 }' "$ROLL_DIR/containers" ;;
    "inspect --format {{.Config.Image}} {{.Image}} "*)
        awk -v c="${*: -1}" '$1 == c { print $2, $3 }' "$ROLL_DIR/containers" ;;
    "image inspect --format {{.Id}} "*)
        id=$(awk -v r="${*: -1}" '$1 == r { print $2 }' "$ROLL_DIR/images")
        [ -n "$id" ] || exit 1
        printf '%s\n' "$id" ;;
esac
exit 0
SH
chmod +x "$FAKEBIN_ROLL/docker"
roll_run() {  # $1 — строки контейнеров; откат шёл на sha256:staryj-api и sha256:staryj-web
    printf 'proba-api:latest sha256:staryj-api\nproba-web:latest sha256:staryj-web\n' > "$ROLL_DIR/images"
    printf '%s\n' "$1" > "$ROLL_DIR/containers"
    lib_run 'RELEASE_OK=0; rollback_flow' PATH="$FAKEBIN_ROLL:$FAKEBIN:$PATH" ROLL_DIR="$ROLL_DIR" \
        STACK_IMAGES="proba-api proba-web" STACK_HEALTH_CMD=true STACK_UP_CMD=""
}
roll_run "c-api proba-api:latest sha256:staryj-api
c-web proba-web:latest sha256:staryj-web"
itog "да" "$(has "$OUT" "стек на прошлой версии deploy-proshlyj")" "С10-C2 оба образа вернулись — «стек на прошлой версии»"
itog "нет" "$(has "$OUT" "АВАРИЯ")" "С10-C2 полный откат не назван аварией"
# Ретег на тот же тег: контейнер web назван «proba-web:latest», а идёт на новом образе.
roll_run "c-api proba-api:latest sha256:staryj-api
c-web proba-web:latest sha256:novyj-web"
itog "да" "$(has "$OUT" "откат частичный: 1 из 2")" "С10-C2 web на новом образе — «откат частичный: 1 из 2»"
itog "да" "$(has "$OUT" "не вернулись: proba-web")" "С10-C2 частичный откат называет proba-web"
itog "да" "$(has "$OUT" "ИТОГ error: АВАРИЯ")" "С10-C2 частичный откат — итог АВАРИЯ"
itog "нет" "$(has "$OUT" "стек на прошлой версии")" "С10-C2 частичный откат не назван «стек на прошлой версии»"

echo "── С10-C2б. образ без идущего контейнера вне счёта ──"
roll_run "c-api proba-api:latest sha256:staryj-api"
itog "да" "$(has "$OUT" "стек на прошлой версии deploy-proshlyj")" "С10-C2б web без контейнера (разовая служба) — «стек на прошлой версии»"
itog "нет" "$(has "$OUT" "АВАРИЯ")" "С10-C2б образ без контейнера не делает откат аварией"

echo "── С10-C3. упавшая команда отката показывает свой вывод ──"
# Слово вывода собирается командой: эхо самой команды в строке двери его не содержит.
lib_run 'rollback_by_product_cmd' STACK_ROLLBACK_CMD="printf 'boom-%s\n' otkata; exit 3"
itog "да" "$(has "$OUT" "boom-otkata")" "С10-C3 вывод упавшей STACK_ROLLBACK_CMD в выводе двери"

# ── план выката: сверки списков служб ────────────────────────────────────────
cat > "$STAND/install.conf" <<CONF
PROJECT_NAME="proba"
PROJECT_DIR="$HARNESS"
LOG_DIR="$STAND/zhurnal"
SECRETS_DIR="$STAND/sekrety"
TMUX_SESSION="net-takoj"
AGENT_START_CMD="true"
AUTONOMY="semi"
HEARTBEAT_DIR="$STAND/zhurnal/hb"
CONF
g() { git -c user.email="proba@stend" -c user.name="проба" "$@"; }
printf 'стенд\n' > "$HARNESS/README"
git -C "$HARNESS" init -q -b main
g -C "$HARNESS" add -A
g -C "$HARNESS" commit -qm "стенд"
cp "$STAND/compose-same-code.json" "$PRODUCT/docker-compose.yml"
printf 'FROM scratch\n' > "$PRODUCT/Dockerfile"
git -C "$PRODUCT" init -q -b main
g -C "$PRODUCT" add -A
g -C "$PRODUCT" commit -qm "стенд"

plan_run() {  # $1 — compose стенда, $2 — добавочные строки паспорта, дальше — окружение VAR=знач
    local compose=$1 extra=$2
    shift 2
    {
        printf 'PRODUCT_DIR="proba"\nPRODUCT_REPO="%s"\nSTACK_IMAGES="html-app"\n' "$PRODUCT"
        printf 'STACK_HEALTH_CMD="true"\nDEPLOY_HEALTH_WAIT_SEC="4"\n'
        printf '%s\n' "$extra"
    } > "$STAND/harness.conf"
    OUT=$(cd "$ELSEWHERE" && env PATH="$FAKEBIN:$PATH" DOCKER_COMPOSE_JSON="$compose" "$@" \
          DOCKER_JOURNAL="$STAND/docker.log" HARNESS_DOOR_STAND_HOME="$STAND" \
          HARNESS_INSTALL_CONF="$STAND/install.conf" HARNESS_CONF="$STAND/harness.conf" \
          timeout 120 bash "$COPY/deploy.sh" --план 2>&1)
    RC=$?
    printf '%s\n' "$OUT" | sed 's/^/      /' | tail -4
}
# Строки плана, которые эхом печатают ключи, не считаются: служба названа сверкой, а не эхом.
named_by_check() {  # $1 — имя службы → да|нет
    grep -vE '  (пересоздание служб|подъём при откате|сборка|сборка --no-cache[^:]*|образы для снимка :previous): ' <<<"$OUT" \
        | grep -qF -- "$1" && echo да || echo нет
}

echo "── Ж-5. списки служб выката и отката расходятся ──"
plan_run "$STAND/compose-abc.json" 'STACK_BUILD_CMD="docker compose build svc-alpha"
STACK_RELEASE_CMD="docker compose up -d --no-deps svc-alpha svc-beta svc-gamma"
STACK_UP_CMD="docker compose up -d --no-deps svc-alpha svc-beta"'
itog "да" "$(named_by_check svc-gamma)" "Ж-5 план называет svc-gamma: в выкате есть, в подъёме отката нет"
plan_run "$STAND/compose-abc.json" 'STACK_BUILD_CMD="docker compose build svc-alpha"
STACK_RELEASE_CMD="docker compose up -d --no-deps svc-alpha svc-beta svc-gamma"
STACK_UP_CMD="docker compose up -d --no-deps -t 30 svc-beta svc-alpha svc-gamma"'
itog "0" "$RC" "Ж-5 одинаковые наборы (другой порядок, -t 30 у подъёма): план составлен"
itog "нет" "$(named_by_check svc-gamma)" "Ж-5 одинаковые наборы: о расхождении молчит"

echo "── С-1. служба того же кода вне списка выката ──"
SAME_BUILD='STACK_BUILD_CMD="docker compose build app-api"'
plan_run "$STAND/compose-same-code.json" "$SAME_BUILD
STACK_RELEASE_CMD=\"docker compose up -d --no-deps app-api app-worker\"
STACK_UP_CMD=\"docker compose up -d --no-deps app-api app-worker\""
itog "да" "$(named_by_check app-poller)" "С-1 план называет app-poller: тот же build, вне STACK_RELEASE_CMD"
itog "1" "$RC" "С-1 служба того же кода вне выката: план отказал"
itog "нет" "$(named_by_check app-db)" "С-1 служба только с image (app-db) не названа"
itog "нет" "$(named_by_check app-web)" "С-1 служба другого build-контекста (app-web) не названа"
plan_run "$STAND/compose-same-code.json" "$SAME_BUILD
STACK_RELEASE_CMD=\"docker compose up -d --no-deps app-api app-worker app-poller\"
STACK_UP_CMD=\"docker compose up -d --no-deps app-api app-worker app-poller\""
itog "0" "$RC" "С-1 все службы того же кода в выкате: план составлен"
itog "нет" "$(named_by_check app-poller)" "С-1 все службы в выкате: сверка молчит"
plan_run "$STAND/compose-same-code.json" "$SAME_BUILD
STACK_RELEASE_CMD=\"docker compose up -d --no-deps app-api app-worker\"
STACK_UP_CMD=\"docker compose up -d --no-deps app-api app-worker\"
STACK_NOT_DEPLOYED=\"app-poller: опрос мессенджера пересоздаёт владелец\""
itog "0" "$RC" "С-1 исключение STACK_NOT_DEPLOYED: план составлен"
itog "нет" "$(named_by_check app-poller)" "С-1 исключение STACK_NOT_DEPLOYED: app-poller не назван"

# С-4: план читает compose из -f STACK_RELEASE_CMD, а не файл по умолчанию: там службы сборки
# без имён (app-*) вне выката, и сверка отказала бы.
ABC_RELEASE="docker compose -f $STAND/compose-abc.json up -d --no-deps svc-alpha svc-beta svc-gamma"
plan_run "$STAND/compose-same-code.json" "STACK_BUILD_CMD=\"docker compose -f $STAND/compose-abc.json build\"
STACK_RELEASE_CMD=\"$ABC_RELEASE\"
STACK_UP_CMD=\"$ABC_RELEASE\""
itog "0" "$RC" "С-4 план сверяет службы с compose-файлом из -f STACK_RELEASE_CMD"
itog "нет" "$(named_by_check app-poller)" "С-4 служба файла по умолчанию (app-poller) не названа"

echo "── Ж-6. потолок попытки живости — число ──"
plan_run "$STAND/compose-abc.json" 'STACK_BUILD_CMD="docker compose build svc-alpha"
DEPLOY_HEALTH_ONCE_SEC="abc"'
itog "да" "$([ "$RC" != 0 ] && has "$OUT" "DEPLOY_HEALTH_ONCE_SEC" || echo нет)" "Ж-6 DEPLOY_HEALTH_ONCE_SEC=abc: план отказал и назвал ключ"

plan_run "$STAND/compose-same-code.json" "$SAME_BUILD
STACK_RELEASE_CMD=\"docker compose up -d --no-deps app-api app-worker\"
STACK_UP_CMD=\"docker compose up -d --no-deps app-api app-worker\"
STACK_NOT_DEPLOYED=\"app-poller\""
itog "да" "$([ "$RC" != 0 ] && has "$OUT" "STACK_NOT_DEPLOYED: строка «app-poller»" || echo нет)" "С-1 исключение без причины: план отказал и назвал строку"

echo "── Д. ключи P1 дверь берёт из паспорта, не из окружения ──"
# Ключ, которого нет в паспорте, дверь снимает из окружения по списку загрузки deploy.sh: иначе
# окружение вызывающего молча задало бы исключение или потолок.
plan_run "$STAND/compose-same-code.json" "$SAME_BUILD
STACK_RELEASE_CMD=\"docker compose up -d --no-deps app-api app-worker\"
STACK_UP_CMD=\"docker compose up -d --no-deps app-api app-worker\"" \
    STACK_NOT_DEPLOYED="app-poller: из окружения"
itog "1" "$RC" "Д-1 STACK_NOT_DEPLOYED из окружения не исключение: план отказал"
plan_run "$STAND/compose-abc.json" 'STACK_BUILD_CMD="docker compose build svc-alpha"' DEPLOY_HEALTH_ONCE_SEC="abc"
itog "0" "$RC" "Д-2 DEPLOY_HEALTH_ONCE_SEC из окружения не читается: план составлен"

echo "── Г. ворота зовут пробу ──"
GATES_SH=${LIVENESS_GATES_SH:-$HERE/gates.sh}
itog "да" "$(grep -qE '^[[:space:]]*проверка "[^"]+"[[:space:]]+bash scripts/test_deploy_liveness\.sh$' "$GATES_SH" && echo да || echo нет)" \
     "Г в воротах: bash scripts/test_deploy_liveness.sh"

echo "── Ш. примеры шаблона harness.conf ──"
# Список судимых строк берётся разбором шаблона: пустой — провал, а не «нарушений 0».
HEALTH_EX=$(grep -E '^#[[:space:]]+STACK_HEALTH_CMD="curl' "$TEMPLATE" || true)
MIGRATE_EX=$(grep -E '^#[[:space:]]+STACK_MIGRATE_CMD=' "$TEMPLATE" || true)
itog "да" "$([ -n "$HEALTH_EX" ] && [ -n "$MIGRATE_EX" ] && echo да || echo нет)" "Ш условие: примеры живости и миграций найдены в шаблоне"
itog "да" "$(grep -qE -- '(^|[[:space:]])(-m[[:space:]]*[0-9]|--max-time)' <<<"$HEALTH_EX" && echo да || echo нет)" \
     "Ш пример curl живости с пределом времени (-m | --max-time)"
itog "нет" "$(has "$MIGRATE_EX" "compose exec")" "Ш пример миграций не идёт в старый контейнер (compose exec)"
# Без --no-deps и списка служб подъём тянет весь compose: базу и соседей.
UP_EX=$(grep -E '^#[[:space:]]+STACK_(UP|RELEASE)_CMD=' "$TEMPLATE" || true)
itog "2" "$(grep -c . <<<"$UP_EX")" "Ш условие: примеры подъёма при откате и выпуске найдены"
itog "2" "$(grep -cE 'compose up -d --no-deps( --[a-z-]+)*( [a-z]+)+"' <<<"$UP_EX")" \
     "Ш примеры подъёма несут --no-deps и список служб"
# Ключи паспорта из загрузки deploy.sh, кроме ключей install.conf, — строкой KEY= в шаблоне.
INSTALL_KEYS=" PROJECT_DIR LOG_DIR SECRETS_DIR HARNESS_LOG_DIR PROJECT_NAME TMUX_SESSION AGENT_START_CMD "
LOADED=$(sed -n 's/^konf_zagruzit_dveri //p' "$COPY/deploy.sh" | tr ' ' '\n' | grep -c . || true)
itog "да" "$([ "$LOADED" -ge 20 ] && echo да || echo нет)" "Ш условие: ключи загрузки deploy.sh разобраны ($LOADED)"
MISSING=""
for key in $(sed -n 's/^konf_zagruzit_dveri //p' "$COPY/deploy.sh"); do
    case "$INSTALL_KEYS" in *" $key "*) continue ;; esac
    grep -qE "^$key=" "$TEMPLATE" || MISSING="$MISSING $key"
done
itog "" "${MISSING# }" "Ш каждый ключ загрузки deploy.sh есть строкой KEY= в шаблоне"
# Ключ STACK_*, который читает часть двери, но которого нет в загрузке deploy.sh или в шаблоне: копия о нём не
# узнаёт, а дверь видит его пустым.
unknown_keys() {  # $@ = файлы двери → ключи кода (не комментариев), которых нет в загрузке или шаблоне
    local key loaded
    loaded=$(sed -n 's/^konf_zagruzit_dveri //p' "$COPY/deploy.sh" | tr ' ' '\n')
    for key in $(grep -hv '^[[:space:]]*#' "$@" | grep -oP '(?<![A-Z0-9_])STACK_[A-Z0-9_]*[A-Z0-9](?![A-Z0-9_])' | sort -u); do
        grep -qx "$key" <<<"$loaded" && grep -qE "^$key=" "$TEMPLATE" || printf '%s ' "$key"
    done
}
PARTS_DIR="${DOOR_PARTS_DIR:-$HERE/lib}"
printf '%s\n' '# STACK_ONLY_IN_COMMENT' '[ -z "${STACK_NOBODY_KNOWS:-}" ] || say "$STACK_BUILD_CMD"' > "$COPY/door_sick.sh"
itog "STACK_NOBODY_KNOWS " "$(unknown_keys "$COPY/door_sick.sh")" "Ш БОЛЬНОЙ: ключ части двери, которого нет ни в шаблоне, ни в загрузке, назван"
itog "" "$(unknown_keys "$COPY/deploy.sh" "$PARTS_DIR"/door_*.sh)" "Ш каждый ключ STACK_* частей двери есть в загрузке deploy.sh и в шаблоне"

echo "ЖИВОСТЬ-ВЫКАТА: путей $paths, неудач $fails"
[ "$fails" = 0 ]
