#!/usr/bin/env python3
"""Предметы согласия на выкат, публикацию и одобрение спеки — одна строка на предмет.

Строку считают ворота (deploy_guard.py), publish.sh и запрос кнопки (ask-consent.py)
ОДНОЙ функцией из этого файла: нажатие «Да» привязано к строке, и если бы они
считали по-разному, кнопка либо не открывала бы дверь, либо открывала чужую.
Пуш считает свой push_subject.py; его git-вызовы (срок 5 с, без подмены объектов)
переиспользуются отсюда.

    выкат        "<sha HEAD> <realpath дерева>"
    публикация   "<sha HEAD пакета или среза поезда> <адрес без учётки> refs/heads/<ветка>
                  <вершина на удалённом> <вершина ветки сборки или -> <пакет> <сборка>"
    перепись     "<адрес без учётки> refs/heads/<ветка> <вершина удалённого до>..<новый sha>
                  <sha256 списка «sha ref» удалённого до, 12 знаков>"
    спека        "<id задачи> <sha256 файла спеки>"

Отказ — SubjectError с причиной для человека; «кнопкой нельзя» не пропуск: дверь
идёт дальше текстовым путём.

    python3 door_subjects.py грязь <дерево>
        причины, по которым дерево не равно коммиту (пусто — чисто); для deploy.sh
    python3 door_subjects.py сверить-публикацию <предмет замка 2> <пакет> <сборка> <удалённый> <ветка>
                             [<срез> <журнал поезда>]
        0 — предмет тот же, коммит сборки стоит на вершине, одобренной владельцем
    python3 door_subjects.py сверить-перепись <предмет ворот> <копия> <пакет> <удалённый> <ветка>
        0 — удалённый и копия те же, что на кнопке: повторный force-push тем же «Да» не пройдёт
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))
import push_subject  # noqa: E402
from push_subject import HEX40, _git, _out  # noqa: E402

SubjectError = push_subject.PushSubjectError
# Журнал ходов поезда в LOG_DIR; пишет его publish.sh (TRAIN_JOURNAL там же).
TRAIN_JOURNAL = "release-train.jsonl"
TRAIN_CONFIG = Path(__file__).resolve().parents[2] / "harness" / "config" / "release-train.yaml"
PUBLISH_FIELDS = ("sha пакета", "адрес", "ветка", "вершина удалённого", "вершина сборки", "пакет", "сборка")
NO_TIP = "-"
# Часы машины и записи журнала расходятся на секунды; запись дальше в будущем — подлог или сбой часов.
FUTURE_SKEW = dt.timedelta(minutes=5)


def _whitespace_free(path: str, what: str) -> str:
    """Путь в строке предмета разделяется пробелом: путь с пробелом разобрать нельзя."""
    if re.search(r"\s", path):
        raise SubjectError(f"{what} с пробелом в пути — не кнопкой")
    return path


def tree_dirt(tree: str) -> list[str]:
    """Чем дерево отличается от своего HEAD: правки, неотслеженное, спрятанное флагами git.

    assume-unchanged и skip-worktree прячут правку и от status, и от diff, а сборка
    выката идёт из рабочего дерева: спрятанное уехало бы под sha, который видел владелец.
    """
    status = _out(tree, "status", "--porcelain", "--untracked-files=all", "--ignore-submodules=none")
    hidden = [f"скрыто флагом git: {line[2:]}" for line in _out(tree, "ls-files", "-v").splitlines()
              if line[:1].islower() or line[:1] == "S"]
    return [line for line in status.splitlines() if line.strip()] + hidden


def deploy_subject(tree: str) -> str:
    real = os.path.realpath(tree)
    _whitespace_free(real, "дерево")
    dirt = tree_dirt(real)
    if dirt:
        raise SubjectError(f"в {real} не закоммичено {len(dirt)}: {'; '.join(dirt[:3])} — "
                           "выкатывается только закоммиченное")
    sha = _out(real, "rev-parse", "--verify", "HEAD")
    if not HEX40.fullmatch(sha):
        raise SubjectError(f"HEAD дерева {real} не 40-значный хэш")
    return f"{sha} {real}"


def deploy_tree(install_conf: dict, harness_conf: dict) -> str:
    """Дерево выката: продукт, если он объявлен, иначе сам проект. Так же выбирает deploy.sh."""
    return (harness_conf.get("PRODUCT_REPO") or install_conf.get("PROJECT_DIR") or "").strip()


def parse_deploy_subject(subject: str) -> dict:
    sha, _, tree = subject.partition(" ")
    if not HEX40.fullmatch(sha) or not tree.startswith("/"):
        raise SubjectError(f"предмет выката не разобран: {subject[:80]}")
    return {"sha": sha, "tree": tree}


def publish_settings(harness_conf: dict) -> tuple[str, str, str]:
    """→ (каталог сборки, удалённый, ветка) из harness.conf; пустое — отказ, своих умолчаний нет."""
    settings = tuple((harness_conf.get(key) or "").strip()
                     for key in ("PUBLIC_BUILD_DIR", "PUBLIC_REMOTE", "PUBLIC_BRANCH"))
    if not all(settings):
        raise SubjectError("в harness.conf пусты PUBLIC_BUILD_DIR, PUBLIC_REMOTE или PUBLIC_BRANCH")
    return settings


def green_train_slice(journal: str, commit: str, hours: float) -> bool:
    """Есть ли ход поезда с зелёными воротами на этом срезе пакета не старше hours часов.

    Любой ход, а не последний: следующий --проверка --поезд не должен сжигать кнопку,
    уже нажатую на срез, который ворота пропустили."""
    try:
        lines = Path(journal).read_text(encoding="utf-8").splitlines()
    except OSError:
        return False
    now = dt.datetime.now().astimezone()
    oldest, newest = now - dt.timedelta(hours=hours), now + FUTURE_SKEW
    for line in lines:
        try:
            record = json.loads(line)
            when = dt.datetime.fromisoformat(str(record.get("ts")))
            step = record["data"]
        except (ValueError, AttributeError, KeyError, TypeError):
            continue
        # Строка — событие events.emit: время в корне, срез и вердикт ворот в data.
        if (step.get("срез_пакета") == commit and step.get("ворота") == "зелёные"
                and when.tzinfo is not None and oldest <= when <= newest):
            return True
    return False


def released_package(pack: str, work: str, tip: str) -> str:
    """Коммит пакета прошлого выпуска — из темы коммита сборки на вершине публичной ветки
    («версия от …, пакет <sha>»): её пишет публикация, а не неохраняемый журнал поезда."""
    done = _git(work, "log", "-1", "--format=%s", tip)
    found = re.search(r"пакет ([0-9a-f]{7,40})$", done.stdout.strip()) if done.returncode == 0 else None
    if not found:
        raise SubjectError(f"прошлый выпуск не прочитан: у вершины {tip[:12]} в сборке нет темы «…, пакет <sha>»")
    return _out(pack, "rev-parse", "--verify", f"{found[1]}^{{commit}}")


def slice_sha(pack: str, commit: str, journal: str, released: str) -> str:
    """Срез поезда: пакет ушёл вперёд, а одобряется и публикуется срез.

    Годен HEAD пакета или срез зелёного хода поезда в сроке: иначе кнопкой можно было бы
    одобрить любой старый коммит истории, а ход поезда записывает, что он резал и чем кончились ворота.
    Срез старше прошлого выпуска — откат копий: он годен, только если потомок released."""
    if not HEX40.fullmatch(commit):
        raise SubjectError(f"срез пакета — не 40-значный sha: {commit[:48]}")
    hours = float(yaml.safe_load(TRAIN_CONFIG.read_text(encoding="utf-8"))["согласие"]["срок_среза_ч"])
    if commit != _out(pack, "rev-parse", "--verify", "HEAD") and not green_train_slice(journal, commit, hours):
        raise SubjectError(f"{commit[:12]} — не HEAD пакета, и нет зелёного хода поезда на этот срез "
                           f"за {hours:g} ч ({journal})")
    if _git(pack, "merge-base", "--is-ancestor", commit, "HEAD").returncode != 0:
        raise SubjectError(f"среза {commit[:12]} нет в истории пакета")
    if _git(pack, "merge-base", "--is-ancestor", released, commit).returncode != 0:
        raise SubjectError(f"срез {commit[:12]} не потомок прошлого выпуска {released[:12]} — откат копий")
    return commit


def publish_subject(package: str, build: str, remote: str, branch: str, commit: str = "HEAD",
                    train_journal: str = "") -> str:
    pack = _whitespace_free(os.path.realpath(package), "пакет")
    work = _whitespace_free(os.path.realpath(build), "каталог сборки")
    if _git(pack, "check-ref-format", f"refs/heads/{branch}").returncode != 0:
        raise SubjectError(f"имя ветки негодное: {branch}")
    if remote.startswith("-") or _git(pack, "remote", "get-url", remote).returncode != 0:
        raise SubjectError(f"у пакета нет удалённого {remote}")
    # Пуш идёт из сборки, а адрес берётся у пакета: перенаправления опасны в обоих.
    repos = [pack] + ([work] if os.path.isdir(os.path.join(work, ".git")) else [])
    for repo in repos:
        push_subject._refuse_many_addresses(repo, remote)
        push_subject._refuse_redirects(repo, remote)
    address = _out(pack, "remote", "get-url", "--push", remote)
    if not address or address.startswith("-") or re.search(r"\s", address):
        raise SubjectError("адрес удалённого пуст или с пробелами — не кнопкой")
    ref = f"refs/heads/{branch}"
    lines = _out(pack, "ls-remote", address, ref).splitlines()
    tips = [line.split("\t") for line in lines]
    if len(tips) != 1 or len(tips[0]) != 2 or tips[0][1] != ref or not HEX40.fullmatch(tips[0][0]):
        raise SubjectError(f"на удалённом {ref}: строк {len(lines)}, нужна одна "
                           "(первая публикация — не кнопкой)")
    sha = _out(pack, "rev-parse", "--verify", "HEAD") if commit == "HEAD" else \
        slice_sha(pack, commit, train_journal, released_package(pack, work, tips[0][0]))
    built = _git(work, "rev-parse", "--verify", "-q", ref) if len(repos) > 1 else None
    build_tip = built.stdout.strip() if built is not None and built.returncode == 0 else NO_TIP
    return " ".join([sha, push_subject.hide_userinfo(address), ref, tips[0][0], build_tip, pack, work])


def rewrite_address(package: str, remote: str) -> str:
    """Адрес публичного удалённого у пакета, как его пишет предмет переписи (без учётки)."""
    pack = _whitespace_free(os.path.realpath(package), "пакет")
    if remote.startswith("-") or _git(pack, "remote", "get-url", remote).returncode != 0:
        raise SubjectError(f"у пакета нет удалённого {remote}")
    push_subject._refuse_many_addresses(pack, remote)
    push_subject._refuse_redirects(pack, remote)
    address = _out(pack, "remote", "get-url", "--push", remote)
    if not address or address.startswith("-") or re.search(r"\s", address):
        raise SubjectError("адрес удалённого пуст или с пробелами — не кнопкой")
    return address


def remote_refs(address: str, repo: str) -> list[str]:
    """«sha ref» веток и тегов удалённого, отсортированно; «^{}» отброшено (так же считает publish.sh)."""
    lines = _out(repo, "ls-remote", address, "refs/heads/*", "refs/tags/*").splitlines()
    pairs = [line.split("\t") for line in lines]
    if not pairs or any(len(p) != 2 or not HEX40.fullmatch(p[0]) for p in pairs):
        raise SubjectError("ссылки публичного удалённого прочитать не удалось (или их нет)")
    return sorted(f"{sha} {ref}" for sha, ref in pairs if not ref.endswith("^{}"))


def rewrite_subject(copy: str, address: str, branch: str) -> str:
    """Предмет переписи: вершина удалённого ДО входит в строку, поэтому прежнее «Да» после
    переписи (вершина и ссылки другие) не открывает повторный force-push."""
    work = _whitespace_free(os.path.realpath(copy), "копия")
    ref = f"refs/heads/{branch}"
    if _git(work, "check-ref-format", ref).returncode != 0:
        raise SubjectError(f"имя ветки негодное: {branch}")
    new = _out(work, "rev-parse", "--verify", ref)
    refs = remote_refs(address, work)
    tips = [line.split(" ")[0] for line in refs if line.endswith(f" {ref}")]
    if len(tips) != 1:
        raise SubjectError(f"на удалённом {ref}: строк {len(tips)}, нужна одна")
    digest = hashlib.sha256(("\n".join(refs) + "\n").encode()).hexdigest()[:12]
    return f"{push_subject.hide_userinfo(address)} {ref} {tips[0]}..{new} {digest}"


def parse_rewrite_subject(subject: str) -> dict:
    parts = subject.split(" ")
    span = parts[2].split("..") if len(parts) == 4 else []
    if len(span) != 2 or not all(HEX40.fullmatch(h) for h in span) or not parts[1].startswith("refs/heads/") \
            or not re.fullmatch(r"[0-9a-f]{12}", parts[3]):
        raise SubjectError(f"предмет переписи не разобран: {subject[:80]}")
    return {"address": parts[0], "ref": parts[1], "tip": span[0], "new": span[1], "digest": parts[3]}


def verify_rewrite(locked: str, copy: str, package: str, remote: str, branch: str) -> None:
    """Прямо перед force-push: удалённый и копия те же, что были на кнопке."""
    now = rewrite_subject(copy, rewrite_address(package, remote), branch)
    if now != locked:
        raise SubjectError(f"после согласия изменилось: предмет переписи ({locked[-60:]} → {now[-60:]})")


def protected_roots(install: dict, harness: dict) -> tuple[list[str], list[str]]:
    """→ (корни защиты, корни над рабочим местом). Над рабочим — корень, внутри которого лежат
    проект, журналы, домашний каталог или /tmp: он отменял бы запись в журнал и правку проекта,
    поэтому из корней убран; след об этом пишет сторож сам."""
    raw = re.split(r"[\s,]+", harness.get("PROTECTED_PATHS", ""))
    raw += [install.get("SECRETS_DIR", ""), install.get("BACKUP_DIR", ""), harness.get("BACKUP_DIR", "")]
    roots = {os.path.realpath(os.path.expanduser(p)) for p in raw if p.startswith(("/", "~"))}
    above = {r for r in roots - {"/"} if any(_inside(w, r) for w in [*working_places(install), "/tmp"])}
    return sorted(roots - {"/"} - above), sorted(above)


# Каталоги с такими именами — данные, копии или секреты, даже если корнем защиты не названы.
PROTECTED_NAMES = frozenset({"data", "backup", "backups", "secrets"})
TEMP_ROOTS = ("/tmp", "/var/tmp")
# Без кнопки из них уходит одно имя: копии и секреты и во временном каталоге — по кнопке.
DISPOSABLE_NAMES = frozenset({"data"})


def _inside(path: str, root: str) -> bool:
    return path == root or path.startswith(root.rstrip(os.sep) + os.sep)


def working_places(install: dict) -> list[str]:
    """Проект, журналы и домашний каталог этой установки: целиком их не удаляет ни одна дверь."""
    return [os.path.realpath(os.path.expanduser(p)) for p in
            (install.get("PROJECT_DIR", ""), install.get("LOG_DIR", ""), "~") if p.startswith(("/", "~"))]


def keep_places(install: dict, harness: dict) -> list[str]:
    """Чего удаление по имени задеть не вправе: корни защиты, отброшенные корни над рабочим местом и само оно."""
    roots, above = protected_roots(install, harness)
    return [*roots, *above, *working_places(install)]


# Снос томов, который можно показать владельцу: одна команда docker с именами прямо, без иных ключей.
_NAME = r"[A-Za-z0-9][A-Za-z0-9_.-]*"
VOLUME_COMMAND = re.compile(
    rf"docker (?:volume rm (?:-f )?{_NAME}(?: {_NAME})*"
    rf"|(?:container )?rm (?:-f -v|-v -f|-fv|-vf|-v|--volumes) {_NAME}(?: {_NAME})*"
    r"|compose -p (?P<project>[a-z0-9][a-z0-9_-]*) down(?: --remove-orphans)? (?:-v|--volumes)(?: --remove-orphans)?)")
VOLUME_SUBJECT = re.compile(rf"docker-volumes:(?P<host>[\w.-]+):(?P<command>{VOLUME_COMMAND.pattern})")
# Приставки стендов проб (test_environment.sh, check-typical-copy.py): их тома проба убирает без кнопки.
PROBE_PREFIXES = ("harness-sreda-proba-", "typical-toy-")


def volume_subject(command: str) -> str:
    """Предмет кнопки на снос томов: вся команда и машина, на которой она пойдёт."""
    return f"docker-volumes:{os.uname().nodename}:{command}"


def is_named_subject(subject: str) -> bool:
    """Предмет удаления, названный именем, а не путём на диске."""
    return subject.startswith(push_subject.FORCE_PREFIX) or bool(VOLUME_SUBJECT.fullmatch(subject))


def protected_names(path: str) -> set[str]:
    return {part.lower() for part in path.split("/")} & PROTECTED_NAMES


def has_protected_name(path: str) -> bool:
    return bool(protected_names(path))


def _mount_points() -> list[str] | None:
    try:
        with open("/proc/self/mountinfo", encoding="utf-8", errors="surrogateescape") as fh:
            return [re.sub(r"\\([0-7]{3})", lambda m: chr(int(m.group(1), 8)), line.split()[4]) for line in fh]
    except (OSError, IndexError):
        return None


def is_disposable(path: str, keep: list[str]) -> bool:
    """Доказано ли, что путь — временный. Сомнение — «нет»: путь остаётся под защитой имени.

    Временный — существует, назван из имён данных только DISPOSABLE_NAMES, по realpath лежит внутри
    TEMP_ROOTS, не задевает ни одного места из `keep` (keep_places), и ни в нём, ни над ним внутри
    временного корня нет точки монтирования: за ней бывают настоящие данные, а realpath её не показывает.
    """
    # Путь и написан из временного корня: /proc/self/cwd у судящего процесса и у rm — разные каталоги.
    if not any(_inside(os.path.normpath(path), t) for t in TEMP_ROOTS) or not os.path.lexists(path):
        return False
    real = os.path.realpath(path)
    if (protected_names(path) | protected_names(real)) - DISPOSABLE_NAMES:
        return False
    temp = next((t for t in map(os.path.realpath, TEMP_ROOTS) if real != t and _inside(real, t)), None)
    if temp is None or any(_inside(real, k) or _inside(k, real) for k in keep):
        return False
    mounts = _mount_points()
    return mounts is not None and not any(
        _inside(m, real) or (_inside(real, m) and m != temp and _inside(m, temp)) for m in mounts)


def is_named_data(path: str, keep: list[str]) -> bool:
    """ОДИН суд имени для сторожа и двери: путь вне корней защиты, но с именем данных, и не временный.

    Имя смотрится и в самом пути, и за ссылкой: `/tmp/x/data` со ссылкой на чужой каталог — данные.
    """
    return ((has_protected_name(path) or has_protected_name(os.path.realpath(path)))
            and not is_disposable(path, keep))


def parse_publish_subject(subject: str) -> dict:
    parts = subject.split(" ")
    if len(parts) != len(PUBLISH_FIELDS) or not HEX40.fullmatch(parts[0]) or not HEX40.fullmatch(parts[3]) \
            or not (HEX40.fullmatch(parts[4]) or parts[4] == NO_TIP):
        raise SubjectError(f"предмет публикации не разобран: {subject[:80]}")
    return {"sha": parts[0], "address": parts[1], "ref": parts[2], "remote_tip": parts[3],
            "build_tip": parts[4], "package": parts[5], "build": parts[6]}


def verify_publish(locked: str, package: str, build: str, remote: str, branch: str,
                   commit: str = "HEAD", train_journal: str = "") -> None:
    """Прямо перед пушем: предмет тот же, что открыл замок 2, а в сборке нет чужих коммитов.

    Вершина сборки к этому часу уже сдвинута своим же коммитом версии, поэтому она
    сверяется не строкой, а родством: у HEAD сборки родитель — одобренная вершина
    (или HEAD и есть она — повтор упавшей отправки), либо опубликованная вершина: publish.sh
    снимает неотправленный след оборванной отправки, и уезжает лишь свой коммит поверх вышедшего.
    """
    was, now = parse_publish_subject(locked), parse_publish_subject(
        publish_subject(package, build, remote, branch, commit, train_journal))
    for key in was.keys() - {"build_tip"}:
        if was[key] != now[key]:
            raise SubjectError(f"после согласия изменилось: {key} ({was[key][:40]} → {now[key][:40]})")
    work = was["build"]
    head = _out(work, "rev-parse", "--verify", "HEAD")
    parent = _git(work, "rev-parse", "--verify", "-q", "HEAD^")
    parent_sha = parent.stdout.strip() if parent.returncode == 0 else NO_TIP
    if was["build_tip"] not in (head, parent_sha) and parent_sha != was["remote_tip"]:
        raise SubjectError("в сборке есть коммиты, которых владелец не одобрял")


def spec_file(task_id: str, root=None) -> Path:
    """Файл спеки задачи. Карточку и путь ищет spec_approval (корни: харнес и
    PRODUCT_REPO) — импорт ленивый, ему самому этот модуль понадобится."""
    if not task_id or re.search(r"\s", task_id):
        raise SubjectError(f"id задачи негоден: {task_id!r}")
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    import spec_approval
    card = spec_approval.карточка_задачи(task_id, root)
    if card is None:
        raise SubjectError(f"нет такой задачи в карте: {task_id}")
    path = spec_approval.путь_спеки(card.get("spec") or "", root)
    if path is None:
        raise SubjectError(f"у задачи {task_id} нет файла спеки")
    return path


def _find_card(node, task_id: str) -> dict | None:
    """Карточка с этим id в разобранной карте (карта вложена списками и словарями)."""
    if isinstance(node, dict):
        if node.get("id") == task_id and "status" in node:
            return node
        node = list(node.values())
    if isinstance(node, list):
        return next((card for card in (_find_card(item, task_id) for item in node) if card), None)
    return None


def queue_dir() -> Path:
    """Каталог очереди слияния — та же формула, что у merge-queue.py; читается при вызове,
    потому что проба и установка подменяют его средой."""
    override = os.environ.get("HARNESS_MERGE_QUEUE_DIR")
    if override:
        return Path(override)
    import config
    return Path(os.environ.get("HARNESS_LOG_DIR") or config.log_dir()) / "merge-queue"


def _queued_branches() -> list[str]:
    """Ветки заявок: и ждущих (заявки/), и взятых в слияние (взяты/). Сливается ветка, а не
    дерево заявки, поэтому поле «дерево» не читается; недописанные .tmp-* и битые пропускаются."""
    branches = []
    for sub in ("заявки", "взяты"):
        for path in sorted((queue_dir() / sub).glob("*.json")):
            try:
                branch = json.loads(path.read_text(encoding="utf-8")).get("ветка")
            except (OSError, ValueError, AttributeError):
                continue
            if isinstance(branch, str) and branch and branch not in branches:
                branches.append(branch)
    return branches


def _git_blob(root: str, branch: str, path: str) -> bytes | None:
    """Байты файла в ветке или None. Бинарно: текстовый режим git-обёртки сменил бы переводы строк,
    и sha256 разошёлся бы с тем, что даст файл после слияния."""
    try:
        done = subprocess.run(["git", "-C", root, "show", f"refs/heads/{branch}:{path}"], capture_output=True,
                              stdin=subprocess.DEVNULL, timeout=push_subject.GIT_TIMEOUT_SEC,
                              env=dict(os.environ, GIT_NO_REPLACE_OBJECTS="1"))
    except subprocess.TimeoutExpired:
        raise SubjectError(f"git show {branch} не ответил за {push_subject.GIT_TIMEOUT_SEC} с") from None
    return done.stdout if done.returncode == 0 else None


def _queued_spec(task_id: str, root: str) -> list[tuple[str, bytes, float]]:
    """(ветка, байты спеки, время правки) по каждой заявке очереди, где в ветке есть карточка и спека."""
    found = []
    for branch in _queued_branches():
        card_map = _git_blob(root, branch, "dev-map.yaml")
        try:
            card = _find_card(yaml.safe_load(card_map), task_id) if card_map is not None else None
        except yaml.YAMLError:
            continue    # карта чужой заявки негодна: одна такая не должна ронять кнопки остальных
        spec = card.get("spec") if card else None
        data = _git_blob(root, branch, spec) if isinstance(spec, str) and spec else None
        if data is not None:
            stamp = _out(root, "log", "-1", "--format=%ct", f"refs/heads/{branch}", "--", spec)
            found.append((branch, data, float(stamp)))
    return found


def spec_source(task_id: str, root=None) -> tuple[bytes, float]:
    """(байты спеки, время её правки): файл в корне или, если его там нет, текст из ветки заявки очереди.

    Спека пишется в ветке и до слияния лежит только там, а владелец одобряет её ДО слияния.
    Разные тексты в нескольких заявках — отказ: какой одобряется, кнопка не знает."""
    try:
        path = spec_file(task_id, root)
    except SubjectError:
        import spec_approval
        queued = _queued_spec(task_id, str(root or spec_approval.КОРЕНЬ))
        if not queued:
            raise
        if len({data for _, data, _ in queued}) > 1:
            raise SubjectError(f"спека {task_id}: в заявках очереди разные тексты, неоднозначно — "
                               f"ветки {', '.join(branch for branch, _, _ in queued)}") from None
        return queued[0][1], queued[0][2]
    try:
        return path.read_bytes(), path.stat().st_mtime
    except OSError as err:
        raise SubjectError(f"спека {task_id} не прочитана: {type(err).__name__}") from None


def spec_subject(task_id: str, root=None) -> str:
    """"<id> <sha256 текста спеки>": правка текста меняет предмет, и нажатие её не покрывает."""
    return f"{task_id} {hashlib.sha256(spec_source(task_id, root)[0]).hexdigest()}"


def main(argv: list[str]) -> int:
    try:
        if len(argv) == 3 and argv[1] == "грязь":
            print("\n".join(tree_dirt(argv[2])))
        elif len(argv) in (7, 9) and argv[1] == "сверить-публикацию":
            verify_publish(*argv[2:])
        elif len(argv) == 7 and argv[1] == "сверить-перепись":
            verify_rewrite(*argv[2:])
        else:
            print(__doc__)
            return 2
    except SubjectError as err:
        print(str(err))
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
