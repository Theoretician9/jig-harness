# shellcheck shell=bash
# Часть раскладчика пакета: самотест, первая раскладка: полнота, слияния, повтор ничего не трогает.
# Подключает layout_parts.sh; сама по себе не запускается.

layout_selftest_first() {
  part_slot; ( ok_flag=1
  run_stand "$T/install.conf" "$T/harness.conf" 2>&1 | tee "$T/первая-раскладка.log" \
    || { echo "SELFTEST: раскладка упала"; exit 1; }
  ok_flag=1
  # Первая раскладка пересобирает производные и пишет состояние: оно обязано лечь в стенд.
  if [[ -d "$T/дом/state" ]] && ! grep -qF 'Permission denied' "$T/первая-раскладка.log"; then
    echo "  ок    состояние стенда — в его каталоге, места машины не тронуты"
  else
    echo "  ПЛОХО состояние стенда легло мимо его каталога: $(grep -F 'Permission denied' "$T/первая-раскладка.log" | tail -1)"; ok_flag=0
  fi
  for f in "$T/proj/scripts/hooks/guard_bash.py" "$T/proj/scripts/deploy.sh" \
           "$T/proj/harness/demons/heartbeat-watch.sh" "$T/proj/CLAUDE.md" \
           "$T/proj/.claude/settings.json" "$T/proj/harness/skills/task-intake/SKILL.md" \
           "$T/proj/harness/panel/server.py"; do
    [[ -f "$f" ]] || { echo "SELFTEST: нет $f"; ok_flag=0; }
  done
  # Полнота раскладки: каждый файл пакета в раскладываемых каталогах лежит в
  # проекте или назван в LAYOUT_NOT_LAID. Судит find по пакету и по проекту, а не
  # маски копирования: сверка теми же масками слепа к файлам, которых маска не знает.
  # Пара «каталог пакета : каталог проекта»; scripts/ — рекурсивно, остальное плоско.
  n_pkg=0
  for pair in config:harness/config hooks:scripts/hooks demons:harness/demons \
              panel:harness/panel agents:.claude/agents scripts:scripts; do
    src="${pair%%:*}"; dst="${pair#*:}"
    # Плоские каталоги копируются глобом «*», он скрытых файлов (.gitkeep) не берёт
    # и класть их в проект незачем — не судим; scripts/ идёт lay_tree и берёт всё.
    depth=(-maxdepth 1 ! -name '.*'); [[ "$src" == scripts ]] && depth=()
    [[ -d "$HERE/$src" ]] || { echo "SELFTEST: нет каталога пакета $src — полнота не судится"; ok_flag=0; continue; }
    while IFS= read -r -d '' f; do
      rel="${f#"$HERE/$src/"}"; n_pkg=$((n_pkg+1))
      not_laid "$src/$rel" && continue
      [[ -e "$T/proj/$dst/$rel" ]] || { echo "SELFTEST: файл пакета $src/$rel не доехал до проекта ($dst/$rel) и не назван в LAYOUT_NOT_LAID"; ok_flag=0; }
    done < <(find "$HERE/$src" ${depth[@]+"${depth[@]}"} -name __pycache__ -prune -o -type f -print0)
  done
  (( n_pkg > 0 )) || { echo "SELFTEST: проверка полноты не нашла ни одного файла пакета"; ok_flag=0; }
  # Перенос «замер» библиотеки процессов: у живого файла замер заполнен у a и b
  # и есть лишняя запись c, у a ещё и правлено «название». После раскладки замер a, b
  # прежний, c нет, «название» — пакетное. Больной вид: замер сброшен в «не измерено».
  # c нет ни в пакете, ни в прежней сборке (опись стенда — HEAD пакета): своя запись
  # копии, она обязана лечь в слой установки стенда, а не пропасть. Пакет без git (чистая
  # установка с архива) прежней сборки не знает: слой пуст, а снятая запись названа вслух.
  LIB="$T/proj/harness/config/process-library.json"
  python3 -B - "$LIB" <<'PY'
import json, sys
path = sys.argv[1]
lib = json.load(open(path, encoding="utf-8"))
recs = [r for r in lib["процессы"] if "доля_нагрузки" in r]
for r in recs[:2]:
    r["доля_нагрузки"]["замер"] = {"дата": "2026-01-01", "неделя": {"id": r["id"]}}
recs[0]["название"] = "СТАРОЕ"
# Статус живой нарочно: копия первой записи унаследовала бы её «снят …», а снятую
# раскладка верно не переносит — проба судила бы не тот случай.
extra = json.loads(json.dumps(recs[0])); extra["id"] = "c-extra"; extra["статус"] = "работает"
lib["процессы"].append(extra)
open(path, "w", encoding="utf-8").write(json.dumps(lib, indent=2, ensure_ascii=False) + "\n")
PY
  # Производный документ от прежней версии: после голой раскладки он обязан сойтись.
  mkdir -p "$T/proj/docs"; echo "# устаревший документ прежней версии" > "$T/proj/docs/живая-проверка-механизмов.md"
  run_stand "$T/install.conf" "$T/harness.conf" > "$T/перенос.вывод" || true
  python3 -B "$T/proj/scripts/build-live-check-list.py" --проверить >/dev/null 2>&1 \
    || { echo "SELFTEST: после раскладки производный документ не сошёлся с --проверить"; ok_flag=0; }
  export HARNESS_LAYOUT_DERIVED=0   # дальше в этой части судят не производные
  lib_verdict=$(python3 -B - "$LIB" "$HERE/config/process-library.json" "$T/слой-процессов.json" \
      "$T/proj/.layout-manifest" "$T/перенос.вывод" <<'PY'
import json, os, re, sys
new = json.load(open(sys.argv[1], encoding="utf-8"))
pkg = json.load(open(sys.argv[2], encoding="utf-8"))
layer = json.load(open(sys.argv[3], encoding="utf-8"))["процессы"] if os.path.exists(sys.argv[3]) else []
recs = [r for r in pkg["процессы"] if "доля_нагрузки" in r]
by_id = {r["id"]: r for r in new["процессы"]}
bad = []
for r in recs[:2]:
    got = by_id.get(r["id"], {}).get("доля_нагрузки", {}).get("замер")
    if got != {"дата": "2026-01-01", "неделя": {"id": r["id"]}}:
        bad.append(f"замер {r['id']} не перенесён: {got!r}")
if "c-extra" in by_id:
    bad.append("запись c-extra, которой нет в пакете, осталась")
if by_id[recs[0]["id"]]["название"] != recs[0]["название"]:
    bad.append("«название» не пакетное")
if len(new["процессы"]) != len(pkg["процессы"]):
    bad.append("число записей не равно пакетному")
manifest = open(sys.argv[4], encoding="utf-8").read().split("\n")
known_build = len(manifest) > 1 and re.fullmatch(r"# пакет [0-9a-f]{40}", manifest[1])
expected = ["c-extra"] if known_build else []
if [r["id"] for r in layer] != expected:
    bad.append(f"слой установки стенда {[r['id'] for r in layer]}, ждали {expected}")
if not known_build and not re.search(r"записи не из пакета сняты \([^)]*c-extra", open(sys.argv[5], encoding="utf-8").read()):
    bad.append("пакет без git: снятая запись c-extra не названа")
print("; ".join(bad))
PY
)
  if [[ -z "$lib_verdict" ]]; then
    echo "  ок    замер process-library.json перенесён по id, своя запись — в слое установки, поля пакета на месте"
  else
    echo "  ПЛОХО замер process-library.json: $lib_verdict"; ok_flag=0
  fi
  # БОЛЬНОЙ СЛУЧАЙ C4: перезапись обязана менять inode. cp -f писал в тот же
  # номер файла, а его в этот момент исполняет живой диспетчер канала — bash
  # дочитывал подменённый на ходу скрипт и ломался на середине.
  TARGET_FILE="$T/proj/scripts/hooks/guard_bash.py"
  # Файл ИЗМЕНИЛСЯ — перезапись обязана дать новый inode. Портим копию в
  # проекте: иначе раскладка законно ничего не трогает (см. пробу ниже).
  echo "# прежняя версия пакета" >> "$TARGET_FILE"
  as_previous_release "$T/proj" scripts/hooks/guard_bash.py
  INODE_BEFORE=$(stat -c %i "$TARGET_FILE" 2>/dev/null || echo нет)
  # Случай м): перекрытый файл обязан лечь копией в архив стенда — blob правки.
  archived_copy_check() {  # $1=метка случая, $2=путь в проекте, $3=blob прежнего файла
    local found=0 copy
    while IFS= read -r copy; do
      [[ -n "$copy" && "$(git hash-object "$copy")" == "$3" ]] && found=1
    done < <(find "$T/копии/раскладка" -path "*/files/$2" -type f 2>/dev/null || true)
    if (( found )); then
      echo "  ок    м) $1: прежний $2 лёг копией в архив стенда"
    else
      echo "  ПЛОХО м) $1: копии прежнего $2 (blob ${3:0:12}) в $T/копии/раскладка/*/files/ нет — файл перезаписан без копии"; ok_flag=0
    fi
  }
  C4_WAS=$(git hash-object "$TARGET_FILE")
  run_stand "$T/install.conf" "$T/harness.conf" >/dev/null || true
  INODE_AFTER=$(stat -c %i "$TARGET_FILE" 2>/dev/null || echo нет)
  if [[ "$INODE_BEFORE" != "$INODE_AFTER" ]]; then
    echo "  ок    изменившийся файл перезаписан с новым номером ($INODE_BEFORE → $INODE_AFTER): живой процесс дочитает прежний"
  else
    echo "  ПЛОХО перезапись идёт в тот же номер файла — работающий скрипт рвётся на середине"; ok_flag=0
  fi
  archived_copy_check C4 scripts/hooks/guard_bash.py "$C4_WAS"

  # БОЛЬНОЙ СЛУЧАЙ 12.09.2026: НЕизменившийся файл раскладка трогать не должна.
  # Прежде она копировала всё подряд, mtime обновлялся у каждого файла, и гейт
  # внешних вызовов после каждой раскладки объявлял службы «работают на старом
  # коде» — трижды за смену, с ненужным перезапуском панели и диспетчера.
  MTIME_BEFORE=$(stat -c %Y "$TARGET_FILE" 2>/dev/null || echo нет)
  sleep 1
  run_stand "$T/install.conf" "$T/harness.conf" >/dev/null || true
  MTIME_AFTER=$(stat -c %Y "$TARGET_FILE" 2>/dev/null || echo нет)
  if [[ "$MTIME_BEFORE" == "$MTIME_AFTER" ]]; then
    echo "  ок    БОЛЬНОЙ СЛУЧАЙ: неизменившийся файл не тронут — гейт свежести не будят зря"
  else
    echo "  ПЛОХО раскладка обновила время у неизменившегося файла ($MTIME_BEFORE → $MTIME_AFTER)"; ok_flag=0
  fi

  # генератор скилов на сервере работоспособен: источники PACKAGE: доставлены,
  # главы UNIFIED на месте. Проверяется прогоном, а не наличием файлов.
  if python3 "$T/proj/harness/BUILD-SKILLS.py" >/dev/null 2>"$T/скилы.err"; then :; else
    echo "SELFTEST: пересборка скилов на разложенном сервере упала: $(tr '\n' ' ' < "$T/скилы.err" | cut -c1-200)"; ok_flag=0
  fi
  # возможности доставлены целиком и исполняемы
  for f in "$T/proj/harness/vozmozhnosti/mobilnaya-razrabotka/install.sh" \
           "$T/proj/harness/vozmozhnosti/mobilnaya-razrabotka/МАНИФЕСТ.conf" \
           "$T/proj/harness/vozmozhnosti/mobilnaya-razrabotka/bin/mobile-loop" \
           "$T/proj/scripts/capability.sh"; do
    [[ -f "$f" ]] || { echo "SELFTEST: нет $f"; ok_flag=0; }
  done
  # метка установки — живые данные: повторная доставка кода НЕ должна её снимать,
  # иначе обновление харнеса молча отключало бы установленный набор
  : > "$T/proj/harness/vozmozhnosti/mobilnaya-razrabotka/.установлено"
  run_stand "$T/install.conf" "$T/harness.conf" >/dev/null
  [[ -f "$T/proj/harness/vozmozhnosti/mobilnaya-razrabotka/.установлено" ]] || \
    { echo "SELFTEST: повторная раскладка сняла метку установленной возможности"; ok_flag=0; }
  # .gitignore создан при первой раскладке и с нужными строками
  if [[ -f "$T/proj/.gitignore" ]] && grep -q '__pycache__/' "$T/proj/.gitignore"; then
    :
  else
    echo "SELFTEST: .gitignore не создан или без __pycache__/"; ok_flag=0
  fi
  # идемпотентность: правим STATE.md и .gitignore как «живые», повторная раскладка не затирает
  echo "живое состояние" > "$T/proj/STATE.md"
  echo "живой gitignore" > "$T/proj/.gitignore"
  run_stand "$T/install.conf" "$T/harness.conf" >/dev/null
  grep -q "живое состояние" "$T/proj/STATE.md" || { echo "SELFTEST: затёрт живой STATE.md"; ok_flag=0; }
  # БОЛЬНОЙ СЛУЧАЙ 12.09.2026: cp -f затёр РАБОЧИЕ правила проекта заготовкой
  # пакета. Пока файлы совпадали, это было незаметно; когда заготовка стала
  # английской, пятая раскладка за смену снесла правила (вернули из git).
  echo "живые правила проекта" > "$T/proj/CLAUDE.md"
  run_stand "$T/install.conf" "$T/harness.conf" >/dev/null
  grep -q "живые правила проекта" "$T/proj/CLAUDE.md" \
    || { echo "SELFTEST: затёрт живой CLAUDE.md проекта"; ok_flag=0; }
  [[ -f "$T/proj/harness/CLAUDE.md" ]] \
    || { echo "SELFTEST: эталон harness/CLAUDE.md не доставлен"; ok_flag=0; }
  # Продукт со своим CLAUDE.md и своим settings.json: после двух раскладок импортов
  # личности нет (её даёт носитель), @STATE.md один, свои ключи и хук продукта на месте, хуки харнеса есть.
  # Больной вид: импорта нет (личность не грузится) или settings продукта заменён. Файл подменён
  # после описи, как у живой копии: дверь его не удерживает, иначе новые хуки харнеса не доедут.
  printf 'правила продукта без перевода строки' > "$T/proj/CLAUDE.md"
  cat > "$T/proj/.claude/settings.json" <<'JSON'
{"myKey": {"a": 1}, "permissions": {"allow": ["Bash(ls)"]},
 "hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": "product-own-hook.sh"}]}],
           "MyEvent": [{"hooks": [{"type": "command", "command": "product-event.sh"}]}]}}
