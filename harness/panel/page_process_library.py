"""Раздел «Процессы»: оформление, числа и ячейки, библиотека процессов с отбором."""
import datetime as dt
import html
import urllib.parse

# ───────────────────────── раздел «Процессы» ─────────────────────────

# Ширины: ничего жёстче 360 px вне @media (min-width…); таблицы на узком экране
# складываются в блоки по data-label, горизонтальной прокрутки у страницы нет.
PROCESS_STYLE = """
html{scroll-behavior:smooth}
a{color:var(--оранж)}
a.пилюля{color:var(--текст);text-decoration:none}
a.пилюля.вкл{background:linear-gradient(135deg,var(--оранж),var(--фиолет));
  border-color:transparent;color:#fff;font-weight:600}
.раздел .пилюля,.якоря .пилюля{font-size:.88rem}
.раздел .мелко{font-size:.9rem}
.якоря{display:flex;flex-wrap:wrap;gap:8px;margin:0 2px 18px}
.раздел{margin-top:16px;scroll-margin-top:12px}
.раздел .карта{padding:12px 14px}
.раздел .карта h2{margin:0 0 6px}
.раздел > h2{font-size:1.1rem;margin:0 2px 4px}
.раздел > .мелко{margin:0 2px 12px}
.фильтры{display:flex;flex-wrap:wrap;gap:8px;align-items:center;margin:0 0 12px}
.фильтры form{display:flex;flex:1 1 200px;gap:8px;min-width:0}
.фильтры input[type=text]{font:inherit;flex:1;min-width:0;padding:8px 14px;border-radius:99px;
  border:1px solid var(--рамка);background:var(--карта2);color:var(--текст)}
.карточки{display:grid;gap:14px;grid-template-columns:minmax(0,1fr)}
.карточка{background:var(--карта);border:1px solid var(--рамка);border-radius:20px;
  padding:14px 16px;overflow-wrap:anywhere;min-width:0}
.карточка h3{margin:0 0 8px;font-size:1.02rem;font-weight:650;line-height:1.3}
.метки{display:flex;flex-wrap:wrap;gap:6px;margin-bottom:8px}
.серая{opacity:.8}
.расписание{color:var(--тихо);font-size:.9rem;margin-bottom:6px}
.что{margin:0 0 8px;font-size:.92rem}
details{margin-top:8px}
summary{cursor:pointer;color:var(--тихо);font-size:.9rem}
.класс{background:var(--карта2);border:1px solid var(--рамка);border-radius:20px;padding:12px 14px;margin:0 0 12px}
.класс > summary{color:var(--текст);font-size:1rem;font-weight:600;line-height:1.35}
.класс .итог-класса{display:block;color:var(--тихо);font-size:.9rem;font-weight:400}
.класс > .карточки,.класс > .мелко{margin-top:12px}
.подробно{margin-top:8px;font-size:.9rem}
.подробно dt{color:var(--тихо);margin-top:8px}
.подробно dd{margin:2px 0 0}
.подробно ul{margin:2px 0 0;padding-left:18px}
.файлы{font-size:.75rem;color:var(--тихо);word-break:break-all}
.итоги{display:grid;gap:8px;grid-template-columns:repeat(2,minmax(0,1fr));margin:12px 0}
.итог{background:var(--карта);border:1px solid var(--рамка);border-radius:16px;padding:10px 12px;min-width:0}
.итог .число{font-size:1.4rem;line-height:1.2;overflow-wrap:anywhere}
.группы{display:grid;gap:10px;grid-template-columns:minmax(0,1fr);margin:12px 0}
.доля{margin-top:3px;padding:2px 8px;border-radius:8px;background-color:var(--карта2);
  background-image:linear-gradient(90deg,rgba(255,90,31,.45),rgba(124,92,255,.45));
  background-repeat:no-repeat;background-size:var(--ширина,0) 100%}
.доля-строка{display:flex;justify-content:space-between;gap:10px;font-size:.9rem;line-height:1.3}
.доля-строка span:first-child{min-width:0;overflow-wrap:anywhere}
.доля-строка span:last-child{white-space:nowrap}
.таблица{width:100%;border-collapse:collapse;font-size:.9rem}
.таблица th{text-align:left;color:var(--тихо);font-weight:500;padding:6px 8px;
  border-bottom:1px solid var(--рамка)}
.таблица td{padding:7px 8px;border-bottom:1px solid var(--рамка);vertical-align:top;overflow-wrap:anywhere}
.тихо{color:var(--тихо)}
.пусто{padding:14px 16px;color:var(--тихо)}
@media (min-width:700px){
  .карточки{grid-template-columns:repeat(auto-fit,minmax(320px,1fr))}
  .итоги{grid-template-columns:repeat(4,minmax(0,1fr))}
}
@media (min-width:900px){
  .группы{grid-template-columns:repeat(2,minmax(0,1fr))}
}
@media (max-width:600px){
  .таблица,.таблица tbody,.таблица tr{display:block}
  .таблица thead{display:none}
  .таблица tr{background:var(--карта);border:1px solid var(--рамка);border-radius:16px;
    padding:6px 12px;margin-bottom:8px}
  .таблица td{display:grid;grid-template-columns:minmax(0,7.5em) minmax(0,1fr);gap:6px;
    border-bottom:0;padding:2px 0;line-height:1.3}
  .таблица td::before{content:attr(data-label);color:var(--тихо)}
  .таблица td:first-child{display:flex;flex-wrap:wrap;align-items:baseline;gap:2px 12px;font-weight:600;padding-bottom:5px}
  .таблица td:first-child details{margin-top:0;font-weight:400}
  .таблица td:first-child::before{display:none}
  .таблица td.пуст{display:none}
  .расходы tr{display:grid;grid-template-columns:minmax(0,1fr) minmax(0,1fr);gap:0 10px;padding:4px 10px;font-size:13px}
  .расходы td{display:block;overflow-wrap:anywhere;padding:0;line-height:1.25}
  .расходы td::before{content:attr(data-label) ": ";color:var(--тихо)}
  .расходы td:first-child{display:block;font-weight:600;padding-bottom:0}
  .расходы td[data-label="Запуски"]{grid-column:1 / -1}
  .расходы td[data-label="Состояние"]::before,.расходы td:first-child::before{display:none}
  .расходы td[data-label="Состояние"]{text-align:right}
  .расходы td[data-label="Состояние"] .мелко{display:block;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
}
"""

