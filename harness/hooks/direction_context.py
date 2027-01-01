#!/usr/bin/env python3
"""Хук SubagentStart: каждому помощнику — слово «Эффективно», направление и стратегия.

Карточки помощников едут в пакет, поэтому документы копии (маяк и стратегия,
<память>/DIRECTION.md и STRATEGY.md) в них не кладутся; их несёт этот хук
классом «подагент» из harness/config/launch-policy.yaml — тем же сборщиком
scripts/self-prompt.py, что собирает промпт смены, демона и прибора. Matcher
пустой: встроенные помощники получают то же.

Сбой сборки — пустой вывод и код 0: помощник стартует без документов, а не встаёт.
Двери: SELF_PROMPT_PY, SELF_ETALON_DIR, SELF_TREE_DIR, LAUNCH_POLICY.
"""
import importlib.util
import json
import os
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "lib"))
from roots import project_root  # noqa: E402

CLASS = "подагент"


def assembler():
    path = Path(os.environ.get("SELF_PROMPT_PY") or HERE.parent / "self-prompt.py")
    spec = importlib.util.spec_from_file_location("self_prompt", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def context_text() -> str:
    builder = assembler()
    tree = Path(os.environ.get("SELF_TREE_DIR") or project_root(HERE.parent.parent))
    policy = builder.load_policy(Path(os.environ.get("LAUNCH_POLICY")
                                      or tree / "harness" / "config" / "launch-policy.yaml"))
    etalon = Path(os.environ.get("SELF_ETALON_DIR") or builder.DEFAULT_ETALON)
    text, _ = builder.build(CLASS, policy, etalon, tree)
    return text.partition("\n")[2]   # без метки сборки: метку судят только карточки


def main() -> int:
    try:
        text = context_text()
    except Exception:  # noqa: BLE001 - хук не должен ронять запуск помощника
        return 0
    print(json.dumps({"hookSpecificOutput": {"hookEventName": "SubagentStart",
                                             "additionalContext": text}}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    if sys.argv[1:2] == ["--help"]:
        print(__doc__)
        sys.exit(0)
    sys.exit(main())
