#!/usr/bin/env python3
"""Проба: предпроверка подачи очереди слияния — за секунды судит то, что очередь отказывает часами.

Откуда взята. Замер 13.12 (queue-throughput.py): 101 подача, 45 отказов, 29 слито; из 18,5 ч занятой
очереди 9,4 ч ушло на отказы. Классы отказов (разбор 64 брошенных веток): конфликт с master,
«пайплайн» (карточка трейлера в plan, карта не проходит схему), «мутации стоят». Ветка узнавала об
отказе через часы ожидания и прогон ворот; предпроверка говорит это до постановки заявки.

Что доказывает (стенд scripts/test_merge_queue.py: свой git-проект, пакет, LOG_DIR):
  * п1 конфликт с master в обычном файле — код 1, класс и имя файла, заявки нет, ворота не шли;
  * п2 конфликт только в реестре, который очередь снимает сама, — предпроверка пропускает;
  * п3 карта ветки поверх master красная у судьи карты — отказ классом «карта»;
  * п4 та же карта красна и на master — не судится;
  * п5 карточка трейлера Dev-Map в plan — отказ «пайплайн» с карточкой и причиной «в статусе plan»;
    карта стенда — `tasks: [{id, status, глубина}]`, как dev-map.yaml (плоская карта дала бы «карточки нет»);
  * п5б карточка трейлера с глубиной «кем: автомат» — отказ «пайплайн», причина «заготовка автомата»;
  * п5в карточки трейлера нет в карте — отказ «пайплайн», причина «карточки нет»;
  * п5г карточка трейлера в wip с глубиной смены — пайплайн не отказывает;
  * п6 текст мутации, чей файл ветка тронула, в версии ветки не найден — «мутации стоят»;
  * п7 текст мутации встал дважды — тоже отказ;
  * п8 мутация, что стоит и на master, — не судится;
  * п9 чистая ветка подаётся и сливается;
  * п10 дверь --без-предпроверки с причиной — заявка встаёт, причина в журнале;
  * п11 --только-предпроверка — говорит вердикт, заявку не ставит;
  * п12 предмет назван от пакета (`${STARTER_DIR}/harness/scripts/tool.py`), ветка правит его проектную
    пару — отставший текст отказывает и назван именем случая;
  * п13 та же мутация отстала и на master — не судится;
  * п14 предмет живёт только в пакете (`${STARTER_DIR}/USTANOVIT.sh`): отставший текст ветки — отказ,
    верный — чисто; незакоммиченное в пакете не судится, сам пакет не тронут;
  * п15 проверки всего дерева из `предпроверка_дерева:` (release-train.yaml), командой из gates.sh:
    git без флага и `| grep -q` под pipefail — отказ с именем проверки (судьи — настоящие);
  * п16 проверка красна и на master — ветку не держит;
  * п17 в диффе нет .sh/.py — проверки дерева не зовутся;
  * п18 имени из списка нет в gates.sh — отказ с именем, а не молчание;
  * п19 ветка вычистила список проверок — её судят всё равно: список из master;
  * п20 судья упал (traceback, SIGKILL) и на ветке, и на master — «проверка не исполнилась», не «чисто»;
  * п21 master починил, ветка отстала — судится дерево слияния, а не вершина ветки;
  * п22 конфликт в снимаемом реестре и правка .py — проверки дерева не видят маркеров, несверенные
    тексты мутаций названы строкой;
  * п23 судья висит — снят по пределу вместе с потомками, назван находкой;
  * п24 прибор сверки текстов: новый файл lib ветки ему виден; упал или без строки итога — находка;
  * п25 `предпроверка_дерева` есть, а не список — отказ;
  * п26 проверка снята веткой и в gates.sh, и в списке (переименование) — строка, а не отказ;
  * п27 коммит в пакет посреди сверки не меняет её: sha пакета взят один раз;
  * п28 правка данных судьи (yaml в harness/config) судится, как правка кода;
  * п29 таблица мутаций, сломанная веткой, — находка;
  * п30 собранный документ удалён веткой, а master его пересобрал — «конфликт с master» с именем;
  * п31 след установки (id карточки) в файле для пакета, не .sh/.py, — отказ с файлом и строкой; в файле,
    что в пакет не едет, — не след; судить нечем — находка;
  * п32 судья карты упал и на ветке, и на master — находка;
  * п33 новый файл ветки уже лежит неотслеживаемым в основном дереве — отказ с перечнем и пометкой
    «одинаковы / разные», сами файлы не тронуты; лежащий под .gitignore слиянию не мешает, а
    журнал задачи очередь коммитит сама — не находка;
  * п34 сверка из `предпроверка_по_входам:` зовётся, когда её берут дешёвые правила выбора: задетый
    `входы_проб:` (не код) — отказ с именем, новый файл ветки (`новые_файлы_судят:`) — звалась;
    посторонний файл — не звалась; имени сверки нет в gates.sh ветки — отказ с именем.
  * п35 собранный документ из `предпроверка_пересобрать:` отстал в дереве слияния от данных обеих сторон —
    перед сверкой по входам он собран заново генератором (как после rebase очереди): чисто.
  * п36 боевой `предпроверка_дерева:` с командой из боевого gates.sh останавливает вызов функции выше
    определения и кириллическое имя в bash; «отправители» в списке названы.
  * п37 крупная работа карточки в wip без spec: — отказ «пайплайн» с ценой, как у ворот; со spec:, с дверью
    коммита и когда объём дал собранный документ — не отказ.
  * п38 быстрая проверка выбора очереди (судит весь код, как «реестр /tmp») красна на дереве слияния —
    отказ с её именем и выводом; красна и на master — строка, а не отказ;
  * п39 долгая по замеру не зовётся; без замера и не вошедшая в общий потолок названы; порог 0 — не зовутся;
  * п40 проверку, которую берёт только полный выбор (перепись читателей), предпроверка не зовёт: её судит очередь.
  * п41 «кто зовёт» в режиме коммита: паспорт ветки без вызова — отказ с файлом, с вызовом — чисто; мёртвый
    и на master не держит ветку, даже если она правит его файл; при конфликте реестра чужой паспорт не судится.
  * п42 «кто зовёт» не винит ветку в чужом: правленый паспорт мёртвого и на master, паспорт, снятый на master;
    сбой судьи на master — «проверка не исполнилась».
  * п43 «файлы суда ветки» в боевом списке: ветка подключила к хуку файл мимо `файлы_суда:` — отказ с именем;
    внесла его в список — чисто.
  * п44 долг кода судится до заявки: длинная функция и поднятая рукой отметка — отказ; отставшая отметка и
    конфликт отметок с master — чисто, их пересобирает очередь.
  * п45 карточка трейлера судится по всей истории с веткой: бумаги нет — отказ со словом судьи, бумага
    приехала в ветке — чисто; чужая карточка с долгом ветку не держит.
  * п46 прошлый отказ ворот той же ветки назван словами красного гейта; после слияния — молчит.
  * п47 метки конфликта, внесённые любым коммитом ветки, — отказ с коммитом и файлом, даже если следующий их
    снял: rebase идёт по коммитам. Метки внутри строки и снятые веткой чужие — не находка.

Дверь мутаций: HARNESS_MERGE_QUEUE — путь механизма (мутировать КОПИЮ, соседи — ссылки на scripts/*).
Прогон: python3 scripts/test_merge_queue_presubmit.py [--случай <часть имени>]
"""
from __future__ import annotations

import concurrent.futures
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_merge_queue as mq  # noqa: E402
from stand import with_imports  # noqa: E402 — каталог lib добавил test_merge_queue

SOURCE = Path(__file__).resolve().parent
TABLE = "harness/config/probe-mutations.yaml"
# Судья карты стенда: красна карта со словом ПЛОХО. Прочие вызовы — ворота стенда, зелёные.
STUB_GATE = """#!/usr/bin/env bash
if [ "${1:-}" = "--devmap-only" ]; then
  echo "$2" >> "$LOG_DIR/stub-devmap.log"
  if grep -q УПАЛ "$2"; then kill -9 $$; fi
  if grep -q ПЛОХО "$2"; then echo "[dev-map] ✗ стенд: в карте ПЛОХО"; exit 1; fi
  exit 0
fi
echo "== $PWD" >> "$LOG_DIR/stub-gate.log"
exit 0
"""
DEPTH = "{ уровень: обычная, характер: разработка, кем: смена, когда: 2026-12-14 }"
AUTO_DEPTH = "{ уровень: обычная, характер: починка, кем: автомат, когда: 2026-12-14 }"


def card(task_id: str, status: str, depth: str = DEPTH) -> str:
    return f"      - {{ id: {task_id}, status: {status}, глубина: {depth} }}\n"


def devmap(*cards: str) -> str:
    """Карта стенда той же формы, что dev-map.yaml: tracks[].tasks[] с id, status, глубина."""
    return ("version: 1\ntracks:\n  - id: harness\n    tasks:\n"
            + card("hr.a", "wip") + card("hr.p", "plan") + card("hr.auto", "wip", AUTO_DEPTH) + "".join(cards))


TABLE_TEXT = ("пробы:\n  scripts/test_tool.py:\n    механизм: scripts/tool.py\n"
              "    мутация: ['s@x = 1@x = 2@']\n    мутация_случай: ['значение подменено']\n")


def stand(tmp: Path, name: str) -> mq.Stand:
    """Стенд с включённой предпроверкой, судьями карты и пайплайна и прибором сверки текстов мутаций."""
    s = mq.Stand(tmp / name)
    with s.conf.open("a", encoding="utf-8") as fh:
        fh.write('MERGE_QUEUE_PRESUBMIT="1"\n')
    files = {"scripts/pre-commit-gate.sh": STUB_GATE,
             "dev-map.yaml": devmap(), "scripts/tool.py": "x = 1\n",
             TABLE: TABLE_TEXT, "harness/config/invariants.yaml": "инварианты: []\n"}
    device_parts = [f"scripts/lib/{p.name}" for p in (SOURCE / "lib").glob("mutation_*")]
    for rel in ("scripts/mutation-probe.sh", "scripts/lib/config.sh", "scripts/lib/config.py", *device_parts):
        files[rel] = (SOURCE.parent / rel).read_text(encoding="utf-8")
    mq.commit_files(s.proj, files, "стенд предпроверки")
    # Пакет несёт файлы harness/ master: иначе слияние п9 отказало бы кодом 7, а не предпроверкой.
    mq.commit_files(s.pkg, {"harness/" + r if not r.startswith("harness/") else r: t
                            for r, t in files.items() if r.startswith(("harness/", "scripts/"))},
                    "стенд в пакете")
    return s


