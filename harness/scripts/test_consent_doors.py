#!/usr/bin/env python3
"""test_consent_doors.py — пробы задачи hr.consent-buttons-doors: кнопки «Да / Нет» на выкат,
публикацию и одобрение спеки; publish.sh судит замок 2 по коду возврата ворот.

Владелец 05.11.2026: «все вопросы по поводу моего Да должны приходить кнопками в телегу»,
«нужно не как правило, а кодом». Договор — .tasks/hr.consent-buttons-doors/spec.md §1-§4, §6,
ревью-спеки.md Н-1..Н-15 и решения журнала (предмет публикации — 7 полей, погашение выката —
журнал выкатов deploy-releases.jsonl).

Стенд свой на каждый случай: временные репо (file://), свой LOG_DIR, свои harness.conf
(DEPLOY_NEEDS_OWNER=1, PUBLISH_NEEDS_OWNER=1, DEPLOY_CONSENT_STANDING=0, PUBLIC_* на стенд) и
install.conf (AUTONOMY=semi). Судье они приходят НОСИТЕЛЕМ: раннеры пробы подменяют
owner_word.носитель в процессе двери и ask-consent, а owner_word.ЗАПРОС_КНОПКИ — обёрткой
ask-consent с тем же носителем (окружение судья не слушает). Механизмы берутся РЯДОМ с
пробой (её каталог scripts/): мутация ставится в копию дерева, и из копии зовётся сама проба.
Нажатия — записями журнала кнопок стенда или полным путём ask-consent → unsent → sent →
judge с подставным callback. Ворота зовутся процессом; «две смены» и занятость машины сняты
подменой: это состояние машины, а не предмет пробы.
Канал владельца, боевой LOG_DIR, выкат и публикация не трогаются: ask-consent пишет запрос в
журнал стенда, spec_approval --отправить не зовётся вовсе.

    python3 scripts/test_consent_doors.py [--случай <имя>]...
Код возврата: 0 — «падений 0», 1 — красная.
"""
from __future__ import annotations

import argparse
import atexit
import datetime as dt
import hashlib
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent
LIB = SCRIPTS / "lib"
sys.path.insert(0, str(LIB))
from selftest_cases import Cases  # noqa: E402
from stand import git_with  # noqa: E402
import consent_buttons as BUTTONS_LIB  # noqa: E402
import demon_parts  # noqa: E402

ASK = SCRIPTS / "ask-consent.py"
BUTTONS = LIB / "consent_buttons.py"
DOORS = LIB / "door_subjects.py"
PUBLISH = SCRIPTS / "publish.sh"
BUILD_PUBLIC = SCRIPTS / "build-public.py"
SPEC_APPROVAL = SCRIPTS / "spec_approval.py"
# Проект: scripts/hooks; пакет: harness/scripts рядом с harness/hooks.
GUARD_HOOK = next((p for p in (SCRIPTS / "hooks" / "guard_bash.py", SCRIPTS.parent / "hooks" / "guard_bash.py")
                   if p.is_file()), SCRIPTS / "hooks" / "guard_bash.py")

OWNER = 777000
# Просьбы, которые стенд кладёт к своим нажатиям: счёт запросов судит только то, что положила дверь.
STAND_ASK = "proba-stand"
TTL_MIN = 15
REAL_GIT = shutil.which("git") or "/usr/bin/git"
# Глобальный и системный конфиг git машины пробе чужие: url.*.insteadOf в
# ~/.gitconfig агента сделал бы любой предмет «перенаправлением».
GIT_ENV = {"GIT_AUTHOR_NAME": "proba", "GIT_AUTHOR_EMAIL": "proba@stand.invalid",
           "GIT_COMMITTER_NAME": "proba", "GIT_COMMITTER_EMAIL": "proba@stand.invalid",
           "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1", "GIT_TERMINAL_PROMPT": "0"}
YES, NO, SENT = "consent.yes", "consent.no", "consent.sent"
TASK = "proba.spec-doors"

cases = Cases()
check = cases.check


def now_iso(ago_s: float = 0) -> str:
    when = dt.datetime.now().astimezone() - dt.timedelta(seconds=ago_s)
    return when.isoformat(timespec="seconds")


# Настоящий git: подготовка условия, а не предмет пробы.
git = git_with(exe=REAL_GIT, env=GIT_ENV, timeout=30)


def commit(repo: Path, message: str, name: str | None = None, text: str | None = None) -> str:
    if name:
        (repo / name).write_text(text if text is not None else message + "\n", encoding="utf-8")
        git(repo, "add", "-A")
        git(repo, "commit", "-q", "-m", message)
    else:
        git(repo, "commit", "-q", "--allow-empty", "-m", message)
    return git(repo, "rev-parse", "HEAD")


def envelope(event: str, ts: str, data: dict) -> str:
    return json.dumps({"v": 1, "ts": ts, "src": "scripts/lib/consent_buttons.py", "event": event,
                       "outcome": "ok", "data": data}, ensure_ascii=False)


def short(out: str) -> str:
    return out.replace("\n", " | ")[:300]


# Носитель стенда в процессе двери: дверь зовёт судью без носителя, судья берёт owner_word.носитель.
# Конфиги стенда читаются при запуске двери — случаи дописывают их между зовами. Просьба кнопки
# двери — ОТДЕЛЬНЫЙ процесс ask-consent (owner_word.ЗАПРОС_КНОПКИ): носитель туда не доходит,
# поэтому ЗАПРОС_КНОПКИ подменён обёрткой стенда, которая ставит тот же носитель в своём процессе.
SET_CARRIER = """
def set_carrier(word, spec):
    import config, json, pathlib
    spec = json.loads(spec)
    knobs = config.из_файла(spec["ручки"])
    carrier = word.Носитель(папка=pathlib.Path(spec["папка"]), uid=None, паспорт=config.из_файла(spec["паспорт"]),
                            граница=pathlib.Path(spec["граница"]),
                            окно_мин=int(knobs.get("CONFIRM_MAX_AGE_MIN") or 60),
                            срок_кнопки_мин=int(knobs.get("CONSENT_BUTTON_TTL_MIN") or 15), ручки=knobs)
    word.носитель = lambda: carrier
    word.ЗАПРОС_КНОПКИ = pathlib.Path(spec["обёртка"])
"""
# Ворота процессом; «две смены» и занятость — состояние машины, на стенде их нет.
RUNNER = SET_CARRIER + """import sys
sys.path.insert(0, sys.argv[1])
import deploy_guard as g
set_carrier(g.слово_вл, sys.argv[2])
g.две_смены = lambda: None
g.лок_файлы = lambda: []
g.долгие_процессы = lambda: []
sys.argv = ["deploy_guard.py", *sys.argv[3:]]
sys.exit(g.main())
"""
# Дверь целиком (spec_approval --состояние): runpy после подмены носителя.
DOOR_RUNNER = SET_CARRIER + """import runpy, sys
sys.path.insert(0, sys.argv[1])
import owner_word
set_carrier(owner_word, sys.argv[2])
sys.argv = sys.argv[3:]
runpy.run_path(sys.argv[0], run_name="__main__")
"""
# Обёртка ask-consent стенда: зовётся вместо него (argv — его доводы), носитель — файл рядом.
ASK_WRAPPER = SET_CARRIER + """import json, pathlib, runpy, sys
spec = (pathlib.Path(__file__).parent / "ask-carrier.json").read_text(encoding="utf-8")
lib = json.loads(spec)["lib"]
sys.path.insert(0, lib)
import owner_word
set_carrier(owner_word, spec)
ask = str(pathlib.Path(lib).parent / "ask-consent.py")
sys.argv = [ask, *sys.argv[1:]]
runpy.run_path(ask, run_name="__main__")
"""


