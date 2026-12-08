#!/usr/bin/env python3
"""Проба: каждый путь запуска модели получает слово «Эффективно», направление и стратегию.

Слово владельца 05.12: «Эффективно» — в контекст каждой запускаемой модели; 06.12:
в контекст — направление (маяк) и стратегия отдельным документом. Путей запуска два:
  - носитель scripts/claude-run.sh (смена, демоны, приборы) — системный промпт
    класса из launch-policy.yaml; классы берутся РАЗБОРОМ мест вызова носителя;
  - помощник (Agent) — карточка .claude/agents/<тип>.md плюс хук SubagentStart
    scripts/hooks/direction_context.py. Карточки едут в пакет, поэтому документы
    копии в них не кладутся: их несёт хук, всем типам помощников.
Документов нет (новая копия) — слово всё равно первое, на месте документа строка
«… не задано/не задана».

Двери: SELF_PROMPT_PY (сборщик), DIRECTION_HOOK (хук), LAUNCH_POLICY (политика),
PROJECT_SETTINGS (настройки Claude Code с регистрацией хука).

    python3 scripts/test_direction_every_launch.py
Код возврата: 0 — все случаи прошли, 1 — есть упавший.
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
ROOT = HERE.parent
sys.path.insert(0, str(HERE / "lib"))
from selftest_cases import Cases  # noqa: E402

COLLECTOR = Path(os.environ.get("SELF_PROMPT_PY") or HERE / "self-prompt.py")
HOOK = Path(os.environ.get("DIRECTION_HOOK") or HERE / "hooks" / "direction_context.py")
POLICY = Path(os.environ.get("LAUNCH_POLICY") or ROOT / "harness" / "config" / "launch-policy.yaml")
SETTINGS = Path(os.environ.get("PROJECT_SETTINGS") or ROOT / ".claude" / "settings.json")
WORD = "Эффективно."
BEACON, STEP = "МАЯК-ПРОБЫ", "ШАГ-ПРОБЫ"
MEMORY = "мем-проба"
# Тип, которого нет в карточках харнеса: хук обязан дойти и до встроенных помощников.
FOREIGN_TYPE = "general-purpose"
CARRIER_CALL = re.compile(r"claude-run\.sh.{0,200}?--класс\W{1,8}([а-яё_]+)", re.S)

cases = Cases()


def policy() -> dict:
    return yaml.safe_load(POLICY.read_text(encoding="utf-8")) or {}


def carrier_classes() -> set:
    """Классы, которыми код зовёт носитель: разбор scripts/ и harness/demons/, без проб."""
    found = set()
    for base in (ROOT / "scripts", ROOT / "harness" / "demons"):
        for path in base.rglob("*"):
            if path.suffix not in (".py", ".sh") or path.name.startswith("test_"):
                continue
            if path.name in ("claude-run.sh", "check-model-call.py"):
                continue  # сам носитель и образцы гейта — не места вызова
            found |= set(CARRIER_CALL.findall(path.read_text(encoding="utf-8", errors="replace")))
    return found


def make_stand(root: Path, with_docs: bool) -> dict:
    tree = root / "tree"
    shutil.copytree(ROOT / "harness" / "self", tree / "harness" / "self")
    if with_docs:
        (tree / MEMORY).mkdir(parents=True)
        (tree / MEMORY / "DIRECTION.md").write_text(f"# Направление\n\n{BEACON}\n", encoding="utf-8")
        (tree / MEMORY / "STRATEGY.md").write_text(f"# Стратегия\n\n{STEP}\n", encoding="utf-8")
    conf = root / "harness.conf"
    conf.write_text(f'MEMORY_DIR_NAME="{MEMORY}"\n', encoding="utf-8")
    env = {k: v for k, v in os.environ.items()
           if k not in ("SELF_ETALON_DIR", "SELF_TREE_DIR", "LAUNCH_POLICY", "HARNESS_CONF")}
    env.update(SELF_ETALON_DIR=str(root / "нет-эталона"), SELF_TREE_DIR=str(tree),
               LAUNCH_POLICY=str(POLICY), HARNESS_CONF=str(conf), SELF_PROMPT_PY=str(COLLECTOR))
    return env


def body_of_class(cls: str, root: Path, env: dict) -> str:
    out = root / "out" / f"{cls}.md"
    out.parent.mkdir(parents=True, exist_ok=True)
    done = subprocess.run([sys.executable, str(COLLECTOR), "--класс", cls, "--в", str(out)],
                          env=env, capture_output=True, text=True, timeout=60)
    if done.returncode not in (0, 3) or not out.exists():
        return f"<отказ {done.returncode}: {done.stderr.strip()[:200]}>"
    return out.read_text(encoding="utf-8").partition("\n")[2]


def hook_context(agent_type: str, env: dict) -> str:
    payload = json.dumps({"hook_event_name": "SubagentStart", "agent_type": agent_type})
    done = subprocess.run([sys.executable, str(HOOK)], input=payload, env=env,
                          capture_output=True, text=True, timeout=30)
    try:
        out = json.loads(done.stdout)["hookSpecificOutput"]
        assert out["hookEventName"] == "SubagentStart"
        return out["additionalContext"]
    except (ValueError, KeyError, TypeError, AssertionError):
        return f"<хук не дал JSON SubagentStart: код {done.returncode}, вывод {done.stdout[:120]!r}>"


def carries(text: str) -> tuple:
    """(слово первым, маяк есть, стратегия есть, маяк раньше стратегии)."""
    return (text.startswith(WORD), BEACON in text, STEP in text,
            0 <= text.find(BEACON) < text.find(STEP))


def check_carrier_paths(root: Path) -> None:
    print("── носитель claude-run.sh: каждый класс вызова ──")
    classes = carrier_classes()
    cases.check(f"места вызова носителя разобраны и не пусты: {sorted(classes)}", True, len(classes) > 0)
    env = make_stand(root, with_docs=True)
    for cls in sorted(classes):
        cases.check(f"класс {cls}: слово, маяк, стратегия, порядок", (True, True, True, True),
                    carries(body_of_class(cls, root, env)))


def check_helper_paths(root: Path) -> None:
    print("── помощники: карточка без документов копии, хук SubagentStart с ними ──")
    cards = policy().get("карточки") or {}
    cases.check("типы карточек разобраны и не пусты", True, len(cards) > 0)
    env = make_stand(root, with_docs=True)
    for agent_type in [*cards, FOREIGN_TYPE]:
        cases.check(f"хук для {agent_type}: слово, маяк, стратегия, порядок", (True, True, True, True),
                    carries(hook_context(agent_type, env)))
    for agent_type, spec in cards.items():
        card = body_of_class(spec["класс"], root, env)
        cases.check(f"карточка {agent_type}: документов копии нет (карточка едет в пакет)",
                    (False, False), (BEACON in card, STEP in card))


def check_missing_docs(root: Path) -> None:
    print("── новая копия без документов: слово первым, строка на месте документа ──")
    env = make_stand(root, with_docs=False)
    texts = {f"класс {c}": body_of_class(c, root, env) for c in sorted(carrier_classes())}
    texts[f"хук {FOREIGN_TYPE}"] = hook_context(FOREIGN_TYPE, env)
    for name, text in texts.items():
        cases.check(f"{name}: слово первым, «не задано» и «не задана»", (True, True, True),
                    (text.startswith(WORD), "Направление не задано" in text, "Стратегия не задана" in text))


def check_registration() -> None:
    print("── регистрация хука в настройках Claude Code ──")
    entries = (json.loads(SETTINGS.read_text(encoding="utf-8")).get("hooks") or {}).get("SubagentStart") or []
    matchers = [e.get("matcher", "") for e in entries
                if any(h.get("command", "").endswith("scripts/hooks/direction_context.py")
                       for h in e.get("hooks") or [])]
    cases.check("SubagentStart зовёт direction_context.py", True, len(matchers) > 0)
    types = [*(policy().get("карточки") or {}), FOREIGN_TYPE]
    for agent_type in types:
        hit = any(m in ("", "*") or re.fullmatch(m, agent_type) for m in matchers)
        cases.check(f"matcher покрывает тип {agent_type}", True, hit)


def main() -> int:
    root = Path(tempfile.mkdtemp(prefix="dsl-direction-"))
    try:
        check_carrier_paths(root / "carrier")
        check_helper_paths(root / "helper")
        check_missing_docs(root / "missing")
        check_registration()
    finally:
        shutil.rmtree(root, ignore_errors=True)
    print(f"итог test_direction_every_launch: случаев {cases.paths}, неудач {cases.failures}")
    return 0 if cases.ok else 1


if __name__ == "__main__":
    sys.exit(main())
