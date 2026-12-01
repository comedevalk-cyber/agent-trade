"""Bitcoin : données journalières (Kraken, gratuit), indicateurs et backtests de stratégies classiques.

Toutes les stratégies décident sur la clôture du jour J et prennent position au jour J+1
(pas d'information future). Frais appliqués à chaque changement d'exposition.

Usage :  .venv/bin/python -m rugtrack.btc
"""
import json
import math
import time
import urllib.request
from pathlib import Path

CACHE = Path(__file__).resolve().parent.parent / "data" / "btc_daily.json"
OHLC_URL = "https://api.kraken.com/0/public/OHLC?pair=XBTUSD&interval=1440"
FUNDING_URL = "https://futures.kraken.com/derivatives/api/v3/tickers/PF_XBTUSD"
FEE = 0.001  # 0,1 % par unité d'exposition échangée


def _get(url):
    req = urllib.request.Request(url, headers={"User-Agent": "agent-trade/0.1"})
    with urllib.request.urlopen(req, timeout=15) as r:
        return json.load(r)


def fetch_daily(max_age=3600):
    """[(ts, close)] journaliers, environ 720 jours (limite de l'API Kraken)."""
    if CACHE.exists() and time.time() - CACHE.stat().st_mtime < max_age:
        return json.loads(CACHE.read_text())
    data = _get(OHLC_URL)
    rows = next(v for k, v in data["result"].items() if k != "last")
    out = [(int(r[0]), float(r[4])) for r in rows]
    CACHE.parent.mkdir(parents=True, exist_ok=True)
    CACHE.write_text(json.dumps(out))
    return out


def fetch_funding():
    """Taux de funding du perpétuel Kraken, annualisé (funding horaire)."""
    try:
        t = _get(FUNDING_URL)["ticker"]
        rel = float(t["relativeFundingRate"])
        return {"mark": t["markPrice"], "hourly": rel, "annualized": rel * 24 * 365,
                "open_interest": t.get("openInterest")}
    except Exception as e:  # données indicatives : on ne bloque pas l'interface
        return {"error": str(e)}


# ---------- indicateurs ----------
def sma(xs, n):
    out, s = [None] * len(xs), 0.0
    for i, x in enumerate(xs):
        s += x
        if i >= n:
            s -= xs[i - n]
        if i >= n - 1:
            out[i] = s / n
    return out


def rsi(xs, n=14):
    out = [None] * len(xs)
    gain = loss = 0.0
    for i in range(1, len(xs)):
        d = xs[i] - xs[i - 1]
        g, l = max(d, 0), max(-d, 0)
        if i <= n:
            gain += g / n
            loss += l / n
        else:
            gain = (gain * (n - 1) + g) / n
            loss = (loss * (n - 1) + l) / n
        if i >= n:
            out[i] = 100.0 if loss == 0 else 100 - 100 / (1 + gain / loss)
    return out


def realized_vol(xs, n=30):
    rets = [0.0] + [math.log(xs[i] / xs[i - 1]) for i in range(1, len(xs))]
    out = [None] * len(xs)
    for i in range(n, len(xs)):
        w = rets[i - n + 1: i + 1]
        m = sum(w) / n
        out[i] = math.sqrt(sum((r - m) ** 2 for r in w) / (n - 1)) * math.sqrt(365)
    return out


# ---------- stratégies : exposition cible (0..1) décidée à la clôture ----------
def strat_buy_hold(c, ind):
    return [1.0] * len(c)


def strat_sma200(c, ind):
    return [None if s is None else float(x > s) for x, s in zip(c, ind["sma200"])]


def strat_golden_cross(c, ind):
    return [None if (a is None or b is None) else float(a > b) for a, b in zip(ind["sma50"], ind["sma200"])]


def strat_vol_target(c, ind, target=0.4):
    return [None if v is None else min(1.0, target / v) for v in ind["vol30"]]


def strat_rsi_reversion(c, ind, low=30, high=55):
    out, pos = [], 0.0
    for r in ind["rsi14"]:
        if r is None:
            out.append(None)
            continue
        if r < low:
            pos = 1.0
        elif r > high:
            pos = 0.0
        out.append(pos)
    return out


def strat_trend_voltarget(c, ind):
    t, v = strat_sma200(c, ind), strat_vol_target(c, ind)
    return [None if (a is None or b is None) else a * b for a, b in zip(t, v)]


