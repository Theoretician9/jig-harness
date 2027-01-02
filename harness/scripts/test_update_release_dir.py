#!/usr/bin/env python3
"""Папка выпуска: выпуск судится до того, как тронет проект копии (scripts/lib/release_dir.py).

Стенд и ход — scripts/lib/update_stand.py; соседние части — scripts/test_update*.py.
    python3 scripts/test_update_release_dir.py [--шард i/N] [--случай имя] [--список]
Код: 0 — прошли, 1 — есть упавший, 2 — плохой довод.
"""
import os
import re
import subprocess
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "lib"))
import release_links  # noqa: E402
import update_stand as st  # noqa: E402
from update_stand import GUARD, STAND, STAND_PROJECT, fg_stand, owner_keeps_whole_guard, обновление  # noqa: E402

JUDGED = "ворота выката"
release_dir = обновление.release_dir


def laid_unsigned(repo, tag, commit, draft) -> None:
    """Выпуски стенда без подписи: её судит scripts/test_switch_release.py, а здесь — папку и ход."""
    release_dir.release_inventory.lay(repo, commit, draft)


def judged_update(red_when, change=None, edit=lambda: None, gates=None, lay=laid_unsigned) -> tuple:
    """Постановка с ключом RELEASE_DIR=1; главная на стенде красна, когда red_when(проект стенда) →
    (итог, сказано, зовы раскладки, дерево до, стенды, что судились)."""
    st.start_case(change or st.b_deploy_and_new)
    edit()
    before, calls, said, stands = st.whole_tree(STAND_PROJECT), [], [], []

    def stand_gates(stand, names, limit):
        stands.append(stand.project.is_relative_to(STAND_PROJECT / release_dir.FOLDER))
        red = f"  ПЛОХО · {JUDGED} (код 1)\n      Error: метка-красной\n" if red_when(stand.project) else ""
        return red + "=== итог: 1 зелёных, 0 красных ===\n"
    real, release_dir.run_gates = release_dir.run_gates, gates or stand_gates
    inventory = release_dir.release_inventory
    real_lay, inventory.lay_verified = inventory.lay_verified, lay or inventory.lay_verified
    st.put_stand_key(release_dir.KEY, "1")
    try:
        result = st.поставить_без_падения(разложить=st.adapter(calls), перезапустить=lambda: True,
                                          проверить=st.gates(Counter()), сказать=said.append,
                                          выбрать_хвост=lambda files: [])
    finally:
        release_dir.run_gates, inventory.lay_verified = real, real_lay
        st.put_stand_key(release_dir.KEY, "0")
    return result, " | ".join(said), calls, before, stands


def refused_untouched(outcome: tuple, *words) -> list:
    """Не поставлено, раскладка не звалась, пакет и проект прежние, причина сказана владельцу."""
    result, said, calls, before, _ = outcome
    after = st.whole_tree(STAND_PROJECT)
    changed = sorted(path for path in before.keys() | after.keys() if before.get(path) != after.get(path))
    troubles = [] if result.get("поставлено") is False else [f"поставлено: {result}"]
    troubles += [f"раскладка звалась: {len(calls)}"] if calls else []
    troubles += [f"проект изменён: {changed[:5]}"] if changed else []
    head = st.git_ok("rev-parse", "HEAD", where=st.stand["package"])
    fresh = st.git_ok("rev-parse", "origin/master", where=st.stand["package"])
    troubles += ["пакет ушёл вперёд"] if head == fresh else []
    return troubles + [f"нет «{word}» в вести: {said[:300]!r}" for word in ("не поставлено", *words) if word not in said]


def b_library(src: Path) -> None:
    path = src / "harness" / "scripts" / "lib" / "say.sh"
    path.write_text(path.read_text(encoding="utf-8") + "# версия B\n", encoding="utf-8")


