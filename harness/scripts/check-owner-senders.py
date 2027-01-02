#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Гейт отправителей владельцу: правило канала держит КОД, а не внимание.

БОЛЬНОЙ СЛУЧАЙ 17.10.2026. Владелец о сообщениях при лимите подписки: «надо
проверить чтобы все механизмы этому следовали принципу, а то хук или демон что
там, дёргает и дёргает какого то хрена, хотя известно что лимит». Правило
поставили одной дверью (`scripts/tg_send.sh`), и в ту же смену ДВА ревью нашли,
что дверь обходят: три демона при любом её отказе уходили в прямой `curl` к Bot
API, а четвёртый делает это до сих пор — законно, как запасной путь на случай
мёртвой двери.

Отправителей владельцу 24. Правило, записанное у каждого, держится вниманием:
новый демон о нём просто не узнает ([[a-rule-covering-one-path-of-two]]).
Поэтому список — ХРАПОВИК В ДАННЫХ (`harness/config/owner-senders.yaml`):
стоящие пути названы с причиной, а НОВЫЙ краснит гейт. Потолок опускается, а не
поднимается.

Судятся два списка, и это РАЗНЫЕ вопросы:
  * кто ходит к Bot API напрямую (мимо двери);
  * кто вправе звать дверь с ключом «--несмотря-на-лимит», то есть говорить,
    пока лимит держится. Владелец разрешил ровно смену сессии.

Третий вопрос (25.10.2026, слово владельца: «сторож гигиены шлёт сообщение
только мне, и что мне делать с этими сообщениями?»): за вестью сторожа стоит
работа или она законно «только владельцу». Раздел `model_task` данных называет
по КЛЮЧАМ, что делает каждый отправитель (card / kick / board / owner-only /
debt), и сверяется с кодом в обе стороны. Долг (`debt`) только убывает.

Четвёртый вопрос (спека «служебное под капот», §7 п. 2): каждый зов двери несёт
`--вид`, вид есть в channel-kinds.yaml и заявлен в `model_task` файла — иначе
дверь прячет весть демона под капот, и авария молчит. Заявленный вид обязан быть в
зовах файла: иначе авария ушла из кода, а данные о ней лгут. Зовы без вида — долг по файлам (`vid_debt`,
`vid_debt_max`), он равен факту и только убывает. Опись: `--опись`.

Пятый вопрос: что уходит под капот. Каждый такой зов назван в `hood_calls` куском
своего текста: авария, переписанная в служебное, иначе прошла бы молча.

Прогон:
    python3 scripts/check-owner-senders.py            # 1 — есть незаявленный
    python3 scripts/check-owner-senders.py --selftest
