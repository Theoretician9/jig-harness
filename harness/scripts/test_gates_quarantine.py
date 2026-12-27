#!/usr/bin/env python3
"""Пробы суда итога ворот с карантином (scripts/gates-quarantine.py) — до кода.

Договор — спека задачи: суд читает вердикты прогона
из журнала gates-timing.jsonl (строки gate.check с data.run == --прогон), файл
карантина и карту; печатает «=== карантин: красных всего M, в карантине K, новых
красных N, бед карантина F ===» и выходит кодом min(N+F, 255). Нет файла или
пуст список — молчит и выходит кодом min(M, 255), как ворота до карантина.

Каждый случай строит своё условие в своём временном каталоге: свой карантин,
своя карта, свой журнал прогона. Боевые данные не читаются. «Сегодня» пробы —
далёкий день, передаётся аргументом --сегодня, и все даты записей считаются от
него: суд, который взял бы системные часы, проваливает случай просрочки.

Прогон (только фоном): python3 scripts/test_gates_quarantine.py
Итог: «КАРАНТИН ВОРОТ: случаев N, неудач M», код 0/1.
"""
import json
import os
import subprocess
import sys
import tempfile
from datetime import date, timedelta
from pathlib import Path

import yaml

HERE = Path(__file__).resolve().parent
# Форма ключа — у одного судьи (patterns.КЛЮЧ_ТРЕВОГИ, его читает alert-task.py): имя гейта
# кириллическое, с пробелами, и в ключ как есть не ляжет.
sys.path.insert(0, str(HERE / "lib"))
from patterns import КЛЮЧ_ТРЕВОГИ as ALERT_KEY_FORM  # noqa: E402

# Дверь — для мутации КОПИИ суда (копия лежит в своём scripts/ рядом со ссылками на gates.sh и lib).
JUDGE = Path(os.environ.get("GATES_QUARANTINE_UNDER_TEST") or HERE / "gates-quarantine.py")
RUN = "2026-11-13T02:00:00+05:00 4242"
OTHER_RUN = "2026-11-12T02:00:00+05:00 4141"
TODAY = date(2030, 1, 10)
CARD = "hr.qr-probe-card"
LINE_ID = "ln.qr-probe"
MILESTONE_ID = "ms.qr-probe"


def day(shift: int) -> str:
    return (TODAY + timedelta(days=shift)).isoformat()


def journal_line(name: str, outcome: str, run: str = RUN) -> str:
    rc = 0 if outcome == "ok" else 1
    return json.dumps({"v": 1, "ts": "2026-11-13T02:00:01+05:00", "src": "scripts/gates.sh",
                       "event": "gate.check", "outcome": outcome,
                       "data": {"name": name, "run": run, "secs": 0.1, "rc": rc}},
                      ensure_ascii=False)


def entry(gate: str, card: str | None = CARD, made: str = day(-1),
          due: str = day(6)) -> str:
    lines = [f'  - гейт: "{gate}"']
    if card is not None:
        lines.append(f"    карточка: {card}")
    lines += [f'    заведено: "{made}"', f'    срок: "{due}"', '    причина: "проба"']
    return "\n".join(lines)


def judge(stand: Path, entries: list[str] | None, verdicts: list[str], red: int,
          need_summary: bool = True, env: dict | None = None):
    """entries None — файла карантина нет вовсе. Код ≠ 0 от упавшего суда
    иначе сошёл бы за «красный», потому суд обязан существовать и, если
    карантин не пуст, печатать строку итога (кроме случая, где суд роняют)."""
    assert JUDGE.is_file(), f"суда нет: {JUDGE}"
    quarantine = stand / "gates-quarantine.yaml"
    if entries is not None:
        quarantine.write_text("карантин:\n" + "\n".join(entries) + ("\n" if entries else " []\n"),
                              encoding="utf-8")
    devmap = stand / "dev-map.yaml"
    # Карта устроена как настоящая: id есть у вех, линий и задач; карточка — только задача.
    devmap.write_text(f"version: 1\nmilestones:\n  - id: {MILESTONE_ID}\nlines:\n"
                      f"  - id: {LINE_ID}\n    tasks:\n"
                      f"      - id: {CARD}\n        status: plan\n        title: проба\n",
                      encoding="utf-8")
    journal = stand / "gates-timing.jsonl"
    journal.write_text("".join(v + "\n" for v in verdicts), encoding="utf-8")
    proc = subprocess.run(
        [sys.executable, str(JUDGE), "--карантин", str(quarantine), "--карта", str(devmap),
         "--журнал", str(journal), "--прогон", RUN, "--красных", str(red), "--сегодня", TODAY.isoformat()],
        capture_output=True, text=True, timeout=60, env={**os.environ, "LOG_DIR": str(stand / "log"), **(env or {})})
    out = proc.stdout + proc.stderr
    if entries and need_summary:
        assert summary(out), f"нет строки «=== карантин …» (код {proc.returncode}):\n{out}"
    return proc.returncode, out


def summary(out: str) -> str:
    return next((l for l in out.splitlines() if l.startswith("=== карантин")), "")


def case_a_fresh_quarantine_green(stand):
    rc, out = judge(stand, [entry("след доставки")],
                    [journal_line("след доставки", "refused"), journal_line("секреты", "ok")], 1)
    assert rc == 0, f"красный под свежим карантином дал код {rc}:\n{out}"
    line = summary(out)
    assert "красных всего 1" in line and "в карантине 1" in line and "новых красных 0" in line, \
        f"строка итога карантина не та: «{line}»\n{out}"


