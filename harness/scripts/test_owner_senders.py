#!/usr/bin/env python3
"""Проба гейта отправителей ЦЕЛИКОМ: main() на стендовых данных.

Зачем. Храповик `harness/config/owner-senders.yaml` судится в обе стороны:
мёртвая заявка (файл заявлен прямым путём, а прямого пути в нём нет) молча
разрешила бы вернуть обход. Самотест гейта судит ФУНКЦИЮ `мёртвые_заявки`;
что main() её зовёт и краснеет, судит эта проба — мутация «main не зовёт
судью» оставила бы самотест зелёным.

Стенд — свой git-двор во временном каталоге; гейт грузится модулем, и его
корень и путь данных указываются на стенд (своей двери среды у гейта нет).

Дверь пробы: OWNER_SENDERS_GATE — путь копии гейта (мутации).
Прогон: python3 scripts/test_owner_senders.py
"""
import contextlib
import importlib.util
import io
import os
import pathlib
import re
import subprocess
import sys
import tempfile

GATE = pathlib.Path(os.environ.get("OWNER_SENDERS_GATE")
                    or pathlib.Path(__file__).resolve().parent / "check-owner-senders.py")
# Признаки гейта собраны из кусков: целиком они сделали бы саму пробу
# отправителем владельцу в глазах того же гейта на живом дереве.
DOOR = 'curl "https://api.' + 'telegram.org/bot$T/' + 'sendMessage" # --несмотря-на-' + 'лимит\n'
QUIET = 'export HARNESS_SENDER=scripts/tiho.sh\nbash scripts/tg_send.sh "весть" --вид отчёт\n'
# Данные стенда лежат там же, где на дереве: потолки гейт сверяет с ними в HEAD.
DATA = pathlib.Path("harness/config/owner-senders.yaml")
KINDS = ("виды:\n  ответ: {маршрут: чат}\n  вопрос: {маршрут: чат}\n  авария: {маршрут: чат}\n"
         "  служебное: {маршрут: капот}\n  отчёт: {маршрут: капот}\n"
         "умолчание: {сессия: ответ, демон: служебное}\n")

paths = 0
failures = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global paths, failures
    paths += 1
    if ok:
        print(f"  ок    {name}")
    else:
        failures += 1
        print(f"  ПЛОХО {name}" + (f": {detail}" if detail else ""))


def load_gate():
    spec = importlib.util.spec_from_file_location("owner_senders_gate", GATE)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def run_main(yard: pathlib.Path, data: str, *keys: str) -> tuple[int, str]:
    """main() гейта на стенде: корень, данные и таблица видов канала — стендовые."""
    (yard / DATA).parent.mkdir(parents=True, exist_ok=True)
    (yard / DATA).write_text(data, encoding="utf-8")
    (yard / "channel-kinds.yaml").write_text(KINDS, encoding="utf-8")
    gate = load_gate()
    gate.КОРЕНЬ, gate.ДАННЫЕ = yard, yard / DATA
    out, err = io.StringIO(), io.StringIO()
    argv, kinds = sys.argv, os.environ.get("HARNESS_CHANNEL_KINDS")
    sys.argv = [str(GATE), *keys]
    os.environ["HARNESS_CHANNEL_KINDS"] = str(yard / "channel-kinds.yaml")
    try:
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = gate.main()
    finally:
        sys.argv = argv
        if kinds is None:
            os.environ.pop("HARNESS_CHANNEL_KINDS")
        else:
            os.environ["HARNESS_CHANNEL_KINDS"] = kinds
    return rc, out.getvalue() + err.getvalue()


def commit(yard: pathlib.Path) -> None:
    subprocess.run(["git", "-C", str(yard), "add", "-A"], check=True)
    subprocess.run(["git", "-C", str(yard), "-c", "user.email=p@p", "-c", "user.name=проба",
                    "commit", "-q", "--no-gpg-sign", "-m", "стенд"], check=True)


