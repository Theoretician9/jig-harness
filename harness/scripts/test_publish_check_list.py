#!/usr/bin/env python3
"""Пробы чек-листа выпуска (`publish.sh --чек-лист`) — до кода.

Слово владельца 24.11.2026: «чтобы релизы проще и быстрее выпускались, чтобы эти ворота
не тормозили а сразу все что надо по ним как по чек листу все было сделано». Выпуск
0.15.0 шёл 5 кругов ворот поезда по ~45 мин, и каждый круг ловил ОДНУ мелочь, видную
за минуты до ворот. Договор — спека задачи (каталог задачи в .tasks, имя — в трейлере Dev-Map коммита):

* `--чек-лист` прогоняет быстрые замки — заметки и номер (6в), секреты (5), чистоту
  сборки (6) с обезличенным прошлым CHANGELOG, заметки релиза (6б),
  непроверенные статусы и запись пропуска (3), согласие (2) — и печатает ВСЕ находки
  одним списком, не останавливаясь на первой; строка итога
  «=== чек-лист выпуска: находок N, секунд S ===», находки — под ней; код 0 — чисто, 1 — находки.
* Ворот (gates.sh) не зовёт, в канал не пишет, общий каталог сборки не трогает.
* `--поезд` и `--проверка` зовут его первым шагом: при находках — отказ до среза и ворот.

Слово владельца 01.12.2026: «Всё, что тормозит сейчас поезд собери и исправь системно, чтобы
больше не повторялось, чек лист выпуска дополни». Поезда 6–13 теряли по 75–95 минут ворот на
вердиктах, видных за минуты до них (свод — тормоза-поезда-01-12.md в каталоге задачи):

* п.1 — замок 3 поезда судится ДО ворот окончательно: нет согласия поезда (строки
  «основание: согласие поезда» у судьи с `--поезд-итог` — итог допуска хода) — находка с задачами в первой
  строке; согласие поезда есть — не находка, оглашение после ворот. Запись пропуска поезду не
  основание (едет без слова владельца, ORDERS 03.12–04.12); сбой вызова судьи — повтор, а не
  отказ, держится — находка «вызов согласия поезда упал».
* п.2 — «живое на машине» (выборка `--живое` по разнице прошлый выпуск..master проекта,
  те же проверки, что train_live после ворот) — в чек-листе; красное — находка.
* п.3 — замок 6г (типовая копия) — в чек-листе; красная типовая — находка, ворота не начаты.
  У поезда полный стенд 6г идёт фоном рядом с воротами (часы поезда 12.12: перед воротами он стоил
  10–12 мин хода); красная типовая держит ход отказом 6г после ворот. Чек-лист и 6г поезда пишут
  train.stage начала и конца в журнал поезда.
* п.10 — запись пропуска годна, если переживёт поезд: оценка длины поезда — наибольшая
  «секунды.всего» недавних ходов журнала поезда (не меньше пола CHECKLIST_WAIVER_MARGIN_SEC)
  плюс предел ожидания замка очереди слияния (MERGE_QUEUE_WAIT_MIN).

Каждый случай строит свой двор: пакет, удалённый с публичной веткой, проект с картой и
трейлерами, журнал, стенд с КОПИЕЙ publish.sh (дверь паспорта — HARNESS_DOOR_STAND_HOME).
Боевые данные не читаются. Дверь мутации — PUBLISH_UNDER_TEST (копия publish.sh).

Прогон (только фоном, через пул): bash scripts/heavy-slot.sh -- python3 scripts/test_publish_check_list.py [префикс случая…]
[--шард i/N] [--список]; ворота гонят частями (check-shards.yaml).
Итог: «ЧЕК-ЛИСТ ВЫПУСКА: случаев N, неудач M», код 0/1.
"""
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from datetime import date, datetime, timedelta
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE / "lib"))
from case_shards import take_shard  # noqa: E402

PUBLISH = Path(os.environ.get("PUBLISH_UNDER_TEST") or HERE / "publish.sh")
# Судьи, которых чек-лист зовёт рядом с собой (SCRIPTS_REAL стенда): настоящие, ссылкой.
LINKED = ("build-public.py", "version.py", "check-release-notes.py", "check-public-clean.py",
          "gates-quarantine.py", "vitrina_status.py", "service-only-diff.py", "judge-slice.sh")
CARD_DONE = "hr.ck-done"
CARD_TEST = "hr.ck-test"
CARD_QUAR = "hr.ck-quarantine"
SUMMARY = re.compile(r"=== чек-лист выпуска: находок (\d+), секунд (\d+) ===")
GIT_ID = ["-c", "user.name=t", "-c", "user.email=t@t"]


# Своя, не lib/stand.py: отказ git здесь — AssertionError, и его ловят как провал случая
# (`except (AssertionError, …)`) прогоны этой пробы и трёх проб, что берут git отсюда
# (test_train_bridge_shadow, test_train_takes_master_gates, test_train_takes_typical_copy);
# отказ стенда — RuntimeError, он ронял бы весь прогон вместо одного случая.
def git(where: Path, *args: str, env: dict | None = None) -> str:
    proc = subprocess.run(["git", "-C", str(where), *GIT_ID, *args], capture_output=True, text=True,
                          env={**os.environ, **(env or {})}, timeout=60)
    assert proc.returncode == 0, f"git {' '.join(args)} в {where}: {proc.stderr}"
    return proc.stdout.strip()


def write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def notes(title: str) -> str:
    return (f"# Что нового\n\n## {date.today().isoformat()} — {title}\n\n### Исправлено\n\n"
            "- Сессия больше не обрывается.\n\n### Что изменилось для вас\n\n- Ничего делать не нужно.\n")


# Имя настоящей проверки ворот: о сроке записи на проверку, которой в воротах нет, карантин молчит.
LIVE_CHECK = "чек-лист выпуска"


