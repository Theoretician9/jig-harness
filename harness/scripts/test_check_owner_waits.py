#!/usr/bin/env python3
"""Проба гейта ожиданий владельца: scripts/check-owner-waits.py ЦЕЛИКОМ, процессом.

Зачем. Смена вписала в STATE.md «RUNNER_* не включать без владельца» без его слова,
следующая приняла строку за правило и ждала часами. Гейт требует от каждого
ожидания владельца основания: вид согласия (выкат, необратимое…) или ссылку на
его слово. Спека — в каталоге задачи (трейлер Dev-Map коммита).

Стенд — свой временный каталог со STATE.md и handover; данные гейта — живой
harness/config/owner-waits.yaml (ключ --config). Красные строки берутся РАЗБОРОМ
вывода («<файл>: строка N: …»), а не по коду возврата.

Дверь пробы: OWNER_WAITS_GATE — путь копии гейта (мутации).
Прогон: python3 scripts/test_check_owner_waits.py
"""
import os
import pathlib
import re
import subprocess
import sys
import tempfile

import yaml

ROOT = pathlib.Path(__file__).resolve().parent.parent
GATE = pathlib.Path(os.environ.get("OWNER_WAITS_GATE") or ROOT / "scripts" / "check-owner-waits.py")
CONFIG = ROOT / "harness" / "config" / "owner-waits.yaml"
REFUSAL = "ожидание владельца без основания — его «да» нужно только на выкат и необратимое"

# Строка STATE.md из a20011b7d (29.11 01:12) дословно: соседний фрагмент
# «мутации deploy.sh» несёт вид, но основание обязано стоять в СВОЁМ фрагменте.
CASE_A20011 = ("always-green-master (lnmut6/lpic9 переподача, 3 флейка, носитель LOG_DIR "
               "nightly-gates), limit-switch (в очереди), offload (runner Ф: RUNNER_* не "
               "включать без владельца), stop-deferring (сведение поезда; ежедневный запуск — "
               "решение владельцу), reference-ci-cd (мутации deploy.sh), guard-bash-false-consent, "
               "optimize-token-spend-now (замер рычагов).")

# (имя, строка, красная ли)
CASES = [
    ("a20011b7d: не включать без владельца", CASE_A20011, True),
    ("вид выкат", "* Ждёт владельца: выкат v0.15", False),
    ("ссылка inbox", "* Ждёт слова владельца (inbox:1795899459.776997096) по тексту партнёра", False),
    ("спека и память владельца", "* Спека сноса ждёт ответа владельца «спека да» — [[owner-spec-approval]]", False),
    ("вид необратимое", "* До слова владельца: необратимая чистка журнала", False),
    ("ротация секретов", "* Без согласия владельца — ротация секретов бота", False),
    ("ссылка ORDERS.md", "* Только с согласия владельца — слово в память/ORDERS.md", False),
    ("nonce кнопки", "* Ждёт его «да» владельца nonce=4f9a2c1d", False),
    ("без признака", "* Тень второго сервера: включает помощник, 50 пар, обратимо", False),
    ("без признака, слово «владелец»", "* Владелец спросил про поезд — ответ отправлен", False),
    # Падежные и лицевые формы признака — без основания все красные.
    ("ждёт ответа владельца", "* Ждёт ответа владельца: тексты партнёра 23–25.11", True),
    ("ждут решения владельца", "* Карточки ждут решения владельца", True),
    ("ждём владельца", "* Тень Ф2 — ждём владельца", True),
    ("ожидает согласия владельца", "* Сведение ожидает согласия владельца", True),
    ("до ответа владельца", "* До ответа владельца не трогать runner", True),
    ("без слова владельца", "* Без слова владельца ключ не включать", True),
    ("не включать без", "* RUNNER_SHADOW не включать без него", True),
    ("только с согласия", "* Сведение тени — только с его согласия", True),
    ("жду его", "* Жду его по тени второго сервера", True),
    ("согласие владельца", "* Нужно согласие владельца на тень", True),
    # «удалённый» — это «на другом сервере», не удаление: тень runner Ф ждала именно так.
    ("удалённый — не вид удаление", "* Runner Ф на удалённом сервере не включать без владельца", True),
]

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


def run_gate(repo: pathlib.Path) -> tuple[int, str]:
    run = subprocess.run([sys.executable, str(GATE), "--repo", str(repo), "--config", str(CONFIG)],
                         capture_output=True, text=True, timeout=60)
    return run.returncode, run.stdout + run.stderr


