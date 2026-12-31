#!/usr/bin/env python3
"""Проба: сказанное владельцу и счёт бед перепроверки переживают убитый и снятый ход поезда.

    python3 scripts/test_train_news.py [--случай <имя>] [--список]

  * ход, убитый на отправке вести, остаётся в журнале, а несказанное — отказ и превышение срока —
    говорит следующий ход, и один раз (scripts/lib/train_news.py);
  * удача перепроверки master-red без открытых тревог рвёт счёт бед «подряд»;
  * перепроверка, снятая сигналом, оставляет строку беды (scripts/release-train.py);
  * имя проверки с запятой читается из журнала целиком, а красная под неузнанным именем держит срез;
  * новость — код этого выпуска, а не закрытие карточки; слова владельца названием ему не возвращаются.

Стенд и разбор доводов — test_release_train.py. Дверь мутаций поезда — его же HARNESS_RELEASE_TRAIN.
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_release_train as base  # noqa: E402  стенд поезда — один на все его пробы
from test_release_train import (  # noqa: E402
    GOOD_ANSWER, LIB, RED, RELEASED, RELEASED3, STILL_RED, Stand, at, check, commit, gates_calls, git, later_labeled,
    master_red, model_calls, model_stand, recheck_alerts, recheck_stand, rechecks, reds_retry, sent_notes, skips,
    still_open, stub_select, troubles)


def case_recheck_idle_success(root: Path) -> None:
    # Поломка, которую ловит: удача без открытых тревог строки не пишет, и беды, между которыми она
    # была, считаются «подряд» — лишняя карточка починки.
    s, _, _ = recheck_stand(root, "удача-без-открытых", ("проба-икс",))
    settled = ["--resolve", "train-recheck:failed"]
    for number, (broken, opened, want) in enumerate(((True, ["проба-икс"], ["refused"]), (False, [], ["refused", "ok"]),
                                                     (True, ["проба-икс"], ["refused", "ok", "refused"])), start=1):
        (s.logs / "open-broken").unlink(missing_ok=True)
        if broken:
            (s.logs / "open-broken").write_text("", encoding="utf-8")
        s.write_json("open-keys.json", [master_red(n) for n in opened])
        s.train("--ход", "--на", at(f"{10 + 2 * number}:05"))
        outcomes = [json.loads(line)["outcome"] for line in
                    (s.logs / "release-train-run.jsonl").read_text(encoding="utf-8").splitlines()
                    if '"train.recheck"' in line]
        check(f"удача-без-открытых: выпуск {number}, тревоги нет", (2, want, [settled] if number > 1 else []),
              (s.day().get("состояние"), outcomes, recheck_alerts(s)))
        _, package = later_labeled(s)
        released = {"состояние": "выпущен", "тег": f"v0.{number + 2}.0"}
        s.plan({"head": released, package: released})


def case_recheck_terminated(root: Path) -> None:
    # Поломка, которую ловит: снятая сигналом перепроверка не оставляет строки, счёт бед её не видит.
    s, _, _ = recheck_stand(root, "перегон-снят", ("проба-икс",), сон=300)
    s.mark_said()
    train = s.start("--ход", "--на", at("12:05"))
    started, waited = s.logs / "gates-calls.jsonl", time.monotonic()
    while not started.exists() and train.poll() is None and time.monotonic() - waited < 120:
        time.sleep(0.1)
    train.terminate()
    train.communicate(timeout=60)
    check("перегон-снят: код — SIGTERM, строка беды называет проверки, тревога открыта", (143, [["проба-икс"]], 1, 1),
          (train.returncode, [r.get("имена") for r in rechecks(s)], len(troubles(s)), len(still_open(s))))


def case_refusal_killed_or_lost(root: Path) -> None:
    # Ход, убитый во время отправки вести, остаётся в журнале, а несказанное повторяет следующий ход:
    # весть об отказе и весть о сроке. Доставленная весть не повторяется. Поломки, которые ловит: запись
    # хода после отправки; отказ чек-листа без учёта доставки; весть о сроке в памяти убитого хода.
    slow = {"печать": "замок 6г · типовая копия: превышение срока: 99 с"}
    for name, step in (("убит-на-красной", {**RED, **slow}), ("убит-на-чек-листе", {"состояние": "чек-лист", **slow})):
        s = Stand(root, name)
        sender = s.proj / "scripts" / "tg_send.sh"
        works = sender.read_text(encoding="utf-8")
        # Родитель отправителя — сам поезд: снят, пока весть в пути.
        sender.write_text("#!/usr/bin/env bash\nkill -9 $PPID\nexit 1\n", encoding="utf-8")
        s.plan({"head": step, s.p2: step})
        s.go()
        check(f"{name}: запись хода есть, владелец не знает", [False],
              [r["data"].get("владелец_знает") for r in s.rows("train.day")])
        sender.write_text(works, encoding="utf-8")
        quick = {key: value for key, value in step.items() if key != "печать"}
        said = []
        for number, when in enumerate(("13:10", "14:20")):
            _, package = s.add_slice(f"hr.next{number}")
            s.plan({"head": quick, s.p2: quick, package: quick})
            s.mark_said()
            s.train("--ход", "--на", at(when))
            said.append([("Поезд не ушёл" in m, "превышение срока" in m) for m in s.said()])
        check(f"{name}: следующий ход говорит об отказе и о сроке, дальше молчание", [[(True, True)], []], said)


def case_comma_name(root: Path) -> None:
    # Красная с запятой в имени перепроверена красной, а поезд идёт полным ходом 40 минут. Поломки,
    # которые ловит: имя из журнала распалось по запятой, и среди красных его нет; позеленевшая с
    # запятой не узнана, и весть о ней, снова красной, молчит.
    name, halves = "проба-икс, один сигнал", ["проба-икс", " один сигнал"]
    # publish.sh удваивает пробел после запятой внутри имени (paste -sd, и sed 's/,/, /g').
    step = {**RED, "красные": "проба-икс,  один сигнал, проба-игрек"}
    s, s3, p3 = reds_retry(root, "запятая-держит", (name,), first=step, нет=halves)
    stub_select(s, f"{name}|проба-икс")
    s.train("--ход", "--на", at("12:10"))
    check("запятая-держит: перепроверены настоящие имена", [[[name, "проба-игрек"], s3, p3]], gates_calls(s))
    check("запятая-держит: срез пропущен, publish.sh не зван", (1, [STILL_RED]),
          (len(s.published_args()), [d.get("причина") for d in skips(s)]))
    s.train("--ход", "--на", at("13:15"))
    check("запятая-держит: имя из пропуска следующий заход читает целиком", [name], (gates_calls(s) or [[[]]])[-1][0])
    g, _, _ = reds_retry(root, "запятая-позеленела", (), first=step, then=step)
    stub_select(g, f"{name}|проба-икс")
    g.train("--ход", "--на", at("12:10"))
    check("запятая-позеленела: зелёная в проверке и снова красная — весть с целым именем", (2, [True]),
          (len(g.published_args()), [name in text for text in g.said()]))


def case_unknown_red_holds(root: Path) -> None:
    # Проверку разбили на части: судья красен на «проба-икс 2/3», а прошлый ход знал «проба-икс».
    # Поломка, которую ловит: красная под неузнанным именем пускает полный ход.
    s, _, _ = reds_retry(root, "красная-не-узнана", ("проба-икс",))
    judge = s.proj / "scripts" / "judge-slice.sh"
    judge.unlink()
    judge.write_text("#!/usr/bin/env bash\nwhile [ \"$1\" != --журнал ]; do shift; done\n"
                     "echo '  ПЛОХО · проба-икс 2/3 (код 1)' >> \"$2\"\nexit 1\n", encoding="utf-8")
    _, output = s.train("--ход", "--на", at("12:10"))
    check("красная-не-узнана: срез держит, названа новая красная", (1, [(STILL_RED, "проба-икс 2/3")]),
          (len(s.published_args()), [(d.get("причина"), d.get("красные")) for d in skips(s)]))
    check("красная-не-узнана: журнал говорит, что прошлых имён нет", True, "прошлых имён среди красных нет" in output)


# Настоящая карточка: название снял автомат, суть — цитата владельца.
CONNECTOR_TITLE = "А тебе надо подготовить коннектор (для виджета на телефон: актуальное состояние каждого аккаунта, проценты рас"
CONNECTOR_DEV_MAP = f"""lines:
  - id: harness
    tasks:
      - id: hr.connector
        status: wip
        завёл: scripts/map-from-message.py
        глубина: {{ уровень: обычная, характер: разработка }}
        title: "{CONNECTOR_TITLE}"
        summary: "Владелец 2026-12-22 в канал: «И мне нужен на телефон виджет. Виджет сделает клод коворк». Карточка заведена КОДОМ."
        checklist:
          - {{ label: "Молчащая сессия не закрывает замер", done: false, summary: "Виджет берёт цифру с самыми поздними данными." }}
