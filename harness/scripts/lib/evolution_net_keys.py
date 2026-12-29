# Часть scripts/evolution-net.py: неизвестный ключ копии: вопрос владельцу, занесение на «Да», перечитывание отвергнутого.
# Исполняется в пространстве имён evolution-net.py (exec), а не импортом: имена частей и точки
# входа общие, и подмена функции или константы в пробе видна каждой части.

# ── неизвестный ключ копии: вопрос, занесение, перечитывание ───────────────

def ssh_string(blob: bytes, at: int) -> tuple[bytes, int]:
    size = int.from_bytes(blob[at:at + 4], "big")
    return blob[at + 4:at + 4 + size], at + 4 + size


def signing_key(repo: Path, commit: str) -> tuple[str, str] | None:
    """(отпечаток, «ssh-ed25519 <base64>») из подписи коммита: открытый ключ лежит в
    самом блобе SSHSIG. Отпечаток считается из ключа, а не берётся у git, — строка,
    которую заносит хозяин, и отпечаток в вопросе владельцу одни и те же по построению."""
    head = git(repo, "cat-file", "commit", commit).split(b"\n\n", 1)[0].decode(errors="replace")
    armored, inside_sig = [], False
    for line in head.split("\n"):
        if line.startswith("gpgsig "):
            inside_sig, line = True, line[len("gpgsig "):]
        elif not line.startswith(" "):
            inside_sig = False
        if inside_sig:
            armored.append(line.strip())
    body = "".join(x for x in armored if x and not x.startswith("-----"))
    try:
        blob = base64.b64decode(body, validate=True)
    except ValueError:
        return None
    if not blob.startswith(SSHSIG_MAGIC):
        return None
    public, _ = ssh_string(blob, len(SSHSIG_MAGIC) + 4)
    kind, _ = ssh_string(public, 0)
    if kind != b"ssh-ed25519":
        return None
    finger = "SHA256:" + base64.b64encode(hashlib.sha256(public).digest()).decode().rstrip("=")
    return finger, f"ssh-ed25519 {base64.b64encode(public).decode()}"


def claimed_copy(cfg: Settings, commit: str, accepted: dict) -> str | None:
    """Копия, от чьего имени пишет коммит: единственное имя его путей находки/<X>/ и
    серверы/<X>.md, если страница серверы/<X>.md уже принята. Иначе None — о ключе
    неизвестной хозяину копии владельца не спрашивают."""
    parent = git_text(cfg.clone, "rev-list", "--parents", "-n1", commit).split()[1:2]
    if not parent:
        return None
    names = set()
    for change in raw_changes(cfg.clone, parent[0], commit):
        parts = change.path.split("/")
        if parts[0] == "находки" and len(parts) == 3:
            names.add(parts[1])
        elif parts[0] == "серверы" and len(parts) == 2 and parts[1].endswith(".md"):
            names.add(parts[1].removesuffix(".md"))
    name = names.pop() if len(names) == 1 else ""
    return name if DIR_FORM.fullmatch(name) and f"серверы/{name}.md" in accepted else None


def signer_lines(cfg: Settings, accepted: dict) -> list:
    blob = accepted.get(SIGNERS_PATH)
    return blob_bytes(cfg.clone, blob).decode(errors="replace").splitlines() if blob else []


def rejudge(cfg: Settings, state: dict, trust: str, shas: set, signers_blob: str | None = None) -> tuple[int, int]:
    """Заново судит отвергнутые коммиты из `shas` в порядке очереди против принятого.
    `signers_blob` — список подписантов, по которому судить подпись (новый, ещё не
    отправленный); принятое при этом своё. Прошедший уходит из отвергнутых в принятое."""
    taken = refused = 0
    for record in [r for r in state["rejected"] if r["sha"] in shas]:
        sha = record["sha"]
        parent = git_text(cfg.clone, "rev-list", "--parents", "-n1", sha).split()[1]
        judged_by = dict(state["accepted"], **({SIGNERS_PATH: signers_blob} if signers_blob else {}))
        verdict = judge(cfg.clone, parent, sha, judged_by, cfg, trust)
        if verdict.ok:
            taken += 1
            state["accepted"] = apply(state["accepted"], verdict.changes)
            state["rejected"].remove(record)   # карточку заведёт queue_uncarded по принятому
            log_line(cfg, f"перечитан и принят {sha}")
        else:
            refused += 1
            record["why"] = verdict.why
    return taken, refused


def unknown_keys(cfg: Settings, state: dict) -> dict:
    """Отпечаток → sha отвергнутых по U, по порядку очереди."""
    found: dict = {}
    for record in state["rejected"]:
        if record["why"].startswith(U_REFUSAL):
            key = signing_key(cfg.clone, record["sha"])
            if key:
                found.setdefault(key[0], []).append(record["sha"])
    return found


