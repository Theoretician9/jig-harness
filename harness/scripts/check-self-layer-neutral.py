#!/usr/bin/env python3
"""Гейт: слой 1 личности (harness/self/**) не держит значений паспорта установки.

Откуда взят (чистая установка несёт личность, Р2, 13.11.2026). Публичная
сборка обезличивает слой 1: путь проекта становится ${PROJECT_DIR}, домашний
каталог — /home/${AGENT_USER}. Эталон личности печатается из сборки, а пакет
держал литералы (roles/lead.md, roles/worker.md). Эталон и пакет расходились
на каждой машине («разошёлся» без правки), а чужая установка получила бы в
системный промпт путь ЭТОЙ машины.

Что судится: файлы слоя 1 под <корень>/harness/self/. Слой 2 (файлы, которые
политика запуска помечает «слой: 2», — instance.yaml) законно называет свою
установку и не судится. Список файлов берётся разбором дерева; пустой список —
«судить нечем», а не «чисто».

Образцы — значения паспорта (install.conf): PROJECT_DIR, /home/<AGENT_USER>,
PROJECT_NAME (целым словом). Пустой паспорт — «судить нечем».

Строка, дословно стоящая в том же файле опубликованного пакета, — не след: сборка
обезличила её до установки. Имя копии бывает обычным словом («harness»), и без этого
каждый путь `harness/…` в тексте выглядел значением PROJECT_NAME. Пакет без метки
сборки (дерево хозяина) не сверяется: в нём литералы и заводятся.

    check-self-layer-neutral.py [--repo <корень>] [--паспорт <install.conf>] [--пакет <каталог>]
    check-self-layer-neutral.py --selftest
Код возврата: 0 — чисто, 1 — найдено значение паспорта, 2 — судить нечем.
"""
from __future__ import annotations

import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

import yaml

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE / "lib"))
import config  # noqa: E402
from roots import project_root  # noqa: E402

SELF_DIR = Path("harness") / "self"
POLICY = Path("harness") / "config" / "launch-policy.yaml"
BUILD_LABEL = ".публичная-сборка"  # её кладёт build-public.py


def argument(name: str, default: str | None = None) -> str | None:
    if name in sys.argv:
        at = sys.argv.index(name) + 1
        if at < len(sys.argv):
            return sys.argv[at]
    return default


def patterns(passport: dict) -> list:
    """[(регулярка, имя ключа)]. Пустые значения пропускаются: пустой образец совпал бы со всем."""
    found = []
    project_dir = (passport.get("PROJECT_DIR") or "").strip().rstrip("/")
    if project_dir:
        found.append((re.compile(re.escape(project_dir)), "PROJECT_DIR"))
    user = (passport.get("AGENT_USER") or "").strip()
    if user:
        found.append((re.compile(re.escape(f"/home/{user}") + r"(?![\w.-])"), "AGENT_USER"))
    name = (passport.get("PROJECT_NAME") or "").strip()
    if name:
        # Целым словом: имя проекта внутри чужого слова — не след установки.
        found.append((re.compile(rf"(?<![\w-]){re.escape(name)}(?![\w-])"), "PROJECT_NAME"))
    return found


def layer2_files(repo: Path) -> set:
    """Относительные к harness/self пути файлов слоя 2 — по политике запуска."""
    try:
        policy = yaml.safe_load((repo / POLICY).read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError):
        return set()
    prefix = f"{SELF_DIR.as_posix()}/"
    return {spec["из"].removeprefix(prefix) for spec in (policy.get("наборы") or {}).values()
            if isinstance(spec, dict) and spec.get("слой") == 2 and str(spec.get("из", "")).startswith(prefix)}


def judged_files(repo: Path) -> list:
    base = repo / SELF_DIR
    skip = layer2_files(repo)
    return sorted(p for p in base.rglob("*")
                  if p.is_file() and p.relative_to(base).as_posix() not in skip)


def published_lines(package: Path, relative: Path) -> set:
    """Строки файла в опубликованном пакете; не сборка или файла нет — пусто, судится всё."""
    source = package / relative
    if not (package / BUILD_LABEL).is_file() or not source.is_file():
        return set()
    return set(source.read_text(encoding="utf-8", errors="ignore").splitlines())


def findings(files: list, repo: Path, found_patterns: list, package: Path) -> list:
    out = []
    for path in files:
        text = path.read_text(encoding="utf-8", errors="ignore")
        published = published_lines(package, path.relative_to(repo))
        for number, line in enumerate(text.splitlines(), 1):
            if line in published:
                continue
            for regex, key in found_patterns:
                if regex.search(line):
                    out.append(f"{path.relative_to(repo)}:{number}: значение {key} — нужно ${{{key}}}")
                    break
    return out


def judge(repo: Path, passport: dict, package: Path) -> tuple:
    """(код, строки вывода)."""
    found_patterns = patterns(passport)
    if not found_patterns:
        return 2, ["[слой-1] паспорт установки не прочитан — судить нечем, а не «чисто»"]
    files = judged_files(repo)
    if not files:
        return 2, [f"[слой-1] в {repo / SELF_DIR} нет файлов слоя 1 — судить нечем"]
    hits = findings(files, repo, found_patterns, package)
    lines = [f"[слой-1] судимых файлов {len(files)}, образцов {len(found_patterns)}"]
    if hits:
        return 1, lines + [f"  {h}" for h in hits] + [
            f"[слой-1] значения паспорта в слое 1: {len(hits)} — замени на ${{PROJECT_DIR}} / ${{AGENT_USER}} / ${{PROJECT_NAME}}"]
    return 0, lines + ["[слой-1] значений паспорта в слое 1 нет"]


