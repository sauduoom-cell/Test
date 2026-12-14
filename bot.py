"""
سكانر Exness متعدد الأصول — 4 وكلاء + مدير مخاطر + تنفيذ تلقائي (auto_trade في bot_config.json).
الوكلاء: Squeeze / Trendline / Momentum / Range  (انظر agents.py)
المدير: فلتر الجلسات، دمج الإشارات المتوافقة، رفض المتضاربة، تحذير الارتباط، حد يومي، حجم المخاطرة.
"""
import base64, hashlib, json, math, os, re, sys, time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import requests
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import load_pem_private_key
from agents import AGENTS
import results

HERE = os.path.dirname(os.path.abspath(__file__))
TF_SEC = {"M5": 300, "M15": 900, "H1": 3600}
NEED = {"M5": 300, "M15": 200, "H1": 80}   # M5 = 25 ساعة عشان VWAP اليومي يكتمل
b64u = lambda b: base64.urlsafe_b64encode(b).rstrip(b"=").decode()


def tg(msg):
    tok = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    chat = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
    if not (tok and chat):
        print("telegram: secrets missing"); return
    try:
        r = requests.post(f"https://api.telegram.org/bot{tok}/sendMessage",
                          data={"chat_id": chat, "text": msg[:4000]}, timeout=15)
        print("telegram:", "sent" if r.ok else f"FAILED HTTP {r.status_code}")
    except Exception as e:
        print("telegram error:", type(e).__name__)


# ---------------- Exness (قراءة فقط) ----------------
def load_key(s):
    s = s.strip().strip('"').strip("'")
    if "BEGIN" in s:
        return load_pem_private_key(s.encode(), password=None)
    h = re.sub(r"\s", "", s)
    if re.fullmatch(r"[0-9a-fA-F]+", h) and len(h) in (64, 128):
        return Ed25519PrivateKey.from_private_bytes(bytes.fromhex(h)[:32])
    raw = base64.urlsafe_b64decode(h + "=" * (-len(h) % 4))
    if len(raw) in (32, 64):
        return Ed25519PrivateKey.from_private_bytes(raw[:32])
    raise ValueError("bad key")


def parse_time(v):
    if isinstance(v, (int, float)):
        return v / 1000 if v > 1e11 else float(v)
    s = str(v).strip()
    if re.fullmatch(r"\d+(\.\d+)?", s):
        return parse_time(float(s))
    return datetime.fromisoformat(s.replace("Z", "+00:00")).astimezone(timezone.utc).timestamp()


