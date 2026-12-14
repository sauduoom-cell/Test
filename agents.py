"""
خمسة وكلاء (Agents) — كل وكيل يفحص آخر شمعة مغلقة ويرجع إشارة أو None.
d = {"M5": [...], "M15": [...], "H1": [...]} شموع مغلقة فقط، كل شمعة dict: t,o,h,l,c,v
"""
from indicators import sma, stdev, ema, atr, rsi, adx, pivots


def _arr(cs):
    return ([c["o"] for c in cs], [c["h"] for c in cs], [c["l"] for c in cs], [c["c"] for c in cs])


def _sig(agent, tf, side, entry, sl, tp, bar_t, note):
    risk = abs(entry - sl)
    if risk <= 0 or (side == "BUY" and not (sl < entry < tp)) or (side == "SELL" and not (tp < entry < sl)):
        return None
    return {"agent": agent, "tf": tf, "side": side, "entry": entry, "sl": sl, "tp": tp,
            "dist": risk, "rr": abs(tp - entry) / risk, "bar_t": bar_t, "note": note}


def _h1_trend(h1, n):
    if len(h1) < n + 5:
        return None
    c = [x["c"] for x in h1]; e = ema(c, n)[-1]
    return "up" if c[-1] > e else "down" if c[-1] < e else None


# ---------------- Agent 1: Squeeze Breakout (M15 + فلتر H1) ----------------
def agent_squeeze(d, p):
    tf = "M15"; cs = d.get(tf, [])
    if len(cs) < 70:
        return None
    o, h, l, c = _arr(cs); i = len(c) - 1
    mid, sd = sma(c, p["bb_period"]), stdev(c, p["bb_period"])
    a, km = atr(h, l, c, p["atr_period"]), ema(c, p["kc_period"])
    e50, r = ema(c, p["ema_trend"]), rsi(c, p["rsi_period"])

    def sq(j):
        if None in (mid[j], sd[j], km[j], a[j]):
            return False
        up, lo = mid[j] + p["bb_dev"] * sd[j], mid[j] - p["bb_dev"] * sd[j]
        return up < km[j] + p["kc_mult"] * a[j] and lo > km[j] - p["kc_mult"] * a[j]

    if not any(sq(j) for j in range(i - p["squeeze_lookback"], i)):
        return None
    if None in (mid[i], e50[i], r[i], a[i]):
        return None
    up, lo = mid[i] + p["bb_dev"] * sd[i], mid[i] - p["bb_dev"] * sd[i]
    trend = _h1_trend(d.get("H1", []), p["ema_trend"])
    dist = p["sl_atr"] * a[i]
    if c[i] > up and c[i] > e50[i] and r[i] > p["rsi_buy"] and trend == "up":
        return _sig("Squeeze", tf, "BUY", c[i], c[i] - dist, c[i] + p["tp_r"] * dist, cs[i]["t"],
                    f"RSI {r[i]:.0f}")
    if c[i] < lo and c[i] < e50[i] and r[i] < p["rsi_sell"] and trend == "down":
        return _sig("Squeeze", tf, "SELL", c[i], c[i] + dist, c[i] - p["tp_r"] * dist, cs[i]["t"],
                    f"RSI {r[i]:.0f}")
    return None