def queued(s: mq.Stand) -> list:
    folder = s.logs / "merge-queue" / "заявки"
    return sorted(p.name for p in folder.iterdir()) if folder.is_dir() else []


def gates_ran(s: mq.Stand) -> bool:
    return (s.logs / "stub-gate.log").exists()


def presubmit_fields(data: dict) -> list:
    return [f.get("класс") for f in data.get("предпроверка") or []]


def case_conflict(tmp: Path) -> None:
    # Поломка: конфликт узнаётся через часы в пачке; файл не назван; заявка встала.
    print("п1) конфликт с master — отказ при подаче")
    s = stand(tmp, "p1")
    branch, wt = s.tree("p1")
    s.change(wt, "c.txt", "помощник\n", "ветка правит c")
    mq.commit_files(s.proj, {"c.txt": "master\n"}, "master правит c")
    code, data, out = s.queue(branch, "--json")
    mq.check("п1: код 1", 1, code)
    mq.check("п1: причина — предпроверка", "предпроверка", data.get("причина"))
    mq.check("п1: класс «конфликт с master»", ["конфликт с master"], presubmit_fields(data))
    mq.check("п1: файл назван", ["c.txt"], data.get("конфликт"))
    mq.check("п1: в выводе файл и что делать", (True, True), ("c.txt" in out, "rebase" in out))
    mq.check("п1: заявки нет, ворота не шли", ([], False), (queued(s), gates_ran(s)))


def case_removable_conflict(tmp: Path) -> None:
    # Поломка: предпроверка отказывает конфликт, который очередь снимает сама (реестр объединением).
    print("п2) конфликт только в снимаемом реестре — пропускается")
    s = stand(tmp, "p2")
    branch, wt = s.tree("p2")
    s.change(wt, TABLE, TABLE_TEXT + "  scripts/test_b.py: {}\n", "ветка дописала реестр")
    mq.commit_files(s.proj, {TABLE: TABLE_TEXT + "  scripts/test_m.py: {}\n"}, "master дописал реестр")
    code, data, out = s.queue(branch, "--только-предпроверка", "--json")
    mq.check("п2: код 0, отказов нет", (0, []), (code, presubmit_fields(data)))


def case_bad_map(tmp: Path) -> None:
    # Поломка: карта ветки не судится при подаче; судится карта ветки без master.
    print("п3) карта ветки поверх master красная — отказ «карта»")
    s = stand(tmp, "p3")
    branch, wt = s.tree("p3")
    s.change(wt, "dev-map.yaml", devmap(card("hr.b", "ПЛОХО")), "ветка портит карту")
    mq.commit_files(s.proj, {"c.txt": "master\n"}, "master ушёл")
    code, data, out = s.queue(branch, "--json")
    mq.check("п3: код 3", 3, code)
    mq.check("п3: класс «карта»", ["карта"], presubmit_fields(data))
    mq.check("п3: вывод несёт слово судьи", True, "в карте ПЛОХО" in out)
    mq.check("п3: заявки нет", [], queued(s))


def case_map_red_on_master(tmp: Path) -> None:
    # Поломка: красное master приписывается ветке — подача отказана за чужую беду.
    print("п4) карта красна и на master — не судится")
    s = stand(tmp, "p4")
    mq.commit_files(s.proj, {"dev-map.yaml": devmap(card("hr.m", "ПЛОХО"))}, "master портит карту")
    branch, wt = s.tree("p4")
    s.change(wt, "dev-map.yaml", devmap(card("hr.m", "ПЛОХО"), card("hr.b", "wip")), "ветка дописала карту")
    code, data, _ = s.queue(branch, "--только-предпроверка", "--json")
    mq.check("п4: код 0, отказов нет", (0, []), (code, presubmit_fields(data)))


def trailer_commit(s: mq.Stand, name: str, task_id: str) -> str:
    branch, wt = s.tree(name)
    s.write(wt, "e.txt", "работа\n")
    mq.git(wt, "add", "e.txt")
    mq.git(wt, "commit", "-qm", f"работа\n\nDev-Map: {task_id}")
    return branch


def pipeline_verdict(data: dict) -> list:
    return [(f.get("где"), f.get("что_делать")) for f in data.get("предпроверка") or []
            if f.get("класс") == "пайплайн"]


def case_pipeline(tmp: Path) -> None:
    # Поломка: трейлер не судится; статус plan не отказывает; карта читается плоско и hr.p — «карточки нет».
    print("п5) карточка трейлера в plan — отказ «пайплайн»")
    s = stand(tmp, "p5")
    code, data, out = s.queue(trailer_commit(s, "p5", "hr.p"), "--json")
    mq.check("п5: код 3", 3, code)
    mq.check("п5: класс «пайплайн»", ["пайплайн"], presubmit_fields(data))
    verdict = pipeline_verdict(data)
    mq.check("п5: вердикт назвал карточку", ["hr.p"], [where for where, _ in verdict])
    mq.check("п5: причина — статус plan", [True], ["в статусе plan" in todo for _, todo in verdict])
    mq.check("п5: карточка и причина в выводе", (True, True), ("hr.p" in out, "в статусе plan" in out))
    mq.check("п5: заявки нет, ворота не шли", ([], False), (queued(s), gates_ran(s)))


def case_pipeline_auto(tmp: Path) -> None:
    # Поломка: глубина-заготовка автомата не судится; судится как «нет карточки».
    print("п5б) глубина карточки трейлера «кем: автомат» — отказ «пайплайн»")
    s = stand(tmp, "p5b")
    code, data, _ = s.queue(trailer_commit(s, "p5b", "hr.auto"), "--только-предпроверка", "--json")
    mq.check("п5б: код 3, «пайплайн»", (3, ["пайплайн"]), (code, presubmit_fields(data)))
    verdict = pipeline_verdict(data)
    mq.check("п5б: карточка и причина «заготовка автомата»", [("hr.auto", True)],
             [(where, "заготовка автомата" in todo) for where, todo in verdict])


def case_pipeline_missing(tmp: Path) -> None:
    # Поломка: трейлер без карточки пропускается — гейт пайплайна откажет через часы.
    print("п5в) карточки трейлера нет в карте — отказ «пайплайн»")
    s = stand(tmp, "p5c")
    code, data, _ = s.queue(trailer_commit(s, "p5c", "hr.none"), "--только-предпроверка", "--json")
    mq.check("п5в: код 3, «пайплайн»", (3, ["пайплайн"]), (code, presubmit_fields(data)))
    mq.check("п5в: карточка и причина «карточки нет»", [("hr.none", True)],
             [(where, "карточки нет" in todo) for where, todo in pipeline_verdict(data)])


def case_pipeline_ok(tmp: Path) -> None:
    # Поломка: пайплайн отказывает карточку в работе с глубиной смены.
    print("п5г) карточка трейлера в wip с глубиной смены — не отказ")
    s = stand(tmp, "p5d")
    code, data, _ = s.queue(trailer_commit(s, "p5d", "hr.a"), "--только-предпроверка", "--json")
    mq.check("п5г: код 0, отказов нет", (0, []), (code, presubmit_fields(data)))


def case_pipeline_size(tmp: Path) -> None:
    # Поломка: цену не судят; собранный документ идёт в цену; дверь коммита не видна; карта читается не с ветки.
    print("п37) крупная карточка без spec: — отказ до заявки, мерка ворот")
    s = stand(tmp, "p37")
    registry = "механизмы:\n- файл: scripts/build-doc.py\n  собирает: docs/built.md\n"
    mq.commit_files(s.proj, {"harness/config/mechanisms.yaml": registry}, "реестр")
    spec_card = card("hr.s", "wip").replace(" }\n", ", spec: docs/spec.md }\n")

    def verdict(name: str, big: str, task_id: str = "hr.n", trailer: str = "") -> list:
        branch, wt = s.tree(name)
        files = {f"new/{name}{i}.md": "строка\n" for i in range(10)}
        files |= {big: "строка\n" * 350, "dev-map.yaml": devmap(card("hr.n", "wip"), spec_card)}
        for rel, text in files.items():
            s.write(wt, rel, text)
        mq.git(wt, "add", "-A")
        mq.git(wt, "commit", "-qm", f"работа\n\nDev-Map: {task_id}\n{trailer}")
        _, data, _ = s.queue(branch, "--только-предпроверка", "--json")
        return [(where, "цена 6" in todo) for where, todo in pipeline_verdict(data)]

    mq.check("п37: крупная без spec: — карточка и цена", [("hr.n", True)], verdict("p37a", "new/big.md"))
    mq.check("п37: объём дал собранный документ — чисто", [], verdict("p37b", "docs/built.md"))
    mq.check("п37: spec: есть — чисто", [], verdict("p37c", "new/big.md", "hr.s"))
    mq.check("п37: дверь коммита — чисто", [], verdict("p37d", "new/big.md", trailer="Pipeline-Door: стенд\n"))


def case_mutation_lost(tmp: Path) -> None:
    # Поломка: тексты мутаций не сверяются при подаче; сверяются по master, а не по ветке.
    print("п6) текст мутации не найден в коде ветки — отказ «мутации стоят»")
    s = stand(tmp, "p6")
    branch, wt = s.tree("p6")
    s.change(wt, "scripts/tool.py", "x = 3\n", "ветка правит код под мутацией")
    code, data, out = s.queue(branch, "--json")
    mq.check("п6: код 3", 3, code)
    mq.check("п6: класс «мутации стоят»", ["мутации стоят"], presubmit_fields(data))
    mq.check("п6: файл назван", True, "scripts/tool.py" in out)
    mq.check("п6: заявки нет, ворота не шли", ([], False), (queued(s), gates_ran(s)))


