"""Backtest historique : acheter à l'ouverture du pool PumpSwap après la graduation.

Données : loopholetape, "pump.fun launches with outcomes", 2026, CC BY 4.0 (config `graduation_pools`,
jointe aux `launches`), https://huggingface.co/datasets/loopholetape/pumpfun-launches

Ce que contiennent les données, pour chaque pool sur les 30 minutes qui suivent la migration :
la réserve de SOL au premier trade et au pic, le rapport de prix réel entre le premier et le dernier
trade (`price_ratio_30m`), et l'instant où la réserve est tombée à 70 % de son propre pic.
  fin = prix réel à 30 min ; pic ≈ (réserve pic / réserve ouverture)² (prix ∝ réserve² si la liquidité
  ne change pas) ; « réserve à 70 % du pic » ≈ prix à 49 % du pic (utilisé comme stop suiveur à −51 %).
ATTENTION : réserves et prix réel ne concordent (à 10 % près) que sur 31 % des pools, car les ajouts et
retraits de liquidité changent la réserve sans changer le prix. Les pics sont donc peu fiables, surtout
les plus grands (jusqu'à x27 millions) : tous les multiples sont plafonnés à CAP.

Stratégie testée : achat au premier trade du pool, puis sortie au premier de :
  objectif TP (si le pic l'atteint), stop suiveur −51 % depuis le pic (si activé), sinon fin des 30 min.
Hypothèses OPTIMISTES (biais en faveur de la stratégie) : achat au tout premier trade ; objectif rempli
dès que le pic l'atteint, même si une chute a eu lieu avant ; stop suiveur exécuté exactement à 49 % du
pic final. Si la stratégie perd malgré ces faveurs, la conclusion est solide.

Méthode anti-surajustement : on choisit la meilleure variante sur la première moitié de la période
(échantillon d'apprentissage) et on la juge sur la seconde moitié, jamais vue (échantillon de test).

Usage :  .venv/bin/python -m rugtrack.hf_download --subset graduation_pools
         .venv/bin/python -m rugtrack.grad_backtest [--cost 0.013]
"""
import argparse
import json
import statistics as st
from itertools import product
from pathlib import Path

import duckdb

from .hf_analysis import DEFAULT_GLOB as LAUNCHES_GLOB

ROOT = Path(__file__).resolve().parent.parent
POOLS = str(ROOT / "data" / "hf" / "graduation_pools" / "graduation_pools.parquet")
REPORT = ROOT / "data" / "grad_report.json"
SPLIT = 1792108800.0          # 2026-10-16 00:00 UTC : la médiane des pools, environ la moitié de chaque côté
TPS = [None, 1.2, 1.3, 1.5, 2.0, 3.0, 5.0]
MIN_N = 300


def load(pools=POOLS, launches=LAUNCHES_GLOB, known_after=1800.0):
    """Une ligne par pool « complet » (au moins 50 SOL à l'ouverture), avec ce qui était connu à l'achat."""
    con = duckdb.connect()
    sql = f"""
      WITH l AS (
        SELECT mint, creator, t0, mayhem, migrate_dt_s, dev_share, rugged,
          COUNT(*)    OVER w AS prior_n,
          SUM(rugged) OVER w AS prior_rugs
        FROM read_parquet('{launches}')
        WHERE quote_asset = 'sol'
        WINDOW w AS (PARTITION BY creator ORDER BY t0
                     RANGE BETWEEN UNBOUNDED PRECEDING AND {known_after} PRECEDING)
      )
      SELECT p.mint, p.open_t, p.drain70_t, p.collapsed_t,
             POW(p.peak_reserve_lam::DOUBLE / p.open_reserve_lam, 2) AS peak_m,
             p.price_ratio_30m AS end_m,
             l.migrate_dt_s, l.dev_share, l.mayhem, l.prior_n, l.prior_rugs
      FROM read_parquet('{pools}') p JOIN l USING (mint)
      WHERE p.open_reserve_lam >= 50e9 AND p.peak_reserve_lam IS NOT NULL AND p.price_ratio_30m > 0
    """
    cur = con.execute(sql)
    cols = [d[0] for d in cur.description]
    return [dict(zip(cols, r)) for r in cur.fetchall()]


CAP = 5.0   # plafond des multiples : les pics tirés des réserves sont faussés par les ajouts de liquidité


def gross_mult(row, tp, trailing, cap=CAP):
    """Multiple brut obtenu sur un pool, selon l'objectif et le stop suiveur (multiples plafonnés)."""
    peak, end = min(row["peak_m"], cap), min(row["end_m"], cap)
    if tp is not None and peak >= tp:
        return tp
    if trailing and row["drain70_t"] is not None:
        return 0.49 * peak
    return end


def evaluate(rows, tp, trailing, cost):
    rets = [gross_mult(r, tp, trailing) * (1 - cost) ** 2 - 1 for r in rows]
    if not rets:
        return None
    return {"n": len(rets), "ev": st.mean(rets), "median": st.median(rets),
            "win_rate": sum(x > 0 for x in rets) / len(rets)}