def case_b_new_red_outside(stand):
    rc, out = judge(stand, [entry("след доставки")],
                    [journal_line("след доставки", "refused"), journal_line("секреты", "refused")], 2)
    assert rc != 0, f"новый красный вне карантина, а код 0:\n{out}"
    assert "новых красных 1" in summary(out), f"«новых красных 1» нет: «{summary(out)}»\n{out}"


def case_c_expired(stand):
    rc, out = judge(stand, [entry("след доставки", made=day(-8), due=day(-1))],
                    [journal_line("след доставки", "refused")], 1)
    assert rc != 0, f"просроченный карантин прикрыл красный, код 0:\n{out}"
    assert "в карантине 0" in summary(out), f"просроченный посчитан в карантине: «{summary(out)}»"


def case_d_longer_than_week(stand):
    rc, out = judge(stand, [entry("след доставки", made=day(-1), due=day(7))],
                    [journal_line("след доставки", "refused")], 1)
    assert rc != 0, f"срок 8 дней от заведения принят, код 0:\n{out}"
    assert "в карантине 0" in summary(out), f"запись длиннее недели прикрыла: «{summary(out)}»"


def case_e_card_not_in_map(stand):
    rc, out = judge(stand, [entry("след доставки", card="hr.no-such-card")],
                    [journal_line("след доставки", "refused")], 1)
    assert rc != 0, f"карточки нет в карте, а код 0:\n{out}"
    assert "hr.no-such-card" in out, f"беда не называет карточку:\n{out}"
    rc2, out2 = judge(stand, [entry("след доставки", card=None)],
                      [journal_line("след доставки", "refused")], 1)
    assert rc2 != 0, f"запись без карточки прикрыла красный, код 0:\n{out2}"


def case_f_green_under_quarantine(stand):
    rc, out = judge(stand, [entry("quotepath")],
                    [journal_line("quotepath", "ok"), journal_line("секреты", "ok")], 0)
    assert rc == 0, f"зелёный гейт в карантине покраснел, код {rc}:\n{out}"
    assert "карантин можно снять" in out and "quotepath" in out, f"не сказано «можно снять»:\n{out}"


def case_g_no_file_as_before(stand):
    verdicts = [journal_line("секреты", "refused"), journal_line("устройство", "refused")]
    for entries, label in ((None, "файла нет"), ([], "список пуст")):
        rc, out = judge(stand, entries, verdicts, 2)
        assert rc == 2, f"{label}: код {rc}, а до карантина был бы 2:\n{out}"
        assert "карантин" not in out, f"{label}: суд заговорил, а должен молчать:\n{out}"


def case_h_other_run_ignored(stand):
    rc, out = judge(stand, [entry("след доставки")],
                    [journal_line("след доставки", "refused", run=OTHER_RUN),
                     journal_line("секреты", "refused")], 1)
    assert rc != 0, f"красный ЧУЖОГО прогона прикрыл красный этого, код 0:\n{out}"
    assert "в карантине 0" in summary(out), f"чужой прогон в счёте: «{summary(out)}»"


def case_i_red_without_journal_line(stand):
    rc, out = judge(stand, [entry("след доставки")], [journal_line("след доставки", "refused")], 2)
    assert rc != 0, f"красный без строки журнала пропал, код 0:\n{out}"
    assert "красных всего 2" in summary(out) and "новых красных 1" in summary(out), \
        f"счёт не от RED ворот: «{summary(out)}»"


def case_j_due_today_valid(stand):
    rc, out = judge(stand, [entry("след доставки", made=day(-7), due=day(0))],
                    [journal_line("след доставки", "refused")], 1)
    assert rc == 0, f"срок = сегодня ещё годен, а код {rc}:\n{out}"
    assert "в карантине 1" in summary(out), f"запись со сроком сегодня не прикрыла: «{summary(out)}»"


def case_k_two_entries_one_gate(stand):
    rc, out = judge(stand, [entry("след доставки"), entry("след доставки")],
                    [journal_line("след доставки", "refused")], 1)
    assert rc != 0, f"две записи на гейт прикрыли красный, код 0:\n{out}"
    line = summary(out)
    assert "в карантине 0" in line, f"дубль посчитан в карантине: «{line}»"
    assert "две записи" in out, f"беда дубля не названа:\n{out}"
    assert "бед карантина 1" in line, f"дубль — одна беда на гейт: «{line}»"


def case_l_bad_without_new_red(stand):
    rc, out = judge(stand, [entry("quotepath"), entry("устройство", made=day(-8), due=day(-1))],
                    [journal_line("quotepath", "ok")], 0)
    line = summary(out)
    assert "новых красных 0" in line and "бед карантина 1" in line, f"счёт не тот: «{line}»"
    assert rc == 1, f"одна беда без новых красных — код 1, а {rc}:\n{out}"


def case_m_date_not_parsed(stand):
    rc, out = judge(stand, [entry("след доставки", due="не-дата")],
                    [journal_line("след доставки", "refused")], 1)
    assert rc != 0, f"срок «не-дата» прикрыл красный, код 0:\n{out}"
    assert "дата не разбирается" in out, f"беда даты не названа:\n{out}"


