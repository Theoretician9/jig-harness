#!/usr/bin/env python3
"""Проба режима «только падения» сторожа меток (`--по-падениям`).

Зачем. Cron копии зовёт `heartbeat-watch.sh --по-падениям` каждые 15 минут
(процесс heartbeat-failures). Сторож без режима флаг молча пропускал и шёл
суточной веткой: владельцу полная сводка каждые 15 минут, метка
heartbeat-failures не писалась.

  F1 — падений нет: дверь канала не зовётся, метка heartbeat-failures есть;
  F2 — одна служба мертва: одно сообщение, имя в нём;
  F3 — то же падение второй раз: не отправлено, метка обновлена;
  F4 — падение изменилось (вторая служба): отправлено снова;
  F5 — выздоровление и то же падение снова: отправлено снова;
  F6 — английский синоним `--failures-only` ведёт себя так же;
  F7 — незнакомый флаг: отказ без отправки (не суточная сводка);
  F8 — без флага: суточная сводка как раньше, метка heartbeat-watch.
  F9 — дверь отказала: прогон красный, метки нет, падение не записано
       отправленным — следующий прогон шлёт его снова.

Стенд — временный каталог; дерево кода, паспорт и дверь-заглушка — из
test_heartbeat_watch_alerts (дверь пишет каждый зов в файл стенда).

    python3 scripts/test_heartbeat_watch_failures.py
Код возврата: 0 — все пути прошли; 1 — есть упавший.
"""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_heartbeat_watch_alerts as stand_kit  # noqa: E402

OLD = 1_700_000_000
SEP = "---зов-двери---"
paths = failures = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global paths, failures
    paths += 1
    if ok:
        print(f"ок  · {name}")
    else:
        failures += 1
        print(f"ПЛОХО · {name}: {detail[:900]}")


class Stand:
    def __init__(self, root: Path) -> None:
        root.mkdir()
        self.root = root
        self.tree = stand_kit.build_tree(root, door_code=0)
        self.hb = root / "hb"
        self.log = root / "log"
        self.hb.mkdir()
        self.log.mkdir()
        stand_kit.passport(root / "install.conf", self.tree, self.log, self.hb)
        (root / "harness.conf").write_text('HEARTBEAT_PERIODS="alpha:10 beta:10"\n',
                                           encoding="utf-8")
        (self.hb / ".install-stamp").touch()
        os.utime(self.hb / ".install-stamp", (OLD, OLD))
        self.door = root / "door-calls.log"
        self.set_door(0)

    def set_door(self, code: int) -> None:
        # Своя дверь: сообщение многострочное, зов отделён строкой-разделителем.
        door = self.tree / "scripts" / "tg_send.sh"
        door.write_text(f"#!/usr/bin/env bash\nprintf '%s\\n{SEP}\\n' \"$*\" >> {str(self.door)!r}\n"
                        f"exit {code}\n", encoding="utf-8")

    def marks(self, dead: tuple = ()) -> None:
        for name in ("alpha", "beta"):
            (self.hb / name).touch()
            if name in dead:
                os.utime(self.hb / name, (OLD, OLD))

    def run(self, *args: str) -> tuple[int, list, str]:
        self.door.unlink(missing_ok=True)
        for mark in ("heartbeat-failures", "heartbeat-watch"):
            (self.hb / mark).unlink(missing_ok=True)
        env = stand_kit.base_env(self.root) | {
            "HARNESS_INSTALL_CONF": str(self.root / "install.conf"),
            "HARNESS_CONF": str(self.root / "harness.conf")}
        rc, out = stand_kit.run(
            ["bash", str(self.tree / "harness" / "demons" / "heartbeat-watch.sh"), *args], env)
        text = self.door.read_text(encoding="utf-8") if self.door.is_file() else ""
        calls = [c.strip("\n") for c in text.split(SEP + "\n")[:-1]]
        return rc, calls, out

    def has_mark(self, name: str) -> bool:
        return (self.hb / name).is_file()


def said(rc: int, calls: list, out: str) -> str:
    return f"rc={rc}; зовы двери: {[c[:120] for c in calls]}; вывод: {out[-500:]}"


