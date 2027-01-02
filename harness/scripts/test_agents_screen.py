#!/usr/bin/env python3
"""Экран «Агенты»: указатель сессий и помощников, лента одного под маской, правки, коммиты, ответы панели.

  маска     — образцы секретов в ответе, выводе команды и правке файла наружу не выходят, чистый текст цел;
  чужие     — образцы ревью: разрыв строкой, пароль в адресе и настройках, base64, имя файла, файлы секретов, фоновая команда;
  код       — команды, системные пути и пути проекта видны как есть, скрытое помечено «[скрыто: …]», над правкой — счёт скрытых мест;
  пути      — видно всё, кроме запретного: хранилище, ключи, учётные данные, чужие дома и проекты закрыты в любой записи пути;
  сверка    — счёт на настоящих журналах (scripts/check-agents-feeds.py) видит и утечку, и искажённую правку;
  поздние   — значение приходит после команды и другими записями: уход в фон по сроку, извещение, цитата в ответе, кука, JWT, тег, поле value;
  секрет    — работа с секретом не показана вовсе, вывод подключённых служб тоже;
  разрез    — длинное режется после маски, вырезанное названо числом;
  указатель — имена, задача, модель, токены без двойного счёта, конец; дочитывается только новое;
  лента     — порядок, порции, живой дописывается, размышления честно сосчитаны;
  файлы     — было и стало с номерами строк по Edit, Write и командам;
  коммиты   — коммиты агента, строки, слита ли ветка, в том числе пересобранная очередью;
  зритель   — нет отметки — файлов нет; чужое имя отметки не берётся; права файлов;
  соседи    — четвёртый зритель ждёт и никого не вытесняет, неизвестный номер места не занимает;
  отметка   — отметку, созданную другой учёткой, служба панели обновляет, а не падает;
  панель    — без входа пусто, путь вместо номера не проходит, дерево и отбор;
  поля      — каждое поле, которое читает вид (harness/config/panel-agents-fields.txt), в ответах есть;
  карта     — карта зовёт указатель одной строкой, его сбой её не роняет;
  цена      — ход без новостей на трёх тысячах журналов — не дороже 5 мс процессора.

Прогон:
    python3 scripts/test_agents_screen.py [--случай <имя>]
AGENTS_CODE_DIR — каталог проверяемых модулей scripts/lib: живость пробы доказывается на копии.
VIEW_DATA_SHOTS=<каталог> — сложить туда ответы панели: по ним проверяет себя сам вид.
"""
import base64
import json
import os
import re
import statistics
import sys
import tempfile
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
PANEL = next(p for p in (HERE.parent / "harness/panel", HERE.parent / "panel") if p.is_dir())
sys.path[:0] = [str(HERE / "lib"), str(PANEL)]
import demon_parts  # noqa: E402
import stand  # noqa: E402
import test_view_data as base  # noqa: E402
from test_view_data import JSON, LEAKS, NAMED_LEAKS, PLAIN, PRIVATE_KEY, Stand, judge, write  # noqa: E402

if os.environ.get("AGENTS_CODE_DIR"):
    sys.path.insert(0, os.environ["AGENTS_CODE_DIR"])

FIELDS = base.CONFIG / "panel-agents-fields.txt"
STORED = "Vorona-na-zabore"                 # не-секрет: значение из хранилища стенда, форма у него словарная
SESSION, SERVICE = "11111111-2222-3333-4444-555555555555", "99999999-2222-3333-4444-555555555555"
HELPER, CHILD, OLD, LATE = "a1b2c3d4e5f607181", "a2b2c3d4e5f607182", "a3b2c3d4e5f607183", "a9b2c3d4e5f607189"
BODY = "Q2w/E4r5/T6y+U8i9+O0p/A2s3/D4f5/G6h+J8k9/L0z+X2c3/V4b5"  # не-секрет: строка тела ключа для пробы
OWN_LEAKS = {"телефон": "+7 916 123-45-67", "телефон слитно": "89161234567", "карта": "4276 3800 1234 5678", "тело ключа": BODY, "короткий ключ": "PVT_kwHOAb3xQ7sZ9LmN2p", "из хранилища": STORED}
VAULT_NAME = "hvost-lisy-77.json"          # не-секрет: имя файла в хранилище стенда
EVERY_LEAK = {**LEAKS, **OWN_LEAKS, **NAMED_LEAKS}
CASES = {}


def case(name: str):
    def keep(function):
        CASES[name] = function
        return function
    return keep


def at(minutes: float) -> str:
    return (datetime.now(timezone.utc) - timedelta(minutes=minutes)).isoformat(timespec="milliseconds").replace("+00:00", "Z")


class Log:
    """Журнал в том виде, в каком его пишет Claude Code."""

    def __init__(self, path: Path, cwd: str, branch: str = "worktree-agent-proba", entry: str = "cli"):
        self.path, self.common, self.number = path, {"cwd": cwd, "gitBranch": branch, "entrypoint": entry}, 0
        path.parent.mkdir(parents=True, exist_ok=True)

    def row(self, kind: str, ago: float = 5, **fields) -> None:
        with open(self.path, "a", encoding="utf-8") as out:
            out.write(json.dumps({"type": kind, "timestamp": at(ago), **self.common, **fields}, ensure_ascii=False, separators=(",", ":")) + "\n")

    def user(self, words: str, ago: float = 5, **fields) -> None:
        self.row("user", ago, message={"role": "user", "content": words}, **fields)

    def says(self, *blocks, ago: float = 5, stop: str = "tool_use", tokens=(10, 20, 30)) -> None:
        """Один ответ модели: каждый блок — своей строкой, расход в каждой один и тот же."""
        self.number += 1
        usage = dict(zip(("input_tokens", "output_tokens", "cache_creation_input_tokens"), tokens), cache_read_input_tokens=9999)
        for block in blocks:
            self.row("assistant", ago, message={"id": f"msg_{self.number}_{at(0)}", "model": "claude-proba-5", "content": [block], "stop_reason": stop, "usage": usage}
                     if len(blocks) == 1 else {"id": f"msg_{self.number}", "model": "claude-proba-5", "content": [block], "stop_reason": stop, "usage": usage})

    def tool(self, name: str, asked: dict, output="", ago: float = 5, error=False, **details) -> None:
        ident = f"toolu_{self.number}_{name}"
        self.says({"type": "tool_use", "id": ident, "name": name, "input": asked}, ago=ago)
        self.row("user", ago, message={"role": "user", "content": [{"type": "tool_result", "tool_use_id": ident, "content": output, "is_error": error}]},
                 toolUseResult={"stdout": output, **details})


def text(value: str) -> dict:
    return {"type": "text", "text": value}


