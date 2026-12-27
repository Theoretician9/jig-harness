# shellcheck shell=bash
# Часть раскладчика пакета: план укладки. Что пакет кладёт и куда: строки «группа, источник, место» для двери.
# Файлов проекта, кроме живых настроек и старого образца личности, не трогает — их кладёт дверь.
# Подключает layout_parts.sh; сама по себе не запускается.

plan_add() {  # $1=группа  $2=источник  $3=путь в проекте
  printf '%s\t%s\t%s\0' "$1" "$2" "${3#"$PROJECT_DIR/"}" >> "$PLAN"
}

# Группа без источника в пакете: дверь не должна принять её файлы в описи за
# «лишнее» и снять. Назначение каталога несёт «/» на конце.
plan_absent() {  # $1=группа  $2=назначение (каталог — с «/»)
  printf '%s\t-\t%s\0' "$1" "${2#"$PROJECT_DIR/"}" >> "$PLAN"
}

polozhit_fajl() {  # $1=группа  $2=источник  $3=цель
  plan_add "$1" "$2" "$3"
}

polozhit_v() {  # $1=группа  $2=каталог назначения, далее — файлы
  local group="$1" dst="$2" f
  shift 2
  for f in "$@"; do
    [[ -f "$f" ]] || continue
    plan_add "$group" "$f" "$dst/${f##*/}"
  done
}

lay_tree() {  # $1=группа  $2=каталог-источник  $3=каталог-назначение
  local group="$1" src="${2%/}" dst="${3%/}" f
  # Ошибка find внутри `< <(…)` под set -e не видна: без этой проверки пропавший
  # каталог пакета даёт пустую группу и «раскладка завершена».
  [[ -d "$src" ]] || { echo "нет каталога пакета: $src" >&2; exit 1; }
  while IFS= read -r -d '' f; do
    plan_add "$group" "$f" "$dst/${f#"$src"/}"
  done < <(find "$src" -name __pycache__ -prune -o \( -type f -o -type l \) -print0 | sort -z)
}

layout_plan() {
# Байткод в источнике ломает cp (каталог среди файлов) — та самая улика:
# любой прогон py-тестов рядом с пакетом создаёт __pycache__. Чистим до копирования.
find "$HERE" -name '__pycache__' -type d -exec rm -rf {} + 2>/dev/null || true
# Конфиги раньше хуков: новый сторож модели не должен встать без файла масок.
# Таблицы-данные механизмов: инварианты (покрытие) и удержание (политика путей
# записи). Раскладчик их не переносил, и гейт сверки с пакетом их не сторожил —
# правка в проекте пережила бы переустановку только случайно (10.09.2026).
# Образец harness.conf едет в проект побайтно и затирает прежний: гейт ключей
# образца судит именно этот файл, а живой конфиг лежит в /etc/harness и здесь
# не трогается. logrotate-harness остаётся в стороне: его место — /etc/harness.
polozhit_fajl config "$HERE/config/harness.conf" "$PROJECT_DIR/harness/config/harness.conf"
# Пульт владельца (pipeline.yaml) — ЖИВЫЕ данные сервера, а не пакета: 11.09
# владелец включил шаги для мелких и обычных задач, и раскладка 12.09 вернула
# ему пакетные умолчания молча. Файл кладётся ТОЛЬКО если его ещё нет — так же,
# как harness.conf в /etc. Гейт сверки с пакетом его тоже не сторожит.
LIVE_SETTINGS="pipeline.yaml queue.yaml models.yaml audit.yaml live-check-state.yaml gates-quarantine.yaml"   # имя латиницей: bash не берёт кириллические имена
# live-check-state.yaml — записи живой проверки ЭТОЙ установки: затирание
# заменило бы их заготовкой из пакета, то есть потеряло бы работу (И-1).
# gates-quarantine.yaml — карантин с карточками этой установки; сборка несёт
# пустую заготовку, а свой карантин копии не трогается.
for f in "$HERE"/config/*; do
  [[ -f "$f" ]] || continue
  name="${f##*/}"
  not_laid "config/$name" && continue
  if [[ " $LIVE_SETTINGS " == *" $name "* ]] && [[ -f "$PROJECT_DIR/harness/config/$name" ]]; then
    # Живой файл сверяется с историей пакета: не правленный заменяется, правленному
    # дописываются недостающие верхние ключи (scripts/lib/live_settings.py).
    # Записи установки модуль не пишет вовсе.
    records_flag=()
    [[ "$name" == live-check-state.yaml ]] && records_flag=(--записи)
    if ! python3 -B "$HERE/scripts/lib/live_settings.py" "$f" "$PROJECT_DIR/harness/config/$name" ${records_flag[@]+"${records_flag[@]}"}; then
      echo "ВНИМАНИЕ: $name не сверен с пакетом — python3 -B $HERE/scripts/lib/live_settings.py $f $PROJECT_DIR/harness/config/$name ${records_flag[*]:-} (причина выше)"
    fi
    continue
  fi
  if [[ "$name" == process-library.json ]]; then
    # Поле «замер» пишет живой process-dispatcher --в-библиотеку; пакет несёт
    # «не измерено». Голая укладка сбрасывала бы замер каждым обновлением:
    # переносим его по id записи, остальное — из пакета (записей, которых в
    # пакете нет, не переносим). Файл пакета не в каноническом оформлении
    # dispatcher'а (indent=2), поэтому идёт через шаг и на чистой установке: иначе
    # вторая раскладка «перекрывала» бы его одним переформатированием.
    # Не вышло — кладём пакетный файл как раньше.
    # Свои записи копии к этому месту уже в слое установки (шаг до первой записи).
    if python3 -B - "$PROJECT_DIR/harness/config/$name" "$f" "$LIBTMP/$name" <<'PY'
