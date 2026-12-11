#!/usr/bin/env python3
"""Пробы выключателя модуля «Разработка» — до кода.

Спека — спека.md в каталоге задачи (трейлер Dev-Map коммита). Судья —
scripts/lib/module_switch.py (enabled, UnknownModule); отказ — хук
scripts/hooks/launch_plan_guard.py на запуске шага трубы с меткой «Часть:».

Проба создаёт своё условие: временный каталог со своим harness.conf
(HARNESS_CONF), install.conf, журналами (HARNESS_LOG_DIR) и заглушкой
launch-plan.py (HARNESS_LAUNCH_PLAN). Живой конфиг не читается и не пишется.
Список модулей берётся разбором modules.yaml: пусто — провал.
"""
from __future__ import annotations

import importlib
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
HOOK = ROOT / "scripts" / "hooks" / "launch_plan_guard.py"
MODULES = ROOT / "harness" / "config" / "modules.yaml"
SWITCHES = ROOT / "harness" / "config" / "switches.yaml"
TREE_CONF = ROOT / "harness" / "config" / "harness.conf"
KEY = "MODULE_DEVELOPMENT"
TASK = "hr.module-dev-toggle-probe"

STUB_PLAN = """import json, os, sys
d = os.path.join(os.environ["HARNESS_LOG_DIR"], "планы-запуска")
os.makedirs(d, exist_ok=True)
with open(os.path.join(d, sys.argv[-1] + ".json"), "w", encoding="utf-8") as f:
    json.dump({"состояние": "мелкая"}, f, ensure_ascii=False)
"""

results: list[tuple[str, bool, str]] = []


def case(name: str):
    def wrap(fn):
        try:
            fn()
            results.append((name, True, ""))
        except Exception as exc:  # noqa: BLE001 — любая беда пробы = красный случай
            results.append((name, False, f"{type(exc).__name__}: {exc}"[:300]))
        return fn
    return wrap


def modules() -> list[dict]:
    return (yaml.safe_load(MODULES.read_text(encoding="utf-8")) or {}).get("модули") or []


def judge():
    sys.path.insert(0, str(ROOT / "scripts" / "lib"))
    return importlib.import_module("module_switch")


class Stand:
    """Временный каталог со своим конфигом; окружение пробы без живых путей."""

    def __init__(self, value: str | None):
        self.value = value
        self.tmp = tempfile.TemporaryDirectory(prefix="modswitch-")
        base = Path(self.tmp.name)
        self.logs = base / "logs"
        self.logs.mkdir()
        self.conf = base / "harness.conf"
        lines = ['HELPER_WORKTREE="1"']
        if value is not None:
            lines.append(f'{KEY}="{value}"')
        self.conf.write_text("\n".join(lines) + "\n", encoding="utf-8")
        (base / "install.conf").write_text(f'LOG_DIR="{self.logs}"\n', encoding="utf-8")
        stub = base / "launch-plan.py"
        stub.write_text(STUB_PLAN, encoding="utf-8")
        self.env = {k: v for k, v in os.environ.items() if k != KEY}
        self.env.update(HARNESS_HOME=str(base), HARNESS_CONF=str(self.conf),
                        HARNESS_INSTALL_CONF=str(base / "install.conf"),
                        HARNESS_LOG_DIR=str(self.logs), LOG_DIR=str(self.logs),
                        HARNESS_LAUNCH_PLAN=str(stub))

    def values(self) -> dict:
        return {} if self.value is None else {KEY: self.value}

    def hook(self, prompt: str, *args: str) -> subprocess.CompletedProcess:
        payload = {"tool_name": "Agent", "session_id": "probe-modswitch",
                   "tool_input": {"subagent_type": "harness-worker", "isolation": "worktree",
                                  "description": "проба выключателя", "prompt": prompt}}
        return subprocess.run([sys.executable, str(HOOK), *args], input=json.dumps(payload),
                              capture_output=True, text=True, env=self.env, timeout=60)

    def door(self) -> None:
        subprocess.run([sys.executable, str(HOOK), "--door", "проба: дверь не включает модуль"],
                       capture_output=True, text=True, env=self.env, timeout=30, check=True)

    def journal(self) -> list[dict]:
        path = self.logs / "вложенность.jsonl"
        if not path.exists():
            return []
        return [json.loads(l) for l in path.read_text(encoding="utf-8").splitlines() if l.strip()]


