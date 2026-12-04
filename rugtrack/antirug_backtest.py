"""Backtest historique de la stratégie « anti-rug » de la simulation, sur les graduations pump.fun.

Données : loopholetape, "pump.fun launches with outcomes", 2026, CC BY 4.0 (`graduation_pools` jointe
aux `launches`), https://huggingface.co/datasets/loopholetape/pumpfun-launches. Pour chaque pool, les
données couvrent les 30 minutes après la graduation : prix réel à 30 min, pic (déduit des réserves,
peu fiable, plafonné à x5), moment où la réserve tombe à 70 % du pic, effondrement éventuel.

Ce qui est reproduit de la simulation :
  - entrée : temps avant graduation >= 10 min (donc âge >= 10 min), achat à l'ouverture du pool ;
  - sorties « suiveur » de l'anti-rug : objectif x2, stop -30 %, stop suiveur -15 % depuis le pic une fois
    x1,2 atteint ; à défaut, sortie au prix à 30 min (fin des données) ;
  - coûts : 1,3 % par côté (frais 0,3 % + slippage 1 %).
Ce qui NE PEUT PAS être reproduit : le volume 24 h >= 50 k$ et les frais on-chain (absents des données ;
les estimer depuis les 30 min suivantes serait utiliser le futur), et la détention au-delà de 30 min.

Comme l'ordre exact des prix est inconnu, on donne deux bornes :
  - OPTIMISTE : objectif rempli dès que le pic l'atteint, stops exécutés exactement à leur niveau ;
  - PESSIMISTE : tout pool qui s'effondre est vendu à 10 % du prix d'achat (chute trop rapide pour le stop),
    et le stop suiveur n'est crédité que si le pic n'a pas été suivi d'un effondrement.
  - PRUDENT : seulement le prix réel à 30 min (fiable), sans les pics tirés des réserves (gonflés par les
    ajouts de liquidité : avec eux, même un achat au hasard semble gagner 80 % du temps).
La vérité est probablement entre le pessimiste et le prudent ; l'optimiste n'est pas crédible. On ajoute un achat plus cher que l'ouverture (les bots passent avant).

Contrôles statistiques :
  - apprentissage / test : avant et après le 2026-10-16 (rien n'est réglé sur la seconde moitié) ;
  - seuils de temps avant graduation testés de 5 min à 3 h : plusieurs essais, donc un seuil n'est retenu
    que s'il tient sur les deux moitiés ;
  - intervalle de confiance à 95 % de l'espérance par trade (bootstrap) ;
  - Monte-Carlo de sélection : l'anti-rug fait-il mieux que le même nombre de pools tirés au hasard ?

Usage : .venv/bin/python -m rugtrack.antirug_backtest
"""
import json
import random
import statistics as st
from pathlib import Path

from .grad_backtest import CAP, SPLIT, load

ROOT = Path(__file__).resolve().parent.parent
REPORT = ROOT / "data" / "antirug_report.json"
COST = 0.013
TP, STOP, ARM, DROP = 2.0, 0.30, 1.2, 0.15
GAP_EXIT = 0.10


def gross(row, mode="optimiste", premium=0.0):
    """Multiple brut d'un trade (prix de sortie / prix d'achat).
    Modes : optimiste ; pessimiste ; « prudent » (n'utilise que le prix RÉEL à 30 min, jamais le pic tiré
    des réserves : effondrement -> 10 %, sinon stop -30 % ou prix à 30 min ; ignore les gains de l'objectif
    et du suiveur, donc sous-estime le potentiel, mais repose sur la donnée fiable)."""
    peak = min(row["peak_m"], CAP) / (1 + premium)
    end = min(row["end_m"], CAP) / (1 + premium)
    collapsed = row.get("collapsed_t") is not None
    if mode == "pessimiste" and collapsed:
        return GAP_EXIT
    if mode == "prudent":
        return GAP_EXIT if collapsed else max(end, 1 - STOP)
    if peak >= TP:
        return TP
    if peak >= ARM and end <= (1 - DROP) * peak:
        return (1 - DROP) * peak
    if end <= 1 - STOP:
        return 1 - STOP
    return end


def rets(rows, mode="optimiste", premium=0.0, cost=COST):
    return [gross(r, mode, premium) * (1 - cost) ** 2 - 1 for r in rows]


