#!/usr/bin/env bash
# Пробы сборщика рубежа `scripts/nginx-panel.sh`.
#
# Каждая проба строит СВОЙ стенд в mktemp: дерево nginx, свой паспорт, свой
# юнит и подставные nginx/sudo/systemctl в PATH стенда. Боевые /etc/nginx и
# /etc/harness не читаются и не пишутся ни одной пробой — иначе проба играет
# на боевом (запись памяти «проба-играет-на-боевом»).
#
# Ожидание «код не ноль» здесь недостаточно: 127 «команды нет» зеленит такую
# пробу впустую. Каждый красный путь требует ПРИЧИНУ — слово из собственного
# сообщения сборщика.
#
# Имена переменных ЛАТИНИЦЕЙ: bash кириллические не берёт и печатает в ошибку
# само значение.
set -uo pipefail

ZDES="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SBORSHCHIK="$ZDES/nginx-panel.sh"
# Дверь пробы: шаблон рубежа. Мутации судятся на КОПИИ шаблона, живой
# файл не трогается.
SHABLON="${NGINX_PANEL_TEMPLATE:-$ZDES/../harness/panel/nginx-panel.conf.in}"
HOST_STENDA="panel.stend.example"
PORT_STENDA=8787

ok=1
putej=0
proba() {  # $1 = имя, $2 = ждём, $3 = вышло
    putej=$((putej + 1))
    if [ "$2" = "$3" ]; then printf '  ок    %s\n' "$1"
    else printf '  ПЛОХО %s: ждали «%s», вышло «%s»\n' "$1" "$2" "$3"; ok=0; fi
}