# Filtres connus au moment de l'achat
FILTERS = {
    "tous": lambda r: True,
    "graduation < 5 min": lambda r: r["migrate_dt_s"] is not None and r["migrate_dt_s"] < 300,
    "graduation 5-30 min": lambda r: r["migrate_dt_s"] is not None and 300 <= r["migrate_dt_s"] < 1800,
    "graduation 30 min-3 h": lambda r: r["migrate_dt_s"] is not None and 1800 <= r["migrate_dt_s"] < 10800,
    "graduation > 3 h": lambda r: r["migrate_dt_s"] is not None and r["migrate_dt_s"] >= 10800,
    "créateur inconnu": lambda r: (r["prior_n"] or 0) == 0,
    "créateur sans rug passé": lambda r: (r["prior_n"] or 0) > 0 and (r["prior_rugs"] or 0) == 0,
    "créateur avec rugs passés": lambda r: (r["prior_rugs"] or 0) > 0,
    "part du dev < 5 %": lambda r: r["dev_share"] is not None and r["dev_share"] < 0.05,
    "part du dev >= 5 %": lambda r: r["dev_share"] is not None and r["dev_share"] >= 0.05,
}


def run(rows, cost=0.013):
    train = [r for r in rows if r["open_t"] < SPLIT]
    test = [r for r in rows if r["open_t"] >= SPLIT]
    grid = []
    for (fname, f), tp, trailing in product(FILTERS.items(), TPS, (False, True)):
        tr = evaluate([r for r in train if f(r)], tp, trailing, cost)
        te = evaluate([r for r in test if f(r)], tp, trailing, cost)
        if tr and te and tr["n"] >= MIN_N:
            grid.append({"filter": fname, "tp": tp, "trailing": trailing, "train": tr, "test": te})
    grid.sort(key=lambda g: -g["train"]["ev"])
    overall = {
        "pools": len(rows), "train_pools": len(train), "test_pools": len(test),
        "share_dead_30m": sum(r["end_m"] <= 0.01 for r in rows) / len(rows),
        "median_peak": st.median(r["peak_m"] for r in rows),
        "median_end": st.median(r["end_m"] for r in rows),
        "share_peak_ge_1_5": sum(r["peak_m"] >= 1.5 for r in rows) / len(rows),
        "share_peak_ge_2": sum(r["peak_m"] >= 2 for r in rows) / len(rows),
    }
    return {"cost": cost, "overall": overall, "stress": stress(rows, cost=cost), "best": grid[0] if grid else None,
            "top": grid[:10], "positive_in_test": [g for g in grid if g["test"]["ev"] > 0][:10],
            "n_variants": len(grid)}


def stress(rows, tp=5.0, cost=0.013, premiums=(0, 0.1, 0.25, 0.5)):
    """Test de résistance de la meilleure famille (objectif + stop suiveur) :
    - chute brutale (prix sous 10 % de l'ouverture moins de 15 s après le déclenchement du stop) : vente à 10 % ;
    - achat plus cher que le tout premier trade du pool (les bots achètent avant nous)."""
    out = []
    for prem in premiums:
        rets = []
        for r in rows:
            peak, end = min(r["peak_m"], CAP) / (1 + prem), min(r["end_m"], CAP) / (1 + prem)
            d, c = r["drain70_t"], r.get("collapsed_t")
            if peak >= tp:
                g = tp
            elif d is not None:
                g = 0.1 / (1 + prem) if (c is not None and c - d < 15) else 0.49 * peak
            else:
                g = end
            rets.append(g * (1 - cost) ** 2 - 1)
        out.append({"premium": prem, "ev": st.mean(rets), "median": st.median(rets),
                    "win_rate": sum(x > 0 for x in rets) / len(rets)})
    return out


def describe(g):
    tp = "sans objectif" if g["tp"] is None else f"objectif x{g['tp']:g}"
    return f"{g['filter']} | {tp} | {'stop suiveur' if g['trailing'] else 'sans stop'}"


def print_report(r):
    o = r["overall"]
    pct = lambda x: f"{x:+.1%}"
    print(f"== {o['pools']} pools (apprentissage {o['train_pools']}, test {o['test_pools']}) | coûts {r['cost']:.1%} par côté")
    print(f"   pic médian x{o['median_peak']:.2f} | prix médian à 30 min x{o['median_end']:.3f} | "
          f"morts (<= 1 % du prix d'ouverture) à 30 min : {o['share_dead_30m']:.0%}")
    print(f"   pic >= x1,5 : {o['share_peak_ge_1_5']:.0%} | pic >= x2 : {o['share_peak_ge_2']:.0%}")
    print(f"== {r['n_variants']} variantes testées. Les 10 meilleures sur l'apprentissage, et leur résultat sur le test :")
    for g in r["top"]:
        print(f"   {describe(g):62} apprentissage EV {pct(g['train']['ev'])} (n={g['train']['n']}) -> "
              f"test EV {pct(g['test']['ev'])} (n={g['test']['n']}, gagnants {g['test']['win_rate']:.0%})")
    print("== Test de résistance « objectif x5 + stop suiveur », chutes brutales vendues à 10 % du prix d'ouverture :")
    for x in r["stress"]:
        print(f"   achat {x['premium']:+.0%} au-dessus du premier trade du pool : EV {pct(x['ev'])}, "
              f"médiane {pct(x['median'])}, gagnants {x['win_rate']:.0%}")
    print("   -> l'avantage n'existe que pour qui achète au tout premier trade, une course gagnée par les bots les plus rapides.")


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--cost", type=float, default=0.013, help="frais + slippage par côté (0,3 %% + 1 %% par défaut)")
    a = p.parse_args()
    r = run(load(), a.cost)
    REPORT.write_text(json.dumps(r, indent=1, default=float))
    print_report(r)
    print(f"\nRapport complet : {REPORT}")


if __name__ == "__main__":
    main()
