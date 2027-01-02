# Часть scripts/live-map.py: сборщик: курсоры, окна и снимок.
# Исполняется в пространстве имён live-map.py (exec), а не импортом: имена частей и точки
# входа общие, и подмена функции сборщика в пробе видна каждой части.


class Collector:
    def __init__(self):
        self.journals = events.load_registry().get("journals") or {}
        table = load_table(edges_path())
        self.objects = table
        self.tasks = devmap_tasks()
        phrases = load_phrases()
        self.phrases = phrases.get("фразы") or {}
        self.stages = phrases.get("этапы") or []
        self.stage_by_type = phrases.get("этап_типа") or {}
        self.token_field = None
        self.flow = None
        self.limits = yaml_load(os.environ.get("SPEED_MODE_DATA") or CONF / "speed-modes.yaml")
        self.state_path = own_state_dir() / "live-map.state.json"
        self.load_state()

    def load_state(self):
        try:
            state = json.loads(self.state_path.read_text())
        except (OSError, ValueError):
            state = {}
        self.cursor = {k: tuple(v) for k, v in (state.get("cursor") or {}).items()}
        self.window = state.get("window") or []
        self.calls = self.known_calls()
        self.launches = {}
        self.token_state = state.get("tokens") or {}
        self.day = {**empty_day(), **(state.get("day") or {})}
        self.hour = {"объекты": {}, "связи": {}}
        self.hour.update(state.get("hour") or {})
        self.outcomes = state.get("outcomes") or {}
        self.recent = {"объекты": {}, "связи": {}}
        self.recent.update(state.get("recent") or {})
        self.shift = {"rows": [], "mode": None, "starts": {}, **(state.get("shift") or {})}
        self.statuses = state.get("statuses") or {}

    def known_calls(self):
        """Учёт вызовов — заново из журнала: сборщик живёт минуту, а запуск бывает и за окном суток."""
        entry = self.journals.get(living_helpers.JOURNAL)
        since = time.time() - self.limits["открытый_запуск_макс_мин"] * 60
        return living_helpers.read_calls(Path(events.journal_file(entry)), since) if entry else {}

    def note_living(self, now):
        """Работающие сейчас — ответ общего судьи; запуску без записи задачу называет метка поручения."""
        helpers, _ = living_helpers.living(self.calls, now.timestamp(), self.limits)
        self.launches = {}
        for helper in helpers:
            row = helper.row
            marked = launch_plan_lib.mark_task(row)
            task = marked if row["task"] in NO_TASK and marked in self.tasks else row["task"]
            self.launches[helper.call] = {"ts": row["ts"], "task": task, "data": row["data"], "агент": helper.agent or None}

    def save_state(self):
        # 0600: в состоянии сырые строки журналов, в том числе журналов 0600.
        state = {"cursor": self.cursor, "window": self.window,
                 "tokens": self.token_state, "day": self.day, "hour": self.hour, "outcomes": self.outcomes,
                 "recent": self.recent, "shift": self.shift, "statuses": self.statuses}
        write_atomic(self.state_path, json.dumps(state, ensure_ascii=False), 0o600)

    def take(self, found):
        """Новые события — в окно; запуски, окончания и продолжения помощников — в учёт вызовов."""
        for name, ev in found:
            if name == living_helpers.JOURNAL:
                living_helpers.note(self.calls, {"ts": ev.time.isoformat(), "event": ev.event, "outcome": ev.outcome,
                                                 "task": ev.task, "session": ev.session, "data": ev.data})
            self.window.append({"ts": ev.time.isoformat(), "src": ev.src, "событие": ev.event,
                                "исход": ev.outcome, "журнал": name, "task": ev.task,
                                "фраза": clip(phrase_of(self.phrases, ev.event, ev.data))})
            self.note_day(ev)
            JOURNAL_NOTES.get(name, lambda day, ev: None)(self.day, ev)
            self.count_outcome(name, ev)
            self.note_shift(name, ev)
            self.count_hour("объекты", count_key(self.objects, name, ev), ev)
            self.count_hour("связи", link_of(self.objects, name, ev.event), ev)

    def note_shift(self, name, ev):
        """Строки rotation, решающие смену, и последнее решение о режиме скорости."""
        if name == "режим-скорости" and ev.event == "mode.decision":
            data = ev.data or {}
            if is_newer((self.shift["mode"] or {}).get("ts"), ev):
                self.shift["mode"] = {"ts": ev.time.isoformat(), "режим": clip(data.get("выбранный")),
                                      "задач": data.get("выбранный_задач")}
        elif name == "rotation" and ev.session and ev.event in shift_lead(self.objects) | set(REPLACE_MARKS):
            self.shift["rows"].append({"ts": ev.time.isoformat(), "событие": ev.event, "сессия": ev.session})
            self.note_shift_start(ev)

    def note_shift_start(self, ev):
        """Начало смены — первое ts её сессии; хранится отдельно, окно суток и число строк его не режут."""
        starts = self.shift["starts"]
        first = starts.get(ev.session)
        if first is None or ev.time < parse_ts(first):
            starts[ev.session] = ev.time.isoformat()
        for old in sorted(starts, key=lambda k: parse_ts(starts[k]))[:-MAX_SHIFT_STARTS]:
            del starts[old]

    def note_moves(self, now):
        """Переходы статуса карточек с прошлого снимка — событиями task.move; состояние
        {id: статус} хранится между запусками, иначе обмен двух карточек не виден."""
        new = {key: card.get("status") for key, card in self.tasks.items()}
        names = self.objects.get("статусы_задач") or {}
        word = lambda status: (names.get(status) or {}).get("слово", status or "нет")  # noqa: E731
        found = []
        for key, was, status in status_moves(self.statuses, new):
            data = {"карточка": clip(self.tasks[key].get("title") or key), "из": word(was), "в": word(status)}
            found.append((OWN_JOURNAL, events.Event(now, OWN_JOURNAL, "scripts/live-map.py", "task.move", "ok",
                                                    task=key, data=data)))
        self.take(found)
        self.statuses = new or self.statuses

    def count_hour(self, kind, key, ev):
        """Событие — в минутную корзину объекта или связи; последнее и ошибка — рядом."""
        if key is None:
            return
        minute = ev.time.astimezone().strftime(MINUTE)
        bucket = self.hour[kind].setdefault(key, {})
        bucket[minute] = bucket.get(minute, 0) + 1
        seen = self.recent[kind].setdefault(key, {})
        if is_newer(seen.get("ts"), ev):
            seen.update({"ts": ev.time.isoformat(), "фраза": clip(phrase_of(self.phrases, ev.event, ev.data))})
        if ev.outcome == "error" and minute >= (seen.get("ошибка") or ""):
            seen["ошибка"] = minute

    def count_outcome(self, journal, ev):
        """Счёт по журналу, событию и исходу — для чисел, которые не весь объект (прогоны ворот, слито)."""
        if object_of(self.objects, journal, ev.event) is None:
            return
        minute = ev.time.astimezone().strftime(MINUTE)
        bucket = self.outcomes.setdefault(f"{journal}|{ev.event}|{ev.outcome}", {})
        bucket[minute] = bucket.get(minute, 0) + 1

    def expire_hour(self, now):
        edge = hour_edge(now)
        for kind in [*self.hour.values(), self.outcomes]:
            for key, bucket in list(kind.items()):
                kind[key] = {minute: n for minute, n in bucket.items() if minute >= edge}
        # Корзины ушедших сессий не копятся: пустая корзина сессии уходит вместе с «последним».
        for key in [k for k, b in self.hour["объекты"].items() if "#" in k and not b]:
            del self.hour["объекты"][key]
            self.recent["объекты"].pop(key, None)

    def note_day(self, ev):
        """Факты суток для Владельца, Слияния и Выпуска."""
        DAY_NOTES.get(ev.event, lambda day, ev: None)(self.day, ev)

    def backfill_day(self, now):
        """Сутки при старте без состояния: из хвостов журналов, не с нуля — иначе
        Канал и Выпуск сутки твердили бы «нет данных». Курсор встаёт на конец
        прочитанного, и следующее чтение не разбирает те же строки второй раз."""
        horizon = dt.timedelta(seconds=day_seconds())
        found = read_day_back(self.journals, self.cursor)
        self.take(sorted((p for p in found if now - p[1].time <= horizon), key=lambda p: p[1].time))
        self.day["loaded"] = True

    def tokens(self, now, sources):
        """Токены за час: журнал месяца на своём курсоре, строки часа — в состоянии.
        → (поле снимка, прочитано байт)."""
        name = now.strftime("tokens-%Y-%m")
        entry = month_entry(self.journals, name, sources)
        if not entry:
            return None, 0
        try:
            st = os.stat(events.journal_file(entry))
        except OSError:
            sources.append({"имя": name, "беда": "файла нет"})
            return None, 0
        saved = self.token_state
        with open(events.journal_file(entry), "rb") as fh:
            if same_file(saved, name, st):
                lines, cut, nbytes = read_complete(fh, saved["offset"])
                rows, end = last_hour(saved["rows"] + token_rows(name, entry, lines)), saved["offset"] + cut
            else:
                rows, end, nbytes = read_hour_back(name, entry, fh, st.st_size)
        self.token_state = {"name": name, "ino": st.st_ino, "offset": end, "rows": rows}
        if not rows:
            sources.append({"имя": name, "беда": "строк нет"})
            return None, nbytes
        last = max(parse_ts(t) for t, _ in rows).astimezone()
        total = sum(n for _, n in rows)
        return {"за_час": total, "до": last.isoformat(timespec="seconds"), "источник": name}, nbytes

    def expire(self, now):
        win = setting("LIVE_MAP_WINDOW_S", 60)
        self.window = [e for e in self.window if age_s(e["ts"], now) <= win]
        horizon = day_seconds()
        self.shift["rows"] = [r for r in self.shift["rows"] if age_s(r["ts"], now) <= horizon][-MAX_SHIFT_ROWS:]
        return win

    def build(self, period, now, sources, token_field):
        win = self.expire(now)
        self.expire_hour(now)
        self.note_living(now)
        snap = {"v": 1, "снято": now.isoformat(timespec="seconds"), "период_с": period, "окно_с": win,
                "сборка_мс": 0, "машина": machine(), "токены": token_field}
        placed = place_events(self.window, self.phrases, self.objects)
        agents = running_agents(self.launches, self.tasks, self.stages, self.stage_by_type)
        self.token_field = token_field
        expire_day(self.day, now)
        snap.update({"объекты": object_list(self.objects, self, now), "связи": link_list(self.objects, self),
                     "события": placed[-MAX_EVENTS:],
                     "исполнители": agents,
                     "источники": sources})
        return snap

    def snap(self, period, report=False):
        started, cpu = time.perf_counter(), time.process_time()
        now = dt.datetime.now().astimezone()
        cold = not self.day["loaded"]
        if not self.day["loaded"]:
            self.backfill_day(now)
        found, size, count = read_new(self.journals, self.cursor)
        self.take(found)
        self.note_moves(now)
        sources = []
        token_field, token_bytes = self.tokens(now, sources)
        snapshot = self.build(period, now, sources, token_field)
        fit_size(snapshot)
        snapshot["сборка_мс"] = int((time.perf_counter() - started) * 1000)
        write_atomic(Path(config.конфиг()["PANEL_STATE_DIR"]) / "live-map.json",
                     json.dumps(snapshot, ensure_ascii=False), 0o640)
        self.save_state()
        # Запуск без состояния читает сутки журналов и сам стоит почти весь свой предел: вкладка — со следующего снимка.
        flow_ms = None if cold else self.snap_flow(period, now)
        if report:
            # цп_мс — процессорное время снимка: стена под load 8–19 судит соседей.
            print(f"прочитано_байт={size + token_bytes} событий={len(found)} журналов={count} "
                  f"сборка_мс={snapshot['сборка_мс']} цп_мс={int((time.process_time() - cpu) * 1000)} из_них_ветки_мс={flow_ms}")

    def snap_flow(self, period, now):
        """Вкладка веток — после карты; её сбой карту не роняет, а её снимок стареет, и страница это скажет."""
        try:
            self.flow = self.flow or FlowTab(own_state_dir(), private_names(), release_on=bool(conf_value("RELEASE_TRAIN_AT")),
                                             own_deploys=bool(conf_value("STACK_BUILD_CMD")))
            return self.flow.snap(period, now, self.tasks, self.launches)
        except Exception as err:  # noqa: BLE001 — вкладка не роняет живую карту
            events.emit("scripts/live-map.py", "live-map.flow", "error", journal=OWN_JOURNAL,
                        data={"ошибка": f"{type(err).__name__}: {err}"[:300]})
            return None
