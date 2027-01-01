"""Каркас страниц панели: общий стиль, обёртка страницы и цвет доли."""
import html

СТИЛЬ = """
:root{
  --фон:#0e0f12; --карта:#17191f; --карта2:#1d2028; --рамка:#252932;
  --текст:#f2f4f8; --тихо:#9aa3b2;
  --оранж:#ff5a1f; --фиолет:#7c5cff; --зелён:#22c55e; --красн:#ef4444;
}
*{box-sizing:border-box}
body{margin:0;padding:18px;background:var(--фон);color:var(--текст);
  font:16px/1.45 -apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,sans-serif}
.шапка{display:flex;align-items:center;justify-content:space-between;
  gap:12px;margin:4px 2px 18px}
.шапка h1{font-size:1.25rem;margin:0;font-weight:650;letter-spacing:-.01em}
.значок{width:38px;height:38px;border-radius:50%;display:grid;place-items:center;
  background:linear-gradient(135deg,var(--оранж),var(--фиолет));font-size:1.1rem}
.сетка{display:grid;gap:14px;grid-template-columns:repeat(auto-fit,minmax(260px,1fr))}
.карта{background:var(--карта);border:1px solid var(--рамка);border-radius:20px;
  padding:16px 18px}
.карта h2{margin:0 0 12px;font-size:.95rem;font-weight:600;color:var(--тихо);
  text-transform:none;letter-spacing:.01em}
.число{font-size:2rem;font-weight:700;letter-spacing:-.02em;line-height:1.1}
.мелко{color:var(--тихо);font-size:.86rem}
.строка{display:flex;align-items:baseline;justify-content:space-between;gap:10px;
  padding:7px 0;border-bottom:1px solid var(--рамка)}
.строка:last-child{border-bottom:0}
.метка{color:var(--тихо);font-size:.9rem}
.полоса{height:8px;border-radius:99px;background:var(--карта2);overflow:hidden;
  margin-top:10px}
.полоса > i{display:block;height:100%;border-radius:99px}
.пилюля{display:inline-block;padding:5px 12px;border-radius:99px;font-size:.8rem;
  background:var(--карта2);color:var(--тихо);border:1px solid var(--рамка)}
.зелёная{background:rgba(34,197,94,.15);color:#7ee2a8;border-color:rgba(34,197,94,.35)}
.красная{background:rgba(239,68,68,.15);color:#ffa4a4;border-color:rgba(239,68,68,.35)}
.жёлтая{background:rgba(255,90,31,.15);color:#ffb38f;border-color:rgba(255,90,31,.4)}
.ручка{background:var(--карта);border:1px solid var(--рамка);border-radius:20px;
  padding:15px 18px}
.ручка .имя{font-weight:650;font-size:1.02rem}
.ручка.неизвестно{opacity:.55;border-style:dashed}
.ручка .пояснение{color:var(--тихо);font-size:.88rem;margin:6px 0 12px}
.кнопки{display:flex;flex-wrap:wrap;gap:8px;align-items:center}
button{font:inherit;font-size:.9rem;padding:8px 16px;border-radius:99px;
  border:1px solid var(--рамка);background:var(--карта2);color:var(--текст);
  cursor:pointer}
button.выбрано{background:linear-gradient(135deg,var(--оранж),var(--фиолет));
  border-color:transparent;color:#fff;font-weight:600}
button:disabled{opacity:.55;cursor:default}
form{display:inline}
input[type=number]{font:inherit;width:6.5rem;padding:8px 12px;border-radius:12px;
  border:1px solid var(--рамка);background:var(--карта2);color:var(--текст)}
.подсказка{color:var(--тихо);font-size:.78rem;margin-top:9px}
.вход{max-width:26rem;margin:12vh auto;text-align:center}
.вход button{padding:12px 26px;font-size:1rem}
"""


def _страница(заголовок: str, тело: str) -> str:
    return (f'<!doctype html><meta charset="utf-8">'
            f'<meta name="viewport" content="width=device-width,initial-scale=1">'
            f'<title>{html.escape(заголовок)}</title><style>{СТИЛЬ}</style>{тело}')


def _цвет_доли(доля: float) -> str:
    """Чем ближе к пределу, тем тревожнее цвет. Порог — не вкус, а смысл:
    выше 85 % диска уборка уже не справляется (улика 03.08.2026)."""
    if доля >= 85:
        return "var(--красн)"
    if доля >= 70:
        return "var(--оранж)"
    return "var(--зелён)"
