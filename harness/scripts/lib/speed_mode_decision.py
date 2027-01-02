# Часть harness/demons/speed_mode.py: решение — признаки, лестница мощности, блокеры, добор.
# Исполняется в пространстве имён speed_mode.py (exec), а не импортом: имена частей и точки
# входа общие, и подмена функции судьи в пробе видна каждой части.


def facts() -> dict:
    pause = load_script("pause_script", "pause.py")
    limit = load_script("limit_mark", "limit_mark.py")
    # Блокер «ротация»: флаг живой и роль ещё не передана преемнику (этапы ждёт/идёт — минуты передачи).
    # На этапе «дорабатывает» задачи берёт преемник, старая лишь доводит помощников: блокер держал бы потолок
    # на 0 часами (замер 21.11: 41 % времени). ROTATE_SUCCESSOR=0 — как до преемника: любой живой флаг блокирует.
    # Единственное место цепочки скорости, где читается флаг: план запуска и бюджет судят по этому ответу.
    flag_kind, flag = rotation_flag.state()
    # Флаг без разобранного этапа (оборванная запись) блокирует: молчаливая смена не получает зелёный свет.
    rotation = flag_kind == "живой" and (flag.get("этап") != rotation_flag.FINISHING
                                         or not rotation_flag.successor_enabled())
    return {"пауза": pause.стоит() is not None, "лимит": limit.лимит_держится(),
            "выкат": deploy_running(), "ротация": rotation}


def file_warnings(now: float) -> int:
    lines = process_load.read_since(events.log_dir(), "заявки-на-файлы", now - 1800)
    rows = process_load.jsonl_rows(line for line in lines if "file.claim.warn" in line)
    return sum(1 for r in rows if r.get("event") == "file.claim.warn"
               and 0 <= now - (parse_ts(r.get("ts")) or 0) <= 1800)


# ───────────────────────── блокеры и решение ─────────────────────────

def sign_record(prev_sign, present: bool, now: float) -> dict:
    if prev_sign and prev_sign.get("есть") == present and parse_ts(prev_sign.get("с")) is not None:
        return prev_sign
    return {"есть": present, "с": to_iso(now)}


def track(prev_rec, prev_cand, present: bool, cfg: dict, now: float, extra: dict) -> tuple:
    """Гистерезис блокера: (действующий, кандидат, включился, выключился)."""
    sign = sign_record((prev_rec or prev_cand or {}).get("признак"), present, now)
    since = parse_ts(sign["с"])
    active, started, ended = prev_rec is not None, False, False
    if not active and present and now - since >= cfg["держится_мин"] * 60:
        active, started = True, True
    elif active and not present and now - since >= cfg["отпускает_мин"] * 60:
        active, ended = False, True
    if active:
        return {**(prev_rec or {"с": to_iso(now)}), "признак": sign, **extra}, None, started, ended
    if present:
        return None, {"с": sign["с"], "признак": sign, **extra}, started, ended
    return None, None, started, ended


def power_sign(raw: dict, cfg: dict) -> tuple[bool, str]:
    """Мощность занята: CPU, ожидание диска или кража выше порога; без интервала — не занята."""
    limits = (("busy", "занято", conf_float("CPU_BUSY_MAX_PCT", 90)),
              ("iowait", "ожидание диска", conf_float("CPU_IOWAIT_MAX_PCT", 20)),
              ("steal", "кража", cfg["кража_выше_pct"]))
    reasons = [f"{label} {num(raw[key], 1)} %, порог {num(limit, 1)} %"
               for key, label, limit in limits if raw[key] is not None and raw[key] > limit]
    return bool(reasons), ", ".join(reasons)


def power_quiet(raw: dict, cfg: dict) -> bool:
    """«Тихо» — занятость известна и ниже порога тишины, признака мощности нет."""
    return (raw["busy"] is not None and raw["busy"] < conf_float("CPU_BUSY_QUIET_PCT", 75)
            and not power_sign(raw, cfg)[0])


def accident_sign(raw: dict, cfg: dict) -> tuple[bool, str]:
    reasons = []
    if raw["load"] > cfg["нагрузка_на_ядро_выше"]:
        reasons.append(f"нагрузка {num(raw['load'])}/ядро, порог {fixed(cfg['нагрузка_на_ядро_выше'])}")
    if raw["free"] is not None and raw["free"] < conf_float("MEM_MIN_FREE_PCT", 10):
        reasons.append(f"свободной памяти {num(raw['free'], 1)} %")
    if raw["swap"] > conf_float("SWAP_MAX_PCT", 85):
        reasons.append(f"своп {num(raw['swap'], 1)} %")
    return bool(reasons), ", ".join(reasons)


