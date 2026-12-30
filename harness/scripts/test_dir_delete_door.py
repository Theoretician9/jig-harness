#!/usr/bin/env python3
"""test_dir_delete_door.py — одна дверь удаления: каталог одной кнопкой, корни те же, что у сторожа.

Находки копий (С12, часть C):
  • delete-door-deadlock (sample-29) — сторож и дверь судили по РАЗНЫМ корням: сторож брал
    door_subjects.protected_roots (PROTECTED_PATHS, SECRETS_DIR и BACKUP_DIR из файлов
    install.conf и harness.conf), дверь — SECRETS_DIR с окружением поверх файла и умолчанием
    места, BACKUP_DIR только из install.conf. Файл под корнем сторожа дверь не брала, а файл
    вне корней сторожа дверь брала;
  • protected-delete-dir-door, backup-dir-tree-delete (sample-11) — дверь и ask-consent
    брали только файл: недоделанный каталог копий на 31 ГБ было не удалить ничем.

Случаи:
  1 — корни двери = корни сторожа (тот же набор строк), каталог из окружения — не корень;
  2 — файл под PROTECTED_PATHS и под BACKUP_DIR из harness.conf дверь удаляет по «Да»;
      файл под SECRETS_DIR из окружения — отказ (не корень сторожа);
  3 — каталог в секретах одной кнопкой: удалён, дерево-слепок снято в копиях;
      каталог в корне копий одной кнопкой: удалён;
  4 — без кнопки, «Да» на файл внутри, «Да» на соседа по префиксу — каталог цел;
      сам корень и каталог глубже корня копий — отказ даже с «Да»; каталог, внутри
      которого лежит другой корень, — отказ;
  5 — ask-consent просит кнопку на каталог под каждым корнем; на корень и не-корень — нет;
  8 — на каждый предмет, по которому сторож ждёт кнопку, ask-consent её просит; где дверь закрыта
      нарочно, отказ называет причину, а не «кнопка не нужна»;
  6 — суд имени у сторожа и двери один: временный /tmp/…/data удаляется без кнопки, данные вне
      корней — по кнопке, а ссылка, `..`, cd, переменная и чужая машина защиту не снимают.

Стенд — свой временный каталог; боевые секреты, копии и журналы не читаются и не трогаются.
Судье стенд приходит носителем (раннер подменяет owner_word.носитель в процессе двери).

    python3 scripts/test_dir_delete_door.py
Код возврата: 0 — «падений 0», 1 — красная.
"""
from __future__ import annotations

import atexit
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import test_protected_delete_word as base  # noqa: E402

DELETE = base.DELETE
GUARD = DELETE.parent / "hooks" / "guard_bash.py"
ASK = DELETE.parent / "ask-consent.py"

cases = base.cases
check = cases.check

# Корни сторожа и двери в одном процессе стенда: конфиги — из HARNESS_INSTALL_CONF/HARNESS_CONF.
ROOTS_RUNNER = r"""
import importlib.util, json, sys
def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod
guard = load("guard_bash_proba", sys.argv[1])
door = load("protected_delete_proba", sys.argv[2])
try:
    door_roots = sorted(str(r) for r, _kind in door.корни_установки())
except Exception as e:
    door_roots = f"{type(e).__name__}: {e}"
print(json.dumps({"guard": sorted(guard._защищённые_корни()), "door": door_roots}, ensure_ascii=False))
"""

# ask-consent.отказ_цели под носителем стенда: пусто — кнопку на цель просить можно.
ASK_RUNNER = base.CARRIER_RUNNER.split("sys.argv = spec")[0] + r"""
import importlib.util
spec_ask = importlib.util.spec_from_file_location("ask_consent_proba", spec["ask"])
ask = importlib.util.module_from_spec(spec_ask)
spec_ask.loader.exec_module(ask)
print(json.dumps([ask.отказ_цели(t) for t in spec["targets"]], ensure_ascii=False))
"""