def case_judge_closed_folder() -> None:
    fg_stand()
    # Каталог root: дверь прав вложенного каталога не спрашивает и падала бы на середине укладки.
    def closed() -> list:
        folder = STAND_PROJECT / "scripts" / "lib"
        try:
            return refused_untouched(judged_update(lambda _: False, b_library, lambda: folder.chmod(0o555)),
                                     "нет права записи", "scripts/lib")
        finally:
            folder.chmod(0o755)
    st.run_case("П1 каталог без права записи: не поставлено до укладки, проект побайтно прежний", closed)


def case_judge_held_guard() -> None:
    fg_stand()
    # Сторож копии удержится и рядом с выпуском красен; без правки выпуск зелёный — виновата пара.
    def held() -> list:
        new = "scripts/new.sh"
        return refused_untouched(judged_update(
            lambda tree: (tree / new).exists() and st.OWN_EDIT in (tree / GUARD).read_text(encoding="utf-8"),
            edit=owner_keeps_whole_guard), JUDGED, "удержан сторож", GUARD)
    st.run_case("П2 удержанный сторож красит главную: не поставлено, сторож назван, проект прежний", held)


def case_judge_red_main() -> None:
    fg_stand()
    def red() -> list:
        outcome = judged_update(lambda tree: (tree / "scripts" / "new.sh").exists())
        return refused_untouched(outcome, JUDGED, "метка-красной") + (
            [] if len(outcome[4]) == 3 and all(outcome[4]) else [f"прогоны не в папке проекта или не три: {outcome[4]}"])
    st.run_case("П3 красная главная, зелёная на прежнем выпуске: не поставлено, причина названа, проект прежний", red)


def version_troubles() -> list:
    versions = sorted((STAND_PROJECT / release_dir.FOLDER / "versions").glob("*"))
    if len(versions) != 1:
        return [f"папок версий {len(versions)}: {versions}"]
    laid = versions[0] / "scripts" / "deploy.sh"
    package = st.stand["package"] / "harness" / "scripts" / "deploy.sh"
    troubles = [] if laid.read_bytes() == package.read_bytes() else ["в папке версии не файл выпуска"]
    troubles += [f"папка не сошлась с описью: {fault}" for fault in release_links.inventory_faults(versions[0])[:3]]
    writable = [path for path in versions[0].rglob("*") if not path.is_symlink() and path.stat().st_mode & 0o222]
    troubles += [f"папка версии открыта на запись: {writable[:3]}"] if writable else []
    left = list((STAND_PROJECT / release_dir.FOLDER).glob(f"{release_dir.STAND_PREFIX}*"))
    troubles += [f"остались стенды: {left}"] if left else []
    st.git_ok("init", "-q", str(STAND_PROJECT), where=STAND)
    dirty = st.git_ok("status", "--porcelain", "--", release_dir.FOLDER, where=STAND_PROJECT)
    return troubles + ([f"git копии видит папку: {dirty}"] if dirty else [])


def case_judge_clean_release() -> None:
    fg_stand()
    def clean() -> list:
        result, said, _, _, _ = judged_update(lambda _: False)
        return st.installed(result, said) + version_troubles() + (
            ["чистый суд назван сбоем"] if result.get("проверка до постановки") or "не удалась" in said else [])
    st.run_case("П4 чистый выпуск: встал как раньше, папка версии только для чтения, git её не видит", clean)


def case_judge_without_key() -> None:
    fg_stand()

    def unsigned() -> list:
        release_dir.drop(STAND_PROJECT / release_dir.FOLDER)     # соседние случаи её оставляют
        result, said, _, _, _ = judged_update(lambda _: False, lay=None)
        laid = list((STAND_PROJECT / release_dir.FOLDER).glob("versions/*"))
        return st.installed(result, said) + ([f"непроверенная папка положена: {laid}"] if laid else []) + (
            [] if "ключ проверки не закреплён" in str(result.get("проверка до постановки")) else ["причина не названа"])
    st.run_case("П16 ключа подписи в паспорте нет: папка версии не кладётся, причина названа", unsigned)


