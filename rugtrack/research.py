"""Agent de recherche multi-crypto : il analyse les cryptos les plus échangées et cherche ce qui tient.

Chaque passage (une fois par jour en mode --loop) :
  1. Données : les N cryptos cotées en USD les plus échangées sur Kraken (API publique, gratuite),
     environ 720 jours de bougies journalières chacune (mises en cache dans data/research/).
  2. Familles de modèles, chacune avec plusieurs réglages :
       tendance (prix > moyenne mobile), croisement de moyennes, momentum (rendement passé > 0),
       cassure (plus haut sur n jours), retour à la moyenne (RSI), momentum relatif (les K meilleures
       cryptos de la semaine), et apprentissage automatique (régression logistique ré-entraînée chaque
       mois sur le passé seulement).
     Chaque modèle décide à la clôture du jour J et prend position au jour J+1 (pas d'information future).
     Portefeuille : chaque crypto pèse 1/N ; frais Kraken + slippage à chaque changement de position.
  3. Validation : réglage choisi sur la 1re moitié de l'historique, jugé sur la 2e moitié (jamais vue).
  4. Monte-Carlo contre le hasard : on décale aléatoirement dans le temps les positions de chaque modèle
     (même fréquence de trading, mais sans lien avec le marché) et on refait la sélection ; un modèle ne
     compte que s'il bat ce que le hasard produit.
  Le rapport (data/research_report.json) alimente l'onglet « Recherche » de l'interface.

Usage :  .venv/bin/python -m rugtrack.research [--assets 40] [--null-runs 200]
         .venv/bin/python -m rugtrack.research --loop          (un passage par jour)
"""
import argparse
import json
import logging
import math
import signal
import time
import urllib.request
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
CACHE = ROOT / "data" / "research"
REPORT = ROOT / "data" / "research_report.json"
API = "https://api.kraken.com/0/public"
COST = 0.0031          # 0,26 % de frais Kraken + 0,05 % de slippage, par unité de position échangée
EXCLUDE = {"USDT", "USDC", "DAI", "PYUSD", "EUR", "GBP", "AUD", "CAD", "CHF", "JPY", "USDG", "RLUSD",
           "USDS", "FDUSD", "TUSD", "EURT", "USDQ", "USDR", "UST", "XAUT", "PAXG", "EURQ", "EURR"}
log = logging.getLogger("research")


# ---------------------------------------------------------------- données
def _get(path):
    req = urllib.request.Request(API + path, headers={"User-Agent": "agent-trade/0.1"})
    with urllib.request.urlopen(req, timeout=30) as r:
        out = json.load(r)
    if out.get("error"):
        raise RuntimeError(out["error"])
    return out["result"]


def top_pairs(n=40):
    """Les n paires X/USD les plus échangées sur 24 h (en dollars), hors stablecoins et devises."""
    pairs = {k: v for k, v in _get("/AssetPairs").items()
             if v.get("wsname", "").endswith("/USD") and v.get("status") == "online"
             and v["wsname"].split("/")[0] not in EXCLUDE}
    vols = {}
    keys = list(pairs)
    for i in range(0, len(keys), 50):
        for k, t in _get("/Ticker?pair=" + ",".join(keys[i:i + 50])).items():
            vols[k] = float(t["v"][1]) * float(t["p"][1])
        time.sleep(1)
    best = sorted(vols, key=lambda k: -vols[k])[:n]
    return [(k, pairs[k]["wsname"].split("/")[0]) for k in best if k in pairs]


def daily_ohlc(pair, max_age=6 * 3600):
    CACHE.mkdir(parents=True, exist_ok=True)
    f = CACHE / f"{pair}.json"
    if f.exists() and time.time() - f.stat().st_mtime < max_age:
        return json.loads(f.read_text())
    res = _get(f"/OHLC?pair={pair}&interval=1440")
    rows = next(v for k, v in res.items() if k != "last")
    out = [(int(r[0]), float(r[2]), float(r[3]), float(r[4])) for r in rows]   # date, haut, bas, clôture
    f.write_text(json.dumps(out))
    time.sleep(1.1)   # limite de l'API publique de Kraken
    return out


def panel(pairs):
    """Matrices (jours x cryptos) de clôtures, plus hauts et plus bas, alignées sur les mêmes dates."""
    series = {}
    for pair, sym in pairs:
        try:
            series[sym] = daily_ohlc(pair)
        except Exception as e:
            log.warning("données %s indisponibles : %s", sym, e)
    dates = sorted({r[0] for s in series.values() for r in s})
    syms = sorted(series)
    idx = {d: i for i, d in enumerate(dates)}
    close = np.full((len(dates), len(syms)), np.nan)
    high, low = close.copy(), close.copy()
    for j, s in enumerate(syms):
        for d, h, l, c in series[s]:
            close[idx[d], j], high[idx[d], j], low[idx[d], j] = c, h, l
    return np.array(dates), syms, close, high, low


