#!/usr/bin/env python3
"""Проба второй модели голосовых (GigaAM): выбор модели, запасной whisper, скачивание, словарь, дроби, резка.

Настоящие модели и сеть не зовутся: venv стенда — обёртка системного python, которая вместо
speech_recognizer.py исполняет подделку, faster_whisper — подставной модуль. Скачивание идёт с file://.

    python3 scripts/test_speech_engine.py [--случай имя]
"""
import hashlib
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts" / "lib"))

FAILED, TOTAL = [], 0


def check(name: str, want, got) -> None:
    global TOTAL
    TOTAL += 1
    good = want == got
    print(f"  {'ок   ' if good else 'ПЛОХО'} {name}" + ("" if good else f": ждали {want!r}, вышло {got!r}"))
    if not good:
        FAILED.append(name)


FAKE_RECOGNIZER = r'''
import json, os, sys, time
stand = os.environ["PROBA_VOICE_STAND"]
open(os.path.join(stand, "calls"), "a").write("gigaam vad=" + sys.argv[4] + "\n")
def said(name):
    path = os.path.join(stand, name)
    return open(path, encoding="utf-8").read() if os.path.exists(path) else ""
if said("gigaam-crash"):
    sys.exit("onnxruntime: битая модель (проба)")
if said("gigaam-lines"):
    print(said("gigaam-lines"), flush=True)
    sys.exit(0)
print(json.dumps({"секунд": 3.0}), flush=True)
text = said("gigaam-text")
if text:
    print(json.dumps({"текст": text, "до": 1.0 if said("gigaam-hang") else 3.0}), flush=True)
if said("gigaam-hang"):
    time.sleep(300)
'''
FAKE_WHISPER = r'''
import os
from types import SimpleNamespace
stand = os.environ["PROBA_VOICE_STAND"]
def log(line):
    open(os.path.join(stand, "calls"), "a").write(line + "\n")
def download_model(name, local_files_only=False):
    folder = os.path.join(stand, "whisper-" + name)
    os.makedirs(folder, exist_ok=True)
    open(os.path.join(folder, "model.bin"), "w").close()
    return folder
def decode_audio(path):
    return range((90 if os.path.exists(os.path.join(stand, "gigaam-lines")) else 3) * 16000)
class WhisperModel:
    def __init__(self, name, device, compute_type):
        self.name = name
    def transcribe(self, path, language, vad_filter, **speed):
        start, end = (0, 3) if isinstance(path, str) else (path.start / 16000, path.stop / 16000)
        log(f"whisper {self.name} start={start:g} end={end:g}")
        if os.path.exists(os.path.join(stand, "whisper-crash")):
            raise RuntimeError("whisper упал (проба)")
        if os.path.exists(os.path.join(stand, "whisper-silent")):
            return [], SimpleNamespace(duration=end - start)
        return [SimpleNamespace(text="запасной диплой", end=end - start)], SimpleNamespace(duration=end - start)
'''


