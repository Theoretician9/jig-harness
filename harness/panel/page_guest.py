"""Страницы вокруг входа: живая карта, приглашение войти, вход по ссылке, запасной вход, копия ключа."""
import html

from page_frame import _страница

_СТИЛЬ_КАРТЫ = """
#karta{max-width:1200px;margin:0 auto}
#karta svg{width:100%;height:auto;display:block}
#karta text{fill:var(--текст);font:12px -apple-system,"Segoe UI",Roboto,sans-serif}
#karta .тихо{fill:var(--тихо)}
#karta p{color:var(--тихо);text-align:center;margin:12vh 0}
#karta p.banner{margin:8px 0;text-align:left}
#karta svg.stale{filter:grayscale(1);opacity:.55}
"""


# Вкладка «План, ветки, выпуски»: сперва телефон 390 px, шире 900 — две колонки.
_СТИЛЬ_ВЕТОК = """
#vkladki{display:flex;gap:6px;max-width:1200px;margin:0 auto 14px;position:sticky;top:0;z-index:2;
  padding:6px 0;background:var(--фон)}
#vkladki button{flex:1 1 auto;white-space:nowrap;padding:10px 8px;font-size:.95rem}
[hidden]{display:none!important}
#vetki{max-width:1200px;margin:0 auto;overflow-wrap:anywhere}
#vetki.stale .live{filter:grayscale(1);opacity:.6}
#vetki h2{font-size:1.12rem;font-weight:650;margin:26px 2px 10px}
#vetki h3{font-size:.95rem;font-weight:600;color:var(--тихо);margin:18px 2px 8px}
#vetki p{margin:0}
#vetki .box{background:var(--карта);border:1px solid var(--рамка);border-radius:16px;padding:14px;margin:0 0 10px}
#vetki .pack{border-color:var(--фиолет);padding:14px 10px 4px}
#vetki .pack>.top{padding:0 4px 12px}
#vetki .pack .box{background:var(--карта2)}
#vetki .big{font-size:1.2rem;font-weight:650;line-height:1.3}
#vetki .name{font-size:1rem;font-weight:600;line-height:1.35}
#vetki .text{margin-top:6px}
#vetki .soft{color:var(--тихо);font-size:.9rem;margin-top:4px}
#vetki .tech{color:var(--тихо);font:.8rem/1.45 ui-monospace,Menlo,Consolas,monospace;margin-top:8px}
#vetki .bad{color:#ffa4a4}#vetki .wait{color:#ffc38f}#vetki .work{color:#7ee2a8}
#vetki .alarm{background:rgba(239,68,68,.16);border:1px solid var(--красн);border-radius:14px;
  padding:12px 14px;margin:0 0 12px;font-weight:600}
#vetki .steps{display:flex;gap:4px;margin:12px 0 0;padding:0;list-style:none}
#vetki .steps li{flex:1 1 0;min-width:0;height:6px;border-radius:99px;background:var(--рамка)}
#vetki .steps .past{background:#2f7d4f}
#vetki .steps .now{background:var(--зелён)}
#vetki .steps .now.wait{background:var(--оранж)}#vetki .steps .now.bad{background:var(--красн)}
#vetki .where{display:flex;justify-content:space-between;gap:10px;font-size:.88rem;margin-top:6px}
#vetki .where span:last-child{color:var(--тихо);white-space:nowrap}
#vetki details{margin-top:8px}
#vetki summary{cursor:pointer;color:var(--тихо);font-size:.9rem;padding:6px 0}
#vetki ul.list{margin:6px 0 0;padding-left:20px}
#vetki ul.list li{margin:4px 0}
#vetki .left{font-size:1.35rem;font-weight:650;margin-top:4px}
#vetki .tasks{padding-left:18px}
#vetki .tasks li{margin:10px 0}
#vetki .where-now{font-size:.9rem;color:var(--тихо)}
#vetki .where-now.work{color:#7ee2a8}#vetki .where-now.wait{color:#ffc38f}
#vetki .stage{border-top:1px solid var(--рамка);margin-top:14px;padding-top:14px}
#vetki .point{margin:14px 0 0;padding-left:12px;border-left:3px solid var(--рамка)}
#vetki .point.work{border-color:var(--зелён);color:inherit}#vetki .point.bad{border-color:var(--красн);color:inherit}
#vetki .bar{height:6px;border-radius:99px;background:var(--рамка);margin-top:8px;overflow:hidden}
#vetki .bar i{display:block;height:100%;border-radius:99px;background:var(--зелён)}
#vetki .chips{display:flex;gap:6px;margin:0 0 10px}
#vetki .chips button{padding:7px 14px}
#vetki .event{display:grid;grid-template-columns:3.2rem 1fr;gap:0 8px;padding:11px 2px;border-bottom:1px solid var(--рамка)}
#vetki .event time{color:var(--тихо);font-size:.9rem;padding-top:1px}
#vetki .badge{font-size:.86rem;font-weight:600}
@media(min-width:900px){#vetki .cols{display:grid;grid-template-columns:3fr 2fr;gap:0 24px;align-items:start}}
"""


