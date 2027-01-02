#!/usr/bin/env python3
"""Проба: обновление называет права панели, разошедшиеся с шаблоном выпуска.

Откуда взято. 03.12.2026 кнопка режима (harness-mode.py) привезла пятую строку в
harness/panel/sudoers-paneli.in. Права панели раскладывает только установщик
(шаг 10, под root); update.py root не имеет и молчал: у обновлённой копии
кнопка отвечала бы отказом прав, а владелец не узнал бы, какой командой это
лечится. Обновление обязано назвать расхождение в root_part_gaps — тогда
владелец получает одну команду установщика.

Судится копия прав для гейтов (/etc/harness/sudo-rights.txt, шаг 12): сам
/etc/sudoers.d агенту закрыт. Шаблон берётся из проекта (КОРЕНЬ), подстановки
@PROJECT_DIR@ и @AGENT_USER@ — из паспорта копии, как у установщика.

Стенд — свой временный каталог: паспорт (HARNESS_INSTALL_CONF), каталог etc
с копией прав, проект с шаблоном. Боевые /etc и проект не читаются.
Дверь мутаций: UPDATE_PY — update.py под пробой.
Прогон: python3 scripts/test_update_panel_rights.py   Код: 0 — все случаи прошли.
"""
import importlib.util
import os
import shutil
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE / "lib"))
from selftest_cases import Cases  # noqa: E402

UPDATE = Path(os.environ.get("UPDATE_PY") or HERE / "update.py")
# Сначала место проекта (scripts/ рядом с harness/), затем пакета (scripts/ уже внутри harness/).
TEMPLATE = next(place for place in (HERE.parent / "harness" / "panel" / "sudoers-paneli.in",
                                    HERE.parent / "panel" / "sudoers-paneli.in") if place.is_file())
PANEL_FILE = "/etc/sudoers.d/harness-panel"

stand = Path(tempfile.mkdtemp(prefix="harness-run-panel-rights-"))
project = stand / "проект"
agent = "стенд-агент"
(project / "harness" / "panel").mkdir(parents=True)
shutil.copy(TEMPLATE, project / "harness" / "panel" / "sudoers-paneli.in")
(stand / "state" / "account").mkdir(parents=True)
install_conf = stand / "install.conf"
install_conf.write_text(f'PROJECT_DIR="{project}"\nAGENT_USER="{agent}"\nSTATE_DIR="{stand / "state"}"\n',
                        encoding="utf-8")
os.environ.update(HARNESS_INSTALL_CONF=str(install_conf), HARNESS_CONF=str(stand / "harness.conf"),
                  PROJECT_DIR=str(project), AGENT_USER=agent)

spec = importlib.util.spec_from_file_location("update_under_probe", UPDATE)
update = importlib.util.module_from_spec(spec)
spec.loader.exec_module(update)
update.КОРЕНЬ = project


def rendered(project_dir: Path = project, user: str = agent) -> str:
    return (TEMPLATE.read_text(encoding="utf-8")
            .replace("@PROJECT_DIR@", str(project_dir)).replace("@AGENT_USER@", user))


def panel_gaps(panel_text) -> list:
    """Пробелы root-части про панель при копии прав с этим разделом панели (None — раздела нет)."""
    etc = Path(tempfile.mkdtemp(prefix="etc-", dir=stand))
    (etc / "harness").mkdir()
    text = "# файл: /etc/sudoers.d/50-agent\nagent ALL=(root) NOPASSWD: /usr/bin/ss -ltnp\n"
    if panel_text is not None:
        text += f"# файл: {PANEL_FILE}\n{panel_text}"
    (etc / "harness" / "sudo-rights.txt").write_text(text, encoding="utf-8")
    gaps = update.root_part_gaps(etc=etc, enabled=lambda unit: True)
    return [g for g in gaps if "панел" in g]


rules = [line for line in rendered().splitlines() if line.strip() and not line.startswith("#")]
mode_rule = next((line for line in rules if "harness-mode.py" in line), None)
c = Cases()
c.check("стенд: в шаблоне выпуска есть строка harness-mode.py", True, mode_rule is not None)
c.check("права панели совпадают с шаблоном — тишина", [], panel_gaps(rendered()))

without_mode = "".join(f"{line}\n" for line in rendered().splitlines() if line != mode_rule)
gaps = panel_gaps(without_mode)
c.check("нет строки harness-mode.py (живой случай 03.12) — один пробел", 1, len(gaps))
c.check("пробел называет недостающий скрипт", True, bool(gaps) and "harness-mode.py" in gaps[0])
c.check("пробел называет файл прав панели", True, bool(gaps) and PANEL_FILE in gaps[0])

gaps = panel_gaps(None)
c.check("раздела прав панели в копии нет — пробел назван", True, len(gaps) == 1 and PANEL_FILE in gaps[0])

stale = rendered() + f"harness-panel ALL=(root) NOPASSWD: /usr/bin/python3 {project}/scripts/old.py *\n"
gaps = panel_gaps(stale)
c.check("лишняя строка, которой в шаблоне нет, — пробел", True, len(gaps) == 1 and "old.py" in gaps[0])

other_mode = mode_rule.replace("NOPASSWD:", "NOPASSWD: NOEXEC:")
gaps = panel_gaps(rendered().replace(mode_rule, other_mode))
c.check("правило то же по имени, но другое текстом, — оба текста названы", True,
        len(gaps) == 1 and f"нет правил: «{mode_rule}»" in gaps[0] and f"лишние правила: «{other_mode}»" in gaps[0])

c.check("права с чужим PROJECT_DIR — пробел (судится подстановка паспорта)", 1,
        len(panel_gaps(rendered(project_dir=Path("/var/www/Чужой")))))
c.check("права с чужим AGENT_USER — пробел", 1, len(panel_gaps(rendered(user="другой"))))
c.check("комментарии и пустые строки шаблона не судятся", [],
        panel_gaps("\n".join(rules) + "\n"))

(project / "harness" / "panel" / "sudoers-paneli.in").unlink()
gaps = panel_gaps(rendered())
c.check("шаблона в проекте нет — пробел назван, а не тишина", True,
        len(gaps) == 1 and "sudoers-paneli.in" in gaps[0])

shutil.rmtree(stand, ignore_errors=True)
print(f"{'ВСЁ ЗЕЛЁНОЕ' if c.ok else 'ЕСТЬ КРАСНЫЕ'}: путей {c.paths}, провалов {c.failures}")
sys.exit(0 if c.ok else 1)
