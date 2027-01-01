#!/usr/bin/env python3
"""Кнопки согласия на стороне диспетчера: что слать владельцу и как судить нажатие.

Диспетчер на bash только ходит в Bot API; решения («слать ли», «принять ли
нажатие») принимает этот модуль, потому что jq-цепочка по сроку, nonce и
последнему message_id не читается и ломается молча.

consent-buttons.jsonl пишет только этот модуль и только по вызову диспетчера:
из этого файла дверь берёт слово владельца. Сторож отменяет запуск sent/judge
из сессии (guard_bash.запуск_писателя_кнопок).

Вызовы (каталог журналов — первый аргумент):
  unsent  <log> <secrets_dir>   → строки JSON {nonce, target, text, document, reply_markup} для отправки;
                                  document не пуст — это текст вложения, а text идёт подписью к нему;
                                  target = "<вид>:<цель>" (без вида, с «/» в начале — удаление)
  sent    <log> <nonce> <target> → ответ sendMessage на stdin; пишет «отправлено» только при ok:true
  judge   <log> <chat_id> [<secrets_dir> [<owner_id>]] → callback_query на stdin; пишет «да»/«нет»,
                                  если нажатие прошло: chat.id = канал (TG_CHAT_ID), from.id = владелец
                                  (TG_OWNER_ID; пусто — равен каналу, как в личке) либо собеседник с полными правами
  actor   <log> <chat_id> <owner_id> → callback_query на stdin; id, от чьего имени судить кнопку аккаунта и
                                  виджета: нажавший с полными правами, иначе владелец
  sender  <chat_id> [<owner_id> [<speakers> [<log>]]] → .message на stdin; {} — пишет владелец, {speaker, name, full} —
                                  собеседник группы из <speakers> (from.id через запятую), иначе {answer, log, tell}
                                  (в группе от незнакомца ещё и {stranger, name}): тот же судья, что у нажатия
  Решение «да»/«нет» на вид «собеседник» отдаёт вердикт {speaker: id} / {speaker_no: id} —
                                  запись ключа за диспетчером
"""
from __future__ import annotations

import datetime as dt
import fcntl
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import delete_list  # noqa: E402
import delete_list_text  # noqa: E402
import door_subjects  # noqa: E402
import events  # noqa: E402
import owner_word  # noqa: E402
import patterns  # noqa: E402
import push_subject  # noqa: E402

BUTTONS = "consent-buttons.jsonl"
REQUESTS = "consent-requests.jsonl"
EVENT_OF = {name: event for event, name in owner_word.СОБЫТИЯ_СОГЛАСИЯ.items()}
CALLBACK_RE = re.compile(r"^c:([A-Za-z0-9_-]{22}):(y|n)$")
WHY_LIMIT = 200
DECISIONS = {"y": "да", "n": "нет"}
# Вид согласия «добавить from.id в собеседники группы»: единственный, чьё «да» исполняет диспетчер.
SPEAKER_KIND = "собеседник"
GIT_TIMEOUT_SEC = 5
LIST_LIMIT = 5
SUBJECT_LIMIT = 60
VALUE_LIMIT = 240
TEXT_LIMIT = 700
# Подпись документа у Telegram — до 1024 знаков.
CAPTION_LIMIT = 1000


class ReadError(Exception):
    """Текст запроса не собран (git не прочитался, предмет не разобран): запрос не шлётся."""


def read_rows(path: Path) -> list[dict]:
    """Плоские записи согласия из конвертов. Битая и не-конверт пропускаются: чужая
    порча не должна останавливать отправку."""
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except FileNotFoundError:
        return []
    rows = []
    for line in lines:
        try:
            row = json.loads(line)
        except ValueError:
            continue
        flat = owner_word.плоская_запись(row) if isinstance(row, dict) else None
        if flat is not None:
            rows.append(flat)
    return rows


def minutes_since(ts: object) -> float | None:
    try:
        then = dt.datetime.fromisoformat(str(ts))
    except ValueError:
        return None
    if then.tzinfo is None:
        return None
    return (dt.datetime.now(dt.timezone.utc) - then).total_seconds() / 60


def append_row(log: Path, name: str, data: dict) -> None:
    """Запись через events.emit в журнал каталога log. Не записано — OSError:
    решение, которого нет в журнале, нельзя подтверждать владельцу."""
    previous = os.environ.get("HARNESS_LOG_DIR")
    os.environ["HARNESS_LOG_DIR"] = str(log)
    try:
        written = events.emit("scripts/lib/consent_buttons.py", EVENT_OF[name], "ok",
                              journal="consent-buttons", data=data)
    finally:
        if previous is None:
            del os.environ["HARNESS_LOG_DIR"]
        else:
            os.environ["HARNESS_LOG_DIR"] = previous
    if not written:
        raise OSError(f"{BUTTONS}: запись «{name}» не попала в журнал")


