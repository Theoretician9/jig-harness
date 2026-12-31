"""Черновик записи «Что нового» для выпуска поезда: номер, состав, текст.

Запись пишет поезд, когда смена не успела: замок 6в публикации отказывает, пока сверху файла
запись, которая уже выходила. Текст собирается из карточек карты, вошедших в выпуск: починка —
в «Исправлено», разработка — в «Добавлено»; неразобранные письма копий и названия со
словарём смены не пускаются пунктами — о них говорит одна строка.
"""
from __future__ import annotations

import hashlib
import re
import subprocess
import sys
from pathlib import Path

import release_notes
import yaml

SERVICE_ORIGIN = "evolution-net.py"
# Заголовок, который evolution-net.py собирает сам: «вид от копии: имя-файла». Разобранную карточку
# называют словами, и она — такая же новость, как своя.
RAW_LETTER = re.compile(r"\S+ от \S+: \S+")
# Работа закончена: ждёт проверки владельцем, проверена им или доказана машиной (приёмка).
FINISHED = frozenset({"test", "done", "принято"})
NOTHING_TO_DO = "Ничего делать не нужно."
NO_CHANGE = "Внутренние правки, для вас ничего не изменилось. Делать ничего не нужно."
NO_NEWS = "Внутренняя работа: законченных новинок в этом выпуске нет."
INNER_WORK = "внутренняя работа над самой системой"
ALERT_ORIGIN = "alert-task.py"
MESSAGE_ORIGIN = "map-from-message.py"
# Шифр раздела плана в начале названия и ссылка на разбор в конце понятны только смене.
PLAN_CODE = re.compile(r"^[A-ZА-ЯЁ]\d+(?:-[A-ZА-ЯЁ]?\d*)?:\s+")
PLAN_REFERENCE = re.compile(r"\s*\((?:разбор|слово владельца)[^)]*\)\s*$")
SUMMARY_TITLES = 2
# Так механизмы и смена подписывают служебные коммиты и тревоги о них: сохранение памяти, карта, передача дел.
SERVICE_SUBJECT = re.compile(r"(?:Не )?сохранил в git|Карта: |Состояние на ", re.IGNORECASE)
# Предложение-отчёт в готовой части: чем проверено, а не что изменилось.
WORK_REPORT = re.compile(r"(?:Повторное |Независимое )?(?:пробы|проба|ревью|вердикт|замер|остаток)(?![а-яё])", re.IGNORECASE)
FILE_NAME = re.compile(r"[\w-]\.[a-z]{2,5}(?![\w.])|(?:^|\s)(?:\.[a-z]+|/[\w.-]+)/")
# Метка плана внутри фразы («П9о», «С12-E») и ссылка на случай или раздел по номеру.
PLAN_MARK = re.compile(r"(?<![\w-])(?:[А-ЯЁ]-?\d+[а-яё]?|[A-Z]\d+-[A-Z])(?!\w)"
                       r"|(?<!\w)(?i:случа|замк|замок|раздел|этап|фаз)\w*\s+\w?\d")
# Карточка закрыта уборкой карты, а не работой: дубль или снята с причиной.
WEEDED = ("closed_reason", "дубль_из")


def top_title(text: str) -> str | None:
    parsed = release_notes.записи(text)
    return parsed[0][0] if parsed else None


def top_number(text: str) -> str | None:
    """Номер, который называет верхняя запись, — тем же разбором, что замок 6в в publish.sh."""
    found = re.search(r"Выпуск ([0-9]+(?:\.[0-9]+)+)", top_title(text) or "")
    return found.group(1) if found else None


def renumber_top(text: str, number: str) -> str:
    """Заголовок верхней записи — под новым номером; текст записи (смены) не трогается."""
    start = text.find("\n## ") + 1
    end = text.find("\n", start)
    title = re.sub(r"Выпуск [0-9]+(?:\.[0-9]+)+", f"Выпуск {number}", text[start:end], count=1)
    return text[:start] + title + text[end:]