class Exness:
    def __init__(self):
        self.api_key = os.environ["EXNESS_API_KEY"].strip()
        self.key = load_key(os.environ["EXNESS_PRIVATE_KEY"])
        self.account = os.environ["EXNESS_ACCOUNT_ID"].strip().lstrip("#")
        self.gateways = [os.environ["EXNESS_GATEWAY_URL"].strip().rstrip("/"),
                         "https://api.exness-api.com"]
        self.ap = None

    def _req(self, method, base, path, body=None, idem=""):
        data = json.dumps(body, separators=(",", ":")).encode() if body is not None else b""
        for attempt in range(3):
            ts = int(time.time() * 1000)
            payload = {"api_key": self.api_key, "idempotency_key": idem, "timestamp": ts,
                       "sign_version": 1, "method": method, "path": path,
                       "body_hash": b64u(hashlib.sha256(data).digest())}
            raw = json.dumps(payload, separators=(",", ":")).encode()
            headers = {"EXN-API-KEY": self.api_key, "EXN-IDEMPOTENCY-KEY": idem,
                       "EXN-TIMESTAMP": str(ts), "EXN-SIGN-VERSION": "1",
                       "EXN-DATA": b64u(raw), "EXN-SIGN": b64u(self.key.sign(raw))}
            if data:
                headers["Content-Type"] = "application/json"
            r = requests.request(method, base + path, headers=headers, data=data or None,
                                 timeout=15, allow_redirects=False)
            # نفس مفتاح الـ idempotency = إعادة محاولة آمنة بدون تكرار الصفقة
            if r.status_code not in (429, 500, 502, 503):
                return r
            time.sleep(1 + attempt)
        return r

    def _get(self, base, path):
        return self._req("GET", base, path)

    # ---------- التداول ----------
    def snapshot(self):
        """يرجع (equity أو None، مجموعة رموز الصفقات المفتوحة، عدد الصفقات، الرصيد Balance)."""
        try:
            r = self._get(self.ap, f"/v1/trading/accounts/{self.account}/snapshot")
            print(f"snapshot: HTTP {r.status_code}")
            if not r.ok:
                return None, set(), 0, None
            j = r.json()
        except Exception as e:
            print("snapshot error:", type(e).__name__); return None, set(), 0, None
        root = j.get("payload", j) if isinstance(j, dict) else {}
        st = root.get("account_state") or {}
        def num(k):
            try:
                return float(st[k]) if st.get(k) is not None else None
            except (TypeError, ValueError):
                return None
        bal, eqt = num("balance"), num("equity")
        print(f"balance={bal} equity={eqt} credit={st.get('credit')}")
        # الرصيد الفعلي (Balance) بدون بونص أو أرباح عائمة؛ وإذا الخسارة العائمة أكبر نأخذ الأقل
        cands = [x for x in (bal, eqt) if x]
        eq = min(cands) if cands else None
        pos = root.get("positions") or []
        syms = {str(p.get("instrument", "")) for p in pos if isinstance(p, dict)}
        return eq, syms, len(pos), bal

    def open_position(self, name, side, volume, sl, tp, idem):
        body = {"instrument": name, "side": side.lower(), "volume": volume,
                "stop_loss_price": sl, "take_profit_price": tp}
        r = self._req("POST", self.ap, f"/v1/trading/accounts/{self.account}/positions", body, idem)
        try:
            j = r.json()
        except Exception:
            j = {}
        if not r.ok:
            return False, f"HTTP {r.status_code} {j.get('code', '')} {j.get('error_message') or j.get('message') or r.text[:150]}"
        op = j.get("operation_id")
        if not op:
            return True, str(j.get("status", "accepted"))
        for _ in range(5):   # العملية غير متزامنة: ننتظر النتيجة النهائية
            time.sleep(1.5)
            try:
                s = self._get(self.ap, f"/v1/trading/accounts/{self.account}/operations/{op}").json()
            except Exception:
                continue
            stt = str(s.get("status", "")).lower()
            if stt in ("success", "succeeded", "completed", "done", "filled", "executed"):
                return True, stt
            if stt in ("failed", "rejected", "error", "cancelled", "canceled"):
                return False, f"{stt}: {s.get('error_code', '')} {s.get('error_message', '')}"
        return True, f"pending (operation {op})"

    def connect(self):
        for gw in self.gateways:
            try:
                r = self._get(gw, f"/v1/trading/access-point?account_id={self.account}")
            except requests.RequestException as e:
                print("gateway network error", type(e).__name__); continue
            print(f"access-point: HTTP {r.status_code}")
            if r.ok:
                self.ap = r.json().get("access_point", "").rstrip("/")
            break
        return bool(self.ap)

    def instrument_names(self):
        try:
            r = self._get(self.ap, f"/v1/configuration/accounts/{self.account}/instruments")
            print(f"instruments: HTTP {r.status_code}")
            return set(re.findall(r'"([A-Za-z0-9_.#]{3,20})"', r.text)) if r.ok else set()
        except Exception as e:
            print("instruments error:", type(e).__name__); return set()

    def candles(self, name, tf, now, pad_h=0):
        since = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(
            now - NEED[tf] * TF_SEC[tf] - pad_h * 3600))
        r = self._get(self.ap, f"/v1/market-data/accounts/{self.account}/candles"
                      f"?instrument={name}&timeframe={tf}&from={since}&count=1000")
        if not r.ok:
            print(f"candles {name} {tf}: HTTP {r.status_code}"); return []
        out = []
        for c in r.json().get("candles", []):
            try:
                out.append({"t": parse_time(c["time"]), "o": float(c["open"]), "h": float(c["high"]),
                            "l": float(c["low"]), "c": float(c["close"]), "v": float(c.get("volume") or 0)})
            except (KeyError, ValueError, TypeError):
                continue
        out.sort(key=lambda x: x["t"])
        return [x for x in out if x["t"] + TF_SEC[tf] <= now][-NEED[tf]:]


