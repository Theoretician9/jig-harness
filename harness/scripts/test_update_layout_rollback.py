#!/usr/bin/env python3
"""Обновление харнеса, Ф-г: откат по журналу прямого прогона настоящим раскладчиком.

Стенд и ход — scripts/lib/update_stand.py; соседние части — scripts/test_update*.py.
    python3 scripts/test_update_layout_rollback.py [--шард i/N] [--список]
Код: 0 — прошли, 1 — есть упавший, 2 — плохой довод.
"""
import os
import shutil
import subprocess
import sys
import time
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "lib"))
import demon_parts  # noqa: E402
import update_stand as st  # noqa: E402
from update_stand import (  # noqa: E402
    OLD_DOOR_BACKUPS, STAND, STAND_BACKUPS, STAND_PROJECT, WAITED_PIDS, fg_stand, inside, set_stand_key,
    КОРЕНЬ, обновление,
)


def case_fg_u18() -> None:
    fg_stand()
    # ── U18 (ревью Ф-г, FG-01/FG-02): слова обычного отката не лгут ──
    # Зелёным оставит: «разобран» прямому дописан всегда — исключено: прямой ЗАКОНЧЕН (есть «итог»),
    # назвать его оборванным нечем. Удалённый владельцем новый файл — «по другим причинам», не «правлен».
    def case_u18() -> list:
        st.start_case(st.b_deploy_and_new)
        st.owner_edits_deploy()
        result, said = st.run_update(st.adapter([]))
        troubles = st.rolled_back(result)
        if "Прошлая раскладка оборвалась" in said:
            troubles.append(f"закончен прямой прогон, а сказано «Прошлая раскладка оборвалась»: {said[:240]!r}")
        text = st.journal_text(result.get("архив раскладки")) or ""
        if "разобран\t" in text:
            troubles.append("закончен прямой прогон, а его журналу дописан «разобран»")
        st.start_case(st.b_new_only)
        new_sh = STAND_PROJECT / "scripts" / "new.sh"
        result, said = st.run_update(st.adapter(
            [], before=lambda kw: None if st.forward(kw) else new_sh.unlink(missing_ok=True)))
        troubles += st.rolled_back(result)
        if "правлены после обновления: 1" in said:
            troubles.append(f"удалённый владельцем файл назван «правлены после обновления»: {said[:240]!r}")
        if "по другим причинам: 1" not in said:
            troubles.append(f"нет «по другим причинам: 1»: {said[:240]!r}")
        return troubles
    st.run_case("U18 (FG-01/02) закончен прямой: «оборвалась» нет; файл удалён владельцем — «по другим причинам»",
             case_u18)


def case_fg_u8() -> None:
    fg_stand()
    # ── U8 (1ж2): генератор B спит дольше предела — живых писателей нет ──
    # Зелёным оставит: таймаут лёг в дверь, а не в генератор (Р17) — исключено:
    # судится метка заглушки «начал».
    def case_u8() -> list:
        mark = STAND / "u8-генератор.метка"
        mark.unlink(missing_ok=True)
        # Предел — по своему стенду: раскладка базы в start_case замеряет, за
        # сколько раскладчик доходит до генератора под нынешней загрузкой.
        started = time.monotonic()
        st.start_case(lambda src: st.generator_stub(src, mark, None), fresh=True)
        limit = 2 * (time.monotonic() - started) + 15
        before, _ = st.project_set()
        result, _said = st.run_update(st.adapter([], timeout_for=lambda kw: limit if st.forward(kw) else 300))
        troubles = st.rolled_back(result) + st.same_set(before)
        pid = st.read_pid(mark, 0.5)
        if pid is None:
            troubles.append("метки заглушки генератора нет — таймаут лёг не в генератор, случай не судим")
        else:
            WAITED_PIDS.append(pid)
            if not st.wait_dead(pid):
                troubles.append(f"заглушка генератора {pid} жива после таймаута")
        return troubles
    st.run_case("U8 (1ж2) генератор B дольше предела: живых нет, множество = «до»", case_u8)


