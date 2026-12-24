#!/usr/bin/env bash
# Собрать юнит панели из шаблона по паспорту установки и поставить его.
#
# Зачем. Путь проекта у каждой установки свой, а в юните он стоял вшитым:
# на чужой машине служба падала бы на старте с 200/CHDIR («не смог перейти в
# рабочий каталог»), и панель — единственное окно владельца в харнес — просто
# не поднималась бы. Тот же отказ случился у нас 12.09.2026, когда сменились
# права каталога проекта: причина была не в коде панели, а в том, что юнит
# ничего не знает о своей установке.
#
# Значения берутся СТРОГО из паспорта (konf_iz_fajla), а не из окружения:
# подставленная переменная собрала бы юнит для чужого дерева.
#
# Запуск:
#   bash harness/scripts/panel-unit.sh            # собрать и поставить
#   bash harness/scripts/panel-unit.sh --показать # напечатать, ничего не менять
#   bash harness/scripts/panel-unit.sh --selftest
set -euo pipefail

SAM="$(readlink -f "${BASH_SOURCE[0]}")"
ZDES="$(dirname "$SAM")"
# shellcheck source=/dev/null
source "$ZDES/lib/config.sh"

UNIT_NAME="harness-panel.service"
UNIT_DIR="${PANEL_UNIT_DIR:-/etc/systemd/system}"

sobrat_unit() {  # $1 = шаблон, $2 = путь проекта → печатает юнит
    local shablon="$1" proekt="$2"
    [ -f "$shablon" ] || { echo "нет шаблона юнита: $shablon" >&2; return 1; }
    [ -n "$proekt" ] || { echo "пуст PROJECT_DIR — юнит собирать не из чего" >&2; return 1; }
    sed "s|@PROJECT_DIR@|$proekt|g" "$shablon"
}

# ── самотест: подставной паспорт и шаблон, пять путей ───────────────────────
if [ "${1:-}" = "--selftest" ]; then
    T=$(mktemp -d); trap 'rm -rf "$T"' EXIT
    ok=1
    proba() { # $1 = имя, $2 = ждём, $3 = вышло
        if [ "$2" = "$3" ]; then printf '  ок    %s\n' "$1"
        else printf '  ПЛОХО %s: ждали «%s», вышло «%s»\n' "$1" "$2" "$3"; ok=0; fi
    }
    printf 'WorkingDirectory=@PROJECT_DIR@\nExecStart=/usr/bin/python3 @PROJECT_DIR@/панель/server.py\n' \
        > "$T/shablon.in"

    OUT=$(sobrat_unit "$T/shablon.in" "/srv/подставной")
    proba "путь подставлен во все места" "2" \
          "$(printf '%s\n' "$OUT" | grep -c '/srv/подставной')"
    proba "плейсхолдеров не осталось" "0" \
          "$(printf '%s\n' "$OUT" | grep -c '@PROJECT_DIR@' || true)"

    # БОЛЬНОЙ СЛУЧАЙ: пустой путь. Юнит с пустым WorkingDirectory systemd
    # принимает молча и падает на старте — отказ обязан быть здесь.
    # Требуется ПРИЧИНА словом, а не код 1: проверка шаблона стоит первой, и
    # проба «пустой PROJECT_DIR» зеленела бы и от сломанного пути к шаблону —
    # то есть не от того (ревью кода 12.09.2026, №14).
    PRICHINA_PUSTO=$(sobrat_unit "$T/shablon.in" "" 2>&1 >/dev/null || true)
    proba "БОЛЬНОЙ: пустой PROJECT_DIR — отказ назван словом" "да" \
          "$(printf '%s' "$PRICHINA_PUSTO" | grep -q 'пуст PROJECT_DIR' && echo да || echo нет)"

    PRICHINA_NET=$(sobrat_unit "$T/net-takogo.in" "/srv/подставной" 2>&1 >/dev/null || true)
    proba "БОЛЬНОЙ: нет шаблона — отказ назван словом" "да" \
          "$(printf '%s' "$PRICHINA_NET" | grep -q 'нет шаблона' && echo да || echo нет)"

    # БОЛЬНОЙ: значение берётся из ПАСПОРТА, а не из окружения.
    printf 'PROJECT_DIR="/из-паспорта"\n' > "$T/pasport.conf"
    IZ_FAJLA=$(HARNESS_INSTALL_CONF="$T/pasport.conf" PROJECT_DIR=/из-окружения \
               bash -c 'source "$1"; konf_iz_fajla PROJECT_DIR' _ "$ZDES/lib/config.sh")
    proba "БОЛЬНОЙ: путь взят из паспорта, а не из окружения" "/из-паспорта" "$IZ_FAJLA"

    [ "$ok" = 1 ] && { echo "САМОТЕСТ ПРОЙДЕН: 5 путей, из них три больных"; exit 0; }
    echo "САМОТЕСТ ПРОВАЛЕН"; exit 1
fi

# harness.conf пишет агент, а скрипт зовут под root: его не исполняют и путь из него не берут —
# только из install.conf, файла root.
PROEKT="$(HARNESS_CONF=/dev/null konf_iz_fajla PROJECT_DIR)"
# Установщик зовёт под root и даёт шаблон из своего пакета: шаблон проекта правит агент.
SHABLON="${PANEL_UNIT_TEMPLATE:-$PROEKT/harness/panel/$UNIT_NAME.in}"
[ -f "$SHABLON" ] || SHABLON="$ZDES/../панель/$UNIT_NAME.in"

if [ "${1:-}" = "--показать" ]; then
    sobrat_unit "$SHABLON" "$PROEKT"
    exit 0
fi

VREMENNYJ=$(mktemp)
trap 'rm -f "$VREMENNYJ"' EXIT
sobrat_unit "$SHABLON" "$PROEKT" > "$VREMENNYJ"

if [ -f "$UNIT_DIR/$UNIT_NAME" ] && cmp -s "$VREMENNYJ" "$UNIT_DIR/$UNIT_NAME"; then
    echo "[юнит панели] уже собран под $PROEKT — ничего не меняю"
    exit 0
fi

sudo install -m 644 "$VREMENNYJ" "$UNIT_DIR/$UNIT_NAME"
sudo systemctl daemon-reload
echo "[юнит панели] собран под $PROEKT и поставлен в $UNIT_DIR/$UNIT_NAME"
echo "[юнит панели] применить: sudo systemctl restart $UNIT_NAME"
