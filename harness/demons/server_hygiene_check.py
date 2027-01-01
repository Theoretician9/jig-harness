#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Правила гигиены сервера — проверкой, а не памятью.

Что держит: потолки машины и сервисов. Владелец 08.08: «эти правила должны
распространяться на весь сервер и для любых других сервисов, которые будут
создаваться». Правило, записанное словами, распространяется ровно до первого
забывшего — поэтому здесь оно записано проверкой, которая падает.

Откуда взят: UNIFIED/templates/server_hygiene_check.py — СЕМЯ первой
установки, а не живой код: оно отстало и не обновляется (замер 27.09.2026).
Плейсхолдеры заменены на чтение /etc/harness/install.conf и
/etc/harness/harness.conf (мини-парсер ниже — формат KEY="value" разбирается
без библиотек). Компоуз разбирается через yaml: python3-yaml гарантирован
установкой (01-SPEC §2) — самодельный отступный парсер молча слеп на файлах
с нестандартными отступами (fail-open), это дороже зависимости.

Коды выхода: 0 — чисто; 1 — нарушения хозяйства; 4 — среди нарушений порт наружу
или сертификат (весть владельцу аварией); 2 — проверка сама сломана (traceback
в stderr; обёртка server-hygiene.sh на 2 метку НЕ ставит, заводит карточку).

Чем доказывается: `--selftest` (число проб печатает он сам) и живым прогоном.
Самотест был ОБЪЯВЛЕН в реестре и отсутствовал в коде: ключ проваливался в
обычный прогон, ставил метку свежести и при находке написал бы владельцу —
проба играла на боевом ([[the-probe-played-on-production]]).
Пороги — в harness.conf, данные, не код.

Что проверяется — у ЖИВОЙ МАШИНЫ, а не у файла описания служб (03.10.2026).
Прежде судьёй был compose в каталоге проекта, и путь складывался из
PROJECT_DIR — то есть из каталога ХАРНЕСА. Осмотр каждое утро печатал
«продукт ещё не начат» и «нарушений 0» при шести живых контейнерах продукта:
все правила применялись к пустому множеству. Именно поэтому база и хранилище
соседнего проекта месяц отвечали из интернета, и осмотр не назвал этого ни
разу. Судья теперь один — машина:

1. **Потолок памяти у каждого контейнера.** Без него утечка одного
   контейнера выпихивает в своп всю машину: 08.08 своп дошёл до 91%, и
   виноват был единственный процесс. Базам потолок не ставится — у них
   всплески законны; такие исключения НАЗВАНЫ в БЕЗ_ПОТОЛКА.

2. **Политика перезапуска.** Контейнер без неё не встаёт после перезагрузки:
   05.07 стек поднялся наполовину. 03.10 так была найдена витрина — служба,
   открытая покупателю, не вернулась бы после перезагрузки сама. Одноразовым
   контейнерам прогона тестов (HYGIENE_TRANSIENT_CONTAINERS) она не нужна.

3. **Порты только на 127.0.0.1.** Наружу имеют право 80, 443, 22 и порты из
   DOCKER_PORTS_ALLOWED (с протоколом). Порт судится у ВСЕХ контейнеров,
   включая чужие: дыра в машине одна на всех.
   Опубликованный порт при СТОЯЩЕМ запоре (scripts/firewall-docker-ports.sh)
   находкой не считается — иначе осмотр краснел бы каждое утро, а краснящий
   зря сторож отключают.

4. **Границы не устарели.** Потолок сравнивается с ПИКОМ за неделю из
   Prometheus: выше 80% — сервис вырос, ниже 20% — потолок ни от чего не
   защищает.

5. **Машина:** место на диске, своп, свободная память, нагрузка за 5 минут
   (без той части, что объясняет работа харнеса по журналу диспетчера процессов),
   vm.swappiness.

6. **Сертификаты сайтов** (CERT_HOSTS) — живым рукопожатием, а не файлом в
   /etc/letsencrypt: каталог закрыт всем, кроме root, и под агентом проверка
   молча зеленела бы. Причину отказа печатает сам openssl.

7. **Предпосылки установки** — по списку harness/config/prerequisites.txt, тому
   же, по которому ставит и судит установщик: пакеты, программы, права агента.

8. **Запас частей сторожа команд** (`scripts/.updater-*`) без идущей и без
   оборванной укладки: подложенный, он подменил бы сторожу судью.

Чужой контейнер НАЗЫВАЕТСЯ, но его потолок и перезапуск нашей бедой не
считаются (CONTAINER_PREFIXES_OURS) — решение владельца о соседе по машине.

    server_hygiene_check.py            # проверить, вернуть 0/1/4
    server_hygiene_check.py --кратко   # только итог
    server_hygiene_check.py --selftest # пробы на подставных данных
