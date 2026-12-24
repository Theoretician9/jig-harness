#!/usr/bin/env python3
"""Обновление харнеса, Ф-д: вопрос о файлах прежних версий и снятое по истории.

Стенд и ход — scripts/lib/update_stand.py; соседние части — scripts/test_update*.py.
    python3 scripts/test_update_stale_question.py [--шард i/N] [--список]
Код: 0 — прошли, 1 — есть упавший, 2 — плохой довод.
"""
import contextlib
import io
import json
import os
import shutil
import sys
import time
from collections import Counter
from datetime import datetime
from datetime import timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "lib"))
import update_stand as st  # noqa: E402
from update_stand import (  # noqa: E402
    STAND, STAND_BACKUPS, STAND_PROJECT, fg_stand, КОРЕНЬ, журналы, обновление, поставить_без_падения,
)


# ── Ф-д: вопрос о затравке и снятое по истории (UZ1–UZ7, pretask-fd.yaml) ──
# Договор, под который пишется код (решения смены (а1)…(е), journal 18:02):
#   * `поставить(..., спросить=<функция>)`: `спросить(текст) -> int`, 0 — вопрос ушёл.
#     Зовётся только в удачной ветке, отдельной отправкой. Default — КОРЕНЬ/scripts/
#     tg_send.sh и молчит при HARNESS_TG_SEND="".
#   * Список вопроса — строка двери «по истории пакета снял бы N: …» прямого прогона
#     (один судья, решение (б)); она же печатается в журнал обновления с «[обновление] ».
#   * Носитель вопроса — <LOG_DIR>/раскладка-спрошено.jsonl, строка {"ts", "пути",
#     "вопрос"}; ts берётся ДО отправки, строка пишется только при коде 0. Тот же набор
#     путей моложе 7 суток не спрашивается, другой набор — новый вопрос.
#   * Согласие — confirmations.jsonl в папке НОСИТЕЛЯ слова: «да, убрать» с message_id
#     после вопроса. Носитель стенда (python3 стенда → раннер двери) — те же журналы.
#   * Текст после снятия (§5): «Убрал по истории пакета N файл: <пути> — он в архиве
#     копий.» по «снят» с пометкой «# по истории пакета: <путь>»; «Убрал K файл
#     прежней версии» — по прочим «снят» (решение (в)).
#   * CLI: `--затравка` печатает строку двери, не отправляет; `--затравка-спросить`
#     задаёт вопрос default-отправкой.
# Стенд: история пакета несёт blob файла в коммите A0 (база A' его удаляет), файл
# кладётся в проект после раскладки базы — «разложен старым кодом без описи». Отправка
# вопроса в каждом случае — заглушка; в конце случая судится, что в ЖИВОЙ tg_out.jsonl
# не дописано ни строки с меткой стенда.
def fd_stand() -> None:
    """Стенд Ф-д поверх стенда Ф-г: носители вопроса и согласия, помощники случаев UZ."""
    global ASKED_LOG, CONSENTS, LIVE_TG_OUT, SEED_MARK, live_out_size, live_channel_clean
    global reset_seed_logs, stamp, write_question, write_consent, asked_lines, asker, stale_text
    global with_stale_history, plant_stale, update_with_question, door_named, removed_in
    global question_troubles, seeded, channel_root, channel_calls
    fg_stand()
    ASKED_LOG = журналы / "раскладка-спрошено.jsonl"
    CONSENTS = журналы / "confirmations.jsonl"
    # Дверь — для стенда самой пробы: машина без tg_out.jsonl (коробка runner) судится так же.
    LIVE_TG_OUT = Path(os.environ.get("UPDATE_PROBE_LIVE_TG_OUT") or Path(
        обновление.конф_модуль.из_файла("/etc/harness/install.conf").get("LOG_DIR")
        or "/var/log/harness") / "tg_out.jsonl")
    SEED_MARK = "stale-uz"

    def live_out_size() -> int | None:
        # Канал ни разу не писал — файла нет: это пустой журнал, а не «судить нечем».
        try:
            return LIVE_TG_OUT.stat().st_size
        except FileNotFoundError:
            return 0
        except OSError:
            return None

    def live_channel_clean(start: int | None) -> list:
        """Дописанное в живой tg_out.jsonl за случай не несёт метки стенда."""
        if start is None:
            return [f"живой {LIVE_TG_OUT} не прочитан до случая — судить нечем"]
        try:
            with open(LIVE_TG_OUT, "rb") as out:
                out.seek(start if os.fstat(out.fileno()).st_size >= start else 0)
                tail = out.read()
        except FileNotFoundError:
            return []
        except OSError as trouble:
            return [f"живой {LIVE_TG_OUT} не прочитан после случая: {trouble}"]
        return ([f"в живой канал ушёл текст стенда («{SEED_MARK}» в {LIVE_TG_OUT})"]
                if SEED_MARK.encode() in tail else [])

    def reset_seed_logs() -> None:
        for carrier in (ASKED_LOG, CONSENTS, журналы / "раскладка-затравка.json"):
            carrier.unlink(missing_ok=True)

    def stamp(age: timedelta) -> str:
        return (datetime.now().astimezone() - age).isoformat(timespec="seconds")

    def write_question(paths: list, age: timedelta) -> None:
        with open(ASKED_LOG, "a", encoding="utf-8") as log:
            log.write(json.dumps({"ts": stamp(age), "пути": paths, "вопрос": "вопрос стенда"},
                                 ensure_ascii=False) + "\n")

    def write_consent(age: timedelta) -> None:
        """Запись диспетчера: нижний регистр, message_id, kind any (tg-dispatcher.sh)."""
        with open(CONSENTS, "a", encoding="utf-8") as log:
            log.write(json.dumps({"ts": stamp(age), "text": "да, убрать", "message_id": "9001",
                                  "kind": "any"}, ensure_ascii=False) + "\n")

    def asked_lines() -> list:
        if not ASKED_LOG.is_file():
            return []
        return [json.loads(line) for line in ASKED_LOG.read_text(encoding="utf-8").splitlines()
                if line.strip()]

    def asker(code: int = 0, hold: float = 0.0):
        """Заглушка отправки вопроса: помнит текст и миг получения, отвечает кодом случая.
        hold — задержка ответа: время, взятое ПОСЛЕ отправки, выйдет позже мига получения."""
        calls = []

        def ask(text, *_, **__):
            calls.append((str(text), datetime.now().astimezone()))
            if hold:
                time.sleep(hold)
            return code
        ask.calls = calls
        return ask

    def stale_text(tag: str) -> str:
        return f"# опись прежней версии харнеса (проба Ф-д, {tag})\n"

    def with_stale_history(rel: str, tag: str):
        """change_base: коммит A0 кладёт rel, база A' его удаляет — blob только в истории."""
        def change(src: Path) -> None:
            stale = src / rel
            stale.write_text(stale_text(tag), encoding="utf-8")
            st.commit_all(src, f"A0: {rel} прежней версии")
            stale.unlink()
        return change

    def plant_stale(rel: str, tag: str, mode: int = 0o644) -> None:
        stale = STAND_PROJECT / rel
        stale.write_text(stale_text(tag), encoding="utf-8")
        stale.chmod(mode)

    def update_with_question(ask, after: Counter | None = None) -> tuple:
        """Постановка с подменённой отправкой вопроса → (ответ, сказанное, напечатанное)."""
        said, printed = [], io.StringIO()
        with contextlib.redirect_stdout(printed):
            result = поставить_без_падения(
                разложить=st.adapter([]), перезапустить=lambda: True,
                проверить=st.gates(Counter() if after is None else after),
                сказать=said.append, спросить=ask)
        return result, " | ".join(said), printed.getvalue()

    def door_named(printed: str, rel: str) -> list:
        """Условие случая: дверь прямого прогона назвала файл. Без него «вопроса нет» зелено даром."""
        want = f"по истории пакета снял бы 1: {rel}"
        return [] if want in printed else [
            f"в журнале обновления нет «{want}» — дверь файл не назвала: {printed[-200:]!r}"]

    def removed_in(text: str, rel: str) -> bool:
        rows = [line.split("\t") for line in text.splitlines()]
        return (any(row[0] == "снят" and row[-1] == rel for row in rows)
                and any(row[0] == "готово" and row[-1] == rel for row in rows))

    def question_troubles(text: str, rel: str) -> list:
        return [f"в вопросе нет «{want}»: {text[:200]!r}"
                for want in ("На сервере 1 файл от прежних версий харнеса", rel, "«да, убрать»")
                if want not in text]

    def seeded(body):
        """Случай Ф-д: носители вопроса и согласия стенда чисты до и после, живой канал судится."""
        def run() -> list:
            start = live_out_size()
            reset_seed_logs()
            try:
                troubles = body()
            except st.StandBroken as trouble:
                troubles = [f"стенд не встал: {trouble}"]
            except Exception as trouble:  # noqa: BLE001 — сбой пробы и есть находка
                troubles = [f"сбой пробы {type(trouble).__name__}: {trouble}"]
            finally:
                reset_seed_logs()
            return troubles + live_channel_clean(start)
        return run

    @contextlib.contextmanager
    def channel_root(tag: str):
        """КОРЕНЬ update.py → зеркало стенда: scripts/ — ссылки на живые файлы, кроме
        tg_send.sh — заглушки, пишущей «ЗОВ <текст>» в метку. Отдаёт путь метки."""
        root, mark = STAND / f"корень-{tag}", STAND / f"канал-{tag}.log"
        shutil.rmtree(root, ignore_errors=True)
        mark.unlink(missing_ok=True)
        (root / "scripts").mkdir(parents=True)
        for entry in (КОРЕНЬ / "scripts").iterdir():
            if entry.name != "tg_send.sh":
                os.symlink(entry, root / "scripts" / entry.name)
        os.symlink(КОРЕНЬ / "harness", root / "harness")
        stub = root / "scripts" / "tg_send.sh"
        stub.write_text(f"#!/bin/bash\nprintf 'ЗОВ %s\\n' \"$1\" >> '{mark}'\nexit 0\n", encoding="utf-8")
        stub.chmod(0o755)
        saved = обновление.КОРЕНЬ
        обновление.КОРЕНЬ = root
        try:
            yield mark
        finally:
            обновление.КОРЕНЬ = saved

    def channel_calls(mark: Path) -> list:
        text = mark.read_text(encoding="utf-8") if mark.is_file() else ""
        return [chunk for chunk in text.split("ЗОВ ")[1:]]


