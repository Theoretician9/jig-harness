# Часть scripts/update.py: ворота «до» и «после», основа по ночному прогону, флейки.
# Исполняется в пространстве имён update.py (exec), а не импортом: имена частей и точки
# входа общие, и подмена update.<имя> в пробе видна каждой части.

# Обычные ворота (без --всё) на свежей 4-ядерной машине шли 44–58 мин: предел —
# данные установки, а не число в коде.
ПРЕДЕЛ_ВОРОТ_УМОЛЧАНИЕ = 5400
# Ключ — пол, а не потолок: у копии сети 15.11.2026 полный прогон шёл 1,5–2,5 ч, и
# 5400 с образца обрывали ворота после обновления — откат. Ворота новой версии бывают
# длиннее прежних: запас к стене прошлого законченного полного прогона этой установки.
ЗАПАС_ПРЕДЕЛА = 1.5


def предел_ворот() -> int:
    значение = конф_модуль.конфиг(конф_модуль.путь_harness_conf()).get("UPDATE_GATES_TIMEOUT_SEC", "")
    ключ = int(значение) if str(значение).isdigit() else ПРЕДЕЛ_ВОРОТ_УМОЛЧАНИЕ
    прошлый = _последний_полный_прогон()
    стена = 0 if прошлый is None else (прошлый[1] - прошлый[0]).total_seconds()
    return max(ключ, math.ceil(ЗАПАС_ПРЕДЕЛА * стена))


def слова_о_пределе_ворот() -> str:
    return (f"предел {предел_ворот()} с — ключ UPDATE_GATES_TIMEOUT_SEC в harness.conf "
            f"или {ЗАПАС_ПРЕДЕЛА:g} × прошлый полный прогон ворот, что больше")


def журнал_ворот() -> Path:
    """Ход ворот постановки: «до» и «после» идут по очереди под замком постановки."""
    журнал = Path(конф_модуль.log_dir()) / "update-gates.log"
    журнал.parent.mkdir(parents=True, exist_ok=True)
    return журнал


def _ворота_в_журнал(журнал: Path, предел: int, только: frozenset = None) -> bool:
    """gates.sh своей группой, вывод в журнал по мере хода → дошли ли в срок.

    Вывод в файл, а не в память: копия сети 14.11.2026 ждала ворота
    30 мин и не видела ни строки. По пределу убивается вся группа: проверки,
    пережившие ворота, жгли бы процессор и писали бы в журнал следующего прогона."""
    свой_журнал = журнал.parent / "update-gates-timing"
    свой_журнал.mkdir(exist_ok=True)
    with open(журнал, "w", encoding="utf-8") as вывод, subprocess.Popen(
            ["bash", str(КОРЕНЬ / "scripts" / "gates.sh"),
             *(["--только", "|".join(sorted(только))] if только else [])], stdout=вывод, stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL, start_new_session=True,
            env={**os.environ, "GATES_TIMING_DIR": str(свой_журнал),
                 # Свой сторож gates.sh (GATES_RUN_TIMEOUT_SEC) иначе оборвал бы прогон раньше.
                 "GATES_RUN_TIMEOUT_SEC": str(предел)}) as proc:
        try:
            proc.wait(timeout=предел)
            return True
        except subprocess.TimeoutExpired:
            with contextlib.suppress(ProcessLookupError):
                os.killpg(proc.pid, signal.SIGKILL)
            return False


ЖУРНАЛЫ_ЭТАПОВ = {"до": "update-gates-before.log", "после": "update-gates.log",
                  "хвост": "update-gates-tail.log", "повтор": "update-gates-retry.log"}


def прогнать_ворота(только: frozenset = None, этап: str = None) -> Counter | None:
    """Самопроверка харнеса: счёт красных имён. Код возврата не судим: жёлтые
    проверки в него не входят. Оборванный пределом прогон — не прочитанный
    итог, то есть None; у хвоста — итог по прогнанному. `только` — набор имён: ворота идут им, а не полным
    прогоном. У каждого этапа постановки свой журнал хода, чтобы следующий
    прогон не затирал предыдущий; без довода этапа выборка — «до», полный — «после»."""
    этап = этап or ("до" if только else "после")
    журнал = журнал_ворот().with_name(ЖУРНАЛЫ_ЭТАПОВ[этап])
    набор = f"этап «{этап}», {len(только)} проверок; " if только else ""
    print(f"[обновление] ворота идут ({набор}{слова_о_пределе_ворот()}); ход — в {журнал}")
    секунды = журнал.parent / "update-gates-timing" / "gates-timing.jsonl"
    прежних = len(_строки_jsonl(секунды))
    os.environ["HARNESS_UPDATE_STAGE"] = этап   # после укладки файл не по выпуску — откат, в прочих воротах — жёлтая
    дошли = _ворота_в_журнал(журнал, предел_ворот(), только)
    вывод = журнал.read_text(encoding="utf-8", errors="replace")
    if этап != "хвост":
        return красные_из_вывода(вывод) if дошли else None
    красные = красные_из_вывода(вывод, только) if дошли else None
    return красные if красные is not None else _cut_tail_reds(только, вывод, _строки_jsonl(секунды)[прежних:])


