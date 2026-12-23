#!/usr/bin/env python3
"""Приёмка не держит лок карты, пока гоняет проверки, и не пишет владельцу выше потолка.

Находка sample-11 23.12.2026: демон acceptance-watch держал dev-map.lock весь
прогон (35–47 минут), и никто не мог поправить ни одной карточки; а при очереди
«владельцу 880» и потолке 5 владельцу всё равно уходили сообщение и список.

Ещё: владельцу уходит число записанного, а судья, не дошедший до записи, — авария.

Стенд свой: дерево с КОПИЯМИ acceptance.py и archive-map.py (они ищут карту от своего
места), настоящий писатель тревог, подставной канал. Пока идёт долгая проверка, проба
сама берёт лок и правит карту — как сосед-писатель.

    python3 scripts/test_acceptance_map_lock.py

Двери для мутаций:
    HARNESS_ACCEPTANCE       путь acceptance.py под пробой
    PROBE_ACCEPTANCE_WATCH   путь демона (копия кладётся рядом с подлинником)
    HARNESS_CARDS            путь cards.py для случая о скорости разбора
Последняя строка: `приёмка и лок карты: случаев N, падений F`.
"""
from __future__ import annotations

import fcntl
import importlib.util
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE / "lib"))
from selftest_cases import Cases  # noqa: E402

ACCEPTANCE = Path(os.environ.get("HARNESS_ACCEPTANCE") or HERE / "acceptance.py")
DEMON = Path(os.environ.get("PROBE_ACCEPTANCE_WATCH")
             or HERE.parent / "harness" / "demons" / "acceptance-watch.sh")
CARDS = Path(os.environ.get("HARNESS_CARDS") or HERE / "lib" / "cards.py")
OWNER_KEY = "acceptance-watch:owner-queue"
WAIT_SEC = 300
RUN_SEC = 600      # предел зависшего прогона, а не мера скорости: машина бывает занята

cases = Cases()
check = cases.check

# Проверка карточки: ключ slow:* ждёт отмашки пробы, прочие зелёные сразу.
CHECK_STUB = '''#!/usr/bin/env python3
import sys, time
from pathlib import Path
stand = Path(__file__).resolve().parents[2]
if "--is-green" not in sys.argv:
    with open(stand / "alerts", "a", encoding="utf-8") as log:
        log.write(" ".join(sys.argv[1:]) + "\\n")
    sys.exit(0)
key = sys.argv[sys.argv.index("--is-green") + 1]
if key.startswith("slow:"):
    (stand / "started").touch()
    deadline = time.monotonic() + 100
    while not (stand / "go").exists() and time.monotonic() < deadline:
        time.sleep(0.05)
print("ЗЕЛЁНОЕ " + key)
'''
# Перенос в архив, который сначала пробует взять лок карты, как это сделал бы сосед.
ARCHIVE_PROBE = '''#!/usr/bin/env python3
import fcntl, runpy, sys
from pathlib import Path
here = Path(__file__).resolve().parent
with open(LOCK, "a") as handle:
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        state = "свободен"
    except BlockingIOError:
        state = "занят"
(here.parents[1] / "archive-lock").write_text(state, encoding="utf-8")
sys.argv[0] = str(here / "archive-real.py")
runpy.run_path(sys.argv[0], run_name="__main__")
'''
CHANNEL_STUB = '#!/usr/bin/env bash\nprintf \'%s\\n\' "$*" >> "$STAND/sent"\n'
HEAD = 'version: 1\nlines:\n  - id: harness\n    layer: infra\n    name: "Ядро"\n    tasks:\n'


def green_card(name: str, key: str) -> str:
    return (f"      - id: {name}\n        status: test\n        title: \"{name} как было\"\n"
            f"        summary: \"x\"\n        проверка: {{ команда: \"python3 scripts/alert-task.py "
            f"--is-green {key}\", ждём: \"ЗЕЛЁНОЕ {key}\" }}\n")


def owner_card(name: str) -> str:
    return (f"      - id: {name}\n        status: test\n        title: \"{name}\"\n        summary: \"x\"\n"
            "        проверить_владельцу: \"вид на экране\"\n        как_проверить: \"открой панель\"\n")


