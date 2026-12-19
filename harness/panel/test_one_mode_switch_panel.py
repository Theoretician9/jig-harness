#!/usr/bin/env python3
"""Проба одного переключателя режима, часть В: панель.

Решение владельца 18.12: «оставить один переключатель: хакатон / обычный / экономный(Pro)».
Контракт управляющего (журнал решений задачи):
  • state.режим() отдаёт ровно три режима — хакатон, обычный, экономный; без записанного
    HARNESS_MODE текущий — «обычный» (полного больше нет);
  • блок режима на странице — ровно три кнопки;
  • переключателей скорости (SPEED_MODE) и срока хакатона (HACKATHON_UNTIL) панель не отдаёт:
    ни в switches.yaml, ни в ответе server.переключатели().

Стенд — копия дерева во временном каталоге (scripts/lib, harness/panel, harness/config) со
своим паспортом, конфигом, состоянием и журналами; модули панели зовутся отдельным процессом
в окружении стенда — живые /etc/harness и /var/lib/harness не читаются.

    python3 harness/panel/test_one_mode_switch_panel.py     # 0 — всё зелёное, 1 — есть провал
"""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import yaml

HERE = Path(__file__).resolve().parent
ROOT = next(p for p in HERE.parents if (p / "harness" / "config").is_dir())
LIB = next(p for p in (ROOT / "scripts" / "lib", ROOT / "harness" / "scripts" / "lib") if p.is_dir())
CONFIG = ROOT / "harness" / "config"
NEW_MODES = ["хакатон", "обычный", "экономный"]
GONE_KEYS = {"SPEED_MODE", "HACKATHON_UNTIL"}
CHAT = "100000001"

results = []


def check(name: str, ok, detail="") -> None:
    results.append((name, bool(ok)))
    print(f"  {'ок   ' if ok else 'ПРОВАЛ'} {name}" + ("" if ok else f" — {detail}"), flush=True)


class Stand:
    def __init__(self):
        self.root = Path(tempfile.mkdtemp(prefix="one-mode-panel-probe-"))
        skip = shutil.ignore_patterns("__pycache__", "test_*", "*.pyc")
        shutil.copytree(LIB, self.root / "scripts" / "lib", ignore=skip)
        for name in ("write-key.py", "harness-mode.py"):
            shutil.copy(LIB.parent / name, self.root / "scripts" / name)
        shutil.copytree(HERE, self.root / "harness" / "panel", ignore=skip)
        self.cfg = self.root / "harness" / "config"
        self.cfg.mkdir()
        self.etc = self.root / "etc"
        self.etc.mkdir()
        for name in ("switches.yaml", "modes.yaml", "models.yaml", "pipeline.yaml",
                     "process-library.yaml", "process-library.json", "system-jobs.yaml", "mechanisms.yaml"):
            if (CONFIG / name).is_file():
                shutil.copy(CONFIG / name, self.cfg / name)
        conf = [line for line in (CONFIG / "harness.conf").read_text(encoding="utf-8").splitlines()
                if not line.startswith("HARNESS_MODE=")]
        (self.etc / "harness.conf").write_text("\n".join(conf) + "\n", encoding="utf-8")
        (self.etc / "install.conf").write_text(
            f'PROJECT_DIR="{self.root}"\nPROJECT_NAME="one-mode-panel-probe"\nTG_CHAT_ID="{CHAT}"\n',
            encoding="utf-8")
        for sub in ("state", "log", "hb", "panel"):
            (self.root / sub).mkdir()

    def env(self) -> dict:
        env = {k: v for k, v in os.environ.items() if k not in GONE_KEYS | {"HARNESS_MODE"}}
        env.update({
            "HARNESS_HOME": str(self.etc), "HARNESS_CONF": str(self.etc / "harness.conf"),
            "HARNESS_INSTALL_CONF": str(self.etc / "install.conf"),
            "STATE_DIR": str(self.root / "state"), "LOG_DIR": str(self.root / "log"),
            "HARNESS_LOG_DIR": str(self.root / "log"), "HARNESS_RUNS_DIR": str(self.root / "log"),
            "HEARTBEAT_DIR": str(self.root / "hb"), "PANEL_STATE_DIR": str(self.root / "panel"),
            "PANEL_STATE_DIR_LOGS": str(self.root / "log"),
            "HARNESS_STARTER": str(self.root / "pkg"),
            "HARNESS_MODES": str(self.cfg / "modes.yaml"),
            "HARNESS_PERECLUCHATELI": str(self.cfg / "switches.yaml"),
            "HARNESS_PROCESS_LIBRARY": str(self.cfg / "process-library.yaml"),
            "HARNESS_PROCESS_LIBRARY_JSON": str(self.cfg / "process-library.json"),
            "HARNESS_PROCESS_LIBRARY_LOCAL": str(self.root / "нет-слоя.json"),
            "PANEL_NO_SUDO": "1", "HARNESS_SELFTEST": "1", "PYTHONDONTWRITEBYTECODE": "1",
        })
        return env

    def cleanup(self):
        shutil.rmtree(self.root, ignore_errors=True)


