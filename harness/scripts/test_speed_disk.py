#!/usr/bin/env python3
"""Проба судьи скорости: предел по диску и ответ смены «не беру».

  disk_limit    диск выше порога: начатое идёт, новых сторож не просит и говорит почему; память и авария ни при чём;
  decline_door  --не-беру с причиной и сроком: до срока сторож молчит, после спрашивает, дольше суток не принимает;
  decline_chain отказы подряд считаются одним: вместе не дольше суток.

Стенд — из test_speed_mode.py: свои замер, карта, журналы и состояние.

    python3 scripts/test_speed_disk.py [--случай <имя>]
"""
import datetime as dt
import sys
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_speed_mode as speed  # noqa: E402
from test_speed_mode import BASE, LIVE_DATA, MIN, Stand, blockers, cards, check, epoch, gauge, iso  # noqa: E402


def disk_limit():
    """Диск — свой предел: действует и при выключенной аварии, держит начатое, новых не просит и говорит почему."""
    muted = {"блокеры.авария.действует": "нет"}
    with Stand("ultra", cards("w", 2, "wip") + cards("p", 5), data_patch=muted) as s:
        s.disk_pct = 56          # начатых 2 и готовых 5 — могу 7
        st = s.measure(BASE)
        out = s.warden(0, BASE)
        check("диск 56 % — предела нет, взять просит", gauge(st, "диск_pct") == 56 and "диск" not in blockers(st)
              and st.get("эффективный") == 7 and out.startswith("недобор\t"), (blockers(st), st.get("эффективный"), out))
        s.disk_pct = 95
        st = s.measure(BASE + 2 * MIN)
        out = s.warden(0, BASE + 2 * MIN)
        check("диск 95 % — эффективный равен начатому, не 1 и не 0", st.get("эффективный") == len(st["в_работе"]) > 0,
              (st.get("эффективный"), st["в_работе"]))
        check("диск 95 % — сторож молчит и называет диск с числом и порогом",
              out.startswith("молчу\t") and "диск занят на 95 %" in out and "порог 90" in out, out)
        check("диск 95 % — аварии нет ни в действующих, ни в выключенных",
              "авария" not in blockers(st) | set(st.get("не_действуют") or {}), st.get("не_действуют"))
        s.disk_pct = 85
        st = s.measure(BASE + 4 * MIN)
        check("диск ниже порога 2 мин — предел ещё держится", "диск" in blockers(st), blockers(st))
        s.measure(BASE + 20 * MIN)
        st = s.measure(BASE + 24 * MIN)
        check("диск ниже порога 20 мин — предел снят, просит снова",
              "диск" not in blockers(st) and s.warden(0, BASE + 24 * MIN).startswith("недобор\t"), blockers(st))
    check("в данных харнеса предел по диску включён и от аварии не зависит",
          acting_disk_limit(), "блокеры.диск")


def acting_disk_limit() -> bool:
    shipped = yaml.safe_load(LIVE_DATA.read_text(encoding="utf-8"))["блокеры"]
    return (shipped.get("диск") or {}).get("действует", "да") != "нет" and "диск" in shipped and "диска_выше_pct" not in shipped["авария"]


def decline_door():
    """Дверь «не беру»: до срока сторож молчит с причиной, после — спрашивает снова; срок не дольше суток."""
    def decline(s, why, until, at=BASE):
        return s.run("--не-беру", why, "--до", until, at=at)

    with Stand("ultra", cards("w", 1, "wip") + cards("p", 5)) as s:
        s.measure(BASE)
        check("до отказа сторож просит взять", s.warden(0, BASE).startswith("недобор\t"), s.warden(0, BASE))
        done = decline(s, "утром выкат,\nместо\tнужно ему", iso(BASE + 60 * MIN))
        check("отказ принят", done.returncode == 0, done.stderr[-300:])
        out = s.warden(0, BASE + 1 * MIN)
        check("до срока — «отказ» одной строкой, с причиной", out.startswith("отказ\t") and out.count("\t") == 1
              and "утром выкат, место нужно ему" in out, out)
        rows = [r["data"] for r in s.events("speed.declined")]
        check("причина и срок в журнале", len(rows) == 1 and "выкат" in rows[0]["причина"]
              and rows[0]["до"] == iso(BASE + 60 * MIN), rows)
        s.measure(BASE + 60 * MIN)
        out = s.warden(0, BASE + 60 * MIN)
        check("срок вышел — просит снова", out.startswith("недобор\t"), out)
    with Stand("ultra", cards("w", 1, "wip") + cards("p", 5)) as s:
        s.measure(BASE)
        for name, why, until in (("дольше суток", "п", iso(BASE + 24 * 60 * MIN + 60)), ("срок прошёл", "п", iso(BASE)),
                                 ("не время", "п", "вечером"), ("часов 25", "п", "25:00"), ("причины нет", "  ", iso(BASE + 600))):
            done = decline(s, why, until)
            check(f"{name} — код 1, сторож просит дальше", done.returncode == 1 and bool(done.stderr.strip())
                  and s.warden(0, BASE).startswith("недобор\t"), (done.returncode, done.stderr[-200:]))
        check("непринятый отказ в журнал не пишется", s.events("speed.declined") == [], s.events("speed.declined"))
        clock = dt.datetime.fromtimestamp(BASE - 60 * MIN).strftime("%H:%M")
        done = decline(s, "ночь", clock)
        rows = [r["data"] for r in s.events("speed.declined")]
        left = (epoch(rows[0]["до"]) - BASE) / 3600 if rows else None
        check("ЧЧ:ММ, которое сегодня прошло, — завтрашнее", done.returncode == 0 and left is not None and 22.9 < left <= 23,
              (done.stderr[-200:], left))


def decline_chain():
    """Отказы подряд — один отказ: вместе они не дольше суток, дальше сторож обязан успеть спросить."""
    hour = 60 * MIN
    with Stand("ultra", cards("w", 1, "wip") + cards("p", 5)) as s:
        def decline(at, until):
            return s.run("--не-беру", "место", "--до", iso(until), at=at).returncode

        check("первый отказ на 20 ч принят", decline(BASE, BASE + 20 * hour) == 0)
        check("БОЛЬНОЙ: продление за сутки от первого отказа не принято", decline(BASE + 19 * hour, BASE + 30 * hour) == 1)
        check("продление в пределах суток принято", decline(BASE + 19 * hour, BASE + 24 * hour) == 0)
        check("БОЛЬНОЙ: сразу после срока новый отказ не принят", decline(BASE + 24 * hour + MIN, BASE + 26 * hour) == 1)
        s.measure(BASE + 24 * hour + MIN)
        out = s.warden(0, BASE + 24 * hour + MIN)
        check("после суток сторож спрашивает", out.startswith("недобор\t"), out)
        check("час спрошен — отказ снова возможен", decline(BASE + 25 * hour + MIN, BASE + 27 * hour) == 0)


if __name__ == "__main__":
    speed.CASES[:] = [disk_limit, decline_door, decline_chain]
    sys.exit(speed.main(sys.argv[1:]))