PROCESS_WINDOWS = {"24ch": ("24ч", "24 ч"), "7d": ("7д", "7 сут")}
PROCESS_NOW_WINDOW = "сейчас"          # «10 мин» — отдельный столбец таблицы, не вкладка
PROCESS_SHOWN = 20
PROCESS_ROLLUP = "Системные службы сервера"
PROCESS_TABLE_KINDS = ("constant", "scheduled", "boot")
PROCESS_SUMMED = ("доля_ёмкости_проц", "ядро_ч", "память_пик_мб", "токены", "доля_токенов_проц", "запусков")
PROCESS_WHY_LIMIT = 120
PROCESS_WINDOW_HOURS = {"24ч": 24, "7д": 168}
PROCESS_PROTECTED_STATES = ("failed", "skipped", "stopped", "unknown")
PROCESS_STATE_COLORS = {"running": "зелёная", "done": "зелёная", "failed": "красная", "stopped": "жёлтая",
                        "skipped": "жёлтая", "disabled": "жёлтая"}
PROCESS_SORTS = {"cpu": "ядро_ч", "mem": "память_пик_мб", "runs": "запусков", "tok": "токены"}
PROCESS_FILTER_CLASSES = ("фоновый", "по внутреннему действию", "сторонний")
PROCESS_FILTER_STATES = {"idut": "включены", "pogasheny": "погашены ключом", "isklyucheniya": "исключения"}
PROCESS_CLASS_WORDS = {"фоновый": "фоновый: работает сам, по расписанию или службой",
                       "по внутреннему действию": "по внутреннему действию: запускается действием, не по времени",
                       "сторонний": "сторонний: чужая программа на сервере"}
