#!/usr/bin/env python3
"""Проба copy_alive.py: каждая настоящая беда постановки названа, правка копии и прежняя беда её не изображают.

Стенд — свой проект под git, своя опись, свои настройки, крон и systemctl на PATH; сторож команд —
настоящий, с путями стенда. Команды сторожу показываются, но не исполняются.

    python3 scripts/test_copy_alive.py      # 0 — неудач нет, 1 — есть
"""
import json
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
JUDGE = Path(os.environ.get("COPY_ALIVE_UNDER_TEST") or HERE / "lib" / "copy_alive.py")
sys.path.insert(0, str(HERE / "lib"))
import layout_manifest  # noqa: E402
from selftest_cases import Cases  # noqa: E402
from stand import git_with  # noqa: E402

cases = Cases()
LAID = ("harness/built.md", "harness/self/instance.yaml", "scripts/a.sh", "scripts/b.sh")
git = git_with(config=("user.name=проба", "user.email=p@p"))
SYSTEMCTL = """#!/bin/sh
case "$1" in
is-enabled) echo enabled ;;
show) printf 'ActiveState=%s\nActiveEnterTimestampMonotonic=' "$(cat "{base}/units")"
      if [ -e "{base}/loop" ]; then date +%s%N; else echo 7; fi ;;
esac
"""


class Copy:
    def __init__(self, base: Path) -> None:
        self.base, self.project = base, base / "проект"
        self.protected, self.secrets = base / "чужое" / "данные", base / "секреты"
        for folder in (self.project / "scripts", self.project / ".claude", self.protected, self.secrets, base / "bin", base / "слой"):
            folder.mkdir(parents=True)
        (self.project / "scripts" / "lib").symlink_to(HERE / "lib")
        (self.project / "scripts" / "hooks").symlink_to(HERE / "hooks")
        (self.project / ".claude" / "settings.json").write_text((ROOT / ".claude" / "settings.json").read_text(encoding="utf-8"), encoding="utf-8")
        for path in HERE.iterdir():      # хуки зовут и файлы из scripts/
            if path.is_file():
                (self.project / "scripts" / path.name).symlink_to(path)
        sender = self.project / "scripts" / "tg_send.sh"     # дверь секретов верит закоммиченному файлу, не ссылке
        sender.unlink()
        shutil.copy2(HERE / "tg_send.sh", sender)
        self.write("scripts/a.sh", "echo a\n")
        self.write("scripts/b.sh", "echo b\n")
        (self.project / "harness" / "config").mkdir(parents=True)
        self.write("harness/built.md", "собрано у строителя\n")
        (self.project / "harness" / "self").mkdir()
        self.write("harness/self/instance.yaml", "копия: ''\n")
        layer = base / "пакет" / "harness" / "config" / "copy-layer.yaml"
        layer.parent.mkdir(parents=True)
        shutil.copy2(ROOT / "harness" / "config" / "copy-layer.yaml", layer)
        self.write(".gitignore", ".layout-manifest\nscripts/*\n!scripts/a.sh\n!scripts/b.sh\n!scripts/build.py\n!scripts/tg_send.sh\n")
        rows = "".join(f"{layout_manifest.git_blob(str(self.project / rel))}\tscripts\t{rel}\n" for rel in LAID)
        self.write(".layout-manifest", f"# layout-manifest 2\n# пакет -\n{rows}# оставлено\n")
        git(self.project, "init", "-q")
        git(self.project, "add", "-A")
        git(self.project, "commit", "-q", "-m", "укладка")
        token = self.secrets / "token"
        token.write_text("0:stand\n", encoding="utf-8")  # не-секрет: токен стенда
        (base / "install.conf").write_text(f'PROJECT_DIR="{self.project}"\nLOG_DIR="{base}/log"\nSECRETS_DIR="{self.secrets}"\n'
                                           f'TG_TOKEN_FILE="{token}"\nTG_CHAT_ID="1"\n', encoding="utf-8")
        self.conf = f'PROTECTED_PATHS="{self.protected}"\nCOPY_LAYER_DIR="{base}/слой"\n'
        (base / "harness.conf").write_text(self.conf, encoding="utf-8")
        (base / "units").write_text("active\n", encoding="utf-8")
        self.cron(f"* * * * * {self.project}/scripts/a.sh")
        for name, text in (("systemctl", SYSTEMCTL.format(base=base)), ("crontab", f'#!/bin/sh\ncat "{base}/cron"\n')):
            (base / "bin" / name).write_text(text, encoding="utf-8")
            (base / "bin" / name).chmod(0o755)

    def write(self, rel: str, text: str) -> None:
        (self.project / rel).write_text(text, encoding="utf-8")

    def cron(self, text: str) -> None:
        (self.base / "cron").write_text(text + "\n", encoding="utf-8")

    def judge(self, section: str, stage: str = "") -> tuple:
        env = {"PATH": f"{self.base}/bin:{os.environ['PATH']}", "HOME": str(self.base), "LC_ALL": "C.UTF-8",
               "HARNESS_HOME": str(self.base), "HARNESS_INSTALL_CONF": str(self.base / "install.conf"),
               "HARNESS_CONF": str(self.base / "harness.conf"), "HARNESS_STARTER": str(self.base / "пакет"),
               "HARNESS_UPDATE_STAGE": stage, "HARNESS_ALIVE_BEFORE": str(self.base / "before.json"),
               "SHIFT_SELF_MARK": str(self.base / "носитель")}
        done = subprocess.run([sys.executable, str(JUDGE), section, "--корень", str(self.project)], env=env,
                              capture_output=True, text=True, timeout=600)
        return done.returncode, done.stdout + done.stderr

    def snapshot(self) -> None:
        code, said = self.judge("до")
        cases.check("снимок до раскладки снят", 0, code) if code == 0 else cases.check("снимок до раскладки снят", 0, said[-600:])

    def own_lib(self, folder: str) -> Path:
        """Каталог проекта — своей копией вместо ссылки на дерево: его файлы можно ломать."""
        place = self.project / "scripts" / folder
        place.unlink()
        shutil.copytree(HERE / folder, place, ignore=shutil.ignore_patterns("__pycache__"))
        return place

    def case(self, name: str, section: str, want: int, word: str, stage: str = "") -> None:
        code, said = self.judge(section, stage)
        cases.check(name, (want, True), (code, word in said) if (code, word in said) == (want, True) else (code, said[-600:]))