class Stand:
    """Свой каталог голосовых: venv-подделка, модель из четырёх мелких файлов, свой harness.conf."""

    def __init__(self, folder: str, ready: bool = True, url: str = "", engine: str = "gigaam", free_gb: str = ""):
        self.dir = Path(folder)
        (self.dir / "venv" / "bin").mkdir(parents=True)
        (self.dir / "fake" / "faster_whisper").mkdir(parents=True)
        (self.dir / "fake" / "faster_whisper" / "__init__.py").write_text(FAKE_WHISPER, encoding="utf-8")
        (self.dir / "recognizer.py").write_text(FAKE_RECOGNIZER, encoding="utf-8")
        python = self.dir / "venv" / "bin" / "python"
        python.write_text(f'#!/bin/sh\ncase "$1" in */speech_recognizer.py) shift; set -- "{self.dir}/recognizer.py" "$@" ;; esac\n'
                          f'PYTHONPATH="{self.dir}/fake" exec /usr/bin/python3 "$@"\n', encoding="utf-8")
        python.chmod(0o755)
        self.source = self.dir / "source"
        self.source.mkdir()
        files = {}
        for name in ("encoder.onnx", "decoder.onnx", "vad.onnx", "vocab.json"):
            (self.source / name).write_text(f"модель {name}", encoding="utf-8")
            files[name] = hashlib.sha256((self.source / name).read_bytes()).hexdigest()
        self.manifest = self.dir / "voice-model.json"
        self.manifest.write_text(json.dumps({"имя": "proba-int8", "файлы": files}), encoding="utf-8")
        self.model = self.dir / "models" / "proba-int8"
        if ready:
            self.model.mkdir(parents=True)
            for name in files:
                (self.model / name).write_bytes((self.source / name).read_bytes())
        self.conf = self.dir / "harness.conf"
        self.conf.write_text(f'VOICE_ENGINE="{engine}"\nVOICE_MODEL="small"\nVOICE_FALLBACK_MODEL=""\nVOICE_TRANSCRIBE_SEC="3"\n'
                             f'VOICE_MODEL_URL="{url}"\nVOICE_TERMS_LOCAL="{self.dir}/terms.local.txt"\n', encoding="utf-8")
        self.audio = self.dir / "voice.oga"
        self.audio.touch()
        self.env = {**os.environ, "PROBA_VOICE_STAND": folder, "VOICE_VENV": str(self.dir / "venv"),
                    "HARNESS_CONF": str(self.conf), "VOICE_MODEL_MANIFEST": str(self.manifest),
                    "VOICE_FREE_GB": free_gb}
        for key in ("VOICE_ENGINE", "VOICE_MODEL", "VOICE_MODEL_URL", "VOICE_TERMS_LOCAL"):
            self.env.pop(key, None)

    def put(self, name: str, text: str = "1") -> None:
        (self.dir / name).write_text(text, encoding="utf-8")

    def run(self, *args: str) -> tuple[int, str]:
        done = subprocess.run([sys.executable, str(ROOT / "scripts" / "transcribe_voice.py"), *args],
                              env=self.env, capture_output=True, text=True, timeout=120)
        return done.returncode, done.stdout.strip()

    def voice(self) -> tuple[int, str, str]:
        """(код, текст, служебная пометка) расшифровки."""
        note = self.dir / "note"
        note.write_text("", encoding="utf-8")
        code, text = self.run(str(self.audio), "--note-file", str(note))
        return code, text, note.read_text(encoding="utf-8").strip()

    def calls(self) -> str:
        path = self.dir / "calls"
        return path.read_text(encoding="utf-8").strip() if path.exists() else ""


def case_engine() -> None:
    with tempfile.TemporaryDirectory(prefix="proba-speech-") as d:
        s = Stand(d)
        s.put("gigaam-text", "Сделай диплой.")
        check("БОЛЬНОЙ: включена GigaAM — расшифровала она, whisper не зван", (0, "Сделай деплой.", "gigaam vad=1"),
              (*s.voice()[:2], s.calls()))
        check("пометка смене называет модель, в тексте владельца её нет", "расшифровал GigaAM", s.voice()[2])
        check("самотест с готовой GigaAM зелёный и гонит её без VAD", (0, True),
              (s.run("--selftest")[0], "gigaam vad=0" in s.calls()))
    with tempfile.TemporaryDirectory(prefix="proba-speech-") as d:
        s = Stand(d, engine="whisper")
        s.put("gigaam-text", "не звать")
        check("БОЛЬНОЙ: ключ whisper — всё как без GigaAM: словарь и пометка молчат", (0, "запасной диплой", ""), s.voice())


