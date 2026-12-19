#!/usr/bin/env python3
"""Проба показа режима на панели и в диспетчере процессов (план
docs/plans/2026-11-26-harness-modes.md, срез 2, Task 10; спека задачи режимов §3.2 п. 4).

Гасит по режиму обёртка run-background.sh (её проба — группа В test_harness_modes.py),
а показывают состояние процесса панель (harness/panel/state.py → vid.py) и диспетчер
(scripts/process-dispatcher.py → lib/process_state.py) — и читают они только
BACKGROUND_PROCESSES. Контракт пробы:
  • в режиме, который гасит процесс (harness_modes.gated(id) не пуст), панель и диспетчер
    показывают его погашенным РЕЖИМОМ с причиной «режим <имя>», а не «погашен
    выключателем» и не «вне выключателя» (служба проверок — тоже);
  • обязательные задания режима и процесс, который режим пускает (хакатон пускает всё,
    кроме своих «кроме_заданий»), — как сейчас;
  • BACKGROUND_PROCESSES=off в пускающем режиме — по-прежнему «погашен выключателем»;
    off в гасящем режиме — причина режим: включённый ключ процесс не вернёт;
  • ключа HARNESS_MODE в конфиге нет (боевой до доустановки) — ничего не гасится;
  • правка modes.yaml видна долгоживущей панели без перезапуска (разбор кэшируется по mtime).

Список гасимых — РАЗБОРОМ: записи реестра процессов (класс фоновый, статус «работает»),
которым harness_modes.gated() отвечает непусто; пустой список — провал. Стенд свой:
mktemp, свой harness.conf, свои LOG_DIR и PANEL_STATE_DIR, копии modes.yaml и библиотеки
процессов, подменные systemctl/docker/systemd-analyze (отвечают ошибкой: состояние
«погашен» судится до них). Живые журналы, systemd и docker не трогаются.

    python3 scripts/test_process_mode_view.py
"""
import argparse
import importlib.util
import json
import os
import shutil
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CONFIG = ROOT / "harness" / "config"
LIGHT, HACKATHON = "экономный", "хакатон"
REASON = f"режим {LIGHT}"
SWITCH_WORDS = "погашен выключателем"

results = []


def check(name: str, ok: bool, detail: str = "") -> None:
    results.append((name, bool(ok)))
    print(f"  {'ок   ' if ok else 'ПРОВАЛ'} {name}" + ("" if ok else f" — {detail}"))


FAIL_PROGRAM = "#!/bin/sh\necho 'подмена стенда: нет systemd' >&2\nexit 1\n"


class Stand:
    def __init__(self):
        self.root = Path(tempfile.mkdtemp(prefix="process-mode-probe-"))
        self.cfg, self.bin, self.logs = self.root / "config", self.root / "bin", self.root / "logs"
        for folder in (self.cfg, self.bin, self.logs, self.root / "panel", self.root / "cgroup"):
            folder.mkdir()
        for name in ("modes.yaml", "process-library.yaml", "process-library.json", "mechanisms.yaml"):
            shutil.copy(CONFIG / name, self.cfg / name)
        for program in ("systemctl", "docker", "systemd-analyze"):
            path = self.bin / program
            path.write_text(FAIL_PROGRAM, encoding="utf-8")
            path.chmod(0o755)
        (self.logs / "process-runs.jsonl").write_text("", encoding="utf-8")
        self.conf = self.root / "harness.conf"
        (self.root / "install.conf").write_text('PROJECT_NAME="process-mode-probe"\n', encoding="utf-8")
        self.set(HACKATHON, "on")
        os.environ.update({
            "HARNESS_CONF": str(self.conf), "HARNESS_INSTALL_CONF": str(self.root / "install.conf"),
            "LOG_DIR": str(self.logs), "HARNESS_LOG_DIR": str(self.logs),
            "PANEL_STATE_DIR": str(self.root / "panel"), "PANEL_STATE_DIR_LOGS": str(self.logs),
            "HARNESS_MODES": str(self.cfg / "modes.yaml"),
            "HARNESS_PROCESS_LIBRARY": str(self.cfg / "process-library.yaml"),
            "HARNESS_PROCESS_LIBRARY_JSON": str(self.cfg / "process-library.json"),
            "HARNESS_PROCESS_LIBRARY_LOCAL": str(self.root / "нет-слоя.json"),
            "HARNESS_USTROJSTVO": str(self.cfg / "mechanisms.yaml"),
            "PROCESS_STATE_SYSTEMCTL": str(self.bin / "systemctl"),
            "PROCESS_STATE_DOCKER": str(self.bin / "docker"),
            "PROCESS_STATE_ANALYZE": str(self.bin / "systemd-analyze"),
            "PROCESS_STATE_CGROUP": str(self.root / "cgroup"),
            "PANEL_SYSTEMCTL": str(self.bin / "systemctl"),
            "HARNESS_SELFTEST": "1",
        })
        os.environ.pop("HARNESS_MODE", None)
        os.environ.pop("BACKGROUND_PROCESSES", None)

    def set(self, mode, background: str) -> None:
        """mode=None — строки HARNESS_MODE нет вовсе, как в боевом конфиге до доустановки."""
        line = f'HARNESS_MODE="{mode}"\n' if mode else ""
        self.conf.write_text(f'BACKGROUND_PROCESSES="{background}"\n{line}', encoding="utf-8")

    def cleanup(self):
        shutil.rmtree(self.root, ignore_errors=True)