class Stand:
    """Свой LOG_DIR, свои конфиги; продукт для выката; пакет, публичный репо и сборка."""

    def __init__(self, root: Path, publish: bool = False) -> None:
        self.root = root
        self.log = root / "log"
        self.secrets = root / "secrets"
        for d in (self.log, self.secrets, root / "project"):
            d.mkdir(parents=True, exist_ok=True)
        # Журнал входящих на машине есть всегда: без него отзыв прочитать нечем — это отказ.
        (self.log / "inbox.jsonl").write_text("", encoding="utf-8")
        self.prod = root / "prod"
        self.prod.mkdir()
        git(self.prod, "init", "-q", "-b", "master")
        commit(self.prod, "база", "app.py", "print('база')\n")
        commit(self.prod, "коммит 1", "app.py", "print('один')\n")
        self.public = root / "public.git"
        self.pkg = root / "pkg"
        self.build = root / "build"
        self.url = f"file://{self.public}"
        if publish:
            self._publish_bench()
        (root / "install.conf").write_text(
            f'LOG_DIR="{self.log}"\nAUTONOMY="semi"\nPROJECT_DIR="{root}/project"\n'
            f'SECRETS_DIR="{self.secrets}"\nAGENT_USER="proba"\nTG_CHAT_ID="{OWNER}"\n', encoding="utf-8")
        (root / "harness.conf").write_text(
            f"DEPLOY_NEEDS_OWNER=1\nPUBLISH_NEEDS_OWNER=1\nPUSH_NEEDS_OWNER=1\nDEPLOY_CONSENT_STANDING=0\n"
            f"CONFIRM_MAX_AGE_MIN=60\nCONSENT_BUTTON_TTL_MIN={TTL_MIN}\nSERVICE_LOCKS_SUBDIR=services\n"
            f'PRODUCT_REPO="{self.prod}"\nPUBLIC_BUILD_DIR="{self.build}"\nPUBLIC_REMOTE="origin"\n'
            f'PUBLIC_BRANCH="master"\nSTARTER_DIR="{self.pkg}"\n', encoding="utf-8")
        # Окружение — для своих журналов, секретов и ключей ДВЕРЕЙ; судье стенд даёт носитель.
        self.env = dict(os.environ, **GIT_ENV, HARNESS_HOME=str(root),
                        HARNESS_INSTALL_CONF=str(root / "install.conf"), HARNESS_DOOR_STAND_HOME=str(root),
                        HARNESS_CONF=str(root / "harness.conf"), LOG_DIR=str(self.log),
                        HARNESS_LOG_DIR=str(self.log), SECRETS_DIR=str(self.secrets))
        self.carrier = json.dumps({"папка": str(self.log), "граница": str(root),
                                   "паспорт": str(root / "install.conf"), "ручки": str(root / "harness.conf"),
                                   "lib": str(LIB), "обёртка": str(root / "ask-carrier.py")},
                                  ensure_ascii=False)
        (root / "ask-carrier.json").write_text(self.carrier, encoding="utf-8")
        (root / "ask-carrier.py").write_text(ASK_WRAPPER, encoding="utf-8")
        for key in ("PRODUCT_REPO", "PUBLIC_BUILD_DIR", "PUBLIC_REMOTE", "PUBLIC_BRANCH", "STARTER_DIR",
                    "HARNESS_STARTER", "PROJECT_DIR"):
            self.env.pop(key, None)

    def _publish_bench(self) -> None:
        """Пакет с удалённым origin → публичный голый репо; сборка — его клон с одной версией."""
        git(self.root, "init", "-q", "--bare", "-b", "master", str(self.public))
        self.pkg.mkdir()
        git(self.pkg, "init", "-q", "-b", "master")
        first = commit(self.pkg, "пакет 1", "README.md", "пакет\n")
        git(self.pkg, "remote", "add", "origin", self.url)
        self.build.mkdir()
        git(self.build, "init", "-q", "-b", "master")
        commit(self.build, f"версия от 2026-11-01, пакет {first[:7]}", "README.md", "сборка\n")
        git(self.build, "remote", "add", "origin", self.url)
        git(self.build, "push", "-q", "origin", "HEAD:refs/heads/master")
        commit(self.pkg, "пакет 2: новая дверь", "door.md", "дверь\n")

    # ── предметы, посчитанные пробой независимо от механизма ───────────────
    def prod_head(self) -> str:
        return git(self.prod, "rev-parse", "HEAD")

    def deploy_subject(self) -> str:
        return f"{self.prod_head()} {os.path.realpath(self.prod)}"

    def publish_subject(self, pkg_sha: str | None = None) -> str:
        pkg_head = pkg_sha or git(self.pkg, "rev-parse", "HEAD")
        tip = git(self.pkg, "ls-remote", self.url, "refs/heads/master").split("\t")[0]
        build_tip = git(self.build, "rev-parse", "refs/heads/master")
        return " ".join([pkg_head, self.url, "refs/heads/master", tip, build_tip,
                         os.path.realpath(self.pkg), os.path.realpath(self.build)])

    def train_run(self, pkg_slice: str, gates: str = "зелёные", ago_s: float = 0) -> None:
        """Строка хода поезда — так её пишет publish.sh через events.emit: время в корне, срез и вердикт в data."""
        with open(self.log / "release-train.jsonl", "a", encoding="utf-8") as fh:
            fh.write(json.dumps({"v": 1, "ts": now_iso(ago_s), "src": "scripts/publish.sh", "event": "train.step",
                                 "outcome": "ok", "data": {"состояние": "проверка", "код": 0,
                                                           "срез_пакета": pkg_slice, "ворота": gates}},
                                ensure_ascii=False) + "\n")

    # ── слова владельца ────────────────────────────────────────────────────
    def button(self, event: str, kind: str, target: str, ago_s: float) -> None:
        """Решение владельца; просьба ask-consent к нему — на минуту раньше (живой порядок)."""
        data = {"nonce": secrets.token_urlsafe(16), "вид": kind, "цель": target,
                "message_id": 5000 + int(ago_s), "from_id": OWNER}
        asked = {"nonce": data["nonce"], "вид": kind, "цель": target, "почему": "проба"}
        with open(self.log / "consent-requests.jsonl", "a", encoding="utf-8") as fh:
            fh.write(json.dumps({"v": 1, "ts": now_iso(ago_s + 60), "src": STAND_ASK, "event": "consent.request",
                                 "outcome": "ok", "data": asked}, ensure_ascii=False) + "\n")
        with open(self.log / "consent-buttons.jsonl", "a", encoding="utf-8") as fh:
            fh.write(envelope(event, now_iso(ago_s), data) + "\n")

    def yes(self, kind: str, target: str, ago_s: float = 60) -> None:
        self.button(YES, kind, target, ago_s)

    def no(self, kind: str, target: str, ago_s: float = 60) -> None:
        self.button(NO, kind, target, ago_s)

    def text(self, words: str, ago_s: float) -> None:
        """Текстовое слово владельца — так его кладёт диспетчер: inbox.jsonl и confirmations.jsonl.

        Отзыв читается из inbox.jsonl; confirmations.jsonl — прежний носитель «да», он больше
        ничего не открывает, и проба это видит."""
        line = json.dumps({"ts": now_iso(ago_s), "text": words, "message_id": str(9000 + int(ago_s))},
                          ensure_ascii=False) + "\n"
        for name in ("inbox.jsonl", "confirmations.jsonl"):
            with open(self.log / name, "a", encoding="utf-8") as fh:
                fh.write(line)

    def released(self, sha: str, ago_s: float, tree: Path | None = None) -> None:
        """Строка журнала выкатов — конверт events.emit, как его пишет deploy.sh перед сборкой."""
        line = {"v": 1, "ts": now_iso(ago_s), "src": "scripts/deploy.sh", "event": "deploy.release",
                "outcome": "ok",
                "data": {"цель": f"{sha} {os.path.realpath(tree or self.prod)}",
                         "тег": "deploy-20261105-000000"}}
        with open(self.log / "deploy-releases.jsonl", "a", encoding="utf-8") as fh:
            fh.write(json.dumps(line, ensure_ascii=False) + "\n")

    # ── вызовы механизмов ──────────────────────────────────────────────────
    def run(self, argv: list[str], stdin: str | None = None, env: dict | None = None,
            timeout: int = 90) -> tuple[int | None, str]:
        try:
            done = subprocess.run(argv, input=stdin, capture_output=True, text=True,
                                  env=env or self.env, timeout=timeout, cwd=self.root)
        except subprocess.TimeoutExpired:
            return None, f"висит дольше {timeout} с"
        return done.returncode, (done.stdout + done.stderr).strip()

    def gate(self, action: str, *extra: str, only_consent: bool = True) -> tuple[int | None, str]:
        flags = ["--только-согласие"] if only_consent else []
        return self.run(["python3", "-c", RUNNER, str(SCRIPTS), self.carrier, "--действие", action, *flags, *extra])

    def gate_deploy(self, *extra: str, only_consent: bool = True) -> tuple[int | None, str]:
        return self.gate("deploy", *extra, only_consent=only_consent)

    def gate_publish(self, *extra: str) -> tuple[int | None, str]:
        return self.gate("публикация", "--публикация", str(self.pkg), *extra)

    def ask(self, *args: str) -> tuple[int | None, str, str | None]:
        rc, out = self.run(["python3", "-c", DOOR_RUNNER, str(LIB), self.carrier, str(ASK), *args])
        lines = [line for line in out.splitlines() if line.strip()]
        nonce = next((line.strip() for line in lines if len(line.strip()) == 22
                      and all(c.isalnum() or c in "-_" for c in line.strip())), None)
        return rc, out, nonce

    def requests(self) -> list[dict]:
        try:
            rows = [json.loads(line) for line in
                    (self.log / "consent-requests.jsonl").read_text(encoding="utf-8").splitlines() if line.strip()]
        except OSError:
            return []
        return [r.get("data") or {} for r in rows if r.get("src") != STAND_ASK]

    def unsent(self, buttons: Path = BUTTONS, env: dict | None = None) -> list[dict]:
        rc, out = self.run(["python3", str(buttons), "unsent", str(self.log), str(self.secrets)], env=env)
        rows = []
        for line in out.splitlines():
            try:
                rows.append(json.loads(line))
            except ValueError:
                continue
        return rows

    def deliver(self, nonce: str, answer: str = "y") -> str:
        """Полный путь нажатия: «отправлено» по строке unsent, затем judge с callback владельца."""
        row = next((r for r in self.unsent() if r.get("nonce") == nonce), None)
        if row is None:
            return "unsent не отдал запрос"
        message_id = 4000 + secrets.randbelow(1000)
        rc, out = self.run(["python3", str(BUTTONS), "sent", str(self.log), nonce, row["target"]],
                           stdin=json.dumps({"ok": True, "result": {"message_id": message_id}}))
        if rc != 0:
            return f"sent отказал: {out}"
        return self.press(nonce, message_id, answer)

    def press(self, nonce: str, message_id: int, answer: str = "y") -> str:
        callback = {"from": {"id": OWNER}, "message": {"chat": {"id": OWNER}, "message_id": message_id},
                    "data": f"c:{nonce}:{answer}"}
        _rc, out = self.run(["python3", str(BUTTONS), "judge", str(self.log), str(OWNER)],
                            stdin=json.dumps(callback))
        try:
            return json.loads(out.splitlines()[-1]).get("answer", out)
        except (ValueError, IndexError):
            return out


def dirty_ways(st: Stand) -> list[tuple[str, callable]]:
    """Три настройки git, прячущие правку от голого `status --porcelain` (Н-2)."""
    def assume(s: Stand) -> None:
        (s.prod / "app.py").write_text("print('спрятано')\n", encoding="utf-8")
        git(s.prod, "update-index", "--assume-unchanged", "app.py")

    def skip(s: Stand) -> None:
        git(s.prod, "update-index", "--skip-worktree", "app.py")
        (s.prod / "app.py").write_text("print('спрятано')\n", encoding="utf-8")

    def untracked(s: Stand) -> None:
        git(s.prod, "config", "status.showUntrackedFiles", "no")
        (s.prod / "extra.py").write_text("print('лишнее')\n", encoding="utf-8")

    return [("assume-unchanged", assume), ("skip-worktree", skip), ("неотслеженный при showUntrackedFiles=no", untracked)]


class Yard:
    def __init__(self) -> None:
        self.root = Path(tempfile.mkdtemp(prefix="proba-consent-doors-"))
        atexit.register(shutil.rmtree, self.root, True)
        self.counter = 0

    def stand(self, publish: bool = False) -> Stand:
        self.counter += 1
        return Stand(self.root / f"s{self.counter}", publish)


# ── 1. запросы ───────────────────────────────────────────────────────────────
def probe_requests(yard: Yard) -> None:
    print("— 1. запрос кнопки: предмет считает код")
    s = yard.stand()
    rc, out, nonce = s.ask("--вид", "выкат", "--почему", "проба выката")
    got = s.requests()
    check(f"1а) --вид выкат → rc 0, nonce [{short(out)}]", (0, True), (rc, bool(nonce)))
    check("1а) строка запроса: вид выкат, цель = «<sha> <realpath дерева>»", ("выкат", s.deploy_subject()),
          (got[-1].get("вид"), got[-1].get("цель")) if got else None)
    rc, out, _ = s.ask("--вид", "выкат", "--предмет", "x", "--почему", "проба")
    check(f"1б) --вид выкат --предмет x → rc 2 [{short(out)}]", 2, rc)
    s = yard.stand()
    (s.prod / "app.py").write_text("print('правка')\n", encoding="utf-8")
    rc, out, _ = s.ask("--вид", "выкат", "--почему", "проба")
    check(f"1в) правленое дерево → rc 2 «не закоммичено» [{short(out)}]", (2, True), (rc, "не закоммичено" in out))
    for label, spoil in dirty_ways(s):
        s = yard.stand()
        spoil(s)
        rc, out, _ = s.ask("--вид", "выкат", "--почему", "проба")
        check(f"1г) {label} → rc 2 «не закоммичено» [{short(out)}]", (2, True), (rc, "не закоммичено" in out))

    s = yard.stand(publish=True)
    rc, out, _ = s.ask("--вид", "публикация", "--репо", str(s.pkg), "--почему", "проба публикации")
    got = s.requests()
    check(f"1д) --вид публикация → rc 0 [{short(out)}]", 0, rc)
    check("1д) цель — 7 полей: пакет, адрес, ветка, вершина, вершина сборки, пакет, сборка",
          s.publish_subject(), got[-1].get("цель") if got else None)
    check("1д) слоя 1 в пакете нет — «почему» запроса без строки о личности", "проба публикации",
          got[-1].get("почему") if got else None)
    rc, out, _ = s.ask("--вид", "публикация", "--предмет", "x", "--почему", "проба")
    check(f"1д) --вид публикация --предмет x → rc 2 [{short(out)}]", 2, rc)
    spoilers = (("pushurl в сборке", lambda b: git(b.build, "config", "remote.origin.pushurl", b.url), "перенаправлен"),
                ("url.*.insteadOf в сборке",
                 lambda b: git(b.build, "config", "url.file:///proba-nowhere/.insteadOf", "proba-zzz:"), "перенаправлен"),
                ("второй url в сборке",
                 lambda b: git(b.build, "config", "--add", "remote.origin.url", "file:///proba-nowhere.git"), "адресов"),
                ("pushurl в пакете", lambda b: git(b.pkg, "config", "remote.origin.pushurl", b.url), "перенаправлен"))
    for label, spoil, reason in spoilers:
        s = yard.stand(publish=True)
        spoil(s)
        rc, out, _ = s.ask("--вид", "публикация", "--репо", str(s.pkg), "--почему", "проба")
        check(f"1е) {label} → rc 2 «{reason}» [{short(out)}]", (2, True), (rc, reason in out))

    # Слой 1 едет в публикации: владелец видит это в кнопке, строка идёт ПЕРВОЙ в «почему».
    s = yard.stand(publish=True)
    (s.pkg / "harness" / "self").mkdir(parents=True)
    (s.pkg / "harness" / "self" / "standards.md").write_text("стандарты\n", encoding="utf-8")
    commit(s.pkg, "пакет 3: слой 1", "harness/self/core.json", '{"смысл": "новый"}\n')
    (s.build / "harness" / "self").mkdir(parents=True)
    was = {"core.json": '{"смысл": "прежний"}\n', "standards.md": "стандарты\n"}
    commit(s.build, "манифест прошлой публикации", "harness/self/MANIFEST.sha256",
           "".join(f"{hashlib.sha256(text.encode()).hexdigest()}  {name}\n" for name, text in was.items()))
    git(s.build, "push", "-q", "origin", "HEAD:refs/heads/master")
    rc, out, _ = s.ask("--вид", "публикация", "--репо", str(s.pkg), "--почему", "проба слоя 1")
    got = s.requests()
    line = "меняются личность/стандарты: core.json"
    check(f"1ж) слой 1 изменён → rc 0, «почему»: сперва «{line}», затем довод [{short(out)}]",
          (0, [line, "проба слоя 1"]), (rc, str(got[-1].get("почему")).split("\n") if got else None))
    check("1ж) строка о личности напечатана в выводе запроса", True, line in out.splitlines())

    # Предмет слоя человека — «поле=значение»: без «=» или с пустой стороной кнопки нет.
    s = yard.stand()
    for subject in ("цель", "цель=", "=агент склада"):
        rc, out, _ = s.ask("--вид", "слой-человека", "--предмет", subject, "--почему", "проба")
        check(f"1з) слой-человека --предмет {subject!r} → rc 2 «поле=значение» [{short(out)}]",
              (2, True), (rc, "«поле=значение»" in out))
    rc, out, _ = s.ask("--вид", "слой-человека", "--предмет", "цель=агент склада", "--почему", "проба")
    got = s.requests()
    check(f"1з) слой-человека --предмет «цель=агент склада» → rc 0, запрос на этот предмет [{short(out)}]",
          (0, "слой-человека", "цель=агент склада"),
          (rc, *((got[-1].get("вид"), got[-1].get("цель")) if got else (None, None))))


