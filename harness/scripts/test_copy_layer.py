#!/usr/bin/env python3
"""Проба слоя копии для реестров-данных (scripts/lib/copy_layer.py).

Раскладка пакета перезаписывает harness/config/<реестр>.yaml целиком, и записи копии
в нём гибнут (sample-11 19.12.2026: журналы копии стёрты, гейт реестр_журналов
красный, 32 находки). Своё копия держит в <COPY_LAYER_DIR>/<реестр>.local.yaml;
проба доказывает, что этот слой видят загрузчик, судья журналов и events.py,
что слияние идёт по id из раздела «реестры» copy-layer.yaml, а битый слой
громок и не роняет читателя.

Стенд — свой временный каталог: слой через дверь HARNESS_COPY_LAYER_DIR, реестр
журналов через HARNESS_JOURNALS, конфиг через HARNESS_CONF. /etc не трогается.

Прогон (только фоном):
    python3 scripts/test_copy_layer.py
"""
import json
import os
import subprocess
import sys
import tempfile
import textwrap
from pathlib import Path

import yaml

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE / "lib"))
import config  # noqa: E402
from stand import git_with  # noqa: E402

ROOT = config.корень_дерева(__file__)
CONFIG = ROOT / "harness" / "config"
GATE = HERE / "check-event-writers.py"
TIMEOUT = 300
FAILS = []


def check(cond, what):
    print(("ok   " if cond else "FAIL ") + what)
    if not cond:
        FAILS.append(what)


def write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(textwrap.dedent(text), encoding="utf-8")
    return path


def env_for(stand: Path, **extra) -> dict:
    env = {k: v for k, v in os.environ.items() if k not in ("HARNESS_SELFTEST", "HARNESS_COPY_LAYER_DIR")}
    # Конфиг стенда без COPY_LAYER_DIR: иначе ключ установки подмешал бы боевой слой.
    env.update(HARNESS_CONF=str(write(stand / "harness.conf", 'PROJECT_NAME="probe"\n')),
               PYTHONDONTWRITEBYTECODE="1", **extra)
    return env


def run(cmd, env) -> tuple[int, str]:
    p = subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=TIMEOUT, stdin=subprocess.DEVNULL)
    return p.returncode, p.stdout + p.stderr


def py(code: str, env) -> tuple[int, str]:
    return run([sys.executable, "-c", f"import sys; sys.path.insert(0, {str(HERE / 'lib')!r})\n" + code], env)


def make_gate_stand(stand: Path) -> tuple[Path, Path]:
    """Корень с писателем пакета и писателем копии; реестр пакета знает только первый."""
    root = stand / "root"
    write(root / "harness" / "config" / ".keep", "")
    write(root / "scripts" / "pkg_writer.py", 'events.emit("pkg_writer", "x", journal="pkg-journal")\n')
    write(root / "scripts" / "own_writer.py", 'events.emit("own_writer", "x", journal="copy-own")\n')
    registry = write(stand / "journals.yaml", """\
        journals:
          pkg-journal:
            file: pkg-journal.jsonl
            writers: [scripts/pkg_writer.py]
        """)
    return root, registry


def probe_gate_sees_layer(stand: Path):
    # Поломка, что оставит зелёной: судья читает слой, но не по ключу journals (скажем, только
    # private_journals) — тогда «без слоя» и «со слоем» оба красные, и вторая проверка поймает.
    root, registry = make_gate_stand(stand)
    layer = stand / "layer"
    write(layer / "journals.local.yaml", """\
        journals:
          copy-own:
            file: copy-own.jsonl
            writers: [scripts/own_writer.py]
        """)
    cmd = [sys.executable, str(GATE), "--root", str(root), "--registry"]
    rc, out = run(cmd, env_for(stand, HARNESS_JOURNALS=str(registry), HARNESS_COPY_LAYER_DIR=str(stand / "empty")))
    check(rc == 1 and "copy-own" in out, f"без слоя журнал копии красный (rc={rc}): {out.strip().splitlines()[-1:]}")
    rc, out = run(cmd, env_for(stand, HARNESS_JOURNALS=str(registry), HARNESS_COPY_LAYER_DIR=str(layer)))
    check(rc == 0 and "журналов в реестре 2" in out, f"со слоем судья журналов видит журнал копии (rc={rc}): "
          f"{out.strip().splitlines()[-2:]}")


def probe_events_sees_layer(stand: Path):
    # Поломка, что оставит зелёной: events.load_registry читает слой, а вернуть забывает
    # приоритет копии — ловит сравнение поля file заменённой записи.
    _, registry = make_gate_stand(stand)
    layer = write(stand / "layer-ev" / "journals.local.yaml", """\
        journals:
          copy-own: {file: copy-own.jsonl, writers: none, why: проба}
          pkg-journal: {file: replaced.jsonl, writers: none, why: проба}
        """).parent
    rc, out = py("import events, json\nj = events.load_registry()['journals']\n"
                 "print(sorted(j), j['pkg-journal']['file'])",
                 env_for(stand, HARNESS_JOURNALS=str(registry), HARNESS_COPY_LAYER_DIR=str(layer)))
    check(rc == 0 and "['copy-own', 'pkg-journal'] replaced.jsonl" in out,
          f"events.load_registry: запись слоя добавлена и заменяет пакетную по ключу: {out.strip()[-200:]}")


def probe_merge_by_id(stand: Path):
    # Поломка, что оставит зелёной: слияние списка по id дописывает, а не заменяет —
    # ловит точный список (три записи, заменённая на своём месте, новая в конце).
    layer = write(stand / "layer-id" / "journals.local.yaml", """\
        private_journals:
          - {name: secret, file: other.jsonl, why: копия}
          - {name: own-private, file: own.jsonl, why: копия}
        """).parent
    code = ("import copy_layer\n"
            "doc = {'private_journals': [{'name': 'secret', 'file': 's.jsonl'}, {'name': 'b', 'file': 'b.jsonl'}],"
            " 'legacy_writers': [], 'digest_keys': ['sha256']}\n"
            "m = copy_layer.with_layer('journals', doc)\n"
            "print([(e['name'], e['file']) for e in m['private_journals']], len(m['legacy_writers']), m['digest_keys'])\n"
            "print('package-untouched', doc['private_journals'][0]['file'])")
    rc, out = py(code, env_for(stand, HARNESS_COPY_LAYER_DIR=str(layer)))
    check(rc == 0 and "[('secret', 'other.jsonl'), ('b', 'b.jsonl'), ('own-private', 'own.jsonl')] 0 ['sha256']" in out
          and "package-untouched s.jsonl" in out, f"слияние по id: замена на месте, новое в конец: {out.strip()[-300:]}")