def main() -> int:
    if "--selftest" in sys.argv:
        return selftest()
    repo = Path(argument("--repo") or project_root(config.корень_дерева(__file__)))
    passport = config.из_файла(argument("--паспорт") or config.путь_install_conf())
    code, lines = judge(repo, passport, Path(argument("--пакет") or config.katalog_paketa()))
    for line in lines:
        print(line, file=sys.stderr if code == 2 else sys.stdout)
    return code


def selftest() -> int:
    sys.path.insert(0, str(HERE / "lib"))
    from selftest_cases import Cases
    cases = Cases()
    passport = {"PROJECT_DIR": "/srv/стенд-проект", "AGENT_USER": "жилец", "PROJECT_NAME": "Стенд"}
    with tempfile.TemporaryDirectory(prefix="harness-run-self-neutral-") as tmp:
        repo, package = Path(tmp) / "копия", Path(tmp) / "пакет"
        roles = repo / SELF_DIR / "roles"
        roles.mkdir(parents=True)
        (repo / POLICY).parent.mkdir(parents=True)
        (repo / POLICY).write_text(
            "наборы:\n  копия: {из: harness/self/instance.yaml, слой: 2}\n"
            "  роль: {из: harness/self/roles/r.md, слой: 1}\n", encoding="utf-8")
        (repo / SELF_DIR / "instance.yaml").write_text("копия: Стенд\n", encoding="utf-8")
        role = roles / "r.md"

        role.write_text("Проект `${PROJECT_DIR}`; пакет `/home/${AGENT_USER}/starter`.\n", encoding="utf-8")
        code, _ = judge(repo, passport, package)
        cases.check("подстановки вместо значений — чисто (слой 2 с именем не судится)", 0, code)

        for text, key in (("Проект `/srv/стенд-проект/scripts`\n", "PROJECT_DIR"),
                          ("пакет `/home/жилец/starter`\n", "AGENT_USER"),
                          ("копия Стенд ведёт\n", "PROJECT_NAME")):
            role.write_text("строка\n" + text, encoding="utf-8")
            code, lines = judge(repo, passport, package)
            cases.check(f"литерал {key} — код 1 и файл:строка названы", (1, True),
                        (code, any(f"roles/r.md:2: значение {key}" in l for l in lines)))

        role.write_text("Стендовый, ПодСтенд и /home/жилец2 — не следы\n", encoding="utf-8")
        cases.check("имя внутри слова и чужой дом — не след", 0, judge(repo, passport, package)[0])

        # Копия сети 26.12.2026 звалась «harness»: восемь путей `harness/…` из пакета — «значение PROJECT_NAME».
        common = {**passport, "PROJECT_NAME": "harness"}
        shipped = package / SELF_DIR / "roles" / "r.md"
        shipped.parent.mkdir(parents=True)
        shipped.write_text("источник: harness/agents/r.md\n", encoding="utf-8")
        role.write_text("источник: harness/agents/r.md\n", encoding="utf-8")
        cases.check("пакет без метки сборки (хозяин) — его строки судятся", 1, judge(repo, common, package)[0])
        (package / BUILD_LABEL).write_text("стенд\n", encoding="utf-8")
        cases.check("имя копии — обычное слово, строка из опубликованного пакета — не след", 0,
                    judge(repo, common, package)[0])
        role.write_text("источник: harness/agents/r.md\nкопия harness ведёт\n", encoding="utf-8")
        code, lines = judge(repo, common, package)
        cases.check("то же имя в строке, которой в пакете нет, — след", (1, 1),
                    (code, sum("r.md:" in line for line in lines)))

        cases.check("пустой паспорт — судить нечем", 2, judge(repo, {}, package)[0])
        empty = repo / "пусто"
        (empty / SELF_DIR).mkdir(parents=True)
        cases.check("пустой harness/self — судить нечем", 2, judge(empty, passport, package)[0])

        conf = repo / "install.conf"
        conf.write_text('PROJECT_DIR="/srv/стенд-проект"\nAGENT_USER="жилец"\n', encoding="utf-8")
        role.write_text("Проект /srv/стенд-проект\n", encoding="utf-8")
        env = {k: v for k, v in os.environ.items() if k not in ("PROJECT_DIR", "AGENT_USER", "PROJECT_NAME")}
        done = subprocess.run([sys.executable, __file__, "--repo", str(repo), "--паспорт", str(conf),
                               "--пакет", str(package)],
                              env=env, capture_output=True, text=True, timeout=60)
        cases.check("запуск: паспорт разобран из файла, литерал — код 1", 1, done.returncode)
    print(f"итог check-self-layer-neutral --selftest: случаев {cases.paths}, неудач {cases.failures}")
    return 0 if cases.ok else 1


if __name__ == "__main__":
    sys.exit(main())