# Модули панели стенда в окружении стенда: режим, ручки и блок кнопок одним ответом JSON.
SNIPPET = r"""
import json, sys
sys.path.insert(0, sys.argv[1])
import state, server, vid
mode = state.режим()
print(json.dumps({"режим": mode, "ключи": [r.get("ключ") for r in server.переключатели()],
                  "блок": vid._блок_режима(mode, "csrf-стенда")}, ensure_ascii=False))
"""


def panel_answer(s: Stand):
    run = subprocess.run([sys.executable, "-c", SNIPPET, str(s.root / "harness" / "panel")],
                         env=s.env(), capture_output=True, text=True, timeout=120, cwd=str(s.root))
    if run.returncode != 0:
        raise RuntimeError(f"панель стенда упала: {run.stderr.strip().splitlines()[-1:]}")
    return json.loads(run.stdout.strip().splitlines()[-1])


def registry():
    rows = (yaml.safe_load((CONFIG / "switches.yaml").read_text(encoding="utf-8")) or {}).get("переключатели") or []
    keys = [row.get("ключ") for row in rows]
    check("В0 условие: строки switches.yaml разобраны", len(keys) > 10, f"строк {len(keys)}")
    check("В1 в switches.yaml нет ручек SPEED_MODE и HACKATHON_UNTIL",
          not GONE_KEYS & set(keys), sorted(GONE_KEYS & set(keys)))


def panel():
    s = Stand()
    try:
        answer = panel_answer(s)
        names = [m.get("имя") for m in answer["режим"].get("режимы") or []]
        check("В2 state.режим() — ровно хакатон, обычный, экономный", sorted(names) == sorted(NEW_MODES), names)
        check("В3 без HARNESS_MODE текущий режим — «обычный»", answer["режим"].get("сейчас") == "обычный",
              answer["режим"].get("сейчас"))
        buttons = re.findall(r'name="режим" value="([^"]*)"', answer["блок"])
        check("В4 блок режима на странице — ровно три кнопки: хакатон, обычный, экономный",
              sorted(buttons) == sorted(NEW_MODES), f"кнопки {buttons}")
        check("В5 условие: панель отдала ручки", len(answer["ключи"]) > 10, f"ручек {len(answer['ключи'])}")
        check("В6 server.переключатели() не отдаёт SPEED_MODE и HACKATHON_UNTIL",
              not GONE_KEYS & set(answer["ключи"]), sorted(GONE_KEYS & set(answer["ключи"])))
    finally:
        s.cleanup()


def main() -> int:
    for group in (registry, panel):
        print(f"[{group.__name__}]", flush=True)
        try:
            group()
        except Exception as exc:  # noqa: BLE001 — группа краснеет с причиной, проба идёт дальше
            check(f"{group.__name__}: дошла до конца", False, f"{type(exc).__name__}: {exc}")
    failed = [n for n, ok in results if not ok]
    print(f"ОДИН РЕЖИМ В: {len(results) - len(failed)} ок, {len(failed)} провал из {len(results)}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