def map_only_page() -> str:
    """Живая карта без второй вкладки — для фрейма нового вида. План, ветки и выпуски там свои разделы, а
    запомненная браузером вкладка открыла бы их вместо карты."""
    return _страница("Живая карта харнеса", f'<style>{_СТИЛЬ_КАРТЫ}</style><div id="karta"></div><script src="/puls/app.js"></script>')


def _страница_карты(тело_корня: str) -> str:
    """Оболочка живой карты: рисуют внешние скрипты, а не встроенные (CSP 'self').
    Вкладка веток стоит первой в разметке скриптов: видимость корней решает она."""
    return _страница("Живая карта харнеса", f'<style>{_СТИЛЬ_КАРТЫ}{_СТИЛЬ_ВЕТОК}</style>'
                     '<nav id="vkladki"><button type="button" data-tab="karta" class="выбрано">Вся система</button>'
                     '<button type="button" data-tab="vetki">План, ветки, выпуски</button></nav>'
                     f'<div id="karta">{тело_корня}</div><div id="vetki" hidden></div>'
                     '<script src="/puls/app.js"></script><script src="/puls/vetki.js"></script>')


def live_map_page() -> str:
    return _страница_карты("")


def live_map_login() -> str:
    """Страница без входа: «Войдите» внутри корня, скрипт его снимет при удачном входе."""
    return _страница_карты("<p>Войдите: нажмите «Карта» в чате ещё раз</p>")


def гость() -> str:
    return _страница("Панель харнеса", f"""
<div class="вход">
  <div class="значок" style="margin:0 auto 14px">✳</div>
  <h1 style="font-size:1.2rem;margin:0 0 10px">Панель управления харнесом</h1>
  <p class="мелко">Чтобы войти, напишите боту слово <b>панель</b> — он пришлёт
  ссылку. Она живёт десять минут и срабатывает один раз.</p>
  <p class="подсказка">Бот не отвечает? <a href="/zapasnoj"
  style="color:var(--оранж)">Запасной вход</a> — по длинному коду,
  выданному при установке.</p>
</div>""")


def вход_по_ссылке(живой: bool) -> str:
    """Страница видна ДВУМ: предпросмотру и хозяину протухшей ссылки.

    Владелец 27.09.2026: «я бы убрал кнопку "войти", она не нужна, по ссылке
    надо сразу попадать в панель» — человек с браузером входит прямо из
    обработчика GET (server.py), сюда он больше не попадает. Кнопки нет и в
    теле: нажать её мог бы только предпросмотр, а ему вход не нужен.
    """
    if живой:
        тело = ('<p class="мелко">Ссылка жива. Откройте её в браузере — '
                'панель откроется сразу.</p>')
    else:
        тело = ('<p class="мелко">Ссылка устарела или уже использована. '
                'Напишите боту «панель» ещё раз.</p>')
    return _страница("Вход в панель", f"""
<div class="вход">
  <div class="значок" style="margin:0 auto 14px">✳</div>
  <h1 style="font-size:1.2rem;margin:0 0 14px">Вход в панель харнеса</h1>
  {тело}
</div>""")