def case_fd_uz1() -> None:
    print("── Ф-д: вопрос о затравке и снятое по истории (UZ1–UZ7) ──")
    fd_stand()
    # ── UZ1: удачное обновление + неизвестный наш файл → вопрос, носитель после кода 0 ──
    # Зелёным оставит: ничего из «ts взят после отправки» — заглушка держит ответ 1,2 с,
    # и такой ts выйдет позже мига получения; «вопрос из своего счёта update.py» — строка
    # двери судится отдельно. Вторая половина: без довода спросить и при HARNESS_TG_SEND=""
    # default-отправка (зеркало КОРЕНЬ, заглушка tg_send.sh) не зовётся.
    def case_uz1() -> list:
        rel = "harness/stale-uz1.md"
        st.start_case(st.b_deploy_only, change_base=with_stale_history(rel, "uz1"))
        plant_stale(rel, "uz1")
        ask = asker(0, hold=1.2)
        result, said, printed = update_with_question(ask)
        troubles = st.installed(result, said) + door_named(printed, rel)
        if len(ask.calls) != 1:
            troubles.append(f"отправка вопроса звана {len(ask.calls)} раз (ждали 1)")
        else:
            text, got = ask.calls[0]
            troubles += question_troubles(text, rel)
            if text in said:
                troubles.append("вопрос ушёл через сказать(), а не отдельной отправкой")
            lines = asked_lines()
            if len(lines) != 1 or lines[0].get("пути") != [rel]:
                troubles.append(f"в {ASKED_LOG.name} строки {lines!r} (ждали одну с путями [{rel}])")
            else:
                asked_at = datetime.fromisoformat(lines[0]["ts"])
                if asked_at.tzinfo is None:
                    troubles.append(f"ts вопроса без пояса: {lines[0]['ts']}")
                elif asked_at > got:
                    troubles.append(f"ts вопроса {lines[0]['ts']} позже получения {got.isoformat()} — "
                                    "время взято после отправки")
        if not (STAND_PROJECT / rel).is_file():
            troubles.append(f"{rel} снят без согласия")
        # Вторая половина: default-отправка при HARNESS_TG_SEND="".
        reset_seed_logs()
        rel_b = "harness/stale-uz1b.md"
        st.start_case(st.b_deploy_only, change_base=with_stale_history(rel_b, "uz1b"))
        plant_stale(rel_b, "uz1b")
        said_b, printed_b = [], io.StringIO()
        with channel_root("uz1b") as mark, contextlib.redirect_stdout(printed_b):
            try:
                result_b = обновление.поставить(
                    **{"разложить": st.adapter([]), "перезапустить": lambda: True,
                       "проверить": st.gates(Counter()), "сказать": said_b.append,
                       "сверить_корень": lambda: []})
            except Exception as trouble:  # noqa: BLE001
                result_b = {"исключение": f"{type(trouble).__name__}: {trouble}"}
        troubles += [f"HARNESS_TG_SEND=\"\": {t}" for t in
                     st.installed(result_b, " | ".join(said_b)) + door_named(printed_b.getvalue(), rel_b)]
        if channel_calls(mark):
            troubles.append(f"HARNESS_TG_SEND=\"\": default-отправка звана {len(channel_calls(mark))} раз")
        if asked_lines():
            troubles.append(f"HARNESS_TG_SEND=\"\": {ASKED_LOG.name} записан, хотя вопрос не уходил")
        return troubles
    st.run_case("UZ1 удачное обновление, неизвестный наш файл: вопрос отдельной отправкой, носитель после кода 0; "
             "HARNESS_TG_SEND=\"\" — default молчит", seeded(case_uz1))