class Stand:
    def __init__(self, root: Path, cards_text: str, real_writer: bool = False) -> None:
        self.root, self.proj, self.log = root, root / "proj", root / "log"
        scripts = self.proj / "scripts"
        scripts.mkdir(parents=True)
        (self.proj / "docs" / "приёмка").mkdir(parents=True)
        shutil.copy2(ACCEPTANCE, scripts / "acceptance.py")
        for name in ("archive-map.py", "hackathon.py"):
            shutil.copy2(HERE / name, scripts / name)
        (scripts / "lib").symlink_to(HERE / "lib")
        if real_writer:
            (scripts / "alert-task.py").symlink_to(HERE / "alert-task.py")
        else:
            (scripts / "alert-task.py").write_text(CHECK_STUB, encoding="utf-8")
        (scripts / "tg_send.sh").write_text(CHANNEL_STUB, encoding="utf-8")
        (scripts / "pre-commit-gate.sh").write_text("#!/usr/bin/env bash\nexit 0\n", encoding="utf-8")
        self.map = self.proj / "dev-map.yaml"
        self.archive = self.proj / "docs" / "dev-map-archive.yaml"
        self.map.write_text(HEAD + cards_text, encoding="utf-8")
        self.archive.write_text("version: 1\nlines:\n", encoding="utf-8")
        (root / "forms.yaml").write_text("по_имени: []\n", encoding="utf-8")
        (root / "install.conf").write_text(
            f'PROJECT_DIR="{self.proj}"\nLOG_DIR="{self.log}"\n', encoding="utf-8")
        (root / "harness.conf").write_text("OWNER_QUEUE_MAX=5\n", encoding="utf-8")
        self.lock = self.log / "locks" / "services" / "dev-map.lock"
        self.lock.parent.mkdir(parents=True)
        self.heartbeat = root / "hb" / "acceptance-watch"
        self.env = {**os.environ, "HARNESS_HOME": str(root), "STAND": str(root),
                    "HARNESS_INSTALL_CONF": str(root / "install.conf"),
                    "HARNESS_CONF": str(root / "harness.conf"), "PROJECT_DIR": str(self.proj),
                    "LOG_DIR": str(self.log), "HARNESS_LOG_DIR": str(self.log),
                    "HEARTBEAT_DIR": str(root / "hb"), "ACCEPTANCE_FORMS": str(root / "forms.yaml"),
                    "HARNESS_DEVMAP": str(self.map), "DEVMAP_ARCHIVE": str(self.archive),
                    "SERVICE_LOCKS_SUBDIR": "services", "HARNESS_ACTIVE_LINE": "harness",
                    "HARNESS_MAP_LOCK_WAIT": "20", "ACCEPTANCE_MUTATIONS_TIMEOUT": "20",
                    "ALERT_STAND_ROOT": str(os.getpid()), "PYTHONDONTWRITEBYTECODE": "1"}
        for name in ("HARNESS_IN_CHECKS_SLICE", "CLAUDE_CODE_SESSION_ID", "OWNER_QUEUE_MAX"):
            self.env.pop(name, None)

    def start(self, command: list) -> subprocess.Popen:
        return subprocess.Popen(command, cwd=self.proj, env=self.env, text=True,
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT)

    def demon(self, *args: str) -> tuple[int, str]:
        process = self.start(["bash", str(DEMON), *args])
        output = process.communicate(timeout=RUN_SEC)[0]
        return process.returncode, output

    def note(self, name: str) -> str:
        """След подставного канала (sent), писателя тревог (alerts), переноса (archive-lock)."""
        path = self.root / name
        return path.read_text(encoding="utf-8") if path.exists() else ""

    def sent(self) -> str:
        return self.note("sent")

    def cards(self) -> str:
        return self.map.read_text(encoding="utf-8") + self.archive.read_text(encoding="utf-8")

    def card(self, name: str) -> str:
        parts = self.cards().split(f"- id: {name}\n", 1)
        return parts[1].split("- id: ", 1)[0] if len(parts) == 2 else ""

    def alert_cards(self) -> int:
        return self.cards().count(f"источник: тревога:{OWNER_KEY}")


def neighbour_edits(stand: Stand) -> bool:
    """Сосед берёт лок без ожидания и правит карту; False — лок занят."""
    with open(stand.lock, "a", encoding="utf-8") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return False
        text = stand.map.read_text(encoding="utf-8")
        for old, new in (("t.edited как было", "t.edited правка соседа"),
                         ('title: "t.deep как было"', 'глубина: { уровень: хакатон }\n        title: "t.deep"'),
                         ("- id: t.moved\n        status: test", "- id: t.moved\n        status: wip"),
                         ("--is-green quick:recheck\", ждём: \"ЗЕЛЁНОЕ quick:recheck\"",
                          "--is-green quick:other\", ждём: \"ЗЕЛЁНОЕ quick:other\"")):
            assert text.count(old) == 1, old
            text = text.replace(old, new)
        text = text.replace(green_card("t.removed", "quick:removed"), "")
        stand.map.write_text(text + green_card("t.added", "quick:added"), encoding="utf-8")
    return True