import json, sys
old_path, pkg_path, out_path = sys.argv[1:4]
try:
    old = json.load(open(old_path, encoding="utf-8"))
except FileNotFoundError:
    old = {"процессы": []}
pkg = json.load(open(pkg_path, encoding="utf-8"))
measured = {r["id"]: r["доля_нагрузки"]["замер"] for r in old["процессы"]
            if "замер" in r.get("доля_нагрузки", {})}
for r in pkg["процессы"]:
    if r["id"] in measured and "доля_нагрузки" in r:
        r["доля_нагрузки"]["замер"] = measured[r["id"]]
with open(out_path, "w", encoding="utf-8") as fh:
    fh.write(json.dumps(pkg, indent=2, ensure_ascii=False) + "\n")
PY
    then
      f="$LIBTMP/$name"
    else
      echo "  $name — замер из прежнего файла не перенесён (файл не разобран), кладу пакетный"
    fi
  fi
  polozhit_fajl config "$f" "$PROJECT_DIR/harness/config/$name"
done
# код — всегда обновляется
HOOK_FILES=()
for f in "$HERE"/hooks/*; do
  not_laid "hooks/${f##*/}" || HOOK_FILES+=("$f")
done
polozhit_v hooks "$PROJECT_DIR/scripts/hooks" ${HOOK_FILES[@]+"${HOOK_FILES[@]}"}
# settings.json продукта — не наш файл: слияние вместо замены. Хуки харнеса
# добавляются (по команде внутри matcher), ключи и хуки продукта остаются;
# permissions.defaultMode берётся харнесовский — подтверждения некому нажимать.
# Когда слитое равно пакетному, кладётся сам файл пакета: байты и сверка с пакетом
# прежние, и повторная раскладка ничего не «перекрывает» переформатированием.
SETTINGS_SRC="$HERE/hooks/project-settings.json"
if python3 -B - "$PROJECT_DIR/.claude/settings.json" "$SETTINGS_SRC" "$LIBTMP/settings.json" <<'PY'
import json, re, sys
old_path, pkg_path, out_path = sys.argv[1:4]
try:
    old = json.load(open(old_path, encoding="utf-8"))
except FileNotFoundError:
    old = {}
pkg = json.load(open(pkg_path, encoding="utf-8"))
merged = dict(old)
for key, val in pkg.items():
    if key not in ("hooks", "permissions"):
        merged.setdefault(key, val)