def case_n_judge_crash_is_red(stand):
    rc, out = judge(stand, [entry("след доставки")], ["[]"], 0, need_summary=False)
    assert rc == 1, f"суд упал, а код {rc}:\n{out}"
    assert "суд карантина упал" in out, f"падение суда не названо:\n{out}"


def case_o_code_capped(stand):
    rc, out = judge(stand, None, [], 300)
    assert rc == 255, f"файла нет, M=300: код {rc}, а не 255:\n{out}"
    rc, out = judge(stand, [entry("след доставки")], [journal_line("след доставки", "refused")], 300)
    assert rc == 255, f"карантин, M=300: код {rc}, а не 255:\n{out}"


def case_p_count_mismatch(stand):
    rc, out = judge(stand, [entry("след доставки"), entry("устройство")],
                    [journal_line("след доставки", "refused"), journal_line("устройство", "refused")], 1)
    assert rc != 0, f"под карантином больше, чем красных у ворот, а код 0:\n{out}"
    assert "счёт расходится" in out, f"расхождение счёта не названо:\n{out}"
    assert "новых красных -" not in summary(out), f"отрицательное число новых: «{summary(out)}»"
    assert "бед карантина 1" in summary(out), f"расхождение не посчитано бедой: «{summary(out)}»"


def case_q_card_is_task_only(stand):
    for card in (LINE_ID, MILESTONE_ID):
        rc, out = judge(stand, [entry("след доставки", card=card)],
                        [journal_line("след доставки", "refused")], 1)
        assert rc != 0, f"id не задачи ({card}) принят за карточку, код 0:\n{out}"
        assert "карточки нет в карте" in out, f"{card}: беда не та:\n{out}"


def case_r_torn_journal_line_skipped(stand):
    torn = journal_line("секреты", "refused")[:25]
    rc, out = judge(stand, [entry("след доставки")], [torn, journal_line("след доставки", "refused")], 1)
    assert rc == 0, f"оборванная строка журнала уронила суд, код {rc}:\n{out}"
    assert "в карантине 1" in summary(out), f"после оборванной строки счёт не тот: «{summary(out)}»"


def case_s_solo_recheck_last_verdict(stand):
    # Ворота перепрогоняют красную соло (gates_recheck_reds): у флейка вторая строка
    # того же прогона — ok, и RED его не считает. Судит ПОСЛЕДНИЙ вердикт имени.
    rc, out = judge(stand, [entry("след доставки")],
                    [journal_line("след доставки", "refused"), journal_line("след доставки", "ok")], 0)
    assert rc == 0, f"флейк под карантином (соло зелёный) дал код {rc}:\n{out}"
    assert "счёт расходится" not in out, f"соло-зелёный посчитан красным:\n{out}"
    assert "карантин можно снять" in out, f"соло-зелёный не назван «можно снять»:\n{out}"
    rc2, out2 = judge(stand, [entry("след доставки")],
                      [journal_line("след доставки", "refused"), journal_line("след доставки", "refused")], 1)
    assert rc2 == 0 and "в карантине 1" in summary(out2), f"красный и соло не прикрыт: «{summary(out2)}»\n{out2}"


def case_shards_under_base_name(stand):
    # Ворота гонят проверку шардами «<имя> i/N» (check-shards.yaml), а карантин назван по
    # базовому имени: запись «очередь слияния» гасит красный шард, каждый шард — один красный.
    shards = [f"очередь слияния {i}/4" for i in range(1, 5)]
    rc, out = judge(stand, [entry("очередь слияния")],
                    [journal_line(n, "refused" if n.endswith(" 2/4") else "ok") for n in shards], 1)
    assert rc == 0, f"красный шард 2/4 под записью базового имени дал код {rc}:\n{out}"
    assert "в карантине 1" in summary(out) and "новых красных 0" in summary(out), \
        f"шард 2/4 посчитан не один раз: «{summary(out)}»\n{out}"
    assert "карантин можно снять" not in out, f"проверка с красным шардом названа зелёной:\n{out}"
    rc2, out2 = judge(stand, [entry("очередь слияния")],
                      [journal_line(n, "refused" if n.endswith((" 2/4", " 4/4")) else "ok") for n in shards], 2)
    assert rc2 == 0 and "в карантине 2" in summary(out2), \
        f"два красных шарда — не два в карантине (код {rc2}): «{summary(out2)}»\n{out2}"


def gate_mode(stand: Path, entries: list[str], name: str):
    """Суд одного имени для pre-commit: «--гейт <имя>» без журнала и счёта прогона.
    Карта та же, что у judge: условие строит сам случай."""
    judge(stand, entries, [], 0, need_summary=False)
    proc = subprocess.run(
        [sys.executable, str(JUDGE), "--гейт", name, "--карантин", str(stand / "gates-quarantine.yaml"),
         "--карта", str(stand / "dev-map.yaml"), "--сегодня", TODAY.isoformat()],
        capture_output=True, text=True, timeout=60)
    return proc.returncode, proc.stdout + proc.stderr