# Вердикты сторожа одним процессом: запуск на каждую команду стоил бы минуты.
JUDGE_RUNNER = ROOTS_RUNNER.split("guard = load")[0] + r"""
import contextlib, io, os
guard = load("guard_bash_proba", sys.argv[1])
codes = []
for cmd in json.loads(sys.argv[2]):
    guard.ПРОВЕРЯЕМАЯ = ""
    with contextlib.redirect_stderr(io.StringIO()):
        codes.append(guard.check(cmd))
print(json.dumps(codes))
"""


# Предметы кнопки берутся у самого сторожа: записывается всё, о чём он спросил судью согласия.
SUBJECTS_RUNNER = ROOTS_RUNNER.split("guard = load")[0] + r"""
import contextlib, io
guard = load("guard_bash_proba", sys.argv[1])
asked = []
guard.слово_вл.судить_кнопкой = lambda kind, subject: (asked.append(subject), (False, "проба"))[1]
found = []
for cmd in json.loads(sys.argv[2]):
    asked.clear()
    guard.ПРОВЕРЯЕМАЯ = ""
    with contextlib.redirect_stderr(io.StringIO()):
        code = guard.check(cmd)
    found.append([code, sorted(set(asked))])
print(json.dumps({"names": sorted(guard.door_subjects.PROTECTED_NAMES), "roots": guard._защищённые_корни(), "found": found}))
"""

class Stand(base.Door):
    """Стенд с тремя корнями из РАЗНЫХ источников и каталогом-приманкой в окружении."""

    def __init__(self, yard: Path, name: str, protected: Path | None = None,
                 secrets: Path | None = None) -> None:
        super().__init__(yard, name)
        d = self.dir
        self.protected = protected or d / "chuzhoj-proekt"
        self.decoy = d / "env-secrets"
        if secrets is not None:
            self.secrets = secrets
        for p in (self.protected, self.decoy, self.secrets):
            p.mkdir(parents=True, exist_ok=True)
        # BACKUP_DIR — только в harness.conf, SECRETS_DIR — в install.conf, окружение — приманка.
        (d / "install.conf").write_text(
            f'LOG_DIR="{self.log}"\nSECRETS_DIR="{self.secrets}"\nTG_CHAT_ID="{base.ВЛАДЕЛЕЦ}"\n',
            encoding="utf-8")
        (d / "harness.conf").write_text(
            f"CONFIRM_MAX_AGE_MIN={base.WINDOW_MIN}\nCONSENT_BUTTON_TTL_MIN={base.TTL_MIN}\n"
            f'BACKUP_DIR="{self.backups}"\nPROTECTED_PATHS="{self.protected}"\n', encoding="utf-8")
        self.env["SECRETS_DIR"] = str(self.decoy)
        self.env.pop("BACKUP_DIR", None)
        self.carrier["паспорт"] = base.config.из_файла(str(d / "install.conf"))
        self.carrier["ручки"] = base.config.из_файла(str(d / "harness.conf"))

    def put(self, path: Path, text: str = "x", age_days: float = 0) -> Path:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        if age_days:
            when = time.time() - age_days * 86400
            os.utime(path, (when, when))
        return path

    def tree(self, top: Path, age_days: float = 0) -> Path:
        """Дерево из двух файлов; age_days старит всё дерево — порог возраста копий его не держит."""
        self.put(top / "a.key", "ключ a")
        self.put(top / "sub" / "b.env", "B=1")
        if age_days:
            when = time.time() - age_days * 86400
            for path in (top / "sub" / "b.env", top / "a.key", top / "sub", top):
                os.utime(path, (when, when))
        return top

    def roots(self) -> dict:
        done = subprocess.run(["python3", "-c", ROOTS_RUNNER, str(GUARD), str(DELETE)],
                              capture_output=True, text=True, env=self.env, timeout=60)
        try:
            return json.loads(done.stdout.strip().splitlines()[-1])
        except (IndexError, json.JSONDecodeError):
            return {"guard": None, "door": (done.stdout + done.stderr)[-300:]}

    def judge(self, commands: list[str]) -> list:
        done = subprocess.run(["python3", "-c", JUDGE_RUNNER, str(GUARD), json.dumps(commands)],
                              capture_output=True, text=True, env=self.env, timeout=300, cwd=self.dir)
        try:
            return json.loads(done.stdout.strip().splitlines()[-1])
        except (IndexError, json.JSONDecodeError):
            return [f"раннер упал: {(done.stdout + done.stderr)[-200:]}"] * len(commands)

    def subjects(self, commands: list[str]) -> dict:
        """{names, roots, found: [код сторожа, предметы кнопки]} — всё из самого сторожа."""
        done = subprocess.run(["python3", "-c", SUBJECTS_RUNNER, str(GUARD), json.dumps(commands)],
                              capture_output=True, text=True, env=self.env, timeout=300, cwd=self.dir)
        try:
            return json.loads(done.stdout.strip().splitlines()[-1])
        except (IndexError, json.JSONDecodeError):
            return {"names": [], "roots": [], "found": [], "error": (done.stdout + done.stderr)[-300:]}

    def ask_refusals(self, targets: list[Path]) -> list[str]:
        spec = dict(self.carrier, ask=str(ASK), targets=[str(t) for t in targets])
        done = subprocess.run(["python3", "-c", ASK_RUNNER, json.dumps(spec, ensure_ascii=False)],
                              capture_output=True, text=True, env=self.env, timeout=60)
        try:
            return json.loads(done.stdout.strip().splitlines()[-1])
        except (IndexError, json.JSONDecodeError):
            return [f"раннер упал: {(done.stdout + done.stderr)[-200:]}"] * len(targets)


