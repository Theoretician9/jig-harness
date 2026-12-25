#!/usr/bin/env python3
"""Пробы П2(б) разбора выкатов 12.12: истёкший карантин — не замок поезда; срок держит очередь.

План: docs/РАЗБОР-ВЫКАТОВ-2026-12-12.md §4 П2, §5.2 (карантин: вечное прощение).
Чек-лист поезда 07.12–08.12 отказал 191 раз «истекает карантин» (17,9 поезд-ч): судить срок
в поезде каждые 5 мин — поздно и дорого. Срок держит сам карантин: запись автоматически
продлевается НЕ БОЛЬШЕ ОДНОГО раза и НЕ ДОЛЬШЕ N суток, и только если у неё есть владелец и
карточка из карты. Без них — не продлевается.

Что проба ждёт от кода (контракт для кодера):
  * scripts/publish.sh, функция release_checklist — нет проверки сроков карантина
    (ни `gates-quarantine.py`, ни `checklist_run "карантин"`); остальные замки на месте;
  * scripts/gates-quarantine.py --продлить --карантин F --карта M --сейчас ISO [--часов H]:
    запись, срок которой кончается в окне (как у --сроки/--сторож), с полем «владелец»,
    карточкой-задачей из карты и без поля «продлено» — получает срок + N суток и
    «продлено: "<сегодня ISO>"»; N — ключ GATES_QUARANTINE_RENEW_DAYS из HARNESS_CONF
    (нет ключа — продлений нет); запись вне окна не трогается; не продлённая в окне —
    строка вывода с именем гейта и код ≠ 0; комментарии файла и прочие записи целы;
  * defect(): у продлённой записи (есть «продлено») предел срок − заведено = 7 + N,
    без «продлено» — прежние 7; суд прогона (--красных) прощает красный продлённой записи;
  * образец harness/config/harness.conf пакета несёт GATES_QUARANTINE_RENEW_DAYS=<целое ≥ 1>.

Каждый случай — свой временный каталог, свой конфиг, своя карта; боевые данные не читаются
(кроме разбора publish.sh и образца конфига — они и есть предмет).
Прогон (только фоном): python3 scripts/test_quarantine_renewal.py
Итог: «ПРОДЛЕНИЕ КАРАНТИНА: случаев N, неудач M», код 0/1.
"""
import json
import os
import re
import subprocess
import sys
import tempfile
from datetime import date, timedelta
from pathlib import Path

import yaml

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(HERE / "lib"))
import demon_parts  # noqa: E402
from config import из_файла  # noqa: E402 — образец конфига читает тот же разбор, что механизмы
# Дверь — для мутации КОПИИ суда (копия в своём scripts/ рядом со ссылками на lib и соседей).
JUDGE = Path(os.environ.get("GATES_QUARANTINE_UNDER_TEST") or HERE / "gates-quarantine.py")
PUBLISH = Path(os.environ.get("PUBLISH_UNDER_TEST") or HERE / "publish.sh")
SAMPLE_CONF = ROOT / "harness" / "config" / "harness.conf"
KEY = "GATES_QUARANTINE_RENEW_DAYS"
TODAY = date(2030, 1, 10)
CARD = "hr.qr-renew-card"
MAX_DAYS = 7
HEADER = "# Шапка карантина пробы: комментарий обязан пережить продление.\n"
RUN = "2030-01-10T02:00:00+05:00 4242"


def day(shift: int) -> str:
    return (TODAY + timedelta(days=shift)).isoformat()


def entry(gate: str, owner: str | None = "смена", card: str | None = CARD, made: str = day(-6),
          due: str = day(0), renewed: str | None = None) -> str:
    lines = [f'  - гейт: "{gate}"']
    if owner is not None:
        lines.append(f'    владелец: "{owner}"')
    if card is not None:
        lines.append(f"    карточка: {card}")
    lines += [f'    заведено: "{made}"', f'    срок: "{due}"']
    if renewed is not None:
        lines.append(f'    продлено: "{renewed}"')
    lines.append('    причина: "проба продления"')
    return "\n".join(lines)


def stand(base: Path, entries: list[str], renew_days: int | None) -> dict:
    base.mkdir(parents=True, exist_ok=True)
    quarantine = base / "gates-quarantine.yaml"
    quarantine.write_text(HEADER + "карантин:\n" + "\n".join(entries) + "\n", encoding="utf-8")
    devmap = base / "dev-map.yaml"
    devmap.write_text("version: 1\nlines:\n  - id: ln.qr-renew\n    tasks:\n"
                      f"      - id: {CARD}\n        status: plan\n        title: проба\n",
                      encoding="utf-8")
    conf = base / "harness.conf"
    conf.write_text('LOG_DIR="%s"\n' % (base / "log") +
                    (f'{KEY}="{renew_days}"\n' if renew_days is not None else ""), encoding="utf-8")
    env = {**os.environ, "HARNESS_CONF": str(conf), "LOG_DIR": str(base / "log"),
           "HARNESS_LOG_DIR": str(base / "log"), "HARNESS_DEVMAP": str(devmap)}
    return {"q": quarantine, "map": devmap, "env": env, "base": base}