def case_judge_broken() -> None:
    fg_stand()
    def broken() -> list:
        def gates(stand, names, limit):
            raise OSError("метка-сбоя")
        result, said, _, _, _ = judged_update(lambda _: False, gates=gates)
        return st.installed(result, said) + [
            f"сбой не назван в {where}: {text[:300]!r}" for where, text in
            (("вести", said), ("итоге", str(result.get("проверка до постановки")))) if "метка-сбоя" not in text]
    st.run_case("П5 сбой самой проверки: выпуск встал прежней дорогой, сбой назван", broken)


def case_judge_stand_red_everywhere() -> None:
    fg_stand()
    def everywhere() -> list:
        result, said, _, _, stands = judged_update(lambda _: True)
        return st.installed(result, said) + ([] if len(stands) == 3 else [f"прогонов {len(stands)}, ждали 3"]) + (
            [] if JUDGED in str(result.get("проверка до постановки")) else ["неподсудная красная не названа"])
    st.run_case("П6 главная красна и на стенде прежнего выпуска: виноват стенд, выпуск встал", everywhere)


def case_judge_flaky_main() -> None:
    fg_stand()
    # Главная моргнула под нагрузкой: приговор по одному прогону остановил бы выпуск у всех копий.
    def flaky() -> list:
        runs = []

        def once(tree) -> bool:
            runs.append(tree)
            return len(runs) == 1
        result, said, _, _, stands = judged_update(once)
        return st.installed(result, said) + ([] if len(stands) == 2 else [f"прогонов {len(stands)}, ждали 2"])
    st.run_case("П9 главная красна один раз, при повторе зелёная: выпуск встал", flaky)


def case_judge_lost_source() -> None:
    fg_stand()
    # Источник записи плана пропал со стенда — сбой суда: о выпуске он не говорит ничего.
    def lost() -> list:
        real_foresee = release_dir.foresee

        def without_source(stand, project, package):
            with stand.plan.open("ab") as plan:
                plan.write("сценарии\t/нет/такого\tscripts/lost.sh\0".encode())
            return real_foresee(stand, project, package)
        release_dir.foresee = without_source
        try:
            result, said, _, _, _ = judged_update(lambda _: False)
        finally:
            release_dir.foresee = real_foresee
        return st.installed(result, said) + (
            [] if "scripts/lost.sh" in str(result.get("проверка до постановки")) else ["сбой не назван"])
    st.run_case("П10 источник пропал со стенда: сбой суда, выпуск встал прежней дорогой", lost)


def case_judge_real_gates() -> None:
    fg_stand()
    # Ворота и набор главных настоящие: стенд без расписания и служб обязан пройти суд и отдать папку версии.
    def real() -> list:
        seen = []

        def gates(stand, names, limit):
            seen.append(real_gates(stand, names, limit))
            return seen[-1]
        real_gates = release_dir.run_gates
        result, said, _, _, _ = judged_update(lambda _: False, gates=gates)
        folder = STAND_PROJECT / release_dir.FOLDER / "versions"
        return st.installed(result, said) + (
            [] if seen and re.search(r"^=== итог: зелёных [1-9]\d*, красных 0", seen[0], re.M) else [f"ворота стенда: {seen[:1]}"[-900:]]) + (
            [f"суд не прошёл: {result['проверка до постановки']}"] if result.get("проверка до постановки") else []) + (
            [] if folder.is_dir() and any(folder.iterdir()) else ["папка версии не выложена"])
    st.run_case("П7 настоящие ворота идут на стенде выпуска", real)


def case_judge_keeps_three() -> None:
    fg_stand()

    def three() -> list:
        root = STAND / "case-versions" / release_dir.FOLDER
        for age, name in enumerate(("v5", "v4", "v3", "v2", "v1")):
            folder = root / "versions" / name
            folder.mkdir(parents=True)
            (folder / "file").write_text(name, encoding="utf-8")
            folder.chmod(0o555)
            os.utime(folder, (1_700_000_000 - age, 1_700_000_000 - age))
        (root / "current").symlink_to("versions/v1")
        real, release_links.holders = release_links.holders, lambda project, version: []
        try:
            release_dir.sweep_versions(root)
        finally:
            release_links.holders = real
        left = sorted(path.name for path in (root / "versions").iterdir())
        return [] if left == ["v1", "v3", "v4", "v5"] else [f"остались {left}, ждали три новых и текущую"]
    st.run_case("П8 старые версии: остаются три новых и та, на которую смотрит current", three)


