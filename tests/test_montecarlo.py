"""Statistiques et Monte-Carlo, testés sur des rendements dont on connaît la réponse."""
from rugtrack.montecarlo import confidence, monte_carlo, trades_needed


def test_confidence_interval():
    ci = confidence([0.1, -0.1] * 50)              # moyenne 0, écart-type ~0,1, n = 100
    assert abs(ci["mean"]) < 1e-12
    assert abs(ci["se"] - ci["sd"] / 10) < 1e-12
    assert ci["low"] < 0 < ci["high"]


def test_trades_needed_follows_square_root_law():
    # pour détecter une espérance deux fois plus petite, il faut 4 fois plus de trades
    assert trades_needed(0.5, 0.05) == 385
    assert abs(trades_needed(0.5, 0.025) / trades_needed(0.5, 0.05) - 4) < 0.02


def test_monte_carlo_sure_win_and_sure_loss():
    up = monte_carlo([0.10], n_trades=10, runs=50, frac=0.5)
    assert up["p_profit"] == 1.0 and abs(up["median"] - 100 * 1.05 ** 10) < 1e-9
    down = monte_carlo([-0.5], n_trades=10, runs=50, frac=0.5)
    assert down["p_profit"] == 0.0 and down["p_lose_half"] == 1.0


def test_monte_carlo_is_reproducible():
    rets = [0.5, -0.3, 0.1, -0.4, 1.0]
    assert monte_carlo(rets, 50, 200, seed=1) == monte_carlo(rets, 50, 200, seed=1)