class Yard:
    """Двор одного случая. Чистый по умолчанию: каждая порча — свой метод."""

    def __init__(self, root: Path):
        self.d = root
        self.package, self.build = root / "пакет", root / "сборка"
        self.project, self.log, self.stand = root / "проект", root / "лог", root / "стенд"
        self.remote = root / "удалённый.git"
        self.build_before = None
        self._package()
        self._public_branch()
        self._project()
        self._stand()

    def _package(self):
        p = self.package
        write(p / "harness/CLAUDE.md", "# харнес\n@STATE.md\n")
        write(p / "harness/STATE.md", "состояние\n")
        write(p / "harness/self/core.json", "{}\n")
        write(p / "harness/память/TONE.md", "# ТОН\nзамер речи\n")
        write(p / "harness/шаблоны-задач/ТОН-заготовка.md", "# ТОН\n\n<!-- потолки: мягкий=700 жёсткий=1500 -->\n")
        write(p / "harness/config/public-build.yaml",
              "исключить: []\nзаменить_шаблоном:\n  harness/память/TONE.md: harness/шаблоны-задач/ТОН-заготовка.md\n"
              "обезличить_ключи: [PROJECT_DIR]\nоставить: [harness/CLAUDE.md]\n")
        write(p / "ЧТО-НОВОГО.md", notes("Выпуск 0.1.1: первый"))
        git(self.d, "init", "-q", "-b", "master", str(p))
        git(p, "add", "-A")
        git(p, "commit", "-qm", "проба")
        subprocess.run(["git", "init", "-q", "--bare", str(self.remote)], check=True)
        git(p, "remote", "add", "jig", str(self.remote))

    def _public_branch(self):
        # Публичная ветка: точка отсечки замка 3 — её дата, давняя. Прошлый выпуск — коммит с VERSION
        # и тегом на удалённом (release_tags.last_release): по нему 6г берёт старое дерево, номер
        # нового выпуска — следующий патч, тег совпадает с записью журнала поезда.
        seed = self.d / "прошлое"
        write(seed / "README.md", "прошлый выпуск\n")
        write(seed / "VERSION", "0.1.0\n")
        git(self.d, "init", "-q", "-b", "master", str(seed))
        git(seed, "add", "-A")
        old = {"GIT_AUTHOR_DATE": "2026-01-01T00:00:00+05:00", "GIT_COMMITTER_DATE": "2026-01-01T00:00:00+05:00"}
        git(seed, "commit", "-qm", "прошлый выпуск", env=old)
        git(seed, "tag", "v0.1.0")
        git(seed, "push", "-q", str(self.remote), "HEAD:master", "v0.1.0")

    def _project(self):
        p = self.project
        self.devmap(test_status="done")
        write(p / "harness/config/gates-quarantine.yaml", "карантин: []\n")
        write(p / "harness/config/release-train.yaml", "ядро_потолок_мин: 1\nвыбор: { потолок_мин: 1 }\n")
        self._live_stubs()
        git(self.d, "init", "-q", "-b", "master", str(p))
        git(p, "add", "-A")
        git(p, "commit", "-qm", "карта")
        self.prev_release = git(p, "rev-parse", "HEAD")
        git(p, "commit", "-q", "--allow-empty", "-m", f"задача\n\nDev-Map: {CARD_DONE}")
        git(p, "commit", "-q", "--allow-empty", "-m", f"задача вторая\n\nDev-Map: {CARD_TEST}")
        self.log.mkdir()
        # Прошлый выпуск — запись журнала поезда: от неё живое судится по разнице, как у train_live.
        self.journal_row("выпущен", 600, project=self.prev_release, tag="v0.1.0")

    def _live_stubs(self):
        # Живое (train_live) зовёт выбор и ворота ПРОЕКТА, не стенда: свои двери, свой журнал вызовов.
        # Красное живое — файл «живое-красное» двора.
        d = self.d
        write(self.project / "scripts/select-checks.py",
              "import pathlib, sys\n"
              f"pathlib.Path({str(d / 'живое-звали')!r}).open('a').write('выбор ' + ' '.join(sys.argv[1:]) + '\\n')\n"
              "print('журналы: диск' if '--живое' in sys.argv else '')\n")
        write(self.project / "scripts/gates.sh",
              f'#!/bin/sh\necho "живые-ворота $*" >> "{d}/живое-звали"\n'
              f'if [ -e "{d}/живое-красное" ]; then\n'
              '  echo "  ПЛОХО · журналы: диск (код 1)"\n'
              '  echo "=== итог: зелёных 0, красных 1, секунд 1 ==="\n  exit 1\nfi\n'
              'echo "=== итог: зелёных 1, красных 0, секунд 1 ==="\n')

    def journal_row(self, state: str, seconds: int, project: str = "", tag: str = ""):
        row = {"v": 1, "ts": time.strftime("%Y-%m-%dT%H:%M:%S+05:00"), "src": "scripts/publish.sh",
               "event": "train.step", "outcome": "ok" if state == "выпущен" else "refused",
               "data": {"состояние": state, "срез_проекта": project or self.prev_release, "срез_пакета": "",
                        "тег": tag, "секунды": {"ядро": 0, "выбор": seconds, "всего": seconds}}}
        with (self.log / "release-train.jsonl").open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")

    def devmap(self, test_status: str):
        write(self.project / "dev-map.yaml",
              "version: 1\nmilestones:\n  - id: ms.ck\nlines:\n  - id: ln.ck\n    tasks:\n"
              f"      - id: {CARD_DONE}\n        status: done\n        title: проверенная\n"
              f"      - id: {CARD_TEST}\n        status: {test_status}\n        title: вторая\n"
              f"      - id: {CARD_QUAR}\n        status: plan\n        title: карантинная\n")

    def _stand(self):
        s = self.stand / "scripts"
        s.mkdir(parents=True)
        (s / "publish.sh").write_bytes(PUBLISH.read_bytes())
        (s / "lib").symlink_to(HERE / "lib")
        (s / "check-secrets.sh").write_bytes((HERE / "check-secrets.sh").read_bytes())
        for name in LINKED:
            (s / name).symlink_to(HERE / name)
        # Подставные двери: согласие — код из файла двора; ворота, канал и типовая копия — метки
        # «звали»: чек-лист их звать не должен.
        write(s / "deploy_guard.py",
              "import pathlib, sys\nd = pathlib.Path(%r)\n" % str(self.d)
              + "(d / 'согласие-звали').open('a').write(' '.join(sys.argv[1:]) + '\\n')\n"
              "if '--поезд-итог' in sys.argv and (d / 'сбоев-согласия').exists():\n"
              "    n = int((d / 'сбоев-согласия').read_text())\n"
              "    if n > 0:\n"
              "        (d / 'сбоев-согласия').write_text(str(n - 1))\n"
              "        print('Traceback (most recent call last):\\nOSError: проба-сбой-вызова', file=sys.stderr)\n"
              "        sys.exit(1)\n"
              "if '--поезд-итог' in sys.argv and (d / 'согласие-поезда').exists():\n"
              "    print('основание: согласие поезда'); sys.exit(0)\n"
              "if '--поезд-согласие' in sys.argv and (d / 'согласие-поезда').exists():\n"
              "    print('' if (d / 'без-предмета').exists() else 'предмет: подставной')\n"
              "    print('основание: согласие поезда'); sys.exit(0)\n"
              "rc = int((d / 'согласие-код').read_text()) if (d / 'согласие-код').exists() else 0\n"
              "print('согласия нет (подставной судья)' if rc else 'предмет: подставной')\nsys.exit(rc)\n")
        for name in ("gates.sh", "tg_send.sh"):
            write(s / name, f'#!/bin/sh\necho "{name} $*" >> "{self.d}/звали"\n')
        # Метка «6г-после-ворот» двора: вердикт 6г — лишь после строки «ворота зелёные» журнала поезда.
        # Красная 6г гасит идущие ворота (т2б); случай «ворота зелёные, 6г красна» без метки — гонка,
        # которую под нагрузкой выигрывает 6г.
        wait_gates = ("if (d / '6г-после-ворот').exists():\n"
                      "    import time as _t; _j = pathlib.Path(%r); _end = _t.time() + 120\n"
                      "    while _t.time() < _end and not (_j.exists() and '\"ворота зелёные\"' in _j.read_text()):\n"
                      "        _t.sleep(0.2)\n" % str(self.log / "release-train.jsonl")
                      # Метка «6г-после-ядра»: вердикт 6г — когда команда ядра ворот уже пошла (файл «ядро-идёт»).
                      + "if (d / '6г-после-ядра').exists():\n"
                      "    import time as _t; _end = _t.time() + 300\n"
                      "    while _t.time() < _end and not (d / 'ядро-идёт').exists():\n"
                      "        _t.sleep(0.2)\n")
        # Типовая копия (6г): код — из файла «типовая-код» двора, сон — из «типовая-сон»; звали — с
        # доводами; старт и конец полного стенда — эпохой. «--ключ» отвечает сразу, как настоящий судья:
        # иначе ключ стоил бы полного сна и коду, и вердикт хода по ключу не складывался бы.
        write(s / "check-typical-copy.py",
              "import pathlib, sys\nd = pathlib.Path(%r)\n" % str(self.d)
              + "(d / 'звали').open('a').write('типовая ' + ' '.join(sys.argv[1:]) + '\\n')\n"
              "if '--ключ' in sys.argv:\n"
              "    import hashlib; print(hashlib.sha256(' '.join(sys.argv[2:]).encode()).hexdigest()); sys.exit(0)\n"
              "if '--из-кэша' in sys.argv: sys.exit(3)\n"
              "if '--запомнить' in sys.argv: sys.exit(0)\n"
              "if '--повтор-красных' in sys.argv:\n"
              "    rc = int((d / 'повтор-код').read_text()) if (d / 'повтор-код').exists() else 0\n"
              "    print('типовая копия: ещё красная «устройство»' if rc else 'типовая копия: красных прошлого отказа нет')\n"
              "    sys.exit(rc)\n"
              "import time\n(d / 'типовая-старт').write_text(str(time.time()))\n"
              + wait_gates +
              "time.sleep(float((d / 'типовая-сон').read_text()) if (d / 'типовая-сон').exists() else 0)\n"
              "(d / 'типовая-конец').write_text(str(time.time()))\n"
              "rc = int((d / 'типовая-код').read_text()) if (d / 'типовая-код').exists() else 0\n"
              "print('типовая копия: новая красная «библиотека процессов»' if rc "
              "else 'типовая копия: новых красных нет')\nsys.exit(rc)\n")
        # Клиент runner (вид «типовая»): код — из «runner-код», сон — из «runner-сон»; метки старта
        # и конца — эпохой; дерево сборки, пропавшее до конца, — метка «сборка-пропала».
        write(s / "remote-run.py",
              "import pathlib, sys, time\nd = pathlib.Path(%r)\n" % str(self.d)
              + "(d / 'звали').open('a').write('runner ' + ' '.join(sys.argv[1:]) + '\\n')\n"
              "(d / 'runner-старт').write_text(str(time.time()))\n"
              + wait_gates +
              "time.sleep(float((d / 'runner-сон').read_text()) if (d / 'runner-сон').exists() else 0)\n"
              "new = sys.argv[sys.argv.index('--новое') + 1]\n"
              "if not pathlib.Path(new).is_dir(): (d / 'сборка-пропала').write_text(new)\n"
              "(d / 'runner-конец').write_text(str(time.time()))\n"
              "rc = int((d / 'runner-код').read_text()) if (d / 'runner-код').exists() else 0\n"
              "if rc == 10: print('runner недоступен: проба — прогон локально', file=sys.stderr)\n"
              "elif rc == 11: print('runner: потолок вышел (проба)', file=sys.stderr)\n"
              "else: print('типовая копия: новая красная «на runner»' if rc else 'типовая копия: новых красных нет (runner)')\n"
              "sys.exit(rc)\n")
        # Подпись тега (П10): у двора свой ключ в паспорте стенда; ключа машины проба не касается.
        key = self.stand / "ключ-выпуска"
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", "proba", "-f", str(key)],
                       check=True, stdin=subprocess.DEVNULL, capture_output=True)
        write(self.stand / "install.conf",
              f'PROJECT_DIR="{self.project}"\nAGENT_USER="подставной"\nLOG_DIR="{self.log}"\n'
              f'PROJECT_NAME="Подставной"\nTG_CHAT_ID="100000001"\nPRODUCT_DIR="tovar"\n'
              f'STARTER_DIR="{self.package}"\nRELEASE_SIGNING_KEY_FILE="{key}"\n')
        write(self.stand / "harness.conf",
              f'PUBLIC_REMOTE="jig"\nPUBLIC_BRANCH="master"\nPUBLIC_BUILD_DIR="{self.build}"\n'
              'PUBLIC_COMMIT_NAME="проба-харнес"\nPUBLIC_COMMIT_EMAIL="proba@harness.local"\n'
              'MERGE_QUEUE_WAIT_MIN="1"\n')

    # ── порча: одна находка на метод ──
    def package_commit(self, rel: str, text: str, title: str = "правка"):
        write(self.package / rel, text)
        git(self.package, "add", "-A")
        git(self.package, "commit", "-qm", title)

    def spoil_notes_number(self):
        self.package_commit("ЧТО-НОВОГО.md", notes("Выпуск 0.2.0: не тот номер"))

    def spoil_secret(self):
        shape = 'TOKEN = "%s:AA%s"'  # не-секрет: образец формы, собирается из кусков
        self.package_commit("harness/тайна.py", shape % ("12345678", "a" * 33) + "\n")

    def spoil_trace(self):
        self.package_commit("harness/след.py", f'ПУТЬ = "{self.project}"\n')

    def spoil_release_title(self):
        # Прошлая секция CHANGELOG публичной ветки называет установку. Сборщик сносит файл из дерева
        # (замок 6 чист), version.py --оформить возвращает его из HEAD сборки — ловит только 6б.
        # Заголовок нового коммита для этого не годится: version.py сам снимает строки со следом
        # по своему паспорту, и проба зеленела, лишь пока он читал паспорт машины, а не стенда.
        git(self.d, "clone", "-q", "-o", "jig", str(self.remote), str(self.build))
        write(self.build / "CHANGELOG.md", "# Журнал изменений\n\n## [0.0.9] — 2026-01-01\n\n- правка под Подставной\n")
        old = {"GIT_AUTHOR_DATE": "2026-01-01T00:00:00+05:00", "GIT_COMMITTER_DATE": "2026-01-01T00:00:00+05:00"}
        git(self.build, "add", "-A")
        git(self.build, "commit", "-qm", "прошлый выпуск с журналом", env=old)
        git(self.build, "push", "-q", "jig", "HEAD:master")
        write(self.build / ".публичная-сборка", "")  # метка: сборщик пишет только в свой каталог
        # Файла на диске нет, как после rsync --delete сборщика: журнал живёт только в HEAD сборки.
        (self.build / "CHANGELOG.md").unlink()
        # FETCH_HEAD до прогона: fetch точки отсечки иначе добавит файл, и «тихо» судило бы его.
        git(self.build, "fetch", "-q", "jig")

    def quarantine_entry(self, gate: str, made_days: int, due_days: int):
        today = date.today()
        write(self.project / "harness/config/gates-quarantine.yaml",
              f'карантин:\n  - гейт: "{gate}"\n    карточка: {CARD_QUAR}\n'
              f'    заведено: "{(today + timedelta(days=made_days)).isoformat()}"\n'
              f'    срок: "{(today + timedelta(days=due_days)).isoformat()}"\n    причина: "проба"\n')

    def spoil_quarantine(self):
        # Стоп поезда — только запись, которая уже не действует (срок вчера).
        self.quarantine_entry("просроченная", -3, -1)

    def quarantine_due_today(self):
        # Запись действует до полуночи: запас до срока < суток — тревога смене, не находка.
        self.quarantine_entry(LIVE_CHECK, -2, 0)

    def alert_calls(self) -> list:
        f = self.d / "тревоги"
        return [json.loads(l) for l in f.read_text(encoding="utf-8").splitlines()] if f.exists() else []

    def spoil_status(self):
        self.devmap(test_status="test")

    def waiver(self, until_sec: int):
        now = int(time.time())
        write(self.log / "publish-gates-waiver.json", json.dumps(
            {"слово": "без прогона полного", "id_входящего": "1793351076.532892567", "причина": "проба",
             "выдана": now - 60, "до": now + until_sec}, ensure_ascii=False))

    def refuse_consent(self):
        write(self.d / "согласие-код", "1\n")

    def train_consent(self):
        write(self.d / "согласие-поезда", "")

    def consent_call_fails(self, times: int):
        """Первые times вызовов судьи с --поезд-итог падают исключением (код 1, трасса)."""
        write(self.d / "сбоев-согласия", f"{times}\n")

    def train_consent_calls(self) -> int:
        f = self.d / "согласие-звали"
        return sum("--поезд-итог" in l for l in f.read_text(encoding="utf-8").splitlines()) if f.exists() else 0

    def spoil_typical(self):
        write(self.d / "типовая-код", "1\n")

    def spoil_live(self):
        write(self.d / "живое-красное", "")

    def runner(self, kinds: str = "", shadow: str = "", code: int = 0, sleep: float = 0):
        with (self.stand / "harness.conf").open("a", encoding="utf-8") as conf:
            conf.write(f'RUNNER_KINDS="{kinds}"\nRUNNER_SHADOW="{shadow}"\n')
        write(self.d / "runner-код", f"{code}\n")
        write(self.d / "runner-сон", f"{sleep}\n")

    def shadow_pairs(self) -> list:
        where = self.stand / "state/runner/тень-6г"
        return [json.loads(p.read_text(encoding="utf-8")) for p in sorted(where.glob("*.json"))] if where.is_dir() else []

    def queue_wait_min(self, minutes: int):
        conf = self.stand / "harness.conf"
        text = conf.read_text(encoding="utf-8").replace('MERGE_QUEUE_WAIT_MIN="1"', f'MERGE_QUEUE_WAIT_MIN="{minutes}"')
        assert f'MERGE_QUEUE_WAIT_MIN="{minutes}"' in text, text
        conf.write_text(text, encoding="utf-8")

    def live_called(self) -> str:
        f = self.d / "живое-звали"
        return f.read_text(encoding="utf-8") if f.exists() else ""

    def run(self, *args: str, extra_env: dict | None = None):
        self.build_before = self.build_files()
        tmp = self.d / "tmp"
        tmp.mkdir(exist_ok=True)
        env = {**os.environ, **(extra_env or {}), "TMPDIR": str(tmp), "HARNESS_DOOR_STAND_HOME": str(self.stand),
               "HARNESS_ALERT_TASK": str(self._alert_door())}
        for key in ("PROJECT_DIR", "HARNESS_STARTER", "LOG_DIR", "HARNESS_LOG_DIR"):
            env.pop(key, None)
        t0 = time.time()
        proc = subprocess.run(["bash", str(self.stand / "scripts/publish.sh"), *args], capture_output=True,
                              text=True, env=env, timeout=600)
        return proc.returncode, proc.stdout + proc.stderr, time.time() - t0

    def _alert_door(self) -> Path:
        """Писатель задач тревог (дверь HARNESS_ALERT_TASK): вызовы — строками в «тревоги» двора."""
        door = self.d / "alert-task-подмена"
        if not door.exists():
            write(door, f"#!{sys.executable}\nimport json, sys\n"
                        f"open({str(self.d / 'тревоги')!r}, 'a', encoding='utf-8')"
                        ".write(json.dumps(sys.argv[1:], ensure_ascii=False) + '\\n')\n")
            door.chmod(0o755)
        return door

    def build_files(self):
        if not self.build.exists():
            return None
        return sorted(p.relative_to(self.build).as_posix() for p in self.build.rglob("*"))

    def called(self) -> str:
        f = self.d / "звали"
        return f.read_text(encoding="utf-8") if f.exists() else ""


