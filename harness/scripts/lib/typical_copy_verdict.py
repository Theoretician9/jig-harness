# Часть scripts/check-typical-copy.py: ключ вердикта, его память и повтор красных.
# Исполняется в пространстве имён check-typical-copy.py (exec), а не импортом: имена частей и точки
# входа общие, и подмена функции замка в пробе видна каждой части.


NOT_CACHED = 3  # код --из-кэша, когда зелёного вердикта пары нет: 0, 1 и 2 — коды суда


def remember_verdict(store: Path, key: str, code: int, said: str) -> None:
    """Вердикт в кэш, если он о входе, а не о случае машины."""
    if not reproducible(code, said):
        return
    store.parent.mkdir(parents=True, exist_ok=True)
    # Секунды шагов — свойство этого прогона, а не входа: из кэша они не повторяются тревогой.
    kept = "".join(line for line in said.splitlines(keepends=True)
                   if not line.startswith((STEP_LINE, OVERRUN_LINE, PULSE_LINE)))
    store.write_text(json.dumps({"код": code, "вывод": kept, "ключ": key,
                                 "время": datetime.datetime.now().astimezone().isoformat(timespec="seconds")},
                                ensure_ascii=False), encoding="utf-8")


NEW_RED = re.compile(r"^типовая копия: новая красная «([^»]+)»", re.M)


def last_said(verdicts: Path) -> str:
    """Вывод последнего вердикта кэша; кэша нет — пусто."""
    saved = sorted(verdicts.glob("*.json"), key=lambda path: path.stat().st_mtime)
    return json.loads(saved[-1].read_text(encoding="utf-8"))["вывод"] if saved else ""


def last_reds(verdicts: Path) -> list:
    """Красные проверки прошлого отказа — строки «новая красная» последнего вердикта кэша (у зелёного
    их нет). «Свой код копии» и игрушка — не проверки ворот: их судит только полный стенд."""
    said = last_said(verdicts)
    return [name for name in dict.fromkeys(NEW_RED.findall(said))
            if name not in ("свой код копии", TOY_RED)]


RED_REASON = re.compile(r"^типовая копия: новая красная «([^»]+)»:?(.*)$", re.M)
PATH_WORD = re.compile(r"[\w./-]+\.\w+")


def build_files(new: Path) -> list:
    """Пути файлов сборки от её корня — словарь, которым узнаются файлы красной."""
    return sorted(str(path.relative_to(new)) for path in new.rglob("*")
                  if path.is_file() and ".git" not in path.relative_to(new).parts)


def known_paths(word: str, files: list) -> set:
    """Файлы сборки, которые называет слово: точно, хвостом пути стенда (…/копия/harness/x) или
    путём проекта (scripts/x — это harness/scripts/x сборки). Голое имя без «/» не узнаётся."""
    word = word.split(":")[0]
    return {f for f in files if f == word or f.endswith("/" + word) and "/" in word or word.endswith("/" + f)}


def red_classes(said: str, new: Path) -> list:
    """Красные отказа — классы для параллельной починки (ночь 14.11: релиз 0.11.1 чинился по одной
    причине за раз при стенде ~2 ч). Файлы красной — файл её проверки в gates.sh сборки, его самотест
    и пути из причины; общий файл сливает классы: параллельные правки одного файла столкнулись бы.
    Красные без узнанных файлов — один класс последним: развести их вслепую нельзя."""
    reasons = {}
    for name, reason in RED_REASON.findall(said):
        reasons.setdefault(name, []).append(reason)
    if not reasons:
        return []
    files = build_files(new)
    gates = next((path for path in (new / "harness" / "scripts" / "gates.sh", new / "scripts" / "gates.sh")
                  if path.is_file()), None)
    picker = select_checks()
    commands = {} if gates is None else {check.name: picker.check_file(check.words)
                                         for check in picker.parse_checks(gates.read_text(encoding="utf-8"))}
    classes, blind = [], []
    for name, said_lines in reasons.items():
        own = commands.get(name)
        words = ([own, *picker.selftest_names(own)] if own else []) + PATH_WORD.findall(" ".join(said_lines))
        touched = set().union(*(known_paths(word, files) for word in words))
        if not touched:
            blind.append(name)
            continue
        joined = [c for c in classes if c[1] & touched]
        classes = [c for c in classes if not c[1] & touched]
        classes.append(([n for c in joined for n in c[0]] + [name], touched.union(*(c[1] for c in joined))))
    plan = [{"красные": names, "файлы": sorted(paths)} for names, paths in classes]
    return plan + ([{"красные": blind, "файлы": []}] if blind else [])


