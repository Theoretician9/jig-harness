#!/usr/bin/env python3
"""Цепочка «диск полон» у самой копии: порог → карточка смене → опись → список с кнопками → удаление по «Да».

Судится, что владельцу не уходит сырая весть, что полный диск не проходит молча (уборка упала, замок занят,
карточку закрыли) и что без записи «Да» не удаляется ничего. Стенд и заглушки — пробы test_disk_report.py.

    python3 scripts/test_disk_chain.py [--случай A25]
"""
from __future__ import annotations

import os
import signal
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_disk_report as disk  # noqa: E402


def case_a25(stand: Path) -> None:
    """Цепочка копии: порог → карточка смене → список с кнопками; удаления без записи «Да» нет ни на одном пути."""
    if not disk.need_module("A25"):
        return
    seen = stand / "alerts.log"
    seen.write_text("")
    disk.write_exec(stand / "project/scripts/alert-task.py", "#!/usr/bin/env python3\nimport sys\n"
               f"open({str(seen)!r}, 'a', encoding='utf-8').write(' '.join(sys.argv[1:]) + '\\n')\n")
    (stand / "pct").write_text("89")
    (stand / "log/disk-owners.json").unlink()
    run = disk.cleanup(stand)
    card = next((s for s in seen.read_text().splitlines() if "--key disk-cleanup:full" in s), "")
    disk.PROBE.check("A25", "89 %, описи нет: карточка смене с порядком и описью, владельцу — ни слова",
                "harness/шаблоны-задач/disk-full.md" in card and "disk-owners.py --показать" in card and not disk.messages(stand),
                (run, seen.read_text(), disk.messages(stand)))
    disk.PROBE.check("A25", "порядок действий, который называет карточка, лежит на месте",
                (disk.HERE.parent / "harness/шаблоны-задач/disk-full.md").is_file(), disk.HERE.parent)
    target = disk.on_disk(stand, "old-site", 3 * 1048576)
    disk.put_report(stand, offers=[target])
    run = disk.cleanup(stand)
    sent_now = disk.messages(stand)
    disk.PROBE.check("A25", "опись готова: владельцу один список с советом, просьба кнопки пошла",
                len(sent_now) == 1 and "/srv/old-site" in sent_now[0] and "кнопк" in run.out, (run, sent_now))
    before = disk.destructive_calls(stand)       # кеши чистила сама уборка
    run = disk.report(stand, "--исполнить")
    disk.PROBE.check("A25", "БОЛЬНОЙ: «Да» нет — исполнитель ничего не удаляет", Path(target["subject"]).is_dir()
                and "не трогаю" in run.out and disk.destructive_calls(stand) == before, run)
    module, log, spawned = disk.load_report(), stand / "log", []
    rows = [target, {**target, "subject": "docker-volumes:h:docker volume rm old", "name": "том"}]
    module.disk_owners.write_json(log / module.disk_owners.OFFERS, {"rows": rows, "asked": True})
    module.disk_owners.changed_since = lambda *_a: False
    real = module.subprocess.run
    for answer, want in ((False, 0), (True, 1)):
        spawned.clear()
        module.subprocess.run = lambda argv, _a=answer, **kw: spawned.append(argv) or subprocess.CompletedProcess(
            argv, int("--сухо" in argv and not _a), "50", "")
        try:
            module.delete_approved(log)
        finally:
            module.subprocess.run = real
        asked = [a for a in spawned if "--сухо" in a]
        doors = [a for a in spawned if any("protected-delete.py" in str(w) for w in a) and a not in asked]
        others = [a for a in spawned if a not in doors + asked and a[0] != "df"]
        disk.PROBE.check("A25", f"«Да»: {answer} — дверь удаления звана {want} раз, мимо неё — ничего, том только назван",
                    len(asked) == 1 and len(doors) == want and not others, spawned)
    disk.PROBE.check("A25", "карточка быстрого роста: ниже порога, владельцу не пишем", growth_card(stand, seen), seen.read_text())


