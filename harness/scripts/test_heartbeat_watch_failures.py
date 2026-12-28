#!/usr/bin/env python3
"""Проба режима «только падения» сторожа меток (`--по-падениям`).

Зачем. Режим идёт каждые 15 минут. Весть о каждой перемене давала бы десяток
вестей в сутки, выздоровление выглядело бы падением, а после простоя машины
мёртвыми назывались бы все службы разом.

  F1 — падений нет: никто не зовётся, метка heartbeat-failures есть;
  F2 — падение: первый проход молчит, второй заводит карточку, третий молчит;
       владельцу об обычной службе не пишется ничего;
  F3 — упала вторая служба: карточка только о ней; выздоровление одной из двух
       молчит; падение после выздоровления — снова карточка;
  F4 — падение на один проход: молчит;
  F5 — простой машины: ни первый, ни второй проход не судят старые метки;
       не отметилась за свой срок после простоя — карточка; о той, что
       названа до простоя, второй раз не говорится;
  F6 — суточная служба: дело утренней сводки, частый режим молчит;
  F7 — незнакомый флаг: отказ без отправки (не суточная сводка);
  F8 — без флага: суточная сводка как раньше, метка heartbeat-watch;
  F9 — присмотр за продом: карточка и одно сообщение владельцу; отказ двери
       или писателя карточек красит прогон, следующий повторяет только
       недоставленное: владелец узнаёт и при отказе писателя, и один раз;
  F10 — массовое падение: одна общая карточка, а не по одной на службу;
        отказ «потолок» сказанным не считается и прогон не красит;
  F11 — метки ещё не было: молчит до срока службы, потом карточка.

Стенд — временный каталог; дерево кода, паспорт и писатель-заглушка — из
test_heartbeat_watch_alerts, каждый зов ложится в файл стенда.

    python3 scripts/test_heartbeat_watch_failures.py
Код возврата: 0 — все пути прошли; 1 — есть упавший.
"""
from __future__ import annotations

import os
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_heartbeat_watch_alerts as stand_kit  # noqa: E402

OLD = 1_700_000_000
SEP = "---зов-двери---"
FLAG = "--по-падениям"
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
        (root / "harness.conf").write_text('HEARTBEAT_PERIODS="alpha:10 beta:10 gamma:10 product-health:5 daily:1440"\n',
                                           encoding="utf-8")
        (self.hb / ".install-stamp").touch()
        os.utime(self.hb / ".install-stamp", (OLD, OLD))
        self.after_downtime(OLD)
        self.door = root / "door-calls.log"
        self.set_door(0)

    def set_door(self, code: int) -> None:
        # Своя дверь: сообщение многострочное, зов отделён строкой-разделителем.
        door = self.tree / "scripts" / "tg_send.sh"
        door.write_text(f"#!/usr/bin/env bash\nprintf '%s\\n{SEP}\\n' \"$*\" >> {str(self.door)!r}\n"
                        f"exit {code}\n", encoding="utf-8")

    def after_downtime(self, since: float) -> None:
        """Машина работает с момента since, прошлый проход был только что."""
        (self.hb / ".failures-pass").touch()
        (self.hb / ".failures-resumed").touch()
        os.utime(self.hb / ".failures-resumed", (since, since))

    def marks(self, *dead: str) -> None:
        for name in ("alpha", "beta", "gamma", "product-health", "daily"):
            (self.hb / name).touch()
            if name in dead:
                os.utime(self.hb / name, (OLD, OLD))

    def run(self, *args: str) -> tuple[int, list, list, str]:
        """Код, ключи заведённых карточек, зовы двери канала, вывод."""
        writer = self.root / "writer-calls.jsonl"
        for path in (self.door, writer, self.hb / "heartbeat-failures", self.hb / "heartbeat-watch"):
            path.unlink(missing_ok=True)
        env = stand_kit.base_env(self.root) | {
            "HARNESS_INSTALL_CONF": str(self.root / "install.conf"),
            "HARNESS_CONF": str(self.root / "harness.conf")}
        rc, out = stand_kit.run(
            ["bash", str(self.tree / "harness" / "demons" / "heartbeat-watch.sh"), *args], env)
        text = self.door.read_text(encoding="utf-8") if self.door.is_file() else ""
        cards = [c["argv"][1].removeprefix("heartbeat-watch:dead:")
                 for c in stand_kit.calls_of(writer) if c["argv"][:1] == ["--key"]]
        return rc, cards, [c.strip("\n") for c in text.split(SEP + "\n")[:-1]], out

    def expect(self, name: str, cards: list, door: int = 0, flag: str = FLAG) -> list:
        rc, got, calls, out = self.run(flag)
        check(name, rc == 0 and got == cards and len(calls) == door and self.has_mark("heartbeat-failures"),
              f"rc={rc}; карточки {got}, ждали {cards}; {said(calls, out)}")
        return calls

    def has_mark(self, name: str) -> bool:
        return (self.hb / name).is_file()


