#!/usr/bin/env python3
"""test_delete_list_door.py — одна кнопка «Да» на точный список путей у двери удаления.

Находка копии: 124 старые копии дали 124 кнопки. Согласие ложится на sha256 списка, поэтому главное
здесь — чего «Да» на список НЕ открывает: изменённый список, повтор, соседнюю дверь, список с чужим путём.

Работают настоящие protected-delete.py, ask-consent.py и судья на своём стенде (test_consent_buttons.Door);
случай «канал» — ещё и настоящий диспетчер с подставным Bot API. Боевые секреты, копии и журналы не читаются.

    python3 scripts/test_delete_list_door.py [--случай <имя>]...
Случаи: просьба исполнение один две-просьбы форма закрытие изменён свежая слепок уборка окружение канал.
Код возврата: 0 — «падений 0», 1 — красная.
"""
from __future__ import annotations

import argparse
import atexit
import json
import os
import shutil
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import test_consent_buttons as base  # noqa: E402

check = base.check
YES, NO = base.YES, base.NO
DAY = 86400


class ListDoor(base.Door):
    """Стенд с целой свежей ночной копией: без неё дверь списка не открывается вовсе."""

    def __init__(self, yard: base.Yard, name: str, fresh: bool = True) -> None:
        super().__init__(yard, name)
        if fresh:
            self.nightly(time.time() - 3600)

    def nightly(self, when: float) -> Path:
        name = time.strftime("%Y-%m-%d_%H%M", time.localtime(when))
        return self.file(f"{name}/db.dump", self.backups).parent

    def old_copies(self, count: int, prefix: str = "staraya") -> list[Path]:
        paths = [self.file(f"{prefix}-{number:03d}.dump", self.backups) for number in range(count)]
        for path in paths:
            os.utime(path, (time.time() - 40 * DAY,) * 2)
        return paths

    def use_secrets(self, folder: Path) -> None:
        """Другой каталог секретов стенда: от его имени зависит порядок путей в списке."""
        conf = self.dir / "install.conf"
        conf.write_text(conf.read_text(encoding="utf-8").replace(str(self.secrets), str(folder)), encoding="utf-8")
        self.secrets, self.env["SECRETS_DIR"] = folder, str(folder)
        self.carrier["паспорт"] = base.config.из_файла(str(conf))

    def run(self, *args, env: dict | None = None) -> tuple[int, str]:
        done = base.carrier_run(self.carrier, [str(base.DELETE), *map(str, args)], {**self.env, **(env or {})})
        return done.returncode, (done.stdout + done.stderr).strip()

    def requests(self) -> list[dict]:
        return [base.data_of(row) for row in base.read_jsonl(self.log / "consent-requests.jsonl")]

    def answer(self, event: str = YES, ago_s: float = 0, goal: str | None = None, number: int = -1) -> None:
        """Нажатие владельца на просьбу (по умолчанию последнюю): так его пишет диспетчер."""
        asked = self.requests()[number]
        data = {"nonce": asked["nonce"], "вид": "удаление", "цель": goal or asked["цель"], "message_id": 5,
                "from_id": base.OWNER}
        self.append("consent-buttons.jsonl", base.envelope("проба", event, base.now_iso(ago_s), data))

    def backdate(self, ago_s: float) -> None:
        """Просьбы стенда — раньше на ago_s: «Да» засчитывается только после просьбы."""
        path = self.log / "consent-requests.jsonl"
        rows = [dict(row, ts=base.now_iso(ago_s)) for row in base.read_jsonl(path)]
        path.write_text("".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows), encoding="utf-8")

    def say(self, text: str) -> None:
        self.append("inbox.jsonl", json.dumps({"ts": base.now_iso(), "message_id": "9", "text": text}, ensure_ascii=False))

    def append(self, journal: str, line: str) -> None:
        with open(self.log / journal, "a", encoding="utf-8") as fh:
            fh.write(line + "\n")

    def approved(self, paths: list[Path]) -> None:
        code, out = self.run(*paths, "--спросить")
        check("условие: список спрошен", (0, True), (code, bool(self.requests())))
        if code:
            print(f"    {out[-300:]}")
            return
        self.answer()


def alive(paths: list[Path]) -> int:
    return sum(path.exists() for path in paths)


