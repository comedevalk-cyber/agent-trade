"""Tests sur données synthétiques : on fabrique des lancements dont on connaît la vérité."""
import itertools

from rugtrack import db
from rugtrack.analyze import label_token, load_trades
from rugtrack.backtest import StratCfg, run

_sig = itertools.count()


def launch(con, mint, creator, t0, ttd, peak=3.0, dump=True, start=30.0):
    """Token dont le mcap monte linéairement jusqu'à start*peak en ttd s, puis le créateur vend tout."""
    db.insert_token(con, dict(mint=mint, creator=creator, name=mint, symbol=mint, uri="",
                              created_ts=t0, initial_buy_sol=1, initial_buy_tok=3e7,
                              initial_mcap_sol=start))

    def tr(ts, trader, side, bal, mcap):
        db.insert_trade(con, dict(signature=f"s{next(_sig)}", mint=mint, ts=ts, trader=trader,
                                  side=side, sol=0.5, tokens=1e6, trader_balance=bal,
                                  mcap_sol=mcap, v_sol=0, v_tokens=0))

    tr(t0, creator, "create", 3e7, start)
    steps = 20
    for i in range(1, steps + 1):
        ts = t0 + ttd * i / steps
        tr(ts - 0.01, f"buyer{i}", "buy", 1e6, start + (start * peak - start) * i / steps)
    if dump:
        tr(t0 + ttd, creator, "sell", 0, start * 0.2)
        for k in range(1, 5):
            tr(t0 + ttd + k * 5, f"late{k}", "buy", 1e6, start * 0.15)


def make_db(tmp_path):
    return db.connect(tmp_path / "t.db")


def test_label_detects_rug(tmp_path):
    con = make_db(tmp_path)
    launch(con, "A", "R", 1000, ttd=60)
    tok = dict(con.execute("SELECT * FROM tokens").fetchone())
    lab = label_token(tok, load_trades(con, "A"))
    assert lab["rug"]
    assert abs(lab["time_to_dump"] - 60) < 0.1
    assert abs(lab["peak_mult"] - 3.0) < 0.01


def test_honest_token_not_rug(tmp_path):
    con = make_db(tmp_path)
    launch(con, "H", "C", 1000, ttd=60, dump=False)
    tok = dict(con.execute("SELECT * FROM tokens").fetchone())
    assert not label_token(tok, load_trades(con, "H"))["rug"]


def test_backtest_profits_on_predictable_rugger(tmp_path):
    con = make_db(tmp_path)
    for i in range(5):
        launch(con, f"R{i}", "RUGGER", 10_000 * i, ttd=60)
        launch(con, f"H{i}", f"honest{i}", 10_000 * i + 500, ttd=60, dump=False)
    res = run(con, StratCfg())
    # les 2 premiers lancements construisent l'historique, les 3 suivants sont tradés
    assert [r["mint"] for r in res] == ["R2", "R3", "R4"]
    assert all(r["reason"] == "tp" and r["pnl_sol"] > 0 for r in res)


def test_backtest_loses_when_rugger_dumps_early(tmp_path):
    con = make_db(tmp_path)
    for i in range(2):
        launch(con, f"R{i}", "RUGGER", 10_000 * i, ttd=60)
    launch(con, "R2", "RUGGER", 20_000, ttd=4, peak=1.2)  # change de routine : dump à 4 s
    res = run(con, StratCfg())
    assert len(res) == 1
    assert res[0]["reason"] == "réaction" and res[0]["pnl_sol"] < 0


def test_no_lookahead(tmp_path):
    """Un lancement n'entre dans l'historique qu'après known_after secondes."""
    con = make_db(tmp_path)
    for i in range(4):
        launch(con, f"R{i}", "RUGGER", 100 * i, ttd=60)  # toutes les 100 s
    assert run(con, StratCfg(known_after=1800)) == []
