# Часть scripts/update.py: свои коммиты копии и ветка-страховка.
# Исполняется в пространстве имён update.py (exec), а не импортом: имена частей и точки
# входа общие, и подмена update.<имя> в пробе видна каждой части.

def _count_own_commits(каталог: Path, public: str) -> int | None:
    """Сколько коммитов пакета нет в публичном; 0 — пакет просто позади.
    None — git не ответил: считать «своих нет» значило бы стереть их сбросом."""
    ancestor = _гит("merge-base", "--is-ancestor", "HEAD", public, где=каталог)
    if ancestor.returncode == 0:
        return 0
    if ancestor.returncode != 1:
        return None
    count = _гит("rev-list", "--count", "HEAD", f"^{public}", где=каталог)
    if count.returncode != 0 or not count.stdout.strip().isdigit():
        return None
    return int(count.stdout.strip())


# Отказ уходит владельцу в канал: двадцать своих коммитов длиннее экрана.
OWN_COMMITS_LISTED = 10


def _own_commits_lines(каталог: Path, public: str) -> list:
    """«sha тема» своих коммитов пакета — тех, которых нет в публичном."""
    вышло = _гит("log", "--format=%h %s", "HEAD", f"^{public}", где=каталог)
    return [с for с in вышло.stdout.splitlines() if с.strip()] if вышло.returncode == 0 else []


def _own_commits_words(каталог: Path, public: str) -> str:
    строки = _own_commits_lines(каталог, public)
    if not строки:
        return ""
    остаток = len(строки) - OWN_COMMITS_LISTED
    хвост = f"; и ещё {остаток}" if остаток > 0 else ""
    return f" Свои коммиты: {'; '.join(строки[:OWN_COMMITS_LISTED])}{хвост}."


def _branch_exists(каталог: Path, name: str) -> bool:
    return _гит("show-ref", "--verify", "--quiet", f"refs/heads/{name}",
                где=каталог).returncode == 0


def _save_own_and_reset(каталог: Path, прежний: str, public: str,
                        host: str | None) -> tuple[str | None, int | None, str | None]:
    """Свои коммиты пакета → ветка-страховка, и только затем пакет встаёт на
    публичный коммит; своих нет — ничего не делает. → (имя | None, число своих | None, причина отказа | None):
    при отказе пакет остался на своём коммите (И-1).

    Число считается здесь, прямо перед веткой: коммит, лёгший за время ворот
    «до», уезжает в ветку вместе с прочими.
    Занятое имя не затирается: `git branch` без -f не перезаписывает ветку,
    поэтому гонка за имя кончается отказом git, а не потерей чужой ветки."""
    own_count = _count_own_commits(каталог, public)
    if own_count is None:
        return None, None, "не удалось сосчитать свои коммиты пакета — пакет не тронут"
    if own_count == 0:
        return None, 0, None
    base_name = (f"server-{host or socket.gethostname()}-local-"
                 f"{time.strftime('%Y%m%d-%H%M')}")
    name = base_name
    for suffix in range(2, 102):
        if not _branch_exists(каталог, name):
            created = _гит("branch", name, прежний, где=каталог)
            if created.returncode == 0:
                break
            if not _branch_exists(каталог, name):
                return None, own_count, (f"ветка-страховка {name} не создалась: "
                                         f"{(created.stderr or created.stdout).strip()}")
        name = f"{base_name}-{suffix}"
    else:
        return None, own_count, f"не нашлось свободного имени ветки-страховки от {base_name}"
    count = _гит("rev-list", "--count", name, f"^{public}", где=каталог)
    if count.returncode != 0 or count.stdout.strip() != str(own_count):
        return name, own_count, (f"в ветке-страховке {name} число своих коммитов не сошлось: "
                                 f"{count.stdout.strip() or '?'} вместо {own_count}")
    reset = _гит("reset", "--hard", public, где=каталог)
    if reset.returncode != 0:
        # Отвергнутый на обновлении ссылки reset уже переписал индекс и дерево.
        restored = _гит("read-tree", "--reset", "-u", прежний, где=каталог)
        restore_note = ("" if restored.returncode == 0 else
                        f"; дерево на свой коммит вернуть не удалось: "
                        f"{(restored.stderr or restored.stdout).strip()}")
        return name, own_count, (f"пакет не встал на публичный коммит: "
                                 f"{(reset.stderr or reset.stdout).strip()}{restore_note}")
    return name, own_count, None


def _plural_ru(count: int, one: str, few: str, many: str) -> str:
    if count % 100 in range(11, 15) or count % 10 not in (1, 2, 3, 4):
        return many
    return one if count % 10 == 1 else few


def _commits_word(count: int) -> str:
    return _plural_ru(count, "коммит", "коммита", "коммитов")


def _branch_words(own_count: int, name: str) -> str:
    return (f" Свои правки пакета ({own_count} {_commits_word(own_count)}) сохранены "
            f"в ветке {name}. Они не потеряны, но в новую версию не перенесены.")


def _группа_без_ключа_владельца() -> str:
    """Причина отказа, если канал — группа, а паспорт не знает id владельца.

    Слово владельца в группе судится по from.id против TG_OWNER_ID. id из данных
    установки не выводим: from.id в них мог оставить любой участник группы, и
    вывод сделал бы владельцем первого написавшего. Поэтому — отказ до копии и
    перезапуска, пока владелец не впишет id сам."""
    паспорт = конф_модуль.из_файла(конф_модуль.путь_install_conf())
    канал = str(паспорт.get("TG_CHAT_ID") or "").strip()
    владелец = str(паспорт.get("TG_OWNER_ID") or "").strip()
    if not канал.startswith("-") or (владелец and not владелец.startswith("-")):
        return ""
    return ("канал — группа (TG_CHAT_ID начинается с «-»), а в install.conf нет TG_OWNER_ID: "
            "без него слово владельца в группе не отличить от слова других участников. "
            "Впиши в install.conf строку TG_OWNER_ID=\"<твой id>\" — свой from.id "
            "(числовой id, не отрицательный id группы; его видно в личке с ботом) — "
            "и повтори обновление. Ничего не тронуто")
