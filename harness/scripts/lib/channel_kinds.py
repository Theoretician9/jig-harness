"""Вид сообщения владельцу → маршрут: «чат» (Bot API) или «капот» (журнал).

Таблица — данные harness/config/channel-kinds.yaml. Читателей два: дверь канала
(скрипт двери, через CLI: --разрешить, --записать) и разборщик отчётов (импортом:
load, alarm_judge), — поэтому модуль, а не копия словаря у каждого.

CLI:
  --разрешить <вид|""> сессия|демон  печать «<вид>\t<маршрут>»; пустой вид — умолчание
                   звонящего; вида нет — 4; данные не читаются — 2
  --записать <вид> <способ> <текст> [файл]  строка в журнал под капотом (код 0 — легла,
                   1 — нет); остальные поля строки — из окружения двери (HOOD_*)
  --selftest
"""
import os
import re
import sys
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))
import config  # noqa: E402
import copy_layer  # noqa: E402

ROUTES = ("чат", "капот")
UNKNOWN_KIND = 4
BAD_DATA = 2


def default_path() -> str:
    return os.environ.get("HARNESS_CHANNEL_KINDS") or str(
        config.корень_дерева(__file__) / "harness" / "config" / "channel-kinds.yaml")


def load(path: str | None = None) -> dict:
    """Таблица; живая — со своими видами и словами копии. Негодный слой таблицу пакета не роняет."""
    package = _load_file(path or default_path())
    if path or os.environ.get("HARNESS_CHANNEL_KINDS"):
        return package
    try:
        merged = copy_layer.with_layer("channel-kinds", package)
        alarm_judge(_valid(merged, "слой копии channel-kinds"))
    except (OSError, yaml.YAMLError, ValueError) as exc:
        print(f"channel_kinds: {exc} — беру таблицу пакета", file=sys.stderr)
        return package
    return merged


def _load_file(path: str) -> dict:
    try:
        data = yaml.load(Path(path).read_text(encoding="utf-8"), Loader=getattr(yaml, "CSafeLoader", yaml.SafeLoader))
    except (OSError, yaml.YAMLError) as exc:
        raise ValueError(f"{path}: не читается ({exc})") from exc
    return _valid(data, path)


def _valid(data, path: str) -> dict:
    kinds = (data or {}).get("виды") if isinstance(data, dict) else None
    if not isinstance(kinds, dict) or not kinds:
        raise ValueError(f"{path}: нет словаря «виды»")
    for kind, spec in kinds.items():
        if not isinstance(spec, dict) or spec.get("маршрут") not in ROUTES:
            raise ValueError(f"{path}: у вида «{kind}» маршрут не из {ROUTES}")
    defaults = data.get("умолчание") or {}
    for caller in ("сессия", "демон"):
        if defaults.get(caller) not in kinds:
            raise ValueError(f"{path}: умолчание «{caller}» не из видов")
    return data


def alarm_signs(data: dict | None = None) -> list[str]:
    """Слова, по которым весть под капотом считается бедой. ValueError — список негоден:
    разборщик без признаков слеп, это поломка данных, а не «беды нет». Не в load():
    дверь канала признаков не читает, и таблица без них не должна ломать отправку."""
    signs = (data or load()).get("признаки_беды")
    if not isinstance(signs, list) or not signs or not all(isinstance(w, str) and w for w in signs):
        raise ValueError(f"{default_path()}: «признаки_беды» — не список непустых строк")
    return signs


def alarm_judge(data: dict | None = None):
    """Судья «весть под капотом — беда»: текст → bool. ValueError — данные судьи негодны.

    Спокойные обороты («красных 0», «не потеряна») вырезаются, признак ищется в остатке:
    одно слово беды без его нуля или отрицания — уже беда."""
    data = data or load()
    signs = [sign.lower() for sign in alarm_signs(data)]
    try:
        calm = [re.compile(phrase, re.IGNORECASE) for phrase in data.get("спокойные_обороты") or []]
    except (re.error, TypeError) as exc:
        raise ValueError(f"{default_path()}: «спокойные_обороты» — {exc}") from exc

    def is_alarm(text: str) -> bool:
        for phrase in calm:
            text = phrase.sub(" ", text)
        low = text.lower()
        return any(sign in low for sign in signs)
    return is_alarm