def probe_real_package_registry(stand: Path):
    # Поломка, что оставит зелёной: load_registry читает не файл пакета, а только слой —
    # ловит счёт журналов пакета (+1, а не 1).
    layer = write(stand / "layer-real" / "journals.local.yaml",
                  "journals:\n  copy-real-probe: {file: copy-real-probe.jsonl, writers: none, why: проба}\n").parent
    package = len(yaml.safe_load((CONFIG / "journals.yaml").read_text(encoding="utf-8"))["journals"])
    rc, out = py("import copy_layer\nprint('count', len(copy_layer.load_registry('journals')['journals']))",
                 env_for(stand, HARNESS_COPY_LAYER_DIR=str(layer)))
    check(rc == 0 and f"count {package + 1}" in out, f"load_registry: реестр пакета ({package}) + запись слоя: {out.strip()}")


def probe_bad_layer_is_loud(stand: Path):
    # Поломка, что оставит зелёной: битый слой глотается молча — ловит пустой stderr;
    # битый слой роняет читателя — ловит rc и счёт записей пакета.
    cases = {
        "битый YAML": "journals: [unclosed\n",
        "раздел не объявлен": "journalz:\n  x: {file: x.jsonl}\n",
        "запись списка без id": "private_journals:\n  - {file: x.jsonl}\n",
        "словарь вместо списка": "private_journals:\n  x: {file: x.jsonl}\n",
        "слой не словарь": "- a\n- b\n",
    }
    for what, text in cases.items():
        layer = write(stand / f"bad-{len(what)}-{abs(hash(what))}" / "journals.local.yaml", text).parent
        code = ("import copy_layer\n"
                "m = copy_layer.with_layer('journals', {'journals': {'a': {'file': 'a.jsonl'}}, 'private_journals': []})\n"
                "print('merged', sorted(m['journals']), len(m['private_journals']))")
        p = subprocess.run([sys.executable, "-c", f"import sys; sys.path.insert(0, {str(HERE / 'lib')!r})\n" + code],
                           env=env_for(stand, HARNESS_COPY_LAYER_DIR=str(layer)), capture_output=True, text=True,
                           timeout=TIMEOUT, stdin=subprocess.DEVNULL)
        check(p.returncode == 0 and "merged ['a'] 0" in p.stdout and str(layer) in p.stderr
              and "без слоя" in p.stderr, f"плохой слой ({what}) — громко в stderr и реестр пакета: "
              f"rc={p.returncode} stderr={p.stderr.strip()[-160:]!r}")


def probe_selftest_without_door(stand: Path):
    # Поломка, что оставит зелёной: под HARNESS_SELFTEST слой берётся из ключа конфига —
    # стенд с образцом harness.conf подмешал бы боевой слой машины.
    layer = write(stand / "layer-st" / "journals.local.yaml", "journals:\n  st: {file: st.jsonl}\n").parent
    conf = write(stand / "conf-st" / "harness.conf", f'COPY_LAYER_DIR="{layer}"\n')
    code = "import copy_layer\nprint('keys', sorted(copy_layer.with_layer('journals', {'journals': {}})['journals']))"
    env = env_for(stand)
    env["HARNESS_CONF"] = str(conf)
    rc, out = py(code, env)
    check("keys ['st']" in out, f"ключ COPY_LAYER_DIR harness.conf ведёт к слою: {out.strip()}")
    rc, out = py(code, dict(env, HARNESS_SELFTEST="1"))
    check("keys []" in out, f"под HARNESS_SELFTEST без двери слой не читается: {out.strip()}")
    rc, out = py(code, dict(env, HARNESS_SELFTEST="1", HARNESS_COPY_LAYER_DIR=str(layer)))
    check("keys ['st']" in out, f"под HARNESS_SELFTEST с дверью слой читается: {out.strip()}")


def probe_spec_section(stand: Path):
    # Поломка, что оставит зелёной: разбор раздела не судит ключ против файла пакета — ловит
    # испорченный раздел (ключ, которого нет в реестре); пустой раздел — ловит счёт реестров.
    rc, out = py("import copy_layer\nprint('claims', copy_layer.check_specs())\nprint('names', copy_layer.registry_names())",
                 env_for(stand))
    check(rc == 0 and "claims []" in out, f"раздел «реестры» copy-layer.yaml сходится с реестрами пакета: {out.strip()[-300:]}")
    for name in ("journals", "retention", "stack", "owner-senders", "mechanisms", "consent-kinds", "secret-doors", "signals"):
        check(f"'{name}'" in out, f"раздел «реестры» объявляет {name}")
    bad = write(stand / "bad-spec.yaml", """\
        места: []
        реестры:
          - имя: journals
            разделы:
              - ключ: no_such_key
              - ключ: private_journals
          - имя: no-such-registry
            разделы: [{ключ: x}]
          - имя: stack
        """)
    rc, out = py(f"import copy_layer\nfor c in copy_layer.check_specs({str(bad)!r}): print('claim', c)", env_for(stand))
    for word in ("no_such_key", "private_journals", "no-such-registry", "stack"):
        check(f"claim" in out and word in out, f"испорченный раздел назван ({word}): {out.strip()[-400:]}")
    rc, out = py("import copy_layer\ntry:\n  copy_layer.load_registry('no-such-registry')\n"
                 "except copy_layer.CopyLayerError as e: print('error', e)", env_for(stand))
    check("error" in out and "no-such-registry" in out, f"незнакомый реестр — понятная ошибка: {out.strip()[-200:]}")


def probe_carriers(stand: Path):
    # Поломка, что оставит зелёной: ключ есть, а место в copy-layer.yaml не названо — сторож
    # файлов пакета не скажет копии, где её слой. Проба судит обе строки.
    conf = (CONFIG / "harness.conf").read_text(encoding="utf-8")
    check('COPY_LAYER_DIR="/etc/harness/agent"' in conf, "ключ COPY_LAYER_DIR в harness.conf")
    places = yaml.safe_load((CONFIG / "copy-layer.yaml").read_text(encoding="utf-8"))["места"]
    check(any("COPY_LAYER_DIR" in p["место"] and not p.get("маска") for p in places),
          "место «файлы <реестр>.local.yaml ключа COPY_LAYER_DIR» в copy-layer.yaml")