def case_t_gate_mode_for_pre_commit(stand):
    # Карантин копии гасит красную и в pre-commit на срок (пятый откат копии сети, 17.11):
    # обновление ставится с известной неглавной красной, и если она стоит в pre-commit
    # копии, коммиты встают (у копии сети так было после строки crontab). pre-commit зовёт
    # суд по имени: «_» его имени — пробел имени ворот («библиотека_процессов»).
    # Зелёным оставит: режим, который отвечает 0 на любое имя, — ловят просрочка,
    # чужое имя и карточка вне карты ниже.
    rc, out = gate_mode(stand, [entry("библиотека процессов")], "библиотека_процессов")
    assert rc == 0, f"годная запись не прикрыла имя pre-commit, код {rc}:\n{out}"
    assert "карантин" in out and CARD in out, f"прикрытие не названо с карточкой:\n{out}"
    rc, out = gate_mode(stand, [entry("библиотека процессов")], "секреты")
    assert rc == 1, f"имя вне карантина прикрыто, код {rc}:\n{out}"
    rc, out = gate_mode(stand, [entry("библиотека процессов", made=day(-8), due=day(-1))],
                        "библиотека_процессов")
    assert rc == 1, f"просроченная запись прикрыла pre-commit, код {rc}:\n{out}"
    rc, out = gate_mode(stand, [entry("библиотека процессов", card="hr.no-such-card")],
                        "библиотека_процессов")
    assert rc == 1, f"запись без карточки в карте прикрыла pre-commit, код {rc}:\n{out}"


# Хук под пробой: дверь — для мутации КОПИИ хука, живой файл не правится.
PRE_COMMIT = Path(os.environ.get("PRE_COMMIT_GATE_UNDER_TEST") or HERE / "pre-commit-gate.sh")
HOOK_FUNCTIONS = ("journal", "fail", "подвести", "гейт")


def hook_functions() -> str:
    """Функции хука, которыми коммит судит гейт: «имя() {» … первая «}» с начала строки.
    Весь хук здесь не гоняется: он судит индекс настоящего репозитория минутами."""
    lines = PRE_COMMIT.read_text(encoding="utf-8").splitlines()
    parts = [l for l in lines if l.startswith(("YELLOW_CODE=", "GATE_FAILURES=("))]
    assert len(parts) == 2, f"в {PRE_COMMIT.name} нет ровно одной YELLOW_CODE= и GATE_FAILURES=(: {parts!r}"
    for name in HOOK_FUNCTIONS:
        start = next((i for i, l in enumerate(lines) if l.startswith(f"{name}() {{")), None)
        assert start is not None, f"в {PRE_COMMIT.name} нет функции {name}()"
        end = next(i for i in range(start + 1, len(lines)) if lines[i] == "}")
        parts += lines[start:end + 1]
    return "\n".join(parts)


def commit_gate(stand: Path, entries: list[str] | None, name: str):
    """Красный гейт `name` через функцию гейт() хука на своём проекте → (код, вывод).
    Карантин и карта — в PROJECT_DIR стенда, даты — от сегодняшних часов: хук суду
    «--сегодня» не передаёт. Суд карантина хук ищет рядом с собой — рядом с раннером
    лежит ссылка на настоящий gates-quarantine.py."""
    project = stand / "проект"
    (project / "harness" / "config").mkdir(parents=True)
    if entries is not None:
        (project / "harness" / "config" / "gates-quarantine.yaml").write_text(
            "карантин:\n" + "\n".join(entries) + "\n", encoding="utf-8")
    (project / "dev-map.yaml").write_text(
        f"version: 1\nmilestones:\n  - id: {MILESTONE_ID}\nlines:\n  - id: {LINE_ID}\n    tasks:\n"
        f"      - id: {CARD}\n        status: plan\n        title: проба\n", encoding="utf-8")
    scripts = stand / "scripts"
    scripts.mkdir()
    (scripts / "gates-quarantine.py").symlink_to(JUDGE)
    runner = scripts / "commit-gate-runner.sh"
    runner.write_text(
        "set -euo pipefail\n"
        f"LOG_DIR='{stand / 'log'}'\nGATES_LOG=\"$LOG_DIR/gates.jsonl\"\nCHANGED=''\nHEAD_SHA=probe\nRUNNER_JUDGED=0\n"
        + hook_functions()
        + f"\nгейт '{name}' bash -c 'echo сломалось; exit 1'\nподвести\necho ДОШЁЛ_ДО_КОНЦА\n",
        encoding="utf-8")
    proc = subprocess.run(["bash", str(runner)], capture_output=True, text=True, timeout=60, cwd=stand,
                          env={**os.environ, "PROJECT_DIR": str(project)})
    return proc.returncode, proc.stdout + proc.stderr


def case_u_commit_hook_under_quarantine(stand):
    # Связка хука с карантином копии: красный гейт pre-commit под годной записью
    # не останавливает коммит; без записи, с просроченной, без файла — останавливает.
    # Зелёным оставит: хук, гасящий любую красную при НАЛИЧИИ файла карантина, —
    # ловит чужое имя; суд по имени без «_»→пробел — ловит имя с «_».
    today = date.today()
    fresh = entry("библиотека процессов", made=(today - timedelta(days=1)).isoformat(),
                  due=(today + timedelta(days=6)).isoformat())
    rc, out = commit_gate(stand / "годная", [fresh], "библиотека_процессов")
    assert rc == 0 and "под карантином" in out and "ДОШЁЛ_ДО_КОНЦА" in out, \
        f"годная запись: коммит остановлен (код {rc}):\n{out}"
    stale = entry("библиотека процессов", made=(today - timedelta(days=8)).isoformat(),
                  due=(today - timedelta(days=1)).isoformat())
    for label, entries, name in (("чужое имя", [fresh], "секреты"),
                                 ("просроченная запись", [stale], "библиотека_процессов"),
                                 ("файла карантина нет", None, "библиотека_процессов")):
        rc, out = commit_gate(stand / label.replace(" ", "-"), entries, name)
        assert rc == 1 and "КОММИТ ОСТАНОВЛЕН" in out and "под карантином" not in out, \
            f"{label}: красный гейт не остановил коммит (код {rc}):\n{out}"


