"""DEVIL BOT - بطاقة نتيجة الصفقة (عريضة 16:9 بإطار نيون) تنرسل على تليجرام لما الصفقة تنقفل.

الفكرة: البوت يسجل كل صفقة ينفذها في state.json. كل دورة يقارنها بالصفقات المفتوحة
في Exness. إذا اختفت صفقة = انقفلت. الربح/الخسارة = فرق الرصيد (Balance) بين الدورتين.
الصور: assets/win/ و assets/loss/ (jpg/png/webp). الكتابة على اليسار والشخصية على اليمين.
لو المجلد فاضي يرسم خلفية سادة.
"""
import glob
import io
import os
import random

import requests
from PIL import Image, ImageDraw, ImageEnhance, ImageFilter, ImageFont, ImageOps

HERE = os.path.dirname(os.path.abspath(__file__))
W, H = 1672, 941


def _font(size):
    for p in ("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
              "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
              "C:/Windows/Fonts/arialbd.ttf"):
        try:
            return ImageFont.truetype(p, size)
        except OSError:
            pass
    return ImageFont.load_default()


def _pick(kind):
    files = []
    for ext in ("jpg", "jpeg", "png", "webp"):
        files += glob.glob(os.path.join(HERE, "assets", kind, "*." + ext))
    return random.choice(files) if files else None


def _fmt(x):
    return f"{x:.{2 if x >= 50 else 5}f}"