# ---------------- Agent 2: Trendline Breakout & Retest (M15 + فلتر H1) ----------------
def agent_trendline(d, p):
    tf = "M15"; cs = d.get(tf, [])
    if len(cs) < 100:
        return None
    o, h, l, c = _arr(cs); n = len(c); i = n - 1
    a, e20, r = atr(h, l, c, p["atr_period"]), ema(c, 20), rsi(c, p["rsi_period"])
    if None in (a[i], e20[i], r[i]):
        return None
    k, tol = p["pivot_k"], p["tl_touch_tol_atr"] * a[i]
    trend = _h1_trend(d.get("H1", []), p["ema_trend"])
    lb = max(0, n - p["tl_lookback"])

    def line_through(idx, vals):
        x1, x3 = idx[0], idx[-1]
        slope = (vals[x3] - vals[x1]) / (x3 - x1)
        return lambda x: vals[x1] + slope * (x - x1), slope

    for side in ("BUY", "SELL"):
        if (side == "BUY" and trend != "up") or (side == "SELL" and trend != "down"):
            continue
        src, kind = (h, "high") if side == "BUY" else (l, "low")
        pv = [x for x in pivots(src, k, kind) if x >= lb and x <= i - k]
        found = None
        for t in range(len(pv) - 3, max(len(pv) - 7, -1), -1):   # آخر 4 ثلاثيات محتملة
            idx = pv[t:t + 3]
            a1, a2, a3 = (src[x] for x in idx)
            falling = a1 > a2 > a3 if side == "BUY" else a1 < a2 < a3
            if not falling or idx[-1] - idx[0] < p["tl_min_span"]:
                continue
            f, _ = line_through(idx, src)
            if abs(f(idx[1]) - src[idx[1]]) > tol:       # لمسة ثالثة نظيفة
                continue
            brk = next((j for j in range(idx[-1] + 1, i)
                        if (c[j] > f(j) if side == "BUY" else c[j] < f(j))), None)
            if brk is not None and 1 <= i - brk <= p["tl_retest_max_bars"]:
                found = (idx, f, brk); break
        if not found:
            continue
        idx, f, brk = found
        # لا يرجع إغلاق للجهة الأخرى من الخط بعد الاختراق
        if any((c[j] < f(j) - tol) if side == "BUY" else (c[j] > f(j) + tol)
               for j in range(brk, i + 1)):
            continue
        if side == "BUY":
            ok = l[i] <= f(i) + tol and c[i] > f(i) and c[i] > o[i] and c[i] > e20[i] and r[i] > 50
            if ok:
                sl = min(l[i], f(i)) - 0.3 * a[i]
                dist = min(max(c[i] - sl, p["tl_sl_min_atr"] * a[i]), p["tl_sl_max_atr"] * a[i])
                return _sig("Trendline", tf, "BUY", c[i], c[i] - dist, c[i] + p["tp_r"] * dist,
                            cs[i]["t"], f"retest bar+{i - brk}")
        else:
            ok = h[i] >= f(i) - tol and c[i] < f(i) and c[i] < o[i] and c[i] < e20[i] and r[i] < 50
            if ok:
                sl = max(h[i], f(i)) + 0.3 * a[i]
                dist = min(max(sl - c[i], p["tl_sl_min_atr"] * a[i]), p["tl_sl_max_atr"] * a[i])
                return _sig("Trendline", tf, "SELL", c[i], c[i] + dist, c[i] - p["tp_r"] * dist,
                            cs[i]["t"], f"retest bar+{i - brk}")
    return None


# ---------------- Agent 3: Momentum Scalp (M5 + اتجاه M15) ----------------
def agent_momentum(d, p):
    tf = "M5"; cs = d.get(tf, []); m15 = d.get("M15", [])
    if len(cs) < 80 or len(m15) < 40:
        return None
    o, h, l, c = _arr(cs); i = len(c) - 1
    e9, e21 = ema(c, 9), ema(c, 21)
    mid, sd = sma(c, 20), stdev(c, 20)
    a, ad = atr(h, l, c, p["atr_period"]), adx(h, l, c, 14)
    if None in (e9[i], e21[i], mid[i], sd[i], a[i], ad[i]) or ad[i] <= p["scalp_adx_min"]:
        return None
    mc = [x["c"] for x in m15]; m9, m21 = ema(mc, 9)[-1], ema(mc, 21)[-1]
    up, lo = mid[i] + 2 * sd[i], mid[i] - 2 * sd[i]
    if e9[i] > e21[i] and m9 > m21 and l[i] <= max(e9[i], mid[i]) and \
            c[i] > e9[i] and c[i] > mid[i] and c[i] > o[i] and c[i] < up:
        sl = e21[i] - p["scalp_sl_atr"] * a[i]
        return _sig("Momentum", tf, "BUY", c[i], sl, c[i] + p["scalp_tp_r"] * (c[i] - sl),
                    cs[i]["t"], f"ADX {ad[i]:.0f}")
    if e9[i] < e21[i] and m9 < m21 and h[i] >= min(e9[i], mid[i]) and \
            c[i] < e9[i] and c[i] < mid[i] and c[i] < o[i] and c[i] > lo:
        sl = e21[i] + p["scalp_sl_atr"] * a[i]
        return _sig("Momentum", tf, "SELL", c[i], sl, c[i] - p["scalp_tp_r"] * (sl - c[i]),
                    cs[i]["t"], f"ADX {ad[i]:.0f}")
    return None


