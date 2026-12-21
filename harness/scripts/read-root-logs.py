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
# auth.log несёт пароль, набранный в поле логина, и доводы sudo; nginx — ключи в строке запроса.
HIDDEN = "[скрыто]".encode()
USER_NAME = re.compile(rb"[a-z0-9._-]{1,32}")
QUERY_SECRET = re.compile(rb"([?&;][\w.-]*?(?:key|token|secret|pass|auth|sig)[\w.-]*=)[^&;\s\"']*", re.I)
BOT_TOKEN = re.compile(rb"(/bot\d+:)[\w-]+")
SUDO_ARGS = re.compile(rb"(COMMAND=\S+)[ \t][^\n]*")
LOGIN = re.compile(rb"((?:Failed password for invalid user|Failed password for|[Ii]nvalid user) )(.*?)(?=(?: from)? \S+ port \d)")


def _login(match) -> bytes:
    # Имя, похожее на имя пользователя, оставить: без него не видно, кого перебирают.
    name = match.group(2)
    return match.group(1) + (name if USER_NAME.fullmatch(name) else HIDDEN)


def mask(data: bytes) -> bytes:
    data = QUERY_SECRET.sub(lambda m: m.group(1) + HIDDEN, data)
    data = BOT_TOKEN.sub(lambda m: m.group(1) + HIDDEN, data)
    data = SUDO_ARGS.sub(lambda m: m.group(1) + b" " + HIDDEN, data)
    return LOGIN.sub(_login, data)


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
    sys.stdout.buffer.write(mask(data))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