class World:
    """Стенд панели, журналы проекта и хранилище секретов — всё своё, во временном каталоге."""

    def __init__(self, root: Path):
        self.root, self.stand = root, Stand(root)
        self.project = root / "проект"
        self.logs = root / "projects" / re.sub(r"[^a-zA-Z0-9]", "-", str(self.project))
        self.panel = self.stand.panel / "agents"
        write(root / "секреты/proba.json", {"password": STORED})
        write(root / "секреты/zametki/obychnoe.txt", "слово")
        write(root / f"секреты/{VAULT_NAME}", "слово")
        (root / "ssylka").symlink_to(root / "секреты/zametki")
        os.environ.update(CLAUDE_PROJECTS_DIR=str(root / "projects"), LIVE_MAP_STATE_DIR=str(root / "состояние"))
        import agents_feed
        import agents_index
        import agents_mask
        import agents_paths
        import server
        # Свой дом и соседи — стенда, а не машины: на другой машине и под root они другие.
        agents_paths.home, agents_paths.neighbours = lambda: "/home/ya", lambda: (frozenset({"sosedpole"}), frozenset({"ivan"}))
        server._ВХОД = None                 # вход помнит каталог секретов прежнего стенда
        self.feed, self.index, self.masks = agents_feed, agents_index, agents_mask
        self.mask = agents_mask.Mask({STORED})
        self.repository()
        self.fill()

    def git(self, *arguments: str) -> str:
        return stand.git(self.project, *arguments, config=("user.name=p", "user.email=p@p"))

    def commit(self, name: str, content: str, subject: str) -> str:
        write(self.project / name, content)
        self.git("add", "-A")
        self.git("commit", "-q", "-m", subject)
        return self.git("rev-parse", "HEAD")

    def repository(self) -> None:
        self.git("init", "-q", "-b", "master")
        self.commit("a.txt", "раз\n", "Начало")
        self.git("checkout", "-q", "-b", "worktree-agent-proba")
        self.first = self.commit("a.txt", f"раз\nдва\nключ {LEAKS['ключ']}\n", "Правка: вторая строка")
        self.second = self.commit("b.txt", "новый\n", "Новый файл")
        self.git("checkout", "-q", "master")

    def path(self, key: str) -> Path:
        return self.logs / SESSION / "subagents" / f"agent-{key}.jsonl"

    def helper(self, key: str, ago: float, **meta) -> Log:
        log = Log(self.path(key), f"{self.project}/.claude/worktrees/agent-{key}")
        write(log.path.with_name(f"agent-{key}.meta.json"), {"agentType": "harness-worker", "description": f"Помощник {key[:2]}", "toolUseId": f"call_{key}", **meta})
        log.user(f"Часть: hr.proba#2\nСделай {STORED}", ago)
        return log

    def fill(self) -> None:
        top = Log(self.logs / f"{SESSION}.jsonl", str(self.project), "master")
        top.user("Слово владельца", 90)
        top.row("ai-title", 90, aiTitle="Смена пробы")
        top.says(text("Принял"), ago=3, stop="end_turn")
        service = Log(self.logs / f"{SERVICE}.jsonl", str(self.project), "master", "sdk-cli")
        service.user("Служебный вопрос", 3000)
        service.says(text("Ответ службы"), ago=2999, stop="end_turn")
        self.helper(OLD, 3000).says(text("Начал"), ago=2990)
        self.helper(CHILD, 30, parentAgentId=HELPER).says(text("Готово"), ago=20, stop="end_turn")
        log = self.log = self.helper(HELPER, 40)
        leaks = "\n".join(f"{name}: {value} конец" for name, value in {**LEAKS, **OWN_LEAKS}.items()) + "\n" + "\n".join(NAMED_LEAKS) + "\n" + PRIVATE_KEY
        log.says({"type": "thinking", "thinking": ""}, text("Смотрю\n" + leaks), ago=39)
        log.says({"type": "thinking", "thinking": f"Думаю про {STORED}"}, ago=38)
        # Путь к секрету в самой команде скрыл бы её целиком — это судит случай «секрет».
        typed = "\n".join(line for line in leaks.splitlines() if not self.masks.secret_work("Bash", {"command": line}))
        log.tool("Bash", {"command": f"echo начало; {typed}", "description": "Печатаю"}, leaks + "\n" + "\n".join((*PLAIN, "StandCase2HandlerForPanel")))
        log.tool("Bash", {"command": "cat /srv/x/secrets/bot", "description": "Проверяю"}, "PLAINWORD из секрета")
        log.tool("Read", {"file_path": f"{self.project}/.env"}, "PLAINWORD из окружения")
        log.tool("mcp__pochta__read", {"query": "PLAINWORD почта"}, "PLAINWORD чужое письмо")
        log.tool("Read", {"file_path": f"{self.project}/scripts/x.py"}, "PLAINWORD содержимое")
        patch = [{"oldStart": 7, "newStart": 7, "lines": [" было", "-старая", f"+новая {LEAKS['ключ']}", f"+пароль: {STORED}", *(f"+{line}" for line in PRIVATE_KEY.split("\n"))]}]
        log.tool("Edit", {"file_path": f"{self.project}/.claude/worktrees/agent-{HELPER}/scripts/x.py", "old_string": "старая", "new_string": "новая"}, "ok", structuredPatch=patch)
        log.tool("Write", {"file_path": f"{self.project}/scripts/new.py", "content": "раз\nдва"}, "ok", structuredPatch=[])
        log.tool("Write", {"file_path": f"{self.project}/secrets/x.token", "content": "PLAINWORD запись"}, "ok")
        log.tool("Bash", {"command": "python3 fix.py"}, "ok", bashEditDiff={"files": [{"filePath": "/srv/other/deep/src/y.py", "hunks": [{"oldStart": 1, "newStart": 1, "lines": ["-а", "+б"]}]}]})
        log.tool("Bash", {"command": "seq 9999"}, "\n".join(f"строка {i}" for i in range(3000)) + "\nпоследняя")
        log.tool("Bash", {"command": "git commit"}, f"[worktree-agent-proba {self.first[:9]}] Правка: вторая строка\n 1 file changed")
        log.says(text(f"Итог: сделано, ключ {LEAKS['ключ']}"), ago=1, stop="end_turn")

    def lives(self, *keys: str) -> dict:
        return {f"call_{key}": {"агент": key, "task": "hr.proba", "ts": at(5), "data": {}} for key in keys}

    def gather(self):
        """Первый сбор и оборот карты."""
        self.index.main()
        made = self.index.Index(self.logs, self.panel, self.index.own_dir())
        made.turn(self.lives(HELPER), time.time())
        return made

    def rows(self) -> dict:
        return {row["id"]: row for name in ("index.json", "live.json") for row in json.loads((self.panel / name).read_text())["строки"]}

    def watch(self, key: str = HELPER):
        """Лента, готовая целиком."""
        feed = self.feed.Feed(self.index.find(key), self.path(key), self.panel, self.mask, str(self.project))
        while feed.step():
            pass
        return feed

    def made(self, key: str = HELPER) -> dict:
        return {path.name.removeprefix(f"{key}.").removesuffix(".json"): json.loads(path.read_text()) for path in self.panel.glob(f"{key}.*.json")}


def events(made: dict) -> list:
    return [event for name in sorted((name for name in made if name.isdecimal()), key=int) for event in made[name]["события"]]


@case("маска")
def masked(world: World) -> None:
    world.gather()
    world.watch()
    made = world.made()
    feed = events(made)
    command = next(e for e in feed if e["вид"] == "команда")
    places = {"ответ": next(e["текст"] for e in feed if e["вид"] == "ответ"), "вывод": command["вывод"], "команда": command["команда"]}
    for name, shown in places.items():
        lost = [kind for kind, value in EVERY_LEAK.items() if value in shown] + (["частный ключ"] if "QyNTUx" in shown else [])
        judge(not lost and "конец" in shown, f"{name}: ни одного из {len(EVERY_LEAK) + 1} образцов {lost}")
    judge(not (lost := [value for value in (*PLAIN, "StandCase2HandlerForPanel") if value not in places["вывод"]]), f"обычный текст цел {lost}")
    edit = json.dumps(made["f0"], ensure_ascii=False)
    judge(not any(value in edit for value in (LEAKS["ключ"], STORED, "QyNTUx")) and "новая" in edit, "правка файла закрыта, слова целы")
    judge(LEAKS["ключ"] not in json.dumps(made["c0"]) and "два" in made["c0"]["текст"], "правка коммита закрыта")
    whole = "".join(path.read_text() for path in world.panel.glob("*.json"))
    found = [kind for kind, value in {**LEAKS, **OWN_LEAKS}.items() if value in whole]
    judge(not found, f"во всех файлах экрана образцов нет: {found}")
    judge(str(world.project) not in whole and "scripts/x.py" in whole and "[скрыто: путь]/deep/src/y.py" in whole, "пути — от корня проекта, чужие — хвостом под пометкой")


@case("секрет")
def secrets(world: World) -> None:
    world.gather()
    world.watch()
    made = world.made()
    judge("PLAINWORD" not in json.dumps(made, ensure_ascii=False), "ни вывода секрета, ни письма, ни прочитанного файла")
    judge([e["скрыто"] for e in events(made) if e.get("скрыто")] == ["секрет", "секрет", "служба", "секрет"], "скрытое названо скрытым")
    judge(all("файл" not in row["имя"] and "token" not in row["имя"] for row in made["head"]["файлы"]), "файла секрета в списке правок нет")
    work = world.masks.secret_work
    hidden = ["printenv", "env | sort", "cat ~/.ssh/config", "source .env", "cat .env.production", "docker inspect web", "docker compose -f x.yml config", "tr '\\0' '\\n' < /proc/12/environ",
              "cat /srv/keys/server.key", "head -1 deploy.pem", "declare -px", "gh auth token", "cat секреты/bot", 'cat "$SECRETS_DIR/bot"', "python3 -c 'import os; print(os.environ)'", "a=1; set", "cat /home/x/.claude/.credentials.json"]
    judge(not (lost := [line for line in hidden if not work("Bash", {"command": line})]), f"команды с секретом узнаны: {lost}")
    usual = ["bash scripts/check-secrets.sh", "set -e; ls", "git diff .env.example", "python3 x.py --key a", "env FOO=1 ls", "row.key == 'a'", "grep -n token scripts/x.py", "cat keys.py", "cat a.keynote", "python3 a.py | tail -3; set -u"]
    judge(not (extra := [line for line in usual if work("Bash", {"command": line})]), f"обычные команды не скрыты: {extra}")
    judge(work("Bash", {"command": "cat bot"}, "/etc/firma/secrets"), "команда внутри каталога секретов скрыта и без пути")
    known = world.masks.known_values()
    judge(STORED in known and base.OWNER in known, "значения хранилища и номер владельца — среди искомых")
    blind = world.masks.known_values
    world.masks.known_values = lambda: (_ for _ in ()).throw(world.masks.Blind("закрыто"))
    write(world.panel / f"{CHILD}.want", "")
    try:
        judge(world.feed.main() == 1 and not world.made(CHILD) and "беда" in json.loads((world.panel / "trouble.json").read_text()), "хранилище закрыто — лент нет, причина названа")
    finally:
        world.masks.known_values = blind


TOKEN = "ghp_" + "Zk7Qw2Lm9Xc4Vb8Nt3Rp6Ys1Hd5Jf0Ga2Ue7"          # не-секрет: придуман для пробы
PHRASE = "korova-letaet-nizko"                                    # не-секрет: пароль-фраза, форма словарная
LOWER, UPPER = "k3v9x2m7q4z8w1n5r6t0", "FJQ7X2MZP4KD8WTRV6HB"     # не-секрет: ключи одного регистра


