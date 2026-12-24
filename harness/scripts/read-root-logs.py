#!/usr/bin/python3 -I
"""Root-дверь чтения журналов root:adm для агента: одно правило sudoers на этот файл.

Агент не в группе adm: она открыла бы ему все журналы машины разом. Дверь читает только
журналы из LOGS; довод — имя из списка и число строк, путь и команду из довода она не
берёт. Ставит установщик копией root:root в /usr/local/lib/harness/read-root-logs, правило —
с `Defaults!<дверь> env_reset`. Окружение дверь не читает: под root любая дверь стенда
была бы дверью и для агента.

    read-root-logs --список          имя и путь каждого журнала
    read-root-logs <имя> [строк]     последние строки журнала (по умолчанию 200)

Коды: 0 прочитано · 2 кривой довод · 3 журнала нет на машине · 4 не прочитан.
"""
import errno
import os
import re
import stat
import sys

# Журналы находки sample-34 security-visibility: вход по SSH, веб-сервер, fail2ban, фильтр.
LOGS = {
    "auth": "/var/log/auth.log",
    "nginx-access": "/var/log/nginx/access.log",
    "nginx-error": "/var/log/nginx/error.log",
    "fail2ban": "/var/log/fail2ban.log",
    "ufw": "/var/log/ufw.log",
}
DEFAULT_LINES, MAX_LINES = 200, 5000
# Хвост читается окном с конца: журнал nginx бывает в гигабайты, а нужны последние строки.
WINDOW_BYTES = 4 << 20
USAGE = "довод: --список | <имя> [строк 1..%d]" % MAX_LINES

# Маска секретов — здесь, на root-стороне, до вывода: текст уходит в контекст модели (И-3).
# Скрыто всё, кроме разрешённого: дверь печатает только формы ниже — постоянный текст программ,
# адреса, порты, коды, слова пути; промежуток между ними — «[скрыто]», строка без шапки своего
# журнала — целиком. Перечень секретов был бы дыряв: чужой параметр или запись в него не входит.
# Повторы в формах ограничены или ничем не продолжены — время линейно по длине строки.
HIDDEN = "[скрыто]".encode()
IPV4 = rb"(?:\d{1,3}\.){3}\d{1,3}"
ADDRESS = rb"(?:" + IPV4 + rb"|(?<![\w:])(?:[0-9a-f]{0,4}:){2,7}(?:" + IPV4 + rb"|[0-9a-f]{0,4})(?![\w:]))"
QUOTED_PATH = (rb'"(?P<method>(?:GET|HEAD|POST|PUT|PATCH|DELETE|OPTIONS|CONNECT|TRACE|PROPFIND) )?'
               rb'(?P<path>/[^\s"?]*)(?P<query>\?[^\s"]*)?')
# Сегмент пути виден, когда он из слов: до трёх слов строчными, до 12 букв, с цифрой в конце.
# Порождённый ключ длиннее 13 знаков без разделителей под это не подходит никогда.
PATH_WORDS = re.compile(rb"\.?[a-z]{1,12}\d?(?:[-_.][a-z]{1,12}\d?){0,2}")
PUNCTUATION = re.compile(rb"""[-,;:."'()\[\] ]{0,5}""")


def shown(*forms):
    return re.compile(rb"(?<!\w)(?:" + b"|".join((*forms, ADDRESS, QUOTED_PATH)) + rb")(?!\w)")


SYSLOG_HEAD = re.compile(
    rb"(?:[A-Z][a-z]{2} [ \d]\d \d\d:\d\d:\d\d|\d{4}-\d\d-\d\dT[\d:.]{8,18}(?:Z|[+-]\d\d:\d\d)) [\w.-]{1,255} "
    rb"(?P<program>[\w./-]{1,64})(?:\(authority=local\))?(?:\[\d{1,10}\])?:")