def class_lines(classes: list) -> list:
    """План починки строками вердикта: число классов и строка на класс."""
    if not classes:
        return []
    lines = [f"типовая копия: план починки — классов {len(classes)}: каждый чинит свой исполнитель "
             f"параллельно (файлы без пересечений); повтор стенда — после всех (`--повтор-красных`)"]
    for n, item in enumerate(classes, 1):
        reds = ", ".join(f"«{name}»" for name in item["красные"])
        lines.append(f"типовая копия: класс {n}: {reds} — "
                     + (f"файлы: {', '.join(item['файлы'])}" if item["файлы"] else "файлы не узнаны"))
    return lines


def recheck_reds(new: Path, names: list) -> int:
    """Повтор поезда с красных (слово владельца 03.12 17:08): новый выпуск ставится в стенд копии с
    нуля — свой процесс копии, без нашего карантина, — и гонятся только прошлые красные. Минуты против
    часа стенда с обновлением. Ещё красная — 1; позеленели или судить не вышло — 0: судит полный стенд."""
    if not names:
        print("типовая копия: красных прошлого отказа нет — повторять нечего")
        return 0
    base = Path(tempfile.mkdtemp(prefix="proba-typical-reds-"))
    try:
        stand = Stand(base / "стенд", new / "harness" / "config" / "harness.conf")
        stand.release(new, "новый выпуск")
        stand.own_process()
        reds = new_updater(new).красные_из_вывода(stand.run_selection(names))
    except (RuntimeError, OSError, subprocess.SubprocessError, ValueError, KeyError) as trouble:
        print(f"типовая копия: повтор красных не собрался — {trouble}; судит полный стенд")
        return 0
    finally:
        shutil.rmtree(base, ignore_errors=True)
    if reds is None:
        print("типовая копия: итог повтора красных не прочитан — судит полный стенд")
        return 0
    still = [name for name in names if reds.get(name)]
    if still:
        for name in still:
            print(f"типовая копия: ещё красная «{name}»: {' | '.join(reds.причины.get(name, [])) or 'вывода нет'}")
        print(f"типовая копия: ещё красные прошлого отказа на этой сборке: {', '.join(f'«{n}»' for n in still)}")
        return 1
    print(f"типовая копия: красные прошлого отказа позеленели ({len(names)}) — дальше полный стенд")
    return 0


class Tee(io.TextIOBase):
    """Вывод судьи — и наружу по мере хода, и в кэш вердикта."""

    def __init__(self, *streams):
        self.streams = streams

    def write(self, text: str) -> int:
        for stream in self.streams:
            stream.write(text)
        return len(text)

    def flush(self) -> None:
        for stream in self.streams:
            stream.flush()


TRAIN_WRITTEN = frozenset({"VERSION", "CHANGELOG.md", "ЧТО-НОВОГО.md"})