def probe_ask(yard: base.Yard) -> None:
    print("— просьба: 124 пути — один запрос")
    d = ListDoor(yard, "ask")
    paths = d.old_copies(124)
    code, _ = d.run(*paths, "--спросить")
    asked = d.requests()
    check("124 пути: код 0, один запрос", (0, 1), (code, len(asked)))
    goal = asked[0]["цель"] if asked else ""
    check("предмет — «список <sha256>»", True, bool(base.re.fullmatch(r"список [0-9a-f]{64}", goal)))
    before = len(asked)
    d.run(*reversed(paths), paths[0], "--спросить")
    check("тот же список другим порядком и с повтором: второго запроса нет", before, len(d.requests()))
    d.run(*paths[:2], "--сухо", "--спросить")
    check("--сухо ничего не просит", before, len(d.requests()))
    code, _ = d.run(*paths)
    check("без нажатия: код 1, целы все", (1, 124), (code, alive(paths)))


def probe_run(yard: base.Yard) -> None:
    print("— исполнение: ровно этот список и один раз")
    d = ListDoor(yard, "run")
    paths = d.old_copies(5)
    extra = d.old_copies(1, "sosed")[0]
    d.approved(paths)
    check("список длиннее на путь: закрыто, целы все", (1, 6), (d.run(*paths, extra)[0], alive([*paths, extra])))
    check("список короче на путь: закрыто, целы все", (1, 5), (d.run(*paths[:4])[0], alive(paths)))
    check("одиночная дверь по «Да» на список: закрыта", (1, 5), (d.run(paths[0])[0], alive(paths)))
    code, _ = d.run(*paths, "--сухо")
    check("сухой прогон: код 0, целы все", (0, 5), (code, alive(paths)))
    paths[4].unlink()
    code, out = d.run(*reversed(paths))
    check("тот же список: код 0, удалены все, сосед цел", (0, 0, True), (code, alive(paths), extra.exists()))
    if code:
        print(f"    {out[-300:]}")
    trace = {row.get("файл") for row in base.read_jsonl(d.log / "удаления-секретов.jsonl")}
    check("погашен каждый путь, и исчезнувший сам", {str(p) for p in paths}, trace)
    for path in (paths[0], paths[4]):
        path.write_text("воссоздан", encoding="utf-8")
    check("воссозданные тем же «Да» не удаляются", (1, 2), (d.run(*paths)[0], alive(paths)))

    d = ListDoor(yard, "resume")
    paths = d.old_copies(4)
    d.approved(paths)
    d.append("удаления-секретов.jsonl", json.dumps({"ts": base.now_iso(), "файл": str(paths[1])}, ensure_ascii=False))
    code, _ = d.run(*paths)
    check("прерванный список продолжен, погашенный путь цел", (0, [False, True, False, False]),
          (code, [p.exists() for p in paths]))

    d = ListDoor(yard, "single")
    paths = d.old_copies(2)
    d.run(paths[0], "--спросить")
    d.answer()
    check("«Да» на один путь список не открывает", (1, 2), (d.run(*paths)[0], alive(paths)))
    check("и одиночную дверь открывает, как прежде", (0, 1), (d.run(paths[0])[0], alive(paths)))


def rewrite_with_old_date(path: Path) -> None:
    path.write_text("новые данные", encoding="utf-8")
    os.utime(path, (time.time() - 40 * DAY,) * 2)


