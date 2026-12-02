"""Détection des vagues de thèmes, testée sur des lancements fabriqués."""
import duckdb

from rugtrack.narratives import connect, q

DAY = 86400


def write(tmp_path, launches):
    con = duckdb.connect()
    con.execute("""CREATE TABLE t (mint VARCHAR, creator VARCHAR, t0 DOUBLE, mayhem BIGINT, rugged BIGINT,
                   graduated BIGINT, peak_rs DOUBLE, f10_rs DOUBLE, create_lag_s DOUBLE, name VARCHAR,
                   symbol VARCHAR, quote_asset VARCHAR)""")
    con.executemany("INSERT INTO t VALUES (?,?,?,?,?,?,?,?,?,?,?,?)", launches)
    lp, pp = tmp_path / "l.parquet", tmp_path / "p.parquet"
    con.execute(f"COPY t TO '{lp}' (FORMAT parquet)")
    con.execute("CREATE TABLE p (mint VARCHAR, open_reserve_lam BIGINT, price_ratio_30m DOUBLE)")
    con.execute("INSERT INTO p VALUES ('w15', 80000000000, 0.5)")
    con.execute(f"COPY p TO '{pp}' (FORMAT parquet)")
    return str(lp), str(pp)


def launch(mint, t, name, symbol="XX", rugged=1, grad=0):
    return (mint, "c", t, 0, rugged, grad, 10.0, 1.0, 0.2, name, symbol, "sol")


def test_wave_detected_without_lookahead(tmp_path):
    rows = [launch(f"b{i}", i * 3600.0, "random dog") for i in range(24 * 8)]           # 8 jours de bruit
    t = 8 * DAY + 100
    rows += [launch(f"w{i}", t + i * 60, "RIP Buffett", grad=1, rugged=0) for i in range(20)]  # 20 en 20 min
    con = connect(*write(tmp_path, rows), min_recent=10, ratio=10, base_days=7)
    ranks = {r["mint"]: (r["wave_rank"], r["wave_word"]) for r in q(con, "SELECT mint, wave_rank, wave_word FROM nl")}
    assert ranks["w5"] == (0, None)               # seulement 5 précédents : pas encore une vague
    assert ranks["w10"] == (10, "buffett")        # le 11e lancement voit 10 précédents dans l'heure
    assert ranks["w19"][0] == 19
    # « random » et « dog » sont fréquents mais réguliers : jamais en vague (et ignorés la 1re semaine)
    assert all(v[0] == 0 for k, v in ranks.items() if k.startswith("b"))


def test_post_graduation_outcome_joined(tmp_path):
    rows = [launch(f"b{i}", i * 3600.0, "noise") for i in range(24 * 8)]
    rows += [launch(f"w{i}", 8 * DAY + i * 60, "wave", grad=1) for i in range(20)]
    con = connect(*write(tmp_path, rows), min_recent=10, ratio=10, base_days=7)
    assert q(con, "SELECT post_grad_30m FROM nl WHERE mint = 'w15'")[0]["post_grad_30m"] == 0.5