def case_fd_uz2() -> None:
    fd_stand()
    # ── UZ2: тот же список спрошен 1 сутки назад — второго вопроса нет; другой — есть ──
    # Зелёным оставит: «вопрос не задаётся никогда» — держит UZ1 и вторая половина
    # здесь; «любой вопрос моложе 7 суток глушит» — вторая половина (другой набор путей).
    def case_uz2() -> list:
        troubles = []
        for tag, asked_other, want_calls in (("uz2", False, 0), ("uz2b", True, 1)):
            rel = f"harness/stale-{tag}.md"
            reset_seed_logs()
            st.start_case(st.b_deploy_only, change_base=with_stale_history(rel, tag))
            plant_stale(rel, tag)
            write_question([f"harness/other-{tag}.md"] if asked_other else [rel], timedelta(days=1))
            ask = asker(0)
            result, said, printed = update_with_question(ask)
            found = st.installed(result, said) + door_named(printed, rel)
            if len(ask.calls) != want_calls:
                found.append(f"отправка вопроса звана {len(ask.calls)} раз (ждали {want_calls})")
            troubles += [f"{tag}: {t}" for t in found]
        return troubles
    st.run_case("UZ2 тот же список спрошен сутки назад — второго вопроса нет; другой список — новый вопрос",
             seeded(case_uz2))


