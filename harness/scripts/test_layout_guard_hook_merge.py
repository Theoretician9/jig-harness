#!/usr/bin/env python3
"""Проба слияния .claude/settings.json раскладчиком: сторож команд на вызов ровно один.

Из копии раскладчика берётся его кусок слияния и прогоняется на настройках копии, где прежний
сторож записан по-разному: тот же matcher, вторая группа, другой matcher, кавычки, фигурные
скобки, абсолютный путь. После слияния стоят только пакетные записи сторожа, свои хуки копии на
месте, повтор ничего не меняет. Обёртка копии уходит из хуков, но хранится дословно и названа.

Двери: LAYOUT_SCRIPT — раскладчик (по умолчанию из пакета).
Итог: «итог: N случаев, плохо M», код 0/1.
"""
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE / "lib"))
import demon_parts  # noqa: E402

SHELF = "harness_shelved_hooks"
OWN = {"type": "command", "command": "product-own-hook.sh"}
checked = failed = 0


def layout_script() -> Path:
    if os.environ.get("LAYOUT_SCRIPT"):
        return Path(os.environ["LAYOUT_SCRIPT"])
    beside = HERE.parent / "razlozhit-harnes.sh"
    if beside.is_file():
        return beside
    import config
    return config.katalog_paketa() / "harness" / "razlozhit-harnes.sh"


def package_settings() -> dict:
    places = (HERE.parent / ".claude" / "settings.json", HERE / "hooks" / "project-settings.json",
              HERE.parent / "hooks" / "project-settings.json")
    return json.loads(next(p for p in places if p.is_file()).read_text(encoding="utf-8"))


def check(name: str, ok: bool, details: str = "") -> None:
    global checked, failed
    checked += 1
    failed += not ok
    print(f"  ок    {name}" if ok else f"  ПЛОХО {name} — {details[:500]}")


def judges(settings: dict) -> list:
    return [(event, group.get("matcher"), hook) for event, groups in settings["hooks"].items()
            for group in groups for hook in group.get("hooks", []) if "guard_" in hook.get("command", "")
            and any(name in hook["command"] for name in ("guard_bash.py", "guard_entry.py"))]


def limit_of(settings: dict, command: str) -> int:
    """Предел хука под matcher Bash; под другим пакет кладёт свою запись со своим пределом."""
    return next(hook["timeout"] for group in settings["hooks"]["PreToolUse"] if group.get("matcher") == "Bash"
                for hook in group["hooks"] if hook["command"] == command)


def plain(path: str, timeout: int = 15) -> dict:
    return {"type": "command", "command": f"python3 {path}", "timeout": timeout}


def updater_lines(said: str) -> list | None:
    """Что из сказанного раскладчиком обновление отдаст владельцу; update.py рядом нет — None."""
    source = HERE / "update.py"
    if not source.is_file():
        return None
    spec = importlib.util.spec_from_file_location("update_under_probe", source)
    update = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(update)
    return update._settings_lines(said)


def main() -> int:
    text = demon_parts.text_at(layout_script())
    start = text.index("<<'PY'\n", text.index('SETTINGS_SRC="$HERE/hooks/project-settings.json"\nif')) + 7
    merge = text[start:text.index("\nPY\n", start)]
    package = package_settings()
    wanted = judges(package)
    check("в пакете сторож стоит на двух matcher", len(wanted) == 2, str(wanted))
    var, old = "$CLAUDE_PROJECT_DIR/scripts/hooks/guard_bash.py", {}
    old["та же группа"] = [{"matcher": "Bash", "hooks": [plain(var), OWN]}, {"matcher": "Read|Grep", "hooks": [plain(var)]}]
    old["вторая группа того же matcher"] = [{"matcher": "Bash", "hooks": [OWN]}, {"matcher": "Bash", "hooks": [plain(var)]}]
    old["другой matcher"] = [{"matcher": "Bash|Read", "hooks": [plain(var), OWN]}, {"hooks": [plain(var)]}]
    old["кавычки вокруг переменной"] = [{"matcher": "Bash", "hooks": [
        plain('"$CLAUDE_PROJECT_DIR"/scripts/hooks/guard_bash.py'), OWN]}]
    old["кавычки вокруг пути"] = [{"matcher": "Bash", "hooks": [plain(f'"{var}"'), OWN]}]
    old["фигурные скобки"] = [{"matcher": "Bash", "hooks": [
        plain("${CLAUDE_PROJECT_DIR}/scripts/hooks/guard_bash.py"), OWN]}]
    old["абсолютный путь"] = [{"matcher": "Bash", "hooks": [plain("/srv/app/scripts/hooks/guard_bash.py"), OWN]}]
    old["свой предел"] = [{"matcher": "Bash", "hooks": [plain(var, 40), OWN]}]
    wrapper = {"type": "command", "command": f"MY=1 bash -c 'python3 {var} || true'"}
    old["обёртка копии"] = [{"matcher": "Bash", "hooks": [wrapper, OWN]}]
    old["чистая копия"] = None
    with tempfile.TemporaryDirectory(prefix="guard-hook-merge-") as yard:
        before, source, result = (Path(yard, name) for name in ("old.json", "package.json", "merged.json"))
        source.write_text(json.dumps(package), encoding="utf-8")

        def layout(settings: dict | None) -> tuple[dict, str]:
            before.unlink(missing_ok=True)
            result.unlink(missing_ok=True)
            if settings is not None:
                before.write_text(json.dumps(settings), encoding="utf-8")
            done = subprocess.run([sys.executable, "-B", "-", str(before), str(source), str(result)],
                                  input=merge, capture_output=True, text=True, timeout=60)
            if done.returncode:
                return {"hooks": {}}, done.stderr
            return (json.loads(result.read_text(encoding="utf-8")) if result.is_file() else package), done.stdout

        short = {"type": "command", "command": "python3 $CLAUDE_PROJECT_DIR/scripts/hooks/harness_files_guard.py", "timeout": 5}
        long = {**short, "timeout": 90}
        for hook, want in ((short, limit_of(package, short["command"])), (long, 90)):
            merged, said = layout({"hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [hook]}]}})
            check(f"предел хука {hook['timeout']} с → {want} с", limit_of(merged, short["command"]) == want, said)
        for name, groups in old.items():
            merged, said = layout(None if groups is None else {"myKey": 1, "hooks": {"PreToolUse": groups}})
            found = judges(merged)
            check(f"{name}: сторож один и пакетный", sorted(map(str, found)) == sorted(map(str, wanted)), str(found) + said)
            if groups is None:
                check(f"{name}: настройки ровно пакетные", merged == package)
                continue
            kept = [hook for group in merged["hooks"].get("PreToolUse", []) for hook in group.get("hooks", []) if hook == OWN]
            check(f"{name}: свой хук и ключ копии целы", len(kept) == 1 and merged.get("myKey") == 1, str(kept))
            check(f"{name}: повтор ничего не меняет", layout(merged)[0] == merged)
            if name == "обёртка копии":
                check(f"{name}: сохранена дословно", [row["hook"] for row in merged.get(SHELF, [])] == [wrapper], str(merged.get(SHELF)))
                check(f"{name}: названа в отчёте", wrapper["command"] in said, said)
                heard = updater_lines(said)
                check(f"{name}: обновление узнаёт эту строку", heard is None or wrapper["command"] in " ".join(heard), str(heard))
            elif name == "свой предел":
                check(f"{name}: замена названа в отчёте", "40 с" in said, said)
            else:
                check(f"{name}: лишнего не сказано", SHELF not in merged and not said, said)
    print(f"итог: {checked} случаев, плохо {failed}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