# ---------------- الكون والتصنيف ----------------
def resolve(cands, names):
    for cnd in cands:
        if cnd in names:
            return cnd
    for cnd in cands:  # لواحق الحساب مثل m / z / c / _
        hits = sorted((n for n in names if n.startswith(cnd) and len(n) <= len(cnd) + 2), key=len)
        if hits:
            return hits[0]
    return cands[0]


def build_universe(cfg, names):
    u, out = cfg["universe"], []  # (alias, broker_name, class)
    for s in u["forex"]:
        cls = "fx_asia" if any(x in s for x in ("JPY", "AUD", "NZD")) else "fx"
        out.append((s, resolve([s], names), cls))
    for cls_key, cls in (("gold", "gold"), ("index", "index"), ("crypto", "crypto")):
        for alias, cands in u[cls_key].items():
            out.append((alias, resolve(cands, names), cls))
    return out


def in_session(cls, cfg, now):
    s = cfg["sessions_utc"].get(cls)
    return True if not s else s[0] <= datetime.fromtimestamp(now, timezone.utc).hour < s[1]


# ---------------- مدير المخاطر ----------------
def exposures(alias, cls, side):
    sg = 1 if side == "BUY" else -1
    if cls in ("fx", "fx_asia"):
        return {alias[:3]: sg, alias[3:]: -sg}
    if cls == "gold":
        return {"XAU": sg, "USD": -sg}
    return {alias: sg}


def usd_per_unit(ccy, prices):
    if ccy == "USD":
        return 1.0
    if prices.get(ccy + "USD"):
        return prices[ccy + "USD"]
    if prices.get("USD" + ccy):
        return 1 / prices["USD" + ccy]
    # تحويل مثلثي: مثلاً JPY عن طريق GBPJPY ÷ GBPUSD
    for pair, px in prices.items():
        if len(pair) != 6 or not px:
            continue
        base, quote = pair[:3], pair[3:]
        if quote == ccy and base != "USD":
            b = usd_per_unit_direct(base, prices)
            if b:
                return b / px
        if base == ccy and quote != "USD":
            q = usd_per_unit_direct(quote, prices)
            if q:
                return q * px
    return None


def usd_per_unit_direct(ccy, prices):
    if ccy == "USD":
        return 1.0
    if prices.get(ccy + "USD"):
        return prices[ccy + "USD"]
    if prices.get("USD" + ccy):
        return 1 / prices["USD" + ccy]
    return None


def calc_lots(alias, cls, sig, cfg, prices, equity):
    """يرجع (اللوت، None) أو (None، سبب الرفض)."""
    risk_usd = equity * cfg["risk_pct"] / 100
    quote_usd = usd_per_unit(alias[3:], prices) if cls in ("fx", "fx_asia") else 1.0
    if not quote_usd:
        return None, f"تعذر تحويل {alias[3:]} للدولار"
    cs = cfg["contract_size"]["fx" if cls == "fx_asia" else cls]
    step = cfg["volume_step"]
    lots = math.floor(risk_usd / quote_usd / sig["dist"] / cs / step + 1e-9) * step
    if lots >= step:
        return min(lots, cfg.get("max_lots", 1.0)), None
    # الحساب صغير: نسمح بأقل لوت إذا مخاطرته ضمن الحد الأعلى المسموح
    min_risk = step * cs * sig["dist"] * quote_usd
    cap = cfg.get("min_lot_max_risk_pct", 1.0)
    if min_risk <= equity * cap / 100:
        return step, None
    return None, f"أقل لوت يخاطر بـ ${min_risk:.2f} ({min_risk / equity * 100:.2f}%) > {cap}%"


