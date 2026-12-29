"""Общий помощник самотестов: случай «ждём/вышло → ок/ПЛОХО» и его счёт.

Один порядок доводов (имя, ждём, вышло) на все самотесты, и счёт путей ведёт
помощник: итоговая строка не держит чисел, вписанных руками. Пара —
selftest_cases.sh.
"""


class Cases:
    def __init__(self) -> None:
        self.paths = 0
        self.failures = 0
        self.failed = []

    def check(self, name: str, expected, actual) -> None:
        self.paths += 1
        if actual == expected:
            print(f"  ок    {name}")
        else:
            self.failures += 1
            self.failed.append(name)
            print(f"  ПЛОХО {name}: ждали «{expected}», вышло «{actual}»")

    def recall(self, limit: int = 5, width: int = 200) -> None:
        """Имена упавших ещё раз, перед итогом пробы: ворота и очередь хранят только хвост вывода."""
        if self.failures > limit:
            print(f"  … и раньше ещё {self.failures - limit}")
        for name in self.failed[-limit:]:
            print(f"  ПЛОХО {name[:width]}")

    @property
    def ok(self) -> bool:
        return self.failures == 0