def last_sent(rows: list[dict], nonce: str) -> dict | None:
    sent = [r for r in rows if r.get("nonce") == nonce and r.get("событие") == "отправлено"]
    return sent[-1] if sent else None


def decided(rows: list[dict], nonce: str) -> bool:
    return any(r.get("nonce") == nonce and r.get("событие") in DECISIONS.values() for r in rows)


def ttl_phrase(ttl: int) -> str:
    """Срок кнопки словами: сутки читаются в часах."""
    return f"{ttl // 60} ч" if ttl >= 120 and ttl % 60 == 0 else f"{ttl} мин"


def in_secrets(target: Path, secrets_dir: str) -> bool:
    # Как у двери: секрет — всё под корнем, а не только файл прямо в нём.
    return bool(secrets_dir) and target.is_relative_to(os.path.realpath(secrets_dir))


def named_subject_text(subject: str) -> str:
    """Вопрос о предмете, который не файл: том docker или перезапись ветки; для пути — пусто."""
    if subject.startswith(push_subject.FORCE_PREFIX):
        push = push_subject.parse_subject(subject.removeprefix(push_subject.FORCE_PREFIX))
        return (f"Сессия просит ПЕРЕЗАПИСАТЬ ветку {push['ref'].removeprefix('refs/heads/')} в {push['address']}: "
                f"вершина {push['base'][:8]} сменится на {push['head'][:8]}. Коммиты, которых в новой нет, пропадут.")
    volumes = door_subjects.VOLUME_SUBJECT.fullmatch(subject)
    if not volumes:
        return ""
    what = f"все тома проекта {volumes['project']}" if volumes["project"] else "названные тома или безымянные тома названных контейнеров"
    return (f"Сессия просит стереть данные docker на машине {volumes['host']}: {what}. Копия не снимается.\n"
            f"Команда: {volumes['command']}")


def delete_text(request: dict, secrets_dir: str, ttl: int) -> str:
    """Для секрета — каталог, размер и дата, без имени файла: имя может быть ключом доступа."""
    target = Path(str(request["цель"]))
    why = str(request.get("почему") or "")[:WHY_LIMIT]
    named = named_subject_text(str(request["цель"]))
    if named:
        return f"{named}\nПочему: {why}\nКнопка действует {ttl_phrase(ttl)}."
    if in_secrets(target, secrets_dir):
        try:
            info = target.stat()
            what = (f"Секрет в каталоге {target.parent}, {info.st_size} байт, изменён "
                    f"{dt.datetime.fromtimestamp(info.st_mtime):%Y-%m-%d %H:%M}.")
        except OSError:
            what = f"Секрет в каталоге {target.parent} (файл не прочитан)."
    else:
        what = f"{'Каталог' if target.is_dir() else 'Файл'} {target}, копия не снимается."
    return f"Сессия просит удалить или перезаписать файл. {what}\nПочему: {why}\nКнопка действует {ttl_phrase(ttl)}."


def list_question(log: Path, request: dict, secrets_dir: str, ttl: int) -> tuple[str, str]:
    """Вопрос о списке путей и текст вложения с полным списком: они уходят одним сообщением."""
    try:
        head, first, count, left, document = delete_list_text.question(
            log, str(request["цель"]), lambda path: in_secrets(path, secrets_dir))
    except (delete_list.ListError, OSError) as err:
        raise ReadError(str(err)) from None
    why = str(request.get("почему") or "")[:WHY_LIMIT]
    tail = (f"Полный список — во вложении.\n{left}\nПочему: {why}\n"
            f"Слово «оставь <имя>» об одном пути закроет весь список. Кнопка действует {ttl_phrase(ttl)}.")
    return fit_text(head, first, count, tail, CAPTION_LIMIT), document


def git_lines(repo: str, *args: str) -> list[str]:
    """Вывод git по репо. Без подмены объектов: git replace иначе подменит заголовки
    при тех же хэшах. Зависший git не держит круг диспетчера."""
    try:
        done = subprocess.run(["git", "-C", repo, *args], capture_output=True, text=True,
                              timeout=GIT_TIMEOUT_SEC, stdin=subprocess.DEVNULL,
                              env=dict(os.environ, GIT_NO_REPLACE_OBJECTS="1"))
    except (subprocess.TimeoutExpired, OSError) as err:
        raise ReadError(f"git {args[0]} не прочитался: {type(err).__name__}") from None
    if done.returncode != 0:
        raise ReadError(f"git {args[0]} вернул {done.returncode}")
    return done.stdout.splitlines()