def case_fg_u1() -> None:
    fg_stand()
    # ── U1 (1а): перекрытый свой X возвращён, новый файл B снят в архив отката ──
    # Зелёным оставит: ничего из «откат кладёт A без возврата X» (краснеет
    # deploy.sh во множестве) и «убраны» не из журнала (число 1 в тексте).
    def case_u1() -> list:
        st.start_case(st.b_deploy_and_new)
        st.owner_edits_unrecorded_deploy()
        before, _ = st.project_set()
        calls = []
        result, said = st.run_update(st.adapter(calls))
        troubles = st.rolled_back(result) + st.same_set(before)
        first, back = st.calls_split(calls)
        archive = result.get("архив раскладки")
        if not archive or str(archive) != str(first.get("archive")):
            troubles.append(f"«архив раскладки» {archive!r} ≠ архиву прямого зова {first.get('archive')!r}")
        elif not (inside(archive, STAND_BACKUPS / "раскладка")
                  and st.ARCHIVE_NAME.fullmatch(Path(str(archive)).name)
                  and st.journal_text(archive) is not None):
            troubles.append(f"архив прямого {archive} не каталог стенд-… с journal.tsv под "
                            f"{STAND_BACKUPS / 'раскладка'}")
        copy = Path(str(back.get("archive"))) / "files" / "scripts" / "new.sh" if back else None
        if not copy or not copy.is_file() or st.git_blob(copy.read_bytes()) != st.git_blob(st.NEW_SH_TEXT.encode()):
            troubles.append(f"new.sh версии B не лёг в архив отката {back.get('archive')!r}")
        want = "Файлы новой версии убраны: 1. Свои файлы возвращены: 1."
        if want not in said:
            troubles.append(f"нет «{want}» в сказанном: {said[:240]!r}")
        return troubles
    st.run_case("U1 (1а) откат: множество = «до», свой X возвращён, new.sh в архиве отката", case_u1)


def case_fg_u6() -> None:
    fg_stand()
    # ── U6 (1е): 12 новых файлов B сняты откатом при пороге стенда ──
    # Ключ порога «1», не «25» плана: 12 из ~400 строк описи — 3 %, при 25 порог
    # не сработал бы, и «порог действует в откате» прошёл бы зелёным.
    def case_u6() -> list:
        names = [f"rollback-u6-{i:02d}.sh" for i in range(1, 13)]

        def b_twelve(src: Path) -> None:
            for name in names:
                (src / "harness" / "scripts" / name).write_text(f"# {name} версии B\n", encoding="utf-8")
        st.start_case(b_twelve)
        set_stand_key("LAYOUT_REMOVE_MAX_PERCENT", "1")
        try:
            before, _ = st.project_set()
            calls = []
            result, _said = st.run_update(st.adapter(calls))
        finally:
            set_stand_key("LAYOUT_REMOVE_MAX_PERCENT", "25")
        troubles = st.rolled_back(result) + st.same_set(before)
        back = st.calls_split(calls)[1]
        missing = [n for n in names if not back
                   or not (Path(str(back.get("archive"))) / "files" / "scripts" / n).is_file()]
        if missing:
            troubles.append(f"в архиве отката нет {len(missing)} из 12: {', '.join(missing[:3])}")
        return troubles
    st.run_case("U6 (1е) 12 новых файлов B: после отката все 12 в архиве отката, порог не действует",
             case_u6)


def case_fg_u9() -> None:
    fg_stand()
    # ── U9 (1з): оборванная прошлая раскладка названа владельцу один раз ──
    # Зелёным оставит: «разобран» без имени архива — исключено: строка журнала
    # судится целиком, с архивом этой постановки.
    def case_u9() -> list:
        st.start_case(st.b_deploy_only)
        orphan = st.plant_orphan("стенд-20200101-000000-1", "scripts/u9-orphan.sh")
        result, said = st.run_update(st.adapter([]), after=Counter())
        troubles = st.installed(result, said)
        want = "Прошлая раскладка оборвалась на середине: 1 файл без итога."
        if want not in said:
            troubles.append(f"нет «{want}»: {said[:240]!r}")
        line = f"разобран\t-\t-\t{result.get('архив раскладки')}"
        if line not in (st.journal_text(orphan) or "").splitlines():
            troubles.append(f"в журнале оборванного нет строки {line!r}")
        st.b_deploy_only(st.stand["source"], "B2")
        st.commit_all(st.stand["source"], "B2")
        st.git_ok("push", "-q", "origin", "master", where=st.stand["source"])
        result2, said2 = st.run_update(st.adapter([]), after=Counter())
        if result2.get("поставлено") is not True or "Прошлая раскладка оборвалась" in said2:
            troubles.append(f"второе обновление: поставлено {result2.get('поставлено')!r}, "
                            f"сказано {said2[:200]!r} (оборванный назван снова?)")
        return troubles
    st.run_case("U9 (1з) оборванный журнал: «1 файл без итога», «разобран» = архив постановки, "
             "второй раз не назван", case_u9)