def probe_roots(yard: Path) -> None:
    print("— 1. корни двери = корни сторожа")
    s = Stand(yard, "roots")
    got = s.roots()
    want = sorted(os.path.realpath(p) for p in (s.secrets, s.backups, s.protected))
    check("1) сторож судит три корня из файлов конфигов (контроль стенда)", want, got.get("guard"))
    check("1) дверь знает ТЕ ЖЕ корни, что сторож", got.get("guard"), got.get("door"))


def probe_files_by_roots(yard: Path) -> None:
    print("— 2. файл под корнем сторожа дверь берёт, вне корней — нет")
    s = Stand(yard, "files")
    target = s.put(s.protected / "sample-29.key", "ключ")
    s.yes(target)
    check("2) файл под PROTECTED_PATHS по «Да» — удалён", base.OPENED, s.delete(target))
    target = s.put(s.backups / "staraya.dump", "дамп", age_days=40)
    s.yes(target)
    check("2) старый файл под BACKUP_DIR из harness.conf по «Да» — удалён", base.OPENED, s.delete(target))
    target = s.put(s.decoy / "env.key", "ключ")
    s.yes(target)
    code, alive, _out = s.run(target)
    check("2) БОЛЬНОЙ СЛУЧАЙ: SECRETS_DIR из окружения — не корень сторожа: отказ, файл цел",
          (2, True), (code, alive))


def probe_dirs(yard: Path) -> None:
    print("— 3. каталог одной кнопкой")
    s = Stand(yard, "dir-secrets")
    top = s.tree(s.secrets / "staryj-produkt")
    s.yes(top)
    check("3) каталог в секретах по одному «Да» — удалён", base.OPENED, s.delete(top))
    shots = sorted((s.backups / "секреты-удалённые").glob("staryj-produkt.*"))
    got = [sorted(str(p.relative_to(shot)) for p in shot.rglob("*") if p.is_file()) for shot in shots]
    check("3) перед удалением снят слепок дерева в копиях", [["a.key", "sub/b.env"]], got)
    texts = [(shot / "sub" / "b.env").read_text(encoding="utf-8") for shot in shots]
    check("3) слепок дерева с тем же содержимым", ["B=1"], texts)
    s = Stand(yard, "dir-backups")
    top = s.tree(s.backups / "2026-12-01_0400-nedodelannyj")
    s.yes(top)
    check("3) свежий каталог в корне копий по одному «Да» — удалён", base.OPENED, s.delete(top))
    s = Stand(yard, "dir-protected")
    top = s.tree(s.protected / "build")
    s.yes(top)
    check("3) каталог под PROTECTED_PATHS по одному «Да» — удалён", base.OPENED, s.delete(top))