def case_mutation_twice(tmp: Path) -> None:
    # Поломка: «ровно один раз» не судится — sed сядет не туда.
    print("п7) текст мутации встал дважды — отказ")
    s = stand(tmp, "p7")
    branch, wt = s.tree("p7")
    s.change(wt, "scripts/tool.py", "x = 1\nx = 1\n", "ветка удвоила строку")
    code, data, _ = s.queue(branch, "--только-предпроверка", "--json")
    mq.check("п7: код 3, «мутации стоят»", (3, ["мутации стоят"]), (code, presubmit_fields(data)))


def case_mutation_red_on_master(tmp: Path) -> None:
    # Поломка: стоящая и на master мутация отказывает ветку, которая её не ломала.
    print("п8) мутация отстала и на master — не судится")
    s = stand(tmp, "p8")
    mq.commit_files(s.proj, {"scripts/tool.py": "x = 5\n"}, "master увёл код из-под мутации")
    branch, wt = s.tree("p8")
    s.change(wt, "scripts/tool.py", "x = 5\ny = 0\n", "ветка правит тот же файл")
    code, data, out = s.queue(branch, "--только-предпроверка", "--json")
    # Поломка: правка одной строки большого файла тянет сверку всех его мутаций — предел 300 с.
    mq.check("п8: правка мимо текста мутации — запись не сверяется", (0, False), (code, "стоит и на master" in out))
    s.change(wt, TABLE, s.read(TABLE) + "    заметка: ветка тронула запись\n", "ветка правит запись")
    code, data, out = s.queue(branch, "--только-предпроверка", "--json")
    mq.check("п8: запись тронута — сверена, беда master не в счёт", (0, [], True),
             (code, presubmit_fields(data), "стоит и на master" in out))


def case_clean(tmp: Path) -> None:
    # Поломка: предпроверка отказывает чистую ветку или ломает обычное слияние.
    print("п9) чистая ветка подаётся и сливается")
    s = stand(tmp, "p9")
    branch, wt = s.tree("p9")
    tip = s.change(wt, "a.txt", "ветка\n", "чистая правка")
    code, data, _ = s.queue(branch, "--json")
    mq.check("п9: код 0, слито", (0, "слито"), (code, data.get("итог")))
    mq.check("п9: master на вершине ветки", tip, s.sha())


def case_door(tmp: Path) -> None:
    # Поломка: дверь не открывается; открывается без следа в журнале.
    print("п10) --без-предпроверки — заявка встаёт, причина в журнале")
    s = stand(tmp, "p10")
    branch, wt = s.tree("p10")
    s.change(wt, "c.txt", "помощник\n", "ветка правит c")
    mq.commit_files(s.proj, {"c.txt": "master\n"}, "master правит c")
    code, data, _ = s.queue(branch, "--без-предпроверки", "проверка двери", "--json")
    mq.check("п10: отказ — конфликтом очереди, не предпроверкой", (1, None),
             (code, data.get("предпроверка")))
    rows = [r for r in s.rows() if r.get("event") == "mq.предпроверка-обход"]
    mq.check("п10: строка обхода с причиной", ["проверка двери"],
             [(r.get("data") or {}).get("причина_обхода") for r in rows])


def case_dry(tmp: Path) -> None:
    # Поломка: «только сказать» ставит заявку или сливает.
    print("п11) --только-предпроверка — вердикт без заявки")
    s = stand(tmp, "p11")
    branch, wt = s.tree("p11")
    s.change(wt, "a.txt", "ветка\n", "чистая правка")
    before = s.sha()
    code, data, _ = s.queue(branch, "--только-предпроверка", "--json")
    mq.check("п11: код 0, master не тронут, заявки нет", (0, before, []), (code, s.sha(), queued(s)))
    mq.check("п11: время предпроверки в отчёте", True, isinstance(data.get("предпроверка_с"), (int, float)))


def case_last_refusal(tmp: Path) -> None:
    # Поломка: предпроверка молчит о прошлом отказе ворот; показывает чужой или давний итог;
    # слова пропали после слияния ветки не с этим итогом.
    print("п46) прошлый отказ ворот — слова гейта в предпроверке")
    s = stand(tmp, "p46")
    branch, wt = s.tree("p46")
    s.change(wt, "a.txt", "ветка\n", "чистая правка")
    folder = s.logs / "merge-queue" / "итоги"
    folder.mkdir(parents=True, exist_ok=True)

    def outcome(name: str, age: int, **fields) -> None:
        path = folder / f"{name}.json"
        path.write_text(json.dumps({"отчёт": {"ветка": branch, "код": 3, "красные": ["пайплайн"], **fields},
                                    "вывод": ""}, ensure_ascii=False), encoding="utf-8")
        os.utime(path, (time.time() - age,) * 2)

    outcome("9-давний", 500, хвост=["давние слова"])
    outcome("1-последний", 100, хвост=["бумага от прошлого кода"], суд="master")
    outcome("2-чужой", 50, ветка="другая", хвост=["чужие слова"])
    code, _, out = s.queue(branch, "--только-предпроверка")
    mq.check("п46: код 0, названы гейт, суд и слова последнего отказа этой ветки", (0, True, True, False, False),
             (code, "(суд master): пайплайн" in out, "  | бумага от прошлого кода" in out,
              "давние слова" in out, "чужие слова" in out))
    outcome("3-слито", 10, код=0, красные=[])
    _, _, out = s.queue(branch, "--только-предпроверка")
    mq.check("п46: последний итог — слияние: прошлого отказа нет", False, "прошлый отказ" in out)


# Предмет записи назван от пакета: первый едет из проекта (пара scripts/tool.py), второй живёт только там.
TWIN_CASE, INSTALLER_CASE = "порча пары из пакета", "порча установщика"
INSTALLER = "USTANOVIT.sh"


def package_table(installer_text: str = "шаг=1") -> str:
    return ("пробы:\n"
            "  scripts/test_twin.py:\n    механизм: ${STARTER_DIR}/harness/scripts/tool.py\n"
            f"    мутация: ['s@x = 1@x = 2@']\n    мутация_случай: ['{TWIN_CASE}']\n"
            f"  scripts/test_installer.py:\n    механизм: ${{STARTER_DIR}}/{INSTALLER}\n"
            f"    мутация: ['s@{installer_text}@шаг=0@']\n    мутация_случай: ['{INSTALLER_CASE}']\n")


def package_stand(tmp: Path, name: str) -> mq.Stand:
    s = stand(tmp, name)
    mq.commit_files(s.proj, {TABLE: package_table()}, "предметы от пакета")
    mq.commit_files(s.pkg, {TABLE: package_table(), INSTALLER: "шаг=1\n"}, "установщик в пакете")
    return s


def case_package_twin_lost(tmp: Path) -> None:
    # Поломка: путь от пакета сравнивается с путём ветки буквально — запись не судится вовсе (24.12).
    print("п12) предмет от пакета, ветка правит его пару в проекте — отказ «мутации стоят»")
    s = package_stand(tmp, "p12")
    branch, wt = s.tree("p12")
    s.change(wt, "scripts/tool.py", "x = 3\n", "ветка правит код под мутацией")
    code, data, out = s.queue(branch, "--json")
    mq.check("п12: код 3, один отказ «мутации стоят»", (3, ["мутации стоят"]), (code, presubmit_fields(data)))
    mq.check("п12: названы случай и предмет как в реестре", (True, True),
             (TWIN_CASE in out, "${STARTER_DIR}/harness/scripts/tool.py" in out))
    mq.check("п12: заявки нет, ворота не шли", ([], False), (queued(s), gates_ran(s)))


def case_package_twin_red_on_master(tmp: Path) -> None:
    # Поломка: сторона названа в пути предмета — строки master и ветки не вычитаются.
    print("п13) мутация предмета от пакета отстала и на master — не судится")
    s = package_stand(tmp, "p13")
    mq.commit_files(s.proj, {"scripts/tool.py": "x = 5\n"}, "master увёл код из-под мутации")
    branch, wt = s.tree("p13")
    s.change(wt, TABLE, s.read(TABLE) + "    заметка: ветка тронула запись\n", "ветка правит запись")
    code, data, _ = s.queue(branch, "--только-предпроверка", "--json")
    mq.check("п13: код 0, отказов нет", (0, []), (code, presubmit_fields(data)))


def case_package_only(tmp: Path) -> None:
    # Поломка: предмета нет в проекте — «файла нет на диске» у верного текста либо молчание у отставшего.
    print("п14) предмет живёт только в пакете — сверка по коммиту пакета, только чтение")
    s = package_stand(tmp, "p14")
    mq.commit_files(s.pkg, {INSTALLER: "шаг=2\n"}, "установщик сменил строку")
    s.write(s.pkg, INSTALLER, "шаг=3\n")
    before = (s.sha("HEAD", s.pkg), mq.git(s.pkg, "status", "--porcelain"), s.read(INSTALLER, s.pkg))
    for name, text, expected in (("p14a", "шаг=2", (0, [])), ("p14b", "шаг=3", (3, ["мутации стоят"]))):
        branch, wt = s.tree(name)
        s.change(wt, TABLE, package_table(text), "ветка правит текст мутации")
        code, data, out = s.queue(branch, "--только-предпроверка", "--json")
        mq.check(f"п14: текст «{text}» при «шаг=2» в коммите пакета", expected, (code, presubmit_fields(data)))
        mq.check(f"п14: случай назван только в отказе («{text}»)", bool(expected[0]), INSTALLER_CASE in out)
        mq.check(f"п14: совет — уложить заплату, назван коммит пакета («{text}»)", bool(expected[0]),
                 "уложить заплату" in out and before[0][:10] in out)
    mq.check("п14: пакет не тронут", before,
             (s.sha("HEAD", s.pkg), mq.git(s.pkg, "status", "--porcelain"), s.read(INSTALLER, s.pkg)))