def renew(s: dict, now: str = f"{TODAY.isoformat()}T12:00:00+05:00") -> tuple[int, str]:
    assert JUDGE.is_file(), f"суда нет: {JUDGE}"
    proc = subprocess.run([sys.executable, str(JUDGE), "--продлить", "--карантин", str(s["q"]),
                           "--карта", str(s["map"]), "--сейчас", now],
                          capture_output=True, text=True, timeout=60, env=s["env"])
    return proc.returncode, proc.stdout + proc.stderr


def entries_of(s: dict) -> dict:
    data = yaml.safe_load(s["q"].read_text(encoding="utf-8")) or {}
    found = {e.get("гейт"): e for e in (data.get("карантин") or [])}
    assert found, f"после продления файл карантина пуст или не разобран:\n{s['q'].read_text(encoding='utf-8')}"
    return found


def judge_red(s: dict, gate: str, today: str) -> tuple[int, str]:
    """Суд прогона: один красный `gate`; код 0 — запись его простила."""
    journal = s["base"] / "gates-timing.jsonl"
    journal.write_text(json.dumps({"v": 1, "ts": "2030-01-10T02:00:01+05:00", "src": "scripts/gates.sh",
                                   "event": "gate.check", "outcome": "refused",
                                   "data": {"name": gate, "run": RUN, "secs": 0.1, "rc": 1}},
                                  ensure_ascii=False) + "\n", encoding="utf-8")
    proc = subprocess.run([sys.executable, str(JUDGE), "--карантин", str(s["q"]), "--карта", str(s["map"]),
                           "--журнал", str(journal), "--прогон", RUN, "--красных", "1", "--сегодня", today],
                          capture_output=True, text=True, timeout=60, env=s["env"])
    return proc.returncode, proc.stdout + proc.stderr


# ───────────────────────────── чек-лист поезда ─────────────────────────────

def function_body(text: str, name: str) -> str:
    """Тело bash-функции `name() {` … до строки «}» в нулевом столбце; нет — пусто."""
    match = re.search(rf"^{re.escape(name)}\(\)\s*\{{[^\n]*\n(.*?)^\}}", text, re.S | re.M)
    return match.group(1) if match else ""


def case_a_checklist_has_no_quarantine_lock(base: Path) -> None:
    # Поломка, что оставит зелёной: проверка сроков перенесена в другую функцию, которую
    # release_checklist зовёт (ловит второй assert по всем вызовам checklist_run в publish.sh
    # с «карантин»); разбор нашёл не ту функцию (ловит проверка «замок 6г» в теле).
    text = demon_parts.text_at(PUBLISH)
    body = function_body(text, "release_checklist")
    assert body and "checklist_run" in body and "замок 6г" in body, \
        "release_checklist не разобрана в publish.sh (пустой предмет — провал)"
    runs = [l for l in text.splitlines() if re.search(r"checklist_run\s+\"[^\"]*карантин", l)]
    assert not runs, f"в publish.sh остался замок чек-листа по карантину: {runs}"
    # Суд сроков в чек-листе остаётся ради тревоги смене о близком сроке (случай «е2»
    # test_publish_check_list.py), но его код — не находка: вызов вне checklist_run.
    calls = [l for l in body.splitlines() if "gates-quarantine.py" in l and "--сроки" in l]
    assert calls, "в release_checklist нет вызова --сроки: тревога о сроке карантина пропала"
    assert not [l for l in calls if "checklist_run" in l], f"суд сроков стал находкой: {calls}"


# ───────────────────────────── продление ─────────────────────────────

def case_b_renew_once_by_n_days(base: Path) -> None:
    # Поломка, что оставит зелёной: N вшит в код (ловит второй стенд с другим N); продление
    # без пометки «продлено» (ловит проверка поля); срок от «сейчас», а не от старого срока.
    for n in (2, 5):
        s = stand(base / f"n{n}", [entry("годная")], n)
        rc, out = renew(s)
        got = entries_of(s)["годная"]
        assert rc == 0, f"N={n}: годная запись — код {rc}\n{out}"
        assert str(got.get("срок")) == day(n), f"N={n}: срок {got.get('срок')}, ждали {day(n)}\n{out}"
        assert str(got.get("продлено")) == day(0), f"N={n}: «продлено» {got.get('продлено')!r}, ждали {day(0)}"


def case_c_second_renewal_refused(base: Path) -> None:
    # Поломка: «продлено» не читается — запись продлевается каждый круг (вечное прощение).
    s = stand(base, [entry("вторая", made=day(-8), due=day(0), renewed=day(-2))], 2)
    rc, out = renew(s)
    got = entries_of(s)["вторая"]
    assert str(got.get("срок")) == day(0), f"второе продление прошло: срок {got.get('срок')}\n{out}"
    assert rc != 0 and "вторая" in out, f"отказ второго продления не назван (код {rc}):\n{out}"


