#!/usr/bin/env bash
# runner-update-key.sh — одноразовая установка открытой части ключа обновления на runner (S-01, спека §б).
#
#   bash scripts/runner-update-key.sh --старый-ключ <файл> [--открытая-часть <файл .pub>]
#                                                              после «Да» на кнопку «ключ-runner»
#
# Открытую часть ($PANEL_STATE_DIR/runner-update.pub паспорта, иной файл — только доводом) создаёт служба панели.
# Она копируется в рабочий каталог ДО всего: отпечаток для кнопки считается по копии, и на runner
# уезжает ровно она — подмена файла после суда кнопки не проходит. Кнопка «ключ-runner» с предметом
# «SHA256:<отпечаток>» просится заранее (ask-consent.py --вид ключ-runner --предмет …). Здесь кнопка
# проверяется ДО ssh судом runner-update.py (owner_word.судить_кнопкой); закрыта — выход 3, сети нет. Старым ключом
# (его путь — довод, не литерал) делается ровно один заход: установщик из master с --update-key.
# Паспорт: REMOTE_RUNNER, RUNNER_KNOWN_HOSTS, PROJECT_DIR из install.conf/harness.conf машины.
set -euo pipefail

HERE=$(dirname "$(readlink -f "$0")")
PUB=""
OLD_KEY=""
while [ $# -gt 0 ]; do
    case "$1" in
        --старый-ключ) [ $# -ge 2 ] || { echo "runner-update-key: --старый-ключ без файла" >&2; exit 2; }; OLD_KEY=$2; shift 2 ;;
        --открытая-часть) [ $# -ge 2 ] || { echo "runner-update-key: --открытая-часть без файла" >&2; exit 2; }; PUB=$2; shift 2 ;;
        *) echo "runner-update-key: неизвестный довод: $1" >&2; exit 2 ;;
    esac
done
[ -f "$OLD_KEY" ] || { echo "runner-update-key: нужен --старый-ключ <файл>" >&2; exit 2; }
if [ -z "$PUB" ]; then
    # Место открытой части — PANEL_STATE_DIR паспорта двери: окружение его не подменяет.
    # shellcheck source=lib/config.sh
    source "$HERE/lib/config.sh"
    konf_zagruzit_dveri
    PUB="$PANEL_STATE_DIR/runner-update.pub"
fi
[ -f "$PUB" ] || { echo "runner-update-key: нет $PUB — служба панели ещё не создала ключ" >&2; exit 2; }
WORK=$(mktemp -d)
trap 'rm -rf "$WORK"' EXIT
cp "$PUB" "$WORK/update-key.pub"

FINGER=$(ssh-keygen -lf "$WORK/update-key.pub" | awk '{print $2}')
case "$FINGER" in SHA256:*) ;; *) echo "runner-update-key: не прочитан отпечаток $PUB" >&2; exit 2 ;; esac

# Кнопка — до ssh и до чтения паспорта: закрыта — выход 3 (суд — тот же код, что у исполнителя обновления).
python3 -I "$HERE/runner-update.py" --ключ-открыт "$FINGER" || exit 3
PASSPORT=$(python3 - "$HERE" <<'PY'
import sys
sys.path.insert(0, sys.argv[1] + "/lib")
import config
root = config.корень_двери(sys.argv[1] + "/x")
values = {**config.из_файла(f"{root}/install.conf"), **config.из_файла(f"{root}/harness.conf")}
print("\t".join(values.get(k, "") for k in ("REMOTE_RUNNER", "RUNNER_KNOWN_HOSTS", "PROJECT_DIR")))
PY
)
IFS=$'\t' read -r ADDRESS KNOWN PROJECT <<< "$PASSPORT"
[ -n "$ADDRESS" ] && [ -f "$KNOWN" ] && [ -d "$PROJECT" ] || { echo "runner-update-key: паспорт без REMOTE_RUNNER/RUNNER_KNOWN_HOSTS/PROJECT_DIR" >&2; exit 2; }

git -C "$PROJECT" archive --format=tar -o "$WORK/in.tar" master harness/runner harness/config/runner.yaml
tar -rf "$WORK/in.tar" -C "$WORK" update-key.pub

ssh -F /dev/null -o BatchMode=yes -o StrictHostKeyChecking=yes -o "UserKnownHostsFile=$KNOWN" \
    -o IdentitiesOnly=yes -i "$OLD_KEY" "root@${ADDRESS##*@}" \
    'D=$(mktemp -d) && tar -x -C $D && bash $D/harness/runner/runner-setup.sh --update-key $D/update-key.pub' \
    < "$WORK/in.tar"
