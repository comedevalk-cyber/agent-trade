"""Stockage SQLite des tokens pump.fun et de leurs trades."""
import sqlite3
from pathlib import Path

DEFAULT_DB = Path(__file__).resolve().parent.parent / "data" / "pumpfun.db"

SCHEMA = """
CREATE TABLE IF NOT EXISTS tokens (
    mint             TEXT PRIMARY KEY,
    creator          TEXT NOT NULL,
    name             TEXT,
    symbol           TEXT,
    uri              TEXT,
    created_ts       REAL NOT NULL,      -- heure de réception locale (epoch s)
    initial_buy_sol  REAL,
    initial_buy_tok  REAL,
    initial_mcap_sol REAL,
    tracked_until    REAL,               -- fin du suivi des trades (NULL = inconnu)
    migrated_ts      REAL                -- graduation vers PumpSwap (heure de réception), NULL = pas vue
);
CREATE TABLE IF NOT EXISTS trades (
    signature     TEXT PRIMARY KEY,
    mint          TEXT NOT NULL,
    ts            REAL NOT NULL,
    trader        TEXT NOT NULL,
    side          TEXT NOT NULL,         -- create | buy | sell
    sol           REAL,
    tokens        REAL,
    trader_balance REAL,                 -- solde en tokens du trader après le trade
    mcap_sol      REAL,
    v_sol         REAL,
    v_tokens      REAL
);
CREATE INDEX IF NOT EXISTS idx_trades_mint_ts ON trades(mint, ts);
CREATE INDEX IF NOT EXISTS idx_tokens_creator ON tokens(creator);
"""


def connect(path=DEFAULT_DB) -> sqlite3.Connection:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(path, timeout=30)  # attend jusqu'à 30 s si un autre processus écrit
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA journal_mode=WAL")
    con.executescript(SCHEMA)
    cols = {r[1] for r in con.execute("PRAGMA table_info(tokens)")}
    if "tracked_until" not in cols:  # migration des bases créées avant cette colonne
        con.execute("ALTER TABLE tokens ADD COLUMN tracked_until REAL")
    if "migrated_ts" not in cols:
        con.execute("ALTER TABLE tokens ADD COLUMN migrated_ts REAL")
    return con


def insert_token(con, t: dict):
    con.execute(
        """INSERT OR IGNORE INTO tokens
           (mint, creator, name, symbol, uri, created_ts, initial_buy_sol, initial_buy_tok, initial_mcap_sol, tracked_until)
           VALUES (:mint,:creator,:name,:symbol,:uri,:created_ts,:initial_buy_sol,:initial_buy_tok,:initial_mcap_sol,:tracked_until)""",
        {"tracked_until": None, **t},
    )


def set_migrated(con, mint, ts):
    con.execute("UPDATE tokens SET migrated_ts = ? WHERE mint = ? AND migrated_ts IS NULL", (ts, mint))


def token_times(con, mints) -> dict[str, tuple]:
    """(heure de création, heure de graduation) des mints connus du collecteur."""
    out = {}
    mints = list(mints)
    for i in range(0, len(mints), 500):
        chunk = mints[i:i + 500]
        q = f"SELECT mint, created_ts, migrated_ts FROM tokens WHERE mint IN ({','.join('?' * len(chunk))})"
        out.update({m: (c, g) for m, c, g in con.execute(q, chunk)})
    return out


def set_tracked_until(con, mint, ts):
    con.execute("UPDATE tokens SET tracked_until=? WHERE mint=?", (ts, mint))


def insert_trade(con, tr: dict):
    con.execute(
        """INSERT OR IGNORE INTO trades VALUES
           (:signature,:mint,:ts,:trader,:side,:sol,:tokens,:trader_balance,:mcap_sol,:v_sol,:v_tokens)""",
        tr,
    )
