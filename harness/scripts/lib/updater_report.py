# Часть scripts/update.py: находка хозяину харнеса и отчёт установки.
# Исполняется в пространстве имён update.py (exec), а не импортом: имена частей и точки
# входа общие, и подмена update.<имя> в пробе видна каждой части.

# Код двери evolution-net.py «нет клона, ключа или роли отправителя» (NOT_READY): не тревога.
ДВЕРЬ_НЕ_ГОТОВА = 4
# Потолок записи — EVOLUTION_MAX_ENTRY_BYTES двери; здесь его умолчание и запас на строку «обрезано».
ПОТОЛОК_ЗАПИСИ_УМОЛЧАНИЕ = 16384
ЗАПАС_НА_ОБРЕЗАНО = 200
# Потолок частей патча — EVOLUTION_MAX_PATCH_PARTS; здесь его умолчание.
ПОТОЛОК_ЧАСТЕЙ_УМОЛЧАНИЕ = 20


def _entry_limit() -> int:
    return int(конф_модуль.конфиг(конф_модуль.путь_harness_conf()).get("EVOLUTION_MAX_ENTRY_BYTES")
               or ПОТОЛОК_ЗАПИСИ_УМОЛЧАНИЕ) - ЗАПАС_НА_ОБРЕЗАНО


def _part_limit() -> int:
    value = str(конф_модуль.конфиг(конф_модуль.путь_harness_conf()).get("EVOLUTION_MAX_PATCH_PARTS") or "")
    return int(value) if value.isdigit() and int(value) > 0 else ПОТОЛОК_ЧАСТЕЙ_УМОЛЧАНИЕ


def _влезть_в_потолок(текст: str) -> str:
    """Строки с конца до потолка двери; в записи — «обрезано N строк», полный текст лежит в архиве."""
    потолок = _entry_limit()
    строки = текст.splitlines()
    убрано = 0
    while len("\n".join(строки).encode("utf-8")) > потолок and len(строки) > 1:
        строки.pop()
        убрано += 1
    хвост = f"\n\nобрезано {убрано} строк, полный текст — в архиве прогона" if убрано else ""
    return "\n".join(строки) + хвост + "\n"


def _without_traces(текст: str) -> str:
    """Текст без следов установки: чистит тот же судья, который отказал бы двери. Не смог —
    текст как есть: в сеть след не уйдёт, на том же судье откажет дверь."""
    чистка = subprocess.run([sys.executable, str(КОРЕНЬ / "scripts" / "check-public-clean.py"), "--обезличить",
                             "--пакет", str(пакет())], input=текст, capture_output=True, text=True, timeout=120)
    return чистка.stdout if чистка.returncode == 0 else текст


def _зов_двери(команда: list, *доводы: str) -> subprocess.CompletedProcess:
    return subprocess.run([*команда, *доводы], capture_output=True, text=True, timeout=120,
                          stdin=subprocess.DEVNULL)


def _послать_находку(текст: str, коммит: str, архив: Path, исход: str = "ok", суть: str = "") -> str:
    """Отчёт обновления в сеть эволюции настоящей дверью: --находка <файл> → sha → --отправить sha.

    Пусто при успехе, иначе слово об отказе. Полный текст ложится в архив прямого прогона
    до отправки: отказ двери не теряет находку. Имя записи проходит FILE_FORM двери; время
    в нём — потому что то же имя дверь принимает только дописью, а повторный прогон законен.
    Исход — ok | rollback | not-started."""
    дверь = os.environ.get("HARNESS_EVOLUTION_FINDING")
    команда = [дверь] if дверь else [sys.executable, str(КОРЕНЬ / "scripts" / "evolution-net.py")]
    сейчас = datetime.now()
    # Суть в имени: красные, укладка, правки и отчёт одного прогона ложатся в одну секунду.
    файл = архив / f"{сейчас:%Y-%m-%d}-update-{коммит[:7]}-{суть + '-' if суть else ''}{сейчас:%H%M%S}-{исход}.md"
    try:
        архив.mkdir(parents=True, exist_ok=True)   # отказ до первой записи раскладчика оставляет архив без каталога
        (архив / f"полный-текст-{файл.name}").write_text(текст, encoding="utf-8")
        # Копию называет путь записи, поэтому своё имя в тексте не нужно и вычищается вместе со следами.
        файл.write_text(_влезть_в_потолок(_without_traces(текст)), encoding="utf-8")
        готово = _зов_двери(команда, "--находка", str(файл))
        if готово.returncode == 0:
            sha = (готово.stdout.strip().splitlines() or [""])[-1]
            if not sha:
                return f"находка не отправлена: дверь не назвала sha; текст — {файл}"
            готово = _зов_двери(команда, "--отправить", sha)
    except (OSError, subprocess.SubprocessError) as беда:
        return f"находка не отправлена: {беда}"
    if готово.returncode == 0:
        return ""
    if готово.returncode == ДВЕРЬ_НЕ_ГОТОВА:
        return f"находка не отправлена: у установки нет сети или роль не шлёт отчётов; текст — {файл}"
    строки = [с.strip() for с in (готово.stderr or готово.stdout).splitlines() if с.strip()]
    return f"находка не отправлена: {строки[-1] if строки else 'вывода нет'}"