def case_a26(stand: Path) -> None:
    """Полный диск не проходит молча: уборка упала, замок занят, карточку закрыли, линия карты не та."""
    seen = stand / "alerts.log"
    disk.write_exec(stand / "project/scripts/alert-task.py", "#!/usr/bin/env python3\nimport os, sys\n"
               f"open({str(seen)!r}, 'a', encoding='utf-8').write(' '.join(sys.argv[1:]) + '\\n')\n"
               "sys.exit(1 if '--line product' in ' '.join(sys.argv) and os.path.exists("
               f"{str(stand / 'no-line')!r}) else 0)\n")
    (stand / "pct").write_text("89")

    def raised(*args: str) -> list:
        seen.write_text("")
        run = disk.cleanup(stand, *args)
        return [row for row in seen.read_text().splitlines() if "--key disk-cleanup:full" in row] or [f"НЕТ: {run}"]

    disk.write_mark(stand, 89, time.time() - 60)
    got = raised("--по-давлению")
    disk.PROBE.check("A26", "весть уже ушла («молчу»): карточку, закрытую при полном диске, заводит снова",
                len(got) == 1 and got[0].startswith("--key"), got)
    disk.set_conf(stand, disk.REPEAT_H, "ACTIVE_LINE=product\n")
    got = raised("--по-давлению")
    disk.PROBE.check("A26", "карточка ложится на линию, над которой смена работает", len(got) == 1 and "--line product" in got[0], got)
    (stand / "no-line").write_text("")
    got = raised("--по-давлению")
    disk.PROBE.check("A26", "линии в карте нет — карточка заводится на общей", len(got) == 2 and "--line" not in got[1], got)
    lock = stand / "log/locks/services/disk-cleanup.lock"
    lock.parent.mkdir(parents=True, exist_ok=True)
    holder = subprocess.Popen(["flock", str(lock), "sleep", "60"], start_new_session=True)
    try:
        time.sleep(1)
        got = raised("--по-давлению")
    finally:
        os.killpg(holder.pid, signal.SIGKILL)
        holder.wait()
    disk.PROBE.check("A26", "прежний прогон завис с замком: карточка есть", got[0].startswith("--key"), got)
    broken = stand / "broken-cleanup.sh"
    text = disk.cleanup_script().read_text(encoding="utf-8")
    here = disk.cleanup_script().parent
    broken.write_text(text.replace('HERE="$(', f'HERE="{here}"; : "$(', 1).replace("BEFORE_KB=$(used_kb)\n", "false\n", 1),
                      encoding="utf-8")
    disk.PROBE.check("A26", "стенд сломал шаг уборки — случай не слеп", "\nfalse\n" in broken.read_text(encoding="utf-8"), here)
    os.environ["HARNESS_DISK_CLEANUP"] = str(broken)
    try:
        got = raised("--по-давлению")
    finally:
        del os.environ["HARNESS_DISK_CLEANUP"]
    disk.PROBE.check("A26", "шаг уборки уронил её до решения: карточка есть и называет обрыв",
                got[0].startswith("--key") and "оборвалась" in got[0], got)


def growth_card(stand: Path, seen: Path) -> bool:
    seen.write_text("")
    told = len(disk.messages(stand))
    disk.write_exec(stand / "bin/df", """#!/bin/bash
case "$*" in
  *pcent*) printf 'Use%%\n 60%%\n' ;;
  *avail*) printf 'Avail\n10485760\n' ;;
  *) printf 'Used\n83886080\n' ;;
esac
""")
    disk.put_history(stand, 4, 83886080 - 4 * 1048576)
    disk.cleanup(stand, "--по-давлению")
    return "--key disk-cleanup:growth" in seen.read_text() and len(disk.messages(stand)) == told


def case_a27(stand: Path) -> None:
    """Сколько версий образа держать, копия настраивает сама, но ниже предела защиты — никак."""
    seen = stand / "sweep.log"
    disk.write_exec(stand / "project/scripts/docker-sweep.py", "#!/usr/bin/env python3\nimport sys\n"
                    f"open({str(seen)!r}, 'a', encoding='utf-8').write(' '.join(sys.argv[1:]) + '\\n')\n")
    stand_env = disk.stand_env
    disk.stand_env = lambda s: {**stand_env(s), "DOCKER_SWEEP_SCRIPT": str(stand / "project/scripts/docker-sweep.py")}
    (stand / "pct").write_text("50")
    got = {}
    try:
        for value in ("1", "0", "нет", "7"):
            seen.write_text("")
            disk.set_conf(stand, disk.REPEAT_H, f"DOCKER_SWEEP_ENABLED=1\nDOCKER_KEEP_VERSIONS={value}\n")
            disk.cleanup(stand)
            words = seen.read_text(encoding="utf-8").split()
            got[value] = words[words.index("--хранить-версий") + 1] if "--хранить-версий" in words else "НЕТ"
    finally:
        disk.stand_env = stand_env
    disk.PROBE.check("A27", "БОЛЬНОЙ: меньше трёх версий настройкой не оставить, больше — можно",
                     got == {"1": "3", "0": "3", "нет": "3", "7": "7"}, got)
    disk.PROBE.check("A27", "тома этой уборкой не снимаются", "--тома " not in seen.read_text(encoding="utf-8"), "")


disk.CASES = (
    ("A25", "цепочка копии: карточка, список, кнопки, исполнение", case_a25),
    ("A26", "полный диск не проходит молча", case_a26),
    ("A27", "настройка не ослабляет защиту образов", case_a27),
)

if __name__ == "__main__":
    sys.exit(disk.main())
