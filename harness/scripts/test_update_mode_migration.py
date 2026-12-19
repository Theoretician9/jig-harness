#!/usr/bin/env python3
"""Проба одного переключателя режима, часть Г: перенос на копиях в update.py.

Контракт управляющего (журнал решений задачи, решение владельца 18.12):
обновление копии переводит её конфиг и слепки режимов на один переключатель.

КОНТРАКТ scripts/update.py (имена точные, проба зовёт именно их):
  migrate_mode_conf(text: str, now: datetime | None = None) -> str
      Текст harness.conf после переноса; правка ТЕКСТОМ по строкам (не разбор и сборка):
        • HARNESS_MODE полный, средний → обычный; лёгкий → экономный; новые имена не трогаются;
          пустой или без строки (и без срока в силе) → HARNESS_MODE="обычный" явно;
        • HACKATHON_UNTIL в силе (ISO с поясом позже now) → HARNESS_MODE=хакатон (сильнее
          прежнего имени); строка HACKATHON_UNTIL удаляется в любом случае (пусто, «0», истёк);
        • строка SPEED_MODE удаляется;
        • прочие строки (ключи, комментарии, хвостовые комментарии строки HARNESS_MODE) целы;
        • повтор ничего не меняет.
  migrate_mode_snapshots(state_dir: Path) -> list
      Слепки $PANEL_STATE_DIR/modes/<режим>.json старых имён переименованы: лёгкий → экономный;
      средний → обычный (при обоих полный и средний берётся средний — обычный наследует запись
      среднего), полный → обычный, если среднего нет. Слепков *.json старых имён не остаётся;
      уже лежащий слепок нового имени не перетирается, а лишний старый не удаляется (И-1) —
      отходит в сторону под именем не *.json. Возвращает список сделанных переносов.
  _перенести_режим() — перенос в постановке (живой harness.conf и слепки стенда):
      • срок в силе → метка хакатон, а значения прежнего режима не теряются: слепок
        <новое имя прежнего>.json из текущих значений (save_snapshot писателя режима), старый
        слепок прежнего имени отходит в сторону; значения в конфиге не меняются;
      • бывший полный → метка обычный, значения не меняются, слепка нет (вариант «б» спеки);
      • OSError записи или harness.conf не прочитан → строка «[обновление] перенос режима не
        сделан: …», код 0: поток обновления не рвётся, непрочитанный конфиг не перетирается.

Стенд — свой mktemp (паспорт, конфиг, каталог состояния панели); update.py грузится отдельным
процессом в окружении стенда.

    python3 scripts/test_update_mode_migration.py     # 0 — всё зелёное, 1 — есть провал
"""
import datetime as dt
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
SUBJECT = Path(os.environ.get("UPDATE_UNDER_TEST") or HERE / "update.py")
NOW = dt.datetime(2026, 12, 18, 12, 0, tzinfo=dt.timezone.utc)
FUTURE = "2026-12-19T12:00:00+05:00"
PAST = "2026-12-17T12:00:00+05:00"

results = []


def check(name: str, ok, detail="") -> None:
    results.append((name, bool(ok)))
    print(f"  {'ок   ' if ok else 'ПРОВАЛ'} {name}" + ("" if ok else f" — {detail}"), flush=True)


DRIVER = r"""
import datetime as dt, importlib.util, json, sys
from pathlib import Path
sys.path.insert(0, str(Path(sys.argv[1]).resolve().parent / "lib"))
spec = importlib.util.spec_from_file_location("update_under_probe", sys.argv[1])
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)
kind, arg = sys.argv[2], sys.argv[3]
if kind == "conf":
    payload = json.loads(arg)
    out = [mod.migrate_mode_conf(text, dt.datetime.fromisoformat(payload["now"])) for text in payload["texts"]]
    print(json.dumps(out, ensure_ascii=False))
elif kind == "snap":
    print(json.dumps([str(x) for x in mod.migrate_mode_snapshots(Path(arg))], ensure_ascii=False))
else:
    if kind == "move-fail":
        def refuse(*_a, **_k):
            raise OSError("стенд: запись отказана")
        mod.писатель.записать_атомарно = refuse
    mod._перенести_режим()
    print(json.dumps("дошёл"))
"""