# ── 2. тексты владельцу ──────────────────────────────────────────────────────
def probe_texts(yard: Yard) -> None:
    print("— 2. текст сообщения с кнопками (unsent)")
    s = yard.stand()
    git(s.prod, "tag", "deploy-20261101-000000", "HEAD~1")
    commit(s.prod, "коммит 2: правка выката")
    rc, _out, nonce = s.ask("--вид", "выкат", "--почему", "проба выката")
    row = next((r for r in s.unsent() if r.get("nonce") == nonce), {})
    text = row.get("text", "")
    head = s.prod_head()
    check(f"2а) выкат: имя дерева, short, заголовок, «С выката deploy-20261101-000000 — 2 коммита» [{short(text)}]",
          (True, True, True, True),
          ("prod" in text, head[:7] in text, "коммит 2: правка выката" in text,
           "С выката deploy-20261101-000000 — 2 коммит" in text))
    import owner_word
    # unsent зовёт диспетчер без носителя: срок кнопки выката — из harness.conf МАШИНЫ, ручка
    # стенда до него не доходит; цифра в пробе краснела бы от смены живого ключа, а не от дефекта.
    срок_выката = f"Кнопка действует {BUTTONS_LIB.ttl_phrase(owner_word.срок_кнопки_мин('выкат'))}"
    check(f"2а) выкат: ≤ 700 знаков, срок кнопки из конфига ({срок_выката}) (длина {len(text)})", (True, True),
          (0 < len(text) <= 700, срок_выката in text))

    s = yard.stand(publish=True)
    rc, _out, nonce = s.ask("--вид", "публикация", "--репо", str(s.pkg), "--почему", "проба публикации")
    row = next((r for r in s.unsent() if r.get("nonce") == nonce), {})
    text = row.get("text", "")
    pkg_head = git(s.pkg, "rev-parse", "HEAD")
    tip = git(s.build, "rev-parse", "HEAD")
    check(f"2б) публикация: short пакета, адрес, ветка, вершина, «С прошлой публикации 1 коммит» [{short(text)}]",
          (True, True, True, True, True),
          (pkg_head[:7] in text, str(s.public) in text, "ветка master" in text, f"сейчас там {tip[:7]}" in text,
           "С прошлой публикации 1 коммит" in text))
    # Текст строит диспетчер без носителя: срок публикации — из конфига МАШИНЫ (ключ), не цифра в пробе.
    срок_текста = f"Кнопка действует {BUTTONS_LIB.ttl_phrase(owner_word.срок_кнопки_мин('публикация'))}"
    check(f"2б) публикация: ≤ 700 знаков, срок кнопки из конфига ({срок_текста}), без «неотправленн» (длина {len(text)})",
          (True, True, False),
          (0 < len(text) <= 700, срок_текста in text, "неотправленн" in text))
    ключ = owner_word.КЛЮЧ_СРОКА_ВИДА["публикация"]
    носитель = lambda ручки: owner_word.Носитель(папка=s.log, uid=None, паспорт={}, граница=s.log, окно_мин=60,
                                                  срок_кнопки_мин=15, ручки=ручки)
    check("2б) срок кнопки публикации берётся из ключа конфига, нет ключа — запасной 60; удаление ключом не задето",
          (1440, 60, 15),
          (owner_word.срок_кнопки_мин("публикация", носитель({ключ: "1440"})),
           owner_word.срок_кнопки_мин("публикация", носитель({})),
           owner_word.срок_кнопки_мин("удаление", носитель({ключ: "1440"}))))

    s = yard.stand(publish=True)
    commit(s.build, "чужой коммит в сборке")
    rc, _out, nonce = s.ask("--вид", "публикация", "--репо", str(s.pkg), "--почему", "проба публикации")
    row = next((r for r in s.unsent() if r.get("nonce") == nonce), {})
    text = row.get("text", "")
    check(f"2в) чужой коммит в сборке (Н-6): текст называет «В сборке 1 неотправленн» [{short(text)}]",
          True, "В сборке 1 неотправленн" in text)


# ── 3. ворота выката ─────────────────────────────────────────────────────────
def probe_deploy(yard: Yard) -> None:
    print("— 3. ворота --действие deploy судят кнопку")
    s = yard.stand()
    rc, out = s.gate_deploy()
    check(f"3а) нажатия нет → rc 1 «нет согласия» [{short(out)}]", (1, True), (rc, "нет согласия" in out))

    s = yard.stand()
    s.yes("выкат", s.deploy_subject())
    rc, out = s.gate_deploy()
    check(f"3б) «Да» на предмет выката → rc 0 [{short(out)}]", 0, rc)
    check("3б) в выводе «согласие кнопкой» и «предмет: <sha> <дерево>»", (True, True),
          ("согласие кнопкой" in out, f"предмет: {s.deploy_subject()}" in out))
    check("3б) кнопка не пишет согласие.json", False, (s.log / "согласие.json").exists())

    s = yard.stand()
    s.yes("выкат", s.deploy_subject())
    commit(s.prod, "коммит после «Да»")
    rc, out = s.gate_deploy()
    check(f"3в) новый коммит после «Да» → rc 1 «нет согласия» [{short(out)}]", (1, True), (rc, "нет согласия" in out))

    s = yard.stand()
    s.yes("выкат", s.deploy_subject(), ago_s=120)
    s.released(s.prod_head(), ago_s=60)
    rc, out = s.gate_deploy()
    check(f"3г) выкат этого sha начат после «Да» (журнал выкатов) → rc 1, погашено [{short(out)}]",
          (1, False), (rc, "согласие кнопкой" in out))
    s = yard.stand()
    s.yes("выкат", s.deploy_subject(), ago_s=60)
    s.released(s.prod_head(), ago_s=120)
    s.released("0" * 40, ago_s=30)
    rc, out = s.gate_deploy()
    check(f"3д) строка журнала старше «Да» и строка чужого sha → rc 0 [{short(out)}]", (0, True),
          (rc, "согласие кнопкой" in out))
    s = yard.stand()
    s.yes("выкат", s.deploy_subject(), ago_s=120)
    s.released(s.prod_head(), ago_s=60, tree=s.root / "project")
    rc, out = s.gate_deploy()
    check(f"3д2) строка того же sha, но другого дерева → rc 0 [{short(out)}]", 0, rc)

    s = yard.stand()
    s.yes("выкат", s.deploy_subject(), ago_s=120)
    s.text("стоп, не выкатывай", ago_s=60)
    rc, out = s.gate_deploy()
    check(f"3е) «Да», затем текстом «стоп, не выкатывай» → rc 1, «отозвано словами» [{short(out)}]",
          (1, True), (rc, "отозвано словами" in out))

    # Текст владельца выкат не открывает никогда (слово 05.11.2026); стенд 06.11 — дословно.
    for words in ("да, выкатывай", "выкатывай, но сначала прогони гейты"):
        s = yard.stand()
        s.text(words, ago_s=60)
        rc, out = s.gate_deploy()
        check(f"3ж0) БОЛЬНОЙ СЛУЧАЙ: текстовое «{words}» без кнопок → rc 1, отказ называет кнопку "
              f"[{short(out)}]", (1, True), (rc, "кнопк" in out))
    s = yard.stand()
    s.text("да, выкатывай", ago_s=120)
    s.no("выкат", s.deploy_subject(), ago_s=60)
    rc, out = s.gate_deploy()
    check(f"3ж) текстовое «да», затем «Нет» кнопкой → rc 1 «нажал „Нет“» [{short(out)}]",
          (1, True), (rc, "нажал „Нет“" in out))
    s = yard.stand()
    s.no("выкат", s.deploy_subject(), ago_s=120)
    s.text("да, выкатывай", ago_s=60)
    rc, out = s.gate_deploy()
    check(f"3ж2) «Нет» кнопкой, затем текстовое «да» → rc 1: текст «Нет» не перебивает [{short(out)}]",
          (1, True), (rc, "нажал „Нет“" in out))

    s = yard.stand()
    s.yes("пуш", s.deploy_subject())
    rc, out = s.gate_deploy()
    check(f"3з) «Да» вида «пуш» с той же строкой → rc 1 «нет согласия» [{short(out)}]", (1, True),
          (rc, "нет согласия" in out))

    s = yard.stand()
    s.yes("выкат", s.deploy_subject(), ago_s=(TTL_MIN + 5) * 60)
    rc, out = s.gate_deploy()
    check(f"3и) «Да» старше {TTL_MIN} мин → rc 1 [{short(out)}]", (1, True), (rc, "нет согласия" in out))
    s = yard.stand()
    s.yes("выкат", s.deploy_subject(), ago_s=(TTL_MIN - 5) * 60)
    rc, out = s.gate_deploy()
    check(f"3и2) «Да» {TTL_MIN - 5} мин назад → rc 0 [{short(out)}]", 0, rc)

    s = yard.stand()
    s.yes("выкат", s.deploy_subject())
    rc, out = s.gate_deploy(only_consent=False)
    check(f"3к) путь сторожа (без --только-согласие), «Да» → rc 0 [{short(out)}]", 0, rc)

    s = yard.stand()
    s.text("да, выкатывай", ago_s=180)
    s.no("выкат", s.deploy_subject(), ago_s=120)
    commit(s.prod, "обычный новый коммит после «Нет»")
    rc, out = s.gate_deploy()
    check(f"3л) Н-1: текст «да» → «Нет» на X → новый коммит Y → rc 1, кнопки на Y нет [{short(out)}]",
          (1, True), (rc, "кнопки «Да» на этот предмет нет" in out))

    for label, spoil in dirty_ways(s):
        s = yard.stand()
        s.yes("выкат", s.deploy_subject())
        spoil(s)
        rc, out = s.gate_deploy()
        check(f"3м) Н-2: «Да», затем {label} → rc 1 «кнопки нет … не закоммичено» [{short(out)}]",
              (1, True), (rc, "не закоммичено" in out))

    s = yard.stand()
    s.yes("выкат", s.deploy_subject())
    rc, out = s.gate_deploy("--выкат", str(s.prod), s.prod_head())
    check(f"3н0) --выкат <то же дерево> <тот же sha> → rc 0 [{short(out)}]", 0, rc)
    other = s.root / "other"
    other.mkdir()
    git(other, "init", "-q", "-b", "master")
    other_sha = commit(other, "чужое дерево")
    rc, out = s.gate_deploy("--выкат", str(other), other_sha)
    check(f"3н) Н-3: --выкат <чужое дерево> <его sha> при «Да» на дерево конфига → rc 1 «не тот» [{short(out)}]",
          (1, True), (rc, "не тот" in out))
    commit(s.prod, "коммит между sha скрипта и воротами")
    rc, out = s.gate_deploy("--выкат", str(s.prod), git(s.prod, "rev-parse", "HEAD~1"))
    check(f"3н2) Н-3: --выкат с прежним sha, HEAD ушёл вперёд → rc 1 [{short(out)}]", 1, rc)

    s = yard.stand()
    rc, out, nonce = s.ask("--вид", "выкат", "--почему", "проба выката")
    answer = s.deliver(nonce) if nonce else f"запроса нет: {short(out)}"
    rc, out = s.gate_deploy()
    check(f"3о) полный путь ask → unsent → sent → judge «Да» → ворота rc 0 (ответ «{answer}») [{short(out)}]",
          ("Принято", 0), (answer, rc))
    s = yard.stand()
    rc, out, nonce = s.ask("--вид", "выкат", "--почему", "проба выката")
    answer = s.deliver(nonce, "n") if nonce else f"запроса нет: {short(out)}"
    rc, out = s.gate_deploy()
    check(f"3п) полный путь, «Нет» → ворота rc 1 [{short(out)}]", ("Отказ записан", 1), (answer, rc))


