#!/usr/bin/env python3
"""Проба настроек копии поверх пакета (scripts/lib/live_config.py) и её читателей.

Стенд — временный проект в двух видах: прежнем (настройки в <проект>/harness/config) и с папкой версии
(<проект>/.harness/versions/v1). Код берётся копией scripts/ дерева, слой — дверью
HARNESS_COPY_LAYER_DIR, /etc не трогается.

    python3 scripts/test_live_config.py [--случай <имя>]
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import yaml

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
FAILS = []
SETTINGS = ("pipeline", "queue", "models", "audit")
FOREIGN_DOORS = ("HARNESS_SELFTEST", "MODELS_CONF", "PIPELINE_CONF", "QUEUE_CONF", "REVIZIA_CONF", "HARNESS_PAJPLAJN",
                 "HARNESS_PIPELINE_CONF", "PROJECT_DIR", "HARNESS_CHANNEL_KINDS", "HARNESS_INVARIANTS",
                 "HARNESS_INSTALL_CONF", "SELF_INSTANCE", "MEMORY_LAYERS", "CLAUDE_PROJECT_DIR")


def check(cond, what):
    print(("ok   " if cond else "FAIL ") + what)
    if not cond:
        FAILS.append(what)


class Stand:
    """Проект стенда. released — код и данные пакета в папке версии, проект ссылается на неё."""

    def __init__(self, base: Path, released: bool):
        self.project = base / "project"
        self.layer = base / "agent"
        self.layer.mkdir(parents=True)
        self.code = self.project / ".harness" / "versions" / "v1" if released else self.project
        shutil.copytree(HERE, self.code / "scripts", symlinks=True,
                        ignore=shutil.ignore_patterns("__pycache__", "test_*", "node_modules"))
        shutil.copytree(ROOT / "harness" / "config", self.code / "harness" / "config")
        (self.code / "harness" / "self").mkdir()
        (self.code / "harness" / "self" / "instance.yaml").write_text("копия: ''\n", encoding="utf-8")
        if released:
            (self.project / ".harness" / "current").symlink_to("versions/v1")
            for name in ("scripts", "harness"):
                (self.project / name).symlink_to(f".harness/current/{name}")
        (base / "harness.conf").write_text('PROJECT_NAME="probe"\n', encoding="utf-8")
        # Журнал сбоев сторож команд берёт только из паспорта: окружение увело бы его строки в живой журнал.
        (base / "install.conf").write_text(f'PROJECT_NAME="probe"\nPROJECT_DIR="{self.project}"\nLOG_DIR="{base / "log"}"\n',
                                           encoding="utf-8")
        self.env = {k: v for k, v in os.environ.items() if k not in FOREIGN_DOORS}
        self.env.update(HARNESS_CONF=str(base / "harness.conf"), HARNESS_INSTALL_CONF=str(base / "install.conf"),
                        HARNESS_COPY_LAYER_DIR=str(self.layer),
                        HARNESS_LOG_DIR=str(base / "log"), LOG_DIR=str(base / "log"), PANEL_NO_SUDO="1",
                        PANEL_STATE_DIR=str(base / "state"), PYTHONDONTWRITEBYTECODE="1")

    def package(self, name: str) -> Path:
        return self.code / "harness" / "config" / f"{name}.yaml"

    def own(self, name: str) -> Path:
        return self.layer / f"{name}.local.yaml"

    def run(self, *command, **env) -> tuple[int, str]:
        done = subprocess.run([str(c) for c in command], env={**self.env, **env}, cwd=self.project,
                              capture_output=True, text=True, timeout=120, stdin=subprocess.DEVNULL)
        return done.returncode, done.stdout + done.stderr

    def py(self, code: str, **env):
        """Значение, напечатанное кодом в JSON последней строкой stdout."""
        scripts = self.project / "scripts"
        head = f"import json, sys; sys.path[:0] = [{str(scripts / 'lib')!r}, {str(scripts)!r}]\n"
        done = subprocess.run([sys.executable, "-c", head + code], env={**self.env, **env}, cwd=self.project,
                              capture_output=True, text=True, timeout=120, stdin=subprocess.DEVNULL)
        try:
            return json.loads(done.stdout.strip().splitlines()[-1])
        except (ValueError, IndexError):
            return f"rc={done.returncode}: {(done.stdout + done.stderr)[-600:]}"

    def loaded(self, name: str, key: str):
        return self.py(f"import live_config as c; print(json.dumps(c.load({name!r}).get({key!r}), default=str))")


def digest(folder: Path) -> dict:
    return {p.relative_to(folder).as_posix(): p.read_bytes() for p in folder.rglob("*")
            if p.is_file() and "__pycache__" not in p.parts}


def case_reader_merges(base: Path):
    for released in (False, True):
        stand = Stand(base / str(released), released)
        for name in SETTINGS:
            same = stand.py(f"import live_config as c, yaml; d = yaml.safe_load(open({str(stand.package(name))!r}))\n"
                            f"print(json.dumps(bool(d) and c.load({name!r}) == d))")
            check(same is True, f"{name}: слоя нет — читается файл пакета (папка версии: {released}) {same}")
        stand.own("models").write_text("модели: {смена: opus-своя}\nумолчание: null\n", encoding="utf-8")
        package = yaml.safe_load(stand.package("models").read_text(encoding="utf-8"))["модели"]
        check(stand.loaded("models", "модели") == {**package, "смена": "opus-своя"},
              f"слой меняет один ключ, прочие из пакета: {released}")
        check(stand.loaded("models", "умолчание") is None, "null в слое снимает ключ пакета")


def case_old_place(base: Path):
    stand = Stand(base, True)
    (stand.project / "harness").unlink()
    old = stand.project / "harness" / "config" / "queue.yaml"
    old.parent.mkdir(parents=True)
    old.write_text("потолок_строк: 77\n", encoding="utf-8")
    check(stand.loaded("queue", "потолок_строк") == 77, "настройка в прежнем месте проекта читается и при папке версии")
    stand.own("queue").write_text("потолок_строк: 78\n", encoding="utf-8")
    check(stand.loaded("queue", "потолок_строк") == 78, "слой старше прежнего места")
    check(isinstance(stand.loaded("queue", "веса"), dict), "со слоем остальное — из пакета")


def case_allowed_keys(base: Path):
    stand = Stand(base, True)
    stand.own("pipeline").write_text("читатели_шагов: {}\nшаги: {мелкая: [тесты]}\n", encoding="utf-8")
    check(bool(stand.loaded("pipeline", "читатели_шагов")), "ключ вне списка слой не меняет")
    steps = stand.loaded("pipeline", "шаги")
    check(isinstance(steps, dict) and steps["мелкая"] == ["тесты"], "разрешённый ключ рядом действует")
    _, out = stand.run(sys.executable, stand.project / "scripts/lib/live_config.py", "--значение", "pipeline", "шаги")
    check("читатели_шагов" in out and "Error" not in out, f"ключ вне списка назван вслух: {out[-200:]}")
    stand.own("pipeline").write_text("шаги: [", encoding="utf-8")
    check(isinstance(stand.loaded("pipeline", "шаги"), dict), "битый слой — настройки пакета, читатель жив")


def case_explicit_path(base: Path):
    stand = Stand(base, True)
    stand.own("models").write_text("умолчание: слойная\n", encoding="utf-8")
    other = base / "other.yaml"
    other.write_text("умолчание: стенда\n", encoding="utf-8")
    code = "import live_config as c; print(json.dumps(c.load('models', {!r})['умолчание']))"
    check(stand.py(code.format(str(other))) == "стенда", "названный чужой файл читается как есть, без слоя")
    check(stand.py(code.format(str(stand.project / "harness/config/models.yaml"))) == "слойная",
          "названный боевой путь — со слоем")
    default = yaml.safe_load(stand.package("models").read_text(encoding="utf-8"))["умолчание"]
    check(stand.py("import live_config as c; print(json.dumps(c.load('models')['умолчание']))",
                   HARNESS_SELFTEST="1", HARNESS_COPY_LAYER_DIR="") == default, "самотест слой машины не читает")


def case_write_step(base: Path):
    level = "мелкая"
    for released in (False, True):
        stand = Stand(base / str(released), released)
        before = digest(stand.code)
        writer = stand.project / "scripts/write-step.py"
        step = next(s for s in yaml.safe_load(stand.package("pipeline").read_text(encoding="utf-8"))["шаги"][level]
                    if s != "тесты")
        rc, out = stand.run(sys.executable, writer, level, step, "выключить")
        check(rc == 0 and step not in stand.loaded("pipeline", "шаги")[level],
              f"шаг выключен (папка версии: {released}): rc {rc} {out[-300:]}")
        check(step not in stand.loaded("pipeline", "шаги_включены")[level], f"дата снятого шага снята: {released}")
        if not released:
            check(not stand.own("pipeline").exists(), "прежний вид пишет в прежнее место")
            continue
        check(digest(stand.code) == before, "папка версии побайтно прежняя")
        own = yaml.safe_load(stand.own("pipeline").read_text(encoding="utf-8"))
        check(set(own) == {"шаги", "шаги_включены"} and set(own["шаги"]) == {level}, f"в слое только изменённое: {own}")
        rc, out = stand.run(sys.executable, writer, level, step, "включить")
        check(rc == 0 and step in stand.loaded("pipeline", "шаги")[level], f"шаг возвращён: {out[-200:]}")


def case_mode_writer(base: Path):
    stand = Stand(base, True)
    before = digest(stand.code)
    code = ("import importlib.util, pathlib\nimport live_config\n"
            "s = importlib.util.spec_from_file_location('m', {!r}); m = importlib.util.module_from_spec(s)\n"
            "s.loader.exec_module(m)\nkeys = m.harness_modes.all_keys(m.harness_modes.load())\n"
            "key = next(k for n, k in keys if n == 'models.yaml')\n"
            "m.write_files({{'models.yaml': {{key: 'haiku'}}}}, pathlib.Path({!r}), pathlib.Path({!r}), 'обычный', "
            "pathlib.Path({!r}))\nprint(json.dumps([key, m.harness_modes.dotted(live_config.load('models'), key)]))")
    got = stand.py(code.format(str(stand.project / "scripts/harness-mode.py"), stand.env["HARNESS_CONF"],
                               str(stand.project / "harness/config"), stand.env["LOG_DIR"]))
    check(isinstance(got, list) and got[1] == "haiku", f"писатель режима пишет в слой: {got}")
    check(digest(stand.code) == before and stand.own("models").exists(), "папка версии после смены режима прежняя")


def case_raised_rights(base: Path):
    """Строка sudoers названа путём проекта: зов по пути папки версии она не пустит."""
    for released in (False, True):
        stand = Stand(base / str(released), released)
        seen, bin_dir = stand.layer / "sudo-args", stand.layer / "bin"
        bin_dir.mkdir()
        (bin_dir / "sudo").write_text(f'#!/bin/bash\necho "$*" > {seen}\n', encoding="utf-8")
        (bin_dir / "sudo").chmod(0o755)
        script = stand.project / "scripts" / "write-step.py"
        stand.py(f"import pathlib, panel_writer as w; w.поднять_права(pathlib.Path({str(script)!r}).resolve(), ['x'])\n"
                 "print(1)", PATH=f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
        args = seen.read_text(encoding="utf-8") if seen.exists() else "sudo не позван"
        check(f"/usr/bin/python3 {script} x --под-sudo" in args, f"права просят по пути проекта ({released}): {args.strip()}")


def case_layer_text_kept(base: Path):
    stand = Stand(base, True)
    kept = "# почему 12: слово владельца\nпотолок_строк: 12   # строк\n"
    stand.own("queue").write_text(kept + "\nвнимание_суток: 5\n", encoding="utf-8")
    got = stand.py("import live_config as c; d = c.load('queue'); d['внимание_суток'] = 6; c.save('queue', d); "
                   "print(json.dumps(c.load('queue')['внимание_суток']))")
    text = stand.own("queue").read_text(encoding="utf-8")
    check(got == 6 and kept in text, f"запись меняет свой раздел, комментарии прочих целы: {got} {text!r}")
    stand.own("queue").write_text("внимание_суток: [", encoding="utf-8")
    got = stand.py("import live_config as c; d = c.load('queue'); d['внимание_суток'] = 7\n"
                   "try:\n    c.save('queue', d); print(json.dumps('записано'))\n"
                   "except ValueError:\n    print(json.dumps('отказ'))")
    check(got == "отказ" and stand.own("queue").read_text(encoding="utf-8") == "внимание_суток: [",
          f"битый слой не перезаписан: {got}")


def case_adopt(base: Path):
    stand = Stand(base, True)
    old, previous = base / "old", base / "previous"
    for folder in (old, previous):
        folder.mkdir()
    (previous / "queue.yaml").write_text("потолок_строк: 9\nвнимание_суток: 3\nсвежесть_максимум: 9\n", encoding="utf-8")
    (old / "queue.yaml").write_text("потолок_строк: 9\nвнимание_суток: 8\nсвой_ключ: 1\n", encoding="utf-8")
    (old / "live-check-state.yaml").write_text("записи: своё\n", encoding="utf-8")
    move = (sys.executable, stand.project / "scripts/lib/live_config.py", "--перенести", old, "--прежний-пакет", previous)
    rc, out = stand.run(*move)
    own = yaml.safe_load(stand.own("queue").read_text(encoding="utf-8")) if stand.own("queue").exists() else None
    check(own == {"внимание_суток": 8, "свежесть_максимум": None}, f"в слой ушла только правка копии: {own} {out[-300:]}")
    check(rc == 1 and "свой_ключ" in out, f"ключ без места назван, код 1: rc {rc}")
    moved = stand.layer / "live-check-state.yaml"
    check(moved.exists() and moved.read_text(encoding="utf-8") == "записи: своё\n", "записи копии перенесены целиком")
    stand.own("queue").write_text("внимание_суток: 11\n", encoding="utf-8")
    moved.write_text("записи: новее\n", encoding="utf-8")
    stand.run(*move)
    check(stand.loaded("queue", "внимание_суток") == 11 and moved.read_text(encoding="utf-8") == "записи: новее\n",
          "стоящее в слое повторный перенос не затирает")
    check(old.joinpath("queue.yaml").exists(), "прежний файл перенос не удаляет")


def case_readers(base: Path):
    """Каждый читатель видит слой: значение, которого в пакете нет."""
    stand = Stand(base, True)
    scripts = stand.project / "scripts"
    stand.own("models").write_text("модели: {смена: haiku}\nпереключать_на_границе_шага: 0\n", encoding="utf-8")
    stand.own("pipeline").write_text("пачка: {задач: 41}\nканал: {отказ_с: 4242}\nпомощники: {мелкая: {всего: 43}}\n"
                                     "исключения_путей: [свой/]\nшаги: {мелкая: [тесты]}\n", encoding="utf-8")
    stand.own("queue").write_text("слова_работы: [своёслово]\nслова_внимания: [вниманиеслово]\nпотолок_строк: 44\n"
                                  "срочность: {слова: [срочнослово]}\n", encoding="utf-8")
    stand.own("audit").write_text("области: [{имя: своя, пути: [x], вопрос: свойвопрос}]\n", encoding="utf-8")
    rc, out = stand.run("bash", scripts / "model-for.sh", "смена", PROJECT_DIR=str(stand.project))
    check(out.strip() == "haiku", f"model-for.sh: {rc} {out[-300:]}")
    head = ("import importlib.util\ndef m(p):\n    s = importlib.util.spec_from_file_location('m', p)\n"
            "    x = importlib.util.module_from_spec(s); sys.modules['m'] = x; s.loader.exec_module(x); return x\n"
            f"S = {str(scripts)!r}\n")
    for what, code, want in (
            ("pipeline.py", "m(S+'/pipeline.py').конфиг()['канал']['отказ_с']", 4242),
            ("batch_queue.py", "__import__('batch_queue').settings()['задач']", 41),
            ("work-queue: пачка", "m(S+'/work-queue.py').настройки_пачки()['задач']", 41),
            ("work-queue: порядок", "m(S+'/work-queue.py').настройки()['потолок_строк']", 44),
            ("check-tests-first.py", "m(S+'/check-tests-first.py').конфиг()[0]", ["свой/"]),
            ("agent_budget_guard.py", "m(S+'/hooks/agent_budget_guard.py').pipeline_settings()['помощники']['мелкая']['всего']", 43),
            ("model_guard.py", "m(S+'/hooks/model_guard.py').данные()['модели']['смена']", "haiku"),
            ("check-architecture.py", "m(S+'/check-architecture.py').шаги_пайплайна()['мелкая']", ["тесты"]),
            ("attention-word.py", "m(S+'/attention-word.py').данные()['слова_внимания']", ["вниманиеслово"]),
            ("urgency.py", "m(S+'/urgency.py').данные()['слова']", ["срочнослово"]),
            ("tasks-from-channel.py", "list(m(S+'/tasks-from-channel.py').маркеры())", ["своёслово"]),
            ("build-board.py", f"{str(stand.own('pipeline'))!r} in map(str, m(S+'/build-board.py').config_files())", True),
            ("revision-batches.py", "m(S+'/revision-batches.py').конфиг()['области'][0]['вопрос']", "свойвопрос")):
        got = stand.py(head + f"print(json.dumps({code}))")
        check(got == want, f"{what} видит слой: {got!r:.500}")
    rc, out = stand.run(sys.executable, scripts / "lib/live_config.py", "--значение", "models", "переключать_на_границе_шага")
    check(out.strip() == "0", f"--значение для оболочки: {out[-200:]}")


def case_registries(base: Path):
    stand = Stand(base, True)
    kinds = stand.own("channel-kinds")
    kinds.write_text("виды: {своё: {маршрут: капот}}\nспокойные_обороты: ['спокойная\\s+беда\\s+упал']\n", encoding="utf-8")
    code = ("import channel_kinds as k; d = k.load(); j = k.alarm_judge(d)\n"
            "print(json.dumps([k.route('своё', d), j('спокойная беда упал'), j('диспетчер упал'), j('красных 0')]))")
    got = stand.py(code)
    check(got == ["капот", False, True, False], f"свой вид и свой спокойный оборот: {got}")
    kinds.write_text("виды: {авария: {маршрут: капот}}\n", encoding="utf-8")
    check(stand.py("import channel_kinds as k; print(json.dumps(k.route('авария')))") == "чат", "аварию слой под капот не уводит")
    for what, text in (("негодный маршрут", "виды: {своё: {маршрут: куда-то}}\n"), ("битый оборот", "спокойные_обороты: ['(']\n")):
        kinds.write_text(text, encoding="utf-8")
        check(stand.py(code.replace("k.route('своё', d)", "k.route('вопрос', d)"))[0] == "чат", f"{what} в слое канал не роняет")
    own = "инварианты: [{{id: {}, правило: своё, механизм: свой, файл: x, доказательство: '', журнал: '', срок_дней: 0}}]\n"
    read = ("import copy_layer as c; d = c.load_registry('invariants')['инварианты']\n"
            "print(json.dumps([len(d), d[-1]['id'], d[0]['правило']]))")
    package = yaml.safe_load(stand.package("invariants").read_text(encoding="utf-8"))["инварианты"]
    stand.own("invariants").write_text(own.format("К-1"), encoding="utf-8")
    got = stand.py(read)
    check(got[:2] == [len(package) + 1, "К-1"], f"свой инвариант дописан: {got}")
    stand.own("invariants").write_text(own.format(package[0]["id"]), encoding="utf-8")
    got = stand.py(read)
    check(got == [len(package), package[-1]["id"], package[0]["правило"]], f"инвариант пакета слой не заменяет: {got}")


def guard(stand: Stand, command: str) -> tuple[int, str]:
    event = json.dumps({"tool_name": "Bash", "tool_input": {"command": command}, "session_id": "s"})
    done = subprocess.run([sys.executable, str(stand.project / "scripts/hooks/guard_bash.py")], input=event, text=True,
                          capture_output=True, timeout=60, cwd=stand.project, env=stand.env)
    return done.returncode, done.stderr


def case_guard(base: Path):
    stand = Stand(base, True)
    allowed, own, ours = "ssh srv2 uptime", "ssh srv1 uptime", "docker compose restart backend"
    got = [guard(stand, c)[0] for c in (allowed, own, ours)]
    check(got == [0, 0, 2], f"без слоя сторож пакета прежний: {got}")
    bans = stand.own("guard-bans")
    bans.write_text("запреты:\n  - {имя: ssh-мимо-двери, образец: '\\bssh\\s+srv1\\b', причина: иди через API}\n", encoding="utf-8")
    rc, out = guard(stand, own)
    check(rc == 2 and "иди через API" in out, f"запрет копии действует и называет причину: {rc} {out[-300:]}")
    check(guard(stand, f"bash -c '{own}'")[0] == 2, "запрет копии виден во вложенной команде")
    check(guard(stand, f'echo "{own}"')[0] == 0, "рассказ о команде запретом копии не судится")
    check([guard(stand, c)[0] for c in (allowed, ours)] == [0, 2], "прочее судит сторож пакета")
    for what, text, own_code in (
            ("попытка снять", "запреты: []\nразрешения: [{имя: x, образец: restart}]\n", 0),
            ("битый файл", "запреты: [", 0),
            ("битый образец", "запреты: [{имя: x, образец: '(', причина: y}]\n", 0),
            ("битый рядом с годным", "запреты: [{имя: x, образец: '(', причина: y}, {имя: z, образец: 'ssh srv1', причина: w}]\n", 2)):
        bans.write_text(text, encoding="utf-8")
        got = [guard(stand, c)[0] for c in (allowed, own, ours)]
        check(got == [0, own_code, 2], f"{what}: сторож пакета цел ({got})")
    trace = base / "log" / "guard_exceptions.log"
    told = trace.read_text(encoding="utf-8") if trace.is_file() else ""
    check("битый запрет копии" in told and str(bans) in told, "живой журнал не тронут: сбои сторожа легли в журнал стенда")


def case_door_suites(base: Path):
    stand = Stand(base, True)
    suite = "{{name: {}, base: python, install: '', manifests: [], steps: [{{cmd: 'true'}}]}}"
    checks = base / "checks.yaml"
    checks.write_text("suites: [" + suite.format("product") + "]\n", encoding="utf-8")
    tool = stand.project / "scripts/lib/server_checks.py"

    def names() -> tuple:
        rc, out = stand.run(sys.executable, tool, "наборы", checks)
        return (rc, [s["name"] for s in json.loads(out)]) if rc == 0 else (rc, out[-300:])

    mark = stand.run(sys.executable, tool, "хэш-файла", checks)[1]
    check(names() == (0, ["product"]), f"слоя нет — наборы продукта: {names()}")
    layer = stand.own("door-checks")
    layer.write_text("suites: [" + suite.format("own") + "]\n", encoding="utf-8")
    check(names() == (0, ["product", "own"]), f"свой набор копии дописан: {names()}")
    check(stand.run(sys.executable, tool, "хэш-файла", checks)[1] != mark, "свой набор меняет отпечаток записки")
    layer.write_text("suites: [" + suite.format("product") + "]\n", encoding="utf-8")
    check(names()[0] == 1, "набор продукта слоем не подменяется — отказ")
    layer.write_text("suites: [", encoding="utf-8")
    check(names()[0] == 1, "битый слой двери — отказ, а не молчаливый пропуск набора")


def case_records(base: Path):
    stand, old = Stand(base / "new", True), Stand(base / "old", False)
    code = "import live_config as c; print(json.dumps([str(c.record_path(n)) for n in ('live-check-state', 'instance')]))"
    got = stand.py(code)
    check(got == [str(stand.layer / "live-check-state.yaml"), str(stand.layer / "instance.yaml")],
          f"записи копии при папке версии — в слое: {got}")
    got = old.py(code)
    check(got == [str(old.project / "harness/config/live-check-state.yaml"), str(old.project / "harness/self/instance.yaml")],
          f"без папки версии — прежнее место: {got}")
    instance = stand.layer / "instance.yaml"
    instance.write_text("копия: Стенд\n", encoding="utf-8")
    event = {"tool_name": "Edit", "cwd": str(stand.project), "tool_input": {"file_path": str(instance)}}
    done = subprocess.run([sys.executable, str(stand.project / "scripts/hooks/memory_layer_guard.py")], text=True,
                          input=json.dumps(event), capture_output=True, timeout=60, env=stand.env)
    check(done.returncode == 2, f"личность в слое закрыта от правки мимо двери: {done.returncode} {done.stderr[-200:]}")


def case_spec(base: Path):
    stand = Stand(base, True)
    for tool in ("live_config.py", "copy_layer.py"):
        rc, out = stand.run(sys.executable, stand.project / "scripts/lib" / tool, "--check")
        check(rc == 0, f"{tool} --check: список сходится с файлами пакета: {out[-300:]}")


def main(argv: list) -> int:
    cases = {name[5:]: case for name, case in globals().items() if name.startswith("case_")}
    if argv[:1] == ["--случай"]:
        cases = {argv[1]: cases[argv[1]]}
    with tempfile.TemporaryDirectory(prefix="live-config-probe-") as tmp:
        for name, case in cases.items():
            print(f"== {name}")
            try:
                case(Path(tmp) / name)
            except Exception as error:  # падение одного случая не прячет остальные
                check(False, f"{name}: {type(error).__name__}: {error}")
    print(f"КРАСНЫЙ: провалов {len(FAILS)}" if FAILS else "зелёный")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