class Stand:
    def __init__(self):
        self.root = Path(tempfile.mkdtemp(prefix="update-mode-migration-probe-"))
        self.panel = self.root / "panel"
        (self.panel / "modes").mkdir(parents=True)
        (self.root / "log").mkdir()
        (self.root / "install.conf").write_text(
            f'PROJECT_DIR="{self.root}"\nPROJECT_NAME="стенд"\nLOG_DIR="{self.root / "log"}"\n'
            f'STATE_DIR="{self.root / "state"}"\nPANEL_STATE_DIR="{self.panel}"\n', encoding="utf-8")
        (self.root / "harness.conf").write_text('PUBLIC_BRANCH="master"\n', encoding="utf-8")

    def env(self) -> dict:
        env = {k: v for k, v in os.environ.items() if k not in ("HARNESS_MODE", "SPEED_MODE", "HACKATHON_UNTIL")}
        env.update({"HARNESS_SELFTEST": "1", "HARNESS_INSTALL_CONF": str(self.root / "install.conf"),
                    "HARNESS_CONF": str(self.root / "harness.conf"), "PANEL_STATE_DIR": str(self.panel),
                    "LOG_DIR": str(self.root / "log"), "HARNESS_LOG_DIR": str(self.root / "log"),
                    "HARNESS_STARTER": str(self.root / "pkg"), "PYTHONDONTWRITEBYTECODE": "1"})
        return env

    def run(self, kind: str, arg: str):
        return subprocess.run([sys.executable, "-c", DRIVER, str(SUBJECT), kind, arg], env=self.env(),
                              capture_output=True, text=True, timeout=120, cwd=str(self.root))

    def call(self, kind: str, arg: str):
        run = self.run(kind, arg)
        if run.returncode != 0:
            raise RuntimeError(run.stderr.strip().splitlines()[-1] if run.stderr.strip() else f"rc={run.returncode}")
        return json.loads(run.stdout.strip().splitlines()[-1])

    def cleanup(self):
        shutil.rmtree(self.root, ignore_errors=True)


def conf_text(mode_line: str, until_line: str = "", speed: bool = True) -> str:
    lines = ["# общий комментарий в начале", "PUBLIC_BRANCH=\"master\"",
             "# Режим харнеса: пишет только scripts/harness-mode.py.", mode_line,
             "# общий комментарий в середине", "HACKATHON_AGENTS=0"]
    if until_line:
        lines += ["# Режим «хакатон»: срок.", until_line]
    if speed:
        lines += ["# Режим скорости.", 'SPEED_MODE="medium"']
    lines += ["# общий комментарий в конце", "CTX_ROTATE_PCT=\"50\""]
    return "\n".join(line for line in lines if line) + "\n"


def values(text: str) -> dict:
    out = {}
    for line in text.splitlines():
        if line.strip() and not line.lstrip().startswith("#") and "=" in line:
            key, _, raw = line.partition("=")
            out[key.strip()] = raw.split("#", 1)[0].strip().strip('"\'')
    return out


def keys_lines(text: str, key: str) -> int:
    return sum(1 for line in text.splitlines() if line.lstrip().startswith(f"{key}="))


CASES = [
    # (имя, строка режима, строка срока, ждём HARNESS_MODE)
    ("полный → обычный", 'HARNESS_MODE="полный"  # хвост строки', "", "обычный"),
    ("средний → обычный", "HARNESS_MODE=средний", "", "обычный"),
    ("лёгкий → экономный", 'HARNESS_MODE="лёгкий"', "", "экономный"),
    ("экономный остаётся", 'HARNESS_MODE="экономный"', "", "экономный"),
    ("срок в будущем при лёгком → хакатон", 'HARNESS_MODE="лёгкий"', f'HACKATHON_UNTIL="{FUTURE}"', "хакатон"),
    ("срок в будущем без HARNESS_MODE → хакатон", "", f'HACKATHON_UNTIL="{FUTURE}"', "хакатон"),
    ("срок истёк при полном → обычный", 'HARNESS_MODE="полный"', f'HACKATHON_UNTIL="{PAST}"', "обычный"),
    ("срок «0» при среднем → обычный", "HARNESS_MODE=средний", "HACKATHON_UNTIL=0", "обычный"),
    # Пусто — обычный, и это пишется явно (решение управляющего): читатель не гадает об умолчании.
    ("нет строки HARNESS_MODE, нет срока → обычный", "", "", "обычный"),
    ("пустой HARNESS_MODE → обычный", 'HARNESS_MODE=""', "", "обычный"),
    ("пустой HARNESS_MODE, срок истёк → обычный", "HARNESS_MODE=", f'HACKATHON_UNTIL="{PAST}"', "обычный"),
    # Срок без пояса — не в силе, как у прежнего hackathon._deadline_of: время без пояса не сравнить.
    ("срок без пояса при лёгком → экономный", 'HARNESS_MODE="лёгкий"', 'HACKATHON_UNTIL="2026-12-19T12:00:00"',
     "экономный"),
]


