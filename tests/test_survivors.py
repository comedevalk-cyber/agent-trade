"""Tests de la stratégie « survivants » sur des trajectoires de prix fabriquées."""
import itertools

from rugtrack import db
from rugtrack.survivors import SurvCfg, run

_sig = itertools.count()
START = 30.0


def token(con, mint, creator, t0, path, buyers_early=15, dev_dump_at=None):
    """path = [(secondes après création, multiple du mcap initial)], interpolé par des achats."""
    db.insert_token(con, dict(mint=mint, creator=creator, name=mint, symbol=mint, uri="",
                              created_ts=t0, initial_buy_sol=1, initial_buy_tok=3e7,
                              initial_mcap_sol=START))

    def tr(ts, trader, side, bal, mult):
        db.insert_trade(con, dict(signature=f"s{next(_sig)}", mint=mint, ts=ts, trader=trader,
                                  side=side, sol=0.5, tokens=1e6, trader_balance=bal,
                                  mcap_sol=START * mult, v_sol=0, v_tokens=0))

    tr(t0, creator, "create", 3e7, 1.0)
    # acheteurs distincts entre 5 s et 100 s (après la fenêtre « insiders » de 3 s)
    for i in range(buyers_early):
        tr(t0 + 5 + i * 95 / buyers_early, f"{mint}-b{i}", "buy", 1e6, 1.0)
    prev_t, prev_m = 0.0, 1.0
    for t, m in path:
        for k in range(1, 11):
            tt = prev_t + (t - prev_t) * k / 10
            tr(t0 + tt + 0.001, f"{mint}-p{tt:.0f}", "buy", 1e6, prev_m + (m - prev_m) * k / 10)
        prev_t, prev_m = t, m
    if dev_dump_at is not None:
        tr(t0 + dev_dump_at, creator, "sell", 0, prev_m * 0.2)
        tr(t0 + dev_dump_at + 1, f"{mint}-late", "buy", 1e6, prev_m * 0.15)


def cfg(**kw):
    return SurvCfg(**kw)


def test_pumper_hits_take_profit(tmp_path):
    con = db.connect(tmp_path / "t.db")
    token(con, "PUMP", "c1", 1000, [(120, 1.5), (900, 6.0)])
    res, rej = run(con, cfg())
    assert len(res["trades"]) == 1
    t = res["trades"][0]
    assert t["reason"] == "tp" and t["pnl_sol"] > 0
    assert res["final_capital"] > 1.0


def test_not_enough_rise_is_rejected(tmp_path):
    con = db.connect(tmp_path / "t.db")
    token(con, "FLAT", "c1", 1000, [(120, 1.1), (900, 3.0)])
    res, rej = run(con, cfg())
    assert res["trades"] == [] and rej == {"pas assez de hausse": 1}


def test_known_rugger_is_blacklisted(tmp_path):
    con = db.connect(tmp_path / "t.db")
    token(con, "OLD", "rugger", 0, [(120, 1.5), (200, 2.0)], dev_dump_at=250)
    token(con, "NEW", "rugger", 5000, [(120, 1.5), (900, 6.0)])  # historique connu après 1800 s
    res, rej = run(con, cfg())
    assert rej.get("rugger connu") == 1
    # le premier lancement est tradé (rugger encore inconnu), le second est écarté
    assert [t["mint"] for t in res["trades"]] == ["OLD"]


def test_dev_dump_after_entry_exits_with_loss(tmp_path):
    con = db.connect(tmp_path / "t.db")
    token(con, "RUG", "c1", 1000, [(120, 1.5), (300, 1.6)], dev_dump_at=310)
    res, _ = run(con, cfg())
    t = res["trades"][0]
    assert t["reason"] == "dev/insider vend" and t["pnl_sol"] < 0


def test_trailing_stop_locks_gain(tmp_path):
    con = db.connect(tmp_path / "t.db")
    token(con, "TRAIL", "c1", 1000, [(120, 1.5), (400, 3.5), (800, 2.2)])
    res, _ = run(con, cfg())
    t = res["trades"][0]
    assert t["reason"] == "stop suiveur" and t["pnl_sol"] > 0


def test_stop_loss(tmp_path):
    con = db.connect(tmp_path / "t.db")
    token(con, "DROP", "c1", 1000, [(120, 1.5), (500, 0.9)])
    res, _ = run(con, cfg())
    t = res["trades"][0]
    assert t["reason"] == "stop" and t["pnl_sol"] < 0


def test_portfolio_caps_open_positions(tmp_path):
    con = db.connect(tmp_path / "t.db")
    for i in range(12):  # 12 tokens retenus en même temps, 10 places maximum
        token(con, f"T{i}", f"c{i}", 1000 + i, [(120, 1.5), (900, 6.0)])
    res, _ = run(con, cfg())
    assert len(res["trades"]) == 10 and res["skipped"] == 2
