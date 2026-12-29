# Часть scripts/evolution-net.py: подпись и суд одного коммита: чей ключ, какие пути, режимы и размеры ему позволены.
# Исполняется в пространстве имён evolution-net.py (exec), а не импортом: имена частей и точки
# входа общие, и подмена функции или константы в пробе видна каждой части.

# ── подпись и суд одного коммита ────────────────────────────────────────────

class Change(NamedTuple):
    status: str
    old_mode: str
    new_mode: str
    old_blob: str
    new_blob: str
    path: str


class Verdict(NamedTuple):
    ok: bool
    why: str
    signer: str
    changes: list
    host: bool = False      # подписано ключом пакета; имя principal прав не даёт


def refuse(why: str, signer: str = "", changes: list | None = None, host: bool = False) -> Verdict:
    return Verdict(False, visible(f"отказ: {why}")[:TEXT_MAX], signer, changes or [], host)


def visible(text: str) -> str:
    """Текст без управляющих знаков и переводов строки: он идёт в журнал, карту и вывод."""
    return "".join(ch for ch in text if not unicodedata.category(ch).startswith("C")
                   and unicodedata.category(ch) not in ("Zl", "Zp"))


def host_signers(line: str, tmp: Path) -> Path:
    """Файл подписантов хозяина — одна строка пакета и больше ничего."""
    path = tmp / "host-signers"
    path.write_text(line + "\n", encoding="utf-8")
    return path


def copy_signers(blob: bytes | None, tmp: Path, host_principal: str) -> Path:
    """Подписанты копий из репозиторного списка: только строки нужной формы и не
    с principal хозяина — его ключ живёт только в пакете."""
    kept = [line for line in (blob or b"").decode(errors="replace").splitlines()
            if SIGNER_LINE.match(line) and line.split()[0] != host_principal]
    path = tmp / "copy-signers"
    path.write_text("".join(f"{line}\n" for line in kept), encoding="utf-8")
    return path


def signature(repo: Path, commit: str, signers: Path) -> tuple[str, str]:
    out = git_text(repo, "log", "-1", "--format=%G?%x00%GS", commit,
                   config=(f"gpg.ssh.allowedSignersFile={signers}",))
    flag, _, who = out.partition("\0")
    return flag, who


def raw_changes(repo: Path, parent: str, commit: str) -> list[Change]:
    """diff-tree по `\\0`: без -z git кавычит кириллицу, без --no-renames переименование
    чужого файла в свой путь выглядит как R100 и прячет удаление."""
    parts = git(repo, "diff-tree", "-r", "-z", "--no-renames", "--raw", parent, commit).split(b"\0")
    result = []
    for meta, path in zip(parts[0::2], parts[1::2]):
        old_mode, new_mode, old_blob, new_blob, status = meta.lstrip(b":").decode().split()
        result.append(Change(status[0], old_mode, new_mode, old_blob, new_blob, path.decode(errors="replace")))
    return result


def path_refusal(path: str, allow_gitkeep: bool) -> str | None:
    """Компонент `.git*` — отказ: `.gitattributes` с фильтром исполнил бы чужой код
    при checkout. `.gitkeep` — только хозяину, как пустой держатель каталога."""
    for part in path.split("/"):
        if part.startswith(".git") and not (allow_gitkeep and part == ".gitkeep"):
            return f"компонент {visible(part)} в пути"
    return None


def mode_refusal(mode: str) -> str | None:
    return None if mode == "100644" else f"режим {mode}"


def blob_size(repo: Path, blob: str) -> int:
    return int(git_text(repo, "cat-file", "-s", blob))


def blob_bytes(repo: Path, blob: str) -> bytes:
    return git(repo, "cat-file", "blob", blob)


def split_entry(data: bytes) -> tuple[list, bytes] | None:
    """Фронтматтер (строки между первыми двумя `---`) и тело записи."""
    lines = data.split(b"\n")
    if not lines or lines[0] != b"---" or b"---" not in lines[1:]:
        return None
    end = lines.index(b"---", 1)
    return lines[1:end], b"\n".join(lines[end + 1:])