def commits_word(count: int) -> str:
    if count % 100 in range(11, 15) or count % 10 not in (1, 2, 3, 4):
        return "коммитов"
    return "коммит" if count % 10 == 1 else "коммита"


def short_address(address: str) -> str:
    """Хост/путь: схема не нужна владельцу, а scp-форма «хост:путь» читается как хост/путь."""
    plain = re.sub(r"^[A-Za-z][A-Za-z0-9+.-]*://", "", address)
    return re.sub(r"^([^/:]+):(?!//)", r"\1/", plain)


def fit_text(head: str, listed: list[str], count: int, tail: str, limit: int = TEXT_LIMIT) -> str:
    """Шапка, до LIST_LIMIT заголовков, «и ещё N», хвост — в пределах limit.

    При нехватке места уходят строки списка, а не хвост с «Почему»."""
    lines = [line if len(line) <= 8 + SUBJECT_LIMIT else line[:7 + SUBJECT_LIMIT] + "…" for line in listed]
    for shown in range(len(lines), -1, -1):
        rest = count - shown
        more = [f"и ещё {rest}"] if rest > 0 else []
        text = "\n".join([head, *lines[:shown], *more, tail])
        if len(text) <= limit:
            return text
    return text[:limit]


def push_text(request: dict, secrets_dir: str, ttl: int) -> str:
    try:
        subject = push_subject.parse_subject(str(request["цель"]))
    except push_subject.PushSubjectError as err:
        raise ReadError(str(err)) from None
    span = f"{subject['base']}..{subject['head']}"
    count = int(git_lines(subject["repo"], "rev-list", "--count", span)[0])
    listed = git_lines(subject["repo"], "log", f"--max-count={LIST_LIMIT}", "--format=%h %s", span)
    why = str(request.get("почему") or "")[:WHY_LIMIT]
    branch = subject["ref"].removeprefix("refs/heads/")
    head = (f"Пуш: {count} {commits_word(count)} в {short_address(subject['address'])}, "
            f"ветка {branch}.")
    return fit_text(head, listed, count, f"Почему: {why}\nКнопка действует {ttl_phrase(ttl)}.")


def parse_or_fail(parser, request: dict) -> dict:
    try:
        return parser(str(request["цель"]))
    except push_subject.PushSubjectError as err:
        raise ReadError(str(err)) from None


def deploy_text(request: dict, secrets_dir: str, ttl: int) -> str:
    subject = parse_or_fail(door_subjects.parse_deploy_subject, request)
    tree, sha = subject["tree"], subject["sha"]
    short, _, title = git_lines(tree, "log", "-1", "--format=%h %s", sha)[0].partition(" ")
    tags = git_lines(tree, "tag", "-l", "deploy-*", "--sort=-refname")
    span = f"{tags[0]}..{sha}" if tags else sha
    count = int(git_lines(tree, "rev-list", "--count", span)[0])
    listed = git_lines(tree, "log", f"--max-count={LIST_LIMIT}", "--format=%h %s", span)
    since = f"С выката {tags[0]}" if tags else "Выкатов раньше не было, в истории"
    head = (f"Выкат: {Path(tree).name}, коммит {short} «{title[:SUBJECT_LIMIT]}».\n"
            f"{since} — {count} {commits_word(count)}:")
    why = str(request.get("почему") or "")[:WHY_LIMIT]
    return fit_text(head, listed, count, f"Почему: {why}\nКнопка действует {ttl_phrase(ttl)}.")


def drop_text(request: dict, secrets_dir: str, ttl: int) -> str:
    why = str(request.get("почему") or "")[:WHY_LIMIT]
    return (f"Снести пробную базу {request['цель']}? Дамп будет снят перед удалением.\n"
            f"Почему: {why}\nКнопка действует {ttl_phrase(ttl)}.")


def rewrite_text(request: dict, secrets_dir: str, ttl: int) -> str:
    subject = parse_or_fail(door_subjects.parse_rewrite_subject, request)
    branch = subject["ref"].removeprefix("refs/heads/")
    why = str(request.get("почему") or "")[:WHY_LIMIT]
    return (f"Переписать публичную историю: {short_address(subject['address'])}, ветка {branch}, "
            f"вершина {subject['tip'][:7]} → {subject['new'][:7]}. Все ссылки удалённого отправляются "
            f"принудительно; бэкап прежней истории снят дверью.\n"
            f"Почему: {why}\nКнопка действует {ttl_phrase(ttl)}.")


