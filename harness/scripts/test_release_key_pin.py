#!/usr/bin/env python3
"""Ключ выпуска встаёт на живую копию и не запирает её.

Спека: docs/specs/2026-12-24-release-key-delivery.md, §4 и §8. Судятся root-часть
(lib/release_key_pin.py), шаг агента (lib/release_key_delivery.py), ветвь write-key.py, причины отказа
подписи, гейт выпуска, одна отправка ветки с тегом и обе двери установщика.

Стенд — свой каталог; root заменяет владелец стенда (Place.owner), панель — вызов root-части
напрямую: живой панели, /etc/harness и каталога секретов проба не касается. Ожидания таблиц записаны
здесь, а не берутся из кода.

    python3 scripts/test_release_key_pin.py      # 0 — неудач 0, 1 — красная
Дверь: USTANOVIT_UNDER_TEST — установщик, который судится; без неё — из пакета; пакета на машине нет — случаям установщика судить нечего.
"""
from __future__ import annotations

import hashlib
import contextlib
import importlib.util
import io
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import traceback
from pathlib import Path

HERE = Path(__file__).resolve().parent
LIB = HERE / "lib"
sys.path[:0] = [str(HERE), str(LIB)]
import test_release_signature as signed  # noqa: E402
from test_root_act import installer_source  # noqa: E402
import demon_parts  # noqa: E402

failures: list[str] = []
passed = 0
KEY = "RELEASE_SIGNERS_FILE"


def check(name: str, ok: bool, detail: object = "") -> None:
    global passed
    if ok:
        passed += 1
        print(f"ok {name}")
    else:
        failures.append(name)
        print(f"ПЛОХО {name}: {detail}")


