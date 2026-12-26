#!/usr/bin/env python3
"""Бумага ревью: где лежит и чем кончилась — одна договорённость на всех судей.

Скил работы агентов кладёт отчёты ревьюеров в .tasks/<id>/review/*.md, а
исторически ревью лежит рядом со спекой как <спека>-REVIEW.md. Когда каждый
судья (check-pipeline.py, pipeline.py) знал только одно место, сделанное
ревью для другого не существовало и смене печаталось «НЕТ».

Наличия файла мало: общая бумага одной спеки закрывала шаг карточкам, которых не
судила, и с выводом «не сливать». Смысл прозы не угадывается: карточку закрывает
только строка принятого вида, всё прочее — отказ.
"""
import re
from pathlib import Path

# Не только «Вердикт:»: отказ пишут и заголовком, и через тире, а новый круг сам требует вывода ниже.
VERDICT = re.compile(r"вердикт[^:\n]{0,40}:|^[\s#>|*_-]*вердикт\b|^#.*\bкруг\w*\W*\d", re.I)
ACCEPTED = re.compile(r"[\s#*_-]*вердикт[\s*_]*:[\s*_]*(?:сливать|принять)[\s*_.]*", re.I)
# Вывод в блоке кода — пример формата или чужая цитата.
FENCED = re.compile(r"^ *```[^`\n]*\n.*?^ *```", re.M | re.S)


def spec_review_path(root, task_id, spec):
    """Путь существующего ревью спеки либо None; для сообщения «нет» — beside_spec()."""
    beside = beside_spec(root, spec)
    if beside and beside.is_file():
        return beside
    if task_id:
        found = sorted((Path(root) / ".tasks" / task_id / "review").glob("*.md"))
        if found:
            return found[-1]      # круги нумеруют в имени: последний — позже
    return None


def beside_spec(root, spec):
    """Канонический путь «рядом со спекой»: туда кладут, когда ревью ещё нет."""
    if not spec:
        return None
    base = Path(root) / spec
    return base.with_name(base.stem + "-REVIEW" + base.suffix)


def names_task(text, task_id):
    """Бумага называет карточку; «hr.x-prod-debt» — другая карточка, не «hr.x»."""
    return re.search(rf"(?<![\w.-]){re.escape(task_id)}(?![\w-])", text) is not None


def paper_debt(root, paper, task_id):
    """Чем бумага ревью не годится карточке; «» — годится. Каталог вместо файла — вывода нет."""
    text = paper.read_text(encoding="utf-8", errors="replace") if paper.is_file() else ""
    own = paper.resolve().is_relative_to((Path(root) / ".tasks" / task_id).resolve())
    if not own and not names_task(text, task_id):
        return (f"бумага не называет {task_id}: если её работа здесь судилась, ревьюер вписывает "
                "строку с этим id, иначе нужно своё ревью")
    lines = [line for line in FENCED.sub("", text).splitlines() if VERDICT.search(line)]
    if lines and ACCEPTED.fullmatch(lines[-1]):
        return ""
    found = f"последний вывод — «{lines[-1].strip()[:90]}»" if lines else "строки «Вердикт:» нет"
    return (f"{found}. Закройте находки; повторный круг ревью дописывает вниз файла отдельную "
            "строку «Вердикт: сливать» или «Вердикт: принять», без слов после неё; пишет её ревьюер, не автор работы")


def closing_debts(root, task_id, papers):
    """Беды бумаг закрываемой карточки. Из .tasks/<id>/review/ судится каждая: отказ любого держит."""
    each = {*papers, *(Path(root) / ".tasks" / task_id / "review").glob("*.md")}
    return [f"{paper.relative_to(root)}: {debt}" for paper in sorted(each)
            if paper.exists() and (debt := paper_debt(root, paper, task_id))]