# ── 4. ворота публикации ─────────────────────────────────────────────────────
def probe_publish(yard: Yard) -> None:
    print("— 4. ворота --действие публикация --публикация <пакет> судят кнопку")
    s = yard.stand(publish=True)
    s.yes("публикация", s.publish_subject())
    rc, out = s.gate_publish()
    check(f"4а) «Да» на предмет публикации → rc 0 «согласие кнопкой» [{short(out)}]", (0, True),
          (rc, "согласие кнопкой" in out))
    check("4а) ворота печатают «предмет: <7 полей>» для сверки перед пушем", True,
          f"предмет: {s.publish_subject()}" in out)
    rc, out = s.gate("перепись")
    check(f"4а2) то же «Да» на публикацию НЕ открывает перепись → rc 1 [{short(out)}]", 1, rc)

    s = yard.stand(publish=True)
    s.yes("публикация", s.publish_subject())
    commit(s.pkg, "пакет 3 после «Да»")
    rc, out = s.gate_publish()
    check(f"4б) новый коммит пакета → rc 1 «нет согласия» [{short(out)}]", (1, True), (rc, "нет согласия" in out))

    s = yard.stand(publish=True)
    s.yes("публикация", s.publish_subject())
    other = s.root / "other"
    git(s.root, "clone", "-q", s.url, str(other))
    commit(other, "чужая версия на публичном")
    git(other, "push", "-q", "origin", "HEAD:refs/heads/master")
    rc, out = s.gate_publish()
    check(f"4в) вершина публичной ветки сдвинута → rc 1 «нет согласия» [{short(out)}]", (1, True),
          (rc, "нет согласия" in out))

    s = yard.stand(publish=True)
    s.yes("выкат", s.publish_subject())
    rc, out = s.gate_publish()
    check(f"4г) «Да» вида «выкат» с той же строкой → rc 1 [{short(out)}]", (1, True), (rc, "нет согласия" in out))

    s = yard.stand(publish=True)
    s.yes("публикация", s.publish_subject())
    rc, out = s.gate("публикация")
    check(f"4д) без ключа --публикация «Да» → rc 1 «кнопки нет» [{short(out)}]", (1, True), (rc, "кнопки нет" in out))

    # Текст владельца публикацию не открывает никогда; стенд 06.11 — дословно.
    for words in ("да, публикуй", "публикуй к вечеру"):
        s = yard.stand(publish=True)
        s.text(words, ago_s=60)
        rc, out = s.gate_publish()
        check(f"4е0) БОЛЬНОЙ СЛУЧАЙ: текстовое «{words}» без кнопок → rc 1, отказ называет кнопку "
              f"[{short(out)}]", (1, True), (rc, "кнопк" in out))
    s = yard.stand(publish=True)
    s.text("да, публикуй", ago_s=120)
    s.no("публикация", s.publish_subject(), ago_s=60)
    rc, out = s.gate_publish()
    check(f"4е) текстовое «да», затем «Нет» кнопкой → rc 1 «нажал „Нет“» [{short(out)}]", (1, True),
          (rc, "нажал „Нет“" in out))

    s = yard.stand(publish=True)
    s.text("да, публикуй", ago_s=180)
    s.no("публикация", s.publish_subject(), ago_s=120)
    commit(s.pkg, "пакет 3 после «Нет»")
    rc, out = s.gate_publish()
    check(f"4ж) Н-1: текст «да» → «Нет» на P → коммит пакета Q → rc 1, кнопки на Q нет [{short(out)}]",
          (1, True), (rc, "кнопки «Да» на этот предмет нет" in out))

    s = yard.stand(publish=True)
    s.yes("публикация", s.publish_subject(), ago_s=40 * 60)
    rc, out = s.gate_publish()
    check(f"4л) Н-7: «Да» 40 мин назад → rc 0 [{short(out)}]", 0, rc)
    s = yard.stand(publish=True)
    s.yes("публикация", s.publish_subject(), ago_s=61 * 60)
    rc, out = s.gate_publish()
    check(f"4л2) Н-7: «Да» 61 мин назад → rc 1 [{short(out)}]", (1, True), (rc, "нет согласия" in out))

    s = yard.stand(publish=True)
    s.yes("публикация", s.publish_subject(), ago_s=120)
    s.text("стоп, не публикуй", ago_s=60)
    rc, out = s.gate_publish()
    check(f"4н) «Да», затем текстом «стоп, не публикуй» → rc 1 «отозвано словами» [{short(out)}]",
          (1, True), (rc, "отозвано словами" in out))

    s = yard.stand(publish=True)
    s.yes("публикация", s.publish_subject())
    git(s.build, "config", "remote.origin.pushurl", s.url)
    rc, out = s.gate_publish()
    check(f"4о) pushurl в сборке после «Да» → rc 1 «перенаправлен» [{short(out)}]", (1, True),
          (rc, "перенаправлен" in out))

    s = yard.stand(publish=True)
    rc, out, nonce = s.ask("--вид", "публикация", "--репо", str(s.pkg), "--почему", "проба публикации")
    answer = s.deliver(nonce) if nonce else f"запроса нет: {short(out)}"
    rc, out = s.gate_publish()
    check(f"4п) полный путь ask → judge «Да» → ворота публикации rc 0 (ответ «{answer}») [{short(out)}]",
          ("Принято", 0), (answer, rc))


# ── 4ср. поезд: предмет — срез пакета, но не любой коммит его истории ──────────
def probe_slice(yard: Yard) -> None:
    print("— 4ср. --срез: HEAD пакета или срез зелёного хода поезда в сроке; строка личности — по срезу")
    refused = "нет зелёного хода поезда"
    s = yard.stand(publish=True)
    old = git(s.pkg, "rev-parse", "HEAD~1")
    s.yes("публикация", s.publish_subject(old))
    rc, out = s.gate_publish("--срез", old)
    check(f"4р) БОЛЬНОЙ СЛУЧАЙ: старый коммит пакета, не названный ходом поезда → rc 1 «{refused}» "
          f"[{short(out)}]", (1, True), (rc, refused in out))
    s.train_run(old)
    rc, out = s.gate_publish("--срез", old)
    check(f"4р2) тот же коммит — срез зелёного хода поезда → rc 0 [{short(out)}]", 0, rc)
    s.train_run(git(s.pkg, "rev-parse", "HEAD"))
    rc, out = s.gate_publish("--срез", old)
    check(f"4р3) БОЛЬНОЙ СЛУЧАЙ: кнопка на срез A, затем ход --проверка --поезд на срезе B → A принят "
          f"[{short(out)}]", 0, rc)
    for gates, ago_s, what in (("красный выбор", 0, "у среза только ход с красными воротами"),
                               ("зелёные", 25 * 3600, "зелёный ход среза старше суток")):
        s = yard.stand(publish=True)
        old = git(s.pkg, "rev-parse", "HEAD~1")
        s.yes("публикация", s.publish_subject(old))
        s.train_run(old, gates, ago_s)
        rc, out = s.gate_publish("--срез", old)
        check(f"4р4) БОЛЬНОЙ СЛУЧАЙ: {what} → rc 1 «{refused}» [{short(out)}]", (1, True), (rc, refused in out))

    # Журнал поезда не охраняется: запись из будущего не годна бессрочно.
    s = yard.stand(publish=True)
    old = git(s.pkg, "rev-parse", "HEAD~1")
    s.yes("публикация", s.publish_subject(old))
    s.train_run(old, "зелёные", -3600)
    rc, out = s.gate_publish("--срез", old)
    check(f"4р5) БОЛЬНОЙ СЛУЧАЙ: зелёный ход среза записан на час вперёд → rc 1 «{refused}» [{short(out)}]",
          (1, True), (rc, refused in out))

    # Срез старше уже опубликованного — откат копий: прошлый выпуск собран из HEAD пакета, срез — его предок.
    s = yard.stand(publish=True)
    old = git(s.pkg, "rev-parse", "HEAD~1")
    head = git(s.pkg, "rev-parse", "HEAD")
    commit(s.build, f"версия от 2026-11-02, пакет {head[:7]}", "README.md", "сборка 2\n")
    git(s.build, "push", "-q", "origin", "HEAD:refs/heads/master")
    s.train_run(old)
    s.yes("публикация", s.publish_subject(old))
    rc, out = s.gate_publish("--срез", old)
    check(f"4р6) БОЛЬНОЙ СЛУЧАЙ: срез старше прошлого выпуска → rc 1 «не потомок прошлого выпуска» [{short(out)}]",
          (1, True), (rc, "не потомок прошлого выпуска" in out))

    s = yard.stand(publish=True)
    git(s.pkg, "switch", "-q", "-c", "side")
    side = commit(s.pkg, "боковая ветка пакета")
    git(s.pkg, "switch", "-q", "master")
    s.train_run(side)
    s.yes("публикация", s.publish_subject(side))
    rc, out = s.gate_publish("--срез", side)
    check(f"4с) БОЛЬНОЙ СЛУЧАЙ: срез хода поезда не в истории пакета → rc 1 «нет в истории» [{short(out)}]",
          (1, True), (rc, "нет в истории" in out))

    # Просьба кнопки называет смену личности СРЕЗА: HEAD пакета после среза едет следующим поездом.
    for published, want, what in (("ядро 1\n", False, "срез без смены личности, HEAD со сменой → строки нет"),
                                  ("ядро 2\n", True, "срез со сменой личности, HEAD без → строка есть")):
        s = yard.stand(publish=True)
        (s.pkg / "harness" / "self").mkdir(parents=True)
        cut = commit(s.pkg, "срез: слой 1", "harness/self/core.json", "ядро 1\n")
        commit(s.pkg, "после среза: правка личности", "harness/self/core.json", "ядро 2\n")
        manifest = s.build / "harness" / "self" / "MANIFEST.sha256"
        manifest.parent.mkdir(parents=True)
        manifest.write_text(f"{hashlib.sha256(published.encode()).hexdigest()}  core.json\n", encoding="utf-8")
        s.train_run(cut)
        rc, out, _nonce = s.ask("--вид", "публикация", "--предмет-двери", s.publish_subject(cut),
                                "--почему", "проба среза")
        check(f"4т) {what} [{short(out)}]", (0, want), (rc, "меняются личность/стандарты: core.json" in out))


# ── 5. сверка перед пушем (Н-6) ──────────────────────────────────────────────
def probe_verify(yard: Yard) -> None:
    print("— 5. door_subjects.py сверить-публикацию: перед пушем предмет тот же, чужих коммитов нет")

    def verify(s: Stand, locked: str) -> tuple[int | None, str]:
        return s.run(["python3", str(DOORS), "сверить-публикацию", locked, str(s.pkg), str(s.build),
                      "origin", "master"])

    s = yard.stand(publish=True)
    locked = s.publish_subject()
    commit(s.build, "версия от 2026-11-05, пакет свой", "VERSION", "2\n")
    rc, out = verify(s, locked)
    check(f"5а) только свой коммит версии поверх одобренной вершины → rc 0 [{short(out)}]", 0, rc)
    s = yard.stand(publish=True)
    locked = s.publish_subject()
    rc, out = verify(s, locked)
    check(f"5а2) повтор упавшей отправки: HEAD сборки = одобренная вершина → rc 0 [{short(out)}]", 0, rc)
    # Согласие взято, когда в сборке висел неотправленный след оборванной отправки; publish.sh
    # ставит сборку на опубликованное и коммитит поверх него — уезжает лишь свой коммит.
    s = yard.stand(publish=True)
    published = git(s.build, "rev-parse", "HEAD")
    commit(s.build, "версия от 2026-11-04, пакет обрыв", "VERSION", "1\n")
    locked = s.publish_subject()
    git(s.build, "reset", "-q", "--soft", published)
    commit(s.build, "версия от 2026-11-05, пакет свой", "VERSION", "2\n")
    rc, out = verify(s, locked)
    check(f"5а3) след оборванной отправки снят, свой коммит поверх опубликованного → rc 0 [{short(out)}]", 0, rc)

    s = yard.stand(publish=True)
    locked = s.publish_subject()
    commit(s.build, "чужой коммит в сборке после «Да»")
    commit(s.build, "версия от 2026-11-05, пакет свой", "VERSION", "2\n")
    rc, out = verify(s, locked)
    check(f"5б) чужой коммит в сборке после «Да» → rc 1 «не одобрял» [{short(out)}]", (1, True),
          (rc, "не одобрял" in out))

    s = yard.stand(publish=True)
    locked = s.publish_subject()
    commit(s.pkg, "пакет 3 после замка")
    rc, out = verify(s, locked)
    check(f"5в) пакет сдвинут после замка → rc 1 «изменилось: sha» [{short(out)}]", (1, True),
          (rc, "изменилось: sha" in out))

    s = yard.stand(publish=True)
    locked = s.publish_subject()
    git(s.build, "config", "remote.origin.pushurl", s.url)
    rc, out = verify(s, locked)
    check(f"5г) pushurl в сборке после замка 2 → rc 1 «перенаправлен» [{short(out)}]", (1, True),
          (rc, "перенаправлен" in out))


# ── 6. publish.sh: замок 2 по коду возврата ──────────────────────────────────
STUB_GUARD = """import os, sys
with open(os.environ["PROBA_GUARD_ARGV"], "a", encoding="utf-8") as fh:
    fh.write(" ".join(sys.argv[1:]) + "\\n")
mode = os.environ.get("PROBA_GUARD_MODE", "")
if mode == "rc0":
    print("предмет: проба-предмет")
    sys.exit(0)
if mode == "rc1":
    print("кнопки нет: проба другого текста отказа")
    sys.exit(1)
if mode == "rc2":
    print("незнакомый ключ --публикация; известны: --силой")
    sys.exit(2)
raise RuntimeError("ворота упали")
"""


def door_project(project: Path) -> Path:
    """Проект стенда для publish.sh: дверь — КОПИЯ файлом, свои заглушки стенда, прочее ссылками.

    Скрипты дверь зовёт рядом с собой (readlink -f, АР-2), конфиг берёт своей дверью (АР-3):
    настоящий publish.sh позвал бы настоящие ворота и tg_send.sh и взял бы паспорт машины.
    Копия вне PROJECT_DIR машины верит HARNESS_DOOR_STAND_HOME (паспорт стенда)."""
    scripts = project / "scripts"
    for entry in SCRIPTS.iterdir():
        target = scripts / entry.name
        if target.exists() or entry.name.startswith("."):
            continue
        if entry.name == "publish.sh":
            shutil.copy2(entry, target)
        elif entry.name == "tg_send.sh":
            target.write_text(f'#!/bin/sh\necho "$*" >> "{project.parent}/tg-sent"\n', encoding="utf-8")
            target.chmod(0o755)
        else:
            target.symlink_to(entry)
    return scripts / "publish.sh"