def only_answer_changed(old: bytes, new: bytes) -> bool:
    """Получатель письма вправе менять только `статус` и `ответ`; тело — побайтно."""
    before, after = split_entry(old), split_entry(new)
    if not before or not after or before[1] != after[1]:
        return False
    keep = lambda lines: [x for x in lines if not x.startswith(MAIL_ANSWER_KEYS)]  # noqa: E731
    return keep(before[0]) == keep(after[0])


def is_patch_path(path: str, owner: str) -> bool:
    """Путь под каталогом патча в ящике `owner`: глубже письма (4+ компонента)."""
    parts = path.split("/")
    return len(parts) > 3 and parts[0] == "почта" and parts[1] == owner and bool(PATCH_DIR_FORM.fullmatch(parts[2]))


def blob_limit(cfg: Settings, path: str) -> int:
    """Потолок блоба: у патча свой (код больше записи), у остального — потолок записи."""
    return cfg.max_patch if is_patch_path(path, cfg.project_name) else cfg.max_entry


def sent_form(signer: str, ext: str = "") -> re.Pattern:
    """Имя отправленного: `<ГГГГ-ММ-ДД>-<подписант>-<суть><ext>`; <от> — подписант, не слово файла."""
    return re.compile(rf"^\d{{4}}-\d{{2}}-\d{{2}}-{re.escape(signer)}-{GIST}{re.escape(ext)}$", re.ASCII)


def patch_refusal(change: Change, signer: str, accepted: dict) -> str | None:
    """Дверь патча: только новый путь, каталог несёт подписанта, компоненты внутри
    без точки в начале, глубина внутри каталога не больше PATCH_DEPTH. Режим и
    размер судит общая форма; ничего не исполняется, checkout читатель не делает."""
    parts = change.path.split("/")
    where = f"путь {visible(change.path)}"
    sent = sent_form(signer)
    rest = parts[3:]
    ok = (change.status == "A" and change.path not in accepted and sent.fullmatch(parts[2])
          and len(rest) <= PATCH_DEPTH and all(PATCH_PART.fullmatch(part) for part in rest))
    return None if ok else where


def copy_path_refusal(repo: Path, change: Change, signer: str, limit: int, accepted: dict,
                      owner: str) -> str | None:
    """Правила путей копии X: своя находка и своя страница сервера — A/M/D;
    письмо в чужой ящик — только A; свой ящик — только ответ на письмо.

    Почта судится против `accepted`, а не против родителя: в дереве origin/main
    может лежать отвергнутый шаг X, и следующий шаг поверх него выглядел бы
    законным (A отвергнут → M статуса «узаконивает» письмо от имени Y)."""
    if is_patch_path(change.path, owner):
        return patch_refusal(change, signer, accepted)
    parts = change.path.split("/")
    where = f"путь {visible(change.path)}"
    if len(parts) == 3 and parts[0] == "находки" and parts[1] == signer:
        return None if FILE_FORM.match(parts[2]) else f"{where}: ожидается находки/{signer}/<ГГГГ-ММ-ДД>-<суть>.md"
    if len(parts) == 2 and parts[0] == "серверы" and parts[1] == f"{signer}.md":
        return None
    if len(parts) == 3 and parts[0] == "почта" and DIR_FORM.match(parts[1]):
        if parts[1] != signer:
            fresh = change.status == "A" and change.path not in accepted
            if fresh and sent_form(signer, ".md").match(parts[2]):
                return None
            return where if not fresh else (
                f"{where}: ожидается почта/{parts[1]}/<ГГГГ-ММ-ДД>-{signer}-<суть>.md")
        if change.status != "M" or not MAIL_FORM.match(parts[2]) or change.old_blob != accepted.get(change.path):
            return where
        if blob_size(repo, change.old_blob) > limit:
            return where
        return None if only_answer_changed(blob_bytes(repo, change.old_blob),
                                           blob_bytes(repo, change.new_blob)) else f"{where}: правка не только статус/ответ"
    return where