def findings(out: str) -> int:
    m = SUMMARY.search(out)
    assert m, f"нет строки «=== чек-лист выпуска: находок N, секунд S ===»:\n{out}"
    return int(m.group(1))


def finding_list(out: str) -> str:
    """Находки печатаются ПОД строкой итога — одним списком."""
    return out[SUMMARY.search(out).end():]


def assert_quiet(y: Yard, out: str):
    called = y.called()
    assert "gates.sh" not in called, f"чек-лист звал ворота:\n{called}\n{out}"
    assert "tg_send.sh" not in called, f"чек-лист писал в канал:\n{called}\n{out}"
    assert called.count("типовая --старое") <= 1, f"чек-лист звал типовую копию (замок 6г) не однажды:\n{called}\n{out}"
    after = y.build_files()
    assert after == y.build_before, f"чек-лист тронул общий каталог сборки: {y.build_before} → {after}"


def case_clean(root: Path):
    # Зелёным оставит: чек-лист, молча пропускающий замок, — ловит перечень имён замков.
    y = Yard(root)
    rc, out, sec = y.run("--чек-лист")
    assert rc == 0 and findings(out) == 0, f"чистый двор — находки (код {rc}):\n{out}"
    for lock in ("замок 6в", "замок 5", "замок 6 ", "замок 6б", "замок 3", "замок 2",
                 "замок 6г", "живое судится на машине"):
        assert lock in out, f"«{lock}» не назван:\n{out}"
    assert sec < 120, f"чек-лист шёл {sec:.0f} с — дольше двух минут"
    assert_quiet(y, out)
    assert re.search(r"^типовая --старое \S+ --новое \S+$", y.called(), re.M), \
        f"чек-лист не звал типовую копию (6г) со старым и новым деревом:\n{y.called()}\n{out}"
    assert "живые-ворота" in y.live_called(), f"чек-лист не судил живое на машине:\n{y.live_called()}\n{out}"
    # Ключи runner пусты — 6г как до runner: клиент не зовётся, пар тени нет.
    assert "runner " not in y.called(), f"ключи runner пусты, а клиент runner звали:\n{y.called()}"
    assert not y.shadow_pairs(), f"ключи runner пусты, а пара тени записана: {y.shadow_pairs()}"


def one_finding(root: Path, spoil: str, *needles: str):
    y = Yard(root)
    getattr(y, spoil)()
    rc, out, _ = y.run("--чек-лист")
    assert rc == 1, f"{spoil}: код {rc}, а нужна находка:\n{out}"
    assert findings(out) == 1, f"{spoil}: находок не одна:\n{out}"
    tail = finding_list(out)
    for needle in needles:
        assert needle in tail, f"{spoil}: в списке находок нет «{needle}»:\n{tail}"
    assert_quiet(y, out)


def case_notes(root):
    one_finding(root, "spoil_notes_number", "6в", "0.2.0", "0.1.1")


def case_secret(root):
    one_finding(root, "spoil_secret", "замок 5")


def case_trace(root):
    one_finding(root, "spoil_trace", "замок 6", "PROJECT_DIR")


def case_release_title(root):
    one_finding(root, "spoil_release_title", "6б")


def case_quarantine(root):
    # Истёкший карантин — не замок поезда (П2): срок держит очередь слияния (продление
    # gates-quarantine.py --продлить), а не отказ выпуска. Строка или тревога о просрочке
    # допустима, находка — нет. Зелёным оставит: чек-лист, судящий «срок вышел» находкой, — код 1.
    y = Yard(root)
    y.spoil_quarantine()
    rc, out, _ = y.run("--чек-лист")
    assert rc == 0 and findings(out) == 0, f"истёкший карантин — находка (код {rc}):\n{out}"
    assert "просроченная" not in finding_list(out), f"карантин в списке находок:\n{out}"


def case_quarantine_due_soon_alerts(root):
    # Поезд стоял с 06.12 04:28: чек-лист судил находкой запись, которая ещё действовала
    # (истекает 07.12 24:00). Решение смены 07.12: запас до срока — тревога смене тем же
    # писателем задач, что у сторожа карантина; поезд не встаёт.
    # Зелёным оставит: прежний чек-лист — находка «истекает»; чек-лист без тревоги — пустые вызовы.
    y = Yard(root)
    y.quarantine_due_today()
    rc, out, _ = y.run("--чек-лист")
    assert rc == 0 and findings(out) == 0, f"действующая запись с запасом < суток — находка (код {rc}):\n{out}"
    assert f"тревога · карантин: {LIVE_CHECK}" in out, f"запас до срока не назван тревогой:\n{out}"
    calls = y.alert_calls()
    assert len(calls) == 1 and LIVE_CHECK in " ".join(calls[0]) and "--key" in calls[0], \
        f"тревога смене не ушла писателю задач: {calls}\n{out}"
    assert_quiet(y, out)


def case_status_no_waiver(root):
    one_finding(root, "spoil_status", "замок 3", CARD_TEST)


def case_status_waiver_ok(root):
    # Годная запись пропуска снимает замок 3 и называет срок: находки нет.
    y = Yard(root)
    y.spoil_status()
    y.waiver(5 * 3600)
    rc, out, _ = y.run("--чек-лист")
    assert rc == 0 and findings(out) == 0, f"годная запись пропуска — а находка (код {rc}):\n{out}"
    assert re.search(r"замок 3 .*до \d\d:\d\d", out), f"срок записи пропуска не назван:\n{out}"
    assert_quiet(y, out)


def case_status_waiver_expiring(root):
    # Запись истекает раньше, чем кончатся ворота поезда: замок 3 упадёт после них — находка сейчас.
    y = Yard(root)
    y.spoil_status()
    y.waiver(600)
    rc, out, _ = y.run("--чек-лист")
    assert rc == 1 and findings(out) == 1, f"запись на 10 минут — не находка (код {rc}):\n{out}"
    assert "замок 3" in finding_list(out), f"находка не про замок 3:\n{out}"


def case_all_at_once(root):
    # Все порчи сразу — все находки одним списком: чек-лист не останавливается на первой.
    y = Yard(root)
    for spoil in ("spoil_notes_number", "spoil_secret", "spoil_trace", "spoil_status"):
        getattr(y, spoil)()
    rc, out, _ = y.run("--чек-лист")
    assert rc == 1, f"все порчи — код {rc}:\n{out}"
    n = findings(out)
    tail = finding_list(out)
    for needle in ("6в", "замок 5", "замок 6", "замок 3"):
        assert needle in tail, f"в общем списке нет «{needle}» (находок {n}):\n{tail}"
    assert n >= 4, f"находок {n}, а порч четыре:\n{tail}"
    assert_quiet(y, out)