def case_fd_uz6() -> None:
    fd_stand()
    # ── UZ6 (FD-01): CLI смены — просмотр итога последнего прогона, а не раскладка ──
    # `--затравка` и `--затравка-спросить` не кладут пакет в проект и не снимают: они берут
    # строку двери из итога последней постановки (<LOG_DIR>/раскладка-затравка.json).
    # Стенд ставит владельцу ЖИВОЕ согласие (вопрос 8 суток назад, «да, убрать» через сутки
    # после него): раскладка по старой реализации сняла бы файл. Снимок судит проект, опись
    # и каталог копий целиком до/после. Отправка — default (HARNESS_TG_SEND снят на время зова):
    # КОРЕНЬ update.py смотрит в зеркало стенда с заглушкой tg_send.sh.
    # Зелёным оставит: команда шлёт мимо КОРЕНЬ/scripts/tg_send.sh — держит растяжка (U14).
    def backups_listing() -> list:
        return sorted(str(Path(d, n).relative_to(STAND_BACKUPS))
                      for d, dirs, names in os.walk(STAND_BACKUPS) for n in dirs + names)

    def seed_snapshot() -> tuple:
        manifest = STAND_PROJECT / ".layout-manifest"
        return (st.project_set()[0], manifest.read_bytes() if manifest.is_file() else None,
                backups_listing())

    def run_seed_cli(*flags) -> tuple:
        saved_send = os.environ.pop("HARNESS_TG_SEND", None)
        shown, errors = io.StringIO(), io.StringIO()
        try:
            with channel_root("uz6") as mark:
                with contextlib.redirect_stdout(shown), contextlib.redirect_stderr(errors):
                    codes = [обновление.main([flag]) for flag in flags]
                calls = channel_calls(mark)
        finally:
            os.environ["HARNESS_TG_SEND"] = "" if saved_send is None else saved_send
        return codes, shown.getvalue() + errors.getvalue(), calls

    def case_uz6() -> list:
        rel = "harness/stale-uz6.md"
        st.start_case(st.b_deploy_only, change_base=with_stale_history(rel, "uz6"))
        plant_stale(rel, "uz6")
        view_file = журналы / "раскладка-затравка.json"
        view_file.unlink(missing_ok=True)
        troubles = []
        # Прогона ещё не было: честное «затравки нет», проект не тронут.
        before = seed_snapshot()
        codes, out, calls = run_seed_cli("--затравка", "--затравка-спросить")
        if codes != [0, 0] or out.count("затравки нет: прогона ещё не было") != 2:
            troubles.append(f"без итога прогона: коды {codes}, вывод {out[-200:]!r}")
        if calls or seed_snapshot() != before or asked_lines():
            troubles.append("без итога прогона: команда отправила, записала вопрос или тронула проект")
        # Итог создаёт обычная постановка (дверь назвала файл, согласия ещё нет).
        result, said, printed = update_with_question(asker(0))
        troubles += st.installed(result, said) + door_named(printed, rel)
        if not view_file.is_file():
            troubles.append("постановка не записала итог прогона раскладка-затравка.json")
        # Живое согласие: раскладка по нему сняла бы файл — команды обязаны не раскладывать.
        ASKED_LOG.unlink(missing_ok=True)
        write_question([rel], timedelta(days=8))
        write_consent(timedelta(days=7))
        before = seed_snapshot()
        asked_before = asked_lines()
        codes, out, calls = run_seed_cli("--затравка")
        if codes != [0] or f"по истории пакета снял бы 1: {rel}" not in out:
            troubles.append(f"--затравка: коды {codes}, нет строки двери: {out[-200:]!r}")
        if calls or asked_lines() != asked_before:
            troubles.append(f"--затравка отправила ({len(calls)}) или записала носитель вопроса")
        if seed_snapshot() != before:
            troubles.append("--затравка изменила проект, опись или каталог копий")
        codes, out, calls = run_seed_cli("--затравка-спросить")
        if len(calls) != 1:
            troubles.append(f"--затравка-спросить: отправок {len(calls)} (ждали 1), коды {codes}")
        else:
            troubles += question_troubles(calls[0], rel)
        if len(asked_lines()) != len(asked_before) + 1 or asked_lines()[-1].get("пути") != [rel]:
            troubles.append(f"--затравка-спросить: в {ASKED_LOG.name} {asked_lines()!r}")
        if seed_snapshot() != before:
            troubles.append("--затравка-спросить изменила проект, опись или каталог копий")
        if not (STAND_PROJECT / rel).is_file():
            troubles.append(f"{rel} снят командой показа или вопроса")
        return troubles
    st.run_case("UZ6 --затравка и --затравка-спросить читают итог прогона: проект, опись и копии не тронуты даже при живом согласии",
             seeded(case_uz6))