def case_fg_stand_stable() -> None:
    fg_stand()
    # ── механика стенда: повторная раскладка A не меняет множество ──
    # Не требует кода Ф-г (зелёный и на старом). Без него «множество = до» могло
    # бы краснеть от самого стенда (генератор, байткод), а не от отката.
    def case_stand_is_stable() -> list:
        st.start_case(st.b_deploy_only)
        before, remnants = st.project_set()
        if len(before) < 50:
            return [f"в проекте стенда {len(before)} файлов — раскладка не легла"]
        done = st.lay_directly(st.stand["package"])
        if done.returncode != 0:
            return [f"повторная раскладка A: код {done.returncode}: {st.output_tail(done)}"]
        return st.same_set(before) + ([f"остатки после первой: {remnants}"] if remnants else [])
    st.run_case("стенд: повторная раскладка A не меняет множество (механика, не Ф-г)",
             case_stand_is_stable)


def case_fg_u5() -> None:
    fg_stand()
    # ── U5 (1д): HARNESS_BACKUP_DIR не читается, каталог копий — ключ стенда ──
    # Зелёным оставит: каталог копий жёстким путём без переменной — исключено:
    # копия и архив обязаны лечь под ключ BACKUP_DIR стенда.
    def case_u5() -> list:
        st.start_case(st.b_deploy_only)
        os.environ["HARNESS_BACKUP_DIR"] = "/нет/такого"
        try:
            result, said = st.run_update(st.adapter([]), after=Counter())
        finally:
            os.environ["HARNESS_BACKUP_DIR"] = str(OLD_DOOR_BACKUPS)
        troubles = st.installed(result, said)
        copy = result.get("копия")
        if not copy or not inside(copy, STAND_BACKUPS):
            troubles.append(f"копия {copy!r} не под ключом BACKUP_DIR стенда {STAND_BACKUPS}")
        archive = result.get("архив раскладки")
        if not archive or not inside(archive, STAND_BACKUPS / "раскладка"):
            troubles.append(f"«архив раскладки» {archive!r} не под {STAND_BACKUPS / 'раскладка'}")
        parts = demon_parts.parts_of(КОРЕНЬ, "scripts/update.py")
        named = sum(path.read_text(encoding="utf-8").count("HARNESS_BACKUP_DIR")
                    for path in (КОРЕНЬ / "scripts" / "update.py", *parts))
        if named or not parts:
            troubles.append(f"обновлятор (частей {len(parts)}) называет HARNESS_BACKUP_DIR {named} раз (ждали 0)")
        old_door = list(OLD_DOOR_BACKUPS.iterdir()) if OLD_DOOR_BACKUPS.is_dir() else []
        if old_door:
            troubles.append(f"в каталоге старой двери копий {len(old_door)} записей — "
                            "копии шли по переменной")
        return troubles
    st.run_case("U5 (1д) HARNESS_BACKUP_DIR не читается: копия и архив только под ключом стенда", case_u5)


def case_fg_u11() -> None:
    fg_stand()
    # ── U11 (расхождение 7, решение (д)): раскладчик проигнорировал --откат ──
    # Зелёным оставит: «не умеет» печатается всегда — исключено: U17 ждёт, что
    # при откате по журналу его нет.
    def case_u11() -> list:
        st.start_case(st.b_deploy_and_new)
        st.owner_edits_deploy()
        result, said = st.run_update(st.adapter([], drop_rollback_of=True))
        troubles = st.rolled_back(result)
        if "прежняя версия раскладчика откатывать по журналу не умеет" not in said:
            troubles.append(f"нет «прежняя версия раскладчика откатывать по журналу не умеет»: "
                            f"{said[:240]!r}")
        for wrong in ("убраны: 0", "Свои файлы возвращены"):
            if wrong in said:
                troubles.append(f"сказано «{wrong}», хотя откат по журналу не шёл")
        return troubles
    st.run_case("U11 (расхождение 7) откат без --откат: «не умеет», «убраны: 0» нет", case_u11)