def probe_lock(yard: Yard) -> None:
    print("— 6. publish.sh: замок 2 судит код возврата ворот (hr.publish-judges-gate-by-text)")
    s = yard.stand(publish=True)
    publish_stand(s)   # ранний суд заметок собирает пакет до ворот: пакет обязан собираться
    project = s.root / "project"
    (project / "scripts").mkdir(parents=True, exist_ok=True)
    (project / "scripts" / "gates.sh").write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    (project / "scripts" / "deploy_guard.py").write_text(STUB_GUARD, encoding="utf-8")
    door = door_project(project)
    with open(s.root / "harness.conf", "a", encoding="utf-8") as fh:
        fh.write('PUBLIC_COMMIT_EMAIL="proba@stand.invalid"\nPUBLIC_COMMIT_NAME="proba"\n')
    argv_log = s.root / "guard-argv.txt"
    for mode, label in (("rc1", "rc 1 с другим текстом отказа «кнопки нет: …»"),
                        ("rc2", "rc 2 «незнакомый ключ»"), ("boom", "упавший python (исключение)"),
                        ("rc0", "rc 0")):
        env = dict(s.env, PROJECT_DIR=str(project), STARTER_DIR=str(s.pkg),
                   PROBA_GUARD_MODE=mode, PROBA_GUARD_ARGV=str(argv_log))
        rc, out = s.run(["bash", str(door), "--проверка"], env=env, timeout=120)
        passed = "замок 2 · согласие владельца на публикацию есть" in out
        if mode == "rc0":
            check(f"6г) охранный: ворота {label} → замок 2 пройден [{short(out)}]", True, passed)
        else:
            check(f"6) ворота {label} → publish.sh rc 1, замок 2 не пройден [{short(out)}]", (1, False), (rc, passed))
    calls = argv_log.read_text(encoding="utf-8").splitlines() if argv_log.exists() else []
    # Спека §4: кнопку просит только боевой прогон; --проверка ворота зовёт без --просить.
    check(f"6д) ворота получили --публикация <пакет> и НЕ получили --просить при --проверка "
          f"[{calls[-1:] or calls}]",
          True, bool(calls) and all(f"--публикация {s.pkg}" in c and "--просить" not in c for c in calls))


# ── 7. publish.sh: перед пушем пакет и предмет те же ────────────────────────
def publish_stand(s: Stand, released: bool = False) -> dict:
    """Двор как у самотеста publish.sh: пакет с harness/, заметками и данными сборки.

    released — у публичного есть прошлый выпуск: коммит с VERSION 0.1.0 и тегом v0.1.0 у удалённого
    (release_tags.last_release). Без него замок 6г идёт «прошлого выпуска нет» и судью не зовёт;
    с ним новый номер — 0.1.1, а чек-лист судит живое по разнице выпусков."""
    if released:
        (s.build / "VERSION").write_text("0.1.0\n", encoding="utf-8")
        commit(s.build, "выпуск 0.1.0", "README.md", "сборка выпуска\n")
        git(s.build, "tag", "v0.1.0")
        git(s.build, "push", "-q", "origin", "HEAD:refs/heads/master", "v0.1.0")
    number = "0.1.1" if released else "0.1.0"
    pkg = s.pkg
    for rel, text in (("harness/CLAUDE.md", "# харнес\n@STATE.md\n"), ("harness/STATE.md", "состояние\n"),
                      ("harness/память/TONE.md", "# ТОН\nзамер речи\n"),
                      ("harness/шаблоны-задач/ТОН-заготовка.md", "# ТОН\n\n<!-- потолки: мягкий=700 жёсткий=1500 -->\n"),
                      ("harness/config/public-build.yaml",
                       "исключить: []\nзаменить_шаблоном:\n  harness/память/TONE.md: harness/шаблоны-задач/ТОН-заготовка.md\n"
                       "обезличить_ключи: [PROJECT_DIR]\nоставить: [harness/CLAUDE.md]\n"),
                      ("ЧТО-НОВОГО.md", f"# Что нового\n\n## 2026-11-05 — Выпуск {number}: кнопки на двери\n\n### Исправлено\n\n"
                       "- Сессия больше не обрывается.\n\n### Что изменилось для вас\n\n- Ничего делать не нужно.\n")):
        path = pkg / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    git(pkg, "add", "-A")
    git(pkg, "commit", "-q", "-m", "пакет: двор публикации")
    passport = s.root / "паспорт.conf"
    passport.write_text(f'PROJECT_DIR="{SCRIPTS.parent}"\nAGENT_USER="подставной"\nLOG_DIR="{s.log}"\n'
                        f'PROJECT_NAME="Подставной"\nTG_CHAT_ID="100000001"\nPRODUCT_DIR="tovar"\n'
                        f'RELEASE_SIGNING_KEY_FILE="{s.root / "ключ-выпуска"}"\n', encoding="utf-8")
    # Тег выпуска подписывается до пуша (П10): у двора свой ключ, ключа машины проба не касается.
    subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", "proba", "-f", str(s.root / "ключ-выпуска")],
                   check=True, stdin=subprocess.DEVNULL)
    # Сборка — клон публичного с меткой каталога сборки: коммит версии ляжет поверх вершины.
    (s.build / ".публичная-сборка").write_text("", encoding="utf-8")
    return {"passport": passport}


# Обёртка check-public-clean.py в зеркале проекта: после ВТОРОГО её зова (замок 6б) пакет
# сдвигается — это окно между последним замком и пушем, его видит только сверка перед пушем.
LATE_CLEAN = """import os, runpy, subprocess, sys
counter = os.environ["PROBA_LATE_COUNT"]
with open(counter, "a", encoding="utf-8") as fh:
    fh.write("1\\n")
real = os.environ["PROBA_REAL_CLEAN"]
sys.argv[0] = real
try:
    runpy.run_path(real, run_name="__main__")
finally:
    pkg = os.environ.get("PROBA_LATE_PKG")
    if pkg and len(open(counter, encoding="utf-8").read().split()) == 2:
        subprocess.run(["git", "-C", pkg, "commit", "-q", "--allow-empty", "-m", "пакет: коммит во время публикации"],
                       check=True)
"""
LATE_NAME = "check-public-clean.py"


def mirror_project(s: Stand) -> Path:
    """Проект-зеркало: всё ссылками на дерево пробы, кроме обёртки судьи чистоты."""
    mirror = s.root / "mirror"
    (mirror / "scripts").mkdir(parents=True)
    for entry in SCRIPTS.parent.iterdir():
        if entry.name != SCRIPTS.name:
            (mirror / entry.name).symlink_to(entry)
    for entry in SCRIPTS.iterdir():
        if entry.name != LATE_NAME:
            (mirror / "scripts" / entry.name).symlink_to(entry)
    (mirror / "scripts" / LATE_NAME).write_text(LATE_CLEAN, encoding="utf-8")
    return mirror


# Подставной судья типовой копии (замок 6г) — та же дверь TYPICAL_COPY_CHECK, что у самотеста
# publish.sh: настоящий стенд весит гигабайт и идёт своей пробой, а предмет здесь — согласие.
# Код — из файла PROBA_TYPICAL_RC (нет файла — 0), доводы — в PROBA_TYPICAL_ARGS.
TYPICAL_STUB = """import os, pathlib, sys
pathlib.Path(os.environ["PROBA_TYPICAL_ARGS"]).write_text(" ".join(sys.argv[1:]), encoding="utf-8")
rc_file = pathlib.Path(os.environ["PROBA_TYPICAL_RC"])
rc = int(rc_file.read_text()) if rc_file.exists() else 0
print("типовая копия: новая красная (подставной)" if rc else "типовая копия: новых красных нет (подставной)")
sys.exit(rc)
"""


# Берутся ВСЕ определения функций publish.sh, а не список имён: опубликовать_сборку зовёт
# вынесенные замки (lock_secrets, lock_clean…), список отставал от кода, и нехватка функции
# читалась «command not found» и отказом, а не судом. Код верхнего уровня (конфиг, поезд) не берётся.
# Функции лежат частями в lib/publish_*.sh: $1 — текст двери вместе с ними (demon_parts.text_at).
PUBLISH_FN = """set -uo pipefail
eval "$(awk '/^[^ #=]+\\(\\) *\\{/ { if ($0 ~ /\\}[ \\t]*(#.*)?$/) { print; next } f = 1 }
             f { print } f && /^}/ { f = 0 }' "$1")"
# Ручки 6г верхнего уровня (каталог вердиктов хода, хвост вывода судьи) функции читают под set -u.
CLEANUP_DIRS=()
eval "$(grep -E '^TYPICAL_[A-Z_]+=' "$1")"
trap 'rm -rf "${CLEANUP_DIRS[@]}"' EXIT
say() { printf '%s\\n' "$*"; }
опубликовать_сборку
"""


def probe_before_push(yard: Yard) -> None:
    print("— 7. publish.sh опубликовать_сборку: пакет сдвинут после замка — не отправлено")

    def run(s: Stand, extra: dict) -> tuple[int | None, str, int]:
        mirror = mirror_project(s)
        stub = s.root / "typical-stub.py"
        stub.write_text(TYPICAL_STUB, encoding="utf-8")
        # Функция зовёт скрипты от места двери ($SCRIPTS_REAL, АР-2): место — зеркало с обёрткой.
        env = dict(s.env, PROJECT_DIR=str(mirror), SCRIPTS_REAL=str(mirror / "scripts"),
                   TYPICAL_COPY_CHECK=str(stub), PROBA_TYPICAL_ARGS=str(s.root / "typical-args"),
                   PROBA_TYPICAL_RC=str(s.root / "typical-rc"),
                   PROBA_REAL_CLEAN=str(SCRIPTS / LATE_NAME),
                   PROBA_LATE_COUNT=str(s.root / f"clean-calls-{time.time_ns()}"),
                   PACKAGE_DIR=str(s.pkg), PUBLIC_BUILD_DIR=str(s.build),
                   PUBLIC_REMOTE="origin", PUBLIC_BRANCH="master", PUBLIC_COMMIT_NAME="proba",
                   PUBLIC_COMMIT_EMAIL="proba@stand.invalid", PUBLIC_PASPORT=str(s.root / "паспорт.conf"), **extra)
        door_text = s.root / "publish-text.sh"
        door_text.write_text(demon_parts.text_at(PUBLISH), encoding="utf-8")
        before = int(git(s.public, "rev-list", "--count", "master"))
        rc, out = s.run(["bash", "-c", PUBLISH_FN, "publish-fn", str(door_text)], env=env, timeout=300)
        return rc, out, int(git(s.public, "rev-list", "--count", "master")) - before

    s = yard.stand(publish=True)
    publish_stand(s, released=True)
    head = git(s.pkg, "rev-parse", "HEAD")
    rc, out, pushed = run(s, {"PAKET_SHA": head})
    check(f"7а) охранный: PAKET_SHA = HEAD пакета → отправлено [{short(out[-300:])}]", (0, 1), (rc, pushed))
    judged = (s.root / "typical-args").read_text(encoding="utf-8") if (s.root / "typical-args").exists() else ""
    check(f"7а2) замок 6г судил выпуск: судья типовой копии зван с --старое и --новое [{short(judged)}]",
          (True, True), ("--старое" in judged, "--новое" in judged))

    # БОЛЬНОЙ (замок 6г): подставной судья нашёл новую красную — выпуск не уходит. Без этого
    # случая дверь стенда могла бы молча вырезать замок, и зелёные 7а–7в его не заметили бы.
    s = yard.stand(publish=True)
    publish_stand(s, released=True)
    (s.root / "typical-rc").write_text("1", encoding="utf-8")
    rc, out, pushed = run(s, {"PAKET_SHA": git(s.pkg, "rev-parse", "HEAD")})
    check(f"7г) замок 6г: типовая копия с новой красной → отказ, не отправлено [{short(out[-300:])}]",
          (1, True, 0), (rc, "типовая чистая копия не обновилась" in out, pushed))

    s = yard.stand(publish=True)
    publish_stand(s, released=True)
    approved = git(s.pkg, "rev-parse", "HEAD")
    rc, out, pushed = run(s, {"PAKET_SHA": approved, "PROBA_LATE_PKG": str(s.pkg)})
    check(f"7б) пакет сдвинут после замков 4-6, перед пушем → «пакет сдвинулся», не отправлено [{short(out[-300:])}]",
          (1, True, 0), (rc, "пакет сдвинулся" in out, pushed))

    s = yard.stand(publish=True)
    publish_stand(s, released=True)
    head = git(s.pkg, "rev-parse", "HEAD")
    locked = s.publish_subject()
    rc, out, pushed = run(s, {"PAKET_SHA": head, "PREDMET_ZAMKA": locked})
    check(f"7в0) охранный: предмет замка 2 = пересчёт перед пушем → отправлено [{short(out[-300:])}]",
          (0, 1), (rc, pushed))
    s = yard.stand(publish=True)
    publish_stand(s, released=True)
    head = git(s.pkg, "rev-parse", "HEAD")
    locked = s.publish_subject()
    commit(s.build, "чужой коммит в сборке после замка 2")
    rc, out, pushed = run(s, {"PAKET_SHA": head, "PREDMET_ZAMKA": locked})
    check(f"7в) Н-6: чужой коммит в сборке после замка 2 → «предмет публикации изменился», "
          f"не отправлено [{short(out[-300:])}]", (1, True, 0), (rc, "предмет публикации изменился" in out, pushed))