def _patch_to_builder(каталог: Path, база: str) -> None:
    """Правки копии в пакете — строителю патчем-находкой; отказ двери обновление не роняет."""
    журналы = Path(конф_модуль.log_dir())
    строка = copy_edit_patch.send_once(каталог, база, журналы, lambda текст, часть: _послать_находку(
        текст, база, журналы / "патчи-копии", суть="-".join(filter(None, ("copy-edits-patch", часть)))),
        _entry_limit(), _without_traces, _part_limit())
    if строка:
        print(строка)


def _текст_правок(прежний: str, коммит: str, пути: list, каталог: Path, с_диска: dict) -> str:
    """Находка: правки копии в коде харнеса, уступившие обновлению, — дифф к прежней версии."""
    дифф = "".join("".join(difflib.unified_diff(
        (_содержимое(прежний, п, каталог) or "").splitlines(True), (с_диска[п] or "").splitlines(True),
        f"a/{п}", f"b/{п}")) for п in пути)
    return (f"# Обновление {прежний[:7]} → {коммит[:7]}: правки копии в коде харнеса\n\n"
            f"Поставлено по обновлению; прежний вид — в архиве раскладки, папка {ПАПКА_ПРАВОК}.\n\n"
            f"```diff\n{дифф}```\n")


NOTHING_NEW = "нового нет"


def _install_verdict(result: dict, new_reds: list) -> str:
    if result.get("оборвана"):   # прошлая постановка погибла на середине, эта её вернула
        return "оборвано, возвращено" if result.get("откат удался") else "оборвано, не возвращено"
    if result.get("беда") == NOTHING_NEW:
        return NOTHING_NEW
    if result.get("поставлено"):
        # Красные хвоста без основы — не «новые», но и чистой такую постановку назвать нечем; хвост
        # без полного вердикта — тоже: по «встало» сеть кладёт отчёт в беклог как успех.
        tail = result.get("хвост") or {}
        clean = ((result.get("коммит укладки") or {}).get("ок", True) and not result.get("root-часть")
                 and not new_reds and not tail.get("красных") and not tail_unfinished(tail))
        return "встало" if clean else "частично"
    return "откат" if result.get("откат") else "не поставлено"


def _new_reds(result: dict) -> list:
    return sorted({**(result.get("прочие новые красные") or {}), **(result.get("причины новых красных") or {}),
                   **((result.get("хвост") or {}).get("новые") or {})})


def _package_show(*query: str) -> str:
    """Ответ git пакета или пусто: журнал не мешает постановке, и пакета может не быть."""
    try:
        done = _гит(*query, где=пакет())
    except (OSError, subprocess.SubprocessError):
        return ""
    return done.stdout.strip() if done.returncode == 0 else ""


def _journal_outcome(action: str, stood: str, result: dict) -> None:
    """Итог и номер выпуска — строкой update.result в журнал «обновления». «выпуск» — который ставили
    или откатывали, «стоит» — что в пакете теперь; номера нет в пакете — null."""
    if action == "откат":
        done, target = result.get("откат удался"), result.get("откачено") or ""
        verdict = _install_verdict(result, []) if result.get("оборвана") else "откачено" if done else "не откачено"
    else:
        done, target = result.get("поставлено"), _package_show("rev-parse", "--verify", "-q", "FETCH_HEAD")
        verdict = _install_verdict(result, _new_reds(result))
    # Имя файла секрета бывает ключом доступа. Маска журналов путь секретов оставляет — он нужен
    # журналу удалений, — поэтому каталог назван ей здесь.
    trouble = events._scrub_string("беда", str(result.get("беда") or ""), [конф_модуль.secrets_dir()], [])
    outcome = "ok" if done else "error" if verdict == "откат" else "skipped" if verdict == NOTHING_NEW else "refused"
    events.emit("scripts/update.py", "update.result", outcome, journal="обновления",
                data={"pid": os.getpid(), "действие": action, "итог": verdict, "sha": target or None,
                      "выпуск": (_package_show("show", f"{target}:VERSION") if target else "") or None,
                      "стоял": stood or None, "стоит": _package_show("show", "HEAD:VERSION") or None,
                      "беда": trouble or None})