def published_since(subject: dict) -> str | None:
    """Хэш пакета, из которого собрана вершина публичной ветки (его несёт заголовок
    коммита сборки). Нет вершины в сборке или заголовок чужой — None."""
    try:
        title = git_lines(subject["build"], "log", "-1", "--format=%s", subject["remote_tip"])[0]
    except (ReadError, IndexError):
        return None
    found = patterns.ЗАГОЛОВОК_РЕЛИЗА.fullmatch(title)
    return found.group(1) if found else None


def unsent_in_build(subject: dict) -> int:
    """Сколько коммитов сборки ещё не на удалённом (повтор упавшей отправки). Не посчиталось — 0."""
    if subject["build_tip"] == door_subjects.NO_TIP:
        return 0
    try:
        return int(git_lines(subject["build"], "rev-list", "--count",
                             f"{subject['remote_tip']}..{subject['build_tip']}")[0])
    except (ReadError, IndexError, ValueError):
        return 0


def publish_text(request: dict, secrets_dir: str, ttl: int) -> str:
    subject = parse_or_fail(door_subjects.parse_publish_subject, request)
    pack, sha = subject["package"], subject["sha"]
    short, _, title = git_lines(pack, "log", "-1", "--format=%h %s", sha)[0].partition(" ")
    branch = subject["ref"].removeprefix("refs/heads/")
    head = (f"Публикация харнеса: пакет {short} «{title[:SUBJECT_LIMIT]}» → "
            f"{short_address(subject['address'])}, ветка {branch}; сейчас там {subject['remote_tip'][:7]}.")
    listed, count = [], 0
    since = published_since(subject)
    if since:
        try:
            span = f"{since}..{sha}"
            count = int(git_lines(pack, "rev-list", "--count", span)[0])
            listed = git_lines(pack, "log", f"--max-count={LIST_LIMIT}", "--format=%h %s", span)
            head += f"\nС прошлой публикации {count} {commits_word(count)} пакета:"
        except (ReadError, IndexError, ValueError):
            listed, count = [], 0
    unsent = unsent_in_build(subject)
    if unsent:
        head += f"\nВ сборке {unsent} неотправленных {commits_word(unsent)} — уедут вместе."
    why = str(request.get("почему") or "")[:WHY_LIMIT]
    return fit_text(head, listed, count, f"Почему: {why}\nКнопка действует {ttl_phrase(ttl)}.")


def spec_text(request: dict, secrets_dir: str, ttl: int) -> str:
    task_id, _, digest = str(request["цель"]).partition(" ")
    try:
        # Владельцу показывается ТА редакция, к которой привязана кнопка.
        if door_subjects.spec_subject(task_id) != str(request["цель"]):
            raise ReadError(f"спека {task_id} правлена после запроса")
        edited = dt.datetime.fromtimestamp(door_subjects.spec_source(task_id)[1])
    except (push_subject.PushSubjectError, OSError) as err:
        raise ReadError(str(err)) from None
    title = str(request.get("почему") or "")[:WHY_LIMIT]
    return (f"Одобрить спеку {task_id} — {title}?\nРедакция {digest[:8]}, правлена {edited:%Y-%m-%d %H:%M}.\n"
            f"Кнопка действует {ttl_phrase(ttl)}.")


def layer_text(request: dict, secrets_dir: str, ttl: int) -> str:
    field, _, value = str(request["цель"]).partition("=")
    why = str(request.get("почему") or "")[:WHY_LIMIT]
    return (f"Записать в личность этой копии: {field} = «{value[:VALUE_LIMIT]}»?\n"
            f"Почему: {why}\nКнопка действует {ttl_phrase(ttl)}.")


def net_key_text(request: dict, secrets_dir: str, ttl: int) -> str:
    copy, _, finger = str(request["цель"]).partition(" ")
    why = str(request.get("почему") or "")[:WHY_LIMIT]
    return (f"Копия {copy} подписывает коммиты сети ключом {finger}; в списке подписантов его нет. Занести?\n"
            f"{why}\nКнопка действует {ttl_phrase(ttl)}.")


def speaker_text(request: dict, secrets_dir: str, ttl: int) -> str:
    who = str(request.get("почему") or "")[:WHY_LIMIT]
    return (f"В группе пишет {who} (id {request['цель']}), его нет среди собеседников. Добавить? Его слова "
            f"пойдут во входящие с подписью «от:», а кнопки и «да» останутся только твоими.\n"
            f"Кнопка действует {ttl_phrase(ttl)}.")


