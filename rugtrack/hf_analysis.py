"""Profil walk-forward des créateurs pump.fun sur le jeu de données public de loopholetape (78 jours).

Question : l'historique d'un créateur prédit-il ses prochains rugs, et la stratégie « suivre les ruggers »
a-t-elle une marge exploitable ?

Méthode (aucune information future) :
  - pour chaque lancement, on ne regarde que les lancements antérieurs du même créateur dont l'issue était
    connue (lancés au moins KNOWN_AFTER secondes avant) ;
  - le multiple maximal atteignable est estimé à partir des réserves réelles de la bonding curve :
    prix ∝ (30 + réserve réelle en SOL)², donc multiple entrée→pic ≈ ((30 + peak_rs) / (30 + f10_rs))².
    L'entrée se fait au premier instantané de moins de 10 s (f10_rs). C'est une BORNE HAUTE :
    elle suppose une vente exactement au pic.

Données : loopholetape, "pump.fun launches with outcomes", 2026, CC BY 4.0,
https://huggingface.co/datasets/loopholetape/pumpfun-launches
Usage :  .venv/bin/python -m rugtrack.hf_analysis
"""
import argparse
import json
from pathlib import Path

import duckdb

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_GLOB = str(ROOT / "data" / "hf" / "launches" / "*.parquet")
REPORT = ROOT / "data" / "hf_report.json"
VSOL0 = 30.0   # réserve virtuelle initiale de SOL d'une bonding curve pump.fun


def connect(glob=DEFAULT_GLOB, known_after=1800.0):
    con = duckdb.connect()
    # Lancements cotés en SOL avec une issue connue ; on écarte les intervalles négatifs (KI-11)
    con.execute(f"""
        CREATE TEMP VIEW base AS
        SELECT mint, creator, t0, mayhem, rugged, rug_dt_s, graduated, dev_buy_sol,
               LEAST(peak_rs, 85.1) AS peak_rs, f10_rs, f10_age, create_lag_s, features_basis
        FROM read_parquet('{glob}')
        WHERE quote_asset = 'sol' AND rugged IS NOT NULL AND (rug_dt_s IS NULL OR rug_dt_s >= 0)
    """)
    # Historique antérieur du créateur, connu au moment du lancement
    con.execute(f"""
        CREATE TEMP VIEW hist AS
        SELECT *,
          COUNT(*)        OVER w AS prior_n,
          SUM(rugged)     OVER w AS prior_rugs,
          MIN(rug_dt_s)   OVER w AS prior_min_rugdt,
          AVG(rug_dt_s)   OVER w AS prior_avg_rugdt,
          STDDEV_POP(rug_dt_s) OVER w AS prior_sd_rugdt
        FROM base
        WINDOW w AS (PARTITION BY creator ORDER BY t0
                     RANGE BETWEEN UNBOUNDED PRECEDING AND {known_after} PRECEDING)
    """)
    return con


def q(con, sql):
    cur = con.execute(sql)
    cols = [d[0] for d in cur.description]
    return [dict(zip(cols, r)) for r in cur.fetchall()]


MULT = f"POW(({VSOL0} + peak_rs) / ({VSOL0} + f10_rs), 2)"
ENTRY_OK = "f10_rs IS NOT NULL AND peak_rs IS NOT NULL AND (create_lag_s IS NULL OR create_lag_s <= 1)"