def case_check_mode_consent(root):
    # --проверка без поезда зовёт чек-лист первым: согласие для неё — находка, и находки
    # называются все сразу, ворота не зовутся.
    y = Yard(root)
    y.refuse_consent()
    y.spoil_status()
    rc, out, _ = y.run("--проверка")
    assert rc == 1, f"--проверка с находками — код {rc}:\n{out}"
    assert findings(out) == 2, f"--проверка: находок не две (согласие и замок 3):\n{out}"
    assert "замок 2" in finding_list(out), f"согласие не в списке находок:\n{out}"
    assert "замок 3" in finding_list(out), f"непроверенный статус не в списке находок:\n{out}"
    assert "gates.sh" not in y.called(), f"--проверка звала ворота при находках:\n{y.called()}"


def case_train_refuses_before_slice(root):
    # --поезд с находкой отказывает до среза и ворот; согласие поезду до ворот не находка:
    # кнопку он просит на срез после них.
    y = Yard(root)
    y.refuse_consent()
    y.spoil_notes_number()
    rc, out, _ = y.run("--поезд")
    assert rc == 1 and findings(out) == 1, f"--поезд: код {rc}, находок не одна:\n{out}"
    assert "срез: проект" not in out, f"--поезд резал срез при находках:\n{out}"
    assert "gates.sh" not in y.called(), f"--поезд звал ворота при находках:\n{y.called()}"


def case_train_refusal_names_findings(root):
    # Разбор 08.12: 6 отказов чек-листа без причины в release-train.jsonl — «красные» train.step
    # были пусты, находки жили только в текстовом логе. Поломка, которую ловит: отказ чек-листа
    # пишет шаг без названий находок.
    y = Yard(root)
    y.spoil_notes_number()
    rc, out, _ = y.run("--поезд")
    assert rc == 1 and findings(out) == 1, f"--поезд: код {rc}, находок не одна:\n{out}"
    rows = [json.loads(l) for l in (y.log / "release-train.jsonl").read_text(encoding="utf-8").splitlines()]
    steps = [r["data"] for r in rows if r.get("event") == "train.step"]
    assert steps and steps[-1].get("состояние") == "чек-лист" and "замок 6в" in (steps[-1].get("красные") or ""), \
        f"отказ чек-листа без названия находки в «красные»: {steps[-1:]}\n{out}"


# Предел строки находки в train.step: суть отказа — первая строка, хвост — в текстовом логе.
FINDING_LINE_MAX = 200
PRINTED_FINDING = re.compile(r"^\d+\. (.+?) — (.+)$", re.M)


def case_train_refusal_finding_lines(root):
    # Разбор 09.12: за 7 суток 307 из 317 отказов «publish.sh: чек-лист» в release-train.jsonl
    # называли лишь метку замка («замок 6в»), суть находки жила только в release-train.log без
    # времени. Договор: train.step несёт «находки» — список «метка: первая строка находки»,
    # по одной на находку, без хвоста подробностей, не длиннее FINDING_LINE_MAX.
    # Зелёной оставили бы: пустой список или одна метка (ловит равенство напечатанному списку),
    # только первая находка (порчи две), хвост подробностей в строке (ловит «\n»).
    y = Yard(root)
    y.spoil_notes_number()
    y.spoil_secret()
    rc, out, _ = y.run("--поезд")
    assert rc == 1 and findings(out) == 2, f"--поезд: код {rc}, находок не две:\n{out}"
    printed = [f"{label}: {first}" for label, first in PRINTED_FINDING.findall(finding_list(out))]
    assert len(printed) == 2, f"не разобраны напечатанные находки: {printed}\n{out}"
    rows = [json.loads(l) for l in (y.log / "release-train.jsonl").read_text(encoding="utf-8").splitlines()]
    steps = [r["data"] for r in rows if r.get("event") == "train.step"]
    assert steps and steps[-1].get("состояние") == "чек-лист", f"нет шага отказа чек-листа: {steps[-1:]}\n{out}"
    got = steps[-1].get("находки")
    assert isinstance(got, list) and got, f"train.step без «находки» — суть отказа только в текстовом логе: {steps[-1]}"
    assert all("\n" not in g and len(g) <= FINDING_LINE_MAX for g in got), \
        f"строка находки не одна или длиннее {FINDING_LINE_MAX}: {got}"
    assert sorted(got) == sorted(p[:FINDING_LINE_MAX] for p in printed), \
        f"«находки» train.step не равны напечатанным:\n шаг: {got}\n лог: {printed}"
    assert any(g.startswith("замок 6в: ") and "0.2.0" in g for g in got), f"нет сути находки 6в: {got}"
    assert "замок 6в" in (steps[-1].get("красные") or ""), f"«красные» потеряли метку замка: {steps[-1]}"


def case_train_unverified_promise(root):
    # F10: непроверенное поезд оглашает, только если замок 2 откроет СОГЛАСИЕ ПОЕЗДА. Согласие
    # поезда есть (судья с --поезд-итог печатает основание) — чек-лист не останавливает,
    # а называет число и условие. Находка 6в держит ход до среза: проба судит строку чек-листа.
    y = Yard(root)
    y.spoil_status()
    y.spoil_notes_number()
    y.train_consent()
    rc, out, _ = y.run("--поезд")
    assert rc == 1 and findings(out) == 1, f"--поезд: код {rc}, находок не одна (6в):\n{out}"
    assert "замок 3" not in finding_list(out), f"согласие поезда есть, а непроверенное — находка:\n{out}"
    line = next((s for s in out.splitlines() if s.startswith("замок 3 · поезд")), "")
    assert "непроверенных 1" in line, f"непроверенное не названо числом:\n{out}"
    assert "согласию поезда" in line, f"строка замка 3 не называет согласие поезда: «{line}»\n{out}"


def last_step_findings(y: "Yard") -> list:
    rows = [json.loads(l) for l in (y.log / "release-train.jsonl").read_text(encoding="utf-8").splitlines()]
    steps = [r["data"] for r in rows if r.get("event") == "train.step"]
    return (steps[-1].get("находки") or []) if steps else []


def case_train_no_consent_refuses(root):
    # Согласия поезда нет (судья ответил без основания) — замок 3 откажет после ворот наверняка;
    # чек-лист называет это находкой до среза, ворота не начаты. Поезд едет без слова владельца и
    # без срока согласия (ORDERS 03.12–04.12): оценки длины поезда и записи пропуска в находке нет.
    # Задачи — в первой строке находки: её одну несёт train.step и сообщение «Поезд не ушёл»
    # (18.12 03:40 владелец получил «задачи без проверки владельца:.» — список был второй строкой).
    y = Yard(root)
    y.spoil_status()
    rc, out, _ = y.run("--поезд")
    assert rc == 1, f"--поезд без согласия поезда с непроверенным — код {rc}:\n{out}"
    assert findings(out) == 1, f"--поезд без согласия поезда: находок не одна (замок 3):\n{out}"
    tail = finding_list(out)
    assert "замок 3" in tail and CARD_TEST in tail, f"находка не про замок 3 с задачей:\n{tail}"
    assert "согласия поезда" in tail, f"находка не называет, что согласия поезда нет:\n{tail}"
    assert "оценка" not in tail and "пропуска" not in tail, f"поезду — оценка срока и запись пропуска:\n{tail}"
    assert "ворота не начаты" in out, f"отказ не сказал «ворота не начаты»:\n{out}"
    assert "срез: проект" not in out, f"--поезд резал срез при находке замка 3:\n{out}"
    assert "gates.sh" not in y.called(), f"--поезд звал ворота при находке замка 3:\n{y.called()}"
    asked = (y.d / "согласие-звали").read_text(encoding="utf-8") if (y.d / "согласие-звали").exists() else ""
    assert "--поезд-итог" in asked, f"чек-лист не спросил судью об итоге допуска поезда (--поезд-итог):\n{asked}\n{out}"
    assert y.train_consent_calls() == 1, f"отказ по существу переспрашивался: вызовов {y.train_consent_calls()}\n{out}"
    got = last_step_findings(y)
    assert any(g.startswith("замок 3: ") and CARD_TEST in g for g in got), \
        f"первая строка находки замка 3 без задачи — сообщение владельцу с пустым списком: {got}"


def case_train_waiver_not_needed(root):
    # Поезд едет без слова владельца (ORDERS 03.12–04.12): запись пропуска поезду не основание и
    # не судится — без согласия поезда находка та же, что без записи; срок записи не назван.
    y = Yard(root)
    y.spoil_status()
    y.waiver(5 * 3600)
    rc, out, _ = y.run("--поезд")
    assert rc == 1 and findings(out) == 1, f"--поезд: код {rc}, находок не одна (замок 3):\n{out}"
    assert "согласия поезда" in finding_list(out), f"находка не про согласие поезда:\n{out}"
    assert not re.search(r"^замок 3 .*пропущены по слову владельца", out, re.M), \
        f"поезд судил запись пропуска:\n{out}"


def case_train_consent_call_retried(root):
    # Сбой ВЫЗОВА судьи согласия (исключение, код 1 с трассой) — не «согласия нет»: вызов
    # повторяется, и годный ответ на повторе открывает замок 3 оглашением. Поезд 18.12 03:30
    # отказан «без согласия поезда», а тот же вызов в 03:4x дал основание.
    y = Yard(root)
    y.spoil_status()
    y.spoil_notes_number()
    y.train_consent()
    y.consent_call_fails(1)
    rc, out, _ = y.run("--поезд")
    assert rc == 1 and findings(out) == 1, f"--поезд: код {rc}, находок не одна (6в):\n{out}"
    assert "замок 3" not in finding_list(out), f"сбой вызова согласия принят за отказ:\n{out}"
    assert y.train_consent_calls() == 2, f"вызов согласия не повторён: вызовов {y.train_consent_calls()}\n{out}"
    assert re.search(r"^замок 3 · поезд: непроверенных 1", out, re.M), f"непроверенное не оглашено:\n{out}"


def case_train_consent_call_keeps_failing(root):
    # Сбой вызова держится все попытки — находка называет упавший вызов и хвост его вывода,
    # а не «без согласия поезда»: владелец и разборщик видят причину, а не ложный отказ.
    y = Yard(root)
    y.spoil_status()
    y.train_consent()
    y.consent_call_fails(9)
    rc, out, _ = y.run("--поезд")
    assert rc == 1 and findings(out) == 1, f"--поезд: код {rc}, находок не одна:\n{out}"
    first = next((g for g in last_step_findings(y) if g.startswith("замок 3: ")), "")
    assert "вызов согласия поезда упал" in first, f"находка не называет сбой вызова: «{first}»\n{out}"
    assert "без согласия поезда" not in first, f"сбой вызова назван отсутствием согласия: «{first}»"
    assert "проба-сбой-вызова" in finding_list(out), f"хвост вывода упавшего вызова не назван:\n{out}"
    assert y.train_consent_calls() == 3, f"попыток не три: {y.train_consent_calls()}\n{out}"


