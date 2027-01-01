"""Что из журналов сессий можно показать на экране «Агенты», что закрыть, а что не показать вовсе.

В журнале лежит всё, что агент видел: содержимое файлов секретов, ключи в выводе, чужие письма. Правил три:
работа с секретом не показывается целиком (secret_work), значения из хранилища секретов вырезаются точным
сравнением (known_values), остальное закрывает общая маска панели. Резать можно только закрытое: половину
ключа не узнает никто.
"""
from __future__ import annotations

import base64
import copy
import functools
import json
import os
import posixpath
import re
import subprocess
import sys
from pathlib import Path
from urllib.parse import quote

import config
import neighbor
from agents_paths import COVERED, FROM_WORDS, HIDDEN_PATH, SIGN, Paths
from agents_paths import sign as _sign

PANEL = next(path for path in (Path(__file__).resolve().parents[depth] / place for depth, place in ((2, "harness/panel"), (2, "panel")))
             if path.is_dir())
SECRET_FILE = _sign("секрет")
# Хеш в команде git остаётся целым: его знаки уходят в запас, где их не примет за ключ ни один образец, и возвращаются последними.
ASIDE = str.maketrans("0123456789abcdef", "".join(map(chr, range(0xFDD2, 0xFDE2))))
BACK = {spare: letter for letter, spare in ASIDE.items()}
GIT_READS = (r"(?:show|log|diff|checkout|switch|cherry-pick|reset|rebase|merge|merge-base|rev-parse|rev-list|revert|branch|cat-file|ls-tree|worktree|tag"
             r"|format-patch|range-diff|restore|describe|blame|push|fetch)")
GIT_PLACE = re.compile(rf"\bgit\s+(?:-[Cc]\s+\S+\s+|--?[\w-]+(?:=\S+)?\s+){{0,6}}{GIT_READS}\b[^\n;|&]*(?:\s[\"']?\^?|\.\.)$"
                       r"|(?:^[-+ ]?\s*(?:tree|parent|object|index|Merge:|Updating|HEAD is now at)|\bcommit)\s+(?:[0-9a-f]{7,40}(?:\s+|\.\.)){0,8}$")
# Инструменты самого харнеса. Прочее — подключённые службы: почта, браузер, чужие документы.
OWN_TOOLS = frozenset({"Bash", "BashOutput", "Read", "Edit", "MultiEdit", "Write", "NotebookEdit", "Grep", "Glob", "LS", "Agent", "Task",
                       "SendMessage", "Monitor", "TaskStop", "TaskOutput", "KillShell", "ListAgents", "ToolSearch", "Skill", "TodoWrite"})
SECRET_NAME = r"[\w.-]*(?:\.(?:pem|p12|pfx|key|token|kdbx)|id_(?:rsa|ed25519|ecdsa))"
# Команда, чей вывод бывает секретом. Лишнее «скрыто» дешевле одного показанного ключа.
SECRET_WORK = re.compile(
    r"SECRETS_DIR|(?:^|[\s'\"=/(])(?:secrets?|секреты)/|/(?:secrets?|секреты)\b|\.ssh\b|\.gnupg\b"
    r"|\b(?:cd|pushd|ls|tree|find)\s+[\"']?\.?(?:secrets?|секреты)(?![\w.-])"
    r"|(?:^|[\s'\"=/(<])\.env(?:\.(?!example|sample|template|dist)\w+)*(?![\w.])|[/\s'\"][\w-]+\.env(?![\w.(])"
    r"|\.credentials|\bcredentials\.\w|\bsecrets?\.(?:ya?ml|json|toml|ini|txt)\b|service[_-]?account[\w-]*\.json|\.claude\.json"
    r"|\.netrc|\.pgpass|\.npmrc|\.git-credentials|запасной-(?:код|вход)|панель-(?:ключ|внутренний|сессии|токены)"
    r"|\.aws/|\.kube/|\.docker/config|\bgh/hosts|/etc/(?:shadow|gshadow|wireguard)|wp-config|\.(?:bash|zsh|psql|mysql)_history"
    r"|\bprintenv\b|(?:^|[;&|(\n])\s*(?:sudo\s+)?(?:set|export|history)\s*(?:$|[;&|)\n>])|[\s'\"(;&|]env\s*(?:$|[;&|)'\"\n>])"
    r"|\bprint\((?:dict\()?os\.environ\)|/proc/[^\s/]+/environ|\bdeclare\s+-\w*[xp]|\bexport\s+-p|\bdocker\s+inspect"
    r"|\bcompose\b[^\n;|&]*\sconfig\b|\bsystemctl\s+(?:show|cat)\b|\bgh\s+auth\b|\bgit\s+credential\b|\bpass\s+show\b"
    r"|\bvault\s+(?:kv|read)\b|\bop\s+(?:item|read)\b|\bgpg\b[^\n;|&]*\s(?:-d|--decrypt)\b|\bget\s+secrets?\b|secretsmanager|\bwg\s+show"
    r"|\b(?:cat|head|tail|less|more|base64|xxd|source)\b[^\n;|&]*\s[\"']?\$\{?\w*(?:secret|token|passw|cred|key_|_key)", re.I | re.M)
