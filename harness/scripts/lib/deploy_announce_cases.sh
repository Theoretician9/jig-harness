#!/usr/bin/env bash
# shellcheck shell=bash
# Часть scripts/test_deploy_product.sh — случай «объявление»: весть группе тестеров после зелёного выката.
# Стенд, conf, bump, svezhee_da, run_deploy, has и itog даёт проба. Дверь канала и модель подставные.

ANN_CHAT="-100777"
ANN_CONF="STACK_BUILD_CMD=\"true\"
STACK_BUILD_NOCACHE_CMD=\"true\"
STACK_HEALTH_CMD=\"true\"
DEPLOY_ANNOUNCE_RETRY_SEC=\"0\"
DEVMAP_AUDIT_DAYS=0
CONFIRM_RETRY_SEC=-1"

announce_stand() {
    cp "$HERE/deploy-announce.py" "$SCRIPTS_COPY/" 2>/dev/null || true
    # Коды двери — по строке на вызов; строки кончились — доставлено.
    cat > "$SCRIPTS_COPY/tg_send.sh" <<SH
#!/usr/bin/env bash
printf 'чат=%s сессия=%s %s\n---\n' "\$TG_CHAT_ID" "\${CLAUDE_CODE_SESSION_ID:-нет}" "\$*" >> "$STAND/sent"
code=\$(head -1 "$STAND/door-codes" 2>/dev/null); sed -i 1d "$STAND/door-codes" 2>/dev/null
[ "\${code:-0}" != 28 ] || { echo '{"script": "tg_send", "api": "curl: (28) Operation timed out"}' >> "$STAND/zhurnal/tg_failures.log"; code=1; }
exit "\${code:-0}"
SH
    cat > "$SCRIPTS_COPY/ask-the-model.py" <<PY
import pathlib, sys
stand = pathlib.Path("$STAND")
(stand / "question").write_text(pathlib.Path(sys.argv[sys.argv.index("--вопрос-файл") + 1]).read_text("utf-8"), "utf-8")
answer = stand / "answer"
if not answer.is_file():
    sys.exit("модель недоступна")
print(answer.read_text("utf-8"))
PY
    cat > "$HARNESS/dev-map.yaml" <<'YAML'
tasks:
  - {id: pr.axes, title: "Подписи осей на графике", summary: "Сказано: «сделай уже нормальные подписи осей»", status: test, глубина: {характер: разработка}}
  - {id: pr.crash, title: "Отчёт открывается без ошибки", summary: "Починен отчёт", status: done, глубина: {характер: починка}}
  - {id: pr.inner, title: "Рефакторинг очереди", summary: "внутреннее", status: test, глубина: {характер: разработка}}
  - {id: pr.half, title: "Общий доступ к папкам", summary: "половина", status: wip, глубина: {характер: разработка}}
YAML
}

ship_again() {
    conf "$ANN_CONF
${1:-}"
    : > "$STAND/sent"
    svezhee_da
    sleep 1
    CLAUDE_CODE_SESSION_ID=proba-smena run_deploy
}
ship() {  # $1 — карточки метки Dev-Map, $2 — добавочные ключи; код — в RC
    date +%N >> "$PRODUCT/app.txt"
    git -C "$PRODUCT" add app.txt
    git -C "$PRODUCT" -c user.email="proba@stend" -c user.name="проба" commit -qm "правка кода${1:+

Dev-Map: $1}"
    ship_again "${2:-}"
}
sends() { grep -c '^чат=' "$STAND/sent" || true; }
sent() { cat "$STAND/sent"; }