def needs_draft(text: str, released_text: str) -> bool:
    """Верхняя запись уже выходила в прошлом выпуске (или записей нет): нужна новая.
    Новая верхняя запись смены — её поезд не трогает."""
    released = {title for title, _ in release_notes.записи(released_text)}
    return top_title(text) is None or top_title(text) in released


def task_ids(body: str) -> list[str]:
    """id карточек из меток Dev-Map текста коммитов; в одной метке их бывает несколько через запятую."""
    return sorted({task_id for line in re.findall(r"^Dev-Map: *(.+)$", body, re.MULTILINE)
                   for task_id in re.findall(r"[^\s,]+", line)})


# Коммит только с картой, бумагами или журналами задач — не код: его метка не говорит, что работа была.
NOT_CODE = (":!dev-map.yaml", ":!.tasks", ":!docs")


def coded_cards(project: Path, revision: str) -> set[str]:
    """Карточки, у которых в истории до revision есть коммит с кодом под их меткой Dev-Map."""
    log = subprocess.run(["git", "-C", str(project), "log", "--format=%B", "--extended-regexp", "--grep=^Dev-Map:",
                          revision, "--", ".", *NOT_CODE], capture_output=True, text=True).stdout
    return set(task_ids(log))


def finished(ids: list[str], tasks: dict) -> list[str]:
    """Единственное место, где решается, что новость: карточка, законченная в карте среза. Метка
    коммита этого не говорит — она стоит и на правке документа, и на половине работы."""
    return [task_id for task_id in ids if (tasks.get(task_id) or {}).get("status") in FINISHED]


def range_subjects(project: Path, span: str, task_id: str) -> list[str]:
    """Заголовки коммитов с кодом одной карточки в диапазоне, старые первыми."""
    label = rf"^Dev-Map:(.*[ ,])?{re.escape(task_id)}([ ,]|$)"
    return subprocess.run(["git", "-C", str(project), "log", "--reverse", "--format=%s", "--extended-regexp",
                           f"--grep={label}", span, "--", ".", *NOT_CODE],
                          capture_output=True, text=True).stdout.splitlines()


def closed_between(before: dict, after: dict) -> list[str]:
    """Карточки, ставшие законченными между двумя срезами карты. Уборка карты и погасшие тревоги —
    не новость: первую работой не закрывали, вторую закрывает сторож."""
    return [task_id for task_id in finished(sorted(after), after)
            if task_id in before and not finished([task_id], before)
            and not any(after[task_id].get(field) for field in WEEDED)
            and not str(after[task_id].get("завёл") or "").endswith(ALERT_ORIGIN)]


def done_parts(before: dict, after: dict, ids: list[str], coded: set[str]) -> list[str]:
    """Готовые части незакрытых карточек: summary пунктов чек-листа, сделанных между срезами.
    Пункт без summary написан для разработчика и новостью не считается; карточки из ids названы сами;
    без кода между срезами (карточки нет в coded) отметка в карте — не новость."""
    parts = []
    for task_id, task in after.items():
        if task_id in ids or task_id not in coded:
            continue
        old = {item.get("label") for item in (before.get(task_id) or {}).get("checklist") or [] if item.get("done")}
        parts += [str(item["summary"]).strip() for item in task.get("checklist") or []
                  if item.get("done") and item.get("summary") and item.get("label") not in old]
    return list(dict.fromkeys(parts))


def has_news(text: str | None) -> bool:
    """В верхней записи есть что-то, кроме «новинок нет»: запись смены говорит о своём и без карточек."""
    entries = release_notes.записи(text or "")
    points = {point for items in entries[0][1].values() for point in items} if entries else set()
    return bool(points - {NO_NEWS, NO_CHANGE, NOTHING_TO_DO})


