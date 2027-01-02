#!/usr/bin/env python3
"""Расшифровка голосового сообщения владельца — ЛОКАЛЬНО, без платного API.

Почему переписан (11.09.2026, пункт 12 разбора кода). Путей было два, и оба
мёртвые: этот скрипт ходил в платный API, ключа к которому нет и не было
(`$SECRETS_DIR/openai_api_key` пуст, пакет openai не установлен), а сессия при
получении голосового каждый раз бралась искать whisper заново и не находила.
Улика: голосовое владельца от 11.09.2026 00:13 (79 секунд) так и осталось
нерасшифрованным — а в нём был заказ на разбор кода харнеса.

Теперь путь ОДИН: faster-whisper в отдельном venv (`/var/lib/harness/voice/venv`,
436 МБ). Системный python не трогаем — он под PEP 668 и на нём живёт весь
харнес. Замер на том самом голосовом: 79 с аудио → 24 с расшифровки, модель
small, CPU, int8.

Запуск:
    transcribe_voice.py <файл.oga|.ogg|.mp3|.m4a|.wav> [--note-file <файл>]
    transcribe_voice.py --selftest
    transcribe_voice.py --fetch-model [whisper]

Модель качается отдельной командой `--fetch-model` и ВНЕ предела памяти: при
первой расшифровке whisper качает её сам, и под ulimit -v обработчика скачивание
падает «memory allocation of 67038270 bytes failed» (находка копии сети 10.11.2026).
Самотест судит модель в кэше и расшифровывает пробный звук под тем пределом,
под которым его позвали: без предела он был зелёным там, где предел машины мал
для расшифровки (находка копии сети 10.11.2026).

Срок вышел — повтор меньшей моделью (ключ VOICE_FALLBACK_MODEL): текст с ошибками полезнее
обрывка. Она читает только остаток после разобранного основной; её часть названа в пометке.

Моделей две, выбирает ключ VOICE_ENGINE: whisper либо gigaam (файлы — lib/speech_model.py, расшифровка —
lib/speech_recognizer.py в том же venv). При gigaam whisper остаётся запасным: любая беда GigaAM — и звук, с места
остановки, разбирает он; кусок с речью, где она не услышала слов, он перечитывает. Словарь терминов правит только
текст GigaAM. Качает её лишь --fetch-model; голосовое ждёт один whisper (--fetch-model whisper). Кто расшифровал и почему не основная,
знает служебная пометка — файл --note-file. В вывод она не идёт: его целиком получает владелец.

Печатает расшифровку в stdout. Код возврата: 0 — расшифровано, 1 — нечем
(контур не установлен), 2 — беда с файлом.
"""
import json
import os
import subprocess
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "lib"))
import config as конф                                     # noqa: E402
import speech_model                                       # noqa: E402
import speech_terms                                       # noqa: E402

VENV = os.environ.get("VOICE_VENV") or os.path.join(конф.конфиг()["STATE_DIR"], "voice", "venv")
PYTHON = os.path.join(VENV, "bin", "python")
МОДЕЛЬ = os.environ.get("VOICE_MODEL") or конф.конфиг(конф.путь_harness_conf()).get("VOICE_MODEL") or "small"
# Каталог голосовых: рядом с venv лежат и файлы модели GigaAM.
VOICE_DIR = os.path.dirname(VENV)
RECOGNIZER = os.path.join(os.path.dirname(os.path.abspath(__file__)), "lib", "speech_recognizer.py")
RECOGNIZER_NAME = "GigaAM"
# Больше потоков не ускоряют модель, а ядра отнимают.
RECOGNIZER_THREADS = min(4, os.cpu_count() or 1)
# Предел фонового скачивания меньшей модели.
FALLBACK_FETCH_SEC = 1800
# Внутренний код «срок вышел»: наружу скрипт отдаёт только 0, 1 и 2.
TIMED_OUT = 3

