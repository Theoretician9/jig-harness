"""Окружение для git в ЧУЖОМ для зовущего хранилище.

Git выставляет хуку GIT_DIR и GIT_INDEX_FILE проекта, и они старше `git -C <каталог>`:
вызов в другом каталоге без этой чистки судит хранилище проекта и молчит об ошибке.
"""
import os

PLACE_KEYS = ("GIT_DIR", "GIT_INDEX_FILE", "GIT_WORK_TREE", "GIT_COMMON_DIR")


def without_place() -> dict:
    return {key: value for key, value in os.environ.items() if key not in PLACE_KEYS}