def lost_request(record: dict, finger: str) -> bool:
    """Спрошенный ключ, о просьбе на который журнал запросов не знает: предмет потерян
    при записи (маска съела отпечаток) — «Да» на неё не откроет дверь никогда.
    Нечитаемый журнал — не потеря: просить заново вслепую нельзя."""
    try:
        return not owner_word.был_запрос(KEY_KIND, f"{record['copy']} {finger}")
    except owner_word.НетНосителя:
        return False


def ask_about_keys(cfg: Settings, state: dict) -> None:
    """Один вопрос владельцу на отпечаток. Ключ без признанной копии не спрашивается
    и не запоминается: страница копии может появиться позже."""
    asked = state.setdefault("keys", {})
    for finger, shas in unknown_keys(cfg, state).items():
        if finger in asked and not lost_request(asked[finger], finger):
            continue
        copy = claimed_copy(cfg, shas[0], state["accepted"])
        if not copy:
            continue
        subject = f"{copy} {finger}"
        why = (f"{len(shas)} коммит(ов) копии отвергнуто: ключа нет в {SIGNERS_PATH}. Сверь отпечаток "
               f"с deploy key копии; на «Да» читатель занесёт строку якорем хозяина и перечитает их.")
        code, answer = owner_word.попросить_кнопку(KEY_KIND, subject, why, журнал_просьбы=cfg.log_dir)
        if code not in (0, owner_word.КОД_ПОВТОРА):
            log_line(cfg, f"ключ {finger}: вопрос владельцу не ушёл: {answer}")
            continue
        line = f'{copy} namespaces="git" {signing_key(cfg.clone, shas[0])[1]}'
        asked[finger] = {"copy": copy, "line": line, "status": "спрошен"}
        log_line(cfg, f"ключ {finger} копии {copy}: владельцу ушёл вопрос кнопкой")


def enter_key(cfg: Settings, state: dict, trust: str, finger: str, record: dict) -> bool:
    """Строка ключа — якорем хозяина. До подписи отвергнутое этим ключом перечитывается
    по новому списку и входит в принятое: основа якоря — принятое, и без перечитывания
    якорь стёр бы из сети находки этого ключа. True — якорь отправлен."""
    old = b"\n".join(x.encode() for x in signer_lines(cfg, state["accepted"]))
    new = (old + b"\n" if old else b"") + record["line"].encode() + b"\n"
    fresh_blob = git_text(cfg.clone, "hash-object", "-w", "--stdin", input=new)
    shas = set(unknown_keys(cfg, state).get(finger, []))
    taken, _ = rejudge(cfg, state, trust, shas, fresh_blob)
    save_state(cfg, state)
    try:
        sha = sign_edits(cfg, {SIGNERS_PATH: new}, False)
        send_command(cfg, sha)
    except Refusal as refusal:
        alarm(cfg, f"ключ {finger} копии {record['copy']}: «Да» есть, якорь не ушёл: {refusal.text}")
        return False
    record.update(status="занесён", anchor=sha)
    log_line(cfg, f"ключ {finger} копии {record['copy']} занесён якорем {sha}, перечитано и принято {taken}")
    return True


def key_approved(subject: str) -> bool:
    """«Да» владельца на ключ «<копия> SHA256:…»: судья — носитель машины, не окружение."""
    return owner_word.судить_кнопкой(KEY_KIND, subject)[0]


def enter_approved_keys(cfg: Settings, state: dict, trust: str) -> bool:
    entered = False
    for finger, record in state.get("keys", {}).items():
        if record["status"] != "спрошен":
            continue
        if record["line"] in signer_lines(cfg, state["accepted"]):
            record["status"] = "занесён"
            continue
        # «Нет» и молчание одинаково ничего не заносят: нажатие на кнопку одно, повтора нет.
        if key_approved(f"{record['copy']} {finger}"):
            entered = enter_key(cfg, state, trust, finger, record) or entered
    return entered


def rejudge_listed(cfg: Settings, state: dict, trust: str) -> None:
    """Отвергнутое по U, чей ключ уже в принятом списке (занесён якорем или руками),
    перечитывается само."""
    listed = {line.split(" ", 1)[1].removeprefix('namespaces="git" ') for line in signer_lines(cfg, state["accepted"])
              if SIGNER_LINE.match(line)}
    shas = {r["sha"] for r in state["rejected"] if r["why"].startswith(U_REFUSAL)
            and (signing_key(cfg.clone, r["sha"]) or ("", ""))[1] in listed}
    if shas:
        rejudge(cfg, state, trust, shas)


def rejudge_command(cfg: Settings, shas: list) -> int:
    require_ready(cfg)
    state = load_state(cfg)
    if "accepted" not in state:
        raise Refusal(NOT_READY, "нет состояния читателя: сначала evolution-net.py --читать")
    known = {r["sha"] for r in state["rejected"]}
    stray = [sha for sha in shas if sha not in known]
    if stray:
        raise Refusal(DOOR_REFUSED, f"отказ: не среди отвергнутых: {', '.join(s[:12] for s in stray)}")
    taken, refused = rejudge(cfg, state, host_line(cfg), set(shas))
    save_state(cfg, state)
    print(f"evolution-net --перечитать: принято {taken}, отвергнуто снова {refused}")
    return OK