def said(calls: list, out: str) -> str:
    return f"зовы двери: {[c[:120] for c in calls]}; вывод: {out[-500:]}"


def case_new_failure(tmp: Path, flag: str, tag: str) -> None:
    print(f"— {tag}: режим {flag} —")
    s = Stand(tmp / tag)
    s.marks()
    s.expect(f"{tag}·F1 падений нет: молчит, метка есть", [], flag=flag)
    check(f"{tag}·F1 метку суточной сводки не ставит", not s.has_mark("heartbeat-watch"))
    s.marks("beta")
    s.expect(f"{tag}·F2 первый проход с падением: молчит", [], flag=flag)
    s.expect(f"{tag}·F2 второй проход: карточка beta, владельцу ничего", ["beta"], flag=flag)
    s.expect(f"{tag}·F2 третий проход: молчит", [], flag=flag)


def case_recovery(tmp: Path) -> None:
    print("— F3, F4: выздоровление и мигание —")
    s = Stand(tmp / "f3")
    s.marks("beta")
    s.run(FLAG), s.run(FLAG)
    s.marks("alpha", "beta")
    s.expect("F3·упала вторая: первый проход молчит", [])
    s.expect("F3·упала вторая: карточка только alpha", ["alpha"])
    s.marks("alpha")
    s.expect("F3·beta ожила, alpha лежит: молчит", [])
    s.marks("alpha", "beta")
    s.run(FLAG)
    s.expect("F3·beta упала снова: карточка beta", ["beta"])
    s.marks()
    s.expect("F3·ожили все: молчит", [])
    s.marks("beta")
    s.expect("F4·падение на один проход: молчит", [])
    s.marks()
    s.expect("F4·ожила до второго прохода: молчит", [])
    s.marks("beta")
    s.expect("F4·снова на один проход: счёт начат заново", [])


def case_downtime(tmp: Path) -> None:
    print("— F5: простой машины —")
    s = Stand(tmp / "f5")
    s.marks("beta")
    s.run(FLAG), s.run(FLAG)
    s.marks("alpha", "beta")
    os.utime(s.hb / ".failures-pass", (OLD, OLD))
    s.expect("F5·первый проход после простоя: молчит", [])
    s.expect("F5·второй проход после простоя: молчит", [])
    s.expect("F5·третий проход после простоя: молчит", [])
    s.after_downtime(time.time() - 21 * 60)
    s.expect("F5·срок после простоя вышел: первый проход молчит", [])
    s.expect("F5·срок после простоя вышел: карточка alpha, о beta уже сказано", ["alpha"])


def case_daily_service(tmp: Path) -> None:
    print("— F6: суточная служба —")
    s = Stand(tmp / "f6")
    s.marks("daily")
    s.expect("F6·суточная служба мертва, первый проход: молчит", [])
    s.expect("F6·суточная служба мертва, второй проход: молчит", [])


def case_unknown_flag(tmp: Path) -> None:
    print("— F7: незнакомый флаг —")
    s = Stand(tmp / "f7")
    s.marks()
    rc, cards, calls, out = s.run("--по-падениям-опечатка")
    check("F7·незнакомый флаг: отказ (rc≠0) без отправки", rc != 0 and not calls and not cards,
          f"rc={rc}; {said(calls, out)}")


def case_daily(tmp: Path) -> None:
    print("— F8: без флага — суточная сводка как раньше —")
    s = Stand(tmp / "f8")
    s.marks()
    for turn in ("одна сводка", "второй раз сводка снова"):
        rc, _, calls, out = s.run()
        check(f"F8·без флага: {turn}, метка heartbeat-watch",
              rc == 0 and len(calls) == 1 and "Утренняя сводка" in calls[0] and s.has_mark("heartbeat-watch"),
              f"rc={rc}; {said(calls, out)}")