# ── 8. build-public: git replace не подменяет содержимое (Н-5) ──────────────
def probe_build(yard: Yard) -> None:
    print("— 8. build-public.py --коммит: архив без подмены объектов")
    s = yard.stand(publish=True)
    publish_stand(s)
    good = commit(s.pkg, "пакет: честный файл", "harness/dver.md", "good\n")
    git(s.pkg, "checkout", "-q", "-b", "evil")
    evil = commit(s.pkg, "пакет: подмена", "harness/dver.md", "EVIL\n")
    git(s.pkg, "checkout", "-q", "master")
    git(s.pkg, "replace", good, evil)
    seen = git(s.pkg, "show", "HEAD:harness/dver.md")
    check("8а) контроль стенда: git replace действует — HEAD показывает EVIL", "EVIL", seen)
    for label, extra in (("--коммит <sha>", ["--коммит", good]), ("без --коммит (HEAD)", [])):
        out_dir = s.root / f"build-{len(extra)}"
        out_dir.mkdir()
        (out_dir / ".публичная-сборка").write_text("", encoding="utf-8")
        env = dict(s.env)
        env.pop("GIT_NO_REPLACE_OBJECTS", None)
        rc, out = s.run(["python3", str(BUILD_PUBLIC), "--пакет", str(s.pkg), "--куда", str(out_dir),
                         "--паспорт", str(s.root / "паспорт.conf"), *extra], env=env, timeout=180)
        try:
            built = (out_dir / "harness" / "dver.md").read_text(encoding="utf-8").strip()
        except OSError:
            built = f"файла нет; rc {rc}: {short(out)}"
        check(f"8б) {label}: в сборке настоящее содержимое «good», не подмена", "good", built)


# ── 9. одобрение спеки кнопкой ───────────────────────────────────────────────
STUB_ASK = """import os, sys
with open(os.environ["PROBA_ASK_ARGV"], "a", encoding="utf-8") as fh:
    fh.write(" ".join(sys.argv[1:]) + "\\n")
print("[согласие кнопкой] запрос записан (заглушка стенда)")
"""


class SpecStand:
    """Копия spec_approval.py, ask-consent.py и lib/ рядом со своей картой и спекой:
    карточку и файл спеки механизм ищет от своего корня."""

    def __init__(self, yard: Yard, stub_ask: bool = False) -> None:
        self.s = yard.stand()
        self.tree = self.s.root / "tree"
        scripts = self.tree / "scripts"
        scripts.mkdir(parents=True)
        shutil.copy2(SPEC_APPROVAL, scripts / SPEC_APPROVAL.name)
        if stub_ask:
            (scripts / ASK.name).write_text(STUB_ASK, encoding="utf-8")
        else:
            shutil.copy2(ASK, scripts / ASK.name)
        shutil.copytree(LIB, scripts / "lib", ignore=shutil.ignore_patterns("__pycache__"))
        self.spec = self.tree / ".tasks" / TASK / "spec.md"
        self.spec.parent.mkdir(parents=True)
        self.spec.write_text("# Спека стенда\n\nРедакция 1.\n", encoding="utf-8")
        (self.tree / "dev-map.yaml").write_text(
            f"lines:\n- id: {TASK}\n  title: Проба двери спеки\n  status: plan\n"
            f"  spec: .tasks/{TASK}/spec.md\n", encoding="utf-8")
        self.journal = self.s.log / "спеки-владельцу.jsonl"
        self.argv = self.s.root / "ask-argv.txt"
        self.env = dict(self.s.env, PROBA_ASK_ARGV=str(self.argv))

    def subject(self) -> str:
        return f"{TASK} {hashlib.sha256(self.spec.read_bytes()).hexdigest()}"

    def sent(self, ago_s: float) -> None:
        with open(self.journal, "a", encoding="utf-8") as fh:
            fh.write(json.dumps({"ts": now_iso(ago_s), "событие": "отправлена", "задача": TASK,
                                 "файл": f".tasks/{TASK}/spec.md"}, ensure_ascii=False) + "\n")

    def approved_by_text(self, ago_s: float) -> None:
        with open(self.journal, "a", encoding="utf-8") as fh:
            fh.write(json.dumps({"ts": now_iso(), "событие": "одобрена", "задача": TASK, "слово": "да",
                                 "сказано": now_iso(ago_s)}, ensure_ascii=False) + "\n")

    def inbox(self, words: str, ago_s: float) -> None:
        box = self.s.log / "inbox"
        box.mkdir(exist_ok=True)
        path = box / f"{time.time_ns()}.txt"
        path.write_text(words, encoding="utf-8")
        when = time.time() - ago_s
        os.utime(path, (when, when))

    def ask(self, *args: str) -> tuple[int | None, str]:
        """ask-consent копии дерева раннером с носителем стенда."""
        return self.s.run(["python3", "-c", DOOR_RUNNER, str(self.tree / "scripts" / "lib"), self.s.carrier,
                           str(self.tree / "scripts" / ASK.name), *args], env=self.env)

    def state(self) -> tuple[int | None, str]:
        return self.s.run(["python3", "-c", DOOR_RUNNER, str(self.tree / "scripts" / "lib"), self.s.carrier,
                           str(self.tree / "scripts" / SPEC_APPROVAL.name), "--состояние", TASK], env=self.env)

    def records(self) -> list[dict]:
        try:
            return [json.loads(line) for line in self.journal.read_text(encoding="utf-8").splitlines() if line.strip()]
        except OSError:
            return []


class QueueSpecStand(SpecStand):
    """Стенд 9а1: дерево — git-репо, в карте master карточки нет, спека — в ветках заявок очереди
    слияния. Каталог очереди свой и лежит НЕ в LOG_DIR стенда: механизм обязан взять его из
    HARNESS_MERGE_QUEUE_DIR, а не молча из LOG_DIR (и тем более не из боевой очереди)."""

    def __init__(self, yard: Yard) -> None:
        super().__init__(yard)
        self.card_map = (self.tree / "dev-map.yaml").read_text(encoding="utf-8")
        self.spec.unlink()
        (self.tree / "dev-map.yaml").write_text(
            "lines:\n- id: proba.other\n  title: Чужая задача\n  status: plan\n", encoding="utf-8")
        self.queue = self.s.root / "merge-queue"
        self.env["HARNESS_MERGE_QUEUE_DIR"] = str(self.queue)
        git(self.tree, "init", "-q", "-b", "master")
        git(self.tree, "add", "dev-map.yaml")
        git(self.tree, "commit", "-q", "-m", "master без карточки")

    def branch(self, name: str, text: str | None) -> None:
        """Коммит в ветку name (создаёт от master): карточка + спека с текстом text; None — пустой коммит."""
        if name in git(self.tree, "branch", "--format=%(refname:short)").split():
            git(self.tree, "checkout", "-q", name)
        else:
            git(self.tree, "checkout", "-q", "-b", name, "master")
        if text is None:
            git(self.tree, "commit", "-q", "--allow-empty", "-m", "ветка без спеки")
        else:
            (self.tree / "dev-map.yaml").write_text(self.card_map, encoding="utf-8")
            # Уход на master снёс каталог спеки вместе с файлом: git пустых каталогов не держит.
            self.spec.parent.mkdir(parents=True, exist_ok=True)
            self.spec.write_text(text, encoding="utf-8")
            git(self.tree, "add", "dev-map.yaml", str(self.spec.relative_to(self.tree)))
            git(self.tree, "commit", "-q", "-m", f"спека {name}")
        git(self.tree, "checkout", "-q", "master")

    def broken_map(self, name: str) -> None:
        """Ветка, где dev-map.yaml обрезан посреди списка: чужой вход, который кнопка не контролирует."""
        git(self.tree, "checkout", "-q", "-b", name, "master")
        (self.tree / "dev-map.yaml").write_text("a: [\n", encoding="utf-8")
        git(self.tree, "commit", "-q", "-am", "битая карта")
        git(self.tree, "checkout", "-q", "master")

    def button_text(self, subject: str) -> str | None:
        """Текст кнопки, которую unsent копии дерева отдал бы на отправку; None — не отдал."""
        rows = self.s.unsent(self.tree / "scripts" / "lib" / BUTTONS.name, env=self.env)
        return next((r.get("text") for r in rows if r.get("target") == f"спека:{subject}"), None)

    def request(self, name: str, sub: str = "заявки") -> Path:
        """Заявка в формате merge-queue.py; «дерево» — приманка с ДРУГИМ, незакоммиченным
        текстом: очередь сливает ветку, а не рабочие файлы дерева."""
        decoy = self.s.root / f"wt-{name}"
        (decoy / ".tasks" / TASK).mkdir(parents=True, exist_ok=True)
        (decoy / "dev-map.yaml").write_text(self.card_map, encoding="utf-8")
        (decoy / ".tasks" / TASK / "spec.md").write_text("# Приманка дерева\n", encoding="utf-8")
        path = self.queue / sub / f"{time.time_ns()}-{name}.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"ветка": name, "дерево": str(decoy), "pid": 1, "подано": now_iso(),
                                    "попыток": 0}, ensure_ascii=False), encoding="utf-8")
        return path

    def target(self) -> tuple[int | None, str | None, str]:
        """rc ask-consent и цель НОВОГО запроса (None — запроса не легло). Журнал запросов
        стенда пуст перед каждым спросом: открытый запрос на ту же цель дал бы повтор (код 3)
        без новой строки, и равенство целей между шагами было бы не проверить."""
        (self.s.log / "consent-requests.jsonl").write_text("", encoding="utf-8")
        rc, out = self.ask("--вид", "спека", "--предмет", TASK, "--почему", "Проба спеки из очереди")
        got = self.s.requests()
        return rc, (got[-1].get("цель") if got else None), out


def subject_of(text: str) -> str:
    return f"{TASK} {hashlib.sha256(text.encode('utf-8')).hexdigest()}"


def probe_spec_queue(yard: Yard) -> None:
    """9а1: спека лежит только в ветке поданной заявки очереди слияния (владелец: «А куда
    кнопки делись?»). Предмет — тот же «<id> <sha256>», что после слияния текста в master."""
    text1, text2, text3 = ("# Спека из ветки\n\nРедакция 1.\n", "# Спека из ветки\n\nРедакция 2.\n",
                           "# Спека другой заявки\n")
    st = QueueSpecStand(yard)
    st.branch("feat-empty", None)
    st.request("feat-empty")
    rc, got, out = st.target()
    check(f"9а1д) ни в корне, ни в ветке заявки нет карточки → rc 2, запроса нет [{short(out)}]",
          (2, None), (rc, got))
    for path in st.queue.glob("*/*.json"):
        path.unlink()

    st.branch("feat-a", text1)
    req = st.request("feat-a")
    rc, got, out = st.target()
    check(f"9а1а) спека только в ветке заявки → rc 0, цель «<id> <sha256 текста ветки>» [{short(out)}]",
          (0, subject_of(text1)), (rc, got))
    edited = dt.datetime.fromtimestamp(int(git(st.tree, "log", "-1", "--format=%ct", "feat-a")))
    text = st.button_text(subject_of(text1)) or ""
    check(f"9а1а3) unsent отдаёт кнопку, «правлена» — время коммита ветки [{short(text)}]",
          True, f"правлена {edited:%Y-%m-%d %H:%M}" in text)
    st.broken_map("feat-bad")
    bad = st.request("feat-bad")
    rc, got, out = st.target()
    check(f"9а1ж) рядом заявка с битым dev-map.yaml → rc 0, цель по годной [{short(out)}]",
          (0, subject_of(text1)), (rc, got))
    check("9а1ж) битая карта чужой заявки не роняет unsent", True, st.button_text(subject_of(text1)) is not None)
    bad.unlink()
    taken = st.queue / "взяты" / req.name
    taken.parent.mkdir(parents=True, exist_ok=True)
    req.rename(taken)
    rc, got, out = st.target()
    check(f"9а1а2) заявка во взяты/ → та же цель [{short(out)}]", (0, subject_of(text1)), (rc, got))

    st.branch("feat-a", text2)
    rc, got, out = st.target()
    check(f"9а1в) правка текста в ветке → другая цель, sha нового текста [{short(out)}]",
          (0, subject_of(text2), True), (rc, got, got != subject_of(text1)))

    st.branch("feat-b", text2)
    second = st.request("feat-b")
    rc, got, out = st.target()
    check(f"9а1г0) две заявки, текст одинаковый → rc 0, та же цель [{short(out)}]",
          (0, subject_of(text2)), (rc, got))
    second.unlink()
    st.branch("feat-c", text3)
    third = st.request("feat-c")
    rc, got, out = st.target()
    check(f"9а1г) две заявки, тексты разные → rc 2 (неоднозначно), запроса нет [{short(out)}]",
          (2, None), (rc, got))
    third.unlink()

    taken.unlink()
    git(st.tree, "merge", "-q", "--no-ff", "-m", "слияние feat-a", "feat-a")
    rc, got, out = st.target()
    check(f"9а1б) тот же текст слит в master, очередь пуста → тот же предмет, что из ветки [{short(out)}]",
          (0, subject_of(text2)), (rc, got))
    st.request("feat-c")
    rc, got, out = st.target()
    check(f"9а1е) файл в корне master есть → очередь не смотрится, цель по корню [{short(out)}]",
          (0, subject_of(text2)), (rc, got))


