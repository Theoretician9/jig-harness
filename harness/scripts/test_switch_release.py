#!/usr/bin/env python3
"""Проба папки версий: переключатель (switch-release.py) и переезд (move-to-versions.py).

Стенд свой: проект, паспорт, слой копии, журналы, копии и заглушки crontab, sudo и systemctl живут
во временном каталоге. Папка выпуска собирается из настоящего дерева, поэтому сторож, загрузчик
настроек и реестры в ней настоящие; подменена только дверь канала.

Двери: HARNESS_SWITCH_RELEASE_PRIBOR, HARNESS_MOVE_PRIBOR, HARNESS_MOVE_WARDEN_PRIBOR, HARNESS_SECRET_READ_PRIBOR — проверяемые файлы (копии под мутацией).

    python3 scripts/test_switch_release.py [--случай <имя>]
"""
import contextlib
import fcntl
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts/lib"))
import release_inventory  # noqa: E402
import release_links as links  # noqa: E402
import stand as git_stand  # noqa: E402

PRIBORS = {"scripts/switch-release.py": os.environ.get("HARNESS_SWITCH_RELEASE_PRIBOR"),
           "harness/demons/session-warden.sh": os.environ.get("HARNESS_MOVE_WARDEN_PRIBOR"),
           "scripts/lib/secret_read.py": os.environ.get("HARNESS_SECRET_READ_PRIBOR"),
           "scripts/move-to-versions.py": os.environ.get("HARNESS_MOVE_PRIBOR")}
WATCH = "6"
EDITED = "scripts/say_edited_by_copy.sh"
GUARD = "scripts/hooks/guard_bash.py"
FILES_GUARD = "scripts/hooks/harness_files_guard.py"
git = git_stand.git_with(config=("core.quotepath=false", "user.name=stand", "user.email=stand@localhost"))
failures = 0


def expect(name: str, ok: bool, detail="") -> None:
    global failures
    failures += not ok
    print(f"  {'ок   ' if ok else 'ПЛОХО'} {name}" + ("" if ok else f": {str(detail)[-900:]}"), flush=True)