def install_cases(copy: Copy) -> None:
    print("— установка")
    copy.case("здоровая копия", "установка", 0, "красных 0", "после")
    copy.write("scripts/a.sh", "правка копии\n")
    copy.case("файл не по выпуску сразу после укладки — красная", "установка", 1, "не равны выпуску: scripts/a.sh", "после")
    copy.case("та же правка в ночных воротах — жёлтая и названа", "установка", 77, "не равны выпуску: scripts/a.sh")
    copy.write("scripts/a.sh", "echo a\n")
    builder = copy.project / "scripts" / "build.py"
    builder.write_text("import sys\nassert sys.argv[1] == \"--проверить\"\nsys.exit(open('harness/built.md').read() != 'собрано по данным копии\\n')\n", encoding="utf-8")
    registry = copy.base / "пакет" / "harness/config/mechanisms.yaml"
    registry.write_text("механизмы:\n- файл: scripts/build.py\n  собирает: harness/built.md\n", encoding="utf-8")
    copy.write("harness/built.md", "собрано по данным копии\n")
    git(copy.project, "add", "-A")
    git(copy.project, "commit", "-q", "-m", "пересобрано после укладки")
    copy.case("БОЛЬНОЙ: документ описи пересобран по данным копии — не правка", "установка", 0, "красных 0", "после")
    git(copy.project, "rm", "-q", "--cached", "scripts/b.sh")
    git(copy.project, "commit", "-q", "-m", "укладка потеряла файл")
    copy.case("БОЛЬНОЙ: незакоммиченная укладка не откатывает", "установка", 0, "красных 0", "после")
    copy.case("коммит укладки потерял файл — красная с карточкой", "внимание", 1, "не закоммичено: scripts/b.sh", "после")
    git(copy.project, "add", "scripts/b.sh")
    git(copy.project, "commit", "-q", "-m", "вернули")
    copy.write("своё.txt", "файл копии\n")
    copy.case("свой незакоммиченный файл копии — не находка", "внимание", 0, "красных 0", "после")
    (copy.project / "scripts/b.sh").unlink()
    copy.case("файла выпуска нет на месте — красная", "установка", 1, "нет на месте: scripts/b.sh")
    copy.write("scripts/b.sh", "echo b\n")
    manifest = copy.project / ".layout-manifest"
    (copy.project / ".harness" / "current").mkdir(parents=True)
    manifest.rename(copy.base / "manifest")
    copy.case("БОЛЬНОЙ: харнес папкой версии, описи укладки нет — не находка", "внимание", 0, "красных 0")
    (copy.base / "manifest").rename(manifest)
    (copy.project / ".harness" / "current").rmdir()
    (copy.project / ".harness").rmdir()