"""
from __future__ import annotations

import datetime as dt
import json
import os
import re
import subprocess
import sys
from pathlib import Path

# ── конфиги: install.conf + harness.conf, без внешних библиотек ─────────────
import os

def _загрузчик():
    """Общий загрузчик конфига: у него живёт корень установки. Ищется вверх по
    дереву — демон лежит на два уровня ниже корня, а в пакете иначе."""
    здесь = Path(__file__).resolve()
    for каталог in здесь.parents:
        if (каталог / "scripts" / "lib" / "config.py").is_file():
            sys.path.insert(0, str(каталог / "scripts" / "lib"))
            import config                                  # noqa: PLC0415
            return config
    raise RuntimeError("не найден scripts/lib/config.py — корень установки неизвестен")


_конф = _загрузчик()
import docker_road  # noqa: E402 — scripts/lib в пути после загрузчика
import layout_shelter  # noqa: E402
import process_library  # noqa: E402
import process_load  # noqa: E402
INSTALL_CONF = Path(_конф.путь_install_conf())
HARNESS_CONF = Path(_конф.путь_harness_conf())


def _read_conf(path: Path, conf: dict) -> None:
    """KEY="value" / KEY=число; комментарии и пустые строки мимо.

    Подстановки $VAR разворачиваются по уже прочитанному — install.conf
    ссылается на $SECRETS_DIR в TG_TOKEN_FILE.

    Комментарий режется только ВНЕ кавычек (Д-3): прежняя резка по первому #
    обрубала значение вида KEY="пароль#42" посередине.
    """
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, raw = line.partition("=")
        raw = raw.strip()
        m = re.match(r'"([^"]*)"|\'([^\']*)\'', raw)
        if m:  # значение в кавычках — берём до закрывающей, # внутри законен
            value = m.group(1) if m.group(1) is not None else m.group(2)
        else:  # без кавычек # значению принадлежать не может — это комментарий
            value = raw.split("#", 1)[0].strip()
        for name, seen in conf.items():
            value = value.replace("${%s}" % name, seen).replace("$" + name, seen)
        conf[key.strip()] = value


# Порт наружу без запора и сертификат сайта — аномалия для владельца сразу, прочее
# хозяйство — работа смены по карточке. Код, а не текст: обёртка различает их по коду.
НАРУШЕНИЯ_С_ТРЕВОГОЙ = 4


def _сломана(причина: Exception) -> "SystemExit":
    """Проверка сломана ≠ нарушения найдены: traceback в stderr, код 2.

    Обёртка server-hygiene.sh различает по коду: 1 — нарушения (метка
    ставится), 2 — сломана сама проверка (метки НЕТ, сигнал владельцу).
    Без этого любой traceback выходил кодом 1 и сходил за «нарушения».
    """
    import traceback
    traceback.print_exc(file=sys.stderr)
    return SystemExit(2)


КОНФИГ: dict = {}
try:
    for _f in (INSTALL_CONF, HARNESS_CONF):
        if not _f.exists():
            print(f"гигиена: нет конфига {_f} — установка не завершена (01-SPEC §0)")
            raise SystemExit(2)
        _read_conf(_f, КОНФИГ)
except SystemExit:
    raise
except Exception as _e:                                     # noqa: BLE001
    raise _сломана(_e) from None

# Компоуз продукта — ДАННЫЕ (PRODUCT_COMPOSE). Прежде путь складывался из
# PROJECT_DIR, то есть из каталога ХАРНЕСА, и осмотр каждое утро печатал
# «продукт ещё не начат» при шести живых контейнерах продукта: все правила
# compose применялись к пустому множеству, а строка про «не начат» лгала.
# Живые контейнеры судятся отдельно и этого пути не требуют вовсе.
# Сервисы, которым потолок памяти НЕ ставится, и почему. Список должен быть
# коротким и объяснённым: молчаливое исключение — это дыра, а не решение.
БЕЗ_ПОТОЛКА = {
    "mysql": "база прода: всплеск памяти при тяжёлом запросе законен, убийство хуже свопа",
    "postgres": "то же, что и mysql",
    "elasticsearch": "своя настройка кучи через ES_JAVA_OPTS — двойной потолок вреден",
    "vault": "хранилище секретов: перезапуск требует распечатывания, цена ошибки выше",
}

# Наши контейнеры — по началу имени (имя проекта compose). ДАННЫЕ: сосед по
# машине называется, но нашей бедой не считается — решение владельца, то же,
# что у меры внешней поверхности. Пусто — все контейнеры считаются нашими.
НАШИ = [и for и in (КОНФИГ.get("CONTAINER_PREFIXES_OURS", "") or "").replace(" ", "").split(",") if и]

# Порты, которым можно слушать наружу: сайт и ssh — всегда, остальное — ключ
# DOCKER_PORTS_ALLOWED (данные, тот же, что ставит запор). Порт — с протоколом:
# разрешённый udp не разрешает tcp того же номера.
НАРУЖУ_ВСЕГДА = ("80/tcp", "443/tcp", "22/tcp")


def с_протоколом(порт: str) -> str:
    """«8080» значит tcp — так же читает список запор."""
    порт = порт.strip()
    return порт if "/" in порт else f"{порт}/tcp"


def разрешённые_наружу() -> set[str]:
    список = (КОНФИГ.get("DOCKER_PORTS_ALLOWED", "") or "").split(",")
    return {*НАРУЖУ_ВСЕГДА, *(с_протоколом(п) for п in список if п.strip())}


# Одноразовые контейнеры прогона тестов продукта («<проект>-test-<PID>-node»,
# слоты «<проект>-test-slot-p<N>») и
# проверки ветки deploy.sh --проверка («<проект>-check-<PID>-<время>-<имя>»)
# и «docker compose run» («<проект>-<служба>-run-<12 hex>»)
# живут минуты: политика перезапуска им не нужна. Узнаются по имени — шаблон
# в данных (HYGIENE_TRANSIENT_CONTAINERS); потолок памяти судится и у них.
ВРЕМЕННЫЕ_ПО_УМОЛЧАНИЮ = r"-(test|check)-([0-9]+|slot-p[0-9]+)(-|$)|-run-[0-9a-f]{12}$"


def временный(имя: str) -> bool:
    шаблон = КОНФИГ.get("HYGIENE_TRANSIENT_CONTAINERS") or ВРЕМЕННЫЕ_ПО_УМОЛЧАНИЮ
    return re.search(шаблон, имя) is not None

# Пороги — из harness.conf; дефолты совпадают с ним (VPS 2 CPU / 4 ГБ / 60 ГБ).
# Битое значение в конфиге (не число) — это сломанная проверка, код 2.
try:
    ПОРОГ_ДИСКА = int(КОНФИГ.get("DISK_MAX_PCT", "85"))
    ПОРОГ_СВОПА = int(КОНФИГ.get("SWAP_MAX_PCT", "85"))

    # Насколько охотно ядру позволено выпихивать живые страницы вместо кеша.
    # По умолчанию в системе 60 — значение для настольной машины: ядро
    # подкачивает заранее, ради большого кеша. Отсюда своп на 91% при живой
    # памяти (08.08). Владелец выбрал 20, а не 10: чуть больше свободы ядру,
    # чем на классическом сервере, но втрое меньше прежнего.
    СВАППИНЕСС = int(КОНФИГ.get("SWAPPINESS_MAX", "20"))

    # Границы устаревают. Владелец 08.08: «если ведётся работа над сервисом, он
    # может быть изменён, масштабирован — эти границы нужно пересматривать».
    # Пересмотр не должен зависеть от того, вспомнит ли кто-то: сравниваем
    # потолок с ПИКОМ за неделю.
    #
    #   пик выше 80% потолка — тесно: сервис вырос, потолок пора поднять,
    #                          иначе ядро убьёт живую работу;
    #   пик ниже 20% потолка — потолок ни от чего не защищает: утечка успеет
    #                          съесть впятеро больше нормы, прежде чем сработает.
    # Запас свободной памяти и нагрузка на ядро. Свопа на этой машине может
    # не быть вовсе, и тогда проверка свопа молчит, а память кончается молча.
    ПОРОГ_ПАМЯТИ = int(КОНФИГ.get("MEM_MIN_FREE_PCT", "10"))
    ПОРОГ_НАГРУЗКИ = float(КОНФИГ.get("LOAD_MAX_PER_CPU", "2.0"))
    SPIN_MIN_CPU_S = int(КОНФИГ.get("SPIN_MIN_CPU_SEC", "7200"))
    SPIN_MIN_SHARE = float(КОНФИГ.get("SPIN_MIN_SHARE", "0.5"))
    # За сколько дней до конца срока сертификата звать владельца: выпуск
    # Let's Encrypt идёт за 30 дней, и 14 — это уже «обновление не прошло».
    ПОРОГ_СЕРТИФИКАТА = int(КОНФИГ.get("CERT_MIN_DAYS", "14"))

    ТЕСНО = float(КОНФИГ.get("MEM_PEAK_TIGHT_RATIO", "0.8"))
    СЛИШКОМ_ШИРОКО = float(КОНФИГ.get("MEM_PEAK_LOOSE_RATIO", "0.2"))
except Exception as _e:                                     # noqa: BLE001
    raise _сломана(_e) from None
# Пустой URL — Prometheus ещё не поставлен, проверка границ честно молчит.
ПРОМЕТЕЙ = КОНФИГ.get("PROMETHEUS_URL", "")

# Имена контейнеров в метриках начинаются с имени compose-проекта; у нас это
# PROJECT_NAME из паспорта установки.
ПРЕФИКС_КОНТЕЙНЕРОВ = КОНФИГ.get("PROJECT_NAME", "")


ЗАПОР = "scripts/firewall-docker-ports.sh"


# Переменные, которые официальные образы БД ставят в ENV и наследуют все
# производные (pgvector, свои сборки FROM postgres). Имя образа у своей сборки
# ничего не гарантирует; Config.Env контейнера уже включает ENV образа.
ПРИЗНАК_БАЗЫ = {"PG_MAJOR": "postgres", "MYSQL_MAJOR": "mysql", "MARIADB_MAJOR": "mysql"}


def основа_образа(образ: str, env: list[str]) -> str:
    for строка in env:
        имя = строка.split("=", 1)[0]
        if имя in ПРИЗНАК_БАЗЫ:
            return ПРИЗНАК_БАЗЫ[имя]
    return образ.rsplit("/", 1)[-1].split(":")[0]


def живые_контейнеры(запуск=docker_road.run, docker_стоит=None) -> list[dict] | None:
    """Что РЕАЛЬНО работает на машине. None — docker не ответил.

    «Не спросили» и «ничего не запущено» — разные ответы: пустой список от
    упавшего docker означал бы «нарушений нет», и осмотр позеленел бы ровно
    тогда, когда машина больна сильнее всего. Но docker, которого на машине
    НЕТ, контейнеров не запускает вовсе: это пустой список, а не отказ —
    иначе машина без продукта каждую ночь шлёт владельцу «нарушение».
    """
    import json
    import shutil
    if not (docker_стоит if docker_стоит is not None else shutil.which("docker")):
        return []
    try:
        имена = запуск(("ps", "--format", "{{.Names}}"), timeout=30)
        if имена.returncode != 0:
            return None
        список = [и for и in имена.stdout.split() if и]
        if not список:
            return []
        сырое = запуск(("inspect", *список), timeout=60)
        if сырое.returncode != 0:
            return None
        разбор = json.loads(сырое.stdout)
    except Exception:                                       # noqa: BLE001
        return None
    итог = []
    for к in разбор:
        хост = к.get("HostConfig") or {}
        образ = str((к.get("Config") or {}).get("Image", ""))
        порты = []
        for внутренний, привязки in (хост.get("PortBindings") or {}).items():
            протокол = внутренний.partition("/")[2] or "tcp"
            for п in привязки or []:
                порты.append((п.get("HostIp") or "", f"{п.get('HostPort') or ''}/{протокол}"))
        итог.append({
            "имя": (к.get("Name") or "").lstrip("/"),
            "образ": образ,
            "основа": основа_образа(образ, (к.get("Config") or {}).get("Env") or []),
            "потолок": int(хост.get("Memory") or 0),
            "перезапуск": ((хост.get("RestartPolicy") or {}).get("Name") or "no"),
            "порты": порты,
        })
    return итог


def запор_стоит(корень: Path, запуск=subprocess.run) -> tuple[bool | None, str]:
    """Стоит ли запор на порты контейнеров. None — спросить не вышло.

    Судит НЕ наш журнал и не метку, а сами правила ядра: метку пишет тот же,
    кого проверяют. Третий ответ обязателен — без прав на чтение правил
    «не прочёл» выглядело бы как «правил нет», и осмотр краснел бы зря.
    """
    путь = корень / ЗАПОР
    if not путь.exists():
        return None, f"нет {ЗАПОР}"
    try:
        из = запуск(("bash", str(путь), "--проверить"),
                    capture_output=True, text=True, timeout=30)
    except Exception as беда:                               # noqa: BLE001
        return None, f"запор не спросился: {беда}"
    if из.returncode == 0:
        return True, "правила стоят"
    if из.returncode == 1:
        return False, из.stdout.strip().splitlines()[0] if из.stdout.strip() else "правила не совпадают"
    return None, (из.stdout.strip().splitlines() or ["прав на чтение правил нет"])[0]


def наш(имя: str, наши: list[str] | None = None) -> bool:
    """Контейнер наш? Пустой список значит «все наши» — так ведёт себя
    установка без соседей, и молчать о своих же службах она не должна."""
    наши = НАШИ if наши is None else наши
    return not наши or any(имя.startswith(п) for п in наши)


def судить_контейнеры(контейнеры: list[dict], наши: list[str] | None = None) -> list[str]:
    """Хозяйство наших контейнеров: потолок памяти и перезапуск. Чистое суждение — его судит самотест."""
    беды: list[str] = []
    чужие = [к["имя"] for к in контейнеры if not наш(к["имя"], наши)]
    if чужие:
        print(f"  (чужих контейнеров на машине {len(чужие)}: {', '.join(чужие)} — "
              "называю, но нашей бедой не считаю)")
    # Потолок памяти и перезапуск — внутреннее хозяйство владельца
    # контейнера: за соседа мы это не чиним и бедой не считаем.
    for к in контейнеры:
        if not наш(к["имя"], наши):
            continue
        if not к["потолок"] and к["основа"] not in БЕЗ_ПОТОЛКА:
            беды.append(f"{к['имя']}: нет потолка памяти — утечка уйдёт в своп всей машины")
        if к["перезапуск"] == "no" and not временный(к["имя"]):
            беды.append(f"{к['имя']}: нет политики перезапуска — не встанет после перезагрузки")
    return беды


def судить_порты(контейнеры: list[dict], запор: tuple[bool | None, str]) -> list[str]:
    """Порты наружу без запора. Судится у ВСЕХ контейнеров: дыра в машине одна на всех,
    и именно чужой контейнер отдал в интернет базу и хранилище (03.10)."""
    наружу: list[str] = []
    можно = разрешённые_наружу()
    for к in контейнеры:
        for адрес, порт in к["порты"]:
            if адрес.startswith("127.0.0.1") or с_протоколом(порт) in можно:
                continue
            наружу.append(f"{к['имя']}:{порт} на {адрес or '0.0.0.0'}")
    if not наружу:
        return []
    стоит, чем = запор
    if стоит is False:
        return [f"порты опубликованы наружу и ЗАПОР НЕ СТОИТ ({чем}): {', '.join(наружу)}"]
    if стоит is None:
        return [f"порты опубликованы наружу, а запор не спрошен ({чем}): {', '.join(наружу)}"]
    print(f"  (наружу опубликовано портов {len(наружу)}, их закрывает запор: {', '.join(наружу)})")
    return []


def _пики_за_неделю() -> dict:
    """Пик рабочего набора каждого контейнера за 7 дней, МБ. Пусто — если Prometheus молчит."""
    import json
    import urllib.parse
    import urllib.request
    if not ПРОМЕТЕЙ:
        return {}
    запрос = 'max_over_time(container_memory_working_set_bytes{name!=""}[7d])'
    url = f"{ПРОМЕТЕЙ}/api/v1/query?query=" + urllib.parse.quote(запрос)
    try:
        with urllib.request.urlopen(url, timeout=20) as о:
            ряды = json.loads(о.read().decode())["data"]["result"]
    except Exception:                                       # noqa: BLE001
        return {}
    из: dict = {}
    for р in ряды:
        имя = (р.get("metric") or {}).get("name", "")
        if not ПРЕФИКС_КОНТЕЙНЕРОВ or not имя.startswith(ПРЕФИКС_КОНТЕЙНЕРОВ):
            continue
        краткое = re.sub(r"-\d+$", "", re.sub(r"^" + re.escape(ПРЕФИКС_КОНТЕЙНЕРОВ) + r"[-_]", "", имя))
        из[краткое] = max(из.get(краткое, 0.0), float(р["value"][1]) / 1024 / 1024)
    return из


def проверить_границы(контейнеры: list[dict]) -> list[str]:
    """Не устарели ли потолки: сервис мог вырасти или, наоборот, усохнуть.

    Потолок берётся у ЖИВОГО контейнера, а не из файла описания: запущенное
    с `-m` мимо файла имело бы другой потолок, и сверка врала бы.
    """
    пики = _пики_за_неделю()
    if not пики or not контейнеры:
        return []
    беды: list[str] = []
    for к in контейнеры:
        потолок = к["потолок"] // 1024 // 1024
        краткое = re.sub(r"-\d+$", "", re.sub(
            r"^" + re.escape(ПРЕФИКС_КОНТЕЙНЕРОВ) + r"[-_]", "", к["имя"])
            if ПРЕФИКС_КОНТЕЙНЕРОВ else к["имя"])
        пик = пики.get(краткое)
        if not потолок or not пик:
            continue
        if пик > потолок * ТЕСНО:
            беды.append(f"{к['имя']}: пик за неделю {пик:.0f} МБ при потолке {потолок} МБ — "
                        "тесно, поднять потолок (сервис вырос)")
        elif пик < потолок * СЛИШКОМ_ШИРОКО and потолок > 512:
            беды.append(f"{к['имя']}: пик за неделю {пик:.0f} МБ при потолке {потолок} МБ — "
                        "потолок ни от чего не защищает, опустить")
    return беды


def тревога_диска_отправлена(сейчас: float | None = None) -> str | None:
    """Время «ЧЧ:ММ» вести о диске, если метка уборки (disk-alert) ещё свежа, иначе None.

    Вторую весть о том же диске гигиена не шлёт: владелец получил бы две за одно
    пересечение порога. Нечитаемая метка — «метки нет»: весть лучше тишины.
    """
    try:
        метка = json.loads(Path(КОНФИГ["HEARTBEAT_DIR"], "disk-alert").read_text(encoding="utf-8"))
        когда = dt.datetime.fromisoformat(метка["когда"])
        повтор_ч = float(КОНФИГ.get("DISK_ALERT_REPEAT_H") or 24)
    except (OSError, KeyError, ValueError, TypeError):
        return None
    if когда.tzinfo is None:
        return None
    возраст_ч = ((сейчас if сейчас is not None else dt.datetime.now().timestamp()) - когда.timestamp()) / 3600
    return когда.astimezone().strftime("%H:%M") if 0 <= возраст_ч < повтор_ч else None


LOADAVG = Path("/proc/loadavg")
LOAD_WINDOW_H = 1 / 6
LOAD_COVER_MIN_S = 300      # меньше половины окна — диспетчер стоял или замеры негодны


def harness_share() -> float | None:
    """Доля процессора машины, занятая работой харнеса за последние 10 минут, по журналу диспетчера
    процессов; журнала нет или он отстал — None. Свободный процессор и чужие процессы в долю не входят."""
    now = dt.datetime.now().timestamp()
    seen = process_load.aggregate(process_load.read_since(_конф.log_dir(), "process-load", now - LOAD_WINDOW_H * 3600),
                                  now, LOAD_WINDOW_H)
    if seen["covered_с"] < LOAD_COVER_MIN_S:
        return None
    # Без слоя установки: в нём бывают процессы продукта, а их нагрузка — повод.
    library = json.loads((process_library._каталог_конфигов() / "process-library.json").read_text(encoding="utf-8"))
    ours = {record["id"] for record in library["процессы"] if record["класс"] != "сторонний"}
    return sum(used["cpu_с"] for name, used in seen["ids"].items() if name in ours) / seen["capacity_с"]


def spinning(run) -> list[str]:
    """Процессы, занятые всю жизнь: один цикл порога нагрузки не достигает, а доля харнеса его прячет.
    Командная строка не спрашивается: в доводах бывают секреты."""
    done = run(("ps", "-eo", "pid=,etimes=,times=,comm="), capture_output=True, text=True, timeout=10)
    rows = [line.split(None, 3) for line in done.stdout.splitlines()]
    if done.returncode or not rows:
        raise RuntimeError(f"ps ответил кодом {done.returncode}, строк {len(rows)}")
    return [f"процесс {pid} ({name}) крутится без остановки: {int(used) / 3600:.1f} ч процессора за {int(age) / 3600:.1f} ч жизни"
            for pid, age, used, name in rows
            if int(used) > SPIN_MIN_CPU_S and int(used) > SPIN_MIN_SHARE * int(age)]


def проверить_машину(запуск=subprocess.run) -> list[str]:
    беды: list[str] = []
    try:
        из = запуск(("df", "--output=pcent", "/"), capture_output=True,
                    text=True, timeout=10).stdout.split()
        занято = int(из[-1].rstrip("%"))
        отправлена = тревога_диска_отправлена() if занято >= ПОРОГ_ДИСКА else None
        if отправлена:
            print(f"  (диск занят на {занято}%: тревога уже отправлена уборкой в {отправлена})")
        elif занято >= ПОРОГ_ДИСКА:
            беды.append(f"диск занят на {занято}% (порог {ПОРОГ_ДИСКА}%)")
    except Exception:                                       # noqa: BLE001
        беды.append("диск: замерить не вышло")
    try:
        строки = Path("/proc/meminfo").read_text(encoding="utf-8")
        всего = int(re.search(r"SwapTotal:\s+(\d+)", строки).group(1))
        свободно = int(re.search(r"SwapFree:\s+(\d+)", строки).group(1))
        if всего:
            занято = round((всего - свободно) * 100 / всего)
            if занято >= ПОРОГ_СВОПА:
                беды.append(f"своп занят на {занято}% (порог {ПОРОГ_СВОПА}%)")
    except Exception:                                       # noqa: BLE001
        беды.append("своп: замерить не вышло")
    try:
        строки = Path("/proc/meminfo").read_text(encoding="utf-8")
        всего = int(re.search(r"MemTotal:\s+(\d+)", строки).group(1))
        доступно = int(re.search(r"MemAvailable:\s+(\d+)", строки).group(1))
        свободно = round(доступно * 100 / всего)
        if свободно < ПОРОГ_ПАМЯТИ:
            беды.append(f"свободной памяти {свободно}% (порог {ПОРОГ_ПАМЯТИ}%)")
    except Exception:                                       # noqa: BLE001
        беды.append("память: замерить не вышло")
    try:
        # Пятиминутное среднее, а не мгновенное: минутное скачет от любой
        # сборки и звало бы владельца на пустом месте.
        за_пять = float(LOADAVG.read_text().split()[1])
        ядер = os.cpu_count() or 1
        if за_пять > ПОРОГ_НАГРУЗКИ * ядер:
            # Смена и помощники держат нагрузку выше порога часами: повод — та её часть, что не их.
            доля = harness_share()
            слова = (f"нагрузка за 5 минут {за_пять:.2f} на {ядер} ядра (порог {ПОРОГ_НАГРУЗКИ} на ядро), "
                     + ("чем занят процессор, не измерено" if доля is None
                        else f"работа харнеса занимает {доля:.0%} процессора"))
            if за_пять * (1 - (доля or 0)) > ПОРОГ_НАГРУЗКИ * ядер:
                беды.append(слова)
            else:
                print(f"  ({слова}: не тревога)")
    except Exception:                                       # noqa: BLE001
        беды.append("нагрузка: замерить не вышло")
    try:
        беды += spinning(запуск)
    except Exception as error:                              # noqa: BLE001
        беды.append(f"зациклившиеся процессы: не проверено ({error})")
    try:
        s = int(Path("/proc/sys/vm/swappiness").read_text().strip())
        if s > СВАППИНЕСС:
            беды.append(f"vm.swappiness={s} — ядро охотно выпихивает живые страницы; "
                        f"серверу нужно не выше {СВАППИНЕСС}")
    except Exception:                                       # noqa: BLE001
        pass
    return беды


СУДЬЯ_ПРЕДПОСЫЛОК = Path(_конф.__file__).resolve().parent / "prerequisites.sh"


def проверить_предпосылки(запуск=subprocess.run) -> list[str]:
    """Стоит ли на машине то, что ставила установка: тот же список и тот же судья."""
    беды: list[str] = []
    for группа in ("пакеты", "права"):
        try:
            из = запуск(("bash", str(СУДЬЯ_ПРЕДПОСЫЛОК), группа), capture_output=True, text=True, timeout=120)
        except (OSError, subprocess.SubprocessError) as беда:
            return беды + [f"предпосылки не осмотрены: {беда}"]
        if из.returncode != 0:
            return беды + [f"предпосылки не осмотрены (код {из.returncode}): {из.stderr.strip()[-300:]}"]
        for строка in из.stdout.splitlines():
            уровень, _имя, слова, пакеты = строка.split("\t")
            if пакеты != "-":
                слова += f". Поставить: sudo apt-get install -y {пакеты}"
            elif группа == "пакеты":  # ставит не apt, а шаг 2 установщика: на повторе он идёт снова
                слова += f". Поставить: sudo bash {_конф.katalog_paketa()}/USTANOVIT.sh --resume"
            if уровень == "обязательное":
                беды.append(слова)
            else:
                print(f"  ({слова} — работа идёт и без неё)")
    return беды


def check_guard_shelter() -> list[str]:
    """Запас частей сторожа без укладки. Сторож судит по запасу, а git и опись о нём молчат. Только весть: не снимает."""
    conf = _конф.конфиг()   # LOG_DIR в файлах может не стоять: его место знает общий загрузчик
    try:
        stray = layout_shelter.stray(conf["PROJECT_DIR"], conf["LOG_DIR"],
                                     lambda: _конф.backup_dir() / "раскладка", conf["PROJECT_NAME"])
    except (OSError, LookupError) as error:
        return [f"запас частей сторожа не осмотрен: {error}"]
    return [f"запас частей сторожа {path} есть, а идущей или оборванной укладки нет: сторож команд может судить "
            "по подложенному. Сверить содержимое с scripts/lib; снимет его следующая укладка" for path in stray]


# Имена сайтов, чей сертификат судится. ДАННЫЕ: пусто — проверять нечего.
САЙТЫ = [и for и in (КОНФИГ.get("CERT_HOSTS", "") or "").replace(" ", "").split(",") if и]


def срок_сертификата(имя: str, запуск=subprocess.run) -> tuple[int | None, str]:
    """Сколько суток осталось сертификату, который сайт ОТДАЁТ браузеру.

    Спрашивается живое рукопожатие, а не файл в /etc/letsencrypt: каталог
    закрыт на чтение всем, кроме root, и `is_dir()` под агентом отвечает
    «нет каталога» — осмотр зеленел бы молча. К тому же лежащий на диске
    свежий сертификат и отданный сайтом старый — разные факты, и человека
    бьёт второй.

    Возвращает (суток, причина). Суток нет — причину печатает САМ openssl:
    просроченный сертификат и недоступный сайт это разные беды, и назвать их
    одним «не прочиталось» значит угадывать ([[a-refusal-code-explained-from-memory]]).
    """
    from datetime import datetime, timezone
    try:
        из = запуск(("openssl", "s_client", "-servername", имя,
                     "-connect", f"{имя}:443", "-verify_return_error"),
                    input="", capture_output=True, text=True, timeout=25)
        дата = запуск(("openssl", "x509", "-enddate", "-noout"),
                      input=из.stdout, capture_output=True, text=True, timeout=15)
    except Exception as беда:                               # noqa: BLE001
        return None, f"openssl не запустился: {беда}"
    совпало = re.search(r"notAfter=(.+)", дата.stdout.strip()) if дата.returncode == 0 else None
    if not совпало:
        слова = [с for с in (из.stderr or из.stdout).splitlines() if "verify error" in с or "errno" in с]
        return None, (слова[0].strip() if слова else "рукопожатие не состоялось")
    try:
        конец = datetime.strptime(совпало.group(1).strip(), "%b %d %H:%M:%S %Y %Z")
    except ValueError:
        return None, f"непонятная дата: {совпало.group(1).strip()}"
    return (конец.replace(tzinfo=timezone.utc) - datetime.now(timezone.utc)).days, ""


def проверить_сертификаты(сайты: list[str] | None = None) -> list[str]:
    сайты = САЙТЫ if сайты is None else сайты
    if not сайты:
        print("  (сайты для проверки сертификата не объявлены — CERT_HOSTS пуст)")
        return []
    беды: list[str] = []
    for имя in сайты:
        осталось, почему = срок_сертификата(имя)
        if осталось is None:
            беды.append(f"сертификат {имя}: {почему} — это НЕ «срок в порядке»")
        elif осталось < ПОРОГ_СЕРТИФИКАТА:
            беды.append(f"сертификат {имя}: осталось {осталось} сут "
                        f"(порог {ПОРОГ_СЕРТИФИКАТА}) — обновление не прошло")
    print(f"  (сертификатов осмотрено: {len(сайты)})")
    return беды


def _shelter_cases(check) -> None:
    """Запас частей сторожа: осмотр целиком на стенде, конфиг подставной."""
    import tempfile
    with tempfile.TemporaryDirectory(prefix="гигиена-запас-") as stand:
        root = Path(stand)
        scripts, archive = root / "проект/scripts", root / "копии/раскладка/стенд-20261229-120000-1"
        for folder in (scripts, archive, root / "журналы/locks", root / "чужое"):
            folder.mkdir(parents=True)
        (root / "чужое/файл").write_text("цел", encoding="utf-8")
        journal, shelter = archive / "journal.tsv", scripts / (".updater-" + "0" * 40)
        started = "# прогон 1 обновление план=1 перекрыть=0\n"
        keys = {"PROJECT_NAME": "стенд", "PROJECT_DIR": f"{root}/проект", "LOG_DIR": f"{root}/журналы",
                "BACKUP_DIR": f"{root}/копии"}
        conf = root / "стенд.conf"
        conf.write_text("".join(f'{key}="{value}"\n' for key, value in keys.items()), encoding="utf-8")
        before = dict(os.environ)
        os.environ.update(keys, HARNESS_INSTALL_CONF=str(conf), HARNESS_CONF=str(conf))

        def alarms() -> int:
            return sum("идущей или оборванной укладки нет" in line for line in check_guard_shelter())
        try:
            check("запаса нет — тихо", 0, len(check_guard_shelter()))
            shelter.mkdir()
            check("БОЛЬНОЙ: запас подложен, укладок не было — тревога", 1, alarms())
            for lock in ("update.lock", "layout.lock"):
                with open(root / "журналы/locks" / lock, "a", encoding="utf-8"):
                    check(f"укладка идёт, {lock} открыт — тихо", 0, len(check_guard_shelter()))
            for text, said, want in (
                    (started, "укладка оборвана — тихо", 0),
                    (started + "итог\t-\t-\t0\n", "БОЛЬНОЙ: последняя укладка закончена, а запас есть — тревога", 1),
                    (started + "разобран\t-\t-\tстенд\n", "БОЛЬНОЙ: оборванная укладка уже разобрана — тревога", 1),
                    ("не журнал\n", "БОЛЬНОЙ: нечитаемый журнал обрыва не доказывает — тревога", 1)):
                journal.write_text(text, encoding="utf-8")
                check(said, want, alarms())
            (scripts / ".updater-draft").symlink_to(root / "чужое")
            (scripts / ".updater-1").symlink_to(root / "нет такого")
            check("БОЛЬНОЙ: ссылки на месте запаса, и битая тоже, — тревога о каждой", 3, alarms())
            check("осмотр ничего не снял", (3, "цел"),
                  (len(list(scripts.iterdir())), (root / "чужое/файл").read_text(encoding="utf-8")))
        finally:
            os.environ.clear()
            os.environ.update(before)


def _load_cases(check) -> None:
    """Повод тревоги о нагрузке — та её часть, которую не объясняет работа харнеса."""
    import tempfile
    cores = os.cpu_count() or 1

    def alarms(groups: dict, minutes_ago: int = 0) -> int:
        """Тревог о нагрузке при 3,25 на ядро и замерах диспетчера; groups — {процесс: доля ёмкости}."""
        with tempfile.TemporaryDirectory(prefix="hygiene-load-") as stand:
            loadavg, now = Path(stand, "loadavg"), dt.datetime.now().astimezone()
            loadavg.write_text(f"1.0 {3.25 * cores} 1.0 1/1 1\n", encoding="utf-8")
            rows = [{"ts": (now - dt.timedelta(minutes=minutes_ago + n)).isoformat(timespec="seconds"),
                     "event": "process.sample", "data": {"окно_с": 60, "ядер": 8, "остаток": {}, "группы": [
                         {"id": name, "cpu_с": 60 * 8 * share, "rss_мб": 1.0} for name, share in groups.items()]}}
                    for n in range(9, -1, -1)]
            Path(stand, "process-load.jsonl").write_text(
                "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows), encoding="utf-8")
            before = globals()["LOADAVG"], os.environ.get("LOG_DIR")
            globals()["LOADAVG"], os.environ["LOG_DIR"] = loadavg, stand
            try:
                return sum("нагрузка" in trouble for trouble in проверить_машину())
            finally:
                globals()["LOADAVG"] = before[0]
                os.environ.pop("LOG_DIR") if before[1] is None else os.environ.update(LOG_DIR=before[1])

    check("БОЛЬНОЙ 28–30.12: процессор заняли смена и помощники — не тревога", 0,
          alarms({"helpers": 0.35, "claude-session-commands": 0.3, "release-train": 0.2, "cgroup-корень": 0.04}))
    check("НАСТОЯЩАЯ БЕДА: нагрузка держится, работы харнеса нет — тревога", 1, alarms({"miner.service": 0.95}))
    check("чужое делит процессор с харнесом поровну — тревога", 1, alarms({"helpers": 0.35, "miner.service": 0.6}))
    check("процессор свободен, а нагрузка держится (ждут диска) — тревога", 1, alarms({"helpers": 0.1}))
    check("диспетчер процессов давно не меряет — тревога, как без замера", 1, alarms({"helpers": 0.9}, minutes_ago=30))


def _spin_cases(check) -> None:
    """Зациклившийся процесс; строки — вид `ps -eo pid=,etimes=,times=,comm=` с живой машины."""
    calm = "     71  532182   16637 kcompactd0\n"

    def said(rows: str, code: int = 0) -> list[str]:
        def answer(command, **_):
            is_ps = command[0] == "ps"
            return subprocess.CompletedProcess(command, code if is_ps else 0, rows if is_ps else "Use%\n 1%\n", "")
        return [trouble for trouble in проверить_машину(answer) if "процесс" in trouble]

    found = said(calm + "3901234   10800   10790 python3\n")
    check("БОЛЬНОЙ: процесс крутится три часа — тревога с pid, именем и часами", (1, True),
          (len(found), all(word in "".join(found) for word in ("3901234", "python3", "3.0 ч"))))
    check("потоки заняли больше ядра — тревога", 1, len(said("3901234   10800   40000 node\n")))
    check("БОЛЬНОЙ: машина загружена, циклу досталось 0,83 ядра (замер: 58 с из 70) — тревога", 1,
          len(said("3901234   10800    8949 python3\n")))
    check("долгий процесс занят на 0,18 ядра — молчание", [], said("3901234   86400   15552 node\n"))
    check("живёт шестые сутки, занят на 3 % — молчание", [], said(calm))
    check("на полном ядре, но моложе двух часов — молчание", [], said("3901234    7000    6990 python3\n"))
    check("ps не ответил — «не проверено», а не «чисто»", True, "не проверено" in "".join(said("", code=1)))
    check("ps ответил пусто — «не проверено»", True, "не проверено" in "".join(said("")))


def _самотест() -> int:
    """Пробы на подставных данных: машина не трогается.

    Самотест у осмотра был ОБЪЯВЛЕН в реестре и отсутствовал в коде: ключ
    `--selftest` молча проваливался в обычный прогон, ставил метку свежести и
    при находке написал бы владельцу — проба играла на боевом
    ([[the-probe-played-on-production]]).
    """
    плохо = 0
    всего = 0

    def проба(имя, ждём, вышло):
        nonlocal плохо, всего
        всего += 1
        if ждём == вышло:
            print(f"  ок    {имя}")
        else:
            print(f"  ПЛОХО {имя}: ждали «{ждём}», вышло «{вышло}»")
            плохо += 1

    здоровый = {"имя": "целый", "образ": "nginx:1", "основа": "nginx",
                "потолок": 1 << 30, "перезапуск": "unless-stopped",
                "порты": [("127.0.0.1", "8080")]}
    проба("здоровый контейнер претензий не даёт", 0,
          len(судить_контейнеры([здоровый], наши=[])))
    проба("нет потолка памяти — находка", 1,
          len(судить_контейнеры([{**здоровый, "потолок": 0}], наши=[])))
    # База — законное исключение, и оно НАЗВАНО списком, а не подразумевается.
    проба("базе потолок не обязателен", 0,
          len(судить_контейнеры([{**здоровый, "потолок": 0, "основа": "postgres"}], наши=[])))

    # БОЛЬНОЙ: производный образ базы (pgvector, своя сборка FROM postgres/mysql)
    # по имени не узнаётся, а PG_MAJOR/MYSQL_MAJOR в Config.Env наследует от
    # официального образа. Судится через живые_контейнеры: основу считает она.
    def _осмотр(образ, env):
        class _Имена:
            returncode, stdout, stderr = 0, "x\n", ""

        class _Осмотр:
            returncode, stderr = 0, ""
            stdout = json.dumps([{"Name": "/x", "Config": {"Image": образ, "Env": env},
                                  "HostConfig": {"Memory": 0, "RestartPolicy": {"Name": "always"}}}])
        живые = живые_контейнеры(lambda к, **_: _Имена() if "ps" in к else _Осмотр(), docker_стоит=True)
        return len(судить_контейнеры(живые, наши=[]))
    проба("БОЛЬНОЙ: pgvector с PG_MAJOR без потолка — не находка", 0,
          _осмотр("pgvector/pgvector:pg16", ["PATH=/usr/bin", "PG_MAJOR=16"]))
    проба("БОЛЬНОЙ: своя сборка с PG_MAJOR без потолка — не находка", 0,
          _осмотр("html-bot-postgres:latest", ["PG_MAJOR=15", "LANG=C.UTF-8"]))
    проба("БОЛЬНОЙ: своя сборка с MYSQL_MAJOR без потолка — не находка", 0,
          _осмотр("registry.local/myapp-db:2", ["MYSQL_MAJOR=8.0"]))
    проба("БОЛЬНОЙ: сборка на MariaDB (MARIADB_MAJOR) без потолка — не находка", 0,
          _осмотр("shop-mariadb:1", ["MARIADB_MAJOR=11.4"]))
    # Узда: признак — переменная окружения, а не слово в имени и не любое Env.
    проба("приложение без признака базы без потолка — находка", 1,
          _осмотр("myapp:1", ["PATH=/bin", "NODE_VERSION=22"]))
    проба("«postgres» в имени без PG_MAJOR (экспортёр) — находка", 1,
          _осмотр("prometheuscommunity/postgres-exporter:v0.15", ["PATH=/bin"]))
    проба("PG_MAJOR лишь в значении чужой переменной — находка", 1,
          _осмотр("myapp:1", ["NOTE=PG_MAJOR=16"]))
    проба("нет политики перезапуска — находка", 1,
          len(судить_контейнеры([{**здоровый, "перезапуск": "no"}], наши=[])))

    наружу = {**здоровый, "порты": [("", "6380")]}
    # БОЛЬНОЙ: порт наружу при СТОЯЩЕМ запоре — не находка, иначе осмотр
    # краснел бы каждое утро на соседнем проекте, а краснящий зря отключают.
    проба("БОЛЬНОЙ: порт наружу при стоящем запоре — не находка", 0,
          len(судить_порты([наружу], (True, "правила стоят"))))
    # БОЛЬНОЙ: тот же порт при снятом запоре — находка С НАЗВАННЫМ портом.
    итог = судить_порты([наружу], (False, "правила не совпадают"))
    проба("БОЛЬНОЙ: запор снят — находка называет порт", "да",
          "да" if len(итог) == 1 and "6380" in итог[0] else f"нет: {итог}")
    # БОЛЬНОЙ: запор не спрошен — это НЕ «закрыто». Третий ответ обязан
    # доходить до владельца, а не растворяться в зелени.
    проба("БОЛЬНОЙ: запор не спрошен — находка, а не тишина", 1,
          len(судить_порты([наружу], (None, "прав на чтение правил нет"))))
    # 80 и 443 наружу законны — их отдаёт сам сайт.
    проба("порт 443 наружу законен", 0,
          len(судить_порты([{**здоровый, "порты": [("", "443")]}], (False, ""))))

    # БОЛЬНОЙ (копии сети 10.11.2026): порт, разрешённый в DOCKER_PORTS_ALLOWED, краснел
    # каждую ночь — список был в коде, а ключ не читался. Разрешение — порт С
    # ПРОТОКОЛОМ: тот же номер по tcp не разрешён.
    удп = {**здоровый, "порты": [("", "15637/udp")]}
    было = КОНФИГ.get("DOCKER_PORTS_ALLOWED")
    КОНФИГ["DOCKER_PORTS_ALLOWED"] = "15637/udp"
    проба("БОЛЬНОЙ: порт из DOCKER_PORTS_ALLOWED при неспрошенном запоре — не находка", 0,
          len(судить_порты([удп], (None, "прав на чтение правил нет"))))
    проба("тот же номер по tcp не разрешён — находка", 1,
          len(судить_порты([{**здоровый, "порты": [("", "15637/tcp")]}],
                           (None, "прав на чтение правил нет"))))
    КОНФИГ["DOCKER_PORTS_ALLOWED"] = "8080, 15637/udp"
    проба("элемент без протокола значит tcp", 0,
          len(судить_порты([{**здоровый, "порты": [("", "8080/tcp")]}], (False, ""))))
    if было is None:
        КОНФИГ.pop("DOCKER_PORTS_ALLOWED")
    else:
        КОНФИГ["DOCKER_PORTS_ALLOWED"] = было

    class _ИменаУдп:
        returncode, stdout, stderr = 0, "x\n", ""

    class _ОсмотрУдп:
        returncode, stderr = 0, ""
        stdout = json.dumps([{"Name": "/x", "Config": {"Image": "game:1", "Env": []},
                              "HostConfig": {"Memory": 1, "RestartPolicy": {"Name": "always"},
                                             "PortBindings": {"15637/udp": [{"HostIp": "", "HostPort": "15637"}]}}}])
    живые = живые_контейнеры(lambda к, **_: _ИменаУдп() if "ps" in к else _ОсмотрУдп(), docker_стоит=True)
    проба("БОЛЬНОЙ: протокол привязки берётся у docker", "15637/udp", живые[0]["порты"][0][1])

    # БОЛЬНОЙ (копии сети 11.11.2026): одноразовые контейнеры прогона тестов продукта
    # («sample-32-test-<PID>-node») живут минуты — политика перезапуска им не нужна,
    # и ночная тревога о ней была ложной. Потолок памяти судится и у них.
    временный = {**здоровый, "имя": "sample-32-test-12345-node", "перезапуск": "no"}
    проба("БОЛЬНОЙ: временный контейнер прогона без перезапуска — не находка", 0,
          len(судить_контейнеры([временный], наши=[])))
    проба("временный без потолка памяти — находка остаётся", 1,
          len(судить_контейнеры([{**временный, "потолок": 0}], наши=[])))
    проба("постоянный контейнер без перезапуска — находка", 1,
          len(судить_контейнеры([{**временный, "имя": "sample-32-test-api-1"}], наши=[])))
    # БОЛЬНОЙ (копии сети 18.11.2026): контейнер проверки ветки deploy.sh --проверка
    # («<проект>-check-<PID>-<время>-<имя>», scripts/lib/door_checks.sh) — тоже
    # одноразовый; тревога краснела, пока шла любая проверка ветки. Судятся и
    # умолчание кода, и шаблон, который пакет кладёт в harness.conf.
    проверка = {**временный, "имя": "cf-check-1679168-1794953635-videofactory"}
    поставлено: dict = {}
    _read_conf(Path(__file__).resolve().parents[1] / "config" / "harness.conf", поставлено)
    было = КОНФИГ.pop("HYGIENE_TRANSIENT_CONTAINERS", None)
    for откуда, шаблон in (("умолчание кода", None),
                           ("harness.conf пакета", поставлено.get("HYGIENE_TRANSIENT_CONTAINERS", "^$"))):
        if шаблон is not None:
            КОНФИГ["HYGIENE_TRANSIENT_CONTAINERS"] = шаблон
        проба(f"БОЛЬНОЙ: контейнер проверки ветки без перезапуска — не находка ({откуда})", 0,
              len(судить_контейнеры([проверка], наши=[])))
        проба(f"служба «cf-check-api-1» без перезапуска — находка ({откуда})", 1,
              len(судить_контейнеры([{**проверка, "имя": "cf-check-api-1"}], наши=[])))
        # БОЛЬНОЙ (sample-35 21.11.2026): одноразовый «docker compose run» — «<проект>-<служба>-run-<hex>».
        проба(f"БОЛЬНОЙ: контейнер compose run без перезапуска — не находка ({откуда})", 0,
              len(судить_контейнеры([{**проверка, "имя": "sample-35-backend-run-3f9a2c1d0e7b"}], наши=[])))
        проба(f"служба «sample-35-run-api-1» без перезапуска — находка ({откуда})", 1,
              len(судить_контейнеры([{**проверка, "имя": "sample-35-run-api-1"}], наши=[])))
        # БОЛЬНОЙ (sample-35 04.12 и 10.12.2026): слот прогона тестов «<проект>-test-slot-p<N>».
        проба(f"БОЛЬНОЙ: слот прогона тестов без перезапуска — не находка ({откуда})", 0,
              len(судить_контейнеры([{**проверка, "имя": "sample-35-test-slot-p3"}], наши=[])))
        проба(f"служба «sample-35-test-slot-api-1» без перезапуска — находка ({откуда})", 1,
              len(судить_контейнеры([{**проверка, "имя": "sample-35-test-slot-api-1"}], наши=[])))
        проба(f"служба «sample-35-slot-p3» без перезапуска — находка ({откуда})", 1,
              len(судить_контейнеры([{**проверка, "имя": "sample-35-slot-p3"}], наши=[])))
    if было is not None:
        КОНФИГ["HYGIENE_TRANSIENT_CONTAINERS"] = было
    было = КОНФИГ.get("HYGIENE_TRANSIENT_CONTAINERS")
    КОНФИГ["HYGIENE_TRANSIENT_CONTAINERS"] = "^proba-"
    проба("шаблон временных — из конфига", (0, 1),
          (len(судить_контейнеры([{**временный, "имя": "proba-1"}], наши=[])),
           len(судить_контейнеры([временный], наши=[]))))
    if было is None:
        КОНФИГ.pop("HYGIENE_TRANSIENT_CONTAINERS")
    else:
        КОНФИГ["HYGIENE_TRANSIENT_CONTAINERS"] = было

    # БОЛЬНОЙ: docker не ответил. Пустой список значил бы «нарушений нет»
    # ровно в тот момент, когда машина больна сильнее всего.
    class _Отказ:
        returncode, stdout, stderr = 1, "", "Cannot connect to the Docker daemon"
    проба("БОЛЬНОЙ: docker не ответил — None, а не пустой список", None,
          живые_контейнеры(lambda *а, **к: _Отказ(), docker_стоит=True))

    class _Пусто:
        returncode, stdout, stderr = 0, "", ""
    проба("docker ответил, но контейнеров нет — пустой список", [],
          живые_контейнеры(lambda *а, **к: _Пусто(), docker_стоит=True))

    # БОЛЬНОЙ 14.10.2026: docker на машине не установлен — запускать контейнеры
    # нечем, а гигиена ночью слала владельцу «нарушений 1». Опрос не зовётся.
    def _нельзя_звать(*а, **к):
        raise AssertionError("docker не установлен, а его опрашивают")
    проба("БОЛЬНОЙ: docker не установлен — контейнеров нет, это не нарушение", [],
          живые_контейнеры(_нельзя_звать, docker_стоит=False))

    # БОЛЬНОЙ: запор отвечает 77 «не смог прочитать» — это None, не False.
    class _НеПрочёл:
        returncode, stdout, stderr = 77, "iptables: не смог прочитать правила", ""
    from roots import project_root                          # noqa: PLC0415
    тут = project_root(Path(__file__).resolve().parents[2])
    проба("БОЛЬНОЙ: запор не прочитался — ответ «не знаю», а не «снят»", None,
          запор_стоит(тут, lambda *а, **к: _НеПрочёл())[0])

    # БОЛЬНОЙ: сосед по машине НАЗЫВАЕТСЯ, но нашей бедой не считается —
    # иначе осмотр краснел бы каждое утро на чужом проекте, который нам
    # править не велено, и его бы отключили.
    чужой = {**здоровый, "имя": "sosed-redis-1", "потолок": 0}
    проба("БОЛЬНОЙ: чужой контейнер без потолка — не наша беда", 0,
          len(судить_контейнеры([чужой], наши=["app"])))
    # БОЛЬНОЙ: а вот порт ЧУЖОГО контейнера наружу — наша беда: дыра в машине
    # одна на всех, и 03.10 в интернет её отдал именно сосед.
    проба("БОЛЬНОЙ: порт чужого контейнера наружу при снятом запоре — беда", 1,
          len(судить_порты([{**чужой, "потолок": 1 << 30, "порты": [("", "6380")]}],
                           (False, "правила не совпадают"))))
    проба("наш контейнер без потолка — беда", 1,
          len(судить_контейнеры([{**чужой, "имя": "app-api-1"}], наши=["app"])))
    # БОЛЬНОЙ: пустой список «наших» значит ВСЕ наши — установка без соседей
    # не должна молчать о собственных службах.
    проба("БОЛЬНОЙ: список наших пуст — судятся все", 1,
          len(судить_контейнеры([чужой], наши=[])))

    # БОЛЬНОЙ: отказ рукопожатия обязан нести СЛОВА openssl. «Просрочен» и
    # «сайт не отвечает» — разные беды, и одним словом их не назвать.
    class _Просрочен:
        returncode, stdout = 1, ""
        stderr = "verify error:num=10:certificate has expired\n"
    сутки, почему = срок_сертификата("проба", lambda *а, **к: _Просрочен())
    проба("БОЛЬНОЙ: причина отказа — словами openssl", "да",
          "да" if сутки is None and "has expired" in почему else f"нет: {сутки}, {почему}")

    def _судья(код, вывод):
        return lambda *а, **к: subprocess.CompletedProcess(а, код, вывод, "нет списка")
    по_группам = {"пакеты": "обязательное\tjq\tнет jq\tjq\nжелательное\tк\tнет к\t-\n",
                  "права": "обязательное\tпроект\tнет записи\t-\n"}
    проба("предпосылка снята с машины — находка с командой, желательная — нет, право — без команды",
          ["нет jq. Поставить: sudo apt-get install -y jq", "нет записи"],
          проверить_предпосылки(lambda команда, **к: _судья(0, по_группам[команда[-1]])()))
    проба("БОЛЬНОЙ: права не осмотрены — недостающий пакет всё равно назван", ["нет jq", "предпосылки не"],
          [б[:len(н)] for б, н in zip(проверить_предпосылки(
              lambda команда, **к: _судья(0 if команда[-1] == "пакеты" else 2, по_группам["пакеты"])()),
              ("нет jq", "предпосылки не"))])
    проба("БОЛЬНОЙ: судья не прочитал список — это не «всё на месте»", 1,
          len(проверить_предпосылки(_судья(2, ""))))

    # Сайты не объявлены — проверять нечего, и это сказано вслух.
    проба("сайты не объявлены — претензий нет", 0, len(проверить_сертификаты([])))

    # БОЛЬНОЙ: уборка уже отправила весть о диске — вторая от гигиены удваивает её.
    import tempfile
    с = 1_800_000_000.0
    с_iso = dt.datetime.fromtimestamp(с - 3600, dt.timezone.utc).isoformat(timespec="seconds")
    with tempfile.TemporaryDirectory(prefix="гигиена-стенд-") as стенд:
        Путь = Path(стенд, "disk-alert")
        КОНФИГ["HEARTBEAT_DIR"] = стенд
        Путь.write_text(json.dumps({"процент": 90, "когда": с_iso}, ensure_ascii=False), encoding="utf-8")
        проба("БОЛЬНОЙ: метка тревоги свежая — гигиена не шлёт вторую весть", "да",
              "да" if тревога_диска_отправлена(с) else "нет")

        class _Диск90:
            returncode, stderr, stdout = 0, "", "Use%\n 90%\n"
        свежая = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
        Путь.write_text(json.dumps({"процент": 90, "когда": свежая}, ensure_ascii=False), encoding="utf-8")
        проба("БОЛЬНОЙ: диск 90 % при свежей метке — «диск занят» в бедах нет", 0,
              sum("диск занят" in б for б in проверить_машину(lambda *а, **к: _Диск90())))
        Путь.unlink()
        проба("диск 90 % без метки — беда есть", 1,
              sum("диск занят" in б for б in проверить_машину(lambda *а, **к: _Диск90())))
        Путь.write_text(json.dumps({"процент": 90, "когда": с_iso}, ensure_ascii=False), encoding="utf-8")
        Путь.write_text(json.dumps({"процент": 90, "когда": с_iso}, ensure_ascii=False), encoding="utf-8")
        проба("метка старше DISK_ALERT_REPEAT_H — весть положена снова", None,
              тревога_диска_отправлена(с + 24 * 3600))
        Путь.write_text("{не json", encoding="utf-8")
        проба("нечитаемая метка = метки нет", None, тревога_диска_отправлена(с))
        Путь.unlink()
        проба("метки нет — беда остаётся за гигиеной", None, тревога_диска_отправлена(с))

    # Код выхода делит нарушения на аварию и хозяйство: судится сам main на подставных осмотрах.
    def _код(контейнеры, сертификаты=(), shelter=()):
        подмена = {"живые_контейнеры": lambda: контейнеры, "запор_стоит": lambda _к: (False, "стенд"),
                   "проверить_границы": lambda _к: [], "проверить_машину": lambda: [],
                   "проверить_предпосылки": lambda: [], "check_guard_shelter": lambda: list(shelter),
                   "проверить_сертификаты": lambda: list(сертификаты), "НАШИ": []}
        было_g = {имя: globals()[имя] for имя in подмена}
        было_argv = sys.argv
        globals().update(подмена)
        sys.argv = ["server_hygiene_check.py", "--кратко"]
        try:
            return main()
        finally:
            globals().update(было_g)
            sys.argv = было_argv
    проба("чистая машина — код 0", 0, _код([здоровый]))
    проба("нет потолка памяти — код 1, хозяйство", 1, _код([{**здоровый, "потолок": 0}]))
    проба("БОЛЬНОЙ: порт наружу без запора — код 4, авария", НАРУШЕНИЯ_С_ТРЕВОГОЙ,
          _код([{**здоровый, "потолок": 0, "порты": [("", "6380")]}]))
    проба("БОЛЬНОЙ: сертификат сайта — код 4, авария", НАРУШЕНИЯ_С_ТРЕВОГОЙ,
          _код([здоровый], ["сертификат сайт.рф: осталось 3 сут"]))

    проба("запас сторожа без укладки — код 1, карточка смене", 1, _код([здоровый], shelter=["запас"]))
    _shelter_cases(проба)
    _load_cases(проба)
    _spin_cases(проба)

    print(f"самотест: всё зелено (проб {всего})" if not плохо else f"самотест: красных {плохо} из {всего}")
    return 1 if плохо else 0


def main() -> int:
    if "--selftest" in sys.argv:
        return _самотест()
    # `--только-compose` для CI: там другая машина, и её диск со свопом к нашему
    # серверу отношения не имеют — а правила compose проверить надо ДО вливания.
    корень = Path(КОНФИГ.get("PROJECT_DIR", "."))
    контейнеры = живые_контейнеры()
    тревоги: list[str] = []
    if контейнеры is None:
        беды = ["docker не ответил — живые контейнеры не осмотрены, "
                "это НЕ «нарушений нет»"]
    else:
        print(f"  (осмотрено живых контейнеров: {len(контейнеры)})")
        беды = судить_контейнеры(контейнеры) + проверить_границы(контейнеры)
        тревоги = судить_порты(контейнеры, запор_стоит(корень))
    беды += проверить_машину() + проверить_предпосылки() + check_guard_shelter()
    тревоги += проверить_сертификаты()
    if "--кратко" not in sys.argv:
        for б in тревоги:
            print("  !", б)
        for б in беды:
            print("  •", б)
    print(f"гигиена сервера: нарушений {len(тревоги) + len(беды)}")
    return НАРУШЕНИЯ_С_ТРЕВОГОЙ if тревоги else 1 if беды else 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except SystemExit:
        raise
    except Exception as e:                                  # noqa: BLE001
        raise _сломана(e) from None
