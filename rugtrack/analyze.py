"""Détection des rugs et profil des créateurs.

Sur pump.fun, avant la migration, il n'y a pas de LP à retirer : le « rug » consiste
pour le créateur (et ses wallets liés) à revendre d'un coup sa supply sur la bonding curve.
On le détecte ainsi :
  - le créateur vend jusqu'à garder <= DUMP_LEFT de son solde maximal (= "dump"),
  - et le market cap tombe sous RUG_DROP x le pic dans les POST_WINDOW secondes qui suivent.

Usage :  .venv/bin/python -m rugtrack.analyze [--db ...] [--top 20]
"""
import argparse
import sqlite3
import statistics as st
from dataclasses import dataclass

from . import db


@dataclass
class LabelCfg:
    dump_left: float = 0.2       # le créateur garde <= 20 % de son max -> dump
    rug_drop: float = 0.5        # mcap <= 50 % du pic après le dump -> rug
    post_window: float = 120.0   # secondes observées après le dump
    insider_window: float = 3.0  # acheteurs dans les 3 premières secondes = "insiders"


def load_trades(con, mint):
    return [dict(r) for r in con.execute(
        "SELECT * FROM trades WHERE mint=? ORDER BY ts", (mint,))]


def label_token(token: dict, trades: list[dict], cfg: LabelCfg = LabelCfg()) -> dict:
    created, creator = token["created_ts"], token["creator"]
    init_mcap = token.get("initial_mcap_sol") or (trades[0]["mcap_sol"] if trades else None)
    out = {
        "mint": token["mint"], "creator": creator, "created_ts": created,
        "initial_mcap": init_mcap, "n_trades": len(trades),
        "dump_ts": None, "time_to_dump": None, "peak_mcap": None, "peak_mult": None,
        "time_to_peak": None, "min_after_dump": None, "rug": False,
        "first_insider_sell": None,
    }
    if not trades or not init_mcap:
        return out

    max_bal = 0.0
    insiders = set()
    peak, t_peak = init_mcap, created
    for tr in trades:
        m = tr["mcap_sol"] or 0
        if tr["trader"] == creator:
            if tr["side"] in ("create", "buy"):
                max_bal = max(max_bal, tr["trader_balance"] or 0)
            elif tr["side"] == "sell" and max_bal > 0 and out["dump_ts"] is None:
                if (tr["trader_balance"] or 0) <= cfg.dump_left * max_bal:
                    out["dump_ts"] = tr["ts"]
        else:
            if tr["side"] == "buy" and tr["ts"] - created <= cfg.insider_window:
                insiders.add(tr["trader"])
            elif tr["side"] == "sell" and tr["trader"] in insiders and out["first_insider_sell"] is None:
                out["first_insider_sell"] = tr["ts"]
        if out["dump_ts"] is None and m > peak:
            peak, t_peak = m, tr["ts"]

    out["peak_mcap"], out["peak_mult"] = peak, peak / init_mcap
    out["time_to_peak"] = t_peak - created
    if out["dump_ts"] is not None:
        d = out["dump_ts"]
        out["time_to_dump"] = d - created
        after = [t["mcap_sol"] for t in trades if d <= t["ts"] <= d + cfg.post_window and t["mcap_sol"]]
        out["min_after_dump"] = min(after) if after else None
        out["rug"] = bool(after) and min(after) <= cfg.rug_drop * peak
    return out


def label_all(con, cfg: LabelCfg = LabelCfg()) -> list[dict]:
    tokens = [dict(r) for r in con.execute("SELECT * FROM tokens ORDER BY created_ts")]
    return [label_token(t, load_trades(con, t["mint"]), cfg) for t in tokens]


def creator_profile(labels: list[dict]) -> dict:
    """Statistiques d'un créateur à partir de ses lancements (déjà labellisés)."""
    n = len(labels)
    rugs = [l for l in labels if l["rug"]]
    ttd = sorted(l["time_to_dump"] for l in rugs)
    return {
        "launches": n,
        "rugs": len(rugs),
        "rug_rate": len(rugs) / n if n else 0.0,
        "ttd_min": ttd[0] if ttd else None,
        "ttd_median": st.median(ttd) if ttd else None,
        "ttd_cv": (st.pstdev(ttd) / st.mean(ttd)) if len(ttd) >= 2 and st.mean(ttd) > 0 else None,
        "peak_mult_median": st.median(l["peak_mult"] for l in rugs) if rugs else None,
    }


def profiles(labels: list[dict]) -> dict[str, dict]:
    by = {}
    for l in labels:
        by.setdefault(l["creator"], []).append(l)
    return {c: creator_profile(ls) for c, ls in by.items()}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--db", default=str(db.DEFAULT_DB))
    p.add_argument("--top", type=int, default=20)
    a = p.parse_args()
    con = db.connect(a.db)
    n_tok = con.execute("SELECT COUNT(*) FROM tokens").fetchone()[0]
    n_tr = con.execute("SELECT COUNT(*) FROM trades WHERE side!='create'").fetchone()[0]
    print(f"{n_tok} tokens, {n_tr} trades (hors création)")

    # Récurrence des créateurs : disponible même sans les trades
    rec = con.execute("""SELECT creator, COUNT(*) n FROM tokens GROUP BY creator
                         HAVING n >= 2 ORDER BY n DESC LIMIT ?""", (a.top,)).fetchall()
    n_creators = con.execute("SELECT COUNT(DISTINCT creator) FROM tokens").fetchone()[0]
    print(f"{n_creators} créateurs distincts, dont {len(rec)}+ avec >= 2 lancements (top {a.top}) :")
    for r in rec:
        print(f"  {r['creator']}  {r['n']} lancements")

    if n_tr == 0:
        print("\nPas de trades enregistrés : impossible de détecter les rugs (clé PumpPortal requise).")
        return
    labels = label_all(con)
    print(f"\nRugs détectés : {sum(l['rug'] for l in labels)} / {len(labels)}")
    prof = sorted(((c, p) for c, p in profiles(labels).items() if p["rugs"] >= 2),
                  key=lambda x: (-x[1]["rugs"], x[1]["ttd_cv"] or 9))
    print("Ruggers récidivistes (>= 2 rugs) :")
    for c, p in prof[: a.top]:
        cv = f"{p['ttd_cv']:.2f}" if p["ttd_cv"] is not None else "-"
        print(f"  {c}  rugs {p['rugs']}/{p['launches']}  délai médian {p['ttd_median']:.0f}s "
              f"(min {p['ttd_min']:.0f}s, CV {cv})  pic médian x{p['peak_mult_median']:.2f}")


if __name__ == "__main__":
    main()