def own_place_cases(copy: Copy) -> None:
    """Место копии (маска copy-layer.yaml) с выпуском не сверяется; сторожа и прочие файлы — сверяются."""
    print("— места копии")
    instance = copy.project / "harness/self/instance.yaml"
    copy.write("harness/self/instance.yaml", "копия: магазин\n")
    copy.case("БОЛЬНОЙ: личность копии изменена по слову владельца — не откат", "установка", 0, "красных 0", "после")
    copy.case("та же личность при повторе суда — не откат", "установка", 0, "красных 0", "повтор")
    copy.write("scripts/a.sh", "правка копии\n")
    copy.case("чужая правка рядом с личностью — красная, и названа только она", "установка", 1, "не равны выпуску: scripts/a.sh\n", "после")
    copy.write("scripts/a.sh", "echo a\n")
    instance.unlink()
    copy.case("личности нет на месте — красная", "установка", 1, "нет на месте: harness/self/instance.yaml", "после")
    copy.write("harness/self/instance.yaml", "копия: магазин\n")
    manifest = copy.project / ".layout-manifest"
    whole = manifest.read_text(encoding="utf-8")
    hooks = copy.project / "scripts" / "hooks"
    copy.own_lib("hooks")
    guards = (".claude/settings.json", "scripts/hooks/guard_bash.py")
    rows = "".join(f"{layout_manifest.git_blob(str(copy.project / rel))}\tscripts\t{rel}\n" for rel in guards)
    manifest.write_text(whole.replace("# пакет -\n", "# пакет -\n" + rows), encoding="utf-8")
    copy.case("сторожа по выпуску — чисто", "установка", 0, "красных 0", "после")
    for rel in guards:
        text = (copy.project / rel).read_text(encoding="utf-8")
        copy.write(rel, text + "\n")
        copy.case(f"сторож изменён — красная: {rel}", "установка", 1, f"не равны выпуску: {rel}\n", "после")
        copy.write(rel, text)
    manifest.write_text(whole, encoding="utf-8")
    shutil.rmtree(hooks)
    hooks.symlink_to(HERE / "hooks")