def probe_dir_refusals(yard: Path) -> None:
    print("— 4. каталог без своей кнопки и за пределами двери — цел")
    s = Stand(yard, "dir-closed")
    # Каталоги старые: отказ обязан дать кнопка, а не порог возраста копий.
    top = s.tree(s.backups / "den", age_days=40)
    check("4) каталог без кнопки — отказ, цел", base.CLOSED, s.delete(top))
    s.yes(top / "a.key")
    check("4) «Да» на файл внутри каталог не открывает", base.CLOSED, s.delete(top))
    sibling = s.tree(s.backups / "den2", age_days=40)
    s.yes(top)
    check("4) «Да» на den не открывает соседа den2", base.CLOSED, s.delete(sibling))
    for root, name in ((s.secrets, "секретов"), (s.backups, "копий"), (s.protected, "PROTECTED_PATHS")):
        s.put(root / "zhivoj.txt")
        s.yes(root)
        code, alive, _out = s.run(root)
        check(f"4) сам корень {name} — отказ даже с «Да», цел", (2, True), (code, alive))
    deep = s.tree(s.backups / "den3" / "vnutri")
    s.yes(deep)
    code, alive, _out = s.run(deep)
    check("4) каталог глубже корня копий — отказ даже с «Да», цел", (2, True), (code, alive))
    outer = yard / "nesting-protected"
    s = Stand(yard, "dir-nested", protected=outer, secrets=outer / "inner" / "secrets")
    s.put(s.secrets / "k.key")
    s.yes(outer / "inner")
    code, alive, _out = s.run(outer / "inner")
    check("4) каталог, внутри которого другой корень (секреты), — отказ, цел", (2, True), (code, alive))


def probe_ask_consent(yard: Path) -> None:
    print("— 5. ask-consent просит кнопку на каталог — тем же судьёй, что дверь")
    s = Stand(yard, "ask")
    dirs = [s.tree(s.secrets / "d1"), s.tree(s.backups / "d2"), s.tree(s.protected / "d3")]
    check("5) кнопку на каталог под каждым корнем просить можно", ["", "", ""], s.ask_refusals(dirs))
    refused = s.ask_refusals([s.secrets, s.put(s.decoy / "e.key")])
    check("5) на корень и на путь вне корней сторожа — нельзя", [True, True], [bool(r) for r in refused])