def case_fg_u3() -> None:
    fg_stand()
    # ── U3 (1в): свой new.sh до обновления, B кладёт пакетный — свой вернулся ──
    # Зелёным оставит: откат снимает перекрытый как новый и возвращает его же —
    # исключено: судится отсутствие new.sh в архиве ОТКАТА.
    def case_u3() -> list:
        st.start_case(st.b_new_only)
        own, own_bytes = STAND_PROJECT / "scripts" / "new.sh", "# свой new.sh владельца (U3)\n".encode()
        own.write_bytes(own_bytes)
        before, _ = st.project_set()
        calls = []
        result, _said = st.run_update(st.adapter(calls))
        troubles = st.rolled_back(result) + st.same_set(before)
        if not own.is_file() or own.read_bytes() != own_bytes:
            troubles.append("свой scripts/new.sh не вернулся побайтно")
        back = st.calls_split(calls)[1]
        if not back:
            troubles.append("откатного зова раскладчика нет")
        elif (Path(str(back.get("archive"))) / "files" / "scripts" / "new.sh").exists():
            troubles.append("свой new.sh лёг в архив отката как снятый новый")
        return troubles
    st.run_case("U3 (1в) свой new.sh до обновления: после отката свой побайтно, в архиве отката его нет",
             case_u3)


def case_fg_u19() -> None:
    fg_stand()
    # ── U19 (FG-03): занятый путь возврата — слова с числами ──
    # Зелёным оставит: общая фраза «не удалась» — исключено: судятся числа и занятый путь.
    def case_u19() -> list:
        # Новый файл B нужен: «убраны: K» считает файлы новой версии, и без него K = 0 при любом коде.
        st.start_case(st.b_deploy_and_new)
        manifest = STAND_PROJECT / ".layout-manifest"
        stale = STAND_PROJECT / "scripts" / "u19-stale.sh"
        stale.write_text("# устаревший\n", encoding="utf-8")
        parsed = st.layout_manifest.parse_bytes(manifest.read_bytes())
        parsed.body["scripts/u19-stale.sh"] = (st.git_blob(stale.read_bytes()), "scripts")
        manifest.write_text(st.layout_manifest.render(parsed), encoding="utf-8")

        def squat(kw):
            if not st.forward(kw):
                stale.write_text("# свой файл владельца\n", encoding="utf-8")
        result, said = st.run_update(st.adapter([], before=squat))
        troubles = st.rolled_back(result)
        for want in ("Файлы новой версии убраны: 1.", "Есть занятые пути", "scripts/u19-stale.sh"):
            if want not in said:
                troubles.append(f"нет «{want}»: {said[:300]!r}")
        if "не удалась" in said:
            troubles.append("сказано общее «не удалась» при дочитанном журнале отката")
        return troubles
    st.run_case("U19 (FG-03) код 1 «занято»: слова с числами и занятым путём", case_u19)


def case_fg_u16() -> None:
    fg_stand()
    # ── U16 (Р12): прямой прогон убит, оборванный журнал разбирает ОТКАТ ──
    # Зелёным оставит: update.py ищет «разобран» только по прямому архиву —
    # исключено: прямой убит до читателя, назвать мог только откатный.
    def case_u16() -> list:
        st.start_case(st.b_new_only)
        orphan = st.plant_orphan("стенд-20200101-000000-2", "scripts/u16-orphan.sh")
        calls = []
        result, said = st.run_update(st.adapter(
            calls, env_for=lambda kw: {"HARNESS_LAYOUT_KILL_AFTER_WRITE": "1"} if st.forward(kw) else {}))
        troubles = st.rolled_back(result)
        first, back = st.calls_split(calls)
        text = st.journal_text(first.get("archive"))
        if text is None or st.has_total(text):
            troubles.append("журнал прямого не оборван — обрыв не воспроизведён")
        line = f"разобран\t-\t-\t{back.get('archive')}"
        if not back or line not in (st.journal_text(orphan) or "").splitlines():
            troubles.append(f"в журнале оборванного нет {line!r} (разбирает откатный прогон)")
        if "Прошлая раскладка оборвалась на середине" not in said:
            troubles.append(f"нет «Прошлая раскладка оборвалась на середине»: {said[:240]!r}")
        return troubles
    st.run_case("U16 (Р12) прямой убит: оборванный журнал разобран откатом и назван владельцу", case_u16)


