#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Проба: метки inbox снимает orders.py, а гейт прополки не краснеет.

Откуда взята. Находки трёх копий (sample-34 20.11, 04.12; sample-27 09.12, 10.12;
sample-11 17.12): `orders.py` снимает метку `<!-- inbox:<id> -->` из
память/ORDERS.md в спутник, а `check-memory-weeding.py` видит ушедшую строку без
архива и останавливает коммит памяти на каждом обходе демона. sample-11
22.11: склеенная метка `<!-- inbox:A inbox:B -->` писателем не разбиралась вовсе.
sample-34 21.11: потолок ORDERS_MAX зашит в код, копия не может его задать данными.

Что судится (каждый случай — свой стенд во временном каталоге):
  - orders.py снял метку → гейт прополки --staged зелёный, прежняя строка в архиве;
  - склеенная метка из двух id → оба id в спутнике и в архиве, в ORDERS.md меток нет;
  - ORDERS_MAX берётся ключом из harness.conf (умолчание 3900) — и гигиеной,
    и прополкой указаний.

Прогон: python3 scripts/test_orders_markers.py
"""
from __future__ import annotations

import atexit
import importlib.util
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts" / "lib"))
from stand import git_with  # noqa: E402

STAND = Path(tempfile.mkdtemp(prefix="orders-markers-"))
atexit.register(shutil.rmtree, STAND, ignore_errors=True)
GIT_ENV = dict(os.environ, GIT_AUTHOR_NAME="проба", GIT_AUTHOR_EMAIL="p@stand.invalid",
               GIT_COMMITTER_NAME="проба", GIT_COMMITTER_EMAIL="p@stand.invalid",
               GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_NOSYSTEM="1")
LAYERS = "без_потерь: [память/ORDERS.md]\nархив_прополки: память/archive/\n"
git = git_with(env=GIT_ENV)

spec = importlib.util.spec_from_file_location("orders", ROOT / "scripts" / "orders.py")
orders = importlib.util.module_from_spec(spec)
spec.loader.exec_module(orders)

failures = 0


def check(name: str, ok: bool, details: str = "") -> None:
    global failures
    failures += not ok
    print(("ок    · " if ok else "ПЛОХО · ") + name + ("" if ok else f" — {details[:400]}"))


def make_repo(name: str, orders_text: str) -> Path:
    repo = STAND / name
    (repo / "память").mkdir(parents=True)
    (repo / "harness/config").mkdir(parents=True)
    (repo / "harness/config/memory-layers.yaml").write_text(LAYERS, encoding="utf-8")
    (repo / "память/ORDERS.md").write_text(orders_text, encoding="utf-8")
    git(repo, "init", "-q", "-b", "master")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "стенд")
    return repo


def judge(repo: Path) -> tuple[int, str]:
    env = dict(os.environ, MEMORY_WEEDING_ROOT=str(repo),
               MEMORY_LAYERS=str(repo / "harness/config/memory-layers.yaml"))
    done = subprocess.run([sys.executable, str(ROOT / "scripts/check-memory-weeding.py"), "--staged"],
                          capture_output=True, text=True, timeout=60, cwd=str(repo), env=env)
    return done.returncode, (done.stdout + done.stderr).strip()


def archive_text(repo: Path) -> str:
    folder = repo / "память/archive"
    return "".join(p.read_text(encoding="utf-8") for p in sorted(folder.rglob("*.md"))) \
        if folder.is_dir() else ""


def case_single_marker() -> None:
    line = "- 05.11 правило: искать дома по карте <!-- inbox:300.1 -->"
    repo = make_repo("single", f"# указания\n\n{line}\n<!-- inbox:400.2 -->\n")
    orders.перенести_маркеры(repo)
    git(repo, "add", "-A")
    rc, out = judge(repo)
    check("orders.py снял метку → гейт прополки зелёный", rc == 0, out[-300:])
    check("снятая метка ушла из ORDERS.md",
          "inbox:" not in (repo / "память/ORDERS.md").read_text(encoding="utf-8"))
    check("прежняя строка с меткой — в архиве", line in archive_text(repo), archive_text(repo)[-300:])


def case_glued_marker() -> None:
    line = "- 06.11 правило: отвечать серией <!-- inbox:501.1 inbox:502.2 -->"
    repo = make_repo("glued", f"# указания\n\n{line}\n")
    orders.перенести_маркеры(repo)
    git(repo, "add", "-A")
    text = (repo / "память/ORDERS.md").read_text(encoding="utf-8")
    satellite = (repo / orders.СПУТНИК).read_text(encoding="utf-8") \
        if (repo / orders.СПУТНИК).exists() else ""
    check("склеенная метка снята целиком", "inbox:" not in text and "<!--" not in text, text)
    check("оба id склеенной метки — в спутнике",
          "501.1" in satellite and "502.2" in satellite, satellite)
    check("оба id склеенной метки — в архиве",
          "inbox:501.1" in archive_text(repo) and "inbox:502.2" in archive_text(repo),
          archive_text(repo)[-300:])
    rc, out = judge(repo)
    check("склеенная метка снята → гейт прополки зелёный", rc == 0, out[-300:])


def orders_max(conf_text: str | None) -> str:
    conf = STAND / f"harness-{abs(hash(conf_text))}.conf"
    conf.write_text(conf_text or "", encoding="utf-8")
    code = ("import importlib.util as u, sys\n"
            "def load(name, path):\n"
            "    s = u.spec_from_file_location(name, path); m = u.module_from_spec(s)\n"
            "    s.loader.exec_module(m); return m\n"
            f"h = load('h', {str(ROOT / 'scripts/check-context-hygiene.py')!r})\n"
            f"w = load('w', {str(ROOT / 'scripts/weed-the-orders.py')!r})\n"
            "print(h.ORDERS_MAX, w.ПОТОЛОК)\n")
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=60,
                          env=dict(os.environ, HARNESS_CONF=str(conf)))
    return (done.stdout + done.stderr).strip()


def case_orders_max_key() -> None:
    got = orders_max('ORDERS_MAX="4321"\n')
    check("ORDERS_MAX из ключа harness.conf — у гигиены и прополки", got == "4321 4321", got)
    got = orders_max("")
    check("без ключа ORDERS_MAX — умолчание 3900", got == "3900 3900", got)


def main() -> int:
    case_single_marker()
    case_glued_marker()
    case_orders_max_key()
    print(f"ИТОГ test_orders_markers: неудач {failures}")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