def slow_run(root: Path, title: str, command_of) -> Stand:
    print(f"── правка соседа во время долгой проверки: {title} ──")
    stand = Stand(root, green_card("t.edited", "quick:edited") + green_card("t.moved", "quick:moved")
                  + green_card("t.recheck", "quick:recheck") + green_card("t.deep", "quick:deep")
                  + green_card("t.removed", "quick:removed") + green_card("t.slow", "slow:one"))
    archive = stand.proj / "scripts" / "archive-map.py"
    archive.rename(archive.with_name("archive-real.py"))
    archive.write_text(ARCHIVE_PROBE.replace("LOCK,", f"{str(stand.lock)!r},"), encoding="utf-8")
    process = stand.start(command_of(stand))
    deadline = time.monotonic() + WAIT_SEC
    while not (stand.root / "started").exists() and time.monotonic() < deadline:
        time.sleep(0.05)
    check(f"{title}: долгая проверка идёт", True, (stand.root / "started").exists())
    check(f"{title}: сосед взял лок и записал карту", True, neighbour_edits(stand))
    (stand.root / "go").touch()
    output = process.communicate(timeout=RUN_SEC)[0]
    check(f"{title}: прогон завершён кодом 0", 0, process.returncode)
    check(f"{title}: долгая карточка принята", True, "status: принято" in stand.card("t.slow"))
    check(f"{title}: правка соседа цела, исход записан", (True, True),
          ("правка соседа" in stand.card("t.edited"), "status: принято" in stand.card("t.edited")))
    check(f"{title}: новая карточка соседа цела", True, "status: test" in stand.card("t.added"))
    check(f"{title}: смена статуса соседом не затёрта", True, "status: wip" in stand.card("t.moved"))
    check(f"{title}: сменилась проверка — вердикт по старой не записан", True,
          "status: test" in stand.card("t.recheck"))
    skipped = [line for line in output.splitlines() if "пропущено: " in line]
    check(f"{title}: сменилась глубина — исход не записан", True, "status: test" in stand.card("t.deep"))
    check(f"{title}: удалённая соседом карточка не воскресла", "", stand.card("t.removed"))
    check(f"{title}: пропуски названы в журнале", ["t.deep", "t.moved", "t.recheck", "t.removed"],
          sorted(name for name in ("t.deep", "t.edited", "t.moved", "t.recheck", "t.removed", "t.slow")
                 if any(name in line for line in skipped)))
    return stand


def crashed(stand: Stand, title: str, *args: str) -> None:
    """Прогон без записи в карту — авария: ни метки, ни чисел владельцу, ни гашения тревог."""
    code, output = stand.demon(*args)
    check(f"{title}: код аварии, а не «есть провалы»", True, code > 1 and code != 75)
    check(f"{title}: журнал называет отказ", True, "ОТКАЗ: приёмка упала" in output)
    check(f"{title}: метки жизни нет", False, stand.heartbeat.exists())
    check(f"{title}: чисел владельцу нет, авария заводит карточку", (False, True),
          ("принято=" in stand.sent(), "--task acceptance-watch:crash" in stand.sent()))
    check(f"{title}: тревоги не погашены", "", stand.note("alerts"))


def judge_crash(root: Path) -> None:
    print("── судья упал или не записал ──")
    stand = Stand(root / "write", green_card("t.one", "quick:one") + green_card("t.slow", "slow:one"))
    stub = stand.proj / "scripts" / "alert-task.py"
    # Последняя проверка портит карту: читать её под локом будет уже нельзя.
    stub.write_text(CHECK_STUB + f"if key == 'slow:one':\n    open({str(stand.map)!r}, 'ab').write(b'\\xff')\n",
                    encoding="utf-8")
    (stand.root / "go").touch()
    crashed(stand, "исключение при записи")

    stand = Stand(root / "broken", green_card("t.one", "quick:one"))
    stand.map.write_text(HEAD + "      - id: [оборвано\n", encoding="utf-8")
    crashed(stand, "битая карта на старте")

    stand = Stand(root / "silent", green_card("t.one", "quick:one"))
    (stand.proj / "scripts" / "acceptance.py").write_text(
        "print('{\"итог\": {\"доказано\": 1}}')\n", encoding="utf-8")
    crashed(stand, "судья не назвал записанное")


