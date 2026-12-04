from rugtrack.antirug_backtest import gross, is_antirug, selection_mc, stats, rets


def row(peak, end, collapsed=None, drain=None, bond=900, t=0.0):
    return {"peak_m": peak, "end_m": end, "collapsed_t": collapsed, "drain70_t": drain,
            "migrate_dt_s": bond, "open_t": t}


def test_entry_threshold():
    assert is_antirug(row(1, 1, bond=600)) and not is_antirug(row(1, 1, bond=599))
    assert not is_antirug(row(1, 1, bond=None))


def test_exits_optimistic():
    assert gross(row(3.0, 0.5)) == 2.0                      # objectif x2
    assert abs(gross(row(1.5, 1.0)) - 0.85 * 1.5) < 1e-9    # suiveur -15 % depuis le pic
    assert gross(row(1.1, 0.2)) == 0.7                      # stop -30 %
    assert gross(row(1.1, 1.05)) == 1.05                    # fin des 30 min
    assert gross(row(100, 100)) == 2.0                      # pics plafonnés, objectif d'abord


def test_pessimistic_and_prudent_never_use_peak_on_collapse():
    r = row(3.0, 0.001, collapsed=50.0, drain=40.0)
    assert gross(r, "pessimiste") == 0.10 and gross(r, "prudent") == 0.10
    assert gross(row(3.0, 1.2), "prudent") == 1.2           # prudent ignore le pic
    assert gross(row(3.0, 0.4), "prudent") == 0.7


def test_premium_and_costs():
    assert abs(gross(row(1.0, 1.1), premium=0.1) - 1.0) < 1e-9
    assert abs(rets([row(1.0, 1.0)])[0] - ((1 - 0.013) ** 2 - 1)) < 1e-12


def test_selection_mc_detects_better_subset():
    pool = [-0.5] * 900 + [0.5] * 100
    assert selection_mc([0.5] * 50, pool, n=200) < 0.01
    assert selection_mc(pool[:50], pool, n=200) > 0.5
    assert stats([0.1, -0.1])["win_rate"] == 0.5