TREE_JUDGES = {"quotepath": "scripts/check-quotepath-flag.py",
               "падение под set -e": "scripts/check-failure-under-set-e.py"}
TRACE = "след дерева"
BLIND_GIT = 'import subprocess\nsubprocess.run(["{}", "ls-files"])\n'.format("git")
PIPED_GREP = "#!/usr/bin/env bash\nset -euo pipefail\nif printf 'x' | grep -q x; then echo y; fi\n"


def tree_stand(tmp: Path, name: str) -> mq.Stand:
    """Стенд с настоящими судьями дерева; третья проверка только оставляет след своего запуска."""
    s = stand(tmp, name)
    files = {rel: (SOURCE.parent / rel).read_text(encoding="utf-8")
             for rel in with_imports(SOURCE.parent, (*TREE_JUDGES.values(), "harness/config/pipe-grep-q.yaml"))}
    names = [*TREE_JUDGES, TRACE]
    files["scripts/gates.sh"] = s.read("scripts/gates.sh") + "".join(
        f'проверка "{check}" python3 {path}\n' for check, path in TREE_JUDGES.items()
    ) + f'проверка "{TRACE}" bash -c \'echo x >> "$LOG_DIR/tree.log"\'\n'
    files["harness/config/release-train.yaml"] = s.read("harness/config/release-train.yaml") + \
        "предпроверка_дерева:\n" + "".join(f"  - {check}\n" for check in names)
    mq.commit_files(s.proj, files, "судьи дерева")
    return s


def tree_verdict(s: mq.Stand, name: str, rel: str, text: str) -> tuple:
    branch, wt = s.tree(name)
    s.change(wt, rel, text, "правка ветки")
    code, data, _ = s.queue(branch, "--только-предпроверка", "--json")
    return code, [(f.get("класс"), f.get("где")) for f in data.get("предпроверка") or []]


def case_tree_red(tmp: Path) -> None:
    # Поломка: проверки дерева узнаются через час ворот (С10-F и С13-H, 24.12); имя проверки не названо.
    print("п15) проверка всего дерева красна на ветке — отказ с её именем")
    s = tree_stand(tmp, "p15")
    mq.check("п15: git без флага", (3, [("проверка дерева", "quotepath")]),
             tree_verdict(s, "p15a", "scripts/blind.py", BLIND_GIT))
    mq.check("п15: `| grep -q` под pipefail", (3, [("проверка дерева", "падение под set -e")]),
             tree_verdict(s, "p15b", "scripts/piped.sh", PIPED_GREP))
    mq.check("п15: чистая правка кода — чисто", (0, []), tree_verdict(s, "p15c", "scripts/ok.py", "x = 1\n"))


def case_tree_red_on_master(tmp: Path) -> None:
    # Поломка: чужая красная master держит каждую подачу.
    print("п16) проверка дерева красна и на master — не судится")
    s = tree_stand(tmp, "p16")
    mq.commit_files(s.proj, {"scripts/blind.py": BLIND_GIT}, "master красен")
    code, found, out = branch_verdict(s, "p16", CODE)
    mq.check("п16: код 0, отказов нет", (0, []), (code, found))
    mq.check("п16: непосуженное названо", True, "quotepath: красна и на master" in out)


def case_tree_no_code(tmp: Path) -> None:
    # Поломка: правка карты или документа платит за проверки кода.
    print("п17) в диффе нет .sh/.py — проверки дерева не зовутся")
    s = tree_stand(tmp, "p17")
    mq.check("п17: правка текста — чисто", (0, []), tree_verdict(s, "p17a", "a.txt", "ветка\n"))
    mq.check("п17: следа запуска нет", False, (s.logs / "tree.log").exists())
    tree_verdict(s, "p17b", "scripts/ok.py", "x = 1\n")
    mq.check("п17: на правке кода след есть", True, (s.logs / "tree.log").exists())


def case_tree_unknown(tmp: Path) -> None:
    # Поломка: проверку переименовали в gates.sh, и предпроверка молча перестала её звать.
    print("п18) имени из списка нет в gates.sh ветки — отказ с именем")
    s = tree_stand(tmp, "p18")
    gates = s.read("scripts/gates.sh").replace('"quotepath"', '"quotepath-2"')
    mq.check("п18: названа пропавшая проверка", (3, [("проверка дерева", "quotepath")]),
             tree_verdict(s, "p18", "scripts/gates.sh", gates))


# Красные, на которых ветки 25.12 сожгли круг очереди: {проверка: (файлы судьи, файл ветки, его текст)}.
LISTED_REDS = {
    "функция до определения": (
        ("scripts/check-function-before-definition.py", "scripts/lib/demon_parts.py"),
        "scripts/late.sh", "#!/usr/bin/env bash\nlate_word\nlate_word() { echo y; }\n"),
    "кириллица": (
        ("scripts/check-cyrillic-in-names.py", "scripts/hooks/guard_bash.py", "scripts/lib/*.py"),
        "scripts/named.sh", "#!/usr/bin/env bash\nимя=1\necho \"$имя\"\n"),
}


def case_listed_reds(tmp: Path) -> None:
    # Поломка: проверка сошла с боевого списка, и её красную ветка снова узнаёт кругом очереди.
    print("п36) боевой список предпроверки останавливает дешёвые красные")
    root = SOURCE.parent
    listed = yaml.safe_load((root / "harness/config/release-train.yaml").read_text(encoding="utf-8"))["предпроверка_дерева"]
    gates = (root / "scripts/gates.sh").read_text(encoding="utf-8").splitlines()
    mq.check("п36: «отправители» в боевом списке", True, "отправители" in listed)
    # Быстрые проверки при конфликте собранного документа молчат, а список судит и такое дерево.
    mq.check("п36: «реестр /tmp» в боевом списке", True, "реестр /tmp" in listed)
    for number, (check, (judge, rel, text)) in enumerate(LISTED_REDS.items(), 1):
        s = stand(tmp, f"p36-{number}")
        line = next(row for row in gates if row.startswith(f'проверка "{check}" '))
        names = [name for name in listed if name == check]
        judges = [str(path.relative_to(root)) for pattern in judge for path in sorted(root.glob(pattern))]
        files = {name: (root / name).read_text(encoding="utf-8") for name in with_imports(root, judges)}
        files["scripts/gates.sh"] = s.read("scripts/gates.sh") + line + "\n"
        files["harness/config/release-train.yaml"] = s.read("harness/config/release-train.yaml") + \
            f"предпроверка_дерева: {json.dumps(names, ensure_ascii=False)}\n"
        mq.commit_files(s.proj, files, "судья из боевых ворот")
        mq.check(f"п36: {check} — отказ до заявки", (3, [("проверка дерева", check)]),
                 tree_verdict(s, f"p36-{number}a", rel, text))
        mq.check(f"п36: {check} — чистая правка проходит", (0, []),
                 tree_verdict(s, f"p36-{number}b", "scripts/ok.py", "x = 1\n"))


JUDGE = "scripts/judge.sh"
UNRUN = "проверка не исполнилась"
CODE = {"scripts/ok.py": "x = 1\n"}


def judge_stand(tmp: Path, name: str, judge: str, listed: str = "предпроверка_дерева: [судья]\n",
                files: dict | None = None) -> mq.Stand:
    """Стенд с одной проверкой дерева «судья»; её текст лежит в самом дереве."""
    s = stand(tmp, name)
    train = "harness/config/release-train.yaml"
    mq.commit_files(s.proj, {
        JUDGE: judge, "scripts/gates.sh": s.read("scripts/gates.sh") + f'проверка "судья" bash {JUDGE}\n',
        train: s.read(train) + listed, **(files or {})}, "судья дерева")
    return s


def checked_branch(s: mq.Stand, branch: str, **env: str) -> tuple:
    """(код, [(класс, где)], вывод) предпроверки ветки."""
    code, data, out = s.queue(branch, "--только-предпроверка", "--json", **env)
    return code, [(f.get("класс"), f.get("где")) for f in data.get("предпроверка") or []], out


def branch_verdict(s: mq.Stand, name: str, files: dict, **env: str) -> tuple:
    branch, wt = s.tree(name)
    mq.commit_files(wt, files, "правка ветки")
    return checked_branch(s, branch, **env)


def case_tree_list_cut(tmp: Path) -> None:
    # Поломка: список берётся из ветки — она снимает с себя проверку.
    print("п19) ветка вычистила предпроверка_дерева — судится по списку master")
    s = judge_stand(tmp, "p19", "[ ! -f scripts/bad.py ]\n")
    cut = s.read("harness/config/release-train.yaml").replace("[судья]", "[]")
    code, found, _ = branch_verdict(s, "p19", {"harness/config/release-train.yaml": cut, "scripts/bad.py": "x = 1\n"})
    mq.check("п19: отказ с именем проверки", (3, [("проверка дерева", "судья")]), (code, found))


def case_judge_crashed(tmp: Path) -> None:
    # Поломка: «упал» не отличается от «красно»: обе стороны вычлись — чисто; либо красна только при коде 1.
    print("п20) судья упал на обеих сторонах — находка, а не «чисто»")
    for name, judge in (("p20a", "python3 -c 'raise ValueError(1)'\n"), ("p20b", "kill -9 $$\n")):
        code, found, _ = branch_verdict(judge_stand(tmp, name, judge), name, CODE)
        mq.check(f"п20: названа неисполненная проверка ({judge.split()[0]})", (3, [(UNRUN, "судья")]), (code, found))


def case_master_fixed(tmp: Path) -> None:
    # Поломка: судится вершина ветки — починенное в master отказывает отставшей ветке.
    print("п21) master починил, ветка отстала — чисто")
    s = judge_stand(tmp, "p21", "! grep -q плохо a.txt\n", files={"a.txt": "плохо\n"})
    branch, wt = s.tree("p21")
    mq.commit_files(wt, CODE, "правка ветки")
    mq.commit_files(s.proj, {"a.txt": "хорошо\n"}, "master починил")
    code, found, _ = checked_branch(s, branch)
    mq.check("п21: код 0, отказов нет", (0, []), (code, found))


