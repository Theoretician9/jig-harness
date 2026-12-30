#!/usr/bin/env python3
"""Проба крючка письма (ключ EVOLUTION_LETTER_HOOK) — написана ДО кода.

Что охраняется. Копия сама решает, что делать с письмом сети: файл из ключа получает
`--letter <входящий> --from <подписант> --ref <путь>@<sha>` после доставки и
`--delivered <заказ> --ref <путь>@<sha>` после отправки письма со строкой «Заказ: ord-…».
Письмо важнее крючка: отказ, зависание и отсутствие файла не теряют письмо, не роняют тик и
не доставляют второй раз. Тело письма — чужие слова: ни в доводы, ни в окружение, ни в оболочку.

Стенд — стенд пробы сети (test_evolution_net.py): голый file://-«хостинг», свои ключи,
журналы и состояние. Крючок стенда пишет в файл доводы, окружение и открытые файлы.

    python3 scripts/test_evolution_net_hook.py [--случай доставка|беды|право|отправка]

Дверь мутаций: HARNESS_EVOLUTION_NET (evolution-net.py под пробой).
Последняя строка: `evolution-net --крючок: случаев N, падений F`.
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE / "lib"))
import test_evolution_net as net  # noqa: E402
from selftest_cases import Cases  # noqa: E402

A, B = net.MAIL_A, net.MAIL_B
ALLOWED_ENV = {"PATH", "HOME", "LANG", "LC_ALL"}
LOG_WORD = "крючок письма"
STUB = """#!{python}
import json, os, subprocess, sys, time
root = {root!r}
letter = sys.argv[2] if sys.argv[1:2] == ["--letter"] else ""
journal = os.path.join(os.path.dirname(os.path.dirname(letter)), {journal!r})
fds = []
for fd in os.listdir("/proc/self/fd"):
    try:
        fds.append(os.readlink("/proc/self/fd/" + fd))
    except OSError:
        pass
call = dict(argv=sys.argv[1:], fds=fds, env=open("/proc/self/environ", "rb").read().decode(errors="replace"),
            laid=bool(letter) and os.path.exists(letter),
            noted=os.path.exists(journal) and sum(1 for _ in open(journal, encoding="utf-8")))
with open(os.path.join(root, "calls.jsonl"), "a", encoding="utf-8") as out:
    out.write(json.dumps(call) + "\\n")
if os.path.exists(os.path.join(root, "hang")):
    child = subprocess.Popen(["sleep", "300"])
    with open(os.path.join(root, "child"), "w") as out:
        out.write(str(child.pid))
    time.sleep(300)