def report(con):
    out = {}
    out["base"] = q(con, """
        SELECT CASE WHEN mayhem = 1 THEN 'mayhem' ELSE 'classique' END AS kind,
               COUNT(*) AS launches, AVG(rugged) AS rug_rate, AVG(graduated) AS grad_rate,
               MEDIAN(rug_dt_s) AS median_rug_dt,
               AVG(CASE WHEN rugged = 1 AND rug_dt_s <= 60 THEN 1 ELSE 0 END) AS rug_within_60s
        FROM base GROUP BY 1 ORDER BY 1""")
    out["creators"] = q(con, """
        WITH c AS (SELECT creator, COUNT(*) n FROM base GROUP BY 1)
        SELECT CASE WHEN n = 1 THEN '1' WHEN n = 2 THEN '2' WHEN n < 10 THEN '3-9'
                    WHEN n < 100 THEN '10-99' ELSE '100+' END AS bucket,
               COUNT(*) AS creators, SUM(n) AS launches
        FROM c GROUP BY 1 ORDER BY MIN(n)""")
    # L'historique prédit-il le rug ? (lancements classiques)
    out["predictive"] = q(con, """
        SELECT CASE WHEN prior_n = 0 THEN 'aucun' WHEN prior_n <= 2 THEN '1-2' WHEN prior_n <= 9 THEN '3-9' ELSE '10+' END AS history,
               CASE WHEN prior_n = 0 THEN '-' WHEN prior_rugs::DOUBLE / prior_n < 0.5 THEN '<50 %'
                    WHEN prior_rugs::DOUBLE / prior_n < 0.9 THEN '50-90 %' ELSE '>=90 %' END AS prior_rug_rate,
               COUNT(*) AS launches, AVG(rugged) AS rug_rate
        FROM hist WHERE mayhem = 0 GROUP BY 1, 2 ORDER BY MIN(prior_n), 2""")
    # Cible de la stratégie : ruggers récidivistes connus
    target = "mayhem = 0 AND prior_rugs >= 2 AND prior_rugs::DOUBLE / prior_n >= 0.7"
    out["serial_target"] = q(con, f"""
        SELECT COUNT(*) AS launches, COUNT(DISTINCT creator) AS creators, AVG(rugged) AS rug_rate,
               MEDIAN(rug_dt_s) AS median_rug_dt,
               AVG(CASE WHEN rugged = 1 AND rug_dt_s >= 0.6 * prior_min_rugdt THEN 1.0
                        WHEN rugged = 1 THEN 0.0 END) AS share_rug_after_time_exit,
               AVG(CASE WHEN rugged = 1 AND rug_dt_s < 2 THEN 1.0 WHEN rugged = 1 THEN 0.0 END) AS share_rug_before_entry,
               MEDIAN(prior_sd_rugdt / NULLIF(prior_avg_rugdt, 0)) AS median_cv
        FROM hist WHERE {target}""")
    # Borne haute du multiple entrée (<10 s) -> pic, cible comparée à l'ensemble des lancements classiques
    out["upside"] = q(con, f"""
        SELECT grp, COUNT(*) AS launches, MEDIAN(m) AS median_mult,
               QUANTILE_CONT(m, 0.75) AS p75_mult, QUANTILE_CONT(m, 0.9) AS p90_mult,
               AVG(CASE WHEN m >= 1.5 THEN 1 ELSE 0 END) AS share_ge_1_5,
               AVG(CASE WHEN m >= 1.2 THEN 1 ELSE 0 END) AS share_ge_1_2
        FROM (
          SELECT CASE WHEN {target} THEN 'ruggers récidivistes' ELSE 'autres classiques' END AS grp, {MULT} AS m
          FROM hist WHERE mayhem = 0 AND {ENTRY_OK}
        ) GROUP BY 1 ORDER BY 1""")
    out["top_serial"] = q(con, """
        SELECT creator, COUNT(*) AS launches, AVG(rugged) AS rug_rate, MEDIAN(rug_dt_s) AS median_rug_dt,
               MIN(rug_dt_s) AS min_rug_dt, STDDEV_POP(rug_dt_s) / NULLIF(AVG(rug_dt_s), 0) AS cv,
               MIN(t0) AS first_t0, MAX(t0) AS last_t0
        FROM base WHERE mayhem = 0
        GROUP BY 1 HAVING COUNT(*) >= 5 AND AVG(rugged) >= 0.9
        ORDER BY cv NULLS LAST, launches DESC LIMIT 15""")
    return out


def print_report(r):
    pct = lambda x: "-" if x is None else f"{x:.0%}"
    num = lambda x, d=0: "-" if x is None else f"{x:,.{d}f}".replace(",", " ")
    print("== Lancements cotés en SOL, issue connue")
    for b in r["base"]:
        print(f"  {b['kind']:10} {num(b['launches'])} lancements | rug {pct(b['rug_rate'])} | graduation {b['grad_rate']:.2%} | "
              f"délai médian du rug {num(b['median_rug_dt'])} s | rug en moins de 60 s {pct(b['rug_within_60s'])}")
    print("== Créateurs par nombre de lancements")
    for c in r["creators"]:
        print(f"  {c['bucket']:>6} lancement(s) : {num(c['creators'])} créateurs, {num(c['launches'])} lancements")
    print("== L'historique du créateur prédit-il le rug ? (classiques)")
    for p in r["predictive"]:
        print(f"  historique {p['history']:>5} | taux de rug passé {p['prior_rug_rate']:>7} | {num(p['launches']):>9} lancements | rug {pct(p['rug_rate'])}")
    s = r["serial_target"][0]
    print("== Cible : ruggers récidivistes connus (>= 2 rugs, taux >= 70 %)")
    print(f"  {num(s['launches'])} lancements de {num(s['creators'])} créateurs | rug {pct(s['rug_rate'])} | délai médian {num(s['median_rug_dt'])} s")
    print(f"  rugs survenus après notre sortie temporelle (0,6 x délai min passé) : {pct(s['share_rug_after_time_exit'])}")
    print(f"  rugs avant notre entrée (< 2 s) : {pct(s['share_rug_before_entry'])} | CV médian du délai : {num(s['median_cv'], 2)}")
    print("== Borne haute du multiple entrée (< 10 s) -> pic")
    for u in r["upside"]:
        print(f"  {u['grp']:22} {num(u['launches']):>9} | médian x{u['median_mult']:.2f} | p75 x{u['p75_mult']:.2f} | p90 x{u['p90_mult']:.2f} | "
              f">= x1,2 : {pct(u['share_ge_1_2'])} | >= x1,5 : {pct(u['share_ge_1_5'])}")
    print("== Ruggers les plus réguliers (>= 5 lancements, >= 90 % de rugs)")
    for t in r["top_serial"]:
        print(f"  {t['creator'][:6]}…{t['creator'][-4:]}  {t['launches']:>4} lanc. | rug {pct(t['rug_rate'])} | délai médian {num(t['median_rug_dt'])} s "
              f"(min {num(t['min_rug_dt'])} s) | CV {num(t['cv'], 2)}")


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--glob", default=DEFAULT_GLOB)
    p.add_argument("--known-after", type=float, default=1800.0)
    a = p.parse_args()
    r = report(connect(a.glob, a.known_after))
    REPORT.write_text(json.dumps(r, default=float, indent=1))
    print_report(r)
    print(f"\nRapport complet : {REPORT}")


if __name__ == "__main__":
    main()
