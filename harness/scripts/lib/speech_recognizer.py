"""Расшифровка одного звука моделью GigaAM через onnxruntime, без torch.

    <venv>/bin/python speech_recognizer.py <звук> <каталог модели> <потоков> <1 — куски без речи пропускать | 0>

Зовёт transcribe_voice.py в venv голосовых: numpy, onnxruntime и чтение звука там уже есть вместе с
faster-whisper. Печатает те же строки JSON, что и работа whisper: сперва {"секунд"}, затем по
отрезку {"текст", "от", "до"}, чтобы вышедший срок не отнимал готовое. Пустой текст куска тоже печатается: речь в нём
есть, и его перечитает whisper.

Каталог модели: encoder.onnx, decoder.onnx, vad.onnx, vocab.json (опись — harness/config/voice-model.json).
Числа признаков — из настроек модели v4: 64 полосы мел, окно 320, шаг 160, без дополнения краёв.
"""
import json
import sys
from pathlib import Path

import numpy as np
from speech_chunks import RATE, chunks

WINDOW, HOP, MELS = 320, 160, 64
# Окно VAD — 10 с, в кадрах признаков.
VAD_WINDOW = 1000


def mel_filters() -> np.ndarray:
    """Треугольные фильтры по шкале HTK, как у torchaudio: (бины спектра, полосы)."""
    top = 2595 * np.log10(1 + RATE / 2 / 700)
    edges = 700 * (10 ** (np.linspace(0, top, MELS + 2) / 2595) - 1)
    bins = np.linspace(0, RATE / 2, WINDOW // 2 + 1)[:, None]
    width = np.diff(edges)
    rising = (bins - edges[:-2]) / width[:-1]
    falling = (edges[2:] - bins) / width[1:]
    return np.maximum(0, np.minimum(rising, falling)).astype(np.float32)


def features(audio: np.ndarray) -> np.ndarray:
    """Логарифм мел-спектра: (1, полосы, кадры)."""
    if len(audio) < WINDOW:
        audio = np.pad(audio, (0, WINDOW - len(audio)))
    frames = np.lib.stride_tricks.sliding_window_view(audio, WINDOW)[::HOP]
    hann = (0.5 - 0.5 * np.cos(2 * np.pi * np.arange(WINDOW) / WINDOW)).astype(np.float32)
    power = np.abs(np.fft.rfft(frames * hann, axis=1)) ** 2
    return np.log(np.clip(power @ mel_filters(), 1e-9, 1e9)).T[None].astype(np.float32)


def run(session, *values) -> list:
    return session.run(None, {node.name: value for node, value in zip(session.get_inputs(), values)})


def speech_probs(vad, audio: np.ndarray) -> np.ndarray:
    """Вероятность речи на каждом шаге 0,04 с. Признаки считаются по окну: на часовой записи целиком они
    не уместились бы в предел памяти."""
    parts = []
    for start in range(0, max(1, len(audio) - WINDOW + 1), VAD_WINDOW * HOP):
        part = features(audio[start:start + (VAD_WINDOW - 1) * HOP + WINDOW])
        logits = run(vad, part, np.array([part.shape[2]], dtype=np.int64))[0][0]
        parts.append(1 / (1 + np.exp(-logits)))
    return np.concatenate(parts)


def decode(pieces: list[str], tokens: np.ndarray) -> str:
    return "".join(pieces[token] for token in tokens if token >= 0).replace("▁", " ").strip()


def main() -> None:
    import onnxruntime
    from faster_whisper import decode_audio
    source, folder, threads, skip_silence = sys.argv[1], Path(sys.argv[2]), int(sys.argv[3]), sys.argv[4] == "1"
    options = onnxruntime.SessionOptions()
    options.intra_op_num_threads = threads
    options.inter_op_num_threads = 1
    # Без общего запаса памяти: он растёт под самый длинный кусок и упирается в предел обработчика.
    options.enable_cpu_mem_arena = False
    # Потоки не крутятся вхолостую в ожидании соседа: на занятой машине это сжигает больше, чем сам счёт.
    options.add_session_config_entry("session.intra_op.allow_spinning", "0")

    def load(name: str):
        return onnxruntime.InferenceSession(str(folder / name), options, providers=["CPUExecutionProvider"])

    audio = decode_audio(source)
    print(json.dumps({"секунд": round(len(audio) / RATE, 1)}), flush=True)
    pieces = json.loads((folder / "vocab.json").read_text(encoding="utf-8"))
    probs = speech_probs(load("vad.onnx"), audio)
    bounds = chunks((probs if skip_silence else np.ones_like(probs)).tolist(), len(audio))
    encoder, decoder = load("encoder.onnx"), load("decoder.onnx")
    for start, end in bounds:
        part = features(audio[start:end])
        lengths, projected = run(encoder, part, np.array([part.shape[2]], dtype=np.int64))
        # Голова 0 — с пунктуацией и заглавными, голова 1 — сырые слова.
        tokens = run(decoder, projected, lengths)[0][:, 0, 0]
        print(json.dumps({"текст": decode(pieces, tokens), "от": round(start / RATE, 1), "до": round(end / RATE, 1)},
                         ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