# Файл ключа по имени. Чтение ищется по всей строке команды и дорого, поэтому сперва — есть ли такое имя вообще.
KEY_FILE = re.compile(r"\.(?:pem|p12|pfx|key|token|kdbx)(?![\w.(])|id_(?:rsa|ed25519|ecdsa)")
KEY_READ = re.compile(rf"/{SECRET_NAME}(?![\w.])|\b(?:cat|head|tail|less|more|grep|cp|base64|xxd|od|openssl|source|jq)\b[^\n;|&]*\s{SECRET_NAME}(?![\w.(])")
PHONE = re.compile(r"(?<![\w.+-])(?:\+\d{1,3}|8|7)[\s(-]{0,2}\d{3}[\s)-]{0,2}\d{3}[\s-]?\d{2}[\s-]?\d{2}(?![\w-]|\.\d)")
# Слева — не продолжение слова; знак правки в начале строки словом не считается.
EDGE = r"(?:(?<![\w-])|(?<=^[+-]))"
# Строка тела ключа: косая черта рвёт её для общей маски на короткие куски.
BODY = re.compile(r"(?:(?<![\w+/=.-])|(?<=^[+-]))(?=[\w+/=]*[A-Z])(?=[\w+/=]*[a-z])(?=[\w+/=]*\d)[A-Za-z0-9+/]{40,}={0,2}(?![\w+/=.-])", re.M)
# Ключ короче предела общей маски; слитное имя из слов (TestCase2Handler) — не ключ.
RANDOM = re.compile(EDGE + r"(?=\w*[A-Za-z])(?=\w*\d)[A-Za-z0-9_]{20,}(?![\w-])", re.M)
# Перенос внутри значения: терминал и правка рвут длинное, во второй строке бывают отступ и знак правки.
BREAK = r"\s*\n[ \t]*[+-]?[ \t]*"
BREAKS, REST = re.compile(BREAK), re.compile(r"([ \t+-]*)([\w+/=-]{4,})")
TORN_ADDRESS = re.compile(rf"(?<!\w)[a-z][a-z0-9+.-]{{1,15}}://[^\s@/]{{0,200}}:[^\s@/]{{0,200}}{BREAK}[^\s@]{{1,200}}@\S*", re.I)
# Хеш git и отпечаток sha256 — смысл строки, а не ключ: девяти первых знаков хватает узнать коммит и не хватает войти.
DIGEST = re.compile(r"(?<![\w/+=-])([0-9a-f]{9})[0-9a-f]{31}(?:[0-9a-f]{24})?(?![\w/+=-])")
CARD = re.compile(EDGE + r"\d{4}([ -]?)\d{4}\1\d{4}\1\d{4}(?![\w-])", re.M)
# Частный ключ, от которого порция принесла только конец: последняя строка тела бывает в несколько знаков.
KEY_END = re.compile(r"(?:^[ \t+-]*[\w+/=]{1,100}[ \t]*\n){0,100}^[ \t+-]*-----END [A-Z ]{0,40}PRIVATE KEY(?: BLOCK)?-----", re.M)
JWT = re.compile(rf"(?<![A-Za-z0-9])eyJ[\w-]{{6,}}(?:\.(?:{BREAK})?[\w-]+|{BREAK}[\w.-]{{16,}}){{0,8}}")
# Секрет узнаётся по слову рядом. Слово одно на все записи, а запись — чем слово соединено со значением: знаком, ключом
# команды, тегом, столбцом таблицы, соседним полем value.
WORDS = (r"(?P<word>(?<!by)(?<!com)pass(?:w(?:or)?d|wd|phrase|code)?|pwd|парол[а-я]{0,3}|secret|credential|(?:api|access|private|auth|encryption|signing)[_-]?key"
         r"|token|токен|salt|psk|(?<![a-z])pin(?![a-z])|ключ[а-я]{0,2} (?:доступа|api|апи|шифрования|подписи|входа))")
