"""outgoing_secrets.py — можно ли словам команды, среде и тексту сценария уехать на второй сервер (И-3).

Снимок дерева судит check-secrets.sh; то, что едет мимо снимка, судит он же, и вдобавок путь каталога
секретов: имя файла в нём само бывает ключом. Находка называется видом, без значения.
Зовут судья переноса remote_probe.py и клиент remote-run.py.
"""
from __future__ import annotations

import os
import re
import subprocess
import tempfile
from pathlib import Path

CHECKER = Path(__file__).resolve().parent.parent / "check-secrets.sh"
SECRETS_FOLDER = re.compile(r"[/~]\.?secrets(?![\w.-])|SECRETS_DIR")


def finding(words: list[str], secrets_dir: str) -> str:
    """Что нашлось в уезжающих словах; пусто — чисто."""
    text = "\n".join(words) + "\n"
    if SECRETS_FOLDER.search(text) or any(place in text for place in {secrets_dir, os.path.realpath(secrets_dir)}):
        return "путь каталога секретов"
    with tempfile.TemporaryDirectory(prefix="harness-outgoing-") as tmp:
        (Path(tmp) / "слова").write_text(text, encoding="utf-8", errors="surrogateescape")
        env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        # Репозиторием, а не каталогом: только так check-secrets.sh сверяет и точные значения живых секретов.
        clean = all(subprocess.run(argv, capture_output=True, env=env).returncode == 0
                    for argv in (["git", "init", "-q", tmp], ["git", "-C", tmp, "add", "-f", "слова"], ["bash", str(CHECKER), tmp]))
    return "" if clean else "текст, похожий на секрет"