def case_prod_watch(tmp: Path) -> None:
    print("— F9: присмотр за продом —")
    s = Stand(tmp / "f9")
    s.marks("product-health")
    s.expect("F9·первый проход: молчит", [])
    writer = s.tree / "scripts" / "alert-task.py"
    stub = writer.read_text(encoding="utf-8")
    writer.write_text(stub + "\nsys.exit(1)\n", encoding="utf-8")
    s.set_door(1)
    for step, door_code, told in (("отказали писатель и дверь", 1, 1), ("отказал писатель: владельцу сказано", 0, 1),
                                  ("писатель отказал снова: владельцу не повторяется", 0, 0)):
        s.set_door(door_code)
        rc, _, calls, out = s.run(FLAG)
        check(f"F9·{step}, прогон красный, метки нет",
              rc != 0 and len(calls) == told and not s.has_mark("heartbeat-failures")
              and all("рисмотр за продом" in c and "--вид авария" in c for c in calls), f"rc={rc}; {said(calls, out)}")
    writer.write_text(stub, encoding="utf-8")
    s.expect("F9·писатель ожил: карточка, владельцу не повторяется", ["product-health"])
    s.expect("F9·следующий проход: молчит", [])
    s.marks()
    s.expect("F9·присмотр ожил: молчит", [])
    s.marks("product-health")
    s.run(FLAG)
    s.set_door(1)
    rc, cards, calls, out = s.run(FLAG)
    check("F9·отказ двери: карточка легла, прогон красный, метки нет",
          rc != 0 and cards == ["product-health"] and len(calls) == 1 and not s.has_mark("heartbeat-failures"),
          f"rc={rc}; карточки {cards}; {said(calls, out)}")
    s.set_door(0)
    s.expect("F9·дверь ожила: одно сообщение владельцу без второй карточки", [], door=1)


def case_mass(tmp: Path) -> None:
    print("— F10: массовое падение —")
    s = Stand(tmp / "f10")
    s.marks("alpha", "beta", "gamma", "product-health")
    s.expect("F10·первый проход: молчит", [])
    s.expect("F10·второй проход: одна общая карточка, владельцу — о присмотре", ["heartbeat-watch:mass"], door=1)
    s.expect("F10·третий проход: молчит", [])
    s.marks("alpha", "beta")
    s.expect("F10·часть ожила: молчит", [])
    s.marks()
    s.run(FLAG)
    writer = s.tree / "scripts" / "alert-task.py"
    stub = writer.read_text(encoding="utf-8")
    for dead, key in ((("beta",), "beta"), (("alpha", "beta", "gamma"), "heartbeat-watch:mass")):
        writer.write_text(stub + "\nsys.exit(5)\n", encoding="utf-8")
        s.marks(*dead)
        s.run(FLAG)
        s.expect(f"F10·потолок, {key}: прогон не красный", [key])
        writer.write_text(stub, encoding="utf-8")
        s.expect(f"F10·потолок снят, {key}: карточка легла", [key])
        s.expect(f"F10·потолок снят, {key}: дальше молчит", [])


def case_no_mark(tmp: Path) -> None:
    print("— F11: метки нет вовсе —")
    s = Stand(tmp / "f11")
    s.marks()
    (s.hb / "gamma").unlink()
    s.expect("F11·метки нет, первый проход: молчит", [])
    s.expect("F11·метки нет, второй проход: молчит", [])
    seen_first = time.time() - 21 * 60
    os.utime(s.hb / ".failures-new.gamma", (seen_first, seen_first))
    s.expect("F11·срок вышел, первый проход: молчит", [])
    s.expect("F11·срок вышел, второй проход: карточка", ["gamma"])


def main() -> int:
    print(f"демон: {stand_kit.DEMON}")
    with tempfile.TemporaryDirectory(prefix="proba-heartbeat-failures-") as tmp:
        os.chmod(tmp, 0o700)
        tmp_path = Path(tmp).resolve()
        cases = ((case_new_failure, (FLAG, "ru")), (case_new_failure, ("--failures-only", "en")),
                 (case_recovery, ()), (case_downtime, ()), (case_daily_service, ()),
                 (case_unknown_flag, ()), (case_daily, ()), (case_prod_watch, ()),
                 (case_mass, ()), (case_no_mark, ()))
        for case, args in cases:
            try:
                case(tmp_path, *args)
            except Exception as exc:  # noqa: BLE001 — упавший стенд — неудача, не зелёный
                check(f"{case.__name__}{args}: стенд собран", False, f"{type(exc).__name__}: {exc}")
    print(f"итого путей {paths}, неудач {failures}")
    return 0 if failures == 0 and paths > 0 else 1


if __name__ == "__main__":
    sys.exit(main())
