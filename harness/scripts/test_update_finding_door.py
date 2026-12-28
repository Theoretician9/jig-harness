#!/usr/bin/env python3
"""Отчёт обновления идёт НАСТОЯЩЕЙ дверью evolution-net.py: --находка <файл> → sha → --отправить sha.

Дефект: update.py звал несуществующий режим --находка-копии; argparse отвечал кодом 2, и отказ
читался как «у копии нет отправителя». Старые пробы подменяли дверь переменной
HARNESS_EVOLUTION_FINDING и настоящего интерфейса не видели. Эта проба переменную НЕ выставляет:
стенд — голый удалённый репозиторий, клон копии со своим ключом (стенд test_evolution_net.py).
Поломка, оставляющая случай 1 зелёным: проба снова через подменную дверь.

    python3 scripts/test_update_finding_door.py      # 0 — падений 0
"""
import importlib.util
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

import yaml

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE / "lib"))
import test_evolution_net as ev  # noqa: E402

SUBJECT = Path(os.environ.get("UPDATE_UNDER_TEST") or HERE / "update.py")
FILE_FORM = re.compile(r"^\d{4}-\d{2}-\d{2}-update-[0-9a-f]{7}-(?:[a-z-]+-)?\d{6}-(ok|rollback|not-started)\.md$",
                       re.ASCII)
SHA = "abcdef0123456789abcdef0123456789abcdef01"
CUT_WORD = "обрезано".encode()


def sent_files(st) -> list:
    out = subprocess.run(["git", "-c", "core.quotepath=false", "-C", str(st.remote), "ls-tree", "-r", "--name-only", "main",
                          f"находки/{ev.COPY_NAME}/"], env=ev.GIT_ENV, capture_output=True, text=True)
    return [Path(line).name for line in out.stdout.splitlines() if line.strip()]


