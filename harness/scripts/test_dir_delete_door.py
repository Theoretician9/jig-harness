#!/usr/bin/env python3
"""test_dir_delete_door.py — одна дверь удаления: каталог одной кнопкой, корни те же, что у сторожа.

Находки копий (С12, часть C):
  • delete-door-deadlock (sample-28) — сторож и дверь судили по РАЗНЫМ корням: сторож брал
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
  5 — ask-consent просит кнопку на каталог под каждым корнем; на корень и не-корень — нет.

Стенд — свой временный каталог; боевые секреты, копии и журналы не читаются и не трогаются.
Судье стенд приходит носителем (раннер подменяет owner_word.носитель в процессе двери).

    python3 scripts/test_dir_delete_door.py
Код возврата: 0 — «падений 0», 1 — красная.
"""
from __future__ import annotations

import atexit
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
    target = s.put(s.protected / "sample-28.key", "ключ")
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


def main() -> int:
    yard = Path(tempfile.mkdtemp(prefix="proba-dir-delete-door-")).resolve()
    atexit.register(shutil.rmtree, yard, True)
    print(f"дверь: {DELETE}")
    for probe in (probe_roots, probe_files_by_roots, probe_dirs, probe_dir_refusals, probe_ask_consent):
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