VALUE = r"""(?P<value>\\"[^"\n]{3,200}\\"|b?"[^"\n]{3,200}"|b?'[^'\n]{3,200}'|`[^`\n]{3,200}`|[^\s"'`]{3,})"""
QUOTE = r"\\?[\"'`*]{0,2}"
ASSIGNED = re.compile(rf"({WORDS}(?:[_-]\w{{1,40}})?{QUOTE}\s{{0,3}}(?:=>|:=|[:=](?!=)|[=!]={{1,2}}(?=\s{{0,3}}[\"']))\s{{0,3}}(?:[>|][+-]?[ \t]*\n\s{{1,20}})?){VALUE}", re.I)
FLAG = re.compile(rf"((?<![\w-])--?[\w-]{{0,30}}{WORDS}[\w-]{{0,30}}[ \t]{{1,3}})(?!-){VALUE}", re.I)
FIELD = re.compile(rf"(\bname{QUOTE}\s{{0,3}}[:=]\s{{0,3}}{QUOTE}[\w.-]{{0,40}}{WORDS}[\w.-]{{0,40}}{QUOTE}\s{{0,3}},?[\s+-]{{0,40}}{QUOTE}value{QUOTE}\s{{0,3}}[:=]\s{{0,3}}){VALUE}", re.I)
TAG = re.compile(rf"(<[\w:.-]{{0,40}}{WORDS}[\w:.-]{{0,40}}>)(?P<value>[^<\n]{{3,400}})(?=</)", re.I)
COLUMN = re.compile(r"(^[ \t+-]*\|[^\n|]{0,80}(?P<word>парол|passw|pwd|secret|api[ _-]?key)[^\n|]{0,80}\|[ \t]*)(?P<value>[^\s|:-][^|\n]{2,200})", re.I | re.M)
QUOTED = re.compile(r"((?P<word>\bidentified\s+by|\bpassw(?:or)?d)\s{1,3})(?P<value>'[^'\n]{3,200}'|\"[^\"\n]{3,200}\")", re.I)
# В речи слово от значения отделяют другие слова: «пароль от базы — …». Русское значение от русской речи не отличить.
SPOKEN = re.compile(r"((?P<word>парол[а-я]{0,3})(?:[ \t]+[а-яё]{1,15}){0,3}(?:[ \t]*[:=—–-]|[ \t]+на)[ \t]*[\"'`«*]{0,2})(?P<value>(?=[^\sа-яё]*[a-z])[^\sа-яё\"'`»]{5,})", re.I)
SPOKEN_LATIN = re.compile(r"((?P<word>\bpass(?:word|wd|phrase|code)?)[ \t]+(?:is|to|was)[ \t]+)(?P<value>[\"'`][^\"'`\n]{3,200}[\"'`]|(?=\S*\d)\S{4,})", re.I)
BOTH = re.compile(r"((?:логин|login|user(?:name)?)\s{0,2}(?:/|и|and|,)\s{0,2}(?:парол[а-я]{0,3}|pass(?:word)?)\s{0,2}[:=—–-]\s{0,2})[^\n]{3,200}", re.I)
PLAIN_VALUE = re.compile(r"(?:str|int|bool|bytes|dict|list|None|True|False|null|true|false)\b\W*")
# Откуда кука взята, а не сама кука: вызов, поле.
TAKEN = re.compile(r"[A-Za-z_]\w*(?:\.\w+)+[\[(][\w.\[\](),:]*|[A-Za-z_]\w*\([\w.]*\)?[),:;]*")
WHOLE = r"(?:'[^'\n]*'|\"[^\"\n]*\"|\S+)"
LOGIN = re.compile(rf"((?:^|\s)(?:-u|--user|--proxy-user)[ =]?[\"']?)[^\s:\"'+%]+:[^\s\"']+|(\bsshpass\s+-p\s*){WHOLE}|(\bmysql(?:dump)?\b[^\n|;]{{0,200}}?\s-p)\S+"
                   rf"|(\blogin\b[^\n|;]{{0,200}}?\s-p\s*){WHOLE}|(\bredis-cli\b[^\n|;]{{0,200}}?\s-a\s*){WHOLE}|([\w.-]+:)[^\s\"':]+(?=[\"']?\s*\|\s*(?:sudo\s+)?chpasswd)")