def packed(value: str) -> str:
    return base64.b64encode(value.encode()).decode()


# Текст и куски, которых на экране быть не должно.
STRANGE = {
    "ключ, разорванный строкой": (f"x {TOKEN[:22]}\n{TOKEN[22:]} y", [TOKEN[4:20], TOKEN[24:]]),
    "ключ, разорванный в правке": (f"+x {TOKEN[:32]}\n+{TOKEN[32:]} y", [TOKEN[33:]]),
    "значение хранилища через строку": (f"вот {PHRASE[:10]}\n    {PHRASE[10:]} да", [PHRASE[:10], PHRASE[10:]]),
    "значение хранилища в base64": (packed(PHRASE), [packed(PHRASE)[:12]]),
    "значение хранилища внутри base64": (f"a {packed('u:' + PHRASE)} b", [packed("u:" + PHRASE)[4:16]]),
    "значение хранилища в адресе страницы": ("p=" + "".join(f"%{byte:02x}" for byte in PHRASE.encode()), ["%6b%6f%72"]),
    "вход Basic": ("Authorization: Basic " + packed("admin:lisa-v-lesu"), [packed("admin:lisa-v-lesu")]),
    "адрес базы": ("postgres://korol:Lisa77les@db:5432/app", ["Lisa77les"]),   # не-секрет: образец
    "адрес базы, разорванный строкой": ("postgres://korol:Lisa77\nlesTemny@db:5432/app", ["Lisa77", "lesTemny"]),   # не-секрет: образец
    "вход curl": ("curl -s -u admin:zayac55pole http://x.ru/", ["zayac55pole"]),
    "DB_PASS": ("DB_PASS=zayacpole", ["zayacpole"]),
    "короткий пароль": ("DB_PASSWORD=zay12", ["zay12"]),
    "пароль с пробелами": ('password = "zay ac pole77"', ["pole77", "zay"]),
    "пароль по-русски": ("пароль: заяцвполе", ["заяцвполе"]),
    "SECRET_KEY": ("SECRET_KEY = 'zayacpole-1'", ["zayacpole"]),   # не-секрет: образец
    "ключ строчными": (f"id {LOWER} конец", [LOWER]),
    "ключ прописными": (f"id {UPPER} конец", [UPPER]),
    "кука входа": ("Cookie: sid=zayacpole; lang=ru", ["zayacpole"]),
    "запасной код": ("abcd2-efgh3-jkmn4-pqrs5-tuvw6", ["abcd2", "tuvw6"]),
}
SECRET_FILES = ["cat /srv/app/prod.env", "sed -n 1,9p /srv/app/config/secrets.yml", "python3 -c \"print(open('/srv/app/prod.env').read())\"", "cat /srv/app/credentials.yml",
                "cat ~/.aws/config", "cat ~/.kube/config", "cat /srv/app/service-account.json", "cat /var/lib/x/панель-ключ-подписи", "head /var/lib/x/панель-сессии.json", "sudo cat /etc/shadow",
                "cat ~/.config/gh/hosts.yml", "cat ~/.docker/config.json", "docker exec web env", "docker compose exec web env | sort", "ssh host env", "bash -c 'env'", "export", "cat ~/.bash_history",
                "cat /srv/wp-config.php", "vault kv get x", "gpg --decrypt x.gpg", "kubectl get secret x -o yaml", "wg showconf wg0", "cat /etc/wireguard/wg0.conf", 'cat "$TOKEN_FILE"', "source ${APP_SECRETS}"]
USUAL_WORK = ["export A=1; ls", "python3 -m json.tool config.json", "node -e 'process.env.HOME'", "grep -n environment x.py", "cat history.md", "git log --oneline", "docker exec web ls", "cat src/env.py", 'cat "$LOG"', "echo $KEYS"]


@case("чужие")
def strange(world: World) -> None:
    mask = world.masks.Mask({PHRASE})
    lost = [name for name, (sample, pieces) in STRANGE.items() if any(piece in mask.text(sample) for piece in pieces)]
    judge(not lost, f"образцов ревью {len(STRANGE)}, показаны: {lost}")
    usual = ["token_count: 1200", "passed: 5, failed: 0", "tests/test_long_name_of_case_12.py", "токенов 37 286", "вот ответ\nи слово2 дальше"]
    judge(not (spoiled := [line for line in usual if mask.text(line) != line]), f"обычные строки целы: {spoiled}")
    names = [f"/srv/x/{TOKEN}.txt", f"{world.project}/{PHRASE}.md", f"{world.project}/data/{LOWER}.json", f"/home/ivan/{UPPER}/x.txt"]
    judge(not (shown := [n for n, name in enumerate(names) if any(piece in mask.path(name) for piece in (TOKEN, PHRASE, LOWER, UPPER))]), f"ключ в имени файла закрыт: {shown}")
    work = world.masks.secret_work
    judge(not (seen := [line for line in SECRET_FILES if not work("Bash", {"command": line})]), f"чтение секрета узнано: {seen}")
    judge(not (extra := [line for line in USUAL_WORK if work("Bash", {"command": line})]), f"обычная работа видна: {extra}")
    started = time.process_time()
    mask.text("Ab1" + "a" * 60 + "1b " + "pass" * 5000 + " " + "a=b:" * 5000 + "\n" * 5000 + "x://a:" * 3000)
    judge((spent := time.process_time() - started) < 1.5, f"подобранный текст маску не вешает: {spent:.2f} с")
    world.gather()
    log = world.log
    log.tool("Bash", {"command": "cat /srv/x/secrets/bot", "run_in_background": True}, "Command running in background with ID: b7x1", backgroundTaskId="b7x1")
    log.tool("TaskOutput", {"task_id": "b7x1"}, "ZAYACPOLE из фона")
    log.tool("Bash", {"command": "tail -5 /tmp/tasks/b7x1.output"}, "ZAYACPOLE из файла фона")
    log.tool("Bash", {"command": "sleep 1", "run_in_background": True}, "Command running in background with ID: c8y2", backgroundTaskId="c8y2")
    log.tool("TaskOutput", {"task_id": "c8y2"}, "обычный фон")
    log.tool("mcp__drive__read", {"id": "1"}, "ZAYACPOLE из службы", error=True)
    log.tool("Edit", {"file_path": f"{world.project}/settings.py", "old_string": "a", "new_string": "b"}, "ok",
             structuredPatch=[{"oldStart": 1, "newStart": 1, "lines": ["-DB_PASS = 'zayacpole'", "+DB_PASS = 'volkvlesu'", f"+T = '{TOKEN}'", " дальше"]}])
    world.watch()
    whole = json.dumps(world.made(), ensure_ascii=False)
    judge("ZAYACPOLE" not in whole and "обычный фон" in whole, "вывод фоновой команды с секретом скрыт и там, где его дочитали")
    judge(not any(piece in whole for piece in ("zayacpole", "volkvlesu", TOKEN[4:])) and "дальше" in whole, "правка настроек: паролей нет, слова целы")
    world.masks.known_values = (lambda keep: lambda: {*keep(), PHRASE})(world.masks.known_values)
    world.helper(LATE, 1, description=f"Вход {PHRASE}").says(text("Привет"), ago=0)
    made = world.index.Index(world.logs, world.panel, world.index.own_dir())
    made.turn(world.lives(HELPER, LATE), time.time())
    judge(PHRASE not in (world.panel / "live.json").read_text() and world.rows()[LATE]["имя"].startswith("Вход"), "значение хранилища в имени работы закрыто")