def named(out: str, path: str, word: str) -> bool:
    """Находка — одна строка, где названы и файл, и причина."""
    return any(path in line and word in line for line in out.splitlines())


def yard_with(base: pathlib.Path) -> pathlib.Path:
    (base / "scripts").mkdir()
    (base / "scripts" / "tg_send.sh").write_text(DOOR, encoding="utf-8")
    (base / "scripts" / "tiho.sh").write_text(QUIET, encoding="utf-8")
    subprocess.run(["git", "-C", str(base), "init", "-q"], check=True)
    subprocess.run(["git", "-C", str(base), "add", "-A"], check=True)
    return base


# Раздел model_task (что за вестью каждого отправителя) гейт судит с 26.10:
# здоровый стенд обязан его нести, иначе красен по чужому правилу. Стоит
# ПЕРВЫМ: случаи ниже дописывают строки в хвост последнего раздела.
HEALTHY = ("model_task:\n  scripts/tiho.sh:\n    - {kind: owner-only, vid: [отчёт], why: стенд}\n"
           "debt_max: 0\n"
           "vid_debt: {}\nvid_debt_max: 0\n"
           "hood_calls:\n  scripts/tiho.sh: [весть]\n"
           "pryamoj_api:\n  scripts/tg_send.sh: дверь\n"
           "nesmotrya_na_limit:\n  scripts/tg_send.sh: дверь\n")


def cases() -> None:
    if not GATE.is_file():
        check("гейт отправителей существует", False, f"нет {GATE}")
        return
    with tempfile.TemporaryDirectory() as tmp:
        yard = yard_with(pathlib.Path(tmp))

        rc, out = run_main(yard, HEALTHY)
        check("здоровый стенд — main() rc 0 и «чисто»", rc == 0 and "чисто" in out,
              f"rc {rc}: {out.strip()[:300]}")

        rc, out = run_main(yard, HEALTHY.replace(
            "nesmotrya_na_limit:", "  scripts/tiho.sh: запасной путь\nnesmotrya_na_limit:"))
        check("БОЛЬНОЙ 3.15: мёртвая заявка прямого пути — main() rc 1", rc == 1,
              f"rc {rc}: {out.strip()[:300]}")
        check("БОЛЬНОЙ 3.15: мёртвая заявка названа файлом и словом «заявлен прямым путём»",
              named(out, "scripts/tiho.sh", "заявлен прямым путём"), out.strip()[:300])
        check("БОЛЬНОЙ 3.15: сводка считает мёртвую заявку", "мёртвых заявок 1" in out,
              out.strip()[-200:])

        rc, out = run_main(yard, HEALTHY + "  scripts/tg_send.sh: вторая причина\n")
        check("БОЛЬНОЙ: ключ записан дважды — main() rc 2, ключ назван",
              rc == 2 and named(out, "scripts/tg_send.sh", "дважды"), f"rc {rc}: {out.strip()[:300]}")

        rc, out = run_main(yard, HEALTHY + "  scripts/tiho.sh: право без ключа\n")
        check("БОЛЬНОЙ 3.15: мёртвое право говорить при лимите — main() rc 1 с именем",
              rc == 1 and named(out, "scripts/tiho.sh", "заявлено право"),
              f"rc {rc}: {out.strip()[:300]}")

        rc, out = run_main(yard, HEALTHY.replace(
            "nesmotrya_na_limit:", "  scripts/ushel.sh: файла больше нет\nnesmotrya_na_limit:"))
        check("БОЛЬНОЙ 3.15: заявка на файл вне гита — main() rc 1 с именем",
              rc == 1 and named(out, "scripts/ushel.sh", "заявлен прямым путём"),
              f"rc {rc}: {out.strip()[:300]}")

        rc, out = run_main(yard, HEALTHY)
        check("виды: зелёная печать несёт счёт четвёртого вопроса",
              rc == 0 and "ВИДЫ: зовов 1, с видом 1, без вида 0 (потолок 0)" in out,
              f"rc {rc}: {out.strip()[:300]}")
    kinds_ratchet()


