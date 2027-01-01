"""Какие пути видны на экране «Агенты»: все, кроме запретных.

Код и команды стоят на путях, и закрытый путь искажает правку. Поэтому перечислено запретное: хранилище секретов, файлы
ключей, учётные данные, чужие дома и проекты. Сомнительно только имя — закрыто имя, путь остаётся. Что секрет, судит
agents_mask.secret_work, сюда он приходит доводом.
"""
from __future__ import annotations

import functools
import os
import posixpath
import re
from pathlib import Path
from urllib.parse import unquote

import config

# Пометка по ходу работы — одно слово между знаками, которых в тексте не бывает: следующий образец её не разорвёт и за
# слово показанного не примет. Словами она становится последним шагом.
OPEN, CLOSE = "\ufdd0", "\ufdd1"
SIGN = re.compile(f"{OPEN}(\\w+){CLOSE}")


def sign(kind: str) -> str:
    return f"{OPEN}{'путь' if kind == 'файл' else kind}{CLOSE}"


COVERED, HIDDEN_PATH = sign("ключ"), sign("путь")
# Слово с путём судится целиком, вместе с подстановками: `/home/{user}/x`, `$(dirname /a/b)/c`, `\/home\/x`.
WORD = re.compile(r"""(?:\$\([^()\n]{0,120}\)|\$?\{[^{}\s"/]{1,80}\}|<[\w-]{1,40}>|\\[/ ]|[^\s"'`<>|;,=:&?#()\\])+""")
# В выводе JSON перенос строки — два знака, и без них путь после него начинался бы буквой «n».
WORD_OR_BREAK = re.compile(rf"\\[nrt]|{WORD.pattern}")
LEAD, TRAIL =re.compile(r"(?:-[A-Za-z](?=/)|[-+@!*\[({])*"), re.compile(r"[*)\]}.!…»]*$")
OWN_HOME = re.compile(r"^(?:~(?=/|$)|\$HOME\b|\$\{HOME\}|\{(?:Path\.home\(\)|home|HOME)\})")
NAMED_HOME = re.compile(r"(?:^|[^\w])~[A-Za-z_]")
# Первое звено настоящего диска; с другого начинается адрес страницы.
DISK = frozenset("bin sbin usr etc tmp proc dev lib lib64 run sys var opt home root srv mnt media data boot snap Users".split())
# За этими каталогами стоит имя хозяина или проекта. Своё известно, остальное — чужое.
OWNED = re.compile(r"(?:^|/)(home|Users|srv|var/www)/(?=[^/])")
ROOT_HOME = re.compile(r"(?:/|(?:\.\./)+)root/")
PAGE = re.compile(r"/(?:api|puls|static|assets|v\d+)/")
ORDINARY = re.compile(r"\w[\w.-]*")
SECRET_PART = re.compile(r"(?:^|[._-])(?:tokens?|secrets?|passwords?|credentials?|creds|keys?|парол\w*|секрет\w*|ключ\w*|токен\w*)(?=$|[._-])", re.I)
SECRET_VARIABLE = re.compile(r"(?:\$\{?|\{)[\w.()]*(?:secret|секрет)[\w.()]*\}?/", re.I)
CODE_FILE = re.compile(r"\.(?:py|sh|[cm]?[jt]sx?|css|html|vue|svelte|sql|go|rs|rb|php|md)$")
# Путь к секрету, собранный из частей: имя файла стоит отдельной строкой и само на путь не похоже.
_FOLDER = r"""(?:["'](?:[^"'\s]{0,200}/)?[\w.-]{0,40}(?:secrets?|секреты|\.ssh|\.gnupg)/?["']|\b\w{0,40}secrets?_(?:dir|root|path)\b)"""
_PIECE = r"""[bfr]?(?:"[^"\n]{1,200}"|'[^'\n]{1,200}')"""
IN_PARTS = re.compile(rf"""({_FOLDER}\)?\s{{0,3}}/\s{{0,3}}|\b(?:join|joinpath|Path)\([^()\n]{{0,200}}?{_FOLDER}\s{{0,3}},\s{{0,3}}){_PIECE}(?:\s{{0,3}}[/,]\s{{0,3}}{_PIECE})*""", re.I)
UUID = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}(?:\.\w{1,8})?", re.I)
# Номер помощника и временный каталог mktemp — случайные знаки, но входа не дают.
NUMBERED = re.compile(r"(?:worktree-)?agent-a[0-9a-f]{16}(?:\.[\w.]{1,12})?|tmp\.\w{6,12}")
# За таким звеном адреса страницы стоит пропуск, и бывает он короче любого предела.
PASS_AHEAD = re.compile(r"(?:web)?hooks?|services|bot|invites?|reset|verify|confirm|activate|share|unsubscribe|magic|callback|tokens?|keys?|auth|login", re.I)
PASS = re.compile(r"(?=.*[\dA-Z])[\w.~-]{5,}")
# В настройках сайтов окончание вроде .dev или .me — сайт; в прочих путях это чаще кусок имени файла.
SITES_PLACE = re.compile(r"nginx|letsencrypt|apache|httpd|caddy|certbot|vhost|sites|ssl|cert", re.I)
SURE_ZONES = r"(?:ru|рф|su|com|net|org)"
# Слитное имя из слов и чисел (TestCase2Handler) — не ключ.
FROM_WORDS = re.compile(r"[A-Z]?[a-z]{2,}|[A-Z]{2,}(?![a-z])|\d+|_+(?:[A-Za-z](?=_))?")
NAME_MAX, PASS_MAX, LOOSE_MAX = 10, 8, 5