AUTH_FORMS = (
    rb"(?:Failed|Accepted|Postponed|Partial) (?:password|publickey|none|keyboard-interactive(?:/pam)?|hostbased)"
    rb" for(?: invalid user)?",
    rb"[Ii]nvalid user", rb"input_userauth_request", rb"(?:error|fatal):", rb"User",
    rb"(?:from|by|with) " + ADDRESS, rb"port \d{1,5}(?::\d{1,3})?", rb"ssh2", rb"\[preauth\]",
    rb"message repeated \d{1,6} times",
    rb"Connection (?:closed|reset) by(?: (?:invalid|authenticating) user)?", rb"Connection timed out",
    rb"Connection from", rb"Timeout before authentication for", rb"beginning MaxStartups throttling",
    rb"(?:Disconnected from|Disconnecting)(?: (?:invalid|authenticating))?(?: user)?", rb"Received disconnect",
    rb"[Tt]oo many authentication failures", rb"maximum authentication attempts exceeded for(?: invalid user)?",
    rb"not allowed because (?:not listed in AllowUsers|listed in DenyUsers|account is locked|shell"
    rb"|none of user's groups are listed in AllowGroups|a group is listed in DenyGroups|not in any group)",
    rb"ROOT LOGIN REFUSED", rb"Unable to negotiate",
    rb"no matching (?:key exchange method|host key type|cipher|MAC|compression) found",
    rb"Did not receive identification string", rb"Bad protocol version identification", rb"invalid format",
    rb"kex_exchange_identification", rb"banner exchange", rb"Connection closed by remote host",
    rb"client sent invalid protocol identifier", rb"Server listening on", rb"Received signal \d{1,2}; terminating",
    rb"reverse mapping checking getaddrinfo for", rb"POSSIBLE BREAK-IN ATTEMPT!",
    rb"(?:RSA|DSA|ECDSA|ED25519) SHA256:[A-Za-z0-9+/]{43}",
    rb"pam_[a-z]{1,16}\([\w-]{1,20}:[a-z]{1,10}\)", rb"authentication failure", rb"\d{1,3} more authentication failures?",
    rb"check pass; user unknown", rb"session (?:opened|closed) for user", rb"rhost=" + ADDRESS, rb"e?uid=\d{1,10}",
    rb"(?:New|Removed) session \d{1,10}", rb"Executing command",
    rb"FAILED to authenticate", rb"successfully authenticated", rb"to gain (?:\w{1,10} )?authorization for action org\.[\w.-]{1,128}",
)
SUDO_FORMS = (
    rb"^ *[\w.-]{1,64} :", rb"\d{1,3} incorrect password attempts?", rb"a password is required",
    rb"user NOT in sudoers", rb"command not allowed", rb"no tty present and no askpass program specified",
    rb"TTY=(?:pts/\d{1,5}|tty\w{0,6}|console|unknown) ;", rb"PWD=", rb"(?<= ; )USER=[\w.-]{1,64}(?= ;|$)",
)
SUDO_CONTINUED = re.compile(rb" *[\w.-]{1,64} : \(command continued\)")
ACCESS_FORMS = (
    rb"\[\d\d/[A-Z][a-z]{2}/\d{4}:\d\d:\d\d:\d\d [+-]\d{4}\]", rb"HTTP/\d(?:\.\d)?",
    rb'(?<=") \d{3} (?:\d{1,15}|-)',
)
ERROR_HEAD = re.compile(rb"\d{4}/\d\d/\d\d \d\d:\d\d:\d\d \[[a-z]{1,8}\] \d{1,10}#\d{1,10}:(?: \*\d{1,20})?")
ERROR_FORMS = (
    rb"HTTP/\d(?:\.\d)?", rb"[a-z_]{1,24}\(\)", rb"failed \(\d{1,3}: [A-Z][a-z]{1,15}(?: [a-z]{1,15}){0,6}\)",
    rb"while (?:reading (?:response header|upstream|client request headers|client request line)"
    rb"|connecting to upstream|sending (?:request|to client)|SSL handshaking|waiting for request)",
    rb"(?:from|to) upstream", rb"upstream (?:timed out|prematurely closed connection|sent too big header)",
    rb"\(\d{1,3}: (?:Connection timed out|Connection refused|Connection reset by peer)\)", rb"no live upstreams",
    rb"was not found in", rb"password mismatch", rb"no user/password was provided for basic authentication",
    rb"access forbidden by rule", rb"directory index of", rb"is (?:forbidden|not found)", rb"rewrite or internal redirection cycle",
    rb"client intended to send too large body", rb"limiting (?:requests|connections)", rb"FastCGI sent in stderr",
    rb"client:", rb"server: [\w.-]{1,128}", rb"request:",
    rb'upstream: "[a-z]{3,8}://' + IPV4 + rb":\d{1,5}", rb"upstream:", rb"host:", rb"referrer:",
)
FAIL2BAN_HEAD = re.compile(
    rb"\d{4}-\d\d-\d\d \d\d:\d\d:\d\d,\d{3} fail2ban[\w.]{0,40} *\[\d{1,10}\]: [A-Z]{1,10}(?: +\[[\w-]{1,64}\])?")