def case_live_red(root):
    # п.2 (поезд 5): красное живое на машине (журналы: диск) — находка чек-листа до среза; выбор
    # живого — по той же разнице, что у train_live: прошлый выпуск..master проекта.
    y = Yard(root)
    y.spoil_live()
    rc, out, _ = y.run("--поезд")
    assert rc == 1 and findings(out) == 1, f"--поезд с красным живым: код {rc}, находок не одна:\n{out}"
    tail = finding_list(out)
    assert "живое" in tail and "журналы: диск" in tail, f"находка не называет красное живое:\n{tail}"
    assert "ворота не начаты" in out and "срез: проект" not in out, f"живое судилось не до среза:\n{out}"
    assert "gates.sh" not in y.called(), f"--поезд звал ворота среза при красном живом:\n{y.called()}"
    head = git(y.project, "rev-parse", "master")
    live = y.live_called()
    assert re.search(rf"^выбор .*--живое.*--диапазон {y.prev_release}\.\.{head}", live, re.M), \
        f"живое выбрано не по разнице прошлый выпуск..master проекта:\n{live}"
    assert re.search(r"^живые-ворота --только журналы: диск --всё$", live, re.M), f"живые ворота не звались выборкой:\n{live}"


def green_core(y: "Yard"):
    """Ядро ворот стенда — «true»: ворота поезда зелёные, ход доходит до итога 6г."""
    write(y.project / "harness/config/release-train.yaml",
          "ядро_потолок_мин: 1\nвыбор: { потолок_мин: 1 }\nядро:\n  - { имя: пусто, команда: 'true' }\n")
    git(y.project, "add", "-A")
    git(y.project, "commit", "-qm", f"ядро\n\nDev-Map: {CARD_DONE}")


def train_stages(y: "Yard") -> list[tuple[str, str, str, dict]]:
    """(стадия, фаза, исход, data) строк train.stage журнала поезда — по порядку."""
    f = y.log / "release-train.jsonl"
    rows = [json.loads(l) for l in f.read_text(encoding="utf-8").splitlines() if l.strip()]
    return [(r["data"].get("стадия"), r["data"].get("фаза"), r["outcome"], r["data"])
            for r in rows if r.get("event") == "train.stage"]


def case_typical_red(root):
    # п.3 (поезд 12) на часах поезда (12.12): полный стенд 6г идёт рядом с воротами, а не перед ними —
    # красная типовая всё равно держит ход: отказ 6г, а не выпуск; стенд строится однажды.
    y = Yard(root)
    green_core(y)
    y.train_consent()
    y.spoil_typical()
    write(y.d / "6г-после-ворот", "")
    rc, out, _ = y.run("--поезд")
    assert rc == 1 and "ядро зелёное" in out, f"--поезд с красной типовой: код {rc}:\n{out}"
    assert "библиотека процессов" in out[out.find("замок 6г · конец"):], f"отказ не про 6г с её красной:\n{out}"
    assert "замок 6в" not in out[out.find("замок 6г · конец"):], f"красная 6г не остановила ход:\n{out}"
    assert y.called().count("типовая --старое") == 1, f"типовая звана не однажды:\n{y.called()}"
    steps = [json.loads(l) for l in (y.log / "release-train.jsonl").read_text(encoding="utf-8").splitlines()
             if '"train.step"' in l]
    assert steps[-1]["data"]["состояние"] == "чек-лист", f"ход записан не отказом 6г: {steps[-1]}"
    end = [s for s in train_stages(y) if s[:2] == ("6г", "конец")]
    assert len(end) == 1 and end[0][2] == "refused" and end[0][3].get("код") == 1, f"конец 6г не отказ: {end}"


def case_train_typical_parallel_local(root):
    # Часы поезда (12.12): полный стенд 6г без runner шёл ПЕРЕД воротами 10–12 мин (v0.20.3, v0.20.8,
    # v0.21.0) — ход за 60 мин. Теперь он фоном и здесь: ворота стартуют до конца стенда, итог ждёт обоих.
    y = Yard(root)
    green_core(y)
    y.train_consent()
    write(y.d / "типовая-сон", "4\n")
    rc, out, _ = y.run("--поезд")
    assert "ядро зелёное" in out, f"ворота стенда не зелёные (код {rc}):\n{out}"
    t6, tg = iso_epoch(out, "замок 6г · старт"), iso_epoch(out, "ворота поезда · старт")
    end = float((y.d / "типовая-конец").read_text())
    assert t6 <= tg < end - 1, f"ворота ждали стенд 6г: 6г {t6}, ворота {tg}, конец стенда {end}:\n{out}"
    assert iso_epoch(out, "замок 6г · конец") >= int(end), f"итог не дождался 6г:\n{out}"
    assert y.called().count("типовая --старое") == 1, f"типовая звана не однажды:\n{y.called()}"


def case_train_typical_red_stops_gates(root):
    # Поезда 17.12 (00:35→00:49, 23:26→23:44): красная 6г ждала конца ворот, отказ приходил на 14–18 мин
    # позже. Фоновая 6г вышла не с 0 — ворота гаснут всем деревом процессов, ход сразу в отказ 6г.
    y = Yard(root)
    write(y.project / "harness/config/release-train.yaml",
          "ядро_потолок_мин: 1\nвыбор: { потолок_мин: 1 }\nядро:\n"
          f"  - {{ имя: долгое, команда: 'touch \"{y.d}/ядро-идёт\"; sleep 41.37' }}\n")
    git(y.project, "add", "-A")
    git(y.project, "commit", "-qm", f"ядро\n\nDev-Map: {CARD_DONE}")
    y.train_consent()
    y.spoil_typical()
    write(y.d / "6г-после-ядра", "")  # не секунды: под нагрузкой ядро начиналось через 43 с, гасить было нечего
    rc, out, _ = y.run("--поезд")
    alive = subprocess.run(["pgrep", "-f", "sleep 41.37"], capture_output=True, text=True).stdout.split()
    for pid in alive:
        subprocess.run(["kill", pid])
    assert (y.d / "ядро-идёт").exists(), f"ядро ворот не начиналось — гасить было нечего:\n{out}"
    took = iso_epoch(out, "ворота поезда · конец") - (y.d / "ядро-идёт").stat().st_mtime
    assert rc == 1 and took < 35, f"красная 6г не оборвала ворота: код {rc}, от старта ядра {took:.0f} с:\n{out}"
    assert not alive, f"ворота остались жить после отказа 6г: {alive}"
    assert "библиотека процессов" in out[out.find("замок 6г · конец"):], f"отказ не про 6г:\n{out}"
    last = [json.loads(l) for l in (y.log / "release-train.jsonl").read_text(encoding="utf-8").splitlines()
            if '"train.step"' in l][-1]
    assert last["data"]["состояние"] == "чек-лист", f"ход записан не отказом 6г: {last}"


def case_train_stage_events(root):
    # Дыра 13–16 мин без записей журнала поезда (12.12): чек-лист и 6г пишут train.stage начала и конца.
    y = Yard(root)
    green_core(y)
    y.train_consent()
    write(y.d / "типовая-сон", "2\n")
    y.run("--поезд")
    stages = train_stages(y)
    seq = [(s, f) for s, f, _, _ in stages if s in ("чек-лист", "6г")]
    assert seq[:4] == [("чек-лист", "начало"), ("чек-лист", "конец"), ("6г", "начало"), ("6г", "конец")], \
        f"стадии не те или не по порядку: {seq}"
    # Стадии боя (П9, 13.12): очередь, заметки, сборка — каждая с началом и концом по порядку, секунды в конце.
    battle = [(s, f) for s, f, _, _ in stages if s in ("очередь", "заметки", "сборка")]
    assert battle == [("очередь", "начало"), ("очередь", "конец"), ("заметки", "начало"), ("заметки", "конец"),
                      ("сборка", "начало"), ("сборка", "конец")], f"стадии боя не те или не по порядку: {battle}"
    # Простой 23.12: ворота поезда шли после конца 6г без записей, и сторож сессий звал ход висящим.
    gates = [(s, f) for s, f, _, _ in stages if s in ("очередь", "ворота", "заметки")]
    assert gates[2:4] == [("ворота", "начало"), ("ворота", "конец")], \
        f"ворота — не парой между очередью и заметками: {gates}"
    ends = {s: (o, d) for s, f, o, d in stages if f == "конец"}
    assert ends["чек-лист"][0] == "ok" and ends["чек-лист"][1].get("находок") == 0, f"конец чек-листа: {ends}"
    assert ends["6г"][0] == "ok" and ends["6г"][1].get("код") == 0, f"конец 6г: {ends}"
    assert ends["6г"][1].get("секунды", -1) >= 2, f"секунды 6г не мерят стенд: {ends}"
    assert all(isinstance(d.get("секунды"), int) for _, (_, d) in ends.items()), f"нет секунд: {ends}"


PUSH_STAGES = ("сборка", "следы", "6г-бой", "отправка-ветки", "отправка-тега")


def case_train_stage_push(root):
    # Ход поезда после 6г до «опубликовано» (21,8–27,8 мин, 12.12) шёл без записей: стадии боя до пуша
    # пишутся парами, по порядку, без перекрытия, с ts и секундами. Пуш — в bare-репозиторий двора.
    # Предмет замка 2 подставной судья не строит — сверку предмета судят пробы door_subjects.
    # Зелёным оставит: стадия отправки без строк, пара не закрыта или секунды не по часам строк.
    y = Yard(root)
    green_core(y)
    y.train_consent()
    write(y.d / "без-предмета", "")
    git(y.d, "clone", "-q", "-o", "jig", str(y.remote), str(y.build))
    write(y.build / ".публичная-сборка", "")  # метка: сборщик пишет только в свой каталог
    rc, out, _ = y.run("--поезд")
    assert rc == 0 and "релиз помечен: v0.1.1" in out, f"ход не дошёл до пуша (код {rc}):\n{out}"
    assert git(y.remote, "tag", "-l") == "v0.1.0\nv0.1.1", f"тег не в удалённом двора: {git(y.remote, 'tag', '-l')}"
    rows = [json.loads(l) for l in (y.log / "release-train.jsonl").read_text(encoding="utf-8").splitlines()
            if '"train.stage"' in l]
    push = [r for r in rows if r["data"]["стадия"] in PUSH_STAGES]
    seq = [(r["data"]["стадия"], r["data"]["фаза"]) for r in push]
    assert seq == [(s, f) for s in PUSH_STAGES for f in ("начало", "конец")], f"стадии боя не парами по порядку: {seq}"
    ts = [datetime.fromisoformat(r["ts"]).timestamp() for r in push]
    assert ts == sorted(ts), f"ts стадий не по порядку: {[r['ts'] for r in push]}"
    for start, end, t0, t1 in zip(push[::2], push[1::2], ts[::2], ts[1::2]):
        d = end["data"]
        assert end["outcome"] == "ok" and d.get("код") == 0, f"конец {d['стадия']} не ok: {end}"
        assert isinstance(d.get("секунды"), int) and abs(d["секунды"] - (t1 - t0)) <= 1, \
            f"секунды {d['стадия']} не по ts строк ({t0}→{t1}): {d}"


