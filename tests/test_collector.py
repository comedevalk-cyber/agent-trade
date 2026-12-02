"""Logique de tri du collecteur, testée sans réseau avec des messages PumpPortal simulés."""
import itertools

from rugtrack import db
from rugtrack.collector import Collector
from rugtrack.survivors import SurvCfg, select
from rugtrack.analyze import label_token, load_trades

_sig = itertools.count()


def create(c, mint, creator, now, mcap=30.0):
    return c.handle({"txType": "create", "mint": mint, "traderPublicKey": creator, "signature": f"c{next(_sig)}",
                     "solAmount": 1, "initialBuy": 3e7, "marketCapSol": mcap}, now)


def buy(c, mint, trader, now, mcap):
    c.handle({"txType": "buy", "mint": mint, "traderPublicKey": trader, "signature": f"b{next(_sig)}",
              "solAmount": 0.5, "tokenAmount": 1e6, "newTokenBalance": 1e6, "marketCapSol": mcap}, now)


def make(tmp_path):
    return Collector(db.connect(tmp_path / "c.db"), watch_minutes=30, screen_minutes=3, keep_mult=1.2, keep_buyers=8)


def test_pumping_token_is_kept_for_long_tracking(tmp_path):
    c = make(tmp_path)
    assert create(c, "UP", "dev1", 0) == ["UP"]
    for i in range(10):
        buy(c, "UP", f"w{i}", 10 + i, 30 + 2 * i)  # pic à 48 = x1,6
    assert c.expired(181) == []                    # gardé, pas désabonné
    assert c.state["UP"]["phase"] == "long"
    tracked = c.con.execute("SELECT tracked_until FROM tokens WHERE mint='UP'").fetchone()[0]
    assert tracked == 1800
    assert c.expired(1801) == ["UP"]


def test_flat_token_is_dropped_after_screening(tmp_path):
    c = make(tmp_path)
    create(c, "FLAT", "dev1", 0)
    for i in range(10):
        buy(c, "FLAT", f"w{i}", 10 + i, 31)
    assert c.expired(181) == ["FLAT"]
    assert c.n_dropped == 1
    assert c.con.execute("SELECT tracked_until FROM tokens WHERE mint='FLAT'").fetchone()[0] == 180


def test_few_buyers_is_dropped(tmp_path):
    c = make(tmp_path)
    create(c, "THIN", "dev1", 0)
    for i in range(3):
        buy(c, "THIN", f"w{i}", 10 + i, 60)  # x2 mais 3 acheteurs seulement
    assert c.expired(181) == ["THIN"]


def test_serial_creator_is_always_kept(tmp_path):
    c = make(tmp_path)
    create(c, "A", "serial", 0)
    c.expired(181)                     # premier lancement : plat, écarté
    create(c, "B", "serial", 200)      # deuxième lancement du même créateur
    assert c.expired(381) == []
    assert c.state["B"]["phase"] == "long"


def test_trades_after_drop_are_ignored_and_billing_counted(tmp_path):
    c = make(tmp_path)
    create(c, "X", "dev1", 0)
    buy(c, "X", "w", 10, 31)
    c.expired(181)
    buy(c, "X", "late", 200, 99)       # message tardif après désabonnement
    n = c.con.execute("SELECT COUNT(*) FROM trades WHERE mint='X'").fetchone()[0]
    assert n == 2 and c.n_billed == 1


def test_survivors_skip_tokens_with_short_tracking(tmp_path):
    c = make(tmp_path)
    create(c, "S", "dev1", 0)
    for i in range(12):
        buy(c, "S", f"w{i}", 10 + i * 5, 30 + 3 * i)
    tok = dict(c.con.execute("SELECT * FROM tokens WHERE mint='S'").fetchone())  # tracked_until = 180
    trades = load_trades(c.con, "S")
    t, why = select(tok, trades, label_token(tok, trades), [], SurvCfg())
    assert t is None and why == "suivi trop court"


def test_migration_event_records_graduation_time(tmp_path):
    c = make(tmp_path)
    create(c, "G", "dev1", 0)
    c.handle({"txType": "migrate", "mint": "G", "signature": "m1", "pool": "pump-amm"}, 900)
    assert c.con.execute("SELECT migrated_ts FROM tokens WHERE mint='G'").fetchone()[0] == 900
    assert c.n_migrations == 1
