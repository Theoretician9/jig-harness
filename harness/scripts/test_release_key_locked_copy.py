#!/usr/bin/env python3
"""Запертая ключом выпуска копия отпирается без root и владельца — от начала до конца.

Спека: docs/specs/2026-12-24-release-key-delivery.md, §5.2. Три беды: ключ не читается агенту, закреплён
неверный ключ, пропала строка паспорта. Стенд — test_update_relaunch.py: публичная сборка, пакет и
копия, настоящий update.py отдельным процессом; выпуски подписаны ключом стенда. Панель и root заменяет
client.py стенда: он зовёт root-часть над каталогом стенда. Живой панели проба не касается.
У каждой беды есть контроль: без выхода копия выпуск не берёт. Для неверного ключа здесь только контроль:
выход привезёт выпуск-спаситель, его код и случаи — заплата void-keys-rescue.patch в каталоге задачи.

    python3 scripts/test_release_key_locked_copy.py      # 0 — неудач 0, 1 — красная
"""
from __future__ import annotations

import json
import stat
import subprocess
import sys
import traceback
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE / "lib")]
import release_key_pin  # noqa: E402
import release_signature  # noqa: E402
import test_update_relaunch as relaunch  # noqa: E402

KEY = "RELEASE_SIGNERS_FILE"
CONFIG = "harness/config"
UNLOCK = "if release_key_delivery.is_unusable():"
TERM = "RELEASE_TRANSITION_FLOOR = datetime(2027, 4, 1, tzinfo=timezone.utc).timestamp()"
# Root прочёл бы и файл без прав; хозяин стенда — нет, поэтому право на чтение он сперва даёт себе.
CLIENT = """import os, sys
from pathlib import Path
sys.path.insert(0, {lib!r})
import release_key_pin as pin
place = pin.Place(etc=Path({etc!r}), owner=os.getuid())
if place.key.exists() and not os.access(place.key, os.R_OK):
    place.key.chmod(0o600)
code, words = pin.run(sys.argv[2], sys.argv[3], Path({source!r}), place)
print(words)
sys.exit(code)
"""
failures: list[str] = []
passed = 0


def check(name: str, ok: bool, detail: object = "") -> None:
    global passed
    if ok:
        passed += 1
        print(f"ok {name}")
    else:
        failures.append(name)
        print(f"ПЛОХО {name}: {detail}")


class Locked(relaunch.Стенд):
    """Копия стоит на подписанном выпуске 1, вышел подписанный выпуск 2."""

    def __init__(self, updater: dict | None = None):
        super().__init__(у_копии=updater or relaunch.новый_обновлятор(), релиз_а=relaunch.новый_обновлятор(), релиз_б=relaunch.новый_обновлятор())
        self.keys = {name: self._keygen(name) for name in ("ours", "alien")}
        self.source, self.etc = self.корень / "src", self.корень / "home/.harness"
        self.target, self.passport = self.etc / "release-signers", self.etc / "install.conf"
        self.etc.chmod(0o755)
        self.passport.chmod(0o644)
        for root in (self.source, self.проект):
            (root / CONFIG / "release-signers").write_text(self.line("ours"))
            (root / CONFIG / "release-signers-copies").write_text("*\n")
        client = self.проект / "harness/panel/client.py"
        client.parent.mkdir(parents=True)
        client.write_text(CLIENT.format(lib=str(self.проект / "scripts/lib"), etc=str(self.etc),
                                        source=str(self.проект / CONFIG / "release-signers")))
        self.first = self.release(1)
        relaunch.гит("fetch", "-q", "--tags", "origin", где=self.пакет)
        relaunch.гит("reset", "-q", "--hard", self.first, где=self.пакет)
        self.версия.write_text(json.dumps({"коммит": self.first}))
        self.second = self.release(2)

    def _keygen(self, name: str) -> Path:
        path = self.корень / f"{name}-key"
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(path)], check=True,
                       stdin=subprocess.DEVNULL, capture_output=True)
        return path

    def line(self, name: str) -> str:
        kind, body = Path(f"{self.keys[name]}.pub").read_text().split()[:2]
        return f'harness-release namespaces="git" {kind} {body}\n'

    def finger(self, name: str) -> str:
        return release_key_pin.parse_signer(self.line(name))[1]

    def release(self, number: int) -> str:
        (self.source / "VERSION").write_text(f"{number}\n")
        relaunch.гит("add", "-A", где=self.source)
        relaunch.гит("commit", "-q", "-m", f"выпуск {number}", где=self.source)
        commit = relaunch.гит("rev-parse", "HEAD", где=self.source)
        body = f"v{number}\n\n{release_signature.MANIFEST_HEADER}\n{release_signature.build_manifest(self.source, commit)}"
        subprocess.run(["git", "-c", "gpg.format=ssh", "-c", f"user.signingkey={self.keys['ours']}", "tag", "-s",
                        f"v{number}", commit, "-F", "-"], cwd=self.source, input=body, text=True, check=True)
        relaunch.гит("push", "-q", "origin", "master", f"v{number}", где=self.source)
        return commit

    def lock(self, key: str, mode: int = 0o644, named: bool = True) -> None:
        self.target.write_text(self.line(key))
        self.target.chmod(mode)
        if named:
            with self.passport.open("a") as out:
                out.write(f'{KEY}="{self.target}"\n')

    def on(self, commit: str) -> bool:
        return self.пакет_на() == commit and commit in self.версия_записана()

    def bridge(self) -> str:
        return relaunch.вывод(self.пустить(["bash", "-c", relaunch.команда_перехода().format(проект=self.проект)]))

    def pin(self) -> str:
        return relaunch.вывод(self.пустить([sys.executable, str(self.проект / "scripts/update.py"), "--pin-release-key"]))


