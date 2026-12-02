"""Backtest post-graduation, testé sur des pools fabriqués."""
from datetime import datetime, timezone

from rugtrack.grad_backtest import SPLIT, evaluate, gross_mult, run


def pool(peak, end, drain=None, t=0.0, migrate=600, prior_n=0, prior_rugs=0, dev=0.02):
    return {"mint": "m", "open_t": t, "peak_m": peak, "end_m": end, "drain70_t": drain,
            "migrate_dt_s": migrate, "dev_share": dev, "mayhem": 0, "prior_n": prior_n, "prior_rugs": prior_rugs}


def test_split_is_16_october():
    assert datetime.fromtimestamp(SPLIT, timezone.utc).strftime("%Y-%m-%d %H:%M") == "2026-10-16 00:00"


def test_gross_multiple_rules():
    p = pool(peak=2.5, end=0.01, drain=300)
    assert gross_mult(p, 2.0, True) == 2.0                 # objectif atteint
    assert abs(gross_mult(p, 3.0, True) - 0.49 * 2.5) < 1e-12   # objectif manqué -> stop suiveur
    assert gross_mult(p, 3.0, False) == 0.01               # sans stop : prix à 30 min
    assert gross_mult(pool(peak=1.1, end=1.05), None, True) == 1.05   # pas de chute : fin des 30 min
    assert gross_mult(pool(peak=1000, end=800), None, False) == 5.0   # multiples plafonnés


def test_costs_are_applied_on_both_sides():
    r = evaluate([pool(peak=1.0, end=1.0)], None, False, cost=0.01)
    assert abs(r["ev"] - (0.99 ** 2 - 1)) < 1e-12


def test_selection_on_train_judged_on_test():
    # Apprentissage : les pools « rapides » montent ; test : ils s'effondrent -> le surajustement se voit
    train = [pool(peak=3, end=2, t=SPLIT - 10, migrate=100) for _ in range(400)]
    train += [pool(peak=1.2, end=0.5, t=SPLIT - 10, migrate=5000) for _ in range(400)]
    test = [pool(peak=1.1, end=0.01, drain=60, t=SPLIT + 10, migrate=100) for _ in range(400)]
    test += [pool(peak=1.2, end=0.5, t=SPLIT + 10, migrate=5000) for _ in range(400)]
    r = run(train + test, cost=0.0)
    assert r["best"]["filter"] == "graduation < 5 min"
    assert r["best"]["train"]["ev"] > 0 and r["best"]["test"]["ev"] < 0