PROCESS_LABELS = {"claude-session": "Основная сессия Claude", "helpers": "Помощники",
                  "helpers: без метки": "Помощники без метки", "модель: голова без метки": "Основная модель без метки",
                  "ask-the-model": "Вопрос модели", "cgroup-корень": "Корень cgroup",
                  "прочее": "Прочие процессы сервера"}
PROCESS_CRON_PREFIX = "крон:"
PROCESS_CLASS_TITLES = {"фоновый": "Фоновые процессы", "по внутреннему действию": "Процессы по внутреннему действию",
                        "сторонний": "Сторонние процессы"}
PROCESS_BARS = (("cpu", "Ядра: доля ёмкости", "доля_ёмкости_проц", "%"),
                ("mem", "Память: пик", "память_пик_мб", "МБ"),
                ("runs", "Запуски: доля времени", "доля_запусков_проц", "%"),
                ("tok", "Токены: доля", "доля_токенов_проц", "%"))
PROCESS_BARS_SHOWN = 8
PROCESS_CORE_SLACK = 1.1
PROCESS_PARALLEL = "helpers"
PROCESS_ACCURACY = {"сервер": "доля делит итог cgroup по дереву процессов",
                    "запуски": "время запусков оценено по меткам и транскриптам",
                    "токены": "владелец вызова определён по журналам и транскриптам"}


def _e(value) -> str:
    return html.escape(str(value))


def _p_number(value):
    if value is None:
        return None
    if isinstance(value, int) or value >= 1000:
        return f"{round(value):,}".replace(",", " ")
    text = f"{value:.3g}"
    return (f"{value:.0f}" if "e" in text else text).replace(".", ",")


def _p_gb(value) -> str:
    return f"{value / 2**30:.1f}".replace(".", ",").removesuffix(",0") + " ГБ"


def _p_missing() -> str:
    return '<span class="тихо">не измерено</span>'


def _p_cell(text, accuracy: str = "точно", kind: str = "сервер", unit: str = "") -> str:
    """Число ячейки: None — «не измерено», оценка — «≈» с пояснением в title."""
    if text is None:
        return _p_missing()
    text = f"{text}{unit}"
    if accuracy == "≈":
        return f'<span title="оценка: {_e(PROCESS_ACCURACY[kind])}">≈ {_e(text)}</span>'
    return _e(text)


def _p_href(params: dict, fragment: str, **change) -> str:
    merged = {**params, **change}
    shown = {k: v for k, v in merged.items() if v}
    return "/processy" + ("?" + _e(urllib.parse.urlencode(shown)) if shown else "") + "#" + fragment


def _p_name(ident: str, names: dict) -> str:
    if ident in PROCESS_LABELS:                       # короткие подписи владельцу важнее длинных названий библиотеки
        return PROCESS_LABELS[ident]
    if ident in names:
        return names[ident]
    unit, sep, tail = ident.partition(": ")
    if sep and tail == "неразмечено":
        return f"Не разобрано ({unit})"
    if ident.startswith(PROCESS_CRON_PREFIX):
        return f"Задание крона без метки ({ident.removeprefix(PROCESS_CRON_PREFIX)})"
    return ident


def _p_when(moment: float, now: float) -> str:
    stamp, today = dt.datetime.fromtimestamp(moment), dt.datetime.fromtimestamp(now)
    days = (stamp.date() - today.date()).days
    day = {0: "сегодня", 1: "завтра", -1: "вчера"}.get(days, stamp.strftime("%d.%m"))
    return f"{day} {stamp:%H:%M}"


def _p_span(seconds: float) -> str:
    minutes = round(abs(seconds) / 60)
    return f"{minutes} мин" if minutes < 60 else f"{minutes // 60} ч {minutes % 60} мин" if minutes < 1440 else f"{minutes // 1440} сут"


def _p_duration(seconds) -> str:
    if seconds is None:
        return "не измерено"
    seconds = float(seconds)
    return f"{seconds:.0f} с" if seconds < 90 else _p_span(seconds)