def size_text(alias, cls, sig, cfg, prices):
    risk_usd = cfg["account_equity"] * cfg["risk_pct"] / 100
    quote_usd = usd_per_unit(alias[3:], prices) if cls in ("fx", "fx_asia") else 1.0
    if not quote_usd:
        return f"المخاطرة ${risk_usd:.2f} — تعذر تحويل العملة، احسب الحجم يدوياً"
    units = risk_usd / quote_usd / sig["dist"]
    cs = cfg["contract_size"]["fx" if cls == "fx_asia" else cls]
    step = cfg["volume_step"]
    lots = math.floor(units / cs / step + 1e-9) * step
    if lots < step:   # الحساب صغير: أقل حجم يتجاوز المخاطرة المطلوبة
        min_risk = step * cs * sig["dist"] * quote_usd
        return (f"⚠️ أقل لوت ({step}) يخاطر بـ ${min_risk:.2f} "
                f"({min_risk / cfg['account_equity'] * 100:.2f}%) > {cfg['risk_pct']}% المطلوبة — تجاوز الصفقة أو ارفع الرصيد")
    return f"مخاطرة {cfg['risk_pct']}% (${risk_usd:.2f}) ≈ {lots:.2f} لوت ({units:,.2f} وحدة)"


def fmt(x, ref):
    return f"{x:.{2 if ref >= 50 else 5}f}"


def scan(data, universe, cfg, state, now, prices):
    """يرجع قائمة تذاكر نصية + مفاتيح الإشارات الجديدة. لا يلمس الشبكة."""
    age_max = cfg["max_bar_age_min"]
    raw = []  # (alias, cls, signal)
    for alias, name, cls in universe:
        if not in_session(cls, cfg, now):
            continue
        d = data.get(alias, {})
        for aname, fn in AGENTS.items():
            ac = cfg["agents"].get(aname, {})
            if not ac.get("enabled") or ("symbols" in ac and alias not in ac["symbols"]):
                continue
            tf = {"momentum": "M5", "vwap": "M5"}.get(aname, "M15")
            cs = d.get(tf)
            if not cs or (now - (cs[-1]["t"] + TF_SEC[tf])) / 60 > age_max[tf]:
                continue
            try:
                sig = fn(d, cfg["params"])
            except Exception as e:
                print(f"{alias} {aname}: error {type(e).__name__}"); continue
            if not sig:
                continue
            key = f"{alias}|{aname}|{sig['side']}|{int(sig['bar_t'])}"
            if key in state["sent"]:
                continue
            raw.append((alias, cls, sig, key))

    tickets, keys = [], []
    by_sym = {}
    for item in raw:
        by_sym.setdefault(item[0], []).append(item)
    recent = [r for r in state["recent"] if now - r["ts"] < cfg["corr_window_h"] * 3600]
    day_count = state["daily"]["count"]
    batch_exp = []
    for alias, items in by_sym.items():
        sides = {i[2]["side"] for i in items}
        if len(sides) > 1:
            print(f"{alias}: إشارات متضاربة، تخطي"); keys += [i[3] for i in items]; continue
        if day_count >= cfg["max_alerts_per_day"]:
            print("وصلنا الحد اليومي للتنبيهات"); break
        items.sort(key=lambda i: list(AGENTS).index(i[2]["agent"].lower()))
        cls, main = items[0][1], items[0][2]
        agents = [i[2]["agent"] for i in items]
        exp = exposures(alias, cls, main["side"])
        warns = []
        for ccy, sg in exp.items():
            same = sum(1 for r in recent + batch_exp if r["exp"].get(ccy) == sg and r["alias"] != alias)
            if same >= cfg["corr_cap"]:
                warns.append(f"{ccy} {'+' if sg > 0 else '−'}")
        grade = "A+ ⭐" if len(agents) >= 2 else "عادي"
        lines = [f"🔔 {alias} | {'شراء 🟢' if main['side'] == 'BUY' else 'بيع 🔴'} | {main['tf']} | {grade}",
                 f"الوكلاء: {' + '.join(agents)}",
                 f"الدخول: {fmt(main['entry'], main['entry'])}",
                 f"الوقف: {fmt(main['sl'], main['entry'])}",
                 f"الهدف: {fmt(main['tp'], main['entry'])}  (R:R {main['rr']:.1f})",
                 size_text(alias, cls, main, cfg, prices),
                 f"ملاحظة: " + " | ".join(f"{i[2]['agent']}: {i[2]['note']}" for i in items)]
        if warns:
            lines.append("⚠️ ارتباط: تعرض مكرر على " + ", ".join(warns) + " — لا تضاعف المخاطرة")
        tickets.append({"text": "\n".join(lines), "alias": alias, "cls": cls, "sig": main,
                        "key": items[0][3], "agents": agents})
        keys += [i[3] for i in items]
        batch_exp.append({"alias": alias, "exp": exp})
        recent_entry = {"alias": alias, "exp": exp, "ts": now}
        state["recent"].append(recent_entry)
        day_count += 1
    state["daily"]["count"] = day_count
    return tickets, keys


