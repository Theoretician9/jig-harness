"""Резка записи на куски для модели GigaAM: по паузам и встык."""
from itertools import accumulate

RATE = 16000
# Шаг вероятности речи у VAD модели — 0,04 с.
STEP_SAMPLES = 640
STEPS_PER_SEC = RATE // STEP_SAMPLES
# Модель обучена на кусках до 30 с; раньше 10 с не режем: короткому куску не хватает смысла вокруг слова.
CHUNK_MAX_SEC, CHUNK_MIN_SEC = 30, 10
# Тише этого во всём куске — речи нет, и модель не зовётся.
SPEECH_PROB = 0.35
# Разрез ищем по средней на 0,36 с: нужна пауза, а не смычка согласной.
SMOOTH_SIDE = 4


def smoothed(probs: list[float]) -> list[float]:
    sums = [0.0, *accumulate(probs)]
    last = len(probs)
    edges = ((max(0, i - SMOOTH_SIDE), min(last, i + SMOOTH_SIDE + 1)) for i in range(last))
    return [(sums[b] - sums[a]) / (b - a) for a, b in edges]


def chunks(probs: list[float], total: int) -> list[tuple[int, int]]:
    """Границы кусков в отсчётах. Куски идут встык: ни один отсчёт звука не выпадает, разрез — в самой
    тихой точке между 10-й и 30-й секундой куска. Куски без речи не отдаются."""
    quiet = smoothed(probs)
    edges = [0]
    while total - edges[-1] * STEP_SAMPLES > CHUNK_MAX_SEC * RATE:
        window = range(edges[-1] + CHUNK_MIN_SEC * STEPS_PER_SEC,
                       min(len(quiet), edges[-1] + CHUNK_MAX_SEC * STEPS_PER_SEC))
        edges.append(min(window, key=quiet.__getitem__))
    bounds = [edge * STEP_SAMPLES for edge in edges] + [total]
    return [(a, b) for a, b in zip(bounds, bounds[1:])
            if max(probs[a // STEP_SAMPLES:b // STEP_SAMPLES + 1], default=0) >= SPEECH_PROB]