def updater_with(was: str, now: str) -> dict:
    return relaunch.заменить_раз(relaunch.новый_обновлятор(), was, now)


def case_unreadable(stand) -> None:
    copy = stand(updater=updater_with(UNLOCK, "if False:"))
    copy.lock("ours", 0)
    said = relaunch.вывод(copy.поставить())
    check("контроль: ключ не читается, починки нет — выпуск не взят, причина названа",
          copy.on(copy.first) and "не читается" in said and "подпись не сошлась" not in said, said[-600:])
    copy = stand()
    copy.lock("ours", 0)
    said = relaunch.вывод(copy.поставить())
    check("ключ не читается — постановка вернула права и взяла выпуск",
          copy.on(copy.second) and stat.S_IMODE(copy.target.stat().st_mode) == 0o644, said[-600:])


def case_wrong_key(stand) -> None:
    copy = stand()
    copy.lock("alien")
    said = copy.bridge()
    check("контроль: неверный ключ, выпуск без исключения — и командой перехода не взят",
          copy.on(copy.first) and "подпись не сошлась" in said, said[-600:])
    check("неверный ключ не заменён: это дело root", copy.target.read_text() == copy.line("alien"))


def case_lost_line(stand) -> None:
    copy = stand()
    copy.lock("ours", named=False)
    said = relaunch.вывод(copy.поставить())
    check("строка пропала, срок идёт — выпуск взят и строка вернулась",
          copy.on(copy.second) and f'{KEY}="{copy.target}"' in copy.passport.read_text(), said[-600:])
    copy = stand(updater=updater_with(TERM, "RELEASE_TRANSITION_FLOOR = 0"))
    copy.lock("ours", named=False)
    (copy.журналы / "release-key-transition-start").write_text("0\n")
    said = relaunch.вывод(copy.поставить())
    check("контроль: строка пропала, срок вышел — выпуск не взят", copy.on(copy.first) and "срок истёк" in said, said[-600:])
    said = copy.pin()
    check("команда агента вернула строку", f"закреплён {copy.finger('ours')}" in said and KEY in copy.passport.read_text(), said)
    said = relaunch.вывод(copy.поставить())
    check("после неё выпуск взят с проверкой подписи", copy.on(copy.second), said[-600:])


CASES = (case_unreadable, case_wrong_key, case_lost_line)


def main() -> int:
    for case in CASES:
        stands: list[Locked] = []

        def stand(updater: dict | None = None) -> Locked:
            stands.append(Locked(updater))
            return stands[-1]
        try:
            case(stand)
        except Exception:
            check(case.__name__, False, traceback.format_exc(limit=-2).strip()[-500:])
        finally:
            for made in stands:
                made.убрать()
    print(f"ИТОГ: случаев {len(CASES)}, проверок {passed + len(failures)}, неудач {len(failures)}")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