FAIL2BAN_FORMS = (
    rb"(?:Found|Ignore|(?:Restore |Increase )?Ban|Unban)", rb"already banned", rb"\d{4}-\d\d-\d\d \d\d:\d\d:\d\d",
    rb"(?:maxRetry|findtime|banTime|maxLines): \d{1,10}", rb"Added logfile", rb"(?:Creating new|Stopping) jail",
    rb"Jail '[\w-]{1,64}' (?:started|stopped|uses \w{1,16})", rb"Starting Fail2ban v[\d.]{1,12}", rb"Exiting Fail2ban",
    rb"Failed to (?:execute|start|stop)", rb"Unable to (?:find|read|open)", rb"[Nn]o (?:file|such file)",
)
UFW_FORMS = (
    rb"\[ {0,8}\d{1,9}\.\d{1,9}\]", rb"\[UFW [A-Z ]{3,16}\]", rb"(?:IN|OUT|PHYSIN|PHYSOUT)=[\w.-]{0,15}",
    rb"MAC=[0-9a-f:]{0,60}", rb"(?:SRC|DST)=" + ADDRESS, rb"PROTO=[A-Za-z0-9]{1,8}",
    rb"(?:LEN|TOS|PREC|TTL|ID|SPT|DPT|WINDOW|RES|URGP|TYPE|CODE|TC|HOPLIMIT|FLOWLBL)=(?:0x)?[0-9A-F]{1,8}",
    rb"(?:DF|SYN|ACK|FIN|RST|PSH|URG)",
)
SUDO = shown(*SUDO_FORMS, *AUTH_FORMS)
NO_HEAD = re.compile(b"")  # access.log: шапки нет, адрес и время — сами формы
VIEWS = {
    "auth": (SYSLOG_HEAD, shown(*AUTH_FORMS)),
    "nginx-access": (NO_HEAD, shown(*ACCESS_FORMS)),
    "nginx-error": (ERROR_HEAD, shown(*ERROR_FORMS)),
    "fail2ban": (FAIL2BAN_HEAD, shown(*FAIL2BAN_FORMS)),
    "ufw": (SYSLOG_HEAD, shown(*UFW_FORMS)),
}


def visible_path(path: bytes) -> bytes:
    segments = []
    for segment in path.split(b"/"):
        seen = segment if not segment or PATH_WORDS.fullmatch(segment) else HIDDEN
        if seen != HIDDEN or segments[-1:] != [HIDDEN]:
            segments.append(seen)
    return b"/".join(segments)


def visible_gap(gap: bytes) -> bytes:
    core = gap.strip(b" ")
    if PUNCTUATION.fullmatch(core):
        return gap
    return b" " * gap.startswith(b" ") + HIDDEN + b" " * gap.endswith(b" ")


def visible_form(form) -> bytes:
    if not form["path"]:
        return form[0]
    query = b"?" + HIDDEN if form["query"] else b""
    return b'"' + (form["method"] or b"") + visible_path(form["path"]) + query


def reveal(forms, text: bytes) -> bytes:
    pieces, end = [], 0
    for form in forms.finditer(text):
        pieces += visible_gap(text[end:form.start()]), visible_form(form)
        end = form.end()
    return b"".join(pieces) + visible_gap(text[end:])


def reveal_sudo(body: bytes) -> bytes:
    """Поля sudo судятся по порядку: ENV= и доводы — чужой текст, в нём бывает и «USER=»."""
    continued = SUDO_CONTINUED.match(body)
    if continued:
        return continued[0] + b" " + HIDDEN
    before, command_mark, command = body.partition(b" ; COMMAND=")
    fields, env_mark, _ = before.partition(b" ; ENV=")
    program, space, _ = command.partition(b" ")
    return (reveal(SUDO, fields) + env_mark + HIDDEN * bool(env_mark)
            + command_mark + visible_path(program) + space + HIDDEN * bool(space))


def mask_line(name: str, line: bytes) -> bytes:
    head_form, forms = VIEWS[name]
    head = head_form.match(line)
    if not head:
        return HIDDEN if line else line
    body = line[head.end():]
    if name == "auth" and head["program"] == b"sudo":
        return head[0] + reveal_sudo(body)
    return head[0] + reveal(forms, body)


def mask(name: str, data: bytes) -> bytes:
    return b"\n".join(mask_line(name, line) for line in data.split(b"\n"))


def tail(path: str, lines: int) -> bytes:
    # O_NOFOLLOW: ссылку на месте журнала root не разворачивает (иначе дверь читала бы цель ссылки).
    # O_NONBLOCK и проверка вида: FIFO на месте журнала вешал бы root-процесс на открытии и чтении.
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as handle:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise OSError(errno.EINVAL, "не обычный файл")
        size = info.st_size
        start = max(0, size - WINDOW_BYTES)
        handle.seek(start)
        rows = handle.read().splitlines(keepends=True)
    if start:
        rows = rows[1:]  # первая строка окна обрезана
    return b"".join(rows[-lines:])


def main(argv) -> int:
    if argv == ["--список"]:
        for name, path in LOGS.items():
            print(name, path)
        return 0
    if not 1 <= len(argv) <= 2 or argv[0] not in LOGS:
        print(USAGE, file=sys.stderr)
        return 2
    count = argv[1] if len(argv) == 2 else str(DEFAULT_LINES)
    if not re.fullmatch(r"[1-9][0-9]{0,3}", count) or int(count) > MAX_LINES:
        print(USAGE, file=sys.stderr)
        return 2
    path = LOGS[argv[0]]
    try:
        data = tail(path, int(count))
    except FileNotFoundError:
        print(f"журнала нет на машине: {argv[0]} ({path})", file=sys.stderr)
        return 3
    except OSError as error:
        print(f"журнал {argv[0]} не прочитан: {error.strerror}", file=sys.stderr)
        return 4
    sys.stdout.buffer.write(mask(argv[0], data))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