def probe_retention_reader(stand: Path):
    # Поломка, что оставит зелёной: судья удержания читает слой, но запись с маской пакета
    # дописывает рядом, а не заменяет — тогда потолок 0 из слоя не судится, ловит «ПЕРЕПОЛНЕН».
    logs = stand / "logs"
    write(logs / "c2w2a-own.zzz", "x")
    write(logs / "обновление-проба", "x" * 200_000)
    layer = write(stand / "layer-ret" / "retention.local.yaml", """\
        пути:
          - {маска: "c2w2a-own.*", хозяин: проба-копии, уборщик: нет, потолок_мб: 10, срок_дней: 0}
          - {маска: "обновление-*", хозяин: проба-копии, уборщик: "true", потолок_мб: 0, срок_дней: 0}
        """).parent
    cmd = [sys.executable, str(HERE / "check-retention.py"), "--подробно"]
    rc, out = run(cmd, env_for(stand, LOG_DIR=str(logs), HARNESS_COPY_LAYER_DIR=str(stand / "empty")))
    check("c2w2a-own.zzz" in out, f"retention без слоя: файл копии без хозяина (rc={rc}): {out.strip()[-200:]}")
    rc, out = run(cmd, env_for(stand, LOG_DIR=str(logs), HARNESS_COPY_LAYER_DIR=str(layer)))
    check("c2w2a-own.zzz" not in out and "обновление-*: 0.2 МБ при потолке 0 МБ · хозяин: проба-копии" in out
          and rc == 1, f"check-retention: маска слоя видна, та же маска заменяет пакетную (rc={rc}): {out.strip()[-300:]}")


def probe_stack_readers(stand: Path):
    # Поломка, что оставит зелёной: один из двух читателей реестра стека (гейт или замер)
    # читает слой, другой нет — проба судит обоих; замена по «имя» — по полю риск.
    layer = write(stand / "layer-stack" / "stack.local.yaml", """\
        части:
          - {имя: claude-code, чьё: харнес, свежая: {источник: npm, пакет: x}, риск: c2w2a-replaced}
          - {имя: c2w2a-probe-part, чьё: харнес, свежая: {источник: npm, пакет: c2w2a-probe-part}}
        """).parent
    env = env_for(stand, HARNESS_COPY_LAYER_DIR=str(layer))
    rc, out = py("import sys; sys.path.insert(0, %r)\nimport stack_freshness as sf\n" % str(HERE)
                 + f"r = sf.load_registry({str(CONFIG / 'stack.yaml')!r})\n"
                 "names = [p['имя'] for p in r.parts]\n"
                 "print('last', names[-1], 'count', names.count('claude-code'),"
                 " [p.get('риск') for p in r.parts if p['имя'] == 'claude-code'])", env)
    check(rc == 0 and "last c2w2a-probe-part count 1 ['c2w2a-replaced']" in out,
          f"stack_freshness.load_registry: часть слоя дописана, то же имя заменяет пакетную: {out.strip()[-300:]}")
    # Установщик — свой, стенда: каталог пакета у очереди слияния не читается (PermissionError
    # на USTANOVIT.sh 21.12), а проба судит слой, не установщик.
    installer = write(stand / "installer" / "USTANOVIT.sh", "#!/bin/sh\n").parent
    rc, out = run([sys.executable, str(HERE / "check-stack-registry.py")], {**env, "HARNESS_STACK_INSTALLER": str(installer)})
    check("c2w2a-probe-part" in out, f"check-stack-registry судит часть слоя (rc={rc}): {out.strip()[-300:]}")


def probe_owner_senders_readers(stand: Path):
    # Поломка, что оставит зелёной: судья отправителей видит слой, а разборщик сводки нет
    # (или наоборот) — проба судит обоих; замена — запись файла в model_task целиком.
    layer = write(stand / "layer-os" / "owner-senders.local.yaml", """\
        pryamoj_api:
          scripts/c2w2a-ghost.sh: проба слоя копии
        model_task:
          harness/demons/disk-cleanup.sh:
            - {kind: card, key: "c2w2a:card", why: проба слоя копии}
        """).parent
    env = env_for(stand, HARNESS_COPY_LAYER_DIR=str(layer))
    rc, out = run([sys.executable, str(HERE / "check-owner-senders.py")], env)
    check("scripts/c2w2a-ghost.sh" in out, f"check-owner-senders видит заявку слоя (rc={rc}): {out.strip()[-300:]}")
    rc, out = py("import importlib.util, sys\nsys.path.insert(0, %r)\n" % str(HERE)
                 + f"s = importlib.util.spec_from_file_location('rd', {str(HERE / 'report-digest.py')!r})\n"
                 "m = importlib.util.module_from_spec(s); s.loader.exec_module(m)\n"
                 "exact, _ = m.load_tables()[2]\n"
                 "print('card', 'c2w2a:card' in exact, 'pkg', 'disk-cleanup:full' in exact)", env)
    check(rc == 0 and "card True pkg False" in out,
          f"report-digest: ключ-карточка слоя виден, запись файла заменяет пакетную: {out.strip()[-300:]}")


def probe_signals_reader(stand: Path):
    # Поломка, что оставит зелёной: слой читается, но запись без причины тоже пропускает файл, или запись
    # об одном факте закрывает все — ловят второй и третий замеры.
    root = stand / "root"
    # Слова берутся из реестра: вписанные сюда, они сделали бы судьёй саму пробу.
    signals = yaml.safe_load((CONFIG / "signals.yaml").read_text(encoding="utf-8"))["признаки"][:2]
    both = [signal["факт"] for signal in signals]
    write(root / "scripts" / "own_judge.py", "".join(f"print({signal['маркеры'][0]!r})\n" for signal in signals))

    def red(name: str, entry: str) -> list:
        layer = write(stand / name / "signals.local.yaml", f"пересказчики:\n  - {{файл: scripts/own_judge.py, {entry}}}\n")
        _, out = run([sys.executable, str(HERE / "check-signals.py"), "--корень", str(root)],
                     env_for(stand, HARNESS_COPY_LAYER_DIR=str(layer.parent)))
        return [fact for fact in both if f"own_judge.py: судит о факте «{fact}»" in out]
    got = red("both", f"факты: {json.dumps(both, ensure_ascii=False)}, причина: проба")
    check(got == [], f"check-signals: файл копии, вписанный в слой с причиной, не красный: {got}")
    got = red("one", f"факты: {json.dumps(both[:1], ensure_ascii=False)}, причина: проба")
    check(got == both[1:], f"check-signals: запись об одном факте другой не закрывает: {got}")
    got = red("mute", f"факты: {json.dumps(both, ensure_ascii=False)}")
    check(got == both, f"check-signals: запись слоя без причины не действует: {got}")