TIGER = "tigrpole"                                                # не-секрет: слово, которого маска по форме не узнает
KEY_BODY = [base64.b64encode(bytes((i * 73 + 41 + n) % 256 for i in range(48))).decode() for n in range(3)]
SIGNED = "eyJhbGciOiJIUzI1NiJ9." + packed('{"sub":"ivan","exp":99}').rstrip("=") + ".s5Gd_9kQ-x2LmPq7RtVw"   # не-секрет: придуман для пробы
# Каждая запись — способ соединить слово о секрете со значением; значение везде одно.
WRITTEN = {
    "yaml блоком": "password: >-\n    {}", "поле value": "- name: DB_PASSWORD\n  value: {}", "поле value в json": '{{"name": "API_KEY", "value": "{}"}}',
    "json в json": '{{\\"password\\": \\"{}\\"}}', "passcode": '"passcode": "{}"', "соль": "AUTH_SALT={}", "длинное имя": "DB_PASSWORD_FOR_MAIN_READER={}", "ключ команды": "ExecStart=/usr/bin/x --password {} --port 1",
    "redis-cli": "redis-cli -a {} ping", "docker login": "docker login -u a -p {} reg", "chpasswd": "echo 'root:{}' | chpasswd", "sshpass": "sshpass -p '{} les' ssh h",
    "sql": "ALTER USER u WITH PASSWORD '{}';", "identified by": "CREATE USER u IDENTIFIED BY '{}'", "сравнение": 'if password == "{}":', "тег": "<password>{}</password>", "стрелка": "'password' => '{}'",
    "таблица": "| пароль | {} |", "коммит": "Сменить пароль базы на {}", "тире": "пароль от базы — {}", "пароль для": "Пароль для входа: {}", "логин и пароль": "логин/пароль: admin / {}", "ключ доступа": "ключ доступа = {}",
    "подпись в адресе": "GET /f?sig={}&x=1", "код в адресе": "GET /cb?code={}&state=1", "заголовок в трассировке": "{{'Authorization': 'Bearer {}'}}", "кука в json": '"cookie": "sid={}"', "кука curl": "curl -b 'sid={}' x",
    "куки в коде": "cookies={{'sid': '{}'}}", "файл кук": "x.ru\tFALSE\t/\tTRUE\t0\tsid\t{}", "git diff .env": "diff --git a/.env b/.env\n@@ -1 +1 @@\n+FOO={}\ndiff --git a/x b/x\n+ok", "grep .env": "my-app/.env:3:FOO={}", "соседние строки grep": "my-app/.env-4-FOO={}",
    "head .env": "==> .env <==\nFOO={}\n\n==> x.py <==\nok",
}
KEY_PARTS = {"снятые строки ключа": "\n".join(f"-{line}" for line in KEY_BODY), "порция из середины": "\n".join(KEY_BODY), "последняя строка ключа": "x7Gh2kLp9Q==\n-----END RSA PRIVATE KEY-----",
             "ключ PGP": "-----BEGIN PGP PRIVATE KEY BLOCK-----\n\nx7Gh2kLp9Q\n-----END PGP PRIVATE KEY BLOCK-----", "JWT": f"t {SIGNED}", "JWT через строку": f"{SIGNED[:30]}\n{SIGNED[30:]}"}
GIT_HASH = "54c74b5f50a1b2c3d4e5f60718293a4b5c6d7e8f"                # не-секрет: номер коммита
MEANT = ["key: value", "for key, value in rows.items():", "token: str = ''", "if password is None:", "password is required", "пароль не нужен, ключ лежит в хранилище", "пароль — обычное слово", "max_tokens=4096", "x --max-tokens 4096",
         "| токенов | задач |", "| --- | --- |", "echo a | base64", "cookie: str", "впиши <токен>, затем запусти", "README.md:3: login", "Dev-Map: hr.proba", "index 7990aff0b..df1a6428c 100644", "diff --git a/x.py b/x.py\n+ok", "Ran 154 tests in 12.345s"]


@case("поздние")
def late(world: World) -> None:
    mask = world.mask
    lost = [name for name, sample in WRITTEN.items() if TIGER in mask.text(sample.format(TIGER))]
    judge(not lost, f"записей секрета {len(WRITTEN)}, показаны: {lost}")
    pieces = [*(line[5:25] for line in KEY_BODY), "x7Gh2kLp9Q", SIGNED[32:50], SIGNED[-15:]]
    judge(not (seen := [name for name, sample in KEY_PARTS.items() if any(piece in mask.text(sample) for piece in pieces)]), f"куски ключа и JWT закрыты: {seen}")
    judge(not (spoiled := [line for line in MEANT if mask.text(line) != line]), f"обычные строки целы: {spoiled}")
    judge(mask.text(f"хеш {GIT_HASH}") == f"хеш {GIT_HASH[:9]}[скрыто: хеш]", "хеш коммита узнаваем")
    world.gather()
    log = world.log
    moved = "Command did not complete within its 120s timeout and was moved to the background (ID: {}). Output is being written to: /tmp/tasks/{}.output"
    log.tool("Bash", {"command": "cat /srv/x/secrets/bot"}, moved.format("d9z3", "d9z3"))
    log.tool("Bash", {"command": "tail -5 /tmp/tasks/d9z3.output"}, "ZAYACPOLE из фона по сроку")
    log.user("<task-notification><task-id>d9z3</task-id><result>ZAYACPOLE извещение</result></task-notification>", origin={"kind": "task-notification"})
    log.user("Note: /tmp/tasks/d9z3.output changed on disk: ZAYACPOLE без пометки")
    log.tool("Monitor", {"command": "tail -f /srv/x/secrets/log"}, "Monitor started (task e1w4, timeout 300000ms)")
    log.tool("TaskOutput", {"task_id": "e1w4"}, "ZAYACPOLE из наблюдателя")
    log.tool("Bash", {"command": "sleep 200"}, moved.format("f2v5", "f2v5"))
    log.tool("Bash", {"command": "tail -5 /tmp/tasks/f2v5.output"}, "обычный фон по сроку")
    log.tool("Bash", {"command": "cat /srv/x/secrets/base"}, "DB_PASSWORD=Volk-v-lesu\nMODE=production")
    log.tool("Bash", {"command": "cat /srv/x/secrets/one"}, "Lisa-v-pole\n")
    log.says(text("Готово: в файле Volk-v-lesu и Lisa-v-pole, режим production"), ago=0, stop="end_turn")
    world.watch()
    whole = json.dumps(world.made(), ensure_ascii=False)
    judge("ZAYACPOLE" not in whole and "обычный фон по сроку" in whole, "ушедшая в фон по сроку команда с секретом скрыта везде")
    judge("Volk-v-lesu" not in whole and "Lisa-v-pole" not in whole and "режим production" in whole, "прочитанное из секрета и повторённое в ответе закрыто")


OWNER_LINE = "exec /bin/cat '{self.dir}/services'"
SEEN = [OWNER_LINE, "#!/usr/bin/env python3", "ls /etc/systemd/system /tmp/tmp.Ab/x.log", "cat /proc/12/status > /dev/null 2>&1", "bash ./scripts/x.sh ../lib/y.py", "f'{root}/scripts/lib/a.py'", "PATH=/usr/local/bin:/usr/bin",
        "$(pwd)/scripts/lib", "ls /tmp/*/logs/a", "-/usr/bin/python3", "FILE_PATH.sub(\"(файл)\", MAIL.sub(\"(почта)\", text))", "cat /etc/harness/install.conf", "scripts/*/lib/x.py", "/usr/lib/python3/token.py",
        "tail -5 /var/log/harness/x.log", "ls /opt/tool/bin /mnt/disk/a", "cat /home/ya/x/notes.txt ~/x/y.md $HOME/x/y.md", "GET /api/v1/x", "fetch('/puls/vid/agents/list')", "POST /api/v1/token/refresh", "/api/users/{id}/keys",
        "/var/lib/docker/volumes/web_data/_data", "a = '/opt/x' + '/var/cache/y/z.bin'", "src/home/page.tsx", "/home/ya/.claude/projects/x/memory.md", "s/a/b/", "text/html; application/json", "и/или", "токен/ключ", "1/2",
        "/tmp/claude-1/7569f4a1-4697-4f9c-a144-6270a5e1f835/x.py", "COPY --from=build /app/dist /srv", "/var/www/", "https?://", "docker-compose.dev.yml", "./docker-compose.dev.yml", "re.compile(r'/(?:[\\w.@+-]+/)+')", "//comment", "a // b"]
# Путь и кусок, которого на экране быть не должно.
UNSEEN = {"/home/ivan/x/notes.txt": "ivan", "+/home/ivan/x": "ivan", "**/home/ivan/x**": "ivan", "/home/*/zayac/pole": "zayac", "/home/{user}/zayac/pole": "zayac", "+/home/{user}/zayac/pole": "zayac", "~ivan/zayac/pole": "zayac",
          "/srv/zayac/app/x.py": "zayac", "/var/www/zayac/x.py": "zayac","/root/zayac/x": "zayac", "/etc/firma/token.txt": "firma", "/etc/zayac/secrets/bot": "zayac", "/etc/ssl/zayac.key": "zayac",
          "/etc/zayac/.env": "zayac", "/tmp/zayac/id_rsa": "zayac", "/run/secrets/zayac": "zayac", "/etc/nginx/sites-enabled/zayac.ru.conf": "zayac", "/tmp/../home/ivan/x": "ivan", "../../home/ivan/x": "ivan", "/proc/1/root/home/ivan/x": "ivan",
          "/tmp/claude-1/-home-ivan-zayac/a/b": "zayac", "$(dirname /home/ivan/x)/zayac/pole": "zayac", "{/home/ivan/x}": "ivan", "/tmp/.ssh/zayac": "zayac", "/etc/letsencrypt/live/zayac.ru/fullchain.pem": "zayac"}
OLD_SIGNS = re.compile(r"\((?:файл|файл секрета|почта|ключ|адрес|телефон|карта)\)|<СКРЫТО>")


