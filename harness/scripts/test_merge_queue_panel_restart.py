#!/usr/bin/env python3
"""Проба: очередь слияния перезапускает панель, когда влитая ветка задела harness/panel/.

Откуда взято. 03.12.2026: harness-panel.service жил на коде 27.11 шесть суток.
Гейт «внешние вызовы» ловил «работает на старом коде», но ничто не лечило:
слияние меняет файлы панели в основном дереве, а процесс службы держит
прежний код, пока его не перезапустят. Носитель прав уже есть — правило
`systemctl restart harness-panel.service` в sudoers агента (50-agent).

Случаи: ветка задела harness/panel/ или scripts/lib/ (панель её импортирует) — ровно один вызов `restart
harness-panel.service`; не задела — ни одного; отказ systemctl — слияние не
падает, отказ назван в «оставлено» отчёта ветки; deliver_merged зовёт
перезапуск (иначе функция есть, а пути к ней нет).

Стенд — свой временный каталог: подставной systemctl (дверь HARNESS_SYSTEMCTL)
пишет свои доводы в файл и отвечает заданным кодом. Настоящий sudo не зовётся.
Дверь мутаций: MERGE_QUEUE_PY — merge-queue.py под пробой.
Прогон: python3 scripts/test_merge_queue_panel_restart.py   Код: 0 — все прошли.
"""
import importlib.util
import inspect
import os
import shutil
import sys
import tempfile
import types
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE / "lib"))
from selftest_cases import Cases  # noqa: E402

QUEUE = Path(os.environ.get("MERGE_QUEUE_PY") or HERE / "merge-queue.py")

stand = Path(tempfile.mkdtemp(prefix="harness-run-mq-panel-"))
calls = stand / "systemctl.log"
fake = stand / "systemctl"
fake.write_text('#!/usr/bin/env bash\nprintf \'%s\\n\' "$*" >> "$STAND_CALLS"\n'
                'if [ "$STAND_CODE" != 0 ]; then echo "отказ стенда" >&2; fi\nexit "$STAND_CODE"\n',
                encoding="utf-8")
fake.chmod(0o755)
os.environ.update(HARNESS_SYSTEMCTL=str(fake), STAND_CALLS=str(calls))

spec = importlib.util.spec_from_file_location("merge_queue_under_probe", QUEUE)
queue = importlib.util.module_from_spec(spec)
spec.loader.exec_module(queue)


def run(changes: list, code: int = 0) -> tuple[list, list]:
    """(вызовы systemctl, «оставлено» отчёта) после перезапуска для ветки с этими правками."""
    calls.unlink(missing_ok=True)
    os.environ["STAND_CODE"] = str(code)
    entry = types.SimpleNamespace(changes=changes, report=types.SimpleNamespace(fields={"оставлено": []}))
    restart = getattr(queue, "restart_panel_if_touched", None)
    if restart is None:
        return ["нет restart_panel_if_touched"], []
    restart(entry)
    made = calls.read_text(encoding="utf-8").splitlines() if calls.exists() else []
    return made, entry.report.fields["оставлено"]


c = Cases()
made, left = run([("M", "harness/panel/server.py"), ("A", "scripts/x.py")])
c.check("ветка задела harness/panel/ — один restart службы панели", ["restart harness-panel.service"], made)
c.check("удачный перезапуск ничего не оставляет", [], left)
made, left = run([("M", "scripts/update.py"), ("M", "harness/config/harness.conf")])
c.check("ветка панели не задела — systemctl не зовётся", [], made)
made, left = run([("D", "harness/panel/old.py")])
c.check("удалённый файл панели — тоже перезапуск", ["restart harness-panel.service"], made)
# Панель импортирует scripts/lib (config, harness_modes, process_state…): правка библиотеки
# без перезапуска тоже оставила бы в памяти службы прежний код.
made, left = run([("M", "scripts/lib/harness_modes.py")])
c.check("ветка задела scripts/lib/ — тоже перезапуск", ["restart harness-panel.service"], made)
made, left = run([("M", "scripts/library.py"), ("M", "harness/lib-notes.md")])
c.check("похожий, но не тот путь — systemctl не зовётся", [], made)
made, left = run([("M", "harness/panel/client.py")], code=1)
c.check("отказ systemctl — вызов был", ["restart harness-panel.service"], made)
c.check("отказ systemctl назван в «оставлено»", True,
        len(left) == 1 and "harness-panel.service" in left[0] and "отказ стенда" in left[0])
deliver = inspect.getsource(queue.deliver_merged)
c.check("deliver_merged зовёт перезапуск панели", True, "restart_panel_if_touched(entry)" in deliver)

shutil.rmtree(stand, ignore_errors=True)
print(f"{'ВСЁ ЗЕЛЁНОЕ' if c.ok else 'ЕСТЬ КРАСНЫЕ'}: путей {c.paths}, провалов {c.failures}")
sys.exit(0 if c.ok else 1)