def case_fallback() -> None:
    with tempfile.TemporaryDirectory(prefix="proba-speech-") as d:
        s = Stand(d)
        s.put("gigaam-text", "текст"), s.put("gigaam-crash")
        code, text, note = s.voice()
        check("БОЛЬНОЙ: GigaAM упала — расшифровал whisper, его текст словарь не трогает", (0, "запасной диплой"), (code, text))
        check("причина отказа GigaAM — в пометке смене", True, "битая модель" in note and "whisper small" in note)
    with tempfile.TemporaryDirectory(prefix="proba-speech-") as d:
        s = Stand(d)
        check("GigaAM не услышала слов — звук проверяет whisper", (0, "запасной диплой"), s.voice()[:2])
    with tempfile.TemporaryDirectory(prefix="proba-speech-") as d:
        s = Stand(d)
        s.put("gigaam-text", "начало"), s.put("gigaam-hang")
        code, text, note = s.voice()
        check("БОЛЬНОЙ: срок GigaAM вышел — её часть цела, остаток с той же секунды взял whisper",
              (0, "начало запасной диплой", True), (code, text, "whisper small start=1" in s.calls()))
        s.put("whisper-silent")
        check("БОЛЬНОЙ: срок вышел, а whisper в остатке слов не нашёл — обрыв назван владельцу",
              (0, "[расшифровано 1 с из 3 с; остальное — в аудио] начало"), s.voice()[:2])
        s.put("whisper-crash")
        code, text, _ = s.voice()
        check("упал и whisper — разобранная часть отдана, обрыв назван", (0, True),
              (code, text.startswith("[расшифровано 1 с из 3 с") and text.endswith("начало")))
    with tempfile.TemporaryDirectory(prefix="proba-speech-") as d:
        s = Stand(d, ready=False)
        code, text, note = s.voice()
        check("БОЛЬНОЙ: файла модели нет — whisper, причина в пометке", (0, "запасной диплой", True),
              (code, text, "encoder.onnx" in note))
        check("нет файла — самотест красный: включённая модель не готова", 1, s.run("--selftest")[0])
    with tempfile.TemporaryDirectory(prefix="proba-speech-") as d:
        s = Stand(d)
        s.put("gigaam-text", "не звать")
        (s.model / "encoder.onnx").write_text("подмена", encoding="utf-8")
        code, text, note = s.voice()
        check("БОЛЬНОЙ: sha256 не сошёлся — модель не запущена, whisper", (0, "запасной диплой", True, False),
              (code, text, "sha256" in note, "gigaam" in s.calls()))


def case_boundary() -> None:
    def whisper_took(s: Stand) -> tuple[int, str, bool]:
        code, text, note = s.voice()
        return code, text, "GigaAM не справилась: " in note

    with tempfile.TemporaryDirectory(prefix="proba-speech-") as d:
        s = Stand(d)
        s.manifest.unlink()
        check("БОЛЬНОЙ: описи модели нет — расшифровал whisper, причина в пометке", (0, "запасной диплой", True), whisper_took(s))
        code, out = s.run("--fetch-model")
        check("описи нет — --fetch-model не отказ, работает whisper", (0, True), (code, "работает whisper" in out))
        code, out = s.run("--selftest")
        check("описи нет — самотест красный и называет причину", (1, True), (code, "не готова: FileNotFoundError" in out))
    if os.geteuid():
        with tempfile.TemporaryDirectory(prefix="proba-speech-") as d:
            s = Stand(d)
            (s.model / "encoder.onnx").chmod(0)
            check("БОЛЬНОЙ: файл модели не читается — расшифровал whisper", (0, "запасной диплой", True), whisper_took(s))
    with tempfile.TemporaryDirectory(prefix="proba-speech-") as d:
        s = Stand(d, ready=False, url="http://127.0.0.1:9/a b")
        code, out = s.run("--fetch-model")
        check("БОЛЬНОЙ: негодный адрес — --fetch-model не отказ, работает whisper", (0, True), (code, "работает whisper" in out))
    with tempfile.TemporaryDirectory(prefix="proba-speech-") as d:
        s = Stand(d, ready=False, url=f"file://{d}/source")
        s.put("models")
        code, out = s.run("--fetch-model")
        check("каталог модели не создать — --fetch-model не отказ, работает whisper", (0, True), (code, "работает whisper" in out))