def program(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    path.chmod(0o755)


class Stand:
    def __init__(self, folder: Path) -> None:
        self.folder, self.project = folder, folder / "project"
        self.log, self.mute, self.dead = folder / "log", folder / "mute", folder / "dead"
        for name in ("log", "backup", "home/agent", "package", "hb", "releases"):
            (folder / name).mkdir(parents=True)
        self.release = folder / "releases/v1"
        self._build_release()
        self._write_passport()
        self._write_stubs()
        self.stopped = False
        self.pulse = threading.Thread(target=self._beat, daemon=True)
        self.pulse.start()

    def _build_release(self) -> None:
        listed = git(ROOT, "ls-files", "-co", "--exclude-standard", "-z", *links.CODE_ROOTS)
        for rel in filter(None, listed.split("\0")):
            if (ROOT / rel).is_file():
                (self.release / rel).parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(ROOT / rel, self.release / rel)
        for rel, pribor in PRIBORS.items():
            if pribor:
                shutil.copy2(pribor, self.release / rel)
        roots = self.release / "scripts/lib/roots.py"
        if not roots.exists():
            roots.write_text("", encoding="utf-8")
        program(self.release / "scripts/tg_send.sh",
                f'#!/usr/bin/env bash\nprintf "%s\\n" "$*" >> "{self.folder}/letters"\n')
        program(self.release / EDITED, "#!/usr/bin/env bash\necho release\n")
        self.set_places(False)
        self.set_signature(False)
        self.sign(self.release)

    def set_places(self, judged: bool) -> None:
        """Пока в выпуске есть непереведённые файлы, его не включить: прочие случаи судят не это."""
        path = self.release / "scripts/lib/own_place.py"
        text = (ROOT / "scripts/lib/own_place.py").read_text(encoding="utf-8")
        path.unlink(missing_ok=True)
        path.write_text(text if judged else text.replace("\ndef main():", "\nuntranslated = lambda tree: []\n\n\ndef main():"),
                        encoding="utf-8")

    def set_signature(self, judged: bool) -> None:
        """Подписанный тег на каждую папку стенда — минуты git: подпись судит release_taken_and_recorded."""
        path = self.release / "scripts/lib/release_inventory.py"
        text = (ROOT / "scripts/lib/release_inventory.py").read_text(encoding="utf-8")
        path.unlink(missing_ok=True)
        path.write_text(text if judged else text.replace("\ndef main(", "\nsignature_refusal = lambda folder: ''\n\n\n"
                        "standing_fault = lambda folder: next(iter(release_links.inventory_faults(Path(folder))), '')\n\n\ndef main("),
                        encoding="utf-8")

    @staticmethod
    def sign(tree: Path) -> None:
        (tree / links.INVENTORY).unlink(missing_ok=True)
        (tree / links.INVENTORY).write_text(links.inventory_text(tree), encoding="utf-8")

    def _write_passport(self) -> None:
        home = self.folder / "home"
        (home / "install.conf").write_text(
            f'PROJECT_NAME="stand"\nPROJECT_DIR="{self.project}"\nAGENT_USER="agent"\nLOG_DIR="{self.log}"\n'
            f'STATE_DIR="{self.folder}/state"\nHEARTBEAT_DIR="{self.folder}/hb"\n'
            f'SECRETS_DIR="{self.folder}/secrets"\n', encoding="utf-8")
        self.set_key("1")

    def set_key(self, value: str) -> None:
        sample = (ROOT / "harness/config/harness.conf").read_text(encoding="utf-8")
        (self.folder / "home/harness.conf").write_text(
            f'{sample}\nBACKUP_DIR="{self.folder}/backup"\nSTARTER_DIR="{self.folder}/package"\n'
            f'COPY_LAYER_DIR="{self.folder}/home/user"\nPROCESS_LIBRARY_LOCAL=""\nRELEASE_DIR="{value}"\n',
            encoding="utf-8")

    def _write_stubs(self) -> None:
        stubs = self.folder / "bin"
        program(stubs / "crontab", f'#!/bin/sh\ncat "{self.folder}/cron"\n')
        program(stubs / "sudo", f'#!/bin/sh\necho "$*" >> "{self.folder}/sudo-calls"\n'
                                f'[ ! -e "{self.folder}/restart-kills" ] || touch "{self.mute}"\n')
        program(stubs / "systemctl", f'#!/bin/sh\n[ ! -e "{self.dead}" ]\n')
        program(stubs / "alert-task", f'#!/bin/sh\necho "$*" >> "{self.folder}/cards"\necho "заведена hr.stand"\n')
        program(stubs / "finding", f'#!/bin/sh\n[ "$1" = --находка ] && cat "$2" >> "{self.folder}/findings"\necho abc\n')
        (self.folder / "cron").write_text(
            f"# {self.project}/scripts/commented.sh\n"
            f"* * * * * {self.project}/harness/demons/update-watch.sh\n"
            f"* * * * * {self.project}/scripts/process-dispatcher.py --замер\n", encoding="utf-8")
        hidden = ("HARNESS_", "LOG_DIR", "STATE_DIR", "PROJECT_DIR", "RELEASE_DIR", "STARTER_DIR", "BACKUP_DIR")
        self.env = {key: value for key, value in os.environ.items() if not key.startswith(hidden)}
        self.env.update(PATH=f"{stubs}:{os.environ['PATH']}", HARNESS_HOME=str(self.folder / "home"),
                        HARNESS_DOOR_STAND_HOME=str(self.folder / "home"),
                        HARNESS_INSTALL_CONF=str(self.folder / "home/install.conf"),    # журнал сбоев сторожа — из него
                        HARNESS_VERSION_FILE=str(self.folder / "installed-version"),
                        HARNESS_ALERT_TASK=str(stubs / "alert-task"),
                        HARNESS_EVOLUTION_FINDING=str(stubs / "finding"), PYTHONDONTWRITEBYTECODE="1")

    def _beat(self) -> None:
        while not self.stopped:
            if not self.mute.exists():
                (self.log / "tg-dispatcher.alive").write_text(str(int(time.time())))
            time.sleep(0.2)

    def lay_project(self) -> None:
        """Проект до переезда: выпуск разложен файлами и описан, рядом своё копии и её правка."""
        for root in links.CODE_ROOTS:
            shutil.copytree(self.release / root, self.project / root)
        package = self.folder / "package"
        git(None, "init", "-q", str(package))
        rows = []
        for root in links.CODE_ROOTS:
            for path in links.files_under(self.project / root):
                raw = (self.project / root / path).read_bytes()
                rows.append((hashlib.sha1(b"blob %d\0" % len(raw) + raw).hexdigest(), f"{root}/{path}"))
        rows.sort(key=lambda row: row[1].encode())
        (self.project / ".layout-manifest").write_text(
            "# layout-manifest 2\n# пакет -\n" + "".join(f"{blob}\tвсё\t{path}\n" for blob, path in rows)
            + "# оставлено\n", encoding="utf-8")
        for rel in (EDITED, "harness/config/journals.yaml", "harness/config/queue.yaml"):
            git(package, "hash-object", "-w", str(self.release / rel))
        program(self.project / EDITED, "#!/usr/bin/env bash\necho release\necho copy\n")
        program(self.project / "scripts/own-of-copy.sh", "#!/usr/bin/env bash\necho own\n")
        (self.project / "data.txt").write_text("данные", encoding="utf-8")
        git(None, "init", "-q", "-b", "master", str(self.project))
        git(self.project, "add", "-A")
        git(self.project, "commit", "-qm", "до переезда")
        program(self.project / ".git/hooks/pre-commit", f'#!/usr/bin/env bash\nexec bash scripts/pre-commit-gate.sh >> "{self.folder}/hook" 2>&1\n')
        (self.project / "data.txt").write_text("незакоммиченное", encoding="utf-8")

    def place_versions(self, *names: str) -> None:
        """Проект уже на v1; другие версии — жёсткими ссылками на её файлы."""
        links.versions_dir(self.project).mkdir(parents=True)
        for name in ("v1", *names):
            shutil.copytree(self.release, links.versions_dir(self.project) / name, copy_function=os.link)
        links.point_current(self.project, "v1")
        links.sync_links(self.project, links.versions_dir(self.project) / "v1")
        links.write_state(self.project, {"history": [{"version": "v1", "since": time.time()}]})

    def rewrite(self, version: str, rel: str, text: str) -> None:
        path = links.versions_dir(self.project) / version / rel
        path.unlink(missing_ok=True)
        program(path, text)
        self.sign(path.parents[len(Path(rel).parts) - 1])

    def run(self, script: str, *args: str, **env: str):
        done = subprocess.run([sys.executable, str(self.release / "scripts" / script), *args,
                               "--присмотр", WATCH], env={**self.env, **env}, capture_output=True, text=True, timeout=1800)
        return done.returncode, done.stdout + done.stderr

    def run_patched(self, script: str, patch: str, *args: str):
        """То же, но процесс гибнет или получает отказ ровно там, где велит patch (links — release_links)."""
        path = self.release / "scripts" / script
        text = (f"import os, runpy, sys; sys.path.insert(0, {str(path.parent / 'lib')!r}); import release_links as links\n"
                f"{patch}\nsys.argv = {[str(path), *args, '--присмотр', WATCH]!r}\nrunpy.run_path({str(path)!r}, run_name='__main__')")
        done = subprocess.run([sys.executable, "-c", text], env=self.env, capture_output=True, text=True, timeout=1800)
        return done.returncode, done.stdout + done.stderr

    def layer(self) -> dict:
        return {path.name: path.read_bytes() for path in (self.folder / "home/agent").iterdir()}

    def snapshot(self) -> dict:
        return {path: (self.project / path).read_bytes() if not (self.project / path).is_symlink()
                else os.readlink(self.project / path)
                for path in links.files_under(self.project) if not path.startswith((".harness/", ".git/"))}

    def dirty(self) -> str:
        return git(self.project, "status", "--porcelain", "--untracked-files=all", strip=False).rstrip("\n")

    def text(self, name: str) -> str:
        path = self.folder / name
        return path.read_text(encoding="utf-8") if path.exists() else ""

    def now(self):
        return links.current_version(self.project)


def switches_and_returns_by_hand(stand: Stand) -> None:
    stand.place_versions("v2")
    stand.rewrite("v2", "scripts/new-in-v2.sh", "#!/usr/bin/env bash\necho v2\n")
    code, out = stand.run("switch-release.py", "--переключить", "v2")
    expect("целая версия включена", code == 0 and stand.now() == "v2", out)
    expect("новый файл версии виден по прежнему пути", (stand.project / "scripts/new-in-v2.sh").is_file())
    expect("службы перезапущены", "harness-dispatcher" in stand.text("sudo-calls"))
    started = time.monotonic()
    code, out = stand.run("switch-release.py", "--вернуть")
    spent = time.monotonic() - started
    expect("возврат одной командой", code == 0 and stand.now() == "v1", out)
    expect("возврат быстрее 5 с", spent < 5, spent)
    expect("файла новой версии в проекте не осталось", not os.path.lexists(stand.project / "scripts/new-in-v2.sh"))
    code, out = stand.run("switch-release.py", "--вернуть")
    expect("второй возврат подряд отвергнутую версию не включает", code == 2 and stand.now() == "v1", out)
    code, out = stand.run("switch-release.py", "--свежую")
    expect("возвращённую руками версию сам не берёт", code == 0 and stand.now() == "v1", out)


def spoiled_release_refused(stand: Stand) -> None:
    stand.place_versions("tampered", "weak-guard", "mute-files-guard", "deaf-guard", "broken-demon", "bad-config")
    versions = links.versions_dir(stand.project)
    target = versions / "tampered/scripts/urgency.py"
    target.unlink()
    target.write_text("print(1)\n", encoding="utf-8")
    stand.rewrite("weak-guard", GUARD, "import sys\nif __name__ == '__main__':\n    sys.exit(0)\n")
    stand.rewrite("mute-files-guard", FILES_GUARD, "import sys\nsys.exit(0)\n")
    stand.rewrite("deaf-guard", GUARD, "import sys\nif __name__ == '__main__':\n    sys.exit(2)\n")
    stand.rewrite("broken-demon", "scripts/process-dispatcher.py",
                  "import no_such_module\nif __name__ == '__main__':\n    pass\n")
    stand.rewrite("bad-config", "harness/config/journals.yaml", "a: [\n")
    for version, sign in (("tampered", "не тот, что в описи"), ("weak-guard", "не отказал на опасной"),
                          ("mute-files-guard", "пропустил правку файла харнеса"),
                          ("deaf-guard", "не пропустил обычную"), ("broken-demon", "не загружается"),
                          ("bad-config", "journals.yaml")):
        code, out = stand.run("switch-release.py", "--переключить", version)
        expect(f"{version}: не включена, причина названа", code == 1 and stand.now() == "v1" and sign in out, out)
        expect(f"{version}: письмо владельцу и находка", sign in stand.text("letters") and sign in stand.text("findings"))
    expect("службы не тронуты", stand.text("sudo-calls") == "", stand.text("sudo-calls"))


def dead_channel_returns_itself(stand: Stand) -> None:
    stand.place_versions("v2")
    (stand.folder / "restart-kills").touch()
    code, out = stand.run("switch-release.py", "--переключить", "v2")
    expect("приём умолк после переключения — ссылка вернулась", code == 1 and stand.now() == "v1", out)
    expect("письмо с причиной", "приём сообщений молчит" in stand.text("letters"), stand.text("letters"))
    state = links.read_state(stand.project)
    expect("версия отвергнута, присмотр закрыт", "v2" in state.get("rejected", {}) and "watch" not in state, state)


def interrupted_watch_resumed(stand: Stand) -> None:
    stand.place_versions("v2")
    links.point_current(stand.project, "v2")
    stand.dead.touch()
    state = links.read_state(stand.project)
    state["watch"] = {"from": "v1", "to": "v2", "started": time.time() - 999, "not_judged": []}
    links.write_state(stand.project, state)
    code, out = stand.run("switch-release.py", "--досмотреть")
    expect("оборванный присмотр доведён до возврата", code == 1 and stand.now() == "v1", out)


def key_off_refuses(stand: Stand) -> None:
    stand.place_versions("v2")
    stand.set_key("0")
    code, out = stand.run("switch-release.py", "--переключить", "v2")
    expect("RELEASE_DIR=0: переключения нет", code == 2 and stand.now() == "v1", out)


def key_off_touches_nothing(stand: Stand) -> None:
    """RELEASE_DIR=0 у копии на прежней раскладке: ни одна дверь папки версии проекта не трогает."""
    stand.lay_project()
    stand.set_key("0")
    before = stand.snapshot(), stand.dirty()
    own_conf = stand.folder / "own.conf"
    own_conf.write_text((stand.folder / "home/harness.conf").read_text(encoding="utf-8").replace(
        'RELEASE_DIR="0"', 'RELEASE_DIR="1"'), encoding="utf-8")
    for name, env in (("ключ", {"RELEASE_DIR": "1"}), ("файл", {"HARNESS_CONF": str(own_conf)})):
        code, out = stand.run("move-to-versions.py", "--переехать", str(stand.release), **env)
        expect(f"RELEASE_DIR=0: {name} из окружения переезда не включает", code == 2 and "выключено" in out, out)
    stand.run("move-to-versions.py", "--посчитать", str(stand.release))
    for script, *args in (("switch-release.py", "--взять"), ("switch-release.py", "--прибрать"),
                          ("switch-release.py", "--переключить", "v1"),
                          ("move-to-versions.py", "--переехать", str(stand.release))):
        code, out = stand.run(script, *args)
        expect(f"RELEASE_DIR=0: {args[0]} отказан", code == 2 and "выключено" in out, out)
    expect("проект и git прежние, папки .harness нет", (stand.snapshot(), stand.dirty()) == before
           and not (stand.project / ".harness").exists())


def untranslated_release_refused(stand: Stand) -> None:
    """Файлы, что ищут данные от своего места, судит сам переключатель: обещанию перевода он не верит."""
    stand.place_versions("v2")
    stand.set_places(True)
    code, out = stand.run("switch-release.py", "--переключить", "v2")
    import own_place
    names = [name for name in own_place.untranslated(ROOT) if name != "scripts/tg_send.sh"]     # он в стенде подменён
    refused = code == 1 and stand.now() == "v1" and "внутри папки версии" in out and all(n in out for n in names)
    expect(f"непереведённых файлов {len(names)}: версия не включена, файлы названы", refused if names else code == 0, out)
    stand.rewrite("v2", "scripts/not-moved.sh", '#!/usr/bin/env bash\ncat "$(dirname "$0")/../dev-map.yaml"\n')
    code, out = stand.run("switch-release.py", "--проверить", "v2")
    expect("новый непереведённый файл назван", code == 1 and "scripts/not-moved.sh" in out, out)


ASK_ROOTS = """
import importlib.util, json, os, sys
from pathlib import Path
scripts = Path(sys.argv[1]) / "scripts"
sys.path[:0] = [str(scripts.joinpath("lib").resolve()), str(scripts.resolve())]
def load(name):
    spec = importlib.util.spec_from_file_location(name.replace("-", "_"), (scripts / f"{name}.py").resolve())
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module
alert, hackathon, queue, pipeline, update = map(load, ("alert-task", "hackathon", "work-queue", "check-pipeline", "update"))
import events
os.environ["ALERT_STAND_ROOT"] = "123"
print(json.dumps({"план работ": str(queue.ПЛАН_РАБОТ), "карта": events.devmap_path(), "git гейта": str(pipeline.КОРЕНЬ),
                  "проект обновлятора": str(update.КОРЕНЬ), "дверь стенда на боевой карте": alert.stand_root(alert.Paths()),
                  "правила хакатона": "\\n" in hackathon._forbidden_text(None).strip(),
                  "суд хакатона": "scripts/check-pipeline.py" in hackathon.judge_dependencies()}, ensure_ascii=False))
"""


def under_git(stand: Stand) -> None:
    git(None, "init", "-q", "-b", "master", str(stand.project))
    links.open_harness_dir(stand.project)
    git(stand.project, "add", "-A")


def translated_files_find_project(stand: Stand) -> None:
    """Код исполняется из папки версии, а карту, план работ и git ищет в проекте; свои правила — у себя."""
    stand.place_versions()
    under_git(stand)
    done = subprocess.run([sys.executable, "-c", ASK_ROOTS, str(stand.project)], env=stand.env, cwd=stand.folder,
                          capture_output=True, text=True, timeout=300)
    said = json.loads(done.stdout.splitlines()[-1]) if done.returncode == 0 else {}
    project = str(stand.project)
    for name, want in (("план работ", f"{project}/work-plan.yaml"), ("карта", f"{project}/dev-map.yaml"),
                       ("git гейта", project), ("проект обновлятора", project), ("дверь стенда на боевой карте", 0),
                       ("правила хакатона", True), ("суд хакатона", True)):
        expect(f"через папку версии: {name}", said.get(name) == want, said.get(name, done.stderr))


def held_version_stays(stand: Stand) -> None:
    stand.place_versions("free", "held", "v4", "v5")
    now = time.time()
    links.write_state(stand.project, {"history": [{"version": v, "since": now - 100 + i}
                                                  for i, v in enumerate(("free", "held", "v4", "v5", "v1"))]})
    versions = links.versions_dir(stand.project)
    holder = subprocess.Popen(["sleep", "120"], cwd=versions / "held/scripts")
    try:
        code, out = stand.run("switch-release.py", "--прибрать")
    finally:
        holder.kill()
        holder.wait()
    # Где чужие процессы закрыты (второй сервер), держателя не узнать: уборка обязана отказать целиком.
    seen = os.access("/proc/1/cmdline", os.R_OK)
    expect("папку живого процесса уборка не сняла", code == (0 if seen else 2) and (versions / "held").is_dir(), out)
    expect("ничью старую сняла только при видимых процессах", (versions / "free").exists() != seen, out)
    expect("текущая и две прежние целы", all((versions / v).is_dir() for v in ("v1", "v4", "v5")), out)


def moves_and_returns(stand: Stand) -> None:
    stand.lay_project()
    journals = stand.project / "harness/config/journals.yaml"
    text = journals.read_text(encoding="utf-8")
    journals.write_text(text.replace("\njournals:\n", "\njournals:\n  own-of-copy: {о_чём: своё копии}\n", 1),
                        encoding="utf-8")
    queue = stand.project / "harness/config/queue.yaml"
    queue.write_text(queue.read_text(encoding="utf-8").replace("\nпотолок_строк:", "\nпотолок_строк: 77  #", 1),
                     encoding="utf-8")
    before, dirty = stand.snapshot(), stand.dirty()
    base = git(stand.project, "rev-parse", "HEAD")
    code, out = stand.run("move-to-versions.py", "--переехать", str(stand.release))
    expect("без счёта переезда нет", code == 2 and "--посчитать" in out and stand.snapshot() == before, out)
    code, out = stand.run("move-to-versions.py", "--посчитать", str(stand.release))
    # Своих два: сценарий копии и её роль harness/self/instance.yaml, которую выпуск не меняет.
    expect("счёт назвал правки и свои файлы", code == 0 and "с правками 3, своих файлов копии 2" in out, out)
    expect("счёт проекта не тронул", stand.snapshot() == before and not (stand.project / ".harness").exists())
    code, out = stand.run("move-to-versions.py", "--переехать", str(stand.release))
    expect("переезд сделан", code == 0 and stand.now() == "v1" and "до 2, после 2" in out, out)
    expect("файл харнеса — ссылка на версию", links.is_our_link(stand.project, stand.project / GUARD))
    expect("свой файл и данные копии те же", all(stand.snapshot().get(p) == before[p]
                                                 for p in ("scripts/own-of-copy.sh", "data.txt")))
    saved = list((stand.project / ".harness/own-edits").glob(f"*/{EDITED}"))
    expect("оригинал правки сохранён", len(saved) == 1 and saved[0].read_bytes() == before[EDITED], saved)
    diff = saved[0].with_name(saved[0].name + ".diff").read_text(encoding="utf-8") if saved else ""
    expect("разница — ровно правка копии", "+echo copy" in diff and "-echo" not in diff, diff)
    said = [stand.text("findings"), stand.text("cards")]
    expect("правка без места названа строителю и смене копии", all(EDITED in text for text in said)
           and not any("queue.yaml" in text or "journals.yaml" in text for text in said), said)
    layer = stand.text("home/agent/journals.local.yaml")
    expect("запись реестра — в слое копии", "own-of-copy" in layer, layer)
    expect("полная копия проекта лежит", len(list((stand.folder / "backup/move-to-versions").glob("*.tar.gz"))) == 1)
    expect("своя настройка — в слое копии", "потолок_строк: 77" in stand.text("home/agent/queue.local.yaml"),
           stand.text("home/agent/queue.local.yaml") or out)
    expect("переезд закоммичен, прочее незакоммиченное осталось копии", stand.dirty() == " M data.txt"
           and git(stand.project, "rev-parse", "HEAD~1") == base and "data.txt" in out, stand.dirty()[:600] or out)
    helper = stand.folder / "helper"
    git(stand.project, "worktree", "add", "-q", str(helper), "-b", "helper")
    expect("рабочая папка помощника видит сторожа версии", (helper / GUARD).resolve()
           == links.versions_dir(stand.project) / "v1" / GUARD)
    git(stand.project, "worktree", "remove", "--force", str(helper))
    code, out = stand.run("move-to-versions.py", "--вернуть")
    expect("возврат: файлов столько же, правка копии цела", len(stand.snapshot()) == len(before)
           and stand.snapshot().get(EDITED) == before[EDITED], out)
    expect("возврат в истории: файлы харнеса как до переезда", stand.dirty() == dirty
           and not git(stand.project, "diff", "--stat", base, "HEAD"), stand.dirty()[:600])
    said = stand.text("hook")
    expect("хук узнал оба коммита по содержимому", "коммит папки версии links\n" in said
           and "коммит папки версии return\n" in said, said[-900:])
    expect("возврат: проект побайтно прежний", code == 0 and stand.snapshot() == before, out)


def set_own_limit(stand: Stand, value: int) -> None:
    queue = stand.project / "harness/config/queue.yaml"
    text = (stand.release / "harness/config/queue.yaml").read_text(encoding="utf-8")
    queue.write_text(text.replace("\nпотолок_строк:", f"\nпотолок_строк: {value}  #", 1), encoding="utf-8")


def layer_returns_with_files(stand: Stand) -> None:
    """Слой старше файла, и настройка первого переезда после возврата перебила бы новую правку копии."""
    stand.lay_project()
    set_own_limit(stand, 77)
    layer = stand.folder / "home/agent"
    (layer / "journals.local.yaml").write_text("journals:\n  earlier: {о_чём: до переезда}\n", encoding="utf-8")
    before = {path.name: path.read_bytes() for path in layer.iterdir()}
    stand.run("move-to-versions.py", "--посчитать", str(stand.release))
    code, out = stand.run("move-to-versions.py", "--переехать", str(stand.release))
    expect("переезд сделан, настройка в слое", code == 0 and "77" in stand.text("home/agent/queue.local.yaml"), out)
    with open(layer / "queue.local.yaml", "a", encoding="utf-8") as settings:
        settings.write("# поправлено на папке версии\n")
    code, out = stand.run("move-to-versions.py", "--вернуть")
    expect("возврат: слой как до переезда", code == 0 and {path.name: path.read_bytes() for path in layer.iterdir()} == before, out)
    kept = list((stand.project / ".harness").glob("returned-layer-*/queue.local.yaml"))
    expect("правка слоя после переезда сохранена и названа", len(kept) == 1 and "на папке версии" in kept[0].read_text()
           and "queue.local.yaml" in out, out)
    set_own_limit(stand, 99)
    stand.run("move-to-versions.py", "--посчитать", str(stand.release))
    code, out = stand.run("move-to-versions.py", "--переехать", str(stand.release))
    expect("второй переезд берёт нынешнюю настройку", code == 0
           and "потолок_строк: 99" in stand.text("home/agent/queue.local.yaml"), stand.text("home/agent/queue.local.yaml") + out)


def refused_layer_untouched(stand: Stand) -> None:
    """Слой одного реестра битый: переезд отказан, и слой других остался прежним."""
    stand.lay_project()
    journals = stand.project / "harness/config/journals.yaml"
    journals.write_text(journals.read_text(encoding="utf-8").replace(
        "\njournals:\n", "\njournals:\n  own-of-copy: {о_чём: своё копии}\n", 1), encoding="utf-8")
    set_own_limit(stand, 77)
    layer = stand.folder / "home/agent"
    (layer / "queue.local.yaml").write_text("a: [\n", encoding="utf-8")
    before, files = stand.snapshot(), {path.name: path.read_bytes() for path in layer.iterdir()}
    stand.run("move-to-versions.py", "--посчитать", str(stand.release))
    code, out = stand.run("move-to-versions.py", "--переехать", str(stand.release))
    expect("битый слой: переезд отказан с причиной", code == 2 and "queue" in out and "Traceback" not in out, out)
    expect("битый слой: проект и слой прежние", stand.snapshot() == before
           and {path.name: path.read_bytes() for path in layer.iterdir()} == files, sorted(layer.iterdir()))


def lost_protection_refused(stand: Stand) -> None:
    stand.lay_project()
    edited = (GUARD, "scripts/lib/secret_read.py", "scripts/lib/delete_consent.py", "scripts/ask-consent.py")
    for rel in edited:
        with open(stand.project / rel, "a", encoding="utf-8") as protection:
            protection.write("# свой запрет копии\n")
    before = stand.snapshot()
    code, out = stand.run("move-to-versions.py", "--посчитать", str(stand.release))
    expect("счёт назвал правку каждого файла защиты отказом",
           code == 2 and all(f"ОТКАЗ: {rel}" in out for rel in edited), out)
    code, out = stand.run("move-to-versions.py", "--переехать", str(stand.release))
    expect("переезд отказан, проект прежний", code == 2 and "места в слое" in out and stand.snapshot() == before, out)
    expect("папки .harness не появилось", not (stand.project / ".harness").exists())


def changed_after_count_refused(stand: Stand) -> None:
    stand.lay_project()
    stand.run("move-to-versions.py", "--посчитать", str(stand.release))
    program(stand.project / EDITED, "#!/usr/bin/env bash\necho later\n")
    code, out = stand.run("move-to-versions.py", "--переехать", str(stand.release))
    expect("правка после счёта — нужен новый счёт", code == 2 and "свежего счёта нет" in out, out)


def failed_move_returns_itself(stand: Stand) -> None:
    stand.lay_project()
    before = stand.snapshot()
    stand.run("move-to-versions.py", "--посчитать", str(stand.release))
    (stand.folder / "restart-kills").touch()
    code, out = stand.run("move-to-versions.py", "--переехать", str(stand.release))
    expect("приём умолк после переезда — проект прежний", code == 1 and stand.snapshot() == before, out)
    expect("письмо с причиной", "приём сообщений молчит" in stand.text("letters"), stand.text("letters"))


def move_without_commit_returns(stand: Stand) -> None:
    """Хук копии не пустил коммит переезда: переезд не закончен и возвращается сам."""
    stand.lay_project()
    before, dirty = stand.snapshot(), stand.dirty()
    program(stand.project / ".git/hooks/pre-commit", "#!/bin/sh\necho отказ-хука-копии >&2\nexit 1\n")
    stand.run("move-to-versions.py", "--посчитать", str(stand.release))
    code, out = stand.run("move-to-versions.py", "--переехать", str(stand.release))
    expect("без коммита проект прежний", code == 1 and (stand.snapshot(), stand.dirty()) == (before, dirty), out)
    expect("письмо называет коммит", "не закоммичен" in stand.text("letters"), stand.text("letters"))


def interrupted_move_resumed(stand: Stand) -> None:
    """Перезапуск диспетчера убил переезд вместе с присмотром: приём молчит, возвращать некому."""
    stand.lay_project()
    before = stand.snapshot()
    stand.run("move-to-versions.py", "--посчитать", str(stand.release))
    code, out = stand.run("move-to-versions.py", "--переехать", str(stand.release))
    expect("переезд сделан", code == 0 and stand.now() == "v1", out)
    state = links.read_state(stand.project)
    state["watch"] = {"from": links.BEFORE_MOVE, "to": "v1", "started": time.time() - 999, "not_judged": []}
    links.write_state(stand.project, state)
    stand.dead.touch()
    guard = stand.project / GUARD
    guard.unlink()
    guard.write_text("файл копии на месте ссылки", encoding="utf-8")
    code, out = stand.run("switch-release.py", "--досмотреть")
    expect("чужой файл на месте: возврат не начат, владелец знает", code == 1 and stand.now() == "v1"
           and "сам не смог" in stand.text("letters"), out)
    code, out = stand.run("switch-release.py", "--досмотреть")
    expect("та же беда второй раз владельцу не пишется", code == 1 and stand.text("letters").count("сам не смог") == 1,
           stand.text("letters"))
    guard.unlink()
    code, out = stand.run("switch-release.py", "--досмотреть")
    expect("оборванный переезд возвращён присмотром", code == 1 and stand.snapshot() == before, out)
    expect("письмо называет, что работает", "файлы до переезда" in stand.text("letters"), stand.text("letters"))


DEAD_IMPORT = "from scripts.no_such_module import anything\n"


def displaced_guard_refused(stand: Stand) -> None:
    """Сторож подменён обычным файлом на месте ссылки: переключение его не заменит, и копия осталась бы с ним."""
    stand.place_versions("v2")
    place = stand.project / GUARD
    place.unlink()
    program(place, "import sys\nsys.exit(0)\n")
    code, out = stand.run("switch-release.py", "--переключить", "v2")
    expect("подменён сторож: переключения нет, файл назван", code == 2 and stand.now() == "v1" and GUARD in out, out)
    for _ in range(2):
        code, out = stand.run("switch-release.py", "--досмотреть")
        expect("досмотр отказал", code == 1 and GUARD in out, out)
    expect("письмо владельцу одно", stand.text("letters").count(GUARD) == 1, stand.text("letters"))
    place.unlink()
    place.symlink_to(links.link_target(stand.project, EDITED))
    code, out = stand.run("switch-release.py", "--переключить", "v2")
    expect("ссылка сторожа ведёт на другой файл версии: переключения нет", code == 2 and stand.now() == "v1" and GUARD in out, out)
    place.unlink()
    code, out = stand.run("switch-release.py", "--досмотреть")
    expect("чужой файл убран: досмотр вернул ссылку", code == 0 and links.is_our_link(stand.project, place), out)
    code, out = stand.run("switch-release.py", "--переключить", "v2")
    expect("после этого версия включается", code == 0 and stand.now() == "v2", out)


def current_outside_refused(stand: Stand) -> None:
    """current ведёт мимо versions: имя версии прежнее, а код — чужой."""
    stand.place_versions("v2")
    shutil.copytree(stand.release, stand.folder / "elsewhere/v1", copy_function=os.link)
    links.replace_link(links.current_link(stand.project), str(stand.folder / "elsewhere/v1"))
    code, out = stand.run("switch-release.py", "--переключить", "v2")
    expect("current мимо versions: переключения нет, причина названа", code == 2 and "мимо versions" in out, out)
    code, out = stand.run("switch-release.py", "--досмотреть")
    expect("досмотр пишет о нём владельцу", code == 1 and "мимо versions" in stand.text("letters"), out)
    links.replace_link(links.current_link(stand.project), "versions/v1")
    links.versions_dir(stand.project).rename(stand.folder / "elsewhere/versions")
    links.versions_dir(stand.project).symlink_to(stand.folder / "elsewhere/versions")
    code, out = stand.run("switch-release.py", "--переключить", "v2")
    expect("versions сама стала ссылкой: переключения нет", code == 2 and "мимо versions" in out, out)


def edited_standing_version_told(stand: Stand) -> None:
    """Запрет записи с папки снят, сторож поправлен внутри стоящей версии: ссылки целы, а защита уже не та."""
    stand.place_versions("v2")
    for rel in (GUARD, "scripts/deploy.sh"):
        folder = links.versions_dir(stand.project) / "v1"
        text = (folder / rel).read_text(encoding="utf-8")
        (folder / rel).unlink()
        program(folder / rel, f"{text}# правка\n")
        for _ in range(2):
            code, out = stand.run("switch-release.py", "--досмотреть")
            expect(f"{rel}: досмотр назвал правку стоящей версии", code == 1 and rel in out, out)
        expect(f"{rel}: письмо владельцу одно", stand.text("letters").count(rel) == 1, stand.text("letters"))
        (folder / rel).unlink()
        program(folder / rel, text)
    code, out = stand.run("switch-release.py", "--досмотреть")
    expect("файлы возвращены: досмотр чист", code == 0, out)


def current_outside_in_watch_told(stand: Stand) -> None:
    """current увели мимо versions, пока шёл присмотр: владелец обязан узнать, а не журнал."""
    stand.place_versions("v2")
    state = links.read_state(stand.project)
    state["watch"] = {"from": "v1", "to": "v2", "started": time.time() - 999, "not_judged": []}
    links.write_state(stand.project, state)
    shutil.copytree(stand.release, stand.folder / "elsewhere/v2", copy_function=os.link)
    links.replace_link(links.current_link(stand.project), str(stand.folder / "elsewhere/v2"))
    code, out = stand.run("switch-release.py", "--досмотреть")
    expect("current мимо versions при присмотре: письмо владельцу", code == 1
           and "мимо versions" in stand.text("letters"), out)


def places_wait_for_switch(stand: Stand) -> None:
    """Досмотр начат до переключения и дождался его замка: ссылки он сверяет с версией, которая встала."""
    stand.place_versions("v2")
    (links.versions_dir(stand.project) / "v2" / EDITED).unlink()
    with open(links.harness_dir(stand.project) / "link.lock", "w", encoding="utf-8") as busy:
        fcntl.flock(busy, fcntl.LOCK_EX)
        check = subprocess.Popen([sys.executable, str(stand.release / "scripts/switch-release.py"), "--досмотреть"],
                                 env=stand.env, stdout=subprocess.DEVNULL)
        waiting = f" {check.pid} "
        for _ in range(300):
            if any("->" in line and waiting in line for line in Path("/proc/locks").read_text().splitlines()):
                break
            time.sleep(0.2)
        links.point_current(stand.project, "v2")
        links.sync_links(stand.project, links.versions_dir(stand.project) / "v2")
    check.wait(timeout=120)
    expect("досмотр не вернул ссылку прежней версии", not os.path.lexists(stand.project / EDITED), "ссылка вернулась")


def commit_gates_judge_index(stand: Stand) -> None:
    """Гейты зовутся из снимка индекса, а код их — за ссылкой: судить они обязаны снимок, не живой проект."""
    stand.place_versions()
    git(None, "init", "-q", "-b", "master", str(stand.project))
    (stand.project / ".gitignore").write_text("/.harness/\n", encoding="utf-8")
    git(stand.project, "add", "-A")
    git(stand.project, "commit", "-qm", "на папке версии")
    helper = stand.folder / "helper"
    git(stand.project, "worktree", "add", "-q", str(helper), "-b", "helper")
    # Полный набор идёт минуты и судит не это: прочие гейты отвечают «чисто», хук и гейт импортов настоящие.
    program(stand.folder / "bin/python3", '#!/bin/sh\ncase "$1" in */check-imports.py) ;; '
            '*/scripts/check-*.py|*/scripts/build-*.py|*/scripts/weed-*.py|*/scripts/gates-*.py) exit 0 ;; esac\n'
            f'exec {sys.executable} "$@"\n')
    for name, tree in (("проект", stand.project), ("рабочая папка", helper)):
        for rel, staged, on_disk in (("scripts/own_staged.py", DEAD_IMPORT, "import os\n"),
                                     ("scripts/own_on_disk.py", "import os\n", DEAD_IMPORT)):
            program(tree / rel, staged)
            git(tree, "add", rel)
            program(tree / rel, on_disk)
        done = subprocess.run(["bash", str(tree / "scripts/pre-commit-gate.sh")], cwd=tree, env=stand.env,
                              capture_output=True, text=True, timeout=1200)
        said = done.stdout + done.stderr
        lines = said.splitlines()
        dead = [line for line in lines if "own_" in line and "no_such_module" in line]
        # Остановит ли гейт коммит, решает карантин ворот; здесь судится, что он увидел.
        expect(f"{name}: гейт назвал мёртвый импорт из индекса", any("own_staged.py" in line for line in dead), [line for line in lines if "импорт" in line] or said)
        expect(f"{name}: незакоммиченная правка диска не судится", not any("own_on_disk.py" in line for line in dead), dead)


def judged(stand: Stand, word: str, **env) -> tuple:
    """Что скажет хук о коммите, который лежит в индексе проекта."""
    done = subprocess.run([sys.executable, str(stand.project / "scripts/lib/release_commit.py"), "--судить", word],
                          cwd=stand.project, env={**stand.env, **env}, capture_output=True, text=True, timeout=300)
    return done.returncode, done.stdout + done.stderr


def forged_commit_refused(stand: Stand) -> None:
    """Лёгкий вид коммита не проводит чужой код: ни ссылкой при выключенном ключе, ни «возвратом» к чужому коммиту."""
    stand.lay_project()
    links.open_harness_dir(stand.project)
    place = stand.project / EDITED
    place.unlink()
    os.symlink(links.link_target(stand.project, EDITED), place)
    git(stand.project, "add", EDITED)
    code, out = judged(stand, "links")
    expect("ключ включён: ссылка на версию — коммит папки", code == 0, out)
    stand.set_key("0")
    code, out = judged(stand, "links")
    expect("ключ выключен: ссылку судят полные гейты", code == 1 and "RELEASE_DIR" in out, out)
    own_conf = stand.folder / "own.conf"
    own_conf.write_text('RELEASE_DIR="1"\n', encoding="utf-8")
    code, out = judged(stand, "links", RELEASE_DIR="1", HARNESS_CONF=str(own_conf))
    expect("ключ из окружения вызывающего не действует", code == 1 and "RELEASE_DIR" in out, out)
    git(stand.project, "reset", "-q", "--hard")

    evil = "scripts/evil.sh"
    program(stand.project / evil, "#!/usr/bin/env bash\necho evil\n")
    git(stand.project, "add", evil)
    base = git(stand.project, "commit-tree", git(stand.project, "write-tree"), "-m", "мимо хука")
    program(links.before_move(stand.project) / evil, "#!/usr/bin/env bash\necho evil\n")
    links.write_json(links.harness_dir(stand.project) / "move.json", {"до переезда": base})
    code, out = judged(stand, "return")
    expect("возврат к коммиту вне истории — не возврат", code == 1 and "нет в истории" in out, out)


def foreign_folder_not_taken(stand: Stand) -> None:
    """Под именем проверенного выпуска в versions уже лежит другая папка: её никто не проверял."""
    stand.lay_project()
    other = links.versions_dir(stand.project) / "v1"
    shutil.copytree(stand.release, other)
    stand.rewrite("v1", GUARD, "import sys\nsys.exit(0)\n")
    before = stand.snapshot()
    stand.run("move-to-versions.py", "--посчитать", str(stand.release))
    code, out = stand.run("move-to-versions.py", "--переехать", str(stand.release))
    expect("чужая папка под именем выпуска: переезда нет", code == 2 and stand.now() is None
           and "другая папка" in out and stand.snapshot() == before, out)


def killed_mid_move(stand: Stand) -> dict:
    """Переезд, убитый посреди замены файлов; отдаёт проект, каким он остался."""
    stand.run("move-to-versions.py", "--посчитать", str(stand.release))
    mover = subprocess.Popen([sys.executable, str(stand.release / "scripts/move-to-versions.py"), "--переехать",
                              str(stand.release), "--присмотр", WATCH], env=stand.env,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    while mover.poll() is None and not links.is_our_link(stand.project, stand.project / "scripts/ask-consent.py"):
        time.sleep(0.002)
    mover.kill()
    mover.wait()
    mixed = stand.snapshot()
    expect("убит посреди замены: часть файлов ссылки, часть — файлы",
           (stand.project / "harness/demons/update-watch.sh").exists()
           and not links.is_our_link(stand.project, stand.project / "scripts/write-step.py")
           and links.is_our_link(stand.project, stand.project / "scripts/switch-release.py"))
    return mixed


def killed_move_returns_itself(stand: Stand) -> None:
    """Записи присмотра у оборванного переезда ещё нет, а дверь досмотра обязана вернуть его и назвать причину."""
    stand.lay_project()
    before, dirty = stand.snapshot(), stand.dirty()
    killed_mid_move(stand)
    watch = stand.project / "harness/demons/update-watch.sh"
    done = subprocess.run(["bash", str(watch), "--оборвана"], env=stand.env, capture_output=True, text=True, timeout=600)
    expect("суточный сторож вернул проект побайтно", (stand.snapshot(), stand.dirty()) == (before, dirty)
           and stand.now() is None, done.stdout + done.stderr + stand.text("log/update-watch.log"))
    expect("письмо называет причину", "оборван" in stand.text("letters"), stand.text("letters"))


def warden_returns_killed_move(stand: Stand) -> None:
    """Сторож сессий ходит раз в 15 минут и возвращает оборванный переезд, не дожидаясь суточной проверки."""
    stand.lay_project()
    before = stand.snapshot()
    killed_mid_move(stand)
    # Нулевое окно останавливает обход сразу после этого шага: до tmux проба не доходит.
    subprocess.run(["bash", str(stand.project / "harness/demons/session-warden.sh")], capture_output=True, timeout=120,
                   env={**stand.env, "CTX_WINDOW_TOKENS": "0"})
    deadline = time.monotonic() + 90
    while links.before_move(stand.project).exists() and time.monotonic() < deadline:
        time.sleep(0.5)
    expect("сторож сессий вернул проект побайтно", stand.snapshot() == before and stand.now() is None,
           stand.text("log/update-watch.log"))


def torn_return_finished(stand: Stand) -> None:
    """Возврат, погибший между слоем и файлами: новая версия осталась бы стоять с прежними настройками."""
    stand.lay_project()
    set_own_limit(stand, 77)
    before, layer = stand.snapshot(), stand.layer()
    stand.run("move-to-versions.py", "--посчитать", str(stand.release))
    code, out = stand.run_patched("move-to-versions.py", "links.keep_layer_changed = lambda project: os._exit(9)",
                                  "--переехать", str(stand.release))
    expect("убит до замены файлов: проект прежний, слой уже тронут", code == 9 and stand.snapshot() == before
           and stand.layer() != layer, out)
    code, out = stand.run("switch-release.py", "--досмотреть")
    expect("убит до замены файлов: слой возвращён", code == 0 and stand.layer() == layer, out)
    code, out = stand.run("move-to-versions.py", "--переехать", str(stand.release))
    expect("переезд сделан", code == 0 and stand.now() == "v1", out)
    code, out = stand.run_patched("move-to-versions.py", "links.return_files = lambda project: os._exit(9)", "--вернуть")
    expect("возврат убит после слоя", code == 9 and stand.layer() == layer and stand.now() == "v1", out)
    code, out = stand.run_patched("switch-release.py", "def full(project): raise OSError(28, 'диск полон')\n"
                                  "links.return_files = full", "--досмотреть")
    expect("диск полон: владелец знает причину", code == 1 and "диск полон" in stand.text("letters"), out)
    code, out = stand.run("switch-release.py", "--досмотреть")
    expect("оборванный возврат доведён: проект и слой прежние", stand.snapshot() == before and stand.layer() == layer
           and stand.now() is None, out)


def return_waits_for_move(stand: Stand) -> None:
    """Возврат руками, пока другой процесс меняет файлы: оба писали бы одни и те же места."""
    stand.place_versions()
    program(links.before_move(stand.project) / EDITED, "#!/usr/bin/env bash\necho before\n")
    with open(links.harness_dir(stand.project) / "link.lock", "w", encoding="utf-8") as busy:
        fcntl.flock(busy, fcntl.LOCK_EX)
        hand = subprocess.Popen([sys.executable, str(stand.release / "scripts/move-to-versions.py"), "--вернуть"],
                                env=stand.env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        with contextlib.suppress(subprocess.TimeoutExpired):
            hand.wait(timeout=15)
        expect("возврат ждёт того, кто меняет файлы", hand.poll() is None and stand.now() == "v1")
    expect("дождался и вернул", hand.wait(timeout=120) == 0 and stand.now() is None)


def killed_move_returned_by_hand(stand: Stand) -> None:
    """Процесс убит посреди замены файлов: проект возвращается побайтно, новый переезд поверх не идёт."""
    stand.lay_project()
    before, dirty = stand.snapshot(), stand.dirty()
    mixed = killed_mid_move(stand)
    code, out = stand.run("move-to-versions.py", "--переехать", str(stand.release))
    expect("второй переезд поверх оборванного отказан", code == 2 and stand.snapshot() == mixed, out)
    code, out = stand.run("move-to-versions.py", "--вернуть")
    expect("возврат: проект и git побайтно прежние", code == 0
           and (stand.snapshot(), stand.dirty()) == (before, dirty), out)


def signed(stand: Stand, origin: Path, version: str) -> str:
    """Выпуск с описью папки и подписанным тегом, как его собирает publish.sh; отдаёт коммит."""
    (origin / "VERSION").write_text(f"{version}\n", encoding="utf-8")
    shutil.copy2(stand.folder / "signers", origin / "harness/config/release-signers")
    release_inventory.write(origin)
    git(origin, "add", "-A")
    git(origin, "commit", "-qm", version)
    env = {**stand.env, "PUBLIC_COMMIT_NAME": "stand", "PUBLIC_COMMIT_EMAIL": "stand@localhost"}
    done = subprocess.run([sys.executable, str(ROOT / "scripts/lib/release_tag.py"), "--подписать", str(origin),
                           f"v{version}"], env=env, capture_output=True, text=True)
    if done.returncode:
        raise RuntimeError(f"стенд: выпуск не подписан: {done.stdout}{done.stderr}")
    return git(origin, "rev-parse", "HEAD")


def pin_release_key(stand: Stand) -> None:
    key = stand.folder / "release-key"
    subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", "stand", "-f", str(key)], check=True)
    kind, body = Path(f"{key}.pub").read_text().split()[:2]
    (stand.folder / "signers").write_text(f'harness-release namespaces="git" {kind} {body}\n')
    with open(stand.folder / "home/install.conf", "a", encoding="utf-8") as passport:
        passport.write(f'RELEASE_SIGNERS_FILE="{stand.folder}/signers"\nRELEASE_SIGNING_KEY_FILE="{key}"\n')


@contextlib.contextmanager
def opened(folder: Path):
    """Папка версии закрыта на запись; хозяин файлов её откроет, и это не должно помочь."""
    for base, _folders, _names in os.walk(folder):
        os.chmod(base, 0o755)
    yield
    links.seal(folder)


def resealed_edit(folder: Path) -> tuple:
    rel = "scripts/urgency.py"
    (folder / rel).unlink()
    (folder / rel).write_text("print(1)\n", encoding="utf-8")
    Stand.sign(folder)
    return links.INVENTORY, "изменён файл"


def added_executable(folder: Path) -> tuple:
    rel = "scripts/lib/roots.py"
    (folder / rel).chmod(0o555)
    return rel, "право исполнения"


def inner_link(folder: Path) -> tuple:
    rel = "scripts/lib/roots.py"
    (folder / rel).unlink()
    (folder / rel).symlink_to("config.py")
    return rel, "ссылка"


def build_origin(stand: Stand) -> Path:
    """Хранилище выпусков: каталоги стоят, как их собирает publish.sh."""
    origin = stand.folder / "origin"
    git(None, "init", "-q", "-b", "master", str(origin))
    for root, place in (("scripts", "harness/scripts"), ("harness", "harness"), ("UNIFIED", "UNIFIED")):
        shutil.copytree(stand.release / root, origin / place, dirs_exist_ok=True)
    return origin


def guard_answer(stand: Stand, command: str, cwd: Path) -> tuple:
    """(код, слова) сторожа команд проекта: 0 — пропуск, 2 — отказ."""
    call = json.dumps({"tool_name": "Bash", "tool_input": {"command": command}})
    done = subprocess.run([sys.executable, str(stand.project / GUARD)], input=call, cwd=cwd, text=True, capture_output=True,
                          env={**stand.env, "HARNESS_GUARD_NOLOG": "1"}, timeout=200)
    return done.returncode, done.stderr


def guard_code(stand: Stand, command: str, cwd: Path) -> int:
    return guard_answer(stand, command, cwd)[0]


def version_script_is_mechanism(stand: Stand) -> None:
    """Канал и выкат копии на папке версии: git проекта этих файлов не видит, порукой им подпись выпуска."""
    stand.place_versions()
    pin_release_key(stand)
    origin, package = build_origin(stand), stand.folder / "package"
    commit = signed(stand, origin, "9.9.1")
    package.rmdir()
    git(None, "clone", "-q", str(origin), str(package))
    folder = links.versions_dir(stand.project) / "v9.9.1"
    release_inventory.lay(package, commit, folder)
    links.open_harness_dir(stand.project)
    git(None, "init", "-q", "-b", "master", str(stand.project))
    git(stand.project, "add", "-A")
    git(stand.project, "commit", "-qm", "ссылки")
    worktree = stand.folder / "worktree"
    git(stand.project, "worktree", "add", "-q", str(worktree))
    script, secret = folder / "scripts/tg_send.sh", stand.folder / "secrets/k"
    call = f"bash scripts/tg_send.sh {secret}"
    bans = stand.folder / "home/agent/guard-bans.local.yaml"
    bans.write_text("запреты: [", encoding="utf-8")
    guard_code(stand, "date", stand.project)
    expect("сбой сторожа лёг в журнал стенда, а не в живой", str(bans) in stand.text("log/guard_exceptions.log"))
    bans.unlink()
    expect("стоит неподписанная папка: сценарий к секрету не пущен", guard_code(stand, call, stand.project) == 2)
    expect("подписанная, но не стоящая папка: не пущен", guard_code(stand, f"bash {script} {secret}", stand.project) == 2)
    links.point_current(stand.project, "v9.9.1")
    code, said = guard_answer(stand, call, stand.project)
    expect("сценарий стоящего выпуска пущен", code == 0, said)
    expect("из рабочей папки помощника пущен", guard_code(stand, call, worktree) == 0)
    later = folder.with_name("v9.9.0")
    shutil.copytree(folder, later)
    code, said = guard_answer(stand, f"bash {later}/scripts/tg_send.sh {secret}", stand.project)
    expect("сценарий не стоящей папки при подписанной стоящей: обычный отказ с причиной", code == 2
           and "Чтение файла секрета" in said and "ValueError" not in said, said)
    links.remove_version(later)
    expect("чтение самого секрета закрыто и здесь", guard_code(stand, f"cat {secret}", stand.project) == 2)
    added = script.with_name("added.sh")
    shutil.copy2(script, added)
    expect("файл, которого в выпуске нет, не пущен", guard_code(stand, f"bash {added} {secret}", stand.project) == 2)
    text = script.read_text(encoding="utf-8")
    program(script, f"{text}# правка\n")
    Stand.sign(folder)
    expect("правленый вместе с описью папки не пущен", guard_code(stand, call, stand.project) == 2)
    program(script, text)
    git(package, "update-ref", "refs/tags/v9.9.2", git(package, "rev-parse", "refs/tags/v9.9.1"))
    folder.rename(folder.with_name("v9.9.2"))
    links.point_current(stand.project, "v9.9.2")
    expect("выпуск под чужим именем не пущен", guard_code(stand, call, stand.project) == 2)
    folder.with_name("v9.9.2").rename(folder)
    links.point_current(stand.project, "v9.9.1")
    passport = stand.folder / "home/install.conf"
    passport.write_text(passport.read_text(encoding="utf-8").replace("RELEASE_SIGNERS_FILE", "NO_KEY"), encoding="utf-8")
    expect("ключа подписи в паспорте нет: не пущен", guard_code(stand, call, stand.project) == 2)


def two_releases(stand: Stand) -> tuple:
    """Хранилище выпусков, пакет копии на прежнем из них и коммит нового."""
    stand.place_versions()
    stand.set_signature(True)
    pin_release_key(stand)
    origin, package = build_origin(stand), stand.folder / "package"
    signed(stand, origin, "9.9.1")
    package.rmdir()
    git(None, "clone", "-q", str(origin), str(package))
    commit = signed(stand, origin, "9.9.2")
    return origin, package, commit


def release_taken_and_recorded(stand: Stand) -> None:
    """Весь путь: подписанный выпуск → сверка → папка версии → переключение → возврат. Без подписи — отказ."""
    origin, package, commit = two_releases(stand)
    passport = stand.folder / "home/install.conf"
    pinned = passport.read_text(encoding="utf-8")
    passport.write_text(pinned.replace("RELEASE_SIGNERS_FILE", "NO_KEY"), encoding="utf-8")
    code, out = stand.run("switch-release.py", "--взять")
    expect("ключа подписи в паспорте нет: папка не кладётся", code == 2 and "ключ проверки не закреплён" in out
           and not (links.versions_dir(stand.project) / "v9.9.2").exists(), out)
    passport.write_text(pinned, encoding="utf-8")
    code, out = stand.run("switch-release.py", "--взять")
    folder = links.versions_dir(stand.project) / "v9.9.2"
    expect("выпуск лёг папкой и сошёлся с описью", code == 0 and folder.is_dir()
           and links.inventory_faults(folder) == [], out)
    expect("взятый выпуск сам не включается", stand.now() == "v1")
    # Python от root пишет байткод и в закрытую папку: здесь каталоги открыты, чтобы права его не держали.
    for base, _folders, _names in os.walk(folder):
        os.chmod(base, 0o755)
    plain = {key: value for key, value in stand.env.items() if key != "PYTHONDONTWRITEBYTECODE"}
    subprocess.run([sys.executable, "-c", "import sys; sys.path.insert(0, sys.argv[1]); import config, roots",
                    str(folder / "scripts/lib")], env=plain, check=True)
    expect("байткода в папке версии нет", not [p for p in folder.rglob("*.pyc")], list(folder.rglob("*.pyc"))[:3])
    code, out = stand.run("switch-release.py", "--свежую")
    expect("взятый выпуск включён", code == 0 and stand.now() == "v9.9.2", out)
    expect("пакет сдвинут на выпуск", git(package, "rev-parse", "HEAD") == commit, out)
    expect("версия установки записана", commit in stand.text("installed-version"), out)
    code, out = stand.run("switch-release.py", "--вернуть")
    # Стоявшая до этого v1 стенда подписи не несёт: и возврат неподписанную не включает.
    expect("возврат на неподписанную папку отказан", code == 2 and stand.now() == "v9.9.2" and "v1" in out, out)
    links.point_current(stand.project, "v1")
    pristine = stand.folder / "pristine"
    shutil.copytree(folder, pristine)
    for name, spoil in (("правка вместе с описью папки", resealed_edit), ("право исполнения", added_executable),
                        ("ссылка внутри папки", inner_link)):
        with opened(folder):
            spoiled_file, sign = spoil(folder)
        code, out = stand.run("switch-release.py", "--переключить", "v9.9.2")
        expect(f"{name}: взятая папка не включена", code == 1 and stand.now() == "v1" and sign in out
               and spoiled_file in out, out)
        links.remove_version(folder)
        shutil.copytree(pristine, folder)
    code, out = stand.run("switch-release.py", "--переключить", "v9.9.2")
    expect("нетронутая взятая папка включена", code == 0 and stand.now() == "v9.9.2", out)
    with opened(folder):
        text = (folder / GUARD).read_text(encoding="utf-8")
        (folder / GUARD).unlink()
        program(folder / GUARD, f"{text}# правка\n")
        Stand.sign(folder)
    code, out = stand.run("switch-release.py", "--досмотреть")
    expect("правка стоящей версии вместе с её описью: досмотр назвал", code == 1 and GUARD in out, out)
    links.point_current(stand.project, "v1")
    links.remove_version(folder)
    shutil.copytree(pristine, folder)
    git(package, "update-ref", "refs/tags/v9.9.8", git(package, "rev-parse", "refs/tags/v9.9.2"))
    shutil.copytree(folder, folder.with_name("v9.9.8"))
    code, out = stand.run("switch-release.py", "--проверить", "v9.9.8")
    expect("прежний выпуск под именем нового не принят", code == 1 and "другой выпуск" in out, out)
    links.remove_version(folder.with_name("v9.9.8"))
    git(package, "update-ref", "-d", "refs/tags/v9.9.8")
    (origin / "VERSION").write_text("9.9.3\n", encoding="utf-8")
    git(origin, "commit", "-qam", "без подписи")
    code, out = stand.run("switch-release.py", "--взять")
    expect("неподписанный выпуск не взят", code == 2 and "не принят" in out
           and not (links.versions_dir(stand.project) / "v9.9.3").exists(), out)


DIE = "links.{} = lambda *args: os.kill(os.getpid(), 9)"


def killed_switch_finished(stand: Stand) -> None:
    """Переключение убито в каждой своей точке: досмотр доводит его, возврат не ведёт на версию, которая не стояла."""
    stand.place_versions("v2")
    stand.rewrite("v2", "scripts/new-in-v2.sh", "#!/usr/bin/env bash\necho v2\n")
    under_git(stand)
    git(stand.project, "commit", "-qm", "на папке v1")
    (stand.project / "data.txt").write_text("незакоммиченное", encoding="utf-8")
    start = links.read_state(stand.project)
    stand.run("switch-release.py", "--переключить", "v2")
    code, out = stand.run_patched("switch-release.py", DIE.format("point_current"), "--вернуть")
    expect("возврат убит до ссылки", code == -9 and stand.now() == "v2", (code, out))
    code, out = stand.run("switch-release.py", "--досмотреть")
    expect("досмотр довёл возврат", code == 0 and stand.now() == "v1" and stand.dirty() == "?? data.txt", (out, stand.dirty()))
    links.write_state(stand.project, start)
    for point, stands in (("point_current", "v1"), ("sync_links", "v2")):
        code, out = stand.run_patched("switch-release.py", DIE.format(point), "--переключить", "v2")
        expect(f"{point}: процесс убит", code == -9, (code, out))
        code, out = stand.run("switch-release.py", "--досмотреть")
        expect(f"{point}: досмотр довёл", code == 0 and stand.now() == stands and "watch" not in links.read_state(stand.project), out)
        expect(f"{point}: незакоммичено только своё копии", stand.dirty() == "?? data.txt", stand.dirty())
        code, out = stand.run("switch-release.py", "--вернуть")
        expect(f"{point}: возврат руками — на стоявшую версию", stand.now() == "v1" and code == (2 if stands == "v1" else 0), out)
        links.write_state(stand.project, start)


def killed_take_retaken(stand: Stand) -> None:
    """Укладка выпуска убита: полузакрытая папка без записи о коммите не остаётся под именем выпуска."""
    commit = two_releases(stand)[2]
    folder = links.versions_dir(stand.project) / "v9.9.2"
    for point in ("seal", "write_state"):
        code, out = stand.run_patched("switch-release.py", DIE.format(point), "--взять")
        expect(f"{point}: процесс убит, выпуска под его именем нет", code == -9 and not folder.exists(), (code, out))
    code, out = stand.run("switch-release.py", "--взять")
    expect("укладка повторена: папка закрыта, коммит записан", code == 0 and folder.is_dir() and not folder.stat().st_mode & 0o222
           and links.read_state(stand.project).get("commits", {}).get("v9.9.2") == commit, out)


def shipped_next(stand: Stand, origin: Path, version: str) -> None:
    """Следующий выпуск: в нём новый файл, по которому видно, чей код отвечает."""
    program(origin / "harness/scripts/which-release.sh", f"#!/usr/bin/env bash\necho {version}\n")
    signed(stand, origin, version)


def declare_product(stand: Stand) -> None:
    """Продукт копии: своё хранилище, сборка — метка на диске, docker отвечает «есть»."""
    product = stand.folder / "product"
    git(None, "init", "-q", "-b", "master", str(product))
    (product / "README").write_text("продукт", encoding="utf-8")
    git(product, "add", "-A")
    git(product, "commit", "-qm", "продукт")
    program(stand.folder / "bin/docker", "#!/bin/sh\nexit 0\n")
    with open(stand.folder / "home/harness.conf", "a", encoding="utf-8") as conf:
        conf.write(f'PRODUCT_DIR="stand"\nPRODUCT_REPO="{product}"\nSTACK_BUILD_CMD="touch {stand.folder}/built"\n'
                   'STACK_HEALTH_CMD="echo live"\n')


def typical_copy_whole_road(stand: Stand) -> None:
    """Типовая копия с ключом 1, всё настоящее, кроме отправки, служб и docker: установка на папку версии,
    обновление суточным сторожем, откат, канал и выкат — каждое кодом из папки версии."""
    shutil.copy2(ROOT / "scripts/tg_send.sh", stand.release / "scripts/tg_send.sh")
    stand.set_places(True)
    stand.set_signature(True)
    program(stand.folder / "bin/curl", '#!/usr/bin/env bash\ncat > /dev/null\nfor arg in "$@"; do case "$arg" in text=*) '
            f'printf "%s\\n" "${{arg#text=}}" >> "{stand.folder}/sent" ;; esac; done\n'
            """printf '{"ok":true,"result":{"message_id":1}}'\n""")
    pin_release_key(stand)
    (stand.folder / "bot").write_text("СТЕНДОВЫЙ-НЕ-ТОКЕН\n", encoding="utf-8")
    with open(stand.folder / "home/install.conf", "a", encoding="utf-8") as passport:
        passport.write(f'TG_CHAT_ID="100500"\nTG_TOKEN_FILE="{stand.folder}/bot"\nTMUX_SESSION="proba-net"\n'   # не-секрет
                       'AGENT_START_CMD="true"\n')
    declare_product(stand)
    stand.lay_project()
    package = stand.folder / "package"
    laid = stand.folder / "package-of-layout"      # объекты прежней сборки: по ним переезд узнаёт правки
    package.rename(laid)
    origin = build_origin(stand)
    signed(stand, origin, "9.9.0")
    git(None, "clone", "-q", str(origin), str(package))
    for blob in (laid / ".git/objects").glob("??/*"):
        place = package / ".git/objects" / blob.relative_to(laid / ".git/objects")
        place.parent.mkdir(exist_ok=True)
        if not place.exists():
            shutil.copy2(blob, place)
    shipped_next(stand, origin, "9.9.1")

    code, out = stand.run("switch-release.py", "--взять")
    expect("установка: подписанный выпуск лёг папкой", code == 0 and (links.versions_dir(stand.project) / "v9.9.1").is_dir(), out)
    stand.run("move-to-versions.py", "--посчитать", "v9.9.1")
    code, out = stand.run("move-to-versions.py", "--переехать", "v9.9.1")
    expect("установка: копия на папке версии", code == 0 and stand.now() == "v9.9.1", out)

    def answers() -> str:
        return subprocess.run(["bash", str(stand.project / "scripts/which-release.sh")], capture_output=True, text=True).stdout.strip()

    def door(*command: str, **env) -> tuple:
        done = subprocess.run(command, env={**stand.env, **env}, cwd=stand.project, capture_output=True, text=True, timeout=1800)
        return done.returncode, done.stdout + done.stderr

    shipped_next(stand, origin, "9.9.2")
    # Те же два шага, что у суточного сторожа обновлений; сам он ждёт десять минут присмотра.
    switcher = (sys.executable, str(stand.project / "scripts/switch-release.py"))
    code, out = door(*switcher, "--взять")
    expect("обновление: новый выпуск взят, стоит прежний", code == 0 and stand.now() == "v9.9.1", out)
    code, out = door(*switcher, "--свежую", "--присмотр", WATCH)
    expect("обновление: включён новый выпуск", code == 0 and stand.now() == "v9.9.2" and answers() == "9.9.2", out)
    code, out = door("bash", str(stand.project / "scripts/tg_send.sh"), "Проверка канала из папки версии", "--вид", "ответ")
    expect("канал: сообщение дошло до отправки", code == 0 and "Проверка канала" in stand.text("sent"), out)
    # Ворота судят процессы машины: смена и соседние прогоны закрыли бы выкат стенда раньше сборки.
    (stand.folder / "empty-proc").mkdir()
    (stand.log / "inbox.jsonl").touch()
    code, out = door("bash", str(stand.project / "scripts/deploy.sh"), AGENT_PROC_ROOT=str(stand.folder / "empty-proc"),
                     AGENT_MAINPID="0", DEPLOY_BUSY_MIN_SEC="999999999", HARNESS_LOG_DIR=str(stand.log))
    expect("выкат: продукт собран", (stand.folder / "built").is_file(), out)
    # Право ворота берут у машины, стенду его не задать: на полном уровне выкат идёт до конца, иначе ждёт кнопку.
    asked = "кнопки нет" in out
    expect(f"выкат: {'ворота ждут кнопку' if asked else 'прошёл до конца'}", code == 0 or asked, out)
    code, out = door(*switcher, "--вернуть")
    expect("откат: прежний выпуск отвечает", code == 0 and stand.now() == "v9.9.1" and answers() == "9.9.1", out)
    code, out = door("bash", str(stand.project / "scripts/tg_send.sh"), "Канал после отката", "--вид", "ответ")
    expect("канал после отката работает", code == 0 and "после отката" in stand.text("sent"), out)
    code, out = stand.run("switch-release.py", "--досмотреть")
    expect("досмотр: стоящая версия — подписанный выпуск", code == 0, out)
    expect("своё копии цело", (stand.project / "scripts/own-of-copy.sh").is_file()
           and (stand.project / "data.txt").read_text(encoding="utf-8") == "незакоммиченное")


CASES = {case.__name__: case for case in (
    switches_and_returns_by_hand, spoiled_release_refused, dead_channel_returns_itself, interrupted_watch_resumed,
    key_off_refuses, held_version_stays, moves_and_returns, lost_protection_refused, changed_after_count_refused,
    failed_move_returns_itself, move_without_commit_returns, interrupted_move_resumed,
    key_off_touches_nothing, untranslated_release_refused, translated_files_find_project,
    forged_commit_refused, foreign_folder_not_taken, killed_move_returned_by_hand,
    commit_gates_judge_index, displaced_guard_refused, edited_standing_version_told, current_outside_refused, current_outside_in_watch_told, places_wait_for_switch,
    killed_move_returns_itself, warden_returns_killed_move, torn_return_finished, return_waits_for_move, layer_returns_with_files, refused_layer_untouched,
    version_script_is_mechanism, release_taken_and_recorded, typical_copy_whole_road,
    killed_switch_finished, killed_take_retaken)}


def main(argv: list) -> int:
    names = argv[1:] if argv[:1] == ["--случай"] else list(CASES)
    for name in names:
        print(name, flush=True)
        folder = Path(tempfile.mkdtemp(prefix="proba-release-"))
        stand = Stand(folder)
        try:
            CASES[name](stand)
        finally:
            stand.stopped = True
            stand.pulse.join()
            for base, _folders, _names in os.walk(folder):
                os.chmod(base, 0o755)
            shutil.rmtree(folder)
    print(f"ИТОГ: случаев {len(names)}, неудач {failures}")
    return 1 if failures or not names else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