def load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def gated_ids(modes) -> dict:
    """{запуск: [id]} записей реестра, которые экономный режим гасит, а хакатон пускает, — разбором,
    не списком пробы. Исключения выключателя не берутся: на них держится контроль «off — как сейчас»."""
    import yaml
    records = json.loads((CONFIG / "process-library.json").read_text(encoding="utf-8"))["процессы"]
    switch = (yaml.safe_load((CONFIG / "process-library.yaml").read_text(encoding="utf-8")) or {}).get("выключатель")
    exempt = {row["id"] for row in (switch or {}).get("исключения") or []}
    found: dict = {}
    for record in records:
        if (record.get("класс") == "фоновый" and str(record.get("статус", "")).startswith("работ")
                and record["id"] not in exempt):
            if modes.gated(record["id"]) and not modes.gated(record["id"], HACKATHON):
                found.setdefault(record["запуск"], []).append(record["id"])
    return found


# --- панель -----------------------------------------------------------------------------
def panel_view(state, vid) -> dict:
    library = state._process_library()
    return {card["id"]: (card, vid._p_card(card)) for card in library["записи"]}, library


def panel_cases(stand: Stand, cron: str, checks: str, must: str):
    print("П) панель: карточки процессов и состояния")
    sys.path.insert(0, str(ROOT / "harness" / "panel"))
    state = importlib.import_module("state")
    vid = importlib.import_module("vid")
    stand.set(LIGHT, "on")
    cards, library = panel_view(state, vid)
    html_cron, html_checks = cards.get(cron, ({}, ""))[1], cards.get(checks, ({}, ""))[1]
    check(f"П1 экономный: фоновый «{cron}» на карточке погашен режимом с причиной «{REASON}»",
          REASON in html_cron and SWITCH_WORDS not in html_cron and "идёт" not in html_cron,
          f"карточка: {html_cron[:240]!r}")
    check(f"П2 экономный: служба проверок «{checks}» на карточке погашена режимом, не «вне выключателя»",
          REASON in html_checks and "вне выключателя" not in html_checks and "ключом не гасится" not in html_checks,
          f"карточка: {html_checks[:240]!r}")
    card_must = cards.get(must, ({}, ""))[0]
    check(f"П3 экономный: обязательное «{must}» — идёт", card_must.get("состояние") == "идёт",
          f"состояние {card_must.get('состояние')!r}")
    states = state._process_states(library, {})
    for ident in (cron, checks):
        found = states.get(ident) or {}
        check(f"П4 экономный: состояние «{ident}» — disabled с причиной «{REASON}»",
              found.get("value") == "disabled" and REASON in str(found.get("why") or ""),
              f"value={found.get('value')!r} why={found.get('why')!r}")
    stand.set(HACKATHON, "on")
    cards, library = panel_view(state, vid)
    html_cron, html_checks = cards.get(cron, ({}, ""))[1], cards.get(checks, ({}, ""))[1]
    check("П5 хакатон: тот же фоновый — идёт, режима в карточке нет",
          cards.get(cron, ({}, ""))[0].get("состояние") == "идёт" and "режим" not in html_cron,
          f"карточка: {html_cron[:200]!r}")
    check("П6 хакатон: служба проверок — «вне выключателя», как сейчас", "вне выключателя" in html_checks,
          f"карточка: {html_checks[:200]!r}")
    stand.set(HACKATHON, "off")
    cards, _ = panel_view(state, vid)
    check("П7 хакатон + BACKGROUND_PROCESSES=off: фоновый — «погашен выключателем», как сейчас",
          SWITCH_WORDS in cards.get(cron, ({}, ""))[1], f"карточка: {cards.get(cron, ({}, ''))[1][:200]!r}")
    stand.set(None, "on")
    cards, library = panel_view(state, vid)
    html_cron, html_checks = cards.get(cron, ({}, ""))[1], cards.get(checks, ({}, ""))[1]
    found = state._process_states(library, {}).get(cron) or {}
    check("П8 ключа HARNESS_MODE нет: фоновый идёт, служба проверок — «вне выключателя», режима нет",
          cards.get(cron, ({}, ""))[0].get("состояние") == "идёт" and "вне выключателя" in html_checks
          and "режим" not in html_cron and found.get("value") != "disabled",
          f"карточка: {html_cron[:160]!r}; состояние {found.get('value')!r}")
    stand.set(LIGHT, "off")
    cards, library = panel_view(state, vid)
    html_cron = cards.get(cron, ({}, ""))[1]
    found = state._process_states(library, {}).get(cron) or {}
    check("П9 экономный + off: причина — режим (ключ включат — процесс всё равно погашен)",
          REASON in html_cron and SWITCH_WORDS not in html_cron and REASON in str(found.get("why") or ""),
          f"карточка: {html_cron[:200]!r}; why={found.get('why')!r}")