# Кука закрывается до конца строки: входом бывает любая из пар.
COOKIE = re.compile(rf"(\bcookies?{QUOTE}\s{{0,2}}[:=](?!=)\s{{0,2}})(?P<value>[^\n]{{3,}})", re.I)
COOKIE_SENT = re.compile(rf"(\bcurl\b[^\n|;]{{0,400}}?\s(?:-b|--cookie)[ =]?){WHOLE}|(^\S+\t(?:TRUE|FALSE)\t\S+\t(?:TRUE|FALSE)\t\d+\t\S+\t)\S+", re.M)
SCHEME = re.compile(r"(authorization\W{1,6}(?:bearer|basic|token|digest|apikey|bot)\s+)[^\s\"'\\]{3,}", re.I)
QUERY = re.compile(r"([?&](?:sig|signature|key|code|state|auth|sid|session|hash|jwt)=)[^\s&#\"'<>]{4,}", re.I)
GREP_LINE = re.compile(r"^([^\s:]{1,200}?)(?::|-\d+-).*$", re.M)
SECTION = re.compile(r"^(?=diff --git |==> [^\n]{1,300} <==$)", re.M)
SPARE_CODE = re.compile(EDGE + r"[A-HJ-NP-Za-hj-np-z2-9]{5}(?:-[A-HJ-NP-Za-hj-np-z2-9]{5}){4}(?![\w-])", re.M)      # вид — harness/panel/login.py
ABSOLUTE = re.compile(r"(?<![\w/.~-])/[\w.@+-]+(?:/[\w.@+-]+)*")
KNOWN_MIN = 6
TAIL_PARTS = 3


class Blind(Exception):
    """Хранилище секретов не прочитано: что вырезать, неизвестно, и показывать нельзя ничего."""


def known_values() -> set:
    """Точные значения всех хранилищ секретов машины — тот же набор, что ищут ворота в журналах."""
    judge = neighbor.модуль("check-secret-in-logs")
    if reason := judge.слепота():
        raise Blind(reason)
    values, blind = judge.искомые_логов(judge.окружение_продукта(), judge.ЛОГИ, judge.ПАСПОРТ, judge.КОНФИГ)
    if blind:
        raise Blind(f"не прочитано источников: {len(blind)}")
    owner = str(config.конфиг().get("TG_CHAT_ID") or "")
    return {form for value in {*values, owner} if len(value) >= KNOWN_MIN for form in judge.формы.записи_пароля(value)}


def secret_work(tool: str, asked: dict, place: str = "") -> bool:
    """Читала ли работа секрет. place — каталог, где она шла: `cat token` в каталоге секретов пути не называет."""
    words = [str(asked.get(key) or "") for key in ("command", "file_path", "notebook_path", "path", "pattern", "glob")]
    named = [f" {word} " for word in (*words, f"{place}/") if word]
    places = _places_now()
    if any(_leads_to_secret(path, places) for word in named for path in ABSOLUTE.findall(word)):
        return True
    return any(SECRET_WORK.search(word) or KEY_FILE.search(word) and KEY_READ.search(word) or any(place in word for place in places) for word in named)


@functools.lru_cache(maxsize=16384)
def _leads_to_secret(path: str, places: tuple) -> bool:
    """Ссылка с обычным именем, ведущая в хранилище."""
    try:
        real = os.path.realpath(path)
    except (OSError, ValueError):
        return False
    return real != path and any(real == place or real.startswith(f"{place}/") for place in places)