@case("код")
def code_view(world: World) -> None:
    mask = world.mask
    judge(mask.text(OWNER_LINE) == OWNER_LINE, f"строка владельца как в файле: {mask.text(OWNER_LINE)}")
    judge(not (spoiled := [mask.text(line) for line in SEEN if mask.text(line) != line]), f"команды и пути видны как есть, {len(SEEN)}: {spoiled}")
    shown = {line: mask.text(line) for line in UNSEEN}
    judge(not (lost := [line for line, piece in UNSEEN.items() if piece in shown[line] or "[скрыто: " not in shown[line]]), f"закрытых путей {len(UNSEEN)}, показаны: {lost}")
    root = world.project
    lines = {f"cd {root} && ls {root}/": "cd . && ls .", f"python3 {root}/scripts/x.py": "python3 scripts/x.py", f"cat '{root}/.claude/worktrees/agent-1/a/b.py'": "cat 'a/b.py'", f"ls {root}/{{name}}/a/b": "ls {name}/a/b"}
    judge(not (wrong := [mask.text(line) for line, wanted in lines.items() if mask.text(line) != wanted]), f"пути проекта — от корня: {wrong}")
    signs = {"/home/ivan/x": "[скрыто: путь]", LEAKS["почта"]: "[скрыто: почта]", LEAKS["ключ"]: "[скрыто: ключ]", STORED: "[скрыто: ключ]", LEAKS["адрес"]: "[скрыто: адрес]", OWN_LEAKS["телефон"]: "[скрыто: телефон]",
             f"TOKEN={LEAKS['ключ']} x": "TOKEN=[скрыто: ключ] x"}
    judge(not (wrong := [mask.text(value) for value, wanted in signs.items() if mask.text(value) != wanted]), f"пометка одна на всё скрытое: {wrong}")
    names = {"/tmp/x/y.py": "/tmp/x/y.py", f"{root}/a/x.py": "a/x.py", "/srv/other/deep/src/y.py": "[скрыто: путь]/deep/src/y.py", "/home/ivan/x.txt": "[скрыто: путь]/x.txt", f"{root}/.env": "[скрыто: путь]"}
    judge(not (wrong := [mask.path(value) for value, wanted in names.items() if mask.path(value) != wanted]), f"имена файлов: {wrong}")
    world.gather()
    edited = [" def start(self):", f"-    {OWNER_LINE}", f"+    {OWNER_LINE} 2>/dev/null", "+    a = '/home/ivan/x/notes.txt'", f"+    b = '{LEAKS['почта']}'"]
    for name, piece in (("clean.py", edited[:3]), ("mixed.py", edited)):
        world.log.tool("Edit", {"file_path": f"{root}/{name}", "old_string": "a", "new_string": "b"}, "ok", structuredPatch=[{"oldStart": 1, "newStart": 1, "lines": piece}])
    world.log.tool("Edit", {"file_path": f"{root}/rooted.py", "old_string": "a", "new_string": "b"}, "ok", structuredPatch=[{"oldStart": 1, "newStart": 1, "lines": [f"+x = '{root}/a.py'"]}])
    world.watch()
    made = world.made()
    edits = {row["имя"]: made[f"f{row['n']}"]["правки"][0] for row in made["head"]["файлы"]}
    judge([line for _, line in edits["clean.py"]["строки"]] == edited[:3] and edits["clean.py"]["как"] == "правка", "правка без скрытого — знак в знак, без пометки")
    judge([line for _, line in edits["mixed.py"]["строки"]][:3] == edited[:3] and edits["mixed.py"]["как"] == "правка · скрыто мест: 2", f"скрытое в правке сосчитано над ней: {edits['mixed.py']['как']}")
    judge(edits["rooted.py"]["как"] == "правка · пути показаны от корня проекта", f"укороченный путь проекта назван: {edits['rooted.py']['как']}")
    judge(made["c0"]["текст"].startswith("скрыто мест: 1\n") and made["c1"]["текст"].startswith("diff --git"), "над правкой коммита — тот же счёт")
    whole = json.dumps(made, ensure_ascii=False)
    judge(not (old := set(OLD_SIGNS.findall(whole))) and "[скрыто: ключ]" in whole, f"прежних пометок на экране нет: {old}")
    import overview
    judge(overview.cleaner()(f"/etc/a/b {LEAKS['почта']}") == "(файл) (почта)", "маска остальных экранов прежняя")


@case("сверка")
def audit(world: World) -> None:
    """Сверка на настоящих журналах сама обязана видеть утечку и искажение."""
    import neighbor
    check = neighbor.модуль("check-agents-feeds")
    judge(check.same("a [скрыто: путь] b [скрыто: ключ]", "a /home/ivan b xyz") and check.same("a b", "a b"), "правка, скрытая только под пометками, совпала с файлом")
    judge(not any((check.same("a [скрыто: путь] c", "a /home/ivan b"), check.same("a (файл)", "a /bin/cat"), check.same("[скрыто: ключ] b [скрыто: ключ]", "x c y"))), "искажённая правка поймана")
    kept, argv = world.masks.Mask._exact, sys.argv
    sys.argv = ["сверка", "--лент", "9", "--правок", "1"]
    try:
        clean = check.main()
        world.masks.Mask._exact = lambda self, text: text
        leaking = check.main()
    finally:
        world.masks.Mask._exact, sys.argv = kept, argv
    judge((clean, leaking) == (0, 1), f"журналы стенда чисты, с отключённым вырезанием утечка найдена: {clean}, {leaking}")


SHORT = "q7Xk2Vn9Bd"                                             # не-секрет: пропуск короче предела общей маски
# Запись пути и кусок, которого на экране быть не должно. {S} — хранилище стенда, {R} — его корень.
FORBIDDEN = {
    "хранилище": ("cat {S}/zametki/obychnoe.txt", "obychnoe"), "само хранилище": ("ls {S}", "секреты"), "имя из хранилища без пути": (f"файл {VAULT_NAME} лежит там", "hvost"),
    "имя из хранилища внутри слова": (f"mv old-{VAULT_NAME}.bak x", "hvost"), "имя из хранилища в чужом каталоге": (f"cp x /var/tmp/{VAULT_NAME}", "hvost"), "ссылка в хранилище": ("cat {R}/ssylka/obychnoe.txt", "obychnoe"), "ссылка в ls": ("pole -> {S}/zametki/obychnoe.txt", "obychnoe"),
    "через ~": ("cat ~/secrets/zayac", "zayac"), "через $HOME": ("cat $HOME/secrets/zayac", "zayac"), "через ${HOME}": ('cat "${HOME}/.secrets/zayac"', "zayac"), "переменная хранилища": ('cat "$SECRETS_DIR/zayac"', "zayac"),
    "переменная в f-строке": ("open(f'{secrets_dir}/zayac')", "zayac"), "относительный": ("cat ../secrets/zayac", "zayac"), "через точки": ("/var/log/../../etc/zayac/secrets/x", "zayac"), "двойная черта": ("/home//ivan//zayac", "zayac"),
    "экранированный": ("s/\\/home\\/ivan\\/zayac/x/", "zayac"), "в адресе страницы": ("?f=%2Fhome%2Fya%2Fsecrets%2Fzayac", "zayac"), "частями через /": ("ROOT / 'secrets' / 'zayac'", "zayac"),
    "частями через join": ("os.path.join(home, 'secrets', 'zayac')", "zayac"), "частями от переменной": ("SECRETS_DIR / 'zayac'", "zayac"), "в диффе": ("+++ b/secrets/zayac", "zayac"), "в правке": ("+cat /home/ya/secrets/zayac", "zayac"),
    "сертификат": ("ssl_certificate /etc/ssl/certs/zayac.pem;", "zayac"), "ключ сертификата": ("/opt/web/zayac.key", "zayac"), "хранилище ключей": ("/opt/web/zayac.p12", "zayac"), "ключ ssh": ("ssh -i /opt/zayac/id_ed25519 h", "zayac"),
    "каталог ssh": ("cat /home/ya/.ssh/zayac", "zayac"), "учётка облака": ("cat /home/ya/.aws/zayac", "zayac"), ".env в /opt": ("cat /opt/zayac/.env.production", "zayac"), "учётные данные": ("/var/lib/credentials/zayac", "zayac"),
    "список токенов": ("/var/lib/web/zayac-tokens.json", "zayac"), "ключ в имени файла": (f"/var/log/web/{SHORT}.log", SHORT), "ключ в имени каталога": (f"/opt/{SHORT}/x.py", SHORT), "токен в пути запроса": (f"GET /api/v1/files/{SHORT[:8]}", SHORT[:8]),
    "токен за словом": ("GET /api/token/zay12", "zay12"), "uuid в пути запроса": ("GET /api/open/7569f4a1-4697-4f9c-a144-6270a5e1f835", "4697"), "вебхук": ("POST /services/T01ABCD/B02EFGH/x9Kd2", "B02EFGH"),
    "вебхук целиком": (f"https://hooks.firma.example/services/T01/B02/{SHORT}", SHORT), "путь бота": ("/bot123456789:AAH-x9Kd2Lm4Qp7Rs1Tv6Wy8Zb3Cf5Gh0/getUpdates", "x9Kd2"), "путь запроса у своего узла": (f"curl localhost:8080/hook/{SHORT}", SHORT),
    "ключ с дефисами": ("/opt/web/q7X-k2V-n9B-d4F.txt", "k2V"), "чужой проект в журналах": ("/var/log/sosedpole/x.log", "sosedpole"), "чужой проект в своём доме": ("/home/ya/sosedpole-shots/x.png", "sosedpole"),
    "чужой проект журналов Claude": ("/home/ya/.claude/projects/-var-www-zayac/x.jsonl", "zayac"), "чужой дом в $()": ("$(ls /srv/zayac/a)/x", "zayac"), "чужой дом за ключом команды": ("gcc -I/home/ivan/zayac x.c", "zayac"),
    "перевод строки знаками": ('{"a": "x\\n/home/ivan/zayac"}', "zayac"), "чужой дом в диффе": ("--- a/home/ivan/zayac", "zayac"),
    "дом из архива": ("home/ivan/zayac", "zayac"), "сайт в журналах": ("/var/log/nginx/zayac.ru.access.log", "zayac"),
}