# Расшифровка идёт в ОТДЕЛЬНОМ интерпретаторе: faster-whisper живёт в своём
# venv, а зовут этот скрипт системным python (диспетчер, агент, cron).
РАБОТА = r'''
import sys, json
from faster_whisper import WhisperModel, decode_audio
путь, модель_имя, vad, быстро = sys.argv[1], sys.argv[2], sys.argv[3] == "1", sys.argv[4] == "1"
начало, конец = float(sys.argv[5]), float(sys.argv[6])
модель = WhisperModel(модель_имя, device="cpu", compute_type="int8")
# Режется сам звук: clip_timestamps у whisper выключает VAD.
звук = decode_audio(путь)[int(начало * 16000):int(конец * 16000) or None] if начало or конец else путь
отрезки, инфо = модель.transcribe(звук, language="ru", vad_filter=vad,
                                 **({"beam_size": 1, "temperature": 0} if быстро else {}))
# Отрезки считаются по мере чтения: каждый уходит сразу, и вышедший срок не отнимает готовое.
print(json.dumps({"секунд": round(начало + инфо.duration, 1)}), flush=True)
for о in отрезки:
    print(json.dumps({"текст": о.text.strip(), "до": round(начало + о.end, 1)}, ensure_ascii=False), flush=True)
'''
# Режим «кэш» только смотрит, «скачать» качает, если в кэше нет.
МОДЕЛЬ_В_КЭШЕ = r'''
import os, sys
from faster_whisper import download_model
имя, режим = sys.argv[1], sys.argv[2]
try:
    путь = download_model(имя, local_files_only=True)
    # Без сети отдаётся и снимок оборванной закачки.
    if not os.path.isfile(os.path.join(путь, "model.bin")):
        raise FileNotFoundError(f"снимок {путь} не докачан: нет model.bin")
    print(путь)
except Exception:
    if режим != "скачать":
        raise
    print(download_model(имя))
'''


def setting(key: str) -> str:
    """Ключ harness.conf; окружение старше файла."""
    return os.environ.get(key) or конф.конфиг(конф.путь_harness_conf()).get(key) or ""


def with_recognizer() -> bool:
    return setting("VOICE_ENGINE") == "gigaam"


def нет_контура() -> tuple[int, str]:
    return 1, (f"контур голосовых не установлен: нет {PYTHON}. Поставить:\n"
               f"  python3 -m venv {VENV} && {VENV}/bin/pip install faster-whisper")


def fallback_model() -> str:
    """Меньшая модель для повтора; пусто — повтора нет."""
    name = конф.конфиг(конф.путь_harness_conf()).get("VOICE_FALLBACK_MODEL", "base")
    return "" if name == МОДЕЛЬ else name


def модель(режим: str, потолок_сек: int = 1800, имя: str = МОДЕЛЬ) -> tuple[int, str]:
    """(0, путь модели) либо (код, причина). Режим «кэш» или «скачать»."""
    if not os.path.exists(PYTHON):
        return нет_контура()
    try:
        p = subprocess.run([PYTHON, "-c", МОДЕЛЬ_В_КЭШЕ, имя, режим],
                           capture_output=True, text=True, timeout=потолок_сек)
    except subprocess.TimeoutExpired:
        return 2, f"модель {имя} не скачалась за {потолок_сек} с"
    if p.returncode != 0:
        return 2, f"модели {имя} нет: {(p.stderr or '').strip()[-300:]}"
    return 0, p.stdout.strip()


def fetch_fallback() -> None:
    """Меньшую модель качает фон: нужна она лишь после вышедшего срока, и голосовое её не ждёт."""
    name = fallback_model()
    if not name or модель("кэш", имя=name)[0] == 0:
        return
    # Вывод закрыт: обработчик ждёт конца вывода этого скрипта, а не только его выхода.
    subprocess.Popen(["timeout", str(FALLBACK_FETCH_SEC), PYTHON, "-c", МОДЕЛЬ_В_КЭШЕ, name, "скачать"],
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                     start_new_session=True)
    print(f"модель повтора: {name} нет в кэше, качается фоном")


def потолок_расшифровки(нагрузка: float | None = None, ядер: int | None = None) -> int:
    """Срок расшифровки, секунд: ключ VOICE_TRANSCRIBE_SEC, умноженный на нагрузку на ядро
    (не меньше 1, не больше 4). На занятой машине та же работа идёт в разы дольше, и
    постоянный срок обрывал голосовое владельца (находка копии сети 04.12)."""
    срок = int(конф.конфиг(конф.путь_harness_conf()).get("VOICE_TRANSCRIBE_SEC") or 600)
    нагрузка = os.getloadavg()[0] if нагрузка is None else нагрузка
    ядер = ядер or os.cpu_count() or 1
    return int(срок * min(4.0, max(1.0, нагрузка / ядер)))