def secret_names() -> set:
    """Имена файлов хранилища: имя само бывает ключом. Слово из одних букв и имя, которое есть и в коде проекта, ключом не
    служат, а закрыть их — исказить код."""
    folder = str(config.конфиг().get("SECRETS_DIR") or "")
    names = {name for name in map(os.path.basename, {*_places_now()} - {folder}) if len(name) >= KNOWN_MIN and not name.isalpha()}
    if not names:
        return names
    listed = subprocess.run(["git", "-c", "core.quotepath=false", "-C",str(config.конфиг().get("PROJECT_DIR") or "."), "ls-files", "-z"], capture_output=True, check=False, timeout=60)
    return names - {os.path.basename(path) for path in listed.stdout.decode("utf-8", "replace").split("\0")}


@functools.lru_cache(maxsize=4096)
def _secret_file(name: str) -> bool:
    return secret_work("Edit", {"file_path": f"./{name}"})


def _without_files(text: str) -> str:
    """Команда файла секрета не назвала, а вывод его несёт: git diff и git show по всему дереву, head по маске."""
    if "diff --git " not in text and "==> " not in text:
        return text
    return "".join(part if not SECTION.match(part) or not any(map(_secret_file, part.partition("\n")[0].split()[1:])) else SECRET_FILE + "\n"
                   for part in SECTION.split(text))


def heard(output: str) -> set:
    """Значения из скрытого вывода: дальше по ленте их повторяют словами, и ни пути, ни слова рядом там уже нет."""
    found = {row["value"].strip("\\\"'`,;") for row in ASSIGNED.finditer(output) if _assigned(row) != row[0]}
    alone = output.strip()
    if re.fullmatch(r"(?=\S*[^a-zа-яё])(?=\S*[^\W\d_])[^\s/]{8,400}", alone):
        found.add(alone)
    return {value for value in found if len(value) >= KNOWN_MIN and not value.isdecimal()}


@functools.cache
def _secret_places(*_places) -> tuple:
    """Каталог секретов и файлы секретов, которые установка держит вне его. Настройки читаются с диска, а команд в одном
    журнале тысячи; доводы — чтобы другой стенд не получил прежний ответ."""
    judge = neighbor.модуль("check-secret-in-logs")
    return tuple(filter(None, (str(config.конфиг().get("SECRETS_DIR") or ""), *map(str, judge.пути_секретов(judge.ПАСПОРТ, judge.КОНФИГ)))))


def _places_now() -> tuple:
    return _secret_places(os.environ.get("SECRETS_DIR"), os.environ.get("HARNESS_INSTALL_CONF"))