# Дом — /dev/null: настройки и список игнора машины не читаются.
STAND_ENV = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
STAND_ENV.update(HOME=os.devnull, GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull)
git = git_with(config=("user.name=proba", "user.email=proba@stand", "core.hooksPath=/dev/null"),
               env=STAND_ENV, inherit_env=False, timeout=60)


def make_repo(repo: Path, files: dict) -> Path:
    for rel, text in files.items():
        write(repo / rel, text)
    git(repo, "init", "-q")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "stand")
    return repo


def probe_protected_ids(stand: Path):
    # Поломка, что оставит зелёной: отказ только у замены первой записи — судится весь перечень
    # «неизменны» из данных, у каждого реестра, где он есть; пустой перечень — провал.
    spec = yaml.safe_load((CONFIG / "copy-layer.yaml").read_text(encoding="utf-8"))["реестры"]
    # «только_новые» — перечнем служат записи самого пакета; их полный суд — случай registries test_live_config.py.
    fixed = [(e["имя"], s["ключ"], s["id"], value) for e in spec for s in e["разделы"]
             for value in s.get("неизменны") or []]
    check(any(value == "inbox/секреты/*" for *_, value in fixed), f"срок секретов канала защищён от слоя: {fixed}")
    for number, (name, key, id_field, value) in enumerate(fixed):
        layer = stand / f"fixed-{number}"
        write(layer / f"{name}.local.yaml", yaml.safe_dump({key: [{id_field: value, "срок_дней": 0}]}, allow_unicode=True))
        rc, out = py(f"import copy_layer\nd = copy_layer.load_registry({name!r})\n"
                     f"print('own', any(r.get('срок_дней') == 0 and len(r) == 2 for r in d[{key!r}]))",
                     env_for(stand, HARNESS_COPY_LAYER_DIR=str(layer)))
        check("own False" in out and "без слоя" in out, f"{name}: запись «{value}» слой не заменяет, отказ громкий: {out[-200:]}")


def probe_cleanup_term(stand: Path):
    # Поломка, что оставит зелёной: демон читает срок мимо слоя — ловит 77 из слоя; срок секретов
    # канала слой не меняет — ловит второй замер.
    text = (ROOT / "harness/demons/disk-cleanup.sh").read_text(encoding="utf-8")
    start = text.index("srok_iz_retention() {")
    function = text[start:text.index("\n}", start) + 2]
    package = {r["маска"]: r["срок_дней"] for r in yaml.safe_load((CONFIG / "retention.yaml").read_text(encoding="utf-8"))["пути"]}
    layer = write(stand / "layer-term" / "retention.local.yaml",
                  'пути:\n  - {маска: "*.log", хозяин: проба, уборщик: нет, потолок_мб: 5, срок_дней: 77}\n').parent
    script = (f'HERE={HERE.parent}/harness/demons\nRETENTION="{CONFIG}/retention.yaml"\n'
              f'RETENTION_READER="{HERE}/check-retention.py"\n{function}\n'
              "echo \"log=$(srok_iz_retention '*.log') key=$(srok_iz_retention 'inbox/секреты/*')\"")
    for folder, days in ((stand / "empty", package["*.log"]), (layer, 77)):
        _, out = run(["bash", "-c", script], env_for(stand, HARNESS_COPY_LAYER_DIR=str(folder)))
        check(f"log={days} key={package['inbox/секреты/*']}" in out, f"уборка берёт срок {days} из реестра со слоем: {out.strip()[-200:]}")


CARRY_BASE = "journals:\n  pkg: {file: pkg.jsonl, writers: none, why: пакет}\nprivate_journals:\n  - {name: p, file: p.jsonl}\nлимит: 1\n"


def make_unreadable_layers(stand: Path) -> dict:
    """{порча: (каталог слоя journals, слово причины)} — беды чтения, а не формы разделов."""
    huge = "journals:\n  big: {file: big.jsonl}\n" + "# заполнение\n" * 60_000
    texts = {
        "не UTF-8": ("journals:\n  x: {file: журнал.jsonl}\n".encode("cp1251"), "UnicodeDecodeError"),
        "id списком": (b"private_journals:\n  - {name: [a, b], file: x.jsonl}\n", "TypeError"),
        "ключи разделов разных типов": (b"1: {}\nx: {}\n", "TypeError"),
        "дата вне календаря": (b"journals:\n  x: {file: x.jsonl, since: 2026-13-45}\n", "ValueError"),
        "больше предела": (huge.encode("utf-8"), "больше предела"),
    }
    layers = {}
    for number, (what, (raw, reason)) in enumerate(texts.items()):
        path = stand / f"unreadable-{number}" / "journals.local.yaml"
        path.parent.mkdir(parents=True)
        path.write_bytes(raw)
        layers[what] = (path.parent, reason)
    fifo = stand / "unreadable-fifo" / "journals.local.yaml"
    fifo.parent.mkdir(parents=True)
    os.mkfifo(fifo)
    layers["канал FIFO"] = (fifo.parent, "не обычный файл")
    return layers