def probe_single(yard: base.Yard) -> None:
    print("— один: один путь судится той же дорогой, что список")
    for name, label, make, spoil in (
            ("secret", "секрет переписан, дата возвращена", lambda d: d.file("token"), rewrite_with_old_date),
            ("copy", "копия переписана", lambda d: d.old_copies(1)[0], rewrite_with_old_date),
            ("folder", "каталог вырос", lambda d: d.file("papka/a.txt").parent,
             lambda path: (path / "novyj.txt").write_text("x", encoding="utf-8"))):
        d = ListDoor(yard, f"single-{name}")
        target = make(d)
        d.approved([target])
        time.sleep(2.1)
        spoil(target)
        check(f"{label} после «Да»: сухой прогон — код 2", 2, d.run(target, "--сухо")[0])
        code, out = d.run(target)
        check(f"{label} после «Да»: код 2, цел, причина и как спросить", (2, True, True, True),
              (code, target.exists(), "изменён после вопроса" in out, "--спросить" in out))
        if not target.exists():
            continue
        before = len(d.requests())
        d.run(target, "--спросить")
        check(f"{label}: спрошен заново, прежнее «Да» не открывает", (1, 2, True),
              (len(d.requests()) - before, d.run(target)[0], target.exists()))
        d.answer()
        check(f"{label}: новое «Да» удаляет", (0, False), (d.run(target)[0], target.exists()))

    d = ListDoor(yard, "single-same", fresh=False)
    target = d.file("token")
    d.approved([target])
    time.sleep(2.1)
    code, _ = d.run(target)
    copies = [p.read_text(encoding="utf-8") for p in (d.backups / "секреты-удалённые").glob("token.*")]
    check("неизменённый секрет: удалён, слепок снят", (0, False, ["содержимое token"]), (code, target.exists(), copies))

    # Подкаталог без права записи: стирание срывается на середине, след уже лёг.
    d = ListDoor(yard, "single-torn")
    target = d.file("papka/vnutri/a.txt").parent.parent
    (target / "vnutri").chmod(0o500)
    d.approved([target])
    code, out = d.run(target)
    check("удаление сорвалось: код 1, остаток цел, сказано про новое «Да»", (1, True, True),
          (code, (target / "vnutri" / "a.txt").exists(), "новое «Да»" in out))
    for folder in (target / "vnutri", *d.backups.rglob("vnutri")):      # и слепки: иначе стенд не убрать
        folder.chmod(0o700)
    before = len(d.requests())
    check("повтор тем же «Да» закрыт, спрошен заново", (1, True, 1),
          (d.run(target)[0], target.exists(), len(d.requests()) - before))

    # «Да» без просьбы: с каким содержимым владелец согласился, неизвестно.
    d = ListDoor(yard, "single-unasked")
    target = d.file("token")
    d.append("consent-buttons.jsonl", yes_row(target))
    code, out = d.run(target)
    check("«Да» без просьбы: код 1, цел, спрошен заново", (1, True, 1, True),
          (code, target.exists(), len(d.requests()), "кнопк" in out))

    # Имя secrets у ссылки, а не у цели: по прямому адресу слепок не снимался бы.
    d = ListDoor(yard, "single-link")
    elsewhere = Path(tempfile.mkdtemp(prefix="proba-dannye-", dir="/dev/shm")).resolve()
    atexit.register(shutil.rmtree, elsewhere, True)
    target = d.file("data/token", elsewhere)
    (elsewhere / "secrets").symlink_to(target.parent)
    d.ask(target, 0, "staroe")
    d.append("consent-buttons.jsonl", yes_row(target))
    d.run(elsewhere / "secrets" / "token")
    copies = list((d.backups / "секреты-удалённые").glob("token.*"))
    check("секрет через ссылку: без слепка не удалён", True, target.exists() or bool(copies))


def probe_two_asks(yard: base.Yard) -> None:
    print("— две-просьбы: «Да» относится к тому вопросу, под которым нажато")
    for count in (1, 2):
        d = ListDoor(yard, f"asks-{count}")
        paths = [d.file(f"{number}/token") for number in range(count)]
        d.run(*paths, "--спросить")
        # Вторую просьбу дверь шлёт, когда срок первой вышел; сообщение первой ушло позже и ещё нажимается.
        d.backdate(base.TTL_MIN * 60 + 60)
        rewrite_with_old_date(paths[0])
        time.sleep(2.1)
        d.run(*paths, "--спросить")
        check(f"условие: просьб две (путей {count})", 2, len(d.requests()))
        d.answer(number=0)
        code, out = d.run(*paths)
        check(f"«Да» на старом вопросе, файл изменён между просьбами: код 2, целы все (путей {count})", (2, count, True),
              (code, alive(paths), "изменён после вопроса" in out))
        d.answer(number=1)
        check(f"«Да» на новом вопросе: удалены все (путей {count})", (0, 0), (d.run(*paths)[0], alive(paths)))

    d = ListDoor(yard, "asks-foreign")
    target = d.file("token")
    d.run(target, "--спросить")
    d.append("consent-buttons.jsonl", yes_row(target))
    code, out = d.run(target)
    check("«Да» под просьбой, которой нет в журнале: код 2, цел, назван выход", (2, True, True, True),
          (code, target.exists(), "в журнале нет" in out, "--спросить" in out))


