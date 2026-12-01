"""Analyse du jeu de données loopholetape, testée sur un petit fichier parquet fabriqué."""
import duckdb

from rugtrack.hf_analysis import connect, q, report

COLS = ("mint", "creator", "t0", "mayhem", "rugged", "rug_dt_s", "graduated", "dev_buy_sol",
        "peak_rs", "f10_rs", "f10_age", "create_lag_s", "features_basis", "quote_asset")


def write(tmp_path, rows):
    path = tmp_path / "launches.parquet"
    con = duckdb.connect()
    con.execute("""CREATE TABLE t (mint VARCHAR, creator VARCHAR, t0 DOUBLE, mayhem BIGINT, rugged BIGINT,
                   rug_dt_s DOUBLE, graduated BIGINT, dev_buy_sol DOUBLE, peak_rs DOUBLE, f10_rs DOUBLE,
                   f10_age DOUBLE, create_lag_s DOUBLE, features_basis VARCHAR, quote_asset VARCHAR)""")
    con.executemany(f"INSERT INTO t VALUES ({','.join('?' * len(COLS))})", rows)
    con.execute(f"COPY t TO '{path}' (FORMAT parquet)")
    return str(path)


def launch(mint, creator, t0, rugged=1, rug_dt=60.0, peak=30.0, f10=0.0, mayhem=0, quote="sol"):
    return (mint, creator, t0, mayhem, rugged, rug_dt if rugged else None, 0, 1.0,
            peak, f10, 5.0, 0.2, "tape_replay", quote)


def test_history_only_uses_launches_known_in_time(tmp_path):
    glob = write(tmp_path, [launch("a", "R", 0), launch("b", "R", 100), launch("c", "R", 5000)])
    con = connect(glob, known_after=1800)
    h = {r["mint"]: r for r in q(con, "SELECT mint, prior_n, prior_rugs FROM hist")}
    assert h["a"]["prior_n"] == 0
    assert h["b"]["prior_n"] == 0          # "a" n'était pas encore connu 100 s plus tard
    assert h["c"]["prior_n"] == 2 and h["c"]["prior_rugs"] == 2


def test_upside_multiple_from_curve_reserves(tmp_path):
    # réserve 0 -> 30 SOL : prix x ((30+30)/(30+0))² = 4
    glob = write(tmp_path, [launch("a", "X", 0, peak=30.0, f10=0.0)])
    up = report(connect(glob))["upside"][0]
    assert abs(up["median_mult"] - 4.0) < 1e-9


def test_serial_target_and_filters(tmp_path):
    rows = [launch(f"r{i}", "R", i * 3600, rug_dt=100) for i in range(5)]          # rugger régulier
    rows += [launch(f"h{i}", "H", i * 3600, rugged=0) for i in range(5)]          # créateur honnête
    rows += [launch("m", "M", 0, mayhem=1), launch("u", "U", 0, quote="usdc")]    # mayhem, non coté en SOL
    r = report(connect(write(tmp_path, rows)))
    s = r["serial_target"][0]
    assert s["launches"] == 3 and s["creators"] == 1    # R2, R3, R4 ont >= 2 rugs connus
    assert s["share_rug_after_time_exit"] == 1.0          # rug à 100 s >= 0,6 x 100 s
    kinds = {b["kind"]: b["launches"] for b in r["base"]}
    assert kinds == {"classique": 10, "mayhem": 1}         # la ligne USDC est exclue
    assert r["top_serial"][0]["creator"] == "R"
