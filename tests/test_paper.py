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


# --- stratégie « pic de volume » ---
from rugtrack.paper import STRATEGIES, eligible, spike, state_path

VOL = STRATEGIES["volume"]


def vrow(addr, vol5m, vol1h, chg5m=5, age_h=2, price=1.0):
    r = row(addr, price, age_h=age_h)
    r.update(vol5m=vol5m, vol1h=vol1h, chg5m=chg5m)
    return r


def test_volume_spike_entry_rules():
    assert spike(vrow("A", 12_000, 24_000)) == 6.0              # 12 k$ contre 2 k$ par 5 min en moyenne
    assert eligible(vrow("A", 12_000, 24_000), VOL)
    assert not eligible(vrow("B", 6_000, 48_000), VOL)          # x1,5 seulement : pas un pic
    assert not eligible(vrow("C", 3_000, 6_000), VOL)           # pic, mais moins de 5 k$ échangés
    assert not eligible(vrow("D", 12_000, 24_000, chg5m=-3), VOL)   # volume en baisse de prix
    assert not eligible(vrow("E", 12_000, 24_000, age_h=0.2), VOL)  # moins de 30 min
    assert not eligible(vrow("F", None, None), VOL)              # pas de volume récent


def test_volume_strategy_tighter_exits():
    s = new_state(VOL, 0)
    step(s, {"A": vrow("A", 12_000, 24_000)}, 0, VOL)
    assert "A" in s["positions"]
    step(s, {"A": vrow("A", 12_000, 24_000, price=0.84)}, 15, VOL)   # -16 % : stop à -15 %
    assert s["closed"][0]["reason"] == "stop"


def test_state_files_are_separate():
    assert state_path("momentum").name == "paper.json"
    assert state_path("volume").name == "paper_volume.json"


def test_earlier_trailing_strategy():
    cfg = STRATEGIES["suiveur"]
    assert state_path("suiveur").name == "paper_suiveur.json"
    s = new_state(cfg, 0)
    step(s, {"A": row("A", 1.0)}, 0, cfg)
    step(s, {"A": row("A", 1.25)}, 15, cfg)      # x1,25 : stop suiveur activé
    step(s, {"A": row("A", 1.05)}, 30, cfg)      # -16 % depuis le pic
    assert s["closed"][0]["reason"] == "stop suiveur" and s["closed"][0]["pnl"] > 0
    # avec la stratégie d'origine, le même parcours ne déclenche rien
    s2 = new_state(CFG, 0)
    for t, px in ((0, 1.0), (15, 1.25), (30, 1.05)):
        step(s2, {"A": row("A", px)}, t, CFG)
    assert s2["closed"] == []


# --- stratégie « anti-rug » (critères : 10 min d'âge, graduation après 10 min, 50 k$ de volume) ---
ANTI = STRATEGIES["antirug"]


def arow(addr, created, migrated, now, vol24=80_000, fee_per_50k=2.0):
    r = row(addr, 1.0, vol24=vol24, mcap=400_000)
    r.update(created_ts=created, migrated_ts=migrated, now=now, fee_per_50k=fee_per_50k)
    return r


def test_antirug_entry_rules():
    now = 10_000
    assert eligible(arow("OK", now - 3600, now - 1800, now), ANTI)            # 30 min avant graduation
    assert not eligible(arow("FAST", now - 3600, now - 3590, now), ANTI)      # graduation en 10 s
    assert not eligible(arow("YOUNG", now - 300, now - 200, now), ANTI)       # moins de 10 min d'âge
    assert not eligible(arow("THIN", now - 3600, now - 1800, now, vol24=20_000), ANTI)   # volume < 50 k$
    assert not eligible(arow("UNKNOWN", None, None, now), ANTI)               # inconnu du collecteur


def test_antirug_fee_criterion():
    now = 10_000
    r = arow("A", now - 3600, now - 1800, now, fee_per_50k=None)
    assert not eligible(r, ANTI)                      # frais pas encore mesurés
    r["fee_per_50k"] = 0.4
    assert not eligible(r, ANTI)                      # 0,4 SOL pour 50 k$ : volume suspect (wash trading)
    r["fee_per_50k"] = 1.5
    assert eligible(r, ANTI)


def test_antirug30_requires_30_min_before_graduation():
    a30, now = STRATEGIES["antirug30"], 10_000
    assert a30.min_bond_min == 30 and a30.position_frac == ANTI.position_frac and a30.entry == "antirug"
    assert eligible(arow("SLOW", now - 7200, now - 7200 + 1900, now), a30)     # 31 min avant graduation
    assert not eligible(arow("MID", now - 3600, now - 3600 + 1200, now), a30)  # 20 min : refusé ici
    assert eligible(arow("MID", now - 3600, now - 3600 + 1200, now), ANTI)     # ... mais accepté à 10 min


def test_load_applies_current_config(tmp_path):
    from rugtrack.paper import load, new_state, save
    path = tmp_path / "s.json"
    old = new_state(STRATEGIES["suiveur"], 0.0)
    old["cash"] = 42.0
    del old["config"]["min_fee_per_50k"]                 # ancien fichier, sans les champs récents
    save(old, path)
    st = load(path, ANTI)
    assert st["cash"] == 42.0                            # capital conservé
    assert st["config"]["min_fee_per_50k"] == 1.0 and st["config"]["position_frac"] == 0.10
