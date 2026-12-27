#!/usr/bin/env python3
"""Бумага ревью: где лежит и чем кончилась — одна договорённость на всех судей.

Скил работы агентов кладёт отчёты ревьюеров в .tasks/<id>/review/*.md, а
исторически ревью лежит рядом со спекой как <спека>-REVIEW.md. Когда каждый
судья (check-pipeline.py, pipeline.py) знал только одно место, сделанное
ревью для другого не существовало и смене печаталось «НЕТ».

Наличия файла мало: общая бумага одной спеки закрывала шаг карточкам, которых не
судила, и с выводом «не сливать». Смысл прозы не угадывается: вывод — последняя
непустая строка файла, и карточку закрывают только две её формы.
"""
import re
from collections import defaultdict
from pathlib import Path

ACCEPTED = ("Вердикт: сливать", "Вердикт: принять")
ROUND = re.compile(r"(?:круг|round|(?<![^\W_])r)[\W_]*(\d+)", re.I)


def spec_review_path(root, task_id, spec):
    """Путь существующего ревью спеки либо None; для сообщения «нет» — beside_spec()."""
    beside = beside_spec(root, spec)
    if beside and beside.is_file():
        return beside
    if task_id:
        return max(last_rounds(review_files(root, task_id)), default=None)
    return None


def review_files(root, task_id):
    return set((Path(root) / ".tasks" / task_id / "review").glob("*.md"))


def reviewer_round(path):
    """(ревьюер, круг) по имени файла. Прочие цифры — часть имени ревьюера: «часть-2» не круг 2."""
    number = ROUND.search(path.stem)
    words = re.findall(r"[^\W_]+", ROUND.sub(" ", path.stem).lower())
    return (path.parent, *words), int(number[1]) if number else 1


def last_rounds(files):
    """Последний круг каждого ревьюера: чужой поздний круг его отказ не снимает."""
    rounds = defaultdict(list)
    for path in files:
        reviewer, number = reviewer_round(path)
        rounds[reviewer].append((number, path))
    return {path for each in rounds.values() for order, path in each if order == max(each)[0]}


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
    last = text.rstrip().rpartition("\n")[2]     # отступ слева остаётся: это пример, не вывод
    if last in ACCEPTED:
        return ""
    return (f"последняя строка — «{last[:90] or 'пусто'}». Закройте находки; затем ревьюер, не автор работы, "
            "дописывает последней строкой файла «Вердикт: сливать» или «Вердикт: принять», ниже ничего. "
            "Новый круг в review/ — файл с тем же именем и своим номером: ревью-круг-1.md, ревью-круг-2.md")


def closing_debts(root, task_id, papers):
    """Беды бумаг закрываемой карточки. Из .tasks/<id>/review/ судится последний круг каждого ревьюера."""
    files = review_files(root, task_id)
    last = last_rounds(files)
    each = (set(papers) | last) - (files - last)
    return [f"{paper.relative_to(root)}: {debt}" for paper in sorted(each)
            if paper.exists() and (debt := paper_debt(root, paper, task_id))]