# Четвёртый вопрос (спека «служебное под капот», §7 п. 2): зовы без вида —
# долг vid_debt по файлам, сумма под vid_debt_max, а сам потолок сверяется с HEAD.
DEBTOR = 'export HARNESS_SENDER={0}\nbash scripts/tg_send.sh "весть"\n'
DEBT = HEALTHY.replace(
    "vid_debt: {}\nvid_debt_max: 0\n",
    "vid_debt:\n  scripts/dolg.sh: 1\nvid_debt_max: 1\n").replace(
    "debt_max: 0\n",
    "  scripts/dolg.sh:\n    - {kind: owner-only, vid: [отчёт], why: стенд}\ndebt_max: 0\n", 1)
NEWCOMER = "  scripts/novyj.sh:\n    - {kind: owner-only, vid: [отчёт], why: стенд}\ndebt_max: 0\n"


def kinds_ratchet() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        yard = yard_with(pathlib.Path(tmp))
        (yard / "scripts" / "dolg.sh").write_text(DEBTOR.format("scripts/dolg.sh"), encoding="utf-8")
        (yard / DATA).parent.mkdir(parents=True, exist_ok=True)
        (yard / DATA).write_text(DEBT, encoding="utf-8")
        commit(yard)

        rc, out = run_main(yard, DEBT)
        check("виды: долг как в HEAD — rc 0, счёт и потолок в печати",
              rc == 0 and "без вида 1 (потолок 1)" in out, f"rc {rc}: {out.strip()[:300]}")

        rc, out = run_main(yard, DEBT.replace("vid_debt_max: 1\n", "vid_debt_max: 2\n"))
        check("БОЛЬНОЙ виды: vid_debt_max поднят выше HEAD — rc 1, «только убывает»",
              rc == 1 and named(out, "vid_debt_max", "убывает"), f"rc {rc}: {out.strip()[:300]}")

        (yard / "scripts" / "novyj.sh").write_text(DEBTOR.format("scripts/novyj.sh"),
                                                  encoding="utf-8")
        with_newcomer = DEBT.replace("debt_max: 0\n", NEWCOMER, 1)
        rc, out = run_main(yard, with_newcomer)
        check("БОЛЬНОЙ виды: копия дерева с новым зовом без вида — rc 1, файл и строка",
              rc == 1 and named(out, "scripts/novyj.sh:2", "без вида"), f"rc {rc}: {out.strip()[:300]}")

        rc, out = run_main(yard, with_newcomer, "--опись")
        check("виды: --опись называет каждый зов без вида и выходит 0",
              rc == 0 and named(out, "scripts/dolg.sh:2", "без вида")
              and named(out, "scripts/novyj.sh:2", "без вида")
              and not named(out, "scripts/tiho.sh", "без вида"),
              f"rc {rc}: {out.strip()[:300]}")

        # Зов, которого судья не видит, — зов без вида мимо потолка.
        for shape, call in (("elif", "if false; then :\nelif bash scripts/tg_send.sh \"весть\"; then :; fi"),
                            ("окружение перед дверью", 'HARNESS_SENDER=x "$P/scripts/tg_send.sh" "весть"'),
                            ("окружение перед channel_send", 'T=60 channel_send scripts/dolg.sh "весть"')):
            (yard / "scripts" / "novyj.sh").write_text(f"# HARNESS_SENDER\n{call}\n", encoding="utf-8")
            rc, out = run_main(yard, with_newcomer)
            check(f"БОЛЬНОЙ виды: зов без вида виден судье — {shape}",
                  rc == 1 and named(out, "scripts/novyj.sh:", "без вида"), f"rc {rc}: {out.strip()[:300]}")