def probe_named_paths(yard: Path) -> None:
    print("— 6. суд имени один: временное свободно, данные под кнопкой")
    s = Stand(yard, "names")
    # Вне временных корней: соседний проект со своими данными.
    outside = Path(tempfile.mkdtemp(prefix="proba-dannye-", dir="/dev/shm")).resolve()
    atexit.register(shutil.rmtree, outside, True)
    live, plain = s.tree(outside / "sosed" / "data"), s.tree(outside / "sosed" / "obychnoe")
    copy, box = s.tree(s.dir / "kopiya" / "data"), s.dir / "ssylki"
    box.mkdir()
    (box / "data").symlink_to(plain)          # имя данных у ссылки, за ней чужой каталог
    (box / "sosed").symlink_to(live.parent)   # ссылка в середине пути
    (box / "backups").symlink_to(s.backups)   # ссылка на корень защиты
    s.tree(s.secrets / "data")
    up = "/".join([".."] * len(copy.parts))
    swap = f"mv {copy.parent} {copy.parent}2; ln -s {live.parent} {copy.parent}"
    temp_backups, temp_secrets = s.dir / "vrem" / "backups", s.dir / "vrem" / "secrets"
    s.tree(temp_backups / "data")
    s.tree(temp_secrets)
    kept = {
        "данные соседнего проекта": f"rm -rf {live}",
        "они же через find": f"find {live} -delete",
        "корень копий": f"rm -rf {s.backups}",
        "внутри корня секретов": f"rm -rf {s.secrets}/data",
        "каталог, в котором лежит корень": f"rm -rf {s.dir}",
        "ссылка с именем данных на чужой каталог": f"rm -rf {box}/data/",
        "данные за ссылкой в середине пути": f"rm -rf {box}/sosed/data",
        "ссылка на корень защиты": f"rm -rf {box}/backups/",
        "`..` из временного наружу": f"rm -rf {copy}/{up}{live}",
        "относительный путь после cd": f"cd {live.parent} && rm -rf data",
        "относительный после cd во временное": f"cd {copy.parent} && rm -rf data",
        "переменная в пути": f"D={copy.parent}; rm -rf $D/data",
        "маска": f"rm -rf {copy.parent}/*/data",
        "пути ещё нет": f"rm -rf {copy.parent}/net/data",
        "ссылка появится в той же команде": f"rm -rf {copy}; ln -s {live} {copy}; rm -rf {copy}/",
        "чужая машина": f"ssh srv 'rm -rf {copy}'",
        "вложенная оболочка": f"bash -c 'rm -rf {copy}'",
        "find по ссылкам": f"find -L {copy} -delete",
        "список целей со входа": f"cat {copy}/a.key | xargs rm -rf",
        "временное и данные одной командой": f"rm -rf {copy} {live}",
        "вторая команда после удаления": f"rm -rf {copy} && ls {copy.parent}",
        "команда перед удалением": f"sleep 5; rm -rf {copy}",
        "перевод строки и вторая команда": f"rm -rf {copy}\nls",
        "подмена в присваивании": f'A="$({swap})"; rm -rf {copy}',
        "подмена в теле heredoc": f"rm -rf {copy} <<EOF\n$({swap})\nEOF",
        "подмена в имени файла вывода": f'echo x > "$({swap})"; rm -rf {copy}',
        "подмена в here-string": f'echo x <<< "$({swap})"; rm -rf {copy}',
        "подмена через flock -c": f"flock /tmp/l -c '{swap}'; rm -rf {copy}",
        "подмена в доводе обёртки": f'timeout "$({swap})" true; rm -rf {copy}',
        "подмена в процессной подстановке": f"rm -rf {copy} <({swap})",
        "подмена через find -exec": f"find {copy} -exec ln -s {live} {copy}/x + -delete",
        "sudo --chroot": f"sudo --chroot=/mnt rm -rf {copy}",
        "чужой rm через PATH": f"PATH={s.dir} rm -rf {copy}",
        "временный backups": f"rm -rf {temp_backups}",
        "временный secrets": f"rm -rf {temp_secrets}",
        "data внутри временного backups": f"rm -rf {temp_backups}/data",
    }
    # /proc/self у судящего процесса и у rm — разные каталоги: стенд сторожа стоит в s.dir, где data временный.
    s.tree(s.dir / "data")
    kept |= {"путь через /proc/self/cwd": "rm -rf /proc/self/cwd/data", "он же через find": "find /proc/self/cwd/data -delete",
             "он же через /proc/thread-self": "rm -rf /proc/thread-self/cwd/data",
             "он же через `..`": "rm -rf /tmp/../proc/self/cwd/data"}
    for (name, _cmd), code in zip(kept.items(), s.judge(list(kept.values()))):
        check(f"6) {name} — отказ", 2, code)
    free = {
        "временный …/data": f"rm -rf {copy}",
        "файл в нём": f"rm -f {copy}/a.key",
        "он же через find": f"find {copy} -type f -delete",
        "`..` внутри временного": f"rm -rf {copy.parent}/../kopiya/data",
    }
    for (name, _cmd), code in zip(free.items(), s.judge(list(free.values()))):
        check(f"6) {name} — свободно", 0, code)
    check("6) кнопку просят на данные вне корней, на временное и на ссылку — нет", [False, True, True],
          [bool(r) for r in s.ask_refusals([live, copy, box / "data"])])
    s.yes(plain)
    code, _alive, _out = s.run(box / "data")
    check("6) ссылку с именем данных дверь не берёт и по «Да» на то, что за ней", (2, True), (code, plain.is_dir()))
    check("6) ссылку со слэшем или точкой на конце — тоже", [True, True],
          [bool(r) for r in s.ask_refusals([f"{box}/data/", f"{box}/data/."])])
    check("6) данные вне корней без кнопки дверь не удаляет", base.CLOSED, s.delete(live))
    s.yes(live)
    check("6) по «Да» — удаляет", base.OPENED, s.delete(live))