def case_fd_uz5() -> None:
    fd_stand()
    # ── UZ5 (решение (г)): прямой снял по согласию, ворота красные — откат вернул ──
    # Зелёным оставит: прямой прогон ничего не снял (множество = «до» даром) — исключено:
    # судятся «снят» и «готово» пути в журнале прямого и файл в его архиве.
    def case_uz5() -> list:
        rel = "harness/stale-uz5.md"
        st.start_case(st.b_deploy_only, change_base=with_stale_history(rel, "uz5"))
        plant_stale(rel, "uz5", mode=0o640)
        write_question([rel], timedelta(hours=1))
        write_consent(timedelta(minutes=30))
        before, _ = st.project_set()
        if rel not in before:
            raise st.StandBroken(f"{rel} не во множестве проекта стенда")
        ask = asker(0)
        result, said, _printed = update_with_question(ask, after=st.RED_AFTER)
        troubles = st.rolled_back(result) + st.same_set(before)
        archive = result.get("архив раскладки")
        if not removed_in(st.journal_text(archive) or "", rel):
            troubles.append(f"в журнале прямого нет «снят»/«готово» {rel} — снятие по согласию не "
                            "воспроизведено, откат судить нечем")
        elif not (Path(str(archive)) / "files" / rel).is_file():
            troubles.append(f"в архиве прямого нет files/{rel}")
        if ask.calls:
            troubles.append("вопрос задан при откатанном обновлении")
        return troubles
    st.run_case("UZ5 (г) снят по согласию, ворота красные: откат вернул файл, blob и режим, множество = «до»",
             seeded(case_uz5))