def join_segments(output: str) -> dict:
    """Строки работы → {"текст", "секунд", "до", "куски"}. Последняя строка может быть оборвана — пропускаем."""
    answer = {"текст": "", "секунд": None, "до": 0, "куски": []}
    for line in output.splitlines():
        try:
            part = json.loads(line)
        except ValueError:
            continue
        if not isinstance(part, dict):
            continue
        text = f"{answer['текст']} {part.get('текст', '')}".strip()
        answer = {**answer, **part, "текст": text, "куски": answer["куски"] + [part] * ("текст" in part)}
    return answer


def прогнать(путь: str, vad: bool, имя: str = МОДЕЛЬ, fast: bool = False,
             start: float = 0, end: float = 0) -> tuple[int, dict | str]:
    """(0, ответ работы), (TIMED_OUT, разобранная часть и её "срок") либо (код, причина отказа)."""
    return run_work([PYTHON, "-c", РАБОТА, путь, имя, "1" if vad else "0", "1" if fast else "0", str(start), str(end)])


def recognize(путь: str, vad: bool = True) -> tuple[int, dict | str]:
    """Расшифровка моделью GigaAM; ответ того же вида, что у прогнать."""
    if problem := speech_model.problem(VOICE_DIR):
        return 2, problem
    return run_work([PYTHON, RECOGNIZER, путь, str(speech_model.folder(VOICE_DIR)),
                     str(RECOGNIZER_THREADS), "1" if vad else "0"])


def at_engine(step, failed):
    """Граница GigaAM: исключение любого вида — причина словами, а не конец расшифровки: дальше работает whisper."""
    try:
        return step()
    except Exception as error:                                # noqa: BLE001
        return failed(f"{type(error).__name__}: {error}")


def merged_gaps(parts: list[dict]) -> list[dict]:
    """Соседние куски без слов — один промежуток."""
    merged = []
    for part in parts:
        if merged and not part["текст"] and not merged[-1]["текст"]:
            merged[-1] = {**merged[-1], "до": part["до"]}
        else:
            merged.append(part)
    return merged


def reread(путь: str, gap: dict) -> tuple[str, str]:
    """(текст, пометка) куска, где речь есть, а слов GigaAM не дала: молча его терять нельзя."""
    start, end = gap["от"], gap["до"]
    код, ответ = прогнать(путь, vad=True, start=start, end=end)
    if код == 0 and ответ["текст"]:
        return ответ["текст"], f"с {start:g} по {end:g} с расшифровал whisper {МОДЕЛЬ}"
    return f"[неразборчиво, {end - start:.0f} с]", f"с {start:g} по {end:g} с слов не разобрала ни одна модель"


def recognized(путь: str) -> tuple[int, dict | str, list[str]]:
    """Расшифровка GigaAM с исправленными терминами и перечитанными пустыми кусками: (код, ответ, пометки)."""
    код, ответ = recognize(путь)
    if isinstance(ответ, str) or not ответ["текст"]:
        return код, ответ, []
    terms, notes = speech_terms.load(setting("VOICE_TERMS_LOCAL"))
    texts = []
    for part in merged_gaps(ответ["куски"]):
        text, note = (speech_terms.fix(part["текст"], terms), "") if part["текст"] else reread(путь, part)
        texts.append(text)
        notes += [note] * bool(note)
    if speech_terms.DOUBTFUL.search(" ".join(texts)):
        notes.append("числа вида «1 и 8» стоит сверить со звуком: возможно, это дробь")
    return код, {**ответ, "текст": " ".join(texts)}, notes


def run_work(command: list[str]) -> tuple[int, dict | str]:
    """Работа в venv голосовых под сроком расшифровки."""
    потолок_сек = потолок_расшифровки()
    if not os.path.exists(PYTHON):
        return нет_контура()
    try:
        p = subprocess.run(command, capture_output=True, text=True, timeout=потолок_сек)
    except subprocess.TimeoutExpired as e:
        return TIMED_OUT, {**join_segments((e.stdout or b"").decode("utf-8", "replace")), "срок": потолок_сек}
    if p.returncode != 0:
        return 2, f"расшифровка упала: {(p.stderr or '').strip()[-400:]}"
    ответ = join_segments(p.stdout)
    if ответ["секунд"] is None:
        return 2, f"ответ расшифровки не разобран: {p.stdout[-200:]}"
    return 0, ответ