def case_failures_only(tmp: Path, flag: str, tag: str) -> None:
    print(f"— {tag}: режим {flag} —")
    s = Stand(tmp / tag)

    s.marks()
    rc, calls, out = s.run(flag)
    check(f"{tag}·F1 падений нет: ничего не отправлено", rc == 0 and not calls, said(rc, calls, out))
    check(f"{tag}·F1 падений нет: метка heartbeat-failures есть",
          s.has_mark("heartbeat-failures"), said(rc, calls, out))
    check(f"{tag}·F1 метку суточной сводки не ставит", not s.has_mark("heartbeat-watch"),
          said(rc, calls, out))

    s.marks(dead=("beta",))
    rc, calls, out = s.run(flag)
    check(f"{tag}·F2 падение: одно сообщение с именем beta",
          rc == 0 and len(calls) == 1 and "beta" in calls[0] and "alpha" not in calls[0],
          said(rc, calls, out))
    check(f"{tag}·F2 не суточная сводка", not any("Утренняя сводка" in c for c in calls),
          said(rc, calls, out))
    check(f"{tag}·F2 метка heartbeat-failures есть", s.has_mark("heartbeat-failures"),
          said(rc, calls, out))

    rc, calls, out = s.run(flag)
    check(f"{tag}·F3 то же падение второй раз: не отправлено", rc == 0 and not calls,
          said(rc, calls, out))
    check(f"{tag}·F3 метка heartbeat-failures есть", s.has_mark("heartbeat-failures"),
          said(rc, calls, out))

    s.marks(dead=("alpha", "beta"))
    rc, calls, out = s.run(flag)
    check(f"{tag}·F4 падение изменилось: отправлено снова",
          rc == 0 and len(calls) == 1 and "alpha" in calls[0], said(rc, calls, out))

    s.marks()
    rc, calls, out = s.run(flag)
    check(f"{tag}·F5 выздоровление: молчит", rc == 0 and not calls, said(rc, calls, out))
    s.marks(dead=("alpha", "beta"))
    rc, calls, out = s.run(flag)
    check(f"{tag}·F5 то же падение после выздоровления: отправлено снова",
          rc == 0 and len(calls) == 1, said(rc, calls, out))


def case_unknown_flag(tmp: Path) -> None:
    print("— F7: незнакомый флаг —")
    s = Stand(tmp / "f7")
    s.marks()
    rc, calls, out = s.run("--по-падениям-опечатка")
    check("F7·незнакомый флаг: отказ (rc≠0) без отправки", rc != 0 and not calls,
          said(rc, calls, out))


def case_undelivered(tmp: Path) -> None:
    print("— F9: дверь отказала — падение не считается отправленным —")
    s = Stand(tmp / "f9")
    s.marks(dead=("beta",))
    s.set_door(1)
    rc, calls, out = s.run("--по-падениям")
    check("F9·отказ двери: прогон красный", rc != 0 and len(calls) == 1, said(rc, calls, out))
    check("F9·отказ двери: метки heartbeat-failures нет", not s.has_mark("heartbeat-failures"),
          said(rc, calls, out))
    s.set_door(0)
    rc, calls, out = s.run("--по-падениям")
    check("F9·дверь ожила: то же падение отправлено (не записано отправленным при отказе)",
          rc == 0 and len(calls) == 1 and "beta" in calls[0], said(rc, calls, out))


def case_daily(tmp: Path) -> None:
    print("— F8: без флага — суточная сводка как раньше —")
    s = Stand(tmp / "f8")
    s.marks()
    rc, calls, out = s.run()
    check("F8·без флага: одна сводка «Утренняя сводка»",
          rc == 0 and len(calls) == 1 and "Утренняя сводка" in calls[0], said(rc, calls, out))
    check("F8·без флага: метка heartbeat-watch", s.has_mark("heartbeat-watch"),
          said(rc, calls, out))
    rc, calls, out = s.run()
    check("F8·без флага второй раз: сводка снова (суточная шлётся всегда)",
          rc == 0 and len(calls) == 1, said(rc, calls, out))


def main() -> int:
    print(f"демон: {stand_kit.DEMON}")
    with tempfile.TemporaryDirectory(prefix="proba-heartbeat-failures-") as tmp:
        os.chmod(tmp, 0o700)
        tmp_path = Path(tmp).resolve()
        cases = ((case_failures_only, ("--по-падениям", "ru")),
                 (case_failures_only, ("--failures-only", "en")),
                 (case_unknown_flag, ()), (case_undelivered, ()), (case_daily, ()))
        for case, args in cases:
            try:
                case(tmp_path, *args)
            except Exception as exc:  # noqa: BLE001 — упавший стенд — неудача, не зелёный
                check(f"{case.__name__}{args}: стенд собран", False, f"{type(exc).__name__}: {exc}")
    print(f"итого путей {paths}, неудач {failures}")
    return 0 if failures == 0 and paths > 0 else 1


if __name__ == "__main__":
    sys.exit(main())
