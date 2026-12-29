#!/bin/sh
# Единственная дорога харнеса к docker: доводы те же, код возврата и вывод — самого docker.
#
# Отдельная программа, а не функция: её зовут и оболочка, и python, и из-под timeout с sudo -u.
# Звать через /bin/sh — бит исполнения раскладка не обещает:
#
#   /bin/sh scripts/lib/docker_road.sh ps -aq
#
# Прямой вызов в новом месте не пускает scripts/check-docker-calls.py.
exec docker "$@"