def case_d_no_owner_or_card_not_renewed(base: Path) -> None:
    # Поломка: проверяется только карточка или только владелец; карточка «есть строкой», но её нет
    # в карте — тоже не продлевается.
    entries = [entry("без владельца", owner=None), entry("без карточки", card=None),
               entry("карточки нет в карте", card="hr.qr-no-such-card"), entry("годная")]
    s = stand(base, entries, 3)
    rc, out = renew(s)
    got = entries_of(s)
    for gate in ("без владельца", "без карточки", "карточки нет в карте"):
        assert str(got[gate].get("срок")) == day(0) and "продлено" not in got[gate], \
            f"«{gate}» продлена: {got[gate]}\n{out}"
        assert gate in out, f"отказ «{gate}» не назван:\n{out}"
    assert str(got["годная"].get("срок")) == day(3), f"годная рядом с негодными не продлена: {got['годная']}\n{out}"
    assert rc != 0, f"негодные в окне не продлены — код 0 скрыл бы их от смены:\n{out}"


def case_e_outside_window_untouched(base: Path) -> None:
    # Поломка: продлевается всякая запись на каждом круге, а не та, чей срок подходит.
    s = stand(base, [entry("далёкая", made=day(-1), due=day(5))], 2)
    rc, out = renew(s)
    got = entries_of(s)["далёкая"]
    assert rc == 0 and str(got.get("срок")) == day(5) and "продлено" not in got, \
        f"запись вне окна тронута (код {rc}): {got}\n{out}"


def case_f_no_key_no_renewal(base: Path) -> None:
    # Поломка: при пустом ключе — умолчание в коде (N не данные конфига).
    s = stand(base, [entry("годная")], None)
    renew(s)
    got = entries_of(s)["годная"]
    assert str(got.get("срок")) == day(0) and "продлено" not in got, \
        f"без ключа {KEY} запись продлена: {got}"


def case_g_file_text_kept(base: Path) -> None:
    # Поломка: запись через yaml.dump — стирает комментарии и ломает соседние записи.
    s = stand(base, [entry("годная"), entry("далёкая", made=day(-1), due=day(5))], 2)
    renew(s)
    text = s["q"].read_text(encoding="utf-8")
    assert text.startswith(HEADER), f"шапка-комментарий стёрта:\n{text[:300]}"
    got = entries_of(s)
    assert len(got) == 2 and str(got["далёкая"].get("срок")) == day(5), f"записи после продления: {got}"


def case_h_renewed_span_judged(base: Path) -> None:
    # Поломка: продлённая запись (срок − заведено = 6 + N > 7) судится «длиннее 7 дней» и
    # краснит ворота сама; или наоборот — «продлено» снимает предел совсем.
    s = stand(base, [entry("годная")], 2)
    renew(s)
    rc, out = judge_red(s, "годная", day(1))
    assert rc == 0, f"продлённая запись не простила красный на день после старого срока (код {rc}):\n{out}"
    over = stand(base / "сверх", [entry("сверх", made=day(-MAX_DAYS - 2), due=day(1), renewed=day(-1))], 2)
    rc, out = judge_red(over, "сверх", day(0))
    assert rc != 0 and "длиннее" in out, f"срок − заведено > 7 + N при «продлено» прощён (код {rc}):\n{out}"


def case_i_sample_conf_carries_key(base: Path) -> None:
    # Поломка: ключ есть в живом конфиге этой машины, а копии его не получают.
    keys = из_файла(str(SAMPLE_CONF))
    assert len(keys) > 50, f"образец {SAMPLE_CONF} не разобран: ключей {len(keys)}"
    value = str(keys.get(KEY) or "").strip()
    assert value.isdigit() and int(value) >= 1, f"в образце harness.conf нет {KEY}=<целое ≥ 1>: «{value}»"


CASES = [
    ("а) чек-лист поезда не судит сроки карантина", case_a_checklist_has_no_quarantine_lock),
    ("б) продление одно, на N суток из конфига", case_b_renew_once_by_n_days),
    ("в) второе продление — нет", case_c_second_renewal_refused),
    ("г) без владельца / карточки — не продлевается", case_d_no_owner_or_card_not_renewed),
    ("д) запись вне окна не тронута", case_e_outside_window_untouched),
    ("е) нет ключа N — нет продления", case_f_no_key_no_renewal),
    ("ж) комментарии и соседи целы", case_g_file_text_kept),
    ("з) предел продлённой: 7 + N", case_h_renewed_span_judged),
    ("и) ключ N в образце конфига", case_i_sample_conf_carries_key),
]


def main() -> int:
    failed = 0
    for title, case in CASES:
        with tempfile.TemporaryDirectory(prefix="quarantine-renewal-probe-") as tmp:
            try:
                case(Path(tmp))
                print(f"  ок    {title}")
            except (AssertionError, OSError) as err:
                failed += 1
                print(f"  ПЛОХО {title}: {err}")
    print(f"ПРОДЛЕНИЕ КАРАНТИНА: случаев {len(CASES)}, неудач {failed}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