# ── библиотека ──

def _p_state_pill(card: dict) -> str:
    state = card["состояние"]
    if state == "идёт":
        return '<span class="пилюля зелёная">идёт</span>'
    if card.get("режим"):
        return f'<span class="пилюля жёлтая">{_e(card["режим"])}</span>'
    if state == "погашен":
        return '<span class="пилюля жёлтая">погашен выключателем</span>'
    if state == "снят":
        return '<span class="пилюля красная">снят</span>'
    if state == "иное":
        return f'<span class="пилюля жёлтая">{_e(card["статус"])}</span>'
    return '<span class="пилюля серая">вне выключателя</span>'


def _p_measure(measure) -> str:
    week = measure.get("неделя") if isinstance(measure, dict) else None
    if not week:
        return "не измерено"
    parts = []
    server, runs, tokens = week.get("сервер"), week.get("запуски"), week.get("токены")
    if server:
        parts.append(f"ядро-часов {_p_number(server['ядро_часов'])}, память пик {_p_number(server['память_пик_мб'])} МБ")
    if runs:
        parts.append(f"запусков {_p_number(runs['запусков'])}")
    if tokens:
        parts.append(f"токены {_p_number(tokens['всего'])} ({_p_number(tokens['доля_проц'])} %)")
    covered = week.get("покрытие_ч") or 0
    note = f" · неделя неполная: данных {_p_number(covered)} ч из 168" if covered < 168 else ""
    return ("; ".join(parts) or "не измерено") + note


def _p_details(card: dict) -> str:
    rows = [("Класс", PROCESS_CLASS_WORDS.get(card["класс"], card["класс"])),
            ("Как запускается", f"{card['запуск']}, {card['расписание']}")]
    if card["исключение"]:
        rows.append(("Основание исключения", card["исключение"]))
    if len(card["что_делает"]) > 150:
        rows.append(("Полностью", card["что_делает"]))
    out = "".join(f"<dt>{_e(k)}</dt><dd>{_e(v)}</dd>" for k, v in rows)
    if card["шаги"]:
        out += "<dt>Что делает по шагам</dt><dd><ul>" + "".join(f"<li>{_e(s)}</li>" for s in card["шаги"]) + "</ul></dd>"
    out += "".join(f"<dt>{_e(k)}</dt><dd>{_e(card[f])}</dd>" for k, f in (("Когда", "когда"), ("Без него", "без_него")) if card[f])
    if card["файлы"]:
        out += f'<dt>Файлы</dt><dd class="файлы">{_e(", ".join(card["файлы"]))}</dd>'
    out += f"<dt>Ресурсы</dt><dd>{_e(_p_measure(card['замер']))}</dd>"
    out += f'<dt>id</dt><dd class="файлы">{_e(card["id"])}</dd>'
    return f'<details><summary>подробнее</summary><dl class="подробно">{out}</dl></details>'


def _p_card(card: dict) -> str:
    short = card["что_делает"] if len(card["что_делает"]) <= 150 else card["что_делает"][:147].rstrip() + "…"
    tags = _p_state_pill(card) + ('<span class="пилюля">исключение</span>' if card["исключение"] else "")
    own = ('<div class="мелко">своя служба, ключом не гасится</div>'
           if card["запуск"] == "служба-проверок" and not card.get("режим") else "")
    return (f'<article class="карточка" data-id="{_e(card["id"])}"><h3>{_e(card["название"])}</h3>'
            f'<div class="метки">{tags}</div><div class="расписание">{_e(card["расписание"])}</div>'
            f'<p class="что">{_e(short)}</p>{own}{_p_details(card)}</article>')


def _p_match(card: dict, query: str) -> bool:
    return query in " ".join((card["название"], card["id"], card["что_делает"])).lower()