def lifted_shift_is_hidden() -> None:
    """Живой сторож сессий: «поднял заново» и «поднял сам» идут через счёт повторов (report_revival):
    до порога — под капот, на пороге — владельцу; само поведение судит test_watchers_wave3.sh."""
    text = "".join(p.read_text(encoding="utf-8")
                   for p in [ROOT / WARDEN, *sorted((ROOT / "scripts/lib").glob("warden_*.sh"))])
    for phrase in ("поднял заново командой", "поднял сам командой"):
        found = [line.strip() for line in text.splitlines() if phrase in line]
        check(f"сторож сессий: «{phrase}…» — одна весть, через счёт повторов",
              len(found) == 1 and found[0].startswith("report_revival "), str(found)[:300])


ROOT = pathlib.Path(__file__).resolve().parent.parent
WARDEN = "harness/demons/session-warden.sh"


# Переменные, о которых гейт судить не может: среди значений есть другой вид чата или вид
# приходит через вторую переменную. Их набор закреплён здесь.
PINNED = {("harness/demons/acceptance-watch.sh", "ITOG_KIND"): {"авария", "вопрос", "отчёт"},
          ("harness/demons/sentinel.sh", "GREEN_KIND"): {"авария", "служебное"}}
ALARM_CALL = r"""--(?:вид|kind)["']?[ ,]+["']?авария"""