def alert_door(stand: Path) -> tuple[Path, Path]:
    """Подмена писателя задач (дверь HARNESS_ALERT_TASK): каждый вызов — строкой в свой файл."""
    calls, fake = stand / "alert-calls.jsonl", stand / "alert-task-fake.py"
    if not fake.exists():
        fake.write_text(f"#!{sys.executable}\nimport json, sys\n"
                        f"with open({str(calls)!r}, 'a', encoding='utf-8') as f:\n"
                        "    f.write(json.dumps(sys.argv[1:], ensure_ascii=False) + '\\n')\n"
                        "print('заведена')\n", encoding="utf-8")
        fake.chmod(0o755)
    return fake, calls


def door_lines(calls: Path) -> list[list[str]]:
    return [json.loads(l) for l in calls.read_text(encoding="utf-8").splitlines()] if calls.exists() else []


def door_calls(calls: Path) -> list[dict]:
    """Зовы, которые заводят задачу; гашение («--settle») судит свой случай."""
    return [call_args(argv) for argv in door_lines(calls) if "--key" in argv]


def deadlines(stand: Path, entries: list[str] | None, now: str, env: dict | None = None):
    """Суд сроков для чек-листа выпуска: «--сроки» без журнала и счёта прогона, часы — «--сейчас».
    Тревоги идут в подмену писателя задач; возврат: код, вывод, накопленные вызовы."""
    judge(stand, entries, [], 0, need_summary=False)
    fake, calls = alert_door(stand)
    proc = subprocess.run(
        [sys.executable, str(JUDGE), "--сроки", "--карантин", str(stand / "gates-quarantine.yaml"),
         "--карта", str(stand / "dev-map.yaml"), "--сейчас", now],
        capture_output=True, text=True, timeout=60,
        env={**os.environ, "HARNESS_ALERT_TASK": str(fake), "LOG_DIR": str(stand / "log"), **(env or {})})
    return proc.returncode, proc.stdout + proc.stderr, door_calls(calls)


def case_v_deadlines_for_release_checklist(stand):
    # Выпуск 0.15.0: 7 записей истекли в полночь, пока шли ворота поезда, — чек-лист с тех пор
    # судил «истекает в ближайшие 24 ч» находкой, и поезд стоял с 06.12 04:28 на ДЕЙСТВУЮЩИХ
    # записях. Решение смены 07.12: запас до срока — тревога смене (тот же писатель задач и
    # ключ, что у сторожа), стоп — только запись, которая уже не действует.
    # Зелёным оставит: суд, краснеющий на запасе (прежний), — ловит «сегодня» с кодом 1;
    # суд без тревоги — ловит пустые вызовы; суд, молчащий о просроченной, — ловит «устройство»;
    # запас, вшитый в код, а не из данных, — ловит QUARANTINE_ALERT_HOURS=2.
    evening = f"{TODAY.isoformat()}T20:00:00+05:00"
    fresh = entry("свежая", made=day(-1), due=day(3))
    rc, out, calls = deadlines(stand, [fresh], evening)
    assert rc == 0 and "сроки карантина" in out and not calls, \
        f"свежая запись — находка или тревога (код {rc}, вызовы {calls}):\n{out}"
    soon = stand / "запас"
    soon.mkdir()
    rc, out, calls = deadlines(soon, [entry("секреты", made=day(-3), due=day(0))], evening)
    assert rc == 0, f"запись действует до полуночи — а поезд встал (код {rc}):\n{out}"
    assert "ПЛОХО" not in out and "тревога" in out and "секреты" in out, \
        f"запас до срока не назван тревогой (код {rc}):\n{out}"
    assert len(calls) == 1 and calls[0].get("--key", "").startswith(WATCH_KEY_PREFIX) \
        and calls[0].get("--watcher") == "gates-quarantine" and "секреты" in calls[0].get("--title", ""), \
        f"тревога не ушла смене ключом сторожа: {calls}\n{out}"
    data = stand / "запас-из-данных"
    data.mkdir()
    rc, out, calls = deadlines(data, [entry("секреты", made=day(-3), due=day(0))], evening,
                               env={"QUARANTINE_ALERT_HOURS": "2"})
    assert rc == 0 and not calls, f"запас 2 ч из данных, до срока 4 ч — а тревога {calls} (код {rc}):\n{out}"
    rc, out, calls = deadlines(stand, [entry("устройство", made=day(-5), due=day(-1))], evening)
    assert rc == 1 and "устройство" in out and "срок вышел" in out, f"просроченная не названа (код {rc}):\n{out}"
    both = stand / "обе"
    both.mkdir()
    rc, out, calls = deadlines(both, [entry("секреты", made=day(-3), due=day(0)),
                                      entry("устройство", made=day(-5), due=day(-1)), fresh], evening)
    assert rc == 1 and "находок 1" in out and "устройство" in out and len(calls) == 1, \
        f"находка — только просроченная, запас — тревогой (код {rc}, вызовы {calls}):\n{out}"
    (stand / "без-файла").mkdir()
    rc, out, calls = deadlines(stand / "без-файла", None, evening)
    assert rc == 0, f"файла карантина нет — не находка, а код {rc}:\n{out}"