# --- диспетчер --------------------------------------------------------------------------
def dispatcher_cells(dispatcher, stand: Stand, idents) -> dict:
    args = argparse.Namespace(logs=str(stand.logs), proc="/proc",
                              library=str(stand.cfg / "process-library.json"))
    states = dispatcher.live_states(args, dispatcher.read_library(args), set(), time.time())
    return {ident: dispatcher.state_cell(states.get(ident)) for ident in idents}


def dispatcher_cases(stand: Stand, cron: str, checks: str):
    print("Д) process-dispatcher.py: столбец состояния")
    dispatcher = load_module("process_dispatcher_probe", ROOT / "scripts" / "process-dispatcher.py")
    stand.set(LIGHT, "on")
    cells = dispatcher_cells(dispatcher, stand, (cron, checks))
    for ident in (cron, checks):
        check(f"Д1 экономный: «{ident}» — погашен режимом с причиной «{REASON}»",
              REASON in cells[ident] and SWITCH_WORDS not in cells[ident], f"ячейка {cells[ident]!r}")
    stand.set(HACKATHON, "on")
    cells = dispatcher_cells(dispatcher, stand, (cron,))
    check("Д2 хакатон: тот же фоновый — не погашен", "погашен" not in cells[cron], f"ячейка {cells[cron]!r}")
    stand.set(HACKATHON, "off")
    cells = dispatcher_cells(dispatcher, stand, (cron,))
    check("Д3 хакатон + off: «погашен выключателем», как сейчас", SWITCH_WORDS in cells[cron],
          f"ячейка {cells[cron]!r}")
    stand.set(None, "on")
    cells = dispatcher_cells(dispatcher, stand, (cron,))
    check("Д4 ключа HARNESS_MODE нет: фоновый не погашен", "погашен" not in cells[cron], f"ячейка {cells[cron]!r}")
    stand.set(LIGHT, "off")
    cells = dispatcher_cells(dispatcher, stand, (cron,))
    check("Д5 экономный + off: причина — режим", REASON in cells[cron] and SWITCH_WORDS not in cells[cron],
          f"ячейка {cells[cron]!r}")


def cache_case(stand: Stand, modes, cron: str):
    """Разбор modes.yaml держится, пока файл не правлен: правка режима видна тому же процессу
    (панель живёт долго) без перезапуска."""
    print("К) кэш разбора modes.yaml")
    stand.set(LIGHT, "on")
    before = modes.gated(cron)
    path = stand.cfg / "modes.yaml"
    text = path.read_text(encoding="utf-8")
    anchor = "    задания: [resource-report,"
    # якорь ищется внутри записи экономного: такая же строка заданий есть и у соседних режимов
    start = text.index(f"\n  {LIGHT}:")
    cut = text.index(anchor, start)
    path.write_text(text[:cut] + f"    задания: [{cron}, resource-report," + text[cut + len(anchor):], encoding="utf-8")
    stamp = path.stat().st_mtime_ns + 2_000_000_000
    os.utime(path, ns=(stamp, stamp))
    check(f"К1 правка modes.yaml (экономный пускает «{cron}») видна без перезапуска",
          text.count(anchor) >= 1 and before == REASON and modes.gated(cron) == "",
          f"якорей {text.count(anchor)}; до {before!r}, после {modes.gated(cron)!r}")


def guarded(name: str, case, *args):
    try:
        case(*args)
    except Exception as error:  # noqa: BLE001 — проба называет причину, а не падает
        check(f"{name}: случай упал", False, f"{type(error).__name__}: {error}"[:300])


def main() -> int:
    stand = Stand()
    try:
        modes = load_module("harness_modes_probe", ROOT / "scripts" / "lib" / "harness_modes.py")
        stand.set(LIGHT, "on")
        found = gated_ids(modes)
        cron = (found.get("крон") or [None])[0]
        checks = (found.get("служба-проверок") or [None])[0]
        must = "backup"
        check("Г0 разбор: экономный гасит хоть один крон и хоть одну службу проверок, backup не гасит",
              bool(cron and checks) and not modes.gated(must), f"гасимые по запуску: {found}")
        if cron and checks:
            guarded("П", panel_cases, stand, cron, checks, must)
            guarded("Д", dispatcher_cases, stand, cron, checks)
            guarded("К", cache_case, stand, modes, cron)
    finally:
        stand.cleanup()
    failed = [n for n, ok in results if not ok]
    print(f"ИТОГ показа режима: {len(results) - len(failed)} ок, {len(failed)} провал из {len(results)}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