LABELED = f"Часть: {TASK}#1\nШаги: код."


def enabled_with(value: str | None, module_id: str = "development") -> bool:
    st = Stand(value)
    return judge().enabled(module_id, st.values())


@case("м0 modules.yaml разобран: модули есть, development выключаемый")
def _m0():
    mods = modules()
    assert mods, "список модулей пуст"
    dev = [m for m in mods if m.get("id") == "development"]
    assert dev and dev[0].get("выключаемый") is True, "development не выключаемый"


@case("с1 нет ключа → включён (по_умолчанию)")
def _s1():
    assert enabled_with(None) is True


@case("с2 MODULE_DEVELOPMENT=0 → выключен")
def _s2():
    assert enabled_with("0") is False


@case("с3 MODULE_DEVELOPMENT=1 → включён")
def _s3():
    assert enabled_with("1") is True


@case("с4 никогда_не_выключаемые модули при MODULE_<ID>=0 всё равно включены")
def _s4():
    never = [m["id"] for m in modules() if m.get("никогда_не_выключается") is True]
    assert never, "нет ни одного никогда_не_выключаемого модуля — разбор пуст"
    js = judge()
    off = [i for i in never if js.enabled(i, {f"MODULE_{i.upper()}": "0"}) is not True]
    assert not off, f"выключились: {off}"


@case("с4б судья читает слой конфига (HARNESS_CONF), если values не дан")
def _s4b():
    st = Stand("0")
    code = ("import sys; sys.path.insert(0, %r); import module_switch as m; "
            "print(m.enabled('development'))" % str(ROOT / "scripts" / "lib"))
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True,
                         env=st.env, timeout=30)
    assert out.stdout.strip() == "False", f"rc={out.returncode} {out.stdout!r} {out.stderr[-200:]!r}"


STAND_MODULES = """модули:
  - id: fixed
    элементы: []
  - id: optin
    выключаемый: true
    по_умолчанию: выключен
    элементы: []
"""


def stand_enabled(module_id: str, values: dict, modules_text: str = STAND_MODULES) -> str:
    """enabled() на своём modules.yaml (HARNESS_MODULES) в отдельном процессе."""
    st = Stand(None)
    path = Path(st.tmp.name) / "modules.yaml"
    path.write_text(modules_text, encoding="utf-8")
    code = ("import json, sys; sys.path.insert(0, %r); import module_switch as m; "
            "print(m.enabled(sys.argv[1], json.loads(sys.argv[2])))" % str(ROOT / "scripts" / "lib"))
    out = subprocess.run([sys.executable, "-c", code, module_id, json.dumps(values)],
                         capture_output=True, text=True, env={**st.env, "HARNESS_MODULES": str(path)},
                         timeout=30)
    return out.stdout.strip() or f"rc={out.returncode} {out.stderr[-200:]!r}"


@case("с4в не выключаемый модуль (ручки нет) при MODULE_<ID>=0 и без ключа включён")
def _s4c():
    assert stand_enabled("fixed", {"MODULE_FIXED": "0"}) == "True"
    assert stand_enabled("fixed", {}) == "True"


@case("с4г выключаемый с по_умолчанию «выключен»: нет ключа → выключен, 1 → включён")
def _s4d():
    assert stand_enabled("optin", {}) == "False"
    assert stand_enabled("optin", {"MODULE_OPTIN": "1"}) == "True"


@case("с5 неизвестный id → UnknownModule, не молчание")
def _s5():
    js = judge()
    try:
        js.enabled("no-such-module", {})
    except js.UnknownModule:
        return
    raise AssertionError("неизвестный модуль прошёл молча")