def yes_row(target: Path) -> str:
    return base.envelope("проба", YES, base.now_iso(), {"nonce": "staroe", "вид": "удаление", "цель": str(target),
                                                      "message_id": 5, "from_id": base.OWNER})


def probe_shape(yard: base.Yard) -> None:
    print("— форма: один негодный путь — отказан весь список")
    d = ListDoor(yard, "shape")
    good = d.old_copies(2)
    outside = d.file("vne.txt", d.dir / "outside")
    link = d.backups / "ssylka.dump"
    link.symlink_to(outside)
    link_dir = d.backups / "ssylka-dir"
    link_dir.symlink_to(outside.parent)
    d.file("papka/a.txt", d.backups)
    # Вложенный путь — в секретах: в копиях глубину и так отвергает одиночная дверь.
    folder = d.file("papka/a.txt").parent
    inner = next(d.backups.glob("20*/db.dump"))
    os.utime(inner, (time.time() - 40 * DAY,) * 2)
    # Не в /tmp: временный каталог с именем data дверь данными не считает и отказала бы по другой причине.
    elsewhere = Path(tempfile.mkdtemp(prefix="proba-dannye-", dir="/dev/shm")).resolve()
    atexit.register(shutil.rmtree, elsewhere, True)
    named = d.file("data/x.db", elsewhere)
    lines = d.backups / "a\nb.dump"
    lines.write_text("x", encoding="utf-8")
    bad = {"вне корней": outside, "ссылка наружу": link, "через ссылку на каталог": link_dir / "vne.txt",
           "«..» внутри корня": f"{d.backups}/papka/../{good[0].name}", "«..» наружу": f"{d.backups}/../outside/vne.txt",
           "корень целиком": d.backups, "несуществующий": d.backups / "net", "не полный путь": good[0].name,
           "внутри ежесуточной копии": inner, "данные по имени вне корней": named.parent, "перевод строки в имени": lines}
    for label, path in bad.items():
        before = len(d.requests())
        code, _ = d.run(*good, path, "--спросить")
        check(f"{label}: код 2, запроса нет, целы все", (2, 0, True, 2),
              (code, len(d.requests()) - before, outside.exists(), alive(good)))
    before = len(d.requests())
    code, _ = d.run(folder, folder / "a.txt", "--спросить")
    check("путь внутри другого пути списка: код 2, запроса нет", (2, 0), (code, len(d.requests()) - before))

    # Путь подменён ссылкой уже после «Да»: годные пути списка тоже не тронуты.
    paths = d.old_copies(3, "podmena")
    d.approved(paths)
    paths[2].unlink()
    paths[2].symlink_to(outside)
    code, _ = d.run(*paths)
    check("подмена ссылкой после «Да»: код 2, целы все", (2, 3, True), (code, alive(paths), outside.exists()))