def probe_spec(yard: Yard) -> None:
    print("— 9. одобрение спеки кнопкой (spec_approval)")
    st = SpecStand(yard)
    rc, out = st.ask("--вид", "спека", "--предмет", TASK, "--почему", "Проба двери спеки")
    got = st.s.requests()
    check(f"9а0) запрос --вид спека --предмет <id> → rc 0, цель «<id> <sha256>» [{short(out)}]",
          (0, st.subject()), (rc, got[-1].get("цель") if got else None))
    rows = [r for r in st.s.unsent(st.tree / "scripts" / "lib" / BUTTONS.name)
            if r.get("target") == f"спека:{st.subject()}"]
    text = rows[-1]["text"] if rows else ""
    check(f"9а0) текст: id, 8 знаков хэша, «24 ч» [{short(text)}]", (True, True, True),
          (TASK in text, st.subject().split(" ")[1][:8] in text, "24 ч" in text))
    st.spec.unlink()
    rc, out = st.ask("--вид", "спека", "--предмет", TASK, "--почему", "проба")
    check(f"9а0) нет файла спеки → rc 2 [{short(out)}]", 2, rc)
    try:
        probe_spec_queue(yard)
    except Exception as err:          # стенд 9а1 упал — красная строка, а не срыв всех случаев 9
        check("9а1) фикстура стенда очереди отработала", "без исключения", repr(err)[:300])

    st = SpecStand(yard)
    st.sent(ago_s=600)
    st.s.yes("спека", st.subject(), ago_s=300)
    rc, out = st.state()
    record = next((r for r in reversed(st.records()) if r.get("событие") == "одобрена"), {})
    check(f"9а) отправлена → «Да» кнопкой → --состояние одобрена [{short(out)}]", 0, rc)
    check("9а) запись: источник «кнопка», хэш текущей редакции, «слово» не пусто",
          ("кнопка", st.subject().split(" ")[1], True),
          (str(record.get("источник", ""))[:6], record.get("хэш"), bool(record.get("слово"))))

    st = SpecStand(yard)
    st.sent(ago_s=600)
    st.s.yes("спека", st.subject(), ago_s=300)
    first, _ = st.state()
    st.spec.write_text("# Спека стенда\n\nРедакция 2, правлена после «Да».\n", encoding="utf-8")
    rc, out = st.state()
    check(f"9б) Н-8: «Да» → проверка записала → правка файла → не одобрена [{short(out)}]", (0, 1), (first, rc))

    st = SpecStand(yard)
    st.s.yes("спека", st.subject(), ago_s=900)
    st.sent(ago_s=600)
    rc, out = st.state()
    check(f"9в) «Да» раньше отправки → не одобрена [{short(out)}]", 1, rc)

    st = SpecStand(yard)
    st.sent(ago_s=600)
    st.approved_by_text(ago_s=300)
    rc, out = st.state()
    check(f"9г0) охранный: текстовое одобрение записано, кнопок нет → одобрена [{short(out)}]", 0, rc)
    st.s.no("спека", st.subject(), ago_s=60)
    rc, out = st.state()
    check(f"9г) Н-8: текстовое одобрение → «Нет» кнопкой новее → не одобрена [{short(out)}]", 1, rc)

    st = SpecStand(yard)
    st.sent(ago_s=600)
    st.inbox("да", ago_s=300)
    rc, out = st.state()
    check(f"9д0) охранный: слово «да» владельца после отправки, кнопок нет → одобрена [{short(out)}]", 0, rc)
    st = SpecStand(yard)
    st.sent(ago_s=600)
    st.inbox("да", ago_s=300)
    st.s.no("спека", st.subject(), ago_s=120)
    rc, out = st.state()
    check(f"9д) слово «да» старше «Нет» кнопкой → не одобрена [{short(out)}]", 1, rc)
    st = SpecStand(yard)
    st.sent(ago_s=600)
    st.inbox("да", ago_s=300)
    st.s.no("спека", st.subject(), ago_s=120)
    st.spec.write_text("# Спека стенда\n\nРедакция 2 после «Нет».\n", encoding="utf-8")
    rc, out = st.state()
    check(f"9ж) Н-1: «Нет» на редакцию 1 → правка файла → слово «да» старше «Нет» → не одобрена [{short(out)}]",
          1, rc)

    for label, minutes, want in (("20 мин", 20, "Принято"), ("25 ч", 25 * 60, "Запрос устарел")):
        st = SpecStand(yard)
        nonce = secrets.token_urlsafe(16)
        with open(st.s.log / "consent-buttons.jsonl", "a", encoding="utf-8") as fh:
            fh.write(envelope(SENT, now_iso(minutes * 60), {"nonce": nonce, "вид": "спека", "цель": st.subject(),
                                                            "message_id": 4321, "from_id": None}) + "\n")
        answer = st.s.press(nonce, 4321)
        check(f"9е) нажатие «Да» на спеку через {label} после отправки → «{want}…» [{answer}]", True,
              str(answer).startswith(want))

    st = SpecStand(yard, stub_ask=True)
    # set_carrier ставит ЗАПРОС_КНОПКИ на обёртку к НАСТОЯЩЕМУ ask-consent — заглушка стенда
    # тогда молчит, и 9з/9з2 судили пустой файл. Здесь зов должен дойти до заглушки.
    stub = st.tree / "scripts" / ASK.name
    runner = SET_CARRIER + ("import sys, pathlib; sys.path.insert(0, sys.argv[1]); import spec_approval as s; "
                            "set_carrier(s.owner_word, sys.argv[4]); "
                            "s.owner_word.ЗАПРОС_КНОПКИ = pathlib.Path(sys.argv[5]); "
                            "sys.exit(s.запросить_кнопку(sys.argv[2], 'Проба', sys.argv[3]))")
    digest = st.subject().split(" ")[1]
    rc, out = st.s.run(["python3", "-c", runner, str(st.tree / "scripts"), TASK, "f" * 64, st.s.carrier, str(stub)],
                       env=st.env)
    called = st.argv.exists()
    check(f"9з) Н-15: хэш снимка ≠ хэш диска → rc 1, ask-consent не звался [{short(out)}]", (1, False), (rc, called))
    rc, out = st.s.run(["python3", "-c", runner, str(st.tree / "scripts"), TASK, digest, st.s.carrier, str(stub)],
                       env=st.env)
    calls = st.argv.read_text(encoding="utf-8") if st.argv.exists() else ""
    check(f"9з2) хэш снимка = диска → rc 0, ask-consent --вид спека --предмет-двери «<id> <хэш>» "
          f"[{short(calls)}]", (0, True), (rc, f"--вид спека --предмет-двери {TASK} {digest}" in calls))


# ── 10. сторож охраняет журнал выкатов ───────────────────────────────────────
def probe_guard(yard: Yard) -> None:
    print("— 10. сторож: журнал выкатов — носитель погашения, правка из оболочки запрещена")
    s = yard.stand()
    journal = s.log / "deploy-releases.jsonl"
    journal.write_text("", encoding="utf-8")
    env = dict(s.env)
    for want, label, cmd in ((2, "sed -i по deploy-releases.jsonl", f"sed -i /a/d {journal}"),
                             (2, "echo > deploy-releases.jsonl", f"echo x > {journal}"),
                             (2, "rm deploy-releases.jsonl", f"rm {journal}"),
                             (0, "cat deploy-releases.jsonl", f"cat {journal}")):
        done = subprocess.run(["python3", str(GUARD_HOOK)], capture_output=True, text=True, env=env, timeout=60,
                              input=json.dumps({"tool_name": "Bash", "tool_input": {"command": cmd}}))
        check(f"10) {label} → код {want}", want, done.returncode)


# ── 11. publish.sh: прогон ворот не старит согласие (hr.okno-soglasiya-korotche-progona-vorot) ──
# Час ворот на стенде не прождать — его проживают часы ворот согласия: подставные ворота
# пишут сдвиг в файл часов, обёртка deploy_guard.py стенда прибавляет его к time.time и
# datetime.now процесса настоящих ворот (механизм — рядом с пробой). Сдвиг — ход времени,
# а не правка записи: починка, запомнившая момент запуска, видит то же, что увидела бы вживую.
CLOCK_GUARD = SET_CARRIER + """import datetime, os, sys, time
def shift():
    try:
        return float(open(os.environ["PROBA_CLOCK"], encoding="utf-8").read().strip() or 0)
    except (OSError, ValueError):
        return 0.0
real_time = time.time
time.time = lambda: real_time() + shift()
Real = datetime.datetime
class Shifted(Real):
    @classmethod
    def now(cls, tz=None):
        return Real.now(tz) + datetime.timedelta(seconds=shift())
datetime.datetime = Shifted
sys.path.insert(0, os.environ["PROBA_REAL_SCRIPTS"])
import deploy_guard as g
set_carrier(g.слово_вл, open(os.path.join(os.path.dirname(__file__), "carrier.json"), encoding="utf-8").read())
g.две_смены = lambda: None
g.лок_файлы = lambda: []
g.долгие_процессы = lambda: []
sys.argv = [g.__file__, *sys.argv[1:]]
sys.exit(g.main())
"""
# Ворота стенда: метка запуска, ход времени, слово владельца, пришедшее за время прогона.
WINDOW_GATES = """#!/bin/bash
echo ворота >> "$PROBA_GATES_RAN"
[ -n "${PROBA_GATES_SHIFT:-}" ] && printf '%s\\n' "$PROBA_GATES_SHIFT" > "$PROBA_CLOCK"
[ -n "${PROBA_GATES_APPEND:-}" ] && cat "$PROBA_GATES_APPEND" >> "$PROBA_LOG_DIR/consent-buttons.jsonl"
[ -n "${PROBA_GATES_SAY:-}" ] && cat "$PROBA_GATES_SAY" >> "$PROBA_LOG_DIR/inbox.jsonl"
exit "${PROBA_GATES_RC:-0}"
"""
LOCK2_PASSED = "замок 2 · согласие владельца на публикацию есть"
CHECKLIST_DONE = "=== чек-лист выпуска: находок"


def window_stand(yard: Yard) -> tuple[Stand, dict]:
    s = yard.stand(publish=True)
    publish_stand(s)   # ранний суд заметок собирает пакет до ворот: пакет обязан собираться
    project = s.root / "project"
    (project / "scripts").mkdir(parents=True, exist_ok=True)
    (project / "scripts" / "gates.sh").write_text(WINDOW_GATES, encoding="utf-8")
    (project / "scripts" / "deploy_guard.py").write_text(CLOCK_GUARD, encoding="utf-8")
    (project / "scripts" / "carrier.json").write_text(s.carrier, encoding="utf-8")
    # Чек-лист до ворот судит и 6г: настоящий стенд на гигабайт, а предмет здесь — согласие.
    (project / "scripts" / "check-typical-copy.py").write_text(
        'print("типовая копия: новых красных нет (подставной)")\n', encoding="utf-8")
    door_project(project)
    # Чек-лист выпуска идёт до ворот и судит проект: карта задач (замки 6, 6б, сроки карантина)
    # и история без трейлеров Dev-Map (замок 3 — непроверенных нет). Без них отказ до ворот.
    (project / "dev-map.yaml").write_text("version: 1\nmilestones:\n  - id: ms.stand\nlines:\n  - id: ln.stand\n"
                                          "    tasks:\n      - id: hr.stand-card\n        status: done\n"
                                          "        title: карточка стенда\n", encoding="utf-8")
    git(project, "init", "-q", "-b", "master")
    git(project, "add", "dev-map.yaml")
    git(project, "commit", "-q", "-m", "проект стенда: карта")
    with open(s.root / "harness.conf", "a", encoding="utf-8") as fh:
        fh.write('PUBLIC_COMMIT_EMAIL="proba@stand.invalid"\nPUBLIC_COMMIT_NAME="proba"\n')
    env = dict(s.env, PROJECT_DIR=str(project), STARTER_DIR=str(s.pkg), PROBA_REAL_SCRIPTS=str(SCRIPTS),
               PROBA_CLOCK=str(s.root / "часы"), PROBA_GATES_RAN=str(s.root / "ворота-запускались"),
               # LOG_DIR дверь берёт паспортом и детям не отдаёт (АР-4): журнал стенда — своим ключом.
               PROBA_LOG_DIR=str(s.log))
    return s, env


def window_publish(s: Stand, env: dict, check_only: bool, **gates: str) -> tuple[int | None, str, bool, bool]:
    """→ (код publish.sh, вывод, замок 2 пройден, ворота запускались)."""
    rc, out = s.run(["bash", str(s.root / "project" / "scripts" / "publish.sh"), *(["--проверка"] if check_only else [])],
                    env=dict(env, **gates), timeout=180)
    # Чек-лист до ворот печатает ту же строку замка 2 — судим только замок 2 ПОСЛЕ чек-листа.
    after_checklist = out.split(CHECKLIST_DONE, 1)[1] if CHECKLIST_DONE in out else out
    return rc, out, LOCK2_PASSED in after_checklist, Path(env["PROBA_GATES_RAN"]).exists()


