#!/usr/bin/env python3
"""Гейт: присваивание из конвейера с grep под `set -e` роняет весь скрипт.

Откуда взят. Улика 11.09.2026 (пункт 6 разбора кода харнеса): в session-warden
стояло `HOLDER=$(fuser … | grep -m1 '[0-9]')` под `set -euo pipefail`. Пустой
ответ fuser законен — держателя чужого пользователя он без root не покажет, —
но пустой grep возвращает 1, и весь сторож умирал кодом 1, не напечатав НИ
ОДНОЙ строки: ветка «кто держит лок» до своих сообщений не доходила. Молчащий
сторож не сторожит, а молчание в логе неотличимо от здоровой уступки дороги.

Что ловим. Строку вида `VAR=$(… | grep …)` в файле с `set -e`, если у неё нет
запасного исхода (`|| true`, `|| echo`, `|| :`). Опасны команды, чей ПУСТОЙ
ответ — законный случай: grep, pgrep, fuser. Продолжения строк («\\» на конце)
склеиваются, как и подстановка `$(…)` до своей закрывающей скобки: запасной
исход часто стоит на следующей строке, и без склейки гейт краснел бы на
здоровом коде — а краснящий зря гейт отключают.

Вторая беда того же рода — ложный ответ: `printf "$текст" | grep -q слово` под pipefail. grep
выходит на первом совпадении, писатель получает SIGPIPE, труба отдаёт 141 — «нет» там, где
слово есть. Форма без трубы: `grep -q слово <<< "$текст"` (в пробах — text_has из
lib/selftest_cases.sh). Старые места сочтены по файлам в harness/config/pipe-grep-q.yaml:
счёт файла только убывает, новое место — красное.

Прогон: python3 scripts/check-failure-under-set-e.py [--selftest]
"""
import io
import os
import re
import sys

import yaml

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), 'lib'))
import demon_parts  # noqa: E402
import layout_manifest  # noqa: E402
from roots import project_root  # noqa: E402

