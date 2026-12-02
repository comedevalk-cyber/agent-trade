"""Recherche massive de stratégies : retrouve un vrai signal, et ne s'emballe pas sans signal."""
import numpy as np

from rugtrack.grad_backtest import SPLIT
from rugtrack.strategy_search import VARIANTS, prefix_sums, range_sum, returns_matrix, search


def fake(n=4000, edge=True, seed=1):
    rng = np.random.default_rng(seed)
    t = np.where(np.arange(n) % 2 == 0, SPLIT - 1000 - rng.random(n) * 1e5, SPLIT + 1000 + rng.random(n) * 1e5)
    dev = rng.random(n)
    end = rng.choice([0.01, 0.5, 1.2], n)
    if edge:   # signal planté : part du dev très faible -> le token tient (x3 à 30 min), sur les deux périodes
        end = np.where(dev < 0.1, 3.0, end)
    nan = np.full(n, np.nan)
    return {"open_t": t, "reserve": 60 + rng.random(n) * 100, "drain70_t": nan, "collapsed_t": nan, "end_res": end,
            "peak_m": np.maximum(end, 1.0), "end_m": end, "migrate_dt_s": rng.random(n) * 1000,
            "dev_share": dev, "prior_n": rng.integers(0, 5, n).astype(float), "prior_rugs": np.zeros(n)}


def test_range_sum_matches_brute_force():
    rng = np.random.default_rng(0)
    b = rng.integers(0, 3, (500, 5))
    v = rng.random((500, 2))
    P = prefix_sums(b, v, np.ones(500, bool), (3, 3, 3, 3, 3))
    lo, hi = np.array([[0, 1, 0, 0, 2]]), np.array([[2, 1, 1, 2, 2]])
    inside = np.all((b >= lo[0]) & (b <= hi[0]), axis=1)
    assert np.isclose(range_sum(P, lo, hi, np.array([1]))[0], v[inside, 1].sum())


def test_returns_matrix_take_profit():
    d = fake(10, edge=False)
    d["peak_m"][:] = 2.5
    R = returns_matrix(d, premium=0.0, cost=0.0)
    j = VARIANTS.index((2.0, False))
    assert np.allclose(R[:, j], 1.0)            # objectif x2 atteint : +100 %


def test_search_finds_planted_signal():
    r = search(fake(edge=True), n=20_000, null_runs=3, premium=0.0)
    assert r["top"][0]["ranges"]["part du dev"][1] <= 2       # le filtre retient les parts du dev les plus faibles
    assert r["top"][0]["test_ev"] > 0.2                       # le signal tient sur la période de test
    assert r["best_train_ev"] > max(r["null_best_train_ev"])  # et dépasse ce que le hasard produit


def test_no_signal_best_strategy_does_not_hold():
    r = search(fake(edge=False), n=20_000, null_runs=3, premium=0.0)
    # sans signal, le meilleur résultat d'apprentissage n'est pas meilleur que le hasard
    assert r["best_train_ev"] <= max(r["null_best_train_ev"]) + 0.1
    assert abs(r["train_test_corr"]) < 0.3
