"""Проверка входа Telegram web_app: подпись Ed25519 по схеме «для третьих лиц».

Токена бота у панели нет и не будет: Telegram подписывает initData своим
ключом, а панель знает только его открытую часть и номер бота (TG_BOT_ID,
TG_WEBAPP_PUBKEY в harness.conf). Подпись судит библиотека (RFC 8032), своей
арифметики здесь нет.
"""
import base64
import json
import urllib.parse

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey


def _signed_string(fields: dict, bot_id: str) -> bytes:
    """Строка, которую подписал Telegram: номер бота и поля по алфавиту."""
    строки = (f"{k}={v}" for k, v in sorted(fields.items()))
    return (f"{bot_id}:WebAppData\n" + "\n".join(строки)).encode()


def _signature(текст: str) -> bytes:
    """base64url без «=»: выравнивание дописываем сами."""
    return base64.urlsafe_b64decode(текст + "=" * (-len(текст) % 4))


def refusal(init_data: str, *, bot_id: str, pubkey_hex: str, owner_id: str,
            max_age_s: int, now: float) -> str:
    """Почему вход не принят; пустая строка — принят (подпись верна, свежо, владелец).

    Причина называет ключ конфига, а не значение: её видят владелец на странице
    карты и агент копии в журнале панели — иначе отказ на копии немой.
    """
    if not bot_id:
        return "панель не знает номер бота (TG_BOT_ID пуст)"
    if not pubkey_hex:
        return "панель не знает ключ Telegram (TG_WEBAPP_PUBKEY пуст)"
    if not owner_id.lstrip("-").isdigit():
        return "панель не знает владельца (TG_CHAT_ID не число)"
    try:
        fields = dict(urllib.parse.parse_qsl(init_data, keep_blank_values=True,
                                             strict_parsing=True))
        fields.pop("hash", None)  # подпись старой схемы по токену бота: не нужна и не мешает
        signature = _signature(fields.pop("signature"))
        user_id = json.loads(fields["user"])["id"]
        auth_date = int(fields["auth_date"])
        key = Ed25519PublicKey.from_public_bytes(bytes.fromhex(pubkey_hex))
    except (ValueError, KeyError, TypeError):
        return "данные Telegram не разобраны"
    try:
        key.verify(signature, _signed_string(fields, bot_id))
    except InvalidSignature:
        return "подпись Telegram не сходится (TG_BOT_ID не этого бота?)"
    if now - auth_date > max_age_s:
        return "данные Telegram устарели — нажмите кнопку заново"
    if user_id != int(owner_id):
        return "открыл не владелец (TG_CHAT_ID)"
    return ""


def verify(init_data: str, *, bot_id: str, pubkey_hex: str, owner_id: str,
           max_age_s: int, now: float) -> bool:
    """True, только если подпись верна, данные свежи и пользователь — владелец."""
    return not refusal(init_data, bot_id=bot_id, pubkey_hex=pubkey_hex, owner_id=owner_id,
                       max_age_s=max_age_s, now=now)