def case_judge_keeps_held() -> None:
    fg_stand()

    # После возврата переезда current нет, а процесс из старой папки ещё идёт.
    def held() -> list:
        root = STAND / "case-held" / release_dir.FOLDER
        for age, name in enumerate(("v5", "v4", "v3", "held", "free")):
            folder = root / "versions" / name
            folder.mkdir(parents=True)
            os.utime(folder, (1_700_000_000 - age, 1_700_000_000 - age))
        holder = subprocess.Popen(["sleep", "60"], cwd=root / "versions" / "held")
        try:
            release_dir.sweep_versions(root)
        finally:
            holder.kill()
            holder.wait()
        left = sorted(path.name for path in (root / "versions").iterdir())
        # Чужие процессы закрыты — держателя не узнать, и остаются все.
        free = [] if os.access("/proc/1/cmdline", os.R_OK) else ["free"]
        return [] if left == [*free, "held", "v3", "v4", "v5"] else [f"остались {left}, ждали три новых и занятую"]
    st.run_case("П11 папку, из которой идёт процесс, уборка не снимает", held)


def case_judge_key_off() -> None:
    fg_stand()

    def off() -> list:
        st.start_case(st.b_deploy_and_new)
        release_dir.drop(STAND_PROJECT / release_dir.FOLDER)     # соседние случаи её оставляют
        said = []
        result = st.поставить_без_падения(разложить=st.adapter([]), перезапустить=lambda: True,
                                          проверить=st.gates(Counter()), сказать=said.append,
                                          выбрать_хвост=lambda files: [])
        return st.installed(result, " | ".join(said)) + (
            ["папка .harness появилась"] if (STAND_PROJECT / release_dir.FOLDER).exists() else [])
    st.run_case("П12 RELEASE_DIR=0: постановка прежняя, папки .harness нет", off)


def case_old_update_refused() -> None:
    fg_stand()

    # Раскладка файлами поверх ссылок писала бы в проект мимо папки версии.
    def refused() -> list:
        st.start_case(st.b_deploy_and_new)
        folder = STAND_PROJECT / release_dir.FOLDER
        (folder / "versions" / "v1").mkdir(parents=True)
        (folder / "current").symlink_to("versions/v1")
        before, calls, said = st.whole_tree(STAND_PROJECT), [], []
        result = st.поставить_без_падения(разложить=st.adapter(calls), перезапустить=lambda: True,
                                          проверить=st.gates(Counter()), сказать=said.append,
                                          выбрать_хвост=lambda files: [])
        back = обновление.откатить_последнюю(разложить=st.adapter(calls), перезапустить=lambda: True, сказать=said.append)
        return refused_untouched((result, " | ".join(said), calls, before, []), "switch-release.py") + (
            [] if back.get("откат удался") is False and "switch-release.py" in back["беда"] else [f"откат: {back}"])
    st.run_case("П13 проект на папке версии: прежние постановка и откат отказаны, проект прежний", refused)


# Своё копии в реестрах пакета: инвариант, вид сообщения, каталог журналов.
OWN_RECORDS = {
    "harness/config/invariants.yaml": ("\nинварианты:\n", "\nинварианты:\n  - {id: И-9-своё, правило: своё, "
                                       "механизм: свой, файл: scripts/own-guard.sh}\n"),
    "harness/config/channel-kinds.yaml": ("\nвиды:\n", "\nвиды:\n  своё-дело: {маршрут: чат}\n"),
    "harness/config/journals.yaml": ("\nignore_dirs: [", "\nignore_dirs: [own-logs, "),
}


def copy_writes_own_records() -> None:
    for rel, (was, own) in OWN_RECORDS.items():
        path = STAND_PROJECT / rel
        text = path.read_text(encoding="utf-8")
        if text.count(was) != 1:
            raise RuntimeError(f"{rel}: место записи {was!r} встречено {text.count(was)} раз")
        path.write_text(text.replace(was, own), encoding="utf-8")