def route(kind: str,data: dict | None = None) -> str:
    """KeyError — вида нет в таблице."""
    return (data or load())["виды"][kind]["маршрут"]


def write_hood_row(kind: str, method: str, text: str, file_path: str = "") -> bool:
    """Строка в журнал под капотом через events.emit: дверь должна знать, легла ли она.

    Файл вкладывается размером и sha256, имя и путь в журнал не идут (И-3)."""
    import events
    env = os.environ
    data = {"kind": kind, "level": env.get("HOOD_LEVEL", ""), "from_session": env.get("HOOD_SESSION") == "1",
            "method": method, "text": text}
    if env.get("HOOD_TASK_KEY"):
        data["task_key"] = env["HOOD_TASK_KEY"]
        data["task_rc"] = env.get("HOOD_TASK_RC", "")
    if file_path:
        import hashlib
        raw = Path(file_path).read_bytes()
        data["size"] = len(raw)
        data["sha256"] = hashlib.sha256(raw).hexdigest()
    return events.emit(env.get("HARNESS_SENDER") or "?", "hood.row", "ok", journal="under-hood", data=data)


def main(argv: list[str]) -> int:
    if argv[:1] == ["--selftest"]:
        return selftest()
    try:
        data = load()
    except ValueError as exc:
        print(f"channel_kinds: {exc}", file=sys.stderr)
        return BAD_DATA
    if argv[:1] == ["--разрешить"] and len(argv) == 3 and argv[2] in ("сессия", "демон"):
        kind = argv[1] or data["умолчание"][argv[2]]
        try:
            print(f"{kind}\t{route(kind, data)}")
        except KeyError:
            print(f"channel_kinds: неизвестный вид «{kind}»; известны: {' '.join(data['виды'])}",
                  file=sys.stderr)
            return UNKNOWN_KIND
        return 0
    if argv[:1] == ["--записать"] and len(argv) in (4, 5):
        return 0 if write_hood_row(*argv[1:]) else 1
    print(__doc__, file=sys.stderr)
    return BAD_DATA