JSON
  run_stand "$T/install.conf" "$T/harness.conf" >/dev/null || true
  run_stand "$T/install.conf" "$T/harness.conf" >/dev/null || true
  merge_verdict=$(python3 -B - "$T/proj" <<'PY'
import json, sys
proj = sys.argv[1]
bad = []
text = open(f"{proj}/CLAUDE.md", encoding="utf-8").read()
if not text.startswith("правила продукта без перевода строки\n"):
    bad.append("текст продукта в CLAUDE.md тронут")
if "@harness/self/" in text:
    bad.append("импорт личности в CLAUDE.md есть (личность даёт носитель, ждали 0)")
if text.count("@STATE.md") != 1:
    bad.append(f"импорт @STATE.md встречается {text.count('@STATE.md')} раз (ждали 1)")
st = json.load(open(f"{proj}/.claude/settings.json", encoding="utf-8"))
if st.get("myKey") != {"a": 1} or st["permissions"].get("allow") != ["Bash(ls)"]:
    bad.append("свои ключи продукта потеряны")
cmds = [h["command"] for g in st["hooks"].get("PreToolUse", []) for h in g["hooks"]]
if "product-own-hook.sh" not in cmds:
    bad.append("хук продукта потерян")
if not any("guard_bash.py" in c for c in cmds):
    bad.append("хука guard_bash.py харнеса нет")
# Один сторож законно стоит на разных matcher (Bash и Read|Grep): задвоение — повтор пары.
guard_pairs = [(g.get("matcher"), h["command"]) for g in st["hooks"].get("PreToolUse", [])
               for h in g["hooks"] if "guard_bash.py" in h["command"]]
if len(guard_pairs) != len(set(guard_pairs)):
    bad.append("хук харнеса задвоен")
if "MyEvent" not in st["hooks"]:
    bad.append("чужое событие потеряно")
if st["permissions"].get("defaultMode") != "bypassPermissions":
    bad.append("defaultMode харнеса не выставлен")
print("; ".join(bad))
PY
)
  if [[ -z "$merge_verdict" ]]; then
    echo "  ок    CLAUDE.md и settings.json продукта: импортов личности нет, свои ключи и хуки на месте, хуки харнеса добавлены"
  else
    echo "  ПЛОХО слияние с продуктом: $merge_verdict"; ok_flag=0
  fi
  grep -q "живой gitignore" "$T/proj/.gitignore" || { echo "SELFTEST: затёрт живой .gitignore"; ok_flag=0; }
  # Живой .gitignore без строк харнеса прошёл три раскладки: каждая строка
  # харнеса (и .tasks/*/живьём находки sample-35) стоит ровно один раз.
  ignore_verdict=$(python3 -B - "$HERE/scripts/lib/ignore_lines.py" "$T/proj/.gitignore" <<'PY'
import importlib.util, sys
spec = importlib.util.spec_from_file_location("ignore_lines", sys.argv[1])
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
rows = open(sys.argv[2], encoding="utf-8").read().split("\n")
wrong = {line: rows.count(line) for line in module.LINES if rows.count(line) != 1}
if ".tasks/*/живьём" not in module.LINES or not module.LINES:
    wrong["перечень"] = "без .tasks/*/живьём"
print(wrong or "")
PY
)
  if [[ -z "$ignore_verdict" ]]; then
    echo "  ок    живой .gitignore после трёх раскладок: строки харнеса дописаны по разу"
  else
    echo "  ПЛОХО живой .gitignore: строки харнеса не по разу: $ignore_verdict"; ok_flag=0
  fi

  # ── БОЛЬНОЙ СЛУЧАЙ: образец harness.conf в проекте ────────────────────────
  # Гейт ключей образца по умолчанию судит <проект>/harness/config/harness.conf,
  # поэтому раскладка обязана заменять его образцом пакета. Образец — не живой
  # конфиг: живой живёт в /etc/harness и не затирается (селфтест /etc не трогает
  # вовсе). Второй случай кладёт в проект образец ПРЕЖНЕЙ версии: «кладу, только
  # если нет» (как pipeline.yaml) зеленел бы на чистой раскладке.
  SAMPLE_PKG="$HERE/config/harness.conf"
  SAMPLE_PROJ="$T/proj/harness/config/harness.conf"
  if [[ -f "$SAMPLE_PKG" ]]; then
    run_stand "$T/install.conf" "$T/harness.conf" >/dev/null || true
    if cmp -s "$SAMPLE_PKG" "$SAMPLE_PROJ"; then
      echo "  ок    раскладка положила образец harness.conf в проект, побайтно равный пакету"
    else
      echo "  ПЛОХО после раскладки $SAMPLE_PROJ не равен образцу пакета ($( [[ -f "$SAMPLE_PROJ" ]] && echo отличается || echo нет файла ))"; ok_flag=0
    fi
    mkdir -p "$(dirname "$SAMPLE_PROJ")"
    { echo "# образец прежней версии харнеса"; sed '$d' "$SAMPLE_PKG"; } > "$SAMPLE_PROJ"
    as_previous_release "$T/proj" harness/config/harness.conf
    SAMPLE_WAS=$(git hash-object "$SAMPLE_PROJ")
    run_stand "$T/install.conf" "$T/harness.conf" >/dev/null || true
    if cmp -s "$SAMPLE_PKG" "$SAMPLE_PROJ"; then
      echo "  ок    БОЛЬНОЙ: образец прежней версии в проекте заменён образцом пакета"
    else
      echo "  ПЛОХО БОЛЬНОЙ: образец прежней версии в проекте пережил раскладку — гейт ключей образца судит старый файл"; ok_flag=0
    fi
    archived_copy_check "образец прежней версии" harness/config/harness.conf "$SAMPLE_WAS"
  else
    echo "SELFTEST: в пакете нет config/harness.conf — случай образца в проекте судить не по чему"; ok_flag=0
  fi

  # ── БОЛЬНОЙ СЛУЧАЙ: маски сторожа модели — файл пакета, не настройка ──────
  # Маски «путь → (вид, кто)» лежали в models.yaml, а тот — LIVE_SETTINGS: на
  # установке v0.6.0 раздела не было вовсе, раскладка его не доносила, и сторож
  # модели молча пропускал любую запись. Теперь маски — model-artifacts.yaml,
  # раскладка кладёт его КАЖДЫЙ раз. Второй прогон — поверх ПРЕЖНЕЙ версии
  # файла: «кладу, только если нет» зеленел бы на чистой раскладке. Живая
  # models.yaml при этом цела — её метка переживает обе раскладки.
  ART_PKG="$HERE/config/model-artifacts.yaml"
  ART_PROJ="$T/proj/harness/config/model-artifacts.yaml"
  MODELS_PROJ="$T/proj/harness/config/models.yaml"
  if [[ -f "$ART_PKG" ]]; then
    mkdir -p "$(dirname "$MODELS_PROJ")"
    [[ -f "$MODELS_PROJ" ]] || cp "$HERE/config/models.yaml" "$MODELS_PROJ"
    echo "# метка владельца: живая таблица моделей" >> "$MODELS_PROJ"
    MODELS_BEFORE=$(sha256sum < "$MODELS_PROJ")
    run_stand "$T/install.conf" "$T/harness.conf" >/dev/null || true
    if cmp -s "$ART_PKG" "$ART_PROJ"; then
      echo "  ок    раскладка положила model-artifacts.yaml в проект, побайтно равный пакету"
    else
      echo "  ПЛОХО после раскладки $ART_PROJ не равен файлу пакета ($( [[ -f "$ART_PROJ" ]] && echo отличается || echo нет файла ))"; ok_flag=0
    fi
    { echo "# маски прежней версии харнеса"; sed '$d' "$ART_PKG"; } > "$ART_PROJ"
    as_previous_release "$T/proj" harness/config/model-artifacts.yaml
    ART_WAS=$(git hash-object "$ART_PROJ")
    run_stand "$T/install.conf" "$T/harness.conf" >/dev/null || true
    if cmp -s "$ART_PKG" "$ART_PROJ"; then
      echo "  ок    БОЛЬНОЙ: прежняя версия model-artifacts.yaml в проекте заменена файлом пакета"
    else
      echo "  ПЛОХО БОЛЬНОЙ: прежняя версия model-artifacts.yaml пережила раскладку — сторож судит старые маски"; ok_flag=0
    fi
    archived_copy_check "маски прежней версии" harness/config/model-artifacts.yaml "$ART_WAS"
    if [[ "$(sha256sum < "$MODELS_PROJ")" == "$MODELS_BEFORE" ]]; then
      echo "  ок    живая models.yaml проекта не тронута двумя раскладками"
    else
      echo "  ПЛОХО раскладка изменила живую models.yaml проекта — значения владельца затёрты"; ok_flag=0
    fi
  else
    echo "  ПЛОХО в пакете нет config/model-artifacts.yaml — маскам сторожа модели не с чего доехать до установки"; ok_flag=0
  fi

  # ── БОЛЬНОЙ СЛУЧАЙ: каталог назначения без права записи ───────────────────
  # Улика 11.08.2026: раскладка упала на cp посередине и оставила
  # полуобновлённое дерево. Ждём: отказ ДО первого копирования, названные
  # каталоги, готовая команда chown — и ни одного скопированного файла.
  if [[ $(id -u) -eq 0 ]]; then
    echo "SELFTEST: случай прав ПРОПУЩЕН — под root каталог без права записи невоспроизводим; прогоните от имени агента"
  else
    mkdir -p "$T/закрытый"
    cat > "$T/закрытый.conf" <<EOF
