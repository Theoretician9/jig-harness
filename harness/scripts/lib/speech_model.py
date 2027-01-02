"""Файлы модели GigaAM: готова ли она и откуда её взять.

Опись — harness/config/voice-model.json: имена и sha256 файлов и из чего они собраны. Источник —
ключ VOICE_MODEL_URL: адрес или путь каталога с этими файлами; пусто — только то, что уже лежит на машине.
"""
import hashlib
import json
import os
import shutil
import time
import urllib.request
from pathlib import Path

MANIFEST = Path(os.environ.get("VOICE_MODEL_MANIFEST")
                or Path(__file__).resolve().parents[2] / "harness" / "config" / "voice-model.json")
# На диске теснее этого модель не ставится: голосовые остаются на whisper.
MIN_FREE_GB = 5
SILENCE_SEC, FETCH_SEC = 60, 1800
BLOCK = 1 << 20


def manifest() -> dict:
    return json.loads(MANIFEST.read_text(encoding="utf-8"))


def folder(voice_dir: str) -> Path:
    return Path(voice_dir) / "models" / manifest()["имя"]


def digest(path: Path) -> str:
    with open(path, "rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def broken_files(voice_dir: str) -> dict[str, str]:
    """{имя файла: что с ним не так}; пусто — модель целая."""
    place, bad = folder(voice_dir), {}
    for name, want in manifest()["файлы"].items():
        path = place / name
        if not path.is_file():
            bad[name] = "нет файла"
        elif digest(path) != want:
            bad[name] = "sha256 не сошёлся"
    return bad


def disk_problem(voice_dir: str) -> str:
    """Теснота диска словами; пусто — места хватает. VOICE_FREE_GB — дверь пробы."""
    place = Path(voice_dir)
    while not place.exists():
        place = place.parent
    free = float(os.environ.get("VOICE_FREE_GB") or shutil.disk_usage(place).free / 1e9)
    return f"свободно {free:.1f} ГБ, для модели нужно {MIN_FREE_GB}" if free < MIN_FREE_GB else ""


def problem(voice_dir: str) -> str:
    """Почему модель не готова; пусто — готова."""
    bad = broken_files(voice_dir)
    if not bad:
        return ""
    return "; ".join([*(f"{name}: {why}" for name, why in bad.items()), *filter(None, [disk_problem(voice_dir)])])


def download(source: str, target: Path, want: str, deadline: float) -> None:
    """Файл встаёт на место только со сверенной суммой."""
    part = target.with_name(f"{target.name}.part")
    try:
        with urllib.request.urlopen(source, timeout=SILENCE_SEC) as answer, open(part, "wb") as out:
            while block := answer.read(BLOCK):
                out.write(block)
                if time.monotonic() > deadline:
                    raise TimeoutError(f"не скачалось за {FETCH_SEC} с")
        if digest(part) != want:
            raise ValueError("sha256 скачанного не сошёлся")
        part.replace(target)
    finally:
        part.unlink(missing_ok=True)


def fetch(voice_dir: str, url: str) -> str:
    """Докачать недостающее из VOICE_MODEL_URL; пусто — модель готова, иначе причина отказа."""
    bad = broken_files(voice_dir)
    if not bad:
        return ""
    if tight := disk_problem(voice_dir):
        return tight
    if not url:
        return f"{problem(voice_dir)}; источник VOICE_MODEL_URL пуст"
    base = url if "://" in url else Path(url).resolve().as_uri()
    place, deadline = folder(voice_dir), time.monotonic() + FETCH_SEC
    place.mkdir(parents=True, exist_ok=True)
    for name in bad:
        try:
            download(f"{base.rstrip('/')}/{name}", place / name, manifest()["файлы"][name], deadline)
        except (OSError, ValueError) as error:
            return f"{name}: {error}"
    return ""