def live_tree_breakages() -> None:
    """Поломки разметки живого дерева: правится текст в памяти, файлы не трогаются.

    Каждая прошла бы молча у судьи, который сверяет вид со списком файла, судит .py целиком
    или склеивает строки по чужой незакрытой кавычке (ревью ф2, п. 6 и В4)."""
    gate = load_gate()
    texts = gate._тексты(ROOT)
    data = gate._данные(ROOT / DATA)
    hood = getattr(gate, "judge_hood", lambda *_: [])

    def remarks(path: str = "", change=None, senders: dict = data) -> list[str]:
        spoiled = dict(texts)
        if change:
            spoiled[path] = change(texts[path])
            if spoiled[path] == texts[path]:
                return ["условие не создано: поломка текста не изменила"]
        return gate.судить_виды(spoiled, senders, None)[0] + hood(spoiled, senders)

    def red(name: str, path: str, found: list[str]) -> None:
        check(f"БОЛЬНОЙ дерево: {name}", any(path in r for r in found), str(found)[:300])

    def drop_after(marker: str, piece: str):
        """Снять piece в строке, где стоит marker."""
        return lambda text: "\n".join(line.replace(piece, "") if marker in line else line
                                      for line in text.split("\n"))

    glued = {"scripts/tiho.sh": "export HARNESS_SENDER=scripts/tiho.sh\n"
                                "bash scripts/tg_send.sh \"итог: $(tr -d '\"' < x)\"\n"
                                "bash scripts/tg_send.sh \"весть\" --вид отчёт\n"}
    found = gate.судить_виды(glued, {"model_task": {"scripts/tiho.sh": [
        {"kind": "owner-only", "vid": ["отчёт"], "why": "стенд"}]}, "vid_debt_max": 0}, None)[0]
    check("БОЛЬНОЙ виды: зов без вида с чужой кавычкой не берёт вид у следующего зова",
          any("scripts/tiho.sh:2" in r and "без вида" in r for r in found), str(found)[:300])

    check("дерево: живая разметка чиста", remarks() == [], str(remarks())[:300])
    red("аварии сторожа сессий без --task стали служебным", WARDEN, remarks(WARDEN, lambda text: "\n".join(
        line if "--task" in line else line.replace("--вид авария", "--вид служебное")
        for line in text.split("\n"))))
    red("одна авария сторожа сессий стала служебным", WARDEN, remarks(
        WARDEN, lambda text: text.replace("--вид авария", "--вид служебное", 1)))
    # Каждый файл, заявивший аварию: ни один его аварийный зов не уходит под капот молча.
    alarmed = sorted(name for name, entries in data["model_task"].items()
                     if any("авария" in (entry.get("vid") or []) for entry in entries))
    check("дерево: аварийные отправители прочитаны", len(alarmed) > 0, str(alarmed))

    def own_remarks(name: str, change) -> list[str]:
        """Замечания об одном отправителе: зовов десятки, всё дерево на каждый — минуты."""
        senders = {**data, "model_task": {name: data["model_task"][name]},
                   "hood_calls": {key: marks for key, marks in data["hood_calls"].items() if key == name}}
        spoiled = {name: change(texts[name])}
        return gate.судить_виды(spoiled, senders, None)[0] + hood(spoiled, senders)

    dirty = [name for name in alarmed if own_remarks(name, lambda text: text)]
    check("условие: без поломки каждый аварийный отправитель чист", dirty == [], str(dirty))
    for name in alarmed:
        hushed = own_remarks(name, lambda text: text.replace("авария", "служебное"))
        check(f"авария: {name} — все его аварии стали служебным, гейт красен", hushed != [], "замечаний нет")
        # Зов называется своей строкой: молчание об одном зове не прячется за замечанием о соседнем.
        calls = len(re.findall(ALARM_CALL, texts[name]))
        lines = {r.split(": ")[0] for r in hushed if "весть уходит под капот" in r}
        if calls:
            check(f"авария: {name} — назван каждый аварийный зов ({calls})", len(lines) == calls,
                  f"названо {len(lines)}: {sorted(lines)}")
    # Вид в переменной: у файла есть и другие аварии, вида в списке мало.
    chosen = [(name, variable) for name in alarmed
              for variable in sorted(set(re.findall(r"(\w*(?:KIND|kind))=авария", texts[name])))]
    check("дерево: аварии через переменную прочитаны", len(chosen) > 0, str(chosen))
    check("дерево: закреплённые переменные на месте", set(PINNED) <= set(chosen), str(chosen))
    for (name, variable), kinds in PINNED.items():
        said = gate.variable_kinds(texts[name], variable, gate._виды_канала())
        check(f"авария: {name} — {variable} выбирает из {sorted(kinds)}", said == kinds, str(sorted(said)))
    for name, variable in sorted(set(chosen) - set(PINNED)):
        red(f"в {name} значение {variable}=авария стало служебным", name, own_remarks(
            name, lambda text, v=variable: text.replace(f"{v}=авария", f"{v}=служебное")))
    red("у вопроса update.py снят вид", "scripts/update.py", remarks(
        "scripts/update.py", lambda text: text.replace(', "--вид", "вопрос"', "")))
    red("вид снят у зова за незакрытой кавычкой (лок пересоздан)", WARDEN, remarks(
        WARDEN, drop_after("Лок пересоздан, сторож снова работает", " --вид служебное")))
    red("вид снят у вести master-gates", "harness/demons/master-gates.sh", remarks(
        "harness/demons/master-gates.sh", lambda text: text.replace("--вид служебное ", "")))
    red("обёртка master-gates не названа в данных", "harness/demons/master-gates.sh", remarks(
        senders={**data, "door_wrappers": {k: v for k, v in data["door_wrappers"].items()
                                           if k != "harness/demons/master-gates.sh"}}))
    red("вид снят у итога «панель наружу» (дверь доводом bash -c)", "scripts/tg-dispatcher.sh", remarks(
        "scripts/tg-dispatcher.sh", drop_after("панель наружу: $OUT", " --вид ответ")))
    red("кусок hood_calls без зова — мёртвая запись", "scripts/claude-demon.sh", remarks(
        senders={**data, "hood_calls": {**(data.get("hood_calls") or {}),
                                        "scripts/claude-demon.sh": ["Лимит снят", "Лимит подписки", "нет такого"]}}))


def main() -> int:
    print("[стенд: гейт целиком]")
    cases()
    lifted_shift_is_hidden()
    live_tree_breakages()
    if failures:
        print(f"SELFTEST: КРАСНЫЙ ({failures} из {paths} путей)")
        return 1
    print(f"SELFTEST: зелёный ({paths} путей; первый больной — мёртвая заявка sentinel.sh, 18.10)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
