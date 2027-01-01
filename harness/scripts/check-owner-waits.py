#!/usr/bin/env python3
"""Гейт: ожидание владельца в текстах смены обязано нести основание.

Судит STATE.md и свежайший по имени docs/handover/SESSION-HANDOFF-*.md — то, что
читает следующая смена. Строка режется на фрагменты; фрагмент с признаком
ожидания обязан нести вид согласия или ссылку на слово владельца в СЕБЕ.
Перечни и текст отказа — данные harness/config/owner-waits.yaml.

Запуск: python3 scripts/check-owner-waits.py [--repo <корень>] [--config <yaml>]
Коды: 0 — чисто, 1 — есть строки без основания, 2 — судить нечего (нет STATE.md).
"""
import argparse
import pathlib
import re
import sys

import yaml

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent / "lib"))
from roots import project_root  # noqa: E402

SCRIPT_ROOT = project_root(pathlib.Path(__file__).resolve().parent.parent)
FRAGMENT_SPLIT = re.compile(r"[,;!?]|\.(?=\s)")


def compile_all(patterns: list[str]) -> list[re.Pattern]:
    return [re.compile(p, re.IGNORECASE) for p in patterns]


def load_rules(config: pathlib.Path) -> dict:
    data = yaml.safe_load(config.read_text(encoding="utf-8"))
    grounds = [p for patterns in data["виды"].values() for p in patterns] + data["ссылки"]
    return {"signs": compile_all(data["признаки"]), "grounds": compile_all(grounds),
            "refusal": data["отказ"]}


def line_is_red(line: str, rules: dict) -> bool:
    for fragment in FRAGMENT_SPLIT.split(line):
        waits = any(p.search(fragment) for p in rules["signs"])
        grounded = any(p.search(fragment) for p in rules["grounds"])
        if waits and not grounded:
            return True
    return False


def judged_files(repo: pathlib.Path) -> list[pathlib.Path]:
    handovers = sorted((repo / "docs" / "handover").glob("SESSION-HANDOFF-*.md"))
    return [repo / "STATE.md"] + handovers[-1:]


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--repo", default=str(SCRIPT_ROOT))
    parser.add_argument("--config", default=str(SCRIPT_ROOT / "harness" / "config" / "owner-waits.yaml"))
    args = parser.parse_args()
    repo = pathlib.Path(args.repo)
    if not (repo / "STATE.md").is_file():
        print(f"нет {repo / 'STATE.md'}: судить нечего")
        return 2
    rules = load_rules(pathlib.Path(args.config))
    red = 0
    for path in judged_files(repo):
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if line_is_red(line, rules):
                red += 1
                print(f"{path.name}: " + rules["refusal"].format(n=number))
    return 1 if red else 0


if __name__ == "__main__":
    sys.exit(main())
