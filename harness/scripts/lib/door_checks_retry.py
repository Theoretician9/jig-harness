"""Плагин pytest двери выката: повтор упавших тестов внутри прогона.

Подключается как `-p door_checks_retry` (PYTEST_ADDOPTS), настраивается окружением:
  DCHK_RETRY_MAX  — порог числа упавших; 0 или не задан — повтора нет;
  DCHK_RETRY_DIR  — каталог записей повтора (JSON на каждый прогон pytest).

Флейк не должен стоить перезапуска всего прогона, поэтому
после основного цикла упавшие на call тесты идут второй раз, по одному. Все прошли —
код выхода pytest 0. Повтор меняет только код выхода: собственная логика шага
(«SKIPPED → провал» и т.п.) остаётся за шагом.
Повтора нет, если код выхода не «тесты упали» (прерывание, pytest.exit), упало
что-то кроме call (setup, teardown, сбор), сработал -x/--maxfail, идёт xdist или
упавших больше порога: массовое падение — не флейк. Повторный тест зелёный, только
если все три фазы (setup, call, teardown) прошли.
Повтор идёт полным протоколом теста, со всеми обёртками: предел времени и filterwarnings
действуют и на нём. Поэтому его отчёты видят и прочие плагины, и упавший дважды тест стоит
в сводке pytest двумя строками.
Настройка — только прогону, который запустил шаг: плагин забирает её из окружения, иначе
pytest, запущенный самим тестом, повторял бы свои нарочно красные тесты и клал записи в
каталог шага.
"""
import json
import os
import time

import pytest


def _take_limit():
    try:
        return int(os.environ.pop("DCHK_RETRY_MAX", "0"))
    except ValueError:
        return 0


# При импорте плагина, а не в pytest_configure: conftest грузится между ними, и pytest,
# запущенный из него, настройку унаследовал бы.
settings = {"limit": _take_limit(), "out": os.environ.pop("DCHK_RETRY_DIR", None)}


class Retry:
    def __init__(self, config, limit=0, out=None):
        self.config = config
        self.limit = limit
        self.out = out
        self.failed = []       # nodeid упавших на call, в порядке прогона
        self.other_failed = False
        self.reports = None    # отчёты повторяемого теста; None — идёт основной прогон

    def pytest_runtest_logreport(self, report):
        if self.reports is not None:
            self.reports.append(report)
            return
        if not report.failed:
            return
        if report.when == "call":
            self.failed.append(report.nodeid)
        else:
            self.other_failed = True

    def eligible(self, session):
        opt = self.config.option
        if self.limit <= 0 or not self.failed or self.other_failed:
            return False
        # Прерывание и pytest.exit дают другой код; ошибки сбора считаются в testsfailed.
        if session.exitstatus != pytest.ExitCode.TESTS_FAILED or session.testsfailed != len(self.failed):
            return False
        if session.shouldfail or session.shouldstop or getattr(opt, "maxfail", 0):
            return False
        if getattr(opt, "numprocesses", None) or hasattr(self.config, "workerinput"):
            return False
        return len(self.failed) <= self.limit

    def run_again(self, session):
        # nextitem — следующий повторяемый: фикстуры модуля и сессии не поднимаются
        # заново на каждый тест, а только при смене модуля.
        items = [i for i in session.items if i.nodeid in set(self.failed)]
        results = []
        for pos, item in enumerate(items):
            nxt = items[pos + 1] if pos + 1 < len(items) else None
            t0 = time.time()
            self.reports = []
            item.ihook.pytest_runtest_protocol(item=item, nextitem=nxt)
            ok = (not any(r.failed for r in self.reports)
                  and any(r.when == "call" and r.passed for r in self.reports))
            results.append({"name": item.nodeid, "passed": ok, "seconds": round(time.time() - t0, 2)})
        return results

    def save(self, results, recovered):
        if not self.out:
            return
        os.makedirs(self.out, exist_ok=True)
        path = os.path.join(self.out, f"retry-{os.getpid()}-{int(time.time() * 1000)}.json")
        with open(path, "w", encoding="utf-8") as fh:
            json.dump({"recovered": recovered, "tests": results}, fh, ensure_ascii=False)

    # Обёртка снаружи терминального отчёта: повтор идёт до его итога, а наша строка
    # печатается после — последней, чтобы «N failed» не читалось как итог.
    @pytest.hookimpl(wrapper=True, tryfirst=True)
    def pytest_sessionfinish(self, session):
        results = []
        recovered = False
        if self.eligible(session):
            results = self.run_again(session)
            recovered = all(r["passed"] for r in results)
            if recovered:
                session.testsfailed = 0
                session.exitstatus = pytest.ExitCode.OK
            self.save(results, recovered)
        yield
        reporter = self.config.pluginmanager.get_plugin("terminalreporter")
        if results and reporter:
            if recovered:
                line = f"door_checks_retry: {len(results)} флейков, повтор зелёный — код 0"
            else:
                line = f"door_checks_retry: повтор {len(results)} упавших — не все зелёные, код 1"
            reporter.write_line(line)


def pytest_configure(config):
    config.pluginmanager.register(Retry(config, **settings), "door_checks_retry_impl")
    settings.clear()  # pytest.main из самого теста настройку второй раз не получит
