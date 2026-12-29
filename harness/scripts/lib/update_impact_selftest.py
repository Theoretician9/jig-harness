# Часть scripts/update_impact.py: самопроверка на записанных строках.
# Исполняется в пространстве имён update_impact.py (exec), а не импортом: имена частей и точки
# входа общие, порядок частей — кортеж PARTS точки входа.

# ── самопроверка ────────────────────────────────────────────────────────────
SELFTEST_CHANGELOG = ("pkg (1.3.0-1) noble-security; urgency=medium\n\n  * SECURITY UPDATE: x\n  - CVE-2026-0001\n\n"
                      " -- A  Mon\n\npkg (1.2.0-1) noble-updates; urgency=low\n\n  * Added y\n\n -- A  Mon\n")


def selftest():
    rules = load_rules(rules_path())
    with tempfile.TemporaryDirectory() as tmp:
        ctx = sf.Ctx(run=sf.run_argv, now=sf.dt.datetime.now(sf.dt.timezone.utc), sources=Path(tmp),
                     state_dir=Path(tmp), work_dir=Path(tmp))
        entries = list(changelog_entries(SELFTEST_CHANGELOG))
        sample = [Entry("1.0.1", ""), Entry("1.0.2", ""), Entry("1.0.4", "")]
        checks = [
            ("changelog: две записи", [e.version for e in entries] == ["1.3.0-1", "1.2.0-1"]),
            ("changelog: карман", entries[0].pocket == "noble-security"),
            ("вырезка строгая", [e.version for e in cut("semver", sample, "1.0.1", "1.0.3", ctx)] == ["1.0.2"]),
            ("semver: старший → ломающее", entry_classes("semver", Entry("2.0.0", ""), "1.9.0", rules) == ["ломающее"]),
            ("semver: заплатка → исправление", entry_classes("semver", Entry("1.2.4", ""), "1.2.3", rules) == ["исправление"]),
            ("SRU: слово «Added» → новое", entry_classes("debian", entries[1], "1.0-1", rules) == ["новое"]),
            ("безопасность по карману и CVE", entry_classes("debian", entries[0], "1.0-1", rules) == ["безопасность", "исправление"]),
            ("cve из текста", rules.cve.findall(entries[0].text) == ["CVE-2026-0001"]),
            ("старший номер автора без эпохи", structural_class("debian", "2:28.2.3-1", "1:28.2.2-1") is None
             and structural_class("debian", "29.1.3-0ubuntu1", "28.2.2-0ubuntu1") == "ломающее"),
            ("пункт с подпунктом и продолжением — один",
             [i.text.count("\n") for i in split_items("  * a\n    - b\n      c\n  * d\n")] == [2, 0]),
            ("имя короче 5 знаков только в кавычках", name_regex("Stop").search("Stop the") is None
             and name_regex("Stop").search("`Stop` hook") is not None),
            ("условие среды", not covers("22.20.0", ">=24") and covers("22.20.0", ">=22.0.0 <25 || ^18")),
            ("distro_id по правилу lsb_release", distro_id({"ID": "ubuntu", "NAME": "Ubuntu"}) == "Ubuntu"
             and distro_id({"ID": "debian", "NAME": "Debian GNU/Linux"}) == "Debian"),
            ("Allowed-Origins: подстановка, // пропущен",
             parse_uu('Unattended-Upgrade::Allowed-Origins {\n "${distro_id}:${distro_codename}-security";\n'
                      '// "${distro_id}:${distro_codename}-updates";\n};\n',
                      {"ID": "ubuntu", "NAME": "Ubuntu", "VERSION_CODENAME": "noble"})
             == ({"Ubuntu:noble-security"}, [])),
        ]
        project = Path(tmp) / "проект"
        project.mkdir()
        (project / "a.py").write_text("import yaml\nfrom yaml import dump\nyaml.safe_load('')\nimport json\n", encoding="utf-8")
        for argv in (("init", "-q"), ("add", "a.py")):
            subprocess.run(["git", "-C", str(project), *argv], check=True)
        taken = module_names(project, {"вид": "модули", "модуль": "yaml"}, rules)
        stdlib = module_names(project, {"вид": "модули"}, rules)
        checks.append(("модуль с ключом: имена, которые берёт наш код", sorted(taken.patterns) == ["dump", "safe_load"]
                       and taken.files["safe_load"] == ["a.py:3"]))
        checks.append(("модуль без ключа: стандартные модули", sorted(stdlib.patterns) == ["json"]))
        (Path(tmp) / "github-releases-o-r-1.json").write_text("[]", encoding="utf-8")
        reader = Reader(ctx)
        pages = list(release_pages(reader, "o", "r", "https://x/repos/o/r/releases?page={страница}"))
        checks.append(("пустая страница — конец, один запрос", pages == [] and reader.requests == 1))
    bad = [name for name, ok in checks if not ok]
    for name, ok in checks:
        print(f"  {'ок      ' if ok else 'НЕУДАЧА '} {name}")
    print(f"САМОПРОВЕРКА РАЗБОРА: проверок {len(checks)}, неудач {len(bad)}")
    return 1 if bad else 0
