"""Recherche massive : un million de stratégies sur 31 855 pools après graduation, avec garde-fous.

Une stratégie = un filtre sur 5 critères connus à l'achat + une règle de sortie :
  - délai entre le lancement et la graduation, part du dev, réserve de SOL du pool à l'ouverture,
    historique du créateur (inconnu / sans rug / < 50 % / 50-90 % / >= 90 % de rugs), heure (UTC, par 4 h) ;
  - sortie : objectif x1,2 / x1,5 / x2 / x3 / x5 / aucun, avec ou sans stop suiveur (12 variantes).
Pour chaque critère, la stratégie garde une plage de classes [début, fin] ; les plages et la sortie sont
tirées au hasard. Rendements RÉALISTES : achat 10 % au-dessus du premier trade du pool, chute brutale
(prix sous 10 % de l'ouverture moins de 15 s après le stop) vendue à 10 %, multiples plafonnés à x5,
frais + slippage 1,3 % par côté (cf. grad_backtest).

Garde-fous contre le surajustement (tester 1 million de stratégies en fait « gagner » par hasard) :
  1. classement sur la période d'apprentissage (avant le 16 octobre), jugement sur la période de test ;
  2. Monte-Carlo « sans signal » : on mélange les rendements entre pools (le lien entre critères et
     résultats disparaît) et on refait la même recherche ; le meilleur résultat obtenu ainsi mesure ce
     que le hasard seul produit.
Calcul : sommes par case (5 dimensions) puis sommes cumulées, donc chaque stratégie coûte O(1).

Usage :  .venv/bin/python -m rugtrack.strategy_search [--n 1000000] [--null-runs 20]
"""
import argparse
import itertools
import json
from pathlib import Path

import duckdb
import numpy as np

from .grad_backtest import CAP, POOLS, SPLIT
from .hf_analysis import DEFAULT_GLOB

ROOT = Path(__file__).resolve().parent.parent
REPORT = ROOT / "data" / "strategy_search_report.json"
TPS = [1.2, 1.5, 2.0, 3.0, 5.0, None]
VARIANTS = [(tp, tr) for tp in TPS for tr in (False, True)]
DIMS = ["délai de graduation", "part du dev", "réserve à l'ouverture", "historique du créateur", "heure UTC"]
MIN_TRAIN, MIN_TEST = 200, 100


def load(pools=POOLS, launches=DEFAULT_GLOB):
    con = duckdb.connect()
    cur = con.execute(f"""
      WITH l AS (
        SELECT mint, migrate_dt_s, dev_share,
          COUNT(*) OVER w AS prior_n, SUM(rugged) OVER w AS prior_rugs
        FROM read_parquet('{launches}') WHERE quote_asset = 'sol'
        WINDOW w AS (PARTITION BY creator ORDER BY t0 RANGE BETWEEN UNBOUNDED PRECEDING AND 1800 PRECEDING))
      SELECT p.open_t, p.open_reserve_lam / 1e9 AS reserve, p.drain70_t, p.collapsed_t,
             POW(p.reserve_30m_lam::DOUBLE / p.open_reserve_lam, 2) AS end_res,
             POW(p.peak_reserve_lam::DOUBLE / p.open_reserve_lam, 2) AS peak_m, p.price_ratio_30m AS end_m,
             l.migrate_dt_s, l.dev_share, l.prior_n, l.prior_rugs
      FROM read_parquet('{pools}') p JOIN l USING (mint)
      WHERE p.open_reserve_lam >= 50e9 AND p.peak_reserve_lam IS NOT NULL AND p.price_ratio_30m > 0
        AND p.reserve_30m_lam > 0
        AND l.migrate_dt_s IS NOT NULL AND l.dev_share IS NOT NULL""")
    cols = [d[0] for d in cur.description]
    rows = cur.fetchall()
    return {c: np.array([r[i] for r in rows], dtype=float) for i, c in enumerate(cols)}


def returns_matrix(d, premium=0.10, cost=0.013):
    """Rendement net de chaque pool (lignes) pour chaque variante de sortie (colonnes)."""
    peak = np.minimum(d["peak_m"], CAP) / (1 + premium)
    end = np.minimum(d["end_m"], CAP) / (1 + premium)
    drained = ~np.isnan(d["drain70_t"])
    gap = drained & ~np.isnan(d["collapsed_t"]) & (d["collapsed_t"] - d["drain70_t"] < 15)
    trail_exit = np.where(gap, 0.1 / (1 + premium), 0.49 * peak)
    out = np.empty((len(peak), len(VARIANTS)))
    for j, (tp, trailing) in enumerate(VARIANTS):
        g = np.where(drained, trail_exit, end) if trailing else end.copy()
        if tp is not None:
            g = np.where(peak >= tp, tp, g)
        out[:, j] = g * (1 - cost) ** 2 - 1
    return out