def case_fd_uz3() -> None:
    fd_stand()
    # ── UZ3: тот же список спрошен 8 суток назад — спрошен снова ──
    # Зелёным оставит: окно не 7 суток, а «больше 8» — не ловит; ловит «повтора нет никогда».
    def case_uz3() -> list:
        rel = "harness/stale-uz3.md"
        st.start_case(st.b_deploy_only, change_base=with_stale_history(rel, "uz3"))
        plant_stale(rel, "uz3")
        write_question([rel], timedelta(days=8))
        ask = asker(0)
        result, said, printed = update_with_question(ask)
        troubles = st.installed(result, said) + door_named(printed, rel)
        if len(ask.calls) != 1:
            troubles.append(f"отправка вопроса звана {len(ask.calls)} раз (ждали 1: прежний старше 7 суток)")
        else:
            troubles += question_troubles(ask.calls[0][0], rel)
        lines = asked_lines()
        if len(lines) != 2 or lines[-1].get("пути") != [rel]:
            troubles.append(f"в {ASKED_LOG.name} {len(lines)} строк, последняя {lines[-1:]!r} "
                            f"(ждали 2, последняя с путями [{rel}])")
        return troubles
    st.run_case("UZ3 тот же список спрошен 8 суток назад — спрошен снова, носитель дописан", seeded(case_uz3))


def case_fd_uz7() -> None:
    fd_stand()
    # ── UZ7 (решение (в)): снято по истории 1 и по описи 1 — тексты владельцу раздельно ──
    # Зелёным оставит: «Убрал по истории» по всем «снят» — исключено: снятых два, ждём 1.
    def case_uz7() -> list:
        rel, stale_row = "harness/stale-uz7.md", "scripts/uz7-stale.sh"
        st.start_case(st.b_deploy_only, change_base=with_stale_history(rel, "uz7"))
        plant_stale(rel, "uz7")
        manifest = STAND_PROJECT / ".layout-manifest"
        if not manifest.is_file():
            raise st.StandBroken("раскладка базы не завела .layout-manifest")
        stale = STAND_PROJECT / stale_row
        stale.write_text("# устаревший файл прежней версии (UZ7)\n", encoding="utf-8")
        parsed = st.layout_manifest.parse_bytes(manifest.read_bytes())
        parsed.body[stale_row] = (st.git_blob(stale.read_bytes()), "scripts")
        manifest.write_text(st.layout_manifest.render(parsed), encoding="utf-8")
        write_question([rel], timedelta(hours=1))
        write_consent(timedelta(minutes=30))
        result, said, _printed = update_with_question(asker(0))
        troubles = st.installed(result, said)
        forward_text = st.journal_text(result.get("архив раскладки")) or ""
        for path in (rel, stale_row):
            if not removed_in(forward_text, path):
                troubles.append(f"в журнале прямого нет «снят»/«готово» {path} — условие случая не создано")
        for want in (f"Убрал по истории пакета 1 файл: {rel} — он в архиве копий.",
                     "Убрал 1 файл прежней версии"):
            if want not in said:
                troubles.append(f"нет «{want}»: {said[:300]!r}")
        if "Убрал по истории пакета 2" in said:
            troubles.append("снятое по описи сосчитано как снятое по истории")
        if str(STAND_BACKUPS) in said:
            troubles.append("путь архива в сказанном владельцу (§5)")
        return troubles
    st.run_case("UZ7 (в) снято по истории 1 и по описи 1: «Убрал по истории пакета 1 файл», «Убрал 1 файл прежней версии»",
             seeded(case_uz7))