def case_fg_u1_held() -> None:
    fg_stand()
    # ── U1х: правку копии прямой прогон удержал — откат её тоже не трогает ──
    # Зелёным оставит: ничего из «откат кладёт A поверх удержанной правки» (краснеет
    # deploy.sh во множестве: blob правки → blob A) и «удержанное посчитано возвращённым».
    def case_u1_held() -> list:
        st.start_case(st.b_deploy_and_new)
        st.owner_edits_deploy()
        before, _ = st.project_set()
        result, said = st.run_update(st.adapter([]))
        troubles = st.rolled_back(result) + st.same_set(before)
        want = "Файлы новой версии убраны: 1. Свои файлы возвращены: 0."
        if want not in said:
            troubles.append(f"нет «{want}» в сказанном: {said[:240]!r}")
        return troubles
    st.run_case("U1х откат после удержания правки копии: множество = «до», удержанное не тронуто",
             case_u1_held)


def case_fg_u15() -> None:
    fg_stand()
    # ── U15 (решение (ж)): откатная раскладка оборвана таймаутом ──
    # Зелёным оставит: таймаут лёг в дверь отката — исключено меткой генератора A'.
    def case_u15() -> list:
        mark, flag = STAND / "u15-генератор.метка", STAND / "u15-спать"
        mark.unlink(missing_ok=True)
        flag.unlink(missing_ok=True)
        st.start_case(st.b_new_only, change_base=lambda src: st.generator_stub(src, mark, flag))
        # Предел отката — по своему стенду: прямая раскладка той же версии
        # дошла до генератора за took["прямой"] под нынешней загрузкой; +15 с —
        # генератор отката уже спит (120 с), и обрывает его таймаут, а не дверь.
        took = {}

        def clock(kw):
            if st.forward(kw):
                took["старт"] = time.monotonic()
            else:
                took["прямой"] = time.monotonic() - took["старт"]
                flag.touch()
        try:
            result, said = st.run_update(st.adapter(
                [], before=clock,
                timeout_for=lambda kw: 300 if st.forward(kw) else took["прямой"] + 15))
        finally:
            flag.unlink(missing_ok=True)
        troubles = st.rolled_back(result)
        pid = st.read_pid(mark, 0.5)
        if pid is None:
            troubles.append("метки генератора A' нет — таймаут отката лёг не в генератор, случай не судим")
        else:
            WAITED_PIDS.append(pid)
            if not st.wait_dead(pid):
                troubles.append(f"генератор отката {pid} жив после таймаута")
        if "откат оборван по времени" not in said.lower():
            troubles.append(f"нет «откат оборван по времени»: {said[:240]!r}")
        return troubles
    st.run_case("U15 (решение ж) откат оборван таймаутом: сказано «откат оборван по времени», живых нет",
             case_u15)


def case_fg_u2() -> None:
    fg_stand()
    # ── U2 (1б): прямой прогон убит после 2-й записи — откат по журналу без итога ──
    # Зелёным оставит: переменная обрыва не дошла до двери (тогда это U1) —
    # исключено: судится журнал прямого БЕЗ строки «итог».
    def case_u2() -> list:
        st.start_case(st.b_deploy_and_new)
        st.owner_edits_unrecorded_deploy()
        before, _ = st.project_set()
        calls = []
        result, _said = st.run_update(st.adapter(
            calls, env_for=lambda kw: {"HARNESS_LAYOUT_KILL_AFTER_WRITE": "2"} if st.forward(kw) else {}))
        troubles = st.rolled_back(result) + st.same_set(before)
        text = st.journal_text(st.calls_split(calls)[0].get("archive"))
        if text is None or st.has_total(text):
            troubles.append("журнал прямого прогона не оборван (нет журнала или есть «итог») — "
                            "обрыв не воспроизведён")
        return troubles
    st.run_case("U2 (1б) обрыв прямого после 2-й записи: множество = «до»", case_u2)


