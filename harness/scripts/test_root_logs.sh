#!/usr/bin/env bash
# Проба: журналы root:adm агент читает узкой root-дверью, а не группой adm (С1 часть D, вариант 3).
#
# Откуда взята. sample-34 (находка security-visibility, 12.12): агент не читал auth.log и журналы
# nginx (root:adm) — fail2ban за семь суток не забанил никого при ~870 попытках SSH в день,
# и никто этого не видел. Владелец 20.12 выбрал вариант 3: узкое правило sudoers по пункту,
# без общей root-двери и без группы adm (она открыла бы все журналы разом).
#
# А. Дверь (scripts/read-root-logs.py → /usr/local/lib/harness/read-root-logs, root:root):
#    читает только журналы своего списка; путь и команду из довода не берёт; ссылку не
#    разворачивает; окружение не читает (sudo env_reset, а двери в root-коде нет).
# Б. Потребитель (scripts/root_logs.py) различает три исхода тремя ключами тревоги:
#    нет двери ([ -x ]), нет права (sudo -n -l ≠ 0), дверь отказала (код ≠ 0, причина разобрана).
#    Во всех трёх — «видно меньше» и код 0: работа не падает.
# В. Установщик (шаг без штампа, идёт и при --resume) ставит root-копию двери и правило
#    с `Defaults!<дверь> env_reset`, правило проходит visudo -cf; группы adm не даёт.
# Г. Сверка root-части обновления знает дверь: копия без правила получает пробел.
#
# Стенд свой: временный каталог, журналы стенда, подставные sudo и писатель тревог; root,
# живой sudo и docker не нужны. Список журналов достаётся РАЗБОРОМ двери (--список);
# пустой — провал.
# Двери мутаций: ROOT_LOGS_DOOR_UNDER_TEST, ROOT_LOGS_UNDER_TEST, UPDATE_UNDER_TEST,
# USTANOVIT_UNDER_TEST; ROOT_LOGS_PATCH — заплата к КОПИИ установщика, пока правки в пакете
# нет (пустое значение — судить без заплаты).
set -u
root=$(cd "$(dirname "$0")/.." && pwd)
here=$root
# Проба лежит и в пакете (harness/scripts), и в проекте (scripts/): в проекте рядом
# установщика нет, путь к пакету берётся у конфига.
[ -f "$here/../USTANOVIT.sh" ] || here="$(python3 -c "import sys; sys.path.insert(0, '$root/scripts/lib'); import config; print(config.katalog_paketa() / 'harness')" 2>/dev/null || true)"
door_src=${ROOT_LOGS_DOOR_UNDER_TEST:-$root/scripts/read-root-logs.py}
reader=${ROOT_LOGS_UNDER_TEST:-$root/scripts/root_logs.py}
upd=${UPDATE_UNDER_TEST:-$root/scripts/update.py}
inst_src=${USTANOVIT_UNDER_TEST:-$here/../USTANOVIT.sh}
inst_patch=${ROOT_LOGS_PATCH-$(ls "$root"/.tasks/*/С1-D-USTANOVIT-root-logs.patch 2>/dev/null | head -1)}
DOOR_PATH=/usr/local/lib/harness/read-root-logs
fail=0
ok()  { echo "ok:   $1"; }
bad() { echo "FAIL: $1"; fail=1; }
t=$(mktemp -d "${TMPDIR:-/tmp}/harness-run-XXXXXX"); trap 'rm -rf "$t"' EXIT

# ── А: дверь ──
if [ ! -f "$door_src" ]; then
  bad "А: двери $door_src нет"
else
  # Копия двери смотрит в журналы стенда: /var/log/ в тексте копии → каталог стенда.
  mkdir -p "$t/var/log" "$t/secret"
  sed "s|/var/log/|$t/var/log/|g" "$door_src" > "$t/door"; chmod 755 "$t/door"
  if grep -q 'environ' "$door_src"; then bad "А0: root-дверь читает окружение — дверь в root-коде"
  else ok "А0: root-дверь окружения не читает"; fi
  [ "$(head -1 "$door_src")" = '#!/usr/bin/python3 -I' ] && ok "А0: интерпретатор под -I — PYTHON* вызвавшего не действуют" \
    || bad "А0: шебанг двери без -I: $(head -1 "$door_src")"
  mapfile -t names < <("$t/door" --список 2>/dev/null | awk '{print $1}')
  [ "${#names[@]}" -gt 0 ] && ok "А1: список журналов разобран: ${names[*]}" || bad "А1: --список пуст или дверь не запускается"
  grep -q '^auth$' < <(printf '%s\n' "${names[@]}") && ok "А1: в списке есть auth (находка sample-34)" || bad "А1: auth.log не в списке"
  for name in "${names[@]}"; do
    path=$("$t/door" --список | awk -v n="$name" '$1 == n {print $2}')
    case $path in "$t"/var/log/*) ;; *) bad "А1: путь $name вне /var/log: $path"; continue ;; esac
    mkdir -p "$(dirname "$path")"; seq 1 300 | sed "s/.*/Dec 22 09:00:01 host sshd[&]: Connection closed by 10.0.0.1 port 22/" > "$path"
  done
  out=$("$t/door" auth 5); rc=$?
  [ "$rc" = 0 ] && [ "$(printf '%s\n' "$out" | wc -l)" = 5 ] && grep -qF "sshd[300]: Connection closed by 10.0.0.1 port 22" < <(tail -1 <<<"$out") && grep -qF "sshd[296]:" < <(head -1 <<<"$out") \
    && ok "А2: auth 5 — последние пять строк" || bad "А2: auth 5 → rc=$rc «$(head -c 200 <<<"$out")»"
  out=$("$t/door" auth); [ "$(printf '%s\n' "$out" | wc -l)" = 200 ] && ok "А2: без числа — 200 строк" || bad "А2: без числа — $(printf '%s\n' "$out" | wc -l) строк"
  echo "ТАЙНА-СТЕНДА" > "$t/secret/shadow"
  for args in "nope" "$t/secret/shadow" "../secret/shadow" "auth 0" "auth 5001" "auth 99999" "auth 5x" "auth 5 6" "auth -5" "" "--список лишнее"; do
    # shellcheck disable=SC2086
    out=$("$t/door" $args 2>&1); rc=$?
    if [ "$rc" = 2 ] && ! grep -q "ТАЙНА" <<<"$out"; then ok "А3: «$args» — отказ кодом 2"
    else bad "А3: «$args» — rc=$rc «$(head -c 200 <<<"$out")»"; fi
  done
  rm -f "$t/var/log/auth.log"; ln -s "$t/secret/shadow" "$t/var/log/auth.log"
  out=$("$t/door" auth 5 2>&1); rc=$?
  [ "$rc" != 0 ] && ! grep -q "ТАЙНА" <<<"$out" && ok "А4: журнал-ссылка не разворачивается (rc=$rc)" || bad "А4: ссылка прочитана: rc=$rc «$out»"
  rm -f "$t/var/log/auth.log"
  out=$("$t/door" auth 5 2>&1); rc=$?
  [ "$rc" = 3 ] && ok "А5: журнала нет на машине — код 3" || bad "А5: журнала нет — rc=$rc «$out»"
  # А6. Секреты журналов скрывает дверь (root-сторона), до вывода (И-3): текст уходит в
  # контекст модели. Случай — журнал | вид секрета | строка | что обязано остаться (через « ~ »).
  # @S@ — секрет, у каждого случая свой, порождается здесь: hex с цифрой и буквой; @L@ — 20
  # строчных букв: ключ без цифр. D, A, E в начале строки — шапки syslog, access.log, error.log.
  # Строка вывода судится против своей строки журнала: секрета в ней нет, польза на месте.
  cat > "$t/cases" <<'EOF'
auth|логин с пробелом (Invalid user)|D sshd[1]: Invalid user Pa @S@ from 10.0.0.1 port 22|sshd[1]: Invalid user [скрыто] from 10.0.0.1 port 22
auth|логин (Failed password for invalid user)|D sshd[1]: Failed password for invalid user @S@ from 10.0.0.1 port 22 ssh2|Failed password for invalid user [скрыто] from 10.0.0.1 port 22 ssh2
auth|логин строчными буквами|D sshd[1]: Failed password for invalid user @L@ from 10.0.0.1 port 9 ssh2|invalid user [скрыто] from 10.0.0.1 port 9
auth|существующий пользователь|D sshd[1]: Failed password for @S@ from 10.0.0.1 port 22 ssh2|Failed password for [скрыто] from 10.0.0.1
auth|invalid user без port|D sshd[1]: Invalid user @S@ from 10.0.0.1|Invalid user [скрыто] from 10.0.0.1
auth|input_userauth_request|D sshd[1]: input_userauth_request: invalid user @S@ [preauth]|invalid user [скрыто] [preauth]
auth|Connection closed by invalid user|D sshd[1]: Connection closed by invalid user @S@ 10.0.0.2 port 22 [preauth]|Connection closed by invalid user [скрыто] 10.0.0.2 port 22 [preauth]
auth|Disconnected from authenticating user|D sshd[1]: Disconnected from authenticating user @S@ 10.0.0.2 port 22 [preauth]|10.0.0.2 port 22 [preauth]
auth|причина: AllowUsers|D sshd[1]: User @S@ from 10.0.0.2 not allowed because not listed in AllowUsers|from 10.0.0.2 not allowed because not listed in AllowUsers
auth|причина: предел попыток|D sshd[1]: error: maximum authentication attempts exceeded for invalid user @S@ from 10.0.0.2 port 7 ssh2 [preauth]|maximum authentication attempts exceeded for ~ from 10.0.0.2 port 7
auth|причина: нет общего алгоритма|D sshd[1]: Unable to negotiate with 10.0.0.2 port 7: no matching key exchange method found. Their offer: @S@ [preauth]|Unable to negotiate with 10.0.0.2 port 7: no matching key exchange method found
auth|текст клиента при отключении|D sshd[1]: Received disconnect from 10.0.0.2 port 7:11: @S@ [preauth]|Received disconnect from 10.0.0.2 port 7:11
auth|повтор сообщения|D sshd[1]: message repeated 2 times: [ Failed password for @S@ from 10.0.0.2 port 7 ssh2]|message repeated 2 times: ~ from 10.0.0.2 port 7
auth|PAM user=|D sshd[1]: pam_unix(sshd:auth): authentication failure; logname= uid=0 euid=0 tty=ssh ruser= rhost=10.0.0.2  user=@S@|pam_unix(sshd:auth): authentication failure ~ rhost=10.0.0.2
auth|время ISO|2026-12-22T09:00:01.123456+05:00 host sshd-session[1]: Invalid user @S@ from 10.0.0.2 port 7|2026-12-22T09:00:01.123456+05:00 host sshd-session[1]: Invalid user [скрыто] from 10.0.0.2
auth|sudo: доводы|D sudo:    agent : TTY=pts/0 ; PWD=/ ; USER=root ; COMMAND=/usr/bin/mysql -p@S@ db|agent : TTY=pts/0 ; ~ USER=root ; ~ COMMAND=/usr/bin/mysql [скрыто]
auth|sudo: ENV=|D sudo:    agent : TTY=pts/0 ; PWD=/ ; USER=root ; ENV=MYSQL_PWD=@S@ ; COMMAND=/usr/bin/mysql db|USER=root ; ~ COMMAND=/usr/bin/mysql
auth|sudo: ENV= с полем внутри|D sudo:    agent : TTY=pts/0 ; PWD=/ ; USER=root ; ENV=A=1 ; USER=@S@ ; COMMAND=/usr/bin/id|USER=root ; ~ COMMAND=/usr/bin/id
auth|sudo: перенос команды|D sudo:    agent : (command continued) -p@S@ db|agent : (command continued) [скрыто]
auth|sudo: перенос с USER= в доводе|D sudo:    agent : (command continued) x ; USER=@S@ ; COMMAND=/@S@|(command continued) [скрыто]
auth|sudo: отказ с причиной|D sudo:    agent : 3 incorrect password attempts ; TTY=pts/0 ; PWD=/ ; USER=root ; COMMAND=/bin/cat @S@|3 incorrect password attempts ; TTY=pts/0 ~ COMMAND=/bin/cat [скрыто]
auth|polkitd: командная строка|D polkitd(authority=local)[7]: Operator of unix-process:1:2 [mysql -p@S@ db] (owned by unix-user:agent) FAILED to authenticate to gain authorization for action org.freedesktop.systemd1.manage-units|polkitd(authority=local)[7]: ~ FAILED to authenticate to gain authorization for action org.freedesktop.systemd1.manage-units
auth|pkexec: командная строка|D pkexec[7]: agent: Executing command [USER=root] [TTY=/dev/pts/0] [CWD=/] [COMMAND=/usr/bin/x @S@]|pkexec[7]: ~ Executing command
auth|незнакомая запись|D tool[7]: something new @S@ here|tool[7]: [скрыто]
auth|строка без шапки|@S@ tail of a record|[скрыто]
nginx-access|?key=|A "GET /api?key=@S@&x=1 HTTP/1.1" 200 12 "-" "x"|10.0.0.9 ~ [22/Dec/2026:09:00:00 +0500] "GET /api?[скрыто] HTTP/1.1" 200 12
nginx-access|?pwd=|A "GET /a?pwd=@S@ HTTP/1.1" 401 12 "-" "x"|"GET /a?[скрыто] HTTP/1.1" 401 12
nginx-access|?code=|A "GET /cb?code=@S@ HTTP/1.1" 302 0 "-" "x"|"GET /cb?[скрыто] HTTP/1.1" 302 0
nginx-access|?jwt=|A "GET /a?jwt=@S@.@S@ HTTP/1.1" 200 1 "-" "x"|"GET /a?[скрыто]
nginx-access|?session= строчными|A "GET /a?session=@L@ HTTP/1.1" 200 1 "-" "x"|"GET /a?[скрыто]
nginx-access|параметр без имени|A "GET /a?@S@ HTTP/1.1" 200 1 "-" "x"|"GET /a?[скрыто]
nginx-access|вложенный закодированный адрес|A "GET /login?next=%2Fx%3Ftoken%3D@S@ HTTP/1.1" 200 1 "-" "x"|"GET /login?[скрыто]
nginx-access|закодированный ? в пути|A "GET /x%3Ftoken%3D@S@ HTTP/1.1" 404 1 "-" "x"|"GET /[скрыто] HTTP/1.1" 404 1
nginx-access|ключ в пути|A "GET /reset/@S@ HTTP/1.1" 200 1 "-" "x"|"GET /reset/[скрыто] HTTP/1.1" 200
nginx-access|ключ в пути, строчные буквы|A "GET /reset/@L@/done HTTP/1.1" 200 1 "-" "x"|"GET /reset/[скрыто]/done HTTP/1.1" 200
nginx-access|имя файла — ключ|A "GET /@S@.html HTTP/1.1" 200 1 "-" "x"|"GET /[скрыто] HTTP/1.1" 200
nginx-access|бот-токен|A "POST /bot123456:AA-@S@/send HTTP/1.1" 200 1 "-" "x"|"POST /[скрыто]/send HTTP/1.1" 200
nginx-access|бот-токен с %3A|A "POST /bot123%3A@S@/send HTTP/1.1" 200 1 "-" "x"|"POST /[скрыто]/send HTTP/1.1" 200
nginx-access|логин basic-auth|10.0.0.9 - @S@ [22/Dec/2026:09:00:00 +0500] "GET /admin HTTP/1.1" 401 1 "-" "x"|10.0.0.9 ~ [22/Dec/2026:09:00:00 +0500] "GET /admin HTTP/1.1" 401 1
nginx-access|логин basic-auth с пробелом|10.0.0.9 - my @S@ [22/Dec/2026:09:00:00 +0500] "GET /admin HTTP/1.1" 401 1 "-" "x"|"GET /admin HTTP/1.1" 401 1
nginx-access|referer|A "GET /a HTTP/1.1" 200 1 "https://e.org/cb?code=@S@" "x"|"GET /a HTTP/1.1" 200 1
nginx-access|user-agent|A "GET /a HTTP/1.1" 200 1 "-" "Bearer @S@"|"GET /a HTTP/1.1" 200 1
nginx-access|IPv6 и путь разведки|2001:db8::7 - - [22/Dec/2026:09:00:00 +0500] "GET /wp-login.php?a=@S@ HTTP/2.0" 404 1 "-" "x"|2001:db8::7 - - ~ "GET /wp-login.php?[скрыто] HTTP/2.0" 404
nginx-access|не HTTP|A "\x16\x03@S@" 400 1 "-" "-"|10.0.0.9 ~ 400 1
nginx-error|user was not found|E user "@S@" was not found in "/etc/nginx/htpasswd", client: 10.0.0.9, server: example.org, request: "GET /admin HTTP/1.1", host: "example.org"|2026/12/22 09:00:00 [error] 8#8: *5 ~ was not found in "/etc/nginx/htpasswd", client: 10.0.0.9, server: example.org, request: "GET /admin HTTP/1.1"
nginx-error|password mismatch|E user "@S@": password mismatch, client: 10.0.0.9, server: _, request: "GET /admin HTTP/1.1"|password mismatch, client: 10.0.0.9
nginx-error|файл — ключ|E open() "/usr/share/nginx/html/@S@.html" failed (2: No such file or directory), client: 10.0.0.9, server: _, request: "GET /@S@.html?t=@S@ HTTP/1.1", host: "x", referrer: "https://e.org/?k=@S@"|open() "/usr/share/nginx/html/[скрыто]" failed (2: No such file or directory), client: 10.0.0.9 ~ request: "GET /[скрыто]?[скрыто] HTTP/1.1"
nginx-error|upstream|E connect() failed (111: Connection refused) while connecting to upstream, client: 10.0.0.9, server: _, request: "GET /api?t=@S@ HTTP/1.1", upstream: "http://127.0.0.1:8000/api?t=@S@", host: "x"|connect() failed (111: Connection refused) while connecting to upstream, client: 10.0.0.9 ~ 127.0.0.1:8000
nginx-error|вывод приложения|E FastCGI sent in stderr: "PHP message: password @S@" while reading response header from upstream, client: 10.0.0.9|while reading response header from upstream, client: 10.0.0.9
fail2ban|команда действия с ключом|2026-12-22 09:00:00,123 fail2ban.utils [8]: ERROR 7f00 -- exec: curl -H 'Authorization: Bearer @S@'|2026-12-22 09:00:00,123 fail2ban.utils [8]: ERROR
fail2ban|найден и забанен|2026-12-22 09:00:00,123 fail2ban.actions        [8]: NOTICE  [sshd] Ban 10.0.0.9|NOTICE  [sshd] Ban 10.0.0.9
ufw|блок пакета|D kernel: [ 12.5] [UFW BLOCK] IN=eth0 OUT= MAC=00:11 SRC=10.0.0.9 DST=10.0.0.1 LEN=40 TTL=5 ID=1 PROTO=TCP SPT=4 DPT=22 WINDOW=1 RES=0x00 SYN URGP=0|[UFW BLOCK] IN=eth0 OUT= ~ SRC=10.0.0.9 DST=10.0.0.1 ~ PROTO=TCP SPT=4 DPT=22 ~ SYN
ufw|чужая запись с меткой фильтра|D tool[7]: [UFW BLOCK] pass=@S@|[UFW BLOCK]
EOF
  python3 -I - "$t/door" "$t/cases" > "$t/a6.out" 2>&1 <<'PY'
import secrets, string, subprocess, sys
door, cases = sys.argv[1:]
listed = subprocess.run([door, "--список"], capture_output=True, text=True).stdout.splitlines()
paths = dict(row.split(" ", 1) for row in listed)
HEADS = {"D ": "Dec 22 09:00:01 host ", "A ": "10.0.0.9 - - [22/Dec/2026:09:00:00 +0500] ",
         "E ": "2026/12/22 09:00:00 [error] 8#8: *5 "}
by_log = {}
for row in open(cases, encoding="utf-8").read().splitlines():
    log, kind, line, kept = row.split("|")
    gone = secrets.token_hex(11) + "a7", "".join(secrets.choice(string.ascii_lowercase) for _ in range(20))
    if line[:2] in HEADS:
        line = HEADS[line[:2]] + line[2:]
    by_log.setdefault(log, []).append((kind, line.replace("@S@", gone[0]).replace("@L@", gone[1]), kept, gone))
for log, rows in by_log.items():
    with open(paths[log], "w", encoding="utf-8") as handle:
        handle.write("".join(line + "\n" for _, line, _, _ in rows))
    shown = subprocess.run([door, log, "500"], capture_output=True).stdout.decode("utf-8", "replace").splitlines()
    if len(shown) != len(rows):
        print(f"FAIL: А6: {log} — строк {len(shown)}, ждали {len(rows)}")
        continue
    for (kind, _, kept, gone), out in zip(rows, shown):
        missing = [part for part in kept.split(" ~ ") if part.strip() not in out]
        if any(secret in out for secret in gone):
            print(f"FAIL: А6: {log}, {kind} — секрет в выводе двери")
        elif missing:
            print(f"FAIL: А6: {log}, {kind} — нет «{missing[0]}» в «{out}»")
        else:
            print(f"ok:   А6: {log}, {kind} — скрыто, польза на месте")
print("конец")
PY
  grep -vx 'конец' "$t/a6.out"
  if grep -q '^FAIL' "$t/a6.out"; then fail=1; fi
  grep -qx 'конец' "$t/a6.out" || bad "А6: прогон случаев оборван"
  # Перебор виден: значение логина скрыто, а попытки по адресу считаются.
  tries=$("$t/door" auth 500 | grep -c "from 10.0.0.1 port")
  [ "$tries" = 4 ] && ok "А6: попытки по адресу считаются — 4 с 10.0.0.1" || bad "А6: попыток с 10.0.0.1 — $tries, ждали 4"
  # А8. Маска линейна: длинную строку пришлёт любой внешний клиент, и сверхлинейный образец
  # ослепил бы чтение журнала. Судится ПРОЦЕССОРНОЕ время двери, не часы: на 512 КиБ строк по
  # 8 КиБ — не больше 5 с (окно 4 МиБ — 40 с при пределе потребителя 120 с).
  python3 -I - "$t/door" > "$t/a8.out" 2>&1 <<'PY'
import resource, subprocess, sys
door, LIMIT = sys.argv[1], 5
listed = subprocess.run([door, "--список"], capture_output=True, text=True).stdout.splitlines()
paths = dict(row.split(" ", 1) for row in listed)
AUTH, SUDO = "Dec 22 09:00:01 host sshd[1]: ", "Dec 22 09:00:01 host sudo: agent : "
ACCESS, ERROR = '10.0.0.9 - - [22/Dec/2026:09:00:00 +0500] "GET /', "2026/12/22 09:00:00 [error] 8#8: *5 "
SHAPES = [("nginx-access", ACCESS + "?", "key"), ("nginx-access", ACCESS, "a/"), ("nginx-access", ACCESS, "a-"),
          ("nginx-access", ACCESS, "%3F"), ("nginx-access", "10.0.0.9 - ", '"GET '), ("nginx-access", "", "1:"),
          ("nginx-error", ERROR, 'user "'), ("nginx-error", ERROR, "failed (2: No "),
          ("auth", AUTH, "Invalid user "), ("auth", AUTH, "Failed password for "), ("auth", AUTH, "a"), ("auth", "", "a "),
          ("auth", SUDO, " ; ENV="), ("auth", SUDO, " ; COMMAND="), ("auth", SUDO, " "), ("fail2ban", "", "1"), ("ufw", AUTH, "SRC=")]
def spent():
    used = resource.getrusage(resource.RUSAGE_CHILDREN)
    return used.ru_utime + used.ru_stime
for log, head, piece in SHAPES:
    with open(paths[log], "w") as handle:
        handle.write((head + piece * (8192 // len(piece)) + "\n") * 64)
    before = spent()
    code = subprocess.run([door, log, "64"], stdout=subprocess.DEVNULL).returncode
    cpu = spent() - before
    print(f"{'ok:  ' if code == 0 and cpu <= LIMIT else 'FAIL:'} А8: {log}, повтор «{piece}» — {cpu:.2f} с CPU, код {code}")
print("конец")
PY
  grep -vx 'конец' "$t/a8.out"
  if grep -q '^FAIL' "$t/a8.out"; then fail=1; fi
  grep -qx 'конец' "$t/a8.out" || bad "А8: замер оборван"
  # А7. FIFO на месте журнала вешал root-процесс: дверь отказывает сразу, кодом 4.
  rm -f "$t/var/log/ufw.log"; mkfifo "$t/var/log/ufw.log"
  out=$(timeout 5 "$t/door" ufw 5 2>&1); rc=$?
  # Причина названа: без проверки вида FIFO отказывал бы случайно (seek), а устройство читалось бы.
  [ "$rc" = 4 ] && grep -q "не обычный файл" <<<"$out" && ok "А7: FIFO на месте журнала — отказ кодом 4 «не обычный файл», без зависания" || bad "А7: FIFO — rc=$rc «$out»"
fi

# ── Б: потребитель, три исхода ──
mkdir -p "$t/bin" "$t/b"
# sudo стенда: «-n -l …» отвечает кодом из SUDO_L_RC; «-n <дверь> …» исполняет дверь как есть.
cat > "$t/bin/sudo" <<'EOF'
#!/bin/bash
echo "$*" >> "$STAND/sudo.log"
[ "$1" = -n ] || exit 9
shift
if [ "$1" = -l ]; then exit "${SUDO_L_RC:-0}"; fi
exec "$@"
EOF
cat > "$t/bin/alert" <<'EOF'
#!/bin/bash
echo "$*" >> "$STAND/alert.log"
EOF
cat > "$t/b/door-ok" <<'EOF'
#!/bin/bash
echo "строка журнала $1 $2"
EOF
cat > "$t/b/door-refuses" <<'EOF'
#!/bin/bash
echo "начало длинного вывода" >&2; echo "журнал $1 не прочитан: Permission denied" >&2; exit 4
EOF
chmod +x "$t/bin/sudo" "$t/bin/alert" "$t/b/door-ok" "$t/b/door-refuses"
read_case() { # $1 — дверь, $2 — код sudo -l → вывод в $t/out, код в $t/rc
  rm -f "$t/sudo.log" "$t/alert.log"
  STAND="$t" SUDO_L_RC="$2" HARNESS_ROOT_LOGS_DOOR="$1" HARNESS_ALERT_TASK="$t/bin/alert" PATH="$t/bin:$PATH" \
    timeout 60 python3 -I "$reader" auth 50 > "$t/out" 2>&1
  echo $? > "$t/rc"
}
raised() { grep -o -- '--key [^ ]*' "$t/alert.log" 2>/dev/null | awk '{print $2}' | sort -u | tr '\n' ' '; }
resolved() { grep -o -- '--resolve [^ ]*' "$t/alert.log" 2>/dev/null | awk '{print $2}' | sort -u | tr '\n' ' '; }
if [ ! -f "$reader" ]; then
  bad "Б: потребителя $reader нет"
else
  declare -A key
  read_case "$t/b/no-such-door" 0
  key[door]=$(raised)
  grep -qF "без двери $t/b/no-such-door" "$t/alert.log" && ok "Б1: тревога называет ту дверь, которую звали" \
    || bad "Б1: в тревоге другая дверь: $(head -c 300 "$t/alert.log" 2>/dev/null)"
  [ "$(cat "$t/rc")" = 0 ] && grep -q "видно меньше" "$t/out" && [ -n "${key[door]}" ] && [ ! -s "$t/sudo.log" ] \
    && ok "Б1: нет двери — «видно меньше», код 0, тревога ${key[door]}, sudo не зван" \
    || bad "Б1: нет двери — rc=$(cat "$t/rc") тревога «${key[door]}» sudo «$(cat "$t/sudo.log" 2>/dev/null)» «$(head -c 200 "$t/out")»"
  read_case "$t/b/door-ok" 1
  key[right]=$(raised)
  [ "$(cat "$t/rc")" = 0 ] && grep -q "видно меньше" "$t/out" && [ -n "${key[right]}" ] && ! grep -qv -- '^-n -l ' "$t/sudo.log" \
    && ok "Б2: нет права — «видно меньше», тревога ${key[right]}, дверь не звана" \
    || bad "Б2: нет права — rc=$(cat "$t/rc") тревога «${key[right]}» sudo «$(cat "$t/sudo.log" 2>/dev/null)» «$(head -c 200 "$t/out")»"
  read_case "$t/b/door-refuses" 0
  key[refused]=$(raised)
  [ "$(cat "$t/rc")" = 0 ] && grep -q "видно меньше" "$t/out" && grep -q "код 4: журнал auth не прочитан: Permission denied" "$t/out" && [ -n "${key[refused]}" ] \
    && grep -q "Permission denied" "$t/alert.log" && ! grep -q "начало длинного вывода" "$t/out" "$t/alert.log" \
    && ok "Б3: дверь отказала — «видно меньше» с разобранной причиной, тревога ${key[refused]}" \
    || bad "Б3: дверь отказала — rc=$(cat "$t/rc") тревога «${key[refused]}» «$(head -c 200 "$t/out")»"
  distinct=$(printf '%s\n' ${key[door]} ${key[right]} ${key[refused]} | sort -u | grep -c .)
  [ "$distinct" = 3 ] && ok "Б4: три исхода — три разных ключа: ${key[door]}${key[right]}${key[refused]}" \
    || bad "Б4: ключей тревоги не три разных: «${key[door]}» «${key[right]}» «${key[refused]}»"
  read_case "$t/b/door-ok" 0
  [ "$(cat "$t/rc")" = 0 ] && grep -qx "строка журнала auth 50" "$t/out" && [ -z "$(raised)" ] \
    && grep -qx -- "-n -l $t/b/door-ok auth 50" "$t/sudo.log" && grep -qx -- "-n $t/b/door-ok auth 50" "$t/sudo.log" \
    && ok "Б5: право есть — журнал прочитан ровно разрешённой командой, тревог нет" \
    || bad "Б5: право есть — rc=$(cat "$t/rc") sudo «$(tr '\n' ';' < "$t/sudo.log" 2>/dev/null)» «$(head -c 200 "$t/out")»"
  all_keys=$(printf '%s\n' ${key[door]} ${key[right]} ${key[refused]} | sort -u | tr '\n' ' ')
  [ -n "${all_keys// }" ] && [ "$(resolved)" = "$all_keys" ] && ok "Б5: право есть — все три тревоги сняты" \
    || bad "Б5: сняты «$(resolved)», а ждали «$all_keys»"
  got=$(python3 -I -c "import ast,sys; t=ast.parse(open(sys.argv[1]).read()); print(next(n.value.value for n in t.body if isinstance(n, ast.Assign) and getattr(n.targets[0], 'id', '') == 'DOOR'))" "$reader" 2>/dev/null)
  [ "$got" = "$DOOR_PATH" ] && ok "Б6: потребитель зовёт $DOOR_PATH" || bad "Б6: DOOR потребителя «$got», а ставится $DOOR_PATH"
  # Б7. Журнал — не UTF-8 по договору (rsyslog не экранирует 8-битные байты, окно режет
  # по байту): потребитель не падает трассой и снимает тревоги.
  printf '#!/bin/bash\nprintf "Invalid user \\xff\\xfe x\\n"\n' > "$t/b/door-bytes"; chmod +x "$t/b/door-bytes"
  read_case "$t/b/door-bytes" 0
  [ "$(cat "$t/rc")" = 0 ] && grep -q "Invalid user" "$t/out" && ! grep -q "Traceback" "$t/out" && [ -n "$(resolved)" ] \
    && ok "Б7: байты не UTF-8 — журнал выведен, код 0, тревоги сняты" \
    || bad "Б7: байты не UTF-8 — rc=$(cat "$t/rc") «$(tail -c 200 "$t/out")»"
fi

# ── Г: сверка root-части обновления знает дверь ──
gaps=$(python3 -I - "$upd" "$root/scripts" "$DOOR_PATH" <<'PY' 2>&1
import importlib.util, sys
upd, scripts, door = sys.argv[1:]
sys.path.insert(0, scripts); sys.path.insert(0, scripts + "/lib")
spec = importlib.util.spec_from_file_location("update_under_test", upd)
m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)
print("дверь в сверке" if door in m.ROOT_DOORS else "двери нет в ROOT_DOORS")
PY
)
[ "$gaps" = "дверь в сверке" ] && ok "Г: копия без правила на $DOOR_PATH получает пробел root-части" || bad "Г: $gaps"

# ── В: установщик (сухой прогон копии: свежий и --resume со штампами) ──
if [ ! -f "$inst_src" ]; then
  echo "SKIP В: установщик $inst_src не найден (проба живёт в пакете)"
else
  mkdir -p "$t/pkg" "$t/stamps" "$t/etc"
  ln -s "$here" "$t/pkg/harness"
  for u in "$here/../UNIFIED" "$here/../sluzhebnoe/UNIFIED" "$here/../../UNIFIED"; do
    [ -d "$u" ] && { ln -s "$(cd "$u" && pwd)" "$t/pkg/UNIFIED"; break; }
  done
  sed "s|^STAMP_DIR=/var/lib/harness/install-steps\$|STAMP_DIR=$t/stamps|" "$inst_src" > "$t/pkg/USTANOVIT.sh"
  if grep -q 'read-root-logs' "$t/pkg/USTANOVIT.sh"; then ok "В: правка уже в установщике — заплата не нужна"
  elif [ -n "$inst_patch" ]; then
    patch -s -p1 -d "$t/pkg" -i "$inst_patch" > "$t/patch.out" 2>&1 \
      && ok "В: заплата $(basename "$inst_patch") приложена к копии" || bad "В: заплата не легла: $(head -c 300 "$t/patch.out")"
  else echo "info: заплата к установщику не прикладывается (дверь пуста)"; fi
  dry() { HARNESS_INSTALL_CONF="$t/etc/install.conf" timeout 300 bash "$t/pkg/USTANOVIT.sh" --dry-run "$@" 2>&1; }
  fresh=$(dry); rc=$?
  [ "$rc" = 0 ] && ok "В условие: свежий --dry-run, код 0" || bad "В условие: свежий --dry-run, код $rc"
  for s in $(awk '/^шаг_0$/ {on=1} on && /^шаг_[^ ]+$/ {print}' "$t/pkg/USTANOVIT.sh"); do touch "$t/stamps/$s.done"; done
  resumed=$(dry --resume); rc=$?
  [ "$rc" = 0 ] && ok "В условие: --resume со штампами, код 0" || bad "В условие: --resume, код $rc"
  for mode in fresh resumed; do
    out=${!mode}
    grep -qE -- "install (-D )?-o root -g root -m 0755 '[^']*/scripts/read-root-logs\.py' '?$DOOR_PATH'?\$" <<<"$out" \
      && ok "В1 ($mode): root-копия двери ставится root:root 0755" || bad "В1 ($mode): root-копии двери $DOOR_PATH нет"
    rules=$(awk -v d="$DOOR_PATH" 'index($0, "записать файл /etc/sudoers.d/")>0 {on=1; buf=""; next}
      on && !/^    \| / {if (buf ~ d) printf "%s", buf; on=0} on {sub(/^    \| /, ""); buf = buf $0 "\n"}' <<<"$out")
    grep -qx "Defaults!$DOOR_PATH env_reset" <<<"$rules" && ok "В2 ($mode): Defaults!дверь env_reset" || bad "В2 ($mode): нет Defaults!$DOOR_PATH env_reset"
    grep -qE "^[a-z_][a-z0-9_-]* ALL=\(root\) NOPASSWD: $DOOR_PATH( \*)?\$" <<<"$rules" \
      && ok "В2 ($mode): правило — только дверь" || bad "В2 ($mode): правила на дверь нет или оно шире: $(grep -F "$DOOR_PATH" <<<"$rules")"
    printf '%s' "$rules" > "$t/sudoers-$mode"
    if command -v visudo >/dev/null; then
      visudo -cf "$t/sudoers-$mode" >/dev/null 2>&1 && [ -s "$t/sudoers-$mode" ] \
        && ok "В3 ($mode): файл правила проходит visudo -cf" || bad "В3 ($mode): visudo -cf отказал: $(visudo -cf "$t/sudoers-$mode" 2>&1 | head -2)"
    else echo "SKIP В3: visudo нет"; fi
    grep -qE 'usermod [^|]*-aG[^|]*\badm\b' <<<"$out" && bad "В4 ($mode): агенту даётся группа adm" || ok "В4 ($mode): группы adm агенту нет"
  done
fi

[ "$fail" = 0 ] && echo "ВСЁ ЗЕЛЁНОЕ" || echo "ЕСТЬ КРАСНЫЕ"
exit "$fail"