def bins(d, train):
    """Classe de chaque pool sur chaque critère ; bornes des quantiles calculées sur l'apprentissage seul."""
    def qbins(x, k):
        edges = np.unique(np.quantile(x[train], np.linspace(0, 1, k + 1)[1:-1]))
        return np.searchsorted(edges, x, side="right")
    rate = np.where(d["prior_n"] > 0, d["prior_rugs"] / np.maximum(d["prior_n"], 1), -1)
    hist = np.select([d["prior_n"] == 0, rate == 0, rate < 0.5, rate < 0.9], [0, 1, 2, 3], 4)
    hour = ((d["open_t"] % 86400) // (4 * 3600)).astype(int)
    b = np.stack([qbins(d["migrate_dt_s"], 10), qbins(d["dev_share"], 10), qbins(d["reserve"], 10), hist, hour], 1)
    return b.astype(int)


def prefix_sums(b, values, mask, shape):
    """Sommes cumulées 5D (avec une marge de zéros) des valeurs des pools sélectionnés par `mask`."""
    grid = np.zeros(shape + values.shape[1:])
    np.add.at(grid, tuple(b[mask].T), values[mask])
    for ax in range(len(shape)):
        grid = np.cumsum(grid, axis=ax)
    return np.pad(grid, [(1, 0)] * len(shape) + [(0, 0)] * (values.ndim - 1))


def range_sum(P, lo, hi, var=None):
    """Somme sur les plages [lo, hi] (inclusives) de chaque stratégie, par inclusion-exclusion (32 coins)."""
    total = 0.0
    for corner in itertools.product((0, 1), repeat=lo.shape[1]):
        idx = tuple(np.where(c, hi[:, k] + 1, lo[:, k]) for k, c in enumerate(corner))
        sign = (-1) ** (len(corner) - sum(corner))
        total = total + sign * (P[idx + (var,)] if var is not None else P[idx])
    return total


def random_strategies(n, shape, rng):
    a = np.stack([rng.integers(0, s, n) for s in shape], 1)
    c = np.stack([rng.integers(0, s, n) for s in shape], 1)
    return np.minimum(a, c), np.maximum(a, c), rng.integers(0, len(VARIANTS), n)


def evaluate(R, b, train, test, lo, hi, var, shape):
    out = {}
    for name, m in (("train", train), ("test", test)):
        S = prefix_sums(b, R, m, shape)
        C = prefix_sums(b, np.ones(len(R)), m, shape)
        n = range_sum(C, lo, hi)
        s = range_sum(S, lo, hi, var)
        out[name] = (n, np.where(n > 0, s / np.maximum(n, 1), np.nan))
    return out


def search(d, n=1_000_000, null_runs=20, seed=0, premium=0.10):
    rng = np.random.default_rng(seed)
    train, test = d["open_t"] < SPLIT, d["open_t"] >= SPLIT
    R = returns_matrix(d, premium)
    b = bins(d, train)
    shape = tuple(int(x) for x in b.max(0) + 1)
    lo, hi, var = random_strategies(n, shape, rng)
    ev = evaluate(R, b, train, test, lo, hi, var, shape)
    (ntr, mtr), (nte, mte) = ev["train"], ev["test"]
    ok = (ntr >= MIN_TRAIN) & (nte >= MIN_TEST)
    order = np.argsort(-np.where(ok, mtr, -np.inf))
    top = order[: 20]
    top1000 = order[: 1000]

    # Contrôle de mesure : pics et stop suiveur viennent des réserves, faussées par les ajouts de liquidité.
    # « Fiables » = pools où réserves et prix réel concordent à 30 min ; « garder 30 min » = sortie au prix réel.
    reliable = np.abs(np.log(d["end_res"] / d["end_m"])) < 0.1 if "end_res" in d else np.zeros(len(R), bool)
    hold = VARIANTS.index((None, False))

    def describe(i):
        tp, tr = VARIANTS[var[i]]
        m = np.all((b >= lo[i]) & (b <= hi[i]), axis=1) & test
        mr = m & reliable
        return {"ranges": {DIMS[k]: [int(lo[i, k]), int(hi[i, k])] for k in range(len(DIMS))},
                "exit": ("sans objectif" if tp is None else f"objectif x{tp:g}") + (" + stop suiveur" if tr else ""),
                "train_n": int(ntr[i]), "train_ev": float(mtr[i]), "test_n": int(nte[i]), "test_ev": float(mte[i]),
                "test_reliable_n": int(mr.sum()),
                "test_hold_real_price": float(R[m, hold].mean()) if m.any() else None}

    # Monte-Carlo sans signal : mêmes stratégies, rendements mélangés entre pools de la même période
    null_best = []
    for _ in range(null_runs):
        Rn = R.copy()
        for m in (train, test):
            idx = np.flatnonzero(m)
            Rn[idx] = R[rng.permutation(idx)]
        (_, mtr_n), _ = evaluate(Rn, b, train, test, lo, hi, var, shape).values()
        null_best.append(float(np.nanmax(np.where(ok, mtr_n, np.nan))))
    valid = np.flatnonzero(ok)
    corr = float(np.corrcoef(mtr[valid], mte[valid])[0, 1]) if len(valid) > 2 else float("nan")
    base = {f"{('sans objectif' if tp is None else f'x{tp:g}')}{' + suiveur' if tr else ''}":
            {"train": float(R[train, j].mean()), "test": float(R[test, j].mean())} for j, (tp, tr) in enumerate(VARIANTS)}
    return {
        "strategies": n, "valid": int(ok.sum()), "pools": int(len(R)), "premium": premium,
        "baseline": base, "test_hold_real_price_all": float(R[test, hold].mean()),
        "reliable_share": float(reliable.mean()),
        "best_train_ev": float(mtr[order[0]]), "null_best_train_ev": null_best,
        "top": [describe(i) for i in top],
        "top1000_test_positive": float(np.mean(mte[top1000] > 0)),
        "top1000_test_mean": float(np.mean(mte[top1000])),
        "all_test_positive": float(np.mean(mte[valid] > 0)),
        "train_test_corr": corr,
    }


def print_report(r):
    pct = lambda x: f"{x:+.1%}"
    print(f"== {r['strategies']:,} stratégies tirées au hasard, {r['valid']:,} avec assez de trades "
          f"(>= {MIN_TRAIN} en apprentissage, >= {MIN_TEST} en test) | {r['pools']:,} pools | achat {r['premium']:.0%} au-dessus du 1er trade".replace(",", " "))
    print("== Sans aucun filtre (tous les pools), selon la sortie :")
    for k, v in r["baseline"].items():
        print(f"   {k:28} apprentissage {pct(v['train'])} | test {pct(v['test'])}")
    nb = r["null_best_train_ev"]
    print(f"== Meilleure stratégie sur l'apprentissage : EV {pct(r['best_train_ev'])}")
    print(f"   Monte-Carlo sans signal ({len(nb)} recherches sur des rendements mélangés) : meilleure EV "
          f"de {pct(min(nb))} à {pct(max(nb))} (médiane {pct(sorted(nb)[len(nb) // 2])})")
    print("== Les 20 meilleures sur l'apprentissage, leur résultat sur le test, et le contrôle de mesure :")
    print(f"   (« fiables » = pools de test où la mesure par les réserves est fiable ; « 30 min » = mêmes tokens gardés "
          f"30 min, prix réel ; tous les pools : {pct(r['test_hold_real_price_all'])})")
    for t in r["top"]:
        rg = " | ".join(f"{k} {v[0]}-{v[1]}" for k, v in t["ranges"].items())
        print(f"   {t['exit']:30} apprentissage {pct(t['train_ev'])} (n={t['train_n']}) -> test {pct(t['test_ev'])} "
              f"(n={t['test_n']}, fiables {t['test_reliable_n']}) | 30 min {pct(t['test_hold_real_price'])}   [{rg}]")
    print(f"== Les 1 000 meilleures sur l'apprentissage : {r['top1000_test_positive']:.0%} positives en test, "
          f"EV moyenne en test {pct(r['top1000_test_mean'])}")
    print(f"== Toutes les stratégies valides : {r['all_test_positive']:.1%} positives en test | "
          f"corrélation apprentissage/test des EV : {r['train_test_corr']:.2f}")


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--n", type=int, default=1_000_000)
    p.add_argument("--null-runs", type=int, default=20)
    p.add_argument("--premium", type=float, default=0.10, help="prix d'achat au-dessus du 1er trade du pool")
    a = p.parse_args()
    r = search(load(), a.n, a.null_runs, premium=a.premium)
    REPORT.write_text(json.dumps(r, indent=1))
    print_report(r)
    print(f"\nRapport complet : {REPORT}")


if __name__ == "__main__":
    main()