def form_refusal(repo: Path, change: Change, host: bool, limit: int) -> str | None:
    """Форма НОВОГО блоба: путь, режим, размер. Удаление её не судит — иначе
    нельзя убрать из дерева путь, который форме не удовлетворяет."""
    problem = path_refusal(change.path, host)
    if not problem and len(change.path) > TEXT_MAX:
        problem = f"путь длиннее {TEXT_MAX} знаков"
    if not problem and change.status in ("A", "M"):
        problem = mode_refusal(change.new_mode)
    if not problem and change.status in ("A", "M") and blob_size(repo, change.new_blob) > limit:
        problem = "блоб больше потолка"
    return problem


def change_refusal(repo: Path, change: Change, verdict: Verdict, cfg: Settings, accepted: dict) -> str | None:
    """Правило одного изменения. Форма (`.git*`, длина пути, режим, размер) — для
    всех, и до чтения блоба; regex имён и пути — только коммитам НЕ хозяина."""
    host = verdict.host
    problem = None if change.status == "D" else form_refusal(repo, change, host, blob_limit(cfg, change.path))
    if not problem and change.status == "T":
        problem = "смена типа файла"
    if not problem and change.status not in ("A", "M", "D"):
        problem = f"статус {change.status}"
    if not problem and not host:
        problem = copy_path_refusal(repo, change, verdict.signer, cfg.max_entry, accepted, cfg.project_name)
    return problem


def signed_by(repo: Path, commit: str, accepted: dict, cfg: Settings, trust: str) -> Verdict | None:
    """Кто подписал: хозяин — только по строке пакета `trust`; иначе копия по
    принятому списку. Вердикт без изменений: ok с подписантом или отказ по `%G?`."""
    principal = trust.split()[0]
    with tempfile.TemporaryDirectory(prefix="evolution-net-") as tmp:
        flag, who = signature(repo, commit, host_signers(trust, Path(tmp)))
        if (flag, who) == ("G", principal):
            return Verdict(True, "ok", principal, [], True)
        listed = accepted.get(SIGNERS_PATH)
        blob = blob_bytes(repo, listed) if listed and blob_size(repo, listed) <= cfg.max_entry else None
        signers = copy_signers(blob, Path(tmp), principal)
        flag, who = signature(repo, commit, signers)
        if flag == "U":
            # Ключ копии хозяин заносит по её первому подписанному коммиту, сверив
            # отпечаток с deploy key; голое «U» не говорит, какой ключ заносить.
            key = git_text(repo, "log", "-1", "--format=%GF", commit,
                           config=(f"gpg.ssh.allowedSignersFile={signers}",))
            return refuse(f"U ключ {key} нет в {SIGNERS_PATH}")
    return Verdict(True, "ok", who, []) if flag == "G" else refuse(flag)


def judge(repo: Path, parent: str, commit: str, accepted: dict, cfg: Settings, trust: str) -> Verdict:
    """Суд ОДНОГО коммита против его первого родителя: ok, причина, кто подписал,
    изменения, признак хозяина. `trust` — строка корня доверия из пакета, читается
    зовущим один раз. Подпись — строго `%G? == "G"`, список «плохих» статусов не ведётся."""
    parents = git_text(repo, "rev-list", "--parents", "-n1", commit).split()[1:]
    if parents != [parent]:
        return refuse("merge")
    signer = signed_by(repo, commit, accepted, cfg, trust)
    if not signer.ok:
        return signer
    if "?" in {line[:1] for line in git_text(repo, "rev-list", "--objects", "--missing=print",
                                              f"{parent}..{commit}").splitlines()}:
        return refuse("блоб больше потолка", signer.signer, host=signer.host)
    changes = raw_changes(repo, parent, commit)
    if len(changes) > cfg.max_files:
        return refuse(f"файлов {len(changes)} больше потолка {cfg.max_files}", signer.signer, changes, signer.host)
    for change in changes:
        problem = change_refusal(repo, change, signer, cfg, accepted)
        if problem:
            return refuse(problem, signer.signer, changes, signer.host)
    return signer._replace(changes=changes)


def apply(accepted: dict, changes: list) -> dict:
    """Новое `accepted` после принятого коммита: путь → блоб; удаление — pop."""
    result = dict(accepted)
    for change in changes:
        if change.status == "D":
            result.pop(change.path, None)
        else:
            result[change.path] = change.new_blob
    return result