def _p_filters(cards: list, params: dict) -> str:
    def pill(label: str, count: int, key: str, value: str) -> str:
        chosen = params.get(key) == value
        link = _p_href(params, "lib", **{key: "" if chosen else value})
        return f'<a class="пилюля{" вкл" if chosen else ""}" href="{link}">{_e(label)} {count}</a>'
    counts = {"фоновый": 0, "по внутреннему действию": 0, "сторонний": 0}
    for card in cards:
        counts[card["класс"]] = counts.get(card["класс"], 0) + 1
    states = {"idut": sum(c["состояние"] == "идёт" for c in cards),
              "pogasheny": sum(c["состояние"] == "погашен" for c in cards),
              "isklyucheniya": sum(bool(c["исключение"]) for c in cards)}
    labels = {"фоновый": "фоновые", "по внутреннему действию": "по действию", "сторонний": "сторонние"}
    all_pill = (f'<a class="пилюля{"" if params.get("klass") else " вкл"}" '
                f'href="{_p_href(params, "lib", klass="")}">все {len(cards)}</a>')
    klass = "".join(pill(labels.get(k, k), n, "klass", k) for k, n in counts.items())
    state = "".join(pill(PROCESS_FILTER_STATES[k], n, "vkl", k) for k, n in states.items())
    hidden = "".join(f'<input type="hidden" name="{_e(k)}" value="{_e(v)}">'
                     for k, v in params.items() if v and k != "q")
    search = (f'<form method="get" action="/processy#lib">{hidden}'
              f'<input type="text" name="q" value="{_e(params.get("q", ""))}" placeholder="поиск">'
              f'<button>Найти</button></form>')
    return f'<div class="фильтры">{all_pill}{klass}</div><div class="фильтры">{state}{search}</div>'


def _p_group(cls: str, cards: list, filtered: bool) -> str:
    """Класс одной раскрывающейся группой: итог «идёт · погашено · исключений» виден и в закрытом виде."""
    running = sum(c["состояние"] == "идёт" for c in cards)
    stopped = sum(c["состояние"] == "погашен" for c in cards)
    exempt = sum(bool(c["исключение"]) for c in cards)
    title = PROCESS_CLASS_TITLES.get(cls, cls)
    parts = [f"{word} {count}" for word, count in (("идёт", running), ("погашено", stopped), ("исключений", exempt)) if count]
    summary = (f'{_e(title)} · {len(cards)}<span class="итог-класса">'
               f'{" · ".join(parts) or "ключ выключателя их не гасит"}</span>')
    meaning = f'<div class="мелко">{_e(PROCESS_CLASS_WORDS.get(cls, ""))}</div>' if cls in PROCESS_CLASS_WORDS else ""
    return (f'<details class="класс"{" open" if filtered else ""}><summary>{summary}</summary>{meaning}'
            f'<div class="карточки">{"".join(_p_card(c) for c in cards)}</div></details>')


def _p_library(library: dict, params: dict) -> str:
    if library.get("нет данных"):
        return f'<div class="карта">{_e(library["нет данных"])}</div>'
    cards = library["записи"]
    key = ("выключены ключом, работают только исключения" if library["ключ"] == "off"
           else "включены")
    note = (f'<div class="мелко">Фоновые процессы: {key} (исключений {library["исключений"]}). '
            f'Всё, что запускает работа сессии, ключ не трогает.</div>')
    shown = [c for c in cards
             if (not params.get("klass") or c["класс"] == params["klass"])
             and (params.get("vkl") != "idut" or c["состояние"] == "идёт")
             and (params.get("vkl") != "pogasheny" or c["состояние"] == "погашен")
             and (params.get("vkl") != "isklyucheniya" or c["исключение"])
             and (not params.get("q") or _p_match(c, params["q"].strip().lower()))]
    filtered = any(params.get(k) for k in ("klass", "vkl", "q"))
    by_class = {}
    for card in shown:
        by_class.setdefault(card["класс"], []).append(card)
    body = ("".join(_p_group(cls, group, filtered) for cls, group in by_class.items()) if shown
            else '<div class="карта пусто">Под фильтр ничего не попало</div>')
    return note + _p_filters(cards, params) + body