def case_fg_u17() -> None:
    fg_stand()
    # ── U17 (Р13, решение (з)): B без единого файла укладки — опись прежняя побайтно ──
    # Зелёным оставит: ничего из «опись осталась со строкой пакета B» — судятся байты.
    def case_u17() -> list:
        st.start_case(lambda src: (src / "стенд-u17.txt").write_text("вне корней укладки\n",
                                                                  encoding="utf-8"))
        manifest = STAND_PROJECT / ".layout-manifest"
        if not manifest.is_file():
            raise st.StandBroken("раскладка A не завела .layout-manifest")
        manifest_before = manifest.read_bytes()
        before, _ = st.project_set()
        result, said = st.run_update(st.adapter([]))
        troubles = st.rolled_back(result) + st.same_set(before)
        if not manifest.is_file() or manifest.read_bytes() != manifest_before:
            troubles.append("опись после отката ≠ прежней побайтно")
        want = "Файлы новой версии убраны: 0. Свои файлы возвращены: 0."
        if want not in said:
            troubles.append(f"нет «{want}»: {said[:240]!r}")
        if "не умеет" in said:
            troubles.append("сказано «не умеет» при откате по журналу")
        return troubles
    st.run_case("U17 (Р13) B без файлов укладки: опись = прежней побайтно, «убраны: 0. … возвращены: 0.»",
             case_u17)


def case_fg_u7() -> None:
    print("── Ф-г: откат по журналу прямого прогона (U1–U17) ──")
    fg_stand()
    # ── U7 (1ж1): таймаут бьёт ГРУППУ раскладчика, а не одного bash ──
    def case_u7(label: str, script_tail: str) -> list:
        run_layout = getattr(обновление, "_run_layout", None)
        if run_layout is None:
            return ["функции update._run_layout нет"]
        pid_file = STAND / f"{label}.pid"
        started = time.monotonic()
        try:
            done = run_layout(["bash", "-c", f"sleep 300 & echo $! > '{pid_file}'{script_tail}"],
                              dict(os.environ), 1)
        finally:
            pid = st.read_pid(pid_file)
            if pid is not None:
                WAITED_PIDS.append(pid)
        took = time.monotonic() - started
        if pid is None:
            return [f"внук не записал pid в {pid_file.name} — случай не судим"]
        troubles = []
        if took >= 10:
            troubles.append(f"вернулся за {took:.1f} с (ждали < 10)")
        if not st.wait_dead(pid):
            troubles.append(f"внук {pid} жив после таймаута (состояние не Z)")
        if getattr(done, "returncode", None) in (0, None):
            troubles.append(f"код {getattr(done, 'returncode', None)!r}: таймаут прочитан как успех")
        return troubles

    # U7а: bash ждёт внука (wait). Зелёным оставит: ничего из «p.kill() одного
    # лидера» — внук спит 300 с и судится по /proc, а не os.kill(pid, 0).
    st.run_case("U7а (1ж1) таймаут _run_layout, bash с wait: внук мёртв, вернулся < 10 с",
             lambda: case_u7("u7a", "; wait"))
    # U7б: лидер вышел сразу, внук держит трубу stdout — communicate висит до
    # предела. Зелёным оставит: killpg, который ищет группу по живому лидеру, — нет:
    # лидер уже вышел, и такой код внука не убьёт.
    st.run_case("U7б (1ж1) таймаут _run_layout, лидер вышел, внук держит stdout: внук мёртв",
             lambda: case_u7("u7b", ""))