stend() {  # $1 = каталог, $2 = PANEL_URL, $3 = порт юнита; печатает пути
    local T="$1" url="$2" port="$3"
    mkdir -p "$T/nginx/sites-available" "$T/nginx/sites-enabled" "$T/bin" "$T/proekt/harness/panel"
    cp "$SHABLON" "$T/proekt/harness/panel/nginx-panel.conf.in"
    printf 'PROJECT_DIR="%s/proekt"\n' "$T" > "$T/install.conf"
    printf 'PANEL_URL="%s"\n' "$url" > "$T/harness.conf"
    # В ФАЙЛЕ юнита нарочно другой порт: работает УСТАНОВЛЕННЫЙ юнит, и проба
    # обязана доказать приоритет systemd, а не совпадение двух источников.
    printf '[Service]\nExecStart=/usr/bin/python3 %s/proekt/harness/panel/server.py --порт 7777\n' \
        "$T" > "$T/unit.service"
    # Подставной nginx: краснеет, только если включён НАШ конфиг (так стенд
    # моделирует «конфиг был зелёным до нас» и «покраснел из-за нас»).
    # Подставной nginx: краснеет, только если включён НАШ конфиг (так стенд
    # моделирует «было зелено до нас»), и печатает эффективную конфигурацию по
    # -T — её судит гейт, которого зовёт сборщик.
    cat > "$T/bin/nginx" <<NGINX
#!/usr/bin/env bash
if [ -e "$T/nginx/sites-enabled/harness-panel" ] && [ -e "$T/krasnet" ]; then
    echo "nginx: [emerg] test failed" >&2; exit 1
fi
if [ "\${1:-}" = "-T" ]; then
    for f in "$T"/nginx/sites-enabled/*; do
        [ -e "\$f" ] || continue
        echo "# configuration file \$f:"
        cat "\$f"
        echo
    done
fi
exit 0
NGINX
    # Подставной sudo: боевой машины не касается, install/ln/rm делает сам.
    cat > "$T/bin/sudo" <<'SUDO'
#!/usr/bin/env bash
[ "${1:-}" = "-n" ] && shift
[ "${1:-}" = "true" ] && exit 0
exec "$@"
SUDO
    # Подставной systemctl: источник порта — УСТАНОВЛЕННЫЙ юнит.
    cat > "$T/bin/systemctl" <<SYSCTL
#!/usr/bin/env bash
if [ "\${1:-}" = "show" ]; then
    echo "ExecStart={ path=/usr/bin/python3 ; argv[]=/usr/bin/python3 server.py --порт $port ; }"
    exit 0
fi
exit 0
SYSCTL
    chmod +x "$T/bin/nginx" "$T/bin/sudo" "$T/bin/systemctl"
    # Сертификат стенда: каталог, а не переключатель «пропустить проверку».
    mkdir -p "$T/letsencrypt/$HOST_STENDA"
}

zvat() {  # $1 = каталог стенда, дальше — аргументы сборщика; печатает вывод
    local T="$1"; shift
    PATH="$T/bin:/usr/bin:/bin" \
    HARNESS_INSTALL_CONF="$T/install.conf" HARNESS_CONF="$T/harness.conf" \
    NGINX_DIR="$T/nginx" NGINX_BIN="$T/bin/nginx" PANEL_UNIT="$T/unit.service" \
    LETSENCRYPT_DIR="$T/letsencrypt" \
        bash "$SBORSHCHIK" "$@" 2>&1
}

# ── 1. PANEL_URL пуст — отказ словом, ничего не тронуто ────────────────────
T=$(mktemp -d); stend "$T" "" "$PORT_STENDA"
VYVOD=$(zvat "$T"); RC=$?
proba "PANEL_URL пуст — rc" "1" "$RC"
proba "PANEL_URL пуст — причина словом" "да" \
      "$(grep -q 'PANEL_URL пуст' <<< "$VYVOD" && echo да || echo нет)"
proba "PANEL_URL пуст — в sites-available ничего не создано" "0" \
      "$(find "$T/nginx/sites-available" -type f | wc -l)"
rm -rf "$T"

# ── 2. PANEL_URL не https: cookie пропуска идёт с Secure ───────────────────
T=$(mktemp -d); stend "$T" "http://$HOST_STENDA" "$PORT_STENDA"
VYVOD=$(zvat "$T"); RC=$?
proba "PANEL_URL не https — rc" "1" "$RC"
proba "PANEL_URL не https — причина словом" "да" \
      "$(grep -q 'не на https' <<< "$VYVOD" && echo да || echo нет)"
rm -rf "$T"

# ── 3. Сборка: плейсхолдеров не осталось, хост и порт подставлены ──────────
T=$(mktemp -d); stend "$T" "https://$HOST_STENDA" "$PORT_STENDA"
VYVOD=$(zvat "$T" --показать)
proba "плейсхолдеров в выводе не осталось" "0" \
      "$(printf '%s' "$VYVOD" | grep -c '@PANEL_' || true)"
proba "хост подставлен" "да" \
      "$(grep -q "server_name $HOST_STENDA;" <<< "$VYVOD" && echo да || echo нет)"
proba "порт подставлен" "да" \
      "$(grep -q "proxy_pass http://127.0.0.1:$PORT_STENDA;" <<< "$VYVOD" && echo да || echo нет)"
rm -rf "$T"

# ── 4. Порт берётся из УСТАНОВЛЕННОГО юнита, а не из шаблона ───────────────
# Работает то, что стоит: юнит могли поставить раньше или править руками.
T=$(mktemp -d); stend "$T" "https://$HOST_STENDA" 9191
VYVOD=$(zvat "$T" --показать)
proba "порт взят из установленного юнита (9191)" "да" \
      "$(grep -q 'proxy_pass http://127.0.0.1:9191;' <<< "$VYVOD" && echo да || echo нет)"
rm -rf "$T"

# ── 5. Существующий конфиг НЕ переписывается (улика: certbot дописал TLS) ──
T=$(mktemp -d); stend "$T" "https://$HOST_STENDA" "$PORT_STENDA"
ZHIVOJ="$T/nginx/sites-available/harness-panel"
# Заглушка — отдельным файлом, как на живой машине (000-default-ssl).
printf 'server {\n    listen 443 ssl default_server;\n    server_name _;\n    return 444;\n}\n' \
    > "$T/nginx/sites-available/000-default-ssl"
ln -sfn "$T/nginx/sites-available/000-default-ssl" "$T/nginx/sites-enabled/000-default-ssl"
cat > "$ZHIVOJ" <<ZHIV
server {
    listen 443 ssl;   # managed by Certbot
    server_name $HOST_STENDA;
    location /vnutr/ { return 404; }
    location / {
        proxy_pass http://127.0.0.1:$PORT_STENDA;
        proxy_set_header X-Real-IP \$remote_addr;
    }
}
ZHIV
ln -sfn "$ZHIVOJ" "$T/nginx/sites-enabled/harness-panel"
SUMMA_DO=$(md5sum "$ZHIVOJ" | cut -d' ' -f1)
VYVOD=$(zvat "$T"); RC=$?
SUMMA_POSLE=$(md5sum "$ZHIVOJ" | cut -d' ' -f1)
proba "живой конфиг с опорами — rc 0" "0" "$RC"
proba "живой конфиг НЕ переписан (md5 совпал)" "$SUMMA_DO" "$SUMMA_POSLE"
proba "сказано, что не переписываю" "да" \
      "$(grep -q 'не переписываю' <<< "$VYVOD" && echo да || echo нет)"
rm -rf "$T"

# ── 5б. Порт из файла юнита — запасной источник, когда systemd молчит ─────
T=$(mktemp -d); stend "$T" "https://$HOST_STENDA" "$PORT_STENDA"
# Молчащий systemctl, а НЕ удалённый: удаление открыло бы путь к боевому
# /usr/bin/systemctl, и проба взяла бы порт живой панели этой машины.
printf '#!/usr/bin/env bash\nexit 0\n' > "$T/bin/systemctl"; chmod +x "$T/bin/systemctl"
VYVOD=$(zvat "$T" --показать)
proba "systemd молчит — порт берётся из файла юнита (7777)" "да" \
      "$(grep -q 'proxy_pass http://127.0.0.1:7777;' <<< "$VYVOD" && echo да || echo нет)"
rm -rf "$T"

# ── 6. Живой конфиг без опоры: расхождение названо, файл цел ───────────────
T=$(mktemp -d); stend "$T" "https://$HOST_STENDA" "$PORT_STENDA"
ZHIVOJ="$T/nginx/sites-available/harness-panel"
cat > "$ZHIVOJ" <<ZHIV
server {
    listen 443 ssl;
    server_name $HOST_STENDA;
    location / {
        proxy_pass http://127.0.0.1:$PORT_STENDA;
        proxy_set_header X-Real-IP \$remote_addr;
    }
}
ZHIV
ln -sfn "$ZHIVOJ" "$T/nginx/sites-enabled/harness-panel"
SUMMA_DO=$(md5sum "$ZHIVOJ" | cut -d' ' -f1)
VYVOD=$(zvat "$T"); RC=$?
SUMMA_POSLE=$(md5sum "$ZHIVOJ" | cut -d' ' -f1)
proba "БОЛЬНОЙ: живой конфиг без /vnutr/ и заглушки — rc" "1" "$RC"
proba "БОЛЬНОЙ: названа недостающая опора" "да" \
      "$(grep -q '/vnutr/' <<< "$VYVOD" && echo да || echo нет)"
proba "БОЛЬНОЙ: файл всё равно не тронут" "$SUMMA_DO" "$SUMMA_POSLE"
rm -rf "$T"

# ── 7. nginx -t покраснел ИЗ-ЗА НАС: симлинк снят, отказ словом ────────────
T=$(mktemp -d); stend "$T" "https://$HOST_STENDA" "$PORT_STENDA"
touch "$T/krasnet"
VYVOD=$(zvat "$T"); RC=$?
proba "БОЛЬНОЙ: nginx -t красный из-за нас — rc" "1" "$RC"
proba "БОЛЬНОЙ: симлинк снят" "0" \
      "$(find "$T/nginx/sites-enabled" -maxdepth 1 -name harness-panel | wc -l)"
proba "БОЛЬНОЙ: причина словом" "да" \
      "$(grep -q 'НЕ включён' <<< "$VYVOD" && echo да || echo нет)"
rm -rf "$T"

# ── 8. Бинаря nginx нет: отказ ДРУГИМИ словами, чем «конфиг плох» ──────────
T=$(mktemp -d); stend "$T" "https://$HOST_STENDA" "$PORT_STENDA"
rm -f "$T/bin/nginx"
VYVOD=$(zvat "$T"); RC=$?
proba "бинаря нет — сказано «не найден», а не «конфиг плох»" "да" \
      "$(grep -q 'nginx не найден' <<< "$VYVOD" && echo да || echo нет)"
proba "бинаря нет — про красный конфиг не сказано" "нет" \
      "$(grep -q 'покраснел' <<< "$VYVOD" && echo да || echo нет)"
rm -rf "$T"

# ── 9. Здоровый путь: конфига не было — собран и включён ───────────────────
T=$(mktemp -d); stend "$T" "https://$HOST_STENDA" "$PORT_STENDA"
VYVOD=$(zvat "$T"); RC=$?
proba "конфига не было — rc 0" "0" "$RC"
proba "конфиг создан" "1" "$(find "$T/nginx/sites-available" -name harness-panel | wc -l)"
proba "симлинк включён" "1" "$(find "$T/nginx/sites-enabled" -name harness-panel | wc -l)"
proba "в собранном есть заглушка default_server" "да" \
      "$(grep -q 'default_server' "$T/nginx/sites-available/harness-panel" && echo да || echo нет)"
rm -rf "$T"


# ── 10. Каждая опора sverit — своим больным стендом ───────────────────────
# Ревью кода 13.09.2026 (F-12): из шести проверок sverit пробой держалась
# ОДНА, остальные можно было удалить при зелёном самотесте.
zhivoj_konfig() {  # $1 = каталог, $2..$n = что ИСКЛЮЧИТЬ (по слову)
    local T="$1"; shift
    local bez="$*"
    {
        case "$bez" in *zaglushka*) : ;; *)
            printf 'server {\n    listen 443 ssl default_server;\n    server_name _;\n    return 444;\n}\n' ;;
        esac
        printf 'server {\n'
        case "$bez" in *listen443*) printf '    listen 80;\n' ;; *) printf '    listen 443 ssl;\n' ;; esac
        case "$bez" in *imya*) printf '    server_name chuzhoj.example;\n' ;;
                           *) printf '    server_name %s;\n' "$HOST_STENDA" ;; esac
        case "$bez" in *vnutr*) : ;; *) printf '    location /vnutr/ { return 404; }\n' ;; esac
        printf '    location / {\n'
        case "$bez" in *port*) printf '        proxy_pass http://127.0.0.1:9999;\n' ;;
                            *) printf '        proxy_pass http://127.0.0.1:%s;\n' "$PORT_STENDA" ;; esac
        case "$bez" in *realip*) : ;; *) printf '        proxy_set_header X-Real-IP $remote_addr;\n' ;; esac
        printf '    }\n}\n'
    } > "$T/nginx/sites-available/harness-panel"
    # Симлинк обязателен: заглушку сборщик ищет во ВКЛЮЧЁННЫХ конфигах, а не
    # в доступных — выключенный файл рубежом не является.
    ln -sfn "$T/nginx/sites-available/harness-panel" "$T/nginx/sites-enabled/harness-panel"
}

for sluchaj in zaglushka listen443 imya vnutr port realip; do
    T=$(mktemp -d); stend "$T" "https://$HOST_STENDA" "$PORT_STENDA"
    zhivoj_konfig "$T" "$sluchaj"
    VYVOD=$(zvat "$T"); RC=$?
    proba "БОЛЬНОЙ sverit: пропала опора «$sluchaj» — rc" "1" "$RC"
    proba "БОЛЬНОЙ sverit: «$sluchaj» названа в выводе" "да" \
          "$(grep -q '✗' <<< "$VYVOD" && echo да || echo нет)"
    rm -rf "$T"
done

# Здоровый конфиг того же вида обязан пройти: иначе шесть проб выше зеленели
# бы от любой поломки сверки.
T=$(mktemp -d); stend "$T" "https://$HOST_STENDA" "$PORT_STENDA"
zhivoj_konfig "$T" "nichego"
VYVOD=$(zvat "$T"); RC=$?
proba "здоровый конфиг того же вида — rc 0" "0" "$RC"
rm -rf "$T"

# ── 11. «--переписать»: копия снята, файл заменён ──────────────────────────
T=$(mktemp -d); stend "$T" "https://$HOST_STENDA" "$PORT_STENDA"
printf 'server { listen 443 ssl; server_name staryj.example; }\n' \
    > "$T/nginx/sites-available/harness-panel"
VYVOD=$(zvat "$T" --переписать); RC=$?
proba "--переписать: rc 0" "0" "$RC"
proba "--переписать: копия прежнего снята" "1" \
      "$(find "$T/nginx/sites-available" -name 'harness-panel.*.bak' | wc -l)"
proba "--переписать: файл заменён собранным" "да" \
      "$(grep -q "server_name $HOST_STENDA;" "$T/nginx/sites-available/harness-panel" && echo да || echo нет)"
rm -rf "$T"

# ── 12. Неизвестный ключ не проваливается в запись ────────────────────────
T=$(mktemp -d); stend "$T" "https://$HOST_STENDA" "$PORT_STENDA"
VYVOD=$(zvat "$T" --pokazat); RC=$?
proba "БОЛЬНОЙ: неизвестный ключ — отказ" "1" "$RC"
proba "БОЛЬНОЙ: ключ назван в отказе" "да" \
      "$(grep -q 'неизвестный ключ' <<< "$VYVOD" && echo да || echo нет)"
proba "БОЛЬНОЙ: при неизвестном ключе ничего не создано" "0" \
      "$(find "$T/nginx/sites-available" -type f | wc -l)"
rm -rf "$T"

# ── 13. Нет сертификата — отказ с командой, а не «nginx -t покраснел» ─────
T=$(mktemp -d); stend "$T" "https://$HOST_STENDA" "$PORT_STENDA"
rm -rf "$T/letsencrypt/$HOST_STENDA"
VYVOD=$(zvat "$T"); RC=$?
proba "БОЛЬНОЙ: сертификата нет — rc" "1" "$RC"
proba "БОЛЬНОЙ: напечатана команда certbot" "да" \
      "$(grep -q 'certbot certonly' <<< "$VYVOD" && echo да || echo нет)"
proba "БОЛЬНОЙ: без сертификата ничего не создано" "0" \
      "$(find "$T/nginx/sites-available" -type f | wc -l)"
rm -rf "$T"

# ── 14. В sites-enabled лежит ФАЙЛ, а не ссылка (И-1) ─────────────────────
# Ревью кода 13.09.2026, F-01: ln -sfn затирал бы чужой рабочий конфиг без
# копии, а откат по красному nginx -t оставлял каталог пустым.
T=$(mktemp -d); stend "$T" "https://$HOST_STENDA" "$PORT_STENDA"
printf 'server { listen 443 ssl; server_name %s; }\n' "$HOST_STENDA" \
    > "$T/nginx/sites-enabled/harness-panel"
SUMMA_DO=$(md5sum "$T/nginx/sites-enabled/harness-panel" | cut -d' ' -f1)
VYVOD=$(zvat "$T"); RC=$?
proba "БОЛЬНОЙ: в sites-enabled файл, а не ссылка — отказ" "1" "$RC"
proba "БОЛЬНОЙ: чужой файл не затёрт" "$SUMMA_DO" \
      "$(md5sum "$T/nginx/sites-enabled/harness-panel" | cut -d' ' -f1)"
proba "БОЛЬНОЙ: копия чужого файла снята" "1" \
      "$(find "$T/nginx/sites-enabled" -name 'harness-panel.*.bak' | wc -l)"
rm -rf "$T"

# ── 15. Проверить конфиг нечем — не включаем вслепую ──────────────────────
T=$(mktemp -d); stend "$T" "https://$HOST_STENDA" "$PORT_STENDA"
rm -f "$T/bin/nginx"
VYVOD=$(zvat "$T"); RC=$?
proba "БОЛЬНОЙ: бинаря нет — симлинк НЕ поставлен" "0" \
      "$(find "$T/nginx/sites-enabled" -maxdepth 1 -name harness-panel | wc -l)"
# Слово «нечем» печатает и проверка конфига, поэтому проба требует ИМЕННО
# отказ сборщика: иначе она зеленела бы и при «ставим вслепую» (ревью F-08).
proba "БОЛЬНОЙ: бинаря нет — отказ «ничего не тронуто»" "да" \
      "$(grep -q 'ничего не тронуто' <<< "$VYVOD" && echo да || echo нет)"
rm -rf "$T"

# ── 16. PANEL_URL с портом — отказ словом, а не молчаливый разъезд ────────
T=$(mktemp -d); stend "$T" "https://$HOST_STENDA:8443" "$PORT_STENDA"
VYVOD=$(zvat "$T" --показать); RC=$?
proba "БОЛЬНОЙ: PANEL_URL с портом — отказ" "1" "$RC"
proba "БОЛЬНОЙ: порт назван в отказе" "да" \
      "$(grep -q 'с портом' <<< "$VYVOD" && echo да || echo нет)"
rm -rf "$T"

# ── 17. location /puls: обрамление Telegram Web без X-Frame-Options ──────
# Спека живой карты §6, К-6, ревью Н-3. add_header уровня server в location со
# своим add_header НЕ наследуется — поэтому /puls повторяет всё, кроме
# X-Frame-Options. Комментарии вырезаны до разбора: слово «X-Frame-Options»
# в пояснении не должно ни зеленить, ни краснить пробу.
T=$(mktemp -d); stend "$T" "https://$HOST_STENDA" "$PORT_STENDA"
VYVOD=$(zvat "$T" --показать | sed 's/#.*//')
blok() {  # $1 = точный путь location; печатает тело его блока
    printf '%s\n' "$VYVOD" | awk -v want="$1" '
        !inside && $1 == "location" && $2 == want && $3 == "{" { inside = 1; depth = 0 }
        inside { print; depth += gsub(/\{/, "{"); depth -= gsub(/\}/, "}"); if (depth == 0) exit }'
}
PULS=$(blok /puls)
KOREN=$(blok /)
# Строка подаётся here-string, а не трубой: grep -q выходит на первом
# совпадении, printf ловит SIGPIPE, и при pipefail «да» становится «нет».
est() {  # $1 = текст, $2 = шаблон grep -E; печатает да/нет
    grep -qE -- "$2" <<< "$1" && echo да || echo нет
}
proba "location /puls есть в собранном шаблоне, ровно один" "1" \
      "$(printf '%s\n' "$VYVOD" | grep -cE '^[[:space:]]*location /puls \{')"
proba "БОЛЬНОЙ: у /puls нет X-Frame-Options (Telegram Web открывает во фрейме)" "нет" \
      "$(est "$PULS" 'X-Frame-Options')"
proba "у /puls nosniff с always" "да" \
      "$(est "$PULS" 'add_header X-Content-Type-Options "nosniff" always;')"
proba "у /puls X-Robots-Tag с always" "да" \
      "$(est "$PULS" 'add_header X-Robots-Tag "noindex, nofollow" always;')"
proba "у /puls proxy_set_header X-Real-IP (адрес гостя для лимита)" "да" \
      "$(est "$PULS" 'proxy_set_header X-Real-IP \$remote_addr;')"
proba "у /puls proxy_pass на порт панели" "да" \
      "$(est "$PULS" "proxy_pass http://127.0.0.1:$PORT_STENDA;")"
for stroka in 'proxy_http_version 1\.1;' 'proxy_set_header Host \$host;' \
              'proxy_set_header X-Forwarded-For \$proxy_add_x_forwarded_for;' \
              'proxy_set_header X-Forwarded-Proto \$scheme;' 'proxy_read_timeout 60s;'; do
    proba "у /puls повторено: $stroka" "да" "$(est "$PULS" "$stroka")"
done
proba "у / X-Frame-Options \"DENY\" остался на уровне server" "да" \
      "$(est "$VYVOD" 'add_header X-Frame-Options "DENY" always;')"
# Свой add_header в location / отрезал бы наследование DENY для всей панели.
proba "у location / своего add_header нет — DENY наследуется" "нет" \
      "$(est "$KOREN" 'add_header')"
proba "location / на месте (блок разобран)" "да" "$(est "$KOREN" 'proxy_pass')"
rm -rf "$T"

# ── 18. Секрет коннектора /mcp/<секрет> не ложится в журналы nginx (И-3) ──
# Собранный конфиг работает в настоящем nginx на своих портах и со своими
# журналами; без nginx или openssl судится разбор собранного конфига.
T=$(mktemp -d); stend "$T" "https://$HOST_STENDA" "$PORT_STENDA"
VYVOD=$(zvat "$T" --показать | sed 's/#.*//')
if [ -x /usr/sbin/nginx ] && command -v openssl >/dev/null 2>&1; then
    CERT="$T/letsencrypt/$HOST_STENDA"
    openssl req -x509 -newkey rsa:2048 -nodes -days 1 -subj "/CN=$HOST_STENDA" \
        -keyout "$CERT/privkey.pem" -out "$CERT/fullchain.pem" 2>/dev/null
    read -r PORT_TLS PORT_HTTP PORT_BACK < <(python3 -c '
import socket
held = [socket.create_server(("127.0.0.1", 0)) for _ in range(3)]
print(*(s.getsockname()[1] for s in held))')
    printf '%s\n' "$VYVOD" | sed -e '/listen \[::\]/d' \
        -e "s|listen 443|listen 127.0.0.1:$PORT_TLS|" -e "s|listen 80;|listen 127.0.0.1:$PORT_HTTP;|" \
        -e "s|/etc/letsencrypt/live|$T/letsencrypt|" -e "s|/var/log/nginx/|$T/|" \
        -e "s|127.0.0.1:$PORT_STENDA|127.0.0.1:$PORT_BACK|" > "$T/panel.conf"
    cat > "$T/nginx.conf" <<NGINX
daemon off;
pid $T/nginx.pid;
error_log $T/error.log;
events {}
http {
    access_log $T/access.log;
    client_body_temp_path $T/tmp-body;
    proxy_temp_path $T/tmp-proxy;
    fastcgi_temp_path $T/tmp-fastcgi;
    uwsgi_temp_path $T/tmp-uwsgi;
    scgi_temp_path $T/tmp-scgi;
    include $T/panel.conf;
}
NGINX
    # Подставная панель возвращает заголовки, с которыми к ней пришли.
    cat > "$T/back.py" <<'BACK'
import http.server, sys
class Echo(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        body = str(self.headers).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)
    def log_message(self, *args):
        pass
http.server.HTTPServer(("127.0.0.1", int(sys.argv[1])), Echo).serve_forever()
BACK
    python3 "$T/back.py" "$PORT_BACK" & BACK_PID=$!
    /usr/sbin/nginx -p "$T" -e "$T/error.log" -c "$T/nginx.conf" 2>"$T/start.log" & NGINX_PID=$!
    sprosit() {  # $1 = путь, дальше — ключи curl
        local put="$1"; shift
        curl -sk --noproxy '*' --max-time 10 --resolve "$HOST_STENDA:$PORT_TLS:127.0.0.1" \
            "$@" "https://$HOST_STENDA:$PORT_TLS$put"
    }
    for _ in $(seq 50); do
        [ "$(sprosit /gotov -o /dev/null -w '%{http_code}')" = 200 ] && break
        sleep 0.1
    done
    OTVET=$(sprosit /mcp/vydumannyj-sekret -i | sed '/^Date:/d')
    proba "/mcp/ отвечает 200 от панели" "да" "$(est "$OTVET" '^HTTP/[0-9.]+ 200')"
    proba "/mcp/ отвечает теми же заголовками, что и обычный путь" \
          "$(sprosit /obychnyj -i | sed '/^Date:/d')" "$OTVET"
    proba "по http /mcp/ уводит на https" "301 https://$HOST_STENDA/mcp/vydumannyj-sekret" \
          "$(curl -s --noproxy '*' --max-time 10 -o /dev/null -w '%{http_code} %{redirect_url}' \
             -H "Host: $HOST_STENDA" "http://127.0.0.1:$PORT_HTTP/mcp/vydumannyj-sekret")"
    # Запрос без Host nginx отвергает до выбора location, и журнал берётся от
    # server; так же пишутся обрыв посреди заголовков и слишком длинный заголовок.
    kod() { curl -sk --noproxy '*' --max-time 10 -o /dev/null -w '%{http_code}' -H 'Host:' \
                 --resolve "$HOST_STENDA:$2:127.0.0.1" "$1://$HOST_STENDA:$2$3"; }
    proba "443 без Host — отказ до location" "400" "$(kod https "$PORT_TLS" /mcp/rannij-otkaz)"
    proba "80 без Host — отказ до location" "400" "$(kod http "$PORT_HTTP" /mcp/rannij-otkaz)"
    proba "http на порт 443 — отказ до location" "400" "$(kod http "$PORT_TLS" /mcp/rannij-otkaz)"
    proba "443 без Host, обычный путь" "400" "$(kod https "$PORT_TLS" /rannij-obychnyj)"
    # Чужое имя достаётся блоку по умолчанию; браузер шлёт адрес страницы в Referer.
    sprosit /mcp/chuzhoe-imya -o /dev/null -H 'Host: chuzhoe.example'
    sprosit /favicon.ico -o /dev/null -e "https://$HOST_STENDA/mcp/sekret-v-referer"
    # Панель лежит: nginx пишет строку запроса уже в журнал ошибок.
    kill "$BACK_PID"; wait "$BACK_PID" 2>/dev/null
    proba "панель лежит — /mcp/ отвечает 502" "502" \
          "$(sprosit /mcp/vydumannyj-sekret -o /dev/null -w '%{http_code}')"
    sprosit /obychnyj -o /dev/null
    # Журнал дописывается после ответа: читать его — когда nginx вышел.
    kill -QUIT "$NGINX_PID"; wait "$NGINX_PID" 2>/dev/null
    for zhurnal in access error; do
        proba "$zhurnal.log: обычный запрос записан" "да" \
              "$(grep -q '/obychnyj' "$T/$zhurnal.log" && echo да || echo нет)"
        proba "БОЛЬНОЙ: $zhurnal.log не содержит секрета из /mcp/" "0" \
              "$(grep -c 'vydumannyj-sekret' "$T/$zhurnal.log")"
    done
    proba "access.log: ранний отказ обычному пути записан" "да" \
          "$(grep -q '/rannij-obychnyj' "$T/access.log" && echo да || echo нет)"
    for metka in rannij-otkaz chuzhoe-imya sekret-v-referer; do
        proba "БОЛЬНОЙ: access.log не содержит секрета ($metka)" "0" "$(grep -c "$metka" "$T/access.log")"
    done
else
    echo "  nginx или openssl нет — судится разбор собранного конфига"
    MCP=$(blok /mcp/)
    proba "БОЛЬНОЙ: условие журнала судит путь и Referer" "1" \
          "$(grep -cF 'map "$request $http_referer" $harness_panel_log {' <<< "$VYVOD")"
    proba "БОЛЬНОЙ: условие журнала гасит /mcp" "1" "$(grep -cF '"~*/mcp" 0;' <<< "$VYVOD")"
    proba "БОЛЬНОЙ: журнал с условием — у каждого из трёх server" "3" "$(grep -c 'access_log .* if=$harness_panel_log;' <<< "$VYVOD")"
    proba "БОЛЬНОЙ: у /mcp/ журнал ошибок выключен" "да" "$(est "$MCP" 'error_log /dev/null')"
    proba "у /mcp/ proxy_pass на порт панели" "да" "$(est "$MCP" "proxy_pass http://127.0.0.1:$PORT_STENDA;")"
fi
rm -rf "$T"

if [ "$ok" = 1 ]; then
    echo "SELFTEST: зелёный ($putej путей; больные: конфиг не переписан, опора пропала, nginx -t красный)"
    exit 0
fi
echo "SELFTEST: КРАСНЫЙ (путей $putej)"
exit 1