def ladder(lad: dict, sign: dict, quiet: dict, cfg: dict, steps: list, tasks: int, work_count: int, now: float):
    """Лестница мощности (4.2): шаг вниз — по признаку, шаг вверх — только в «тихо» (гистерезис 4.4)."""
    last_step = parse_ts(lad["шаг_ts"]) or 0
    ceiling, raised = lad["потолок"], False
    if sign["есть"] and now - max(parse_ts(sign["с"]), last_step) >= cfg["держится_мин"] * 60:
        ceiling = step_below(steps, ceiling if ceiling is not None else max(1, work_count))
        lad = {"потолок": ceiling, "шаг_ts": to_iso(now)}
    elif (quiet["есть"] and ceiling is not None
          and now - max(parse_ts(quiet["с"]), last_step) >= cfg["отпускает_мин"] * 60):
        above = step_above(steps, ceiling)
        lad = {"потолок": None if above is None or above >= tasks else above, "шаг_ts": to_iso(now)}
        raised = True
    return lad, raised


def short_reason(name: str, rec: dict) -> str:
    return f"{name}: {rec['причина']}"


def acts(blocker_cfg: dict) -> bool:
    """Выключатель данными «действует: нет»: признак считается и пишется, потолок не режет.

    Какие блокеры режут — решение владельца, поэтому в данных, а не в коде.
    """
    return blocker_cfg.get("действует", "да") != "нет"


def decide(prev: dict | None, now: float, data: dict, snap: dict, meas: dict, fact: dict,
           mode: str) -> dict:
    prev = prev or {}
    tasks = data["режимы"][mode]["задач"]
    steps = data["ступени"]
    work = snap["in_work"]
    work_count = len(work)
    cfg = data["блокеры"]
    acting = {name for name, body in cfg.items() if acts(body)}
    # Выключенный блокер хранит гистерезис рядом: включат снова — продолжит, а не начнёт с нуля.
    before = {**(prev.get("не_действуют") or {}), **(prev.get("блокеры") or {})}
    cand_before = prev.get("кандидаты") or {}
    block, cand, ceilings = {}, {}, {}

    def immediate(name: str, ceiling: int, why: str) -> None:
        block[name] = {"с": (before.get(name) or {}).get("с") or to_iso(now),
                       "потолок": ceiling, "причина": f"{why} — потолок {ceiling}"}
        ceilings[name] = ceiling

    if fact["пауза"]:
        immediate("пауза", 0, "пауза владельца")
    if fact["лимит"]:
        immediate("лимит", 0, "лимит подписки по факту 429")
    if fact["выкат"]:
        immediate("выкат", work_count, "идёт выкат, новых задач нет")
    if fact["ротация"]:
        immediate("ротация", work_count, "ротация смены, новых задач нет")

    few = work_count + len(snap["take"])
    if few < tasks:
        why = (f"{snap['waiting_count']} {plural(snap['waiting_count'], 'спека ждёт', 'спеки ждут', 'спек ждут')}"
               f" твоей кнопки «Да», новых не начинаю" if snap["spec_limit"] else f"в карте готово только {len(snap['take'])}")
        immediate("мало_задач", few, why)

    files_cfg = cfg["файлы"]
    files_count = file_warnings(now)
    rec, cand_rec, _, _ = track(
        before.get("файлы"), cand_before.get("файлы"), files_count >= files_cfg["предупреждений_за_30_мин"],
        files_cfg, now, {"замер": {"предупреждений": files_count}})
    if rec:
        # Потолок ставится при включении и дальше не пересчитывается: иначе блокер опускал бы сам себя.
        rec["потолок"] = rec.get("потолок", step_below(steps, work_count))
        rec["причина"] = f"{files_count} заявок на файлы за 30 мин — потолок {rec['потолок']}"
        block["файлы"], ceilings["файлы"] = rec, rec["потолок"]
    elif cand_rec:
        cand["файлы"] = {**cand_rec, "причина": f"{files_count} заявок на файлы за 30 мин"}

    disk_cfg, disk = cfg["диск"], meas["raw"]["disk"]
    rec, _, _, _ = track(before.get("диск"), cand_before.get("диск"), disk > disk_cfg["занято_выше_pct"],
                         disk_cfg, now, {"замер": {"диск_pct": meas["state"]["диск_pct"]}})
    if rec:
        rec["потолок"] = work_count
        rec["причина"] = (f"диск занят на {num(disk, 1)} %, порог {num(disk_cfg['занято_выше_pct'])}, "
                          f"новых задач нет — потолок {work_count}")
        block["диск"], ceilings["диск"] = rec, work_count

    # Авария раньше лестницы: её снятие ставит шаг_ts, и подъём идёт по ступеням, не прыжком.
    acc_cfg = cfg["авария"]
    acc_on, acc_why = accident_sign(meas["raw"], acc_cfg)
    acc, acc_cand, acc_started, acc_ended = track(
        before.get("авария"), cand_before.get("авария"), acc_on, acc_cfg, now, {"замер": meas["state"]})
    # Выключенная авария не режет и через лестницу мощности.
    steers = "авария" in acting
    old_power = before.get("мощность") or {}
    lad = {"потолок": old_power.get("потолок"), "шаг_ts": old_power.get("шаг_ts")}
    raised_at = prev.get("поднят_ts")
    if acc_started and steers:
        lad = {"потолок": 1, "шаг_ts": to_iso(now)}
    if acc_ended and steers:
        lad["шаг_ts"] = to_iso(now)
        raised_at = to_iso(now)
    if acc:
        acc["потолок"] = acc_cfg["потолок"]
        acc["причина"] = f"{acc_why} — потолок {acc['потолок']}"
        block["авария"], ceilings["авария"] = acc, acc["потолок"]
    elif acc_cand:
        cand["авария"] = acc_cand
        acc_cand["причина"] = acc_why

    pow_cfg = cfg["мощность"]
    pow_on, pow_why = power_sign(meas["raw"], pow_cfg)
    sign = sign_record((old_power or cand_before.get("мощность") or {}).get("признак"), pow_on, now)
    quiet = sign_record(old_power.get("тихо"), power_quiet(meas["raw"], pow_cfg), now)
    if acc and steers:
        # Пока авария действует, лестница стоит: подъёмы за её спиной не «отрабатываются».
        lad, rose = {"потолок": 1, "шаг_ts": to_iso(now)}, False
    else:
        lad, rose = ladder(lad, sign, quiet, pow_cfg, steps, tasks, work_count, now)
    if rose:
        raised_at = to_iso(now)
    if lad["потолок"] is not None:
        block["мощность"] = {"с": old_power.get("с") or to_iso(now), "потолок": lad["потолок"],
                             "шаг_ts": lad["шаг_ts"], "признак": sign, "тихо": quiet, "замер": meas["state"],
                             "причина": f"{pow_why or 'занятость снизилась, жду отпускания'} — потолок {lad['потолок']}"}
        ceilings["мощность"] = lad["потолок"]
    elif pow_on:
        cand["мощность"] = {"с": sign["с"], "признак": sign, "замер": meas["state"], "причина": pow_why}

    muted = {name: block.pop(name) for name in list(block) if name not in acting}
    eff = max(0, min([tasks] + [ceiling for name, ceiling in ceilings.items() if name in acting]))
    binding = min(block.items(), key=lambda item: item[1]["потолок"], default=None)
    reason = short_reason(*binding) if binding and binding[1]["потолок"] < tasks else "блокеров нет"
    return {"tasks": tasks, "eff": eff, "block": block, "muted": muted, "cand": cand,
            "reason": reason, "raised_at": raised_at}