def home() -> str:
    return str(Path.home())


def _inside(place: str) -> set:
    try:
        return set(os.listdir(place))
    except OSError:
        return set()


@functools.cache
def neighbours() -> tuple:
    """(проекты, хозяева домов), которые стоят на этой машине рядом с нашим."""
    own = {os.path.basename(str(place).rstrip("/")) for place in (config.конфиг().get("PROJECT_DIR") or "", config.katalog_paketa())}
    projects = {name for name in (_inside("/var/www") | _inside("/srv")) - own if len(name) > 3 and name not in ("html", "lost+found")}
    return frozenset(projects), frozenset(_inside("/home") - {os.path.basename(home())})


def _random_name(name: str, page: bool) -> bool:
    """Имя, похожее на ключ. В адресе страницы случайное звено — пропуск чаще, чем имя файла, и предел там короче."""
    if UUID.fullmatch(name):
        return page
    if NUMBERED.fullmatch(name):
        return False
    mixed = [piece for piece in re.findall(r"[A-Za-z0-9]+", SIGN.sub("", name)) if not piece.isdigit() and not piece.isalpha()]
    loose = [(len(piece), len(FROM_WORDS.sub("", piece))) for piece in mixed]
    return any(size >= (PASS_MAX if page else NAME_MAX) and left for size, left in loose) or sum(left for _, left in loose) >= LOOSE_MAX