ROOT = HERE.parent
WATCH_SAYS = "продлить с причиной или починить"
WATCH_KEY_PREFIX = "gates-quarantine:"


def watch(stand: Path, entries: list[str] | None, now: str,
          extra_env: dict | None = None) -> tuple[int, str, list[dict]]:
    """Сторож сроков: «--сторож» зовёт писателя задач через дверь HARNESS_ALERT_TASK — здесь
    подмена, которая пишет каждый вызов строкой в свой файл. Боевой alert-task.py не зовётся:
    карта и журналы окружения тоже свои, на случай, если код дверь не прочтёт.
    Возврат: код, вывод, накопленные вызовы (повторный запуск того же стенда их дописывает)."""
    judge(stand, entries, [], 0, need_summary=False)
    fake, calls = alert_door(stand)
    env = {**os.environ, "HARNESS_ALERT_TASK": str(fake), "HARNESS_DEVMAP": str(stand / "dev-map.yaml"),
           "LOG_DIR": str(stand / "log"), **(extra_env or {})}
    proc = subprocess.run(
        [sys.executable, str(JUDGE), "--сторож", "--карантин", str(stand / "gates-quarantine.yaml"),
         "--карта", str(stand / "dev-map.yaml"), "--сейчас", now],
        capture_output=True, text=True, timeout=60, env=env)
    return proc.returncode, proc.stdout + proc.stderr, door_calls(calls)


def call_args(argv: list[str]) -> dict:
    """«--key K --title T --text X …» → {"--key": K, …}: судим вызов по смыслу, не по порядку."""
    return {argv[i]: argv[i + 1] for i in range(len(argv) - 1) if argv[i].startswith("--")}


def case_w_watch_48h_task_for_shift(stand):
    # Поезда 01.12: записи карантина истекли в день поезда, чек-лист поймал их (--сроки), но в
    # день выпуска — поздно, круг повторялся. Сторож за 48 ч до срока заводит смене задачу
    # «продлить с причиной или починить» — по одной на гейт, повтор не плодит дубль.
    # Зелёным оставит: сторож с запасом 24 ч (как чек-лист) — запись через 30 ч молчит;
    # сторож на всякую запись — запись через ~100 ч даёт второй вызов; ключ со временем или
    # счётчиком — второй запуск даёт другой ключ (alert-task сводит в повтор только РАВНЫЙ ключ);
    # ключ без гейта — у двух гейтов один ключ, и вторая задача проглочена как повтор.
    now = f"{TODAY.isoformat()}T18:00:00+05:00"       # до конца дня срока day(1) — 30 ч
    soon = entry("quotepath", made=day(-5), due=day(1))
    later = entry("не скоро", made=day(-2), due=day(4))  # до конца дня day(4) — 102 ч
    rc, out, calls = watch(stand, [soon, later], now)
    assert rc == 0, f"сторож упал или не знает --сторож (код {rc}):\n{out}"
    assert len(calls) == 1, f"ждали ровно один вызов задачи (запись через 30 ч), а {len(calls)}: {calls}\n{out}"
    call = calls[0]
    key = call.get("--key", "")
    assert key.startswith(WATCH_KEY_PREFIX) and ALERT_KEY_FORM.fullmatch(key), \
        f"ключ задачи «{key}» не «{WATCH_KEY_PREFIX}<гейт>» формы patterns.КЛЮЧ_ТРЕВОГИ: {call}"
    said = f"{call.get('--title', '')}\n{call.get('--text', '')}"
    assert call.get("--title") and WATCH_SAYS in call.get("--text", ""), \
        f"текст задачи не говорит «{WATCH_SAYS}»: {call}"
    assert "quotepath" in said and CARD in said and "не скоро" not in said, \
        f"задача не называет свой гейт и карточку (или называет чужой): {call}"
    rc, out, calls = watch(stand, [soon, later], now)
    assert rc == 0 and len(calls) == 2 and calls[1].get("--key") == key, \
        f"повторный запуск: ключ не тот же — alert-task заведёт дубль (код {rc}): {calls}\n{out}"
    # Запас сторожа — данные (QUARANTINE_WATCH_HOURS), не число в коде.
    short = stand / "запас-24"
    short.mkdir()
    rc, out, calls = watch(short, [soon, later], now, {"QUARANTINE_WATCH_HOURS": "24"})
    assert rc == 0 and not calls, f"запас сторожа 24 ч из данных, до срока 30 ч — а вызовы {calls}:\n{out}"


def case_x_watch_key_per_gate(stand):
    # Две близкие записи — два вызова с РАЗНЫМИ ключами; просроченная — тоже задача смене
    # (её уже судит --сроки как находку); файла нет — ни одного вызова, код 0.
    now = f"{TODAY.isoformat()}T18:00:00+05:00"
    near = [entry("quotepath", made=day(-5), due=day(1)),
            entry("след доставки", made=day(-6), due=day(0)),
            entry("устройство", made=day(-7), due=day(-1))]
    rc, out, calls = watch(stand, near, now)
    keys = [c.get("--key") for c in calls]
    assert rc == 0 and len(calls) == 3, f"ждали три вызова (две близкие и просроченная), код {rc}: {calls}\n{out}"
    assert len(set(keys)) == 3, f"ключи гейтов совпали — alert-task проглотит задачу как повтор: {keys}"
    (stand / "без-файла").mkdir()
    rc, out, calls = watch(stand / "без-файла", None, now)
    assert rc == 0 and not calls, f"файла карантина нет: код {rc}, вызовы {calls}\n{out}"