PROJECT_DIR="$T/закрытый/proj"
AGENT_USER="$(id -un)"
LOG_DIR="$T/log"
HEARTBEAT_DIR="$T/hb"
EOF
    mkdir -p "$T/закрытый/proj"
    chmod 500 "$T/закрытый/proj"          # войти можно, писать нельзя
    deny_rc=0
    deny=$(run_stand "$T/закрытый.conf" "$T/harness.conf" 2>&1) || deny_rc=$?
    chmod 700 "$T/закрытый/proj"
    rights_bad=()
    # Код 3, а не просто ≠ 0: update.py читает код 1 как сбой середины и
    # раскладывает прежнюю версию поверх нетронутого проекта.
    [[ $deny_rc -eq 3 ]] || rights_bad+=("раскладка в закрытый каталог ответила кодом $deny_rc (ждали 3 — «не начата»)")
    grep -q "РАСКЛАДКА НЕ НАЧАТА" <<<"$deny" || rights_bad+=("отказ не назвал себя («РАСКЛАДКА НЕ НАЧАТА»): ${deny:0:200}")
    grep -q "sudo chown -R" <<<"$deny" || rights_bad+=("в отказе нет готовой команды chown")
    grep -q "$T/закрытый/proj" <<<"$deny" || rights_bad+=("отказ не назвал каталог")
    # Главное: НИ ОДНОГО файла. Пустой каталог — весь смысл проверки.
    copied=$(find "$T/закрытый/proj" -mindepth 1 | wc -l)
    [[ "$copied" -eq 0 ]] || rights_bad+=("при отказе прав скопировано $copied объектов — дерево полуобновлено")
    if (( ${#rights_bad[@]} == 0 )); then
      echo "  ок    п) БОЛЬНОЙ СЛУЧАЙ: закрытый на запись каталог → отказ кодом 3 до первого cp, скопировано 0 объектов"
    else
      printf '  ПЛОХО п) %s\n' "${rights_bad[@]}"; ok_flag=0
    fi
  fi
  part_end ) > "$PART_OUT" 2>&1 &
}