"""
from __future__ import annotations

import pathlib
import re
import subprocess
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent / "lib"))
import demon_parts  # noqa: E402
from roots import project_root  # noqa: E402

КОРЕНЬ = project_root(pathlib.Path(__file__).resolve().parent.parent)
ДАННЫЕ = КОРЕНЬ / "harness" / "config" / "owner-senders.yaml"

# Прямой разговор с Bot API: адрес или вызов метода отправки. Имя метода без
# адреса тоже признак — токен может лежать в переменной.
ПРЯМОЙ_API = re.compile(r"api\.telegram\.org|/sendMessage|/sendDocument|/sendPhoto")
КЛЮЧ_ЛИМИТА = "--несмотря-на-лимит"
# Где искать: код харнеса. Данные и документы не отправители.
КАТАЛОГИ = ("scripts", "harness")
РАСШИРЕНИЯ = (".py", ".sh")

# Зов двери канала: по нему файл считается отправителем владельцу.
ЗОВ_ДВЕРИ = re.compile(r"tg_send|channel_send")
# Ключ тревоги, заведённый (--task/--задача/--key) и снятый (--resolve) в коде.
# Литерал кончается там, где кончается класс знаков ключа: «dead:$NAME» даёт
# префикс «dead:», и он сверяется с записью вида «dead:*».
ПОДНЯТЬ_КЛЮЧ = re.compile(r"(?:--task|--задача|--key)[ \t=]+[\"']?([a-z0-9][a-z0-9:._-]*)")
СНЯТЬ_КЛЮЧ = re.compile(r"--resolve[ \t=]+[\"']?([a-z0-9][a-z0-9:._-]*)")
ВИДЫ_ЗАПИСИ = ("card", "kick", "board", "owner-only", "debt")
МАСКА_ПРОБ_ПО_УМОЛЧАНИЮ = r"(^|/)test_|selftest"


class ОтказGit(Exception):
    """git не ответил. Пустой список файлов и «нарушителей нет» — разные
    факты, и второй печатался за первый."""


def _данные(путь: pathlib.Path) -> dict:
    import yaml_fast
    return yaml_fast.load_unique(путь.read_text(encoding="utf-8")) or {}


def файлы_кода(корень: pathlib.Path) -> list[pathlib.Path]:
    """Код харнеса по описи git: учтённое и ещё не добавленное, без скрытого.

    Обход подхватил бы копии и сборки — их скрывает .gitignore. Не добавленное
    судится: раскладка на свежей копии файлы не коммитит, и только учтённое
    видело её отправителей «вне гита», а новый отправитель до `git add` прятался.
    """
    # core.quotepath=false: иначе кириллические имена придут экранированными
    # байтами, и путь из данных с ними не совпадёт.
    готово = subprocess.run(["git", "-C", str(корень), "-c", "core.quotepath=false",
                             "ls-files", "--cached", "--others", "--exclude-standard",
                             *КАТАЛОГИ],
                            capture_output=True, text=True)
    if готово.returncode != 0:
        # «Не прочитали» ≠ «пусто»: пустой список шёл в приговор «чисто» —
        # гейт зеленел на отказе git (индекс занят соседним коммитом), и так он
        # дважды 17.10.2026 не заметил нарушителя, которого нашёл на третий раз
        # ([[command-failure-read-as-empty]], [[a-gate-alive-with-empty-data]]).
        raise ОтказGit(f"git ls-files: код {готово.returncode}, "
                       f"{готово.stderr.strip()[:120]}")
    пути = [корень / строка for строка in готово.stdout.splitlines() if строка.strip()]
    return [п for п in пути if п.suffix in РАСШИРЕНИЯ and п.is_file()]


def _тексты(корень: pathlib.Path) -> dict[str, str]:
    # Части демона — один отправитель: ключ заводит одна часть, снимает другая.
    return demon_parts.fold({str(файл.relative_to(корень)): файл.read_text(encoding="utf-8", errors="replace")
                             for файл in файлы_кода(корень)})


def нарушители(корень: pathlib.Path, данные: dict) -> tuple[list, list]:
    """(незаявленные прямые пути, незаявленные ключи лимита)."""
    прямые = set(данные.get("pryamoj_api") or {})
    проба = re.compile(данные.get("probe_mask") or МАСКА_ПРОБ_ПО_УМОЛЧАНИЮ)
    ключи = set(данные.get("nesmotrya_na_limit") or {})
    тексты = _тексты(корень)
    чужие_api = [имя for имя, текст in тексты.items()
                 if имя not in прямые and not проба.search(имя) and ПРЯМОЙ_API.search(текст)]
    чужие_ключи = [имя for имя, текст in тексты.items()
                   if имя not in ключи and КЛЮЧ_ЛИМИТА in текст]
    return sorted(чужие_api), sorted(чужие_ключи)


def мёртвые_заявки(корень: pathlib.Path, данные: dict) -> tuple[list, list]:
    """(заявленные прямые пути без прямого пути, заявленные права без ключа).

    Обратное направление храповика: заявка на файл без признака, или на файл
    вне гита, лжёт о том, что охраняет, и молча разрешает вернуть обход.
    """
    тексты = _тексты(корень)

    def мёртвые(список: str, признак) -> list:
        return sorted(имя for имя in (данные.get(список) or {})
                      if имя not in тексты or not признак(тексты[имя]))

    return (мёртвые("pryamoj_api", lambda т: bool(ПРЯМОЙ_API.search(т))),
            мёртвые("nesmotrya_na_limit", lambda т: КЛЮЧ_ЛИМИТА in т))


def _ключ_подходит(литерал: str, ключ: str) -> bool:
    return литерал.startswith(ключ[:-1]) if ключ.endswith("*") else литерал == ключ


def судить_ключи(тексты: dict[str, str], данные: dict, закоммиченный_потолок) -> tuple[list[str], dict]:
    """Раздел model_task: (замечания, счёт для печати).

    Чистая функция от текстов и данных: гейт и самотест судят её одинаково.
    Правила 1-6 спеки hr.watchers-report-must-create-model-task, §5.
    """
    замечания: list[str] = []
    записи = данные.get("model_task") or {}
    не_отправители = данные.get("not_senders") or {}
    маска = re.compile(данные.get("probe_mask") or МАСКА_ПРОБ_ПО_УМОЛЧАНИЮ)
    счёт = {"файлов": 0, "записей": 0, "card": 0, "kick": 0, "board": 0,
            "owner-only": 0, "debt": 0}

    звонят = sorted(n for n, т in тексты.items() if ЗОВ_ДВЕРИ.search(т) and not маска.search(n))
    счёт["файлов"] = len(звонят)
    for имя in звонят:
        if имя not in записи and имя not in не_отправители:
            замечания.append(f"{имя}: зовёт дверь канала, а в model_task и not_senders его нет — "
                             f"назови, что за вестью: card, kick, board, owner-only или debt")
    for имя in sorted(set(записи) & set(не_отправители)):
        замечания.append(f"{имя}: стоит и в model_task, и в not_senders — одно из двух")
    for имя in sorted(не_отправители):
        if имя not in тексты:
            замечания.append(f"{имя}: в not_senders, а файла нет в гите")

    допустимые: list[str] = []
    for имя, список in записи.items():
        for запись in список or []:
            if запись.get("key"):
                допустимые.append(запись["key"])
    for имя in sorted(записи):
        if имя not in тексты:
            замечания.append(f"{имя}: в model_task, а файла нет в гите")
            continue
        текст = тексты[имя]
        if not ЗОВ_ДВЕРИ.search(текст):
            замечания.append(f"{имя}: в model_task, а зова двери канала в файле нет")
        поднятые = ПОДНЯТЬ_КЛЮЧ.findall(текст)
        снятые = СНЯТЬ_КЛЮЧ.findall(текст)
        for запись in записи[имя] or []:
            вид = запись.get("kind")
            if вид not in ВИДЫ_ЗАПИСИ:
                замечания.append(f"{имя}: вид записи {вид!r} неизвестен, допустимы {', '.join(ВИДЫ_ЗАПИСИ)}")
                continue
            счёт["записей"] += 1
            счёт[вид] += 1
            if not str(запись.get("why") or "").strip():
                замечания.append(f"{имя}: запись {вид} без причины (why)")
            ключ = запись.get("key")
            if вид == "debt" and not запись.get("card"):
                замечания.append(f"{имя}: долг {ключ or ''} без id карточки долга (card)")
            if вид != "card":
                continue
            if not ключ:
                if not str(запись.get("own_writer") or "").strip():
                    замечания.append(f"{имя}: card без key должна назвать own_writer — кто заводит карточку")
                continue
            if not any(_ключ_подходит(л, ключ) for л in поднятые):
                замечания.append(f"{имя}: ключ {ключ} записан card, а в файле нет зова с ним "
                                 f"(--task/--задача/--key)")
            if not any(_ключ_подходит(л, ключ) for л in снятые):
                замечания.append(f"{имя}: ключ {ключ} без --resolve — без «зелёного» "
                                 f"карточка не позеленеет никогда")
        for литерал in sorted(set(поднятые + снятые)):
            if not any(_ключ_подходит(литерал, к) for к in допустимые):
                замечания.append(f"{имя}: ключ {литерал} есть в файле, а в данных model_task его нет")

    потолок = данные.get("debt_max")
    if not isinstance(потолок, int):
        замечания.append("debt_max не задан числом")
    else:
        if счёт["debt"] > потолок:
            замечания.append(f"долг {счёт['debt']} выше потолка {потолок}: новый долг заводить нельзя")
        if isinstance(закоммиченный_потолок, int) and потолок > закоммиченный_потолок:
            замечания.append(f"debt_max поднят с {закоммиченный_потолок} до {потолок}: долг только убывает")
    счёт["потолок"] = потолок
    return замечания, счёт


def закоммиченный_потолок_долга(корень: pathlib.Path, ключ: str = "debt_max"):
    """Потолок `ключ` (debt_max, vid_debt_max) из HEAD; None — базы для сравнения нет (файл новый)."""
    готово = subprocess.run(["git", "-C", str(корень), "show",
                             "HEAD:harness/config/owner-senders.yaml"],
                            capture_output=True, text=True)
    if готово.returncode != 0:
        return None
    import yaml
    значение = (yaml.safe_load(готово.stdout) or {}).get(ключ)
    return значение if isinstance(значение, int) else None


# ── Четвёртый вопрос: вид в зове двери (спека «служебное под капот», §7 п. 2) ──
ОБЩИЕ_ОБЁРТКИ = ("channel_send", "channel_send_doc")
НАЧАЛО_КОМАНДЫ = r"(?:^|[;&|!()]|\$\(|\b(?:bash|exec|if|elif|then|do|else|nohup|setsid|timeout(?:[ \t]+\S+)?))[ \t]*"
# Окружение одной команды перед дверью: HARNESS_SENDER=… "$P/scripts/tg_send.sh" — тот же зов.
ОКРУЖЕНИЕ = r"(?:[A-Za-z_]\w*=(?:\"[^\"]*\"|[^\s\"]*)[ \t]+)*"
ВИД_В_ЗОВЕ = re.compile(r"--(?:вид|kind)[\"']?(?:[ \t]+|[ \t]*,[ \t]*)[\"']?([^\s\"',;)]+)")
КАРТОЧКА_В_ЗОВЕ = re.compile(r"--(?:task|задача)[\"']?(?:[ \t]+|[ \t]*,[ \t]*)[\"']?([^\s\"',)]+)")


def _виды_канала() -> set:
    sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent / "lib"))
    import channel_kinds
    return set(channel_kinds.load()["виды"])


def _кавычка_открыта(строка: str) -> bool:
    import shlex
    try:
        shlex.split(строка, comments=True)
    except ValueError as отказ:
        return "quotation" in str(отказ)
    return False


def _joined_lines(text: str):
    """(номер начала, строка) — продолжения «\\» склеены. Кавычки здесь не склеивают: одна
    незакрытая для shlex кавычка в чужой строке прятала от судьи зовы на сотни строк ниже."""
    parts, start = [], 0
    for number, line in enumerate(text.splitlines(), 1):
        if not parts:
            start = number
        if line.rstrip().endswith("\\"):
            parts.append(line.rstrip()[:-1])
            continue
        yield start, " ".join([*parts, line])
        parts = []
    if parts:
        yield start, " ".join(parts)


# Дверь доводом `bash -c '…' _ "$P/scripts/tg_send.sh"`: внутри она «$3», и образец зова её не видит.
DOOR_AS_ARGUMENT = re.compile(r"\bbash[ \t]+-c\b.*tg_send\.sh")
BASH_FUNCTION = re.compile(r"^[ \t]*([^\s()\"'$;&|=]+)[ \t]*\(\)[ \t]*\{?")


def bash_calls(text: str, wrappers) -> tuple[list, list]:
    """(зовы, безымянные обёртки): [(строка, текст)] и [(строка, функция)].

    Тело обёртки («$@» уходит в дверь) не судится — вид ставит её звонящий; но зовы
    обёртки, которой нет в данных, судья не увидел бы вовсе, поэтому её он называет."""
    known = (*wrappers, *ОБЩИЕ_ОБЁРТКИ)
    names = "|".join(re.escape(name) for name in known)
    door = re.compile(НАЧАЛО_КОМАНДЫ + ОКРУЖЕНИЕ
                      + r"(?:[\"']?[^\s\"';|&]*tg_send\.sh\}?[\"']?|(?:" + names + r"))(?=\s|$)")

    def is_call(line: str) -> bool:
        return bool(door.search(line) or DOOR_AS_ARGUMENT.search(line))

    lines = [(n, line) for n, line in _joined_lines(text) if not line.lstrip().startswith("#")]
    calls, unnamed, function = [], [], ""
    for i, (number, line) in enumerate(lines):
        declared = BASH_FUNCTION.match(line)
        if declared:
            function = declared.group(1)
            line = line[declared.end():]
        if not is_call(line):
            continue
        # Текст вести в кавычках на несколько строк; следующий зов — уже не её хвост.
        for _, tail in lines[i + 1:]:
            if not _кавычка_открыта(line) or is_call(tail):
                break
            line += " " + tail
        if "--selftest" in line:
            continue
        if '"$@"' in line or '"${@' in line:
            if function not in known:
                unnamed.append((number, function))
            continue
        calls.append((number, line))
    return calls, unnamed


SUBPROCESS_LAUNCH = ("run", "Popen", "call", "check_call", "check_output")


def python_calls(text: str) -> list:
    """Каждый запуск двери — свой зов: [(строка, доводы)]; довод-переменная печатается «$».

    Переменная-дверь присвоена из выражения с tg_send или из другой такой переменной.
    Команда, собранная заранее (`суть = tg_send + […]`), судится у каждого присвоения."""
    import ast
    tree = ast.parse(text)
    doors: set = set()

    def holds_door(node) -> bool:
        return any((isinstance(n, ast.Constant) and isinstance(n.value, str) and "tg_send" in n.value)
                   or (isinstance(n, ast.Name) and n.id in doors) for n in ast.walk(node))

    def is_launch(node) -> bool:
        return (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                and node.func.attr in SUBPROCESS_LAUNCH and bool(node.args))

    assigned = [(name.id, node.value) for node in ast.walk(tree) if isinstance(node, ast.Assign)
                and not any(is_launch(n) for n in ast.walk(node.value))
                for target in node.targets for name in ast.walk(target) if isinstance(name, ast.Name)]
    while found := {name for name, value in assigned if name not in doors and holds_door(value)}:
        doors |= found

    def words(node) -> list[str]:
        if isinstance(node, (ast.List, ast.Tuple)):
            return [word for item in node.elts for word in words(item)]
        if isinstance(node, ast.BinOp):
            return words(node.left) + words(node.right)
        if isinstance(node, ast.Constant):
            return [f'"{node.value}"']
        if isinstance(node, ast.JoinedStr):
            return ['"' + "".join(str(part.value) if isinstance(part, ast.Constant) else "$"
                                  for part in node.values) + '"']
        return ["$"]

    calls = []
    for node in ast.walk(tree):
        if not (is_launch(node) and holds_door(node.args[0])):
            continue
        command = node.args[0]
        prepared = [value for name, value in assigned if isinstance(command, ast.Name)
                    and name == command.id and isinstance(value, (ast.List, ast.BinOp))]
        calls += [(c.lineno, " ".join(words(c))) for c in prepared or [command]]
    return sorted(calls)


def variable_kinds(text: str, variable: str, kinds) -> set:
    """Виды, с которыми зов `--вид "$variable"` доходит до двери: присвоенные переменной словом
    (`KIND=авария`), а у довода обёртки (`$2`) — стоящие её последним доводом (`say "…" авария`).
    Слово в тексте вести видом не считается."""
    name = variable.strip("${}")
    before = r"[\"'}][ \t]+" if name.isdigit() else r"\b" + re.escape(name) + "="
    word = re.compile(before + r"[\"']?(\w+)[\"']?[ \t]*(?:$|;|\|\||&&|\))")
    said = {found for line in text.splitlines() if not line.lstrip().startswith("#")
            for found in word.findall(line)}
    return said & set(kinds)


def зовы_двери(имя: str, текст: str, обёртки) -> list:
    if not имя.endswith(".py"):
        return bash_calls(текст, обёртки)[0]
    строки = [н for н, с in enumerate(текст.splitlines(), 1) if ЗОВ_ДВЕРИ.search(с)]
    # Дверь названа, а запуска не видно — судится файл целиком: незнакомая форма зова не чиста.
    return (python_calls(текст) or [(строки[0], текст)]) if строки else []


def judge_hood(тексты: dict[str, str], данные: dict) -> list[str]:
    """Каждый зов, чей вид уводит весть под капот, назван в hood_calls своим куском текста.

    Вида из списка файла мало: у файла с аварией и служебным авария, ставшая служебным,
    в списке остаётся своей, а владелец беды не увидит. Кусок сверяется в обе стороны."""
    sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent / "lib"))
    import channel_kinds
    table = channel_kinds.load()
    hidden = {kind for kind in table["виды"] if channel_kinds.route(kind, table) == "капот"}
    declared = данные.get("hood_calls") or {}
    senders = данные.get("model_task") or {}
    remarks = []
    for name in sorted(set(senders) | set(declared)):
        calls = зовы_двери(name, тексты.get(name, ""), (данные.get("door_wrappers") or {}).get(name) or [])
        under = [(number, line) for number, line in calls
                 if (kind := ВИД_В_ЗОВЕ.search(line)) and kind.group(1) in hidden]
        # Вид в переменной выбирает между чатом и капотом; одни капотные значения — авария пропала.
        for number, line in calls:
            kind = ВИД_В_ЗОВЕ.search(line)
            if kind and kind.group(1).startswith("$"):
                values = variable_kinds(тексты[name], kind.group(1), table["виды"])
                if values <= hidden:
                    remarks.append(f"{name}:{number}: вид из {kind.group(1)}, а все его значения под капотом "
                                   f"({sorted(values)}) — вернуть вид беды или назвать вид словом")
        marks = declared.get(name) or []
        for number, line in under:
            if not any(mark in line for mark in marks):
                remarks.append(f"{name}:{number}: весть уходит под капот, а в hood_calls её нет — "
                               f"тревога, отказ, вопрос и ответ под капот не уходят")
        for mark in marks:
            matched = sum(mark in line for _, line in under)
            if matched != 1:
                remarks.append(f"{name}: hood_calls «{mark}» — зовов под капот с этим куском {matched}, ждали один")
    return remarks


def судить_виды(тексты: dict[str, str], данные: dict, закоммиченный_потолок) -> tuple[list[str], dict]:
    замечания: list[str] = []
    записи = данные.get("model_task") or {}
    не_отправители = данные.get("not_senders") or {}
    обёртки = данные.get("door_wrappers") or {}
    долг = данные.get("vid_debt") or {}
    маска = re.compile(данные.get("probe_mask") or МАСКА_ПРОБ_ПО_УМОЛЧАНИЮ)
    виды_канала = _виды_канала()
    счёт = {"зовов": 0, "с_видом": 0, "без_вида": 0}
    факт_без_вида: dict[str, int] = {}
    for имя in sorted(тексты):
        if маска.search(имя) or имя in не_отправители:
            continue
        текст = тексты[имя]
        зовы = зовы_двери(имя, текст, обёртки.get(имя) or [])
        if not имя.endswith(".py"):
            for номер, функция in bash_calls(текст, обёртки.get(имя) or [])[1]:
                замечания.append(f"{имя}:{номер}: обёртка двери «{функция}» не названа в door_wrappers — "
                                 f"её зовов судья не видит")
        # Пока у файла есть долг по виду, отправителя он называет вместе с видом
        # (разметка идёт файл за файлом); без долга имя обязательно.
        if (зовы and имя in записи and not долг.get(имя)
                and "HARNESS_SENDER" not in текст and "channel_send" not in текст):
            замечания.append(f"{имя}: зовёт дверь, а отправителя не называет — нет HARNESS_SENDER и channel_send")
        заявлены = {в for з in записи.get(имя) or [] for в in з.get("vid") or []}
        без_вида = []
        spoken: set[str] = set()
        for номер, строка in зовы:
            счёт["зовов"] += 1
            вид = ВИД_В_ЗОВЕ.search(строка)
            if not вид and "--статус" not in строка:
                без_вида.append(номер)
                continue
            счёт["с_видом"] += 1
            if not вид:   # --статус: вид решает дверь
                spoken |= заявлены
                continue
            if "$" in вид.group(1):
                spoken |= variable_kinds(текст, вид.group(1), виды_канала)
                continue
            в = вид.group(1)
            spoken.add(в)
            if в not in виды_канала:
                замечания.append(f"{имя}:{номер}: вида «{в}» нет в channel-kinds.yaml")
            elif в not in заявлены:
                замечания.append(f"{имя}:{номер}: вид «{в}» не заявлен в данных model_task ({sorted(заявлены)})")
            карточка = КАРТОЧКА_В_ЗОВЕ.search(строка)
            if карточка and в not in ("авария", "служебное"):
                замечания.append(f"{имя}:{номер}: зов с ключом карточки --task {карточка.group(1)} — только авария или служебное, а здесь «{в}»")
        # Пока у файла есть зовы без вида, его виды ещё не размечены — судить нечего.
        for kind in sorted(заявлены - spoken) if not без_вида else ():
            замечания.append(f"{имя}: вид «{kind}» заявлен в model_task, а зова с ним в файле нет — "
                             f"вернуть зов или снять вид из данных")
        счёт["без_вида"] += len(без_вида)
        факт_без_вида[имя] = len(без_вида)
        if len(без_вида) > (долг.get(имя) or 0):
            for номер in без_вида:
                замечания.append(f"{имя}:{номер}: зов двери без вида — долг файла в vid_debt {долг.get(имя) or 0}, зовов без вида {len(без_вида)}")
    # Запас в данных — место для нового зова без вида: долг файла выше факта опускают.
    for имя, число in sorted(долг.items()):
        if число > факт_без_вида.get(имя, 0):
            замечания.append(f"{имя}: vid_debt {число} выше факта {факт_без_вида.get(имя, 0)} — опустить")
    потолок = данные.get("vid_debt_max")
    if not isinstance(потолок, int):
        замечания.append("vid_debt_max не задан числом")
    else:
        if потолок > счёт["без_вида"]:
            замечания.append(f"vid_debt_max {потолок} выше факта {счёт['без_вида']} — опустить")
        if счёт["без_вида"] > потолок:
            замечания.append(f"зовов без вида {счёт['без_вида']} выше потолка vid_debt_max {потолок}")
        if закоммиченный_потолок is not None and потолок > закоммиченный_потолок:
            замечания.append(f"vid_debt_max поднят с {закоммиченный_потолок} до {потолок}: долг только убывает")
    счёт["потолок"] = потолок
    return замечания, счёт


def опись(корень: pathlib.Path, данные: dict) -> list[str]:
    маска = re.compile(данные.get("probe_mask") or МАСКА_ПРОБ_ПО_УМОЛЧАНИЮ)
    не_отправители = данные.get("not_senders") or {}
    обёртки = данные.get("door_wrappers") or {}
    строки = []
    for имя, текст in sorted(_тексты(корень).items()):
        if маска.search(имя) or имя in не_отправители:
            continue
        for номер, строка in зовы_двери(имя, текст, обёртки.get(имя) or []):
            if not ВИД_В_ЗОВЕ.search(строка) and "--статус" not in строка:
                строки.append(f"{имя}:{номер}: зов без вида")
    return строки


def main() -> int:
    if "--selftest" in sys.argv:
        return _selftest()
    if not ДАННЫЕ.is_file():
        print(f"[отправители] нет данных {ДАННЫЕ.relative_to(КОРЕНЬ)} — "
              f"судить нечем", file=sys.stderr)
        return 2
    # Свои заявки копия держит в слое: раскладка пакета перезаписывает файл данных.
    sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent / "lib"))
    import copy_layer
    import yaml
    try:
        _данные(ДАННЫЕ)
    except yaml.YAMLError as отказ:
        print(f"[отправители] судить нечем, {ДАННЫЕ.name} не читается: {отказ}", file=sys.stderr)
        return 2
    данные = copy_layer.load_registry("owner-senders", ДАННЫЕ)
    if "--опись" in sys.argv:
        for строка in опись(КОРЕНЬ, данные):
            print(строка)
        return 0
    try:
        чужие_api, чужие_ключи = нарушители(КОРЕНЬ, данные)
        мёртвые_api, мёртвые_ключи = мёртвые_заявки(КОРЕНЬ, данные)
    except ОтказGit as отказ:
        print(f"[отправители] судить нечем: {отказ}", file=sys.stderr)
        return 2
    заявлено = len(данные.get("pryamoj_api") or {})
    ключей = len(данные.get("nesmotrya_na_limit") or {})
    тексты = _тексты(КОРЕНЬ)
    замечания, счёт = судить_ключи(тексты, данные, закоммиченный_потолок_долга(КОРЕНЬ))
    # Число судимых образцов вслух: «пустой список» и «нечего проверять» иначе
    # неотличимы ([[a-gate-alive-with-empty-data]]).
    печать = (f"ОТПРАВИТЕЛИ: файлов {счёт['файлов']}, записей {счёт['записей']}, "
              f"card {счёт['card']}, kick {счёт['kick']}, board {счёт['board']}, "
              f"owner-only {счёт['owner-only']}, долг {счёт['debt']} (потолок {счёт['потолок']})")
    вз, вс = судить_виды(тексты, данные, закоммиченный_потолок_долга(КОРЕНЬ, "vid_debt_max"))
    замечания = замечания + вз + judge_hood(тексты, данные)
    печать += (f"\nВИДЫ: зовов {вс['зовов']}, с видом {вс['с_видом']}, "
               f"без вида {вс['без_вида']} (потолок {вс['потолок']})")
    if not (чужие_api or чужие_ключи or мёртвые_api or мёртвые_ключи or замечания):
        print(f"[отправители] чисто: прямых путей к Bot API заявлено {заявлено}, "
              f"права говорить при лимите — у {ключей}")
        print(печать)
        return 0
    for замечание in замечания:
        print(f"[отправители] ✗ {замечание}", file=sys.stderr)
    print(печать, file=sys.stderr)
    for имя in чужие_api:
        print(f"[отправители] ✗ {имя}: говорит с Bot API НАПРЯМУЮ, минуя "
              f"scripts/tg_send.sh — правило тишины при лимите на этом пути не "
              f"действует. Либо звать дверь, либо назвать причину в "
              f"harness/config/owner-senders.yaml", file=sys.stderr)
    for имя in чужие_ключи:
        print(f"[отправители] ✗ {имя}: зовёт дверь с «{КЛЮЧ_ЛИМИТА}» — это право "
              f"говорить, пока лимит держится. Владелец разрешил ровно смену "
              f"сессии: назови файл в harness/config/owner-senders.yaml с "
              f"причиной", file=sys.stderr)
    for имя in мёртвые_api:
        print(f"[отправители] ✗ {имя}: заявлен прямым путём к Bot API, а прямого "
              f"пути в нём нет (или файла нет в гите) — снять строку из "
              f"harness/config/owner-senders.yaml", file=sys.stderr)
    for имя in мёртвые_ключи:
        print(f"[отправители] ✗ {имя}: заявлено право «{КЛЮЧ_ЛИМИТА}», а ключа в "
              f"файле нет (или файла нет в гите) — снять строку из "
              f"harness/config/owner-senders.yaml", file=sys.stderr)
    print(f"[отправители] КРАСНЫЙ: незаявленных прямых путей {len(чужие_api)}, "
          f"незаявленных прав говорить при лимите {len(чужие_ключи)}, "
          f"мёртвых заявок {len(мёртвые_api) + len(мёртвые_ключи)}, "
          f"замечаний по ключам и видам {len(замечания)}",
          file=sys.stderr)
    return 1


def _selftest() -> int:
    import tempfile
    плохо = путей = 0

    def проба(имя: str, вышло, ждём) -> None:
        nonlocal плохо, путей
        путей += 1
        if вышло == ждём:
            print(f"  ок    {имя}")
        else:
            print(f"  ПЛОХО {имя}: вышло {вышло!r}, ждали {ждём!r}")
            плохо = 1

    with tempfile.TemporaryDirectory() as двор:
        корень = pathlib.Path(двор)
        (корень / "scripts").mkdir()
        subprocess.run(["git", "-C", двор, "init", "-q"], check=True)
        subprocess.run(["git", "-C", двор, "config", "user.email", "p@p"], check=True)
        subprocess.run(["git", "-C", двор, "config", "user.name", "проба"], check=True)

        дверь = корень / "scripts" / "tg_send.sh"
        дверь.write_text('curl "https://api.telegram.org/bot$T/sendMessage"\n',
                         encoding="utf-8")
        данные = {"pryamoj_api": {"scripts/tg_send.sh": "сама дверь"},
                  "nesmotrya_na_limit": {"scripts/tg_send.sh": "дверь разбирает ключ"}}
        subprocess.run(["git", "-C", двор, "add", "-A"], check=True)
        проба("заявленная дверь — чисто", нарушители(корень, данные), ([], []))

        # БОЛЬНОЙ СЛУЧАЙ: новый демон обходит дверь прямым запросом.
        обход = корень / "scripts" / "novyj-demon.sh"
        обход.write_text('curl -d chat_id=1 "https://api.telegram.org/bot$T/sendMessage"\n',
                         encoding="utf-8")
        subprocess.run(["git", "-C", двор, "add", "-A"], check=True)
        проба("БОЛЬНОЙ СЛУЧАЙ: незаявленный прямой путь назван",
              нарушители(корень, данные)[0], ["scripts/novyj-demon.sh"])

        обход.write_text('bash scripts/tg_send.sh "весть"\n', encoding="utf-8")
        subprocess.run(["git", "-C", двор, "add", "-A"], check=True)
        проба("тот же демон через дверь — чисто", нарушители(корень, данные)[0], [])

        # БОЛЬНОЙ СЛУЧАЙ: право говорить при лимите взято молча.
        обход.write_text('bash scripts/tg_send.sh --несмотря-на-лимит "весть"\n',
                         encoding="utf-8")
        subprocess.run(["git", "-C", двор, "add", "-A"], check=True)
        проба("БОЛЬНОЙ СЛУЧАЙ: незаявленное право говорить при лимите названо",
              нарушители(корень, данные)[1], ["scripts/novyj-demon.sh"])

        # Признак — только отправка: получение файла отправкой не считается.
        обход.write_text('curl "https://api.telegram.org/bot$T/getFile"\n',
                         encoding="utf-8")
        subprocess.run(["git", "-C", двор, "add", "-A"], check=True)
        проба("БОЛЬНОЙ СЛУЧАЙ: адрес API сам по себе ловится (токен может быть в переменной)",
              нарушители(корень, данные)[0], ["scripts/novyj-demon.sh"])

        # БОЛЬНОЙ СЛУЧАЙ: только что разложенный (не добавленный в git) отправитель
        # без записи — тоже нарушитель: на свежей копии раскладка не коммитит.
        обход.unlink()
        subprocess.run(["git", "-C", двор, "rm", "-q", "--cached",
                        "scripts/novyj-demon.sh"], check=False)
        (корень / "scripts" / "ne-v-gite.sh").write_text(
            'curl "https://api.telegram.org/bot$T/sendMessage"\n', encoding="utf-8")
        проба("БОЛЬНОЙ СЛУЧАЙ: разложенный, но не добавленный в git прямой путь назван",
              "scripts/ne-v-gite.sh" in нарушители(корень, данные)[0], True)
        # Проба с подставным Bot API — не отправитель: маска проб та же, что у зовов двери.
        (корень / "scripts" / "test_stand.sh").write_text('grep -q "/sendMessage" "$LOG"\n', encoding="utf-8")
        проба("адрес Bot API в пробе — не прямой путь",
              "scripts/test_stand.sh" in нарушители(корень, данные)[0], False)
        # Копии и сборки в дереве скрыты .gitignore — их гейт не судит.
        (корень / ".gitignore").write_text("*.kopiya.sh\n", encoding="utf-8")
        (корень / "scripts" / "ne-v-gite.sh").rename(корень / "scripts" / "demon.kopiya.sh")
        проба("копия, скрытая .gitignore, вне счёта",
              нарушители(корень, данные)[0], [])

    # БОЛЬНОЙ СЛУЧАЙ 14.11.2026 (стенд копии): раскладка положила отправителей с
    # записью в данных, но не закоммитила их — гейт краснел «файла нет в гите».
    with tempfile.TemporaryDirectory() as двор:
        корень = pathlib.Path(двор)
        (корень / "scripts").mkdir()
        subprocess.run(["git", "-C", двор, "init", "-q"], check=True)
        (корень / "scripts" / "tg_send.sh").write_text(
            'curl "https://api.telegram.org/bot$T/sendMessage" # --несмотря-на-лимит\n',
            encoding="utf-8")
        subprocess.run(["git", "-C", двор, "add", "-A"], check=True)
        (корень / "scripts" / "razlozhen.sh").write_text(
            'bash scripts/tg_send.sh --несмотря-на-лимит "весть"\n', encoding="utf-8")
        данные = {"pryamoj_api": {"scripts/tg_send.sh": "дверь"},
                  "nesmotrya_na_limit": {"scripts/tg_send.sh": "дверь",
                                         "scripts/razlozhen.sh": "смена сессии"},
                  "model_task": {"scripts/razlozhen.sh": [{"kind": "owner-only", "why": "w"}]},
                  "not_senders": {"scripts/tg_send.sh": "сама дверь"},
                  "debt_max": 0}
        проба("БОЛЬНОЙ СЛУЧАЙ: разложенный незакоммиченный отправитель с записью — "
              "заявка не мёртвая", мёртвые_заявки(корень, данные), ([], []))
        проба("БОЛЬНОЙ СЛУЧАЙ: разложенный незакоммиченный отправитель с записью — "
              "без замечаний", судить_ключи(_тексты(корень), данные, None)[0], [])

    # Храповик судится в обе стороны: заявленный прямым путём файл без прямого
    # пути — мёртвая строка, она лжёт о том, что охраняет, и молча разрешает
    # вернуть обход ([[a-two-way-invariant-checked-one-way]]). Обратное
    # направление: заявленный файл без признака (или вне гита) — красный,
    # в ОБОИХ списках.
    судья_мёртвых = globals().get("мёртвые_заявки")
    if судья_мёртвых is None:
        проба("БОЛЬНОЙ СЛУЧАЙ: обратное направление — судья мёртвых заявок есть",
              "нет функции мёртвые_заявки", "есть")
    else:
        with tempfile.TemporaryDirectory() as двор:
            корень = pathlib.Path(двор)
            (корень / "scripts").mkdir()
            subprocess.run(["git", "-C", двор, "init", "-q"], check=True)
            (корень / "scripts" / "tg_send.sh").write_text(
                'curl "https://api.telegram.org/bot$T/sendMessage" # --несмотря-на-лимит\n',
                encoding="utf-8")
            (корень / "scripts" / "tiho.sh").write_text('bash scripts/tg_send.sh "весть"\n',
                                                       encoding="utf-8")
            subprocess.run(["git", "-C", двор, "add", "-A"], check=True)
            данные = {"pryamoj_api": {"scripts/tg_send.sh": "дверь",
                                      "scripts/tiho.sh": "запасной путь",
                                      "scripts/ushel.sh": "файла больше нет"},
                      "nesmotrya_na_limit": {"scripts/tg_send.sh": "дверь",
                                             "scripts/tiho.sh": "право без ключа"}}
            проба("БОЛЬНОЙ СЛУЧАЙ: заявленный прямой путь без прямого пути и файл вне гита названы",
                  судья_мёртвых(корень, данные)[0], ["scripts/tiho.sh", "scripts/ushel.sh"])
            проба("БОЛЬНОЙ СЛУЧАЙ: заявленное право говорить при лимите без ключа названо",
                  судья_мёртвых(корень, данные)[1], ["scripts/tiho.sh"])
            проба("живые заявки не названы мёртвыми",
                  судья_мёртвых(корень, {"pryamoj_api": {"scripts/tg_send.sh": "дверь"},
                                         "nesmotrya_na_limit": {"scripts/tg_send.sh": "дверь"}}),
                  ([], []))

    # Храповик держит сводку ДАННЫМИ: строки heartbeat-watch.sh в нём нет, и
    # прямой sendMessage, вернувшийся в сводку, краснит гейт сам.
    with tempfile.TemporaryDirectory() as двор:
        корень = pathlib.Path(двор)
        (корень / "harness" / "demons").mkdir(parents=True)
        subprocess.run(["git", "-C", двор, "init", "-q"], check=True)
        (корень / "harness" / "demons" / "heartbeat-watch.sh").write_text(
            'curl -K - --data-urlencode "text=$SUMMARY" # api.telegram.org/bot$T/sendMessage\n',
            encoding="utf-8")
        subprocess.run(["git", "-C", двор, "add", "-A"], check=True)
        проба("прямой curl, вернувшийся в сводку, назван",
              нарушители(корень, {"pryamoj_api": {}, "nesmotrya_na_limit": {}})[0],
              ["harness/demons/heartbeat-watch.sh"])
    if ДАННЫЕ.is_file():
        проба("БОЛЬНОЙ СЛУЧАЙ: в данных храповика нет права сводки на прямой путь",
              "harness/demons/heartbeat-watch.sh" in (_данные(ДАННЫЕ).get("pryamoj_api") or {}),
              False)

    # БОЛЬНОЙ СЛУЧАЙ 17.10.2026: git отказал (индекс занят соседним коммитом),
    # список файлов пришёл пустым — и приговор печатался «чисто». Дважды подряд
    # гейт так не заметил нарушителя, которого нашёл третьим прогоном.
    with tempfile.TemporaryDirectory() as не_гит:
        отказал = False
        try:
            нарушители(pathlib.Path(не_гит), {"pryamoj_api": {}, "nesmotrya_na_limit": {}})
        except ОтказGit:
            отказал = True
        проба("БОЛЬНОЙ СЛУЧАЙ: git не ответил — отказ, а не «чисто»", отказал, True)

    # Ключи задач: каждое правило раздела model_task — свой больной случай.
    ок_тексты = {"d/a.sh": 'tg_send.sh --task a:red "x"; alert-task.py --resolve a:red',
                 "d/b.sh": 'tg_send.sh "x"'}
    ок_данные = {"model_task": {"d/a.sh": [{"kind": "card", "key": "a:red", "why": "w"}],
                                "d/b.sh": [{"kind": "owner-only", "why": "w"}]},
                 "debt_max": 0}

    def замечаний(тексты=None, правка=None, потолок=None) -> int:
        import copy
        данные = copy.deepcopy(ок_данные)
        if правка:
            правка(данные)
        return len(судить_ключи(тексты or ок_тексты, данные, потолок)[0])

    проба("model_task: здоровый набор — без замечаний", замечаний(), 0)
    проба("БОЛЬНОЙ СЛУЧАЙ правило 1: новый файл с зовом двери без записи",
          замечаний(dict(ок_тексты, **{"d/new.sh": "tg_send.sh x"})), 1)
    проба("правило 2: запись на файл без зова двери",
          замечаний(dict(ок_тексты, **{"d/b.sh": "echo тихо"})), 1)
    проба("правило 3: card без --resolve",
          замечаний(dict(ок_тексты, **{"d/a.sh": "tg_send.sh --task a:red x"})), 1)
    проба("правило 4: ключ в коде, которого нет в данных",
          замечаний(dict(ок_тексты, **{"d/a.sh": ок_тексты["d/a.sh"] + "; --task a:other"})), 1)
    проба("правило 5: долг выше потолка",
          замечаний(правка=lambda d: d["model_task"]["d/b.sh"].append(
              {"kind": "debt", "key": "b:x", "card": "c", "why": "w"})), 1)
    проба("правило 6: owner-only без причины",
          замечаний(правка=lambda d: d["model_task"]["d/b.sh"].__setitem__(0, {"kind": "owner-only"})), 1)
    проба("храповик: debt_max выше закоммиченного",
          замечаний(правка=lambda d: d.update(debt_max=2), потолок=1), 1)

    _selftest_kinds(проба)

    print(f"САМОТЕСТ {'ПРОЙДЕН' if not плохо else 'ПРОВАЛЕН'}: {путей} путей, "
          "больной первым — демон, обошедший дверь прямым запросом")
    return 1 if плохо else 0


# Таблица видов стенда: вид судья берёт из channel-kinds.yaml (путь — HARNESS_CHANNEL_KINDS,
# как у scripts/lib/channel_kinds.py), а не из своего списка — второй список разошёлся бы с дверью.
ТАБЛИЦА_СТЕНДА = ("версия: 1\nвиды:\n  ответ: {маршрут: чат}\n  вопрос: {маршрут: чат}\n"
                  "  авария: {маршрут: чат}\n  служебное: {маршрут: капот}\n"
                  "  отчёт: {маршрут: капот}\nумолчание: {сессия: ответ, демон: служебное}\n")
ДЕМОН = "harness/demons/novyj.sh"
ДВЕРЬ_ЗОВ = 'bash "$PROJECT_DIR/scripts/tg_send.sh"'
ИМЯ_ОТПРАВИТЕЛЯ = "export HARNESS_SENDER=" + ДЕМОН + "\n"


def _selftest_kinds(проба) -> None:
    """Четвёртый вопрос (спека «служебное под капот», §7 п. 2): каждый зов
    двери несёт вид, вид есть в таблице канала и заявлен в model_task файла.

    Имена судьи — контракт плана docs/plans/2026-11-26-hide-service-f2-senders-gate.md
    (Task 1): `судить_виды(тексты, данные, закоммиченный_потолок) -> (замечания, счёт)`.
    Пока судьи нет, каждый случай краснеет сам, а прежние пути самотеста идут дальше.
    """
    import os
    import tempfile
    судья = globals().get("судить_виды")

    def виды(файлы: dict, записи: dict, потолок=None, таблица=ТАБЛИЦА_СТЕНДА, **поля):
        """(замечания, счёт) судьи над стендом: свой git-двор, тексты — описью гейта."""
        if судья is None:
            return "судить_виды нет", {}
        with tempfile.TemporaryDirectory() as двор:
            корень = pathlib.Path(двор)
            subprocess.run(["git", "-C", двор, "init", "-q"], check=True)
            for путь, текст in файлы.items():
                (корень / путь).parent.mkdir(parents=True, exist_ok=True)
                (корень / путь).write_text(текст, encoding="utf-8")
            (корень / "channel-kinds.yaml").write_text(таблица, encoding="utf-8")
            данные = {"model_task": записи, "vid_debt": {}, "vid_debt_max": 0, **поля}
            прежняя = os.environ.get("HARNESS_CHANNEL_KINDS")
            os.environ["HARNESS_CHANNEL_KINDS"] = str(корень / "channel-kinds.yaml")
            try:
                return судья(_тексты(корень), данные, потолок)
            finally:
                if прежняя is None:
                    os.environ.pop("HARNESS_CHANNEL_KINDS")
                else:
                    os.environ["HARNESS_CHANNEL_KINDS"] = прежняя

    def запись(*виды_записи: str, имя: str = ДЕМОН) -> dict:
        return {имя: [{"kind": "owner-only", "vid": list(виды_записи), "why": "стенд"}]}

    def названо(вышло, *слова: str):
        """True, если одно замечание несёт все слова; иначе — сами замечания для печати."""
        замечания = вышло[0]
        if isinstance(замечания, list) and any(all(с in з for с in слова) for з in замечания):
            return True
        return замечания

    def демон(тело: str) -> dict:
        return {ДЕМОН: ИМЯ_ОТПРАВИТЕЛЯ + тело}

    # 1. БОЛЬНОЙ СЛУЧАЙ: новый демон зовёт дверь без вида — дверь шлёт его аварией,
    # служебное снова уходит в чат. Названы файл и строка.
    вышло = виды(демон(ДВЕРЬ_ЗОВ + ' "весть"\n'), запись("отчёт"))
    проба("БОЛЬНОЙ СЛУЧАЙ виды 1: зов без вида назван файлом и строкой",
          названо(вышло, ДЕМОН + ":2", "без вида"), True)
    проба("виды 1: зов без вида в счёте", вышло[1].get("без_вида"), 1)
    # Дверь с подменой для стенда (as-account.sh): путь двери — умолчание переменной.
    проба("виды 1: зов двери-умолчания ${TG_SEND:-…/tg_send.sh} без вида назван",
          названо(виды(демон('bash "${TG_SEND:-$PROJECT_DIR/scripts/tg_send.sh}" "весть"\n'),
                       запись("отчёт")), ДЕМОН + ":2", "без вида"), True)

    # 2. Тот же зов с видом, заявленным в данных, — чисто; оба ключа двери годятся.
    вышло = виды(демон(ДВЕРЬ_ЗОВ + ' "весть" --вид отчёт\n'), запись("отчёт"))
    проба("виды 2: зов с видом из записи — без замечаний", вышло[0], [])
    проба("виды 2: зов посчитан с видом",
          {к: вышло[1].get(к) for к in ("зовов", "с_видом", "без_вида")},
          {"зовов": 1, "с_видом": 1, "без_вида": 0})
    проба("виды 2: ключ --kind равен --вид",
          виды(демон(ДВЕРЬ_ЗОВ + ' "весть" --kind отчёт\n'), запись("отчёт"))[0], [])

    # 3. Вид есть в таблице, но не заявлен у файла.
    проба("виды 3: вид не заявлен в данных",
          названо(виды(демон(ДВЕРЬ_ЗОВ + ' "весть" --вид авария\n'), запись("отчёт")),
                  ДЕМОН + ":2", "не заявлен"), True)

    # Заявленного вида в файле нет: авария ушла из кода, а данные о ней лгут.
    проба("виды 3: вид заявлен, а зова с ним нет",
          названо(виды(демон(ДВЕРЬ_ЗОВ + ' "весть" --вид отчёт\n'), запись("отчёт", "авария")),
                  ДЕМОН, "«авария» заявлен"), True)
    проба("виды 3: вид из переменной — присвоение его называет",
          виды(демон('KIND=отчёт\n[ -z "$BAD" ] || KIND=авария\n' + ДВЕРЬ_ЗОВ + ' "весть" --вид "$KIND"\n'),
               запись("отчёт", "авария"))[0], [])
    проба("виды 3: слово «авария» в тексте вести видом не считается",
          названо(виды(демон('KIND=отчёт\n' + ДВЕРЬ_ЗОВ + ' "была авария ночью" --вид "$KIND"\n'),
                       запись("отчёт", "авария")), ДЕМОН, "«авария» заявлен"), True)

    # 4. Вида нет в таблице канала; таблица — данные, а не список в коде судьи.
    проба("виды 4: вида нет в channel-kinds.yaml",
          названо(виды(демон(ДВЕРЬ_ЗОВ + ' "весть" --вид чепуха\n'), запись("отчёт")),
                  ДЕМОН + ":2", "channel-kinds"), True)
    проба("виды 4: вид, убранный из таблицы, судья тоже не знает",
          названо(виды(демон(ДВЕРЬ_ЗОВ + ' "весть" --вид отчёт\n'), запись("отчёт"),
                       таблица=ТАБЛИЦА_СТЕНДА.replace("  отчёт: {маршрут: капот}\n", "")),
                  ДЕМОН + ":2", "channel-kinds"), True)

    # 5. Зов с ключом карточки — работа для модели, а не сведение: авария или служебное.
    проба("виды 5: зов с --task не авария",
          названо(виды(демон(ДВЕРЬ_ЗОВ + ' --task novyj:bad "x" --вид отчёт\n'),
                       запись("отчёт")), ДЕМОН + ":2", "только авария или служебное"), True)
    проба("виды 5: зов с --task и видом авария — чисто",
          виды(демон(ДВЕРЬ_ЗОВ + ' --task novyj:bad "x" --вид авария\n'), запись("авария"))[0], [])
    проба("виды 5: зов с --task и видом служебное — чисто: о сбое знает карточка",
          виды(демон(ДВЕРЬ_ЗОВ + ' --task novyj:bad "x" --вид служебное\n'), запись("служебное"))[0], [])

    # 6. Логическая строка: вид на строке продолжения после «\».
    вышло = виды(демон(ДВЕРЬ_ЗОВ + ' \\\n    "текст" --вид отчёт\n'), запись("отчёт"))
    проба("виды 6: продолжение строки «\\» — вид на второй строке виден", вышло[0], [])
    проба("виды 6: продолжение строки — один зов", вышло[1].get("зовов"), 1)
    # Текст вести в кавычках на несколько строк (nightly-mutations.sh), вид — после
    # закрывающей кавычки, как велит план: зов один, вид его.
    вышло = виды(демон(ДВЕРЬ_ЗОВ + ' "итог:\nвторая строка вести" --вид отчёт\n'), запись("отчёт"))
    проба("виды 6: текст в кавычках на две строки — вид после кавычки виден, зов один",
          (вышло[0], вышло[1].get("зовов")), ([], 1))
    проба("виды 6: продолжение без вида названо строкой начала зова",
          названо(виды(демон(ДВЕРЬ_ЗОВ + ' \\\n    "текст"\n'), запись("отчёт")),
                  ДЕМОН + ":2", "без вида"), True)

    # 7. Обёртка: зов двери внутри неё с "$@" не судится, судится зов обёртки.
    обёртка = ('tg_send() {\n    ' + ДВЕРЬ_ЗОВ + ' "$@" "$text"\n}\n')
    вышло = виды(демон(обёртка + 'tg_send "весть"\n'), запись("отчёт"),
                 door_wrappers={ДЕМОН: ["tg_send"]})
    проба("виды 7: зов обёртки без вида назван своей строкой (5), а не строкой внутри (3)",
          (названо(вышло, ДЕМОН + ":5", "без вида"),
           [з for з in вышло[0] if ДЕМОН + ":" in з and ":5" not in з]
           if isinstance(вышло[0], list) else вышло[0]),
          (True, []))
    вышло = виды(демон(обёртка.replace("tg_send() {", "tg_send () {")
                       + 'tg_send "весть" --вид отчёт\n'), запись("отчёт"),
                 door_wrappers={ДЕМОН: ["tg_send"]})
    проба("виды 7: зов обёртки с видом — чисто, определение «имя () {» и тело не зовы",
          (вышло[0], вышло[1].get("зовов")), ([], 1))
    # Дверь в переменной (обёртка модели, restore-probe.sh): имя пути не видно,
    # переменную называют данные door_wrappers так, как она стоит в зове.
    проба("виды 7: дверь в переменной из door_wrappers без вида названа",
          названо(виды(демон('TG_SEND="$PROJECT_DIR/scripts/tg_send.sh"\nbash "$TG_SEND" "весть"\n'),
                       запись("отчёт"), door_wrappers={ДЕМОН: ['"$TG_SEND"']}),
                  ДЕМОН + ":3", "без вида"), True)

    # 8. Статус: вид решает дверь.
    вышло = виды(демон(ДВЕРЬ_ЗОВ + ' --статус\n'), запись("отчёт"))
    проба("виды 8: --статус без --вид — чисто и посчитан",
          (вышло[0], вышло[1].get("зовов"), вышло[1].get("без_вида")), ([], 1, 0))

    # 9. Проверка двери, её самотест и комментарий — не зовы.
    вышло = виды(демон('[ -x "$PROJECT_DIR/scripts/tg_send.sh" ] || exit 0\n'
                       'if [ -r "$PROJECT_DIR/scripts/tg_send.sh" ]; then :; fi\n'
                       + ДВЕРЬ_ЗОВ + ' --selftest\n'
                       '# ' + ДВЕРЬ_ЗОВ + ' "в комментарии"\n'
                       + ДВЕРЬ_ЗОВ + ' "весть" --вид отчёт\n'), запись("отчёт"))
    проба("виды 9: [ -x ], [ -r ], --selftest и комментарий — не зовы",
          (вышло[0], вышло[1].get("зовов")), ([], 1))

    # 10. Python: единица — файл; без литерала "--вид" зов без вида.
    питон = "scripts/novyj.py"
    тело = ('import os, subprocess\nsubprocess.run(["bash", "scripts/tg_send.sh", "весть"{}],\n'
            '               env={{**os.environ, "HARNESS_SENDER": "' + питон + '"}})\n')
    проба("виды 10: python-отправитель без литерала --вид",
          названо(виды({питон: тело.format("")}, запись("ответ", имя=питон)),
                  питон, "без вида"), True)
    проба("виды 10: python-отправитель с литералом --вид — чисто",
          виды({питон: тело.format(', "--вид", "ответ"')}, запись("ответ", имя=питон))[0], [])

    # 11. Отправитель обязан назвать себя: дверь пишет его в src строки под капотом.
    проба("виды 11: отправитель без HARNESS_SENDER и без channel_send",
          названо(виды({ДЕМОН: ДВЕРЬ_ЗОВ + ' "весть" --вид отчёт\n'}, запись("отчёт")),
                  ДЕМОН, "HARNESS_SENDER"), True)
    # Имя приходит вместе с видом при разметке файла: пока долг по виду не погашен,
    # замечания об имени нет (иначе краснели бы 30 стоящих файлов разом).
    вышло = виды({ДЕМОН: ДВЕРЬ_ЗОВ + ' "весть"\n'}, запись("отчёт"),
                 vid_debt={ДЕМОН: 1}, vid_debt_max=1)
    проба("виды 11: файл с долгом по виду без HARNESS_SENDER — молчит до разметки",
          (вышло[0], вышло[1].get("без_вида")), ([], 1))
    вышло = виды({ДЕМОН: 'source "$PROJECT_DIR/scripts/lib/channel_send.sh"\n'
                         'channel_send ' + ДЕМОН + ' "весть" --вид отчёт\n'}, запись("отчёт"))
    проба("виды 11: channel_send называет отправителя сам и сам — зов",
          (вышло[0], вышло[1].get("зовов")), ([], 1))
    вышло = виды({"scripts/test_novyj.sh": ДВЕРЬ_ЗОВ + ' "весть"\n'}, {})
    проба("виды 11: проба (probe_mask) не судится",
          (вышло[0], вышло[1].get("зовов")), ([], 0))
    вышло = виды({"scripts/upominaet.py": '"""Зовёт scripts/tg_send.sh не он."""\n'}, {},
                 not_senders={"scripts/upominaet.py": "упоминание в докстроке"})
    проба("виды 11: not_senders не судится",
          (вышло[0], вышло[1].get("зовов")), ([], 0))

    # 12. Храповик: зовы без вида — долг по файлам, сумма под потолком, потолок не растёт.
    def должник(имя: str, зовов: int) -> dict:
        return {имя: "export HARNESS_SENDER=" + имя + "\n"
                     + (ДВЕРЬ_ЗОВ + ' "весть"\n') * зовов}
    а, б = "harness/demons/a.sh", "harness/demons/b.sh"
    двое = {**должник(а, 1), **должник(б, 1)}
    записи = {**запись("отчёт", имя=а), **запись("отчёт", имя=б)}
    вышло = виды(двое, записи, 2, vid_debt={а: 1, б: 1}, vid_debt_max=2)
    проба("виды 12: долг в пределах — чисто, счёт и потолок",
          (вышло[0], вышло[1].get("без_вида"), вышло[1].get("потолок")), ([], 2, 2))
    проба("виды 12: без вида больше vid_debt_max",
          названо(виды(двое, записи, 2, vid_debt={а: 1, б: 1}, vid_debt_max=1), "vid_debt_max"),
          True)
    проба("виды 12: vid_debt_max выше закоммиченного — потолок только убывает",
          названо(виды(двое, записи, 2, vid_debt={а: 1, б: 1}, vid_debt_max=3),
                  "vid_debt_max", "убывает"), True)
    проба("виды 12: новый зов без вида сверх долга файла назван",
          названо(виды({**должник(а, 2), **должник(б, 1)}, записи, 3,
                       vid_debt={а: 1, б: 1}, vid_debt_max=3), а, "без вида"), True)

    # 13. Запас в данных — место для нового зова без вида: долг выше факта опускают.
    # Закоммиченный потолок тот же, что в данных, — краснеет только запас.
    проба("виды 13: vid_debt файла выше факта — назван файл, «опустить»",
          названо(виды(двое, записи, 3, vid_debt={а: 2, б: 1}, vid_debt_max=3),
                  а, "vid_debt 2 выше факта 1"), True)
    проба("виды 13: vid_debt_max выше факта — «опустить»",
          названо(виды(двое, записи, 3, vid_debt={а: 1, б: 1}, vid_debt_max=3),
                  "vid_debt_max 3 выше факта 2"), True)
    проба("виды 13: долг на файл без зовов (ушёл или размечен) — назван",
          названо(виды(двое, записи, 3, vid_debt={а: 1, б: 1, "harness/demons/c.sh": 1},
                       vid_debt_max=3), "harness/demons/c.sh", "выше факта 0"), True)


if __name__ == "__main__":
    sys.exit(main())
