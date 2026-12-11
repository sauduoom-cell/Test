"""مؤشرات بدون مكتبات خارجية (قوائم بايثون)."""
import math


def sma(x, n):
    return [None if i < n - 1 else sum(x[i - n + 1:i + 1]) / n for i in range(len(x))]


def stdev(x, n):  # population stdev (مثل TradingView)
    out = []
    for i in range(len(x)):
        if i < n - 1:
            out.append(None); continue
        w = x[i - n + 1:i + 1]; m = sum(w) / n
        out.append(math.sqrt(sum((v - m) ** 2 for v in w) / n))
    return out


def ema(x, n):
    out = [None] * len(x)
    if len(x) < n:
        return out
    k = 2 / (n + 1); e = sum(x[:n]) / n; out[n - 1] = e
    for i in range(n, len(x)):
        e = x[i] * k + e * (1 - k); out[i] = e
    return out


def rma(x, n, start=0):
    """Wilder smoothing؛ start = أول فهرس فيه قيمة صالحة."""
    out = [None] * len(x)
    if len(x) < start + n:
        return out
    r = sum(x[start:start + n]) / n; out[start + n - 1] = r
    for i in range(start + n, len(x)):
        r = (r * (n - 1) + x[i]) / n; out[i] = r
    return out


def true_range(h, l, c):
    return [h[0] - l[0]] + [max(h[i] - l[i], abs(h[i] - c[i - 1]), abs(l[i] - c[i - 1]))
                            for i in range(1, len(c))]


def atr(h, l, c, n):
    return rma(true_range(h, l, c), n)


def rsi(c, n):
    g = [0] + [max(c[i] - c[i - 1], 0) for i in range(1, len(c))]
    d = [0] + [max(c[i - 1] - c[i], 0) for i in range(1, len(c))]
    ag, ad = rma(g, n, 1), rma(d, n, 1)
    return [None if a is None else (100 if ad[i] == 0 else 100 - 100 / (1 + a / ad[i]))
            for i, a in enumerate(ag)]


def adx(h, l, c, n):
    up = [0] + [h[i] - h[i - 1] for i in range(1, len(c))]
    dn = [0] + [l[i - 1] - l[i] for i in range(1, len(c))]
    pdm = [u if (u > d and u > 0) else 0 for u, d in zip(up, dn)]
    mdm = [d if (d > u and d > 0) else 0 for u, d in zip(up, dn)]
    tr = true_range(h, l, c)
    str_, sp, sm = rma(tr, n, 1), rma(pdm, n, 1), rma(mdm, n, 1)
    dx = [None] * len(c)
    for i in range(len(c)):
        if str_[i] and sp[i] is not None:
            pdi, mdi = 100 * sp[i] / str_[i], 100 * sm[i] / str_[i]
            dx[i] = 0 if pdi + mdi == 0 else 100 * abs(pdi - mdi) / (pdi + mdi)
    first = next((i for i, v in enumerate(dx) if v is not None), None)
    if first is None:
        return [None] * len(c)
    clean = [v if v is not None else 0 for v in dx]
    return rma(clean, n, first)


def pivots(vals, k, kind):
    """فهارس القمم (kind='high') أو القيعان ('low') المؤكدة بـ k شموع على كل جانب."""
    out = []
    for i in range(k, len(vals) - k):
        w = vals[i - k:i + k + 1]
        if kind == "high" and vals[i] == max(w) and w.count(vals[i]) == 1:
            out.append(i)
        if kind == "low" and vals[i] == min(w) and w.count(vals[i]) == 1:
            out.append(i)
    return out
