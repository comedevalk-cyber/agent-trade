"""Signaux de risque du relevé de marché."""
from rugtrack.market import risk_flags


def test_dead_after_crash():
    f = risk_flags({"mcap": 2_000, "liq": 2_100, "vol24": 1_200_000, "chg24": -94, "age_h": 3, "boost": 10})
    assert {"mort", "volume suspect", "moins de 24 h", "boosté"} <= set(f)


def test_low_liquidity_pump():
    f = risk_flags({"mcap": 1_400_000, "liq": 89_000, "vol24": 2_000_000, "chg24": 3708, "age_h": 11})
    assert "liquidité faible" in f and "mort" not in f and "volume suspect" not in f


def test_still_on_bonding_curve():
    f = risk_flags({"mcap": 9_000, "liq": None, "vol24": 100_000, "chg24": 315, "age_h": 2})
    assert "sans pool" in f and "mort" not in f


def test_healthy_older_token_has_no_flags():
    f = risk_flags({"mcap": 345_000, "liq": 79_000, "vol24": 863_000, "chg24": 33, "age_h": 34 * 24})
    assert f == []