# Коды проверки, которую погасили вместе с воротами: её вердикта нет.
KILLED_CODES = (137, 143)


def _cut_tail_reds(chosen: frozenset, output: str, rows: list) -> Counter | None:
    """Итог хвоста, который не уложился в предел: вердикты прогнанных — из строк журнала секунд (rows),
    он пишется по мере хода. Остаток — в .не_прогнаны; None — не прогнано ничего. Хвост не откатывает, поэтому
    частичный итог годен; набору S он не годится.

    Красная общего прогона окончательна после соло, а до него оборванный прогон не дошёл. Без соло красной
    считается только назвавшая провал в выводе; молчащую о нём могла погасить нехватка времени — она в остатке."""
    reasons = причины_красных(output.replace("  красная в общем прогоне · ", КРАСНАЯ))
    verdicts = {}
    for row in rows:
        data = row.get("data") or {}
        name, green = data.get("name"), row.get("outcome") == "ok"
        if row.get("event") != "gate.check" or name not in chosen or data.get("rc") in KILLED_CODES:
            continue
        if green or data.get("solo") or any(map(ПРОВАЛ_В_СТРОКЕ.search, reasons.get(name, ()))):
            verdicts[name] = green   # соло-перепрогон пишется вторым и решает
    if not verdicts:
        return None
    reds = Красные(name for name, green in verdicts.items() if not green)
    reds.причины = reasons
    reds.не_прогнаны = sorted(chosen - verdicts.keys())
    reds.оборван = True
    return reds


# Основа «красных до» — прошлый полный прогон ворот этой установки (ночной или
# ручной), а не свой прогон перед постановкой: владелец 14.11.2026 на копии сети —
# «пару часов была проверка, потом раскатка, а потом самопроверка». Релиз уже
# прошёл полные ворота у хозяина перед публикацией. Прогоны самой постановки
# пишут свой журнал (update-gates-timing): красные откаченной версии иначе стали
# бы основой следующей попытки, и битый релиз встал бы со второго раза.
СВЕЖЕСТЬ_ОСНОВЫ = timedelta(days=7)
# Итог ворот пишется сразу за последней проверкой прогона: так прогон
# узнаётся законченным, а не оборванным.
ЗАЗОР_ИТОГА = timedelta(minutes=5)
ПОЛНЫЕ_РЕЖИМЫ = ("обычный", "всё")


def _строки_jsonl(путь: Path) -> list:
    try:
        текст = путь.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    строки = []
    for строка in текст.splitlines():
        with contextlib.suppress(ValueError):
            строки.append(json.loads(строка))
    return [с for с in строки if isinstance(с, dict)]


def _время(запись: dict):
    """Время записи журнала с поясом; без пояса или битое — None: записи
    без пояса с поясными не сравнить."""
    try:
        когда = datetime.fromisoformat(str(запись.get("ts")))
    except ValueError:
        return None
    return когда if когда.tzinfo else None


def _начало_прогона(прогон: str):
    """Метка прогона gates.sh — «<время начала> <pid>»; без пояса или битая — None."""
    return _время({"ts": str(прогон).split(" ")[0]})


def _прогоны_проверок(записи: list) -> dict:
    """Прогон → (начало, время последней проверки, счёт красных имён). Соло-перепрогон
    красной не считается: имя уже сосчитано общим прогоном."""
    прогоны = {}
    for запись in записи:
        данные = запись.get("data") or {}
        когда = _время(запись)
        if (запись.get("event") != "gate.check" or not данные.get("run") or когда is None
                or данные.get("solo")):
            continue
        начало, последняя, красные = прогоны.get(
            данные["run"], (_начало_прогона(данные["run"]) or когда, когда, Counter()))
        if запись.get("outcome") != "ok":
            красные[данные.get("name")] += 1
        прогоны[данные["run"]] = (min(начало, когда), max(последняя, когда), красные)
    return прогоны


def _последний_полный_прогон(сейчас=None) -> tuple | None:
    """(начало, конец, красные) последнего законченного полного прогона ворот не старше
    СВЕЖЕСТЬ_ОСНОВЫ; None — такого нет."""
    журналы = Path(конф_модуль.log_dir())
    сейчас = сейчас or datetime.now().astimezone()
    итоги = [_время(и) for и in _строки_jsonl(журналы / "ворота-итог.jsonl")
             if и.get("режим", "обычный") in ПОЛНЫЕ_РЕЖИМЫ and _время(и)]
    законченные = [прогон for прогон
                   in _прогоны_проверок(_строки_jsonl(журналы / "gates-timing.jsonl")).values()
                   if сейчас - прогон[1] <= СВЕЖЕСТЬ_ОСНОВЫ
                   and any(timedelta(0) <= итог - прогон[1] <= ЗАЗОР_ИТОГА for итог in итоги)]
    return max(законченные, key=lambda прогон: прогон[1]) if законченные else None