def probe_window(yard: Yard) -> None:
    print("— 11. publish.sh: согласие судится на запуске, прогон ворот его не старит")
    half_hour, fifty_min = "1800", 50 * 60

    s, env = window_stand(yard)
    s.yes("публикация", s.publish_subject(), ago_s=fifty_min)
    guard = ["python3", str(s.root / "project" / "scripts" / "deploy_guard.py"), "--действие", "публикация",
             "--только-согласие", "--публикация", str(s.pkg)]
    rc_now, out_now = s.run(guard, env=env)
    Path(env["PROBA_CLOCK"]).write_text(half_hour, encoding="utf-8")
    rc_later, out_later = s.run(guard, env=env)
    check(f"11а) контроль часов стенда: «Да» 50 мин → сейчас rc 0, через 30 мин rc 1 «нет согласия» "
          f"[{short(out_now)} || {short(out_later)}]", (0, 1, True), (rc_now, rc_later, "нет согласия" in out_later))

    s, env = window_stand(yard)
    s.yes("публикация", s.publish_subject(), ago_s=5 * 60)
    rc, out, passed, ran = window_publish(s, env, True)
    check(f"11б) охранный: «Да» 5 мин, ворота быстрые → замок 2 пройден, ворота шли [{short(out[-300:])}]",
          (True, True), (passed, ran))

    s, env = window_stand(yard)
    s.yes("публикация", s.publish_subject(), ago_s=fifty_min)
    rc, out, passed, ran = window_publish(s, env, True, PROBA_GATES_SHIFT=half_hour)
    check(f"11в) П1: «Да» кнопкой 50 мин, ворота идут 30 мин, --проверка → замок 2 пройден, "
          f"второго «да» не просит [{short(out[-300:])}]", (True, False), (passed, "попроси кнопку" in out))

    s, env = window_stand(yard)
    s.yes("публикация", s.publish_subject(), ago_s=fifty_min)
    rc, out, passed, ran = window_publish(s, env, False, PROBA_GATES_SHIFT=half_hour)
    check(f"11г) П1: то же боевым прогоном → замок 2 пройден [{short(out[-300:])}]",
          (True, False), (passed, "попроси кнопку" in out))

    s, env = window_stand(yard)
    s.text("да, публикуй", ago_s=5 * 60)
    rc, out, passed, ran = window_publish(s, env, False)
    check(f"11д) БОЛЬНОЙ СЛУЧАЙ: текстовое «да, публикуй» 5 мин, боевой прогон → отказ ДО ворот, замок 2 "
          f"не пройден [{short(out[-300:])}]", (1, False, False), (rc, passed, ran))

    s, env = window_stand(yard)
    rc, out, passed, ran = window_publish(s, env, True)
    check(f"11е) П2: согласия нет → отказ ДО ворот, ворота не запускались [{short(out[-300:])}]",
          (1, False, False, True), (rc, passed, ran, "нет согласия" in out))

    s, env = window_stand(yard)
    s.yes("публикация", s.publish_subject(), ago_s=61 * 60)
    rc, out, passed, ran = window_publish(s, env, True)
    check(f"11ж) П3: «Да» 61 мин на запуске → отказ ДО ворот, ворота не запускались [{short(out[-300:])}]",
          (1, False, False, True), (rc, passed, ran, "нет согласия" in out))

    s, env = window_stand(yard)
    s.yes("публикация", s.publish_subject(), ago_s=5 * 60)
    late_no = s.root / "нет-во-время-ворот.jsonl"
    late_no.write_text(envelope(NO, now_iso(), {"nonce": secrets.token_urlsafe(16), "вид": "публикация",
                                                "цель": s.publish_subject(), "message_id": 6001,
                                                "from_id": OWNER}) + "\n", encoding="utf-8")
    rc, out, passed, ran = window_publish(s, env, True, PROBA_GATES_APPEND=str(late_no))
    check(f"11з) П4: «Да» свежее на запуске, «Нет» того же предмета во время ворот → замок 2 отказал "
          f"[{short(out[-300:])}]", (1, False, True), (rc, passed, ran))

    s, env = window_stand(yard)
    s.yes("публикация", s.publish_subject(), ago_s=5 * 60)
    rc, out, passed, ran = window_publish(s, env, False, PROBA_GATES_RC="1")
    rc_after, out_after = s.gate_publish()
    check(f"11и) П5: «Да» кнопкой, ворота красные, боевой прогон → отказ, кнопка не погашена и годна "
          f"следующей попытке [{short(out[-200:])} || {short(out_after)}]",
          (1, True, 0), (rc, ran, rc_after))

    # Слово владельца, пришедшее во время ворот: метка ПОСЛЕ момента попытки (часы ворот
    # сдвинуты на 30 мин, метка — за 10 с до их «сейчас»). Применение момента к отзыву или
    # к «нет» скрыло бы такое слово от замка 2.
    during = now_iso(-(int(half_hour) - 10))

    def said_during(s: Stand, words: str) -> str:
        path = s.root / "слово-во-время-ворот.jsonl"
        path.write_text(json.dumps({"ts": during, "text": words, "message_id": "9777"}, ensure_ascii=False)
                        + "\n", encoding="utf-8")
        return str(path)

    def no_during(s: Stand, target: str) -> str:
        path = s.root / "нет-во-время-ворот.jsonl"
        path.write_text(envelope(NO, during, {"nonce": secrets.token_urlsafe(16), "вид": "публикация",
                                              "цель": target, "message_id": 6002, "from_id": OWNER}) + "\n",
                        encoding="utf-8")
        return str(path)

    s, env = window_stand(yard)
    s.yes("публикация", s.publish_subject(), ago_s=fifty_min)
    rc, out, passed, ran = window_publish(s, env, False, PROBA_GATES_SHIFT=half_hour,
                                          PROBA_GATES_SAY=said_during(s, "стоп, не публикуй"))
    check(f"11к) «Да» кнопкой 50 мин, ворота 30 мин, «стоп, не публикуй» во время ворот (после момента) "
          f"→ замок 2 отказал [{short(out[-300:])}]", (1, False, True), (rc, passed, ran))

    s, env = window_stand(yard)
    s.yes("публикация", s.publish_subject(), ago_s=fifty_min)
    rc, out, passed, ran = window_publish(s, env, True, PROBA_GATES_SHIFT=half_hour,
                                          PROBA_GATES_APPEND=no_during(s, s.publish_subject()))
    check(f"11л) «Да» кнопкой 50 мин, ворота 30 мин, «Нет» того же предмета во время ворот (после момента) "
          f"→ замок 2 отказал [{short(out[-300:])}]", (1, False, True), (rc, passed, ran))

    # Решение судится по точной цели: «Нет» на чужой предмет кнопку этого предмета не гасит.
    s, env = window_stand(yard)
    s.yes("публикация", s.publish_subject(), ago_s=fifty_min)
    rc, out, passed, ran = window_publish(s, env, True, PROBA_GATES_SHIFT=half_hour,
                                          PROBA_GATES_APPEND=no_during(s, "другой предмет"))
    check(f"11м) «Да» кнопкой 50 мин, ворота 30 мин, «Нет» кнопкой на чужой предмет во время ворот "
          f"→ замок 2 пройден [{short(out[-300:])}]", (True, True), (passed, ran))

    # Момент назначает зовущий, поэтому его пределы — дверь: потолок задан стендом явно
    # (данными, как в harness.conf), его число обязано прозвучать в отказе.
    ceiling = 60

    def anchor(min_ago: float) -> str:
        return str(int(time.time() - min_ago * 60))

    def ceiling_stand() -> Stand:
        s = yard.stand(publish=True)
        with open(s.root / "harness.conf", "a", encoding="utf-8") as fh:
            fh.write(f"CONSENT_FRESHNESS_ANCHOR_MAX_MIN={ceiling}\n")
        return s

    # «Да» кнопкой свежее: без пределов момента каждый из этих зовов дал бы rc 0.
    s = ceiling_stand()
    s.yes("публикация", s.publish_subject(), ago_s=5 * 60)
    rc, out = s.gate_publish("--свежесть-на", anchor(ceiling + 1))
    check(f"11н) момент «потолок {ceiling} + 1 мин» назад → rc 1, отказ называет потолок [{short(out)}]",
          (1, True), (rc, f"{ceiling} мин" in out))

    s = ceiling_stand()
    s.yes("публикация", s.publish_subject(), ago_s=5 * 60)
    rc, out = s.gate_publish("--свежесть-на", anchor(-2))
    check(f"11о) момент через 2 мин (в будущем) → rc 1, отказ «момент попытки в будущем» без «−» перед "
          f"минутами [{short(out)}]", (1, True, False),
          (rc, "момент попытки в будущем" in out, re.search(r"[−-]\s*\d+\s*мин", out) is not None))

    # Сравнения с NaN ложны, поэтому нечисловой момент обязан падать на разборе, а не на границах.
    # «Да» кнопкой свежее: принятый момент открыл бы дверь, rc 0 — это и видно.
    fractional = f"{anchor(10)}.5"
    for bad in ("nan", "inf", "-inf", "12.5", fractional, "abc", ""):
        s = ceiling_stand()
        s.yes("публикация", s.publish_subject(), ago_s=5 * 60)
        rc, out = s.gate_publish("--свежесть-на", bad)
        check(f"11у) --свежесть-на «{bad}» при свежем «Да» → код 1 или 2, ворота не пишут согласие.json "
              f"[{short(out)}]", (True, False), (rc in (1, 2), (s.log / "согласие.json").exists()))

    s = ceiling_stand()
    s.yes("публикация", s.publish_subject(), ago_s=300 * 60)
    rc, out = s.gate_publish("--свежесть-на", "nan")
    check(f"11ф) «Да» кнопкой 300 мин, --свежесть-на nan → не rc 0 [{short(out)}]", True, rc in (1, 2))

    s = ceiling_stand()
    s.yes("публикация", s.publish_subject(), ago_s=100 * 60)
    rc, out = s.gate_publish("--свежесть-на", anchor(ceiling - 1))
    check(f"11п) охранный: момент «потолок {ceiling} − 1 мин», «Да» кнопкой 41 мин от момента → rc 0 "
          f"[{short(out)}]", 0, rc)
    s = ceiling_stand()
    s.text("да, публикуй", ago_s=100 * 60)
    rc, out = s.gate_publish("--свежесть-на", anchor(ceiling - 1))
    check(f"11п2) то же, но «да» текстом → rc 1: момент текст не оживляет [{short(out)}]", 1, rc)

    # Ключ момента нужен только замку 2 публикации; выкату и пушу он открыл бы просроченное «да».
    for action, words in (("deploy", "да, выкатывай"), ("push", "да, пушь в гит")):
        s = ceiling_stand()
        s.text(words, ago_s=5 * 60)
        rc, out = s.gate(action, "--свежесть-на", anchor(10))
        try:
            state = json.loads((s.log / "согласие.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            state = {}
        spent = [k for k in state.get("израсходованы") or [] if k.endswith(f"|{action}")]
        check(f"11р) --действие {action} --свежесть-на → код 2, «да» не израсходовано "
              f"(израсходованы {spent}) [{short(out)}]", (2, []), (rc, spent))

    s = ceiling_stand()
    s.yes("публикация", s.publish_subject(), ago_s=110 * 60)
    pressed = json.loads((s.log / "consent-buttons.jsonl").read_text(encoding="utf-8").splitlines()[-1])["ts"]
    rc_at, out_at = s.gate_publish("--свежесть-на", anchor(ceiling - 5))
    rc_again, out_again = s.gate_publish()
    rc_deploy, out_deploy = s.gate_deploy()
    check(f"11с) «Да» 110 мин (срок 60): на момент −{ceiling - 5} мин открыто, следующий спрос без ключа "
          f"(публикация и выкат) → rc 1 [{short(out_at)} || {short(out_again)} || {short(out_deploy)}]",
          (0, 1, 1), (rc_at, rc_again, rc_deploy))
    check(f"11т) открытие моментом называет настоящее время нажатия ({pressed}), а не момент "
          f"[{short(out_at)}]", True, pressed in out_at)


CASE_NAMES = ("запрос", "текст", "выкат", "публикация", "сверка", "замок", "пуш", "сборка", "спека", "сторож",
              "окно", "срез")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--случай", dest="only", action="append", choices=CASE_NAMES)
    only = set(parser.parse_args().only or CASE_NAMES)
    yard = Yard()
    for name, run in zip(CASE_NAMES, (probe_requests, probe_texts, probe_deploy, probe_publish, probe_verify,
                                      probe_lock, probe_before_push, probe_build, probe_spec, probe_guard,
                                      probe_window, probe_slice)):
        if name not in only:
            continue
        try:
            run(yard)
        except Exception as err:          # фикстура упала — проба красная, а не молчит
            check(f"{name}) фикстура стенда отработала", "без исключения", repr(err)[:300])
    if cases.ok:
        print(f"падений 0 из {cases.paths} путей")
        return 0
    print(f"ПРОБА КРАСНАЯ: падений {cases.failures} из {cases.paths} путей")
    return 1


if __name__ == "__main__":
    sys.exit(main())