def last_line(text: str) -> str:
    """Сама ошибка: в трейсбеке она стоит последней строкой."""
    return (text.strip().splitlines() or [""])[-1]


def after_timeout(путь: str, partial: dict) -> tuple[int, str]:
    """Срок основной модели вышел: остаток звука разбирает меньшая, её текст идёт следом за готовым.
    Пометка впереди текста: ответ владельцу и толчок смене берут только его начало."""
    limit, name = partial["срок"], fallback_model()
    text, reached, total, notes = partial["текст"], partial["до"], partial["секунд"], []
    if name:
        код, ответ = модель("кэш", имя=name)
        if код != 0:
            ответ = f"модели {name} нет в кэше"
        else:
            код, ответ = прогнать(путь, vad=True, имя=name, fast=True, start=reached)
        rest = "" if isinstance(ответ, str) else ответ["текст"]
        if rest:
            text = f"{text} [дальше {name}] {rest}" if text else rest
            if код == 0:
                return 0, (f"[с {reached:g} с расшифровано меньшей моделью {name}, возможны ошибки: "
                           f"{МОДЕЛЬ} не уложилась в {limit} с] {text}")
            notes.append(f"с {reached:g} с — меньшей моделью {name}, возможны ошибки")
            reached, total = ответ["до"], ответ["секунд"]
        else:
            reason = {0: "текст пуст", TIMED_OUT: "срок вышел"}.get(код) or last_line(ответ)
            notes.append(f"повтор моделью {name}: {reason}")
    tail = "".join(f"; {note}" for note in notes)
    if not text:
        return 2, f"расшифровка не уложилась в {limit} с{tail}"
    return 0, (f"[расшифровано {reached:g} с из {total:g} с, срок {limit} с вышел{tail}; "
               f"остальное — в аудио] {text}")


def whisper_text(путь: str, head: dict) -> tuple[int, str]:
    """Расшифровка whisper. head — разобранное до него: whisper берёт звук с этого места."""
    код, ответ = прогнать(путь, vad=True, start=head["до"])
    if isinstance(ответ, str) or код == 0 and not ответ["текст"]:
        if head["текст"]:
            return 0, f"[расшифровано {head['до']:g} с из {head['секунд']:g} с; остальное — в аудио] {head['текст']}"
    if isinstance(ответ, str):
        return код, ответ
    ответ = {**ответ, "текст": f"{head['текст']} {ответ['текст']}".strip(), "до": max(head["до"], ответ["до"]),
             "секунд": ответ["секунд"] or head["секунд"]}
    if код == TIMED_OUT:
        return after_timeout(путь, ответ)
    if not ответ["текст"]:
        # Пустая расшифровка — не успех: владелец сказал что-то, а мы молчим.
        return 2, f"расшифровка пуста ({ответ.get('секунд')} с аудио) — тишина или чужой язык"
    return 0, ответ["текст"]


def failure_reason(код: int, ответ: dict | str) -> str:
    """Почему основная модель не довела дело до текста."""
    if код == TIMED_OUT:
        return f"не уложилась в {ответ['срок']} с, разобрано {ответ['до']:g} с"
    return last_line(ответ) if isinstance(ответ, str) else "не услышала слов"


def расшифровать(путь: str) -> tuple[int, str, str]:
    """(код возврата, текст либо причина отказа, служебная пометка смене)."""
    if not os.path.exists(путь):
        return 2, f"файла нет: {путь}", ""
    if not with_recognizer():
        return *whisper_text(путь, join_segments("")), ""
    код, ответ, notes = at_engine(lambda: recognized(путь), lambda why: (2, why, []))
    heard = isinstance(ответ, dict) and bool(ответ["текст"])
    if код == 0 and heard:
        return 0, ответ["текст"], "; ".join([f"расшифровал {RECOGNIZER_NAME}", *notes])
    reason = f"{RECOGNIZER_NAME} не справилась: {failure_reason(код, ответ)}"
    # Слов нет — whisper слушает звук с начала.
    код, текст = whisper_text(путь, ответ if heard else join_segments(""))
    return код, текст, "; ".join([f"расшифровал whisper {МОДЕЛЬ}", reason, *notes])