def tasks_by_id(*maps: str) -> dict:
    """{id: карточка} из текста карты и её архива: id и title лежат в словарях любой вложенности."""
    found: dict = {}

    def walk(node) -> None:
        if isinstance(node, dict):
            if "id" in node and "title" in node:
                found.setdefault(str(node["id"]), node)
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for item in node:
                walk(item)

    for text in maps:
        try:
            walk(yaml.safe_load(text))
        except yaml.YAMLError:
            continue
    return found


def unread_letter(task: dict) -> bool:
    """Письмо копии, которое никто не разобрал: заголовок всё ещё собран кодом."""
    return (str(task.get("завёл") or "").endswith(SERVICE_ORIGIN)
            and RAW_LETTER.fullmatch(str(task["title"]).strip()) is not None)


def sections(ids: list[str], tasks: dict, traces=None) -> tuple[list[str], list[str], int]:
    """(исправлено, добавлено, служебных): служебная — неразобранное письмо копии, название со словарём смены,
    поручением человеку или следом установки (traces — регулярка судьи чистоты или None) или карточка, которой нет ни в карте, ни в
    архиве (названия для человека у неё нет)."""
    fixed, added, service = [], [], 0
    for task_id in ids:
        task = tasks.get(task_id)
        title = str(task["title"]).strip() if task else ""
        if not task or unread_letter(task) or release_notes.жаргон_в(title) \
                or release_notes.поручение_в(title) or (traces and traces.search(title)):
            service += 1
            continue
        kind = task["глубина"].get("характер") if isinstance(task.get("глубина"), dict) else None
        target = fixed if kind == "починка" else added
        if title not in target:
            target.append(title)
    return fixed, added, service


def title_mark(title: str) -> str:
    return hashlib.sha1(title.encode("utf-8")).hexdigest()[:8]


def owner_words(task: dict) -> bool:
    """Название снял с сообщения владельца автомат, и его не переписали: отпечаток title_auto сходится.
    Карточка без отпечатка старше его: переписано ли название, она не говорит, и цитатой её считаем."""
    return (str(task.get("завёл") or "").endswith(MESSAGE_ORIGIN)
            and str(task.get("title_auto") or title_mark(str(task["title"]))) == title_mark(str(task["title"])))


def raw_title(task: dict | None) -> bool:
    """Название не писали для читателя: его взяли из тревоги или сообщения, оно не по-русски,
    с путём или меткой плана внутри. Исследование новостью не бывает: у пользователя ничего не изменилось."""
    if not task:
        return False
    title = PLAN_REFERENCE.sub("", PLAN_CODE.sub("", str(task["title"])))
    depth = task.get("глубина")
    return (isinstance(depth, dict) and depth.get("характер") == "исследование"
            or FILE_NAME.search(title) is not None or PLAN_MARK.search(title) is not None
            or str(task.get("завёл") or "").endswith(ALERT_ORIGIN) or owner_words(task)
            or SERVICE_SUBJECT.match(title) is not None
            or len(re.findall(r"[a-z]", title, re.IGNORECASE)) > len(re.findall(r"[а-яё]", title, re.IGNORECASE)))


def for_reader(title: str) -> str:
    text = PLAN_REFERENCE.sub("", PLAN_CODE.sub("", title)).rstrip(". ")
    return text[:1].upper() + text[1:]


def parts_for_reader(parts: list[str]) -> list[str]:
    """Готовые части без отчётов о проверке и меток плана; часть с именем файла и часть, от которой
    ничего не осталось, не идут."""
    told = (" ".join(sentence for sentence in re.split(r"(?<=[.!?])\s+", part)
                     if not (WORK_REPORT.match(sentence) or PLAN_MARK.search(sentence)))
            for part in parts if not FILE_NAME.search(part))
    return list(dict.fromkeys(for_reader(text) for text in told if text))