def case_registry_markers(tmp: Path) -> None:
    # Поломка: проверка читает реестр с маркерами конфликта, который снимет очередь; пропуск текстов молчит.
    print("п22) конфликт в снимаемом реестре и правка кода — маркеров проверка не видит")
    s = judge_stand(tmp, "p22", "! grep -q '^<<<<<<<' " + TABLE + "\n")
    branch, wt = s.tree("p22")
    mq.commit_files(wt, {**CODE, TABLE: TABLE_TEXT + "  scripts/test_b.py: {}\n"}, "ветка дописала реестр")
    mq.commit_files(s.proj, {TABLE: TABLE_TEXT + "  scripts/test_m.py: {}\n"}, "master дописал реестр")
    code, found, out = checked_branch(s, branch)
    mq.check("п22: код 0, отказов нет", (0, []), (code, found))
    mq.check("п22: несверенные тексты названы", True, f"не судила · тексты мутаций {TABLE}" in out)


def alive(pid: int) -> bool:
    stat = Path(f"/proc/{pid}/stat")
    return stat.exists() and stat.read_text(encoding="utf-8").rpartition(")")[2].split()[0] != "Z"


def case_judge_hangs(tmp: Path) -> None:
    # Поломка: предела нет — подача ждёт судью вечно; снят один bash, а потомок живёт.
    print("п23) судья висит — снят по пределу и назван")
    s = judge_stand(tmp, "p23", 'sleep 300 & echo $! > "$LOG_DIR/sleep.pid"\nwait\n')
    with s.conf.open("a", encoding="utf-8") as fh:
        fh.write('MERGE_QUEUE_PRESUBMIT_JUDGE_S="10"\n')
    code, found, out = branch_verdict(s, "p23", CODE)
    mq.check("п23: названа неуложившаяся проверка", (3, True), (code, (UNRUN, "судья") in found))
    mq.check("п23: причина — предел", True, "не уложилась в 10 с" in out)
    sleeper = int((s.logs / "sleep.pid").read_text(encoding="utf-8"))
    left = alive(sleeper)
    mq.check("п23: потомок судьи снят", False, left)
    if left:
        os.kill(sleeper, signal.SIGKILL)


def case_texts_unrun(tmp: Path) -> None:
    # Поломка: код прибора не читается, пустой вывод — «чисто»; новый lib прибора не выгружен.
    print("п24) прибор сверки текстов не дошёл до итога — находка")
    s = stand(tmp, "p24")
    device = s.read("scripts/mutation-probe.sh")
    lagging = {"scripts/tool.py": "x = 3\n"}
    loads = device.replace("\nkonf_zagruzit\n", "\n. scripts/lib/fresh.sh || exit 7\nkonf_zagruzit\n", 1)
    mq.check("п24: якорь стенда на месте", True, loads != device)
    code, found, _ = branch_verdict(s, "p24a", {**lagging, "scripts/mutation-probe.sh": loads,
                                                "scripts/lib/fresh.sh": "fresh=1\n"})
    mq.check("п24: с новым lib отставший текст судится", (3, ["мутации стоят"]), (code, [kind for kind, _ in found]))
    for name, text in (("p24b", "exit 0\n"), ("p24c", "exit 7\n")):
        code, found, _ = branch_verdict(s, name, {**lagging, "scripts/mutation-probe.sh": text})
        mq.check(f"п24: прибор без итога ({text.strip()}) — находка", (3, [(UNRUN, "тексты мутаций")]), (code, found))
    code, found, _ = branch_verdict(s, "p24d", lagging, HARNESS_MUTPROBE_DEPTH="1")
    mq.check("п24: отказ вложенного прибора — находка", (3, [(UNRUN, "тексты мутаций")]), (code, found))


def case_list_broken(tmp: Path) -> None:
    # Поломка: ключ не список — проверок ноль, «чисто».
    print("п25) предпроверка_дерева не список — отказ")
    s = judge_stand(tmp, "p25", "exit 0\n", "предпроверка_дерева: судья\n")
    code, found, _ = branch_verdict(s, "p25", CODE)
    mq.check("п25: находка", (3, [(UNRUN, "проверки дерева")]), (code, found))


def case_check_renamed(tmp: Path) -> None:
    # Поломка: переименование проверки не подать без двери --без-предпроверки.
    print("п26) проверка переименована и в gates.sh, и в списке — строка, а не отказ")
    s = judge_stand(tmp, "p26", "exit 0\n")
    files = {rel: s.read(rel).replace("судья", "судья-2")
             for rel in ("scripts/gates.sh", "harness/config/release-train.yaml")}
    code, found, out = branch_verdict(s, "p26", files)
    mq.check("п26: код 0, отказов нет", (0, []), (code, found))
    mq.check("п26: снятая проверка названа", True, "не судила · судья: ветка сняла" in out)


GIT_SHIM = """#!/usr/bin/env bash
# Перед первым чтением файла пакета в нём появляется коммит соседа.
case " $* " in *" {pkg} cat-file "*) if mkdir "{once}" 2>/dev/null; then
  echo 'шаг=2' > "{pkg}/{installer}"; "{git}" -C "{pkg}" commit -qam сосед >/dev/null 2>&1; fi ;; esac
exec "{git}" "$@"
"""


def case_package_moves(tmp: Path) -> None:
    # Поломка: HEAD пакета читается заново — коммит соседа посреди сверки отказывает здоровой ветке.
    print("п27) коммит в пакет посреди сверки — здоровая ветка проходит")
    s = stand(tmp, "p27")
    mq.commit_files(s.pkg, {INSTALLER: "шаг=1\n"}, "установщик в пакете")
    shim = tmp / "p27-bin"
    shim.mkdir()
    (shim / "git").write_text(GIT_SHIM.format(git=shutil.which("git"), pkg=s.pkg, once=tmp / "p27-once",
                                              installer=INSTALLER), encoding="utf-8")
    (shim / "git").chmod(0o755)
    branch, wt = s.tree("p27")
    mq.commit_files(wt, {TABLE: package_table()}, "ветка добавила запись")
    before = s.sha("HEAD", s.pkg)
    code, found, _ = checked_branch(s, branch, PATH=f"{shim}:{os.environ['PATH']}")
    mq.check("п27: код 0, отказов нет", (0, []), (code, found))
    mq.check("п27: коммит соседа был", True, before != s.sha("HEAD", s.pkg))


def case_judge_data(tmp: Path) -> None:
    # Поломка: ветка убрала запись из данных судьи — проверки не звались, очередь краснеет через час.
    print("п28) правка данных судьи судится, как правка кода")
    data = "harness/config/judge-data.yaml"
    s = judge_stand(tmp, "p28", f"grep -q запись {data}\n", files={data: "- запись\n"})
    code, found, _ = branch_verdict(s, "p28", {data: "[]\n"})
    mq.check("п28: отказ с именем проверки", (3, [("проверка дерева", "судья")]), (code, found))


def case_table_broken(tmp: Path) -> None:
    # Поломка: сломанный YAML таблицы читается пустым — тексты молча не сверены.
    print("п29) таблица мутаций сломана веткой — находка")
    s = stand(tmp, "p29")
    code, found, _ = branch_verdict(s, "p29a", {TABLE: "пробы: [\n"})
    mq.check("п29: находка", (3, [(UNRUN, "тексты мутаций")]), (code, found))
    mq.commit_files(s.proj, {TABLE: "пробы: [\n"}, "master сломал таблицу")
    code, found, out = branch_verdict(s, "p29b", {"scripts/tool.py": "x = 3\n"})
    mq.check("п29: сломана и на master — строка, а не отказ", (0, [], True),
             (code, found, "таблица не разобрана и на master" in out))


def case_built_deleted(tmp: Path) -> None:
    # Поломка: «pathspec did not match», код 6 — вместо названного конфликта.
    print("п30) собранный документ удалён веткой, master его пересобрал — назван конфликт")
    s = judge_stand(tmp, "p30", "exit 0\n", files={
        "docs/built.md": "раз\n", "harness/config/mechanisms.yaml":
        "механизмы:\n- файл: scripts/build-it.py\n  собирает: docs/built.md\n"})
    branch, wt = s.tree("p30")
    mq.git(wt, "rm", "-q", "docs/built.md")
    mq.commit_files(wt, CODE, "ветка сняла документ")
    mq.commit_files(s.proj, {"docs/built.md": "два\n"}, "master пересобрал")
    code, found, _ = checked_branch(s, branch)
    mq.check("п30: код 1, документ назван", (1, [("конфликт с master", "docs/built.md")]), (code, found))


def case_traces(tmp: Path) -> None:
    # Поломка: след узнаётся в пачке через час; судятся только .sh/.py; судья упал — «чисто».
    print("п31) след установки в файле для пакета — отказ")
    s = stand(tmp, "p31")
    trace = "заметка\nсм. hr.auto\n"
    refused = (3, ["следы установки"])
    code, found, out = branch_verdict(s, "p31a", {"harness/skills/note.md": trace})
    mq.check("п31: отказ «следы установки»", refused, (code, [kind for kind, _ in found]))
    mq.check("п31: названы файл, строка и карточка", True, "harness/skills/note.md:2: карточка=hr.auto" in out)
    code, found, _ = branch_verdict(s, "p31b", {"docs/note.md": trace})
    mq.check("п31: в пакет не едет — не след", (0, []), (code, found))
    branch, wt = s.tree("p31c")
    mq.commit_files(wt, {TABLE: TABLE_TEXT + "  scripts/test_b.py: {}  # hr.auto\n"}, "след в реестре")
    mq.commit_files(s.proj, {TABLE: TABLE_TEXT + "  scripts/test_m.py: {}\n"}, "master дописал реестр")
    code, found, _ = checked_branch(s, branch)
    mq.check("п31: след в реестре с конфликтом виден", refused, (code, [kind for kind, _ in found]))
    s.write(s.proj, "dev-map.yaml", "tracks: [\n")
    code, found, _ = branch_verdict(s, "p31d", {"harness/skills/note.md": "чисто\n"})
    mq.check("п31: карта проекта не читается, судить нечем — находка", (3, [(UNRUN, "следы установки")]), (code, found))