def probe_unreadable_layer(stand: Path):
    # Поломка, что оставит зелёной: исключение чтения роняет читателя (кнопка согласия не уходит) —
    # ловит rc; молчание — ловит слово причины; запись битого слоя принята — ловит состав реестра.
    # FIFO без писателя вешает open(): предел короче общего, зависание — провал, а не срыв пробы.
    own = CARRY_BASE.replace("private_journals:\n", "  mine: {file: mine.jsonl}\nprivate_journals:\n")
    write(stand / "own.txt", own)
    write(stand / "base.txt", CARRY_BASE)
    load = ("import copy_layer\n"
            "m = copy_layer.with_layer('journals', {'journals': {'a': {'file': 'a.jsonl'}}, 'private_journals': []})\n"
            "print('merged', sorted(m['journals']), len(m['private_journals']))")
    move = ("import copy_layer\nfrom pathlib import Path\n"
            "try:\n"
            f"  print('carried', copy_layer.carry('journals', Path({str(stand / 'own.txt')!r}).read_text(),"
            f" Path({str(stand / 'base.txt')!r}).read_text()))\n"
            "except copy_layer.CopyLayerError as e: print('refused', e)")

    def attempt(code: str, folder: Path) -> tuple[int, str]:
        cmd = [sys.executable, "-c", f"import sys; sys.path.insert(0, {str(HERE / 'lib')!r})\n" + code]
        try:
            p = subprocess.run(cmd, env=env_for(stand, HARNESS_COPY_LAYER_DIR=str(folder)), capture_output=True,
                               text=True, timeout=60, stdin=subprocess.DEVNULL)
        except subprocess.TimeoutExpired:
            return -1, "завис"
        return p.returncode, p.stdout + p.stderr

    for what, (folder, reason) in make_unreadable_layers(stand).items():
        path = folder / "journals.local.yaml"
        code, out = attempt(load, folder)
        check(code == 0 and "merged ['a'] 0" in out and str(path) in out and "без слоя" in out and reason in out,
              f"нечитаемый слой ({what}) — реестр пакета и причина в stderr: rc={code} {out.strip()[-200:]!r}")
        before = path.read_bytes() if path.is_file() else None
        code, out = attempt(move, folder)
        after = path.read_bytes() if path.is_file() else None
        check(code == 0 and "refused" in out and reason in out and before == after,
              f"перенос в нечитаемый слой ({what}) — отказ с причиной, слой цел: rc={code} {out.strip()[-200:]!r}")


def probe_costly_layer(stand: Path):
    # Поломка, что оставит зелёной: отказ приходит, но после долгого разбора — ловит секунда
    # процессора на само чтение (импорт не в счёт); предел занижен — ловит слой глубины 32.
    laughs = "journals:\n  a0: &a0 {file: x.jsonl}\n" + "".join(
        f"  a{i}: &a{i} {{<<: [{', '.join([f'*a{i - 1}'] * 8)}]}}\n" for i in range(1, 9))
    # Раздел, запись и сам слой — три уровня сверх скобок значения.
    nested = lambda n: f"journals:\n  own: {{file: x.jsonl, v: {'[' * n}{']' * n}}}\n"  # noqa: E731
    cases = {
        "20 000 скобок": ("journals: " + "[" * 20_000 + "]" * 20_000 + "\n", "вложенность больше предела"),
        "100 000 скобок": ("journals: " + "[" * 100_000 + "]" * 100_000 + "\n", "вложенность больше предела"),
        "вложенность отступами": ("journals:\n" + "".join(" " * i + "a:\n" for i in range(1, 200)), "вложенность больше предела"),
        "33 уровня": (nested(30), "вложенность больше предела"),
        "раздувание ссылками": (laughs, "ссылка *a0"),
        "число через двоеточия": ("journals:\n  own: {file: x.jsonl, n: 1" + ":1" * 100_000 + "}\n", "двоеточий"),
        "32 уровня": (nested(29), None),
    }
    code = ("import time, copy_layer\nstart = time.process_time()\n"
            "m = copy_layer.with_layer('journals', {'journals': {'a': {'file': 'a.jsonl'}}, 'private_journals': []})\n"
            "print('merged', sorted(m['journals']), 'быстро' if time.process_time() - start < 1 else 'долго')")
    for number, (what, (text, reason)) in enumerate(cases.items()):
        path = write(stand / f"costly-{number}" / "journals.local.yaml", text)
        cmd = [sys.executable, "-c", f"import sys; sys.path.insert(0, {str(HERE / 'lib')!r})\n" + code]
        try:
            p = subprocess.run(cmd, env=env_for(stand, HARNESS_COPY_LAYER_DIR=str(path.parent)), capture_output=True,
                               text=True, timeout=30, stdin=subprocess.DEVNULL)
            rc, out = p.returncode, p.stdout + p.stderr
        except subprocess.TimeoutExpired:
            rc, out = -1, "завис"
        if reason:
            good = "merged ['a'] быстро" in out and reason in out and "без слоя" in out
        else:
            good = "merged ['a', 'own'] быстро" in out and "без слоя" not in out
        check(rc == 0 and good, f"дорогой слой ({what}): rc={rc} {out.strip()[-160:]!r}")
    # Запись с якорем в файле пакета: слой со ссылкой не прочёлся бы, перенос обязан отказать.
    own = CARRY_BASE.replace("private_journals:\n", "  one: {file: o.jsonl, w: &w [a]}\n  two: {file: t.jsonl, w: *w}\nprivate_journals:\n")
    out = carry(stand, "journals", own, CARRY_BASE, stand / "layer-alias")
    check("refused" in out and "ссылка" in out and not (stand / "layer-alias").exists(),
          f"перенос не пишет слой, который не прочтётся: {out[-200:]}")


def probe_carry_keeps_limit(stand: Path):
    # Поломка, что оставит зелёной: перенос раздувает слой сверх предела чтения и отпускает файл
    # пакета — записи копии пропали бы целиком. Ловит отказ и нетронутый прежний слой.
    import copy_layer
    text = "journals:\n  old: {file: old.jsonl}\n"
    text += "#" * (copy_layer.LAYER_LIMIT - len(text) - 10) + "\n"
    path = write(stand / "layer" / "journals.local.yaml", text)
    own = CARRY_BASE.replace("private_journals:\n", "  mine: {file: mine.jsonl}\nprivate_journals:\n")
    out = carry(stand, "journals", own, CARRY_BASE, path.parent)
    check("refused" in out and "больше предела" in out and path.read_text(encoding="utf-8") == text,
          f"перенос не раздувает слой сверх предела чтения: {out[-200:]}")


def carry(stand: Path, name: str, own: str, base: str, layer: Path) -> str:
    write(stand / "own.txt", own)
    write(stand / "base.txt", base)
    code = ("import copy_layer\nfrom pathlib import Path\n"
            "try:\n"
            f"  print('carried', copy_layer.carry({name!r}, Path({str(stand / 'own.txt')!r}).read_text(),"
            f" Path({str(stand / 'base.txt')!r}).read_text()))\n"
            "except copy_layer.CopyLayerError as e: print('refused', e)")
    return py(code, env_for(stand, HARNESS_COPY_LAYER_DIR=str(layer),
                            HARNESS_PROCESS_LIBRARY_LOCAL=str(layer / "process-library.local.json")))[1]


