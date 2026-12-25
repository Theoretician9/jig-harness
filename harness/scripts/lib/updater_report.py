# Часть scripts/update.py: находка хозяину харнеса и отчёт установки.
# Исполняется в пространстве имён update.py (exec), а не импортом: имена частей и точки
# входа общие, и подмена update.<имя> в пробе видна каждой части.

# Код двери evolution-net.py «нет клона, ключа или роли отправителя» (NOT_READY): не тревога.
ДВЕРЬ_НЕ_ГОТОВА = 4
# Потолок записи — EVOLUTION_MAX_ENTRY_BYTES двери; здесь его умолчание и запас на строку «обрезано».
ПОТОЛОК_ЗАПИСИ_УМОЛЧАНИЕ = 16384
ЗАПАС_НА_ОБРЕЗАНО = 200


def _влезть_в_потолок(текст: str) -> str:
    """Строки с конца до потолка двери; в записи — «обрезано N строк», полный текст лежит в архиве."""
    потолок = int(конф_модуль.конфиг(конф_модуль.путь_harness_conf()).get("EVOLUTION_MAX_ENTRY_BYTES")
                  or ПОТОЛОК_ЗАПИСИ_УМОЛЧАНИЕ) - ЗАПАС_НА_ОБРЕЗАНО
    строки = текст.splitlines()
    убрано = 0
    while len("\n".join(строки).encode("utf-8")) > потолок and len(строки) > 1:
        строки.pop()
        убрано += 1
    хвост = f"\n\nобрезано {убрано} строк, полный текст — в архиве прогона" if убрано else ""
    return "\n".join(строки) + хвост + "\n"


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
        # Своё имя в путях архивов судья следов установки двери не пускает; копию называет путь записи.
        имя = конф_модуль.конфиг().get("PROJECT_NAME", "")
        файл.write_text(_влезть_в_потолок(текст.replace(имя, "<копия>") if имя else текст), encoding="utf-8")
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
    строка = copy_edit_patch.send_once(каталог, база, журналы, lambda текст: _послать_находку(
        текст, база, журналы / "патчи-копии", суть="copy-edits-patch"))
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


def _report_install(result: dict, before: str, said: list, minutes: int) -> str:
    """Отчёт хозяину после КАЖДОЙ постановки (слово владельца 09.12): блок YAML для счёта
    «встало от каждой копии» и сказанное владельцу. → слово об отказе двери или пусто."""
    layout, root_gaps = result.get("коммит укладки") or {}, result.get("root-часть")
    new_reds = sorted({**(result.get("прочие новые красные") or {}), **(result.get("причины новых красных") or {})})
    clean = layout.get("ок", True) and not root_gaps and not new_reds
    verdict = (("встало" if clean else "частично") if result.get("поставлено")
               else "откат" if result.get("откат") else "не поставлено")
    data = {"отчёт-установки": 1,
            "до": (before or "")[:7], "после": (result.get("коммит") or "")[:7],
            "время": datetime.now().astimezone().isoformat(timespec="seconds"), "минут": minutes,
            "итог": verdict, "беда": result.get("беда"), "проверки": result.get("проверки"), "новые красные": new_reds,
            "коммит укладки": {k: layout.get(k) for k in ("ок", "незакоммичено", "беда")} if layout else None,
            "root-часть": root_gaps, "root-акт хозяина": result.get("довезти"),
            "ключи настроек": result.get("ключи настроек"),
            "находка": result.get("находка") or None}
    if result.get("ключ выпуска"):
        data["ключ выпуска"] = result["ключ выпуска"]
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
    return (f"# Обновление {прежний[:7]} → {коммит[:7]}: новые красные\n\nИсход: {исход}.\n\n"
            + "\n".join(блоки))