def news(ids: list[str], tasks: dict, traces=None) -> tuple[list[str], list[str], int]:
    """(исправлено, добавлено, внутренних) словами для читателя выпуска; непроверенное владельцу называет waiting."""
    readable = [task_id for task_id in ids if not raw_title(tasks.get(task_id))]
    fixed, added, service = sections(readable, tasks, traces)
    return [*map(for_reader, fixed)], [*map(for_reader, added)], service + len(ids) - len(readable)


def waiting(ids: list[str], tasks: dict, shown: int) -> str:
    """«N — название; название и ещё K»: чем владельцу называть непроверенные карточки. K — названия,
    не поместившиеся в shown, служебные (названия у них нет) и названные его же словами: цитатой их
    не возвращаем — вместо неё поле «коротко», а без него остаётся число. Одинаковые названия — одно."""
    quoting = [task_id for task_id in ids if task_id in tasks and owner_words(tasks[task_id])]
    brief = {task_id: {**tasks[task_id], "title": tasks[task_id]["коротко"]} for task_id in quoting
             if tasks[task_id].get("коротко")}
    nameless = set(quoting) - set(brief)
    fixed, added, service = sections([task_id for task_id in ids if task_id not in nameless], {**tasks, **brief})
    titles = fixed + added
    names = titles[:shown]
    if not names:
        return str(len(ids)) if nameless else f"{len(ids)} (служебные)"
    more = len(titles) - len(names) + service + len(nameless)
    return f"{len(ids)} — " + "; ".join(names) + (f" и ещё {more}" if more else "")


def entry(date: str, version: str, fixed: list[str], added: list[str], service: int) -> str:
    """Текст записи: три подраздела; «для вас» называет первые задачи выпуска. Новостей нет —
    запись говорит это прямо: пустую замок 6в не пустит."""
    titles = [title.rstrip(". ") for title in (*fixed, *added)]
    if titles:
        summary = f"Главное в выпуске: {'; '.join(titles[:SUMMARY_TITLES])}."
        added = [*added, f"Кроме этого — {INNER_WORK}."] if service else added
    elif service:
        summary = f"Этот выпуск — {INNER_WORK}."
        added = [f"{INNER_WORK.capitalize()}."]
    else:
        summary, added = NO_CHANGE, [NO_NEWS]
    parts = [f"## {date} — Выпуск {version}", ""]
    for name, items in (("Исправлено", fixed), ("Добавлено", added)):
        if items:
            parts += [f"### {name}", "", *[f"- {item}" for item in items], ""]
    parts += [f"### {release_notes.ДЛЯ_ВАС}", "", f"- {summary}", ""]
    return "\n".join(parts)


def written_entry(date: str, version: str, answer: dict) -> str:
    """Запись по ответу модели: заголовок и разделы ставит код, текст пунктов — из ответа. Пустой
    список при_обновлении — ответ «делать нечего»; нет поля — не ответ, раздел не печатается, и
    запись отвергнет замок 6в: модель могла забыть нужное действие."""
    if answer.get("при_обновлении") == []:
        answer = {**answer, "при_обновлении": [NOTHING_TO_DO]}

    def items(key: str) -> list[str]:
        return [str(item).strip() for item in answer.get(key) or [] if str(item).strip()]

    main = str(answer.get("главное") or "").strip()
    parts = [f"## {date} — Выпуск {version}" + (f" — {main}" if main else ""), ""]
    for name, key in (("Исправлено", "исправлено"), ("Добавлено", "добавлено"),
                      (release_notes.ДЛЯ_ВАС, "при_обновлении")):
        if items(key):
            parts += [f"### {name}", "", *[f"- {item}" for item in items(key)], ""]
    return "\n".join(parts)


def quoted_from(text: str, source: str) -> str | None:
    """Цитата материала в «»: дословный кусок из 3+ слов. Название в кавычках цитатой не считается."""
    haystack = source.casefold()
    return next((q for q in re.findall(r"«([^»]*)»", text)
                 if len(q.split()) >= 3 and q.strip().casefold() in haystack), None)