def case_gap() -> None:
    def lines(*texts: str) -> str:
        rows = [{"секунд": 90.0}] + [{"текст": t, "от": 30.0 * i, "до": 30.0 * (i + 1)} for i, t in enumerate(texts)]
        return "\n".join(json.dumps(row, ensure_ascii=False) for row in rows)

    with tempfile.TemporaryDirectory(prefix="proba-speech-") as d:
        s = Stand(d)
        s.put("gigaam-lines", lines("начало диплой", "", "конец"))
        code, text, note = s.voice()
        check("БОЛЬНОЙ: пустой кусок с речью перечитал whisper, его текст на своём месте",
              (0, "начало деплой запасной диплой конец", True), (code, text, "whisper small start=30 end=60" in s.calls()))
        check("о перечитанном куске смена знает", True, "с 30 по 60 с" in note and "whisper small" in note)
        s.put("whisper-silent")
        code, text, note = s.voice()
        check("БОЛЬНОЙ: пуст и whisper — владелец видит, сколько секунд не разобрано",
              (0, "начало деплой [неразборчиво, 30 с] конец", True), (code, text, "с 30 по 60 с" in note))
        s.put("gigaam-lines", lines("начало", "", ""))
        check("соседние пустые куски — один промежуток", "начало [неразборчиво, 60 с]", s.voice()[1])


def case_fetch() -> None:
    with tempfile.TemporaryDirectory(prefix="proba-speech-") as d:
        s = Stand(d, ready=False, url=f"file://{d}/source")
        s.put("gigaam-text", "готово")
        check("БОЛЬНОЙ: --fetch-model кладёт сверенные файлы", (0, ["decoder.onnx", "encoder.onnx", "vad.onnx", "vocab.json"]),
              (s.run("--fetch-model")[0], sorted(p.name for p in s.model.glob("*"))))
        check("после скачивания расшифровывает GigaAM", "готово", s.voice()[1])
    with tempfile.TemporaryDirectory(prefix="proba-speech-") as d:
        s = Stand(d, ready=False, url=f"file://{d}/source")
        check("БОЛЬНОЙ: перед голосовым берётся только whisper — GigaAM не качается", (0, False),
              (s.run("--fetch-model", "whisper")[0], s.model.exists()))
        check("расшифровка модель не качает", ("запасной диплой", False), (s.voice()[1], s.model.exists()))
    with tempfile.TemporaryDirectory(prefix="proba-speech-") as d:
        s = Stand(d, ready=False, url=f"file://{d}/source")
        (s.source / "encoder.onnx").write_text("чужое", encoding="utf-8")
        code, out = s.run("--fetch-model")
        check("БОЛЬНОЙ: скачан не тот файл — не положен, голосовые на whisper", (0, True, False),
              (code, "sha256" in out and "работает whisper" in out, (s.model / "encoder.onnx").exists()))
    with tempfile.TemporaryDirectory(prefix="proba-speech-") as d:
        s = Stand(d, ready=False)
        code, out = s.run("--fetch-model")
        check("источник пуст и файла нет — сказано, код 0", (0, True), (code, "VOICE_MODEL_URL" in out))
    with tempfile.TemporaryDirectory(prefix="proba-speech-") as d:
        s = Stand(d, ready=False, url=f"file://{d}/source", free_gb="4.9")
        code, out = s.run("--fetch-model")
        check("БОЛЬНОЙ: свободно меньше 5 ГБ — не качаем, голосовые на whisper", (0, True, False),
              (code, "свободно 4.9 ГБ" in out, s.model.exists()))
        check("тесный диск назван и в пометке расшифровки", True, "свободно 4.9 ГБ" in s.voice()[2])


