"""DEVIL BOT - بطاقة نتيجة الصفقة (ميم/أنمي) تنرسل على تليجرام لما الصفقة تنقفل.

الفكرة: البوت يسجل كل صفقة ينفذها في state.json. كل دورة يقارنها بالصفقات المفتوحة
في Exness. إذا اختفت صفقة = انقفلت. الربح/الخسارة = فرق الرصيد (Balance) بين الدورتين.
الصور: assets/win/ و assets/loss/ (jpg/png/webp). لو المجلد فاضي يرسم خلفية سادة.
"""
import glob
import io
import os
import random

import requests
from PIL import Image, ImageDraw, ImageEnhance, ImageFont, ImageOps

HERE = os.path.dirname(os.path.abspath(__file__))


def _font(size):
    for p in ("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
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


def make_card(p, win, pnl, exit_px):
    S = 1080
    path = _pick("win" if win else "loss")
    if path:
        im = ImageOps.fit(Image.open(path).convert("RGB"), (S, S))
        im = ImageEnhance.Brightness(im).enhance(0.8)
    else:
        im = Image.new("RGB", (S, S), (14, 14, 20))
    d = ImageDraw.Draw(im, "RGBA")
    d.rectangle((0, 640, S, S), fill=(0, 0, 0, 175))      # شريط شبه شفاف تحت
    col = (40, 215, 130) if win else (245, 75, 75)
    d.text((S // 2, 720), "WIN" if win else "LOSS", font=_font(120), fill=col, anchor="mm")
    amt = f"{pnl:+,.2f} USD" if pnl is not None else "—"
    d.text((S // 2, 835), amt, font=_font(70), fill=col, anchor="mm")
    side = "BUY" if p["side"] == "BUY" else "SELL"
    d.text((S // 2, 925), f'{p["alias"]}  {side}  {p["lots"]} lot', font=_font(44),
           fill=(240, 240, 245), anchor="mm")
    d.text((S // 2, 990), f'{_fmt(p["entry"])}  →  {_fmt(exit_px)}', font=_font(40),
           fill=(190, 190, 200), anchor="mm")
    d.text((40, 40), "DEVIL BOT", font=_font(36), fill=(255, 255, 255, 230))
    b = io.BytesIO()
    im.save(b, "JPEG", quality=90)
    b.seek(0)
    return b


def send_card(p, win, pnl, exit_px):
    tok = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    chat = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
    if not (tok and chat):
        return False
    amt = f"{pnl:+,.2f}$" if pnl is not None else ""
    cap = f'{"✅ ربح" if win else "❌ خسارة"} {amt} | {p["alias"]} {"شراء" if p["side"] == "BUY" else "بيع"} {p["lots"]} لوت'
    try:
        r = requests.post(f"https://api.telegram.org/bot{tok}/sendPhoto",
                          data={"chat_id": chat, "caption": cap},
                          files={"photo": ("result.jpg", make_card(p, win, pnl, exit_px), "image/jpeg")},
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
        pnl = None
        if len(closed) == 1 and bal is not None and last is not None:
            pnl = bal - last          # صفقة وحدة انقفلت: الفرق = صافي النتيجة
        win = pnl >= 0 if pnl is not None else abs(exit_px - p["tp"]) < abs(exit_px - p["sl"])
        send_card(p, win, pnl, exit_px)
    if bal is not None:
        state["last_bal"] = bal