sys.exit(1 if os.path.exists(os.path.join(root, "fail")) else 0)
"""
# Точка входа с укороченными пределами: сама проба не ждёт минуту зависшего крючка.
SHORT = """import importlib.util, sys
spec = importlib.util.spec_from_file_location("evolution_net_short", {script!r})
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
module.HOOK_LIMIT_S, module.HOOK_TICK_S = {limit}, {tick}
sys.exit(module.main(sys.argv[1:]))
"""

cases = Cases()
check = cases.check


class Hook:
    """Крючок стенда: файл-признак fail — код 1, hang — висит вместе с потомком."""

    def __init__(self, root: Path) -> None:
        self.root = root / "hook"
        self.root.mkdir()
        self.path = self.root / "letter-hook.py"
        self.path.write_text(STUB.format(python=sys.executable, root=str(self.root), journal=net.MAIL_JOURNAL),
                             encoding="utf-8")
        self.path.chmod(0o755)
        self.seen = 0

    def calls(self) -> list:
        """Вызовы с прошлого чтения."""
        log = self.root / "calls.jsonl"
        lines = log.read_text(encoding="utf-8").splitlines() if log.exists() else []
        fresh, self.seen = [json.loads(line) for line in lines[self.seen:]], len(lines)
        return fresh

    def argv(self) -> list:
        return [call["argv"] for call in self.calls()]


def set_hook(copy, value: str) -> None:
    copy.conf = copy.st.write_conf(EVOLUTION_ROLE="copy", EVOLUTION_KEY=str(copy.key),
                                   EVOLUTION_DIR=str(copy.clone), EVOLUTION_LETTER_HOOK=value)


def send_in(st, keys, gist: str, body: str = net.MAIL_BODY) -> str:
    """Письмо A → B легло на хостинг; «путь@sha»."""
    path = net.mail_path(A, B, gist)
    return f"{path}@{st.add({path: net.entry(A, 'вопрос', to=B, body=body)}, keys.x)}"


def hook_log(copy) -> list:
    path = copy.log / "evolution-net.log"
    lines = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
    return [line for line in lines if LOG_WORD in line]


def short_tick(copy, limit: float, tick: float):
    """Тик копии с пределами крючка limit (один вызов) и tick (все вызовы тика)."""
    real = net.SCRIPT
    wrapper = copy.st.root / "short.py"
    wrapper.write_text(SHORT.format(script=str(real), limit=limit, tick=tick), encoding="utf-8")
    net.SCRIPT = wrapper
    try:
        return copy.run("--читать")
    finally:
        net.SCRIPT = real


def alive(pid: int) -> bool:
    try:
        return Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0] != "Z"
    except OSError:
        return False


def case_delivery(base: Path, keys) -> None:
    st, _a, b = net.mail_stand(base, keys, "delivery")
    hook = Hook(st.root)
    set_hook(b, "")
    send_in(st, keys, "empty")
    r = b.run("--читать")
    # К1 — краснеет, если пустой ключ зовёт что-то или меняет состояние читателя
    check("К1 пустой ключ: код 0, письмо лежит, вызовов нет, очереди крючка в состоянии нет", (0, 1, [], False),
          (r.rc, len(b.inbox()), hook.calls(), "letter_hook" in b.read_state()))
    set_hook(b, str(hook.path))
    ran, before = st.root / "ran", set(b.inbox())
    ref = send_in(st, keys, "hooked", f"$(touch {ran}) `touch {ran}` \"'; touch {ran}; echo '\n")
    os.environ["PROBE_SECRET_TOKEN"] = "секрет-пробы"   # стенд наследует окружение зовущего
    try:
        r = b.run("--читать")
    finally:
        del os.environ["PROBE_SECRET_TOKEN"]
    fresh = [str(path) for path in b.inbox() if path not in before]
    calls = hook.calls()
    # К2 — краснеет, пока доставка не зовёт крючок, зовёт дважды или не с теми доводами
    check("К2 доставка: один вызов --letter <входящий> --from <подписант> --ref <путь>@<sha>",
          (0, [["--letter", *fresh, "--from", A, "--ref", ref]]), (r.rc, [c["argv"] for c in calls]))
    call = calls[0] if calls else {"argv": [], "env": "вызова нет", "fds": [".lock"], "laid": False, "noted": 0}
    # К3 — краснеет, если крючок позван раньше, чем письмо легло и записано
    check("К3 к вызову письмо лежит и записано в журнал", (True, 2), (call["laid"], call["noted"]))
    names = {pair.split("=", 1)[0] for pair in call["env"].split("\0") if pair}
    # К4 — краснеет, если окружение тика уходит крючку целиком
    check("К4 в окружении только PATH, HOME и язык", set(), names - ALLOWED_ENV)
    # К5 — краснеет, если замок тика открыт у крючка: тик кончился бы, а замок остался занят
    check("К5 замка тика среди открытых файлов крючка нет", [], [x for x in call["fds"] if x.endswith(".lock")])
    # К6 — краснеет, если тело идёт в доводы, окружение или оболочку
    check("К6 тело с $(…) и кавычками не исполнено и крючку не передано", (True, False, False),
          (bool(calls), ran.exists(), "touch" in json.dumps(call["argv"]) + call["env"]))
    r = b.run("--читать")
    # К7 — краснеет, если крючок зовётся на каждом тике
    check("К7 повторный тик крючок не зовёт", (0, []), (r.rc, hook.calls()))
    refs = [send_in(st, keys, "late-one"), send_in(st, keys, "late-two")]
    r = short_tick(b, 60, 0)
    # К8, К9 — краснеют, если вышедшее время тика держит письма или теряет вызовы
    check("К8 время тика вышло: письма лежат, вызовов пока нет", (0, 4, []), (r.rc, len(b.inbox()), hook.calls()))
    r = b.run("--читать")
    check("К9 следующий тик зовёт отложенное по порядку", (0, 4, refs),
          (r.rc, len(b.inbox()), [argv[-1] for argv in hook.argv()]))


def case_troubles(base: Path, keys) -> None:
    st, _a, b = net.mail_stand(base, keys, "troubles")
    hook = Hook(st.root)
    set_hook(b, str(hook.path))
    (hook.root / "fail").touch()
    send_in(st, keys, "fail")
    r = b.run("--читать")
    # Б1 — краснеет, если код 1 роняет тик, теряет письмо или проходит молча
    check("Б1 крючок с кодом 1: тик 0, письмо лежит, строка в журнале", (0, 1, 1, 1),
          (r.rc, len(b.inbox()), len(hook.calls()), len(hook_log(b))))
    (hook.root / "hang").touch()
    send_in(st, keys, "hang")
    started = time.monotonic()
    r = short_tick(b, 3, 60)
    took = time.monotonic() - started
    child = hook.root / "child"
    # Б2 — краснеет, если предела нет, потомок крючка пережил его или беда не названа
    check("Б2 зависший крючок: тик 0, письмо лежит, снят вместе с потомком, строка в журнале",
          (0, 2, 1, True, False, 2, True),
          (r.rc, len(b.inbox()), len(hook.calls()), child.exists(),
           child.exists() and alive(int(child.read_text())), len(hook_log(b)), took < 120))
    (hook.root / "hang").unlink()
    set_hook(b, str(hook.root / "нет-такого"))
    send_in(st, keys, "absent")
    r = b.run("--читать")
    check("Б3 файла крючка нет: тик 0, письмо лежит, строка в журнале", (0, 3, 3),
          (r.rc, len(b.inbox()), len(hook_log(b))))
    set_hook(b, str(hook.path))
    hook.path.chmod(0o757)
    send_in(st, keys, "writable")
    r = b.run("--читать")
    # Б4 — краснеет, если зовётся файл, который может переписать посторонний
    check("Б4 писать может любой: не позван, письмо лежит, причина в журнале", (0, 4, [], 4, True),
          (r.rc, len(b.inbox()), hook.calls(), len(hook_log(b)), "писать может" in "".join(hook_log(b)[-1:])))
    hook.path.chmod(0o755)
    r = b.run("--читать")
    check("Б5 следующий тик: писем столько же, неудавшееся не повторяется", (0, 4, 4, []),
          (r.rc, len(b.inbox()), len(b.journal()), hook.calls()))


def foreign_owner_refusal(module, path: Path) -> str:
    """Ответ на файл постороннего: root отдаёт файл чужому, прочим чужой — сам зовущий."""
    if os.geteuid() == 0:
        os.chown(path, 65534, -1)
        return module.hook_refusal(str(path))
    real = os.geteuid
    os.geteuid = lambda: real() + 1
    try:
        return module.hook_refusal(str(path))
    finally:
        os.geteuid = real


def case_rights(base: Path, _keys) -> None:
    module = net.load_script(None)
    base.mkdir()
    good, refusal = Hook(base).path, module.hook_refusal
    check("П1 свой файл 0755 в своём каталоге — можно", "", refusal(str(good)))
    link, plain, open_dir = base / "link.py", base / "plain.py", base / "open"
    link.symlink_to(good)
    plain.write_text("#!/bin/true\n", encoding="utf-8")
    open_dir.mkdir()
    inside = open_dir / "hook.py"
    inside.write_bytes(good.read_bytes())
    inside.chmod(0o755)
    check("П2 тот же файл в каталоге 0755 — можно", "", refusal(str(inside)))
    open_dir.chmod(0o777)
    for name, path in (("относительный путь", os.path.relpath(good)), ("символическая ссылка", str(link)),
                       ("не исполняемый", str(plain)), ("каталог", str(base)),
                       ("каталог, где файл подменит любой", str(inside)), ("пути нет", str(base / "none"))):
        check(f"П3 нельзя: {name}", True, bool(refusal(path)))
    good.chmod(0o775)
    check("П4 нельзя: писать может группа", True, "писать может" in refusal(str(good)))
    good.chmod(0o755)
    check("П5 нельзя: владелец — посторонний", True, "владелец" in foreign_owner_refusal(module, good))


def case_sending(base: Path, keys) -> None:
    st, a, _b = net.mail_stand(base, keys, "sending")
    hook = Hook(st.root)
    set_hook(a, str(hook.path))

    def send(gist: str, body: str) -> tuple:
        sha = net.printed_sha(a.run("--письмо", B, str(a.letter(B, gist, body=body))))
        return sha, a.run("--отправить", sha or "0" * 40)

    sha, r = send("order", "Новая версия готова.\n\nЗаказ: ord-20261204-0001\n")
    # О1 — краснеет, пока отправка не называет крючку сданный заказ
    check("О1 письмо со строкой «Заказ: ord-…»: один вызов --delivered с путём@sha",
          (0, sha, [["--delivered", "ord-20261204-0001", "--ref", f"{net.mail_path(A, B, 'order')}@{sha}"]]),
          (r.rc, st.remote_main(), hook.argv()))
    r = a.run("--отправить", sha)
    check("О2 повторная отправка ушедшего крючок не зовёт", (0, []), (r.rc, hook.calls()))
    sha, r = send("plain", "См. Заказ: ord-20261204-0009\nЗаказ: ord-20261204-0009 выше.\n")
    # О3 — краснеет, если сдачей считается упоминание внутри строки
    check("О3 номер внутри строки — не сдача, вызова нет", (0, sha, []), (r.rc, st.remote_main(), hook.calls()))
    (hook.root / "fail").touch()
    sha, r = send("order-fail", "Готово.\n\nЗаказ: ord-20261204-0003\n")
    # О4 — краснеет, если сбой крючка превращает ушедшее письмо в отказ двери
    check("О4 крючок с кодом 1: отправка 0, письмо ушло, строка в журнале", (0, sha, 1, 1),
          (r.rc, st.remote_main(), len(hook.calls()), len(hook_log(a))))


CASES = {"доставка": case_delivery, "беды": case_troubles, "право": case_rights, "отправка": case_sending}


def main(argv: list[str]) -> int:
    os.umask(0o022)   # каталоги стенда не для записи группы, какой бы umask ни был у зовущего
    chosen = argv[argv.index("--случай") + 1].split(",") if "--случай" in argv else list(CASES)
    with tempfile.TemporaryDirectory(prefix="evolution-net-hook-") as tmp:
        keys = net.Keys(Path(tmp) / "keys")
        for name in chosen:
            try:
                CASES[name](Path(tmp) / name, keys)
            except Exception as error:  # падение случая — провал, а не тишина
                check(f"случай {name} дошёл до конца", "дошёл", f"упал: {type(error).__name__}: {str(error)[:160]}")
    print(f"evolution-net --крючок: случаев {cases.paths}, падений {cases.failures}")
    return 0 if cases.ok else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