def written_refusal(entry: str, version: str, traces, source: str = "") -> str:
    """Первая причина, по которой запись модели не годится; пусто — годится. traces — регулярка
    следов установки или None; source — исходный материал вопроса модели."""
    card = re.search(r"\bhr\.[\w.-]+", entry)
    quote = quoted_from(entry, source)
    if card:
        return f"id карточки «{card.group(0)}»"
    if quote is not None:
        return f"цитата в «»: {quote}"
    if traces and (trace := traces.search(entry)):
        return f"след установки: {trace.group(0)}"
    if top_number(entry) != version:
        return f"номер в заголовке не {version}"
    title = top_title(entry) or ""
    if jargon := release_notes.жаргон_в(title):
        return f"жаргон в заголовке: {jargon}"
    if errand := release_notes.поручение_в(title.partition(f"Выпуск {version} — ")[2]):
        return f"поручение человеку в заголовке: {errand}"
    return "; ".join(release_notes.отказы(entry, set()))


def merged_after(log: str, since: int) -> list[str]:
    """id карточек, у которых ВСЕ коммиты диапазона слиты позже since (секунды): их запись смены,
    начатая в since, описать не могла. Карточка, слитая до записи и дополненная после, — описана.
    log — `git log --format=%x1e%ct%n%B`."""
    first: dict[str, int] = {}
    for chunk in log.split("\x1e"):
        stamp, _, body = chunk.strip().partition("\n")
        for task_id in task_ids(body):
            first[task_id] = min(first.get(task_id, int(stamp)), int(stamp))
    return sorted(task_id for task_id, stamp in first.items() if stamp > since)


def append_top(text: str, fixed: list[str], added: list[str]) -> str:
    """Пункты — в конец своих подразделов ВЕРХНЕЙ записи (подраздела нет — новый в конце записи);
    пункт, который уже есть в записи дословно, не повторяется. Прочий текст записи не трогается."""
    start = text.find("\n## ") + 1
    if not start:
        return text
    end = text.find("\n## ", start) + 1 or len(text)
    present = {item for items in release_notes.записи(text[start:end])[0][1].values() for item in items}
    lines = text[start:end].split("\n")
    for name, items in (("Исправлено", fixed), ("Добавлено", added)):
        new = [f"- {item}" for item in items if item not in present]
        if not new:
            continue
        head = lines.index(f"### {name}") if f"### {name}" in lines else 0
        stop = next((i for i in range(head + 1, len(lines)) if lines[i].startswith("### ")), len(lines))
        if not head:
            stop, new = len(lines), ["", f"### {name}", "", *new]
        last = max(i for i in range(head, stop) if lines[i].strip())
        lines[last + 1:last + 1] = new
    return text[:start] + "\n".join(lines) + text[end:]


def drop_top(text: str) -> str:
    """Текст без верхней записи: поезд заменяет свою, когда номер выпуска сменился."""
    start = text.find("\n## ")
    end = text.find("\n## ", start + 1)
    return text if start < 0 else text[:start + 1] + (text[end + 1:] if end >= 0 else "")


def insert_top(text: str, new_entry: str) -> str:
    """Запись — над самой верхней: новые сверху, шапка файла остаётся."""
    cut = text.find("\n## ")
    if cut < 0:
        return text.rstrip("\n") + "\n\n" + new_entry
    return text[:cut + 1] + new_entry + "\n" + text[cut + 1:]


def main(argv: list[str]) -> int:
    """`waiting <карта> <архив> <показать>`: id карточек со стандартного входа (первое слово строки) —
    текст «N — названия» для канала; им же пользуется publish.sh."""
    if len(argv) != 5 or argv[1] != "waiting":
        print(main.__doc__)
        return 2
    ids = [line.split()[0] for line in sys.stdin.read().splitlines() if line.strip()]
    maps = [path.read_text(encoding="utf-8") for path in map(Path, argv[2:4]) if path.is_file()]
    print(waiting(ids, tasks_by_id(*maps), int(argv[4])))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