def dry_run(root: Path) -> None:
    print("── сухой прогон ──")
    stand = Stand(root / "above", "".join(owner_card(f"t.own-{n}") for n in range(6)))
    before = stand.cards()
    code, _ = stand.demon("--сухой")
    check("сухой: код 0", 0, code)
    check("сухой: карта и архив не тронуты", before, stand.cards())
    check("сухой: тревоги не заведены и не погашены", "", stand.note("alerts"))
    stand = Stand(root / "within", owner_card("t.own"))
    stand.demon("--сухой")
    code, _ = stand.demon()
    check("сухой: состав очереди не запомнен, боевой шлёт список", (0, True),
          (code, "очередь-владельца.md" in stand.sent()))
    stand = Stand(root / "broken", "      - id: [оборвано\n")
    code, _ = stand.demon("--сухой")
    check("сухой: судья упал — код аварии, карточку никто не заводит", (True, "", ""),
          (code > 1, stand.sent(), stand.note("alerts")))


def busy_at_write(root: Path) -> None:
    print("── лок занят к моменту записи ──")
    stand = Stand(root, green_card("t.one", "quick:one"))
    stand.env["HARNESS_MAP_LOCK_WAIT"] = "1"
    before = stand.map.read_text(encoding="utf-8")
    with open(stand.lock, "a", encoding="utf-8") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        code, output = stand.demon()
    check("лок занят: демон вышел честно, кодом 0", 0, code)
    check("лок занят: карта не тронута", before, stand.map.read_text(encoding="utf-8"))
    check("лок занят: причина в журнале", True, "лок карты занят" in output)
    check("лок занят: метка жизни стоит", True, stand.heartbeat.exists())
    check("лок занят: владельцу ничего", "", stand.sent())


def owner_ceiling(root: Path) -> None:
    print("── потолок очереди владельца ──")
    above = "".join(owner_card(f"t.own-{n}") for n in range(6))
    stand = Stand(root, above, real_writer=True)
    for attempt in ("первый прогон", "повтор"):
        code, output = stand.demon()
        check(f"выше потолка, {attempt}: код 0", 0, code)
        check(f"выше потолка, {attempt}: владельцу ноль сообщений и файлов", "", stand.sent())
        check(f"выше потолка, {attempt}: карточка строителю ровно одна", 1, stand.alert_cards())
    check("выше потолка: журнал называет очередь и потолок", True, "6 выше потолка 5" in output)

    text = stand.map.read_text(encoding="utf-8")
    stand.map.write_text(text.replace(owner_card("t.own-5"), ""), encoding="utf-8")
    code, _ = stand.demon()
    check("ровно потолок: код 0", 0, code)
    check("ровно потолок: сообщение владельцу ушло", True, "владельцу=5" in stand.sent())
    check("ровно потолок: список ушёл файлом", True,
          "--file" in stand.sent() and "очередь-владельца.md" in stand.sent())
    green = subprocess.run([sys.executable, str(HERE / "alert-task.py"), "--is-green", OWNER_KEY],
                           env=stand.env, capture_output=True, text=True, timeout=60)
    check("ровно потолок: тревога строителю погашена", 0, green.returncode)


def split_speed() -> None:
    print("── разбор карты на карточки линеен ──")
    spec = importlib.util.spec_from_file_location("cards_under_test", CARDS)
    cards = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(cards)

    def cpu(count: int) -> float:
        text = HEAD + "".join(green_card(f"t.n{n}", "quick:x") for n in range(count))
        spent = []
        for _ in range(9):     # лучший из девяти: соседи по машине дают выбросы
            began = time.process_time()
            assert len(cards.блоки(text)) == count + 1     # и сама линия
            spent.append(time.process_time() - began)
        return min(spent)

    # Вчетверо больше карточек: линейно — вчетверо дольше, квадратично — в 16 раз.
    check("разбор: карта вчетверо больше — не дольше чем в 8 раз", True, cpu(800) < 8 * cpu(200))


def main() -> int:
    with tempfile.TemporaryDirectory(prefix="acceptance-map-lock-") as tmp:
        root = Path(tmp)
        stand = slow_run(root / "a", "демон", lambda stand: ["bash", str(DEMON)])
        check("демон: владельцу ушло число записанного, а не доказанного", True, "принято=2 " in stand.sent())
        check("демон: во время переноса в архив лок карты занят", "занят", stand.note("archive-lock"))
        slow_run(root / "b", "прибор", lambda stand: [
            sys.executable, str(stand.proj / "scripts" / "acceptance.py"), "--применить"])
        judge_crash(root / "e")
        dry_run(root / "f")
        busy_at_write(root / "c")
        owner_ceiling(root / "d")
        split_speed()
    print(f"приёмка и лок карты: случаев {cases.paths}, падений {cases.failures}")
    return 0 if cases.ok else 1


if __name__ == "__main__":
    sys.exit(main())
