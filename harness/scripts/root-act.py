#!/usr/bin/python3 -I
"""Root-акт установки из ПОДПИСАННОГО выпуска: root не исполняет файлов из дерева агента.

`sudo bash <пакет>/USTANOVIT.sh --resume` исполнял под root файлы, которые правит агент:
подменённый до акта установщик или дверь становились root-кодом. Сверка внутри установщика
границы не даёт — его правит тот же агент. Поэтому сверяет эта копия: она лежит у root, и у
пакета берёт только байты тега.

    sudo /usr/local/lib/harness/root-act [--check] <каталог пакета> <тег>

Порядок: тег из репозитория агента пачкой git, от пользователя AGENT_USER паспорта → чистый
репозиторий root → подпись тега и манифест sha256 всех файлов → не старше прошлого акта и
установщик знает root-act → выкладка в каталог root → установщик оттуда с --resume.
--check останавливается до выкладки.

Ставит установщик, root:root, вместе с lib/release_signature.py. Правила NOPASSWD у двери нет
намеренно: это акт хозяина машины, новых прав агенту она не даёт.
Ключ проверки — только /etc/harness/release-signers: RELEASE_SIGNERS_FILE паспорта может
указывать на файл агента, а такой файл для root не доказательство.

Коды: 0 сделано · 1 отказ, установщик не запущен · 2 кривые доводы · иное — код установщика.
"""
from __future__ import annotations

import os
import pwd
import re
import stat
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "lib"))
import release_signature  # noqa: E402

CLEAN_ENV = {"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LC_ALL": "C.UTF-8", "HOME": "/nonexistent",
             "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_TERMINAL_PROMPT": "0"}
TAG = re.compile(r"v[0-9]{1,6}(\.[0-9]{1,6}){1,3}")
# Тег едет со всей историей пакета: при загруженной машине сверка шла 7 минут.
GIT_SECONDS = 3600
# Установщик без этого слова берёт root-код из дерева агента, хотя сам подписан верно.
INSTALLER_MARK = "HARNESS_ROOT_ACT"


@dataclass(frozen=True)
class Place:
    """Места root; проба подставляет свои, у запущенной двери они постоянные."""
    signers: Path = Path("/etc/harness/release-signers")
    passport: Path = Path("/etc/harness/install.conf")
    base: Path = Path("/usr/local/lib/harness")
    top: Path = Path("/")
    owner: int = 0

    @property
    def stamp(self) -> Path:
        return self.base / "root-act.version"


class Refusal(Exception):
    pass


def clean_environment() -> None:
    os.environ.clear()
    os.environ.update(CLEAN_ENV)
    os.umask(0o022)


def require_root_only(path: Path, place: Place) -> None:
    """Путь до top меняет только root: иначе подменить можно и сам файл, и каталог над ним."""
    for step in (path, *path.parents):
        try:
            info = step.lstat()
        except FileNotFoundError:
            raise Refusal(f"не закреплён у root: нет {step}") from None
        if stat.S_ISLNK(info.st_mode):
            raise Refusal(f"{step} — ссылка, а не свой файл root")
        if info.st_uid != place.owner:
            raise Refusal(f"{step}: владелец не root")
        if info.st_mode & 0o022:
            raise Refusal(f"{step}: права дают запись не только root")
        if step == place.top:
            return


def git(repo: Path, *args: str) -> str:
    done = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True,
                          errors="replace", timeout=GIT_SECONDS, stdin=subprocess.DEVNULL)
    if done.returncode:
        raise Refusal(f"git {args[0]}: {done.stderr.strip()[-300:]}")
    return done.stdout.strip()


def agent_account(place: Place) -> pwd.struct_passwd:
    """Агент — из паспорта root. Владелец каталога пакета не ответ: каталог агент подменит
    ссылкой на root-овый, и git прочёл бы его настройки под root."""
    named = re.findall(r'^AGENT_USER="?([a-z_][a-z0-9_-]*)"?\s*(?:#.*)?$',
                       place.passport.read_text(encoding="utf-8"), re.M)
    if not named:
        raise Refusal(f"в {place.passport} нет годного AGENT_USER")
    try:
        account = pwd.getpwnam(named[-1])
    except KeyError:
        raise Refusal(f"AGENT_USER «{named[-1]}» — нет такого пользователя") from None
    if account.pw_uid == 0:
        raise Refusal("AGENT_USER — root: пакет агента от root не читается")
    return account