def _written(value: str) -> set:
    """Одно значение во всех записях, в которых его печатают: в JSON, в адресе, в base64 с любого места, шестнадцатерично."""
    raw, forms = value.encode(), {value, json.dumps(value)[1:-1], json.dumps(value, ensure_ascii=False)[1:-1], quote(value, safe="")}
    forms |= {"".join(f"%{byte:02{case}}" for byte in raw) for case in "xX"} | {raw.hex()}
    for shift in range(3):
        # Крайние знаки base64 зависят от соседних байтов: сравнивается то, что от них не зависит.
        packed = base64.b64encode(bytes(shift) + raw).decode()[(0, 2, 3)[shift]:(shift + len(raw)) * 8 // 6]
        forms |= {packed, packed.replace("+", "-").replace("/", "_")}
    return {form for form in forms if len(form) >= KNOWN_MIN}


def _render(text: str) -> str:
    import overview
    return SIGN.sub(lambda found: overview.bracketed(found[1]), text).translate(BACK)


class Mask:
    """Маска одного прохода: набор значений и имена учёток читаются один раз."""

    def __init__(self, known: set | None = None):
        # Только здесь: модули панели тяжелы, а живой карте маска нужна лишь на новое имя.
        if str(PANEL) not in sys.path:
            sys.path.append(str(PANEL))
        import letters
        import overview
        # Пути к этому шагу уже рассудил Paths.
        self._cover, self._clean, self._private = letters.cover, overview.cleaner(_sign, lambda found: found[0]), letters.PRIVATE
        # Длинные первыми: значение внутри другого не оставит хвост. Поиск строкой: образец из сотен записей вдесятеро дороже.
        self._known = sorted({form for value in known or () for form in _written(value)}, key=len, reverse=True)
        # Без границ слова: имя стоит и внутри другого — у запасной копии, у снимка с приставкой.
        names = "|".join(map(re.escape, sorted(secret_names(), key=len, reverse=True)))
        self._names = re.compile(names) if names else None
        project = str(config.конфиг().get("PROJECT_DIR") or "").rstrip("/")
        starter = str(config.katalog_paketa())
        self._paths = Paths((project, starter), re.sub(r"[^a-zA-Z0-9]", "-", project), _secret_file)
        roots = [rf"{re.escape(project)}/\.claude/worktrees/[\w.-]+", re.escape(project)] if project else []
        self._roots = re.compile(rf"(?<![\w/.-])(?:{'|'.join([*roots, *([re.escape(starter)] if starter else [])])})(?:/|(?![\w.-]))") if roots else None

    def learned(self, values: set) -> "Mask":
        """Та же маска, знающая ещё и эти значения: одной ленте они свои, соседним — чужие."""
        more = copy.copy(self)
        more._known = sorted({*self._known, *(form for value in values for form in _written(value))}, key=len, reverse=True)
        return more

    def _from_root(self, text: str) -> str:
        """Пути проекта — от его корня; сам корень — точка, чтобы `cd <корень>` осталась командой."""
        def short(found: re.Match) -> str:
            return "" if found[0].endswith("/") and re.match(r"[\w.@{$*~+-]", text[found.end():found.end() + 1]) else "."
        return self._roots.sub(short, text) if self._roots else text

    def _exact(self, text: str) -> str:
        """То, что узнаётся только целиком, — до разреза."""
        text = self._private.sub(COVERED, _without_files(text))
        text = self._names.sub(HIDDEN_PATH, text) if self._names else text
        flat = BREAKS.sub("", text)
        # Знак правки в начале строки перенос съедает: значение, начатое с него, видно только в самом тексте.
        for form in [form for form in self._known if form in flat or form[0] in "+-" and form in text]:
            text = re.sub(f"(?:{BREAK})?".join(map(re.escape, form)), COVERED, text)
        return text

    def _formed(self, text: str) -> str:
        return _render(self._covered(text))

    def _covered(self, text: str) -> str:
        text = GREP_LINE.sub(lambda line: SECRET_FILE if _secret_file(line[1]) else line[0], text)
        text = self._from_root(text)
        lowered = text.lower()
        for signs, sample, cover in BY_SIGN:
            if any(sign in lowered for sign in signs):
                text = sample.sub(cover, text)
        # Тело ключа само с косыми чертами: оно закрывается раньше путей, иначе суд путей разорвал бы его на куски.
        text = self._paths.text(DIGEST.sub(_digest, BODY.sub(_body, SPARE_CODE.sub(COVERED, text))))
        text = PHONE.sub(_sign("телефон"), CARD.sub(_sign("карта"), RANDOM.sub(_random, text)))
        return _torn(self._cover(text, self._clean, _sign))

    def text(self, value) -> str:
        return self._formed(self._exact(str(value)))

    def edit(self, value: str) -> tuple[str, str]:
        """(закрытая правка, чем она отличается от настоящей): правку копируют, и расхождение должно быть названо."""
        text = self._covered(self._exact(value))
        hidden, rooted = len(SIGN.findall(text)), self._roots and self._roots.search(value)
        return _render(text), "; ".join([f"скрыто мест: {hidden}"] * bool(hidden) + ["пути показаны от корня проекта"] * bool(rooted))

    def cut(self, value, limit: int) -> tuple[str, int]:
        """(закрытый текст, сколько знаков вырезано). Длинное — начало и конец: итог команды стоит в конце."""
        text = self._exact(str(value))
        if len(text) <= limit:
            return self._formed(text), 0
        start, tail = head(text, limit * 3 // 4), _tail(text, limit // 4)
        # Слово о пароле могло остаться строкой выше разреза: она закрывается вместе с концом и не показывается.
        before = text[:len(text) - len(tail)].rstrip("\n").rsplit("\n", 1)[-1][-200:] if tail else ""
        shown = self._formed(f"{before}\n{tail}").partition("\n")[2] if tail else ""
        gone = len(text) - len(start) - len(tail)
        return self._formed(start) + f"\n… вырезано {gone} знаков …\n" + shown, gone

    def path(self, value: str) -> str:
        """Имя файла: внутри проекта — от корня, чужого дома и проекта — хвостом без двух первых звеньев, файл секрета — без имени."""
        value = str(value)
        if secret_work("Read", {"file_path": value}):
            return _render(HIDDEN_PATH)
        inside = self._from_root(value)
        if not self._paths.foreign(posixpath.normpath(inside)):
            return self.text(inside)
        parts = inside.strip("/").split("/")
        return _render(HIDDEN_PATH) + "/" + self.text("/".join(parts[min(2, len(parts) - 1):][-TAIL_PARTS:]))


def _digest(found: re.Match) -> str:
    """Хеш коммита в команде git и в её выводе — целиком: значения хранилища вырезаны раньше. В прочих местах — начало."""
    line = found.string[max(found.string.rfind("\n", 0, found.start()) + 1, found.start() - 400):found.start()]
    usual = len(found[0]) == 40 and found.string[found.end():found.end() + 1] != "@" and GIT_PLACE.search(line)
    return found[0].translate(ASIDE) if usual else found[1] + _sign("хеш")


def _body(found: re.Match) -> str:
    """Длинный путь без точек и дефисов похож на строку ключа, но каждое его звено — из слов."""
    return found[0] if "/" in found[0] and not any(FROM_WORDS.sub("", part) for part in found[0].split("/")) else COVERED


def _random(found: re.Match) -> str:
    return COVERED if FROM_WORDS.sub("", found[0]) else found[0]


def _after(found: re.Match) -> str:
    """Слово перед значением остаётся, значение закрыто."""
    return next(filter(None, found.groups())) + COVERED


def _assigned(found: re.Match) -> str:
    """Число — счёт токенов, а не ключ; паролем оно бывает. Тип и пустое значение в коде — не секрет."""
    value, is_password = found["value"].strip("\\\"'`"), found["word"].lower().startswith(("passw", "passc", "pwd", "pin", "парол"))
    return found[0] if PLAIN_VALUE.fullmatch(value) or not is_password and re.fullmatch(r"[\d.,:;%)}\]]+", value) else found[1] + COVERED


def _cookie(found: re.Match) -> str:
    return found[0] if PLAIN_VALUE.match(found["value"]) or TAKEN.match(found["value"]) else found[1] + COVERED


# Образец дорог, а его слово есть не во всяком тексте: сперва ищется слово.
SIGNS = ("pass", "pwd", "парол", "secret", "credential", "key", "token", "токен", "salt", "psk", "pin", "ключ")
BY_SIGN = (
    (("-----end",), KEY_END, COVERED),
    (("eyj",), JWT, COVERED),
    (("://",), TORN_ADDRESS, _sign("адрес")),
    (("логин", "login", "user"), BOTH, _after),
    (("cookie",), COOKIE, _cookie),
    (("curl", "\ttrue\t", "\tfalse\t"), COOKIE_SENT, _after),
    (("authorization",), SCHEME, _after),
    (("value",), FIELD, _assigned),
    (SIGNS, ASSIGNED, _assigned),
    (("-",), FLAG, _assigned),
    ((">",), TAG, _assigned),
    (("|",), COLUMN, _assigned),
    (("identified", "passw"), QUOTED, _assigned),
    (("парол",), SPOKEN, _assigned),
    (("pass",), SPOKEN_LATIN, _assigned),
    (("?", "&"), QUERY, _after),
    (("-u", "user", "sshpass", "mysql", "login", "redis-cli", "chpasswd"), LOGIN, _after),
)


def _torn(text: str) -> str:
    """Ключ разорван концом строки: начало узнано по примете, остаток на следующей строке приметы не несёт."""
    lines = text.split("\n")
    for number in range(1, len(lines)):
        rest = REST.match(lines[number]) if lines[number - 1].rstrip().endswith(COVERED) else None
        if rest and any(map(str.isdigit, rest[2])) and any(map(str.isalpha, rest[2])):
            lines[number] = rest[1] + COVERED + lines[number][rest.end():]
    return "\n".join(lines)


def head(text: str, size: int) -> str:
    """Начало до целого слова; слово длиннее начала не показывается вовсе."""
    piece = text[:size]
    return piece if len(text) <= size or text[size:size + 1].isspace() else piece[:max(piece.rfind(" "), piece.rfind("\n"), 0)]


def _tail(text: str, size: int) -> str:
    """Конец с целой строки, а в однострочном — с целого слова."""
    piece = text[-size:]
    at = piece.find("\n")
    at = at if at >= 0 else piece.find(" ")
    return piece[at + 1:] if at >= 0 else ""