def stats(xs):
    if not xs:
        return None
    return {"n": len(xs), "ev": st.mean(xs), "median": st.median(xs), "win_rate": sum(x > 0 for x in xs) / len(xs),
            "share_stop": sum(x <= (1 - STOP) * (1 - COST) ** 2 - 1 + 1e-9 for x in xs) / len(xs)}


def bootstrap_ci(xs, n=2000, seed=0):
    rnd = random.Random(seed)
    means = sorted(st.mean(rnd.choices(xs, k=len(xs))) for _ in range(n))
    return means[int(0.025 * n)], means[int(0.975 * n)]


def selection_mc(sel, pool, n=2000, seed=1):
    """Part des tirages au hasard (même taille, parmi tous les pools) qui font au moins aussi bien."""
    rnd = random.Random(seed)
    target = st.mean(sel)
    better = sum(st.mean(rnd.sample(pool, len(sel))) >= target for _ in range(n))
    return (better + 1) / (n + 1)


def is_antirug(r, min_bond_s=600):
    return r["migrate_dt_s"] is not None and r["migrate_dt_s"] >= min_bond_s


def run(rows, cost=COST):
    anti = [r for r in rows if is_antirug(r)]
    fast = [r for r in rows if r["migrate_dt_s"] is not None and r["migrate_dt_s"] < 600]
    out = {"pools": len(rows), "antirug_pools": len(anti), "cost": cost, "modes": {}}
    for mode in ("optimiste", "pessimiste", "prudent"):
        a, f, al = rets(anti, mode, cost=cost), rets(fast, mode, cost=cost), rets(rows, mode, cost=cost)
        m = {"antirug": stats(a), "rapides": stats(f), "tous": stats(al), "ci95": bootstrap_ci(a),
             "p_selection": selection_mc(a, al),
             "train": stats(rets([r for r in anti if r["open_t"] < SPLIT], mode, cost=cost)),
             "seuils_split": {f"{x // 60} min": [stats(rets([r for r in rows if is_antirug(r, x) and (r["open_t"] < SPLIT) == tr],
                                                           mode, cost=cost))["ev"] for tr in (True, False)]
                              for x in (600, 1200, 1800, 3600)},
             "test": stats(rets([r for r in anti if r["open_t"] >= SPLIT], mode, cost=cost)),
             "premium": {p: stats(rets(anti, mode, p, cost))["ev"] for p in (0.1, 0.25, 0.5)},
             "seuils": {f"{s // 60} min": stats(rets([r for r in rows if is_antirug(r, s)], mode, cost=cost))
                        for s in (300, 600, 1200, 1800, 3600, 10800)}}
        out["modes"][mode] = m
    return out


def print_report(r):
    pct = lambda x: f"{x:+.1%}"
    print(f"== {r['pools']} graduations, dont {r['antirug_pools']} « anti-rug » (graduation après >= 10 min)")
    print(f"   coûts {r['cost']:.1%} par côté ; sorties : objectif x2, stop -30 %, suiveur -15 % dès x1,2, sinon 30 min")
    for mode, m in r["modes"].items():
        a = m["antirug"]
        print(f"\n== Hypothèse {mode.upper()}")
        for k in ("antirug", "rapides", "tous"):
            s = m[k]
            print(f"   {k:8} n={s['n']:6}  espérance/trade {pct(s['ev'])}  médiane {pct(s['median'])}  "
                  f"gagnants {s['win_rate']:.0%}")
        lo, hi = m["ci95"]
        print(f"   anti-rug : intervalle de confiance 95 % de l'espérance [{pct(lo)} ; {pct(hi)}]")
        print(f"   apprentissage {pct(m['train']['ev'])} (n={m['train']['n']}) | test {pct(m['test']['ev'])} "
              f"(n={m['test']['n']})")
        print(f"   Monte-Carlo : {m['p_selection']:.2%} des sélections au hasard font aussi bien (p-value)")
        print("   achat plus cher que l'ouverture : " +
              ", ".join(f"+{float(p):.0%} -> {pct(v)}" for p, v in m["premium"].items()))
        print("   seuil de temps avant graduation : " +
              ", ".join(f"{k} {pct(s['ev'])} (n={s['n']})" for k, s in m["seuils"].items()))
        print("   seuil, apprentissage / test : " +
              ", ".join(f"{k} {pct(a)} / {pct(b)}" for k, (a, b) in m["seuils_split"].items()))


def main():
    r = run(load())
    REPORT.write_text(json.dumps(r, indent=1, default=float))
    print_report(r)
    print(f"\nRapport complet : {REPORT}")


if __name__ == "__main__":
    main()