def probe_carry(stand: Path):
    # Поломка, что оставит зелёной: перенос пишет файл слоя заново и стирает комментарии и записи
    # копии — ловит сравнение прежнего текста слоя; правка записи ПАКЕТА не своя запись — ловит (.., False).
    own = CARRY_BASE.replace("private_journals:\n", "  mine: {file: mine.jsonl, writers: none, why: своё}\nprivate_journals:\n"
                             "  - {name: own, file: own.jsonl}\n")
    layer = stand / "layer-new"
    out = carry(stand, "journals", own, CARRY_BASE, layer)
    path = layer / "journals.local.yaml"
    got = yaml.safe_load(path.read_text(encoding="utf-8")) if path.is_file() else None
    check("carried (['mine', 'own'], True)" in out, f"перенос: свои записи обоих разделов, файл пакета можно класть: {out[-300:]}")
    check(got == {"journals": {"mine": {"file": "mine.jsonl", "writers": "none", "why": "своё"}},
                  "private_journals": [{"name": "own", "file": "own.jsonl"}]}, f"слой несёт только свои записи: {got}")
    text = path.read_text(encoding="utf-8") if path.is_file() else ""
    carry(stand, "journals", own, CARRY_BASE, layer)
    check(bool(text) and path.read_text(encoding="utf-8") == text, "повторный перенос слой не меняет")

    kept = write(stand / "layer-old" / "journals.local.yaml",
                 "# слово копии\njournals:\n    mine: {file: other.jsonl}   # своё\n    old: {file: old.jsonl}\n")
    own_two = own.replace("  mine:", "  second: {file: second.jsonl}\n  mine:")
    out = carry(stand, "journals", own_two, CARRY_BASE, kept.parent)
    got = yaml.safe_load(kept.read_text(encoding="utf-8"))
    check("# слово копии" in kept.read_text(encoding="utf-8") and "# своё" in kept.read_text(encoding="utf-8")
          and got["journals"].get("mine") == {"file": "other.jsonl"} and set(got["journals"]) == {"mine", "old", "second"},
          f"прежний слой: комментарии целы, запись слоя старше, новая дописана: {got} {out[-200:]}")

    for what, changed in (("правка записи пакета", own.replace("pkg.jsonl", "edited.jsonl")),
                          ("правка необъявленного поля", own.replace("лимит: 1", "лимит: 9")),
                          ("снятая запись пакета", own.replace("  - {name: p, file: p.jsonl}\n", ""))):
        out = carry(stand, "journals", changed, CARRY_BASE, stand / f"layer-{len(what)}")
        check("'mine'" in out and "False)" in out, f"{what}: свои записи в слое, но файл копии не отпущен: {out[-200:]}")
    out = carry(stand, "journals", CARRY_BASE + "# заметка\n", CARRY_BASE, stand / "layer-none")
    check("carried ([], False)" in out and not (stand / "layer-none").exists(), f"своих записей нет — слой не заводится: {out[-200:]}")
    broken = write(stand / "layer-broken" / "journals.local.yaml", "journals: [unclosed\n")
    out = carry(stand, "journals", own, CARRY_BASE, broken.parent)
    check("refused" in out and broken.read_text(encoding="utf-8") == "journals: [unclosed\n", f"битый слой не переписан: {out[-200:]}")


def probe_carry_mechanisms(stand: Path):
    # Один носитель паспортов: перенос пишет туда, откуда читают судьи (process_library.local_mechanisms).
    base = "механизмы:\n- {файл: scripts/a.py, роль: пакет}\n"
    layer = stand / "layer-mech"
    write(layer / "process-library.local.json", '{"процессы": [{"id": "own"}]}')
    out = carry(stand, "mechanisms", base + "- {файл: scripts/scenes-guard.py, роль: своё, заведён: 2026-12-10}\n",
                base, layer)
    env = env_for(stand, HARNESS_COPY_LAYER_DIR=str(layer), HARNESS_PROCESS_LIBRARY_LOCAL=str(layer / "process-library.local.json"))
    _, seen = py("import process_library, copy_layer\nprint('judges', [m['файл'] for m in process_library.local_mechanisms()])\n"
                 "print('loader', copy_layer.load_registry('mechanisms')['механизмы'][-1]['файл'])\n"
                 "print('processes', process_library.layer_records(__import__('json').load(open(process_library.local_layer_path()))))", env)
    check("judges ['scripts/scenes-guard.py']" in seen and "loader scripts/scenes-guard.py" in seen
          and "processes [{'id': 'own'}]" in seen, f"паспорт копии переехал в слой процессов, записи процессов целы: {out[-200:]} {seen[-300:]}")
    check(not (layer / "mechanisms.local.yaml").exists(), "второго носителя паспортов нет")


UPDATE_HEAD = ("import importlib.util, sys\nfrom pathlib import Path\n"
               f"s = importlib.util.spec_from_file_location('u', {str(HERE / 'update.py')!r})\n"
               "u = importlib.util.module_from_spec(s); s.loader.exec_module(u)\n")


def probe_update_moves_records(stand: Path):
    # Поломка, что оставит зелёной: перенос берёт за «прежнюю сборку» новый пакет и уносит в слой
    # снятую пакетом запись — ловит gone, которой нет в новой версии.
    rel = "harness/config/journals.yaml"
    old = "journals:\n  pkg: {file: pkg.jsonl}\n  gone: {file: gone.jsonl}\n"
    package = make_repo(stand / "package", {rel: old})
    base = git(package, "rev-parse", "HEAD")
    blob = git(package, "rev-parse", f"HEAD:{rel}")
    write(package / rel, "journals:\n  pkg: {file: pkg.jsonl}\n  fresh: {file: fresh.jsonl}\n")
    git(package, "commit", "-qam", "new")
    project = stand / "project"
    write(project / rel, old + "  mine: {file: mine.jsonl}\n")
    write(project / ".layout-manifest", f"# layout-manifest 2\n# пакет {base}\n{blob}\tconfig\t{rel}\n# оставлено\n")
    layer = stand / "layer-up"
    env = env_for(stand, HARNESS_COPY_LAYER_DIR=str(layer), LOG_DIR=str(stand / "logs"))
    rc, out = py(UPDATE_HEAD + f"u.пакет = lambda: Path({str(package)!r})\n"
                 f"print('carried', u.carry_project_records(Path({str(project)!r})))", env)
    got = layer / "journals.local.yaml"
    check(f"carried ['{rel}']" in out, f"раскладке назван файл, чьё своё уже в слое: {out[-300:]}")
    check(got.is_file() and list(yaml.safe_load(got.read_text(encoding="utf-8"))["journals"]) == ["mine"],
          "в слой ушла только своя запись, снятая пакетом — нет")
    check("mine" in (project / rel).read_text(encoding="utf-8"), "файл проекта до раскладки не тронут: откат вернёт его")

    own = make_repo(stand / "own-package", {rel: old})
    base = git(own, "rev-parse", "HEAD")
    write(own / rel, old + "  bought: {file: bought.jsonl}\n")
    rc, out = py(UPDATE_HEAD + f"print('carried', u.carry_package_records(Path({str(own)!r}), {base!r}))", env)
    check(f"carried ['{rel}']" in out and got.is_file()
          and set(yaml.safe_load(got.read_text(encoding="utf-8"))["journals"]) == {"mine", "bought"},
          f"своя запись из хранилища пакета — в том же слое: {out[-300:]}")


