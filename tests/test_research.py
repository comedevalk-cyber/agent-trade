"""Agent de recherche multi-crypto, testé sur des marchés fabriqués (sans réseau)."""
import numpy as np

from rugtrack.research import (cross_momentum, logistic_fit, portfolio_returns, run, sma, stateful, stats)


def test_sma_waits_for_full_window():
    x = np.array([[np.nan], [1.0], [2.0], [3.0], [4.0]])
    out = sma(x, 3)
    assert np.isnan(out[2, 0]) and out[3, 0] == 2.0 and out[4, 0] == 3.0


def test_position_is_applied_the_next_day_with_costs():
    close = np.array([[100.0], [110.0], [121.0]])
    pos = np.array([[1.0], [1.0], [1.0]])            # décidé à la clôture du jour 0
    r = portfolio_returns(pos, close, cost=0.01)
    assert r[0] == 0                                  # rien le jour 0
    assert abs(r[1] - (0.10 - 0.01)) < 1e-12          # gain du jour 1, frais d'entrée
    assert abs(r[2] - 0.10) < 1e-12                   # pas de frais sans changement


def test_stateful_entry_exit():
    enter = np.array([[False], [True], [False], [False]])
    exit_ = np.array([[False], [False], [False], [True]])
    assert stateful(enter, exit_)[:, 0].tolist() == [0, 1, 1, 0]


def test_logistic_regression_learns_separable_data():
    rng = np.random.default_rng(0)
    X = rng.normal(size=(500, 1))
    w = logistic_fit(X, (X[:, 0] > 0).astype(float), iters=500)
    assert w[0] > 1


def test_cross_momentum_holds_the_best_assets():
    t = np.arange(100)[:, None]
    close = np.hstack([100 + t * 2.0, 100 + t * 0.5, 100 - t * 0.3])
    pos = cross_momentum(close, lookback=14, k=1)
    assert pos[-1].tolist() == [3.0, 0.0, 0.0]         # tout sur la meilleure (capital ramené à 1/N)


def test_end_to_end_finds_trend_on_trending_market():
    rng = np.random.default_rng(1)
    n, k = 700, 6
    drift = np.where(np.arange(n) % 200 < 100, 0.004, -0.004)[:, None]   # tendances alternées
    rets = drift + rng.normal(0, 0.01, (n, k))
    close = 100 * np.cumprod(1 + rets, 0)
    dates = 1_700_000_000 + np.arange(n) * 86400
    r = run(dates, [f"C{i}" for i in range(k)], close, close * 1.01, close * 0.99, null_runs=5)
    fams = {f["family"]: f for f in r["families"]}
    assert fams["Tendance"]["test"]["sharpe"] > 0.5        # la tendance est exploitable sur ce marché fabriqué
    assert r["null_threshold"] is not None and len(r["null_best_sharpe"]) == 5
    assert stats(np.zeros(10))["sharpe"] == 0.0