STRATEGIES = {
    "buy_hold": ("Achat et conservation", strat_buy_hold),
    "sma200": ("Tendance : prix > SMA200", strat_sma200),
    "golden_cross": ("Croisement SMA50 / SMA200", strat_golden_cross),
    "vol_target": ("Ciblage de volatilité 40 %", strat_vol_target),
    "trend_vol": ("Tendance + ciblage de volatilité", strat_trend_voltarget),
    "rsi_reversion": ("Retour à la moyenne RSI (<30 / >55)", strat_rsi_reversion),
}


def backtest(closes, expo, start):
    """Equity journalière à partir de l'indice start (premier jour où toutes les stratégies sont définies)."""
    eq, pos, equity, trades, invested_days = 1.0, 0.0, [1.0], 0, 0
    for i in range(start + 1, len(closes)):
        target = expo[i - 1] or 0.0           # décidé hier, appliqué aujourd'hui
        if abs(target - pos) > 1e-9:
            eq *= 1 - FEE * abs(target - pos)
            trades += abs(target - pos) > 0.5
            pos = target
        eq *= 1 + pos * (closes[i] / closes[i - 1] - 1)
        invested_days += pos > 0
        equity.append(eq)
    return equity, trades, invested_days


def metrics(equity, trades, invested_days):
    n = len(equity) - 1
    rets = [equity[i] / equity[i - 1] - 1 for i in range(1, len(equity))]
    mean = sum(rets) / n
    sd = math.sqrt(sum((r - mean) ** 2 for r in rets) / (n - 1)) if n > 1 else 0
    peak, mdd = equity[0], 0.0
    for e in equity:
        peak = max(peak, e)
        mdd = min(mdd, e / peak - 1)
    return {
        "total_return": equity[-1] - 1,
        "cagr": equity[-1] ** (365 / n) - 1 if n else 0,
        "max_drawdown": mdd,
        "sharpe": mean / sd * math.sqrt(365) if sd else 0,
        "time_in_market": invested_days / n if n else 0,
        "trades": trades,
    }


def dca_vs_lump(closes, start, every=7):
    """Coût moyen d'un achat hebdomadaire fixe comparé à un achat unique au début."""
    buys = closes[start::every]
    avg_cost = len(buys) / sum(1 / p for p in buys)
    return {"avg_cost": avg_cost, "lump_price": closes[start], "last": closes[-1],
            "dca_return": closes[-1] / avg_cost - 1, "lump_return": closes[-1] / closes[start] - 1}


def report():
    rows = fetch_daily()
    ts = [r[0] for r in rows]
    c = [r[1] for r in rows]
    ind = {"sma50": sma(c, 50), "sma200": sma(c, 200), "rsi14": rsi(c), "vol30": realized_vol(c)}
    expos = {k: f(c, ind) for k, (_, f) in STRATEGIES.items()}
    start = max(next(i for i, x in enumerate(e) if x is not None) for e in expos.values())
    strategies = []
    for k, (label, _) in STRATEGIES.items():
        eq, tr, inv = backtest(c, expos[k], start)
        step = max(1, len(eq) // 150)
        strategies.append({
            "key": k, "label": label, **metrics(eq, tr, inv),
            "current_exposure": expos[k][-1],
            "equity": [[ts[start + i], round(eq[i], 4)] for i in range(0, len(eq), step)] + [[ts[-1], round(eq[-1], 4)]],
        })
    last = len(c) - 1
    peak = max(c)
    return {
        "updated": ts[-1],
        "period": [ts[start], ts[-1]],
        "price": c[-1],
        "change_7d": c[-1] / c[-8] - 1,
        "change_30d": c[-1] / c[-31] - 1,
        "drawdown_from_high": c[-1] / peak - 1,
        "sma50": ind["sma50"][last], "sma200": ind["sma200"][last],
        "rsi14": ind["rsi14"][last], "vol30": ind["vol30"][last],
        "chart": [[ts[i], c[i], ind["sma50"][i], ind["sma200"][i]] for i in range(len(c))],
        "strategies": strategies,
        "dca": dca_vs_lump(c, start),
        "funding": fetch_funding(),
    }


if __name__ == "__main__":
    r = report()
    print(f"BTC {r['price']:.0f} $  SMA200 {r['sma200']:.0f}  RSI {r['rsi14']:.0f}  vol30 {r['vol30']:.0%}")
    for s in r["strategies"]:
        print(f"  {s['label']:<38} rendement {s['total_return']:+7.1%}  CAGR {s['cagr']:+6.1%}  "
              f"DD max {s['max_drawdown']:6.1%}  Sharpe {s['sharpe']:4.2f}  exposition actuelle {s['current_exposure']:.2f}")
    f = r["funding"]
    if "annualized" in f:
        print(f"  Funding perp Kraken annualisé : {f['annualized']:+.1%}")
