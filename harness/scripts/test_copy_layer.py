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
    for name in ("journals", "retention", "stack", "owner-senders", "mechanisms"):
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


def main() -> int:
    with tempfile.TemporaryDirectory(prefix="copy-layer-probe-") as tmp:
        stand = Path(tmp)
        for probe in (probe_gate_sees_layer, probe_events_sees_layer, probe_merge_by_id, probe_real_package_registry,
                      probe_bad_layer_is_loud, probe_selftest_without_door, probe_spec_section, probe_carriers,
                      probe_retention_reader, probe_stack_readers, probe_owner_senders_readers):
            try:
                probe(stand / probe.__name__)
            except Exception as error:  # проба не должна прятать падение одной проверки за трейсбеком
                check(False, f"{probe.__name__}: {type(error).__name__}: {error}")
    print(f"КРАСНЫЙ: провалов {len(FAILS)}" if FAILS else "зелёный")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