def load(name: str):
    spec = importlib.util.spec_from_file_location(name, LIB / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


def finger(key: Path) -> str:
    out = subprocess.run(["ssh-keygen", "-lf", f"{key}.pub"], capture_output=True, text=True, check=True).stdout
    return out.split()[1]


class Copy(signed.Stand):
    """Копия без ключа: пакет с подписанным выпуском, проект с ключом из выпуска, свой /etc/harness."""

    def __init__(self, root: Path):
        super().__init__(root)
        self.project = root / "project"
        self.source = self.project / "harness/config/release-signers"
        self.allowed = self.source.with_name("release-signers-copies")
        self.source.parent.mkdir(parents=True)
        self.source.write_text(self.signers_line(self.key))
        self.allowed.write_text("*\n")
        self.target = self.signers
        self.target.unlink()
        self.machine.chmod(0o755)
        self.passport.write_text(f'PROJECT_NAME="stand"\nLOG_DIR="{root / "log"}"\n')
        self.passport.chmod(0o644)
        self.tag("v1", self.commit, key=self.key)
        self.finger = finger(self.key)
        self.calls: list[str] = []

    def place(self, pin):
        return pin.Place(etc=self.machine, owner=os.getuid())

    def pin(self, pin, step: str) -> tuple[int, str]:
        return pin.run(step, self.finger, self.source, self.place(pin))

    def state(self) -> tuple:
        return tuple(p.read_bytes() if p.is_file() else None for p in (self.target, self.passport))

    def deliver(self, delivery, pin, panel=None) -> str | None:
        def ask(project, step, wanted):
            self.calls.append(step)
            code, words = pin.run(step, wanted, self.source, self.place(pin))
            return "" if code == 0 else f"отказ: {words}"
        with signed.stand_env(self):
            delivery.ask_panel = panel or ask
            return delivery.deliver(self.project, self.repo, self.commit)


def case_key_table(copy: Copy) -> None:
    """§4.3, первый вызов: пять строк таблицы."""
    pin = load("release_key_pin")
    ours, before = copy.signers_line(copy.key), copy.passport.read_bytes()
    old = os.umask(0o077)
    try:
        code, words = copy.pin(pin, "key")
    finally:
        os.umask(old)
    mode = stat.S_IMODE(copy.target.stat().st_mode) if copy.target.exists() else None
    check("ключа нет — лёг, 0644 и при umask 077, паспорт не тронут",
          code == 0 and copy.target.read_text() == ours and mode == 0o644 and copy.passport.read_bytes() == before,
          (code, words, mode))
    inode = copy.target.stat().st_ino
    check("наш ключ 0644 — ничего не пишется", copy.pin(pin, "key")[0] == 0 and copy.target.stat().st_ino == inode)
    copy.target.chmod(0o600)
    code, words = copy.pin(pin, "key")
    check("наш ключ 0600 — права возвращены", code == 0 and stat.S_IMODE(copy.target.stat().st_mode) == 0o644, words)
    for name, text in (("другой ключ", copy.signers_line(copy.alien)), ("мусор", "не ключ\n"), ("пусто", "")):
        copy.target.write_text(text)
        was = copy.state()
        code, words = copy.pin(pin, "key")
        check(f"{name} на месте ключа — отказ, файлы байт в байт прежние", code != 0 and copy.state() == was, words)
    copy.target.unlink()
    victim = copy.root / "victim"
    victim.write_text("SECRET-VICTIM\n")
    copy.target.symlink_to(victim)
    code, words = copy.pin(pin, "key")
    check("ссылка на месте ключа — отказ, цель цела, её текста в ответе нет",
          code != 0 and victim.read_text() == "SECRET-VICTIM\n" and "SECRET" not in words, words)
    copy.target.unlink()
    code, words = pin.run("key", copy.finger, copy.source, pin.Place(etc=copy.machine, owner=os.getuid() + 1))
    check("каталог не root — отказ, ключа нет", code != 0 and not copy.target.exists(), words)
    copy.machine.chmod(0o777)
    code, words = copy.pin(pin, "key")
    check("каталог открыт на запись всем — отказ", code != 0 and not copy.target.exists(), words)
    copy.machine.chmod(0o755)


def case_key_race(copy: Copy) -> None:
    """Чужой ключ появился после сверки, перед записью: link отказывает, rename затёр бы."""
    pin = load("release_key_pin")
    alien, real = copy.signers_line(copy.alien), os.fsync

    def intrude(fd):
        real(fd)
        if not copy.target.exists():
            copy.target.write_text(alien)
    os.fsync = intrude
    try:
        code, words = copy.pin(pin, "key")
    finally:
        os.fsync = real
    left = sorted(p.name for p in copy.machine.iterdir())
    check("ключ появился перед записью — не затёрт, временных файлов нет",
          code != 0 and copy.target.read_text() == alien and left == ["install.conf", "release-signers"],
          (code, words, left))


def case_passport_table(copy: Copy) -> None:
    """§4.3, второй вызов: четыре строки таблицы."""
    pin = load("release_key_pin")
    base, line = copy.passport.read_text(), f'{KEY}="{copy.target}"\n'
    was = copy.state()
    check("паспорт без лежащего ключа — отказ, не тронут", copy.pin(pin, "passport")[0] != 0 and copy.state() == was)
    copy.pin(pin, "key")
    copy.target.chmod(0o600)
    check("ключ 0600 — строки паспорта нет", copy.pin(pin, "passport")[0] != 0 and copy.passport.read_text() == base)
    copy.target.chmod(0o644)
    other = f'{KEY}="/srv/other"\n'
    for name, before, after in (
            ("строки нет", base, base + line),
            ("пустая строка с пояснением", f'{KEY}=""  # ключ проверки\n' + base, base + line),
            ("нет перевода строки в конце", base.rstrip("\n"), base + line),
            ("наша дважды", line + base + line, base + line),
            ("пустая и наша", f"{KEY}=\n" + base + line, base + line)):
        copy.passport.write_text(before)
        code, words = copy.pin(pin, "passport")
        got = copy.passport.read_text()
        check(f"паспорт: {name} — одна наша строка", code == 0 and got == after
              and stat.S_IMODE(copy.passport.stat().st_mode) == 0o644, (code, words, got))
    inode = copy.passport.stat().st_ino
    check("паспорт: ровно одна наша — ничего не пишется",
          copy.pin(pin, "passport")[0] == 0 and copy.passport.stat().st_ino == inode)
    for name, before in (("другой путь", base + other), ("другой путь и наш", other + base + line),
                         ("другой путь через пробелы", base + f'{KEY} = "/srv/other"\n')):
        copy.passport.write_text(before)
        code, words = copy.pin(pin, "passport")
        check(f"паспорт: {name} — отказ, не тронут", code != 0 and copy.passport.read_text() == before, words)
    copy.passport.write_bytes(b"\xff\xfe\n")
    code, words = copy.pin(pin, "passport")
    check("паспорт не в UTF-8 — отказ словами, не тронут", code != 0 and copy.passport.read_bytes() == b"\xff\xfe\n", words)
    copies = [p for p in copy.machine.iterdir() if p.name.startswith("install.conf.")]
    check("прежний паспорт сохранён рядом", any(p.read_text() == base for p in copies), copies)


def case_source_strict(copy: Copy) -> None:
    """Ключ из выпуска: одна строка заданного вида, отпечаток равен доводу."""
    pin = load("release_key_pin")
    good = copy.source.read_text()
    rsa = copy.root / "rsa"
    subprocess.run(["ssh-keygen", "-q", "-t", "rsa", "-b", "2048", "-N", "", "-f", str(rsa)], check=True,
                   stdin=subprocess.DEVNULL)
    kind, body = Path(f"{rsa}.pub").read_text().split()[:2]
    head, spaces, *rest = good.split()
    for name, text in (("две строки", good + copy.signers_line(copy.alien)),
                       ("чужое имя подписанта", good.replace("harness-release", "someone")),
                       ("RSA", f"{head} {spaces} {kind} {body}\n"),
                       ("2 КБ", good + "#" * 2048 + "\n"),
                       ("нет namespaces", " ".join([head, *rest]) + "\n"),
                       ("ключ обрезан", good.strip()[:-8] + "\n"),
                       ("лишнее слово", good.strip() + " comment\n")):
        copy.source.write_text(text)
        code, words = copy.pin(pin, "key")
        check(f"источник: {name} — отказ", code != 0 and not copy.target.exists(), words)
    copy.source.write_text(copy.signers_line(copy.alien))
    check("источник подменён после сверки — отпечаток не тот, отказ",
          copy.pin(pin, "key")[0] != 0 and not copy.target.exists())
    copy.source.write_text(good)
    for bad in ("", "SHA256:short", f"{copy.finger}\n", f"{copy.finger} x", "../../etc/passwd"):
        check(f"довод {bad[:24]!r} — отказ",
              pin.run("key", bad, copy.source, copy.place(pin))[0] != 0 and not copy.target.exists())
    copy.source.unlink()
    aside = copy.root / "aside"
    aside.write_text(good)   # годный ключ за ссылкой: отказать должна сама ссылка, а не разбор
    copy.source.symlink_to(aside)
    code, words = copy.pin(pin, "key")
    check("источник — ссылка: отказ, хоть за ней и годный ключ", code != 0 and not copy.target.exists(), words)


def case_writer_door(copy: Copy) -> None:
    """Правило sudo называет write-key.py: ветвь обязана стоять до реестра и требовать root."""
    done = subprocess.run([sys.executable, str(HERE / "write-key.py"), "--pin-release-key", "key", copy.finger],
                          capture_output=True, text=True, timeout=60,
                          env=dict(copy.env, HARNESS_PERECLUCHATELI="/nonexistent"))
    check("write-key.py --pin-release-key без root — отказ своими словами, а не разбором реестра",
          done.returncode != 0 and "нужен root" in done.stderr, done.stderr)


def case_deliver(copy: Copy) -> None:
    pin, delivery = load("release_key_pin"), load("release_key_delivery")
    done = f"закреплён {copy.finger}"
    said = copy.deliver(delivery, pin)
    check("ключ встал: файл, сверка, паспорт", said == done and copy.calls == ["key", "passport"], (said, copy.calls))
    copy.calls.clear()
    check("повтор: закреплён, панель не звана", copy.deliver(delivery, pin) == done and not copy.calls, copy.calls)
    copy.write("README.md", "второй\n")
    second = copy.commit_all("выпуск 2")
    for tag, key in (("v2", copy.key), ("v2-alien", copy.alien), ("v2-none", None)):
        copy.tag(tag, second, key=key)
    with signed.stand_env(copy):
        upd = signed.load_updater()
        got = {tag: upd._release_refusal(copy.repo, {"коммит": second, "тег": tag})
               for tag in ("v2", "v2-alien", "v2-none")}
    check("закреплённая копия берёт следующий подписанный выпуск", got["v2"] is None, got)
    check("закреплённая копия отвергает чужой и неподписанный", bool(got["v2-alien"]) and bool(got["v2-none"]), got)
    copy.passport.write_text(re.sub(rf"^{KEY}=.*\n", "", copy.passport.read_text(), flags=re.M))
    check("строка паспорта пропала — следующий прогон вернул",
          copy.deliver(delivery, pin) == done and KEY in copy.passport.read_text())
    copy.target.unlink()
    with signed.stand_env(copy):
        lost = delivery.is_unusable()
    check("строка есть, файла ключа нет — беда узнана, ключ положен заново",
          lost and copy.deliver(delivery, pin) == done and copy.target.is_file())


def case_version_folder(copy: Copy) -> None:
    """Копия на папке версии: ключ из выпуска стоит ссылкой. Чужой ссылке веры по-прежнему нет."""
    pin, delivery = load("release_key_pin"), load("release_key_delivery")
    current = copy.project / ".harness/current"
    laid = copy.project / ".harness/versions/v1/harness/config"
    laid.mkdir(parents=True)
    current.symlink_to("versions/v1")
    for place in (copy.source, copy.allowed):
        place.rename(laid / place.name)
        place.symlink_to(current / "harness/config" / place.name)
    copy.source, linked = laid / "release-signers", copy.source
    said = copy.deliver(delivery, pin)
    check("папка версии: ключ встал", said == f"закреплён {copy.finger}" and copy.calls == ["key", "passport"], (said, copy.calls))
    copy.calls.clear()
    linked.unlink()
    linked.symlink_to(copy.source)
    said = copy.deliver(delivery, pin)
    check("папка версии: ссылка не на стоящую версию — отказ", (said or "").startswith("отказ") and not copy.calls, said)


def case_asleep(copy: Copy) -> None:
    pin, delivery = load("release_key_pin"), load("release_key_delivery")
    copy.source.unlink()
    was = copy.state()
    said = copy.deliver(delivery, pin)
    check("ключа в выпуске нет — ни вызова, ни слова, ни записи",
          said is None and not copy.calls and copy.state() == was, (said, copy.calls))


def case_allowed_list(copy: Copy) -> None:
    pin, delivery = load("release_key_pin"), load("release_key_delivery")
    mine, other = (hashlib.sha256(name.encode()).hexdigest() for name in ("stand", "чужая"))
    for name, text, laid in (("файла нет", None, False), ("пусто", "", False), ("чужой хеш", other + "\n", False),
                             ("имя открытым текстом", "stand\n", False),
                             ("свой хеш", f"# первая\n{other}\n{mine}\n", True), ("звезда", "*\n", True)):
        copy.target.unlink(missing_ok=True)
        copy.passport.write_text('PROJECT_NAME="stand"\n')
        copy.allowed.unlink(missing_ok=True)
        if text is not None:
            copy.allowed.write_text(text)
        said = copy.deliver(delivery, pin)
        check(f"список: {name} — {'ставит' if laid else 'придержан'}",
              copy.target.exists() == laid and (laid or (said or "").startswith("придержан")), said)


def case_report_words(copy: Copy) -> None:
    """Отчёт установки: слово доставки не прячет, что подпись не проверяется."""
    def run(delivered: str | None, door: str) -> tuple[list[str], str]:
        said: list[str] = []
        with signed.stand_env(copy), contextlib.redirect_stdout(io.StringIO()) as printed:
            upd = signed.load_updater()
            upd._дописать_номер_бота = upd._перезапуститься_новой_версией = lambda *_: None
            upd.версия_установки = lambda: {"коммит": copy.commit}
            upd._послать_находку = lambda text, *_: said.append(text) or ""
            upd.config_backfill.after_install = lambda *_: None
            upd.поставить = lambda **_: {"поставлено": True, "коммит": copy.commit, "проверки": "0",
                                         "ключ выпуска": upd._release_key_gap()}
            upd.release_key_delivery.deliver = lambda *_: delivered
            upd.main([door])
        return said, printed.getvalue()

    def report(delivered: str | None) -> str:
        said, _ = run(delivered, "--поставить")
        found = re.search(r"^ключ выпуска: (.*(?:\n  .*)*)", said[0], re.M)
        return " ".join(found[1].split()) if found else ""
    held = report("придержан: копии нет в списке выпуска")
    check("отчёт: придержан — и подпись не проверена", "придержан" in held and "подпись выпуска не проверена" in held, held)
    _, held = run("придержан: копии нет в списке выпуска", "--pin-release-key")
    check("ручная команда: придержан — и подпись не проверена",
          "придержан" in held and "подпись выпуска не проверена" in held, held)
    asleep = report(None)
    check("отчёт: ключа в выпуске нет — прежний пробел", "подпись выпуска не проверена" in asleep, asleep)
    copy.target.write_text(copy.signers_line(copy.key))
    with copy.passport.open("a") as out:
        out.write(f'{KEY}="{copy.target}"\n')
    pinned = report(f"закреплён {copy.finger}")
    check("отчёт: закреплён — и только", pinned == f"закреплён {copy.finger}", pinned)
    _, pinned = run(f"закреплён {copy.finger}", "--pin-release-key")
    check("ручная команда: закреплён — и только", pinned.endswith(f"ключ выпуска: закреплён {copy.finger}\n"), pinned)


def case_never_locks(copy: Copy) -> None:
    """Любая беда до строки паспорта оставляет копию без ключа, то есть обновляемой."""
    pin, delivery = load("release_key_pin"), load("release_key_delivery")
    copy.source.write_text(copy.signers_line(copy.alien))
    said = copy.deliver(delivery, pin)
    check("выпуск подписан другим ключом — панель не звана",
          "не сошёлся" in (said or "") and not copy.calls, (said, copy.calls))
    copy.source.write_text(copy.signers_line(copy.key))

    def unreadable(project, step, wanted):
        copy.calls.append(step)
        code, words = pin.run(step, wanted, copy.source, copy.place(pin))
        copy.target.chmod(0)
        return "" if code == 0 else words
    said = copy.deliver(delivery, pin, panel=unreadable)
    check("записанный ключ агенту не читается — второго вызова нет, паспорт без строки",
          copy.calls == ["key"] and KEY not in copy.passport.read_text() and "не читается" in (said or ""),
          (said, copy.calls))
    for trouble in ("панель не отвечает", "панель на прежнем коде"):
        said = copy.deliver(delivery, pin, panel=lambda *_, word=trouble: word)
        check(f"{trouble} — слово в отчёте, паспорт без строки",
              said == trouble and KEY not in copy.passport.read_text(), said)


def case_refusal_words(copy: Copy) -> None:
    mod = signed.load_module()
    copy.target.write_text(copy.signers_line(copy.key))
    copy.target.chmod(0)
    with signed.stand_env(copy):
        hidden = mod.verify_release(copy.repo, "v1", copy.commit, copy.target)["reason"]
        copy.target.unlink()
        gone = mod.verify_release(copy.repo, "v1", copy.commit, copy.target)["reason"]
    check("ключ без права чтения назван так, а не «подпись не сошлась»",
          "не читается" in hidden and "подпись" not in hidden, hidden)
    check("пропавший файл ключа назван так, а не «не закреплён»",
          "нет файла" in gone and "не закреплён" not in gone, gone)


def case_panel_words(copy: Copy) -> None:
    """Слово по коду клиента панели; пока панель поднимается, вызов повторяется."""
    delivery = load("release_key_delivery")
    client = copy.project / "harness/panel/client.py"
    client.parent.mkdir(parents=True)
    client.write_text("import os, sys\nfrom pathlib import Path\nlog = Path(__file__).with_name('calls')\n"
                      "log.write_text((log.read_text() if log.exists() else '') + ' '.join(sys.argv[1:]) + '\\n')\n"
                      "codes = os.environ['STAND_CODES'].split()\nn = len(log.read_text().splitlines())\n"
                      "print('причина'); sys.exit(int(codes[min(n, len(codes)) - 1]))\n")
    delivery.RETRY_PAUSE_SECONDS = 0
    calls, every = client.with_name("calls"), delivery.PANEL_ATTEMPTS
    for codes, word, count in (("0", "", 1), ("1", "отказ: причина", 1), ("4 3 0", "", 3),
                               ("3", "панель на прежнем коде", every), ("4", "панель не отвечает: причина", every)):
        calls.unlink(missing_ok=True)
        os.environ["STAND_CODES"] = codes
        said = delivery.ask_panel(copy.project, "key", copy.finger)
        lines = calls.read_text().splitlines()
        check(f"панель, коды {codes}: «{word or 'готово'}», вызовов {count}",
              said == word and len(lines) == count and lines[0] == f"--pin-release-key key {copy.finger}", (said, lines))
    os.environ.pop("STAND_CODES")


def case_release_gate(copy: Copy) -> None:
    """Выпуск с файлом ключа, подписанный другим ключом, не выходит."""
    copy.passport.write_text(f'RELEASE_SIGNING_KEY_FILE="{copy.key}"\n')
    got = {}
    with signed.stand_env(copy):
        tags = load("release_tag")
        for number, key in (("2", copy.key), ("3", copy.alien)):
            copy.write("VERSION", number + "\n")
            copy.write("harness/config/release-signers", copy.signers_line(key))
            copy.commit_all(f"выпуск {number}")
            try:
                got[number] = bool(tags.signed_on_head(str(copy.repo), f"v{number}"))
            except tags.Refusal as why:
                got[number] = str(why)
    check("файл ключа сходится с подписью — выпуск выходит", got["2"] is True, got)
    check("файл ключа не сходится с подписью — отказ", "release-signers" in str(got["3"]), got)


def case_atomic_push(copy: Copy) -> None:
    """Команда отправки взята из publish.sh: тег отвергнут — ветка не сдвинулась."""
    text = demon_parts.text_at(HERE / "publish.sh")
    line = re.search(r'^    push_retry "\$sborka".*?; push_rc=\$\?$', text, re.M)
    if not line:
        return check("строка отправки в publish.sh найдена", False, "нет")
    remote = copy.root / "remote.git"
    copy.git("init", "-q", "--bare", "-b", "master", str(remote))
    copy.git("remote", "add", "jig", str(remote))
    script = ('push_retry() { local dir="$1"; shift; git -C "$dir" push "$@"; }\n'
              f'sborka="$1"; PUBLIC_REMOTE=jig; PUBLIC_BRANCH=master; nomer="$2"\n{line[0]}\nexit "$push_rc"\n')

    def push(number: str) -> int:
        return subprocess.run(["bash", "-c", script, "_", str(copy.repo), number], env=copy.env,
                              capture_output=True).returncode

    def there(ref: str) -> str:
        return subprocess.run(["git", "-C", str(remote), "rev-parse", "-q", "--verify", ref],
                              capture_output=True, text=True).stdout.strip()
    check("одна отправка везёт ветку и тег",
          push("1") == 0 and there("master") == copy.commit and bool(there("refs/tags/v1")))
    copy.write("README.md", "ещё\n")
    second = copy.commit_all("выпуск 2")
    copy.git("push", "-q", "jig", f"{copy.commit}:refs/tags/v2")   # чужой тег с нашим номером
    copy.tag("v2", second, key=copy.key)
    check("тег отвергнут — ветка на месте", push("2") != 0 and there("master") == copy.commit, there("master"))
    check("сборка без VERSION: ветка уходит без тега", push("") == 0 and there("master") == second)


def installer_text() -> str:
    """Текст установщика; пусто — судить нечего (пакета на машине нет) либо отказ уже записан."""
    source = installer_source()
    if source is None:
        print("  SKIP: установщика нет (пакета на машине нет)")
        return ""
    text = source.read_text(encoding="utf-8")
    judged = "\nrelease_key_allowed() {" in text
    check("установщик судит список копий до закрепления ключа", judged,
          f"в {source} нет функции release_key_allowed: правка «список копий» пропала из пакета")
    return text if judged else ""


def installer_stand(copy: Copy, text: str):
    """Обе двери установщика на стенде: функция прогона, она отдаёт паспорт и сказанное."""
    names = ("release_key_allowed", "pin_release_key", "pin_release_key_on_resume")
    found = [re.search(rf"^{name}\(\) \{{.*?^\}}\n", text, re.M | re.S) for name in names]
    bodies = "".join(body[0] for body in found if body)
    # Только нужные модули: сверка выпуска зовёт git на каждый файл пакета, вся lib — минуты на прогон.
    (copy.repo / "harness/scripts/lib").mkdir(parents=True)
    for name in ("config.py", "release_key_pin.py", "release_signature.py"):
        shutil.copy(LIB / name, copy.repo / "harness/scripts/lib" / name)
    # Root и /etc/harness заменяет хозяин стенда: больше стенд от выпуска ничем не отличается.
    module = copy.repo / "harness/scripts/lib/release_key_pin.py"
    source = module.read_text(encoding="utf-8")
    for was, now in (("owner: int = 0", f"owner: int = {os.getuid()}"),
                     ('Path("/etc/harness")', f"Path({str(copy.machine)!r})"), ("os.geteuid() != 0", "False")):
        assert source.count(was) == 1, was
        source = source.replace(was, now)
    module.write_text(source, encoding="utf-8")

    # Агент видит лежащий ключ как AGENT_SEES: root читает файл и без прав, хозяин стенда — нет.
    agent = ('запуск_от_агента() { shift; local rc=0; [ ! -e "$K" ] || chmod "$AGENT_SEES" "$K"; "$@" || rc=$?; '
             '[ ! -e "$K" ] || chmod 644 "$K"; return "$rc"; }\n')

    def run(version: str, key: Path, act: str = "", flag: str = "1", laid: Path | None = None, mode: int = 0o644,
            agent_sees: str = "644", door: str = "pin_release_key_on_resume", copies: str | None = "*\n",
            pinned: str = "") -> tuple[str, str]:
        copy.write("VERSION", version + "\n")
        copy.write("harness/config/release-signers", copy.signers_line(key))
        listed = copy.repo / "harness/config/release-signers-copies"
        listed.unlink(missing_ok=True)
        if copies is not None:
            listed.write_text(copies, encoding="utf-8", errors="surrogateescape")
        copy.tag(f"v{version}", copy.commit_all(f"выпуск {version}"), key=copy.key)
        copy.target.unlink(missing_ok=True)
        if laid:
            copy.target.write_text(copy.signers_line(laid))
            copy.target.chmod(mode)
        copy.passport.write_text('PROJECT_NAME="stand"\n')
        script = (f"K='{copy.target}'; AGENT_SEES={agent_sees}\nset -euo pipefail\nRESUME={flag}; DRY=0; AGENT_USER=x; RELEASE_SIGNERS_FILE='{pinned}'; HARNESS_ROOT_ACT='{act}'\n"
                  f"PROJECT_NAME=stand; STAMP_DIR='{copy.root}/stamps'\n"
                  f"SCRIPT_DIR='{copy.repo}'; HARNESS_SRC=\"$SCRIPT_DIR/harness\"; HARNESS_ROOT='{copy.machine}'\n"
                  "скажи() { printf '%s\\n' \"$*\"; }\nделай() { eval \"$1\"; }\n"
                  # chown на root стенду не дан, остальное у install прежнее.
                  "install() { local a=(); while (($#)); do case $1 in -o|-g) shift;; *) a+=(\"$1\");; esac; shift; done; command install \"${a[@]}\"; }\n"
                  f"{agent}{bodies}{door}\necho \"var=$RELEASE_SIGNERS_FILE\"\n")
        done = subprocess.run(["bash", "-c", script], env=copy.env, capture_output=True, text=True,
                              stdin=subprocess.DEVNULL)
        return copy.passport.read_text(), f"{done.stdout}{done.stderr} код {done.returncode}"
    return run


def case_installer_resume(copy: Copy) -> None:
    """--resume при отметке шага 0: строка паспорта появляется только после сверки подписи."""
    text = installer_text()
    if not text:
        return
    check("установщик: ключ до шага 0 и до замены прав панели",
          bool(re.search(r"^pin_release_key_on_resume\b.*\npin_release_key\b.*\nшаг_0$", text, re.M)))
    resume = installer_stand(copy, text)
    passport, said = resume("5", copy.key)
    check("установщик: --resume вписал строку, переменная ведёт на ключ",
          f'{KEY}="{copy.target}"' in passport and f"var={copy.target}\n" in said, said)
    passport, said = resume("6", copy.alien)
    check("установщик: подпись не сошлась — строки и ключа нет, установка идёт дальше",
          KEY not in passport and not copy.target.exists() and "var=\n" in said and "код 0" in said, said)
    passport, said = resume("7", copy.key, act="sudo x")
    check("установщик: root-акт файла ключа не кладёт и строки без него не пишет",
          KEY not in passport and not copy.target.exists(), said)
    line = f'{KEY}="{copy.target}"'
    for name, mode in (("0644", 0o644), ("0600", 0o600)):
        passport, said = resume("9" if mode == 0o644 else "10", copy.key, act="sudo x", laid=copy.key, mode=mode)
        check(f"установщик: root-акт, наш ключ {name} лежит без строки — строка дописана",
              line in passport and f"var={copy.target}\n" in said and stat.S_IMODE(copy.target.stat().st_mode) == 0o644, said)
    passport, said = resume("11", copy.key, act="sudo x", laid=copy.alien)
    check("установщик: root-акт, лежит чужой ключ — строки нет, ключ прежний",
          KEY not in passport and copy.target.read_text() == copy.signers_line(copy.alien) and "код 0" in said, said)
    for number, act in (("12", ""), ("13", "sudo x")):
        passport, said = resume(number, copy.key, act=act, laid=copy.key, agent_sees="000")
        check(f"установщик: {'root-акт' if act else '--resume'}, лежащий ключ агенту не читается — строки нет",
              KEY not in passport and "код 0" in said, said)
    check("установщик: без --resume ключа не кладёт", KEY not in resume("8", copy.key, flag="0")[0])


def case_installer_list(copy: Copy) -> None:
    """Список копий судит обе двери установщика: --resume и чистую установку."""
    text = installer_text()
    if not text:
        return
    run = installer_stand(copy, text)
    mine, other = (hashlib.sha256(name.encode()).hexdigest() for name in ("stand", "чужая"))
    refused = "ключ выпуска не закреплён: "
    doors = (("--resume", "pin_release_key_on_resume", "1"), ("чистая установка", "pin_release_key", "0"))
    number = 20
    for where, door, flag in doors:
        for name, copies, why in (("чужой хеш", other + "\n", "копии нет в списке"), ("списка нет", None, "не прочитан"),
                                  ("список пуст", "\n", "пуст"), ("список не UTF-8", "*\n\udcff\n", "не прочитан"), ("свой хеш", f"{other}\n{mine}\n", ""),
                                  ("звезда", "*\n", "")):
            number += 1
            passport, said = run(str(number), copy.key, flag=flag, door=door, copies=copies)
            if why:
                lines = [line for line in said.splitlines() if refused in line]
                check(f"установщик, {where}: {name} — ключа нет, причина одной строкой, код 0",
                      not copy.target.exists() and KEY not in passport and "var=\n" in said and "код 0" in said
                      and len(lines) == 1 and why in lines[0] and len(said.splitlines()) == 3, said)
            else:
                check(f"установщик, {where}: {name} — ключ закреплён",
                      copy.target.is_file() and f"var={copy.target}\n" in said and refused not in said, said)
        number += 1
        _, said = run(str(number), copy.key, flag=flag, door=door, copies=other + "\n", laid=copy.key, pinned=str(copy.target))
        check(f"установщик, {where}: копии нет в списке, ключ уже закреплён — остаётся, лишних слов нет",
              copy.target.read_text() == copy.signers_line(copy.key) and f"var={copy.target}\n" in said
              and refused not in said, said)
        number += 1
        passport, said = run(str(number), copy.key, flag=flag, door=door, copies=other + "\n", laid=copy.key)
        check(f"установщик, {where}: копии нет в списке, файл лежит без строки — файл цел, строки нет",
              copy.target.read_text() == copy.signers_line(copy.key) and KEY not in passport and "var=\n" in said
              and refused in said, said)
    passport, said = run("40", copy.key, act="sudo x", copies=other + "\n", laid=copy.key)
    check("установщик, root-акт: копии нет в списке — строка не дописана, файл цел",
          copy.target.is_file() and KEY not in passport and refused in said, said)


CASES = (case_key_table, case_key_race, case_passport_table, case_source_strict, case_writer_door, case_deliver,
         case_version_folder, case_asleep, case_allowed_list, case_report_words, case_never_locks, case_refusal_words, case_panel_words, case_release_gate,
         case_atomic_push, case_installer_resume, case_installer_list)


def main() -> int:
    for case in CASES:
        with tempfile.TemporaryDirectory(prefix="release-key-pin-") as folder:
            try:
                case(Copy(Path(folder)))
            except Exception:
                check(case.__name__, False, traceback.format_exc(limit=-2).strip()[-400:])
    print(f"ИТОГ: случаев {len(CASES)}, проверок {passed + len(failures)}, неудач {len(failures)}")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