# ---------------- التنفيذ ----------------
def execute(ex, t, name, cfg, prices, data, open_syms, n_open):
    alias, cls, sig = t["alias"], t["cls"], t["sig"]
    if cfg.get("_halt"):
        return f"⏸ ما نُفذت: {cfg['_halt']}"
    if n_open >= cfg.get("max_open_positions", 3):
        return f"⏸ ما نُفذت: وصلنا حد الصفقات المفتوحة ({n_open})"
    if name in open_syms:
        return f"⏸ ما نُفذت: فيه صفقة مفتوحة على {name}"
    # السعر الحالي = إغلاق آخر شمعة M5 (أو M15) — نرفض لو السعر ابتعد كثير عن الدخول
    d = data.get(alias, {})
    cur = (d.get("M5") or d.get("M15"))[-1]["c"]
    slip_r = (cur - sig["entry"]) / sig["dist"] * (1 if sig["side"] == "BUY" else -1)
    if slip_r > cfg.get("max_slippage_r", 0.3):
        return f"⏸ ما نُفذت: السعر تحرك {slip_r:.2f}R بعيد عن الدخول"
    if (sig["side"] == "BUY" and not (sig["sl"] < cur < sig["tp"])) or \
       (sig["side"] == "SELL" and not (sig["tp"] < cur < sig["sl"])):
        return "⏸ ما نُفذت: السعر تجاوز الوقف أو الهدف"
    lots, why = calc_lots(alias, cls, sig, cfg, prices, cfg["account_equity"])
    if not lots:
        return f"⏸ ما نُفذت: {why}"
    idem = "devil-" + hashlib.sha256(t["key"].encode()).hexdigest()[:40]
    ok, info = ex.open_position(name, sig["side"], f"{lots:.2f}",
                                fmt(sig["sl"], sig["entry"]), fmt(sig["tp"], sig["entry"]), idem)
    print(f"order {name} {sig['side']} {lots:.2f}: {ok} {info}")
    return (f"✅ نُفذت على Exness: {name} {lots:.2f} لوت ({info}) — رصيد الحساب ${cfg['account_equity']:.2f}" if ok
            else f"❌ فشل التنفيذ: {info}")