КОРЕНЬ = str(project_root(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
КАТАЛОГИ = ('harness/demons', 'scripts', 'scripts/hooks')

ЕСТЬ_SET_E = re.compile(r'^set -[a-z]*e', re.M)
ПРИСВАИВАНИЕ = re.compile(r'^\s*(?:local\s+|export\s+)?[A-Za-z_][A-Za-z_0-9]*=\$\(')
ОПАСНЫЕ = re.compile(r'\|\s*(grep|pgrep|fuser)\b')
ЗАПАСНОЙ_ИСХОД = re.compile(r'\|\|\s*((true|echo|:)\b|[A-Za-z_][A-Za-z_0-9]*=)')
# Вторая форма того же отказа: команда стоит САМА ПО СЕБЕ, её код никто не
# читает. `git grep -q` под set -e уронил check-secrets молча (11.09.2026).
# Внутри if/while/until/elif, после && и ||, с ведущим «!» код читается —
# это законные места, их не трогаем.
ГОЛАЯ_КОМАНДА = re.compile(r'^\s*(git\s+grep|grep|pgrep|fuser)\b')
ЧИТАЮТ_КОД = re.compile(r'^\s*(if|while|until|elif|!)\b|&&|\|\||\|\s*$')

PIPEFAIL = re.compile(r'^\s*set\s.*\bpipefail\b', re.M)
PIPED_GREP_Q = re.compile(r'(?<!\|)\|\s*grep\s+(?:--?[A-Za-z][\w-]*(?:=\S+)?\s+)*?(?:-[A-Za-z]*q[A-Za-z]*|--quiet)(?=\s)')
PIPED_BASELINE = os.path.join(КОРЕНЬ, 'harness', 'config', 'pipe-grep-q.yaml')


def склеить_продолжения(текст):
    """[(номер первой строки, склеенная строка)] — перенос «\\» не разрывает команду."""
    строки = текст.split('\n')
    склеенные, буфер, начало = [], None, None
    for n, строка in enumerate(строки, 1):
        if буфер is None:
            буфер, начало = строка, n
        else:
            буфер += ' ' + строка.strip()
        if буфер.rstrip().endswith('\\'):
            буфер = буфер.rstrip()[:-1]
            continue
        # Подстановка $(…) на несколько строк (python3 -c '…' внутри) — одна
        # команда: её «|| true» стоит после закрывающей скобки, строкой ниже.
        if ПРИСВАИВАНИЕ.match(буфер) and буфер.count('(') > буфер.count(')'):
            continue
        склеенные.append((начало, буфер))
        буфер = None
    if буфер is not None:
        склеенные.append((начало, буфер))
    return склеенные


def находки_в(текст):
    if not ЕСТЬ_SET_E.search(текст):
        return []
    плохие = []
    for номер, строка in склеить_продолжения(текст):
        if строка.lstrip().startswith('#'):
            continue
        присваивание = ПРИСВАИВАНИЕ.match(строка) and ОПАСНЫЕ.search(строка)
        голая = ГОЛАЯ_КОМАНДА.match(строка) and not ЧИТАЮТ_КОД.search(строка)
        if not (присваивание or голая):
            continue
        if ЗАПАСНОЙ_ИСХОД.search(строка):
            continue
        плохие.append((номер, строка.strip()[:160]))
    return плохие


def piped_quiet_greps(text):
    """[(номер строки, строка)] — поиск `… | grep -q` в файле с pipefail, по одному на вхождение."""
    if not PIPEFAIL.search(text):
        return []
    return [(number, line.strip()[:160]) for number, line in склеить_продолжения(text)
            if not line.lstrip().startswith('#') for _ in PIPED_GREP_Q.findall(line)]


def judge_piped(found, allowed, laid):
    """Красные строки: в файле больше мест, чем в базовом списке. `laid` — файлы, что положила
    раскладка (None — описи нет): свой сценарий копии в списке пакета стоять не может."""
    red = []
    for path, places in sorted(found.items()):
        if len(places) > allowed.get(path, 0) and (laid is None or path in allowed or path in laid):
            red.append('%s: мест %d, в базовом списке %d — строки %s' % (
                path, len(places), allowed.get(path, 0), ', '.join(str(n) for n, _ in places)))
    return red


def laid_files():
    """Пути описи раскладки или None — описи нет (дерево строителя) или она не разобрана."""
    try:
        with open(os.path.join(КОРЕНЬ, layout_manifest.MANIFEST_NAME), 'rb') as fh:
            manifest = layout_manifest.parse_bytes(fh.read())
    except OSError:
        return None
    return set(manifest.body) if isinstance(manifest, layout_manifest.Manifest) else None


def самотест():
    случаи = [
        # (текст, ждём находок, чем случай важен)
        ("set -euo pipefail\nHOLDER=$(fuser x | grep -m1 '[0-9]')\n", 1,
         "БОЛЬНОЙ СЛУЧАЙ: ровно тот код, что убивал сторожа молча"),
        ("set -euo pipefail\nHOLDER=$(fuser x | grep -m1 '[0-9]' || true)\n", 0,
         "он же с запасным исходом — здоров"),
        ("set -euo pipefail\nscreen=$(printf x | grep -A 12 y \\\\\n    | cut -c1-400 || true)\n", 0,
         "запасной исход на СЛЕДУЮЩЕЙ строке — склейка обязана его увидеть"),
        ("set -euo pipefail\nlive=$(claude --version | grep -oE '[0-9]+' | head -1)\n", 1,
         "конвейер длиннее двух звеньев — pipefail роняет так же"),
        ("HOLDER=$(fuser x | grep -m1 '[0-9]')\n", 0,
         "без set -e падения нет — не наше дело"),
        ("set -euo pipefail\n# HOLDER=$(fuser x | grep y)\n", 0,
         "закомментированная строка — не код"),
        ("set -euo pipefail\nHOLDER=$(cat x | sort)\n", 0,
         "пустой ответ sort не бывает отказом — не ловим"),
        ("set -euo pipefail\ngit grep --cached -qP 'a' -- x >/dev/null 2>&1\n", 1,
         "БОЛЬНОЙ СЛУЧАЙ 2: голая `git grep -q` — так молча упал check-secrets"),
        ("set -euo pipefail\nif grep -q x f; then echo да; fi\n", 0,
         "grep в условии if — код читают, это законно"),
        ("set -euo pipefail\ngrep -q x f || RC=$?\n", 0,
         "код подхвачен через || — законно"),
        ("set -euo pipefail\nwhile grep -q x f; do :; done\n", 0,
         "grep в условии while — законно"),
        ("set -euo pipefail\ngrep -q x f && echo нашлось\n", 0,
         "код читает && — законно"),
        ("set -euo pipefail\nCHANGED=$(cat x | grep -oP 'a') \\\n    || CHANGED=UNREADABLE\n", 0,
         "запасной исход — присваивание после || — здоров"),
        ("set -euo pipefail\nCHANGED=$(cat x | grep -oP 'a')\nCHANGED=UNREADABLE\n", 1,
         "БОЛЬНОЙ СЛУЧАЙ 3: присваивание есть, но без || — не запасной исход"),
        ("set -euo pipefail\nn=$(tail f | grep x | python3 -c '\nimport sys\nprint(len(list(sys.stdin)))' 2>/dev/null) || true\n", 0,
         "БОЛЬНОЙ СЛУЧАЙ 4: «|| true» после многострочной $(…) — подстановка склеивается до закрытия"),
        ("set -euo pipefail\nn=$(tail f | grep x | python3 -c '\nimport sys\nprint(len(list(sys.stdin)))')\n", 1,
         "многострочная $(…) без запасного исхода — по-прежнему красная"),
    ]
    ok = True
    for текст, ждём, зачем in случаи:
        было = len(находки_в(текст))
        знак = 'ок   ' if было == ждём else 'ПЛОХО'
        if было != ждём:
            ok = False
        print('  %s %s (находок %d, ждали %d)' % (знак, зачем, было, ждём))
    piped = [
        ("set -uo pipefail\nprintf '%s' \"$t\" | grep -qF -- x && echo да\n", 1, "БОЛЬНОЙ СЛУЧАЙ 5: printf | grep -q под pipefail"),
        ("set -o pipefail\nx | grep -E -q a; y | grep --quiet b\n", 2, "флаги врозь и --quiet, два места в строке"),
        ("printf x | grep -q x\n", 0, "без pipefail код трубы — код grep"),
        ("set -uo pipefail\ngrep -q x <<< \"$t\"\n", 0, "here-string — здоров"),
        ("set -uo pipefail\ntrue || grep -q x f\n", 0, "«||» — не труба"),
        ("set -uo pipefail\nprintf x | grep -c x; printf x | grep -- -q\n", 0, "grep без -q читает вход до конца"),
        ("set -uo pipefail\n# printf x | grep -q x\n", 0, "комментарий — не код"),
    ]
    for text, want, why in piped:
        got = len(piped_quiet_greps(text))
        ok = ok and got == want
        print('  %s %s (находок %d, ждали %d)' % ('ок   ' if got == want else 'ПЛОХО', why, got, want))
    found = {'scripts/a.sh': [(1, ''), (2, '')]}
    ratchet = [
        (judge_piped(found, {'scripts/a.sh': 2}, None), 0, "мест сколько в списке — чисто"),
        (judge_piped(found, {'scripts/a.sh': 1}, None), 1, "место прибавилось — красный"),
        (judge_piped(found, {}, None), 1, "файла в списке нет — красный"),
        (judge_piped(found, {}, {'scripts/b.sh'}), 0, "свой сценарий копии вне описи — не судится"),
        (judge_piped(found, {}, {'scripts/a.sh'}), 1, "файл из описи раскладки — судится"),
    ]
    for red, want, why in ratchet:
        ok = ok and len(red) == want
        print('  %s %s (красных %d, ждали %d)' % ('ок   ' if len(red) == want else 'ПЛОХО', why, len(red), want))
    print('САМОТЕСТ %s: %d путей, первым — больной случай'
          % ('ПРОЙДЕН' if ok else 'ПРОВАЛЕН', len(случаи) + len(piped) + len(ratchet)))
    return 0 if ok else 1


def main():
    if '--selftest' in sys.argv:
        return самотест()
    всего = 0
    piped = {}
    пути = [os.path.join(КОРЕНЬ, каталог, имя) for каталог in КАТАЛОГИ
            if os.path.isdir(os.path.join(КОРЕНЬ, каталог))
            for имя in sorted(os.listdir(os.path.join(КОРЕНЬ, каталог))) if имя.endswith('.sh')]
    части = {str(p) for p in demon_parts.all_parts(КОРЕНЬ)}
    for путь in пути + sorted(части):
        текст = io.open(путь, encoding='utf-8', errors='replace').read()
        if путь in части:
            # Часть исполняется под `set` своей точки входа, хотя сама его не ставит: у демонов это
            # -euo pipefail, у двери публикации — -uo pipefail. Строки дописаны в конец, чтобы номера
            # мест остались верными.
            вход = io.open(os.path.join(КОРЕНЬ, demon_parts.entry_of(путь)), encoding='utf-8', errors='replace').read()
            текст += '\n' + '\n'.join(re.findall(r'^set -[a-z]+.*$', вход, re.M)) + '\n'
        places = piped_quiet_greps(текст)
        if places:
            piped[os.path.relpath(путь, КОРЕНЬ)] = places
        for номер, строка in находки_в(текст):
            всего += 1
            print('%s:%d  %s' % (os.path.relpath(путь, КОРЕНЬ), номер, строка))
    with open(PIPED_BASELINE, encoding='utf-8') as fh:
        allowed = yaml.safe_load(fh)['мест_по_файлам']
    red = judge_piped(piped, allowed, laid_files())
    for line in red:
        print(line)
    if red:
        print('[труба-в-grep-q] КРАСНЫЙ: `… | grep -q` под pipefail отдаёт 141 на совпадении — '
              'ищите через here-string: grep -q слово <<< "$текст"')
    if всего:
        print('[падение-под-set-e] КРАСНЫЙ: %d присваивани(й) без запасного исхода — '
              'пустой grep уронит скрипт молча; допишите «|| true» и разберите пустой случай явно' % всего)
    if всего or red:
        return 1
    print('[падение-под-set-e] чисто: присваиваний из grep без запасного исхода нет; '
          'мест `| grep -q` под pipefail %d, новых нет' % sum(map(len, piped.values())))
    return 0


if __name__ == '__main__':
    sys.exit(main())