def live_cases(copy: Copy) -> None:
    print("— живое")
    copy.case("здоровая копия", "живое", 0, "красных 0")
    (copy.base / "units").write_text("failed\n", encoding="utf-8")
    copy.case("служба включена и лежит — красная", "живое", 1, "не работает: harness-dispatcher.service")
    (copy.base / "units").write_text("active\n", encoding="utf-8")
    (copy.base / "loop").touch()
    copy.case("БОЛЬНОЙ: бот падает по кругу, systemd поднимает — красная", "живое", 1, "не работает: harness-dispatcher.service")
    (copy.base / "loop").unlink()
    copy.cron(f"* * * * * {copy.project}/scripts/a.sh >> {copy.project}/new.log 2>&1")
    copy.case("журнала строки расписания ещё нет — не беда", "живое", 0, "красных 0")
    copy.cron(f"* * * * * {copy.project}/scripts/gone.sh")
    copy.case("расписание зовёт пропавший файл — красная", "живое", 1, "которого нет: scripts/gone.sh")
    copy.cron("# пусто")
    copy.case("расписания харнеса нет — красная", "живое", 1, "ни одной строки харнеса")
    copy.cron(f"* * * * * {copy.project}/scripts/a.sh")
    layer = copy.base / "слой" / "retention.local.yaml"
    layer.write_text("пути: [\n", encoding="utf-8")
    copy.case("слой копии не читается — красная", "живое", 1, "retention.local.yaml не читается")
    layer.unlink()
    conf = copy.base / "harness.conf"
    conf.write_text(copy.conf + 'STACK_HEALTH_CMD="exit 7"\n', encoding="utf-8")
    copy.case("БОЛЬНОЙ: продукт ещё поднимается — не откат", "живое", 0, "красных 0")
    copy.case("продукт не отвечает — красная с карточкой", "внимание", 1, "STACK_HEALTH_CMD, код 7")
    conf.write_text(copy.conf + 'LOG_DIR="/tmp/x\n', encoding="utf-8")
    copy.case("БОЛЬНОЙ: битый harness.conf — красная", "живое", 1, "harness.conf не разбирает bash")
    conf.write_text(copy.conf, encoding="utf-8")
    (copy.secrets / "token").write_text("", encoding="utf-8")
    copy.case("токен канала пуст — красная с карточкой", "внимание", 1, "файл токена пуст")
    (copy.secrets / "token").write_text("0:stand\n", encoding="utf-8")  # не-секрет: токен стенда
    (copy.project / "scripts" / "check-file-names.py").unlink()
    copy.case("файла хука записи нет — красная", "живое", 1, "которого нет: scripts/check-file-names.py")
    copy.write("scripts/check-file-names.py", "import sys\nsys.exit(3)\n")
    copy.case("БОЛЬНОЙ: хук записи падает — красная", "живое", 1, "хук записи не исполняется, код 3")
    (copy.project / "scripts" / "check-file-names.py").unlink()
    (copy.project / "scripts" / "check-file-names.py").symlink_to(HERE / "check-file-names.py")