def case_fd_uz4() -> None:
    fd_stand()
    # ── UZ4: отправка ответила кодом 1 — носитель не пишется, обновление поставлено ──
    # Зелёным оставит: «вопрос не задаётся вовсе» — исключено: заглушка обязана быть звана.
    def case_uz4() -> list:
        rel = "harness/stale-uz4.md"
        st.start_case(st.b_deploy_only, change_base=with_stale_history(rel, "uz4"))
        plant_stale(rel, "uz4")
        ask = asker(1)
        result, said, printed = update_with_question(ask)
        troubles = st.installed(result, said) + door_named(printed, rel)
        if len(ask.calls) != 1:
            troubles.append(f"отправка вопроса звана {len(ask.calls)} раз (ждали 1)")
        if asked_lines():
            troubles.append(f"{ASKED_LOG.name} записан при коде 1: {asked_lines()!r}")
        if not (STAND_PROJECT / rel).is_file():
            troubles.append(f"{rel} снят без согласия")
        return troubles
    st.run_case("UZ4 отправка вопроса кодом 1: носителя нет, обновление поставлено", seeded(case_uz4))


def case_fd_uz8() -> None:
    fd_stand()
    # ── UZ8 (FD-05, FD-08, FD-11): слова владельцу о снятом ──
    # Журнал, который не прочитался, — не «ничего не убрано»; длинный список режется числом;
    # путь с «, » в имени остаётся одним путём, а не двумя.
    def journal_of(paths: list) -> str:
        rows = ["# прогон 1 раскладка план=0 перекрыть=0"]
        for path in paths:
            rows += [f"# по истории пакета: {path}", f"снят\t{'a' * 40}\t-\t{path}",
                     f"готово\t-\t-\t{path}"]
        rows.append("итог\t-\t-\t1")
        return "\n".join(rows) + "\n"

    def case_uz8() -> list:
        troubles = []
        folder = STAND / "u8-архив"
        shutil.rmtree(folder, ignore_errors=True)
        folder.mkdir()
        (folder / "journal.tsv").write_text("# прогон не такой\n", encoding="utf-8")
        words = обновление._removed_words(folder)
        if "не прочитал" not in words:
            troubles.append(f"нечитаемый журнал: нет «не прочитал» — владелец узнает «ничего»: {words!r}")
        if обновление._removed_words(STAND / "u8-нет-архива") != "":
            troubles.append("архива раскладка не открывала, а слова о снятом есть")
        paths = [f"harness/очень-длинное-имя-файла-прежней-версии-{i:03d}.md" for i in range(120)]
        (folder / "journal.tsv").write_text(journal_of(paths), encoding="utf-8")
        words = обновление._removed_words(folder)
        if len(words) > 700 or "и ещё" not in words or f"Убрал по истории пакета {len(paths)}" not in words:
            troubles.append(f"120 снятых: {len(words)} знаков, без «и ещё» или без числа 120: {words[:160]!r}")
        comma = "harness/a, b.md"
        (folder / "journal.tsv").write_text(journal_of([comma, "harness/c.md"]), encoding="utf-8")
        words = обновление._removed_words(folder)
        if f"Убрал по истории пакета 2 файла: {comma}, harness/c.md" not in words:
            troubles.append(f"путь с «, » или число испорчены: {words!r}")
        return troubles
    st.run_case("UZ8 (FD-05/08/11) слова о снятом: нечитаемый журнал назван, список режется числом", case_uz8)


# Порядок — это деление: случай номер k идёт в шард k % N + 1; держит доли ровными по времени.
CASES = [
    case_fd_uz1,
    case_fd_uz2,
    case_fd_uz6,
    case_fd_uz5,
    case_fd_uz3,
    case_fd_uz7,
    case_fd_uz4,
    case_fd_uz8,
]


if __name__ == "__main__":
    sys.exit(st.main(sys.argv[1:], CASES))