def _name_killed_runs() -> None:
    """Обновлятор, убитый на ходу, своего итога не пишет: его начало без итога закрывает следующий запуск."""
    started = {}
    for row in _строки_jsonl(Path(events.log_dir()) / "обновления.jsonl"):
        data = row.get("data") or {}
        if row.get("event") == "update.start":
            started[data.get("pid")] = data
        elif row.get("event") == "update.result":
            started.pop(data.get("pid"), None)
    if not started:
        return
    with _замок_постановки() as free:   # замок занят — начавший ещё жив
        for pid, data in started.items() if free else ():
            events.emit("scripts/update.py", "update.result", "error", journal="обновления",
                        data={"pid": pid, "действие": data.get("действие"), "итог": "оборвано", "стоял": data.get("стоял"),
                              "стоит": _package_show("show", "HEAD:VERSION") or None, "беда": "обновлятор убит, итога не оставил"})


def _with_outcome(action: str, run) -> dict | None:
    """Постановка или откат, чей итог ложится в журнал на каждом исходе, и на исключении тоже.
    None — откатывать нечего: действия не было, строк нет."""
    _name_killed_runs()
    stood = _package_show("show", "HEAD:VERSION")
    if action == "постановка":
        events.emit("scripts/update.py", "update.start", "ok", journal="обновления",
                    data={"pid": os.getpid(), "действие": action, "стоял": stood or None})
    try:
        result = run()
    except BaseException as trouble:
        _journal_outcome(action, stood, {"беда": f"исключение {type(trouble).__name__}, "
                                                 f"{'; '.join(f'{Path(f.filename).name}:{f.lineno}' for f in traceback.extract_tb(trouble.__traceback__)[-1:])}"})
        raise
    if result is not None:
        _journal_outcome(action, stood, result)
    return result


def _report_install(result: dict, before: str, said: list, minutes: int) -> str:
    """Отчёт хозяину после КАЖДОЙ постановки (слово владельца 09.12): блок YAML для счёта
    «встало от каждой копии» и сказанное владельцу. → слово об отказе двери или пусто."""
    layout, root_gaps = result.get("коммит укладки") or {}, result.get("root-часть")
    new_reds = _new_reds(result)
    verdict = _install_verdict(result, new_reds)
    tail = result.get("хвост") or {}
    data = {"отчёт-установки": 1,
            "до": (before or "")[:7], "после": (result.get("коммит") or "")[:7],
            "время": datetime.now().astimezone().isoformat(timespec="seconds"), "минут": minutes,
            "итог": verdict, "беда": result.get("беда"), "проверки": result.get("проверки"), "новые красные": new_reds,
            "коммит укладки": {k: layout.get(k) for k in ("ок", "незакоммичено", "беда")} if layout else None,
            "root-часть": root_gaps, "root-акт хозяина": result.get("довезти"),
            "ключи настроек": result.get("ключи настроек"),
            **({"доустановка": result["доустановка"]} if result.get("доустановка") else {}),
            "хвост": tail.get("исход"), "хвост: не прогнано": tail.get("не прогнано", 0),
            # Число есть только без основы: были ли эти красные раньше — неизвестно.
            **({"хвост: красных": tail["красных"], "хвост: красные": tail["красные"]} if tail.get("красных") else {}),
            **({"хвост: не успели": _named(tail["не успели"])} if tail.get("не успели") else {}),
            **({"хвост: прогнать": tail["прогнать"]} if tail.get("прогнать") else {}),
            "находка": result.get("находка") or None}
    if tail.get("прогнать"):
        print(f"[обновление] непрогнанные проверки сами не пойдут, прогнать: {tail['прогнать']}")
    if result.get("ключ выпуска"):
        data["ключ выпуска"] = result["ключ выпуска"]
    if result.get("проверка до постановки"):
        data["проверка до постановки"] = result["проверка до постановки"]
    if result.get("раскладка"):
        data["раскладка"] = result["раскладка"]
    text = (f"# Отчёт установки: {data['до']} → {data['после'] or '—'}, {verdict}\n\n```yaml\n"
            + yaml.safe_dump(data, allow_unicode=True, sort_keys=False)
            + "```\n\n## Сказано владельцу\n\n" + "".join(f"- {line}\n" for line in said))
    outcome = "ok" if result.get("поставлено") else "rollback" if result.get("откат") else "not-started"
    commit = result.get("коммит") or result.get("откачено") or before or "0" * 7
    archive = Path(result.get("архив раскладки") or Path(конф_модуль.log_dir()) / "отчёты-установки")
    return _послать_находку(text, commit, archive, outcome, "report")


def _текст_находки(прежний: str, коммит: str, исход: str, красные: dict) -> str:
    """Находка: версии, исход, каждая красная и до пяти строк её причины."""
    блоки = [f"## {имя}\n" + "".join(f"- {с}\n" for с in строки[:СТРОК_ПРИЧИНЫ] or ["вывода нет"])
             for имя, строки in красные.items()]
    held = held_words()
    return (f"# Обновление {прежний[:7]} → {коммит[:7]}: новые красные\n\nИсход: {исход}.\n\n"
            + (f"{held}\n\n" if held else "") + "\n".join(блоки))