def started_limit(tasks: int, data: dict) -> int:
    """Предел начатых: выбранный режим плюс запас на то, что ждёт чужой руки или мимолётно занято."""
    return tasks + data["сторож"]["начатых_сверх_режима"]


def finish_first(started: list, limit: int) -> list:
    """Начатые задачи, которые надо доводить, а не брать новые: их не меньше предела."""
    return started if len(started) >= limit else []


def bottleneck(raw: dict, queued: int, guard: dict) -> str:
    """Почему новые задачи не ускорят работу; пусто — узкое место в смене.

    Действует и при выключенных блокерах мощности и аварии: те режут потолок режима, а здесь
    решается только, просить ли смену взять ещё. Перегруженный сервер и очередь слияния за
    красным master не разгружаются тем, что смена начнёт больше."""
    load_max = guard["нагрузка_на_ядро_не_добирать_выше"]
    if raw["load"] > load_max:
        return f"нагрузка {num(raw['load'])}/ядро, порог {num(load_max)}"
    queue_max = guard["ждут_слияния_не_добирать_от"]
    if queued >= queue_max:
        return f"узкое место — очередь слияния: ждут {queued}, порог {queue_max}"
    return ""


def fill_quota(eff: int, started_count: int, limit: int, take: list, raw: dict, data: dict,
               queued: int, helpers: int = 0) -> tuple[int, str]:
    """Сколько задач сторож может попросить взять сейчас (6.2) и почему.
    started_count — живые помощники вместе с wip карты: добор не выше остатка до предела начатых;
    queued — карточки, что ждут в очереди слияния; helpers — идущие помощники: несколько на одной
    карточке занимают несколько мест."""
    if started_count >= limit:
        return 0, f"начатых {started_count} при пределе {limit} — доведи начатые, новых не бери"
    short = eff - started_count
    short = min(short, eff - helpers)
    if short <= 0:
        return 0, "недобора нет"
    if not take:
        return 0, "готовых задач нет"
    stuck = bottleneck(raw, queued, data["сторож"])
    if stuck:
        return 0, f"не добираю — {stuck}"
    pow_cfg = data["блокеры"]["мощность"]
    busy = "занятость неизвестна" if raw["busy"] is None else f"занято {num(raw['busy'], 0)} %"
    if not acts(pow_cfg):
        return min(short, len(take)), f"{busy}, мощность не действует — добираю весь недобор"
    if power_sign(raw, pow_cfg)[0]:
        return 0, f"не добираю — кандидат мощности, {busy}"
    if power_quiet(raw, pow_cfg):
        return min(short, len(take)), f"{busy} — добираю весь недобор"
    return min(short, data["сторож"]["в_зоне_добирать_по"], len(take)), f"добираю по одной — {busy}"