"""


def connector_stand(root: Path, name: str, coded: bool) -> Stand:
    """Коннектор уехал прошлым выпуском в работе; в этом карточка закрыта — с правкой кода или без."""
    s = model_stand(root, name, {"ответ": GOOD_ANSWER}, CONNECTOR_DEV_MAP, ("hr.map-keeper",),
                    "hr.connector")
    first = git(s.pkg, "rev-parse", "HEAD")
    s.plan({first: RELEASED})
    s.go()
    (s.proj / "dev-map.yaml").write_text(CONNECTOR_DEV_MAP.replace("status: wip", "status: test").replace(
        "done: false", "done: true"), encoding="utf-8")
    if coded:
        (s.proj / "код.txt").write_text("правка\n", encoding="utf-8")
        git(s.proj, "add", "-A")
        commit(s.proj, "Запись агента не идёт по подложенной ссылке\n\nDev-Map: hr.connector")
    _, second = s.add_slice("hr.map-keeper")
    s.plan({first: RELEASED, second: RELEASED3})
    s.go(day="2026-11-19")
    return s


def case_news_worked_before(root: Path) -> None:
    # Поломка, которую ловит: суть и готовые части карточки, работавшей у владельца и раньше, идут модели
    # новостью, и весть объявляет её появление; закрытие без правки кода — новость.
    s = connector_stand(root, "работало-раньше", True)
    asked = [call["вопрос"] for call in model_calls(s)]
    question = asked[-1] if asked else ""
    check("работало-раньше: модель спрошена раз, ей названа правка этого выпуска", (1, True),
          (len(asked), "Запись агента не идёт по подложенной ссылке" in question.partition("работало и раньше")[2]))
    check("работало-раньше: сути карточки и прежних частей в вопросе нет", [],
          [w for w in ("нужен на телефон виджет", "коворк", "поздними данными") if w in question])
    s = connector_stand(root, "закрыта-без-кода", False)
    check("закрыта-без-кода: модель не звана, новость не выдумана", (0, False),
          (len(model_calls(s)), "подготовить коннектор" in sent_notes(s) or "поздними данными" in sent_notes(s)))
    text = (s.said() or [""])[0]
    check("закрыта-без-кода: владельцу честное число без его цитаты", "Закончено задач: 1.  Ждут твоей проверки: 1.",
          text[text.find("Закончено задач"):])


def case_waiting_owner_words(root: Path) -> None:
    # Поломка, которую ловит: название, снятое автоматом с сообщения владельца, возвращается ему
    # цитатой; переписанное название не показано; признак переживает переписывание.
    sys.path.insert(0, str(LIB))
    import release_draft
    raw = {"id": "hr.raw", "title": CONNECTOR_TITLE, "завёл": "scripts/map-from-message.py"}
    check("ждут-слова-владельца: карточка без отпечатка", "1", release_draft.waiting(["raw"], {"raw": raw}, 3))
    marked = {**raw, "title_auto": release_draft.title_mark(CONNECTOR_TITLE)}
    renamed = {**marked, "title": "Виджет аккаунтов: верны ли цифры"}
    brief = {**marked, "коротко": "Цифры виджета"}
    own = {"id": "hr.own", "title": "Очередь не стоит", "завёл": "смена"}
    tasks = {"raw": raw, "marked": marked, "renamed": renamed, "brief": brief, "own": own}
    for ids, want in ((["marked"], "1"), (["renamed"], "1 — Виджет аккаунтов: верны ли цифры"),
                      (["brief"], "1 — Цифры виджета"), (["own", "raw", "marked"], "3 — Очередь не стоит и ещё 2"),
                      (["raw", "own"], "2 — Очередь не стоит и ещё 1"), (["нет-в-карте"], "1 (служебные)")):
        check(f"ждут-слова-владельца: {', '.join(ids)}", want, release_draft.waiting(ids, tasks, 3))


if __name__ == "__main__":
    base.CASES = (case_recheck_idle_success, case_recheck_terminated, case_refusal_killed_or_lost, case_comma_name,
                  case_unknown_red_holds, case_news_worked_before, case_waiting_owner_words)
    sys.exit(base.main(sys.argv[1:]))
