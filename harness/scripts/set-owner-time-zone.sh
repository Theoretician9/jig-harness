#!/usr/bin/env bash
# set-owner-time-zone — корневая дверь пояса владельца (установка одной ссылкой, срез С4б).
#
# Зовётся root через sudo NOPASSWD, довод даёт агент: любой довод, кроме имени зоны
# из /usr/share/zoneinfo, — запись root куда угодно. Поэтому дверь самодостаточна:
# PATH зашит, паспорт не подключается через source (иначе root исполнил бы то, что
# агент дописал в паспорт), код дерева проекта не зовётся. Довод судится ДО первой
# записи: отказ оставляет всё как было.
#
#   set-owner-time-zone <зона>      например Asia/Almaty
# Окружение: SET_OWNER_TZ_STAND_HOME — корень стенда пробы; под sudo его нет и корень «/».
set -euo pipefail
PATH=/usr/sbin:/usr/bin:/sbin:/bin
export PATH
export LC_ALL=C
umask 022

STAND="${SET_OWNER_TZ_STAND_HOME:-}"
ZONEINFO=/usr/share/zoneinfo
CONF="$STAND/etc/harness/install.conf"
TMP=""

refuse() { printf 'set-owner-time-zone: отказ: %s\n' "$*" >&2; exit 1; }
trap '[ -z "$TMP" ] || rm -f -- "$TMP"' EXIT

[ "$#" -eq 1 ] || refuse "нужен ровно один довод — имя зоны"
ZONE="$1"
ZONE_PATTERN='^[A-Za-z]+(/[A-Za-z0-9_+-]+){0,2}$'
[[ "$ZONE" =~ $ZONE_PATTERN ]] || refuse "имя зоны негодно"
[ -f "$ZONEINFO/$ZONE" ] || refuse "нет зоны $ZONE в $ZONEINFO"
[ -f "$CONF" ] && [ ! -L "$CONF" ] || refuse "нет паспорта $CONF"

# Копия паспорта рядом, затем правка во временный файл РЯДОМ и rename.
cp -p -- "$CONF" "$CONF.bak-$(date +%Y%m%d-%H%M%S)"
TMP="$(mktemp "$CONF.XXXXXX")"
sed -E \
    -e "s,^OWNER_TZ=(\"[^\"]*\"|[^[:space:]#]*),OWNER_TZ=\"$ZONE\"," \
    -e 's,^OWNER_TZ_CONFIRMED=("[^"]*"|[^[:space:]#]*),OWNER_TZ_CONFIRMED="1",' \
    -- "$CONF" > "$TMP"
grep -q '^OWNER_TZ=' "$TMP" || printf 'OWNER_TZ="%s"\n' "$ZONE" >> "$TMP"
grep -q '^OWNER_TZ_CONFIRMED=' "$TMP" || printf 'OWNER_TZ_CONFIRMED="1"\n' >> "$TMP"
chmod --reference="$CONF" -- "$TMP"
chown --reference="$CONF" -- "$TMP"
mv -T -- "$TMP" "$CONF"
TMP=""

# Системный пояс: на стенде ссылку и файл ставим сами, машину пробы не трогаем.
set_system_zone() {
    ln -s "$ZONEINFO/$ZONE" "$STAND/etc/localtime.new"
    mv -T -- "$STAND/etc/localtime.new" "$STAND/etc/localtime"
    printf '%s\n' "$ZONE" > "$STAND/etc/timezone"
}
if [ -n "$STAND" ]; then
    set_system_zone
else
    timedatectl set-timezone "$ZONE" 2>/dev/null || set_system_zone
    systemctl restart cron 2>/dev/null || systemctl restart crond
fi