class Paths:
    """own — свои каталоги: проект, пакет; dashed — этот проект в именах каталогов /tmp/claude-*; secret — судья секретов."""

    def __init__(self, own: tuple, dashed: str, secret):
        import letters
        self._home, self._own, self._dashed, self._secret = home(), (home(), *filter(None, own)), dashed, secret
        projects, self._people = neighbours()
        names = "|".join(map(re.escape, sorted(projects, key=len, reverse=True)))
        self._project = re.compile(rf"(?:^|[._-])(?:{names})(?=$|[._-])" if names else r"(?!)", re.I)
        self._site, self._any_site = (re.compile(rf"(?:[\w-]+\.)+{zones}(?=\.|$)", re.I) for zones in (SURE_ZONES, letters.ZONES))
        self._shown = functools.lru_cache(maxsize=16384)(self._judged)

    def text(self, text: str) -> str:
        text = IN_PARTS.sub(lambda found: found[1] + HIDDEN_PATH, text)
        if "/" not in text and "%2" not in text:
            return text
        return WORD_OR_BREAK.sub(lambda found: self._shown(found[0]) if "/" in found[0] or "%2" in found[0] else found[0], text)

    def foreign(self, path: str) -> bool:
        """Чужой дом или проект."""
        if ROOT_HOME.match(path) and not self._is_own(path):
            return True
        for found in OWNED.finditer(path):
            before = path[:found.start()]
            if path.startswith("/"):
                rooted = not PAGE.match(path)
            else:                               # `home/ivan/x` из архива и диффа — и `home/page.tsx` из кода
                rooted = before and not any(map(ORDINARY.fullmatch, before.split("/"))) or found[1] == "var/www" or path[found.end():].split("/")[0] in self._people
            if rooted and not self._is_own("/" + path[found.start():].lstrip("/")):
                return True
        return False

    def _is_own(self, path: str) -> bool:
        return any(f"{path}/".startswith(f"{place}/") for place in self._own)

    def _judged(self, word: str) -> str:
        """Запретное закрыто целиком, сомнительное имя — только само. Знаки правки и разметки вокруг пути остаются."""
        lead = LEAD.match(word)[0]
        trail = TRAIL.search(word[len(lead):])[0]
        core = word[len(lead):len(word) - len(trail)]
        encoded = "%2f" in core.lower()
        plain = re.sub(r"/{2,}", "/", (unquote(core) if encoded else core).replace("\\/", "/").replace("\\ ", " "))
        if not plain.strip("/."):
            return word
        path = posixpath.normpath(OWN_HOME.sub(lambda _: self._home, plain))
        # В `s/\/home\/x/y/` простая черта делит команду, а путь стоит на экранированных.
        escaped = [part.replace("\\/", "/") for part in re.split(r"(?<!\\)/", core)] if "\\/" in core else []
        if self._forbidden(plain, path) or any(self._forbidden(part, posixpath.normpath(part)) for part in escaped if "/" in part):
            return lead + HIDDEN_PATH + trail
        names = (plain if encoded else core).split("/")
        made = self._names(names, path)
        if encoded:
            return word if made == names else lead + HIDDEN_PATH + trail
        return lead + "/".join(made) + trail

    def _forbidden(self, plain: str, path: str) -> bool:
        if self._secret(plain) or self._secret(path) or SECRET_VARIABLE.search(plain) or NAMED_HOME.search(plain) or self.foreign(path):
            return True
        if plain.startswith("$(") and any("/" in part and self._forbidden(part, posixpath.normpath(part)) for part in WORD.findall(plain[2:plain.find(")")])):
            return True
        parts = path.strip("/").split("/")
        return path.startswith("/") and parts[0] in DISK and not CODE_FILE.search(path) and any(map(SECRET_PART.search, parts))

    def _names(self, names: list, path: str) -> list:
        page = path.startswith("/") and path.split("/")[1] not in DISK
        sites = self._any_site if SITES_PLACE.search(path) else self._site
        made, ahead = [], False
        for number, name in enumerate(names):
            bare = name.rstrip("\\")
            stranger = number and bare.startswith("-") and not (self._dashed and bare.startswith(self._dashed))
            last_secret = number == len(names) - 1 and not CODE_FILE.search(bare) and SECRET_PART.search(bare) and "." in bare.strip(".")
            if _random_name(bare, page) or page and ahead and PASS.fullmatch(bare):
                name = COVERED
            elif stranger or last_secret or self._project.search(bare) or sites.match(bare):
                name = HIDDEN_PATH
            made.append(name)
            ahead = ahead or bool(PASS_AHEAD.fullmatch(bare))
        return made