def probe_named_guards(yard: Path) -> None:
    print("— 7. предохранители суда имени: слепок секрета, корень внутри, рабочие места, точка монтирования")
    outside = Path(tempfile.mkdtemp(prefix="proba-dannye-", dir="/dev/shm")).resolve()
    atexit.register(shutil.rmtree, outside, True)
    s = Stand(yard, "guards", protected=outside / "sosed" / "data" / "koren")
    token = s.put(outside / "drugoj" / "secrets" / "tok", "ключ")
    s.yes(token)
    check("7) секрет вне SECRETS_DIR по «Да» — удалён", base.OPENED, s.delete(token))
    shots = sorted((s.backups / "секреты-удалённые").glob("tok.*"))
    check("7) слепок этого секрета снят", ["ключ"], [p.read_text(encoding="utf-8") for p in shots])
    nested = s.tree(outside / "tretij" / "data" / "secrets").parent
    s.yes(nested)
    code, alive, _out = s.run(nested)
    check("7) каталог данных с secrets внутри без слепка не уходит", (2, True), (code, alive))
    s.yes(s.protected.parent)
    code, alive, _out = s.run(s.protected.parent)
    check("7) данные, внутри которых корень защиты, — отказ даже с «Да»", (2, True), (code, alive))
    # Рабочее место знает только паспорт машины: в конфиге из окружения его нет.
    home = s.tree(outside / "chetvertyj" / "data")
    s.carrier["паспорт"] = {**s.carrier["паспорт"], "PROJECT_DIR": f"{home}/proekt"}
    s.yes(home)
    code, alive, _out = s.run(home)
    check("7) данные, внутри которых проект по паспорту машины, — отказ даже с «Да»", (2, True), (code, alive))
    # Проект лежит внутри временного data: корнем защиты он не назван, но это рабочее место.
    work = s.tree(s.dir / "rabota" / "data")
    with (s.dir / "install.conf").open("a", encoding="utf-8") as fh:
        fh.write(f'PROJECT_DIR="{work}/proekt"\n')
    check("7) временный data, в котором проект, — отказ", [2], s.judge([f"rm -rf {work}"]))
    s = Stand(yard, "above")
    copy = s.tree(s.dir / "kopiya" / "data")
    check("7) контроль: тот же data без корня над ним — свободно", [0], s.judge([f"rm -rf {copy}"]))
    with (s.dir / "harness.conf").open("a", encoding="utf-8") as fh:
        fh.write(f'PROTECTED_PATHS="{yard.parent}"\n')
    check("7) корень защиты над рабочим местом отброшен, но бережётся", [2], s.judge([f"rm -rf {copy}"]))
    spec = importlib.util.spec_from_file_location("door_subjects_proba", DELETE.parent / "lib" / "door_subjects.py")
    subjects = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(subjects)
    for name, mounts, want in (("нет", ["/", "/tmp"], True), ("на самом пути", [str(copy)], False),
                               ("внутри него", [f"{copy}/sub"], False), ("над ним", [str(copy.parent)], False),
                               ("не читаются", None, False)):
        subjects._mount_points = lambda mounts=mounts: mounts
        check(f"7) точки монтирования: {name}", want, subjects.is_disposable(str(copy), []))