def bundle_tag(package: Path, tag: str, target: Path, agent: pwd.struct_passwd) -> None:
    """Тег из репозитория агента: git там исполняет команды из его .git/config, поэтому
    идёт от агента и отдаёт только байты. Права не сбрасывает лишь тот, кто уже агент."""
    drop = {} if agent.pw_uid == os.geteuid() else {
        "user": agent.pw_uid, "group": agent.pw_gid, "extra_groups": []}
    with target.open("wb") as out:
        done = subprocess.run(["git", "-C", str(package), "bundle", "create", "-q", "-", f"refs/tags/{tag}"],
                              stdout=out, stderr=subprocess.PIPE, stdin=subprocess.DEVNULL, cwd="/",
                              timeout=GIT_SECONDS, start_new_session=True, **drop)
    if done.returncode:
        raise Refusal(f"тег {tag} не взят из {package}: "
                      f"{done.stderr.decode(errors='replace').strip()[-300:]}")


def numbers(version: str) -> tuple[int, ...]:
    return tuple(int(part) for part in version.split("."))


def require_not_older(tag: str, place: Place) -> None:
    """Старый выпуск подписан так же верно, но возвращает закрытые дыры."""
    if place.stamp.exists() and numbers(tag[1:]) < numbers(place.stamp.read_text().strip()):
        raise Refusal(f"{tag} старше выпуска прошлого root-акта ({place.stamp.read_text().strip()})")


def verified_repo(package: Path, tag: str, work: Path, place: Place) -> Path:
    bundle, repo = work / "tag.bundle", work / "repo"
    bundle_tag(package, tag, bundle, agent_account(place))
    repo.mkdir()
    git(repo, "init", "-q", "--template=")
    git(repo, "-c", "transfer.fsckObjects=true", "fetch", "-q", "--no-tags", str(bundle),
        f"refs/tags/{tag}:refs/tags/{tag}")
    commit = git(repo, "rev-parse", f"refs/tags/{tag}^{{commit}}")
    verdict = release_signature.verify_release(repo, tag, commit, place.signers)
    if not verdict["accepted"]:
        raise Refusal(f"выпуск {tag} не принят: {verdict['reason']}")
    if git(repo, "show", f"{commit}:VERSION") != tag[1:]:
        raise Refusal(f"VERSION выпуска не равен тегу {tag}")
    if INSTALLER_MARK not in git(repo, "show", f"{commit}:USTANOVIT.sh"):
        raise Refusal(f"установщик выпуска {tag} не знает root-act: нужен выпуск новее")
    return repo


def install(repo: Path, package: Path, tag: str, work: Path, place: Place) -> int:
    release = work / "release"
    release.mkdir()
    git(repo, f"--work-tree={release}", "checkout", "-q", "-f", f"refs/tags/{tag}", "--", ".")
    place.stamp.write_text(tag[1:] + "\n")
    # Значение — команда повтора для советов установщика: сам он лежит во временном каталоге.
    again = f"sudo {place.base}/root-act {package} {tag}"
    return subprocess.run(["/bin/bash", str(release / "USTANOVIT.sh"), "--resume"], cwd="/",
                          env={**CLEAN_ENV, "HOME": "/root", INSTALLER_MARK: again}).returncode


def act(package: Path, tag: str, check_only: bool, place: Place = Place()) -> int:
    try:
        if not TAG.fullmatch(tag):
            raise Refusal(f"«{tag}» — не тег выпуска (vX.Y.Z)")
        require_root_only(place.signers, place)
        require_root_only(place.passport, place)
        require_root_only(place.base, place)
        require_not_older(tag, place)
        with tempfile.TemporaryDirectory(prefix="release-", dir=place.base) as folder:
            repo = verified_repo(package, tag, Path(folder), place)
            print(f"root-act: выпуск {tag} подписан ключом {place.signers}, файлы равны манифесту", flush=True)
            return 0 if check_only else install(repo, package, tag, Path(folder), place)
    except (Refusal, OSError, ValueError, KeyError, subprocess.SubprocessError) as trouble:
        print(f"root-act: отказ: {trouble}", file=sys.stderr)
        return 1


def main(argv: list[str]) -> int:
    check_only = argv[:1] == ["--check"]
    rest = argv[check_only:]
    if len(rest) != 2:
        print(__doc__, file=sys.stderr)
        return 2
    if os.geteuid() != 0:
        print("root-act: отказ: нужен root", file=sys.stderr)
        return 1
    clean_environment()
    return act(Path(rest[0]), rest[1], check_only)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