def red_lines(out: str, file_name: str) -> set[int]:
    """Номера строк, которые гейт назвал красными в файле file_name, — разбором вывода."""
    found = set()
    for line in out.splitlines():
        hit = re.search(r"строка (\d+): " + re.escape(REFUSAL), line)
        if hit and file_name in line:
            found.add(int(hit.group(1)))
    return found


def stand(base: pathlib.Path, state: str | None, handovers: dict[str, str] = {}) -> pathlib.Path:
    (base / "docs" / "handover").mkdir(parents=True)
    if state is not None:
        (base / "STATE.md").write_text(state, encoding="utf-8")
    for name, text in handovers.items():
        (base / "docs" / "handover" / name).write_text(text, encoding="utf-8")
    return base


def case_single_lines() -> None:
    for name, line, red in CASES:
        with tempfile.TemporaryDirectory() as tmp:
            repo = stand(pathlib.Path(tmp), f"# STATE\n\n{line}\n")
            rc, out = run_gate(repo)
            expected = {3} if red else set()
            got = red_lines(out, "STATE.md")
            check(f"{name}: {'красно' if red else 'зелено'}",
                  got == expected and rc == (1 if red else 0),
                  f"код {rc}, красные строки {sorted(got)}, вывод: {out.strip()[:300]}")


def case_whole_file() -> None:
    """Все случаи одним файлом: красными названы ровно строки красных случаев."""
    with tempfile.TemporaryDirectory() as tmp:
        text = "".join(line + "\n" for _, line, _ in CASES)
        repo = stand(pathlib.Path(tmp), text)
        rc, out = run_gate(repo)
        expected = {n for n, (_, _, red) in enumerate(CASES, 1) if red}
        got = red_lines(out, "STATE.md")
        check("весь файл: красные ровно строки красных случаев", got == expected and rc == 1,
              f"код {rc}, ждали {sorted(expected)}, получили {sorted(got)}")


def case_freshest_handover() -> None:
    """Судится свежайший по имени handover; старый — нет."""
    with tempfile.TemporaryDirectory() as tmp:
        repo = stand(pathlib.Path(tmp), "# STATE\n", {
            "SESSION-HANDOFF-2026-11-28.md": "- старое: ждём владельца\n",
            "SESSION-HANDOFF-2026-11-29.md": "# передача\n- тень Ф2 не включать без владельца\n"})
        rc, out = run_gate(repo)
        fresh = red_lines(out, "SESSION-HANDOFF-2026-11-29.md")
        old = red_lines(out, "SESSION-HANDOFF-2026-11-28.md")
        check("свежайший handover судится", fresh == {2} and rc == 1, f"код {rc}, {sorted(fresh)}")
        check("старый handover не судится", old == set(), f"{sorted(old)}")


def case_empty_state() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        repo = stand(pathlib.Path(tmp), "")
        rc, out = run_gate(repo)
        check("пустой STATE.md: зелено, не падает", rc == 0 and "Traceback" not in out,
              f"код {rc}, вывод: {out.strip()[:300]}")


def case_missing_state() -> None:
    """Предмета нет — судить нечего, это провал, а не зелень."""
    with tempfile.TemporaryDirectory() as tmp:
        repo = stand(pathlib.Path(tmp), None)
        rc, out = run_gate(repo)
        check("нет STATE.md: красно (код 2)", rc == 2 and "Traceback" not in out,
              f"код {rc}, вывод: {out.strip()[:300]}")


def case_kinds_cover_consent() -> None:
    """Каждый вид кнопки (owner_word.ВИДЫ_СОГЛАСИЯ) — основание в данных гейта."""
    sys.path.insert(0, str(ROOT / "scripts" / "lib"))
    import owner_word
    kinds = set(yaml.safe_load(CONFIG.read_text(encoding="utf-8"))["виды"])
    missing = set(owner_word.ВИДЫ_СОГЛАСИЯ) - kinds
    check("виды данных покрывают ВИДЫ_СОГЛАСИЯ", not missing, f"нет: {sorted(missing)}")


def main() -> int:
    if not GATE.is_file():
        print(f"ПЛОХО гейта нет: {GATE}")
        return 1
    for case in (case_kinds_cover_consent, case_single_lines, case_whole_file,
                 case_freshest_handover, case_empty_state, case_missing_state):
        case()
    print(f"путей {paths}, провалов {failures}")
    return 1 if failures or paths == 0 else 0


if __name__ == "__main__":
    sys.exit(main())