@case("х1 выкл + метка «Часть:» → отказ с причиной и «как включить»")
def _h1():
    st = Stand("0")
    proc = st.hook(LABELED)
    assert proc.returncode == 2, f"код {proc.returncode}, stderr {proc.stderr[-200:]!r}"
    for needle in (KEY, f"write-key.py {KEY} 1", "включить"):
        assert needle in proc.stderr, f"в отказе нет «{needle}»: {proc.stderr[-300:]!r}"
    rows = [r for r in st.journal() if r.get("outcome") == "refused"
            and (r.get("data") or {}).get("отказ") == "module-off"]
    assert rows, f"нет строки refused/module-off в журнале: {st.journal()[-2:]}"


@case("х2 выкл + открытая дверь → всё равно отказ")
def _h2():
    st = Stand("0")
    st.door()
    proc = st.hook(LABELED)
    assert proc.returncode == 2 and KEY in proc.stderr, f"код {proc.returncode}"


@case("х3 нет ключа → проход")
def _h3():
    proc = Stand(None).hook(LABELED)
    assert proc.returncode == 0 and KEY not in proc.stderr, \
        f"код {proc.returncode}, stderr {proc.stderr[-200:]!r}"


@case("х4 MODULE_DEVELOPMENT=1 → проход")
def _h4():
    proc = Stand("1").hook(LABELED)
    assert proc.returncode == 0 and KEY not in proc.stderr, \
        f"код {proc.returncode}, stderr {proc.stderr[-200:]!r}"


@case("х5 выкл без метки (не шаг трубы) → проход")
def _h5():
    proc = Stand("0").hook("Разбери журнал, без метки части.")
    assert proc.returncode == 0, f"код {proc.returncode}, stderr {proc.stderr[-200:]!r}"


@case("х6 modules.yaml не разобрать → проход со строкой сбоя, не трасса")
def _h6():
    # Сбой судьи не останавливает трубу: по умолчанию модуль включён, а сломанный
    # реестр иначе запер бы все шаги, в том числе починку самого реестра.
    st = Stand("1")
    broken = Path(st.tmp.name) / "modules.yaml"
    broken.write_text("модули: [\n", encoding="utf-8")
    st.env["HARNESS_MODULES"] = str(broken)
    proc = st.hook(LABELED)
    assert proc.returncode == 0 and "Traceback" not in proc.stderr, \
        f"код {proc.returncode}, stderr {proc.stderr[-200:]!r}"
    rows = [r for r in st.journal() if (r.get("data") or {}).get("сбой")]
    assert rows, f"сбой не записан: {st.journal()[-2:]}"


@case("р1 строка switches.yaml сходится с кодом и образцом конфига")
def _r1():
    reg = yaml.safe_load(SWITCHES.read_text(encoding="utf-8")) or {}
    rows = [r for r in reg.get("переключатели") or [] if r.get("ключ") == KEY]
    assert len(rows) == 1, f"строк {KEY} в switches.yaml: {len(rows)}"
    row = rows[0]
    assert row["читатель"] == "scripts/hooks/launch_plan_guard.py", row["читатель"]
    values = {v["значение"]: v for v in row.get("значения") or []}
    assert set(values) == {"0", "1"} and values["1"].get("по_умолчанию") is True, values
    spec = importlib.util.spec_from_file_location("check_switches", ROOT / "scripts" / "check-switches.py")
    cs = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(cs)
    troubles = cs.проверить({"переключатели": [row]},
                            {"harness.conf": str(TREE_CONF), "install.conf": str(TREE_CONF)})
    assert not troubles, troubles


def main() -> int:
    failed = [r for r in results if not r[1]]
    for name, ok, why in results:
        print(f"{'ok  ' if ok else 'FAIL'} {name}" + (f"\n     {why}" if why else ""))
    print(f"итог: случаев {len(results)}, неудач {len(failed)}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