def probe_close(yard: base.Yard) -> None:
    print("— закрытие: отзыв, «Нет», срок, подмена списка")

    def closed(name: str, label: str, spoil) -> None:
        d = ListDoor(yard, f"close-{name}")
        paths = d.old_copies(3)
        d.approved(paths)
        spoil(d, paths)
        code, _ = d.run(*paths, "--сухо")
        check(f"{label}: сухой прогон — код 1", 1, code)
        code, _ = d.run(*paths)
        check(f"{label}: целы все", (1, 3), (code, alive(paths)))

    closed("name", "«<имя> ещё нужен» об одном пути", lambda d, p: d.say(f"{p[1].name} ещё нужен"))
    closed("path", "«оставь <путь>» об одном пути", lambda d, p: d.say(f"оставь {p[2]}"))
    closed("stop", "«стоп»", lambda d, p: d.say("стоп"))
    closed("number", "«оставь первые два» без имени", lambda d, p: d.say("оставь первые два"))
    closed("except", "«удаляй, кроме третьего»", lambda d, p: d.say("удаляй, кроме третьего"))
    closed("no", "«Нет» на список после «Да»", lambda d, p: d.answer(NO))
    closed("no-one", "«Нет» кнопкой на один путь после «Да»", lambda d, p: d.answer(NO, goal=str(p[0])))

    def swap(d: ListDoor, paths: list[Path]) -> None:
        for stored in (d.log / "delete-lists").glob("*.json"):
            stored.write_text(json.dumps([str(p) for p in paths[:2]]), encoding="utf-8")
    closed("swap", "файл списка подменён", swap)
    closed("lost", "файл списка пропал", lambda d, p: shutil.rmtree(d.log / "delete-lists", ignore_errors=True))

    d = ListDoor(yard, "close-ttl")
    paths = d.old_copies(3)
    d.run(*paths, "--спросить")
    d.backdate(base.TTL_MIN * 60 + 120)
    d.answer(ago_s=base.TTL_MIN * 60 + 60)
    check("«Да» старше срока: целы все", (1, 3), (d.run(*paths)[0], alive(paths)))

    d = ListDoor(yard, "close-other")
    paths = d.old_copies(3)
    d.approved(paths)
    d.say("отчёт получил, спасибо")
    check("слово о другом список не закрывает", (0, 0), (d.run(*paths)[0], alive(paths)))

    d = ListDoor(yard, "close-silence")
    paths = d.old_copies(3)
    d.run(paths[0], "--спросить")
    d.answer(NO)
    before = len(d.requests())
    code, _ = d.run(*paths, "--спросить")
    check("на один путь нажато «Нет»: список с ним не спрашивается", (1, before), (code, len(d.requests())))


def probe_changed(yard: base.Yard) -> None:
    print("— изменён: владелец видел другое содержимое")

    def refused(name: str, label: str, spoil) -> None:
        d = ListDoor(yard, f"changed-{name}")
        paths = [*d.old_copies(2), d.file("papka/a.txt").parent]
        d.approved(paths)
        time.sleep(2.1)
        spoil(d, paths)
        code, _ = d.run(*paths)
        check(f"{label}: код 2, целы все", (2, 3), (code, alive(paths)))

    refused("file", "файл переписан, дата возвращена", lambda d, p: rewrite_with_old_date(p[1]))
    refused("grown", "каталог вырос", lambda d, p: d.file("papka/novyj.txt"))
    refused("deep", "правка в глубине каталога", lambda d, p: (p[2] / "a.txt").write_text("новое", encoding="utf-8"))

    def put_linked(d: ListDoor, paths: list[Path]) -> None:
        other = d.file("vazhnoe", d.dir / "ryadom")
        os.link(other, d.dir / "ryadom" / "vtoraya")
        os.utime(other, (time.time() - 40 * DAY,) * 2)
        other.replace(paths[1])
    refused("put-linked", "на место положен другой файл с двумя жёсткими ссылками и старой датой", put_linked)

    d = ListDoor(yard, "changed-linked")
    target = d.file("token")
    os.link(target, d.dir / "vtoraya")
    d.approved([target])
    time.sleep(2.1)
    rewrite_with_old_date(target)
    check("файл с двумя жёсткими ссылками переписан, дата возвращена: код 2, цел", (2, True),
          (d.run(target)[0], target.exists()))

    # Слепок секрета ложится в каталог слепков, а тот сам назван в списке и удалялся бы следом.
    d = ListDoor(yard, "changed-snapshots")
    secret = d.file("token", d.dir / "a-secrets")
    d.use_secrets(secret.parent)
    folder = d.file("секреты-удалённые/old.20260101-000000", d.backups).parent
    d.approved([secret, folder])
    time.sleep(2.1)
    d.run(secret, folder)
    check("каталог слепков в одном списке с секретом: содержимое секрета сохранено", True,
          secret.exists() or any(folder.glob("token.*")))

    # Удаление одной жёсткой ссылки меняет ctime другой: список обязан дойти до конца.
    d = ListDoor(yard, "changed-links")
    first = d.old_copies(1)[0]
    second = d.backups / "zzz.dump"
    os.link(first, second)
    d.approved([first, second])
    time.sleep(2.1)
    check("две жёсткие ссылки одного файла: удалены обе", (0, 0), (d.run(first, second)[0], alive([first, second])))