def conf_cases():
    s = Stand()
    try:
        texts = [conf_text(mode, until) for _, mode, until, _ in CASES]
        outs = s.call("conf", json.dumps({"now": NOW.isoformat(), "texts": texts}, ensure_ascii=False))
        again = s.call("conf", json.dumps({"now": NOW.isoformat(), "texts": outs}, ensure_ascii=False))
        for (name, _, _, want), before, after, twice in zip(CASES, texts, outs, again):
            got = values(after)
            check(f"Г1 {name}: HARNESS_MODE={want}", got.get("HARNESS_MODE") == want
                  and keys_lines(after, "HARNESS_MODE") == 1, f"HARNESS_MODE={got.get('HARNESS_MODE')!r}")
            check(f"Г2 {name}: строк HACKATHON_UNTIL и SPEED_MODE нет",
                  keys_lines(after, "HACKATHON_UNTIL") == 0 and keys_lines(after, "SPEED_MODE") == 0,
                  f"HACKATHON_UNTIL {keys_lines(after, 'HACKATHON_UNTIL')}, SPEED_MODE {keys_lines(after, 'SPEED_MODE')}")
            kept = [line for line in before.splitlines() if line.startswith("# общий")]
            check(f"Г3 {name}: общие комментарии и прочие ключи целы",
                  all(line in after.splitlines() for line in kept)
                  and {k: v for k, v in got.items() if k != "HARNESS_MODE"}
                  == {k: v for k, v in values(before).items() if k not in ("HARNESS_MODE", "HACKATHON_UNTIL", "SPEED_MODE")},
                  after)
            check(f"Г4 {name}: повтор ничего не меняет", twice == after, twice)
        tail = outs[0].splitlines()
        check("Г5 хвостовой комментарий строки HARNESS_MODE цел",
              any(line.startswith("HARNESS_MODE=") and "# хвост строки" in line for line in tail), outs[0])
    finally:
        s.cleanup()


def snap(s: Stand, name: str, marker: str) -> None:
    (s.panel / "modes" / f"{name}.json").write_text(json.dumps({"harness.conf": {"МЕТКА": marker}}),
                                                     encoding="utf-8")


def marker_of(s: Stand, name: str):
    path = s.panel / "modes" / f"{name}.json"
    return json.loads(path.read_text(encoding="utf-8"))["harness.conf"]["МЕТКА"] if path.is_file() else None


def snapshot_cases():
    s = Stand()
    try:
        snap(s, "полный", "из-полного")
        snap(s, "средний", "из-среднего")
        snap(s, "лёгкий", "из-лёгкого")
        s.call("snap", str(s.panel))
        names = sorted(p.stem for p in (s.panel / "modes").glob("*.json"))
        check("Г6 слепков старых имён не осталось; есть обычный и экономный",
              names == sorted(["обычный", "экономный"]), names)
        check("Г7 экономный.json — бывший лёгкий", marker_of(s, "экономный") == "из-лёгкого",
              marker_of(s, "экономный"))
        check("Г8 обычный.json — бывший средний (при обоих полный и средний)",
              marker_of(s, "обычный") == "из-среднего", marker_of(s, "обычный"))
        again = s.call("snap", str(s.panel))
        check("Г9 повтор переноса слепков — пусто", again == [], again)
    finally:
        s.cleanup()
    s = Stand()
    try:
        snap(s, "полный", "из-полного")
        snap(s, "экономный", "уже-новый")
        snap(s, "лёгкий", "из-лёгкого")
        s.call("snap", str(s.panel))
        check("Г10 только полный — обычный.json из полного", marker_of(s, "обычный") == "из-полного",
              marker_of(s, "обычный"))
        check("Г11 лежащий слепок нового имени не перетёрт", marker_of(s, "экономный") == "уже-новый",
              marker_of(s, "экономный"))
    finally:
        s.cleanup()