def case_x2_watch_settles_gone(stand):
    # 22.12: три карточки gates-quarantine:* висели красными при пустом карантине — сторож
    # заводил тревоги и не гасил ни одной. Каждый прогон называет красное сейчас, остальное
    # гасит писатель. Зелёным оставит: гашение без списка красных — гаснет и живая запись.
    now = f"{TODAY.isoformat()}T18:00:00+05:00"
    soon = entry("quotepath", made=day(-5), due=day(1))
    rc, out, calls = watch(stand, [soon, entry("не скоро", made=day(-2), due=day(4))], now)
    settle = [argv for argv in door_lines(stand / "alert-calls.jsonl") if "--key" not in argv]
    assert settle == [["--settle", WATCH_KEY_PREFIX, "--red", calls[0]["--key"]]], \
        f"гашение не назвало красной ровно близкую запись: {settle}\n{out}"
    for name, entries in (("пусто", []), ("без-файла", None)):
        (stand / name).mkdir()
        rc, out, _ = watch(stand / name, entries, now)
        settle = door_lines(stand / name / "alert-calls.jsonl")
        assert rc == 0 and settle == [["--settle", WATCH_KEY_PREFIX, "--red"]], \
            f"карантин {name}: тревоги не гаснут (код {rc}): {settle}\n{out}"


def case_x3_expired_without_check(stand):
    # Копия sample-28 08.12: шесть просроченных записей на проверки, которых в воротах уже нет, —
    # семь тревог, а чинить и продлевать нечего. Такая запись ничего не прикрывает: названа, но не беда.
    # Зелёным оставит: суд, прощающий любую просрочку, — ловит запись живой проверки рядом;
    # суд, что верит одному списку gates.sh, — ловит красная в этом прогоне проверка вне списка.
    gone, alive = (entry(gate, made=day(-8), due=day(-1)) for gate in ("проверки больше нет", "устройство"))
    rc, out = judge(stand, [gone], [journal_line("секреты", "ok")], 0)
    assert rc == 0 and "бед карантина 0" in summary(out), f"запись без проверки — беда (код {rc}):\n{out}"
    assert "карантин можно снять · проверки больше нет" in out, f"запись без проверки не названа:\n{out}"
    rc, out = judge(stand, [gone, alive], [journal_line("секреты", "ok")], 0)
    assert rc == 1 and "бед карантина 1" in summary(out), f"просрочка живой проверки прощена (код {rc}):\n{out}"
    rc, out = judge(stand, [gone], [journal_line("проверки больше нет", "refused")], 1)
    assert rc == 2 and "срок вышел" in out, f"проверка шла и красна, а запись сочтена пустой (код {rc}):\n{out}"
    rc, out = judge(stand, [entry("проверки больше нет", card=None)], [journal_line("секреты", "ok")], 0)
    assert rc == 1 and "нет карточки" in out, f"действующая запись без карточки прощена (код {rc}):\n{out}"
    now = f"{TODAY.isoformat()}T18:00:00+05:00"
    soon = entry("проверки больше нет", made=day(-5), due=day(1))
    (stand / "до-срока").mkdir()
    rc, out, calls = watch(stand / "до-срока", [soon], now)
    assert rc == 0 and not calls, f"до срока записи снятой проверки сторож зовёт чинить: {calls}\n{out}"
    rc, out, calls = watch(stand, [gone, alive], now)
    assert rc == 0 and len(calls) == 1 and "устройство" in calls[0].get("--title", ""), \
        f"сторож: ждали одну тревогу, о живой проверке, а {calls}\n{out}"


def case_y_watch_registered_as_job(stand):
    # Сторож без строки расписания мёртв и незаметен: задание «gates-quarantine.py --сторож»
    # обязано стоять в system-jobs.yaml (его ставит install-new.py; блок порождён из
    # process-library.yaml). Список заданий берётся разбором: пусто — провал.
    jobs = (yaml.safe_load((ROOT / "harness/config/system-jobs.yaml").read_text(encoding="utf-8"))
            or {}).get("задания") or []
    assert jobs, "system-jobs.yaml: список «задания» пуст или не разобран"
    mine = [j for j in jobs if "scripts/gates-quarantine.py" in str(j.get("команда"))
            and "--сторож" in str(j.get("команда"))]
    assert len(mine) == 1, f"задания «gates-quarantine.py --сторож» в system-jobs.yaml: {mine} (всего заданий {len(jobs)})"
    assert mine[0].get("расписание") and mine[0].get("журнал"), f"задание без расписания или журнала: {mine[0]}"