def case_map_judge_crashed(tmp: Path) -> None:
    # Поломка: судья карты снят на обеих сторонах — «красна и на master», чисто.
    print("п32) судья карты упал на обеих сторонах — находка")
    s = stand(tmp, "p32")
    mq.commit_files(s.proj, {"dev-map.yaml": devmap() + "# УПАЛ\n"}, "карта роняет судью")
    code, found, _ = branch_verdict(s, "p32", {"dev-map.yaml": devmap(card("hr.b", "wip")) + "# УПАЛ\n"})
    mq.check("п32: находка", (3, [(UNRUN, "судья карты")]), (code, found))


JOURNAL = ".tasks/hr.a/журнал.md"


def case_untracked_in_main(tmp: Path) -> None:
    # Поломка: слияние срывается кодом 4 после ворот — git не пишет поверх неотслеживаемого файла (24.12).
    print("п33) новый файл ветки лежит неотслеживаемым в основном дереве — отказ с перечнем")
    s = stand(tmp, "p33")
    mq.commit_files(s.proj, {".gitignore": s.read(".gitignore") + "*.cache\n"}, "исключения")
    lying = {"docs/та же.md": "текст\n", "docs/другая.md": "черновик\n", "docs/x.cache": "кэш\n"}
    for rel, text in lying.items():
        s.write(s.proj, rel, text)
    s.write(s.proj, "docs/чужая.md", "не из ветки\n")
    s.write(s.proj, JOURNAL, "- запись main\n")
    branch, wt = s.tree("p33")
    for rel, text in {**lying, "docs/другая.md": "итог\n", "docs/новая.md": "итог\n",
                      JOURNAL: "- запись ветки\n"}.items():
        s.write(wt, rel, text)
    mq.git(wt, "add", "-f", "docs", JOURNAL)
    mq.git(wt, "commit", "-qm", "бумаги ветки")
    code, data, _ = s.queue(branch, "--json")
    found = {f.get("где"): f.get("что_делать", "") for f in data.get("предпроверка") or []}
    mq.check("п33: код 3, названы оба файла и только они", (3, ["docs/другая.md", "docs/та же.md"]),
             (code, sorted(found)))
    mq.check("п33: пометка «одинаковы / разные»", (True, True),
             ("одинаковы" in found.get("docs/та же.md", ""), "разные" in found.get("docs/другая.md", "")))
    mq.check("п33: файлы основного дерева не тронуты", lying, {rel: s.read(rel) for rel in lying})
    mq.check("п33: заявки нет, ворота не шли", ([], False), (queued(s), gates_ran(s)))


PERIODS_DATA = "data/periods.conf"
INPUTS_JUDGE = f'echo x >> "$LOG_DIR/inputs.log"\n! grep -q плохо {PERIODS_DATA}\n'
INPUTS_LISTED = (f"предпроверка_по_входам: [судья]\nвходы_проб:\n  {JUDGE}: [{PERIODS_DATA}]\n"
                 f"новые_файлы_судят: [{JUDGE}]\n")


def case_inputs_checks(tmp: Path) -> None:
    # Поломка: сверку реестра предпроверка не зовёт — срок в конфиге при старом паспорте и проба без
    # хозяина отказывали в воротах очереди через 7–25 минут (25.12); либо зовёт её на любую правку.
    print("п34) сверка из предпроверка_по_входам — по своим входам, иначе не зовётся")
    s = judge_stand(tmp, "p34", INPUTS_JUDGE, INPUTS_LISTED, files={PERIODS_DATA: "срок=10\n"})
    trace = s.logs / "inputs.log"
    mq.check("п34: вход задет, не код — отказ с именем", (3, [("проверка дерева", "судья")]),
             branch_verdict(s, "p34a", {PERIODS_DATA: "срок=плохо\n"})[:2])
    trace.unlink(missing_ok=True)
    mq.check("п34: посторонний файл — чисто", (0, []), branch_verdict(s, "p34b", {"a.txt": "ветка\n"})[:2])
    mq.check("п34: посторонний файл — сверка не звалась", False, trace.exists())
    mq.check("п34: новый файл ветки — сверка звалась", (0, [], True),
             (*branch_verdict(s, "p34c", {"docs/новый.md": "текст\n"})[:2], trace.exists()))
    gates = s.read("scripts/gates.sh").replace('"судья"', '"судья-2"')
    mq.check("п34: имени сверки нет в gates.sh — отказ с именем", (3, [("проверка дерева", "судья")]),
             branch_verdict(s, "p34d", {"scripts/gates.sh": gates})[:2])


GEN = """import pathlib, sys
root = pathlib.Path(__file__).resolve().parent.parent
items = (root / "data/items.txt").read_text(encoding="utf-8").splitlines()
text = f"всего {len(items)}\\n" + "".join(f"- {item}\\n" for item in items)
doc = root / "docs/doc.md"
if sys.argv[1:] == ["--проверить"]:
    sys.exit(0 if doc.is_file() and doc.read_text(encoding="utf-8") == text else 1)
doc.write_text(text, encoding="utf-8")
"""


def built_doc(items: list) -> str:
    return f"всего {len(items)}\n" + "".join(f"- {item}\n" for item in items)


def case_inputs_rebuilt(tmp: Path) -> None:
    # Поломка: сверка по входам судит собранный документ дерева слияния, который отстал от данных обеих
    # сторон, — «устройство» краснело бы на каждом сдвиге master (замер 25.12), а очередь его пересобирает.
    print("п35) собранный документ из предпроверка_пересобрать строится заново перед сверкой по входам")
    listed = (f"предпроверка_по_входам: [судья]\nпредпроверка_пересобрать: [docs/doc.md]\n"
              f"входы_проб:\n  {JUDGE}: [data/items.txt]\n")
    files = {"scripts/gen.py": GEN, "data/items.txt": "б\nв\n", "docs/doc.md": built_doc(["б", "в"]),
             "harness/config/mechanisms.yaml": "механизмы:\n- {файл: scripts/gen.py, собирает: docs/doc.md}\n"}
    s = judge_stand(tmp, "p35", "python3 scripts/gen.py --проверить\n", listed, files=files)
    branch, wt = s.tree("p35")
    mq.commit_files(wt, {"data/items.txt": "б\nв\nг\n", "docs/doc.md": built_doc(["б", "в", "г"])}, "правка ветки")
    mq.commit_files(s.proj, {"data/items.txt": "а\nб\nв\n", "docs/doc.md": built_doc(["а", "б", "в"])}, "master ушёл")
    mq.check("п35: документ отстал в дереве слияния — пересобран, чисто", (0, []), checked_branch(s, branch)[:2])


READER = "scripts/probe_reader.py"
# Судит все файлы разом: приметы обеих сторон вместе — красная, как создатель каталога без записи в реестре.
READER_TEXT = ("import pathlib, sys\n"
               "text = ''.join(p.read_text() for p in sorted(pathlib.Path('scripts').glob('mark_*.py')))\n"
               "both = 'левая' in text and 'правая' in text\n"
               "print('приметы вместе' if both else 'чисто')\nsys.exit(both)\n")


def quick_stand(tmp: Path, name: str, seconds: dict, **keys: str) -> mq.Stand:
    """Стенд с проверками-читателями «читатель» и «читатель-второй» и журналом их секунд."""
    s = stand(tmp, name)
    anchor = 'проверка "проба-вторая" python3 scripts/probe_other.py\n'
    gates = s.read("scripts/gates.sh")
    # Вывод красной — после её строки, как у боевого _gates_print_block; заглушка печатает его раньше.
    plain, solo = '    "$@" || {', '"$solo"; red=1; }'
    assert [gates.count(text) for text in (anchor, plain, solo)] == [1, 1, 1]
    gates = gates.replace(plain, '    said=$("$@" 2>&1) || {').replace(solo, '"$solo"; sed "s/^/       /" <<< "$said"; red=1; }')
    second = READER.replace("reader", "second")
    train = s.read("harness/config/release-train.yaml") + "входы_проб:\n" + "".join(
        f"  {rel}: ['scripts/mark_*.py']\n" for rel in (READER, second))
    files = {READER: READER_TEXT, second: "print('второй')\n", "harness/config/release-train.yaml": train,
             "scripts/gates.sh": gates.replace(anchor, anchor + f'проверка "читатель" python3 {READER}\n'
                                               f'проверка "читатель-второй" python3 {second}\n')}
    mq.commit_files(s.proj, files, "читатели")
    mq.commit_files(s.pkg, {"harness/" + rel: text for rel, text in files.items() if rel.startswith("scripts/")},
                    "читатели в пакете")
    mq.set_conf(s, **keys)
    (s.logs / "runner").mkdir()
    (s.logs / "runner" / "gates-timing.jsonl").write_text("".join(
        json.dumps({"event": "gate.check", "data": {"name": check, "secs": secs, "rc": 0}}, ensure_ascii=False) + "\n"
        for check, secs in seconds.items()), encoding="utf-8")
    return s


def quick_verdict(s: mq.Stand, name: str, text: str = "x = 'левая'\n") -> tuple[int, list, str, list]:
    """(код, отказы, вывод, какие проверки шли)."""
    branch, wt = s.tree(name)
    s.change(wt, "scripts/mark_branch.py", text, "правка ветки")
    if "master" not in mq.git(s.proj, "log", "--format=%s"):
        mq.commit_files(s.proj, {"scripts/mark_master.py": "y = 'правая'\n"}, "master ушёл")
    code, data, out = s.queue(branch, "--только-предпроверка", "--json")
    found = [(f.get("класс"), f.get("где")) for f in data.get("предпроверка") or []]
    return code, found, out, [line for line in s.gates_sh_log() if line.startswith("проверка=")]