@case("пути")
def paths(world: World) -> None:
    mask, vault = world.mask, str(world.root / "секреты")
    lost = []
    for name, (sample, piece) in FORBIDDEN.items():
        shown = mask.text(sample.replace("{S}", vault).replace("{R}", str(world.root)))
        if piece in shown or "[скрыто: " not in shown:
            lost.append(name)
    judge(not lost, f"запретных путей {len(FORBIDDEN)}, показаны: {lost}")
    doubted = {f"/var/log/web/{SHORT}.log": "/var/log/web/[скрыто: ключ]", "/var/log/nginx/zayac.ru.access.log": "/var/log/nginx/[скрыто: путь]", f"/api/v1/files/{SHORT}/meta": "/api/v1/files/[скрыто: ключ]/meta"}
    judge(not (wrong := [mask.text(line) for line, wanted in doubted.items() if mask.text(line) != wanted]), f"сомнительное имя закрыто, путь остался: {wrong}")
    work = world.masks.secret_work
    judge(work("Bash", {"command": f"cat {world.root}/ssylka/obychnoe.txt"}) and work("Bash", {"command": "cd secrets && cat zayac"}) and not work("Bash", {"command": f"cat {world.root}/спека.md"}),
          "чтение хранилища по ссылке и из его каталога узнано")
    usual = [f"git show {GIT_HASH}", f"git -C /opt/x log --oneline {GIT_HASH}..{GIT_HASH}", f"git diff {GIT_HASH} -- a.py", f"commit {GIT_HASH}", f"parent {GIT_HASH}", f"(cherry picked from commit {GIT_HASH})"]
    judge(not (wrong := [mask.text(line) for line in usual if mask.text(line) != line]), f"хеш коммита в команде git целиком: {wrong}")
    other = [f"x {GIT_HASH}", f"TOKEN={GIT_HASH}", f"git clone https://x:{GIT_HASH}@github.com/a/b", f"git config x.y {GIT_HASH}", f"git show {GIT_HASH}{GIT_HASH[:24]}"]
    judge(not (wrong := [number for number, line in enumerate(other) if GIT_HASH in mask.text(line)]), f"в прочих местах хвост хеша закрыт: {wrong}")
    judge(GIT_HASH[9:] not in world.masks.Mask({GIT_HASH}).text(f"git show {GIT_HASH}"), "хеш, который знает хранилище, закрыт и в команде git")
    started = time.process_time()
    mask.text("/a" * 9000 + " " + "{a}/" * 4000 + " " + "$(" * 4000 + " " + "\\/" * 4000 + " " + "../" * 4000 + "join(" * 2000)
    judge((spent := time.process_time() - started) < 1.5, f"подобранный путь маску не вешает: {spent:.2f} с")


@case("разрез")
def cuts(world: World) -> None:
    mask = world.mask
    long = "начало " + "слово " * 3000 + "конец"
    shown, gone = mask.cut(long, 4000)
    judge(shown.startswith("начало") and shown.endswith("конец") and len(shown) < 4100 and f"вырезано {gone} знаков" in shown and gone > 13_000, f"середина вырезана и названа: {gone}")
    leaks = 0
    for shift in range(0, 60):
        for words in ("я" * (2960 + shift) + f" {LEAKS['ключ']} " + "ю " * 2000, "ю " * 2000 + f" {LEAKS['ключ']} " + "я" * (960 + shift),
                      "я" * (2960 + shift) + f" {LEAKS['вход без приметы']} " + "ю " * 2000,
                      "ю " * 3000 + "\nпароль:\nKot-Vaska77\n" + "я" * (930 + shift)):
            shown, _ = mask.cut(words, 4000)
            leaks += any(piece in shown for piece in ("a1B2a1B2", "Vaska77", LEAKS["вход без приметы"][:12]))
    judge(not leaks, f"ключ и пароль на месте разреза половиной не остались: {leaks}")
    key = "ю " * 1500 + "-----BEGIN RSA PRIVATE KEY-----\n" + "\n".join(["Mzab/cd+ef12"] * 400) + "\n-----END RSA PRIVATE KEY-----\nпосле"  # не-секрет: образец пробы
    judge("Mzab" not in mask.cut(key, 4000)[0], "конец частного ключа, чьё начало вырезано, не показан")
    started = time.process_time()
    mask.cut("Ab1/" * 250_000, 4000)
    mask.cut("a-1." * 250_000, 4000)
    judge((spent := time.process_time() - started) < 1.5, f"мегабайт без пробелов не вешает маску: {spent:.2f} с")


@case("указатель")
def index(world: World) -> None:
    made = world.gather()
    rows = world.rows()
    judge(set(rows) == {SESSION, SERVICE, HELPER, CHILD, OLD}, f"все журналы в указателе: {len(rows)}")
    helper = rows[HELPER]
    judge((helper["имя"], helper["задача"], helper["модель"], helper["родитель"], helper["сессия"]) == ("Помощник a1", "hr.proba", "claude-proba-5", None, SESSION), "имя, задача, модель, сессия")
    judge(rows[CHILD]["родитель"] == HELPER and re.fullmatch(r"Смена \d\d\.\d\d в \d\d:\d\d · Смена пробы", rows[SESSION]["имя"]) and rows[SERVICE]["вид"] == "служба", "дерево, имя сессии, служба отдельно от смены")
    judge(helper["токены"] == 60 * helper["ответов"] and helper["ответов"] == 14, f"расход ответа из двух строк сосчитан раз, повторное чтение не в счёт: {helper['токены']}, ответов {helper['ответов']}")
    judge((helper["идёт"], rows[CHILD]["идёт"], rows[OLD]["конец"], rows[CHILD]["конец"]) == (True, False, "оборвался", "закончил"), "живой, закончивший и оборвавшийся различимы")
    judge(rows[SESSION]["идёт"] and not rows[SERVICE]["идёт"], "живая сессия — та, что пишет")
    judge(not {"файл", "папка", "название", "место"} & set(helper), "пути и сырое имя в показываемое не попали")
    mode, own = ((place / name).stat().st_mode & 0o777 for place, name in ((world.panel, "live.json"), (world.index.own_dir(), "active.json")))
    place = world.index.own_dir().stat().st_mode & 0o777
    judge((mode, own, place, world.panel.stat().st_mode & 0o7777) == (0o640, 0o600, 0o700, 0o2770), f"права: показываемое {mode:o}, своё {own:o} в каталоге {place:o}")
    judge(not made.turn(world.lives(HELPER), time.time()), "новостей нет — ничего не пишется")
    world.log.says(text("Ещё"), ago=0, tokens=(1, 1, 1))
    judge(made.turn(world.lives(HELPER), time.time()) and world.rows()[HELPER]["токены"] == helper["токены"] + 3, "дочитано только новое")
    world.helper(LATE, 1, description=f"Новый {LEAKS['ключ']}").says(text("Привет"), ago=0)
    made.turn(world.lives(HELPER, LATE), time.time())
    name = world.rows()[LATE]["имя"]
    judge(name.startswith("Новый") and LEAKS["ключ"] not in name, "новый помощник виден сразу, ключ в имени закрыт")
    Log(world.path(OLD), str(world.project)).says(text("Продолжил"), ago=0, stop="end_turn")
    made.turn(world.lives(HELPER, OLD), time.time())
    row = world.rows()[OLD]
    judge(row["идёт"] and row["ответов"] == 2, "продолженный помощник вернулся из архива со своим счётом")
    os.utime(world.index.own_dir() / "archive.json", (1, 1))
    record = {**world.index.fresh(Path("x.jsonl")), "с": at(5), "название": f"Переход на аккаунт {LEAKS['ключ']}"}
    judge(re.fullmatch(r"Смена \d\d\.\d\d в \d\d:\d\d", made.row(record, True)["имя"]), "имя смены, которое съела маска, — дата и час начала")
    made.turn({}, time.time() + 2 * 3600)
    kept = json.loads((world.index.own_dir() / "active.json").read_text())["живые"]
    judge(not kept and world.rows()[HELPER]["токены"] == helper["токены"] + 3 and set(world.rows()) == {*rows, LATE}, "замолчавшие ушли в архив и не потерялись")