def case_checklist_no_train_events(root):
    # Голый чек-лист — не ход поезда: журнал поезда он не пишет.
    y = Yard(root)
    y.run("--чек-лист")
    assert not train_stages(y), f"голый чек-лист писал журнал поезда: {train_stages(y)}"


def case_heavy_deferred(root):
    # Отказ за минуты (03.12: находка 6в ждала 2,6 ч типовой копии): при находке дешёвого замка
    # тяжёлые — живое и типовая копия (6г) — не зовутся, а названы отложенными.
    y = Yard(root)
    y.spoil_notes_number()
    rc, out, _ = y.run("--чек-лист")
    assert rc == 1 and findings(out) == 1, f"находка 6в: код {rc}, находок не одна:\n{out}"
    assert "типовая" not in y.called(), f"при находке 6в звана типовая копия:\n{y.called()}\n{out}"
    assert "живые-ворота" not in y.live_called(), f"при находке 6в судилось живое:\n{y.live_called()}\n{out}"
    assert "замок 6г · отложен: есть находки дешёвых замков — сначала их" in out, f"6г не назван отложенным:\n{out}"
    assert "6г" not in finding_list(out), f"отложенный 6г стал находкой:\n{out}"


def case_heavy_last(root):
    # Дешёвые чисты — тяжёлые зовутся, и ПОСЛЕ всех дешёвых: живое и 6г — последними строками до итога.
    y = Yard(root)
    rc, out, _ = y.run("--чек-лист")
    assert rc == 0 and findings(out) == 0, f"чистый двор — находки (код {rc}):\n{out}"
    assert y.called().count("типовая --старое") == 1, f"типовая звана не однажды:\n{y.called()}\n{out}"
    pos = {k: out.find(k) for k in ("замок 6б", "замок 3", "замок 2",
                                     "живое судится на машине", "замок 6г · типовая копия: новых красных")}
    assert all(v >= 0 for v in pos.values()), f"не все строки названы: {pos}\n{out}"
    cheap = max(pos[k] for k in ("замок 6б", "замок 3", "замок 2"))
    assert cheap < pos["живое судится на машине"] < pos["замок 6г · типовая копия: новых красных"], f"тяжёлое не после дешёвого: {pos}\n{out}"


def case_typical_rerun_red(root):
    # Слово владельца 03.12 17:08 «повтор поезда — не с нуля, а с красных»: красная прошлого отказа 6г
    # ещё красна — находка за минуты; живое и полный стенд (по 10 и 40 мин) не зовутся.
    y = Yard(root)
    write(y.d / "повтор-код", "1\n")
    rc, out, _ = y.run("--поезд")
    assert rc == 1 and findings(out) == 1, f"--поезд с ещё красной: код {rc}, находок не одна:\n{out}"
    assert "устройство" in finding_list(out), f"находка не называет ещё красную:\n{out}"
    called = y.called()
    assert re.search(r"^типовая --повтор-красных --новое \S+$", called, re.M), f"повтор красных не звали:\n{called}"
    assert "типовая --старое" not in called, f"при ещё красной строился полный стенд:\n{called}"
    assert "живые-ворота" not in y.live_called(), f"при ещё красной судилось живое:\n{y.live_called()}"


def case_typical_rerun_first(root):
    # Позеленели — обычный полный ход, и повтор красных идёт ДО живого и полного стенда.
    y = Yard(root)
    rc, out, _ = y.run("--чек-лист")
    assert rc == 0 and findings(out) == 0, f"чистый двор — находки (код {rc}):\n{out}"
    called = y.called()
    first, full = called.find("типовая --повтор-красных"), called.find("типовая --старое")
    assert 0 <= first < full, f"повтор красных не перед полным стендом:\n{called}"
    assert 0 <= out.find("красных прошлого отказа нет") < out.find("живое судится на машине"), f"повтор не до живого:\n{out}"


def case_runner_shadow_green(root):
    # Ф1.2 тень: RUNNER_SHADOW=типовая — вердикт судит здешний судья; runner зовётся рядом, и пара
    # (здесь, runner) ложится в $STATE_DIR/runner/тень-6г/. Красный runner в тени — не находка.
    y = Yard(root)
    y.runner(shadow="типовая", code=1)
    rc, out, _ = y.run("--чек-лист")
    assert rc == 0 and findings(out) == 0, f"тень: красный runner решил вердикт (код {rc}):\n{out}"
    called = y.called()
    assert re.search(r"^runner типовая --старое \S+ --новое \S+$", called, re.M), f"тень не звала runner:\n{called}"
    assert re.search(r"^типовая --старое ", called, re.M), f"тень: здешний судья не судил:\n{called}"
    pairs = y.shadow_pairs()
    assert len(pairs) == 1 and pairs[0].get("здесь") == 0 and pairs[0].get("runner") == 1, \
        f"пара тени не записана или не та: {pairs}\n{out}"


def case_runner_shadow_red(root):
    # Тень: здешний красный решает и при зелёном runner.
    y = Yard(root)
    y.runner(shadow="типовая", code=0)
    y.spoil_typical()
    rc, out, _ = y.run("--чек-лист")
    assert rc == 1 and findings(out) == 1, f"тень: здешняя красная не решила (код {rc}):\n{out}"
    assert "библиотека процессов" in finding_list(out), f"находка не здешняя:\n{out}"
    pairs = y.shadow_pairs()
    assert len(pairs) == 1 and pairs[0].get("здесь") == 1 and pairs[0].get("runner") == 0, f"пара тени: {pairs}"


def case_runner_fight_verdict(root):
    # Бой: RUNNER_KINDS=типовая — вердикт с runner, здешний стенд не строится.
    y = Yard(root)
    y.runner(kinds="типовая", code=1)
    rc, out, _ = y.run("--чек-лист")
    assert rc == 1 and findings(out) == 1, f"бой: красный runner — не находка (код {rc}):\n{out}"
    assert "на runner" in finding_list(out), f"находка не с runner:\n{out}"
    assert not re.search(r"^типовая --старое ", y.called(), re.M), f"бой: здешний стенд строился:\n{y.called()}"
    # Игрушке нужен docker, на runner его нет: без здешней половины выкат продукта не судил бы никто.
    assert re.search(r"^типовая --игрушка только --старое ", y.called(), re.M), f"бой: игрушку не судили:\n{y.called()}"
    assert re.search(r"^типовая --запомнить 1 --старое ", y.called(), re.M), f"вердикт не в кэше судьи:\n{y.called()}"
    assert not y.shadow_pairs(), "бой записал пару тени"


def case_runner_fight_box_trouble(root):
    # Бой: код 2 — стенд в коробке не собрался; это беда коробки, судит здешний, а не отказ выпуску.
    y = Yard(root)
    y.runner(kinds="типовая", code=2)
    rc, out, _ = y.run("--чек-лист")
    assert len(re.findall(r"^типовая --старое ", y.called(), re.M)) == 1, f"код 2: здешний не судил:\n{y.called()}"
    assert findings(out) == 0, f"код 2 коробки стал отказом (код {rc}):\n{out}"


def case_runner_fight_toy_red(root):
    # Бой: runner зелёный, здешняя игрушка красная — отказ.
    y = Yard(root)
    y.runner(kinds="типовая", code=0)
    y.spoil_typical()
    rc, out, _ = y.run("--чек-лист")
    assert rc == 1 and findings(out) == 1, f"бой: красная игрушка при зелёном runner прошла (код {rc}):\n{out}"


def case_runner_fight_unavailable(root):
    # Бой: код 10 (runner недоступен) — судит здешний, вслух.
    y = Yard(root)
    y.runner(kinds="типовая", code=10)
    y.spoil_typical()
    rc, out, _ = y.run("--чек-лист")
    assert rc == 1 and findings(out) == 1, f"бой, код 10: здешняя красная не решила (код {rc}):\n{out}"
    assert "библиотека процессов" in finding_list(out), f"находка не здешняя:\n{out}"
    assert len(re.findall(r"^типовая --старое ", y.called(), re.M)) == 1, \
        f"бой, код 10: здешний судья звался не однажды:\n{y.called()}"
    assert "runner недоступен" in out, f"уход на локальный молчалив:\n{out}"


def case_runner_fight_ceiling(root):
    # Бой: код 11 (потолок runner вышел) — отказ, здесь не перегонять: удвоило бы стену.
    y = Yard(root)
    y.runner(kinds="типовая", code=11)
    rc, out, _ = y.run("--чек-лист")
    assert rc == 1 and findings(out) == 1, f"бой, код 11 — не отказ (код {rc}):\n{out}"
    assert "потолок" in finding_list(out), f"отказ не называет потолок:\n{out}"
    assert not re.search(r"^типовая --старое ", y.called(), re.M), f"бой, код 11: перегон здесь:\n{y.called()}"


def iso_epoch(out: str, label: str) -> float:
    m = re.search(rf"^{label} (\S+)$", out, re.M)
    assert m, f"нет строки «{label} <время>»:\n{out}"
    return datetime.fromisoformat(m.group(1)).timestamp()


def case_runner_parallel(root):
    # Ф1.2: в бою поезда 6г уходит фоном после дешёвых замков, ворота стартуют сразу, итог ждёт обоих;
    # в журнале по два ts у 6г и у ворот. Ворота стенда краснеют на ядре — 6г всё равно дождан.
    y = Yard(root)
    y.runner(kinds="типовая", code=0, sleep=4)
    y.train_consent()
    rc, out, _ = y.run("--поезд")
    assert rc == 1, f"ворота стенда красны, а код {rc}:\n{out}"
    t6 = iso_epoch(out, "замок 6г · старт")
    tg = iso_epoch(out, "ворота поезда · старт")
    iso_epoch(out, "ворота поезда · конец")
    t6_end = iso_epoch(out, "замок 6г · конец")
    runner_end = float((y.d / "runner-конец").read_text())
    assert t6 <= tg < runner_end - 1, f"ворота ждали 6г: 6г {t6}, ворота {tg}, конец runner {runner_end}:\n{out}"
    assert t6_end >= int(runner_end), f"итог не дождался 6г:\n{out}"
    assert not (y.d / "сборка-пропала").exists(), f"сборку 6г убрали до конца runner:\n{out}"
    assert not re.search(r"^типовая --старое ", y.called(), re.M), f"бой поезда: здешний стенд строился:\n{y.called()}"