def rights_text(request: dict, secrets_dir: str, ttl: int) -> str:
    who, _, switch = str(request["цель"]).partition(" ")
    why = str(request.get("почему") or "")[:WHY_LIMIT]
    what = (f"Дать собеседнику {who} полные права? Его поручения и «Да» на кнопках, и на необратимом тоже, станут равны "
            "твоим; кто нажал, останется в журнале. Выдать и снять права можешь только ты."
            if switch == "вкл" else f"Снять с собеседника {who} полные права? Его кнопки перестанут действовать сразу.")
    return f"{what}\n{why}\nКнопка действует {ttl_phrase(ttl)}."


def train_text(request: dict, secrets_dir: str, ttl: int) -> str:
    why = str(request.get("почему") or "")[:WHY_LIMIT]
    return (f"Разрешить поезд выпусков? Он едет сам, без срока.\n{why}\n"
            f"Снять согласие: «останови поезд». Кнопка действует {ttl_phrase(ttl)}.")


def runner_update_text(request: dict, secrets_dir: str, ttl: int) -> str:
    commit = str(request["цель"])
    why = str(request.get("почему") or "")[:WHY_LIMIT]
    return (f"Обновить вход runner (второй сервер) из master, коммит {commit[:12]}? Служба панели отправит туда "
            f"harness/runner и runner.yaml этого коммита; ключ прогонов не меняется.\n"
            f"{why}\nКнопка действует {ttl_phrase(ttl)}.")


def runner_key_text(request: dict, secrets_dir: str, ttl: int) -> str:
    why = str(request.get("почему") or "")[:WHY_LIMIT]
    return (f"Поставить на runner ключ обновления службы панели {request['цель']}? Один заход прежним ключом; "
            f"дальше runner обновляется только кнопкой.\n{why}\nКнопка действует {ttl_phrase(ttl)}.")


def machine_stop_text(request: dict, secrets_dir: str, ttl: int) -> str:
    why = str(request.get("почему") or "")[:WHY_LIMIT]
    return (f"Остановить машину {request['цель']} (перезагрузка или выключение)? Сессия, помощники и прод "
            f"упадут вместе с ней; одно «Да» — одна остановка.\n{why}\nКнопка действует {ttl_phrase(ttl)}.")


# Текст по виду: ключи — ВИДЫ_СОГЛАСИЯ.
TEXT = {"удаление": delete_text, "пуш": push_text, "выкат": deploy_text,
        "публикация": publish_text, "спека": spec_text, "снос-базы": drop_text,
        "перепись": rewrite_text, "слой-человека": layer_text, "ключ-сети": net_key_text,
        "собеседник": speaker_text,
        "поезд": train_text, "обновление-runner": runner_update_text, "ключ-runner": runner_key_text,
        "остановка-машины": machine_stop_text, owner_word.ВИД_ПРАВ: rights_text}


def product_text(request: dict, secrets_dir: str, ttl: int) -> str:
    """Дверь продукта копии: слово «продукт» стоит всегда, чтобы вид копии не читался видом
    харнеса; предмет — целиком или никак: на обрезанный владелец нажал бы вслепую."""
    kind, goal = owner_word.вид_копии(request["вид"]), str(request["цель"])
    if kind is None or len(goal) > VALUE_LIMIT:
        raise ReadError("вида нет в слое копии" if kind is None else f"предмет длиннее {VALUE_LIMIT} знаков")
    why = str(request.get("почему") or "")[:WHY_LIMIT]
    return (f"Действие продукта «{request['вид']}»: {kind['описание'][:VALUE_LIMIT]}?\n"
            f"Предмет: {goal}\n{why}\nКнопка действует {ttl_phrase(ttl)}.")


def message_text(request: dict, secrets_dir: str, ttl: int) -> str:
    return TEXT.get(request.get("вид", owner_word.ВИД_ПО_УМОЛЧАНИЮ), product_text)(request, secrets_dir, ttl)


def keyboard(nonce: str) -> str:
    return json.dumps({"inline_keyboard": [[
        {"text": "Да", "callback_data": f"c:{nonce}:y"},
        {"text": "Нет", "callback_data": f"c:{nonce}:n"}]]}, ensure_ascii=False)