def case_fg_u21() -> None:
    fg_stand()
    # ── U21 (FG-06): откат оборван по времени — «возвращено N, осталось M» из журнала ──
    # Зелёным оставит: числа из плана B — исключено: журнал отката без «итог» сочинён здесь.
    def case_u21() -> list:
        archive_dir = STAND / "u21-архив"
        shutil.rmtree(archive_dir, ignore_errors=True)
        archive_dir.mkdir()
        blob = "a" * 40
        (archive_dir / "journal.tsv").write_text(
            "# прогон 1 откат план=1 перекрыть=0 по=/x\n"
            f"снят\t{blob}\t-\tscripts/u21-a.sh\nготово\t-\t-\tscripts/u21-a.sh\n"
            f"возвращён\t-\t{blob}\tscripts/u21-b.sh\n", encoding="utf-8")
        words, _ = обновление._rollback_report(STAND / "u21-нет-прямого", archive_dir,
                                               обновление.LayoutTimedOut())
        troubles = []
        if "возвращено 1, осталось 1" not in words:
            troubles.append(f"нет «возвращено 1, осталось 1»: {words!r}")
        words, _ = обновление._rollback_report(STAND / "u21-нет-прямого", STAND / "u21-нет-отката",
                                               обновление.LayoutTimedOut())
        if "могут остаться" not in words:
            troubles.append(f"без журнала отката нет прежней фразы: {words!r}")
        return troubles
    st.run_case("U21 (FG-06) откат оборван по времени: «возвращено 1, осталось 1» из журнала", case_u21)


def case_fg_u12() -> None:
    fg_stand()
    # ── U12 (расхождение 9): пути архивов выбирает update.py и отдаёт раскладчику ──
    # Зелёным оставит: update.py создаёт каталоги сам (решение (а) против) —
    # исключено: на прямом зове стаб видит, что ни прямого, ни откатного архива
    # ещё нет; откатный update.py не создаёт вовсе. Прямой архив после отката
    # update.py создаёт законно — под находку о красных, поэтому судим момент зова.
    def case_u12() -> list:
        st.start_case(st.b_deploy_only, lay=False)
        calls = []
        before_layout = []

        def recorder(**kw):
            calls.append(dict(kw))
            if kw.get("rollback_of") is None:
                before_layout.extend(str(p) for p in (kw["archive"], f"{kw['archive']}-откат")
                                     if os.path.lexists(p))
            return (True, [])
        result, _said = st.run_update(recorder)
        troubles = st.rolled_back(result)
        first, back = st.calls_split(calls)
        archive = str(first.get("archive") or "")
        if len(calls) != 2 or not first or not back:
            troubles.append(f"зовов разложить {len(calls)}: {calls!r} (ждали прямой и откатный)")
        if not (archive and os.path.realpath(os.path.dirname(archive))
                == os.path.realpath(STAND_BACKUPS / "раскладка")
                and st.ARCHIVE_NAME.fullmatch(os.path.basename(archive))):
            troubles.append(f"прямой archive={archive!r} не <копии>/раскладка/стенд-ГГГГММДД-ЧЧММСС-pid")
        if back and (str(back.get("rollback_of")) != archive
                     or str(back.get("archive")) != archive + "-откат"):
            troubles.append(f"откатный зов {back!r}: ждали rollback_of={archive!r}, archive=…-откат")
        if before_layout:
            troubles.append(f"update.py создал каталоги архивов до раскладки: {before_layout}")
        if archive and os.path.lexists(archive + "-откат"):
            troubles.append(f"update.py создал откатный архив сам: {archive}-откат")
        st.start_case(st.b_deploy_only, lay=False)
        refused_calls = []

        def refuses(**kw):
            refused_calls.append(dict(kw))
            return (обновление.LayoutNotStarted("стенд: код 3"), [])
        st.run_update(refuses)
        if len(refused_calls) != 1:
            troubles.append(f"при коде 3 зовов разложить {len(refused_calls)} (ждали 1, откатного нет)")
        return troubles
    st.run_case("U12 (расхождение 9) прямой и откатный зов несут свои архивы, при коде 3 откатного нет",
             case_u12)


def case_fg_u4() -> None:
    fg_stand()
    # ── U4 (1г): журнал отката → /dev/full — «не убраны (2)» с причиной ОС ──
    # Зелёным оставит: N посчитано по плану B, а не по журналу прямого (здесь тоже
    # 2) — это держит проба модуля count_new_version_files, не этот случай.
    def case_u4() -> list:
        st.start_case(st.b_deploy_and_new)
        st.owner_edits_unrecorded_deploy()

        def full_journal(kw):
            if not st.forward(kw) and kw.get("archive"):
                Path(str(kw["archive"])).mkdir(parents=True, exist_ok=True)
                os.symlink("/dev/full", Path(str(kw["archive"])) / "journal.tsv")
        result, said = st.run_update(st.adapter([], before=full_journal))
        troubles = st.rolled_back(result)
        for want in ("Файлы новой версии не убраны (2):", "No space left on device"):
            if want not in said:
                troubles.append(f"нет «{want}» в сказанном: {said[:240]!r}")
        if not (STAND_PROJECT / "scripts" / "new.sh").is_file():
            troubles.append("new.sh пропал, хотя откатная раскладка не начата (код 3)")
        return troubles
    st.run_case("U4 (1г) архив отката недоступен (/dev/full): «Файлы новой версии не убраны (2): …»",
             case_u4)