def case_terms() -> None:
    import speech_terms
    package, _ = speech_terms.load("")
    for said, want in (("Диплой упал, скрипт диплоя цел", "Деплой упал, скрипт деплоя цел"),
                       ("добавлю твой сс-ключ", "добавлю твой SSH-ключ"),
                       ("опишечник скину", "айпишник скину"),
                       ("это гид хап", "это GitHub"),
                       ("харнес кодинг и эрист црм", "project и sample-23"),
                       ("клод опус", "Claude Opus"), ("гига ам", "GigaAM"), ("доккер", "докер"), ("рилиз", "релиз")):
        check(f"словарь: «{said}»", want, speech_terms.fix(said, package))
    for said in ("дипломат и диплом", "гид по городу", "великий опус", "недиплой", "релиз и докер"):
        check(f"словарь не трогает: «{said}»", said, speech_terms.fix(said, package))
    with tempfile.TemporaryDirectory(prefix="proba-speech-") as d:
        local = Path(d) / "terms.local.txt"
        local.write_text("# своё\nКарта = корта\nдиплой = диплой\n", encoding="utf-8")
        check("слой копии дополняет словарь и снимает правку пакета", "Карта и диплой",
              speech_terms.fix("корта и диплой", speech_terms.load(str(local))[0]))
        check("имя латиницей в начале фразы заглавной не получает", "sample-23 упал", speech_terms.fix("Эрист црм упал", package))
    with tempfile.TemporaryDirectory(prefix="proba-speech-") as d:
        s = Stand(d)
        s.put("gigaam-text", "диплой")
        (s.dir / "terms.local.txt").write_bytes("Карта = корта".encode("cp1251"))
        code, text, note = s.voice()
        check("БОЛЬНОЙ: словарь копии не читается — расшифровка цела, словарь пакета действует, смене сказано",
              (0, "деплой", True), (code, text, "terms.local.txt" in note))


def case_numbers() -> None:
    with tempfile.TemporaryDirectory(prefix="proba-speech-") as d:
        s = Stand(d)
        for said in ("Сделай 3 и 7 пункта плана", "Рост 1 и 8 процента"):
            s.put("gigaam-text", said)
            _, text, note = s.voice()
            check(f"БОЛЬНОЙ: число не правится, смене сказано сверить: «{said}»", (said, True), (text, "сверить" in note))
        s.put("gigaam-text", "Занято 8 ядер")
        check("без сомнительных чисел пометка о них молчит", False, "сверить" in s.voice()[2])


def case_chunks() -> None:
    from speech_chunks import STEP_SAMPLES, chunks
    second = 25
    probs = [0.9] * (70 * second)
    for at in (20, 45):
        probs[at * second:at * second + 12] = [0.01] * 12
    total = len(probs) * STEP_SAMPLES + 77
    bounds = chunks(probs, total)
    check("БОЛЬНОЙ: куски идут встык от начала до конца — ни один отсчёт не выпал", (0, total, True),
          (bounds[0][0], bounds[-1][1], all(a[1] == b[0] for a, b in zip(bounds, bounds[1:]))))
    check("разрезы — внутри пауз на 20-й и 45-й секунде", [True, True],
          [at <= bounds[i][1] / 16000 <= at + 0.5 for i, at in enumerate((20, 45))])
    check("кусок не длиннее 30 с", True, all(b - a <= 30 * 16000 for a, b in bounds))
    check("короткая запись — одним куском", [(0, 16000 * 5)], chunks([0.9] * 125, 16000 * 5))
    check("тишина модель не зовёт", [], chunks([0.01] * 125, 16000 * 5))


CASES = {"модель": case_engine, "запасной": case_fallback, "граница": case_boundary, "пусто": case_gap, "скачивание": case_fetch,
         "словарь": case_terms, "числа": case_numbers, "резка": case_chunks}


def main() -> int:
    only = sys.argv[2] if sys.argv[1:2] == ["--случай"] and len(sys.argv) > 2 else ""
    if only and only not in CASES:
        print(f"неизвестный случай «{only}»: {', '.join(CASES)}")
        return 1
    for name, case in CASES.items():
        if only in ("", name):
            print(f"— {name}")
            try:
                case()
            except Exception as error:                         # noqa: BLE001
                check(f"случай «{name}» дошёл до конца", "дошёл", f"{type(error).__name__}: {error}")
    print(f"ПРОБА {'КРАСНАЯ' if FAILED else 'ЗЕЛЁНАЯ'}: падений {len(FAILED)} из {TOTAL}")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