def самотест() -> int:
    """Проверяет контур на СВОЁМ файле: синтезировать речь нечем, поэтому
    доказательство — что контур установлен и отвечает на настоящем аудио."""
    ok = True
    код, ответ, _ = расшифровать("/заведомо/нет/такого.oga")
    if код == 2 and "файла нет" in ответ:
        print("  ок    БОЛЬНОЙ СЛУЧАЙ: файла нет — отказ, а не молчание")
    else:
        print(f"  ПЛОХО файла нет: код {код}, ответ {ответ[:80]}"); ok = False
    if os.path.exists(PYTHON):
        print(f"  ок    контур установлен: {PYTHON}")
    else:
        print(f"  ПЛОХО контура нет: {PYTHON} отсутствует — голосовые расшифровать нечем"); ok = False
    код, ответ = модель("кэш")
    if код == 0:
        print(f"  ок    модель {МОДЕЛЬ} в кэше: {ответ}")
    else:
        print(f"  ПЛОХО модели {МОДЕЛЬ} нет в кэше — скачать: transcribe_voice.py --fetch-model ({ответ[-200:]})")
        ok = False
    if with_recognizer():
        problem = at_engine(lambda: speech_model.problem(VOICE_DIR), str)
        print(f"  ПЛОХО {RECOGNIZER_NAME} включена, но не готова: {problem}" if problem
              else f"  ок    {RECOGNIZER_NAME} готова: {speech_model.folder(VOICE_DIR)}")
        ok = ok and not problem
    if ok:
        ok = пробный_звук()
    print("САМОТЕСТ %s: 4 пути, первым — больной случай"
          % ("ПРОЙДЕН" if ok else "ПРОВАЛЕН"))
    return 0 if ok else 1


def пробный_звук() -> bool:
    """Расшифровка трёх секунд тона под пределом памяти вызвавшего: память берут
    модель и кодировщик, а не речь. VAD выключен — иначе тон вырезается целиком и
    кодировщик не работает."""
    import resource
    import tempfile
    import wave
    мягкий = resource.getrlimit(resource.RLIMIT_AS)[0]
    предел = "без предела" if мягкий == resource.RLIM_INFINITY else f"под пределом {мягкий // 1024} КБ"
    with tempfile.TemporaryDirectory(prefix="harness-voice-selftest-") as d:
        путь = os.path.join(d, "тон.wav")
        with wave.open(путь, "wb") as w:
            w.setnchannels(1); w.setsampwidth(2); w.setframerate(16000)
            w.writeframes(b"".join(int(8000 * ((i // 18) % 2 * 2 - 1)).to_bytes(2, "little", signed=True)
                                   for i in range(16000 * 3)))
        код, ответ = прогнать(путь, vad=False)
        if код == 0 and with_recognizer():
            код, ответ = recognize(путь, vad=False)
    if код == 0:
        print(f"  ок    пробный звук расшифрован {предел}")
        return True
    print(f"  ПЛОХО расшифровка пробного звука {предел}: {str(ответ)[-200:]}")
    return False


def fetch_models(spare_only: bool) -> int:
    """Whisper нужен всегда: он запасной. Без GigaAM голосовые идут на нём, поэтому её отказ — не отказ команды.
    spare_only — перед голосовым: медленный источник GigaAM держал бы его до получаса."""
    код, ответ = модель("скачать")
    print(ответ)
    if код == 0:
        fetch_fallback()
    if spare_only or not with_recognizer():
        return код
    if problem := at_engine(lambda: speech_model.fetch(VOICE_DIR, setting("VOICE_MODEL_URL")), str):
        print(f"{RECOGNIZER_NAME} не готова: {problem}; работает whisper {МОДЕЛЬ}")
        return код
    print(f"{RECOGNIZER_NAME} готова: {speech_model.folder(VOICE_DIR)}")
    return 0


def main() -> int:
    if "--selftest" in sys.argv:
        return самотест()
    if "--fetch-model" in sys.argv:
        return fetch_models(spare_only="whisper" in sys.argv[2:])
    if len(sys.argv) < 2:
        print("укажите путь к файлу голосового (.oga/.ogg/.mp3/.m4a/.wav)")
        return 2
    код, ответ, note = расшифровать(sys.argv[1])
    print(ответ)
    if sys.argv[2:3] == ["--note-file"] and len(sys.argv) > 3:
        with open(sys.argv[3], "w", encoding="utf-8") as out:
            out.write(note)
    return код


if __name__ == "__main__":
    sys.exit(main())
