#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Скачивание вложения владельца из очереди диспетчера.

Откуда взят: написан для стартового пакета (задача 11.08.2026 «доставка текста
и вложения канала»). Раньше вложений не было вовсе: диспетчер клал в очередь
JSON сообщения с file_id, а скачивать было нечем — владелец присылал снимок
экрана, агент видел координату и не видел картинки.

    download_attachment.py <файл-очереди.txt> [--принять-ключ]   → печатает локальный путь
    download_attachment.py --selftest           → пути разбора + больной случай

Что делает: берёт из JSON сообщения file_id, через getFile получает file_path,
качает файл в $LOG_DIR/inbox/файлы/ и печатает путь в stdout. Всё остальное —
в stderr, чтобы вызывающий брал путь как есть.

Файл с ключом аккаунта подписки во входящие не ложится: его прочла бы модель. Код 4, в
stdout — итог JSON (lib/account_key_intake.py). С --принять-ключ (диспетчер, право отправителя
проверено) ключ отложен в каталог секретов, без него — отброшен.

Токен НЕ передаётся в argv и не уходит в командную строку: читается из
$TG_TOKEN_FILE внутри процесса (в argv его видел бы любой в ps — К-7).

Больной случай, на котором прибор доказан: битый file_id. Telegram отвечает
ok:false с описанием — отказ должен назвать причину словами и вернуть rc≠0,
а не промолчать с пустым путём.
"""
from __future__ import annotations

import http.client
import json
import os
import re
import shutil
import signal
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "lib"))
import account_key_intake as account_key                   # noqa: E402
import config as конф                                     # noqa: E402

# Столько секунд тишины соединения терпим, прежде чем считать его мёртвым.
СЕКУНД_НА_ЗАПРОС = 20
# Паузы между попытками при сбое сети.
RETRY_PAUSES_S = (2, 4)
# Предел на всё вместе с повторами и медленной отдачей: фото и файлы качаются в цикле
# приёма, и дольше этого остальные сообщения владельца не ждут.
TOTAL_LIMIT_S = 60

# Порядок важен: у фотографии есть и .photo, и (иногда) .thumbnail — брать надо
# оригинал. Внутри .photo элементы идут по возрастанию размера, поэтому нужен
# ПОСЛЕДНИЙ: первый — это превью 90×90, на нём ничего не разобрать.
# Адрес Bot API переопределяем для стенда пробы.
АДРЕС_API = os.environ.get("TG_API_BASE", "https://api.telegram.org").rstrip("/")
ВИДЫ = ("photo", "document", "voice", "audio", "video", "video_note", "animation", "sticker")


class NetworkFailure(RuntimeError):
    """Ответа не было или он оборвался: та же просьба через секунды может пройти."""


class AccountKeyFound(Exception):
    """В файле ключ аккаунта: на диск не пишем. verdict — итог для диспетчера."""

    def __init__(self, verdict: dict) -> None:
        super().__init__("ключ аккаунта")
        self.verdict = verdict


class DeadlineExceeded(RuntimeError):
    """Вышел TOTAL_LIMIT_S. Не NetworkFailure: времени на повтор уже нет."""


def найти_вложение(сообщение: dict) -> tuple[str, str]:
    """(file_id, вид) первого найденного вложения. Нет вложения — («», «»)."""
    for вид in ВИДЫ:
        поле = сообщение.get(вид)
        if not поле:
            continue
        # .photo — список размеров одного снимка, остальные виды — объект.
        объект = поле[-1] if isinstance(поле, list) else поле
        file_id = объект.get("file_id", "")
        if file_id:
            return file_id, вид
    return "", ""


def имя_файла(file_path: str, file_id: str, вид: str) -> str:
    """Имя на диске: расширение от Telegram, основа — от file_id.

    Имя из file_path целиком не берём: оно приходит от чужой стороны и вида
    «../../etc/passwd» разложило бы файл мимо каталога. Расширение — только
    буквы и цифры, всё остальное отбрасывается.
    """
    хвост = Path(file_path).suffix
    расширение = хвост if re.fullmatch(r"\.[A-Za-z0-9]{1,8}", хвост) else ""
    основа = re.sub(r"[^A-Za-z0-9_-]", "_", file_id)[:64] or "вложение"
    return f"{вид}-{основа}{расширение}"


def запрос(url: str) -> dict:
    """GET к Bot API. Ответ не-JSON или сеть — исключение с человеческим текстом."""
    try:
        try:
            ответ = urllib.request.urlopen(url, timeout=СЕКУНД_НА_ЗАПРОС)
        except urllib.error.HTTPError as e:
            # Telegram кладёт причину отказа в тело даже при 4xx — без него отказ
            # был бы «HTTP 400» без единого слова о том, что не так.
            if e.code >= 500:
                raise NetworkFailure(f"сеть: Bot API ответил HTTP {e.code}") from None
            ответ = e
        with ответ:
            тело = ответ.read()
    except urllib.error.URLError as e:
        raise NetworkFailure(f"сеть недоступна: {e.reason}") from None
    except (OSError, http.client.HTTPException) as e:
        # Срок чтения и обрыв приходят уже после соединения и URLError не бывают.
        raise NetworkFailure(f"сеть оборвала ответ Bot API: {e}") from None
    try:
        return json.loads(тело.decode("utf-8", "replace"))
    except json.JSONDecodeError:
        raise RuntimeError(f"Bot API ответил не JSON: {тело[:200]!r}") from None


def скачать(сообщение: dict, токен: str, каталог: Path, accept_key: bool = False) -> Path:
    """Скачать с повтором при сбое сети. Отказ Telegram не повторяется: ответ будет тем же.

    О повторе не печатаем: звонящие берут путь из stdout вместе со stderr.
    """
    def expire(*_):
        raise DeadlineExceeded(f"сеть медленная: скачивание не уложилось в {TOTAL_LIMIT_S:g} с")

    previous = signal.signal(signal.SIGALRM, expire)
    signal.setitimer(signal.ITIMER_REAL, TOTAL_LIMIT_S)
    try:
        for pause in RETRY_PAUSES_S:
            try:
                return download_once(сообщение, токен, каталог, accept_key)
            except NetworkFailure:
                time.sleep(pause)
        return download_once(сообщение, токен, каталог, accept_key)
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, previous)


def download_once(сообщение: dict, токен: str, каталог: Path, accept_key: bool = False) -> Path:
    file_id, вид = найти_вложение(сообщение)
    if not file_id:
        raise RuntimeError(
            "во входящем нет вложения: ни одного из полей " + ", ".join(ВИДЫ)
        )
    ответ = запрос(
        f"{АДРЕС_API}/bot{токен}/getFile?"
        + urllib.parse.urlencode({"file_id": file_id})
    )
    if not ответ.get("ok"):
        raise RuntimeError(
            "getFile отказал: {} (код {}); file_id={}".format(
                ответ.get("description", "причина не названа"),
                ответ.get("error_code", "?"),
                file_id[:32],
            )
        )
    file_path = ответ.get("result", {}).get("file_path", "")
    if not file_path:
        raise RuntimeError(f"getFile вернул ok, но без file_path: {ответ.get('result')}")

    каталог.mkdir(parents=True, exist_ok=True)
    куда = каталог / имя_файла(file_path, file_id, вид)
    # Недокачанное лежит под своим именем: файл с именем вложения всегда целый.
    часть = куда.with_name(куда.name + ".part")
    ссылка = f"{АДРЕС_API}/file/bot{токен}/{urllib.parse.quote(file_path)}"
    try:
        with urllib.request.urlopen(ссылка, timeout=СЕКУНД_НА_ЗАПРОС) as поток:
            обещано = поток.headers.get("Content-Length")
            # Начало судится в памяти: ключ аккаунта не должен побывать во входящих и недокачанным.
            head = поток.read(account_key.JUDGED_BYTES)
            if обещано and len(head) < min(int(обещано), account_key.JUDGED_BYTES):
                raise NetworkFailure(f"файл не скачался ({file_path}): пришло {len(head)} байт из {обещано}")
            verdict = account_key.judge_file(head, сообщение, accept_key)
            if verdict is not None:
                raise AccountKeyFound(verdict)
            with часть.open("wb") as ф:
                ф.write(head)
                shutil.copyfileobj(поток, ф)
    except urllib.error.HTTPError as e:
        # 5xx — сбой по дороге, как обрыв; 4xx — отказ, повтор даст тот же ответ.
        failure = NetworkFailure if e.code >= 500 else RuntimeError
        raise failure(f"файл не скачался ({file_path}): {e}") from None
    except (urllib.error.URLError, OSError, http.client.HTTPException) as e:
        raise NetworkFailure(f"файл не скачался ({file_path}): {e}") from None
    получено = часть.stat().st_size
    # Закрытое посреди файла соединение ошибки не даёт: недостачу видно только по размеру.
    if обещано and получено < int(обещано):
        raise NetworkFailure(f"файл не скачался ({file_path}): пришло {получено} байт из {обещано}")
    if получено == 0:
        raise RuntimeError(f"скачан пустой файл ({file_path}) — не сохраняю")
    часть.replace(куда)
    return куда


def настройки() -> tuple[str, Path]:
    conf = конф.конфиг()
    файл_токена = conf.get("TG_TOKEN_FILE", "")
    if not файл_токена:
        raise RuntimeError("в install.conf пуст TG_TOKEN_FILE — качать нечем")
    try:
        токен = Path(файл_токена).read_text(encoding="utf-8").strip()
    except OSError as e:
        raise RuntimeError(f"токен не прочитан ({файл_токена}): {e}") from None
    if not токен:
        raise RuntimeError(f"файл токена пуст: {файл_токена}")
    log_dir = conf["LOG_DIR"]
    return токен, Path(log_dir) / "inbox" / "файлы"


def _исход_при_сбое(сбой: Exception) -> str:
    """«сеть» — запрос ответил RuntimeError о сети; иначе имя того, что вылетело."""
    class Ответ:
        def __enter__(self):
            return self

        def __exit__(self, *_):
            return False

        def read(self):
            raise сбой

    настоящий = urllib.request.urlopen
    urllib.request.urlopen = lambda *_a, **_k: Ответ()
    try:
        запрос("http://проба.invalid/")
        return "отказа нет"
    except RuntimeError as e:
        return "сеть" if str(e).startswith("сеть") else f"RuntimeError: {e}"
    except Exception as e:
        return type(e).__name__
    finally:
        urllib.request.urlopen = настоящий


def _http_reply(body: bytes, cut: bool):
    """Настоящий разбор ответа HTTP из памяти; cut — соединение закрыто посреди тела."""
    import io
    raw = b"HTTP/1.1 200 OK\r\nContent-Length: %d\r\n\r\n" % len(body) + (body[:2] if cut else body)

    class Socket:
        def makefile(self, *_a, **_k):
            return io.BytesIO(raw)

    reply = http.client.HTTPResponse(Socket())
    reply.begin()
    return reply


def _download_with_failures(failures: list) -> str:
    """Скачать голосовое с подставным urlopen: каждый вызов забирает следующий сбой:
    исключение, «обрыв» посреди тела, функция перед ответом; None — ответ.
    «<исход>; запросов N; пауз M; чужой вывод да|нет»; паузы не ждём, а считаем."""
    import contextlib
    import io
    import tempfile
    requests, pauses, queue, output = [], [], list(failures), io.StringIO()

    def answer(url, **_):
        requests.append(url)
        failure = queue.pop(0) if queue else None
        if isinstance(failure, Exception):
            raise failure
        if callable(failure):
            failure()
        body = b"OggS" if "/file/bot" in url else \
            json.dumps({"ok": True, "result": {"file_path": "voice/1.oga"}}).encode()
        return _http_reply(body, cut=failure == "обрыв")

    real = urllib.request.urlopen, time.sleep
    urllib.request.urlopen, time.sleep = answer, pauses.append
    try:
        with tempfile.TemporaryDirectory(prefix="proba-download-") as yard, \
                contextlib.redirect_stdout(output), contextlib.redirect_stderr(output):
            try:
                outcome = скачать({"voice": {"file_id": "гол"}}, "токен-пробы", Path(yard)).read_bytes().decode()
            except Exception as e:
                outcome = str(e).split(":")[0].split(" (")[0] if isinstance(e, RuntimeError) else type(e).__name__
                if any(f.suffix == ".oga" for f in Path(yard).iterdir()):
                    outcome += ", а файл с именем вложения остался"
    finally:
        urllib.request.urlopen, time.sleep = real
    return f"{outcome}; запросов {len(requests)}; пауз {len(pauses)}; чужой вывод {'да' if output.getvalue() else 'нет'}"


def селфтест() -> int:
    ok = True

    def проба(имя: str, ждём, факт) -> None:
        nonlocal ok
        if факт == ждём:
            print(f"  ок    {имя}")
        else:
            print(f"  ПЛОХО {имя}: ждали {ждём!r}, получили {факт!r}")
            ok = False

    # Разбор входящего: у фотографии берётся ПОСЛЕДНИЙ размер — первый это
    # превью 90×90, на котором владельцу нечего показать.
    фото = {"photo": [{"file_id": "мелкий", "width": 90}, {"file_id": "крупный", "width": 1280}]}
    проба("фото: берём последний (самый крупный) размер", ("крупный", "photo"), найти_вложение(фото))
    проба("документ", ("док1", "document"), найти_вложение({"document": {"file_id": "док1"}}))
    проба("голосовое", ("гол1", "voice"), найти_вложение({"voice": {"file_id": "гол1"}}))
    проба("текстовое сообщение — вложения нет", ("", ""), найти_вложение({"text": "привет"}))
    проба("фото важнее превью-документа", ("крупный", "photo"),
          найти_вложение({"photo": [{"file_id": "крупный"}], "document": {"file_id": "док"}}))
    # Имя файла собирается нами: путь от чужой стороны не должен уводить запись
    # из каталога — иначе вложение владельца перезаписало бы системный файл.
    проба("имя файла: путь чужой стороны не уводит из каталога",
          "photo-AgACx.jpg", имя_файла("../../etc/photos/x.jpg", "AgACx", "photo"))
    проба("имя файла: расширения нет — обходимся без него",
          "voice-ABC", имя_файла("voice/file_1", "ABC", "voice"))
    # Срок чтения ответа вышел: это TimeoutError, а не URLError, — без перевода
    # в RuntimeError владельцу уходил сырой traceback (находка копии сети).
    проба("срок чтения ответа вышел — отказ словами, не traceback", "сеть",
          _исход_при_сбое(TimeoutError("The read operation timed out")))
    проба("соединение сброшено при чтении — отказ словами", "сеть",
          _исход_при_сбое(ConnectionResetError(104, "Connection reset by peer")))

    # Разовый сбой сети: владелец не должен слать голосовое заново (находка копии сети).
    # Вывод судится потому, что звонящие берут путь из stdout и stderr вместе.
    reset = ConnectionResetError(104, "Connection reset by peer")
    проба("сбой на getFile дважды — третья попытка скачала", "OggS; запросов 4; пауз 2; чужой вывод нет",
          _download_with_failures([TimeoutError("timed out"), reset]))
    проба("обрыв на самом файле — вторая попытка скачала", "OggS; запросов 4; пауз 1; чужой вывод нет",
          _download_with_failures([None, reset]))
    проба("сеть мертва — три попытки и отказ словами",
          "сеть оборвала ответ Bot API; запросов 3; пауз 2; чужой вывод нет", _download_with_failures([reset] * 9))
    проба("БОЛЬНОЙ: соединение закрыто посреди файла — повтор, а не удача", "OggS; запросов 4; пауз 1; чужой вывод нет",
          _download_with_failures([None, "обрыв"]))
    проба("файл оборван трижды — отказ словами, недокачанное не выдано за вложение",
          "файл не скачался; запросов 6; пауз 2; чужой вывод нет", _download_with_failures([None, "обрыв"] * 3))
    проба("БОЛЬНОЙ: ответ getFile оборван посреди тела — повтор, а не traceback",
          "OggS; запросов 3; пауз 1; чужой вывод нет", _download_with_failures(["обрыв"]))
    global TOTAL_LIMIT_S
    limit, TOTAL_LIMIT_S, nap = TOTAL_LIMIT_S, 0.2, time.sleep
    проба("БОЛЬНОЙ: медленная отдача — предел на всё скачивание, без повтора",
          "сеть медленная; запросов 2; пауз 0; чужой вывод нет", _download_with_failures([None, lambda: nap(3)]))
    TOTAL_LIMIT_S = limit
    проба("файл не отдан (HTTP 404) — не сеть, повтора нет", "файл не скачался; запросов 2; пауз 0; чужой вывод нет",
          _download_with_failures([None, urllib.error.HTTPError("http://проба.invalid/", 404, "Not Found", {}, None)]))

    bad_gateway = urllib.error.HTTPError("http://проба.invalid/", 502, "Bad Gateway", {}, None)
    проба("БОЛЬНОЙ: HTTP 502 на файле — повтор, а не отказ", "OggS; запросов 4; пауз 1; чужой вывод нет",
          _download_with_failures([None, bad_gateway]))
    проба("БОЛЬНОЙ: HTTP 502 на getFile — повтор, а не «не JSON»", "OggS; запросов 3; пауз 1; чужой вывод нет",
          _download_with_failures([bad_gateway]))

    # БОЛЬНОЙ СЛУЧАЙ на живом API: битый file_id обязан дать внятный отказ с
    # причиной от Telegram, а не пустой путь и тишину.
    try:
        токен, каталог = настройки()
    except RuntimeError as e:
        print(f"  ПЛОХО больной случай не прогнан: {e}")
        return 1
    try:
        скачать({"document": {"file_id": "заведомо-битый-file-id"}}, токен, каталог)
        print("  ПЛОХО больной случай: битый file_id НЕ вызвал отказа")
        ok = False
    except RuntimeError as e:
        if "getFile отказал" in str(e) and len(str(e)) > 30:
            print(f"  ок    БОЛЬНОЙ СЛУЧАЙ: битый file_id → отказ с причиной: {e}")
        else:
            print(f"  ПЛОХО больной случай: отказ невнятный: {e}")
            ok = False

    print("SELFTEST: зелёный (20 путей: разбор, имя файла, сбой сети при чтении, повторы, больной случай на живом API)"
          if ok else "SELFTEST: КРАСНЫЙ")
    return 0 if ok else 1


def main() -> int:
    if len(sys.argv) < 2:
        print(__doc__.strip().splitlines()[3].strip(), file=sys.stderr)
        return 2
    if sys.argv[1] == "--selftest":
        return селфтест()
    try:
        сырое = Path(sys.argv[1]).read_text(encoding="utf-8")
    except OSError as e:
        print(f"файл очереди не прочитан: {e}", file=sys.stderr)
        return 1
    try:
        сообщение = json.loads(сырое)
    except json.JSONDecodeError:
        print(f"{sys.argv[1]} — не JSON сообщения (текстовое входящее качать нечего)", file=sys.stderr)
        return 1
    # Диспетчер кладёт .message; на всякий случай понимаем и целый update.
    сообщение = сообщение.get("message", сообщение)
    try:
        токен, каталог = настройки()
        print(скачать(сообщение, токен, каталог, "--принять-ключ" in sys.argv[2:]))
    except AccountKeyFound as found:
        print(json.dumps(found.verdict, ensure_ascii=False))
        return 4
    except RuntimeError as e:
        print(str(e), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