def unsent(log: Path, secrets_dir: str) -> list[dict]:
    buttons = read_rows(log / BUTTONS)
    out, seen = [], set()
    for request in read_rows(log / REQUESTS):
        nonce = request.get("nonce")
        kind = request.get("вид", owner_word.ВИД_ПО_УМОЛЧАНИЮ)
        if not nonce or not request.get("цель") or nonce in seen:
            continue
        seen.add(nonce)
        age = minutes_since(request.get("ts"))
        if last_sent(buttons, nonce) or decided(buttons, nonce) or age is None:
            continue
        # Срок читает harness.conf (~40 мс разбора) — только у запроса, который ещё ждёт.
        ttl = owner_word.срок_кнопки_мин(kind)
        if age > ttl:
            continue
        if not owner_word.вид_известен(kind):
            print(f"запрос {nonce[:8]}: незнакомый вид «{kind}» — не отправлен", file=sys.stderr)
            continue
        try:
            text, document = (list_question(log, request, secrets_dir, ttl) if delete_list.is_list(str(request["цель"]))
                              else (message_text(request, secrets_dir, ttl), ""))
        except ReadError as err:
            print(f"запрос {nonce[:8]} (вид {kind}) не отправлен: {err}", file=sys.stderr)
            continue
        out.append({"nonce": nonce, "target": f"{kind}:{request['цель']}",
                    "text": text, "document": document, "reply_markup": keyboard(nonce)})
    return out


def split_target(target: str) -> tuple[str, str]:
    """"<вид>:<цель>" → (вид, цель). Без префикса (цель-путь начинается с «/») — удаление:
    так отдаёт target диспетчер прежней версии в окне смешанных версий."""
    if target.startswith("/"):
        return owner_word.ВИД_ПО_УМОЛЧАНИЮ, target
    kind, _, rest = target.partition(":")
    return kind, rest


def record_sent(log: Path, nonce: str, target: str, response: str) -> str | None:
    """None — записано; иначе причина, по которой «отправлено» не пишется.

    Цель приходит из того же чтения, по которому построен показанный текст:
    запись «отправлено» хранит именно то, что увидел владелец.
    """
    kind, goal = split_target(target)
    if not goal or not owner_word.вид_известен(kind):
        return f"target не разобран: вид «{kind}» не из ВИДЫ_СОГЛАСИЯ и не из слоя копии"
    try:
        body = json.loads(response)
        message_id = body["result"]["message_id"]
    except (ValueError, KeyError, TypeError):
        return "в ответе Bot API нет message_id"
    if body.get("ok") is not True or not isinstance(message_id, int):
        return "Bot API ответил не ok"
    append_row(log, "отправлено", {"nonce": nonce, "вид": kind, "цель": goal,
                                   "message_id": message_id, "from_id": None})
    return None


def reject(answer: str, why: str, edit: str | None = None,
           nonce: str | None = None, sent: dict | None = None) -> dict:
    # nonce и sent — контекст для пинка смене; judge их забирает из вердикта.
    return {"answer": answer, "log": f"нажатие отвергнуто: {why}", "edit": edit,
            "nonce": nonce, "sent": sent}


def kick_text(verdict: dict, secrets_dir: str) -> str:
    """Пинок смене о нажатии владельца: что нажато, по какому запросу, что делать дальше."""
    nonce, sent = verdict.get("nonce"), verdict.get("sent") or {}
    what = f"решение «{verdict['decision']}» записано" if verdict.get("decision") else verdict["log"]
    parts = [f"{verdict.get('who') or 'Владелец'} нажал кнопку: {what}."]
    if sent:
        goal = str(sent.get("цель") or "")
        if sent.get("вид") == owner_word.ВИД_ПО_УМОЛЧАНИЮ and in_secrets(Path(goal), secrets_dir):
            goal = f"секрет в каталоге {Path(goal).parent}"  # имя файла секрета — ключ доступа (И-3)
        parts.append(f"Запрос: {sent.get('вид')} «{goal}».")
    if nonce:
        parts.append(f"nonce {nonce[:8]}.")
    parts.append("Журнал кнопок обновлён — сделай следующий шаг по этому запросу.")
    return " ".join(parts)


NO_OWNER_KEY = "Не знаю твой id: впиши TG_OWNER_ID в install.conf"


def sender_refusal(chat_id: str, owner_id: str, sender, chat) -> tuple[str, str] | None:
    """(ответ, причина), если жмёт или пишет не владелец в своём канале; None — владелец.

    Один судья нажатия и текста. Канал и человек — разные числа: в группе chat.id — id группы,
    from.id — личный id владельца; owner_id пуст — равен каналу, как в личке."""
    owner_id = owner_id or chat_id
    if owner_id.startswith("-"):
        # Отрицательный id — группа, человеком он не бывает: без ключа отказ называет ключ.
        return NO_OWNER_KEY, f"канал — группа {chat_id}, а TG_OWNER_ID в паспорте нет; from.id={sender}"
    if str(sender) != owner_id:
        return "Это не твой запрос", f"чужой from.id={sender}"
    if str(chat) != chat_id:
        return "Это не твой запрос", f"чужой chat.id={chat}"
    return None