@dataclass
class BaseChoice:
    """Основа «красных до»: reds None — основы нет, тогда reason — почему."""
    reds: Counter | None = None
    sha: str = ""
    when: datetime | None = None
    reason: str = ""
    service: bool = False


def _base_reason(итог: dict, прогоны: dict, project: Path, сейчас) -> str:
    """Почему строка итога не годится в основу; пусто — годится."""
    когда = _время(итог)
    if сейчас - когда > СВЕЖЕСТЬ_ОСНОВЫ:
        return "старше 7 суток"
    sha = str(итог.get("sha") or "")
    if not sha or _гит("merge-base", "--is-ancestor", sha, "HEAD", где=project).returncode != 0:
        return "sha вне линии HEAD"
    if _base_run(итог, прогоны, когда) is None:
        return "прогон не найден"
    return ""


def _base_run(итог: dict, прогоны: dict, когда):
    """Прогон строки итога: по id; у строки без id — по зазору времени (старый gates.sh)."""
    if итог.get("прогон"):
        return прогоны.get(итог["прогон"])
    рядом = [п for п in прогоны.values() if timedelta(0) <= когда - п[1] <= ЗАЗОР_ИТОГА]
    return max(рядом, key=lambda п: п[1]) if рядом else None


def _service_only(project: Path, sha: str) -> bool:
    """Разница от sha до рабочего дерева пуста или служебна — как gates_clean_at_end:
    судья служебности без ключа DAEMON_OWNED_PATHS пустую разницу служебной не зовёт."""
    if (_гит("rev-parse", "HEAD", где=project).stdout.strip() == sha
            and not _гит("status", "--porcelain", где=project).stdout.strip()):
        return True
    done = subprocess.run([sys.executable, str(КОРЕНЬ / "scripts" / "service-only-diff.py"), sha,
                           "--под", "память/"], cwd=str(project), capture_output=True, timeout=120)
    return done.returncode == 0


def choose_base(project: Path, сейчас=None) -> BaseChoice:
    """Основа по sha итога ворот и HEAD проекта. Свежайшая строка обычно — ворота ПОСЛЕ
    прошлой постановки: их проверок в журнале прогонов нет, поэтому отказ одной строки
    не кончает поиск; причина отказа — у свежайшей."""
    журналы = Path(конф_модуль.log_dir())
    сейчас = сейчас or datetime.now().astimezone()
    итоги = sorted((и for и in _строки_jsonl(журналы / "ворота-итог.jsonl")
                    if и.get("режим", "обычный") in ПОЛНЫЕ_РЕЖИМЫ and _время(и)),
                   key=_время, reverse=True)
    if not итоги:
        return BaseChoice(reason="нет итога")
    прогоны = _прогоны_проверок(_строки_jsonl(журналы / "gates-timing.jsonl"))
    первая = ""
    for итог in итоги:
        причина = _base_reason(итог, прогоны, project, сейчас)
        if not причина:
            sha = str(итог["sha"])
            # Ворота шли по грязному дереву: их красные — не красные sha; правку могли
            # с тех пор убрать, и пустая разница сейчас не делает основу верной.
            return BaseChoice(reds=Красные(_base_run(итог, прогоны, _время(итог))[2]), sha=sha,
                              when=_время(итог),
                              service=итог.get("чисто") is not False and _service_only(project, sha))
        первая = первая or причина
    return BaseChoice(reason=первая)


class _ВоротаЭтапов:
    """Умолчание `проверить`: этап ставит постановка, от него зависит журнал хода."""
    этап = "до"

    def __call__(self, только=None):
        return прогнать_ворота(только, self.этап)


def _этап(проверить, имя: str) -> None:
    if isinstance(проверить, _ВоротаЭтапов):
        проверить.этап = имя


def _простить_флейки(проверить, красные_после, красные_до) -> list:
    """Новые красные прогона «после» гоняются ещё раз, один раз и только они.

    Зелёная при повторе (не хуже, чем было до) — флейк: из счёта «после» она уходит, отката
    не даёт. Красная и при повторе остаётся как была. Повтор не дал итога — не прощаем ничего."""
    новые = красные_после - красные_до
    if not новые:
        return []
    _этап(проверить, "повтор")
    повтор = проверить(только=frozenset(новые))
    if повтор is None:
        return []
    флейки = sorted(имя for имя in новые if повтор[имя] <= красные_до[имя])
    for имя in флейки:
        красные_после[имя] = повтор[имя]
    красные_после += Counter()   # нулевые счёты уходят, тип и причины остаются
    if флейки:
        print(f"[обновление] флейки — красные в прогоне «после», зелёные при повторе, не новые: "
              f"{', '.join(флейки)}")
    return флейки
