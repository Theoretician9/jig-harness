# shellcheck shell=bash
# Часть раскладчика пакета: шаги после двери укладки. Всё, что в проекте не файл пакета: info/exclude, метки возможностей,
# права, CLAUDE.md, живые данные, хуки git, скилы, производные документы, службы и меню бота.
# Подключает layout_parts.sh; сама по себе не запускается.

# Опись лежит в корне проекта и не должна попасть в коммиты проекта (граница §0:
# одна строка info/exclude, .gitignore не трогаем). Пишем только когда проект сам
# корень репозитория: у подкаталога чужого репозитория git отдаёт exclude РОДИТЕЛЯ.
# Относительный ответ rev-parse читаем от проекта: --path-format есть не во всех git.
exclude_line() {
  local top path
  top=$(git -C "$PROJECT_DIR" rev-parse --show-toplevel 2>/dev/null) || top=""
  if [[ -z "$top" ]]; then
    echo "info/exclude не тронут: нет репозитория"; return 0
  fi
  if [[ "$(realpath "$top")" != "$(realpath "$PROJECT_DIR")" ]]; then
    echo "info/exclude не тронут: проект не корень репозитория ($top)"; return 0
  fi
  path=$(git -C "$PROJECT_DIR" rev-parse --git-path info/exclude 2>/dev/null) || path=""
  if [[ -z "$path" ]]; then
    echo "info/exclude не тронут: git не назвал путь"; return 0
  fi
  [[ "$path" == /* ]] || path="$PROJECT_DIR/$path"
  if [[ -f "$path" ]] && grep -qxF '/.layout-manifest' "$path"; then
    echo "info/exclude: строка /.layout-manifest уже есть в $path"; return 0
  fi
  # Файлы уже легли: отказ записи (exclude только для чтения, каталог чужого
  # владельца) не должен ронять раскладку под set -e и запускать откат обновления.
  local why
  if why=$(append_exclude_line "$path" 2>&1); then
    echo "info/exclude: строка /.layout-manifest дописана в $path"
  else
    echo "info/exclude не тронут: $(head -n1 <<< "$why")"
  fi
  return 0
}
append_exclude_line() {
  local path="$1"
  mkdir -p "$(dirname "$path")" || return 1
  if [[ -s "$path" && -n "$(tail -c1 "$path")" ]]; then printf '\n' >> "$path" || return 1; fi
  printf '%s\n' '/.layout-manifest' >> "$path" || return 1
}
layout_finish() {
exclude_line
if [[ -n "$UNIFIED_SRC" ]]; then
  echo "UNIFIED доставлен: $PROJECT_DIR/UNIFIED"
fi

if [[ -n "$MARKS" ]]; then
  while IFS= read -r mark; do
    [[ -z "$mark" ]] && continue
    rel="${mark#"$MARKS/"}"
    cp "$mark" "$PROJECT_DIR/harness/vozmozhnosti/$rel"
  done < <(find "$MARKS" -name '.установлено' 2>/dev/null)
  # Имя файла кода — латиницей (задача hr.имена-файлов-латиницей): под старым
  # именем «установить.sh» chmod не находил ничего, и на чистой установке
  # ставильщик возможности приезжал без флага исполнения (12.09.2026).
  chmod +x "$PROJECT_DIR"/harness/vozmozhnosti/*/install.sh 2>/dev/null || true
  chmod +x "$PROJECT_DIR"/harness/vozmozhnosti/*/bin/* 2>/dev/null || true
  echo "возможности доставлены: $(cd "$PROJECT_DIR/harness/vozmozhnosti" && printf '%s ' */ 2>/dev/null)"
fi
# Откат возвращает владельцу его файл с его режимом (700, 644): общий +x его испортил бы.
# Чужой файл (root после ручного акта) chmod не берёт даже с готовым +x, и под set -e отказ
# валил всю раскладку с откатом обновления. Агент такой файл не починит: с +x он рабочий и
# молча пропускается, без +x — называется, а остальные идут (отказ отнял бы и их).
if [[ ${#ROLLBACK_ARGS[@]} -eq 0 ]]; then
  for f in "$PROJECT_DIR"/scripts/*.sh "$PROJECT_DIR"/scripts/hooks/*.sh "$PROJECT_DIR"/harness/demons/*.sh; do
    [[ -x "$f" ]] || chmod +x "$f" 2>/dev/null \
      || echo "chmod +x пропущен: $f — владелец $(stat -L -c %U "$f"), без +x"
  done
fi

# Корневой CLAUDE.md ложится только после двери: при её отказе проект не тронут.
if [[ ! -f "$PROJECT_DIR/CLAUDE.md" ]]; then
  cp -f "$HERE"/CLAUDE.md "$PROJECT_DIR/CLAUDE.md"
  echo "CLAUDE.md создан из заготовки пакета (чистая установка)"
else
  # В CLAUDE.md продукта дописываются только недостающие строки-импорты из
  # CLAUDE.md пакета (личность, STATE, память): без них агент не загружает
  # личность. Целиком @harness/CLAUDE.md не годится — вложенные @-пути
  # считаются от каталога того файла, и импорты из harness/ ломались бы.
  # У раскладки «с нуля» файл равен пакетному, дописывать нечего — идемпотентно.
  mapfile -t IMPORTS < <(grep -E '^@' "$HERE"/CLAUDE.md | sed 's/[[:space:]]*$//')
  # Прежние раскладки дописывали @harness/self/*: личность теперь приходит
  # системным промптом носителя, и импорт даёт её второй раз (~3 200 токенов).
  if grep -q '^@harness/self/' "$PROJECT_DIR/CLAUDE.md"; then
    sed -i '/^@harness\/self\//d' "$PROJECT_DIR/CLAUDE.md"
    echo "CLAUDE.md проекта: сняты прежние импорты личности @harness/self/*"
  fi
  MISSING=()
  for line in "${IMPORTS[@]}"; do
    grep -qxF -- "$line" "$PROJECT_DIR/CLAUDE.md" || MISSING+=("$line")
  done
  if (( ${#MISSING[@]} )); then
    [[ -z "$(tail -c1 "$PROJECT_DIR/CLAUDE.md")" ]] || echo >> "$PROJECT_DIR/CLAUDE.md"
    { echo; echo "<!-- харнес: личность агента и память -->"; printf '%s\n' "${MISSING[@]}"; } >> "$PROJECT_DIR/CLAUDE.md"
    echo "CLAUDE.md проекта: дописаны импорты харнеса (${#MISSING[@]}); остальное не тронуто"
  else
    echo "CLAUDE.md проекта не тронут (живой файл, импорты харнеса на месте); эталон — harness/CLAUDE.md"
  fi
fi

# живые данные — только если ещё нет
[[ -f "$PROJECT_DIR/STATE.md"    ]] || cp "$HERE/STATE.md"    "$PROJECT_DIR/STATE.md"
[[ -f "$PROJECT_DIR/dev-map.yaml" ]] || cp "$HERE/dev-map.yaml" "$PROJECT_DIR/dev-map.yaml"
[[ -d "$PROJECT_DIR/память"      ]] || cp -r "$HERE/память"    "$PROJECT_DIR/память"

# .gitignore: IDE-файлы, байткод и следы механизмов харнеса не должны попадать
# в репо (улика: __pycache__ однажды уехал вместе с пакетом). Живой файл
# принадлежит проекту: строки харнеса только дописываются, если их нет, — иначе
# установленный раньше проект не получал строк новых механизмов (sample-35, 11.11.2026).
# Файлы уже легли: отказ записи не должен ронять раскладку под set -e.
python3 -B "$HERE/scripts/lib/ignore_lines.py" "$PROJECT_DIR/.gitignore" \
  || echo "ВНИМАНИЕ: .gitignore не сверен — python3 -B $HERE/scripts/lib/ignore_lines.py $PROJECT_DIR/.gitignore (причина выше)"

# конфиг порогов — не затирать живой. В селфтесте шаг пропускается ВОВСЕ
# (П-11): селфтест не трогает /etc никогда — под root он клал бы боевой конфиг
# прямо из теста.
if [[ "${HARNESS_SELFTEST:-0}" == 1 ]]; then
  : # /etc/harness в селфтесте неприкосновенен
elif [[ ! -f /etc/harness/harness.conf ]]; then
  # «Нет прав» и «нет каталога» — разные беды, сообщение не должно врать (П-11):
  # каталога может не быть вовсе — создаём, если можем, иначе честно говорим,
  # чего именно не хватает и какой командой это чинится.
  if [[ ! -d /etc/harness ]] && ! mkdir -p /etc/harness 2>/dev/null; then
    echo "ВНИМАНИЕ: каталога /etc/harness нет и создать его прав не хватает — выполните: sudo mkdir -p /etc/harness && sudo cp '$HERE/config/harness.conf' /etc/harness/harness.conf"
  elif cp "$HERE/config/harness.conf" /etc/harness/harness.conf 2>/dev/null; then
    echo "конфиг порогов положен в /etc/harness/harness.conf"
  else
    echo "ВНИМАНИЕ: нет прав на запись в /etc/harness — выполните: sudo cp '$HERE/config/harness.conf' /etc/harness/harness.conf"
  fi
fi

# Ротация логов харнеса. Заведено 10.09.2026 по ревизии: без неё $LOG_DIR
# дорос до 121 МБ, а отдельные логи — до 7 МБ, и события в них тонули.
# Только сверка: ставит файл установщик (П-11).
if [[ "${HARNESS_SELFTEST:-0}" == 1 ]]; then
  : # /etc в селфтесте неприкосновенен
elif ! cmp -s "$HERE/config/logrotate-harness" /etc/logrotate.d/harness; then
  # /etc раскладчику (agent) не писать: файл ставит установщик под root, здесь только сверка.
  echo "ВНИМАНИЕ: /etc/logrotate.d/harness нет или он не совпадает с пакетом — ставит установщик: sudo bash USTANOVIT.sh --resume"
fi

# pre-commit: симлинк, если репозиторий уже есть
if [[ -d "$PROJECT_DIR/.git" ]]; then
  ln -sf ../../scripts/pre-commit-gate.sh "$PROJECT_DIR/.git/hooks/pre-commit"
  echo "pre-commit подключён симлинком"
  # commit-msg: суд хакатона по трейлеру Dev-Map (сообщения на стадии pre-commit ещё нет)
  ln -sf ../../scripts/commit-msg-gate.sh "$PROJECT_DIR/.git/hooks/commit-msg"
  echo "commit-msg подключён симлинком"
  # post-commit: общий индекс догоняет HEAD после коммита личным индексом
  ln -sf ../../scripts/post-commit-heal-index.sh "$PROJECT_DIR/.git/hooks/post-commit"
  echo "post-commit подключён симлинком"
else
  echo "репозитория ещё нет — после git init повторить раскладку (подключит pre-commit)"
fi

# Раскладка КОПИРУЕТ и никогда не убирает: файл, переименованный в проекте,
# возвращается из пакета вторым экземпляром. 11.09.2026 так вернулись пять
# кириллических имён кода наутро после выката задачи об их переводе — и рядом
# с `гейты/loop-check.py` встал старый `гейты/проверка-петли.py`, который
# pre-commit запускает тем же `гейты/*.py`. Раскладка обязана сказать об этом
# сама: гейт имён судит список коммита и такой возврат не видит.
vernuvshiesya=$(find "$PROJECT_DIR/harness" "$PROJECT_DIR/scripts" "$PROJECT_DIR/UNIFIED" \
  -type f \( -name '*.py' -o -name '*.sh' -o -name '*.ts' -o -name '*.sql' \) 2>/dev/null \
  | grep -P '[\x{0400}-\x{04FF}][^/]*\.(py|sh|ts|sql)$' || true)
if [[ -n "$vernuvshiesya" ]]; then
  echo
  echo "ВНИМАНИЕ: в проекте файлы кода с кириллическими именами:"
  echo "$vernuvshiesya" | sed 's/^/    /'
  echo "Это остатки в ПАКЕТЕ: раскладка их вернула. Убрать надо в пакете,"
  echo "иначе следующая раскладка положит их снова (CLAUDE.md, имена латиницей)."
fi

# Скилы СВЯЗЫВАЮТСЯ С ОБОЛОЧКОЙ: она читает только <проект>/.claude/skills, а
# раскладка кладёт их в harness/skills. Связь держали симлинки, поставленные
# руками в первый день, — и на чистой установке агент оставался БЕЗ СКИЛОВ,
# хотя каталог harness/skills выглядел полным (улика 12.09.2026). Связывает сам
# генератор; здесь он же и пересобирает скилы под доставленные возможности.
if ! python3 "$PROJECT_DIR/harness/BUILD-SKILLS.py"; then
  echo
  echo "ОТКАЗ: скилы не пересобраны и НЕ СВЯЗАНЫ с оболочкой."
  echo "Агент их не увидит: оболочка читает $PROJECT_DIR/.claude/skills."
  echo "Починка: python3 $PROJECT_DIR/harness/BUILD-SKILLS.py — причина выше."
  exit 1
fi

# Производные документы (устройство, список живых проверок) собираются из
# реестра, и голая раскладка без пересборки оставляет их от прежней версии:
# гейт реестра краснеет побайтно. Зовём ту же пересборку, что и обновление.
# Дверь самотеста HARNESS_LAYOUT_DERIVED=0 снимает пересборку и сверку служб: они — больше половины
# времени раскладки, а большинство случаев судит укладку. Вне самотеста не действует.
derived=1
[[ "${HARNESS_SELFTEST:-0}" != 1 || "${HARNESS_LAYOUT_DERIVED:-1}" != 0 ]] || derived=0
(( ! derived )) || python3 "$PROJECT_DIR/scripts/update.py" --пересобрать-производные \
  || echo "ВНИМАНИЕ: производные документы не пересобраны — python3 $PROJECT_DIR/scripts/update.py --пересобрать-производные"

# Служба, чей код раскладка только что обновила, работает на старом: гейт
# внешних вызовов краснеет, и с ним — каждый коммит. Кого перезапускать,
# решает тот же гейт (второго счёта свежести не заводим); право на рестарт —
# строка sudoers из USTANOVIT.sh. Нет права — называем команду вслух.
# Свою службу раскладка не трогает: systemd гасит всю её cgroup (KillMode=control-group),
# и перезапуск диспетчера убивал бы раскладку вместе с обновлением, запущенным из канала.
own_cgroup=$(sed 's|$|/|' /proc/self/cgroup 2>/dev/null || true)
while read -r unit; do
  if [[ "$own_cgroup" == *"/$unit/"* ]]; then
    echo "ВНИМАНИЕ: $unit работает на старом коде, раскладка запущена из неё и сама её не перезапускает — это сделает обновлятор последним шагом; при ручной раскладке выполните: sudo systemctl restart $unit"
  # Право — первым: отказ самой команде sudo шлёт тревогой хозяину машины.
  elif sudo -n -l systemctl restart "$unit" >/dev/null 2>&1 && sudo -n systemctl restart "$unit" 2>/dev/null; then
    echo "перезапущена служба на старом коде: $unit"
  else
    echo "ВНИМАНИЕ: $unit работает на старом коде, прав на рестарт нет — выполните: sudo systemctl restart $unit"
  fi
done < <((( ! derived )) || python3 "$PROJECT_DIR/scripts/check-external-callers.py" --службы 2>/dev/null \
  | sed -n 's/.*Перезапустить: sudo systemctl restart \([^ ]*\).*/\1/p' | sort -u)

# Меню бота живёт на стороне Telegram и ставится по данным (bot-commands.yaml).
# Его не ставил никто: 13.10.2026 владелец первой установки написал «я в чате с ботом не
# вижу меню». Раскладка сверяет и ставит — и при установке, и после обновления,
# привёзшего новую кнопку. Нет канала — сказано вслух, раскладка не падает.
if [[ "${HARNESS_SELFTEST:-0}" != 1 ]] && ! python3 "$PROJECT_DIR/scripts/bot-commands.py" --проверить >/dev/null 2>&1; then
  python3 "$PROJECT_DIR/scripts/bot-commands.py" --поставить \
    || echo "ВНИМАНИЕ: меню бота не поставлено — python3 $PROJECT_DIR/scripts/bot-commands.py --поставить"
fi
}