READER_BODY = '#!/bin/bash\nexec cat "$1" >/dev/null\n'


def probe_secret_doors(stand: Path):
    # Поломка, что оставит зелёной: объявленный каталог пускает и незакоммиченный скрипт —
    # ловит случай «правлен»; негодные каталоги слоя судятся перечнем.
    import secret_read
    stand.mkdir(parents=True, exist_ok=True)
    secrets = stand / "keys"
    secrets.mkdir()
    (secrets / "x").write_text("пустышка", encoding="utf-8")
    project = make_repo(stand / "project", {"crm/sync.sh": READER_BODY, "crm-extra/sync.sh": READER_BODY,
                                            ".tasks/sync.sh": READER_BODY})
    write(project / "crm/fresh.sh", READER_BODY)
    (project / "root").symlink_to("/")

    def verdict(command: str, dirs: tuple) -> bool:
        return secret_read.bash_denial(command, [], str(secrets), str(project), str(project),
                                       own_dirs=lambda: dirs) is None

    run_sync = f"bash crm/sync.sh {secrets}/x"
    check(not verdict(run_sync, ()), "без слоя скрипт продукта секрет не читает")
    check(verdict(run_sync, ("crm",)), "каталог продукта объявлен: закоммиченный скрипт пущен")
    check(not verdict(f"bash crm/fresh.sh {secrets}/x", ("crm",)), "незакоммиченный скрипт объявленного каталога — отказ")
    check(not verdict(f"bash crm-extra/sync.sh {secrets}/x", ("crm",)), "сосед с общим началом имени — отказ")
    check(not verdict(f"cat {secrets}/x", ("crm",)), "прямое чтение секрета при слое — отказ")
    check(not verdict(f"bash {secrets}/x", ("crm", str(secrets))), "файл в самих секретах механизмом не становится")
    write(project / "crm/sync.sh", READER_BODY + "# правка\n")
    check(not verdict(run_sync, ("crm",)), "правленый скрипт объявленного каталога — отказ")
    git(project, "checkout", "-q", "--", "crm/sync.sh")
    for bad in ("", ".", "/", "..", "crm/..", "../project/crm", "*", str(project / "crm"), ".tasks", "root", None, 7):
        check(not verdict(run_sync, (bad,)) and not verdict(f"bash .tasks/sync.sh {secrets}/x", (bad,)),
              f"негодный каталог слоя {bad!r} двери не открывает")

    layer = write(stand / "layer-sec" / "secret-doors.local.yaml", "каталоги:\n  - {путь: crm, зачем: проба}\n").parent
    code = (f"sys.path.insert(0, {str(HERE / 'hooks')!r})\nimport guard_bash\nprint('dirs', guard_bash.own_secret_dirs())")
    _, out = py(code, env_for(stand, HARNESS_COPY_LAYER_DIR=str(layer)))
    check("dirs ('crm',)" in out, f"сторож команд берёт каталоги из слоя: {out[-300:]}")
    _, out = py(code, env_for(stand, HARNESS_COPY_LAYER_DIR=str(stand / "empty")))
    check("dirs ()" in out, f"слоя нет — своих каталогов нет: {out[-300:]}")


OWN_KIND = ("  - {имя: возврат-денег, описание: Вернуть деньги покупателю, предмет: 'заказ [0-9]+', отзыв: 'возврат|деньг',\n"
            "     журнал: product-refunds, срок_мин: 30}\n")