announce_cases() {
    local on="DEPLOY_ANNOUNCE_CHAT=\"$ANN_CHAT\"" first
    announce_stand
    rm -f "$STAND/answer" "$STAND/door-codes"

    echo "── О1. адресат пуст — шаг выключен и молчит ──"
    ship "pr.axes"
    itog "0 0 нет" "$RC $(sends) $(has "$VYVOD" "объявлени")" "О1 выкат зелёный, отправок нет, слов о шаге нет"

    echo "── О2. фраза модели уходит в чат группы один раз ──"
    printf '%s' '{"пункты": ["У графика подписаны обе оси", "Сделали «сделай уже нормальные подписи осей»", "Прошёл рефакторинг очереди"]}' > "$STAND/answer"
    ship "pr.axes, pr.half" "$on"
    itog "0 1" "$RC $(sends)" "О2 выкат зелёный, сообщение одно"
    itog "да да" "$(has "$(sent)" "чат=$ANN_CHAT сессия=нет") $(has "$(sent)" "--вид объявление")" "О2 адресат — группа, звонок не от смены"
    itog "да" "$(has "$(sent)" "— У графика подписаны обе оси")" "О2 фраза модели в тексте"
    itog "нет нет" "$(has "$(sent)" "сделай уже") $(has "$(sent)" "ефакторинг")" "О2 цитата владельца и служебное слово отброшены"
    itog "нет" "$(has "$(cat "$STAND/question")" "Общий доступ")" "О2 незаконченная карточка модели не названа"

    echo "── О10. БОЛЬНОЙ СЛУЧАЙ: слова владельца без «ёлочек», ключ, адрес и имя из кода людям не уходят ──"
    cat > "$STAND/answer" <<'JSON'
{"пункты": ["Готово: \"сделай уже нормальные подписи осей\"", "Мы сделали: сделай  уже нормальные подписи осей",
 "Обновлён ключ @KEY@", "Вход через localhost:3000 починен",
 "Исправлена load_report", "График рисуется быстрее"]}
JSON
    # Ключ складывается здесь: целым в тексте пробы его принял бы сторож секретов.
    sed -i "s/@KEY@/1234567890:AAHdqTcvCH1vGWJ""xfSeofSAs0K5PALDsaw1/" "$STAND/answer"
    ship "pr.axes" "$on"
    itog "0 1 да" "$RC $(sends) $(has "$(sent)" "— График рисуется быстрее")" "О10 годная фраза ушла"
    itog "нет нет" "$(has "$(sent)" "сделай уже") $(has "$(sent)" "сделай  уже")" "О10 слова владельца отброшены в любых кавычках и без них"
    itog "нет нет нет" "$(has "$(sent)" "1234567890") $(has "$(sent)" "localhost") $(has "$(sent)" "load_report")" "О10 ключ, адрес и имя из кода отброшены"

    echo "── О3. БОЛЬНОЙ СЛУЧАЙ: повтор живого sha второго сообщения не даёт ──"
    ship_again "$on"
    itog "0 0" "$RC $(sends)" "О3 повтор выката молчит"
    # Последним живым записан прошлый коммит: выкат идёт заново, а заявка на sha уже есть.
    first=$(git -C "$PRODUCT" rev-parse HEAD~1 | cut -c1-12)
    # Подоболочка: дверь записи не должна остаться в окружении пробы.
    ( . "$HERE/lib/events.sh"
      HARNESS_TASK=- HARNESS_LOG_DIR="$STAND/zhurnal" harness_event deploy-results scripts/deploy.sh \
          deploy.result ok "тег=deploy-old" "sha=$first" "итог=выкачено" )
    itog "да" "$(has "$(tail -n 1 "$STAND/zhurnal/deploy-results.jsonl")" "$first")" "О3 прошлый выкат записан последним"
    ship_again "$on"
    itog "0 0 да" "$RC $(sends) $(has "$VYVOD" "уже объявлен")" "О3 второй выкат того же sha не объявлен повторно"

    echo "── О4. модель молчит — названия карточек ──"
    rm -f "$STAND/answer"
    ship "pr.axes, pr.crash, pr.inner" "$on"
    itog "0 1" "$RC $(sends)" "О4 сообщение одно"
    itog "да да нет" "$(has "$(sent)" "Подписи осей на графике") $(has "$(sent)" "Отчёт открывается без ошибки") $(has "$(sent)" "ефакторинг")" \
         "О4 названия вместо фраз, служебное не названо"

    echo "── О5. для людей ничего — молчание ──"
    ship "" "$on"
    itog "0 0" "$RC $(sends)" "О5 коммит без карточки — сообщения нет"
    ship "pr.half" "$on"
    itog "0 0" "$RC $(sends)" "О5 карточка не закончена — сообщения нет"
    printf '{"пункты": []}' > "$STAND/answer"
    ship "pr.axes" "$on"
    itog "0 0" "$RC $(sends)" "О5 модель: для людей ничего — сообщения нет"

    echo "── О6. БОЛЬНОЙ СЛУЧАЙ: сбой отправки — один повтор, выкат зелёный, сбой виден ──"
    rm -f "$STAND/answer"
    printf '1\n' > "$STAND/door-codes"
    ship "pr.axes" "$on"
    itog "0 2" "$RC $(sends)" "О6 первый отказ досылается одним повтором"
    printf '1\n1\n1\n' > "$STAND/door-codes"
    ship "pr.axes" "$on"
    itog "0 2 да" "$RC $(sends) $(has "$VYVOD" "объявление не ушло")" "О6 два отказа — выкат зелёный, сбой назван, третьей попытки нет"
    itog "error" "$(tail -1 "$STAND/zhurnal/deploy-announce.jsonl" 2>/dev/null | jq -r .outcome)" "О6 сбой записан в журнал"
    rm -f "$STAND/door-codes"

    echo "── О7. БОЛЬНОЙ СЛУЧАЙ: откат и красный смоук не объявляются ──"
    ship "pr.axes" "$on
STACK_SMOKE_CMD=\"false\""
    itog "0 0 да" "$RC $(sends) $(has "$VYVOD" "объявления группе нет")" "О7 смоук красный — сообщения нет, причина названа"
    ship "pr.axes" "$on
STACK_HEALTH_CMD=\"false\""
    itog "1 0" "$RC $(sends)" "О7 живость красная — сообщения нет"

    echo "── О8. БОЛЬНОЙ СЛУЧАЙ: лимит (код 3) — объявление ждёт файлом и уходит один раз ──"
    local pending="$STAND/zhurnal/deploy-announce-pending.json"
    rm -f "$pending"
    printf '3\n3\n' > "$STAND/door-codes"
    ship "pr.axes" "$on"
    itog "0 2 да" "$RC $(sends) $([ -s "$pending" ] && echo да || echo нет)" "О8 дверь придержала — объявление отложено файлом"
    ship_again "$on"
    itog "0 1 да нет" "$RC $(sends) $(has "$(sent)" "Подписи осей") $([ -e "$pending" ] && echo да || echo нет)" "О8 следующий заход того же выката досылает и снимает файл"
    ship_again "$on"
    itog "0 0" "$RC $(sends)" "О8 третий заход молчит"
    printf '3\n3\n' > "$STAND/door-codes"
    ship "pr.axes" "$on"
    ship "pr.crash" "$on"
    itog "0 1 да да" "$RC $(sends) $(has "$(sent)" "Подписи осей") $(has "$(sent)" "Отчёт открывается")" "О8 отложенное ушло одним сообщением со следующим выкатом"

    echo "── О9. БОЛЬНОЙ СЛУЧАЙ: ответа Telegram нет, сообщение могло уйти — ни повтора, ни досыла ──"
    printf '28\n' > "$STAND/door-codes"
    ship "pr.axes" "$on"
    itog "0 1 нет" "$RC $(sends) $([ -e "$pending" ] && echo да || echo нет)" "О9 отправка одна, файла нет"
}