# ---------------------------------------------------------------- indicateurs (colonnes = cryptos)
def sma(x, n):
    """Moyenne mobile sur n jours ; NaN tant que les n derniers jours ne sont pas tous connus."""
    out = np.full_like(x, np.nan)
    pad = np.zeros((1, x.shape[1]))
    c = np.vstack([pad, np.cumsum(np.nan_to_num(x), axis=0)])
    k = np.vstack([pad, np.cumsum(np.isfinite(x), axis=0)])
    total, count = c[n:] - c[:-n], k[n:] - k[:-n]
    out[n - 1:] = np.where(count == n, total / n, np.nan)
    return out


def rsi(x, n=14):
    d = np.diff(x, axis=0, prepend=np.nan)
    up, dn = np.where(d > 0, d, 0.0), np.where(d < 0, -d, 0.0)
    out = np.full_like(x, np.nan)
    au, ad = np.zeros(x.shape[1]), np.zeros(x.shape[1])
    for t in range(1, len(x)):
        a = 1 / n if t > n else 1 / t
        au, ad = au + a * (np.nan_to_num(up[t]) - au), ad + a * (np.nan_to_num(dn[t]) - ad)
        if t >= n:
            out[t] = np.where(ad == 0, 100.0, 100 - 100 / (1 + au / np.where(ad == 0, 1, ad)))
    return out


def rolling_max(x, n):
    out = np.full_like(x, np.nan)
    for t in range(n - 1, len(x)):
        out[t] = np.max(x[t - n + 1:t + 1], axis=0)
    return out


def rolling_min(x, n):
    out = np.full_like(x, np.nan)
    for t in range(n - 1, len(x)):
        out[t] = np.min(x[t - n + 1:t + 1], axis=0)
    return out


# ---------------------------------------------------------------- familles de modèles : position (0/1) décidée à la clôture
def stateful(enter, exit_):
    """Position 1 après un signal d'entrée, jusqu'au signal de sortie."""
    pos = np.zeros(enter.shape)
    cur = np.zeros(enter.shape[1])
    for t in range(len(enter)):
        cur = np.where(enter[t], 1.0, np.where(exit_[t], 0.0, cur))
        pos[t] = cur
    return pos


def logistic_fit(X, y, l2=1.0, iters=300, lr=0.5):
    """Régression logistique (descente de gradient, pénalité L2) ; renvoie les poids, biais compris."""
    X1 = np.hstack([X, np.ones((len(X), 1))])
    w = np.zeros(X1.shape[1])
    for _ in range(iters):
        p = 1 / (1 + np.exp(-np.clip(X1 @ w, -30, 30)))
        g = X1.T @ (p - y) / len(y) + l2 * np.r_[w[:-1], 0] / len(y)
        w -= lr * g
    return w


def ml_positions(close, threshold=0.55, refit_every=30, min_train=200):
    """Régression logistique ré-entraînée tous les `refit_every` jours sur le passé uniquement."""
    r1 = close / np.roll(close, 1, 0) - 1
    feats = [r1, close / np.roll(close, 7, 0) - 1, close / np.roll(close, 30, 0) - 1,
             np.sqrt(sma(r1 ** 2, 30)), rsi(close) / 100 - 0.5, close / sma(close, 50) - 1, close / sma(close, 200) - 1]
    F = np.stack(feats, -1)                      # jours x cryptos x variables
    target = np.roll(r1, -1, 0) > 0              # le lendemain monte-t-il ?
    pos = np.zeros(close.shape)
    w = None
    for t in range(min_train, len(close) - 1):
        if w is None or (t - min_train) % refit_every == 0:
            Xs, ys = F[:t - 1].reshape(-1, F.shape[-1]), target[:t - 1].reshape(-1)   # cibles connues à la date t
            ok = np.all(np.isfinite(Xs), 1) & np.isfinite(r1[1:t].reshape(-1))
            if ok.sum() < 500:
                continue
            mu, sd = Xs[ok].mean(0), Xs[ok].std(0) + 1e-9
            w = logistic_fit((Xs[ok] - mu) / sd, ys[ok].astype(float))
            norm = (mu, sd)
        x = F[t]
        good = np.all(np.isfinite(x), 1)
        z = np.hstack([(x - norm[0]) / norm[1], np.ones((len(x), 1))])
        prob = 1 / (1 + np.exp(-np.clip(np.nan_to_num(z) @ w, -30, 30)))
        pos[t] = np.where(good & (prob > threshold), 1.0, 0.0)
    return pos