def has_full_rights(log: Path, chat_id: str, owner_id: str, sender, chat) -> bool:
    """Собеседник с полными правами в самом канале. Журнал не прочитан — прав нет."""
    try:
        return str(chat) == chat_id and str(sender) in owner_word.full_rights(log, owner_id)
    except owner_word.НетНосителя as err:
        print(f"полные права не прочитаны: {err}", file=sys.stderr)
        return False


def judge(log: Path, chat_id: str, callback: dict, secrets_dir: str = "", owner_id: str = "") -> dict:
    """Вердикт для диспетчера: {answer, log, edit, kick}. Записывает решение.

    kick — пинок смене, только на нажатие владельца или собеседника с полными правами
    (записанное и отвергнутое)."""
    sender = (callback.get("from") or {}).get("id")
    message = callback.get("message") or {}
    chat = (message.get("chat") or {}).get("id")
    refusal = sender_refusal(chat_id, owner_id, sender, chat)
    partner = refusal is not None and has_full_rights(log, chat_id, owner_id, sender, chat)
    if refusal and not partner:
        verdict = reject(*refusal)
    else:
        verdict = decide(log, callback, sender, message, partner)
        verdict["who"] = f"Партнёр с полными правами (from.id={sender})" if partner else "Владелец"
        verdict["kick"] = kick_text(verdict, secrets_dir)
    for private in ("nonce", "sent", "decision", "who"):
        verdict.pop(private, None)
    return verdict


def decide(log: Path, callback: dict, sender, message: dict, partner: bool = False) -> dict:
    found = CALLBACK_RE.match(str(callback.get("data") or ""))
    if not found:
        return reject("Не понял нажатие", "callback_data не по шаблону")
    nonce, answer = found.groups()
    rows = read_rows(log / BUTTONS)
    sent = last_sent(rows, nonce)
    if sent is None:
        return reject("Запрос не найден", f"по nonce {nonce[:8]} нет «отправлено»", nonce=nonce)
    if partner and sent.get("вид") == owner_word.ВИД_ПРАВ:
        return reject("Права выдаёт и снимает только владелец", f"nonce {nonce[:8]}: о правах нажал не владелец")
    message_id = message.get("message_id")
    if str(message_id) != str(sent.get("message_id")):
        return reject("Нажми в последнем сообщении", f"nonce {nonce[:8]}: сообщение {message_id} не последнее",
                      nonce=nonce, sent=sent)
    if decided(rows, nonce):
        return reject("Уже решено", f"nonce {nonce[:8]}: решение уже записано",
                      nonce=nonce, sent=sent)
    age = minutes_since(sent.get("ts"))
    if age is None or age > owner_word.срок_кнопки_мин(sent.get("вид", owner_word.ВИД_ПО_УМОЛЧАНИЮ)):
        return reject("Запрос устарел — попроси заново", f"nonce {nonce[:8]}: срок кнопки вышел",
                      edit="Запрос устарел, решение не записано.", nonce=nonce, sent=sent)
    event = DECISIONS[answer]
    # Вид и цель из «отправлено» (охраняемый носитель), а не из журнала запросов: его сессия может переписать.
    append_row(log, event, {"nonce": nonce, "вид": sent.get("вид", owner_word.ВИД_ПО_УМОЛЧАНИЮ),
                            "цель": sent["цель"],
                            "message_id": message_id, "from_id": sender,
                            "кто": "партнёр" if partner else "владелец"})
    verdict = {"answer": "Принято" if event == "да" else "Отказ записан",
               "log": f"решение «{event}» записано, nonce {nonce[:8]}",
               "edit": f"Ответ записан: {event}{' (партнёр)' if partner else ''}.",
               "nonce": nonce, "sent": sent, "decision": event}
    if sent.get("вид") == SPEAKER_KIND:
        # Ключ паспорта пишет диспетчер (write-key.py): судья только решает.
        verdict["speaker" if event == "да" else "speaker_no"] = sent["цель"]
    return verdict


def speaker_ids(speakers: str) -> set[str]:
    """TG_GROUP_SPEAKERS: from.id через запятую, пробелы вокруг — как впишет человек."""
    return {part.strip() for part in speakers.split(",") if part.strip()}