def probe_sweep(yard: base.Yard) -> None:
    print("— уборка: снимаются только отжившие списки")
    d = ListDoor(yard, "sweep")
    old_secret = d.file("staryj-token")
    os.utime(old_secret, (time.time() - 40 * DAY,) * 2)
    folder = d.log / "delete-lists"
    folder.symlink_to(d.secrets)
    paths = d.old_copies(2)
    code, _ = d.run(*paths, "--спросить")
    check("каталог списков — ссылка на секреты: код 1, запроса нет, секрет цел", (1, 0, True),
          (code, len(d.requests()), old_secret.exists()))
    folder.unlink()
    folder.mkdir()
    stale, foreign = folder / f"{'a' * 64}.json", folder / "chuzhoj.txt"
    for path in (stale, foreign):
        path.write_text("[]", encoding="utf-8")
        os.utime(path, (time.time() - 40 * DAY,) * 2)
    d.run(*paths, "--спросить")
    d.run(*d.old_copies(3), "--спросить")
    check("отживший список снят, чужой файл цел", (False, True), (stale.exists(), foreign.exists()))


def probe_env(yard: base.Yard) -> None:
    print("— окружение: корни и след — с машины, а не от зовущего")
    for count in (1, 2):
        foreign_passport(ListDoor(yard, f"env-{count}"), count)

    # Без ручек не видно PROTECTED_PATHS: корень защиты внутри удаляемого каталога дверь бы не заметила.
    d = ListDoor(yard, "env-no-knobs")
    target = d.file("token")
    d.approved([target])
    d.carrier["ручки"] = {}
    code, out = d.run(target)
    check("harness.conf машины не прочитан: код 1, цел, файл назван", (1, True, True),
          (code, target.exists(), "harness.conf" in out))


def foreign_passport(d: ListDoor, count: int) -> None:
    paths = [d.file(f"{number}/token") for number in range(count)]
    d.approved(paths)
    fake = d.dir / "fake"
    fake.mkdir()
    # Секреты названы прочим корнем: по этому паспорту слепок не снимался бы.
    (fake / "install.conf").write_text(f'LOG_DIR="{fake}"\nBACKUP_DIR="{d.backups}"\n', encoding="utf-8")
    (fake / "harness.conf").write_text(f'PROTECTED_PATHS="{d.secrets}"\n', encoding="utf-8")
    code, _ = d.run(*paths, env={"HARNESS_INSTALL_CONF": str(fake / "install.conf"), "LOG_DIR": str(fake), "SECRETS_DIR": "",
                                 "HARNESS_CONF": str(fake / "harness.conf"), "HARNESS_LOG_DIR": str(fake)})
    copies = list((d.backups / "секреты-удалённые").glob("token.*"))
    trace = base.read_jsonl(d.log / "удаления-секретов.jsonl")
    check(f"чужой паспорт в окружении: слепки сняты, след на машине (путей {count})", (0, count, count),
          (code, len(copies), len(trace)))


def probe_fresh(yard: base.Yard) -> None:
    print("— свежая копия остаётся")
    d = ListDoor(yard, "fresh-none", fresh=False)
    paths = [*d.old_copies(2), d.nightly(time.time() - 5 * DAY)]
    code, out = d.run(*paths[:2], "--спросить")
    check("свежей копии нет: код 2, запроса нет", (2, 0, True), (code, len(d.requests()), "свежей" in out))
    fresh = d.nightly(time.time() - 3600)
    before = len(d.requests())
    code, _ = d.run(*paths, fresh, "--спросить")
    check("единственная свежая — в списке: код 2, запроса нет", (2, 0), (code, len(d.requests()) - before))
    d.approved(paths)
    shutil.rmtree(fresh)
    check("свежая пропала после «Да»: код 2, целы все", (2, 3), (d.run(*paths)[0], alive(paths)))
    fresh = d.nightly(time.time() - 3600)
    (fresh / ".copy-started").touch()
    check("свежая не дописана: код 2, целы все", (2, 3), (d.run(*paths)[0], alive(paths)))
    (fresh / ".copy-started").unlink()
    check("свежая вернулась: удалены все", (0, 0, True), (d.run(*paths)[0], alive(paths), fresh.exists()))