def case_quick_red(tmp: Path) -> None:
    # Поломка: секундная проверка-читатель красна только в очереди — круг ворот и деление пачки.
    print("п38) быстрая проверка красна на дереве слияния — отказ до заявки")
    s = quick_stand(tmp, "p38", {"читатель": 1, "читатель-второй": 1})
    code, found, out, _ = quick_verdict(s, "p38a")
    mq.check("п38: код 3, названа проверка", (3, [("быстрая проверка", "читатель")]), (code, found))
    mq.check("п38: вывод проверки показан", True, "приметы вместе" in out)
    mq.check("п38: зелёная быстрая — чисто", (0, []), quick_verdict(s, "p38b", "x = 'иная'\n")[:2])
    mq.commit_files(s.proj, {"scripts/mark_other.py": "z = 'левая'\n"}, "master красен")
    code, found, out, _ = quick_verdict(s, "p38c")
    mq.check("п38: красна и на master — не отказ, названа", (0, [], True),
             (code, found, "читатель: красна и на master" in out))


def case_quick_limits(tmp: Path) -> None:
    # Поломка: гонится долгая проверка; пропуск молчит.
    print("п39) замер решает, что гнать; негнанное названо")
    second = "проверка=читатель-второй"
    for name, seconds, keys, ran, said in (
            ("p39a", {"читатель": 40, "читатель-второй": 1}, {}, [second], ""),
            ("p39b", {"читатель-второй": 1}, {}, [second], "нет замера: читатель"),
            ("p39c", {"читатель": 4, "читатель-второй": 3}, {"MERGE_QUEUE_PRESUBMIT_QUICK_TOTAL_S": "5"}, [second],
             "не вошли в 5 с: читатель"),
            ("p39d", {"читатель": 4, "читатель-второй": 3}, {"MERGE_QUEUE_PRESUBMIT_QUICK_S": "3.5"}, [second], ""),
            ("p39e", {"читатель": 1, "читатель-второй": 1}, {"MERGE_QUEUE_PRESUBMIT_QUICK_S": "0"}, [], "")):
        code, found, out, seen = quick_verdict(quick_stand(tmp, name, seconds, **keys), name)
        mq.check(f"п39: {name} — шли только быстрые, отказа нет", (0, [], ran), (code, found, seen))
        mq.check(f"п39: {name} — сказано «{said}»", True, said in out)


def case_quick_cheap_rules(tmp: Path) -> None:
    # Поломка: быстрые ищутся полным выбором — минуты на занятой машине, которые очередь платит ещё раз.
    print("п40) полный выбор остаётся очереди")
    s = quick_stand(tmp, "p40", {"читатель": 1, "читатель-второй": 1, "читатель-дальний": 1})
    far = "scripts/probe_far.py"
    declared = 'проверка "читатель-второй"'
    files = {far: "print(open('scripts/mark_branch.py').read())\n", "scripts/gates.sh": s.read("scripts/gates.sh").replace(
        declared, f'проверка "читатель-дальний" python3 {far}\n{declared}')}
    mq.commit_files(s.proj, files, "дальний читатель")
    mq.commit_files(s.pkg, {"harness/" + rel: text for rel, text in files.items()}, "дальний в пакете")
    branch, wt = s.tree("p40")
    s.change(wt, "scripts/mark_branch.py", "x = 'левая'\n", "правка ветки")
    picked = subprocess.run([sys.executable, str(mq.QUEUE.parent / "select-checks.py"), "--корень", str(wt), "--имена",
                             "--диапазон", "master..HEAD"], capture_output=True, text=True).stdout.strip()
    mq.check("п40: стенд — полный выбор дальнего берёт", True, "читатель-дальний" in picked.split("|"))
    code, _, _ = s.queue(branch, "--только-предпроверка", "--json")
    seen = [line for line in s.gates_sh_log() if line.startswith("проверка=")]
    mq.check("п40: шли только взятые дешёвыми правилами", (0, ["проверка=читатель", "проверка=читатель-второй"]),
             (code, sorted(seen)))


PASSPORTS = "harness/config/mechanisms.yaml"


def passports(*names: str) -> str:
    return "механизмы:\n" + "".join(f"- {{файл: scripts/{name}.py, вид: гейт, когда: в воротах}}\n" for name in names)


def case_who_calls(tmp: Path) -> None:
    # Поломка: проба с паспортом, но без вызова в воротах, жгла круги пачки; либо чужая красная держит ветку.
    print("п41) «кто зовёт» судит паспорта ветки до заявки")
    s = stand(tmp, "p41")
    judge = "scripts/check-who-calls.py"
    mq.commit_files(s.proj, {**{rel: (SOURCE.parent / rel).read_text(encoding="utf-8") for rel in with_imports(SOURCE.parent, [judge])},
                             "scripts/old_dead.py": "x = 1\n", "scripts/moved.py": "x = 1\n",
                             PASSPORTS: passports("old_dead", "moved"),
                             "scripts/calls_moved.sh": "python3 scripts/moved.py\n"}, "судья вызовов")
    dead = {"scripts/fresh.py": "x = 1\n", PASSPORTS: passports("old_dead", "moved", "fresh")}
    code, found, out = branch_verdict(s, "p41a", dead)
    mq.check("п41: паспорт без вызова — отказ", (3, [("кто зовёт", "scripts/fresh.py")]), (code, found))
    mq.check("п41: красная строка судьи показана", True, "✗ scripts/fresh.py — в реестре" in out)
    called = {**dead, "scripts/calls_fresh.sh": "python3 scripts/fresh.py\n"}
    mq.check("п41: вызов есть — чисто", (0, []), branch_verdict(s, "p41b", called)[:2])
    code, found, out = branch_verdict(s, "p41c", {"scripts/old_dead.py": "x = 2\n"})
    mq.check("п41: мёртв и на master — не отказ, назван", (0, [], True),
             (code, found, "не судила · кто зовёт, красно и на master: ✗ scripts/old_dead.py" in out))
    branch, wt = s.tree("p41d")
    mq.commit_files(wt, called, "ветка дописала реестр")
    # master снял вызов вместе с паспортом: в реестре вершины ветки паспорт ещё есть, но он не её.
    mq.git(s.proj, "rm", "-q", "scripts/calls_moved.sh")
    mq.commit_files(s.proj, {PASSPORTS: passports("old_dead", "other"), "scripts/other.py": "x = 1\n",
                             "scripts/calls_other.sh": "python3 scripts/other.py\n"}, "master сменил реестр")
    mq.check("п41: конфликт реестра — судится только паспорт ветки", (0, []), checked_branch(s, branch)[:2])


def case_who_calls_blame(tmp: Path) -> None:
    # Поломка: беда master или сбой самого судьи выдаётся за вину ветки.
    print("п42) «кто зовёт» не винит ветку в чужом")
    judge = "scripts/check-who-calls.py"
    sources = {rel: (SOURCE.parent / rel).read_text(encoding="utf-8") for rel in with_imports(SOURCE.parent, [judge])}
    s = stand(tmp, "p42")
    mq.commit_files(s.proj, {**sources, "scripts/old_dead.py": "x = 1\n", "scripts/moved.py": "x = 1\n",
                             "scripts/calls_moved.sh": "python3 scripts/moved.py\n",
                             PASSPORTS: passports("old_dead", "moved")}, "судья вызовов")
    reworded = passports("old_dead", "moved").replace("в воротах", "на воротах", 1)
    code, found, out = branch_verdict(s, "p42a", {PASSPORTS: reworded})
    mq.check("п42: правлен паспорт мёртвого и на master — не отказ, назван", (0, [], True),
             (code, found, "красно и на master: ✗ scripts/old_dead.py" in out))
    branch, wt = s.tree("p42b")
    mq.commit_files(wt, {"scripts/moved.py": "x = 2\n", "scripts/fresh.py": "x = 1\n",
                         "scripts/calls_fresh.sh": "python3 scripts/fresh.py\n",
                         PASSPORTS: passports("old_dead", "moved", "fresh")}, "ветка правит файл и реестр")
    mq.git(s.proj, "rm", "-q", "scripts/calls_moved.sh")
    mq.commit_files(s.proj, {PASSPORTS: passports("old_dead")}, "master снял паспорт с вызовом")
    mq.check("п42: паспорт снят на master, файл правлен веткой — не отказ", (0, []), checked_branch(s, branch)[:2])
    mq.commit_files(s.proj, {judge: "raise SystemExit(5)\n"}, "судья master сломан")
    code, found, out = branch_verdict(s, "p42c", {judge: sources[judge], "scripts/fresh.py": "x = 1\n",
                                                  PASSPORTS: passports("old_dead", "fresh")})
    mq.check("п42: судья на master упал — отказ сбоем проверки, а не виной ветки",
             (3, [("проверка не исполнилась", "кто зовёт на master")], True),
             (code, found, "scripts/fresh.py" in out))


def case_judge_files(tmp: Path) -> None:
    # Поломка: файл, подключённый веткой к хуку мимо списка суда, находил только поезд, под конец хода.
    print("п43) «файлы суда ветки» судятся до заявки")
    root, check, train = SOURCE.parent, "файлы суда ветки", "harness/config/release-train.yaml"
    listed = yaml.safe_load((root / train).read_text(encoding="utf-8"))["предпроверка_дерева"]
    line = next(row for row in (root / "scripts/gates.sh").read_text(encoding="utf-8").splitlines()
                if row.startswith(f'проверка "{check}" '))
    s = stand(tmp, "p43")
    hook = STUB_GATE + '# "$SCRIPT_DIR/check-secrets.sh" "$SCRIPT_DIR/lib/config.py"\n'
    court = s.read(train) + f"предпроверка_дерева: {json.dumps([n for n in listed if n == check], ensure_ascii=False)}\n" + \
        "файлы_суда:\n  - scripts/pre-commit-gate.sh\n  - scripts/check-secrets.sh\n  - scripts/lib/config.py\n"
    judge = "scripts/test_judge_files.py"
    mq.commit_files(s.proj, {
        judge: (root / judge).read_text(encoding="utf-8"), "scripts/check-secrets.sh": "exit 0\n",
        "scripts/pre-commit-gate.sh": hook, train: court,
        "scripts/gates.sh": s.read("scripts/gates.sh") + line + "\n"}, "судья списка суда")
    joined = {"scripts/pre-commit-gate.sh": hook + '# "$SCRIPT_DIR/lib/fresh.py"\n', "scripts/lib/fresh.py": "x = 1\n"}
    code, found, out = branch_verdict(s, "p43a", joined)
    mq.check("п43: файл хука мимо списка — отказ, файл назван", (3, [("проверка дерева", check)], True),
             (code, found, "scripts/lib/fresh.py" in out))
    mq.check("п43: внесён в список — чисто", (0, []),
             branch_verdict(s, "p43b", {**joined, train: court + "  - scripts/lib/fresh.py\n"})[:2])