@case("лента")
def feed(world: World) -> None:
    world.gather()
    live = world.watch()
    made = world.made()
    shown = events(made)
    judge([e["n"] for e in shown] == list(range(len(shown))) and shown[0]["вид"] == "задание" and shown[-1]["вид"] == "ответ", f"по порядку, от задания до ответа: {len(shown)}")
    judge(made["head"]["размышления"] == {"всего": 2, "с_текстом": 1, "знаков": len(f"Думаю про {STORED}")} and sum(e["вид"] == "мысль" for e in shown) == 1, "записанное размышление показано, пустое только сосчитано")
    read = next(e for e in shown if e["вид"] == "чтение" and not e.get("скрыто"))
    judge(read["текст"] == "scripts/x.py" and read["вывод"] is None, "чтение — одной строкой, без содержимого")
    big = next(e for e in shown if e.get("вырезано"))
    judge(big["вывод"].endswith("последняя") and big["вырезано"] > 20_000, "длинный вывод: конец виден, вырезанное названо")
    judge(made["head"]["итог"]["текст"].startswith("Итог: сделано"), "итог — последний ответ")
    world.log.tool("Bash", {"command": "true"}, "вышло")
    world.log.says(text("Дописал"), ago=0)
    while live.step():
        pass
    judge(events(world.made())[-1]["текст"] == "Дописал", "живой дописывается")
    order, put = [], live.put
    live.put = lambda name, value: (order.append(name), put(name, value))
    for number in range(100):
        world.log.says(text(f"Шаг {number}"), ago=0)
    while live.step():
        pass
    parts = [int(name) for name in order if name.isdecimal()]
    judge(parts == sorted(parts, reverse=True) and len(parts) > 2, f"последняя порция готовится первой: {parts}")
    judge(max(len(part["события"]) for name, part in world.made().items() if name.isdecimal()) == world.feed.PORTION, "порция не больше предела")


@case("файлы")
def files(world: World) -> None:
    world.gather()
    live = world.watch()
    made = world.made()
    listed = {row["имя"]: row for row in made["head"]["файлы"]}
    judge(set(listed) == {"scripts/x.py", "scripts/new.py", "[скрыто: путь]/deep/src/y.py"}, f"файлы: {sorted(listed)}")
    judge((listed["scripts/x.py"]["плюс"], listed["scripts/x.py"]["минус"], listed["scripts/new.py"]["плюс"]) == (5, 1, 2), "строки сосчитаны")
    fresh = made[f"f{listed['scripts/new.py']['n']}"]["правки"][0]
    judge(fresh["как"] == "новый файл" and fresh["строки"] == [[1, "+раз"], [2, "+два"]], "новый файл показан целиком, с номерами")
    shell = made[f"f{listed['[скрыто: путь]/deep/src/y.py']['n']}"]["правки"][0]
    judge(shell["как"] == "команда" and shell["строки"] == [[1, "-а"], [1, "+б"]], "правка командой: было и стало")
    shown, more, _ = live.edit_lines([[n, f"+строка {n}"] for n in range(1000)], 40_000)
    judge(len(shown) == 400 and more == 600, "длинная правка обрезана, остаток назван")
    cut, _, _ = live.edit_lines([[1, "+" + "ю" * 39_980 + " " + LEAKS["ключ"]]], 40_000)
    judge("ghp_" not in cut[0][1], "ключ на краю правки половиной не остался")


@case("коммиты")
def commits(world: World) -> None:
    world.gather()
    world.watch()
    head = world.made()["head"]
    judge([row["тема"] for row in head["коммиты"]] == ["Правка: вторая строка", "Новый файл"], "коммит из журнала и коммит ветки, без повтора")
    judge(head["коммиты_готовы"], "голова говорит, что коммиты уже прочитаны")
    judge((head["коммиты"][0]["плюс"], head["коммиты"][0]["файлов"], head["ветка"]["слита"], head["ветка"]["вершина"]) == (2, 1, "нет", world.second[:9]), "строки, вершина, ещё не слита")
    world.git("checkout", "-q", "-b", "очередь", "master")
    world.commit("c.txt", "соседний\n", "Сосед")
    for ident, state in ((world.first, "частью"), (world.second, "да")):
        world.git("checkout", "-q", "очередь")
        world.git("cherry-pick", ident)
        world.git("checkout", "-q", "master")
        world.git("merge", "-q", "--ff-only", "очередь")
        world.watch()
        judge(world.made()["head"]["ветка"]["слита"] == state, f"очередь пересобрала коммиты под новыми номерами: слита — {state}")
    asked, live = [], world.watch()
    git, live.git_at = live.git, 0.0
    live.git = lambda *arguments: (asked.append(arguments[0]), git(*arguments))[1]
    live.git_at = time.monotonic() - world.feed.GIT_EVERY_S - 1
    while live.step():
        pass
    judge(asked and "show" not in asked and len(asked) <= 5, f"повтор раз в минуту коммиты заново не читает: {asked}")
    record = dict(world.index.find(HELPER), ветки=[])
    keep, world.index.find = world.index.find, lambda key: record
    world.watch()
    world.index.find = keep
    judge(world.made()["head"]["ветка"]["имя"] == "worktree-agent-proba", "работал из общего дерева — ветка названа по коммиту")
    world.git("branch", "-D", "worktree-agent-proba")
    world.watch()
    head = world.made()["head"]
    judge(head["ветка"]["вершина"] is None and head["ветка"]["слита"] == "да", "ветку убрали — слияние видно по коммитам журнала")


@case("зритель")
def viewer(world: World) -> None:
    world.gather()
    for name in (f"{HELPER}.want", "..want", "zzzzzzzzzzzz.want"):
        write(world.panel / name, "")
    (world.panel / f"{CHILD}.want").symlink_to(world.root / "install.conf")
    judge(set(world.index.wanted(world.panel, time.time())) == {HELPER, "zzzzzzzzzzzz"}, "отметка — обычный файл с номером, ссылка и чужое имя не берутся")
    seen, step = {}, world.feed.Feed.step

    def watched(live):
        busy = step(live)
        seen.update({path.name: path.stat().st_mode & 0o777 for path in world.panel.glob(f"{HELPER}.*.json")})
        return busy
    world.feed.Feed.step = watched
    try:
        world.feed.serve(world.panel, world.logs, world.mask, str(world.project), until=time.time() + 4)
    finally:
        world.feed.Feed.step = step
    judge(f"{HELPER}.head.json" in seen and set(seen.values()) == {0o640}, f"лента готовилась, права 640: файлов {len(seen)}")
    judge(not list(world.panel.glob(f"{HELPER}.*.json")), "процесс ушёл — файлов ленты не осталось")
    old = write(world.panel / f"{OLD}.head.json", "{}")
    os.utime(old, (1, 1))
    world.index.tidy(world.panel, time.time())
    judge(not old.exists() and (world.panel / "index.json").exists() and (world.panel / f"{HELPER}.want").exists(), "остаток убитого процесса убран, нужное цело")


@case("соседи")
def neighbours(world: World) -> None:
    world.gather()
    keys = [HELPER, CHILD, OLD, SESSION]
    begun, looked = [], []
    begin, find = world.feed.Feed.begin, world.index.find
    world.feed.Feed.begin = lambda live: (begun.append(live.record["id"]), begin(live))[1]
    world.index.find = lambda key: (looked.append(key), find(key))[1]
    tick = {"n": 0}

    def step(live):
        """Экран каждого зрителя обновляет отметку в свой черёд: самым свежим бывает любой из четырёх."""
        tick["n"] += 1
        write(world.panel / f"{keys[tick['n'] % 4]}.want", "")
        return False
    keep, world.feed.Feed.step = world.feed.Feed.step, step
    write(world.panel / "zzzzzzzzzzzz.want", "")
    try:
        world.feed.serve(world.panel, world.logs, world.mask, str(world.project), until=time.time() + 2)
        for key in keys:
            write(world.panel / f"{key}.want", "")
        world.feed.serve(world.panel, world.logs, world.mask, str(world.project), until=time.time() + 4)
    finally:
        world.feed.Feed.step, world.feed.Feed.begin, world.index.find = keep, begin, find
    judge(len(begun) == 3, f"четверо зрителей: лент начато {len(begun)}, начатая не бросается")
    judge(1 <= looked.count("zzzzzzzzzzzz") <= 2, f"неизвестный номер спрошен раз за процесс, а не каждый круг: {looked.count('zzzzzzzzzzzz')}")


@case("отметка")
def foreign_mark(world: World) -> None:
    import settings
    import state
    import task_manager
    world.gather()
    world.watch()
    touch = Path.touch

    def foreign(path, *arguments, **named):
        """Файл другой учётки 0644: время ему ставит только владелец. Второй учётки у пробы нет."""
        if path.exists() and path.read_bytes() == b"other":
            raise PermissionError(1, "чужой файл")
        return touch(path, *arguments, **named)
    folder = settings.состояние_дир()
    remote, task_manager._has_second = task_manager._has_second, lambda: True
    marks = [folder / "live-map.viewer", folder / task_manager.SECOND_VIEWER, world.panel / "screen.want", world.panel / f"{HELPER}.want"]
    for mark in marks:
        mark.write_bytes(b"other")
        os.utime(mark, (1, 1))
    Path.touch = foreign
    try:
        codes = [world.stand.data(address)[0] for address in ("/agenty", f"/agenty?агент={HELPER}", "/task-manager?server=second")]
        judge(codes[:2] == [200, 200] and all(time.time() - mark.stat().st_mtime < 60 for mark in marks), f"отметка чужой учётки заведена заново: {codes}")
        folder.chmod(0o500)
        world.panel.chmod(0o500)
        for mark in marks:
            os.utime(mark, (1, 1))
        if os.getuid():
            Path.touch = lambda *_a, **_n: (_ for _ in ()).throw(PermissionError(1, "нельзя"))
            judge(world.stand.data("/agenty")[0] == 200 and not state.mark(marks[0]), "отметку не поставить — список всё равно открыт")
            code, body = world.stand.data(f"/agenty?агент={HELPER}")
            judge(code == 503 and "отметк" in body["нет данных"], "ленту без отметки готовить некому — сказано почему")
    finally:
        Path.touch, task_manager._has_second = touch, remote
        folder.chmod(0o2770)
        world.panel.chmod(0o2770)