def запасной_вход(сообщение: str = "") -> str:
    """Вход долгим кодом: когда бот молчит и ссылку прислать некому."""
    полоска = (f'<p class="подсказка" style="color:var(--оранж)">'
               f'{html.escape(сообщение)}</p>' if сообщение else "")
    return _страница("Запасной вход", f"""
<div class="вход">
  <div class="значок" style="margin:0 auto 14px">✳</div>
  <h1 style="font-size:1.2rem;margin:0 0 10px">Запасной вход</h1>
  <p class="мелко">Он нужен, только если бот не отвечает и прислать ссылку
  некому. Введите длинный код, выданный при установке.</p>
  {полоска}
  <form method="post" action="/zapasnoj">
    <input type="text" name="код" autocomplete="off" placeholder="XXXXX-XXXXX-…"
      style="font:inherit;width:100%;padding:10px 14px;margin:10px 0;
      border-radius:99px;border:1px solid var(--рамка);
      background:var(--карта2);color:var(--текст)">
    <button type="submit" class="выбрано">Войти</button>
  </form>
  <p class="подсказка">Вход открывается через минуту после ввода — введите код
  ещё раз. О каждой попытке владельцу уходит сообщение. Опасные переключатели
  такой сессии недоступны: подтверждать их в боте некому.</p>
</div>""")


def key_copy(stage: str, csrf: str, message: str = "") -> str:
    """Запасная копия ключа выпуска: скачать один раз, потом ответить, сохранил ли.

    Вопрос стоит и до скачивания: после него браузер страницу не меняет, а скриптов на ней нет.
    Ответ раньше файла служба не примет."""
    def button(action: str, words: str, look: str = "", field: str = "") -> str:
        return (f'<form method="post" action="/key-copy"><input type="hidden" name="csrf" value="{html.escape(csrf)}">'
                f'{field}<button type="submit" name="action" value="{action}"{look}>{words}</button></form>')
    code_field = ('<input type="text" name="code" autocomplete="off" placeholder="Код из чата" required '
                  'style="font:inherit;width:100%;padding:10px 14px;margin:10px 0;border-radius:99px;'
                  'border:1px solid var(--рамка);background:var(--карта2);color:var(--текст)">')
    question = f"""<p>Файл сохранён в менеджере паролей?</p>
  <div class="кнопки" style="justify-content:center">{button("confirm", "Да, сохранил")}
  {button("again", "Нет, ещё раз")}</div>
  <p class="подсказка">Менеджер паролей не берёт файлы? Ничего не нажимай, напиши мне в чат.</p>"""
    body = {
        "ready": f"""<p class="мелко">Это запасная копия секретного ключа, которым я подписываю обновления.
  Если ключ пропадёт, а копии нет, обновления придётся ставить без защиты от подделки.</p>
  <p class="мелко">1. Введи код из чата и скачай файл. Лучше с компьютера, в обычном браузере.<br>
  2. Приложи к записи в менеджере паролей сам файл. Текст не копируй: такая копия может не подойти.<br>
  3. Открой запись заново и проверь, что файл на месте. Только потом удали его из загрузок.<br>
  4. Никому не пересылай файл, в том числе мне в чат.</p>
  <div>{button("download", "Скачать", ' class="выбрано"', code_field)}</div>
  <p>{button("code", "Прислать новый код")}</p>
  {question}""",
        "sent": f"""{question}
  <p class="подсказка">Если ты файл не скачивал, не отвечай здесь и сразу напиши мне в чат.</p>""",
        "confirmed": "<p>Готово, запасная копия подтверждена. Страница закрыта.</p>",
        "closed": "<p>Страница закрыта: время вышло или пять раз не подошёл код. Напиши мне в чат, открою заново.</p>",
    }[stage]
    note = f'<p style="color:var(--оранж)">{html.escape(message)}</p>' if message else ""
    return _страница("Запасная копия", f"""
<div class="вход">
  <h1 style="font-size:1.2rem;margin:0 0 10px">Запасная копия ключа обновлений</h1>
  {note}{body}
</div>""")