def probe_snapshot(yard: base.Yard) -> None:
    print("— слепок: секреты списка сохранены, одноимённые не затёрты")
    d = ListDoor(yard, "snapshot")
    paths = [d.file("a/token"), d.file("b/token"), d.file("c/token")]
    d.approved(paths)
    code, _ = d.run(*paths)
    copies = sorted(p.read_text(encoding="utf-8") for p in (d.backups / "секреты-удалённые").glob("token.*"))
    check("три секрета с одним именем: три слепка", (0, 0, [f"содержимое {n}/token" for n in "abc"]),
          (code, alive(paths), copies))


def probe_channel(yard: base.Yard) -> None:
    print("— канал: один документ с кнопками, полный список вложением, имена секретов скрыты")
    st = base.Stand(yard)
    d = ListDoor.__new__(ListDoor)
    d.dir, d.log, d.secrets, d.backups, d.env, d.carrier = st.dir, st.log, st.secrets, st.backups, st.env, st.carrier
    d.nightly(time.time() - 3600)
    secret = st.secret("imya-klyuch-dostupa.txt")
    copy_of_secret = d.file("секреты-удалённые/imya-starogo-klyucha.20260101-000000", d.backups)
    paths = [*d.old_copies(122), copy_of_secret, secret]
    code, _ = d.run(*paths, "--спросить")
    check("запрос записан", 0, code)
    base.wait_for(lambda: st.calls("sendDocument"))
    time.sleep(3)
    sent, texts = st.calls("sendDocument"), [c for c in st.calls("sendMessage") if "reply_markup" in c["form"]]
    check("один документ, сообщений с кнопками нет", (1, 0), (len(sent), len(texts)))
    if not sent:
        st.show()
        return
    form = sent[0]["form"]
    caption, document = form.get("caption", ""), form.get("document", "")
    print("    ┌ вопрос владельцу\n" + "\n".join(f"    │ {line}" for line in caption.splitlines()))
    check("в вопросе: число, объём, первые, остаток", [True] * 5,
          [part in caption for part in ("124 пути", "КБ", "staraya-000.dump", "и ещё 119", "Останется")])
    check("подпись в пределе Telegram", True, 0 < len(caption) <= 1024)
    check("во вложении каждый путь копий", 122, sum(str(p) in document for p in paths[:122]))
    check("имён секрета и его слепка нет ни в вопросе, ни во вложении", [False] * 4,
          [path.name in text for path in (secret, copy_of_secret) for text in (caption, document)])
    check("файла вложения на диске нет: подменить нечего", [], list((d.log / "delete-lists").glob("*.txt")))
    nonce, mid = d.requests()[-1]["nonce"], sent[0]["assigned"]
    base.wait_for(lambda: st.sent_id(nonce))
    update = st.push({"callback_query": {
        "id": "cb-list", "chat_instance": "1", "from": {"id": base.OWNER, "is_bot": False, "first_name": "Проба"},
        "data": base.yes_data(nonce), "message": {"message_id": mid, "date": int(time.time()), "caption": caption,
                                                  "chat": {"id": st.chat_id, "type": "private"}, "document": {"file_id": "f"}}}})
    base.wait_for(lambda: st.processed(update))
    check("нажатие записано на предмет списка", [d.requests()[-1]["цель"]],
          [base.data_of(row).get("цель") for row in st.records(nonce)])
    check("ответ вписан в подпись документа", (1, 0), (len(st.calls("editMessageCaption")), len(st.calls("editMessageText"))))
    code, out = d.run(*paths)
    check("по нажатию удалены все 124", (0, 0), (code, alive(paths)))
    if code:
        print(f"    {out[-400:]}")


PROBES = {"просьба": probe_ask, "исполнение": probe_run, "один": probe_single, "форма": probe_shape, "закрытие": probe_close,
          "две-просьбы": probe_two_asks, "изменён": probe_changed, "свежая": probe_fresh, "слепок": probe_snapshot, "уборка": probe_sweep,
          "окружение": probe_env, "канал": probe_channel}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--случай", action="append", choices=list(PROBES))
    chosen = parser.parse_args().случай or list(PROBES)
    yard = base.Yard()
    for name in chosen:
        PROBES[name](yard)
    cases = base.cases
    if cases.ok:
        print(f"падений 0 из {cases.paths} путей")
        return 0
    print(f"ПРОБА КРАСНАЯ: падений {cases.failures} из {cases.paths} путей")
    return 1


if __name__ == "__main__":
    sys.exit(main())