# ---------------- الحالة ----------------
def load_state(now):
    p = os.path.join(HERE, "state.json")
    try:
        st = json.load(open(p))
    except Exception:
        st = {}
    st.setdefault("sent", {}); st.setdefault("recent", []); st.setdefault("hb", "")
    st.setdefault("open", {})
    today = datetime.fromtimestamp(now, timezone.utc).strftime("%Y-%m-%d")
    if st.get("daily", {}).get("date") != today:
        st["daily"] = {"date": today, "count": 0}
    st["sent"] = {k: v for k, v in st["sent"].items() if now - v < 48 * 3600}
    st["recent"] = [r for r in st["recent"] if now - r["ts"] < 12 * 3600]
    return st


def save_state(st):
    json.dump(st, open(os.path.join(HERE, "state.json"), "w"), indent=1)


def main():
    cfg = json.load(open(os.path.join(HERE, "bot_config.json")))
    now = time.time(); state = load_state(now)
    try:
        ex = Exness()
        if not ex.connect():
            tg("❌ السكانر: فشل اكتشاف Access Point."); sys.exit(1)
    except Exception as e:
        print("init error:", type(e).__name__); tg(f"❌ السكانر: خطأ تهيئة ({type(e).__name__})."); sys.exit(1)

    names = ex.instrument_names()
    universe = build_universe(cfg, names)
    missing = [a for a, n, _ in universe if names and n not in names]
    if missing:
        print("غير موجودة عند الوسيط:", ",".join(missing))
    dt = datetime.fromtimestamp(now, timezone.utc)
    pad = 60 if dt.weekday() in (0, 1) else 0   # تغطية العطلة الأسبوعية

    tasks = []
    for alias, name, cls in universe:
        if names and name not in names:
            continue
        m5_syms = set(cfg["agents"]["momentum"].get("symbols", [alias])) | set(cfg["agents"].get("vwap", {}).get("symbols", []))
        need = ["M15", "H1"] + (["M5"] if alias in m5_syms else [])
        for tf in need:
            tasks.append((alias, name, cls, tf))

    def fetch(t):
        alias, name, cls, tf = t
        pad_h = pad if cls != "crypto" else 0
        try:
            return t, ex.candles(name, tf, now, pad_h)
        except Exception as e:
            print(f"{alias} {tf}: error {type(e).__name__}"); return t, []

    data, prices, ok = {}, {}, 0
    with ThreadPoolExecutor(2) as pool:
        for (alias, name, cls, tf), cs in pool.map(fetch, tasks):
            if cs:
                data.setdefault(alias, {})[tf] = cs; ok += 1
                if tf == "M15":
                    prices[alias] = cs[-1]["c"]
    print(f"fetched {ok}/{len(tasks)} series, {len(prices)} symbols")
    nofx = [a for a in cfg["universe"]["forex"] if a not in prices]
    if nofx:
        print("no M15 price for:", ",".join(nofx))
    for alias in list(data)[:3]:
        cs = data[alias].get("M15")
        if cs:
            print(f"{alias}: {len(cs)} M15 bars, last opened "
                  f"{datetime.fromtimestamp(cs[-1]['t'], timezone.utc):%Y-%m-%d %H:%M}Z "
                  f"({(now - cs[-1]['t'] - 900) / 60:.0f} min since close)")

    auto = cfg.get("auto_trade", False)
    equity, open_syms, n_open, bal = (None, set(), 0, None)
    if auto:
        equity, open_syms, n_open, bal = ex.snapshot()
        if cfg.get("equity_override"):
            cfg["account_equity"] = float(cfg["equity_override"])   # رصيد ثابت تحدده أنت
        elif equity is not None:
            cfg["account_equity"] = equity   # الرصيد الحقيقي من Exness
        print(f"equity={equity} open={n_open} {sorted(open_syms)}")
        # حد الخسارة اليومي: يوقف الصفقات الجديدة فقط (الصفقات المفتوحة تكمل لوقفها أو هدفها)
        limit = cfg.get("daily_loss_limit_pct", 3.0)
        dl = state["daily"]
        if limit and bal is not None and equity is not None:
            if dl.get("start_bal") is None:
                dl["start_bal"] = bal          # رصيد بداية اليوم (UTC)
            loss_pct = (dl["start_bal"] - equity) / dl["start_bal"] * 100 if dl["start_bal"] else 0
            print(f"daily loss: {loss_pct:.2f}% (limit {limit}%)")
            if loss_pct >= limit:
                cfg["_halt"] = f"حد الخسارة اليومي {limit}% (خسارة اليوم {loss_pct:.2f}%)"
                if not dl.get("halt_sent"):
                    tg(f"🛑 وصلنا حد الخسارة اليومي {limit}% (خسارة اليوم {loss_pct:.2f}%). "
                       f"البوت يوقف الصفقات الجديدة لباقي اليوم ويرجع بعد منتصف الليل UTC. "
                       f"الصفقات المفتوحة تكمل لوقفها أو هدفها.")
                    dl["halt_sent"] = True
        try:   # بطاقات نتيجة الصفقات المقفولة؛ أي خطأ فيها ما يوقف السكانر
            results.check_closed(state, open_syms, bal, data, now)
        except Exception as e:
            print("results error:", type(e).__name__, e)

    tickets, keys = scan(data, universe, cfg, state, now, prices)
    for k in keys:
        state["sent"][k] = now
    name_of = {a: n for a, n, _ in universe}
    for t in tickets:
        msg = t["text"]
        if auto:
            msg += "\n" + execute(ex, t, name_of[t["alias"]], cfg, prices, data, open_syms, n_open)
            if "✅" in msg.splitlines()[-1]:
                nm = name_of[t["alias"]]
                open_syms.add(nm); n_open += 1
                m = re.search(r" ([0-9.]+) لوت", msg.splitlines()[-1])
                state.setdefault("open", {})[nm] = {
                    "alias": t["alias"], "side": t["sig"]["side"],
                    "agents": t.get("agents") or [t["sig"]["agent"]],
                    "lots": m.group(1) if m else "0.01",
                    "entry": t["sig"]["entry"], "sl": t["sig"]["sl"], "tp": t["sig"]["tp"],
                    "t": now, "seen": True}
        tg(msg)
    print(f"alerts sent: {len(tickets)}")
    today = dt.strftime("%Y-%m-%d")
    if auto and state.get("eq_shown") != today:
        tg(f"ℹ️ رصيد الحساب من Exness (تلقائي): ${cfg['account_equity']:.2f}"
           f" | صفقات مفتوحة: {n_open}")
        state["eq_shown"] = today

    if dt.hour == cfg["heartbeat_hour_utc"] and state["hb"] != today:
        tg(f"💚 السكانر شغال ({len(prices)} رمز، {'تنفيذ تلقائي' if auto else 'تنبيه فقط'}).")
        state["hb"] = today
    # رسالة حالة مرة كل ساعة (مو كل 5 دقايق) عشان تتأكد إن السكان شغال
    hour_key = dt.strftime("%Y-%m-%d %H")
    if ok > 0 and state.get("status_h") != hour_key:
        msg_h = f"✅ السكانر شغال: {len(prices)} رمز | صفقات مفتوحة: {n_open} | إشارات هالتشغيل: {len(tickets)}"
        st_txt = results.stats_text(state)
        if st_txt:
            msg_h += "\n" + st_txt
        tg(msg_h)
        state["status_h"] = hour_key
    no_candles = ok == 0
    if no_candles and now - state.get("warn_t", 0) > 3600:   # تحذير مرة بالساعة بدل كل 5 دقايق
        tg("⚠️ السكانر: ما وصلت أي شموع. شوف سجل Actions.")
        state["warn_t"] = now
    save_state(state)
    if no_candles:
        sys.exit(1)


if __name__ == "__main__":
    main()