def live_conf(s: Stand, text: str) -> Path:
    path = s.root / "harness.conf"
    path.write_text(text, encoding="utf-8")
    return path


def move_cases():
    s = Stand()
    try:
        future = (dt.datetime.now(dt.timezone.utc) + dt.timedelta(days=1)).isoformat(timespec="seconds")
        conf = live_conf(s, f'HARNESS_MODE="лёгкий"\nREVIZIA_MODEL="метка-лёгкого"\nHACKATHON_UNTIL="{future}"\n')
        snap(s, "лёгкий", "старый-слепок-лёгкого")
        run = s.run("move", "")
        after = values(conf.read_text(encoding="utf-8"))
        check("Г12 лёгкий + срок в силе → метка хакатон, значения в конфиге прежние",
              run.returncode == 0 and after.get("HARNESS_MODE") == "хакатон"
              and after.get("REVIZIA_MODEL") == "метка-лёгкого", f"rc={run.returncode} {after} {run.stderr[-300:]}")
        path = s.panel / "modes" / "экономный.json"
        saved = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
        check("Г13 слепок экономный.json — текущие значения лёгкого (дорога назад цела)",
              (saved.get("harness.conf") or {}).get("REVIZIA_MODEL") == "метка-лёгкого"
              and "models.yaml" in saved, saved)
        aside = [p.name for p in (s.panel / "modes").iterdir() if p.name.startswith("лёгкий.json.")]
        check("Г14 старый слепок лёгкого не удалён — отошёл в сторону",
              len(aside) == 1 and not (s.panel / "modes" / "лёгкий.json").exists(), aside)
    finally:
        s.cleanup()
    s = Stand()
    try:
        conf = live_conf(s, 'HARNESS_MODE="полный"\nREVIZIA_MODEL="метка-полного"\n')
        run = s.run("move", "")
        after = values(conf.read_text(encoding="utf-8"))
        check("Г15 полный → метка обычный, значения не меняются, слепка нет (вариант «б»)",
              run.returncode == 0 and after.get("HARNESS_MODE") == "обычный"
              and after.get("REVIZIA_MODEL") == "метка-полного"
              and not list((s.panel / "modes").glob("*.json")), f"rc={run.returncode} {after}")
        live_conf(s, 'HARNESS_MODE="полный"\n')
        run = s.run("move-fail", "")
        check("Г16 OSError записи → строка «перенос режима не сделан», поток не рвётся",
              run.returncode == 0 and "[обновление] перенос режима не сделан: " in run.stdout,
              f"rc={run.returncode} out={run.stdout[-200:]} err={run.stderr[-300:]}")
        conf.unlink()
        conf.mkdir()
        run = s.run("move", "")
        check("Г17 harness.conf не прочитан → строка «не сделан», конфиг не перетёрт",
              run.returncode == 0 and "[обновление] перенос режима не сделан: " in run.stdout
              and conf.is_dir() and not list(conf.iterdir()),
              f"rc={run.returncode} out={run.stdout[-200:]} err={run.stderr[-300:]}")
    finally:
        s.cleanup()


def main() -> int:
    for group in (conf_cases, snapshot_cases, move_cases):
        print(f"[{group.__name__}]", flush=True)
        try:
            group()
        except Exception as exc:  # noqa: BLE001 — группа краснеет с причиной, проба идёт дальше
            check(f"{group.__name__}: дошла до конца", False, f"{type(exc).__name__}: {exc}")
    failed = [n for n, ok in results if not ok]
    print(f"ОДИН РЕЖИМ Г: {len(results) - len(failed)} ок, {len(failed)} провал из {len(results)}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
