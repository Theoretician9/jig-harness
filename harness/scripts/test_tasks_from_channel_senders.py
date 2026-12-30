#!/usr/bin/env python3
"""Проба обязательного исхода письма (ключ CHANNEL_SENDERS_NEED_OUTCOME) — написана ДО кода.

Что охраняется. Гейт задач из канала (scripts/tasks-from-channel.py) обходит письма сети и слова
собеседника группы: это не поручения владельца. Копия, которой письмом приходит заказ, теряла его
молча. Отправитель из ключа — исключение: его письмо или сообщение висит без исхода, а исход тот
же, что у слов владельца, — `inbox:<id>` в карте или строка спутника.

Гейт исполняется целиком (main) на своём корне: своя карта, очередь, паспорт и harness.conf.
Дверь мутаций: TASKS_FROM_CHANNEL_PY.

    python3 scripts/test_tasks_from_channel_senders.py   # 0 — падений 0, 1 — красная
"""
from __future__ import annotations

import contextlib
import io
import os
import sys
import tempfile
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE / "lib"))
from selftest_cases import Cases  # noqa: E402
from test_tasks_from_channel_speaker import load_gate  # noqa: E402

cases = Cases()
check = cases.check
# Слов работы в тексте нет: держать письмо может только отправитель.
LETTERS = {
    "11.0": "письмо от HarnessQ\nРолик 12, формат прежний.\n",
    "12.0": "письмо от HarnessZ\nРолик 12, формат прежний.\n",
    "13.0": "от: Партнёр Иван 444000\nРолик 12, формат прежний.\n",
    "14.0": "от: Сосед 555000\nРолик 12, формат прежний.\n",
    "15.0": "Привет HarnessQ\nписьмо от HarnessQ\n",
    "16.0": "НЕ ПРОВЕРЕНО: паспорт без TG_OWNER_ID, from.id=444000\nРолик 12.\n",
}


def run_gate(gate, root: Path, senders: str | None, *args: str) -> tuple:
    """(код, [id без исхода]) гейта на корне root; senders None — ключа в harness.conf нет."""
    conf = root / "harness.conf"
    conf.write_text("" if senders is None else f'CHANNEL_SENDERS_NEED_OUTCOME="{senders}"\n', encoding="utf-8")
    (root / "log" / "задачи-из-канала.cursor").write_text("0", encoding="utf-8")
    env = {k: v for k, v in os.environ.items() if k not in ("LOG_DIR", "CHANNEL_SENDERS_NEED_OUTCOME")}
    env.update(HARNESS_CONF=str(conf), HARNESS_INSTALL_CONF=str(root / "install.conf"))
    out = io.StringIO()
    with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(sys, "argv", ["гейт", *args]), \
            contextlib.redirect_stdout(out):
        code = gate.main()
    first = [line.split()[0] for line in out.getvalue().splitlines() if line.strip()]
    return code, [mid for mid in LETTERS if mid in first]


def make_root(gate, root: Path) -> None:
    done = root / "log" / "inbox" / "обработано"
    done.mkdir(parents=True)
    (root / "scripts").mkdir()
    for number, (mid, text) in enumerate(LETTERS.items(), 1):
        path = done / f"{mid}.txt"
        path.write_text(text, encoding="utf-8")
        os.utime(path, (1000 * number, 1000 * number))
    (root / "dev-map.yaml").write_text("lines: []\n", encoding="utf-8")
    (root / "install.conf").write_text(f'LOG_DIR="{root / "log"}"\n', encoding="utf-8")
    gate.__file__ = str(root / "scripts" / "tasks-from-channel.py")   # корень гейта — от его файла


def main() -> int:
    gate = load_gate()
    with tempfile.TemporaryDirectory(prefix="proba-senders-") as tmp:
        root = Path(tmp)
        make_root(gate, root)
        check("И1 ключа нет — прежнее поведение, код 0", (0, []), run_gate(gate, root, None))
        check("И2 ключ пуст — прежнее поведение, код 0", (0, []), run_gate(gate, root, ""))
        # И3 — краснеет, пока письмо названной копии проходит молча или висят письма всех
        check("И3 письмо названной копии висит, остальные нет", (1, ["11.0"]), run_gate(gate, root, "HarnessQ"))
        # И4 — краснеет, если собеседник группы (номер в подписи «от:») не считается отправителем
        check("И4 названы копия и номер собеседника — висят оба", (1, ["11.0", "13.0"]),
              run_gate(gate, root, "HarnessQ 444000"))
        check("И5 часть имени — не отправитель", (0, []), run_gate(gate, root, "Harness 444 Иван"))
        # И6 — краснеет, если разбор архива таких писем не показывает
        check("И6 --архив называет то же письмо, код 0", (0, ["11.0"]),
              run_gate(gate, root, "HarnessQ", "--архив"))
        run_gate(gate, root, "HarnessQ", "--не-задача", "11.0")
        check("И7 строка спутника — исход, код 0", (0, []), run_gate(gate, root, "HarnessQ"))
        (root / "dev-map.yaml").write_text("lines:\n  - tasks:\n      - источник: inbox:13.0\n", encoding="utf-8")
        check("И8 карточка с inbox:<id> — исход, код 0", (0, []), run_gate(gate, root, "HarnessQ 444000"))
    if cases.ok:
        print(f"падений 0 из {cases.paths} путей")
        return 0
    print(f"ПРОБА КРАСНАЯ: падений {cases.failures} из {cases.paths} путей")
    return 1


if __name__ == "__main__":
    sys.exit(main())