merged["permissions"] = {**old.get("permissions", {}), **pkg.get("permissions", {})}
hooks = merged["hooks"] = {ev: list(groups) for ev, groups in old.get("hooks", {}).items()}
# Сторож команд — один на вызов: два суда подряд складывают цену, а одноразовое «Да» владельца
# гасит первый, и второй отменяет согласованное. Узнаётся по имени файла: прежняя запись бывает
# под другим matcher, во второй группе, в кавычках и с абсолютным путём. Простой вызов заменяется
# пакетным. Обёртка копии судит неизвестно как, поэтому уходит из хуков, но хранится дословно.
JUDGE, SHELVED = re.compile(r"\bguard_(?:bash|entry|repair)\.py\b"), "harness_shelved_hooks"
PLAIN = re.compile(r"(?:\S*/)?python3?\s+\S*/scripts/hooks/guard_bash\.py\s*")
ours = [(ev, g.get("matcher"), h) for ev, groups in pkg["hooks"].items() for g in groups
        for h in g["hooks"] if JUDGE.search(h.get("command") or "")]
seen, limit = [], ours[0][2].get("timeout") if ours else None
for event, groups in hooks.items():
    kept = []
    for group in groups:
        stays = []
        for hook in group.get("hooks", []):
            command, place = hook.get("command") or "", (event, group.get("matcher"), hook)
            if not ours or not JUDGE.search(command):
                stays.append(hook)
            elif place in ours and place not in seen:
                seen.append(place)
                stays.append(hook)
            else:
                if "guard_entry.py" not in command and not PLAIN.fullmatch(re.sub(r"[\"'{}]", "", command)):
                    shelf = merged.setdefault(SHELVED, [])
                    shelf.append({"event": event, "matcher": group.get("matcher"), "hook": hook})
                    print(f"  .claude/settings.json: обёртка сторожа снята с хуков и сохранена в {SHELVED}: {command}")
                elif (hook.get("timeout") or 0) > (limit or 0):     # короче пакетного — поднят, как у прочих хуков
                    print(f"  .claude/settings.json: предел сторожа {hook['timeout']} с заменён пакетным {limit} с")
        if stays or not group.get("hooks"):
            kept.append({**group, "hooks": stays} if "hooks" in group else group)
    hooks[event] = kept
for event, groups in pkg["hooks"].items():
    have = hooks.setdefault(event, [])
    for group in groups:
        mine = next((g for g in have if g.get("matcher") == group.get("matcher")), None)
        if mine is None:
            have.append(group)
            continue
        known = {h.get("command") for h in mine.get("hooks", [])}
        mine["hooks"] = mine.get("hooks", []) + [h for h in group["hooks"] if h.get("command") not in known]
        # Предел короче пакетного поднимается: хук, снятый по сроку, запись пропускает, а не отменяет.
        limits = {h.get("command"): h["timeout"] for h in group["hooks"] if h.get("timeout")}
        mine["hooks"] = [{**h, "timeout": max(h["timeout"], limits[h["command"]])}
                         if h.get("timeout") and h.get("command") in limits else h for h in mine["hooks"]]
if merged != pkg:
    with open(out_path, "w", encoding="utf-8") as fh:
        fh.write(json.dumps(merged, indent=2, ensure_ascii=False) + "\n")
PY
then
  [[ ! -f "$LIBTMP/settings.json" ]] || SETTINGS_SRC="$LIBTMP/settings.json"
else
  echo "  .claude/settings.json продукта не разобран как JSON — кладу пакетный (прежний уйдёт копией)"
fi
polozhit_fajl settings "$SETTINGS_SRC" "$PROJECT_DIR/.claude/settings.json"
# «-r» обязателен: в scripts/ лежит КАТАЛОГ lib/ с общим модулем чтения
# конфига, от которого зависят четыре гейта. Без него cp печатал «omitting
# directory», раскладка шла дальше, и на новом сервере эти гейты падали бы
# импортом — а проверить было нечем: живой прогон раскладки из чистого клона
# делался впервые 10.09.2026 и нашёл это первым же запуском.
# Файлы верхнего уровня — через mv (среди них живой tg-dispatcher.sh),
# подкаталоги (lib/) — обычным cp -r: их никто не исполняет.
polozhit_v scripts "$PROJECT_DIR/scripts" "$HERE"/scripts/*
for subdir in "$HERE"/scripts/*/; do
  [[ -d "$subdir" ]] || continue
  subdir_name=$(basename "$subdir")
  lay_tree scripts-sub "$subdir" "$PROJECT_DIR/scripts/$subdir_name"