def probe_consent_kinds(stand: Path):
    # Поломка, что оставит зелёной: вид копии открывается, но не гасится действием или словом
    # владельца, либо слой подменяет вид харнеса, — ловит каждый случай своей строкой.
    import datetime
    import importlib.util
    import json
    import consent_buttons
    import owner_word
    spec = importlib.util.spec_from_file_location("ask_consent", HERE / "ask-consent.py")
    ask = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(ask)
    layer = stand / "layer-consent"
    path = write(layer / "consent-kinds.local.yaml", "виды:\n" + OWN_KIND)
    keys = {"COPY_LAYER_DIR": str(layer)}
    logs = stand / "logs"
    logs.mkdir(parents=True)
    goal, now = "заказ 17", datetime.datetime.now().astimezone()

    def row(journal: str, ago: int, event: str, **data) -> None:
        with open(logs / journal, "a", encoding="utf-8") as fh:
            fh.write(json.dumps({"v": 1, "ts": (now - datetime.timedelta(seconds=ago)).isoformat(timespec="seconds"),
                                 "src": "проба", "event": event, "outcome": "ok", "data": data}, ensure_ascii=False) + "\n")

    def press(kind: str, target: str, ago: int) -> None:
        row("consent-requests.jsonl", ago + 30, "consent.request", nonce=f"n{ago}", вид=kind, цель=target)
        row("consent-buttons.jsonl", ago, "consent.yes", nonce=f"n{ago}", вид=kind, цель=target, message_id=1, from_id=42)

    def opened(kind: str = "возврат-денег", target: str = goal) -> bool:
        holder = owner_word.Носитель(папка=logs, uid=None, паспорт={"TG_CHAT_ID": "42"}, граница=logs, окно_мин=60,
                                     срок_кнопки_мин=15, ручки=keys)
        return owner_word.судить_кнопкой(kind, target, носитель=holder)[0]

    live = owner_word._машинный_конфиг
    owner_word._машинный_конфиг = lambda name: dict(keys) if name == "harness.conf" else {}
    try:
        write(logs / "inbox.jsonl", "")
        check(not opened(), "вид продукта без нажатия закрыт")
        press("возврат-денег", goal, 3600)
        check(not opened(), "«Да» старше срока вида закрыто")
        press("возврат-денег", goal, 600)
        check(opened(), "«Да» на вид продукта открывает дверь")
        check(not opened(target="заказ 18"), "другой предмет закрыт")
        row("product-refunds.jsonl", 300, "refund.done", цель=goal)
        check(not opened(), "действие записано в журнал вида — «Да» погашено")
        press("возврат-денег", goal, 120)
        check(opened(), "новое «Да» открывает снова")
        write(logs / "inbox.jsonl", json.dumps({"ts": now.isoformat(timespec="seconds"), "message_id": "9",
                                                "text": "не делай возврат"}, ensure_ascii=False) + "\n")
        check(not opened(), "слово владельца против возврата закрывает")
        write(logs / "inbox.jsonl", "")

        text = consent_buttons.message_text({"вид": "возврат-денег", "цель": goal, "почему": "брак"}, "", 30)
        check("продукт" in text.lower() and goal in text and "Вернуть деньги" in text, f"кнопка называет продукт, действие и предмет: {text!r}")
        check(ask.предмет_продукта("возврат-денег", goal) == goal, "ask-consent принимает предмет по образцу вида")
        try:
            ask.предмет_продукта("возврат-денег", "заказ 17; ещё что-то")
            check(False, "предмет не по образцу отвергнут")
        except ask.Отказ:
            check(True, "предмет не по образцу отвергнут")
        long_goal = "заказ " + "1" * consent_buttons.VALUE_LIMIT
        try:
            text = consent_buttons.message_text({"вид": "возврат-денег", "цель": long_goal}, "", 30)
            check(False, f"предмет, который не показать целиком, кнопкой не уходит: {text[:80]!r}")
        except consent_buttons.ReadError:
            check(True, "предмет, который не показать целиком, кнопкой не уходит")
        response = json.dumps({"ok": True, "result": {"message_id": 5}})
        check(consent_buttons.record_sent(logs, "n-sent", f"возврат-денег:{goal}", response) is None, "отправка вида продукта записывается")
        check("неизвест" in str(consent_buttons.record_sent(logs, "n-x", "чужой-вид:x", response))
              or "не разобран" in str(consent_buttons.record_sent(logs, "n-x", "чужой-вид:x", response)), "незнакомый вид не записан")
        check(not opened("чужой-вид", "x"), "незнакомый вид закрыт, а не падает")

        # Запреты харнеса слоем не ослабить: виды пакета, негодные записи, испорченный слой.
        check(bool(owner_word.ВИДЫ_СОГЛАСИЯ), "перечень видов харнеса не пуст")
        for kind in owner_word.ВИДЫ_СОГЛАСИЯ:
            path.write_text("виды:\n" + OWN_KIND.replace("возврат-денег", kind).replace("30}", "1440}"), encoding="utf-8")
            before = owner_word.срок_кнопки_мин(kind)
            path.unlink()
            check(owner_word.вид_копии(kind) is None and before == owner_word.срок_кнопки_мин(kind),
                  f"вид харнеса «{kind}» слой не подменяет")
        bad = {"без отзыва": ("отзыв: 'возврат|деньг',", ""), "без журнала": ("журнал: product-refunds,", ""),
               "журнал с путём": ("product-refunds", "../x"), "срок дольше суток": ("срок_мин: 30", "срок_мин: 99999"),
               "срок не число": ("срок_мин: 30", "срок_мин: долго"), "образец ловит пустое": ("заказ [0-9]+", ".*"),
               "образец битый": ("заказ [0-9]+", "[")}
        for what, (was, now_text) in bad.items():
            path.write_text("виды:\n" + OWN_KIND.replace(was, now_text), encoding="utf-8")
            check(owner_word.вид_копии("возврат-денег") is None and not opened(), f"негодная запись вида ({what}) двери не заводит")
        path.write_text("виды: [", encoding="utf-8")
        check(not opened(), "битый слой — вид закрыт")
    finally:
        owner_word._машинный_конфиг = live


def probe_door_lets_carried(stand: Path):
    # Поломка, что оставит зелёной: дверь отпускает по переменной любой путь — ловит scripts/tool.py.
    code = ("import importlib.util, os\nfrom types import SimpleNamespace as N\n"
            f"s = importlib.util.spec_from_file_location('d', {str(HERE / 'layout-door.py')!r})\n"
            "d = importlib.util.module_from_spec(s); s.loader.exec_module(d)\nprint('layered', sorted(d.layered_paths()))")
    _, out = py(code, env_for(stand, HARNESS_LAYOUT_CARRIED="harness/config/journals.yaml\nscripts/tool.py"))
    check("harness/config/journals.yaml" in out and "process-library.json" in out and "scripts/tool.py" not in out,
          f"дверь кладёт реестр, чьё своё перенесено, и не отпускает прочее: {out[-300:]}")
    _, out = py(code, env_for(stand))
    check("journals.yaml" not in out and "process-library.json" in out, f"без переноса реестр удерживается: {out[-300:]}")


def main() -> int:
    only = sys.argv[2] if sys.argv[1:2] == ["--случай"] and len(sys.argv) == 3 else ""
    ran = 0
    with tempfile.TemporaryDirectory(prefix="copy-layer-probe-") as tmp:
        stand = Path(tmp)
        for probe in (probe_gate_sees_layer, probe_events_sees_layer, probe_merge_by_id, probe_real_package_registry,
                      probe_bad_layer_is_loud, probe_selftest_without_door, probe_spec_section, probe_carriers,
                      probe_retention_reader, probe_stack_readers, probe_owner_senders_readers, probe_signals_reader, probe_protected_ids,
                      probe_cleanup_term, probe_unreadable_layer, probe_costly_layer,
                      probe_carry_keeps_limit, probe_carry,
                      probe_carry_mechanisms, probe_update_moves_records,
                      probe_secret_doors, probe_consent_kinds, probe_door_lets_carried):
            if only not in probe.__name__:
                continue
            ran += 1
            try:
                probe(stand / probe.__name__)
            except Exception as error:  # проба не должна прятать падение одной проверки за трейсбеком
                check(False, f"{probe.__name__}: {type(error).__name__}: {error}")
    if not ran:
        check(False, f"случая «{only}» нет")
    print(f"КРАСНЫЙ: провалов {len(FAILS)}" if FAILS else "зелёный")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