def case_runner_parallel_typical_red(root):
    # Ворота поезда зелёные (ядро — «true»), 6г на runner красна: ход стоит после ворот, заметки не
    # судятся, последняя строка хода — «чек-лист». Красные ворота прятали бы потерю кода 6г.
    y = Yard(root)
    write(y.project / "harness/config/release-train.yaml",
          "ядро_потолок_мин: 1\nвыбор: { потолок_мин: 1 }\nядро:\n  - { имя: пусто, команда: 'true' }\n")
    git(y.project, "add", "-A")
    git(y.project, "commit", "-qm", f"ядро\n\nDev-Map: {CARD_DONE}")
    y.runner(kinds="типовая", code=1)
    y.train_consent()
    write(y.d / "6г-после-ворот", "")
    rc, out, _ = y.run("--поезд")
    assert rc == 1 and "ядро зелёное" in out, f"ворота стенда не зелёные или код {rc}:\n{out}"
    assert "замок 6в" not in out[out.find("замок 6г · конец"):], f"красная 6г не остановила ход:\n{out}"
    last = json.loads((y.log / "release-train.jsonl").read_text(encoding="utf-8").splitlines()[-1])
    assert last["data"]["состояние"] == "чек-лист", f"ход записан не отказом 6г: {last}"


def case_runner_killed_with_train(root):
    # Ход оборван сигналом, пока 6г на runner идёт фоном: клиент runner не остаётся сиротой.
    y = Yard(root)
    y.runner(kinds="типовая", code=0, sleep=6)
    y.train_consent()
    env = {**os.environ, "TMPDIR": str(y.d / "tmp"), "HARNESS_DOOR_STAND_HOME": str(y.stand)}
    (y.d / "tmp").mkdir(exist_ok=True)
    proc = subprocess.Popen(["bash", str(y.stand / "scripts/publish.sh"), "--поезд"], env=env,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    for _ in range(300):
        if (y.d / "runner-старт").exists():
            break
        time.sleep(0.1)
    proc.terminate()
    proc.wait(timeout=60)
    time.sleep(8)
    assert (y.d / "runner-старт").exists(), "runner не стартовал"
    assert not (y.d / "runner-конец").exists(), "оборванный ход оставил клиент runner сиротой"


def case_runner_keys_not_from_env(root):
    # Ключи runner — только из паспорта: окружение не переводит 6г на runner мимо данных.
    y = Yard(root)
    rc, out, _ = y.run("--чек-лист", extra_env={"RUNNER_KINDS": "типовая", "RUNNER_SHADOW": "типовая"})
    assert rc == 0 and "runner " not in y.called(), f"окружение подменило ключи runner (код {rc}):\n{y.called()}\n{out}"


def case_stale_build_rebuilt(root):
    # 03.12: пакет ушёл вперёд за ход чек-листа — 6б отказал «остатки прошлой сборки; пересобрать».
    # Устаревшая сборка — не дефект выпуска: чек-лист пересобирает её сам и судит свежую.
    y = Yard(root)
    real = HERE / "check-public-clean.py"
    wrapper = y.stand / "scripts/check-public-clean.py"
    wrapper.unlink()
    write(wrapper,
          "import pathlib, runpy, subprocess, sys\n"
          f"d, real, pkg = pathlib.Path({str(y.d)!r}), {str(real)!r}, {str(y.package)!r}\n"
          "n = d / 'чистота-зовов'\nk = int(n.read_text()) if n.exists() else 0\nn.write_text(str(k + 1))\n"
          "if k == 1:  # второй зов — 6б: пакет ушёл вперёд после сборки\n"
          "    pathlib.Path(pkg, 'harness/STATE.md').write_text('состояние ушло вперёд\\n')\n"
          "    g = ['git', '-C', pkg, '-c', 'user.name=t', '-c', 'user.email=t@t']\n"
          "    subprocess.run(g + ['commit', '-qam', 'пакет ушёл'], check=True)\n"
          "sys.path.insert(0, str(pathlib.Path(real).parent))\nsys.argv[0] = real\n"
          "runpy.run_path(real, run_name='__main__')\n")
    rc, out, _ = y.run("--чек-лист")
    assert "остатки прошлой сборки" not in finding_list(out), f"устаревшая сборка — находка, а не пересборка:\n{out}"
    assert rc == 0 and findings(out) == 0, f"после пересборки — находки (код {rc}):\n{out}"
    assert "сборка устарела" in out, f"пересборка не названа:\n{out}"
    assert int((y.d / "чистота-зовов").read_text()) >= 4, f"свежая сборка не судилась:\n{out}"


def waiver_vs_train(root, queue_min: int, history: tuple, waiver_sec: int):
    y = Yard(root)
    y.spoil_status()
    y.queue_wait_min(queue_min)
    for sec in history:
        y.journal_row("отказ", sec)
    y.waiver(waiver_sec)
    rc, out, _ = y.run("--чек-лист")
    return y, rc, out


def case_waiver_queue_wait(root):
    # п.10: запись на 1,5 ч при пределе ожидания очереди 2 ч — поезд её переживёт не наверняка:
    # пол 1 ч ворот + 2 ч ожидания замка очереди > 1,5 ч. Пол без ожидания пускал бы.
    _, rc, out = waiver_vs_train(root, 120, (), 5400)
    assert rc == 1 and findings(out) == 1, f"запись короче поезда с ожиданием очереди — не находка (код {rc}):\n{out}"
    tail = finding_list(out)
    assert "замок 3" in tail and "очеред" in tail, f"находка не называет ожидание очереди в оценке поезда:\n{tail}"


def case_waiver_train_history(root):
    # п.10 (поезд 13: запись 3 ч, поезд ~1 ч 55 мин + ожидание): недавние ходы шли по 2 ч —
    # запись на 1,5 ч их не переживёт, хоть пол в 1 ч и меньше.
    _, rc, out = waiver_vs_train(root, 1, (6900, 7200, 900), 5400)
    assert rc == 1 and findings(out) == 1, f"запись короче недавних ходов поезда — не находка (код {rc}):\n{out}"
    assert "замок 3" in finding_list(out), f"находка не про замок 3:\n{out}"


def case_waiver_short_history_ok(root):
    # п.10, контроль: недавние ходы короткие, очередь ждётся минуту — запись на 1,5 ч годна.
    # Ловит «оценку бесконечностью»: пол, раздутый до потолка записи, сделал бы находкой всякую.
    _, rc, out = waiver_vs_train(root, 1, (1000,), 5400)
    assert rc == 0 and findings(out) == 0, f"запись переживёт поезд, а находка (код {rc}):\n{out}"


def case_bare_run_notes_before_button(root):
    # Ход без --проверка и --поезд чек-лист не зовёт: заметки и номер до кнопки судит ранний суд
    # (build_in_scratch --заметки). Без него первым спрашивалось бы согласие — кнопка на пакет,
    # чьи заметки ещё править, а правка заметок после «Да» сдвигает пакет и сжигает кнопку.
    y = Yard(root)
    y.refuse_consent()
    y.spoil_notes_number()
    rc, out, _ = y.run()
    assert rc != 0, f"ход без ключей с не тем номером — код {rc}:\n{out}"
    assert re.search(r"замок 6в .*0\.2\.0.*v0\.1\.1", out), f"отказ не назвал 6в с обоими номерами:\n{out}"
    assert not (y.d / "согласие-звали").exists(), f"согласие спрошено до суда заметок:\n{out}"
    assert "gates.sh" not in y.called(), f"ход звал ворота при не том номере:\n{y.called()}"


# ── Поезд не ждёт очередь слияния (06.12: поезд стоял с 10:50 — «очередь слияния занята») ──
def train_yard(root: Path) -> Yard:
    """Двор, который `--проверка --поезд` проходит целиком: ядро поезда, согласие поезда."""
    y = Yard(root)
    write(y.project / "harness/config/release-train.yaml",
          "ядро_потолок_мин: 1\nвыбор: { потолок_мин: 1 }\nядро:\n  - { имя: пусто, команда: 'true' }\n"
          "согласие: { срок_среза_ч: 24 }\nокно_срезов: 20\n")
    git(y.project, "add", "-A")
    git(y.project, "commit", "-qm", f"ядро\n\nDev-Map: {CARD_DONE}")
    y.train_consent()
    return y


NOTES_6V_OK = "замок 6в · заметки выпуска простым языком есть, номер v0.1.1 совпадает"


def case_train_notes_file_judged(root):
    # Запись «Что нового» поезда едет в выпуске: release-train.py кладёт файл в довод
    # `--заметки-поезда`, publish.sh — в сборку после build-public, до замка 6в, во всех путях
    # (чек-лист, ранний суд до кнопки, сухой прогон, бой). Пакет её не несёт.
    # Зелёным оставит: файл довода не кладётся (судится пакет) или кладётся не во все сборки.
    y = train_yard(root)
    y.spoil_notes_number()
    sha = git(y.package, "rev-parse", "HEAD")
    good = y.d / "заметки-поезда.md"
    write(good, notes("Выпуск 0.1.1: запись поезда"))
    rc, out, _ = y.run("--проверка", "--поезд", sha, "--заметки-поезда", str(good))
    assert rc == 0 and "ОТКАЗ" not in out, f"пакет 0.2.0, файл поезда 0.1.1 — код {rc}:\n{out}"
    assert out.count(NOTES_6V_OK) == 3, f"6в судил файл поезда не во всех трёх сборках:\n{out}"
    # Обратная сторона: пакет годен, файл поезда с чужим номером — 6в судит файл, а не пакет.
    z = train_yard(root / "обратный")
    bad = z.d / "заметки-поезда.md"
    write(bad, notes("Выпуск 0.3.0: чужой номер"))
    rc, out, _ = z.run("--проверка", "--поезд", git(z.package, "rev-parse", "HEAD"), "--заметки-поезда", str(bad))
    assert rc == 1 and re.search(r"замок 6в .*0\.3\.0.*v0\.1\.1", out), \
        f"файл поезда 0.3.0 при годном пакете — 6в не отказал по файлу (код {rc}):\n{out}"


def case_train_pair_no_queue_lock(root):
    # Срез с парой в журнале поезда (train.cut хода) publish.sh режет без замка очереди слияния:
    # пару согласовала метка очереди. Замок держат — поезд не ждёт и знака «выпуск ждёт» не кладёт.
    # Зелёным оставит: train_board берёт замок и при паре из журнала (ждёт MERGE_QUEUE_WAIT_MIN).
    import fcntl
    y = train_yard(root)
    # Пара — коммит с ядром поезда; master ушёл дальше: срез судится по паре журнала, а не по master.
    git(y.project, "commit", "-q", "--allow-empty", "-m", f"после среза\n\nDev-Map: {CARD_DONE}")
    sha = git(y.package, "rev-parse", "HEAD")
    pair = git(y.project, "rev-parse", "master~1")
    row = {"v": 1, "ts": time.strftime("%Y-%m-%dT%H:%M:%S+05:00"), "src": "scripts/release-train.py",
           "event": "train.cut", "outcome": "ok",
           "data": {"прицепов": 1, "без_метки": False, "срез_проекта": pair, "срез_пакета": sha}}
    with (y.log / "release-train.jsonl").open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(row, ensure_ascii=False) + "\n")
    with open(y.log / "merge-queue.lock", "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        rc, out, _ = y.run("--проверка", "--поезд", sha)
    # Судит признак, не секунды: замок держим до конца хода, а стадию «очередь» поезд пишет до ожидания.
    stages = [s for s, *_ in train_stages(y)]
    assert "чек-лист" in stages and "очередь" not in stages, f"поезд ждал замок очереди: {stages}\n{out}"
    assert "очередь слияния занята" not in out and "замок очереди слияния взят" not in out, \
        f"пара в журнале, а поезд брал замок очереди:\n{out}"
    assert f"срез: проект {pair}, пакет {sha}" in out, f"срез не пара журнала:\n{out}"
    assert rc == 0, f"код {rc}:\n{out}"
    assert not (y.log / "merge-queue" / "выпуск-ждёт").exists(), "знак «выпуск ждёт» положен без замка"


def case_train_unlocked_pair_not_trusted(root):
    # Ход без меток очереди пишет пару (master, HEAD), прочитанную без замка, и в train.cut
    # («без_метки»), и в отказ хода train.day. Отказ хода — не пара среза: прочитанная посреди
    # слияния (master уже с веткой, пакет ещё без неё), она увезла бы рассогласованный выпуск.
    # Зелёным оставит: train_journal_find верит любой строке со срезом пакета, кроме «без_метки».
    y = train_yard(root)
    git(y.project, "commit", "-q", "--allow-empty", "-m", f"после среза\n\nDev-Map: {CARD_DONE}")
    sha = git(y.package, "rev-parse", "HEAD")
    master, stale = git(y.project, "rev-parse", "master"), git(y.project, "rev-parse", "master~1")
    ts = time.strftime("%Y-%m-%dT%H:%M:%S+05:00")
    rows = [{"event": "train.cut", "outcome": "ok",
             "data": {"прицепов": 1, "без_метки": True, "срез_проекта": stale, "срез_пакета": sha}},
            {"event": "train.day", "outcome": "refused",
             "data": {"состояние": None, "решение": "не поехал", "причина": "нет согласия",
                      "срез_проекта": stale, "срез_пакета": sha}}]
    with (y.log / "release-train.jsonl").open("a", encoding="utf-8") as fh:
        for row in rows:
            fh.write(json.dumps({"v": 1, "ts": ts, "src": "scripts/release-train.py", **row},
                                ensure_ascii=False) + "\n")
    rc, out, _ = y.run("--проверка", "--поезд", sha)
    assert "замок очереди слияния взят" in out, f"пара отказа хода принята за пару среза:\n{out}"
    assert f"срез: проект {master}, пакет {sha}" in out, f"срез проекта не master под замком:\n{out}"


CASES = [
    ("а) чистый двор — 0 находок, все замки названы, < 2 мин, тихо", case_clean),
    ("б) заметки: не тот номер (6в)", case_notes),
    ("в) секрет в сборке (5)", case_secret),
    ("г) след установки в сборке (6)", case_trace),
    ("д) след в прошлой секции CHANGELOG (6б)", case_release_title),
    ("е) истёкший карантин — не находка поезда", case_quarantine),
    ("е2) карантин истекает в ближайшие сутки — тревога, не стоп", case_quarantine_due_soon_alerts),
    ("ж) непроверенный статус без записи пропуска (3)", case_status_no_waiver),
    ("з) годная запись пропуска — срок назван, не находка", case_status_waiver_ok),
    ("и) запись пропуска истекает раньше ворот — находка", case_status_waiver_expiring),
    ("к) все находки сразу — одним списком", case_all_at_once),
    ("л) --проверка: чек-лист первым, согласие — находка", case_check_mode_consent),
    ("м) --поезд: отказ до среза и ворот", case_train_refuses_before_slice),
    ("м2) --поезд: отказ чек-листа называет находки в «красные» train.step", case_train_refusal_names_findings),
    ("м3) --поезд: train.step несёт «находки» — метка и первая строка каждой", case_train_refusal_finding_lines),
    ("н) --поезд: непроверенное огласится лишь по согласию поезда — не обещано без условия",
     case_train_unverified_promise),
    ("п) --поезд: нет согласия поезда — замок 3 находка до среза, задачи в первой строке", case_train_no_consent_refuses),
    ("р) --поезд: запись пропуска поезду не нужна и не судится", case_train_waiver_not_needed),
    ("р2) --поезд: сбой вызова согласия — повтор, годный ответ открывает", case_train_consent_call_retried),
    ("р3) --поезд: сбой вызова держится — находка «вызов упал» с хвостом", case_train_consent_call_keeps_failing),
    ("с) --поезд: красное живое на машине — находка до среза", case_live_red),
    ("т) --поезд: красная типовая копия (6г) рядом с воротами — ход стоит отказом 6г", case_typical_red),
    ("т2) --поезд без runner: стенд 6г фоном, ворота сразу, итог ждёт обоих", case_train_typical_parallel_local),
    ("т2б) --поезд: красная 6г гасит ворота и сразу ведёт в отказ 6г", case_train_typical_red_stops_gates),
    ("т3) --поезд: чек-лист и 6г пишут train.stage начала и конца", case_train_stage_events),
    ("т4) голый чек-лист журнал поезда не пишет", case_checklist_no_train_events),
    ("т5) --поезд до пуша: сборка, следы, 6г-бой, отправка ветки и тега — парами по порядку, ts и секунды",
     case_train_stage_push),
    ("у) запись пропуска короче поезда с ожиданием очереди — находка", case_waiver_queue_wait),
    ("ф) запись пропуска короче недавних ходов поезда — находка", case_waiver_train_history),
    ("х) запись пропуска переживёт короткий поезд — не находка", case_waiver_short_history_ok),
    ("ц) находка дешёвого замка — живое и 6г отложены, не зовутся", case_heavy_deferred),
    ("ч) дешёвые чисты — живое и 6г зовутся последними", case_heavy_last),
    ("щ) --поезд: красная прошлого 6г ещё красна — находка за минуты, живое и полный стенд не зовутся",
     case_typical_rerun_red),
    ("э) красные прошлого 6г позеленели — повтор до живого и полного стенда, ход полный", case_typical_rerun_first),
    ("я1) тень 6г: красный runner не решает, пара записана", case_runner_shadow_green),
    ("я2) тень 6г: здешняя красная решает, пара записана", case_runner_shadow_red),
    ("я3) бой 6г: вердикт с runner, здешний стенд не строится", case_runner_fight_verdict),
    ("я4) бой 6г: код 10 — судит здешний, вслух", case_runner_fight_unavailable),
    ("я4в) бой 6г: код 2 коробки — судит здешний, не отказ", case_runner_fight_box_trouble),
    ("я4б) бой 6г: runner зелёный, здешняя игрушка красная — отказ", case_runner_fight_toy_red),
    ("я5) бой 6г: код 11 — отказ без перегона здесь", case_runner_fight_ceiling),
    ("я6) бой поезда: 6г фоном, ворота сразу, итог ждёт обоих, два ts", case_runner_parallel),
    ("я7) бой поезда: ворота зелёные, 6г красна — ход стоит отказом 6г", case_runner_parallel_typical_red),
    ("я8) бой поезда: ход оборван сигналом — клиент runner не сирота", case_runner_killed_with_train),
    ("я9) ключи runner — из паспорта, окружение их не подменяет", case_runner_keys_not_from_env),
    ("ш) пакет ушёл за ход — сборка пересобрана и судится, не отказ", case_stale_build_rebuilt),
    ("о) ход без ключей: не тот номер — отказ 6в до кнопки, согласие не спрошено", case_bare_run_notes_before_button),
    ("ю1) поезд: файл заметок довода — в сборке всех путей, 6в судит его, а не пакет", case_train_notes_file_judged),
    ("ю2) поезд: пара в журнале — срез без замка очереди слияния, не ждёт", case_train_pair_no_queue_lock),
    ("ю3) поезд: пара отказа хода (без замка) — не пара среза, срез под замком", case_train_unlocked_pair_not_trusted),
]


# Секунды долгих случаев на втором сервере — веса деления на шарды; прочие весят USUAL_SEC.
USUAL_SEC = 5
SLOW_SEC = {
    "case_train_notes_file_judged": 20, "case_train_stage_push": 17, "case_train_unlocked_pair_not_trusted": 17,
    "case_train_pair_no_queue_lock": 16, "case_runner_killed_with_train": 15, "case_train_typical_parallel_local": 14,
    "case_train_stage_events": 13, "case_train_consent_call_keeps_failing": 11, "case_runner_parallel": 10,
    "case_train_consent_call_retried": 10, "case_typical_red": 9, "case_train_typical_red_stops_gates": 9,
    "case_runner_parallel_typical_red": 9, "case_stale_build_rebuilt": 9}


def main() -> int:
    failed = 0
    only, cases, listing = take_shard(sys.argv[1:], CASES, [SLOW_SEC.get(c[1].__name__, USUAL_SEC) for c in CASES])
    cases = [c for c in cases if not only or any(c[0].startswith(o) for o in only)]
    if listing:
        print("\n".join(title for title, _ in cases))
        return 0
    for title, case in cases:
        started = time.monotonic()
        with tempfile.TemporaryDirectory(prefix="publish-checklist-probe-") as tmp:
            try:
                case(Path(tmp))
                print(f"  ок    {title}", flush=True)
            except (AssertionError, subprocess.TimeoutExpired) as err:
                failed += 1
                print(f"  ПЛОХО {title}: {err}", flush=True)
        print(f"  секунд {time.monotonic() - started:.1f} · {case.__name__}", flush=True)
    print(f"ЧЕК-ЛИСТ ВЫПУСКА: случаев {len(cases)}, неудач {failed}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