def sender_verdict(chat_id: str, owner_id: str, message: dict, speakers: str = "", log: str = "") -> dict:
    """Текст в канале: {} — слово владельца; {speaker} — собеседник группы (его текст — во входящие
    с подписью, мимо слова владельца); отказ — остальным участникам бот не отвечает;
    без ключа владельца — unverified: о паспорте говорит очередь «не проверено» диспетчера."""
    sender = (message.get("from") or {}).get("id")
    chat = (message.get("chat") or {}).get("id")
    refusal = sender_refusal(chat_id, owner_id, sender, chat)
    if refusal is None:
        return {}
    name = str((message.get("from") or {}).get("first_name") or "")
    if refusal[0] != NO_OWNER_KEY and str(chat) == chat_id and sender is not None:
        # Список действует только в самой группе канала и сам не даёт ни нажатия, ни согласия.
        if str(sender) in speaker_ids(speakers):
            return {"speaker": sender, "name": name,
                    "full": bool(log) and has_full_rights(Path(log), chat_id, owner_id, sender, chat)}
        return {"answer": refusal[0], "log": refusal[1], "stranger": sender, "name": name}
    verdict = {"answer": refusal[0], "log": refusal[1]}
    if refusal[0] == NO_OWNER_KEY:
        # Без ключа слово не отличить от чужого: диспетчер кладёт его в очередь сессии с пометкой
        # «не проверено» (не теряет), но дверей оно не открывает.
        verdict.update(unverified=True, from_id=(message.get("from") or {}).get("id"))
    return verdict


# fullmatch, не match: «$» у match пропускает id с переводом строки в конце.
SPEAKER_ID = re.compile(r"[0-9]{1,15}")


def roster_ids(roster: Path) -> list[str]:
    """Строки списка собеседников: битые (не 1-15 цифр после strip) отбрасываются, файла нет — пусто.
    Симлинк не читается: каталог общий с учёткой панели, она подсунула бы файл агента."""
    try:
        with open(os.open(roster, os.O_RDONLY | os.O_NOFOLLOW), encoding="utf-8") as fh:
            lines = fh.read().splitlines()
    except OSError:
        return []
    return [line.strip() for line in lines if SPEAKER_ID.fullmatch(line.strip())]


def speaker_add(roster: Path, speaker: str) -> int:
    """Дописать id в список собеседников атомарно: flock, tmp со случайным именем (O_EXCL),
    0640 до os.replace. Каталог 2770 с группой панели: заранее подложенный симлинк на месте
    .lock или .tmp не должен вести запись агента в его же файл вне каталога."""
    if not SPEAKER_ID.fullmatch(speaker):
        print(f"id «{speaker[:40]}» — не 1-15 цифр")
        return 3
    try:
        lock_fd = os.open(roster.parent / (roster.name + ".lock"), os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW, 0o640)
        with os.fdopen(lock_fd, "w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            known = roster_ids(roster)
            if speaker in known:
                print(f"{speaker} уже в списке")
                return 0
            fd, tmp = tempfile.mkstemp(dir=roster.parent, prefix=roster.name + ".")
            try:
                os.fchmod(fd, 0o640)
                with os.fdopen(fd, "w", encoding="utf-8") as fh:
                    fh.write("".join(f"{one}\n" for one in [*known, speaker]))
                os.replace(tmp, roster)
            except OSError:
                os.unlink(tmp)
                raise
    except OSError as why:
        print(f"список не записан: {why.strerror or why}")
        return 5
    print(f"{speaker} добавлен")
    return 0


def main(argv: list[str]) -> int:
    if argv[1] == "speaker-add":
        return speaker_add(Path(argv[2]), argv[3])
    if argv[1] == "speakers":
        print(",".join(sorted(speaker_ids(argv[2]) | set(roster_ids(Path(argv[3]))))))
        return 0
    if argv[1] == "sender":
        try:
            message = json.loads(sys.stdin.read())
        except ValueError:
            message = {}
        print(json.dumps(sender_verdict(argv[2], argv[3] if len(argv) > 3 else "",
                                        message if isinstance(message, dict) else {},
                                        *argv[4:6]), ensure_ascii=False))
        return 0
    if argv[1] == "actor":
        callback = json.loads(sys.stdin.read())
        sender = (callback.get("from") or {}).get("id")
        chat = ((callback.get("message") or {}).get("chat") or {}).get("id")
        print(sender if has_full_rights(Path(argv[2]), argv[3], argv[4], sender, chat) else argv[4])
        return 0
    command, log = argv[1], Path(argv[2])
    if command == "unsent":
        for row in unsent(log, argv[3]):
            print(json.dumps(row, ensure_ascii=False))
    elif command == "sent":
        why = record_sent(log, argv[3], argv[4], sys.stdin.read())
        if why:
            print(why)
            return 1
    elif command == "judge":
        try:
            callback = json.loads(sys.stdin.read())
        except ValueError:
            callback = {}
        print(json.dumps(judge(log, argv[3], callback if isinstance(callback, dict) else {},
                               argv[4] if len(argv) > 4 else "", argv[5] if len(argv) > 5 else ""),
                         ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