DEBT_MARKS = "docs/code-debt.yaml"
DEBT_FILES = with_imports(SOURCE.parent, (
    "scripts/check-code-debt.py", "scripts/build-code-debt.py", "scripts/check-file-names.py"))


def long_function(name: str, lines: int) -> str:
    return f"def {name}():\n" + "    x = 1\n" * (lines - 1)


def case_code_debt(tmp: Path) -> None:
    # Поломка: долг кода судил только pre-commit очереди, и красная ветка возвращала всю пачку.
    print("п44) долг кода судится до заявки")
    s = stand(tmp, "p44")
    first, second = "scripts/long_a.py", "scripts/long_b.py"
    mq.commit_files(s.proj, {
        **{rel: (SOURCE.parent / rel).read_text(encoding="utf-8") for rel in DEBT_FILES},
        first: long_function("a", 300), second: long_function("b", 300),
        DEBT_MARKS: f"{first}::a: 300\n{second}::b: 300\n",
        PASSPORTS: f"механизмы:\n- {{файл: scripts/build-code-debt.py, собирает: {DEBT_MARKS}}}\n"}, "судья долга")
    refused = (3, [("долг кода", "ветка поверх master")])
    code, found, out = branch_verdict(s, "p44a", {"scripts/fresh.py": long_function("fresh", 200)})
    mq.check("п44: новая длинная функция — отказ, функция названа", (*refused, True),
             (code, found, "scripts/fresh.py: функция fresh" in out))
    mq.check("п44: короткая — чисто", (0, []),
             branch_verdict(s, "p44b", {"scripts/fresh.py": long_function("fresh", 20)})[:2])
    raised = {first: long_function("a", 320), DEBT_MARKS: f"{first}::a: 320\n{second}::b: 300\n"}
    code, found, out = branch_verdict(s, "p44c", raised)
    mq.check("п44: отметка поднята рукой — отказ", (*refused, True), (code, found, "поднята до 320" in out))
    mq.check("п44: отметка отстала — чисто", (0, []),
             branch_verdict(s, "p44d", {first: long_function("a", 170)})[:2])
    branch, wt = s.tree("p44e")
    mq.commit_files(wt, {first: long_function("a", 170), DEBT_MARKS: f"{first}::a: 170\n{second}::b: 300\n"}, "короче")
    moved = "scripts/long_c.py"
    mq.git(s.proj, "mv", second, moved)
    mq.commit_files(s.proj, {DEBT_MARKS: f"{first}::a: 300\n{moved}::b: 300\n"}, "master перенёс функцию")
    mq.check("п44: стенд — отметки в конфликте", True, DEBT_MARKS in subprocess.run(
        ["git", "merge-tree", "--write-tree", "--name-only", "master", branch], cwd=s.proj,
        capture_output=True, text=True).stdout)
    mq.check("п44: конфликт отметок — чисто", (0, []), checked_branch(s, branch)[:2])


# Судья стенда: у карточки с двумя коммитами в истории HEAD обязана быть бумага; без списка судит все.
HISTORY_JUDGE = """import os, pathlib, re, subprocess, sys
assert sys.argv[1] == "--по-истории", sys.argv
log = subprocess.run(["git", "log", "--format=%B"], capture_output=True, text=True, check=True).stdout
ids = re.findall("^Dev-Map: (.*)$", log, re.M)
only = sys.argv[sys.argv.index("--карточки") + 1:] if "--карточки" in sys.argv else sorted(set(ids))
debts = [i for i in only if ids.count(i) > 1 and not pathlib.Path(".tasks", i, "review.md").exists()]
for i in debts:
    print(f"{i}: нет шага «ревью кода»")
span = subprocess.run(["git", "log", "--merges", "--format=%s", os.environ["HARNESS_GATE_RANGE"]],
                      capture_output=True, text=True, check=True).stdout
print(f"слияния диапазона: {span}" if span else "")
sys.exit(bool(debts or span))
"""


def case_card_history(tmp: Path) -> None:
    # Поломка: каждый коммит карточки мал, а их сумму без бумаг видел только поезд.
    print("п45) карточка ветки судится по всей истории до заявки")
    s = stand(tmp, "p45")
    mq.commit_files(s.proj, {"scripts/check-pipeline.py": HISTORY_JUDGE}, "судья истории")
    for number in (1, 2):
        mq.commit_files(s.proj, {"scripts/other.py": f"x = {number}\n"}, "чужое\n\nDev-Map: hr.auto2")
    mq.commit_files(s.proj, {"scripts/part.py": "x = 1\n"}, "первая часть\n\nDev-Map: hr.a")

    def verdict(name: str, files: dict) -> tuple:
        branch, wt = s.tree(name)
        mq.commit_files(wt, files, "вторая часть\n\nDev-Map: hr.a")
        return checked_branch(s, branch)

    code, found, out = verdict("p45a", {"scripts/part.py": "x = 2\n"})
    mq.check("п45: сумма без бумаги — отказ, бумага названа", (3, [("пайплайн-история", "hr.a")], True, False),
             (code, found, "hr.a: нет шага «ревью кода»" in out, "hr.auto2" in out))
    mq.check("п45: бумага приехала в ветке — чисто", (0, []),
             verdict("p45b", {"scripts/part.py": "x = 2\n", ".tasks/hr.a/review.md": "ревью\n"})[:2])


def case_conflict_marks(tmp: Path) -> None:
    # Поломка: ветка с закоммиченными метками встаёт в очередь и отказана через час на пересборке документа;
    # судится только вершина — метки промежуточного коммита роняют rebase; отказ за упоминание меток в тексте.
    print("п47) метки конфликта в коммитах ветки")
    s = stand(tmp, "p47")
    marks = "<<<<<<< HEAD\nа\n=======\nб\n>>>>>>> ветка\n"
    mq.commit_files(s.proj, {"docs/старое.md": marks}, "метки уже на master")
    branch, wt = s.tree("p47")
    bad = mq.commit_files(wt, {"docs/стр.html": marks}, "ветка: метки")
    mq.commit_files(wt, {"docs/стр.html": "аб\n"}, "ветка: метки сняты")
    code, found, _ = checked_branch(s, branch)
    mq.check("п47: код 3, названы коммит и файл", (3, True), (code, f"{bad[:10]} docs/стр.html" in str(found)))
    clean, wt = s.tree("p47b")
    mq.commit_files(wt, {"docs/старое.md": "аб\n", "docs/речь.md": "ищи «<<<<<<< HEAD» в тексте\n"}, "ветка: чистая")
    code, found, _ = checked_branch(s, clean)
    mq.check("п47: снятые чужие и упоминание в строке — чисто", (0, []), (code, found))


CASES = (case_conflict_marks, case_conflict, case_removable_conflict, case_bad_map, case_map_red_on_master, case_pipeline,
         case_pipeline_auto, case_pipeline_missing, case_pipeline_ok, case_pipeline_size,
         case_mutation_lost, case_mutation_twice, case_mutation_red_on_master, case_clean, case_door, case_dry, case_last_refusal,
         case_package_twin_lost, case_package_twin_red_on_master, case_package_only,
         case_tree_red, case_tree_red_on_master, case_tree_no_code, case_tree_unknown,
         case_tree_list_cut, case_judge_crashed, case_master_fixed, case_registry_markers, case_judge_hangs,
         case_texts_unrun, case_list_broken, case_check_renamed, case_package_moves, case_judge_data,
         case_table_broken, case_built_deleted, case_traces, case_map_judge_crashed,
         case_untracked_in_main, case_inputs_checks, case_inputs_rebuilt,
         case_listed_reds, case_quick_red, case_quick_limits, case_quick_cheap_rules, case_who_calls,
         case_who_calls_blame, case_judge_files, case_code_debt,
         case_card_history)


def run_case(case, tmp: Path) -> None:
    try:
        case(tmp)
    except Exception as exc:  # noqa: BLE001 — падение случая = провал, не падение пробы
        mq.check(f"{case.__name__}: без исключения", None, f"{type(exc).__name__}: {exc}")


def main() -> int:
    only = sys.argv[2] if sys.argv[1:2] == ["--случай"] and len(sys.argv) == 3 else ""
    cases = [case for case in CASES if only in case.__name__]
    if not cases:
        print(f"--случай {only}: ни одного случая — провал")
        return 1
    if not shutil.which("git"):
        print("нет git — проба не судит")
        return 1
    # Под прибором мутаций глубина 1 доходит до сверки текстов стенда, и та отказывает как вложенный
    # прибор: п6/п7 зеленели бы молча, а чистая копия краснела. Подача в жизни идёт с глубины 0.
    os.environ.pop("HARNESS_MUTPROBE_DEPTH", None)
    with tempfile.TemporaryDirectory(prefix="mq-presubmit-") as raw:
        # У каждого случая свой стенд, а время уходит на git и python стенда — случаи идут рядом.
        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
            list(pool.map(lambda case: run_case(case, Path(raw)), cases))
    print(f"SELFTEST: {'зелёный' if not mq.failed else 'КРАСНЫЙ'} ({mq.checked} проверок, "
          f"{len(cases)} случаев, неудач {mq.failed})")
    return 1 if mq.failed else 0


if __name__ == "__main__":
    sys.exit(main())
