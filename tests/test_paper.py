"""Moteur de simulation en argent fictif, testé sur des prix fabriqués (sans réseau)."""
from rugtrack.market import risk_flags
from rugtrack.paper import PaperCfg, new_state, step, summary

H = 3600
CFG = PaperCfg()
COST = CFG.fee + CFG.slippage


def row(addr, price, liq=50_000, mcap=300_000, age_h=5, chg1h=10, chg24=20, vol24=200_000):
    r = {"address": addr, "symbol": addr, "url": "", "price": price, "liq": liq, "mcap": mcap,
         "age_h": age_h, "chg1h": chg1h, "chg24": chg24, "vol24": vol24}
    r["flags"] = risk_flags(r)
    return r


def start():
    return new_state(CFG, 0)


def test_entry_filters():
    s = start()
    rows = {r["address"]: r for r in [
        row("OK", 1.0),
        row("YOUNG", 1.0, age_h=0.5),            # moins d'1 h : trop risqué
        row("THIN", 1.0, liq=5_000),             # liquidité trop faible
        row("DOWN", 1.0, chg1h=-5),              # baisse sur 1 h
        row("FAKE", 1.0, vol24=5_000_000),       # volume suspect
        row("DEAD", 1.0, chg24=-95),             # mort
        row("CURVE", 1.0, liq=None),             # encore sur la bonding curve
    ]}
    step(s, rows, 0, CFG)
    assert list(s["positions"]) == ["OK"]
    assert abs(s["cash"] - 90) < 1e-9


def test_take_profit_with_costs():
    s = start()
    step(s, {"A": row("A", 1.0)}, 0, CFG)
    step(s, {"A": row("A", 2.1)}, 60, CFG)
    c = s["closed"][0]
    assert c["reason"] == "objectif"
    expected = 10 * (1 - COST) * 2.1 * (1 - COST) - 10
    assert abs(c["pnl"] - expected) < 1e-9


def test_stop_loss_and_cooldown():
    s = start()
    step(s, {"A": row("A", 1.0)}, 0, CFG)
    step(s, {"A": row("A", 0.6)}, 60, CFG)
    assert s["closed"][0]["reason"] == "stop" and s["closed"][0]["pnl"] < 0
    step(s, {"A": row("A", 0.7)}, 120, CFG)             # pas de rachat dans les 24 h
    assert "A" not in s["positions"]
    step(s, {"A": row("A", 0.7)}, 25 * H, CFG)
    assert "A" in s["positions"]


def test_trailing_stop_locks_gain():
    s = start()
    step(s, {"A": row("A", 1.0)}, 0, CFG)
    step(s, {"A": row("A", 1.8)}, 60, CFG)
    step(s, {"A": row("A", 1.3)}, 120, CFG)             # -28 % depuis le pic de 1,8
    c = s["closed"][0]
    assert c["reason"] == "stop suiveur" and c["pnl"] > 0


def test_dead_token_and_missing_data():
    s = start()
    step(s, {"A": row("A", 1.0), "B": row("B", 1.0)}, 0, CFG)
    step(s, {"A": row("A", 0.8, chg24=-92)}, 60, CFG)   # A signalé mort ; B absent du relevé
    assert s["closed"][0]["reason"] == "token mort"
    assert "B" in s["positions"]                         # gardé au dernier prix connu
    step(s, {}, 25 * H, CFG)
    assert s["closed"][-1]["reason"] == "durée max"


def test_max_positions_and_summary():
    s = start()
    rows = {f"T{i}": row(f"T{i}", 1.0, chg1h=i + 1) for i in range(15)}
    step(s, rows, 0, CFG)
    assert len(s["positions"]) == 10
    assert "T14" in s["positions"] and "T0" not in s["positions"]   # les plus fortes hausses d'abord
    sm = summary(s)
    assert sm["open"] == 10 and abs(sm["equity"] - (100 - 100 * 0.1 * COST * 10) ) < 1.0
