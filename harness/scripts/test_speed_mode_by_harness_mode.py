#!/usr/bin/env python3
"""Проба одного переключателя режима, часть Б: скорость — от режима и нагрузки.

Решение владельца 18.12: «скорость считать от нагрузки сервера сама». Контракт управляющего
(журнал решений задачи):
  • SPEED_MODE не читается; speed-modes.yaml → потолок_по_режиму
    {хакатон: ultra, обычный: ultra, экономный: slow};
  • судья берёт ступень по HARNESS_MODE (harness.conf) и опускает её блокером «мощность»,
    который действует (действует: да в живых данных).

Стенд — Stand пробы test_speed_mode.py: свой mktemp, свой harness.conf, каталог вместо /proc
(дверь SPEED_PROC_DIR), свои данные (SPEED_MODE_DATA) — копия блока спеки плюс
потолок_по_режиму. В конфиге стенда SPEED_MODE нет, кроме случая-приманки.

    python3 scripts/test_speed_mode_by_harness_mode.py     # 0 — всё зелёное, 1 — есть провал
"""
import sys
from pathlib import Path

import yaml

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import test_speed_mode as base                             # noqa: E402

CEILINGS = {"хакатон": "ultra", "обычный": "ultra", "экономный": "slow"}
PATCH = {"потолок_по_режиму": CEILINGS}
STRIP = ("HARNESS_MODE",)

results = []


def check(name: str, ok, detail="") -> None:
    results.append((name, bool(ok)))
    print(f"  {'ок   ' if ok else 'ПРОВАЛ'} {name}" + ("" if ok else f" — {detail}"), flush=True)


class Stand(base.Stand):
    """Стенд судьи с режимом харнеса вместо SPEED_MODE."""

    def __init__(self, harness_mode: str, cards, speed_bait: str = ""):
        super().__init__("medium", cards, data_patch=PATCH)
        self.conf.pop("SPEED_MODE", None)
        self.conf["HARNESS_MODE"] = harness_mode
        if speed_bait:
            self.conf["SPEED_MODE"] = speed_bait
        self.write_conf()

    def env(self) -> dict:
        env = super().env()
        for key in STRIP:
            env.pop(key, None)
        return env


def eff(st: dict):
    return st.get("эффективный")


def live_data():
    data = yaml.safe_load(base.LIVE_DATA.read_text(encoding="utf-8")) or {}
    check("Б1 живые данные: потолок_по_режиму = {хакатон: ultra, обычный: ultra, экономный: slow}",
          data.get("потолок_по_режиму") == CEILINGS, data.get("потолок_по_режиму"))
    power = (data.get("блокеры") or {}).get("мощность") or {}
    check("Б2 живые данные: блокер «мощность» действует (не «действует: нет»)",
          power.get("действует", "да") != "нет", power.get("действует"))


def economy_one():
    with Stand("экономный", base.cards("w", 10, "wip") + base.cards("p", 2)) as s:
        s.warm_up(base.BASE)
        st = s.measure(base.BASE)
        check("Б3 HARNESS_MODE=экономный — потолок 1 задача", eff(st) == 1, eff(st))
    with Stand("экономный", base.cards("w", 10, "wip") + base.cards("p", 2), speed_bait="ultra") as s:
        s.warm_up(base.BASE)
        st = s.measure(base.BASE)
        check("Б4 SPEED_MODE=ultra в конфиге не читается: экономный — всё равно 1", eff(st) == 1, eff(st))


def normal_ultra():
    for mode in ("обычный", "хакатон"):
        with Stand(mode, base.cards("w", 10, "wip") + base.cards("p", 2)) as s:
            s.busy_pct = 30
            s.warm_up(base.BASE)
            st = s.measure(base.BASE)
            check(f"Б5 HARNESS_MODE={mode}, CPU 30 % — ultra: 10 задач", eff(st) == 10, eff(st))


def busy_steps_down():
    with Stand("обычный", base.cards("w", 10, "wip") + base.cards("p", 2)) as s:
        s.busy_pct = 97
        s.warm_up(base.BASE)
        s.measure(base.BASE)
        st = s.measure(base.BASE + 12 * base.MIN)
        check(f"Б6 обычный, CPU 97 % > CPU_BUSY_MAX_PCT {base.CPU_BUSY_MAX} 10 мин — ступень вниз: 5",
              eff(st) == 5 and base.power_ceiling(st) == 5, (eff(st), base.power_ceiling(st)))


def main() -> int:
    for group in (live_data, economy_one, normal_ultra, busy_steps_down):
        print(f"[{group.__name__}]", flush=True)
        try:
            group()
        except Exception as exc:  # noqa: BLE001 — группа краснеет с причиной, проба идёт дальше
            check(f"{group.__name__}: дошла до конца", False, f"{type(exc).__name__}: {exc}")
    failed = [n for n, ok in results if not ok]
    print(f"ОДИН РЕЖИМ Б: {len(results) - len(failed)} ок, {len(failed)} провал из {len(results)}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