def probe_guard_and_door_agree(yard: Path) -> None:
    print("— 8. сторож ждёт кнопку — ask-consent её просит")
    outside = Path(tempfile.mkdtemp(prefix="proba-dannye-", dir="/dev/shm")).resolve()
    atexit.register(shutil.rmtree, outside, True)
    s = Stand(yard, "agree")
    base_file, absent = s.put(outside / "zakaz" / "uchet.db"), outside / "net-takogo-kornya"
    with (s.dir / "harness.conf").open("a", encoding="utf-8") as fh:
        fh.write(f'PROTECTED_PATHS="{s.protected} {base_file} {absent}"\n')
    s.carrier["ручки"] = base.config.из_файла(str(s.dir / "harness.conf"))
    # Имена и корни называет сторож: новое имя данных или новый корень попадут сюда сами.
    known = s.subjects([])
    root_dirs = [Path(r) for r in known["roots"] if os.path.isdir(r)]
    check("8) сторож назвал имена данных и корни стенда", (True, 3, True, True),
          (bool(known["names"]), len(root_dirs), str(base_file) in known["roots"], str(absent) in known["roots"]))
    tops = [s.tree(outside / f"sosed-{name}" / name / "staroe") for name in known["names"]]
    tops += [top.parent for top in tops] + [s.tree(r / "staroe") for r in root_dirs]
    targets = [*tops, *(t / "staroe" / "a.key" for t in tops if (t / "staroe").is_dir()), base_file]
    commands = [form.format(t) for t in targets for form in ("rm -rf {}", "HARNESS_DATA_DELETE_WHY='проба' rm -rf {}")]
    got = s.subjects(commands)["found"]
    check("8) сторож отменяет каждую цель, с причиной и без", [2] * len(commands), [code for code, _ in got])
    asked = [subject for _code, subjects in got[1::2] for subject in subjects]
    check("8) сторож спросил кнопку ровно на эти цели", [str(t) for t in targets], asked)
    refusals = s.ask_refusals(asked)
    check("8) на каждую цель кнопку просить можно", {}, {a: r for a, r in zip(asked, refusals) if r})
    s.yes(base_file)
    check("8) файл, названный в PROTECTED_PATHS, по «Да» — удалён", base.OPENED, s.delete(base_file))
    # Закрыто нарочно: корень-каталог целиком, предок корня, корень, которого нет.
    shut = [*root_dirs, s.dir, base_file.parent, absent]
    check("8) закрытое нарочно сторож отменяет", [2] * len(shut), s.judge([f"rm -rf {t}" for t in shut]))
    refusals = s.ask_refusals(shut)
    check("8) и дверь там отказывает, не говоря «кнопка не нужна»", [True] * len(shut),
          [bool(r) and "не нужна" not in r for r in refusals])

    s = Stand(yard, "no-backups")
    token = s.put(s.secrets / "tok", "ключ")
    s.yes(token)
    os.rmdir(s.backups)
    code, alive, _out = s.run(token)
    check("8) корня копий нет на диске — секрет цел, слепок не ложится мимо", (2, True, False),
          (code, alive, s.backups.exists()))


def main() -> int:
    yard = Path(tempfile.mkdtemp(prefix="proba-dir-delete-door-")).resolve()
    atexit.register(shutil.rmtree, yard, True)
    print(f"дверь: {DELETE}")
    for probe in (probe_roots, probe_files_by_roots, probe_dirs, probe_dir_refusals, probe_ask_consent,
                  probe_named_paths, probe_named_guards, probe_guard_and_door_agree):
        probe(yard)
    if cases.paths == 0:
        print("ПРОБА КРАСНАЯ: ни одного пути не прогнано")
        return 1
    if cases.ok:
        print(f"падений 0 из {cases.paths} путей")
        return 0
    print(f"ПРОБА КРАСНАЯ: падений {cases.failures} из {cases.paths} путей")
    return 1


if __name__ == "__main__":
    sys.exit(main())
