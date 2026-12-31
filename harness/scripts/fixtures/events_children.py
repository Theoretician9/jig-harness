"""Тела дочерних процессов scripts/test_events_lib.py: исполняются после CHILD_HEAD, где даны ev, out, os, sys, json."""

# Ротация застряла под замком и переименовывает через 2,2 с: часть писателей к этому времени
# пишет без замка, часть ещё ждёт. Самостоятельная программа, путь журнала — первый довод.
STUCK_ROTATION = """
import fcntl, os, sys, time
p = sys.argv[1]
fd = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o640)
fcntl.flock(fd, fcntl.LOCK_EX)
print('locked', flush=True)
sys.stdin.readline()
time.sleep(2.2)
os.rename(p, p + '.1')
time.sleep(1)
"""

STUCK_WRITER = """
import threading, time
w, got = int(os.environ['W']), []
def one(k):
    time.sleep(k * 0.1)
    got.append(ev.emit(src='probe', event='stuck.x', outcome='ok', journal='stuck', task='hr.stuck', data={'w': w, 'k': k}))
threads = [threading.Thread(target=one, args=(k,)) for k in range(8)]
[t.start() for t in threads]
[t.join() for t in threads]
out(sum(got))
"""

# Запись обрывается на десятом байте, и следом сразу ложится строка соседа.
SHORT_WRITE_NEIGHBOUR = r"""
real, line = os.write, b'{"neighbour": 1}\n'
def cut(fd, payload):
    os.write = real
    done = real(fd, payload[:10])
    real(fd, line)
    os.lseek(fd, -len(line), os.SEEK_CUR)
    return done
os.write = cut
p = os.path.join(os.environ['HARNESS_LOG_DIR'], 'sw.jsonl')
out([ev._append_line(p, 0o640, b'{"mine": "xxxxxxxx"}\n'), ev._append_line(p, 0o640, b'{"after": 1}\n')])
"""

# «during» пишет настоящий писатель, пока свёртка думает; «late» ложится без замка между
# дочиткой хвоста и подменой файла.
SLOW_FOLD = r"""
import threading, time
p = os.path.join(ev.state_dir(), 'lost.jsonl')
def row(name):
    return json.dumps({'journal': name, 'src': 's', 'reason': 'r', 'kind': 'lost'}).encode() + b'\n'
for _ in range(3):
    ev._record_lost('old', 's', 'r', 'mangled')
folded, swap, said = ev._folded, ev.atomic_write, []
def slow(lines):
    writer.start()
    time.sleep(2.6)
    return folded(lines)
def swap_late(path, text, *rest):
    with open(path, 'ab') as fh:
        fh.write(row('late'))
    swap(path, text, *rest)
writer = threading.Thread(target=lambda: said.append(ev._append_line(p, 0o660, row('during'))))
ev._folded, ev.atomic_write = slow, swap_late
count = ev.fold_lost(0)
writer.join()
out([said, count])
"""