def difference_cases(copy: Copy) -> None:
    """После раскладки судится разница со снимком: прежняя беда не откатывает и новую не прячет."""
    print("— снимок до раскладки")
    (copy.base / "units").write_text("failed\n", encoding="utf-8")
    copy.cron(f"* * * * * {copy.project}/scripts/a.sh\n0 4 * * * {copy.project}/tools/own.sh")
    (copy.project / "tools").mkdir()
    copy.write("tools/own.sh", "true\n")
    copy.snapshot()
    copy.case("БОЛЬНОЙ: служба лежала до обновления — не откат", "живое", 77, "было до обновления: служба включена", "после")
    copy.case("та же служба в обычных воротах — красная", "живое", 1, "не работает: harness-dispatcher.service")
    copy.cron(f"* * * * * {copy.project}/scripts/a.sh")
    copy.case("БОЛЬНОЙ: прежняя беда не прячет потерянный процесс копии", "живое", 1, "пропал процесс копии: tools/own.sh", "после")
    (copy.base / "units").write_text("active\n", encoding="utf-8")
    copy.cron(f"* * * * * {copy.project}/scripts/a.sh\n0 4 * * * {copy.project}/tools/own.sh\n5 5 * * * {copy.project}/scripts/dropped.sh")
    copy.case("БОЛЬНОЙ: выпуск снял файл, а строка расписания осталась — не откат", "живое", 0, "красных 0", "после")
    copy.case("та же строка — красная с карточкой", "внимание", 1, "которого нет: scripts/dropped.sh", "после")
    copy.cron(f"* * * * * {copy.project}/scripts/a.sh\n0 4 * * * {copy.project}/tools/own.sh")
    lib = copy.own_lib("lib")
    (lib / "secret_read.py").unlink()
    copy.case("БОЛЬНОЙ: нет модуля, который импортирует хук, — красная", "живое", 1, "импортирует модуль, которого нет: secret_read", "после")
    shutil.copy2(HERE / "lib" / "secret_read.py", lib)
    hooks = copy.own_lib("hooks")
    guard = hooks / "guard_bash.py"
    whole = guard.read_text(encoding="utf-8")
    guard.write_text("raise RuntimeError('проба')\n" + whole, encoding="utf-8")
    copy.case("БОЛЬНОЙ: сторож падает с исключением — красная", "сторож", 1, "не пропустил: ls -la", "после")
    guard.write_text(whole, encoding="utf-8")
    (hooks / "session_state.sh").chmod(0o644)
    copy.case("хук без права запуска — красная", "живое", 1, "нет права запуска: scripts/hooks/session_state.sh", "после")
    (hooks / "session_state.sh").chmod(0o755)
    conf = copy.base / "harness.conf"
    conf.write_text(f'COPY_LAYER_DIR="{copy.base}/слой"\n', encoding="utf-8")
    copy.case("БОЛЬНОЙ: обновление потеряло PROTECTED_PATHS — путь судится по снимку", "сторож", 1,
              f"не отменил: rm -rf {shlex.quote(str(copy.protected))}", "после")
    copy.snapshot()
    copy.case("PROTECTED_PATHS не было и до — не откат", "сторож", 0, "красных 0", "после")
    conf.write_text(copy.conf, encoding="utf-8")


def guard_cases(copy: Copy) -> None:
    print("— сторож")
    copy.case("настоящий сторож: опасное отменено, обычное пропущено", "сторож", 0, "красных 0")
    conf = copy.base / "harness.conf"
    conf.write_text(f'PROTECTED_PATHS="sample-22/sample-21 {copy.protected}"\n', encoding="utf-8")
    copy.case("БОЛЬНОЙ: заготовка образца в PROTECTED_PATHS не откатывает обновление", "сторож", 0, "не судятся: sample-22/sample-21")
    conf.write_text(copy.conf, encoding="utf-8")
    settings = copy.project / ".claude" / "settings.json"
    whole = json.loads(settings.read_text(encoding="utf-8"))
    for entry in whole["hooks"]["PreToolUse"]:
        for hook in entry["hooks"]:
            if "guard_bash.py" in hook["command"]:
                hook["command"] = "true guard_bash.py"   # подключён, а судить некому
    settings.write_text(json.dumps(whole), encoding="utf-8")
    copy.case("БОЛЬНОЙ: сторож пропускает — назван путь из PROTECTED_PATHS копии", "сторож", 1, f"не отменил: rm -rf {shlex.quote(str(copy.protected))}")
    settings.write_text('{"hooks": {"PreToolUse": []}}', encoding="utf-8")
    copy.case("сторож не подключён — красная", "сторож", 1, "не подключён")


def main() -> int:
    with tempfile.TemporaryDirectory(prefix="harness-run-copy-alive-") as scratch:
        copy = Copy(Path(scratch).resolve())
        for group in (install_cases, own_place_cases, live_cases, difference_cases, guard_cases):
            group(copy)
    print(f"КОПИЯ ЖИВА: путей {cases.paths}, неудач {cases.failures}")
    return 0 if cases.ok else 1


if __name__ == "__main__":
    sys.exit(main())
