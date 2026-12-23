#!/usr/bin/env python3
"""Согласия Claude Code, без которых первая смена стоит на окне с ответом «No, exit».

Зовут установщики от имени агента, до первого запуска смены:

    claude_consent.py --дом <домашний каталог> --проект <PROJECT_DIR> [--знаком]

Пишет (ключи сверены с Claude Code 2.1.354):
  ~/.claude.json           projects[<PROJECT_DIR>].hasTrustDialogAccepted — «Trust this folder?»,
                           только для своего каталога проекта;
  ~/.claude/settings.json  skipDangerousModePermissionPrompt — «Bypass Permissions»;
  с --знаком ещё hasCompletedOnboarding и theme в ~/.claude.json: смена на готовом ключе
  входа не проходит, и окно выбора темы остановило бы её. Без готового ключа их не ставим:
  вместе с темой пропал бы экран входа.
Остальное в файлах не трогает; что уже стоит — не переписывает. Битый файл — отказ.
Коды: 0 — согласия стоят, 1 — файл не прочитан или не записан.
"""
import argparse
import json
import os
import sys
from pathlib import Path


def load(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    if not isinstance(data, dict):
        raise ValueError(f"{path.name}: не объект JSON")
    return data


def save(path: Path, data: dict) -> None:
    """Рядом и rename; права прежнего файла, у нового — 600: в ~/.claude.json данные аккаунта."""
    target = Path(os.path.realpath(path))
    mode = target.stat().st_mode & 0o777 if target.exists() else 0o600
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(f"{target.name}.tmp{os.getpid()}")
    with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode), "w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False, indent=2)
    os.replace(tmp, target)


def set_consents(home: Path, project: str, onboarded: bool) -> None:
    state_path, settings_path = home / ".claude.json", home / ".claude" / "settings.json"
    state, settings = load(state_path), load(settings_path)
    before = json.dumps([state, settings], sort_keys=True)
    state.setdefault("projects", {}).setdefault(project, {})["hasTrustDialogAccepted"] = True
    if onboarded:
        state["hasCompletedOnboarding"] = True
        state.setdefault("theme", "dark")
    settings["skipDangerousModePermissionPrompt"] = True
    if json.dumps([state, settings], sort_keys=True) == before:
        return
    save(state_path, state)
    save(settings_path, settings)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--дом", dest="home", required=True)
    parser.add_argument("--проект", dest="project", required=True)
    parser.add_argument("--знаком", dest="onboarded", action="store_true")
    args = parser.parse_args()
    project = os.path.realpath(args.project)
    # Доверие корню или домашнему каталогу накрыло бы всё, что в них лежит.
    if project in ("/", os.path.realpath(args.home)):
        print(f"ОТКАЗ: {project} — не каталог проекта", file=sys.stderr)
        return 1
    try:
        set_consents(Path(args.home), project, args.onboarded)
    except (OSError, ValueError, AttributeError) as err:
        print(f"ОТКАЗ: согласия Claude Code не записаны: {err}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