def load(env: dict):
    for key in [k for k in os.environ if k.startswith(("HARNESS_EVOLUTION", "EVOLUTION_"))]:
        del os.environ[key]
    os.environ.update(env)
    os.environ.pop("HARNESS_EVOLUTION_FINDING", None)
    sys.path.insert(0, str(SUBJECT.resolve().parent / "lib"))
    spec = importlib.util.spec_from_file_location("update_under_finding_probe", SUBJECT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def foreign_copy_name_stays(check, tmp: Path, install: Path, conf: Path) -> None:
    # 8. Имя чужой копии остаётся: дверь его допускает, а без него отчёт не поймут.
    net = tmp / "net" / "серверы"
    net.mkdir(parents=True)
    (net / "NeighbourCopy.md").write_text("# соседняя копия\n", encoding="utf-8")
    own_conf = tmp / "net.conf"
    own_conf.write_text(conf.read_text(encoding="utf-8") + f'EVOLUTION_DIR="{net.parent}"\n', encoding="utf-8")
    done = subprocess.run([sys.executable, str(HERE / "check-public-clean.py"), "--обезличить", "--паспорт",
                           str(install), "--конфиг", str(own_conf)], input=f"NeighbourCopy и {ev.COPY_NAME}\n",
                          capture_output=True, text=True, timeout=120)
    check("8 имя чужой копии цело, своё вычищено", "NeighbourCopy и <PROJECT_NAME>\n", done.stdout or done.stderr)


def main() -> int:
    check = ev.check
    with tempfile.TemporaryDirectory(prefix="update-finding-door-") as tmp:
        keys = ev.Keys(Path(tmp) / "keys")
        st, conf = ev.copy_stand(Path(tmp) / "ok", keys, "door")
        module = load(st.env(conf))
        archive = Path(tmp) / "archive"
        check("проба не подменяет дверь переменной", None, os.environ.get("HARNESS_EVOLUTION_FINDING"))

        seed = set(sent_files(st))
        word = module._послать_находку("# Обновление\n\nИсход: поставлено.\n", SHA, archive, "ok")
        names = sent_files(st)
        added = [n for n in names if n not in seed]
        check("1 отчёт ушёл настоящей дверью: слова нет, одна новая запись в находки/<копия>/", ("", 1),
              (word, len(added)))
        check("1 имя записи проходит форму двери и называет исход", [True],
              [bool(FILE_FORM.match(n)) for n in added])

        # 3. Много красных: запись не больше потолка двери, в ней «обрезано N строк», полный текст в архиве.
        reds = "".join(f"## красная-{i}\n" + "".join(f"- {'длинная строка причины ' * 6}{i}-{j}\n" for j in range(5))
                       for i in range(40))
        before = len(names)
        word = module._послать_находку(f"# Обновление\n\n{reds}", SHA, archive, "rollback")
        names = sent_files(st)
        new = [n for n in names if n.endswith("-rollback.md")]
        body = subprocess.run(["git", "-C", str(st.remote), "show", f"main:находки/{ev.COPY_NAME}/{new[0]}"],
                              env=ev.GIT_ENV, capture_output=True).stdout if new else b""
        full = [p for p in archive.glob("*") if "полный-текст" in p.name and p.name.endswith("-rollback.md")]
        check("3 много красных: ушло, ≤ потолка, «обрезано», полный текст в архиве",
              ("", before + 1, True, True, True),
              (word, len(names), 0 < len(body) <= 16384, CUT_WORD in body,
               bool(full) and len(full[0].read_bytes()) > 16384))

        # 4. Отчёт установки после КАЖДОЙ постановки (слово владельца 09.12: «копии делали тебе
        # отчёт о том, как установка прошла»): машинный блок YAML + сказанное владельцу.
        before = set(sent_files(st))
        result = {"поставлено": True, "коммит": SHA, "проверки": "красных 1, все были до обновления",
                  "коммит укладки": {"ок": False, "незакоммичено": 481, "беда": "код 1: error: pathspec"},
                  "root-часть": ["права панели разошлись с шаблоном: нет правил: harness-mode.py"],
                  "прочие новые красные": {}, "находка": "", "хвост": {"исход": "нет новых", "имена": ["проба"], "не прогнано": 27}}
        # Архив раскладки назван именем копии (как у sample-35 09.12) — судья следов установки его не пустил бы.
        said = ["Харнес обновлён до abcdef0 за 10 мин.",
                f"текст — /var/backups/harness/раскладка/{ev.COPY_NAME}-20261209-044934-1/находка.md"]
        word = module._report_install(result, "1" * 40, said, 10)
        new = [n for n in sent_files(st) if n not in before]
        body = subprocess.run(["git", "-C", str(st.remote), "show", f"main:находки/{ev.COPY_NAME}/{new[0]}"],
                              env=ev.GIT_ENV, capture_output=True, text=True).stdout if new else ""
        block = re.search(r"```yaml\n(.*?)```", body, re.S)
        data = yaml.safe_load(block[1]) if block else {}
        check("4 отчёт установки ушёл настоящей дверью одной записью", ("", 1), (word, len(new)))
        # Суть в имени: находки того же прогона в ту же секунду не ложатся под одно имя.
        check("4 имя записи — форма двери и суть report", [True],
              [bool(FILE_FORM.match(n)) and "-update-abcdef0-report-" in n for n in new])
        check("4 машинный блок: версии, итог «частично», укладка, root-часть",
              ("1111111", "abcdef0", "частично", 481, 1),
              (data.get("до"), data.get("после"), data.get("итог"),
               (data.get("коммит укладки") or {}).get("незакоммичено"), len(data.get("root-часть") or [])))
        # Копия сети 26.12: хвост не дал итога, а отчёт хозяину об этом молчал.
        check("4 машинный блок называет исход хвоста и число непрогнанных", ("нет новых", 27),
              (data.get("хвост"), data.get("хвост: не прогнано")))
        check("4 строки для человека — сказанное владельцу", True, said[0] in body)

        # 4б. Удачная постановка без ключа выпуска: поле хозяину есть, а карточка — не работа.
        # Судит настоящий читатель сети (card_status) по телу, дошедшему до удалённого.
        before = set(sent_files(st))
        module._report_install({"поставлено": True, "коммит": SHA, "root-часть": [],
                                "ключ выпуска": module.NO_KEY_GAP}, "1" * 40, said[:1], 10)
        new = [n for n in sent_files(st) if n not in before]
        path = f"находки/{ev.COPY_NAME}/{new[0]}" if new else ""
        body = subprocess.run(["git", "-C", str(st.remote), "show", f"main:{path}"],
                              env=ev.GIT_ENV, capture_output=True).stdout
        data = yaml.safe_load(re.search(r"```yaml\n(.*?)```", body.decode(), re.S)[1])
        spec = importlib.util.spec_from_file_location("evolution_net_reader", HERE / "evolution-net.py")
        reader = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = reader
        spec.loader.exec_module(reader)
        check("4б без ключа выпуска: итог «встало», поле ключа есть, рабочей карточки нет",
              ("встало", module.NO_KEY_GAP, "беклог"),
              (data["итог"], data.get("ключ выпуска"), reader.card_status(path, body)[0]))

        # 5. Постановка CLI шлёт отчёт сама, и при отказе тоже: итог «не поставлено».
        before = set(sent_files(st))
        module._перезапуститься_новой_версией = lambda argv: None

        def refused(сказать, **_):
            сказать("Обновление не поставлено: уже идёт другая постановка обновления")
            return {"поставлено": False, "беда": "уже идёт другая постановка обновления"}
        module.поставить = refused
        module._сказать_владельцу = lambda текст: None
        module.main(["--поставить"])
        new = [n for n in sent_files(st) if n not in before]
        check("5 --поставить с отказом — отчёт ушёл, исход not-started", [True],
              [n.endswith("-not-started.md") for n in new])

        # 6. Находка укладки (не отчёт) с путём архива, названным именем копии, — дверь её пускает,
        # а полный текст в архиве имя копии хранит. Зелёным оставит: замена имени только в отчёте.
        before = set(sent_files(st))
        text = f"# Коммит укладки abcdef0 не удался\n\nархив /var/backups/harness/раскладка/{ev.COPY_NAME}-1\n"
        word = module._послать_находку(text, SHA, archive, "ok", "layout-commit")
        new = [n for n in sent_files(st) if n not in before]
        full = [p for p in archive.glob("полный-текст-*-layout-commit-*") if ev.COPY_NAME in p.read_text(encoding="utf-8")]
        check("6 находка укладки с именем копии в пути ушла, полный текст в архиве цел", ("", 1, 1),
              (word, len(new), len(full)))

        # 7. Каждый след, который ищет судья двери, вычищен, а не только имя копии. Список следов
        # спрошен у самого судьи: свой перечень здесь отстал бы от него молча.
        install = st.root / "install.conf"
        install.write_text(install.read_text(encoding="utf-8")
                           + 'TG_CHAT_ID="7700112233"\nPRODUCT_DIR="/srv/stand-shop"\nPRODUCT_ALIASES="standshopalias"\n',
                           encoding="utf-8")
        spec = importlib.util.spec_from_file_location("clean_judge", HERE / "check-public-clean.py")
        judge = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(judge)
        passport = {**judge.из_файла(str(install)), **judge.из_файла(str(conf))}
        traces = [value for value, name in judge.образцы(passport, st.package, st.project)
                  if not name.startswith(judge.ОБРАЗЕЦ_КОПИИ)]
        cards = sorted(judge.карточки_проекта(st.package, st.package, st.project))
        traces += cards
        before = set(sent_files(st))
        word = module._report_install({"поставлено": True, "коммит": SHA, "root-часть": [f"нет {t}/x" for t in traces]},
                                      "1" * 40, [f"след {t if t in cards else t.upper()} в .tasks/{t}/" for t in traces], 10)
        new = [n for n in sent_files(st) if n not in before]
        body = subprocess.run(["git", "-C", str(st.remote), "show", f"main:находки/{ev.COPY_NAME}/{new[0]}"],
                              env=ev.GIT_ENV, capture_output=True, text=True).stdout if new else ""
        block = re.search(r"```yaml\n(.*?)```", body, re.S)
        data = yaml.safe_load(block[1]) if block else {}
        check("7 отчёт со всеми следами установки ушёл", ("", 1, True), (word, len(new), len(traces) - len(cards) >= 5 and bool(cards)))
        check("7 ни одного следа в отправленном", [], [t for t in traces if t.lower() in body.lower()])
        check("7 машинный блок после чистки читается", ("встало" if not traces else "частично", len(traces)),
              (data.get("итог"), len(data.get("root-часть") or [])))

        foreign_copy_name_stays(check, Path(tmp), install, conf)

        # 2. Отказ двери (код 2: в клоне крючок) — в слове текст отказа двери, а не «нет отправителя».
        hooks = st.clone / ".git" / "hooks"
        hooks.mkdir(exist_ok=True)
        (hooks / "pre-push").write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        word = module._послать_находку("# Обновление\n", SHA, archive, "not-started")
        check("2 отказ двери (код 2) — её текст, не «нет отправителя»", (True, False, True),
              ("отказ" in word, "нет отправителя" in word, word.startswith("находка не отправлена:")))
    print(f"update --находка-дверь: случаев {ev.cases.paths}, падений {ev.cases.failures}")
    return 0 if ev.cases.ok else 1


if __name__ == "__main__":
    sys.exit(main())