def case_z_only_gates_of_gates_sh(stand):
    # Карантин гасит только имя гейта ворот (scripts/gates.sh): гейты трубы pre-commit
    # («пайплайн», «безопасность») — не неглавная красная обновления, а сам порядок работы.
    # Зелёным оставит: суд без сверки с gates.sh (запись «пайплайн» прикроет); сверка по
    # пустому списку (не прикроет и «библиотеку процессов» — её ловит первая проверка).
    rc, out = gate_mode(stand, [entry("библиотека процессов")], "библиотека_процессов")
    assert rc == 0, f"имя гейта ворот перестало гаситься, код {rc}:\n{out}"
    # «безопасность» — гейт трубы, которого нет в gates.sh; «пайплайн» и «тесты до кода»
    # в gates.sh есть (проверки с теми же именами), их суд не отличит — держит хук ниже.
    rc, out = gate_mode(stand, [entry("безопасность")], "безопасность")
    assert rc == 1, f"запись «безопасность» погасила гейт вне ворот, код {rc}:\n{out}"
    assert "карантин не действует на безопасность: не гейт ворот" in out, f"отказ не назван:\n{out}"
    # Хук: гейты трубы не гасятся и тогда, когда одноимённая проверка есть в воротах
    # («тесты до кода» — и проверка gates.sh, и гейт трубы тесты_до_кода): сверка суда
    # со списком ворот её не остановит, держит только исключение трубы в хуке.
    # Зелёным оставит: хук без исключения трубы — ловит запись «тесты до кода».
    today = date.today()
    fresh = {"made": (today - timedelta(days=1)).isoformat(), "due": (today + timedelta(days=6)).isoformat()}
    for gate, hook_name in (("пайплайн", "пайплайн"), ("тесты до кода", "тесты_до_кода")):
        hook_stand = stand / f"хук-{hook_name}"
        hook_stand.mkdir()
        rc, out = commit_gate(hook_stand, [entry(gate, **fresh)], hook_name)
        assert rc == 1 and "КОММИТ ОСТАНОВЛЕН" in out and "под карантином" not in out, \
            f"хук: запись «{gate}» погасила гейт трубы {hook_name} (код {rc}):\n{out}"
        assert f"карантин не действует на {hook_name}" in out, f"хук не показал отказ:\n{out}"


def case_map_read_fast_and_once(stand):
    # Чтение карты судом и общим загрузчиком — своя проба, ворота зовут её отсюда.
    proc = subprocess.run([sys.executable, str(HERE / "test_yaml_fast.py")],
                          capture_output=True, text=True, timeout=600)
    assert proc.returncode == 0, f"проба чтения YAML красная:\n{proc.stdout + proc.stderr}"



CASES = [
    ("а) свежий карантин → зелёный", case_a_fresh_quarantine_green),
    ("б) новый красный вне карантина", case_b_new_red_outside),
    ("в) просроченный карантин красный", case_c_expired),
    ("г) срок > 7 дней красный", case_d_longer_than_week),
    ("д) карточки нет в карте / нет поля", case_e_card_not_in_map),
    ("е) зелёный в карантине: можно снять", case_f_green_under_quarantine),
    ("ж) нет файла / пусто: как раньше", case_g_no_file_as_before),
    ("з) чужой прогон не в счёт", case_h_other_run_ignored),
    ("и) красный без строки журнала — новый", case_i_red_without_journal_line),
    ("к) срок = сегодня ещё годен", case_j_due_today_valid),
    ("л) две записи на гейт — одна беда", case_k_two_entries_one_gate),
    ("м) беда без нового красного — код 1", case_l_bad_without_new_red),
    ("н) дата не разбирается — беда", case_m_date_not_parsed),
    ("о) суд упал — код 1", case_n_judge_crash_is_red),
    ("п) код не выше 255", case_o_code_capped),
    ("р) счёт расходится — беда", case_p_count_mismatch),
    ("с) карточка — только id задачи", case_q_card_is_task_only),
    ("т) оборванная строка журнала пропускается", case_r_torn_journal_line_skipped),
    ("у) перепрогон соло: судит последний вердикт", case_s_solo_recheck_last_verdict),
    ("у2) шарды гасятся записью базового имени, каждый — один красный", case_shards_under_base_name),
    ("ф) имя pre-commit под карантином копии", case_t_gate_mode_for_pre_commit),
    ("х) хук pre-commit: красный гейт под карантином копии", case_u_commit_hook_under_quarantine),
    ("ц) сроки для чек-листа: запас — тревога, стоп — только истёкшая", case_v_deadlines_for_release_checklist),
    ("ч) сторож: за 48 ч до срока — задача смене", case_w_watch_48h_task_for_shift),
    ("ш) сторож: ключ на гейт, просроченная тоже, без файла тихо", case_x_watch_key_per_gate),
    ("ш2) сторож гасит тревоги записей, которых больше нет", case_x2_watch_settles_gone),
    ("ш3) просрочка записи, чьей проверки в воротах нет, — не беда", case_x3_expired_without_check),
    ("щ) сторож стоит в system-jobs.yaml", case_y_watch_registered_as_job),
    ("э) карантин гасит только гейты ворот", case_z_only_gates_of_gates_sh),
    ("ю) карта читается быстро и один раз", case_map_read_fast_and_once),
]


def main() -> int:
    failed = 0
    for title, case in CASES:
        with tempfile.TemporaryDirectory(prefix="gates-quarantine-probe-") as tmp:
            try:
                case(Path(tmp))
                print(f"  ок    {title}")
            except AssertionError as err:
                failed += 1
                print(f"  ПЛОХО {title}: {err}")
    print(f"КАРАНТИН ВОРОТ: случаев {len(CASES)}, неудач {failed}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