# ---------------- Agent 4: Range / False-Breakout Reversal (M15) ----------------
def agent_range(d, p):
    tf = "M15"; cs = d.get(tf, [])
    if len(cs) < 70:
        return None
    o, h, l, c = _arr(cs); i = len(c) - 1; j = i - 1; lb = p["range_lookback"]
    mid, sd = sma(c, 20), stdev(c, 20)
    a, r, ad = atr(h, l, c, p["atr_period"]), rsi(c, p["rsi_period"]), adx(h, l, c, 14)
    if None in (mid[i], mid[j], sd[i], sd[j], a[i], r[j], ad[i]) or ad[i] >= p["range_adx_max"]:
        return None
    dev = p["range_bb_dev"]
    up_j, lo_j = mid[j] + dev * sd[j], mid[j] - dev * sd[j]
    up_i, lo_i = mid[i] + dev * sd[i], mid[i] - dev * sd[i]
    hi_lvl, lo_lvl = max(h[j - lb:j]), min(l[j - lb:j])
    def pick_tp(entry, sl, mid_, far):
        """الهدف: خط المنتصف إن كان R:R ≥ 1، وإلا الطرف المقابل للنطاق إن حقق ≥ 1."""
        risk = abs(entry - sl)
        for tp in (mid_, far):
            if abs(tp - entry) >= risk:
                return tp
        return None

    if h[j] > up_j and h[j] > hi_lvl and r[j] > p["range_rsi_hi"] and c[i] < up_i and c[i] < hi_lvl:
        sl = h[j] + 0.5 * a[i]
        tp = pick_tp(c[i], sl, mid[i], lo_lvl)
        if tp is not None:
            return _sig("Range", tf, "SELL", c[i], sl, tp, cs[i]["t"],
                        f"sweep RSI {r[j]:.0f}, ADX {ad[i]:.0f}")
    if l[j] < lo_j and l[j] < lo_lvl and r[j] < p["range_rsi_lo"] and c[i] > lo_i and c[i] > lo_lvl:
        sl = l[j] - 0.5 * a[i]
        tp = pick_tp(c[i], sl, mid[i], hi_lvl)
        if tp is not None:
            return _sig("Range", tf, "BUY", c[i], sl, tp, cs[i]["t"],
                        f"sweep RSI {r[j]:.0f}, ADX {ad[i]:.0f}")
    return None


# ---------------- Agent 5: VWAP Mean Reversion (M5) ----------------
def agent_vwap(d, p):
    """ارتداد إلى VWAP اليومي (UTC): السعر يبتعد عن VWAP بأكثر من vwap_entry_atr × ATR مع RSI متطرف،
    الوقف vwap_stop_atr × ATR، والهدف = VWAP وقت الإشارة. يدخل أول شمعة تحقق الشروط فقط."""
    tf = "M5"; cs = d.get(tf, [])
    if len(cs) < 40:
        return None
    o, h, l, c = _arr(cs); i = len(c) - 1
    day0 = cs[i]["t"] - cs[i]["t"] % 86400          # بداية يوم UTC
    day = [k for k, x in enumerate(cs) if x["t"] >= day0]
    skip = p.get("vwap_skip_bars", 3)               # نتجاهل أول شموع اليوم
    if len(day) <= skip:
        return None
    use_vol = sum(cs[k]["v"] for k in day) > 0      # لو الحجم صفر نوزن الشموع بالتساوي
    vw, cum_pv, cum_v = {}, 0.0, 0.0
    for k in day:
        w = cs[k]["v"] if use_vol else 1.0
        cum_pv += (h[k] + l[k] + c[k]) / 3.0 * w
        cum_v += w
        vw[k] = cum_pv / cum_v if cum_v > 0 else None
    a = atr(h, l, c, p["atr_period"])
    r = rsi(c, p.get("vwap_rsi_period", 7))
    em, sm = p.get("vwap_entry_atr", 1.2), p.get("vwap_stop_atr", 0.8)
    rsi_buy, rsi_sell = p.get("vwap_rsi_buy", 30), p.get("vwap_rsi_sell", 70)
    fresh = p.get("vwap_fresh_only", True)

    def cond(k, side):
        if k not in vw or vw[k] is None or a[k] is None or r[k] is None:
            return False
        if side == "BUY":
            return c[k] <= vw[k] - em * a[k] and r[k] < rsi_buy
        return c[k] >= vw[k] + em * a[k] and r[k] > rsi_sell

    for side in ("BUY", "SELL"):
        if not cond(i, side) or (fresh and cond(i - 1, side)):
            continue
        v = vw[i]
        if side == "BUY":
            sig = _sig("VWAP", tf, "BUY", c[i], c[i] - sm * a[i], v, cs[i]["t"],
                       f"{(v - c[i]) / a[i]:.1f}ATR تحت VWAP, RSI {r[i]:.0f}")
        else:
            sig = _sig("VWAP", tf, "SELL", c[i], c[i] + sm * a[i], v, cs[i]["t"],
                       f"{(c[i] - v) / a[i]:.1f}ATR فوق VWAP, RSI {r[i]:.0f}")
        if sig:
            return sig
    return None


AGENTS = {"squeeze": agent_squeeze, "trendline": agent_trendline,
          "momentum": agent_momentum, "range": agent_range, "vwap": agent_vwap}
