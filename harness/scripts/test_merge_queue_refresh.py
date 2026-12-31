#!/usr/bin/env python3
"""Проба: слиятель судит пачку по ключам runner из harness.conf на МОМЕНТ пачки, не на момент старта.

Откуда взято. 12.12.2026: ключи RUNNER_KINDS/RUNNER_SHADOW переключены, а слиятель (процесс подачи,
живёт часами) читал harness.conf один раз и сливал пачки чужих заявок со старыми ключами: за 25 минут
на runner не ушло ничего.

Случай: Context создан с ключами A (всё локально), файл настроек переписан на B (ворота на runner,
затем тень), run_gates берёт пачку — start_shadow (первое решение пачки) видит ключи B и speculative
пересчитан по новому адресу.

Стенд — свой временный каталог (install.conf и harness.conf — двери HARNESS_INSTALL_CONF и
HARNESS_CONF). run_gates обрывается на start_shadow: runner не зовётся, дерево не создаётся.
Дверь мутаций: MERGE_QUEUE_PY.
Прогон: python3 scripts/test_merge_queue_refresh.py   Код: 0 — все прошли.
"""
import importlib.util
import os
import shutil
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE / "lib"))
from selftest_cases import Cases  # noqa: E402

QUEUE = Path(os.environ.get("MERGE_QUEUE_PY") or HERE / "merge-queue.py")

stand = Path(tempfile.mkdtemp(prefix="harness-run-mq-refresh-"))
project = stand / "project"
(project / "harness/config").mkdir(parents=True)
(stand / "log").mkdir()  # в пакетном слоте пачка берёт здесь замок очереди к серверу
(project / "harness/config/release-train.yaml").write_text("{}\n", encoding="utf-8")
conf = stand / "harness.conf"
(stand / "install.conf").write_text(f'PROJECT_DIR="{project}"\nLOG_DIR="{stand}/log"\n', encoding="utf-8")
os.environ.update(HARNESS_INSTALL_CONF=str(stand / "install.conf"), HARNESS_CONF=str(conf))
for key in ("REMOTE_RUNNER", "RUNNER_KINDS", "RUNNER_SHADOW", "MQ_SPECULATIVE"):
    os.environ.pop(key, None)

spec = importlib.util.spec_from_file_location("merge_queue_under_probe", QUEUE)
queue = importlib.util.module_from_spec(spec)
spec.loader.exec_module(queue)


class Reached(Exception):
    pass


seen = {}


def stop_at_shadow(ctx, *_):
    seen.update(address=ctx.runner_address, kinds=list(ctx.runner_kinds), shadow=list(ctx.runner_shadow),
                speculative=ctx.speculative)
    raise Reached


def batch_keys(text: str) -> dict:
    """Ключи, которые видит решение пачки после правки файла настроек."""
    seen.clear()
    conf.write_text(text, encoding="utf-8")
    queue.start_shadow = stop_at_shadow
    queue.beat = lambda *_: None
    queue.checked_tree = lambda *_: ""
    queue.package_view = lambda *_: ""
    queue.rev = lambda *_: ""
    queue.gate_env = lambda *_: {}
    queue.git = lambda *a, **k: type("P", (), {"returncode": 0, "stderr": ""})()
    try:
        queue.run_gates(ctx, "b", "t", queue.Report("probe"))
    except Reached:
        pass
    return dict(seen)


conf.write_text('MQ_SPECULATIVE="1"\n', encoding="utf-8")
ctx = queue.Context()  # слиятель начал жить с ключами A
c = Cases()
c.check("старт: runner не задан", ("", [], []), (ctx.runner_address, ctx.runner_kinds, ctx.runner_shadow))
c.check("старт: спекуляция включена", True, ctx.speculative)
got = batch_keys('MQ_SPECULATIVE="1"\nREMOTE_RUNNER="r@host"\nRUNNER_KINDS="ворота мутации"\nRUNNER_SHADOW=""\n')
c.check("пачка после правки на B: ворота на runner", ("r@host", ["ворота", "мутации"], [], False),
        (got.get("address"), got.get("kinds"), got.get("shadow"), got.get("speculative")))
got = batch_keys('REMOTE_RUNNER="r@host"\nRUNNER_KINDS=""\nRUNNER_SHADOW="ворота"\n')
c.check("следующая пачка после правки на C: тень", ("r@host", [], ["ворота"]),
        (got.get("address"), got.get("kinds"), got.get("shadow")))
got = batch_keys('RUNNER_KINDS=""\n')
c.check("правка обратно на A: всё локально", ("", [], []),
        (got.get("address"), got.get("kinds"), got.get("shadow")))

shutil.rmtree(stand, ignore_errors=True)
print(f"{'ВСЁ ЗЕЛЁНОЕ' if c.ok else 'ЕСТЬ КРАСНЫЕ'}: путей {c.paths}, провалов {c.failures}")
sys.exit(0 if c.ok else 1)