done
polozhit_v demons "$PROJECT_DIR/harness/demons" "$HERE"/demons/*
# Веб-панель управления: 11 файлов службы, которых раскладка не знала вовсе —
# правка панели не доезжала до другой машины (ревью спеки обновления, C5).
if [[ -d "$HERE/panel" ]]; then
  polozhit_v panel "$PROJECT_DIR/harness/panel" "$HERE"/panel/*
else
  plan_absent panel "$PROJECT_DIR/harness/panel/"
fi
# Исполнитель задач (runner): без укладки он оставался только в проекте харнеса
# и не доезжал до копий. Права файлов берёт дверь укладки из источника.
if [[ -d "$HERE/runner" ]]; then
  lay_tree runner "$HERE"/runner "$PROJECT_DIR/harness/runner"
else
  plan_absent runner "$PROJECT_DIR/harness/runner/"
fi
# harness/ на сервере зеркалит пакет: скилы, шаблоны, генератор, опись, плагин —
# пути «harness/skills» и т.д. из harness.conf и CLAUDE.md остаются верными
# skills-src/ доставляется ОБЯЗАТЕЛЬНО: генератор скилов берёт из него источники
# типа PACKAGE: (таблица расширений). Без него любая пересборка скилов на
# сервере падает «нет файла пакета skills-src/…» — а пересборка нужна и при
# дополнении таблицы расширений (01-SPEC §8), и при установке возможности.
# Улика: сквозной прогон установки возможности, 11.08 — установка набора
# дошла до конца и честно сказала «скилы не собраны».
lay_tree skills "$HERE"/skills "$PROJECT_DIR/harness/skills"
lay_tree skills-src "$HERE"/skills-src "$PROJECT_DIR/harness/skills-src"
lay_tree templates "$HERE"/шаблоны-задач "$PROJECT_DIR/harness/шаблоны-задач"
# Возможности: КОД набора обновляется всегда, а метки `.установлено` — живые
# данные и принадлежат серверу. Метки снимаются копией ДО двери и возвращаются
# ПОСЛЕ неё (ниже): иначе доставка кода «отключала» уже установленный набор, и
# скилы возможности исчезали молча. Дверь отказала — копия в $MARKS уходит
# с trap, а метки в проекте не тронуты.
if [[ -d "$HERE/vozmozhnosti" ]]; then
  MARKS=$(mktemp -d)
  if [[ -d "$PROJECT_DIR/harness/vozmozhnosti" ]]; then
    while IFS= read -r mark; do
      [[ -z "$mark" ]] && continue
      rel="${mark#"$PROJECT_DIR/harness/vozmozhnosti/"}"
      mkdir -p "$MARKS/$(dirname "$rel")"
      cp "$mark" "$MARKS/$rel"
    done < <(find "$PROJECT_DIR/harness/vozmozhnosti" -maxdepth 2 -name '.установлено' 2>/dev/null)
  fi
  lay_tree vozmozhnosti "$HERE"/vozmozhnosti "$PROJECT_DIR/harness/vozmozhnosti"
else
  plan_absent vozmozhnosti "$PROJECT_DIR/harness/vozmozhnosti/"
fi
polozhit_fajl harness-top "$HERE"/BUILD-SKILLS.py "$PROJECT_DIR/harness/BUILD-SKILLS.py"
if [[ -f "$HERE/README-ПЛАГИН.md" ]]; then
  polozhit_fajl harness-top "$HERE/README-ПЛАГИН.md" "$PROJECT_DIR/harness/README-ПЛАГИН.md"
else
  plan_absent harness-top "$PROJECT_DIR/harness/README-ПЛАГИН.md"
fi
if [[ -d "$HERE/.claude-plugin" ]]; then
  lay_tree plugin "$HERE/.claude-plugin" "$PROJECT_DIR/harness/.claude-plugin"
else
  plan_absent plugin "$PROJECT_DIR/harness/.claude-plugin/"
fi
# CLAUDE.md проекта — ЖИВОЙ файл: в нём правила этого проекта, дополненные
# владельцем и первой задачей продукта. Раскладка кладёт его только на ЧИСТУЮ
# установку. Улика 12.09.2026: когда файл пакета стал английской заготовкой,
# безусловное `cp -f` затёрло рабочие правила проекта на пятой раскладке за
# смену — восстановлено из git. Эталон всегда доступен рядом:
# harness/CLAUDE.md.
polozhit_fajl harness-top "$HERE"/CLAUDE.md "$PROJECT_DIR/harness/CLAUDE.md"
# Личность агента: ссылки @harness/self/* из CLAUDE.md без этих файлов битые.
# core.json — общее ядро копий, затирается всегда. instance.yaml — роль ЭТОЙ
# копии, живые данные: кладётся шаблоном пакета только когда у цели его нет.
polozhit_fajl self "$HERE/self/core.json" "$PROJECT_DIR/harness/self/core.json"
# Слой 1 личности для носителя (scripts/claude-run.sh): стандарты и роли. Это
# эталон пакета, как core.json: затирается всегда, правки проекта — через пакет.
polozhit_fajl self "$HERE/self/standards.md" "$PROJECT_DIR/harness/self/standards.md"
lay_tree self-roles "$HERE/self/roles" "$PROJECT_DIR/harness/self/roles"
# Старый образец пакета нёс личность самого харнеса. На чужом проекте это ложь:
# файл откладывается рядом, кладётся пустой шаблон. Любая иная заполненная
# личность — своя, её, например «Магазин цветов», не трогаем.
inst="$PROJECT_DIR/harness/self/instance.yaml"
if [[ -f "$inst" ]] && python3 - "$inst" "${PROJECT_NAME:-}" <<'PY'
import sys, yaml
try:
    d = yaml.safe_load(open(sys.argv[1], encoding="utf-8")) or {}
except Exception:
    sys.exit(1)
if not isinstance(d, dict):
    sys.exit(1)
# «project» — образец публичной 0.9.1, «project» — внутренний
old_sample = (str(d.get("копия") or "").strip() in ("project", "project")
          and str(d.get("роль") or "").strip() == "агент самого харнеса")
sys.exit(0 if old_sample and sys.argv[2] and sys.argv[2] != "project" else 1)
PY
then
  inst_old="$inst.old-$(date +%F-%H%M%S)"
  mv "$inst" "$inst_old"
  echo "  harness/self/instance.yaml — старый образец харнеса на проекте «$PROJECT_NAME», отложен в $(basename "$inst_old"), кладу шаблон"
fi
if [[ -f "$PROJECT_DIR/harness/self/instance.yaml" ]]; then
  echo "  harness/self/instance.yaml — роль этой копии, не трогаю"
else
  polozhit_fajl self "$HERE/self/instance.yaml" "$PROJECT_DIR/harness/self/instance.yaml"
fi
# главы UNIFIED — нормативная база: агент читает их и пересобирает скилы.
# Ищем рядом с пакетом (STARTER-PACKAGE/../UNIFIED или внутри пакета).
UNIFIED_SRC=""
# Две раскладки: в пакете главы лежат рядом, в публичной сборке — в служебном
# подкаталоге (владелец 12.09.2026: корень не должен начинаться с исходников).
# Порядок — от ближнего к дальнему: соседний каталог на машине бывает старым,
# и свой не должен уступать ему.
for cand in "$HERE/UNIFIED" "$HERE/../UNIFIED" "$HERE/../sluzhebnoe/UNIFIED" \
            "$HERE/../../UNIFIED" "$HERE/../../sluzhebnoe/UNIFIED"; do
  [[ -d "$cand" ]] && UNIFIED_SRC="$cand" && break
done
if [[ -n "$UNIFIED_SRC" ]]; then
  lay_tree unified "$UNIFIED_SRC" "$PROJECT_DIR/UNIFIED"
else
  echo "ВНИМАНИЕ: каталог UNIFIED рядом с пакетом не найден — главы не доставлены."
  echo "Скилы уже сгенерированы и работают; чтение глав (03-ЗАДАНИЕ §1 п.3) и"
  echo "пересборка скилов будут недоступны, пока UNIFIED не скопирован в $PROJECT_DIR/UNIFIED."
  plan_absent unified "$PROJECT_DIR/UNIFIED/"
fi
}