def cross_momentum(close, lookback, k, rebalance=7):
    """Chaque semaine, on garde les k cryptos au meilleur rendement sur `lookback` jours."""
    ret = close / np.roll(close, lookback, 0) - 1
    pos = np.zeros(close.shape)
    cur = np.zeros(close.shape[1])
    for t in range(len(close)):
        if t >= lookback and t % rebalance == 0:
            r = np.where(np.isfinite(ret[t]), ret[t], -np.inf)
            top = np.argsort(-r)[:k]
            cur = np.zeros(close.shape[1])
            cur[top[np.isfinite(r[top])]] = 1.0
        pos[t] = cur
    return pos * close.shape[1] / k        # même capital total que les autres modèles (1/N par crypto)


def all_models(close, high, low):
    out = {}
    for n in (20, 50, 100, 150, 200):
        out[("Tendance", f"prix > moyenne {n} j")] = (close > sma(close, n)).astype(float)
    for a, b in ((10, 50), (20, 100), (50, 200)):
        out[("Croisement", f"moyenne {a} j > {b} j")] = (sma(close, a) > sma(close, b)).astype(float)
    for n in (7, 14, 30, 60, 90):
        out[("Momentum", f"rendement {n} j > 0")] = (close > np.roll(close, n, 0)).astype(float)
    for n in (20, 55):
        prev_hi, prev_lo = np.roll(rolling_max(high, n), 1, 0), np.roll(rolling_min(low, n // 2), 1, 0)
        out[("Cassure", f"plus haut {n} j, sortie plus bas {n // 2} j")] = stateful(close > prev_hi, close < prev_lo)
    r = rsi(close)
    for lo_, hi_ in ((30, 50), (30, 60), (25, 55), (20, 50)):
        out[("Retour à la moyenne", f"RSI < {lo_}, sortie > {hi_}")] = stateful(r < lo_, r > hi_)
    for lb in (14, 30, 60):
        for k in (3, 5, 10):
            out[("Momentum relatif", f"{k} meilleures sur {lb} j")] = cross_momentum(close, lb, k)
    for th in (0.52, 0.55):
        out[("Apprentissage automatique", f"régression logistique, probabilité > {th}")] = ml_positions(close, th)
    return out


# ---------------------------------------------------------------- évaluation
def portfolio_returns(pos, close, cost=COST):
    """Rendement journalier du portefeuille : position décidée la veille, 1/N par crypto, frais compris."""
    r = np.nan_to_num(close / np.roll(close, 1, 0) - 1)
    r[0] = 0
    p = np.nan_to_num(np.roll(pos, 1, 0))
    p[0] = 0
    p[~np.isfinite(close)] = 0
    n = close.shape[1]
    turnover = np.abs(np.diff(p, axis=0, prepend=0)).sum(1) / n
    return (p * r).sum(1) / n - cost * turnover


def stats(ret):
    ret = ret[np.isfinite(ret)]
    if len(ret) < 2:
        return {"sharpe": 0.0, "cagr": 0.0, "max_dd": 0.0, "total": 0.0}
    eq = np.cumprod(1 + ret)
    sd = ret.std()
    return {"sharpe": float(ret.mean() / sd * math.sqrt(365)) if sd > 0 else 0.0,
            "cagr": float(eq[-1] ** (365 / len(ret)) - 1),
            "max_dd": float((eq / np.maximum.accumulate(eq) - 1).min()),
            "total": float(eq[-1] - 1)}


def null_best(models, close, split, runs, rng):
    """Meilleur Sharpe d'apprentissage obtenu quand les positions de chaque modèle sont décalées au hasard dans le
    temps (indépendamment pour chaque crypto) : même rythme de trading, plus aucun lien avec le marché."""
    best = []
    keys = list(models)
    for _ in range(runs):
        top = -np.inf
        for k in keys:
            pos = models[k]
            shifted = np.stack([np.roll(pos[:, j], rng.integers(30, len(pos) - 30)) for j in range(pos.shape[1])], 1)
            top = max(top, stats(portfolio_returns(shifted, close)[:split])["sharpe"])
        best.append(top)
    return best


def btc_stats(close, j, split):
    """Bitcoin seul, gardé tout le long (référence)."""
    pos = np.zeros(close.shape)
    pos[:, j] = close.shape[1]      # tout le capital sur la colonne Bitcoin
    ret = portfolio_returns(pos, close, cost=0)
    return {"train": stats(ret[:split]), "test": stats(ret[split:])}


def run(dates, syms, close, high, low, null_runs=200, seed=0):
    rng = np.random.default_rng(seed)
    start = 200                                         # laisse les indicateurs se former
    dates, close, high, low = dates[start:], close[start:], high[start:], low[start:]
    models = all_models(close, high, low)
    split = len(dates) // 2
    bench = portfolio_returns(np.ones(close.shape), close, cost=0)
    btc = syms.index("XBT") if "XBT" in syms else syms.index("BTC") if "BTC" in syms else None
    rows = []
    for (family, setting), pos in models.items():
        ret = portfolio_returns(pos, close)
        rows.append({"family": family, "setting": setting, "train": stats(ret[:split]), "test": stats(ret[split:]),
                     "equity_test": np.cumprod(1 + ret[split:]).round(4).tolist()[::3],
                     "exposure": float(np.nanmean(np.roll(pos, 1, 0)[split:] * np.isfinite(close[split:])))})
    nb = null_best(models, close, split, null_runs, rng) if null_runs else []
    threshold = float(np.quantile(nb, 0.95)) if nb else None
    families = {}
    for r in rows:   # meilleur réglage de chaque famille, choisi sur l'apprentissage seulement
        f = families.get(r["family"])
        if f is None or r["train"]["sharpe"] > f["train"]["sharpe"]:
            families[r["family"]] = r
    for f in families.values():
        f["beats_chance"] = threshold is not None and f["train"]["sharpe"] > threshold
    best = max(families.values(), key=lambda r: r["train"]["sharpe"])
    return {
        "generated": time.time(), "assets": syms, "n_assets": len(syms),
        "period": [int(dates[0]), int(dates[-1])], "split": int(dates[split]),
        "benchmark": {"train": stats(bench[:split]), "test": stats(bench[split:]),
                      "equity_test": np.cumprod(1 + bench[split:]).round(4).tolist()[::3]},
        "btc": btc_stats(close, btc, split) if btc is not None else None,
        "null_best_sharpe": nb, "null_threshold": threshold,
        "families": sorted(families.values(), key=lambda r: -r["train"]["sharpe"]),
        "best": best, "all": sorted(rows, key=lambda r: -r["train"]["sharpe"]),
        "cost": COST,
    }



def print_report(r):
    pct = lambda x: f"{x:+.1%}"
    d = lambda ts: time.strftime("%d/%m/%Y", time.gmtime(ts))
    print(f"== {r['n_assets']} cryptos, du {d(r['period'][0])} au {d(r['period'][1])} ; apprentissage avant le {d(r['split'])}, test après")
    b = r["benchmark"]
    print(f"   Référence (toutes les cryptos à parts égales, gardées) : test Sharpe {b['test']['sharpe']:.2f}, "
          f"rendement {pct(b['test']['total'])}, baisse max {pct(b['test']['max_dd'])}")
    if r["btc"]:
        print(f"   Bitcoin seul : test Sharpe {r['btc']['test']['sharpe']:.2f}, rendement {pct(r['btc']['test']['total'])}, "
              f"baisse max {pct(r['btc']['test']['max_dd'])}")
    if r["null_threshold"] is not None:
        print(f"   Monte-Carlo ({len(r['null_best_sharpe'])} tirages) : le hasard atteint un Sharpe d'apprentissage de "
              f"{r['null_threshold']:.2f} dans 5 % des cas")
    print("== Meilleur réglage de chaque famille (choisi sur l'apprentissage) et résultat sur le test :")
    for f in r["families"]:
        print(f"   {f['family']:26} {f['setting']:42} apprentissage Sharpe {f['train']['sharpe']:5.2f} -> test Sharpe "
              f"{f['test']['sharpe']:5.2f}, rendement {pct(f['test']['total'])}, baisse max {pct(f['test']['max_dd'])}"
              f"{'  [bat le hasard]' if f['beats_chance'] else ''}")


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--assets", type=int, default=40)
    p.add_argument("--null-runs", type=int, default=200)
    p.add_argument("--loop", action="store_true", help="un passage par jour")
    a = p.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    stop = {"v": False}
    signal.signal(signal.SIGTERM, lambda *_: stop.update(v=True))
    while True:
        try:
            log.info("recherche : récupération des données (%d cryptos)", a.assets)
            data = panel(top_pairs(a.assets))
            log.info("recherche : %d cryptos, %d jours ; évaluation des modèles", len(data[1]), len(data[0]))
            r = run(*data, null_runs=a.null_runs)
            REPORT.write_text(json.dumps(r))
            print_report(r)
            log.info("recherche terminée, rapport : %s", REPORT)
        except Exception as e:
            log.exception("recherche échouée : %s", e)
        if not a.loop or stop["v"]:
            break
        deadline = time.time() + 24 * 3600
        while time.time() < deadline and not stop["v"]:
            time.sleep(5)
        if stop["v"]:
            break


if __name__ == "__main__":
    main()
