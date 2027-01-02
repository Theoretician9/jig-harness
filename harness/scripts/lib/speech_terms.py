"""Правка текста GigaAM: искажённые термины по словарю — только целым словом.

Числа не правятся: «1,8» модель пишет «1 и 8», но так же звучат «пункты 1 и 8», а испорченное число хуже
ошибки. DOUBTFUL находит такие места, чтобы смена сверила их со звуком.
"""
import re
from pathlib import Path

PACKAGE_TERMS = Path(__file__).resolve().parents[2] / "harness" / "config" / "voice-terms.txt"

DOUBTFUL = re.compile(r"\d и \d")


def parse(text: str) -> dict[str, str]:
    """Строки «правильно = искажение, искажение» → {искажение: правильно}."""
    terms = {}
    for line in text.splitlines():
        right, mark, wrong = line.split("#")[0].partition("=")
        if mark and right.strip():
            terms.update({" ".join(word.lower().split()): right.strip() for word in wrong.split(",") if word.strip()})
    return terms


def load(local: str) -> tuple[dict[str, str], list[str]]:
    """Словарь пакета, поверх — словарь копии (файл ключа VOICE_TERMS_LOCAL), и что из них не прочиталось:
    без словаря расшифровка хуже, но она есть."""
    terms, troubles = {}, []
    for path in (PACKAGE_TERMS, *([Path(local)] if local else [])):
        try:
            terms.update(parse(path.read_text(encoding="utf-8")))
        except FileNotFoundError:
            continue
        except (OSError, UnicodeDecodeError) as error:
            troubles.append(f"словарь {path} не прочитан: {type(error).__name__}")
    return terms, troubles


def fix(text: str, terms: dict[str, str]) -> str:
    """Искажения из словаря — только целым словом. Заглавная в начале слова сохраняется, но не у имён латиницей."""
    if not terms:
        return text

    def right(match: re.Match) -> str:
        said = match[0]
        term = terms[" ".join(said.lower().split())]
        return term[0].upper() + term[1:] if said[0].isupper() and not term[0].isascii() else term

    words = (re.escape(word).replace(r"\ ", r"\s+") for word in sorted(terms, key=len, reverse=True))
    return re.sub(rf"(?<![\w-])(?:{'|'.join(words)})(?![\w-])", right, text, flags=re.IGNORECASE)