def case_fg_u10() -> None:
    fg_stand()
    # ── U10 (R1-08): код 3 прямой раскладки — пути копий в словаре, не в канале ──
    # Зелёным оставит: ключи есть, но ведут в несуществующее — исключено: is_dir.
    def case_u10() -> list:
        st.start_case(st.b_deploy_only, lay=False)

        def refuses(**_):
            return (обновление.LayoutNotStarted("стенд: раскладчик отказал кодом 3"), [])
        result, said = st.run_update(refuses)
        troubles = st.rolled_back(result)
        for key in ("копия", "копия до отката"):
            value = result.get(key)
            if not value or not Path(str(value)).is_dir():
                troubles.append(f"ключ «{key}» = {value!r} (ждали существующий каталог)")
        if str(STAND) in said:
            troubles.append(f"в сказанном путь стенда: {said[:200]!r}")
        return troubles
    st.run_case("U10 (R1-08) код 3: «копия» и «копия до отката» — каталоги, в сказанном путей нет", case_u10)


def case_fg_u20() -> None:
    fg_stand()
    # ── U20 (FG-03): после кода 1 при дочитанном откате производные пересобираются ──
    # Зелёным оставит: выход при любом отказе — исключено: журнал отката с «итог» это отличает.
    def case_u20() -> list:
        archive_dir = STAND / "u20-архив"
        shutil.rmtree(archive_dir, ignore_errors=True)
        archive_dir.mkdir()
        calls = []
        saved = (обновление._launch_layout, обновление.пересобрать_производные, обновление.subprocess.run)
        обновление._launch_layout = lambda *a, **k: False
        обновление.пересобрать_производные = lambda: calls.append("derived") or []

        def fake_run(command, *_a, **_k):
            # Доустановка — только зов install-new.py: чтение crontab вокруг неё шагом не считается.
            if any(str(word).endswith("/install-new.py") for word in command):
                calls.append("install")
            return subprocess.CompletedProcess(command, 0)
        обновление.subprocess.run = fake_run
        troubles = []
        try:
            head = "# прогон 1 откат план=1 перекрыть=0 по=/x\n"
            (archive_dir / "journal.tsv").write_text(head + "итог\t-\t-\t0\n", encoding="utf-8")
            обновление._разложить_пакет(archive=archive_dir, rollback_of=Path("/x"))
            if calls != ["derived", "install"]:
                troubles.append(f"журнал отката с «итог»: вызвано {calls} (ждали derived, install)")
            calls.clear()
            (archive_dir / "journal.tsv").write_text(head, encoding="utf-8")
            обновление._разложить_пакет(archive=archive_dir, rollback_of=Path("/x"))
            if calls:
                troubles.append(f"журнал отката без «итог»: вызвано {calls} (ждали пусто)")
        finally:
            обновление._launch_layout, обновление.пересобрать_производные, обновление.subprocess.run = saved
        return troubles
    st.run_case("U20 (FG-03) код 1 при законченном откате: производные и install-new идут; без «итог» — нет",
             case_u20)


# Порядок — это деление: случай номер k идёт в шард k % N + 1; держит доли ровными по времени.
CASES = [
    case_fg_u18,
    case_fg_u8,
    case_fg_u1,
    case_fg_u6,
    case_fg_u9,
    case_fg_stand_stable,
    case_fg_u5,
    case_fg_u11,
    case_fg_u3,
    case_fg_u19,
    case_fg_u16,
    case_fg_u1_held,
    case_fg_u15,
    case_fg_u2,
    case_fg_u17,
    case_fg_u7,
    case_fg_u21,
    case_fg_u12,
    case_fg_u4,
    case_fg_u10,
    case_fg_u20,
]


if __name__ == "__main__":
    sys.exit(st.main(sys.argv[1:], CASES))