def tree_digest(tree: Path, skip: frozenset = frozenset()) -> str:
    """Хэш содержимого дерева выпуска: пути, бит исполнения, байты (ссылка — её цель); .git и
    __pycache__ не в счёт — стенд их не копирует; skip — файлы корня, которые не судят."""
    digest = hashlib.sha256()
    for path in sorted(tree.rglob("*")):
        rel = path.relative_to(tree)
        if {".git", "__pycache__"} & set(rel.parts) or (path.is_dir() and not path.is_symlink()):
            continue
        if str(rel) in skip:
            continue
        body = os.readlink(path).encode() if path.is_symlink() else path.read_bytes()
        digest.update(f"{rel}\0{os.access(path, os.X_OK)}\0{len(body)}\0".encode())
        digest.update(body)
    return digest.hexdigest()


def verdict_key(previous: Path, new: Path, quarantine: Path, servers: Path | None, base_mode: str) -> str:
    """Ключ вердикта — всё, от чего он зависит: дерево прошлого выпуска, дерево сборки, сам судья с частями,
    карантин хозяина, узнанные версии копий (коммиты — из истории сборки), основа, образ игрушки.
    Тот же ключ — тот же стенд и те же красные: поезд 03.12 строил его 5 раз по полтора часа.
    В новом дереве не считаются файлы, которые пишет только поезд (update.py читает из них только текст сообщения ЧТО-НОВОГО.md, вердикт от них не зависит): иначе
    ключ демона постоянного прогона, у которого их нет, никогда не совпал бы с ключом поезда."""
    parts = [tree_digest(previous), tree_digest(new, TRAIN_WRITTEN),
             hashlib.sha256(b"".join(path.read_bytes() for path in (Path(__file__).resolve(), *PART_FILES))).hexdigest(),
             quarantine.read_text(encoding="utf-8") if quarantine.is_file() else "",
             json.dumps(copy_releases(new, servers), ensure_ascii=False), base_mode,
             os.environ.get("TYPICAL_COPY_TOY_IMAGE") or TOY_BASE]
    return hashlib.sha256("\0".join(parts).encode()).hexdigest()[:16]


def reproducible(code: int, said: str) -> bool:
    """Вердикт входа, а не случай машины. 0 и 1 судят выпуск. 2 — стенд не собрался или итог не
    прочитан: обрыв по пределу под нагрузкой — случай, его гонят заново; «выбрано, не прогнано»
    с каждой непрочитанной стороны — свойство входа (проверку выключает ключ стенда)."""
    if code != 2:
        return True
    unread = [line[len(UNREAD_LINE):] for line in said.splitlines() if line.startswith(UNREAD_LINE)]
    return bool(unread) and all(UNRUN_REASON in side for side in unread[0].split("; "))


def unread_reason(text: str | None) -> str:
    """Почему красные_из_вывода не прочла итог: прогона нет, строки итога нет или выбранное не прогнано."""
    if text is None:
        return "прогона ворот нет"
    if not re.search(r"^=== итог:", text, re.M):
        return "итога нет — " + text.strip()[-300:]
    return " | ".join(line.strip() for line in text.splitlines() if "выбрано, не прогнано:" in line)


def unread_message(before, after, before_text: str | None, after_text: str | None) -> str:
    """Отказ «итог не прочитан»: каждая непрочитанная сторона (до/после) и её причина."""
    sides = (("до", before, before_text), ("после", after, after_text))
    return UNREAD_LINE + "; ".join(
        f"{side}: {unread_reason(text)}" for side, reds, text in sides if reds is None)


def update_verdict(done: subprocess.CompletedProcess) -> tuple:
    """Итог update.py --поставить → (поставлено ли, причина отказа, строки «[обновление]»)."""
    said = done.stdout + done.stderr
    lines = [line for line in said.splitlines() if line.startswith(UPDATE_LINE)]
    installed = done.returncode == 0 and f"{UPDATE_LINE} поставлено:" in said
    reason = next((line.split("не поставлено: ", 1)[1] for line in lines if "не поставлено: " in line),
                  f"код {done.returncode}: " + said.strip()[-300:])
    return installed, reason, lines[-RELAYED_LINES:]