def selftest() -> int:
    import subprocess
    import tempfile
    from selftest_cases import Cases

    cases = Cases()

    def cli(path: str, *args: str) -> tuple[int, str]:
        run = subprocess.run([sys.executable, __file__, *args], capture_output=True, text=True,
                             env={**os.environ, "HARNESS_CHANNEL_KINDS": path})
        return run.returncode, run.stdout.strip()

    with tempfile.TemporaryDirectory() as tmp:
        good = Path(tmp, "kinds.yaml")
        good.write_text("виды:\n  служебное: {маршрут: капот}\n  авария: {маршрут: чат}\n"
                        "умолчание: {сессия: служебное, демон: авария}\n", encoding="utf-8")
        cases.check("--разрешить: названный вид и его маршрут", (0, "служебное\tкапот"),
                    cli(str(good), "--разрешить", "служебное", "демон"))
        cases.check("--разрешить: пустой вид демона — умолчание демона", (0, "авария\tчат"),
                    cli(str(good), "--разрешить", "", "демон"))
        cases.check("--разрешить: пустой вид сессии — умолчание сессии", (0, "служебное\tкапот"),
                    cli(str(good), "--разрешить", "", "сессия"))
        cases.check("БОЛЬНОЙ СЛУЧАЙ: --разрешить неизвестного вида — код 4", (UNKNOWN_KIND, ""),
                    cli(str(good), "--разрешить", "чепуха", "сессия"))
        cases.check("route: служебное — капот, авария — чат", ("капот", "чат"),
                    (route("служебное", load(str(good))), route("авария", load(str(good)))))
        bad = Path(tmp, "bad.yaml")
        bad.write_text("виды:\n  служебное: {маршрут: куда-то}\n", encoding="utf-8")
        cases.check("--разрешить: данные негодны — код 2", 2,
                    cli(str(bad), "--разрешить", "", "демон")[0])
        cases.check("файла нет — код 2", 2, cli(str(Path(tmp, "нет.yaml")), "--разрешить", "", "демон")[0])
        # default_path(), а не путь дерева: иначе испорченная копия таблицы до пробы
        # не доходит. Вид в чат, ушедший под капот, пропадает молча — вопрос владельцу
        # ждал бы ответа, которого никто не увидит.
        real = load(default_path())
        cases.check("боевые данные: служебное и отчёт под капотом, остальные в чат",
                    {"служебное": "капот", "отчёт": "капот", "ответ": "чат", "вопрос": "чат",
                     "авария": "чат", "сводка": "чат", "объявление": "чат"},
                    {kind: route(kind, real) for kind in real["виды"]})
        cases.check("боевые данные: признаки беды — слова спеки на месте", [],
                    [w for w in ("упал", "красн", "откат", "потер", "не работает", "мёртв", "в лимите")
                     if w not in alarm_signs(real)])
        broken = Path(tmp, "signs.yaml")
        broken.write_text(good.read_text(encoding="utf-8") + "признаки_беды: упал\n", encoding="utf-8")
        try:
            alarm_signs(load(str(broken)))
            refused = False
        except ValueError:
            refused = True
        cases.check("БОЛЬНОЙ СЛУЧАЙ: признаки_беды не списком — ValueError", True, refused)
        broken.write_text(good.read_text(encoding="utf-8") + "признаки_беды: [упал]\nспокойные_обороты: ['(']\n",
                          encoding="utf-8")
        try:
            alarm_judge(load(str(broken)))
            refused = False
        except ValueError:
            refused = True
        cases.check("спокойный оборот не регулярное выражение — ValueError", True, refused)
        is_alarm = alarm_judge(real)
        cases.check("БОЛЬНОЙ СЛУЧАЙ: слово беды при нуле или отрицании — не беда", [],
                    [t for t in ("пунктов 12, красных 0", "0 красных", "работа не потеряна", "МЁРТВЫХ нет",
                                 "мёртвых: 0", "чиню сам, откат не нужен") if is_alarm(t)])
        cases.check("боевые данные: беда рядом со спокойным оборотом — беда", [],
                    [t for t in ("красных 0, но диспетчер упал", "красных 10", "красные: 2", "МЁРТВЫХ 2",
                                 "данные потеряны", "откат не помог", "не потеряна ли копия",
                                 "работа не потеряна, канал не работает") if not is_alarm(t)])
        # Слова отказа берутся разбором двери ротации: свой список отстал бы от неё молча.
        verdicts = (Path(__file__).resolve().parent / "warden_verdicts.sh").read_text(encoding="utf-8")
        body = verdicts.partition("\nротация_разрешена() {")[2].partition("\n}\n")[0]
        refusals = re.findall(r"printf 'нет: (.+?)\\n'", body)
        cases.check("отказы двери ротации о передаче прочитаны", True, len(refusals) >= 3)
        cases.check("БОЛЬНОЙ СЛУЧАЙ: отказ сменить сессию без передачи дел — не беда", [],
                    [t for t in refusals if is_alarm(f"Смену сессии отменил: {t}. Контекст цел, работа не потеряна.")])
        cases.check("тот же отказ рядом с бедой и похожие слова — беда", [],
                    [t for t in (f"{'; '.join(refusals)}. Диспетчер упал", "ждать значит потерять данные")
                     if not is_alarm(t)])
        cases.check("боевые данные: умолчание демона — служебное, сессии — ответ",
                    ("служебное", "ответ"), (real["умолчание"]["демон"], real["умолчание"]["сессия"]))
    print(f"channel_kinds --selftest: случаев {cases.paths}, неудач {cases.failures}")
    return 0 if cases.ok else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
