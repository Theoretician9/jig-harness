#!/usr/bin/env python3
"""Доставка ключа выпуска на живую копию, сторона агента: сверить, попросить панель, сверить снова.

Спека: docs/specs/2026-12-24-release-key-delivery.md, §4.1 и §5.2. Зовёт update.py после каждой
постановки. Без файла ключа в выпуске не делает ничего. Строка паспорта — последней: пока её нет,
копия обновляется без ключа, а после неё берёт только подписанное.
"""
from __future__ import annotations

import hashlib
import os
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import config  # noqa: E402
import release_key_pin  # noqa: E402
import release_signature  # noqa: E402

PANEL_ATTEMPTS = 6
RETRY_PAUSE_SECONDS = 5   # панель только что перезапущена и поднимается секунды
PANEL_TIMEOUT_SECONDS = 120
NO_ROUTE, NO_ANSWER = 3, 4   # коды client.py --pin-release-key


def target() -> Path:
    return Path(config.путь_install_conf()).parent / "release-signers"


def pinned_finger() -> str | None:
    """Отпечаток ключа, который называет паспорт; None — не назван, не читается или не наш вид."""
    path = release_signature.signers_file()
    try:
        return release_key_pin.read_signer(path)[1] if path else None
    except release_key_pin.Refusal:
        return None


def is_unusable() -> bool:
    """Паспорт называет ключ, а прочесть его агент не может: копия заперта, но root это чинит."""
    try:
        path = release_signature.signers_file()
    except OSError:
        return False
    return path is not None and not os.access(path, os.R_OK)


def is_allowed(source: Path) -> bool:
    """Копия названа в списке хешем имени либо открыто всем. Списка нет — никому."""
    try:
        lines = source.with_name("release-signers-copies").read_text(encoding="utf-8").split("\n")
    except OSError:
        return False
    name = config.конфиг().get("PROJECT_NAME") or ""
    return "*" in lines or bool(name) and hashlib.sha256(name.encode()).hexdigest() in lines


def ask_panel(project: Path, step: str, finger: str) -> str:
    """Пусто — сделано, иначе слово для отчёта."""
    command = [sys.executable, str(project / "harness" / "panel" / "client.py"), "--pin-release-key", step, finger]
    for attempt in range(1, PANEL_ATTEMPTS + 1):
        try:
            done = subprocess.run(command, capture_output=True, text=True, timeout=PANEL_TIMEOUT_SECONDS,
                                  stdin=subprocess.DEVNULL)
        except (OSError, subprocess.SubprocessError) as trouble:
            return f"панель не отвечает: {trouble}"
        if done.returncode not in (NO_ROUTE, NO_ANSWER):
            break
        if attempt < PANEL_ATTEMPTS:
            time.sleep(RETRY_PAUSE_SECONDS)
    words = (done.stdout.strip() or done.stderr.strip())[-300:]
    return {0: "", NO_ROUTE: "панель на прежнем коде", NO_ANSWER: f"панель не отвечает: {words}"}.get(
        done.returncode, f"отказ: {words}")


def _release_tag(package: Path, commit: str) -> str:
    done = subprocess.run(["git", "-C", str(package), "show", f"{commit}:VERSION"], capture_output=True, text=True,
                          timeout=release_signature.GIT_TIMEOUT)
    return f"v{done.stdout.strip()}"


def deliver(project: Path, package: Path, commit: str) -> str | None:
    """Слово для отчёта установки; None — ключа в выпуске нет, делать нечего."""
    source = project / "harness" / "config" / "release-signers"
    if not source.exists():
        return None
    try:
        finger = release_key_pin.read_signer(source)[1]
        named = release_signature.signers_file()
    except (release_key_pin.Refusal, OSError) as trouble:
        return f"отказ: {trouble}"
    done = f"закреплён {finger}"
    if named == target() and pinned_finger() == finger:
        return done
    if named is None and not is_allowed(source):
        return "придержан: копии нет в списке выпуска"
    tag = _release_tag(package, commit)
    for step, signers, trouble in (("key", source, "ключ не сошёлся с выпуском"),
                                   ("passport", target(), "отказ: записанный ключ не принят, паспорт не тронут")):
        verdict = release_signature.verify_release(package, tag, commit, signers)
        if not verdict["accepted"]:
            return f"{trouble}: {verdict['reason']}"
        said = ask_panel(project, step, finger)
        if said:
            return said
    return done if release_signature.signers_file() == target() else "отказ: паспорт ключа не называет"