def _background(path):
    """صورة عريضة: تملأ البطاقة. صورة طولية أو مربعة: خلفية مغبشة والشخصية على اليمين."""
    src = Image.open(path).convert("RGB")
    if src.width / src.height >= 1.5:
        return ImageOps.fit(src, (W, H))
    bg = ImageOps.fit(src, (W, H), centering=(0.5, 0.35)).filter(ImageFilter.GaussianBlur(28))
    bg = ImageEnhance.Brightness(bg).enhance(0.55)
    fh = H
    fw = int(src.width * fh / src.height)
    fg = src.resize((fw, fh), Image.LANCZOS)
    mask = Image.new("L", (fw, fh), 255)
    md = ImageDraw.Draw(mask)
    f = min(80, fw // 4)
    for i in range(f):
        a = int(255 * i / f)
        md.line([(i, 0), (i, fh)], fill=a)
        md.line([(fw - 1 - i, 0), (fw - 1 - i, fh)], fill=a)
    bg.paste(fg, (W - fw - 90, 0), mask)
    return bg


def _fit_font(d, text, size, max_w):
    """يصغّر الخط لين يدخل النص في العرض المسموح."""
    while size > 20:
        f = _font(size)
        if d.textlength(text, font=f) <= max_w:
            return f
        size -= 6
    return _font(20)


def _glow_text(im, xy, text, font, fill, anchor="lm", radius=14):
    """نص بتوهج نيون."""
    layer = Image.new("RGBA", im.size, (0, 0, 0, 0))
    ImageDraw.Draw(layer).text(xy, text, font=font, fill=fill + (200,), anchor=anchor)
    layer = layer.filter(ImageFilter.GaussianBlur(radius))
    im.alpha_composite(layer)
    ImageDraw.Draw(im).text(xy, text, font=font, fill=fill + (255,), anchor=anchor)


def make_card(p, win, pnl, exit_px, pct=None):
    col = (40, 230, 110) if win else (255, 70, 70)
    path = _pick("win" if win else "loss")
    if path:
        base = _background(path)
        base = ImageEnhance.Brightness(base).enhance(0.9)
    else:
        base = Image.new("RGB", (W, H), (10, 12, 16))
    im = base.convert("RGBA")

    # تعتيم تدريجي على اليسار عشان الكتابة تنقرأ
    ov = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    od = ImageDraw.Draw(ov)
    span = int(W * 0.68)
    for x in range(span):
        a = int(235 * (1 - x / span) ** 1.15)
        od.line([(x, 0), (x, H)], fill=(4, 8, 8, a))
    im.alpha_composite(ov)

    # إطار نيون + زوايا
    glow = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    gd = ImageDraw.Draw(glow)
    m = 16
    gd.rounded_rectangle((m, m, W - m, H - m), radius=26, outline=col + (255,), width=8)
    glow = glow.filter(ImageFilter.GaussianBlur(10))
    im.alpha_composite(glow)
    d = ImageDraw.Draw(im)
    d.rounded_rectangle((m, m, W - m, H - m), radius=26, outline=col + (255,), width=4)
    L = 110
    for (cx, cy, sx, sy) in ((m, m, 1, 1), (W - m, m, -1, 1), (m, H - m, 1, -1), (W - m, H - m, -1, -1)):
        d.line([(cx, cy + sy * 36), (cx + sx * 36, cy)], fill=col + (255,), width=6)
        d.line([(cx + sx * 36, cy), (cx + sx * L, cy)], fill=col + (255,), width=6)
        d.line([(cx, cy + sy * 36), (cx, cy + sy * L)], fill=col + (255,), width=6)

    X, MAXW = 80, int(W * 0.52)
    # شارة DEVIL BOT فوق
    d.rounded_rectangle((X, 56, X + 400, 130), radius=37, fill=(0, 0, 0, 170), outline=(200, 210, 220, 200), width=2)
    d.text((X + 200, 93), "DEVIL BOT", font=_font(40), fill=(255, 255, 255, 255), anchor="mm")

    # WIN / LOSS
    _glow_text(im, (X, 225), "WIN" if win else "LOSS", _font(96), col)
    d = ImageDraw.Draw(im)

    # المبلغ
    if pnl is not None:
        amt = f"{'+' if pnl >= 0 else '-'}${abs(pnl):,.2f}"
    else:
        amt = "—"
    f_amt = _fit_font(d, amt, 190, MAXW)
    _glow_text(im, (X, 375), amt, f_amt, col, radius=18)
    d = ImageDraw.Draw(im)

    # النسبة
    if pct is not None:
        arrow = "▲" if pct >= 0 else "▼"
        d.text((X, 505), f"{pct:+.2f}% {arrow}", font=_font(78), fill=col + (255,), anchor="lm")

    d.line([(X, 575), (X + MAXW, 575)], fill=(120, 140, 150, 200), width=2)

    # تفاصيل الصفقة
    side = "BUY" if p["side"] == "BUY" else "SELL"
    d.text((X, 645), f'{p["alias"]}  {side}', font=_fit_font(d, f'{p["alias"]}  {side}', 62, MAXW),
           fill=(245, 245, 250, 255), anchor="lm")
    d.text((X, 718), f'{p["lots"]} lot', font=_font(50), fill=(215, 215, 225, 255), anchor="lm")
    px = f'{_fmt(p["entry"])}  →  {_fmt(exit_px)}'
    d.text((X, 790), px, font=_fit_font(d, px, 48, MAXW), fill=(180, 190, 200, 255), anchor="lm")

    # توقيع
    d.text((X, 880), "DEVIL BOT", font=_font(54), fill=(255, 205, 0, 255), anchor="lm")

    out = im.convert("RGB")
    b = io.BytesIO()
    out.save(b, "JPEG", quality=92)
    b.seek(0)
    return b


def send_card(p, win, pnl, exit_px, pct=None):
    tok = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    chat = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
    if not (tok and chat):
        return False
    amt = f"{pnl:+,.2f}$" if pnl is not None else ""
    cap = f'{"✅ ربح" if win else "❌ خسارة"} {amt} | {p["alias"]} {"شراء" if p["side"] == "BUY" else "بيع"} {p["lots"]} لوت'
    try:
        r = requests.post(f"https://api.telegram.org/bot{tok}/sendPhoto",
                          data={"chat_id": chat, "caption": cap},
                          files={"photo": ("result.jpg", make_card(p, win, pnl, exit_px, pct), "image/jpeg")},
                          timeout=30)
        print("result card:", "sent" if r.ok else f"FAILED HTTP {r.status_code}")
        return r.ok
    except Exception as e:
        print("result card error:", type(e).__name__)
        return False


def _exit_from_candles(p, d):
    """يخمن هل ضرب الهدف أو الوقف: نمشي على الشموع بعد الفتح. لو الاثنين بنفس الشمعة نعتبرها وقف."""
    cs = (d.get("M5") or d.get("M15") or [])
    for c in cs:
        if c["t"] < p["t"] - 900:
            continue
        if p["side"] == "SELL":
            sl_hit, tp_hit = c["h"] >= p["sl"], c["l"] <= p["tp"]
        else:
            sl_hit, tp_hit = c["l"] <= p["sl"], c["h"] >= p["tp"]
        if sl_hit:
            return p["sl"]
        if tp_hit:
            return p["tp"]
    return cs[-1]["c"] if cs else p["entry"]


def _record(state, p, win, pnl):
    """يسجل نتيجة الصفقة باسم الوكيل (أو الوكلاء إذا انضمت إشارات)."""
    ag = p.get("agents") or ([p["agent"]] if p.get("agent") else [])
    key = "+".join(ag) if ag else "غير معروف"
    s = state.setdefault("stats", {}).setdefault(key, {"n": 0, "w": 0, "pnl": 0.0})
    s["n"] += 1
    s["w"] += 1 if win else 0
    if pnl is not None:
        s["pnl"] = round(s["pnl"] + pnl, 2)


def stats_text(state):
    st = state.get("stats") or {}
    if not st:
        return ""
    lines = ["📊 أداء الوكلاء:"]
    for k, s in sorted(st.items(), key=lambda kv: -kv[1]["n"]):
        lines.append(f"{k}: {s['n']} صفقة | ربح {s['w']} ({s['w'] * 100 // s['n']}%) | {s['pnl']:+.2f}$")
    return "\n".join(lines)


def check_closed(state, open_syms, bal, data, now):
    """استدعها كل دورة بعد snapshot. ترسل بطاقة لكل صفقة انقفلت."""
    tracked = state.setdefault("open", {})
    for n, p in tracked.items():
        if n in open_syms:
            p["seen"] = True
    closed = [n for n, p in tracked.items() if n not in open_syms and p.get("seen") and now - p["t"] > 180]
    # أوامر ما انفتحت أبداً ومر عليها ساعة: نشيلها بدون إرسال
    for n in [n for n, p in tracked.items() if not p.get("seen") and now - p["t"] > 3600]:
        tracked.pop(n)
    last = state.get("last_bal")
    for n in closed:
        p = tracked.pop(n)
        exit_px = _exit_from_candles(p, data.get(p["alias"], {}))
        pnl, pct = None, None
        if len(closed) == 1 and bal is not None and last is not None:
            pnl = bal - last          # صفقة وحدة انقفلت: الفرق = صافي النتيجة
            if last:
                pct = pnl / last * 100
        win = pnl >= 0 if pnl is not None else abs(exit_px - p["tp"]) < abs(exit_px - p["sl"])
        _record(state, p, win, pnl)
        send_card(p, win, pnl, exit_px, pct)
    if bal is not None:
        state["last_bal"] = bal