SHOTS = {"derevo": "/agenty", "agent": f"/agenty?агент={HELPER}", "fajl": f"/agenty?агент={HELPER}&файл=0", "kommit": f"/agenty?агент={HELPER}&коммит=0"}


@case("панель")
def panel(world: World) -> None:
    stand = world.stand                     # здесь — стенд панели, а не общий модуль проб
    judge(stand.data("/agenty")[0] == 503, "указателя нет — причина, а не пустой список")
    world.gather()
    world.watch()
    for address in SHOTS.values():
        code, _, body = stand.ask(address, JSON)
        judge(code == 401 and "Помощник" not in body and "Итог" not in body, f"без входа закрыто: {address[:24]}")
    code, headers, _ = stand.ask("/agenty", {**stand.owner, **JSON})
    judge(code == 200 and headers.get("cache-control") == "no-store", "вошедшему открыто, без кеша")
    tree = stand.data("/agenty")[1]
    first = tree["сессии"][0]
    judge((first["id"], [row["id"] for row in first["помощники"]], [row["глубина"] for row in first["помощники"]]) == (SESSION, [HELPER, CHILD, OLD], [0, 1, 0]), "живое сверху, помощник помощника под своим")
    judge(tree["живых"] == 2 and tree["всего"] == 5 and "hr.proba" in tree["задачи"], "живые, всего, задачи")
    found = stand.data("/agenty?искать=помощник a3")[1]
    judge(found["найдено"] == 1 and found["сессии"][0]["помощники"][0]["id"] == OLD, "поиск оставляет найденное под своей сессией")
    judge(stand.data("/agenty?живые=1")[1]["найдено"] == 2 and stand.data("/agenty?задача=hr.proba")[1]["найдено"] == 3, "отбор по живым и по задаче")
    day = tree["дни"][-1]
    judge(all(row["день"] == day for top in stand.data(f"/agenty?день={day}")[1]["сессии"] for row in top["помощники"]), "отбор по дню")
    write(stand.panel / "live-map.json", {"тайна": "ТАЙНА"})
    for bad in ("../live-map", "..%2Flive-map", f"{HELPER}/../../live-map", "zzzzzzzzzzzz"):
        code, body = stand.data(f"/agenty?агент={bad}")
        judge(code == 404 and "ТАЙНА" not in json.dumps(body, ensure_ascii=False), f"номер не из указателя: «{bad}»")
    (world.panel / f"{HELPER}.fx").mkdir()          # с таким каталогом «..» вывел бы из папки экрана
    judge(all(stand.data(f"/agenty?агент={HELPER}&файл={bad}")[0] == 404 for bad in ("x/../../live-map", "../../live-map", "0/../0", "x", "-1")), "номер правки — только число")
    judge({path.name for path in world.panel.glob("*.want")} == {f"{HELPER}.want", "screen.want"}, "отметка ставится только на известного")
    one = stand.data(f"/agenty?агент={HELPER}")[1]
    judge(one["порция"]["события"][-1]["текст"].startswith("Итог") and one["агент"]["название_задачи"].startswith("Поиск находит"), "последняя порция и название задачи")
    judge(stand.data(f"/agenty?агент={CHILD}")[1]["готовится"] is True, "ленты ещё нет — сказано, что готовится")
    import overview
    judge("agents" in overview.collect(True)["управление"] and "управление" not in overview.collect(), "раздел назван только вошедшему")


@case("поля")
def fields(world: World) -> None:
    world.gather()
    world.watch()
    seen, shots = {}, os.environ.get("VIEW_DATA_SHOTS")
    for name, address in SHOTS.items():
        body = world.stand.data(address)[1]
        seen[name] = base.field_paths(body)
        if shots:
            write(Path(shots) / f"{name}.json", body)
    wanted = [line.split(maxsplit=1) for line in FIELDS.read_text(encoding="utf-8").splitlines() if line and not line.startswith("#")]
    lost = [f"{name} {path}" for name, path in wanted if path not in seen.get(name, ())]
    judge({name for name, _ in wanted} == set(SHOTS) and not lost, f"каждое поле, которое читает вид, служба отдаёт: {len(wanted)}, нет {lost[:9]}")


@case("карта")
def live_map(world: World) -> None:
    source = demon_parts.text_at(HERE / "live-map.py")
    judge(source.count("agents_index.") == 1 and "agents_index.turn(collector.launches, mode)" in source, "в карте — один вызов")
    world.gather()
    started, emitted, index = [], [], world.index
    keep = index.detached, index.events.emit
    index.detached, index.events.emit = lambda *names: started.append(names), lambda *a, **k: emitted.append(a[1:3])
    try:
        index._state.update({"указатель": None, "оборот": 0.0, "лента": 0.0})
        index.turn(world.lives(HELPER), 5)
        judge(not started and index._state["указатель"] is not None, "никто не смотрит — процесса ленты нет")
        write(world.panel / "screen.want", "")
        judge(index.is_open(world.panel, time.time()) and not index.is_open(world.panel, time.time() + 100), "открытый экран греет процесс ленты, закрытый — нет")
        (world.panel / "screen.want").unlink()
        write(world.panel / f"{HELPER}.want", "")
        index.turn({}, 5)
        index.turn({}, 5)
        judge(started == [("agents_feed.py",)], f"отметка — процесс запущен один раз: {started}")
        held = index.lock("feed.lock")
        index._state["лента"] = 0.0
        index.turn({}, 5)
        judge(len(started) == 1, "процесс уже идёт — второй не запущен")
        held.close()
        index._state["указатель"].turn = lambda *_: 1 / 0
        index._state["оборот"] = 0.0
        index.turn({}, 5)
        judge(emitted == [("agents.index", "error")], "сбой указателя — запись в журнале, карта цела")
        (index.own_dir() / "archive.json").unlink()
        index._state.update({"указатель": None, "оборот": 0.0})
        index.turn({}, 5)
        judge(started[-1] == ("agents_index.py", "--собрать") and index._state["указатель"] is None, "первый сбор — отдельным процессом")
    finally:
        index.detached, index.events.emit = keep
        index._state.update({"указатель": None, "оборот": 0.0, "лента": 0.0})


@case("цена")
def price(world: World) -> None:
    line = (world.logs / f"{SERVICE}.jsonl").read_text()
    for session in range(150):
        ident = f"{session:08d}-aaaa-bbbb-cccc-dddddddddddd"
        write(world.logs / f"{ident}.jsonl", line)
        for number in range(20):
            write(world.logs / ident / "subagents" / f"agent-b{session:03d}{number:03d}aaaaaaaaaa.jsonl", line)
        os.utime(world.logs / f"{ident}.jsonl", (1, 1))
    os.utime(world.logs / f"{SERVICE}.jsonl", (1, 1))
    made = world.gather()
    judge(len(world.rows()) > 3100, f"журналов в указателе: {len(world.rows())}")
    spent = []
    for _ in range(15):
        started = time.process_time()
        made.turn(world.lives(HELPER), time.time())
        spent.append((time.process_time() - started) * 1000)
    judge(statistics.median(spent) < 5, f"ход без новостей: {statistics.median(spent):.2f} мс процессора")
    starts = []
    for _ in range(3):                  # лучший из трёх: уборка памяти самой пробы — не цена указателя
        started = time.process_time()
        fresh = world.index.Index(world.logs, world.panel, world.index.own_dir())
        fresh.awaken(time.time())
        fresh.turn(world.lives(HELPER), time.time())
        starts.append((time.process_time() - started) * 1000)
    judge(min(starts) < 25, f"первый ход нового процесса карты: {min(starts):.1f} мс")


def main() -> int:
    chosen = [sys.argv[sys.argv.index("--случай") + 1]] if "--случай" in sys.argv else list(CASES)
    if set(chosen) - set(CASES):
        print(f"нет случая {chosen}; есть: {', '.join(CASES)}")
        return 2
    for name in chosen:
        with tempfile.TemporaryDirectory() as tmp:
            try:
                world = World(Path(tmp))
                world.stand.serve()
                CASES[name](world)
            except Exception as error:          # noqa: BLE001 — сбой случая виден строкой и остальных не роняет
                judge(False, f"случай «{name}» оборвался: {type(error).__name__}: {error}")
    print(f"ЭКРАН «АГЕНТЫ»: путей {base.total}, неудач {base.failures}")
    return 1 if base.failures else 0


if __name__ == "__main__":
    sys.exit(main())