def updated_with_own_records(layer: Path) -> tuple:
    """Постановка настоящим раскладчиком у копии со своими записями → (беды, дерево проекта, файлы слоя)."""
    st.start_case(st.b_deploy_and_new)
    release_dir.drop(STAND_PROJECT / release_dir.FOLDER)
    copy_writes_own_records()
    os.environ["HARNESS_COPY_LAYER_DIR"], said = str(layer), []
    try:
        result = st.поставить_без_падения(разложить=st.adapter([]), перезапустить=lambda: True,
                                          проверить=st.gates(Counter()), сказать=said.append,
                                          выбрать_хвост=lambda files: [])
    finally:
        del os.environ["HARNESS_COPY_LAYER_DIR"]
    tree, manifest = st.whole_tree(STAND_PROJECT), STAND_PROJECT / st.layout_manifest.MANIFEST_NAME
    # Коммит выпуска у каждой постановки стенда свой, опись называет его одной строкой.
    tree[manifest.name] = [row for row in manifest.read_text(encoding="utf-8").splitlines()
                           if not row.startswith("# пакет ")]
    return st.installed(result, " | ".join(said)), tree, sorted(path.name for path in layer.glob("*"))


def case_key_off_keeps_own_records() -> None:
    fg_stand()

    # Эталон — обновление, которое эти реестры не переносит: таким его знают копии до папки версии.
    def kept() -> list:
        real = обновление.carry_project_records
        обновление.carry_project_records = lambda project: []
        try:
            troubles, before, _ = updated_with_own_records(STAND / "layer-before")
        finally:
            обновление.carry_project_records = real
        again, after, layer = updated_with_own_records(STAND / "layer-off")
        changed = sorted(path for path in before.keys() | after.keys() if before.get(path) != after.get(path))
        rules = (STAND_PROJECT / "harness" / "CLAUDE.md").read_text(encoding="utf-8")
        return troubles + again + ([f"дерево не то, что у прежнего обновления: {changed[:5]}"] if changed else []) + (
            [f"слой заведён: {layer}"] if layer else []) + (
            [] if "scripts/own-guard.sh" in rules else ["инварианта копии нет в harness/CLAUDE.md"])
    st.run_case("П14 RELEASE_DIR=0: свои инвариант, вид сообщения и строка журналов остаются в файлах", kept)


def case_key_on_moves_own_records() -> None:
    fg_stand()

    def moved() -> list:
        st.start_case(st.b_deploy_and_new)
        copy_writes_own_records()
        layer = STAND / "layer-on"
        os.environ["HARNESS_COPY_LAYER_DIR"] = str(layer)
        st.put_stand_key(release_dir.KEY, "1")
        try:
            carried = обновление.carry_project_records(STAND_PROJECT)
        finally:
            st.put_stand_key(release_dir.KEY, "0")
            del os.environ["HARNESS_COPY_LAYER_DIR"]
        files = sorted(f"harness/config/{path.name.removesuffix('.local.yaml')}.yaml" for path in layer.glob("*"))
        return [] if sorted(carried) == files == sorted(OWN_RECORDS) else [f"перенесено {carried}, в слое {files}"]
    st.run_case("П15 RELEASE_DIR=1: те же записи уходят в слой копии", moved)


CASES = [
    case_judge_closed_folder,
    case_judge_held_guard,
    case_judge_red_main,
    case_judge_clean_release,
    case_judge_without_key,
    case_judge_broken,
    case_judge_stand_red_everywhere,
    case_judge_flaky_main,
    case_judge_lost_source,
    case_judge_real_gates,
    case_judge_keeps_three,
    case_judge_keeps_held,
    case_judge_key_off,
    case_old_update_refused,
    case_key_off_keeps_own_records,
    case_key_on_moves_own_records,
]


if __name__ == "__main__":
    sys.exit(st.main(sys.argv[1:], CASES))
